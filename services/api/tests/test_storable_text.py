"""What PostgreSQL text can hold, decided before a query is sent (issue #83). Offline."""

from datetime import date
from typing import cast

import pytest
from ghostbus_api.db import storable_text
from ghostbus_api.repos.lines import find_line
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy import Connection


def encodes(value: str) -> bool:
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


# Every code point, unpaired surrogates included (plain st.text() leaves those out).
anything = st.text(st.characters(exclude_categories=()))


@given(anything)
@example("")
@example("2\x00")
@example("\ud800")
@example("10\u00a048")  # not printable, but storable: Metro's ids aren't ours to restrict
def test_storable_is_utf8_without_nul(value: str) -> None:
    assert storable_text(value) == (encodes(value) and "\x00" not in value)


@pytest.mark.parametrize("slug", ["2\x00", "\x002", "2\ud800"])
def test_an_unstorable_slug_is_no_line_and_no_query(slug: str) -> None:
    no_database = cast(Connection, None)  # any use of it would raise
    assert find_line(no_database, slug, date(2026, 11, 18)) is None
