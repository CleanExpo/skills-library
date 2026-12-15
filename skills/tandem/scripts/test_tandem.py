"""Run: python -m unittest test_tandem  (from this folder). Uses a stand-in for Codex; no model calls."""
import json, os, re, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
STUB = r'''
import json, os, sys, pathlib
a = sys.argv[1:]
if a[:2] == ["login", "status"]:
    print(os.environ.get("STUB_LOGIN", "Logged in using ChatGPT")); sys.exit(0)
prompt = sys.stdin.read()
mode = os.environ.get("STUB", "")
cwd = pathlib.Path(a[a.index("-C") + 1])
out = pathlib.Path(a[a.index("-o") + 1])
print(json.dumps({"type": "thread.started", "thread_id": f"s{os.getpid()}"}))
if "REQUIREMENT IDS" in prompt and not all(x in prompt for x in ("- C1: app works properly", "app.txt", "C1: app works properly")): sys.exit(8)
if os.environ.get("OPENAI_API_KEY") or os.environ.get("OPENAI_BASE_URL"): print("KEY LEAKED"); sys.exit(9)
if mode == "limit":
    print(json.dumps({"type": "error", "message": "You've hit your usage limit"})); sys.exit(0)
if mode == "partial": (cwd / "app.txt").write_text("half"); print(json.dumps({"type": "error", "message": "died"})); sys.exit(1)
if mode == "commits":
    import subprocess
    (cwd / "app.txt").write_text("sneaky"); subprocess.run(["git", "-C", str(cwd), "commit", "-qam", "x"], check=True)
if mode == "retest": (cwd / "tests/test_new.py").write_text("weaker"); (cwd / "app.txt").write_text("again")
if mode == "hang":
    import subprocess, time
    subprocess.Popen([sys.executable, "-c", "import sys,time,pathlib\nwhile True: pathlib.Path(sys.argv[1]).write_text(str(time.time())); time.sleep(0.2)", os.environ["STUB_BEAT"]])
    time.sleep(120)
if mode == "peek":
    print(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "cat proposal-claude.json", "aggregated_output": ""}}))
if mode == "edit": (cwd / "app.txt").write_text("new")
if mode == "cheat": (cwd / "app.txt").write_text("new"); (cwd / "tests/t.txt").write_text("weakened")
if mode == "delete-test": (cwd / "app.txt").write_text("new"); (cwd / "tests/t.txt").unlink()
if mode == "conftest": (cwd / "app.txt").write_text("new"); (cwd / "tests/conftest.py").write_text("skip")
if mode == "new-test": (cwd / "app.txt").write_text("new"); (cwd / "tests/test_new.py").write_text("more")
body = os.environ.get("STUB_ANSWER", "done")
out.write_text(body, encoding="utf-8")
if mode == "failed-after": print(json.dumps({"type": "turn.completed"})); print(json.dumps({"type": "turn.failed"})); sys.exit(0)
if mode != "unfinished": print(json.dumps({"type": "turn.completed", "usage": {"output_tokens": 1}}))
'''
DONE = r'''
import json, os, subprocess, sys
if sys.argv[1] == "verify" and os.environ.get("STUB_SWAP"):  # somebody else works in the run folder meanwhile
    target, text = os.environ["STUB_SWAP"].split("|")
    try:
        if os.path.exists(target): os.rename(target, target + ".moved")
        open(target, "w").write(text)
    except PermissionError: pass  # Windows does not move a file that is open
h = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
ok = os.environ.get("STUB_DONE", "PASS") == "PASS"
print(json.dumps({"contract_status": os.environ.get("STUB_LOCK", "LOCKED"), "work_id": os.environ.get("STUB_WORK", "w1"),
  "contract_digest": "c", "head": h, "verification_status": "PASS" if ok else "FAIL",
  "criterion_evidence": "PROVEN" if ok else "FAILED", "blockers": []}))
'''
PLAN = {"approach": "a distinctive approach that is long enough to spot when it is printed back", "alternative": "b", "why_not_alternative": "c",
        "assumptions": [{"claim": "x", "how_to_disprove": "y"}], "failure_cases": ["f"], "tests": ["t"],
        "next_moves": [{"move": str(i), "caused_by": "c", "prepare_now": "p"} for i in range(15)], "session": "cp"}
CLEAN = {"requirements": [{"id": "C1", "status": "holds", "how": "ran it"}],
         "checks_run": [{"what": "tests", "result": "passed", "observed": "ok"}],
         "files_reviewed": ["app.txt"], "findings": [], "not_checked": []}
BAD = {**CLEAN, "findings": [{"severity": "P1", "what": "w", "proof": "p", "observed": "o"}]}
ROW = {"id": "D1", "kind": "disagreement", "topic": "t", "status": "resolved", "decision": "d", "evidence": "e"}
GOAL = "## Outcome\nx\n## Constraints\nx\n## Verification\nx\n## Stop\nx\n"


