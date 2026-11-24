"""S3-compatible ``ObjectStore`` (Tier M/L: the bank's S3 or bundled SeaweedFS; ADR 0004).

Object names are ``<tenant>/<key>.obj``: the suffix lets ``a`` and ``a/b`` both exist as keys,
which SeaweedFS's filer otherwise refuses (``a`` would have to be both a file and a directory).
The SHA-256, content type and code-defined metadata travel as S3 object metadata.

**Write-once** uses conditional writes (``If-None-Match: *``) on ``PutObject`` and on
``CompleteMultipartUpload``, so the server refuses a second writer; SeaweedFS 4.55 enforces both
(ADR 0004 addendum).

Streams are spooled to a private temporary file first, because the SHA-256 (and any metadata
computed while streaming) must be known before the upload starts. Large objects then go up in parts.

TLS endpoints are verified against the bank's CA bundle only (``ca_file``); plain ``http`` endpoints
are refused in production. Encryption is not done here: wrap the store in ``EncryptedObjectStore``
(ADR 0021), so the S3 service only ever sees ciphertext.
"""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Callable, Iterable, Iterator
from typing import IO, Any, Final

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from ocricr.core.config import Environment, S3Settings
from ocricr.core.ids import TenantId
from ocricr.core.secrets import read_secret
from ocricr.core.storage import (
    CHUNK_SIZE,
    ObjectExistsError,
    ObjectInfo,
    ObjectKey,
    ObjectMeta,
    ObjectNotFoundError,
    StorageError,
    check_content_type,
    resolve_meta,
)

_META_PREFIX: Final = "m-"
_SUFFIX: Final = ".obj"
_SHA_META: Final = "sha256"


class S3ConfigError(ValueError):
    pass


