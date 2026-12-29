# OCR/ICR Document Capture Platform — High-Level Build Plan (v4)

> **Audience:** the coding agent (and engineers) building this product.
> **Nature of this document:** strategic and phase-level. Section 2 lists **decisions already made** — do not reopen them without human approval. Everything else (low-level design, library versions, model choices) is the agent's job to research and plan, following the rules in Section 1.

**v2 changes:** added fixed decisions (Section 2), non-goals, a dedicated security section with per-phase gates (Section 5), performance budgets and optimization rules (Section 6), document/field lifecycle, capture standard, release and support policy, and agent workflow rules. Phases reordered so the bank pilot comes before the automated learning loop. MinIO and Redis removed from the stack due to maintenance/licensing changes.

**v3 changes (2026-11-30, ADR 0042):** no pilot bank before an RFP. Banks buy through an RFP once a product is proven, so the product becomes market- and production-ready on **data and infrastructure we control**: our own handwriting collection on public blank bank forms, our own reference server, our own hired operators. Phase 0 and Phase 1 exits are measured there (§7). Phase 3 splits into **3a market readiness** and **3b first customer go-live**. Fast onboarding of a new form moves forward from Phase 5, and the Bangla UI from Phase 6, into 3a. New §0.2.

**v4 changes (2026-12-29, ADR 0043):** a **demo release** comes first: ready-made reading models with a person checking every value, plus a demo kit. Heavier proof comes back on set triggers, and always before a bank uses the product for real work. One-page phase plans and a lighter process. The end product and §2 do not change. New §0.3.

---

## 0. Product context

- **What we are building:** an on-premise OCR (printed text) + ICR (handwritten text) data-capture platform that turns scanned paper forms into validated, structured data, with a human verification loop.
- **Customers:** Bangladeshi banks first, then Bangladeshi government agencies.
- **First use case (MVP):** Bangladeshi banks' **account opening forms (AOF)**, **English only**, scanned on flatbed/ADF scanners. We start from the public blank forms of several banks and the BFIU uniform account opening form, whose content is mandatory for all scheduled banks (ADR 0042).
- **MVP = Phases 0–3** (ends market-ready in 3a, then live at the first customer in 3b).
- **Planned growth directions:** more forms per bank → more banks → KYC/identity documents and other bank forms → **Bangla (printed, then handwritten)** → government documents with variable layouts and large back-file digitization.
- **Design goal:** start small, but every early decision must keep all those directions open. New document types and languages are *added*, not *re-architected*.

### 0.1 Non-goals for the MVP (do not build these yet)
- Mobile/camera capture (scanner input only).
- Signature verification or photo face matching — the MVP only **crops and stores** photo and signature regions and detects whether they are present.
- Fraud, forgery or tampering detection.
- Bangla recognition (Bangla fields are detected and routed to humans).
- Variable-layout or unstructured documents.
- Cloud/SaaS hosting.
- A no-code form designer (an internal tool for engineers is enough for the MVP; Phase 3a makes onboarding a new form fast enough for a proof of concept).

### 0.2 Go-to-market assumption (v3)
- **No bank shares customer forms before it has seen the product work.** A bank publishes an RFP, evaluates bidders, often with a demonstration or proof of concept (PoC) on its own forms, and awards a contract. We must be ready for that before any bank engages.
- **Evidence therefore comes from what we control:**
  - a **handwriting collection** (`docs/data/handwriting-collection.md`): consenting, paid volunteers hand-fill public blank bank forms with fictional identities, scanned under bank-like conditions;
  - our **reference server** to the Tier S spec;
  - **hired operators** using the product;
  - an **independent penetration test** and the Bangladesh Bank ICT Guideline mapping.
- **Honesty rule:** every accuracy, automation or handling-time figure says which data it was measured on. Figures from collected data are never presented as a bank's production results.
- **The PoC is the first contact with a bank's real forms.** It runs on the bank's premises, on our server or theirs, and their data never leaves the building (rule 6). The product must onboard an unseen form and show results within days.
- **Alongside:** smaller institutions (non-bank financial institutions, microfinance institutions, insurers) as possible first customers and references; partners such as system integrators or scanner vendors already selling to banks.

### 0.3 Demo first (v4, ADR 0043)
- **Order of work:** the demo release (`docs/plans/demo.md`), with collection waves 0 and 1 alongside; then the rest of Phase 2 and Phase 3a as buyers and tenders need it. Where §7 describes another order, this section wins.
- **In the demo release:** pre-filled values from ready-made models, none auto-accepted; a one-server offline install; Bangla screens; fast setup of a new form.
- **Postponed until their trigger (ADR 0043):** collection waves 2 and 3, the GPU machine, the penetration test, high availability and disaster recovery, AD FS and Entra ID tests, licence key and metering, hired operators.
- **Before any bank uses the product for real work:** accuracy targets met on the golden set, penetration test findings fixed, encrypted backups, recovery and failover tested.

