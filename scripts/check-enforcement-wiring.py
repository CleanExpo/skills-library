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

HOOK LAG (UNI-3641, 30/11/2026)
    The PC's ~/.claude was 482 commits behind main and nothing said so. This checker crashed there
    on a plugin that lists "modules", and checkout_problem() compares only with the main the
    machine last fetched. `hook_lag()` asks GitHub for main now and compares every file main keeps
    under hooks/, and every script settings.json runs from ~/.claude, byte for byte (CRLF is
    allowed against LF). It also reports one gate registered twice for one tool, and a script that
    main does not carry. CURRENT, LAG or UNKNOWN: no answer from GitHub, no settings and nothing
    to compare are UNKNOWN. It does not compare a hook outside ~/.claude, a plugin's hooks, or
    what a script imports from outside hooks/; it says how many commands it did not compare.

EXIT CODES: 0 = every registered command resolves, nothing has drifted and hook lag is CURRENT,
            1 = anything else.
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


def read_object(path: Path, odd: list) -> dict:
    """One settings.json or hooks.json. A file that cannot be read is in `odd`."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        odd.append(f"{path.name} cannot be read ({type(e).__name__})")
        return {}
    if not isinstance(data, dict):
        odd.append(f"{path.name} is not an object")
        return {}
    return data


def plugin_hooks(data: dict):
    if "hooks" in data:
        return data["hooks"]
    # a plugin file may hold the events at the top, beside plain words such as "description"
    return {k: v for k, v in data.items() if isinstance(v, (dict, list))}


def hook_items(blob, odd: list) -> tuple[list, int]:
    """([(event, matcher, hook)], modules skipped). Every reader of hook entries calls this.

    A plugin may list in-process code as {"modules": ["./register.ts"]} (UNI-3641). Those names
    are not hook commands, so they are counted and skipped: only a string, only in that list.
    Anything else that is not a hook entry goes in `odd`, because it may be a real one."""
    items, modules = [], 0
    if not isinstance(blob, dict):
        odd.append("hooks is not an object")
        return items, modules
    for event, entries in blob.items():
        if not isinstance(entries, list):
            odd.append(f"{event} is not a list")
            continue
        for entry in entries:
            if event == "modules" and isinstance(entry, str):
                modules += 1
                continue
            found = entry.get("hooks") if isinstance(entry, dict) else None
            matcher = entry.get("matcher") if isinstance(entry, dict) else None
            if not isinstance(found, list) or not isinstance(matcher, (str, type(None))):
                odd.append(f"{event} holds something that is not a hook entry")
                continue
            for h in found:
                args = (h.get("args") or []) if isinstance(h, dict) else None
                command = h.get("command", "") if isinstance(h, dict) else None
                runs = isinstance(h, dict) and h.get("type", "command") == "command"
                if (isinstance(args, list) and all(isinstance(a, str) for a in args)
                        and isinstance(command, str) and (command.strip() or not runs)):
                    items.append((event, matcher, h))
                else:
                    odd.append(f"{event} holds a hook that cannot be read")
    return items, modules


def check_hooks(blob: dict, source: str, plugin_root: Path | None,
                problems: list, checked: list, odd: list | None = None) -> int:
    """Resolve every command. Returns how many plugin modules were skipped."""
    items, modules = hook_items(blob, [] if odd is None else odd)
    for event, _, h in items:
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
    return modules


AUTOGIT = re.compile(r"""(?:^|[\s;&|({/"'`])autogit(?=$|[\s;&|)}"'`])""")  # autogit run as a program, quoted or not; not a word in a name


def autogit_problems(hooks: dict) -> list[str]:
    """autogit auto-commits and pushes from every session (disarmed under RA-7038)."""
    found = [f"{event}: {h.get('command', '')[:80]}"
             for event, _, h in hook_items(hooks, [])[0]
             if AUTOGIT.search(" ".join([str(h.get("command", "")), *map(str, h.get("args", []) or [])]))]
    return [f"DRIFT autogit hook registered — {f}" for f in found]


def checkout_problem(repo: Path, git=None) -> str:
    """~/.claude must be on main and not behind the origin/main it last fetched.

    Only a folder with no .git at all is "not a checkout here". A git that failed or gave no
    answer is not a clean checkout (UNI-3686): it is DRIFT that says the check could not look.
    git is _git's shape, (cwd, *args) -> bytes or NotKnown; the self-test plants its own.
    """
    git = git or _git
    try:
        os.stat(repo / ".git")
    except (FileNotFoundError, NotADirectoryError):
        return ""  # not a git checkout here: nothing to compare
    except OSError as e:
        return f"DRIFT cannot tell whether {repo} is a git checkout ({type(e).__name__})"
    try:
        branch = os.fsdecode(git(repo, "branch", "--show-current")).strip()
        if not branch:
            return f"DRIFT {repo} has a detached HEAD, not main"
        if branch != "main":
            return f"DRIFT {repo} is on branch {branch}, not main"
        behind = os.fsdecode(git(repo, "rev-list", "--count", "HEAD..origin/main")).strip()
    except NotKnown as e:  # its text never carries git's own output
        return f"DRIFT cannot tell whether {repo} is on a current main: {e}"
    if not re.fullmatch(r"[0-9]+", behind):
        return f"DRIFT cannot tell how far {repo} is behind origin/main: git gave no count"
    return f"DRIFT {repo} is {int(behind)} commit(s) behind origin/main" if int(behind) else ""


def drift_problems(hooks: dict) -> list[str]:
    checkout = checkout_problem(CLAUDE)
    return autogit_problems(hooks) + ([checkout] if checkout else [])


# ---- hook lag (UNI-3641) ------------------------------------------------------------------------

LIBRARY = re.compile(r"[/:]CleanExpo/skills-library(\.git)?/?$", re.I)
EVERY_TOOL = (None, "", "*")
_EXT = r"\.(?:pyw?|sh|bash|zsh|mjs|cjs|js|ts|ps1|cmd|bat)(?![\w.])"


class NotKnown(Exception):
    """The check could not look. Its text is printed, so it never carries git's own output:
    an origin address can hold a token."""


class GitFailed(NotKnown):
    """git ran and answered no. A git that gave no answer is a plain NotKnown."""


GIT_PATIENCE = 1  # multiplies every git time limit; only the test suite raises it (UNI-3669)


def _git(cwd: Path, *args: str, timeout: int = 10) -> bytes:
    """git's answer, or NotKnown. Output goes to a file: on Windows a killed git leaves a child
    that holds a pipe open, and a timeout that waits for that pipe never ends."""
    import tempfile
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=10")
    limit = timeout * GIT_PATIENCE
    with tempfile.TemporaryFile() as out:
        try:
            rc = subprocess.run(["git", *args], cwd=str(cwd), env=env, timeout=limit, stdout=out,
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        except subprocess.TimeoutExpired:
            raise NotKnown(f"git {args[0]} gave no answer in {limit}s (TimeoutExpired)") from None
        except (OSError, subprocess.SubprocessError) as e:
            raise NotKnown(f"git {args[0]} gave no answer ({type(e).__name__})") from None
        if rc:
            raise GitFailed(f"git {args[0]} failed (exit {rc})")
        out.seek(0)
        return out.read()


def main_files(claude: Path) -> tuple[str, dict[str, str]]:
    """(sha, {path: blob id}) of main as GitHub has it now.

    This folder's own copy of main cannot answer: a machine that stopped fetching looks current to
    itself. So the sha comes from ls-remote, and that commit is fetched without file contents into
    a temporary repository. Nothing is written into the folder being checked.
    """
    import tempfile
    try:
        up = _git(claude, "rev-parse", "--show-cdup")
    except GitFailed as e:
        raise NotKnown(f"{claude} is not a git checkout: {e}") from None
    except NotKnown as e:
        raise NotKnown(f"cannot tell whether {claude} is a git checkout: {e}") from None
    if up.strip():
        raise NotKnown(f"{claude} is not a git checkout of its own")
    url = os.fsdecode(_git(claude, "remote", "get-url", "origin")).strip()
    if not LIBRARY.search(url):
        raise NotKnown(f"origin of {claude} is not CleanExpo/skills-library")
    tmp = tempfile.mkdtemp(prefix="hook-lag-")
    try:
        repo = Path(tmp)
        _git(repo, "init", "-q", "--bare", "--template=", ".")
        answer = _git(repo, "ls-remote", url, "refs/heads/main", timeout=25).decode()
        named = re.search(r"^([0-9a-f]{40})\trefs/heads/main$", answer, re.M)
        if not named:  # ls-remote also answers with refs that only END in this name
            raise NotKnown("GitHub named no main branch")
        sha = named[1]
        _git(repo, "fetch", "-q", "--depth=1", "--filter=blob:none", url, sha, timeout=35)
        rows = _git(repo, "ls-tree", "-r", "-z", sha).split(b"\0")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    files = {}
    for row in filter(None, rows):
        meta, path = row.split(b"\t", 1)
        if meta.split()[1] == b"blob":
            files[os.fsdecode(path)] = meta.split()[2].decode()
    return sha, files


def same_bytes(path: Path, blob: str) -> bool:
    """Is this file main's blob, byte for byte? A CRLF checkout of an LF file is the same file."""
    import hashlib
    data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    return blob in [hashlib.sha1(b"blob %d\0" % len(d) + d).hexdigest()
                    for d in (data, data.replace(b"\r\n", b"\n"))]


_PLAIN = r"[^$%`*?\[\]{}<>|;&\"'\n]"        # what a shell takes as it stands, so this reads the same file


def under(path: Path, claude: Path) -> str | None:
    """The path inside .claude that this names, None when it is elsewhere. Folders are compared
    as files, not as text: a link, another case and a short Windows name reach the same place."""
    exact = [] if ".." in path.parts else [path]
    for p in (*exact, Path(os.path.realpath(path))):
        for parent in (p, *p.parents):
            try:
                if os.path.samefile(parent, claude):
                    return p.relative_to(parent).as_posix()
            except OSError:
                continue
    return None


def _named(text: str, claude: Path) -> Path | None:
    """The file or folder a piece of a command names in full, None when that cannot be said."""
    if text[:1] == "\0":
        path = claude / text[1:]
    elif text[:1] == "\2":
        path = Path(str(claude.parent) + text[1:])
    elif ON_WINDOWS and re.match("/[A-Za-z]/", text):
        path = Path(text[1] + ":" + text[2:])
    elif ON_WINDOWS and text[:1] == "/":
        path = _git_bash_path(text)
    else:
        path = Path(text) if re.match("/|[A-Za-z]:/", text) else None
    return path if path and os.path.exists(path) else None


def _judge(piece: str, claude: Path) -> str | None:
    """The path under .claude that a piece of a command names, "" when the piece is proved to name
    none, None when it is not proved. An unknown spelling is therefore never taken for elsewhere."""
    if piece[:1] == "\1" or piece == "/dev/null":
        return ""
    if re.match(r"[\w+.-]+://|[\w.-]+@[\w.-]+:", piece):       # an address
        return ""
    path = _named(piece, claude)
    if path is None:
        if re.search(r"[\0\2/$%`]|^[.~]|" + _EXT, piece):
            return None
        found = shutil.which(piece) if re.fullmatch(r"\w[\w.+-]*", piece) else None
        return (under(Path(found), claude) or "") if found else ""
    inside = under(path, claude)
    if inside is None:
        return ""
    return inside if path.is_file() else None


def settings_scripts(items: list, claude: Path) -> tuple[list[tuple[str, str | None, str]], int, dict]:
    """([(event, matcher, path under .claude)], how many commands run something else,
    {event: how many commands could not be judged}).

    A path is listed once for each time the command runs it. A test that only looks whether the
    file is there, such as `[ -f x ] &&`, is not a run."""
    home = str(claude.parent).replace("\\", "/").rstrip("/")
    names = [home, "~", "$HOME", "${HOME}", "%USERPROFILE%", "$env:USERPROFILE", "${env:USERPROFILE}"]
    if home[1:2] == ":":
        names.append(f"/{home[0]}{home[2:]}")       # how Git Bash spells C:/Users/...
    at_home = r"(?<![\w/.~-])(?:" + "|".join(map(re.escape, names)) + ")"
    ours = re.compile(at_home + r"[\"']?/+\.claude[\"']?/+", re.I if ON_WINDOWS else 0)
    ours_home = re.compile(at_home + r"(?=[\"']?(?:[/\s;&|()<>:]|$))", re.I if ON_WINDOWS else 0)

    def mark(text: str) -> str:
        return ours_home.sub("\2", ours.sub("\0", text.replace("\\", "/")))

    found, other, unproved = [], 0, {}
    for event, matcher, h in items:
        command = h.get("command", "")
        # one existing file is one program, even with spaces (as in check_hooks)
        words = [mark(command)] if Path(command).is_file() else split_command(mark(command))
        words += [mark(a) for a in h.get("args") or []]
        words = [re.sub("(?<!\\S)(-[efrsx]) +\0", "\\1 \1", w) for w in words]
        words = [w.replace("\0", "\1", 1) if i and w.startswith("\0") and re.fullmatch("-[efrsx]", words[i - 1])
                 else w for i, w in enumerate(words)]
        paths, elsewhere, sure = [], False, True
        for w in words:
            def take(m) -> str:
                p = m[1]
                if " " in p or ".." in p:
                    return m[0]                     # perhaps two words, perhaps elsewhere: judged below
                if m[0][0] == "\0":
                    paths.append(Path(p).as_posix())
                return " "
            rest = re.sub(f"[\0\1]({_PLAIN}+?{_EXT})", take, w).strip()
            pieces = [rest] if _named(rest, claude) else re.split(r"[\s;&|<>()\"'=,]+", rest)
            for piece in filter(None, pieces):
                inside = _judge(piece, claude)
                if inside:
                    paths.append(inside)
                sure = sure and inside is not None
                elsewhere = elsewhere or not inside and bool(re.search(_EXT, piece))
        found += [(event, matcher, p) for p in paths]
        other += not paths or elsewhere
        if not sure:
            unproved[event] = unproved.get(event, 0) + 1
    return found, other, unproved


def local_files(claude: Path, odd: list) -> set[str]:
    """Every file under this folder's hooks/, whether or not anything runs it, except the kinds
    that nothing runs: a cache, a log, a state file, notes and a kept copy."""
    def unlisted(e):            # os.walk says nothing about a folder it cannot list
        if not isinstance(e, FileNotFoundError):    # its files are already "missing here"
            odd.append("cannot list " + Path(e.filename).relative_to(claude).as_posix())

    found = set()
    for folder, dirs, names in os.walk(claude / "hooks", onerror=unlisted):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".pytest_cache")]
        for d in dirs:          # os.walk does not go into a linked folder
            if Path(folder, d).resolve() != Path(folder).resolve() / d:
                odd.append("linked folder " + Path(folder, d).relative_to(claude).as_posix())
        found.update(Path(folder, n).relative_to(claude).as_posix() for n in names
                     if not re.search(r"\.(?:log|jsonl?|md|txt|pyc|bak(?:-[\w-]+)?)$|^\.gitignore$", n))
    return found


def matchers_meet(a: str | None, b: str | None) -> bool | None:
    """Can one tool call match both? None when both are patterns and this cannot tell."""
    if a in EVERY_TOOL or b in EVERY_TOOL or a == b:
        return True
    lists = [None if re.search(r"[^\w ,|-]", m) else {t for t in re.split(r"[ ,|]+", m) if t}
             for m in (a, b)]
    if all(x is not None for x in lists):
        return bool(lists[0] & lists[1])
    if lists[0] is None and lists[1] is None:
        return None
    pattern, tools = (b, lists[0]) if lists[1] is None else (a, lists[1])
    try:
        return any(re.search(pattern, t) for t in tools)
    except re.error:
        return None


def _hook_lag(claude: Path) -> tuple[str, list[str], list[str]]:
    odd: list[str] = []
    items, _ = hook_items(read_object(claude / "settings.json", odd).get("hooks", {}), odd)
    scripts, other, unproved = settings_scripts(items, claude)
    sha, files = main_files(claude)
    hooks = {p for p in files if p.startswith("hooks/")}
    run = {p for _, _, p in scripts}
    if not hooks or not run:
        raise NotKnown("nothing to compare: main keeps no hooks/ file, or settings.json runs no "
                       f"script in {claude}")
    findings = []
    compared = sorted(hooks | (run & set(files)))
    for p in compared:
        path = claude / p
        try:
            if not same_bytes(path, files[p]):
                findings.append(f"differs from main: {p}")
        except FileNotFoundError:
            findings.append(f"missing here: {p}")
        except OSError as e:
            odd.append(f"cannot read {p} ({type(e).__name__})")
    findings += [f"main has no copy: {p} (settings.json runs it)" for p in sorted(run - set(files))]
    findings += [f"main has no copy: {p}" for p in sorted(local_files(claude, odd) - set(files) - run)]
    odd += [f"cannot tell whether {n} {event} command(s) run a script in this folder"
            for event, n in unproved.items()]
    twice = {}
    for i, (event, m, p) in enumerate(scripts):
        for event2, m2, p2 in scripts[:i]:
            meet = matchers_meet(m, m2) if (event, p) == (event2, p2) else False
            if meet:
                twice[f"runs twice under {event}[{m or '*'}]: {p}"] = True
            elif meet is None:
                odd.append(f"cannot tell whether {event}[{m}] and [{m2}] run one gate twice: {p}")
    findings += twice
    notes = [f"main {sha[:8]}, {len(compared)} files compared"]
    if other:
        notes.append(f"not compared: {other} hook command(s) that run something outside {claude}")
    return ("LAG" if findings else "UNKNOWN" if odd else "CURRENT"), findings, notes + odd


def hook_lag(claude: Path | None = None) -> tuple[str, list[str], list[str]]:
    """(CURRENT | LAG | UNKNOWN, findings, notes). CURRENT is said only when GitHub answered now,
    every file was read and every one is main's. Anything that could not look is UNKNOWN."""
    try:
        return _hook_lag(claude or CLAUDE)
    except NotKnown as e:
        return "UNKNOWN", [], [str(e)]
    except Exception as e:      # a check that broke did not look
        return "UNKNOWN", [], [f"the check broke: {type(e).__name__}"]


def lag_lines(claude: Path | None = None) -> tuple[list[str], list[str]]:
    """(drift lines, note lines). LAG and UNKNOWN are both drift: fleet.py prints DRIFT lines."""
    state, findings, notes = hook_lag(claude)
    said = f"hook lag {state}: {'; '.join(notes)}"
    if state == "CURRENT":
        return [], [said]
    return [f"DRIFT {said}", *(f"DRIFT hook lag: {f}" for f in findings)], []


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):  # a path this console cannot print is not a crash
        sys.stdout.reconfigure(errors="backslashreplace")
    problems: list[str] = []
    checked: list = []
    notes: list[str] = []

    settings = CLAUDE / "settings.json"
    if not settings.exists():
        print("resolved 0/0 registered hook commands")  # fleet.py: the check did run
        print(f"FAIL: {settings} does not exist — this machine registers no hooks at "
              f"all, which is the 'looks installed, nothing fires' state.")
        for line in lag_lines()[0]:
            print("  " + line)
        return 1

    odd: list[str] = []
    data = read_object(settings, odd)
    hooks, enabled = data.get("hooks", {}), data.get("enabledPlugins") or {}
    if not isinstance(enabled, dict):
        odd.append("enabledPlugins is not an object, so no plugin was checked")
        enabled = {}
    check_hooks(hooks, "settings.json", None, problems, checked, odd)
    unread = [f"DRIFT unreadable hook entry in settings.json: {o}" for o in odd]
    cache = CLAUDE / "plugins" / "cache"
    if cache.is_dir():
        for hooks_json in sorted(cache.glob("*/*/*/hooks/hooks.json")):
            root = hooks_json.parent.parent
            # cache/<owner>/<plugin>/<version>/ -> key is "<plugin>@<owner>"
            key = f"{root.parent.name}@{root.parent.parent.name}"
            if enabled.get(key) is False or key not in enabled:
                notes.append(f"skipped {key} (not enabled; its hooks are not registered)")
                continue
            odd = []
            modules = check_hooks(plugin_hooks(read_object(hooks_json, odd)), f"plugin {key}",
                                  root, problems, checked, odd)
            if modules:
                notes.append(f"plugin {key}: {modules} module(s) skipped "
                             "(in-process code, not hook commands)")
            unread += [f"DRIFT unreadable hook entry in plugin {key}: {o}" for o in odd]

    lag, said = lag_lines()
    drift = unread + drift_problems(hooks) + lag
    notes += said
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
    import tempfile
    failures = []

    def fake_git(branch, behind="0"):
        """_git's shape. An answer that is an exception is raised, as _git raises it."""
        def run(cwd, *args, **_):
            answer = branch if "--show-current" in args else behind
            if isinstance(answer, Exception):
                raise answer
            return answer.encode() + b"\n"
        return run

    failed = GitFailed("git branch failed (exit 128)")
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as bare:
        td = Path(td)
        (td / ".git").mkdir()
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
            ("no git checkout here is not drift",
             bool(checkout_problem(Path(bare), fake_git(failed))), False),
            ("a detached HEAD is drift", bool(checkout_problem(td, fake_git(""))), True),
            ("a git that fails on the branch is drift, not clean",
             bool(checkout_problem(td, fake_git(failed))), True),
            ("a git that fails on the count is drift, not clean",
             bool(checkout_problem(td, fake_git("main", failed))), True),
            ("a git that gives no answer is drift, not clean",
             bool(checkout_problem(td, fake_git(NotKnown("git branch gave no answer")))), True),
            ("a count that is not a number is drift",
             bool(checkout_problem(td, fake_git("main", "x"))), True),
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
