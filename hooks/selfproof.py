"""Post-install self-proof: prove each hook can report its own failure.

An installer that exits 0 proves the files were copied. It does not prove the
hook runs, and it certainly does not prove the hook's error path works — which is
the only part that has ever mattered here. `03_quality_gate.py` was installed and
"working" for months while writing nothing at all.

So this does not check that the hooks succeed. It PLANTS A DELIBERATE FAILURE in
each one and requires a line to appear in hook-failures.jsonl. A hook that cannot
produce a failure record fails this proof, exactly as a gate that cannot go red
fails a control pair.

Run:  python selfproof.py            (from the installed hooks dir, or the mirror)
Exit: 0 all proofs held · 1 a hook could not report its own failure
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from hook_failure import FAILURE_LOG  # noqa: E402

CASES = []


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


def _mark() -> int:
    """Byte offset of the end of the failure log, before a case runs.

    A watermark rather than a timestamp or an injected marker field: the log has
    1-second timestamp resolution and another session may be appending to it
    concurrently, and stamping records for the benefit of a test would put test
    scaffolding inside the production reporter.
    """
    return FAILURE_LOG.stat().st_size if FAILURE_LOG.exists() else 0


def _tail_since(mark: int) -> list[dict]:
    """Failure records appended after the watermark."""
    if not FAILURE_LOG.exists():
        return []
    with FAILURE_LOG.open("rb") as f:
        f.seek(mark)
        blob = f.read().decode("utf-8", errors="replace")
    out = []
    for line in blob.splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _run_hook(rel: str, stdin_text: str, env_extra: dict | None = None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(HERE / rel)],
        input=stdin_text, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60, env=env,
    )


@case("03_quality_gate: unreadable transcript path leaves a FAILURE record")
def _c1(mark):
    # A directory where a file is expected: read_text raises OSError, which the
    # handler catches and used to swallow whole.
    bad = HERE
    _run_hook("Stop/03_quality_gate.py",
              json.dumps({"transcript_path": str(bad), "session_id": "selfproof"}))
    return [r for r in _tail_since(mark)
            if r["hook"] == "03_quality_gate" and r["where"] == "_last_assistant_text"]


@case("03_quality_gate: a skipped emit is byte-distinguishable from a crash")
def _c2(mark):
    t = HERE / "_selfproof_transcript.jsonl"
    t.write_text(json.dumps({"type": "assistant",
                             "message": {"content": [{"type": "text", "text": "short"}]}}) + "\n",
                 encoding="utf-8")
    try:
        _run_hook("Stop/03_quality_gate.py",
                  json.dumps({"transcript_path": str(t), "session_id": "selfproof"}))
        return [r for r in _tail_since(mark)
                if r["hook"] == "03_quality_gate" and r["kind"] == "SKIP"]
    finally:
        t.unlink(missing_ok=True)


@case("04_evidence_gate: undecodable stdin leaves a FAILURE record")
def _c3(mark):
    _run_hook("Stop/04_evidence_gate.py", "{not json at all")
    return [r for r in _tail_since(mark) if r["hook"] == "04_evidence_gate"]


@case("violation_log: unreadable transcript leaves a FAILURE record")
def _c4(mark):
    _run_hook("discipline/violation_log.py",
              json.dumps({"transcript_path": str(HERE), "session_id": "selfproof"}))
    return [r for r in _tail_since(mark) if r["hook"] == "violation_log"]


@case("decision_rights_matrix: still emits the matrix, and records the failure")
def _c5(mark):
    r = _run_hook("discipline/decision_rights_matrix.py", "{not json at all")
    # The hook owns stdout for the turn: a failure must not drop the block.
    if "Decision-Rights Matrix" not in r.stdout:
        raise AssertionError("stdout lost the Decision-Rights Matrix on the failure path")
    return [r_ for r_ in _tail_since(mark) if r_["hook"] == "decision_rights_matrix"]


@case("03_quality_gate: the GENERATED child wrapper is valid python")
def _c6(mark):
    """The wrapper is built by string interpolation and only executed in a
    detached child with stderr at DEVNULL. It once carried a SyntaxError - a
    Windows path parsed as a \\U escape - so no reviewer ever ran and nothing
    anywhere recorded that. Rendering and parsing it is the only way to see it.
    """
    sys.path.insert(0, str(HERE / "Stop"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("_qg", HERE / "Stop" / "03_quality_gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    captured = {}

    class _FakePopen:
        def __init__(self, args, **kw):
            captured["src"] = args[2]

    real = mod.subprocess.Popen
    mod.subprocess.Popen = _FakePopen
    try:
        mod._spawn_reviewer("qa-lead", Path(r"C:\Users\test\Utopia\draft.txt"), "sid")
    finally:
        mod.subprocess.Popen = real

    ast.parse(captured["src"])  # raises SyntaxError if the generated source is broken
    if "_hook_fail" not in captured["src"]:
        raise AssertionError("child wrapper has no failure channel inlined")
    # Synthetic: this case proves the wrapper parses, so it reports itself.
    return [{"synthetic": True}]


@case("04_evidence_gate: SKIP_EVIDENCE_GATE=1 can no longer switch the gate off")
def _c7(mark):
    """The env bypass was removed; prove the ambient variable is now inert.

    This case asserts on the gate's OWN stdout decision rather than on the
    failure log, because a gate that is working correctly writes no failure
    record at all -- reading the log here would be a control that cannot fail.
    """
    del mark
    t = HERE / "_selfproof_skipenv.jsonl"
    t.write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "All tests pass and the task is complete."}]}}) + "\n",
        encoding="utf-8")
    try:
        r = _run_hook("Stop/04_evidence_gate.py",
                      json.dumps({"transcript_path": str(t), "session_id": "selfproof"}),
                      env_extra={"SKIP_EVIDENCE_GATE": "1"})
        if '"block"' not in r.stdout:
            raise AssertionError(
                "SKIP_EVIDENCE_GATE=1 suppressed the block; stdout="
                + repr(r.stdout[:200]))
        return [{"hook": "04_evidence_gate", "kind": "BLOCKED_DESPITE_AMBIENT_ENV"}]
    finally:
        t.unlink(missing_ok=True)


def main() -> int:
    print(f"failure log: {FAILURE_LOG}")
    failures = 0
    for name, fn in CASES:
        mark = _mark()
        try:
            got = fn(mark)
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL  {name}\n        {type(e).__name__}: {e}")
            failures += 1
            continue
        if got:
            print(f"  ok    {name}  ({len(got)} record(s))")
        else:
            print(f"  FAIL  {name}\n        no failure record appeared - this hook "
                  f"cannot report its own failure")
            failures += 1
    print()
    if failures:
        print(f"SELF-PROOF FAILED: {failures} of {len(CASES)} hooks could not report a failure.")
        return 1
    print(f"SELF-PROOF HELD: all {len(CASES)} checks produced the evidence they claim to produce.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
