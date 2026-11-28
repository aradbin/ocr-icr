#!/usr/bin/env bash
# Install pinned, checksum-verified Node.js and pnpm into .tools/node (Linux x86-64), for building
# and testing the frontend (ADR 0031). Node is a build-time tool only: the product ships static
# files. Used by CI and available to developers:
#
#   ./scripts/install-node.sh && export PATH="$PWD/.tools/node/bin:$PATH"
#
# Bump a version only together with its SHA-256 (Node: the release's SHASUMS256.txt; pnpm: the
# registry tarball of @pnpm/exe.linux-x64, cross-checked with its published sha512 integrity), and record it in
# docs/licenses.md. Pick releases at least two weeks old.
set -euo pipefail

NODE_VERSION="26.13.1" # LTS "Lithium", released 2026-11-10
NODE_SHA256="5c063e46bab0fbc1c17cc445d7ff129cbdcd0471be6ed83b6ab864f8143bc864"
PNPM_VERSION="12.20.0" # released 2026-11-12
# The native pnpm executable for Linux x86-64 (@pnpm/exe.linux-x64): the `pnpm` package itself is
# only a wrapper that would download this binary unverified on first use.
PNPM_SHA256="5077f74396f37caacf24e929cd83bc80a3dd68f5fd37eccd86a83a7fe5236c64"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
dest="${root}/.tools/node"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

if [[ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]]; then
  echo "install-node.sh supports Linux x86-64 only" >&2
  exit 1
fi

fetch() {  # url sha256 dest
  curl --fail --silent --show-error --location --retry 3 --output "$3" "$1"
  echo "$2  $3" | sha256sum --check --quiet -
}

if [[ ! -x "${dest}/bin/node" ]] || [[ "$("${dest}/bin/node" --version)" != "v${NODE_VERSION}" ]]; then
  fetch "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
    "${NODE_SHA256}" "${tmp}/node.tar.xz"
  rm -rf "${dest}"
  mkdir -p "${dest}"
  tar -xJf "${tmp}/node.tar.xz" -C "${dest}" --strip-components=1
fi

if [[ ! -x "${dest}/bin/pnpm" ]] || [[ "$("${dest}/bin/pnpm" --version)" != "${PNPM_VERSION}" ]]; then
  fetch "https://registry.npmjs.org/@pnpm/exe.linux-x64/-/exe.linux-x64-${PNPM_VERSION}.tgz" \
    "${PNPM_SHA256}" "${tmp}/pnpm.tgz"
  tar -xzf "${tmp}/pnpm.tgz" -C "${tmp}" package/pnpm
  install -m 0755 "${tmp}/package/pnpm" "${dest}/bin/pnpm"
fi

echo "Installed into ${dest}/bin:"
"${dest}/bin/node" --version
"${dest}/bin/pnpm" --version
