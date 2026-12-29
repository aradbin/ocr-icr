# 0042. Become market-ready on our own data, without a pilot bank

- **Status:** Accepted in principle by the human on 2026-11-30 (direction and decisions 1–4 below).
  The protocol and procedure amendment it introduces were approved on 2026-12-29. The consent form
  still needs legal review. Order of work amended by ADR 0043 (demo first).
- **Date:** 2026-11-30, revised 2026-12-29
- **Deciders:** human approver; agent
- **Related:** BUILD_PLAN v3 (§0.2, §2.6, §5.3, §6.1, §7, §11); `docs/plans/phase-0.md` §12;
  `docs/plans/phase-1.md` §13; `docs/data/handwriting-collection.md`;
  `docs/data/collection-consent.md`; `docs/security/data-handling.md` §12; ADRs 0007, 0008, 0016

## Context

BUILD_PLAN v2 assumed a pilot bank from Phase 0 onwards. It would give us real filled forms for the
golden set (Phase 0b), a staging environment, its identity provider and pilot operators (Phase 1b),
and a live pilot and security sign-off (Phase 3). Phase 0 and Phase 1 cannot close without it.

The human reported on 2026-11-30 that this is not how banks buy. A Bangladeshi bank does not share
customer forms with a vendor whose product it has not seen working. It publishes an RFP once it is
convinced, evaluates bidders, often with a demonstration or proof of concept on its own forms, and
then awards a contract. So the product has to be **market- and production-ready before any bank
engages**, and the evidence must come from data and infrastructure we control.

Constraints that still apply: no real customer data in the repository or cloud sessions (CLAUDE.md
rule 1); nothing leaves the premises at runtime (rule 2); model choices are benchmarked on our data
(BUILD_PLAN §1 rule 2); the security gates in BUILD_PLAN §5.3.

## Options

1. **Wait for a pilot bank (v2 plan).** Keep 0b and 1b blocked. Simple, and the evidence would be the
   best possible. But by the human's account it never starts, because banks want proof first.
2. **Synthetic data only.** Build Phases 2 and 3 on `synthgen` output. No collection effort or
   privacy work. But synthetic handwriting is rendered fonts (ADR 0015): it says nothing reliable
   about handwriting recognition accuracy or operator speed, and the plan already forbids accuracy
   claims on synthetic data (phase-0 §10).
3. **Our own handwriting collection plus our own reference environment.** Paid, consenting volunteers
   hand-fill blank forms with fictional identities. We scan them under bank-like conditions, hire
   operators and buy a reference server. Real handwriting, real scanners and real operator timing,
   with ground truth largely known in advance. Costs money and organization; the volunteers'
   handwriting is personal data and needs consent and controls.
4. **Public handwriting datasets.** Useful for model research, but many common ones are licensed for
   research or non-commercial use only (CLAUDE.md rule 3 needs approval for each), none uses
   Bangladeshi bank forms, and none can serve as our golden set.
5. **Smaller institutions first** (non-bank financial institutions, microfinance institutions,
   insurers) as a first real customer. Possibly easier to start with, but timing is outside our
   control.

Options 4 and 5 complement option 3; they don't replace it.

## Evidence

