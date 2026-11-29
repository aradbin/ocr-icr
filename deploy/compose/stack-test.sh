#!/usr/bin/env bash
# Test of the single-server stack (ADR 0033 addendum, step 18c). Needs the images built as
# ocricr-{app,decoder,web}:${OCRICR_IMAGE_TAG:-dev}. Starts the stack with fresh secrets and data,
# checks it, and removes it again (volumes included).
#
#   deploy/compose/stack-test.sh
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose=(docker compose -f "${here}/compose.yaml")
port="${OCRICR_HTTPS_PORT:-8443}"
ca="${here}/secrets/ca.crt"

cleanup() {
  rm -f "${body:-}"
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  if [[ -n "${KEEP_SECRETS:-}" ]]; then return; fi
  rm -rf "${here}/secrets" 2>/dev/null || sudo rm -rf "${here}/secrets"
}
fail() {
  echo "::error::stack test: $*"
  "${compose[@]}" ps -a || true
  "${compose[@]}" logs --tail 40 || true
  exit 1
}
trap cleanup EXIT

# Without signatures the stack refuses to start; then the synthetic test signature (ADR 0041).
refused="$("${here}/stack.sh" up 2>&1 || true)"
[[ "${refused}" == *"no ClamAV signatures yet"* ]] || fail "the stack started without malware signatures"
"${here}/stack.sh" av-signatures --test
"${here}/stack.sh" up

body="$(mktemp)"
https() {  # path -> HTTP status; the body is left in $body
  curl -sS --noproxy '*' --cacert "${ca}" -o "${body}" -w '%{http_code}' "https://localhost:${port}$1"
}

for service in api worker; do  # `up --wait` returned: their probes passed
  [[ "$(docker inspect --format '{{.State.Health.Status}}' "$("${compose[@]}" ps -q "${service}")")" == healthy ]] \
    || fail "${service} not healthy"
done

# Through nginx (TLS), to the API (TLS, verified by name) and PostgreSQL (TLS).
[[ "$(https /nginx-health)" == 200 ]] || fail "nginx health"
[[ "$(https /readyz)" == 200 ]] || fail "readiness through nginx, the API and the database"
[[ "$(https /api/v1/auth/session)" == 401 ]] || fail "protected route without a session"
[[ "$(https /)" == 200 ]] && grep -q 'id="root"' "${body}" || fail "the web app"
plain="$(curl -s --noproxy '*' --max-time 5 -o /dev/null -w '%{http_code}' "http://localhost:${port}/" || true)"
[[ "${plain}" == 400 || "${plain}" == 000 ]] || fail "plain HTTP on the TLS port answered ${plain}"

sessions="$("${compose[@]}" exec -T -u postgres postgres psql -d ocricr -Atc \
  "select count(*) filter (where not s.ssl), count(*) from pg_stat_ssl s join pg_stat_activity a
   using (pid) where a.usename like 'ocricr%'")"
[[ "${sessions%%|*}" == 0 && "${sessions##*|}" -gt 0 ]] || fail "database sessions without TLS: ${sessions}"

# Hardening of every container. PostgreSQL runs as its own user (999) on a read-only root too.
for service in postgres decoder clamav worker api web; do
  id="$("${compose[@]}" ps -q "${service}")"
  read -r ro user caps net < <(docker inspect --format \
    '{{.HostConfig.ReadonlyRootfs}} {{.Config.User}} {{json .HostConfig.CapDrop}} {{.HostConfig.NetworkMode}}' "${id}")
  [[ "${ro}" == true ]] || fail "${service}: root filesystem not read-only"
  expected=65532:65532
  if [[ "${service}" == postgres ]]; then expected=999:999; fi
  if [[ "${service}" == clamav ]]; then expected=100:101; fi
  [[ "${user}" == "${expected}" ]] || fail "${service}: runs as ${user}"
  [[ "${caps}" == '["ALL"]' ]] || fail "${service}: capabilities ${caps}"
  if [[ "${service}" == decoder || "${service}" == clamav ]] && [[ "${net}" != none ]]; then
    fail "${service} has a network"
  fi
  [[ "$(docker inspect --format '{{json .HostConfig.CapAdd}}' "${id}")" == null ]] \
    || fail "${service}: capabilities added"
done
# The worker reaches the real clamd through the socket volume: the synthetic pattern is found, a
# clean file passes, and the API (which never scans) cannot reach the socket at all.
scan='
import sys
from pathlib import Path
from ocricr.ingestion.api import ClamdScanner
s = ClamdScanner(Path("/run/ocricr/clamav/clamd.sock"), timeout=30)
marker = b"OCRICR-SYNTHETIC-MALWARE-TEST"  # the synthetic test pattern (clamav/ocricr-test.ndb)
print(s.scan([b"%PDF-1.7 clean"]).outcome, s.scan([b"x" * 1000, marker]).outcome)'
verdicts="$("${compose[@]}" exec -T worker /opt/venv/bin/python -c "${scan}")"
[[ "${verdicts}" == "clean found" ]] || fail "malware scanning from the worker: ${verdicts}"
if "${compose[@]}" exec -T api /opt/venv/bin/python -c 'import os; os.stat("/run/ocricr/clamav")' 2>/dev/null; then
  fail "the API can see the scanner socket"
fi

# The schema owner's password is only where the schema changes (ASVS V13.3.2).
for service in api worker; do
  has="$("${compose[@]}" exec -T "${service}" /opt/venv/bin/python -c \
    'import os; print(os.path.exists("/run/secrets/db_migrator_password"), bool([k for k in os.environ if "MIGRATION" in k]))')"
  [[ "${has}" == "False False" ]] || fail "${service} holds the migration login: ${has}"
done
published="$(docker ps --filter "label=com.docker.compose.project=ocricr" --format '{{.Names}} {{.Ports}}' | grep -- '->' || true)"
[[ "$(echo "${published}" | wc -l)" == 1 && "${published}" == *web* ]] || fail "published ports: ${published}"

# First steps of an installation: a tenant and its first role mappings, audited.
tenant="$("${here}/stack.sh" tenant stack-test "Stack Test Bank" | tail -1)"
[[ "${tenant}" == ten_* ]] || fail "tenant creation"
"${here}/stack.sh" roles "${tenant}" ocr-admins=system_admin >/dev/null || fail "role bootstrap"
if "${here}/stack.sh" roles "${tenant}" other=system_admin >/dev/null 2>&1; then
  fail "a second bootstrap was accepted"
fi
events="$("${compose[@]}" exec -T -u postgres postgres psql -d ocricr -Atc \
  "select string_agg(event_type, ',' order by seq) from core_audit_events")"
[[ "${events}" == "admin.tenant_created,admin.roles_bootstrapped" ]] || fail "audit: ${events}"

echo "stack test passed: TLS on every hop, hardened containers, malware scanning, tenant and roles bootstrapped"
