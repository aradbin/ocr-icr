# Internal security review: OWASP ASVS 5.0.0 Level 2 (Phase 1)

| | |
|---|---|
| **Status** | **Reviewed and accepted by the human on 2026-11-29** (Phase 1 plan §9, step 20), with the decisions below. Not a penetration test: the third-party test is Phase 3. |
| **Date** | 2026-11-29 |
| **Standard** | OWASP ASVS 5.0.0 (tag `v5.0.0` of `OWASP/ASVS`, CC BY-SA 4.0). All 253 Level 1 and 2 requirements; the short texts below paraphrase them, and the standard's own wording governs. |
| **Scope** | This repository as of Phase 1a: API, worker, decoder, web image, Compose stacks, CI. The bank's IdP, network and hosts are out of scope, and listed as **Installation** where a requirement depends on them. |
| **Method** | Static review of code, configuration, tests and ADRs, chapter by chapter, with every requirement given a status and its evidence. Every cited file and test was checked to exist. The highest findings were confirmed by reading the code. Findings marked "to confirm" get a failing test before their fix. |

**Status values:**
- **Met:** implemented, with the evidence named.
- **Partial:** part of it is done; the gap is named.
- **Not met:** it applies and is not done.
- **N/A:** it does not apply to this application; the reason is given.
- **Installation:** the bank's environment or IdP meets it; what the bank provides is listed in
  Appendix B.

## Summary

| Chapter | Met | Partial | Not met | N/A | Installation | Total |
|---|---|---|---|---|---|---|
| V1 Encoding and Sanitization | 17 | 0 | 0 | 10 | 0 | 27 |
| V2 Validation and Business Logic | 9 | 2 | 0 | 0 | 0 | 11 |
| V3 Web Frontend Security | 13 | 4 | 0 | 1 | 1 | 19 |
| V4 API and Web Service | 3 | 1 | 0 | 6 | 0 | 10 |
| V5 File Handling | 7 | 1 | 1 | 0 | 0 | 9 |
| V6 Authentication | 5 | 3 | 0 | 1 | 26 | 35 |
| V7 Session Management | 9 | 3 | 5 | 0 | 1 | 18 |
| V8 Authorization | 6 | 1 | 0 | 0 | 0 | 7 |
| V9 Self-contained Tokens | 6 | 0 | 0 | 0 | 1 | 7 |
| V10 OAuth and OIDC | 7 | 0 | 0 | 10 | 12 | 29 |
| V11 Cryptography | 7 | 4 | 1 | 2 | 0 | 14 |
| V12 Secure Communication | 4 | 3 | 0 | 1 | 1 | 9 |
| V13 Configuration | 9 | 4 | 0 | 0 | 0 | 13 |
| V14 Data Protection | 5 | 4 | 0 | 0 | 0 | 9 |
| V15 Secure Coding and Architecture | 10 | 2 | 1 | 0 | 0 | 13 |
| V16 Security Logging and Error Handling | 7 | 7 | 0 | 0 | 2 | 16 |
| V17 WebRTC | 0 | 0 | 0 | 7 | 0 | 7 |
| **All** | **124** | **39** | **8** | **38** | **44** | **253** |

## Findings to act on, by priority

Each finding gives the ASVS IDs it comes from. "Confirmed" means the behaviour was read in the code
for this review.

**Before Phase 1b (bank staging):**

1. **Batch ownership** (V8.2.2, confirmed).
   - Batch routes check the tenant and `batch.upload`, but not the batch's creator. Any uploader in
     the tenant can read the status of another person's or API client's batch, add files to it or
     submit it, including open watched-folder batches. No content or file names are exposed.
   - Fix: restrict the batch routes to the batch's creator (404 otherwise), with a test of two
     uploaders.
2. **A missing `auth_time` counts as a fresh sign-in** (V6.8.4, confirmed).
   - `api/auth.py` uses the current time when the IdP omits `auth_time`. A sign-in through a
     long-lived IdP session can therefore skip re-authentication for 5 minutes.
   - Fix: treat a missing `auth_time` as stale, or require it (ADR 0026).
3. **No way to end a disabled user's sessions** (V7.4.2, V7.4.5, V7.4.3, V7.5.2).
   - A person disabled at the IdP keeps working until the 10-hour limit.
   - There is no admin revocation, no back-channel logout, and no "sign out my other sessions".
     ADR 0027 planned supervisor revocation; it was not built.
   - Fix: admin and `ocricr-admin` revocation per user and per tenant (audited, with recent
     re-authentication), and the user's own session list.
4. **Request bodies are parsed before authentication** (V2.4.1, V4; to confirm).
   - FastAPI reads JSON bodies before running the auth dependency, and nginx allows 500 MB on all of
     `/api/`. An unauthenticated client could make the API hold large bodies in memory.
   - Fix: a small body limit in nginx and in an ASGI middleware, raised only for file uploads and
     form bundles.
5. **The schema owner's password is mounted where it is not used** (V13.3.2, confirmed).
   - `deploy/compose/compose.yaml` gives `db_migrator_password` to `api` and `worker`.
   - Fix: mount it only into `migrate` and `partitions`, or in one-off admin runs.
6. **Production may run the API without TLS** (V12.3.1, V12.3.3).
   - The API serves plain HTTP when `api.tls_cert_file` is unset.
   - Fix: production refuses to start without it, as it refuses OIDC without MFA. The metrics ports
     stay on loopback, documented.

**Hardening, Phase 1b or 2:**

7. **Ciphers** (V12.1.2, V11.3.2, V11.2.3): AEAD-only cipher lists for PostgreSQL, uvicorn and
   outbound clients, as nginx already has; RSA keys of at least 3072 bits for IdP JWKS.
8. **Headers on nginx's own responses** (V3.4.1, V3.4.3, V3.4.4, V3.4.6):
   - HSTS with `includeSubDomains`, at the server level;
   - `nosniff` and `frame-ancestors` on `/nginx-health` and on nginx-generated `/api/` errors;
   - `base-uri 'none'` and `object-src 'none'` in the API's own CSP.
9. **Security events** (V16.2.1, V16.3.1, V16.3.2, V16.3.3, V16.2.4):
   - `authz.denied`, CSRF failures, 429s and API-client authentication as safe log events;
   - the access line gains actor and tenant;
   - nginx logs JSON with a request ID passed to the API.
10. **Smaller items:**
    - the API refuses `pipeline.forms_source=directory` in production (V15.2.3);
    - the frontend clears its cache on sign-out and on 401, and sign-out sends `Clear-Site-Data`
      (V14.3.1);
    - responses that serve files set `Content-Disposition` (V5.4.1);
    - failed bearer tokens are rate limited per address (V6.1.1).

**Decisions for the human** (decided on 2026-11-29: findings 1–6 are fixed before Phase 1b;
antivirus by a bundled ClamAV in its own container, GPL-2.0 approved as a separate, unmodified
program; vulnerability time frames 7 days for CRITICAL and 30 for HIGH, with CI failing on fixable
HIGH; concurrent sessions and blocking cross-field rules still open):

11. **Antivirus scanning of uploads** (V5.4.3, Not met).
    - Our mitigation is that originals are never served back, only re-encoded PNGs.
    - Options: the bank's own antivirus over ICAP before decoding, or ClamAV, which is GPL and so
      needs approval.
12. **Vulnerability remediation time frames** (V15.1.1, Not met; V15.2.1).
    - A policy per severity, and whether HIGH image findings should fail CI (today only fixable
      CRITICAL does).
13. **Concurrent sessions** (V7.1.2, Not met): a limit per user, or unlimited and documented.
14. **Cross-field rules are warnings** (V2.2.3, Partial): decided by the human on 2026-11-28
    (ADR 0030). A blocking severity is proposed for Phase 2.

**Documents to write** (several Partial items):
- a cryptographic inventory and key-management policy (V11.1.1, V11.1.2);
- a communications inventory (V13.1.1);
- a data and log inventory, with retention and access rules (V14.1.1, V14.1.2, V16.1.1, V16.4.2);
- an authentication inventory (V6.1.3);
- the IdP and installation security requirements for banks (Appendix B), derived from the
  development realm.

## Requirements by chapter

