# Data-handling procedure for real forms

| | |
|---|---|
| **Status** | **Approved v1.0** by the human on 2026-11-24 with the recommended defaults below. Items marked **[TO FILL]** need names or details from the bank before any real bank form is received. **Amendment v1.1 approved** by the human on 2026-12-29: §12 covers our own handwriting collection (ADR 0042). |
| **Date** | 2026-11-24 |
| **Applies to** | Every real document and every value, crop, label, model or file derived from one: sample forms from a bank, the golden set, production data at a customer, and (v1.1, §12) forms hand-filled in our own handwriting collection. |
| **Does not apply to** | Synthetic data (`tools/synthgen`), which may be used anywhere. |

Items marked **[TO FILL]** must be filled in before any real form is received. This procedure
supports, but does not replace, the data-sharing agreement with the bank and the bank's own policies.
Legal obligations (Personal Data Protection Act 2026, Bank Companies Act 1991 s.12, Bangladesh
Bank guidelines) must be confirmed by the bank and our counsel; this document is not legal advice.

## 1. Principles

1. **Real data never leaves the controlled environment.** No exceptions for convenience, debugging or
   demos.
2. **Minimum data:** use only the forms, pages and fields a task needs. Annotators see field crops,
   not whole documents.
3. **Purpose limitation:** data is used only for the purposes in the data-sharing agreement
   (building, evaluating and, if agreed, training the platform for that bank), or, for our own
   collection, in the volunteers' consent (§12).
4. **Everything is logged:** who received, accessed, labeled, copied or deleted what, and when.
5. **Synthetic first:** anything that can be done with synthetic data is done with synthetic data.

## 2. Roles

| Role | Responsibility | Person |
|---|---|---|
| **Data owner** | The bank. Approves what is shared, for which purpose, and for how long. | [TO FILL] bank contact |
| **Data custodian** | Our accountable person for this procedure: approves access, keeps the logs, runs destruction. | [TO FILL] |
| **Authorized engineers** | Run pipelines and evaluations inside the controlled environment. Named individually. | [TO FILL] list |
| **Annotators** | Label field crops in the labeling tool. Named individually, trained on this procedure and the labeling guide, under a confidentiality agreement. | [TO FILL] list |
| **AI coding agents** | Never receive real data. They work in cloud sessions on synthetic data only (CLAUDE.md rule 1). | n/a |

## 3. The controlled environment

**[TO FILL] Location:** bank premises, our secured lab, or both (Phase 0 plan §2 item 5). Minimum
requirements wherever it is:

- Dedicated machines on a network with **no internet access** (no egress), or egress limited to an
  approved package mirror with no path for data to leave.
- Full-disk encryption; encrypted storage for datasets; screen lock after 5 minutes.
- Named accounts with MFA; no shared accounts; access reviewed every month while the project is active.
- Access logging for storage, the labeling tool and remote sessions; logs kept for at least the
  retention period of the data plus one year, or longer if the bank's policy requires it.
- No removable media, printing, personal devices, phone cameras, cloud sync, e-mail or chat clients
  on these machines.
- No external AI or OCR services, model hubs or telemetry. The platform's own rule (BUILD_PLAN §1
  rule 6) applies to every tool used here.
- Software installed only from approved, offline-verified sources (the same signed bundles and pinned
  dependencies as the product).

## 4. Receiving data

1. A signed data-sharing agreement states purpose, data categories, quantity, retention, location
   and destruction. **[TO FILL]** agreement reference.
2. The bank selects forms; where possible it removes or masks data not needed for the purpose (e.g.
   attached NID photocopies, if the golden set doesn't need them).
3. Transfer by encrypted media handed over in person, or over the bank's network directly into the
   controlled environment. Never by e-mail, chat, cloud storage or USB sticks that leave the room
   afterwards.
4. The custodian records a **chain-of-custody entry**: date, who handed over, who received, number of
   files, a SHA-256 manifest, and the media's serial number. Transfer media are wiped after import.

## 5. Preparing data (pseudonymization)

Before labeling (Phase 0 plan §4.9):

- Strip file metadata; rename files to opaque IDs. The mapping to the bank's references stays with the
  bank, or in a separate encrypted store the custodian controls. **Decided:** the mapping is
  handed to the bank and not kept by us (`anonymize pseudonymize --mapping-out` writes it apart).
- Mask photo and signature regions when they are not being studied.
- Keep the handwriting in text fields: it is what is being measured. The golden set therefore stays
  **personal data** and stays inside the controlled environment.
- Shareable derivatives for layout or alignment work outside the environment may only be made by
  **synthetic replacement**: every field's handwriting erased and replaced with synthetic values. Each
  derivative batch is reviewed by the custodian and approved by the data owner before it leaves.
  **Decided:** allowed, batch by batch, only after the custodian's review (including the
  `review.json` residual-ink flags) and the data owner's written approval.

## 6. Labeling

- Annotators see one field crop at a time with the field's name and type; never the whole page unless
  a task needs it and the custodian approves.
- The labeling tool runs inside the controlled environment, offline, with per-user audited access
  (tool chosen by ADR 0007).
- Labels record the labeling-guide version and the annotator ID.
- Double annotation as in the Phase 0 plan §4.7. Disagreements are adjudicated by a senior annotator.

## 7. What may leave the controlled environment

