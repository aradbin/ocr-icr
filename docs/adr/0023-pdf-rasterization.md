# 0023. PDF rasterization with PDFium (pypdfium2)

- **Status:** Accepted
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.4; bundled licenses approved in ADR 0019); agent
- **Related:** BUILD_PLAN §5.2; threat model T02, T03; ADRs 0019, 0022

## Context

Banks scan to PDF as often as to TIFF. The decoder must turn each PDF page into the scan's pixels,
at the scan's own resolution and the right way up, without interpreting any active content.
PyMuPDF and Ghostscript are excluded (AGPL).

## Options

| Option | License | Approach |
|---|---|---|
| **pypdfium2 5.15.2 (PDFium 159)** | Apache-2.0 / BSD-3-Clause, plus bundled licenses approved in ADR 0019 | Render each page like a viewer. The checked build has no V8 (no JavaScript engine) |
| pypdf 7.1.1 | BSD-3-Clause, pure Python | Extract the page's embedded scan image without rendering |

## Evidence

`scripts/spikes/pdf_rasterizers.py`: synthetic scanner-style PDFs at 300 DPI, compared with the
source pixels (mean absolute difference; under 3 grey levels counts as correct). Indicative timings
are from a cloud container.

| Layout | PDFium (product path) | pypdf extraction |
|---|---|---|
| One JPEG image per page | OK (0.1) | OK (0.04) |
| CCITT G4 bitonal | OK | OK |
| One Flate image | OK | OK |
| **Page built from two strips** | OK | **Fails**: returns one strip (850 × 550) |
| **Page with `/Rotate 90`** | OK, upright | **Fails**: sideways (1100 × 850) |
| Stamp annotation over the page | Drawn, as a viewer shows it | Ignored |

Speed: 20–40 ms per page for PDFium and 8–30 ms for pypdf, both negligible.

**PDFium quirks found:**
- **Off-by-one size:** PDFium rounds the bitmap size up through floating-point error (851 instead of
  850 px). The decoder crops that rounding pixel.
- **Encryption:** an encrypted PDF with an empty user password opens silently. The decoder checks the
  security handler and refuses it (`pdf_encrypted`), as it does for password-protected files (PDFium
  error 4).

## Decision

**PDFium via pypdfium2:**
- Each page renders at the resolution of its largest image (72–600 DPI; 300 if it has no image), so a
  scan keeps its own pixels.
- The bit depth of that image marks bitonal scans for QA.
- A page with text or drawings whose images cover less than half of it is not a scan (added
  2026-12-29): it renders at 300 DPI and counts as 8 bits. Before, one pasted 1-bit signature made a
  form filled in on a computer count as a black-and-white scan, drawn at the signature's resolution.
- Forms are never initialized (`may_draw_forms=False`). Annotations are drawn, matching what a person
  sees in a viewer or on paper.
- A PDF with answers typed or ticked in fillable fields is refused (`pdf_form_answers`, added
  2026-12-29), because those answers are not drawn and would be lost without a word. The entries are
  read as data; the form engine stays off. "Print to PDF" turns the answers into page content.
- No action, link, JavaScript or external reference is ever executed or fetched. The tests check this
  with a local HTTP listener and a Launch action.
- pypdf stays a development dependency, for building test PDFs.

## Consequences

- Rotated and multi-strip scans come out right without special cases.
- PDFium is native code: it runs only inside the sandboxed decoder (ADR 0022), and it is kept
  patched through Dependabot and OSV-Scanner.
- **JBIG2** isn't covered by the spike, because no open encoder was at hand. PDFium decodes JBIG2.
  Real bank scans in 1b will show whether it occurs.
