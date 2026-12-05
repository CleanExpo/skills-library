#!/usr/bin/env python3
"""Walk every open PR in a repo, do the safe mechanical steps, and say what each one needs.

WHY (founder, 05/10/2026): "Where are there all these 11 PRs stalled ... Go through them
all and fucking fix them", then "nothing but absolute bullshit ... build the build/test
harness to fix these issues". Eleven Unite-Group PRs sat BLOCKED because every step after
the code was done by hand in a chat: noticing main had gone red, asking Dependabot to
rebase, attesting a receipt that already existed. This does those steps with no model in
the loop, so a PR only waits on the parts that genuinely need judgement (a review) or the
founder (a merge).

It never merges, pushes, edits code or reads a secret. Its only writes are:
  * a `@dependabot rebase` comment, once per head, on a Dependabot PR that is red while
    `main` is green and the PR is behind `main`;
  * `pr_release_gate.py attest` for a PR whose exact head has a verified receipt in a
    local worktree and whose GitHub checks are otherwise all green;
  * for a green Dependabot PR with no receipt, bot_receipt.py: the full gate (independent
    review, issue, publish) when the diff is a pin-only bump, else a fleet board card;
  * for any other green PR with no receipt (mesh, CARSI conveyor, a person's branch), one
    owned board card per head, closed when the receipt appears or the PR closes. Before
    UNI-3575 this was a report line only, and 16 green PRs sat stranded for days.
  * for a PR that is waiting on Phill's click, one board card addressed to him with the PR
    link (MAC-MERGE-READY-<REPO>-<N>), raised once per head and closed when the PR merges,
    closes, or stops being ready (UNI-3620). Before this nothing told him a PR was ready.
Pass --dry-run to do none of them.

"Ready" is never worked out here. Every open PR is put to pr_merge_ready.verdict, the one
owner of the merge rule, and the report and the card repeat its answer. On 28/11/2026 this
script's own copy of the rule (receipt present and its check summary green) called a draft
with four open review threads "MERGE-READY" while the rule said NOT_READY.

Every open PR gets one class (classify, UNI-3748). The class only chooses the next step and
only narrows: a hold recorded on the board (board_outbox hold), an unreadable read or a step
the founder must do first stops the attest, the bot lane and the rebase request, and every
class but READY withdraws a plain merge card (UNKNOWN touches no card).

Usage: pr_shepherd.py --repo CleanExpo/Unite-Group --local /Users/phillmcgurk/Unite-Group [--dry-run]
Exit 0 when it could read GitHub; 2 when it could not: the first read failed (a failed read
is never an empty list), or the merge rule could not be read for a PR (that PR is reported
UNKNOWN, never ready, and nothing is done for it; the other PRs are still handled), or
GitHub could not say how far behind main a red PR is (its line says UNKNOWN, never "0 behind",
and no rebase is asked for it this run). One failed read for one PR never ends the report.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if "--dry-run" in sys.argv[1:]:  # a dry run writes nothing, not even compiled modules
    sys.dont_write_bytecode = True
import board_outbox  # noqa: E402
import bot_receipt  # noqa: E402
import pr_merge_ready  # noqa: E402
import receipt_autopublish  # noqa: E402
import state_write  # noqa: E402

GATE = Path.home() / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
STATE = board_outbox.state_dir()  # ~/.local/state/pr-shepherd, or PR_OWNER_STATE
BOT = Path(__file__).resolve().parent / "bot_receipt.py"
LANE_STARTS = 3  # starts on one head that may end with no result before it goes to the founder
RECEIPT = "nexus/release-receipt"
FIELDS = "number,title,author,headRefName,headRefOid,isDraft,statusCheckRollup"
CLOSED = ("done", "superseded", "cancelled")  # board statuses of a card nobody is waiting on
STUCK = 24 * 3600  # the same head this long in rows 8 to 10 becomes the founder's decision
LANE_LONG = 6 * 3600  # a bot lane running this long is the founder's decision
WATCH_STALE = 65 * 60  # the Mini watcher stamps every 2 minutes
LIST_LIMIT = 120  # seconds for the open pull request list
READ_LIMIT = 60  # seconds for one GitHub read, comment or local git call
CYCLE_LIMIT = 20 * 60  # seconds for a whole cycle; PR_OWNER_DEADLINE (a time) overrides it
ATTEST_FLOOR = 600  # seconds for attest, or twice the longest one seen on this machine
BACKSTOP = 60  # seconds past the deadline before the alarm stops the run itself
MERGE_READ_LIMIT = pr_merge_ready.READ_TIMEOUT
FIRST_REPO = "cleanexpo/restoreassist"
# GitHub's answer for a repository with no main branch, or whose rules this account may not see.
NO_MAIN_RULES = re.compile(r"/branches/main/protection/required_status_checks: .*\(HTTP 404\)$")
POLICY_LIMIT = 60  # seconds for one repository's publication policy, read in its own process
POLICY_CHILD = ("import json, sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import receipt_autopublish\n"
                "checks, mark = receipt_autopublish.gate().publication_policy(Path(sys.argv[2]), sys.argv[3])\n"
                "print(json.dumps({'required': [c for c, _ in checks], 'fingerprint': mark}))\n")
DEADLINE_PASSED = "the cycle's deadline passed before this PR was read"
DEADLINE = float("inf")


class OutOfTime(BaseException):
    """The alarm backstop. Not an Exception, so no read handler can swallow it."""


def out_of_time(*_):
    raise OutOfTime()


def set_deadline():
    global DEADLINE
    try:
        DEADLINE = float(os.environ["PR_OWNER_DEADLINE"])
    except (KeyError, ValueError):
        DEADLINE = time.time() + CYCLE_LIMIT


def time_left():
    return DEADLINE - time.time()


def run(cmd, cwd=None, env=None, limit=None):
    """One child, in its own process group, ended with everything it started when its limit or
    the cycle's deadline passes. Raises subprocess.TimeoutExpired then."""
    own = min(READ_LIMIT if limit is None else limit, time_left())
    if own <= 0:
        raise subprocess.TimeoutExpired(cmd, 0)
    return board_outbox.run_group(cmd, own, cwd=cwd, env=env)


def autopublish():
    """receipt_autopublish's readers, sent through this script's own limited gh runner."""
    receipt_autopublish.gh_json = lambda *args: gh_json(*args)
    return receipt_autopublish


def publisher():
    """The account the receipt is posted as, read once per cycle."""
    autopublish()
    return pr_merge_ready.publisher_id()


def fetch_pr(repo, number, publisher_account):
    """(read, why): one pr_merge_ready.fetch of a PR, tried twice because GitHub drops the odd
    call, each of its reads held to the time the cycle has left."""
    why = DEADLINE_PASSED
    for _ in range(2):
        if time_left() <= 0:
            break
        pr_merge_ready.READ_TIMEOUT = min(MERGE_READ_LIMIT, time_left())
        try:
            return pr_merge_ready.fetch(repo, number, publisher=publisher_account), None
        except pr_merge_ready.UNREADABLE as exc:
            why = f"{type(exc).__name__}: {exc}"
    return None, why


def attest(worktree):
    """Run `pr_release_gate.py attest` on one worktree; returns (said, finished).

    The limit is ATTEST_FLOOR, or twice the longest run seen on this machine when that is
    more, and never past the cycle's deadline. Each run's length is reported and the longest
    kept. A run that is stopped may or may not have published: that is not known."""
    path = STATE / "attest-seconds.json"
    try:
        longest = float(json.loads(path.read_text())["longest"])
    except (OSError, ValueError, KeyError, TypeError):
        longest = 0.0
    env = {k: v for k, v in os.environ.items() if k != "GIT_ASKPASS"}
    began = time.time()
    try:
        r = run([sys.executable, str(GATE), "attest", "--repo-path", worktree], env=env,
                limit=max(ATTEST_FLOOR, 2 * longest))
    except subprocess.TimeoutExpired:
        return (f"UNKNOWN: attest did not finish in {time.time() - began:.0f} s and was stopped; "
                "whether it published is not known"), False
    took = time.time() - began
    if took > longest:
        state_write.write_atomic(path, json.dumps({"longest": round(took, 1)}).encode())
    last = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    return f"attest exit {r.returncode} in {took:.0f} s: {last[0][:200]}", True


def behind_main(repo, head, main_sha):
    """How many commits main has that this head lacks, or None when GitHub could not say.
    None is never read as 0: a failed read must not look like an up-to-date branch."""
    try:
        return int(gh_json("api", f"repos/{repo}/compare/{head}...{main_sha}", "--jq", "{n:.ahead_by}")["n"])
    except (RuntimeError, ValueError, KeyError, TypeError):
        return None


def gh_json(*args):
    try:
        r = run(["gh", *args], limit=LIST_LIMIT if args[:2] == ("pr", "list") else None)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"gh {' '.join(args[:3])} did not answer in time and was stopped") from None
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout or "null")


