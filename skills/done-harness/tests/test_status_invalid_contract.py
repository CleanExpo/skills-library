"""UNI-3504: a contract whose recipe is not a text command must be reported, not crash.

Measured 21/11/2026: TradeHall contracts written by older tooling hold `"recipe": {...}`.
`status` read them before any shape check and raised AttributeError in `_c_recipe`, so
the mutation gate failed closed with "the gate could not decide" and never said which
file was wrong. `lock` had its own copy of the criterion rules that skipped the recipe
type check, so the rule had two owners and one of them was incomplete.

These tests rebuild that case in a throwaway repository: a contract locked the legacy
way (a lock written by hand, with no recipe pins) whose criterion recipe is an object.

Run:  python skills/done-harness/tests/test_status_invalid_contract.py   (exit 1 on any failure)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
DONECTL = os.path.join(SCRIPTS, "donectl.py")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)
import donectl  # noqa: E402
from test_fail_closed import ESTATE, make_repo, sh  # noqa: E402

OBJECT_RECIPE = {"run": "npm test", "cwd": "."}
WANT = "recipe must be a shell command string"


class InvalidContractIsNamedNotCrashed(unittest.TestCase):
    def setUp(self):
        self.made = []
        self.home = tempfile.mkdtemp(prefix="done-home-")
        self.made.append(self.home)
        self.env = dict(os.environ, HOME=self.home, USERPROFILE=self.home)
        self._old = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        os.environ["HOME"] = os.environ["USERPROFILE"] = self.home
        self.r = make_repo(ESTATE)
        self.made.append(self.r)
        p = sh([sys.executable, DONECTL, "init", "--authorised-by", "UNI-3504 test"], self.r, self.env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = json.loads(sh([sys.executable, DONECTL, "start", "invalid recipe test"],
                            self.r, self.env).stdout)
        self.contract_path = out["contract_path"]
        self.wdir = os.path.dirname(self.contract_path)

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for d in self.made:
            shutil.rmtree(d, ignore_errors=True)

    def _write_criteria(self, criteria):
        with open(self.contract_path) as f:
            c = json.load(f)
        c["criteria"] = criteria
        with open(self.contract_path, "w") as f:
            json.dump(c, f)
        return c

    def _legacy_locked_object_recipe(self):
        """Lock a valid contract, then swap in an object recipe and re-bind the lock's digest,
        as a legacy lock with no recipe pins would be."""
        self._write_criteria([{"id": "C1", "text": "holds", "recipe": "true"}])
        lk = sh([sys.executable, DONECTL, "lock"], self.r, self.env)
        self.assertEqual(lk.returncode, 0, lk.stdout + lk.stderr)
        c = self._write_criteria([{"id": "C1", "text": "holds", "recipe": OBJECT_RECIPE}])
        lock_path = os.path.join(self.wdir, "lock.json")
        with open(lock_path) as f:
            lock = json.load(f)
        lock["contract_digest"] = donectl.digest(c)
        lock.pop("recipe_pins", None)
        with open(lock_path, "w") as f:
            json.dump(lock, f)

    def test_positive_control_valid_lock_is_locked(self):
        self._write_criteria([{"id": "C1", "text": "holds", "recipe": "true"}])
        lk = sh([sys.executable, DONECTL, "lock"], self.r, self.env)
        self.assertEqual(lk.returncode, 0, lk.stdout + lk.stderr)
        self.assertEqual(donectl.status(self.r)["contract_status"], "LOCKED")

    def test_status_names_the_invalid_contract(self):
        self._legacy_locked_object_recipe()
        st = donectl.status(self.r)
        self.assertEqual(st["contract_status"], "INVALID", st)
        joined = " ".join(st["reasons"])
        self.assertIn(WANT, joined)
        self.assertIn("C1", joined)
        self.assertIn("contract.json", joined)

    def test_preflight_denies_with_the_reason(self):
        self._legacy_locked_object_recipe()
        res = donectl.preflight("Edit", {"file_path": os.path.join(self.r, "a.txt")}, self.r)
        self.assertEqual(res["decision"], "DENY", res)
        self.assertIn(WANT, res["reason"])

    def test_hook_denies_with_the_reason_not_could_not_decide(self):
        self._legacy_locked_object_recipe()
        # The hook loads donectl from ~/.claude/skills; give the throwaway home this
        # checkout's copy, so the test exercises the code under review.
        dest = os.path.join(self.home, ".claude", "skills", "done-harness", "scripts")
        os.makedirs(dest)
        shutil.copy2(DONECTL, dest)
        hook = os.path.join(os.path.dirname(HERE), "install", "done_mutation_gate.py")
        payload = {"tool_name": "Edit", "cwd": self.r,
                   "tool_input": {"file_path": os.path.join(self.r, "a.txt")}}
        p = sh([sys.executable, hook], self.r, self.env, json.dumps(payload))
        msg = p.stdout + p.stderr
        self.assertEqual(p.returncode, 2, msg)
        self.assertIn(WANT, msg)
        self.assertNotIn("could not decide", msg)

    def test_verify_is_blocked_not_crashed(self):
        self._legacy_locked_object_recipe()
        sh(["git", "add", "-A"], self.r)
        sh(["git", "commit", "-q", "-m", "tree"], self.r)
        out, rc = donectl.verify(self.r)
        self.assertEqual(rc, 1, out)
        self.assertEqual(out["verification_status"], "BLOCKED", out)

    def test_lock_refuses_an_object_recipe(self):
        self._write_criteria([{"id": "C1", "text": "holds", "recipe": OBJECT_RECIPE}])
        lk = sh([sys.executable, DONECTL, "lock"], self.r, self.env)
        self.assertEqual(lk.returncode, 2, lk.stdout + lk.stderr)
        self.assertIn(WANT, lk.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.wdir, "lock.json")))


if __name__ == "__main__":
    res = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if res.wasSuccessful() else 1)
