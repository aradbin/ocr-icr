# 0026. Authentication: OpenID Connect sign-in

- **Status:** Accepted. Step 10a: library, token validation, code flow. Step 10b: sessions,
  cookies, CSRF and the sign-in routes (addendum below).
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.10; security defaults approved 2026-11-24); agent
- **Related:** BUILD_PLAN §2.2 (bank IdP, Keycloak only for installs without one); Phase 1 plan §5.10,
  §2 item 3c (no certifi at runtime), §2 item 4 (session timeouts, MFA); threat model T21; ADRs
  0019, 0037

## Context

Users sign in through the bank's identity provider with OpenID Connect. The backend is the
confidential client (backend-for-frontend), so tokens never reach the browser. The plan asks for:

- strict ID-token checks (T21);
- MFA proven by the IdP's `acr`/`amr`;
- re-authentication for sensitive actions;
- automated tests against a test provider with attack cases;
- an ADR choosing between **Authlib** and **a thin flow of our own on joserfc**.

## Options and evidence

`scripts/spikes/oidc_libraries.py` runs both candidates against a valid ID token and 16 attack
cases: `alg: none`, HS256 key confusion, a non-allowlisted algorithm, a tampered payload, a
different key with the right `kid`, an unknown `kid`, wrong issuer, wrong audience, an extra
audience without `azp`, a foreign `azp`, expired, missing `exp`, `nbf` in the future, replayed
nonce, missing nonce and `at_hash` mismatch. Both libraries were taken from a throwaway environment.

| | Authlib 1.9.10 | joserfc 1.8.0 + our checks |
|---|---|---|
| License | BSD-3-Clause | BSD-3-Clause |
| Adds to our runtime | authlib + joserfc (cryptography already shipped) | joserfc |
| Attack cases handled | 17/17 | 17/17 |
| ID-token path | `authlib.jose` + `CodeIDToken`; **`authlib.jose` warns that it is deprecated in favour of joserfc and goes away in 2.0** | joserfc's JWS layer, OIDC claim rules written out (about 100 lines, tested) |
| HTTP client for the flow | integrations for requests or httpx, which bring `certifi` at runtime (plan §2 item 3c) | urllib3, already shipped (botocore) |

Both are correct on the cases. Authlib would add a dependency whose ID-token path is deprecated, and
we would still write the HTTP side of the flow ourselves.

## Decision

**A thin layer of our own on joserfc**, in `ocricr.api.oidc`.

- **Tokens** (`tokens.py`):
  - **Header first:** the unverified header is size-capped and its `alg` must be RS256, PS256 or
    ES256. No `none` and no HMAC, so a public key can't be used as an HMAC secret.
  - **Signature:** joserfc verifies it with the provider key named by `kid`.
  - **Claims, checked explicitly:**
    - `iss` must match exactly; `aud` must contain our client ID;
    - `azp` must be us when there are several audiences or `azp` is present;
    - `sub` must be present;
    - `exp`, `iat` and `nbf`, with 60 s of clock skew;
    - the nonce, compared in constant time;
    - `at_hash` when present;
    - `auth_time` against `max_age` on re-authentication;
    - MFA: an `acr` value from `oidc.mfa_acr_values`, or an `amr` entry from `oidc.mfa_amr_values`.
  - **Failures:** each failure has a constant reason code (`issuer_mismatch`, `mfa_missing`,
    `reauthentication_stale`, …) for the audit log of step 11. Reason codes and logs never contain
    token content.
- **Flow** (`flow.py`): authorization code with **PKCE S256**, `state` and `nonce` (each 32 random
  bytes or more), and `acr_values` when configured.
  - **Re-authentication** sends `prompt=login` and `max_age` (300 s by default), then requires a
    fresh `auth_time`: some IdPs ignore `prompt=login`, so the claim is what counts.
  - **Code exchange:** the code goes to the token endpoint with the client secret
    (`client_secret_basic`) and the PKCE verifier.
  - **Time limit:** a sign-in must return within 10 minutes.
  - **Single use:** the caller keeps the pending sign-in server-side and uses it once (step 10b),
    which makes a replayed callback fail on state and nonce.
- **Provider** (`provider.py`):
  - Discovery must return exactly the configured issuer, and the provider must support S256.
  - The JWKS cache keeps signing keys only, and drops encryption keys and any private key material.
  - It refreshes at least hourly, and on an unknown `kid` at most once a minute, so forged `kid`
    values can't make us hammer the IdP.
