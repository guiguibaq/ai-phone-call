"""Configuration, loaded from .env and validated at import time."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Twilio ---
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_caller_id: str = Field(
        description="Your own verified number, shown as the caller ID (E.164)."
    )
    test_number: str = Field(
        default="",
        description="Your own number, dialled by --dry-run. Lets you rehearse a "
        "call with a real contact's prompt without ringing them.",
    )

    # --- Who we're calling ---
    contact: str = Field(
        default="",
        description="Key from contacts.toml. Set per call on the command line "
        "(--contact), not in .env: who you are calling changes every time, and "
        "a stale value in a file is how you ring the wrong person.",
    )
    contacts_file: str = "contacts.toml"
    owner_name: str = Field(
        default="",
        description="Your name — who the assistant says it is calling for. "
        "Prompts get this as {owner}.",
    )
    assistant_name: str = Field(
        default="Alex",
        description="What the AI calls itself. Prompts get this as {assistant}.",
    )
    disclosure_template: str = Field(
        default="This is an automated call from {assistant}, "
        "{owner}'s AI assistant.",
        description="Spoken by Twilio before the AI connects. Saying it is "
        "automated and on whose behalf is legally required in some "
        "jurisdictions; check yours.",
    )
    recording_notice: str = Field(
        default="This call is being recorded.",
        description="Appended to the disclosure whenever RECORD_AUDIO is on.",
    )
    prompt: str = Field(
        default="",
        description="Scenario from prompts.toml. Set per call on the command "
        "line (--prompt), not in .env. See `uv run call --list`.",
    )
    prompts_file: str = "prompts.toml"

    # --- OpenAI ---
    openai_api_key: str
    realtime_url: str = Field(
        default="wss://api.openai.com/v1/realtime",
        description="Overridden by scripts/mock_openai.py for offline testing.",
    )
    realtime_model: str = "gpt-realtime-2.1"
    voice: str = "marin"
    language: str = Field(
        default="",
        description="ISO-639-1 hint for speech recognition, e.g. 'fr'. Empty "
        "means auto-detect, which is worse on a narrowband line where the "
        "audio is already degraded.",
    )
    turn_detection: Literal["semantic_vad", "server_vad"] = "semantic_vad"
    vad_eagerness: Literal["low", "medium", "high", "auto"] = Field(
        default="low",
        description="How eager the model is to take its turn (semantic_vad "
        "only). low waits up to 8s, medium/auto 4s, high 2s. Low leaves room "
        "for someone to finish a thought instead of being talked over.",
    )
    vad_silence_ms: int = Field(
        default=500,
        description="server_vad only: silence before the turn is considered "
        "over. The most direct handle on perceived lag — this delay happens "
        "before response latency is even measured. Below ~300ms it starts "
        "cutting people off mid-thought.",
    )
    vad_threshold: float = Field(
        default=0.5,
        description="server_vad only: activation threshold 0-1. Raise it on a "
        "noisy line so background sound doesn't count as speech.",
    )

    # --- Public reachability ---
    public_base_url: str = Field(
        default="",
        description="Tunnel origin, e.g. https://foo.trycloudflare.com. "
        "Changes on every cloudflared restart; never hardcode it.",
    )
    validate_twilio_signature: bool = Field(
        default=True,
        description="Reject webhook requests without a valid Twilio signature. "
        "Turn off only for a short-lived throwaway tunnel — the media socket's "
        "STREAM_TOKEN is then the only thing standing between a stranger who "
        "finds the URL and your OpenAI credits.",
    )
    stream_token: str = Field(
        default="",
        description="Shared secret on the media-stream URL. The tunnel is public; "
        "without this anyone who finds it can spend your OpenAI credits.",
    )

    # --- Guardrails ---
    max_call_seconds: int = 120
    twilio_trial: bool = Field(
        default=True,
        description="Trial accounts accept only To/From/Url on calls.create — "
        "every other parameter, including Method and TimeLimit, is rejected "
        "outright. Set false once upgraded to restore the server-side guards.",
    )
    enable_amd: bool = Field(
        default=False,
        description="Answering-machine detection. A billed Twilio add-on that "
        "trial accounts cannot use — enable once the account is upgraded, so the "
        "AI doesn't hold a conversation with a voicemail greeting.",
    )
    host: str = "127.0.0.1"
    port: int = 8000

    # --- Research instrumentation ---
    record_audio: bool = Field(
        default=False,
        description="Set per call with --record, not in .env: whether it is "
        "acceptable to record depends on who you are calling. Consent rules "
        "vary by jurisdiction; in many, recording without it is a criminal "
        "offence.",
    )
    recordings_dir: str = "recordings"

    def resolve_contact(self):
        """The selected contact, or None when no CONTACT is set."""
        if not self.contact:
            return None
        from .contacts import get_contact

        return get_contact(self.contact, self.contacts_file)

    @property
    def ws_base_url(self) -> str:
        return self.public_base_url.replace("https://", "wss://").replace(
            "http://", "ws://"
        )

    @property
    def disclosure(self) -> str:
        """Spoken by Twilio before the AI connects.

        It lives in the TwiML rather than the prompt on purpose: a model can
        paraphrase or skip an instruction, whereas this is guaranteed, and the
        webhook response is a record that it happened. EU AI Act art. 50 (in
        force 2 August 2026) requires telling people they are talking to a
        machine and on whose behalf it is calling.

        The recording notice is appended automatically whenever RECORD_AUDIO is
        on, so turning recording on cannot silently skip disclosing it.
        """
        text = self.disclosure_template.format(
            assistant=self.assistant_name, owner=self.owner_name
        )
        if self.record_audio and self.recording_notice:
            text = f"{text.rstrip('. ')}. {self.recording_notice}"
        return text


@lru_cache
def get_settings() -> Settings:
    return Settings()
