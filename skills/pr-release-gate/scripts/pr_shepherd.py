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
with four open review threads "MERGE-READY" while the rule said NOT_READY. The check triage
below only chooses the next mechanical step for a PR the rule does not call ready.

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
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_outbox  # noqa: E402
import bot_receipt  # noqa: E402
import pr_merge_ready  # noqa: E402
import state_write  # noqa: E402

GATE = Path.home() / ".claude/skills/pr-release-gate/scripts/pr_release_gate.py"
STATE = board_outbox.state_dir()  # ~/.local/state/pr-shepherd, or PR_OWNER_STATE
BOT = Path(__file__).resolve().parent / "bot_receipt.py"
LANE_STARTS = 3  # starts on one head that may end with no result before it goes to the founder
RECEIPT = "nexus/release-receipt"
OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}
READ_LIMIT = 60  # seconds for one GitHub read, comment or local git call
CYCLE_LIMIT = 20 * 60  # seconds for a whole cycle; PR_OWNER_DEADLINE (a time) overrides it
ATTEST_FLOOR = 600  # seconds for attest, or twice the longest one seen on this machine
BACKSTOP = 60  # seconds past the deadline before the alarm stops the run itself
MERGE_READ_LIMIT = pr_merge_ready.READ_TIMEOUT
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


def merge_verdict(repo, number, head):
    """pr_merge_ready.verdict, with each of its reads held to the time the cycle has left."""
    if time_left() <= 0:
        return "unreadable", None, ["the cycle's deadline passed before this PR was read"]
    pr_merge_ready.READ_TIMEOUT = min(MERGE_READ_LIMIT, time_left())
    return pr_merge_ready.verdict(repo, number, head)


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
        r = run(["gh", *args])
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


def checks(rollup):
    """name -> state for every check except the receipt status itself."""
    out = {}
    for c in rollup or []:
        name = c.get("name") or c.get("context")
        if name == RECEIPT:
            continue
        out[name] = c.get("conclusion") or c.get("state") or c.get("status") or "UNKNOWN"
    return out


def worktree_with_receipt(local, head):
    """A worktree of `local` checked out at `head` that holds a receipt file, else None."""
    r = run(["git", "-C", local, "worktree", "list", "--porcelain"])
    path = None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("HEAD ") and line[5:] == head and path:
            rp = run(["git", "-C", path, "rev-parse", "--git-path", "pr-release-gate.json"]).stdout.strip()
            rp = Path(rp) if Path(rp).is_absolute() else Path(path) / rp
            if rp.is_file():
                return path
    return None


def receipt_card(repo, number, status, note):
    """(held, message): held only when the board or the durable outbox has the card."""
    return board_outbox.send_ok({"id": f"MAC-RECEIPT-{repo.split('/')[-1].upper()}-{number}",
                              "title": f"{repo} #{number}: green PR has no release receipt",
                              "status": status, "note": note, "result": note})


def merge_card(repo, number, head, kind, status, note=None):
    """(held, message) for the one card that tells Phill a PR is waiting on his click.

    `kind` is the word pr_merge_ready.verdict gave ("ready" or "draft_only"); nothing here
    decides readiness. The id is per PR, so a new head, or a draft he has marked ready,
    updates the same card instead of adding one. needs_phill puts it under "Needs Phill" on
    the Mini's morning page."""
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
    note = todo if status == "todo" else note
    return board_outbox.send_ok({"id": f"MAC-MERGE-READY-{repo.split('/')[-1].upper()}-{number}",
                                 "title": title, "status": status, "note": note, "result": note,
                                 "needs_phill": status == "todo", "url": url})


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
            "read_failed": bool(c.read is None or f.get("board_error") or missing)}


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
    """True while that process is still a bot lane. When ps cannot be run it counts as running:
    not knowing must not start a second one."""
    try:
        r = run(["/bin/ps", "-p", str(pid), "-o", "command="])
    except (OSError, subprocess.TimeoutExpired):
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


