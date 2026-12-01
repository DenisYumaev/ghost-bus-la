# Quiz 053 · Account tables and sign-in tokens

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```sql
token_hash bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

The column holds the SHA-256 of a sign-in token and is the table's key, so verifying a link is one primary-key lookup. The check accepts only 32-byte values. It can't prove a value is a hash, but it does stop code from storing something of another size there by mistake, and it documents the column's meaning where it can't drift from the code.

</details>

## 2. What does this do?

```python
raw = base64.urlsafe_b64decode(candidate + "=")
if _encode(raw) != candidate:
    raise MalformedToken("not a token")
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It decodes the presented token and refuses it unless encoding the bytes again gives back the same text. 43 base64 characters carry 258 bits but the token is 256, so the last character has 4 bits the decoder ignores: 16 strings decode to the same bytes. The check leaves exactly one accepted spelling per token. `test_one_secret_has_one_spelling` tries all 64 last characters.

</details>

## 3. What breaks if…

…the tokens were hashed with bcrypt instead of SHA-256?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Nothing gets safer and two things get worse. bcrypt is salted, so the same token hashes differently each time and you can no longer look a session up by its hash; you'd need another identifier. And it's deliberately slow (tens of milliseconds), paid on every authenticated request. Slow hashes protect guessable, human-chosen passwords. A 256-bit random token can't be guessed, so a fast hash is enough.

</details>

## 4. What breaks if…

…`app.magic_link` had a `user_id` foreign key instead of an `email` column?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A link could only be created for an existing user, so the request handler would have to either create the account before the email is proven, or behave differently for unknown emails. Different behavior (a different response, or a measurably different amount of work) reveals whether an email has an account, which the spec forbids. With `email`, the request does the same insert either way and the user row is created at verification.

</details>

## 5. How would you change it to…

…let a rider see and revoke their signed-in devices?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Add nullable columns to `app.session` in an expand-only migration (a label from the user agent, and perhaps a coarse location), list sessions by `user_id` (the index exists), and delete one by a public identifier. The public identifier must not be `id_hash`: add a separate random `id` column so the API never sends out anything derived from the cookie's secret. Revocation is a row delete, which works because sessions are server-side rather than signed tokens.

</details>
