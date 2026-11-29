#!/usr/bin/env bash
# Run the single-server stack (ADR 0033 addendum):
#   deploy/compose/stack.sh up [--web-host ocr.bank.local]   # secrets (once), then the stack
#   deploy/compose/stack.sh tenant CODE "Display name"         # a tenant; prints its ID
#   deploy/compose/stack.sh roles TENANT GROUP=ROLE ...        # its first IdP group mappings
#   deploy/compose/stack.sh av-signatures DIR                   # import ClamAV signatures (ADR 0041)
#   deploy/compose/stack.sh av-signatures --test                # only the synthetic test signature
#   deploy/compose/stack.sh down                                # stop (data volumes are kept)
#   deploy/compose/stack.sh dev-up [--s3] [--e2e]               # development stack (dev.yaml), seeded
#   deploy/compose/stack.sh dev-seed                            # seed it again (another batch)
#   deploy/compose/stack.sh dev-down [--volumes]                # stop it; --volumes wipes its data
#
# Secrets live in deploy/compose/secrets (mode 0700, never committed). Files are owned by UID 65532
# (the services) with group 999 (PostgreSQL); keys and passwords are mode 0640, certificates 0644.
# Each container reads only the files it is given.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "${here}/../.." && pwd)"
secrets="${here}/secrets"
compose=(docker compose -f "${here}/compose.yaml")
state="${here}/.dev"  # the development tenant's ID and the seed marker; not secret

# The development stack's IdP groups (dev/realm.json) and their roles.
dev_roles=(
  ocr-operators=operator ocr-senior-verifiers=senior_verifier ocr-supervisors=supervisor
  ocr-config-admins=config_admin ocr-system-admins=system_admin ocr-auditors=auditor
)

dev_compose() {
  local files=(-f "${here}/compose.yaml" -f "${here}/dev.yaml")
  if [[ -f "${state}/s3" ]]; then files+=(-f "${here}/dev-s3.yaml"); fi
  if [[ -f "${state}/e2e" ]]; then files+=(-f "${here}/e2e.yaml"); fi
  OCRICR_DEV_TENANT="$(cat "${state}/tenant" 2>/dev/null || echo ten_00000000000000000000000000000000)" \
    docker compose "${files[@]}" "$@"
}

dev_seed() {
  (cd "${root}" && uv run --frozen python deploy/compose/dev_seed.py --secrets "${secrets}" "$@")
}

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

# ClamAV signatures (ADR 0041): never fetched by the stack. Official databases (.cvd, .cld) come
# from the bank's mirror or an offline transfer; sigtool checks Talos' signature on each before it
# is copied into the clamav-db volume. --test installs only the synthetic pattern of the tests.
clamav() {  # clamav-import: the scanner image, no network, clamav-db writable
  "${compose[@]}" run --rm --no-deps -T "$@"
}

av_signatures() {
  if [[ "${1:-}" == "--test" ]]; then
    clamav -v "${here}/clamav:/import:ro" clamav-import -c \
      'rm -f /var/lib/ocricr/clamav-db/* && cp /import/ocricr-test.ndb /var/lib/ocricr/clamav-db/'
  else
    [[ -d "${1:-}" ]] || { echo "usage: stack.sh av-signatures DIR (with main, daily and bytecode)" >&2; exit 2; }
    clamav -v "$(cd "$1" && pwd):/import:ro" clamav-import -c '
      set -e
      found=0
      for f in /import/*.cvd /import/*.cld; do
        [ -f "$f" ] || continue
        sigtool --info "$f" | grep -q "^Verification OK" || { echo "not verified: $f" >&2; exit 1; }
        found=$((found + 1))
      done
      [ "$found" -gt 0 ] || { echo "no .cvd or .cld files in the directory" >&2; exit 1; }
      rm -f /var/lib/ocricr/clamav-db/*
      cp /import/*.c[lv]d /var/lib/ocricr/clamav-db/
      sigtool --info /var/lib/ocricr/clamav-db/daily.c* | grep -E "^(Build time|Version):"'
  fi
  "${compose[@]}" restart clamav >/dev/null 2>&1 || true  # if running: load the new databases
}

has_signatures() {
  clamav clamav-import -c 'ls /var/lib/ocricr/clamav-db/* >/dev/null 2>&1'
}

admin() {  # ocricr-admin in a one-off app container on the database network
  "${compose[@]}" run --rm --no-deps -T migrate ocricr.admin.cli "$@"
}

case "${1:-}" in
  up)
    shift
    prepare "$@"
    if ! has_signatures; then
      echo "no ClamAV signatures yet: run stack.sh av-signatures DIR first (ADR 0041)" >&2
      exit 1
    fi
    "${compose[@]}" up -d --wait
    ;;
  av-signatures)
    shift
    av_signatures "$@"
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
  dev-up)
    mkdir -p "${state}"
    for option in "${@:2}"; do
      case "${option}" in
        --s3) touch "${state}/s3" ;;
        --e2e) touch "${state}/e2e" ;;  # e2e.yaml; seeded with the form only
        *) echo "unknown option ${option}" >&2; exit 2 ;;
      esac
    done
    prepare --dev
    as_root chmod 0644 "${secrets}/dev_password"  # read by dev_seed.py and by people signing in
    has_signatures || av_signatures --test  # synthetic data only: no real signatures needed
    if [[ ! -f "${state}/tenant" ]]; then
      "${compose[@]}" up -d --wait postgres
      "${compose[@]}" run --rm -T migrate >/dev/null
      tenant="$(admin tenants create --code dev-bank --name "Development Bank" | tail -1)"
      maps=()
      for m in "${dev_roles[@]}"; do maps+=(--map "$m"); done
      admin roles bootstrap --tenant "${tenant}" "${maps[@]}"
      echo "${tenant}" > "${state}/tenant"
    fi
    dev_compose up -d --wait
    if [[ ! -f "${state}/seeded" ]]; then
      if [[ -f "${state}/e2e" ]]; then dev_seed --count 0; else dev_seed; fi
      touch "${state}/seeded"
    fi
    echo "development stack up: https://localhost:8443 (users in deploy/compose/dev/realm.json," \
      "password in deploy/compose/secrets/dev_password)"
    ;;
  dev-seed)
    shift
    dev_seed "$@"
    ;;
  dev-down)
    shift
    dev_compose down "$@"
    if [[ " $* " == *" --volumes "* || " $* " == *" -v "* ]]; then rm -rf "${state}"; fi
    ;;
  *)
    sed -n '2,15p' "$0"
    exit 2
    ;;
esac