### V1 Encoding and Sanitization

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V1.1.1 | Decode input to canonical form once, before validating | Met | Keyed values are NFC-normalized once and then checked (`backend/src/ocricr/validation/keying.py`, `prepare`). `X-File-Name` is percent-decoded once and then cleaned (`backend/src/ocricr/api/batch_routes.py`, `file_name`). Test `test_text_is_nfc_composed` in `backend/tests/validation/test_keying.py`. |
| V1.1.2 | Output encoding as final step or by the interpreter | Met | Encoding is left to each sink: React JSX, SQLAlchemy bound parameters, `json.dumps`, the `csv` writer (`backend/src/ocricr/export/formats.py`) and `html.escape` in `backend/src/ocricr/pipeline/preview.py`. |
| V1.2.1 | Context-aware encoding for HTTP, HTML, XML output | Met | The API returns only JSON (`backend/src/ocricr/api/problems.py`) plus one constant HTML page (`_AFTER_LOGIN` in `backend/src/ocricr/api/auth.py`). The form preview HTML escapes every string. The SPA renders through React. |
| V1.2.2 | Encode untrusted URL parts; allow only safe URL schemes | Met | IdP URLs are built with `urlencode` (`backend/src/ocricr/api/oidc/flow.py`). `safeLogoutUrl` in `frontend/src/auth/session.ts` accepts only https. Test refuses a javascript: logout URL (`frontend/src/app/App.test.tsx`). Path parameters go through openapi-fetch. |
| V1.2.3 | Encode when building JavaScript or JSON | Met | JSON comes only from pydantic, FastAPI or `json.dumps` (`backend/src/ocricr/export/formats.py`, `to_json`). No JSON or JS is assembled from strings. The CSP forbids inline scripts. |
| V1.2.4 | Parameterized database queries | Met | SQLAlchemy Core with bound parameters (ADR 0020). Ruff bandit rules (`S`) are on in `pyproject.toml`. The only f-string DDL, in `backend/src/ocricr/core/partitions.py`, uses regex-checked identifiers and integers. |
| V1.2.5 | Protect against OS command injection | Met | The only subprocess is a fixed argv with `env={}` and no shell (`backend/src/ocricr/ingestion/sandbox.py`). Ruff S603/S607 are enforced. |
| V1.2.6 | Protect against LDAP injection | N/A | No LDAP. Groups arrive as OIDC ID-token claims (ADR 0026). |
| V1.2.7 | Protect against XPath injection | N/A | No XPath or XML queries anywhere. |
| V1.2.8 | Run LaTeX securely | N/A | No LaTeX processing. |
| V1.2.9 | Escape regex metacharacters in untrusted data | Met | No untrusted data is put into a regex. Keying patterns are built from charset enums (`_charset_pattern` in `backend/src/ocricr/validation/keying.py`). The frontend builds no `RegExp` from input. |
| V1.3.1 | Sanitize WYSIWYG/HTML input with a known library | N/A | The application accepts no HTML or rich-text input. |
| V1.3.2 | Avoid eval and dynamic code execution | Met | No eval, exec or `new Function` in backend or frontend. Ruff `S` bans eval. The CSP has no unsafe-eval, and `frontend/src/security/csp.test.ts` checks for `unsafe-`. |
| V1.3.3 | Sanitize data before dangerous contexts | Met | File names lose directories and control characters and are capped (`file_name`). Folders allow only safe segments (`check_drop_folder` in `backend/src/ocricr/admin/destinations.py`). Excel CSV neutralizes formulas (test `test_excel_dialect_has_a_bom_and_neutralizes_formulas_but_not_numbers`). |
| V1.3.4 | Sanitize user-supplied SVG | N/A | Uploads are allowlisted by content as PNG, JPEG, TIFF or PDF (`backend/src/ocricr/ingestion/sniff.py`). SVG is never accepted. |
| V1.3.5 | Sanitize or disable Markdown, CSS, XSL templates | N/A | No user-supplied Markdown, CSS, XSL or BBCode is processed or rendered. |
| V1.3.6 | SSRF protection via allowlists | Met | Webhooks: https only, installation host allowlist checked when proposed and at delivery, no redirects, no proxies (`backend/src/ocricr/export/webhook.py`, ADR 0032). The IdP transport refuses plain HTTP and redirects. Tests in `backend/tests/export/test_webhook.py`. |
| V1.3.7 | No templates built from untrusted input | Met | No template engine is a dependency. The callback HTML is a constant. The preview escapes its values. UI messages are a static ICU catalogue keyed by typed IDs (`frontend/src/i18n/messages.test.ts`). |
| V1.3.8 | Protect against JNDI injection | N/A | Python and TypeScript only. No JNDI. |
| V1.3.9 | Sanitize content sent to memcache | N/A | No memcache. Queue and cache state live in PostgreSQL (ADR 0005). |
| V1.3.10 | Sanitize format strings | Met | Format strings are constants only (one `str.format` call, in `backend/src/ocricr/api/auth.py`). UI messages come only from the compiled catalogue, never from input or server text. |
| V1.3.11 | Sanitize input to SMTP or IMAP | N/A | The application sends no mail. |
| V1.4.1 | Memory-safe strings and buffers | Met | Our code is Python and TypeScript, which are memory-safe. The native parsers (Pillow, PDFium) run only in the sandboxed decoder under rlimits (`backend/src/ocricr/ingestion/decoder_child.py`, ADR 0022) and are fuzzed (`tools/fuzz/fuzz_decoder.py`). |
| V1.4.2 | Prevent integer overflow with range checks | Met | Python integers do not overflow. Pages and pixels are checked from headers before decoding (`backend/src/ocricr/ingestion/limits.py`, test `test_limits_checked_before_decoding`). Inputs have `ge`/`le` bounds, and corners must be finite (`backend/src/ocricr/pipeline/manual.py`). |
| V1.4.3 | Release memory; no dangling pointers | Met | Memory is garbage-collected. Each file decodes in a fresh child process that is killed afterwards (`backend/src/ocricr/ingestion/sandbox.py`). The frontend revokes object URLs (`frontend/src/supervision/pageImage.tsx`). |
| V1.5.1 | Restrictive XML parser configuration (no XXE) | N/A | No XML input. Only boto3 parses XML, from the installation's own S3 store, with Python expat, which does not resolve external entities. PDF forms (XFA) are never initialized (ADR 0023). |
| V1.5.2 | Safe deserialization of untrusted data | Met | JSON is parsed into pydantic models with `extra="forbid"`. YAML uses `yaml.safe_load` (`backend/src/ocricr/core/schemas/formdef.py`). Pickle is banned (CLAUDE.md rule 4). The decoder protocol uses JSON frames (`backend/src/ocricr/ingestion/protocol.py`). |

### V2 Validation and Business Logic

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V2.1.1 | Documented input validation rules per data item | Met | Field types, charsets, lengths and validators are defined in the Form Definition schema (`docs/schemas/form-definition.v1.0.json`, ADR 0006). Keying constraints are in ADR 0030. API input models are in `docs/api/openapi.v1.json`. |
| V2.1.2 | Documented rules for combined data consistency | Met | ADR 0030 documents cross-field validators (minimum age, fields that must differ). Form Definitions declare `cross_field_rules` (`backend/src/ocricr/core/schemas/formdef.py`). |
| V2.1.3 | Documented business limits, per user and global | Met | `docs/plans/phase-1.md` §5.4 table: uploads per user per minute, pending pages per tenant, file, page and pixel caps. Per-principal rate limits are in ADR 0037. Quotas are in ADR 0038. |
| V2.2.1 | Validate all input positively against expected rules | Met | Request models use `extra="forbid"` with patterns and bounds (`backend/src/ocricr/api/review_routes.py`, `supervision_routes.py`). IDs are parsed as typed IDs. Keyed values must pass the field's charset, length, date and option rules (`prepare`). |
| V2.2.2 | Enforce validation at a trusted server layer | Met | The server checks every review action with `keying.prepare`. The UI only mirrors those rules (`keying_rules`). Test `test_keying_constraints_are_enforced` in `backend/tests/db/test_review.py`. |
| V2.2.3 | Combinations of related items reasonable per rules | Partial | Cross-field rules run, but only as warnings that the operator confirms (human decision 2026-11-28). Documents with failed rules still reach verified (ADR 0030; `test_cross_field_rules_end_as_warnings`). Hard rules from the bank are deferred to Phase 2. |
| V2.3.1 | Business flows in order, without skipped steps | Met | Document and field state machines refuse invalid transitions (`backend/src/ocricr/core/schemas/lifecycle.py`; `backend/tests/core/schemas/test_lifecycle.py`). Only the lease holder can submit, and the adjudicator keyed neither value (`backend/tests/db/test_review.py`). |
| V2.3.2 | Business limits implemented as documented | Met | Rate limits, upload limits and the pending-pages quota match the configured defaults (`backend/src/ocricr/core/config.py`, `backend/src/ocricr/api/ratelimit.py`, `backend/src/ocricr/api/batch_routes.py`). Tests: `test_rate_limit_per_principal_with_retry_after`, `test_page_size_is_capped`, `test_limits_checked_before_decoding`. |
| V2.3.3 | Business operations atomic or rolled back | Met | State changes, the next jobs (ADR 0034) and audit events (ADR 0028) are written in one `tenant_transaction` (`backend/src/ocricr/core/db.py`). Test `backend/tests/db/test_no_silent_failures.py`. |
| V2.3.4 | Locking prevents double-booking of limited resources | Met | Review tasks are leased with `FOR UPDATE SKIP LOCKED` (`backend/src/ocricr/review/service.py`). Change requests lock rows and go stale when the state changes (`backend/src/ocricr/admin/changes.py`). Tests `test_a_request_based_on_an_old_state_goes_stale` and `test_the_database_itself_refuses_self_approval`. |
| V2.4.1 | Anti-automation against excessive calls and resource use | Partial | Present: per-principal and per-address rate limits, upload limits, pending-pages quota, page-size cap, 5 s query timeout (ADRs 0037, 0038). Gap: FastAPI parses JSON bodies before authentication runs, and nginx allows 500 MB on every /api/ route. Limits are also per node. |

### V3 Web Frontend Security

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V3.2.1 | Prevent rendering responses in the wrong context | Met | Uploaded bytes are never served back. Crops and pages are re-encoded PNGs served as `image/png`. Every API response sends nosniff and `default-src 'none'` (`SECURITY_HEADERS` in `backend/src/ocricr/api/middleware.py`). Pull results go only to bearer-token clients. |
| V3.2.2 | Display text with safe rendering functions | Met | All UI text goes through React JSX and react-intl `FormattedMessage` (`frontend/src/i18n/Text.tsx`). `frontend/src/security/csp.test.ts` fails on any `dangerouslySetInnerHTML`. No innerHTML or document.write is used. |
| V3.3.1 | Cookies Secure, with __Host- or __Secure- prefix | Met | Both cookies are `__Host-` and `Secure` (`backend/src/ocricr/api/auth.py`). Test `test_sign_in_sets_a_strict_host_only_session_cookie` in `backend/tests/db/test_auth_flow.py`. |
| V3.3.2 | SameSite set per cookie purpose | Met | Session cookie `SameSite=Strict`. The login-binding cookie is `Lax` for the IdP's cross-site redirect and lasts 10 minutes, as documented in ADR 0026. Covered by the same test. |
| V3.3.3 | __Host- prefix unless shared with other hosts | Met | `__Host-ocricr_session` and `__Host-ocricr_login`, path `/`, no Domain (the test asserts there is no domain). |
| V3.3.4 | HttpOnly for script-inaccessible cookies; token only in Set-Cookie | Met | Both cookies are HttpOnly. The session secret is sent only in Set-Cookie. The browser receives only an HMAC-derived CSRF token (`csrf_token`), never the secret. Tokens never reach the browser (ADR 0026). |
| V3.4.1 | HSTS on all responses, max-age of 1 year or more, includeSubDomains | Partial | `max-age=31536000` is sent for SPA and /api/ (`deploy/web/security-headers.conf`, `deploy/web/nginx.conf`). Missing: includeSubDomains (L2), and HSTS on `/healthz`, `/readyz` and `/nginx-health`. |
| V3.4.2 | CORS origin fixed or allowlisted | Met | No CORS middleware and no Access-Control-* headers anywhere (`backend/src/ocricr/api/app.py`). The SPA and API share one origin behind nginx, so browsers block cross-origin reads. |
| V3.4.3 | CSP with object-src 'none', base-uri 'none', allowlist | Partial | The SPA policy has `script-src 'self'`, `object-src 'none'` and `base-uri 'none'`, and is checked by `frontend/src/security/csp.test.ts` and `deploy/images/smoke_web.py`. The API policy, including the HTML callback page, lacks base-uri 'none' and an explicit object-src. nginx-generated errors carry no CSP. |
| V3.4.4 | X-Content-Type-Options nosniff on all responses | Partial | Sent by the SPA locations and the API middleware (test `test_health_is_public_and_carries_security_headers`). Missing on `/nginx-health` and on errors nginx generates in `/api/` (413, 502, 504), which get only HSTS. |
| V3.4.5 | Referrer-Policy prevents leaking sensitive URL data | Met | `Referrer-Policy: no-referrer` on SPA responses (`deploy/web/security-headers.conf`) and API responses (`backend/src/ocricr/api/middleware.py`). |
| V3.4.6 | CSP frame-ancestors on every response | Partial | `frame-ancestors 'none'` on the SPA and on every API response. Missing on `/nginx-health` and on errors nginx generates for `/api/`. |
| V3.5.1 | Anti-forgery validation of cross-origin sensitive requests | Met | Every non-safe request with a session needs `X-CSRF-Token`, an HMAC of the session secret compared in constant time (`SessionAuthenticator`). Strict SameSite adds protection. Test `test_state_changing_requests_need_the_csrf_token`. |
| V3.5.2 | Preflight-reliant functions cannot be reached by simple requests | Met | State-changing calls need a custom header: `X-CSRF-Token` for sessions or `Authorization` for API clients (`CombinedAuthenticator`). A request without a preflight cannot carry either. |
| V3.5.3 | Sensitive functions use non-safe HTTP methods | Met | Every browser state change is POST (route list in `backend/src/ocricr/api/*_routes.py`). The GET result fetch that records a delivery needs a bearer token, so a browser cannot trigger it cross-site. |
| V3.5.4 | Separate applications on separate hostnames | Installation | The SPA and API are one application on one origin. The bank must give the platform a dedicated hostname, not shared with other bank apps or the IdP. No deployment document says this yet. |
| V3.5.5 | Validate postMessage origin and syntax | N/A | The frontend uses no postMessage and no message listeners. |
| V3.7.1 | Only supported, secure client-side technologies | Met | React 19, TypeScript, no plugins (`frontend/package.json`). `object-src 'none'` blocks plugin content. Dependencies are scanned by OSV-Scanner (ADR 0031). |
| V3.7.2 | Redirects to other hosts only via allowlist | Met | External redirects go only to the configured IdP's discovered endpoints (`backend/src/ocricr/api/oidc/flow.py`). The post-login target is fixed (`after_login`). The frontend follows only an https IdP logout URL. No route takes a return URL. |

