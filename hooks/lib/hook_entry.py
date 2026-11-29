"""Which settings.json hook entry is an installer's own: one rule for every installer (grill 18).

Review rounds 4, 5, 7 and 8 of grill 18 each found an installer that took a hook entry for the
installed gate when it was not one: a lookalike file name, an echo naming the file, then the exact
command with "async": true (an async hook cannot block) or "type": "prompt". Round 7 fixed one
installer; round 8 found the same rule copied in the other. So the rule lives here, once, and every
installer that registers a PreToolUse hook calls it (hooks/lib/test_hook_entry.py finds them).

That rule counted only the exact entry the installer writes, and said a gate that runs twice is
safe. UNI-3522 showed it is not: matching hooks run in parallel, so two release gates started two
test runs at once, they collided on the same files, and a good push was refused. The rule also
missed an entry with "timeout" or "onFailure", or under another interpreter, and added a twin.

So ensure() now does two things under each matcher. It makes sure one SOUND entry exists, and it
removes any other sound one. Sound is still an allow-list, of shapes that guard at least as well as
the entry we write:
  - the item's keys are exactly "matcher" and "hooks", under the exact matcher;
  - the entry is type "command", and any other key is in EXTRA with a value that does not weaken it;
  - the command is `<interpreter> <our script> <our arguments>` and nothing else;
  - that interpreter runs Python when asked to. Asking is the proof; a name or a path is not.
Only a sound entry is ever removed, and only while a sound one stays that is at least as strong.
Anything else is left as it is, and reported when it names our script, because it may be a second
run of the gate that we cannot place.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import time
from functools import lru_cache
from pathlib import Path, PurePath
from typing import Iterable, NamedTuple

ITEM_KEYS = frozenset({"matcher", "hooks"})
# Claude Code's own default for a command hook, in seconds (code.claude.com/docs/en/hooks, read
# 29/11/2026). An entry without "timeout" waits this long, so a shorter one is weaker than ours.
DEFAULT_TIMEOUT = 600
EXTRA = {
    "timeout": lambda v: type(v) is int and v >= DEFAULT_TIMEOUT,
    "onFailure": lambda v: v == "block",
    "statusMessage": lambda v: isinstance(v, str),
}
# An interpreter has to answer with this. 3.9 is the oldest Python on the estate's Macs.
PROBE = "import sys; sys.exit(73 if sys.version_info >= (3, 9) else 1)"
PROBE_ANSWER = 73


class Change(NamedTuple):
    added: list[str]      # matchers that got this installer's entry
    removed: list[str]    # matchers that lost a second sound entry, once for each
    unplaced: list[str]   # matchers of entries that name the script and were left alone

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


def entry(command: str) -> dict:
    """The one hook entry an installer writes."""
    return {"type": "command", "command": command}


def _argv(command: str) -> list[str]:
    """The words the shell passes on. Hook commands run in sh, or Git Bash on Windows, so the
    POSIX rules apply on both: quoted backslashes stay, unquoted ones go. A line break ends a
    command in the shell but is only a space to shlex, so a command with one is not read at all."""
    command = command.strip()
    if "\n" in command or "\r" in command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _split(argv: list[str]) -> tuple[list[str], list[str]]:
    """(interpreter words, script and arguments)."""
    n = 2 if argv[:1] == ["/usr/bin/env"] else 1
    return argv[:n], argv[n:]


def _same_script(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


@lru_cache(maxsize=None)     # one question per interpreter per run
def _runs_python(interpreter: tuple[str, ...]) -> bool:
    if not os.path.isabs(interpreter[0]):
        return False
    try:
        return subprocess.run([*interpreter, "-c", PROBE], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60).returncode == PROBE_ANSWER
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _runs_our_script(command: str, ours: str) -> bool:
    got, want = _argv(command), _argv(ours)
    if got == want:
        return True
    interpreter, tail = _split(got)
    script, *args = _split(want)[1]
    return bool(tail) and _same_script(tail[0], script) and tail[1:] == args \
        and _runs_python(tuple(interpreter))


def is_sound(hook, command: str) -> bool:
    return (isinstance(hook, dict) and hook.get("type") == "command"
            and isinstance(hook.get("command"), str)
            and all(k in EXTRA and EXTRA[k](v) for k, v in hook.items()
                    if k not in ("type", "command"))
            and _runs_our_script(hook["command"], command))


def _sound(pre: list, matcher: str, command: str) -> list[tuple[dict, dict]]:
    return [(item, hook) for item in pre
            if isinstance(item, dict) and set(item) == ITEM_KEYS and item["matcher"] == matcher
            and isinstance(item["hooks"], list)
            for hook in item["hooks"] if is_sound(hook, command)]


def _keep_one(pre: list, found: list[tuple[dict, dict]]) -> int:
    """Keep the strongest of these entries, as strong as all of them together; drop the rest."""
    _, keep = max(found, key=lambda pair: ("onFailure" in pair[1], pair[1].get("timeout", 0)))
    timeouts = [hook["timeout"] for _, hook in found if "timeout" in hook]
    if timeouts:
        keep["timeout"] = max(timeouts)
    for item, hook in found:
        if hook is not keep:
            item["hooks"][:] = [h for h in item["hooks"] if h is not hook]
            if not item["hooks"]:
                pre[:] = [i for i in pre if i is not item]
    return len(found) - 1


def _unplaced(pre: list, matchers: list[str], command: str) -> list[str]:
    placed = [id(hook) for m in matchers for _, hook in _sound(pre, m, command)]
    name = PurePath(_split(_argv(command))[1][0]).name
    return [str(item.get("matcher")) for item in pre
            if isinstance(item, dict) and isinstance(item.get("hooks"), list)
            for hook in item["hooks"] if id(hook) not in placed and name in json.dumps(hook)]


def ensure(pre: list, matchers: Iterable[str], command: str) -> Change:
    """Leave exactly one sound entry for this command under each matcher, changing `pre` in place.

    `command` is the installer's own: `<interpreter> "<script>" [arguments]`."""
    if len(_split(_argv(command))[1]) < 1:
        raise ValueError(f"not an interpreter and a script: {command!r}")
    matchers = list(matchers)
    added, removed = [], []
    for matcher in matchers:
        found = _sound(pre, matcher, command)
        if found:
            removed += [matcher] * _keep_one(pre, found)
        else:
            pre.append({"matcher": matcher, "hooks": [entry(command)]})
            added.append(matcher)
    return Change(added, removed, _unplaced(pre, matchers, command))


