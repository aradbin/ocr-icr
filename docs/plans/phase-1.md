# Phase 1: Human-first capture loop (low-level plan)

| | |
|---|---|
| **Status** | **Approved** by the human on 2026-11-24, with every recommendation in §2 items 2–5. **Phase 1a complete** (steps 1–20, 2026-11-29). **Phase 1b redefined on 2026-11-30** (BUILD_PLAN v3, ADR 0042): it runs on our reference server with hired operators and collected forms, not at a pilot bank. The revised steps 21–23 (§13) were approved by the human on 2026-12-29. |
| **Plan version** | 1.0 (2026-11-24) |
| **Source** | `docs/BUILD_PLAN.md`: §7 Phase 1, plus §1, §2, §4, §5, §6, §8 and §10; `docs/plans/phase-0.md`; ADRs 0001–0018; threat model v1.0 |
| **Open inputs** | §2 item 8 (GitHub plan); items 6–7 replaced in v3 (see each row). |

---

## 1. Summary

Phase 1 delivers the first working product: scanned account opening forms (AOFs) go in, operators type every
value from field crops, and verified results come out as JSON, CSV or webhooks. Every step is
authenticated, authorized, audited and encrypted. No recognition models yet: the machine finds the form,
aligns it and cuts out the fields, and humans do the reading. This is useful at 0% automation and
generates the review data Phase 2 needs (BUILD_PLAN §4.3, "human-in-the-loop first").

End-to-end flow at the end of Phase 1:

```
upload / API / watched folder → file safety checks and decoding (isolated) → image QA → preprocessing
→ form identification (QR, then template matching) → page assembly → registration → field crops
→ review tasks (single or blind double keying) → verified → export (JSON/CSV, pull API, webhook, file drop)
```

Anything that cannot be processed leaves as a routed exception with a reason (unknown form, alignment
failed, missing page, unreadable file, export failed), never silently (BUILD_PLAN §10).

As in Phase 0, the work splits by where data may live:

- **1a: in this repository and cloud sessions, synthetic data only.** All code, tests, the dev stack and
  the end-to-end test on synthetic batches from `synthgen`. I can build all of 1a without the bank.
- **1b: in the bank's staging environment, real forms.** Install on the reference hardware, connect the
  bank's IdP, create the pilot Form Definition from the bank's blank AOF, and have pilot operators
  process real forms. The Phase 1 exit criteria are measured here. **v3 (2026-11-30, ADR 0042):** 1b
  runs instead on our own reference server in our controlled environment, with collected forms
  (`docs/data/handwriting-collection.md`) and hired operators (§13 steps 21–23).

---

## 2. Inputs needed from you

| # | Question | Why it matters | Blocks |
|---|---|---|---|
| 1 | Approve this plan (or tell me what to change). | BUILD_PLAN §1 rule 4. | **Answered 2026-11-24:** approved. |
| 2 | **Start 1a while Phase 0b still waits on the bank?** Phase 0's exit criteria (golden set, real baseline, confirmed budgets) can't be met without the bank, and 1a needs none of them. My recommendation: yes; Phase 0 closes when 0b finishes, in parallel with 1b. | Phase order (BUILD_PLAN §7). | **Answered 2026-11-24:** yes, 1a starts now; Phase 0 closes when 0b finishes. |
| 3 | **Licenses outside the allowlist** (CLAUDE.md rule 3). Details and evidence in §6.2. My recommendations: <br>(a) **pypdfium2's bundled permissive licenses** (BSL-1.0, Unicode-3.0/ICU, Apache-2.0 WITH LLVM-exception, the AGG 2.3 license, CC-BY-4.0 for data files): **approve for all scopes**, as ADR 0014 did for Pillow. <br>(b) **libquadmath (LGPL-2.1-or-later)**, a GCC runtime library bundled in SciPy wheels (needed by scikit-image now, and by SciPy/scikit-learn for calibration in Phase 2): **approve** for unmodified, dynamically linked GCC runtime libraries. <br>(c) **Mozilla CA bundle (MPL-2.0 data file)** shipped inside botocore (`cacert.pem`) and `certifi`: **approve as unmodified data**. We never trust it at runtime: every TLS client is configured with the bank's CA bundle. <br>(d) **Base OS packages in container images** (glibc is LGPL-2.1; most base images also carry GPL utilities): **approve** a minimal base without shell or GPL userland, with system libraries (glibc, libgcc, libstdc++) accepted as LGPL or GCC-exception system runtime, all packages listed in each image's SBOM, and corresponding source available on request. | Rule 3: weak copyleft in shipped code and licenses not on the allowlist need approval. | **Answered 2026-11-24:** (a)–(d) approved as recommended (ADR 0019). |
| 4 | **Security control defaults** (approval gate "security controls"), §5.10–§5.13: session idle timeout **15 min**, absolute **10 h**; re-authentication (sign-in no older than 5 min) for approving changes, bulk exports and role-mapping changes; MFA required through the IdP (`amr`/`acr` claim checked); upload limits in §5.4; masking defaults in §5.11. | Security controls need your approval (CLAUDE.md). | **Answered 2026-11-24:** approved as proposed. |
| 5 | **Blind double keying in Phase 1** (approval gate "business rules"): fields whose Form Definition says `verification: double_review` are typed by two different operators without seeing each other's value; a mismatch goes to a senior verifier. I will set `double_review` on the demo form's provisional critical fields (BUILD_PLAN §2.6); for the pilot form the bank picks the list. It roughly doubles keying time for those fields. | Affects handling time and the review workflow design. | **Answered 2026-11-24:** approved as recommended. |
| 6 | **Pilot bank, for 1b:** IdP product and protocol (OIDC, or SAML only), and how roles map to IdP groups; the staging environment and reference hardware (also Phase 0 §2 item 8); daily and peak volumes, operator count; the pilot export target until the Phase 3 core-banking adapter (file drop, webhook or pull API); whether the bank can add a QR code to the AOF (open question 3). | IdP integration, budgets, export configuration. | **v3 (2026-11-30):** moves to the first customer (Phase 3b). For 1b: Keycloak as the stand-in IdP, our reference server, collected forms, and a file-drop plus webhook export to a test receiver. |
| 7 | **Manual handling-time baseline:** the bank times its current manual process on at least 50 AOFs (method in §12.2). | Phase 1 exit criterion: "handling time measured against the bank's manual baseline". | **v3:** our hired operators' timed manual keying of collected forms (`docs/data/handwriting-collection.md` §10). |
| 8 | Branch protection on `master` (threat T74) still needs a GitHub plan change or a public repository. | Phase 0 and Phase 1 security gates rely on CI blocking merges. | Not blocking; open since Phase 0 |

**Not asked now:** psycopg (LGPL-3.0). My default database driver is pg8000 (BSD-3-Clause, §5.1). I will
ask for psycopg only if pg8000 misses the performance budget in the queue benchmark. Note that
Procrastinate, one of the two queue candidates in ADR 0005, requires psycopg, so it can only win if you
approve psycopg.

---

## 3. Scope

BUILD_PLAN §7 Phase 1 scope, and where each item is covered:

| BUILD_PLAN item | Section | Work step |
|---|---|---|
| Ingestion: upload UI, API, watched folder; multi-page PDF/TIFF; batches | §5.4, §5.9 | 5, 13, 14 |
| File safety checks and image QA at intake (resolution, blur, skew, cropping, blank pages) | §5.4, §5.5 | 5, 6 |
| Preprocessing; keep originals | §5.5 | 6 |
| Form identification: QR/barcode first, fallback anchor/classifier matching; unknown forms to a queue | §5.6 | 7 |
| Registration with an alignment-quality score; failures routed | §5.7 | 8 |
| Field cropping; photo and signature crops stored with presence detection | §5.7 | 8 |
| Verification UI: crop beside input, keyboard-first, queues, per-field and per-document views, supervisor reassignment, i18n-ready | §5.14 | 15, 16 |
| Export: JSON/CSV + REST/webhook | §5.15 | 17 |
| AuthN/AuthZ, maker-checker for config changes, tamper-evident audit log, encryption | §5.3, §5.10–§5.13 | 3, 10, 11, 12 |
| First Form Definition for the pilot AOF via an internal engineer tool | §5.8 | 12, 20 (1b) |
| Performance instrumentation per stage | §5.16 | 4, 19 |

Also in Phase 1 because the above depends on them: PostgreSQL schema and migrations, the queue and
storage backends (ADRs 0004 and 0005 left these to Phase 1), the frontend skeleton, container images,
the Tier S Compose stack, and freezing the schemas at 1.0.0 (ADR 0006).

Out of scope: §15.

---

## 4. Architecture

### 4.1 Processes and deployment (Tier S)

```mermaid
flowchart LR
  B[Browser: React SPA] -->|HTTPS| NX[nginx: TLS, static files]
  SC[Watched folder<br/>share mount] --> W
  NX --> API[api: FastAPI, uvicorn]
  API --> PG[(PostgreSQL 18:<br/>data, queue, audit)]
  API --> OS[(Object storage:<br/>filesystem or S3)]
  W[worker: pipeline stages,<br/>export, watched folder] --> PG
  W --> OS
  W <-->|Unix socket,<br/>bytes in, pages out| DEC[decoder: no network,<br/>no credentials, read-only]
  API --> IDP[(Bank IdP)]
  W --> CBS[(Export targets)]
```