### V4 API and Web Service

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V4.1.1 | Content-Type matches body, with charset for text types | Partial | API sets explicit types (problem+json, image/png, `text/csv; charset=utf-8` in export/formats.py; Starlette adds charset to the HTML callback). Gaps: nginx default charset_types omits text/css for SPA assets; /nginx-health adds Content-Type on top of default_type. |
| V4.1.2 | Only browser endpoints redirect HTTP to HTTPS | Met | No plain-HTTP listener: deploy/web/nginx.conf listens on 8443 ssl only, deploy/compose/compose.yaml publishes only 8443, the API itself serves TLS (api.tls_cert_file). No transparent redirects exist; HSTS is added. |
| V4.1.3 | Intermediary-set headers cannot be overridden by users | Met | nginx sets X-Forwarded-Proto to a constant; uvicorn trusts X-Forwarded-For only from nginx's fixed address (api.trusted_proxies, compose) and takes the rightmost untrusted hop. Request IDs never from client (test_request_ids_are_never_taken_from_the_client). No identity headers. |
| V4.2.1 | Message boundaries parsed correctly, no request smuggling | Met | No own HTTP parsing: nginx 1.26.3 pinned (deploy/images/Dockerfile) in front, uvicorn on h11 0.16.0 (uv.lock), both RFC-conformant on TE plus CL. No dedicated smuggling test exists. |
| V4.3.1 | GraphQL query cost or depth limits | N/A | No GraphQL anywhere; REST only (docs/api/openapi.v1.json). |
| V4.3.2 | GraphQL introspection disabled in production | N/A | No GraphQL. |
| V4.4.1 | WebSockets use WSS | N/A | No WebSocket endpoints or clients; uvicorn installed without websocket extras (ADR 0037). |
| V4.4.2 | WebSocket handshake checks Origin | N/A | No WebSockets. |
| V4.4.3 | Dedicated WebSocket tokens follow session rules | N/A | No WebSockets. |
| V4.4.4 | WebSocket tokens obtained through authenticated HTTPS session | N/A | No WebSockets. |

### V5 File Handling

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V5.1.1 | Documented file types, size limits and malicious-file handling | Met | ADR 0022: PNG, JPEG, TIFF, PDF by content (extensions deliberately ignored), size, page, pixel, time and memory limits with hard caps, re-encoding to PNG, rejection reasons. ADR 0029: Form bundle limits. ADR 0039: watched folders reuse intake. |
| V5.2.1 | Only file sizes the app can process are accepted | Met | 413 on declared oversize and streamed cap (api/batch_routes.py, ingestion/intake.py), nginx client_max_body_size, decoder limits (ingestion/limits.py). Tests: test_too_large_files_are_recorded_as_refused, test_too_large_files_are_rejected_while_streaming, test_limits_checked_before_decoding. |
| V5.2.2 | Content validated against expected type for all files | Met | Type by magic bytes only (ingestion/sniff.py), Pillow restricted to the sniffed parser, full decode and re-encode in the sandbox (ADR 0022). Templates: PNG signature and hash (admin/forms.py). Tests: test_type_is_decided_by_content, test_hostile_files_end_as_pages_or_a_reason. |
| V5.2.3 | Compressed files checked for uncompressed size and count | Met | No archive formats accepted. For compressed images and PDFs, page count and pixel dimensions are checked before decoding, plus memory rlimit. Tests: png_zlib_bomb, tiff_page_flood, pdf_page_flood cases in test_hostile_files_end_as_pages_or_a_reason. |
| V5.3.1 | Uploaded files in public folders never executed | Met | Uploads go only to EncryptedObjectStore (ADR 0021), never under the nginx root /srv/www (deploy/web/nginx.conf), which holds only the SPA build. The API serves only re-encoded PNGs through authorized routes. |
| V5.3.2 | File paths built from trusted data, not user filenames | Met | Object keys from typed IDs with segment validation (test_object_key_rejects_unsafe_paths); upload names sealed, never used in paths (ADR 0038); watch and drop folders relative and confined (test_folders_must_be_plain_relative_paths, test_a_symlink_out_of_the_tenant_directory_is_refused). |
| V5.4.1 | Ignore user filenames; set Content-Disposition filename on responses | Partial | User file names are cleaned, sealed and never returned (test_file_names_are_cleaned). Gap: no file response sets Content-Disposition (pull results in api/export_routes.py, crops and page images in review_routes.py and supervision_routes.py). |
| V5.4.2 | Served file names encoded or sanitized | Met | No user-supplied file name is ever served. File-drop export names are built from document and delivery IDs only (export/filedrop.py). |
| V5.4.3 | Untrusted files scanned by antivirus | Not met | No antivirus scanning anywhere. Mitigation only: originals are never served back; users get freshly re-encoded PNG pixels from the sandboxed decoder (ADR 0022). |

### V6 Authentication

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V6.1.1 | Documented anti-brute-force, rate limiting, lockout abuse controls | Partial | ADR 0026 documents per-address limits on sign-in routes; ADR 0038 documents 256-bit API tokens. Missing: a document stating what the IdP must do (brute force, lockout without abuse); failed bearer-token attempts are not rate limited. |
| V6.1.2 | Documented context-specific password deny list | Installation | Users have no platform passwords (plan §5.11). The bank documents a deny list (bank, product, system and role names) in its IdP password policy. |
| V6.1.3 | All authentication pathways documented with their strength | Partial | Session sign-in (ADR 0026), API client tokens (ADR 0038, one credential per request), public probes and sign-in routes (ADR 0037) are documented, but in separate ADRs; no single inventory with strength per pathway, including the installer CLI. |
| V6.2.1 | Passwords at least 8 characters | Installation | No passwords in the platform; the bank's IdP enforces at least 8 (15 recommended). |
| V6.2.2 | Users can change their password | Installation | Password change is offered by the bank's IdP. |
| V6.2.3 | Change requires current and new password | Installation | Bank's IdP password change must require the current password. |
| V6.2.4 | New passwords checked against top 3000 list | Installation | Bank's IdP must check new passwords against a common-password list. |
| V6.2.5 | No composition rules on passwords | Installation | Bank's IdP policy must not impose character-class rules. |
| V6.2.6 | Password fields use type=password | Installation | The platform has no password fields (frontend/src); the IdP login page must mask entry. |
| V6.2.7 | Paste and password managers allowed | Installation | IdP login page must allow paste and password managers. |
| V6.2.8 | Password verified exactly as entered | Installation | IdP must not truncate or case-fold passwords. |
| V6.2.9 | Passwords of 64+ characters permitted | Installation | IdP must accept passwords of at least 64 characters. |
| V6.2.10 | No forced periodic password rotation | Installation | IdP policy must not force periodic rotation. |
| V6.2.11 | Context-specific deny list enforced | Installation | IdP must enforce the bank's documented context-specific deny list. |
| V6.2.12 | New passwords checked against breached passwords | Installation | IdP must check passwords against a breached-password set (offline list on premises). |
| V6.3.1 | Brute-force controls implemented as documented | Installation | Password brute force happens at the IdP, which must throttle. Platform part done: sign-in routes limited per address (test_sign_in_routes_are_rate_limited_per_address); failed sign-ins logged and audited. |
| V6.3.2 | No default accounts | Met | No local user accounts; first administrator is an IdP group mapped by `ocricr-admin roles bootstrap` on an empty tenant (ADR 0027). Database roles get random passwords (deploy/compose/init_secrets.py); dev Keycloak users are dev-only. |
| V6.3.3 | MFA required to access the application | Met | ID token must carry a configured acr or amr value (api/oidc/tokens.py); production refuses config without one (core/config.py). Tests: test_without_mfa_the_sign_in_is_refused, test_without_mfa_there_is_no_session, test_production_settings_require_mfa_and_https. |
| V6.3.4 | No undocumented pathways; consistent strength | Met | CombinedAuthenticator never mixes credentials (api/auth.py); startup refuses routes without exactly one declaration (test_every_route_declares_exactly_one_requirement); generated per-route tests (test_each_role_gets_exactly_what_its_permissions_allow); clients limited to upload and pull (test_a_client_can_only_upload). |
| V6.4.1 | Initial passwords or activation codes random and short-lived | Installation | Platform issues no passwords or activation codes; IdP must handle initial credentials. API client tokens are CSPRNG, picked up once within 24 h (ADR 0038). |
| V6.4.2 | No password hints or secret questions | Installation | None in the platform; the IdP must not offer them. |
| V6.4.3 | Password reset does not bypass MFA | Installation | Password reset is at the IdP and must not bypass MFA. |
| V6.4.4 | Lost MFA factor needs identity proofing as at enrolment | Installation | Bank's IdP and help-desk process must re-proof identity. |
| V6.5.1 | OTPs and lookup secrets usable once | Installation | No OTP or lookup secrets in the platform; IdP MFA must enforce single use. |
| V6.5.2 | Low-entropy lookup secrets hashed with salt | Installation | IdP concern. Platform's own bearer secrets are 256-bit and stored as SHA-256, which meets the 112-bit rule (admin/api_clients.py, admin/sessions.py). |
| V6.5.3 | OTP seeds and codes from a CSPRNG | Installation | IdP must generate MFA secrets with a CSPRNG. |
| V6.5.4 | Lookup and OOB codes at least 20 bits | Installation | IdP MFA configuration. |
| V6.5.5 | OOB codes 10 min, TOTP 30 s lifetime | Installation | IdP MFA configuration. |
| V6.6.1 | SMS OTP only with validated number, stronger options offered | Installation | Bank should prefer TOTP or hardware keys; if SMS is used, numbers validated and risks explained. |
| V6.6.2 | OOB requests bound to the original authentication | Installation | IdP MFA must bind codes to the authentication transaction. |
| V6.6.3 | OOB codes protected by rate limiting | Installation | IdP MFA must rate limit code attempts. |
| V6.8.1 | No identity spoofing across multiple IdPs | Met | One IdP per installation and tenant (oidc settings, ADR 0026); users keyed by tenant, issuer and subject (unique constraint in admin/tables.py); re-auth must be the same identity (test_reauthentication_needs_a_session_and_the_same_person). |
| V6.8.2 | Assertion signatures always validated | Met | Algorithm allowlist RS256, PS256, ES256, no none or HMAC, joserfc verification by kid (api/oidc/tokens.py, ADR 0026). Tests: test_attack_cases_are_refused_with_a_reason, test_private_and_encryption_keys_in_the_jwks_are_ignored. |
| V6.8.3 | SAML assertions used only once | N/A | No SAML in Phase 1; SAML would need its own ADR (ADR 0026). |
| V6.8.4 | IdP strength and recency verified from acr, amr, auth_time | Partial | acr or amr checked on every sign-in; sensitive actions need fresh auth_time with max_age (test_reauthentication_needs_a_fresh_sign_in). Gap: an initial sign-in without auth_time is treated as authenticated now, instead of as stale. |