def pr_gone(repo, number):
    """True when GitHub says this PR is merged or closed, False when it is still open, None when
    GitHub could not be read. A PR missing from the open list is not evidence on its own: that
    list is capped, so a card is closed only on the PR's own state."""
    try:
        state = gh_json("pr", "view", str(number), "-R", repo, "--json", "state")["state"]
    except (RuntimeError, KeyError, TypeError):
        return None
    return {"MERGED": True, "CLOSED": True, "OPEN": False}.get(state)


def git_said(folder, *args):
    """What git printed in this folder. A git that failed has not said "nothing": it raises."""
    r = run(["git", "-C", folder, *args])
    if r.returncode:
        raise RuntimeError(f"git {args[0]} exit {r.returncode} in {folder}: {r.stderr.strip()[:200]}")
    return r.stdout


def worktree_with_receipt(local, head):
    """A worktree of `local` checked out at `head` that holds a receipt file; None when there is
    no such folder here, or every worktree at that head was looked in and none holds one. Raises
    when that could not be found out."""
    if receipt_autopublish.look(local) is None:
        return None
    path = None
    for line in git_said(local, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("HEAD ") and line[5:] == head and path and receipt_autopublish.is_dir(path):
            rp = git_said(path, "rev-parse", "--git-path", "pr-release-gate.json").strip()
            rp = Path(rp) if Path(rp).is_absolute() else Path(path) / rp
            if receipt_autopublish.is_file(str(rp)):
                return path
    return None


def receipt_card(repo, number, status, note):
    """(held, message): held only when the board or the durable outbox has the card."""
    return board_outbox.send_ok({"id": f"MAC-RECEIPT-{repo.split('/')[-1].upper()}-{number}",
                              "title": f"{repo} #{number}: green PR has no release receipt",
                              "status": status, "note": note, "result": note})


def merge_card(repo, number, head, kind, status, note=None, step=None):
    """(held, message) for the one card that tells Phill a PR is waiting on his click.

    `kind` is the word pr_merge_ready.verdict gave ("ready" or "draft_only"); nothing here
    decides readiness. `step` is what he has to do before he merges. The id is per PR, so a new
    head, or a draft he has marked ready, updates the same card instead of adding one.
    needs_phill puts it under "Needs Phill" on the Mini's morning page. The card names its PR
    card and head: the board refuses a ready card over a hold, and never queues one."""
    url = f"https://github.com/{repo}/pull/{number}"
    if kind == "ready":
        title = f"Phill: {repo} #{number} is ready for you to merge"
        todo = (f"{url} has passed everything the merge rule asks for on commit {head[:12]}: GitHub checks "
                "green, Codex review receipt present, no open review comments, no conflict with main. "
                "Your step: open the link and press Merge.")
    else:
        title = f"Phill: {repo} #{number} is a draft that has passed everything else"
        todo = (f"{url} is still marked as a draft. On commit {head[:12]} everything else the merge rule asks "
                "for has passed: GitHub checks green, Codex review receipt present, no open review comments. "
                'Your step: open the link and press "Ready for review", then press Merge when GitHub shows '
                "the green Merge button. If the button is not green, leave it: the shepherd checks again "
                "within 30 minutes and this card will say when it is ready.")
    if step:
        title = f"Phill: {repo} #{number}: do one step first, then merge"
        todo = f"Do this first: {step}\nThen merge. " + todo.replace(
            "Your step: open the link and press Merge.", "After that step, open the link and press Merge.")
    card = {"id": board_outbox.merge_card_id(repo, number), "title": title, "status": status,
            "needs_phill": status == "todo", "url": url}
    if status == "todo":
        note = todo
        card.update(head=head, pr_card=board_outbox.pr_card_id(repo, number), do_first=bool(step),
                    withdrawn_by=None)
    card.update(note=note, result=note)
    return board_outbox.send_ok(card)


# ---------------------------------------------------------------- the classifier (spec 9.2)

INSIDE = {"OWNER", "MEMBER", "COLLABORATOR"}
BOTS = ("app/dependabot", "dependabot[bot]", "dependabot")
READY_STATES = ("ready", "draft_only")
RECENT = 4 * 3600  # a head this young reads "wait: recently pushed"
RESIGN_WINDOW = 24 * 3600  # a sign-off this young can be carried over update-branch


class Missing(Exception):
    """A read that a deciding rule needs failed."""


def when(text):
    """An ISO time from GitHub as a timestamp; raises ValueError on anything else."""
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()


class Facts:
    """What was read about one PR. The only I/O is through the readers the caller supplies
    (association, behind, jobs, committed), and only a rule that needs one calls it."""

    def __init__(self, f, now):
        self.f, self.now = f, now
        self.card = f.get("card")
        self.problem = None if self.card is None else board_outbox.record_problem(self.card)
        self.read, self.error = f.get("read"), f.get("read_error") or "not read"
        self.head, self.moved = f["head"], False
        self.state, self.why, self.pending, self.failing, self.bad_runs = None, [], [], [], []
        self.asked = {}
        if self.read is not None:
            try:
                self.judge()
            except pr_merge_ready.UNREADABLE as exc:
                self.read, self.state, self.error = None, None, f"{type(exc).__name__}: {exc}"
        open_step = None
        if self.card is not None and not self.problem:
            open_step = board_outbox.open_step(self.card)
        self.step = open_step["text"] if open_step else None

    def judge(self):
        """Ask pr_merge_ready about the read. No rule of its own about what is green or ready."""
        p, runs, statuses, workflow_runs = self.read
        self.head = p["headRefOid"]
        self.moved = self.head != self.f["head"]
        self.state, _, self.why = pr_merge_ready.verdict(self.f["repo"], self.f["number"],
                                                         self.f["head"], read=self.read)
        if self.state == "unreadable":
            raise pr_merge_ready.ReadError("; ".join(self.why))
        _, pending = pr_merge_ready.evaluate(p, runs, statuses, workflow_runs=workflow_runs)
        if not p["receiptStatuses"]:  # a receipt nobody has started on is not GitHub working
            unsigned = pr_merge_ready.codex_blockers(p, statuses)[1]
            pending = [x for x in pending if x not in unsigned]
        self.pending = pending
        others = [s for s in statuses if s["context"] != RECEIPT]
        hard, _ = pr_merge_ready.check_blockers(runs, others, workflow_runs)
        self.failing = sorted({b.split(": ", 1)[1] for b in hard})
        green = [w for w in workflow_runs
                 if w.get("status") == "completed" and w.get("conclusion") in pr_merge_ready.GREEN]
        self.bad_runs = [w for w in workflow_runs
                         if w.get("status") == "completed" and w.get("conclusion") not in pr_merge_ready.GREEN
                         and pr_merge_ready.check_blockers([], [], [w] + green)[0]]  # not superseded

    def ask(self, name, *args):
        key = (name, *args)
        if key not in self.asked:
            try:
                self.asked[key] = self.f[name](*args)
            except pr_merge_ready.UNREADABLE as exc:
                raise Missing(f"GitHub could not be read for its {name} ({exc})") from None
        return self.asked[key]

    def no_runner(self):
        """(run, attempt) for each live failed run holding a job that got no runner and ran nothing."""
        found = []
        for w in self.bad_runs:
            if w.get("conclusion") == "startup_failure":
                continue
            for j in self.ask("jobs", w["id"]):
                if j.get("conclusion") == "failure" and not j.get("runner_name") and not j.get("steps"):
                    found.append((w, j.get("run_attempt") or w.get("run_attempt") or 1))
                    break
        return found

    def holds(self, kind):
        if self.card is None or self.problem:
            return []
        return [h for h in board_outbox.open_holds(self.card, self.head) if h["kind"] == kind]


def held(c, holds, otherwise):
    if all(h["passed_head"] for h in holds):  # cleared, but on another head
        return f"re-confirm cleared hold on {c.head[:12]} (see {holds[-1]['link']})"
    return f"{otherwise}, see {holds[-1]['link']}"


def ruling_needed(c):
    holds = c.holds("ruling")
    return ("RULING NEEDED", held(c, holds, "one question for Phill")) if holds else None


def review_held(c):
    if c.f.get("card_clash"):
        return "REVIEW HELD", f"{c.f['card_clash']}; repair the board card by hand"
    if c.problem:
        return "REVIEW HELD", f"hold record unreadable ({c.problem}); repair the PR card"
    holds = c.holds("review")
    return ("REVIEW HELD", held(c, holds, "the captain fixes the failed review")) if holds else None


def unknown(c):
    if c.f.get("board_error"):
        return "UNKNOWN", f"the board could not be read ({str(c.f['board_error'])[:200]})"
    if c.read is None:
        return "UNKNOWN", f"the merge rule could not read GitHub for this PR ({c.error[:200]})"
    return None


def waiting(c):
    if c.read is None:
        return None
    if c.moved:
        return "WAITING", "the head moved while it was read; it is read again next run"
    if c.read[0]["state"] != "OPEN":
        return "WAITING", f"GitHub now says the PR is {c.read[0]['state']}"
    return ("WAITING", f"on GitHub checks: {c.pending}") if c.pending else None


def ready_do_first(c):
    return ("READY, DO FIRST", c.step) if c.state in READY_STATES and c.step else None


def ready(c):
    return ("READY", "merge" if c.state == "ready" else "Ready for review, then merge") \
        if c.state in READY_STATES else None


def founder_decision(c):
    if c.read is None:
        return None
    reasons, missing = [], None
    for w in c.bad_runs:
        if w.get("conclusion") == "startup_failure":
            if (w.get("triggering_actor") or {}).get("type") == "Bot":
                reasons.append(f"a startup_failure run triggered by a bot ({w.get('name')})")
            elif (w.get("run_attempt") or 1) >= 2:
                reasons.append(f"a startup failure on run attempt {w['run_attempt']} ({w.get('name')})")
    if c.f["author"] not in BOTS:
        try:
            association = c.ask("association")
            if association not in INSIDE:
                reasons.append(f"outside author (GitHub says {association})")
        except Missing as exc:
            missing = exc
    try:
        reasons += [f"no runner on run attempt {n} ({w.get('name')})" for w, n in c.no_runner() if n >= 2]
    except Missing as exc:
        missing = missing or exc
    if reasons:
        return "FOUNDER DECISION", "; ".join(reasons)
    if missing:
        raise missing
    return None


def machine_fault(c):
    if c.read is None:
        return None
    reasons = [f"startup_failure ({w.get('name')})" for w in c.bad_runs if w.get("conclusion") == "startup_failure"]
    reasons += [f"no runner ({w.get('name')})" for w, _ in c.no_runner()]
    return ("MACHINE FAULT", "the captain re-runs it once: " + "; ".join(reasons)) if reasons else None


def out_of_date(c):
    if not c.failing:
        return None
    try:
        behind = c.ask("behind")
    except Missing:
        raise Missing(f"RED on {c.failing} and UNKNOWN how far behind main: GitHub could not be read") from None
    if not behind:
        return None
    if c.f["author"] in BOTS:
        route = ("Dependabot rebase" if c.f["main_green"] else "no rebase while main is not green")
        return "OUT OF DATE", f"red on {c.failing}, {behind} behind {'a green ' if c.f['main_green'] else ''}main: {route}"
    latest = (c.read[0]["receiptStatuses"] or [{}])[0]
    try:
        fresh = latest.get("state") == "success" and c.now - when(latest.get("created_at")) < RESIGN_WINDOW
    except ValueError:
        fresh = False
    route = ("the captain runs update-branch, then resign-after-update" if fresh
             else "no allowed route seen until Phase 2")
    return "OUT OF DATE", f"RED on {c.failing} ({behind} behind main): {route}"


def needs_work(c):
    if c.read is None:
        return None
    p, _, statuses, _ = c.read
    if c.failing:
        return "NEEDS WORK", f"fix: RED on {c.failing}"
    if p["mergeStateStatus"] == "DIRTY":
        return "NEEDS WORK", "fix: it conflicts with main"
    threads = p["reviewThreads"]
    if threads["pageInfo"]["hasNextPage"] or any(not t["isResolved"] for t in threads["nodes"]):
        return "NEEDS WORK", "threads: review threads are open"
    if any(pr_merge_ready.codex_blockers(p, statuses)):
        return "NEEDS WORK", "sign: checks green, no valid release receipt on this head"
    return None


def unclassified(c):
    return "UNCLASSIFIED", "no rule fits this state; shown to Phill"


RULES = (ruling_needed, review_held, unknown, waiting, ready_do_first, ready,
         founder_decision, machine_fault, out_of_date, needs_work, unclassified)
AGEING = ("MACHINE FAULT", "OUT OF DATE", "NEEDS WORK")


def classify(f, now):
    """The class of one PR: spec 9.2, in order, first match wins.

    `f` holds repo, number, head (as listed), author, main_green, card (the PR card row or
    None), board_error, read (a pr_merge_ready.fetch answer or None), read_error and the
    readers association(), behind(), jobs(run_id) and committed(). A reader that fails makes
    the PR UNKNOWN only when the deciding rule needs it."""
    c = Facts(f, now)
    missing = None
    try:
        got = next((answer for answer in (rule(c) for rule in RULES) if answer), None)
        if got and got[0] in AGEING:
            try:
                age = now - when(c.ask("committed"))
            except ValueError as exc:
                raise Missing(f"the commit date is not a time ({exc})") from None
            if age < RECENT:
                got = got[0], f"wait: recently pushed ({got[1]})"
    except Missing as exc:
        missing = str(exc)
        got = "UNKNOWN", missing[:300]
    if got is None:
        return None
    latest = (c.read[0]["receiptStatuses"] or [{}])[0] if c.read is not None else {}
    return {"repo": f["repo"], "number": f["number"], "head": c.head, "listed_head": f["head"],
            "class": got[0], "next": got[1], "why": list(c.why), "state": c.state, "step": c.step,
            "failing": c.failing, "behind": c.asked.get(("behind",)), "moved": c.moved,
            "signed": latest.get("state") == "success",
            "clash": f.get("card_clash"), "read_failed": bool(c.read is None or f.get("board_error") or missing)}


def need_line(got):
    """What the report says a classified PR needs."""
    cls, draft = got["class"], got["state"] == "draft_only"
    if cls == "READY":
        return ('DRAFT, everything else passed: Phill presses "Ready for review", then Merge' if draft
                else "READY FOR PHILL'S MERGE (the pr_merge_ready rule passed on this head)")
    if cls == "READY, DO FIRST":
        then = 'press "Ready for review", then Merge' if draft else "merge"
        return f"DO FIRST, then {then}: {got['step']} (the pr_merge_ready rule passed on this head)"
    if cls == "UNKNOWN":
        return f"UNKNOWN: {got['next']}; nothing was done for it this run"
    why = "; ".join(got["why"])[:400]
    return f"NOT READY for merge: {cls}: {got['next']}" + (f"; {why}" if why else "")


# ---------------------------------------------------------------- the bot lane


def lane_alive(pid):
    """True while that process is still a bot lane. When ps cannot be run, or does not answer, it
    counts as running: not knowing must not start a second one, or count this one as ended."""
    try:
        r = run(["/bin/ps", "-p", str(pid), "-o", "command="])
    except (OSError, subprocess.TimeoutExpired):
        return True
    # ps answers 1 and says nothing at all for a process that is not there; anything else is no answer
    if r.returncode and (r.returncode != 1 or r.stderr.strip()):
        return True
    return BOT.name in r.stdout


def lane_result(log):
    """(result, line) from the last BOT_RECEIPT line in a lane's log, or (None, "") without one."""
    try:
        text = Path(log).read_text(errors="replace")
    except (OSError, TypeError):
        return None, ""
    found = re.findall(r"^BOT_RECEIPT ([a-z-]+): .*$", text, re.M)
    if not found:
        return None, ""
    return found[-1], text[text.rfind("BOT_RECEIPT "):].splitlines()[0][:240]


def settle_lanes(lanes):
    """Mark each lane whose process has gone, and count the starts that ended with no result."""
    for lane in lanes.values():
        if not lane.get("running") or lane_alive(lane.get("pid")):
            continue
        result, lane["last"] = lane_result(lane.get("log"))
        lane["running"] = False
        if result in (None, "failed"):
            lane["failed"] = lane.get("failed", 0) + 1


def bot_lane(repo, local, number, head, branch, title, dry_run):
    """Start bot_receipt.py for this head in its own session and return at once.

    The gate run it holds can last hours, so the cycle never waits for it. It gets its own log
    and no descriptor of this process: the wrapper reads this script through a pipe, and a child
    that kept the pipe would hold the wrapper until the lane ended. One lane runs at a time. A
    head on which LANE_STARTS starts have ended with no result is not started again."""
    path = STATE / "bot-lanes.json"
    try:
        lanes = json.loads(path.read_text()) if path.is_file() else {}
        settle_lanes(lanes)
        running = sorted(k for k, v in lanes.items() if v.get("running"))
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        return f"bot lane record {path} unreadable ({type(exc).__name__}): nothing started"
    key = f"{repo}#{number}"
    lane = lanes.get(key, {})
    if lane.get("head") != head and not lane.get("running"):
        lane = {"head": head, "failed": 0}
    prior = bot_receipt.load_attempts().get(key)
    start = False
    if running:
        said = f"bot lane running for {running[0]} since {lanes[running[0]].get('started_at')}"
    elif bot_receipt.settled(prior, head) and not prior.get("card_pending"):
        said = f"already tried this head: {prior['result']}: {prior['reason']}"
    elif lane.get("failed", 0) >= LANE_STARTS:
        said = (f"bot lane could not finish {LANE_STARTS} starts on this head, not started again; "
                f"last log {lane.get('log')}")
    elif dry_run:
        said = "(dry-run) would start the bot lane"
    else:
        start = True
    if dry_run:
        return said
    if start:
        now = datetime.datetime.now(datetime.timezone.utc)
        logs = STATE / "bot-lane-logs"
        logs.mkdir(parents=True, exist_ok=True)
        log = logs / f"{repo.replace('/', '__')}-{number}-{head[:12]}-{now:%Y%m%dT%H%M%S%fZ}.log"
        argv = [sys.executable, str(BOT), "run", f"--repo={repo}", f"--local={local}",
                f"--pr={number}", f"--head={head}", f"--branch={branch}", f"--title={title}"]
        try:
            with open(log, "xb") as out:
                child = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT,
                                         start_new_session=True, close_fds=True)
        except OSError as exc:
            return f"bot lane could not be started: {exc}"
        lane.update(pid=child.pid, running=True, log=str(log),
                    started_at=f"{now:%Y-%m-%dT%H:%M:%SZ}")
        lanes[key] = lane
        said = f"bot lane started, log {log}"
    state_write.write_atomic(path, json.dumps(lanes, indent=1).encode())
    return said


