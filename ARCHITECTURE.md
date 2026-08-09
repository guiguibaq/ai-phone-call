# Architecture

How this thing actually works, and why it is shaped the way it is. For setup and
day-to-day commands, see [README.md](README.md).

---

## 1. What the system is

A research rig for one question: can an AI hold a real phone conversation, and
what does it feel like on the other end?

Twilio provides telephony. OpenAI's Realtime API provides a native speech-to-speech
model. This repo is the ~1,900 lines in between, and its design goal is not
throughput or uptime — it is **instrumentability**. Every audio frame, transcript
line and latency figure should be observable, and the whole loop should be
replayable offline so that iterating costs nothing.

That priority explains most of the decisions below. It is a laptop behind a
tunnel, not a service, and it is deliberately built that way.

---

## 2. Component map

```mermaid
flowchart TB
    subgraph local["Local machine"]
        CLI["place_call.py<br/>CLI trigger"]
        SRV["server.py<br/>FastAPI"]
        BR["bridge.py<br/>audio relay"]
        PB["playback.py<br/>barge-in accounting"]
        REC["recorder.py<br/>stereo WAV"]
        TEL["telemetry.py<br/>JSONL"]
    end

    subgraph external["External"]
        TW["Twilio Voice"]
        AI["OpenAI Realtime"]
        PH["The phone"]
    end

    TUN["cloudflared tunnel"]

    CLI -->|"REST: calls.create"| TW
    TW -->|dials| PH
    TW -->|"webhook + WebSocket"| TUN
    TUN --> SRV
    SRV --> BR
    BR <-->|"mu-law, verbatim"| AI
    BR --> PB
    BR -.->|off the hot path| REC
    BR -.->|off the hot path| TEL

    classDef ext fill:#f5f0e8,stroke:#8a7a5c,color:#3a3226
    class TW,AI,PH,TUN ext
```

Recording and telemetry hang off the relay by dotted lines on purpose: they never
sit between an inbound frame and its forwarding, so they cannot add jitter to the
call.

---

## 3. The call lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant CLI as place_call.py
    participant TW as Twilio
    participant PH as Phone
    participant SRV as server.py
    participant BR as bridge.py
    participant AI as OpenAI Realtime

    CLI->>TW: calls.create(from=verified ID, time_limit, AMD)
    TW->>PH: ring
    PH-->>TW: answered
    TW->>SRV: POST /twiml  (X-Twilio-Signature)
    SRV->>SRV: validate signature, else 403
    SRV-->>TW: Say(disclosure) + Connect/Stream

    TW->>PH: speaks the AI disclosure
    Note over TW,PH: happens before the model exists

    par Answering-machine detection
        TW->>SRV: POST /amd (AnsweredBy)
        SRV->>TW: hang up if machine
    end

    TW->>SRV: WebSocket /media-stream?token=...
    SRV->>SRV: compare_digest(token), else close 1008
    SRV->>BR: CallBridge.run()
    BR->>AI: connect + session.update (pcmu in/out)
    BR->>AI: response.create (greeting)

    loop conversation
        PH->>TW: caller speech
        TW->>BR: media (base64 mu-law)
        BR->>AI: input_audio_buffer.append
        AI->>BR: response.output_audio.delta
        BR->>TW: media + mark
        TW->>PH: audio plays
        TW->>BR: mark echo (this chunk was heard)
    end

    PH-->>TW: hangs up
    TW->>BR: stop
    Note over BR: JSONL summary written, WAV closed
```

Three details in that flow are load-bearing:

**The disclosure is spoken by Twilio, not by the model** (step 7). It lives in the
TwiML, before the Realtime session is even opened. Put it in the system prompt
instead and it becomes something the model *might* say — paraphrasable, skippable,
and removable by anything the caller says. In the TwiML it is deterministic, and
the webhook response doubles as the compliance record.

**The signature check comes before anything else.** The tunnel URL is public.

**AMD runs in parallel**, asynchronously, so it does not delay the audio path. If
Twilio concludes it reached voicemail, the call is terminated rather than
performing the whole conversation to a greeting at full price.

---

## 4. The audio path

Twilio Media Streams carries **G.711 μ-law, 8 kHz, mono, 20 ms frames,
base64-encoded**. The OpenAI Realtime API speaks the same codec when configured
with `{"type": "audio/pcmu"}`.

So the bridge does no audio processing at all:

```mermaid
flowchart LR
    A["Twilio<br/>base64 mu-law"] -->|verbatim| B["input_audio_buffer.append"]
    C["response.output_audio.delta"] -->|verbatim| D["Twilio media<br/>base64 mu-law"]
