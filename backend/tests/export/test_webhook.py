"""Webhook exporter: allowlisted, verified HTTPS, signed, no redirects (ADR 0032)."""

from __future__ import annotations

import hashlib
import hmac
import socket
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ocricr.admin.api import DestinationView, UrlError, parse_url
from ocricr.core.clock import FakeClock
from ocricr.core.ids import DeliveryId, DestinationId, DocumentId, TenantId
from ocricr.export.api import Delivery, DeliveryError, Payload, WebhookExporter, sign

from .contract import check_exporter
from .receiver import Authority, Pem, receiving

T0 = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
KEY = b"whsec1_synthetic-test-secret"
PAYLOAD = Payload.of('{"synthetic":"রহিম"}'.encode(), "application/json", "json")


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Pem]:
    directory = tmp_path_factory.mktemp("pki")
    bank = Authority.make(directory, "bank-ca")
    stranger = Authority.make(directory, "other-ca")
    return {
        "ca": bank.pem,
        "server": bank.issue(directory, "receiver", server=True),
        "client": bank.issue(directory, "ocricr", server=False),
        "untrusted": stranger.issue(directory, "impostor", server=True),
    }


def destination(url: str, *, mutual_tls: bool = False) -> DestinationView:
    return DestinationView(
        DestinationId.new(),
        "CBS",
        "webhook",
        "json",
        None,
        True,
        None,
        (),
        "plain",
        "active",
        T0,
        T0,
        url,
        mutual_tls,
    )


def delivery(url: str, *, mutual_tls: bool = False, key: bytes | None = KEY) -> Delivery:
    return Delivery(
        TenantId.new(),
        DeliveryId.new(),
        DocumentId.new(),
        destination(url, mutual_tls=mutual_tls),
        key,
    )


def exporter(
    pki: dict[str, Pem],
    hosts: tuple[str, ...] = ("localhost",),
    *,
    timeout: float = 5.0,
    client_cert: Path | None = None,
    client_key: Path | None = None,
) -> WebhookExporter:
    return WebhookExporter(
        hosts,
        FakeClock(T0),
        ca_file=pki["ca"].cert,
        client_cert=client_cert,
        client_key=client_key,
        timeout=timeout,
    )


def reason(exc: pytest.ExceptionInfo[DeliveryError]) -> tuple[str, bool, int | None]:
    return str(exc.value.reason), exc.value.retryable, exc.value.response_status


def test_the_webhook_passes_the_contract_and_signs_each_request(pki: dict[str, Pem]) -> None:
    with receiving(pki["server"]) as receiver:
        target = delivery(receiver.url)

        def received() -> list[bytes]:
            unique = {r.headers["idempotency-key"]: r.body for r in receiver.requests}
            return list(unique.values())

        receipt = check_exporter(
            exporter(pki), target, PAYLOAD, received, failing=delivery(receiver.url, key=None)
        )
        assert receipt.response_status == 200
        assert receipt.target == f"https://localhost:{receiver.port}/hooks/ocr"  # no query
        first = receiver.requests[0]
        assert first.path == "/hooks/ocr?source=test"
        assert first.body == PAYLOAD.body
        h = first.headers
        assert h["content-type"] == "application/json"
        assert h["idempotency-key"] == h["x-ocricr-delivery"] == str(target.delivery_id)
        assert h["x-ocricr-document"] == str(target.document_id)
        assert h["x-ocricr-content-sha256"] == hashlib.sha256(PAYLOAD.body).hexdigest()
        # A receiver recomputes over "<t>.<delivery id>." + body, compares in constant time.
        fields = dict(part.split("=", 1) for part in h["x-ocricr-signature"].split(","))
        assert fields["t"] == str(int(T0.timestamp()))
        message = f"{fields['t']}.{h['idempotency-key']}.".encode() + first.body
        expected = hmac.new(KEY, message, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(fields["v1"], expected)
        assert h["x-ocricr-signature"] == sign(
            KEY, int(T0.timestamp()), str(target.delivery_id), PAYLOAD.body
        )


def test_redirects_are_never_followed(pki: dict[str, Pem]) -> None:
    with receiving(pki["server"]) as receiver:
        receiver.status = 307
        receiver.headers = {"Location": "https://localhost:1/elsewhere"}
        with pytest.raises(DeliveryError) as refused:
            exporter(pki).deliver(delivery(receiver.url), PAYLOAD)
        assert reason(refused) == ("webhook_redirect_refused", False, 307)
        assert len(receiver.requests) == 1


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (500, "webhook_server_error", True),
        (503, "webhook_server_error", True),
        (429, "webhook_busy", True),
        (408, "webhook_busy", True),
        (400, "webhook_rejected", False),
        (401, "webhook_rejected", False),
        (409, "webhook_rejected", False),
    ],
)
def test_statuses_are_retried_or_refused(
    pki: dict[str, Pem], status: int, code: str, retryable: bool
) -> None:
    with receiving(pki["server"]) as receiver:
        receiver.status = status
        with pytest.raises(DeliveryError) as failed:
            exporter(pki).deliver(delivery(receiver.url), PAYLOAD)
        assert reason(failed) == (code, retryable, status)


