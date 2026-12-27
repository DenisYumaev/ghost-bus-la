# Quiz 067 · Keeping a commute through sign-in

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```ts
export function loadDraft(): Draft | null {
  try {
    const parsed: unknown = JSON.parse(window.sessionStorage.getItem(KEY) ?? "null");
    return isDraft(parsed) ? parsed : null;
  } catch {
    return null;
  }
}
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It reads the saved commute from this tab's `sessionStorage`, parses it, and returns it only if every field has the expected type; otherwise nothing. The `try` covers two failures: storage that can't be read (disabled, or blocked in some private modes) and text that isn't JSON. Typing the parse result as `unknown` forces the check before use, because whatever is stored may have been written by an older version of the page, or edited by hand.

</details>

## 2. Why does the verify page, not the builder, save the draft?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The rider is signed in only after the verify page has POSTed the token; that is the first moment a request carrying the session cookie can create the commute. The builder isn't open at that point: the emailed link opens `/auth/verify`. Saving there means the rider lands on the account page with the commute already in the list.

</details>

## 3. What broke when the sign-in form sat inside the builder's `<form>`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

HTML doesn't allow one form inside another. React builds the elements anyway, and a submit event bubbles: submitting the inner sign-in form also fired the builder's `onSubmit`, which validated the commute and posted it to the API without a session. Moving the sign-in block after the builder's `</form>` gives each form its own submit; a test asserts that asking for a link sends no save.

</details>

## 4. What breaks if a failed save after sign-in cleared the draft?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The rider's choices would be lost for a reason that wasn't theirs (the API was briefly down, the stop changed with a new schedule), and they'd have to start over. Keeping the draft and sending them to the builder, which fills itself in from it, turns the failure into one more click on "Save commute", where the real reason is then shown. The exception is a failure that can never succeed (a 409: already saved, or at the limit): then the draft is cleared and the rider goes to the account page.

</details>

## 5. How would you make the draft work when the link is opened on another device?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Store it on the server instead: when the link is requested, save the draft against the magic-link row (same token hash, same 15-minute life), and have `/v1/auth/verify` create the commute in the same transaction that creates the session. That works on any device, but it means storing a rider's commute (where they wait, and when) before they have proved they own the email, and it couples sign-in to commutes. The spec chose not to build that in v1.

</details>
