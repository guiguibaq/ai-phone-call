"""The barge-in state machine, tested without a phone call."""

from aiphone import mulaw
from aiphone.playback import PlaybackTracker

SECOND = bytes([mulaw.SILENCE]) * 8000  # 1000 ms of mu-law
HALF = bytes([mulaw.SILENCE]) * 4000  # 500 ms


def test_duration_matches_mulaw_rate():
    assert mulaw.duration_ms(SECOND) == 1000
    assert mulaw.duration_ms(HALF) == 500


def test_truncates_at_played_not_sent():
    """The whole point: we stream far ahead of realtime, so the boundary must be
    what Twilio confirmed playing, not what we pushed at it."""
    tracker = PlaybackTracker()
    first = tracker.on_audio_sent("item_a", SECOND)
    tracker.on_audio_sent("item_a", SECOND)
    tracker.on_audio_sent("item_a", SECOND)  # 3s sent

    tracker.on_mark(first)  # only the first second actually played

    truncation = tracker.on_interrupt()
    assert truncation is not None
    assert truncation.item_id == "item_a"
    assert truncation.audio_end_ms == 1000, "must not claim the unplayed 2s"


def test_truncation_event_shape():
    tracker = PlaybackTracker()
    mark = tracker.on_audio_sent("item_a", HALF)
    tracker.on_mark(mark)
    truncation = tracker.on_interrupt()

    assert truncation.to_event() == {
        "type": "conversation.item.truncate",
        "item_id": "item_a",
        "content_index": 0,
        "audio_end_ms": 500,
    }


def test_interrupt_before_any_audio_plays_truncates_at_zero():
    tracker = PlaybackTracker()
    tracker.on_audio_sent("item_a", SECOND)
    truncation = tracker.on_interrupt()
    assert truncation.audio_end_ms == 0


def test_no_truncation_when_nothing_is_speaking():
    assert PlaybackTracker().on_interrupt() is None


def test_boundary_never_exceeds_audio_sent():
    """A late mark from a superseded response must not push the boundary past
    the audio that exists, or the API rejects the truncate."""
    tracker = PlaybackTracker()
    mark = tracker.on_audio_sent("item_a", SECOND)
    tracker.on_mark(mark)
    tracker.on_interrupt()

    tracker.on_audio_sent("item_b", HALF)
    truncation = tracker.on_interrupt()
    assert truncation.item_id == "item_b"
    assert truncation.audio_end_ms <= 500


def test_new_item_resets_accounting():
    tracker = PlaybackTracker()
    mark = tracker.on_audio_sent("item_a", SECOND)
    tracker.on_mark(mark)
    assert tracker.played_ms == 1000

    tracker.on_audio_sent("item_b", HALF)
    assert tracker.played_ms == 0
    assert tracker.sent_ms == 500


def test_unknown_mark_is_ignored():
    tracker = PlaybackTracker()
    tracker.on_audio_sent("item_a", SECOND)
    tracker.on_mark("not-a-real-mark")
    assert tracker.played_ms == 0


def test_barge_ins_are_counted():
    tracker = PlaybackTracker()
    for item in ("a", "b", "c"):
        tracker.on_audio_sent(item, SECOND)
        tracker.on_interrupt()
    assert tracker.barge_in_count == 3


def test_speaking_reflects_unplayed_audio():
    tracker = PlaybackTracker()
    assert not tracker.speaking
    mark = tracker.on_audio_sent("item_a", SECOND)
    assert tracker.speaking
    tracker.on_mark(mark)
    assert not tracker.speaking
