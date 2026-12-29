"""``ocricr-admin``: administration commands for operators of an installation.

    ocricr-admin tenants create --code motijheel-bank --name "Motijheel Bank"
    ocricr-admin tenants list
    ocricr-admin roles bootstrap --tenant ten_... --map ocr-admins=system_admin [--map ...]
    ocricr-admin roles list --tenant ten_...
    ocricr-admin sessions revoke --tenant ten_... (--user usr_... | --all)
    ocricr-admin audit verify --tenant ten_... [--anchors anchors.jsonl]
    ocricr-admin partitions [--months 12]
    ocricr-admin proposals --tenant ten_... [--form demo_bank.aof@1.0.0]
    ocricr-admin formdef validate FORM_DIR
    ocricr-admin formdef bundle FORM_DIR --out bundle.json   # upload with POST /api/v1/forms
    ocricr-admin formdef preview FORM_DIR --out preview.html [--scan PAGE=FILE ...]

Settings come from the ``OCRICR_*`` environment as for the services. ``tenants create`` and
``roles bootstrap`` connect as the migration role: they write what the application may only read.
``sessions revoke`` ends a person's sessions, or every session of a tenant, at once (a person
who left, a lost device, an incident); it is audited as ``auth.sessions_revoked`` by
``ocricr-admin``.
``proposals`` reports how often the machine's reading matched the final value and how long people
took with and without one, per field type and critical field; aggregates only.
``roles bootstrap`` works only on a tenant without mappings. Output never contains personal data.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import yaml
from numpy.typing import NDArray
from PIL import Image

from ocricr.admin.forms import (
    BundleError,
    FormRegistry,
    RegistryDefinitions,
    bundle_from_directory,
    check_bundle,
)
from ocricr.admin.roles import BootstrapRefusedError, RoleMappings, bootstrap
from ocricr.admin.sessions import end_sessions
from ocricr.admin.tenants import TenantRefusedError, create_tenant, list_tenants
from ocricr.core import partitions
from ocricr.core.audit import (
    ActorKind,
    AuditEvent,
    AuditLog,
    AuditType,
    Outcome,
    verify,
)
from ocricr.core.clock import SystemClock
from ocricr.core.config import Settings, load_settings
from ocricr.core.db import make_engine
from ocricr.core.ids import TenantId, UserId
from ocricr.core.log import configure_logging
from ocricr.core.permissions import Role
from ocricr.core.safe import SafeStr
from ocricr.core.services import build_keys, build_store
from ocricr.ingestion.api import (
    DEFAULT_LIMITS,
    SNIFF_BYTES,
    DecodeRejected,
    SandboxDecoder,
    detect_kind,
)
from ocricr.pipeline.api import CatalogError, load_catalog_form, render_preview
from ocricr.review.api import proposal_report, render_proposals


def _mapping(text: str) -> tuple[str, Role]:
    group, sep, role = text.rpartition("=")
    if not sep or not group:
        raise argparse.ArgumentTypeError("use GROUP=ROLE")
    try:
        return group, Role(role)
    except ValueError:
        roles = ", ".join(r.value for r in Role)
        raise argparse.ArgumentTypeError(f"unknown role; one of {roles}") from None


def _scan(text: str) -> tuple[int, Path]:
    page, sep, path = text.partition("=")
    if not sep or not page.isdigit():
        raise argparse.ArgumentTypeError("use PAGE=FILE, e.g. 1=scan.png")
    return int(page), Path(path)


def _decode_scan(path: Path) -> tuple[NDArray[np.uint8], float]:
    """Untrusted bytes: through the sandboxed decoder like any upload (ADR 0022)."""
    data = path.read_bytes()
    kind = detect_kind(data[:SNIFF_BYTES])
    if kind is None:
        raise BundleError("scan_type_unsupported")
    page = next(iter(SandboxDecoder().decode(data, kind, DEFAULT_LIMITS)))
    with Image.open(io.BytesIO(page.png), formats=["PNG"]) as image:
        gray = np.asarray(image.convert("L"), dtype=np.uint8)
    return gray, page.dpi_x or 300.0


def _tenant(text: str) -> TenantId:
    try:
        return TenantId.parse(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a tenant ID (ten_...)") from None


def _user(text: str) -> UserId:
    try:
        return UserId.parse(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a user ID (usr_...)") from None


def _sessions(args: argparse.Namespace, settings: Settings) -> int:
    engine = make_engine(settings.database, settings.environment, migration=True)
    clock = SystemClock()
    try:
        ended = end_sessions(
            engine,
            clock,
            AuditLog(clock),
            args.tenant,
            SafeStr("ended_by_operator"),
            actor_kind=ActorKind.SYSTEM,
            actor="ocricr-admin",
            user_id=None if args.all else args.user,
        )
    finally:
        engine.dispose()
    sys.stdout.write(f"ended {ended} session(s)\n")
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ocricr-admin", description=__doc__.split("\n")[0])
    commands = root.add_subparsers(dest="area", required=True)
    tenants = commands.add_parser("tenants", help="tenants of the installation").add_subparsers(
        dest="command", required=True
    )
    new = tenants.add_parser("create", help="a new tenant; prints its ID")
    new.add_argument("--code", required=True, help="2-63 lower-case letters, digits, hyphens")
    new.add_argument("--name", required=True, help="display name")
    tenants.add_parser("list", help="every tenant: ID, code, status")
    roles = commands.add_parser("roles", help="IdP group to role mappings").add_subparsers(
        dest="command", required=True
    )
    boot = roles.add_parser("bootstrap", help="first mappings of a new tenant")
    boot.add_argument("--tenant", type=_tenant, required=True)
    boot.add_argument("--map", type=_mapping, action="append", required=True, dest="mappings")
    listing = roles.add_parser("list", help="show a tenant's mappings")
    listing.add_argument("--tenant", type=_tenant, required=True)
    sessions = commands.add_parser("sessions", help="sign-in sessions").add_subparsers(
        dest="command", required=True
    )
    end = sessions.add_parser("revoke", help="end live sessions at once")
    end.add_argument("--tenant", type=_tenant, required=True)
    who = end.add_mutually_exclusive_group(required=True)
    who.add_argument("--user", type=_user, help="one person's sessions (usr_...)")
    who.add_argument("--all", action="store_true", help="every session of the tenant")
    audit = commands.add_parser("audit", help="the audit log").add_subparsers(
        dest="command", required=True
    )
    check = audit.add_parser("verify", help="recompute a tenant's chain")
    check.add_argument("--tenant", type=_tenant, required=True)
    check.add_argument(
        "--anchors",
        type=Path,
        help="JSON lines from the log stream; its audit.anchor records are checked too",
    )
    formdef = commands.add_parser("formdef", help="Form Definitions").add_subparsers(
        dest="command", required=True
    )
    check = formdef.add_parser("validate", help="check a form directory")
    check.add_argument("directory", type=Path)
    pack = formdef.add_parser("bundle", help="validate and pack a form for upload")
    pack.add_argument("directory", type=Path)
    pack.add_argument("--out", type=Path, required=True)
    show = formdef.add_parser("preview", help="draw the layout on templates and sample scans")
    show.add_argument("directory", type=Path)
    show.add_argument("--out", type=Path, required=True)
    show.add_argument(
        "--scan",
        type=_scan,
        action="append",
        default=[],
        metavar="PAGE=FILE",
        help="a sample scan of that page (decoded in the sandbox, then registered)",
    )
    readings = commands.add_parser("proposals", help="how good the machine's readings are")
    readings.add_argument("--tenant", type=_tenant, required=True)
    readings.add_argument("--form", metavar="ID@VERSION", help="only this form version")
    parts = commands.add_parser(
        "partitions", help="create the coming monthly partitions of every partitioned table"
    )
    parts.add_argument("--months", type=int, default=12, choices=range(1, 61), metavar="1-60")
    return root


def read_anchors(path: Path, tenant: TenantId) -> dict[int, str]:
    """``audit.anchor`` records of ``tenant`` in a JSON-lines log export: seq -> hash."""
    anchors: dict[int, str] = {}
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict) or record.get("event") != "audit.anchor":
                continue
            fields = record.get("fields", {})
            if fields.get("tenant") == str(tenant):
                anchors[int(fields["seq"])] = str(fields["hash"])
    return anchors


def _audit(args: argparse.Namespace, settings: Settings) -> int:
    anchors = read_anchors(args.anchors, args.tenant) if args.anchors else {}
    engine = make_engine(settings.database, settings.environment)
    try:
        result = verify(engine, args.tenant, anchors)
        AuditLog(SystemClock()).record(
            engine,
            args.tenant,
            AuditEvent(
                AuditType.AUDIT_VERIFIED,
                ActorKind.SYSTEM,
                outcome=Outcome.SUCCESS if result.ok else Outcome.FAILURE,
                actor="ocricr-admin",
                reason=result.problem,
            ),
        )
    finally:
        engine.dispose()
    if result.ok:
        sys.stdout.write(
            f"ok: {result.events} events, head {result.head_seq} {result.head_hash}, "
            f"{len(anchors)} anchor(s) matched\n"
        )
        return 0
    sys.stdout.write(f"FAILED: {result.problem} at sequence {result.at_seq}\n")
    return 1


def _formdef(args: argparse.Namespace) -> int:
    """Offline: no database. Decodes the templates as the pipeline will (catalog load), so a
    broken image fails here, on the engineer's machine, not in a worker after approval."""
    try:
        bundle = bundle_from_directory(args.directory)
        checked = check_bundle(bundle)
        load_catalog_form(args.directory / "form.yaml")
    except BundleError as exc:
        sys.stderr.write(f"invalid: {exc.code}\n")
        for detail in exc.details:
            sys.stderr.write(f"  {detail}\n")
        return 1
    except (ValueError, OSError, CatalogError, yaml.YAMLError) as exc:
        sys.stderr.write(f"invalid: {type(exc).__name__}\n")
        return 1
    definition = checked.definition
    if args.command == "preview":
        form = load_catalog_form(args.directory / "form.yaml")
        try:
            scans = [(number, *_decode_scan(path)) for number, path in args.scan]
        except (BundleError, DecodeRejected, OSError, StopIteration) as exc:
            sys.stderr.write(f"scan refused: {getattr(exc, 'code', type(exc).__name__)}\n")
            return 1
        args.out.write_text(render_preview(form, scans), encoding="utf-8")
        sys.stdout.write(f"preview of {definition.form_id} {definition.version} -> {args.out}\n")
        return 0
    summary = (
        f"{definition.form_id} {definition.version}: {len(definition.pages)} page(s), "
        f"{len(definition.fields)} field(s), definition {checked.definition_sha256[:12]}"
    )
    if args.command == "bundle":
        args.out.write_text(bundle.model_dump_json(), encoding="utf-8")
        sys.stdout.write(f"bundled {summary} -> {args.out}\n")
    else:
        sys.stdout.write(f"valid: {summary}\n")
    return 0


