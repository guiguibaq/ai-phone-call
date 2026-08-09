"""Offline harness: pretend to be Twilio so iteration costs nothing.

Speaks the Media Streams protocol against a locally running server, plays a WAV
into it in realtime 20 ms frames, and writes the AI's reply to disk. It also
simulates Twilio's *playback clock* — audio is consumed at 8 kB/s and marks are
echoed only once a chunk would genuinely have been heard — so barge-in behaves
here the way it does on a real call.

    uv run python scripts/fake_twilio.py --wav samples/hello.wav

The WAV must be 8 kHz mono 16-bit. To convert:
    ffmpeg -i in.mp3 -ar 8000 -ac 1 -c:a pcm_s16le samples/hello.wav
"""

import argparse
import asyncio
import base64
import contextlib
import json
import wave
from pathlib import Path

import websockets

from aiphone import mulaw

FRAME_MS = 20
FRAME_BYTES = FRAME_MS * mulaw.BYTES_PER_MS  # 160
STREAM_SID = "MZfake0000000000000000000000000000"


class FakePlayback:
    """Twilio's speaker: drains audio in realtime and acknowledges marks."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.buffer = bytearray()
        self.marks: list[tuple[str, int]] = []
        self.captured = bytearray()
        self._played = 0

    def enqueue(self, audio: bytes) -> None:
        self.buffer.extend(audio)
        self.captured.extend(audio)

    def add_mark(self, name: str) -> None:
        self.marks.append((name, self._played + len(self.buffer)))

    def clear(self) -> None:
        dropped = len(self.buffer)
        self.buffer.clear()
        self.marks.clear()
        if dropped:
            print(f"  [clear] dropped {dropped // mulaw.BYTES_PER_MS} ms unplayed")

    async def run(self) -> None:
        while True:
            await asyncio.sleep(FRAME_MS / 1000)
            consumed = min(FRAME_BYTES, len(self.buffer))
            del self.buffer[:consumed]
            self._played += consumed
            while self.marks and self.marks[0][1] <= self._played:
                name, _ = self.marks.pop(0)
                await self.ws.send(
                    json.dumps({"event": "mark", "mark": {"name": name}})
                )


async def send_wav(ws, path: Path) -> None:
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (8000, 1, 2):
            raise SystemExit(
                f"{path} must be 8 kHz mono 16-bit; got "
                f"{wav.getframerate()} Hz, {wav.getnchannels()} ch, "
                f"{wav.getsampwidth() * 8}-bit"
            )
        pcm = wav.readframes(wav.getnframes())

    audio = mulaw.encode(pcm)
    for offset in range(0, len(audio), FRAME_BYTES):
        frame = audio[offset : offset + FRAME_BYTES]
        await ws.send(
            json.dumps(
                {
                    "event": "media",
                    "streamSid": STREAM_SID,
                    "media": {"payload": base64.b64encode(frame).decode()},
                }
            )
        )
        await asyncio.sleep(FRAME_MS / 1000)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--url", default="ws://127.0.0.1:8000/media-stream")
    parser.add_argument("--token", default="")
    parser.add_argument("--out", type=Path, default=Path("recordings/fake_reply.wav"))
    parser.add_argument(
        "--listen", type=float, default=8.0, help="seconds to wait for a reply"
    )
    args = parser.parse_args()

    async with websockets.connect(f"{args.url}?token={args.token}") as ws:
        await ws.send(json.dumps({"event": "connected", "protocol": "Call"}))
        await ws.send(
            json.dumps(
                {
                    "event": "start",
                    "streamSid": STREAM_SID,
                    "start": {
                        "streamSid": STREAM_SID,
                        "callSid": "CAfake",
                        "customParameters": {"callId": "offline"},
                    },
                }
            )
        )

        playback = FakePlayback(ws)
        speaker = asyncio.create_task(playback.run())
        receiver = asyncio.create_task(_receive(ws, playback))

        await send_wav(ws, args.wav)
        await asyncio.sleep(args.listen)

        await ws.send(json.dumps({"event": "stop", "streamSid": STREAM_SID}))
        for task in (speaker, receiver):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    _write_wav(args.out, bytes(playback.captured))
    seconds = mulaw.duration_ms(bytes(playback.captured)) / 1000
    print(f"\nCaptured {seconds:.1f}s of AI audio -> {args.out}")


async def _receive(ws, playback: FakePlayback) -> None:
    async for raw in ws:
        message = json.loads(raw)
        event = message.get("event")
        if event == "media":
            playback.enqueue(base64.b64decode(message["media"]["payload"]))
        elif event == "mark":
            playback.add_mark(message["mark"]["name"])
        elif event == "clear":
            playback.clear()


def _write_wav(path: Path, audio: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(mulaw.decode(audio))


if __name__ == "__main__":
    asyncio.run(main())
