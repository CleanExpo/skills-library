"""Controls for a locked contract whose criteria are malformed (UNI-4034, 15/12/2026).

TradeHall carries 13 contracts locked by an older donectl, where each recipe is an object
({"run", "expect_exit", "expect_stdout_contains", "timeout_s"}) rather than a command string.
The current `lock` refuses that shape, but nothing re-checked it on a contract that was
ALREADY locked: `status` crashed with AttributeError inside recipe_pins, and so did every
command that reads status. A crashing gate gives no readable answer. These tests prove each
reader now returns a clean, fail-closed refusal with contract_status INVALID.

Plain Python, the same way test_donectl_verify.py runs:
    python3 skills/done-harness/scripts/test_donectl_invalid_recipe.py   (exit 1 on any failure)
"""
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import donectl  # noqa: E402
from test_donectl_verify import git, make_repo  # noqa: E402

LEGACY_RECIPE = {"run": "true", "expect_exit": 0, "expect_stdout_contains": "PASS", "timeout_s": 60}


def legacy_locked(repo, recipe=LEGACY_RECIPE):
    """Lock a valid contract, then rewrite it the way an older donectl left it on disk:
    an object recipe, a lock whose digest matches those bytes, and no recipe_pins."""
    out, rc = donectl.start("legacy contract")
    assert rc == 0, out
    path = out["contract_path"]
    wdir = os.path.dirname(path)
    c = json.load(open(path))
    c["criteria"] = [{"id": "C1", "text": "C1 holds", "recipe": "true", "required": True}]
    json.dump(c, open(path, "w"), indent=2)
    out, rc = donectl.lock()
    assert rc == 0, out
    c = json.load(open(path))
    c["criteria"][0]["recipe"] = recipe
    json.dump(c, open(path, "w"), indent=2)
    lp = os.path.join(wdir, "lock.json")
    lk = json.load(open(lp))
    lk["contract_digest"] = donectl.digest(c)
    lk.pop("recipe_pins", None)
    json.dump(lk, open(lp, "w"), indent=2)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "legacy contract")
    return wdir


def test_control_a_string_recipe_still_locks(repo):
    legacy_locked(repo, recipe="true")
    assert donectl.status()["contract_status"] == "LOCKED"


def test_status_reports_invalid_not_a_crash(repo):
    legacy_locked(repo)
    st = donectl.status()
    assert st["contract_status"] == "INVALID", st
    assert any("recipe must be a shell command string" in r for r in st["reasons"]), st


def test_integrity_is_invalid(repo):
    legacy_locked(repo)
    out, rc = donectl.integrity()
    assert rc == 1 and out["integrity"] == "INVALID", out


def test_verify_refuses_and_runs_nothing(repo):
    legacy_locked(repo)
    out, rc = donectl.verify()
    assert rc == 1 and out["verification_status"] == "BLOCKED", out
    assert out.get("contract_status") == "INVALID", out


def test_relock_refuses_cleanly(repo):
    legacy_locked(repo)
    out, rc = donectl.lock()
    assert rc != 0 and out.get("error"), out


def test_first_lock_refuses_a_hand_edited_object_recipe(repo):
    out, rc = donectl.start("hand edited")
    assert rc == 0, out
    path = out["contract_path"]
    c = json.load(open(path))
    c["criteria"] = [{"id": "C1", "text": "C1 holds", "recipe": dict(LEGACY_RECIPE)}]
    json.dump(c, open(path, "w"), indent=2)
    out, rc = donectl.lock()
    assert rc == 2 and "recipe must be a shell command string" in out.get("error", ""), out
    assert not os.path.exists(os.path.join(os.path.dirname(path), "lock.json"))


def _draft(criteria):
    out, rc = donectl.start("review r1")
    assert rc == 0, out
    path = out["contract_path"]
    c = json.load(open(path))
    c["criteria"] = criteria
    json.dump(c, open(path, "w"), indent=2)
    return path


