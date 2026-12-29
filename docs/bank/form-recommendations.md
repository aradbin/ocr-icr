# Form design and scanning: recommendations for the bank

| | |
|---|---|
| **For** | The pilot bank's meeting on its account opening form (AOF) and its scanning process |
| **Status** | Recommendations, not requirements. The platform works without them (see "Without these"); each one reduces manual work or errors. |
| **Date** | 2026-11-29 (Phase 1 plan §6.3, step 20) |
| **Evidence** | Measured on synthetic scans of our demo AOF: ADRs 0022–0025, 0035; Phase 1 steps 7–9 and 19. Real pilot scans will refine the numbers in Phase 1b. |

The platform reads a scanned form in four machine steps before a person keys anything:

1. it checks the scan's quality;
2. it **identifies** which form, version and page it is;
3. it **aligns** the page to the form's template;
4. it **cuts out each field**, so an operator sees exactly that field.

Each recommendation below makes one of these steps more certain. Where a step is uncertain, the page
goes to a supervisor instead of being guessed.

## 1. A QR code on every page, naming the form version and page

**What:** a small QR code printed on each page.
- **Content:** a fixed text that names the form, its version and the page, for example
  `DBL-AOF-IND v1.0 p1`. No customer data, and no sequence number.
- **Size and placement:** at least 15 × 15 mm, with 3 mm of white space around it, in a corner
  away from fields and stamps.
- **New versions:** a new printing of the form with changed fields gets a new version in its QR
  code.

**Why:**
- A readable QR code identifies a page with certainty, whatever is handwritten on it. In our tests,
  page 1 of the demo form, which carries a QR code, was identified in every scan, including blurred
  and noisy ones at 200 DPI.
- Pages without a QR code are identified by comparing their layout with the templates. That works
  well for clearly different pages.
- When two versions of a form look almost the same, the comparison cannot tell them apart, and each
  such page waits for a supervisor to classify it. A QR code per version removes that work.
  Versions that coexist in branches for months are the common case.

**Cost:** a change to the print file only. QR codes print reliably with ordinary office and offset
printing.

## 2. Corner marks on every page

**What:** four solid black squares or L-shapes, about 5 × 5 mm.
- **Placement:** one near each corner, at least 8 mm inside the page edge, so scanners do not cut
  them off.
- **Spacing:** no text or fields within 5 mm of them.

**Why:**
- Alignment works without marks, by matching the printed lines of the form. In our tests it was
  accurate to under 0.5 mm on every synthetic scan, with and without marks.
- Marks make alignment more reliable when a page is badly rotated, scaled or skewed.
- They also give an independent check: if the marks do not agree with the alignment, the page goes
  to a person.

**Cost:** a change to the print file only.

## 3. Character boxes for the critical fields

**What:** one box per character, about 5 mm wide and 7 mm high, with the number of boxes fixed.
- **Fields:** NID number, mobile number, account number, amounts, and dates as `DD MM YYYY`.
- **Style:** thin box lines (0.25 mm or less), in a light colour if possible (see 4).
- **Labels:** labels go outside the boxes, never inside.
- **Our demo form** uses character boxes for these fields.

**Why:**
- Writing one character per box separates the characters. That is what automatic recognition
  (Phase 2) needs to read handwriting reliably, and it is also easier for operators keying from the
  crop.
- A fixed number of boxes catches a missing or extra digit, because a 13-digit NID has 13 boxes.
- Free lines invite joined handwriting, characters across the line, and corrections between
  words, which are harder to read for people and machines alike. Our synthetic edge cases
  (`outside_box`, `overwrite`, `strike_through`) exist to test exactly these.

**Cost:** a layout change. Critical fields may need more space on the page.

## 4. Drop-out ink for box lines (longer term)

**What:** box lines and field guides printed in a colour that the scanner removes, typically a
light red or blue specified with the printer and the scanner model, so only the handwriting
remains. Labels and corner marks stay black.

**Why:**
- Box lines touching handwriting are the main source of recognition errors on forms.
- Removing them in the scanner is more reliable than removing them in software.

**Cost:**
- colour printing of the form;
- scanners set to drop that colour, and tested with each scanner model.

Worth doing at the next large reprint, not before the pilot.

## 5. Layout habits that help

- **Margins:** keep every field at least 10 mm from the page edge. Our quality check warns when
  writing reaches the edge (`content_at_edge`), because scanners crop and shadow the edges.
- **Stamps:** give the branch stamp and the officer's signature their own boxes, away from customer
  fields and corner marks. A stamp over a field hides writing, and in our alignment tests a stamp
  over a corner mark was the only cause of a correct page being sent to a person.
- **One field, one box:** no two fields sharing a box, and no pre-printed text inside a writing box.
- **Signature and photo boxes:** large enough, and clearly bordered. The platform checks that they
  are filled.
- **Checkboxes:** at least 4 × 4 mm, with the label beside them, not inside.
- **The version printed in small text** on each page as well, for people.

## 6. Scanning (the capture standard, BUILD_PLAN §2.4)

- **300 DPI, greyscale (8-bit) or colour.** Scans below 200 DPI are refused, and below 300 DPI get
  a warning.
- **Never black-and-white (1-bit, "TIFF G4") scans** of handwritten forms. They destroy faint
  handwriting, and the platform refuses them: such a page appears in the supervisors' "Refused
  pages" queue as *"Scanned in black and white only (scan in greyscale)"*. A setting can accept them with a warning,
  but in our test on made-up forms far more values were then read wrongly. Use it only where greyscale is impossible.
- **File formats:** lossless PNG or TIFF (LZW), or JPEG at quality 90 or more. PDF from the scanner
  is fine.
- **Duplex is fine:** blank backs are detected and dropped.
- **Attachments:** stapled attachments, such as an NID copy, may be scanned with the form, and are
  kept with it as attachments.
- **Pages:** keep a form's pages together and in order. A missing page stops the document and
  shows it to a supervisor, as `page_missing`, rather than letting it through.

## Without these

The platform still works on the bank's current form:

- pages are identified by their layout;
- pages are aligned by their printed lines;
- anything uncertain goes to a supervisor: classification, manual four-corner alignment, or review.

The recommendations reduce how often that happens. Which ones the bank adopts, and when, is the
bank's decision. We will measure their effect on the pilot's own scans in Phase 1b: alignment
success rate and handling time (plan §12).
