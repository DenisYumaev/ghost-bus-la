"""The deploy-on-merge job in .github/workflows/api-image.yml (infra spec section 6, ADR-030).
A workflow can't run offline, so these tests pin the properties the design depends on: who may
deploy, what the job may do, and that a deploy is never cancelled halfway."""

import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]  # dbt and pre-commit ship PyYAML; no stubs installed

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github/workflows/api-image.yml"
DEPLOY_INPUTS = [
    "deploy/compose.app.yml",
    "deploy/Caddyfile",
    "deploy/remote-deploy-app.sh",
    "scripts/deploy_app.py",
    "scripts/deploy_ingest.py",
]


def workflow() -> dict[str, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text())
    # YAML 1.1 reads the bare key `on` as the boolean True.
    return {("on" if key is True else str(key)): value for key, value in loaded.items()}


def test_deploy_runs_only_after_the_image_is_published_from_main() -> None:
    deploy = workflow()["jobs"]["deploy"]
    assert deploy["needs"] == "build"  # the smoke-tested image for this SHA exists first
    condition = deploy["if"]
    assert "github.ref == 'refs/heads/main'" in condition
    assert "github.event_name != 'pull_request'" in condition
    # Until the owner has applied the role and set the variable, the job skips: main stays green.
    assert "vars.GHOSTBUS_INSTANCE_ID != ''" in condition


def test_deploy_has_only_the_token_permissions_it_needs() -> None:
    wf = workflow()
    assert wf["permissions"] == {"contents": "read"}
    assert wf["jobs"]["deploy"]["permissions"] == {"id-token": "write", "contents": "read"}
    # A GitHub environment would change the OIDC subject away from the branch the role trusts.
    assert "environment" not in wf["jobs"]["deploy"]


def test_a_deploy_is_queued_never_cancelled() -> None:
    wf = workflow()
    assert wf["jobs"]["deploy"]["concurrency"] == {
        "group": "deploy-app",
        "cancel-in-progress": False,
    }
    # The workflow-level group may cancel superseded pull-request builds, but never a run on
    # main: cancelling it would stop watching a deploy that keeps running on the VM.
    assert wf["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_deploy_names_the_exact_commit_and_keeps_the_account_out_of_the_file() -> None:
    deploy = workflow()["jobs"]["deploy"]
    text = yaml.safe_dump(deploy)
    assert "scripts/deploy_app.py" in text
    assert "${{ github.sha }}" in text
    assert "${{ secrets.AWS_DEPLOY_ROLE_ARN }}" in text
    assert "${{ vars.GHOSTBUS_INSTANCE_ID }}" in text
    assert not re.search(r"\b\d{12}\b", WORKFLOW.read_text())  # no AWS account ID
    assert "aws-access-key-id" not in WORKFLOW.read_text()  # OIDC only (hard rule 9)


def test_every_action_is_pinned_to_a_commit() -> None:
    for job in workflow()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_a_change_to_any_deploy_input_builds_and_so_deploys() -> None:
    """The VM pulls the image by the merge commit's SHA, so every change that should deploy
    must also build an image for that SHA."""
    on = workflow()["on"]
    for path in DEPLOY_INPUTS:
        assert path in on["push"]["paths"], path
        assert path in on["pull_request"]["paths"], path
        assert (REPO / path).is_file(), path
