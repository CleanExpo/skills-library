#!/usr/bin/env python3
"""Run the test suites CI is supposed to run, and prove none was silently dropped.

THE FAULT THIS EXISTS FOR. A workflow that names its test files by path is making a bet
about where tests live, and the bet is invisible when it loses: a suite that is not named
does not fail, it simply never runs, and the build stays green. Measured 2026-08-31 in
this repo: 32 test suites present, 4 named by any workflow, 28 unrun — 13 of which pass
today and had never been executed by anything but a person remembering to. Nothing
anywhere recorded that. The first draft of estate-checks.yml then named six suites of
which four did not exist on the branch, which would have been red on its first run.

So discovery is the source of truth and scripts/test-manifest.txt is the decision record.
A suite on disk that the manifest does not mention FAILS THE BUILD, because the only way
a suite can be unrun is if somebody wrote down why.

    python3 scripts/run-estate-checks.py              # run the manifest's `run` set
    python3 scripts/run-estate-checks.py --list       # print the plan, run nothing
    python3 scripts/run-estate-checks.py --self-test  # prove the coverage check can fail

Stdlib only.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "test-manifest.txt"
TIMEOUT = 900
TAIL_LINES = 40    # the end of a failing suite's output is always printed
HEAD_LINES = 200   # at most this many lines from above the tail are printed
LINE_CHARS = 1000  # no printed line is longer than this


def discover(root: Path) -> list[str]:
    """Every tracked test_*.py. Uses git, so build artefacts and venvs cannot inflate it.

    Falls back to a walk when git is unavailable — but reports which one it used, because
    "found nothing" from a broken discovery looks exactly like "there is nothing".
    """
    try:
        # --others --exclude-standard so an added-but-not-yet-committed suite is seen
        # too. A discovery that reads only the index is blind to exactly the file a
        # contributor just created, which is the moment the decision is being made.
        out = subprocess.run(["git", "-C", str(root), "ls-files",
                              "--cached", "--others", "--exclude-standard"],
                             capture_output=True, text=True, check=True).stdout
        files = out.splitlines()
    except Exception:
        files = [str(p.relative_to(root)) for p in root.rglob("test_*.py")]
    return sorted(f for f in files
                  if Path(f).name.startswith("test_") and f.endswith(".py"))


def parse_manifest(path: Path) -> tuple[dict[str, str], list[str]]:
    """-> ({path: 'run'|'skip'}, errors). A skip without a reason is an error."""
    decisions: dict[str, str] = {}
    errors: list[str] = []
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or parts[0] not in ("run", "skip"):
            errors.append(f"{path.name}:{n}: expected `run <path>` or `skip <path>  # why`")
            continue
        verb, rest = parts
        target, _, comment = rest.partition("#")
        target = target.strip()
        if verb == "skip" and not comment.strip():
            errors.append(f"{path.name}:{n}: `skip {target}` has no reason. "
                          f"A suite is only allowed to not run if somebody said why.")
        if target in decisions:
            errors.append(f"{path.name}:{n}: {target} is listed twice")
        decisions[target] = verb
    return decisions, errors


def check_coverage(found: list[str], decisions: dict[str, str]) -> list[str]:
    """The whole point. Unlisted-on-disk is fatal; listed-but-absent is also fatal.

    The second half matters as much as the first: a manifest entry for a file that no
    longer exists is how a `run` line quietly becomes a no-op.
    """
    problems = []
    for f in found:
        if f not in decisions:
            problems.append(
                f"NOT IN MANIFEST: {f}\n"
                f"    A new suite appeared and nothing decided whether CI runs it. Add "
                f"`run {f}` to scripts/test-manifest.txt, or `skip {f}  # <why>`.")
    for listed in decisions:
        if listed not in found:
            problems.append(
                f"IN MANIFEST BUT NOT ON DISK: {listed}\n"
                f"    The path moved or was deleted; this entry now guards nothing.")
    return problems


def _text(captured) -> str:
    """Captured output as text. A timeout hands back bytes on Linux, text on Windows,
    and None when nothing was captured."""
    if captured is None:
        return ""
    if isinstance(captured, bytes):
        return captured.decode("utf-8", errors="replace")
    return captured


def is_pass_line(line: str) -> bool:
    """True only for a line that reports a pass, or a blank line.

    This list says what may be HIDDEN from a failing suite's log. It is short on purpose:
    a line in a format nobody has seen yet is not on it, so it is shown. The other way
    round (a list of what failure looks like) loses every failure the list did not
    predict. Plain string checks, no regex, so a huge line costs one pass over it.
    """
    s = line.strip().lower()
    if not s:
        return True
    for word in ("ok", "pass", "passed"):
        if s == word or (s.startswith(word) and s[len(word)] in " \t:|"):
            return True
    if s.endswith("... ok"):       # unittest -v: "test_x (mod.Case.test_x) ... ok"
        return True
    return s.strip(".") == ""      # unittest progress dots: "....."


def failure_report(output: str) -> list[str]:
    """The lines to print for a failing suite.

    THE FAULT THIS EXISTS FOR. The runner printed the last 40 lines and nothing else.
    skills/spm/scripts/test_preflight.py prints 89, so on 14/11/2026 two early failing
    checks left `FAIL: preflight (2 failing)` and 39 OK lines in the log, twice, and the
    names of the two checks were gone. (UNI-3406)

    So: the tail as before, and above it every line that is not a pass line. Bounded,
    because one runaway suite must not bury every other suite's result: HEAD_LINES from
    above the tail, TAIL_LINES of tail, LINE_CHARS per line. Whatever is left out is
    counted in the log, so a cut never looks like a complete picture.
    """
    def clip(line: str) -> str:
        if len(line) <= LINE_CHARS:
            return line
        return f"{line[:LINE_CHARS]} ...[{len(line) - LINE_CHARS} more chars cut]"

    lines = output.strip().splitlines()
    cut = max(0, len(lines) - TAIL_LINES)
    head, tail = lines[:cut], lines[cut:]
    if not head:
        return [clip(ln) for ln in tail]

    notable = [ln for ln in head if not is_pass_line(ln)]
    report = [f"-- above the last {len(tail)} lines: {len(notable)} line(s) that are not "
              f"pass lines, {len(head) - len(notable)} pass or blank line(s) hidden --"]
    report += [clip(ln) for ln in notable[:HEAD_LINES]]
    if len(notable) > HEAD_LINES:
        report.append(f"-- {len(notable) - HEAD_LINES} more line(s) not shown (cap "
                      f"{HEAD_LINES}); set ESTATE_TEST_LOG_DIR to keep the full output --")
    report.append(f"-- last {len(tail)} lines --")
    report += [clip(ln) for ln in tail]
    return report


# Where a suite's temp folder comes from. THE FAULT: six suites paste temp paths into
# shell command strings unquoted, and their cases add spaces on purpose where spaces are
# the subject. A caller TMPDIR with a space (the Mac Mini keeps TMPDIR on "/Volumes/Mini
# Mini 2T Storage") changed what every such command meant, and 6 of 131 suites failed
# for reasons that had nothing to do with the code under test. So the runner, not the
# caller's environment, decides: each suite gets a fresh folder on a whitespace-free path,
# removed after a pass and kept after a failure so its leftovers can be read.
TMP_FALLBACKS = ("/tmp", "/var/tmp")
KEPT_TEMP: dict[str, str] = {}  # suite -> the temp folder kept because it failed


def suite_temp_base() -> str:
    """The caller's temp folder if its path has no whitespace, else the first usable
    fallback. No usable folder raises: a silent fallback to a spaced path is the fault."""
    for cand in (tempfile.gettempdir(), *TMP_FALLBACKS):
        if (cand and not any(ch.isspace() for ch in cand) and os.path.isdir(cand)
                and os.access(cand, os.W_OK)):
            return cand
    raise RuntimeError("no whitespace-free temp folder: TMPDIR is %r and none of %s is "
                       "usable" % (tempfile.gettempdir(), ", ".join(TMP_FALLBACKS)))


def run_suite(rel: str, base: str | None = None) -> tuple[bool, float, str]:
    start = time.monotonic()
    tmp = tempfile.mkdtemp(prefix="estate-suite-", dir=base or suite_temp_base())
    env = dict(os.environ, TMPDIR=tmp, TMP=tmp, TEMP=tmp)
    try:
        r = subprocess.run([sys.executable, rel], cwd=str(ROOT), capture_output=True,
                           text=True, timeout=TIMEOUT, env=env)
        ok, output = r.returncode == 0, (r.stdout + r.stderr)
    except subprocess.TimeoutExpired as e:
        # Keep what the suite printed before it hung. That is the only clue to where.
        partial = (_text(e.stdout) + _text(e.stderr)).rstrip("\n")
        ok = False
        output = (partial + "\n" if partial else "") + f"TIMED OUT after {TIMEOUT}s"
    if ok:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        KEPT_TEMP[rel] = tmp  # printed by main beside the report, never mixed into output
    if os.environ.get("ESTATE_TEST_LOG_DIR"):
        log = Path(os.environ["ESTATE_TEST_LOG_DIR"]) / (rel + ".log")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(output)
    return ok, time.monotonic() - start, output


def self_test() -> int:
    """Prove check_coverage can return non-empty. A coverage check that cannot fail is
    the same green-light-wired-to-nothing this file was written to remove, so it does
    not get to assert its own value without a demonstration."""
    cases = [
        ("an undeclared suite on disk is caught",
         (["a/test_x.py", "b/test_new.py"], {"a/test_x.py": "run"}), "NOT IN MANIFEST"),
        ("a manifest entry whose file is gone is caught",
         (["a/test_x.py"], {"a/test_x.py": "run", "b/test_old.py": "skip"}),
         "IN MANIFEST BUT NOT ON DISK"),
    ]
    failed = 0
    for name, (found, decisions), expect in cases:
        problems = check_coverage(found, decisions)
        hit = any(expect in p for p in problems)
        print(f"{'ok  ' if hit else 'FAIL'}  {name}")
        failed += 0 if hit else 1

    # The negative control. Without it, a check_coverage that returned a problem for
    # EVERY input would satisfy both cases above and fail every real build.
    clean = check_coverage(["a/test_x.py"], {"a/test_x.py": "run"})
    print(f"{'ok  ' if not clean else 'FAIL'}  a matching pair reports nothing")
    failed += 0 if not clean else 1

    # And prove a reasonless skip is rejected, since that is the rule that stops the
    # manifest degenerating into a list of everything anyone found inconvenient.
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("run a/test_x.py\nskip b/test_y.py\n")
        tmp = fh.name
    try:
        _, errors = parse_manifest(Path(tmp))
        hit = any("no reason" in e for e in errors)
        print(f"{'ok  ' if hit else 'FAIL'}  a skip with no reason is rejected")
        failed += 0 if hit else 1
    finally:
        os.unlink(tmp)

    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()

    found = discover(ROOT)
    decisions, errors = parse_manifest(MANIFEST)
    problems = errors + check_coverage(found, decisions)

    to_run = [f for f in found if decisions.get(f) == "run"]
    skipped = [f for f in found if decisions.get(f) == "skip"]

    print(f"discovered {len(found)} suite(s): {len(to_run)} to run, {len(skipped)} "
          f"declared skipped")
    if problems:
        print("\nMANIFEST COVERAGE FAILED — the set of suites CI runs is not decided:\n")
        for p in problems:
            print("  " + p)
        return 1
    if "--list" in argv:
        for f in to_run:
            print(f"  run   {f}")
        for f in skipped:
            print(f"  skip  {f}")
        return 0
    if not to_run:
        print("\nNo suites to run. That is not a pass — discovery or the manifest is "
              "wrong, and a build that runs nothing must never report green.")
        return 1

    try:
        base = suite_temp_base()
    except RuntimeError as e:
        print(f"\nCANNOT RUN: {e}")
        return 1
    if base != tempfile.gettempdir():
        print(f"TMPDIR {tempfile.gettempdir()!r} contains whitespace; suites use {base}")

    failures = []
    for f in to_run:
        ok, secs, output = run_suite(f, base)
        print(f"{'PASS' if ok else 'FAIL'}  {f}  ({secs:.1f}s)")
        if not ok:
            failures.append(f)
            print("\n".join("      " + ln for ln in failure_report(output)))
            if f in KEPT_TEMP:
                print(f"  temp folder kept for inspection: {KEPT_TEMP[f]}")

    print(f"\n{len(to_run) - len(failures)}/{len(to_run)} suites passed"
          + (f"; {len(skipped)} declared skipped (NOT passes — see the manifest for why)"
             if skipped else ""))
    if failures:
        print("failed: " + ", ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
