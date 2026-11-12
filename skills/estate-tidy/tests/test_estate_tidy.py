#!/usr/bin/env python3
"""Regression tests for estate-tidy's destructive steps and its installer.

Each test plants the input an independent review (Codex, 01/11/2026, head 640da9de) used to
show data loss, then asserts the data survives:
  - temp sweep through a symlinked scratch root deleted the link target's files;
  - a listening service run from /tmp was classified throwaway and SIGKILLed mid-write;
  - a sessions-mode file with a newline injected a second ExecStart into a root unit;
  - an installer destination that was a symlink overwrote the file it pointed at.
Also runs the script's own --selftest so CI exercises it on every change.
"""
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


et = load("estate_tidy_under_test", HERE / "estate_tidy.py")
inst = load("install_estate_tidy_under_test", HERE / "install" / "install_estate_tidy.py")
HOUR = 3600


def aged(path, hours):
    t = time.time() - hours * HOUR
    os.utime(path, (t, t))


class CanonicalScript(unittest.TestCase):
    def test_optional_paths_preserve_precedence_and_propagate_other_errors(self):
        from unittest.mock import Mock, patch
        denied = Mock(); denied.exists.side_effect = PermissionError("other account")
        missing = Mock(); missing.exists.return_value = False
        available = Mock(); available.exists.return_value = True
        with patch.object(inst, "_CANON", [denied, missing, available]):
            self.assertIs(inst.canonical_script(), available)
        with patch.object(inst, "_CANON", [denied, missing]):
            self.assertEqual(inst.canonical_script(), inst.HERE / "estate_tidy.py")
        broken = Mock(); broken.exists.side_effect = OSError("I/O error")
        with patch.object(inst, "_CANON", [broken]):
            with self.assertRaises(OSError):
                inst.canonical_script()


class TempSweep(unittest.TestCase):
    def run_gc(self, roots):
        saved = et.tmp_roots
        et.tmp_roots = lambda R: roots
        try:
            R = types.SimpleNamespace(machine="macbook", dry=False, agent=None, report={"disk_actions": []})
            et.tmp_gc(R)
            return R.report["disk_actions"][-1]
        finally:
            et.tmp_roots = saved

    def test_symlinked_root_is_not_followed(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d, "owner-data")
            target.mkdir()
            keep = target / "owner-data.txt"
            keep.write_text("not scratch")
            aged(keep, 72)
            link = Path(d, "claude-review-link")
            link.symlink_to(target, target_is_directory=True)
            self.run_gc([(link, 24 * HOUR)])
            self.assertTrue(keep.exists(), "file behind a symlinked temp root was deleted")

    def test_real_root_still_swept(self):
        # positive control: the sweep still deletes old scratch under a real root
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "claude-real")
            root.mkdir()
            old = root / "scratch.txt"
            old.write_text("x")
            aged(old, 72)
            fresh = root / "fresh.txt"
            fresh.write_text("y")
            act = self.run_gc([(root, 24 * HOUR)])
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            self.assertEqual(act["deleted"], 1)


