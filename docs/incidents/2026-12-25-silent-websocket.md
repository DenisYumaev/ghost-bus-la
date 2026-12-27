# 2026-12-25: silent WebSocket connections lost about half of two weeks of the archive

- **Detected:** 2026-12-25, by reading snapshot counts in S3 during a status review. Not by an alert we can confirm (see "Detection").
- **Window:** from about Dec 11 to Dec 25 (UTC), intermittently; worst on Dec 20–22 and Dec 24.
- **Impact:** about 7.1 days of trip updates and 7.6 days of vehicle positions were never captured between Dec 11 and Dec 24. Metro's realtime feed shows only the present, so that history can't be recovered. Nothing stored was lost or changed; the site and API kept serving (with old data). No rider was affected: alerts aren't live.
- **Status:** cause in our code fixed in the PR that adds this note (`fix/ingest-reconnect-on-silence`); deployed: ingest runs `4e35cee` (the merge of #81) since about 2026-12-25 22:00 UTC.

## What happened

Ingest kept running the whole time (container up, no restarts, every cut attempted, every fetch-log hour uploaded). But for long stretches its WebSocket connections delivered no frames, so the cuts found nothing and were logged as `network_error` with `no_messages`.

| UTC day | Trip updates stored (of 1,440) | Vehicle positions stored (of 2,880) |
| --- | --- | --- |
| Dec 9 | 1,410 (98%) | 2,880 (100%) |
| Dec 10 | 1,429 (99%) | 2,879 (100%) |
| Dec 11 | 1,167 (81%) | 2,391 (83%) |
| Dec 12 | 527 (37%) | 537 (19%) |
| Dec 13 | 1,316 (91%) | 2,631 (91%) |
| Dec 14 | 1,410 (98%) | 2,880 (100%) |
| Dec 15 | 1,182 (82%) | 2,875 (100%) |
| Dec 16 | 585 (41%) | 487 (17%) |
| Dec 17 | 416 (29%) | 2,799 (97%) |
| Dec 18 | 1,424 (99%) | 423 (15%) |
| Dec 19 | 984 (68%) | 1,613 (56%) |
| Dec 20 | 0 (0%) | 237 (8%) |
| Dec 21 | 0 (0%) | 0 (0%) |
| Dec 22 | 41 (3%) | 0 (0%) |
| Dec 23 | 941 (65%) | 1,559 (54%) |
| Dec 24 | 0 (0%) | 0 (0%) |
| Dec 25 (to 21:00) | 825 | 1,654 |

On Dec 21 the two connections stayed open nearly all day (6 disconnects in 24 hours) and received nothing. On Dec 25 there were 116 connect and disconnect events and data came back in part: connections that were replaced got data.

## Cause

Two things together:

1. **Metro's server stopped sending on long-lived connections without closing them.** The connection stayed open and answered keepalive pings, so the client library saw a healthy socket. This is inferred, not proven: on Dec 25 at 22:00 UTC a new 20-second connection from the VM received data normally (2,570 trip-update frames, the first after 14 s), as did one from the laptop (28,408 frames in 30 s, the first after 2.5 s).
2. **Ingest waited on such a connection forever.** `StreamRunner._receive` called `ws.recv()` with no time limit, so it reconnected only when the server closed the socket. A silent but open socket was never replaced. This is ours, and it is what turned an upstream hiccup into days of loss.

## Detection

The heartbeat is designed to catch this: it pings Healthchecks only while every feed has had a successful cut within three intervals, so a silent stream stops the pings and Healthchecks emails the owner a few minutes later (drill 1: about 4). On days that were silent only in part, pings would resume, so the owner would get DOWN and UP pairs rather than one alert. The ingest log can't show whether pings stopped: it records only failed pings (one, on Dec 15), and no ping is attempted while unhealthy. Whether DOWN emails were sent and seen has to come from Healthchecks' history, checked by the owner. If they were sent, the gap was in responding to them, not in detecting.

## What changed

- An open connection that delivers no frame for 30 s (`SILENCE_S`) is now closed and replaced, and the fetch log records the disconnect with the reason `no frames for 30 s`. Normal gaps are a few seconds (every entity reappears within 6.74 s; the longest gap in the Dec 25 capture was 5.7 s; a new connection's first frame took up to 14 s). A silent spell now costs up to about 45 s of data instead of hours: one or two vehicle-position cuts and at most one trip-updates cut.
- The reconnect backoff now resets only after a connection that delivered frames. A stream that worked and then went silent reconnects at once; a server that accepts and never sends gets connections about 31 s apart at first, growing to about 90 s (the silence limit plus the backoff, capped at 60 s), instead of one every 31 s forever.
- Tests reproduce a server that keeps the socket open and stops sending.

## Still to do

- ~~Deploy the fix to the VM.~~ Done: ingest runs image `4e35cee` (the merge of #81), up since about 2026-12-25 22:00 UTC (checked 2026-12-27).
- Owner: check Healthchecks' history for Dec 11–25.
- The outcomes for those service dates must come out `unknown`, not `missed`. Checked on a fully dark day only (2026-12-27, after the refresh to Dec 25): line 754 on Dec 21 is 166 scheduled, 166 `unknown`, 0 `missed`, reconciliation ok (`scripts/line_day_summary.py 754 2026-12-21`); on Dec 3, a normal day, 160 ran, 6 partial, 0 unknown. The gaps also understate advance notice for 271 cancellations: see the rerun in `docs/research/advance-notice.md`. Still open: the partly silent days. Missed trips jump on Dec 12–14 (`docs/ideas.md`), and Dec 12 had only part of its trip updates.
- Consider an S3-side check that doesn't depend on ingest at all: an alert when a day's snapshot count falls below, say, 90% of the expected cuts.
