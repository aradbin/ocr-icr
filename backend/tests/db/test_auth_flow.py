"""Sign-in end to end: routes, session store in PostgreSQL, the test IdP (ADR 0026)."""

from __future__ import annotations

import base64
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient
from httpx2 import Response
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, insert, text

from ocricr.admin.api import RoleMappings, SessionPolicy, SessionStore
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.auth import (
    CSRF_HEADER,
    LOGIN_COOKIE,
    SESSION_COOKIE,
    AuthContext,
    SessionAuthenticator,
    require_recent_auth,
)
from ocricr.api.main import StartupError, build_auth
from ocricr.api.oidc.flow import OidcClient, OidcConfig
from ocricr.api.oidc.provider import JwksCache
from ocricr.api.problems import ApiError
from ocricr.api.ratelimit import TokenBucketLimiter, Unlimited
from ocricr.api.security import Principal, authenticated
from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.config import Environment, KeySettings, OidcSettings, Settings
from ocricr.core.crypto import AesKek, DataKeyRing, KekRing, ValueCipher
from ocricr.core.ids import TenantId
from ocricr.core.tables import core_tenants
from ocricr.core.tenancy import tenant_scope

from ..api.oidc_provider import CLIENT_ID, CLIENT_SECRET, ISSUER, REDIRECT, FakeProvider
from ..conftest import PgDatabase

START = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)


class Env:
    def __init__(self, engine: Engine, limiter: Any = None) -> None:
        self.clock = FakeClock(START)
        self.tenant = TenantId.new()
        self.idp = FakeProvider(now=self.now)
        self.engine = engine
        cipher = ValueCipher(DataKeyRing(engine, KekRing(AesKek(os.urandom(32)))))
        self.store = SessionStore(engine, cipher, self.clock, SessionPolicy(), AuditLog(self.clock))
        oidc = OidcClient(
            OidcConfig(
                ISSUER, CLIENT_ID, CLIENT_SECRET, REDIRECT, mfa_acr_values=frozenset({"mfa"})
            ),
            self.idp,
            self.now,
            jwks=lambda uri: JwksCache(self.idp, uri),
        )
        self.auth = AuthContext(
            oidc, self.store, self.tenant, ISSUER, "groups", self.clock, timedelta(hours=10)
        )
        extra = APIRouter()

        @extra.post("/whoami", dependencies=[authenticated()])
        def whoami(request: Request) -> dict[str, str]:
            principal: Principal = request.state.principal
            require_recent_auth(principal, self.clock.now(), timedelta(minutes=5))
            return {"user": str(principal.subject)}

        config = ApiConfig(
            limiter or Unlimited(),
            CollectorRegistry(),
            authenticator=SessionAuthenticator(self.store, RoleMappings(engine)),
            auth=self.auth,
        )
        self.app = create_app(config, [*routers(), extra])

    def now(self) -> int:
        return int(self.clock.now().timestamp())

    def browser(self) -> TestClient:
        return TestClient(self.app, base_url="https://ocr.test", follow_redirects=False)

    def sign_in(
        self, browser: TestClient, subject: str = "user-1", reauth: bool = False
    ) -> Response:
        start = browser.get("/api/v1/auth/login", params={"reauth": "true"} if reauth else {})
        assert start.status_code == 303, start.text
        state, code = self.idp.authorize(start.headers["location"], subject)
        return browser.get("/api/v1/auth/callback", params={"state": state, "code": code})

    def csrf(self, browser: TestClient) -> dict[str, str]:
        return {CSRF_HEADER: browser.get("/api/v1/auth/session").json()["csrf_token"]}


@pytest.fixture
def env(app_engine: Engine) -> Env:
    return Env(app_engine)


def set_cookie(response: Response, name: str) -> str:
    (header,) = [h for h in response.headers.get_list("set-cookie") if h.startswith(name + "=")]
    return header


# ------------------------------------------------------------------ the sign-in