### V7 Session Management

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V7.1.1 | Idle and absolute timeouts documented and justified against NIST 800-63B | Met | 15 min idle, 10 h absolute approved in docs/plans/phase-1.md §2 item 4 and ADR 0026 (Timeouts). Both are within NIST AAL2 limits, so no deviation needs justifying; NIST is not cited explicitly. |
| V7.1.2 | Documented limit and behaviour for concurrent sessions per account | Not met | Nothing documents it. Code allows unlimited parallel sessions per user across browsers. A new sign-in replaces only the same browser's session (api/auth.py callback). |
| V7.1.3 | Federated session systems and lifetime/termination coordination documented | Partial | ADR 0026 documents the IdP, prompt=login with max_age re-auth, and the IdP end-session URL on logout. It does not say how IdP SSO lifetime relates to app sessions, or what happens when the IdP session or account ends. |
| V7.2.1 | Session tokens verified by trusted backend | Met | SessionStore.resolve in backend/src/ocricr/admin/sessions.py looks up a hash of the cookie secret server-side. SessionAuthenticator in backend/src/ocricr/api/auth.py runs on every request. |
| V7.2.2 | Dynamic session tokens, not static API secrets | Met | Each sign-in creates a new random secret (sessions.py sign_in, secrets.token_urlsafe(32)). The cookie format is tenant.secret. |
| V7.2.3 | Reference tokens unique, CSPRNG, at least 128 bits | Met | 32 bytes from the secrets module (256 bits). The secret_hash column is unique (backend/src/ocricr/admin/tables.py). The cookie format is enforced by a regex (parse_session_cookie). |
| V7.2.4 | New token on authentication and re-authentication; old one terminated | Partial | Sign-in creates a new session and revokes the browser's previous one (test_signing_in_again_replaces_the_browsers_old_session). Re-authentication keeps the same session secret and only updates auth_time; test_reauthentication_refreshes_auth_time asserts this. |
| V7.3.1 | Inactivity timeout enforced | Met | Checked from last_seen_at in SessionStore.resolve; configured by api.session_idle_minutes (core/config.py). Test: test_fifteen_idle_minutes_end_a_session in backend/tests/db/test_auth_flow.py. |
| V7.3.2 | Absolute maximum session lifetime enforced | Met | Checked against expires_at; configured by api.session_absolute_hours. Cookie Max-Age equals the absolute lifetime. Test: test_ten_hours_end_a_session_however_active. |
| V7.4.1 | Terminated sessions unusable; backend invalidates them | Met | Logout and expiry set revoked_at server-side (SessionStore.revoke and resolve). test_sign_out_ends_the_session replays the old cookie and gets 401. |
| V7.4.2 | All sessions end when account disabled or deleted | Not met | No per-user disable and no OIDC back-channel logout. A user disabled at the IdP keeps app sessions up to 10 h (15 min idle). ADR 0027 promised supervisor session revocation in step 16; it does not exist. |
| V7.4.3 | Option to end other sessions after an authentication factor changes | Not met | Factors live at the IdP, and the app gets no signal when they change. No "sign out other sessions" action exists in the API or UI. |
| V7.4.4 | Visible logout on all authenticated pages | Met | frontend/src/app/Layout.tsx puts a sign-out button in the header of every routed page (frontend/src/app/routes.tsx). App.test.tsx covers sign-out, CSRF and the IdP logout redirect. |
| V7.4.5 | Admins can terminate sessions of a user or all users | Not met | No admin route or ocricr-admin command revokes sessions (backend/src/ocricr/admin/cli.py, api routes). Only the user's own logout and the timeouts end sessions. |
| V7.5.1 | Full re-authentication before changing authentication-related account attributes | Installation | The app stores no email, phone, MFA or recovery data (admin_users holds only issuer and sub). The bank IdP must require re-authentication for changes to these attributes. |
| V7.5.2 | Users can view and terminate their active sessions | Not met | GET /auth/session shows only the current session. There is no list of a user's sessions and no way to revoke others. |
| V7.6.1 | RP and IdP session lifetimes behave as documented; re-auth at max interval | Partial | App lifetimes are enforced and tested. A normal sign-in sends no max_age, so after the 10 h limit the IdP's SSO session may sign the user in silently. The bank IdP must cap SSO lifetime (dev realm.json uses 900 s / 36000 s). |
| V7.6.2 | Session creation needs explicit user action | Met | Sign-in starts only from the button in SignInPage (frontend/src/app/pages.tsx). The callback needs the login binding cookie set by /login in the same browser (test_a_callback_from_another_browser_is_refused). |

### V8 Authorization

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V8.1.1 | Documented function-level and data-specific access rules | Met | Roles to permissions table (ADR 0027, core/permissions.py); object rules: task holder (ADR 0030), adjudicator's own task and supervisor queues (ADR 0040), pull client's own deliveries (ADR 0032), token pickup by maker only (ADR 0038). Batch ownership is not defined (see V8.2.2). |
| V8.1.2 | Documented field-level read and write rules | Met | Masking of government_id, financial, contact values for every role; reveal one value only with document.view, audited; keyers see only their field's crop and write only their task's field (ADRs 0027, 0030, 0040; plan §5.11). |
| V8.2.1 | Function-level access needs explicit permission | Met | Every route declares one requirement, checked at startup (api/security.py); generated tests per route and role, 401 without principal (backend/tests/api/test_authorization.py); content invariant (test_system_admins_and_auditors_never_reach_document_content). |
| V8.2.2 | Data-specific access restricted (IDOR, BOLA) | Partial | Holder checks on tasks and crops (test_skip_and_wrong_crop, test_an_adjudicator_gets_document_mode_for_their_task), pull per client (test_a_client_sees_only_its_own_deliveries). Gap: batch routes check tenant only; any uploader can read, add files to or submit another's batch. |
| V8.2.3 | Field-level access restricted (BOPLA) | Met | Explicit Pydantic response models; values masked by class until an audited reveal (test_supervisors_see_the_document_masked, test_reveal_shows_one_value_and_is_audited); corrections only to one's own key (test_only_your_own_key_and_never_a_required_mark). |
| V8.3.1 | Authorization enforced server-side, not in the client | Met | Enforced in the `_Requirement` dependency, object checks in services and forced RLS; the SPA's permission list is only for display (SessionInfo in api/auth.py). |
| V8.4.1 | Cross-tenant controls in a multi-tenant app | Met | Forced RLS on every tenant table (test_every_tenant_scoped_table_has_forced_rls), tenant-keyed storage (test_tenants_are_isolated), tenant bound in cookie and token (test_a_cookie_moved_to_another_tenant_finds_nothing), CROSS_TENANT_CASES required per ID route (test_routes_with_object_ids_have_cross_tenant_cases). |

### V9 Self-contained Tokens

The only self-contained tokens the app accepts are OIDC ID tokens. Sessions and API client tokens
(ADR 0038) are reference tokens checked against hashes in the database.

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V9.1.1 | Signature or MAC verified before using contents | Met | validate_id_token in backend/src/ocricr/api/oidc/tokens.py verifies the JWS with joserfc before reading any claim. backend/tests/api/test_oidc.py covers a tampered or attacker-signed token (signature_invalid). |
| V9.1.2 | Algorithm allowlist, no none, no symmetric/asymmetric mix | Met | ALLOWED_ALGORITHMS is RS256, PS256 and ES256, checked in the header and again by joserfc. alg none, HS256 key confusion and RS512 are refused in test_attack_cases_are_refused_with_a_reason. |
| V9.1.3 | Keys only from pre-configured trusted sources; jku, x5u, jwk not trusted | Met | Keys come only from jwks_uri, found by discovery of the configured issuer over verified HTTPS (provider.py, transport.py). Header jku, x5u and jwk are never used for key selection. There is no explicit test for an embedded jwk header. |
| V9.2.1 | exp and nbf enforced | Met | _check_claims requires exp and iat and checks nbf, with 60 s skew. Attack cases: expired, missing exp, boolean exp, not yet valid, issued in the future. |
| V9.2.2 | Token type and purpose checked | Met | Only the id_token from the authenticated token response is used, and only to prove sign-in. It needs a nonce bound to the transaction. The access token is used only for at_hash and is then discarded. |
| V9.2.3 | Audience validated against allowlist | Met | aud must contain the client ID, and azp must equal it when aud has several values or azp is present. Attack cases: wrong audience, extra audience without azp, azp of another client. |
| V9.2.4 | Issuer adds unique audience when one key serves several audiences | Installation | The app issues no self-contained tokens. The bank IdP must put the client-specific aud in ID tokens; standard OIDC providers do this. |

