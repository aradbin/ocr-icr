#!/usr/bin/env bash
# Start a throwaway single-node SeaweedFS S3 server for the storage tests (ADR 0004).
# Downloads a pinned, checksum-verified binary into .tools/bin. Test-only credentials, no TLS:
# never use this for real data. Prints the environment variables the tests read.
#
#   eval "$(scripts/start-test-s3.sh)"   # then: uv run pytest backend/tests
set -euo pipefail

SEAWEEDFS_VERSION="4.55"
# SHA-256 of linux_amd64.tar.gz; its MD5 matches the release's published .md5 file (2026-11-24).
SEAWEEDFS_SHA256="f156c609eeaf9e5fcfeea33fd70411222005f83760aa95893c9d58eff006b45c"
PORT="${OCRICR_TEST_S3_PORT:-8333}"
ACCESS="ocricr-test-access"
SECRET="ocricr-test-secret-not-real"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bin="${root}/.tools/bin"
data="${root}/.tools/seaweedfs-data"
mkdir -p "${bin}"

if [[ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]]; then
  echo "start-test-s3.sh supports Linux x86-64 only" >&2
  exit 1
fi

if [[ ! -x "${bin}/weed" ]] || ! "${bin}/weed" version 2>/dev/null | grep -q " ${SEAWEEDFS_VERSION} "; then
  tmp="$(mktemp -d)"
  trap 'rm -rf "${tmp}"' EXIT
  curl --fail --silent --show-error --location --retry 3 --output "${tmp}/weed.tgz" \
    "https://github.com/seaweedfs/seaweedfs/releases/download/${SEAWEEDFS_VERSION}/linux_amd64.tar.gz"
  echo "${SEAWEEDFS_SHA256}  ${tmp}/weed.tgz" | sha256sum --check --quiet - >&2
  tar -xzf "${tmp}/weed.tgz" -C "${tmp}" weed
  install -m 0755 "${tmp}/weed" "${bin}/weed"
fi

print_env() {
  echo "export OCRICR_TEST_S3=http://127.0.0.1:${PORT}"
  echo "export OCRICR_TEST_S3_ACCESS_KEY=${ACCESS}"
  echo "export OCRICR_TEST_S3_SECRET_KEY=${SECRET}"
}

is_up() {
  local code
  code="$(curl --silent --output /dev/null --write-out '%{http_code}' "http://127.0.0.1:${PORT}/" || true)"
  [[ "${code}" =~ ^(200|400|403)$ ]]
}

# Reuse a server that is already running: never wipe the data directory from under it.
if is_up; then
  print_env
  exit 0
fi

rm -rf "${data}" && mkdir -p "${data}"
cat > "${data}/s3.json" <<JSON
{"identities": [{"name": "test", "credentials": [{"accessKey": "${ACCESS}", "secretKey": "${SECRET}"}],
  "actions": ["Admin", "Read", "Write", "List", "Tagging"]}]}
JSON
nohup "${bin}/weed" server -dir="${data}" -ip=127.0.0.1 -master.volumeSizeLimitMB=64 \
  -volume.max=200 -filer -s3 -s3.port="${PORT}" -s3.config="${data}/s3.json" \
  > "${data}/weed.log" 2>&1 &

for _ in $(seq 1 60); do
  if is_up; then
    print_env
    exit 0
  fi
  sleep 1
done
echo "SeaweedFS did not start; see ${data}/weed.log" >&2
exit 1
