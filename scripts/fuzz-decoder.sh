#!/usr/bin/env bash
# Fuzz the intake decoder in bounded sessions (ADR 0022). Development and CI only.
#
# atheris' own bookkeeping grows by about 40-100 KB per input, faster as the corpus gains PDFs (the
# decoder itself does not leak: memory stays flat over 30,000 mutated decodes without atheris), so
# instead of one long run we run many short ones that share a corpus. A single allocation over 1 GB
# (-malloc_limit_mb) is still caught, because that would be a real problem in the decoder.
# Any crash, hang or unexpected exception fails the script and leaves the reproducer in the
# working directory.
#
#   scripts/fuzz-decoder.sh [sessions] [runs per session]
set -euo pipefail

sessions="${1:-18}"
runs="${2:-10000}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
corpus="${FUZZ_CORPUS:-${root}/.tools/fuzz-corpus/decoder}"
mkdir -p "${corpus}"

for session in $(seq 1 "${sessions}"); do
  echo "fuzz session ${session}/${sessions} (${runs} runs)"
  set +e
  uv run --project "${root}" --frozen python "${root}/tools/fuzz/fuzz_decoder.py" "${corpus}" \
    -runs="${runs}" -timeout=20 -rss_limit_mb=3072 -malloc_limit_mb=1024 \
    -print_final_stats=1 > "${corpus}.log" 2>&1
  status=$?
  set -e
  grep -E "^Done|stat::number_of_executed_units|ERROR: libFuzzer|SUMMARY|Traceback" "${corpus}.log" || true
  if [[ "${status}" != "0" ]]; then
    echo "fuzzing failed in session ${session} (exit ${status}); reproducer files are in $(pwd)" >&2
    exit "${status}"
  fi
done
echo "fuzzing passed: ${sessions} sessions of ${runs} runs"