def test_a_non_boolean_required_is_refused_at_lock(repo):
    # Review r1 P1: required={} was coerced to False, so a failing check read as optional.
    for bad in ({}, None, "yes", 1):
        _draft([{"id": "C1", "text": "one", "recipe": "true"},
                {"id": "C2", "text": "two", "recipe": "false", "required": bad}])
        out, rc = donectl.lock()
        assert rc == 2 and "required" in out.get("error", ""), (bad, out)
        shutil.rmtree(os.path.join(repo, ".claude", "done", "work"), ignore_errors=True)
        os.makedirs(os.path.join(repo, ".claude", "done", "work"), exist_ok=True)
        for f in ("ACTIVE.json",):
            p = os.path.join(repo, ".claude", "done", f)
            if os.path.exists(p):
                os.remove(p)


def test_a_legacy_lock_with_a_non_boolean_required_is_invalid(repo):
    legacy_locked(repo, recipe="true")
    st = donectl.status()
    wdir = os.path.join(repo, ".claude", "done", "work", st["work_id"])
    path = os.path.join(wdir, "contract.json")
    c = json.load(open(path))
    c["criteria"][0]["required"] = {}
    json.dump(c, open(path, "w"), indent=2)
    lp = os.path.join(wdir, "lock.json")
    lk = json.load(open(lp))
    lk["contract_digest"] = donectl.digest(c)
    json.dump(lk, open(lp, "w"), indent=2)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "legacy required")
    assert donectl.status()["contract_status"] == "INVALID"
    out, rc = donectl.verify()
    assert rc == 1 and out["verification_status"] == "BLOCKED", out


def test_explicit_boolean_required_still_locks(repo):
    _draft([{"id": "C1", "text": "one", "recipe": "true", "required": True},
            {"id": "C2", "text": "two", "recipe": "true", "required": False}])
    out, rc = donectl.lock()
    assert rc == 0, out


def test_contract_edited_between_status_and_verify_cannot_pass(repo):
    # Review r1 P1: verify validated one read of contract.json and ran a second read.
    marker = os.path.join(os.path.dirname(repo), "race-ran")
    _draft([{"id": "C1", "text": "one", "recipe": "false"}])
    out, rc = donectl.lock()
    assert rc == 0, out
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "contract")
    real_status = donectl.status

    def status_then_edit(cwd=None):
        st = real_status(cwd)
        # Edit only after the status read that _verify itself trusts, the window the
        # reviewer reproduced with a line trace.
        if st.get("work_id") and sys._getframe(1).f_code.co_name == "_verify":
            p = os.path.join(repo, ".claude", "done", "work", st["work_id"], "contract.json")
            c = json.load(open(p))
            c["criteria"][0]["recipe"] = "touch %s" % shlex.quote(marker)
            json.dump(c, open(p, "w"), indent=2)
        return st

    donectl.status = status_then_edit
    try:
        out, rc = donectl.verify()
    finally:
        donectl.status = real_status
    assert rc != 0 and out["verification_status"] == "BLOCKED", out
    assert not os.path.exists(marker), "the edited recipe ran"


def test_relock_refuses_a_lock_agreed_for_another_identity(repo):
    # Review r1 P1: status said DRAFT but lock said LOCKED for the same files.
    _draft([{"id": "C1", "text": "one", "recipe": "true"}])
    out, rc = donectl.lock()
    assert rc == 0, out
    st = donectl.status()
    lp = os.path.join(repo, ".claude", "done", "work", st["work_id"], "lock.json")
    lk = json.load(open(lp))
    lk["identity_key"] = "other-branch@/elsewhere"
    json.dump(lk, open(lp, "w"), indent=2)
    assert donectl.status()["contract_status"] == "DRAFT"
    out, rc = donectl.lock()
    assert rc != 0 and out.get("contract_status") != "LOCKED", out


def test_lock_refuses_a_null_criterion_without_crashing(repo):
    _draft([None])
    out, rc = donectl.lock()
    assert rc == 2 and out.get("error"), out


