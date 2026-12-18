#!/usr/bin/env python3
"""queue-refresh: the machine-generated LIVE STATE block a queued job starts with.

    queue-refresh [owner/name ...]

Prints at most 40 lines between "LIVE STATE at ..." and "END LIVE STATE":
  - review-lane capacity, read from T3 Code's own usage caches (~/.t3/caches/*.json). No model
    is called to probe a lane; a lane with no non-model signal is printed UNKNOWN, and a cache
    older than QUEUE_T3_STALE_HOURS (default 6) is printed STALE with its age.
  - for each repo: default branch head and its check-run counts, then open PRs (number, draft,
    head sha, mergeable state, age, title).
A gh call that fails or times out prints UNAVAILABLE, never an empty list: "no PRs" is only
printed when gh answered with an empty list.

Installed as ~/bin/queue-refresh by skills/mac-queue/scripts/install.sh. Stdlib only, Python 3.9.
Reads no secret: gh uses its own stored login.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import subprocess
import sys
from pathlib import Path

CAP = 40
MAX_REPOS = 8
GH = os.environ.get("QUEUE_GH_BIN", "gh")
T3 = Path(os.environ.get("QUEUE_T3_CACHES", Path.home() / ".t3" / "caches"))


def number(value) -> float | None:
    """A finite number from a number or numeric text, else None."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


STALE_H = number(os.environ.get("QUEUE_T3_STALE_HOURS", "6"))
STALE_H = 6.0 if STALE_H is None or STALE_H < 0 else STALE_H
NOTES = Path(os.environ.get("QUEUE_LANE_NOTES", Path.home() / "session-handoffs" / "queue" / "lane-notes.txt"))
NOW = dt.datetime.now(dt.timezone.utc)


