"""The commute request shapes (API spec section 4.3): validated before any database work, with
the same rules as the table's checks in migration 0004, so a bad request is a readable 422
instead of a 500 from a CHECK. Offline."""

from datetime import time
from typing import Any

import pytest
from ghostbus_api.schemas.commutes import CommuteIn, CommuteUpdate, window_problem
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

BODY: dict[str, Any] = {
    "label": "Morning to work", "line": "720", "direction_id": 0, "stop_id": "5397",
    "days_of_week": [0, 1, 2, 3, 4], "window_start_local": "07:15", "window_end_local": "08:00",
}  # fmt: skip


def test_the_spec_example_is_accepted() -> None:
    c = CommuteIn.model_validate(BODY)
    assert c.window() == (time(7, 15), time(8, 0))
    assert c.days_of_week == [0, 1, 2, 3, 4]


def test_days_are_sorted_and_deduplicated() -> None:
    assert CommuteIn.model_validate(BODY | {"days_of_week": [4, 0, 0, 2]}).days_of_week == [0, 2, 4]


def test_the_line_slug_is_lowercased_and_trimmed() -> None:
    assert CommuteIn.model_validate(BODY | {"line": " Dodger-Stadium-Express "}).line == (
        "dodger-stadium-express"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"days_of_week": []},
        {"days_of_week": [7]},
        {"days_of_week": [-1]},
        {"direction_id": 2},
        {"stop_id": ""},
        {"stop_id": "5" * 65},
        {"line": ""},
        {"label": "x" * 61},
        {"window_start_local": "7:15"},
        {"window_start_local": "24:00"},
        {"window_start_local": "07:15:30"},
        {"window_end_local": "07:20"},  # 5 minutes
        {"window_end_local": "11:16"},  # 4 h 1 min
        {"window_start_local": "23:30", "window_end_local": "00:30"},  # crosses midnight
        {"window_end_local": "07:15"},
        {"extra": "field"},
        # PostgreSQL refuses NUL and unpaired surrogates (a 500 if they got that far); control
        # characters have no place in a label that is copied into emails.
        {"label": "bad\x00label"},
        {"label": "half \ud800 pair"},
        {"label": "two\nlines"},
        {"stop_id": "53\x0097"},
        {"line": "7\x00"},
    ],
)
def test_a_bad_commute_is_refused_before_the_database(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CommuteIn.model_validate(BODY | bad)


@pytest.mark.parametrize(
    ("start", "end"),
    [("07:15", "07:25"), ("08:00", "12:00"), ("00:00", "04:00"), ("19:59", "23:59")],
)
def test_boundary_windows_are_accepted(start: str, end: str) -> None:
    CommuteIn.model_validate(BODY | {"window_start_local": start, "window_end_local": end})


minutes = st.integers(min_value=0, max_value=24 * 60 - 1)


@given(start=minutes, end=minutes)
def test_window_rule_matches_the_table_check(start: int, end: int) -> None:
    # The same rule as commute_window_length (0004): ends after it starts, 10 min to 4 h.
    a, b = time(start // 60, start % 60), time(end // 60, end % 60)
    allowed = 10 <= end - start <= 240
    assert (window_problem(a, b) is None) == allowed


@given(days=st.lists(st.integers(min_value=-3, max_value=9), max_size=12))
def test_days_are_accepted_exactly_when_the_table_can_store_them(days: list[int]) -> None:
    valid = bool(days) and all(0 <= d <= 6 for d in days)
    try:
        stored = CommuteIn.model_validate(BODY | {"days_of_week": days}).days_of_week
    except ValidationError:
        assert not valid
        return
    assert valid
    # What reaches the table satisfies commute_days_valid and commute_days_ascending.
    assert stored == sorted(set(stored))
    assert 1 <= len(stored) <= 7


def test_an_update_may_change_anything_but_where_the_commute_is() -> None:
    assert CommuteUpdate.model_validate({"active": False}).active is False
    for fixed in ("line", "direction_id", "stop_id"):
        with pytest.raises(ValidationError):
            CommuteUpdate.model_validate({fixed: BODY[fixed]})
    with pytest.raises(ValidationError):
        CommuteUpdate.model_validate({})  # nothing to change
    assert CommuteUpdate.model_validate({"days_of_week": [3, 1, 1]}).days_of_week == [1, 3]


def test_an_update_refuses_the_same_characters() -> None:
    with pytest.raises(ValidationError):
        CommuteUpdate.model_validate({"label": "bad\x00"})
    assert CommuteUpdate.model_validate({"label": "Café ☕"}).label == "Café ☕"
