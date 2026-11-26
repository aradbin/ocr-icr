"""OIDC library spike for ADR 0026: ID-token validation, Authlib 1.9 vs a thin layer on joserfc.

Each candidate validates a valid ID token and the attack cases of Phase 1 plan §5.10 (threat T21).
Both libraries come from a throwaway environment, not the project:

    uv run --with "authlib==1.9.10" --with "joserfc==1.8.0" \\
        python scripts/spikes/oidc_libraries.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import warnings
from collections.abc import Callable
from typing import Any

from joserfc import jwk, jwt
from joserfc.jwt import JWTClaimsRegistry

ISSUER = "https://idp.example.test/realms/bank"
CLIENT = "ocricr"
NONCE = "n-0S6_WzA2Mj"
ACCESS = "access-token-value"
ALLOWED = ["RS256", "PS256", "ES256"]
NOW = int(time.time())

KEY = jwk.RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)
OTHER = jwk.RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)
UNKNOWN = jwk.RSAKey.generate_key(2048, parameters={"kid": "k9"}, private=True)
PUBLIC_JWKS = {"keys": [KEY.as_dict(private=False)]}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def at_hash(token: str) -> str:
    return b64(hashlib.sha256(token.encode()).digest()[:16])


def claims(**changes: Any) -> dict[str, Any]:
    base = {
        "iss": ISSUER,
        "sub": "user-1",
        "aud": CLIENT,
        "exp": NOW + 300,
        "iat": NOW,
        "nonce": NONCE,
        "at_hash": at_hash(ACCESS),
    }
    base.update(changes)
    return {k: v for k, v in base.items() if v is not None}


def signed(payload: dict[str, Any], key: jwk.RSAKey = KEY, alg: str = "RS256") -> str:
    return jwt.encode({"alg": alg, "kid": key.kid}, payload, key, algorithms=[alg])


def unsigned(payload: dict[str, Any]) -> str:
    header = b64(json.dumps({"alg": "none", "kid": "k1"}).encode())
    return f"{header}.{b64(json.dumps(payload).encode())}."


def key_confusion(payload: dict[str, Any]) -> str:
    """HS256 with the RSA public key's PEM as the HMAC secret."""
    secret = KEY.as_pem(private=False)
    header = b64(json.dumps({"alg": "HS256", "kid": "k1"}).encode())
    body = b64(json.dumps(payload).encode())
    mac = hmac.new(secret, f"{header}.{body}".encode(), hashlib.sha256).digest()
    return f"{header}.{body}.{b64(mac)}"


def tampered() -> str:
    header, _, signature = signed(claims()).split(".")
    body = b64(json.dumps(claims(sub="admin")).encode())
    return f"{header}.{body}.{signature}"


CASES: dict[str, tuple[str, bool]] = {
    "valid": (signed(claims()), True),
    "alg none": (unsigned(claims()), False),
    "HS256 key confusion": (key_confusion(claims()), False),
    "RS512 (not allowlisted)": (signed(claims(), alg="RS512"), False),
    "tampered payload": (tampered(), False),
    "signed by another key, same kid": (signed(claims(), OTHER), False),
    "unknown kid": (signed(claims(), UNKNOWN), False),
    "wrong issuer": (signed(claims(iss="https://evil.test")), False),
    "wrong audience": (signed(claims(aud="other-app")), False),
    "extra audience, no azp": (signed(claims(aud=[CLIENT, "other-app"])), False),
    "azp of another client": (signed(claims(azp="other-app")), False),
    "expired": (signed(claims(exp=NOW - 120)), False),
    "missing exp": (signed(claims(exp=None)), False),
    "not yet valid (nbf)": (signed(claims(nbf=NOW + 600)), False),
    "replayed / wrong nonce": (signed(claims(nonce="other")), False),
    "missing nonce": (signed(claims(nonce=None)), False),
    "at_hash mismatch": (signed(claims(at_hash=at_hash("another-access-token"))), False),
}


def with_joserfc(token: str) -> None:
    """The thin layer: joserfc for JWS and registered claims, our checks for the OIDC rest."""
    keys = jwk.KeySet.import_key_set(PUBLIC_JWKS)
    decoded = jwt.decode(token, keys, algorithms=ALLOWED)
    JWTClaimsRegistry(
        leeway=60,
        iss={"essential": True, "value": ISSUER},
        aud={"essential": True, "value": CLIENT},
        sub={"essential": True},
        exp={"essential": True},
        iat={"essential": True},
        nonce={"essential": True, "value": NONCE},
    ).validate(decoded.claims)
    c = decoded.claims
    audiences = c["aud"] if isinstance(c["aud"], list) else [c["aud"]]
    if (len(audiences) > 1 or "azp" in c) and c.get("azp") != CLIENT:
        raise ValueError("azp")
    if "at_hash" in c and not hmac.compare_digest(c["at_hash"], at_hash(ACCESS)):
        raise ValueError("at_hash")


def with_authlib(token: str) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # authlib.jose is deprecated (see the report)
        from authlib.jose import JsonWebKey
        from authlib.jose import jwt as ajwt
        from authlib.oidc.core import CodeIDToken
    found = ajwt.decode(
        token,
        key=JsonWebKey.import_key_set(PUBLIC_JWKS),
        claims_cls=CodeIDToken,
        claims_options={"iss": {"values": [ISSUER]}},
        claims_params={"nonce": NONCE, "client_id": CLIENT, "access_token": ACCESS},
    )
    found.validate(leeway=60)


def run(validate: Callable[[str], None]) -> dict[str, str]:
    results = {}
    for name, (token, should_pass) in CASES.items():
        error = ""
        try:
            validate(token)
            passed = True
        except Exception as exc:  # noqa: BLE001 - any rejection counts
            passed, error = False, f" ({type(exc).__name__})"
        results[name] = (
            "ok" if passed == should_pass else ("ACCEPTED" if passed else "REJECTED" + error)
        )
    return results


def main() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        import authlib.jose  # noqa: F401
    deprecations = sorted({str(w.message).splitlines()[0] for w in caught})
    report = {
        "joserfc thin layer": run(with_joserfc),
        "authlib 1.9 (authlib.jose + CodeIDToken)": run(with_authlib),
        "authlib.jose import warnings": deprecations,
    }
    print(json.dumps(report, indent=1))  # noqa: T201 - command-line report


if __name__ == "__main__":
    main()
