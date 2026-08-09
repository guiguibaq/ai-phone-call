"""FastAPI app: TwiML webhook, media-stream socket, AMD callback."""

import asyncio
import contextlib
import json
import secrets
import uuid
from xml.sax.saxutils import escape

from fastapi import FastAPI, Form, HTTPException, Request, WebSocket
from fastapi.responses import PlainTextResponse
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from .bridge import CallBridge, open_openai_session
from .config import get_settings

app = FastAPI(title="aiphone")

# Sessions opened during the TwiML <Say>, keyed by call id and claimed when the
# media stream connects. Without this the caller hears silence while we do the
# OpenAI handshake — work that can just as well happen while they're being
# spoken to.
_warm: dict[str, asyncio.Task] = {}
WARM_TTL_SECONDS = 60

# Answering-machine verdicts that mean "nobody is there" — hang up rather than
# perform the whole conversation to a voicemail greeting at full price.
MACHINE_VERDICTS = {"machine_start", "machine_end_beep", "machine_end_silence",
                    "machine_end_other", "fax"}


@app.get("/health")
async def health() -> dict:
    """Also reports the config this process actually loaded, so the caller can
    detect a server still running against a stale tunnel URL."""
    settings = get_settings()
    return {
        "ok": True,
        "public_base_url": settings.public_base_url,
        "signature_validation": settings.validate_twilio_signature,
        "recording": settings.record_audio,
        "contact": settings.contact,
        "prompt": settings.prompt,
    }


