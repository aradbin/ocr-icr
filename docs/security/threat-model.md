# Threat model (STRIDE)

| | |
|---|---|
| **Status** | **Approved v1.0** by the human on 2026-11-24 (BUILD_PLAN §5.3 Phase 0 gate). Changes need approval again. |
| **Date** | 2026-11-24 |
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
| T01 | D | Decompression bomb or huge page dimensions exhaust memory or disk | Limits on file size, page count and pixel dimensions checked **before** full decoding; decoder memory and time limits, in an isolated decoder container with a fresh limited process per file; fuzzed | 1 | **Done** (ADR 0022) |
| T02 | E | Malformed image or PDF exploits a parser bug (code execution) | Decode in an isolated, unprivileged worker with no network and a read-only filesystem; patched libraries (Dependabot, OSV-Scanner: **Done**); file-type detection by content; fuzz the intake path | 1 | Partial |
| T03 | E, I | PDF active content (JavaScript, launch actions, external references fetch URLs: SSRF) | Rasterize only; never execute scripts or follow external references; renderer chosen by ADR (PyMuPDF and Ghostscript excluded on licence) | 1 | Planned |
| T04 | T | File type spoofing (extension ≠ content) | Magic-byte detection; allowlist of formats from the capture standard (BUILD_PLAN §2.4) | 1 | Planned |
| T05 | D | Upload flooding or watched-folder abuse fills storage or queue | Per-user and per-source rate limits and quotas; queue back-pressure (**Done**: upload rate limits per user and API client, pending-pages quota per tenant and per watched-folder source, ADRs 0038, 0039); storage alerts (not yet scheduled) | 1 | Partial |
| T06 | I | Upload file names carry PII into keys, paths or logs | Object keys built only from IDs (`ObjectKey` validation); file names never logged; upload names sent through the API travel in a header, never the URL, and are stored only sealed (ADR 0038) | 0 | **Done** (ADRs 0012, 0038) |
| T07 | T | Path traversal through file names or keys | Key segment validation rejects `..`, absolute and empty segments | 0 | **Done** (ADR 0012) |

### 4.2 Pipeline, workers and models

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T10 | T | Tampered or swapped model artifact | Load only signed, hash-verified ONNX or safetensors; never pickle; hash recorded in every result (`ComponentRef.artifact_sha256`) | 2 | Partial (schema field done) |
| T11 | T | Original scan altered after intake (evidence tampering) | Write-once object storage by default; SHA-256 recorded per object and in results | 0–1 | Partial (contract **Done**, backend Phase 1) |
| T12 | T, R | Stale or duplicate worker overwrites a newer result | Idempotent jobs; leases with fencing tokens; stale `complete`/`fail` rejected | 0 | **Done** (queue contract, ADR 0012) |
| T13 | I | Document content in job payloads leaks through the queue | Payloads carry references only; enforced at enqueue | 0 | **Done** |
| T14 | D | Poison job retried forever | Bounded retries with backoff, then dead-letter with a reason code | 0 | **Done** (contract) |
| T15 | T | Recognizer silently wrong on critical fields (wrong NID auto-accepted) | Calibrated thresholds derived from accuracy targets; validators must pass; random QA sampling; double review for critical fields where configured; monitoring of auto-accept accuracy | 2–4 | Planned |
| T16 | T | Model or data poisoning through operator corrections in the learning loop | Corrections enter training only after QA and double-verification agreement; promotion gates on the golden set; shadow mode; maker-checker; rollback | 4 | Planned |
| T17 | I | Model memorizes and reveals training PII (if weights leave the bank) | Treat weights trained on real data as derived personal data; data-handling rules apply; prefer training inside the controlled environment (BUILD_PLAN open question 8) | 4 | **Decided** (weights stay in the bank unless it approves otherwise in writing; data-handling procedure) |
| T18 | T, E | (Phase 7) Text in a document acts as instructions to a VLM/LLM (prompt injection) | Document text treated as untrusted data; VLM never sole authority for critical fields; output validation | 7 | Planned |

