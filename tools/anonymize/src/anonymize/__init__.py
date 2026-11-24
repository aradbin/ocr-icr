"""Privacy tools for real scans (Phase 0 plan §4.9; data-handling procedure §5).

- ``pseudonymize``: strip file metadata, rename documents to opaque IDs (mapping written to a
  separate file the custodian keeps apart), mask photo and signature regions. The handwriting is
  kept, so the output is still personal data and stays in the controlled environment.
- ``replace``: synthetic replacement. Erase the handwriting in every field and write synthetic
  values in its place, keeping the real form, scan and paper. Each page gets a residual-ink check;
  every batch still needs the custodian's review and the data owner's approval before it leaves.
"""
