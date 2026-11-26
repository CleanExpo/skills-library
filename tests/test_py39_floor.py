"""Gate code must run on the Mac's own python3 (3.9), not only on CI's 3.11 (26/11/2026).

The release gate runs its full suite on the MacBook under /usr/bin/python3, which is
3.9.6. CI runs the same suites under 3.11. On 26/11/2026 every receipt `issue` on the
MacBook failed because skills/pr-release-gate/tests/test_ci_mirror_queue.py:138 annotated
`repo: str | None` with no `from __future__ import annotations`. 3.9 evaluates that
annotation when the def runs and raises TypeError at import; 3.11 accepts it, so CI stayed
green and nobody saw it until a receipt was blocked.

This check is static (ast), so it fails on CI's 3.11 too, before the code reaches a Mac:
- any annotation using `X | Y` in a file without the __future__ import;
- any syntax newer than 3.9 (for example `match`), via ast.parse(feature_version=(3, 9)).

Scope is the code the release gate and its hooks run on a Mac: hooks/, scripts/, fence/,
tests/ and skills/pr-release-gate/. Vendored libraries elsewhere are out of scope.
"""
import ast
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCOPE = ("hooks", "scripts", "fence", "tests", "skills/pr-release-gate")


def _has_future_annotations(tree):
    return any(
        isinstance(n, ast.ImportFrom)
        and n.module == "__future__"
        and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )


def _uses_bitor(node):
    return node is not None and any(
        isinstance(x, ast.BinOp) and isinstance(x.op, ast.BitOr) for x in ast.walk(node)
    )


def _annotations(tree):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            for arg in a.posonlyargs + a.args + a.kwonlyargs:
                yield arg.annotation
            if a.vararg is not None:
                yield a.vararg.annotation
            if a.kwarg is not None:
                yield a.kwarg.annotation
            yield n.returns
        elif isinstance(n, ast.AnnAssign):
            yield n.annotation


def problems(source, name="<source>"):
    """Return a list of 'name:line: reason' strings for 3.9-incompatible code."""
    try:
        ast.parse(source, filename=name, feature_version=(3, 9))
    except SyntaxError as e:
        return [f"{name}:{e.lineno}: syntax newer than Python 3.9 ({e.msg})"]
    tree = ast.parse(source, filename=name)
    if _has_future_annotations(tree):
        return []
    return [
        f"{name}:{ann.lineno}: 'X | Y' annotation without 'from __future__ import annotations'"
        for ann in _annotations(tree)
        if _uses_bitor(ann)
    ]


def tracked_files():
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", *[f"{d}/*.py" for d in SCOPE]],
        capture_output=True, text=True, check=True,
    ).stdout
    files = [ROOT / line for line in out.splitlines() if line.strip()]
    # Positive control on discovery: an empty list would make the check pass vacuously.
    if len(files) < 50:
        raise AssertionError(f"only {len(files)} files discovered under {SCOPE}; discovery is broken")
    return files


class Py39Floor(unittest.TestCase):
    def test_detector_flags_the_real_defect_shape(self):
        bad = "def spawn(self, name: str, repo: str | None = None) -> int:\n    return 0\n"
        self.assertEqual(len(problems(bad)), 1)

    def test_detector_flags_return_and_variable_annotations(self):
        self.assertEqual(len(problems("def f() -> int | None:\n    pass\n")), 1)
        self.assertEqual(len(problems("x: dict | None = None\n")), 1)

    def test_detector_flags_newer_syntax(self):
        src = "match x:\n    case 1:\n        pass\n"
        self.assertTrue(problems(src))

    def test_detector_accepts_future_import_and_plain_bitor(self):
        ok = "from __future__ import annotations\ndef f(a: str | None) -> int | None:\n    pass\n"
        self.assertEqual(problems(ok), [])
        self.assertEqual(problems("flags = 1 | 2\n"), [])
        self.assertEqual(problems("from typing import Optional\ndef f(a: Optional[str]): pass\n"), [])

    def test_gate_code_runs_on_python_39(self):
        found = []
        for p in tracked_files():
            found += problems(p.read_text(encoding="utf-8", errors="replace"), str(p.relative_to(ROOT)))
        self.assertEqual(found, [], "\n" + "\n".join(found))


if __name__ == "__main__":
    sys.exit(unittest.main())
