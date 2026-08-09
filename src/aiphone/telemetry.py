"""Per-call JSONL log: transcripts, response latency, barge-ins, cost.

One file per call, one JSON object per line, so a call can be replayed or
aggregated with nothing more than `jq`.
"""

import json
import time
from pathlib import Path
from typing import Any

# gpt-realtime audio token pricing, USD per 1M tokens. Rough: audio tokens run
# ~10/sec, so this yields an order-of-magnitude figure, not an invoice.
COST_IN_PER_1M = 32.0
COST_OUT_PER_1M = 64.0
AUDIO_TOKENS_PER_SECOND = 10.0


class CallLog:
    def __init__(self, path: Path, call_sid: str, meta: dict | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.call_sid = call_sid
        # Model, voice, VAD: without these a latency figure can't be attributed
        # to a configuration, which makes comparing runs guesswork.
        self.meta = meta or {}
        self.started = time.monotonic()
        self._fh = path.open("w", encoding="utf-8")
        self._turn_started: float | None = None
        self.latencies_ms: list[float] = []
        self.caller_seconds = 0.0
        self.ai_seconds = 0.0
        self.event("call_started", call_sid=call_sid, **self.meta)

    def event(self, kind: str, **fields: Any) -> None:
        record = {
            "t": round(time.monotonic() - self.started, 3),
            "kind": kind,
            **fields,
        }
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()

    def caller_stopped_speaking(self) -> None:
        """Start the clock for response latency."""
        self._turn_started = time.monotonic()
        self.event("caller_speech_stopped")

    def first_ai_audio(self) -> None:
        """Stop it at the first byte of audio back — the number the caller feels."""
        if self._turn_started is None:
            return
        latency_ms = (time.monotonic() - self._turn_started) * 1000
        self.latencies_ms.append(latency_ms)
        self._turn_started = None
        self.event("response_latency", ms=round(latency_ms, 1))

    def transcript(self, speaker: str, text: str) -> None:
        self.event("transcript", speaker=speaker, text=text)

    def close(self, reason: str, barge_ins: int) -> dict:
        duration = time.monotonic() - self.started
        summary = {
            "call_sid": self.call_sid,
            **self.meta,
            "duration_s": round(duration, 1),
            "reason": reason,
            "barge_ins": barge_ins,
            "turns": len(self.latencies_ms),
            "latency_ms": _summarise(self.latencies_ms),
            "estimated_cost_usd": round(
                (self.caller_seconds * AUDIO_TOKENS_PER_SECOND * COST_IN_PER_1M
                 + self.ai_seconds * AUDIO_TOKENS_PER_SECOND * COST_OUT_PER_1M)
                / 1_000_000,
                4,
            ),
        }
        self.event("call_ended", **summary)
        self._fh.close()
        return summary


def _summarise(values: list[float]) -> dict | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        "min": round(ordered[0], 1),
        "median": round(ordered[len(ordered) // 2], 1),
        "max": round(ordered[-1], 1),
    }
