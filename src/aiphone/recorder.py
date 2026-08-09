"""Stereo call recording: caller on the left channel, AI on the right.

The inbound Twilio stream is a steady 20 ms tick, which makes it the call's clock.
Driving the writer off it — pulling a matching slice of AI audio for every inbound
frame — keeps the two channels aligned for free. Barge-ins then show up as visible
overlap between the channels, which is exactly the artifact worth studying.
"""

import wave
from pathlib import Path

from . import mulaw

SAMPLE_RATE = 8000


class StereoRecorder:
    """Interleaves the two call legs into one WAV, clocked by inbound audio."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._wav = wave.open(str(path), "wb")
        self._wav.setnchannels(2)
        self._wav.setsampwidth(2)
        self._wav.setframerate(SAMPLE_RATE)
        self._ai_pending = bytearray()

    def add_ai_audio(self, payload: bytes) -> None:
        """Queue outbound AI audio; it is written as inbound frames arrive."""
        self._ai_pending.extend(payload)

    def add_caller_audio(self, payload: bytes) -> None:
        """Write one inbound frame plus the matching span of AI audio."""
        n = len(payload)
        if len(self._ai_pending) >= n:
            ai = bytes(self._ai_pending[:n])
            del self._ai_pending[:n]
        else:
            ai = bytes(self._ai_pending) + bytes([mulaw.SILENCE]) * (
                n - len(self._ai_pending)
            )
            self._ai_pending.clear()
        self._wav.writeframes(_interleave(mulaw.decode(payload), mulaw.decode(ai)))

    def drop_pending_ai(self) -> None:
        """On barge-in, Twilio discards its buffer — so must we, or the recording
        would contain audio the caller never heard."""
        self._ai_pending.clear()

    def close(self) -> None:
        self._wav.close()

    def __enter__(self) -> "StereoRecorder":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _interleave(left: bytes, right: bytes) -> bytes:
    out = bytearray(len(left) * 2)
    out[0::4] = left[0::2]
    out[1::4] = left[1::2]
    out[2::4] = right[0::2]
    out[3::4] = right[1::2]
    return bytes(out)
