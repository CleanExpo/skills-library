#!/usr/bin/env python3
"""Storage guard for Claude Code worktrees and clones.

Rule: new checkouts live on the SSD. MacBook: the external SSD, never the internal
drive. Windows PC (09/12/2026): C: (Samsung SSD), never D: (a spinning HDD where
deleting one node_modules took up to 2 hours). NEXUS_SSD overrides the root.

- WorktreeCreate (Claude's own worktrees): this hook CREATES the git worktree
  under SSD_ROOT/claude-worktrees/<name> and prints its path, as the hook
  contract requires. SSD missing or too full -> exit 2 (creation fails).
- PreToolUse/Bash (and PowerShell on Windows): `git clone` / `git worktree add`
  is allowed only when every target path resolves under SSD_ROOT. Unparseable or
  off-SSD targets are held. Git Bash paths (/d/x) are read as drive paths (D:/x).

Previous version (blocked everything) saved under
~/session-handoffs/backups/storage-guard-*/.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

WIN = os.name == "nt"
SSD_ROOT = os.environ.get("NEXUS_SSD", "C:\\" if WIN else "/Volumes/MacBook SSD EXT")
WT_ROOT = os.path.join(SSD_ROOT, "claude-worktrees")
MIN_FREE_FRACTION = 0.10

GIT_CREATE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z0-9_./-]*/)?git\s+"
    r"(?:(?:-C|-c)\s+[^\s;&|]+\s+)*"
    r"(?:clone\b|worktree\s+add\b)",
    re.IGNORECASE,
)
SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")
# worktree add / clone options that take a separate value argument
VALUE_OPTS = {"-b", "-B", "--reason", "--orphan", "-o", "--origin", "--branch",
              "--depth", "--reference", "--reference-if-able", "--separate-git-dir",
              "--template", "-c", "--config", "--shallow-since", "--shallow-exclude",
              "-u", "--upload-pack", "--filter", "--bundle-uri", "-j", "--jobs",
              "--server-option"}


def hold(reason):
    sys.stderr.write(
        "STORAGE GUARD HOLD: " + reason + " New checkouts must live on the "
        "SSD: pass an explicit target under '" + WT_ROOT + os.sep + "'.\n"
    )
    return 2


def ssd_ok():
    if not os.path.ismount(SSD_ROOT):
        return "SSD " + SSD_ROOT + " is not mounted."
    du = shutil.disk_usage(SSD_ROOT)
    if du.total == 0 or du.free / du.total < MIN_FREE_FRACTION:
        return "SSD has under 10% free."
    return None


MSYS_DRIVE = re.compile(r"^/([A-Za-z])(?=/|$)")


def drive_path(path):
    """Git Bash spells D:/x as /d/x; Windows Python would read that as C:/d/x."""
    path = os.path.expanduser(path)
    return MSYS_DRIVE.sub(lambda m: m.group(1) + ":", path) if WIN else path


def on_ssd(path, cwd):
    target = os.path.normcase(os.path.realpath(os.path.join(drive_path(cwd), drive_path(path))))
    root = os.path.normcase(os.path.realpath(SSD_ROOT))
    return target.startswith(root if root.endswith(os.sep) else root + os.sep)


def positionals(tokens):
    out, skip = [], False
    for tok in tokens:
        if skip:
            skip = False
        elif tok == "--":
            continue
        elif tok.startswith("-"):
            skip = tok in VALUE_OPTS
        else:
            out.append(tok)
    return out


def segment_targets(seg):
    """Return the target path(s) a create segment writes to, or None if unknown."""
    if WIN:  # backslash is a path separator here, not an escape
        tokens = [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in "'\"" else t
                  for t in shlex.split(seg, posix=False)]
    else:
        tokens = shlex.split(seg)
    low = [t.lower() for t in tokens]
    if "clone" in low:
        rest = positionals(tokens[low.index("clone") + 1:])
        return [rest[1]] if len(rest) >= 2 else None  # implicit dir -> unknown cwd
    if "worktree" in low and "add" in low[low.index("worktree"):]:
        i = low.index("add", low.index("worktree"))
        rest = positionals(tokens[i + 1:])
        return [rest[0]] if rest else None
    return None


ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
GIT_FLAGS = {"--no-pager", "--no-optional-locks", "--no-replace-objects", "-p", "--bare"}
GIT_FLAGS_WITH_VALUE = {"-C", "-c"}
GIT_EQ_FLAGS = ("--git-dir=", "--work-tree=", "--namespace=")
MESSAGE_SHORT = re.compile(r"-[A-Za-z]*m")   # -m, -am, -sm: the next word is the message


def _read_words(command):
    """Split a command into shell segments of (start, end, value) words, honouring quotes.

    Returns None whenever the text holds anything this small reader does not judge: an unbalanced
    quote, a command or process substitution (`$(`, a backtick, `<(`, `>(`), a heredoc, `$'...'`,
    or a Windows backslash before a quote. The caller then reads the command exactly as before."""
    segments = [[]]
    i, n = 0, len(command)
    start, value = None, []

    def end_word(stop):
        nonlocal start, value
        if start is not None:
            segments[-1].append((start, stop, "".join(value)))
        start, value = None, []

    while i < n:
        ch = command[i]
        if ch == "'":
            j = command.find("'", i + 1)
            if j < 0:
                return None
            start = i if start is None else start
            value.append(command[i + 1:j])
            i = j + 1
            continue
        if ch == '"':
            start = i if start is None else start
            i += 1
            while i < n and command[i] != '"':
                c = command[i]
                if c == "`" or (c == "$" and command[i + 1:i + 2] == "("):
                    return None
                if c == "\\" and not WIN and i + 1 < n:
                    value.append(command[i + 1])
                    i += 2
                    continue
                if c == "\\" and WIN and command[i + 1:i + 2] == '"':
                    return None
                value.append(c)
                i += 1
            if i >= n:
                return None
            i += 1
            continue
        if ch == "`" or (ch == "$" and command[i + 1:i + 2] in ("(", "'")):
            return None
        if ch in "<>" and command[i + 1:i + 2] in ("(", "<"):
            return None
        if ch == "\\" and not WIN:
            if i + 1 >= n:
                return None
            start = i if start is None else start
            value.append(command[i + 1])
            i += 2
            continue
        if ch == "\\" and WIN and command[i + 1:i + 2] in ("'", '"'):
            return None
        if ch in " \t\r<>":
            end_word(i)
        elif ch in "&|;\n()":
            end_word(i)
            segments.append([])
        else:
            start = i if start is None else start
            value.append(ch)
        i += 1
    end_word(n)
    return segments


def commit_messages_removed(command):
    """The command with the message of each `git commit` / `git tag` blanked, or unchanged.

    A message is text, never a checkout, so `git commit -m 'explain git worktree add'` must not be
    read as one (UNI-3584). Only the value of -m / --message (also -am style clusters and
    --message=TEXT) in a segment whose command is git and whose subcommand is commit or tag is
    blanked. Everything else, `bash -c '...'`, a `-c alias.x=!...` value, any other flag, stays in
    the text the guard reads. Where the command cannot be read with confidence the original text is
    returned and the guard judges it as it always did."""
    segments = _read_words(command)
    if segments is None:
        return command
    spans = []
    for words in segments:
        vals = [w[2] for w in words]
        k = 0
        while k < len(vals) and ASSIGNMENT.match(vals[k]):
            k += 1
        if k >= len(vals):
            continue
        program = os.path.basename(vals[k].replace("\\", "/")).lower()
        if program not in ("git", "git.exe"):
            continue
        k += 1
        while k < len(vals):
            if vals[k] in GIT_FLAGS_WITH_VALUE:
                k += 2
            elif vals[k] in GIT_FLAGS or vals[k].startswith(GIT_EQ_FLAGS):
                k += 1
            else:
                break
        if k >= len(vals) or vals[k] not in ("commit", "tag"):
            continue
        for idx in range(k + 1, len(vals)):
            if vals[idx].startswith("--message="):
                spans.append((words[idx][0], words[idx][1], "--message=''"))
            elif (vals[idx] == "--message" or MESSAGE_SHORT.fullmatch(vals[idx])) and idx + 1 < len(vals):
                spans.append((words[idx + 1][0], words[idx + 1][1], "''"))
    for begin, stop, text in sorted(spans, reverse=True):
        command = command[:begin] + text + command[stop:]
    return command


def check_bash(command, cwd):
    command = commit_messages_removed(command)
    if not GIT_CREATE.search(command):
        return 0
    for seg in SEGMENT_SPLIT.split(command):
        if not GIT_CREATE.search(seg):
            continue
        try:
            targets = segment_targets(seg)
        except ValueError:
            targets = None
        if not targets:
            return hold("Cannot tell where this clone/worktree goes.")
        if not all(on_ssd(t, cwd) for t in targets):
            return hold("Clone/worktree target is not on the SSD (Mac: external SSD; PC: C:).")
    problem = ssd_ok()
    return hold(problem) if problem else 0


def check_tool(tool, command, cwd):
    """Bash everywhere; PowerShell only on Windows, where it can run git too."""
    if tool == "Bash" or (tool == "PowerShell" and WIN):
        return check_bash(command, cwd)
    return 0


def git(args, cwd):
    return subprocess.run(["git", "-C", cwd] + args, capture_output=True, text=True)


def create_worktree(event):
    problem = ssd_ok()
    if problem:
        return hold(problem)
    name = str(event.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name):
        return hold("Unsafe worktree name.")
    cwd = event.get("cwd") or os.getcwd()
    top = git(["rev-parse", "--show-toplevel"], cwd)
    if top.returncode != 0:
        return hold("Not inside a git repository.")
    repo = top.stdout.strip()
    path = os.path.join(WT_ROOT, name)
    if os.path.exists(path):
        return hold("Worktree path already exists: " + path)
    os.makedirs(WT_ROOT, exist_ok=True)
    branch = "worktree-" + name
    base = "origin/HEAD" if git(["rev-parse", "--verify", "-q", "origin/HEAD"], repo).returncode == 0 else "HEAD"
    if git(["rev-parse", "--verify", "-q", "refs/heads/" + branch], repo).returncode == 0:
        res = git(["worktree", "add", path, branch], repo)
    else:
        res = git(["worktree", "add", "-b", branch, path, base], repo)
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        return hold("git worktree add failed.")
    sys.stdout.write(path + "\n")
    return 0


def main():
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            return hold("Malformed hook event.")
    except (ValueError, OSError):
        return hold("Cannot read hook event.")
    kind = event.get("hook_event_name")
    if kind == "WorktreeCreate":
        return create_worktree(event)
    if kind == "PreToolUse":
        tool = event.get("tool_name")
        if tool not in ("Bash", "PowerShell"):
            return 0
        tool_input = event.get("tool_input")
        if not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
            return hold(str(tool) + " tool lacks a readable command.")
        return check_tool(tool, tool_input["command"], event.get("cwd") or os.getcwd())
    return 0


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib"))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == "__main__":
    raise SystemExit(run_logged("nexus_storage_guard", main))