# ---------------------------------------------------------------- one cycle


def read_board(replay):
    """(cards, watch, error). Queued holds and steps are replayed first, then the board is read,
    and what is still queued is laid over the cards: a hold that has not arrived still holds."""
    cards, watch, errors = {}, None, []
    if replay:
        try:
            board_outbox.replay_holds()
        except (OSError, ValueError) as exc:
            errors.append(f"queued holds and steps could not be replayed ({type(exc).__name__}: {exc})")
    left = min(board_outbox.SSH_TIMEOUT, time_left())
    if left <= 0:
        errors.append("the cycle's deadline passed before the board was read")
    else:
        try:
            data = board_outbox.read(timeout=left)
            cards, watch = data["cards"], data["watch"]
        except board_outbox.BoardUnreadable as exc:
            errors.append(str(exc))
    try:
        queued = board_outbox.pending_ops()
    except (OSError, ValueError) as exc:
        queued = []
        errors.append(f"the queue of unsent holds cannot be read ({exc})")
    for op in queued:
        row = cards.get(op["pr_card"]) or {"id": op["pr_card"], "url": op["url"], "schema": 1, "holds": [],
                                           "founder_step": None}
        if board_outbox.record_problem(row) or board_outbox.other_pr(row, op["url"]):
            continue  # an unreadable record, or another pull request's: either already holds this one
        if op["op"] == "step":
            if not board_outbox.step_newer(row["founder_step"], op["step"]):
                continue
            row = dict(row, founder_step=op["step"])
        elif all(h["hold_id"] != op["hold"].get("hold_id") for h in row["holds"]):
            row = dict(row, holds=row["holds"] + [op["hold"]])
        cards[op["pr_card"]] = row
    return cards, watch, "; ".join(errors) or None


