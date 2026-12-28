#!/usr/bin/env python3
"""Find why finished work is not moving. Read-only: it reports, it never changes anything.

Each detector is a jam that really happened, turned into a check so it is found in minutes, not days.
A source that cannot be read is UNKNOWN, never "no jam".

Limit: MAIN IS RED looks at the newest 300 runs that a push to main started. Scheduled runs, and a workflow with no
finished run among those, are not covered.
"""
from __future__ import annotations
import argparse, collections, datetime as dt, json, re, subprocess, sys
from pathlib import Path

RECEIPT = "nexus/release-receipt"
NOT_RUN = re.compile(r"exited \d|not reviewed yet|login needs|could not run|timed? ?out|unavailable", re.I)
WAITING = re.compile(r"WAITING-ON-PHILL", re.I)
RED = {"failure", "timed_out", "startup_failure", "action_required"}
DECISIVE = RED | {"success"}        # a skipped, neutral or cancelled run proves nothing either way (as in estate-watch)


def passed_not_published(prs, ledger, repo):
    """An independent review passed this exact commit here, but GitHub was never told."""
    # The ledger is append-only: the last row for a commit is the one that counts.
    # A row about another repository never counts. Most rows name none: those are reported, and say so.
    last = {r["head_sha"]: r for r in ledger if r.get("head_sha") and str(r.get("repo") or repo).lower() == repo.lower()}
    out = []
    for p in prs:
        r = last.get(p["head"])
        if r and p["receipt"] != "success" and r.get("reviewer_agent") and str(r["reviewer_agent"]).lower() != str(r.get("primary_agent")).lower() \
                and r.get("receipt_signature") and r.get("ci_mirror_verdict") == "PASS" \
                and not any(str(v).upper() not in ("PASS", "SAME-TREE", "N/A") for k, v in r.items() if k.endswith("verdict")):
            unnamed = "" if r.get("repo") else " (matched by commit; the record does not name its repository)"
            out.append((f"#{p['number']}", f"passed by {r['reviewer_agent']}, not on GitHub{unnamed}", "run the gate's own publish, then its ready check"))
    return out


def never_reviewed(prs):
    """The reviewer crashed or could not sign in. That is not a failed review."""
    return [(f"#{p['number']}", p["receipt_text"][:70], "review it on a Mac whose login works")
            for p in prs if p["receipt"] != "success" and NOT_RUN.search(p["receipt_text"] or "")]


def one_click(prs):
    return [(f"#{p['number']}", "reviewed and green", "his click, or the safe-merge workflow")
            for p in prs if p["receipt"] == "success" and p["merge_state"] == "CLEAN" and not p["draft"]]


def passed_but_draft(prs):
    """Reviewed on this exact commit, then left as a draft where nobody can merge it."""
    return [(f"#{p['number']}", "reviewed, still a draft", "run the ready check, then hand it over")
            for p in prs if p["receipt"] == "success" and p["draft"]]


def red_main(runs):
    """Newest run of each workflow on main that proved anything. One red main stops every other pull request."""
    newest = {}
    for r in sorted(runs, key=lambda r: r["created"]):
        if r["conclusion"] in DECISIVE:
            newest[r.get("id", r["workflow"])] = r       # two workflows can share a name
    return [(r["workflow"], f"failing since at least {r['created'][:16]}", "fix main before anything else in this repo")
            for r in newest.values() if r["conclusion"] in RED]


def queue_dry(jobs, now):
    due = [j for j in jobs if j["not_before"] is None or j["not_before"] <= now]
    return [] if due else [("queue", f"{len(jobs)} jobs, none due", "feed it from the project goals")]


def answered_held(held, decisions):
    """Held for his answer, and the rulings file already names the job it came from or the job itself."""
    out = []
    for name, body in held:
        if not WAITING.search(name):
            continue
        ids = set(re.findall(r"\b\d\d-\d\d?[a-z]{0,2}\b(?=[\s,:)\-.]|$)", name + " " + body[:900]))
        hit = sorted(i for i in ids if re.search(rf"\b{re.escape(i)}\b", decisions))
        if hit:
            out.append((name, f"a ruling names {', '.join(hit)}", "read the ruling, then release it"))
    return out


def target(job):
    """24-recover-2912-resume2 and 23-recover-2912 are the same piece of work."""
    m = re.search(r"(?<!\d)(\d{4})(?!\d)", re.sub(r"20\d{6}", "", job))
    return m.group(1) if m else re.sub(r"(^\d+[a-z0-9]*-)|(-(resume|r)\d+$)", "", job)


def same_fault(lines, times=3):
    """Red three times on one piece of work: more tries will not help. Change the approach or the rule."""
    red, last = collections.Counter(), {}
    for line in sorted(lines, key=lambda l: l.split("|")[0].strip()):        # by time: the file is not always in order
        c = [x.strip() for x in line.split("|")]
        if len(c) >= 3 and re.match(r"\d{4}-\d\d-\d\d", c[0]) and re.match(r"(red|green)\b", c[2], re.I):
            t = target(c[1])
            if c[2].lower().startswith("green") and not re.search(r"challenge|answer|review", c[1]):
                red.pop(t, None)
            elif c[2].lower().startswith("red"):
                red[t] += 1; last[t] = c[0]
    return [(t, f"red {n} times, last {last[t]}", "stop retrying; change the approach") for t, n in red.most_common() if n >= times]


