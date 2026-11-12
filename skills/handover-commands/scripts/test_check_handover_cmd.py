#!/usr/bin/env python3
"""Tests for check_handover_cmd.py. Plain python3, no pytest needed.

Each known-bad shape has its own case. test_every_rule_can_fail then removes one rule at a time
and proves the matching bad case stops being refused, so no test here is one that cannot fail.
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "check_handover_cmd.py"
TABLE = HERE.parent / "machines.json"


def load():
    spec = importlib.util.spec_from_file_location("check_handover_cmd", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = load()
MB = "Phills-MacBook-Pro"
MINI = "Phills-Mac-mini"

GOOD_MB = '[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C /Users/phillmcgurk/Pi-Dev-Ops status'
GOOD_MINI = '[ "$(hostname -s)" = Phills-Mac-mini ] && ls /Users/phill-mac/ops'
G = '[ "$(hostname -s)" = Phills-MacBook-Pro ] && '
BAD = {
    # rule name -> (command, machine)
    "tilde": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C ~/Pi-Dev-Ops status', "macbook"),
    "home_var": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C $HOME/Pi-Dev-Ops status', "macbook"),
    "host_guard": ("git -C /Users/phillmcgurk/Pi-Dev-Ops status", "macbook"),
    "wrong_guard": ('[ "$(hostname -s)" = Phills-Mac-mini ] && git -C /Users/phillmcgurk/Pi-Dev-Ops status', "macbook"),
    "home_prefix": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C /Users/phill-mac/Pi-Dev-Ops status', "macbook"),
    # reviewer repros (UNI-3365 round 1): guard text is not a guard unless it is the first command
    "guard_in_argument": ('echo "hostname -s) = Phills-MacBook-Pro" && ls /Users/phillmcgurk', "macbook"),
    "guard_after_action": ('ls /Users/phillmcgurk && [ "$(hostname -s)" = Phills-MacBook-Pro ] && ls /Users/phillmcgurk', "macbook"),
    "guard_in_comment": ('ls /Users/phillmcgurk # [ "$(hostname -s)" = Phills-MacBook-Pro ] &&', "macbook"),
    "guard_not_chained": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] ; ls /Users/phillmcgurk', "macbook"),
    "guard_or_branch": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && ls /Users/phillmcgurk || ls /Users/phillmcgurk/x', "macbook"),
    "second_hostname": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && echo hostname -s && ls /Users/phillmcgurk', "macbook"),
    "tilde_after_colon": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && PATH=/usr/bin:~/bin ls /Users/phillmcgurk', "macbook"),
    "tilde_in_arg_middle": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && ls /Users/phillmcgurk --x=a:~/b', "macbook"),
    "home_var_after_colon": ('[ "$(hostname -s)" = Phills-MacBook-Pro ] && PATH=/usr/bin:$HOME/bin ls /Users/phillmcgurk', "macbook"),
    # round 2: whole-command allow-list; anything the grammar does not decide is refused
    # round 3: program AND subcommand allow-list (git/gh subcommands that run text are not listed)
    "filter_branch": (G + 'git -C /private/tmp/repo filter-branch --tree-filter "echo X" -- --all', "macbook"),
    "submodule_foreach": (G + "git -C /private/tmp/repo submodule foreach ls", "macbook"),
    "rebase_exec": (G + "git -C /private/tmp/repo rebase --exec ls main", "macbook"),
    "git_c_alias": (G + "git -c alias.x=!ls status", "macbook"),
    "git_exec_path": (G + "git --exec-path status", "macbook"),
    "gh_api": (G + "gh api user", "macbook"),
    "gh_alias": (G + "gh alias set x ls", "macbook"),
    "git_C_config": (G + "git -C /private/tmp/repo config core.pager ls", "macbook"),
    "difftool": (G + "git -C /private/tmp/repo difftool main", "macbook"),
    "git_relative_C": (G + "git -C repo status", "macbook"),
    "worktree_add": (G + "git -C /private/tmp/repo worktree add /private/tmp/x", "macbook"),
    "gh_pr_create": (G + "gh pr create", "macbook"),
    "gh_run_rerun": (G + "gh run rerun 1", "macbook"),
    "git_no_subcommand": (G + "git -C /private/tmp/repo", "macbook"),
    "upload_pack": (G + "git -C /private/tmp/repo fetch --upload-pack=ls", "macbook"),
    "newline": (G + "printf a\nprintf SECOND > /Users/phillmcgurk/marker", "macbook"),
    "newline_ls": (G + "ls /Users/phillmcgurk\nls /Users/phillmcgurk", "macbook"),
    "carriage_return": (G + "ls /Users/phillmcgurk\rls /Users/phillmcgurk", "macbook"),
    "tab": (G + "ls\t/Users/phillmcgurk", "macbook"),
    "comment_newline": (G + "ls /Users/phillmcgurk # c\nls /Users/phill-mac", "macbook"),
    "bash_c": (G + 'bash -c "ls /Users/phill-mac"', "macbook"),
    "sh_c": (G + 'sh -c "ls /Users/phill-mac"', "macbook"),
    "eval": (G + 'eval "ls /Users/phill-mac"', "macbook"),
    "env_bash": (G + "env bash /Users/phillmcgurk/x.sh", "macbook"),
    "python_c": (G + 'python3 -c "print(1)"', "macbook"),
    "python_dash": (G + "python3 -m http.server", "macbook"),
    "xargs": (G + "xargs ls /Users/phillmcgurk", "macbook"),
    "redirect": (G + "ls /Users/phillmcgurk > /Users/phillmcgurk/out", "macbook"),
    "pipe": (G + "ls /Users/phillmcgurk | cat", "macbook"),
    "backtick": (G + "ls `pwd`", "macbook"),
    "subst_outside_guard": (G + "ls $(pwd)", "macbook"),
    "semicolon": (G + "ls /Users/phillmcgurk ; ls /Users/phillmcgurk", "macbook"),
    "background_amp": (G + "ls /Users/phillmcgurk & ls /Users/phillmcgurk", "macbook"),
    "backslash": (G + "ls /Users/phillmcgurk\\x", "macbook"),
    "git_dash_c": (G + "git -c core.pager=x -C /Users/phillmcgurk/Pi-Dev-Ops log", "macbook"),
    "path_traversal": (G + "ls /Users/phillmcgurk/../phill-mac/x", "macbook"),
    "relative_path": (G + "ls Pi-Dev-Ops/x", "macbook"),
    "empty_step": (G + "ls /Users/phillmcgurk && && ls /Users/phillmcgurk", "macbook"),
    "unlisted_program": (G + "bash /Users/phillmcgurk/x.sh", "macbook"),
}


def codes(command, machine, **kw):
    code, msgs = M.check(command, machine, **kw)
    return code, " | ".join(m for _, m in msgs)


def test_good_shapes_pass():
    assert codes(GOOD_MB, "macbook")[0] == 0, codes(GOOD_MB, "macbook")
    assert codes(GOOD_MINI, "mini")[0] == 0, codes(GOOD_MINI, "mini")


def test_each_bad_shape_is_refused_with_a_reason():
    failures = []
    for name, (cmd, machine) in BAD.items():
        code, why = codes(cmd, machine)
        if code != 1 or not why:
            failures.append(f"{name}: code {code}")
    assert not failures, "; ".join(failures)


def test_reasons_name_the_fix():
    assert "~" in codes(*BAD["tilde"])[1]
    assert "/Users/phillmcgurk" in codes(*BAD["home_prefix"])[1]
    assert "Phills-MacBook-Pro" in codes(*BAD["host_guard"])[1]


def test_unknown_machine_is_a_usage_error():
    code, why = codes(GOOD_MB, "toaster")
    assert code == 2 and "toaster" in why


def test_empty_command_is_refused():
    assert codes("   ", "macbook")[0] == 1


def test_unparseable_command_is_refused_not_passed():
    assert codes('[ "$(hostname -s)" = Phills-MacBook-Pro ] && ls "/Users/phillmcgurk/x', "macbook")[0] == 1


def fake_ssh(tmp, exit_code):
    p = Path(tmp) / f"ssh{exit_code}"
    p.write_text(f"#!/bin/sh\nexit {exit_code}\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return [str(p)]


def test_probe_local_existing_and_missing():
    with tempfile.TemporaryDirectory() as d:
        # the checker's home rule only looks under /Users, so a temp path is allowed
        ok = f'[ "$(hostname -s)" = {MB} ] && ls {d}'
        assert codes(ok, "macbook", probe=True, this_host=MB)[0] == 0
        gone = f'[ "$(hostname -s)" = {MB} ] && ls {d}/nope'
        code, why = codes(gone, "macbook", probe=True, this_host=MB)
        assert code == 1 and "nope" in why, (code, why)


def test_probe_without_flag_does_not_look():
    gone = f'[ "$(hostname -s)" = {MB} ] && ls /private/tmp/definitely/not/here'
    assert codes(gone, "macbook", probe=False)[0] == 0


def test_probe_remote_uses_ssh_and_reads_its_answer():
    cmd = f'[ "$(hostname -s)" = {MINI} ] && ls /Volumes/Storage/x'
    with tempfile.TemporaryDirectory() as d:
        assert codes(cmd, "mini", probe=True, this_host=MB, ssh_cmd=fake_ssh(d, 0))[0] == 0
        code, why = codes(cmd, "mini", probe=True, this_host=MB, ssh_cmd=fake_ssh(d, 1))
        assert code == 1 and "/Volumes/Storage/x" in why


def test_probe_unreachable_is_unknown_never_pass():
    cmd = f'[ "$(hostname -s)" = {MINI} ] && ls /Volumes/Storage/x'
    with tempfile.TemporaryDirectory() as d:
        code, why = codes(cmd, "mini", probe=True, this_host=MB, ssh_cmd=fake_ssh(d, 255))
        assert code == 3 and "UNKNOWN" in why, (code, why)
    # the target has no ssh alias and is not this machine: also UNKNOWN
    cmd2 = f'[ "$(hostname -s)" = {MB} ] && ls /Volumes/x'
    code, why = codes(cmd2, "macbook", probe=True, this_host=MINI)
    assert code == 3 and "UNKNOWN" in why, (code, why)


def run_cli(args, stdin=""):
    return subprocess.run([sys.executable, str(SCRIPT)] + args, input=stdin, capture_output=True,
                          text=True, env={**os.environ, "HOME": tempfile.gettempdir()})


def test_cli_exit_codes_and_streams():
    r = run_cli(["--machine", "macbook"], GOOD_MB)
    assert r.returncode == 0 and "OK" in r.stdout, (r.returncode, r.stdout, r.stderr)
    cmd, machine = BAD["tilde"]
    r = run_cli(["--machine", machine], cmd)
    assert r.returncode == 1 and "REFUSED" in r.stdout, (r.returncode, r.stdout)
    r = run_cli(["--machine", "toaster"], GOOD_MB)
    assert r.returncode == 2
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
        f.write(GOOD_MINI)
    r = run_cli(["--machine", "mini", "--file", f.name])
    os.unlink(f.name)
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_one_table_one_place():
    """fleet.py keeps its own homes: they must agree with machines.json, not drift from it."""
    table = json.loads(TABLE.read_text())
    spec = importlib.util.spec_from_file_location(
        "fleet", HERE.parents[1] / "fleet-compute" / "scripts" / "fleet.py")
    fleet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fleet)
    for name in ("macbook", "mini"):
        assert fleet.NODES[name]["home"] == table[name]["home"], (name, fleet.NODES[name]["home"])
        assert table[name]["home"] == "/Users/" + table[name]["user"]


# The one shape only this rule refuses. Dropping the rule must let it through.
PRIMARY = {
    "chars": ("semicolon_inside_path", G + "ls /Users/phillmcgurk/a;b"),
    "host_guard": ("no_guard", "ls /Users/phillmcgurk"),
    "tilde": ("tilde", G + "ls ~/x"),
    "home_prefix": ("wrong_user", G + "ls /Users/phill-mac/x"),
    "programs": ("unlisted", G + "bash status"),
    "flags": ("ls_dash_c", G + "ls -c /Users/phillmcgurk"),
    "words": ("abs_path_as_ref", G + "git -C /Users/phillmcgurk/r show /etc/passwd"),
    "subcommands": ("filter_branch", G + "git -C /private/tmp/repo filter-branch main"),
}


def test_allowed_subcommands_pass():
    good = [
        "git -C /Users/phillmcgurk/r status", "git fetch origin", "git -C /private/tmp/r log --oneline",
        "git diff", "git show", "git rev-parse HEAD", "git branch", "git merge feature", "git pull",
        "git worktree list", "gh pr view 5", "gh pr checks 5", "gh pr ready 5", "gh pr merge 5",
        "gh pr list", "gh run list", "gh run view 5", "ls -la /Users/phillmcgurk", "test -e /Users/phillmcgurk",
        "cat /Users/phillmcgurk/x", "python3 /Users/phillmcgurk/x.py --flag", "node /Users/phillmcgurk/x.js",
        "git status && gh pr view 5",
    ]
    for cmd in good:
        code, why = codes(G + cmd, "macbook")
        assert code == 0, (cmd, why)


def test_positive_corpus_passes():
    """Real handover commands must pass on their own machine (r4: the checker refused git refs)."""
    table = json.loads(TABLE.read_text())
    lines = [ln for ln in (HERE.parent / "references" / "good-commands.txt").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]
    assert len(lines) >= 10, "the corpus must hold the real commands"
    seen = set()
    for ln in lines:
        machine, cmd = ln.split(" ", 1)
        seen.add(machine)
        full = f'[ "$(hostname -s)" = {table[machine]["hostname"]} ] && {cmd}'
        code, why = codes(full, machine)
        assert code == 0, (machine, cmd, why)
    assert seen == {"macbook", "mini"}


def test_path_by_position_not_shape():
    ok = G + "git -C /Users/phillmcgurk/r diff origin/main..HEAD refs/heads/x"
    assert codes(ok, "macbook")[0] == 0, codes(ok, "macbook")
    for cmd in ("git -C /Users/phillmcgurk/r show /etc/passwd", "git -C /Users/phillmcgurk/r log ../x",
                "git -C /Users/phillmcgurk/r log a/../b", "gh pr view /etc/passwd"):
        assert codes(G + cmd, "macbook")[0] == 1, cmd
    # after a bare -- the words are paths again, so they must be absolute and under this home
    assert codes(G + "git -C /Users/phillmcgurk/r diff -- /Users/phillmcgurk/r/a.txt", "macbook")[0] == 0
    assert codes(G + "git -C /Users/phillmcgurk/r diff -- a.txt", "macbook")[0] == 1
    assert codes(G + "git -C /Users/phillmcgurk/r diff -- /Users/phill-mac/a.txt", "macbook")[0] == 1


def test_every_rule_can_fail():
    """Planted fault: drop one rule, its own shape must stop being refused. Otherwise the test
    for that rule cannot fail and proves nothing."""
    original = M.RULES
    try:
        for rule, (label, cmd) in PRIMARY.items():
            assert M.check(cmd, "macbook")[0] == 1, f"{label}: not refused with all rules on"
            M.RULES = tuple(r for r in original if r[0] != rule)
            assert len(M.RULES) == len(original) - 1, f"no rule named {rule}"
            assert M.check(cmd, "macbook")[0] == 0, f"{label}: still refused with {rule} removed"
            M.RULES = original
        with tempfile.TemporaryDirectory() as d:
            gone = f'[ "$(hostname -s)" = {MB} ] && ls {d}/nope'
            M.RULES = tuple(r for r in original if r[0] != "exists")
            assert len(M.RULES) == len(original) - 1
            assert M.check(gone, "macbook", probe=True, this_host=MB)[0] == 0
    finally:
        M.RULES = original
    assert M.check(*BAD["tilde"])[0] == 1  # restored


def test_every_rule_name_is_planted():
    assert {r[0] for r in M.RULES} == set(PRIMARY) | {"exists"}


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
