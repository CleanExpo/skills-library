#!/usr/bin/env python3
"""Positive control: every guard the three suites claim to protect is shown able to fail.

A check that cannot fail is the defect this file exists to catch. It was found twice in this
work: a control that read "the suite could not run" as "the suite detected the defect", and
(review of dad16c56) an installer test that stayed green with the check it guards deleted. So
the rule is structural, not one test at a time: each claimed guard has a planted mutant in
MUTANTS, and the control passes only when the suite FAILS under every mutant and PASSES on the
real code.

Mutants are written into temporary copies, never into the real files. Each anchor must occur
exactly once, or the control reports UNPROVEN (exit 2) instead of testing something else.

  guard.py      the pre-fix guard (from the commit that added the file); hooks that never drain
                the inbox; a drain that ignores applied ids; a CLI that exits 0 when it could
                not queue; acknowledge() without its read back; an append that joins a partial
                last line; applied ids capped by count, never forgotten, or
                reset when stored in an earlier form; an entry marked applied after a ledger
                error; a bad-argument entry retried forever; CLI errors failing open; a CLI
                write loading an unreadable ledger as blank (with save's refusal removed too); a
                hook deciding from a change that is not on disk, or draining beside change(); a
                failure recorded before the queue; an unreadable inbox or ledger read as empty;
                save() replacing an unreadable ledger; a lock that locks nothing, a save or an
                inbox append without it, a hook that reads first; a Stop or a warning on a
                record that did not land; session start hiding blockers or listing others than Stop;
                an old record binding a folder because its label appears somewhere in the path
                -> test_ledger_owner.py or test_binding_blockers.py must fail
  installer     source-type check, plugins-folder check, symlink check, the whole boundary check,
                the boundary check not seeing backup paths, writing without --go-live, taking any
                argument as --go-live, a preview that reads as installed, undo steps that leave out new
                files, backups or a stopped run, and an operation that leaves a part file behind;
                on a Mac, the Windows hooks file written as it is, no start check, a hook that may
                start another Python, a Mac without the marketplace failing, a damaged list read as
                none, and no word that which copy runs is unconfirmed
                -> test_install.py or test_install_macos.py must fail
  dod_gate.py   the gate reading the whole payload again, a bare number or an issue reference as
                an artifact, a plain commit refused -> test_dod_gate.py must fail

Not mutated here: the installer's "resolves outside the marketplace" check. On Linux every
way out is a symlink, which the symlink check refuses first; the check is there for Windows
junctions, which os.path.islink does not report and the Linux CI cannot create.

Exit 0 only when every mutant run is a real test failure and every clean run passes.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD_REL = "hooks/unite-loop-breaker/plugin/scripts/guard.py"
GUARD = HERE / "plugin" / "scripts" / "guard.py"
DOD = HERE / "plugin" / "scripts" / "dod_gate.py"
INSTALLER = HERE / "install" / "install-unite-loop-breaker.py"
SUITES = {  # subject -> (test files, variable the test files read to pick their subject)
    GUARD: ((HERE / "test_ledger_owner.py", HERE / "test_binding_blockers.py"), "UNITE_GUARD_PY"),
    INSTALLER: ((HERE / "test_install.py", HERE / "test_install_macos.py"), "UNITE_INSTALLER_PY"),
    DOD: ((HERE / "test_dod_gate.py",), "UNITE_DOD_PY"),
}

MUTANTS = (  # (label, subject, anchor, replacement)
    ("guard: hooks never drain the inbox", GUARD, "    change(d, drain_inbox)\n", "    pass\n"),
    ("guard: drain ignores applied ids", GUARD, "        if eid in applied:", "        if False:"),
    # The read back also refuses a failed append, so this mutant removes both guards: removing
    # only the exit left the suite green (as it should), which proved nothing about the pair.
    ("guard: queue failure neither refused nor read back", GUARD,
     ["        sys.exit(1)\n    acknowledge(mode", "        ok = bool(landed())"],
     ["        pass\n    acknowledge(mode", "        ok = True"]),
    ("guard: acknowledge without read back", GUARD, "        ok = bool(landed())", "        ok = True"),
    ("guard: append joins a partial line", GUARD,
     'lead = b"\\n" if f.tell() and not _ends_with_newline(INBOX) else b""', 'lead = b""'),
    ("guard: applied ids capped by count", GUARD,
     '    d["inbox_applied"] = keep', '    d["inbox_applied"] = keep[-2000:]'),
    ("guard: applied ids never forgotten", GUARD,
     "    keep = [e[0] for e in entries if e[0] in applied]", "    keep = sorted(applied)"),
    ("guard: ledger error marks the entry applied", GUARD,
     "                continue  # the ledger, not the entry", "                pass  # the ledger, not the entry"),
    ("guard: bad-argument entry retried forever", GUARD,
     "        if arg_error(mode, argv) is None:", "        if True:"),
    ("guard: CLI errors fail open", GUARD,
     "        if _MODE in HOOK_MODES:\n            sys.exit(0)\n", "        if True:\n            sys.exit(0)\n"),
    # save() also refuses an unreadable ledger, so the lenient-load mutant removes both guards.
    ("guard: CLI write loads leniently and save replaces anything", GUARD,
     ["        d = load(strict=True)", '        if _read_ledger(LEDGER)[0] == "unreadable":\n            return False\n'],
     ["        d = load()", "        if False:\n            return False\n"]),
    ("guard: save replaces an unreadable ledger", GUARD,
     '        if _read_ledger(LEDGER)[0] == "unreadable":\n            return False\n',
     "        if False:\n            return False\n"),
    ("guard: the lock locks nothing", GUARD,
     ["        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)", "        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)"],
     ["        pass", "        pass"]),
    ("guard: save writes without the lock", GUARD, "        if LEDGER not in _held:", "        if False:"),
    ("guard: a hook reads before it has the lock", GUARD,
     "    hold(LEDGER)         # when it is not free, change() refuses and the hook decides without writing\n    d = load()\n",
     "    d = load()\n    hold(LEDGER)\n"),
    ("guard: the inbox is appended without its lock", GUARD, "        if not hold(INBOX):", "        if False:"),
    ("guard: Stop blocks without a record", GUARD,
     "        return  # an unrecorded block", "        pass  # an unrecorded block"),
    ("guard: post-bash announces a failure it did not record", GUARD,
     "        return  # the failure is not on record, so the next attempt will not be denied: say nothing\n\n    rec = d[",
     "        d = {'attempts': {k: {'fails': 9}}}\n    rec = d["),
    ("guard: a hook decides from a change it could not save", GUARD,
     "    if not any([step(trial) for step in steps]) or not save(trial):\n        return False\n",
     "    any([step(trial) for step in steps])\n    save(trial)\n"),
    ("guard: a hook drains beside change()", GUARD,
     "    change(d, drain_inbox)\n", "    if drain_inbox(d):\n        save(d)\n"),
    ("guard: a failure recorded before the queue", GUARD,
     "    if not change(d, drain_inbox, fail):", "    if not change(d, fail):"),
    ("guard: an unreadable inbox is an empty one", GUARD, "        return False  # not read is", "        entries = []  # not read is"),
    ("guard: session start hides the rest", GUARD, "    if len(live) > 6:", "    if False:"),
    ("guard: session start lists every open record", GUARD,
     '    live = binding_blockers(d, data.get("cwd"))\n    if not live:\n        return\n    lines',
     "    live = open_blockers(d)\n    if not live:\n        return\n    lines"),
    ("guard: Stop binds every open record", GUARD,
     '    live = binding_blockers(d, data.get("cwd"))\n    if not live:\n        return\n    last_h',
     "    live = open_blockers(d)\n    if not live:\n        return\n    last_h"),
    ("guard: a repo label anywhere in the path counts as this repo", GUARD,
     '(r.get("repo") or "").lower() == here',
     '(r.get("repo") or "").lower() in (cwd or "").replace("\\\\", "/").lower()'),
    ("guard: an unreadable ledger is shown as an empty one", GUARD,
     '    if _read_ledger(path)[0] != "unreadable":\n        return None\n', "    return None\n"),
    ("guard: session start is silent on an unreadable ledger", GUARD, "    problem = unread(LEDGER)\n", "    problem = None\n"),
    ("guard: report shows an unreadable ledger as empty", GUARD, "    if unread(path):\n        print", "    if False:\n        print"),
    ("guard: earlier memory form reset", GUARD,
     "if isinstance(prior, (list, dict)) else set()", "if isinstance(prior, dict) else set()"),
    ("installer: no source-type check", INSTALLER,
     'if source.get("source") != "directory" or not source.get("path"):', 'if not source.get("path"):'),
    ("installer: no plugins-folder check", INSTALLER, "if inside(plugins, real_market):", "if False:"),
    ("installer: no symlink check", INSTALLER, "            if os.path.islink(cur):", "            if False:"),
    ("installer: no boundary check", INSTALLER,
     '    plugins = os.path.realpath(os.path.expanduser("~/.claude/plugins"))',
     '    return None\n    plugins = os.path.realpath(os.path.expanduser("~/.claude/plugins"))'),
    ("installer: boundary skips backup paths", INSTALLER,
     "[target for _, _, target in ops]", '[target for kind, _, target in ops if kind == "write"]'),
    ("installer: writes without --go-live", INSTALLER, "    if not go_live:", "    if False:"),
    ("installer: any argument is --go-live", INSTALLER,
     '    if args not in ([], ["--go-live"]):', "    if False:"),
    ("installer: a preview reads as installed", INSTALLER,
     'with --go-live at the end.")\n    return 3\n', 'with --go-live at the end.")\n    return 0\n'),
    ("installer: the undo steps leave out new files", INSTALLER,
     "        elif target not in backed_up:", "        elif False:"),
    ("installer: the undo steps leave out backups", INSTALLER, '        if kind == "backup":\n            print(',
     "        if False:\n            print("),
    ("installer: no undo steps when stopped", INSTALLER,
     "    finally:  # every way out of the loop, Ctrl-C included\n        print_undo(done)",
     "    except KeyboardInterrupt:\n        raise\n    else:\n        print_undo(done)"),
    ("installer: a part file stays", INSTALLER, "        os.unlink(new)\n        raise\n", "        raise\n"),
    ("installer: a Mac gets the Windows hooks file", INSTALLER,
     '    if os.path.relpath(src, SRC) == os.path.join("hooks", "hooks.json"):', "    if False:"),
    ("installer: no start check", INSTALLER, "        problem = start_problem(python)\n", "        problem = None\n"),
    ("installer: a hook may start another python", INSTALLER,
     "    if not started or any(c != python for c in started):", "    if False:"),
    ("installer: a Mac without the marketplace fails", INSTALLER,
     '    if entry is None and platform == "darwin":', "    if False:"),
    ("installer: a damaged list reads as none", INSTALLER,
     '        if platform != "darwin" or not isinstance(exc, FileNotFoundError):', '        if platform != "darwin":'),
    ("installer: a Mac is told nothing is unconfirmed", INSTALLER,
     '    if platform == "darwin":\n        print("NOT YET', '    if False:\n        print("NOT YET'),
    ("dod_gate: reads the whole payload", DOD,
     "    text = task_text(data)", '    text = "\\n".join(flatten(data, []))[:20000]'),
    ("dod_gate: a bare number is a commit", DOD,
     '    if URL.search(text) or SHA', '    if re.search(r"\\b[0-9a-f]{7,40}\\b", text) or URL.search(text) or SHA'),
    ("dod_gate: an issue reference is a PR", DOD,
     '    if URL.search(text) or SHA', '    if re.search(r"#\\d{1,6}\\b", text) or URL.search(text) or SHA'),
    ("dod_gate: a word is needed before every commit", DOD,
     'r"\\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\\b"', 'r"(?!)"'),
)


def unproven(msg):
    print("UNPROVEN: " + msg)
    sys.exit(2)


def git_exe():
    """git by name, else Git for Windows' standard place: donectl runs recipes with only the
    system folders on PATH, and Git for Windows does not install into them."""
    found = shutil.which("git")
    if found:
        return found
    candidate = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "cmd", "git.exe")
    if os.path.isfile(candidate):
        return candidate
    unproven("git not found on PATH or in the standard Git for Windows folder")


def git(*args):
    try:
        return subprocess.run([git_exe(), "-C", str(HERE), *args], capture_output=True, text=True,
                              encoding="utf-8", check=True).stdout
    except subprocess.CalledProcessError:
        # In WSL, a worktree made by Windows git names its git folder by a Windows path, which
        # Linux git cannot follow. Windows git can, given the Windows form of this folder.
        win = r"/mnt/c/Program Files/Git/cmd/git.exe"
        if not (shutil.which("wslpath") and os.path.isfile(win)):
            raise
        here = subprocess.run(["wslpath", "-w", str(HERE)], capture_output=True, text=True, check=True).stdout.strip()
        return subprocess.run([win, "-C", here, *args], capture_output=True, text=True,
                              encoding="utf-8", check=True).stdout


def run_tests(subject_kind, subject):
    """Run a suite with the stdlib runner against `subject` (pytest may not be importable
    under donectl). 'failed' only for a real test failure, 'ok' only for a clean run with
    nothing skipped, and 'error' when the suite could not run, so "could not run" never reads
    as "detected"."""
    files, env_var = SUITES[subject_kind]
    results = [run_file(tests, dict(os.environ, **{env_var: str(subject)})) for tests in files]
    errors = [r for r in results if r.startswith("error")]
    return errors[0] if errors else ("failed" if "failed" in results else "ok")


def run_file(tests, env):
    p = subprocess.run([sys.executable, str(tests)], env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tail = (p.stderr or "").strip().splitlines()[-1:] or [""]
    if p.returncode == 0 and tail[0].startswith("OK") and "skipped" not in tail[0]:
        return "ok"
    if p.returncode != 0 and tail[0].startswith("FAILED (failures=") and "errors=" not in tail[0]:
        return "failed"
    return "error: exit=%d last=%r" % (p.returncode, tail[0][:120])


def mutant(source, anchor, replacement, dest):
    """anchor/replacement are one string each, or equal-length lists for a mutant that removes
    two guards that cover the same case."""
    text = source.read_text(encoding="utf-8")
    pairs = zip(anchor, replacement) if isinstance(anchor, list) else [(anchor, replacement)]
    for a, r in pairs:
        if text.count(a) != 1:
            unproven("anchor occurs %d times in %s: %r" % (text.count(a), source.name, a[:60]))
        text = text.replace(a, r)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")
    return dest


def main():
    added = git("log", "--format=%H", "--diff-filter=A", "--", ":(top)" + GUARD_REL).split()
    if len(added) != 1:
        unproven("expected one commit adding %s, found %d" % (GUARD_REL, len(added)))
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        prefix = tmp / "prefix" / "guard.py"
        prefix.parent.mkdir()
        prefix.write_text(git("show", "%s:%s" % (added[0], GUARD_REL)), encoding="utf-8")
        results.append(("pre-fix guard (%s)" % added[0][:8], run_tests(GUARD, prefix)))
        for i, (label, subject, anchor, replacement) in enumerate(MUTANTS):
            root = tmp / ("m%d" % i)
            if subject is INSTALLER:
                shutil.copytree(HERE / "plugin", root / "plugin")  # the installer copies from ../plugin
                dest = root / "install" / INSTALLER.name
            else:
                dest = root / subject.name
            results.append((label, run_tests(subject, mutant(subject, anchor, replacement, dest))))
    clean = [("current " + s.name, run_tests(s, s)) for s in SUITES]
    ok = all(r == "failed" for _, r in results) and all(r == "ok" for _, r in clean)
    for label, r in results:
        print("  mutant  %-45s %s" % (label, r))
    for label, r in clean:
        print("  clean   %-45s %s" % (label, r))
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


main()
