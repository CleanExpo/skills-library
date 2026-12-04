#!/usr/bin/env python3
"""Put a card on the fleet board, or keep it locally until the board can take it.

WHY (UNI-3575, 26/11/2026): the board lives on the Mini and is written over ssh. Every
card the shepherd and the bot lane raised was "best effort": with the Mini offline the
ssh failed, the card was dropped, and the only trace was a line in a report file nobody
reads. A failure that is detected but never reaches an owner is not handled.

Now a card the board cannot take is written to a local outbox
(~/.local/state/pr-shepherd/board-outbox.json, 0600, keyed by card id so a later status
for the same card replaces the earlier one), and every send first replays the outbox in
order. Nothing is lost while the Mini is away. Every card is written to the outbox
before the board is contacted, and only the replay pushes, so the board only ever receives
the latest status for an id: a finished card is never reopened by an older queued copy.

A card the board answers but does not take is kept, reported with the board's own words,
and passed over, so it never holds back the cards behind it. Only a board that does not
answer ends a send, and "unreachable" is said only when the ssh connection fails
(UNI-3662: one refused close held the whole queue under "board unreachable").

HOW A CARD CLOSES (UNI-3662). Callers send status "done" to mean "this alert no longer
applies". These cards are alerts, not delivered work, so the sender claims no delivery: the
board row becomes "superseded", with the caller's note saying what replaced it. The board's
Done rule gates only a new "done" claim (UNI-3298 already marks replaced reviews
"superseded"). A row that carries a pinned completion_contract is delivery work: "done" is
sent unchanged and the Done rule alone decides.

A CLAIMED ROW (UNI-3748). A "todo" write on an open row that somebody has claimed keeps that
row's status; the rest of the write applies, and a close still works.

A CARD WRITE sets only the fields named in the board script. It never writes holds, a
founder step or a claim on an existing row.

THE PULL-REQUEST OWNER (UNI-3748). Each pull request has a card of its own,
PR-OWNER-<OWNER>-<REPO>-<N>, holding the captain's holds (a failed review, or a ruling the
founder owes) and any step he must do before merging. hold, clear-hold, step and clear-step
change it in one locked write, read it back and exit non-zero unless the board shows the
change. A hold or step that cannot be confirmed is kept in a second outbox and replayed
(a failed review that was never written would let the pull request return to the ready list);
a clear is never queued.

WHOSE A CARD IS. Two pull requests can share a PR card or merge card id. The url the card stores
says which one it is about: a write, a queued copy, a hold or a step for the other pull request
changes nothing and is said (other_pr). A queued step takes the place of the board's only when
it is newer than all that record knows (step_newer), at replay and in the shepherd's view alike.

A READY CARD (needs_phill true) is never queued: it goes to the board now or not at all.
Inside the same locked write the board refuses a merge card while any hold on the PR card is
uncleared for that head, or while a founder step is open and the card does not put it first.

WHERE IT WRITES. On the board host the board script runs here; elsewhere over ssh. Both run
under the same board lock. An explicit BOARD_SSH_HOST always means ssh to that host.

This is the one owner of the board write; bot_receipt.py, pr_shepherd.py, shepherd_watch.py
and pr_shepherd_all.sh all call it.

CLI:
  board_outbox.py card --id ID --title T --status todo|done --note TEXT
  board_outbox.py flush
  board_outbox.py read
  board_outbox.py hold --repo O/R --pr N --head SHA --kind review|ruling --link URL --by WHO [--report FILE]
  board_outbox.py clear-hold --repo O/R --pr N --hold-id ID --passed-head SHA --link URL
  board_outbox.py step --repo O/R --pr N --text TEXT --by WHO
  board_outbox.py clear-step --repo O/R --pr N
  board_outbox.py replay
  board_outbox.py beat --exit N [--paused] [--summary FILE]
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import platform
import re
import signal
import socket
import time
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_write  # noqa: E402  the one checked writer of state files

BOARD = "/Volumes/Mini Mini 2T Storage/ops/jobs.json"
BOARD_HOST = "Phills-Mac-mini"  # the machine that holds BOARD; its gethostname() adds ".local"
SSH_TIMEOUT = 60
LOCK_WAIT = 40  # a hold waits this long for the board lock, inside the ssh limit
PR_PREFIX = "PR-OWNER-"
MERGE_PREFIX = "MAC-MERGE-READY-"
# The files whose uncommitted edits make a heartbeat or watcher stamp say "dirty".
OWNER_FILES = ("pr_shepherd.py", "pr_shepherd_all.sh", "board_outbox.py", "shepherd_watch.py",
               "pr_merge_ready.py", "receipt_autopublish.py")

# What may be believed of a record that was read from disk. Every record a later run decides by
# is judged here and nowhere else: its shape, and no time more than SKEW ahead of the clock.
# One text, run in two places, like the rules below.
STORED_RULES = r'''
import datetime, re
SKEW = datetime.timedelta(minutes=5)  # how far another machine's clock may be ahead

def instant(v):
    """An ISO time that names its zone, or None."""
    if not isinstance(v, str):
        return None
    try:
        at = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo and at.year >= 2000 else None

def _past(v, now):
    at = instant(v)
    return at is not None and at - now <= SKEW

def _day(v, now):
    try:
        day = datetime.date.fromisoformat(v)
    except (TypeError, ValueError):
        return False
    return day <= (now + SKEW).astimezone().date()

def _count(v, now):
    return type(v) is int and v >= 0

def _flag(v, now):
    return type(v) is bool

def _string(v, now):
    return isinstance(v, str)

def _or_none(check):
    return lambda v, now: v is None or check(v, now)

def is_line(v):
    """One line of the founder's list, as the heartbeat carries it."""
    return (isinstance(v, dict) and isinstance(v.get("repo"), str)
            and bool(re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", v["repo"]))
            and type(v.get("number")) is int and isinstance(v.get("class"), str)
            and isinstance(v.get("head"), str) and isinstance(v.get("step", ""), str))

def _lines(v, now):
    return isinstance(v, list) and all(is_line(x) for x in v)

def _names(v, now):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)

