"""Gate scripts feed a child's stdin as exact bytes, through stdin_bytes.run only.

04/12/2026: ci_mirror.sync_stand_in sent `git update-ref --stdin` its commands with
text=True. On Windows Python wrote each "\\n" as "\\r\\n", git refused the first line
("expected SP but got: ?", exit 128), and every workflow job with an actions/checkout step
failed in the CI mirror, so `pr_release_gate.py issue` could never pass from a Windows PC.
Four more calls fed reviewer prompts and the WSL gate payload the same way.

The design fix is one owner (scripts/stdin_bytes.py). These tests hold it:
- a static scan of every gate script: `input=` reaches subprocess only through
  stdin_bytes.run (or `.communicate` on a byte-mode Popen), and no Popen with a stdin pipe
  is in text mode. This one fails on every platform, not only on Windows;
- the helper sends UTF-8 bytes with LF line ends exactly as given, and refuses text mode;
- a real `git update-ref --stdin` accepts a multi-line feed through the helper;
- sync_stand_in copies remote-tracking branches and tags into a real stand-in.
"""
import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import stdin_bytes  # noqa: E402

HELPER = "stdin_bytes.py"

# DESIGN (three review rounds, one finding kind: "a stdin feed the scan did not recognise").
# Round 1 (b981c48b): text mode passed through **{...} and a positional stdin pipe.
# Round 2 (bf87d75a): `import subprocess as alias` hid the callee's name.
# Round 3 (c7c376c1): `stdin=-1` (no PIPE name) plus `child.stdin.writelines(text)`.
# Each came from the scan listing what is BAD (names, then channels); Python always has one
# more. So the stdin rules are now an allow-list of the only forms the gate scripts use,
# checked on EVERY call and attribute in the file:
#   1. an `input=` keyword                      only on .communicate, and visibly bytes
#   2. a .communicate argument                  visibly bytes (`x.encode(...)` or b"...")
#   3. a `stdin=` keyword                       exactly subprocess.DEVNULL, or exactly
#                                               subprocess.PIPE on a call with no text-mode
#                                               option and no ** expansion; nothing else
#   3b. a `.stdin` attribute                    only `sys.stdin`; a child's .stdin (write,
#                                               writelines, fileno, a text wrapper) never
#   4. a positional argument naming *.PIPE      never
#   5. a `**` expansion                         sigint_kwargs(), or dict literals whose
#                                               keys are constants outside STDIN_KEYS
#   6. on a PROCESS call (subprocess.<fn>(...) or a name containing "runner"): one
#      positional argument only, and no `*args`
#   7. subprocess reached other than by its own name (`import ... as`, `from subprocess
#      import`, getattr/import_module/__import__ on "subprocess")   never
#   8. a subprocess callable used as a value (`p = subprocess.Popen`)   never, except as
#      the default of a parameter named `runner`
# Rules 7 and 8 are what make rule 6 sound: with no alias and no stored callable, a process
# call can only be spelled subprocess.<fn>(...) or runner(...).
# Every feed of text therefore has to go through stdin_bytes.run, whose data argument is
# positional and which refuses text-mode options itself.
# NAMED LIMIT (founder's rule, 04/11/2026: a kind the design cannot close is recorded, then
# no longer tested for). Round 4 (ae4fc8e0) found K1 a fourth time, every case a deliberate
# use of Python's dynamic names: `sys` rebound to a Popen, a local `def sigint_kwargs()`
# shadowing the audited one, `getattr(p, "stdin")`. A static scan cannot know what a name
# holds at run time, so this scan guards the ACCIDENTAL fault (an ordinary spelling of a
# text-mode feed, as in the 04/12/2026 bug), not code written to evade it. Outside it:
# code built at run time (eval/exec, a string handed to a shell, a native extension); any
# name the scan trusts (sys, subprocess, sigint_kwargs, stdin_bytes, runner) rebound or
# shadowed; and a computed attribute (getattr) that reaches a child's stdin. Review, not
# this test, owns deliberate evasion.
# The scan covers every gate script INCLUDING the helper; its one audited subprocess call
# inside run() is the only exemption (round 4: the helper was outside its own scan).
AUDITED_HELPER_CALL = "proc = (runner or subprocess.run)(cmd, input=payload, **kwargs)"
SUBPROCESS_VALUES = {"PIPE", "DEVNULL", "STDOUT", "CalledProcessError", "TimeoutExpired",
                     "CompletedProcess", "SubprocessError"}
STDIN_KEYS = {"input", "stdin", *stdin_bytes.TEXT_MODE_KEYS}


