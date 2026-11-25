#!/usr/bin/env bash
# Install pinned, checksum-verified scanner binaries into .tools/bin (Linux x86-64).
# Used by CI and available to developers. Bump a version only together with its SHA-256,
# taken from the release's published checksum file, and record it in docs/licenses.md.
set -euo pipefail

GITLEAKS_VERSION="8.30.1"
GITLEAKS_SHA256="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
OSV_SCANNER_VERSION="2.7.1"
OSV_SCANNER_SHA256="fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bin="${root}/.tools/bin"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT
mkdir -p "${bin}"

if [[ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]]; then
  echo "install-ci-tools.sh supports Linux x86-64 only" >&2
  exit 1
fi

fetch() {  # url sha256 dest
  curl --fail --silent --show-error --location --retry 3 --output "$3" "$1"
  echo "$2  $3" | sha256sum --check --quiet -
}

if [[ ! -x "${bin}/gitleaks" ]] || ! "${bin}/gitleaks" version | grep -q "${GITLEAKS_VERSION}"; then
  fetch "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
    "${GITLEAKS_SHA256}" "${tmp}/gitleaks.tar.gz"
  tar -xzf "${tmp}/gitleaks.tar.gz" -C "${tmp}" gitleaks
  install -m 0755 "${tmp}/gitleaks" "${bin}/gitleaks"
fi

if [[ ! -x "${bin}/osv-scanner" ]] || ! "${bin}/osv-scanner" --version | grep -q "${OSV_SCANNER_VERSION}"; then
  fetch "https://github.com/google/osv-scanner/releases/download/v${OSV_SCANNER_VERSION}/osv-scanner_linux_amd64" \
    "${OSV_SCANNER_SHA256}" "${tmp}/osv-scanner"
  install -m 0755 "${tmp}/osv-scanner" "${bin}/osv-scanner"
fi

echo "Installed into ${bin}:"
"${bin}/gitleaks" version
"${bin}/osv-scanner" --version | sed -n 1p  # not head: SIGPIPE under pipefail (exit 141)
