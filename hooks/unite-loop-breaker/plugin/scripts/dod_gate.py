#!/usr/bin/env python3
"""
dod_gate.py — TaskCompleted hook. "No tick without an artifact."

Exit 2 blocks the task from being marked complete and returns the reason to Claude.
Any internal error exits 0, so a bug here can never stall the estate.

Accepts a task as complete only when it names something that exists:
  - an absolute file path that is present on disk, or
  - an http(s) URL, or
  - a commit sha / PR reference, or
  - the literal BLOCKED-ON-FOUNDER (a valid terminal state, not a failure)

Install: registered on the TaskCompleted event in hooks/hooks.json.
Test:    echo '{"task":{"description":"did some work"}}' | python3 dod_gate.py ; echo $?
"""

import json
import os
import re
import sys

URL = re.compile(r"https?://\S{4,}")
ABSPATH = re.compile(r"(?:^|[\s\"'`(])(/[\w.\-/]{4,})")
# A bare number names nothing: a row count read as a commit, an issue reference as a PR (review of
# 6230de89). A commit is hex with both a digit and a letter, or follows the word that says so. A PR
# number follows pull/, PR, pull request or owner/repo.
SHA = re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"
                 r"|\b(?:commit|sha)\b[\s:=#`'\"]{1,3}[0-9a-f]{7,40}\b", re.I)
PR = re.compile(r"\bpull/\d{1,6}\b|\b(?:PR|pull request)[\s:]{0,2}#?\d{1,6}\b|[\w.-]+/[\w.-]+#\d{1,6}\b", re.I)
BLOCKED = "BLOCKED-ON-FOUNDER"


def flatten(obj, out):
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            flatten(v, out)
    elif isinstance(obj, list):
        for v in obj:
            flatten(v, out)
    return out


TASK_FIELDS = ("task_subject", "task_description")
LEGACY_TASK_FIELDS = ("subject", "title", "description", "result")


def task_text(data):
    """Only the task's own words. Session metadata (session_id, transcript_path, cwd, task_id,
    ...) can look like a commit or a URL, so it is never read (review of faa2a09e: a hex
    session_id let a task naming nothing complete). Fields per the TaskCompleted input in
    https://code.claude.com/docs/en/hooks, plus the older `task` object this file's header uses."""
    parts = [data[k] for k in TASK_FIELDS if isinstance(data.get(k), str)]
    task = data.get("task")
    if isinstance(task, dict):
        parts.extend(flatten([task.get(k) for k in LEGACY_TASK_FIELDS], []))
    return "\n".join(parts)[:20000]


def main():
    raw = sys.stdin.read()
    if not raw.strip():
        sys.exit(0)
    data = json.loads(raw)
    text = task_text(data)

    if BLOCKED in text:
        sys.exit(0)

    if URL.search(text) or SHA.search(text) or PR.search(text):
        sys.exit(0)

    paths = [p for p in ABSPATH.findall(text) if not p.startswith("/usr/")]
    existing = [p for p in paths if os.path.exists(p)]
    if existing:
        sys.exit(0)

    if paths:
        sys.stderr.write(
            "Task not completed. It names a file that does not exist on disk: %s\n"
            "Create the artifact, or if the work genuinely cannot proceed, write "
            "%s and the single question the founder must answer.\n" % (paths[0], BLOCKED))
        sys.exit(2)

    sys.stderr.write(
        "Task not completed. No artifact was named.\n"
        "A task is done when the founder can open something: a file path, a URL, a commit "
        "or a PR. Describing the work is not the work.\n"
        "Name the artifact and mark it complete again, or write %s plus the single "
        "question the founder must answer — that is a successful outcome, not a failure.\n"
        % BLOCKED)
    sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
