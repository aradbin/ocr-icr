# 0031. Frontend stack and i18n

- **Status:** Accepted
- **Date:** 2026-11-28
- **Deciders:** human (Phase 1 plan approval, §5.14; Biome, happy-dom and an in-house type
  generator chosen 2026-11-28 instead of approving BlueOak-1.0.0 and Python-2.0); agent
- **Related:** BUILD_PLAN §2.2 (React + TypeScript, strings externalized from day one); Phase 1
  plan §5.9, §5.10, §5.14, step 14; threat model T20, T27; ADRs 0011, 0013, 0026, 0027, 0037

## Context

Step 14 lays the ground for every screen: verification (step 15), upload and supervision (16),
admin and audit. The plan fixes these:

- React 19.3 and TypeScript 7.0;
- Vite 8, pnpm, and Node 26 LTS at build time only;
- TanStack Query and React Router;
- a client generated from the checked-in OpenAPI document;
- Vitest and Testing Library;
- a strict CSP (`script-src 'self'`, no inline scripts or styles, `frame-ancestors 'none'`);
- no third-party assets at runtime;
- every string in catalogs from the first screen.

Two things were left open:

- **i18n:** react-i18next versus react-intl, decided by Bangla plurals and numbers.
- **The lint, test and type-generation tools:** the plan named ESLint, jsdom and
  openapi-typescript.

## Options and evidence

### i18n (`scripts/spikes/i18n/compare.test.tsx`)

The same message was rendered in English and Bangla through both libraries: a count with plural
forms, a large number and a date.

- **Output:** identical in both, and correct for Bangla. Both use the browser's `Intl`:
  - Bengali digits: `১২,৩৪,৫৬৭`, with lakh grouping;
  - CLDR plural categories `one` and `other` for `bn`;
  - Bengali dates.
- **Size** (minified, gzip; React alone 67.6 KB):

  | Library | Added |
  |---|---|
  | **react-intl** | **+13.9 KB** |
  | react-i18next | +17.5 KB |

- **Message format:**
  - react-intl uses ICU MessageFormat, the standard that translation tools (Weblate, Crowdin and
    others) read. A whole sentence, with its plural, number and date, stays one message, which a
    Bangla translator can reorder freely.
  - i18next splits plurals into suffixed keys (`_one`, `_other`). It has typed keys through
    declaration merging.

**Decision: react-intl** (BSD-3-Clause; its formatjs dependencies are MIT). Typed keys are matched
another way: `MessageId` is derived from the English catalog, so an unknown ID fails `tsc`.

### Tools: licence findings

Installing the plan's toolchain (ESLint, typescript-eslint, jsdom, openapi-typescript) added about
260 packages. Five of them are under licences that aren't on the allowlist:

- **BlueOak-1.0.0:** lru-cache, minimatch and @isaacs/nonrecursive-glob-match, from ESLint,
  typescript-eslint and jsdom;
- **Python-2.0:** argparse, from js-yaml, which both openapi-typescript and @hey-api/openapi-ts use
  to read YAML.

Asked to approve them, the human asked for Biome to be evaluated instead. The evidence:

- **Biome 2.6** (MIT OR Apache-2.0, one native binary, no JavaScript dependencies) replaces ESLint,
  typescript-eslint, the React hooks plugin and a formatter.
  - With TypeScript 7 and React it lints and formats the code.
  - It caught a planted missing hook dependency (`useExhaustiveDependencies`).
  - What it lacks are typescript-eslint's type-aware rules.
- **happy-dom** (MIT) replaces jsdom as the test DOM.
  - Component tests with Testing Library pass on it.
  - Full browser behaviour is tested in Chromium with Playwright (step 19).
- **TypeScript 7** has no classic compiler API, which typescript-eslint and openapi-typescript
  call. Keeping them would have meant installing TypeScript 6.0 beside 7 for those tools.

The human chose Biome, happy-dom and **an in-house type generator**. The toolchain is now **84 npm
packages, 18 of them shipped**. Every licence is on the allowlist, except lightningcss (MPL-2.0):
Vite's CSS minifier, a build tool used unmodified (ADR 0013).

## Decision

### Stack (`frontend/`)

- **Runtime packages (shipped):**
  - React 19.3;
  - React Router 8;
  - TanStack Query 5;
  - react-intl 12;
  - openapi-fetch 0.17.
- **Build and development tools:**
  - Vite 8 (Rolldown);
  - TypeScript 7.0 (`tsc` for type checking only);
  - Biome;
  - Vitest 5 with happy-dom and Testing Library.
- **Node.js 26.13.1 LTS and pnpm 12.20.0** come from `scripts/install-node.sh`, which pins and
  checksum-verifies them into `.tools/node`, as for the CI scanners.
  - pnpm is installed from its native package `@pnpm/exe.linux-x64`. The `pnpm` package itself is
    a wrapper that downloads that binary on first use, unverified, which a test install showed.

