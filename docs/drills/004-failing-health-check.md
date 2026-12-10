# Drill 4: deploy a build that fails its health check; confirm rollback

- **Date:** 2026-12-10, 07:13:46–07:15:30 UTC (104 s from the deploy command to its exit)
- **Milestone:** M2 (`docs/SPEC.md` M2 chaos drill; infra spec section 15, drill 4)
- **Images:** good `6453028` (deployed by a merge; that run, 48493413487, finished at 07:11:58 UTC); broken `87a6a5e`

## What was done

1. A throwaway branch, `drill/failing-health`, one commit on top of `main`: `/healthz` answers 500. Everything else in the API was unchanged. The branch was never opened as a pull request and was deleted afterwards (no such branch on the remote when checked).
2. The `api image` workflow was started by hand on that branch (run 48493659346). It built the image, passed the smoke test (which doesn't call `/healthz`) and published it as `:87a6a5e…` only. Its deploy job was skipped, as it is for any ref but `main`.
3. `make deploy-app SHA=87a6a5eb03c8dd36359b6b85f93b232e28c211f6` from the laptop. This sends the same `deploy/remote-deploy-app.sh` that the merge deploy sends.
4. A probe on the laptop requested `https://api.labusreliability.com/healthz` and then `/v1/lines`, paused 2 seconds, and repeated: 50 rounds from 07:13:41 to 07:15:56, about 2.8 s a round.

## What was expected

- The new container never becomes healthy, so the deploy fails.
- The VM redeploys the previous SHA without running migrations, and the API is healthy again.
- The command exits non-zero, so a merge deploy would show a failed run.

## What happened

From the deploy's output:

| | Result |
| --- | --- |
| New container | `starting` through the gate's 45 s poll, `unhealthy` at its 50 s poll (the image's health check: 15 s start period, then 3 failures 15 s apart). The gate polls every 5 s and counts from its own start, not the container's |
| Deploy of `87a6a5e` | `RESULT: … failed` |
| Rollback | `rolling back to 6453028… (no migration)`; healthy at the gate's 10 s poll |
| Final state | `RESULT: rolled back to 6453028…`; `DEPLOY FAILED`; `make` exited 2 (the deploy script itself exits 1, which is what a merge deploy would report) |
| On the VM afterwards (read at 07:17) | `api.tag` is `6453028`; the API container runs image `6453028`, healthy; Caddy, Postgres and ingest were not restarted (up 6 days, 2 weeks, 2 weeks) |

From the probe:

| Endpoint | What a client saw |
| --- | --- |
| `/v1/lines` | 200 on 48 of 50 rounds. One 502 at 07:14:11 (the swap to the broken container) and one at 07:15:15 (the swap back). In between, the broken image served data normally for about a minute |
| `/healthz` | 200, then one 502, then 500 from 07:14:14 to 07:15:15 (61 s), one 502, then 200 from 07:15:20 |

Both mail lines read "no email key in SSM: sign-in email stays off", on the deploy and on the rollback.

**Result: passed.** A build that fails its health check doesn't stay deployed, the previous one comes back by itself (104 s from command to exit; about 69 s between the first and last bad answer a client saw), and the command fails loudly on the laptop.

## What was found

- **Each container swap is a short gap.** One request per endpoint in each swap got a 502 from Caddy: the old container is stopped before the new one accepts connections. From the timestamps of the good answers on either side, the gap for `/v1/lines` was under 5 s on the first swap and under 7 s on the second. A failed deploy has two swaps, a good one has one. Not fixed: closing it needs two API containers behind Caddy, and nothing measured says a few seconds per deploy matters yet. Logged in `docs/ideas.md`.
- **The workflow moved `:main` on any hand-started run.** Found while preparing the drill and fixed first (#77): only a build from `main` moves `:main`. The drill's run pushed one tag, confirming the fix.
- **The first two attempts at a merge deploy failed for other reasons**, and both failed closed (no container and no `.env` changed): the role's trust policy held the wrong token subject (#71), and the deploy script misread a missing email key as an SSM outage because the VM's AWS CLI writes no error text to a regular file (#76). Runs 48491193085 and 48493413487 then deployed `ef09628` and `6453028` on merge.

## Limits

- The drill went through the laptop path. The VM-side script, where the health gate and the rollback live, is the same one a merge sends; what wasn't exercised is GitHub showing the red run and emailing the owner. That needs a broken commit on `main`, which the drill deliberately avoided.
- Only `/healthz` was broken, so riders' requests kept working during the bad minute. A build that crashes at start wasn't exercised. Its container restarts in a loop (`restart: always`) and may never report `unhealthy`, in which case the gate would wait its full 120 s before rolling back, with 502s throughout.
- **The rollback ran with no migration in play.** The broken image had the same schema, so "no migration" was trivially safe. That the previous code runs on a schema the failed build already migrated (migrations are expand-only) is still unproven by a drill.
- Also not exercised: a rollback that itself fails ("rollback ALSO failed"), and the gate timing out with no `unhealthy` status.
- A build that is healthy but wrong (bad numbers, a broken endpoint) passes the gate. The smoke test with a fresh `data_as_of` in infra spec section 6 is the planned check for that and isn't built.
- The broken image `87a6a5e` is still in the registry under its SHA. It can only be deployed by naming that SHA from the laptop.
