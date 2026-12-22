"""estate-watch: daily decision card (DECISIONS.md). See estate_watch.py for the command line."""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

import ew_common as c
from ew_common import *  # noqa: F401,F403  constants and helpers shared by every report


# ---------------------------------------------------------------- decision card

def pr_waiting(owner: str = OWNER) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    rc, out, err = c.RUN(["gh", "search", "prs", "--owner", owner, "--state", "open",
                        "--draft=false", "--json", "number,repository,title,url", "--limit", "100"])
    if rc != 0:
        return [], "gh search prs: exit %s: %s" % (rc, why(err))
    found, unread = [], []
    try:
        listed = json.loads(out or "[]")
    except ValueError:
        return [], "gh search prs: output was not JSON"
    if not isinstance(listed, list):
        return [], "gh search prs: unexpected reply shape"
    for p in listed[:PR_CAP]:
        try:
            repo, number = p["repository"]["nameWithOwner"], int(p["number"])
        except SHAPE_ERRORS:
            unread.append("one unreadable search result")
            continue
        rc, o, _ = c.RUN(["gh", "pr", "view", str(number), "-R", repo, "--json",
                        "statusCheckRollup,isDraft,state,mergeable"])
        if rc != 0:
            unread.append("%s#%s" % (repo, number))
            continue
        try:
            v = json.loads(o or "{}")
            res = [(x.get("conclusion") or x.get("state") or "").upper()
                   for x in v.get("statusCheckRollup") or []]
        except SHAPE_ERRORS:
            unread.append("%s#%s" % (repo, number))
            continue
        if v.get("isDraft") or v.get("state") != "OPEN" or not res:
            continue
        if v.get("mergeable") != "MERGEABLE":
            continue
        if all(x in ("SUCCESS", "NEUTRAL", "SKIPPED") for x in res):
            found.append({"repo": repo, "number": number, "title": p.get("title"),
                          "url": link(repo, "pull", number), "mergeable": v.get("mergeable")})
    gaps = []
    if len(listed) > PR_CAP:
        gaps.append("only the first %d of %d open pull requests were read" % (PR_CAP, len(listed)))
    if unread:
        gaps.append("gh pr view failed for %s" % ", ".join(unread))
    return found, "; ".join(gaps) or None


Waiting = Tuple[List[Tuple[str, str]], List[str]]     # (where, words) per line, and what was not read


def queue_waiting(path: str = QUEUE_STATUS) -> Waiting:
    """The words are only matched against seeded items, never written to a report."""
    try:
        with open(path, errors="replace") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return [], []
    except OSError as e:
        return [], ["queue/STATUS.md (%s)" % e.__class__.__name__]
    out = []
    for ln in lines[-30:]:
        m = re.search(r"waiting on Phill:\s*([^|]+)", ln, re.I)
        if m and not re.match(r"(?:nothing|none)\b|$", m.group(1).strip(), re.I):
            out.append(("queue/STATUS.md", m.group(1).strip()))
    return out, []


