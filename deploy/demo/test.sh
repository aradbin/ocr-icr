#!/usr/bin/env bash
# Test of the demo kit (docs/plans/demo.md item 6): the bundle on a clean Ubuntu 24.04 machine with
# no network at all. The machine is a privileged container (--network none) with its own Docker
# daemon, installed from the bundle; nothing is shared with the host but the bundle file.
#
#   deploy/demo/test.sh BUNDLE.tar             # install, restart, stop, start, reset, wipe
#   deploy/demo/test.sh BUNDLE.tar --browser   # the whole flow in a browser, by IP address
#
# BUNDLE.tar comes from build.sh --with-docker. Needs root (sudo) and docker; --browser also needs
# what deploy/compose/e2e-test.sh needs. The two can run at the same time.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "${here}/../.." && pwd)"
bundle="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
mode="${2:-}"
machine="ocricr-demo-test-$$"
work="$(mktemp -d)"
address=10.77.0.5

as_root() { if [[ "$(id -u)" == 0 ]]; then "$@"; else sudo "$@"; fi; }
on() { docker exec -w /opt/demo "${machine}" "$@"; }
psql() { on docker exec -u postgres ocricr-demo-postgres-1 psql -d ocricr -Atc "$1"; }
cleanup() {
  docker rm -fv "${machine}" >/dev/null 2>&1 || true
  as_root rm -rf "${work}"
}
fail() {
  echo "::error::demo kit test: $*"
  on docker ps -a || true
  for service in api worker keycloak web; do
    on docker logs --tail 20 "ocricr-demo-${service}-1" 2>&1 | sed "s/^/${service}: /" || true
  done
  exit 1
}
trap cleanup EXIT

