"""OIDC sign-in against the test provider, including the attack cases of plan §5.10 (T21)."""

from __future__ import annotations

import http.server
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from joserfc import jwk, jwt
from pydantic import ValidationError

from ocricr.api.oidc.flow import LOGIN_TIMEOUT_SECONDS, OidcClient, OidcConfig, PendingLogin
from ocricr.api.oidc.provider import JwksCache
from ocricr.api.oidc.tokens import LoginError
from ocricr.api.oidc.transport import Urllib3Transport
from ocricr.core.config import Environment, OidcSettings, Settings

from .oidc_provider import CLIENT_ID, CLIENT_SECRET, ISSUER, REDIRECT, FakeProvider

NOW = 1_800_000_000


class Clock:
    def __init__(self) -> None:
        self.value = NOW
        self.mono = 1000.0

    def __call__(self) -> int:
        return self.value


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def idp(clock: Clock) -> FakeProvider:
    return FakeProvider(now=clock)


def client(idp: FakeProvider, clock: Clock, **config: Any) -> OidcClient:
    settings = OidcConfig(
        ISSUER,
        CLIENT_ID,
        CLIENT_SECRET,
        REDIRECT,
        mfa_acr_values=config.pop("acr", frozenset({"mfa"})),
        mfa_amr_values=config.pop("amr", frozenset()),
        **config,
    )
    return OidcClient(
        settings, idp, clock, jwks=lambda uri: JwksCache(idp, uri, monotonic=lambda: clock.mono)
    )


def sign_in(oidc: OidcClient, idp: FakeProvider, *, reauth: bool = False) -> Any:
    url, pending = oidc.begin(reauth=reauth)
    state, code = idp.authorize(url)
    return oidc.complete(pending, state, code)


def reason(call: Callable[[], object]) -> str:
    with pytest.raises(LoginError) as caught:
        call()
    return caught.value.reason


# ------------------------------------------------------------------ the happy path


def test_a_sign_in_uses_pkce_state_and_nonce(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock)
    url, pending = oidc.begin()
    params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert url.startswith(ISSUER + "/protocol/openid-connect/auth?")
    assert params["code_challenge_method"] == "S256"
    assert params["code_challenge"] != pending.code_verifier
    assert params["state"] == pending.state
    assert params["nonce"] == pending.nonce
    assert params["acr_values"] == "mfa"
    assert "prompt" not in params
    assert len(pending.state) >= 43
    assert len(pending.code_verifier) >= 43
    state, code = idp.authorize(url)
    claims = oidc.complete(pending, state, code)
    assert claims.subject == "user-1"
    assert claims.claims["groups"] == ["ocr-operators"]
    assert (claims.acr, claims.amr) == ("mfa", ("pwd", "otp"))


def test_each_sign_in_gets_fresh_secrets(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock)
    first, second = oidc.begin()[1], oidc.begin()[1]
    assert {first.state, first.nonce, first.code_verifier}.isdisjoint(
        {second.state, second.nonce, second.code_verifier}
    )


# ------------------------------------------------------------------ attack cases (T21)


def _set(**changes: Any) -> Callable[[dict[str, Any], dict[str, Any]], None]:
    def tweak(header: dict[str, Any], claims: dict[str, Any]) -> None:
        for name, value in changes.items():
            claims[name] = value

    return tweak


ATTACKS: dict[str, tuple[Callable[[FakeProvider], Any], str]] = {
    "wrong issuer": (lambda p: _set(iss="https://evil.test/realms/bank"), "issuer_mismatch"),
    "wrong audience": (lambda p: _set(aud="another-app"), "audience_mismatch"),
    "extra audience without azp": (lambda p: _set(aud=[CLIENT_ID, "other"]), "azp_mismatch"),
    "azp of another client": (lambda p: _set(azp="other"), "azp_mismatch"),
    "expired": (lambda p: _set(exp=NOW - 120), "token_expired"),
    "missing exp": (lambda p: _set(exp=None), "exp_missing"),
    "issued in the future": (lambda p: _set(iat=NOW + 3600), "issued_in_future"),
    "not yet valid": (lambda p: _set(nbf=NOW + 600), "token_not_yet_valid"),
    "replayed nonce": (lambda p: _set(nonce="nonce-of-another-login"), "nonce_mismatch"),
    "missing nonce": (lambda p: _set(nonce=None), "nonce_mismatch"),
    "at_hash of another access token": (
        lambda p: _set(at_hash="AAAAAAAAAAAAAAAAAAAAAA"),
        "at_hash_mismatch",
    ),
    "empty subject": (lambda p: _set(sub=""), "subject_invalid"),
    "boolean exp": (lambda p: _set(exp=True), "exp_invalid"),
    "alg none": (
        lambda p: lambda header, claims: p.unsigned(claims),
        "algorithm_not_allowed",
    ),
    "HS256 with the public key (key confusion)": (
        lambda p: lambda header, claims: p.hmac_with_public_key(claims),
        "algorithm_not_allowed",
    ),
    "RS512, not allowlisted": (
        lambda p: lambda header, claims: header.update(alg="RS512"),
        "algorithm_not_allowed",
    ),
    "signed by an attacker's key with the provider's kid": (
        lambda p: (
            lambda header, claims: jwt.encode(
                header,
                claims,
                jwk.RSAKey.generate_key(2048, parameters={"kid": header["kid"]}, private=True),
                algorithms=["RS256"],
            )
        ),
        "signature_invalid",
    ),
    "unknown kid": (lambda p: lambda header, claims: header.update(kid="k-unknown"), "key_unknown"),
    "garbage": (lambda p: lambda header, claims: "not.a.token", "token_malformed"),
    "oversized": (lambda p: lambda header, claims: "a." + "b" * 20_000 + ".c", "token_malformed"),
}


