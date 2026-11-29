"""Sign-in routes, the session cookie and CSRF (Phase 1 plan §5.10; ADR 0026).

The backend is the OIDC client; the browser only ever holds two cookies:

- ``__Host-ocricr_session`` = ``<tenant>.<secret>``: ``Secure``, ``HttpOnly``, ``SameSite=Strict``,
  path ``/``, no domain. The tenant part is not secret; it lets the lookup run under the tenant's
  row-level security. Only a hash of the secret is stored.
- ``__Host-ocricr_login``: a random binding set by ``/login`` and required by ``/callback``, so a
  sign-in completes only in the browser that started it (login CSRF). ``SameSite=Lax``, because
  the IdP's redirect back is a cross-site top-level navigation; it lives 10 minutes.

State-changing requests also need ``X-CSRF-Token``: an HMAC of the session secret, which the
single-page app gets from ``GET /auth/session``. Nobody without the cookie can compute it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Final

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from ocricr.admin.api import ApiClients, RoleMappings, SessionStore, SessionView
from ocricr.api.oidc.flow import OidcClient, PendingLogin
from ocricr.api.oidc.tokens import LoginError
from ocricr.api.problems import ApiError
from ocricr.api.security import Authenticator, Principal, authenticated, public, requires
from ocricr.core.audit import ActorKind
from ocricr.core.clock import Clock
from ocricr.core.ids import SessionId, TenantId, UserId
from ocricr.core.log import get_logger
from ocricr.core.permissions import Permission, Role, permissions_for
from ocricr.core.safe import SafeStr

log = get_logger(__name__)

SESSION_COOKIE: Final = "__Host-ocricr_session"
LOGIN_COOKIE: Final = "__Host-ocricr_login"
CSRF_HEADER: Final = "X-CSRF-Token"
SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
_SECRET_RE: Final = re.compile(r"^[A-Za-z0-9_-]{43}$")
_LOGIN_TTL_SECONDS: Final = 600


def csrf_token(secret: str) -> str:
    mac = hmac.new(secret.encode(), b"ocricr-csrf-v1", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def parse_session_cookie(value: str | None) -> tuple[TenantId, str] | None:
    if value is None or len(value) > 128:
        return None
    tenant_text, _, secret = value.partition(".")
    if not _SECRET_RE.fullmatch(secret):
        return None
    try:
        return TenantId.parse(tenant_text), secret
    except ValueError:
        return None


@dataclass(frozen=True)
class AuthContext:
    """Everything the sign-in routes need; ``app.state.auth`` (None: sign-in not configured)."""

    oidc: OidcClient
    store: SessionStore
    tenant: TenantId
    issuer: str
    groups_claim: str
    clock: Clock
    absolute: timedelta
    after_login: str = "/"


class SessionAuthenticator:
    """Resolves the session cookie; checks the CSRF header on state-changing requests."""

    def __init__(self, store: SessionStore, roles: RoleMappings) -> None:
        self.store, self.roles = store, roles

    def authenticate(self, request: Request) -> Principal | None:
        parsed = parse_session_cookie(request.cookies.get(SESSION_COOKIE))
        if parsed is None:
            return None
        tenant, secret = parsed
        view = self.store.resolve(tenant, secret)
        if view is None:
            return None
        if request.method not in SAFE_METHODS:
            sent = request.headers.get(CSRF_HEADER, "")
            if not hmac.compare_digest(sent.encode(), csrf_token(secret).encode()):
                raise ApiError(403, "csrf_failed")
        request.state.session = view
        request.state.session_secret = secret
        # Roles are resolved on every request from the session's groups, so a mapping change takes
        # effect now. The groups themselves come from the ID token at sign-in: a group removed at
        # the IdP takes effect at the next sign-in, or at once when someone ends the person's
        # sessions (ADR 0027; /auth/users/{user_id}/sessions/revoke, `ocricr-admin sessions`).
        roles = self.roles.roles_for(tenant, view.groups)
        request.state.roles = roles
        return Principal(
            view.user_id, tenant, permissions_for(roles), view.session_id, view.auth_time
        )


class ApiClientAuthenticator:
    """``Authorization: Bearer ocr1.<tenant>.<client>.<secret>`` (ADR 0038). Clients upload, and
    fetch results while a pull destination names them (ADR 0032); they never have a session, so
    re-authentication checks always refuse them."""

    def __init__(self, clients: ApiClients) -> None:
        self.clients = clients

    def authenticate(self, request: Request) -> Principal | None:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        found = self.clients.authenticate(token.strip())
        if found is None:
            return None
        tenant, client_id, pulls = found
        permissions = {Permission.BATCH_UPLOAD}
        if pulls:
            permissions.add(Permission.EXPORT_PULL)
        return Principal(client_id, tenant, frozenset(permissions))


class CombinedAuthenticator:
    """A request with an ``Authorization`` header is an API client and nothing else; any other
    request is resolved from its session cookie. The two are never mixed."""

    def __init__(self, session: Authenticator, clients: ApiClientAuthenticator) -> None:
        self.session, self.clients = session, clients

    def authenticate(self, request: Request) -> Principal | None:
        if "authorization" in request.headers:
            return self.clients.authenticate(request)
        return self.session.authenticate(request)


def require_recent_auth(principal: Principal, now: datetime, max_age: timedelta) -> None:
    """For sensitive actions: 401 ``reauthentication_required`` unless the user signed in at
    the IdP within ``max_age``. The client then sends them through ``/auth/login?reauth=true``."""
    if principal.auth_time is None or now - principal.auth_time > max_age:
        raise ApiError(401, "reauthentication_required")


# ---------------------------------------------------------------- routes

router = APIRouter(prefix="/auth", tags=["auth"])

_AFTER_LOGIN = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="0;url={target}"><title>Signing in</title></head>
<body><a href="{target}">Continue</a></body></html>
"""
"""Returned by the callback instead of a redirect: the browser then loads the app from our own
page, so the ``SameSite=Strict`` session cookie is sent (a redirect chain started by the IdP
would count as cross-site)."""