def shared_reads(dry_run):
    """What every repo in a cycle shares: the board and the receipt publisher's account."""
    cards, watch, error = read_board(replay=not dry_run)
    try:
        account, account_error = publisher(), None
    except pr_merge_ready.UNREADABLE as exc:
        account, account_error = None, f"{type(exc).__name__}: {exc}"
    return {"cards": cards, "watch": watch, "board_error": error,
            "publisher": account, "publisher_error": account_error}


def own_card(cards, card_id, repo, number):
    """(the row under card_id when it is this pull request's, else None; why a row that stands
    there is not, else None)."""
    row = cards.get(card_id)
    why = None if row is None else board_outbox.other_pr(row, link(repo, number))
    return (None, why) if why else (row, None)


def card_clash(cards, repo, number):
    """Why the board cannot hold this pull request's cards: another's stands under one of its ids."""
    found = (own_card(cards, make(repo, number), repo, number)[1]
             for make in (board_outbox.pr_card_id, board_outbox.merge_card_id))
    return "; ".join(why for why in found if why) or None


def look(repo, listed, shared, main_sha, main_green):
    """Read one listed pull request and give it its class."""
    n, head = listed["number"], listed["headRefOid"]
    author = (listed.get("author") or {}).get("login") or ""
    if shared["publisher_error"]:
        read, error = None, f"the receipt publisher account could not be read: {shared['publisher_error']}"
    else:
        read, error = fetch_pr(repo, n, shared["publisher"])

    def association():
        return gh_json("api", f"repos/{repo}/pulls/{n}", "--jq", "{association:.author_association}")["association"]

    def behind():
        count = behind_main(repo, head, main_sha)
        if count is None:
            raise pr_merge_ready.ReadError("the compare with main failed")
        return count

    def jobs(run_id):
        return pr_merge_ready.page(gh_json("api", f"repos/{repo}/actions/runs/{int(run_id)}/jobs?per_page=100"),
                                   "jobs", head)

    def committed():
        return gh_json("api", f"repos/{repo}/commits/{head}", "--jq", "{date:.commit.committer.date}")["date"]

    entry = classify({"repo": repo, "number": n, "head": head, "author": author, "main_green": main_green,
                      "card": own_card(shared["cards"], board_outbox.pr_card_id(repo, n), repo, n)[0],
                      "card_clash": card_clash(shared["cards"], repo, n),
                      "board_error": shared["board_error"], "read": read, "read_error": error,
                      "association": association, "behind": behind, "jobs": jobs, "committed": committed},
                     time.time())
    entry.update(title=listed["title"], branch=listed["headRefName"], bot=author in BOTS, main_green=main_green,
                 late=bool(error and DEADLINE_PASSED in error))
    return entry


class Memory:
    """One of a repo's records of what was already raised or asked. Saved as soon as it changes,
    so a run that dies later does not raise the same thing again; never saved in a dry run."""

    def __init__(self, repo, name, dry_run):
        self.path = STATE / f"{repo.replace('/', '__')}-{name}.json"
        self.dry_run = dry_run
        self.data = json.loads(self.path.read_text()) if self.path.is_file() else {}

    def save(self):
        if not self.dry_run:
            state_write.write_atomic(self.path, json.dumps(self.data, indent=1).encode())


def memories(repo, dry_run):
    return [Memory(repo, name, dry_run) for name in ("receipt-cards", "merge-cards", "rebase-asked")]


def known_numbers(repo, cards, carded, merge_cards):
    """Every PR of this repo that a card here or on the board is still waiting on. A board card is
    this repo's when the url it stores says so and its id is one that url gives."""
    known = set(carded.data) | set(merge_cards.data)
    for cid, row in cards.items():
        named = board_outbox.pr_named(row)
        if (named and named[0] == repo.lower() and row.get("status") not in CLOSED
                and cid in (board_outbox.pr_card_id(*named), board_outbox.merge_card_id(*named))):
            known.add(str(named[1]))
    return known


def main_state(repo):
    """(sha, what to say, green). main's check runs, commit statuses and workflow runs are each
    read to their end, or this raises; the merge rule's own green rule judges them. Green is said
    only when at least one of them is there: a main with no check seen is not a green main."""
    def read(args):
        return gh_json(*args)
    sha = gh_json("api", f"repos/{repo}/commits/main", "--jq", "{sha:.sha}")["sha"]
    runs = pr_merge_ready.pages(read, f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "check_runs", sha)
    history = pr_merge_ready.whole_list(read, f"repos/{repo}/commits/{sha}/statuses?per_page=100",
                                        pr_merge_ready.ReadError)
    latest = {}
    for status in history:  # newest first: only the last word of each context counts
        latest.setdefault(status["context"], status)
    workflows = pr_merge_ready.pages(read, f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100",
                                     "workflow_runs", sha)
    pr_merge_ready.with_workflows(runs, workflows)
    hard, pending = pr_merge_ready.check_blockers(runs, list(latest.values()), workflows)
    seen = (bool(workflows) or bool(set(latest) - pr_merge_ready.IGNORED_STATUSES)
            or any((r.get("app") or {}).get("slug") not in pr_merge_ready.IGNORED_CHECK_APPS for r in runs))
    said = (f"RED on {sorted(hard)}" if hard else "pending" if pending else
            "green" if seen else "no checks seen, so not green")
    return sha, said, seen and not hard and not pending


