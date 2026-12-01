#!/usr/bin/env python3
"""Sync the reviewed unite-loop-breaker plugin into the local unite-group marketplace.

WHY THIS EXISTS. The plugin had no git home: a local marketplace folder registered as a
`directory` source, and an installed copy under ~/.claude/plugins/cache. Both were patched
by hand, separately, and drifted (23/10/2026). This repo now holds the one reviewed copy,
and this installer is the only thing that moves it onto a machine.

--go-live CHANGES THE LIVE GUARD AT ONCE. The app runs a directory-source marketplace from that
folder itself, not from its copy under ~/.claude/plugins/cache. Reproduced 30/11/2026 on Claude
Code 2.1.330 with a throwaway plugin (UNI-3648): an edited hook script ran in a session that was
already open, with no command run. An edited hooks.json waited for a new session.
`claude plugin marketplace update` and `claude plugin update` refreshed the app's copy and changed
nothing about what ran. A git-source marketplace, the control, did wait for those two commands.

So without --go-live this writes nothing: it lists what would change and exits 3. This checkout is
the staging folder, because the app does not read it. A person decides when to give --go-live; an
agent must not edit the thing that checks it unless a person asked for that. The flag makes going
live a decision, it does not enforce who makes it: nothing here can tell a person from an agent.

WHAT --go-live DOES
  * Reads ~/.claude/plugins/known_marketplaces.json. The `unite-group` marketplace must be
    registered with source type `directory`; otherwise it refuses (exit 1) and changes
    nothing, because there is no local folder to sync.
  * Copies every file under ../plugin into <marketplace>/unite-loop-breaker. A file that
    differs is backed up first as <file>.bak-<YYYYMMDD-HHMMSS>; an identical file is left
    alone, so a second run copies nothing.
  * Sets that plugin's version in <marketplace>/.claude-plugin/marketplace.json to the
    version in plugin.json (backed up the same way), so the app sees an update.
  * Before writing anything, refuses when the marketplace sits inside ~/.claude/plugins, or
    when any file or folder it would write is a symlink or resolves outside the marketplace
    (boundary_problem). A refusal writes nothing.

WHAT IT DOES NOT DO. It never writes ~/.claude/plugins (the auto-mode classifier blocks that).
That protects the app's own files and does not protect the live guard. The files are replaced one
at a time, so a hook that starts during a run can see some old and some new files.

WINDOWS AND macOS (UNI-3702). The reviewed hooks.json names the Windows Python,
C:\\Program Files\\Python311\\python.exe. On a Mac the same file is written with /usr/bin/python3
in that place and nothing else changed (hooks_for), so there is one hooks file to review. That
Python is first made to compile every script, and the run refuses when it cannot (start_problem):
a hook that cannot start means no guard, and nothing would say so. A Mac without the unite-group
marketplace declines (exit 3, which bootstrap.sh does not count as a failure), and so does any
other platform, for which no Python is named.

NOT YET CONFIRMED ON A MAC: that the app runs the marketplace folder, as reproduced on Windows,
and not its cached copy. Treat --go-live as live at once, then confirm which copy runs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

SRC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin"))
NAME = "unite-loop-breaker"
MARKET = "unite-group"
# The Python each platform's hooks start. The reviewed hooks.json names the Windows one.
PYTHON = {"win32": r"C:\Program Files\Python311\python.exe", "darwin": "/usr/bin/python3"}
COMPILE = "import sys\ncompile(open(sys.argv[1], 'rb').read(), sys.argv[1], 'exec')\n"


def fail(msg: str) -> int:
    sys.stderr.write("install-unite-loop-breaker: %s\n" % msg)
    return 1


def execute(kind: str, source, target: str) -> None:
    """The only writer in this file. Neither kind follows a link at `target`: a backup is
    created exclusively (it fails if anything, a link included, is already there), and a write
    goes to a new temporary file beside `target` that then replaces `target` itself. Each operation
    completes or leaves no file of its own behind, so the completed ones are all there is to undo."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if kind == "backup":
        with open(source, "rb") as f:
            source = f.read()
    new = target if kind == "backup" else "%s.tmp-%d" % (target, os.getpid())
    f = open(new, "xb")
    try:
        with f:
            f.write(source)
        if kind == "write":
            os.replace(new, target)
    except BaseException:
        os.unlink(new)
        raise