### Supply chain (`pnpm-workspace.yaml`)

- **Minimum release age:** only versions published at least 14 days earlier are resolved
  (`minimumReleaseAge`). Dependabot's npm updates use the same 14-day cooldown.
- **No install scripts** for any dependency (`onlyBuiltDependencies: []`, `strictDepBuilds`).
- **Pinning:** exact versions in `package.json`. The lockfile pins every transitive version with
  its integrity hash, and CI installs with `--frozen-lockfile`.
- **No implicit peers:** optional peers are not installed implicitly (`autoInstallPeers: false`).
  This is what keeps jsdom out.

### API types (`tools/ci/export_api_types.py`)

- **Output:** it writes `frontend/src/api/schema.ts` from `docs/api/openapi.v1.json`, in the shape
  openapi-fetch expects (`paths`, `components`, `operations`).
- **Coverage:** exactly the OpenAPI 3.1 and JSON Schema features our API uses:
  - `$ref`, `anyOf`, `enum`, `const`;
  - objects, arrays and nullable types;
  - binary bodies;
  - path, query and header parameters.
- **Refusals:** anything else (`oneOf`, `allOf`, `not`, discriminators, tuples, external
  references, shared components) is refused, naming the place it was found, so a new construct is
  handled deliberately, not typed wrongly.
- **Checks:** `make api-types` writes it. CI checks it is current, after `make openapi`, like the
  OpenAPI document itself, and TypeScript 7 type-checks it with the app.

### App skeleton

- **Session:** `GET /api/v1/auth/session` decides between the sign-in page and the app.
  - Signing in is a full-page navigation to `/api/v1/auth/login`; the backend runs the OIDC flow
    (ADR 0026), and tokens never reach the browser.
  - A session that ends (a 401 after it existed) shows "Your session has ended".
- **API client:** openapi-fetch, same-origin only. A middleware adds `X-CSRF-Token` from the
  session to POST, PUT, PATCH and DELETE requests, never to GET.
- **Signing out:** `POST /auth/logout`, then the IdP's logout page if the backend returns one, and
  only if it is an `https` URL; otherwise the app's signed-out page.
- **Navigation:** filtered by the session's permissions. Pages of later steps are placeholders. The
  server still checks every request.
- **Errors** show the request ID as a reference, never server text or input values (no PII on
  screen by accident).
- **i18n:** every string is in `src/i18n/en.json`, used through `Text` and `useText`. Tests check
  that:
  - every message is valid ICU MessageFormat;
  - every catalog has the same IDs;
  - no message is unused, so there are no dead strings to translate.
- **CSP** (`src/security/csp.ts`):

  ```
  default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; font-src 'self';
  connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self';
  frame-ancestors 'none'; object-src 'none'; upgrade-insecure-requests
  ```

  - `vite preview` sends it; nginx will send the same in step 18.
  - Tests forbid `style={…}` and `dangerouslySetInnerHTML` in components.
  - `scripts/check-dist.mjs` fails the build on inline scripts, styles or event handlers, `data:`
    or third-party URLs, or missing assets in `dist/`. It was proven against a planted inline
    script, style attribute and CDN image.
  - Fonts: system fonts for English. An OFL Bangla font is bundled with the Bangla UI.

### Licences and CI

- **npm licence gate:** `tools/ci/check_frontend_licenses.py` applies the Python gate's policy to
  every npm package in `pnpm licenses list`. The shipped closure is `--prod`, and weak copyleft
  passes only outside it. Every package has a row in `docs/licenses.md`.
- **CI job "Frontend":** install from the lockfile, `biome ci`, `tsc`, Vitest, the build and its
  CSP check, and the licence gate.
- **Security job:** OSV-Scanner now also scans `frontend/pnpm-lock.yaml`.
- **`make frontend`** runs the same checks locally.

## Evidence

- `frontend/src/**/*.test.ts(x)`: 13 tests.
  - **Signing in:** the sign-in page without a session; the menu for an operator and for an
    auditor; a server error showing only its reference; an ended session; an unknown page.
  - **Signing out:** the CSRF token on the POST and not on the GET; the IdP's logout page; a
    `javascript:` logout URL refused.
  - **Catalogs:** the three checks above.
  - **CSP:** the policy contents; no inline styles or raw HTML in components.
- `tools/ci/tests/test_export_api_types.py` (35 tests): every construct, every refusal, the
  operation shape, and the committed file being current.
- `tools/ci/tests/test_check_frontend_licenses.py`:
  - allowlisted packages pass, and so does dev-only MPL;
  - MPL in shipped code fails;
  - BlueOak-1.0.0 fails;
  - unregistered packages fail.
