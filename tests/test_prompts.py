"""The prompt library: composition, validation, and the real prompts on disk."""

import pytest

from aiphone.prompts import available, load_prompt

REAL_PROMPTS = "prompts.toml.example"

LIBRARY = """\
[shared]
template = '''
You are Ari, {owner}'s assistant, calling {friend}.

{agenda}

Keep turns short.
'''

[prompts.dinner]
description = "Arrange dinner"
agenda = '''
1. Propose dinner to {friend}.
'''

[prompts.catchup]
description = "Catch up only"
agenda = '''
1. Ask about {interest}.
'''
"""


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "prompts.toml"
    path.write_text(LIBRARY)
    return path


def test_lists_prompts(library):
    assert available(library) == ["catchup", "dinner"]


def test_agenda_is_composed_into_the_shared_wrapper(library):
    rendered = load_prompt("dinner", library).render(
        owner="Robin", assistant="Alex", friend="Alex", interest="the choir"
    )
    assert "You are Ari, Robin's assistant" in rendered
    assert "Propose dinner to Alex" in rendered
    assert "Keep turns short" in rendered
    assert "{agenda}" not in rendered


def test_shared_edits_reach_every_prompt(library):
    """The reason for composing rather than duplicating."""
    library.write_text(
        library.read_text().replace("Keep turns short.", "NEVER interrupt.")
    )
    for name in available(library):
        rendered = load_prompt(name, library).render(
            owner="G", assistant="Alex", friend="D", interest="x"
        )
        assert "NEVER interrupt." in rendered


def test_description_is_exposed(library):
    assert load_prompt("dinner", library).description == "Arrange dinner"


def test_standalone_prompt_skips_the_wrapper(library):
    library.write_text(
        library.read_text()
        + "\n[prompts.solo]\nstandalone = true\n"
        "agenda = '''\nYou are someone else entirely, calling {friend}.\n'''\n"
    )
    rendered = load_prompt("solo", library).render(
        owner="G", assistant="Alex", friend="Alex", interest="x"
    )
    assert "someone else entirely" in rendered
    assert "Ari" not in rendered


def test_unknown_prompt_lists_the_known_ones(library):
    with pytest.raises(FileNotFoundError, match="catchup, dinner"):
        load_prompt("nope", library)


def test_missing_agenda_is_reported(library):
    library.write_text(
        library.read_text() + '\n[prompts.empty]\ndescription = "oops"\n'
    )
    with pytest.raises(ValueError, match="no 'agenda'"):
        load_prompt("empty", library)


def test_unknown_placeholder_is_caught_before_the_call(library):
    library.write_text(
        library.read_text()
        + "\n[prompts.typo]\nagenda = '''\n1. Ask {freind} about it.\n'''\n"
    )
    with pytest.raises(ValueError, match="freind"):
        load_prompt("typo", library)


@pytest.mark.parametrize("name", available(REAL_PROMPTS))
def test_shipped_prompts_render(name):
    """Every shipped prompt must render — a broken one fails mid-call."""
    prompt = load_prompt(name, REAL_PROMPTS)
    rendered = prompt.render(
        owner="Robin", assistant="Alex", friend="Alex", interest="the choir"
    )
    assert "{" not in rendered, "unsubstituted placeholder"
    assert "Alex" in rendered, "assistant name should substitute"
    assert len(rendered) > 400
    assert prompt.description, "give each prompt a description for --list"
