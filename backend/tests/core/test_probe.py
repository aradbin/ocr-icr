"""The container health probe (ocricr.core.probe)."""

from __future__ import annotations

import http.server
import ssl
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from ocricr.core.probe import main, probe


def _issue(directory: Path, stem: str) -> None:
    """A CA and a leaf for ``api`` signed by it, as the stack's init_secrets issues them."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"{stem}-ca")])
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api")]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("api")]), critical=False)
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


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200 if self.path == "/readyz" else 503)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


def _serve(tls: ssl.SSLContext | None) -> Iterator[int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def certs(tmp_path: Path) -> Path:
    _issue(tmp_path, "api")
    _issue(tmp_path, "other")
    return tmp_path


@pytest.fixture
def https_port(certs: Path) -> Iterator[int]:
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(str(certs / "api.crt"), str(certs / "api.key"))
    yield from _serve(tls)


@pytest.fixture
def http_port() -> Iterator[int]:
    yield from _serve(None)


def test_https_with_the_pinned_certificate(certs: Path, https_port: int) -> None:
    assert probe(f"https://127.0.0.1:{https_port}/readyz", certs / "api.crt", 3.0)
    assert main([f"https://127.0.0.1:{https_port}/readyz", "--pin", str(certs / "api.crt")]) == 0


def test_https_refuses_another_certificate(certs: Path, https_port: int) -> None:
    assert not probe(f"https://127.0.0.1:{https_port}/readyz", certs / "other.crt", 3.0)


def test_not_200_fails(certs: Path, https_port: int, http_port: int) -> None:
    assert not probe(f"https://127.0.0.1:{https_port}/other", certs / "api.crt", 3.0)
    assert main([f"http://127.0.0.1:{http_port}/other"]) == 1
    assert main([f"http://localhost:{http_port}/readyz"]) == 0


def test_nothing_listening_fails(http_port: int) -> None:
    assert not probe("http://127.0.0.1:1/readyz", None, 1.0)


@pytest.mark.parametrize(
    "url",
    ["http://10.0.0.1/readyz", "http://api:8000/readyz", "ftp://127.0.0.1/", "https://[::1]/"],
)
def test_refuses_other_urls(url: str) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([url])
    assert exit_.value.code == 2
