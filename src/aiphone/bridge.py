"""The relay: Twilio Media Streams <-> OpenAI Realtime.

Both ends speak G.711 mu-law at 8 kHz, so audio payloads are forwarded verbatim
in both directions — the base64 string Twilio sends is the base64 string OpenAI
receives. Nothing on the hot path decodes audio; recording and metrics consume a
copy off to the side so they cannot add jitter to the call.
"""

import asyncio
import base64
import json
import time
from pathlib import Path

import websockets
from fastapi import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect as ws_connect

from . import mulaw
from .config import Settings
from .playback import PlaybackTracker
from .recorder import StereoRecorder
from .session import build_greeting, build_session_update
from .telemetry import CallLog

async def open_openai_session(settings: Settings):
    """Open a Realtime socket and apply the session config.

    Split out so it can be started while Twilio is still speaking the TwiML
    <Say>: the handshake and session.update then overlap with audio the caller
    is already hearing, instead of adding silence after it.
    """
    url = f"{settings.realtime_url}?model={settings.realtime_model}"
    headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
    openai_ws = await ws_connect(url, additional_headers=headers)
    await openai_ws.send(json.dumps(build_session_update(settings)))
    return openai_ws


class CallBridge:
    def __init__(
        self,
        twilio_ws: WebSocket,
        settings: Settings,
        call_sid: str,
        openai_ws=None,
    ):
        self.twilio_ws = twilio_ws
        self.settings = settings
        self.call_sid = call_sid
        # A session pre-warmed during the <Say>, if one was ready in time.
        self.openai_ws = openai_ws
        self.stream_sid: str | None = None
        # Messages the server already consumed while authenticating from the
        # start event; they must be replayed before reading the socket.
        self.pending: list[dict] = []
        # Audio generated before Twilio told us the streamSid.
        self._pre_stream_audio: list[dict] = []
        self.playback = PlaybackTracker()
        self.recorder: StereoRecorder | None = None
        self.log = CallLog(
            Path(settings.recordings_dir) / f"{call_sid}.jsonl",
            call_sid,
            meta={
                "model": settings.realtime_model,
                "voice": settings.voice,
                "turn_detection": settings.turn_detection,
                "language": settings.language or "auto",
                "contact": settings.contact or "(none)",
            },
        )
        self._stop = asyncio.Event()
        self._reason = "completed"

    async def run(self) -> dict:
        try:
            openai_ws = self.openai_ws
            if openai_ws is None:
                openai_ws = await open_openai_session(self.settings)
            else:
                self.log.event("session_prewarmed")
            try:
                await openai_ws.send(json.dumps(build_greeting()))
                await self._pump(openai_ws)
            finally:
                await openai_ws.close()
        except Exception as exc:  # noqa: BLE001 - always want the reason logged
            self._reason = f"error: {type(exc).__name__}: {exc}"
            self.log.event("bridge_error", detail=str(exc))
        finally:
            if self.recorder:
                self.recorder.close()
                self.log.event("recording_saved", path=str(self.recorder.path))
        return self.log.close(self._reason, self.playback.barge_in_count)

    async def _pump(self, openai_ws) -> None:
        tasks = [
            asyncio.create_task(self._from_twilio(openai_ws)),
            asyncio.create_task(self._from_openai(openai_ws)),
            asyncio.create_task(self._watchdog()),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _watchdog(self) -> None:
        """A hung websocket is a call that never ends, at ~$0.30/min."""
        try:
            await asyncio.wait_for(
                self._stop.wait(), timeout=self.settings.max_call_seconds
            )
        except asyncio.TimeoutError:
            self._reason = "max_duration_reached"
            self.log.event("watchdog_hangup", limit_s=self.settings.max_call_seconds)

    # --- Twilio -> OpenAI -------------------------------------------------

    async def _from_twilio(self, openai_ws) -> None:
        try:
            while True:
                if self.pending:
                    message = self.pending.pop(0)
                else:
                    message = json.loads(await self.twilio_ws.receive_text())
                event = message.get("event")

                if event == "start":
                    self._on_start(message)
                    await self._flush_pre_stream_audio()
                elif event == "media":
                    payload = message["media"]["payload"]
                    await openai_ws.send(
                        json.dumps(
                            {"type": "input_audio_buffer.append", "audio": payload}
                        )
                    )
                    self._record_caller(payload)
                elif event == "mark":
                    self.playback.on_mark(message["mark"]["name"])
                elif event == "stop":
                    self._reason = "caller_hung_up"
                    self.log.event("twilio_stop")
                    return
        except (WebSocketDisconnect, RuntimeError):
            self._reason = "caller_hung_up"
        finally:
            self._stop.set()

    async def _flush_pre_stream_audio(self) -> None:
        """Release audio held while we were waiting for the streamSid."""
        held, self._pre_stream_audio = self._pre_stream_audio, []
        if held:
            self.log.event("greeting_prebuffered", chunks=len(held))
        for event in held:
            await self._send_audio(event)

    def _on_start(self, message: dict) -> None:
        start = message["start"]
        self.stream_sid = start["streamSid"]
        self.log.event(
            "stream_started",
            stream_sid=self.stream_sid,
            twilio_call_sid=start.get("callSid"),
        )
        if self.settings.record_audio:
            path = Path(self.settings.recordings_dir) / f"{self.call_sid}.wav"
            self.recorder = StereoRecorder(path)
            self.log.event("recording_started", path=str(path))

    def _record_caller(self, payload: str) -> None:
        audio = base64.b64decode(payload)
        self.log.caller_seconds += len(audio) / (mulaw.BYTES_PER_MS * 1000)
        if self.recorder:
            self.recorder.add_caller_audio(audio)

    # --- OpenAI -> Twilio -------------------------------------------------

    async def _from_openai(self, openai_ws) -> None:
        try:
            async for raw in openai_ws:
                event = json.loads(raw)
                kind = event.get("type")

                if kind == "response.output_audio.delta":
                    await self._send_audio(event)
                elif kind == "input_audio_buffer.speech_started":
                    await self._on_barge_in(openai_ws)
                elif kind == "input_audio_buffer.speech_stopped":
                    self.log.caller_stopped_speaking()
                elif kind == "conversation.item.input_audio_transcription.completed":
                    self.log.transcript("caller", event.get("transcript", ""))
                elif kind == "response.output_audio_transcript.done":
                    self.log.transcript("ai", event.get("transcript", ""))
                elif kind == "response.done":
                    self.playback.on_response_done()
                elif kind == "error":
                    self.log.event("openai_error", detail=event.get("error"))
        except websockets.exceptions.ConnectionClosed:
            self._reason = "openai_disconnected"
        finally:
            self._stop.set()

    async def _send_audio(self, event: dict) -> None:
        if not self.stream_sid:
            # The greeting is requested as soon as OpenAI connects, which can
            # beat Twilio's start event. Hold the audio rather than dropping it,
            # or the caller loses the first words.
            self._pre_stream_audio.append(event)
            return
        payload = event["delta"]
        item_id = event.get("item_id", "unknown")
        audio = base64.b64decode(payload)

        self.log.first_ai_audio()
        self.log.ai_seconds += len(audio) / (mulaw.BYTES_PER_MS * 1000)

        await self.twilio_ws.send_text(
            json.dumps(
                {
                    "event": "media",
                    "streamSid": self.stream_sid,
                    "media": {"payload": payload},
                }
            )
        )
        # Mark it so Twilio can tell us when this chunk has actually played.
        mark = self.playback.on_audio_sent(item_id, audio)
        await self.twilio_ws.send_text(
            json.dumps(
                {
                    "event": "mark",
                    "streamSid": self.stream_sid,
                    "mark": {"name": mark},
                }
            )
        )
        if self.recorder:
            self.recorder.add_ai_audio(audio)

    async def _on_barge_in(self, openai_ws) -> None:
        """Human started talking over the AI. Discard what they will never hear,
        then trim the model's context to match."""
        truncation = self.playback.on_interrupt()
        if truncation is None:
            return

        if self.stream_sid:
            await self.twilio_ws.send_text(
                json.dumps({"event": "clear", "streamSid": self.stream_sid})
            )
        await openai_ws.send(json.dumps(truncation.to_event()))
        if self.recorder:
            self.recorder.drop_pending_ai()

        self.log.event(
            "barge_in",
            truncated_at_ms=truncation.audio_end_ms,
            item_id=truncation.item_id,
        )
