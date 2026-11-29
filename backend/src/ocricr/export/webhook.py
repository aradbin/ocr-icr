"""Webhook exporter: signed HTTPS POSTs to allowlisted hosts (Phase 1 plan §5.15; ADR 0032).

- **HTTPS only**, TLS 1.2 or later, verified against the bank's CA bundle
  (``export.webhook_ca_file``) or the system store; never a bundled CA list.
- **Allowlisted hosts** (T40): the URL's host must be in ``export.webhook_allowed_hosts``,
  set by the installation. It is checked when a destination is proposed and again at every
  delivery, so removing a host from the settings stops deliveries to it at once.
- **No redirects** are followed: a 3xx is a refusal (``webhook_redirect_refused``).
- **No proxies:** the connection goes straight to the host; proxy environment variables are
  ignored.
- **Mutual TLS** per destination, with the installation's client certificate.
- **Signed** (T41): ``X-Ocricr-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>`` over
  ``"<t>.<delivery id>." + body`` with the destination's secret, and ``Idempotency-Key`` equal to
  the delivery ID, which stays the same when a delivery is repeated.
- **Outcomes:** 2xx delivered; 408, 429 and 5xx retried; timeouts, refused connections and TLS
  failures retried; other statuses refused for good. At most 64 KiB of the response is read and
  discarded: nothing the receiver says is stored or logged, only its status.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import ssl
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from ocricr.admin.api import UrlError, host_allowed, parse_url
from ocricr.core.clock import Clock
from ocricr.core.safe import SafeStr
from ocricr.export.interface import Delivery, DeliveryError, Payload, Receipt

KIND: Final = "webhook"
SIGNATURE_HEADER: Final = "X-Ocricr-Signature"
MAX_RESPONSE: Final = 64 * 1024
USER_AGENT: Final = "ocricr-export/1"


def sign(key: bytes, timestamp: int, delivery_id: str, body: bytes) -> str:
    """The signature header's value. Receivers recompute it and compare in constant time."""
    message = f"{timestamp}.{delivery_id}.".encode() + body
    digest = hmac.new(key, message, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _fail(code: str, *, retryable: bool, status: int | None = None) -> DeliveryError:
    return DeliveryError(SafeStr(code), retryable=retryable, response_status=status)


def tls_context(
    ca_file: Path | None, client_cert: Path | None = None, client_key: Path | None = None
) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=None if ca_file is None else str(ca_file))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if client_cert is not None and client_key is not None:
        context.load_cert_chain(str(client_cert), str(client_key))
    return context


class WebhookExporter:
    kind = KIND

    def __init__(
        self,
        allowed_hosts: Sequence[str],
        clock: Clock,
        *,
        ca_file: Path | None = None,
        client_cert: Path | None = None,
        client_key: Path | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.allowed = tuple(allowed_hosts)
        self.clock, self.timeout = clock, timeout
        self.plain = tls_context(ca_file)
        self.mutual = (
            tls_context(ca_file, client_cert, client_key)
            if client_cert is not None and client_key is not None
            else None
        )

    def deliver(self, delivery: Delivery, payload: Payload) -> Receipt:
        destination = delivery.destination
        try:
            parts = parse_url(destination.url or "")
        except UrlError as exc:
            raise _fail(exc.code, retryable=False) from None
        if not host_allowed(parts, self.allowed):
            raise _fail("webhook_host_not_allowed", retryable=False)
        context = self.plain
        if destination.mutual_tls:
            if self.mutual is None:
                raise _fail("client_certificate_unset", retryable=False)
            context = self.mutual
        if not delivery.signing_key:
            raise _fail("signing_key_missing", retryable=False)
        timestamp = int(self.clock.now().timestamp())
        headers = {
            "Content-Type": payload.content_type,
            "User-Agent": USER_AGENT,
            "Idempotency-Key": str(delivery.delivery_id),
            "X-Ocricr-Delivery": str(delivery.delivery_id),
            "X-Ocricr-Document": str(delivery.document_id),
            "X-Ocricr-Content-Sha256": payload.sha256,
            SIGNATURE_HEADER: sign(
                delivery.signing_key, timestamp, str(delivery.delivery_id), payload.body
            ),
        }
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        host = parts.hostname or ""
        connection = http.client.HTTPSConnection(
            host, parts.port or 443, context=context, timeout=self.timeout
        )
        try:
            connection.request("POST", path, body=payload.body, headers=headers)
            response = connection.getresponse()
            status = response.status
            response.read(MAX_RESPONSE)
        except ssl.SSLError:
            raise _fail("webhook_tls_failed", retryable=True) from None
        except TimeoutError:
            raise _fail("webhook_timeout", retryable=True) from None
        except (OSError, http.client.HTTPException):
            raise _fail("webhook_unreachable", retryable=True) from None
        finally:
            connection.close()
        target = f"https://{parts.netloc.lower()}{parts.path or '/'}"
        if 200 <= status < 300:
            return Receipt(target=target, response_status=status)
        if 300 <= status < 400:
            raise _fail("webhook_redirect_refused", retryable=False, status=status)
        if status in (408, 429):
            raise _fail("webhook_busy", retryable=True, status=status)
        if 500 <= status < 600:
            raise _fail("webhook_server_error", retryable=True, status=status)
        raise _fail("webhook_rejected", retryable=False, status=status)