def _prs(v, now):
    return isinstance(v, list) and all(
        isinstance(p, list) and len(p) == 2 and isinstance(p[0], str) and type(p[1]) is int for p in v)

def _texts(v, now):
    return isinstance(v, dict) and all(isinstance(x, str) for x in v.values())

def _records(v, now):
    return isinstance(v, list) and all(isinstance(x, dict) for x in v)

def _numbers(v, now):
    return isinstance(v, list) and all(type(x) is int for x in v)

def _mapping(v, now):
    return isinstance(v, dict)

def _anything(v, now):
    return True  # it only has to be there

# What each kind of record vouches for when it says it is complete: every field a reader takes an
# answer from, each in its own shape. A new such field belongs here.
CYCLE = {"repos_read": _names, "repos_unknown": _names, "repos_dropped": _names, "unknown_prs": _prs,
         "lines": _lines}  # the cycle summary, and the heartbeat made from it
VOUCHED = {
    "cycle": CYCLE,
    "list": {"repos": _names, "errors": _texts, "uncovered": _names, "dropped": _names},
    "plan": {"repo": _string, "local": _string, "entries": _records, "gone": _numbers, "failed": _numbers},
    "board": {"total": _count, "cards": _mapping, "watch": _anything},
}

# Completeness has this one owner. A record something is inferred from carries `complete`, set only
# by its producer once it has finished, and the mark is believed only beside everything its kind of
# record vouches for: a missing field is never read as an empty one. Nothing is removed, closed,
# declared clear or counted as a clean run from any other record.
def is_complete(kind, record):
    return (isinstance(record, dict) and record.get("complete") is True
            and all(name in record and check(record[name], None) for name, check in VOUCHED[kind].items()))

def all_read(record):
    """A complete cycle with nothing in it that could not be read: only then is "nothing" an answer."""
    return is_complete("cycle", record) and not record["repos_unknown"] and not record["unknown_prs"]

def _conditions(v, now):
    return isinstance(v, dict) and all(
        isinstance(r, dict) and _past(r.get("since"), now) and _or_none(_past)(r.get("sent_at"), now)
        for r in v.values())

# kind of record -> (fields it must have, fields it may have)
SHAPES = {
    "heartbeat": ({"ended_at": _past, "consecutive_nonzero": _count, "paused": _flag, "lines": _lines},
                  dict(CYCLE, last_ok_at=_or_none(_past), complete=_flag)),
    "stamp": ({"at": _past}, {"paused": _flag}),
    "state": ({}, {"day": _day, "count": _count, "lines": _lines, "conditions": _conditions,
                   "no_success_since": _past, "delivery_card": _flag, "failed_sends": _count,
                   "last_seen": _past, "unread_since": _past, "sent_at": _or_none(_past), "card": _flag,
                   "unreadable": _string}),
}

def stored_problem(kind, data, now):
    """Why a record of this kind is not to be believed, or None."""
    if not isinstance(data, dict):
        return "it is not a record"
    required, optional = SHAPES[kind]
    for name in required:
        if name not in data:
            return "%s is missing" % name
    for name, check in list(required.items()) + list(optional.items()):
        if name in data and not check(data[name], now):
            return "%s has the wrong shape, or is ahead of the clock" % name
    if kind == "state" and ("day" in data) != ("count" in data):
        return "the day and its count are not both there"
    return None
'''

# The shape of a PR card, and when a ready card may be written over one. One text, run in two
# places: here (the classifier reads cards with it) and inside the board scripts below, which
# travel to the board host.
RECORD_RULES = STORED_RULES + r'''
HOLD_KEYS = ("hold_id", "head", "kind", "link", "recorded_by", "recorded_at",
             "passed_head", "clear_link", "cleared_at")
STEP_KEYS = ("text", "recorded_by", "recorded_at", "cleared_at")
HOLD_KINDS = ("review", "ruling")
STEP_LIMIT = 200
PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/pull/([0-9]+)")

def pr_card_id(repo, number):
    owner, name = repo.split("/", 1)
    return ("PR-OWNER-%s-%s-%d" % (owner, name, int(number))).upper()

def merge_card_id(repo, number):
    return "MAC-MERGE-READY-%s-%d" % (repo.split("/")[-1].upper(), int(number))

# Whose a card is. Two pull requests can share an id: the merge card's leaves the owner out, and
# the PR card's joins owner and name with a dash that a name may hold. The url a card stores says
# which pull request it is about, and it is judged here and nowhere else.
def pr_named(row):
    """(owner/repo in lower case, number) a card or queued record says it is about, or None."""
    found = PR_URL.fullmatch(str(row.get("url"))) if isinstance(row, dict) else None
    return (found.group(1).lower(), int(found.group(2))) if found else None

def same_pr(a, b):
    return pr_named(a) == pr_named(b)

def other_pr(row, url):
    """Why a standing card is not the card of the pull request at url, or None. A card that names
    no pull request is nobody's."""
    stored = pr_named(row)
    if stored is not None and stored == pr_named({"url": url}):
        return None
    return "card %s belongs to %s, not to %s" % (row.get("id"), row.get("url") or "no pull request", url)

def _step_times(s):
    """The times a step record knows, or None when one of them cannot be read."""
    times = [instant(s.get(k)) for k in ("recorded_at", "cleared_at") if s.get(k) is not None]
    return times if times and None not in times else None

def step_covers(old, new):
    """Whether the step a record holds is known to be at least as new as one recorded elsewhere."""
    times, at = _step_times(old) if old else None, instant(new.get("recorded_at"))
    return bool(times) and at is not None and max(times) >= at

def step_newer(old, new):
    """Whether a step recorded elsewhere may take the place of the one a record holds: only one
    recorded after everything the record knows, its recording and its clearing. When that cannot
    be told it may only add caution: it applies where no step is open."""
    if old is None:
        return True
    times, at = _step_times(old), instant(new.get("recorded_at"))
    if times is None or at is None:
        return old.get("cleared_at") is not None
    return at > max(times)

def is_head(v):
    return isinstance(v, str) and len(v) == 40 and all(c in "0123456789abcdef" for c in v)

