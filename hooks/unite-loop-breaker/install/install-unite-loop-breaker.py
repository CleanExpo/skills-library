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

WINDOWS ONLY, a named limit: hooks.json names C:\\Program Files\\Python311\\python.exe. On
any other platform it refuses (exit 3, declined on purpose, which bootstrap.sh does not count as
a failure) rather than install hooks that cannot start.
"""
from __future__ import annotations

import filecmp
import json
import os
import sys
import time

SRC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin"))
NAME = "unite-loop-breaker"
MARKET = "unite-group"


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


def main(platform: str = sys.platform) -> int:
    if platform != "win32":
        fail("refused: hooks.json names a Windows Python path; this installer is Windows-only")
        return 3
    args = sys.argv[1:]
    if args not in ([], ["--go-live"]):
        return fail("refused: unknown arguments %r; the only one is --go-live" % (args,))
    go_live = bool(args)
    known = os.path.expanduser("~/.claude/plugins/known_marketplaces.json")
    try:
        with open(known, encoding="utf-8") as f:
            entry = json.load(f).get(MARKET) or {}
    except (OSError, ValueError) as exc:
        return fail("refused: cannot read %s (%s)" % (known, exc))
    source = entry.get("source") or {}
    if source.get("source") != "directory" or not source.get("path"):
        return fail("refused: marketplace %r is not registered as a directory source; nothing to sync" % MARKET)
    market = source["path"]
    manifest = os.path.join(market, ".claude-plugin", "marketplace.json")
    if not os.path.isfile(manifest):
        return fail("refused: %s is missing, so %s is not a marketplace folder" % (manifest, market))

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
        if os.path.isfile(dest) and filecmp.cmp(src, dest, shallow=False):
            continue
        if os.path.lexists(dest):
            ops.append(("backup", dest, "%s.bak-%s" % (dest, stamp)))
        with open(src, "rb") as f:
            ops.append(("write", f.read(), dest))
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
        return preview([target for kind, _, target in ops if kind == "write"], version, dest_root)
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
    if copied:
        print("If the plugin is enabled, these files are live now: the app runs them from that folder.")
        print("Sessions already open use the new scripts from their next hook; a changed hooks.json waits")
        print("for a new session.")
        print("To see which folder the app runs: claude plugin list (the \"Read from\" line)")
    return 0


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


def preview(writes: list, version: str, dest_root: str) -> int:
    """Without --go-live: exit 0 when the marketplace already holds this version, 3 when it does not,
    so "nothing was installed" never reads as installed."""
    if not writes:
        print("install-unite-loop-breaker: %s is current (version %s)" % (dest_root, version))
        return 0
    print("install-unite-loop-breaker: nothing written. %d file(s) would change, version %s:" % (len(writes), version))
    for target in writes:
        print("  %s" % target)
    print("Writing them changes the live guard at once, in sessions already open too. A person decides when.")
    print("To do it, run this same command with --go-live at the end.")
    return 3


if __name__ == "__main__":
    sys.exit(main())
