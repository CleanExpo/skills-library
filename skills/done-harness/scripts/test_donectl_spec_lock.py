"""A planning ("spec:") lock must not authorise a build (UNI-4030).

/spm opens `donectl start "spec: <slug>"` so it can plan. Before this change that lock
answered ALLOW to every product edit, so "no spec, no build" was never enforced.
    python3 skills/done-harness/scripts/test_donectl_spec_lock.py   (exit 1 on any failure)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import donectl  # noqa: E402
from test_donectl_verify import make_repo  # noqa: E402

EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


def lock(goal, opener=None):
    out, rc = (opener or donectl.start)(goal)
    assert rc == 0, out
    c = json.load(open(out["contract_path"]))
    c["criteria"] = [{"id": "C1", "text": "holds", "recipe": "true"}]
    json.dump(c, open(out["contract_path"], "w"), indent=2)
    out2, rc = donectl.lock()
    assert rc == 0, out2
    return out


def edit(tool, path):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    return donectl.preflight(tool, {key: path})


def shell(tool="Bash", cmd="codex exec -s read-only - < brief.md"):
    return donectl.preflight(tool, {"command": cmd})


def test_spec_lock_denies_every_product_edit_tool(repo):
    lock("spec: timetable fix")
    for tool in EDIT_TOOLS:
        r = edit(tool, os.path.join(os.getcwd(), "product.ts"))
        assert r["decision"] == "DENY", (tool, r)
        assert "planning" in r["reason"] and "revise" in r["reason"], r


def test_spec_lock_still_lets_the_plan_be_written_and_planning_commands_run(repo):
    out = lock("spec: timetable fix")
    spec = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(out["contract_path"]))),
                        "spm", "x", "spec.md")
    assert edit("Write", spec)["decision"] == "ALLOW"
    for tool in ("Bash", "PowerShell"):
        assert shell(tool)["decision"] == "ALLOW", shell(tool)


def test_spec_lock_stops_the_shell_once_product_files_changed(repo):
    lock("spec: timetable fix")
    with open("sneaky.ts", "w") as fh:
        fh.write("x\n")
    for tool in ("Bash", "PowerShell"):
        assert shell(tool)["decision"] == "DENY", shell(tool)
    assert shell(cmd="git status")["decision"] == "ALLOW"     # still able to look


def test_dirt_that_was_there_before_the_lock_does_not_stop_planning(repo):
    with open("already-here.ts", "w") as fh:
        fh.write("x\n")
    lock("spec: timetable fix")
    assert shell()["decision"] == "ALLOW", shell()


def test_revise_to_a_build_contract_opens_product_edits(repo):
    lock("spec: timetable fix")
    out = lock("timetable shows the right week", opener=donectl.revise)
    assert out["version"] == 2, out
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "ALLOW"


def test_build_contract_is_unchanged(repo):
    lock("timetable shows the right week")
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "ALLOW"


def _strip_to_old_lock(contract_path):
    """What an older donectl wrote: a lock with neither `kind` nor `product_dirt`."""
    p = os.path.join(os.path.dirname(contract_path), "lock.json")
    lk = json.load(open(p))
    lk.pop("kind", None)
    lk.pop("product_dirt", None)
    json.dump(lk, open(p, "w"), indent=2)


def test_locks_made_before_this_rule_keep_working(repo):
    out, rc = donectl.start("build timetable")
    assert rc == 0, out
    c = json.load(open(out["contract_path"]))
    c["kind"] = "spec"      # free-form metadata an older donectl accepted and ignored
    c["criteria"] = [{"id": "C1", "text": "holds", "recipe": "true"}]
    json.dump(c, open(out["contract_path"], "w"), indent=2)
    assert donectl.lock()[1] == 0
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "ALLOW"


def test_an_old_planning_lock_is_not_changed_under_its_owner(repo):
    out = lock("spec: timetable fix")
    _strip_to_old_lock(out["contract_path"])
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "ALLOW"


def test_a_draft_opened_by_an_older_donectl_is_covered_when_locked(repo):
    out, rc = donectl.start("spec: timetable fix")
    assert rc == 0, out
    c = json.load(open(out["contract_path"]))
    c.pop("kind", None)
    c["criteria"] = [{"id": "C1", "text": "holds", "recipe": "true"}]
    json.dump(c, open(out["contract_path"], "w"), indent=2)
    assert donectl.lock()[1] == 0
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "DENY"


def test_unmeasured_dirt_counts_as_changed(repo):
    with open("already-here.ts", "w") as fh:
        fh.write("x\n")
    lock("spec: timetable fix")
    real = donectl.identity

    def blind(cwd=None):
        ident = dict(real(cwd))
        ident["dirty_product_measured"] = False      # git status failed; the fallback count stays
        return ident
    donectl.identity = blind
    try:
        r = shell()
        assert r["decision"] == "DENY" and "could not count" in r["reason"], r
        assert "files changed since" not in r["reason"], r
    finally:
        donectl.identity = real


def test_a_failed_count_at_lock_time_is_not_a_baseline(repo):
    real = donectl.identity

    def fallback(cwd=None):
        ident = dict(real(cwd))
        ident["dirty_count_product"], ident["dirty_product_measured"] = ident["dirty_count"], False
        return ident
    out, _ = donectl.start("spec: timetable fix")
    c = json.load(open(out["contract_path"]))
    c["criteria"] = [{"id": "C1", "text": "holds", "recipe": "true"}]
    json.dump(c, open(out["contract_path"], "w"), indent=2)
    donectl.identity = fallback
    try:
        assert donectl.lock()[1] == 0
    finally:
        donectl.identity = real
    with open("product.ts", "w") as fh:
        fh.write("x\n")
    assert shell()["decision"] == "DENY", shell()


def _hook(tool, path, payload_cwd, process_cwd):
    """Run this checkout's real hook the way Claude Code does, from a chosen process folder."""
    harness = os.path.dirname(os.path.dirname(os.path.abspath(donectl.__file__)))
    home = tempfile.mkdtemp(prefix="gate-home-")
    try:
        dst = os.path.join(home, ".claude", "skills", "done-harness")
        os.makedirs(dst)
        for d in ("scripts", "install"):
            shutil.copytree(os.path.join(harness, d), os.path.join(dst, d),
                            ignore=shutil.ignore_patterns("__pycache__"))
        key = "notebook_path" if tool == "NotebookEdit" else "file_path"
        return subprocess.run(
            [sys.executable, os.path.join(dst, "install", "done_mutation_gate.py")],
            input=json.dumps({"tool_name": tool, "cwd": payload_cwd, "tool_input": {key: path}}),
            cwd=process_cwd, capture_output=True, text=True,
            env=dict(os.environ, HOME=home, USERPROFILE=home))
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_a_relative_path_is_judged_where_the_tool_writes_it(repo):
    root = os.getcwd()
    done = donectl.done_root(donectl.identity())
    for setup in (lambda: None, lambda: lock("spec: timetable fix")):    # no contract, planning lock
        setup()
        for tool in EDIT_TOOLS:
            assert _hook(tool, "product.ts", root, done).returncode == 2, tool
            assert _hook(tool, os.path.join("src", "product.ts"), root, done).returncode == 2, tool
        p = _hook("Write", os.path.join(".claude", "done", "spm", "spec.md"), root, tempfile.gettempdir())
        assert p.returncode == 0, p.stderr


