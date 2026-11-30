"""Deploy the API stack (Postgres, API, Caddy) to the VM over SSM. The VM side is
deploy/remote-deploy-app.sh.

    uv run python scripts/deploy_app.py <full git sha>      (or: make deploy-app SHA=...)

Same shape as the ingest deploy: refuse anything but a full SHA, check the API image is
published and pullable anonymously, send the compose file, Caddyfile and remote script through
SSM Run Command, and print the VM's output. The remote script reads the database passwords
from SSM itself, so no secret is in the command (SSM keeps command history). Run
scripts/init_secrets.py once before the first deploy.

Credentials: the configured AWS profile on the laptop; in GitHub Actions, the short-lived
credentials of the OIDC deploy role (ADR-030). Either way no access key exists (hard rule 9).
The instance ID comes from `terraform output` on the laptop and from GHOSTBUS_INSTANCE_ID in
CI, which has no Terraform state; the domains are public names.
"""

import base64
import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import boto3
import httpx
from deploy_ingest import _SHA, image_exists, run_on_vm, terraform_output

API_REPO = "denisyumaev/ghost-bus-la-api"
API_DOMAIN = "api.labusreliability.com"
SITE_DOMAIN = "labusreliability.com"
_INSTANCE_ID = re.compile(r"i-[0-9a-f]{8,17}")


def resolve_instance_id(env: Mapping[str, str], from_terraform: Callable[[], str]) -> str:
    """GHOSTBUS_INSTANCE_ID if set (CI), else Terraform's output (the laptop)."""
    instance_id = env.get("GHOSTBUS_INSTANCE_ID") or from_terraform()
    if not _INSTANCE_ID.fullmatch(instance_id):
        raise ValueError(f"not an EC2 instance ID: {instance_id!r}")
    return instance_id


def _b64(repo_root: Path, path: str) -> str:
    return base64.b64encode((repo_root / path).read_bytes()).decode()


def build_commands(sha: str, repo_root: Path) -> list[str]:
    """The SSM RunShellScript lines. They run as one script, so the export carries through."""
    compose = _b64(repo_root, "deploy/compose.app.yml")
    caddy = _b64(repo_root, "deploy/Caddyfile")
    remote = _b64(repo_root, "deploy/remote-deploy-app.sh")
    return [
        f"export SHA={sha} API_DOMAIN={API_DOMAIN} SITE_DOMAIN={SITE_DOMAIN}"
        f" COMPOSE_B64={compose} CADDY_B64={caddy}",
        # A fresh file per deploy. Bash reads a script as it runs, so rewriting one shared path
        # would change the script under a deploy that is still running (and about to roll back).
        "script=$(mktemp /tmp/ghost-bus-la-deploy-app.XXXXXX)",
        f'echo {remote} | base64 -d > "$script"',
        'status=0; bash "$script" || status=$?',
        'rm -f "$script"',
        "exit $status",
    ]


def deploy(
    sha: str, instance_id: str, repo_root: Path, ssm: Any, http: httpx.Client, poll_s: float = 5.0
) -> tuple[bool, str]:
    if not _SHA.fullmatch(sha):
        raise ValueError(f"deploy needs a full 40-character lowercase git SHA, got {sha!r}")
    if not image_exists(sha, http, API_REPO):
        raise RuntimeError(f"image ghcr.io/{API_REPO}:{sha} is not published (or not public)")
    return run_on_vm(
        ssm, instance_id, build_commands(sha, repo_root), f"ghost-bus-la app deploy {sha[:12]}",
        poll_s,
    )  # fmt: skip


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    repo_root = Path(__file__).resolve().parents[1]
    instance_id = resolve_instance_id(
        os.environ, lambda: terraform_output(repo_root, "instance_id")
    )
    ssm = boto3.client("ssm", region_name="us-west-2")
    with httpx.Client(timeout=30) as http:
        ok, output = deploy(argv[0], instance_id, repo_root, ssm, http)
    print(output)
    print("DEPLOY SUCCEEDED" if ok else "DEPLOY FAILED (see output above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