### V10 OAuth and OIDC

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V10.1.1 | Tokens only reach components that need them (BFF) | Met | Code exchange happens server-side in backend/src/ocricr/api/oidc/flow.py complete(). Tokens are not stored or returned. The browser holds only HttpOnly cookies (ADR 0026; test_sign_in_sets_a_strict_host_only_session_cookie). |
| V10.1.2 | Callback values bound to same user-agent session and transaction | Met | state, nonce and verifier are random (32, 32, 64 bytes) and stored server-side by state hash. The callback needs the browser binding cookie and works once (sessions.py take_login; tests test_a_callback_works_once, test_each_sign_in_gets_fresh_secrets). |
| V10.2.1 | CSRF protection on code flow via PKCE or state | Met | Both: PKCE S256 and state compared in constant time (flow.py). Tests: test_a_sign_in_uses_pkce_state_and_nonce, test_the_state_must_match, test_a_stolen_code_is_useless_without_the_verifier. |
| V10.2.2 | Mix-up defence when several authorization servers are used | N/A | One IdP per installation: there is a single oidc settings block (core/config.py). |
| V10.3.1 | Resource server checks access token audience | N/A | The API is not an OAuth resource server. It accepts sessions and its own API client reference tokens, never OAuth access tokens. |
| V10.3.2 | Resource server authorizes from delegated claims | N/A | No OAuth access tokens are accepted (see V10.3.1). |
| V10.3.3 | Resource server identifies users by non-reassignable claims | N/A | No OAuth access tokens are accepted. The ID-token equivalent is covered in V10.5.2. |
| V10.3.4 | Resource server checks acr, amr, auth_time | N/A | No OAuth access tokens are accepted. The same checks are applied to ID tokens (MFA by acr or amr; auth_time with max_age on re-authentication). |
| V10.4.1 | AS exact-match redirect URI allowlist | Installation | The bank IdP must register exactly the oidc.redirect_uri value. The dev realm (deploy/compose/dev/realm.json) shows one exact URI. |
| V10.4.2 | AS single-use authorization codes | Installation | The bank IdP must enforce it. The app also uses each pending sign-in once and requires PKCE (test_a_code_works_once against the test IdP). |
| V10.4.3 | AS short-lived authorization codes (10 min max) | Installation | The bank IdP must set this. The app independently refuses a sign-in older than 10 minutes (LOGIN_TIMEOUT_SECONDS; test_a_sign_in_expires). |
| V10.4.4 | AS allows only needed grants; no implicit or password | Installation | The app uses only authorization_code. The bank IdP client should allow only the standard flow, as the dev realm does (implicit and direct access grants disabled). |
| V10.4.5 | AS refresh token replay defence for public clients | N/A | The app is a confidential client and uses no refresh tokens. |
| V10.4.6 | AS requires PKCE S256 | Installation | The app always sends S256 and refuses metadata whose listed PKCE methods lack S256 (test_bad_provider_metadata_is_refused). The bank IdP should require PKCE for this client. |
| V10.4.7 | AS mitigations for unauthenticated dynamic client registration | N/A | The app is statically registered and uses no dynamic registration. |
| V10.4.8 | Refresh tokens have absolute expiry | N/A | No refresh tokens are requested, stored or used; flow.py reads only id_token and access_token. |
| V10.4.9 | Refresh and reference access tokens revocable in AS UI | N/A | The app keeps neither refresh nor access tokens. |
| V10.4.10 | Confidential client authenticated on back-channel requests | Installation | The app sends client_secret_basic, with the secret read from a file (transport.py post_form, oidc.client_secret_file). The bank IdP must require client authentication for this client. |
| V10.4.11 | AS assigns only required scopes | Installation | The app requests openid by default (oidc.scopes) plus the groups claim. The bank IdP should grant this client nothing more. |
| V10.5.1 | ID token replay mitigated via nonce | Met | The nonce is compared in constant time with the stored one (tokens.py). Attack cases cover a replayed nonce and a missing nonce; callback replay is refused (test_a_callback_works_once). |
| V10.5.2 | User identified by non-reassignable sub | Met | admin_users is unique on tenant, issuer and sub (admin/tables.py). Re-authentication must have the same issuer and sub (test_reauthentication_needs_a_session_and_the_same_person). |
| V10.5.3 | Reject metadata whose issuer differs from configured issuer | Met | discover() in api/oidc/provider.py requires an exact issuer match. test_bad_provider_metadata_is_refused covers idp_issuer_mismatch. |
| V10.5.4 | ID token aud equals client_id | Met | aud must include client_id, and azp must equal it when there are several audiences (tokens.py). Attack cases cover wrong audience and foreign azp. |
| V10.5.5 | Back-channel logout token checks | N/A | OIDC back-channel logout is not implemented. If it is added (see V7.4.2), this requirement applies. |
| V10.6.1 | OP allows only safe response types; no implicit | Installation | The app sends only response_type=code (flow.py begin). The bank IdP should disable implicit and hybrid flows for this client. |
| V10.6.2 | OP prevents forced-logout DoS (confirmation or id_token_hint) | Installation | The app's end-session URL carries client_id but no id_token_hint, because the ID token is not kept. The bank IdP must ask the user to confirm logout. |
| V10.7.1 | AS ensures user consent per authorization request | Installation | First-party enterprise client. The bank IdP decides the consent policy for its registered internal clients. |
| V10.7.2 | Consent prompt shows clear scope and client information | Installation | Any consent screen belongs to the bank IdP. |
| V10.7.3 | Users can review and revoke consents at the AS | Installation | Consent management belongs to the bank IdP. |

### V11 Cryptography

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V11.1.1 | Documented key management policy and lifecycle (e.g. NIST 800-57) | Partial | ADRs 0009, 0021, 0032 and 0038 document the key hierarchy, sources, DEK and KEK rotation and single pickup of secrets. There is no policy aligned with NIST SP 800-57 covering cryptoperiods, compromise, destruction or backup; the rotation runbook is deferred to Phase 3. |
| V11.1.2 | Maintained cryptographic inventory of keys, algorithms, certificates | Not met | No inventory document exists. The facts are spread across ADRs, code and deploy/compose/init_secrets.py, with no single list of keys, permitted uses or certificates. |
| V11.2.1 | Industry-validated crypto implementations | Met | cryptography (OpenSSL), joserfc, and Python hashlib, hmac, secrets and ssl; nginx with OpenSSL. Recorded in docs/licenses.md. No home-grown primitives. |
| V11.2.2 | Crypto agility: algorithms and keys replaceable, data re-encryptable | Partial | Versioned formats (OCV1, OCE1 magic, webhook v1=), DEK rotation, KEK ring and the KeyEncryptionKey plugin exist. Algorithms are fixed in code, and there is no re-wrap or re-encrypt tool (ADR 0021: Phase 3). |
| V11.2.3 | All primitives at least 128-bit security | Partial | AES-256-GCM, HMAC-SHA256 with 256-bit keys and ECDSA P-256 internal certificates meet it. ID-token RSA keys from the IdP are not size-checked, so 2048-bit RSA (112-bit) is accepted. TLS defaults allow 112-bit too. |
| V11.3.1 | No ECB or weak padding | Met | Only AES-GCM AEAD (core/crypto.py). No RSA encryption anywhere. A grep finds no ECB, CBC, DES or RC4 in backend/src. |
| V11.3.2 | Only approved ciphers and modes such as AES-GCM | Partial | Data at rest uses AES-256-GCM only, and the nginx listener allows only GCM and ChaCha20 suites (deploy/web/nginx.conf). Uvicorn, PostgreSQL and outbound client TLS keep library default cipher lists, which allow TLS 1.2 CBC suites. |
| V11.3.3 | Encrypted data protected against modification (AEAD) | Met | AES-GCM with associated data binding tenant, context, object key and chunk index. Tests in backend/tests/db/test_crypto.py: test_any_flipped_byte_is_detected, test_truncation_reordering_and_extension_are_detected, test_value_cipher_binds_tenant_and_context. |
| V11.4.1 | Only approved hash functions; no MD5 | Met | SHA-256 for HKDF, HMAC, the audit chain (core/audit.py), token hashes and file digests. A grep finds no MD5 or SHA-1 in product code. |
| V11.4.2 | Passwords stored with approved slow KDF | N/A | The app stores no user passwords; users authenticate at the bank IdP. API client and session secrets are 256-bit random values, so SHA-256 is sufficient. |
| V11.4.3 | Integrity hashes collision-resistant, at least 256-bit | Met | SHA-256 full length for the audit chain, the Form Definition digests, export payloads and webhook HMAC. Truncated SHA-256 is used only for non-security identifiers (KEK id, field tag keys). |
| V11.4.4 | Password-derived keys use stretching KDF | N/A | No keys are derived from passwords. The KEK is a random 32-byte file, and HKDF derives subkeys only from random DEKs. |
| V11.5.1 | Non-guessable values from CSPRNG with at least 128 bits | Met | The secrets module and os.urandom are used for session secrets, state, nonce, verifier, API and webhook secrets (256 bits each), DEKs, salts and GCM nonces. UUIDv7 IDs (core/ids.py) are never used as secrets. |
| V11.6.1 | Approved algorithms for key generation and signatures | Met | ECDSA P-256 with SHA-256 for the internal CA (deploy/compose/init_secrets.py), cosign keys (ADR 0010) and AES keys from os.urandom. Signature verification allows RS256, PS256 and ES256; RS256 is kept for IdP compatibility. |

### V12 Secure Communication

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V12.1.1 | Only TLS 1.2 and 1.3 enabled, latest preferred | Met | deploy/web/nginx.conf ssl_protocols TLSv1.2 TLSv1.3; api-tls.conf proxy_ssl_protocols; postgres entrypoint.sh ssl_min_protocol_version TLSv1.2; Python clients set minimum TLS 1.2 (core/db.py, export/webhook.py). deploy/images/smoke_web.py checks the negotiated version. |
| V12.1.2 | Only recommended cipher suites, strongest preferred | Partial | nginx edge limits to ECDHE AEAD suites. PostgreSQL keeps its default ssl_ciphers (includes MEDIUM, 3DES) and the API's uvicorn TLS uses Python defaults (CBC-SHA256 suites); TLS 1.3 is negotiated in practice. |
| V12.1.3 | mTLS client certificates validated before identity use | N/A | No inbound mTLS: users authenticate by OIDC session, machines by bearer tokens (ADR 0026, 0038). Webhook mTLS is outbound only, the receiver validates. |
| V12.2.1 | TLS for all external HTTP, no insecure fallback | Met | nginx listens only on 8443 with ssl, no plain listener; HSTS in security-headers.conf. deploy/compose/stack-test.sh checks plain HTTP on the TLS port is refused. |
| V12.2.2 | External services use publicly trusted certificates | Installation | On-premise app inside the bank network: the bank replaces web.crt and web.key with a certificate from its own trusted CA (deploy/compose/init_secrets.py docstring). |
| V12.3.1 | Encrypted protocols for all inbound and outbound connections | Partial | DB TLS required and refused off in prod (core/db.py, test_tls_cannot_be_disabled_in_production); S3, IdP, webhooks HTTPS only. Gaps: API serves plain HTTP when api.tls_cert_file is unset, even in prod; metrics endpoints are plain HTTP. |
| V12.3.2 | TLS clients validate server certificates | Met | DB verifies cert and host (test_tls_require_verifies_certificate_and_host_name); nginx proxy_ssl_verify on; OIDC CERT_REQUIRED; webhook test_a_certificate_from_another_authority_is_refused; probe test_https_refuses_another_certificate; S3 needs ca_file. |
| V12.3.3 | TLS between internal HTTP services, no fallback | Partial | nginx to API is verified TLS in compose.yaml and api-tls.conf. Code still allows plain HTTP for the API with no production refusal (api/main.py, ApiSettings), and Prometheus endpoints (9464, 9465) are plain HTTP on loopback. |
| V12.3.4 | Internal TLS trusts only specific internal CAs | Met | DB context loads only database.ca_file; nginx proxy_ssl_trusted_certificate is the internal CA; S3 requires ca_file for https; health probe pins the API certificate (core/probe.py, ADR 0033 addendum 18c). |

