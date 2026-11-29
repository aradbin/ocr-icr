"""Container health probe for images without a shell or curl (ADR 0033 addendum, step 18c).

    python -m ocricr.core.probe https://127.0.0.1:8000/readyz --pin /run/secrets/api.crt
    python -m ocricr.core.probe http://127.0.0.1:9464/metrics

Exit status 0 when the URL answers 200, 1 otherwise. Loopback addresses only: the probe checks
the process in its own container and never reaches anything else. With HTTPS it trusts exactly
the certificate given with ``--pin`` (the service's own), so the probe needs no CA and no host
name. Prints nothing: a failed probe is visible as the container's health status.
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import ssl
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

LOOPBACK_NAMES = frozenset({"localhost"})


def _loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def pinned_context(certificate: Path) -> ssl.SSLContext:
    """Trusts one certificate, the service's own (partial chains are accepted by default)."""
    context = ssl.create_default_context(cafile=str(certificate))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.check_hostname = False  # the pinned certificate is the identity
    return context


def probe(url: str, pin: Path | None, timeout: float) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not _loopback(host):
        raise ValueError("only http(s) URLs on a loopback address")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    connection: http.client.HTTPConnection
    if parts.scheme == "https":
        if pin is None:
            raise ValueError("https needs --pin")
        connection = http.client.HTTPSConnection(
            host, parts.port or 443, timeout=timeout, context=pinned_context(pin)
        )
    else:
        connection = http.client.HTTPConnection(host, parts.port or 80, timeout=timeout)
    try:
        connection.request("GET", path)
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ocricr.core.probe", description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--pin", type=Path, help="the service's certificate (PEM), for https")
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args(argv)
    try:
        return 0 if probe(args.url, args.pin, args.timeout) else 1
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
