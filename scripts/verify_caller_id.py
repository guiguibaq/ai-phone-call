"""One-time: verify a number so Twilio will show it as your caller ID.

Twilio calls the number and asks for a six-digit code, which it prints here.
Verification only grants use as an outbound caller ID — inbound calls to that
number keep routing through your normal carrier.

    uv run python scripts/verify_caller_id.py +33XXXXXXXXX
"""

import sys

from twilio.base.exceptions import TwilioException, TwilioRestException
from twilio.rest import Client

from aiphone.config import get_settings

CONSOLE_URL = "https://console.twilio.com/us1/develop/phone-numbers/manage/verified"

BLOCKED = f"""\
Twilio refused the caller-ID API (error 20003, "policy evaluation failed").

This is not a credentials problem — it is Twilio gating programmatic caller-ID
verification on new and trial accounts, because it is a spoofing vector. Do it
in the Console instead:

  {CONSOLE_URL}

The number you signed up with is often verified there already."""


def main() -> int:
    settings = get_settings()
    number = sys.argv[1] if len(sys.argv) > 1 else settings.twilio_caller_id
    client = Client(settings.twilio_account_sid, settings.twilio_auth_token)

    try:
        if client.outgoing_caller_ids.list(phone_number=number):
            print(f"{number} is already verified.")
            return 0
        request = client.validation_requests.create(phone_number=number)
    except (TwilioRestException, TwilioException) as exc:
        if "20003" in str(exc) or getattr(exc, "status", None) == 401:
            print(BLOCKED, file=sys.stderr)
        else:
            print(f"Twilio rejected the request: {exc}", file=sys.stderr)
        return 1

    print(f"Twilio is calling {number}.")
    print(f"When prompted, enter: {request.validation_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