def boundary_problem(market: str, targets: list) -> str | None:
    """Why writing `targets` could leave the marketplace folder, or None when it cannot.

    Review of dad16c56: shutil.copy2 follows a symlink, so a linked guard.py in the marketplace
    sent the copy into ~/.claude/plugins/cache. So the rule is an allow-list: every target and
    every folder from the marketplace down to it must be a real file or folder (no symlink), must
    resolve inside the marketplace, and the marketplace must not sit inside ~/.claude/plugins.
    """
    plugins = os.path.realpath(os.path.expanduser("~/.claude/plugins"))
    real_market = os.path.realpath(market)
    if os.path.islink(market):
        return "the marketplace folder %s is a symlink; nothing was written" % market
    if inside(plugins, real_market):
        return "the marketplace %s is inside %s, which this installer never writes" % (market, plugins)
    for target in targets:
        cur = market
        for part in os.path.relpath(target, market).split(os.sep):
            cur = os.path.join(cur, part)
            if os.path.islink(cur):
                return "%s is a symlink; nothing was written" % cur
        if not inside(real_market, os.path.realpath(target)):
            return "%s resolves outside %s; nothing was written" % (target, market)
    return None


def inside(parent: str, child: str) -> bool:
    """True when `child` is `parent` or below it. Different drives are never inside."""
    try:
        return os.path.commonpath([os.path.normcase(parent), os.path.normcase(child)]) == os.path.normcase(parent)
    except ValueError:
        return False


def hooks_for(data: bytes, python: str) -> bytes:
    """The reviewed hooks.json as written where hooks start `python`: only that path changes.
    Raises ValueError when any hook would start something else."""
    def command(path: str) -> bytes:
        return ('"command": %s' % json.dumps(path)).encode("utf-8")

    data = data.replace(command(PYTHON["win32"]), command(python))
    try:
        started = [hook.get("command") for groups in json.loads(data)["hooks"].values()
                   for group in groups for hook in group["hooks"]]
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("it is not a hooks file (%s)" % type(exc).__name__)
    if not started or any(c != python for c in started):
        raise ValueError("not every hook would start %s" % python)
    return data