def _name(func) -> str:
    if isinstance(func, ast.Attribute):
        return f"{_name(func.value)}.{func.attr}"
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Call):
        return _name(func.func) + "()"
    return "?"


def _is_pipe(node) -> bool:
    return isinstance(node, (ast.Attribute, ast.Name)) and _name(node).endswith("PIPE")


def _visibly_bytes(node) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, bytes)
    return isinstance(node, ast.Call) and _name(node.func).endswith(".encode")


def _safe_expansion(node) -> bool:
    if isinstance(node, ast.Call) and _name(node.func) == "sigint_kwargs" and not node.args:
        return True
    if isinstance(node, ast.Dict):
        return all(isinstance(k, ast.Constant) and isinstance(k.value, str)
                   and k.value not in STDIN_KEYS for k in node.keys)
    if isinstance(node, ast.IfExp):
        return _safe_expansion(node.body) and _safe_expansion(node.orelse)
    return False


def _mentions_subprocess(node) -> bool:
    return any(isinstance(n, ast.Constant) and n.value == "subprocess" for n in ast.walk(node))


def text_mode_stdin_findings(source: str, filename: str) -> list[str]:
    """Every channel in `source` through which a child's stdin could be fed other than
    stdin_bytes.run, whatever the callee is called."""
    found = []
    tree = ast.parse(source, filename)
    callees = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    runner_defaults = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.arguments):
            positional = [*n.posonlyargs, *n.args]
            pairs = list(zip(positional[len(positional) - len(n.defaults):], n.defaults))
            pairs += [(a, d) for a, d in zip(n.kwonlyargs, n.kw_defaults) if d is not None]
            runner_defaults |= {id(d) for a, d in pairs if a.arg == "runner"}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr == "stdin"
                and not (isinstance(node.value, ast.Name) and node.value.id == "sys")):
            found.append(f"{filename}:{node.lineno} uses {ast.unparse(node)}: a child's stdin is "
                         f"fed only through stdin_bytes.run or a byte .communicate")
            continue
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "subprocess" and id(node) not in callees
                and id(node) not in runner_defaults and node.attr not in SUBPROCESS_VALUES
                and not node.attr.isupper()):
            found.append(f"{filename}:{node.lineno} subprocess.{node.attr} used as a value")
            continue
        if isinstance(node, ast.Import):
            found += [f"{filename}:{node.lineno} imports subprocess as {a.asname}"
                      for a in node.names if a.name == "subprocess" and a.asname]
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            found.append(f"{filename}:{node.lineno} imports names from subprocess")
            continue
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        where = f"{filename}:{node.lineno} {name}"
        keys = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        text_keys = sorted(set(keys) & set(stdin_bytes.TEXT_MODE_KEYS))
        if name in ("getattr", "importlib.import_module", "__import__") and \
                _mentions_subprocess(node):
            found.append(f"{where} reaches subprocess by a computed name")
        if "input" in keys and not (name.endswith(".communicate")
                                    and _visibly_bytes(keys["input"])):
            found.append(f"{where}(input=...) feeds stdin outside stdin_bytes.run")
        if name.endswith(".communicate") and node.args and not _visibly_bytes(node.args[0]):
            found.append(f"{where} feeds stdin a value that is not visibly bytes")
        if "stdin" in keys:
            value = _name(keys["stdin"])
            byte_pipe = (value == "subprocess.PIPE" and not text_keys
                         and all(kw.arg for kw in node.keywords))
            if value != "subprocess.DEVNULL" and not byte_pipe:
                found.append(f"{where} stdin={ast.unparse(keys['stdin'])} is not DEVNULL or a "
                             f"byte-mode subprocess.PIPE")
        if any(_is_pipe(arg) for arg in node.args):
            found.append(f"{where} passes a pipe positionally")
        last = name.rsplit(".", 1)[-1]
        process = ((name.startswith("subprocess.") and last not in SUBPROCESS_VALUES)
                   or "runner" in last)
        if process and any(isinstance(arg, ast.Starred) for arg in node.args):
            found.append(f"{where} passes *args: a stdin feed could hide inside")
        if process and len(node.args) > 1:
            found.append(f"{where} has {len(node.args)} positional arguments; stdin could be one")
        for kw in node.keywords:
            if kw.arg is None and not _safe_expansion(kw.value):
                found.append(f"{where} expands **{ast.unparse(kw.value)[:40]}: "
                             f"a stdin feed could hide inside")
        if name == "stdin_bytes.run" and text_keys:
            found.append(f"{where} passes text-mode option(s) {text_keys} to the helper")
    return found