class ProcessClassifier(unittest.TestCase):
    base = {"ppid": 1, "age_s": 4 * HOUR, "user": "u"}

    def test_listening_temp_script_is_left_alone(self):
        kill, why = et.kill_candidate(dict(self.base, cmd="python3 /private/tmp/svc/server.py"), {8123}, set(), 9)
        self.assertFalse(kill, why)

    def test_listening_bridge_child_temp_script_is_left_alone(self):
        info = dict(self.base, ppid=55, age_s=13 * HOUR, bridge_child="desktop-commander",
                    cmd="node /tmp/lanes/server.cjs")
        kill, why = et.kill_candidate(info, {4000}, set(), 9)
        self.assertFalse(kill, why)

    def test_stdlib_preview_server_still_stopped(self):
        info = dict(self.base, cmd="python3 -m http.server 8878 --directory /tmp/l")
        self.assertTrue(et.kill_candidate(info, {8878}, set(), 9)[0])

    def test_quiet_temp_script_still_stopped(self):
        self.assertTrue(et.kill_candidate(dict(self.base, cmd="python3 /tmp/lanes/run.py"), set(), set(), 9)[0])

    def test_names_containing_a_dev_marker_are_not_dev_servers(self):
        # every kill rule matched raw substrings: "invite" holds "vite", "revitest" holds "vitest", ...
        services = ["/usr/local/bin/node /opt/prod/invite-api/index.js",
                    "node /srv/webpackage-store/server.js",
                    "node /srv/nodemonitor/app.js",
                    "node /srv/storybookings/index.js",
                    "node /srv/next-serverless-shim/index.js",
                    "node /srv/revitest-reports/index.js",
                    "node /srv/app/index.js --devtools",
                    "/opt/chromatic-sync/bin/sync --headless",
                    "node /srv/ms-playwright-docs/helper.js"]
        for cmd in services:
            kill, why = et.kill_candidate(dict(self.base, cmd=cmd), {3000}, set(), 9)
            self.assertFalse(kill, "%s -> %s" % (cmd, why))

    def test_real_dev_servers_still_stopped(self):
        devs = ["node /x/node_modules/.bin/vite --port 5173",
                "node /x/node_modules/vite/bin/vite.js",
                "node /x/node_modules/.bin/webpack serve",
                "node /x/node_modules/.bin/nodemon src/index.ts",
                "node /x/node_modules/.bin/storybook dev -p 6006",
                "node /x/node_modules/.bin/next dev -p 3001",
                "next-server (v16.4.2)",
                "node /x/node_modules/.bin/astro dev",
                "node /x/server.js dev"]
        for cmd in devs:
            kill, why = et.kill_candidate(dict(self.base, cmd=cmd), {5173}, set(), 9)
            self.assertTrue(kill, "%s -> %s" % (cmd, why))


class StopProcess(unittest.TestCase):
    @staticmethod
    def reaper(p):
        def wait(pid, secs):
            try:
                p.wait(timeout=secs)
                return True
            except subprocess.TimeoutExpired:
                return False
        return wait

    def test_python_script_runs_its_finally_block(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d, "state.txt")
            script = Path(d, "job.py")
            script.write_text("import time\ntry:\n    while True: time.sleep(0.1)\n"
                              "finally:\n    open(%r, 'w').write('saved')\n" % str(state))
            p = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                time.sleep(0.5)
                sig = et.stop_process(p.pid, wait=self.reaper(p))
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            self.assertEqual(state.read_text() if state.exists() else "", "saved",
                             "pending state lost; stopped with %s" % sig)


class InstallerMode(unittest.TestCase):
    def test_valid_modes(self):
        for m in ("off", "dry", "on"):
            self.assertEqual(inst.parse_mode(m + "\n"), m)

    def test_injected_directive_refused(self):
        for bad in ("off\nExecStart=/bin/true\n", "on ExecStart=/x", "", "ON", "dry\n\n--x"):
            self.assertIsNone(inst.parse_mode(bad), repr(bad))


