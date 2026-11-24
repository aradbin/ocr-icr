"""Performance benchmarks with a CI regression check (BUILD_PLAN §6.2; Phase 0 plan §4.10).

Phase 0 has no product stages yet, so the suite times the code that exists (schema parsing, Form
Definition loading, logging, template rendering, synthetic generation, evaluation). Phase 1 adds a
benchmark per pipeline stage. Absolute numbers only count on the reference hardware; CI compares
the base branch and the change on the same machine.
"""
