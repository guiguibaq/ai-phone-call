"""The OpenAI Realtime session payload.

Telephony note: Twilio speaks G.711 mu-law at 8 kHz and so does the Realtime API
when told to (`audio/pcmu`), which means base64 payloads pass through this bridge
byte-for-byte in both directions. There is no resampling step anywhere.

The prompts themselves live in prompts/ — see aiphone.prompts.
"""

from .config import Settings
from .prompts import load_prompt


def _turn_detection(settings: Settings) -> dict:
    """`eagerness` tunes the maximum wait before the model takes its turn.
    Only semantic_vad accepts it."""
    config: dict = {"type": settings.turn_detection}
    if settings.turn_detection == "semantic_vad":
        config["eagerness"] = settings.vad_eagerness
    else:
        config["silence_duration_ms"] = settings.vad_silence_ms
        config["threshold"] = settings.vad_threshold
    return config


def build_system_prompt(settings: Settings) -> str:
    """Render the selected prompt for whoever is being called this time."""
    if not settings.prompt:
        raise ValueError(
            "No prompt selected. Pass --prompt to `uv run call`, or start the "
            "server with PROMPT=<key>. See `uv run call --list`."
        )
    prompt = load_prompt(settings.prompt, settings.prompts_file)
    contact = settings.resolve_contact()
    if contact is None:
        return prompt.render(
            owner=settings.owner_name,
            assistant=settings.assistant_name,
            friend="the person you are calling",
            interest="things have been generally",
        )
    return prompt.render(
        owner=settings.owner_name,
        assistant=settings.assistant_name,
        friend=contact.name,
        interest=contact.interest,
    )


def build_session_update(settings: Settings) -> dict:
    """The GA session shape: audio config is nested under `session.audio`,
    not the flat input_audio_format/output_audio_format of the beta API."""
    transcription: dict = {"model": "whisper-1"}
    if settings.language:
        # Telephony audio is 8 kHz and lossy; auto-detection guesses badly on it,
        # which shows up as garbled transcripts and mistimed turns.
        transcription["language"] = settings.language

    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": settings.realtime_model,
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcmu"},
                    "turn_detection": _turn_detection(settings),
                    "transcription": transcription,
                },
                "output": {
                    "format": {"type": "audio/pcmu"},
                    "voice": settings.voice,
                },
            },
            "instructions": build_system_prompt(settings),
        },
    }


def build_greeting() -> dict:
    """Make the AI speak first — it placed the call, so it opens.

    Deliberately carries no `instructions`: anything set here *replaces* the
    session instructions for this turn, so a hardcoded opener would silently
    override SYSTEM_PROMPT — including its language and persona. How the call
    opens belongs in SYSTEM_PROMPT, which is the single source of truth.
    """
    return {"type": "response.create"}