| Allowed to leave | Condition |
|---|---|
| Aggregate metrics and evaluation reports (accuracy, automation, error rates, timings) | Contain no field values, crops or document images. The evaluation harness's reports are designed this way. |
| Dataset manifests | Opaque IDs and hashes only (schema-enforced, ADR 0006) |
| Code changes | Normal code review; no data in code, tests, fixtures or commit messages |
| Synthetic-replacement derivatives | Only if allowed (§5) and approved per batch |
| **Model weights trained on real data** | **Decided:** weights can memorize training data, so they are treated as derived personal data. They stay inside the bank's environment unless the bank approves otherwise in writing (BUILD_PLAN open question 8). |

Everything else stays inside: images, crops, values, labels, error-analysis screenshots, logs with
document references, and database dumps.

## 8. Retention and destruction

- **Decided:** retention for every data category (sample forms, golden set, labels, derived models) is
  the end of the pilot plus 6 months, unless the bank sets a different period in writing.
- At the end of retention, or on the bank's request: delete the data from all storage, including
  backups, using a method suitable for the media (cryptographic erase of encrypted volumes, or secure
  wipe); record what was deleted, how and by whom; and give the bank a **destruction certificate**.
- Golden-set versions are frozen; deleting one person's data (a data subject request) produces a new
  version with a changelog entry.

## 9. Data subject requests

The bank, as data owner, handles requests from individuals. When the bank asks, we find, export,
correct or delete one person's data across documents, labels, datasets and training data within the
agreed time. **[TO FILL]** response time, set by the bank under the Personal Data Protection Act 2026. The lineage needed for this is built from Phase 4 (BUILD_PLAN §5.2).

## 10. Incidents

An incident is any suspected loss, disclosure, unauthorized access, or handling outside this procedure.
Examples: a crop pasted into a chat, data found outside the environment, a lost laptop, a wrong
recipient.

1. **Contain:** stop the activity, preserve logs, isolate affected machines or accounts.
2. **Report** to the custodian immediately and to the bank within **24 hours** (decided; sooner if the
   bank's own policy requires it).
3. **Assess** what data, how many people, and the likely harm, together with the bank. The bank
   decides on notifications under the Personal Data Protection Act 2026 and Bangladesh Bank
   rules.
4. **Fix and learn:** root cause, corrective actions, and an update to this procedure or the threat
   model if needed.

## 11. Training and acknowledgement

Everyone with access reads this procedure and the labeling guide, completes a short briefing by the
custodian, and signs an acknowledgement before access is granted. The briefing is repeated whenever
this procedure changes.

## 12. Own handwriting collection (amendment v1.1)

Forms hand-filled by volunteers under `docs/data/handwriting-collection.md` carry fictional values,
but the handwriting is the volunteer's personal data. They are handled under this procedure like
real forms, with these differences:

| Topic | Rule for collected data |
|---|---|
| **Data owner** | Our company, as controller. The volunteers are the data subjects; their consent (`docs/data/collection-consent.md`) is the legal basis, subject to legal review. |
| **Purpose limitation (§1)** | The purposes are those in the consent, in place of a data-sharing agreement. |
| **Roles (§2)** | Session staff (ours or a contracted firm's) and the hired operators are named individually and sign the confidentiality agreement, like annotators. A named engineer runs the environment, because AI coding agents never receive collected data (§2). |
| **Printing (§3)** | One dedicated printer inside the environment prints blank forms and instruction sheets, which carry fictional values and no handwriting. The custodian logs each print run. Printing scans, crops, labels or anything else made from collected forms stays forbidden, and so does every other use of a printer. |
| **Bringing blank forms in (§4)** | Public blank forms are downloaded outside the environment and brought in on encrypted media, logged by the custodian; the media is wiped after import. |
| **Receiving data (§4)** | No data-sharing agreement. Paper bundles go from the session to the controlled environment in sealed, numbered boxes. The custodian logs each box (date, session, number of bundles, who carried it) and scans only inside the environment. |
| **Pseudonymization (§5)** | Writers are known only by an opaque writer ID in every tool, dataset and report. Names, phone numbers, payment details and signed consent forms (which record the writer ID) are kept in a separate register by the custodian. That register is the only link between a person and their samples, so the data is pseudonymous, not anonymous. The custodian uses it only for payment and the writer's own requests, and never joins it to the samples in any tool, dataset or report. |
| **What may leave (§7)** | Aggregate reports and manifests, as for bank data. Printed blank forms and instruction sheets, to the sessions; they come back with the filled forms, and unused ones are returned or destroyed. Synthetic-replacement derivatives only of forms on the demo AOF: a derivative keeps the form and scan background, so derivatives of public bank forms stay inside, like the forms themselves and their Form Definitions (ADR 0042 decision 3). Scans, crops, labels and values stay inside, and never enter cloud sessions (decided 2026-12-29). |
| **Models (§7)** | Models trained on collected data may ship to customers, within the consent. This is unlike models trained on bank data, which stay inside the bank. |
| **Retention (§8)** | As stated in the consent: 5 years after the writer's last session, subject to legal review. Paper originals are destroyed after scanning and checking, with a destruction record. |
| **Data subject requests (§9)** | The custodian handles them from the separate register. Withdrawal removes the writer's items from unfrozen data within the time stated in the consent, and produces a new version of any frozen golden set; the old versions and their backups are deleted, because the Act requires erasure (s.13(2)). This replaces keeping old versions for reproducibility: only their reports and manifests stay. Models already trained are not retrained, as the consent says. |
| **Incidents (§10)** | Reported to the custodian at once; the affected volunteers and, where the Act requires, the authority are informed as counsel advises. |

## 13. Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Product owner | (repository owner) | Approved (v1.0) | 2026-11-24 |
| Product owner | (repository owner) | Approved (amendment v1.1, §12) | 2026-12-29 |
| Data custodian | | | |
| Bank data owner | | | |
