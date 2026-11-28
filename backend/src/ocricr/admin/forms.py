"""The Form Definition registry (Phase 1 plan §5.8; ADR 0029 addendum).

A Form Definition travels as a **bundle**: its YAML and the PNG template of each page, tied
together by the SHA-256 the YAML records for each template. ``check_bundle`` validates a bundle
without decoding any image: schema and model checks, hashes, PNG signatures and sizes. The
engineer tool builds bundles from a form directory; the API stores them as drafts.

Publishing and retiring go through change requests (``form_publish``, ``form_retire``). Content is
immutable in the database (a trigger), so a published version can never change under the
documents pinned to it. Templates are stored as encrypted objects addressed by their hash.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Connection, Engine, delete, select, update

from ocricr.admin.changes import ChangeError
from ocricr.admin.tables import admin_form_definitions
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, TenantId, UserId
from ocricr.core.permissions import Permission
from ocricr.core.schemas.formdef import FormDefinition, parse_form_definition
from ocricr.core.storage import ObjectExistsError, ObjectKey, ObjectStore
from ocricr.core.tenancy import require_tenant, tenant_scope
from ocricr.validation.api import check_plugins

MAX_TEMPLATE_BYTES: Final = 15 * 1024 * 1024
MAX_BUNDLE_BYTES: Final = 60 * 1024 * 1024
"""Largest upload accepted (base64 JSON), checked before parsing."""
PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"


class BundleError(ValueError):
    """A bundle refused; ``code`` is a constant, safe to return and log. ``details`` name what
    is wrong, for the engineer's command line only (never returned by the API)."""

    def __init__(self, code: str, details: tuple[str, ...] = ()) -> None:
        super().__init__(code)
        self.code = code
        self.details = details


class FormBundle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    definition_yaml: str = Field(min_length=1, max_length=1_000_000)
    templates: dict[str, str] = Field(max_length=50)
    """Template path as written in the YAML -> PNG bytes, base64."""


@dataclass(frozen=True, slots=True)
class CheckedBundle:
    definition: FormDefinition
    definition_yaml: str
    definition_sha256: str
    templates: Mapping[int, tuple[str, str, bytes]]
    """Page number -> (path, SHA-256, PNG bytes)."""


def check_bundle(bundle: FormBundle) -> CheckedBundle:
    try:
        definition = parse_form_definition(bundle.definition_yaml)
    except (ValueError, ValidationError, yaml.YAMLError):
        raise BundleError("definition_invalid") from None
    problems = check_plugins(definition)
    if problems:
        raise BundleError("plugins_invalid", tuple(problems))
    pages: dict[int, tuple[str, str, bytes]] = {}
    expected = {p.template.path: p for p in definition.pages if p.template is not None}
    if set(bundle.templates) != set(expected):
        raise BundleError("templates_mismatch")
    for path, encoded in bundle.templates.items():
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise BundleError("template_encoding_invalid") from None
        if len(data) > MAX_TEMPLATE_BYTES:
            raise BundleError("template_too_large")
        if not data.startswith(PNG_SIGNATURE):
            raise BundleError("template_not_png")
        page = expected[path]
        digest = hashlib.sha256(data).hexdigest()
        if page.template is None or digest != page.template.sha256:
            raise BundleError("template_hash_mismatch")
        pages[page.number] = (path, digest, data)
    yaml_sha = hashlib.sha256(bundle.definition_yaml.encode("utf-8")).hexdigest()
    return CheckedBundle(definition, bundle.definition_yaml, yaml_sha, pages)


def bundle_from_directory(directory: Path) -> FormBundle:
    """``form.yaml`` and its templates from a form directory (the engineer tool)."""
    text = (directory / "form.yaml").read_text(encoding="utf-8")
    definition = parse_form_definition(text)
    templates = {}
    for page in definition.pages:
        if page.template is None:
            continue
        path = (directory / page.template.path).resolve()
        if not path.is_relative_to(directory.resolve()):
            raise BundleError("template_outside_form_directory")
        templates[page.template.path] = base64.b64encode(path.read_bytes()).decode("ascii")
    return FormBundle(definition_yaml=text, templates=templates)


def template_key(form_id: str, version: str, sha256: str) -> ObjectKey:
    return ObjectKey.of("forms", form_id, version, f"{sha256}.png")