def _text(v):
    return isinstance(v, str) and bool(v)

def _hold_problem(h):
    if not isinstance(h, dict) or sorted(h) != sorted(HOLD_KEYS):
        return "a hold has the wrong fields"
    if h["kind"] not in HOLD_KINDS or not is_head(h["head"]):
        return "a hold has an unknown kind or head"
    if not all(_text(h[k]) for k in ("hold_id", "link", "recorded_by", "recorded_at")):
        return "a hold is missing text"
    if h["passed_head"] is None:
        if h["clear_link"] is not None or h["cleared_at"] is not None:
            return "a hold is half cleared"
    elif not (is_head(h["passed_head"]) and _text(h["clear_link"]) and _text(h["cleared_at"])):
        return "a hold is half cleared"
    elif h["kind"] == "review" and h["passed_head"] == h["head"]:
        return "a review hold is cleared by the head it failed"

def record_problem(row):
    """Why a PR card is not the shape this reader knows (schema 1), or None."""
    if not isinstance(row, dict) or row.get("schema") != 1:
        return "not a schema 1 PR card"
    if not isinstance(row.get("holds"), list) or "founder_step" not in row:
        return "holds or founder_step is missing"
    for h in row["holds"]:
        why = _hold_problem(h)
        if why:
            return why
    s = row["founder_step"]
    if s is None:
        return None
    if not isinstance(s, dict) or sorted(s) != sorted(STEP_KEYS):
        return "the founder step has the wrong fields"
    if not (_text(s["text"]) and len(s["text"]) <= STEP_LIMIT and _text(s["recorded_by"])
            and _text(s["recorded_at"]) and (s["cleared_at"] is None or _text(s["cleared_at"]))):
        return "the founder step is unreadable"

def open_holds(row, head):
    """Holds not cleared for this head. A cleared hold closes only the head it passed on."""
    return [h for h in row["holds"] if h["passed_head"] != head]

def open_step(row):
    s = row["founder_step"]
    return s if s is not None and s["cleared_at"] is None else None

def ready_refusal(card, pr_row):
    """Why a ready (needs_phill) card may not be written over this PR card, or None."""
    if pr_row is None:
        return None
    why = record_problem(pr_row)
    if why:
        return "the PR card is unreadable (%s)" % why
    why = other_pr(pr_row, card.get("url"))
    if why:
        return why
    if open_holds(pr_row, card.get("head")):
        return "an uncleared hold is recorded on this pull request"
    step = open_step(pr_row)
    if step and not (card.get("do_first") is True and step["text"] in str(card.get("note"))):
        return "a founder step is open and this card does not put it first"
'''
exec(RECORD_RULES)  # defines stored_problem, is_head, record_problem, open_holds, ready_refusal

_BOARD_PRELUDE = r'''
import datetime, json, os, sys, tempfile
sys.path.insert(0, os.path.expanduser("~/.local/bin"))
import jobs_lock
CLOSED = ("done", "superseded", "cancelled")
def rows_of(d):
    jobs = d["jobs"] if isinstance(d, dict) else d
    if not isinstance(jobs, list):
        raise ValueError("the board's jobs are not a list")
    return jobs
def find(jobs, jid):
    return next((j for j in jobs if isinstance(j, dict) and j.get("id") == jid), None)
'''

CARD_SCRIPT = _BOARD_PRELUDE + RECORD_RULES + r'''
FIELDS = ("title", "status", "note", "result", "needs_phill", "url", "owner", "head", "pr_card",
          "withdrawn_by", "do_first")
card = json.loads(sys.argv[1])
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
ID_OF = {"PR-OWNER-": pr_card_id, "MAC-MERGE-READY-": merge_card_id}
def m(d):
    jobs = rows_of(d)
    named = None
    for prefix, make in ID_OF.items():
        if not card["id"].startswith(prefix):
            continue
        named = pr_named(card)
        if named is None or make(*named) != card["id"]:
            raise ValueError("card refused: it must carry the url of the pull request its id names")
        standing = find(jobs, card["id"])
        why = standing is not None and other_pr(standing, card["url"])
        if why:
            raise ValueError("card refused, nothing was written: " + why)
    if card["status"] == "todo" and card.get("needs_phill"):
        if card["id"].startswith("MAC-MERGE-READY-"):
            if not (is_head(card.get("head")) and card.get("pr_card") == pr_card_id(*named)):
                raise ValueError("ready card refused: a merge card must name its PR card and head")
        if card.get("pr_card"):
            why = ready_refusal(card, find(jobs, card["pr_card"]))
            if why:
                raise ValueError("ready card refused: " + why)
    fields = {k: card[k] for k in FIELDS if k in card}
    j = find(jobs, card["id"])
    if j is not None:
        if card["status"] == "done":
            if j.get("status") in CLOSED:
                return True
            if j.get("completion_contract") is None:
                fields["status"] = "superseded"
                if "needs_phill" in j:
                    fields["needs_phill"] = False
        elif card["status"] == "todo" and j.get("claimed_by") and j.get("status") not in CLOSED:
            del fields["status"]  # somebody is on it: a todo write never takes it back
        j.update(fields, updated=now)
        return True
    if card["status"] != "done" and not card["id"].startswith("PR-OWNER-"):  # a PR card is made by hold or step
        jobs.append({"id": card["id"], **fields, "claimed_by": None, "claimed_at": None, "updated": now})
    return True