### V13 Configuration

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V13.1.1 | All communication needs documented, incl. user-supplied destinations | Partial | Flows in docs/plans/phase-1.md 4.1 and docs/security/threat-model.md 1; webhook URLs limited by installation allowlist (ADR 0032). No single inventory with ports and protocols (metrics, S3, log stream, OTLP, shares). |
| V13.2.1 | Backend component communication authenticated, no static shared credentials | Partial | Separate DB login roles with SCRAM over TLS (init-roles.sh, pg_hba.conf). But DB auth uses static passwords, api and worker share one login, and the decoder socket relies on volume access only. |
| V13.2.2 | Backend communications use least-privilege accounts | Met | App role cannot bypass RLS or change schema (check_app_role, test_app_role_cannot_change_schema_or_registry); audit insert and select only (test_the_application_role_can_only_append_and_read); containers drop all capabilities (stack-test.sh). |
| V13.2.3 | No default credentials for service authentication | Met | deploy/compose/init_secrets.py generates random passwords and KEK; development credentials only with --dev; CI database password is a throwaway service container. |
| V13.2.4 | Allowlist of external resources the app may reach | Met | export.webhook_allowed_hosts checked at proposal and delivery (test_hosts_must_be_allowlisted_at_delivery_too); one configured IdP and S3 endpoint; folders confined under watch_root and drop_root; data network internal; decoder has no network. |
| V13.2.5 | Server configured with allowlist for outbound requests | Met | nginx proxies only to the api upstream; app outbound calls limited to configured IdP, S3 endpoint and allowlisted webhook hosts, proxies ignored (export/webhook.py, api/oidc/transport.py, core/config.py). |
| V13.3.1 | Secrets management solution; no secrets in code or builds | Partial | File-mounted secrets read by core/secrets.py (ADR 0009); gitleaks over full history in CI; .dockerignore allowlist. No vault or KMS provider implemented yet, rotation runbook is Phase 3. |
| V13.3.2 | Least-privilege access to secrets | Partial | Each container gets listed secrets only (compose.yaml). But api and worker are given db_migrator_password (schema owner) although only ocricr-admin and migrations use it. |
| V13.4.1 | No source control metadata in deployments | Met | .dockerignore excludes everything but listed sources; images copy only the venv, package and migrations (deploy/images/Dockerfile); nginx root is the built dist only. |
| V13.4.2 | Debug modes disabled in production | Met | Environment defaults to prod (test_defaults_are_production_safe); docs only in dev; strict log mode off in prod; local decoder and plain-HTTP IdP refused in prod (worker/wiring.py, core/config.py). |
| V13.4.3 | No directory listings | Met | nginx has no autoindex (off by default); try_files falls back to index.html and missing assets return 404 (smoke_web.py). |
| V13.4.4 | HTTP TRACE not supported | Met | nginx rejects TRACE natively with 405; the API defines no TRACE route so Starlette answers 405 problem. No explicit test. |
| V13.4.5 | Documentation and monitoring endpoints not exposed | Met | OpenAPI and Swagger only in dev (test_docs_only_when_enabled); metrics bind 127.0.0.1 (ApiSettings, WorkerSettings); readiness gives no detail (test_readiness_reports_a_failing_dependency_without_detail). |

### V14 Data Protection

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V14.1.1 | Sensitive data identified and classified into protection levels | Partial | PiiClass per field (core/schemas/formdef.py, ADR 0006); assets table in threat-model.md 2. Missing: one inventory covering all sensitive data (session secrets, API tokens, webhook secrets, file names) and regulatory mapping (Phase 3). |
| V14.1.2 | Documented protection requirements per protection level | Partial | Encryption (ADR 0021), masking by class (ADR 0027, core/masking.py), logging (ADR 0012) documented. Retention per class not defined (T53 planned), nor access controls for logs. |
| V14.2.1 | Sensitive data only in body or headers, not URLs | Met | Upload file names in X-File-Name header (ADR 0038, api/batch_routes.py); bearer tokens and cookies in headers; nginx access log drops query strings (nginx.conf log_format safe). |
| V14.2.2 | Sensitive data not cached in server components | Met | No proxy cache in nginx; API responses Cache-Control no-store (api/middleware.py); nginx temp paths on tmpfs only; uploads not buffered (proxy_request_buffering off). |
| V14.2.3 | Sensitive data not sent to untrusted parties | Met | No telemetry or exporters by default (ADR 0034); CSP self-only with no third-party assets (security-headers.conf, frontend/src/security/csp.ts); rule 2 in CLAUDE.md. |
| V14.2.4 | Controls implemented per documented protection level | Partial | Envelope encryption (ADR 0021, test_crypto.py), masking and audited reveal (test_document_mode.py), safe logging (test_pii_canary.py). Retention and verifiable purge are not implemented (Phase 3). |
| V14.3.1 | Authenticated data cleared from client after session ends | Partial | No browser storage used. Sign-out removes only the session query from the TanStack cache (frontend/src/auth/session.ts); no Clear-Site-Data header; cached data not cleared on idle expiry. |
| V14.3.2 | Anti-caching headers on sensitive responses | Met | Cache-Control no-store on every API response (api/middleware.py SECURITY_HEADERS, test_health_is_public_and_carries_security_headers); crops, pulls and secrets tested (test_review_api.py, test_pull.py, test_webhooks.py). |
| V14.3.3 | No sensitive data in browser storage | Met | No localStorage, sessionStorage or IndexedDB in frontend/src; session cookie is HttpOnly __Host- (test_sign_in_sets_a_strict_host_only_session_cookie); revealed values only in component state. |

