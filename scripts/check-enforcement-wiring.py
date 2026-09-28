#!/usr/bin/env python3
"""Does every registered hook on THIS machine actually resolve to a file?

WHY THIS EXISTS
    `communication-contract.md` has told every session to run this script since
    02/09/2026, and until 2026-09-22 the file did not exist. An instruction
    pointing at a missing file is the same defect as a guard pointing at a missing
    script: it reads as enforcement and enforces nothing.

    On the day it was finally written it found, on the first run, exactly the
    failure it was supposed to catch. `settings.json` registered
    `~/.claude/hooks/TaskCompleted/dod_gate.py` and that directory did not exist,
    so the hook had been failing on every task completion. Claude Code treats any
    non-2 exit from a hook as a NON-BLOCKING error, which means the guarded action
    proceeds and nothing is printed. A gate that cannot run does not announce
    itself; that is the whole reason this check has to be mechanical.

WHAT IT CHECKS, AND WHAT IT DELIBERATELY DOES NOT
    It answers one question: can every command the settings register be found and
    executed? It does NOT ask whether a hook is correct, whether it blocks the
    right things, or whether it would fire on the input you care about. Those need
    a planted violation per hook, which is a bigger harness. Resolution is the
    floor, not the ceiling, and a PASS here means only that nothing is missing.

    Plugin-supplied hooks are checked too, because they are where several real
    gates live -- `${CLAUDE_PLUGIN_ROOT}` is expanded against the plugin's own
    directory. A plugin that is present but not enabled is reported and not failed:
    its hooks are not registered, so a missing file inside it is not a live hole.

DRIFT (RA-7802, 28/09/2026)
    Machines drifted apart in ways no check saw, and each cost a debugging
    session: the Mac Mini still ran the `autogit` hooks the MacBook had removed,
    and the MacBook's ~/.claude sat on a stale branch whose CI mirror deadlocked.
    `drift_problems()` reports both. Its first fleet run found all three
    machines' ~/.claude on side branches.

    Workspace trust is deliberately NOT checked here. It was, for one draft: the
    PC's runtime is untrusted in its config yet its agent ships work, so trust
    is no proxy for "the agent can act". The mesh runner's own preflight answers
    that directly, by having the agent write a file before it claims anything.

EXIT CODES: 0 = every registered command resolves and nothing has drifted,
            1 = at least one does not, or the machine has drifted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path(os.environ.get("HOME") or Path.home())
CLAUDE = HOME / ".claude"

# A hook entry names its program in `command` and may put the script in `args`.
# Both spellings are live in this estate, so both are resolved.
SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".mjs", ".ts", ".ps1")
ON_WINDOWS = os.name == "nt"  # one switch, so the self-test can drive the Windows branch on a Mac


def expand(raw: str, plugin_root: Path | None) -> str:
    out = raw.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin_root)) if plugin_root else raw
    out = out.replace("$CLAUDE_PLUGIN_ROOT", str(plugin_root)) if plugin_root else out
    return os.path.expanduser(os.path.expandvars(out))


def looks_like_a_path(token: str) -> bool:
    """A hook's args carry SUBCOMMANDS as well as paths.

    The first version of this checker treated every arg as a file and reported six
    missing hooks on its first run. All six were wrong: `pre-bash`, `post-bash`,
    `session-start` and `stop` are subcommands passed to the plugin's `guard.py`,
    not files. An over-reporting checker is as useless as one that misses things --
    it gets ignored, and then the one real finding is ignored with it.

    So only a token that is shaped like a path is resolved as one.
    """
    return ("/" in token or token.startswith(("~", ".")) or
            token.endswith(SCRIPT_SUFFIXES))


def _git_bash_path(token: str, git: str | None = None) -> Path | None:
    """Where Git Bash finds a POSIX path such as /usr/bin/env on Windows (RA-7802).

    Claude Code runs hooks through Git Bash there, so `/usr/bin/env python3` runs
    although no C:\\usr exists. Read as a Windows path it was reported MISSING,
    yet the PC's enforcement hooks wrote their logs on 28/09: they do run.
    """
    git = git or shutil.which("git")
    if not git or not token.startswith("/") or token.startswith("//"):
        return None
    for root in Path(git).parents:  # <Git>\cmd\git.exe, <Git>\bin\git.exe, <Git>\mingw64\bin\git.exe
        if (root / "usr" / "bin").is_dir():
            rel = root / token.lstrip("/")
            return next((c for c in (rel, rel.with_name(rel.name + ".exe")) if c.is_file()), None)
    return None


def resolve(token: str, *, is_interpreter: bool = False) -> tuple[bool, str]:
    """Return (found, how). A bare interpreter name is looked up on PATH."""
    token = token.strip().strip('"').strip("'")
    if not token:
        return True, "empty"
    if not is_interpreter and not looks_like_a_path(token):
        return True, f"{token} (subcommand, not a path)"
    if ON_WINDOWS:
        mapped = _git_bash_path(token)
        if mapped:
            return True, str(mapped)
    p = Path(token)
    if p.is_absolute() or token.startswith("."):
        return (p.exists(), str(p))
    found = shutil.which(token)
    return (found is not None, found or f"{token} (not on PATH)")


def split_command(cmd: str) -> list[str]:
    """Split a hook command, keeping a quoted path in one piece.

    Splitting on whitespace cut every Windows path at its first space
    ("C:\\Program Files\\...", "C:\\Users\\Disaster Recovery 4\\...") and reported
    ~50 missing hooks on the PC that all existed (RA-7802). Backslashes stay
    literal, so Windows paths survive; an unbalanced quote falls back to spaces.
    """
    import shlex
    try:
        return [t.strip('"').strip("'") for t in shlex.split(cmd, posix=False)]
    except ValueError:
        return cmd.replace('"', " ").replace("'", " ").split()


def script_tokens(cmd: str) -> list[str]:
    """Pull path-like arguments out of a shell-ish command string."""
    out = []
    for tok in split_command(cmd):
        if tok.endswith(SCRIPT_SUFFIXES) or tok.startswith(("/", "~", "./")):
            out.append(tok)
    return out


def check_hooks(blob: dict, source: str, plugin_root: Path | None,
                problems: list, checked: list) -> None:
    for event, entries in (blob or {}).items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            for h in entry.get("hooks", []) or []:
                cmd = h.get("command", "")
                targets: list[tuple[str, bool]] = []
                # the interpreter itself — a bare name here IS resolved on PATH
                # A command that IS an existing file is one program path, even with spaces
                # ("C:\Program Files\...\python.exe" unquoted on the PC); otherwise it is a
                # command line, e.g. "/usr/bin/env python3" with the script in `args`.
                whole = expand(cmd, plugin_root).strip()
                is_file = bool(whole) and Path(whole).is_file()
                parts = [whole] if is_file else split_command(whole)
                first = parts[0].strip() if parts else ""
                if first:
                    targets.append((first, True))
                # explicit args — paths only; subcommands are skipped by resolve()
                for a in h.get("args", []) or []:
                    targets.append((expand(a, plugin_root), False))
                # inline script paths inside the command string
                seen = {t for t, _ in targets}
                # ...and never re-split a command that is one existing file, or its
                # spaced path comes back as MISSING fragments (Cursor round 1).
                for t in ([] if is_file else script_tokens(expand(cmd, plugin_root))):
                    if t not in seen:
                        targets.append((t, False))

                for t, is_interp in targets:
                    ok, how = resolve(t, is_interpreter=is_interp)
                    checked.append((event, source, t, ok))
                    if not ok:
                        problems.append(
                            f"{event:<18} {source}\n"
                            f"    MISSING: {how}\n"
                            f"    command: {cmd[:110]}")


AUTOGIT = re.compile(r"""(?:^|[\s;&|({/"'`])autogit(?=$|[\s;&|)}"'`])""")  # autogit run as a program, quoted or not; not a word in a name


def autogit_problems(hooks: dict) -> list[str]:
    """autogit auto-commits and pushes from every session (disarmed under RA-7038)."""
    found = [f"{event}: {h.get('command', '')[:80]}"
             for event, entries in (hooks or {}).items() if isinstance(entries, list)
             for entry in entries for h in entry.get("hooks", []) or []
             if AUTOGIT.search(" ".join([str(h.get("command", "")), *map(str, h.get("args", []) or [])]))]
    return [f"DRIFT autogit hook registered — {f}" for f in found]


def checkout_problem(repo: Path, git=subprocess.run) -> str:
    """~/.claude must be on main and not behind the origin/main it last fetched."""
    def out(*args: str) -> str:
        done = git(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
        return done.stdout.strip() if done.returncode == 0 else ""
    branch = out("branch", "--show-current")
    if not branch:
        return ""  # not a git checkout here: nothing to compare
    if branch != "main":
        return f"DRIFT {repo} is on branch {branch}, not main"
    behind = out("rev-list", "--count", "HEAD..origin/main")
    return f"DRIFT {repo} is {behind} commit(s) behind origin/main" if behind not in ("", "0") else ""


def drift_problems(hooks: dict) -> list[str]:
    checkout = checkout_problem(CLAUDE)
    return autogit_problems(hooks) + ([checkout] if checkout else [])


def main() -> int:
    problems: list[str] = []
    checked: list = []
    notes: list[str] = []

    settings = CLAUDE / "settings.json"
    if not settings.exists():
        print(f"FAIL: {settings} does not exist — this machine registers no hooks at "
              f"all, which is the 'looks installed, nothing fires' state.")
        return 1

    data = json.loads(settings.read_text())
    check_hooks(data.get("hooks", {}), "settings.json", None, problems, checked)

    enabled = data.get("enabledPlugins", {}) or {}
    cache = CLAUDE / "plugins" / "cache"
    if cache.is_dir():
        for hooks_json in sorted(cache.glob("*/*/*/hooks/hooks.json")):
            root = hooks_json.parent.parent
            # cache/<owner>/<plugin>/<version>/ -> key is "<plugin>@<owner>"
            key = f"{root.parent.name}@{root.parent.parent.name}"
            if enabled.get(key) is False or key not in enabled:
                notes.append(f"skipped {key} (not enabled; its hooks are not registered)")
                continue
            blob = json.loads(hooks_json.read_text())
            check_hooks(blob.get("hooks", blob), f"plugin {key}", root,
                        problems, checked)

    drift = drift_problems(data.get("hooks", {}))
    ok_count = sum(1 for *_x, ok in checked if ok)
    print(f"resolved {ok_count}/{len(checked)} registered hook commands")
    for n in notes:
        print(f"  note: {n}")

    if problems:
        print(f"\nENFORCEMENT WIRING FAILED — {len(problems)} registered command(s) "
              f"cannot be found.\nA hook that cannot run exits non-2, which Claude Code "
              f"treats as a non-blocking\nerror, so the guarded action proceeds and "
              f"nothing is printed.\n")
        for p in problems:
            print(p + "\n")
        for d in drift:
            print("  " + d)
        return 1

    if drift:
        print(f"\nMACHINE DRIFT — {len(drift)} finding(s):")
        for d in drift:
            print("  " + d)
        return 1
    print("every registered hook command resolves on this machine; no drift")
    return 0


def self_test() -> int:
    """Prove this check can FAIL. A null result is not evidence until you have
    shown the check can return non-null."""
    import tempfile
    failures = []

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        real = td / "real_hook.py"
        real.write_text("#!/usr/bin/env python3\n")

        cases = [
            ("a registered script that exists", str(real), True),
            ("a registered script that does not", str(td / "gone.py"), False),
            ("a path under a directory that does not exist",
             str(td / "nodir" / "x.py"), False),
            # The first run of this checker reported six missing hooks that were
            # all subcommands. These three rows are why that cannot recur.
            ("a bare subcommand arg is not a path", "pre-bash", True),
            ("another subcommand arg", "session-start", True),
            ("a relative script arg that is missing IS a path",
             "./definitely-not-here.py", False),
        ]
        for label, path, expect_ok in cases:
            problems: list = []
            checked: list = []
            blob = {"PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": "/usr/bin/env python3",
                 "args": [path]}]}]}
            check_hooks(blob, "self-test", None, problems, checked)
            got_ok = not problems
            mark = "ok  " if got_ok == expect_ok else "FAIL"
            if got_ok != expect_ok:
                failures.append(label)
            print(f"{mark}  {label}")

    failures += spaced_path_self_test() + git_bash_self_test()
    failures += drift_self_test()
    if failures:
        print("\nself-test FAILED — this checker cannot be trusted to report a "
              "missing hook:")
        for f in failures:
            print("  -", f)
        return 1
    print("\nself-test: all controls held")
    return 0


def spaced_path_self_test() -> list[str]:
    """An unquoted command with spaces: whole when the file exists, missing when not.
    Cursor round 1: the whole path passed, then script_tokens re-split it on spaces
    and reported the fragments missing, which is the Windows phantom this closed."""
    import tempfile
    failures = []
    with tempfile.TemporaryDirectory() as td:
        hook = Path(td) / "Disaster Recovery 4" / "hooks" / "gate.py"
        hook.parent.mkdir(parents=True)
        hook.write_text("")
        for label, cmd, want_ok in (
                ("an unquoted existing spaced script path is whole", str(hook), True),
                ("an unquoted missing spaced script path is missing", str(hook.with_name("gone.py")), False)):
            problems: list = []
            check_hooks({"Stop": [{"hooks": [{"type": "command", "command": cmd}]}]},
                        "self-test", None, problems, [])
            print(f"{'ok  ' if (not problems) == want_ok else 'FAIL'}  {label}")
            if (not problems) != want_ok:
                failures.append(label)
    return failures


def git_bash_self_test() -> list[str]:
    """/usr/bin/env resolves inside a planted Git for Windows tree, and a POSIX path
    Git Bash does not have stays unresolved."""
    import tempfile
    failures = []
    with tempfile.TemporaryDirectory() as td:
        git_root = Path(td) / "Program Files" / "Git"
        for rel in ("cmd/git.exe", "usr/bin/env.exe", "usr/bin/only-in-git-bash.exe"):
            (git_root / rel).parent.mkdir(parents=True, exist_ok=True)
            (git_root / rel).write_text("")
        git = str(git_root / "cmd" / "git.exe")
        cases = [
            ("/usr/bin/env resolves under Git for Windows",
             _git_bash_path("/usr/bin/env", git), git_root / "usr" / "bin" / "env.exe"),
            ("a POSIX path Git Bash lacks stays missing",
             _git_bash_path("/usr/bin/not-here", git), None)]
        # Through resolve() itself, as Windows runs it: Cursor round 2 showed a
        # mutant that switched the Windows branch off passed every case above.
        from unittest import mock
        which = shutil.which
        with mock.patch.dict(globals(), ON_WINDOWS=True), \
                mock.patch.object(shutil, "which", lambda cmd, *a, **k: git if cmd == "git" else which(cmd, *a, **k)):
            # a tool no Mac or Linux box has, so only the Windows branch can find it
            cases += [("on Windows, resolve() finds a /usr/bin tool where Git Bash does",
                       resolve("/usr/bin/only-in-git-bash", is_interpreter=True)[0], True),
                      ("on Windows, resolve() still reports a path Git Bash lacks",
                       resolve("/usr/bin/not-here", is_interpreter=True)[0], False)]
        for label, got, want in cases:
            print(f"{'ok  ' if got == want else 'FAIL'}  {label}")
            if got != want:
                failures.append(label)
    return failures


def drift_self_test() -> list[str]:
    """Each drift check, planted both ways (RA-7802)."""
    import subprocess as sp
    import tempfile
    failures = []

    def fake_git(branch: str, behind: str = "0"):
        def run(cmd, **_):
            out = {"--show-current": branch, "--count": behind}
            key = next((k for k in out if k in cmd), "")
            return sp.CompletedProcess(cmd, 0 if out.get(key) else 1, stdout=out.get(key, ""))
        return run

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        autogit = {"Stop": [{"hooks": [{"command": "cd x && autogit ship"}]}]}
        lookalike = {"Stop": [{"hooks": [{"command": "/bin/check-autogit-status"},
                                         {"command": "python3 /hooks/no-autogit-guard.py"}]}]}
        cases = [
            ("an autogit hook is drift", bool(autogit_problems(autogit)), True),
            ("a quoted autogit hook is drift",
             bool(autogit_problems({"Stop": [{"hooks": [{"command": 'sh -c "autogit ship"'}]}]})), True),
            ("a hook merely named like autogit is not drift", bool(autogit_problems(lookalike)), False),
            ("no autogit hook is not drift", bool(autogit_problems({"Stop": []})), False),
            ("a side branch is drift", bool(checkout_problem(td, fake_git("feat/x"))), True),
            ("main but behind is drift", bool(checkout_problem(td, fake_git("main", "3"))), True),
            ("main and current is not drift", bool(checkout_problem(td, fake_git("main", "0"))), False),
            ("no git checkout here is not drift", bool(checkout_problem(td, fake_git(""))), False),
            ("a quoted path with spaces stays whole",
             split_command('"C:\\Program Files\\node.exe" "C:\\Users\\A B\\hook.js" run')
             == ["C:\\Program Files\\node.exe", "C:\\Users\\A B\\hook.js", "run"], True),
        ]
    for label, got, want in cases:
        print(f"{'ok  ' if got == want else 'FAIL'}  {label}")
        if got != want:
            failures.append(label)
    return failures


if __name__ == "__main__":
    sys.exit(self_test() if "--self-test" in sys.argv else main())