start_docker() {  # the machine has no systemd
  docker exec -d "${machine}" sh -c 'dockerd >>/var/log/dockerd.log 2>&1'
  for _ in $(seq 60); do on docker info >/dev/null 2>&1 && return; sleep 0.5; done
  fail "the machine's Docker did not start: $(on tail -5 /var/log/dockerd.log)"
}
wait_for() {  # SECONDS WHAT COMMAND...
  local deadline=$((SECONDS + $1)) what="$2"
  shift 2
  until "$@" >/dev/null 2>&1; do ((SECONDS < deadline)) || fail "timed out: ${what}"; sleep 1; done
}
app_answers() {  # through nginx, the API and the database, verified against the kit's CA
  [[ "$(on curl -sS --cacert ca.crt -o /dev/null -w '%{http_code}' "https://${1:-localhost}:8443/readyz")" == 200 ]]
}
keycloak_status() { on curl -sS --cacert ca.crt -o /dev/null -w '%{http_code}' "https://keycloak.localhost:8444/$1"; }
in_review() { [[ "$(psql "select count(*) from pipeline_documents where state = 'in_review'")" == "$1" ]]; }

# shellcheck disable=SC2086
docker build -q ${OCRICR_TEST_BUILD_FLAGS:-} -t ocricr-demo-machine -f "${here}/test.Dockerfile" "${here}" >/dev/null
docker run -d --name "${machine}" --privileged --network none --cgroupns private \
  -v /var/lib/docker -v /opt -v "${bundle}:/media/bundle.tar:ro" ocricr-demo-machine >/dev/null
docker exec "${machine}" sh -c 'mkdir /opt/demo && tar -C /opt/demo --strip-components=1 -xf /media/bundle.tar'
[[ -z "$(docker exec "${machine}" sh -c 'command -v docker')" ]] || fail "the machine already has Docker"
[[ "$(docker exec "${machine}" sh -c 'ls /sys/class/net')" == lo ]] || fail "the machine has a network"

# A changed file is refused before anything happens.
on sh -c 'cp compose/compose.yaml /tmp/ && echo "# changed" >> compose/compose.yaml'
refused="$(on ./demo.sh install 2>&1 || true)"
[[ "${refused}" == *"the bundle is damaged or was changed"* ]] || fail "a changed bundle was accepted"
on cp /tmp/compose.yaml compose/compose.yaml

# Docker from the bundle. Without systemd the installer stops there and says why.
stopped="$(on ./demo.sh install --install-docker 2>&1 || true)"
[[ "${stopped}" == *"Docker is not running"* ]] || fail "installing Docker: ${stopped}"
start_docker

if [[ "${mode}" == --browser ]]; then
  # Other computers reach the demo by the server's address. The browser runs outside the machine's
  # filesystem but inside its network, where this address is all there is.
  docker exec "${machine}" sh -c "ip link add lan0 type bridge && ip addr add ${address}/24 dev lan0 && ip link set lan0 up"
  on ./demo.sh install --host "${address}" --no-samples || fail "install"
  on ./demo.sh people two >/dev/null || fail "a second person"
  app_answers "${address}" || fail "the app does not answer on ${address}"
  (cd "${root}" && uv run --frozen python deploy/compose/dev/e2e_batch.py "${work}/batch")
  on cat compose/secrets/dev_password > "${work}/password"
  pid="$(docker inspect --format '{{.State.Pid}}' "${machine}")"
  browser() (  # [NAME=VALUE...]
    export PATH="${root}/.tools/node/bin:${PATH}"
    cd "${root}/frontend"
    pnpm install --frozen-lockfile --silent
    as_root nsenter -t "${pid}" -n env -u HTTPS_PROXY -u https_proxy PATH="${PATH}" HOME="${HOME}" \
      OCRICR_E2E_DEMO=1 OCRICR_E2E_APP="https://${address}:8443" OCRICR_E2E_BATCH="${work}/batch" \
      OCRICR_E2E_PASSWORD_FILE="${work}/password" OCRICR_E2E_CHROMIUM="${OCRICR_E2E_CHROMIUM:-}" "$@" \
      pnpm exec playwright test
  )
  browser || fail "the browser test"
  # The result comes out: one JSON and one CSV file, with the value two people disagreed on.
  exported() { on ./demo.sh results /tmp/results && [[ "$(on find /tmp/results -type f | wc -l)" == 2 ]]; }
  wait_for 120 "the finished form's files" exported
  nid="$(uv run --frozen --project "${root}" python -c \
    'import json, sys; print(json.load(open(sys.argv[1]))["nid_number"]["text"])' "${work}/batch/keying.json")"
  for kind in json csv; do
    on sh -c "grep -rqF '${nid}' /tmp/results/${kind}" || fail "the ${kind} file lacks the adjudicated value"
  done
  # The way the demo is installed: one account does it all.
  on ./demo.sh people one >/dev/null || fail "back to one person"
  browser OCRICR_E2E_ONE_PERSON=1 || fail "the browser test with one account"
  echo "demo kit browser test passed: offline install by IP address, upload to exported files"
  exit 0
fi

on ./demo.sh install || fail "install"
app_answers || fail "the app does not answer"
wait_for 120 "six sample forms in review" in_review 6
[[ "$(psql "select count(*) from core_jobs where state = 'dead'")" == 0 ]] || fail "dead jobs"
listening="$(on docker ps --format '{{.Ports}}' | grep -oE '[0-9.:\[]+\]?:844[34]->' | sort -u | tr '\n' ' ')"
[[ "${listening}" == "127.0.0.1:8443-> 127.0.0.1:8444-> " ]] || fail "open beyond this computer: ${listening}"
[[ "$(keycloak_status realms/ocricr/.well-known/openid-configuration)" == 200 ]] || fail "no sign-in server"
for page in admin/ admin/master/console/ admin/realms realms/ocricr/account/; do
  [[ "$(keycloak_status "${page}")" == 404 ]] || fail "Keycloak answers on /${page}"
done
[[ -z "$(on sh -c 'ls compose/secrets/ca.key 2>/dev/null')" ]] || fail "the CA key was kept"
[[ "$(on ./demo.sh install 2>&1 || true)" == *"already installed"* ]] || fail "a second install was accepted"

# The machine restarts: the demo comes back by itself, with its data.
on pkill -x dockerd
wait_for 60 "Docker stopping" sh -c "! docker exec ${machine} pgrep -x dockerd"
start_docker
wait_for 180 "the app after a restart" app_answers
in_review 6 || fail "forms lost in the restart"

on ./demo.sh stop
! app_answers 2>/dev/null || fail "still answering after stop"
on ./demo.sh start >/dev/null || fail "start"
app_answers || fail "the app does not answer after stop and start"
in_review 6 || fail "forms lost in stop and start"

# Reset needs a yes, then deletes what people did and loads the samples again.
before="$(psql "select min(id::text) from pipeline_documents")"
! on ./demo.sh reset </dev/null >/dev/null 2>&1 || fail "reset without a yes"
[[ "$(psql "select min(id::text) from pipeline_documents")" == "${before}" ]] || fail "changed without a yes"
on ./demo.sh reset --yes >/dev/null || fail "reset"
wait_for 120 "six sample forms after the reset" in_review 6
[[ "$(psql "select min(id::text) from pipeline_documents")" != "${before}" ]] || fail "reset kept old forms"

# Another form is published into the running demo, which keeps its data.
on sh -c 'sed "s/demo_bank.aof_individual/other_bank.aof/" samples/form.json > /tmp/other.json'
on ./demo.sh add-form /tmp/other.json || fail "adding a form"
[[ "$(psql "select count(distinct form_id) from admin_form_definitions where status = 'published'")" == 2 ]] || fail "the added form is not published"
in_review 6 || fail "forms lost when adding a form"

on ./demo.sh wipe --yes || fail "wipe"
left="$(on sh -c 'docker ps -aq; docker volume ls -q; docker image ls -q; ls -d compose/secrets .state ca.crt 2>/dev/null' || true)"
[[ -z "${left}" ]] || fail "left after the wipe: ${left}"
echo "demo kit test passed: offline install on a clean machine, restart, stop, start, reset, added form and wipe"
