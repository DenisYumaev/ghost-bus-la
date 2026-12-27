# Quiz 070 · A timing test that flaked

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. Why did `test_a_connection_that_goes_silent_is_replaced` pass on the PR and fail on `main`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It ran the stream for a fixed 3 seconds and needed several things to happen inside them: 300 frames, 0.4 s of silence noticed, a reconnect, then a snapshot written more than one 1-second interval after the drop. On a laptop that takes 1.8 to 2.9 s, so the margin was a tenth of a second at worst. A busier CI runner on the merge run went past 3 s, and no snapshot had been written yet. The code under test was fine; the test's time budget was not.

</details>

## 2. Why not just change 3.0 to 6.0?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It would usually work, but it moves the same bet to a bigger number and makes every run take 6 s even when the outcome is there after 2. Waiting for the condition, with a ceiling (10 s here), is fast when the machine is fast and patient when it is slow; it only fails when the behaviour is really missing.

</details>

## 3. The helper reads the fetch log while ingest is still writing it. Can it see a half-written line?

**Your answer:**

>

<details>
<summary>Model answer</summary>

No. `FetchLog` opens, writes, flushes and fsyncs each line synchronously, on the same event loop the poll runs on, so the poll only runs between whole writes. A first draft caught `ValueError` "just in case"; review removed it, because that would also have swallowed a real bug (a malformed timestamp, a renamed key) and turned it into a silent 10 s wait.

</details>

## 4. Does the change weaken what the test proves?

**Your answer:**

>

<details>
<summary>Model answer</summary>

No. The assertions are the same: at least two connections, never two at once, the first disconnect gives the silence reason, and a snapshot is written more than one interval after that disconnect (so it came from the new connection). Only how long the test is willing to wait changed. If ingest never reconnected, the wait would hit 10 s and `server.connections >= 2` would fail, as before.

</details>

## 5. Why fix a test that "only" flakes, instead of rerunning CI?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A red `main` that everyone learns to rerun stops being a signal: the next real failure in ingest, the part that must never lose history, gets rerun too. This one went unnoticed for two hours because the merge's own PR checks were green.

</details>
