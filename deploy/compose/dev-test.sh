#!/usr/bin/env bash
# Test of the development stack (step 18d): Keycloak sign-in through the real OIDC flow,
# SeaweedFS over TLS, and the seed through the API, down to documents waiting for review.
# Needs the images built as ocricr-{app,decoder,web}:${OCRICR_IMAGE_TAG:-dev}. Starts from
# nothing and removes everything again (volumes and secrets included).
#
#   deploy/compose/dev-test.sh
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
stack="${here}/stack.sh"
count=6

psql() {
  docker compose -f "${here}/compose.yaml" exec -T -u postgres postgres psql -d ocricr -Atc "$1"
}
cleanup() {
  "${stack}" dev-down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf "${here}/secrets" 2>/dev/null || sudo rm -rf "${here}/secrets"
}
fail() {
  echo "::error::dev stack test: $*"
  docker ps -a --filter label=com.docker.compose.project=ocricr || true
  for service in keycloak api worker seaweedfs s3-bucket; do
    docker logs --tail 30 "ocricr-${service}-1" 2>&1 | sed "s/^/${service}: /" || true
  done
  exit 1
}
trap cleanup EXIT
cleanup

# Up, seeded: config1 submits the demo form, config2 approves it, operator1 uploads and
# submits a batch of synthetic forms; dev-up fails unless every file is decoded.
"${stack}" dev-up --s3 || fail "dev-up"

# The documents go on through the pipeline to review.
deadline=$((SECONDS + 300))
until [[ "$(psql "select count(*) from pipeline_documents where state = 'in_review'")" == "${count}" ]]; do
  ((SECONDS < deadline)) || fail "documents in review: $(psql "select state, count(*) from pipeline_documents group by 1")"
  sleep 3
done
failed="$(psql "select count(*) from core_jobs where state = 'dead'")"
[[ "${failed}" == 0 ]] || fail "${failed} dead jobs"

# The objects are in SeaweedFS, not on the filesystem volume.
[[ "$(docker exec ocricr-worker-1 /opt/venv/bin/python -c 'import os; print(os.environ["OCRICR_STORAGE__BACKEND"])')" == s3 ]] \
  || fail "the worker does not use S3"
docker run --rm -v ocricr_objects:/objects --entrypoint /bin/sh "${OCRICR_SEAWEEDFS_IMAGE:-chrislusf/seaweedfs:4.55}" \
  -c '[ -z "$(find /objects -type f | head -1)" ]' || fail "objects on the filesystem volume"

# Every sign-in was audited (three users), and none failed.
signins="$(psql "select count(*) filter (where event_type = 'auth.login'), count(*) filter (where event_type = 'auth.login_failed') from core_audit_events")"
[[ "${signins%%|*}" -ge 3 && "${signins##*|}" == 0 ]] || fail "sign-ins audited (ok|failed): ${signins}"

# A second dev-up is a no-op apart from the secrets check (no second tenant, no second seed).
"${stack}" dev-up --s3 >/dev/null || fail "second dev-up"
[[ "$(psql "select count(*) from core_tenants")" == 1 ]] || fail "a second tenant"
[[ "$(psql "select count(*) from pipeline_documents")" == "${count}" ]] || fail "seeded twice"

echo "dev stack test passed: OIDC sign-in, maker-checker publish, ${count} synthetic documents in review, S3 over TLS"
