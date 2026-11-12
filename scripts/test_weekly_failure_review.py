#!/usr/bin/env python3
"""Tests for weekly-failure-review.py (UNI-3365). Plain python3, fixture records only.

Never reads the real refusal log: every run names a fixture through CONTROL_BLOCK_LOG or an
argument, and HOME points at a scratch folder.
"""
import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "weekly-failure-review.py"
LESSONS = HERE.parent / "rules" / "lessons.md"
NOW = dt.datetime(2026, 11, 12, 12, 0, tzinfo=dt.timezone.utc)


def load():
    spec = importlib.util.spec_from_file_location("weekly_failure_review", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


W = load()


def rec(days_ago, hook, rule):
    t = NOW - dt.timedelta(days=days_ago)
    return {"ts": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "hook": hook, "rule": rule, "tool": "Bash",
            "program": "git", "digest": "d", "length": 3, "session": "s"}


LESSON_TEXT = """# Lessons
### K-1 substitution refused
- fix: use a script file
- test: scripts/test_weekly_failure_review.py
- status: fixed
- matches: pr_release_gate::substitu

### K-2 secrets gate
- fix: carry text in a file
- test: none: outside this repo
- status: partial
- matches: cloud_secrets_gate::

### K-3 rule only
- fix: read live state first
- test: none: a working rule
- status: rule-only
- matches: none
"""


def entries():
    es, problems = W.parse_lessons(LESSON_TEXT)
    assert not problems, problems
    return es


def by_id(rep, kind_id):
    return next(k for k in rep["kinds"] if k["id"] == kind_id)


def test_counts_this_week_and_last_week():
    recs = [rec(1, "pr_release_gate", "shell substitution around Git/PR commands is forbidden"),
            rec(2, "pr_release_gate", "shell substitu<c> around<c>/PR commands is<c>bidden"),
            rec(9, "pr_release_gate", "shell substitution around Git/PR commands is forbidden"),
            rec(20, "pr_release_gate", "shell substitution around Git/PR commands is forbidden")]
    k = by_id(W.report(recs, entries(), NOW), "K-1")
    assert (k["this"], k["last"]) == (2, 1), k  # day 20 is in neither week


def test_fixed_kind_that_recurs_is_not_held():
    recs = [rec(1, "pr_release_gate", "shell substitution around Git/PR commands is forbidden")]
    assert by_id(W.report(recs, entries(), NOW), "K-1")["verdict"] == "NOT HELD"
    assert by_id(W.report([], entries(), NOW), "K-1")["verdict"] == "held"


def test_partial_and_unmeasured_kinds_are_labelled_not_called_held():
    rep = W.report([rec(1, "cloud_secrets_gate", "x")], entries(), NOW)
    assert by_id(rep, "K-2")["this"] == 1 and by_id(rep, "K-2")["verdict"].startswith("open")
    assert by_id(rep, "K-3")["verdict"] == "not measured by the refusal log"
    assert by_id(rep, "K-3")["this"] is None


def test_new_kinds_are_refusals_no_entry_claims():
    recs = [rec(1, "pr_release_gate", "shell substitution around Git/PR commands is forbidden"),
            rec(1, "no_cd_in_bash", "do not cd inside a Bash command"),
            rec(3, "no_cd_in_bash", "do not cd inside a Bash command"),
            rec(10, "context_ceiling", "old refusal only last week")]
    rep = W.report(recs, entries(), NOW)
    new = {n["hook"]: n for n in rep["new"]}
    assert new["no_cd_in_bash"]["this"] == 2
    assert "pr_release_gate" not in new      # claimed by K-1
    assert "context_ceiling" not in new      # nothing this week


MARKER = "SYNTHETIC_COMMAND_MARKER_7c93"


def planted(**over):
    r = rec(1, "no_cd_in_bash", "refused " + MARKER + " executed")
    r.update({"program": MARKER, "tool": MARKER, "session": MARKER, "digest": MARKER})
    r.update(over)
    return r


def test_no_free_text_field_reaches_text_or_json_output():
    """Design: output holds only lessons ids/titles, allow-listed hook names, counts and a hex
    digest prefix. A planted marker in any record field must never be printed."""
    for field in ("rule", "program", "tool", "session", "digest", "hook"):
        r = planted(**{field: MARKER}) if field != "hook" else planted(hook=MARKER)
        rep = W.report([r, planted(rule="other " + MARKER)], entries(), NOW)
        blob = W.render(rep, NOW) + json.dumps(rep)
        assert MARKER not in blob, f"{field} leaked: {blob}"
    # an unknown hook name is shown as a fixed label, a hex digest prefix is allowed
    rep = W.report([planted(hook=MARKER, digest="ab12cd34ef567890")], entries(), NOW)
    assert rep["new"][0]["hook"] == "(other hook)" and rep["new"][0]["digest"] == "ab12cd34ef567890"


def test_digest_ids_do_not_collide_on_a_shared_prefix():
    a = planted(rule="one", digest="ab12cd34" + "0" * 8)
    b = planted(rule="two", digest="ab12cd34" + "1" * 8)
    ids = [n["digest"] for n in W.report([a, b], entries(), NOW)["new"]]
    assert len(ids) == 2 and len(set(ids)) == 2 and all(len(i) == 16 for i in ids), ids


def test_cli_does_not_print_planted_marker():
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "log.jsonl"
        log.write_text(json.dumps(planted()) + "\n")
        now = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        for extra in ([], ["--json"]):
            r = run_cli(["--lessons", str(LESSONS), "--now", now] + extra, log)
            assert r.returncode == 0 and MARKER not in r.stdout + r.stderr, (extra, r.stdout)


def test_a_catch_all_entry_claims_every_rule_of_its_hook():
    rep = W.report([rec(1, "cloud_secrets_gate", "anything at all")], entries(), NOW)
    assert rep["new"] == []


def test_rendered_table_has_each_kind_and_the_new_section():
    text = W.render(W.report([rec(1, "no_cd_in_bash", "r")], entries(), NOW), NOW)
    for needle in ("K-1", "K-2", "K-3", "NEW KINDS", "no_cd_in_bash", "this week", "last week"):
        assert needle in text, needle


def test_lessons_check_finds_each_fault():
    base = LESSON_TEXT
    faults = {
        "missing fix": base.replace("- fix: use a script file\n", ""),
        "bad status": base.replace("- status: fixed", "- status: great"),
        "test path missing": base.replace("scripts/test_weekly_failure_review.py", "scripts/nope_not_here.py"),
        "no matches": base.replace("- matches: pr_release_gate::substitu\n", ""),
        "bad regex": base.replace("substitu", "(unclosed"),
        "duplicate id": base + "\n### K-1 again\n- fix: a\n- test: none: x\n- status: open\n- matches: none\n",
        "no entries": "# Lessons\nnothing here\n",
    }
    root = HERE.parent
    for name, text in faults.items():
        es, problems = W.parse_lessons(text)
        problems = problems + W.check_entries(es, root)
        assert problems, f"{name}: not caught"
    es, problems = W.parse_lessons(base)
    assert not (problems + W.check_entries(es, root)), "good text refused"


def test_the_real_lessons_file_passes_its_own_check():
    es, problems = W.parse_lessons(LESSONS.read_text(encoding="utf-8"))
    problems += W.check_entries(es, HERE.parent)
    assert not problems, problems
    ids = {e["id"] for e in es}
    assert {"K-A", "K-B1", "K-B2", "K-B3", "K-B4", "K-B5", "K-C", "K-D", "K-E", "K-F"} <= ids, ids


def run_cli(args, log=None):
    env = {**os.environ, "HOME": tempfile.gettempdir()}
    env.pop("CONTROL_BLOCK_LOG", None)
    if log:
        env["CONTROL_BLOCK_LOG"] = str(log)
    return subprocess.run([sys.executable, str(SCRIPT)] + args, capture_output=True, text=True, env=env)


def test_cli_prints_table_from_a_fixture_log_and_missing_log_is_unknown():
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "log.jsonl"
        lines = [json.dumps(rec(1, "no_cd_in_bash", "r")), "not json at all"]
        log.write_text("\n".join(lines) + "\n")
        r = run_cli(["--lessons", str(LESSONS), "--now", NOW.strftime("%Y-%m-%dT%H:%M:%SZ")], log)
        assert r.returncode == 0 and "no_cd_in_bash" in r.stdout and "1 line" in r.stdout, (r.stdout, r.stderr)
        r = run_cli(["--lessons", str(LESSONS)], Path(d) / "absent.jsonl")
        assert r.returncode == 1 and "UNKNOWN" in r.stdout, (r.returncode, r.stdout)


def test_cli_check_lessons_exit_codes():
    r = run_cli(["--check-lessons", "--lessons", str(LESSONS)])
    assert r.returncode == 0 and "lessons file OK" in r.stdout, (r.stdout, r.stderr)
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "lessons.md"
        bad.write_text("# nothing\n")
        r = run_cli(["--check-lessons", "--lessons", str(bad)])
        assert r.returncode == 1, r.stdout


def test_every_check_can_fail():
    """Planted faults: switch off each counting rule and its test case must change."""
    recs = [rec(1, "pr_release_gate", "shell substitution around Git/PR commands is forbidden")]
    es = entries()
    real = W.matches
    try:
        W.matches = lambda e, r: False  # nothing is ever matched
        rep = W.report(recs, es, NOW)
        assert by_id(rep, "K-1")["this"] == 0 and rep["new"], "matching fault not visible"
        W.matches = lambda e, r: True   # everything matches everything
        rep = W.report([rec(1, "no_cd_in_bash", "r")], es, NOW)
        assert rep["new"] == [], "over-matching fault not visible"
    finally:
        W.matches = real
    assert by_id(W.report(recs, es, NOW), "K-1")["this"] == 1


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS", name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("FAIL", name, type(exc).__name__, exc)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
