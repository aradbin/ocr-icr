"""The ``Exporter`` plugin contract (Phase 1 plan §8; ADR 0032). Every exporter passes it.

- it declares the destination kind it serves;
- a delivery returns a ``Receipt`` and the receiver gets exactly the payload bytes;
- repeating a delivery (same ID: a crash before its receipt was stored) is harmless: the
  receiver still has one copy, with the same bytes;
- failures are ``DeliveryError`` with a ``SafeStr`` reason, never other exceptions.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from ocricr.core.safe import SafeStr
from ocricr.export.api import Delivery, DeliveryError, Exporter, Payload, Receipt


def check_exporter(
    exporter: Exporter,
    delivery: Delivery,
    payload: Payload,
    received: Callable[[], list[bytes]],
    failing: Delivery | None = None,
) -> Receipt:
    """``received`` lists what the receiver holds; ``failing`` is a delivery that must fail."""
    assert isinstance(exporter, Exporter)
    assert exporter.kind == delivery.destination.kind
    receipt = exporter.deliver(delivery, payload)
    assert isinstance(receipt, Receipt)
    assert received() == [payload.body]
    again = exporter.deliver(delivery, payload)
    assert again == receipt
    assert received() == [payload.body]
    if failing is not None:
        with pytest.raises(DeliveryError) as refused:
            exporter.deliver(failing, payload)
        assert isinstance(refused.value.reason, SafeStr)
        assert isinstance(refused.value.retryable, bool)
    return receipt
