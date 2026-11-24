# Data-handling procedure for real forms

| | |
|---|---|
| **Status** | **Draft v0.1, waiting for human approval** (BUILD_PLAN §5.3 Phase 0 gate) |
| **Date** | 2026-11-24 |
| **Applies to** | Every real document and every value, crop, label, model or file derived from one: sample forms from the pilot bank, the golden set, and production data during the pilot. |
| **Does not apply to** | Synthetic data (`tools/synthgen`), which may be used anywhere. |

Items marked **[DECISION]** must be filled in before any real form is received. This procedure
supports, but does not replace, the data-sharing agreement with the bank and the bank's own policies.
Legal obligations (Personal Data Protection Ordinance 2025, Bank Companies Act 1991 s.12, Bangladesh
Bank guidelines) must be confirmed by the bank and our counsel; this document is not legal advice.

## 1. Principles

1. **Real data never leaves the controlled environment.** No exceptions for convenience, debugging or
   demos.
2. **Minimum data:** use only the forms, pages and fields a task needs. Annotators see field crops,
   not whole documents.
3. **Purpose limitation:** data is used only for the purposes in the data-sharing agreement
   (building, evaluating and, if agreed, training the platform for that bank).
4. **Everything is logged:** who received, accessed, labeled, copied or deleted what, and when.
5. **Synthetic first:** anything that can be done with synthetic data is done with synthetic data.

## 2. Roles

| Role | Responsibility | Person |
|---|---|---|
| **Data owner** | The bank. Approves what is shared, for which purpose, and for how long. | [DECISION] bank contact |
| **Data custodian** | Our accountable person for this procedure: approves access, keeps the logs, runs destruction. | [DECISION] |
| **Authorized engineers** | Run pipelines and evaluations inside the controlled environment. Named individually. | [DECISION] list |
| **Annotators** | Label field crops in the labeling tool. Named individually, trained on this procedure and the labeling guide, under a confidentiality agreement. | [DECISION] list |
| **AI coding agents** | Never receive real data. They work in cloud sessions on synthetic data only (CLAUDE.md rule 1). | n/a |

## 3. The controlled environment

**[DECISION] Location:** bank premises, our secured lab, or both (Phase 0 plan §2 item 5). Minimum
requirements wherever it is:

- Dedicated machines on a network with **no internet access** (no egress), or egress limited to an
  approved package mirror with no path for data to leave.
- Full-disk encryption; encrypted storage for datasets; screen lock after 5 minutes.
- Named accounts with MFA; no shared accounts; access reviewed every month while the project is active.
- Access logging for storage, the labeling tool and remote sessions; logs kept for at least the
  retention period of the data plus one year. **[DECISION]** confirm with the bank.
- No removable media, printing, personal devices, phone cameras, cloud sync, e-mail or chat clients
  on these machines.
- No external AI or OCR services, model hubs or telemetry. The platform's own rule (BUILD_PLAN §1
  rule 6) applies to every tool used here.
- Software installed only from approved, offline-verified sources (the same signed bundles and pinned
  dependencies as the product).

## 4. Receiving data

1. A signed data-sharing agreement states purpose, data categories, quantity, retention, location
   and destruction. **[DECISION]** agreement reference.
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
  bank, or in a separate encrypted store the custodian controls. **[DECISION]**
- Mask photo and signature regions when they are not being studied.
- Keep the handwriting in text fields: it is what is being measured. The golden set therefore stays
  **personal data** and stays inside the controlled environment.
- Shareable derivatives for layout or alignment work outside the environment may only be made by
  **synthetic replacement**: every field's handwriting erased and replaced with synthetic values. Each
  derivative batch is reviewed by the custodian and approved by the data owner before it leaves.
  **[DECISION]** whether this is allowed at all.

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
| **Model weights trained on real data** | **[DECISION]** Weights can memorize training data, so they are treated as derived personal data. Default: they stay inside the bank's environment unless the bank approves otherwise (BUILD_PLAN open question 8). |

Everything else stays inside: images, crops, values, labels, error-analysis screenshots, logs with
document references, and database dumps.

## 8. Retention and destruction

- **[DECISION]** Retention period per data category (sample forms, golden set, labels, derived models),
  agreed with the bank. The default proposal is the end of the pilot plus 6 months, unless the bank
  extends it in writing.
- At the end of retention, or on the bank's request: delete the data from all storage, including
  backups, using a method suitable for the media (cryptographic erase of encrypted volumes, or secure
  wipe); record what was deleted, how and by whom; and give the bank a **destruction certificate**.
- Golden-set versions are frozen; deleting one person's data (a data subject request) produces a new
  version with a changelog entry.

## 9. Data subject requests

The bank, as data owner, handles requests from individuals. When the bank asks, we find, export,
correct or delete one person's data across documents, labels, datasets and training data within the
agreed time. **[DECISION]** response time. The lineage needed for this is built from Phase 4 (BUILD_PLAN §5.2).

## 10. Incidents

An incident is any suspected loss, disclosure, unauthorized access, or handling outside this procedure.
Examples: a crop pasted into a chat, data found outside the environment, a lost laptop, a wrong
recipient.

1. **Contain:** stop the activity, preserve logs, isolate affected machines or accounts.
2. **Report** to the custodian immediately and to the bank within **[DECISION] hours** (proposed: 24 hours
   or less).
3. **Assess** what data, how many people, and the likely harm, together with the bank. The bank
   decides on notifications under the Personal Data Protection Ordinance 2025 and Bangladesh Bank
   rules.
4. **Fix and learn:** root cause, corrective actions, and an update to this procedure or the threat
   model if needed.

## 11. Training and acknowledgement

Everyone with access reads this procedure and the labeling guide, completes a short briefing by the
custodian, and signs an acknowledgement before access is granted. The briefing is repeated whenever
this procedure changes.

## 12. Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Product owner | | | |
| Data custodian | | | |
| Bank data owner | | | |