- **Bank forms are public.** Banks publish their blank KYC and account forms on their websites, for
  example NRB Bank's individual KYC profile form
  (https://www.nrbbankbd.com/wp-content/uploads/2023/01/KYC_Individual_English_jan_2023.pdf) and
  Uttara Bank's KYC form for deposit accounts
  (https://www.uttarabank-bd.com/downloads/KYC_-_Fixed_Deposit,_Savings_Scheme,_Special_Scheme_Account.pdf).
  Accessed 2026-11-30.
- **The forms share their content, not their layout.** BFIU Circular Letter 01/2017
  (https://www.bfiu.org.bd/pdf/circular/aml/jan162017bfiul01.pdf, read 2026-12-29) issues a **Uniform Account
  Opening Form and KYC Profile Form** for all scheduled banks. Every bank's form must contain its
  information; a bank may add more (paragraph 5). The form may be printed in Bangla, English or both, but
  **mandatory fields must be collected in both languages** (paragraph 6). Its template uses dotted
  lines, not character boxes. Circular Letter 03/2017 only amends one definition, and BFIU's list of
  circular letters showed no replacement on 2026-12-29. So the fields can be reused across banks, but each
  bank's layout still needs its own Form Definition, and Bangla fields limit what the English-only MVP can
  automate.
- **Bank tenders ask for OCR with Bangla and English.** Meghna Bank's RFP for an NID verification
  system lists OCR extraction with Bangla and English support
  (https://www.meghnabank.com.bd/public/images/392538_RFP%20Notice%20of%20NID%20Varification%20System.docx,
  accessed 2026-11-30).
- **There are incumbents.** The Bangladesh Computer Council awarded a contract in December 2019 for
  further improving the Bangla OCR developed by the ICT Division and integrating handwriting
  recognition, to a joint venture of REVE Systems and Apurba Technologies (https://www.bppa.gov.bd/contract-award-details/contract-awards-11524.html,
  accessed 2026-11-30).
- **Our tooling already fits option 3.** `synthgen` generates fictional values and the ground truth
  for them. The dataset manifest has a writer `group_key`, and the validator refuses a group that
  spans two splits (`ocricr.core.schemas.dataset`). The pseudonymization, labelling (ADR 0007),
  dataset versioning (ADR 0008) and evaluation harness (ADR 0016) tools from Phase 0a run unchanged
  inside a controlled environment. The Phase 1 product itself can verify collected forms.
- **Sample sizes are known.** Phase 0 plan §11 gives the forms needed to support accuracy claims:
  about 300 forms for golden v1, and at least 1,500 test plus 1,000 calibration forms for v2.

## Decision

Option 3, with options 4 and 5 pursued alongside where they help. The human approved on 2026-11-30:

1. **No pilot bank before an RFP.** Phase exits that v2 measured at a pilot bank are measured on our
   collected data, on our reference server, with our hired operators. A bank's own forms are first
   seen in an RFP proof of concept or after contract award.
2. **A handwriting collection programme** under `docs/data/handwriting-collection.md`: consenting,
   paid volunteers; fictional identities; bank-like forms, pens and scanners; data kept in our
   controlled environment.
3. **Public blank bank forms** may be used to build Form Definitions and private demonstrations. They
   are kept out of the repository, like the pilot form under the Phase 0 decision on 2026-11-24, and
   are not used in published marketing material without permission from the bank.
4. **We buy a reference server** to the Tier S spec in phase-0 §4.10 and measure performance budgets
   on it.

On 2026-12-29 the human chose the recommended answers on the staged budget, who runs the sessions, the
venue, the bank forms, retention and cloud sessions (never): `docs/data/handwriting-collection.md` §11.
Still open: the amounts, a named engineer for the controlled environment, and the final consent terms
after legal review.

BUILD_PLAN becomes v3. Phase 3 is split: **3a market readiness**, no bank needed, and **3b first
customer go-live** after contract award. Fast onboarding of a new form moves forward from Phase 5
into 3a, because an RFP proof of concept gives days, not weeks. The Bangla UI moves forward from
Phase 6 into 3a.

## Consequences

- Phases 0 and 1 can close without a bank. Phase 0 step 14 starts as soon as the controlled
  environment and the first volunteers are in place.
- Accuracy and handling-time figures describe **our collected data**, not a bank's production
  traffic. Every report and sales document says so. Officers' habits, old forms, poor branch scanners
  and real attachments are only approximated. Expect lower automation on a bank's unseen form in a
  proof of concept than on forms we trained on. The quality targets in BUILD_PLAN §2.6 stay
  provisional until a first customer confirms them.
- Phase 2 must show that recognizers generalize to **form layouts held out of training and
  calibration**. A proof of concept is a new form. A second form is kept back, unused, for the Phase 3a
  PoC rehearsal, because each form can be new only once (`handwriting-collection.md` §3).
- Form Definitions of public bank forms carry template images, so they and any synthetic-replacement
  derivatives of collected forms on them stay in the controlled environment (decision 3).
- The volunteers' handwriting is personal data under the Personal Data Protection Act 2026 (Act 63 of
  2026), which replaced the 2025 Ordinance. We
  become its controller. The data-handling procedure gains §12, the consent form needs legal review
  and a Bangla version, and the threat model gains the collection data as an asset before the first
  session.
- Open question 8 (where training runs) gets a usable answer for collected data: our own lab can
  train on it, and models trained on it may ship, within the consent. Bank data later still follows
  the procedure's §7.
- New tooling, built under the revised phase steps (approved 2026-12-29): an instruction-sheet generator
  in `synthgen`, and pairing of scanned forms with their sheets.
- Costs: volunteer payments, printing, a few scanners, the reference server, hired operators, an engineer
  to run the controlled environment (AI coding agents never see collected data), a **GPU training
  machine** there before Phase 2, and a third-party penetration test in Phase 3a. Only collection waves 0
  and 1 are budgeted first; the rest follows from their timings.
- Revisit this decision if a bank or other customer offers real forms before the RFP stage. A real
  customer golden set would then take precedence for acceptance claims.
