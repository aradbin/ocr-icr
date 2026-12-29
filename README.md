# ocr-icr

On-premise OCR (printed text) and ICR (handwritten text) data-capture platform that turns scanned paper
forms into validated, structured data, with a human verification loop. First target: account opening forms
at Bangladeshi banks.

## Status

Phase 1 (human-first capture loop): plan approved, part 1a (synthetic data) in progress; part 1b
(bank staging) waits on the pilot bank. Phase 0: 0a complete, 0b (real forms in a controlled
environment) waits on the pilot bank.

## Documents

- [Build plan](docs/BUILD_PLAN.md): product context, fixed decisions, architecture, security, phases.
- [Phase 0 plan](docs/plans/phase-0.md): low-level plan for Phase 0 (approved).
- [Phase 1 plan](docs/plans/phase-1.md): human-first capture loop (approved, 1a complete).
- [Demo release plan](docs/plans/demo.md): automatic reading with human checking and a demo kit (current work).
- [Setting up a new form](docs/form-setup-guide.md): from a customer's blank form to a published Form Definition.
- [CLAUDE.md](CLAUDE.md): operating rules for coding agents working in this repository.