class SessionInfo(BaseModel):
    user_id: str
    tenant_id: str
    expires_at: datetime
    idle_expires_at: datetime
    auth_time: datetime
    csrf_token: str
    """Send as ``X-CSRF-Token`` on every POST, PUT, PATCH and DELETE."""
    roles: list[Role]
    permissions: list[Permission]
    """What the app may offer this user; the server checks every request regardless."""


class SignedOut(BaseModel):
    idp_logout_url: str | None
    """Open this to end the IdP's own session too (shared workstations)."""


def _context(request: Request) -> AuthContext:
    context: AuthContext | None = request.app.state.auth
    if context is None:
        raise ApiError(503, "sign_in_unavailable")
    return context


def _cookie(response: Response, name: str, value: str, max_age: int, same_site: str) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=True,
        samesite=same_site,  # type: ignore[arg-type]
    )


@router.get(
    "/login",
    dependencies=[public(rate_limited=True)],
    status_code=303,
    response_class=RedirectResponse,
    responses={303: {"description": "Redirect to the identity provider"}},
)
def login(request: Request, reauth: Annotated[bool, Query()] = False) -> RedirectResponse:
    """Start a sign-in. With ``reauth=true``, the signed-in user proves themselves again
    (``prompt=login``) before a sensitive action."""
    context = _context(request)
    reauth_session: SessionId | None = None
    if reauth:
        principal = request.app.state.authenticator.authenticate(request)
        if principal is None:
            raise ApiError(401, "unauthenticated")
        reauth_session = principal.session_id
    try:
        url, pending = context.oidc.begin(reauth=reauth)
    except LoginError as exc:
        log.warning("auth.idp_unavailable", reason=SafeStr(exc.reason))
        raise ApiError(503, "sign_in_unavailable") from None
    binding = secrets.token_urlsafe(32)
    context.store.save_login(
        context.tenant, pending.state, binding, pending.nonce, pending.code_verifier, reauth_session
    )
    response = RedirectResponse(url, status_code=303)
    _cookie(response, LOGIN_COOKIE, binding, _LOGIN_TTL_SECONDS, "lax")
    return response


