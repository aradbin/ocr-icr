# 0026. Authentication: OpenID Connect sign-in

- **Status:** Accepted (step 10a: library, token validation, code flow). Sessions, CSRF and the
  sign-in routes follow in step 10b as an addendum.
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
- **Keycloak** joins the development Compose stack with step 10b for manual testing. It is never
  part of automated tests.

## Consequences

- We own about 300 lines of security-critical code instead of a library's. They are small, typed
  and covered by the attack suite. JWS and cryptography stay with joserfc and cryptography.
- One new runtime dependency, joserfc (BSD-3-Clause). urllib3 becomes a direct dependency; it was
  already shipped.
- SAML, if the pilot bank's IdP offers only that, is a separate ADR (plan §5.10). Machine clients
  (API ingestion) come with API clients in step 11.
- The `groups` claim (configurable name) is kept for role mapping in step 11; nothing else from the
  ID token is stored.
