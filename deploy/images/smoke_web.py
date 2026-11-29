"""Smoke test of the web image (ADR 0033): nginx with the SPA, TLS, headers and the API proxy.

uv run python deploy/images/smoke_web.py ocricr-web:ci

Runs the image as production does (read-only root, tmpfs /tmp, all capabilities dropped, a
throwaway TLS certificate) with a stub API on the host, and checks:

- no shell, UID 65532;
- TLS 1.2 or later, with the certificate it was given;
- the SPA: index.html with the strict CSP and security headers, client routes falling back to
  index.html, hashed assets cached as immutable;
- /api/ proxied to the API with X-Forwarded-Proto https and the API's own headers kept, and
  HSTS added; uploads and form bundles streamed through, other bodies capped at 1 MB.
"""

from __future__ import annotations

import http.client
import http.server
import ipaddress
import json
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[2]
PORT = 18443
API_PORT = 8000


def expected_csp() -> str:
    conf = (ROOT / "deploy" / "web" / "security-headers.conf").read_text(encoding="utf-8")
    found = re.search(r'add_header Content-Security-Policy "([^"]+)" always;', conf)
    assert found is not None
    return found.group(1)


def certificates(directory: Path) -> Path:
    """A throwaway CA, and certificates for localhost (nginx) and ``api`` (the stub API nginx
    verifies, as in the stack); returns the CA certificate."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "smoke-test-ca")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    for stem, names in (("tls", ["localhost", "127.0.0.1"]), ("api", ["api"])):
        key = ec.generate_private_key(ec.SECP256R1())
        alt: list[x509.GeneralName] = [
            x509.IPAddress(ipaddress.ip_address(n)) if n[0].isdigit() else x509.DNSName(n)
            for n in names
        ]
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        (directory / f"{stem}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (directory / f"{stem}.key").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        (directory / f"{stem}.key").chmod(0o644)  # read by UID 65532 in the container
    (directory / "ca.crt").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return directory / "ca.crt"


class StubApi(http.server.BaseHTTPRequestHandler):
    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        reply = json.dumps(
            {
                "path": self.path,
                "proto": self.headers.get("X-Forwarded-Proto"),
                "forwarded_for": self.headers.get("X-Forwarded-For"),
                "body_bytes": len(body),
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    do_GET = _answer  # noqa: N815 - http.server's names
    do_POST = _answer  # noqa: N815

    def log_message(self, format: str, *args: Any) -> None:
        return


def get(
    context: ssl.SSLContext, path: str, method: str = "GET", body: bytes | None = None
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPSConnection("localhost", PORT, context=context, timeout=10)
    try:
        connection.request(method, path, body=body)
        response = connection.getresponse()
        headers = {k.lower(): v for k, v in response.getheaders()}
        return response.status, headers, response.read()
    finally:
        connection.close()


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"web smoke test failed: {message}")


def main(image: str) -> int:
    if (
        subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "/bin/sh", image, "-c", "true"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    ):
        raise SystemExit(f"{image} has a shell")
    with tempfile.TemporaryDirectory() as tmp:
        secrets = Path(tmp)
        secrets.chmod(0o755)
        ca = certificates(secrets)
        # The stub API speaks TLS as the real one does in the stack (internal TLS).
        server = http.server.ThreadingHTTPServer(("0.0.0.0", API_PORT), StubApi)  # noqa: S104
        api_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        api_tls.load_cert_chain(str(secrets / "api.crt"), str(secrets / "api.key"))
        server.socket = api_tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        name = f"ocricr-web-smoke-{int(time.time())}"
        subprocess.run(
            [
                "docker", "run", "-d", "--name", name, "--read-only", "--tmpfs", "/tmp",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--add-host", "api:host-gateway", "-p", f"127.0.0.1:{PORT}:8443",
                "-v", f"{secrets}/tls.crt:/run/secrets/tls.crt:ro",
                "-v", f"{secrets}/tls.key:/run/secrets/tls.key:ro",
                "-v", f"{secrets}/ca.crt:/run/secrets/ca.crt:ro",
                image,
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
        try:
            return run_checks(image, name, ssl.create_default_context(cafile=str(ca)))
        finally:
            logs = subprocess.run(["docker", "logs", name], capture_output=True, check=False)
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
            server.shutdown()
            if logs.stderr.strip():
                sys.stderr.write(logs.stderr.decode(errors="replace")[-2000:])


def run_checks(image: str, name: str, context: ssl.SSLContext) -> int:
    deadline = time.monotonic() + 30
    while True:
        try:
            status, _, _ = get(context, "/nginx-health")
            break
        except OSError:
            if time.monotonic() > deadline:
                raise SystemExit("nginx did not come up") from None
            time.sleep(0.3)
    check(status == 200, "health")
    user = subprocess.run(
        ["docker", "inspect", "--format", "{{.Config.User}}", name],
        capture_output=True,
        check=True,
        text=True,
    ).stdout.strip()
    check(user == "65532:65532", f"runs as {user!r}")

    with socket_tls(context) as version:
        check(version in ("TLSv1.2", "TLSv1.3"), f"negotiated {version}")

    csp = expected_csp()
    status, headers, body = get(context, "/")
    check(status == 200 and b'<div id="root">' in body, "index.html")
    check(headers.get("content-security-policy") == csp, "CSP on index.html")
    for header, value in (
        ("x-content-type-options", "nosniff"),
        ("x-frame-options", "DENY"),
        ("referrer-policy", "no-referrer"),
        ("strict-transport-security", "max-age=31536000"),
        ("cache-control", "no-cache"),
    ):
        check(headers.get(header) == value, f"{header}: {headers.get(header)}")
    check("server" not in headers or "/" not in headers["server"], "server version hidden")

    status, headers, route = get(context, "/supervision/documents/doc_x")
    check(status == 200 and route == body, "client routes fall back to index.html")
    asset = re.search(rb'src="(/assets/[^"]+\.js)"', body)
    check(asset is not None, "an asset in index.html")
    assert asset is not None
    status, headers, _ = get(context, asset.group(1).decode())
    check(status == 200, "asset served")
    check("immutable" in headers.get("cache-control", ""), "assets cached as immutable")
    check(headers.get("content-security-policy") == csp, "CSP on assets")
    status, _, _ = get(context, "/assets/missing.js")
    check(status == 404, "missing assets are 404, not index.html")

    status, headers, reply = get(context, "/api/v1/ping?x=1")
    data = json.loads(reply)
    check(status == 200 and data["path"] == "/api/v1/ping?x=1", f"proxied: {data}")
    check(data["proto"] == "https", "X-Forwarded-Proto https")
    check(headers.get("cache-control") == "no-store", "the API's own headers are kept")
    check(headers.get("strict-transport-security") == "max-age=31536000", "HSTS on the API")
    check("content-security-policy" not in headers, "the SPA's CSP is not added to the API")
    status, _, reply = get(context, "/api/v1/batches/bat_x/files", "POST", b"x" * 2_000_000)
    check(json.loads(reply)["body_bytes"] == 2_000_000, "uploaded files stream through")
    status, _, reply = get(context, "/api/v1/forms", "POST", b"x" * 2_000_000)
    check(json.loads(reply)["body_bytes"] == 2_000_000, "form bundles pass through")
    status, _, _ = get(context, "/api/v1/change-requests/x", "POST", b"x" * 2_000_000)
    check(status == 413, f"a large body elsewhere is refused (got {status})")
    sys.stdout.write(f"{image}: TLS, headers, SPA fallback, assets and API proxy as expected\n")
    return 0


class socket_tls:  # noqa: N801 - a context manager used like a function
    """Opens a TLS connection and yields the negotiated protocol version."""

    def __init__(self, context: ssl.SSLContext) -> None:
        self.context = context

    def __enter__(self) -> str:
        import socket

        raw = socket.create_connection(("localhost", PORT), timeout=10)
        self.sock = self.context.wrap_socket(raw, server_hostname="localhost")
        return self.sock.version() or ""

    def __exit__(self, *_: object) -> None:
        self.sock.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