def survey(repo, local, shared, dry_run):
    """Classify every open PR of one repo and print its line as soon as it has a class. A list
    that could not be read in full makes the whole repo UNKNOWN: it is never an empty list. The
    report is marked complete only here, at its end."""
    plan = {"repo": repo, "local": local, "unreadable": None, "complete": False, "entries": [], "gone": [],
            "failed": []}
    try:
        main_sha, main_said, green = main_state(repo)
        listed = autopublish().open_prs(repo, FIELDS)
    except (pr_merge_ready.ReadError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"SHEPHERD_READ_FAILED {exc}", flush=True)
        plan["unreadable"] = str(exc)[:300]
        return plan
    print(f"main {main_sha[:8]}: {main_said}", flush=True)
    for pr in sorted(listed, key=lambda p: p["number"]):
        try:
            entry = look(repo, pr, shared, main_sha, green)
        except OutOfTime:  # the alarm: no read can start now, but recorded holds still apply
            entry = look(repo, pr, shared, main_sha, green)
        plan["entries"].append(entry)
        if entry["read_failed"]:
            plan["failed"].append(pr["number"])
        print(f"#{pr['number']} {pr['headRefOid'][:8]} {pr['title'][:60]}\n    -> {need_line(entry)}", flush=True)
    carded, merge_cards, _ = memories(repo, dry_run)
    open_numbers = {str(p["number"]) for p in listed}
    for number in sorted(known_numbers(repo, shared["cards"], carded, merge_cards) - open_numbers, key=int):
        gone = pr_gone(repo, int(number))
        if gone is True:
            plan["gone"].append(int(number))
        else:
            plan["failed"].append(int(number))
            print(f"#{number} has a card and is not in the open-PR list, but GitHub " +
                  ("says it is still open" if gone is False else "could not be read") + ": card kept", flush=True)
    plan["complete"] = True
    return plan


def sync_merge_card(entry, row, memory, dry_run):
    """Raise, keep or withdraw this PR's merge card to match its class; returns what was done.

    `row` is the merge card as the board holds it, or None. `memory` maps PR number to what was
    raised and not yet withdrawn; an entry changes only once the card is held (on the board or,
    for a close, in the durable outbox). A card a hold withdrew, or that was superseded, is not
    remembered as raised. UNKNOWN changes nothing: not knowing is neither a reason to tell
    Phill to merge nor a reason to withdraw the card."""
    if entry["class"] == "UNKNOWN":
        return ""
    repo, number, head, key = entry["repo"], entry["number"], entry["head"], str(entry["number"])
    theirs = None if row is None else board_outbox.other_pr(row, link(repo, number))
    if theirs:  # never written over and never closed: it is another pull request's card
        if memory.data.pop(key, None) is not None:
            memory.save()
        return f"the merge card was not written: {theirs}"
    if row is not None and (row.get("withdrawn_by") or row.get("status") == "superseded"):
        if memory.data.pop(key, None) is not None:
            memory.save()
    have = memory.data.get(key)
    if entry["class"] in ("READY", "READY, DO FIRST"):
        step = entry["step"] if entry["class"] == "READY, DO FIRST" else None
        want = {"head": head, "kind": entry["state"]}
        if step:
            want["step"] = step
        if have == want:
            return "merge card already raised for this head"
        if dry_run:
            return "(dry-run) would raise a merge card for Phill"
        held, action = merge_card(repo, number, head, entry["state"], "todo", step=step)
        if held:
            memory.data[key] = want
            memory.save()
        return action
    standing = bool(row and row.get("needs_phill") and row.get("status") not in CLOSED)
    if not have and not standing:
        return ""
    if dry_run:
        return "(dry-run) would close the merge card"
    because = "; ".join(entry["why"]) or f"{entry['class']}: {entry['next']}"
    held, action = merge_card(repo, number, head, (have or {}).get("kind", "ready"), "done",
                              f"No longer waiting on Phill. On commit {head[:12]} the merge rule says: "
                              f"{because[:400]}")
    if held and memory.data.pop(key, None) is not None:
        memory.save()
    return action


def still_clear(repo, number, head):
    """Why work that publishes or pushes must not start now, or None. The board is read again
    just before it: a hold may have been recorded since this cycle's first read."""
    cards, _, error = read_board(replay=False)
    if error:
        return f"not started: the board could not be read again ({error[:160]})"
    clash = card_clash(cards, repo, number)
    if clash:
        return f"not started: {clash}"
    row = cards.get(board_outbox.pr_card_id(repo, number))
    if row is None:
        return None
    if board_outbox.record_problem(row):
        return "not started: the PR card is unreadable"
    if board_outbox.open_holds(row, head) or board_outbox.open_step(row):
        return "not started: a hold or founder step was recorded during this run"
    return None


def ask_rebase(entry, asked, dry_run):
    """One `@dependabot rebase` comment per head."""
    repo, number, head = entry["repo"], entry["number"], entry["head"]
    if asked.data.get(str(number)) == head:
        return "rebase already asked for this head"
    if dry_run:
        return "(dry-run) would ask Dependabot to rebase"
    skip = still_clear(repo, number, head)
    if skip:
        return skip
    try:
        r = run(["gh", "pr", "comment", str(number), "-R", repo, "--body", "@dependabot rebase"])
        failed = "" if r.returncode == 0 else r.stderr.strip()[:160]
    except subprocess.TimeoutExpired:
        failed = "no answer in time"
    if failed:
        return f"rebase comment FAILED: {failed}"
    asked.data[str(number)] = head
    asked.save()
    return "asked Dependabot to rebase"


def attest_one(waiting, dry_run):
    """At most one attest per cycle, the pull request tried longest ago first, so one that keeps
    failing cannot starve the others. Returns the PR numbers left UNKNOWN."""
    path = STATE / "attest-tried.json"
    try:
        tried = json.loads(path.read_text())
        tried = tried if isinstance(tried, dict) else {}
    except (OSError, ValueError):
        tried = {}
    waiting.sort(key=lambda w: tried.get(f"{w[0]['repo']}#{w[0]['number']}", 0))
    unfinished, used = [], False
    for entry, worktree, said in waiting:
        number = entry["number"]
        if dry_run:
            said.append(f"(dry-run) would attest from {worktree}")
        elif used:
            said.append("attest waits: one runs per cycle")
        else:
            skip = still_clear(entry["repo"], number, entry["head"])
            if skip:
                said.append(skip)
                continue
            used = True
            tried[f"{entry['repo']}#{number}"] = time.time()
            state_write.write_atomic(path, json.dumps(tried, indent=1).encode())
            result, finished = attest(worktree)
            said.append(result)
            if not finished:
                unfinished.append(number)
    return unfinished


def sign(entry, local, carded, waiting, said, dry_run):
    """The next step for green checks without a receipt. Returns True when it stays UNKNOWN."""
    repo, number, head = entry["repo"], entry["number"], entry["head"]
    try:
        worktree = worktree_with_receipt(local, head)
    except (subprocess.TimeoutExpired, OSError, RuntimeError) as exc:  # not knowing is not "none"
        said.append(f"UNKNOWN: the local worktrees could not be read ({str(exc)[:160]}); nothing was done")
        return True
    if worktree:
        waiting.append((entry, worktree, said))
    elif entry["bot"]:
        # Dependabot cannot run the gate, and a report line alone left #1361 waiting six hours
        # (04/11/2026). bot_receipt runs it for pin-only bumps and raises a card for the rest.
        skip = None if dry_run else still_clear(repo, number, head)
        said.append(skip or bot_lane(repo, local, number, head, entry["branch"], entry["title"], dry_run))
    elif carded.data.get(str(number)) == head:
        said.append("card already raised for this head")
    elif dry_run:
        said.append("(dry-run) would raise a receipt card")
    else:
        held, action = receipt_card(repo, number, "todo",
                                    f"Head {head[:12]} is green without {RECEIPT}. Owner: the "
                                    f"{repo.split('/')[-1]} repo-captain lane runs the release gate on this "
                                    f"exact head (independent review, issue, publish); Tier 1 diffs go to Phill.")
        said.append(action)
        if held:
            carded.data[str(number)] = head
            carded.save()
    return False


def close_gone(repo, number, cards, carded, merge_cards):
    """GitHub says this PR is merged or closed: close every card still waiting on it."""
    key = str(number)
    url = f"https://github.com/{repo}/pull/{number}"
    row, theirs = own_card(cards, board_outbox.merge_card_id(repo, number), repo, number)
    have = merge_cards.data.get(key)
    if theirs:
        print(f"#{number}: the merge card was not closed: {theirs}", flush=True)
        if merge_cards.data.pop(key, None) is not None:
            merge_cards.save()
    elif have or (row and row.get("status") not in CLOSED):
        held, _ = merge_card(repo, number, (have or {}).get("head", ""), (have or {}).get("kind", "ready"),
                             "done", "No longer waiting on Phill: the PR is merged or closed.")
        if held and merge_cards.data.pop(key, None) is not None:
            merge_cards.save()
    if key in carded.data:
        held, _ = receipt_card(repo, number, "done", "PR is no longer open.")
        if held:
            carded.data.pop(key)
            carded.save()
    row, theirs = own_card(cards, board_outbox.pr_card_id(repo, number), repo, number)
    if theirs:
        print(f"#{number}: the PR card was not closed: {theirs}", flush=True)
    elif row and row.get("status") not in CLOSED:
        note = f"{url} is merged or closed. Holds are kept and apply again if it reopens."
        board_outbox.send_ok({"id": row["id"], "title": row.get("title") or f"{repo} #{number}", "url": url,
                              "status": "done", "note": note, "result": note})