def gh(*args):
    return json.loads(subprocess.run(["gh", *args], capture_output=True, text=True, timeout=90, check=True).stdout or "null")


def read_prs(repo):
    rows = gh("pr", "list", "-R", repo, "--state", "open", "--limit", "500", "--json",
              "number,headRefOid,isDraft,mergeStateStatus")
    if len(rows) >= 500: raise RuntimeError("the list may be cut short")
    out = []
    for p in rows:
        got = gh("api", f"repos/{repo}/commits/{p['headRefOid']}/status?per_page=100")
        if got.get("total_count", 0) > len(got["statuses"]): raise RuntimeError("the list of statuses is cut short")
        s = next((x for x in got["statuses"] if x["context"] == RECEIPT), {})
        out.append(dict(number=p["number"], head=p["headRefOid"], draft=p["isDraft"], merge_state=p["mergeStateStatus"],
                        receipt=s.get("state", "none"), receipt_text=s.get("description") or ""))
    return out


def read_runs(repo):
    return [dict(id=r["workflowDatabaseId"], workflow=r["workflowName"], conclusion=r["conclusion"], created=r["createdAt"])
            for r in gh("run", "list", "-R", repo, "--branch", "main", "--event", "push", "--limit", "300",
                        "--json", "workflowDatabaseId,workflowName,conclusion,createdAt")]


def notes(folder):
    """A folder that is not there is unreadable, not empty."""
    return sorted(f for f in Path(folder).expanduser().iterdir() if f.suffix == ".md")


def read_jobs(folder):
    out = []
    for f in notes(folder):
        if re.fullmatch(r"[A-Z_-]+", f.stem):
            continue
        m = re.search(r"^NOT-BEFORE:\s*(\S+)", f.read_text(errors="replace"), re.M)     # the whole file, as the runner reads it
        try:
            when = dt.datetime.fromisoformat(re.sub("Z$", "+00:00", m.group(1))) if m else None
            when = when.astimezone() if when else None
        except ValueError:
            when = dt.datetime.max.replace(tzinfo=dt.timezone.utc)  # unreadable time: the runner holds it too
        out.append(dict(name=f.stem, not_before=when))
    return out


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("repos", nargs="*"); a.add_argument("--queue"); a.add_argument("--hold")
    a.add_argument("--decisions"); a.add_argument("--status"); a.add_argument("--ledger"); a.add_argument("--days", type=int, default=7)
    o = a.parse_args(argv)
    if not 0 <= o.days <= 3650: a.error("--days must be from 0 to 3650")
    empty = [k for k in ("queue", "hold", "decisions", "status", "ledger") if (v := getattr(o, k)) is not None and not v.strip()]
    if empty or not all(r.strip() for r in o.repos): a.error(f"empty value given for: {', '.join(empty) or 'a repository'}")
    if not (o.repos or o.queue or o.hold or o.status): a.error("name at least one source to look at")
    if bool(o.hold) != bool(o.decisions): a.error("--hold and --decisions go together")
    if o.ledger and not o.repos: a.error("--ledger needs a repository to compare it with")
    found, unknown = [], []

    def look(where, label, fn):
        try:
            found.extend((where, label, *row) for row in fn())
        except Exception as e:  # any unreadable source is said out loud
            unknown.append(f"{where}: {label} ({type(e).__name__})")

    def ledger():
        rows = []
        for line in Path(o.ledger).expanduser().read_text().splitlines():
            if line.strip(): rows.append(json.loads(line))      # one broken line may be the newest: then we do not know
        return rows
    for r in o.repos:
        try: prs = read_prs(r)
        except Exception as e:
            unknown.append(f"{r}: pull requests ({type(e).__name__})"); prs = None
        if prs is not None:
            if o.ledger: look(r, "PASSED, NOT PUBLISHED", lambda: passed_not_published(prs, ledger(), r))
            look(r, "ONE CLICK AWAY", lambda: one_click(prs))
            look(r, "PASSED, STILL A DRAFT", lambda: passed_but_draft(prs))
            look(r, "NEVER REVIEWED", lambda: never_reviewed(prs))
        look(r, "MAIN IS RED", lambda: red_main(read_runs(r)))
    if o.queue: look("queue", "RAN DRY", lambda: queue_dry(read_jobs(o.queue), dt.datetime.now().astimezone()))
    if o.hold:
        look("hold", "ANSWERED, STILL HELD", lambda: answered_held(
            [(f.name, f.read_text(errors="replace")) for f in notes(o.hold)], Path(o.decisions).read_text()))
    if o.status:
        since = (dt.datetime.now() - dt.timedelta(days=o.days)).strftime("%Y-%m-%d")
        look("jobs", "SAME FAULT AGAIN", lambda: same_fault([l for l in Path(o.status).read_text(errors="replace").splitlines() if l[:10] >= since]))
    for where, label, what, why, do in found:
        print(f"{label} | {where} | {what} | {why} | NEXT: {do}")
    for u in unknown:
        print(f"UNKNOWN | {u}")
    print(f"{len(found)} jams, {len(unknown)} sources unreadable")
    return 2 if unknown else 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
