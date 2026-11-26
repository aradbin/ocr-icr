"""ID-token validation (Phase 1 plan §5.10, threat T21; ADR 0026).

joserfc verifies the JWS: the algorithm must be on our allowlist (never ``none``, never HMAC, so a
public key can't be used as an HMAC secret) and the signature must verify with the provider's key
named by ``kid``. Every OpenID Connect claim rule is checked here, explicitly, and each failure has
its own constant reason code for the audit log. Nothing from the token appears in a reason.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from joserfc import jws
from joserfc.errors import (
    BadSignatureError,
    InvalidKeyIdError,
    JoseError,
    MissingKeyError,
    UnsupportedAlgorithmError,
)
from joserfc.jwk import KeySet

ALLOWED_ALGORITHMS: Final = ("RS256", "PS256", "ES256")
_HASHES: Final = {"RS256": hashlib.sha256, "PS256": hashlib.sha256, "ES256": hashlib.sha256}
MAX_TOKEN_BYTES: Final = 16_384


class LoginError(Exception):
    """A sign-in was refused. ``reason`` is a constant code for audit, never token content."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Expected:
    issuer: str
    client_id: str
    nonce: str
    now: int
    leeway: int = 60
    access_token: str | None = None
    max_age: int | None = None
    """Seconds since the user last authenticated (re-authentication); requires ``auth_time``."""
    acr_values: frozenset[str] = frozenset()
    """Any of these ``acr`` values satisfies the MFA requirement."""
    amr_values: frozenset[str] = frozenset()
    """Any of these ``amr`` entries satisfies the MFA requirement."""
    algorithms: Sequence[str] = ALLOWED_ALGORITHMS


@dataclass(frozen=True, slots=True)
class IdTokenClaims:
    subject: str
    """The IdP's stable user identifier (``sub``)."""
    auth_time: int | None
    acr: str | None
    amr: tuple[str, ...]
    expires_at: int
    claims: Mapping[str, Any]
    """All claims, for role mapping (groups) in step 11. May hold personal data: never log it."""


def key_id(token: str) -> tuple[str, str | None]:
    """(alg, kid) from the unverified header, after the size and algorithm checks."""
    if len(token) > MAX_TOKEN_BYTES or token.count(".") != 2:
        raise LoginError("token_malformed")
    try:
        header = json.loads(_b64decode(token.split(".", 1)[0]))
    except (ValueError, UnicodeDecodeError):
        raise LoginError("token_malformed") from None
    if not isinstance(header, dict):
        raise LoginError("token_malformed")
    alg, kid = header.get("alg"), header.get("kid")
    if not isinstance(alg, str) or alg not in ALLOWED_ALGORITHMS:
        raise LoginError("algorithm_not_allowed")
    if kid is not None and not isinstance(kid, str):
        raise LoginError("token_malformed")
    return alg, kid


def _b64decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _token_hash(value: str, alg: str) -> str:
    digest = _HASHES[alg](value.encode()).digest()
    return base64.urlsafe_b64encode(digest[: len(digest) // 2]).rstrip(b"=").decode()


def _optional_int(claims: Mapping[str, Any], name: str) -> int | None:
    value = claims.get(name)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise LoginError(f"{name}_invalid")
    return value


def _required_int(claims: Mapping[str, Any], name: str) -> int:
    value = _optional_int(claims, name)
    if value is None:
        raise LoginError(f"{name}_missing")
    return value


def validate_id_token(token: str, keys: KeySet, expected: Expected) -> IdTokenClaims:
    alg, _ = key_id(token)
    if alg not in expected.algorithms:
        raise LoginError("algorithm_not_allowed")
    try:
        verified = jws.deserialize_compact(token, keys, algorithms=list(expected.algorithms))
        claims = json.loads(verified.payload)
    except BadSignatureError:
        raise LoginError("signature_invalid") from None
    except (MissingKeyError, InvalidKeyIdError):
        raise LoginError("key_unknown") from None
    except UnsupportedAlgorithmError:
        raise LoginError("algorithm_not_allowed") from None
    except (JoseError, ValueError, TypeError, UnicodeDecodeError):
        raise LoginError("token_invalid") from None
    if not isinstance(claims, dict):
        raise LoginError("token_invalid")
    return _check_claims(claims, alg, expected)


def _check_claims(claims: dict[str, Any], alg: str, expected: Expected) -> IdTokenClaims:
    if claims.get("iss") != expected.issuer:
        raise LoginError("issuer_mismatch")
    audience = claims.get("aud")
    audiences = [audience] if isinstance(audience, str) else audience
    if not isinstance(audiences, list) or not all(isinstance(a, str) for a in audiences):
        raise LoginError("audience_invalid")
    if expected.client_id not in audiences:
        raise LoginError("audience_mismatch")
    if (len(audiences) > 1 or "azp" in claims) and claims.get("azp") != expected.client_id:
        raise LoginError("azp_mismatch")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject or len(subject) > 255:
        raise LoginError("subject_invalid")

    now, leeway = expected.now, expected.leeway
    expires = _required_int(claims, "exp")
    issued = _required_int(claims, "iat")
    not_before = _optional_int(claims, "nbf")
    if expires <= now - leeway:
        raise LoginError("token_expired")
    if issued > now + leeway:
        raise LoginError("issued_in_future")
    if not_before is not None and not_before > now + leeway:
        raise LoginError("token_not_yet_valid")

    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not hmac.compare_digest(nonce, expected.nonce):
        raise LoginError("nonce_mismatch")
    if "at_hash" in claims:
        if expected.access_token is None or not isinstance(claims["at_hash"], str):
            raise LoginError("at_hash_mismatch")
        if not hmac.compare_digest(claims["at_hash"], _token_hash(expected.access_token, alg)):
            raise LoginError("at_hash_mismatch")

    auth_time = _optional_int(claims, "auth_time")
    if expected.max_age is not None:
        auth_time = _required_int(claims, "auth_time")
        if auth_time > now + leeway:
            raise LoginError("auth_time_invalid")
        if now - auth_time > expected.max_age + leeway:
            raise LoginError("reauthentication_stale")

    acr = claims.get("acr")
    if acr is not None and not isinstance(acr, str):
        raise LoginError("acr_invalid")
    amr_raw = claims.get("amr", [])
    if not isinstance(amr_raw, list) or not all(isinstance(m, str) for m in amr_raw):
        raise LoginError("amr_invalid")
    amr = tuple(amr_raw)
    if expected.acr_values or expected.amr_values:
        satisfied = (acr in expected.acr_values) or bool(expected.amr_values.intersection(amr))
        if not satisfied:
            raise LoginError("mfa_missing")
    return IdTokenClaims(subject, auth_time, acr, amr, expires, claims)
