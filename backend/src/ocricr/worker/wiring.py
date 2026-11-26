"""Builds the shared services and the job handlers of all modules from settings (ADR 0034)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Engine

from ocricr.core.clock import Clock
from ocricr.core.config import Environment, Settings
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.jobs import JobHandler
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.s3store import s3_store_from_settings
from ocricr.core.secrets import read_key
from ocricr.core.storage import ObjectStore
from ocricr.ingestion.api import (
    DecodeHandler,
    Decoder,
    Intake,
    SafetyCheckHandler,
    SandboxDecoder,
    SocketDecoder,
)
from ocricr.pipeline.api import (
    AssembleHandler,
    CropHandler,
    DirectoryFormCatalog,
    FormCatalog,
    IdentifyHandler,
    PageRegistry,
    PreprocessHandler,
    QaHandler,
    RegisterHandler,
)
from ocricr.recognition.api import Recognizers, default_recognizers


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


def build_store(settings: Settings, keys: DataKeyRing) -> ObjectStore:
    inner: ObjectStore
    if settings.storage.backend == "s3":
        inner = s3_store_from_settings(settings.storage.s3, settings.environment)
    else:
        inner = FilesystemObjectStore(settings.storage.filesystem_root)
    return EncryptedObjectStore(inner, keys)


def build_decoder(settings: Settings) -> Decoder:
    if settings.ingestion.decoder == "local":
        if settings.environment is Environment.PROD:
            raise WiringError("ingestion.decoder 'local' is refused in production (ADR 0022)")
        return SandboxDecoder()
    return SocketDecoder(settings.ingestion.decoder_socket)


def build_services(settings: Settings, engine: Engine, clock: Clock) -> Services:
    keks = KekRing(
        AesKek(read_key(settings.keys.kek_file)),
        [AesKek(read_key(p)) for p in settings.keys.old_kek_files],
    )
    keys = DataKeyRing(engine, keks)
    store = build_store(settings, keys)
    queue = PostgresJobQueue(engine, clock)
    cipher = ValueCipher(keys)
    intake = Intake(engine, store, queue, cipher, clock)
    catalog = DirectoryFormCatalog(settings.pipeline.forms_dir)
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
    )
