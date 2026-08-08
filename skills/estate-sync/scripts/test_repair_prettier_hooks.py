#!/usr/bin/env python3
"""The post-edit Prettier hook guard must actually fire, and must be WIRED.

WHY THIS EXISTS. repair_prettier_hooks.py is a safety control, and on 2026-08-08
it was found in the state its own docstring warns about: tracked in the repo since
2026-07-29, present on every machine, invoked by none — the bootstrap.sh line that
calls it was sitting uncommitted in a working tree. A control nothing calls is
indistinguishable from a control that passes.

So this file tests two separable things, and the second is the one that was broken:

  1. THE REPAIR      does the script detect and rewrite the defective command
  2. THE WIRING      does bootstrap.sh actually invoke the script

The interesting test is t5. Everything else checks strings; t5 runs both command
variants through a real shell with an instrumented `npx` and asserts on whether
prettier was INVOKED. That is the only test here that could have caught the
original defect, because the defect is shell semantics, not text:

    npx prettier --write "$CLAUDE_FILE_PATH"

with the variable unset expands to a bare `prettier --write`, which formats the
whole working tree. `2>/dev/null || true` then hides it. Reading the string tells
you nothing; running it tells you everything.

Stdlib only, no pytest. Mirrors test_symlinks.py.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repair_prettier_hooks as R  # noqa: E402

REPO = Path(__file__).resolve().parents[3]

# The exact defect, as found live in two worktrees on 2026-08-08.
UNGUARDED = 'npx prettier --write "$CLAUDE_FILE_PATH" 2>/dev/null || true'


def hooks_doc(command: str) -> dict:
    """A minimal .codex/hooks.json carrying one PostToolUse hook plus a sibling.

    The sibling exists so a repair that clobbers unrelated hooks fails loudly.
    """
    return {
        "hooks": {
            "PostToolUse": [
                {"matcher": "Write|Edit",
                 "hooks": [{"type": "command", "command": command}]}
            ],
            "Stop": [
                {"hooks": [{"type": "command",
                            "command": "bash .codex/hooks/stop-verifier.sh"}]}
            ],
        }
    }


def t1_detects_the_defect() -> None:
    """POSITIVE CONTROL. The real defective command must be flagged."""
    assert R.needs_repair(UNGUARDED), (
        "t1: the live defective command was NOT flagged — needs_repair() is broken, "
        "so every 'clean' result from this script is vacuous")


def t2_does_not_flag_the_innocent() -> None:
    """NEGATIVE CONTROLS. A check that flags everything is not a check."""
    cases = {
        "already guarded": R.GUARDED,
        "not prettier": 'eslint --fix "$CLAUDE_FILE_PATH"',
        "no file variable": "npx prettier --write .",
        "read-only prettier": 'npx prettier --check "$CLAUDE_FILE_PATH"',
        "non-string command": None,
    }
    wrong = [name for name, cmd in cases.items() if R.needs_repair(cmd)]
    assert not wrong, f"t2: flagged commands that are not the defect: {wrong}"


def t3_repairs_and_preserves() -> None:
    """The rewrite must replace the defect and leave sibling hooks alone."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hooks.json"
        path.write_text(json.dumps(hooks_doc(UNGUARDED), indent=2))

        changed = R.repair(path)
        assert changed == 1, f"t3: expected 1 repair, got {changed}"

        data = json.loads(path.read_text())
        got = data["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert got == R.GUARDED, f"t3: command not replaced with the guard, got: {got}"
        assert data["hooks"]["PostToolUse"][0]["matcher"] == "Write|Edit", \
            "t3: repair dropped the matcher"
        assert data["hooks"]["Stop"][0]["hooks"][0]["command"].startswith("bash "), \
            "t3: repair clobbered an unrelated hook — blast radius is wrong"


def t4_idempotent() -> None:
    """A second run must leave the file BYTE-identical.

    bootstrap runs on every sync; a non-idempotent repair would churn the file
    forever and mask real drift.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hooks.json"
        path.write_text(json.dumps(hooks_doc(UNGUARDED), indent=2))
        R.repair(path)

        before = path.read_bytes()
        changed = R.repair(path)
        after = path.read_bytes()

        assert changed == 0, f"t4: re-run reported {changed} repair(s), expected 0"
        assert before == after, "t4: re-run rewrote an already-guarded file"


def t5_guard_actually_suppresses_invocation() -> None:
    """THE REAL TEST. Run both variants in a shell and see if prettier is called.

    Four inputs, because the defect has three distinct triggers (unset, empty,
    directory) and one case that must keep working (a real file). A guard that
    also suppressed the file case would be a silent regression, not a fix.
    """
    bash = shutil.which("bash")
    assert bash, "t5: no bash on PATH — cannot test shell semantics, refusing to pass"

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "bin").mkdir()
        (tmp / "tree").mkdir()
        target = tmp / "tree" / "a.js"
        target.write_text("x\n")

        # An `npx` that records its arguments instead of formatting anything.
        fake = tmp / "bin" / "npx"
        fake.write_text('#!/bin/sh\necho "INVOKED $*" >> "$LOG"\n')
        fake.chmod(0o755)

        log = tmp / "npx.log"
        inputs = {
            "unset": None,
            "empty": "",
            "directory": str(tmp / "tree"),
            "real file": str(target),
        }
        # (variant, input) -> should prettier run?
        expected = {
            (UNGUARDED, "unset"): True,       # the defect: bare `prettier --write`
            (UNGUARDED, "empty"): True,
            (UNGUARDED, "directory"): True,   # the defect: formats a whole tree
            (UNGUARDED, "real file"): True,
            (R.GUARDED, "unset"): False,
            (R.GUARDED, "empty"): False,
            (R.GUARDED, "directory"): False,
            (R.GUARDED, "real file"): True,   # must still do its job
        }

        failures = []
        for (command, case), should_run in expected.items():
            log.write_text("")
            env = {"PATH": f"{tmp / 'bin'}:/usr/bin:/bin", "LOG": str(log)}
            if inputs[case] is not None:
                env["CLAUDE_FILE_PATH"] = inputs[case]
            subprocess.run([bash, "-c", command], env=env, timeout=30,
                           capture_output=True)
            did_run = "INVOKED" in log.read_text()
            if did_run is not should_run:
                variant = "guarded" if command == R.GUARDED else "unguarded"
                failures.append(
                    f"{variant}/{case}: prettier "
                    f"{'ran' if did_run else 'did not run'}, expected the opposite")

        assert not failures, "t5: shell semantics wrong:\n    " + "\n    ".join(failures)


def t6_malformed_json_is_left_alone() -> None:
    """A hooks.json that does not parse must survive untouched.

    Rewriting it would disable EVERY hook in that file, turning a formatting
    nuisance into a disabled safety gate.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hooks.json"
        path.write_text("{ not json")
        assert R.repair(path) == 0, "t6: reported a repair on unparseable JSON"
        assert path.read_text() == "{ not json", "t6: rewrote unparseable JSON"


def t7_bootstrap_actually_invokes_it() -> None:
    """THE WIRING GATE. This is the check that was missing.

    The script shipped to every machine on 2026-07-29 and ran on none, because
    nothing called it. Tracked-and-uninvoked is the estate's recurring failure
    class; assert the call site exists rather than assuming it.

    Comments do not count. A plain substring search over the whole file passes on
    a bootstrap.sh where the invocation is commented out — the script name also
    appears in prose — so this strips comment lines first and requires the name to
    survive in EXECUTABLE text. Caught in independent review 2026-08-08: the
    original form of this test could not fail under the defect it names, which is
    the same could-not-fail class as the bug it guards.
    """
    bootstrap = REPO / "bootstrap.sh"
    assert bootstrap.is_file(), f"t7: no bootstrap.sh at {bootstrap}"

    executable = [ln for ln in bootstrap.read_text().splitlines()
                  if not ln.lstrip().startswith("#")]
    invocations = [ln for ln in executable if "repair_prettier_hooks.py" in ln]

    assert invocations, (
        "t7: bootstrap.sh does not INVOKE repair_prettier_hooks.py in any "
        "non-comment line. The guard is tracked on every machine and executes on "
        "none — exactly the wired-is-not-synced defect it was written to fix.")
    assert any("python3" in ln for ln in invocations), (
        "t7: repair_prettier_hooks.py appears in executable text but is never run "
        f"by an interpreter. Lines found: {invocations}")


def t8_symlink_is_preserved_and_canonical_repaired() -> None:
    """A symlinked hooks.json must stay a link, and the REAL file must get guarded.

    Independently reproduced 2026-08-08 (Codex P1 #1): `tmp.replace(path)` swapped the
    symlink for a regular file, so the link got a guarded copy and the script printed
    success while the canonical file every other tool reads stayed unguarded. A false
    green — the worst shape of this bug, because it reports the opposite of the truth.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        canonical = tmp / "real-hooks.json"
        canonical.write_text(json.dumps(hooks_doc(UNGUARDED)))
        link = tmp / "hooks.json"
        link.symlink_to(canonical)

        R.repair(link)

        def command_in(p):
            return json.loads(Path(p).read_text())["hooks"]["PostToolUse"][0]["hooks"][0]["command"]

        assert link.is_symlink(), "t8: repair replaced the symlink with a regular file"
        assert command_in(canonical) == R.GUARDED, (
            "t8: the CANONICAL target was left unguarded — the link may look repaired "
            "while the file everything actually reads is still defective")


def t9_file_mode_is_preserved() -> None:
    """0600 and 0444 must survive the repair.

    os.replace adopts the TEMP file's permissions, so both silently became 0644.
    The 0444 case is a permission DOWNGRADE: a read-only hooks file becomes writable.
    """
    for want in (0o600, 0o444):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hooks.json"
            path.write_text(json.dumps(hooks_doc(UNGUARDED)))
            os.chmod(path, want)

            R.repair(path)

            got = stat.S_IMODE(path.stat().st_mode)
            assert got == want, f"t9: mode {oct(want)} became {oct(got)}"


def t10_concurrent_write_is_not_clobbered() -> None:
    """A writer landing mid-repair must not be silently overwritten.

    repair() is a read-modify-write; without an identity check it writes its stale
    pre-image over whatever arrived in the gap, silently disabling whatever that
    process just configured. Declining is the correct outcome — the next bootstrap
    run retries. Injected at the tmp parse-check, i.e. before the pre-replace stat.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hooks.json"
        path.write_text(json.dumps(hooks_doc(UNGUARDED)))

        real_loads = R.json.loads
        calls = {"n": 0}

        def loads_with_race(s, *a, **k):
            calls["n"] += 1
            if calls["n"] == 2:
                doc = json.loads(path.read_text())
                doc["CONCURRENT_MARKER"] = "another-process"
                path.write_text(json.dumps(doc))
            return real_loads(s, *a, **k)

        R.json.loads = loads_with_race
        try:
            changed = R.repair(path)
        finally:
            R.json.loads = real_loads

        final = json.loads(path.read_text())
        assert changed == 0, "t10: repair overwrote a file that changed under it"
        assert "CONCURRENT_MARKER" in final, (
            "t10: the concurrent writer's change was lost")


def _scan_over(paths):
    """Run main() against an explicit file list, restoring the real finder after."""
    real_finder = R.find_hook_files
    R.find_hook_files = lambda: iter(paths)
    try:
        return R.main()
    finally:
        R.find_hook_files = real_finder


def t11_wrong_shape_json_does_not_abort_the_scan() -> None:
    """Valid JSON that does not match the hooks schema must not end the scan.

    Codex P1 #2, reproduced 2026-08-08: an entry that was a string made
    `(entry or {}).get` raise AttributeError. main() had no per-file guard, so the
    whole scan died on the first such file — and the __main__ wrapper turned that
    abort into exit 0, so bootstrap reported success while every later file was
    never examined. t6 only covers SYNTACTICALLY invalid JSON and cannot see this.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shapes = {
            "a-entry-is-string.json": {"hooks": {"PostToolUse": ["not a dict"]}},
            "b-hook-is-string.json": {"hooks": {"PostToolUse": [{"hooks": ["not a dict"]}]}},
            "c-top-is-list.json": ["top level is a list"],
        }
        paths = []
        for name, doc in shapes.items():
            p = tmp / name
            p.write_text(json.dumps(doc))
            paths.append(p)
        defective = tmp / "z-defective.json"
        defective.write_text(json.dumps(hooks_doc(UNGUARDED)))
        paths.append(defective)

        _scan_over(paths)

        got = json.loads(defective.read_text())["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert got == R.GUARDED, (
            "t11: a malformed-but-valid hooks file aborted the scan, so the defective "
            "file after it was left unguarded while bootstrap reported success")


def t12_one_failing_file_does_not_end_the_scan() -> None:
    """An unexpected error on one file must cost that file only.

    Separate from t11: t11 proves the shapes no longer raise; this proves the
    fault-isolation itself works for anything that still does. Without it the
    `except` branch is never exercised and cannot be trusted.
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        boom = tmp / "boom.json"
        boom.write_text(json.dumps(hooks_doc(UNGUARDED)))
        later = tmp / "later.json"
        later.write_text(json.dumps(hooks_doc(UNGUARDED)))

        real_repair = R.repair

        def repair_that_explodes(path):
            if path.name == "boom.json":
                raise RuntimeError("simulated unexpected failure")
            return real_repair(path)

        R.repair = repair_that_explodes
        try:
            _scan_over([boom, later])
        finally:
            R.repair = real_repair

        got = json.loads(later.read_text())["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert got == R.GUARDED, (
            "t12: a raising file ended the scan; the file after it was never repaired")


TESTS = [
    t1_detects_the_defect,
    t2_does_not_flag_the_innocent,
    t3_repairs_and_preserves,
    t4_idempotent,
    t5_guard_actually_suppresses_invocation,
    t6_malformed_json_is_left_alone,
    t7_bootstrap_actually_invokes_it,
    t8_symlink_is_preserved_and_canonical_repaired,
    t9_file_mode_is_preserved,
    t10_concurrent_write_is_not_clobbered,
    t11_wrong_shape_json_does_not_abort_the_scan,
    t12_one_failing_file_does_not_end_the_scan,
]


def main() -> int:
    failures = []
    for t in TESTS:
        try:
            t()
            print(f"PASS  {t.__name__}")
        except AssertionError as e:
            print(f"FAIL  {t.__name__}: {e}")
            failures.append(t.__name__)
    n = len(TESTS)
    print(f"\n{n - len(failures)}/{n} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
