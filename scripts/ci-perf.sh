#!/usr/bin/env bash
# Performance regression check for a pull request (BUILD_PLAN §6.2).
# Runs the benchmark suite on the base branch and on this change, alternating, on the same machine,
# and fails if a benchmark is > 10% (and > 2 ms) slower. Usage: scripts/ci-perf.sh <base-ref>
set -euo pipefail

base_ref="$1"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${root}/perf-results"
base_dir="$(mktemp -d)/base"
mkdir -p "${out}"

git -C "${root}" worktree add --detach "${base_dir}" "${base_ref}" >/dev/null
trap 'git -C "${root}" worktree remove --force "${base_dir}" >/dev/null 2>&1 || true' EXIT

if [[ ! -d "${base_dir}/tools/perfbench" ]]; then
  echo "Base ${base_ref} has no benchmark suite yet; recording this change's numbers only."
  (cd "${root}" && uv run --frozen perfbench run --out "${out}/head-1.json")
  exit 0
fi

(cd "${base_dir}" && uv sync --locked --all-groups --quiet)
base_args=() head_args=()
for round in 1 2; do
  (cd "${base_dir}" && uv run --frozen perfbench run --out "${out}/base-${round}.json")
  (cd "${root}" && uv run --frozen perfbench run --out "${out}/head-${round}.json")
  base_args+=(--base "${out}/base-${round}.json")
  head_args+=(--head "${out}/head-${round}.json")
done
cd "${root}" && uv run --frozen perfbench compare "${base_args[@]}" "${head_args[@]}"
