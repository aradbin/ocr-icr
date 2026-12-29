# 0043. Build a demo first and lighten the process

- **Status:** Accepted by the human on 2026-12-29 (direction); the wording is approved by merging this change
- **Date:** 2026-12-29
- **Deciders:** human approver; agent
- **Related:** amends ADR 0042; BUILD_PLAN v4 (§0.3, §1, §5.3, §7, §9); `docs/plans/demo.md`

## Context

The team is the owner and one or two others, and they report strong demand. The merged plan proves accuracy
on a large handwriting collection before anything is shown to a buyer. Phases 0a and 1a were built between
24 and 29 November 2026; the next plan then waited 29 days for approval.

## Options

1. **Keep the order of ADR 0042.** Strongest evidence at the first sales meeting, but the longest wait and the
   most spending before a buyer sees the product.
2. **Only lighten the process.** Fewer waits, same order of work.
3. **Demo first.** Ready-made reading models with a person checking every value, plus the parts of Phase 3a a
   demo needs. The heavier proof follows when it is needed.

## Evidence

- PP-OCRv6 recognition models are Apache-2.0 and published as ONNX. Their makers report 67.8% (medium) on
  their own English handwriting test
  (https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec_onnx, accessed 2026-12-29). Not measured on our forms.
- The capture loop with human checking exists and is tested end to end on synthetic data (Phase 1a).

## Decision

Option 3. The end product and BUILD_PLAN §2 do not change.

**Postponed, and when each comes back:**

| Work | Comes back |
|---|---|
| Collection waves 2 and 3 (2,500+ forms) and the GPU training machine | When wave 1 shows ready-made models are not enough, or before any accuracy promise |
| Third-party penetration test | Ordered when a tender looks likely, because it takes time to book |
| High availability, backups and disaster recovery tests | When a buyer or likely tender needs them |
| AD FS and Entra ID tests, licence key and metering | When a buyer needs them |
| Hired operators for the handling-time measurement | After the first demos |

Waves 0 and 1 and the reference server stay as planned.

**Before any bank uses the product for real work, all of these are done:** accuracy targets met on the golden
set (BUILD_PLAN §2.6), the penetration test with its findings fixed, and encrypted backups, recovery and
failover tested. Auto-accepting any field also waits for the accuracy targets.

**Lighter process:**

- Phase plans are one page, approved by the human.
- ADRs only for decisions that are hard to undo, or that rest on a benchmark or licence choice.
- The agent merges routine pull requests once every CI check passes. The human merges anything touching
  security controls, the threat model, licences outside the allowlist, real or collected data, spending,
  accuracy targets or claims, business rules, BUILD_PLAN or the rules in `CLAUDE.md`.

**Unchanged:** the hard rules in `CLAUDE.md`, all CI gates, and the security already built.

## Consequences

- A buyer can see the product earlier, and customer feedback arrives before the large spending.
- Until the accuracy work is done we sell faster data entry with human checking, never 99.5% accuracy.
- A tender that arrives early may find the proof unfinished. The penetration test and the large collection have
  the longest lead times.
- Fewer human reviews means CI is the main check on routine changes.
- **Open:** what interested customers ask for. NID cards and Bangla reading are in Phases 5 and 6; Bangladesh
  Bank's e-KYC guidelines (BRPD-1 Circular 08 of 2026,
  https://www.bb.org.bd/mediaroom/circulars/brpd/mar112026brpd-108.pdf, accessed 2026-12-29) call for OCR of
  NID data in both languages. If customers want that first, revisit the order.
