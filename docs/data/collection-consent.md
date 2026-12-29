# Handwriting collection: information sheet and consent form (draft)

| | |
|---|---|
| **Status** | **Draft v0.2 for review (2026-12-29). Not for use yet.** Needs legal review under the Personal Data Protection Act 2026 and a Bangla translation before any session. Bracketed items are filled in once decided (`docs/data/handwriting-collection.md` §11). |
| **Date** | 2026-11-30, revised 2026-12-29 |
| **Used by** | `docs/data/handwriting-collection.md` §6 |

The writer keeps a copy of the information sheet. The signed consent form is kept by the data
custodian, apart from the samples.

---

## Part 1: Information sheet

**Who we are.** [Company name and address] builds software that reads handwritten and printed paper
forms for banks and other organizations in Bangladesh.

**What we are asking you to do.** Fill in some blank bank-style forms by hand, copying made-up
details from printed sheets we give you. A session takes about 90 minutes, with breaks.

- **If you write as a customer:** one session, 3–5 forms.
- **If you write as a bank officer:** 20–40 forms over about [number] sessions on different days. You can
  stop after any session, and you are paid for each one you attend.

**Use only the made-up details.** Never write your own name, address, phone number, NID number or
any other real details about yourself or anyone else. **Do not use your real signature** on the
forms: invent a different one for each made-up person.

**What we collect:**
- the forms you fill in, which show **your handwriting**, and scans of them;
- a few facts about you, in ranges: age band, gender, education level, region where you went to
  school, which hand you write with;
- your name, phone number and payment details, only so we can pay you and handle any later request
  from you. These are kept separately, with this consent form, which records your writer ID. Your
  forms are labelled only with that ID. Only our data custodian can match the ID to you, and does so
  only to pay you or to act on your own request.

**Why.** Your handwriting helps us:
- test how accurately our software reads handwriting;
- train the software's recognition models;
- measure how quickly operators can check forms;
- show results to potential customers as summary figures, such as accuracy percentages.

**Who sees your forms.** Only named people bound by a confidentiality agreement:
- the session staff, who may work for [our company / a research firm we contract], at the session;
- our staff who carry the sealed forms, scan them and manage the data;
- annotators who check what was written, and data-entry operators who test our software on the forms.

After the session, your forms are scanned and used only inside a secured room in Bangladesh whose
computers cannot send data to the internet. Your forms are **never** sold, published, or given to
customers or anyone else. Customers see only summary figures.

**Models.** The recognition models trained partly on your handwriting become part of our software,
which is installed at customers' sites. The models do not contain your forms, but they have learned
from them.

**How long we keep it.**
- **Scans and labels:** at most [5 years] after your last session, then deleted.
- **Paper forms:** [destroyed after scanning and checking].
- **Your contact and payment details:** [as long as accounting law requires].

**Payment.** [Amount] for each session, paid even if you stop part-way.

**Taking part is your choice.** You can stop at any time during the session without giving a
reason. Afterwards you can ask us to delete your forms by contacting [contact]:
- We remove them from all data that is still being worked on, within [N days].
- Test sets that are already frozen are replaced by a new version without your forms, and the old
  versions, with their backups, are deleted within [N days]. Only summary figures already reported stay.
- Models already trained before your request are not retrained, but no new model will use your forms.

**Your rights.** You may ask what we hold about you, ask for corrections, or complain to [contact],
and to the authority named under the Personal Data Protection Act 2026 (the National Data Management Authority)
[contact once it is taking complaints].

**Questions.** [Contact name, phone, e-mail.]

---

## Part 2: Consent form

Writer ID (filled in by staff): ____________

Please tick each box you agree with.

- [ ] I am 18 or older.
- [ ] I have read the information sheet, or had it read to me, in [Bangla / English], and I could ask
      questions.
- [ ] I will write only the made-up details I am given, and I will not use my real signature on the
      forms.
- [ ] I agree that [company] collects my handwriting on these forms and the range facts about me, and
      uses them to test and train its software as described.
- [ ] I understand that models trained partly on my handwriting are installed at customers' sites,
      without my forms.
- [ ] I know how many sessions I am asked to attend, and that I can stop after any of them.
- [ ] I understand that I can stop at any time and later ask for my forms to be deleted, with the
      limits described.

Name: ______________________ Signature: ______________________ Date: ____________

Staff member: ______________________ Signature: ______________________

---

## Notes for the reviewer (not shown to writers)

- The law is the **Personal Data Protection Act 2026** (Act 63 of 2026, http://bdlaws.minlaw.gov.bd/act-print-1692.html, read
  2026-12-29). It repealed the 2025 Ordinance (s.44) and counts as in force from 2025-11-06, except
  s.23 and ss.31–35. The Bangla text is authoritative; the readings below are ours, not legal advice.
- **Is handwriting biometric data?** The definition (s.2(14)) covers measured behavioural traits that
  can identify a person. It doesn't name handwriting. Biometric data is sensitive data (s.2(21)), which
  needs specific consent (s.7). **Confirm with counsel** whether it applies and whether this form is
  enough.
- **Notice:** consent must state the purpose, the retention period, any transfer and how to withdraw
  (s.5(2)), and we must be able to prove it (s.5(4)).
- **Withdrawal** requires erasing the person's data (s.13(2)); processing done before it stays lawful
  (s.13(4)). That is why old frozen test sets are deleted, not only replaced.
- Confirm that the trained-models clause (no retraining after withdrawal) is acceptable under s.13.
- Confirm the retention periods (5 years proposed; regulations under s.18 may set a limit) and the withdrawal response time.
- The Bangla translation should be checked by back-translation.
