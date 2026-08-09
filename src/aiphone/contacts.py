"""Who to call, and the one personal detail that makes the call not generic.

Lives in contacts.toml rather than .env because it's structured, multi-entry
data — and because it holds other people's phone numbers, so it stays out of
git (see .gitignore; contacts.example.toml is the committed template).
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Contact:
    key: str
    name: str
    phone: str
    interest: str

    @classmethod
    def from_toml(cls, key: str, data: dict) -> "Contact":
        missing = {"name", "phone", "interest"} - data.keys()
        if missing:
            raise ValueError(
                f"contact '{key}' is missing: {', '.join(sorted(missing))}"
            )
        if not str(data["phone"]).startswith("+"):
            raise ValueError(
                f"contact '{key}': phone must be E.164 and start with '+', "
                f"got {data['phone']!r}"
            )
        return cls(
            key=key,
            name=str(data["name"]),
            phone=str(data["phone"]),
            interest=str(data["interest"]),
        )


def load_contacts(path: str | Path) -> dict[str, Contact]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Copy contacts.example.toml to {path.name} "
            "and fill it in."
        )
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    return {key: Contact.from_toml(key, value) for key, value in raw.items()}


def get_contact(key: str, path: str | Path) -> Contact:
    contacts = load_contacts(path)
    if key not in contacts:
        known = ", ".join(sorted(contacts)) or "(file is empty)"
        raise KeyError(f"no contact '{key}' in {path}. Available: {known}")
    return contacts[key]
