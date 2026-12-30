# Customer demo script

For the person showing the demo (`docs/plans/demo.md`, item 9). About 20 minutes, plus questions. Installing the
demo is described in `deploy/demo/README.md`.

**The message:** a filled paper form goes in, the computer reads it, people check every value, and clean data comes
out. All of it runs on the bank's own server.

## Rules for every demo

- **Use only the sample forms.** Never load a customer's filled form or a real NID, even if they offer one. If they
  want to try writing, let them fill the printed blank form with invented details.
- **Don't quote an accuracy number.** See [What we may say](#what-we-may-say).
- **Don't leave the demo with the customer.** It is not for real work, and the licence duties for handing it over are
  not settled. On a customer's server, run `sudo ./demo.sh wipe` and delete the folder before you leave.

## The day before

1. Install the demo with `--no-samples`, so that the form you upload is the only one in the queue. If it is already
   installed with samples, wipe it and install again.
2. Run `sudo ./demo.sh people two`, so that a second person checks the important fields (as installed, one account
   does everything). Then open four private windows or browser profiles: `operator1`, `operator2`, `senior1`,
   `supervisor1`. Accept the certificate warnings in each. Set the browser zoom so that the back row can read it.
3. Rehearse the whole script with `live-1.tif` and time it. **Write down what the computer misreads in it:** you
   will point at those fields, and they can differ between builds of the demo.
4. Run `sudo ./demo.sh reset`, then prepare two things:
   - Take `live-4.tif` through every step to a finished result. This is your spare if something fails.
   - Upload `live-3.tif`. It is a poor scan that the system stops on purpose.
5. Print pages 1 and 3 of `live-1.tif`, to hold up at the start (the others are blank backs and a dummy card copy), and `blank-form.pdf`.
6. As `operator1` and `operator2`, open Check and see that no fields are waiting.

Sign in again shortly before you start. Home shows when each session ends.

## The demo

### 1. The problem (2 minutes, no screen)

Hold up the printed `live-1` form.

> "A form like this is typed in by hand today. It is slow, and a wrong digit in an NID or an account number is
> found late. We let the computer do the first reading, and your people check it."

Ask how many forms they handle in a month and who types them. Use their answer in the rest of the demo.

### 2. Upload (2 minutes, `operator1`)

Upload → Choose files → `live-1.tif` → Submit the batch.

> "This is a scanned form with invented details. The system checks the file, recognises which form it is,
> straightens the page and reads the fields. Nothing goes to the internet."

If the server is yours and the network cable can be pulled, pull it now. The fields are ready within
about 10 seconds of "Every file is accounted for."

### 3. Check what the computer read (6 minutes, `operator1`)

Open Check. The values to check are listed on the left, the form is in the middle with the current value outlined, and
the value the computer read is on the right, under its piece of the form.

- **A right value:** press Enter. Do a few quickly, so that they see the pace.
- **Monthly income:** the applicant crossed out the second digit and wrote a 1 above it. The computer read 125000.
  Correct it to 115000.

  > "It makes mistakes, and handwriting is hard. That is why a person confirms every value. Nothing is accepted
  > automatically."

- **A field without a value:** some important fields arrive blank. Type them.

  > "Important fields, such as the NID and mobile numbers, are entered by two people separately. One of them starts
  > from the computer's reading. The other sees only the form, so a wrong reading can't mislead both."

- **Bangla:** press the language icon at the top right, choose **বাংলা**, do one field, and switch back.

Go on until no fields are waiting. The form has 34 fields.

### 4. The second person (3 minutes, `operator2`)

Open Check. Only the 11 important fields are listed, and nothing the first person entered is shown. For the NID number, **type one digit wrong on purpose** and
tell them so.

> "The second person can't see what the first one entered."

The system may ask you to confirm an unusual value. Press Enter again to keep it. Finish the other fields correctly.

### 5. The disagreement (2 minutes, `senior1`)

Open Settle. The NID number is waiting, with both values under the picture.