- **api**: FastAPI under uvicorn behind nginx. Serves `/api/v1`, the OIDC login flow and image crops.
  Stateless; sessions live in PostgreSQL. Synchronous handlers in FastAPI's thread pool, matching the
  synchronous storage and queue contracts (ADR 0012).
- **worker**: claims jobs from the PostgreSQL queue and runs pipeline stages, exports and the
  watched-folder poller. Stateless and horizontally scalable (BUILD_PLAN §2.1).
- **decoder**: the only process that parses untrusted file bytes. It has no network, no database or
  storage credentials, a read-only filesystem, no capabilities and memory and process limits. A worker
  sends it file bytes over a Unix socket on a shared volume and gets back normalized page images and
  metadata. Design and alternatives: §5.4.
- **nginx** (BSD-2-Clause): TLS termination, static SPA files, request size limits, security headers.
- Same images at Tier M (more api and worker replicas, the bank's S3 or SeaweedFS, PostgreSQL
  replication); Helm charts are Phase 3.

### 4.2 Module responsibilities

No new top-level module (ADR 0002). Each module owns its tables; other modules use them only through
its `api`.

| Module | Phase 1 responsibilities |
|---|---|
| `core` | DB engine and tenant-scoped sessions (RLS), `SecretProvider` (ADR 0009), envelope encryption, audit-append primitive, permission enum, image-geometry helpers shared by pipeline and tools; storage and queue backends |
| `ingestion` | Batches and uploads, watched-folder sources, file safety checks, the decoder broker and decoder entry point |
| `pipeline` | Stage orchestration and the document state machine; image QA; preprocessing; identification; page assembly; registration; field cropping |
| `recognition` | The `Recognizer` plugin interface (BUILD_PLAN §4.2 item 2) and its first plugin: photo and signature presence detection (ink ratio after template drop-out) |
| `validation` | The `Validator` plugin interface (§4.2 item 3); keying constraints derived from the Form Definition (charset, length, date format). Bank business rules wait for Phase 2 (approval gate) |
| `review` | Review tasks and queues, field and document keying, blind double keying and adjudication, exception handling, handling-time capture |
| `export` | The `Exporter` plugin interface (§4.2 item 4); JSON and CSV builders; webhook, file-drop and pull exporters; delivery receipts |
| `admin` | Users, IdP role mappings, change requests (maker-checker), Form Definition registry, ingestion sources, export destinations, API clients |
| `ml` | Nothing in Phase 1 |
| `api` | Routers, OIDC login and sessions, CSRF, rate limits, error handling, OpenAPI |
| `worker` | Job runner, stage registry, decoder process entry point |

### 4.3 Pipeline stages as jobs

Each stage is an idempotent job keyed by `(tenant, stage, document or upload ID, attempt-independent
input hash)`. A stage reads its inputs by reference, writes outputs write-once, records a `StageRun`
(component, version, timings) and enqueues the next stage **in the same transaction** as its state
change, so a crash can't lose or duplicate work (ADR 0005).

| Stage (job kind) | Module | Input → output | Failure → routed reason |
|---|---|---|---|
| `intake.safety` | ingestion | upload → validated type, size, malware scan (ADR 0041), page count | `file_type_unsupported`, `file_too_large`, `too_many_pages`, `malware_found`, `malware_scan_failed`; `malware_scanner_unavailable` (retried, then failed) |
| `intake.decode` | ingestion (decoder) | upload → page images (lossless PNG) + metadata | `decode_failed`, `decode_timeout`, `image_too_large`, `pdf_encrypted` |
| `pipeline.qa` | pipeline | page → `ImageQuality` (DPI, bit depth, blank, skew, blur, cropping) | `resolution_too_low`, `bitonal_scan` (page rejected), warnings on the page |
| `pipeline.preprocess` | pipeline | page → normalized 8-bit grayscale page; original kept | `failed` (retryable) |
| `pipeline.identify` | pipeline | page → form ID, version, page number or `blank`/`attachment`/`unknown` | `form_unknown`, `form_ambiguous` → classification queue |
| `pipeline.assemble` | pipeline | batch pages → documents | `page_missing`, `page_duplicate` → exception queue |
| `pipeline.register` | pipeline | form page → homography and alignment quality | `alignment_failed` → manual-alignment queue |
| `pipeline.crop` | pipeline | document → field crops, field locations, presence scores | `failed` (retryable) |
| `review.open` | review | document → review tasks; fields in `needs_review` | — |
| `export.deliver` | export | verified document → deliveries and receipts | `export_failed` (after retries) → export exception queue |

A dead-lettered job moves its document to `failed` with the job's reason code and creates an exception
task, so dead letters are visible to supervisors, not only in logs.

---

## 5. Components

### 5.1 Database, migrations and data access

- **PostgreSQL 18** as the target (supported until November 2030). CI also runs against **19.0**
  (released 2026-11-19) so banks that run their own PostgreSQL can use either.
- **SQLAlchemy 2.1 Core** (MIT), not the ORM: explicit SQL, no lazy loading that could cross module
  boundaries, and easy row-level control for encryption. **Alembic** (MIT) for versioned, reversible
  migrations: one migration history; tables prefixed by owning module (`ingestion_uploads`,
  `review_tasks`, ...).
- **Driver:** **pg8000** (BSD-3-Clause, pure Python) by default, compared with psycopg 3 (LGPL-3.0,
  dev-only for the comparison) in the queue benchmark (§5.2). The ADR records the numbers.
- **Tenant isolation in the database as well as in code:** every tenant-scoped table has `tenant_id`
  and a **row-level security** policy on `current_setting('app.tenant_id')`, which `tenant_scope()`
  sets per transaction. The application's database role owns no tables and has `NOBYPASSRLS`. A
  separate migration role owns the schema. A missing tenant setting returns no rows instead of every
  row.
- **Migration rules:** every migration has a tested downgrade; CI runs upgrade → downgrade → upgrade on
  a database filled with synthetic data, and checks the models match the migrated schema.
- Large append-only tables (`core_audit_events`, `pipeline_document_events`, `review_actions`) are
  partitioned by month (BUILD_PLAN §6.2).

### 5.2 Job queue (ADR 0005 spike)

Two candidates behind `JobQueue`, as ADR 0005 requires: our own `SELECT … FOR UPDATE SKIP LOCKED`
adapter and Procrastinate. Both run the existing contract tests and a benchmark: sustained enqueue and
claim at twice the bank's peak (ADR 0005); until the bank gives volumes, a provisional 100 jobs per
second, far above any plausible single-bank AOF volume, plus claim latency and
recovery after `kill -9` of a worker mid-lease. Wake-up via `LISTEN/NOTIFY` with polling as fallback.
Result recorded as an ADR 0005 addendum. If Procrastinate needs psycopg in shipped code, it needs your
license approval to win (§2).

### 5.3 Object storage and encryption at rest

- **Backends:** filesystem (Tier S) and S3 (bank S3 or SeaweedFS), both added to the existing
  `ObjectStore` contract tests. CI runs SeaweedFS in a service container for the ADR 0004 checks
  (conditional write-once, multipart upload of large TIFFs, prefix listing at scale, benchmark).
- **S3 client:** boto3 (Apache-2.0) versus obstore (MIT); both checked for license closure, behaviour
  against SeaweedFS and speed. boto3 is the conservative default.
- **Streaming:** `put_stream`/`get_stream` added to the protocol for files above 32 MB (ADR 0012
  anticipated this).
- **Envelope encryption** (ADR 0009) as an `EncryptedObjectStore` wrapper, so no backend sees plaintext:
  - per tenant and purpose (`objects`, `field_values`) a 256-bit data-encryption key (DEK), wrapped by
    the key-encryption key from the `SecretProvider` (file secret) or a bank KMS plugin;
  - **per object, a subkey derived with HKDF-SHA256** from the DEK and the object key, then
    AES-256-GCM with the tenant, object key and key version as associated data. Per-object subkeys
    avoid the random-nonce limit of one long-lived GCM key;
  - large objects are encrypted in 1 MB chunks (each chunk authenticated, with its index and a final
    flag in the associated data), so truncation and reordering are detected;
  - SHA-256 of the plaintext is recorded for integrity and evidence (T11).
