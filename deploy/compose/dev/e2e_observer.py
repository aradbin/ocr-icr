"""The end-to-end test's observer (step 19d-2): a webhook receiver and a window on the drop folders.

Runs in the app image on the development stack only (``e2e.yaml``), as UID 65532, over TLS with a
certificate from the internal CA:

- ``POST /hook``: a webhook receiver. It records each delivery's headers and body, unverified, and
  answers 200. The test checks the HMAC signature itself, with the secret the maker picked up.
- ``GET /deliveries``: what was received, as JSON (bodies base64).
- ``GET /drop/<folder>``: the files a file-drop destination wrote under
  ``<drop_root>/<tenant>/<folder>``, as JSON ``{name: base64 content}``. Only the e2e folders are
  served, and only to read.

On start it creates the e2e drop folders, as an installation creates its destinations' folders.
Synthetic data only: it never runs beside real forms.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import ssl
import threading
from pathlib import Path
from typing import Any

FOLDERS = ("e2e-json", "e2e-csv")
DROP = Path(os.environ.get("OCRICR_EXPORT__DROP_ROOT", "/var/lib/ocricr/drop"))
TENANT = os.environ["OCRICR_DEV_TENANT"]
KEPT_HEADERS = (
    "Content-Type",
    "Idempotency-Key",
    "X-Ocricr-Delivery",
    "X-Ocricr-Document",
    "X-Ocricr-Content-Sha256",
    "X-Ocricr-Signature",
)
received: list[dict[str, Any]] = []
lock = threading.Lock()


class Observer(http.server.BaseHTTPRequestHandler):
    def _reply(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != "/hook":
            self._reply(404, {"error": "not_found"})
            return
        length = min(int(self.headers.get("Content-Length") or 0), 10 * 1024 * 1024)
        body = self.rfile.read(length)
        record = {
            "headers": {h: self.headers.get(h) for h in KEPT_HEADERS},
            "body": base64.b64encode(body).decode(),
        }
        with lock:
            received.append(record)
        self._reply(200, {"received": True})

    def do_GET(self) -> None:
        if self.path == "/deliveries":
            with lock:
                self._reply(200, list(received))
            return
        folder = self.path.removeprefix("/drop/")
        if folder not in FOLDERS:
            self._reply(404, {"error": "not_found"})
            return
        root = DROP / TENANT / folder
        files = {
            str(p.relative_to(root)): base64.b64encode(p.read_bytes()).decode()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }
        self._reply(200, files)

    def log_message(self, format: str, *args: Any) -> None:
        return  # bodies may hold (synthetic) values: nothing is logged


def main() -> None:
    for folder in FOLDERS:
        (DROP / TENANT / folder).mkdir(parents=True, exist_ok=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain("/run/secrets/webhook.crt", "/run/secrets/webhook.key")
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 8446), Observer)  # noqa: S104 - in its container
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