Press **Alt+D** to show the whole form with the field outlined. The character that differs is marked.
Then press **1** or **2** for the right value: it is saved at once.

> "The two entries differed, so a third person decides. The mistake never reached your system."

If another field is waiting too, you mistyped it. Decide it the same way.

### 6. The result (2 minutes)

As `supervisor1`, open Forms and then the form. Each value says how it was decided. Choose Download, then **For Excel
(CSV)**, open the file and point at the NID number and the corrected income. The History tab now shows the download.
If it asks for a recent sign-in, sign in again and come back to the form. (`sudo ./demo.sh results` on the server still
gives the same values for every form.)

> "This file can go into your core banking system. It can also be sent to another system automatically."

### 7. When something goes wrong (2 minutes, `supervisor1`)

Overview → Stopped documents. The poor scan is there with its reason, "A page could not be aligned".

> "The system does not guess and does not lose a form. If it can't handle one, it stops it, says why, and a
> supervisor decides."

Stay on this list. Don't open Configuration or Audit with other users: those pages are not built yet.

### 8. Close (1 minute)

> "Which of your forms gives you the most work? If you send us the blank form, we can set it up and show you this
> again with your own form."

Ask for the original PDF of a **blank** form. Setting it up follows `docs/form-setup-guide.md`. Don't promise a day:
the time it takes has not been measured.

## What we may say

| Topic | We may say | We may not say |
|---|---|---|
| Accuracy | "It reads much of the form, and a person confirms every value." | Any percentage, "99%", or "better than people" |
| Handwriting | "It reads English capitals and digits in boxes best. Long lines such as addresses are often wrong." | That it is proven on real handwriting. We have tested only computer-made forms. |
| Bangla | "The screens are in Bangla. Bangla handwriting is typed by a person today; reading it is planned." | That it reads Bangla |
| NID cards | "Reading the English part of NID cards is planned." | That it reads NID cards, checks if a card is genuine, or connects to the Election Commission |
| Time saved | "We expect less typing, and we will measure it with you." | Any number of minutes, people or taka saved |
| Security | "It runs on your server and needs no internet. Important fields are entered twice, and actions are recorded in a log that shows tampering." | "Certified", "penetration tested" or "approved by Bangladesh Bank" |
| Readiness | "This is a demo. Before real work we finish accuracy tests, an outside security test, and backup and recovery tests." | That they can start using it now, or a date we have not agreed |

The accuracy figures in ADR 0045 come from computer-made forms. They are for our own choices and are not for customers.

## Questions they may ask

- **"How accurate is it?"** "We don't give a number until we have measured it on real handwriting. We would then
  measure it on your forms, on your premises, field by field."
- **"Can we try our own filled forms?"** "Not in this demo. Real forms need an agreement and a secured machine at
  your office. A blank form is enough to start."
- **"Does it use ChatGPT or a cloud service?"** "No. The reading model is on this server."
- **"Can it accept values without a person?"** "Not today. It comes later, and only for fields that reach the
  accuracy you agree to."
- **"Can it connect to our core banking system?"** "It writes JSON and CSV files, and can send results to another
  system or let that system fetch them. We would check together what yours accepts."
- **"What does it need?"** "The demo runs on one server with 4 cores and 8 GB of memory, without a graphics card. We
  size the real system from your number of forms."
- **"What does it cost?" or "When can we have it?"** Write it down and come back with an answer.

## If something fails

| Problem | Do this |
|---|---|
| No fields appear after the upload | Wait 20 seconds and press Check again. Then use the finished `live-4` result and go on from step 6. |
| You pressed Enter on a wrong value | Alt+U within 30 seconds |
| Signed out | Sign in again. Saved fields are kept. |
| The page does not open | `sudo ./demo.sh status`, then `sudo ./demo.sh start` |

## After the demo

Write down the forms they named, their monthly volume, their questions, and anything we said we would find out.
Then run `sudo ./demo.sh reset`.