@dataclass(frozen=True, slots=True)
class RegisteredForm:
    form_id: str
    version: str
    status: str
    definition_sha256: str
    submitted_by: UserId
    submitted_at: datetime
    published_at: datetime | None
    retired_at: datetime | None


def _registered(row: Any) -> RegisteredForm:
    return RegisteredForm(
        row.form_id,
        row.version,
        row.status,
        row.definition_sha256,
        row.submitted_by,
        row.submitted_at,
        row.published_at,
        row.retired_at,
    )


class FormRegistry:
    def __init__(self, store: ObjectStore) -> None:
        self.store = store

    def store_draft(
        self, conn: Connection, checked: CheckedBundle, by: UserId, now: datetime
    ) -> None:
        """Keep a draft, replacing an earlier draft of the same version. Refused if that version
        is already published or retired."""
        tenant = require_tenant()
        definition = checked.definition
        existing = conn.execute(
            select(admin_form_definitions.c.status).where(
                admin_form_definitions.c.form_id == definition.form_id,
                admin_form_definitions.c.version == definition.version,
            )
        ).scalar_one_or_none()
        if existing is not None and existing != "draft":
            raise ChangeError(409, "form_version_exists")
        templates = []
        for number, (path, digest, data) in sorted(checked.templates.items()):
            key = template_key(definition.form_id, definition.version, digest)
            with contextlib.suppress(ObjectExistsError):  # same bytes: content-addressed
                self.store.put(tenant, key, data, content_type="image/png")
            templates.append({"page": number, "path": path, "sha256": digest, "key": key.value})
        conn.execute(
            delete(admin_form_definitions).where(
                admin_form_definitions.c.form_id == definition.form_id,
                admin_form_definitions.c.version == definition.version,
            )
        )
        conn.execute(
            admin_form_definitions.insert().values(
                tenant_id=tenant,
                form_id=definition.form_id,
                version=definition.version,
                status="draft",
                definition_yaml=checked.definition_yaml,
                definition_sha256=checked.definition_sha256,
                templates=templates,
                submitted_by=by,
                submitted_at=now,
            )
        )

    def forms(self, conn: Connection) -> list[RegisteredForm]:
        rows = conn.execute(
            select(admin_form_definitions).order_by(
                admin_form_definitions.c.form_id, admin_form_definitions.c.version
            )
        ).all()
        return [_registered(r) for r in rows]

    def get(self, conn: Connection, form_id: str, version: str) -> tuple[RegisteredForm, str]:
        row = conn.execute(
            select(admin_form_definitions).where(
                admin_form_definitions.c.form_id == form_id,
                admin_form_definitions.c.version == version,
            )
        ).one_or_none()
        if row is None:
            raise ChangeError(404, "not_found")
        return _registered(row), row.definition_yaml

    def package(
        self, conn: Connection, tenant: TenantId, *, statuses: tuple[str, ...]
    ) -> list[tuple[str, str, dict[str, bytes]]]:
        """(status, YAML, template bytes by path) of the forms in ``statuses``, for the catalog.
        Template bytes are checked against their recorded SHA-256."""
        rows = conn.execute(
            select(admin_form_definitions).where(admin_form_definitions.c.status.in_(statuses))
        ).all()
        out = []
        for row in rows:
            files = {t["path"]: self.store.get(tenant, ObjectKey(t["key"])) for t in row.templates}
            for template in row.templates:
                if hashlib.sha256(files[template["path"]]).hexdigest() != template["sha256"]:
                    raise ChangeError(500, "template_integrity")
            out.append((row.status, row.definition_yaml, files))
        return out


class FormRegistrySource:
    """The pipeline's ``FormSource``: published and retired forms of a tenant (step 12c)."""

    _STATUSES: Final = ("published", "retired")

    def __init__(self, engine: Engine, registry: FormRegistry) -> None:
        self.engine, self.registry = engine, registry

    def revision(self, tenant: TenantId) -> str:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(
                select(
                    admin_form_definitions.c.form_id,
                    admin_form_definitions.c.version,
                    admin_form_definitions.c.status,
                    admin_form_definitions.c.definition_sha256,
                )
                .where(admin_form_definitions.c.status.in_(self._STATUSES))
                .order_by(admin_form_definitions.c.form_id, admin_form_definitions.c.version)
            ).all()
        lines = "\n".join("\t".join(r) for r in rows)
        return hashlib.sha256(lines.encode()).hexdigest()

    def packages(self, tenant: TenantId) -> list[tuple[str, str, dict[str, bytes]]]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return self.registry.package(conn, tenant, statuses=self._STATUSES)


