# Phase 0: Foundations, data and evaluation (low-level plan)

| | |
|---|---|
| **Status** | **Approved** by the human on 2026-11-24. **Phase 0a complete** (all 13 steps, PRs #1–#15). **Phase 0b redefined on 2026-11-30** (BUILD_PLAN v3, ADR 0042): it runs on our own handwriting collection and reference server, not a pilot bank. The revised steps 14–17 (§12) were approved by the human on 2026-12-29. |
| **Plan version** | 0.1 (2026-11-24) |
| **Source** | `docs/BUILD_PLAN.md`: §7 Phase 0, plus §1, §2, §5.3, §6 and §8 |
| **Open inputs** | §2 items 4, 5 and 8, replaced in v3 (see each row); what is still needed is in `docs/data/handwriting-collection.md` §11. |

---

## 1. Summary

Phase 0 builds the engineering base and the measuring instruments: a repository with enforced module
boundaries, CI with blocking quality, security and license gates, a threat model, draft versions of the two
schemas everything else depends on (Form Definition and canonical result), a synthetic data generator, an
evaluation harness that reports every metric in BUILD_PLAN §8, and the labeling and golden-set workflow
for real forms.

Phase 0 has two halves because of where data may live:

- **0a: in this repository and cloud sessions.** Uses synthetic data only. Covers tooling, CI, security
  baseline, schemas, synthetic generator, evaluation harness, labeling tooling and performance harness. I
  can build all of 0a without bank data.
- **0b: inside the controlled environment** (the bank's site or your secured lab, see §2). Uses real
  forms. Covers anonymization, labeling, the frozen golden set and the baseline report on real data. The
  code comes from 0a; the work runs where the data is. It cannot run in a cloud session.

---

## 2. Inputs needed from you

These block parts of Phase 0. Items marked **Blocks 0a** must be answered before I start; the rest can
arrive during the phase.

| # | Question | Why it matters | Blocks |
|---|---|---|---|
| 1 | Approve this plan (or tell me what to change). | BUILD_PLAN §1 rule 4. | **Answered 2026-11-24:** approved. |
| 2 | Is GitHub Actions acceptable for CI? Is the repo private? | CI design. Some scanners (e.g. CodeQL) are free only for public repos or need GitHub Advanced Security on private ones. | **Answered 2026-11-24:** GitHub Actions approved. The repo is private, so CodeQL is not used; SAST uses Bandit and ruff's security rules. |
| 3 | Approve the license policy additions in §5.3 (weak-copyleft MPL/LGPL build tools; whether CI-only tools follow the same rules as shipped code). | BUILD_PLAN §1 rule 5. Affects the scanner and secrets-manager choices. | **Answered 2026-11-24:** weak copyleft allowed for development tools that are never shipped or modified; PSF-2.0 added to the allowlist (ADR 0013). |
| 4 | Pilot bank, AOF version(s), number of sample forms, data-sharing terms (open question 1). | Defines the golden set and labeling work. | **v3 (2026-11-30):** replaced by our handwriting collection on public blank bank forms (`docs/data/handwriting-collection.md`). |
| 5 | **Where real data is handled**: at the bank, in your secured lab, or both. This is related to open question 8 (training location). | Labeling, golden set and the baseline report run there. Determines how 0b code is deployed. | **v3:** our own secured lab, for collected data (`docs/security/data-handling.md` §12). Bank data later: the customer's environment. |
| 6 | Golden set size (my proposal is in §11; it follows from the statistics needed to prove 99.5% accuracy). | Determines labeling effort and bank sample size. | **Answered 2026-11-24:** §11 proposal approved (v1 about 300 forms; v2 at least 1,500 test + 1,000 calibration before the Phase 2 exit). |
| 7 | How the golden set is anonymized (options in §4.9). Real handwriting is what we are testing, so full anonymization destroys its value. | Legal and privacy decision under the PDPO 2025 (since repealed and replaced by the Personal Data Protection Act 2026). | **Answered 2026-11-24:** pseudonymization as in §4.9 (handwriting kept, photos and signatures masked, stays in the controlled environment); synthetic-replacement derivatives allowed per approved batch. |
| 8 | Reference hardware, OS, container platform, storage and IdP at the bank (open question 4); daily and peak volumes, operator count (open question 6). | Confirms the performance budgets in §6.1 of the build plan. | **v3:** our own reference server to the §4.10 spec (purchase approved in principle 2026-11-30); volumes assumed until the first customer. |
| 9 | May the pilot bank's *blank* AOF (no customer data) be committed to the repository? | If not, the repo uses a fictional demo form (my default) and the real template lives in the controlled environment. | **Answered 2026-11-24:** default kept: the repository uses the fictional demo form; the bank's blank form stays in the controlled environment. |

---

## 3. Repository structure

One monorepo. The Python backend is a single installable package with one subpackage per module from
BUILD_PLAN §2.1. Boundaries are enforced by `import-linter` contracts in CI: a module may import another
module only through that module's public `api` submodule, and the `core` kernel imports nothing else.

```
ocr-icr/
├── CLAUDE.md                     # agent operating rules (short; points to docs)
├── docs/
│   ├── BUILD_PLAN.md             # strategic plan (source of truth)
│   ├── plans/phase-N.md          # per-phase low-level plans
│   ├── adr/NNNN-title.md         # architecture decision records (+ 0000-template.md)
│   ├── licenses.md               # every dependency, model, dataset, font, tool
│   ├── security/                 # threat model, data-handling procedure, BB ICT mapping (Phase 3)
│   └── data/                     # labeling guide, golden-set spec, dataset cards
├── backend/
│   ├── pyproject.toml
│   ├── src/ocricr/
│   │   ├── core/                 # shared kernel: config, tenancy, IDs, schemas, storage + queue
│   │   │                         #   interfaces, audit primitives, logging with PII scrubbing
│   │   ├── ingestion/  pipeline/  recognition/  validation/
│   │   ├── review/  export/  admin/  ml/
│   │   ├── api/                  # FastAPI app; routers delegate to modules (Phase 1)
│   │   └── worker/               # worker entry point (Phase 1)
│   ├── migrations/               # Alembic (Phase 1)
│   └── tests/
├── frontend/                     # React + TypeScript + i18n skeleton (Phase 1; folder reserved)
├── tools/
│   ├── synthgen/                 # synthetic form generator (package)
│   ├── evalharness/              # evaluation harness (package)
│   └── labeling/                 # labeling import/export, agreement metrics
├── forms/
│   └── demo-aof/                 # fictional demo AOF: Form Definition + blank template (synthetic)
├── deploy/
│   └── compose/                  # dev stack (Postgres etc.); Helm later
└── .github/workflows/
```

`tools/` packages depend on `ocricr.core` for the schemas, but they are not included in the runtime
container image.

**Toolchain (each choice is checked for license before adoption and recorded in `docs/licenses.md`):**
`uv` for Python environments and lockfiles; `ruff` for lint and formatting; `mypy --strict` or `pyright`
for type checks (I will pick one and record it in an ADR); `pytest` with `hypothesis` for property tests;
`pnpm` + Vite for the frontend when it starts in Phase 1. Python version: the newest 3.x release for which
ONNX Runtime, the OpenVINO execution provider, PyTorch and OpenCV all publish wheels (recorded in an ADR;
it may lag the newest CPython release).

---

## 4. Components

### 4.1 CI/CD and supply-chain gates

All jobs are blocking on pull requests to `master`. Third-party actions are pinned by commit SHA.

| Gate | Candidate tools (licenses to be verified) | Notes |
|---|---|---|
| Lint, format, types | ruff, mypy/pyright, eslint, tsc | |
| Tests and coverage | pytest, coverage; vitest later | Coverage floor set per module; ratchets up only |
| Module boundaries | import-linter | Contract per module |
| SAST | Bandit; Semgrep CE or CodeQL | Semgrep's engine and rule licenses need checking (§5.3); CodeQL depends on repo visibility (§2 item 2) |
| Dependency vulnerabilities | pip-audit, OSV-Scanner; npm audit later | |
| Secret scanning | gitleaks (CI and pre-commit) | |
| Container scanning | Trivy | Once the first image exists |
| SBOM | Syft (CycloneDX) | Generated per build; attached to releases |
| License gate | Custom check over the lockfiles against an allowlist in `licenses/policy.toml` | Fails on any license not on the allowlist or not approved in `docs/licenses.md` |
| Signing | cosign (key-based, so verification works offline at banks) | Set up in Phase 0 for images; model signing in Phase 2 |
| Performance | Benchmark job (see §4.10) | Fails on more than 10% regression; noisy shared runners are a known risk (§10) |
| Synthetic-only data guard | Check that rejects image or PDF fixtures in the repo that lack a `synthetic` provenance manifest | Enforces rule 8 mechanically |

Dependency updates via Dependabot, grouped weekly.

### 4.2 Security baseline (Phase 0 security gate)

- **Threat model** in `docs/security/threat-model.md`: STRIDE over a data-flow diagram of the target
  architecture (§4 of the build plan), covering intake of untrusted files, the review UI, export, model
  artifacts, the labeling environment and the support/diagnostics path. Each threat has an owner phase and
  a mitigation status. Updated whenever a phase adds a component.
- **Secrets management.** In the repo and CI: no secrets in code, gitleaks in CI and as a pre-commit hook,
  `.env.example` with placeholder values only, CI secrets in GitHub encrypted secrets. Runtime secrets
  manager for installs (needed in Phase 1): candidates are OpenBao (MPL-2.0, needs approval, see §5.3),
  Kubernetes Secrets with encryption at rest, or the bank's own vault/HSM. HashiCorp Vault is under the BSL
  (source-available) and is excluded. Decided by ADR.
- **Data-handling procedure** in `docs/security/data-handling.md`, for your approval: who may receive
  sample forms, where they are stored, encryption, access logging, retention and destruction, what may
  leave the controlled environment (only aggregate metrics and anonymized derivatives), and incident
  handling.
- **PII-safe logging** in `ocricr.core`: a structured JSON logger that accepts only typed, allowlisted
  fields. Free-form strings that could carry document text are rejected. Tests check this from day one.

### 4.3 Draft core schemas (v0)

The synthetic generator and evaluation harness need these, so they are drafted now and frozen in Phase 1.
They are Pydantic models that export JSON Schema, versioned with semver.

- **Form Definition v0** (YAML on disk): document type, version, identification hints (QR payload,
  anchors), pages with reference image and size, and fields. Each field has a name, page, region, field
  type (char-box, text line, checkbox/radio, date, signature/photo presence, table), charset/script,
  normalizers, validators, verification policy, accuracy target, criticality and PII class.
  **Open design point, decided by ADR:** the coordinate system. My proposal is millimetres relative to
  page-anchor points, because it is independent of DPI and survives rescans at different resolutions.
- **Canonical result schema v0**: document → pages → fields → values, with confidence at each level
  (document type, page, field location, value, character), top-k alternatives, provenance (model ID,
  version and hash; Form Definition ID and version; stage), field and document state (§2.5 of the build
  plan), and a review history slot.
- **Dataset manifest v0**: dataset ID and version, split, items (opaque IDs only, never names or
  identifiers taken from documents), content hashes, the writer/branch grouping key, provenance
  (`synthetic` or `real-controlled`) and the labeling-guide version.

Each schema has round-trip tests, a JSON Schema export checked into `docs/`, and a compatibility test
that later versions must pass.

### 4.4 Fictional demo AOF

A fictional bank account opening form ("Demo Bank"; no real bank's name, branding or layout) designed
from a typical Bangladeshi AOF's field set: name, parents' names, DOB, NID, mobile, address, account type
checkboxes, nominee block, photo and signature boxes, a QR code, and both char-box and free-text fields.
It has a Form Definition, a blank template rendered to a 300 DPI image, and a printable PDF. It exercises
every field type in the schema and serves as the test bed until the real pilot form is available inside
the controlled environment.

### 4.5 Synthetic data generator (`tools/synthgen`)

Command: `synthgen --form forms/demo-aof --n 1000 --seed 42 --out <dir>`. It is deterministic for a given
seed and form version.

1. **Values:** per-field generators driven by the Form Definition (names, dates, NID-like and mobile-like
   numbers following configurable patterns, addresses, checkbox states, empty optional fields). Bank
   format rules are drafted, not assumed; real formats are confirmed with the bank in Phase 2.
2. **Rendering:** handwriting-style fonts under OFL (each font listed in `docs/licenses.md`), with
   per-character jitter, baseline drift, size variation, ink colour and pressure. Printed fields use
   standard fonts. The renderer is a plugin, so a learned handwriting synthesizer can be added later (to
   be researched).
3. **Edge cases (BUILD_PLAN §4.4)** at configurable rates: strike-throughs, overwritten characters,
   writing outside boxes, ticks/crosses/scribbled checkboxes, Bangla text in English fields, stamps over
   fields, blank duplex backs, attachment pages, wrong page order, mixed form versions.
4. **Scan degradation:** skew, rotation, scale and translation, DPI resampling, blur, noise, JPEG
   artefacts, uneven lighting, bleed-through, ADF streaks. Candidate library: Augraphy (license to be
   verified), plus our own OpenCV operations.
5. **Output:** page images, ground truth in the canonical result schema, and a dataset manifest marked
   `synthetic`.

Synthetic data is for development and pre-training; **no accuracy claim is ever based on it.** The
report labels synthetic results as such.

### 4.6 Evaluation harness (`tools/evalharness`)

Command: `evalharness run --dataset <manifest> --predictions <results-dir> --out <report-dir>`.
`evalharness pipeline` runs a configured system over a dataset and then evaluates it.

**Inputs:** ground truth and predictions, both in the canonical result schema. Predictions include
confidence and a routing decision (`auto_accepted` or `needs_review`) per field.

**Metrics (BUILD_PLAN §8)**, always reported per field type, per critical field and overall:

- Field accuracy (exact match after the field's normalizers), automation rate, accuracy of auto-accepted
  fields, and STP rate.
- CER and WER, computed on **grapheme clusters** from the start so Bangla needs no rework.
- Calibration: ECE, reliability diagrams, and **risk-coverage curves** (accuracy versus automation as
  the threshold moves). Phase 2 threshold derivation uses these.
- **Confidence intervals on every accuracy figure** (Clopper-Pearson). A target is shown as met only when
  the lower bound clears it, not the point estimate (see §11 for why this drives golden set size).
- Performance: per-stage and end-to-end p50/p95 latency, pages per hour, peak memory.
- Handling time and operator accuracy: the report has slots for these, filled from review-event logs
  once Phase 1 exists.

**Outputs:** `report.json` (machine-readable, compared in CI) and `report.html` (human-readable, with
per-field tables and charts). It also supports a **diff mode** between two runs, which the Phase 4
promotion gate will use.

**Baselines in Phase 0:** (a) an oracle and a null system, to validate the harness itself; (b) at least
one off-the-shelf CPU OCR engine run on the synthetic set, to exercise the full path and give a first
reference number. This is not the model selection for Phase 2.

The harness never prints field values for real data, in its report or its logs. Error analysis on real
data shows crops and values only in the controlled environment's viewer.

### 4.7 Labeling workflow (`tools/labeling` + `docs/data/labeling-guide.md`)

- **Task design:** annotators see one **field crop** plus the field's name and type, never the full
  page (§5.2 of the build plan). They transcribe exactly what is written, using markers defined in the
  guide for illegible, struck-through, empty, out-of-box and wrong-script content.
- **Labeling guide:** the transcription rules above plus case, spacing, punctuation, dates as written
  versus normalized, and checkbox states. It is versioned, and each label records the guide version.
- **Double annotation** on at least 10% of items (100% for the golden test split), with adjudication of
  disagreements. Agreement is reported as exact match and CER per field type; this measures label
  quality.
- **Tool choice by ADR.** Candidates are Label Studio Community Edition (Apache-2.0) and CVAT (MIT),
  against a small custom crop-transcription page. The custom page is attractive because the Phase 1
  verification UI does nearly the same job and access control and audit are ours, but it costs more now.
  Whichever tool is chosen must run fully offline inside the controlled environment with audited access.
- Field cropping for labeling uses Form Definition regions plus a simple alignment step. Its quality is
  not critical yet, because annotators can flag bad crops.

### 4.8 Golden test set and dataset versioning

- **Splits by writer/branch, never random.** The grouping key is the branch plus the account officer
  where known. At many Bangladeshi branches the officer, not the customer, fills the form, so the officer
  is often the real "writer". Splits: `test` (frozen golden set), `calibration` (held out, for confidence
  calibration in Phase 2) and `dev`. No group appears in two splits; CI checks this on the manifest.
- **Versioning:** manifests (opaque IDs and hashes) may live in git. Images and labels stay in the
  controlled environment's storage. A version is immutable once frozen; changes create a new version
  with a changelog. Tool choice (e.g. DVC, Apache-2.0, versus plain content-addressed manifests) by ADR.
- A **dataset card** per version: source, collection dates, branches, form versions, anonymization
  applied, label-quality figures, known gaps.

### 4.9 Anonymization and synthetic replacement (code in 0a, runs in 0b)

Two operations, used for different purposes:

1. **Pseudonymization of the golden set:** strip file metadata, replace identifiers with opaque IDs, and
   mask photo and signature regions (which the MVP does not need to read). The handwriting in text fields
   is kept because it is what we measure. The set stays inside the controlled environment under access
   control.
2. **Synthetic replacement** to make shareable derivatives: erase handwriting in each field region and
   render synthetic values in its place, keeping the real form, scan and background. This is useful for
   layout and alignment work outside the controlled environment, but not for measuring ICR accuracy.

Whether pseudonymization (1) is acceptable for the golden set, and who may access it, is your decision
(§2 item 7).

### 4.10 Performance harness and reference hardware

- A benchmark suite (micro benchmarks per stage plus an end-to-end run over a fixed synthetic batch)
  produces `perf.json`. Phase 0 has only stub stages, so its numbers are a harness baseline, not product
  numbers.
- **Proposed Tier S reference spec, to confirm with the bank:** a single Intel Xeon server (so the
  OpenVINO execution provider is usable), 16–32 cores, 64 GB RAM, SSD storage, no GPU, Linux. The real
  budgets in §6.1 of the build plan are confirmed against the bank's actual hardware and volumes (§2
  item 8). **v3 (2026-11-30, ADR 0042):** we buy our own server to this spec and confirm the budgets
  on it (step 17); a customer's hardware is checked in Phase 3b.
- CI regression checks compare against a stored baseline. Absolute numbers from shared CI runners or
  cloud sessions are not treated as product performance.

---

## 5. Decisions and evidence

### 5.1 ADRs written during Phase 0

| ADR | Decision | Candidates (licenses verified in the ADR) |
|---|---|---|
| 0001 | Record architecture decisions; ADR template | — |
| 0002 | Monorepo layout and module boundary enforcement | import-linter contracts versus separate packages |
| 0003 | Python version and toolchain | uv, ruff, mypy versus pyright |
| 0004 | Object storage | S3-compatible abstraction with a filesystem backend (fixed); server candidates: SeaweedFS (Apache-2.0), RustFS (Apache-2.0, young project), Ceph RGW (LGPL, needs approval), Garage (AGPL, needs approval), bank-provided S3. MinIO is excluded by BUILD_PLAN §2.2. |
| 0005 | Job queue | PostgreSQL-backed (e.g. Procrastinate, PgQueuer) versus Valkey-backed (e.g. Celery or arq with Valkey). Redis 7.4+ is excluded by BUILD_PLAN §2.2. Leaning towards PostgreSQL for the MVP to avoid one more stateful service at Tier S; evidence in the ADR. |
| 0006 | Form Definition coordinate system and schema versioning | mm relative to anchors versus reference-image pixels |
| 0007 | Labeling tool | Label Studio CE, CVAT, custom |
| 0008 | Dataset versioning | DVC versus content-addressed manifests |
| 0009 | Secrets management (dev, CI, runtime) | OpenBao, Kubernetes Secrets, bank vault/HSM |
| 0010 | Artifact and image signing | cosign key-based versus alternatives |

Each ADR follows BUILD_PLAN §1 rule 3: context, options, evidence, decision, consequences.

### 5.2 Research tasks

From the build plan: labeling tools, synthetic handwriting generation, anonymization, dataset licenses,
storage and queue options. I will also check the current state of these, because my knowledge has a
cutoff and these projects change: maintenance status and licenses of each candidate above, PDF and image
decoding libraries that are safe to ship (for Phase 1; PyMuPDF and Ghostscript are AGPL and therefore
need approval or must be avoided), and handwriting-style fonts under OFL.

### 5.3 License policy additions (need your approval, §2 item 3)

1. `docs/licenses.md` records **build-time and CI tools** in a separate table from shipped components.
   I propose the same approval rule applies to both, but a copyleft tool that is only *run* in CI (and
   never shipped or linked) gets a lighter review.
2. **Weak copyleft (MPL-2.0, LGPL, EPL)** is not on the BUILD_PLAN allowlist. Some candidates use it
   (OpenBao, Ceph, possibly Semgrep). I propose these need case-by-case approval, as rule 5 already says,
   and I will raise each one when it is a serious contender rather than in bulk.

---

## 6. Data model changes

No database yet (Phase 1). The changes are the v0 schemas in §4.3, as code and as exported JSON Schema.

---

## 7. Test plan

- Unit tests for every module created in Phase 0. Property-based tests (hypothesis) for the grapheme
  metrics, normalization and the confidence-interval calculations.
- **Harness self-tests:** an oracle gives 100% accuracy; a null system gives 0% automation; seeded
  error injection gives the expected numbers; hand-computed fixtures check ECE and risk-coverage.
- Synthetic generator: determinism (same seed gives byte-identical output), every field type and edge
  case produced, ground truth matching the rendered content (checked by rendering and cropping).
- Schema round-trip and compatibility tests.
- Split-leakage test on manifests (no writer/branch group in two splits).
- CI tests for the gates themselves: a deliberately bad fixture branch must fail on lint, a planted fake
  secret, a disallowed license and a non-synthetic image.
- Logging test: values passed into log calls do not reach the output.

---

## 8. Security considerations

- No real data in this repo or in any cloud session; the synthetic-only guard in CI enforces this.
- Phase 0 security gate (§5.3 of the build plan): threat model written; CI security scans blocking;
  secrets management in place; data-handling procedure approved by you.
- The labeling environment is the first place real PII is handled: crops only, audited access, no
  internet access, encrypted storage. Its deployment is described in the data-handling procedure.
- The supply chain is controlled from the first commit: pinned dependencies with hashes, SHA-pinned
  actions, SBOM generation and license gating.

---

## 9. Performance impact

No product stages run in Phase 0. The deliverable is the measurement path: the performance harness,
stored baselines and the CI regression check. Budgets are confirmed against the bank's reference hardware
(§2 item 8).

---

## 10. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Bank data access arrives late (v3: replaced by the risk below) | 0b (golden set, real baseline) slips; Phase 0 exit criteria can't be met | Finish 0a fully on synthetic data; keep 0b scripted so it runs quickly once access arrives |
| Handwriting collection slips or yields too few writers (v3) | 0b slips; golden v1 too small | Protocol trial first (wave 0); recruitment through several venues; `handwriting-collection.md` §11 decisions settled early |
| Golden set too small to prove 99.5% | Phase 2 can't show targets are met, only point estimates | Size it from the statistics in §11 now; pool by field type where justified |
| Synthetic data is unrealistic | Models and thresholds tuned on it fail on real scans | Never claim accuracy on synthetic data; use synthetic replacement on real backgrounds; compare distributions with real data in 0b |
| Noisy CI runners make the 10% performance gate flaky | False failures or missed regressions | Relative comparisons on the same runner, repeated runs, and a self-hosted runner later if needed |
| License surprises in tools or fonts | Rework or legal exposure | Automated license gate; every font and dataset recorded before use |
| Label quality | Wrong ground truth hides model errors | Double annotation, adjudication, agreement metrics, versioned guide |
| Over-building in Phase 0 | Delay before user-visible value | Schemas are v0 only; no API, database or UI work until Phase 1 |

---

## 11. Golden set sizing (proposal for §2 item 6)

Proving that a field meets an accuracy target needs enough auto-accepted samples. Using a one-sided 95%
Clopper-Pearson bound:

| Target | Errors observed | Auto-accepted samples needed |
|---|---|---|
| ≥ 99.5% (critical fields) | 0 | ~600 |
| ≥ 99.5% | 1 | ~950 |
| ≥ 99.5% | 2 | ~1,260 |
| ≥ 98% (non-critical) | 0 | ~150 |
| ≥ 99.9% (final, after review) | 0 | ~3,000 |

At around 50% automation, proving one critical field such as NID at 99.5% needs on the order of
**1,200–2,500 forms in the test split**. Pooling fields of the same type (e.g. all digit char-box fields:
NID, mobile, account number, nominee NID) reduces this, if the pooled fields behave alike, which we check.

**Proposal:**

- **Golden v1 (Phase 0):** about 300 forms, all splits, double-annotated test split. Enough to build and
  debug the pipeline and to give a baseline. Not enough for acceptance claims.
- **Golden v2 (before the Phase 2 exit):** at least 1,500 test forms and 1,000 calibration forms, chosen
  across branches and officers. This is what Phase 2 acceptance claims use.

The numbers are estimates and change with the real automation rate and the critical-field list you
confirm in Phase 2.

---

## 12. Work breakdown

**Progress (2026-11-24):** steps 1–13 done in stacked pull requests aradbin/ocr-icr#2 to #15.
Additional ADRs beyond §5.1: 0011–0018 (CI gates, kernel, licence amendments, image libraries,
synthetic generator, evaluation harness, performance check and OCR baseline, registration and
synthetic replacement). All merged into `master`. Approved by the human on 2026-11-24: threat model,
data-handling procedure, ADR 0009 and ADR 0010 key custody; §2 items 6, 7 and 9. Waiting on the pilot
bank: §2 items 4, 5 and 8, and the **[TO FILL]** items of the data-handling procedure.

Each step is one small pull request or a few, each passing CI.

**0a (cloud sessions, synthetic data only)**

1. Repo skeleton, `uv` workspace, ruff, type checks, pytest, pre-commit, CLAUDE.md commands section.
   ADRs 0001–0003.
2. CI gates: SAST, dependency scan, gitleaks, license gate with `docs/licenses.md`, SBOM,
   synthetic-only guard. Gate self-tests.
3. `ocricr.core`: config, IDs, tenant type, PII-safe logger, storage and queue *interfaces* (no
   backends yet).
4. Draft schemas v0 (Form Definition, result, dataset manifest) with JSON Schema export. ADR 0006.
5. Threat model and data-handling procedure drafts (for your review). ADR 0009.
6. Demo AOF: Form Definition, template, printable PDF.
7. Synthetic generator: values and rendering.
8. Synthetic generator: edge cases and scan degradation.
9. Evaluation harness: accuracy, automation, STP, grapheme CER/WER, confidence intervals.
10. Evaluation harness: calibration, risk-coverage, performance metrics, HTML report, diff mode.
11. Performance harness and CI regression job; off-the-shelf OCR baseline on synthetic data.
12. Labeling tooling: crop export, import, agreement metrics, labeling guide. ADRs 0007–0008.
13. Anonymization and synthetic-replacement tools; ADRs 0004, 0005 and 0010 (with research evidence).

**0b (controlled environment, collected data; revised 2026-11-30, approved 2026-12-29)**

Under BUILD_PLAN v3 (ADR 0042), 0b no longer needs a bank. The original steps were: deploy the
labelling tool and collect bank forms; label; freeze golden v1 on real data; confirm hardware with
the bank.

14. **Environment and rehearsal:**
    - set up the controlled environment in our lab (`docs/security/data-handling.md` §3, §12), run by a
      named engineer;
    - deploy the labelling tool and storage;
    - full rehearsal on synthetic batches: pseudonymize, export crops, label twice, check agreement,
      build the manifest, run the evaluation report.

    In the repository, on synthetic data:
    - `synthgen sheets` (instruction sheets with fictional identities, `handwriting-collection.md` §5);
    - the sheet pairing step (§8);
    - the expected-value view for verification, in the labelling tool or the Phase 1 UI, whichever
      costs less (ADR 0007 addendum).
15. **Collection waves 0 and 1** (`handwriting-collection.md` §9): protocol trial, then at least 300
    forms. The trial's timings set the officer sessions, the payment and the quotes for wave 2, which
    needs its own approval. Verification against the sheets with blind double keying on the test split, adjudication,
    and a label-quality report that includes sheet-versus-written differences.
16. **Freeze golden v1** from wave 1; dataset card; baseline evaluation report on collected data
    (labelled as such, BUILD_PLAN §0.2).
17. **Reference server:**
    - buy it and install it to the §4.10 spec;
    - run `perfbench` on it;
    - confirm or amend the budgets in BUILD_PLAN §6.1 with the human.

    Checking them on a customer's hardware moves to Phase 3b.

**Rough estimate:** 0a is about 13 PR groups. Agent work is not the limiting factor; review turnaround is.
With PRs reviewed within a day or two, 0a takes roughly 3–5 weeks of calendar time. 0b depends almost
entirely on bank access and annotator availability. Labeling about 300 forms with double annotation is a
few annotator-weeks.

---

## 13. Exit criteria and how they are measured

| Exit criterion (BUILD_PLAN §7) | Evidence |
|---|---|
| CI green with blocking security and license scans | Branch protection on `master` requires all gates; gate self-tests prove they block |
| Golden set and labeling guide in place | Frozen golden v1 manifest (collected data, v3) and dataset card; labeling guide v1; agreement report |
| Baseline evaluation report | `evalharness` report on golden v1 from collected data (in the controlled environment) and on synthetic data (in the repo) |
| Phase 0 security gate passed | Threat model merged; CI security scans blocking; secrets handling documented; data-handling procedure approved by you |
| Phase 1 plan approved | `docs/plans/phase-1.md` approved |
| Performance budgets confirmed | Our reference server and assumed volumes recorded (v3); budgets in BUILD_PLAN §6.1 confirmed or amended by you |

---

## 14. Out of scope for Phase 0

API, database, workers, UI, real storage or queue backends (only interfaces and ADRs), recognition
models, preprocessing and alignment beyond what labeling crops need. These start in Phase 1 or 2.