def _tenants(args: argparse.Namespace, settings: Settings) -> int:
    engine = make_engine(settings.database, settings.environment, migration=True)
    try:
        if args.command == "create":
            try:
                tenant = create_tenant(engine, SystemClock(), args.code, args.name)
            except TenantRefusedError as exc:
                sys.stderr.write(f"refused: {exc}\n")
                return 2
            sys.stdout.write(f"{tenant}\n")
            return 0
        for view in list_tenants(engine):
            sys.stdout.write(f"{view.tenant_id}\t{view.code}\t{view.status}\n")
    finally:
        engine.dispose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.area == "formdef":
        return _formdef(args)
    settings = load_settings()
    configure_logging(level=settings.logging.level, strict=settings.log_strict)
    if args.area == "audit":
        return _audit(args, settings)
    if args.area == "tenants":
        return _tenants(args, settings)
    if args.area == "sessions":
        return _sessions(args, settings)
    if args.area == "proposals":
        engine = make_engine(settings.database, settings.environment)
        registry = FormRegistry(build_store(settings, build_keys(settings, engine)))
        try:
            report = proposal_report(
                engine, args.tenant, RegistryDefinitions(engine, registry), args.form
            )
        finally:
            engine.dispose()
        sys.stdout.write(render_proposals(report))
        return 0
    if args.area == "partitions":
        engine = make_engine(settings.database, settings.environment, migration=True)
        try:
            created = partitions.ensure(engine, SystemClock().now(), args.months)
        finally:
            engine.dispose()
        sys.stdout.write(f"created {len(created)} partition(s)\n")
        return 0
    if args.command == "bootstrap":
        engine = make_engine(settings.database, settings.environment, migration=True)
        try:
            bootstrap(engine, SystemClock(), args.tenant, args.mappings)
        except BootstrapRefusedError as exc:
            sys.stderr.write(f"refused: {exc}\n")
            return 2
        finally:
            engine.dispose()
        sys.stdout.write(f"mapped {len(set(args.mappings))} group(s) for {args.tenant}\n")
        return 0
    engine = make_engine(settings.database, settings.environment)
    try:
        for group, role in RoleMappings(engine).all(args.tenant):
            sys.stdout.write(f"{group}\t{role}\n")
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
