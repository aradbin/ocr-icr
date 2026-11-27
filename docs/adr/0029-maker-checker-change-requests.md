# 0029. Maker-checker change requests

- **Status:** Accepted
- **Date:** 2026-11-27
- **Deciders:** human (Phase 1 plan approval, §5.12); agent
- **Related:** Phase 1 plan §5.11, §5.12; threat model T23 (privilege escalation through role
  changes); ADRs 0026, 0027, 0028, 0037

## Context

Banks require four eyes on configuration that changes what the system does or who may do what:
role mappings, Form Definitions, sources, export destinations, API clients, review policy and,
later, thresholds and model promotion. The plan asks for one generic mechanism:

- a typed payload with a diff;
- maker and reason;
- a different checker who re-authenticates;
- the change applied atomically, versioned and audited;
- stale requests refused.

## Decision

- **`admin_change_requests`** (migration 0014, forced row-level security):
  - kind and status (`pending`, `approved`, `rejected`, `withdrawn`, `stale`);
  - the payload as JSON, the diff computed when proposed, and the fingerprint of the state it was
    based on;
  - the maker and their reason (500 characters at most, never logged);
  - the checker, the decision time and a note.
  - The application role may insert, and update only the decision columns.
  - **The database itself refuses an approved request decided by its maker** (check constraint
    `four_eyes`), as a second line behind the code.
- **Change types implement `ChangeKind`:**
  - a payload model, plus the permissions to propose and to approve;
  - `fingerprint` (a SHA-256 of the state it changes);
  - `validate` (returns the diff, or refuses with a constant code);
  - `apply`.
  - Role mappings are the first type; Form Definitions follow in step 12b, and sources,
    destinations, API clients and review policy with their steps.
- **Flow** (`admin.ChangeRequests`):
  - **Propose:** the change is validated against the current state; its diff and fingerprint are
    stored; it is audited.
  - **Approve:**
    - only by someone other than the maker, with the type's approve permission, and **signed in
      within the last 5 minutes** (`require_recent_auth`, ADR 0026);
    - the request row is locked;
    - if the type's current fingerprint differs from the stored one, the request becomes `stale`
      and is refused (409);
    - otherwise the payload is validated again and **applied in the same transaction** as the
      status change and the audit event.
  - **Reject:** by someone other than the maker, also after a recent sign-in, with a note.
  - **Withdraw:** by the maker only.
  - Every step appends an audit event (`change.proposed`, `.approved`, `.rejected`, `.withdrawn`,
    `.stale`).
- **Routes:**
  - Each type has its own propose, approve, reject and withdraw routes (e.g.
    `POST /api/v1/change-requests/role-mappings/{id}/approve` with `system.admin`). Every route
    declares one permission, and the generated authorization tests check it per role.
  - Listing and reading need `config.read`: config admins, system admins and auditors.
  - IDs of another tenant answer 404, and a test covers every such route.
- **Role mappings** (T23):
  - A request adds and/or removes `(group, role)` pairs. It must change something, can't add what
    exists or remove what doesn't, and **can never leave the tenant without a system admin**, which
    would lock everyone out of further changes.
  - Both proposing and approving need `system.admin`, from two different people.
  - The application role gains insert and delete on `admin_role_mappings`, and the change applier
    is the only code that writes there. The first-install bootstrap (ADR 0027) stays the only other
    path.
- **Machine clients** (API clients, step 13) can never make or decide changes.

## Evidence

`backend/tests/db/test_change_requests.py`, through the API and PostgreSQL:

- propose and approve by someone else; the maker refused; nothing changes before approval;
- a second decision refused;
- the re-authentication window;
- stale detection after another change was applied;
- reject and withdraw rules;
- five invalid proposals, including removing the last system admin;
- permissions (a config admin can't propose, an auditor can read but not decide);
- another tenant's system admin getting 404 on every request route;
- newest-first pagination;
- the database refusing self-approval even when code is bypassed.

The generated authorization tests (ADR 0027) cover the new routes for every role. Their path
pattern was fixed to match `{param}` routes: it had never matched anything before, so the
cross-tenant registry check now really runs.

## Consequences

- A configuration change takes two people. Every installation needs at least two system admins,
  and for Form Definitions two config admins. Installation guidance says so.
- A pending request can go stale and must be proposed again. Concurrent changes to the same
  configuration can't silently overwrite each other.
- Later change types plug in with a `ChangeKind` and four routes, which are reviewed like any route.
