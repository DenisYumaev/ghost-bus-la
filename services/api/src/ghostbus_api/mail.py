"""Outgoing email behind one small interface (ADR-018 in the decision register).

The API and the alert worker build a `Message` and hand it to a `Mailer`. Which mailer is a
deployment choice, so no test and no local run can send real email (hard rule 10). The
provider adapter arrives once a provider is chosen (SPEC section 10); until then `FileMailer`
is what runs everywhere.
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Message:
    to: str
    subject: str
    text: str


class Mailer(Protocol):
    def send(self, message: Message) -> None: ...


class FileMailer:
    """Appends each message as one JSON line to `<directory>/messages.jsonl`. For development
    and tests: it holds sign-in links in the clear, so it must never be the production mailer."""

    def __init__(self, directory: Path) -> None:
        self._path = directory / "messages.jsonl"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def send(self, message: Message) -> None:
        with self._path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(asdict(message), ensure_ascii=False) + "\n")