class InstallerWrite(unittest.TestCase):
    # literal, so the suite still loads (and fails test by test) against an installer without SVC_OWNER
    OWN = "Description=estate-tidy 2-hourly settle, handoff and cleanup pass"
    UNIT = "[Unit]\n%s\n[Service]\nExecStart=/bin/true\n" % OWN

    def test_symlink_destination_refused(self):
        with tempfile.TemporaryDirectory() as d:
            other = Path(d, "unrelated.txt")
            other.write_text("original")
            link = Path(d, "estate-tidy.service")
            link.symlink_to(other)
            with self.assertRaises(inst.RefusedWrite):
                inst.write_if_changed(link, self.UNIT, False, [], self.OWN)
            self.assertEqual(other.read_text(), "original")
            self.assertTrue(link.is_symlink())

    def test_symlink_to_an_owned_looking_file_refused(self):
        # the symlink rule must hold on its own, not only because the target lacks the owner line
        with tempfile.TemporaryDirectory() as d:
            other = Path(d, "elsewhere.service")
            other.write_text(self.UNIT.replace("/bin/true", "/bin/false"))
            link = Path(d, "estate-tidy.service")
            link.symlink_to(other)
            with self.assertRaises(inst.RefusedWrite):
                inst.write_if_changed(link, self.UNIT, False, [], self.OWN)
            self.assertIn("/bin/false", other.read_text())

    def test_foreign_file_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "com.unite.estate-tidy.plist")
            p.write_text("someone else's job")
            with self.assertRaises(inst.RefusedWrite):
                inst.write_if_changed(p, self.UNIT, False, [], self.OWN)
            self.assertEqual(p.read_text(), "someone else's job")

    def test_file_that_only_mentions_the_name_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "com.other.plist")
            p.write_text("# mentions estate-tidy and estate_tidy in a comment\n<plist>other</plist>\n")
            for owner, text in ((self.OWN, self.UNIT),
                                (inst.plist_owner(inst.LABEL), inst.plist(inst.LABEL, ["/x"], minute=0, logdir="/l"))):
                with self.assertRaises(inst.RefusedWrite):
                    inst.write_if_changed(p, text, False, [], owner)
            self.assertIn("<plist>other</plist>", p.read_text())

    def test_owner_line_is_what_every_writer_emits(self):
        # each call site's owner line must be in what it writes, or every update would refuse its own file
        self.assertIn(inst.plist_owner(inst.LABEL), inst.plist(inst.LABEL, ["/x"], minute=0, logdir="/l").splitlines())
        self.assertIn(inst.SCRIPT_OWNER, (HERE / "estate_tidy.py").read_text().splitlines())

    def test_owned_file_replaced_and_new_file_written(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "estate-tidy.service")
            changed = []
            v2 = self.UNIT.replace("/bin/true", "/bin/v2")
            self.assertTrue(inst.write_if_changed(p, self.UNIT, False, changed, self.OWN))
            self.assertTrue(inst.write_if_changed(p, v2, False, changed, self.OWN))
            self.assertEqual(p.read_text(), v2)
            self.assertFalse(inst.write_if_changed(p, v2, False, changed, self.OWN))


