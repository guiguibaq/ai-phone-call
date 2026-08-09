"""Keep .env.example honest.

It's a hand-maintained copy of Settings, so it rots: a field gets added in
config.py and nobody discovers it's undocumented until someone follows the
README and the thing doesn't work. These tests fail instead.
"""

import re
from pathlib import Path

import pytest

from aiphone.config import Settings

EXAMPLE = Path(".env.example")

# Internal or machine-local settings that a user should never need to set.
NOT_USER_FACING = {
    "REALTIME_URL",  # only overridden by scripts/mock_openai.py
    "CONTACTS_FILE",
    "PROMPTS_FILE",
    "HOST",
    "PORT",
    # Deliberately per-call command-line arguments, never file settings: who
    # you call and what you say change every time.
    "CONTACT",
    "PROMPT",
    "RECORD_AUDIO",
}


def documented_keys() -> set[str]:
    return set(re.findall(r"^([A-Z_][A-Z0-9_]*)=", EXAMPLE.read_text(), re.M))


def setting_keys() -> set[str]:
    return {name.upper() for name in Settings.model_fields}


def test_every_setting_is_documented():
    missing = setting_keys() - documented_keys() - NOT_USER_FACING
    assert not missing, (
        f"add to .env.example: {', '.join(sorted(missing))}"
    )


def test_no_dead_keys_in_the_example():
    stale = documented_keys() - setting_keys()
    assert not stale, (
        f"remove from .env.example, no longer in Settings: {', '.join(sorted(stale))}"
    )


def test_every_documented_key_has_a_comment_above_it():
    """A bare KEY= with no explanation is how VAD_THRESHOLD ends up mysterious."""
    lines = EXAMPLE.read_text().splitlines()
    undocumented = []
    for i, line in enumerate(lines):
        match = re.match(r"^([A-Z_][A-Z0-9_]*)=", line)
        if not match:
            continue
        # Walk back over sibling settings to find the nearest comment block.
        j = i - 1
        while j >= 0 and re.match(r"^[A-Z_][A-Z0-9_]*=", lines[j]):
            j -= 1
        if j < 0 or not lines[j].lstrip().startswith("#"):
            undocumented.append(match.group(1))
    assert not undocumented, (
        f"no explanatory comment near: {', '.join(undocumented)}"
    )


def test_example_has_no_duplicate_keys():
    """A later duplicate silently overrides an earlier one — it cost an hour once."""
    keys = re.findall(r"^([A-Z_][A-Z0-9_]*)=", EXAMPLE.read_text(), re.M)
    duplicates = {k for k in keys if keys.count(k) > 1}
    assert not duplicates, f"duplicated in .env.example: {', '.join(sorted(duplicates))}"


@pytest.mark.skipif(not Path(".env").exists(), reason="no local .env")
def test_local_env_has_no_duplicate_keys():
    keys = re.findall(r"^([A-Z_][A-Z0-9_]*)=", Path(".env").read_text(), re.M)
    duplicates = {k for k in keys if keys.count(k) > 1}
    assert not duplicates, (
        f"duplicated in your .env (the last wins, silently): "
        f"{', '.join(sorted(duplicates))}"
    )