def act(plans, shared, dry_run):
    """The mechanical steps, once every PR has its class. The class only narrows them: nothing
    is attested, started or asked for a PR under a ruling hold, a review hold, an unknown or a
    founder step. Returns the PR numbers that became UNKNOWN while acting."""
    unfinished, waiting, done = [], [], []
    for plan in plans:
        if plan["unreadable"] or shared["board_error"]:
            continue  # an unreadable board cannot be written, and nothing is started without it
        repo = plan["repo"]
        carded, merge_cards, asked = memories(repo, dry_run)
        for entry in plan["entries"]:
            number, cls, said = entry["number"], entry["class"], []
            done.append((repo, number, said))
            if cls == "UNKNOWN":
                continue
            said.append(sync_merge_card(entry, shared["cards"].get(board_outbox.merge_card_id(repo, number)),
                                        merge_cards, dry_run))
            if entry["signed"] and str(number) in carded.data and not dry_run:
                held, action = receipt_card(repo, number, "done", f"Receipt present on head {entry['head'][:12]}.")
                said.append(action)
                if held:
                    carded.data.pop(str(number))
                    carded.save()
            if cls == "OUT OF DATE" and entry["bot"] and entry["main_green"] and entry["behind"]:
                said.append(ask_rebase(entry, asked, dry_run))
            elif cls == "NEEDS WORK" and not entry["failing"] and not entry["signed"]:
                if sign(entry, plan["local"], carded, waiting, said, dry_run):
                    unfinished.append(number)
        if not dry_run:
            for number in plan["gone"]:
                close_gone(repo, number, shared["cards"], carded, merge_cards)
    unfinished += attest_one(waiting, dry_run)
    for repo, number, said in done:
        text = "; ".join(x for x in said if x)
        if text:
            print(f"    done {repo} #{number}: {text}", flush=True)
    return unfinished


# ---------------------------------------------------------------- the cycle folder and the view

# What each class the founder must decide says about itself, and what is recommended.
ASK = {"RULING NEEDED": ("a ruling from you is recorded as needed: {next}", "give it from the linked record"),
       "FOUNDER DECISION": ("this one is yours to decide: {next}", "leave it unmerged until its captain has read it"),
       "UNCLASSIFIED": ("no rule fits its state ({why})", "leave it unmerged and have its captain look")}


LIST_RECORD = "repo-list.json"  # in the cycle folder: the repositories of the cycle, and the mark


def cycle_folder():
    """Where the repos of one wrapper run leave their findings, or None for a run on its own."""
    name = os.environ.get("PR_OWNER_CYCLE", "")
    return STATE / "cycle" / name if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name) else None


def keep(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    state_write.write_atomic(path, json.dumps(data, indent=1).encode())


def load_json(path, fallback):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return fallback


def cycle_shared(folder, dry_run):
    """The reads every repo of a cycle shares, made once by whichever repo runs first."""
    found = load_json(folder / "shared.json", None)
    if found is None:
        keep(folder / "started", time.time())
        found = shared_reads(dry_run)
        keep(folder / "shared.json", found)
    return found


def plan_path(folder, repo):
    return folder / f"plan-{repo.replace('/', '__')}.json"


def unread_plan(repo, local, why):
    return {"repo": repo, "local": local, "unreadable": why, "complete": False, "entries": [], "gone": [],
            "failed": []}


def finished(plan, repo):
    """A report is used only when its survey reached the end, or says why it could not read the
    repository. Anything else makes the repository unread, never empty."""
    if isinstance(plan, dict) and (plan.get("unreadable") or board_outbox.is_complete("plan", plan)):
        return plan
    return unread_plan(repo, "", "its report could not be read, or was not finished")


def load_plans(folder, listed=()):
    """One report for every repository that left one and every repository the list names."""
    paths = {plan_path(folder, repo): repo for repo in listed}
    for path in folder.glob("plan-*.json"):
        paths.setdefault(path, path.stem[len("plan-"):].replace("__", "/"))
    plans = [finished(load_json(path, None), repo) for path, repo in sorted(paths.items())]
    return sorted(plans, key=lambda p: (p["repo"] != "CleanExpo/RestoreAssist", p["repo"].lower()))


def aged(plans, shared, now, dry_run, errors=()):
    """Since when each stuck or unknown thing has been so, counted on this machine. Adds `since`
    to those entries and returns the whole record. A record that is there and cannot be read is
    left for a person and returned marked `damaged`: counting again from now would drop every
    pull request already known to be stuck."""
    path = STATE / "ages.json"
    kept, damaged = None, False
    if os.path.lexists(path):
        kept = load_json(path, None)
        damaged = not (isinstance(kept, dict) and isinstance(kept.get("seen"), dict)
                       and isinstance(kept.get("counted_since"), (int, float)))
    if kept is None or damaged:
        kept = {"counted_since": now, "seen": {}}
    old, seen = kept["seen"], {}

    def since(key):
        seen[key] = old.get(key, now)
        return seen[key]

    def carry(prefix):  # what could not be read this time keeps its age
        seen.update({k: v for k, v in old.items() if k.startswith(prefix)})

    for what, wrong in (("board", shared["board_error"]), ("publisher", shared["publisher_error"])):
        if wrong:
            since(what)
    for name in errors:
        since("list:" + name)
        carry(name + "#")
    for plan in plans:
        if plan["unreadable"]:
            since("repo:" + plan["repo"])
            carry(plan["repo"] + "#")
        for e in plan["entries"]:
            mine = f"{e['repo']}#{e['number']}:"
            if e["class"] in AGEING:
                e["since"] = since(mine + e["head"])
            elif e["class"] == "UNKNOWN":
                carry(mine)
                e["since"] = since(mine + "unknown")
    kept = {"counted_since": kept["counted_since"], "seen": seen}
    if damaged:
        return dict(kept, damaged=True)
    if not dry_run:
        keep(path, kept)
    return kept


def at_time(stamp):
    return datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def hours(since, now):
    return f"{max(0, now - since) / 3600:.0f} h"


def link(repo, number):
    return f"https://github.com/{repo}/pull/{number}"


def decision(url, sentence, recommendation):
    return f"- {url} - {sentence}. Recommendation: {recommendation}. Yes or no?"


def watcher_line(watch, now):
    """(header text, decision line or None) for the watcher on the board host."""
    clock = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
    if board_outbox.stored_problem("stamp", watch, clock):
        said = "missing or unreadable"
        wrong = "has left no readable stamp"
    else:
        stamp = board_outbox.instant(watch["at"]).timestamp()
        extra = {True: "yes", False: "no"}.get(watch.get("dirty"), "unknown")
        said = f"{at_time(stamp)} (revision {watch.get('revision', 'unknown')}, dirty {extra})"
        wrong = f"has not run since {at_time(stamp)}" if now - stamp > WATCH_STALE else None
    if not wrong:
        return said, None
    return said, decision("The watcher on the Mini", f"it {wrong}, so no message can be sent from it",
                          "check the 2-minute job on the Mini")


def lane_lines(plans, now):
    """(decisions, message lines, running notes, why the record was not read to its end or None)
    from the bot lane record, read only. No record at all is no lane ever started."""
    path = STATE / "bot-lanes.json"
    decisions, lines, running = [], [], []
    heads = {f"{e['repo']}#{e['number']}": e["head"] for p in plans for e in p["entries"]}
    try:
        lanes = json.loads(path.read_text()) if os.path.lexists(path) else {}
        settle_lanes(lanes)
        for key, lane in sorted(lanes.items()):
            repo, number = key.rsplit("#", 1)
            found = None
            if lane.get("running"):
                began = when(lane.get("started_at"))
                if now - began > LANE_LONG:
                    found = (f"its Dependabot gate run has been running for {hours(began, now)}",
                             "stop it on the shepherd machine")
                else:
                    running.append(f"- A Dependabot gate run for {key} has been running {hours(began, now)}.")
            elif lane.get("failed", 0) >= LANE_STARTS and heads.get(key) == lane.get("head"):
                found = (f"its gate run could not finish {LANE_STARTS} starts on this commit "
                         f"(log {lane.get('log')})", "leave it unmerged and have its captain read the log")
            if found:
                decisions.append(decision(link(repo, number), *found))
                lines.append({"repo": repo, "number": int(number), "class": "BOT LANE",
                              "head": str(lane.get("head"))})
    except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError) as exc:
        return decisions, lines, running, type(exc).__name__
    return decisions, lines, running, None


