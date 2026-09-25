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

EXIT CODES: 0 = every registered command resolves, 1 = at least one does not.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

HOME = Path(os.environ.get("HOME") or Path.home())
CLAUDE = HOME / ".claude"

# A hook entry names its program in `command` and may put the script in `args`.
# Both spellings are live in this estate, so both are resolved.
SCRIPT_SUFFIXES = (".py", ".sh", ".js", ".mjs", ".ts", ".ps1")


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


def resolve(token: str, *, is_interpreter: bool = False) -> tuple[bool, str]:
    """Return (found, how). A bare interpreter name is looked up on PATH."""
    token = token.strip().strip('"').strip("'")
    if not token:
        return True, "empty"
    if not is_interpreter and not looks_like_a_path(token):
        return True, f"{token} (subcommand, not a path)"
    p = Path(token)
    if p.is_absolute() or token.startswith("."):
        return (p.exists(), str(p))
    found = shutil.which(token)
    return (found is not None, found or f"{token} (not on PATH)")


def script_tokens(cmd: str) -> list[str]:
    """Pull path-like arguments out of a shell-ish command string."""
    out = []
    for tok in cmd.replace('"', " ").replace("'", " ").split():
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
                first = expand(cmd, plugin_root).split()[0] if cmd.split() else ""
                if first:
                    targets.append((first, True))
                # explicit args — paths only; subcommands are skipped by resolve()
                for a in h.get("args", []) or []:
                    targets.append((expand(a, plugin_root), False))
                # inline script paths inside the command string
                seen = {t for t, _ in targets}
                for t in script_tokens(expand(cmd, plugin_root)):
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
        return 1

    print("every registered hook command resolves on this machine")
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

    if failures:
        print("\nself-test FAILED — this checker cannot be trusted to report a "
              "missing hook:")
        for f in failures:
            print("  -", f)
        return 1
    print("\nself-test: all controls held")
    return 0


if __name__ == "__main__":
    sys.exit(self_test() if "--self-test" in sys.argv else main())
