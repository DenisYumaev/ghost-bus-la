"""Request and response shapes for commutes (API spec section 4.3).

The rules here are the table's checks in migration 0004, applied first so a bad request is a
readable 422 rather than a 500 from a CHECK. Days are sorted and de-duplicated, not refused:
`[4, 0, 0]` means Monday and Friday, and storing it any other way would break the table's
ascending check. Times are wall-clock times at the rider's stop in Los Angeles (hard rule 5),
written "HH:MM".
"""

from datetime import UTC, datetime, time
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

MIN_WINDOW_MIN, MAX_WINDOW_MIN = 10, 240
MAX_COMMUTES = 10

HHMM = Annotated[
    str,
    Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="Local time at the stop, HH:MM."),
]
Day = Annotated[int, Field(ge=0, le=6)]


def window_problem(start: time, end: time) -> str | None:
    """Why a window can't be stored, or None. The same rule as commute_window_length."""
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if minutes <= 0:
        return "the window must end after it starts (split one that crosses midnight in two)"
    if minutes < MIN_WINDOW_MIN:
        return f"the window must be at least {MIN_WINDOW_MIN} minutes"
    if minutes > MAX_WINDOW_MIN:
        return f"the window can be at most {MAX_WINDOW_MIN // 60} hours"
    return None


def _plain(value: str) -> str:
    """Refuse what PostgreSQL can't store or an email shouldn't carry: NUL, unpaired
    surrogates, and control characters (tabs, line breaks, escapes). The label ends up in
    alert emails; a line or stop id never contains any of these."""
    if not value.isprintable():
        raise ValueError("contains a control or invisible character")
    return value


def _days(value: list[int]) -> list[int]:
    return sorted(set(value))


def _clock(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


EXAMPLE_IN: dict[str, Any] = {
    "label": "Morning to work", "line": "720", "direction_id": 0, "stop_id": "5397",
    "days_of_week": [0, 1, 2, 3, 4], "window_start_local": "07:15", "window_end_local": "08:00",
}  # fmt: skip


class CommuteIn(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [EXAMPLE_IN]})

    label: str = Field("", max_length=60, description="The rider's name for it; may be empty.")
    line: str = Field(min_length=1, max_length=64, description="The line's slug (ADR-028).")
    direction_id: int = Field(ge=0, le=1)
    stop_id: str = Field(min_length=1, max_length=64, description="The boarding stop's id.")
    days_of_week: list[Day] = Field(
        min_length=1,
        max_length=50,  # caps the work; duplicates are removed, so 7 days can arrive as more
        description="0 is Monday, 6 is Sunday. Stored sorted, each day once.",
    )
    window_start_local: HHMM
    window_end_local: HHMM

    @field_validator("label", "stop_id")
    @classmethod
    def _printable(cls, value: str) -> str:
        return _plain(value)

    @field_validator("line")
    @classmethod
    def _slug(cls, value: str) -> str:
        return _plain(value.strip().lower())

    @field_validator("days_of_week")
    @classmethod
    def _sorted(cls, value: list[int]) -> list[int]:
        return _days(value)

    @model_validator(mode="after")
    def _window(self) -> "CommuteIn":
        problem = window_problem(_clock(self.window_start_local), _clock(self.window_end_local))
        if problem:
            raise ValueError(problem)
        return self

    def window(self) -> tuple[time, time]:
        return _clock(self.window_start_local), _clock(self.window_end_local)


class CommuteUpdate(BaseModel):
    """What a rider may change. Line, direction and stop are what the commute *is*: changing
    them is a different commute, so the rider deletes this one and saves another."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"active": False}]})

    label: str | None = Field(None, max_length=60)
    days_of_week: list[Day] | None = Field(None, min_length=1, max_length=50)
    window_start_local: HHMM | None = None
    window_end_local: HHMM | None = None
    active: bool | None = Field(None, description="False pauses alerts for this commute.")

    @field_validator("days_of_week")
    @classmethod
    def _sorted(cls, value: list[int] | None) -> list[int] | None:
        return None if value is None else _days(value)

    @field_validator("label")
    @classmethod
    def _printable(cls, value: str | None) -> str | None:
        return None if value is None else _plain(value)

    def window(self, start: time, end: time) -> tuple[time, time]:
        """The window after this change, given the current one."""
        return (
            start if self.window_start_local is None else _clock(self.window_start_local),
            end if self.window_end_local is None else _clock(self.window_end_local),
        )

    @model_validator(mode="after")
    def _something(self) -> "CommuteUpdate":
        if not self.model_fields_set:
            raise ValueError("nothing to change")
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        return self


EXAMPLE_OUT: dict[str, Any] = {
    "id": "6f1d2a7e-3b4c-4d5e-8f90-1a2b3c4d5e6f", "label": "Morning to work",
    "line": "720", "line_slug": "720", "direction_id": 0, "stop_id": "5397",
    "days_of_week": [0, 1, 2, 3, 4], "window_start_local": "07:15",
    "window_end_local": "08:00", "active": True, "created_at": "2026-12-25T22:40:00Z",
}  # fmt: skip


class Commute(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [EXAMPLE_OUT]})

    id: str
    label: str
    line: str = Field(description="Metro's name for the line, as alerts match it.")
    line_slug: str | None = Field(description="For links; null if the line is no longer published.")
    direction_id: int
    stop_id: str
    days_of_week: list[int]
    window_start_local: str
    window_end_local: str
    active: bool
    created_at: datetime

    @field_serializer("created_at")
    def _utc(self, value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Commute":
        return cls(
            id=str(row["id"]), label=row["label"], line=row["line"], line_slug=row["line_slug"],
            direction_id=row["direction_id"], stop_id=row["stop_id"],
            days_of_week=list(row["days_of_week"]),
            window_start_local=row["window_start"].strftime("%H:%M"),
            window_end_local=row["window_end"].strftime("%H:%M"),
            active=row["active"], created_at=row["created_at"],
        )  # fmt: skip


class CommuteList(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"commutes": [EXAMPLE_OUT]}]})

    commutes: list[Commute]
