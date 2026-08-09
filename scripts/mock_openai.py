"""A stand-in for the OpenAI Realtime API, so the bridge can be exercised offline.

It implements just enough of the protocol to drive the interesting paths: it
answers `response.create` with a long stream of audio deltas, and — the point of
the exercise — fires `input_audio_buffer.speech_started` partway through, which
is exactly the barge-in the real API produces when someone talks over the model.

    uv run python scripts/mock_openai.py --port 8078
    REALTIME_URL=ws://127.0.0.1:8078 uv run serve
"""

import argparse
import asyncio
import base64
import json
import math

import websockets

from aiphone import mulaw

CHUNK_MS = 200
TONE_HZ = 500  # 16 samples/period at 8 kHz, so chunks join without a click


def _tone_chunk() -> bytes:
    """An audible chunk, so a silent output file means a real fault.

    Silence would exercise the transport just as well, but then you cannot tell
    a working audio path from one that zeroes everything out — which is exactly
    the ambiguity you hit when the reply WAV plays back as nothing.
    """
    samples = CHUNK_MS * 8  # 8 kHz
    pcm = b"".join(
        int(8000 * math.sin(2 * math.pi * TONE_HZ * n / 8000)).to_bytes(
            2, "little", signed=True
        )
        for n in range(samples)
    )
    return mulaw.encode(pcm)


CHUNK = _tone_chunk()


class MockSession:
    def __init__(self, ws, chunks: int, interrupt_at: float) -> None:
        self.ws = ws
        self.chunks = chunks
        self.interrupt_at = interrupt_at
        self.item = 0
        self.truncations: list[dict] = []

    async def send(self, event: dict) -> None:
        await self.ws.send(json.dumps(event))

    async def speak(self) -> None:
        """Emit one response as a stream of audio deltas."""
        self.item += 1
        item_id = f"item_{self.item}"
        await self.send({"type": "response.created", "item_id": item_id})

        for _ in range(self.chunks):
            await self.send(
                {
                    "type": "response.output_audio.delta",
                    "item_id": item_id,
                    "delta": base64.b64encode(CHUNK).decode(),
                }
            )
            await asyncio.sleep(0.01)  # stream faster than realtime, as the API does

        # Interrupt on a wall clock, not a chunk index: the whole point is that
        # the audio is long since *sent* while the caller is still hearing it.
        if self.interrupt_at > 0:
            await asyncio.sleep(self.interrupt_at)
            print(f"  mock: interrupting during {item_id}", flush=True)
            await self.send({"type": "input_audio_buffer.speech_started"})
            return

        await self.send(
            {
                "type": "response.output_audio_transcript.done",
                "transcript": f"mock utterance {self.item}",
            }
        )
        await self.send({"type": "response.done"})

    async def run(self) -> None:
        async for raw in self.ws:
            event = json.loads(raw)
            kind = event.get("type")
            if kind == "session.update":
                await self.send({"type": "session.updated"})
            elif kind == "response.create":
                asyncio.create_task(self.speak())
            elif kind == "conversation.item.truncate":
                self.truncations.append(event)
                print(
                    f"  mock: truncate {event['item_id']} "
                    f"at {event['audio_end_ms']}ms",
                    flush=True,
                )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8078)
    parser.add_argument("--chunks", type=int, default=25, help="5s of audio")
    parser.add_argument(
        "--interrupt-at",
        type=float,
        default=2.0,
        help="seconds into playback to barge in; 0 to never interrupt",
    )
    args = parser.parse_args()

    async def handler(ws):
        print("mock: bridge connected", flush=True)
        await MockSession(ws, args.chunks, args.interrupt_at).run()

    async with websockets.serve(handler, "127.0.0.1", args.port):
        print(f"mock OpenAI Realtime on ws://127.0.0.1:{args.port}", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
