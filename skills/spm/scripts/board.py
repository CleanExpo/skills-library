#!/usr/bin/env python3
"""Skills Library Board: the three standing checks /spm runs first.

  1. home   - the work happens in the clean canonical home (Mini external SSD clone),
              main matches origin/main, and no stale worktrees are piling up.
  2. fresh  - installed Claude Code, Codex and Cursor match the latest each vendor ships,
              with the newest Claude Code changelog entry.
  3. md     - the library's Markdown carries nothing that stalls an agent: machine-absolute
              paths, dangling references or symlinks, commands the gates refuse, retired
              model IDs, broken frontmatter.

Usage:
  board.py probe [--limit N]  one JSON line for preflight.py:
                     {"line", "new", "more_new", "new_unproven", "known", "known_unproven"}.
                     Offline, <0.1s. Prints first, then records what it printed.
                     Starts the detached refresh when the cache is missing, malformed,
                     older than 24h, or a partial reading's retry time has passed.
  board.py refresh   network + file scan; writes the cache. Holds an flock, so only one
                     refresh ever runs; a second one exits at once.
  board.py summary   human-readable lines from the cache (offline).
  board.py report    the full cached findings, every case with file:line.

New versus known (founder rule, 22/10/2026): the founder sees each finding once. Every case
has a stable key (Markdown: class + file + hash of the line text, so it survives edits
elsewhere in the file). `probe` returns only cases not shown before, at most N groups, and
records exactly those as shown. A remembered case is forgotten only when its own section
was read cleanly and the case is gone; an unread section keeps its memory, so a network
blip never makes an old finding look new. A case that clears and later returns is new.

Never edits, deletes, installs or updates anything. A reading that could not be taken is
reported as unproven, never as clean or current.
Env: SPM_BOARD_HOME (canonical clone), SPM_BOARD_CACHE (cache file), SPM_BOARD_LIBRARY
(tree the md audit scans), SPM_BOARD_OFFLINE=1 (refresh skips network and fetch),
SPM_BOARD_NO_SPAWN=1 (probe never starts a refresh; tests), SPM_BOARD_GATE_REF (the reviewed
gate revision the md detector must match; default origin/main).
"""
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: no flock; a refresh then runs unlocked
    fcntl = None

SCHEMA = "spm-board/3"
HOME = Path.home()
SSD = Path("/Volumes/Mini Mini 2T Storage")
CANON = Path(os.environ.get("SPM_BOARD_HOME", SSD / "code/skills-library"))
# Founder rule: on the Mini every write goes to the external SSD, never the internal disk.
# The location is pinned per machine (not per mount), so the shown-list never switches.
ON_MINI = "mac-mini" in socket.gethostname().lower()
_DEFAULT_STATE = SSD / "hot/state/spm" if ON_MINI else HOME / ".local/state/spm"
CACHE = Path(os.environ.get("SPM_BOARD_CACHE", _DEFAULT_STATE / "board.json"))
SEEN = CACHE.with_name(CACHE.stem + "-seen.json")
SEEN_LOCK = CACHE.with_name(CACHE.stem + "-seen.lock")
LOCK = CACHE.with_name(CACHE.stem + ".lock")
# On the Mini the state lives on the SSD; with the SSD unplugged there is nowhere to write.
SSD_MISSING = ON_MINI and "SPM_BOARD_CACHE" not in os.environ and not SSD.is_dir()
LIBRARY = Path(os.environ.get("SPM_BOARD_LIBRARY", HOME / ".claude"))
OFFLINE = os.environ.get("SPM_BOARD_OFFLINE") == "1"
MAX_AGE_H = 24
RETRY_H = 1  # a reading with a transient gap is retried after this, not trusted for a day
REFRESH_DEADLINE_S = 240  # a whole refresh, network included; past it nothing is written
STUCK_S = 600  # a refresh holding the lock longer than this is reported as stuck
GATE_REF = os.environ.get("SPM_BOARD_GATE_REF", "origin/main")  # the reviewed gate the detector must match
UA = {"User-Agent": "spm-board/3"}
NOT_HERE = "home: canonical clone not on this host"  # structural, not transient: no hourly retry


def sh(argv, cwd=None, timeout=5):
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, type(e).__name__


def fetch(url, timeout=8, limit=400_000):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(limit).decode("utf-8", "replace")


# ---------- 1. home ----------

def bucket(n):
    n = int(n)
    return next(f">={b}" for b in (200, 50, 10, 1) if n >= b) if n > 0 else "0"


