# Getting started

Toy project to have an AI place calls on your behalf. It links Twilio (for handling the phone connection) to OpenAI (for the AI voice) to your prompt.

Once set up, this is the whole thing:

```bash
cloudflared tunnel --url http://localhost:8000    # leave running
uv run call --contact alex --prompt catchup-dinner --dry-run              # rings you, as a rehearsal
uv run call --contact alex --prompt catchup-dinner --run                  # rings Alex
```

```
[LIVE] prompt 'catchup-dinner' as Alex (alex)
  dialling +33600000001
  call SID: CA1a05a0beccb0a31de2c3e4dc9a6789fa   (Ctrl-C to tear down)

call completed
```

Roughly an hour to get there, most of it waiting on Twilio. Read
[§7 The legal bit](#7-the-legal-bit) before you call anyone but yourself.

---

## 1. Local setup (5 minutes)

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/guiguibaq/nestor.git && cd nestor
uv sync
cp .env.example .env
cp contacts.example.toml contacts.toml
cp prompts.toml.example prompts.toml
brew install cloudflared
uv run pytest                     # 46 tests, no network, no accounts
```

If the tests pass you have a working codebase before spending a cent.

**Try the whole pipeline offline**, with no Twilio and no OpenAI key — three
terminals:

```bash
uv run python scripts/mock_openai.py --interrupt-at 2.0
REALTIME_URL=ws://127.0.0.1:8078 STREAM_TOKEN=dev uv run serve
uv run python scripts/fake_twilio.py --wav samples/hello.wav --token dev
```

You should see `truncate … at 2000ms` and `dropped … ms unplayed`. That's the
barge-in machinery working — see [ARCHITECTURE.md](ARCHITECTURE.md) for why it
matters.

---

## 2. OpenAI account (5 minutes)

1. platform.openai.com → **Billing** → add ~$10. The Realtime API needs a funded
   account; free-tier credit won't do.
2. **API keys** → create one → put it in `OPENAI_API_KEY`.

Model choice, in `REALTIME_MODEL`:

| Model | Cost | When |
|---|---|---|
| `gpt-realtime-2.1` | ~$0.25 / 90s call | Best instruction-following and non-English. Start here. |
| `gpt-realtime-2.1-mini` | ~$0.08 / 90s call | Cheap iteration. Weaker at nuanced pacing rules and at languages other than English. |

`VOICE` accepts `alloy`, `ash`, `ballad`, `coral`, `echo`, `sage`, `shimmer`,
`verse`, `marin`, `cedar`. **`marin` and `cedar` are the current generation** —
the rest sound dated. Telephony crushes everything to 8 kHz, so differences are
smaller on a call than in the browser.

---

## 3. Twilio account (15 minutes)

**Upgrade before you build anything.** This is the one part that will genuinely
waste your time if you skip it: trial accounts cannot use Media Streams at all.
The call connects, plays your disclosure, then hangs up — and the APIs that would
tell you why are *also* trial-gated, so you get no error anywhere. Trials
additionally reject every `calls.create` parameter beyond `To`/`From`/`Url`.
Console → **Billing** → add ~$20 and none of that applies.

Then:

1. **Trust Hub → Customer Profiles → create a Primary Profile.** Choose
   **Individual**, not Business: legal name, address, email, photo ID. Upgrading
   triggers this, and outbound calling is blocked until it shows
   `twilio-approved` — but approval is typically a few minutes.
2. **Get a caller ID.** Verifying a number you already own is free and instant:
   `uv run python scripts/verify_caller_id.py +33XXXXXXXXX`, and Twilio rings it
   with a code. (That API is blocked on trial, which is another reason to
   upgrade first.) Buying a number is the alternative — a **US number** is
   ~$1.15/month with no regulatory bundle, while French, German and UK numbers
   need country-specific bundles with proof of local address.
3. Put the number in `TWILIO_CALLER_ID`, and your **Account SID** and
   **Auth Token** (the *primary* one — Twilio signs webhooks with it) in `.env`.

<details>
<summary>If a call never rings at all</summary>

Some countries restrict presenting a local number as caller ID from a foreign
carrier. France's MAN mechanism (ARCEP, since 1 October 2024) blocks
unauthenticated calls presenting French numbers from abroad, for instance. In
practice a *verified* caller ID goes through fine — but if calls silently never
arrive, check the Twilio console's call log before suspecting your code, and try
a purchased number as a control.
</details>

---

## 4. Make it yours

**`.env`** — who you are, and where dry runs go:

```bash
OWNER_NAME=Your Name           # prompts get {owner}
ASSISTANT_NAME=Alex            # prompts get {assistant}
TEST_NUMBER=+33XXXXXXXXX       # your own phone — where --dry-run calls
DISCLOSURE_TEMPLATE=This is an automated call from {assistant}, {owner}'s AI assistant.
```

**`contacts.toml`** — one table per person. Gitignored, because it holds other
people's numbers.

```toml
[alex]
name = "Alex"
phone = "+33600000001"          # E.164, must start with +
interest = "how the new job is going"
```

`interest` is dropped into the prompt verbatim, so write it as you'd say it.

**`prompts.toml`** — gitignored, like `contacts.toml`, because real call scripts
name real people and real plans. `prompts.toml.example` is the committed
template.

`[shared].template` is the wrapper (persona, pacing rules, narrowband advice)
with an `{agenda}` slot; each `[prompts.<key>]` supplies only that scenario's
numbered steps. Editing the wrapper changes every scenario at once, which is the
point. A scenario needing its own persona — a different language, say — sets
`standalone = true` and replaces the wrapper entirely.

The three shipped prompts are *examples* built around one errand (arranging
dinner). Rewrite the agendas for your own research question. Placeholders:
`{owner}`, `{assistant}`, `{friend}`, `{interest}`.

```bash
uv run call --list     # contacts and prompts, * marks the active ones
```

---

## 5. Your first call

Terminal 1, left running all session:

```bash
cloudflared tunnel --url http://localhost:8000
```

Paste the `https://…trycloudflare.com` URL it prints into `PUBLIC_BASE_URL`.
It changes every time cloudflared restarts, which is the only reason that
terminal stays separate.

Terminal 2 — start with a dry run, which rings **your** phone using the real
contact's prompt:

```bash
uv run call --contact alex --prompt catchup-dinner --dry-run
```

Then, when it sounds right:

```bash
uv run call --contact alex --prompt catchup-dinner --run
```

**There is no default.** Omit both flags and it refuses rather than guessing —
the one mistake you can't undo is ringing a real person by accident.

| Flag | Effect |
|---|---|
| `--dry-run` | Dials `TEST_NUMBER`, keeping the contact's name, interest and prompt |
| `--run` | Dials the contact |
| `--contact <key>` | **Required.** Who to call, from contacts.toml |
| `--prompt <key>` | **Required.** Which scenario, from prompts.toml |
| `--record` | Record to a stereo WAV. Off unless passed; asks for confirmation on `--run` |
| `--tunnel` | Also start/stop cloudflared (~13s, new hostname each run) |
| `--list` | Show contacts and prompts |
| Ctrl-C | Hang up and tear down |

`uv run call` starts the server, places the call, waits for it to end, then stops
the server. That's deliberate: **the server reads config once at startup**, so a
long-lived one silently keeps the old `CONTACT`, `PROMPT` or tunnel URL after you
edit `.env`. Starting it per call removes that failure mode — and it's why
`--contact` and `--prompt` work as overrides here at all, since this command gets
to configure the server it launches.

<details>
<summary>Running the server yourself (better when editing the code)</summary>

```bash
CONTACT=alex PROMPT=dinner uv run serve      # add RECORD_AUDIO=true to record
uv run place-call --contact alex --prompt dinner   # terminal 3
uv run hangup                                # killswitch
```

Faster to iterate on `bridge.py` and keeps logs uncluttered, at the cost of
passing CONTACT and PROMPT to the server yourself and restarting it whenever
they change. `place-call` preflights this and refuses to dial if the running
server disagrees with the flags you passed — including dialling one person while
the prompt introduces another.
</details>

---

## 6. What you get back

`recordings/<id>.jsonl` per call: both-side transcripts, per-turn latency from
caller-stopped-speaking to first AI audio, barge-in count, disconnect reason,
estimated cost, and the model/voice/VAD/contact/prompt used — so runs are
comparable.

```bash
cat recordings/*.jsonl | jq -r 'select(.kind=="call_ended") |
  "\(.model)  \(.prompt)  \(.turns) turns  median \(.latency_ms.median)ms"'
```

With `--record`, also `recordings/<id>.wav`: stereo, caller left, AI
right, so barge-ins are visible as channel overlap. Open it with Audacity or
`afplay` — consumer players like Apple Music often won't render 8 kHz mono.

---

## 7. The legal bit

**Two defaults you should keep.** The project speaks an AI disclosure via Twilio
before the model connects (`DISCLOSURE_TEMPLATE`), and recording is off unless
you pass `--record` — at which point a recording notice is appended to that
disclosure automatically, and a live call asks you to confirm consent first.
Both are deliberate, and both are easy to keep.

**Check your own jurisdiction.** Rules on disclosing AI callers, on automated
calling, and on recording vary a lot and change often. This was built under EU
rules — the AI Act requires telling people they're speaking to a machine and on
whose behalf, and French law makes recording without all parties' consent a
criminal offence — but if you're in the US, that's federal *and* state law, with
one-party and all-party consent states differing, plus TCPA restrictions on
automated calls. Look it up for where you and the person you're calling are.
The author isn't responsible for how you use this.

**Call yourself first.** `--dry-run` exists for this. You'll debug audio glitches
on your own phone instead of someone else's, and hear exactly what your
participants would hear.

---

## 8. Tuning the conversation

| Symptom | Setting | Notes |
|---|---|---|
| Long pause after they finish | `TURN_DETECTION=server_vad` + `VAD_SILENCE_MS` | Perceived gap ≈ this + ~700ms inference. 400 is a good start; below 300 it cuts people off. |
| Cut off mid-thought | `TURN_DETECTION=semantic_vad`, `VAD_EAGERNESS=low` | Judges whether a sentence is *finished*, not just silent. Slower but smarter. |
| Talks over background noise | `VAD_THRESHOLD` → 0.6–0.7 | Noise counted as speech means silence never accumulates. |
| Asks three questions at once | `prompts.toml` `[shared].template` | Pacing rules belong in the wrapper. The full model follows them much better than mini. |
| Wrong language | `REALTIME_MODEL`, `LANGUAGE` | Mini is markedly weaker outside English. `LANGUAGE` is a recognition hint, not an output control — say the language in the prompt. |

---

## 9. Known limits

- **One call at a time.** State is per-call, but nothing coordinates concurrent
  ones.
- **Cost estimates are approximate** — derived from published per-token rates,
  not billing. Check against a real invoice.
- **The quick-tunnel URL changes on every restart.** A named Cloudflare tunnel
  gives a fixed hostname if you're doing this often.
- **Latency floor is ~400–500ms perceived**, of which ~700ms is VAD plus
  inference. Human conversational gaps are ~200ms, so it will always feel
  slightly deliberate.

---

## 10. One finding to save you a call

In early testing, two people **hung up** when the AI raised something personal
about them — an accurate detail, correctly recalled. An unknown number plus a
synthetic voice plus *it knows about your trip* reads as surveillance precisely
because it's accurate.

The `dinner` prompt exists as the control: same call, no personal detail. If
you're studying how people react to AI callers, run both and compare — the call
log records which prompt ran. The shared wrapper also tells the model to slow
down and re-identify itself if anyone sounds uncomfortable, and never to push the
agenda over hesitation.
