# ADR 0050: One account does every step in the demo

Date: 2026-12-30. Status: accepted when its pull request is merged. Decider: the project owner, on 2026-12-30 ("it
should be just one account from upload to export"). Changes ADR 0030 and ADR 0043 for the demo kit only.

## Context

Taking one form through the demo needed up to four accounts: an operator, a second operator for the important
fields, a senior for differences and a supervisor for the result. People trying the demo spent their time signing
in and out.

## Options

1. **One account with every role, second check kept.** Doesn't work: nobody may give both blind keys of a field.
2. **One person gives both keys.** Everything important is typed twice, and it isn't blind.
3. **One account, one check.** Chosen, as an installation setting.

## Decision

1. **`review.one_person`**, off by default and **refused when the environment is production**. With it:
   - every field gets one key: no blind second key, no QA sample, so nothing to settle;
   - a skipped value returns to the same person, after everything else;
   - a value a supervisor sends back returns to the same person, **before everything else**, even before the
     form they have open, which then goes on where they left it (changed 2027-01-02, see below).
2. **`demo1`**, a synthetic user of the development and demo sign-in server, is an operator and a supervisor.
   Roles and their permissions don't change, and it can't change the configuration.
3. **The demo kit turns it on.** `demo.sh people two` brings the second check back, for showing how a bank works.
4. **It counts for forms uploaded after the change.** A form already waiting for a second person still needs one:
   the two blind keys of a field never come from one person.
5. **Unchanged:** a person confirms every value, everything is audited, and a download needs a recent sign-in.

## Evidence

- `backend/tests/db/test_review.py`: one person finishes a form alone; skipped values return to
  them last, sent-back values first; an older form keeps its second check. `backend/tests/core/test_config.py`:
  refused in production.
- `deploy/demo/test.sh --browser`: both ways of working, in a browser, on the installed kit.

## Change of 2027-01-02: sent-back values come first

Sent-back values used to come last too. In the demo that meant never: one waited behind more than 300 fields of
other forms, and raising its form's priority didn't help. The person who sends a value back is the one who types
it again, so it is now their next one. With two people nothing changes: whoever typed a value isn't offered it
again (ADR 0040).

## Consequences

- Sending a value back puts down the form the person has open: what they typed there and hadn't saved, in another
  browser tab, has to be typed again.
- **Mistakes are caught less often.** A wrong reading that the person confirms goes straight into the result.
- **Reading accuracy looks better than it is** when it is compared with values one person confirmed. Compare with
  what was meant to be written, or with a second check.
- Banks keep separate roles and the second check. Changing that for real work needs a new decision.
