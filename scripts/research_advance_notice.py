"""Measure how far ahead Metro announces a cancellation (the M1 product gate, SPEC 2.6).

    uv run python scripts/research_advance_notice.py [--exclude-gap-stamped] [data/ghostbus.duckdb]

The gate's statistic (ADR-033) is computed over every announced cancellation: run without
flags for it. --exclude-gap-stamped is a sensitivity check only. It leaves out cancellations
whose final episode was first fetched at the fetch that ended a gap of more than GAP_S
between trip-update fetches: those may have been announced at any time during the gap, so
their notice is unknown and can only be understated. The silent-connection incident of
about Dec 11-25, 2026 (docs/incidents/2026-12-25-silent-websocket.md) made many such gaps.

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

_flags = [a for a in sys.argv[1:] if a.startswith("-")]
if set(_flags) - {"--exclude-gap-stamped"}:
    sys.exit(f"unknown option(s): {', '.join(sorted(set(_flags) - {'--exclude-gap-stamped'}))}")
EXCLUDE_GAP_STAMPED = "--exclude-gap-stamped" in _flags
_paths = [a for a in sys.argv[1:] if not a.startswith("-")]
DB = _paths[0] if _paths else "data/ghostbus.duckdb"

# A gap between trip-update fetches longer than this many seconds (they are cut every 60).
GAP_S = 150

# Announced trips (schedule-side keys, through the crosswalk; hard rule 6) whose final
# cancellation episode was first fetched at the fetch that ended a gap.
GAP_STAMPED = f"""
    SELECT x.service_date, x.schedule_version, x.scheduled_trip_id AS trip_id
    FROM stg_cancellations c
    JOIN int_trip_crosswalk x
        ON x.trip_id = c.trip_id AND x.service_date = c.service_date
       AND x.match_method <> 'unmatched'
    JOIN (SELECT fetched_at, lag(fetched_at) OVER (ORDER BY fetched_at) AS prev
          FROM (SELECT DISTINCT fetched_at FROM stg_trip_reports)) f
        ON f.fetched_at = c.first_seen_at
    WHERE date_diff('second', f.prev, f.fetched_at) > {GAP_S}
"""
_EXCLUDE = f"""
    AND NOT EXISTS (SELECT 1 FROM ({GAP_STAMPED}) g
                    WHERE g.service_date = o.service_date
                      AND g.schedule_version = o.schedule_version AND g.trip_id = o.trip_id)
"""

# The gate's threshold (SPEC 2.6): a median under this many minutes demotes alerts.
GATE_MIN = 10
# An alert is suppressed as too_late once now is this far past the rider's stop
# departure (alerts spec section 5.3).
TOO_LATE_MIN = 2
BOOTSTRAP_DRAWS = 5000
BOOTSTRAP_SEED = 20261209

ANNOUNCED = f"""
    SELECT o.service_date, o.schedule_version, o.trip_id, o.outcome, d.day_type,
           o.advance_notice_s / 60.0 AS notice_min
    FROM fct_trip_outcomes o
    JOIN int_service_day_types d USING (service_date)
    WHERE o.announced
    {_EXCLUDE if EXCLUDE_GAP_STAMPED else ""}
"""

# One row per announced trip per stop visit (stop_sequence): the notice a rider waiting
# there had. The last stop is left out: nobody boards at the end of the line, and it has
# the most notice of the trip. A stop's time is its departure, or its arrival when the
# departure is blank, as in int_schedule_expanded. position is 0 at the first stop and
# approaches 1 at the last.
AT_STOP = f"""
    SELECT a.*, st.stop_sequence,
           a.notice_min + (coalesce(st.departure_s, st.arrival_s) - e.start_s) / 60.0
               AS stop_notice_min,
           (coalesce(st.departure_s, st.arrival_s) - e.start_s) * 1.0
               / nullif(e.end_s - e.start_s, 0) AS position
    FROM ({ANNOUNCED}) a
    JOIN int_schedule_expanded e USING (service_date, schedule_version, trip_id)
    JOIN dim_stop_times st USING (schedule_version, trip_id)
    QUALIFY st.stop_sequence < max(st.stop_sequence)
        OVER (PARTITION BY a.service_date, a.schedule_version, a.trip_id)
