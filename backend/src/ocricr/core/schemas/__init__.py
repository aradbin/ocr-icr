"""Versioned data contracts shared by every module (BUILD_PLAN §4.2, ADR 0006).

- ``formdef``: Form Definition (declarative description of one form version).
- ``result``: canonical document result (pages, fields, values, confidences, provenance, reviews).
- ``lifecycle``: document and field states and their allowed transitions (BUILD_PLAN §2.5).
- ``dataset``: dataset manifest for synthetic and golden sets.

Schemas are semver-versioned. Version 0.x is a draft and may change in Phase 1; from 1.0.0, changes
within a major version are backward compatible (BUILD_PLAN §2.7).
"""
