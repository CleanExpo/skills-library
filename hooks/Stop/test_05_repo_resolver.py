"""Repo resolver edge cases for 05_claim_verifier (paths with spaces, nested repos, non-paths).

Portable: the module is loaded relative to this file, and the cases are built from this
checkout's own path, so the test runs on the PC (Windows paths) and on the Macs (POSIX
paths) alike. Before 28/11/2026 it hard-coded one Windows user folder and failed with
FileNotFoundError on every other machine, so its PASS was never observed here.
"""
import importlib.util
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLAUDE = HERE.parents[1]                      # ~/.claude (this checkout)
WIN = os.name == "nt"

spec = importlib.util.spec_from_file_location("cv", HERE / "05_claim_verifier.py")
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

CL = str(CLAUDE)
real_file = CLAUDE / "hooks" / "Stop" / "05_claim_verifier.py"
assert real_file.is_file(), real_file

if WIN:
    outside = r"C:\Windows\System32\drivers\etc\hosts"
    missing = r"D:\no_such_dir_zz\file.md"
else:
    outside = "/etc/hosts"
    missing = "/no_such_dir_zz/file.md"

cases = [
    ("real file in this repo", f"see `{real_file}`", CL),
    ("nonexistent path", f"see `{missing}`", None),
    ("bare filename, no separator", "see `README.md`", None),
    ("outside any repo", f"see `{outside}`", None),
    ("a flag in backticks, not a path", "pass `--ignore-user-config` to it", None),
]
if " " in CL:
    cases.insert(0, ("path with SPACES in a real repo", f"see `{real_file}`", CL))

ok = True
for name, text, expect in cases:
    got = cv.repos_named_in(text)
    norm = lambda s: s.replace("\\", "/").lower()  # noqa: E731
    good = (got == []) if expect is None else any(norm(expect) in norm(g) for g in got)
    ok &= good
    shown = (got[0] if got else "(none)")[:50]
    print(f'{name:34} -> {shown:52} {"PASS" if good else "FAIL"}')

print()
print("--- SAFETY: an unrelated path must NOT admit a foreign SHA ---")
# A commit that exists ONLY in a throwaway repo outside every standing root, so the only way
# it can resolve is through the repo the reply actually names.
import subprocess
import tempfile
tmp = tempfile.mkdtemp(prefix="cv-foreign-")
subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
(Path(tmp) / "package.json").write_text("{}\n")
subprocess.run(["git", "-C", tmp, "add", "."], check=True)
subprocess.run(["git", "-C", tmp, "-c", "user.email=t@t", "-c", "user.name=t",
                "commit", "-q", "-m", "x"], check=True)
foreign = subprocess.run(["git", "-C", tmp, "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
wrong = cv.repos_named_in(f"commit `{foreign}` see `{outside}`")
a = cv.sha_resolves(foreign, wrong)
right = cv.repos_named_in(f"commit `{foreign}` in `{Path(tmp) / 'package.json'}`")
b = cv.sha_resolves(foreign, right)
print(f'  wrong repo named -> resolves={a}   must be False   {"PASS" if not a else "FAIL"}')
print(f'  right repo named -> resolves={b}   must be True    {"PASS" if b else "FAIL"}')
ok &= (not a) and b
print("\nALL EDGE CASES PASS" if ok else "\nFAILURES REMAIN")
sys.exit(0 if ok else 1)
