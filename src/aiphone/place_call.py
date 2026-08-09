"""Place the outbound call.

    uv run place-call                 # dials the CONTACT from .env
    uv run place-call --to +33...     # dials a number directly
"""

import argparse
import sys

from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client

from .config import get_settings


def _preflight(settings, contact: str = "", prompt: str = "") -> bool:
    """Catch the failure that wastes a call: a tunnel URL in .env that the
    running server never picked up, or a tunnel that has since moved.

    Config is read once at startup, so editing .env after `uv run serve` leaves
    the server signing and advertising the old address while everything else
    looks fine.
    """
    import json
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(
            f"{settings.public_base_url}/health", timeout=10
        ) as response:
            health = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(
            f"Cannot reach {settings.public_base_url}/health ({exc}).\n"
            "The tunnel is down or PUBLIC_BASE_URL is wrong. Twilio would fail "
            "the same way.",
            file=sys.stderr,
        )
        return False

    running = health.get("public_base_url")
    if running and running != settings.public_base_url:
        print(
            "The server is running with a different PUBLIC_BASE_URL:\n"
            f"  server : {running}\n"
            f"  .env   : {settings.public_base_url}\n"
            "Restart it (Ctrl-C, `uv run serve`) — config is only read at startup.",
            file=sys.stderr,
        )
        return False

    # The server builds the prompt from the CONTACT and PROMPT it was started
    # with. If those disagree with what we are dialling, we would ring one
    # person and introduce another.
    server_contact = health.get("contact") or ""
    server_prompt = health.get("prompt") or ""

    if not server_contact or not server_prompt:
        print(
            "The server was started without CONTACT and PROMPT. Restart it as:\n"
            f"  CONTACT={contact or '<key>'} PROMPT={prompt or '<key>'} uv run serve\n"
            "or use `uv run call`, which sets them for you.",
            file=sys.stderr,
        )
        return False

    for label, wanted, running in (
        ("contact", contact, server_contact),
        ("prompt", prompt, server_prompt),
    ):
        if wanted and wanted != running:
            print(
                f"The server is running a different {label}:\n"
                f"  server : {running}\n"
                f"  wanted : {wanted}\n"
                f"Restart it with CONTACT={contact} PROMPT={prompt}, or use "
                "`uv run call`.",
                file=sys.stderr,
            )
            return False

    if not health.get("signature_validation", True):
        print("note: Twilio signature validation is disabled")

    if health.get("recording"):
        # The server was started with RECORD_AUDIO=true; this is the last point
        # at which someone can stop an unwanted recording.
        print(f"The server will RECORD this call to {settings.recordings_dir}/.")
        if input("Have they agreed to be recorded? [y/N] ").strip().lower() != "y":
            return False

    print(f"  server: contact={server_contact} prompt={server_prompt}"
          f"{' recording' if health.get('recording') else ''}")
    return True


def _print_listing(settings) -> None:
    """Shared by `place-call --list` and `call --list`."""
    from .contacts import load_contacts
    from .prompts import available, load_prompt

    print("CONTACTS")
    for key, contact in sorted(load_contacts(settings.contacts_file).items()):
        marker = "*" if key == settings.contact else " "
        print(f" {marker} {key:<12} {contact.name:<10} {contact.phone:<16} "
              f"{contact.interest}")
    print("\nPROMPTS")
    for name in available(settings.prompts_file):
        marker = "*" if name == settings.prompt else " "
        try:
            summary = load_prompt(name, settings.prompts_file).description
        except (FileNotFoundError, ValueError) as exc:
            summary = f"BROKEN: {exc}"
        print(f" {marker} {name:<18} {summary}")
    print("\n * = current CONTACT / PROMPT in .env")


