"""Playback accounting for barge-in.

The problem this solves: when the human interrupts, the model knows it was cut
off but has no idea how much of its last utterance the human actually *heard*.
We stream audio to Twilio far faster than realtime, so at the moment of an
interruption there is typically a second or more of speech sitting in Twilio's
buffer, already sent but never played.

If you truncate the model's context at what you *sent*, the model believes it
said things nobody heard, and will refer back to them. If you don't truncate at
all, it's worse. The fix is Twilio's `mark` echo: mark each chunk on the way out,
and Twilio tells you when that chunk has genuinely played. That gives a true
played-milliseconds figure, which is the only correct truncation boundary.

This module is deliberately pure — no sockets — so the state machine can be
tested without placing a call.
"""

from collections import deque
from dataclasses import dataclass

from . import mulaw


@dataclass(frozen=True)
class Truncation:
    """Instruction to trim the model's context to what was actually heard."""

    item_id: str
    audio_end_ms: int
    content_index: int = 0

    def to_event(self) -> dict:
        return {
            "type": "conversation.item.truncate",
            "item_id": self.item_id,
            "content_index": self.content_index,
            "audio_end_ms": self.audio_end_ms,
        }


class PlaybackTracker:
    """Tracks, per response item, how much audio is sent vs confirmed played."""

    def __init__(self) -> None:
        self._marks: deque[tuple[str, int]] = deque()
        self.item_id: str | None = None
        self.sent_ms: int = 0
        self.played_ms: int = 0
        self._counter: int = 0
        self.barge_in_count: int = 0

    @property
    def speaking(self) -> bool:
        """True when audio has been sent that Twilio has not confirmed playing."""
        return self.item_id is not None and self.played_ms < self.sent_ms

    def on_audio_sent(self, item_id: str, payload: bytes) -> str:
        """Record an outgoing chunk. Returns the mark name to send with it."""
        if item_id != self.item_id:
            self._reset(item_id)
        self.sent_ms += mulaw.duration_ms(payload)
        self._counter += 1
        name = f"{item_id}:{self._counter}"
        self._marks.append((name, self.sent_ms))
        return name

    def on_mark(self, name: str) -> None:
        """Twilio confirms a chunk finished playing."""
        while self._marks:
            queued_name, cumulative_ms = self._marks.popleft()
            if queued_name == name:
                self.played_ms = cumulative_ms
                return
        # Unknown mark: either stale from a cleared response, or ours was already
        # superseded. Either way there is nothing meaningful to advance to.

    def on_interrupt(self) -> Truncation | None:
        """The human started talking. Returns the truncation to send, if any.

        Clamped to `sent_ms` because the API rejects a boundary beyond the audio
        that actually exists on the item.
        """
        if self.item_id is None:
            return None
        item_id, boundary = self.item_id, min(self.played_ms, self.sent_ms)
        self.barge_in_count += 1
        self._reset(None)
        return Truncation(item_id=item_id, audio_end_ms=boundary)

    def on_response_done(self) -> None:
        self._reset(None)

    def _reset(self, item_id: str | None) -> None:
        self._marks.clear()
        self.item_id = item_id
        self.sent_ms = 0
        self.played_ms = 0
        self._counter = 0
