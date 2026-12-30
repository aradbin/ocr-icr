"""Builds the shared services and the job handlers of all modules from settings (ADR 0034)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from prometheus_client import CollectorRegistry
from sqlalchemy import Engine

from ocricr.admin.api import FormRegistry, FormRegistrySource, SourceRegistry
from ocricr.core.audit import AuditLog
from ocricr.core.clock import Clock
from ocricr.core.config import Environment, Settings
from ocricr.core.crypto import DataKeyRing, ValueCipher
from ocricr.core.jobs import JobHandler
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.services import build_keys, build_store
from ocricr.core.storage import ObjectStore
from ocricr.export.api import (
    Exporter,
    ExportHandler,
    FileDropExporter,
    Results,
    WebhookExporter,
)
from ocricr.ingestion.api import (
    ClamdScanner,
    DecodeHandler,
    Decoder,
    FolderWatcher,
    Intake,
    MalwareScanner,
    NoScanner,
    SafetyCheckHandler,
    SandboxDecoder,
    SocketDecoder,
)
from ocricr.ml.api import TrustedKeys, load_model
from ocricr.pipeline.api import (
    AssembleHandler,
    CardStage,
    CropHandler,
    DirectoryFormCatalog,
    DocumentLifecycle,
    FormCatalog,
    IdentifyHandler,
    PageRegistry,
    PreprocessHandler,
    QaHandler,
    QaThresholds,
    RegisterHandler,
    RegistryFormCatalog,
    load_card_definitions,
)
from ocricr.recognition.api import LineReader, PpOcrReader, Recognizers, default_recognizers
from ocricr.review.api import CatalogDefinitions, RouteHandler


class WiringError(ValueError):
    pass


@dataclass(frozen=True)
class Services:
    store: ObjectStore
    keys: DataKeyRing
    queue: PostgresJobQueue
    intake: Intake
    decoder: Decoder
    scanner: MalwareScanner
    catalog: FormCatalog
    cipher: ValueCipher
    recognizers: Recognizers
    exporters: tuple[Exporter, ...] = field(default=())
    cards: CardStage | None = None
    qa: QaThresholds = field(default=QaThresholds())
    one_person: bool = False


def build_decoder(settings: Settings) -> Decoder:
    if settings.ingestion.decoder == "local":
        if settings.environment is Environment.PROD:
            raise WiringError("ingestion.decoder 'local' is refused in production (ADR 0022)")
        return SandboxDecoder()
    return SocketDecoder(settings.ingestion.decoder_socket)


def build_scanner(settings: Settings) -> MalwareScanner:
    ingestion = settings.ingestion
    if ingestion.malware_scanner == "off":
        if settings.environment is Environment.PROD:
            raise WiringError("ingestion.malware_scanner 'off' is refused in production (ADR 0041)")
        return NoScanner()
    return ClamdScanner(ingestion.clamd_socket, timeout=ingestion.clamd_timeout_seconds)


def build_reader(settings: Settings) -> LineReader | None:
    """The configured text model, if there is one (ADR 0045). A model that fails any check raises
    ``ModelError``: the worker doesn't start without it."""
    ml = settings.ml
    if ml.models_dir is None or ml.text_model is None:
        return None
    model = load_model(ml.models_dir, ml.text_model, TrustedKeys.from_files(ml.trusted_key_files))
    return PpOcrReader.load(model, ml.threads)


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
    reader = build_reader(settings)
    folder = settings.pipeline.cards_dir
    cards = CardStage(
        store, clock, cipher, () if folder is None else load_card_definitions(folder), reader
    )
    return Services(
        store,
        keys,
        queue,
        intake,
        build_decoder(settings),
        build_scanner(settings),
        catalog,
        cipher,
        default_recognizers(reader),
        build_exporters(settings, clock),
        cards,
        QaThresholds(accept_bitonal=settings.pipeline.accept_bitonal_scans),
        settings.review.one_person,
    )


def build_exporters(settings: Settings, clock: Clock) -> tuple[Exporter, ...]:
    """The exporters of this release (ADR 0032). They act only on approved destinations."""
    export = settings.export
    root = export.drop_root
    if root is not None and not root.is_absolute():
        raise WiringError("export.drop_root must be an absolute path")
    webhook = WebhookExporter(
        export.webhook_allowed_hosts,
        clock,
        ca_file=export.webhook_ca_file,
        client_cert=export.webhook_client_cert_file,
        client_key=export.webhook_client_key_file,
        timeout=export.webhook_timeout_seconds,
    )
    return (FileDropExporter(root), webhook)


def handlers(
    services: Services, clock: Clock, registry: CollectorRegistry | None = None
) -> Sequence[JobHandler]:
    """The job handlers of all modules. Pipeline stages are added here as they are built."""
    engine, store, queue = services.intake.engine, services.store, services.queue
    lifecycle = DocumentLifecycle(queue, clock)
    definitions = CatalogDefinitions(services.catalog)
    return (
        SafetyCheckHandler(services.intake, services.scanner, registry),
        DecodeHandler(services.intake, services.decoder, PageRegistry(clock)),
        QaHandler(engine, store, queue, clock, services.qa),
        PreprocessHandler(engine, store, queue, clock),
        IdentifyHandler(engine, store, queue, clock, services.catalog),
        AssembleHandler(engine, queue, clock, services.catalog),
        RegisterHandler(engine, store, queue, clock, services.catalog),
        CropHandler(
            engine,
            store,
            queue,
            clock,
            services.catalog,
            services.cipher,
            services.recognizers,
            services.cards,
        ),
        RouteHandler(engine, lifecycle, clock, definitions, one_person=services.one_person),
        ExportHandler(
            engine,
            lifecycle,
            Results(lifecycle, PageRegistry(clock), services.cipher, definitions),
            services.exporters,
            clock,
            AuditLog(clock),
            registry,
        ),
    )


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
