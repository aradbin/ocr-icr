#!/usr/bin/env bash
# End-to-end test in a browser (Phase 1 plan §8; step 19d-2): the development stack with the
# e2e observer (e2e.yaml), a synthetic batch (dev/e2e_batch.py), and Playwright
# (frontend/e2e/aof.spec.ts). Starts from nothing and removes everything again, secrets included.
# Needs the images built as ocricr-{app,decoder,web}:${OCRICR_IMAGE_TAG:-dev}, the pinned Node
# (scripts/install-node.sh) and Playwright's Chromium, or OCRICR_E2E_CHROMIUM pointing at one.
#
#   deploy/compose/e2e-test.sh            # KEEP_STACK=1 keeps the stack afterwards
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "${here}/../.." && pwd)"
batch="$(mktemp -d)"

cleanup() {
  rm -rf "${batch}"
  if [[ -n "${KEEP_STACK:-}" ]]; then return; fi
  "${here}/stack.sh" dev-down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf "${here}/secrets" 2>/dev/null || sudo rm -rf "${here}/secrets"
}
trap cleanup EXIT
"${here}/stack.sh" dev-down --volumes --remove-orphans >/dev/null 2>&1 || true
rm -rf "${here}/.dev"

"${here}/stack.sh" dev-up --e2e
(cd "${root}" && uv run --frozen python deploy/compose/dev/e2e_batch.py "${batch}")

export PATH="${root}/.tools/node/bin:${PATH}"
cd "${root}/frontend"
pnpm install --frozen-lockfile --silent
OCRICR_E2E_BATCH="${batch}" OCRICR_E2E_PASSWORD_FILE="${here}/secrets/dev_password" \
  pnpm exec playwright test
