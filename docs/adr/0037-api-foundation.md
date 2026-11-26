# 0037. API foundation

- **Status:** Accepted
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.9); agent
- **Related:** BUILD_PLAN §2 (FastAPI, OpenAPI-first, `/api/v1`); Phase 1 plan §4.2, §5.9, §5.11,
  step 9; threat model T22, T28, T29; ADRs 0006, 0012, 0020, 0034

## Context

Step 9 lays the ground every later route stands on: authentication (step 10), authorization and
audit (step 11), and the review, upload, export and admin routes after them. The plan fixes the
framework (FastAPI under uvicorn behind nginx) and asks for:

- a permission declared on every route, checked at startup;
- errors that never echo input (T28);
- request IDs;
- cursor pagination, query timeouts and rate limits (T29);
- an OpenAPI document checked in CI.

## Decisions

### Dependencies

| Package | Version | License | Role |
|---|---|---|---|
| fastapi | 0.165.0 | MIT | framework (fixed by BUILD_PLAN §2) |
| starlette, anyio, idna, annotated-doc | 1.10.0, 4.16.0, 3.20, 0.0.7 | BSD-3-Clause, MIT, BSD-3-Clause, MIT | pulled in by fastapi |
| uvicorn, h11, click | 0.54.0, 0.16.0 | BSD-3-Clause, MIT, BSD-3-Clause | ASGI server (plain, no `[standard]` extras: nginx in front) |
| httpx2 (dev) | 2.16.2 | BSD-3-Clause; httpcore2 BSD-3-Clause, truststore MIT | Starlette's `TestClient`. Starlette 1.10 deprecates `httpx` there, and warnings fail our tests |

All are recorded in `docs/licenses.md`. No alternatives were benchmarked: the framework is a fixed
decision, and the rest are its own dependencies.

### Every route declares exactly one requirement

