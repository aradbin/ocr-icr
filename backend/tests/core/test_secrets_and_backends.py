"""Secret files, filesystem store internals, and S3 configuration safety."""

from __future__ import annotations

import base64
import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from ocricr.core.config import Environment, S3Settings
from ocricr.core.fsstore import CorruptObjectError, FilesystemObjectStore
from ocricr.core.ids import TenantId
from ocricr.core.s3store import S3ConfigError, make_s3_client
from ocricr.core.secrets import SecretError, read_key, read_secret
from ocricr.core.storage import ObjectKey


def test_secret_file_trimmed_and_hidden(tmp_path: Path) -> None:
    path = tmp_path / "pw"
    path.write_text("  s3cret-value\n", encoding="utf-8")
    secret = read_secret(path)
    assert secret.get_secret_value() == "s3cret-value"
    assert "s3cret" not in repr(secret)


@pytest.mark.parametrize("content", ["", "\n", "   "])
def test_empty_secret_rejected(tmp_path: Path, content: str) -> None:
    path = tmp_path / "pw"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(SecretError, match="empty"):
        read_secret(path)


def test_missing_secret_rejected(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match="not found"):
        read_secret(tmp_path / "absent")


def test_keys_are_base64_of_the_right_length(tmp_path: Path) -> None:
    path = tmp_path / "kek"
    key = os.urandom(32)
    path.write_text(base64.b64encode(key).decode() + "\n", encoding="utf-8")
    assert read_key(path) == key
    path.write_text(base64.b64encode(os.urandom(16)).decode(), encoding="utf-8")
    with pytest.raises(SecretError, match="32 bytes"):
        read_key(path)
    path.write_text("not base64!", encoding="utf-8")
    with pytest.raises(SecretError, match="base64") as excinfo:
        read_key(path)
    assert "not base64!" not in str(excinfo.value)


def test_filesystem_files_are_private_and_temp_files_cleaned(tmp_path: Path) -> None:
    store = FilesystemObjectStore(tmp_path)
    tenant = TenantId.new()
    store.put(tenant, ObjectKey("a/b"), b"x", content_type="image/png")
    path = tmp_path / str(tenant) / "a" / "b.obj"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert list((tmp_path / ".tmp").iterdir()) == []


def test_filesystem_detects_truncated_files(tmp_path: Path) -> None:
    store = FilesystemObjectStore(tmp_path)
    tenant = TenantId.new()
    store.put(tenant, ObjectKey("a"), b"payload", content_type="image/png")
    path = tmp_path / str(tenant) / "a.obj"
    path.write_bytes(path.read_bytes()[:-3])
    with pytest.raises(CorruptObjectError):
        store.get(tenant, ObjectKey("a"))


def test_failed_stream_leaves_nothing_behind(tmp_path: Path) -> None:
    store = FilesystemObjectStore(tmp_path)
    tenant = TenantId.new()

    def chunks() -> Iterator[bytes]:
        yield b"part"
        raise OSError("source went away")

    with pytest.raises(OSError, match="source went away"):
        store.put_stream(tenant, ObjectKey("a"), chunks(), content_type="image/png")
    assert store.head(tenant, ObjectKey("a")) is None
    assert list((tmp_path / ".tmp").iterdir()) == []


def test_s3_requires_bank_ca_for_https_and_refuses_http_in_production(tmp_path: Path) -> None:
    keyfile = tmp_path / "k"
    keyfile.write_text("x", encoding="utf-8")
    https = S3Settings(access_key_file=keyfile, secret_key_file=keyfile)
    with pytest.raises(S3ConfigError, match="ca_file"):
        make_s3_client(https, Environment.PROD)
    http = https.model_copy(update={"endpoint_url": "http://seaweedfs:8333"})
    with pytest.raises(S3ConfigError, match="https in production"):
        make_s3_client(http, Environment.PROD)
    make_s3_client(http, Environment.TEST)
    no_keys = S3Settings(endpoint_url="http://seaweedfs:8333")
    with pytest.raises(S3ConfigError, match="key files"):
        make_s3_client(no_keys, Environment.TEST)
