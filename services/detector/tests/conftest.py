"""Integration fixtures for the detector: a real Postgres 16 from compose.test.yml, migrated,
with serving tables published by the real publish engine and then filled with a small
hand-made schedule. Skipped without GHOSTBUS_TEST_DATABASE_URL, so `make test` stays offline.
"""

import os
import secrets
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

PASSWORDS = {role: secrets.token_urlsafe(24) for role in ("pipeline", "api", "detector")}


def at(hours: int, minutes: int = 0) -> int:
    return hours * 3600 + minutes * 60


# Two versions around a service change on 2026-12-13, and one that never came into force.
VERSIONS = [
    ("VA", "2026-11-01", "2026-12-12", True),
    ("VB", "2026-12-13", None, True),
    # Real ones have an empty range; this one doesn't, so only ever_in_force excludes it.
    ("VX", "2026-12-20", None, False),
]
# (version, trip, line, direction, start_s, end_s)
TRIPS = [
    ("VA", "t720", "720", 0, at(7, 0), at(7, 20)),
    ("VA", "late", "720", 0, at(26, 30), at(26, 50)),
    ("VB", "t720", "720", 0, at(7, 40), at(8, 0)),
    ("VB", "loop", "601", 0, at(6, 55), at(7, 30)),
    ("VB", "night", "720", 1, at(25, 10), at(25, 30)),
    ("VB", "one", "720", 0, at(8, 20), at(8, 20)),
    ("VB", "nostops", "720", 0, at(9, 0), at(9, 30)),  # in serving.trip only
    ("VX", "t720", "720", 0, at(5, 0), at(5, 20)),
    # Faults dbt refuses, published anyway.
    ("VB", "no-direction", "720", None, at(9, 0), at(9, 30)),
    ("VB", "no-line", None, 0, at(9, 0), at(9, 30)),
    ("VB", "no-start", "720", 0, None, at(9, 30)),
    ("VB", "no-end", "720", 0, at(9, 0), None),
    ("VB", "backwards", "720", 0, at(9, 30), at(9, 0)),
    ("VB", "too-late", "720", 0, at(9, 0), at(48, 0)),
    ("VB", "bad-stop", "720", 0, at(9, 0), at(9, 30)),
]
# (version, trip, stop_sequence, stop, departure_s)
STOP_TIMES = [
    ("VA", "t720", 1, "S1", at(7, 0)), ("VA", "t720", 2, "S2", at(7, 20)),
    ("VA", "late", 1, "S1", at(26, 30)), ("VA", "late", 2, "S2", at(26, 50)),
    ("VB", "t720", 1, "S1", at(7, 40)), ("VB", "t720", 2, "S2", at(7, 50)),
    ("VB", "t720", 3, "S3", at(8, 0)),
    # A loop: L1 is passed at 06:55 and again at 07:30.
    ("VB", "loop", 1, "L1", at(6, 55)), ("VB", "loop", 2, "L2", at(7, 10)),
    ("VB", "loop", 3, "L1", at(7, 30)),
    ("VB", "night", 1, "S1", at(25, 10)), ("VB", "night", 2, "S2", at(25, 30)),
    ("VB", "one", 1, "S1", at(8, 20)),
    *[("VB", t, 1, "S1", at(9, 0)) for t in (
        "no-direction", "no-line", "no-start", "no-end", "backwards", "too-late", "bad-stop")],
    ("VB", "bad-stop", 2, "S2", None),
    ("VX", "t720", 1, "S1", at(5, 0)), ("VX", "t720", 2, "S2", at(5, 20)),
]  # fmt: skip


def _reset(url: str) -> None:
    engine = create_engine(url)
    with engine.begin() as con:
        con.execute(text("DROP SCHEMA IF EXISTS serving, ops, app CASCADE"))
        con.execute(text("DROP TABLE IF EXISTS public.alembic_version"))
    engine.dispose()


@pytest.fixture(scope="module")
def schedule_db(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Engine, Engine]]:
    """Two engines on the schedule database: the migration owner (sets up riders and commutes,
    reads results) and the detector's own role (what the code under test runs as)."""
    from dbt_world import build_world, run_dbt
    from ghostbus_api.migrations import downgrade_to_base, upgrade_to_head
    from ghostbus_api.roles import set_passwords
    from ghostbus_publish.engine import publish
    from ghostbus_publish.tables import TABLES

    url = os.environ.get("GHOSTBUS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("GHOSTBUS_TEST_DATABASE_URL not set (run make test-integration)")
    _reset(url)
    upgrade_to_head(url)
    set_passwords(url, PASSWORDS)

    def as_role(role: str) -> str:
        return (
            make_url(url)
            .set(username=role, password=PASSWORDS[role])
            .render_as_string(hide_password=False)
        )

    # Published by the real engine as `pipeline`, so the tables have production's columns,
    # indexes and grants; then their rows are replaced with the schedule above.
    tmp = tmp_path_factory.mktemp("detector")
    publish(run_dbt(build_world(tmp), tmp), as_role("pipeline"), TABLES, source="test world")
    admin = create_engine(url)
    with admin.begin() as con:
        con.execute(text("TRUNCATE serving.schedule_version, serving.trip, serving.trip_stop_time"))
        for version, valid_from, valid_to, in_force in VERSIONS:
            con.execute(
                text(
                    "INSERT INTO serving.schedule_version"
                    " (version_id, valid_from, valid_to, ever_in_force)"
                    " VALUES (:v, CAST(:f AS date), CAST(:t AS date), :e)"
                ),
                {"v": version, "f": valid_from, "t": valid_to, "e": in_force},
            )
        for v, trip, line, direction, start, end in TRIPS:
            con.execute(
                text(
                    "INSERT INTO serving.trip (schedule_version, trip_id, line, direction_id,"
                    " start_s, end_s) VALUES (:v, :t, :l, :d, :s, :e)"
                ),
                {"v": v, "t": trip, "l": line, "d": direction, "s": start, "e": end},
            )
        for v, trip, seq, stop, departure in STOP_TIMES:
            con.execute(
                text(
                    "INSERT INTO serving.trip_stop_time (schedule_version, trip_id,"
                    " stop_sequence, stop_id, departure_s) VALUES (:v, :t, :q, :s, :d)"
                ),
                {"v": v, "t": trip, "q": seq, "s": stop, "d": departure},
            )
    detector = create_engine(as_role("detector"))
    yield admin, detector
    detector.dispose()
    admin.dispose()
    downgrade_to_base(url)
