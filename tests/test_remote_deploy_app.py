"""Runs deploy/remote-deploy-app.sh under bash with fake docker, aws, snap and curl on PATH, so
the VM-side failure handling is tested offline: a failed step fails the deploy, and a rollback
never re-runs migrations (the old image wouldn't know the new revision)."""

import base64
import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "deploy/remote-deploy-app.sh"
NEW = "a" * 40
OLD = "b" * 40

# Behavior comes from the environment: FAIL_ON=<compose subcommand> fails that call; READYZ is
# what the API's readiness check prints; every call is appended to $CALLS.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$CALLS"
[ -d "$DEPLOY_LOCK" ] || echo "UNLOCKED $*" >> "$CALLS"
sub=""
for a in "$@"; do case "$a" in pull|up|run|exec|ps|logs|inspect) sub=$a; break ;; esac; done
[ -n "${FAIL_ON:-}" ] && [ "$sub" = "$FAIL_ON" ] && exit 1
case "$sub" in
  inspect) echo healthy ;;
  ps) echo container-id ;;
  exec) echo "${READYZ:-Serving data is stale}" ;;
esac
exit 0
"""
# The database passwords always exist. The two mail parameters follow MAIL: unset means SSM
# has neither (ParameterNotFound, as the real CLI reports it), "both" or "key-only" set them,
# "denied" is any other failure. MAIL_FROM overrides the From value.
# Like the snap build of the AWS CLI on the VM (2.35.21, checked 2026-12-10), it prints its error
# only when stderr is a pipe or inherited: redirected to a regular file, the message is lost.
# The first deploy with mail settings failed on exactly that.
FAKE_AWS = r"""#!/usr/bin/env bash
[ -f /dev/fd/2 ] && exec 2>/dev/null
name=""
while [ $# -gt 0 ]; do [ "$1" = --name ] && name=$2; shift; done
not_found() {
  echo "An error occurred (ParameterNotFound) when calling the GetParameter operation: " >&2
  exit 254
}
case "$name" in
  /ghost-bus-la/mail/resend-api-key)
    if [ "${MAIL:-}" = flaky ]; then
      # Fails once with no error text, then answers: a transient failure on the first read.
      [ -e "$CALLS.flaky" ] && { echo "re_M41lK3y_value"; exit 0; }
      : > "$CALLS.flaky"; exit 254
    fi
    case "${MAIL:-}" in
      both|key-only|from-denied) echo "${FAKE_MAIL_KEY:-re_M41lK3y_value}" ;;
      denied) echo "An error occurred (AccessDeniedException)" >&2; exit 254 ;;
      *) not_found ;;
    esac ;;
  /ghost-bus-la/mail/from)
    case "${MAIL:-}" in
      both|from-only) echo "${FAKE_MAIL_FROM:-LA Bus Reliability <signin@mail.example.test>}" ;;
      from-denied) echo "An error occurred (ThrottlingException)" >&2; exit 254 ;;
      *) not_found ;;
    esac ;;
  *)
    [ -n "${EMPTY_SECRET:-}" ] && exit 0
    echo "s3cr3t-$RANDOM-value" ;;
