"""Reading secrets from mounted files (ADR 0009).

Secrets reach the application as files mounted by Docker Compose or Kubernetes
(``/run/secrets/...``), never as environment variables or settings values. Settings hold the
*path*; this module reads it. Bank vault or KMS integrations implement the same idea behind their
own provider (ADR 0009, 0021).
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path

from pydantic import SecretStr


class SecretError(ValueError):
    """A secret file is missing, empty or malformed. Messages never include secret content."""


def read_secret(path: Path) -> SecretStr:
    """Read a text secret (password, access key). Surrounding whitespace is removed."""
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise SecretError("secret file not found") from None
    if not value:
        raise SecretError("secret file is empty")
    return SecretStr(value)


def read_key(path: Path, *, length: int = 32) -> bytes:
    """Read a binary key stored base64-encoded (e.g. ``openssl rand -base64 32``)."""
    text = read_secret(path).get_secret_value()
    try:
        key = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise SecretError("key file is not valid base64") from None
    if len(key) != length:
        raise SecretError(f"key must be {length} bytes")
    return key
