"""Tests for scripts/deploy_app.py and scripts/init_secrets.py (laptop side). SSM is replayed with
botocore's Stubber and GHCR with httpx.MockTransport: nothing reaches AWS or the network."""

import base64
import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import httpx
import pytest
from botocore.stub import ANY, Stubber
from deploy_app import API_REPO, SITE_DOMAIN, build_commands, deploy, resolve_instance_id
from init_mail import FROM_NAME, KEY_NAME, check, store
from init_mail import main as init_mail_main
from init_secrets import NAMES, PREFIX, ensure

SHA = "dd166b2524d2dde37e662e7e024a2bfe29f88474"
REPO = Path(__file__).resolve().parents[1]
CMD = "11111111-2222-3333-4444-555555555555"  # SSM validates the command ID's length


def ghcr(status: int) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            assert request.url.params["scope"] == f"repository:{API_REPO}:pull"
            return httpx.Response(200, json={"token": "anon"})
        assert request.url.path == f"/v2/{API_REPO}/manifests/{SHA}"
        return httpx.Response(status)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def ssm() -> Iterator[tuple[Any, Stubber]]:
    client = boto3.client(
        "ssm", region_name="us-west-2",
        aws_access_key_id="testing", aws_secret_access_key="testing",  # noqa: S106 - fake
    )  # fmt: skip
    with Stubber(client) as stub:
        yield client, stub


def test_commands_carry_the_files_and_no_secret() -> None:
    commands = build_commands(SHA, REPO)
    exported = commands[0]
    assert f"SHA={SHA}" in exported
    assert "API_DOMAIN=api.labusreliability.com" in exported
    compose_b64 = exported.split("COMPOSE_B64=")[1].split()[0]
    assert base64.b64decode(compose_b64) == (REPO / "deploy/compose.app.yml").read_bytes()
    # SSM keeps command history: no password, and the remote script reads them itself.
    assert "PASSWORD" not in " ".join(commands)
    remote = (REPO / "deploy/remote-deploy-app.sh").read_text()
    assert "aws ssm get-parameter" in remote
    assert "--with-decryption" in remote


def test_each_deploy_runs_from_its_own_script_file() -> None:
    """Bash reads a script as it runs. One shared path would let a second deploy rewrite the
    script under a first that is about to roll back; the lock is inside the script, too late."""
    commands = build_commands(SHA, REPO)
    assert "script=$(mktemp /tmp/ghost-bus-la-deploy-app.XXXXXX)" in commands
    assert not [c for c in commands if "> /tmp/" in c]  # nothing writes a fixed path
    assert commands[-1] == "exit $status"  # the deploy's own exit code reaches SSM


def test_a_missing_image_aborts_before_touching_the_vm(ssm: tuple[Any, Stubber]) -> None:
    client, _ = ssm  # no stubbed responses: any SSM call would fail the test
    with pytest.raises(RuntimeError, match="not published"):
        deploy(SHA, "i-0123", REPO, client, ghcr(404), poll_s=0)


@pytest.mark.parametrize("bad", ["main", SHA[:12], SHA.upper(), SHA + "\n"])
def test_only_a_full_lowercase_sha_is_accepted(bad: str, ssm: tuple[Any, Stubber]) -> None:
    client, _ = ssm
    with pytest.raises(ValueError, match="40-character"):
        deploy(bad, "i-0123", REPO, client, ghcr(200), poll_s=0)


def test_successful_deploy_returns_the_vm_output(ssm: tuple[Any, Stubber]) -> None:
    client, stub = ssm
    stub.add_response("send_command", {"Command": {"CommandId": CMD}}, {
        "InstanceIds": ["i-0123"], "DocumentName": "AWS-RunShellScript", "Comment": ANY,
        "Parameters": ANY,
    })  # fmt: skip
    stub.add_response("get_command_invocation", {
        "Status": "Success", "StandardOutputContent": "RESULT: deployed\n",
        "StandardErrorContent": "",
    }, {"CommandId": CMD, "InstanceId": "i-0123"})  # fmt: skip
    ok, output = deploy(SHA, "i-0123", REPO, client, ghcr(200), poll_s=0)
    assert ok
    assert "RESULT: deployed" in output