def sync_merge_card(repo, number, head, state, why, cards, save, dry_run):
    """Raise, keep or close this PR's merge card to match the rule's verdict; returns what was done.

    `cards` maps PR number -> {"head", "kind"} for each card raised and not yet closed. An
    entry changes only once the card is held (on the board or in the durable outbox) and is
    saved at once, so a run that dies later does not raise the same card again and a card
    that was not held is sent again next run. "unreadable" changes nothing: not knowing is
    neither a reason to tell Phill to merge nor a reason to withdraw the card."""
    key = str(number)
    have = cards.get(key)
    if state == "unreadable":
        return ""
    if state in ("ready", "draft_only"):
        want = {"head": head, "kind": state}
        if have == want:
            return "merge card already raised for this head"
        if dry_run:
            return "(dry-run) would raise a merge card for Phill"
        held, action = merge_card(repo, number, head, state, "todo")
        if held:
            cards[key] = want
            save()
        return action
    if not have:
        return ""
    if dry_run:
        return "(dry-run) would close the merge card"
    held, action = merge_card(repo, number, have["head"], have["kind"], "done",
                              f"No longer waiting on Phill. On commit {head[:12]} the merge rule says: "
                              + "; ".join(why)[:400])
    if held:
        cards.pop(key)
        save()
    return action


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--local", required=True, help="local clone whose worktrees hold receipts")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    set_deadline()
    previous = signal.signal(signal.SIGALRM, out_of_time)
    if DEADLINE != float("inf"):
        signal.alarm(max(1, int(time_left()) + BACKSTOP))
    try:
        return cycle(a)
    except OutOfTime:
        print("SHEPHERD_READ_FAILED the run passed its deadline and was stopped: every PR not "
              "reported above is UNKNOWN")
        return 2
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def cycle(a):
    STATE.mkdir(parents=True, exist_ok=True)
    asked_file = STATE / f"{a.repo.replace('/', '__')}-rebase-asked.json"
    asked = json.loads(asked_file.read_text()) if asked_file.is_file() else {}
    cards_file = STATE / f"{a.repo.replace('/', '__')}-receipt-cards.json"
    carded = json.loads(cards_file.read_text()) if cards_file.is_file() else {}
    merge_file = STATE / f"{a.repo.replace('/', '__')}-merge-cards.json"
    merge_cards = json.loads(merge_file.read_text()) if merge_file.is_file() else {}

    def save_merge_cards():
        state_write.write_atomic(merge_file, json.dumps(merge_cards, indent=1).encode())

    try:
        main_sha = gh_json("api", f"repos/{a.repo}/commits/main", "--jq", "{sha:.sha}")["sha"]
        runs = gh_json("api", f"repos/{a.repo}/commits/{main_sha}/check-runs?per_page=100",
                       "--jq", "[.check_runs[]|{name,conclusion,status}]")
        prs = gh_json("pr", "list", "-R", a.repo, "--state", "open", "--limit", "100", "--json",
                      "number,title,author,headRefName,headRefOid,isDraft,statusCheckRollup")
    except RuntimeError as exc:
        print(f"SHEPHERD_READ_FAILED {exc}")
        return 2
    main_red = sorted(r["name"] for r in runs
                      if r["status"] == "completed" and (r["conclusion"] or "").upper() not in {"SUCCESS", "NEUTRAL", "SKIPPED"})
    main_pending = [r["name"] for r in runs if r["status"] != "completed"]
    print(f"main {main_sha[:8]}: " + (f"RED on {main_red}" if main_red else
          "pending" if main_pending else "green"))

    rows, unreadable = [], []
    for p in sorted(prs, key=lambda p: p["number"]):
        n, head = p["number"], p["headRefOid"]
        state, _, why = merge_verdict(a.repo, n, head)
        if state == "unreadable":  # GitHub drops the odd call: read once more before saying unknown
            state, _, why = merge_verdict(a.repo, n, head)
        merge_action = sync_merge_card(a.repo, n, head, state, why, merge_cards, save_merge_cards, a.dry_run)
        if state == "unreadable":
            unreadable.append(n)
            rows.append((n, head[:8], p["title"][:60], "UNKNOWN: the merge rule could not read GitHub for this PR "
                         f"({why[0][:200]}); nothing was done for it this run", ""))
            continue
        st = checks(p["statusCheckRollup"])
        has_receipt = any((c.get("context") == RECEIPT and (c.get("state") or "").upper() == "SUCCESS")
                          for c in p["statusCheckRollup"] or [])
        red = sorted(k for k, v in st.items() if v.upper() in {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"})
        pending = sorted(k for k, v in st.items() if v.upper() not in OK and k not in red)
        bot = p["author"]["login"] in ("app/dependabot", "dependabot[bot]", "dependabot")
        # Only a red PR's line depends on it, so only a red PR pays for the read or can lose it.
        behind = behind_main(a.repo, head, main_sha) if red and state not in ("ready", "draft_only") else 0
        if behind is None:
            unreadable.append(n)
        action = ""
        if has_receipt and str(n) in carded and not a.dry_run:
            held, action = receipt_card(a.repo, n, "done", f"Receipt present on head {head[:12]}.")
            if held:
                carded.pop(str(n))
        if state == "ready":
            need = "READY FOR PHILL'S MERGE (the pr_merge_ready rule passed on this head)"
        elif state == "draft_only":
            need = 'DRAFT, everything else passed: Phill presses "Ready for review", then Merge'
        elif pending:
            need = f"WAITING on GitHub checks: {pending}"
        elif red and bot and behind and not main_red:
            need = f"red on {red}, {behind} behind a green main: Dependabot rebase"
            if asked.get(str(n)) != head:
                if not a.dry_run:
                    try:
                        r = run(["gh", "pr", "comment", str(n), "-R", a.repo, "--body", "@dependabot rebase"])
                        failed = "" if r.returncode == 0 else r.stderr.strip()[:160]
                    except subprocess.TimeoutExpired:
                        failed = "no answer in time"
                    if not failed:
                        asked[str(n)] = head
                        action = "asked Dependabot to rebase"
                    else:
                        action = f"rebase comment FAILED: {failed}"
                else:
                    action = "(dry-run) would ask Dependabot to rebase"
            else:
                action = "rebase already asked for this head"
        elif red:
            need = f"RED on {red}" + (" (UNKNOWN how far behind main: GitHub could not be read)" if behind is None
                                      else f" ({behind} behind main)" if behind else "") + ": needs a fix"
        elif has_receipt:
            need = "NOT READY for merge: " + "; ".join(why)[:400]
        else:
            try:
                wt, seen = worktree_with_receipt(a.local, head), True
            except subprocess.TimeoutExpired:
                wt, seen = None, False
            if not seen:  # not knowing about a receipt is not the same as there being none
                need = "UNKNOWN: the local worktrees could not be read in time; nothing was done"
                unreadable.append(n)
            elif wt:
                need = "receipt exists locally: attest"
                if not a.dry_run:
                    action, finished = attest(wt)
                    if not finished:
                        unreadable.append(n)
                else:
                    action = f"(dry-run) would attest from {wt}"
            elif bot:
                # Dependabot cannot run the gate, and a report line alone left #1361 waiting
                # six hours (04/11/2026). bot_receipt runs it for pin-only bumps and raises a
                # board card for everything else.
                need = "checks green, NO receipt: bot receipt lane"
                action = bot_lane(a.repo, a.local, n, head, p["headRefName"], p["title"], a.dry_run)
            else:
                need = "checks green, NO receipt: needs independent review + receipt"
                if carded.get(str(n)) == head:
                    action = "card already raised for this head"
                elif not a.dry_run:
                    held, action = receipt_card(a.repo, n, "todo",
                                          f"Head {head[:12]} is green without {RECEIPT}. Owner: the "
                                          f"{a.repo.split('/')[-1]} repo-captain lane runs the release gate on this "
                                          f"exact head (independent review, issue, publish); Tier 1 diffs go to Phill.")
                    if held:
                        carded[str(n)] = head
                else:
                    action = "(dry-run) would raise a receipt card"
        rows.append((n, head[:8], p["title"][:60], need, "; ".join(x for x in (merge_action, action) if x)))

    open_numbers = {str(p["number"]) for p in prs}
    missing = sorted({k for k in list(merge_cards) + list(carded) if k not in open_numbers}, key=int)
    gone = {n: pr_gone(a.repo, int(n)) for n in missing}
    for n in missing:
        if gone[n] is not True:
            unreadable.append(int(n))
            print(f"#{n} has a card and is not in the open-PR list, but GitHub " +
                  ("says it is still open" if gone[n] is False else "could not be read") + ": card kept")
    for n in [k for k in merge_cards if gone.get(k) is True]:
        if not a.dry_run:
            held, _ = merge_card(a.repo, int(n), merge_cards[n]["head"], merge_cards[n]["kind"], "done",
                                 "No longer waiting on Phill: the PR is merged or closed.")
            if held:
                merge_cards.pop(n)
                save_merge_cards()
    for n in [k for k in carded if gone.get(k) is True]:
        if not a.dry_run:
            held, _ = receipt_card(a.repo, int(n), "done", "PR is no longer open.")
            if held:
                carded.pop(n)

    asked_file.write_text(json.dumps(asked, indent=1))
    if not a.dry_run:
        cards_file.write_text(json.dumps(carded, indent=1))
    for n, h, t, need, action in rows:
        print(f"#{n} {h} {t}\n    -> {need}" + (f"\n    done: {action}" if action else ""))
    if unreadable:
        print(f"SHEPHERD_READ_FAILED GitHub could not be read for PR(s) {unreadable}: "
              "reported UNKNOWN, never ready")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
