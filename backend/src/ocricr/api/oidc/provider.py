"""Provider discovery and the signing-key cache (ADR 0026)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from ocricr.api.oidc.tokens import LoginError
from ocricr.api.oidc.transport import Transport

MIN_REFRESH_SECONDS: Final = 60.0
"""An unknown ``kid`` refreshes the key set at most this often, so forged ``kid`` values can't make
us hammer the IdP."""
MAX_AGE_SECONDS: Final = 3600.0
"""Keys are refreshed at least hourly, so a key the IdP retired stops being trusted."""


@dataclass(frozen=True, slots=True)
class ProviderMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None


def _url(data: dict[str, Any], name: str, required: bool = True) -> str | None:
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value:
        raise LoginError("idp_metadata_invalid")
    return value


def discover(transport: Transport, issuer: str) -> ProviderMetadata:
    data = transport.get_json(issuer.rstrip("/") + "/.well-known/openid-configuration")
    if data.get("issuer") != issuer:
        raise LoginError("idp_issuer_mismatch")
    methods = data.get("code_challenge_methods_supported")
    if methods is not None and "S256" not in methods:
        raise LoginError("idp_pkce_unsupported")
    return ProviderMetadata(
        issuer=issuer,
        authorization_endpoint=str(_url(data, "authorization_endpoint")),
        token_endpoint=str(_url(data, "token_endpoint")),
        jwks_uri=str(_url(data, "jwks_uri")),
        end_session_endpoint=_url(data, "end_session_endpoint", required=False),
    )


class JwksCache:
    def __init__(
        self,
        transport: Transport,
        jwks_uri: str,
        monotonic: Callable[[], float] = time.monotonic,
        min_refresh: float = MIN_REFRESH_SECONDS,
        max_age: float = MAX_AGE_SECONDS,
    ) -> None:
        self._transport, self._uri, self._now = transport, jwks_uri, monotonic
        self._min_refresh, self._max_age = min_refresh, max_age
        self._keys: KeySet | None = None
        self._fetched = float("-inf")
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        data = self._transport.get_json(self._uri)
        keys = data.get("keys")
        if not isinstance(keys, list):
            raise LoginError("idp_jwks_invalid")
        # Only signing keys; encryption keys and private material are not ours to use.
        usable = [
            k for k in keys if isinstance(k, dict) and k.get("use", "sig") == "sig" and "d" not in k
        ]
        try:
            self._keys = KeySet.import_key_set({"keys": usable})
        except (JoseError, ValueError, TypeError):
            raise LoginError("idp_jwks_invalid") from None
        self._fetched = self._now()

    def _has(self, kid: str | None) -> bool:
        if self._keys is None:
            return False
        if kid is None:
            return len(self._keys.keys) == 1
        return any(k.kid == kid for k in self._keys.keys)

    def keys_for(self, kid: str | None) -> KeySet:
        """The key set, holding ``kid``. Refreshes when it is unknown (rate limited) or old."""
        with self._lock:
            age = self._now() - self._fetched
            stale = self._keys is None or age > self._max_age
            unknown = not self._has(kid) and age > self._min_refresh
            if stale or unknown:
                self._refresh()
            if not self._has(kid) or self._keys is None:
                raise LoginError("key_unknown")
            return self._keys