def start_problem(python: str) -> str | None:
    """Why `python` cannot start the plugin's scripts on this machine, or None when it can. It
    compiles each one and runs none."""
    scripts = os.path.join(SRC, "scripts")
    for name in sorted(n for n in os.listdir(scripts) if n.endswith(".py")):
        try:
            run = subprocess.run([python, "-c", COMPILE, os.path.join(scripts, name)],
                                 capture_output=True, text=True, errors="replace", timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return "%s cannot start %s (%s)" % (python, name, exc)
        if run.returncode != 0:
            last = (run.stderr.strip().splitlines() or ["no message"])[-1]
            return "%s cannot start %s (exit %d: %s)" % (python, name, run.returncode, last)
    return None


def registered(known: str):
    """The marketplace's entry in the app's list, or None when the list has none."""
    with open(known, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("it is not a JSON object")
    return data.get(MARKET)


def contents(src: str, python: str) -> bytes:
    """What the marketplace should hold for the checkout's file `src`."""
    with open(src, "rb") as f:
        data = f.read()
    if os.path.relpath(src, SRC) == os.path.join("hooks", "hooks.json"):
        return hooks_for(data, python)
    return data


def holds(path: str, data: bytes) -> bool:
    if not os.path.isfile(path):
        return False
    with open(path, "rb") as f:
        return f.read() == data


def main(platform: str = sys.platform) -> int:
    python = PYTHON.get(platform)
    if python is None:
        fail("refused: no Python is named for platform %r; this installer supports Windows and macOS" % platform)
        return 3
    args = sys.argv[1:]
    if args not in ([], ["--go-live"]):
        return fail("refused: unknown arguments %r; the only one is --go-live" % (args,))
    go_live = bool(args)
    known = os.path.expanduser("~/.claude/plugins/known_marketplaces.json")
    try:
        entry = registered(known)
    except (OSError, ValueError) as exc:
        if platform != "darwin" or not isinstance(exc, FileNotFoundError):
            return fail("refused: cannot read %s (%s)" % (known, exc))
        entry = None
    if entry is None and platform == "darwin":  # bootstrap.sh runs this on every Mac
        fail("declined: marketplace %r is not registered on this Mac; nothing to sync" % MARKET)
        return 3
    source = (entry or {}).get("source") or {}
    if source.get("source") != "directory" or not source.get("path"):
        return fail("refused: marketplace %r is not registered as a directory source; nothing to sync" % MARKET)
    market = source["path"]
    manifest = os.path.join(market, ".claude-plugin", "marketplace.json")
    if not os.path.isfile(manifest):
        return fail("refused: %s is missing, so %s is not a marketplace folder" % (manifest, market))
    if platform == "darwin":
        problem = start_problem(python)
        if problem:
            return fail("refused: %s; nothing was written" % problem)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest_root = os.path.join(market, NAME)
    plan = []
    for root, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".pyc"):
                src = os.path.join(root, name)
                plan.append((src, os.path.join(dest_root, os.path.relpath(src, SRC))))
    with open(os.path.join(SRC, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        version = json.load(f)["version"]
    with open(manifest, encoding="utf-8") as f:
        market_data = json.load(f)
    entries = [p for p in market_data.get("plugins", []) if p.get("name") == NAME]
    if len(entries) != 1:
        return fail("refused: %s lists %d %s entries; expected 1" % (manifest, len(entries), NAME))

    # ONE LIST OF WRITES (review of faa2a09e: backups were written but never checked, the second
    # instance of "the installer writes a path its boundary check did not see"). Every write,
    # backups included, is an entry in `ops`; the boundary check reads `ops`, and the executor
    # writes only what is in `ops`. Nothing else in this file writes.
    ops = []  # (kind, source path or bytes, target)
    for src, dest in plan:
        try:
            data = contents(src, python)
        except ValueError as exc:
            return fail("refused: %s: %s; nothing was written" % (src, exc))
        if holds(dest, data):
            continue
        if os.path.lexists(dest):
            ops.append(("backup", dest, "%s.bak-%s" % (dest, stamp)))
        ops.append(("write", data, dest))
    if entries[0].get("version") != version:
        entries[0]["version"] = version
        ops.append(("backup", manifest, "%s.bak-%s" % (manifest, stamp)))
        ops.append(("write", (json.dumps(market_data, indent=2) + "\n").encode("utf-8"), manifest))
    problem = boundary_problem(market, [target for _, _, target in ops])
    if problem:
        return fail("refused: %s" % problem)
    for kind, _, target in ops:
        if kind == "backup" and os.path.lexists(target):
            return fail("refused: backup %s already exists; nothing was written" % target)
    if not go_live:
        return preview([target for kind, _, target in ops if kind == "write"], version, dest_root, platform)
    done = []
    try:
        for kind, source, target in ops:
            execute(kind, source, target)
            done.append((kind, source, target))
    except OSError as exc:
        return fail("write failed part-way (%s); the live guard may now be a mix of old and new files. "
                    "The printed steps undo what was written; with no steps, nothing was" % exc)
    finally:  # every way out of the loop, Ctrl-C included
        print_undo(done)
    copied = sum(1 for kind, _, _ in ops if kind == "write")
    backed_up = sum(1 for kind, _, _ in ops if kind == "backup")

    print("install-unite-loop-breaker: %d file(s) written, %d backed up, version %s, into %s"
          % (copied, backed_up, version, dest_root))
    if copied and platform != "darwin":
        print("If the plugin is enabled, these files are live now: the app runs them from that folder.")
        print("Sessions already open use the new scripts from their next hook; a changed hooks.json waits")
        print("for a new session.")
        print("To see which folder the app runs: claude plugin list (the \"Read from\" line)")
    mac_note(platform)
    return 0


def mac_note(platform: str) -> None:
    """What is not known about a Mac, said wherever a run reports on the folder (UNI-3702)."""
    if platform == "darwin":
        print("NOT YET CONFIRMED ON A MAC: whether the app runs this folder or its cached copy. Treat a")
        print("write here as live at once. If the app runs the cached copy, that one changes with:")
        print("  claude plugin update %s@%s" % (NAME, MARKET))
        print("and then a new session.")


def print_undo(done: list) -> None:
    """The steps that undo `done`, one for each completed operation and none left out: moving a backup
    back undoes it and the write after it, and a file with no backup was not there before."""
    if not done:
        return
    print("To undo what this run wrote, do all of these steps:")
    backed_up = [source for kind, source, _ in done if kind == "backup"]
    for kind, source, target in done:
        if kind == "backup":
            print("  move back: %s | over: %s" % (target, source))
        elif target not in backed_up:
            print("  delete: %s" % target)


def preview(writes: list, version: str, dest_root: str, platform: str) -> int:
    """Without --go-live: exit 0 when the marketplace already holds this version, 3 when it does not,
    so "nothing was installed" never reads as installed."""
    if not writes:
        print("install-unite-loop-breaker: %s is current (version %s)" % (dest_root, version))
        mac_note(platform)
        return 0
    print("install-unite-loop-breaker: nothing written. %d file(s) would change, version %s:" % (len(writes), version))
    for target in writes:
        print("  %s" % target)
    if platform != "darwin":
        print("Writing them changes the live guard at once, in sessions already open too.")
    mac_note(platform)
    print("A person decides when.")
    print("To do it, run this same command with --go-live at the end.")
    return 3


if __name__ == "__main__":
    sys.exit(main())