esac
"""
FAKE_OK = "#!/usr/bin/env bash\necho 200\n"


def run(
    tmp_path: Path, previous: str | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in {
        "docker": FAKE_DOCKER,
        "aws": FAKE_AWS,
        "snap": FAKE_OK,
        "curl": FAKE_OK,
    }.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    app = tmp_path / "app"
    app.mkdir(exist_ok=True)
    if previous:
        (app / "api.tag").write_text(previous + "\n")
    full_env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(tmp_path / "calls"),
        "APP_DIR": str(app), "DEPLOY_LOCK": str(tmp_path / "deploy.lock"),
        "HEALTH_WAIT_S": "2", "POLL_S": "1", "SHA": NEW,
        "API_DOMAIN": "api.example.test", "SITE_DOMAIN": "example.test",
        "COMPOSE_B64": base64.b64encode(b"services: {}\n").decode(),
        "CADDY_B64": base64.b64encode(b"example.test {}\n").decode(), **env,
    }  # fmt: skip
    return subprocess.run(  # noqa: S603 - fixed script path
        ["bash", str(SCRIPT)],  # noqa: S607 - bash from PATH, like the VM's SSM runner
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )


def calls(tmp_path: Path, sub: str) -> list[str]:
    return [c for c in (tmp_path / "calls").read_text().splitlines() if f" {sub} " in f" {c} "]


def test_a_good_deploy_records_the_sha_and_keeps_secrets_out_of_the_output(tmp_path: Path) -> None:
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "app/api.tag").read_text().strip() == NEW
    env_file = tmp_path / "app/.env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert "s3cr3t" in env_file.read_text()
    assert "s3cr3t" not in result.stdout + result.stderr
    assert "TLS check https://api.example.test/healthz: 200" in result.stdout


def test_a_failed_migration_fails_the_deploy_before_the_api_starts(tmp_path: Path) -> None:
    result = run(tmp_path, FAIL_ON="run")
    assert result.returncode == 1
    assert "migrate failed" in result.stdout
    assert not (tmp_path / "app/api.tag").exists()
    assert not [c for c in calls(tmp_path, "up") if " api " in f" {c} "]


@pytest.mark.parametrize("fail_on", ["pull", "up"])
def test_any_failed_step_fails_the_deploy(tmp_path: Path, fail_on: str) -> None:
    result = run(tmp_path, previous=OLD, FAIL_ON=fail_on)
    assert result.returncode == 1
    assert (tmp_path / "app/api.tag").read_text().strip() == OLD


def test_an_unready_api_rolls_back_without_migrating(tmp_path: Path) -> None:
    result = run(tmp_path, previous=OLD, READYZ="Database unavailable")
    assert result.returncode == 1
    assert f"rolling back to {OLD} (no migration)" in result.stdout
    # One migrate, for the new SHA only.
    assert len(calls(tmp_path, "run")) == 1
    assert (tmp_path / "app/api.tag").read_text().strip() == OLD


def test_an_empty_secret_stops_the_deploy(tmp_path: Path) -> None:
    result = run(tmp_path, EMPTY_SECRET="1")  # noqa: S106 - a flag, not a secret
    assert result.returncode == 1
    assert "make init-secrets" in result.stdout
    assert not calls(tmp_path, "pull")


def test_a_second_deploy_refuses_to_start_while_one_is_running(tmp_path: Path) -> None:
    """Two merges in a row, or a laptop deploy during a CI deploy, must not interleave
    `compose up` calls. The lock names a live process (this test's own)."""
    lock = tmp_path / "deploy.lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{os.getpid()}\n")
    result = run(tmp_path, previous=OLD)
    assert result.returncode == 1
    assert "another deploy is running" in result.stdout
    assert not (tmp_path / "calls").exists()  # docker was never called
    # Nothing of the running deploy's was overwritten.
    assert sorted(f.name for f in (tmp_path / "app").iterdir()) == ["api.tag"]
    assert (tmp_path / "app/api.tag").read_text().strip() == OLD
    assert (lock / "pid").read_text().strip() == str(os.getpid())  # its lock is left alone


def test_a_lock_left_by_a_dead_deploy_is_taken_over_and_released(tmp_path: Path) -> None:
    """A deploy killed without a reboot leaves the lock behind; it must not block the next."""
    dead = subprocess.Popen(["true"])  # noqa: S607 - a pid that has exited
    dead.wait()
    lock = tmp_path / "deploy.lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{dead.pid}\n")
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stale deploy lock" in result.stdout
    assert not lock.exists()


@pytest.mark.parametrize(
    ("env", "code"), [({}, 0), ({"FAIL_ON": "up"}, 1), ({"READYZ": "Database unavailable"}, 1)]
)
def test_the_lock_is_held_for_every_docker_call_and_released_at_the_end(
    tmp_path: Path, env: dict[str, str], code: int
) -> None:
    result = run(tmp_path, previous=OLD, **env)
    assert result.returncode == code, result.stdout + result.stderr
    recorded = (tmp_path / "calls").read_text().splitlines()
    assert recorded  # docker ran
    assert not [c for c in recorded if c.startswith("UNLOCKED")]  # rollback included
    assert not (tmp_path / "deploy.lock").exists()


def test_the_lock_lives_on_tmpfs_so_a_reboot_clears_it() -> None:
    """A lock on the persistent disk would outlive a reboot, and its pid would then usually
    belong to an unrelated process, blocking every deploy. /run is cleared at boot."""
    assert "LOCK=${DEPLOY_LOCK:-/run/ghost-bus-la-app-deploy.lock}" in SCRIPT.read_text()


# Mail settings (ADR-032 decision 7): optional, read from SSM like the passwords.


