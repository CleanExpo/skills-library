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
            c["criteria"][0]["recipe"] = "true"
            json.dump(c, open(p, "w"), indent=2)
        return st

    donectl.status = status_then_edit
    try:
        out, rc = donectl.verify()
    finally:
        donectl.status = real_status
    assert rc != 0 and out["verification_status"] != "PASS", out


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
    marker = os.path.join(repo, "..", "sibling-ran")
    wdir = legacy_locked(repo)
    path = os.path.join(wdir, "contract.json")
    c = json.load(open(path))
    c["criteria"].insert(0, {"id": "C0", "text": "sibling", "recipe": "touch %s" % marker})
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