def handoff_waiting(folder: str = OUT_DIR, days: int = 3) -> Waiting:
    """(file name, words) per line; see queue_waiting."""
    out, bad = [], []
    cutoff = c.NOW().timestamp() - days * 86400
    try:
        names = [n for n in os.listdir(folder) if n.startswith("handoff-") and n.endswith(".md")]
    except OSError as e:
        return [], ["handoff folder (%s)" % e.__class__.__name__]
    for n in sorted(names, reverse=True):
        p = os.path.join(folder, n)
        try:
            if os.path.getmtime(p) < cutoff:
                continue
            with open(p, errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            bad.append("%s (%s)" % (n, e.__class__.__name__))
            continue
        m = re.search(r"^#+\s*Waiting on Phill\s*$(.*?)(?=^#+\s|\Z)", text, re.M | re.S | re.I)
        if m:
            out += [(n, re.sub(r"^\s*(?:\d+\.|-)\s*", "", x).strip()) for x in m.group(1).splitlines()
                    if re.match(r"^\s*(?:\d+\.|-)\s+\S", x)]
    return out, bad


def resolved(item: Dict[str, Any], red: Dict[str, Any], kh: Dict[str, Any]) -> Optional[bool]:
    """True when the item's own condition shows it was answered. None when it cannot be read, or when
    the hand-written condition itself is malformed: the item then stays on the card and says so."""
    try:
        return _resolved(item, red, kh)
    except SHAPE_ERRORS:
        return None


def _resolved(item: Dict[str, Any], red: Dict[str, Any], kh: Dict[str, Any]) -> Optional[bool]:
    r = item.get("resolve") or {}
    t = r.get("type")
    if t == "pr_closed":
        rc, out, _ = c.RUN(["gh", "pr", "view", str(r["number"]), "-R", r["repo"], "--json", "state"])
        if rc != 0:
            return None
        try:
            return json.loads(out or "{}").get("state") in ("MERGED", "CLOSED")
        except ValueError:
            return None
    if t == "check_green":
        repo = next((x for x in red.get("repos", []) if x["repo"] == r["repo"]), None)
        if repo is None or repo.get("error"):
            return None
        if any(f["name"] == r["check"] for f in repo["failing"]):
            return False
        return None if repo.get("gaps") else True
    if t == "no_budget_blocks":
        if not red.get("repos"):
            return None
        if any(f["kind"] == "budget" for x in red["repos"] for f in x["failing"]):
            return False
        if any(x.get("error") or x.get("gaps") for x in red["repos"]):
            return None                    # an unread repository may still be budget-blocked
        return True
    if t == "keys_ok":
        rows = [x for x in kh.get("rows", []) if x["where"].startswith(r["repo"].split("/")[1] + " ")]
        if not rows:
            return None
        return all(x["state"] == "ok" for x in rows if x["key"] in r.get("keys", [x["key"]]))
    if t == "expires":
        return c.NOW() > parse_ts(r["at"])
    return False


def clean_seed(data: Any) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """The usable items of the hand-written seed file, and a line about the ones that are not."""
    if not isinstance(data, list):
        return [], "decisions-seed.json is not a list: seeded items not shown"
    good = [s for s in data if isinstance(s, dict) and isinstance(s.get("resolve", {}), dict)
            and all(isinstance(s.get(k), str) for k in ("id", "question", "recommendation", "evidence", "on_yes"))
            and isinstance(s.get("covers", []), list) and all(isinstance(x, str) for x in s.get("covers", []))]
    lost = len(data) - len(good)
    return good, "decisions-seed.json: %d malformed item%s not shown" % (lost, "" if lost == 1 else "s") if lost else None


def priority(item: Dict[str, Any]) -> int:
    try:
        return int(item.get("priority", 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def build_decisions(seed: List[Dict[str, Any]], red: Dict[str, Any], kh: Dict[str, Any],
                    prs: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    items, dropped = [], []
    for s in seed:
        state = resolved(s, red, kh)
        if state is True:
            dropped.append("%s (answered: %s)" % (s["id"], s.get("resolve", {}).get("type")))
            continue
        items.append(dict(s, unreadable=state is None))
    seeded_prs = {(str(r.get("repo")).lower(), str(r.get("number"))) for r in (i.get("resolve") or {} for i in items)}
    for p in prs:
        if (p["repo"].lower(), str(p["number"])) in seeded_prs:
            continue
        items.append({"id": "pr-%s-%s" % (p["repo"].split("/")[1], p["number"]),
                      "priority": 50,
                      "question": "Merge %s #%s, \"%s\"?" % (p["repo"].split("/")[1], p["number"],
                                                          cell(p["title"], 70)),
                      "recommendation": "Yes: every check on its head is green and it is not a draft.",
                      "evidence": p["url"], "on_yes": "You merge it; I watch main after the merge."})
    dead = [r for r in kh.get("rows", []) if r["state"] in ("dead", "missing")
            and str(r.get("who", "")).startswith("Phill")]
    covered = {str((i.get("resolve") or {}).get("repo")).split("/")[-1].lower() for i in items}
    for r in dead:
        repo = r["where"].split(" ")[0]
        if repo.lower() in covered:
            continue
        covered.add(repo.lower())
        n = sum(1 for x in dead if x["where"].split(" ")[0] == repo)
        items.append({"id": "keys-%s" % repo, "priority": 40,
                      "question": "Shall I hand you a ready-to-run command to enter the %d %s key%s "
                                  "for %s?" % (n, "dead or missing", "" if n == 1 else "s", repo),
                      "recommendation": "Yes: its scheduled checks cannot pass without them.",
                      "evidence": "~/session-handoffs/KEY-HEALTH.md",
                      "on_yes": "I prepare one masked-input command per key; you run it."})
    items.sort(key=lambda i: (-priority(i), i["id"]))
    if len(items) > MAX_DECISIONS:
        rest = items[MAX_DECISIONS:]
        dropped.append("%d more not shown (lowest priority): %s" % (
            len(rest), ", ".join(i["id"] for i in rest)))
    return items[:MAX_DECISIONS], dropped


def render_decisions(items, dropped, notes, sources_unavailable) -> str:
    out = ["# Decisions for Phill", "",
           "Generated %s AEST by estate-watch. At most %d, each one yes or no. Items drop off by "
           "themselves when the evidence shows they are answered." % (fmt_ts(c.NOW()), MAX_DECISIONS), ""]
    if not items:
        out += ["Nothing needs your decision today.", ""]
    for n, i in enumerate(items, 1):
        out += ["%d. %s" % (n, i["question"]),
                "   - Recommendation: %s" % i["recommendation"],
                "   - Evidence: %s" % i["evidence"],
                "   - On yes: %s" % i["on_yes"]]
        if i.get("unreadable"):
            out.append("   - Note: could not re-check whether this is already answered.")
        out.append("")
    if dropped:
        out += ["Not on the card: %s." % "; ".join(dropped), ""]
    if notes:
        out += ["## Also waiting on you in queue status and handoffs (open the file to read it)", ""]
        count = {}
        for where, _ in notes:
            count[where] = count.get(where, 0) + 1
        out += ["- ~/session-handoffs/%s: %d" % (cell(w, 80), n) for w, n in list(count.items())[:5]] + [""]
    if sources_unavailable:
        out += ["UNAVAILABLE sources: %s" % "; ".join(cell(x, 120) for x in sources_unavailable), ""]
    return "\n".join(out) + "\n"




def covered_note(note: str, seed: List[Dict[str, Any]]) -> bool:
    """A handoff or queue line that a seeded item already covers (seed 'covers' phrases)."""
    low = note.lower()
    return any(c.lower() in low for i in seed for c in i.get("covers", []))
