#!/usr/bin/env bash
# Vulnerability gate for container images (docs/security/vulnerability-policy.md). For each image:
# a full report (every severity, with and without fixes) into REPORT_DIR/<name>.trivy.txt, then
# the gate: a fixable CRITICAL or HIGH fails, unless IGNOREFILE records a reasoned, expiring
# exception for it (tools/ci/check_vuln_exceptions.py checks those rules).
#
#   TRIVY=<pinned trivy image> scripts/trivy-gate.sh REPORT_DIR IGNOREFILE IMAGE...
#
# TRIVY_CACHE: a volume or absolute directory for its database (default: the trivy-cache volume).
set -euo pipefail
[[ $# -ge 3 ]] || { echo "usage: $0 REPORT_DIR IGNOREFILE IMAGE..." >&2; exit 2; }
: "${TRIVY:?set TRIVY to the pinned Trivy image (see .github/workflows/ci.yml)}"
reports="$(mkdir -p "$1" && cd "$1" && pwd)"
ignorefile="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
shift 2

trivy() {
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
    -v "${reports}:/out" -v "${ignorefile}:/trivyignore.yaml:ro" \
    -v "${TRIVY_CACHE:-trivy-cache}:/root/.cache" "${TRIVY}" image --quiet "$@"
}

status=0
for image in "$@"; do
  name="${image##*/}"
  name="${name%%[:@]*}"
  trivy --format table --output "/out/${name}.trivy.txt" "${image}"
  if ! trivy --skip-db-update --exit-code 1 --severity CRITICAL,HIGH --ignore-unfixed \
    --ignorefile /trivyignore.yaml "${image}"; then
    echo "::error::${image}: fixable CRITICAL or HIGH vulnerabilities (fix within 7 / 30 days," \
      "docs/security/vulnerability-policy.md)"
    status=1
  fi
done
exit "${status}"