# ---------------------------------------------------------------- change types


class FormRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    form_id: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=32)


def _ref(payload: BaseModel) -> FormRef:
    if not isinstance(payload, FormRef):
        raise ChangeError(422, "payload_invalid")
    return payload


class FormPublishPayload(FormRef):
    definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    """The exact draft the checker approves; a newer draft of the same version won't do."""


def _form_state(conn: Connection, form_id: str) -> str:
    rows = conn.execute(
        select(
            admin_form_definitions.c.version,
            admin_form_definitions.c.status,
            admin_form_definitions.c.definition_sha256,
        )
        .where(admin_form_definitions.c.form_id == form_id)
        .order_by(admin_form_definitions.c.version)
    ).all()
    lines = "\n".join(f"{r.version}\t{r.status}\t{r.definition_sha256}" for r in rows)
    return hashlib.sha256(lines.encode()).hexdigest()


def _status(conn: Connection, ref: FormRef) -> tuple[str, str] | None:
    row = conn.execute(
        select(admin_form_definitions.c.status, admin_form_definitions.c.definition_sha256).where(
            admin_form_definitions.c.form_id == ref.form_id,
            admin_form_definitions.c.version == ref.version,
        )
    ).one_or_none()
    return None if row is None else (row.status, row.definition_sha256)


class FormPublishChange:
    name: str = "form_publish"
    payload_model: type[BaseModel] = FormPublishPayload
    propose_permission: Permission = Permission.CONFIG_PROPOSE
    approve_permission: Permission = Permission.CONFIG_APPROVE

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        """Every version of this form: any other change to it makes the request stale."""
        return _form_state(conn, _ref(payload).form_id)

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, FormPublishPayload):
            raise ChangeError(422, "payload_invalid")
        found = _status(conn, payload)
        if found is None or found[0] != "draft":
            raise ChangeError(422, "no_such_draft")
        if found[1] != payload.definition_sha256:
            raise ChangeError(422, "draft_changed")
        return {"publish": payload.model_dump()}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        ref = _ref(payload)
        conn.execute(
            update(admin_form_definitions)
            .where(
                admin_form_definitions.c.form_id == ref.form_id,
                admin_form_definitions.c.version == ref.version,
            )
            .values(status="published", published_at=now)
        )


class FormRetireChange:
    name: str = "form_retire"
    payload_model: type[BaseModel] = FormRef
    propose_permission: Permission = Permission.CONFIG_PROPOSE
    approve_permission: Permission = Permission.CONFIG_APPROVE

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        return _form_state(conn, _ref(payload).form_id)

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, FormRef):
            raise ChangeError(422, "payload_invalid")
        found = _status(conn, payload)
        if found is None or found[0] != "published":
            raise ChangeError(422, "not_published")
        return {"retire": payload.model_dump()}

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        ref = _ref(payload)
        conn.execute(
            update(admin_form_definitions)
            .where(
                admin_form_definitions.c.form_id == ref.form_id,
                admin_form_definitions.c.version == ref.version,
            )
            .values(status="retired", retired_at=now)
        )


class RegistryDefinitions:
    """Form Definitions by version from the registry, for review (``review.api.Definitions``).

    Published and retired versions never change (the immutability trigger), so they are cached;
    drafts are never returned.
    """

    def __init__(self, engine: Engine, registry: FormRegistry) -> None:
        self.engine, self.registry = engine, registry
        self._cache: dict[tuple[TenantId, str, str], FormDefinition] = {}

    def definition(self, tenant: TenantId, form_id: str, version: str) -> FormDefinition | None:
        key = (tenant, form_id, version)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            try:
                registered, text = self.registry.get(conn, form_id, version)
            except ChangeError:
                return None
        if registered.status not in ("published", "retired"):
            return None
        definition = parse_form_definition(text)
        self._cache[key] = definition
        return definition

    def published(self, tenant: TenantId) -> list[FormDefinition]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            versions = [
                (f.form_id, f.version) for f in self.registry.forms(conn) if f.status == "published"
            ]
        found = [self.definition(tenant, form_id, version) for form_id, version in versions]
        return [d for d in found if d is not None]