### V15 Secure Coding and Architecture

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V15.1.1 | Documented risk-based remediation time frames for components | Not met | No document defines time frames for fixing vulnerable components or updating libraries. Only a per-exception expiry exists (deploy/compose/postgres/trivyignore.yaml). |
| V15.1.2 | SBOM maintained; components from trusted repositories | Met | CycloneDX SBOM of the Python lock and Syft SBOMs of all images in CI (.github/workflows/ci.yml); locked hashes (uv.lock, pnpm lockfile); digest-pinned images; docs/licenses.md register (ADR 0011, 0031, 0033). |
| V15.1.3 | Resource-demanding functionality and defenses documented | Met | ADR 0022 (file limits, decoder isolation), ADR 0037 (rate limits, 5 s query timeout, page cap), ADR 0038 (upload rate, pending-pages quota); pipeline runs async on the job queue (ADR 0034); threat model T01, T05, T29. |
| V15.2.1 | Components within documented update time frames | Partial | CI fails on known vulnerabilities in locks (OSV-Scanner) and fixable CRITICAL image CVEs (Trivy); Dependabot weekly. Without documented time frames (V15.1.1) compliance cannot be judged; HIGH image findings are not gated. |
| V15.2.2 | Defenses against resource exhaustion implemented | Met | Token-bucket limits (test_rate_limit_per_principal_with_retry_after, test_sign_in_routes_are_rate_limited_per_address); page size cap (test_page_size_is_capped); statement timeout (test_statement_timeout_applied); ingestion/limits.py; decoder memory and PID limits (compose.yaml). |
| V15.2.3 | Production excludes test, sample and dev functionality | Partial | Images built with --no-dev from backend/src only; dev stack separate (dev.yaml); worker refuses dev-only settings in prod. Gap: the API process accepts pipeline.forms_source directory in prod (api/main.py). |
| V15.3.1 | Only required subset of fields returned | Met | Explicit Pydantic response models per route (e.g. review_routes.py DocumentFieldOut, change_routes.py ApiClientOut); masked values by class (core/masking.py); secret hashes never returned (test_the_database_holds_no_usable_secret). |
| V15.3.2 | Backend does not follow redirects to external URLs | Met | Webhooks refuse 3xx (test_redirects_are_never_followed); OIDC transport uses redirect=False and retries=False (api/oidc/transport.py). |
| V15.3.3 | Mass assignment prevented by per-action allowed fields | Met | Request models use extra forbid (batch_routes.py, review_routes.py, supervision_routes.py, change_routes.py); unknown keys rejected (test_validation_errors_keep_location_and_type_only); SQLAlchemy Core with explicit columns (ADR 0020). |
| V15.3.4 | Original client IP taken from trusted proxy data | Met | uvicorn believes X-Forwarded-For only from api.trusted_proxies (nginx's fixed address in compose.yaml) and takes the rightmost untrusted hop; used for rate limits and audit client address (core/audit.py client_scope). No dedicated test. |
| V15.3.5 | Correct types and strict comparisons enforced | Met | mypy strict in CI; typed IDs (core/ids.py, test_typed_ids_round_trip_and_reject_wrong_types); Pydantic validation; constant-time token comparison (admin/api_clients.py, api/auth.py). |
| V15.3.6 | JavaScript written to prevent prototype pollution | Met | No deep merges or parsing of untrusted objects into shared objects in frontend/src; dynamic keys only via computed literals keyed by field names constrained to lowercase snake_case (core/schemas/common.py FieldName). |
| V15.3.7 | Defenses against HTTP parameter pollution | Met | FastAPI binds each parameter to an explicit source (Query, Path, Header, Body) with typed, length-limited declarations; no merged parameter bags (api/*_routes.py). |

### V16 Security Logging and Error Handling

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V16.1.1 | Inventory of logging per layer, format, storage, access, retention | Partial | Formats and content documented in ADR 0012, 0028, 0034 and nginx.conf comments. No inventory stating where each log is stored, who may read it, and how long it is kept. |
| V16.2.1 | Log entries carry when, where, who, what | Partial | Audit events hold actor, targets, outcome, request ID, client address, time (ADR 0028, test_events_carry_request_and_client_but_no_values). App log lines carry UTC time, logger and request ID, but the access line has no actor or tenant. |
| V16.2.2 | Synchronized time sources; UTC or explicit offset | Installation | Code logs UTC (core/log.py JsonFormatter) and audit canonical times in UTC (ADR 0028); nginx time_iso8601 has an offset. The bank must run NTP on hosts. |
| V16.2.3 | Logs go only to documented destinations | Met | App logs only to stderr (core/log.py configure_logging), nginx to stdout and stderr; no trace exporter by default and metrics on loopback (ADR 0034). |
| V16.2.4 | Logs readable and correlatable by the log processor | Partial | App logs are one JSON object per line with request ID. nginx access log is a custom text format without the request ID, so edge and API lines cannot be correlated. |
| V16.2.5 | Sensitive data logged according to protection level | Met | Safe-value logger, exception messages never logged (core/log.py, core/safe.py, test_log.py); end-to-end test_canaries_reach_the_result_and_nothing_else in test_pii_canary.py; DB errors hidden (test_server_error_text_can_echo_values_but_never_reaches_logs). |
| V16.3.1 | All authentication operations logged, success and failure | Partial | OIDC sign-in success, failure with reason, sign-out, expiry and re-auth audited (test_sign_in_sign_out_failures_and_expiry_are_audited). API client bearer token failures produce only a generic 401 access line, with no auth event. |
| V16.3.2 | Failed authorization attempts logged | Partial | 401 and 403 (including csrf_failed) appear only as http.request access lines with route and status, without principal, tenant or a dedicated security event (api/security.py, api/middleware.py). |
| V16.3.3 | Documented security events and bypass attempts logged | Partial | Plan 5.13 events implemented as AuditType (core/audit.py). Validation failures (422), rate limiting (429) and CSRF failures are not logged as security events, only as access lines. |
| V16.3.4 | Unexpected errors and security control failures logged | Met | http.unhandled_error with type and frames (test_unexpected_errors_are_a_bare_500_and_logged_without_message); job.unexpected_error (worker/runner.py); webhook_tls_failed audited as export.delivery_failed (export/deliver.py); auth.idp_unavailable. |
| V16.4.1 | Log encoding prevents log injection | Met | JSON serialization of every record, constant event names (core/log.py, test_event_names_must_be_constants); nginx escapes control characters in access log variables by default. |
| V16.4.2 | Logs protected from unauthorized access and modification | Partial | Audit log append-only with hash chain and anchors (test_an_edited_event_is_detected, test_the_application_role_can_only_append_and_read). Operational log protection depends on the container log driver; not documented. |
| V16.4.3 | Logs sent securely to a separate system | Installation | Log stream with audit anchors to stdout and stderr; the bank forwards it to its SIEM over a secure channel (ADR 0028). Direct SIEM export is Phase 3. |
| V16.5.1 | Generic error message on unexpected or sensitive errors | Met | RFC 9457 problems with constant codes, no input echoed, bare 500 with request ID (api/problems.py, api/middleware.py; test_validation_errors_keep_location_and_type_only, test_malformed_json_is_not_echoed, test_failed_callbacks_say_nothing_about_why). |
| V16.5.2 | Secure operation when external resources fail | Met | Webhook timeouts, retry with backoff and dead-letter (test_a_slow_receiver_times_out, test_statuses_are_retried_or_refused); DB timeout returns 503 query_timeout (api/db.py); IdP outage returns a constant error; readiness 503. |
| V16.5.3 | Fails securely, no fail-open on errors | Met | Every page ends in a result or reasoned exception (test_every_page_ends_in_a_result_or_a_reasoned_exception); audit partitions fail closed (test_partitions_fail_closed_and_can_be_extended); undeclared routes refuse startup (test_the_app_refuses_to_start_with_an_undeclared_route). |

### V17 WebRTC

| ID | Requirement (short) | Status | Evidence / gap |
|---|---|---|---|
| V17.1.1 | TURN service blocks reserved IP ranges | N/A | No WebRTC in the application (no TURN, STUN or RTCPeerConnection in backend, frontend or deploy); Permissions-Policy denies camera and microphone. |
| V17.2.1 | DTLS certificate key managed per key policy | N/A | No WebRTC media server or DTLS in the application. |
| V17.2.2 | Approved DTLS cipher suites and SRTP profile | N/A | No WebRTC media server in the application. |
| V17.2.3 | SRTP authentication checked at media server | N/A | No WebRTC media server in the application. |
| V17.2.4 | Media server survives malformed SRTP packets | N/A | No WebRTC media server in the application. |
| V17.3.1 | Signaling server rate-limits floods | N/A | No WebRTC signaling server in the application. |
| V17.3.2 | Signaling server survives malformed messages | N/A | No WebRTC signaling server in the application. |

## Appendix A: every gap (Partial and Not met)

| ID | Status | Gap |
|---|---|---|
| V2.2.3 | Partial | Cross-field rules run, but only as warnings that the operator confirms (human decision 2026-11-28). Documents with failed rules still reach verified (ADR 0030; `test_cross_field_rules_end_as_warnings`). Hard rules from the bank are deferred to Phase 2. |
| V2.4.1 | Partial | Present: per-principal and per-address rate limits, upload limits, pending-pages quota, page-size cap, 5 s query timeout (ADRs 0037, 0038). Gap: FastAPI parses JSON bodies before authentication runs, and nginx allows 500 MB on every /api/ route. Limits are also per node. |
| V3.4.1 | Partial | `max-age=31536000` is sent for SPA and /api/ (`deploy/web/security-headers.conf`, `deploy/web/nginx.conf`). Missing: includeSubDomains (L2), and HSTS on `/healthz`, `/readyz` and `/nginx-health`. |
| V3.4.3 | Partial | The SPA policy has `script-src 'self'`, `object-src 'none'` and `base-uri 'none'`, and is checked by `frontend/src/security/csp.test.ts` and `deploy/images/smoke_web.py`. The API policy, including the HTML callback page, lacks base-uri 'none' and an explicit object-src. nginx-generated errors carry no CSP. |
| V3.4.4 | Partial | Sent by the SPA locations and the API middleware (test `test_health_is_public_and_carries_security_headers`). Missing on `/nginx-health` and on errors nginx generates in `/api/` (413, 502, 504), which get only HSTS. |
| V3.4.6 | Partial | `frame-ancestors 'none'` on the SPA and on every API response. Missing on `/nginx-health` and on errors nginx generates for `/api/`. |
| V4.1.1 | Partial | API sets explicit types (problem+json, image/png, `text/csv; charset=utf-8` in export/formats.py; Starlette adds charset to the HTML callback). Gaps: nginx default charset_types omits text/css for SPA assets; /nginx-health adds Content-Type on top of default_type. |
| V5.4.1 | Partial | User file names are cleaned, sealed and never returned (test_file_names_are_cleaned). Gap: no file response sets Content-Disposition (pull results in api/export_routes.py, crops and page images in review_routes.py and supervision_routes.py). |
| V5.4.3 | Not met | No antivirus scanning anywhere. Mitigation only: originals are never served back; users get freshly re-encoded PNG pixels from the sandboxed decoder (ADR 0022). |
| V6.1.1 | Partial | ADR 0026 documents per-address limits on sign-in routes; ADR 0038 documents 256-bit API tokens. Missing: a document stating what the IdP must do (brute force, lockout without abuse); failed bearer-token attempts are not rate limited. |
| V6.1.3 | Partial | Session sign-in (ADR 0026), API client tokens (ADR 0038, one credential per request), public probes and sign-in routes (ADR 0037) are documented, but in separate ADRs; no single inventory with strength per pathway, including the installer CLI. |
| V6.8.4 | Partial | acr or amr checked on every sign-in; sensitive actions need fresh auth_time with max_age (test_reauthentication_needs_a_fresh_sign_in). Gap: an initial sign-in without auth_time is treated as authenticated now, instead of as stale. |
| V7.1.2 | Not met | Nothing documents it. Code allows unlimited parallel sessions per user across browsers. A new sign-in replaces only the same browser's session (api/auth.py callback). |
| V7.1.3 | Partial | ADR 0026 documents the IdP, prompt=login with max_age re-auth, and the IdP end-session URL on logout. It does not say how IdP SSO lifetime relates to app sessions, or what happens when the IdP session or account ends. |
| V7.2.4 | Partial | Sign-in creates a new session and revokes the browser's previous one (test_signing_in_again_replaces_the_browsers_old_session). Re-authentication keeps the same session secret and only updates auth_time; test_reauthentication_refreshes_auth_time asserts this. |
| V7.4.2 | Not met | No per-user disable and no OIDC back-channel logout. A user disabled at the IdP keeps app sessions up to 10 h (15 min idle). ADR 0027 promised supervisor session revocation in step 16; it does not exist. |
| V7.4.3 | Not met | Factors live at the IdP, and the app gets no signal when they change. No "sign out other sessions" action exists in the API or UI. |
| V7.4.5 | Not met | No admin route or ocricr-admin command revokes sessions (backend/src/ocricr/admin/cli.py, api routes). Only the user's own logout and the timeouts end sessions. |
| V7.5.2 | Not met | GET /auth/session shows only the current session. There is no list of a user's sessions and no way to revoke others. |
| V7.6.1 | Partial | App lifetimes are enforced and tested. A normal sign-in sends no max_age, so after the 10 h limit the IdP's SSO session may sign the user in silently. The bank IdP must cap SSO lifetime (dev realm.json uses 900 s / 36000 s). |
| V8.2.2 | Partial | Holder checks on tasks and crops (test_skip_and_wrong_crop, test_an_adjudicator_gets_document_mode_for_their_task), pull per client (test_a_client_sees_only_its_own_deliveries). Gap: batch routes check tenant only; any uploader can read, add files to or submit another's batch. |
| V11.1.1 | Partial | ADRs 0009, 0021, 0032 and 0038 document the key hierarchy, sources, DEK and KEK rotation and single pickup of secrets. There is no policy aligned with NIST SP 800-57 covering cryptoperiods, compromise, destruction or backup; the rotation runbook is deferred to Phase 3. |
| V11.1.2 | Not met | No inventory document exists. The facts are spread across ADRs, code and deploy/compose/init_secrets.py, with no single list of keys, permitted uses or certificates. |
| V11.2.2 | Partial | Versioned formats (OCV1, OCE1 magic, webhook v1=), DEK rotation, KEK ring and the KeyEncryptionKey plugin exist. Algorithms are fixed in code, and there is no re-wrap or re-encrypt tool (ADR 0021: Phase 3). |
| V11.2.3 | Partial | AES-256-GCM, HMAC-SHA256 with 256-bit keys and ECDSA P-256 internal certificates meet it. ID-token RSA keys from the IdP are not size-checked, so 2048-bit RSA (112-bit) is accepted. TLS defaults allow 112-bit too. |
| V11.3.2 | Partial | Data at rest uses AES-256-GCM only, and the nginx listener allows only GCM and ChaCha20 suites (deploy/web/nginx.conf). Uvicorn, PostgreSQL and outbound client TLS keep library default cipher lists, which allow TLS 1.2 CBC suites. |
| V12.1.2 | Partial | nginx edge limits to ECDHE AEAD suites. PostgreSQL keeps its default ssl_ciphers (includes MEDIUM, 3DES) and the API's uvicorn TLS uses Python defaults (CBC-SHA256 suites); TLS 1.3 is negotiated in practice. |
| V12.3.1 | Partial | DB TLS required and refused off in prod (core/db.py, test_tls_cannot_be_disabled_in_production); S3, IdP, webhooks HTTPS only. Gaps: API serves plain HTTP when api.tls_cert_file is unset, even in prod; metrics endpoints are plain HTTP. |
| V12.3.3 | Partial | nginx to API is verified TLS in compose.yaml and api-tls.conf. Code still allows plain HTTP for the API with no production refusal (api/main.py, ApiSettings), and Prometheus endpoints (9464, 9465) are plain HTTP on loopback. |
| V13.1.1 | Partial | Flows in docs/plans/phase-1.md 4.1 and docs/security/threat-model.md 1; webhook URLs limited by installation allowlist (ADR 0032). No single inventory with ports and protocols (metrics, S3, log stream, OTLP, shares). |
| V13.2.1 | Partial | Separate DB login roles with SCRAM over TLS (init-roles.sh, pg_hba.conf). But DB auth uses static passwords, api and worker share one login, and the decoder socket relies on volume access only. |
| V13.3.1 | Partial | File-mounted secrets read by core/secrets.py (ADR 0009); gitleaks over full history in CI; .dockerignore allowlist. No vault or KMS provider implemented yet, rotation runbook is Phase 3. |
| V13.3.2 | Partial | Each container gets listed secrets only (compose.yaml). But api and worker are given db_migrator_password (schema owner) although only ocricr-admin and migrations use it. |
| V14.1.1 | Partial | PiiClass per field (core/schemas/formdef.py, ADR 0006); assets table in threat-model.md 2. Missing: one inventory covering all sensitive data (session secrets, API tokens, webhook secrets, file names) and regulatory mapping (Phase 3). |
| V14.1.2 | Partial | Encryption (ADR 0021), masking by class (ADR 0027, core/masking.py), logging (ADR 0012) documented. Retention per class not defined (T53 planned), nor access controls for logs. |
| V14.2.4 | Partial | Envelope encryption (ADR 0021, test_crypto.py), masking and audited reveal (test_document_mode.py), safe logging (test_pii_canary.py). Retention and verifiable purge are not implemented (Phase 3). |
| V14.3.1 | Partial | No browser storage used. Sign-out removes only the session query from the TanStack cache (frontend/src/auth/session.ts); no Clear-Site-Data header; cached data not cleared on idle expiry. |
| V15.1.1 | Not met | No document defines time frames for fixing vulnerable components or updating libraries. Only a per-exception expiry exists (deploy/compose/postgres/trivyignore.yaml). |
| V15.2.1 | Partial | CI fails on known vulnerabilities in locks (OSV-Scanner) and fixable CRITICAL image CVEs (Trivy); Dependabot weekly. Without documented time frames (V15.1.1) compliance cannot be judged; HIGH image findings are not gated. |
| V15.2.3 | Partial | Images built with --no-dev from backend/src only; dev stack separate (dev.yaml); worker refuses dev-only settings in prod. Gap: the API process accepts pipeline.forms_source directory in prod (api/main.py). |
| V16.1.1 | Partial | Formats and content documented in ADR 0012, 0028, 0034 and nginx.conf comments. No inventory stating where each log is stored, who may read it, and how long it is kept. |
| V16.2.1 | Partial | Audit events hold actor, targets, outcome, request ID, client address, time (ADR 0028, test_events_carry_request_and_client_but_no_values). App log lines carry UTC time, logger and request ID, but the access line has no actor or tenant. |
| V16.2.4 | Partial | App logs are one JSON object per line with request ID. nginx access log is a custom text format without the request ID, so edge and API lines cannot be correlated. |
| V16.3.1 | Partial | OIDC sign-in success, failure with reason, sign-out, expiry and re-auth audited (test_sign_in_sign_out_failures_and_expiry_are_audited). API client bearer token failures produce only a generic 401 access line, with no auth event. |
| V16.3.2 | Partial | 401 and 403 (including csrf_failed) appear only as http.request access lines with route and status, without principal, tenant or a dedicated security event (api/security.py, api/middleware.py). |
| V16.3.3 | Partial | Plan 5.13 events implemented as AuditType (core/audit.py). Validation failures (422), rate limiting (429) and CSRF failures are not logged as security events, only as access lines. |
| V16.4.2 | Partial | Audit log append-only with hash chain and anchors (test_an_edited_event_is_detected, test_the_application_role_can_only_append_and_read). Operational log protection depends on the container log driver; not documented. |

## Appendix B: what the installation must provide (Installation)

Items met by the bank's environment or IdP rather than our code. They become the installation
security checklist (Phase 1b staging, Phase 3 installer).

| ID | Requirement | What the bank provides |
|---|---|---|
| V3.5.4 | Separate applications on separate hostnames | The SPA and API are one application on one origin. The bank must give the platform a dedicated hostname, not shared with other bank apps or the IdP. No deployment document says this yet. |
| V6.1.2 | Documented context-specific password deny list | Users have no platform passwords (plan §5.11). The bank documents a deny list (bank, product, system and role names) in its IdP password policy. |
| V6.2.1 | Passwords at least 8 characters | No passwords in the platform; the bank's IdP enforces at least 8 (15 recommended). |
| V6.2.2 | Users can change their password | Password change is offered by the bank's IdP. |
| V6.2.3 | Change requires current and new password | Bank's IdP password change must require the current password. |
| V6.2.4 | New passwords checked against top 3000 list | Bank's IdP must check new passwords against a common-password list. |
| V6.2.5 | No composition rules on passwords | Bank's IdP policy must not impose character-class rules. |
| V6.2.6 | Password fields use type=password | The platform has no password fields (frontend/src); the IdP login page must mask entry. |
| V6.2.7 | Paste and password managers allowed | IdP login page must allow paste and password managers. |
| V6.2.8 | Password verified exactly as entered | IdP must not truncate or case-fold passwords. |
| V6.2.9 | Passwords of 64+ characters permitted | IdP must accept passwords of at least 64 characters. |
| V6.2.10 | No forced periodic password rotation | IdP policy must not force periodic rotation. |
| V6.2.11 | Context-specific deny list enforced | IdP must enforce the bank's documented context-specific deny list. |
| V6.2.12 | New passwords checked against breached passwords | IdP must check passwords against a breached-password set (offline list on premises). |
| V6.3.1 | Brute-force controls implemented as documented | Password brute force happens at the IdP, which must throttle. Platform part done: sign-in routes limited per address (test_sign_in_routes_are_rate_limited_per_address); failed sign-ins logged and audited. |
| V6.4.1 | Initial passwords or activation codes random and short-lived | Platform issues no passwords or activation codes; IdP must handle initial credentials. API client tokens are CSPRNG, picked up once within 24 h (ADR 0038). |
| V6.4.2 | No password hints or secret questions | None in the platform; the IdP must not offer them. |
| V6.4.3 | Password reset does not bypass MFA | Password reset is at the IdP and must not bypass MFA. |
| V6.4.4 | Lost MFA factor needs identity proofing as at enrolment | Bank's IdP and help-desk process must re-proof identity. |
| V6.5.1 | OTPs and lookup secrets usable once | No OTP or lookup secrets in the platform; IdP MFA must enforce single use. |
| V6.5.2 | Low-entropy lookup secrets hashed with salt | IdP concern. Platform's own bearer secrets are 256-bit and stored as SHA-256, which meets the 112-bit rule (admin/api_clients.py, admin/sessions.py). |
| V6.5.3 | OTP seeds and codes from a CSPRNG | IdP must generate MFA secrets with a CSPRNG. |
| V6.5.4 | Lookup and OOB codes at least 20 bits | IdP MFA configuration. |
| V6.5.5 | OOB codes 10 min, TOTP 30 s lifetime | IdP MFA configuration. |
| V6.6.1 | SMS OTP only with validated number, stronger options offered | Bank should prefer TOTP or hardware keys; if SMS is used, numbers validated and risks explained. |
| V6.6.2 | OOB requests bound to the original authentication | IdP MFA must bind codes to the authentication transaction. |
| V6.6.3 | OOB codes protected by rate limiting | IdP MFA must rate limit code attempts. |
| V7.5.1 | Full re-authentication before changing authentication-related account attributes | The app stores no email, phone, MFA or recovery data (admin_users holds only issuer and sub). The bank IdP must require re-authentication for changes to these attributes. |
| V9.2.4 | Issuer adds unique audience when one key serves several audiences | The app issues no self-contained tokens. The bank IdP must put the client-specific aud in ID tokens; standard OIDC providers do this. |
| V10.4.1 | AS exact-match redirect URI allowlist | The bank IdP must register exactly the oidc.redirect_uri value. The dev realm (deploy/compose/dev/realm.json) shows one exact URI. |
| V10.4.2 | AS single-use authorization codes | The bank IdP must enforce it. The app also uses each pending sign-in once and requires PKCE (test_a_code_works_once against the test IdP). |
| V10.4.3 | AS short-lived authorization codes (10 min max) | The bank IdP must set this. The app independently refuses a sign-in older than 10 minutes (LOGIN_TIMEOUT_SECONDS; test_a_sign_in_expires). |
| V10.4.4 | AS allows only needed grants; no implicit or password | The app uses only authorization_code. The bank IdP client should allow only the standard flow, as the dev realm does (implicit and direct access grants disabled). |
| V10.4.6 | AS requires PKCE S256 | The app always sends S256 and refuses metadata whose listed PKCE methods lack S256 (test_bad_provider_metadata_is_refused). The bank IdP should require PKCE for this client. |
| V10.4.10 | Confidential client authenticated on back-channel requests | The app sends client_secret_basic, with the secret read from a file (transport.py post_form, oidc.client_secret_file). The bank IdP must require client authentication for this client. |
| V10.4.11 | AS assigns only required scopes | The app requests openid by default (oidc.scopes) plus the groups claim. The bank IdP should grant this client nothing more. |
| V10.6.1 | OP allows only safe response types; no implicit | The app sends only response_type=code (flow.py begin). The bank IdP should disable implicit and hybrid flows for this client. |
| V10.6.2 | OP prevents forced-logout DoS (confirmation or id_token_hint) | The app's end-session URL carries client_id but no id_token_hint, because the ID token is not kept. The bank IdP must ask the user to confirm logout. |
| V10.7.1 | AS ensures user consent per authorization request | First-party enterprise client. The bank IdP decides the consent policy for its registered internal clients. |
| V10.7.2 | Consent prompt shows clear scope and client information | Any consent screen belongs to the bank IdP. |
| V10.7.3 | Users can review and revoke consents at the AS | Consent management belongs to the bank IdP. |
| V12.2.2 | External services use publicly trusted certificates | On-premise app inside the bank network: the bank replaces web.crt and web.key with a certificate from its own trusted CA (deploy/compose/init_secrets.py docstring). |
| V16.2.2 | Synchronized time sources; UTC or explicit offset | Code logs UTC (core/log.py JsonFormatter) and audit canonical times in UTC (ADR 0028); nginx time_iso8601 has an offset. The bank must run NTP on hosts. |
| V16.4.3 | Logs sent securely to a separate system | Log stream with audit anchors to stdout and stderr; the bank forwards it to its SIEM over a secure channel (ADR 0028). Direct SIEM export is Phase 3. |
