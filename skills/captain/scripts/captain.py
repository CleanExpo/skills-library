#!/usr/bin/env python3
"""Captain's rules, in code. Standard library only. Never writes to GitHub, Linear or a live site.

  captain.py stage ITEM.json            the stage one item has really reached, and what is missing
  captain.py next ESTATE.json           what Captain does next, and what only the founder can decide
  captain.py stamp ITEM.json go|goal|accept   the fingerprint a founder decision must carry to count
  captain.py checks ITEM.json           the name each acceptance check and live step must be reported under
  captain.py prove ITEM.json PROOF COMMIT TIMES -- COMMAND...
                                        run a check, write its evidence file from what really happened
  captain.py release OWNER/REPO PR LIVE_SHA   ask GitHub what merged and whether the live commit has it
  captain.py board OWNER/REPO...        where every open pull request is stuck
  captain.py selftest                   prove the rules hold, and prove the proof can fail

Exit codes: 0 answered, 1 answered but something is missing, 2 could not run (UNKNOWN).

Outcomes are read from the evidence file, not from the card.

Limit: evidence files are checked for existence, content hash and a line naming the card, the proof and
the commit. That stops missing, stale, borrowed and mislabelled evidence. It cannot tell a well-made forgery, so the reviewer opens them.
Files git ignores (installed packages, build output) are not compared with the commit.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import re
import subprocess
import sys
from pathlib import Path

STAGES = ("captured", "planned", "built", "tested", "simulated", "reviewed", "released", "live", "accepted")
SHA = re.compile(r"[0-9a-f]{40}")
NEEDS = ("spend", "credentials", "production-data", "customer-message")     # what an item can wait on
FOUNDER_ONLY = NEEDS + ("merge", "accept", "go")                           # what Captain never does itself
DOCUMENT = re.compile(r"(docs/.+|README|CHANGELOG)\.md")     # .mdx pages run as code and skill files steer agents: both are tested
WIP_LIMIT = 3          # items being worked on at once
REPEAT_LIMIT = 3       # the same fault this many times in a week is the system's fault
PROOFS = ("tests", "tests-without", "simulation", "review", "second-review", "live")
OWN_LOG = re.compile(rf"[A-Za-z0-9._-]+-(?:{'|'.join(PROOFS)})-[0-9a-f]{{8}}\.log")
RUN_LIMIT = 3600       # seconds one run of a check may take
JOURNEY_RUNS = 3       # a customer journey must pass this many times in a row, not once


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _sha(v) -> bool:
    return isinstance(v, str) and SHA.fullmatch(v) is not None


def _part(item: dict, key: str) -> dict:
    v = item.get(key)
    return v if isinstance(v, dict) else {}


def _lines(v) -> list:
    return v if isinstance(v, list) and v and all(_text(x) for x in v) else []


def _print(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


BASE = Path(".")


def _read_file(path: str) -> bytes:
    return (BASE / path).read_bytes()


READ = _read_file


def _changed_line(files) -> str:
    return "captain-changed " + json.dumps(sorted(files))


def _file_id(i: dict) -> str:
    """The card id as part of a file name. Two ids never share one."""
    raw = str(i.get("id"))
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw)
    return safe if safe == raw else f"{safe}-{_print('id', raw)[:8]}"


def _latest(i: dict) -> str:
    return _file_id(i) + "-latest.json"


def check_id(text: str) -> str:
    """Names one check by its wording, so a script written for another check cannot answer for it."""
    return _print("check", text)[:8]


def evidence(part: dict, commit, i: dict, name: str, checks: list = (), runs: int = 1) -> list[str]:
    """The file is there, is the one recorded, says which card, proof, commit and plan it is for, and says it passed.
    Outcomes are read here, from the run's own log, and never from the card."""
    e = _part(part, "evidence")
    if not _text(e.get("path")) or not _text(e.get("sha256")):
        return ["no evidence file"]
    if Path(e["path"]).name != e["path"]:
        return ["evidence file is not beside the card"]
    try:
        body = READ(e["path"])
    except (OSError, KeyError, ValueError):
        return ["evidence file cannot be read"]
    if hashlib.sha256(body).hexdigest() != e["sha256"]:
        return ["evidence file is not the one recorded"]
    try:
        latest = json.loads(READ(_latest(i)))[f"{name} {commit}"]
    except (OSError, KeyError, ValueError, TypeError):
        return ["the record of the latest run of this check cannot be read"]
    if latest != e["sha256"]:
        return ["a later run of this check gave another result"]
    if b"advice_only" in body:
        return ["evidence is crew advice, which never counts as proof"]
    label = f"captain-evidence {i.get('id')} {name} {commit}"
    if not _sha(commit) or label not in body.decode("utf-8", "replace").splitlines():
        return [f"evidence does not carry the line: {label}"]
    lines = body.decode("utf-8", "replace").splitlines()
    if [x for x in lines if x.startswith("captain-plan")] != [f"captain-plan {go_stamp(i)}"]:
        return ["the evidence is for an older plan"]
    if [x for x in lines if x.startswith("captain-verdict")] != ["captain-verdict pass"]:
        return ["the evidence itself does not say it passed"]
    if [x for x in lines if x.startswith("captain-check")] != [f"captain-check {check_id(x)} pass" for x in checks]:
        return [f"the evidence does not show these exact {len(checks)} checks passing"]
    ran = [int(x.split()[1]) for x in lines if re.fullmatch(r"captain-runs \d+", x)]
    if len(ran) != 1 or ran[0] < runs:
        return [f"the evidence does not show {runs} run(s) in a row"]
    # his reviewer format gives each checklist row PASS or N/A
    said = {x.lower() for x in re.findall(r"\bverdict[\"'*]*\s*:\s*[\"'*]*(\w+)", "\n".join(x for x in lines if not x.startswith("captain-")), re.I)}
    if name.endswith("review") and not ("pass" in said and said <= {"pass", "n"}):
        return ["the reviewer's own words do not give a verdict of PASS"]
    if name == "live" and [x for x in lines if x.startswith("captain-new-errors")] != ["captain-new-errors 0"]:
        return ["the evidence does not show the live site's error log was read and had no new errors"]
    if name == "live" and [x for x in lines if x.startswith("captain-site")] != [f"captain-site {i.get('site')} {commit}"]:
        return ["the walk did not report that it used the real live site on this commit"]
    return []