jobs_lock.update_jobs(sys.argv[2], m)
print("board ok")
'''

HOLD_SCRIPT = _BOARD_PRELUDE + RECORD_RULES + r'''
op = json.loads(sys.argv[1])
path = sys.argv[2]
kind = op["op"]
def mutate(d):
    jobs = rows_of(d)
    row = find(jobs, op["pr_card"])
    created = row is None
    if created:
        if kind not in ("hold", "step"):
            raise ValueError("there is no PR card " + op["pr_card"])
        row = {"id": op["pr_card"], "title": op["title"], "status": "todo", "note": op["title"], "url": op["url"],
               "schema": 1, "holds": [], "founder_step": None, "claimed_by": None, "claimed_at": None}
    why = record_problem(row)
    if why:
        raise ValueError("PR card %s is unreadable (%s); it must be repaired by hand" % (row.get("id"), why))
    why = other_pr(row, op["url"])
    if why:
        raise ValueError(why + "; nothing was written")
    if kind == "hold":
        if any(h["hold_id"] == op["hold"]["hold_id"] for h in row["holds"]):
            return False
        row["holds"].append(op["hold"])
    elif kind == "step":
        if not step_newer(row["founder_step"], op["step"]):
            return False  # the board holds something as new: a late replay changes nothing
        row["founder_step"] = op["step"]
    elif kind == "clear-hold":
        h = next((h for h in row["holds"] if h["hold_id"] == op["hold_id"]), None)
        if h is None:
            raise ValueError("no hold %s on %s" % (op["hold_id"], row["id"]))
        if h["kind"] == "review" and op["passed_head"] == h["head"]:
            raise ValueError("a review hold is not cleared by the head it failed")
        if h["passed_head"] == op["passed_head"]:
            return False
        h.update(passed_head=op["passed_head"], clear_link=op["link"], cleared_at=op["now"])
    elif kind == "clear-step":
        s = open_step(row)
        if s is None:
            raise ValueError("no open founder step on " + row["id"])
        s["cleared_at"] = op["now"]
    else:
        raise ValueError("unknown operation " + kind)
    if created:
        jobs.append(row)
    row["updated"] = op["now"]
    if kind in ("hold", "step"):
        if row.get("status") in CLOSED:
            row["status"] = "todo"
        merge = find(jobs, op["merge_card"])
        if merge is not None and merge.get("status") not in CLOSED and not other_pr(merge, op["url"]):
            note = "Withdrawn: a %s was recorded on this pull request (%s)." % (kind, op["link"] or op["pr_card"])
            merge.update(status="superseded", needs_phill=False, withdrawn_by=op["marker"], note=note,
                         result=note, updated=op["now"])
    return True
jobs_lock.update_jobs(path, mutate, timeout=op["lock_wait"])
with open(path) as f:  # confirmed by what the board now holds, never by what was meant
    row = find(rows_of(json.load(f)), op["pr_card"])
if row is None or record_problem(row) or other_pr(row, op["url"]):
    sys.exit("not confirmed: the board does not show a readable PR card after the write")
if kind == "hold":
    ok = any(h["hold_id"] == op["hold"]["hold_id"] for h in row["holds"])
elif kind == "step":
    s = row["founder_step"]
    ok = s == op["step"] or step_covers(s, op["step"])
elif kind == "clear-hold":
    ok = any(h["hold_id"] == op["hold_id"] and h["passed_head"] == op["passed_head"] for h in row["holds"])
else:
    ok = row["founder_step"] is not None and row["founder_step"]["cleared_at"] is not None
if not ok:
    sys.exit("not confirmed: the board does not show the change after the write")
print("board ok")
'''

READ_SCRIPT = _BOARD_PRELUDE + r'''
path = sys.argv[2]
with open(path) as f:
    jobs = rows_of(json.load(f))
cards = {j["id"]: j for j in jobs
         if isinstance(j, dict) and str(j.get("id", "")).startswith(("PR-OWNER-", "MAC-MERGE-READY-"))}
watch = None
stamp = os.path.join(os.path.dirname(path), "pr-owner", "watch.json")
if os.path.lexists(stamp):
    try:
        with open(stamp) as f:
            watch = json.load(f)
    except Exception as exc:
        watch = {"unreadable": type(exc).__name__}
print(json.dumps({"schema": 1, "complete": True, "total": len(jobs), "cards": cards, "watch": watch}))
'''

BEAT_SCRIPT = STORED_RULES + r'''
import json, os, sys, tempfile
beat = json.loads(sys.argv[1])
ops = os.path.dirname(sys.argv[2])
if not os.path.isdir(ops):
    sys.exit("the ops folder is not there: " + ops)
folder = os.path.join(ops, "pr-owner")
if not os.path.isdir(folder):
    os.mkdir(folder)
path = os.path.join(folder, "heartbeat.json")
try:
    with open(path) as f:
        old = json.load(f)
    if not isinstance(old, dict):
        old = {}
except (OSError, ValueError, RecursionError):
    old = {}
now = datetime.datetime.now(datetime.timezone.utc)
def carried(name, other):
    """A value of the old heartbeat that a reader would believe, or the other."""
    required, optional = SHAPES["heartbeat"]
    return old[name] if name in old and dict(required, **optional)[name](old[name], now) else other
count = carried("consecutive_nonzero", 0)
ok_at = carried("last_ok_at", None)
if not beat["paused"]:  # a paused run is neither a success nor a failure
    clean = beat["exit"] == 0 and all_read(beat)  # exit 0 alone is not a cycle that read everything
    count = 0 if clean else count + 1
    if clean:
        ok_at = beat["ended_at"]
beat.update(consecutive_nonzero=count, last_ok_at=ok_at)
fd, tmp = tempfile.mkstemp(dir=folder, prefix=".heartbeat-")
with os.fdopen(fd, "w") as f:
    json.dump(beat, f, indent=1)
    f.flush()
    os.fsync(f.fileno())
