# Quiz 060 · The web sign-in pages

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do, and why each of the three options?

```ts
const response = await fetch(apiUrl + path, {
  method,
  credentials: "include",
  headers: { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
  cache: "no-store",
});
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It calls the API from the rider's browser. `credentials: "include"` tells the browser to send the session cookie to the API's host and to keep a cookie the API sets; without it a request to another origin carries no cookie, so sign-in would appear to work and `/v1/me` would answer 401. The JSON content type is sent even with no body because the API refuses any state-changing request without it, as part of its cross-site request check: a plain HTML form on another site can't send that header. `cache: "no-store"` keeps an answer about one rider's session from being reused.

</details>

## 2. What does this do?

```ts
const started = useRef(false);
useEffect(() => {
  if (started.current) return;
  started.current = true;
  // read the token, POST it
}, [apiUrl, router]);
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It makes the effect's work happen once per page load. In development React mounts a component, unmounts it and mounts it again to surface effects that aren't safe to repeat, so the effect runs twice. A ref keeps its value across that, where a local variable wouldn't. Posting a sign-in token is not safe to repeat: the token works once, so the second POST gets "already used" and the page would show an error although the first POST signed the rider in.

</details>

## 3. What breaks if the verify page clears the fragment before it knows the outcome?

**Your answer:**

>

<details>
<summary>Model answer</summary>

An outage becomes a lost sign-in. If the API is down or the phone is offline, the POST never reaches a verdict and the token is still unused on the server. With the fragment already cleared, reloading the page has nothing to send, and the rider has to request another link (and wait for another email) for a token that was still good. Keeping it in that one case means "Try again" works. Once the API has answered, yes or no, the fragment is cleared.

</details>

## 4. What breaks if the account page showed the sign-in form whenever `/v1/me` didn't return 200?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A signed-in rider would be told to sign in again whenever the API was unreachable. They would request a link, use up their hourly limit, and learn nothing about the real problem. Only a 401 means "no session". A 503 or a network failure shows "we couldn't load your account, this is a problem on our side" with a retry, and a test asserts the sign-in form is absent in that state.

</details>

## 5. How would you change this so the account page is rendered on the server?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The site's server would need the session cookie, so the cookie would have to be set for the parent domain (`Domain=labusreliability.com`; the API already supports that through `GHOSTBUS_COOKIE_DOMAIN`). The server component would read it with `cookies()` and forward it to the API. The costs: the cookie loses its `__Host-` prefix, so any sibling subdomain can read or overwrite it, and the page can no longer be cached at all. For a page that is the same shell for everyone until one small request returns, rendering in the browser is the cheaper and safer choice.

</details>
