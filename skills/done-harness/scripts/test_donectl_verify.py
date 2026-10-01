"""Controls for the 02/10/2026 verify hardening (3-vendor audit: Codex, Gemini, Claude).

Each test builds a real throwaway git repository, opens and locks a contract through donectl itself,
and asserts one behaviour. Run: python3 -m pytest -q skills/done-harness/scripts/test_donectl_verify.py
"""
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import donectl  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "t")
    (r / "a.txt").write_text("a\n")
    (r / "sub").mkdir()
    (r / "sub" / "b.txt").write_text("b\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    monkeypatch.chdir(r)
    out, rc = donectl.init()
    assert rc == 0, out
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "done tree")
    return r


def locked(repo, criteria):
    out, rc = donectl.start("prove the controls")
    assert rc == 0, out
    path = out["contract_path"]
    c = json.load(open(path))
    c["criteria"] = criteria
    json.dump(c, open(path, "w"), indent=2)
    out, rc = donectl.lock()
    return out, rc


def crit(cid, recipe, **kw):
    return {"id": cid, "text": f"{cid} holds", "recipe": recipe, "required": True, **kw}


def test_full_output_is_logged_and_the_early_line_survives(repo):
    locked(repo, [crit("C1", "python3 -c \"print('SURVIVED idx=59'); print('x' * 9000); raise SystemExit(1)\"")])
    out, rc = donectl.verify()
    m = out["matrix"][0]
    assert rc == 1 and out["verification_status"] == "FAIL"
    assert "SURVIVED idx=59" not in m["output_tail"]  # control: the tail alone still loses it
    assert "SURVIVED idx=59" in open(m["output_log"]).read()
    assert not m["output_log"].startswith(str(repo))  # the log never dirties the tree


def test_a_dirty_tree_is_refused_before_any_recipe_runs(repo):
    locked(repo, [crit("C1", "touch ran.flag")])
    (repo / "a.txt").write_text("changed\n")
    out, rc = donectl.verify()
    assert rc == 1 and out["verification_status"] == "BLOCKED" and "nothing was run" in out["blockers"][0]
    assert not (repo / "ran.flag").exists()


def test_dirt_outside_the_cwd_is_seen_from_a_subdirectory(repo, monkeypatch):
    locked(repo, [crit("C1", "true")])
    (repo / "a.txt").write_text("changed\n")
    monkeypatch.chdir(repo / "sub")
    out, rc = donectl.verify()
    assert out["verification_status"] == "BLOCKED"


def test_an_unmeasurable_tree_is_never_clean():
    assert donectl._product_dirt({"dirty_count_product": None, "dirty_count": None}) == 1
    assert donectl._product_dirt({"dirty_count_product": 0, "dirty_count": 3}) == 0


def test_a_tree_that_moves_mid_run_cannot_pass(repo):
    locked(repo, [crit("C1", "echo moved > a.txt")])
    out, rc = donectl.verify()
    assert rc == 1 and out["verification_status"] == "BLOCKED"
    assert any("moved while recipes ran" in b for b in out["blockers"])


def test_a_clean_run_passes(repo):
    locked(repo, [crit("C1", "true"), crit("C2", "test -f a.txt")])
    out, rc = donectl.verify()
    assert rc == 0 and out["verification_status"] == "PASS"


def test_a_contract_timeout_is_honoured(repo):
    locked(repo, [crit("C1", "sleep 5", timeout=1)])
    out, rc = donectl.verify()
    assert out["matrix"][0]["exit_code"] == 124 and out["matrix"][0]["timeout_s"] == 1


@pytest.mark.parametrize("bad", [0, -1, "900", 1.5, True, 999999])
def test_lock_refuses_a_bad_timeout(repo, bad):
    out, rc = locked(repo, [crit("C1", "true", timeout=bad)])
    assert rc == 2 and out["criteria_bad_timeout"] == ["C1"]


def test_lock_refuses_duplicate_ids(repo):
    out, rc = locked(repo, [crit("C1", "true"), crit("C1", "true")])
    assert rc == 2 and "unique" in out["error"]


def test_a_subset_is_partial_and_never_a_pass(repo):
    locked(repo, [crit("C1", "true"), crit("C2", "false")])
    out, rc = donectl.verify(only=["C1"])
    assert rc == 0 and out["verification_status"] == "PARTIAL" and out["subset_result"] == "PROVEN"
    st = donectl.status()
    assert st["verification_status"] != "PASS"
    out, rc = donectl.verify(only=["nope"])
    assert rc == 2


def test_status_has_no_default_fallback(repo):
    locked(repo, [crit("C1", "true")])
    root = donectl.done_root(donectl.identity())
    p = os.path.join(root, "ACTIVE.json")
    a = json.load(open(p))
    a["default"] = next(iter(a["by_identity"].values()))
    a["by_identity"] = {}
    json.dump(a, open(p, "w"))
    assert donectl.status()["work_id"] is None
