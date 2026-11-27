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

## Addendum (step 12b): the Form Definition registry

- **`admin_form_definitions`** (migration 0015, forced row-level security), keyed by tenant, form
  ID and version:
  - holds the YAML, its SHA-256 and the template objects;
  - status is `draft`, `published` or `retired`. The plan's `pending_approval` is the pending
    `form_publish` change request, not a second copy of that state.
  - **A trigger makes the content immutable** (YAML, hash, templates, keys), lets status move only
    draft → published → retired, and allows deleting drafts only. A published version can never
    change underneath the documents pinned to it; this is tested against a superuser.
- **Bundles:** a Form Definition travels as its YAML plus each page's PNG template, tied together
  by the SHA-256 the YAML records for each template.
  - `check_bundle` validates a bundle **without decoding any image**: schema and model checks,
    the exact set of templates, hashes, PNG signature, 15 MB per template, and a 60 MB upload cap
    read before parsing.
  - Malformed YAML is a 422, not a 500, which a test caught.
- **Engineer tool:**
  - `ocricr-admin formdef validate DIR` runs offline. It also loads the form the way the pipeline
    will, so a broken template fails on the engineer's machine, not in a worker after approval.
  - `formdef bundle DIR --out FILE` writes the upload.
  - `formdef preview` comes with step 12c.
- **Upload:** `POST /api/v1/forms` (`config.propose`) stores the draft **and** opens its
  `form_publish` request in one transaction, so the maker is an authenticated person.
  - Templates are encrypted objects addressed by their hash.
  - A new upload of the same version replaces the draft. A pending request for the earlier draft
    then goes stale, because the request names the exact draft hash and the form's fingerprint
    changed.
  - A version that is published or retired can't be uploaded again (409).
- **Change types:** `form_publish` and `form_retire`, proposed with `config.propose` and decided
  with `config.approve`, by two different config admins.
  - Their fingerprint covers every version of that form, so changes to other forms don't make them
    stale.
  - The `ChangeKind.fingerprint` hook now receives the payload.
- **Templates are trusted configuration, scans are not.**
  - The API never decodes an uploaded template.
  - A template is decoded only after a second person approved it, when the catalog loads published
    forms (step 12c).
  - Scanned documents keep going through the sandboxed decoder (ADR 0022). A malicious template
    would need two colluding config admins.
- **Decide routes come from one factory** (`decision_routes`). Its permission is declared in the
  decorator. As a typed parameter, it was evaluated against module globals, where the factory's
  arguments don't exist, and was silently dropped. **The startup check refused to start the app**
  (ADR 0037), so those routes never ran unprotected.

Tests:

- `backend/tests/admin/test_bundles.py`: the bundle checks and the CLI.
- `backend/tests/db/test_forms.py`:
  - upload, publish and retire;
  - stale requests after a new draft;
  - no re-upload of a published version;
  - four eyes;
  - bad uploads, the size cap, and nothing stored on failure;
  - immutability against a superuser;
  - verified packages for the catalog;
  - every form route from another tenant.

## Addendum (step 12c): the pipeline reads each tenant's registry

- **Per-tenant catalog:** `FormCatalog` takes the tenant.
  - `forms(tenant)` gives the **published** versions, which identification matches against.
  - `form(tenant, id, version)` also gives **retired** versions, so documents already pinned to a
    version finish with it.
  - Assembly takes the required pages from each identified page's own version. A version retired
    in between no longer makes a document look complete.
- **`RegistryFormCatalog`** (in `pipeline`) reads through a `FormSource` protocol that `admin`
  implements (`FormRegistrySource`), and the worker wiring connects them, so neither module imports
  the other's internals.
  - It caches per tenant and checks a cheap revision (a hash of versions, statuses and definition
    hashes) at most every `pipeline.forms_refresh_seconds` (30 s by default).
  - It reloads, decoding the templates, only when the revision changed, so an approved form is
    picked up without restarting workers.
  - Template bytes are checked against their recorded hashes on every load.
- **Settings:** `pipeline.forms_source` is `registry` by default. `directory` (one folder of forms
  for every tenant) is for development and tests, and is refused in production.
- **`ocricr-admin formdef preview DIR --out preview.html [--scan PAGE=FILE ...]`** draws every
  field region, character box, radio option and anchor, with field names, on each template.
  - It also draws them on sample scans after registration, with the method and agreement in the
    caption, so misplaced boxes show up before a form is submitted.
  - Sample scans are untrusted files and go through the sandboxed decoder (ADR 0022).
  - The output is one self-contained HTML file without scripts.

Tests:

- `test_catalog.py`: published versus retired, the refresh window, reloading only on a new
  revision, per-tenant caches, template integrity.
- `test_preview.py` and the CLI test: a preview with a registered sample scan; a non-image scan
  refused.
- `test_page_stages.py`: a form published in one tenant's registry lets that tenant's document
  reach `extracted`, while another tenant's identical upload goes to review as `form_unknown`.