def check_home():
    """Clean-home facts. Reads only; the fetch updates remote-tracking refs and nothing else.
    read: which scopes gave a full reading (home-canon, home-wt)."""
    out = {"canonical": str(CANON), "present": CANON.is_dir(), "problems": [], "unproven": [], "read": []}
    if not out["present"]:
        out["unproven"].append(NOT_HERE)
    else:
        fetched = False
        if OFFLINE:
            out["unproven"].append("home: origin not fetched")
        else:
            rc, _ = sh(["git", "-C", str(CANON), "fetch", "-q", "origin"], timeout=30)
            fetched = rc == 0
            if not fetched:
                out["unproven"].append("home: origin fetch failed")
        rc, dirty = sh(["git", "-C", str(CANON), "status", "--porcelain", "--untracked-files=no"], timeout=15)
        rc2, ab = sh(["git", "-C", str(CANON), "rev-list", "--left-right", "--count", "main...origin/main"])
        if rc != 0 or rc2 != 0:
            out["unproven"].append("home: canonical clone unreadable")
        else:
            a, b = (ab.split() + ["?", "?"])[:2]
            out["dirty"] = len(dirty.splitlines()) if dirty else 0
            out["main_ahead"], out["main_behind"] = a, b
            # Each entry: [group, text, case keys]. Counts are bucketed so growth is shown again.
            if out["dirty"]:
                out["problems"].append(["home-dirty", f"canonical clone has {out['dirty']} tracked changes",
                                        [f"home-dirty|{bucket(out['dirty'])}"]])
            if b != "0":
                out["problems"].append(["home-behind", f"canonical main {b} behind origin",
                                        [f"home-behind|{bucket(b)}"]])
            if a != "0":
                out["problems"].append(["home-ahead", f"canonical main {a} ahead of origin, unpushed",
                                        [f"home-ahead|{bucket(a)}"]])
            if fetched:
                out["read"].append("home-canon")
    rc, wl = sh(["git", "-C", str(LIBRARY), "worktree", "list", "--porcelain"])
    if rc != 0:
        out["unproven"].append("home: worktree list failed")
    else:
        extra = [b for b in wl.split("\n\n") if b.strip()][1:]  # the first block is the main checkout
        path = lambda b: b.splitlines()[0].removeprefix("worktree ").strip()
        prunable = [path(b) for b in extra if "\nprunable" in b]
        detached = [path(b) for b in extra if "\ndetached" in b]
        out["worktrees"], out["prunable"], out["detached"] = len(extra), len(prunable), len(detached)
        # One case per worktree, so the list the founder approves for removal is the real list.
        if prunable:
            out["problems"].append(["home-prunable", f"{len(prunable)} prunable worktrees",
                                    [f"home-prunable|{p}" for p in prunable]])
        if detached:
            out["problems"].append(["home-detached", f"{len(detached)} detached review worktrees to clear",
                                    [f"home-detached|{p}" for p in detached]])
        out["read"].append("home-wt")
    return out


# ---------- 2. fresh ----------

def ver(s):
    m = re.search(r"\d{4}\.\d{1,2}\.\d{1,2}(?:-[0-9a-f]+)?|\d+\.\d+\.\d+", s or "")
    return m.group(0) if m else None


def vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v.split("-")[0]))


def compare(installed, latest):
    if installed == latest:
        return "current"
    a, b = vkey(installed), vkey(latest)
    if a == b:
        return "unknown"  # same version, different build hash: cannot tell which is newer
    return "update" if a < b else "ahead"


def installed_cli(cmd):
    """(version, ok). ok=False when the binary exists but would not report a version."""
    p = shutil.which(cmd)
    if not p:
        return None, True
    v = ver(os.path.realpath(p)) if cmd == "cursor-agent" else None
    if v:
        return v, True
    rc, out = sh([p, "--version"])
    v = ver(out) if rc == 0 else None
    return v, v is not None


