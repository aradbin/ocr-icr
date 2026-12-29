"""Create the secrets of a single-server (Tier S) stack (Phase 1 plan §5.17; ADR 0033).

    uv run python deploy/compose/init_secrets.py deploy/compose/secrets [--web-host ocr.bank.local]

Writes, once (existing files are kept):

- ``kek``: the key-encryption key, 32 random bytes in base64 (ADR 0021);
- ``db_superuser_password``, ``db_migrator_password``, ``db_app_password``;
- an **internal CA** (``ca.crt``, ``ca.key``) and certificates it signs for ``postgres``, ``api``
  and ``web`` (``*.crt`` and ``*.key``).

With ``--dev`` (the development stack, ``dev.yaml``; never an installation), also:

- certificates for ``keycloak.localhost``, ``seaweedfs`` and the e2e observer (``webhook``);
- ``oidc_client_secret``, the app's client secret at the development Keycloak;
- ``dev_password``, the one password of the synthetic development users;
- ``s3_access_key``, ``s3_secret_key`` and ``s3.json`` (SeaweedFS identities);
- ``realm.json``, ``deploy/compose/dev/realm.json`` with the client secret and password filled in.

With ``--demo`` (the demo kit, ``deploy/demo``; synthetic data only), only the Keycloak part of
that: its certificate, ``oidc_client_secret``, ``dev_password`` and ``realm.json``. ``--web-origin`` and
``--keycloak-host`` say where browsers reach the app and Keycloak. The CA key is deleted once the
certificates are issued: people trust this CA in their browsers.

The internal CA is for a development or evaluation stack. In a bank, replace ``web.crt`` and
``web.key`` with a certificate from the bank's CA, keep the internal CA for service-to-service
TLS or replace it too, and keep ``ca.key`` offline once the certificates are issued. Files are
written with mode 0600 (directory 0700); the stack runs as UID 65532 (and PostgreSQL as 999),
so ``stack.sh`` hands them over before starting.
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

VALIDITY = timedelta(days=397)
REALM_TEMPLATE = Path(__file__).resolve().parent / "dev" / "realm.json"


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def _key_usage(*, ca: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not ca,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=ca,
        crl_sign=ca,
        encipher_only=False,
        decipher_only=False,
    )


def _ca(directory: Path) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    cert_path, key_path = directory / "ca.crt", directory / "ca.key"
    if cert_path.exists():
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise SystemExit("ca.key is not an EC private key")
        return cert, key
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ocricr internal CA")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + VALIDITY * 3)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(ca=True), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    _write(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    _write(key_path, _pem_key(key))
    return cert, key


def _leaf(
    directory: Path,
    stem: str,
    names: list[str],
    ca: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
) -> None:
    if (directory / f"{stem}.crt").exists():
        return
    ca_cert, ca_key = ca
    key = ec.generate_private_key(ec.SECP256R1())
    alt: list[x509.GeneralName] = []
    for name in names:
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alt.append(x509.DNSName(name))
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + VALIDITY)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(ca=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _write(directory / f"{stem}.crt", cert.public_bytes(serialization.Encoding.PEM))
    _write(directory / f"{stem}.key", _pem_key(key))


def _token(path: Path) -> str:
    if not path.exists():
        _write(path, secrets.token_urlsafe(32).encode() + b"\n")
    return path.read_text(encoding="ascii").strip()


def _realm(directory: Path, *, origin: str, title: str) -> None:
    """The realm with synthetic users; the template in git holds no credentials."""
    client_secret = _token(directory / "oidc_client_secret")
    password = _token(directory / "dev_password")
    if (directory / "realm.json").exists():
        return
    realm = REALM_TEMPLATE.read_text(encoding="utf-8")
    values = {
        "@CLIENT_SECRET@": client_secret,
        "@PASSWORD@": password,
        "https://localhost:8443/": f"{origin}/",
        "OCR/ICR development (synthetic users only)": title,
    }
    for placeholder, value in values.items():
        if placeholder not in realm:
            raise SystemExit(f"{placeholder} missing from {REALM_TEMPLATE}")
        realm = realm.replace(placeholder, value)
    json.loads(realm)
    _write(directory / "realm.json", realm.encode())


def _s3(directory: Path) -> None:
    """The development object store's identities."""
    access, secret = _token(directory / "s3_access_key"), _token(directory / "s3_secret_key")
    if not (directory / "s3.json").exists():
        identities = {
            "identities": [
                {
                    "name": "ocricr",
                    "credentials": [{"accessKey": access, "secretKey": secret}],
                    "actions": ["Read", "Write", "List", "Tagging"],
                }
            ]
        }
        _write(directory / "s3.json", json.dumps(identities).encode())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--web-host", action="append", default=[], help="names the web certificate covers"
    )
    parser.add_argument("--dev", action="store_true", help="also the development stack's secrets")
    parser.add_argument("--demo", action="store_true", help="also the demo kit's secrets")
    parser.add_argument("--web-origin", default="https://localhost:8443", help="the app's address")
    parser.add_argument("--keycloak-host", default="keycloak.localhost", help="Keycloak's host")
    args = parser.parse_args(argv)
    directory: Path = args.directory
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (directory / "kek").exists():
        _write(directory / "kek", base64.b64encode(secrets.token_bytes(32)) + b"\n")
    for name in ("db_superuser_password", "db_migrator_password", "db_app_password"):
        if not (directory / name).exists():
            _write(directory / name, secrets.token_urlsafe(32).encode() + b"\n")
    leaves = {
        "postgres": ["postgres"],
        "api": ["api"],
        "web": [*(args.web_host or []), "localhost", "127.0.0.1"],
    }
    if args.dev or args.demo:
        leaves["keycloak"] = [args.keycloak_host]
    if args.dev:
        leaves |= {
            "seaweedfs": ["seaweedfs"],
            "webhook": ["webhook-receiver", "localhost", "127.0.0.1"],  # e2e.yaml's observer
        }
    missing = {
        stem: names for stem, names in leaves.items() if not (directory / f"{stem}.crt").exists()
    }
    if missing:  # the CA key is read only to issue; after the first run it belongs to 65532
        ca = _ca(directory)
        for stem, names in missing.items():
            _leaf(directory, stem, names, ca)
    if args.dev or args.demo:
        kind = "demo" if args.demo else "development"
        title = f"OCR/ICR {kind} (synthetic users only)"
        _realm(directory, origin=args.web_origin, title=title)
    if args.dev:
        _s3(directory)
    if args.demo:
        (directory / "ca.key").unlink(missing_ok=True)
    print(f"secrets ready in {directory}")  # noqa: T201 - a command-line tool
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
