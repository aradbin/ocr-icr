# 0027. Authorization: roles, role mappings and masking

- **Status:** Accepted
- **Date:** 2026-11-27
- **Deciders:** human (Phase 1 plan approval, §5.11; masking defaults approved 2026-11-24); agent
- **Related:** Phase 1 plan §2 item 4, §5.9, §5.11, §5.12; threat model T22, T23, T24; ADRs 0026,
  0037

## Context

Routes declare a permission (ADR 0037) and users sign in through the bank's IdP (ADR 0026). This
step decides how a signed-in user gets permissions, how the first administrator comes to exist
before maker-checker (step 12), how masking works, and how authorization is tested so that a new
route can't slip through.

## Decision

### Roles and permissions

- The six roles of plan §5.11 and what each may do are defined **in code**
  (`core.permissions.ROLE_PERMISSIONS`), so they ship with the release and are reviewed with it:

  | Role | Permissions |
  |---|---|
  | operator | `batch.upload`, `task.work` |
  | senior_verifier | operator's, plus `task.adjudicate` |
  | supervisor | `queue.manage`, `exception.handle`, `document.view`, `export.request`, `session.revoke` |
  | config_admin | `config.read`, `config.propose`, `config.approve` |
  | system_admin | `system.admin`, `config.read`, `session.revoke` |
  | auditor | `audit.read`, `config.read` |

- **No document content for system admins and auditors** (plan §5.11) is an invariant:
  `CONTENT_PERMISSIONS` lists every permission that reaches images, crops or values, and a test
  fails if either role ever gets one.
- "Never approve your own proposal" is enforced on each change request (step 12), not by splitting
  roles.
- Upload "if enabled for the tenant" is a tenant setting checked by the upload route (step 16).

### Which users hold which role: IdP group mappings

- **Table:** `admin_role_mappings` (migration 0011) holds `(tenant, IdP group, role)`, with forced
  row-level security.
- **Lookup on every request:** the session authenticator resolves roles from the IdP groups in the
  session on every request (one indexed query), so a changed mapping takes effect at the next
  request, not the next sign-in.
  - The groups themselves come from the ID token at sign-in. A user removed from a group at the
    IdP therefore keeps it until they sign in again, at most 10 hours later (the absolute timeout).
- **The application database role can only read mappings.** Changes go through maker-checker
  (step 12, threat T23), which will receive the write grant together with its audited change flow.
- **First install:** `ocricr-admin roles bootstrap --tenant ... --map GROUP=ROLE` writes the first
  mappings of a tenant.
  - It connects as the migration role, like `make migrate`: an installer's action.
  - It is refused if the tenant has any mapping already, and refused unless at least one group gets
    `system_admin`, so someone can propose the next change.
  - The bootstrap is recorded in the audit log (ADR 0028).
- `ocricr-admin` is the administration command for installers. It starts here and gains
  `audit verify` (11b) and the Form Definition tool (step 12).

### Masking (`core.masking`)

- **Masked classes:** values of `government_id`, `financial` and `contact` fields show only their
  **last 3 characters** in lists, search results and document views, for every role. A reveal is
  explicit and audited (review routes, step 15).
- **Short values:** 3 characters or fewer are masked entirely.
- **Grapheme clusters:** characters are counted as clusters (a base character with its combining
  marks, joiners and virama conjuncts), so a Bangla letter is never split from its sign (BUILD_PLAN
  §4.3). The masked length shows how long the value is, which is acceptable for fixed-format IDs.

### Authorization tests (T22)

- **Generated tests** (`backend/tests/api/test_authorization.py`) list every route from the app
  itself and call each with each role. Each call must give:
  - 403 when the role lacks the declared permission, before any validation runs;
  - never 401 or 403 when it has it;
  - 401 without a principal.

  A new route is covered the moment it exists.
- **Cross-tenant cases:** routes with object IDs in their path must register a case that creates
  such an object in another tenant (`CROSS_TENANT_CASES`), or the suite fails. Row-level security
  and tenant-keyed storage make those requests find nothing; the cases prove it per route.
- **Self-test:** until feature routes with permissions exist, a sample route proves the generated
  check refuses the five roles without `audit.read`.

## Consequences

- One small query per request for roles. It is indexed by the primary key, and it could be cached
  per session for a short time if the request benchmarks ask for it.
- Removing a mapping cuts access at once. Removing a person from a group at the IdP takes effect
  at their next sign-in, at most 10 hours later. Banks that need it faster end the person's
  sessions: a supervisor or system admin action (`session.revoke`), built in step 20c (ADR 0026
  addendum).
- Roles are not configurable per bank. A bank needing a different split asks for a code change,
  which is reviewed like any other. This is deliberate: a role table editable at runtime would be
  another privilege-escalation path (T23).
