"""Killswitch. `uv run hangup <call_sid>`, or no argument to end every live call."""

import sys

from twilio.rest import Client

from .config import get_settings


def hangup(call_sid: str) -> None:
    settings = get_settings()
    client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
    client.calls(call_sid).update(status="completed")
    print(f"Hung up {call_sid}")


def main() -> int:
    settings = get_settings()
    if len(sys.argv) > 1:
        hangup(sys.argv[1])
        return 0

    client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
    live = list(client.calls.list(status="in-progress", limit=20))
    if not live:
        print("No calls in progress.")
        return 0
    for call in live:
        client.calls(call.sid).update(status="completed")
        print(f"Hung up {call.sid} ({call.to})")
    return 0