- **Declaration:** a route declares `requires(Permission.X)`, as a parameter or in its
  `dependencies=[...]` (a router's own `dependencies` count too), or `public()`.
- **Startup check:** `create_app` walks the *effective* routes with FastAPI's `iter_route_contexts`,
  the same view FastAPI uses for OpenAPI and routing. It refuses to start if any route has zero or
  several declarations, or if any route is not an API route (only the development docs pages are
  exempt).
- **Route table:** `route_requirements(app)` returns the full route → permission table, which the
  generated authorization tests of step 11 iterate over (T22).
- **Permission names:** the `Permission` enum lives in `core` (plan §4.2). It holds provisional
  names from the plan's role table; ADR 0027 maps roles onto them and may still rename them.
- **Request flow:** a protected request is handled in this order:
  1. authenticated through an `Authenticator` interface; failure is 401 `unauthenticated`;
  2. checked against the permission; failure is 403 `forbidden`;
  3. rate limited per principal; failure is 429 `rate_limited` with `Retry-After`;
  4. run inside the principal's `tenant_scope`, which row-level security and tenant-keyed storage
     depend on.
- **Until step 10:** sign-in arrives with ADR 0026. Until then `NoAuthenticator` answers 401 for
  every protected route.

### Errors: RFC 9457 problem details

- **Shape:** every error is `application/problem+json` with `type` (`urn:ocricr:problem:<code>`),
  `title`, `status`, a stable snake_case `code` and the `request_id`. `ApiError` accepts only
  constant codes.
- **Validation errors (T28):** each keeps only its location and Pydantic error type. It never
  carries the input value, the validator's message or the context. A location part a client
  invented, such as an unknown JSON key, becomes `"*"`. Malformed JSON is reported the same way.
- **Unexpected errors:** a bare 500 `internal_error` with the request ID, logged as exception type
  and stack frames only (ADR 0012). The request middleware produces it, because Starlette's handler
  for `Exception` runs outside user middleware and would lose the request ID and headers.
- **Database errors:** a statement cancelled by the timeout (SQLSTATE 57014) is 503
  `query_timeout`. Any other database error goes the 500 path. Messages are never read: PostgreSQL
  quotes values in them (ADR 0020).
- **Framework errors:** 404 and 405 become problems too, with `Allow` kept on 405.

### Request context

- **Middleware:** a pure ASGI middleware, not `BaseHTTPMiddleware`, so context variables reach
  routes and handlers.
- **Request IDs:** the server always generates the ID (`req_` + 24 hex) and never takes it from the
  client, because it is logged. Every log record written during the request carries it, as it
  already carries the tenant.
- **Response headers:** every response gets `X-Request-ID`, `Cache-Control: no-store`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` and
  `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`. The development-only docs
  page skips the CSP. nginx adds HSTS.
- **Access log and metrics:** one access-log line per request (method, route template, status,
  duration) and a Prometheus histogram with the same labels, served on an internal port (9465).
  - Routes are named by their template with parameters written `:name`
    (`/api/v1/documents/:document_id`), so logs and metric labels never contain IDs or other path
    values. Unmatched paths are `unmatched`.
  - The templates are computed once at startup from the effective routes, and a route object may be
    mounted only once.
- **uvicorn:**
  - its access log and `Server` header are off, and its own records are reduced like any library's;
  - `X-Forwarded-For` is believed only from `api.trusted_proxies` (nginx).

### Abuse limits (T29)

- **Rate limits:**
  - A token bucket per principal, 600 requests a minute with a burst of 60 by default.
  - The buckets are in-process: each api node enforces its own limit, which is enough for Tier S.
    The `RateLimiter` interface lets a shared store replace it at Tier M.
  - At most 100,000 buckets per node; the least recently used is dropped (it would be full anyway).
  - Health probes are never limited. Rate limits for public sign-in routes come with them in
    step 10.
- **Query timeout:** request transactions use `api_transaction`, which sets a statement timeout of
  5 s by default (`SET LOCAL`), shorter than the workers' 30 s.
- **Cursor pagination:**
  - keyset (sort key, then ID), with a default page of 50 capped at `api.max_page_size` (100);
  - the cursor is opaque but not secret: it holds only the last sort key, and queries are
    tenant-scoped, so a forged cursor only skips around the caller's own data;
  - it is still parsed strictly: version, shape, at most 4 key parts and 512 characters. Anything
    else is 400 `invalid_cursor`.

### OpenAPI

- `docs/api/openapi.v1.json` is generated by `tools/ci/export_openapi.py`, and the gate fails if it
  is stale, as for the JSON Schemas.
- `/api/v1` responses document the shared problem responses (401, 403, 422, 429, 500, 503).
- The contract version is `0.1.0` until the Phase 1 freeze makes it 1.0.0.
- The OpenAPI document and Swagger UI are served only in development.

### Probes

- `/healthz` (process up, touches nothing) and `/readyz` (named readiness checks; the database
  today) are public and sit outside `/api/v1`.
- A failing check answers 503 `not_ready` and logs only the check's name and the exception type.

## Consequences

- A route can't be published unprotected by forgetting a line, and its declared permission can be
  tested mechanically. Object-level checks (task holder, assignment) remain each feature's job, and
  step 11's generated tests cover them.
- Clients branch on `code`, never on `title`. Support asks users for the request ID, which links a
  response to every log line of that request.
- The in-process rate limit is per node: with N api nodes a principal can make N times the limit.
  That is acceptable for Tier S, and recorded for Tier M.
- FastAPI 0.165's lazy router inclusion meant the startup check and route templates are built on its
  public `iter_route_contexts`. A FastAPI upgrade that changes it fails our tests, not production.

## Addendum (step 10b): two more declarations

- **`authenticated()`:** any signed-in principal, with no specific permission. This is only for
  routes about the caller's own session (`/auth/session`, `/auth/logout`).
- **`public(rate_limited=True)`:** no authentication, rate limited per client address (the address
  nginx reports, through `api.trusted_proxies`). Used by `/auth/login` and `/auth/callback`.
  Health probes stay `public()` and are never limited.

`route_requirements(app)` now reports each route's `access` kind
(`public`, `public_limited`, `authenticated`, `permission`) along with the permission.
