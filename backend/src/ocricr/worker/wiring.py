"""Builds the shared services and the job handlers of all modules from settings (ADR 0034)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from prometheus_client import CollectorRegistry
from sqlalchemy import Engine

from ocricr.admin.api import FormRegistry, FormRegistrySource, SourceRegistry
from ocricr.core.audit import AuditLog
from ocricr.core.clock import Clock
from ocricr.core.config import Environment, Settings
from ocricr.core.crypto import DataKeyRing, ValueCipher
from ocricr.core.ids import TenantId
from ocricr.core.jobs import JobHandler
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.services import build_keys, build_store
from ocricr.core.storage import ObjectStore
from ocricr.ingestion.api import (
    DecodeHandler,
    Decoder,
    FolderWatcher,
    Intake,
    SafetyCheckHandler,
    SandboxDecoder,
    SocketDecoder,
)
from ocricr.pipeline.api import (
    AssembleHandler,
    CropHandler,
    DirectoryFormCatalog,
    DocumentLifecycle,
    FormCatalog,
    IdentifyHandler,
    PageRegistry,
    PreprocessHandler,
    QaHandler,
    RegisterHandler,
    RegistryFormCatalog,
)
from ocricr.recognition.api import Recognizers, default_recognizers
from ocricr.review.api import RouteHandler


class WiringError(ValueError):
    pass


@dataclass(frozen=True)
class Services:
    store: ObjectStore
    keys: DataKeyRing
    queue: PostgresJobQueue
    intake: Intake
    decoder: Decoder
    catalog: FormCatalog
    cipher: ValueCipher
    recognizers: Recognizers


def build_decoder(settings: Settings) -> Decoder:
    if settings.ingestion.decoder == "local":
        if settings.environment is Environment.PROD:
            raise WiringError("ingestion.decoder 'local' is refused in production (ADR 0022)")
        return SandboxDecoder()
    return SocketDecoder(settings.ingestion.decoder_socket)


def build_services(settings: Settings, engine: Engine, clock: Clock) -> Services:
    keys = build_keys(settings, engine)
    store = build_store(settings, keys)
    queue = PostgresJobQueue(engine, clock)
    cipher = ValueCipher(keys)
    intake = Intake(engine, store, queue, cipher, clock)
    catalog: FormCatalog
    if settings.pipeline.forms_source == "directory":
        if settings.environment is Environment.PROD:
            raise WiringError("pipeline.forms_source 'directory' is refused in production")
        catalog = DirectoryFormCatalog(settings.pipeline.forms_dir)
    else:
        catalog = RegistryFormCatalog(
            FormRegistrySource(engine, FormRegistry(store)),
            refresh_seconds=settings.pipeline.forms_refresh_seconds,
        )
    return Services(
        store, keys, queue, intake, build_decoder(settings), catalog, cipher, default_recognizers()
    )


def handlers(services: Services, clock: Clock) -> Sequence[JobHandler]:
    """The job handlers of all modules. Pipeline stages are added here as they are built."""
    engine, store, queue = services.intake.engine, services.store, services.queue
    return (
        SafetyCheckHandler(services.intake),
        DecodeHandler(services.intake, services.decoder, PageRegistry(clock)),
        QaHandler(engine, store, queue, clock),
        PreprocessHandler(engine, store, queue, clock),
        IdentifyHandler(engine, store, queue, clock, services.catalog),
        AssembleHandler(engine, queue, clock, services.catalog),
        RegisterHandler(engine, store, queue, clock, services.catalog),
        CropHandler(
            engine, store, queue, clock, services.catalog, services.cipher, services.recognizers
        ),
        RouteHandler(
            engine, DocumentLifecycle(queue, clock), clock, CatalogDefinitions(services.catalog)
        ),
    )


class CatalogDefinitions:
    """``review.api.Definitions`` from the worker's catalog (which also holds retired versions)."""

    def __init__(self, catalog: FormCatalog) -> None:
        self.catalog = catalog

    def definition(self, tenant: TenantId, form_id: str, version: str) -> FormDefinition | None:
        form = self.catalog.form(tenant, form_id, version)
        return None if form is None else form.definition


def build_watcher(
    settings: Settings, services: Services, clock: Clock, registry: CollectorRegistry
) -> FolderWatcher | None:
    """The watched-folder poller (ADR 0039), if ``ingestion.watch_root`` is set."""
    root = settings.ingestion.watch_root
    if root is None:
        return None
    if not root.is_absolute():
        raise WiringError("ingestion.watch_root must be an absolute path")
    return FolderWatcher(
        services.intake,
        SourceRegistry(services.intake.engine),
        root,
        PageRegistry.pending,
        AuditLog(clock),
        registry,
    )
