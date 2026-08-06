"""The fence must survive a tool payload carrying an undecodable path.

Windows hands Claude Code filenames that decode via surrogateescape. A lone
surrogate cannot be strictly encoded to utf-8, and `shadow.jsonl` holds
internal-error records proving this happened live:

    UnicodeEncodeError: 'utf-8' codec can't encode character '\\udc90'
    in position 211: surrogates not allowed

In shadow mode that fails open, so it only cost a lost record. Under
`mode: enforce` with `on_error: STOP` the same exception blocks the tool call,
turning an unreadable filename into a refused action.

Run:  python -m pytest fence/test_surrogate_crash.py -q
      python fence/test_surrogate_crash.py        # same checks, no pytest
"""
import json
import subprocess
import sys
from pathlib import Path

FENCE = Path(__file__).with_name("pretooluse_fence.py")

# U+DC90 as raw CESU-8 bytes: exactly what lands on stdin from a surrogate path.
BAD_BYTES = b'\xed\xb2\x90'


def _payload() -> bytes:
    head = json.dumps({
        "tool_name": "Read",
        "tool_input": {"file_path": "C:/tmp/"},
        "cwd": "C:/tmp",
    }).encode("utf-8")
    # Splice the undecodable sequence inside the JSON string value.
    return head.replace(b'C:/tmp/"', b'C:/tmp/' + BAD_BYTES + b'"')


def test_negative_control_the_defect_is_reachable():
    """Prove the check can fail: strict decoding of these bytes really does raise.

    Without this, a passing test below is indistinguishable from a test that
    never exercised the defect.
    """
    raised = False
    try:
        _payload().decode("utf-8")           # the old `sys.stdin.read()` path
    except UnicodeDecodeError:
        raised = True
    assert raised, "negative control failed: these bytes decode cleanly, so the test proves nothing"


def test_scrub_neutralises_a_lone_surrogate():
    sys.path.insert(0, str(FENCE.parent))
    import pretooluse_fence as f
    dirty = "path/\udc90/x"
    try:
        dirty.encode("utf-8")
        raise AssertionError("negative control failed: the surrogate encoded cleanly")
    except UnicodeEncodeError:
        pass
    f.scrub(dirty).encode("utf-8")           # must not raise


def _enforce_dir(tmp: Path) -> Path:
    """An isolated ENFORCE-mode config. Never touches the real fence.

    The end-to-end check is meaningless in shadow mode: an exception there
    exits 0 by design, so an unpatched fence 'passes'. Verified by reverting
    the patch and re-running -- rc was 0 either way. Only enforce, where the
    handler exits 2, tells the two apart.
    """
    cfg = json.loads((FENCE.parent / "fence.json").read_text(encoding="utf-8"))
    cfg["mode"] = "enforce"
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "fence.json").write_text(json.dumps(cfg), encoding="utf-8")
    return tmp


def _run(script: Path, fence_dir: Path):
    import os
    env = dict(os.environ, CLAUDE_FENCE_DIR=str(fence_dir),
               CLAUDE_HARD_STOP=str(fence_dir / "HARD_STOP"))
    return subprocess.run([sys.executable, str(script)], input=_payload(),
                          capture_output=True, timeout=60, env=env)


def test_fence_survives_an_undecodable_payload(tmp_path=None):
    """End-to-end under ENFORCE: a bad path must not become a blocked call."""
    tmp = Path(tmp_path or Path(__file__).with_name(".tmp-enforce"))
    p = _run(FENCE, _enforce_dir(tmp))
    assert p.returncode == 0, (
        f"fence exited {p.returncode} on an undecodable path under enforce; "
        f"stderr={p.stderr.decode('utf-8', 'replace')[:400]}")
    assert b"Traceback" not in p.stderr, "fence raised while handling the payload"


def test_mutation_the_unpatched_fence_would_block(tmp_path=None):
    """Proves the patch is load-bearing: revert it and the call is refused."""
    tmp = Path(tmp_path or Path(__file__).with_name(".tmp-enforce"))
    src = FENCE.read_text(encoding="utf-8")
    reverted = src.replace(
        'payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))',
        'payload = json.loads(sys.stdin.read())')
    assert reverted != src, "mutation did not apply -- the patch line moved"
    mutant = tmp / "unpatched.py"
    _enforce_dir(tmp)
    mutant.write_text(reverted, encoding="utf-8")
    p = _run(mutant, tmp)
    assert p.returncode == 2, (
        f"expected the unpatched fence to FAIL CLOSED (rc=2) under enforce, got {p.returncode}. "
        "If this passes, the end-to-end test above proves nothing.")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("all checks passed")