def test_sign_in_sets_a_strict_host_only_session_cookie(env: Env) -> None:
    browser = env.browser()
    start = browser.get("/api/v1/auth/login")
    assert start.headers["location"].startswith(ISSUER + "/protocol/openid-connect/auth?")
    binding = set_cookie(start, LOGIN_COOKIE).lower()
    for part in ("secure", "httponly", "samesite=lax", "path=/", "max-age=600"):
        assert part in binding
    assert "domain" not in binding
    state, code = env.idp.authorize(start.headers["location"])
    done = browser.get("/api/v1/auth/callback", params={"state": state, "code": code})
    assert done.status_code == 200
    assert '<meta http-equiv="refresh" content="0;url=/">' in done.text
    cookie = set_cookie(done, SESSION_COOKIE)
    for part in ("Secure", "HttpOnly", "SameSite=strict", "Path=/", "Max-Age=36000"):
        assert part.lower() in cookie.lower()
    assert "domain" not in cookie.lower()
    assert "max-age=0" in set_cookie(done, LOGIN_COOKIE).lower()  # binding used up
    info = browser.get("/api/v1/auth/session").json()
    assert info["tenant_id"] == str(env.tenant)
    assert (info["roles"], info["permissions"]) == ([], [])  # no mapping for its group yet
    assert info["idle_expires_at"] == "2026-11-26T09:15:00Z"
    assert info["expires_at"] == "2026-11-26T19:00:00Z"


def test_the_database_holds_no_usable_secret(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    secret = browser.cookies[SESSION_COOKIE].partition(".")[2]
    with tenant_scope(env.tenant), env.engine.begin() as conn:
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(env.tenant.uuid)}
        )
        dump = str(conn.execute(text("SELECT * FROM admin_sessions")).all())
        dump += str(conn.execute(text("SELECT * FROM admin_users")).all())
    assert secret not in dump
    assert secret.encode().hex() not in dump


def test_a_signed_in_user_is_the_same_user_next_time(env: Env) -> None:
    first, second = env.browser(), env.browser()
    env.sign_in(first)
    env.sign_in(second)
    a = first.get("/api/v1/auth/session").json()
    b = second.get("/api/v1/auth/session").json()
    assert a["user_id"] == b["user_id"]
    env.sign_in(env.browser(), subject="user-2")
    with tenant_scope(env.tenant), env.engine.begin() as conn:
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(env.tenant.uuid)}
        )
        assert conn.execute(text("SELECT count(*) FROM admin_users")).scalar_one() == 2