def test_another_project_gets_the_same_answer_however_the_path_is_written(repo):
    """Phill, 15/12/2026: a plan file in any project may be written; its product code may not."""
    root = os.getcwd()
    other = os.path.join(os.path.dirname(os.path.realpath(root)), "other-project")
    subprocess.run(["git", "init", "-q", other], check=True)
    p = subprocess.run([sys.executable, os.path.abspath(donectl.__file__), "init", "--authorised-by", "test"],
                       cwd=other, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    lock("spec: timetable fix")
    up = os.path.relpath(other, os.path.realpath(root))
    for tool in EDIT_TOOLS:
        for base in (up, other):
            for process_cwd in (root, donectl.done_root(donectl.identity()), tempfile.gettempdir()):
                plan = _hook(tool, os.path.join(base, ".claude", "done", "plan.md"), root, process_cwd)
                assert plan.returncode == 0, (tool, base, process_cwd, plan.stderr)
                for product in ("product.ts", os.path.join(".claude", "done", "..", "..", "product.ts")):
                    p = _hook(tool, os.path.join(base, product), root, process_cwd)
                    assert p.returncode == 2, (tool, base, process_cwd, product)


def test_the_hook_message_fits_the_state(repo):
    root = os.getcwd()
    p = _hook("Edit", os.path.join(root, "product.ts"), root, root)
    assert p.returncode == 2 and "until the contract is LOCKED" in p.stderr, p.stderr
    lock("spec: timetable fix")
    p = _hook("Edit", os.path.join(root, "product.ts"), root, root)
    assert p.returncode == 2 and "planning lock" in p.stderr, p.stderr
    assert "until the contract is LOCKED" not in p.stderr, p.stderr


def test_the_way_out_works_after_product_files_changed(repo):
    lock("spec: timetable fix")
    with open("sneaky.ts", "w") as fh:
        fh.write("x\n")
    cmd = '"%s" "%s" revise "build the timetable"' % (
        sys.executable.replace("\\", "/"), os.path.abspath(donectl.__file__).replace("\\", "/"))
    assert shell(cmd=cmd)["decision"] == "ALLOW", shell(cmd=cmd)


def test_a_goal_that_only_mentions_spec_is_a_build(repo):
    lock("update the spec: page copy")
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "ALLOW"


def test_removing_the_kind_after_the_lock_does_not_open_the_gate(repo):
    out = lock("spec: timetable fix")
    c = json.load(open(out["contract_path"]))
    c.pop("kind", None)
    c["goal"] = "build it"
    json.dump(c, open(out["contract_path"], "w"), indent=2)
    assert edit("Write", os.path.join(os.getcwd(), "product.ts"))["decision"] == "DENY"


def test_the_first_refusal_names_the_next_step(repo):
    r = edit("Write", os.path.join(os.getcwd(), "product.ts"))
    assert r["decision"] == "DENY"
    assert "spm" in r["reason"] and "handoff" in r["reason"], r
    donectl.start("spec: timetable fix")      # a draft exists: the advice to start afresh is gone
    r = edit("Write", os.path.join(os.getcwd(), "product.ts"))
    assert r["decision"] == "DENY" and "spm skill" not in r["reason"], r


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    home, cwd, failed = os.environ.get("HOME"), os.getcwd(), 0
    for name, fn in tests:
        tmp = tempfile.mkdtemp(prefix="donectl-spec-test-")
        try:
            fn(make_repo(tmp))
            print(f"PASS {name}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}\n{traceback.format_exc()}")
        finally:
            os.chdir(cwd)
            if home is not None:
                os.environ["HOME"] = home
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
