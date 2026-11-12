#!/usr/bin/env python3
"""Check a command before it is handed to Phill to run on a named machine (UNI-3365).

    python3 check_handover_cmd.py --machine mini --file cmd.txt [--probe]

Why: commands handed to Phill failed repeatedly because they used `~` paths and never said which
machine they were for. He runs them on the Mac Mini (user phill-mac) while the folders live on the
MacBook (user phillmcgurk).

DESIGN (UNI-3365 reviews 1 and 2, one kind of fault three times: a check that trusts text shape).
The checker does not list what to refuse. It accepts ONE grammar and refuses everything else:

    GUARD && STEP (&& STEP)*          on ONE line

  GUARD  the exact text  [ "$(hostname -s)" = <Host> ] &&  for the named machine, at the start.
  STEP   words after shlex. The first word must be in _allowed_programs (machines.json): no shell,
         interpreter or launcher is there. No word may be -c -e -x --eval --exec, and python3 or
         node must take a script path, not a flag. Every path is absolute, has no .. part, sits
         under this machine's home when it is under /Users, and no word holds ~ or $HOME.
  TEXT   outside the guard only letters, digits, space and  _ . / - = : , + @ % ' " ~  and && are
         allowed. Newline, tab, ; # < > | ` $ ( ) \\ & { } * ? ! are all refused, so nothing can
         start a second command, redirect, expand or hide one.

A shape the grammar does not decide is refused. With --probe each absolute path must exist on the
machine. Nothing in the command is run; --probe only runs `test -e <path>` here, or over
`ssh <alias>` for another machine.

Exit codes: 0 fine, 1 refused, 2 usage error (unknown machine, nothing to read), 3 UNKNOWN:
--probe could not reach the machine, so existence was not checked. 3 is never a pass.

Machines and the program list come from machines.json beside this folder: the one table.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import re
import shlex
import socket
import subprocess
import sys
from pathlib import Path

TABLE = Path(__file__).resolve().parent.parent / "machines.json"
USERS_PATH = re.compile(r"^/Users/([^/]+)(?:/|$)")
SKIP_PROBE = ("/dev/",)
ALLOWED_TEXT = re.compile(r"^[A-Za-z0-9 _./=:,+@%'\"~-]*$")
FLAG_REFUSED = {"-c", "-e", "-x", "--eval", "--exec"}
PLAIN = re.compile(r"^[A-Za-z0-9._@:][A-Za-z0-9._@:/-]*$")
OPTION = re.compile(r"^--?[A-Za-z0-9][A-Za-z0-9-]*(=[A-Za-z0-9._@:/-]*)?$")
DASHDASH_MODES = ("C-and-dashdash", "dashdash", "all")
FLAG_PREFIXES = ("--eval", "--exec", "--config", "--upload-pack", "--receive-pack")
SCRIPT_RUNNERS = {"python3", "node"}


def load_table() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def machines() -> dict:
    return {k: v for k, v in load_table().items() if not k.startswith("_")}


def allowed_commands() -> dict:
    return dict(load_table().get("_allowed_commands", {}))


def allowed_programs() -> list:
    return list(allowed_commands())


def guard_prefix(host: str) -> str:
    return f'[ "$(hostname -s)" = {host} ] && '


class Ctx:
    def __init__(self, command, name, machine, guarded, rest, segments, probe, this_host, ssh_cmd):
        self.command, self.name, self.machine = command, name, machine
        self.guarded, self.rest, self.segments = guarded, rest, segments
        self.probe, self.this_host, self.ssh_cmd = probe, this_host, ssh_cmd
        self.tokens = [t for seg in segments for t in seg]

    def roles(self):
        """(path words, other words) by POSITION, as machines.json _path_positions says per program.
        Never by what a word looks like: origin/main holds a / and is a git ref, not a path."""
        paths, other = [], []
        modes = load_table().get("_path_positions", {})
        for seg in self.segments:
            mode = modes.get(seg[0]) if seg else None
            i, after_dd = 1, False
            if mode == "first" and len(seg) > 1:
                paths.append(seg[1])
                i = 2
            while i < len(seg):
                w = seg[i]
                if after_dd and mode in DASHDASH_MODES:
                    paths.append(w)
                elif w == "--":
                    after_dd = True
                elif mode == "C-and-dashdash" and w == "-C" and i + 1 < len(seg):
                    paths.append(seg[i + 1])
                    i += 1
                elif mode == "all" and not w.startswith("-"):
                    paths.append(w)
                else:
                    other.append(w)
                i += 1
        return paths, other

    def paths(self):
        return [p for p in self.roles()[0] if p.startswith("/") and len(p) > 1 and not p.startswith(SKIP_PROBE)]


def rule_chars(ctx):
    text = ctx.rest.replace("&&", " ")
    if ALLOWED_TEXT.match(text):
        return []
    odd = sorted({c for c in text if not ALLOWED_TEXT.match(c)})
    shown = " ".join(repr(c) for c in odd)
    return [("REFUSED", f"the command holds characters that can start a second command, redirect or expand "
                        f"({shown}). One line, plain words, steps joined only by &&.")]


def rule_host_guard(ctx):
    host = ctx.machine["hostname"]
    if not ctx.guarded:
        return [("REFUSED", f"the command must START with this exact host guard: {guard_prefix(host)}... "
                            f"so it stops on the wrong machine ({ctx.name} is {host}).")]
    out = []
    if not ctx.rest.strip():
        out.append(("REFUSED", "the host guard guards nothing: add a step after &&"))
    if any("hostname" in t for t in ctx.tokens):
        out.append(("REFUSED", "the word hostname appears after the guard; there is exactly one guard, first"))
    return out


def rule_tilde(ctx):
    bad = [t for t in ctx.tokens if "~" in t or "$HOME" in t or "${HOME}" in t]
    return [("REFUSED", f"'{t}' holds ~ or $HOME, which is a different folder on each machine. "
                        f"Write the full path, for example {ctx.machine['home']}/...") for t in bad]


def rule_home_prefix(ctx):
    out = []
    for p in ctx.roles()[0]:
        if not p.startswith("/") and "~" not in p:
            out.append(("REFUSED", f"'{p}' is a relative path. Write the full absolute path from /."))
    for p in ctx.paths():
        if ".." in p.split("/"):
            out.append(("REFUSED", f"{p} contains '..'; write the real absolute path."))
            continue
        m = USERS_PATH.match(posixpath.normpath(p))
        if m and m.group(1) != ctx.machine["user"]:
            out.append(("REFUSED", f"{p} is under /Users/{m.group(1)}, but {ctx.name}'s user is "
                                   f"{ctx.machine['user']}. Use {ctx.machine['home']}/..."))
    return out


def rule_programs(ctx):
    allowed = allowed_programs()
    out = []
    for seg in ctx.segments:
        if not seg:
            out.append(("REFUSED", "an empty step between && joins"))
        elif seg[0] not in allowed:
            out.append(("REFUSED", f"'{seg[0]}' is not an allowed first word. Allowed: {', '.join(allowed)}. "
                                   "Run scripts through python3 or node with a script path; no shell or launcher."))
    return out


def rule_words(ctx):
    """Every word outside a path position must be an option or a plain token (ref, name, number)."""
    out = []
    for w in ctx.roles()[1]:
        if OPTION.match(w) or (PLAIN.match(w) and ".." not in w.split("/")):
            continue
        out.append(("REFUSED", f"'{w}' is not a plain word. Outside a path position use only letters, "
                               "digits and . _ - / @ : with no .. part; a path goes after -C or after --."))
    return out


def _after_globals(seg):
    """(index of the subcommand word, problem or None). git takes only -C <absolute path> first."""
    i = 1
    while i < len(seg) and seg[i] == "-C":
        if i + 1 >= len(seg) or not seg[i + 1].startswith("/"):
            return i, "-C needs an absolute path after it"
        i += 2
    if i < len(seg) and seg[i].startswith("-"):
        return i, f"'{seg[i]}' is not allowed before the subcommand; only -C <absolute path>"
    return i, None


def rule_subcommands(ctx):
    table, out = allowed_commands(), []
    for seg in ctx.segments:
        if not seg or seg[0] not in table:
            continue
        prog, rule = seg[0], table[seg[0]]
        if not isinstance(rule, dict):
            continue
        i, problem = _after_globals(seg) if prog == "git" else (1, None)
        if problem:
            out.append(("REFUSED", f"{prog}: {problem}"))
            continue
        sub = seg[i] if i < len(seg) else None
        if sub not in rule:
            out.append(("REFUSED", f"'{(prog + ' ' + (sub or '')).strip()}' is not an allowed subcommand. "
                                   f"Allowed: {', '.join(rule)}."))
            continue
        need = rule[sub]
        if need is not None:
            third = seg[i + 1] if i + 1 < len(seg) else None
            if third not in need:
                out.append(("REFUSED", f"'{prog} {sub} {third or ''}' is not allowed. "
                                       f"After {prog} {sub} only: {', '.join(need)}."))
    return out


def rule_flags(ctx):
    out = []
    for seg in ctx.segments:
        for w in seg[1:]:
            code_flag = w in FLAG_REFUSED and not (seg[0] == "test" and w == "-e")
            if code_flag or w.startswith(FLAG_PREFIXES) or w.startswith("!"):
                out.append(("REFUSED", f"'{w}' can run code or reach another program; put the code in a "
                                       "script file and use no such option"))
        if seg and seg[0] in SCRIPT_RUNNERS and (len(seg) < 2 or seg[1].startswith("-")):
            out.append(("REFUSED", f"{seg[0]} must be given a script path as its first argument, no flags"))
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


RULES = (("chars", rule_chars), ("host_guard", rule_host_guard), ("tilde", rule_tilde),
         ("home_prefix", rule_home_prefix), ("programs", rule_programs),
         ("subcommands", rule_subcommands), ("words", rule_words), ("flags", rule_flags),
         ("exists", rule_exists))


def parse(command, host):
    """(guarded, rest, segments). Raises ValueError when a step cannot be read as plain words."""
    prefix = guard_prefix(host)
    guarded = command.startswith(prefix)
    rest = command[len(prefix):] if guarded else command
    segments = [shlex.split(seg) for seg in rest.split("&&")] if rest.strip() else []
    return guarded, rest, segments


def check(command, machine, probe=False, this_host=None, ssh_cmd=None):
    """Returns (exit code, [(kind, message)])."""
    table = machines()
    if machine not in table:
        return 2, [("REFUSED", f"unknown machine '{machine}'. Known: {', '.join(sorted(table))}")]
    if not command.strip():
        return 1, [("REFUSED", "the command is empty")]
    try:
        guarded, rest, segments = parse(command, table[machine]["hostname"])
    except ValueError as exc:
        return 1, [("REFUSED", f"cannot read the command ({exc}); fix the quoting before handing it over")]
    here = this_host or socket.gethostname().split(".")[0]
    ctx = Ctx(command, machine, table[machine], guarded, rest, segments, probe, here, ssh_cmd)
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
    if command.endswith("\n"):
        command = command[:-1]  # the one newline a file or pipe ends with; any other is refused
    code, msgs = check(command, a.machine, probe=a.probe)
    for kind, msg in msgs:
        print(msg if kind == "UNKNOWN" else f"REFUSED: {msg}")
    if code == 0:
        print(f"OK: fit to hand to Phill for {a.machine}")
    return code


if __name__ == "__main__":
    sys.exit(main())
