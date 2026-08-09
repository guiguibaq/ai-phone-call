# Nestor — the AI in the phone

<img src="https://i0.wp.com/tintinomania.com/wp-content/uploads/2017/12/nestor-t%C3%A9l%C3%A9phone.jpg?w=468&ssl=1" alt="Nestor answering the telephone" width="360">

A research spike: can an AI hold a real phone conversation, and how does it feel
on the other end? Twilio places the call, the OpenAI Realtime API supplies the
voice, and this repo is the ~1,900 lines in between — instrumented so every frame,
transcript line and latency number is observable and replayable.

New here? Start with **[GETTING_STARTED.md](GETTING_STARTED.md)** — accounts,
setup and the traps, in order. [ARCHITECTURE.md](ARCHITECTURE.md) explains how it
works and why.

## Before your first call

Two defaults worth keeping. An AI disclosure is spoken by Twilio in the TwiML
(`DISCLOSURE_TEMPLATE`) *before* the model connects — deliberately not left to
the prompt, where it could be paraphrased away or injected out. And
recording is off unless you pass `--record`, which also appends a recording
notice to that disclosure and asks you to confirm consent on a live call.

Rules on disclosing AI callers, automated calling and call recording vary by
jurisdiction and change often — EU AI Act art. 50, French art. 226-1, US federal
and state law, TCPA. Check what applies where you and the person you're calling
are. The author isn't responsible for how you use this.

## Setup

```bash
uv sync
cp .env.example .env                    # then fill it in
cp contacts.example.toml contacts.toml
cp prompts.toml.example prompts.toml  # who to call
uv run pytest                           # no network, no accounts needed
```

See [GETTING_STARTED.md](GETTING_STARTED.md) for the Twilio and OpenAI accounts.
One thing worth knowing up front: **upgrade the Twilio account before you start**
— trial accounts can't use Media Streams at all, and fail silently when you try.

## Running a call

```bash
uv run serve                                        # terminal 1
cloudflared tunnel --url http://localhost:8000      # terminal 2 → copy the URL
                                                    #   into PUBLIC_BASE_URL
uv run place-call                                   # terminal 3
uv run hangup                                       # killswitch, any time
```

Make the first call to **your own** number. You hear how it actually sounds,
there is no consent question, and audio glitches get debugged on your own phone
rather than someone else's.

## Iterating without spending money

Most work doesn't need a phone, or an OpenAI key, at all:

```bash
uv run pytest                                   # barge-in machine, codec, recorder

# Full loop offline, in three terminals:
uv run python scripts/mock_openai.py --interrupt-at 2.0
REALTIME_URL=ws://127.0.0.1:8078 uv run serve
uv run python scripts/fake_twilio.py --wav samples/hello.wav --token "$STREAM_TOKEN"
```

`fake_twilio.py` speaks the Media Streams protocol at the server and simulates
Twilio's playback clock — audio drains at 8 kB/s and marks are echoed only once a
chunk would genuinely have been heard. `mock_openai.py` stands in for the Realtime
API and barges in on a timer. Together they reproduce the interruption case
faithfully: with 5 s of audio streamed and 2 s heard, you should see

```
mock: truncate item_1 at 2000ms          # the boundary the caller actually heard
[clear] dropped 2860 ms unplayed         # what Twilio threw away
```

If that first number ever equals the full audio length, the barge-in accounting
has regressed.

`recordings/fake_reply.wav` should be a 500 Hz tone — the mock emits one rather
than silence, so that a silent file means a genuine fault rather than an
ambiguity. For the stereo call recording alongside it, pass `--record`.

## How it works

```
place-call ──REST──> Twilio ──dials──> phone         [verified caller ID]
                       │
                 answers│
      POST /twiml <─────┘                            [signature-validated]
          └─> <Say> disclosure </Say>
              <Connect><Stream url="wss://…/media-stream?token=…">
                       │
                 mu-law 8 kHz, 20 ms frames, base64
                       ▼
                   bridge.py ──── bytes, unmodified ────> OpenAI Realtime
                       ├─> recorder.py   stereo WAV, caller L / AI R
                       └─> telemetry.py  JSONL transcripts + latency
```

**Barge-in needs care** (`playback.py`). Audio is
streamed to Twilio much faster than realtime, so when the human interrupts there
is usually a second or more already sent but still sitting unplayed in Twilio's
buffer. The model knows it was cut off; it has no idea how much was *heard*. So
each chunk is marked on the way out, Twilio echoes the mark once that chunk has
truly played, and an interruption truncates the model's context at that confirmed
boundary. Truncate at what you sent instead and the model will confidently refer
back to sentences nobody ever heard.

## Licence

MIT — see [LICENSE](LICENSE).
