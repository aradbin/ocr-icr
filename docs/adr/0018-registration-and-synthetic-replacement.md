# 0018. Prototype page registration and synthetic replacement of handwriting

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, §4.9); agent
- **Related:** Phase 0 plan §4.9; data-handling procedure §5; ADRs 0007, 0017; threat model T80–T82

## Context

The anonymization tools must remove handwriting from real scans without damaging the printed form,
and leave **nothing readable**, even to someone who enhances the image. They share the page alignment
used by the OCR baseline and the labeling crops.

## What testing showed

1. **Per-field alignment alone is unreliable.** Matching each field's printed lines locally was
   pulled 1–2 mm off by dark handwriting inside the box. The eraser then missed writing (a whole
   name survived) and erased printed labels instead.
2. **Erasing only detected ink leaves readable ghosts.** Faint, blurred stroke edges below any ink
   threshold, and fills at the page's average paper tone, left names readable as light or dark
   outlines, clearly so after a contrast stretch.
3. **Handwriting must never steer alignment.** Even a ±0.4 mm refinement drifted by 7 px when it
   could see the strokes inside the field. And protecting every "printed" pixel left about 4% of stroke
   pixels where handwriting touched a box line.

## Decision

- **Registration from corner marks** (shared `evalharness.imaging`): find each `corner_mark` anchor
  of the Form Definition with an integral-image search for a solid square, refine to the blob's
  centroid, and fit an affine transform from template millimetres to scan pixels (similarity for 2
  marks, least squares for 3 or more). Field crops then get only a ±0.4 mm local refinement that
  matches **printed lines in a band around the field's border, never its interior**. Without 2 marks
  it falls back to scaling plus a ±2 mm local search. On synthetic scans the offsets went from
  scattered (up to 24 px) to (0, 0) for every field.
- **Erase the whole field interior**, not just detected ink: every pixel of the field area (+1 mm)
  that is not printed in the registered template is replaced with synthesized paper. So is any pixel
  clearly darker than the template predicts (strokes touching lines), which gets the template's own
  value so the line stays. The tone is the median of nearby paper where the template is pure white; the
  grain is a robust (MAD) standard deviation. On a filled synthetic form, 0.05% of stroke pixels stay
  dark afterwards, all lying exactly on printed lines.
- **Ghost test:** where strokes used to be, the erased image must be no darker than the surrounding
  paper (less than 3 grey levels apart), measured away from printed lines.
- **Residual-ink check:** a 4 mm band around each field (registered, with 2 px tolerance around
  printed content) is checked for ink after erasing. Writing
  outside boxes, signatures over the edge and notes are flagged in `review.json`. In testing it caught a
  synthetic signature running past its box.
- **Pseudonymization:** pixel-only re-encoding (no EXIF, XMP, ICC or text chunks), opaque item IDs, a
  per-run HMAC for branch groups, the mapping written outside the output directory (the CLI refuses
  otherwise), photo and signature regions masked. PDFs are refused until Phase 1 has a safe decoder.

## Consequences

- Derivatives show slightly different paper grain inside fields. That reveals editing, not content,
  and is acceptable.
- Not checked automatically: writing far from any field (margin notes) and stamps with personal
  details. The custodian's review of each batch (data-handling §5) stays mandatory, and nothing
  leaves without the data owner's approval.
- Forms without corner marks fall back to the weaker alignment. Phase 1 registration must handle
  them properly (feature-based registration), and the recommendation to banks to keep registration
  marks and a QR code on forms (BUILD_PLAN §2.4) stands.