def test_verify_runs_no_sibling_recipe_on_an_invalid_contract(repo):
    marker = os.path.join(os.path.dirname(repo), "sibling ran")
    wdir = legacy_locked(repo)
    path = os.path.join(wdir, "contract.json")
    c = json.load(open(path))
    c["criteria"].insert(0, {"id": "C0", "text": "sibling", "recipe": "touch %s" % shlex.quote(marker)})
    json.dump(c, open(path, "w"), indent=2)
    lp = os.path.join(wdir, "lock.json")
    lk = json.load(open(lp))
    lk["contract_digest"] = donectl.digest(c)
    json.dump(lk, open(lp, "w"), indent=2)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "sibling")
    out, rc = donectl.verify()
    assert rc == 1 and not os.path.exists(marker), out


def test_explain_survives_an_object_text(repo):
    wdir = legacy_locked(repo)
    path = os.path.join(wdir, "contract.json")
    c = json.load(open(path))
    c["criteria"][0]["text"] = {"en": "C1 holds"}
    json.dump(c, open(path, "w"), indent=2)
    lp = os.path.join(wdir, "lock.json")
    lk = json.load(open(lp))
    lk["contract_digest"] = donectl.digest(c)
    json.dump(lk, open(lp, "w"), indent=2)
    out, rc = donectl.explain()
    assert "INVALID" in "\n".join(out.get("plain", [])), out


def _legacy_with(repo, mutate):
    """A locked contract whose bytes an older donectl left, re-signed as it would have."""
    wdir = legacy_locked(repo, recipe="true")
    path = os.path.join(wdir, "contract.json")
    c = json.load(open(path))
    mutate(c)
    json.dump(c, open(path, "w"), indent=2)
    lp = os.path.join(wdir, "lock.json")
    lk = json.load(open(lp))
    lk["contract_digest"] = donectl.digest(c)
    json.dump(lk, open(lp, "w"), indent=2)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "legacy")
    return wdir


# --- Review r2, kind A: a field some reader uses was not type-checked by the validator.
def test_every_criterion_field_read_is_in_the_typed_table(repo):
    src = open(donectl.__file__).read()
    read = set(re.findall(r'\bc\.get\("([a-z_]+)"', src)) | set(re.findall(r'\bc\["([a-z_]+)"\]', src))
    missing = read - set(donectl.CRITERION_FIELDS)
    assert not missing, "criterion fields read but never validated: %s" % sorted(missing)


def test_an_object_oracle_is_refused_and_a_legacy_one_is_invalid(repo):
    _draft([{"id": "C1", "text": "check", "oracle": {"description": "manual"}}])
    out, rc = donectl.lock()
    assert rc == 2 and "oracle" in out.get("error", ""), out


def test_a_legacy_object_oracle_is_invalid_and_explain_survives(repo):
    def m(c):
        c["criteria"][0].pop("recipe")
        c["criteria"][0]["oracle"] = {"description": "manual"}
    _legacy_with(repo, m)
    assert donectl.status()["contract_status"] == "INVALID"
    out, rc = donectl.verify()
    assert rc == 1 and out["verification_status"] == "BLOCKED", out
    donectl.explain()


def test_a_prose_oracle_still_locks_and_stays_unproven(repo):
    _draft([{"id": "C1", "text": "check", "oracle": "a person reads the page"}])
    out, rc = donectl.lock()
    assert rc == 0, out


def test_lock_refuses_a_scalar_collection_and_an_unhashable_id(repo):
    for crit in (1, [{"id": [], "text": "t", "recipe": "true"}]):
        _draft(crit)
        out, rc = donectl.lock()
        assert rc == 2 and out.get("error"), (crit, out)


def test_explain_on_a_legacy_null_row(repo):
    _legacy_with(repo, lambda c: c["criteria"].append(None))
    assert donectl.status()["contract_status"] == "INVALID"
    out, rc = donectl.explain()
    assert "INVALID" in "\n".join(out.get("plain", [])), out


# --- Review r2, kind B: whether a lock authorises this run was decided once, by truthiness.
def test_a_null_or_empty_identity_key_does_not_authorise(repo):
    for bad in (None, ""):
        wdir = legacy_locked(repo, recipe="true")
        lp = os.path.join(wdir, "lock.json")
        lk = json.load(open(lp))
        lk["identity_key"] = bad
        json.dump(lk, open(lp, "w"), indent=2)
        assert donectl.status()["contract_status"] == "DRAFT", bad
        out, rc = donectl.lock()
        assert rc != 0, (bad, out)
        out, rc = donectl.verify()
        assert rc == 1 and out["verification_status"] == "BLOCKED", (bad, out)
        shutil.rmtree(os.path.join(repo, ".claude", "done", "work"))
        os.makedirs(os.path.join(repo, ".claude", "done", "work"))
        a = os.path.join(repo, ".claude", "done", "ACTIVE.json")
        if os.path.exists(a):
            os.remove(a)