- **Transport** (`transport.py`): urllib3 with certificate checks against the system store or the
  bank's CA file. It follows no redirects and ignores proxies from the environment, uses 5 s
  timeouts, caps responses at 1 MiB, and requires HTTPS.
- **Settings** (`oidc`): the client secret is read from a file (ADR 0021). In production, startup
  refuses a configuration without an MFA value, with HTTP URLs, or with `allow_http`.
- **Test provider** (`backend/tests/api/oidc_provider.py`): it is in-process (it implements
  `Transport`) and does discovery, JWKS, key rotation, an authorize step, and a token endpoint with
  single-use codes, PKCE and client authentication. It can forge each attack.
  - The suite covers the 20 attack cases, plus a stolen code without the verifier, code reuse,
    mismatched state, an expired sign-in, MFA by `acr` and by `amr`, stale re-authentication, key
    rotation with refresh rate limiting, bad provider metadata and bad HTTP responses.
- **Keycloak** joins the development Compose stack, which arrives with step 18 (plan §5.17), for
  manual testing. It is never part of automated tests.

## Consequences

- We own about 300 lines of security-critical code instead of a library's. They are small, typed
  and covered by the attack suite. JWS and cryptography stay with joserfc and cryptography.
- One new runtime dependency, joserfc (BSD-3-Clause). urllib3 becomes a direct dependency; it was
  already shipped.
- SAML, if the pilot bank's IdP offers only that, is a separate ADR (plan §5.10). Machine clients
  (API ingestion) come with API clients in step 11.
- The `groups` claim (configurable name) is kept for role mapping in step 11; nothing else from the
  ID token is stored.

## Addendum (step 10b): sessions, cookies, CSRF and the sign-in routes

### Storage (`admin` module, migration 0010; forced row-level security on all three tables)

- **`admin_users`:** the IdP identity (issuer and `sub`) per tenant, with first and last sign-in
  times. No names, e-mail addresses or passwords.
- **`admin_sessions`:**
  - holds a **SHA-256 of the cookie secret** (32 random bytes), never the secret;
  - also holds the user, the absolute expiry, `last_seen_at`, `auth_time`, `acr` and the IdP groups
    (for step 11's role mapping);
  - the application role may update only `last_seen_at`, `auth_time`, `acr` and the revocation
    columns.
- **`admin_login_requests`:** pending sign-ins, keyed by a hash of `state`.
  - Nonce and PKCE verifier are sealed with `ValueCipher`, and a hash of the browser binding is
    kept.
  - A row is **deleted when its callback uses it**, so a callback works once. Rows older than
    10 minutes are refused and purged.
- **One IdP per tenant:** each OIDC provider signs users into one configured tenant
  (`oidc.tenant`). Startup refuses an unknown or suspended tenant.

### Cookies

- **`__Host-ocricr_session` = `<tenant>.<secret>`:**
  - `Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`; `Max-Age` is the absolute
    timeout;
  - the tenant part is not secret: it lets the lookup run under the tenant's row-level security,
    so a cookie moved to another tenant finds nothing;
  - a new sign-in always creates a new session (no fixation) and revokes the browser's previous
    one.
- **`__Host-ocricr_login`:** a random binding set by `/login` and required by `/callback`, so a
  sign-in completes only in the browser that started it.
  - This stops **login CSRF**, where an attacker sends a victim the callback URL of the attacker's
    own sign-in.
  - It is `SameSite=Lax`, because the IdP's redirect back is a cross-site top-level navigation that
  `Strict` cookies don't ride on. It lives 10 minutes and is cleared on use.
- **The callback returns a page, not a redirect.** `/callback` answers with a small page that
  refreshes to the app. A redirect chain started by the IdP counts as cross-site, so the
  `Strict` session cookie would not be sent on the first page load.

### Timeouts (approved defaults, plan §2 item 4)

- **15 minutes idle** and **10 hours absolute**, checked on every request from `last_seen_at` and
  `expires_at`.
- `last_seen_at` is written at most once a minute.
- A session found expired is revoked with the reason (`idle_timeout`, `absolute_timeout`), and
  sign-out revokes with `signed_out`.

### CSRF

- Every state-changing request (anything but GET, HEAD and OPTIONS) must carry `X-CSRF-Token`, on
  top of `SameSite=Strict`.
- The token is an HMAC-SHA256 of the session secret, so the server stores nothing more, and nobody
  without the cookie can compute it. The single-page app reads it from `GET /auth/session`.
- The authenticator checks it, so no route can forget to.

### Routes (`/api/v1/auth`)

- **`GET /login`:** `public(rate_limited=True)`, rate limited per client address. Optional
  `reauth=true` requires an existing session and sends the user back to the IdP with
  `prompt=login`.
- **`GET /callback`:** rate limited the same way. On success it sets the session cookie, or for a
  re-authentication it updates the session's `auth_time` after checking that it is the **same IdP
  identity**.
  - Every failure is a generic 401 `login_failed`. The reason (`mfa_missing`, `login_unknown`,
    `reauth_user_mismatch`, …) goes to the log now, and to the audit log in step 11.
- **`GET /session`:** `authenticated()`. Returns the caller's session (expiry, idle expiry,
  `auth_time`, permissions) and the CSRF token.
