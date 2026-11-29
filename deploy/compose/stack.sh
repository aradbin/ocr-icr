#!/usr/bin/env bash
# Run the single-server stack (ADR 0033 addendum):
#   deploy/compose/stack.sh up [--web-host ocr.bank.local]   # secrets (once), then the stack
#   deploy/compose/stack.sh tenant CODE "Display name"         # a tenant; prints its ID
#   deploy/compose/stack.sh roles TENANT GROUP=ROLE ...        # its first IdP group mappings
#   deploy/compose/stack.sh down                                # stop (data volumes are kept)
#
# Secrets live in deploy/compose/secrets (mode 0700, never committed). Files are owned by UID 65532
# (the services) with group 999 (PostgreSQL); keys and passwords are mode 0640, certificates 0644.
# Each container reads only the files it is given.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "${here}/../.." && pwd)"
secrets="${here}/secrets"
compose=(docker compose -f "${here}/compose.yaml")

prepare() {
  (cd "${root}" && uv run --frozen python deploy/compose/init_secrets.py "${secrets}" "$@")
  chmod 0700 "${secrets}"
  # With root rights: after the first run the files belong to 65532, not to the operator.
  as_root chmod 0640 "${secrets}"/*
  as_root chmod 0644 "${secrets}"/*.crt  # certificates are public; keys and passwords stay 0640
  as_root chown 65532:999 "${secrets}"/*
}

as_root() {
  if [[ "$(id -u)" == "0" ]]; then "$@"; else sudo "$@"; fi
}

admin() {  # ocricr-admin in a one-off app container on the database network
  "${compose[@]}" run --rm --no-deps -T migrate ocricr.admin.cli "$@"
}

case "${1:-}" in
  up)
    shift
    prepare "$@"
    "${compose[@]}" up -d --wait
    ;;
  tenant)
    admin tenants create --code "$2" --name "$3"
    ;;
  roles)
    tenant="$2"
    shift 2
    maps=()
    for m in "$@"; do maps+=(--map "$m"); done
    admin roles bootstrap --tenant "${tenant}" "${maps[@]}"
    ;;
  down)
    "${compose[@]}" down
    ;;
  *)
    sed -n '2,10p' "$0"
    exit 2
    ;;
esac