class PruneExpiry(unittest.TestCase):
    """12/11/2026: a 2-hourly run pruned 19 worktree records while their folders were being
    moved to another drive. A record whose folder vanished recently must survive."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        g = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(g + ["init", "-q"], check=True)
        subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", "init"], check=True)
        self.wt = self.tmp / "wt"
        subprocess.run(g + ["worktree", "add", "-q", str(self.wt)], check=True)
        self.admin = self.repo / ".git" / "worktrees" / "wt"
        self.assertTrue(self.admin.is_dir())
        os.rename(str(self.wt), str(self.tmp / "wt-moved"))  # folder gone: mid-move or unmounted
        self.errors = []
        self.R = types.SimpleNamespace(dry=False, agent=None, report={"worktrees": {"pruned": []}},
                                       err=lambda *a: self.errors.append(a))

    def tearDown(self):
        import shutil
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def age_admin(self, hours=48):
        for f in self.admin.iterdir():
            aged(f, hours)
        aged(self.admin, hours)

    def test_recently_missing_worktree_keeps_its_record(self):
        et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "record pruned while its folder was only briefly missing")

    def test_old_worktree_freshly_missing_keeps_its_record(self):
        # Codex review of 05c2660d: --expire reads the admin files' age, so an idle worktree whose
        # folder vanished a minute ago was pruned at once. The hold must cover it.
        self.age_admin()
        et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "an idle worktree's record pruned the moment its folder moved")
        self.assertTrue((self.admin / "locked").is_file())
        self.assertEqual(self.errors, [])

    def test_record_missing_over_a_day_is_pruned(self):
        self.age_admin()
        et.prune_worktrees(self.R, self.repo)
        et.prune_worktrees(self.R, self.repo, now=time.time() + 25 * 3600)
        self.assertFalse(self.admin.is_dir(), "a record missing for over a day must still be cleaned up")

    def test_record_missing_just_under_a_day_is_kept(self):
        # Codex review of 469eaef9: the stamp was rounded down, so the hold ended up to 1 s early.
        self.age_admin()
        first = int(time.time()) + 0.9
        et.prune_worktrees(self.R, self.repo, now=first)
        et.prune_worktrees(self.R, self.repo, now=first + 24 * 3600 - 0.5)
        self.assertTrue(self.admin.is_dir(), "record pruned before its folder was missing for 24 h")

    def test_folder_back_lifts_the_hold(self):
        et.prune_worktrees(self.R, self.repo)
        os.rename(str(self.tmp / "wt-moved"), str(self.wt))
        et.prune_worktrees(self.R, self.repo)
        self.assertFalse((self.admin / "locked").exists(), "hold left on a worktree whose folder came back")

    def test_someone_elses_lock_is_never_lifted(self):
        g = ["git", "-C", str(self.repo), "worktree", "lock", "--reason", "on the unplugged drive", str(self.wt)]
        subprocess.run(g, check=True)
        self.age_admin()
        et.prune_worktrees(self.R, self.repo, now=time.time() + 30 * 24 * 3600)
        self.assertTrue((self.admin / "locked").is_file(), "the tidy lifted a lock it did not write")

    def failing_git(self, word):
        real = et.git

        def fake(R, repo, *a, **kw):
            return (1, "planted failure") if word in a else real(R, repo, *a, **kw)
        return fake

    def test_failed_lock_skips_the_prune(self):
        # Codex review of 4d061348: a lock that failed was logged and the prune still ran.
        self.age_admin()
        with unittest.mock.patch.object(et, "git", self.failing_git("lock")):
            et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "record pruned after its hold could not be written")
        self.assertTrue(self.errors, "the failed lock was not reported")

    def test_failed_listing_skips_the_prune(self):
        self.age_admin()
        with unittest.mock.patch.object(et, "git", self.failing_git("list")):
            et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "record pruned when the worktree list could not be read")

    def vanish_at_prune(self):
        real = et.git

        def fake(R, repo, *a, **kw):
            if "prune" in a and self.wt.is_dir():
                os.rename(str(self.wt), str(self.tmp / "wt-moved"))  # folder moves mid-pass
            return real(R, repo, *a, **kw)
        return fake

    def test_folder_vanishing_during_the_pass_keeps_its_record(self):
        # Codex review of 1e85e2e1: a folder present at the safety listing and gone by the
        # prune itself lost its record. Every record must stay locked through the prune.
        os.rename(str(self.tmp / "wt-moved"), str(self.wt))
        self.age_admin()
        with unittest.mock.patch.object(et, "git", self.vanish_at_prune()):
            et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "record pruned when its folder moved during the pass")
        self.assertEqual(self.errors, [])

    def test_gate_refuses_when_a_hold_did_not_land(self):
        # The gate must read the real lock state, not trust a lock command's exit code.
        os.rename(str(self.tmp / "wt-moved"), str(self.wt))
        self.age_admin()
        vanish = self.vanish_at_prune()

        def fake(R, repo, *a, **kw):
            if "lock" in a and any(str(x).startswith(et.PASS_LOCK) for x in a):
                return 0, ""  # reports success, writes nothing
            return vanish(R, repo, *a, **kw)
        with unittest.mock.patch.object(et, "git", fake):
            et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "prune ran over a record whose hold never landed")

    def test_present_worktree_does_not_block_cleanup(self):
        g = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(g + ["worktree", "add", "-q", str(self.tmp / "wt2")], check=True)
        self.age_admin()
        et.prune_worktrees(self.R, self.repo)
        et.prune_worktrees(self.R, self.repo, now=time.time() + 25 * 3600)
        self.assertFalse(self.admin.is_dir(), "a present worktree stopped the cleanup of a day-old record")
        self.assertTrue((self.repo / ".git" / "worktrees" / "wt2").is_dir())
        self.assertFalse((self.repo / ".git" / "worktrees" / "wt2" / "locked").exists())
        self.assertEqual(self.errors, [])

    def test_present_worktree_is_left_unlocked(self):
        os.rename(str(self.tmp / "wt-moved"), str(self.wt))
        self.age_admin()
        et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir())
        self.assertFalse((self.admin / "locked").exists(), "pass hold left on a present worktree")
        self.assertEqual(self.errors, [])

    def test_leftover_pass_hold_on_missing_folder_becomes_a_dated_hold(self):
        reason = et.PASS_LOCK + "2026-01-01T00:00:00Z"
        g = ["git", "-C", str(self.repo), "worktree", "lock", "--reason", reason, str(self.wt)]
        subprocess.run(g, check=True)
        self.age_admin()
        et.prune_worktrees(self.R, self.repo)
        self.assertTrue(self.admin.is_dir(), "record pruned after a stopped run left its pass hold")
        self.assertTrue((self.admin / "locked").read_text().startswith(et.MISSING_LOCK))

    def lock_as(self, start, now):
        stamp = lambda h: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - h * 3600))
        reason = {"none": None, "foreign": "on the unplugged drive", "pass": et.PASS_LOCK + stamp(1),
                  "missing_old": et.MISSING_LOCK + stamp(26), "missing_new": et.MISSING_LOCK + stamp(1)}[start]
        if reason:
            subprocess.run(["git", "-C", str(self.repo), "worktree", "lock", "--reason", reason, str(self.wt)],
                           check=True)

    def set_folder(self, present):
        here, away = self.wt, self.tmp / "wt-moved"
        if present and away.is_dir():
            os.rename(str(away), str(here))
        if not present and here.is_dir():
            os.rename(str(here), str(away))

    def toggle_at_prune(self, toggle):
        return self.move_at(["prune"] if toggle else [])

    def move_at(self, points):
        """Flip the folder just before the named git calls of a pass: "safety" is the second
        `worktree list` (the fresh listing the gate reads), "prune" is the prune itself."""
        real, lists = et.git, [0]

        def fake(R, repo, *a, **kw):
            if "list" in a:
                lists[0] += 1
            if ("safety" in points and "list" in a and lists[0] == 2) or ("prune" in points and "prune" in a):
                self.set_folder(not self.wt.is_dir())
            return real(R, repo, *a, **kw)
        return fake

    def test_every_transition_prunes_only_after_24_h_continuously_missing(self):
        # Codex reviews of 1e85e2e1 and f7b03b5e found two more interleavings of one kind: a
        # record pruned without its folder being missing for 24 h straight. Walk them all.
        import itertools
        now = time.time()
        starts = ["none", "foreign", "pass", "missing_old", "missing_new"]
        # Codex review of 56cd4ca1: a released folder present at the safety listing and gone
        # again by the prune. Folder moves now happen at the safety listing, the prune, or both.
        moves = [(), ("safety",), ("prune",), ("safety", "prune")]
        for start, p1, mv, p2 in itertools.product(starts, [True, False], moves, [True, False]):
            with self.subTest(start=start, pass1_present=p1, moves=mv, pass2_present=p2):
                self.tearDown()
                self.setUp()
                self.set_folder(True)
                self.lock_as(start, now)
                self.age_admin()
                self.set_folder(p1)
                with unittest.mock.patch.object(et, "git", self.move_at(mv)):
                    et.prune_worktrees(self.R, self.repo, now=now)
                one_gone = not self.admin.is_dir()
                # pruning in pass 1 is allowed only for a record dated missing over 24 h whose
                # folder was missing at every observation of the pass
                ok1 = start == "missing_old" and not p1 and not mv
                self.assertTrue(ok1 or not one_gone, "pruned in pass 1")
                if ok1:
                    self.assertTrue(one_gone, "a record missing for over a day was never cleaned up")
                    continue
                self.set_folder(p2)
                et.prune_worktrees(self.R, self.repo, now=now + 60)
                self.assertTrue(self.admin.is_dir(), "pruned within a minute of a pass that could not prune it")
                if self.wt.is_dir():
                    lk = self.admin / "locked"
                    self.assertTrue(start == "foreign" or not lk.exists(), "tidy lock left on a present folder")
                self.assertEqual(self.errors, [])

    def test_dry_run_writes_no_lock(self):
        self.R.dry = True
        et.prune_worktrees(self.R, self.repo)
        self.assertFalse((self.admin / "locked").exists(), "a dry run changed git state")
        self.assertEqual(len(self.R.report["worktrees"]["held"]), 1)


class InFileSelftest(unittest.TestCase):
    def test_selftest_passes(self):
        r = subprocess.run([sys.executable, str(HERE / "estate_tidy.py"), "--selftest"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
