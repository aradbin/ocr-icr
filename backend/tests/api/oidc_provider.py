"""A small in-process OpenID Connect provider for tests (Phase 1 plan §5.10; ADR 0026).

It implements the client's ``Transport``, so no sockets are needed: discovery, JWKS, an authorize
step (what the browser would do) and the token endpoint, with single-use codes, PKCE and client
authentication checked as a real provider would. ``tweak`` changes the next ID token to build the
attack cases.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from joserfc import jwk, jwt

from ocricr.api.oidc.tokens import LoginError

ISSUER = "https://idp.test/realms/bank"
CLIENT_ID = "ocricr"
CLIENT_SECRET = "test-client-secret"  # noqa: S105 - test provider only
REDIRECT = "https://ocr.test/api/v1/auth/callback"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def token_hash(value: str) -> str:
    return b64(hashlib.sha256(value.encode()).digest()[:16])


@dataclass
class Grant:
    client_id: str
    redirect_uri: str
    nonce: str
    challenge: str
    subject: str


@dataclass
class FakeProvider:
    now: Callable[[], int]
    keys: list[jwk.RSAKey] = field(
        default_factory=lambda: [
            jwk.RSAKey.generate_key(2048, parameters={"kid": "k1", "use": "sig"}, private=True)
        ]
    )
    metadata_overrides: dict[str, Any] = field(default_factory=dict)
    grants: dict[str, Grant] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    tweak: Callable[[dict[str, Any], dict[str, Any]], str | None] | None = None
    """Gets (header, claims) of the next ID token to change in place; may return a whole token."""
    acr: str | None = "mfa"
    amr: list[str] = field(default_factory=lambda: ["pwd", "otp"])
    auth_age: int = 0

    # ---------------------------------------------------------------- Transport

    def get_json(self, url: str) -> dict[str, Any]:
        self.calls.append(f"GET {url}")
        if url == ISSUER + "/.well-known/openid-configuration":
            return {
                "issuer": ISSUER,
                "authorization_endpoint": ISSUER + "/protocol/openid-connect/auth",
                "token_endpoint": ISSUER + "/protocol/openid-connect/token",
                "jwks_uri": ISSUER + "/protocol/openid-connect/certs",
                "end_session_endpoint": ISSUER + "/protocol/openid-connect/logout",
                "code_challenge_methods_supported": ["plain", "S256"],
                **self.metadata_overrides,
            }
        if url == ISSUER + "/protocol/openid-connect/certs":
            return {"keys": [k.as_dict(private=False) for k in self.keys]}
        raise LoginError("idp_error_response")

    def post_form(self, url: str, form: Mapping[str, str], auth: tuple[str, str]) -> dict[str, Any]:
        self.calls.append(f"POST {url}")
        if url != ISSUER + "/protocol/openid-connect/token":
            raise LoginError("idp_error_response")
        if auth != (CLIENT_ID, CLIENT_SECRET) or form.get("grant_type") != "authorization_code":
            raise LoginError("idp_error_response")
        grant = self.grants.pop(form.get("code", ""), None)  # single use
        if grant is None or grant.redirect_uri != form.get("redirect_uri"):
            raise LoginError("idp_error_response")
        verifier = form.get("code_verifier", "")
        if not hmac.compare_digest(
            b64(hashlib.sha256(verifier.encode()).digest()), grant.challenge
        ):
            raise LoginError("idp_error_response")
        access = secrets.token_urlsafe(24)
        return {
            "access_token": access,
            "token_type": "Bearer",
            "id_token": self.id_token(grant, access),
        }

    # ---------------------------------------------------------------- the browser's part

    def authorize(self, url: str, subject: str = "user-1") -> tuple[str, str]:
        """Sign the user in: returns (state, code) as the callback would receive them."""
        params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert params["response_type"] == "code"
        assert params["code_challenge_method"] == "S256"
        code = secrets.token_urlsafe(16)
        self.grants[code] = Grant(
            params["client_id"],
            params["redirect_uri"],
            params["nonce"],
            params["code_challenge"],
            subject,
        )
        return params["state"], code

    def id_token(self, grant: Grant, access_token: str) -> str:
        now = self.now()
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "sub": grant.subject,
            "aud": grant.client_id,
            "exp": now + 300,
            "iat": now,
            "auth_time": now - self.auth_age,
            "nonce": grant.nonce,
            "at_hash": token_hash(access_token),
            "amr": self.amr,
            "groups": ["ocr-operators"],
        }
        if self.acr is not None:
            claims["acr"] = self.acr
        key = self.keys[-1]
        header: dict[str, Any] = {"alg": "RS256", "kid": key.kid}
        if self.tweak is not None:
            replaced = self.tweak(header, claims)
            if replaced is not None:
                return replaced
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(header, claims, key, algorithms=[header["alg"]])

    def rotate(self, kid: str) -> None:
        self.keys.append(
            jwk.RSAKey.generate_key(2048, parameters={"kid": kid, "use": "sig"}, private=True)
        )

    # ---------------------------------------------------------------- forged tokens

    def unsigned(self, claims: dict[str, Any]) -> str:
        header = b64(json.dumps({"alg": "none", "kid": self.keys[-1].kid}).encode())
        return f"{header}.{b64(json.dumps(claims).encode())}."

    def hmac_with_public_key(self, claims: dict[str, Any]) -> str:
        secret = self.keys[-1].as_pem(private=False)
        header = b64(json.dumps({"alg": "HS256", "kid": self.keys[-1].kid}).encode())
        body = b64(json.dumps(claims).encode())
        mac = hmac.new(secret, f"{header}.{body}".encode(), hashlib.sha256).digest()
        return f"{header}.{body}.{b64(mac)}"