"""

# The stream-side cancellation record of each announced trip, reached through the
# crosswalk (hard rule 6), for the two sensitivity checks.
STREAM = f"""
    SELECT a.*, o.sched_start_utc, c.first_seen_at, c.first_ever_canceled_at
    FROM ({ANNOUNCED}) a
    JOIN fct_trip_outcomes o USING (service_date, schedule_version, trip_id)
    JOIN int_trip_crosswalk x
        ON x.scheduled_trip_id = a.trip_id AND x.service_date = a.service_date
       AND x.schedule_version = a.schedule_version AND x.match_method <> 'unmatched'
    JOIN stg_cancellations c ON c.trip_id = x.trip_id AND c.service_date = x.service_date
"""

STOP_SHARES = f"""
    count(*) AS n, count(stop_notice_min) AS n_with_time,
    round(median(stop_notice_min), 1),
    round(avg((stop_notice_min >= -{TOO_LATE_MIN})::int), 3),
    round(avg((stop_notice_min >= {GATE_MIN})::int), 3),
    round(avg((stop_notice_min >= 30)::int), 3)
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
    "whole build: service dates first, last, count; scheduled trips; announced "
    "cancellations; of which gap-stamped": f"""
        SELECT min(service_date), max(service_date), count(DISTINCT service_date),
               count(*), count(*) FILTER (WHERE announced),
               (SELECT count(*) FROM fct_trip_outcomes o WHERE o.announced
                  AND EXISTS (SELECT 1 FROM ({GAP_STAMPED}) g
                              WHERE g.service_date = o.service_date
                                AND g.schedule_version = o.schedule_version
                                AND g.trip_id = o.trip_id))
        FROM fct_trip_outcomes""",
    "gap-stamped announced cancellations by service date (whole build)": f"""
        SELECT service_date, count(*) FROM ({GAP_STAMPED}) g
        JOIN fct_trip_outcomes o USING (service_date, schedule_version, trip_id)
        WHERE o.announced GROUP BY 1 ORDER BY 1""",
    "schedule versions: version, first and last service date in force": """
        SELECT schedule_version, min(service_date), max(service_date)
        FROM fct_trip_outcomes GROUP BY 1 ORDER BY 2""",
    "notice at the first stop, minutes: p10 / p25 / p50 / p75 / p90": f"""
        SELECT quantile_cont(notice_min, [0.1, 0.25, 0.5, 0.75, 0.9]) FROM ({ANNOUNCED})""",
    f"all: n, median, share at or after the start, share >= {GATE_MIN} / 30 / 60 min": f"""
        SELECT {SHARES} FROM ({ANNOUNCED})""",
    f"share of trips where an alert could still be sent at the first stop "
    f"(notice >= -{TOO_LATE_MIN} min)": f"""
        SELECT round(avg((notice_min >= -{TOO_LATE_MIN})::int), 3) FROM ({ANNOUNCED})""",
    "the same by day type": f"""
        SELECT day_type, count(DISTINCT service_date) AS days_with_cancellations, {SHARES}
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
    f"trip x stop-visit pairs, last stop excluded: n, n with a stop time, median notice "
    f"at the stop, share an alert could still be sent (notice >= -{TOO_LATE_MIN} min), "
    f"share >= {GATE_MIN} / 30 min": f"""
        SELECT {STOP_SHARES} FROM ({AT_STOP})""",
    "the same by where the stop is on the trip (quarter of scheduled running time)": f"""
        SELECT greatest(least(floor(position * 4), 3), 0)::int + 1 AS quarter, {STOP_SHARES}
        FROM ({AT_STOP}) WHERE position IS NOT NULL GROUP BY 1 ORDER BY 1""",
    "the same for weekdays only": f"""
        SELECT {STOP_SHARES} FROM ({AT_STOP}) WHERE day_type = 'weekday'""",
    "sensitivity: trips whose first-ever cancellation was before the start but whose final "
    "episode began at or after it; median and share >= gate if notice ran from the first-ever "
    "cancellation": f"""
        SELECT count(*) FILTER (WHERE first_ever_canceled_at < sched_start_utc
                                  AND first_seen_at >= sched_start_utc),
               round(median(date_diff('second', first_ever_canceled_at, sched_start_utc)
                            / 60.0), 1),
               round(avg((date_diff('second', first_ever_canceled_at, sched_start_utc)
                          / 60.0 >= {GATE_MIN})::int), 3),
               count(*)
        FROM ({STREAM})""",
    f"sensitivity: gaps over {GAP_S} s between trip-update fetches (n, longest in minutes); "
    "announced trips first seen at the fetch that ended one, and their notice": f"""
        WITH f AS (SELECT fetched_at, lag(fetched_at) OVER (ORDER BY fetched_at) AS prev
                   FROM (SELECT DISTINCT fetched_at FROM stg_trip_reports)),
        gaps AS (SELECT fetched_at, date_diff('second', prev, fetched_at) / 60.0 AS gap_min
                 FROM f WHERE date_diff('second', prev, fetched_at) > {GAP_S})
        SELECT (SELECT count(*) FROM gaps), (SELECT round(max(gap_min), 1) FROM gaps),
               count(*), list(round(s.notice_min, 1) ORDER BY s.notice_min)
        FROM ({STREAM}) s JOIN gaps g ON g.fetched_at = s.first_seen_at""",
}


def percentile(sorted_values: list[float], p: float) -> float:
    """Linear-interpolated percentile of an already sorted list (p in 0..1)."""
    k = (len(sorted_values) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def cluster_bootstrap(
    by_date: dict[object, list[float]], stops_by_date: dict[object, tuple[int, int]]
) -> None:
    """95% intervals for the pooled median, the share at or above the gate, and the
    stop-level share an alert could still be sent for.

    Service dates are resampled whole, with replacement: cancellations on one day
    share a cause (a storm, a short-staffed division), so they aren't independent.
    The last lines resample single cancellations instead, to show what ignoring that
    would claim.
    """
    rng = random.Random(BOOTSTRAP_SEED)  # noqa: S311 - a reproducible resample, not a secret
    dates = list(by_date)
    medians: list[float] = []
    shares: list[float] = []
    stop_shares: list[float] = []
    for _ in range(BOOTSTRAP_DRAWS):
        drawn = rng.choices(dates, k=len(dates))
        sample = [v for d in drawn for v in by_date[d]]
        medians.append(statistics.median(sample))
        shares.append(sum(v >= GATE_MIN for v in sample) / len(sample))
        stop_shares.append(
            sum(stops_by_date[d][0] for d in drawn) / sum(stops_by_date[d][1] for d in drawn)
        )
    medians.sort()
    shares.sort()
    stop_shares.sort()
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
    print(
        "   stop level, share an alert could still be sent, 2.5% / 97.5%:",
        round(percentile(stop_shares, 0.025), 3),
        round(percentile(stop_shares, 0.975), 3),
    )

    everything = [v for values in by_date.values() for v in values]
    naive = sorted(
        statistics.median(rng.choices(everything, k=len(everything)))
        for _ in range(BOOTSTRAP_DRAWS)
    )
    print(
        "   for comparison, resampling single cancellations: pooled median, 2.5% / 97.5%:",
        round(percentile(naive, 0.025), 1),
        round(percentile(naive, 0.975), 1),
    )


def main() -> None:
    con = duckdb.connect(DB, read_only=True)
    if EXCLUDE_GAP_STAMPED:
        print(
            "--exclude-gap-stamped: a SENSITIVITY CHECK, not the gate's statistic. Every query "
            "below leaves out announced cancellations first fetched right after a gap."
        )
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

    stops_by_date: dict[object, tuple[int, int]] = {}
    print("\nstop level by service date: pairs, share an alert could still be sent")
    for service_date, sendable, pairs in con.execute(
        f"""SELECT service_date, count(*) FILTER (WHERE stop_notice_min >= -{TOO_LATE_MIN}),
                   count(stop_notice_min)
            FROM ({AT_STOP}) GROUP BY 1 ORDER BY 1"""
    ).fetchall():
        stops_by_date[service_date] = (sendable, pairs)
        print("  ", service_date, pairs, round(sendable / pairs, 3))
    cluster_bootstrap(by_date, stops_by_date)


if __name__ == "__main__":
    main()
