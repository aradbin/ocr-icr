# 0001. Record architecture decisions as ADRs

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval); agent
- **Related:** BUILD_PLAN §1 rule 3, §9

## Context

BUILD_PLAN §1 rule 3 requires an ADR for every significant decision. The product will be built over
many sessions by agents and engineers, and banks will ask why components were chosen (security review,
license review). Decisions need to be findable and stable.

## Options

1. ADRs as Markdown files in `docs/adr/`, reviewed in the same pull request as the change.
2. Decisions in an external wiki or issue tracker.

## Evidence

Option 1 keeps decisions versioned with the code they describe, works offline, and is readable by agents
in every session. Option 2 separates decisions from code history and depends on external access.

## Decision

Use Markdown ADRs in `docs/adr/NNNN-title.md`, numbered sequentially, following
`docs/adr/0000-template.md`. An ADR is merged in the same pull request as the change it describes.
Accepted ADRs are not edited in substance; a new ADR supersedes them.

A decision is "significant" if it adds a runtime dependency, model, dataset or external tool; changes a
module boundary, schema, interface or data format; affects security, privacy, licensing or performance
budgets; or would be expensive to reverse.

## Consequences

- Each significant pull request carries an ADR, which adds some writing overhead.
- Decisions that need human approval (BUILD_PLAN §9) are marked **Proposed** until the human approves.
