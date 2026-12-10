# Quiz 061 · The commute table

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this constraint do, and why is it written this way?

```sql
CONSTRAINT commute_days_ascending CHECK (
    (days_of_week[1] < days_of_week[2]) IS NOT FALSE
    AND (days_of_week[2] < days_of_week[3]) IS NOT FALSE
    -- ... through [6] < [7]
)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It requires the days to be in strictly ascending order, which also means no day appears twice. A CHECK constraint may only look at the row being written and can't contain a subquery, so "count the distinct values" isn't available. Comparing each element with the next needs neither. Reading past the end of an array gives NULL, a comparison with NULL is NULL, and `NULL IS NOT FALSE` is true, so an array of three days passes the comparisons that involve positions four to seven. The other rules (values 0 to 6, one to seven of them, no NULLs, one dimension) are in a second constraint.

</details>

## 2. What does this do?

```sql
CREATE INDEX commute_match_idx ON app.commute (line, direction_id) WHERE active;
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It builds an index of commutes by line and direction, but only for rows where `active` is true: a partial index. When a trip on line 720, direction 0 is canceled, the detector asks "which active commutes are on this line and direction?", and this index answers without reading the whole table. Paused commutes aren't in it, so it stays smaller and the detector never has to skip them. A query only uses it if its own `WHERE` includes `active`.

</details>

## 3. What breaks if `window_start` and `window_end` were `timestamptz` instead of `time`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A commute is "between 07:15 and 08:00 on weekdays", a time on the wall clock at the rider's stop, repeated on many dates. A `timestamptz` is one instant on one date. Storing one would force a choice of date and UTC offset, and when Los Angeles changes its clocks, the stored instant would be an hour off from what the rider meant: alerts for the 07:30 bus would stop matching. `time` holds exactly what was said, and the matching query converts each trip's departure to local time before comparing (hard rule 5).

</details>

## 4. What breaks if the limit of 10 commutes per rider were checked in the API with a plain `SELECT count(*)` before the insert?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Two requests arriving together can both count 9, both pass, and both insert: the rider ends with 11. Each request made a correct decision on what it saw; neither saw the other. The count and the insert must happen as one step that others wait for, for example by locking the rider's row (or taking an advisory lock on the rider's id) at the start of the transaction. The sign-in rate limits had the same shape and use the same fix.

</details>

## 5. How would you change the table so a rider could save two commutes at the same stop and window with different days?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The unique key would have to include the days, and "different days" would have to mean "no day in common", or one cancellation would again alert twice. A plain unique key on the array only blocks identical arrays; `[0,1]` and `[1,2]` would both be allowed and overlap on Tuesday. Overlap is what an exclusion constraint expresses, but it can't be put on this table as it stands: exclusion needs a GiST index, core PostgreSQL has no GiST support for arrays, and the one extension that adds it (`intarray`) covers `integer[]`, not `smallint[]` (the scalar columns would need `btree_gist` as well). The plainer route is a child table with one row per commute and day and an ordinary unique key. The simpler product answer is the current one: one commute per stop and window, and the rider edits its days.

</details>
