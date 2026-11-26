#!/usr/bin/env python3
"""Every script this repo ships must be runnable through the secrets hook (UNI-3591).

From 24/11 to 26/11/2026 the hook refused `python3 pr_release_gate.py provision|issue|
verify`, because the script held its git author identity in a dict literal and the hook
read the AUTH in AUTHOR as a credential word. No agent could issue a PR receipt, and no
test noticed: the hook's own tests used hand-written fixtures, never the files the estate
actually runs. One script was the instance. The class is "a shipped script the hook
refuses to let anyone run", and this test covers the class.

It is generated, not listed: every tracked file under skills/*/scripts/ and hooks/ with a
runnable extension is copied to a path with no space in it (a path the command tokenizer
splits reads as no file, which is a vacuous permit) and run through the hook, end to end,
as `<interpreter> <copy>`. A script refused on purpose is named, with its reason, in
tests/cloud_secrets_gate_shipped_allow.txt; an entry whose script now passes, or no longer
exists, fails the test too, so the list cannot go stale.

Red control: GATE_PATH pointed at the hook as it stood before UNI-3575
(`git show 38cc882a:hooks/PreToolUse/cloud_secrets_gate.py`) fails this test on
skills/pr-release-gate/scripts/pr_release_gate.py. test_red_control_* runs that
automatically when the commit is in the clone, and reports UNKNOWN (skip) when it is not.
"""
import concurrent.futures, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REL = "hooks/PreToolUse/cloud_secrets_gate.py"
GATE = os.environ.get("GATE_PATH") or str(ROOT / REL)
ALLOW_FILE = ROOT / "tests" / "cloud_secrets_gate_shipped_allow.txt"
PRE_FIX_COMMIT = "38cc882a"
RUNNER = {".py": "python3", ".sh": "bash", ".mjs": "node", ".js": "node", ".ps1": "pwsh"}

_HOME = tempfile.mkdtemp(prefix="gate-shipped-home-")


def shipped_scripts():
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", "skills/*/scripts/*", "hooks/*"],
        capture_output=True, check=True).stdout.decode()
    return sorted(p for p in out.split("\0")
                  if p and Path(p).suffix in RUNNER and (ROOT / p).is_file()
                  and not (ROOT / p).is_symlink())


def load_allow():
    allow = {}
    if ALLOW_FILE.is_file():
        for n, line in enumerate(ALLOW_FILE.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            path, sep, reason = line.partition(" -- ")
            assert sep and reason.strip(), "%s:%d needs `<path> -- <reason>`" % (ALLOW_FILE.name, n)
            allow[path.strip()] = reason.strip()
    return allow


def judge(gate, rel, workdir):
    """Run the hook on `<interpreter> <copy of rel>`; return (exit code, stderr)."""
    d = Path(workdir) / str(abs(hash(rel)))
    d.mkdir(parents=True, exist_ok=True)
    copy = d / Path(rel).name
    shutil.copyfile(ROOT / rel, copy)
    assert " " not in str(copy), "copy path has a space: the permit would be vacuous"
    payload = json.dumps({"tool_name": "Bash",
                          "tool_input": {"command": "%s %s" % (RUNNER[copy.suffix], copy)}})
    env = dict(os.environ, HOME=_HOME, USERPROFILE=_HOME)
    p = subprocess.run([sys.executable, gate], input=payload, capture_output=True,
                       text=True, timeout=60, env=env)
    return p.returncode, (p.stderr or "").strip()


def refused(gate, scripts):
    work = tempfile.mkdtemp(prefix="gate-shipped-")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(scripts, pool.map(lambda r: judge(gate, r, work), scripts)))
    return {rel: err for rel, (code, err) in results.items() if code != 0}


def test_inventory_is_not_empty():
    # The test must have something to look at, or every later pass is vacuous.
    scripts = shipped_scripts()
    assert len(scripts) > 300, "only %d scripts found: discovery is broken" % len(scripts)
    assert "skills/pr-release-gate/scripts/pr_release_gate.py" in scripts


def test_every_shipped_script_is_permitted():
    scripts = shipped_scripts()
    allow = load_allow()
    bad = refused(GATE, scripts)
    unexpected = {r: e for r, e in bad.items() if r not in allow}
    stale = [r for r in allow if r not in bad]
    msg = []
    if unexpected:
        msg.append("the hook refuses %d shipped script(s):\n%s" % (len(unexpected), "\n".join(
            "  %s\n    %s" % (r, e.splitlines()[0][:200] if e else "(no stderr)")
            for r, e in sorted(unexpected.items()))))
    if stale:
        msg.append("allow-list entries no longer refused or no longer shipped "
                   "(remove them): %s" % stale)
    assert not msg, "\n".join(msg)


def test_red_control_pre_fix_gate_refuses_the_release_gate():
    r = subprocess.run(["git", "-C", str(ROOT), "show", "%s:%s" % (PRE_FIX_COMMIT, REL)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("pre-fix commit %s not in this clone: red control UNKNOWN" % PRE_FIX_COMMIT)
    old = Path(tempfile.mkdtemp(prefix="gate-shipped-old-")) / "old_gate.py"
    old.write_bytes(r.stdout)
    bad = refused(str(old), ["skills/pr-release-gate/scripts/pr_release_gate.py"])
    assert bad, "the pre-fix hook should refuse the release gate; this test cannot fail"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
