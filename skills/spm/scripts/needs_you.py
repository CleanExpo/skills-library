#!/usr/bin/env python3
"""List what needs Phill in one /spm workstream: the only asks the lead sends him.

    needs_you.py .claude/done/spm/<YYYY-MM-DD>-<slug>

Reads every tasks/TASK-<n>/task.json under the folder (references/workstreams.md). Prints one
line per task in `in_review`, or not finished and `waiting_on` Phill: id, title, the question,
the lead's one recommendation and a link. A line break inside any of those fields is refused, so
a task can never print over two lines. Everything is checked before anything is printed; one
unreadable, unknown or contradictory file stops the run with exit 2 and a reason on stderr, so a
folder it could not read never reads as "nothing needs you". Stdlib only.
"""
import json
import re
import sys
from pathlib import Path

STATUSES = ("todo", "in_progress", "in_review", "done", "canceled")
FINISHED = ("done", "canceled")
TASK_ID = re.compile(r"TASK-[1-9][0-9]*")
LINK_ORDER = ("pr", "linear", "branch")
# Every character str.splitlines() breaks on (UNI-3933): one of these in a field would print one
# task over two lines, or forge a second "TASK-n" line in the list.
LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85  ")


def text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def breaks_line(v) -> bool:
    return isinstance(v, str) and not LINE_BREAKS.isdisjoint(v)


def load(folder: Path):
    """Return (tasks, errors). Never raises for bad input."""
    tasks_dir = folder / "tasks"
    if not folder.is_dir():
        return [], [f"{folder}: spm folder not found"]
    if not tasks_dir.is_dir():
        return [], [f"{tasks_dir}: no tasks folder"]
    tasks, errors, seen = [], [], {}
    try:
        entries = sorted(tasks_dir.iterdir())
    except OSError as e:
        return [], [f"{tasks_dir}: tasks folder unreadable ({e})"]
    for d in entries:
        if d.name.startswith("."):
            continue
        if not d.is_dir() or not TASK_ID.fullmatch(d.name):
            errors.append(f"{d.name}: not a TASK-<n> folder")
            continue
        f = d / "task.json"
        if not f.is_file():
            errors.append(f"{d.name}: task.json missing")
            continue
        try:
            t = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            errors.append(f"{d.name}: task.json unreadable ({e})")
            continue
        if not isinstance(t, dict):
            errors.append(f"{d.name}: task.json is not a JSON object")
            continue
        tid = t.get("id")
        if not isinstance(tid, str) or not TASK_ID.fullmatch(tid):
            errors.append(f"{d.name}: missing or malformed id")
            continue
        if tid in seen:
            errors.append(f"{d.name}: duplicate id {tid} (also in {seen[tid]})")
            continue
        seen[tid] = d.name
        if tid != d.name:
            errors.append(f"{d.name}: folder name does not match id {tid}")
            continue
        problems = []
        if not text(t.get("title")):
            problems.append("missing title")
        status = t.get("status")
        if status not in STATUSES:
            problems.append(f"unknown status {status!r} (allowed: {', '.join(STATUSES)})")
        links = t.get("links", {})
        if not isinstance(links, dict):
            problems.append("links is not an object")
            links = {}
        waiting = t.get("waiting_on")
        if waiting is not None and not isinstance(waiting, str):
            problems.append("waiting_on is not text")
        for field, value in t.items():          # every field, printed or not
            if breaks_line(field) or breaks_line(value):
                problems.append(f"{field!r} holds a line break (each task must print as one line)")
        for k, v in links.items():
            if breaks_line(k) or breaks_line(v):
                problems.append(f"link {k!r} holds a line break (each task must print as one line)")
        on_phill = text(waiting).lower() == "phill"
        if on_phill and status in FINISHED:
            problems.append(f"waiting_on Phill but status is {status}")
        listed = status == "in_review" or (on_phill and status not in FINISHED)
        if listed:
            if not text(t.get("ask")):
                problems.append("an ask for Phill with no ask (the question)")
            if not text(t.get("recommendation")):
                problems.append("an ask for Phill with no recommendation")
            if not any(text(v) for v in links.values()):
                problems.append("an ask for Phill with no link")
        if problems:
            errors += [f"{tid}: {p}" for p in problems]
            continue
        tasks.append((int(tid.split("-")[1]), t, listed, links))
    return sorted(tasks, key=lambda x: x[0]), errors


def link_of(links: dict) -> str:
    keys = [k for k in LINK_ORDER if text(links.get(k))] + sorted(k for k in links if k not in LINK_ORDER and text(links.get(k)))
    return ", ".join(f"{k} {text(links[k])}" for k in keys)


def main(argv) -> int:
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    folder = Path(argv[0])
    if breaks_line(str(folder)):                 # the summary line prints it
        print("needs_you: REFUSED, the folder path holds a line break; this is not an empty list",
              file=sys.stderr)
        return 2
    tasks, errors = load(folder)
    if errors:
        print(f"needs_you: REFUSED, {len(errors)} problem(s); this is not an empty list:", file=sys.stderr)
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        return 2
    asks = [(t, links) for _, t, listed, links in tasks if listed]
    if not asks:
        print(f"Nothing needs you: {len(tasks)} tasks read in {folder}")
        return 0
    print(f"Needs you: {len(asks)} of {len(tasks)} tasks read in {folder}")
    for t, links in asks:
        print(f"{t['id']}  {text(t['title'])}: {text(t['ask'])} Recommend: {text(t['recommendation'])}. "
              f"Link: {link_of(links)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