# ---- founder decisions count only for the exact thing decided (method: ECC operator-approval-loop)

def go_stamp(i: dict) -> str:
    return _print("go", i.get("id"), i.get("idea"), i.get("who"), i.get("result"), i.get("acceptance"), i.get("live_check"), i.get("touches"), i.get("site"))


def goal_stamp(goal: str, scope) -> str:
    return _print("goal", goal, scope)


def _outside(paths: list, allowed) -> list:
    return [p for p in paths if ".." in p or not any(p == a or p.startswith(a.rstrip("/") + "/") for a in _lines(allowed))]


def accept_stamp(i: dict) -> str:
    return _print("accept", go_stamp(i), i.get("head"), i.get("merge"), i.get("live"))


YES = r"(?:yes|yep|yeah|ok|okay|go|go ahead|go for it|approved|i approve|accepted|i accept|agreed|done|(?:build|ship|merge|do|accept|approve) it)"
POLITE = r"(?:please|thanks|thank you|great|good|perfect|captain|claude)"
PLAIN_YES = re.compile(rf"(?:{POLITE}[\s,.!]+)*{YES}(?:[\s,.!]+(?:{YES}|{POLITE}))*[\s.!]*", re.I)


def _decision(d: dict, stamp: str) -> bool:
    """His yes, when the whole reply is a plain yes. A question, a condition or anything mixed means ask again."""
    return PLAIN_YES.fullmatch(str(d.get("words")).strip()) is not None and d.get("by") == "founder" and d.get("answer") == "yes" and _text(d.get("source")) and d.get("for") == stamp


def _owed(i: dict):
    """The founder-only step the item waits on. Merge and accept are worked out from the stage, never declared."""
    return None if i.get("needs") in (None, "merge", "accept") else i["needs"]


def _has_go(i: dict) -> bool:
    if _decision(_part(i, "go"), go_stamp(i)):
        return True
    # One standing yes for a named goal covers its items inside the parts of the product he said yes to,
    # except any that need a founder-only step.
    scope = _part(i, "go").get("scope")
    return _text(i.get("goal")) and _owed(i) is None and not _outside(_lines(i.get("touches")) or ["?"], scope) \
        and _decision(_part(i, "go"), goal_stamp(i["goal"], scope))


# ---- the nine checks

def _captured(i):
    return [f"no {k}" for k in ("idea", "who", "result") if not _text(i.get(k))]


def _plan_gaps(i):
    site = [] if re.fullmatch(r"https://[\w.-]+", str(i.get("site"))) else ["no live site address, as https://name with no path"]
    return site + [m for k, m in (("acceptance", "no acceptance checks"), ("live_check", "no live check written before the build"),
                           ("touches", "no list of what the change may touch")) if not _lines(i.get(k))]


def _planned(i):
    return _plan_gaps(i) + ([] if _has_go(i) else ["no founder GO for this exact plan"])


def _built(i):
    if not _sha(i.get("head")):
        return ["no full commit SHA"]
    if not _lines(i.get("changed")):
        return ["changed files not listed"]
    stray = _outside(i["changed"], i.get("touches"))
    return [f"changed outside the plan: {', '.join(stray[:5])}"] if stray else []


def _on_head(i, part, name, checks=(), runs=1):
    out = []
    if not _sha(i.get("head")) or part.get("sha") != i.get("head"):
        out.append(f"{name} not run on the current commit")
    if part.get("passed") is not True:
        out.append(f"{name} did not pass")
    return out + [f"{name}: {m}" for m in evidence(part, i.get("head"), i, name, checks, runs)]


def _same_files(i, part):
    """The files on the card are the files git says the tested commit changes, so a stale list cannot skip a check."""
    try:
        lines = READ(_part(part, "evidence")["path"]).decode("utf-8", "replace").splitlines()
    except (OSError, KeyError, ValueError, TypeError):
        return ["the files the commit changes were not recorded"]
    told = [x for x in lines if x.startswith("captain-changed")]
    return [] if told == [_changed_line(_lines(i.get("changed")))] else ["the files on the card are not the files the commit changes"]


def _only_documents(i) -> bool:
    """Read from the file list, which _tested holds to what git says, not from anyone's say-so."""
    return bool(_lines(i.get("changed"))) and all(DOCUMENT.fullmatch(f) for f in i["changed"])


def _command(part) -> list:
    return [x for x in READ(part["evidence"]["path"]).decode("utf-8", "replace").splitlines() if x.startswith("captain-command")]


def _tested(i):
    p, red = _part(i, "tests"), _part(i, "tests_without")
    out = _on_head(i, p, "tests") + _same_files(i, p)
    if _only_documents(i):
        return out          # no test can fail for want of a document
    never = _on_head(i, red, "tests-without")
    if not out and not never and _command(p) != _command(red):
        never = ["the failing run used another command"]
    return out + [f"tests never seen failing without the change: {m}" for m in never]


def _simulated(i):
    p = _part(i, "simulation")
    if _only_documents(i):
        return []
    out = _on_head(i, p, "simulation", _lines(i.get("acceptance")), JOURNEY_RUNS)
    if p.get("target") != "product":
        out.append("simulation did not run the real product code")
    return out


def _reviewed(i):
    p, maker = _part(i, "review"), i.get("builder_family")
    out = _on_head(i, p, "review")
    two = i.get("high_risk") is not False or not _only_documents(i)         # the card cannot call code low risk
    seen = [p.get("family")] + ([_part(i, "second_review").get("family")] if two else [])
    if two:
        out += _on_head(i, _part(i, "second_review"), "second-review")
    if not _text(maker) or not _text(p.get("family")) or p["family"].strip().lower() == maker.strip().lower():
        out.append("review not shown to come from a different model family")
    if len(seen) == 2 and (not _text(seen[1]) or seen[1].strip().lower() in (str(maker).strip().lower(), str(seen[0]).strip().lower())):
        out.append("second reviewer not shown to be a different model family from the builder and the first")
    return out