def founder_view(plans, shared, errors, ages, unfinished, header, now, uncovered=()):
    """(text of view.md, summary for the heartbeat). `shared["list"]` is the record of this
    cycle's repository list. The summary is marked complete only when that list, and every record
    this page is made from, was read to its end."""
    plans = [finished(p, p["repo"]) for p in plans]
    listed = shared.get("list")
    decisions, first, ready, routeless, unknown, lines, rest = [], [], [], [], [], [], {}
    watch_said, watch_decision = ("unknown (the board could not be read)", None) if shared["board_error"] \
        else watcher_line(shared["watch"], now)
    entries = [e for p in plans for e in p["entries"]]

    def say(entry, cls):
        lines.append({k: v for k, v in (("repo", entry["repo"]), ("number", entry["number"]), ("class", cls),
                                        ("head", entry["head"]),
                                        ("step", entry["step"] if cls == "READY, DO FIRST" else None)) if v})

    for e in entries:
        cls, url = e["class"], link(e["repo"], e["number"])
        no_route = cls == "OUT OF DATE" and "no allowed route" in e["next"]
        if cls in ASK:
            sentence, advice = ASK[cls]
            decisions.append(decision(url, sentence.format(next=e["next"], why="; ".join(e["why"])[:200]), advice))
            say(e, cls)
        elif cls == "READY, DO FIRST":
            then = "then Ready for review, then merge" if e["state"] == "draft_only" else "then merge"
            first.append(f"- {url} - {e['step']} ({then}; holds seen: board only)")
            say(e, cls)
        elif cls == "READY":
            ready.append(f"- {url} - {e['next']} (holds seen: board only)")
            say(e, cls)
        elif cls == "UNKNOWN":
            unknown.append(e)
        elif no_route:
            routeless.append(e)
        elif cls in AGEING and now - e.get("since", now) >= STUCK:
            decisions.append(decision(url, f"it has been {cls} on the same commit for {hours(e['since'], now)}: "
                                      f"{e['next']}", "have its captain fix it or close it"))
            say(e, "STUCK 24 H")
        else:
            rest[cls] = rest.get(cls, 0) + 1
    lane_decisions, lane_messages, running, lanes_unread = lane_lines(plans, now)
    decisions += lane_decisions + ([watch_decision] if watch_decision else [])
    lines += lane_messages

    cannot = [] if plans else ["- Could not read any repository in this cycle. Do not merge from an earlier card."]
    if not board_outbox.is_complete("list", listed):
        why = (listed or {}).get("why") or "The repository list was not read to its end: a repository may be missing"
        cannot.append(f"- {why}. Do not merge from an earlier card.")
    if lanes_unread:
        cannot.append(f"- Could not read the bot lane record ({lanes_unread}): a gate run that needs you may "
                      "be missing.")
    if ages.get("damaged"):
        cannot.append("- Could not read the record of ages (ages.json in the state folder): nothing can be "
                      "counted as stuck until it is repaired or removed by hand.")
    seen = ages["seen"]
    if shared["board_error"]:
        cannot.append(f"- Could not read the board since {at_time(seen.get('board', now))}: "
                      f"{shared['board_error'][:200]}. No card was changed; do not merge from an earlier card.")
    if shared["publisher_error"]:
        cannot.append(f"- Could not read the receipt publisher account since "
                      f"{at_time(seen.get('publisher', now))}: {shared['publisher_error'][:200]}.")
    for plan in plans:
        if plan["unreadable"]:
            cannot.append(f"- Could not read {plan['repo']} since {at_time(seen.get('repo:' + plan['repo'], now))}: "
                          f"{plan['unreadable'][:200]}. Do not merge from an earlier card.")
        for number in sorted(set(plan["failed"]) - {e["number"] for e in plan["entries"]}):
            cannot.append(f"- Could not confirm that {plan['repo']} #{number} is closed; its card is kept.")
    cannot += [f"- Could not read {name} since {at_time(seen.get('list:' + name, now))}: {why}. "
               "Do not merge from an earlier card." for name, why in sorted(errors.items())]
    if unknown:
        oldest = min(e.get("since", now) for e in unknown)
        named = ", ".join(f"{e['repo']} #{e['number']}" for e in unknown[:60])
        cannot.append(f"- Could not read {len(unknown)} pull request(s) since {at_time(oldest)}: {named}"
                      + (" and more" if len(unknown) > 60 else "") + ". Do not merge from an earlier card.")
    cannot += [f"- Cannot confirm {link(e['repo'], e['number'])}: {e['clash']}. Do not merge from that card."
               for e in entries if e.get("clash")]
    late = sum(bool(e.get("late")) for e in entries)
    if late:
        cannot.append(f"- {late} of {len(entries)} pull requests were not read before the deadline: "
                      "this cycle is over capacity.")
    cannot += [f"- A step for #{number} did not finish; whether it took effect is not known." for number in unfinished]

    whole = (board_outbox.is_complete("list", listed) and not lanes_unread and not ages.get("damaged")
             and bool(plans)  # a list that names no repository is not a cycle that read them all
             and not shared["publisher_error"])  # with no open pull request, nothing else would show it
    read_repos = [] if shared["board_error"] else [p["repo"] for p in plans if not p["unreadable"]]
    # a pull request that was not listed and could not be confirmed closed is unknown, not gone
    unconfirmed = [[p["repo"], n] for p in plans
                   for n in sorted(set(p["failed"]) - {e["number"] for e in p["entries"]})]
    summary = {"complete": whole, "repos_read": read_repos,
               "repos_unknown": sorted({p["repo"] for p in plans if p["repo"] not in read_repos} | set(errors)),
               "repos_dropped": listed.get("dropped", []) if whole else [],
               "unknown_prs": [[e["repo"], e["number"]] for e in unknown] + unconfirmed, "lines": lines}
    clear = board_outbox.all_read(summary) and not (cannot or any(e["read_failed"] for e in entries))

    covered = ", ".join(p["repo"] for p in plans if not p["unreadable"]) or "none"
    text = [header[0], f"Covered repos: {covered}", header[1], f"{header[2]}",
            f"Mini watcher stamp: {watch_said}", f"Ages counted since: {at_time(ages['counted_since'])}"]
    for title, found in (("Decisions", decisions), ("Do this first, then merge", first), ("Ready", ready)):
        if found:
            text += ["", f"## {title}", *found]
    if clear and not (decisions or first or ready):
        text += ["", "Nothing needs you."]
    if routeless:
        oldest = min(e.get("since", now) for e in routeless)
        text += ["", "## No allowed route",
                 f"- {len(routeless)} pull request(s) have no allowed route until Phase 2, the oldest for "
                 f"{hours(oldest, now)}: " + " ".join(link(e["repo"], e["number"]) for e in routeless)]
    if cannot:
        text += ["", "## Cannot confirm", *cannot]
    counts = ", ".join(f"{cls} {n}" for cls, n in sorted(rest.items())) or "none"
    if uncovered:
        running = running + ["- Not covered, GitHub answers 404 for the rules on main and they were never "
                             "seen gated: " + ", ".join(uncovered)]
    text += ["", "## The rest", f"- {counts}", *running, ""]
    return "\n".join(text), summary


# ---------------------------------------------------------------- which repositories

def checkout(repo, patterns):
    """A checkout of `repo` on this machine: $HOME/<name> when that is one, else the first that
    the discovery patterns match. None when there is none. Raises when a checkout looked at on
    the way could not be read: it may have been the one."""
    def roots():
        yield str(Path.home() / repo.split("/")[1])
        for pattern in patterns:
            yield from sorted(receipt_autopublish.matching(pattern))

    for root in roots():
        if receipt_autopublish.look(os.path.join(root, ".git")) is not None:
            ask = ["config", "--get", "remote.origin.url"]
            origin = receipt_autopublish.git_answer(root, ask, run(["git", "-C", root, *ask]))
            if receipt_autopublish.same_repo(origin, repo):
                return root
    return None