def _failed(context: AuthContext, reason: str) -> ApiError:
    log.warning("auth.login_failed", reason=SafeStr(reason))
    context.store.login_failed(context.tenant, SafeStr(reason))
    return ApiError(401, "login_failed")


_UNKNOWN: Final = datetime.fromtimestamp(0, UTC)
"""The sign-in time recorded when the IdP does not say when the user signed in."""


@router.get("/callback", dependencies=[public(rate_limited=True)], response_class=HTMLResponse)
def callback(
    request: Request,
    state: Annotated[str | None, Query(max_length=128)] = None,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> HTMLResponse:
    """Where the IdP sends the browser back. Never shows why a sign-in failed: the reason goes to
    the log (and the audit log, step 11)."""
    context = _context(request)
    binding = request.cookies.get(LOGIN_COOKIE)
    if state is None or binding is None:
        raise _failed(context, "login_state_missing")
    pending = context.store.take_login(context.tenant, state, binding)
    if pending is None:
        raise _failed(context, "login_unknown")
    if error is not None or code is None:
        raise _failed(context, "idp_denied")
    started = int(pending.created_at.timestamp())
    reauth = pending.reauth_session is not None
    try:
        claims = context.oidc.complete(
            PendingLogin(state, pending.nonce, pending.code_verifier, started, reauth), state, code
        )
    except LoginError as exc:
        raise _failed(context, exc.reason) from None
    # Without auth_time the IdP may have reused a sign-in of any age (its SSO session): the
    # session starts as if it were old, so sensitive actions ask for a fresh sign-in first, which
    # must carry auth_time (max_age). ASVS V6.8.4, internal review finding 2.
    auth_time = datetime.fromtimestamp(claims.auth_time, UTC) if claims.auth_time else _UNKNOWN
    response = HTMLResponse(_AFTER_LOGIN.format(target=context.after_login))
    response.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    if pending.reauth_session is not None:
        identity = context.store.session_identity(context.tenant, pending.reauth_session)
        if identity != (context.issuer, claims.subject):
            raise _failed(context, "reauth_user_mismatch")
        context.store.reauthenticated(
            context.tenant, pending.reauth_session, auth_time=auth_time, acr=claims.acr
        )
        log.info("auth.reauthenticated", session_id=pending.reauth_session)
        return response
    groups = claims.claims.get(context.groups_claim, [])
    _, secret = context.store.sign_in(
        context.tenant,
        context.issuer,
        claims.subject,
        auth_time=auth_time,
        acr=claims.acr,
        groups=groups if isinstance(groups, list) else [],
    )
    replaced = parse_session_cookie(request.cookies.get(SESSION_COOKIE))
    if replaced is not None and replaced[0] == context.tenant:
        old = context.store.resolve(*replaced)
        if old is not None:
            context.store.revoke(context.tenant, old.session_id, SafeStr("replaced"))
    max_age = int(context.absolute.total_seconds())
    _cookie(response, SESSION_COOKIE, f"{context.tenant}.{secret}", max_age, "strict")
    return response


@router.get("/session", dependencies=[authenticated()])
def session(request: Request) -> SessionInfo:
    """The caller's session, and the CSRF token for state-changing requests."""
    principal: Principal = request.state.principal
    view: SessionView = request.state.session
    return SessionInfo(
        user_id=str(principal.subject),
        tenant_id=str(principal.tenant),
        expires_at=view.expires_at,
        idle_expires_at=view.idle_expires_at,
        auth_time=view.auth_time,
        csrf_token=csrf_token(request.state.session_secret),
        roles=sorted(request.state.roles),
        permissions=sorted(principal.permissions),
    )


@router.post("/logout", dependencies=[authenticated()])
def logout(request: Request, response: Response) -> SignedOut:
    context = _context(request)
    principal: Principal = request.state.principal
    if isinstance(principal.session_id, SessionId):
        context.store.revoke(principal.tenant, principal.session_id, SafeStr("signed_out"))
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    try:
        idp_logout = context.oidc.logout_url()
    except LoginError:
        idp_logout = None
    return SignedOut(idp_logout_url=idp_logout)


# ---------------------------------------------------------------- ending sessions early
# ASVS V7.4 and V7.5.2 (internal review, finding 3). Parallel sessions are allowed (decided
# 2026-11-29); each person sees and ends their own, and supervisors and system admins end a
# person's at once, for example when they leave or lose a device.


class SessionOut(BaseModel):
    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    current: bool


class RevokedOut(BaseModel):
    revoked: int


def _session_id(text: str) -> SessionId:
    try:
        return SessionId.parse(text)
    except ValueError:
        raise ApiError(404, "not_found") from None


def _user_id(text: str) -> UserId:
    try:
        return UserId.parse(text)
    except ValueError:
        raise ApiError(404, "not_found") from None


@router.get("/sessions", dependencies=[authenticated()])
def my_sessions(request: Request) -> list[SessionOut]:
    """The caller's live sessions, newest first; ``current`` marks this one."""
    context = _context(request)
    principal: Principal = request.state.principal
    if not isinstance(principal.subject, UserId):
        return []  # API clients have no sessions
    return [
        SessionOut(
            id=str(s.session_id),
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            expires_at=s.expires_at,
            current=s.session_id == principal.session_id,
        )
        for s in context.store.active(principal.tenant, principal.subject)
    ]


@router.post("/sessions/{session_id}/revoke", dependencies=[authenticated()])
def end_my_session(request: Request, session_id: str) -> RevokedOut:
    """End one of the caller's own sessions (another browser, a lost device)."""
    context = _context(request)
    principal: Principal = request.state.principal
    if not isinstance(principal.subject, UserId):
        raise ApiError(404, "not_found")
    ended = context.store.revoke_sessions(
        principal.tenant,
        SafeStr("ended_by_user"),
        actor_kind=ActorKind.USER,
        actor=principal.subject,
        user_id=principal.subject,  # only one's own: another person's session is not found
        session_id=_session_id(session_id),
    )
    if ended == 0:
        raise ApiError(404, "not_found")
    return RevokedOut(revoked=ended)


@router.post("/sessions/revoke-others", dependencies=[authenticated()])
def end_my_other_sessions(request: Request) -> RevokedOut:
    """Sign out everywhere else (after a lost device or a changed factor, ASVS V7.4.3); needs a
    recent sign-in."""
    context = _context(request)
    principal: Principal = request.state.principal
    if not isinstance(principal.subject, UserId):
        raise ApiError(404, "not_found")
    require_recent_auth(principal, context.clock.now(), request.app.state.reauth_window)
    keep = principal.session_id if isinstance(principal.session_id, SessionId) else None
    return RevokedOut(
        revoked=context.store.revoke_sessions(
            principal.tenant,
            SafeStr("ended_by_user"),
            actor_kind=ActorKind.USER,
            actor=principal.subject,
            user_id=principal.subject,
            keep=keep,
        )
    )


@router.post("/users/{user_id}/sessions/revoke")
def end_someones_sessions(
    request: Request,
    user_id: str,
    principal: Annotated[Principal, requires(Permission.SESSION_REVOKE)],
) -> RevokedOut:
    """End every live session of a person of the tenant at once; needs a recent sign-in. Their
    next request answers 401; they can sign in again unless the IdP stops them."""
    context = _context(request)
    require_recent_auth(principal, context.clock.now(), request.app.state.reauth_window)
    target = _user_id(user_id)
    if not context.store.knows(principal.tenant, target):
        raise ApiError(404, "not_found")  # another tenant's person, too
    return RevokedOut(
        revoked=context.store.revoke_sessions(
            principal.tenant,
            SafeStr("ended_by_admin"),
            actor_kind=ActorKind.USER,
            actor=principal.subject,
            user_id=target,
        )
    )
