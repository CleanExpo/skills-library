"""CLI and real-adapter tests: fake git/gh/room-cli binaries on PATH record exact argv; the real
Env builds every command. Also the capped review script, the tick lock across processes, and the
founder-only commands refusing without a terminal.
"""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("CONVEYOR_SCRIPTS", HERE.parent / "scripts"))
sys.path.insert(0, str(SCRIPTS))
import conveyor as C  # noqa: E402

H = "4" * 40
BR = "fix/cli"


def write_exe(path, body):
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.argv_log = self.root / "argv.log"
        self.env = dict(os.environ, CONVEYOR_STATE=str(self.state))

    def tearDown(self):
        self.t.cleanup()

    def cli(self, *args, stdin=None, env=None):
        return subprocess.run([sys.executable, str(SCRIPTS / "conveyor.py"), *args], env=env or self.env,
                              capture_output=True, text=True, input=stdin)

    def seed_item(self, **kw):
        q = {"items": [C.new_item(BR, str(self.root / "wt"), "thr_x", **kw)], "meta": {}}
        (self.state / "queue.json").write_text(json.dumps(q))


class RealEnvArgv(Tmp):
    def test_push_and_dispatch_argv_from_the_real_adapter(self):
        log = self.argv_log
        (self.root / "wt").mkdir()
        write_exe(self.bin / "git", f'echo "git $*" >> {log}\nexit 0\n')
        write_exe(self.bin / "gh", f'echo "gh $*" >> {log}\nexit 0\n')
        gate = self.root / "gate.py"
        gate.write_text(f"import sys\nopen({str(log)!r}, 'a').write('gate ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                        f"print('PR_RELEASE_GATE_PASS head={H} reviewer=x')\n")
        old_path, old_state, old_gate = os.environ["PATH"], C.STATE, C.GATE
        os.environ["PATH"] = f"{self.bin}:{old_path}"
        C.STATE, C.GATE = self.state, str(gate)
        try:
            env = C.Env()
            env.mode = "live"
            self.seed_item(stage="pushing", head=H)
            rc, _ = C.tick(env, quiet=True)
        finally:
            os.environ["PATH"], C.STATE, C.GATE = old_path, old_state, old_gate
        self.assertEqual(rc, 0)
        lines = log.read_text().splitlines()
        wt = str(self.root / "wt")
        self.assertIn(f"git -C {wt} push -u origin {BR}", lines)
        self.assertIn(f"gh workflow run ci.yml --ref {BR}", lines)
        self.assertIn(f"gh workflow run security.yml --ref {BR}", lines)
        self.assertLess(lines.index("gate verify"), lines.index(f"git -C {wt} push -u origin {BR}"))
        self.assertFalse([l for l in lines if "--force" in l or " -f " in l or "merge" in l or " ready" in l], lines)
        self.assertEqual(json.loads((self.state / "queue.json").read_text())["items"][0]["stage"], "ci")


class LockAcrossProcesses(Tmp):
    def test_second_tick_process_is_refused_while_one_holds_the_lock(self):
        self.seed_item()
        fh = open(self.state / "tick.lock", "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            r = self.cli("tick")
            rq = self.cli("tick", "--quiet")
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("refused", r.stdout)
        self.assertEqual(rq.returncode, 0)
        self.assertEqual(rq.stdout, "", "a refused quiet tick stays silent")
        self.assertIn("tick refused", (self.state / "logs/conveyor.log").read_text())


class FounderOnly(Tmp):
    def test_signoff_refuses_without_a_terminal(self):
        self.seed_item(holds=["founder-signoff:copy"], head=H)
        r = self.cli("signoff", BR, "looks good", stdin=BR + "\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("real terminal", r.stdout + r.stderr)
        self.assertFalse((self.state / "signoffs.json").exists())

    def test_hold_drop_refuses_without_a_terminal(self):
        self.seed_item(holds=["prod-lockout-check"])
        r = self.cli("hold", "drop", BR, "prod-lockout-check")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(json.loads((self.state / "queue.json").read_text())["items"][0]["holds"], ["prod-lockout-check"])

    def test_set_cannot_change_stage_or_holds(self):
        self.seed_item()
        for key in ("stage", "holds"):
            r = self.cli("set", BR, key, "ready-to-open")
            self.assertNotEqual(r.returncode, 0)
        self.assertEqual(json.loads((self.state / "queue.json").read_text())["items"][0]["stage"], "waiting-builder")

    def test_mode_defaults_to_dry_run(self):
        self.assertEqual(self.cli("mode").stdout.strip(), "dry-run")


class CappedReviewScript(Tmp):
    def run_script(self, usage, probe_ok=True):
        probe = self.root / "probe.py"
        probe.write_text(f"import sys\n{'print(%r)' % usage if probe_ok else 'sys.exit(1)'}\n")
        reviewer = self.root / "reviewer.py"
        reviewer.write_text(f"import os\nopen({str(self.argv_log)!r}, 'a').write('REVIEWER RAN budget=' + "
                            f"os.environ.get('PR_GATE_DIFF_BUDGET_CHARS', '') + ' paid=' + os.environ.get('PR_GATE_OPENROUTER_PAID_APPROVAL', '') + '\\n')\n")
        (self.state / "or-baseline-usd.txt").write_text("100.0\n")
        env = dict(self.env, CONVEYOR_SPEND_PROBE=str(probe), CONVEYOR_REVIEWER=str(reviewer))
        return subprocess.run(["/bin/bash", str(SCRIPTS / "capped_review.sh"), "b.md", "a" * 40, H, str(self.root), "o.json"],
                              env=env, capture_output=True, text=True)

    def ran(self):
        return self.argv_log.exists() and "REVIEWER RAN" in self.argv_log.read_text()

    def test_refuses_near_the_cap(self):
        r = self.run_script("118.6")
        self.assertEqual(r.returncode, 4, r.stdout)
        self.assertFalse(self.ran())

    def test_runs_under_the_cap(self):
        r = self.run_script("110.0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.ran())
        self.assertIn("budget=900000 paid=founder-20261019-cap20", self.argv_log.read_text())

    def test_failed_probe_refuses_to_spend(self):
        r = self.run_script("0", probe_ok=False)
        self.assertEqual(r.returncode, 5)
        self.assertFalse(self.ran())


if __name__ == "__main__":
    unittest.main()
