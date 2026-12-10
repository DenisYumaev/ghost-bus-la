#!/usr/bin/env bash
# Runs ON THE VM, as root, through SSM Run Command (sent by scripts/deploy_app.py).
# Inputs (environment): SHA (the API image's git SHA), API_DOMAIN, SITE_DOMAIN, COMPOSE_B64 and
# CADDY_B64 (the compose file and Caddyfile, base64). No secret travels in the command: the
# database passwords and the email provider's key are read here from SSM with the instance
# role, written to a root-only .env, and never echoed.
#
# Steps (infra spec, section 6): Postgres up, migrations and role passwords, then the API, then
# Caddy. The API must report healthy and reach the database; otherwise the previous SHA is
# redeployed WITHOUT migrating: migrations are expand-only, so the previous code runs on the new
# schema, and the old image's Alembic wouldn't know the new revision anyway.
# Ingest is a separate compose project and is never touched here (hard rule 3).
#
# Every step is checked explicitly (`|| return 1`): bash ignores `set -e` inside a function
# called from an `if` or `&&`, which is how deploy() is called.
set -euo pipefail

: "${SHA:?}" "${API_DOMAIN:?}" "${SITE_DOMAIN:?}" "${COMPOSE_B64:?}" "${CADDY_B64:?}"
DIR=${APP_DIR:-/opt/ghost-bus-la/app} # overridable only for the script's own test
REGION=us-west-2
COMPOSE="docker compose --project-name ghost-bus-la-app -f $DIR/compose.app.yml --env-file $DIR/.env"
HEALTH_WAIT_S=${HEALTH_WAIT_S:-120}
POLL_S=${POLL_S:-5}

mkdir -p "$DIR"

# One deploy at a time: a second one (two merges in a row, or the laptop during a CI deploy)
# would interleave `compose up` calls and could roll back onto a half-written .env. mkdir is
# atomic. The lock is on /run (tmpfs), so a reboot mid-deploy clears it; a lock whose process
# died without a reboot is taken over. Taken before anything under $DIR is written.
LOCK=${DEPLOY_LOCK:-/run/ghost-bus-la-app-deploy.lock} # overridable only for the script's own test
if ! mkdir "$LOCK" 2>/dev/null; then
  holder=$(cat "$LOCK/pid" 2>/dev/null || true)
  if [ -z "$holder" ]; then
    sleep 1 # the other deploy may be between its mkdir and writing its pid
    holder=$(cat "$LOCK/pid" 2>/dev/null || true)
  fi
  if [ -n "$holder" ] && kill -0 "$holder" 2>/dev/null; then
    echo "RESULT: another deploy is running (pid $holder); $SHA not started"
    exit 1
  fi
  echo "taking over a stale deploy lock (pid ${holder:-unknown} is gone)"
  mkdir -p "$LOCK"
fi
echo $$ > "$LOCK/pid"
# Release only our own lock: if another deploy took it over, it isn't ours to remove.
trap '[ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] && rm -rf "$LOCK"' EXIT

echo "$COMPOSE_B64" | base64 -d > "$DIR/compose.app.yml"
echo "$CADDY_B64" | base64 -d > "$DIR/Caddyfile"
CADDYFILE_SHA=$(sha256sum "$DIR/Caddyfile" | cut -c1-16) # a change recreates caddy
PREVIOUS=$(cat "$DIR/api.tag" 2>/dev/null || true)

# The AWS CLI isn't in the base image; the snap is AWS's own build.
command -v aws >/dev/null || snap install aws-cli --classic >/dev/null

secret() {
  aws ssm get-parameter --region "$REGION" --with-decryption --name "/ghost-bus-la/db/$1" \
    --query Parameter.Value --output text
}

# A parameter that may not exist yet. Prints its value, or nothing when SSM says there is no
# such parameter. Any other failure (no permission, no network) fails the deploy: an outage
# must not quietly turn sign-in off.
optional_parameter() {
  local value reason
  if value=$(aws ssm get-parameter --region "$REGION" --with-decryption --name "$1" \
    --query Parameter.Value --output text 2>/dev/null); then
    printf '%s' "$value"
    return 0
  fi
  # It failed: ask once more for the reason, with stderr through a pipe and stdout discarded.
  # A pipe, not a file: the snap build of the AWS CLI on the VM writes no error text when its
  # stderr is a regular file (seen 2026-12-10), which made a missing key look like an outage.
  # The same request (decryption included, so it fails for the same reasons); only the
  # parameter's name is asked for, and it is discarded.
  reason=$(aws ssm get-parameter --region "$REGION" --with-decryption --name "$1" \
    --query Parameter.Name --output text 2>&1 >/dev/null) || true
  case "$reason" in
    *ParameterNotFound*) return 0 ;;
  esac
  # The error's code only (for example AccessDeniedException): this log is public, and the
  # full message can carry ARNs.
  reason=$(printf '%s' "$reason" | grep -o '([A-Za-z]*)' | head -1)
  echo "could not read $1 from SSM ${reason:-(no error code; if the second read succeeded, run the deploy again)}" >&2
  return 1
}

