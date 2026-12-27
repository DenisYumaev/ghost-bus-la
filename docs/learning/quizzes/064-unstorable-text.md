# Quiz 064 · Text PostgreSQL can't hold

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do, and what are the two things it looks for?

```python
return not any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in value)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It is true when PostgreSQL text can hold the value. It looks for NUL (character 0), which PostgreSQL never stores in text, and for unpaired surrogates: half of a two-part UTF-16 code, which Python strings can hold but UTF-8 can't encode.

</details>

## 2. Why is the check called in two places rather than once for the whole request?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The values become readable in two places. Every `line` input goes through `find_line`, so one call there covers six endpoints. The trip id sits inside a base64 cursor, so its NUL exists only after `cursor.decode`; a check on the URL would see ordinary letters.

</details>

## 3. What could break if `storable_text` used `str.isprintable()` instead?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Pagination, if a Metro trip id ever held an unusual character such as a non-breaking space. The API would put the id in `next_cursor`, then refuse that cursor as bad, and the rest of the list would be unreachable. The rule should refuse only what can't work.

</details>

## 4. Why not catch the database's `DataError` and answer 400?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`DataError` also covers our own mistakes, such as a number too large for its column or a wrong cast. Answering 400 would blame the client and keep those bugs out of the 500s someone looks at.

</details>

## 5. Why does the HTTP test check the title "Line not found" and also request each URL without the NUL?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A URL that matches no route is a 404 too, so the status alone could pass for the wrong reason. The title proves the line lookup answered. The clean URL returning 200 proves the NUL was what got refused, not some other parameter.

</details>