def test_ci_names_the_instance_in_the_environment_and_never_calls_terraform() -> None:
    def no_terraform() -> str:
        raise AssertionError("CI has no Terraform state; the environment must win")

    env = {"GHOSTBUS_INSTANCE_ID": "i-047b5f055d9425e38"}
    assert resolve_instance_id(env, no_terraform) == "i-047b5f055d9425e38"


def test_the_laptop_falls_back_to_terraform_output() -> None:
    assert resolve_instance_id({}, lambda: "i-0123456789abcdef0") == "i-0123456789abcdef0"
    # An unset repository variable reaches the job as an empty string, not a missing key.
    assert resolve_instance_id({"GHOSTBUS_INSTANCE_ID": ""}, lambda: "i-0abc1234") == "i-0abc1234"


@pytest.mark.parametrize("bad", ["i-047b; rm -rf /", "047b5f055d9425e38", "i-XYZ", "i-047b5f05\n"])
def test_a_malformed_instance_id_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="instance ID"):
        resolve_instance_id({"GHOSTBUS_INSTANCE_ID": bad}, lambda: "i-0123456789abcdef0")


def test_init_secrets_creates_only_missing_parameters(ssm: tuple[Any, Stubber]) -> None:
    client, stub = ssm
    for name in NAMES:
        params = {"Name": PREFIX + name, "Value": ANY, "Type": "SecureString",
                  "Overwrite": False, "Description": ANY}  # fmt: skip
        if name == "owner-password":
            stub.add_client_error("put_parameter", "ParameterAlreadyExists", expected_params=params)
        else:
            stub.add_response("put_parameter", {"Version": 1}, params)
    assert ensure(client) == [PREFIX + "api-password", PREFIX + "pipeline-password"]


def test_the_api_accepts_the_site_on_both_of_its_hosts_and_nothing_else() -> None:
    """A browser's Origin is the host the rider is on. The site answers on the apex and on www,
    so the deployed allowlist must hold exactly those two (API spec 5.3)."""
    compose = (REPO / "deploy/compose.app.yml").read_text()
    line = next(x for x in compose.splitlines() if "GHOSTBUS_ALLOWED_ORIGINS:" in x)
    origins = line.split(":", 1)[1].strip().replace("${SITE_DOMAIN}", SITE_DOMAIN)
    assert origins.split(",") == [
        "https://labusreliability.com",
        "https://www.labusreliability.com",
    ]


def test_caddy_bounds_request_bodies_and_trusts_no_forwarded_headers() -> None:
    """Two things the API relies on Caddy for. A body limit, because the API reads a whole
    body into memory before checking anything. And no `trusted_proxies` directive: without
    one Caddy replaces a client's X-Forwarded-For with the address it saw, which is what the
    per-address sign-in limit counts (checked against Caddy 2.10.2 on 2026-12-03, ADR-009)."""
    directives = [
        line.strip()
        for line in (REPO / "deploy/Caddyfile").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "max_size 64KB" in directives
    assert not any(d.startswith("trusted_proxies") for d in directives)


def test_the_api_gets_its_mail_settings_with_empty_defaults() -> None:
    # Empty means "no mailer": the API starts and answers 503 for a link request (ADR-018).
    compose = (REPO / "deploy/compose.app.yml").read_text()
    assert "GHOSTBUS_RESEND_API_KEY: ${RESEND_API_KEY:-}" in compose
    assert "GHOSTBUS_MAIL_FROM: ${MAIL_FROM:-}" in compose
    # Never the development mailer in production.
    assert "GHOSTBUS_MAIL_DIR" not in compose


SENDER = "LA Bus Reliability <signin@mail.example.test>"


def test_init_mail_stores_the_key_encrypted_and_the_sender_plain(ssm: tuple[Any, Stubber]) -> None:
    client, stub = ssm
    stub.add_response(
        "put_parameter", {"Version": 1},
        {"Name": FROM_NAME, "Value": SENDER, "Type": "String", "Overwrite": True,
         "Description": ANY},
    )  # fmt: skip
    stub.add_response(
        "put_parameter", {"Version": 1},
        {"Name": KEY_NAME, "Value": "re_abc-123", "Type": "SecureString", "Overwrite": True,
         "Description": ANY},
    )  # fmt: skip
    assert store(client, "re_abc-123", SENDER) == [FROM_NAME, KEY_NAME]
    stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    ("key", "sender"),
    [
        ("", SENDER),
        ("re_abc def", SENDER),
        ("re_abc\n", SENDER),
        ("re_abc", ""),
        ("re_abc", "no address here"),
        ("re_abc", "Evil' X=1 <a@example.test>"),
        ("re_abc", "Two\nLines <a@example.test>"),
        ("re_abc", "Unclosed <a@example.test"),
        ("re_abc", "a@example.test\\"),
        ("re_abc", "Name a@example.test"),  # a name needs angle brackets
        ("re_abc", "   "),
    ],
)
def test_init_mail_refuses_a_bad_key_or_sender_before_calling_ssm(
    key: str, sender: str, ssm: tuple[Any, Stubber]
) -> None:
    client, _ = ssm  # no responses queued: any call to SSM would fail the test
    with pytest.raises(ValueError, match=r"key|FROM"):
        store(client, key, sender)