# Email (ADR-032): the Resend API key and the From header, both under /ghost-bus-la/mail/.
# Neither set means no mailer: the API starts and sign-in answers 503 (ADR-018 decision 4).
# Sets MAIL_KEY and MAIL_FROM. Both values go into .env, so anything that could end a quoted
# value or start a new line there is refused.
read_mail_settings() {
  MAIL_KEY=$(optional_parameter /ghost-bus-la/mail/resend-api-key 2>&1) || { echo "$MAIL_KEY"; return 1; }
  MAIL_FROM=$(optional_parameter /ghost-bus-la/mail/from 2>&1) || { echo "$MAIL_FROM"; return 1; }
  if [ -z "$MAIL_KEY" ]; then
    MAIL_FROM=""
    echo "no email key in SSM: sign-in email stays off"
    return 0
  fi
  case "$MAIL_KEY" in
    *[!A-Za-z0-9_-]*) echo "the email key in SSM has unexpected characters"; return 1 ;;
  esac
  if [ -z "$MAIL_FROM" ]; then
    echo "the email key is set but /ghost-bus-la/mail/from is not (make init-mail)"
    return 1
  fi
  # A quote or a backslash could end the quoted value in .env early or leave it open; a blank
  # value would pass here and then stop the API at start (a key with no sender).
  case "$MAIL_FROM" in
    *"'"* | *'\'* | *$'\n'*)
      echo "the From value in SSM contains a quote, a backslash or a line break"
      return 1
      ;;
    *[![:space:]]*) ;;
    *) echo "the From value in SSM is blank (make init-mail)"; return 1 ;;
  esac
}

write_env() {
  local postgres api pipeline
  read_mail_settings || return 1
  postgres=$(secret owner-password) || return 1
  api=$(secret api-password) || return 1
  pipeline=$(secret pipeline-password) || return 1
  if [ -z "$postgres" ] || [ -z "$api" ] || [ -z "$pipeline" ]; then
    echo "a database password is empty in SSM (run make init-secrets)"
    return 1
  fi
  (
    umask 077
    printf 'API_TAG=%s\nAPI_DOMAIN=%s\nSITE_DOMAIN=%s\nCADDYFILE_SHA=%s\nPOSTGRES_PASSWORD=%s\nAPI_DB_PASSWORD=%s\nPIPELINE_DB_PASSWORD=%s\n' \
      "$1" "$API_DOMAIN" "$SITE_DOMAIN" "$CADDYFILE_SHA" "$postgres" "$api" "$pipeline" > "$DIR/.env" &&
      # Single quotes: compose reads the value literally, spaces and angle brackets included.
      printf "RESEND_API_KEY=%s\nMAIL_FROM='%s'\n" "$MAIL_KEY" "$MAIL_FROM" >> "$DIR/.env"
  ) || return 1
}

# deploy <sha> [migrate|no-migrate]
deploy() {
  write_env "$1" || return 1
  $COMPOSE pull --quiet || return 1
  $COMPOSE up --detach --wait postgres || return 1
  if [ "${2:-migrate}" = migrate ]; then
    $COMPOSE run --rm migrate || { echo "migrate failed"; return 1; }
  fi
  $COMPOSE up --detach --remove-orphans api caddy || return 1
}

# Healthy container, and /readyz either ready or "stale" (the database answered; fresh data is
# the pipeline's job). "Database unavailable" or no answer fails the deploy.
api_ready() {
  local waited=0 status answer
  while [ "$waited" -lt "$HEALTH_WAIT_S" ]; do
    status=$(docker inspect --format '{{.State.Health.Status}}' "$($COMPOSE ps --quiet api)" 2>/dev/null || echo missing)
    if [ "$status" = healthy ]; then
      answer=$($COMPOSE exec -T api python -c "
import json, urllib.error, urllib.request
try:
    r = urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3); print('ready')
except urllib.error.HTTPError as e:
    print(json.load(e).get('title', 'error'))
" 2>/dev/null || echo unreachable)
      echo "api after ${waited}s: $status, readyz: $answer"
      case "$answer" in ready | "Serving data is stale") return 0 ;; esac
    else
      echo "api after ${waited}s: $status"
      [ "$status" = unhealthy ] && return 1
    fi
    sleep "$POLL_S"
    waited=$((waited + POLL_S))
  done
  return 1
}

# Reported, not gated on: before DNS points here, or while Let's Encrypt is still issuing, the
# public URL can't answer yet. Resolved to this host, so it checks Caddy and the certificate.
tls_report() {
  local code
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 \
    --resolve "$API_DOMAIN:443:127.0.0.1" "https://$API_DOMAIN/healthz" 2>/dev/null || true)
  echo "TLS check https://$API_DOMAIN/healthz: ${code:-no answer}"
}

echo "deploying API $SHA (previous: ${PREVIOUS:-none})"
if deploy "$SHA" migrate && api_ready; then
  echo "$SHA" > "$DIR/api.tag"
  echo "RESULT: deployed $SHA"
  $COMPOSE ps --format '{{.Service}} {{.Status}}' || true
  tls_report
  exit 0
fi

echo "RESULT: $SHA failed; recent API logs:"
$COMPOSE logs --tail 30 api 2>/dev/null || true
if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$SHA" ]; then
  echo "rolling back to $PREVIOUS (no migration)"
  if deploy "$PREVIOUS" no-migrate && api_ready; then
    echo "RESULT: rolled back to $PREVIOUS"
  else
    echo "RESULT: rollback ALSO failed"
  fi
fi
exit 1
