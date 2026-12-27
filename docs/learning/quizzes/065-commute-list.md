# Quiz 065 · The commute list

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do, and why is it needed here?

```tsx
const sessionLost = useCallback(() => setState({ step: "signedOut", notice: "signedOut" }), []);
<CommuteList apiUrl={apiUrl} onSignedOut={sessionLost} />
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

`useCallback` returns the same function object on every render, as long as its dependency list (here empty) doesn't change. `CommuteList` fetches the commutes in an effect whose dependencies include `onSignedOut`. With an inline arrow function the parent would pass a new function each time it re-rendered (for example when the rider opens the account-delete confirmation), so the list would fetch again and reset itself, dropping a confirmation it had open. It wouldn't loop forever: the list's own state changes don't re-render the parent. Keeping the identity stable means the list fetches once.

</details>

## 2. What does `daysLabel([0, 1, 2, 4, 5])` return, and why not "Mon–Sat"?

**Your answer:**

>

<details>
<summary>Model answer</summary>

"Mon, Tue, Wed, Fri, Sat". A range is used only when every day in the list follows the previous one; Thursday is missing, so "Mon–Sat" would claim alerts on a day the rider didn't choose. Three named cases come first (weekdays, weekends, every day), then a consecutive run of three or more as a range, then a plain list.

</details>

## 3. What breaks if pausing showed "Paused" immediately and only then called the API?

**Your answer:**

>

<details>
<summary>Model answer</summary>

If the request failed (the API down, a lost connection), the screen would say the commute is paused while the server still has it active, and the rider would keep getting alerts they believe they turned off, or, after a refresh, see it flip back without explanation. For a control whose whole point is "stop emailing me", the screen should change only after the server agrees. The cost is a short wait, shown by the disabled button.

</details>

## 4. What breaks if a 404 on pause were shown as "That didn't work"?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The rider would be stuck with a commute that no longer exists (deleted in another tab, or the account was reset), and every retry would fail the same way. A 404 here means the commute is gone, which is the outcome a delete wanted and makes a pause moot, so the list drops it. Only answers that might succeed later (503, a network failure) are shown as "try again".

</details>

## 5. Two pauses are in flight; the first answer arrives. Why does the code write `setState(s => ...)` and not `setState({ ...ready, commutes: ... })`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`ready` is the list as it was when that click happened. If the second answer is applied to the first click's copy, the first result is thrown away: commute A shows active again although the server paused it, or a deleted commute comes back. The function form receives the newest state at the moment the update is applied, so each answer changes only its own commute and keeps everything else. The busy flags are a list for the same reason: one answer must not clear another request's flag.

</details>

## 6. How would you show the stop's name instead of its id?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Two options. The API could add `stop_name` to the commute response by joining `serving.line_stop` in the schedule version in force, one change in `repos/commutes.py` and a regenerated client type. Or the page could fetch each line's stops (`GET /v1/lines/{line}/stops`) and look names up, which costs a request per line and duplicates data the server already has. The first is better: one query, and the name stays correct when the schedule changes, because it is looked up at read time.

</details>