@pytest.mark.parametrize("attack", sorted(ATTACKS))
def test_attack_cases_are_refused_with_a_reason(
    idp: FakeProvider, clock: Clock, attack: str
) -> None:
    make, expected = ATTACKS[attack]
    oidc = client(idp, clock)
    idp.tweak = make(idp)
    assert reason(lambda: sign_in(oidc, idp)) == expected


def test_the_state_must_match(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock)
    url, pending = oidc.begin()
    _, code = idp.authorize(url)
    assert (
        reason(lambda: oidc.complete(pending, "state-of-another-login", code)) == "state_mismatch"
    )


def test_a_code_works_once(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock)
    url, pending = oidc.begin()
    state, code = idp.authorize(url)
    oidc.complete(pending, state, code)
    assert reason(lambda: oidc.complete(pending, state, code)) == "idp_error_response"


def test_a_stolen_code_is_useless_without_the_verifier(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock)
    url, pending = oidc.begin()
    state, code = idp.authorize(url)
    _, attacker = oidc.begin()  # the attacker's own login: other verifier
    forged = PendingLogin(state, pending.nonce, attacker.code_verifier, pending.created_at, False)
    assert reason(lambda: oidc.complete(forged, state, code)) == "idp_error_response"


def test_a_sign_in_expires(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock)
    url, pending = oidc.begin()
    state, code = idp.authorize(url)
    clock.value += LOGIN_TIMEOUT_SECONDS + 1
    assert reason(lambda: oidc.complete(pending, state, code)) == "login_expired"


# ------------------------------------------------------------------ MFA and re-authentication


def test_without_mfa_the_sign_in_is_refused(idp: FakeProvider, clock: Clock) -> None:
    idp.acr, idp.amr = None, ["pwd"]
    assert reason(lambda: sign_in(client(idp, clock), idp)) == "mfa_missing"


def test_mfa_can_be_proven_by_amr(idp: FakeProvider, clock: Clock) -> None:
    idp.acr = "basic"
    oidc = client(idp, clock, acr=frozenset(), amr=frozenset({"otp", "hwk"}))
    assert sign_in(oidc, idp).amr == ("pwd", "otp")
    idp.amr = ["pwd"]
    assert reason(lambda: sign_in(oidc, idp)) == "mfa_missing"


def test_reauthentication_needs_a_fresh_sign_in(idp: FakeProvider, clock: Clock) -> None:
    oidc = client(idp, clock, reauth_max_age=300)
    url, _ = oidc.begin(reauth=True)
    params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert (params["prompt"], params["max_age"]) == ("login", "300")
    idp.auth_age = 10
    assert sign_in(oidc, idp, reauth=True).auth_time == NOW - 10
    idp.auth_age = 3600  # the IdP reused an old session despite prompt=login
    assert reason(lambda: sign_in(oidc, idp, reauth=True)) == "reauthentication_stale"
    idp.tweak = _set(auth_time=None)
    assert reason(lambda: sign_in(oidc, idp, reauth=True)) == "auth_time_missing"


# ------------------------------------------------------------------ keys and discovery


def test_a_rotated_key_is_fetched_and_unknown_kids_cannot_force_refreshes(
    idp: FakeProvider, clock: Clock
) -> None:
    oidc = client(idp, clock)
    sign_in(oidc, idp)

    def jwks_calls() -> int:
        return sum("certs" in c for c in idp.calls)

    assert jwks_calls() == 1
    idp.rotate("k2")
    clock.mono += 61
    assert sign_in(oidc, idp).subject == "user-1"  # unknown kid -> one refresh
    assert jwks_calls() == 2
    idp.tweak = lambda header, claims: header.update(kid="forged")
    for _ in range(5):
        assert reason(lambda: sign_in(oidc, idp)) == "key_unknown"
    assert jwks_calls() == 2  # within a minute of the last refresh: no new fetch