def helper_findings(source: str) -> list[str]:
    """Scan the helper itself. Its one audited call is exempt by its exact line, and only
    while that line appears exactly once and inside run()."""
    tree = ast.parse(source)
    run_def = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"]
    lines = source.splitlines()
    audited = [i + 1 for i, line in enumerate(lines) if line.strip() == AUDITED_HELPER_CALL]
    found = text_mode_stdin_findings(source, HELPER)
    if len(run_def) != 1 or len(audited) != 1 or not (
            run_def[0].lineno <= audited[0] <= run_def[0].end_lineno):
        return found + [f"{HELPER}: the audited call is not exactly once inside run()"]
    return [f for f in found if not f.startswith(f"{HELPER}:{audited[0]} ")]


class StaticScanTests(unittest.TestCase):
    def test_no_gate_script_feeds_stdin_in_text_mode(self):
        files = sorted(SCRIPTS.glob("*.py"))
        # Positive control on the scope: the scan saw the gate scripts, the helper and its callers.
        self.assertGreater(len(files), 20, [p.name for p in files])
        self.assertIn(HELPER, [p.name for p in files])
        findings, callers = [], 0
        for path in files:
            source = path.read_text(encoding="utf-8")
            if path.name == HELPER:
                findings += helper_findings(source)
            else:
                findings += text_mode_stdin_findings(source, path.name)
            callers += source.count("stdin_bytes.run(")
        self.assertEqual(findings, [])
        self.assertGreaterEqual(callers, 7, "the seven stdin feeds should all call the helper")

    def test_the_helper_exemption_covers_its_one_call_only(self):
        source = (SCRIPTS / HELPER).read_text(encoding="utf-8")
        # Control: without the exemption the audited call itself is a finding.
        self.assertTrue(text_mode_stdin_findings(source, HELPER))
        self.assertEqual(helper_findings(source), [])
        probe = ('\n\ndef _probe_unscanned_owner():\n'
                 '    subprocess.run(["cat"], input="x\\n", text=True)\n')
        self.assertTrue(helper_findings(source + probe), "round 4: a second feed in the helper")
        moved = source + "\n\ndef other(cmd, payload, runner=None, **kwargs):\n    " + \
            AUDITED_HELPER_CALL + "\n"
        self.assertTrue(helper_findings(moved), "the exempt line copied elsewhere")

    def test_the_scan_fires_on_each_form_of_the_fault(self):
        planted = {
            "text=True": 'subprocess.run(["git"], input="x\\n", text=True)\n',
            "universal_newlines": 'subprocess.check_output(["git"], input="x", universal_newlines=True)\n',
            "encoding": 'subprocess.run(["git"], input="x", encoding="utf-8")\n',
            "bytes, bypassing the owner": 'subprocess.run(["git"], input=b"x")\n',
            "injected runner": 'runner(args, input=payload, text=True)\n',
            "any callee with input": 'shell.run_it(["git"], input="x")\n',
            "text-mode Popen": 'subprocess.Popen(["git"], stdin=subprocess.PIPE, text=True)\n',
            "run with **dict": 'subprocess.run(["git"], **{"input": "x\\n", "text": True})\n',
            "Popen with **dict": 'subprocess.Popen(["git"], **{"stdin": subprocess.PIPE, "text": True})\n',
            "run with **name": 'subprocess.run(["git"], **kw)\n',
            "Popen positional stdin": 'subprocess.Popen(["git"], -1, None, subprocess.PIPE, text=True)\n',
            "*args": 'subprocess.run(*args)\n',
            "run positional stdin, no PIPE name": 'subprocess.run(["git"], -1, None, -1, text=True)\n',
            "stored callable": 'p = subprocess.Popen\np(["git"], stdin=-1, text=True)\n',
            "runner *args": 'runner(*argv)\n',
            "check_output 2 positionals": 'subprocess.check_output(["git"], None)\n',
            "from-import alias": 'from subprocess import run as go\ngo(["git"], input="x", text=True)\n',
            "module alias (round 2)":
                'import subprocess as process_alias\n'
                'unsafe = process_alias.Popen(["git"], **{"stdin": process_alias.PIPE, "text": True})\n'
                'unsafe.communicate("".join(commands))\n',
            "module alias, no **": 'import subprocess as sp\np = sp.Popen(["git"], stdin=sp.PIPE, text=True)\n',
            "communicate with text": 'proc.communicate("update a b\\n")\n',
            "communicate input= text": 'proc.communicate(input=prompt)\n',
            "stdin.write text": 'proc.stdin.write("x\\n")\n',
            "round 3: int pipe + writelines":
                'child = subprocess.Popen(["git", "update-ref", "--stdin"], stdin=-1, encoding="utf-16")\n'
                'child.stdin.writelines(["update refs/heads/a b\\n"])\n',
            "int pipe alone": 'subprocess.Popen(["git"], stdin=-1)\n',
            "pipe held in a name": 'subprocess.Popen(["git"], stdin=pipe)\n',
            "byte pipe written later": 'p = subprocess.Popen(["git"], stdin=subprocess.PIPE)\np.stdin.write(b"x")\n',
            "text wrapper": 'io.TextIOWrapper(child.stdin).write("x")\n',
            "fileno": 'os.write(child.stdin.fileno(), b"x")\n',
            "PIPE plus ** expansion": 'subprocess.Popen(["git"], stdin=subprocess.PIPE, **sigint_kwargs())\n',
            "getattr": 'getattr(__import__("subprocess"), "run")(["git"])\n',
            "import_module": 'importlib.import_module("subprocess").run(["git"])\n',
            "helper given text mode": 'stdin_bytes.run(["git"], "x", text=True)\n',
            "helper given **": 'stdin_bytes.run(["git"], "x", **kw)\n',
        }
        for label, source in planted.items():
            with self.subTest(label):
                self.assertTrue(text_mode_stdin_findings(source, "planted.py"), label)

    def test_the_scan_admits_the_sanctioned_forms(self):
        allowed = ('stdin_bytes.run(["git"], "x\\n", capture_output=True)\n'
                   'stdin_bytes.run(["git"], "x\\n", runner=runner, decode=False)\n'
                   'p = subprocess.Popen(["x"], stdin=subprocess.PIPE)\n'
                   'p.communicate(input=prompt.encode(), timeout=5)\n'
                   'p.communicate(b"x")\n'
                   'p.communicate(timeout=5)\n'
                   'subprocess.run(["git"], stdin=subprocess.DEVNULL, text=True)\n'
                   'subprocess.run(cmd, cwd=root, env=env, **sigint_kwargs())\n'
                   'verify(**{"push_command": c} if push else {"published": []})\n'
                   'print(*lines)\n'
                   'git(root, *args)\n'
                   'def hook(inner, runner=subprocess.run):\n    pass\n'
                   'flags = subprocess.CREATE_NEW_PROCESS_GROUP\n'
                   'done = subprocess.CompletedProcess(cmd, 0, out, err)\n'
                   'payload = json.load(sys.stdin)\n')
        self.assertEqual(text_mode_stdin_findings(allowed, "ok.py"), [])

    def test_every_allowed_expansion_carries_no_stdin_key(self):
        import pr_release_gate
        self.assertFalse(set(pr_release_gate.sigint_kwargs()) & STDIN_KEYS)