def check_fresh():
    tools = {}
    latest_of = {
        "claude": lambda: json.loads(fetch("https://registry.npmjs.org/@anthropic-ai/claude-code/latest"))["version"],
        "codex": lambda: json.loads(fetch("https://registry.npmjs.org/@openai/codex/latest"))["version"],
        "cursor-agent": lambda: ver(re.search(r"lab/([0-9][^/\"'\s]*)", fetch("https://cursor.com/install")).group(1)),
    }
    for name, latest in latest_of.items():
        t = {}
        t["installed"], ok = installed_cli(name)
        if not ok:
            t["error"] = "installed version unreadable"
        if not OFFLINE:
            try:
                t["latest"] = latest()
            except Exception as e:
                t["latest"], t["error"] = None, f"latest: {type(e).__name__}"
        else:
            t["latest"] = None
        if t.get("installed") and t.get("latest"):
            try:
                t["status"] = compare(t["installed"], t["latest"])
            except ValueError:
                t["status"] = "unknown"
        elif t.get("installed") is None and ok:
            t["status"] = "absent"
        else:
            t["status"] = "unknown"
        tools[name] = t
    news, news_ok = [], not OFFLINE
    if not OFFLINE:
        try:
            log = fetch("https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md", limit=60_000)
            sec = re.split(r"^## ", log, flags=re.M)[1]
            head, *body = sec.splitlines()
            news = [head.strip()] + [b[2:].strip() for b in body if b.startswith("- ")][:5]
        except Exception:
            news_ok = False
    return {"tools": tools, "claude_changelog": news, "changelog_ok": news_ok}


# ---------- 3. md ----------

def retired_models():
    f = LIBRARY / "scripts/retired-models.txt"
    if not f.is_file():
        return None
    return {l.split()[0] for l in f.read_text().splitlines()
            if l.strip() and not l.startswith("#") and len(l.split()[0]) > 6}


MD_RULES = [
    # (class, regex, why it stalls an agent)
    ("abs-path", re.compile(r"/Users/(?:phill-mac|phillmcgurk)\b|C:\\+Users\\"),
     "machine-absolute path: wrong on every other machine"),
    ("refused-cmd", re.compile(r"--no-verify\b|\bgit\s+push\b[^\n]*(?:\s-f\b|--force(?![\w-])|\s\+[\w/.-]+)|"
                               r"ssh\s+-o\s[^\n]*mini-ts|PR_RELEASE_GATE_HUMAN_OVERRIDE=|"
                               r"--dangerously-skip-permissions"),
     "tells the agent to run something the gates refuse or the rules forbid"),
    ("env-read", re.compile(r"(?:\bcat|\bsource|^\s*\.)\s+\S*(?:\.env(?!(?:\.[\w-]+)*\.(?:example|sample|template)(?![\w-]))"
                            r"(?:\.[\w-]+)*(?![.\w])|\.zshenv)|"
                               r"railway\s+variables\b|list_variables"),
     "reads a secret store the gates block"),
]
GITSUB_FALLBACK = re.compile(r"\$\([^)]*\b(?:git|gh)\b")
SKIP_DIRS = {".trash", "synced", "tests", "test", "fixtures", "node_modules", "examples", "evals",
             ".git", ".venv", "venv", "__pycache__", "dist", "build"}
PROHIBITION = re.compile(r"\b(?:never|don't|do not|must not|forbidden|banned|not allowed|"
                         r"no|without|avoid|instead of)\b", re.I)
SENTENCE_END = re.compile(r"[.;:!?](?:\s|$)|\s—\s")
SHELL_FENCES = {"bash", "sh", "zsh", "shell", "console", "shell-session", "terminal"}
LINK = re.compile(r"\]\((?!https?:|mailto:|#|~|/)([^)\s#]+)")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)")


def forbidden_before(line, start):
    """True when a forbidding word precedes `start` in the same sentence."""
    head = line[:start]
    cut = 0
    for m in SENTENCE_END.finditer(head):
        cut = m.end()
    return bool(PROHIBITION.search(head[cut:]))


# after the match: "`--no-verify` is forbidden", "force push is refused", "... is never allowed";
# a conditional between the match and the word ("run X if the push is refused") is not a prohibition
PROHIBITION_AFTER = re.compile(r"\b(?:forbidden|refused?|banned|prohibited|(?:not|never)\s+(?:allowed|permitted))\b",
                               re.I)
CONDITIONAL = re.compile(r"\b(?:if|when|whenever|unless|until|once)\b", re.I)
# "Never do any of these:" / "Do not:" / "Forbidden:" -- every list item that follows forbids
LEAD_IN = re.compile(r"\b(?:never|don't|do not|must not|forbidden|banned|prohibited|not allowed|refused?)\b", re.I)
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def forbidden_after(line, end):
    """True when a forbidding word follows `end` in the same sentence, with no conditional between."""
    tail = line[end:]
    m = SENTENCE_END.search(tail)
    tail = tail[:m.start()] if m else tail
    w = PROHIBITION_AFTER.search(tail)
    return bool(w) and not CONDITIONAL.search(tail[:w.start()])


def forbidding_lead_in(line):
    """A line like "Never do any of these:" that introduces a list of forbidden things."""
    s = line.rstrip()
    return s.endswith(":") and bool(LEAD_IN.search(s)) and not CONDITIONAL.search(s)


