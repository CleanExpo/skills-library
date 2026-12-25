"""Locked tests (added 21/12/2026, job 00-07b): inputs Cursor got signed off (exit 0) that must be refused.
Source: Cursor recheck C7, work/cursor-recheck-20261221/verdict.md. Each refusal was seen to fail on the gate at 7d5343a.
Not covered: device evidence is still not checked per device (see SKILL.md, Known limit)."""
import copy
import os
import subprocess
import sys

import pytest
from test_signoff_gate import GATE, GOOD, mutate, run


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """The founder ruling file is read from the home folder: never let a real one decide a test."""
    home = tmp_path / "home"
    (home / "session-handoffs").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def refused(tmp_path, m, word):
    code, out = run(tmp_path, m)
    assert code == 1 and "NOT PROVEN" in out, out
    assert word in out, out


def cursor_model(name):
    return mutate(lambda m: m["journeys"][0]["verdicts"]["cursor"].update(model=name))


# Hole 1: lane B model is an allow-list of non-Claude families
@pytest.mark.parametrize("name", ["haiku-4", "Claude Haiku 5.5", "fable-5-2", "x-ai/haiku-4", "gpt-haiku-4"])
def test_claude_family_names_are_self_approval(tmp_path, name):
    refused(tmp_path, cursor_model(name), "self-approval")


@pytest.mark.parametrize("name", ["some-new-model", "grokking-1", "my-gpt", "auto (gpt)", "gpt-auto"])
def test_unlisted_model_refused(tmp_path, name):
    refused(tmp_path, cursor_model(name), "model")


@pytest.mark.parametrize("name", ["grok-4.7-high", "GPT-6.3-Astra", "gemini-3-pro", "composer-2", "x-ai/grok-4", "deepseek-v4"])
def test_listed_families_pass(tmp_path, name):
    code, out = run(tmp_path, cursor_model(name))
    assert code == 0, out


@pytest.mark.parametrize("name,code", [("grok-4.7-high", 0), ("haiku-4", 1), ("", 1), ("auto", 1)])
def test_check_model_flag_uses_the_same_rule(name, code):
    r = subprocess.run([sys.executable, GATE, "--check-model", name], capture_output=True, text=True)
    assert r.returncode == code, r.stdout + r.stderr


@pytest.mark.parametrize("name", ["haiku-4", "auto", ""])
def test_cursor_verify_refuses_the_same_models(tmp_path, name):
    script = os.path.join(os.path.dirname(GATE), "cursor_verify.sh")
    r = subprocess.run(["bash", script, str(tmp_path / "a"), "https://demo.example", "abc1234"],
                       capture_output=True, text=True, cwd=tmp_path, env=dict(os.environ, CURSOR_MODEL=name))
    assert r.returncode == 5 and "CURSOR_MODEL" in r.stderr, r.stdout + r.stderr


# Hole 2: a device waiver needs a founder ruling the gate reads itself
def waived(text="n/a"):
    return mutate(lambda m: m["journeys"][0].update(viewports=["desktop"], viewports_waiver=text))


def rule(home, line):
    (home / "session-handoffs" / "FOUNDER-GO.md").write_text(line + "\n")


def test_waiver_without_ruling_file_refused(tmp_path):
    refused(tmp_path, waived(), "waiver")


def test_waiver_refused_even_when_all_devices_listed(tmp_path):
    refused(tmp_path, mutate(lambda m: m["journeys"][0].update(viewports_waiver="n/a")), "waiver")


@pytest.mark.parametrize("line", [
    "VIEWPORT-WAIVER demo J02 tablet,mobile",
    "VIEWPORT-WAIVER other J01 tablet,mobile",
    "VIEWPORT-WAIVER demo J01 tablet",
    "Asked Phill about VIEWPORT-WAIVER demo J01 tablet,mobile",
])
def test_ruling_that_does_not_name_this_waiver_refused(tmp_path, own_home, line):
    rule(own_home, line)
    refused(tmp_path, waived(), "waiver")