def test_signing_in_again_replaces_the_browsers_old_session(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    old = browser.cookies[SESSION_COOKIE]
    env.sign_in(browser)
    stale = env.browser()
    stale.cookies.set(SESSION_COOKIE, old, domain="ocr.test")
    assert stale.get("/api/v1/auth/session").status_code == 401


# ------------------------------------------------------------------ attacks on the flow


def test_a_callback_from_another_browser_is_refused(env: Env) -> None:
    """Login CSRF: the attacker signs in, then sends the victim the callback URL."""
    attacker, victim = env.browser(), env.browser()
    start = attacker.get("/api/v1/auth/login")
    state, code = env.idp.authorize(start.headers["location"], "attacker")
    response = victim.get("/api/v1/auth/callback", params={"state": state, "code": code})
    assert response.status_code == 401
    assert response.json()["code"] == "login_failed"
    assert SESSION_COOKIE not in victim.cookies


def test_a_callback_works_once(env: Env) -> None:
    browser = env.browser()
    start = browser.get("/api/v1/auth/login")
    state, code = env.idp.authorize(start.headers["location"])
    binding = browser.cookies[LOGIN_COOKIE]
    assert (
        browser.get("/api/v1/auth/callback", params={"state": state, "code": code}).status_code
        == 200
    )
    browser.cookies.set(LOGIN_COOKIE, binding, domain="ocr.test")
    again = browser.get("/api/v1/auth/callback", params={"state": state, "code": code})
    assert again.json()["code"] == "login_failed"


@pytest.mark.parametrize(
    "params", [{"error": "access_denied"}, {}, {"state": "forged", "code": "x"}]
)
def test_failed_callbacks_say_nothing_about_why(env: Env, params: dict[str, str]) -> None:
    browser = env.browser()
    start = browser.get("/api/v1/auth/login")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    response = browser.get("/api/v1/auth/callback", params={"state": state, **params})
    assert response.status_code == 401
    assert response.json()["code"] == "login_failed"


def test_without_mfa_there_is_no_session(env: Env) -> None:
    env.idp.acr, env.idp.amr = None, ["pwd"]
    browser = env.browser()
    assert env.sign_in(browser).json()["code"] == "login_failed"
    assert browser.get("/api/v1/auth/session").status_code == 401


def test_a_cookie_moved_to_another_tenant_finds_nothing(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    _, _, secret = browser.cookies[SESSION_COOKIE].partition(".")
    other = env.browser()
    other.cookies.set(SESSION_COOKIE, f"{TenantId.new()}.{secret}", domain="ocr.test")
    assert other.get("/api/v1/auth/session").status_code == 401


@pytest.mark.parametrize("value", ["", "garbage", "ten_x.y", f"{TenantId.new()}.short", "a" * 500])
def test_malformed_cookies_are_ignored(env: Env, value: str) -> None:
    browser = env.browser()
    browser.cookies.set(SESSION_COOKIE, value, domain="ocr.test")
    assert browser.get("/api/v1/auth/session").json()["code"] == "unauthenticated"


def test_sign_in_routes_are_rate_limited_per_address(app_engine: Engine) -> None:
    env = Env(app_engine, limiter=TokenBucketLimiter(per_minute=60, burst=3))
    browser = env.browser()
    codes = [browser.get("/api/v1/auth/login").status_code for _ in range(5)]
    assert codes == [303, 303, 303, 429, 429]


# ------------------------------------------------------------------ CSRF and sign-out


def test_state_changing_requests_need_the_csrf_token(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    assert browser.post("/api/v1/whoami").json()["code"] == "csrf_failed"
    assert browser.post("/api/v1/whoami", headers={CSRF_HEADER: "x" * 43}).status_code == 403
    assert browser.post("/api/v1/whoami", headers=env.csrf(browser)).status_code == 200
    other = env.browser()
    env.sign_in(other)
    assert browser.post("/api/v1/whoami", headers=env.csrf(other)).status_code == 403


def test_sign_out_ends_the_session(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    cookie = browser.cookies[SESSION_COOKIE]
    assert browser.post("/api/v1/auth/logout").status_code == 403  # CSRF applies
    out = browser.post("/api/v1/auth/logout", headers=env.csrf(browser))
    assert out.json() == {
        "idp_logout_url": ISSUER + "/protocol/openid-connect/logout?client_id=ocricr"
    }
    assert "max-age=0" in set_cookie(out, SESSION_COOKIE).lower()
    replay = env.browser()
    replay.cookies.set(SESSION_COOKIE, cookie, domain="ocr.test")
    assert replay.get("/api/v1/auth/session").status_code == 401


# ------------------------------------------------------------------ timeouts (approved defaults)


def test_fifteen_idle_minutes_end_a_session(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    env.clock.advance(timedelta(minutes=14, seconds=59))
    assert browser.get("/api/v1/auth/session").status_code == 200
    env.clock.advance(timedelta(minutes=15))
    assert browser.get("/api/v1/auth/session").status_code == 401
    with tenant_scope(env.tenant), env.engine.begin() as conn:
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(env.tenant.uuid)}
        )
        reason = conn.execute(text("SELECT revoke_reason FROM admin_sessions")).scalar_one()
    assert reason == "idle_timeout"


def test_ten_hours_end_a_session_however_active(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    for _ in range(59):
        env.clock.advance(timedelta(minutes=10))
        assert browser.get("/api/v1/auth/session").status_code == 200
    env.clock.advance(timedelta(minutes=10))  # 10 h after sign-in
    assert browser.get("/api/v1/auth/session").status_code == 401


# ------------------------------------------------------------------ re-authentication


def test_reauthentication_refreshes_auth_time(env: Env) -> None:
    browser = env.browser()
    env.sign_in(browser)
    env.clock.advance(timedelta(minutes=10))
    browser.get("/api/v1/auth/session")  # stay active
    assert browser.post("/api/v1/whoami", headers=env.csrf(browser)).json()["code"] == (
        "reauthentication_required"
    )
    done = env.sign_in(browser, reauth=True)
    assert done.status_code == 200
    assert SESSION_COOKIE not in done.headers.get("set-cookie", "")  # same session
    assert browser.post("/api/v1/whoami", headers=env.csrf(browser)).status_code == 200


def test_a_sign_in_without_auth_time_must_re_authenticate_before_sensitive_actions(
    env: Env,
) -> None:
    """ASVS V6.8.4 (internal review, finding 2): an ID token without ``auth_time`` may come from
    an IdP session of any age, so it never counts as a fresh sign-in."""

    def drop_auth_time(header: dict[str, object], claims: dict[str, object]) -> None:
        claims.pop("auth_time", None)

    env.idp.tweak = drop_auth_time
    browser = env.browser()
    assert env.sign_in(browser).status_code == 200
    assert browser.get("/api/v1/auth/session").status_code == 200  # signed in
    refused = browser.post("/api/v1/whoami", headers=env.csrf(browser))
    assert refused.json()["code"] == "reauthentication_required"
    env.idp.tweak = None  # the re-authentication carries auth_time, as max_age requires
    assert env.sign_in(browser, reauth=True).status_code == 200
    assert browser.post("/api/v1/whoami", headers=env.csrf(browser)).status_code == 200


def test_reauthentication_needs_a_session_and_the_same_person(env: Env) -> None:
    assert env.browser().get("/api/v1/auth/login", params={"reauth": "true"}).status_code == 401
    browser = env.browser()
    env.sign_in(browser, subject="user-1")
    done = env.sign_in(browser, subject="someone-else", reauth=True)
    assert done.json()["code"] == "login_failed"


def test_require_recent_auth() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    fresh = Principal(TenantId.new(), TenantId.new(), frozenset(), None, now - timedelta(minutes=4))
    require_recent_auth(fresh, now, timedelta(minutes=5))
    stale = Principal(TenantId.new(), TenantId.new(), frozenset(), None, now - timedelta(minutes=6))
    with pytest.raises(ApiError, match="reauthentication_required"):
        require_recent_auth(stale, now, timedelta(minutes=5))


# ------------------------------------------------------------------ configuration


def test_without_sign_in_configured_the_routes_say_so(app_engine: Engine) -> None:
    app = create_app(ApiConfig(Unlimited(), CollectorRegistry()), routers())
    client = TestClient(app, base_url="https://ocr.test")
    assert client.get("/api/v1/auth/login").json()["code"] == "sign_in_unavailable"
    assert client.get("/api/v1/auth/session").json()["code"] == "unauthenticated"


def test_build_auth_refuses_an_unknown_or_suspended_tenant(
    migrated: PgDatabase, tmp_path: Path
) -> None:
    secret = tmp_path / "oidc"
    secret.write_text(secrets.token_urlsafe(16))
    kek = tmp_path / "kek"
    kek.write_bytes(base64.b64encode(os.urandom(32)))
    tenant = TenantId.new()

    def settings() -> Settings:
        return Settings(
            environment=Environment.TEST,
            database=migrated.settings,
            keys=KeySettings(kek_file=kek),
            oidc=OidcSettings(
                issuer=ISSUER,
                tenant=str(tenant),
                client_id=CLIENT_ID,
                client_secret_file=secret,
                redirect_uri=REDIRECT,
            ),
        )

    engine = migrated.engine()
    try:
        with pytest.raises(StartupError, match="not an active tenant"):
            build_auth(settings(), engine)
        with migrated.admin.begin() as conn:
            conn.execute(
                insert(core_tenants).values(
                    id=tenant, code=f"t-{tenant.uuid.hex[-12:]}", display_name="T"
                )
            )
        auth = build_auth(settings(), engine)
        assert auth.tenant == tenant
        with migrated.admin.begin() as conn:
            conn.execute(
                core_tenants.update().where(core_tenants.c.id == tenant).values(status="suspended")
            )
        with pytest.raises(StartupError):
            build_auth(settings(), engine)
    finally:
        engine.dispose()
