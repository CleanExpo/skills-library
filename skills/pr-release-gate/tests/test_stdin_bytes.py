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


def _name(func) -> str:
    if isinstance(func, ast.Attribute):
        return f"{_name(func.value)}.{func.attr}"
    if isinstance(func, ast.Name):
        return func.id
    return "?"


def _is_pipe(node) -> bool:
    return _name(node).endswith("PIPE")


def text_mode_stdin_findings(source: str, filename: str) -> list[str]:
    """Every way `source` feeds a child's stdin other than through stdin_bytes.run."""
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        keys = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        text_keys = sorted(set(keys) & set(stdin_bytes.TEXT_MODE_KEYS))
        if "input" in keys and not name.endswith(".communicate"):
            if name not in ("stdin_bytes.run", "run") or filename == HELPER:
                found.append(f"{filename}:{node.lineno} {name}(input=...) does not go through "
                             f"stdin_bytes.run")
            elif name == "run":
                found.append(f"{filename}:{node.lineno} bare run(input=...): call "
                             f"stdin_bytes.run by its module name")
        if name.endswith("Popen") and "stdin" in keys and _is_pipe(keys["stdin"]) and text_keys:
            found.append(f"{filename}:{node.lineno} {name} writes stdin in text mode ({text_keys})")
    return found


class StaticScanTests(unittest.TestCase):
    def test_no_gate_script_feeds_stdin_in_text_mode(self):
        files = sorted(p for p in SCRIPTS.glob("*.py") if p.name != HELPER)
        # Positive control on the scope: the scan saw the gate scripts and the helper's callers.
        self.assertGreater(len(files), 20, [p.name for p in files])
        findings, callers = [], 0
        for path in files:
            source = path.read_text(encoding="utf-8")
            findings += text_mode_stdin_findings(source, path.name)
            callers += source.count("stdin_bytes.run(")
        self.assertEqual(findings, [])
        self.assertGreaterEqual(callers, 7, "the seven stdin feeds should all call the helper")

    def test_the_scan_fires_on_each_form_of_the_fault(self):
        planted = {
            "text=True": 'subprocess.run(["git"], input="x\\n", text=True)\n',
            "universal_newlines": 'subprocess.check_output(["git"], input="x", universal_newlines=True)\n',
            "encoding": 'subprocess.run(["git"], input="x", encoding="utf-8")\n',
            "bytes, bypassing the owner": 'subprocess.run(["git"], input=b"x")\n',
            "injected runner": 'runner(args, input=payload, text=True)\n',
            "text-mode Popen": 'subprocess.Popen(["git"], stdin=subprocess.PIPE, text=True)\n',
        }
        for label, source in planted.items():
            with self.subTest(label):
                self.assertTrue(text_mode_stdin_findings(source, "planted.py"), label)

    def test_the_scan_admits_the_sanctioned_forms(self):
        allowed = ('stdin_bytes.run(["git"], "x\\n", capture_output=True)\n'
                   'p = subprocess.Popen(["x"], stdin=subprocess.PIPE)\n'
                   'p.communicate(input=b"x", timeout=5)\n'
                   'subprocess.run(["git"], stdin=subprocess.DEVNULL, text=True)\n')
        self.assertEqual(text_mode_stdin_findings(allowed, "ok.py"), [])


ECHO_BYTES = "import sys; sys.stdout.write(sys.stdin.buffer.read().hex())"


class HelperTests(unittest.TestCase):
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