def prohibited(line, start, end, in_forbid_list=False):
    return in_forbid_list or forbidden_before(line, start) or forbidden_after(line, end)


GATE_RUNNER = r"""
import json, sys, types
req = json.load(sys.stdin)
mod = types.ModuleType("_spm_board_prg")
mod.__file__ = req["path"]
sys.modules["_spm_board_prg"] = mod
exec(compile(req["src"], req["path"], "exec"), mod.__dict__)
fn = mod.substitution_near_git
if fn("x=$(git rev-parse HEAD)") is not True or fn("git status") is not False:
    print(json.dumps({"error": "control"})); sys.exit(0)
print(json.dumps({"hits": [i for i, c in enumerate(req["lines"]) if fn(c)]}))
"""


def gate_hits(candidates):
    """(set of candidate indexes the installed gate refuses, detector name). The gate file is read
    once; those exact bytes run, in a separate isolated, no-bytecode process with a timeout, and
    only if their git object ID equals the reviewed gate at GATE_REF (origin/main). Anything else
    falls back to the regex and says so."""
    f = LIBRARY / "skills/pr-release-gate/scripts/pr_release_gate.py"
    rel = "skills/pr-release-gate/scripts/pr_release_gate.py"
    fallback = lambda why: ({i for i, c in enumerate(candidates) if GITSUB_FALLBACK.search(c)}, f"fallback: {why}")
    try:
        src = f.read_bytes()
    except OSError:
        return fallback("gate not installed")
    rc, want = sh(["git", "-C", str(LIBRARY), "rev-parse", "--verify", "-q", f"{GATE_REF}:{rel}"])
    have = hashlib.sha1(b"blob %d\0" % len(src) + src).hexdigest()
    if rc != 0 or want != have:
        return fallback(f"installed gate differs from {GATE_REF}")
    try:
        r = subprocess.run([sys.executable, "-I", "-B", "-c", GATE_RUNNER],
                           input=json.dumps({"src": src.decode("utf-8"), "path": str(f), "lines": candidates}),
                           capture_output=True, text=True, timeout=60)
        d = json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:  # UnicodeDecodeError is a ValueError
        return fallback(f"gate run {type(e).__name__}")
    if "hits" not in d:
        return fallback(f"gate {d.get('error', 'no answer')}")
    return set(d["hits"]), "gate"


def md_files():
    """(Markdown files to scan, number of folders os.walk could not read)."""
    root = LIBRARY
    bad_dirs = []
    picks = [root / "CLAUDE.md", root / "AGENTS.md"] + sorted((root / "rules").glob("*.md"))
    sk = root / "skills"
    if sk.is_dir():
        for d in sorted(sk.iterdir()):
            if not d.is_dir() or d.is_symlink() or d.name in SKIP_DIRS or d.name.startswith("."):
                continue
            for dirpath, dirnames, filenames in os.walk(d, onerror=bad_dirs.append):
                rel = Path(dirpath).relative_to(d).parts
                dirnames[:] = [n for n in dirnames if n not in SKIP_DIRS and not n.startswith(".")
                               and not (not rel and n == "library")]
                picks += [Path(dirpath) / f for f in sorted(filenames) if f.endswith(".md")]
    return [p for p in picks if p.is_file()], len(bad_dirs)


def frontmatter(text):
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    fm = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
        if m:
            fm[m.group(1)] = m.group(2).strip().strip("'\"")
    return fm


WHY = {
    "abs-path": "machine-absolute path: wrong on every other machine",
    "refused-cmd": "tells the agent to run something the gates refuse or the rules forbid",
    "env-read": "reads a secret store the gates block",
    "gate-refused": "shell substitution around git/gh: the release gate refuses it",
    "retired-model": "names a model ID on the retired/retiring list",
    "dead-link": "relative link to a file that does not exist",
    "frontmatter": "SKILL.md frontmatter cannot route the skill",
    "oversize": "SKILL.md over 500 lines: loads too much context",
    "dangling-skill": "skill symlink points nowhere",
    "no-skill-md": "skill folder without SKILL.md: cannot load",
}


