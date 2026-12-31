# Quiz 075 · Reading the spool: files, cursors and a shared parser

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. The detector's cursor is just a file name, like `20261203T154000Z_0123456789abcdef.ndjson.gz`. Why does comparing names as strings give the right order, and what happens if that file has already been deleted?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The name starts with the cut time in a fixed-width format (`YYYYMMDDTHHMMSSZ`), so string order is time order; cuts are on a 60-second grid, so grid files never share a time. (One edge: ingest's final cut at shutdown is off the grid, and can land in the same second as a grid cut; then the two sort by hash, and the shutdown file may be skipped. It's tiny and recorded in `docs/ideas.md`.) `pending()` returns every snapshot whose name sorts after the cursor, and never needs the cursor's own file to exist: the janitor may have deleted it after it was processed and uploaded.

</details>

## 2. Why did the frame parser move from `ghostbus_decode` to `ghostbus_core`, instead of the detector importing it from decode?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`ghostbus_decode` brings DuckDB, dbt and boto3 with it, and ADR-006 says the hot path depends on nothing from the batch path, so a broken batch install can't stop alerts. Copying the parser instead would give two readings of Metro's fields that could drift apart, which is exactly the disagreement ADR-006 decision 3 guards against. The parser needs only the standard library and the service-date rule, which already live in core.

</details>

## 3. A snapshot has 300 good frames and one frame whose `directionId` is 7. What does the detector do, and why not stop on that snapshot?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It reads the 300 frames, skips the bad one and counts it in `n_quarantined`. If that trip has no other report, it's absent from this snapshot, and absence never withdraws (ADR-031 decision 3): the worst case is an alert one snapshot later. But if Metro sent the trip twice and the bad frame was the newer copy, the stale copy becomes the state, which can withdraw an event; the batch decode skips the same frame, so the site agrees, and an alert on the quarantine count makes it visible. Stopping instead would block every rider's alerts for one malformed message. A change in the feed's shape is caught by the schema fingerprint.

</details>

## 4. What makes a snapshot "unreadable", and what does the detector do then?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Problems with the file as a whole: it can't be read (gone or no permission), it isn't complete gzip (truncated), or the sha256 of its uncompressed content doesn't match the 16 hex characters in its name. The detector fails closed: it keeps its cursor, raises `detector_blocked`, and retries the same file every minute. It never guesses at a file it can't verify.

</details>

## 5. The snapshot's `fetched_at` is taken from its file name. Why is that the right clock, and what would go wrong with the file's modification time?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The name's time is the cut time, which is what the fetch log records as `fetched_at` and what the pipeline uses, so alerts and statistics judge "before the scheduled start" with the same instant. A modification time is when the file was written or copied: it shifts if the spool is restored or the write is delayed, and it would make withdrawal decisions depend on disk events rather than on when Metro's state was captured (ADR-031 decision 2).

</details>
