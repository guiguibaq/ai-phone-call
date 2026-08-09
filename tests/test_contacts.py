"""Contacts, and the prompt they produce.

The failure that matters here is quiet: dialling one friend while the prompt
describes another. These tests pin the number and the prompt to the same person.
"""

import pytest

from aiphone.config import Settings
from aiphone.contacts import Contact, get_contact, load_contacts
from aiphone.session import build_system_prompt

TOML = """\
[alex]
name = "Alex"
phone = "+33600000001"
interest = "what's up at the choir, is he still playing?"

[sam]
name = "Sam"
phone = "+33600000002"
interest = "how the move to Lisbon went"
"""


@pytest.fixture
def contacts_file(tmp_path):
    path = tmp_path / "contacts.toml"
    path.write_text(TOML)
    return path


def settings_for(contact: str, contacts_file) -> Settings:
    return Settings(
        twilio_account_sid="AC" + "0" * 32,
        twilio_auth_token="0" * 32,
        twilio_caller_id="+33100000000",
        openai_api_key="sk-test",
        contact=contact,
        contacts_file=str(contacts_file),
        owner_name="Robin",
        prompt="catchup-dinner",
    )


def test_loads_every_contact(contacts_file):
    contacts = load_contacts(contacts_file)
    assert set(contacts) == {"alex", "sam"}
    assert contacts["alex"].phone == "+33600000001"


def test_unknown_contact_lists_the_known_ones(contacts_file):
    with pytest.raises(KeyError, match="alex, sam"):
        get_contact("nobody", contacts_file)


def test_missing_file_says_what_to_do(tmp_path):
    with pytest.raises(FileNotFoundError, match="contacts.example.toml"):
        load_contacts(tmp_path / "absent.toml")


def test_phone_must_be_e164():
    with pytest.raises(ValueError, match="E.164"):
        Contact.from_toml("x", {"name": "X", "phone": "0600000001", "interest": "y"})


def test_incomplete_contact_names_the_missing_fields():
    with pytest.raises(ValueError, match="interest, phone"):
        Contact.from_toml("x", {"name": "X"})


def test_prompt_is_personalised(contacts_file):
    prompt = build_system_prompt(settings_for("alex", contacts_file))
    assert "Alex" in prompt
    assert "the choir" in prompt
    assert "Robin" in prompt
    assert "{friend}" not in prompt, "template left unsubstituted"


def test_prompt_differs_between_contacts(contacts_file):
    alex = build_system_prompt(settings_for("alex", contacts_file))
    sam = build_system_prompt(settings_for("sam", contacts_file))
    assert alex != sam
    assert "Sam" not in alex and "Alex" not in sam
    assert "Lisbon" in sam and "Lisbon" not in alex


def test_no_contact_still_produces_a_usable_prompt(contacts_file):
    prompt = build_system_prompt(settings_for("", contacts_file))
    assert "{" not in prompt.replace("{", "", 0) or "{friend}" not in prompt
    assert "Robin" in prompt


def test_number_and_prompt_describe_the_same_person(contacts_file):
    settings = settings_for("sam", contacts_file)
    contact = settings.resolve_contact()
    prompt = build_system_prompt(settings)
    assert contact.phone == "+33600000002"
    assert contact.name in prompt
