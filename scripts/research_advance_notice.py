"""Measure how far ahead Metro announces a cancellation (the M1 product gate, SPEC 2.6).

    uv run python scripts/research_advance_notice.py [data/ghostbus.duckdb]

Reads the local dbt build (make dbt-sync, make dbt); read-only. The query behind
docs/research/advance-notice.md and ADR-033 (hard rule 11).

Population: scheduled trips with `announced` true in fct_trip_outcomes: marked CANCELED
and not scheduled again before the scheduled start (ADR-024 decision 7, ADR-031).
`advance_notice_s` is the scheduled start (departure from the first stop) minus the
first fetch of the final cancellation episode; negative when announced after the start.

Stop-level notice adds each stop's scheduled offset from the first stop, read from the
same schedule version's stop times (both are schedule-side keys, so no crosswalk is
needed; hard rule 6 is about joining realtime to schedule).
"""

# ruff: noqa: S608 - only constants defined in this file are interpolated.
import random
import statistics
import sys

import duckdb

DB = sys.argv[1] if len(sys.argv) > 1 else "data/ghostbus.duckdb"

# The gate's threshold (SPEC 2.6): a median under this many minutes demotes alerts.
GATE_MIN = 10
# An alert is suppressed as too_late once now is this far past the rider's stop
# departure (alerts spec section 5.3).
TOO_LATE_MIN = 2
BOOTSTRAP_DRAWS = 5000
BOOTSTRAP_SEED = 20261209

ANNOUNCED = """
    SELECT o.service_date, o.schedule_version, o.trip_id, o.outcome, d.day_type,
           o.advance_notice_s / 60.0 AS notice_min
    FROM fct_trip_outcomes o
    JOIN int_service_day_types d USING (service_date)
    WHERE o.announced
"""

# One row per announced trip per stop: the notice a rider waiting at that stop had.
# position is 0 at the first stop and 1 at the last.
AT_STOP = f"""
    SELECT a.*, st.stop_sequence,
           a.notice_min + (st.departure_s - e.start_s) / 60.0 AS stop_notice_min,
           (st.departure_s - e.start_s) * 1.0 / nullif(e.end_s - e.start_s, 0) AS position
    FROM ({ANNOUNCED}) a
    JOIN int_schedule_expanded e USING (service_date, schedule_version, trip_id)
    JOIN dim_stop_times st USING (schedule_version, trip_id)
"""

SHARES = f"""
    count(*) AS n,
    round(median(notice_min), 1) AS median_min,
    round(avg((notice_min <= 0)::int), 3) AS at_or_after_start,
    round(avg((notice_min >= {GATE_MIN})::int), 3) AS ge_{GATE_MIN},
    round(avg((notice_min >= 30)::int), 3) AS ge_30,
    round(avg((notice_min >= 60)::int), 3) AS ge_60
"""

