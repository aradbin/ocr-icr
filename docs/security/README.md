# Security documents

| Document | Status |
|---|---|
| [Threat model (STRIDE)](threat-model.md) | Draft v0.1, waiting for approval |
| [Data-handling procedure for real forms](data-handling.md) | Draft v0.1, waiting for approval; contains **[DECISION]** items |
| [ADR 0009: secrets management](../adr/0009-secrets-management.md) | Proposed; runtime part waiting for approval |
| [ADR 0010: artifact signing](../adr/0010-artifact-signing.md) | Proposed; key custody waiting for approval |
| [ADR 0018: registration and synthetic replacement](../adr/0018-registration-and-synthetic-replacement.md) | Accepted (anonymization tooling) |
| Bangladesh Bank ICT Security Guideline control mapping (`bb-ict-mapping.md`) | Phase 3 |

Phase 0 security gate (BUILD_PLAN §5.3): threat model written ✔ (draft); CI security scans blocking ✔
(ADR 0011); secrets management in place: development and CI ✔, runtime proposed (ADR 0009);
data-handling procedure approved ✘ (waiting).
