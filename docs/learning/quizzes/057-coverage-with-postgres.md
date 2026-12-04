# Quiz 057 · Coverage measured over the whole suite

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do, and why the `0`?

```make
test:
	uv run pytest --cov --cov-report=term-missing --cov-fail-under=0
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It runs the offline tests and prints a coverage table with the lines no test reached. `pyproject.toml` sets `fail_under = 85`, which makes pytest fail when total coverage is lower. The flag overrides that to 0 for this run only, so the offline run reports coverage and never fails on it. The floor still exists; it is enforced by `make test-integration`, which doesn't pass the flag.

</details>

## 2. Offline coverage was 85.33% and with Postgres it is 96.34%. Same code, same test files. Where does the difference come from?

**Your answer:**

>

<details>
<summary>Model answer</summary>

From tests that are skipped offline. Tests marked `integration` need a real Postgres and skip themselves when `GHOSTBUS_TEST_DATABASE_URL` isn't set: 212 of the 977. They are the only tests that execute the repository modules, where the SQL lives. Offline, those lines count as never run. So the offline figure says which tests could run on that machine, not how well the code is tested.

</details>

## 3. Why not just add `# pragma: no cover` to the repository modules, or lower the floor?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Both make the number pass by making it mean less. A pragma removes the repositories from the measurement, and they are the code where a bug is most likely to be silent (a wrong join, a missing filter), so they most need the gate. A lower floor would let a real drop elsewhere through. The honest fix is to measure where everything can run.

</details>

## 4. The offline tests now run in two CI jobs. What was the alternative, and why was it rejected?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Each job could save its coverage data file as an artifact and a third job could merge them with `coverage combine` and apply the floor. That avoids running the offline tests twice (about 90 seconds on the laptop, more on a CI runner). It costs two artifact steps, a third job, and path mapping so the two files agree on file names. For a suite this size the duplication is cheaper than the plumbing, and one command, `make test-integration`, gives the same gated number locally as in CI.

</details>

## 5. What can now go wrong that couldn't before, and how would you notice?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A coverage drop is no longer caught by `make test`, the command run most often. Someone without Docker running sees only the ungated offline number and finds out in CI. The gate also now depends on the Postgres container starting: if the integration job fails to start it, the job fails, which is visible, not silent. The thing to watch is the integration job's time, since it now runs the whole suite: 6 min 33 s of its 10-minute limit on the first CI run (2 min 28 s on the laptop).

</details>
