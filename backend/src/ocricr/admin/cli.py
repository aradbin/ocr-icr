"""``ocricr-admin``: administration commands for operators of an installation.

    ocricr-admin roles bootstrap --tenant ten_... --map ocr-admins=system_admin [--map ...]
    ocricr-admin roles list --tenant ten_...

Settings come from the ``OCRICR_*`` environment as for the services. ``roles bootstrap`` connects
as the migration role (it writes what the application may only read) and works only on a tenant
without mappings. Output never contains personal data.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from ocricr.admin.roles import BootstrapRefusedError, RoleMappings, bootstrap
from ocricr.core.clock import SystemClock
from ocricr.core.config import load_settings
from ocricr.core.db import make_engine
from ocricr.core.ids import TenantId
from ocricr.core.log import configure_logging
from ocricr.core.permissions import Role


def _mapping(text: str) -> tuple[str, Role]:
    group, sep, role = text.rpartition("=")
    if not sep or not group:
        raise argparse.ArgumentTypeError("use GROUP=ROLE")
    try:
        return group, Role(role)
    except ValueError:
        roles = ", ".join(r.value for r in Role)
        raise argparse.ArgumentTypeError(f"unknown role; one of {roles}") from None


def _tenant(text: str) -> TenantId:
    try:
        return TenantId.parse(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a tenant ID (ten_...)") from None


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ocricr-admin", description=__doc__.split("\n")[0])
    commands = root.add_subparsers(dest="area", required=True)
    roles = commands.add_parser("roles", help="IdP group to role mappings").add_subparsers(
        dest="command", required=True
    )
    boot = roles.add_parser("bootstrap", help="first mappings of a new tenant")
    boot.add_argument("--tenant", type=_tenant, required=True)
    boot.add_argument("--map", type=_mapping, action="append", required=True, dest="mappings")
    listing = roles.add_parser("list", help="show a tenant's mappings")
    listing.add_argument("--tenant", type=_tenant, required=True)
    return root


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    settings = load_settings()
    configure_logging(level=settings.logging.level, strict=settings.log_strict)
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
