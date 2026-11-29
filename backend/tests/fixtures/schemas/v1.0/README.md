# Schema compatibility fixtures (v1.0)

Synthetic examples that every later 1.x schema version must still accept (BUILD_PLAN §2.7,
ADR 0006 addendum). They exercise what 1.0 added to the 0.1 draft: provenance, upload IDs,
alignment methods, marks, review actions `key` and `adjudicate`, confirmed warnings, document
warnings and export references. Do not edit them to make a schema change pass: add a new fixture
for the new version instead. The v0.1 fixtures stay too: 1.0 readers accept the 0.1 draft.
All values are fictional.
