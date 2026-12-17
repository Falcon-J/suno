"""The owner's address book: who is calling, and should they be put through."""

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Contact:
    name: str
    number: str
    relation: str = "contact"
    vip: bool = False


def normalize_number(raw: str) -> str:
    """Reduce a phone number to digits with a leading +, so '+91 98000-00001' matches '+919800000001'.

    Indian numbers often arrive without the country code (10 digits) or with a trunk 0 (11 digits).
    """
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 10:
        digits = "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "91" + digits[1:]
    return "+" + digits if digits else ""


class ContactBook:
    def __init__(self, contacts: list[Contact]):
        self._by_number = {normalize_number(c.number): c for c in contacts}

    @classmethod
    def from_file(cls, path: str | Path) -> "ContactBook":
        p = Path(path)
        if not p.exists():
            return cls([])
        data = yaml.safe_load(p.read_text()) or {}
        return cls([Contact(**row) for row in data.get("contacts", [])])

    def find(self, number: str) -> Contact | None:
        return self._by_number.get(normalize_number(number))

    def all(self) -> list[Contact]:
        return list(self._by_number.values())

    def __len__(self) -> int:
        return len(self._by_number)
