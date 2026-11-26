"""Authorization code flow with PKCE, the backend as confidential client (plan §5.10; ADR 0026).

``begin`` makes the redirect to the IdP and a ``PendingLogin`` (state, nonce, PKCE verifier) that
the caller keeps server-side, keyed by state, and uses **once**. ``complete`` checks the returned
state, exchanges the code at the token endpoint with the client secret and the verifier, and
validates the ID token. Tokens never reach the browser; nothing from them is logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlencode

from ocricr.api.oidc.provider import JwksCache, ProviderMetadata, discover
from ocricr.api.oidc.tokens import Expected, IdTokenClaims, LoginError, key_id, validate_id_token
from ocricr.api.oidc.transport import Transport

LOGIN_TIMEOUT_SECONDS: Final = 600
"""A sign-in must come back from the IdP within this time."""
MAX_CODE_LENGTH: Final = 4096


@dataclass(frozen=True, slots=True)
class OidcConfig:
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    scopes: tuple[str, ...] = ("openid",)
    mfa_acr_values: frozenset[str] = frozenset()
    mfa_amr_values: frozenset[str] = frozenset()
    reauth_max_age: int = 300
    clock_skew: int = 60


@dataclass(frozen=True, slots=True)
class PendingLogin:
    state: str
    nonce: str
    code_verifier: str
    created_at: int
    reauth: bool


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class OidcClient:
    def __init__(
        self,
        config: OidcConfig,
        transport: Transport,
        now: Callable[[], int],
        jwks: Callable[[str], JwksCache] | None = None,
    ) -> None:
        self.config, self._transport, self._now = config, transport, now
        self._jwks_factory = jwks or (lambda uri: JwksCache(transport, uri))
        self._metadata: ProviderMetadata | None = None
        self._jwks: JwksCache | None = None
        self._lock = threading.Lock()

    def _provider(self) -> tuple[ProviderMetadata, JwksCache]:
        with self._lock:
            if self._metadata is None or self._jwks is None:
                self._metadata = discover(self._transport, self.config.issuer)
                self._jwks = self._jwks_factory(self._metadata.jwks_uri)
            return self._metadata, self._jwks

    def logout_url(self) -> str | None:
        """Where to send the browser to end the IdP's own session too, if it supports that."""
        metadata, _ = self._provider()
        if metadata.end_session_endpoint is None:
            return None
        separator = "&" if "?" in metadata.end_session_endpoint else "?"
        return (
            metadata.end_session_endpoint
            + separator
            + urlencode({"client_id": self.config.client_id})
        )

    def begin(self, *, reauth: bool = False) -> tuple[str, PendingLogin]:
        """The IdP URL to redirect the browser to, and what to remember until it comes back."""
        metadata, _ = self._provider()
        pending = PendingLogin(
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            code_verifier=secrets.token_urlsafe(64),
            created_at=self._now(),
            reauth=reauth,
        )
        params = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": self.config.redirect_uri,
            "scope": " ".join(self.config.scopes),
            "state": pending.state,
            "nonce": pending.nonce,
            "code_challenge": _b64(hashlib.sha256(pending.code_verifier.encode()).digest()),
            "code_challenge_method": "S256",
        }
        if self.config.mfa_acr_values:
            params["acr_values"] = " ".join(sorted(self.config.mfa_acr_values))
        if reauth:
            params["prompt"] = "login"
            params["max_age"] = str(self.config.reauth_max_age)
        separator = "&" if "?" in metadata.authorization_endpoint else "?"
        return metadata.authorization_endpoint + separator + urlencode(params), pending

    def complete(self, pending: PendingLogin, state: str, code: str) -> IdTokenClaims:
        """Finish a sign-in from the IdP's callback parameters; raises ``LoginError``."""
        now = self._now()
        if not hmac.compare_digest(state.encode(), pending.state.encode()):
            raise LoginError("state_mismatch")
        if now - pending.created_at > LOGIN_TIMEOUT_SECONDS:
            raise LoginError("login_expired")
        if not code or len(code) > MAX_CODE_LENGTH:
            raise LoginError("code_invalid")
        metadata, jwks = self._provider()
        response = self._transport.post_form(
            metadata.token_endpoint,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.config.redirect_uri,
                "code_verifier": pending.code_verifier,
            },
            auth=(self.config.client_id, self.config.client_secret),
        )
        id_token = response.get("id_token")
        access_token = response.get("access_token")
        if not isinstance(id_token, str):
            raise LoginError("id_token_missing")
        if access_token is not None and not isinstance(access_token, str):
            raise LoginError("token_response_invalid")
        _, kid = key_id(id_token)
        expected = Expected(
            issuer=self.config.issuer,
            client_id=self.config.client_id,
            nonce=pending.nonce,
            now=now,
            leeway=self.config.clock_skew,
            access_token=access_token,
            max_age=self.config.reauth_max_age if pending.reauth else None,
            acr_values=self.config.mfa_acr_values,
            amr_values=self.config.mfa_amr_values,
        )
        return validate_id_token(id_token, jwks.keys_for(kid), expected)