---

## 1. Operating rules for the coding agent

1. **Research before you design.** At the start of each phase, research the current state of the art for that phase's problems. Anything named in this document as a *candidate* is a starting point, not a decision.
2. **Benchmark, don't assume.** For any model or significant library choice, evaluate at least two candidates on *our* golden test set before choosing. Record results.
3. **Write an ADR** (`docs/adr/NNNN-title.md`) for decisions that are hard to undo, or that rest on a benchmark or licence choice: context, options, evidence, decision, consequences.
4. **Write a one-page plan per phase** (`docs/plans/`) before coding: goal, work items, how we know it is done, security impact, risks. Get human approval before starting the phase.
5. **Check licenses before adopting anything.** Allowed by default: Apache-2.0, MIT, BSD, PostgreSQL, OFL (fonts). **Copyleft (GPL/AGPL/SSPL) or source-available licenses, and research-only datasets/models, need explicit human approval.** Maintain `docs/licenses.md` for every dependency, model, dataset and font.
6. **Never send customer data off-premise.** No calls to external AI/OCR APIs, telemetry endpoints or model hubs at runtime. All models ship with the release.
7. **Never hard-code a model, form or language.** Use the plugin interfaces and Form Definitions (Section 4).
8. **Never commit real customer data**, including screenshots, logs or test fixtures. Use synthetic data in the repository.
9. **Ask the human** for: accuracy targets, bank business rules, data access, regulatory interpretations, accuracy-vs-automation trade-offs, and anything listed under "Human approval gates" (Section 9).
10. **Definition of done** for any phase: exit criteria met and measured automatically, security gate passed (Section 5.3), performance budgets met (Section 6), docs and ADRs updated.

---

## 2. Decisions already made (fixed unless the human changes them)

These are product and architecture decisions, not research questions. They exist so the agent doesn't spend time re-deciding them and so the codebase stays consistent.

### 2.1 Architecture style
- **Modular monolith + horizontally scalable worker pool.** One API/web application with strict internal module boundaries (ingestion, pipeline, recognition, validation, review, export, admin, ml), plus stateless workers that run pipeline stages. **No microservices in the MVP.** Module boundaries must be clean enough to split later.
- Pipeline stages run as queued, idempotent jobs.
- All model inference runs **in-process in workers through one inference abstraction**, so the serving backend can change later (e.g. to a dedicated inference server with GPU) without touching pipeline code.

