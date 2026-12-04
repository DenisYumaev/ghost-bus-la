"""Measure how announced cancellations end: rescheduled, gone from the stream, or kept.

    uv run python scripts/research_withdrawals.py [data/ghostbus.duckdb]

Reads the local dbt build (make dbt-sync, make dbt); read-only. The query behind
docs/research/cancellation-withdrawals.md and ADR-031 (hard rule 11).

Population: cancellations first announced before the trip's scheduled start, linked
to their scheduled trip through the crosswalk (hard rule 6), on service dates that
have an outcome. `last_seen_at` is the last fetch whose chosen report was CANCELED;
`reinstated_at` is the first SCHEDULED fetch after it (pipeline spec section 6).
"""

# ruff: noqa: S608 - only constants defined in this file are interpolated.
import sys

import duckdb

DB = sys.argv[1] if len(sys.argv) > 1 else "data/ghostbus.duckdb"

# A cancellation still restated within this many minutes of the start counts as
# "still canceled at the start": fetches are a minute apart, so 5 is generous.
SLACK = "INTERVAL 5 MINUTE"

LINKED = f"""
    WITH linked AS (
        SELECT c.trip_id AS stream_trip_id, o.trip_id AS scheduled_trip_id, c.service_date,
               c.first_ever_canceled_at,
               c.last_seen_at, c.reinstated_at, o.sched_start_utc, o.sched_end_utc,
               f.outcome
        FROM stg_cancellations c
        JOIN int_trip_crosswalk x
            ON x.trip_id = c.trip_id AND x.service_date = c.service_date
        JOIN int_trip_observations o
            ON o.trip_id = x.scheduled_trip_id AND o.service_date = x.service_date
        JOIN fct_trip_outcomes f
            ON f.trip_id = o.trip_id AND f.service_date = o.service_date
        WHERE c.first_ever_canceled_at < o.sched_start_utc)
    SELECT *, CASE
        WHEN reinstated_at < sched_start_utc THEN '1 scheduled again before the start'
        WHEN reinstated_at IS NOT NULL THEN '2 scheduled again after the start'
        WHEN last_seen_at < sched_start_utc - {SLACK}
            THEN '3 left the stream before the start, never scheduled again'
        WHEN last_seen_at < sched_end_utc - {SLACK}
            THEN '4 canceled at the start, left the stream before the end'
        ELSE '5 canceled through the scheduled end' END AS ending
    FROM linked
"""

# Every return to SCHEDULED, not only the final one: the detector acts on each as it
# happens. One chosen state per fetch (stg_trip_reports.is_chosen), compared with the
# previous fetch that had the trip.
RETURNS = """
    WITH states AS (
        SELECT r.trip_id, r.service_date, r.fetched_at, r.trip_schedule_relationship AS state,
               lag(r.trip_schedule_relationship) OVER w AS previous_state
        FROM stg_trip_reports r
        JOIN stg_cancellations c USING (trip_id, service_date)
        WHERE r.is_chosen
        WINDOW w AS (PARTITION BY r.trip_id, r.service_date ORDER BY r.fetched_at)),
    returns AS (
        SELECT s.trip_id, s.service_date, s.fetched_at AS returned_at, o.sched_start_utc,
               f.outcome, c.last_seen_at > s.fetched_at AS canceled_again
        FROM states s
        JOIN stg_cancellations c USING (trip_id, service_date)
        JOIN int_trip_crosswalk x
            ON x.trip_id = s.trip_id AND x.service_date = s.service_date
        JOIN int_trip_observations o
            ON o.trip_id = x.scheduled_trip_id AND o.service_date = x.service_date
        JOIN fct_trip_outcomes f
            ON f.trip_id = o.trip_id AND f.service_date = o.service_date
        WHERE s.state = 'SCHEDULED' AND s.previous_state = 'CANCELED'
          AND s.fetched_at < o.sched_start_utc)
    SELECT * FROM returns
"""

QUERIES = {
    "stg_cancellations rows on service dates with outcomes; linked to a scheduled trip; "
    "of those, first canceled before the start": """
        WITH d AS (SELECT min(service_date) lo, max(service_date) hi FROM fct_trip_outcomes),
        c AS (SELECT c.*, o.sched_start_utc
              FROM stg_cancellations c, d
              LEFT JOIN int_trip_crosswalk x
                  ON x.trip_id = c.trip_id AND x.service_date = c.service_date
              LEFT JOIN int_trip_observations o
                  ON o.trip_id = x.scheduled_trip_id AND o.service_date = x.service_date
              WHERE c.service_date BETWEEN d.lo AND d.hi)
        SELECT count(*), count(sched_start_utc),
               count(*) FILTER (WHERE first_ever_canceled_at < sched_start_utc)
        FROM c""",
    "service dates covered, cancellations, distinct stream keys, distinct scheduled trips": f"""
        SELECT min(service_date), max(service_date), count(*),
               count(DISTINCT (stream_trip_id, service_date)),
               count(DISTINCT (scheduled_trip_id, service_date))
        FROM ({LINKED})""",
    "returns to SCHEDULED before the start (every one, not only the last): returns, trips": f"""
        SELECT count(*), count(DISTINCT (trip_id, service_date)) FROM ({RETURNS})""",
    "those returns by whether the trip was canceled again later: "
    "n, then ran / partial / missed / unknown": f"""
        SELECT canceled_again, count(*),
               count(*) FILTER (WHERE outcome = 'ran'),
               count(*) FILTER (WHERE outcome = 'partial'),
               count(*) FILTER (WHERE outcome = 'missed'),
               count(*) FILTER (WHERE outcome = 'unknown')
        FROM ({RETURNS}) GROUP BY 1 ORDER BY 1""",
    "returns later canceled again: minutes scheduled before the next CANCELED fetch, sorted": f"""
        SELECT list(round(m, 1) ORDER BY m) FROM (
            SELECT date_diff('second', r.returned_at, min(t.fetched_at)) / 60.0 AS m
            FROM ({RETURNS}) r
            JOIN stg_trip_reports t
                ON t.trip_id = r.trip_id AND t.service_date = r.service_date
               AND t.is_chosen AND t.trip_schedule_relationship = 'CANCELED'
               AND t.fetched_at > r.returned_at
            WHERE r.canceled_again
            GROUP BY r.trip_id, r.service_date, r.returned_at)""",
    "ending: n, then ran / partial / missed / unknown": f"""
        SELECT ending, count(*),
               count(*) FILTER (WHERE outcome = 'ran'),
               count(*) FILTER (WHERE outcome = 'partial'),
               count(*) FILTER (WHERE outcome = 'missed'),
               count(*) FILTER (WHERE outcome = 'unknown')
        FROM ({LINKED}) GROUP BY 1 ORDER BY 1""",
    "rescheduled before the start: minutes from reschedule to start, p10 / p50 / p90": f"""
        SELECT quantile_cont(m, [0.1, 0.5, 0.9]) FROM (
            SELECT date_diff('second', reinstated_at, sched_start_utc) / 60.0 AS m
            FROM ({LINKED}) WHERE ending LIKE '1 %')""",
}


def main() -> None:
    con = duckdb.connect(DB, read_only=True)
    for title, sql in QUERIES.items():
        print(f"\n{title}")
        for row in con.execute(sql).fetchall():
            print("  ", row)


if __name__ == "__main__":
    main()