### 4.3 Web app, API and review UI (TB1, TB4)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T20 | S | Stolen credentials or session | SSO through the bank IdP with MFA (`acr`/`amr` checked; production refuses a configuration without it); server-side sessions storing only a hash of the secret, 15-minute idle and 10-hour absolute timeouts; re-authentication for sensitive actions; `__Host-` Secure, HttpOnly, SameSite=Strict cookie; login bound to the starting browser (**Done**, ADR 0026) | 1 | Done |
| T21 | S | SAML/OIDC implementation flaws (signature wrapping, token confusion, missing audience checks) | Maintained JOSE library (joserfc) for signatures with an algorithm allowlist; our own OIDC claim checks (issuer, audience, `azp`, expiry, nonce, `at_hash`, `auth_time`), chosen over Authlib by ADR 0026; PKCE, single-use state; test IdP with 20 attack cases (**Done**). SAML, if ever needed, gets its own ADR | 1 | Done |
| T22 | E | Broken access control: an operator opens documents outside their queue, or another tenant's data (IDOR) | Every query scoped by tenant (`tenant_scope`, tenant-keyed storage: **Done**; watched-folder sources confined to the tenant's own directory: **Done**, ADR 0039) and by role and assignment (supervision routes each need their own permission, `queue.manage`, `exception.handle` or `document.view`; adjudicators' document mode only for the task they hold: **Done**, ADRs 0030, 0040); authorization tests per endpoint (another tenant's IDs get 404 on every supervision and document-mode route, tested per route: **Done**); OWASP ASVS L2 | 1 | Partial |
| T23 | E | Privilege escalation via role changes | Roles defined in code, reviewed with the release; IdP group mappings change only through maker-checker (two system admins, a sign-in within 5 minutes to decide, stale requests refused, never without a system admin); self-approval refused by the database as well; the app role cannot update mappings in place; first-install bootstrap only on an empty tenant; every step audited (**Done**, ADRs 0027, 0029) | 1 | Done |
| T24 | I | Over-exposure of PII in the review UI (full NID, full document) | Field-level masking by role; show field crops rather than full pages where possible (**Done**, ADR 0030: operators see only the crop of the field they key, only while holding its task, every view audited). Document mode (**Done**, ADRs 0030, 0040): government ID, financial and contact values masked to their last 3 characters, and nothing shown before a value is final; only supervisors (`document.view`) reveal, one value at a time, audited with the field's name, and the revealed value is kept only in the screen; adjudicators see the masked document only for the task they hold, with no reveal; keyers never see the document; whole page images only for exception handlers and for the adjudicator of that field's page, every view audited. No bulk export for operators (step 17) | 1 | Partial |
| T25 | I | Mass viewing or scraping by an insider (A2, A3) | Rate limits; audit of every view (**Done** for review: every crop and adjudication value view, ADR 0030; and for supervision: every document view, reveal and page image, ADRs 0030, 0040, with each screen loading them once so the audit records what a person actually looked at); anomaly alerts to SIEM (mass viewing, unusual hours) | 1–3 | Partial |
| T26 | T | Insider changes a value for fraud (A2) | Every change audited with user and time; double review for critical fields (**Done**, ADR 0030: blind double keying, mismatches adjudicated by a third person, every action and decision audited); supervisor QA sampling (random blind second keys, **Done**); supervisor decisions (re-key, accept a mark, reject with a reason code), manual classification and alignment audited, and an accepted mark records the supervisor as its producer (**Done**, ADR 0040); the 30-second undo is a new action in the history, never an overwrite, and only for one's own key before it is compared (**Done**, ADR 0030); cross-field and master-data validation (cross-field warnings **Done**; master data later); reports per operator | 1–3 | Partial |
| T27 | T | Web attacks: XSS, CSRF, injection | Framework escaping (React); CSRF protection (SameSite=Strict plus a per-session token on every state-changing request, **Done**, ADR 0026); parameterized SQL only; strict Content Security Policy (API responses **Done**, ADR 0037; frontend **Done**, ADR 0031: `'self'` only, no inline scripts or styles, build output checked, no raw HTML or style props in components; page overlays drawn with SVG attributes and CSS classes only, and every screen checked in Chromium under the policy); SAST (**Done** in CI for Python; frontend only Biome's security rules so far) | 1 | Partial |
| T28 | I | PII in error messages or API validation errors (Pydantic echoes inputs) | Logger never logs exception messages (**Done**); API error handler strips input values, client-invented keys and validator messages; bare 500s with a request ID (**Done**, ADR 0037) | 0–1 | Done |
| T29 | D | API abuse exhausts workers or database | Rate limits per principal, cursor pagination with a page cap, 5 s API query timeout (**Done**, ADR 0037); upload rate limits per user and API client, and a pending-pages quota per tenant (**Done**, ADR 0038); rate limits for public sign-in routes (step 10); pre-fetch limits (review, step 15) | 1 | Partial |

### 4.4 Configuration and administration (TB4)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T30 | T | Admin lowers thresholds or accuracy targets, or disables review for critical fields, to let wrong values through (A4) | Maker-checker on Form Definitions, thresholds, routing and model promotion; all changes audited and versioned; alerts on changes | 1–3 | Planned |
| T31 | T | Invalid or malicious Form Definition (fields off-page, wrong PII class, YAML code execution) | Closed schema with validation; YAML safe loader only; size limit | 0 | **Done** (ADR 0006) |
| T32 | R | Admin denies having made a change | Append-only, hash-chained audit log with identities from the IdP; exported to the SIEM | 1 | Planned |
| T33 | T | Audit log altered or deleted | Per-tenant hash chain appended in the action's transaction; chain heads anchored to the log stream every 10 minutes and at shutdown (banks forward it to their SIEM); verification by `ocricr-admin audit verify` and the auditor endpoint, detecting edits, deletions, truncation and consistent rewrites; insert and select only for the app's database role, no grants on partitions; monthly partitions failing closed (**Done**, ADR 0028) | 1 | Done |

### 4.5 Export and integration (TB3)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T40 | I | Export goes to the wrong system (misconfigured or malicious webhook URL; SSRF) | Allowlisted destinations configured under maker-checker; mutual TLS; no redirects followed | 1 | Planned |
| T41 | T, S | Exported data altered or spoofed in transit | TLS 1.2+ (prefer 1.3); signed payloads (HMAC or signatures) and idempotency keys | 1 | Planned |
| T42 | I | Bulk export used to exfiltrate data | Bulk exports need maker-checker; audited; volume alerts | 1–3 | Planned |
| T43 | R | Core banking disputes what was sent | Export receipts stored with payload hash | 3 | Planned |

### 4.6 Data at rest, backups and keys

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T50 | I | Disk, storage or backup theft | Encryption at rest for database, object storage and backups; envelope encryption with keys in the bank HSM/KMS when available | 1 | Planned |
| T51 | I | Secrets leak (repository, images, environment, logs) | No secrets in code (gitleaks in CI: **Done**); secrets injected at runtime (ADR 0009); never logged (safe-value logger: **Done**) | 0–1 | Partial |
| T52 | D | Ransomware or deletion destroys data | Encrypted, versioned, offline or immutable backups; tested restore (DR) | 3 | Planned |
| T53 | I | Data kept longer than allowed | Retention per tenant and document type; verifiable purge | 1–3 | Planned |
| T54 | I | Data subject request cannot be fulfilled (data spread across results, crops, training data) | Lineage from training samples to source documents; find, export, correct and delete one person's data | 3–4 | Planned |

### 4.7 Logging, monitoring and support (TB5)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T60 | I | PII in logs, traces, metric labels or crash dumps | Logger accepts only safe values; strict mode raises in tests; exception messages never logged; third-party log arguments dropped | 0 | **Done** (ADR 0012); automated PII-in-log tests over pipeline runs in Phase 2 |
| T61 | I | Diagnostic bundle carries PII to the vendor | Bundle built from safe logs and metrics only; the bank reviews it before release | 3 | Planned |
| T62 | E, I | Standing vendor access to production | None: support only through bank-controlled, recorded sessions | 3 | Planned (process) |
| T63 | D, R | Attacks go unnoticed | Security events to SIEM; alerts on repeated failed logins, mass viewing or export, configuration changes | 1–3 | Planned |

### 4.8 Supply chain and release (TB7)

| ID | STRIDE | Threat | Mitigation | Phase | Status |
|---|---|---|---|---|---|
| T70 | T | Malicious or vulnerable dependency | Locked dependencies with hashes; OSV-Scanner and Dependabot; license gate; SBOM per build. Frontend (ADR 0031): pnpm lockfile with integrity hashes, frozen installs, only versions at least 14 days old, no install scripts, pinned and checksum-verified Node and pnpm, OSV-Scanner, Dependabot with a 14-day cooldown, npm license gate (frontend SBOM with Syft, step 18) | 0 | **Done** (ADRs 0011, 0031) |
| T71 | T | Compromised GitHub Action or CI step | Actions pinned by commit SHA; minimal `contents: read` permissions; scanner binaries pinned and checksum-verified | 0 | **Done** |
| T72 | T | Tampered release bundle or container image | Signed images and bundles (cosign, key-based so verification works offline); minimal, non-root, read-only images; signature check in the installer | 1–3 | Planned (ADR 0010) |
| T73 | I | Real customer data committed to the repository | Synthetic-only media gate (**Done**); CLAUDE.md rule 1; data never in cloud sessions | 0 | **Done** |
| T74 | T | Repository changes merged without review | Branch protection requiring CI and review on `master`. Not available for this private repository on the current GitHub plan (needs Pro/Team, or a public repository). Until then: every change goes through a pull request with green CI, by convention | 0 | **Open** (needs a GitHub plan change) |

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
   Ordinance 2025) is done in Phase 3 (`docs/security/bb-ict-mapping.md`). The texts must be checked
   at that time; this model is not legal advice.

## 6. Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Product owner | (repository owner) | Approved | 2026-11-24 |
| Bank security (from Phase 3) | | | |