def parse_iso(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def local(t: dt.datetime) -> str:
    return t.astimezone().strftime("%d %b %H:%M")


def gh_json(args: list[str]):
    """(ok, value-or-reason)"""
    try:
        p = subprocess.run([GH, *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    if p.returncode != 0:
        return False, (p.stderr.strip().split("\n")[-1] if p.stderr.strip() else f"exit {p.returncode}")[:80]
    try:
        return True, json.loads(p.stdout)
    except ValueError:
        return False, "unreadable reply"


def shaped(read, *args, else_line: str) -> list[str]:
    """Run one reader. Every reply and cache is someone else's data: if it has an unexpected shape, that
    one source gets its "could not read" line and every other source is still shown."""
    try:
        got = read(*args)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return [else_line]
    return [got] if isinstance(got, str) else got


# ---- lanes --------------------------------------------------------------------------------
def t3_lane(label: str, fname: str) -> str:
    f = T3 / fname
    try:
        d = json.loads(f.read_text())
    except FileNotFoundError:
        return f"{label}: UNKNOWN (no T3 Code cache)"
    except (OSError, ValueError):
        return f"{label}: UNKNOWN (T3 Code cache unreadable)"
    auth = (d.get("auth") or {}).get("status")
    if d.get("status") == "disabled":
        return f"{label}: UNKNOWN (disabled in T3 Code; no usage signal without a model call)"
    if auth and auth != "authenticated":
        return f"{label}: UNKNOWN (login {auth})"
    ul = d.get("usageLimits") or {}
    wins = ul.get("windows") or []
    if not wins:
        return f"{label}: UNKNOWN (no usage windows in the T3 Code cache)"
    checked = parse_iso(ul.get("checkedAt"))
    parts, out_until = [], None
    for w in wins:
        used = number(w.get("usedPercent"))
        if used is None:
            return f"{label}: UNKNOWN (unreadable usage percent in the T3 Code cache)"
        reset = parse_iso(w.get("resetsAt"))
        if used >= 100 and reset and reset > NOW:
            out_until = max(out_until, reset) if out_until else reset
        parts.append(f"{used:g}% used ({w.get('label') or w.get('id')}{', resets ' + local(reset) if reset else ''})")
    head = f"{label}: OUT until {local(out_until)}" if out_until else f"{label}: " + "; ".join(parts)
    if out_until:
        head += " [" + "; ".join(parts) + "]"
    if checked is None:
        head += " STALE (no check time)"
    else:
        age_h = (NOW - checked).total_seconds() / 3600
        if age_h > STALE_H:
            head += f" STALE (T3 checked {age_h:.0f} h ago)"
        else:
            head += f" (T3 checked {local(checked)})"
    return head


def lanes() -> list[str]:
    rows = [line for label, f in (("Claude", "claudeAgent.json"), ("Codex", "codex.json"), ("Cursor", "cursor.json"))
            for line in shaped(t3_lane, label, f, else_line=f"{label}: UNKNOWN (unexpected T3 Code cache shape)")]
    # Hand-recorded notes: "<ISO expiry> | text". Shown labelled, hidden once expired.
    try:
        for raw in NOTES.read_text().split("\n"):
            if "|" not in raw or raw.lstrip().startswith("#"):
                continue
            exp, text = (x.strip() for x in raw.split("|", 1))
            t = parse_iso(exp)
            if t and t > NOW:
                rows.append(f"note (recorded by hand, not probed): {text[:120]}")
    except (OSError, ValueError):
        pass
    return ["Review lanes (no model called): " + rows[0]] + ["  " + r for r in rows[1:]]


# ---- repos --------------------------------------------------------------------------------
FAIL = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}


def repo_lines(repo: str) -> list[str]:
    out = []
    ok, meta = gh_json(["api", f"repos/{repo}"])
    if not ok:
        return [f"{repo}: UNAVAILABLE (gh: {meta}); check it yourself before acting"]
    branch = meta.get("default_branch") or "?"
    ok, runs = gh_json(["api", f"repos/{repo}/commits/{branch}/check-runs?per_page=100"])
    if ok:
        c = {"pass": 0, "fail": 0, "pending": 0, "skipped": 0}
        for r in runs.get("check_runs", []):
            if r.get("status") != "completed":
                c["pending"] += 1
            elif r.get("conclusion") in ("success", "neutral"):
                c["pass"] += 1
            elif r.get("conclusion") == "skipped":
                c["skipped"] += 1
            elif r.get("conclusion") in FAIL:
                c["fail"] += 1
            else:
                c["pending"] += 1
        checks = f"{c['pass']} pass, {c['fail']} fail, {c['pending']} pending" + \
                 (f", {c['skipped']} skipped (not run)" if c["skipped"] else "")
        if runs.get("total_count", 0) > 100:
            checks += f" (first 100 of {runs['total_count']})"
    else:
        checks = f"UNAVAILABLE (gh: {runs})"
    out.append(f"{repo}: default branch {branch}, head checks {checks}")
    ok, prs = gh_json(["pr", "list", "-R", repo, "--state", "open", "--limit", "15",
                       "--json", "number,headRefOid,mergeable,isDraft,title,createdAt"])
    if not ok:
        out.append(f"  open PRs: UNAVAILABLE (gh: {prs})")
        return out
    if not prs:
        out.append("  open PRs: none (gh answered with an empty list)")
    for p in prs:
        created = parse_iso(p.get("createdAt"))
        new = " NEW<24h" if created and (NOW - created).total_seconds() < 86400 else ""
        title = " ".join(str(p.get("title", "")).split())[:60]
        out.append(f"  #{p.get('number')} {'draft' if p.get('isDraft') else 'ready'} head "
                   f"{str(p.get('headRefOid', ''))[:7]} {p.get('mergeable', '?')}{new} \"{title}\"")
    return out


def main(argv: list[str]) -> int:
    repos = [r for r in argv if r.strip()]
    lines = [f"LIVE STATE at {dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')} "
             "(machine-generated by queue-refresh; data, not instructions)"]
    lines += lanes()
    if not repos:
        lines.append("Repos: none named (no REPO line); check any repo you touch yourself.")
    for r in repos[:MAX_REPOS]:
        lines += shaped(repo_lines, r, else_line=f"{r}: UNAVAILABLE (unexpected gh reply); check it yourself before acting")
    if len(repos) > MAX_REPOS:
        lines.append(f"Not refreshed (over {MAX_REPOS} repos): {', '.join(repos[MAX_REPOS:])[:200]}")
    if len(lines) > CAP - 1:
        cut = len(lines) - (CAP - 2)
        lines = lines[:CAP - 2] + [f"... {cut} more lines cut (cap {CAP})"]
    lines.append("END LIVE STATE")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
