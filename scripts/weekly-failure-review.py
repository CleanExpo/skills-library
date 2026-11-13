#!/usr/bin/env python3
"""Weekly review of failure kinds: counts per kind, new kinds, and whether each fix held (UNI-3365).

    python3 scripts/weekly-failure-review.py                 # last 7 days against the 7 before
    python3 scripts/weekly-failure-review.py --check-lessons # structure check of rules/lessons.md
    python3 scripts/weekly-failure-review.py --json

Reads two things: the refusal record every blocking hook writes through hooks/lib/block_log.py
(~/.claude/logs/control-blocks.jsonl, or the file named by CONTROL_BLOCK_LOG), and the lessons
file rules/lessons.md. For each kind in the lessons file it prints refusals this week and last
week and a verdict:
  held      status fixed, no refusal this week
  NOT HELD  status fixed, but refusals this week: the fix did not hold, so change the design
  open: N   status partial or open, N refusals this week
  not measured by the refusal log   the kind is not a hook refusal (a rule, or Claude Code's own check)
Refusals that no entry claims are listed as NEW KINDS: write each into rules/lessons.md with its
fix and test, or say why not.

NAMED LIMIT: the log stores a rule id with pieces of the command cut out (<c>), so one rule can
appear under several spellings. Entries match by hook and a pattern; a spelling no pattern
catches shows up as a new kind. That errs toward showing a refusal, never hiding one.

Exit codes: 0 report printed; 1 the log could not be read (counts are UNKNOWN, not zero) or the
lessons check found a problem.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LESSONS = ROOT / "rules" / "lessons.md"
DEFAULT_LOG = Path.home() / ".claude" / "logs" / "control-blocks.jsonl"
STATUSES = {"fixed", "partial", "open", "rule-only"}
FIELDS = ("fix", "test", "status", "matches")
# Output allow-list (UNI-3365 review round 1): a record's free-text fields (rule, program, tool,
# session, digest, hook) can carry command-derived text, so none is ever printed. Output holds
# lessons ids and titles (repo file), these hook names, counts, and 16 hex characters of a digest.
KNOWN_HOOKS = frozenset({"pr_release_gate", "cloud_secrets_gate", "no_cd_in_bash", "context_ceiling",
                         "supabase_write_gate", "standards_claim_egress_gate", "phone_pretooluse_gate"})
OTHER_HOOK = "(other hook)"
HEX8 = re.compile(r"[0-9a-f]{16}")
HEADING = re.compile(r"^###\s+(\S+)\s+(.*)$")
FIELD = re.compile(r"^-\s+(fix|test|status|matches):\s*(.*)$")


def parse_lessons(text: str):
    """Returns (entries, problems). An entry: id, title, fix, test, status, matches (a list of
    (hook, regex) pairs, empty for `none`)."""
    entries, problems, cur = [], [], None
    for line in text.splitlines():
        m = HEADING.match(line)
        if m:
            cur = {"id": m.group(1), "title": m.group(2).strip(), "raw": {}}
            entries.append(cur)
            continue
        f = FIELD.match(line)
        if f and cur is not None:
            cur["raw"][f.group(1)] = f.group(2).strip()
    seen = set()
    for e in entries:
        if e["id"] in seen:
            problems.append(f"{e['id']}: duplicate id")
        seen.add(e["id"])
        for k in FIELDS:
            if not e["raw"].get(k):
                problems.append(f"{e['id']}: missing '{k}'")
        e["status"] = e["raw"].get("status", "")
        e["test"] = e["raw"].get("test", "")
        e["matches"] = []
        spec = e["raw"].get("matches", "none")
        if spec != "none":
            for part in spec.split(";"):
                hook, _, pat = part.strip().partition("::")
                e["matches"].append((hook.strip(), pat.strip()))
    if not entries:
        problems.append("no entries (### ID title)")
    return entries, problems


def check_entries(entries, root: Path):
    problems = []
    for e in entries:
        if e["status"] and e["status"] not in STATUSES:
            problems.append(f"{e['id']}: status '{e['status']}' is not one of {sorted(STATUSES)}")
        t = e["test"]
        if t and not t.startswith("none:") and not (root / t).is_file():
            problems.append(f"{e['id']}: test path does not exist: {t}")
        if t == "none:":
            problems.append(f"{e['id']}: 'none:' needs a reason")
        for hook, pat in e["matches"]:
            if not hook:
                problems.append(f"{e['id']}: a match needs a hook name before '::'")
            try:
                re.compile(pat)
            except re.error as exc:
                problems.append(f"{e['id']}: bad pattern '{pat}': {exc}")
    return problems


def matches(entry, record) -> bool:
    for hook, pat in entry["matches"]:
        if record.get("hook") == hook and re.search(pat, str(record.get("rule", ""))):
            return True
    return False


def parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def read_log(path: Path):
    """(records, unreadable line count). Raises OSError when the file cannot be read."""
    records, bad = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict):
            records.append(obj)
        else:
            bad += 1
    return records, bad


def report(records, entries, now, days: float = 7.0):
    this_from, last_from = now - dt.timedelta(days=days), now - dt.timedelta(days=2 * days)
    kinds = []
    for e in entries:
        measured = bool(e["matches"])
        this = last = 0
        for r in records:
            t = parse_ts(r.get("ts"))
            if t is None or not measured or not matches(e, r):
                continue
            if this_from < t <= now:
                this += 1
            elif last_from < t <= this_from:
                last += 1
        if not measured:
            verdict, this, last = "not measured by the refusal log", None, None
        elif e["status"] == "fixed":
            verdict = "NOT HELD" if this else "held"
        else:
            verdict = f"open: {this}"
        kinds.append({"id": e["id"], "title": e["title"], "status": e["status"],
                      "this": this, "last": last, "verdict": verdict})
    this_c, last_c, first_digest = Counter(), Counter(), {}
    for r in records:
        t = parse_ts(r.get("ts"))
        if t is None or any(matches(e, r) for e in entries):
            continue
        hook = str(r.get("hook", ""))
        key = (hook if hook in KNOWN_HOOKS else OTHER_HOOK, str(r.get("rule", ""))[:120])
        if this_from < t <= now:
            this_c[key] += 1
            first_digest.setdefault(key, HEX8.match(str(r.get("digest", ""))))
        elif last_from < t <= this_from:
            last_c[key] += 1
    new = [{"hook": h, "digest": first_digest[(h, rule)].group(0) if first_digest[(h, rule)] else "?",
            "this": n, "last": last_c.get((h, rule), 0)}
           for (h, rule), n in this_c.most_common()]
    return {"kinds": kinds, "new": new, "days": days}


def render(rep, now) -> str:
    out = [f"Weekly failure review, week ending {now.strftime('%d/%m/%Y')}", "",
           f"{'kind':<7}{'this week':>10}{'last week':>10}  verdict", "-" * 60]
    for k in rep["kinds"]:
        a = "-" if k["this"] is None else k["this"]
        b = "-" if k["last"] is None else k["last"]
        out.append(f"{k['id']:<7}{a:>10}{b:>10}  {k['verdict']}  ({k['title']})")
    out += ["", "NEW KINDS (refusals no lessons entry claims; add each to rules/lessons.md;",
            "find one by its example digest in the refusal record; rule text is never printed):"]
    if not rep["new"]:
        out.append("  none")
    for n in rep["new"]:
        flag = "first seen this week" if not n["last"] else f"also {n['last']} last week"
        out.append(f"  {n['this']:>3}  {n['hook']}  example {n['digest']}  ({flag})")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--lessons", default=str(DEFAULT_LESSONS))
    ap.add_argument("--log", help="refusal record (default: CONTROL_BLOCK_LOG or ~/.claude/logs/control-blocks.jsonl)")
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--now", help="ISO time to treat as now (tests)")
    ap.add_argument("--check-lessons", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        text = Path(a.lessons).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"UNKNOWN: cannot read the lessons file {a.lessons}: {exc}")
        return 1
    entries, problems = parse_lessons(text)
    problems += check_entries(entries, ROOT)
    if a.check_lessons:
        for p in problems:
            print("PROBLEM:", p)
        if not problems:
            print(f"lessons file OK: {len(entries)} entries")
        return 1 if problems else 0
    for p in problems:
        print("PROBLEM in lessons file:", p, file=sys.stderr)
    log = Path(a.log or os.environ.get("CONTROL_BLOCK_LOG") or DEFAULT_LOG)
    try:
        records, bad = read_log(log)
    except OSError as exc:
        print(f"UNKNOWN: cannot read the refusal record {log}: {exc}. The counts are unknown, not zero.")
        return 1
    now = parse_ts(a.now) if a.now else dt.datetime.now(dt.timezone.utc)
    rep = report(records, entries, now, a.days)
    if a.json:
        print(json.dumps(rep, indent=2))
        return 0
    print(render(rep, now))
    print(f"\nRead {len(records)} records from {log}; {bad} line(s) not readable and skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
