# NID card reading: one-page plan

| | |
|---|---|
| **Status** | **Approved** by the human on 2026-12-29. Work in progress. |
| **Goal** | An NID card copy scanned with a form arrives with the name in English, the date of birth and the NID number pre-filled, and differences from the form are pointed out. A person confirms every value. |
| **Data** | Synthetic cards only in the repository and cloud sessions. Real cards only in the controlled environment. |
| **Place in BUILD_PLAN** | Brings the English part of NID cards forward from Phase 5. The Bangla part stays with Phase 6. BUILD_PLAN §2 is unchanged. |

## What is on the cards

| | Old laminated card | Smart card (since 2016) |
|---|---|---|
| Front, English | Name, date of birth, number | Name, date of birth, number |
| Front, Bangla | Name, father, mother | Name, father, mother |
| Back | Address in Bangla, barcode | Address in Bangla, barcode |
| Number | 13 digits, or 17 with the birth year in front | 10 digits |
| Barcode (PDF417) holds | Name, date of birth, number, fingerprint data | Name, date of birth, new and old number |

This comes from public descriptions ([barcode](https://adhikary.net/en/2018/07/17/reading-bangladeshi-nid-and-smart-cards-with-zxing/),
[front](https://aclanthology.org/2023.banglalp-1.13.pdf), [numbers](https://github.com/publicprojects-io/bangladesh-national-identity-card);
accessed 2026-12-29), not an official specification. Step 6 checks it on real cards.

## Work

1. **Card definitions and synthetic cards.** Both card types, front and back, described as data and not in code.
   Synthetic cards have the same field positions and labels, invented values, "SPECIMEN" across them, and no
   emblem, government name, flag colours or face.
2. **Find the card** on a scanned page, straighten it and tell its type and side. One page may hold both sides.
   A card that can't be found or read goes to a person with a reason.
3. **Read the printed English fields** with the reader we have (ADR 0045). To find the lines, compare fixed
   positions with the PP-OCRv6 text detector (licence checked first) and keep the better one.
   *Result (2026-12-29):* neither. Lines found by their darkness and placed by the printed labels read 179 of 180
   fields right on synthetic cards with shifted print; fixed positions 159, the detector (tiny and small,
   Apache-2.0) 165 and 160. The SPECIMEN pattern may count against the detector, so step 6 compares again.
4. **Read the barcode** with zxing-cpp, which we already ship. Its content is untrusted input: size limits, strict
   parsing, only name, date and numbers kept. Fingerprint data is dropped at once, never stored or logged.
5. **Check and show.** Number length, birth year in 17-digit numbers, valid date, print against barcode, and card
   against form. A person confirms each value beside the card image. Number and date of birth stay double-keyed,
   and the second person sees neither the reading nor a difference until they have typed.
   *Result (2026-12-29):* fields of a form name the card fields that state the same value (`card_fields`). A form
   may come with several people's cards: each is matched to its person by the handwriting, and an unclear match
   offers nothing. On 21 synthetic pairs of cards all 126 values reached the right person, with 15% of the
   handwriting's characters wrong.
6. **Measure.** Per field, card type and scan quality on synthetic cards, then on real cards in the controlled
   environment with their owners' written consent. Only counts leave it.

Each step is its own pull request. Step 5 needs PR 111 (pre-filled fields). Steps 4 and 5 update the threat model,
so the human merges those.

## Not in this version

- **Bangla name, parents and address:** people type them until Bangla reading exists. Bangladesh Bank's e-KYC
  guidelines ([BRPD-1 Circular 08 of 2026](https://www.bb.org.bd/mediaroom/circulars/brpd/mar112026brpd-108.pdf))
  ask for both languages, so this version alone does not meet them.
- **Phone photos:** glare, shadow and perspective are separate work. Scans and photocopies come first, because
  that is what arrives with paper forms.
- **Proof that a card is genuine,** and lookup in the Election Commission's database. We read what is printed.

## Done when

- A synthetic form with a card copy goes through the demo kit offline, and the three fields arrive pre-filled.
- A card that differs from its form is pointed out; an unreadable card reaches a person with a reason.
- Accuracy is reported per field and card type, naming the data. We claim no accuracy on real cards before step 6.
- Tests show that fingerprint data and card values never reach storage unencrypted, logs or error messages.

## Risks

- **How often real barcodes can be read is unknown until step 6.** On synthetic cards, straightened first, all
  168 typical copies and 161 of 176 harsh ones were read, photocopies included, and none wrongly. (The first
  version of this plan expected photocopies to fail; that simulation tried them unstraightened and with heavier
  damage.) Print stays the main source, because a front copied without its back has no barcode.
- **Synthetic cards are cleaner than real ones:** lamination, wear and background patterns. Results may drop.
- **The law on forged cards** carries up to seven years in prison
  ([2023 bill](https://www.bssnews.net/news/147263); which act is in force today is not confirmed). Hence the
  SPECIMEN rule in step 1; the generator must not be able to make a realistic card.