def _released(i):
    p = _part(i, "merge")
    out = [] if _sha(p.get("sha")) else ["not merged"]
    if sorted(_lines(p.get("changed"))) != sorted(_lines(i.get("changed"))):
        out.append("the files GitHub says changed are not the files on the card")
    return out + ([] if _sha(i.get("head")) and p.get("head") == i.get("head") else ["the merge is not of the reviewed commit"])


def _live(i):
    p = _part(i, "live")
    out = [] if _sha(p.get("sha")) else ["live site's commit not read"]
    if not _sha(p.get("contains")) or p.get("contains") != _part(i, "merge").get("sha"):
        out.append("live site not shown to contain this merge")
    return out + [f"live: {m}" for m in evidence(p, p.get("sha"), i, "live", _lines(i.get("live_check")))]


def _accepted(i):
    if _owed(i) is not None:
        return [f"still waiting on: {_owed(i)}"]
    return [] if _decision(_part(i, "accepted"), accept_stamp(i)) else ["founder has not accepted this exact release"]


CHECKS = dict(zip(STAGES, (_captured, _planned, _built, _tested, _simulated, _reviewed, _released, _live, _accepted)))


def stage(item: dict) -> dict:
    """The last stage whose proof, and every proof before it, holds. A later claim never skips a gap."""
    reached = None
    for name in STAGES:
        missing = CHECKS[name](item)
        if missing:
            return {"id": item.get("id"), "reached": reached, "next": name, "missing": missing, "done": False}
        reached = name
    return {"id": item.get("id"), "reached": reached, "next": None, "missing": [], "done": True}


def approach(thing: dict, name: str | None = None) -> str:
    """'go', 'change' (same approach failed twice) or 'park' (three different approaches failed)."""
    tries = [t for t in thing.get("attempts") or [] if isinstance(t, dict) and (name is None or t.get("stage") == name)]
    used = [str(t.get("approach")) for t in tries]
    if len(set(used)) >= 3:
        return "park"
    return "change" if used and used.count(used[-1]) >= 2 else "go"


ORDER = {"fix-live": 0, "prepare-live-fix": 0, "live": 1, "check-merge": 1, "fix-the-system": 2}


def next_moves(estate: dict) -> dict:
    """Order: live faults, prove what merged, fix one repeating system fault, finish, then start."""
    if not isinstance(estate.get("items"), list):
        raise ValueError("no items list: the board was not read, so nothing is known")
    for source in ("live_faults", "repeats"):
        if not isinstance(estate.get(source), list):
            raise ValueError(f"no {source} list: that source was not read, so the order cannot be trusted")
    ids = [i.get("id") for i in estate["items"]]
    if not all(_text(x) for x in ids) or len(set(ids)) != len(ids):
        raise ValueError("every item needs its own id")
    if not all(_text(f.get("id")) for f in estate["live_faults"]) or not all(_text(r.get("kind")) for r in estate["repeats"]):
        raise ValueError("every live fault needs an id and every repeat needs a kind")
    if any(x.get("needs") not in (None, "merge", "accept") + NEEDS for x in estate["items"] + estate["live_faults"]):
        raise ValueError(f"needs must be one of: {', '.join(NEEDS)}")
    limit = estate.get("wip_limit", WIP_LIMIT)
    if type(limit) is not int or limit < 0:
        raise ValueError("wip_limit must be a whole number, 0 or more")
    me, do, ask, parked, waiting, elsewhere = estate.get("me"), [], [], [], [], []
    faults, cards = estate["live_faults"], {i["id"]: i for i in estate["items"]}
    joined: dict = {}
    for f in faults:                                    # reports of one fault are one fault, with every limit and every try
        card = cards.get(f.get("id"), {})
        one = joined.setdefault(f.get("id"), {"id": f.get("id"), "why": [], "needs": {_owed(card)} - {None}, "attempts": [t for t in card.get("attempts") or [] if t.get("fault") and t["fault"] == f.get("what")],
                                              "holder": card.get("claimed_by")})
        one["why"].append(str(f.get("what")))
        one["needs"] |= {f.get("needs")} - {None}
        one["attempts"] += f.get("attempts") or []
        one["holder"] = one["holder"] or f.get("claimed_by")
    for f in joined.values():
        why = "; ".join(f["why"])
        if _text(f["holder"]) and f["holder"] != me:
            elsewhere.append({"id": f["id"], "why": f"live fault, claimed by {f['holder']}: ask them now"})
        else:
            if approach(f) == "park":
                parked.append({"id": f["id"], "why": f"STILL BROKEN LIVE, three approaches failed: {why}. Tell Phill now"})
            else:
                do.append((0, 0, {"do": "prepare-live-fix" if f["needs"] else "fix-live", "id": f["id"], "why": why}))
            ask += [{"decide": n, "id": f["id"], "why": f"live fault: {why}"} for n in sorted(f["needs"])]
    repeats = [r for r in estate["repeats"] if type(r.get("count")) is int and r["count"] >= REPEAT_LIMIT]
    for r in repeats:
        if approach(r) == "park":
            parked.append({"id": r.get("kind"), "why": "three approaches failed; needs a new idea, not another try"})
    repeats = [r for r in repeats if approach(r) != "park"]
    if repeats:
        w = max(repeats, key=lambda r: r["count"])
        do.append((2, 0, {"do": "fix-the-system", "id": w.get("kind"), "approach": approach(w),
                          "why": f"{w['count']} repeats this week" + ("; its lesson says fixed" if w.get("claimed_fixed") else "")}))
    active = 0
    for item in estate["items"]:
        s = stage(item)
        if s["done"]:
            continue
        name, why = s["next"], "; ".join(s["missing"])
        begun = _sha(item.get("head"))
        merged = STAGES.index(name) > STAGES.index("released")
        if item["id"] in [f.get("id") for f in faults]:
            continue                                    # already placed as a live fault
        elif _text(item.get("claimed_by")) and item["claimed_by"] != me:
            elsewhere.append({"id": item["id"], "why": f"claimed by {item['claimed_by']}"})
            active += bool(begun and not merged and approach(item, name) != "park")
        elif _owed(item) is not None:
            ask.append({"decide": _owed(item), "id": item["id"], "why": why})
        elif name == "accepted":
            ask.append({"decide": "accept", "id": item["id"], "why": "live and proven; only you can call it done"})
        elif name == "released" and item.get("merge") and approach(item, name) != "park":
            do.append((1, 0, {"do": "check-merge", "id": item["id"], "why": f"{why}: read it again with captain.py release"}))
        elif name == "released" and not item.get("merge"):
            ask.append({"decide": "merge", "id": item["id"], "why": "every proof is on this exact commit"})
        elif name == "planned" and not _plan_gaps(item):
            ask.append({"decide": "go", "id": item["id"], "why": "the plan is written; it needs your yes"})
        elif approach(item, name) == "park":
            parked.append({"id": item["id"], "why": f"three approaches failed at {name}: {why}"})
        else:
            move = {"do": name, "id": item["id"], "why": why, "approach": approach(item, name)}
            if name == "live":
                do.append((1, 0, move))
            elif begun:
                active += 1
                do.append((3, -STAGES.index(name), move))
            else:
                waiting.append((4, -STAGES.index(name), move))
    waiting.sort(key=lambda m: m[:2])
    room = max(0, limit - active)
    do = sorted(do + waiting[:room], key=lambda m: m[:2])
    return {"do": [m for _, _, m in do], "ask": ask, "parked": parked, "elsewhere": elsewhere,
            "held": [{"id": m["id"], "why": f"{active} in progress, limit {limit}"} for _, _, m in waiting[room:]],
            "in_progress": active, "limit": limit}


