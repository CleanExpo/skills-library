"""Locked tests (added 21/12/2026, job 00-07g): cursor_verify.sh trusts the audit's own worktree and nothing broader.
Phill's yes is queue/DECISIONS.md section 21 item 4: the Mini SSD worktrees and ~/session-handoffs only.
A stand-in cursor-agent records its arguments; the real one is never called."""
import json
import os
import subprocess

import pytest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cursor_verify.sh")
STUB = """#!/usr/bin/env python3
import json, os, sys
if "--version" in sys.argv:
    print("stub")
    sys.exit(0)
json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, open(os.environ["STUB_LOG"], "w"))
open("audit/evidence/lane-b/verdict.json", "w").write("{}")
print("{}")
"""


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       capture_output=True, text=True, check=True)
    return r.stdout.strip()


@pytest.fixture
def lab(tmp_path):
    """run(repo, cwd) -> (exit code, stderr, recorded call or None) with a home folder made for this test."""
    home, bin_dir, log = tmp_path / "home", tmp_path / "bin", tmp_path / "call.json"
    (home / "session-handoffs").mkdir(parents=True)
    bin_dir.mkdir()
    (bin_dir / "cursor-agent").write_text(STUB)
    (bin_dir / "cursor-agent").chmod(0o755)

    def run(repo, cwd=None):
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "x")
        cwd = cwd or repo
        cwd.mkdir(exist_ok=True)
        env = dict(os.environ, HOME=str(home), CURSOR_MODEL="grok-4.7-high", STUB_LOG=str(log),
                   PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        r = subprocess.run(["bash", SCRIPT, "audit", "https://demo.example", git(repo, "rev-parse", "HEAD")],
                           capture_output=True, text=True, cwd=cwd, env=env)
        return r.returncode, r.stderr, json.loads(log.read_text()) if log.exists() else None

    run.home = home
    return run


def test_trust_names_only_the_worktree(lab):
    repo = lab.home / "session-handoffs" / "work" / "my audit"  # a space, like the Mini SSD path
    code, err, call = lab(repo)
    assert code == 0, err
    argv = call["argv"]
    assert argv.count("--trust") == 1 and argv.count("--workspace") == 1, argv[:-1]
    assert os.path.realpath(argv[argv.index("--workspace") + 1]) == os.path.realpath(repo)
    assert not any(a.startswith(("--add-dir", "--workspace=")) for a in argv), argv[:-1]


@pytest.mark.parametrize("where", ["elsewhere/repo", "home", "home/session-handoffs", "home/session-handoffs-old/repo"])
def test_folder_outside_the_ruling_refused(lab, tmp_path, where):
    code, err, call = lab(tmp_path / where)
    assert code == 6 and "trust" in err and call is None, err


def test_subfolder_of_the_worktree_refused(lab):
    repo = lab.home / "session-handoffs" / "work" / "audit"
    code, err, call = lab(repo, repo / "sub")
    assert code == 6 and "trust" in err and call is None, err


def test_link_that_leaves_the_allowed_folder_refused(lab, tmp_path):
    real = tmp_path / "elsewhere"
    real.mkdir()
    link = lab.home / "session-handoffs" / "link"
    link.symlink_to(real)
    code, err, call = lab(link)
    assert code == 6 and "trust" in err and call is None, err
