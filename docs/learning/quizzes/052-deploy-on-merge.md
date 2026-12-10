# Quiz 052 · Deploy on merge

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```hcl
StringEquals = {
  "token.actions.githubusercontent.com:sub" = "repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main"
  "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
}
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It's the condition in the deploy role's trust policy. AWS hands out the role's credentials only to a GitHub token whose subject is exactly this repository's `main` branch and whose audience is AWS STS. A pull request, a fork, a tag, another branch or another repository has a different subject and is refused. The numbers after each `@` are GitHub's numeric IDs for the account and the repository, which GitHub documents as stable, so a different account that took over the name later would also be refused. `StringEquals` rather than `StringLike` means no wildcard can widen it.

</details>

## 2. What does this do?

The workflow has `cancel-in-progress: ${{ github.event_name == 'pull_request' }}` and the deploy job has its own group with `cancel-in-progress: false`. Why not simply `true`, as before?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Cancelling a run only stops the GitHub job that's polling SSM. The script on the VM keeps running. With `true`, a second merge would cancel the first run and start a second deploy while the first is still changing the stack. Pull-request builds don't deploy, so cancelling those is safe and saves minutes; runs on `main` are queued.

</details>

## 3. What breaks if…

…the trust policy matched `repo:DenisYumaev@153458646/ghost-bus-la@1454848228:*`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Any workflow run in the repository could assume the role, including one on a branch whose workflow file was edited to do anything. Whoever can push a branch (or get a workflow to run for one) would be root on the VM. The exact `main` match means the code that assumes the role has passed a pull request and the required checks. The Terraform test `only_this_repositorys_main_branch_may_assume_the_role` fails on the wildcard.

</details>

## 4. What breaks if…

…the VM-side script had no lock, only GitHub's concurrency group?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`make deploy-app` from the laptop doesn't pass through GitHub's queue. A laptop deploy during a CI deploy would interleave `compose up` calls, and one deploy's rollback could read the other's half-written `.env` or `api.tag`. The `mkdir` lock makes the second deploy exit with "another deploy is running" before it writes any file.

</details>

## 5. How would you change it to…

…let a second engineer merge, without making them root on the VM through the workflow?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Replace `AWS-RunShellScript` with a custom SSM document whose only parameter is a 40-character SHA (validated by `allowedPattern`), and allow the role `ssm:SendCommand` on that document only. The document's fixed script checks the SHA is on `main`, fetches the deploy files at that SHA, and runs them. A compromised workflow step could then deploy a commit from `main` but couldn't run a script of its choosing. ADR-030 lists this under "Would change if".

</details>
