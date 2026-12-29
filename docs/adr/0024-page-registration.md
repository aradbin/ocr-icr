# 0024. Page registration and alignment quality

- **Status:** Accepted. The agreement threshold of 0.92 (instead of the plan's 0.85) was approved by
  the human on 2026-11-26. Thresholds are provisional until calibrated on real scans in 1b.
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.7); agent
- **Related:** Phase 1 plan §5.7 and step 8; BUILD_PLAN §2.4 (corner marks and QR per form); ADRs
  0017, 0018 (prototype registration), 0019 (OpenCV wheel licenses), 0025, 0035

## Context

Every identified form page must be mapped onto its template before fields can be cropped: template
millimetres → scan pixels. Scans arrive rotated (up to about ±10°), scaled (resolution metadata
wrong by a few percent), shifted, with keystone from sheet feeders, and sometimes without usable
corner marks: the pilot bank's form may have none (ADR 0018), and marks get cut off at the scan's
edge or stamped over. A registration that is wrong by a millimetre or two puts the next field's
writing into an operator's crop, so a wrong registration must be **detected**, not just rare.

The plan asked for a spike: scikit-image (BSD-3-Clause, but needs SciPy, plan §2 item 3b) versus
OpenCV (its PyPI wheels bundle FFmpeg under LGPL and OpenSSL 1.1, ADR 0019), for a feature-based
fallback (keypoints and a RANSAC homography) when marks are missing.

## Options

1. **Feature-based fallback** with scikit-image (ORB + RANSAC) or OpenCV (ORB + `findHomography`).
2. **Direct (intensity-based) registration** in NumPy: start from the file's resolution and the
   QA skew estimate, search scale and shift, then refine all 8 projective parameters by
   Gauss-Newton against the template, coarse to fine.
3. Corner marks only, as in the ADR 0018 prototype, with manual alignment for everything else.

## Evidence

All on synthetic scans of filled demo forms, with ground truth from `synthgen`'s applied transform.
Error is the largest displacement of the four page corners. Times are from a cloud session and
indicative only.

**Feature spike** (`scripts/spikes/registration_features.py`, blank templates, marks erased,
24 scans; both libraries in a throwaway environment):

| Library | Under 1 mm | Worst | Time per page |
|---|---|---|---|
| scikit-image 0.26 | 14/24 | 24 mm | 2.2 s |
| OpenCV 5.1 | 8/24 | 5 mm | 48 ms |

Printed forms repeat the same structures (boxes, lines, labels), so keypoint matches are ambiguous,
and handwriting adds keypoints that exist on no template. Neither library is good enough to be the
fallback, and neither is worth its dependency for this.

**Direct registration, as built** (`scripts/spikes/registration_direct.py 6`: 6 forms, both pages,
for each damage profile × mark condition; 108 registrations):

| Damage | Marks | Under 0.5 mm | Median / worst error | Correct pages accepted |
|---|---|---|---|---|
| typical (±4° rotation sd) | all / 2 stamped over / erased | 36/36 | 0.05 / 0.43 mm | 35/36 |
| harsh (blur, noise, JPEG, streaks) | all / stamped / erased | 36/36 | 0.05 / 0.43 mm | 34/36 |
| stress (rotation to 10.5°, ±5% scale, strong keystone) | all / stamped / erased | 36/36 | 0.05 / 0.44 mm | 36/36 |

About 2–2.5 s per page. The 3 correct pages that were not accepted failed the mark-residual check:
a stamp moved a found mark by more than 0.5 mm. They go to a person, which is safe.

**Separating right from wrong:** the same 108 pages were scored at deliberately wrong transforms
(whole page off by 1 or 2 mm; the top of the page off by 2 mm while the bottom is right, which is
what a poor two-mark start converged to during development). Worst-region agreement:

| | Agreement |
|---|---|
| correct registrations | 0.947 or more |
| misaligned by 1–2 mm | 0.862 or less |

Whole-page agreement did not separate them: during development a page 3 mm off at the top scored
0.864 and passed the plan's initial threshold of 0.85.

## Decision

**Direct registration in NumPy and Pillow, no feature library.** In `pipeline.registration`:

1. **Predicted transform** from the file's DPI and the QA skew, with the page centred.
2. **Coarse search** at 50 DPI: for scales 0.95–1.05 the best shift by phase correlation. The
   candidate whose warped scan correlates best with the template wins, and the unshifted prediction
   is also a candidate. This brings marks within the search window and gives the direct path a
   good start.
3. **Corner marks** (`corner_mark` anchors) are looked for within 15 mm of their predicted place.
   The ADR 0018 solid-square search is used, but the centre is found from the square's extent in
   each direction, so strokes beside it barely move it. A mark whose measured size is more than 20%
   off its printed size is discarded: cut off at the scan's edge, or merged with other ink. With 2
   or more marks the start is a similarity (2), affine (3) or homography (4) fit (method
   `corner_marks`), otherwise the coarse result (`direct`).
4. **Refinement:** projective Gauss-Newton at 25, 50 and 100 DPI, with damped residuals so that
   handwriting and stamps (large differences from the template) barely steer it.