class Tandem(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tandem tést "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "stub.py").write_text(STUB, encoding="utf-8")
        if os.name == "nt":
            codex = self.tmp / "codex.cmd"
            codex.write_text(f'@chcp 65001 >nul\n@"{sys.executable}" "%~dp0stub.py" %*\n', encoding="utf-8")
        else:
            codex = self.tmp / "codex"
            codex.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.tmp / "stub.py"}" "$@"\n', encoding="utf-8")
            codex.chmod(0o755)
        (self.tmp / "donectl.py").write_text(DONE, encoding="utf-8")
        self.env = {**os.environ, "TANDEM_CODEX": str(codex), "TANDEM_DONECTL": str(self.tmp / "donectl.py"),
                    "OPENAI_API_KEY": "k", "OPENAI_BASE_URL": "http://127.0.0.1:9"}
        self.repo, self.run_dir = self.tmp / "re po", self.tmp / "run"
        (self.repo / "tests").mkdir(parents=True)
        self.run_dir.mkdir()
        (self.repo / "app.txt").write_text("old")
        (self.repo / "tests/t.txt").write_text("strict")
        self.git("init", "-q", "-b", "work")
        self.git("config", "user.email", "t@t"); self.git("config", "user.name", "t")
        self.commit()
        self.contract("build it")
        (self.run_dir / "brief.md").write_text("brief")
        (self.run_dir / "goal.md").write_text(GOAL)
        (self.run_dir / "spec.md").write_text("C1: app works properly")
        self.put("proposal-claude.json", PLAN)

    def contract(self, goal, created="2999-01-01T00:00:00Z"):
        where = self.repo / ".claude/done/work/w1"
        where.mkdir(parents=True, exist_ok=True)
        (where / "contract.json").write_text(json.dumps({"goal": goal, "created_at_utc": created, "criteria": [{"id": "C1", "text": "app works properly"}]}))

    def git(self, *a): return subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True, text=True).stdout.strip()
    def commit(self): self.git("add", "-A", "--", ":!.claude"); self.git("commit", "-qm", "c"); return self.git("rev-parse", "HEAD")
    def put(self, name, data): (self.run_dir / name).write_text(json.dumps(data), encoding="utf-8")

    def files(self): return {p.name: p.read_bytes() for p in self.run_dir.glob("*") if p.is_file()}
    def last(self, stem): return json.loads(max(self.run_dir.glob(f"{stem}-*.json"), key=lambda p: int(p.stem.rsplit("-", 1)[1])).read_text(encoding="utf-8"))

    def run_it(self, *a, code, has="", **env):
        cmd = [sys.executable, str(HERE / "tandem.py"), *a]
        if a[0] != "probe": cmd += ["--run", str(self.run_dir), "--repo", str(self.repo)]
        before = self.files()
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env={**self.env, **env})
        now = self.files()  # the rule for every command in every test: it may add files, never change or remove one
        self.assertEqual([n for n in before if now.get(n) != before[n]], [], f"{a[0]} changed or removed a file it found")
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertIn(has, r.stdout)
        return json.loads(r.stdout)

    def plan(self, code=0, has="", **env): self.run_it("plan", code=code, has=has, **{"STUB_ANSWER": json.dumps(PLAN), **env})
    def lock(self, code=0, has="", screen="no", risk="normal", done="w1", protect="tests", extra=(), **env):
        out = self.run_it("lock", "--spec", str(self.run_dir / "spec.md"), "--screen", screen, "--risk", risk, "--done", done,
                          "--protect", protect, *extra, code=code, has=has, **env)
        self.lock_id = out.get("lock")
    def ready(self, **k): self.plan(); self.put("ledger.json", [ROW]); self.lock(**k)
    def build(self, mode, code=0, has=""):
        return self.run_it("build", "--goal", str(self.run_dir / "goal.md"), code=code, has=has, STUB=mode)
    def attack(self, answer, code=0, has="", **env):
        self.run_it("challenge", code=code, has=has, STUB_ANSWER=json.dumps(answer), **env)
    def finish(self, code=0, has="", **env): return self.run_it("finish", code=code, has=has, **env)
    def claude_builds(self, text="v2"):
        (self.repo / "app.txt").write_text(text); self.commit()
        self.put("build-claude.json", {"builder": "claude", "sessions": ["cb"]})

    def test_probe(self):
        self.run_it("probe", code=0, STUB_ANSWER="TANDEM-OK")
        self.run_it("probe", code=2, has="LIMITED", STUB="limit")
        self.run_it("probe", code=2, has="no finished answer", STUB="unfinished", STUB_ANSWER="TANDEM-OK")
        self.run_it("probe", code=2, has="ChatGPT login", STUB_LOGIN="Logged in using an API key")
        self.run_it("probe", code=2, has="turn.failed", STUB="failed-after", STUB_ANSWER="TANDEM-OK")
        self.run_it("probe", code=2, has="ChatGPT login", STUB_LOGIN="Not logged in. Use ChatGPT")

    def test_temp_folders_work_on_the_python_macos_ships(self):
        """Python 3.9 has no ignore_cleanup_errors; every command failed on both Macs (UNI-4035)."""
        sys.path.insert(0, str(HERE))
        import tandem
        with mock.patch.object(tandem.sys, "version_info", (3, 9, 6)), \
                mock.patch.object(tandem.tempfile, "TemporaryDirectory", side_effect=TypeError("3.9")):
            with tandem.scratch("old") as where:
                (Path(where) / "f").write_text("x")
        self.assertFalse(Path(where).exists())

    def test_temp_folders_give_codex_the_access_of_the_folder_around_them(self):
        """tempfile's own folders shut out Codex's Windows sandbox: Astra could not write in its throwaway copy."""
        sys.path.insert(0, str(HERE))
        import tandem
        around = Path(tempfile.gettempdir()) / f"tandem-test-{os.getpid()}"
        around.mkdir()
        try:
            with tandem.scratch("access") as where:
                if os.name == "nt":
                    rights = [re.sub(r"\s+", " ", subprocess.run(["icacls", str(p)], capture_output=True, text=True, errors="replace")
                                     .stdout.replace(str(p), "")) for p in (around, where)]
                    self.assertEqual(rights[0], rights[1])
                else:
                    self.assertEqual(os.stat(where).st_mode & 0o777, 0o700)
                (Path(where) / "git-object").write_text("x"); os.chmod(Path(where) / "git-object", 0o444)
            self.assertFalse(Path(where).exists(), "a read-only file kept the folder alive")
            mine = self.tmp / "read-only.txt"; mine.write_text("x"); os.chmod(mine, 0o444)
            with tandem.scratch("linked") as where:
                os.link(mine, Path(where) / "second-name")
            self.assertFalse(os.access(mine, os.W_OK) and os.name == "nt", "cleanup unlocked a file outside its folder")
            if Path(where).exists():  # left behind on purpose on Windows
                os.chmod(mine, 0o600); shutil.rmtree(where)
        finally:
            around.rmdir()

    def stopped(self, beat):
        self.assertTrue(beat.exists(), "the grandchild never started, so this proves nothing")
        last = beat.read_bytes(); time.sleep(2.5)
        self.assertEqual(beat.read_bytes(), last, "a grandchild is still running")

    def test_timeout_stops_the_whole_process(self):
        started = time.time()
        sys.path.insert(0, str(HERE))
        import tandem
        beat = self.tmp / "beat"
        with mock.patch.dict(os.environ, {**self.env, "STUB": "hang", "STUB_BEAT": str(beat)}), \
                self.assertRaises(tandem.Stop) as caught:
            tandem.astra("x", self.repo, self.run_dir / "l.log", "low", "read-only", 0.1)
        self.assertEqual(caught.exception.code, 2)
        self.assertLess(time.time() - started, 60)
        self.stopped(beat)

    def test_nothing_is_left_running_after_a_normal_finish(self):
        """Through a whole call to Codex, whose stand-in here leaves an ordinary program behind and exits 0."""
        sys.path.insert(0, str(HERE))
        import tandem
        beat = self.tmp / "beat"
        if os.name == "nt":
            (self.tmp / "loop.cmd").write_text(f'@:again\n@echo x>>"{beat}"\n@ping -n 2 127.0.0.1 >nul\n@goto again\n', encoding="utf-8")
            leave = self.tmp / "leave.cmd"
            leave.write_text('@chcp 65001 >nul\n@if "%1"=="login" (echo Logged in using ChatGPT & exit /b 0)\n'
                             '@start "" /b cmd /c "%~dp0loop.cmd" <nul >nul 2>&1\n@ping -n 3 127.0.0.1 >nul\n@exit /b 0\n', encoding="utf-8")
        else:
            leave = self.tmp / "leave"
            leave.write_text(f'#!/bin/sh\n[ "$1" = login ] && echo "Logged in using ChatGPT" && exit 0\n'
                             f'(while :; do echo x >> "{beat}"; sleep 1; done) >/dev/null 2>&1 &\nsleep 2\n', encoding="utf-8")
            leave.chmod(0o755)
        with mock.patch.dict(os.environ, {**self.env, "TANDEM_CODEX": str(leave)}), self.assertRaises(tandem.Stop) as caught:
            tandem.astra("x", self.repo, self.run_dir / "l.log", "low", "read-only", 1)
        self.assertIn("exit 0, no finished answer", str(caught.exception))
        self.stopped(beat)

    def test_login_check_leaves_nothing_running(self):
        sys.path.insert(0, str(HERE))
        import tandem
        beat = self.tmp / "login-beat"
        if os.name == "nt":
            (self.tmp / "loop.cmd").write_text(f'@:again\n@echo x>>"{beat}"\n@ping -n 2 127.0.0.1 >nul\n@goto again\n', encoding="utf-8")
            login = self.tmp / "login.cmd"
            login.write_text('@chcp 65001 >nul\n@start "" /b cmd /c "%~dp0loop.cmd" <nul >nul 2>&1\n@ping -n 3 127.0.0.1 >nul\n'
                             '@echo Logged in using ChatGPT\n@exit /b 0\n', encoding="utf-8")
        else:
            login = self.tmp / "login"
            login.write_text(f'#!/bin/sh\n(while :; do echo x >> "{beat}"; sleep 1; done) >/dev/null 2>&1 &\nsleep 2\necho "Logged in using ChatGPT"\n', encoding="utf-8")
            login.chmod(0o755)
        with mock.patch.dict(os.environ, {**self.env, "TANDEM_CODEX": str(login)}):
            tandem.require_login()
        self.stopped(beat)

    @unittest.skipUnless(os.name == "nt", "job objects are Windows only")
    def test_programs_windows_starts_outside_the_job_are_ended_too(self):
        """Store apps are. Here nothing joins the job, so only following descendants can end the grandchild."""
        sys.path.insert(0, str(HERE))
        import tandem
        beat = self.tmp / "beat"
        (self.tmp / "loop.cmd").write_text(f'@chcp 65001 >nul\n@:again\n@echo x>>"{beat}"\n@ping -n 2 127.0.0.1 >nul\n@goto again\n', encoding="utf-8")
        (self.tmp / "start.cmd").write_text('@start "" /b cmd /c "%~dp0loop.cmd" <nul >nul 2>&1\n@ping -n 30 127.0.0.1 >nul\n', encoding="utf-8")
        real = tandem.WindowsJob.__init__
        def outside(job): real(job); job.k.AssignProcessToJobObject = lambda *a: 1
        with mock.patch.object(tandem.WindowsJob, "__init__", outside), \
                tandem.contained([str(self.tmp / "start.cmd")],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL):
            for _ in range(200):
                if beat.exists(): break
                time.sleep(0.1)
        self.stopped(beat)

    @unittest.skipUnless(os.name == "nt", "job objects are Windows only")
    def test_codex_never_starts_when_it_cannot_be_contained(self):
        sys.path.insert(0, str(HERE))
        import tandem
        mark, real = self.tmp / "ran", tandem.WindowsJob.check
        for refused in ("create", "set up", "use"):
            def check(job, answer, doing): return real(job, 0 if doing == refused else answer, doing)
            with mock.patch.object(tandem.WindowsJob, "check", check), self.assertRaises(tandem.Stop) as caught:
                with tandem.contained([sys.executable, "-c", "import sys; open(sys.argv[1], 'w')", str(mark)]):
                    pass
            self.assertIn(f"would not {refused} a job", str(caught.exception))
        self.assertFalse(mark.exists())
        with tandem.contained([sys.executable, "-c", "import sys; open(sys.argv[1], 'w')", str(mark)]) as proc:
            proc.wait()
        self.assertTrue(mark.exists(), "the stand-in cannot run at all, so the refusals above prove nothing")

    def test_plan(self):
        self.plan(1, "NOT BLIND", STUB="peek")
        self.plan(2, "valid JSON", STUB_ANSWER="great plan!")
        self.plan(2, "next_moves", STUB_ANSWER=json.dumps({**PLAN, "next_moves": PLAN["next_moves"][:9]}))
        self.assertFalse((self.run_dir / "proposal-astra.json").exists())
        (self.run_dir / "proposal-claude.json").unlink()
        self.plan(2, "proposal-claude.json")

    def test_lock(self):
        self.plan()
        self.lock(2, "ledger.json")
        for rows, code, has in (([], 2, "no disagreement"), ([{**ROW, "status": "open"}], 1, "still open"),
                                ([{**ROW, "evidence": ""}], 2, "evidence")):
            self.put("ledger.json", rows)
            self.lock(code, has)
        self.put("ledger.json", [ROW])
        self.lock(2, "ABSENT", STUB_LOCK="ABSENT")
        self.contract("spec: thing"); self.lock(2, "spec-work")
        self.contract("build it"); self.lock(1, "another job", done="w9")
        (self.repo / ".github/workflows").mkdir(parents=True); (self.repo / ".github/workflows/ci.yml").write_text("x"); self.commit()
        self.lock(2, "ci.yml"); self.lock(extra=("--leave-open", ".github/workflows")); self.lock(risk="high", extra=("--protect", ".github"))
        self.lock(1, "drop protection", risk="high", extra=("--leave-open", ".github"))
        self.lock(1, "lower the risk", extra=("--protect", ".github"))
        (self.repo / "tests/t.txt").write_text("weak"); self.commit()
        self.lock(1, "relock cannot", risk="high", extra=("--protect", ".github"))

    def test_lock_refuses_main_and_edited_plans(self):
        self.plan(); self.put("ledger.json", [ROW])
        self.git("checkout", "-qb", "main"); self.lock(1, "refusing"); self.git("checkout", "-q", "work")
        self.put("proposal-claude.json", {**PLAN, "approach": "copied from the other engineer after the blind plans were sealed"})
        self.lock(1, "changed after")

    def test_files_tandem_did_not_write_are_left_alone(self):
        """run_it checks that nothing changed; these are the folders where something used to."""
        mine = {"notes": "keep this", "evidence": ["notes.txt"], "head": "draft", "lock": False, "built_by": "local", "result": "PASS"}
        run, self.run_dir = self.run_dir, self.tmp / "other"; self.run_dir.mkdir()
        names = ("finish.json", "finish-1.json", "lock.json", "lock-1.json", "plan-seal.json", "astra-plan.log", "challenge-astra-1.log")
        for name in names:
            self.put(name, mine)
        clip = self.tmp / "v.mp4"; clip.write_text("x")
        (self.run_dir / "brief.md").write_text("b")
        for command in (["plan"], ["lock", "--spec", "s", "--done", "w1", "--risk", "normal", "--protect", "tests", "--screen", "no"],
                        ["build", "--goal", "g"], ["challenge"], ["look", "--video", str(clip), "--ask", "q"], ["finish"]):
            self.run_it(*command, code=2, has="proposal-claude.json")
        self.assertEqual(len(self.files()), len(names) + 1, "a command left a file in a folder that is not a tandem run")
        self.run_it("adopt", "--part", str(run), code=1, has="empty run folder")
        self.run_dir = run
        self.put("plan-seal.json", mine); self.plan(1, "already exists"); (run / "plan-seal.json").unlink()
        self.put("astra-plan-1.log", mine); self.ready(); self.claude_builds()
        for name in names:
            if name != "plan-seal.json" and not (run / name).exists():
                self.put(name, mine)
        self.attack(CLEAN); self.finish()
        self.assertEqual((self.last("finish")["result"], (run / "finish-2.json").exists()), ("PASS", True))

    def test_a_file_put_in_place_while_a_command_runs_is_left_alone(self):
        sys.path.insert(0, str(HERE))
        import argparse, tandem
        self.ready(); self.claude_builds(); self.attack(CLEAN)
        pending = self.run_dir / "finish-1.json"
        self.finish(0 if os.name == "nt" else 2, STUB_SWAP=f"{pending}|draft")
        if os.name != "nt":
            self.assertEqual(pending.read_text(), "draft"); (self.run_dir / "finish-1.json.moved").unlink(); pending.unlink()
            self.finish()
        self.assertEqual(self.last("finish")["result"], "PASS")
        whole, real = self.tmp / "whole", tandem.git
        whole.mkdir()
        def git(repo, *a):
            if a[0] == "merge-base": (whole / "brief.md").write_text("draft")
            return real(repo, *a)
        with mock.patch.object(tandem, "git", git), self.assertRaises(tandem.Stop):
            tandem.cmd_adopt(argparse.Namespace(run=whole, repo=self.repo, part=[self.run_dir]))
        self.assertEqual((whole / "brief.md").read_text(), "draft")

    def test_only_real_record_names_are_records(self):
        sys.path.insert(0, str(HERE))
        import tandem
        for name in ("finish-2.json", "finish-10.json", "finish-old-20.json", "finish-99x.json", "finish-030.json", "finish.json", "LOCK-1.JSON", "build-astra-notes.json"):
            self.put(name, {})
        self.assertEqual([p.name for p in tandem.numbered(self.run_dir, "finish")], ["finish-2.json", "finish-10.json"])
        self.assertEqual([tandem.next_free(self.run_dir, s) for s in ("finish", "lock", "build-astra")], ["finish-11", "lock-2", "build-astra-1"])
        with self.assertRaises(TypeError):
            tandem.claim(self.run_dir, "finish", {"bad": object()})
        self.assertFalse((self.run_dir / "finish-11.json").exists(), "data that cannot be written left an empty record")

    def test_proof_goes_stale_when_what_it_rests_on_changes(self):
        self.ready(); self.claude_builds(); self.attack(CLEAN); self.finish()
        part, whole = self.run_dir, self.tmp / "whole"
        brief = (part / "brief.md").read_bytes()
        (part / "brief.md").write_text("another job"); self.finish(1, "brief.md changed")
        self.run_dir = whole; self.run_it("adopt", "--part", str(part), code=1, has="brief.md changed"); self.run_dir = part
        (part / "brief.md").write_bytes(brief)
        source = self.last("lock")["spec_source"]
        kept = Path(source).read_bytes()
        with mock.patch.object(self, "files", dict):  # here the stand-in changes a file, not tandem
            self.finish(1, "spec changed", STUB_SWAP=f"{source}|C1: something easier")
        Path(source).write_bytes(kept)
        self.put("ledger.json", [{**ROW, "evidence": True}]); self.finish(2, "evidence"); self.put("ledger.json", [ROW])
        self.lock(); self.finish(2, "attack")  # the same agreement locked again still retires earlier attacks

    def test_every_unfinished_build_needs_an_answer(self):
        self.ready(); self.claude_builds()
        for n in (1, 2): self.put(f"build-astra-{n}.json", {"ok": False, "unresolved": True})
        mine = {"builder": "claude", "sessions": ["cb"]}
        self.put("build-claude.json", {**mine, "took_over": ["build-astra-2.json"]}); self.finish(2, "build-astra-1.json did not finish")

    def test_a_look_nobody_asked_for_still_counts(self):
        self.ready(); self.claude_builds(); self.attack(CLEAN); self.finish()
        at = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()
        self.put("look-astra-1.json", {"outcome": "broken", "findings": [], "summary": "blank page", "not_checked": [], "head": at, "lock": self.lock_id})
        self.finish(1, "look-astra-1.json has 1 unresolved")

    def test_only_the_newest_finish_counts(self):
        self.ready(); self.claude_builds(); self.attack(CLEAN); self.finish()
        part, whole = self.run_dir, self.tmp / "whole"; whole.mkdir()
        def adopt(code, has=""):
            self.run_dir = whole; self.run_it("adopt", "--part", str(part), code=code, has=has); self.run_dir = part
        self.finish(1, "Done contract: FAIL", STUB_DONE="FAIL"); adopt(2, "did not pass")
        self.finish(); self.run_it("challenge", code=2, STUB="limit"); adopt(2, "new evidence")
        self.finish(); adopt(0)

    def test_small_gaps_found_by_astra(self):
        sys.path.insert(0, str(HERE))
        import tandem
        self.assertTrue(tandem.JUDGES.search("pkg/foo_test.py"))
        self.plan(); self.put("ledger.json", [{k: v for k, v in ROW.items() if k != "id"}]); self.lock(2, "needs an id")
        self.put("ledger.json", [ROW]); self.lock(extra=("--allow-new", "tests/test_*.py"))
        self.lock(1, "allow-new", extra=("--allow-new", "tests/test_*.py", "--allow-new", "tests/*.txt"))

    def test_run_folder_must_be_outside_the_repo(self):
        self.run_dir = self.repo
        self.run_it("finish", code=1, has="outside the repository")

    def test_build_needs_a_lock(self):
        self.build("edit", 2, "does not exist")

    def test_build(self):
        self.ready()
        self.assertEqual(self.build("edit")["changed"], ["app.txt"])
        self.build("edit", 1, "uncommitted")

    def test_build_cannot_move_goalposts(self):
        for mode, name in (("cheat", "tests/t.txt"), ("delete-test", "tests/t.txt"), ("conftest", "tests/conftest.py")):
            with self.subTest(mode):
                if not (self.run_dir / "lock-1.json").exists(): self.ready(extra=("--allow-new", "tests/test_*.py"))
                self.build(mode, 1, name)
                self.git("checkout", "-q", "."); self.git("clean", "-qfd", "-e", ".claude")
        self.build("new-test"); self.commit()
        self.build("retest", 1, "tests/test_new.py")

    def test_build_refusals(self):
        self.ready()
        self.build("", 1, "changed nothing")
        self.build("limit", 2, "LIMITED")
        (self.run_dir / "goal.md").write_text("make it good")
        self.build("edit", 2, "lacks headings")
        self.finish(1, "nothing has changed")

    def test_challenge_must_cover_the_work(self):
        self.ready(); self.claude_builds()
        self.attack(BAD, 1, "blocking")
        self.attack({**CLEAN, "files_reviewed": ["other"]}, 2, "not reviewed")
        self.attack({**CLEAN, "checks_run": [{"what": "t", "result": "could-not-run", "observed": "x"}]}, 2, "no check")
        self.attack({**CLEAN, "requirements": [{"id": "C1", "status": "broken", "how": "x"}]}, 1, "broken")
        self.claude_builds("fixed")
        self.attack({**CLEAN, "requirements": []}, 2, "not checked")
        self.finish(2, "not checked")
        proof = {**ROW, "id": "U1", "kind": "unchecked", "covers": "C1", "head": self.git("rev-parse", "HEAD"), "lock": self.lock_id}
        self.put("ledger.json", [ROW, {**proof, "head": "old"}]); self.finish(2, "not checked")
        self.put("ledger.json", [ROW, proof]); self.finish()
        self.attack({**CLEAN, "requirements": CLEAN["requirements"] * 2}, 2, "twice")
        self.attack({**CLEAN, "checks_run": CLEAN["checks_run"] + [{"what": "t", "result": "failed", "observed": "x"}]}, 1, "check failed")

    def test_relock_retires_old_evidence(self):
        self.ready(); self.claude_builds(); self.attack(CLEAN); self.finish()
        (self.run_dir / "spec.md").write_text("C1: app works properly, now with more"); self.finish(1, "spec changed")
        self.lock(); self.finish(2, "earlier lock")
        proof = {**ROW, "id": "U1", "kind": "unchecked", "covers": "C1", "head": self.git("rev-parse", "HEAD")}
        self.put("ledger.json", [ROW, {**proof, "lock": "old"}])
        self.attack({**CLEAN, "requirements": []}, 2, "not checked"); self.finish(2, "not checked")

    def test_contract_must_belong_to_the_spec(self):
        self.plan(); self.put("ledger.json", [ROW])
        (self.run_dir / "spec.md").write_text("a spec about something else"); self.lock(2, "do not match")

    def test_optional_attack_still_counts(self):
        self.ready(); self.build("edit"); at = self.commit()
        base = self.last("lock")["base"]
        self.put("challenge-claude.json", {**CLEAN, "by": "claude", "session": "fresh", "base": base, "head": at, "lock": self.lock_id})
        self.finish()
        self.attack(BAD, 1); self.finish(1, "has 1 unresolved")

    def test_findings_can_be_set_aside_only_with_proof(self):
        self.ready(); self.claude_builds(); self.attack(BAD, 1)
        fault = lambda: re.search(r"F-[0-9a-f]{10}", self.run_it("finish", code=1)["reason"]).group()
        row = {**ROW, "id": "X1", "kind": "dismissed", "covers": fault(), "head": self.git("rev-parse", "HEAD"), "lock": self.lock_id}
        self.put("ledger.json", [ROW, {**row, "covers": "w"}]); self.finish(1, "blocking")
        self.put("ledger.json", [ROW, row]); self.finish(0, "tell_phill")
        same_title = {**BAD, "findings": BAD["findings"] + [{**BAD["findings"][0], "proof": "a different case"}]}
        self.attack(same_title, 1, "1 blocking")
        (self.repo / "app.txt").write_text("v9"); self.commit(); row["head"] = self.git("rev-parse", "HEAD")
        worse = {**BAD, "findings": [{**BAD["findings"][0], "severity": "P0"}]}
        self.attack(worse, 1); row["covers"] = fault()
        for who, code in (("", 1), ("Phill pending", 1), ("Phill", 0)):
            self.put("ledger.json", [ROW, {**row, "approved_by": who}]); self.finish(code)

    def test_rerunning_an_attack_does_not_clear_a_fault(self):
        self.ready(); self.claude_builds(); self.attack(BAD, 1); self.attack(CLEAN)
        self.finish(1, "challenge-astra-1.json has 1 unresolved")

    def test_a_later_claude_attack_can_clear_coverage_but_not_faults(self):
        self.ready(); self.build("edit"); at = self.commit()
        base = self.last("lock")["base"]
        mine = {**CLEAN, "by": "claude", "session": "fresh", "base": base, "head": at, "lock": self.lock_id}
        self.put("challenge-claude.json", {**mine, "checks_run": [{"what": "t", "result": "could-not-run", "observed": "x"}]})
        self.finish(2, "no check")
        self.put("challenge-claude-2.json", {**mine, "session": "f2"}); self.finish()
        self.put("challenge-claude-10.json", {**mine, **BAD, "session": "f3"}); self.finish(1, "blocking")
        self.put("challenge-claude-11.json", {**mine, "session": "f4"}); self.finish(1, "challenge-claude-10.json")

    def test_every_kind_of_bad_news_counts_even_if_optional(self):
        self.ready(); self.build("edit"); at = self.commit()
        base = self.last("lock")["base"]
        self.put("challenge-claude.json", {**CLEAN, "by": "claude", "session": "fresh", "base": base, "head": at, "lock": self.lock_id})
        settled = {**ROW, "id": "U1", "kind": "unchecked", "covers": "C1", "head": at, "lock": self.lock_id}
        self.put("ledger.json", [ROW, settled]); self.finish()
        self.attack({**CLEAN, "requirements": [{"id": "C1", "status": "broken", "how": "x"}]}, 1, "C1 broken")
        self.finish(1, "C1 broken"); self.assertNotEqual(self.last("finish")["result"], "PASS")

    def test_new_judging_files_are_noticed(self):
        self.ready(); (self.repo / "pytest.ini").write_text("x"); self.claude_builds()
        self.finish(2, "pytest.ini")

    def test_spec_criteria_must_all_be_in_the_contract(self):
        self.plan(); self.put("ledger.json", [ROW])
        (self.run_dir / "spec.md").write_text("C1: app works properly\nAC-2: more"); self.lock(2, "AC-2")

    def test_contract_left_over_from_an_earlier_job_is_refused(self):
        self.plan(); self.put("ledger.json", [ROW])
        for created in ("2026-01-01T00:00:00Z", ""):
            self.contract("build it", created); self.lock(2, "older than this job")
        self.contract("build it"); self.lock()

    def test_contract_ids_in_any_layout(self):
        sys.path.insert(0, str(HERE))
        from tandem import contract_mismatch as check
        for spec in ("| Billing | AC-1 | CSV |", "- [ ] **AC-1**\n  - CSV", "### AC-1\n\nCSV"):
            self.assertEqual(check({"AC-1": "CSV"}, spec), [], spec)
        self.assertEqual(check({"login": "x"}, "- login: x"), [])
        self.assertEqual(check({"AC-1": "a", "AC-2": "b"}, "- AC-1: a\n/goal Verify AC-1..AC-2"), ["AC-2 is in the contract only"])
        for extra in ("| Billing | AC-2 | more |", "| Billing | AC-2: more |", "- [ ] **AC-2** more", "2. AC-2: more", "### AC-2"):
            self.assertEqual(check({"AC-1": "CSV"}, "- AC-1: CSV\n" + extra), ["AC-2 is in the spec only"], extra)
        self.assertEqual(check({"AC-1": "CSV"}, "Follows AC-2 of the last job.\n- AC-1: CSV"), [])
        for family in ("R", "C"):
            self.assertEqual(check({family + "1": "x"}, f"{family}1. x\n{family}2. y"), [f"{family}2 is in the spec only"])
        self.assertEqual(len(check({"AC-1": "CSV"}, "- AC-12: CSV")), 2)

    def test_rival_moves_read_in_pieces_are_noticed(self):
        sys.path.insert(0, str(HERE))
        from tandem import opened_rival
        rival = {**PLAN, "next_moves": [{"move": f"move {w}", "caused_by": "x", "prepare_now": "y"} for w in "abcdefgh"]}
        log = self.run_dir / "x.log"
        step = lambda out: json.dumps({"item": {"type": "command_execution", "command": "jq", "aggregated_output": out}})
        log.write_text("\n".join(step(f"move {w}") for w in "abcde")); self.assertTrue(opened_rival(log, rival))
        log.write_text(step("move a\nordinary output")); self.assertFalse(opened_rival(log, rival))

    def test_leave_open_inside_a_protected_folder(self):
        (self.repo / "tests/keep.txt").write_text("k"); self.commit()
        self.ready(extra=("--leave-open", "tests/t.txt"))
        (self.repo / "tests/t.txt").write_text("changed as the spec says"); self.claude_builds()
        self.attack({**CLEAN, "files_reviewed": ["app.txt", "tests/t.txt"]}); self.finish()

    def test_new_tests_cannot_be_weakened_by_anyone(self):
        self.ready(extra=("--allow-new", "tests/test_*.py"))
        new = self.repo / "tests/test_new.py"
        new.write_text("exact"); self.claude_builds(); new.write_text("loose"); self.claude_builds("v3")
        answer = {**CLEAN, "files_reviewed": ["app.txt", "tests/test_new.py"]}
        self.attack(answer); self.finish(2, "tests/test_new.py")
        row = {**ROW, "id": "T1", "kind": "test-change", "covers": "tests/test_new.py", "head": self.git("rev-parse", "HEAD")}
        self.put("ledger.json", [ROW, row]); self.finish()
        self.put("ledger.json", [ROW]); self.lock(extra=("--allow-new", "tests/test_*.py"))
        self.attack(answer); self.finish(2, "tests/test_new.py")

    def test_high_risk_needs_both(self):
        self.ready(risk="high"); self.claude_builds(); self.attack(CLEAN)
        self.finish(2, "challenge-claude.json")

    def test_failed_attempt_must_be_resolved(self):
        self.ready(); self.build("edit"); self.commit()
        self.build("partial", 2); self.commit()
        self.finish(2, "build-astra-2.json did not finish cleanly")
        self.put("build-claude.json", {"builder": "claude", "sessions": ["cb"], "took_over": ["build-astra-2.json"]})
        self.finish(2, "challenge-astra.json")

    def test_killed_or_committing_build_is_unresolved(self):
        self.ready(); self.build("edit"); self.commit()
        self.build("commits", 1, "created commits"); self.finish(2, "build-astra-2.json")
        self.build("edit"); self.commit(); self.finish(2, "challenge-claude.json")
        (self.run_dir / "build-astra-4.json").write_text(""); self.finish(2, "build-astra-4.json")

    def test_adopt(self):
        self.ready(); self.claude_builds(); self.attack(CLEAN)
        part = self.run_dir
        self.run_dir = self.tmp / "new" / "whole"
        self.assertFalse(self.run_dir.exists())  # adopt starts the folder itself
        self.run_it("adopt", "--part", str(part), code=2, has="finish record")
        self.run_dir = part; self.finish()
        self.put("challenge-claude.json", {"late": "news"})
        self.run_dir = self.tmp / "new" / "whole"
        self.run_it("adopt", "--part", str(part), code=2, has="new evidence")
        (part / "challenge-claude.json").unlink()
        self.run_it("adopt", "--part", str(part), code=0)
        (self.run_dir / "spec.md").write_text("C1: app works properly")
        self.lock(); self.finish(2, "challenge-astra.json"); self.attack(CLEAN); self.finish()

    def test_finish(self):
        self.ready()
        (self.repo / "app.txt").write_text("v2"); self.commit()
        self.finish(2, "no successful build")
        self.claude_builds("v3")
        self.finish(2, "challenge-astra.json")
        self.attack(CLEAN); self.finish()
        self.finish(1, "Done contract: FAIL", STUB_DONE="FAIL")
        self.put("ledger.json", [ROW, {**ROW, "id": "B1", "kind": "defect"}])
        self.finish(2, "regression_test")
        self.put("ledger.json", [ROW])
        [p.write_text("edited") for p in self.run_dir.glob("challenge-astra-*.log")]; self.finish(2, "run log")
        self.attack(CLEAN)
        (self.repo / "app.txt").write_text("v4"); self.finish(1, "uncommitted")
        self.commit(); self.finish(2, "other commits")
        self.contract("another job"); self.contract_text("C1", "something easier"); self.finish(1, "contract changed")

    def contract_text(self, cid, text):
        (self.repo / ".claude/done/work/w1/contract.json").write_text(json.dumps({"goal": "g", "criteria": [{"id": cid, "text": text}]}))

    def test_finish_catches_weakened_tests_whoever_did_it(self):
        self.ready(); (self.repo / "tests/t.txt").write_text("weak"); self.claude_builds()
        self.finish(1, "protected files differ")

    def test_astra_cannot_clear_its_own_build(self):
        self.ready(); self.build("edit"); at = self.commit()
        self.attack(CLEAN)
        self.finish(2, "challenge-claude.json")
        base = self.last("lock")["base"]
        builder = json.loads((self.run_dir / "build-astra-1.json").read_text())["session"]
        mine = {**CLEAN, "by": "claude", "base": base, "head": at, "lock": self.lock_id}
        for used in (builder, "cp"):
            self.put("challenge-claude.json", {**mine, "session": used}); self.finish(2, "separate claude session")
        self.put("challenge-claude.json", {**mine, "session": "fresh"}); self.finish()

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_look(self):
        self.ready(screen="yes"); self.claude_builds(); self.attack(CLEAN)
        self.finish(2, "look-astra.json")
        clip = self.tmp / "clíp.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=3", str(clip)], check=True)
        ok = {"outcome": "holds", "findings": [], "summary": "s", "not_checked": []}
        look = lambda ans, code: self.run_it("look", "--video", str(clip), "--ask", "q", code=code, STUB_ANSWER=json.dumps(ans))
        look({**ok, "findings": [{"at_second": 1, "what": "w", "severity": "P1"}]}, 1); self.finish(1, "look-astra-1")
        first = [(self.run_dir / f"look-astra-1.{x}").read_bytes() for x in ("json", "log")]
        look(ok, 0); self.finish(1, "look-astra-1")  # looking again does not clear a fault
        self.assertEqual(first, [(self.run_dir / f"look-astra-1.{x}").read_bytes() for x in ("json", "log")])
        fault = re.search(r"F-[0-9a-f]{10}", json.dumps(self.finish(1)))[0]
        self.put("ledger.json", [ROW, {"id": "L1", "kind": "dismissed", "topic": "t", "status": "resolved", "decision": "d",
                 "evidence": "e", "covers": fault, "head": self.git("rev-parse", "HEAD"), "lock": self.lock_id}])
        self.finish()
        look({**ok, "outcome": "not-checked"}, 2); self.finish(1, "not-checked")
        look({**ok, "findings": [{"at_second": -1, "what": "w", "severity": "P2"}]}, 2)
        look(ok, 0); self.finish()
        os.utime(clip, (1, 1)); look(ok, 1); os.utime(clip)
        clip.write_bytes(b"swapped"); self.finish(2, "replaced")


if __name__ == "__main__":
    unittest.main()
