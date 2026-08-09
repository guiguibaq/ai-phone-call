"""`uv run call` — start the server, place the call, tear the server down.

Leave `cloudflared` running in its own terminal; it is long-lived and stable.
What was error-prone was the other two steps, because the server reads config
exactly once at startup: edit CONTACT, PROMPT or the tunnel URL in .env and the
running server keeps the old value, silently, until you remember to restart it.

Starting the server fresh for each call removes that window entirely — whatever
is in .env when you type the command is what the call uses. The cost is a couple
of seconds per call and one shared log stream.

`--tunnel` additionally manages cloudflared, for a genuinely one-command run at
the price of a ~13s cold start and a new hostname each time.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

from .config import get_settings

TUNNEL_URL = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")
TUNNEL_TIMEOUT = 40
HEALTH_TIMEOUT = 40
PROPAGATION_GRACE = 5
TERMINAL_STATES = {"completed", "failed", "busy", "no-answer", "canceled"}


def _pick_port(preferred: int) -> int:
    """Use the configured port if free, else any free one.

    Keeps this command usable while a manual `uv run serve` is still up —
    nothing else depends on the number, since the tunnel points at whatever we
    choose and the public URL is passed through the environment.
    """
    import socket

    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            pass
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        chosen = probe.getsockname()[1]
    print(f"  port {preferred} is busy, using {chosen}")
    return chosen


class Orchestrator:
    def __init__(self, settings) -> None:
        self.settings = settings
        self.port = settings.port
        self.tunnel: subprocess.Popen | None = None
        self.server: subprocess.Popen | None = None
        self.public_url: str | None = None

    # --- lifecycle ------------------------------------------------------

    def start_tunnel(self) -> str:
        if not shutil.which("cloudflared"):
            raise RuntimeError(
                "cloudflared not found. Install it (brew install cloudflared), "
                "or use the three-terminal setup in GETTING_STARTED.md."
            )
        self.port = _pick_port(self.settings.port)
        print("starting tunnel...")
        self.tunnel = subprocess.Popen(
            ["cloudflared", "tunnel", "--url", f"http://127.0.0.1:{self.port}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + TUNNEL_TIMEOUT
        while time.monotonic() < deadline:
            line = self.tunnel.stderr.readline()
            if not line:
                if self.tunnel.poll() is not None:
                    raise RuntimeError("cloudflared exited before printing a URL")
                continue
            match = TUNNEL_URL.search(line)
            if match:
                self.public_url = match.group().decode()
                print(f"  tunnel: {self.public_url}")
                return self.public_url
        raise RuntimeError(f"no tunnel URL within {TUNNEL_TIMEOUT}s")

    def use_existing_tunnel(self) -> str:
        """Default path: cloudflared is already running in its own terminal."""
        url = self.settings.public_base_url
        if not url:
            raise RuntimeError(
                "PUBLIC_BASE_URL is empty. Either start a tunnel and paste its "
                "URL into .env:\n"
                f"  cloudflared tunnel --url http://localhost:{self.settings.port}\n"
                "or let this command manage one for you with --tunnel."
            )
        self.public_url = url
        # Reuse the configured port: the running tunnel points at it.
        self.port = self.settings.port
        print(f"using tunnel from .env: {url}")
        return url

    def start_server(self, overrides: dict[str, str] | None = None) -> None:
        """Env vars outrank .env in pydantic-settings, so the tunnel URL and any
        CLI overrides reach the server without anyone editing a file.

        This is why --contact and --prompt work here but not for `place-call`:
        this command starts the server, so it gets to configure it.
        """
        print("starting server...")
        env = os.environ | {"PUBLIC_BASE_URL": self.public_url} | (overrides or {})
        self.server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "aiphone.server:app",
             "--host", "127.0.0.1", "--port", str(self.port)],
            env=env,
        )
        deadline = time.monotonic() + HEALTH_TIMEOUT
        while time.monotonic() < deadline:
            if self.server.poll() is not None:
                raise RuntimeError("server exited during startup")
            try:
                url = f"http://127.0.0.1:{self.port}/health"
                with urllib.request.urlopen(url, timeout=2) as response:
                    health = json.load(response)
                if health.get("public_base_url") == self.public_url:
                    print("  server ready")
                    return
            except (urllib.error.URLError, OSError, json.JSONDecodeError):
                pass
            time.sleep(0.4)
        raise RuntimeError(f"server not healthy within {HEALTH_TIMEOUT}s")

    def check_public_reachable(self, grace: float = PROPAGATION_GRACE) -> bool:
        """Verify the tunnel actually reaches this server before we dial.

        Two failures look different and deserve different treatment:

        * An HTTP error from Cloudflare (502 in particular) is conclusive — the
          edge is up but the tunnel is not carrying traffic to us, usually
          because a long-running quick tunnel has dropped its connection.
          Dialling into that wastes a call and reports nothing useful, so it is
          fatal.
        * A DNS or connection failure is not conclusive. A freshly-minted
          hostname needs seconds to propagate, and querying too early returns
          NXDOMAIN which macOS then caches as a negative result for far longer.
          Twilio resolves independently of this machine, so that only warns.
        """
        if grace:
            time.sleep(grace)

        last_http_error = None
        for attempt in range(2):
            try:
                with urllib.request.urlopen(
                    f"{self.public_url}/health", timeout=8
                ) as response:
                    if json.load(response).get("ok"):
                        print("  tunnel reachable")
                        return True
            except urllib.error.HTTPError as exc:
                last_http_error = exc.code
            except (urllib.error.URLError, OSError, json.JSONDecodeError):
                pass
            if attempt == 0:
                time.sleep(grace or 1.5)

        if last_http_error:
            raise RuntimeError(
                f"{self.public_url}/health returned HTTP {last_http_error}.\n"
                "The tunnel is up at Cloudflare but not reaching this server — "
                "quick tunnels drop after a while. Restart cloudflared, put the "
                "new URL in PUBLIC_BASE_URL, and try again (or use --tunnel)."
            )
        print(
            "  note: could not reach the tunnel from here yet. Local DNS may "
            "just be caching; Twilio resolves independently, so dialling anyway."
        )
        return False

    def shutdown(self) -> None:
        for name, process in (("server", self.server), ("tunnel", self.tunnel)):
            if process is None or process.poll() is not None:
                continue
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            print(f"  stopped {name}")


def _wait_for_call(client, call_sid: str, limit: int) -> str:
    """Block until Twilio reports the call finished, so teardown doesn't cut it
    off mid-conversation."""
    deadline = time.monotonic() + limit + 60
    status = "queued"
    while time.monotonic() < deadline:
        time.sleep(3)
        status = client.calls(call_sid).fetch().status
        if status in TERMINAL_STATES:
            return status
    return status


def _parse_args(settings, argv: list[str] | None = None):
    parser = argparse.ArgumentParser(
        prog="call",
        description="Start the server, place one call, tear the server down.",
    )
    parser.add_argument(
        "--contact", help="Key from contacts.toml. See --list.")
    parser.add_argument(
        "--prompt", help="Scenario from prompts.toml. See --list.")

    # Requiring one of these explicitly is the point: there is no default that
    # could ring a real person because you forgot a flag.
    target = parser.add_mutually_exclusive_group()
    target.add_argument(
        "--dry-run", action="store_true",
        help="Dial TEST_NUMBER instead, using the real contact's prompt.")
    target.add_argument(
        "--run", action="store_true",
        help="Dial the contact for real.")

    parser.add_argument(
        "--record", action="store_true",
        help="Record the call to a stereo WAV. Off unless passed.")
    parser.add_argument(
        "--tunnel", action="store_true",
        help="Also start and stop cloudflared (~13s). Default assumes one is "
             "already running and PUBLIC_BASE_URL points at it.")
    parser.add_argument(
        "--list", action="store_true", help="List contacts and prompts, then exit.")

    args = parser.parse_args(argv)
    if args.list:
        return args
    if not (args.dry_run or args.run):
        parser.error(
            "choose --dry-run (calls TEST_NUMBER) or --run (calls the contact). "
            "There is deliberately no default.")
    missing = [n for n, v in (("--contact", args.contact), ("--prompt", args.prompt))
               if not v]
    if missing:
        parser.error(
            f"{' and '.join(missing)} required. Who you call and what you say "
            "are per-call choices, not settings — see --list.")
    return args


def main() -> int:
    from twilio.base.exceptions import TwilioRestException
    from twilio.rest import Client

    from .place_call import _resolve_destination, _print_listing

    settings = get_settings()
    args = _parse_args(settings, sys.argv[1:] or ["--help"])

    if args.list:
        _print_listing(settings)
        return 0

    # Resolve the contact even for a dry run: we want their persona and prompt,
    # just not their phone ringing.
    try:
        real_number, contact = _resolve_destination(
            settings, ["--contact", args.contact])
    except (FileNotFoundError, KeyError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.dry_run:
        if not settings.test_number:
            print("TEST_NUMBER is not set in .env; --dry-run needs somewhere "
                  "safe to call.", file=sys.stderr)
            return 1
        destination = settings.test_number
    else:
        destination = real_number

    if args.record and args.run:
        print(
            f"About to RECORD a live call to {destination}.\n"
            "Consent rules for recording vary by jurisdiction, and in many it "
            "is a criminal offence without it. The spoken disclosure will say "
            "the call is recorded."
        )
        if input("Have they agreed to be recorded? [y/N] ").strip().lower() != "y":
            return 1

    orchestrator = Orchestrator(settings)
    interrupted = False

    def on_sigint(*_):
        nonlocal interrupted
        interrupted = True
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, on_sigint)

    try:
        if args.tunnel:
            orchestrator.start_tunnel()
        else:
            orchestrator.use_existing_tunnel()
        orchestrator.start_server(overrides={
            "CONTACT": args.contact,
            "PROMPT": args.prompt,
            "RECORD_AUDIO": "true" if args.record else "false",
        })
        orchestrator.check_public_reachable(
            grace=PROPAGATION_GRACE if args.tunnel else 0)

        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        params = {
            "to": destination,
            "from_": settings.twilio_caller_id,
            "url": f"{orchestrator.public_url}/twiml",
        }
        if not settings.twilio_trial:
            params["method"] = "POST"
            params["time_limit"] = settings.max_call_seconds

        who = f"{contact.name} ({contact.key})" if contact else "target"
        mode = "DRY RUN" if args.dry_run else "LIVE"
        rec = " RECORDING" if args.record else ""
        print(f"\n[{mode}{rec}] prompt '{args.prompt}' as {who}")
        print(f"  dialling {destination}"
              + (f"  (not {real_number})" if args.dry_run else ""))

        call = client.calls.create(**params)
        print(f"  call SID: {call.sid}   (Ctrl-C to tear down)\n")

        status = _wait_for_call(client, call.sid, settings.max_call_seconds)
        print(f"\ncall {status}")
    except KeyboardInterrupt:
        print("\ninterrupted")
    except TwilioRestException as exc:
        print(f"Twilio rejected the call: {exc.msg}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    finally:
        orchestrator.shutdown()

    return 130 if interrupted else 0
