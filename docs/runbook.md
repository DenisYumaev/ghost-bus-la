# Runbook

One entry per alert (infra spec, section 9). Each says what the alert means, how to confirm it, how to fix it, and how to verify the fix. Every alert rule links to its entry here.

Shell access to the VM is through SSM only:

```bash
aws ssm start-session --target "$(terraform -chdir=infra output -raw instance_id)"
```

Useful commands on the VM (`sudo -i` first; ingest runs as the Compose project `ghost-bus-la`):

```bash
cd /opt/ghost-bus-la
docker compose --project-name ghost-bus-la -f compose.ingest.yml --env-file .env ps
docker compose --project-name ghost-bus-la -f compose.ingest.yml --env-file .env logs --tail 50 ingest
docker exec ghost-bus-la-ingest-1 python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8081/healthz').read().decode())"
cat ingest.tag   # the SHA currently deployed
```

---

## ingest-heartbeat-missed

**Alert:** `ingest_heartbeat_missed` (Healthchecks.io check `ghost-bus-la ingest`, by email). Check period 1 minute, grace 3 minutes: the email arrives about 4 minutes after the last ping (drill 1: received about 4 minutes after ingest stopped).

**What it means.** Ingest pings only while *every* feed is healthy (a `written` or `duplicate` snapshot within three of its intervals). So one of these happened: the VM is down; the container is crash-looping or stopped; a stream has stopped producing snapshots (Metro down, a server-side change, a stuck connection); or the heartbeat URL can't be read (`heartbeat_disabled` in the logs). **While it lasts, cancellation history may be missing from the archive.**

**How to confirm**