### 2.2 Core stack
| Concern | Decision |
|---|---|
| Backend language | Python (current stable 3.x), fully type-hinted |
| API framework | FastAPI, OpenAPI-first, versioned under `/api/v1` |
| Database | PostgreSQL |
| Object storage | **S3-compatible API behind an abstraction**, plus a local-filesystem backend for single-node installs. **Do not use MinIO Community Edition**: it stopped publishing binaries in October 2025 and its repository was archived in 2026. The agent evaluates maintained alternatives (e.g. SeaweedFS, Ceph RGW, or the bank's own S3-compatible storage) and checks their licenses. |
| Queue / cache | Agent chooses via ADR. If a Redis-protocol store is needed, use **Valkey** (BSD-licensed), not Redis 7.4+ (source-available / AGPL licensing). PostgreSQL-backed queues are acceptable for the MVP. |
| Model format and runtime | **ONNX** as the shipped model format; ONNX Runtime (with OpenVINO execution provider on Intel CPUs) for CPU inference. Training in PyTorch. |
| Frontend | React + TypeScript; all UI strings externalized for i18n from day one (English + Bangla UI later) |
| Identity | OIDC/SAML integration with the bank's identity provider; a bundled IdP (e.g. Keycloak) only for installs without one |
| Packaging | OCI container images; Docker Compose for single-node, Helm for Kubernetes; offline installer bundle |
| Observability | OpenTelemetry traces/metrics, structured JSON logs, Prometheus-compatible metrics |

### 2.3 Deployment tiers
- **Tier S (pilot / small branch volume):** single server, CPU-only, filesystem or local object storage, Docker Compose.
- **Tier M (bank production):** 2+ app nodes, worker pool, PostgreSQL with replication, S3-compatible storage, load balancer, Kubernetes or Compose-on-VMs depending on the bank.
- **Tier L (government scale, Phase 7):** Kubernetes, GPU workers, separate inference serving.
- The same code and images run in all tiers; only configuration differs.

### 2.4 Capture standard (shared with the bank)
- 300 DPI (reject below 200, warn below 300), 8-bit grayscale or 24-bit color.
- Lossless (PNG/TIFF-LZW) or JPEG quality ≥ 90. **No 1-bit bitonal (e.g. TIFF G4) scans** for handwritten forms: they are refused, unless an installation's settings accept them with a warning, as the demo's do (approved by the human on 2026-12-29).
- Duplex scanning allowed; blank backs are auto-detected and dropped.
- Recommend to the bank: a **QR code per form version**, character boxes for critical fields, and (longer term) drop-out ink for box lines.

### 2.5 Document and field lifecycle
- **Document states:** `received → preprocessed → classified → extracted → in_review → verified → exported` plus `rejected` (unreadable/unsupported, with reason) and `failed` (system error, retryable). Every transition is logged.
- **Field states:** `extracted → auto_accepted | needs_review → reviewed (| double_reviewed) → final`. Every final value records who or what produced it.

### 2.6 Provisional quality targets (measured on our collected golden set; confirmed with the first customer)
| Target | Provisional value |
|---|---|
| Accuracy of auto-accepted **critical** fields (NID, account type, mobile, DOB, nominee details, amounts) | ≥ 99.5% |
| Accuracy of auto-accepted non-critical fields | ≥ 98% |
| Final accuracy after human review | ≥ 99.9% |
| Field automation rate at first go-live | ≥ 50% of the fields the MVP can read, i.e. without Bangla fields (grows with the learning loop). The rate over **all** fields is always reported beside it |
| Operator handling time | at least 40% lower than the manual baseline: our own timed manual keying of collected forms until a customer measures theirs |

For reference, the market leader Hyperscience claims over 80% automation at over 98% accuracy on day one. We should not promise that in an RFP or a PoC.

### 2.7 Release and support policy
- Semantic versioning for the platform, Form Definitions, models and the API.
- Supported upgrade path: N-1 → N with automated, tested DB migrations and a documented rollback.
- Form Definitions and API v1 stay backward compatible within a major version.
- Banks upgrade slowly: plan for **long-term-support releases** with security patches.

---

## 3. What we are borrowing from industry leaders

Treat these patterns as design requirements.

| Pattern | Seen in | What it means for us |
|---|---|---|
| **Accuracy target drives automation**: the customer sets a required accuracy per field type; the system auto-accepts only fields whose calibrated confidence meets it and routes the rest to humans; automation measured at field level. | Hyperscience | Per-field-type accuracy targets in config. Thresholds are *derived* from QA data, not hand-picked. Report both accuracy and automation ("skip rate"). |
| **Thresholds re-tuned from QA data over time** using high-confidence errors and low-confidence correct answers. | Hyperscience | QA sampling + periodic recalibration (Phase 4). |
| **Document definitions + verification stations**: declarative per-form definition; per-field verification policy; **double verification** for critical fields. | ABBYY FlexiCapture | Versioned Form Definitions with per-field verification policy and double-keying for critical fields. |
| **Two routing triggers: confidence threshold *or* random sampling**, plus N reviewers per item. | AWS Textract + A2I | Routing supports threshold, random QA sample, mandatory review and N-reviewer consensus. |
| **Multiple confidence signals** (document type, field location, word, selection mark) interpreted together. | Azure Document Intelligence | Confidence at every level in the result schema. Low document-type confidence → route the whole document. |
| **Template models for fixed forms, neural models for variable layouts.** | Azure Document Intelligence | Template extraction for fixed bank forms; neural/layout extraction added behind the same interface in Phase 5. |
| **Specialized OCR vs general VLMs**: open document-parsing models are strong and cheap to self-host, but VLMs can "correct" text from language priors. | PaddleOCR (PP-OCRv6 report), OmniDocBench | Specialized recognizers for critical fields. A VLM may propose or act as fallback but is never sole authority for critical fields. |

---

## 4. Target architecture

### 4.1 Pipeline (stable stages, swappable implementations)

```
Ingest → File safety checks → Image QA & preprocessing → Document classification
→ Page assembly → Registration/alignment → Field localization → Field recognition
→ Normalization → Validation → Confidence calibration & routing
→ Human verification (when needed) → Export → Learning loop
```

- Each stage is an independent, testable unit with a typed contract.
- Jobs are **idempotent**, retryable, with a dead-letter queue and full traceability.
- Every extracted value is **traceable to its image region**, the model and Form Definition versions used, and every human action on it.

### 4.2 Core abstractions (design these first; they are the platform)

1. **Form Definition** (versioned, declarative): document type, version, identification hints, page layout and anchors, fields. Each field: name, region, field type (char-box, text line, checkbox/radio, date, signature/photo presence, table), charset/script, normalizers, validators, verification policy, accuracy target, criticality, PII classification.
2. **Recognizer plugin interface:** field image(s) + hints in → value candidates with calibrated confidence, top-k alternatives and character-level detail out.
3. **Validator plugin interface:** single-field, cross-field and master-data rules.
4. **Exporter plugin interface:** REST/webhook, file drop, core-banking adapters.
5. **Canonical result schema:** document → pages → fields → values, with confidences, provenance, review history and state (Section 2.5).
6. **Tenant** as a first-class concept in data model, config, storage and access control.

### 4.3 Engineering principles
- **Human-in-the-loop first.** Useful at 0% automation; ML raises automation over time.
- **Unicode from day one:** UTF-8, NFC normalization, grapheme-aware string handling, Bangla digits (০–৯), dd/mm/yyyy dates, Bangla UI fonts. Later phases add Bangla calendar (Bangabda) dates found on government documents.
- **Reproducibility:** pinned dependencies, versioned models/forms/datasets; any past result can be explained.
- **Config over code** for forms, rules, thresholds and routing.

### 4.4 Real-world form edge cases (must be handled, at least by routing to humans)
Strike-throughs and overwritten characters; writing outside boxes; ticks vs crosses vs scribbled-out checkboxes; mixed form versions in one batch; pages out of order or missing; blank duplex backs; stapled attachments (e.g. NID photocopies) — classify as "attachment" and keep; stamps and signatures overlapping fields; Bangla written in English-only fields; empty optional fields vs missing required fields.

---

## 5. Security (built in from Phase 0, not added later)

### 5.1 Regulatory background (verify current text; not legal advice)
- Bank Companies Act 1991, s.12: banks need Bangladesh Bank permission to move business records outside Bangladesh.
- Bangladesh Bank *Guidelines on Cloud Computing* (2023): financial institutions steered toward private cloud.
- Bangladesh Bank **Guideline on ICT Security v4.0** (April 2023): minimum controls for banks and their IT systems. Map our controls to it in `docs/security/bb-ict-mapping.md`.
- **Personal Data Protection Act 2026** (Act 63 of 2026, replaced the 2025 Ordinance; in force from 2025-11-06 except s.23 and ss.31–35) and **National Data Management Act 2026** (sets up the authority; not yet reviewed by us): consent, enhanced protection for financial and biometric data, cross-border transfer restrictions, breach consequences, data subject rights.
- Government agencies: Government of Bangladesh Information Security Manual and agency-specific hosting rules.

### 5.2 Security requirements
**Application and API**
- Design to **OWASP ASVS Level 2**; align operational controls with **ISO/IEC 27001**.
- SSO via the bank's IdP; MFA enforced through the IdP; session timeout and re-authentication for sensitive actions.
- RBAC roles: operator, senior verifier, supervisor, form/config admin, system admin, auditor. Least privilege by default.
- **Maker-checker (four-eyes) approval** for: publishing Form Definitions, changing thresholds/accuracy targets/routing, promoting models, changing user roles, bulk exports and purges. Banks expect this.
- Field-level masking for PII in UI where a role does not need full values (e.g. NID, mobile).

**Untrusted input (scanned files are attacker-controlled)**
- Validate file type by content, not extension; enforce limits on file size, page count and pixel dimensions (decompression-bomb protection).
- Decode images and PDFs in an isolated, low-privilege worker with no network access; never execute PDF scripts or embedded content.
- Keep image and PDF libraries patched; they are the main attack surface.
- In Phase 7, treat any text read from documents as untrusted input to VLMs/LLMs (prompt-injection risk).

**Data protection**
- TLS everywhere, including internal service traffic.
- Encryption at rest for DB, object storage and backups, using envelope encryption with keys held in the bank's HSM/KMS when available, otherwise a bundled secrets manager. Documented key rotation.
- Data classification per field (aligned to the ordinance's categories) driving masking, retention and export rules.
- Configurable retention and **verifiable purge** per tenant and document type.
- **Data subject rights support:** find, export, correct and delete one person's data across documents, results and training data. This requires lineage from training samples back to source documents.
- PII never appears in logs, traces, metrics labels, error reports or crash dumps.

**Audit and monitoring**
- Append-only, **tamper-evident audit log** (e.g. hash-chained) of every view, edit, export, config change and login.
- Export of security events to the bank's SIEM (syslog/CEF or equivalent).
- Alerts for anomalous behavior (mass viewing/export, repeated failed logins).

**Supply chain and ML**
- SAST, dependency scanning, container image scanning and secret scanning in CI; SBOM per release; signed container images and release bundles.
- Minimal, non-root, read-only container images.
- **Models are loaded only from signed, hash-verified ONNX/safetensors artifacts. Never load pickle-based model files.**
- Labeling happens **inside the controlled environment**; annotators see only field crops needed for the task, never full documents unless necessary; their access is audited.

**Operations and support**
- No standing vendor access to production. Remote support only through bank-controlled, recorded sessions.
- Support diagnostics via a **PII-scrubbed diagnostic bundle** the bank exports and reviews.
- Incident response and breach-notification runbook aligned with the ordinance.

### 5.3 Security gates per phase
| Phase | Gate |
|---|---|
| 0 | Threat model (STRIDE) written; CI security scans blocking; secrets management in place; data-handling procedure approved |
| 1 | AuthN/AuthZ, audit log, file-safety checks and encryption implemented and tested; internal security review |
| 2 | Model artifact signing and verification; PII-free logging verified by automated tests |
| Demo | Model artifact signing and verification; PII-free logging verified by automated tests; no field auto-accepted |
| 3a | **Third-party penetration test** and remediation; BB ICT Guideline control mapping complete; DR and backup encryption tested; security documentation pack ready for a bank's review |
| 3b | Bank security sign-off at the first customer |
| 4 | Training-data lineage, consent flags and deletion workflow verified |
| 5–7 | Threat model updated for each new document type, deployment tier and model type |

---

## 6. Performance and optimization (budgets from day one, tuning later)

Optimization is not a later phase: **budgets are set and measured from Phase 1**, and tuning happens whenever a budget is missed. Don't optimize without measurements.

### 6.1 Provisional performance budgets (Tier S reference hardware: our own server to a typical bank spec, measured in Phase 0; checked again on the first customer's hardware)
| Budget | Provisional target |
|---|---|
| Machine processing time per AOF (all pages, excluding human review) | p95 ≤ 30 s |
| Sustained throughput | bank's peak daily volume processed within business hours with **2× headroom** |
| Verification UI: next field/document ready after submit | p95 ≤ 300 ms (pre-fetch the next items) |
| API response for status/result queries | p95 ≤ 200 ms |
| Memory per worker | fits the reference server alongside DB and storage |

### 6.2 Optimization rules
- Per-stage timing and resource metrics in traces from Phase 1; a performance test suite runs in CI and **fails on >10% regression** against the baseline.
- Model optimization (INT8 quantization, graph optimization, OpenVINO on Intel CPUs, batching fields per page) is allowed only with an **accuracy regression check** on the golden set.
- Run cheap stages first and skip expensive ones when possible (empty-field detection before recognition; checkbox fill ratio before any model).
- Image handling: keep originals, store derived images compressed, and generate review crops on demand or cache them.
- Database: index for the review queue and reporting queries; partition large audit and event tables by time.
- Storage lifecycle: retention-driven tiering and purge.
- **Operator productivity is the biggest cost lever**: keyboard-only review, field grouping, pre-fetching and good ordering of review items matter more than raw model speed.

---

## 7. Phases

Each phase lists goal, scope, exit criteria and research. Timelines are omitted; the agent estimates them in each phase plan.

### Phase 0 — Foundations, data and evaluation

**Goal:** a secure, reproducible engineering base and a way to *measure* everything that follows.

**Scope**
- Repository structure following the module boundaries in 2.1; CI/CD with quality, security and license gates; SBOM; secret management.
- Threat model; data-handling procedure for sample forms; anonymization/synthetic-replacement pipeline.
- Labeling workflow: field-level transcription inside the controlled environment, with double annotation on a subset to measure label quality.
- **Golden test set:** frozen, versioned, hand-filled AOFs with ground truth, **split by writer, not randomly**. v3: built from our own handwriting collection (§0.2) on public blank bank forms, in our own controlled environment. A customer's real forms form a separate, customer-specific golden set later.
- **Evaluation harness:** one command reporting the metrics in Section 8 plus performance numbers.
- Synthetic data generator skeleton (values rendered into blank forms with scan degradations).
- Reference hardware: v3: our own server to the Tier S spec; performance budgets confirmed on it.

**Exit criteria:** CI green with blocking security and license scans; golden set (from the collection) and labeling guide in place; baseline evaluation report on collected data; Phase 0 security gate passed; Phase 1 plan approved.

**Agent research:** labeling tools; synthetic handwriting generation; anonymization; dataset licenses; maintained S3-compatible storage options and queue options (ADRs).

---

### Phase 1 — Human-first capture loop (minimal ML)

**Goal:** operators process AOFs end to end, typing every value, with full audit and export. This delivers value and starts generating training data.

**Scope**
- Ingestion: upload UI, API, watched folder; multi-page PDF/TIFF; batches.
- File safety checks and image QA at intake (resolution, blur, skew, cropping, blank pages).
- Preprocessing; keep originals.
- Form identification: QR/barcode first, fallback anchor/classifier matching; unknown forms go to a queue.
- Registration to the Form Definition's reference image, with an alignment-quality score; failures are routed.
- Field cropping from the Form Definition; photo and signature crops stored with presence detection.
- **Verification UI:** field crop beside input, keyboard-first, queues, per-field and per-document views, supervisor reassignment, i18n-ready strings.
- Export: JSON/CSV + REST/webhook.
- AuthN/AuthZ, maker-checker for config changes, tamper-evident audit log, encryption.
- First Form Definitions (v3: the demo AOF and at least two public bank AOFs) via an internal (engineer-facing) tool.
- Performance instrumentation per stage.

**Exit criteria (v3):** our hired operators process collected forms end to end on our reference server; alignment success rate and handling time measured, the latter against the same operators' timed manual keying; Phase 1 security gate passed; performance budgets met on the reference server.

**Agent research:** robust registration for scanned forms; image quality assessment; verification UI ergonomics; form redesign recommendations for the bank.

---

### Phase 2 — Automation: recognition, validation, calibrated routing

**v4:** the demo release delivers the first recognizers and pre-filled values (`docs/plans/demo.md`). Calibration, auto-acceptance and the exit criteria below follow.

**Goal:** meet the provisional (then agreed) accuracy targets with the highest automation rate possible on the supported AOFs, including one held out of training and calibration.

**Scope**
- Recognizers behind the plugin interface: checkbox/radio state; character-box fields (digits, uppercase); free handwritten English lines; printed English; **script/emptiness detector** (Bangla routed to humans).
- Constrained decoding and lexicon/master-data matching per field.
- Normalizers and validators for the AOF (agent drafts rules with the bank: NID formats, mobile number format, dates, age rules, required fields, cross-field checks).
- **Confidence calibration** on held-out data and **threshold derivation from accuracy targets** per field type.
- Routing: threshold, mandatory review, random QA sampling, double verification for critical fields.
- Pre-filled values in the verification UI.
- Signed model artifacts; model optimization for CPU within performance budgets.

**Exit criteria (v3):** on the collected golden set, critical fields meet their accuracy targets, including on at least one **form layout held out of training and calibration** (a PoC is always a new form; sizes in `docs/data/handwriting-collection.md` §9); automation, with and without Bangla fields, calibration error and handling time reported; no critical field auto-accepted without passing validators; Phase 2 security gate passed. The shadow run on live data moves to 3b.

**Agent research:** current open models for handwritten English line recognition and printed OCR suitable for CPU (as of mid-2026, the PP-OCRv6 family and TrOCR-style models are starting candidates; benchmark them against newer options); boxed-handprint character classifiers; calibration for sequence recognizers; selective prediction methods.

---

### Phase 3 — Market readiness (3a) and first customer go-live (3b) (end of MVP)

**v4:** fast onboarding of a new form, the Bangla UI and a first portable install move into the demo release. The rest of 3a is done on the triggers in ADR 0043, and always before 3b goes live.

**Goal:** a deployable, supportable product ready for an RFP and a PoC (3a), then live at the first customer (3b).

**Scope 3a (no bank needed)**
- **Generic integration:** the `Exporter` adapters (file drop, REST, webhook, pull API) plus a database-staging adapter and a documented adapter interface for core banking / onboarding systems.
- **Identity providers banks commonly run**, tested against our installation: at least Microsoft AD FS and Entra ID over OIDC, besides Keycloak.
- Minimal admin console: users/roles (via IdP), routing policies, accuracy targets, retention rules, all behind maker-checker.
- Reporting: throughput, automation, accuracy (machine and per operator), backlog, SLA.
- Tier S/M deployment: HA, encrypted backups, disaster recovery with provisional RPO ≤ 15 min, RTO ≤ 4 h, tested on our own servers.
- Offline installer, upgrade and rollback tooling; basic offline license key and page-volume metering.
- **Fast onboarding of a new form** (moved forward from Phase 5): from a blank form to a published Form Definition within an agreed time, at least by an engineer with the internal tool.
- **Bangla UI translation** (moved forward from Phase 6).
- **PoC kit:** a portable install on our server, a runbook for running the PoC on a bank's premises, and a report template showing per-field results on the bank's forms with no data leaving the site.
- **RFP response pack:** security documentation, BB ICT Guideline control mapping, third-party penetration test report and remediation, architecture, compliance statements, and results on collected data, labelled as such (§0.2).
- Operator, admin, integration and installation documentation; support runbooks; diagnostic bundle.

**Exit criteria 3a:**
- installed from the offline bundle on a clean reference server;
- DR test documented;
- upgrade and rollback tested;
- penetration test findings remediated;
- **PoC rehearsal:** a public bank form kept back for it (not the Phase 2 held-out form; no Form Definition, training or evaluation before) is onboarded within the agreed time, and per-field results are reported on collected forms of it;
- RFP pack complete.

**Scope 3b (after contract award)**
- The customer's core banking adapter.
- The customer's IdP.
- A customer golden set from their real forms, inside their environment.
- A shadow run on live traffic.
- Their volumes and hardware.

**Exit criteria 3b:** running in the customer's environment; customer security sign-off; quality targets met on live traffic.

**Agent research:** HA patterns for the chosen stack on bank infrastructure; core banking systems and integration methods common in Bangladesh; bank RFP and security review checklists; how Bangladeshi bank tenders run technical evaluation and PoCs.

---

### Phase 4 — Learning loop and MLOps

**Goal:** the system improves from daily use, safely.

**Scope**
- Correction capture → curated training data with consent flags, anonymization, de-duplication and lineage; label quality from double-verification disagreements.
- Reproducible training pipelines; model registry with lineage (data + code + metrics).
- **Promotion gates:** beat the current model on the golden set with no critical-field regression; shadow mode on live traffic; maker-checker approval; one-click rollback.
- QA sampling dashboard and periodic **threshold recalibration** from QA outcomes.
- Drift monitoring (image quality, form-version mix, confidence distributions, automation and error rates by branch/scanner).
- Signed offline update bundles for air-gapped sites.

**Exit criteria:** one full retrain → evaluate → shadow → promote cycle with measured improvement; rollback tested; drift alerts working; Phase 4 security gate passed.

**Agent research:** on-prem/air-gapped MLOps patterns; active learning; signed artifact distribution.

---

### Phase 5 — More document types and more banks

**Goal:** expand coverage without re-architecture.

**Scope**
- **No-code Form Definition designer** (draw regions, set types/rules, test on samples, version, publish with maker-checker). Fast engineer onboarding comes first, in 3a.
- Document classifier for mixed batches; multi-page assembly rules.
- More fixed forms (other banks' AOFs, KYC updates, loan applications).
- **Semi-structured / variable-layout documents** (e.g. NID card images, utility bills, trade licences) via layout-aware/neural extraction plugins.
- Table extraction where needed; cross-document validation (e.g. form name vs NID name).
- Per-bank configuration packs; multi-tenant deployments where a customer needs them, with isolation tests.

**Exit criteria:** a new fixed form onboarded by a non-developer within an agreed time; at least one variable-layout document type meeting its accuracy target.

**Agent research:** layout analysis and key-information-extraction models; open document-parsing models and licenses (use leaderboards such as OmniDocBench as a shortlist only; evaluate on our data).

---

### Phase 6 — Bangla

**Goal:** Bangla printed, then Bangla handwritten, as first-class languages.

**Scope**
- **6a Printed Bangla:** recognizer plugin; Bangla-aware normalization (NFC, conjuncts/যুক্তাক্ষর, vowel signs, hasanta, ZWJ/ZWNJ); mixed Bangla-English fields.
- **6b Handwritten Bangla:** constrained fields first (digits, boxed characters, dates), then free handwriting.
- Metrics on **grapheme clusters**, not code points.
- Bangla lexicons/master data (districts, upazilas, names); bilingual name matching (English name on form vs Bangla name on NID).
- Bangla input for operators (the Bangla UI translation moves to 3a). Bank RFPs already ask for Bangla and English OCR, so printed Bangla may move earlier too: decided per RFP evidence.
- The handwriting collection (§0.2) gathers Bangla fields from the start, for 6a and 6b.

**Data strategy (agent to confirm licenses):** the ICT Division-associated gold-standard Bangla OCR corpus (reported 4M+ annotated images), academic datasets (BanglaLekha, Bengali.AI and newer 2025–26 sets), synthetic rendering with OFL Bangla fonts, and production corrections from earlier phases.

**Note:** as of mid-2026, PP-OCRv6's official multilingual models cover Chinese, Japanese, English and Latin-script languages, not Bengali, so expect to fine-tune or train Bangla recognizers. Recent research (e.g. unified printed + handwritten Bangla models) exists; check code and license availability.

**Exit criteria:** Bangla field types meet accuracy targets on a Bangla golden set; Bangla fields no longer default to human routing.

---

### Phase 7 — Government scale and unstructured documents

**Goal:** high-volume government work: older and degraded documents, variable layouts, back-file digitization.

**Scope**
- Tier L deployment: GPU workers, dedicated inference serving, batch throughput optimization.
- On-prem VLM/document-parsing plugins for unstructured and degraded documents, with guardrails (never sole authority for critical fields; prompt-injection defenses).
- Searchable archival output (e.g. PDF/A with text layer) and full-text search.
- Stamps, seals, signatures, tables, multi-column layouts; Bangla calendar dates.
- Large-scale batch management and SLA reporting; government security compliance.

**Exit criteria:** defined by the first government engagement.

**Agent research:** current on-prem VLM/document-parsing models, hardware needs, hallucination behavior on numeric and identity fields, licenses.

---

## 8. Metrics (define once, use everywhere)

| Metric | Definition | Why it matters |
|---|---|---|
| **Field accuracy** | % of fields whose final machine value exactly equals ground truth (after normalization) | What customers buy |
| **Automation (skip) rate** | % of fields auto-accepted without human touch | Cost saving |
| **Accuracy of auto-accepted fields** | Field accuracy restricted to auto-accepted fields | Must meet the target |
| **STP rate** | % of documents with zero human touches | Headline efficiency |
| **CER / WER** | Character / word error rate (grapheme-based for Bangla) | Model development |
| **Calibration error (ECE)** | Gap between predicted confidence and observed accuracy | Trustworthy routing |
| **Average handling time** | Human seconds per document / per field | Operator productivity |
| **Operator accuracy** | Accuracy of human-entered values, from QA and double verification | Final data quality |
| **Throughput and latency** | Pages per hour; p50/p95 per stage and end to end | Capacity planning |

Always report **per field type and per critical field**, never only averages.

---

## 9. Agent workflow and human approval gates

**Workflow**
- Small, focused pull requests with tests; every PR passes CI (tests, type checks, lint, security, license, performance).
- Every new module starts from its interface and tests.
- Database changes only through versioned, reversible migrations.
- Update docs and ADRs in the same PR as the change they describe.
- The agent merges routine PRs once every CI check passes. The human merges PRs that touch anything in the list below, spending, this plan or `CLAUDE.md`.

**Human approval gates (stop and ask)**
- Each phase plan before the phase starts.
- Any copyleft/source-available dependency, research-only dataset or model.
- Changes to the fixed decisions in Section 2.
- Accuracy targets, critical-field lists and business rules.
- Anything touching real customer data, security controls or the threat model.
- Model promotion to production and threshold changes (in addition to in-product maker-checker).

---

## 10. Cross-cutting quality practices

- **Testing:** unit tests per stage; golden-image regression tests for preprocessing and alignment; property-based tests for validators/normalizers; plugin contract tests; end-to-end tests on sample batches; load and soak tests before a PoC or go-live; security tests (authorization, file fuzzing of the intake path).
- **No silent failures:** every page leaves the pipeline as a result or a routed exception with a reason.
- **Documentation:** ADRs, phase plans, OpenAPI reference, operator/admin/install guides, security docs, runbooks.
- **Privacy by design:** synthetic fixtures only; production data never leaves the customer environment.

---

## 11. Open questions for the human

1. ~~Pilot bank, AOF version(s), number of sample forms, data-sharing terms (Phase 0).~~ v3: replaced by the handwriting collection (§0.2, ADR 0042). Who runs it, the first bank forms and the staged budget were chosen on 2026-12-29 (`docs/data/handwriting-collection.md` §11). Open: **the amounts, a named engineer for the controlled environment, and the consent terms after legal review.**
2. Confirm provisional quality targets (2.6) and the critical-field list (Phase 2). v3: provisional on collected data; the first customer confirms them in 3b.
3. Can the bank add QR codes or redesign the form (Phase 1)? v3: asked of the first customer; `docs/bank/form-recommendations.md` goes into the RFP pack.
4. Reference hardware, OS, container platform, storage and IdP available at the bank (Phase 0). v3: our reference server (approved 2026-11-30); the customer's in 3b.
5. Core banking system and integration method (Phase 3b).
6. Operator team size, daily and peak volumes, RPO/RTO requirements. v3: assumed for 3a (provisional RPO/RTO in Phase 3), confirmed by the first customer.
7. Commercial model (per page, per seat, license) to shape metering (Phase 3a).
8. **Where model training runs** (affects Phases 2 and 4): training needs GPUs, but real bank data can't leave the bank. Options: (a) a GPU training server inside the bank, (b) training in your own secured lab on collected/synthetic data only, (c) a mix, with base models trained in your lab and fine-tuned inside the bank. v3: collected data makes (b) workable for base models, within the volunteers' consent, but our lab then needs a GPU training machine before Phase 2 (the reference server has none). The decision for bank data is still open. The agent must not assume an answer.
9. ~~May collected data ever enter cloud sessions?~~ **Decided 2026-12-29: no.** Only aggregate reports and synthetic-replacement derivatives leave the controlled environment (`docs/security/data-handling.md` §12).
10. **Target customers for 3a:** the first bank forms are chosen (question 1). Open: whether to approach smaller institutions or partners alongside (§0.2).

---

## 12. References (starting points; verify current versions)

- Hyperscience: accuracy, automation, auto-thresholding — https://help.hyperscience.ai
- ABBYY FlexiCapture: document definitions and verification — https://docs.abbyy.com/flexi-capture
- AWS Amazon Augmented AI (human review routing) — https://aws.amazon.com/augmented-ai/
- Azure Document Intelligence: confidence scores; template vs neural models — https://learn.microsoft.com/azure/ai-services/document-intelligence/
- PaddleOCR (PP-OCRv6, PaddleOCR-VL) — https://www.paddleocr.ai
- OmniDocBench — https://github.com/opendatalab/OmniDocBench
- Gold Standard Bangla OCR Dataset (EMNLP 2023 Industry Track) — https://aclanthology.org/people/hasmot-ali
- BornoDrishti, unified Bangla OCR (EACL 2026 Industry Track) — https://preview.aclanthology.org/credits/2026.eacl-industry.20
- Bangladesh Bank Guideline on ICT Security v4.0; Guidelines on Cloud Computing (2023) — https://www.bb.org.bd
- Personal Data Protection Act 2026 (Bangla text) — http://bdlaws.minlaw.gov.bd/act-print-1692.html
- OWASP ASVS — https://owasp.org/www-project-application-security-verification-standard/
- MinIO Community Edition status (2025–26) — https://github.com/minio/minio
- Valkey (BSD-licensed Redis fork) — https://valkey.io