def _resolve_destination(settings, argv: list[str] | None = None):
    """Work out who to dial. Shared with `uv run call`.

    Returns (number, contact_or_None). Resolving both in one place keeps the
    number and the prompt describing the same person.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--contact", default=settings.contact)
    parser.add_argument("--to", default=None)
    args, _ = parser.parse_known_args(argv)

    if args.to:
        return args.to, None

    contact = settings.model_copy(update={"contact": args.contact}).resolve_contact()
    if contact is not None:
        return contact.phone, contact
    raise ValueError(
        "No contact selected. Set CONTACT in .env, pass --contact <key>, or "
        "give --to <number>. See `uv run place-call --list`."
    )


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Place an AI phone call.")
    parser.add_argument(
        "--contact",
        help="Key from contacts.toml — must match what the server was started "
        "with. `uv run call` avoids this by starting the server itself.",
    )
    parser.add_argument("--prompt", help="Scenario the server was started with.")
    parser.add_argument("--to", default=None, help="E.164 number, bypassing contacts")
    parser.add_argument(
        "--list", action="store_true", help="List contacts and exit"
    )
    args = parser.parse_args()

    if args.list:
        from .contacts import load_contacts
        from .prompts import available, load_prompt

        print("CONTACTS")
        for key, contact in sorted(load_contacts(settings.contacts_file).items()):
            marker = "*" if key == settings.contact else " "
            print(f" {marker} {key:<12} {contact.name:<10} {contact.phone:<16} "
                  f"{contact.interest}")
        print("\nPROMPTS")
        for name in available(settings.prompts_file):
            marker = "*" if name == settings.prompt else " "
            try:
                summary = load_prompt(name, settings.prompts_file).description
            except (FileNotFoundError, ValueError) as exc:
                summary = f"BROKEN: {exc}"
            print(f" {marker} {name:<18} {summary}")
        print("\n * = current CONTACT / PROMPT in .env")
        return 0

    try:
        args.to, contact = _resolve_destination(settings, sys.argv[1:])
    except (FileNotFoundError, KeyError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1

    if not settings.public_base_url:
        print(
            "PUBLIC_BASE_URL is empty. Start a tunnel first:\n"
            "  cloudflared tunnel --url http://localhost:8000\n"
            "then put the https:// origin it prints into .env",
            file=sys.stderr,
        )
        return 1

    if not _preflight(settings, args.contact or "", args.prompt or ""):
        return 1

    # Trial accounts reject every parameter beyond these three.
    params = {
        "to": args.to,
        "from_": settings.twilio_caller_id,
        "url": f"{settings.public_base_url}/twiml",
    }
    if not settings.twilio_trial:
        # POST is Twilio's default anyway; explicit once we're allowed to say so.
        params["method"] = "POST"
        # Hard server-side cap, independent of our own watchdog.
        params["time_limit"] = settings.max_call_seconds
    if settings.enable_amd and not settings.twilio_trial:
        # Don't hold a conversation with a voicemail greeting. Billed add-on,
        # rejected outright on trial accounts.
        params |= {
            "machine_detection": "DetectMessageEnd",
            "async_amd": True,
            "async_amd_status_callback": f"{settings.public_base_url}/amd",
            "async_amd_status_callback_method": "POST",
        }

    client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
    try:
        call = client.calls.create(**params)
    except TwilioRestException as exc:
        print(f"Twilio rejected the call: {exc.msg}", file=sys.stderr)
        if exc.code == 21210:
            print(
                f"\n{settings.twilio_caller_id} is not a verified caller ID.\n"
                "Run: uv run python scripts/verify_caller_id.py",
                file=sys.stderr,
            )
        return 1

    who = f"{contact.name} ({contact.key})" if contact else args.to
    print(f"Calling {who} on {args.to} as {settings.twilio_caller_id}")
    print(f"  call SID: {call.sid}")
    if settings.twilio_trial:
        print(
            f"  trial account: Twilio's own TimeLimit is unavailable, so the "
            f"{settings.max_call_seconds}s cap rests on the local watchdog alone"
        )
    print(f"  hang up:  uv run python -c \"from aiphone.hangup import hangup;"
          f" hangup('{call.sid}')\"")
    return 0
