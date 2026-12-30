#!/usr/bin/env bash
# The OCR/ICR demo on one server, without internet. SYNTHETIC DATA ONLY (see README.md).
#
#   sudo ./demo.sh install [--host NAME|IP] [--install-docker] [--no-samples]
#   sudo ./demo.sh status             # the address, the users and their password
#   sudo ./demo.sh stop | start       # keeps all data
#   sudo ./demo.sh results [DIR]      # copy the finished forms' JSON and CSV files to DIR
#   sudo ./demo.sh people one|two     # who checks a form: one account does it all, or a second person too
#   sudo ./demo.sh add-form FILE      # publish another form (made by ocricr-admin formdef bundle)
#   sudo ./demo.sh reset [--yes]      # delete all forms and start again with the samples
#   sudo ./demo.sh wipe [--yes]       # delete everything this kit put on the server
#
# --host            how other computers reach this server; without it only this computer can
# --install-docker  install the bundled Docker packages (Ubuntu 24.04) if Docker is missing
# --no-samples      do not upload the first batch of sample forms
set -euo pipefail
kit="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose_dir="${kit}/compose"
secrets="${compose_dir}/secrets"
state="${kit}/.state"  # host, tenant and progress; nothing secret
project=ocricr-demo
version="$(cat "${kit}/VERSION")"
tag="demo-${version}"
images=(app decoder web postgres clamav keycloak)

roles=(
  ocr-operators=operator ocr-senior-verifiers=senior_verifier ocr-supervisors=supervisor
  ocr-config-admins=config_admin ocr-system-admins=system_admin ocr-auditors=auditor
)

say() { echo "==> $*"; }
die() { echo "error: $*" >&2; exit 1; }
usage() { sed -n '2,16p' "$0"; exit 2; }

read_state() { cat "${state}/$1" 2>/dev/null || true; }

compose() {
  local host keycloak bind one_person=true
  if [[ -f "${state}/two-people" ]]; then one_person=false; fi
  host="$(read_state host)"
  if [[ -z "${host}" || "${host}" == localhost ]]; then
    host=localhost keycloak=keycloak.localhost bind=127.0.0.1:  # this computer only
  else
    keycloak="${host}" bind=""
  fi
  OCRICR_IMAGE_TAG="${tag}" \
    OCRICR_POSTGRES_IMAGE="ocricr-postgres:${tag}" \
    OCRICR_CLAMAV_IMAGE="ocricr-clamav:${tag}" \
    OCRICR_KEYCLOAK_IMAGE="ocricr-keycloak:${tag}" \
    OCRICR_HTTPS_PORT="${bind}8443" OCRICR_KEYCLOAK_PORT="${bind}8444" \
    OCRICR_DEMO_ONE_PERSON="${one_person}" OCRICR_DEMO_HOST="${host}" OCRICR_DEMO_KEYCLOAK_HOST="${keycloak}" \
    OCRICR_DEV_TENANT="$(cat "${state}/tenant" 2>/dev/null || echo ten_00000000000000000000000000000000)" \
    docker compose -p "${project}" -f "${compose_dir}/compose.yaml" -f "${compose_dir}/dev.yaml" \
    -f "${compose_dir}/demo.yaml" "$@"
}

python() {  # DOCKER_ARG... -- SCRIPT ARG...: a script of the kit in the app image, as its own user
  local args=()
  while [[ "$1" != -- ]]; do args+=("$1"); shift; done
  shift
  docker run --rm --pull never --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges:true --user 65532:999 "${args[@]}" \
    --entrypoint /opt/venv/bin/python "ocricr-app:${tag}" "$@"
}

volumes() { docker volume ls -q --filter "label=com.docker.compose.project=${project}"; }

require_docker() {
  docker info >/dev/null 2>&1 || die "Docker is not running (systemctl start docker), or not installed: see README.md"
  docker compose version >/dev/null 2>&1 || die "the Docker Compose plugin is missing: see README.md"
}

require_installed() {
  require_docker
  [[ -f "${state}/ready" ]] || die "not installed, or an install or reset did not finish: run install"
}

confirm() {  # QUESTION [--yes]
  [[ "${2:-}" == --yes ]] && return
  [[ -z "${2:-}" ]] || usage
  local answer
  read -r -p "$1 Type yes to go on: " answer || true
  [[ "${answer}" == yes ]] || die "nothing was changed"
}