@app.post("/twiml")
async def twiml(request: Request) -> PlainTextResponse:
    """Twilio asks what to do when the call is answered.

    The AI disclosure is spoken here, by Twilio, before the model is connected.
    Putting it in the TwiML rather than the prompt makes it deterministic: it
    cannot be paraphrased away, skipped, or prompt-injected out, and this
    response is the compliance record (EU AI Act art. 50).
    """
    settings = get_settings()
    _validate_twilio_signature(request, await request.form())

    call_id = uuid.uuid4().hex[:12]
    _start_prewarm(call_id, settings)
    # escape(): a bare "&" between query parameters is invalid XML, and Twilio
    # answers a document it cannot parse with "an application error has occurred".
    stream_url = escape(
        f"{settings.ws_base_url}/media-stream"
        f"?token={settings.stream_token}&callId={call_id}"
    )
    # The token goes in the URL *and* as a <Parameter>: Twilio has been observed
    # stripping query strings from Stream URLs, in which case the query check
    # fails and the start event carries the only copy.
    return PlainTextResponse(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say>{settings.disclosure}</Say>
  <Connect>
    <Stream url="{stream_url}">
      <Parameter name="callId" value="{call_id}" />
      <Parameter name="token" value="{settings.stream_token}" />
    </Stream>
  </Connect>
</Response>""",
        media_type="application/xml",
    )


@app.post("/amd")
async def amd(CallSid: str = Form(...), AnsweredBy: str = Form(...)) -> dict:
    """Async answering-machine detection result."""
    settings = get_settings()
    if AnsweredBy in MACHINE_VERDICTS:
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        client.calls(CallSid).update(status="completed")
        return {"action": "hung_up", "answered_by": AnsweredBy}
    return {"action": "continue", "answered_by": AnsweredBy}


@app.websocket("/media-stream")
async def media_stream(websocket: WebSocket) -> None:
    """Twilio's audio socket. The tunnel URL is public, so this is gated on a
    shared secret — otherwise anyone who finds it can spend your OpenAI credits."""
    settings = get_settings()
    client = websocket.client.host if websocket.client else "?"
    print(f"\n>>> media-stream connection from {client}")

    if not settings.stream_token:
        print("    REJECTED: STREAM_TOKEN is not set in .env")
        await websocket.close(code=1008)
        return

    await websocket.accept()
    authorised = secrets.compare_digest(
        websocket.query_params.get("token", ""), settings.stream_token
    )

    # Fall back to the <Parameter> copy if the query string didn't survive.
    pending: list[dict] = []
    if not authorised:
        print("    no valid token in query string, checking start event")
        for _ in range(10):
            message = json.loads(await websocket.receive_text())
            pending.append(message)
            if message.get("event") == "start":
                supplied = (
                    message["start"].get("customParameters", {}).get("token", "")
                )
                authorised = secrets.compare_digest(supplied, settings.stream_token)
                break

    if not authorised:
        print("    REJECTED: no valid token in query string or start parameters")
        await websocket.close(code=1008)
        return

    print("    accepted, bridging to OpenAI")
    call_sid = uuid.uuid4().hex[:12]
    openai_ws = await _claim_prewarm(websocket.query_params.get("callId", ""))
    bridge = CallBridge(websocket, settings, call_sid, openai_ws=openai_ws)
    bridge.pending = pending
    summary = await bridge.run()
    print(f"[call {call_sid}] {summary}")


def _start_prewarm(call_id: str, settings) -> None:
    """Begin an OpenAI session now; the caller is still hearing the <Say>."""

    async def warm():
        try:
            return await open_openai_session(settings)
        except Exception as exc:  # noqa: BLE001 - cold connect is a fine fallback
            print(f"    prewarm failed ({exc}); will connect on demand")
            return None

    _warm[call_id] = asyncio.create_task(warm())
    asyncio.create_task(_expire_prewarm(call_id))


async def _claim_prewarm(call_id: str):
    task = _warm.pop(call_id, None)
    if task is None:
        return None
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=10)
    except (asyncio.TimeoutError, Exception):  # noqa: B014
        return None


async def _expire_prewarm(call_id: str) -> None:
    """Close a session nobody claimed, so a failed call can't leak a socket."""
    await asyncio.sleep(WARM_TTL_SECONDS)
    task = _warm.pop(call_id, None)
    if task is None:
        return
    with contextlib.suppress(Exception):
        openai_ws = await task
        if openai_ws is not None:
            await openai_ws.close()


def _validate_twilio_signature(request: Request, form) -> None:
    """Verify the request really came from Twilio.

    Twilio signs the exact URL it requested plus the POST body, so any
    disagreement about that URL — scheme, host, trailing slash — fails the
    check. On failure we retry a few plausible URLs purely to report which one
    *would* have matched, which turns an opaque 403 into a specific fix.
    """
    settings = get_settings()
    if not settings.validate_twilio_signature:
        print("WARNING: Twilio signature validation is DISABLED (see .env)")
        return

    signature = request.headers.get("X-Twilio-Signature", "")
    params = dict(form)
    validator = RequestValidator(settings.twilio_auth_token)

    configured = f"{settings.public_base_url}{request.url.path}"
    if validator.validate(configured, params, signature):
        return

    forwarded_host = request.headers.get("x-forwarded-host") or request.headers.get(
        "host", ""
    )
    candidates = {
        "PUBLIC_BASE_URL + path": configured,
        "as received": str(request.url),
        "forwarded host (https)": f"https://{forwarded_host}{request.url.path}",
        "forwarded host (http)": f"http://{forwarded_host}{request.url.path}",
        "configured, trailing slash trimmed": configured.rstrip("/"),
    }
    matched = [
        label
        for label, url in candidates.items()
        if url and validator.validate(url, params, signature)
    ]

    print("\n--- Twilio signature check FAILED ---")
    print(f"  signature header : {'present' if signature else 'MISSING'}")
    print(f"  validating against: {configured}")
    print(f"  form fields      : {sorted(params)}")
    if not signature:
        print("  headers received :")
        for name, value in request.headers.items():
            shown = value if len(value) < 70 else value[:67] + "..."
            print(f"    {name}: {shown}")
    for label, url in candidates.items():
        print(f"    {'MATCH  ' if label in matched else '       '} {label}: {url}")
    if matched:
        print(f"  -> fix: PUBLIC_BASE_URL should produce '{candidates[matched[0]]}'")
    else:
        print(
            "  -> no URL matched: the auth token is probably wrong. Twilio signs "
            "with the account's PRIMARY auth token — a secondary token "
            "authenticates API calls but will not validate webhooks."
        )
    print("--- end ---\n")

    raise HTTPException(status_code=403, detail="Invalid Twilio signature")


def main() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(app, host=settings.host, port=settings.port)
