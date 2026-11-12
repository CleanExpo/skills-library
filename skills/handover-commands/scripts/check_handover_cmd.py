#!/usr/bin/env python3
"""Check a command before it is handed to Phill to run on a named machine (UNI-3365).

    python3 check_handover_cmd.py --machine mini < cmd.sh
    python3 check_handover_cmd.py --machine macbook --file cmd.sh --probe

Why: commands handed to Phill failed repeatedly because they used `~` paths and never said which
machine they were for. He runs them on the Mac Mini (user phill-mac) while the folders live on the
MacBook (user phillmcgurk). The accepted shape is:

    [ "$(hostname -s)" = Phills-MacBook-Pro ] && git -C /Users/phillmcgurk/<path> status

A command is refused (exit 1, one plain-English reason per fault) when it
  - uses a `~` or $HOME path (it means a different folder on each machine),
  - has no host guard naming the target machine, or a guard naming another machine,
  - holds an absolute /Users/<name>/ path whose name is not that machine's user,
  - with --probe, names an absolute path that does not exist on that machine.

Exit codes: 0 fine, 1 refused, 2 usage error (unknown machine, nothing to read), 3 UNKNOWN: --probe
could not reach the machine, so existence was not checked. 3 is never a pass.

The machines come from machines.json beside this folder: the one table. Paths are read from the
text only; nothing in the command is run. --probe runs `test -e <path>` on this machine, or over
`ssh <alias>` for another one, and nothing else.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import socket
import subprocess
import sys
from pathlib import Path

TABLE = Path(__file__).resolve().parent.parent / "machines.json"
USERS_PATH = re.compile(r"^/Users/([^/]+)(?:/|$)")
SKIP_PROBE = ("/dev/",)
CHAIN_OPS = {"&&", "||", ";", "&", "|"}
GUARD_JOIN = "&&"


def machines() -> dict:
    data = json.loads(TABLE.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


class Ctx:
    def __init__(self, command, name, machine, tokens, probe, this_host, ssh_cmd):
        self.command, self.name, self.machine = command, name, machine
        self.tokens, self.probe, self.this_host, self.ssh_cmd = tokens, probe, this_host, ssh_cmd

    def paths(self):
        """Absolute paths named in the command, one per word (a --flag=/path value counts)."""
        out = []
        for tok in self.tokens:
            for val in re.split(r"[=:]", tok):
                if val.startswith("/") and len(val) > 1 and not val.startswith(SKIP_PROBE):
                    out.append(val)
        return out


def rule_tilde(ctx):
    """Allow-list of parsed forms: a `~` or $HOME anywhere in any word is refused."""
    bad = [t for t in ctx.tokens if "~" in t or "$HOME" in t or "${HOME}" in t]
    return [("REFUSED", f"'{t}' holds ~ or $HOME, which is a different folder on each machine. "
                        f"Write the full path, for example {ctx.machine['home']}/...") for t in bad]


def guard_tokens(host):
    return ["[", "$(hostname -s)", "=", host, "]", GUARD_JOIN]


def rule_host_guard(ctx):
    """Parsed, not searched: the first words must be exactly the guard for this machine joined to
    the action by &&. The word `hostname` anywhere else, or a chain that can skip the guard
    (; || &), is refused."""
    host = ctx.machine["hostname"]
    want = guard_tokens(host)
    out = []
    if ctx.tokens[:len(want)] != want:
        out.append(("REFUSED", f"the command must START with the host guard: [ \"$(hostname -s)\" = {host} ] && ... "
                               f"so it stops on the wrong machine ({ctx.name} is {host}). Found no such guard first."))
        return out
    rest = ctx.tokens[len(want):]
    if not rest:
        out.append(("REFUSED", "the host guard guards nothing: add the action after &&"))
    if any("hostname" in t for t in rest):
        out.append(("REFUSED", "the word hostname appears again after the guard; there is exactly one guard, first"))
    if any(t in CHAIN_OPS - {"&&", "|"} for t in rest):
        out.append(("REFUSED", "after the guard use only && (and | pipes); ; || and & can run something unguarded"))
    return out


def rule_home_prefix(ctx):
    out = []
    for p in ctx.paths():
        m = USERS_PATH.match(p)
        if m and m.group(1) != ctx.machine["user"]:
            out.append(("REFUSED", f"{p} is under /Users/{m.group(1)}, but {ctx.name}'s user is "
                                   f"{ctx.machine['user']}. Use {ctx.machine['home']}/..."))
    return out


def _exists(ctx, path):
    """True, False, or None when the machine could not be asked."""
    if ctx.this_host == ctx.machine["hostname"]:
        return subprocess.run(["test", "-e", path]).returncode == 0
    alias = ctx.machine.get("ssh")
    if not alias and not ctx.ssh_cmd:
        return None
    cmd = (ctx.ssh_cmd or ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", alias]) + [
        "test", "-e", shlex.quote(path)]
    try:
        rc = subprocess.run(cmd, capture_output=True, timeout=30).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, 1: False}.get(rc)  # 255 and anything else: could not ask


def rule_exists(ctx):
    if not ctx.probe:
        return []
    out = []
    for p in ctx.paths():
        found = _exists(ctx, p)
        if found is None:
            out.append(("UNKNOWN", f"UNKNOWN: could not reach {ctx.name} to check that {p} exists, "
                                   "so it was not checked. This is not a pass."))
        elif not found:
            out.append(("REFUSED", f"{p} does not exist on {ctx.name}."))
    return out


RULES = (("tilde", rule_tilde), ("host_guard", rule_host_guard),
         ("home_prefix", rule_home_prefix), ("exists", rule_exists))


def check(command, machine, probe=False, this_host=None, ssh_cmd=None):
    """Returns (exit code, [(kind, message)])."""
    table = machines()
    if machine not in table:
        return 2, [("REFUSED", f"unknown machine '{machine}'. Known: {', '.join(sorted(table))}")]
    if not command.strip():
        return 1, [("REFUSED", "the command is empty")]
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        tokens = list(lex)
    except ValueError as exc:
        return 1, [("REFUSED", f"cannot read the command ({exc}); fix the quoting before handing it over")]
    here = this_host or socket.gethostname().split(".")[0]
    ctx = Ctx(command, machine, table[machine], tokens, probe, here, ssh_cmd)
    msgs = [m for _, rule in RULES for m in rule(ctx)]
    if any(k == "REFUSED" for k, _ in msgs):
        return 1, msgs
    if any(k == "UNKNOWN" for k, _ in msgs):
        return 3, msgs
    return 0, msgs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--machine", required=True, help="target machine name from machines.json")
    ap.add_argument("--file", help="read the command from this file (default: standard input)")
    ap.add_argument("--probe", action="store_true", help="also check each absolute path exists there")
    a = ap.parse_args(argv)
    try:
        command = Path(a.file).read_text(encoding="utf-8") if a.file else sys.stdin.read()
    except OSError as exc:
        print(f"REFUSED: cannot read the command: {exc}")
        return 2
    code, msgs = check(command, a.machine, probe=a.probe)
    for kind, msg in msgs:
        print(msg if kind == "UNKNOWN" else f"REFUSED: {msg}")
    if code == 0:
        print(f"OK: fit to hand to Phill for {a.machine}")
    return code


if __name__ == "__main__":
    sys.exit(main())
