# Quiz 066 · The commute builder

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```ts
const ask = ++latest.current;
// ... await the line's directions ...
if (ask !== latest.current) return;
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It numbers each line or direction choice and remembers the newest number in a ref. When an answer arrives, it is used only if no newer choice was made in the meantime. Requests can finish in any order; without this, a slow answer for a line the rider already moved away from could overwrite the directions of the line now selected.

</details>

## 2. Why is the line list fetched in the page (server) but directions and stops in the component (browser)?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The line list is the same for everyone and known before the rider does anything, so the server can fetch it (cached for 5 minutes) and send a page that is ready to use. Directions and stops depend on what the rider picks, so they can only be asked for after a choice, from the browser. Fetching all lines' stops up front would be hundreds of requests for data most riders never look at.

</details>

## 3. What breaks if the builder skipped its own window checks and relied on the API's 422?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Nothing wrong would be saved, because the API and the table enforce the rules. But the rider would wait for a round trip to learn a typo, and a validation 422 can't say which field in the rider's words: the builder only knows the problem's title ("Invalid parameters"), so all it can say is "something in the form wasn't accepted". The client checks name the field and put the focus on it. The client checks exist for the rider's experience; the server checks exist for correctness. Both are needed, and they must agree, which is why both are written from the same rules in the API spec.

</details>

## 4. What breaks if the page told "already saved" and "too many commutes" apart by status code?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It can't: both are 409 Conflict, because both mean "this request conflicts with what is already stored". The page needs the problem document's `title` to say which, so the browser helper returns it on failure. Matching on the title couples the page to the API's wording; a stable machine-readable `type` per problem would be sturdier, and is worth adding if more refusals need telling apart.

</details>

## 5. How would you keep the unfinished commute when a signed-out rider signs in?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Before sending the sign-in link, save the form's values in `sessionStorage` (inside try/catch, since storage can be disabled or full). The link opens `/auth/verify` in the same browser; after a successful sign-in it checks for a saved draft, posts it to `/v1/commutes`, clears it, and goes to `/account?saved=1`. If the save fails, it keeps the draft and sends the rider back to the builder with the values filled in. `sessionStorage` is per tab and cleared when the tab closes, which suits a draft; if the link opens on another device the draft isn't there, and the rider fills the form again (web spec section 5).

</details>