- **`POST /logout`:** `authenticated()`, CSRF-checked. Revokes the session, clears the cookie, and
  returns the IdP's end-session URL, so shared branch workstations can end the IdP session too.
- **Re-authentication for sensitive routes:** `require_recent_auth(principal, now, max_age)`
  answers 401 `reauthentication_required`; the client then goes through `/login?reauth=true`.

### Permissions

Signed-in principals have no permissions until step 11 maps IdP groups to roles (ADR 0027). Until
then only the session routes answer, and every `requires(...)` route is 403.

### Evidence

`backend/tests/db/test_auth_flow.py`, 26 tests through PostgreSQL with the test IdP. They cover:

- cookie attributes;
- no usable secret in the database;
- the same user on repeat sign-ins;
- session replacement;
- login CSRF from another browser;
- callback replay;
- generic failures;
- no session without MFA;
- a cookie moved to another tenant;
- malformed cookies;
- rate limits on the sign-in routes;
- CSRF (missing, wrong, another session's token);
- sign-out and replay of the old cookie;
- the 15-minute idle and 10-hour absolute timeouts;
- re-authentication of the same and of a different person;
- startup refusing an unknown or suspended tenant.

## Addendum: ending sessions early (step 20c, 2026-11-29)

### Context

The internal ASVS review found that a person disabled at the IdP, or removed from a group, kept
their sessions until the 10-hour limit. ADR 0027 had promised a supervisor action for this, but it
was not built. People also could not see or end their own sessions elsewhere (ASVS V7.4.2, V7.4.3,
V7.4.5, V7.5.2; review finding 3). Whether to limit parallel sessions (V7.1.2) was put to the human.

### Decision

- **Parallel sessions stay allowed** (decided by the human on 2026-11-29). Two browsers or screens
  are common. Instead, every session can be seen and ended.
- **Your own sessions:**
  - `GET /auth/sessions` lists your live sessions, newest first, and marks the current one.
  - `POST /auth/sessions/{id}/revoke` ends one of them. Another person's session is not found.
  - `POST /auth/sessions/revoke-others` signs you out everywhere else, for example after a lost
    device. It needs a sign-in within the last 5 minutes.
  - The home screen shows the list, with these actions.
- **Someone else's sessions:**
  - `POST /auth/users/{user_id}/sessions/revoke` ends all of one person's live sessions at once.
  - It needs the new `session.revoke` permission, held by supervisors and system admins
    (ADR 0027), and a recent sign-in.
  - A person outside the tenant gets 404. The person's next request gets 401.
- **From the server:** `ocricr-admin sessions revoke --tenant T (--user U | --all)` ends one
  person's sessions, or every session of a tenant, for example during an incident.
- **Audit:** every revocation is one `auth.sessions_revoked` event in the same transaction. It
  records who acted and whose sessions ended, with a constant reason: `ended_by_user`,
  `ended_by_admin` or `ended_by_operator`.

### Evidence

All in `backend/tests/db/test_auth_flow.py`, through the real sign-in flow:

- `test_people_list_and_end_their_own_sessions`
- `test_nobody_ends_another_persons_session_as_their_own`
- `test_signing_out_everywhere_else_needs_a_recent_sign_in`
- `test_a_supervisor_ends_a_persons_sessions_at_once`:
  - an operator gets 403;
  - a stale sign-in is refused;
  - the event is audited;
  - an unknown person gets 404.
- `test_another_tenant_ends_no_session`: covers both routes, through the cross-tenant table.
- `test_the_cli_ends_a_persons_or_a_tenants_sessions`

Frontend: three tests of the list and its actions. The generated authorization tests cover the new
routes for every role.