def check_md():
    items, unproven = [], []

    occurrences = {}

    def hit(cls, rel, line_no, text):
        h = hashlib.sha1(text.strip().encode()).hexdigest()[:10]
        n = occurrences[(cls, rel, h)] = occurrences.get((cls, rel, h), 0) + 1
        key = f"md|{cls}|{rel}|{h}" + (f"|{n}" if n > 1 else "")
        items.append({"cls": cls, "where": f"{rel}:{line_no}" if line_no else rel, "id": key})

    retired = retired_models()
    if retired is None:
        unproven.append("md: retired-models list missing")
    rx_retired = re.compile(r"(?<![\w.-])(" + "|".join(sorted(map(re.escape, retired), key=len, reverse=True))
                            + r")(?![\w.-])") if retired else None
    files, bad_dirs = md_files()
    if bad_dirs:
        unproven.append(f"md: {bad_dirs} folders unreadable")
    if not files:
        unproven.append(f"md: no Markdown found under {LIBRARY}")
    candidates, cand_at = [], []
    unread = 0
    for p in files:
        try:
            text = p.read_text(errors="replace")
        except OSError:
            unread += 1
            continue
        rel = str(p.relative_to(LIBRARY))
        fence, fence_lang = None, ""
        forbid_list = False
        for i, line in enumerate(text.splitlines(), 1):
            is_item = bool(LIST_ITEM.match(line))
            in_forbid = forbid_list and is_item
            if forbidding_lead_in(line):
                forbid_list = True
            elif not is_item:
                forbid_list = False
            m = FENCE.match(line)
            if m:
                mark = m.group(1)
                if fence is None:
                    fence, fence_lang = mark, m.group(2).lower()
                elif mark[0] == fence[0] and len(mark) >= len(fence) and not m.group(2):
                    fence = None
                continue
            for cls, rx, _ in MD_RULES:
                if any(not prohibited(line, mm.start(), mm.end(), in_forbid) for mm in rx.finditer(line)):
                    hit(cls, rel, i, line)
            if fence is not None:
                code = [(line, 0)] if fence_lang in SHELL_FENCES else []
            else:
                code = [(c.group(1), c.start(1)) for c in re.finditer(r"`([^`\n]+)`", line)]
            for c, at in code:
                if re.search(r"\b(?:git|gh)\b", c) and not prohibited(line, at, at + len(c), in_forbid):
                    candidates.append(c)
                    cand_at.append((rel, i, line))
            if rx_retired:
                if any(not prohibited(line, mm.start(), mm.end(), in_forbid) for mm in rx_retired.finditer(line)):
                    hit("retired-model", rel, i, line)
            if fence is None:
                for target in LINK.findall(line):
                    if not (p.parent / target).exists():
                        hit("dead-link", rel, i, line + "|" + target)
        if p.name == "SKILL.md":
            fm = frontmatter(text)
            if not fm or not fm.get("name") or not fm.get("description"):
                hit("frontmatter", rel, 1, "missing name/description")
            elif fm["name"] != p.parent.name and p.parent.parent == LIBRARY / "skills":
                hit("frontmatter", rel, 1, "name differs from folder")
            if text.count("\n") > 500:
                hit("oversize", rel, 1, "oversize")
    hits, detector = gate_hits(candidates) if candidates else (set(), "gate: nothing to check")
    if detector.startswith("fallback"):
        unproven.append(f"md: {detector}")
    seen_line = set()
    for idx in sorted(hits):
        rel, i, line = cand_at[idx]
        if (rel, i) not in seen_line:
            seen_line.add((rel, i))
            hit("gate-refused", rel, i, line)
    if unread:
        unproven.append(f"md: {unread} files unreadable")
    sk = LIBRARY / "skills"
    if sk.is_dir():
        for d in sorted(sk.iterdir()):
            if d.is_symlink() and not d.exists():
                hit("dangling-skill", f"skills/{d.name}", 0, "dangling")
            elif (d.is_dir() and not d.is_symlink() and not d.name.startswith((".", "_"))
                  and d.name not in SKIP_DIRS | {"library", "deprecated"} and not (d / "SKILL.md").exists()):
                hit("no-skill-md", f"skills/{d.name}", 0, "no SKILL.md")
    return {"files": len(files), "items": items, "detector": detector, "unproven": unproven}


# ---------- cache ----------

class Deadline(BaseException):
    """Raised by the refresh alarm. A BaseException, so no `except Exception` swallows it."""