class GateLoaderTests(unittest.TestCase):
    def test_the_gate_loads_its_sibling_helper_not_a_foreign_one(self):
        # Round 4: an import search let a foreign stdin_bytes (earlier on sys.path, or
        # already in sys.modules) stand in for the helper and forge a passing WSL result.
        import importlib.util
        import pr_release_gate
        with tempfile.TemporaryDirectory() as tmp:
            foreign = Path(tmp) / HELPER
            foreign.write_bytes(b"FOREIGN = True\n")
            spec = importlib.util.spec_from_file_location("stdin_bytes", foreign)
            fake = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fake)
            saved_path, saved_mod = list(sys.path), sys.modules.get("stdin_bytes")
            sys.path.insert(0, tmp)
            sys.modules["stdin_bytes"] = fake
            try:
                module = pr_release_gate._stdin_bytes()
            finally:
                sys.path[:] = saved_path
                if saved_mod is None:
                    sys.modules.pop("stdin_bytes", None)
                else:
                    sys.modules["stdin_bytes"] = saved_mod
        self.assertEqual(Path(module.__file__).resolve(), (SCRIPTS / HELPER).resolve())
        self.assertFalse(hasattr(module, "FOREIGN"))
        self.assertTrue(callable(module.run))


ECHO_BYTES = "import sys; sys.stdout.write(sys.stdin.buffer.read().hex())"