```

The base64 string that arrives is the base64 string that leaves. There is no
decode, no resample, no re-encode, and therefore no buffer-management bug and no
added latency in either direction.

This is worth stating plainly because plans for this kind of bridge very often
describe a translation layer — "Twilio sends 8 kHz μ-law, the model wants 24 kHz
PCM, so your script converts between them." That is true only if you leave the
session on its PCM default. Ask for `audio/pcmu` and the entire component
disappears.

μ-law is decoded in exactly two places, both off the live path: `recorder.py`,
which needs linear PCM to write a WAV, and `scripts/fake_twilio.py`, which needs
to encode a WAV *into* μ-law to replay it. `audioop` was removed from the stdlib
in Python 3.13, so `mulaw.py` carries a 256-entry decode table and the classic
Sun encode algorithm — about 40 lines, no dependency.

Useful constant: μ-law at 8 kHz is one byte per sample, so **8 bytes = 1 ms**.
All duration arithmetic in the codebase is that division.

---

## 5. Barge-in: the part that actually needs care

This is the one genuinely subtle piece, and the one most designs get wrong.

The model streams its response **far faster than realtime** — five seconds of
speech can arrive in a fraction of a second. The bridge forwards it immediately,
so Twilio holds a large buffer of audio that has been *sent* but not yet *played*.

When the human interrupts, the Realtime API fires
`input_audio_buffer.speech_started`. The model knows it was cut off. What it
cannot know is **how much of its last utterance the human actually heard** — that
depends entirely on Twilio's buffer, which lives on the far side of the network.

```mermaid
sequenceDiagram
    participant AI as OpenAI
    participant BR as bridge
    participant TW as Twilio
    participant H as Human

    AI->>BR: 5000 ms of audio (in ~250 ms)
    BR->>TW: forwarded + one mark per chunk
    TW->>H: begins playing, in realtime

    TW-->>BR: mark echo @ 1000 ms
    TW-->>BR: mark echo @ 2000 ms
    Note over BR: played_ms = 2000, sent_ms = 5000

    H->>AI: starts talking
    AI->>BR: input_audio_buffer.speech_started

    BR->>TW: clear
    Note over TW: discards ~2860 ms never heard
    BR->>AI: conversation.item.truncate(audio_end_ms=2000)
    Note over AI: context now matches reality
