#!/usr/bin/env python3
"""Switch the Artlist MCP server back on in a Claude config (~/.claude.json) by removing its
exact id from every disabledMcpServers list, at the top level and under each project.

Usage: enable-artlist.py <config.json> [server-id]       (server-id defaults to "artlist")

Only the exact id is removed. The 15/10/2026 version matched the substring "rtlist" and would
have re-enabled any other server whose id happened to contain it, silently rewriting the
disabled-server policy (review finding, 28/11/2026). If the exact id is disabled nowhere but a
look-alike is, the script names the look-alikes and changes nothing: pass the right id as the
second argument. The file is rewritten atomically beside a .bak-artlist copy, with its mode kept.
"""
import json
import os
import shutil
import sys
import tempfile

DEFAULT_ID = "artlist"


def scopes_of(config):
    """The top-level config and every project entry: the places a disabledMcpServers list lives."""
    projects = config.get("projects") if isinstance(config, dict) else None
    found = [v for v in (projects or {}).values() if isinstance(v, dict)] if isinstance(projects, dict) else []
    return found + ([config] if isinstance(config, dict) else [])


def disabled_lists(config):
    return [s["disabledMcpServers"] for s in scopes_of(config) if isinstance(s.get("disabledMcpServers"), list)]


def enable(config, server_id):
    """Remove server_id from every disabledMcpServers list in place; return how many entries left."""
    removed = 0
    for scope in scopes_of(config):
        lst = scope.get("disabledMcpServers")
        if isinstance(lst, list):
            kept = [x for x in lst if x != server_id]
            removed += len(lst) - len(kept)
            scope["disabledMcpServers"] = kept
    return removed


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    path = argv[1]
    server_id = argv[2] if len(argv) > 2 else DEFAULT_ID
    with open(path) as fh:
        config = json.load(fh)
    entries = [x for lst in disabled_lists(config) for x in lst]
    if server_id not in entries:
        lookalikes = sorted({x for x in entries if isinstance(x, str) and server_id.lower() in x.lower()})
        if lookalikes:
            print(f"no disabled server has the exact id {server_id!r}; look-alikes left untouched: "
                  f"{lookalikes}. Pass the exact id as the second argument.", file=sys.stderr)
            return 1
        print(f"{server_id!r} is not disabled anywhere in {path}; nothing to change")
        return 0
    shutil.copy(path, path + ".bak-artlist")
    removed = enable(config, server_id)
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".enable-artlist.")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(config, fh, indent=2)
            fh.write("\n")
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print(f"{server_id} switched back on in {removed} place(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