def env_values(tmp_path: Path) -> dict[str, str]:
    lines = (tmp_path / "app/.env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def test_without_mail_parameters_the_deploy_succeeds_and_sign_in_stays_off(tmp_path: Path) -> None:
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    values = env_values(tmp_path)
    assert values["RESEND_API_KEY"] == ""
    assert values["MAIL_FROM"] == "''"
    assert "sign-in email stays off" in result.stdout


def test_mail_parameters_reach_the_env_file_and_never_the_output(tmp_path: Path) -> None:
    result = run(tmp_path, MAIL="both")
    assert result.returncode == 0, result.stdout + result.stderr
    values = env_values(tmp_path)
    assert values["RESEND_API_KEY"] == "re_M41lK3y_value"
    # Single-quoted: the value has spaces and angle brackets, and compose reads it literally.
    assert values["MAIL_FROM"] == "'LA Bus Reliability <signin@mail.example.test>'"
    assert "re_M41lK3y" not in result.stdout + result.stderr
    assert "sign-in email stays off" not in result.stdout


def test_a_key_without_a_sender_stops_the_deploy_before_anything_starts(tmp_path: Path) -> None:
    result = run(tmp_path, MAIL="key-only")
    assert result.returncode == 1
    assert "/ghost-bus-la/mail/from" in result.stdout
    assert not calls(tmp_path, "pull")
    assert "re_M41lK3y" not in result.stdout + result.stderr


def test_an_ssm_failure_other_than_not_found_stops_the_deploy(tmp_path: Path) -> None:
    # An outage or a lost permission must not quietly turn sign-in off for every rider.
    result = run(tmp_path, MAIL="denied")
    assert result.returncode == 1
    assert "could not read /ghost-bus-la/mail/resend-api-key" in result.stdout
    assert "(AccessDeniedException)" in result.stdout  # the code, not the whole message
    assert not calls(tmp_path, "pull")


@pytest.mark.parametrize(
    "sender",
    ["Evil' X=1 <a@example.test>", "two\nlines <a@example.test>", "a@example.test\\", "   "],
)
def test_a_sender_that_could_break_out_of_its_quotes_is_refused(
    tmp_path: Path, sender: str
) -> None:
    result = run(tmp_path, MAIL="both", FAKE_MAIL_FROM=sender)
    assert result.returncode == 1
    assert "From value" in result.stdout
    assert not calls(tmp_path, "pull")


def test_a_key_with_unexpected_characters_is_refused(tmp_path: Path) -> None:
    result = run(tmp_path, MAIL="both", FAKE_MAIL_KEY="re_abc def")
    assert result.returncode == 1
    assert "key" in result.stdout
    assert "re_abc" not in result.stdout + result.stderr
    assert not calls(tmp_path, "pull")


def test_a_sender_without_a_key_proceeds_with_sign_in_off(tmp_path: Path) -> None:
    result = run(tmp_path, MAIL="from-only")
    assert result.returncode == 0, result.stdout + result.stderr
    values = env_values(tmp_path)
    assert values["RESEND_API_KEY"] == ""
    assert values["MAIL_FROM"] == "''"  # blanked, so the API never sees half a configuration


def test_a_failed_read_of_the_sender_stops_the_deploy(tmp_path: Path) -> None:
    result = run(tmp_path, MAIL="from-denied")
    assert result.returncode == 1
    assert "could not read /ghost-bus-la/mail/from from SSM (ThrottlingException)" in result.stdout
    assert "re_M41lK3y" not in result.stdout + result.stderr
    assert not calls(tmp_path, "pull")


def test_a_rollback_keeps_the_mail_settings(tmp_path: Path) -> None:
    result = run(tmp_path, previous=OLD, READYZ="Database unavailable", MAIL="both")
    assert result.returncode == 1
    values = env_values(tmp_path)
    assert values["API_TAG"] == OLD
    assert values["RESEND_API_KEY"] == "re_M41lK3y_value"
    assert values["MAIL_FROM"] == "'LA Bus Reliability <signin@mail.example.test>'"
    # Rewritten, not appended to: one line per variable.
    assert len(values) == len((tmp_path / "app/.env").read_text().splitlines())


def test_a_read_that_fails_without_a_reason_stops_the_deploy(tmp_path: Path) -> None:
    # The first read failed and the second gave no error: there is no evidence the parameter is
    # absent, so the deploy must not carry on as if sign-in were simply off.
    result = run(tmp_path, MAIL="flaky")
    assert result.returncode == 1
    assert (
        "could not read /ghost-bus-la/mail/resend-api-key from SSM (no error code" in result.stdout
    )
    assert "re_M41lK3y" not in result.stdout + result.stderr
    assert not calls(tmp_path, "pull")


def test_the_fake_aws_loses_its_error_when_stderr_is_a_file(tmp_path: Path) -> None:
    # Guards the fake itself: if it stopped behaving like the VM's CLI, the tests above would
    # pass against a script that fails in production.
    run(tmp_path)  # writes the fake into tmp_path/bin
    lost = tmp_path / "lost"
    with lost.open("w") as stderr:
        result = subprocess.run(  # noqa: S603 - the fake written above
            [str(tmp_path / "bin/aws"), "--name", "/ghost-bus-la/mail/from"],
            stderr=stderr, stdout=subprocess.PIPE, text=True, check=False,
        )  # fmt: skip
    assert result.returncode == 254
    assert lost.read_text() == ""
    piped = subprocess.run(  # noqa: S603 - the fake written above
        [str(tmp_path / "bin/aws"), "--name", "/ghost-bus-la/mail/from"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert "ParameterNotFound" in piped.stderr