- **Field values in the database** (typed and final values, review actions) use the same scheme per row
  (subkey from the row's ID). Nothing else in the database is personal data: document metadata uses IDs,
  enums and timestamps.
- **Key rotation:** new DEK versions are used for new writes; old versions stay for reading. Re-wrapping
  under a new KEK doesn't touch data. The rotation runbook is Phase 3.
- **Library:** `cryptography` (Apache-2.0 OR BSD-3-Clause), which is also needed for model signatures
  in Phase 2.

### 5.4 Intake, file safety and decoding

**Channels**

- **Upload UI** (§5.14) and **REST API**: `POST /api/v1/batches`, then file uploads to the batch,
  then `POST /api/v1/batches/{id}/submit`. Machine clients authenticate with API client credentials
  (§5.10).
- **Watched folder:** polling (not filesystem events, which are unreliable on network shares). A file
  is picked up once its size and modification time have been stable for two polls. It is moved to
  `processing/`, then to `done/` or `failed/` (or deleted, if configured). Each source has its tenant,
  default form hint and quota. Sources are created through maker-checker (§5.12).
- **File names are never stored in clear or logged** (T06). The original name is kept encrypted with
  the upload so supervisors can match an exception to a paper batch.

**Checks before any decoding** (T01, T04), all configurable per tenant within hard caps:

| Check | Default | Hard cap |
|---|---|---|
| File type by magic bytes; allowlist | PNG, JPEG, TIFF, PDF | same |
| File size | 100 MB | 500 MB |
| Pages per file | 200 | 1,000 |
| Pixels per page (read from headers before decoding) | 80 MP (A3 at 600 DPI is 70 MP) | 150 MP |
| Decode time per page | 20 s | 60 s |
| Decoder memory per file | 1.5 GB | 4 GB |
| Uploads per user per minute / pending pages per tenant | 60 / 20,000 | configurable |

**Decoding.** Pillow (already approved, ADR 0014) for PNG, JPEG and TIFF, including multi-page TIFF;
`Image.MAX_IMAGE_PIXELS` set from the limit above. **PDF:** rasterize only, never interpret active content
(T03). Candidates for the ADR:

1. **pypdfium2** (PDFium; Apache-2.0/BSD-3-Clause, plus the bundled licenses in §2 item 3a). The
   checked build has **no JavaScript engine** (no V8 symbols in `libpdfium.so`). Each page is rendered
   at the native resolution of its largest image, or 300 DPI if it has none.
2. **pypdf** (BSD-3-Clause, pure Python): extract the embedded scan image of each page without
   rendering. Exact pixels and smaller attack surface, but fails on pages built from several strips,
   with JBIG2 or CCITT images, or with drawn annotations.

Evaluated on synthetic PDFs produced the way scanners produce them (one image per page, strips,
JPEG, CCITT, JBIG2), plus crafted malicious samples. Encrypted PDFs are rejected (`pdf_encrypted`).

**Decoder isolation** (T02), candidates for the ADR:

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Separate decoder container** (recommended) | Compose `network_mode: none` / Kubernetes deny-all NetworkPolicy; read-only root, non-root, all capabilities dropped, default seccomp profile, memory and PID limits; no credentials. A worker connects over a Unix socket on a shared volume. Inside, one child process per file with `setrlimit` (address space, CPU time, file size, no core dumps), restarted after N files | Works on any kernel and orchestrator; credentials never reach the parser; platform-native controls a bank's reviewers recognize | One more service in the stack |
| B. Subprocess sandbox inside the worker | rlimits plus Landlock (network rules need Linux ≥ 6.7) or seccomp | No extra service | RHEL 9-class bank kernels (5.14) lack Landlock network rules; Python seccomp bindings are LGPL; the worker's credentials sit in the same container |

**Output:** each page as a lossless PNG (8-bit grayscale or 24-bit color, as scanned) plus metadata
(source index, DPI from the file, bit depth, dimensions). Originals are kept write-once and never
modified.

### 5.5 Image QA and preprocessing

Per page, all measured, stored in `ImageQuality`, and shown to supervisors:

- **Resolution:** DPI from metadata, later cross-checked against the scale found by registration
  (metadata is often wrong). Below 200 DPI → page rejected (`resolution_too_low`); below 300 →
  warning (BUILD_PLAN §2.4).
- **Bit depth:** 1-bit bitonal pages rejected (`bitonal_scan`), per the capture standard for handwritten
  forms, unless `pipeline.accept_bitonal_scans` is on (2026-12-29, ADR 0035 addendum).
- **Blank detection:** ink ratio after background normalization; blank backs are marked `blank` and
  kept in storage, not processed.
- **Skew:** estimated angle (projection profile); warning above 5°. Registration corrects it anyway.
- **Blur:** variance of the Laplacian, normalized by DPI; warning below a threshold.
- **Cropping:** content touching the image edge, or expected corner marks missing.

Thresholds start from values tuned on `synthgen` degradations and are recalibrated on real scans in 1b.
QA rejects only for capture-standard violations; everything else is a warning, because a human can
still read a slightly blurred form.

**Preprocessing:** a normalized 8-bit grayscale page (background flattened, contrast stretched, no
binarization) for identification and registration. Crops for operators come from the original pixels,
so preprocessing can't hide ink.

### 5.6 Form identification and page assembly

1. **QR code** on the page: payload matched to a published Form Definition's `identification.qr_payload`
   (form ID and version). Candidates: **zxing-cpp** (Apache-2.0, self-contained wheel) and OpenCV's QR
   detector (dev-only for the comparison, §6.2), benchmarked on degraded synthetic scans (pyzbar is
   excluded: it needs zbar, which is LGPL).
2. **Template matching fallback:** normalized correlation of the downscaled page against every page
   template of published Form Definitions, plus corner-mark presence (the prototype from ADR 0017,
   moved into `pipeline`). A clear best match above a threshold wins.
3. Otherwise `unknown` (a page that matches nothing in a batch that has forms → `attachment`), or
   `form_ambiguous` when two templates score too close → **classification queue**, where a supervisor
   picks the form and page or marks the page as attachment, blank or not processable.

**Page assembly** groups a batch's pages into documents:

- a page identified as page 1 of a form starts a new document;
- pages 2..n of the same form and version join it, reordered by page number if scanned out of order;
- blank backs are dropped from the document (kept in storage); unknown pages after a form page become
  its `attachment`s (e.g. NID photocopies);
- a missing required page (`page_missing`) or a repeated page (`page_duplicate`) sends the document to
  the exception queue, where a supervisor can move pages between documents;
- mixed form versions in one batch become separate documents with their own versions;
- an upload option "one file = one document" skips the heuristics for channels that already separate
  documents.

### 5.7 Registration, alignment quality, cropping and presence detection

**Registration** of each form page to its template, from Form Definition anchors:

1. **Corner marks** (the ADR 0018 method): solid squares found and fitted to an affine transform, or a
   homography with 4 marks.
2. **Feature-based fallback** for forms without usable marks: keypoints (ORB or AKAZE) and RANSAC
   homography against the template. ADR 0018 records that the real pilot form may not have marks.
3. **Local refinement** of ±0.4 mm from printed lines in a band around each field's border, never its
   interior (ADR 0018: handwriting must never steer alignment).

**Library spike** (BUILD_PLAN §1 rule 2): **scikit-image** (BSD-3-Clause, needs SciPy, see §2 item 3b)
versus **OpenCV**. The PyPI OpenCV wheels bundle FFmpeg (LGPL), OpenSSL 1.1 (end of life) and libquadmath,
so OpenCV is used only for the comparison (dev-only). If it is much faster, the alternative is our own
minimal OpenCV build (core, imgproc, features2d, calib3d; no video I/O), which costs CI build time. Measured
on synthetic scans with ±10° rotation, ±5% scale, translation, perspective, missing or covered corner
marks and stamps over anchors: success rate, corner error in mm against `synthgen`'s ground-truth
homography, time per page.

**Alignment quality** (0–1) combines:
- anchor reprojection residual in mm;
- **template-line agreement**: the share of the template's printed line pixels that land on dark scan
  pixels within 0.5 mm after warping.

Pages below a threshold (initially: residual ≤ 0.5 mm and agreement ≥ 0.85, calibrated in 1b) go to
`alignment_failed`. A supervisor then clicks four reference points on the page in the UI, which gives a
manual homography, and the document continues. They can also reject the page. Alignment method and
quality are stored in `Alignment` for every page.

**Field crops:** each field's region (plus a 2 mm margin) is warped into the template frame at 300 DPI,
so operators see straight, uniform crops. The crop's quad in page pixels is stored in `FieldLocation`
(traceability, BUILD_PLAN §4.1). Crops are generated in the pipeline and stored encrypted, so the review
UI only fetches bytes and the next item can be ready within 300 ms. Photo and signature crops are kept at
the original resolution.

**Presence detection** for photo and signature fields: ink ratio inside the region after template
drop-out (the ADR 0017 prototype), as the first `Recognizer` plugin. It gives a pre-filled
`present`/`absent` that the operator confirms with one key. It establishes the recognizer interface
(field crops and hints in; candidates with confidence out) that Phase 2's models plug into.

### 5.8 Form Definition registry, engineer tool and schema freeze

- **Registry** in `admin`: Form Definitions stored by `(form_id, version)` with status
  `draft → pending_approval → published → retired`. **Published versions are immutable.** Each
  document pins the version it was processed with. Template images are stored as objects with their
  SHA-256 in the record.
- **Engineer tool** (`ocricr-admin formdef ...`, BUILD_PLAN: internal tool is enough for the pilot):
  - `validate`: schema and model checks;
  - `preview`: draw every region, char box and anchor on the template, and on sample scans after
    registration, as an HTML page with images, so an engineer can see misplaced boxes;
  - `submit`: create a change request to publish (maker-checker, §5.12).
  The pilot Form Definition is made with this tool inside the controlled environment from the bank's
  blank AOF (Phase 0 §2 item 9: the bank's form stays there).
- **Schema freeze at 1.0.0** (ADR 0006) once the review UI and export have exercised the schemas (end
  of step 17). Expected additions before the freeze, all additive: review-task and exception reason
  codes in results, the alignment method, upload provenance (channel and source ID), and export receipt
  references. v0.1 compatibility fixtures stay; v1.0 fixtures are added. The dataset manifest moves to
  1.0 at the same time.

### 5.9 API

- FastAPI, **OpenAPI-first** under `/api/v1` (BUILD_PLAN §2.2). The generated OpenAPI document is checked
  into `docs/api/openapi.v1.json` and CI fails if it is stale, like the JSON Schemas. The TypeScript
  client is generated from it.
- Groups: `auth`, `batches`, `uploads`, `documents`, `pages` (images and crops), `review` (next task,
  submit, skip), `exceptions`, `forms`, `change-requests`, `exports`, `admin` (role mappings, sources,
  destinations, API clients), `audit` (auditor views, chain verification), and health (`/healthz`,
  `/readyz`). Metrics go to a separate internal port.
- **Every route declares its permission.** The app refuses to start if a route has none, and a
  generated test checks every route against every role and against another tenant's IDs (T22).
- **Errors:** RFC 9457 problem details with a stable error code. **Validation errors keep only the
  location and type, never the input value** (T28, ADR 0006). Request IDs in responses and logs.
- Cursor pagination with a maximum page size; query timeouts; rate limits per user and per API client
  (T29). Rate limiting is in-process per api node (enough for Tier S), behind an interface.
- Images are returned with `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. Every crop
  or page view is audited.

### 5.10 Authentication and sessions

- **OIDC authorization code flow with PKCE, with the backend as the confidential client**
  (backend-for-frontend). Tokens never reach the browser. The browser holds only a session cookie:
  `__Host-` prefix, `Secure`, `HttpOnly`, `SameSite=Strict`. Sessions are stored server-side in
  PostgreSQL, with the 15-minute idle and 10-hour absolute timeouts from §2 item 4.
- **Strict token checks** (T21): issuer, audience, `azp`, signature algorithm allowlist (no `none`, no
  HMAC with a public key), expiry and not-before with small clock skew, nonce and state, `at_hash`
  where present; JWKS cached and refreshed on unknown `kid`. Failed logins and their reason codes go to
  the audit log.
- **MFA** is the IdP's job; the backend checks the configured `amr`/`acr` value and refuses sessions
  without it.
- **Re-authentication** for sensitive actions: `prompt=login` with `max_age`, then a check that
  `auth_time` is fresh.
- **CSRF:** `SameSite=Strict` plus a per-session token in a header on every state-changing request.
- **Library candidates (ADR):** Authlib (BSD-3-Clause, uses joserfc) versus a thin flow of our own on
  joserfc (BSD-3-Clause) and urllib3 (MIT). I am avoiding httpx at runtime because it requires `certifi`
  (§2 item 3c).
- **SAML:** if the pilot bank's IdP offers only SAML, I add SAML directly in the backend (python3-saml
  and xmlsec, MIT) by ADR, without a broker. BUILD_PLAN §2.2 reserves a bundled Keycloak for installs
  without an IdP.
- **Dev and CI:** Keycloak (Apache-2.0) in the dev Compose stack for manual testing. Automated tests use
  a small in-process OIDC provider built for tests, including attack cases: wrong audience or issuer,
  `alg: none`, key confusion, replayed nonce, mismatched state, expired token, missing MFA claim.
- **Machine clients** (API ingestion): OAuth client credentials from the bank's IdP where supported.
  Otherwise in-app API clients with high-entropy tokens stored as SHA-256 hashes, scoped to ingestion
  of one tenant, created and rotated through maker-checker.

### 5.11 Authorization, roles and masking

Roles come from IdP group claims through a role mapping (changed only through maker-checker, T23).
Users have no local passwords.

| Role | Phase 1 permissions |
|---|---|
| Operator | Upload batches (if enabled for the tenant); claim and key review tasks; see the crops of tasks they hold and, since ADR 0048, the pages of that form, without values |
| Senior verifier | Operator, plus adjudicate double-keying mismatches and use document mode for assigned documents |
| Supervisor | Queue overview, reassignment and priority; exception, classification and manual-alignment queues; document view; request bulk exports |
| Form/config admin | Propose and approve (never their own) Form Definitions, sources, destinations and review policy |
| System admin | Role mappings, API clients, system settings. **No document content** |
| Auditor | Read the audit log, verify the chain, read configuration. **No document content** by default |

- **Object-level checks** on top of roles: a task's crops are visible only to its current holder;
  the form around a key task, too (ADR 0048);
  supervisors see their tenant; nobody crosses tenants (RLS, §5.1).
- **Masking defaults** (§2 item 4): values of `government_id`, `financial` and `contact` fields are
  masked (last 3 characters visible) in lists, search results and document views for every role, and
  unmasked on explicit "reveal", which is audited. The operator keying a field sees its crop, but not
  values that other people typed. After submitting, an operator can correct a value only within a short
  undo window (default 30 s).

### 5.12 Maker-checker

One generic mechanism: a **change request** holds the proposed configuration change (as a typed
payload, with a diff against the current version), the maker, the reason and the status. A different
user with the checker permission approves or rejects it after re-authentication. On approval the change
is applied atomically in the same transaction, versioned and audited. The maker can't approve their own
request, and a pending request goes stale if the underlying object changed.

Covered in Phase 1: publishing and retiring Form Definitions, review policy (double keying, QA
sample rate, task routing), ingestion sources, export destinations, API clients, IdP role mappings,
bulk exports. Thresholds and model promotion (Phase 2 and 4) reuse it.

### 5.13 Audit log

- **Append-only table** `core_audit_events`, partitioned by month: event type, actor (user, API client
  or system component), tenant, target IDs, outcome, request ID, client IP, time. **No field values**:
  an edit records which field changed, while the values live in the encrypted review history.
- **Hash chain per tenant:** each event stores `hash = SHA-256(previous hash ‖ canonical JSON of the
  event)` and a sequence number. Appends take a per-tenant lock on the chain head. The benchmark checks
  this keeps up with "every view is audited" at peak load. If not, events are appended in small batches
  with the same chain.
- **The application's database role can only insert and select**; update, delete and truncate are
  revoked (T33). Partition maintenance runs under the migration role.
- **Anchoring:** every 10 minutes and at shutdown, the chain head (sequence number and hash) is written to
  the structured log stream, which banks forward to their SIEM; a truncated or rewritten chain no
  longer matches the anchors. Direct SIEM export (syslog or CEF) is Phase 3.
- **Verification:** `ocricr-admin audit verify` and an auditor API endpoint recompute the chain and
  compare it with the anchors.
- Events: login and logout (success and failure with reason), session expiry, every view of a page,
  crop or unmasked value, every keyed or changed value, task assignment and reassignment, exception
  resolution, every change request and decision, exports and deliveries, audit verification itself.

### 5.14 Verification UI and review workflow

**Two working modes** (both BUILD_PLAN items):

- **Field mode** (default for operators): a queue of single-field tasks grouped by field type across
  documents, for example all NID char-box fields. The crop sits above or beside the input. This is the
  fastest keying pattern, and operators see fragments rather than whole documents (BUILD_PLAN §5.2).
  **Changed on 2026-12-30 (ADR 0048):** one form at a time, in form order, with the whole form beside the input.
- **Document mode** (senior verifiers and supervisors; exceptions and adjudication): all fields of one
  document in Form Definition order, with the page image and the current field highlighted.

**Keyboard-first:**
- `Enter` submits and loads the next task, which is already pre-fetched (the next 3 tasks are leased
  ahead);
- documented shortcuts for "illegible", "empty", "wrong crop", skip and zoom;
- no action needs a mouse.

Input is constrained by the Form Definition: charset, length, char-box count, dd/mm/yyyy dates, radio
options. Values are NFC-normalized.

**Keying policy per field** from the Form Definition's `verification` mode:
- `auto` and `always_review`: one operator (Phase 1 has no recognition, so `auto` can't auto-accept).
- `double_review`: blind double keying, if approved (§2 item 5). Two different operators key the field; equal
  values (after normalization) are final; different values create an adjudication task for a senior
  verifier, who sees the crop and both values.
- **QA sampling:** `qa_sample_rate` of single-keyed fields also gets a blind second key. This measures
  operator accuracy (BUILD_PLAN §8) from Phase 1 onward.

Field states follow `lifecycle.py`: `needs_review → reviewed → (double_reviewed) → final`, and
`reviewed → needs_review` on a mismatch. When every field is final the document becomes `verified`.

**Handling time:** the client measures active time per task (from showing the crop to submitting,
excluding idle periods over 60 s). The server records the timestamps. Both go into `ReviewAction.duration_ms`.

**Supervisor screens:**
- queue overview: counts and age per queue and state;
- reassignment and priority;
- exception queues: classification, manual alignment, missing pages, rejected uploads, failed exports;
- batch status, and an export of per-operator handling time and QA agreement.

Reporting dashboards come in Phase 3.

**Upload screen:** drag and drop files into a batch, optional form hint, progress, and per-file status
until every page is accounted for.

**Technology** (ADR, versions checked 2026-11-24, all MIT or Apache-2.0 except react-intl, BSD-3-Clause):

| Concern | Choice / candidates |
|---|---|
| Framework | React 19.3 + TypeScript 7.0 (fixed in BUILD_PLAN §2.2) |
| Build and dev | Vite 8; pnpm; Node 26 LTS at build time only (the shipped product is static files) |
| i18n | **react-i18next** versus **react-intl** (ICU messages): plural and number handling for Bangla decides. All strings in catalogs from the first screen; English only in Phase 1 |
| Data and routing | TanStack Query; React Router |
| API client | openapi-typescript + openapi-fetch, generated from the checked-in OpenAPI document |
| Tests | Vitest + Testing Library; Playwright (Chromium) end to end against the Compose stack with synthetic data |
| Lint | ESLint, `tsc --noEmit` |

**Browser security:** strict Content Security Policy (`script-src 'self'`, no inline scripts or
styles), `frame-ancestors 'none'`, no third-party assets at runtime. Fonts are bundled, including an
OFL Bangla font for Bangla UI later.

### 5.15 Export

- **Exporter plugin interface** in `export.api`: `deliver(document result, destination) → receipt`.
  Exporters are configured per tenant and form, through maker-checker.
- **Formats:**
  - JSON: the canonical `DocumentResult` 1.0, with values, provenance and review history;
  - CSV: one row per document, columns named after Form Definition fields, final normalized values;
    the column set is configured per destination.
- **Destinations:**
  - **pull API** (`GET /api/v1/documents/{id}/result`, plus a cursor feed of newly verified documents);
  - **webhook**: HTTPS only; destination host allowlisted; redirects never followed; optional mutual TLS;
    each request signed with HMAC-SHA256 over timestamp and body, and carrying an idempotency key equal
    to the delivery ID (T40, T41); timeouts, and retries with backoff through the queue;
  - **file drop**: atomic write (temporary name, then rename) into a configured directory.
- **Receipts:** every delivery stores the payload's SHA-256, the destination, the response status and the
  time. This is cheap now and makes T43 (Phase 3) easy. A document moves to `exported` after its first
  successful delivery to every required destination. Final failures go to the export exception queue.
- **Bulk export** of past documents needs maker-checker (T42).

### 5.16 Observability and performance instrumentation

- **OpenTelemetry** (Apache-2.0) spans per API request and per stage job, and **Prometheus** metrics
  (`prometheus-client`, Apache-2.0) on an internal port:
  - stage durations and outcomes;
  - queue depth and oldest job age;
  - review task counts and age;
  - export deliveries;
  - decoder restarts.
  Labels are code-defined values only (stage, outcome, form ID, tenant ID), never content (T60).
- No exporter is enabled by default: **nothing leaves the premises** (CLAUDE.md rule 2). The bank can
  point OTLP at its own collector.
- Per-stage timings are also stored as `StageRun` records in each result, so every document can explain
  its own processing time.
- `perfbench` gains one benchmark per stage (decode, QA, preprocess, identify, register, crop) and an end-to-end
  machine time per AOF, all on synthetic pages, compared base versus change in CI (ADR 0017).

### 5.17 Packaging and development stack

- `deploy/compose/`: a dev stack (PostgreSQL 18, api, worker, decoder, nginx, optional SeaweedFS and
  Keycloak profiles) started with `make dev-up` and seeded with the demo form and a synthetic batch.
- **Images:** multi-stage builds; a minimal runtime base without shell or package manager (choice in the
  ADR, licensing per §2 item 3d); non-root user; read-only root filesystem with a tmpfs for `/tmp`;
  separate images for the api and worker (with nginx serving the SPA) and for the decoder (only Pillow
  and the PDF library).
- **CI additions:**
  - PostgreSQL and SeaweedFS service containers;
  - a frontend job: install from the lockfile, lint, type-check, test, build;
  - an **npm license gate** (`pnpm licenses list` fed into the existing `check_licenses.py`);
  - OSV-Scanner on `pnpm-lock.yaml`;
  - **Trivy** image scanning and **Syft** SBOMs per image (both Apache-2.0, ADR 0011);
  - a **cosign signing test** with a throwaway key, plus an offline verification test (ADR 0010; the
    release key never enters CI);
  - the Playwright end-to-end test.

---

## 6. Decisions and evidence

### 6.1 ADRs written during Phase 1

Numbers are provisional. Every ADR verifies licenses and records evidence (BUILD_PLAN §1 rule 3).

| ADR | Decision | Candidates |
|---|---|---|
| 0019 | License approvals for Phase 1 (§2 item 3) | — (accepted 2026-11-24) |
| 0005 addendum | Queue implementation | Own `SKIP LOCKED` adapter vs Procrastinate |
| 0004 addendum | S3 client; SeaweedFS verification | boto3 vs obstore |
| 0006 addendum | Schemas frozen at 1.0.0 | — |
| 0020 | Database access, migrations, row-level security | SQLAlchemy Core vs ORM; pg8000 vs psycopg |
| 0021 | Encryption at rest and `SecretProvider` | Per-object HKDF subkeys with AES-256-GCM vs per-object random DEKs |
| 0022 | File intake limits and decoder isolation | Separate container vs in-worker sandbox |
| 0023 | PDF rasterization | pypdfium2 vs pypdf image extraction |
| 0024 | Image library and registration | scikit-image vs OpenCV (PyPI wheel or own minimal build) |
| 0025 | Form identification and page assembly (incl. QR decoding) | zxing-cpp vs OpenCV QR detector; thumbnail correlation tuning |
| 0026 | Authentication and sessions | Authlib vs own flow on joserfc; SAML approach if needed |
| 0027 | Authorization, roles, masking | — |
| 0028 | Audit log | Per-tenant hash chain vs a global chain; anchoring |
| 0029 | Maker-checker change requests | — |
| 0030 | Review workflow (field and document modes, double keying, QA sampling) | — |
| 0031 | Frontend stack and i18n | react-i18next vs react-intl |
| 0032 | Export and webhook security | HMAC vs asymmetric signatures; mTLS |
| 0033 | Container images, base image, runtime hardening | Distroless-style vs slim Debian vs Wolfi-based |
| 0034 | Observability | — |
| 0035 | Page quality checks and preprocessing | Projection profile vs Hough for skew; local flattening vs global stretch |

### 6.2 License findings so far (checked 2026-11-24)

| Package | License (from PyPI metadata and wheel contents) | Finding |
|---|---|---|
| fastapi 0.165, starlette 1.10, uvicorn 0.54, python-multipart 0.0.34 | MIT, BSD-3, BSD-3, Apache-2.0 | Allowed. fastapi now depends on `opentelemetry-api` (Apache-2.0) |
| SQLAlchemy 2.1.9, alembic 1.20.1 (Mako, MarkupSafe) | MIT; MIT; MIT; BSD-3 | Allowed |
| pg8000 1.31.6 (scramp, python-dateutil) | BSD-3; MIT; Apache-2.0/BSD | Allowed |
| psycopg 3.3.9 (and psycopg-binary) | **LGPL-3.0-only** | Needs approval for shipping (not requested; §2) |
| Authlib 1.9.10, joserfc 1.8.0, cryptography 50.0.2 | BSD-3, BSD-3, Apache-2.0 OR BSD-3 | Allowed |
| httpx 0.28.1 | BSD-3, but **requires certifi** (MPL-2.0 CA bundle) | Avoided at runtime; urllib3 (MIT) used instead |
| boto3 / botocore 1.44 | Apache-2.0; **botocore vendors `cacert.pem`** (Mozilla CA bundle, MPL-2.0) | §2 item 3c |
| pypdfium2 5.15.2 (PDFium 159) | Apache-2.0 / BSD-3-Clause; bundles PDFium (BSD-3), libjpeg-turbo, libpng, zlib, libtiff, OpenJPEG, lcms2, FreeType, HarfBuzz, abseil, highway, simdutf, fast_float, **ICU (Unicode-3.0)**, **dragonbox (Apache-2.0 WITH LLVM-exception or BSL-1.0)**, **llvm-libc (Apache-2.0 WITH LLVM-exception)**, **AGG 2.3**; **CC-BY-4.0** for data files | §2 item 3a; no V8 (JavaScript) in the binary |
| pypdf 7.1.1 | BSD-3-Clause | Allowed |
| zxing-cpp 3.2.0 | Apache-2.0, self-contained wheel | Allowed |
| pyzbar 0.1.9 | MIT wrapper, needs **zbar (LGPL-2.1)** | Not used |
| scikit-image 0.26 (scipy 1.18, networkx, imageio, tifffile, lazy-loader) | BSD-3 / BSD-2 | Allowed, but **SciPy wheels bundle libquadmath (LGPL-2.1+)** and libgfortran (GCC exception, already accepted): §2 item 3b |
| opencv-python-headless 5.1.0.95 | Apache-2.0, but wheels bundle **FFmpeg (LGPL)**, **OpenSSL 1.1 (end of life)**, libquadmath | Dev-only for comparison; shipping would need our own build |
| opentelemetry-sdk 1.45.2, prometheus-client 0.26 | Apache-2.0; Apache-2.0 AND BSD-2 | Allowed |
| React 19.3, Vite 8.3, i18next 27 / react-i18next 18, TanStack Query 5, React Router 8, openapi-typescript 7, openapi-fetch 0.17, Vitest 5, ESLint 10, pnpm | MIT | Allowed (build and shipped bundle) |
| TypeScript 7.0, Playwright 1.65, oidc-client-ts | Apache-2.0 | Allowed (oidc-client-ts not needed: tokens stay server-side) |
| react-intl 12.2 | BSD-3-Clause | Allowed |
| nginx | BSD-2-Clause | Allowed |
| Keycloak | Apache-2.0 | Allowed (dev stack; bundled only for installs without an IdP) |
| PostgreSQL 18 / 19 | PostgreSQL License | Allowed |

Every adopted package and its transitive closure is added to `docs/licenses.md` before use; the CI
license gate enforces this for Python and, from step 14, npm.

### 6.3 Research tasks

From BUILD_PLAN Phase 1:
- **Robust registration for scanned forms:** feature-based registration, line-based refinement, quality
  measures. Evaluated in the step 8 spike.
- **Image quality assessment:** blur, skew and cropping measures, cheap enough for every page.
- **Verification UI ergonomics:** keying-from-crop patterns, double keying, keyboard design, pre-fetch.
  Written into ADR 0030, with what the industry systems in BUILD_PLAN §3 do.
- **Form redesign recommendations for the bank:** QR code per version, corner marks, char boxes for
  critical fields, drop-out ink. A short document, `docs/bank/form-recommendations.md`, for the bank
  meeting.

Also checked:
- fuzzing tools for the intake path (atheris, if it supports Python 3.13; otherwise mutation-based
  fuzzing with Hypothesis);
- load-testing tools (Locust, MIT, and its dependency closure, dev-only).

---

## 7. Data model changes

First database schema, through reversible Alembic migrations. All tenant-scoped tables have `tenant_id`
and RLS. Values marked 🔒 are encrypted per row (§5.3).

| Module | Tables |
|---|---|
| core | `core_tenants`, `core_data_keys` (wrapped DEKs, versions), `core_audit_events` (partitioned), `core_audit_chain_heads`, `core_jobs` (queue, if our own adapter wins) |
| admin | `admin_users` (IdP subject, display name, tenant), `admin_role_mappings`, `admin_sessions`, `admin_change_requests`, `admin_form_definitions` (YAML, SHA-256, status, version), `admin_api_clients` (hashed tokens) |
| ingestion | `ingestion_batches`, `ingestion_uploads` (object key, SHA-256, size, detected type, channel, source, original name 🔒, status, reason), `ingestion_sources` |
| pipeline | `pipeline_documents` (batch, form ID and version, state, reason), `pipeline_document_events` (partitioned), `pipeline_pages` (upload, index, role, form page, image keys, quality, alignment), `pipeline_stage_runs` |
| review | `review_fields` (document, name, state, final value 🔒, produced by), `review_actions` (value 🔒, action, actor, duration; partitioned), `review_tasks` (kind, state, holder, lease, priority) |
| export | `export_destinations`, `export_deliveries` (receipt: payload SHA-256, status, time) |

The canonical `DocumentResult` is assembled from these tables for the API and exports, rather than stored
as one blob, so state changes stay transactional and queryable.

---

## 8. Test plan

- **Unit tests** for every new module; **property-based tests** for envelope encryption (round trip,
  tamper detection, chunk reordering and truncation), keying normalization, page assembly rules and the
  audit chain.
- **Contract tests:** filesystem and S3 (SeaweedFS) storage, encrypted storage wrapper, PostgreSQL queue
  (existing suites, ADR 0012), `Recognizer`, `Validator` and `Exporter` plugin contracts.
- **Golden-image regression tests** for preprocessing and registration on `synthgen` batches (BUILD_PLAN
  §10). The ground-truth homography from `synthgen` gives the corner error in mm, so alignment accuracy is
  measured, not eyeballed.
- **Intake security tests:**
  - a crafted corpus: decompression bombs (PNG zlib, TIFF with huge declared dimensions, JPEG with huge
    declared dimensions), truncated and corrupt files, polyglots (PDF+ZIP, PNG+HTML), PDFs with
    JavaScript, launch actions, external references, forms, encryption, deep object nesting and
    thousands of pages;
  - a fuzzing job on the decoder entry point.
  Every sample must end as a reason code within the limits, with the decoder still healthy.
- **Authentication tests** against the in-process test IdP, including every attack case in §5.10.
- **Authorization tests** generated from the route-permission table: every route × every role × own and
  foreign tenant IDs (T22). RLS tests that query without a tenant setting return nothing.
- **Audit tests:** every audited action produces exactly one event; the chain verifies; tampering (edit,
  delete, reorder, truncation) is detected; the application role can't update or delete.
- **Maker-checker tests:** self-approval refused; stale requests refused; approval without fresh
  re-authentication refused.
- **PII-safety tests:** a full pipeline and review run on synthetic data with a canary value in every
  field, checking the canary appears in no log line, metric label, span attribute or error response
  (ahead of the Phase 2 gate, T60).
- **Migration tests:** upgrade → downgrade → upgrade on a populated database; models match the schema.
- **Frontend:** component tests for keying and keyboard handling; i18n check (no hard-coded strings,
  enforced by an ESLint rule); Playwright end to end: upload a synthetic batch with edge cases → tasks
  appear → key every field (scripted) → double-keying mismatch adjudicated → document verified → JSON,
  CSV and webhook delivered and signature verified.
- **Performance:** per-stage benchmarks and end-to-end machine time per AOF in `perfbench`; API latency
  and next-task latency under a small load test (dev-only tool).
- **No silent failures:** an end-to-end test over a batch containing every edge case from `synthgen`
  checks that every page ends in a result or in an exception queue with a reason code.

---

## 9. Security considerations

**Phase 1 security gate (BUILD_PLAN §5.3):** AuthN/AuthZ, audit log, file-safety checks and encryption
implemented and tested; internal security review.

- **Threats addressed** (threat model v1.0): T01–T05 (intake), T11 (backend write-once), T20–T29 (web
  app), T30–T33 (configuration and audit), T40–T42 (export), T50–T51 (encryption, secrets), T60
  (logging tests), T72 (first signed image). Each moves to **Done** or **Partial** with its test named
  in the threat model.
- **Threat model update** to v1.1 for the components added in Phase 1: decoder container, sessions, the
  watched folder, webhook destinations and the manual-alignment path. It needs your approval
  (security documents).
- **Internal security review:** `docs/security/asvs-l2.md` lists the OWASP ASVS Level 2 requirements
  that apply to Phase 1, each with status and evidence (test, configuration or document). I prepare it,
  you review it. The third-party penetration test is Phase 3.
- No real data in this repository or in cloud sessions: 1a uses synthetic data only, and the 1b staging
  install runs inside the bank under the data-handling procedure (its **[TO FILL]** items must be
  completed first).

---

## 10. Performance impact and budgets

BUILD_PLAN §6.1 budgets apply from Phase 1. They are measured on the reference hardware in 1b; CI and
cloud numbers are indicative only.

| Budget | Phase 1 expectation | How it is measured |
|---|---|---|
| Machine processing per AOF p95 ≤ 30 s | A few seconds: decode, QA, identify, register and crop, with no models | `StageRun` timings per document; `perfbench` end-to-end benchmark |
| Next field ready after submit p95 ≤ 300 ms | Pre-fetching 3 tasks ahead; crops pre-generated | Client-side timing in the UI, sent with each review action |
| API status/result p95 ≤ 200 ms | Indexed queries, cursor pagination | Load test plus server histograms |
| Throughput: peak daily volume in business hours with 2× headroom | Queue benchmark at a provisional 100 jobs/s | Queue and pipeline benchmarks; confirmed with bank volumes (§2 item 6) |
| Memory per worker | Decoder memory capped per file; workers process one page at a time | Peak RSS in `perfbench`; container limits |

Main performance risks: audit writes on every view (§5.13), PDF rendering at high DPI, and
feature-based registration in pure Python libraries (§5.7). Each has a benchmark in the step that adds it.

---

## 11. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Bank staging access, IdP details or hardware arrive late | 1b and the Phase 1 exit slip | Finish 1a fully on synthetic data; installation scripted; test IdP and dev stack mimic the bank setup |
| Real pilot form has no corner marks or QR | Weaker identification and registration | Feature-based registration and template matching built in 1a; manual alignment as the safety net; form redesign recommendations for the bank |
| Parser exploits in image or PDF libraries (T02) | Compromise of the decoder | Separate decoder container without network or credentials; limits before decoding; fuzzing; Dependabot and OSV-Scanner |
| IdP is SAML-only or has unusual claims | Authentication work grows | Asked early (§2 item 6); SAML path planned (§5.10) |
| Audit write volume (every view) | API latency, database load | Benchmark early (step 11); batched appends behind the same chain |
| Licenses (§2 item 3) not approved | Rework of the PDF, image or container base choices | Alternatives named for each: pypdf, own OpenCV build, and a base image with only permissive packages (more build work) |
| Operators find the UI slower than their current process | Handling-time criterion missed; adoption | Field mode, keyboard-only, pre-fetch; early hands-on session with pilot operators in 1b; handling time measured from day one |
| Scope creep into Phase 2 (pre-filled values, rules) or Phase 3 (dashboards, admin console) | Delay | §15 lists what waits; only presence detection is pre-filled |
| Shared CI runners make performance checks noisy | False alarms | Same-runner base-versus-change method (ADR 0017); budgets only measured on reference hardware |

---

## 12. Metrics introduced in Phase 1

### 12.1 Alignment success rate

The share of identified form pages whose automatic alignment passes the quality gate (§5.7). Reported per
form version, per upload channel or source, and per scanner where known, with Clopper-Pearson intervals
as in the evaluation harness. The manual-alignment rate and the rejection rate are reported alongside.
On synthetic data, alignment is also checked against ground truth: mean and maximum corner error in mm,
which validates the quality gate itself.

### 12.2 Handling time

- **Ours:** active seconds per field (by field type) and per document (all tasks, including double
  keying, adjudication and exception handling). Median and p90. From `ReviewAction.duration_ms` and
  task timestamps, in a report from the evaluation harness.
- **Manual baseline (v3):** our hired operators key at least 50 collected AOFs from the scans into a
  plain spreadsheet, timed per form, covering the same fields (`docs/data/handwriting-collection.md`
  §10). A customer's own baseline replaces it in Phase 3b. The method is written down before the
  measurement, so both sides are compared on the same field set.

The BUILD_PLAN target (at least 40% lower) is a target for the first customer's go-live (v3: Phase
3b); Phase 1's exit criterion is that both numbers are measured and compared.

---

## 13. Work breakdown

**Progress (2026-11-24):** plan approved (PR #18, ADR 0019). Step 1 done (ADR 0020). Step 2 done
(ADR 0005 addendum: own PostgreSQL queue adapter on pg8000). Step 3 done (ADR 0004 addendum, ADR 0021). MIT-0 approved (ADR 0019 addendum). Step 4 done (ADR 0034;
event-table partitioning moved to step 11). Step 5 done: 5a (decoding and isolation, ADRs 0022,
0023) and 5b (upload records and intake jobs, ADR 0022 addendum). Step 6 done (ADR 0035; the
corner-mark check moves to step 8). Step 7 done (ADR 0025; assembly per upload, per batch with
step 13). Step 8a done: registration and alignment quality (ADR 0024; NumPy and Pillow only, no
feature library; agreement threshold 0.92 instead of 0.85, approved). Step 8b done: field
crops, the `Recognizer` interface and presence detection (ADR 0036; documents stop at `extracted`
until review tasks exist, step 13). Step 9 done: API foundation (ADR 0037). Step 10 done: OIDC sign-in on joserfc, server-side sessions, CSRF, re-authentication (ADR 0026; Keycloak joins the dev stack with step 18). Step 11a done: roles, IdP group mappings, masking, generated authorization tests (ADR 0027). Step 11 done: 11b hash-chained audit log, anchoring, verification (ADR 0028); 11c monthly partitions for document events and stage runs too (ADR 0028 addendum). Step 12a done: maker-checker change requests, role mappings as the first type (ADR 0029). Step 12 done: 12b Form Definition registry, upload, publish/retire, `formdef validate|bundle`; 12c the pipeline reads each tenant's registry, `formdef preview` (ADR 0029 addenda). Step 13a done: batch upload API, API clients issued and rotated through maker-checker, upload and pending-pages quotas (ADR 0038). Step 13 done: 13b watched-folder sources through maker-checker, one leader worker polling them with crash-safe pickup (ADR 0039). Step 14 done: frontend skeleton (React, TypeScript 7, Vite, react-intl, TanStack Query, React Router, openapi-fetch with in-house generated types), sign-in and sign-out, strict CSP checked on the build, Biome and happy-dom instead of ESLint and jsdom (licences), frontend CI job with npm licence gate and OSV-Scanner (ADR 0031). Step 15a-1 done: review policy decided (marks, warning validators, QA mismatches to adjudication, independent adjudicator) and the `validation` module: keying constraints from the Form Definition, normalizer, validator and cross-field plugins, unknown plugins refused at publish (ADR 0030). Step 15a-2 done: review tables, routing of extracted documents, leases with pre-fetch, blind double keying and QA sampling, adjudication by a third person, marks and required-field exceptions, wrong crop, audited crop and value views, handling time, review API (ADR 0030 addendum). Step 15 done: 15b keyboard-first field mode and adjudication screens with pre-fetched crops, constrained input, warning confirmation and active handling time (ADR 0030 addendum). Step 16a done: supervision overview, exception queues (review, pipeline stops, classification, refused uploads), re-key/accept/reject decisions with review rounds, task release and priority (ADR 0040). Step 16b done: classification by hand, four-corner manual alignment (also after a wrong crop, with re-cropping and re-routing into a new review round), retries of failed documents (ADR 0040 addendum). Step 16c done: document mode with masking by PII class and audited reveal, adjudicators' document mode for their task, the 30-second undo (ADR 0030 addendum). Step 16d-1 done: upload screen with form hint and per-file status, undo (Alt+U) in field mode (ADR 0030 addendum). Step 16d-2 done: supervision screens (overview, exception queues, leases, document mode with reveal and the field drawn on its page, decisions, retry, priority) (ADR 0040 addendum). Step 16 done: 16d-3 classification and four-corner alignment on screen (ADR 0040 addendum), adjudicators' document mode with Alt+D (ADR 0030 addendum). Step 17a done: `Exporter` interface, the canonical result assembled from the tables, JSON and CSV (with an `excel` dialect against CSV injection), file-drop destinations through maker-checker, delivery receipts, `exported` once every required destination has the document, export failures to the exception queue with retry (ADR 0032). Step 17b done: webhook destinations: hosts allowlisted by the installation, HTTPS with the bank's CA, no redirects, optional mutual TLS, HMAC-SHA256 signature with a per-destination secret picked up once by the maker, idempotency key equal to the delivery ID, retries by status (ADR 0032 addendum). Step 17c done: bulk export of past documents through maker-checker by two supervisors (window, at most 10,000 documents, stale if the documents change), the Exports screen and delivery receipts in document mode (ADR 0032 addendum). Step 17d done: schemas frozen at 1.0.0 (document result, Form Definition, dataset manifest): provenance, export references, upload IDs, alignment methods, marks and review actions added; 0.1 documents stay readable (ADR 0006 addendum). Step 17 done: 17e the pull API (decided 2026-11-29): a pull destination approved by two config admins names one API client, which gains `export.pull` (no role holds it), a feed of waiting deliveries and the result with a receipt per fetch (ADR 0032 addendum). Step 18a done: base image decided (distroless cc + standalone CPython 3.13.14 with the AGPL `_dbm` and Tcl/Tk removed, approved 2026-11-29), app and decoder images (non-root, no shell, hardened decoder), CI image job with smoke test, Trivy, Syft SBOMs and an image licence gate, and a cosign signing test with offline verification (ADR 0033). Step 18b done: web image with nginx 1.26 on the distroless base (approved 2026-11-29 over Caddy), the SPA built from the lockfile, TLS-only on 8443, the strict CSP and security headers checked against the frontend's policy, the API proxied with streamed uploads; official postgres:18 approved for the Tier S stack (ADR 0033 addendum). Step 18c done: the Tier S Compose stack (postgres:18 as its own user on a read-only root, migrations and partitions as one-off jobs, the decoder without a network, worker, API, nginx) with TLS on every hop against an internal CA, file secrets generated once, health probes for shell-less images, `ocricr-admin tenants create|list`, and a CI stack test (ADR 0033 addendum). Step 18 done: 18d the development stack (`make dev-up`): Keycloak with synthetic users through the real OIDC flow, SeaweedFS over TLS as an option, seeded through the API only (the demo form published by maker-checker, a synthetic batch uploaded and decoded), and a CI test down to documents in review (ADR 0033 addendum). Step 19a done: the PII canary test (`backend/tests/db/test_pii_canary.py`): one run as production wires it (upload over the API, the worker's real handlers, blind double keying, verification, export to an approved file drop) with a canary in every field that can hold a searchable one and in the file name; none appears in any log record (ours or third-party, at DEBUG), metric, span, error response or audit event, while all reach the exported result. A planted leak through plain `logging` fails it. Step 19b done: `perfbench` times each pipeline stage as its handler calls it (decode, QA, preprocess, identify, register, crop with recognition) and the machine time per AOF over both pages, on synthetic scans; a page off a stage's success path fails the benchmark. Indicative in a cloud session: 3.5 s per AOF against the 30 s p95 budget, registration the largest share (1.1 s per page). Step 19c done: the evaluation harness reports alignment (§12.1: identified form pages whose automatic alignment passed the gate, per form version and channel, with Clopper-Pearson intervals; manual and not-aligned rates; on synthetic data the corner error against the true homography and accepted pages more than 1 mm off) and handling time (§12.2: active seconds per field by field type and per document, median and p90, from the review actions), in the Markdown and HTML reports (report version 0.2). Step 19d-1 done: the no-silent-failures test (a batch with every `synthgen` edge case plus a corrupt file, a bitonal scan and an unidentifiable page, through the real handlers; every file, page and document ends in review or in a supervisor queue with a reason, nothing half-way, no dead job). It found pages refused by QA outside any document with nowhere to be seen; they now have their own supervisor queue, `pages` (ADR 0040 addendum). Step 19 done: 19d-2 the end-to-end test in a browser (Playwright 1.65 against the development stack: Keycloak sign-in, destinations by maker-checker, upload of a duplex stamped AOF with a bitonal and a corrupt file, blind double keying from the keyboard with one mismatch, adjudication, verification, JSON and CSV file drops and a webhook whose HMAC signature is verified, refused page and file seen by a supervisor), run in CI (ADR 0031 addendum). Step 20a done: form redesign recommendations for the bank (`docs/bank/form-recommendations.md`: a QR code per page and version, corner marks, character boxes for critical fields, drop-out ink later, layout habits and the capture standard), each with its reason from our measurements and its cost to the bank. Step 20b prepared for the human: the internal security review (`docs/security/asvs-l2.md`, all 253 ASVS 5.0.0 Level 1 and 2 requirements with status and evidence: 124 met, 39 partial, 8 not met, 38 not applicable, 44 for the installation; six findings to fix before 1b, four decisions) and threat model v1.1 (statuses with their tests, ten threats for the Phase 1 components), both approved by the human on 2026-11-29, with the six findings to fix before 1b, ClamAV for uploads (GPL-2.0, separate container, approved) and vulnerability time frames of 7 days (CRITICAL) and 30 days (HIGH), CI failing on fixable HIGH. Step 20c-1 done: the review's fixes 1, 2, 4, 5 and 6 (a batch belongs to its creator; a sign-in without `auth_time` re-authenticates before sensitive actions; request bodies limited to 1 MiB in the API and nginx outside the upload routes; the migration login only in the migration jobs; production refuses plain HTTP off loopback). Step 20c-2 done: fix 3, ending sessions early: each person lists their sessions and ends one or all the others; supervisors and system admins end a person's sessions at once (`session.revoke`), `ocricr-admin sessions revoke` from the server, all audited; parallel sessions stay allowed (decided 2026-11-29) (ADR 0026 addendum). Step 20c-3 done: the vulnerability policy (`docs/security/vulnerability-policy.md`: CRITICAL within 7 days, HIGH within 30, MEDIUM and LOW at the monthly update), one Trivy gate for every image failing on fixable CRITICAL and HIGH (secrets too), reasoned exceptions that expire within 93 days and are checked in `make gates`, and a daily vulnerability watch of `master` (ADR 0011 addendum). Step 20c-4 done: malware scanning of uploads (decided 2026-11-29): ClamAV 1.5.5 in its own container, unmodified, as its own user without a network, reached by the worker over a socket volume; every upload scanned before decoding, refused when malware is found or the scan cannot finish, retried and never accepted while the scanner is unreachable; signatures only imported (`stack.sh av-signatures`, Talos signatures verified), never fetched; a signature-age metric (alert at 2 days, scanning continues when stale); production refuses scanning off; the official image, with its shell, and the freshness defaults approved by the human on 2026-11-29 (ADR 0041). This completes step 20 and with it Phase 1a (steps 1–20): the review's six findings and four decisions are closed apart from blocking cross-field rules (Phase 2). Next: Phase 1b (steps 21–23), redefined on 2026-11-30 (BUILD_PLAN v3, ADR 0042) to run on our reference server with hired operators and collected forms; the operator quick guide (§14) is written with it.

Each step is one small pull request or a few, each passing CI.

**1a (cloud sessions, synthetic data only)**

1. Database foundation: PostgreSQL in the dev stack and CI; SQLAlchemy Core, Alembic, RLS, migration
   tests; `core_tenants`. ADR 0020.
2. Queue spike and PostgreSQL `JobQueue` passing the contract tests. ADR 0005 addendum.
3. Storage backends (filesystem, S3 against SeaweedFS), streaming, `SecretProvider`, envelope encryption
   wrapper. ADR 0004 addendum, ADR 0021.
4. Worker runtime: job runner, stage registry, document state machine, dead-letter → exception routing,
   OpenTelemetry spans and metrics. ADR 0034.
5. Intake: file safety checks, decoder container and broker, image decoding, PDF rasterization,
   malicious-file corpus and fuzzing job. ADRs 0022, 0023.
6. Image QA and preprocessing with golden-image tests.
7. Identification (QR, template matching), page assembly, classification queue model. ADR 0025.
8. Registration spike and implementation, alignment quality, field crops, presence detection
   (`Recognizer` interface). ADR 0024.
9. API foundation: app factory, route-permission registry, error handling without input values, request
   IDs, pagination, rate limits, OpenAPI check in CI.
10. Authentication: OIDC BFF, sessions, re-authentication, CSRF, test IdP with attack cases, Keycloak in
    the dev stack. ADR 0026.
11. Authorization and audit: roles, mappings, masking, generated authorization tests, hash-chained audit
    log, anchoring, verify command and benchmark. ADRs 0027, 0028.
12. Maker-checker and the Form Definition registry; engineer tool (`validate`, `preview`, `submit`).
    ADR 0029.
13. Ingestion channels: batch API, API clients, watched folder, quotas.
14. Frontend skeleton: Vite, React, TypeScript, i18n, generated API client, login flow, layout, CSP;
    frontend CI job with license gate and OSV-Scanner. ADR 0031.
15. Verification UI: field mode, keyboard-first keying, pre-fetch, double keying, adjudication, QA
    sampling, handling-time capture. ADR 0030.
16. Document mode, upload screen, supervisor screens, exception queues, manual alignment, reassignment.
17. Export: plugin interface, JSON and CSV, pull API, webhook, file drop, receipts, bulk export via
    maker-checker. ADR 0032. Then the **schema 1.0.0 freeze** (ADR 0006 addendum).
18. Container images, Tier S Compose stack, nginx and internal TLS, Trivy, Syft, cosign signing and
    offline verification test. ADR 0033.
19. End-to-end Playwright test, per-stage benchmarks, alignment and handling-time reports in the
    evaluation harness, PII canary test.
20. Internal security review (`asvs-l2.md`), threat model v1.1 for approval, form redesign recommendations
    for the bank.

**1b (our reference server, collected forms; revised 2026-11-30, approved 2026-12-29)**

Under BUILD_PLAN v3 (ADR 0042), 1b no longer needs a bank. The original steps were: staging install
at the bank with its IdP; the pilot Form Definition; pilot operators on real forms.

21. **Install:**
    - the Tier S stack on our reference server inside the controlled environment, from the signed
      images (`deploy/compose/stack.sh`);
    - Keycloak as the stand-in IdP, with MFA;
    - budgets from BUILD_PLAN §6.1 measured there.

    The tests against the IdPs banks commonly run (AD FS, Entra ID) move to Phase 3a.
22. **Form Definitions** for the demo AOF and at least two public bank AOFs
    (`docs/data/handwriting-collection.md` §3), made with the engineer tool, checked on collected
    scans, and published through maker-checker. The bank forms' definitions carry template images,
    so they are made and kept only in the controlled environment, never in the repository. Time from blank form to published definition is
    recorded per form: it is the first measurement for Phase 3a's fast onboarding.
23. **Operators process collected forms end to end:**
    - our hired operators (`handwriting-collection.md` §10);
    - alignment success rate (§12.1) and handling time against their own manual baseline (§12.2);
    - fixes;
    - the operator quick guide (§14).

**Estimate:** 1a is about 20 PR groups, roughly 1.5× Phase 0a because of the UI and the security
controls. Agent work is not the limit; review is. With reviews within a day, 1a takes about 4–6 weeks of
calendar time. 1b (v3) depends on the reference server and collection wave 1: about 1 week to install
once the server is in place, then at least 2 weeks of operator use to measure handling time.

---

## 14. Exit criteria and how they are measured

| Exit criterion (BUILD_PLAN §7) | Evidence |
|---|---|
| Pilot operators process real forms end to end in staging (v3: hired operators, collected forms, our reference server) | Run report: documents ingested, verified and exported; every page accounted for (result or exception with reason) |
| Alignment success rate measured | §12.1 report on the collected-forms run; synthetic ground-truth check in CI |
| Handling time measured against the manual baseline (v3: our operators' timed manual keying) | §12.2 report: our per-document handling time versus the baseline |
| Phase 1 security gate passed | Authentication, authorization, audit, file safety and encryption tests green in CI; `asvs-l2.md` reviewed; threat model v1.1 approved |
| Performance budgets met | Budgets in §10 measured on our reference server |
| Docs and ADRs updated (BUILD_PLAN §1 rule 10) | ADRs in §6.1 merged; operator quick guide; this plan's progress section complete |

---

## 15. Out of scope for Phase 1

- **Phase 2:** recognition models and pre-filled values (other than photo and signature presence),
  confidence calibration, auto-acceptance, the bank's validation rules, empty-field detection,
  model signing in use.
- **Phase 3:**
  - admin console beyond the screens listed above;
  - reporting dashboards;
  - core-banking adapter;
  - HA, backups and disaster recovery;
  - offline installer, upgrade and rollback tooling;
  - license metering;
  - direct SIEM export;
  - retention purge jobs (the data model records what is needed);
  - data subject request tooling;
  - penetration test;
  - Bangladesh Bank ICT Guideline mapping.
- **Later phases:** Bangla UI translation (strings are externalized now), the no-code form designer
  (Phase 5), mobile capture (non-goal).