QUERIES = {
    "service dates: first, last, count; scheduled trips; announced cancellations": """
        SELECT min(service_date), max(service_date), count(DISTINCT service_date),
               count(*), count(*) FILTER (WHERE announced)
        FROM fct_trip_outcomes""",
    "notice at the first stop, minutes: p10 / p25 / p50 / p75 / p90": f"""
        SELECT quantile_cont(notice_min, [0.1, 0.25, 0.5, 0.75, 0.9]) FROM ({ANNOUNCED})""",
    f"all: n, median, share at or after the start, share >= {GATE_MIN} / 30 / 60 min": f"""
        SELECT {SHARES} FROM ({ANNOUNCED})""",
    "the same by day type": f"""
        SELECT day_type, count(DISTINCT service_date) AS days, {SHARES}
        FROM ({ANNOUNCED}) GROUP BY 1 ORDER BY 1""",
    "the same by service date": f"""
        SELECT service_date, day_type, {SHARES}
        FROM ({ANNOUNCED}) GROUP BY 1, 2 ORDER BY 1""",
    "the same by outcome": f"""
        SELECT outcome, {SHARES} FROM ({ANNOUNCED}) GROUP BY 1 ORDER BY 2 DESC""",
    "announced before the start: count per 10 minutes of notice, 0 to 120": f"""
        SELECT (floor(notice_min / 10) * 10)::int AS from_min, count(*)
        FROM ({ANNOUNCED}) WHERE notice_min > 0 AND notice_min < 120
        GROUP BY 1 ORDER BY 1""",
    f"trip x stop pairs: n, median notice at the stop, share an alert could still be sent "
    f"(notice > -{TOO_LATE_MIN} min), share >= {GATE_MIN} / 30 min": f"""
        SELECT count(*), round(median(stop_notice_min), 1),
               round(avg((stop_notice_min > -{TOO_LATE_MIN})::int), 3),
               round(avg((stop_notice_min >= {GATE_MIN})::int), 3),
               round(avg((stop_notice_min >= 30)::int), 3)
        FROM ({AT_STOP})""",
    "the same by where the stop is on the trip (quarter of scheduled running time)": f"""
        SELECT least(floor(position * 4), 3)::int + 1 AS quarter, count(*),
               round(median(stop_notice_min), 1),
               round(avg((stop_notice_min > -{TOO_LATE_MIN})::int), 3),
               round(avg((stop_notice_min >= {GATE_MIN})::int), 3),
               round(avg((stop_notice_min >= 30)::int), 3)
        FROM ({AT_STOP}) WHERE position IS NOT NULL GROUP BY 1 ORDER BY 1""",
    "the same for weekdays only": f"""
        SELECT count(*), round(median(stop_notice_min), 1),
               round(avg((stop_notice_min > -{TOO_LATE_MIN})::int), 3),
               round(avg((stop_notice_min >= {GATE_MIN})::int), 3),
               round(avg((stop_notice_min >= 30)::int), 3)
        FROM ({AT_STOP}) WHERE day_type = 'weekday'""",
}


def percentile(sorted_values: list[float], p: float) -> float:
    """Linear-interpolated percentile of an already sorted list (p in 0..1)."""
    k = (len(sorted_values) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def cluster_bootstrap(by_date: dict[object, list[float]]) -> None:
    """95% intervals for the pooled median and the share at or above the gate.

    Service dates are resampled whole, with replacement: cancellations on one day
    share a cause (a storm, a short-staffed division), so they aren't independent.
    """
    rng = random.Random(BOOTSTRAP_SEED)  # noqa: S311 - a reproducible resample, not a secret
    dates = list(by_date)
    medians: list[float] = []
    shares: list[float] = []
    for _ in range(BOOTSTRAP_DRAWS):
        sample = [v for d in rng.choices(dates, k=len(dates)) for v in by_date[d]]
        medians.append(statistics.median(sample))
        shares.append(sum(v >= GATE_MIN for v in sample) / len(sample))
    medians.sort()
    shares.sort()
    print(
        f"\ncluster bootstrap over {len(dates)} service dates, {BOOTSTRAP_DRAWS} draws, "
        f"seed {BOOTSTRAP_SEED}"
    )
    print(
        "   pooled median, 2.5% / 97.5%:",
        round(percentile(medians, 0.025), 1),
        round(percentile(medians, 0.975), 1),
    )
    print(
        f"   share >= {GATE_MIN} min, 2.5% / 97.5%:",
        round(percentile(shares, 0.025), 3),
        round(percentile(shares, 0.975), 3),
    )
    print(
        f"   share of draws with a median under {GATE_MIN} min:",
        round(sum(m < GATE_MIN for m in medians) / len(medians), 3),
    )


def main() -> None:
    con = duckdb.connect(DB, read_only=True)
    for title, sql in QUERIES.items():
        print(f"\n{title}")
        for row in con.execute(sql).fetchall():
            print("  ", row)

    by_date: dict[object, list[float]] = {}
    rows = con.execute(
        f"SELECT service_date, notice_min FROM ({ANNOUNCED}) ORDER BY 1, 2"
    ).fetchall()
    for service_date, notice_min in rows:
        by_date.setdefault(service_date, []).append(notice_min)
    daily = sorted(statistics.median(v) for v in by_date.values())
    print("\nper-day medians, sorted:", [round(m, 1) for m in daily])
    print("   median of the per-day medians:", round(statistics.median(daily), 1))
    print(f"   days with a median under {GATE_MIN} min:", sum(m < GATE_MIN for m in daily))
    cluster_bootstrap(by_date)


if __name__ == "__main__":
    main()
