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


# Every API that opens a text stream, by signature. Resolved per call, never guessed from a name:
#   mode:     position of the `mode` argument (None: the call is always text)
#   default:  "text" or "binary" when no mode is given
#   text_if:  a constant mode is text when it contains none of these letters ("b"), or only when it
#             contains this one ("t": the compressed-file openers are binary unless "t" is named)
#   enc:      position of the `encoding` argument
# A mode that is not a constant is ambiguous and counted as text: name the encoding or use a constant.
# `encoding=None` and a missing encoding are the same thing: the locale's.
SPECS = {
    "open":                  dict(mode=1, default="text", enc=3),     # builtins and io
    "path.open":             dict(mode=0, default="text", enc=2),     # a bound Path.open
    "fdopen":                dict(mode=1, default="text", enc=3),
    "NamedTemporaryFile":    dict(mode=0, default="binary", enc=2),
    "TemporaryFile":         dict(mode=0, default="binary", enc=2),
    "SpooledTemporaryFile":  dict(mode=1, default="binary", enc=3),
    "gzip.open":             dict(mode=1, default="binary", enc=3, text_if="t"),
    "bz2.open":              dict(mode=1, default="binary", enc=3, text_if="t"),
    "lzma.open":             dict(mode=1, default="binary", enc=3, text_if="t"),
    "TextIOWrapper":         dict(mode=None, default="text", enc=1),
    "read_text":             dict(mode=None, default="text", enc=0),
    "write_text":            dict(mode=None, default="text", enc=1),
}
NOT_TEXT_OPENERS = ("os", "webbrowser", "tarfile", "zipfile", "codecs", "Image")


def spec_for(func: ast.expr):
    """The SPECS row for a call's function, or None when the call opens no text stream."""
    if isinstance(func, ast.Name):
        return SPECS.get(func.id)
    if not isinstance(func, ast.Attribute):
        return None
    receiver = ast.unparse(func.value)
    if func.attr == "open":
        if receiver in NOT_TEXT_OPENERS:
            return None
        if receiver in ("gzip", "bz2", "lzma"):
            return SPECS[f"{receiver}.open"]
        return SPECS["open"] if receiver in ("io", "builtins") else SPECS["path.open"]
    return SPECS.get(func.attr)


def names_encoding(node: ast.Call, spec: dict) -> bool:
    for keyword in node.keywords:
        if keyword.arg == "encoding":
            return not (isinstance(keyword.value, ast.Constant) and keyword.value.value is None)
    if len(node.args) > spec["enc"]:
        arg = node.args[spec["enc"]]
        return not (isinstance(arg, ast.Constant) and arg.value is None)
    return False


def is_text(node: ast.Call, spec: dict) -> bool:
    index, mode = spec["mode"], None
    if index is None:
        return True
    given = node.args[index] if len(node.args) > index else None
    for keyword in node.keywords:
        if keyword.arg == "mode":
            given = keyword.value
    if given is None:
        return spec["default"] == "text"
    if not (isinstance(given, ast.Constant) and isinstance(given.value, str)):
        return True  # ambiguous: counted as text
    mode = given.value
    if "text_if" in spec:
        return spec["text_if"] in mode
    return "b" not in mode


def text_io_without_encoding(path: Path) -> list[str]:
    """`file:line call` for every text-mode read or write in `path` that names no encoding."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        spec = spec_for(node.func)
        if spec and is_text(node, spec) and not names_encoding(node, spec):
            found.append(f"{path.name}:{node.lineno} {ast.unparse(node)[:80]}")
    return found


class EncodingIsNamed(unittest.TestCase):
    def test_detector_sees_the_bare_forms(self):
        """Positive control: each bare form on a line below is found; the named and binary ones are not."""
        lines = [
            ("p.read_text()", True), ("p.write_text('x')", True), ("open('f')", True),
            ("open('f', 'w')", True), ("p.open('a')", True), ("p.read_text(encoding='utf-8')", False),
            ("open('f', 'rb')", False), ("os.open('f', 0)", False), ("p.read_text(errors='replace')", True),
            ("os.fdopen(fd)", True), ("os.fdopen(fd, 'wb')", False), ("tempfile.NamedTemporaryFile('w')", True),
            ("tempfile.NamedTemporaryFile()", False),
            ("tempfile.NamedTemporaryFile(mode='w+', suffix='.sh')", True),
            ("tempfile.NamedTemporaryFile('w', encoding='utf-8')", False),
            ("open('f', encoding=None)", True), ("p.read_text(encoding='cp1252')", False),
            ("open('f', 'r', -1, 'utf-8')", False), ("io.open('brief.md', 'r')", True),
            ("io.open('input', 'rb')", False), ("gzip.open('f', 'rt')", True), ("gzip.open('f')", False),
            ("io.TextIOWrapper(raw)", True), ("io.TextIOWrapper(raw, 'utf-8')", False),
            ("tempfile.NamedTemporaryFile(mode=m)", True), ("p.write_text('x', 'utf-8')", False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "sample.py"
            sample.write_text("\n".join(source for source, _ in lines) + "\n", encoding="utf-8")
            found = [int(hit.split(" ")[0].split(":")[1]) for hit in text_io_without_encoding(sample)]
        self.assertEqual(found, [n for n, (_, bare) in enumerate(lines, 1) if bare])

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
