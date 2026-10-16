"""A remote `~/` path passes only when a fleet node's `test -e` says so; printed text is not proof.

Review P1-PATH-ECHO-BYPASS (16/10/2026): a `~/rel/x.md` claim passed whenever this turn's
tool output held `/Users/<anyone>/rel/x.md`, so `ssh macmini echo /Users/fake/rel/x.md`
made a missing file pass. Run: python3 hooks/Stop/test_05_remote_path.py
"""
import importlib.util
import io
import json
import pathlib
import subprocess
import sys
import tempfile

spec = importlib.util.spec_from_file_location(
    "cv", pathlib.Path(__file__).resolve().parent / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

CLAIM = "~/rel/definitely-not-present-claim-verifier-927.md"
ECHO = "/Users/fake/rel/definitely-not-present-claim-verifier-927.md"
remote_has_file = False


def fake_run(argv, **kw):
    if argv[0] == "ssh" and argv[-1].startswith("test -e"):
        return subprocess.CompletedProcess(argv, 0 if remote_has_file else 1, b"", b"")
    return subprocess.CompletedProcess(argv, 1, "", "")


cv.subprocess.run = fake_run


def verdict():
    turn = [
        {"type": "user", "message": {"content": "check the file"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "input": {"command": f"ssh macmini echo {ECHO}"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": ECHO + "\n"}]}},
    ]
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as f:
        f.write("\n".join(json.dumps(e) for e in turn) + "\n")
    payload = {"transcript_path": f.name,
               "last_assistant_message": f"The brief is written to `{CLAIM}`."}
    sys.stdin, out = io.StringIO(json.dumps(payload)), io.StringIO()
    real_stdout, sys.stdout = sys.stdout, out
    try:
        cv.main()
    finally:
        sys.stdout = real_stdout
        pathlib.Path(f.name).unlink()
    return out.getvalue()


failures = []


def check(ok, label):
    print(f"{'PASS' if ok else 'FAIL'} | {label}")
    if not ok:
        failures.append(label)


remote_has_file = False
check('"block"' in verdict() and CLAIM in verdict(),
      "an echoed /Users path does NOT make a missing ~/ path pass")
remote_has_file = True
check('"block"' not in verdict(),
      "[positive control] a ~/ path whose fleet test -e exits 0 passes")

print(f"{'PASS' if not failures else 'FAIL'}: remote path lookup ({len(failures)} failing)")
sys.exit(1 if failures else 0)