def _verify_with_recipe_that(repo, action):
    _draft([{"id": "C1", "text": "one", "recipe": action}])
    out, rc = donectl.lock()
    assert rc == 0, out
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "contract")
    return donectl.verify()


def test_a_lock_identity_changed_mid_run_cannot_pass(repo):
    edit = ("import json,glob; p=glob.glob('.claude/done/work/*/lock.json')[0]; "
            "d=json.load(open(p)); d['identity_key']='other@/elsewhere'; json.dump(d,open(p,'w'))")
    # Quote the interpreter: the Mini's CI mirror runs it from a path with spaces (UNI-4051).
    out, rc = _verify_with_recipe_that(repo, "%s -c %s" % (shlex.quote(sys.executable), shlex.quote(edit)))
    assert rc == 1 and out["verification_status"] == "BLOCKED", out


def test_a_revise_mid_run_cannot_pass(repo):
    # Recipes run with the OS account's home, not the test's; pin HOME so the nested
    # revise contends for the same writer lock this process uses (review r4 P2, and the
    # CI mirror, where the account home is sealed).
    home = os.environ["HOME"]
    cmd = "HOME=%s %s %s revise 'second goal'" % (
        shlex.quote(home), shlex.quote(sys.executable), shlex.quote(donectl.__file__))
    out, rc = _verify_with_recipe_that(repo, cmd)
    assert out["matrix"][0]["exit_code"] == 0, out["matrix"][0].get("output_tail")
    assert donectl.status().get("work_id") != out["work_id"], "revise opened no new item"
    assert rc == 1 and out["verification_status"] == "BLOCKED", out


def _verify_with_tree_change_during_lock_wait(repo, change):
    # Review r3 P1: verify measured HEAD and dirt, then waited for the writer lock to
    # publish. A change landing in that wait was not seen. Simulate it deterministically:
    # make the change the moment _verify asks for the lock, then let it take the lock.
    product = os.path.join(repo, "product.txt")
    open(product, "w").write("one\n")
    _draft([{"id": "C1", "text": "one", "recipe": "true"}])
    out, rc = donectl.lock()
    assert rc == 0, out
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "contract")
    real = donectl._contract_lock

    def change_then_lock(cwd=None):
        if sys._getframe(1).f_code.co_name == "_verify":
            change(repo, product)
        return real(cwd)

    donectl._contract_lock = change_then_lock
    try:
        return donectl.verify()
    finally:
        donectl._contract_lock = real


def test_an_edit_during_the_publish_lock_wait_cannot_pass(repo):
    def edit(repo, product):
        open(product, "w").write("two\n")
    out, rc = _verify_with_tree_change_during_lock_wait(repo, edit)
    assert rc == 1 and out["verification_status"] == "BLOCKED", out


def test_a_commit_during_the_publish_lock_wait_cannot_pass(repo):
    def commit(repo, product):
        open(product, "w").write("two\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "moved")
    out, rc = _verify_with_tree_change_during_lock_wait(repo, commit)
    assert rc == 1 and out["verification_status"] == "BLOCKED", out


def test_control_no_change_during_the_publish_lock_wait_passes(repo):
    out, rc = _verify_with_tree_change_during_lock_wait(repo, lambda r, p: None)
    assert rc == 0 and out["verification_status"] == "PASS", out


def test_explain_does_not_crash(repo):
    legacy_locked(repo)
    out, rc = donectl.explain()
    text = "\n".join(out.get("plain", []))
    assert "INVALID" in text, out


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    home, cwd, failed = os.environ.get("HOME"), os.getcwd(), 0
    for name, fn in tests:
        tmp = tempfile.mkdtemp(prefix="donectl-invalid-test-")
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