def make_s3_client(settings: S3Settings, environment: Environment) -> Any:
    """A boto3 S3 client with verified TLS, path-style addressing and bounded retries."""
    verify: str | bool
    if settings.endpoint_url.startswith("https://"):
        if settings.ca_file is None:
            raise S3ConfigError("storage.s3.ca_file is required for an https endpoint")
        verify = str(settings.ca_file)
    elif settings.endpoint_url.startswith("http://") and environment is not Environment.PROD:
        verify = False
    else:
        raise S3ConfigError("storage.s3.endpoint_url must be https in production")
    if settings.access_key_file is None or settings.secret_key_file is None:
        raise S3ConfigError("storage.s3 access and secret key files are required")
    return boto3.client(
        "s3",
        endpoint_url=settings.endpoint_url,
        region_name=settings.region,
        aws_access_key_id=read_secret(settings.access_key_file).get_secret_value(),
        aws_secret_access_key=read_secret(settings.secret_key_file).get_secret_value(),
        verify=verify,
        config=Config(
            s3={"addressing_style": settings.addressing_style},
            retries={"max_attempts": 5, "mode": "standard"},
            connect_timeout=10,
            read_timeout=60,
            # Not every S3-compatible server supports the newer default checksums.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def _error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


class S3ObjectStore:
    def __init__(self, client: Any, bucket: str, *, part_size: int = 16 * 1024 * 1024) -> None:
        if part_size < 5 * 1024 * 1024:
            raise ValueError("S3 parts must be at least 5 MB")
        self._s3 = client
        self._bucket = bucket
        self._part_size = part_size

    @staticmethod
    def _name(tenant: TenantId, key: ObjectKey) -> str:
        return f"{tenant}/{key.value}{_SUFFIX}"

    # ---------------------------------------------------------------- writing

    def put(
        self,
        tenant: TenantId,
        key: ObjectKey,
        data: bytes,
        *,
        content_type: str,
        overwrite: bool = False,
        meta: ObjectMeta | None = None,
    ) -> ObjectInfo:
        return self.put_stream(
            tenant, key, [data], content_type=content_type, overwrite=overwrite, meta=meta
        )

    def put_stream(
        self,
        tenant: TenantId,
        key: ObjectKey,
        chunks: Iterable[bytes],
        *,
        content_type: str,
        overwrite: bool = False,
        meta: ObjectMeta | Callable[[], ObjectMeta] | None = None,
    ) -> ObjectInfo:
        check_content_type(content_type)
        with tempfile.TemporaryFile() as spool:  # created 0600 and already unlinked
            digest, size = hashlib.sha256(), 0
            for chunk in chunks:
                spool.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            info = ObjectInfo(key, size, digest.hexdigest(), content_type, resolve_meta(meta))
            metadata = {_SHA_META: info.sha256} | {
                _META_PREFIX + k: v for k, v in info.meta.items()
            }
            spool.seek(0)
            name = self._name(tenant, key)
            condition = {} if overwrite else {"IfNoneMatch": "*"}
            try:
                if size <= self._part_size:
                    self._s3.put_object(
                        Bucket=self._bucket,
                        Key=name,
                        Body=spool.read(),
                        ContentType=content_type,
                        Metadata=metadata,
                        **condition,
                    )
                else:
                    self._multipart(spool, name, content_type, metadata, condition)
            except ClientError as exc:
                if _error_code(exc) in {"PreconditionFailed", "412"}:
                    raise ObjectExistsError("object already exists") from None
                raise StorageError("S3 upload failed") from None
        return info

    def _multipart(
        self,
        spool: IO[bytes],
        name: str,
        content_type: str,
        metadata: dict[str, str],
        condition: dict[str, str],
    ) -> None:
        upload = self._s3.create_multipart_upload(
            Bucket=self._bucket, Key=name, ContentType=content_type, Metadata=metadata
        )
        upload_id = upload["UploadId"]
        try:
            parts = []
            number = 1
            while part := spool.read(self._part_size):
                response = self._s3.upload_part(
                    Bucket=self._bucket, Key=name, UploadId=upload_id, PartNumber=number, Body=part
                )
                parts.append({"ETag": response["ETag"], "PartNumber": number})
                number += 1
            self._s3.complete_multipart_upload(
                Bucket=self._bucket,
                Key=name,
                UploadId=upload_id,
                MultipartUpload={"Parts": parts},
                **condition,
            )
        except BaseException:
            self._s3.abort_multipart_upload(Bucket=self._bucket, Key=name, UploadId=upload_id)
            raise

    # ---------------------------------------------------------------- reading

    def head(self, tenant: TenantId, key: ObjectKey) -> ObjectInfo | None:
        try:
            response = self._s3.head_object(Bucket=self._bucket, Key=self._name(tenant, key))
        except ClientError as exc:
            if _error_code(exc) in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise StorageError("S3 head failed") from None
        return self._info(key, response)

    @staticmethod
    def _info(key: ObjectKey, response: dict[str, Any]) -> ObjectInfo:
        metadata: dict[str, str] = response.get("Metadata", {})
        if _SHA_META not in metadata:
            raise StorageError("S3 object has no recorded SHA-256 (not written by this store)")
        meta = {
            k[len(_META_PREFIX) :]: v for k, v in metadata.items() if k.startswith(_META_PREFIX)
        }
        return ObjectInfo(
            key,
            int(response["ContentLength"]),
            metadata[_SHA_META],
            str(response["ContentType"]),
            resolve_meta(meta),
        )

    def get(self, tenant: TenantId, key: ObjectKey) -> bytes:
        return b"".join(self.get_stream(tenant, key))

    def get_stream(self, tenant: TenantId, key: ObjectKey) -> Iterator[bytes]:
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=self._name(tenant, key))
        except ClientError as exc:
            if _error_code(exc) in {"404", "NoSuchKey", "NotFound"}:
                raise ObjectNotFoundError("object not found") from None
            raise StorageError("S3 get failed") from None
        body = response["Body"]
        try:
            yield from body.iter_chunks(CHUNK_SIZE)
        finally:
            body.close()

    # ---------------------------------------------------------------- other

    def delete(self, tenant: TenantId, key: ObjectKey) -> bool:
        if self.head(tenant, key) is None:
            return False
        self._s3.delete_object(Bucket=self._bucket, Key=self._name(tenant, key))
        return True

    def list(self, tenant: TenantId, prefix: ObjectKey | None = None) -> Iterator[ObjectInfo]:
        """Objects in key order. Costs one ``HEAD`` per object to read its metadata.

        S3 lists names in byte order; the ``.obj`` suffix can change the order of keys that share a
        prefix, so keys are sorted before reading their metadata.
        """
        base = f"{tenant}/"
        search = base + (prefix.value if prefix else "")
        paginator = self._s3.get_paginator("list_objects_v2")
        keys: list[ObjectKey] = []
        for page in paginator.paginate(Bucket=self._bucket, Prefix=search):
            for item in page.get("Contents", []):
                name: str = item["Key"]
                if not name.endswith(_SUFFIX):
                    continue
                key = ObjectKey(name[len(base) : -len(_SUFFIX)])
                if prefix is None or key.is_under(prefix):
                    keys.append(key)
        for key in sorted(keys, key=lambda k: k.value):
            info = self.head(tenant, key)
            if info is not None:
                yield info


def s3_store_from_settings(settings: S3Settings, environment: Environment) -> S3ObjectStore:
    return S3ObjectStore(
        make_s3_client(settings, environment),
        settings.bucket,
        part_size=settings.part_size_mb * 1024 * 1024,
    )


__all__ = ["S3ConfigError", "S3ObjectStore", "make_s3_client", "s3_store_from_settings"]
