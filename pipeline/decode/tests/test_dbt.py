"""dbt build over a synthetic world pushed through the real Python pipeline.

Runs every model, grain test and dbt unit test (pipeline spec, sections 6 and 10). Offline:
the sources are local files written by compaction, decode and sync in this test.
"""

from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dbt_world import DBT, build_world, run_dbt


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("dbt")
    return run_dbt(build_world(tmp), tmp)


def test_the_build_does_not_depend_on_the_session_zone(
    warehouse: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The same world built in Asia/Kolkata (UTC+5:30) gives the same warehouse, and every unit
    test passes there too: no model relies on the session being UTC or Los Angeles."""
    from fingerprint_warehouse import fingerprints

    tmp = tmp_path_factory.mktemp("dbt_kolkata")
    other = run_dbt(build_world(tmp), tmp, tz="Asia/Kolkata")
    with (
        duckdb.connect(str(warehouse), read_only=True) as a,
        duckdb.connect(str(other), read_only=True) as b,
    ):
        fa, fb = fingerprints(a), fingerprints(b)
    # Views over the world's files read different temp directories; compare everything else,
    # and the views' rows, which don't contain the path.
    assert {k: v for k, v in fa.items() if not k.startswith("main.src_")} == {
        k: v for k, v in fb.items() if not k.startswith("main.src_")
    }


def rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    with duckdb.connect(str(db), read_only=True) as con:
        return con.execute(sql).fetchall()


def test_dbt_build_passes_every_model_and_test(warehouse: Path) -> None:
    assert warehouse.exists()


def test_schedule_dims_come_from_the_extracted_version(warehouse: Path) -> None:
    assert rows(warehouse, "SELECT schedule_version, count(*) FROM dim_trips GROUP BY 1") == [
        ("cb1a2283abecc0af", 2)
    ]
    assert rows(warehouse, "SELECT line FROM dim_routes ORDER BY route_id") == [
        ("10/48",),
        ("2",),
        ("Dodger Stadium Express",),
    ]


def test_fetch_log_is_typed(warehouse: Path) -> None:
    got = rows(warehouse, "SELECT feed, outcome FROM stg_fetch_log ORDER BY feed")
    assert ("trip_updates", "written") in got
    assert ("vehicle_positions", "written") in got


def test_vehicle_reports_are_deduplicated_across_fetches(warehouse: Path) -> None:
    assert rows(warehouse, "SELECT vehicle_id, n_snapshots, n_trips, service_date "
                "FROM stg_vehicle_positions") == [("3912", 2, 1, date(2026, 11, 14))]  # fmt: skip


def test_a_trip_published_twice_keeps_the_newer_report(warehouse: Path) -> None:
    sql = (
        "SELECT entity_key, is_chosen, n_reports, n_stop_updates FROM stg_trip_reports "
        "WHERE trip_id = 'T1-JUNE26' ORDER BY entity_key"
    )
    reports = rows(warehouse, sql)
    assert reports == [("T1-JUNE26", True, 2, 2), ("T1-old", False, 2, 0)]
    stops = rows(warehouse, "SELECT stop_key, vehicle_id FROM stg_trip_updates "
                 "WHERE trip_id = 'T1-JUNE26' ORDER BY stop_key")  # fmt: skip
    assert stops == [(1, "3912"), (2, "3912")]


def test_a_cancellation_followed_by_a_newer_scheduled_report_is_reinstated(
    warehouse: Path,
) -> None:
    sql = (
        "SELECT service_date, n_snapshots, reinstated, "
        "CAST(timezone('UTC', first_seen_at) AS VARCHAR) FROM stg_cancellations"
    )
    got = rows(warehouse, sql)
    # Fetch 2's chosen state is the newer SCHEDULED report, so one canceled fetch.
    assert got == [(date(2026, 11, 14), 1, True, "2026-11-14 16:50:00")]


def test_the_schedule_expands_end_to_end(warehouse: Path) -> None:
    assert rows(warehouse, "SELECT service_date, schedule_version FROM int_service_dates") == [
        (date(2026, 11, 14), "cb1a2283abecc0af")
    ]
    sql = (
        "SELECT trip_id, n_stops, block_id, CAST(timezone('UTC', sched_start_utc) AS VARCHAR), "
        "CAST(timezone('UTC', sched_end_utc) AS VARCHAR) FROM int_schedule_expanded "
        "ORDER BY trip_id"
    )
    assert rows(warehouse, sql) == [
        # 08:50-09:05 PST on Saturday Nov 14 (added by calendar_dates).
        ("T1-JUNE26", 3, "2065100", "2026-11-14 16:50:00", "2026-11-14 17:05:00"),
        # 29:45 on service date Nov 14 is 05:45 PST on Nov 15.
        ("T2-JUNE26", 1, None, "2026-11-15 13:45:00", "2026-11-15 13:45:00"),
    ]


def test_realtime_trips_are_matched_through_the_crosswalk(warehouse: Path) -> None:
    sql = (
        "SELECT trip_id, sources, scheduled_trip_id, match_method, in_scope "
        "FROM int_trip_crosswalk ORDER BY trip_id"
    )
    assert rows(warehouse, sql) == [
        ("T1-JUNE26", ["trip_updates", "vehicle_positions"], "T1-JUNE26", "exact", True),
        ("T2-JUNE26", ["trip_updates"], "T2-JUNE26", "exact", True),
        ("T9-SEPT21", ["trip_updates"], None, "unmatched", True),
    ]


def test_observations_end_to_end(warehouse: Path) -> None:
    sql = (
        "SELECT trip_id, n_positions, vehicle_ids, max_stop_sequence, n_updates_with_vehicle, "
        "observed_running, rt_canceled, CAST(timezone('UTC', first_seen_utc) AS VARCHAR) "
        "FROM int_trip_observations ORDER BY trip_id"
    )
    assert rows(warehouse, sql) == [
        # T1: vehicle 3912 at 16:50 UTC and a chosen SCHEDULED report with it.
        # One position: the same report in two fetches is one report after the dedupe.
        ("T1-JUNE26", 1, ["3912"], 2, 1, True, False, "2026-11-14 16:50:00"),
        # T2 (29:45, window 13:15-14:45 UTC Nov 15): nothing in the window; its cancellation
        # was withdrawn at 16:51 Nov 14, long before the start.
        ("T2-JUNE26", 0, None, None, 0, False, False, None),
    ]


def test_outcomes_end_to_end(warehouse: Path) -> None:
    sql = (
        "SELECT trip_id, outcome, round(stop_coverage, 3), feed_healthy_share, announced "
        "FROM fct_trip_outcomes ORDER BY trip_id"
    )
    assert rows(warehouse, sql) == [
        # T1: vehicle 3912 reached stop 2 of 3 after the start -> coverage 0.667 -> partial.
        # Its window (16:20-18:05 UTC) has 21 buckets; the world fetched only at 16:50.
        ("T1-JUNE26", "partial", 0.667, 1 / 21, False),
        # T2: not observed; nothing was fetched during its window (13:15-14:45 UTC Nov 15),
        # so feeds count as unhealthy there -> unknown, not missed.
        ("T2-JUNE26", "unknown", None, 0.0, False),
    ]


def test_feed_health_end_to_end(warehouse: Path) -> None:
    # 3 synced UTC days x 288 five-minute buckets x 2 feeds.
    assert rows(warehouse, "SELECT count(*) FROM fct_feed_health") == [(1728,)]
    healthy = rows(warehouse, "SELECT feed, CAST(timezone('UTC', bucket_start) AS VARCHAR), "
                   "n_success FROM fct_feed_health WHERE healthy ORDER BY feed")  # fmt: skip
    assert healthy == [
        ("trip_updates", "2026-11-14 16:50:00", 2),
        ("vehicle_positions", "2026-11-14 16:50:00", 2),
    ]


def test_the_acceptance_query_reports_a_line_and_refuses_an_empty_one(warehouse: Path) -> None:
    import subprocess
    import sys

    script = str(DBT.parents[1] / "scripts" / "line_day_summary.py")
    ok = subprocess.run([sys.executable, script, "2", "2026-11-14", str(warehouse)],  # noqa: S603
                        capture_output=True, text=True, check=False)  # fmt: skip
    assert ok.returncode == 0, ok.stderr
    assert "scheduled: 1" in ok.stdout
    assert "partial: 1" in ok.stdout
    empty = subprocess.run([sys.executable, script, "999", "2026-11-14", str(warehouse)],  # noqa: S603
                           capture_output=True, text=True, check=False)  # fmt: skip
    assert empty.returncode == 1


def test_reliability_end_to_end(warehouse: Path) -> None:
    # Nov 14 is a Saturday, but its only service is the fixture's Sunday-only service added by
    # calendar_dates (as on a holiday), so the schedule makes it a sunday.
    day = (
        "SELECT CAST(service_date AS VARCHAR), day_type, day_type_source FROM int_service_day_types"
    )
    assert rows(warehouse, day) == [("2026-11-14", "sunday", "schedule")]
    # Two trips (T2 unknown, so one in the denominator): far below the thresholds, so counts
    # but no rates, in every window.
    sql = (
        "SELECT time_window, day_type, sum(n_scheduled), sum(n_trips), bool_and(suppressed),"
        " count(missed_rate) FROM fct_reliability GROUP BY 1, 2 ORDER BY 1"
    )
    assert rows(warehouse, sql) == [
        ("28d", "sunday", 2, 1, True, 0),
        ("90d", "sunday", 2, 1, True, 0),
        ("all", "sunday", 2, 1, True, 0),
    ]


def test_line_tables_end_to_end(warehouse: Path) -> None:
    lines = rows(warehouse, "SELECT count(*), count(DISTINCT line) FROM dim_line")
    assert lines[0][0] == lines[0][1] > 0
    # Every direction that has trips has a headsign and a stop list starting at order 1.
    sql = (
        "SELECT d.line, d.direction_id, d.headsign IS NOT NULL, min(s.stop_order)"
        " FROM dim_line_direction AS d JOIN dim_line_stop AS s USING (line, direction_id)"
        " GROUP BY ALL"
    )
    got = rows(warehouse, sql)
    assert got
    assert all(has_headsign and first == 1 for _, _, has_headsign, first in got)


def test_trip_schedules_agree_with_the_expanded_schedule(warehouse: Path) -> None:
    """The detector's trip table gives each trip the line, direction and times the outcome
    tables give it, and holds exactly the trips whose stop times matching can read."""
    trips = rows(
        warehouse,
        "SELECT schedule_version, trip_id, line, direction_id, start_s, end_s"
        " FROM dim_trip_schedule ORDER BY ALL",
    )
    assert trips
    assert trips == rows(
        warehouse,
        "SELECT DISTINCT schedule_version, trip_id, line, direction_id, start_s, end_s"
        " FROM int_schedule_expanded WHERE schedule_version IN"
        " (SELECT schedule_version FROM int_matching_versions) ORDER BY ALL",
    )
    assert [t[:2] for t in trips] == rows(
        warehouse,
        "SELECT DISTINCT schedule_version, trip_id FROM dim_trip_stop_time ORDER BY ALL",
    )
    # T2 ends at 29:45: times past midnight stay GTFS seconds.
    assert (29 * 3600 + 45 * 60) in {t[5] for t in trips}


def test_every_threshold_var_is_on_the_method_page() -> None:
    """A new dbt var that changes published numbers must appear in dim_method_params (or its
    nightly half), or be excluded here with a reason: otherwise the method page silently omits
    it (hard rule 11)."""
    import re

    import yaml  # type: ignore[import-untyped]  # dbt ships PyYAML; no stubs installed

    project = yaml.safe_load((DBT / "dbt_project.yml").read_text())
    excluded = {
        "data_dir": "where the files are, not a threshold",
        "match_rate_alert": "only gates the build (a dbt test), never changes a number",
        "match_rate_error": "only gates the build (a dbt test), never changes a number",
    }
    listed = set()
    for model in ("dim_method_params", "dim_method_params_nightly"):
        sql = (DBT / "models" / "gold" / f"{model}.sql").read_text()
        listed |= set(re.findall(r'var\("(\w+)"\)', sql))
    assert set(project["vars"]) - set(excluded) == listed