install_docker() {
  command -v docker >/dev/null && return
  [[ -d "${kit}/docker" ]] || die "this bundle was built without the Docker packages (build.sh --with-docker)"
  # shellcheck disable=SC1091
  [[ "$(. /etc/os-release && echo "${ID}-${VERSION_ID}")" == ubuntu-24.04 ]] \
    || die "the bundled Docker packages are for Ubuntu 24.04: install Docker another way"
  say "Installing Docker from the bundle"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    "${kit}"/docker/*.deb >/dev/null
  if [[ -d /run/systemd/system ]]; then systemctl enable --now docker; fi
}

check_server() {
  [[ "$(uname -m)" == x86_64 ]] || die "the images are for x86-64 servers, not $(uname -m)"
  local memory
  memory="$(awk '/^MemTotal:/ {print int($2 / 1024 / 1024)}' /proc/meminfo)"
  ((memory >= 7)) || die "8 GB of memory are needed, this server has about ${memory} GB"
  local free
  free="$(df --output=avail -BG "$(docker info --format '{{.DockerRootDir}}')" | tail -1 | tr -dc 0-9)"
  ((free >= 10)) || die "10 GB of free disk space are needed for Docker, there are ${free} GB"
}

load_images() {
  local image missing=""
  for image in "${images[@]}"; do
    docker image inspect "ocricr-${image}:${tag}" >/dev/null 2>&1 || missing=1
  done
  [[ -n "${missing}" ]] || return 0
  say "Loading the images (a few minutes)"
  docker load -q -i "${kit}/images.tar.gz" >/dev/null
}

create_secrets() {
  local host origin keycloak password
  host="$(read_state host)"
  keycloak="${host}"
  if [[ "${host}" == localhost ]]; then keycloak=keycloak.localhost; fi
  origin="https://${host}:8443"
  install -d -m 0700 -o 65532 -g 999 "${secrets}"
  if [[ ! -f "${secrets}/dev_password" ]]; then  # 60 random bits, short enough to type at a demo
    password="$(head -c 20 /dev/urandom | base32 | tr '[:upper:]' '[:lower:]' | sed -E 's/^(.{4})(.{4})(.{4}).*/\1-\2-\3/')"
    (umask 077 && echo "${password}" > "${secrets}/dev_password")
    chown 65532:999 "${secrets}/dev_password"
  fi
  python --network none -v "${secrets}:/secrets" -v "${compose_dir}:/kit:ro" -- \
    /kit/init_secrets.py /secrets --demo --web-host "${host}" --web-origin "${origin}" \
    --keycloak-host "${keycloak}" >/dev/null
  chmod 0640 "${secrets}"/*
  chmod 0644 "${secrets}"/*.crt
  install -m 0644 "${secrets}/ca.crt" "${kit}/ca.crt"  # public; the secrets folder is root-only
}

admin() { compose run --rm --no-deps -T migrate ocricr.admin.cli "$@"; }

seed() {  # FOLDER_WITH_FORM_JSON [ARG...]: publish its form through the app, as the demo's users
  local folder="$1"
  shift
  python --network host -v "${secrets}/ca.crt:/secrets/ca.crt:ro" \
    -v "${secrets}/dev_password:/secrets/dev_password:ro" -v "${folder}:/samples:ro" \
    -v "${compose_dir}/dev_seed.py:/opt/ocricr/deploy/compose/dev_seed.py:ro" -- \
    /opt/ocricr/deploy/compose/dev_seed.py --secrets /secrets --app "https://$(read_state host):8443" \
    --form-bundle /samples/form.json --results-folder results "$@"
}

setup() {  # from empty volumes to a seeded demo; `ready` marks the end
  rm -f "${state}/ready" "${state}/tenant"
  touch "${state}/unfinished"
  compose down --volumes --remove-orphans >/dev/null 2>&1
  say "Preparing the database"
  # Synthetic data only: the synthetic test pattern stands in for the official signatures (ADR 0041).
  compose run --rm --no-deps -T -v "${compose_dir}/clamav:/import:ro" clamav-import -c \
    'cp /import/ocricr-test.ndb /var/lib/ocricr/clamav-db/' >/dev/null 2>&1
  compose up -d --wait postgres >/dev/null 2>&1
  compose run --rm -T migrate >/dev/null 2>&1
  local tenant maps=() role
  tenant="$(admin tenants create --code demo-bank --name "Demo Bank" 2>/dev/null | tail -1)"
  [[ "${tenant}" == ten_* ]] || die "the demo bank could not be created"
  for role in "${roles[@]}"; do maps+=(--map "${role}"); done
  admin roles bootstrap --tenant "${tenant}" "${maps[@]}" >/dev/null 2>&1
  echo "${tenant}" > "${state}/tenant"
  start_stack
  # The folder finished forms are written to; file drops never create a tenant's folder themselves.
  compose exec -T worker /opt/venv/bin/python -c \
    "import os; os.makedirs('/var/lib/ocricr/drop/${tenant}', exist_ok=True)"
  say "Publishing the demo form and uploading the samples, through the app itself"
  local files=(--count 0)
  if [[ ! -f "${state}/no-samples" ]]; then files=(--files /samples/first-batch); fi
  seed "${kit}/samples" "${files[@]}"
  rm -f "${state}/unfinished"
  touch "${state}/ready"
}

start_stack() {
  say "Starting (up to a few minutes)"
  local log
  log="$(mktemp)"
  if ! compose up -d --wait >"${log}" 2>&1; then
    tail -20 "${log}" >&2
    rm -f "${log}"
    compose ps -a >&2
    die "the demo did not start; logs: docker logs ${project}-api-1 (or -worker-1, -keycloak-1, ...)"
  fi
  rm -f "${log}"
}

show_status() {
  local host who
  host="$(read_state host)"
  who="demo1: does everything, from upload to export"
  if [[ -f "${state}/two-people" ]]; then
    who="operator1, operator2, senior1 and supervisor1: the important fields are checked twice"
  fi
  compose ps -a --format 'table {{.Service}}\t{{.Status}}'
  cat <<TEXT

Open       https://${host}:8443
Sign in    ${who}
           (others: supervisor2, config1, config2, sysadmin1, auditor1)
Password   $(cat "${secrets}/dev_password")   (the same for all)
Trust      ${kit}/ca.crt
           import it into the browser as an authority, or accept its warning
           once for port 8443 and once for port 8444
Samples    ${kit}/samples/live (to upload), ${kit}/samples/blank-form.pdf (to print)

Synthetic data only. Never load real customer forms.
TEXT
}

command="${1:-}"
[[ $# -eq 0 ]] || shift
case "${command}" in install|start|stop|status|results|people|add-form|reset|wipe) ;; *) usage ;; esac
[[ "$(id -u)" == 0 ]] || die "run it as root: sudo ./demo.sh ${command}"

case "${command}" in
  install)
    host="" with_docker="" no_samples=""
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --host) host="${2:-}"; [[ "${host}" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || die "--host needs a lower-case name or an IPv4 address"; shift 2 ;;
        --install-docker) with_docker=1; shift ;;
        --no-samples) no_samples=1; shift ;;
        *) usage ;;
      esac
    done
    [[ ! -f "${state}/ready" ]] || die "already installed (demo.sh status); reset or wipe it first"
    say "Checking the bundle"
    (cd "${kit}" && sha256sum --check --strict --quiet SHA256SUMS) || die "the bundle is damaged or was changed: copy it again"
    if [[ -n "${with_docker}" ]]; then install_docker; fi
    require_docker
    if [[ -n "$(volumes)" && ! -f "${state}/unfinished" ]]; then
      die "another copy of the demo has data on this server: wipe it from its own folder first"
    fi
    check_server
    mkdir -p "${state}"
    if [[ -d "${secrets}" && -n "${host}" && "${host}" != "$(read_state host)" ]]; then
      rm -rf "${secrets}"  # an unfinished install under another name: its certificates do not fit
    fi
    if [[ -n "${host}" || ! -f "${state}/host" ]]; then echo "${host:-localhost}" > "${state}/host"; fi
    rm -f "${state}/no-samples"
    if [[ -n "${no_samples}" ]]; then touch "${state}/no-samples"; fi
    load_images
    create_secrets
    setup
    say "Ready"
    show_status
    ;;
  start)
    require_installed
    start_stack
    show_status
    ;;
  stop)
    require_installed
    compose stop >/dev/null 2>&1
    say "Stopped; the data is kept"
    ;;
  status)
    require_installed
    show_status
    ;;
  results)
    require_installed
    target="${1:-${PWD}/results}"
    mkdir -p "${target}"
    if ! docker cp -q "${project}-worker-1:/var/lib/ocricr/drop/$(read_state tenant)/results/." "${target}" 2>/dev/null; then
      die "no finished forms yet"
    fi
    say "$(find "${target}" -type f | wc -l) files in ${target}"
    ;;
  people)
    require_installed
    case "${1:-}" in
      one) rm -f "${state}/two-people" ;;
      two) touch "${state}/two-people" ;;
      *) usage ;;
    esac
    start_stack
    say "Changed for forms uploaded from now on"
    show_status
    ;;
  add-form)
    require_installed
    [[ $# -eq 1 && -f "$1" ]] || usage
    added="$(mktemp -d)"
    trap 'rm -rf "${added}"' EXIT
    chmod 0755 "${added}"
    install -m 0644 "$1" "${added}/form.json"  # readable by the app image's user
    seed "${added}" --count 0
    say "Added: scans of this form are recognised from now on. A reset removes it; then add it again"
    ;;
  reset)
    require_docker
    [[ -f "${state}/host" ]] || die "not installed"
    confirm "This deletes every form, value and result in the demo." "${1:-}"
    setup
    say "Reset: the demo is as it was after the install"
    show_status
    ;;
  wipe)
    require_docker
    confirm "This deletes the demo, its data, its keys and its images from this server." "${1:-}"
    compose down --volumes --remove-orphans >/dev/null 2>&1 || true
    rm -rf "${secrets}" "${state}" "${kit}/ca.crt"
    for image in "${images[@]}"; do docker image rm "ocricr-${image}:${tag}" >/dev/null 2>&1 || true; done
    left="$(volumes; docker ps -aq --filter "label=com.docker.compose.project=${project}")"
    left+="$(docker image ls -q --filter "reference=ocricr-*:${tag}")"
    [[ -z "${left}" ]] || die "some of it could not be removed: ${left}"
    say "Wiped. What remains: this folder (${kit}), copies made with 'results', and Docker itself"
    ;;
esac