1. Is the VM up? `aws ec2 describe-instance-status --instance-ids <id> --include-all-instances` (see [vm-status-check](#vm-status-check)).
2. Is the container running and healthy? `ps` (above). `Restarting` means a crash loop; read the logs.
3. Which feed is failing? `/healthz` (above) lists each feed's `seconds_since_success`.
4. Is it Metro? The fetch log lines show `connect_failed` or `disconnect` with close codes; `network_error` cuts mean nothing arrived.

**How to fix**

- Crash loop from bad config: the logs show `config_error`; fix the `.env` or redeploy.
- Crash loop from a bug: roll back by deploying the previous SHA (`make deploy-ingest SHA=<previous>`), then fix forward.
- A stream stuck connected but silent: since 2026-12-25 ingest replaces such a connection by itself after 30 s without a frame (the fetch log shows `disconnect` with the reason `no frames for 30 s`, then `connect`). If cuts stay `network_error` while those reconnects keep happening, Metro is sending nothing to new connections either: treat it as Metro down. A container restart (`... restart ingest`) is still the manual fallback; the spool keeps everything already captured. Background: `docs/incidents/2026-12-25-silent-websocket.md`.
- Metro is down: nothing to fix. Confirm backoff in the logs (`connect_failed` spaced out to 60 s) and note the outage; the fetch log records it, so those trips will be `unknown`, not `missed`.
- `heartbeat_disabled`: the SSM parameter `/ghost-bus-la/heartbeat-url` is missing or unreadable. Store it, then restart the container.

**How to verify the fix.** `/healthz` returns `ok`; Healthchecks shows the check up again; new snapshots appear in `bronze/<feed>/dt=<today>/`.

**Afterwards.** An outage over 5 minutes, or any lost data, gets an incident write-up in `docs/incidents/` (ADR-003).

---

## ingest-deploy-failed

**When.** `make deploy-ingest` prints `DEPLOY FAILED`.

**What it means.** The new image didn't become healthy within 3 minutes. The remote script already **rolled back** to the previous SHA if there was one; the output says `rolled back to <sha>` or `rollback ALSO unhealthy`.

**How to fix.** Read the 30 log lines printed with the failure. Fix the cause in a PR, merge, and deploy the new SHA. If the rollback also failed, treat it as [ingest-heartbeat-missed](#ingest-heartbeat-missed): the archive may be down.

**Note.** A deploy restarts ingest. The gap is the stop (final cuts and upload, up to 90 s) plus startup; the fetch log shows it. Deploy only when the image changed (infra spec, section 6).

---

## app-deploy-failed

**Alert:** the `api image` workflow's `deploy` job fails on `main` (GitHub emails the owner), or `make deploy-app` prints `DEPLOY FAILED`.

**What it means.** The new API either didn't become healthy or couldn't reach the database within 120 s, or a step before it (pulling images, `migrate`) failed. The script then redeployed the previous SHA from `/opt/ghost-bus-la/app/api.tag`. Ingest is a separate Compose project and isn't affected.

**How to confirm.** Read the deploy output: the last `RESULT:` line says whether the rollback worked. On the VM (`sudo -i`):

```bash
cd /opt/ghost-bus-la/app
C="docker compose --project-name ghost-bus-la-app -f compose.app.yml --env-file .env"
$C ps
$C logs --tail 50 api caddy
cat api.tag   # the SHA now serving
```

Never `cat .env`: it holds the database passwords. The `migrate` step's output is only in the deploy output (one-off containers leave no logs).

**How to fix.** A migration error: fix the migration (expand-only) and deploy a new SHA. Missing passwords (`ParameterNotFound`): run `make init-secrets` from the laptop. `could not read /ghost-bus-la/mail/… from SSM (<code>)`: SSM couldn't be read, so run the deploy again; if it repeats, the code says why (the instance role's permissions, throttling, the network). A message about the email key or the From value instead means a stored value is malformed: fix it with `make init-mail FROM='Name <address>'`. No container and no `.env` was changed; the rollback is attempted, fails for the same reason and prints "rollback ALSO failed", which is expected here. API crash at start: read its log; the rollback keeps the old SHA serving meanwhile.

**Refreshing the data (M2, by hand).** For each new closed UTC day: `make compact DAY=…`, `make decode DAY=…`. Then `make dbt-sync START=2026-11-15 END=<last full service date>`, `GHOSTBUS_DBT_MEMORY=24GB make dbt` (16 GB was enough at 15 dates; 41 dates peaked at 15.3 GB), `make publish-vm`. If the publish refuses a table for moving more than 20% from the last publish, check that the change is explained (for example, `trip_outcome_recent` filling its 35-day window) before rerunning with `make publish-vm ARGS=--force`. Without the memory setting, the grain test on trip updates fails with DuckDB's "Out of Memory Error" once the window passes about two weeks (seen 2026-12-01 at 15 service dates); the models themselves build. Run long steps under `caffeinate -i` so the laptop doesn't sleep mid-transfer. A symptom of never having published: every data endpoint answers 503 "No published data yet" while `/healthz` is 200.

**Publishing data (M2).** `make publish-vm` needs `session-manager-plugin` and a deployed `compose.app.yml` that binds Postgres to `127.0.0.1:5432` on the VM (`make deploy-app` first).

**Deploys from GitHub (ADR-030).** The job's log shows the same output as the laptop. Four failures are specific to it:

- `Not authorized to perform sts:AssumeRoleWithWebIdentity`: the token's subject didn't match the role's trust policy. Nothing ran on the VM. The run must be on `main` in this repository; check the role with `terraform plan` (no drift expected) before changing anything. If the repository or account was renamed or transferred, the subject changed: compare `gh api repos/<owner>/<name>/actions/oidc/customization/sub --jq .sub_claim_prefix` with `github_sub_claim_prefix` in `infra/github_deploy.tf`. To see the subject AWS received, look up the `AssumeRoleWithWebIdentity` event in CloudTrail (us-west-2); it is the event's `userIdentity.userName`.
- `RESULT: another deploy is running (pid N)`: a deploy was already in progress on the VM (for example from the laptop). Wait for it, then re-run the job. The lock is `/run/ghost-bus-la-app-deploy.lock` and a reboot clears it. If no deploy is running and the message persists, a deploy was killed and its pid has been reused: on the VM, check `cat /run/ghost-bus-la-app-deploy.lock/pid` against `ps`, then `rm -rf` the lock.
- The job was skipped: the repository variable `GHOSTBUS_INSTANCE_ID` is unset. If instead the credentials step fails with a missing `role-to-assume`, the secret `AWS_DEPLOY_ROLE_ARN` is unset or mistyped.
- `Deploy` passed but `The public API answers` failed: the new build is running and wasn't rolled back, but `https://api.labusreliability.com/healthz` didn't answer from outside. Check DNS for `api.labusreliability.com` (it must be the Elastic IP) and `docker compose logs caddy` for certificate errors.

To redeploy by hand, `make deploy-app SHA=<sha>` still works, or run the workflow from the Actions tab on `main` (it rebuilds and redeploys that commit).

**How to verify.** `make deploy-app SHA=<sha>` prints `DEPLOY SUCCEEDED`, and `curl -s https://api.labusreliability.com/healthz` answers 200.

**Notes.**
- The first image of a new GHCR package is private; the deploy then fails with "not published (or not public)". The owner sets the package `ghost-bus-la-api` to public once (GitHub, Packages, package settings).
- `POSTGRES_PASSWORD` only applies when the `pgdata` volume is first created. To rotate the owner password: `ALTER ROLE ghostbus PASSWORD ...` in Postgres first, then update `/ghost-bus-la/db/owner-password` in SSM, then deploy. The api and pipeline passwords are reset from SSM on every deploy.
- Caddy registers with Let's Encrypt without a contact email (none is shared with outside services). The `cert_expiring` alert (infra spec section 9) covers expiry instead.

## vm-status-check

**Alerts:** `ghost-bus-la-system-status-check`, `ghost-bus-la-instance-status-check` (CloudWatch, emailed through the `ghost-bus-la-ops-alerts` SNS topic).

**What it means**

- *System check failed:* the AWS hardware or network under the VM has a problem. The alarm has already triggered **recover**, which moves the same instance (same ID, disk, and private IP) to healthy hardware. While it's down, nothing is archived.
- *Instance check failed:* the VM's own operating system isn't responding: out of memory, kernel panic, a full disk, or a broken network configuration. The alarm has already triggered a **reboot**.

**How to confirm**

```bash
aws ec2 describe-instance-status --instance-ids <instance_id> --include-all-instances \
  --query 'InstanceStatuses[0].{state:InstanceState.Name,system:SystemStatus.Status,instance:InstanceStatus.Status}'
```

Both `ok` means the automatic action worked. Check the ingest heartbeat too: the VM can be healthy while the container isn't.

**How to fix, if it doesn't recover on its own**

1. *Instance check still failing after the reboot:* read the console output for the cause:
   `aws ec2 get-console-output --instance-id <instance_id> --latest --output text | tail -50`.
   Out of memory or a full disk usually shows there. If SSM connects, check `df -h`, `free -m`, and `docker ps`.
2. *System check still failing:* stop and start the instance (not reboot). That always moves it to new hardware:
   `aws ec2 stop-instances --instance-ids <instance_id>`, wait for `stopped`, then `aws ec2 start-instances …`.
   The public IP changes on stop and start (no Elastic IP until M2), which doesn't matter while the VM only makes outbound connections.
3. If the VM is beyond repair, rebuild it from Terraform. Bronze is safe in S3; only unuploaded spool files are lost.

**How to verify the fix**

Both status checks are `ok`; both alarms return to `OK`, which sends an email; the ingest heartbeat resumes; and the fetch log shows the gap as `network_error` rows or missing attempts, which is correct and expected.

**Afterwards**

An outage longer than 5 minutes, or any lost data, gets an incident write-up in `docs/incidents/` (ADR-003).

## signin-email-not-sent

**Signal:** the API log line `sign-in email not sent, request <id>: email not sent: status <n>, <code>`, and riders seeing "The sign-in email could not be sent" (a 503 from `POST /v1/auth/magic-link`). There is no alert rule yet; until alert routing exists (M4) this is found in the log or reported by a rider. At error level the line means every rider's sign-in is failing: the quota is used up, or Resend rejects the key or the sender (401, 403).

**What it means, by code**

- `daily_quota_exceeded`, `monthly_quota_exceeded` (429): the Resend plan's quota is spent. On the free plan the daily quota resets at midnight UTC. Every sign-in fails until then, and alerts are lost (ADR-032). This is the signal to move to the paid plan.
- `rate_limit_exceeded` (429), a 5xx, or a class name such as `ConnectTimeout` with status 0: Resend or the network is having trouble. Riders can ask again; nothing needs fixing unless it lasts.
- `validation_error` (422): Resend refused the address or the sender. If it happens for every address, the `From` value (`GHOSTBUS_MAIL_FROM`) or the sender domain's DNS records are wrong. Any 403 is logged at error level and points at the key or the sender domain; Resend's dashboard says which.
- A status 0 with a class name such as `ReadTimeout`, or a 5xx: the outcome is unknown. Resend may have accepted the email before the answer was lost, and the link has been withdrawn, so a rider can occasionally receive a link that no longer works. They ask again.
- `missing_api_key`, `invalid_api_key`, `restricted_api_key` (401, 403): the key in SSM is wrong, revoked, or lacks sending access.
- `invalid_idempotent_request` (409): the same idempotency key was sent with a different body. A bug in the caller, never in a sign-in link (they carry no key).

**How to confirm**

```bash
cd /opt/ghost-bus-la/app && docker compose --project-name ghost-bus-la-app -f compose.app.yml --env-file .env logs --since 1h api | grep 'sign-in email not sent'
```

The line never holds the rider's address or the link. Resend's dashboard lists what it accepted and why it refused the rest.

**How to fix**

Quota: upgrade the plan (owner). Key or sender: run `make init-mail FROM='Name <address>'` (it replaces both parameters) or correct the DNS records, then redeploy the app so the container reads the new value. The unsent link was already withdrawn, so a failed send never counts against the rider's hourly limit.
