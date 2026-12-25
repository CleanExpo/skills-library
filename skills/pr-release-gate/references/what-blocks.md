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

P0: that harm reaches people as soon as this ships, on a path most users take.
P1: that harm reaches someone in normal use. P0 and P1 both block.
P2: everything else. It does not block. The builder puts all P2s in ONE follow-up ticket.

Normal use is ordinary people taking ordinary steps, and the ordinary mishaps that come with
them: a double click, a retry, two open tabs, a dropped connection, a service that is down,
a slow reply. It is not input built to defeat the code, someone damaging their own work on
purpose, or a state you cannot show how to reach.

These four still block. Their harm is the one the test, check, guard or instruction exists
to stop:
- a regression test that cannot fail when the bug it names comes back
- a check, test or assertion that was weakened or deleted
- a guard that does not guard: in normal use it lets through what it exists to stop
- a wrong safety instruction or figure that a technician would act on
For a test or a check, the normal step is a later code change that brings the bug back unseen.

Every blocking finding starts its `reproduction` with one line:
  HARM: <which harm above> | WHO: <who is hurt> | STEPS: <the normal steps that cause it>
If you cannot name the harm, it is not blocking: report it as P2. Never drop it, and never
invent a harm to keep it. Judge what the defect does, not how it was written up: a finding
that shows a harm above but lacks the line still blocks, so write the line. If the harm is
real and the steps are normal but you are unsure how often it happens, it blocks.
