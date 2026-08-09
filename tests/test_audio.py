"""mu-law codec and stereo recording."""

import wave

from aiphone import mulaw
from aiphone.recorder import StereoRecorder

TONE = b"".join(
    int(3000 * (1 if (i // 20) % 2 else -1)).to_bytes(2, "little", signed=True)
    for i in range(800)
)


def test_silence_round_trips_to_zero():
    assert mulaw.decode(bytes([mulaw.SILENCE]) * 4) == b"\x00\x00" * 4
    assert mulaw.encode(b"\x00\x00" * 4) == bytes([mulaw.SILENCE]) * 4


def test_encode_decode_is_close_enough():
    """mu-law is lossy by design; it should stay within its quantisation band."""
    decoded = mulaw.decode(mulaw.encode(TONE))
    originals = [
        int.from_bytes(TONE[i : i + 2], "little", signed=True)
        for i in range(0, len(TONE), 2)
    ]
    recovered = [
        int.from_bytes(decoded[i : i + 2], "little", signed=True)
        for i in range(0, len(decoded), 2)
    ]
    assert len(originals) == len(recovered)
    worst = max(abs(a - b) / max(abs(a), 1) for a, b in zip(originals, recovered))
    assert worst < 0.05


def test_decode_table_covers_full_byte_range():
    assert len(mulaw.DECODE_TABLE) == 256
    assert max(mulaw.DECODE_TABLE) > 0 and min(mulaw.DECODE_TABLE) < 0


def test_recorder_writes_aligned_stereo(tmp_path):
    path = tmp_path / "call.wav"
    caller = bytes([0x40]) * 160

    with StereoRecorder(path) as recorder:
        recorder.add_ai_audio(bytes([0x50]) * 320)
        for _ in range(3):
            recorder.add_caller_audio(caller)

    with wave.open(str(path), "rb") as wav:
        assert wav.getnchannels() == 2
        assert wav.getframerate() == 8000
        # Three inbound frames drive three frames of output, regardless of how
        # much AI audio was queued.
        assert wav.getnframes() == 480


def test_recorder_pads_when_ai_is_silent(tmp_path):
    path = tmp_path / "call.wav"
    with StereoRecorder(path) as recorder:
        recorder.add_caller_audio(bytes([0x40]) * 160)

    with wave.open(str(path), "rb") as wav:
        frames = wav.readframes(wav.getnframes())
    right = frames[2::4] + frames[3::4]
    assert set(right) == {0}, "AI channel should be silent, not absent"


def test_dropping_pending_ai_clears_unheard_audio(tmp_path):
    path = tmp_path / "call.wav"
    with StereoRecorder(path) as recorder:
        recorder.add_ai_audio(bytes([0x50]) * 1600)
        recorder.drop_pending_ai()
        recorder.add_caller_audio(bytes([0x40]) * 160)

    with wave.open(str(path), "rb") as wav:
        frames = wav.readframes(wav.getnframes())
    assert set(frames[2::4] + frames[3::4]) == {0}