os.chmod(tmp, 0o644)
os.replace(tmp, path)
print("board ok")
'''


def state_dir() -> Path:
    override = os.environ.get("PR_OWNER_STATE")
    if override:
        return Path(override)
    return Path(os.environ.get("HOME") or Path.home()) / ".local/state/pr-shepherd"


def ops_dir() -> Path:
    """Where the heartbeat, the watcher stamp and the Mini pause file live, beside the board."""
    return Path(BOARD).parent / "pr-owner"


def outbox_path() -> Path:
    return state_dir() / "board-outbox.json"


def holds_outbox_path() -> Path:
    return state_dir() / "board-holds-outbox.json"


def now_text() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


def on_board_host(name: str | None = None) -> bool:
    name = socket.gethostname() if name is None else name
    return (name[:-len(".local")] if name.endswith(".local") else name) == BOARD_HOST


def local_route() -> bool:
    return not os.environ.get("BOARD_SSH_HOST") and on_board_host()


def kill_group(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        p.communicate(timeout=5)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        pass


def run_group(argv: list, timeout: float, cwd=None, env=None) -> subprocess.CompletedProcess:
    """subprocess.run with a limit that kills the child's whole process group. A limit that
    killed only the direct child waited for ever on a grandchild still holding the pipe."""
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
    except BaseException:  # the time limit, or the cycle's own alarm
        kill_group(p)
        raise
    return subprocess.CompletedProcess(argv, p.returncode, out, err)


def _sh(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


class BoardDown(Exception):
    """The board did not answer, so nothing queued behind this card can be sent either."""


class BoardUnreadable(Exception):
    """The board could not be read. Never an empty board."""


def _last_line(text: str) -> str:
    """The remote error itself: the last line, after any login-shell noise and traceback."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else "no error text"


def _run(argv: list, timeout: float, cwd=None) -> subprocess.CompletedProcess:
    return run_group(argv, timeout, cwd=cwd)


def _board(script: str, payload: dict, timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run one board script against BOARD: here on the board host, over ssh anywhere else.
    Raises BoardDown when there was no answer; otherwise the caller judges the exit."""
    timeout = SSH_TIMEOUT if timeout is None else timeout
    local = local_route()
    if local:
        # -I and "/": jobs_lock comes from ~/.local/bin, as over ssh, never from a stray folder
        argv, cwd = [sys.executable, "-I", "-c", script, json.dumps(payload), BOARD], "/"
    else:
        host = os.environ.get("BOARD_SSH_HOST") or "mini"
        argv, cwd = ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", host, "python3", "-c",
                     _sh(script), _sh(json.dumps(payload)), _sh(BOARD)], None
    try:
        r = _run(argv, timeout, cwd=cwd)
    except subprocess.TimeoutExpired:
        raise BoardDown(f"no answer from the board within {timeout:.0f} s") from None
    except OSError as exc:
        raise BoardDown(f"board not contacted, the board script did not start ({type(exc).__name__})") from None
    if r.returncode == 255 and not local:  # ssh's own exit: the connection failed
        raise BoardDown(f"board unreachable (ssh exit 255: {_last_line(r.stderr or r.stdout)})")
    if r.returncode < 0:
        raise BoardDown(f"no answer from the board, the call was stopped by signal {-r.returncode}")
    return r


def _answer(r: subprocess.CompletedProcess) -> tuple[bool, str]:
    if r.returncode == 0:
        return True, ""
    return False, f"board exit {r.returncode}: {_last_line(r.stderr or r.stdout)}"


def _push(card: dict) -> tuple[bool, str]:
    """One write to the board. (True, '') taken; (False, why) the board answered but did not
    take this card; raises BoardDown when there was no answer."""
    return _answer(_board(CARD_SCRIPT, card))


def read(timeout: float | None = None) -> dict:
    """The PR cards, merge cards and watcher stamp. Counts only with exit 0, parsable JSON, the
    expected schema, the completeness mark and a total row count above zero; anything else raises
    BoardUnreadable."""
    try:
        r = _board(READ_SCRIPT, {}, timeout)
    except BoardDown as exc:
        raise BoardUnreadable(str(exc)) from None
    if r.returncode:
        raise BoardUnreadable(_answer(r)[1])
    try:
        data = json.loads(r.stdout)
    except ValueError:
        raise BoardUnreadable("the board answered with something that is not JSON") from None
    if not (is_complete("board", data) and data.get("schema") == 1 and data["total"] > 0):
        raise BoardUnreadable("the board answer is not the expected shape, or holds no row")
    return data


class _Locked:
    """Exclusive lock on the outbox for one read-modify-write."""

    def __enter__(self):
        state_dir().mkdir(parents=True, exist_ok=True)
        self.f = open(state_dir() / "board-outbox.lock", "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _is_card(c) -> bool:
    return (isinstance(c, dict) and isinstance(c.get("id"), str) and c["id"]
            and isinstance(c.get("title"), str) and c.get("status") in ("todo", "done"))


def _same_card(a, b: dict) -> bool:
    """Whether two queued cards are one card: the same id and, for a pull request's card, the
    same pull request."""
    if not isinstance(a, dict) or a.get("id") != b.get("id"):
        return False
    return not str(b.get("id")).startswith((PR_PREFIX, MERGE_PREFIX)) or same_pr(a, b)


def _take(cards: dict, card: dict) -> tuple[str, dict | None]:
    """Take this card's queued copy out: (the key it goes back under, the copy or None). Two pull
    requests can share an id, and neither replaces or drops the other's."""
    copy = None
    for key in [k for k, held in cards.items() if _same_card(held, card)]:
        copy = cards.pop(key)
    return (card["id"] if card["id"] not in cards else f"{card['id']} {card.get('url')}"), copy


def _salvage(raw: bytes) -> tuple[dict, int]:
    """Every parseable card object in an unusable outbox, keyed by card id (a later copy of
    an id wins, as in a normal send), and how many cards were lost. The file's bytes are
    never touched; this only reads them."""
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list):
        found = [c for c in data if _is_card(c)]
        lost = len(data) - len(found)
    else:
        # Unparseable (e.g. cut off mid-write) or a wrong-shape root: walk the text and keep
        # each complete card object. A card holds no nested object, so a hit is whole.
        dec, found, i = json.JSONDecoder(), [], 0
        while (i := text.find("{", i)) != -1:
            try:
                obj, end = dec.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            if _is_card(obj):
                found.append(obj)
                i = end
            else:
                i += 1
        lost = max(0, text.count('"id"') - len(found))
    kept: dict = {}
    for card in found:
        key, _ = _take(kept, card)
        kept[key] = card
    return kept, lost


def _set_aside(p: Path) -> dict:
    """Keep an unreadable outbox under a name no later one can overwrite, and return the
    queue to continue with: every salvageable card plus one MAC-OUTBOX-SET-ASIDE todo card
    naming the kept file and how many cards were salvaged or lost. Callers suppress a card
    once it is held, so without this the cards in the file would never be sent again.

    Order matters (review of e0e3613e): COPY the original bytes aside, then replace the
    outbox with the salvaged queue in one atomic step. The original is never renamed away
    first, so a failed write (a full disk) leaves board-outbox.json in place and unchanged,
    the exception reaches send_ok (which then reports not held), and the next run retries."""
    aside = p.with_name(f"{p.stem}.corrupt-{time.time_ns()}-{os.getpid()}.json")
    raw = p.read_bytes()
    cards, lost = _salvage(raw)
    note = (f"The board outbox could not be read and was set aside as {aside}. "
            f"Cards salvaged and re-queued: {len(cards)}; cards lost (not recoverable): {lost}. "
            f"Original bytes are intact in that file; inspect it and re-raise anything missing.")
    alert = {"id": f"MAC-OUTBOX-SET-ASIDE-{aside.name.split('corrupt-')[1][:-5]}", "title":
             f"PR shepherd outbox set aside ({aside.name}): salvaged {len(cards)}, lost {lost}",
             "status": "todo", "note": note, "result": note}
    cards[alert["id"]] = alert
    state_write.write_atomic(aside, raw)
    try:
        _write(cards)  # durable before anything else runs; replayed and sent like any queued card
    except OSError:
        try:
            aside.unlink()  # the original is still in place; do not leave a stray copy per retry
        except OSError:
            pass
        raise
    return cards


def _read() -> dict:
    p = outbox_path()
    try:
        data = json.loads(p.read_text()) if p.is_file() else {}
    except ValueError:
        # A corrupt outbox is kept aside, never silently emptied.
        return _set_aside(p)
    if not isinstance(data, dict):
        # Valid JSON of the wrong shape is corrupt too (review of fec9aaae): reading it as
        # empty let the next write discard its cards.
        return _set_aside(p)
    return data


def _write(cards: dict) -> None:
    p = outbox_path()
    if not cards:
        p.unlink(missing_ok=True)
        return
    state_write.write_atomic(p, json.dumps(cards, indent=1).encode())


def pending() -> dict:
    with _Locked():
        return _read()


def _is_ready(card) -> bool:
    return bool(isinstance(card, dict) and card.get("status") == "todo" and card.get("needs_phill"))


def _replay(cards: dict) -> tuple[dict, str]:
    """Push queued cards in order, removing each one the board takes. A card the board does not
    take is kept, reported on stderr and passed over. A board that does not answer ends the run,
    so an offline board costs one connect timeout, not one per queued card.

    Returns ({card id: why it was not taken}, why the board did not answer or '')."""
    refused: dict = {}
    for cid in list(cards):
        if _is_ready(cards[cid]):  # queued by older code: the head or a hold may have moved since
            print(f"board_outbox: {cid} is a ready card found in the outbox; discarded, never sent late",
                  file=sys.stderr)
            del cards[cid]
            continue
        try:
            ok, why = _push(cards[cid])
        except BoardDown as exc:
            print(f"board_outbox: {exc}; stopped at {cid}", file=sys.stderr)
            return refused, str(exc)
        if ok:
            del cards[cid]
        else:
            refused[cid] = why
            print(f"board_outbox: {cid} not taken, kept in outbox: {why}", file=sys.stderr)
    return refused, ""


def flush() -> int:
    """Replay queued cards in order; keep the ones the board does not take. Returns how many remain."""
    with _Locked():
        cards = _read()
        _replay(cards)
        _write(cards)
        return len(cards)


def send_ok(card: dict) -> tuple[bool, str]:
    """Replay the outbox, then push this card; queue it if the board cannot take it. Never raises.

    The only way to send a card, by design: two review rounds found callers that
    recorded a card as raised while ignoring whether it was held, so no form of send
    that drops `held` exists. Returns (held, message). held is True when the board has the card or the outbox
    holds it durably; False means it is NOWHERE, and the caller must try again later
    rather than record it as raised (review of 86521d63: a recorded-but-lost card
    suppressed every retry for that head). A ready card is the exception to queueing: held
    is True only when the board took it.

    Write-ahead (review of c926dd9a): the card's newest status replaces any queued copy
    and is made durable in the outbox BEFORE the board is contacted. The outbox therefore
    only ever holds the latest status for an id. If the board takes the card and the clear
    afterwards fails, or the process dies in between, the next replay re-sends that same
    latest status (CARD_SCRIPT leaves an already closed card alone on a repeated close),
    never an older todo that would reopen a finished card.
    """
    if _is_ready(card):
        return _send_ready(card)
    try:
        lock = _Locked().__enter__()
    except OSError as exc:
        return False, f"board card NOT updated and NOT queued: {type(exc).__name__}"
    try:
        try:
            cards = _read()
            key, _ = _take(cards, card)  # this send supersedes its queued copy ...
            cards[key] = card            # ... and goes last, after what was queued before it
            _write(cards)                # durable first: from here the card is held
        except OSError as exc:
            return False, f"board card NOT updated and NOT queued: {type(exc).__name__}"
        try:
            refused, down = _replay(cards)
            _write(cards)
        except OSError as exc:
            # The outbox already holds this card's latest status; a later run replays it.
            return True, f"board card held in outbox; clearing it failed ({type(exc).__name__}), replayed next run"
    finally:
        lock.__exit__(None, None, None)
    return True, _outcome(key, cards, refused, down)


def _send_ready(card: dict) -> tuple[bool, str]:
    """A ready card goes to the board now or not at all. One the board takes drops a queued
    close of the same id; one refused or unsent leaves that close queued."""
    try:
        with _Locked():
            waiting = _replay_holds()
            if any(o["pr_card"] == card.get("pr_card") and (pr_named(card) is None or same_pr(o, card))
                   for o in waiting):
                return False, "ready card not sent: a hold or step for this pull request has not reached the board"
            cards = _read()
            key, close = _take(cards, card)
            refused, why = _replay(cards)
            taken = False
            if not why:
                try:
                    taken, why = _push(card)
                except BoardDown as exc:
                    why = str(exc)
            if not taken and close is not None and not _is_ready(close):
                cards[key] = close
            _write(cards)
    except (OSError, ValueError) as exc:
        return False, f"ready card not sent: the outbox could not be used ({type(exc).__name__})"
    if taken:
        return True, "board card updated"
    return False, f"ready card not taken by the board, and not queued: {why}"


def _outcome(cid: str, kept: dict, refused: dict, down: str) -> str:
    """What happened to this card, and how many others the board did not take."""
    if cid not in kept:
        msg = "board card updated"
    elif cid in refused:
        msg = f"board did not take this card ({refused[cid]}): card queued in outbox"
    else:
        msg = f"{down}: card queued in outbox"
    others = len(refused) - (cid in refused)
    if others:
        msg += f"; {others} other queued card(s) not taken by the board, kept (reasons on stderr)"
    return msg


# ------------------------------------------------------------------ holds and founder steps

def _op_key(op: dict) -> tuple:
    return (op["pr_card"], pr_named(op), op["op"], op["hold"]["hold_id"] if op["op"] == "hold" else "")


def pending_ops() -> list:
    """Holds and steps not yet confirmed on the board. An unreadable queue raises: a lost
    hold must never read as no hold."""
    p = holds_outbox_path()
    if not os.path.lexists(p):
        return []
    data = json.loads(p.read_text())
    if not (isinstance(data, list) and all(
            isinstance(o, dict) and o.get("op") in ("hold", "step") and isinstance(o.get("pr_card"), str)
            and isinstance(o.get(o["op"]), dict) and pr_named(o) is not None for o in data)):
        raise ValueError(f"{p} is not a list of holds and steps; repair it by hand")
    return data


def _write_ops(ops: list) -> None:
    p = holds_outbox_path()
    if not ops:
        p.unlink(missing_ok=True)
        return
    state_write.write_atomic(p, json.dumps(ops, indent=1).encode())


def _send_op(op: dict) -> tuple[bool, str]:
    """(True, '') only when the board shows the change. Raises BoardDown when it did not answer."""
    return _answer(_board(HOLD_SCRIPT, dict(op, lock_wait=LOCK_WAIT)))


def _replay_holds() -> list:
    """Send every queued hold and step, oldest first; keep those the board does not confirm.
    The caller holds the outbox lock. A board that does not answer ends the run. Returns the
    ones still waiting."""
    ops = pending_ops()
    kept = []
    for i, op in enumerate(ops):
        try:
            ok, why = _send_op(op)
        except BoardDown as exc:
            print(f"board_outbox: {exc}; {len(ops) - i} hold(s) or step(s) still waiting", file=sys.stderr)
            kept += ops[i:]
            break
        if not ok:
            kept.append(op)
            print(f"board_outbox: {op['op']} for {op['pr_card']} not confirmed, kept: {why}", file=sys.stderr)
    if kept != ops:
        _write_ops(kept)
    return kept


def replay_holds() -> list:
    with _Locked():
        return _replay_holds()


def _target(repo: str, number: int) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", repo) or int(number) <= 0:
        raise ValueError(f"not a repository and pull request: {repo!r} #{number}")
    return {"pr_card": pr_card_id(repo, number), "merge_card": merge_card_id(repo, number),
            "title": f"{repo} #{int(number)}: pull-request owner record",
            "url": f"https://github.com/{repo}/pull/{int(number)}", "now": now_text()}


def _head(value: str) -> str:
    value = (value or "").strip().lower()
    if not is_head(value):
        raise ValueError(f"a full 40 character commit id is needed, not {value!r}")
    return value


def _needed(value: str, what: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError(f"{what} is needed")
    return value


def _queued_command(op: dict) -> tuple[bool, str]:
    """Write-ahead: the hold or step is durable here before the board is contacted, so a run
    that dies between the two still replays it."""
    with _Locked():
        older, queued = [], False
        try:
            older = [o for o in pending_ops() if _op_key(o) != _op_key(op)]
            _write_ops(older + [op])
            queued = True
        except (OSError, ValueError) as exc:
            print(f"board_outbox: the {op['op']} could not be queued: {exc}", file=sys.stderr)
        if queued and older:
            confirmed = _op_key(op) not in [_op_key(o) for o in _replay_holds()]  # oldest first
            why = "see the reasons above"
        else:
            try:
                confirmed, why = _send_op(op)
            except BoardDown as exc:
                confirmed, why = False, str(exc)
            if confirmed and queued:
                _write_ops([])
    if confirmed:
        return True, f"{op['op']} confirmed on the board ({op['pr_card']})"
    kept = "queued here and replayed on every cycle" if queued else "NOT queued: it is nowhere"
    return False, f"{op['op']} NOT confirmed on the board ({why}); {kept}"


def hold(repo: str, number: int, head: str, kind: str, link: str, by: str,
         report: str | None = None) -> tuple[bool, str]:
    """Record a failed review (kind review) or a ruling the founder owes (kind ruling)."""
    if kind not in HOLD_KINDS:
        raise ValueError(f"kind is one of {HOLD_KINDS}")
    head, link = _head(head), _needed(link, "a link")
    seed = Path(report).read_bytes() if report else f"{link}\n{head}".encode()
    op = _target(repo, number)
    hold_id = hashlib.sha256(seed).hexdigest()[:16]
    op.update(op="hold", link=link, marker=hold_id, hold={
        "hold_id": hold_id, "head": head, "kind": kind, "link": link, "recorded_by": _needed(by, "who records it"),
        "recorded_at": op["now"], "passed_head": None, "clear_link": None, "cleared_at": None})
    return _queued_command(op)


def step(repo: str, number: int, text: str, by: str) -> tuple[bool, str]:
    """Record the one thing the founder must do before he merges."""
    text = _needed(text, "the step")
    if len(text) > STEP_LIMIT:
        raise ValueError(f"a step is {STEP_LIMIT} characters at most, this one is {len(text)}")
    op = _target(repo, number)
    op.update(op="step", link="", marker="step", step={
        "text": text, "recorded_by": _needed(by, "who records it"), "recorded_at": op["now"], "cleared_at": None})
    return _queued_command(op)


def _clear(op: dict, drops) -> tuple[bool, str]:
    """A clear is never queued: applied late it could clear a hold on a head nobody re-read."""
    with _Locked():
        _replay_holds()
        try:
            confirmed, why = _send_op(op)
        except BoardDown as exc:
            confirmed, why = False, str(exc)
        if confirmed:
            ops = pending_ops()
            kept = [o for o in ops if not drops(o)]
            if kept != ops:
                _write_ops(kept)  # a queued copy of what was just cleared must not come back
    if confirmed:
        return True, f"{op['op']} confirmed on the board ({op['pr_card']})"
    return False, f"{op['op']} NOT confirmed on the board ({why}); nothing was queued, run it again"


def clear_hold(repo: str, number: int, hold_id: str, passed_head: str, link: str) -> tuple[bool, str]:
    op = _target(repo, number)
    op.update(op="clear-hold", hold_id=_needed(hold_id, "the hold id"), passed_head=_head(passed_head),
              link=_needed(link, "a link"))
    return _clear(op, lambda o: o["pr_card"] == op["pr_card"] and same_pr(o, op) and o["op"] == "hold"
                  and o["hold"]["hold_id"] == op["hold_id"])


def clear_step(repo: str, number: int) -> tuple[bool, str]:
    op = _target(repo, number)
    op.update(op="clear-step", link="")
    return _clear(op, lambda o: o["pr_card"] == op["pr_card"] and same_pr(o, op) and o["op"] == "step")


# ------------------------------------------------------------------ heartbeat

def revision() -> tuple[str, bool | None]:
    """(commit of the running scripts, whether the owner's files have uncommitted edits).
    ("unknown", None) when git cannot say: never reported as clean."""
    here = str(Path(__file__).resolve().parent)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        head = run_group(["git", "-C", here, "rev-parse", "HEAD"], 20, env=env)
        edits = run_group(["git", "-C", here, "status", "--porcelain", "--", *OWNER_FILES], 20, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown", None
    if head.returncode or edits.returncode:
        return "unknown", None
    return head.stdout.strip(), bool(edits.stdout.strip())


def where() -> dict:
    rev, dirty = revision()
    return {"revision": rev, "dirty": dirty, "host": socket.gethostname(),
            "interpreter": f"{sys.executable} {platform.python_version()}"}


def beat(exit_code: int, paused: bool = False, summary: dict | None = None) -> tuple[bool, str]:
    """The shepherd's heartbeat on the board host. Never queued: a late one would read as fresh.
    A cycle that left no summary, or part of one, is marked as not complete, so the empty lists
    sent for what it lacks are never read as an answer."""
    whole = is_complete("cycle", summary)
    summary = summary if isinstance(summary, dict) else {}
    payload = dict(where(), ended_at=now_text(), exit=int(exit_code), paused=bool(paused), complete=whole,
                   **{name: summary.get(name, []) for name in CYCLE})
    try:
        ok, why = _answer(_board(BEAT_SCRIPT, payload))
    except BoardDown as exc:
        return False, str(exc)
    return ok, "heartbeat written" if ok else why


# ------------------------------------------------------------------ command line

def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("card")
    c.add_argument("--id", required=True)
    c.add_argument("--title", required=True)
    c.add_argument("--status", choices=["todo", "done"], required=True)
    c.add_argument("--note", required=True)
    sub.add_parser("flush")
    sub.add_parser("read")
    sub.add_parser("replay")
    for name, flags in (("hold", ("head", "link", "by")), ("clear-hold", ("hold-id", "passed-head", "link")),
                        ("step", ("text", "by")), ("clear-step", ())):
        p = sub.add_parser(name)
        p.add_argument("--repo", required=True)
        p.add_argument("--pr", required=True, type=int)
        for flag in flags:
            p.add_argument("--" + flag, required=True)
        if name == "hold":
            p.add_argument("--kind", required=True, choices=["review", "ruling"])
            p.add_argument("--report", help="the failed review report; its hash names the hold")
    w = sub.add_parser("cycle-clean", help="exit 0 only for a summary of a cycle that read everything")
    w.add_argument("--summary", required=True)
    b = sub.add_parser("beat")
    b.add_argument("--exit", required=True, type=int)
    b.add_argument("--paused", action="store_true")
    b.add_argument("--summary", help="the cycle summary file, when one was written")
    return ap


def _change(a) -> tuple[bool, str]:
    if a.cmd == "hold":
        return hold(a.repo, a.pr, a.head, a.kind, a.link, a.by, a.report)
    if a.cmd == "clear-hold":
        return clear_hold(a.repo, a.pr, a.hold_id, a.passed_head, a.link)
    if a.cmd == "step":
        return step(a.repo, a.pr, a.text, a.by)
    return clear_step(a.repo, a.pr)


def _summary(path: str | None):
    """The cycle's summary file, or None when there is none or it cannot be read."""
    if not (path and os.path.isfile(path)):
        return None
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        print(f"board_outbox: the cycle summary could not be read: {exc}", file=sys.stderr)
        return None


def main() -> int:
    a = _parser().parse_args()
    if a.cmd == "card":
        held, msg = send_ok({"id": a.id, "title": a.title, "status": a.status, "note": a.note, "result": a.note})
        print(msg)
        return 0 if held else 1
    if a.cmd == "read":
        try:
            print(json.dumps(read(), indent=1))
        except BoardUnreadable as exc:
            print(f"BOARD_UNREADABLE {exc}", file=sys.stderr)
            return 2
        return 0
    if a.cmd == "cycle-clean":
        if all_read(_summary(a.summary)):
            return 0
        print("board_outbox: this cycle left no complete summary with everything in it read")
        return 1
    if a.cmd == "beat":
        ok, msg = beat(a.exit, a.paused, _summary(a.summary))
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    try:
        if a.cmd == "flush":
            print(f"outbox remaining: {flush()}")
            print(f"holds and steps remaining: {len(replay_holds())}")
            return 0
        if a.cmd == "replay":
            left = replay_holds()
            print(f"holds and steps remaining: {len(left)}")
            return 1 if left else 0
        ok, msg = _change(a)
    except (OSError, ValueError) as exc:
        print(f"board_outbox: {a.cmd} refused: {exc}", file=sys.stderr)
        return 1
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
