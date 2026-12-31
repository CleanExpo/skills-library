════════ WHAT BLOCKS: THE ONLY DEFINITION OF P0 AND P1 ════════

This replaces any other description of P0, P1 or "blocking" in this brief (founder ruling
22.1, 25/12/2026).

A finding blocks only if, IN NORMAL USE, it could do one of these:
- lose money, or charge or pay someone wrongly
- leak data to someone who should not see it
- give wrong figures or a wrong report
- lose someone's work
- lock a customer out
- break the law
Telling someone a thing was done when it was not ("sent", "saved", "paid") is a wrong report.

P0: that harm reaches people as soon as this ships, on a path most users take.
P1: that harm reaches someone in normal use. P0 and P1 both block.
P2: everything else. It does not block. The builder puts P2s in ONE follow-up ticket.

Normal use is ordinary people taking ordinary steps, and the ordinary mishaps that come with
them: a double click, a retry, two open tabs, a dropped connection, a service that is down,
a slow reply. It is not odd input that harms only the person who sends it, someone damaging
their own work on purpose, or a state you cannot show how to reach.

These six block as P1 or P0 too:
- someone gets data, money, access or an action they are not entitled to, EVEN IF THEY HAVE
  TO TRY: a changed address, a forged request, crafted input. Trying is the normal step here.
  Someone who can already edit this code or run commands on its machine gains nothing new,
  so that alone is P2.
- a build, type-check, lint or test run that this change breaks. Name the command and what failed.
  One that fails the same way without this change, or only on your own machine, is P2.
- a regression test that cannot fail when the bug it names comes back
- a check, test or assertion that was weakened or deleted
- a guard that does not guard: in normal use it lets through what it exists to stop
- a wrong safety instruction or figure that a technician would act on
The harm of a broken build or test run is that nothing safe can be released from this commit. The
harm of the last four is the one the test, check, guard or instruction exists to stop.
For a test or a check, the normal step is a later code change that brings the bug back unseen.

ONLY HARM THIS CHANGE ADDS BLOCKS IT (founder rulings, 30/12/2026 and 01/01/2027). At base_sha,
do the same steps already do the same harm to the same people? If so it is P2, however serious,
even if this change moves, rewords or partly fixes it. Read base_sha yourself
(`git show <base_sha>:<file>`), start the title ALREADY ON MAIN and cite the file, line and
steps there. It goes on the owner's private list, not the ticket.
If not, or you did not compare, judge it as added. Always added:
- more harm, or people who could not reach it now can
- a new copy, or a new button, link or call straight to it
- a warning, check or limit that held it back is gone
- a new file, script or migration that does the harm or sets it off when run
- the change says it fixed this fault in this place, and the same steps there still do it
More visitors alone does not count.

Every blocking finding starts its `reproduction` with one line:
  HARM: <which harm above> | WHO: <who is hurt> | STEPS: <the steps that cause it>
If you cannot name the harm, it is not blocking: report it as P2. Never drop it, and never
invent a harm to keep it. Judge what the defect does, not how it was written up: a finding
that shows a harm above but lacks the line still blocks, so write the line. If the harm is
real and the steps are normal but you are unsure how often it happens, it blocks.