def test_matrix_cannot_point_at_its_own_ruling(tmp_path):
    (tmp_path / "FOUNDER-GO.md").write_text("VIEWPORT-WAIVER demo J01 tablet,mobile\n")
    refused(tmp_path, waived(str(tmp_path / "FOUNDER-GO.md")), "waiver")


def test_ruled_waiver_accepted(tmp_path, own_home):
    rule(own_home, 'VIEWPORT-WAIVER demo J01 tablet,mobile Phill 01/01/2027: "desktop only"')
    code, out = run(tmp_path, waived("Phill 01/01/2027"))
    assert code == 0, out


# Hole 3: the fixer cannot verify its own fix, however the name is written
@pytest.mark.parametrize("fixer,checker", [
    ("claude", "Claude"), ("claude", " claude "), ("Cursor", "cursor"), ("claude", "Claude Code"), ("claude", "opus-5.5"),
])
def test_self_verified_fix_refused(tmp_path, fixer, checker):
    refused(tmp_path, mutate(lambda m: m["defects"][0].update(fixed_by=fixer, verified_by=checker)), "own fix")


@pytest.mark.parametrize("field", ["fixed_by", "verified_by"])
@pytest.mark.parametrize("value", [None, "  "])
def test_unnamed_fixer_or_verifier_refused(tmp_path, field, value):
    refused(tmp_path, mutate(lambda m: m["defects"][0].update({field: value})), "own fix")


# Hole 4: a list that was never written is not an empty list
@pytest.mark.parametrize("key", ["defects", "disagreements"])
@pytest.mark.parametrize("how", ["missing", "null", "text"])
def test_missing_list_refused(tmp_path, key, how):
    m = copy.deepcopy(GOOD)
    if how == "missing":
        m.pop(key)
    else:
        m[key] = None if how == "null" else "none"
    refused(tmp_path, m, key)


def test_explicit_empty_defects_list_passes(tmp_path):
    code, out = run(tmp_path, mutate(lambda m: m.update(defects=[])))
    assert code == 0, out


# Hole 5: a disagreement is settled by a repro test file that exists
def disagreement(resolved_by, outcome="lane B right"):
    return mutate(lambda m: m["disagreements"].append(
        {"journey": "J01", "claude": "PASS", "cursor": "FAIL", "resolved_by": resolved_by, "outcome": outcome}))


def test_disagreement_resolved_by_nobody_refused(tmp_path):
    refused(tmp_path, disagreement("nobody", "ignored"), "repro test")


def test_disagreement_naming_a_missing_test_refused(tmp_path):
    refused(tmp_path, disagreement("e2e/journeys/j01-repro.spec.ts"), "repro test")


@pytest.mark.parametrize("content,name", [("", "j01-repro.spec.ts"), ("x", "notes.md")])
def test_disagreement_empty_file_or_not_a_test_refused(tmp_path, content, name):
    (tmp_path / name).write_text(content)
    refused(tmp_path, disagreement(name), "repro test")


def test_disagreement_test_outside_the_repo_refused(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (tmp_path / "j01-repro.spec.ts").write_text("x")
    refused(repo, disagreement("../j01-repro.spec.ts"), "repro test")
    refused(repo, disagreement(str(tmp_path / "j01-repro.spec.ts")), "repro test")


def test_disagreement_with_repo_root_relative_test_passes(tmp_path):
    repo = tmp_path / "repo"
    audit = repo / "docs" / "audit" / "full-journey" / "2026-12-21"
    audit.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / "e2e" / "journeys").mkdir(parents=True)
    (repo / "e2e" / "journeys" / "j01-repro.spec.ts").write_text("x")
    code, out = run(audit, disagreement("e2e/journeys/j01-repro.spec.ts"))
    assert code == 0, out