5. **Alignment quality:**
   - **template-line agreement** is the share of the template's printed-line pixels that land on
     dark scan pixels within 0.5 mm. It is taken for the whole page and for each cell of a 3×3 grid
     holding at least 2% of the lines, and the **worst** value counts.
   - Corner marks are left out of it, because they have their own check.
   - So are lines outside the scanned area: a field there is a cropping problem for step 8b, not an
     alignment one.
   - With 3 or more marks, the **mark residual** (largest distance between a found mark and where
     the transform puts it) must be at most 0.5 mm.
6. **Thresholds** (provisional): worst-region agreement ≥ **0.92**, mark residual ≤ 0.5 mm. The 0.92
   sits in the middle of the measured gap; the plan's initial 0.85 would accept 1–2 mm misalignments.
   Approved by the human on 2026-11-26.
7. The stage (`pipeline.register`, one job per form page) stores the homography, method, agreement,
   residual, marks found and measured DPI on the page:
   - It adds `corner_marks_missing` when a form with marks had fewer than 2 found, and
     `resolution_mismatch` when the measured scale is more than 5% off the file's DPI (the
     cross-check from plan §5.5).
   - When every form page of a document is registered, `pipeline.crop` is enqueued.
   - Otherwise the document goes `classified → in_review` with reason `alignment_failed` (or
     `page_failed`). A supervisor then aligns it by hand (four points, method `manual`, step 16).

## Consequences

- No OpenCV, scikit-image or SciPy in the product: no new licenses, no LGPL wheel contents, nothing
  to build.
- About 2 s of CPU per form page: within the 30 s per AOF budget (plan §10). It is measured again on
  the reference hardware, and is the main cost of the machine pipeline so far.
- Registration does not depend on corner marks. Marks still help: they make the start more reliable
  and add the residual check, so the recommendation to keep them on forms (BUILD_PLAN §2.4) stands.
- Known limits, all routed to a person, never accepted:
  - pages rotated by more than the skew estimate can recover (QA warns above 5°);
  - upside-down pages (identification handles those first);
  - scale errors beyond ±5% (−10% since the 2026-12-29 addendum);
  - forms with very few printed lines, where agreement has little to judge.
- The per-field ±0.4 mm refinement from printed lines (plan §5.7, ADR 0018) is part of cropping,
  step 8b.
- Synthetic evidence only. In 1b both thresholds are recalibrated on real pilot scans: the share
  routed to manual alignment, and a sample of accepted pages checked by eye.
- The downgrade of migration 0008 (and 0007) returns pages to the last status the older schema
  knows, for every tenant, so a rollback works with live data.

## Addendum (2026-12-29): smaller prints and black and white scans

A real 8-page paper form, printed "to fit" at about 94.5% and scanned with 1 bit per pixel (accepted
in the demo since the ADR 0035 addendum), was placed correctly on 7 pages but accepted on none. Made-up
copies showed four causes:

- a line one pixel wide turns pale when the page is scaled to 100 DPI, and no longer counted as ink;
- shaded areas, part of the "printed lines" being checked, vanish in 1 bit;
- a coloured strip printed to the template's edge ends early on a smaller print. It outweighed the
  lines and pulled the fit about 4 mm away, in greyscale too;
- on a page with little print (a back cover) the projective fit shrank or bent the blank part, and was
  **accepted** 34 mm out of place.

**Changes**

- **Lines and text only:** the fit uses the page without its solid areas (wider than 2 mm both ways).
- **Start:** the search covers sizes 0.9 to 1.05, then finer steps in size and rotation. Corner marks
  replace its result only if they fit the print at least as well, as other solid ink can pass for marks.
- **Refinement:** similarity, then affine, then projective.
- **New check, plausible size:** at every page corner the print must be 0.8 to 1.2 times the size the
  file's DPI implies, and sizes may differ by at most 1.2 times.
- **New check, displacement:** no region of the 3×3 grid may match its print more than 1.08 times
  better when moved by up to 3 mm. Agreement alone cannot tell on a densely printed form: 1 mm out of
  place it scored up to 0.96.
- **Black and white pages** (stored bit depth 1; the decoded image has greys again after rendering):
  agreement is taken over lines and text only, and pixels below 230 instead of 170 count as ink.
- The 0.92 agreement and 0.5 mm mark thresholds are **unchanged**.

**Evidence** (simulated scans; times from a cloud session, indicative only)

| | Correct fits | 1–2 mm out of place |
|---|---|---|
| displacement, 8-page form at 94.5%, greyscale and three 1-bit settings | 1.00 | 1.17 or more |
| the 108 registrations above, repeated | 108/108 under 0.5 mm, 3 refused by the mark residual | agreement 0.862 or less |

- 8-page form at 94.5%: greyscale 8 of 8 accepted (was 7, one of them wrong). In 1 bit, 8 of 8 at three
  darkness settings and 6 of 8 at the darkest cut-off, which loses much of the print.
- On the real form, tried in the controlled environment: agreement 0.998 or more on all 8 pages,
  displacement 1.00, and 1.19 or more when moved by 1 mm.
- About 2 s per page, as before.

**Limits:** the displacement and size limits were set on simulated scans of two forms. A page with
print on only one part is proven only there. Creased or stretched paper may be refused more often and
then goes to a person.
