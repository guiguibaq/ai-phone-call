"""The prompt library.

Scenarios live in prompts.toml: a [shared] wrapper holding the persona, pacing
rules and narrowband advice with an {agenda} slot, plus one [prompts.<key>]
table per scenario supplying just that call's numbered steps.

Composing rather than duplicating is the point: these scenarios differ only in
their goal, so the common 80% stays in one place and a pacing fix lands
everywhere instead of in whichever copy you happened to edit. A scenario that
needs its own persona sets standalone = true and skips the wrapper.
"""

import string
import tomllib
from dataclasses import dataclass
from pathlib import Path

PLACEHOLDERS = {"owner", "assistant", "friend", "interest"}


@dataclass(frozen=True)
class Prompt:
    name: str
    template: str
    description: str = ""

    def render(
        self, *, owner: str, assistant: str, friend: str, interest: str
    ) -> str:
        return self.template.format(
            owner=owner, assistant=assistant, friend=friend, interest=interest
        )


def _load(prompts_file: str | Path) -> dict:
    path = Path(prompts_file)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found; it holds the prompt library")
    with path.open("rb") as fh:
        return tomllib.load(fh)


def available(prompts_file: str | Path) -> list[str]:
    try:
        return sorted(_load(prompts_file).get("prompts", {}))
    except FileNotFoundError:
        return []


def load_prompt(name: str, prompts_file: str | Path) -> Prompt:
    data = _load(prompts_file)
    prompts = data.get("prompts", {})
    if name not in prompts:
        known = ", ".join(sorted(prompts)) or "(none)"
        raise FileNotFoundError(
            f"no prompt '{name}' in {prompts_file}. Available: {known}"
        )

    entry = prompts[name]
    if "agenda" not in entry:
        raise ValueError(f"prompt '{name}' has no 'agenda'")
    agenda = entry["agenda"].strip()

    if entry.get("standalone", False):
        template = agenda
    else:
        shared = data.get("shared", {}).get("template")
        if not shared:
            raise ValueError(
                f"{prompts_file} has no [shared].template; it wraps every "
                "non-standalone prompt"
            )
        template = shared.strip().replace("{agenda}", agenda)

    _check_placeholders(name, template)
    return Prompt(
        name=name, template=template, description=entry.get("description", "")
    )


def _check_placeholders(name: str, template: str) -> None:
    """Fail loudly here rather than mid-call with a KeyError inside the bridge."""
    found = {
        field
        for _, field, _, _ in string.Formatter().parse(template)
        if field is not None
    }
    unknown = found - PLACEHOLDERS
    if unknown:
        raise ValueError(
            f"prompt '{name}' uses unknown placeholder(s): "
            f"{', '.join(sorted(unknown))}. Available: "
            f"{', '.join(sorted(PLACEHOLDERS))}"
        )