```

The mechanism is Twilio's **mark echo**. Every outgoing chunk is tagged with a
mark; Twilio sends that mark back only once the chunk has genuinely played.
`PlaybackTracker` keeps a queue of `(mark, cumulative_ms)` and advances
`played_ms` as echoes arrive. That number — not `sent_ms` — is the truncation
boundary.

Get this wrong in the obvious way and the failure is quiet and confusing:

| Truncate at | Consequence |
|---|---|
| `sent_ms` (5000) | Model believes it delivered three seconds nobody heard, and refers back to them |
| nothing at all | Same, but worse — the full utterance stays in context |
| **`played_ms` (2000)** | **Context matches what the human heard** |

Three further guards, all covered by tests in `tests/test_playback.py`:

- The boundary is clamped to `sent_ms`; a late mark from a superseded response
  must not push it past audio that exists, or the API rejects the truncate.
- A new `item_id` resets all counters — accounting is per response item.
- The recorder's pending AI buffer is dropped on the same event, so the WAV
  contains what the caller heard rather than what was queued.

`playback.py` is deliberately pure — no sockets, no async — so the whole state
machine is testable without placing a call.

---

## 6. Module reference

| Module | Lines | Responsibility |
|---|---:|---|
| `bridge.py` | 209 | The relay. Two async pumps plus a duration watchdog. |
| `playback.py` | 99 | Mark tracking and truncation boundaries. Pure, no I/O. |
| `server.py` | 99 | `/twiml`, `/media-stream`, `/amd`, `/health`. Both auth gates. |
| `telemetry.py` | 87 | Per-call JSONL: transcripts, latency, cost estimate. |
| `config.py` | 77 | Settings from `.env`, validated at import. |
| `mulaw.py` | 74 | G.711 codec. Only used off the live path. |
| `place_call.py` | 75 | Outbound trigger, AMD, consent prompt for recording. |
| `recorder.py` | 67 | Stereo WAV, caller left / AI right. |
| `session.py` | 62 | The Realtime session payload and system prompt. |
| `hangup.py` | 31 | Killswitch. |

Plus `scripts/`: `fake_twilio.py` (161), `mock_openai.py` (107),
`verify_caller_id.py` (34); and 179 lines of tests.

---

## 7. What a call produces

**`recordings/<id>.jsonl`** — one JSON object per line:

```
call_started · stream_started · recording_started
caller_speech_stopped · response_latency · transcript · barge_in
twilio_stop · recording_saved · call_ended
```

`response_latency` is measured from the caller finishing their turn to the first
byte of AI audio — the number the caller actually perceives, not
time-to-completion. `call_ended` carries duration, barge-in count, min/median/max
latency, disconnect reason and an estimated cost.

**`recordings/<id>.wav`** (when `--record` is passed) — stereo, caller left, AI
right, 8 kHz.

The alignment trick: the inbound Twilio stream is a steady 20 ms tick, which makes
it the call's clock. The recorder writes one output frame per *inbound* frame,
pulling a matching slice from the AI queue and padding with silence when the AI is
not speaking. Both channels stay in sync for free, with no timestamp arithmetic —
and barge-ins show up as visible overlap between the two channels, which is
exactly the artefact this research wants to look at.

---

## 8. Safety, cost and law

| Concern | Mechanism |
|---|---|
| AI disclosure | Spoken in TwiML before the model connects — `server.py` |
| Recording consent | Off unless `--record`; a live call then asks for confirmation |
| Runaway call | Local watchdog **and** Twilio `time_limit`, both at `MAX_CALL_SECONDS` |
| Voicemail | `machine_detection="DetectMessageEnd"`, async, hangs up on a machine |
| Public tunnel | Twilio signature on `/twiml`; `compare_digest` token on the socket |
| Manual abort | `uv run hangup` — a SID, or all live calls |
| Identity | Model instructed to admit being an AI whenever asked, without exception |

Two legal points are not engineering preferences:

**EU AI Act art. 50** transparency obligations took effect **2 August 2026**. An AI
voice agent must state, out loud and at first interaction, that it is a machine and
on whose behalf it is calling. This is why the disclosure is in the TwiML and not
the prompt. Do not remove it.

**Art. 226-1, code pénal**: recording a private conversation without every party's
consent is a criminal offence in France. Recording yourself is fine. Recording
anyone else requires them to have agreed first — hence the default and the prompt.

**Cost.** Realtime audio runs roughly $0.30–0.60/minute plus Twilio's per-minute
rate. The figure in `telemetry.py` is derived from published per-token rates and
an assumed ~10 audio tokens/second; treat it as an order of magnitude, not an
invoice, and check it against a real bill.

---

## 9. Testing offline

Almost nothing here requires a phone, and the interesting failure mode does not
require an OpenAI key either.

```mermaid
flowchart LR
    FT["fake_twilio.py<br/>Media Streams client<br/>+ playback clock"]
    SRV["server.py + bridge.py<br/>the real code"]
    MO["mock_openai.py<br/>Realtime stand-in<br/>+ timed barge-in"]

    FT <-->|WebSocket| SRV
    SRV <-->|WebSocket| MO
```

`fake_twilio.py` is the part that makes this worthwhile: it simulates Twilio's
**playback clock**, draining audio at 8 kB/s and echoing marks only once a chunk
would genuinely have been heard. Without that, marks return instantly, `played_ms`
always equals `sent_ms`, and the bug this system exists to avoid becomes invisible.

With `--interrupt-at 2.0` against 5 s of audio, a correct run prints:

```
mock: truncate item_1 at 2000ms          # the boundary the caller actually heard
[clear] dropped 2860 ms unplayed         # what Twilio threw away
```

If that first number ever equals the full audio length, the accounting has
regressed. `uv run pytest` covers the same state machine directly, plus the codec
and the recorder — 16 tests, no network.

---

## 10. Known limits and next steps

- **One call at a time.** State is per-`CallBridge`, but nothing coordinates
  concurrent calls, and the recorder assumes a single inbound clock.
- **Cost estimate is approximate**, as above.
- **The quick-tunnel URL changes on every `cloudflared` restart**, so
  `PUBLIC_BASE_URL` has to be updated each time. It is read at call time and
  never hardcoded.
- **Trial Twilio accounts** can only dial verified numbers and prepend their own
  notice — fine for calling yourself, but a second number needs verifying too.
- **`semantic_vad` is the default** turn detector. On a narrowband, jittery mobile
  line `server_vad` with a tuned threshold is sometimes steadier; it is a config
  switch, and worth measuring rather than guessing.

The natural second arm is OpenAI's **SIP connector**, which lets a Twilio Elastic
SIP Trunk point straight at OpenAI and removes this bridge almost entirely. It is
a genuinely interesting latency and effort comparison — but it is a black box,
which is exactly why it is not where this started.
