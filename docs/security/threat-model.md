# Threat model (STRIDE)

| | |
|---|---|
| **Status** | **Approved v1.1** by the human on 2026-11-29 (Phase 1 plan §9, step 20). v1.0 was approved on 2026-11-24 (BUILD_PLAN §5.3 Phase 0 gate). Changes need approval again. |
| **Date** | 2026-11-29 (v1.1); 2026-11-24 (v1.0) |
| **v1.2 changes** | Proposed 2026-12-29 with the NID card barcode (`docs/plans/nid-cards.md`, step 4): new threat T19; and with card values offered in review (step 5): new threat T20. Each is approved when its pull request is merged by the human. |
| **v1.1 changes** | Statuses of the threats Phase 1 addressed, each with its tests; new threats for the Phase 1 components (decoder container and socket, watched folders, sessions, manual alignment, webhooks and the pull API, the stack's internal network, metrics, base images, the development stack); residual risks from the ASVS review (`docs/security/asvs-l2.md`). |
| **Covers** | The target architecture of BUILD_PLAN §4 for the MVP (Phases 0–3, Tier S and M), the labeling environment, and the development and release supply chain. |
| **Next review** | Before Phase 1 starts, then at every phase gate, and whenever a component, deployment tier, document type or model type is added (BUILD_PLAN §5.3). |
| **Method** | Data-flow diagram with trust boundaries → STRIDE per element → mitigation, owning phase and status. |

**Status values:** **Done** (implemented and tested in this repository), **Partial**, **Planned**
(owning phase named), **Decision** (needs a human or bank decision).

## 1. System and data flows

```mermaid
flowchart LR
  subgraph BANK["Bank network (TB1)"]
    SC[Scanner / operator PC] -->|files| IN
    IDP[(Bank IdP<br/>OIDC/SAML + MFA)]
    CBS[(Core banking /<br/>onboarding system)]
    SIEM[(Bank SIEM)]
    KMS[(Bank HSM / KMS)]
    subgraph PLAT["OCR/ICR platform"]
      IN[Intake: upload UI, API,<br/>watched folder]
      subgraph SB["Decoder sandbox (TB2): no network, low privilege"]
        DEC[File safety checks<br/>and image decoding]
      end
      API[API + web app<br/>review, admin, reports]
      Q[(Job queue)]
      W[Pipeline workers<br/>+ model inference]
      DB[(PostgreSQL:<br/>results, config, audit)]
      OS[(Object storage:<br/>originals, pages, crops)]
      EXP[Exporters]
      AUD[Audit log<br/>hash-chained]
    end
    U[Operators, verifiers,<br/>supervisors, admins, auditors] -->|HTTPS + SSO| API
    API --> IDP
    IN --> DEC --> OS
    IN --> Q --> W
    W --> OS
    W --> DB
    API --> DB
    API --> OS
    EXP -->|TB3| CBS
    AUD --> SIEM
    W -.->|keys| KMS
  end
  subgraph VENDOR["Vendor side (TB5)"]
    CI[GitHub repo + CI] --> REL[Signed release bundle:<br/>images, models, SBOM]
    SUP[Support engineers]
  end
  REL -->|offline install / update| PLAT
  PLAT -->|PII-scrubbed diagnostic bundle,<br/>reviewed by the bank| SUP
  subgraph LAB["Controlled labeling environment (TB6)"]
    LT[Labeling tool:<br/>field crops only]
    GS[(Golden set,<br/>labels)]
  end
  OS -.->|pseudonymized crops,<br/>approved transfer| LT
```

**Trust boundaries**

| ID | Boundary | What crosses it |
|---|---|---|
| TB1 | Bank network ↔ platform | User sessions, uploads, API calls |
| TB2 | Untrusted file content ↔ everything else | Scanned files (attacker-controlled bytes) |
| TB3 | Platform ↔ core banking / onboarding | Exported values (PII) |
| TB4 | Between roles inside the app | Operator vs supervisor vs admin vs auditor; tenant vs tenant |
| TB5 | Vendor ↔ bank | Release bundles in; diagnostic bundles out; support sessions |
| TB6 | Production ↔ labeling environment | Field crops and labels |
| TB7 | Developer and CI ↔ release artifacts | Source, dependencies, models, build outputs |

## 2. Assets

| Asset | Classification | Main concern |
|---|---|---|
| Original scans and page images | Personal, government ID, financial, **biometric** (photo, signature) | Confidentiality, integrity (evidence) |
| Extracted and verified values | Personal, government ID, financial, contact | Confidentiality, **integrity** (wrong NID or amount = financial harm) |
| Review history, audit log | Accountability records | Integrity, non-repudiation |
| Form Definitions, accuracy targets, thresholds, routing policies | Configuration | **Integrity**: a lowered threshold silently auto-accepts wrong values |
| Model artifacts | Software | Integrity (poisoned or swapped model), availability |
| Training data, labels, golden set | Personal (derived) | Confidentiality, integrity (poisoned labels), lineage for deletion |
| Credentials, keys, tokens | Secrets | Confidentiality |
| Backups | All of the above | Confidentiality, availability |

Classification per field comes from the Form Definition's `pii` class (ADR 0006): `none`, `personal`,
`contact`, `government_id`, `financial`, `biometric`.

## 3. Threat agents

| Agent | Motivation and capability |
|---|---|
| **A1 Malicious document submitter** | Crafts a file (image or PDF) to crash, exhaust or exploit the decoder; or a form designed to be misread |
| **A2 Malicious insider (operator or verifier)** | Alters values (e.g. account or NID numbers) for fraud; mass-views or exfiltrates PII |
| **A3 Curious insider** | Looks up people they know |
| **A4 Privileged insider (admin)** | Changes thresholds, roles or routing to hide fraud; disables audit |
| **A5 Attacker on the bank network** | Phishing, stolen sessions, API abuse, lateral movement |
| **A6 Supply-chain attacker** | Malicious dependency, compromised CI, tampered model or release bundle |
| **A7 Vendor staff (us)** | Over-broad access during support; data taken off-premise |
| **A8 Annotator** | Sees more data than needed; copies it; labels maliciously |

## 4. Threats and mitigations

### 4.1 Intake and file decoding (TB2)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T01 | D | Decompression bomb or huge page dimensions exhaust memory or disk | Limits on file size, page count and pixel dimensions checked **before** full decoding; decoder memory and time limits, in an isolated decoder container with a fresh limited process per file; fuzzed. Tests: `test_limits_checked_before_decoding`, `test_hard_caps`, `test_memory_limit_rejects_instead_of_crashing`, `test_slow_decoding_times_out_and_the_child_is_killed` (`backend/tests/ingestion/test_decoding.py`); fuzzing in CI (`scripts/fuzz-decoder.sh`) | 1 | **Done** (ADR 0022) |
| T02 | E | Malformed image or PDF exploits a parser bug (code execution) | Decode in an isolated, unprivileged decoder container (UID 65532, read-only root, all capabilities dropped, **no network**: `deploy/compose/compose.yaml`, checked by `deploy/compose/stack-test.sh` and `deploy/images/smoke.sh`); patched libraries (Dependabot, OSV-Scanner, Trivy on every image); file type by content; atheris fuzzing of the intake path in CI (`test_hostile_files_end_as_pages_or_a_reason`). Known malware is refused before decoding by ClamAV in its own container without a network (ADR 0041; `test_every_upload_is_scanned_before_decoding_and_malware_is_refused`). A parser bug inside the decoder is contained, not prevented | 1 | Partial (residual: parser zero-days, §5 item 4) |
| T03 | E, I | PDF active content (JavaScript, launch actions, external references fetch URLs: SSRF) | Rasterize only with pypdfium2 (ADR 0023; PyMuPDF and Ghostscript excluded on licence): no scripts run, no actions or links followed, and the decoder has no network to fetch from (`test_pdf_actions_and_links_are_never_followed`) | 1 | **Done** (ADRs 0022, 0023) |
| T04 | T | File type spoofing (extension ≠ content) | Type decided by magic bytes only, extensions ignored; allowlist PNG, JPEG, TIFF, PDF (`ingestion/sniff.py`, `test_type_is_decided_by_content`); every page re-encoded to PNG before anything else reads it (`test_reencoding_drops_trailing_payloads`) | 1 | **Done** (ADR 0022) |
| T05 | D | Upload flooding or watched-folder abuse fills storage or queue | Upload rate limits per user and API client, pending-pages quota per tenant and per watched-folder source (`test_pending_pages_quota`, `test_pickup_pauses_at_the_pending_pages_quota`; ADRs 0038, 0039); storage alerts not yet scheduled | 1 | Partial |
| T06 | I | Upload file names carry PII into keys, paths or logs | Object keys built only from IDs (`ObjectKey` validation); file names never logged; upload names sent through the API travel in a header, never the URL, and are stored only sealed (ADR 0038) | 0 | **Done** (ADRs 0012, 0038) |
| T07 | T | Path traversal through file names or keys | Key segment validation rejects `..`, absolute and empty segments | 0 | **Done** (ADR 0012) |
| T08 | T, E | A compromised decoder returns crafted output to the worker (new in v1.1) | The decoder answers only over a Unix socket on a shared volume, group-only (`test_service_socket_is_group_only`); the worker trusts only PNG pages within the hard caps it re-checks (`test_service_refuses_limits_above_the_hard_caps`); garbage answers end as a reason, never a crash (`test_service_answers_garbage_with_a_reason`) | 1 | **Done** (ADR 0022) |
| T09 | T, I | Watched folder: path traversal, symlinks out of the tenant's folder, files changing during pickup, two workers picking up the same file (new in v1.1) | Folders named relative to `<watch_root>/<tenant>/` and approved through maker-checker; symlinks and paths outside refused (`test_folders_must_be_plain_relative_paths`, `test_folders_outside_the_tenant_directory_are_not_read`); one leader worker (`test_watch_loop_polls_as_leader_and_lets_go_on_stop`); crash-safe pickup (ADR 0039) | 1 | **Done** (ADR 0039) |

### 4.2 Pipeline, workers and models

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T10 | T | Tampered or swapped model artifact | Load only signed, hash-verified ONNX or safetensors; never pickle; hash recorded in every result (`ComponentRef.artifact_sha256`) | 2 | Partial: `ocricr.ml` checks an Ed25519 signature, then every file's SHA-256, and runs only the verified bytes; the configured model and version must match; weights in other files are refused (ADR 0045, `backend/tests/ml/test_loader.py`). Open: release key custody (ADR 0010) |
| T11 | T | Original scan altered after intake (evidence tampering) | Object stores are write-once by default (`test_write_once_by_default`, store contract in `backend/tests/core/`); originals and pages encrypted with authenticated encryption, so an edit is detected (`test_any_flipped_byte_is_detected`, ADR 0021); SHA-256 per page in results. Immutable storage settings (S3 object lock) are the installation's | 0–1 | **Done** (ADRs 0004, 0021) |
| T12 | T, R | Stale or duplicate worker overwrites a newer result | Idempotent jobs; leases with fencing tokens; stale `complete`/`fail` rejected | 0 | **Done** (queue contract, ADR 0012) |
| T13 | I | Document content in job payloads leaks through the queue | Payloads carry references only; enforced at enqueue | 0 | **Done** |
| T14 | D | Poison job retried forever | Bounded retries with backoff, then dead-letter with a reason code | 0 | **Done** (contract) |
| T15 | T | Recognizer silently wrong on critical fields (wrong NID auto-accepted) | Calibrated thresholds derived from accuracy targets; validators must pass; random QA sampling; double review for critical fields where configured; monitoring of auto-accept accuracy | 2–4 | Planned |
| T16 | T | Model or data poisoning through operator corrections in the learning loop | Corrections enter training only after QA and double-verification agreement; promotion gates on the golden set; shadow mode; maker-checker; rollback | 4 | Planned |
| T17 | I | Model memorizes and reveals training PII (if weights leave the bank) | Treat weights trained on real data as derived personal data; data-handling rules apply; prefer training inside the controlled environment (BUILD_PLAN open question 8) | 4 | **Decided** (weights stay in the bank unless it approves otherwise in writing; data-handling procedure) |
| T18 | T, E | (Phase 7) Text in a document acts as instructions to a VLM/LLM (prompt injection) | Document text treated as untrusted data; VLM never sole authority for critical fields; output validation | 7 | Planned |
| T19 | T, I, D | A card's barcode is attacker-controlled input and holds more than we need: on laminated cards, fingerprint data. It can be forged, so it proves nothing (new in v1.2) | Decoded with zxing-cpp from the re-encoded page, like QR codes; at most 4,000 bytes parsed, with fixed patterns that accept only printable ASCII; only the values the Form Definition names leave the parser, and the rest, above all fingerprint data, is never stored or logged (`backend/tests/pipeline/test_card_barcode.py`). Values are proposals a person confirms, and the product never says a card is genuine. The page image still shows the barcode and is stored encrypted like every page (T11, T50) | Demo | Partial: decoding and parsing done; residual: a bug in the zxing-cpp decoder runs in the worker |
| T20 | S, I, T | Identity cards copied behind a form: a card is taken for the wrong person's, its value stands in for what the form says, or people see more of a card than their task needs (new in v1.2) | Cards are matched to the applicant or nominee by the handwriting on the form; without a clear match nothing is offered. Only the first of two blind keys sees the card's value and a strip of the card without the photo, and each view is audited; the second person learns that a value differs only after typing it, never what the card says (`backend/tests/db/test_review.py`, `backend/tests/pipeline/test_attached_cards.py`). Values are sealed with tenant-bound keys and strips are encrypted objects; neither reaches logs. A difference is a warning kept with the value, not a refusal, and nothing is final without a person | Demo | Partial: done in software; residual: a first person who trusts a wrong value, caught by the blind second key only on double-keyed fields; no check that a card is genuine |

### 4.3 Web app, API and review UI (TB1, TB4)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T20 | S | Stolen credentials or session | SSO through the bank IdP with MFA (`acr`/`amr` checked; production refuses a configuration without it); server-side sessions storing only a hash of the secret, 15-minute idle and 10-hour absolute timeouts; re-authentication for sensitive actions; `__Host-` Secure, HttpOnly, SameSite=Strict cookie; login bound to the starting browser (**Done**, ADR 0026) | 1 | Done |
| T21 | S | SAML/OIDC implementation flaws (signature wrapping, token confusion, missing audience checks) | Maintained JOSE library (joserfc) for signatures with an algorithm allowlist; our own OIDC claim checks (issuer, audience, `azp`, expiry, nonce, `at_hash`, `auth_time`), chosen over Authlib by ADR 0026; PKCE, single-use state; test IdP with 20 attack cases (**Done**). SAML, if ever needed, gets its own ADR | 1 | Done |
| T22 | E | Broken access control: an operator opens documents outside their queue, or another tenant's data (IDOR) | Every query scoped by tenant (`tenant_scope`, forced row-level security, tenant-keyed storage), by role and by assignment (review tasks only while held; supervision and document mode by permission); generated authorization tests over every route × role × own and foreign tenant (`backend/tests/api/test_authorization.py`). Batches belong to their creator: another uploader of the tenant finds none of them (`test_a_batch_belongs_to_its_creator`; found by the ASVS review, fixed in step 20c) | 1 | Partial |
| T23 | E | Privilege escalation via role changes | Roles defined in code, reviewed with the release; IdP group mappings change only through maker-checker (two system admins, a sign-in within 5 minutes to decide, stale requests refused, never without a system admin); self-approval refused by the database as well; the app role cannot update mappings in place; first-install bootstrap only on an empty tenant; every step audited (**Done**, ADRs 0027, 0029) | 1 | Done |
| T24 | I | Over-exposure of PII in the review UI (full NID, full document) | Field-level masking by role; operators see the crop of the field they key and the pages of that one form, only while holding a task on it, every view audited (**Done**, ADRs 0030, 0048; the project owner accepted whole pages for checkers on 2026-12-30). They get no reading or typed value of any other field, no cards or papers behind the form, and no list to browse. Document mode (**Done**, ADRs 0030, 0040): government ID, financial and contact values masked to their last 3 characters, and nothing shown before a value is final; only supervisors (`document.view`) reveal, one value at a time, audited with the field's name, and the revealed value is kept only in the screen; adjudicators see the masked document only for the task they hold, with no reveal; keyers have no document mode, so no values; whole page images only for exception handlers, for the adjudicator of that field's page and for the keyer of that form, every view audited. No export for operators (step 17). Supervisors may download one finished form at a time, unmasked, after a sign-in within 5 minutes; who, when and the file's SHA-256 are recorded before it is sent (**Done**, ADR 0049) | 1 | Partial |
| T25 | I | Mass viewing or scraping by an insider (A2, A3) | Rate limits; audit of every view (**Done** for review: every crop, form, form page and adjudication value view, ADRs 0030, 0048; and for supervision: every document view, reveal, page image and downloaded form, ADRs 0030, 0040, 0049, with each screen loading them once so the audit records what a person actually looked at); anomaly alerts to SIEM (mass viewing, unusual hours) | 1–3 | Partial |
| T26 | T | Insider changes a value for fraud (A2) | Every change audited with user and time; double review for critical fields (**Done**, ADR 0030: blind double keying, mismatches adjudicated by a third person, every action and decision audited); supervisor QA sampling (random blind second keys, **Done**); supervisor decisions (re-key, accept a mark, reject with a reason code), manual classification and alignment audited, and an accepted mark records the supervisor as its producer (**Done**, ADR 0040); the 30-second undo is a new action in the history, never an overwrite, and only for one's own key before it is compared (**Done**, ADR 0030); cross-field and master-data validation (cross-field warnings **Done**; master data later); reports per operator | 1–3 | Partial |
| T27 | T | Web attacks: XSS, CSRF, injection | Framework escaping (React); CSRF protection (SameSite=Strict plus a per-session HMAC token, `test_state_changing_requests_need_the_csrf_token`, ADR 0026); parameterized SQL only (SQLAlchemy Core); strict CSP on the SPA (checked on the build, `frontend/src/security/csp.test.ts`, and against nginx's headers, `deploy/images/smoke_web.py`) and on the API (ADR 0037); SAST in CI for Python, only Biome's security rules for the frontend. ASVS review: a few headers missing on nginx's own responses (asvs-l2 finding 8) | 1 | Partial |
| T28 | I | PII in error messages or API validation errors (Pydantic echoes inputs) | Logger never logs exception messages (**Done**); API error handler strips input values, client-invented keys and validator messages; bare 500s with a request ID (**Done**, ADR 0037) | 0–1 | Done |
| T29 | D | API abuse exhausts workers or database | Rate limits per principal, cursor pagination with a page cap, 5 s API query timeout (ADR 0037); upload rate limits and pending-pages quota (ADR 0038); rate-limited public sign-in routes (ADR 0026); pre-fetch limits in review (ADR 0030). The end-to-end test confirms scripted keying is held back (429) at the per-user limit (ADR 0031 addendum). Request bodies capped at 1 MB before anything parses them, in nginx and in the API, except file uploads and form bundles with their own caps (`test_large_bodies_are_refused_before_anything_parses_them`; found by the ASVS review, fixed in step 20c). Remaining: rate limits are per node | 1 | Partial |
| T34 | S, I | Session store read or tampered with: a database reader takes over sessions; a user stays signed in after the IdP disables them (new in v1.1) | Only a hash of each session secret is stored (ADR 0026); host-only `__Host-` cookie bound to the tenant (`test_sign_in_sets_a_strict_host_only_session_cookie`, `test_a_cookie_moved_to_another_tenant_finds_nothing`); 15-minute idle and 10-hour absolute limits (`test_fifteen_idle_minutes_end_a_session`). A sign-in without `auth_time` never counts as fresh (`test_a_sign_in_without_auth_time_must_re_authenticate_before_sensitive_actions`; fixed in step 20c); a person's sessions end at once by a supervisor or system admin, by `ocricr-admin`, or by the person everywhere else (`test_a_supervisor_ends_a_persons_sessions_at_once`, ADR 0026 addendum; fixed in step 20c) | 1 | **Done** (ADR 0026) |
| T35 | T | Manual classification or alignment misused to attribute a page to the wrong form or fields (new in v1.1) | Only supervisors with `exception.handle`; every page image view and decision audited (`test_the_page_image_is_an_audited_view`); an aligned page is cropped again and its fields go through a new review round (`test_a_wrong_crop_is_aligned_cropped_and_reviewed_again`, ADR 0040) | 1 | **Done** (ADR 0040) |

### 4.4 Configuration and administration (TB4)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T30 | T | Admin lowers thresholds or accuracy targets, or disables review for critical fields, to let wrong values through (A4) | Maker-checker on Form Definitions (which carry verification per field), destinations, sources, API clients and role mappings (ADR 0029), every change audited. Thresholds, routing policies and model promotion do not exist yet (Phase 2): they get the same `ChangeKind`; alerts on changes with SIEM (Phase 3) | 1–3 | Partial |
| T31 | T | Invalid or malicious Form Definition (fields off-page, wrong PII class, YAML code execution) | Closed schema with validation; YAML safe loader only; size limit | 0 | **Done** (ADR 0006) |
| T32 | R | Admin denies having made a change | Append-only, hash-chained audit log (ADR 0028) naming the IdP subject of every actor, the maker and the checker of every change (ADR 0029); chain heads anchored to the log stream every 10 minutes for the bank's SIEM | 1 | **Done** (ADRs 0028, 0029) |
| T33 | T | Audit log altered or deleted | Per-tenant hash chain appended in the action's transaction; chain heads anchored to the log stream every 10 minutes and at shutdown (banks forward it to their SIEM); verification by `ocricr-admin audit verify` and the auditor endpoint, detecting edits, deletions, truncation and consistent rewrites; insert and select only for the app's database role, no grants on partitions; monthly partitions failing closed (**Done**, ADR 0028) | 1 | Done |

### 4.5 Export and integration (TB3)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T40 | I | Export goes to the wrong system (misconfigured or malicious webhook URL; SSRF) | Destinations only through maker-checker (two config admins); webhook hosts allowlisted by the installation, checked at creation and again at delivery; HTTPS with the bank's CA only; no redirects; no proxies; optional mutual TLS. Tests: `test_hosts_must_be_allowlisted_at_delivery_too`, `test_redirects_are_never_followed`, `test_a_certificate_from_another_authority_is_refused`, `test_mutual_tls_presents_the_client_certificate` | 1 | **Done** (ADR 0032) |
| T41 | T, S | Exported data altered or spoofed in transit | TLS 1.2 or later; HMAC-SHA256 signature over timestamp, delivery ID and body with a per-destination secret; idempotency key equal to the delivery ID (`test_the_webhook_passes_the_contract_and_signs_each_request`; the browser end-to-end test verifies a real delivery's signature). File drops are within the bank's own shares | 1 | **Done** (ADR 0032) |
| T42 | I | Bulk export used to exfiltrate data | Bulk exports only through maker-checker by two supervisors, at most 10,000 documents, stale if the documents change, audited (`test_only_supervisors_request_bulk_exports`, `test_a_request_goes_stale_when_its_documents_change`); volume alerts to SIEM later | 1–3 | Partial |
| T43 | R | Core banking disputes what was sent | Export receipts stored with payload hash | 3 | Planned |
| T44 | I, S | Webhook signing secret disclosed, or deliveries replayed to the receiver (new in v1.1) | The secret is sealed at rest, shown once to the maker within a pick-up window, audited, and rotated through maker-checker (ADR 0032); the signature covers a timestamp and the delivery ID, so receivers can refuse old or repeated deliveries; the receiver's replay window is the bank's to enforce | 1 | Partial (receiver side: installation) |
| T45 | S, I | A pull API client's token is stolen and used to fetch results (new in v1.1) | Tokens of high entropy, stored only as hashes, shown once, rotated and revoked through maker-checker (ADR 0038); `export.pull` only while an approved pull destination names the client, never held by a role (ADR 0032); every fetch receipted and audited | 1 | **Done** (ADRs 0032, 0038) |

### 4.6 Data at rest, backups and keys

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T50 | I | Disk, storage or backup theft | Envelope encryption at rest of objects (`EncryptedObjectStore`) and personal values in the database (`ValueCipher`), AES-256-GCM with tenant-scoped data keys wrapped by a KEK (`test_backend_never_sees_plaintext`, `test_data_keys_are_tenant_scoped_and_stored_wrapped`, ADR 0021); KEK from a file today, the bank's HSM or KMS later; backups (Phase 3) | 1 | Partial |
| T51 | I | Secrets leak (repository, images, environment, logs) | No secrets in code (gitleaks over the full history in CI); secrets read from files, never environment variables (`core/secrets.py`); the stack generates them once outside git (`deploy/compose/init_secrets.py`); never logged. The schema owner's login reaches only the migration jobs, checked inside the running containers by `deploy/compose/stack-test.sh` (found by the ASVS review, fixed in step 20c) | 0–1 | Partial |
| T52 | D | Ransomware or deletion destroys data | Encrypted, versioned, offline or immutable backups; tested restore (DR) | 3 | Planned |
| T53 | I | Data kept longer than allowed | Retention per tenant and document type; verifiable purge | 1–3 | Planned |
| T54 | I | Data subject request cannot be fulfilled (data spread across results, crops, training data) | Lineage from training samples to source documents; find, export, correct and delete one person's data | 3–4 | Planned |
| T55 | I, T | Lateral movement inside the installation: another container on the host reads or alters traffic between services (new in v1.1) | TLS on every hop of the Tier S stack, verified against the internal or the bank's CA (browser → nginx → API → PostgreSQL), checked by `deploy/compose/stack-test.sh` (every database session over TLS); the database network is internal (no route out); the decoder has no network; only nginx publishes a port. **Gap:** PostgreSQL and the API keep default cipher lists (asvs-l2 finding 7) | 1 | Partial |

### 4.7 Logging, monitoring and support (TB5)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T60 | I | PII in logs, traces, metric labels or crash dumps | Logger accepts only safe values; strict mode raises outside production; exception messages never logged; third-party log arguments dropped (ADR 0012). The PII canary test runs the whole loop with a canary in every field and file name and finds none in any log record, metric, span, error response or audit event (`backend/tests/db/test_pii_canary.py`); a planted leak fails it | 0–1 | **Done** (ADR 0012; step 19a) |
| T61 | I | Diagnostic bundle carries PII to the vendor | Bundle built from safe logs and metrics only; the bank reviews it before release | 3 | Planned |
| T62 | E, I | Standing vendor access to production | None: support only through bank-controlled, recorded sessions | 3 | Planned (process) |
| T63 | D, R | Attacks go unnoticed | Security events to SIEM; alerts on repeated failed logins, mass viewing or export, configuration changes | 1–3 | Planned |
| T64 | I | Health and metrics endpoints reveal internal state (new in v1.1) | `/healthz` and `/readyz` say only ok or not ready; Prometheus endpoints on loopback inside their containers, labels only code-defined values (stage, outcome, form ID, tenant ID), checked by the PII canary test | 1 | **Done** (ADRs 0034, 0037) |

### 4.8 Supply chain and release (TB7)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T70 | T | Malicious or vulnerable dependency | Locked dependencies with hashes; OSV-Scanner and Dependabot; license gate; SBOM per build. Frontend (ADR 0031): pnpm lockfile with integrity hashes, frozen installs, only versions at least 14 days old, no install scripts, pinned and checksum-verified Node and pnpm, OSV-Scanner, Dependabot with a 14-day cooldown, npm license gate (frontend SBOM with Syft, step 18) | 0 | **Done** (ADRs 0011, 0031) |
| T71 | T | Compromised GitHub Action or CI step | Actions pinned by commit SHA; minimal `contents: read` permissions; scanner binaries pinned and checksum-verified | 0 | **Done** |
| T72 | T | Tampered release bundle or container image | Minimal, non-root, read-only images without shells (ADR 0033); signed with cosign, key-based, and verified offline in CI with a throwaway key (`deploy/images/sign-test.sh`); the release key and the installer's signature check come with the installer (Phase 3). The demo kit's bundle carries checksums, not a signature, until then | 1–3 | Partial |
| T73 | I | Real customer data committed to the repository | Synthetic-only media gate (**Done**); CLAUDE.md rule 1; data never in cloud sessions | 0 | **Done** |
| T74 | T | Repository changes merged without review | Branch protection requiring CI and review on `master`. Not available for this private repository on the current GitHub plan (needs Pro/Team, or a public repository). Until then: every change goes through a pull request with green CI, by convention | 0 | **Open** (needs a GitHub plan change) |
| T75 | T | Known vulnerabilities in base images and bundled system packages (new in v1.1) | Distroless base without shell or package manager; digest-pinned images; Trivy on every image with fixable CRITICAL or HIGH failing CI (`scripts/trivy-gate.sh`), including the official PostgreSQL image, whose exceptions are reasoned, scoped and expiring (`deploy/compose/postgres/trivyignore.yaml`); a daily watch of `master`; fixes within 7 days (CRITICAL) and 30 days (HIGH), `docs/security/vulnerability-policy.md`; SBOMs per image (ADR 0011 and 0033 addenda) | 1 | **Done** (ADR 0011) |
| T76 | E | The development stack (Keycloak with synthetic users, no MFA, the e2e observer) reaches an installation (new in v1.1) | `dev.yaml` and `e2e.yaml` are overlays used only by `stack.sh dev-up`; they set `OCRICR_ENVIRONMENT=dev`; production refuses sign-in without MFA and over plain HTTP (`test_production_settings_require_mfa_and_https`) and the API on plain HTTP off loopback (`test_production_refuses_plain_http_off_loopback`); the installer (Phase 3) ships only `compose.yaml`. **Exception: the demo kit** (`deploy/demo`, synthetic data only) ships Keycloak with the synthetic users and no MFA. It is a separate stack (`ocricr-demo`), answers only on the server itself unless `--host` opens it, creates its password and keys at install, deletes its CA key, serves neither Keycloak's admin nor its account pages, lets one account (`demo1`) do every step with a single check (`review.one_person`, refused in production, ADR 0050), says "synthetic users only" at sign-in, and has a tested `wipe` (`deploy/demo/test.sh`) | 1 | Partial (installer: Phase 3) |

### 4.9 Labeling environment and golden set (TB6)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T80 | I | Annotators see whole documents or copy data (A8) | Crops only; named accounts; audited access; no internet, no removable media, no screenshots; confidentiality agreements | 0b | Planned (see data-handling procedure) |
| T81 | T | Wrong or malicious labels corrupt the golden set | Double annotation with adjudication; agreement metrics; versioned, frozen datasets with hashes | 0b | Planned |
| T82 | I | Golden set or labels leave the controlled environment | Data-handling procedure; only aggregate metrics leave; transfers logged | 0b | **Decision** (location, §2 item 5 of the Phase 0 plan) |

## 5. Residual risks and open decisions

1. **Where real data is handled** (bank site, our lab, or both) and **where training runs**
   (BUILD_PLAN open question 8) decide T17, T80–T82.
2. **Branch protection** on `master` (T74) must be enabled by a repository admin.
3. **Insider fraud** (T26, T30) can only be reduced, not removed: it relies on the bank's
   maker-checker discipline, QA sampling and monitoring, which the platform supports.
4. **Parsers of untrusted files** (T02) remain the largest technical risk. Phase 1 must choose
   decoding libraries by ADR with this in mind, and fuzz the intake path.
5. **Regulatory mapping** (Bangladesh Bank ICT Security Guideline v4.0, Personal Data Protection
   Act 2026) is done in Phase 3 (`docs/security/bb-ict-mapping.md`). The texts must be checked
   at that time; this model is not legal advice.

6. **Findings of the internal ASVS Level 2 review** (`docs/security/asvs-l2.md`, v1.1): the
   priority list there (batch ownership, `auth_time`, session revocation, request body limits, a
   mounted password, API TLS in production) is the security work to finish before Phase 1b, as the
   human decided on 2026-11-29. Decided the same day: uploads are scanned by a bundled ClamAV in its
   own container (GPL-2.0, approved as a separate, unmodified program; built in step 20c, ADR 0041,
   with signatures imported offline and their freshness an installation duty); vulnerabilities are fixed
   within 7 days (CRITICAL) and 30 days (HIGH), with CI failing on fixable HIGH as well. Concurrent sessions: unlimited, each
   listed and revocable (decided the same day). Still open: blocking cross-field rules (Phase 2).

## 6. Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Product owner | (repository owner) | Approved v1.0 | 2026-11-24 |
| Product owner | (repository owner) | Approved v1.1, with the review's six findings to be fixed before Phase 1b | 2026-11-29 |
| Bank security (from Phase 3) | | | |