def refresh():
    data = {"schema": SCHEMA, "checked_at": time.time(),
            "host": socket.gethostname(), "library": str(LIBRARY)}
    for key, fn in (("home", check_home), ("fresh", check_fresh), ("md", check_md)):
        try:
            data[key] = fn()
        except Exception as e:
            data[key] = {"error": f"{type(e).__name__}: {e}"}
    _, _, unproven, _, _ = findings(data)
    transient = [u for u in unproven if u != NOT_HERE]
    data["retry_at"] = data["checked_at"] + (RETRY_H if transient else MAX_AGE_H) * 3600
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_name(f"{CACHE.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(CACHE)
    return data


def locked_refresh():
    """Run refresh under an flock held for its whole life; a second refresh exits at once.
    The kernel drops the lock when the process ends, so a crash never leaves it stuck, and a
    whole-run deadline stops a trickling download from holding it for ever (nothing is written)."""
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        refresh()
        return True
    with open(LOCK, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"pid": os.getpid(), "started": time.time()}))
        fh.flush()

        def expire(*_):
            raise Deadline()
        old = signal.signal(signal.SIGALRM, expire)
        signal.alarm(REFRESH_DEADLINE_S)
        try:
            refresh()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        return True


def refresh_running():
    """None when no refresh holds the lock, else seconds since it started (0 if unknown)."""
    if fcntl is None or not LOCK.exists():
        return None
    try:
        with open(LOCK, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
        return None
    except OSError:
        try:
            return max(0.0, time.time() - float(json.loads(LOCK.read_text())["started"]))
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0


def spawn_refresh():
    if os.environ.get("SPM_BOARD_NO_SPAWN") == "1" or refresh_running() is not None:
        return
    try:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "refresh"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


# ---------- findings ----------

MD_SCOPE = {"gate-refused": "md-gate", "retired-model": "md-retired"}  # parts read by their own tool


def findings(d):
    """(lines, problems, unproven, read_scopes, partial) from a cache dict.
    problems: ordered list of groups {"group", "text", "keys", "scope"}; one group per home or
    tool finding, one per Markdown class (its keys are that class's individual cases).
    read: the scopes that gave a full reading; only those may forget a case that has gone.
    Never says clean or ok for something it could not read; a line with an unread part says
    "partial" every time, not only the first time its gap was shown."""
    lines, problems, unproven, read = [], [], [], set()
    h = d.get("home", {})
    if "error" in h:
        unproven.append("home: check crashed")
        lines.append("home: unread (check crashed)")
    else:
        hu = h.get("unproven", [])
        unproven += hu
        read.update(h.get("read", []))
        probs = [list(p) for p in h.get("problems", [])]
        for p in probs:
            key, text = p[0], p[1]
            keys = p[2] if len(p) > 2 else [key]
            problems.append({"group": key, "text": text, "keys": keys, "scope": scope_of(keys[0]),
                             "names": {k: k.split("|", 1)[-1] for k in keys} if len(keys) > 1 else None})
        where = "canonical clone here" if h.get("present") else "canonical clone is on the Mini SSD, not checked here"
        wt = f"worktrees={h.get('worktrees', '?')} detached={h.get('detached', '?')}"
        full = h.get("present") and not hu
        state = "; ".join(p[1] for p in probs) if probs else ("clean" if full else "")
        gap = " (partial: " + "; ".join(u.removeprefix("home: ") for u in hu) + ")" if hu else ""
        lines.append(f"home: {where} · {wt}" + (f" · {state}" if state else "") + gap)
    f = d.get("fresh", {})
    if "error" in f:
        unproven.append("fresh: check crashed")
        lines.append("fresh: unread (check crashed)")
    else:
        parts = []
        for n, t in f.get("tools", {}).items():
            st = t.get("status")
            if st in ("update", "current", "ahead", "absent"):
                read.add(f"fresh-{n}")
            if st == "update":
                parts.append(f"{n} {t['installed']}→{t['latest']}")
                k = f"fresh-{n}-{t['latest']}"
                problems.append({"group": k, "text": f"{n} {t['latest']} is out (installed {t['installed']})",
                                 "keys": [k], "scope": f"fresh-{n}"})
            elif st in ("current", "ahead"):
                parts.append(f"{n} {t['installed']} {'ok' if st == 'current' else 'ahead of latest'}")
            elif st == "absent":
                parts.append(f"{n} not installed")
            else:
                parts.append(f"{n} ? (unread)")
                unproven.append(f"fresh: {n} version")
        news = f.get("claude_changelog") or []
        if not f.get("changelog_ok", True):
            unproven.append("fresh: changelog")
            parts.append("changelog unread")
        lines.append("fresh: " + " · ".join(parts) + (f" · newest CC {news[0]}: {news[1]}" if len(news) > 1 else ""))
    m = d.get("md", {})
    if "error" in m:
        unproven.append("md: check crashed")
        lines.append("md: unread (check crashed)")
    else:
        mu = m.get("unproven", [])
        unproven += mu
        # Each part forgets only what it read itself: a gate fallback or a missing retired list
        # must not make the founder see old gate-refused or retired-model cases again later.
        if not any("no Markdown" in u or "unreadable" in u for u in mu):
            read.add("md")
            if not str(m.get("detector", "")).startswith("fallback"):
                read.add("md-gate")
            if not any("retired-models list" in u for u in mu):
                read.add("md-retired")
        by = {}
        for it in m.get("items", []):
            by.setdefault(it["cls"], []).append(it)
        total = sum(len(v) for v in by.values())
        top = sorted(by.items(), key=lambda kv: -len(kv[1]))
        gap = " (partial: " + "; ".join(u.removeprefix("md: ") for u in mu) + ")" if mu else ""
        lines.append(f"md: {m.get('files', 0)} files, {total} findings"
                     + (" (" + ", ".join(f"{k} {len(v)}" for k, v in top[:5]) + ")" if top else "") + gap)
        for cls, its in top:
            problems.append({"group": f"md-{cls}", "cls": cls, "items": its,
                             "keys": [i["id"] for i in its], "scope": MD_SCOPE.get(cls, "md")})
    return lines, problems, unproven, read, bool(unproven)


def load_cache():
    d = json.loads(CACHE.read_text())
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ValueError("cache schema")
    for k, typ in (("home", dict), ("fresh", dict), ("md", dict)):
        if not isinstance(d.get(k), typ):
            raise ValueError(f"cache {k}")
    return d


def scope_of(key):
    if key.startswith("md|"):
        return MD_SCOPE.get(key.split("|")[1], "md")
    if key.startswith("fresh-"):
        for n in ("cursor-agent", "claude", "codex"):
            if key.startswith(f"fresh-{n}-"):
                return f"fresh-{n}"
    if key.startswith(("home-prunable", "home-detached")):
        return "home-wt"
    if key.startswith("home-"):
        return "home-canon"
    if key.startswith("unproven|"):
        return "unproven"
    return "other"


def seen_lock():
    """An flock around read-compute-print-save of the shown list, so two /spm runs started
    together never both show the same new case. Waits up to 1s; None when it could not lock."""
    if fcntl is None:
        return None
    try:
        SEEN_LOCK.parent.mkdir(parents=True, exist_ok=True)
        fh = open(SEEN_LOCK, "a")
    except OSError:
        return None
    for _ in range(20):
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            time.sleep(0.05)
    fh.close()
    return None


def probe_json(limit=5):
    """(result, seen_to_save). The caller prints the result first and saves after, so a run
    killed in between repeats findings next time rather than losing them."""
    if SSD_MISSING:
        return ({"line": "board: Mini SSD not mounted, no reading", "new": [], "more_new": 0,
                 "new_unproven": ["board SSD not mounted"], "known": 0, "known_unproven": 0}, None)
    try:
        d = load_cache()
    except (OSError, ValueError):
        spawn_refresh()
        return ({"line": "board: check started in background", "new": [], "more_new": 0,
                 "new_unproven": ["board no cache yet"], "known": 0, "known_unproven": 0}, None)
    lines, problems, unproven, read, _ = findings(d)
    now = time.time()
    age_h = (now - float(d.get("checked_at", 0))) / 3600
    running = refresh_running()
    if running is not None and running > STUCK_S:
        unproven.append(f"board refresh stuck {running / 60:.0f} min")
    elif age_h > MAX_AGE_H or now > float(d.get("retry_at", 0)):
        spawn_refresh()
        if age_h > MAX_AGE_H:
            unproven.append(f"board cache {age_h:.0f}h old, refreshing")
    try:
        prior = set(json.loads(SEEN.read_text()))
    except (OSError, ValueError, TypeError):
        prior = set()
    current = {k for g in problems for k in g["keys"]}
    # Problems: forget a remembered case only when its own scope was read cleanly and it is gone.
    seen = {k for k in prior if not k.startswith("unproven|") and (k in current or scope_of(k) not in read)}
    shown, new_texts, more, known = set(), [], 0, 0
    for g in problems:
        fresh_keys = [k for k in g["keys"] if k not in seen]
        if len(fresh_keys) < len(g["keys"]):
            known += 1  # this group has cases the founder has already seen
        if not fresh_keys:
            continue
        if len(new_texts) >= limit:
            more += 1  # left unshown and unrecorded, so it is still new next time
            continue
        tail = ", …; full list: board.py summary" if len(fresh_keys) > 3 else ""
        if "items" in g:
            ex = [i["where"] for i in g["items"] if i["id"] in fresh_keys][:3]
            new_texts.append(f"md {g['cls']}: {len(fresh_keys)} new ({', '.join(ex)}{tail})"
                             f" — {WHY.get(g['cls'], '')}")
        elif g.get("names") and len(fresh_keys) < len(g["keys"]):
            ex = [g["names"][k] for k in fresh_keys][:3]
            new_texts.append(f"{g['group']}: {len(fresh_keys)} new ({', '.join(ex)}{tail}); {g['text']} in all")
        else:
            new_texts.append(g["text"])
        shown.update(fresh_keys)
    # Unproven notes: shown once while they persist; a note that clears and returns is new again.
    # Over the limit they stay unrecorded too, so preflight never drops one it was not shown.
    ukeys = {f"unproven|{u}": u for u in unproven if "refreshing" not in u and "stuck" not in u}
    fresh_u = [k for k in ukeys if k not in prior]
    known_u = len(ukeys) - len(fresh_u)
    new_unproven = [ukeys[k] for k in fresh_u[:limit]]
    more += max(0, len(fresh_u) - limit)
    new_unproven += [u for u in unproven if "refreshing" in u or "stuck" in u]
    seen |= {k for k in ukeys if k in prior} | set(fresh_u[:limit]) | shown
    return ({"line": f"board ({age_h:.0f}h ago): " + " | ".join(lines), "new": new_texts,
             "more_new": more, "new_unproven": new_unproven, "known": known,
             "known_unproven": known_u}, seen)


def save_seen(seen):
    SEEN.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEEN.with_name(f"{SEEN.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(sorted(seen)))
    tmp.replace(SEEN)


def probe(limit):
    """Print one JSON line, then record what it showed. Never raises; always one line."""
    lock = seen_lock()
    try:
        try:
            result, seen = probe_json(limit)
        except Exception as e:
            result, seen = {"line": "", "new": [], "more_new": 0, "new_unproven": [f"board {type(e).__name__}"],
                            "known": 0, "known_unproven": 0}, None
        writable = seen is None or lock is not None
        if seen is not None and lock is None:
            # Busy or unlockable: show as usual but record nothing, so nothing is lost.
            result["new_unproven"].append("board shown-list busy, not recorded")
        if seen is not None and writable:
            try:
                if not os.access(SEEN.parent, os.W_OK) or (SEEN.exists() and not os.access(SEEN, os.W_OK)):
                    raise OSError("unwritable")
            except OSError:
                result["new_unproven"].append("board seen-list unwritable")
                seen = None
        sys.stdout.write(json.dumps(result) + "\n")
        sys.stdout.flush()
        if seen is not None and lock is not None:
            try:
                save_seen(seen)
            except OSError:
                pass  # already printed; the next run shows these again, which is the safe side
    finally:
        if lock is not None:
            lock.close()


def summary():
    try:
        d = load_cache()
    except (OSError, ValueError):
        print("board: no usable cache yet (run board.py refresh)")
        return
    lines, problems, unproven, _, _ = findings(d)
    for l in lines:
        print("board " + l)
    for g in problems:
        if "items" in g:
            print(f"  - md {g['cls']}: {len(g['items'])} — {WHY.get(g['cls'], '')}")
            for it in g["items"]:
                print(f"      {it['where']}")
        else:
            print("  - " + g["text"])
            for k in (g["keys"] if g.get("names") else []):
                print(f"      {g['names'][k]}")
    for u in unproven:
        print("  unproven: " + u)


def report():
    print(json.dumps(load_cache(), indent=1))


if __name__ == "__main__":
    args = sys.argv[1:]
    cmd = (args or ["summary"])[0]
    if cmd == "refresh":
        try:
            ok = locked_refresh()
        except Deadline:
            print(f"board: refresh passed its {REFRESH_DEADLINE_S}s deadline, nothing written")
            sys.exit(1)
        print(f"board: cache written to {CACHE}" if ok else "board: another refresh is running")
    elif cmd == "report":
        report()
    elif cmd == "probe":
        try:
            lim = max(1, int(args[args.index("--limit") + 1])) if "--limit" in args else 5
        except (ValueError, IndexError):
            lim = 5
        try:
            probe(lim)
        except Exception as e:
            print(json.dumps({"line": "", "new": [], "more_new": 0,
                              "new_unproven": [f"board {type(e).__name__}"], "known": 0, "known_unproven": 0}))
        sys.exit(0)
    else:
        try:
            summary()
        except Exception as e:
            print(f"board: summary failed {type(e).__name__}")
        sys.exit(0)