class HelperTests(unittest.TestCase):
    def test_fed_text_reads_bytes_and_refuses_text_mode(self):
        self.assertEqual(stdin_bytes.fed_text({"input": "zwei é\n".encode("utf-8")}), "zwei é\n")
        for bad in ({"input": "text\n"}, {}):
            with self.subTest(bad), self.assertRaises(TypeError):
                stdin_bytes.fed_text(bad)

    def test_str_is_sent_as_utf8_with_lf_exactly(self):
        data = "update a b\nzwei é\n"
        proc = stdin_bytes.run([sys.executable, "-c", ECHO_BYTES], data,
                               capture_output=True, check=True)
        self.assertEqual(bytes.fromhex(proc.stdout), data.encode("utf-8"))

    def test_bytes_are_sent_unchanged_and_can_come_back_as_bytes(self):
        data = b"a\r\nb\n\xff"
        proc = stdin_bytes.run([sys.executable, "-c", ECHO_BYTES], data, decode=False,
                               capture_output=True, check=True)
        self.assertIsInstance(proc.stdout, bytes)
        self.assertEqual(bytes.fromhex(proc.stdout.decode()), data)

    def test_output_is_read_as_text_mode_would_read_it(self):
        writer = "import sys; sys.stdout.buffer.write(b'one\\r\\ntwo\\rthree\\n\\xc3\\xa9')"
        proc = stdin_bytes.run([sys.executable, "-c", writer], "", capture_output=True, check=True)
        self.assertEqual(proc.stdout, "one\ntwo\nthree\né")

    def test_text_mode_options_are_refused(self):
        for key in stdin_bytes.TEXT_MODE_KEYS:
            with self.subTest(key), self.assertRaises(TypeError):
                stdin_bytes.run([sys.executable, "-c", "pass"], "x", **{key: True})

    def test_a_replaced_subprocess_run_is_still_called(self):
        # The default runner is looked up at call time. Bound as a default argument, it
        # ignored tests that replace subprocess.run (test_codex_receives_contract.py).
        from unittest import mock
        fake = mock.Mock(return_value=subprocess.CompletedProcess(["x"], 0, b"", b""))
        with mock.patch.object(subprocess, "run", fake):
            stdin_bytes.run(["x"], "a\n", capture_output=True)
        fake.assert_called_once()
        self.assertEqual(fake.call_args.kwargs["input"], b"a\n")

    def test_an_injected_runner_receives_bytes(self):
        seen = {}

        def runner(cmd, **kwargs):
            seen.update(kwargs)
            return subprocess.CompletedProcess(cmd, 0, b"ok\r\n", b"")
        proc = stdin_bytes.run(["x"], "a\nb", runner=runner, capture_output=True)
        self.assertEqual(seen["input"], b"a\nb")
        self.assertNotIn("text", seen)
        self.assertEqual(proc.stdout, "ok\n")


def _git(d, *args) -> str:
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t",
                           *args], check=True, capture_output=True).stdout.decode().strip()


class GitFeedTests(unittest.TestCase):
    """The reported fault, on real git: a multi-line update-ref --stdin feed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.repo = self.base / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        (self.repo / "f").write_text("1")
        _git(self.repo, "add", "f")
        _git(self.repo, "commit", "-qm", "one")
        self.sha = _git(self.repo, "rev-parse", "HEAD")

    def test_update_ref_stdin_accepts_a_multi_line_feed(self):
        feed = f"update refs/heads/a {self.sha}\nupdate refs/heads/b {self.sha}\n"
        stdin_bytes.run(["git", "-C", str(self.repo), "update-ref", "--stdin"], feed,
                        check=True, capture_output=True)
        self.assertEqual(_git(self.repo, "rev-parse", "refs/heads/a", "refs/heads/b"),
                         f"{self.sha}\n{self.sha}")

    def test_sync_stand_in_copies_remote_tracking_refs_and_tags(self):
        import ci_mirror
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.sha)
        _git(self.repo, "update-ref", "refs/remotes/origin/feature", self.sha)
        _git(self.repo, "tag", "v1", self.sha)
        stand_in = self.base / "origin" / "acme" / "widget.git"
        subprocess.run(["git", "init", "-q", "--bare", str(stand_in)], check=True)
        # Bytes, as build_stand_in writes it: write_text would add a CR on Windows.
        (stand_in / "objects" / "info" / "alternates").write_bytes(
            (self.repo / ".git" / "objects").as_posix().encode() + b"\n")
        ci_mirror.sync_stand_in(self.repo, stand_in)
        refs = _git(stand_in, "for-each-ref", "--format=%(refname) %(objectname)")
        for ref in ("refs/heads/main", "refs/heads/feature", "refs/tags/v1"):
            self.assertIn(ref, refs)
        self.assertIn(f"refs/heads/feature {self.sha}", refs)


if __name__ == "__main__":
    unittest.main()
