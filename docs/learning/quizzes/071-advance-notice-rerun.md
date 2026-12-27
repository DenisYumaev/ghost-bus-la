# Quiz 071 · The advance-notice gate, measured again

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. Over 41 service dates the median notice is 17.0 minutes, against 30.5 in November. Does the gate pass, and what would it take to fail it?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It passes: ADR-033's statistic is the pooled median over every announced cancellation, against 10 minutes, and 17.0 is above 10. It would fail if that same statistic, at a later re-measurement, came out under 10; then alerts become secondary by a new ADR. The other trigger is live: more than half of matched alerts suppressed as `too_late` over two weeks in production.

</details>

## 2. A first draft judged the gate on "complete days" only (days with no `unknown` outcome), where the median was higher. Why was that rejected?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Two reasons. The gate's population was changed after seeing the result, which is exactly what a rule fixed in advance is meant to prevent; only a new ADR could change it. And the filter didn't measure what it claimed: `unknown` depends on feed health inside a trip's own window (30 minutes before to an hour after), while the bias comes from gaps when the cancellation is posted, often hours earlier. Days with real gaps could pass the filter, while days were dropped for a single unknown trip.

</details>

## 3. How can a gap in the archive distort measured notice? Name effects in both directions.

**Your answer:**

>

<details>
<summary>Model answer</summary>

Notice is the scheduled start minus the first fetch of the final cancellation episode. Shorter: a cancellation posted during a gap is first fetched when the gap ends ("gap-stamped"), so it looks later than it was. Longer: if the trip briefly returned to `SCHEDULED` inside the gap, the two episodes merge and the first fetch is too early. And gaps can hide short-lived cancellations entirely, which changes who is in the sample. For gap-stamped cancellations alone, the error has one direction: notice can only be understated.

</details>

## 4. Leaving out the 271 gap-stamped cancellations moves the median from 17.0 to 19.0. Does that show the drop from November is real?

**Your answer:**

>

<details>
<summary>Model answer</summary>

No. Leaving them out assumes they look like the rest, and that is the very thing in doubt: each of their values is only a lower limit, and if they were really announced well ahead, the median could be back near November's. What the direction does show is that 17.0 is a floor as far as stamping goes, so the gate passes whatever the gaps did. Better evidence about the drop: within each outcome notice barely moved (missed 110 against 113, partial −36 against −33); the mix moved, mostly into `unknown`.

</details>

## 5. "31.4% of bootstrap draws have a median under 10 minutes." What does that mean, and what does it not mean?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Resampling whole service dates 5,000 times, about a third of the resampled medians are under 10: with a different set of days, a failing median would not be surprising. It is not "a 31% chance the true median is under 10" in a strict sense, and not the share of riders who get under 10 minutes' warning (that is the 48% announced less than 10 minutes ahead).

</details>
