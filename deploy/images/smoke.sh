#!/usr/bin/env bash
# Smoke test of the built images (ADR 0033):
#   deploy/images/smoke.sh ocricr-app:ci ocricr-decoder:ci
# - no shell, UID 65532, and none of the modules whose licences we don't ship (_dbm, tkinter, pip);
# - the app's entry points import and its admin CLI runs on a read-only root filesystem;
# - the decoder decodes a synthetic page and refuses a corrupt file with no network, a read-only
#   root, all capabilities dropped and a PID limit, as it runs in production (ADR 0022).
set -euo pipefail
app="$1"
decoder="$2"

for image in "$app" "$decoder"; do
  if docker run --rm --entrypoint /bin/sh "$image" -c true >/dev/null 2>&1; then
    echo "::error::$image has a shell"; exit 1
  fi
  docker run --rm --read-only --entrypoint /opt/python/bin/python3 "$image" -I -c "
import importlib.util as u, os, sys
present = [m for m in ('_dbm', '_tkinter', 'tkinter', 'pip', '_gdbm') if u.find_spec(m)]
if present or os.getuid() != 65532:
    sys.exit(f'$image: uid {os.getuid()}, present: {present}')
print('$image: uid 65532, no _dbm, tkinter or pip')
"
done

docker run --rm --read-only --tmpfs /tmp "$app" ocricr.admin.cli --help >/dev/null
docker run --rm --read-only --entrypoint /opt/venv/bin/python "$app" -I -c \
  "import ocricr.api.main, ocricr.worker.main; print('app entry points import')"

sock="$(mktemp -d)"
chmod 777 "$sock"
name="ocricr-decoder-smoke-$$"
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$sock"' EXIT
# The socket is 0660: workers reach it by sharing the decoder's group (ADR 0022). Here the
# caller's group plays the workers' part.
docker run -d --name "$name" --user "65532:$(id -g)" --network none --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 1g \
  -v "$sock:/run/ocricr/decoder" "$decoder" >/dev/null
uv run --frozen python deploy/images/smoke_decoder.py "$sock/decoder.sock"
