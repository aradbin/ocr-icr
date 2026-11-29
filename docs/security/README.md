# Security documents

| Document | Status |
|---|---|
| [Threat model (STRIDE)](threat-model.md) | Approved v1.0 (2026-11-24); **draft v1.1 awaiting approval** (2026-11-29) |
| [Internal security review: OWASP ASVS 5.0.0 Level 2](asvs-l2.md) | Prepared for review (2026-11-29, Phase 1 step 20) |
| [Data-handling procedure for real forms](data-handling.md) | Approved v1.0 (2026-11-24); **[TO FILL]** items need the pilot bank |
| [ADR 0009: secrets management](../adr/0009-secrets-management.md) | Accepted (2026-11-24) |
| [ADR 0010: artifact signing](../adr/0010-artifact-signing.md) | Accepted (2026-11-24) |
| [ADR 0018: registration and synthetic replacement](../adr/0018-registration-and-synthetic-replacement.md) | Accepted (anonymization tooling) |
| Bangladesh Bank ICT Security Guideline control mapping (`bb-ict-mapping.md`) | Phase 3 |

Phase 0 security gate (BUILD_PLAN §5.3): threat model approved ✔; CI security scans blocking ✔
(ADR 0011); secrets management in place: development and CI ✔, runtime design approved (ADR 0009);
data-handling procedure approved ✔ (its **[TO FILL]** items must be completed with the pilot bank
before the first real form arrives). Open: branch protection on `master` (threat model T74) needs a
GitHub plan change.
