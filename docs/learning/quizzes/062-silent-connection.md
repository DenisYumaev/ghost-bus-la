# Quiz 062 · A connection that is open but silent

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```python
frame = await asyncio.wait_for(ws.recv(decode=False), timeout=self.silence_s)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It waits for the next frame from the WebSocket, but at most `silence_s` seconds (30 in production). If nothing arrives in time, `wait_for` cancels the wait and raises `TimeoutError`; the code then closes the connection and raises `StreamSilent`, and the connection loop opens a new one. Before this change the wait had no limit, so a connection that stayed open but stopped sending held ingest forever.

</details>

## 2. The connection answered every keepalive ping during the outage. Why didn't that reveal the problem?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A ping checks that the other side is there and the connection works, not that it is sending what you asked for. Metro's server kept the connection alive and simply sent no data on it. Liveness at the transport layer was fine; the failure was at the data layer, so only a check on data (frames received, snapshots written) can see it.

</details>

## 3. What breaks if the backoff kept resetting to zero on every successful connect?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Against a server that accepts connections but never sends, ingest would connect, wait 30 s, disconnect, and reconnect almost at once, forever: about two new connections a minute per stream, on a server whose limits are undocumented and whose owner we depend on. Resetting only after a connection that delivered frames makes those attempts back off to the 60 s cap between tries, and a test asserts the attempt numbers grow.

</details>

## 4. Why 30 seconds, and what do a longer and a shorter limit cost?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Normal silence is a few seconds: every entity reappears within 6.74 s, the longest gap in a 30 s capture was 5.7 s, and a new connection's first frame took up to 14 s. 30 s clears all of these with room to spare and is the vehicle-positions interval. A silent spell then costs up to about 45 s (the limit plus the new connection's first frame): one or two vehicle-position cuts and at most one trip-updates cut. A longer limit (60 s was the first draft) costs whole extra cuts on every spell. A much shorter one would cut off healthy connections during a normal pause or right after connecting, producing partial snapshots and extra connections for no gain.

</details>

## 5. How would you detect this kind of loss even if ingest itself had a bug that hid it?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Check the outcome from outside ingest: count what actually landed in S3. Each day should hold about 1,440 trip-update and 2,880 vehicle-position snapshots; a small scheduled job (or a CloudWatch metric from S3 inventory) that alerts when a day, or an hour, falls well below that catches silence, crashes, upload failures and bugs in ingest's own health logic alike. It is the same idea as the heartbeat, but it doesn't trust ingest to report on itself.

</details>