def test_a_certificate_from_another_authority_is_refused(pki: dict[str, Pem]) -> None:
    with receiving(pki["untrusted"]) as receiver:
        with pytest.raises(DeliveryError) as failed:
            exporter(pki).deliver(delivery(receiver.url), PAYLOAD)
        assert reason(failed) == ("webhook_tls_failed", True, None)
        assert receiver.requests == []


def test_mutual_tls_presents_the_client_certificate(pki: dict[str, Pem]) -> None:
    with receiving(pki["server"], client_ca=pki["ca"].cert) as receiver:
        without = exporter(pki)
        with pytest.raises(DeliveryError) as unset:
            without.deliver(delivery(receiver.url, mutual_tls=True), PAYLOAD)
        assert reason(unset) == ("client_certificate_unset", False, None)
        with pytest.raises(DeliveryError) as refused:  # the receiver insists on a certificate
            without.deliver(delivery(receiver.url), PAYLOAD)
        assert reason(refused)[0] in ("webhook_tls_failed", "webhook_unreachable")
        mutual = exporter(pki, client_cert=pki["client"].cert, client_key=pki["client"].key)
        assert (
            mutual.deliver(delivery(receiver.url, mutual_tls=True), PAYLOAD).response_status == 200
        )
        assert len(receiver.requests) == 1


def test_hosts_must_be_allowlisted_at_delivery_too(pki: dict[str, Pem]) -> None:
    with receiving(pki["server"]) as receiver:
        for hosts in ((), ("cbs.bank.local",), ("localhost:1",)):
            with pytest.raises(DeliveryError) as refused:
                exporter(pki, hosts).deliver(delivery(receiver.url), PAYLOAD)
            assert reason(refused) == ("webhook_host_not_allowed", False, None)
        ok = exporter(pki, (f"localhost:{receiver.port}",)).deliver(delivery(receiver.url), PAYLOAD)
        assert ok.response_status == 200
        assert len(receiver.requests) == 1


def test_a_slow_receiver_times_out(pki: dict[str, Pem]) -> None:
    with receiving(pki["server"]) as receiver:
        receiver.delay = 1.0
        with pytest.raises(DeliveryError) as failed:
            exporter(pki, timeout=0.2).deliver(delivery(receiver.url), PAYLOAD)
        assert reason(failed) == ("webhook_timeout", True, None)


def test_nothing_listening_is_unreachable(pki: dict[str, Pem]) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(DeliveryError) as failed:
        exporter(pki).deliver(delivery(f"https://localhost:{port}/x"), PAYLOAD)
    assert reason(failed) == ("webhook_unreachable", True, None)


def test_a_stored_url_that_is_not_https_is_never_called(pki: dict[str, Pem]) -> None:
    target = replace(delivery("https://localhost/x"), destination=destination("http://localhost/x"))
    with pytest.raises(DeliveryError) as refused:
        exporter(pki).deliver(target, PAYLOAD)
    assert reason(refused) == ("webhook_url_not_https", False, None)


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("http://cbs.bank.local/hook", "webhook_url_not_https"),
        ("ftp://cbs.bank.local/hook", "webhook_url_not_https"),
        ("https://user:pw@cbs.bank.local/hook", "webhook_url_invalid"),
        ("https://cbs.bank.local/hook#frag", "webhook_url_invalid"),
        ("https:///hook", "webhook_url_invalid"),
        ("https://cbs.bank.local:99999/hook", "webhook_url_invalid"),
        ("https://cbs.bank.local/a b", "webhook_url_invalid"),
    ],
)
def test_bad_urls_are_refused(url: str, code: str) -> None:
    with pytest.raises(UrlError) as refused:
        parse_url(url)
    assert refused.value.code == code


def test_good_urls_parse() -> None:
    assert parse_url("https://CBS.bank.local:8443/hooks?x=1").hostname == "cbs.bank.local"