def policy(repo, root):
    """(answer, why): the gate's own publication policy, read in a child that can be killed."""
    here = str(Path(__file__).resolve().parent)
    try:
        r = run([sys.executable, "-B", "-c", POLICY_CHILD, here, root, repo], limit=POLICY_LIMIT)
        if r.returncode:
            return None, (r.stderr.strip().splitlines() or ["no error text"])[-1]
        answer = json.loads(r.stdout.strip().splitlines()[-1])
        return {"required": list(answer["required"]), "fingerprint": str(answer["fingerprint"])}, None
    except subprocess.TimeoutExpired:
        return None, "it did not answer in time and was stopped"
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def served(also, before):
    """(repositories as (repo, local), {name: why it could not be read}, gated set to keep,
    repositories not covered, repositories seen to be no longer served, whether every place was
    looked in). Without that last mark the list may be missing a repository.

    The gated ones on this machine (main requires the receipt), then those the wrapper names
    itself. `before` is the gated set of the last cycle. It is only used to notice one that has
    gone or can no longer be read: no policy answer is ever served from it.

    A 404 for the rules on main, for a repository never seen gated, is "not covered" and not a
    failed read: a checkout with no main branch, or of somebody else's repository, answers that
    every time, and counting it as unknown would fail every cycle for good."""
    named, found, errors, gated, open_main, uncovered = {}, {}, {}, {}, set(), []
    for pair in also.split():
        repo, _, local = pair.partition(":")
        if not receipt_autopublish.is_excluded(repo):
            named[repo.lower()] = (repo, local)
    broken = []
    for repo, patterns in receipt_autopublish.repos(broken):  # hands-off ones are already gone
        key = repo.lower()
        if key in named:
            continue
        try:
            root = checkout(repo, patterns)
        except (subprocess.TimeoutExpired, OSError):
            errors[repo] = "its checkout could not be read in time"
            continue
        except RuntimeError as exc:
            errors[repo] = f"its checkout could not be read: {str(exc)[:300]}"
            continue
        if not root:
            continue
        answer, why = policy(repo, root)
        if why and NO_MAIN_RULES.search(why) and key not in before:
            uncovered.append(repo)
        elif why:
            errors[repo] = f"its publication policy could not be read: {why[:300]}"
        elif RECEIPT in answer["required"]:
            found[key] = (repo, root)
            gated[key] = {"repo": repo, "fingerprint": answer["fingerprint"], "read_at": time.time()}
        else:
            open_main.add(key)
    for item in broken:
        errors[str(item)] = "it could not be read while looking for repositories"
    for key, row in before.items():
        repo = row["repo"]
        if key in gated or key in named or key in open_main or receipt_autopublish.is_excluded(repo):
            continue
        gated[key] = row
        errors.setdefault(repo, "it was gated in an earlier cycle and its checkout is no longer found "
                                "(gated.json in the state folder holds that set)")
    dropped = open_main | {repo.lower() for repo in uncovered}
    dropped |= {key for key, row in before.items() if receipt_autopublish.is_excluded(row["repo"])}
    return (list(found.values()) + list(named.values()), errors, gated, sorted(uncovered, key=str.lower),
            sorted(dropped), not broken)


def in_turn(listed, turn):
    """RestoreAssist first, the rest starting one further along each cycle, so a cycle that runs
    out of time does not leave the same repositories unread every time."""
    first = [p for p in listed if p[0].lower() == FIRST_REPO]
    rest = sorted((p for p in listed if p[0].lower() != FIRST_REPO), key=lambda p: p[0].lower())
    n = turn % len(rest) if rest else 0
    return first + rest[n:] + rest[:n]


def repo_list(also, dry_run):
    """Print one `REPO<tab>name<tab>checkout` line per repository to walk, and one UNKNOWN line
    for each that could not be read."""
    folder = cycle_folder()
    if folder:  # said before any read: a list that dies half way is not an empty list
        keep(folder / "started", time.time())
        keep(folder / LIST_RECORD, {"complete": False})
    path = STATE / "gated.json"
    unread = {}
    try:
        kept = json.loads(path.read_text()) if os.path.lexists(path) else {"turn": 0, "repos": {}}
        turn, before = int(kept["turn"]), dict(kept["repos"])
        before = {key: dict(row, repo=str(row["repo"])) for key, row in before.items()}
    except (OSError, ValueError, KeyError, TypeError):
        turn, before = 0, {}
        unread = {"the repositories gated last cycle": f"{path.name} could not be read"}
    listed, errors, gated, uncovered, dropped, everywhere = served(also, before)
    errors.update(unread)
    listed = in_turn(listed, turn)
    if folder:
        for repo, local in listed:
            keep(plan_path(folder, repo), unread_plan(repo, local, "the run ended before its report"))
        # written last, so it is marked complete only once everything it names is in place
        keep(folder / LIST_RECORD, {"complete": everywhere and not unread, "repos": [r for r, _ in listed],
                                    "errors": errors, "uncovered": uncovered, "dropped": dropped})
    if not dry_run and not unread:  # a set that could not be read is kept for a person to look at
        keep(path, {"turn": turn + 1, "repos": gated})
    for repo, local in listed:
        print(f"REPO\t{repo}\t{local}")
    for repo, why in sorted(errors.items()):
        print(f"UNKNOWN {repo}: {why}")
    for repo in uncovered:
        print(f"NOT COVERED {repo}: GitHub answers 404 for the rules on its main branch; never seen gated")
    return 2 if errors else 0


def view_header(now):
    here = board_outbox.where()
    dirty = {True: "yes", False: "no"}.get(here["dirty"], "unknown")
    return (f"# Pull requests, {at_time(now)}", f"Code revision: {here['revision']}, dirty: {dirty}",
            f"Host: {here['host']}, interpreter: {here['interpreter']}")


def finish(dry_run):
    """After every repo of a cycle has been surveyed: write the view, act, write it again with
    what the actions found, and leave the summary the heartbeat carries."""
    folder = cycle_folder()
    if folder is None:
        print("SHEPHERD_READ_FAILED --finish needs PR_OWNER_CYCLE")
        return 2
    shared = load_json(folder / "shared.json", None) or shared_reads(dry_run)
    listed = load_json(folder / LIST_RECORD, None)
    listed = listed if isinstance(listed, dict) else {}
    plans = load_plans(folder, listed.get("repos", []))
    errors, uncovered = listed.get("errors", {}), listed.get("uncovered", [])
    now = time.time()
    ages = aged(plans, shared, now, dry_run, errors)
    header = view_header(now)

    def write(unfinished, record):
        text, summary = founder_view(plans, dict(shared, list=record), errors, ages, unfinished, header, now,
                                     uncovered)
        STATE.mkdir(parents=True, exist_ok=True)
        state_write.write_atomic(STATE / "view.md", text.encode())
        keep(folder / "summary.json", summary)
        return text, summary

    # first, so a run that dies while acting has still said what it saw; it is not yet complete
    text, _ = write([], {"why": "This page was written before the steps of its cycle had finished"})
    print("\n".join(text.splitlines()[:6]), flush=True)  # the run report carries the same header
    unfinished = act(plans, shared, dry_run)
    _, summary = write(unfinished, listed)
    for other in folder.parent.iterdir():
        if other != folder and not dry_run:
            shutil.rmtree(other, ignore_errors=True)
    return 2 if shared["board_error"] or unfinished or errors or not board_outbox.all_read(summary) else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo")
    ap.add_argument("--local", help="local clone whose worktrees hold receipts")
    ap.add_argument("--finish", action="store_true", help="write the view and act, after the repos of a cycle")
    ap.add_argument("--repo-list", action="store_true", help="say which repositories a cycle walks")
    ap.add_argument("--also", default="", help="repo:checkout pairs served whatever their policy")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not (a.finish or a.repo_list) and not (a.repo and a.local):
        ap.error("--repo and --local are required")
    set_deadline()
    previous = signal.signal(signal.SIGALRM, out_of_time)
    if DEADLINE != float("inf"):  # --finish always gets time to write the view
        signal.alarm(max(BACKSTOP if a.finish else 1, int(time_left()) + BACKSTOP))
    try:
        if a.repo_list:
            return repo_list(a.also, a.dry_run)
        return finish(a.dry_run) if a.finish else cycle(a)
    except OutOfTime:
        print("SHEPHERD_READ_FAILED the run passed its deadline and was stopped: every PR not "
              "reported above is UNKNOWN")
        return 2
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def cycle(a):
    if receipt_autopublish.is_excluded(a.repo):
        print(f"SHEPHERD_EXCLUDED {a.repo} is hands-off: nothing was read or done")
        return 0
    if not a.dry_run:
        STATE.mkdir(parents=True, exist_ok=True)
    folder = cycle_folder()
    if folder:  # said before any read: a repo whose run dies is unknown, never absent
        keep(plan_path(folder, a.repo), unread_plan(a.repo, a.local, "the run ended before its report"))
    shared = cycle_shared(folder, a.dry_run) if folder else shared_reads(a.dry_run)
    if shared["board_error"]:
        print(f"SHEPHERD_READ_FAILED the board could not be read: {shared['board_error'][:300]}. No card is "
              "changed and nothing is started; a PR without a recorded hold is UNKNOWN", flush=True)
    plan = survey(a.repo, a.local, shared, a.dry_run)
    if folder:
        keep(plan_path(folder, a.repo), plan)
    if plan["unreadable"]:
        return 2
    failed = plan["failed"] + ([] if folder else act([plan], shared, a.dry_run))  # --finish acts for a cycle
    if failed:
        print(f"SHEPHERD_READ_FAILED GitHub could not be read for PR(s) {sorted(set(failed))}: "
              "reported UNKNOWN or held, never ready")
        return 2
    return 2 if shared["board_error"] else 0


if __name__ == "__main__":
    sys.exit(main())
