"""remote_sha_resolves re-asks GitHub or a fleet node; transcript text is never proof.

Review P1-REMOTE-SHA-ECHO-BYPASS (16/10/2026): `ssh macmini echo <sha>` used to count as a
remote commit lookup. Run: python3 hooks/Stop/test_05_remote_sha.py
"""
import importlib.util
import pathlib
import subprocess
import sys

spec = importlib.util.spec_from_file_location(
    "cv", pathlib.Path(__file__).resolve().parent / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

SHA = "f" * 40
calls = []


def fake_run(argv, **kw):
    calls.append(argv)
    if argv[:2] == ["gh", "api"] and argv[2] == f"repos/CleanExpo/real/commits/{SHA}":
        return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
    if argv[0] == "ssh" and "cat-file" in argv and "/Users/x/repo" in argv:
        return subprocess.CompletedProcess(argv, 0, "", "")
    return subprocess.CompletedProcess(argv, 1, "", "not found")


cv.subprocess.run = fake_run
failures = []


def check(ok, label):
    print(f"{'PASS' if ok else 'FAIL'} | {label}")
    if not ok:
        failures.append(label)


calls.clear()
check(not cv.remote_sha_resolves(SHA, [f"ssh macmini echo {SHA}"]),
      "ssh echo of the sha is NOT proof")
check(calls == [], "ssh echo triggers no lookup at all (no repo or git dir named)")

check(cv.remote_sha_resolves(SHA, ["gh api repos/CleanExpo/real/commits/abc --jq .sha"]),
      "[positive control] a repo the turn named, where GitHub returns the sha, resolves")
check(not cv.remote_sha_resolves(SHA, ["gh api repos/CleanExpo/other/commits/abc"]),
      "a repo where GitHub does not return the sha does not resolve")
check(cv.remote_sha_resolves(SHA, ["ssh -o BatchMode=yes macmini 'git -C /Users/x/repo log -1'"]),
      "[positive control] a fleet git dir whose cat-file exits 0 resolves")
check(not cv.remote_sha_resolves(SHA, ["ssh macmini 'git -C /Users/x/other log -1'"]),
      "a fleet git dir without the commit does not resolve")
check(not cv.remote_sha_resolves("f" * 8, ["gh api repos/CleanExpo/real/commits/abc"]),
      "a short sha is never resolved remotely")

print(f"{'PASS' if not failures else 'FAIL'}: remote sha lookup ({len(failures)} failing)")
sys.exit(1 if failures else 0)