# ---- read-only GitHub facts

def _gh(path: str):
    run = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=90)
    if run.returncode:
        raise RuntimeError((run.stderr or run.stdout).strip()[:200])
    return json.loads(run.stdout)


def _pages(path: str, key: str | None = None, stop=lambda row: False):
    rows = []
    for page in range(1, 21):
        got = _gh(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        batch = got[key] if key else got
        rows += batch
        if len(batch) < 100 or stop(batch[-1]):
            return rows
    raise RuntimeError("more than 2,000 rows: the count would be wrong")


def release(repo: str, number: str, live_sha: str) -> dict:
    """What merged, from GitHub; and whether the live commit has it. Nothing here is typed by an agent."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not number.isdigit() or not _sha(live_sha):
        raise ValueError("need OWNER/REPO, a pull request number and the full live commit")
    pr = _gh(f"repos/{repo}/pulls/{number}")
    if not pr.get("merged"):
        return {"merge": None, "live": None, "why": "not merged"}
    merge = pr["merge_commit_sha"]
    status = _gh(f"repos/{repo}/compare/{merge}...{live_sha}")["status"]
    files = {n for f in _pages(f"repos/{repo}/pulls/{number}/files") for n in (f["filename"], f.get("previous_filename")) if n}
    return {"merge": {"sha": merge, "head": pr["head"]["sha"], "changed": sorted(files)},
            "live": {"sha": live_sha, "contains": merge if status in ("ahead", "identical") else None}, "why": f"live is {status} of the merge"}


RECEIPT_CHECKS = {"receipt", "nexus/release-receipt"}
DATABASE_CHECKS = {"Migration applied on production"}
RED = {"failure", "timed_out", "startup_failure", "action_required", "stale", "error"}


def pr_bucket(pr: dict, runs: list, statuses: list) -> str:
    """One phrase for where a pull request is stuck. Not knowing is its own answer."""
    if pr.get("mergeable") is False:
        return "conflict"
    seen: dict[str, set] = {}
    for r in runs:
        seen.setdefault(r.get("name"), set()).add(r.get("conclusion") if r.get("status") == "completed" else "running")
    for s in statuses:
        seen.setdefault(s.get("context"), set()).add("running" if s.get("state") == "pending" else s.get("state"))
    red = {n for n, got in seen.items() if got & RED}
    if red - RECEIPT_CHECKS - DATABASE_CHECKS:
        return "checks red"
    if pr.get("mergeable") is not True:
        return "unknown"
    if any("running" in got for got in seen.values()):
        return "checks running"
    work = {n: got for n, got in seen.items() if n not in RECEIPT_CHECKS | DATABASE_CHECKS}
    if any("cancelled" in got and "success" not in got for got in work.values()):
        return "checks incomplete"
    if not any(r.get("conclusion") == "success" and r.get("name") in work for r in runs):
        return "no checks ran"
    stamps = [got for n, got in seen.items() if n in RECEIPT_CHECKS]
    if not any("success" in got for got in stamps):
        return "no review receipt"
    if any(got != {"success"} for got in stamps):
        return "receipt disputed"
    database = [got for n, got in seen.items() if n in DATABASE_CHECKS]
    return "needs the database step" if any(got != {"success"} for got in database) else "receipted, confirm with pr_merge_ready"


def _fine(lines: list[str]) -> bool:
    return all(x.endswith((" pass", "errors 0")) or x.startswith("captain-site") for x in lines)


def _git(*args) -> list[str]:
    run = subprocess.run(["git", *args], capture_output=True, text=True, timeout=60)
    if run.returncode:
        raise ValueError(f"cannot read the checkout: git {args[0]} failed")
    return [x for x in run.stdout.split("\0") if x]


def _strays(item: dict) -> list[str]:
    """Files here that are in no commit, so a check could pass because of them. The card and its evidence do not count."""
    root, out = Path(_git("rev-parse", "--show-toplevel")[0].rstrip("\n")), []
    for name in _git("ls-files", "--others", "--exclude-standard", "-z", "--full-name", ":/"):
        f = root / name
        ours = f.parent.resolve() == BASE.resolve() and (f.name == _latest(item) or OWN_LOG.fullmatch(f.name) is not None)
        if not ours and f.suffix == ".json" and f.parent.resolve() == BASE.resolve():
            try:
                ours = json.loads(f.read_bytes()) == item
            except (OSError, ValueError):
                pass
        if not ours:
            out.append(name)
    return out


def _edited(commit: str) -> list[str]:
    """Tracked files that differ from the commit, staged or not."""
    return _git("diff", "--name-only", "--no-renames", "-z", commit)


def _checkout(item: dict, name: str, commit: str) -> list[str]:
    """Refuse code that is not the commit. For tests-without: the commit with some of its own files put back as they were."""
    if _git("rev-parse", "HEAD")[0].strip() != commit:
        raise ValueError("the checked-out code is not exactly that commit")
    strays = _strays(item)
    if strays:
        raise ValueError(f"files here are in no commit, so the proof would not be about that commit: {', '.join(strays[:5])}")
    changed = _git("diff", "--name-only", "--no-renames", "-z", f"origin/main...{commit}")
    told, undone = [_changed_line(changed)], _edited(commit)
    if name != "tests-without":
        if undone:
            raise ValueError("the checked-out code is not exactly that commit")
        return told
    before = _git("merge-base", "origin/main", commit)[0].strip()
    if not undone or set(undone) - set(changed) or set(undone) & set(_edited(before)):
        raise ValueError("put back one or more of the files the commit changes, exactly as they were before it, and edit nothing else")
    return told + ["captain-undone " + json.dumps(sorted(undone))]


def prove(item: dict, name: str, commit: str, times: int, command: list[str]) -> dict:
    """Run a check TIMES in a row. It passes only if every run exits 0 and every run shows the same checks, all passing.
    tests-without is the other way round: the change is taken out, and the tests must fail."""
    if name not in PROOFS or not _sha(commit) or type(times) is not int or not 1 <= times <= 10 or not command:
        raise ValueError("need a proof name, the full commit, 1 to 10 times, and a command after --")
    changed = [] if name == "live" else _checkout(item, name, commit)
    undone = [] if name == "live" else _edited(commit)
    out, codes, shown, before = "", [], [], []
    for _ in range(times):
        try:
            run = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=RUN_LIMIT)
        except subprocess.TimeoutExpired as exc:            # a run that never finished is a failure, and it replaces any older pass
            run = subprocess.CompletedProcess(command, 124, exc.stdout or b"")
        before += [x for x in out.splitlines() if not x.startswith("captain-")]      # what earlier runs said stays in the log
        out = run.stdout.decode("utf-8", "replace")
        codes.append(run.returncode)
        shown.append([x for x in out.splitlines() if x.startswith(("captain-check", "captain-new-errors", "captain-site"))])
        if run.returncode or shown[-1] != shown[0] or not _fine(shown[-1]):
            break
    good = codes == [0] * times and all(x == shown[0] and _fine(x) for x in shown)
    if name == "tests-without":
        good = len(codes) == 1 and 0 < codes[0] < 124       # a crash, a time-out or a missing command is not a failing test
    if name != "live" and (_git("rev-parse", "HEAD")[0].strip() != commit or _edited(commit) != undone):
        good, changed = False, [*changed, "captain-checkout the run changed the code it was checking"]
    kept = [x for x in out.splitlines() if not x.startswith(("captain-evidence", "captain-verdict", "captain-plan", "captain-runs", "captain-command", "captain-exit", "captain-changed", "captain-undone", "captain-checkout"))]
    log = "\n".join([f"captain-evidence {item['id']} {name} {commit}", f"captain-plan {go_stamp(item)}", f"captain-command {json.dumps(command)}", f"captain-exit-codes {codes}", f"captain-runs {len(codes)}", *changed, *before, *kept,
                     f"captain-verdict {'pass' if good else 'fail'}", ""]).encode()
    path = f"{_file_id(item)}-{name}-{hashlib.sha256(log).hexdigest()[:8]}.log"
    (BASE / path).write_bytes(log)
    index = BASE / _latest(item)
    known = json.loads(index.read_text()) if index.exists() else {}
    index.write_text(json.dumps({**known, f"{name} {commit}": hashlib.sha256(log).hexdigest()}, indent=1))
    kept_as = {"path": path, "sha256": hashlib.sha256(log).hexdigest()}
    checks, runs = {"simulation": (_lines(item.get("acceptance")), JOURNEY_RUNS), "live": (_lines(item.get("live_check")), 1)}.get(name, ((), 1))
    # the same reading the stage will make, so this never says passed where the stage says no
    return {"passed": good and not evidence({"evidence": kept_as}, commit, item, name, checks, runs), "evidence": kept_as}


def board(repos: list[str], days: int = 14) -> dict:
    now, out = dt.datetime.now(dt.timezone.utc), {}
    since = now - dt.timedelta(days=days)

    def when(s):
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    for repo in repos:
        buckets: dict[str, list] = {}
        for row in _pages(f"repos/{repo}/pulls?state=open"):
            pr = _gh(f"repos/{repo}/pulls/{row['number']}")
            sha = pr["head"]["sha"]
            word = pr_bucket(pr, _pages(f"repos/{repo}/commits/{sha}/check-runs", "check_runs"),
                             _pages(f"repos/{repo}/commits/{sha}/status", "statuses"))
            if word.startswith(("receipted", "needs the database")) and _gh(f"repos/{repo}/pulls/{row['number']}")["head"]["sha"] != sha:
                word = "unknown"
            buckets.setdefault(word, []).append(row["number"])
        shut = _pages(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc", stop=lambda r: when(r["updated_at"]) < since)
        out[repo] = {"open": sum(map(len, buckets.values())), "buckets": buckets,
                     f"merged in {days} days": sum(1 for r in shut if r["merged_at"] and when(r["merged_at"]) >= since),
                     "proven live": "UNKNOWN: GitHub cannot show this; read the cards"}
    return out


# ---- selftest

H, M, L = "a" * 40, "b" * 40, "c" * 40
FILES: dict[str, bytes] = {}


def _ev(i: dict, name: str, commit: str, extra: str = "", verdict: str = "pass", checks: tuple | None = None, errors: int = 0, runs: int = 3, site: str = "", changed: list | None = None, command: str = "test") -> dict:
    plan = _lines(i.get({"simulation": "acceptance", "live": "live_check"}.get(name, "")))
    checks = ("pass",) * len(plan) if checks is None else checks
    told = f"captain-runs {runs}\n" + "".join(f"captain-check {check_id(p)} {c}\n" for p, c in zip(plan, checks))
    if name.startswith("tests"):
        told += f'captain-command ["{command}"]\n'
    if name == "tests":
        told += _changed_line(_lines(i.get("changed")) if changed is None else changed) + "\n"
    if name.endswith("review"):
        told += "VERDICT: PASS\n"
    if name == "live":
        told += f"captain-new-errors {errors}\ncaptain-site {site or i.get('site')} {commit}\n"
    path = f"{i['id']}-{name}-{commit[:4]}-{_print(told, extra, verdict, go_stamp(i))}.log"
    FILES[path] = f"captain-evidence {i['id']} {name} {commit}\ncaptain-plan {go_stamp(i)}\n{extra}\n{told}captain-verdict {verdict}\n".encode()
    known = json.loads(FILES.get(_latest(i), b"{}"))
    FILES[_latest(i)] = json.dumps({**known, f"{name} {commit}": hashlib.sha256(FILES[path]).hexdigest()}).encode()
    return {"path": path, "sha256": hashlib.sha256(FILES[path]).hexdigest()}


def full_item(item_id: str = "X-1") -> dict:
    i = {"id": item_id, "idea": "i", "who": "w", "result": "r", "acceptance": ["a", "b"], "live_check": ["open it"], "touches": ["app"],
         "site": "https://example.com", "head": H, "changed": ["app/page.tsx"], "builder_family": "anthropic"}

    def on(name):
        return {"sha": H, "passed": True, "evidence": _ev(i, name, H)}
    i |= {"tests": on("tests"), "tests_without": on("tests-without"), "simulation": {**on("simulation"), "target": "product"},
          "review": {**on("review"), "family": "openai"}, "second_review": {**on("second-review"), "family": "google"},
          "merge": {"sha": M, "head": H, "changed": ["app/page.tsx"]}, "live": {"sha": L, "contains": M, "evidence": _ev(i, "live", L)}}
    i["go"] = {"by": "founder", "answer": "yes", "words": "build it", "source": "chat", "for": go_stamp(i)}
    i["accepted"] = {"by": "founder", "answer": "yes", "words": "done", "source": "grill", "for": accept_stamp(i)}
    return i


ADVICE = {name: _ev(full_item(), name, H, '"advice_only": true ') for name in ("tests", "review", "second-review")}


def _faulty(r: random.Random, n: int) -> tuple[dict, bool]:
    """A good item with zero or more known faults put in. Whether it should be done is known by construction."""
    i, hurt = full_item(f"R-{n}"), 0
    for _ in range(r.choice([0, 1, 1, 2, 4])):
        hurt += 1
        r.choice(FAULTS)(i, r)
    if hurt and r.random() < 0.5 and _part(i, "accepted").get("answer") == "yes":
        i["accepted"]["for"] = accept_stamp(i)      # he said yes to a bad release: the other checks must still hold
    if r.random() < 0.2:
        r.choice(HARMLESS)(i, r)                    # odd, but no proof is missing
    if r.random() < 0.3:
        i["attempts"] = [{"stage": r.choice(STAGES), "approach": r.choice("abcd")} for _ in range(r.randint(1, 6))]
    if r.random() < 0.15:
        i["claimed_by"] = r.choice(["me", "other"])
    return i, hurt == 0


HARMLESS = (lambda i, r: i.get("needs") or i.update(needs=r.choice(["merge", "accept"])), lambda i, r: i.update(kind="words"))


def _set(part, key, *values):
    def fault(i, r):
        if isinstance(i.get(part), dict):
            i[part][key] = r.choice(values)
    return fault


def _relog(name, commit, **how):
    """The card still claims a pass; the log it points at says otherwise."""
    def fault(i, r):
        if isinstance(i.get(name.replace("-", "_")), dict):
            i[name.replace("-", "_")]["evidence"] = _ev(i, name, commit, **how)
    return fault


def _rerun(name, commit):
    """The check was run again and failed; the card still points at the older pass."""
    def fault(i, r):
        if isinstance(i.get(name), dict):
            _ev(i, name, commit, verdict="fail")
    return fault


def _borrowed(name, commit):
    """Evidence about another commit, filed as if it were this one's."""
    def fault(i, r):
        if isinstance(i.get(name), dict):
            i[name]["evidence"] = _ev(i, name, "d" * 40)
            FILES[_latest(i)] = json.dumps({**json.loads(FILES[_latest(i)]), f"{name} {commit}": i[name]["evidence"]["sha256"]}).encode()
    return fault


def _older(name, commit):
    """Evidence made before the plan changed, with everything else on the card brought up to date."""
    def fault(i, r):
        if isinstance(i.get(name), dict):
            i[name]["evidence"] = _ev({**i, "live_check": ["an easier step"]}, name, commit)
    return fault


def _files(i, path):
    i["changed"] = [path]
    if isinstance(i.get("merge"), dict):
        i["merge"]["changed"] = [path]              # GitHub and the test log agree, so only the rule under test can object
    if isinstance(i.get("tests"), dict):
        i["tests"]["evidence"] = _ev(i, "tests", H)


def _drop(key):
    return lambda i, r: i.pop(key, None)


FAULTS = [_drop(k) for k in ("idea", "who", "acceptance", "live_check", "touches", "go", "head", "changed", "builder_family", "tests", "tests_without",
                             "simulation", "review", "second_review", "merge", "live", "accepted")] + [
    lambda i, r: i.update(head="d" * 40), lambda i, r: i.update(acceptance=["easier"]), lambda i, r: _files(i, "billing/pay.ts"),
    lambda i, r: (_files(i, "app/page.mdx"), i.pop("simulation", None)),
    *[lambda i, r: i.update(needs=r.choice(NEEDS))] * 6,      # weighted: it also drives the live-fault rules
    lambda i, r: (i.update(kind="words"), i.pop("simulation", None)),
    _set("go", "answer", "no", "later", True), _set("go", "by", "claude"), _set("accepted", "answer", "no", None), _set("accepted", "by", "agent"),
    _set("tests", "passed", "true", 1, None), _set("tests_without", "passed", False, "yes"), _relog("tests-without", H, verdict="fail"), _relog("tests-without", H, command="false"),
    lambda i, r: (i.pop("tests_without", None), isinstance(i.get("tests"), dict) and i["tests"].update(seen_failing=True)),
    lambda i, r: (i.update(high_risk=False), i.pop("second_review", None)), _set("tests", "evidence", None, {"path": "gone", "sha256": "0"}),
    _rerun("simulation", H), _rerun("live", L), _relog("tests", H, changed=["app/other.tsx"]), _borrowed("tests", H), _set("tests", "evidence", ADVICE["review"]),
    _relog("review", H, extra='"advice_only": true '), _older("simulation", H), _older("live", L), _relog("live", L, errors=2), _relog("live", L, site="https://preview.example.com"), _set("merge", "changed", ["app/other.tsx"], None),
    _set("accepted", "words", "Rejected", "do not ship it", "I can't accept this", "maybe later", "Is this done?", "Do you approve this", "Yes, if checkout works"), lambda i, r: i.update(who="someone else"), lambda i, r: i.update(second_review=i.get("review")),
    _set("simulation", "target", "toy", None), _relog("simulation", H, checks=("pass",)), _relog("simulation", H, checks=("pass", "fail")), _relog("tests", H, verdict="fail"), _relog("simulation", H, runs=1), _relog("review", H, extra="VERDICT: FAIL"),
    _set("review", "family", "Anthropic", ""), _set("second_review", "passed", False), _set("merge", "head", "d" * 40),
    _set("live", "contains", "d" * 40, None), _relog("live", L, checks=("checkout returned 500",)), _relog("live", L, checks=())]


def _rank(move: dict, items: dict) -> int:
    """Where a move belongs, worked out separately from next_moves."""
    if move["do"] in ("fix-live", "prepare-live-fix"):
        return 0
    if move["do"] in ("live", "check-merge"):
        return 1
    if move["do"] == "fix-the-system":
        return 2
    return 3 if _sha(items[move["id"]].get("head")) else 4


def audit(estates: int, seed: int = 20261225) -> list[str]:
    """Every broken rule found over random estates. Empty means none found, over the number run."""
    global READ
    keep, READ = READ, lambda p: FILES[p]
    r, bad, good_seen, bad_seen, kinds = random.Random(seed), [], 0, 0, set()
    try:
        for n in range(estates):
            made = [_faulty(r, k) for k in range(r.randint(0, 9))]
            items = {i["id"]: i for i, _ in made}
            for i, should in made:
                good_seen, bad_seen = good_seen + should, bad_seen + (not should)
                if stage(i)["done"] != should:
                    bad.append(f"{n}: done={not should}, should be {should}")
            faults = [{"id": r.choice(["L", "R-0"]), "what": "down", "needs": r.choice([None, "production-data"])}] if r.random() < 0.2 else []
            mine = {f["id"]: f["needs"] or _owed(items.get(f["id"], {})) for f in faults}
            repeats = [{"kind": f"k{k}", "count": r.randint(0, 9), "attempts": [{"approach": a} for a in "xyz"[:r.randint(0, 3)]]} for k in range(r.randint(0, 3))]
            plan = next_moves({"items": list(items.values()), "wip_limit": r.randint(1, 4), "me": "me", "live_faults": faults, "repeats": repeats})
            ranks = [_rank(m, items) for m in plan["do"]]
            kinds |= set(ranks)
            if ranks != sorted(ranks):
                bad.append(f"{n}: wrong order {ranks}")
            for group in (3, 4):
                steps = [STAGES.index(m["do"]) for m, rank in zip(plan["do"], ranks) if rank == group]
                if steps != sorted(steps, reverse=True):
                    bad.append(f"{n}: work closer to finished did not come first")
            early = [a for a in plan["ask"] if a["decide"] in ("merge", "accept") and stage(items.get(a["id"], {}))["next"] != {"merge": "released", "accept": "accepted"}[a["decide"]]]
            if early:
                bad.append(f"{n}: asked for a merge or acceptance before the proof was there")
            if any(m["do"] in ("released", "accepted") or m["do"] in FOUNDER_ONLY for m in plan["do"]):
                bad.append(f"{n}: Captain gave itself a founder decision")
            if any(m["do"] == "fix-live" and mine[m["id"]] for m in plan["do"]):
                bad.append(f"{n}: Captain would make a founder-only live repair")
            if any(items.get(m["id"], {}).get("claimed_by") == "other" for m in plan["do"]):
                bad.append(f"{n}: took work another owner holds")
            if ranks.count(4) > max(0, plan["limit"] - plan["in_progress"]):
                bad.append(f"{n}: started new work over the limit")
            if ranks.count(2) > 1:
                bad.append(f"{n}: more than one system fix at once")
            placed = [m["id"] for m in plan["do"] + plan["parked"] + plan["elsewhere"] + plan["held"] + plan["ask"] if m["id"] in items and m["id"] not in mine]
            if sorted(placed) != sorted(k for k, i in items.items() if k not in mine and not stage(i)["done"]) \
                    or any(k not in [m["id"] for m in plan["do"] + plan["elsewhere"] + plan["parked"]] for k in mine):
                bad.append(f"{n}: an item was lost or placed twice")
    finally:
        READ = keep
    if estates >= 1000 and not (good_seen and bad_seen and kinds == {0, 1, 2, 3, 4}):
        bad.append("the random estates did not cover every case")
    return bad


def selftest(estates: int = 20000) -> int:
    bad = audit(estates)
    print(f"{estates} random estates: {len(bad)} broken rules")
    for line in bad[:5]:
        print("  " + line)
    g = globals()

    def lax(name, words):
        real = CHECKS[name]
        return lambda i: [m for m in real(i) if words not in m]
    planted = {
        "take a yes for an older plan": ("planned", lax("planned", "no founder GO")),
        "let files outside the plan through": ("built", lax("built", "outside the plan")),
        "take evidence about another commit": ("tested", lax("tested", "does not carry")),
        "take a pass that a later run overturned": ("simulated", lax("simulated", "a later run")),
        "take a file list the commit disagrees with": ("tested", lax("tested", "files on the card")),
        "take crew advice as a review": ("reviewed", lax("reviewed", "crew advice")),
        "take results from an older plan": ("simulated", lax("simulated", "older plan")),
        "take one reviewer twice": ("reviewed", lambda i: [m for m in _reviewed(i) if "second" not in m]),
        "take a test never seen failing": ("tested", lax("tested", "never seen failing")),
        "take another command's failure as the test failing": ("tested", lax("tested", "another command")),
        "let the card call code low risk": ("reviewed", lambda i: [m for m in _reviewed(i) if i.get("high_risk") is not False or "second" not in m]),
        "take a toy simulation": ("simulated", lax("simulated", "real product")),
        "skip simulation because someone said it is only words": ("simulated", (lambda real: lambda i: [] if i.get("kind") == "words" else real(i))(CHECKS["simulated"])),
        "take one lucky pass": ("simulated", lax("simulated", "in a row")),
        "take a review that says fail": ("reviewed", lax("reviewed", "own words")),
        "let the maker's own family review": ("reviewed", lax("reviewed", "different model")),
        "take a merge of another commit": ("released", lax("released", "reviewed commit")),
        "miss new errors on the live site": ("live", lax("live", "error log")),
        "take a preview site for the live one": ("live", lax("live", "real live site")),
        "take a file list GitHub disagrees with": ("released", lax("released", "GitHub says")),
        "take a failed live walk": ("live", lax("live", "the evidence")),
        "let an agent accept the work": ("accepted", lax("accepted", "founder has not")),
        "forget a decision still owed": ("accepted", lax("accepted", "still waiting")),
    }
    caught = 0
    for label, (name, broken) in planted.items():
        real, CHECKS[name] = CHECKS[name], broken
        found = bool(audit(1500))
        CHECKS[name] = real
        caught += found
        print(f"  planted fault, {label}: {'caught' if found else 'MISSED'}")
    real = g["next_moves"]
    schedulers = {
        "ignore the work limit": lambda e: real({**e, "wip_limit": 999}) | {"limit": e["wip_limit"]},
        "build before proving merged work": lambda e: (lambda p: p | {"do": p["do"][::-1]})(real(e)),
        "ignore another owner's claim": lambda e: real({**e, "items": [{k: v for k, v in i.items() if k != "claimed_by"} for i in e["items"]]}),
        "make a founder-only live repair": lambda e: real({**e, "live_faults": [{**f, "needs": None} for f in e["live_faults"]]}),
        "ask for a merge before the tests": lambda e: (lambda p: p | {"ask": p["ask"] + [{"decide": "merge", "id": i["id"]} for i in e["items"] if stage(i)["next"] == "tested"]})(real(e)),
        "start with the work furthest from finished": lambda e: (lambda p: p | {"do": sorted(p["do"], key=lambda m: (_rank(m, {i["id"]: i for i in e["items"]}), STAGES.index(m["do"]) if m["do"] in STAGES else 0))})(real(e)),
        "forget the limits on a faulty card": lambda e: real({**e, "items": [{**i, "needs": None} if i["id"] in [f["id"] for f in e["live_faults"]] else i for i in e["items"]]}),
        "lose held work": lambda e: real(e) | {"held": []},
    }
    for label, broken in schedulers.items():
        g["next_moves"] = broken
        found = bool(audit(1500))
        g["next_moves"] = real
        caught += found
        print(f"  planted fault, {label}: {'caught' if found else 'MISSED'}")
    ok = not bad and caught == len(planted) + len(schedulers)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    global BASE
    try:
        if argv == ["selftest"]:
            return selftest()
        if len(argv) >= 2 and argv[0] in ("stage", "next", "stamp", "prove", "checks"):
            BASE = Path(argv[1]).resolve().parent
            data = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("the file must hold one JSON object")
            if argv[0] == "stamp" and argv[2:] in (["go"], ["goal"], ["accept"]):
                if argv[2] == "goal" and not (_text(data.get("goal")) and _lines(_part(data, "go").get("scope"))):
                    raise ValueError("a yes for a goal needs the goal's name and go.scope, the parts of the product it covers")
                print({"go": go_stamp, "accept": accept_stamp, "goal": lambda d: goal_stamp(d["goal"], d["go"]["scope"])}[argv[2]](data))
                return 0
            if argv[0] == "checks" and len(argv) == 2:
                print(json.dumps({k: {check_id(x): x for x in _lines(data.get(k))} for k in ("acceptance", "live_check")}, indent=2))
                return 0
            if argv[0] == "prove" and len(argv) > 6 and argv[5] == "--":
                got = prove(data, argv[2], argv[3], int(argv[4]), argv[6:])
                print(json.dumps(got, indent=2))
                return 0 if got["passed"] else 1
            if len(argv) == 2 and argv[0] in ("stage", "next"):
                got = stage(data) if argv[0] == "stage" else next_moves(data)
                print(json.dumps(got, indent=2))
                return 0 if argv[0] == "next" or got["done"] else 1
        if len(argv) == 4 and argv[0] == "release":
            got = release(*argv[1:])
            print(json.dumps(got, indent=2))
            return 0 if got["merge"] and got["live"]["contains"] else 1
        if len(argv) >= 2 and argv[0] == "board":
            print(json.dumps(board(argv[1:]), indent=2))
            return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
        print(f"UNKNOWN: could not run ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