def test_init_mail_accepts_a_bare_address() -> None:
    check("re_abc", "signin@mail.example.test")


def test_init_mail_main_prints_names_only_and_never_the_key(
    ssm: tuple[Any, Stubber], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client, stub = ssm
    stub.add_response("put_parameter", {"Version": 1})
    stub.add_response("put_parameter", {"Version": 1})
    monkeypatch.setattr("getpass.getpass", lambda _prompt: " re_typed-key\n")

    assert init_mail_main(SENDER, client) == 0

    printed = capsys.readouterr().out
    assert printed.strip() == f"stored: {FROM_NAME}, {KEY_NAME}"
    assert "re_typed" not in printed


def test_init_mail_main_refuses_a_bad_sender_before_asking_for_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never(_prompt: str) -> str:
        raise AssertionError("asked for the key")

    monkeypatch.setattr("getpass.getpass", never)
    assert init_mail_main("no address here") == 2
    assert init_mail_main("") == 2
    assert "usage" in capsys.readouterr().out


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker CLI (CI has it)")
@pytest.mark.parametrize(
    "sender",
    ["LA Bus Reliability <signin@mail.example.test>", 'a $HOME #b "c" <a@example.test>', ""],
)
def test_compose_reads_the_quoted_sender_literally(tmp_path: Path, sender: str) -> None:
    # The same two lines remote-deploy-app.sh writes. `config` only parses: no daemon, no network.
    probe = subprocess.run(
        ["docker", "compose", "version"], capture_output=True, check=False  # noqa: S607
    )  # fmt: skip
    if probe.returncode != 0:
        pytest.skip("docker is installed without the compose plugin")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "API_TAG=" + "a" * 40 + "\nAPI_DOMAIN=api.example.test\nSITE_DOMAIN=example.test\n"
        "CADDYFILE_SHA=abc\nPOSTGRES_PASSWORD=p\nAPI_DB_PASSWORD=p\nPIPELINE_DB_PASSWORD=p\n"
        f"RESEND_API_KEY=re_abc-123\nMAIL_FROM='{sender}'\n"
    )
    result = subprocess.run(  # noqa: S603 - fixed arguments
        ["docker", "compose", "-f", str(REPO / "deploy/compose.app.yml"),  # noqa: S607
         "--env-file", str(env_file), "config", "--format", "json"],
        capture_output=True, text=True, check=False,
        # HOME stays: docker finds its compose plugin there. A variable in the environment
        # would outrank the env file, so the two under test are removed.
        env={k: v for k, v in os.environ.items() if k not in ("MAIL_FROM", "RESEND_API_KEY")},
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    environment = json.loads(result.stdout)["services"]["api"]["environment"]
    # `config` prints a literal dollar sign as `$$` so its output can be fed back in; a single
    # `$HOME` here would mean the value had been interpolated.
    assert environment["GHOSTBUS_MAIL_FROM"].replace("$$", "$") == sender
    assert os.environ.get("HOME", "/no-home") not in environment["GHOSTBUS_MAIL_FROM"]
    assert environment["GHOSTBUS_RESEND_API_KEY"] == "re_abc-123"
