"""Tests for the parse guard and the positive-control helper.

The load-bearing ones are the RED tests: a detector that has never rejected
anything is a file on disk, not a guard. Each plants the exact defect shape that
occurred on 2026-09-16 and requires the guard to report it.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load(name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(HERE / f"{name}.py"))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


pg = _load("parse_guard")
pc = _load("positive_control")


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True,
                   capture_output=True)
    return tmp_path


def _write(repo, name, body):
    p = repo / name
    p.write_text(body, encoding="utf-8")
    return str(p)


# ── RED: it must fire on the real defect shapes ─────────────────────────────

def test_the_deleted_if_body_is_reported(repo):
    """The exact break: dropping the only statement in a branch left
    `if not prompt:` directly followed by `else:` in model-farm.py."""
    bad = _write(repo, "bad.py", "def f(x):\n    if x:\n    else:\n        return 1\n")

    assert bad in dict(pg.scan(str(repo)))


def test_the_unterminated_with_clause_is_reported(repo):
    """Dropping ` as name` from a `with patch(...) as name` clause ate the
    closing paren and left the call unterminated."""
    bad = _write(repo, "bad.py",
                 'with patch.object(ir, "_sb_request", \\\n     other(), \\\n     third():\n    pass\n')

    assert bad in dict(pg.scan(str(repo)))


def test_invalid_json_is_reported(repo):
    _write(repo, "broken.json", "{nope}")

    assert any(p.endswith("broken.json") for p in dict(pg.scan(str(repo))))


def test_the_reason_names_the_line(repo):
    bad = _write(repo, "bad.py", "x = 1\ny = (\n")

    assert "line" in dict(pg.scan(str(repo)))[bad]


# ── GREEN: it must not cry wolf ─────────────────────────────────────────────

def test_a_valid_file_is_silent(repo):
    _write(repo, "good.py", "x = 1\n")

    assert pg.scan(str(repo)) == []


def test_a_file_older_than_the_window_is_not_reported(repo):
    """Pre-existing breakage is not this session's doing; nagging about it every
    tool call is how a guard gets switched off."""
    bad = _write(repo, "bad.py", "if x:\nelse:\n")
    old = time.time() - (pg.WINDOW_S + 60)
    os.utime(bad, (old, old))

    assert pg.scan(str(repo)) == []


def test_an_ignored_file_is_never_read(repo):
    """`ls-files --exclude-standard` keeps it off build output and vendored trees."""
    (repo / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    (repo / "vendor").mkdir()
    _write(repo, "vendor/bad.py", "if x:\nelse:\n")

    assert pg.scan(str(repo)) == []


def test_an_unknown_extension_has_no_opinion(repo):
    _write(repo, "notes.md", "if x:\nelse:\n")

    assert pg.scan(str(repo)) == []


# ── The hook's own contract ─────────────────────────────────────────────────

def test_the_hook_emits_the_documented_schema(repo, monkeypatch, capsys):
    _write(repo, "bad.py", "if x:\nelse:\n")
    monkeypatch.setattr(pg, "SEEN_CACHE", str(repo / "seen.json"))
    monkeypatch.setattr(sys, "stdin", type("S", (), {
        "isatty": lambda self: False,
        "read": lambda self: json.dumps({"cwd": str(repo)}),
    })())

    assert pg.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "bad.py" in payload["hookSpecificOutput"]["additionalContext"]


def test_the_same_breakage_is_reported_only_once(repo, monkeypatch):
    _write(repo, "bad.py", "if x:\nelse:\n")
    monkeypatch.setattr(pg, "SEEN_CACHE", str(repo / "seen.json"))
    broken = pg.scan(str(repo))

    assert pg._unreported(broken) != []
    assert pg._unreported(broken) == [], "a repeated report trains the reader to ignore it"


def test_the_hook_never_raises_on_a_broken_payload(monkeypatch, capsys):
    """Fail open. A guard that crashes the tool call gets removed."""
    monkeypatch.setattr(sys, "stdin", type("S", (), {
        "isatty": lambda self: False,
        "read": lambda self: "not json at all",
    })())

    assert pg.main() == 0


def test_the_selftest_passes():
    assert pg.selftest() == 0


# ── positive_control ────────────────────────────────────────────────────────

def test_a_pattern_that_cannot_match_its_control_is_rejected():
    """The real one: ruff 0.15 prints `--> path:line`, so the anchored pattern
    matched nothing and every directory read as clean."""
    with pytest.raises(pc.ControlFailed):
        pc.trusted_matcher(r"^[^ ]+\.py:\d+", must_match="  --> swarm/foo.py:12:5: F401")


def test_a_pattern_that_matches_its_control_is_returned():
    rx = pc.trusted_matcher(r"[^ ]+\.py:\d+", must_match="  --> swarm/foo.py:12:5: F401")

    assert rx.search("  --> a/b.py:1:1: F401")


def test_a_count_from_an_unproven_search_is_refused():
    with pytest.raises(pc.ControlFailed):
        pc.trusted_count("ruff findings", [], [])


def test_an_absence_from_an_unproven_search_is_refused():
    with pytest.raises(pc.ControlFailed):
        pc.trusted_absence("missing key", [], [])


def test_a_proven_search_reports_normally():
    assert pc.trusted_count("proven", [1, 2, 3], ["hit"]) == 3
    assert pc.trusted_absence("proven", [], ["hit"]) is True


def test_the_control_selftest_passes():
    assert pc.selftest() == 0


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
