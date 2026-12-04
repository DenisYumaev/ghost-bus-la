"""Request and response shapes for sign-in (API spec section 4.2)."""

import re

from pydantic import BaseModel, Field, field_validator

from ghostbus_api.schemas import examples

# The same rule as the table check in migration 0003: one @, a dot after it, no whitespace.
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MAX_EMAIL_LENGTH = 254
# Characters that mean something in an email header's address syntax ("Name <a@b>", lists,
# comments, quoting). No ordinary address has them, and refusing them here means "x<a@b.com>"
# can't be a second spelling of a@b.com with its own hourly limit, or reach a To: header.
_ADDRESS_SYNTAX = set('<>()[],;:"\\')


def plausible_email(value: str) -> bool:
    """A typo guard, not proof of an address: the emailed link is the proof. Also refuses
    every invisible or control character (NUL, zero-width space), which the table check's `\\s`
    doesn't cover and which no real address contains."""
    return (
        len(value) <= MAX_EMAIL_LENGTH
        and _EMAIL.fullmatch(value) is not None
        and value.isprintable()
        and not _ADDRESS_SYNTAX & set(value)
    )


class LinkRequest(BaseModel):
    # hide_input_in_errors: a validation error must never carry what was typed into a log.
    model_config = {
        "hide_input_in_errors": True,
        "json_schema_extra": {"examples": [{"email": "rider@example.com"}]},
    }

    # max_length bounds the work before the validator runs; the real limit (254) is applied
    # after trimming.
    email: str = Field(max_length=320, description="Where to send the sign-in link.")

    @field_validator("email")
    @classmethod
    def _plausible(cls, value: str) -> str:
        value = value.strip()
        if not plausible_email(value):
            raise ValueError("enter an email address like name@example.com")
        return value


class VerifyRequest(BaseModel):
    # The example has a token's shape (43 URL-safe characters) and is plainly not one.
    model_config = {
        "hide_input_in_errors": True,
        "json_schema_extra": {"examples": [{"token": "A" * 43}]},
    }

    token: str = Field(max_length=128, description="The token from the emailed link's fragment.")


class LinkRequested(BaseModel):
    model_config = examples.examples(
        {"detail": "If that address can receive email, a sign-in link is on its way."}
    )

    detail: str


class Me(BaseModel):
    model_config = examples.examples({"email": "rider@example.com"})

    email: str
