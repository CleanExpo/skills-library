"""Two Windows faults of the release gate, seen on the PC on 14/12/2026 (UNI-4000).

1. `provision()` inherited NODE_ENV=production from the shell, so `npm ci` skipped the dev
   dependencies the checks then needed. CI's install step has no such variable.
2. Gate scripts read their own templates, briefs and records with no encoding, which is the
   locale's (cp1252 on Windows), so a non-ASCII character in one raised UnicodeDecodeError
   or was decoded wrongly. CI is Linux and reads UTF-8.

CATCHES: NODE_ENV (and nothing else) failing to be dropped from the install environment;
a text read or write in scripts/ that names no encoding, found by parsing every script, so a
new one cannot be added later; a brief with non-ASCII text refused under a non-UTF-8 default.
MISSES: a real cp1252 locale. The default is simulated with a US-ASCII one (macOS and Linux
cannot select cp1252), which fails on the same bytes. Subprocess output decoding
(`text=True`) is a separate class and is not tested here.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


gate = load("pr_release_gate_windows_faults", SCRIPTS / "pr_release_gate.py")

PROBE = ("import os,sys;open(sys.argv[1],'w',encoding='utf-8').write("
         "repr((os.environ.get('NODE_ENV'),os.environ.get('GATE_PROBE_KEEP'))))")


class ProvisionEnvironment(unittest.TestCase):
    def test_install_does_not_inherit_node_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "probe.py").write_text(PROBE, encoding="utf-8")
            seen = root / "seen.txt"
            command = f'"{sys.executable}" probe.py "{seen}"'
            saved = (gate.ensure_node, gate.provision_steps, dict(os.environ))
            gate.ensure_node = lambda r: None
            gate.provision_steps = lambda r: [(root, command)]
            os.environ["NODE_ENV"] = "production"
            os.environ["GATE_PROBE_KEEP"] = "yes"
            try:
                gate.provision(root)
            finally:
                gate.ensure_node, gate.provision_steps = saved[0], saved[1]
                os.environ.clear()
                os.environ.update(saved[2])
            # NODE_ENV gone; every other variable the install needs still arrives.
            self.assertEqual(seen.read_text(encoding="utf-8"), "(None, 'yes')")

    def test_provision_env_keeps_the_git_redirect_strip(self):
        saved = dict(os.environ)
        os.environ["GIT_DIR"] = "/elsewhere"
        os.environ["GIT_CONFIG_COUNT"] = "1"
        os.environ["NODE_ENV"] = "production"
        try:
            env = gate.provision_env()
        finally:
            os.environ.clear()
            os.environ.update(saved)
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertNotIn("NODE_ENV", env)


# Calls that open a file in text mode unless the mode says "b", and the position of the mode
# argument. The temporary-file forms are binary unless a text mode is given; open() and
# fdopen() are text unless it says "b".
TEXT_BY_DEFAULT = {"open": 1, "fdopen": 1}
BINARY_BY_DEFAULT = {"NamedTemporaryFile": 0, "TemporaryFile": 0, "SpooledTemporaryFile": 1}
NOT_FILES = ("os", "webbrowser", "tarfile", "zipfile", "gzip")


def text_io_without_encoding(path: Path) -> list[str]:
    """`file:line call` for every text-mode read or write in `path` that names no encoding."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        receiver = ast.unparse(func.value) if isinstance(func, ast.Attribute) else ""
        if name in ("read_text", "write_text"):
            text_mode = True
        elif name in TEXT_BY_DEFAULT or name in BINARY_BY_DEFAULT:
            if name == "open" and receiver in NOT_FILES:
                continue
            index = TEXT_BY_DEFAULT.get(name, BINARY_BY_DEFAULT.get(name))
            if name == "open" and receiver:  # path.open(mode): the receiver is the file
                index = 0
            mode = None
            if len(node.args) > index and isinstance(node.args[index], ast.Constant):
                mode = node.args[index].value
            for keyword in node.keywords:
                if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                    mode = keyword.value.value
            if name in BINARY_BY_DEFAULT:
                text_mode = isinstance(mode, str) and "b" not in mode
            else:
                text_mode = not (isinstance(mode, str) and "b" in mode)
        else:
            continue
        if text_mode and "encoding" not in {k.arg for k in node.keywords}:
            found.append(f"{path.name}:{node.lineno} {ast.unparse(node)[:80]}")
    return found


class EncodingIsNamed(unittest.TestCase):
    def test_detector_sees_the_bare_forms(self):
        """Positive control: the scan finds each bare form, and passes the named and binary ones."""
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "sample.py"
            sample.write_text(
                "p.read_text()\np.write_text('x')\nopen('f')\nopen('f', 'w')\np.open('a')\n"
                "p.read_text(encoding='utf-8')\nopen('f', 'rb')\nos.open('f', 0)\n"
                "p.read_text(errors='replace')\n"
                "os.fdopen(fd)\nos.fdopen(fd, 'wb')\ntempfile.NamedTemporaryFile('w')\n"
                "tempfile.NamedTemporaryFile()\ntempfile.NamedTemporaryFile(mode='w+', suffix='.sh')\n"
                "tempfile.NamedTemporaryFile('w', encoding='utf-8')\n", encoding="utf-8")
            self.assertEqual([line.split(" ")[0] for line in text_io_without_encoding(sample)],
                             ["sample.py:1", "sample.py:2", "sample.py:3", "sample.py:4",
                              "sample.py:5", "sample.py:9", "sample.py:10", "sample.py:12",
                              "sample.py:14"])

    def test_every_gate_script_names_its_text_encoding(self):
        scripts = sorted(SCRIPTS.glob("*.py")) + sorted((ROOT / "install").glob("*.py"))
        self.assertGreater(len(scripts), 20, "the scan found no gate scripts to read")
        bare = [hit for script in scripts for hit in text_io_without_encoding(script)]
        self.assertEqual(bare, [], "a text read or write with no encoding is the locale's, "
                                   "cp1252 on Windows; name encoding='utf-8'")

    def test_a_non_ascii_brief_is_read_under_a_non_utf8_default(self):
        """independent_review.brief_problem read the brief with the locale's encoding."""
        with tempfile.TemporaryDirectory() as tmp:
            brief = Path(tmp) / "brief.md"
            brief.write_text("INDEPENDENT REVIEWER. café — ✓ “quoted”\n"
                             "FAILURE-PATH INVENTORY: not applicable - docs only\n", encoding="utf-8")
            code = ("import importlib.util,sys;"
                    f"s=importlib.util.spec_from_file_location('ir',{str(SCRIPTS / 'independent_review.py')!r});"
                    "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
                    "print('PROBLEM:',m.brief_problem(sys.argv[1]))")
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
            env.update(PYTHONUTF8="0", PYTHONCOERCECLOCALE="0", LC_ALL="C")
            done = subprocess.run([sys.executable, "-c", code, str(brief)], env=env,
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 0, done.stderr[-600:])
            self.assertIn("PROBLEM: None", done.stdout)


if __name__ == "__main__":
    unittest.main()
