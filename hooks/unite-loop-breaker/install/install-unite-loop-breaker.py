#!/usr/bin/env python3
"""Sync the reviewed unite-loop-breaker plugin into the local unite-group marketplace.

WHY THIS EXISTS. The plugin had no git home: a local marketplace folder registered as a
`directory` source, and an installed copy under ~/.claude/plugins/cache. Both were patched
by hand, separately, and drifted (23/10/2026). This repo now holds the one reviewed copy,
and this installer is the only thing that moves it onto a machine.

WHAT IT DOES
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

WHAT IT DOES NOT DO. It never writes ~/.claude/plugins: an agent must not edit the thing
that checks it, and the auto-mode classifier blocks that. The app copies the marketplace
into its cache when the founder runs the two commands this prints.

WINDOWS ONLY, a named limit: hooks.json names C:\\Program Files\\Python311\\python.exe. On
any other platform it refuses rather than install hooks that cannot start.
"""
from __future__ import annotations

import filecmp
import json
import os
import shutil
import sys
import time

SRC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugin"))
NAME = "unite-loop-breaker"
MARKET = "unite-group"


def fail(msg: str) -> int:
    sys.stderr.write("install-unite-loop-breaker: %s\n" % msg)
    return 1


def backup(path: str, stamp: str) -> str:
    dest = "%s.bak-%s" % (path, stamp)
    shutil.copy2(path, dest)
    return dest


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
        return fail("refused: hooks.json names a Windows Python path; this installer is Windows-only")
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
    # Every check runs before anything is written, so a refusal changes nothing.
    problem = boundary_problem(market, [d for _, d in plan] + [manifest])
    if problem:
        return fail("refused: %s" % problem)
    with open(os.path.join(SRC, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        version = json.load(f)["version"]
    with open(manifest, encoding="utf-8") as f:
        market_data = json.load(f)
    entries = [p for p in market_data.get("plugins", []) if p.get("name") == NAME]
    if len(entries) != 1:
        return fail("refused: %s lists %d %s entries; expected 1" % (manifest, len(entries), NAME))

    copied = backed_up = 0
    for src, dest in plan:
        if os.path.isfile(dest) and filecmp.cmp(src, dest, shallow=False):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isfile(dest):
            backup(dest, stamp)
            backed_up += 1
        shutil.copy2(src, dest)
        copied += 1

    if entries[0].get("version") != version:
        backup(manifest, stamp)
        entries[0]["version"] = version
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump(market_data, f, indent=2)
            f.write("\n")
        copied += 1

    print("install-unite-loop-breaker: %d file(s) written, %d backed up, version %s, into %s"
          % (copied, backed_up, version, dest_root))
    if copied:
        print("To load it, run these two commands yourself:")
        print("  claude plugin marketplace update %s" % MARKET)
        print("  claude plugin update %s@%s" % (NAME, MARKET))
    return 0


if __name__ == "__main__":
    sys.exit(main())