def test_private_and_encryption_keys_in_the_jwks_are_ignored(idp: FakeProvider) -> None:
    enc = jwk.RSAKey.generate_key(2048, parameters={"kid": "e1", "use": "enc"}, private=True)
    leaked = jwk.RSAKey.generate_key(2048, parameters={"kid": "p1"}, private=True)

    class Jwks:
        def get_json(self, url: str) -> dict[str, Any]:
            return {
                "keys": [
                    enc.as_dict(private=False),
                    leaked.as_dict(private=True),
                    idp.keys[0].as_dict(private=False),
                ]
            }

    cache = JwksCache(Jwks(), "https://idp.test/certs")  # type: ignore[arg-type]
    assert [k.kid for k in cache.keys_for("k1").keys] == ["k1"]
    assert reason(lambda: cache.keys_for("p1")) == "key_unknown"


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"issuer": "https://evil.test"}, "idp_issuer_mismatch"),
        ({"code_challenge_methods_supported": ["plain"]}, "idp_pkce_unsupported"),
        ({"token_endpoint": None}, "idp_metadata_invalid"),
    ],
)
def test_bad_provider_metadata_is_refused(
    idp: FakeProvider, clock: Clock, override: dict[str, Any], expected: str
) -> None:
    idp.metadata_overrides = override
    assert reason(lambda: client(idp, clock).begin()) == expected


# ------------------------------------------------------------------ the HTTP transport


class _Handler(http.server.BaseHTTPRequestHandler):
    routes: ClassVar[dict[str, tuple[int, bytes, dict[str, str]]]] = {}

    def do_GET(self) -> None:
        status, body, headers = self.routes.get(self.path, (404, b"{}", {}))
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # silence stderr
        pass


@pytest.fixture
def server() -> Iterator[str]:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_transport_refuses_plain_http_unless_allowed(server: str) -> None:
    _Handler.routes = {"/ok": (200, b'{"a": 1}', {})}
    assert reason(lambda: Urllib3Transport().get_json(server + "/ok")) == "idp_url_insecure"
    transport = Urllib3Transport(allow_http=True)
    assert transport.get_json(server + "/ok") == {"a": 1}
    transport.close()


@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ((200, b"x" * 2_000, {}), "idp_response_too_large"),
        ((302, b"", {"Location": "/ok"}), "idp_error_response"),
        ((500, b"{}", {}), "idp_error_response"),
        ((200, b"<html>", {}), "idp_response_invalid"),
        ((200, b"[1, 2]", {}), "idp_response_invalid"),
    ],
)
def test_transport_rejects_bad_responses(
    server: str, route: tuple[int, bytes, dict[str, str]], expected: str
) -> None:
    _Handler.routes = {"/x": route, "/ok": (200, b'{"a": 1}', {})}
    transport = Urllib3Transport(allow_http=True, max_bytes=1_000)
    assert reason(lambda: transport.get_json(server + "/x")) == expected
    transport.close()


def test_transport_reports_an_unreachable_provider() -> None:
    transport = Urllib3Transport(allow_http=True, timeout_seconds=0.5)
    assert reason(lambda: transport.get_json("http://127.0.0.1:9/")) == "idp_unreachable"


# ------------------------------------------------------------------ settings


def _oidc(**changes: Any) -> dict[str, Any]:
    return {
        "issuer": ISSUER,
        "tenant": "ten_" + "0" * 32,
        "client_id": CLIENT_ID,
        "client_secret_file": Path("/run/secrets/oidc"),
        "redirect_uri": REDIRECT,
        "mfa_acr_values": ("mfa",),
        **changes,
    }


def test_production_settings_require_mfa_and_https() -> None:
    Settings(environment=Environment.PROD, oidc=OidcSettings(**_oidc()))
    with pytest.raises(ValidationError, match="requires MFA"):
        Settings(environment=Environment.PROD, oidc=OidcSettings(**_oidc(mfa_acr_values=())))
    with pytest.raises(ValidationError, match="allow_http"):
        Settings(environment=Environment.PROD, oidc=OidcSettings(**_oidc(allow_http=True)))
    with pytest.raises(ValidationError, match="https"):
        Settings(environment=Environment.PROD, oidc=OidcSettings(**_oidc(issuer="http://idp")))
    Settings(environment=Environment.DEV, oidc=OidcSettings(**_oidc(mfa_acr_values=())))
    with pytest.raises(ValidationError, match="openid"):
        OidcSettings(**_oidc(scopes=("profile",)))