- **Real browser:** the production build was served by `vite preview` with the CSP header and
  loaded in Chromium (Playwright), with the API stubbed.
  - Zero CSP violations: the `securitypolicyviolation` events and console were watched.
  - The stylesheet applied, the menu was filtered for a supervisor, and client-side navigation
    and sign-out worked.
  - The end-to-end suite with Playwright follows in step 19.
- **Size:** the production bundle is 127 KB gzip (JavaScript), 0.7 KB CSS.

## Consequences

- **Lint:** no type-aware lint rules (floating promises and the like). TypeScript's strict mode,
  `noUncheckedIndexedAccess` and tests carry that weight. Revisit when Biome's type inference
  covers them, or when typescript-eslint supports TypeScript 7 without new licences.
- **The type generator is ours to maintain.** Its refusals make any new OpenAPI construct a
  conscious change, and its tests are the specification.
- **Bangla UI:** a Bangla catalog (`bn.json`) and font plug in without code changes. The catalog
  tests already require every locale to have every ID.
- **CI:** the job list grows to six checks. Merges wait for all of them.

## Addendum: the end-to-end test in a browser (step 19d-2, 2026-11-29)

### Decision

- **Playwright 1.65.1** (`@playwright/test`, Apache-2.0; the plan's choice):
  - pinned and resolved under the 14-day rule;
  - no install scripts;
  - three packages in the register, plus the Chromium build CI downloads (dev only).
- **The test:** `frontend/e2e/aof.spec.ts`, against the development stack with the
  `e2e.yaml` observer, started by `deploy/compose/e2e-test.sh`.
- **Type-checking:** the e2e code is checked with `tsconfig.e2e.json` (Node types), in
  `pnpm run typecheck` and `check`. Vitest still runs only `src/`.
- **Field mode carries `data-field`,** the field's name (form metadata, never a value), so a test
  can tell fields apart. Two labels repeat on the demo form, so a label alone could not.
- **Scripted keying keeps a person's pace** (700 ms between fields). At full speed it exceeded the
  API's per-user rate limit (T29) and got 429s. The limit is a security control and stays as it
  is. The test, like a person, presses Enter again on "This could not be saved".
- **The observer** (`deploy/compose/dev/e2e_observer.py`) receives the webhook over TLS and serves
  the e2e drop folders read-only. It runs only in the development stack.

### Evidence

`deploy/compose/e2e-test.sh` passed here in 1.1 minutes:

- Keycloak sign-in for six synthetic users.
- **Configuration:** two config admins approve a JSON file drop, a CSV file drop and a webhook
  (maker-checker), and the maker picks up the webhook secret.
- **Upload:**
  - the AOF (duplex, stamped) is read as 4 pages;
  - the bitonal scan is decoded, then refused by QA;
  - the corrupt file is refused.
- **Keying:** operator1 keys every field from the keyboard, and operator2 keys the second blind
  keys with one NID wrong.
- **Adjudication:** senior1 adjudicates exactly that field, choosing the right key.
- **Exports:**
  - the webhook arrives, and its HMAC-SHA256 signature verifies with the picked-up secret;
  - its idempotency key equals the delivery ID;
  - its result carries the adjudicated NID;
  - the JSON and CSV files land in their drop folders.
- **Supervision:** supervisor1 sees the refused page ("Scanned in black and white only") and the
  refused file ("The file could not be read").
- **Afterwards:**
  - no 429 and no 5xx in the API log;
  - no worker errors;
  - the document is `exported`, with three deliveries `delivered`.

## Addendum: the Bangla screens (demo plan item 7, 2026-12-29)

- **Catalogue:** `src/i18n/bn.json`. A message missing from it fails the type check. Tests check that
  each translation shows the same values and covers the same `select` cases as English, and is in
  Bangla. The project owner checked the wording on 2026-12-29; texts added later need their own check (those up to PR 138: 2026-12-30).
- **Switch:** a menu in the top bar and on the signed-out pages, each language named in itself. English is the
  default. The choice is kept in `localStorage` (`ocricr.locale`), because signing in leaves the page;
  it is a language code, never content.
- **Digits:** Bengali digits for counts, dates, times and page numbers. Field values, IDs and keyboard
  keys stay as they are typed: `৪` and `৭` look like `8` and `9`, so form data is never converted.
- **Font:** Noto Sans Bengali (OFL-1.1), bundled as one variable WOFF2 (244 KB) and limited by
  `unicode-range` to Bengali characters, so Latin text and digits keep the Latin font (Geist since ADR 0046).
- **Field and option labels** come from the Form Definition: every screen shows `label.bn` where the form
  has one, else the English label (`useLabel`). The demo form has both.
