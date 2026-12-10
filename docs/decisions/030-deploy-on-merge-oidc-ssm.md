# ADR-030: A merge to main deploys the app through GitHub OIDC and SSM Run Command

- **Status:** Accepted (2026-12-10: both applies made with the owner's approval; merges deployed `ef09628` and `6453028` with the corrected subject, runs 48491193085 and 48493413487; drill 4 confirmed the rollback)
- **Date:** 2026-11-30
- **Supersedes:** nothing. Fills in infra spec section 6 ("GitHub Actions assumes the deploy role through OIDC"), which named the mechanism without its trust rule, its permissions, or what happens when two deploys overlap.
- **Evidence:**
  - `make deploy-app` (PR #58) already deploys over SSM Run Command with a health gate and a rollback that runs on the VM; `tests/test_remote_deploy_app.py` runs the real script against fake `docker` and `aws`.
  - The account had no OIDC provider on 2026-11-30 (`iam:ListOpenIDConnectProviders` returned none).
  - `terraform plan` on 2026-11-30: 5 to add (provider, role, inline policy, and two resources that make that policy the role's only one), 0 to change, 0 to destroy.
  - Branch protection on `main` on 2026-11-30: pull requests with the `python`, `infra` and `security` checks required; `enforce_admins` is off, so the owner can bypass it.
  - The repository is public, so its Actions logs are public.
  - First run after the apply (2026-12-10, run 48458288233): AWS refused the token. CloudTrail recorded the subject GitHub sent, `repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main`, and GitHub's API reports the same prefix with `use_immutable_subject: true` (`gh api repos/DenisYumaev/ghost-bus-la/actions/oidc/customization/sub`). In this format the numeric owner and repository IDs follow each name; GitHub's REST documentation describes it as "a stable, repository-ID-based `sub` claim instead of the name-based format" (docs.github.com/en/rest/actions/oidc). Nothing was deployed. The trust policy below was changed to that subject before this ADR was accepted; `terraform plan` for that change on 2026-12-10: 0 to add, 1 to change (the role's trust policy), 0 to destroy.

## Context

M2's acceptance says "a merge to `main` deploys with a health check and automatic rollback". The health check and rollback exist; the deploy is still typed on the laptop. For GitHub to start it, a GitHub job needs some AWS permission, and hard rule 9 forbids IAM users and access keys.

Two terms. **OIDC** (OpenID Connect) here means: GitHub signs a short-lived token for each job saying which repository and branch the job runs for; AWS checks the signature and the claims, and hands back credentials that expire within the hour. **SSM Run Command** is the AWS service that runs a shell script on an instance through the agent already installed there; the VM has no SSH and no inbound port for it.

## Decision

1. **Identity:** one IAM OIDC provider for `token.actions.githubusercontent.com` (audience `sts.amazonaws.com`) and one role, `ghost-bus-la-github-deploy`. Its trust policy is a single statement with `StringEquals` on the token's subject, `repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main` (GitHub's immutable format: `owner@owner-id/name@repository-id`), and on the audience. No wildcard.
2. **Permissions:** `ssm:SendCommand` on the one instance and the `AWS-RunShellScript` document, and `ssm:GetCommandInvocation`. Nothing else: no S3, no Parameter Store, no EC2, no IAM. Terraform owns the role's policy lists exclusively (`aws_iam_role_policies_exclusive`, `aws_iam_role_policy_attachments_exclusive`), so a policy added by hand appears in the next plan as a removal.
3. **Trigger:** a `deploy` job in the `api image` workflow, after `build`, on `main` only. It runs the same `scripts/deploy_app.py <sha>` as the laptop, with the instance ID from a repository variable and the role ARN from a repository secret (the ARN contains the account ID, which the repo doesn't publish). Changes to the files a deploy sends (`deploy/compose.app.yml`, `deploy/Caddyfile`, `deploy/remote-deploy-app.sh`, the deploy scripts) now also trigger the workflow, so every deployable change has an image tagged with its own SHA.
4. **One deploy at a time, a running one never cancelled:** the job has its own concurrency group with `cancel-in-progress: false`, the workflow no longer cancels runs on `main`, and the VM-side script takes a lock: an atomic `mkdir` on `/run` (tmpfs, so a reboot clears it), taken over if its process is gone. Each deploy also runs from its own `mktemp` copy of the script.
7. **No `pull_request_target` workflow, and no other job with `id-token: write`.** A `pull_request_target` job handles a fork's pull request but carries the base branch's subject, which is the one the role trusts. A test scans every workflow file for both.
5. **Ingest is not deployed on merge.** It keeps `make deploy-ingest` from the laptop.
6. **No GitHub environment on the job.** A job that names an environment gets the subject `repo:…:environment:<name>` instead of the branch, and the branch restriction would then live in GitHub's settings page rather than in the trust policy, where a test can't see it.

## Why

**OIDC, because the alternative is a stored key.** A long-lived access key in GitHub secrets works until it leaks, and then it works for whoever has it until someone notices. With OIDC there's nothing stored: the credentials are minted per job and die in under an hour. Hard rule 9 already forbids keys; this is the mechanism that makes the rule livable.

**The trust policy is the real boundary, so it's an exact match.** `StringEquals` on `…:ref:refs/heads/main` means a pull request (subject `…:pull_request`), a fork, a tag, another branch or another repository is refused by AWS, whatever the workflow file says. A workflow's `if:` can be edited in a pull request; the trust policy can't be changed without a Terraform apply. The Terraform test asserts the condition is exactly this map, so a later `StringLike` or `*` fails CI.

**`AWS-RunShellScript` means this role is root on the VM, and I chose that knowingly.** Whoever can assume the role can run any script on the instance, and from there use the instance's own role: write to `bronze/` (never delete; the bucket policy denies that to everyone), rewrite `derived/`, read the database passwords. The IAM policy looks narrow; its reach is the VM's reach. I accept it because the set of people who can assume the role (those who can put a commit on `main`) can already ship an image that the VM pulls and runs. Today that set is the owner alone, who is an admin and can bypass branch protection anyway (`enforce_admins` is off), and who is already root on the VM through SSM. The role adds no new party. What it adds is a new path, the workflow itself, which is why every action in it is pinned to a commit SHA and the job requests only `id-token: write` and `contents: read`.

**Ingest stays manual because of hard rule 3.** An ingest deploy restarts the archive (the stop alone can take up to 90 s; runbook, `ingest-deploy-failed`). That should happen when a person decides the image change is worth it, never as a side effect of a merge.

**Not cancelling is a correctness rule here.** Cancelling a GitHub run stops the job that polls SSM; the script on the VM keeps going. A second deploy would then start `compose up` against a stack the first is still changing, and a rollback in one could land on the other's half-written `.env`. So GitHub runs one deploy and holds at most one waiting (a newer merge replaces an older one still waiting, whose SHA then has no image; the newest always deploys), and the VM refuses a second one outright, which also covers the laptop, which doesn't pass through GitHub's queue. `mkdir` is used for the lock because it's atomic and exists everywhere the script's test runs (`flock` isn't on macOS). The lock is on `/run` because a lock on the persistent disk would survive a reboot, and the pid in it would then usually belong to some unrelated process, blocking every deploy until someone removed it by hand. The lock can't protect the script file itself (it's taken inside the script), and bash reads a script as it runs, so each deploy writes its own temporary copy instead of one shared path.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Access key for a deploy user in GitHub secrets | Hard rule 9. A leaked key is valid until rotated |
| A custom SSM document that takes only a SHA and runs a fixed script | Narrows the role from "any script" to "deploy some commit". But the script, compose file and Caddyfile change with the code, so the document would have to fetch them from the repository at that SHA and verify it's on `main`: more moving parts on the VM, and the same people (those who can merge) still control what runs. Worth it once a second person can merge; see "Would change if" |
| The VM polls for new images and deploys itself (no inbound permission at all) | No role to steal, but the deploy's result is invisible to the merge: no failed check, no email, and a rollback nobody saw. Also a new always-on service to operate |
| A GitHub environment with required reviewers | A manual gate on every deploy defeats deploy-on-merge for a solo owner, and moves the branch rule out of the tested trust policy (decision 6) |
| `workflow_run` in a separate deploy workflow | Runs with the default branch's workflow file, which is fine, but splits one pipeline over two files and loses `needs: build`, the plain statement that the image exists first |
| Self-hosted runner on the VM | Runs untrusted workflow code next to the archive; public repositories and self-hosted runners don't mix |

## Consequences

- A merge that touches the API, its dependencies or the deploy files builds, publishes and deploys with no one at the laptop. A failed deploy fails the workflow run (GitHub emails the owner), and by then the VM has rolled back.
- A merge that touches none of those paths (docs, dbt, web) doesn't deploy. Web deploys through Vercel on its own.
- **The deploy output is public.** The VM's output, including the last 30 API log lines on a failure, is printed in a public Actions log. The remote script never prints a secret (tested), and the API's logging rules (infra spec section 7: no emails, no tokens) now protect a public surface, not only a private one. M3 adds sessions and email addresses to the API; its log tests must keep this true.
- The role is a new way to be root on the VM. It appears in CloudTrail as `AssumeRoleWithWebIdentity`, with the run ID in the session name (`deploy-app-<run id>`), so every deploy maps to one workflow run.
- `make deploy-app` still works and is the fallback when GitHub is down. The VM lock makes the two safe together.
- The job ends with a request to the public `/healthz`. The VM-side gate deliberately doesn't check the public URL, so a DNS or certificate problem turns the run red after a deploy that succeeded and wasn't rolled back. That's intended: it's the only check that sees what a rider's browser sees.
- The job installs the whole locked workspace (`uv sync --all-packages --locked`) to run a script that needs two libraries. Those packages are the same hashes CI already runs on every pull request, but they do run in a job that can mint the token. Accepted for now; a deploy-only dependency group is the fix if the workspace grows riskier.
- The role trusts the repository by name and by ID. GitHub documents the ID-based subject as stable, so if the account were renamed and someone else claimed the old name, their token would carry other IDs and be refused. The cost is the other direction: renaming or transferring the repository changes the subject, and deploys are refused until `github_sub_claim_prefix` is updated and applied (runbook, `deploy-failed`).
- The spec's remaining CD steps aren't in this change: the smoke test with a fresh `data_as_of` (needs the pipeline on the VM), the canary alert (M3), and the `ops.deploy` row.
- **`VERIFY` (answered 2026-12-10: no):** that GitHub's token for this repository carries exactly the subject `repo:DenisYumaev/ghost-bus-la:ref:refs/heads/main` (owner case included). The first real run was refused, as this item said it would be if the subject differed, and nothing was deployed. The subject is `repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main` (Evidence). A Terraform test now requires the ID-bearing form.

## Would change if

- A second person can merge to `main`, or the workflow grows third-party steps: move to the custom SSM document, so a compromised step can deploy a commit but can't run a script of its choosing.
- GitHub's hosted runners or OIDC are unavailable often enough to block fixes: the laptop path is already there; make it the documented primary.
- Ingest's restart gap drops below one snapshot interval reliably: reconsider deploying it on merge.