def register(settings: Path, matchers: Iterable[str], command: str) -> Change:
    """ensure() on a settings.json. Backs up first, and writes nothing when nothing changed."""
    settings = Path(os.path.realpath(settings))     # never swap a symlink for a plain file
    data = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    change = ensure(data.setdefault("hooks", {}).setdefault("PreToolUse", []), matchers, command)
    name = PurePath(_split(_argv(command))[1][0]).name
    if change.changed:
        # ensure_ascii=False: the default rewrote every non-ASCII character in the user's settings.
        out = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        tmp = settings.with_name(settings.name + ".tmp")
        tmp.write_text(out, encoding="utf-8")
        if settings.exists():
            # Nanoseconds too: two installers in one second must not share a backup name.
            stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}"
            backup = settings.with_name(f"{settings.name}.bak.{stamp}")
            shutil.copy2(settings, backup)
            shutil.copymode(settings, tmp)
            print(f"backup: {backup}")
        os.replace(tmp, settings)
    for matcher in change.added:
        print(f"REGISTERED PreToolUse[{matcher}] -> {name}")
    for matcher in change.removed:
        print(f"REMOVED a second PreToolUse[{matcher}] -> {name}")
    if not change.changed:
        print(f"ALREADY REGISTERED: {name}")
    for matcher in change.unplaced:
        print(f"WARNING: an entry under PreToolUse[{matcher}] names {name} but is not one this "
              "installer can vouch for. It was left alone, and the gate may run twice. Read it.")
    return change
