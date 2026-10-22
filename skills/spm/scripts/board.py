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
  board.py probe     one JSON line for preflight.py: {"line", "new", "known", "unproven"}.
                     Offline, <0.1s. Starts the detached refresh when the cache is missing,
                     older than 24h, or a partial reading's retry time has passed.
  board.py refresh   network + file scan; writes the cache. Takes a lock so refreshes never pile up.
  board.py summary   human-readable lines from the cache (offline).
  board.py report    the full cached findings with file:line examples.

New versus known: the founder sees each finding once. `probe` compares the current
findings with the set it showed last time (board-seen.json beside the cache); only
findings not shown before are "new". A finding that clears and later returns is new again.

Never edits, deletes, installs or updates anything. A reading that could not be taken is
reported as unproven, never as clean or current.
Env: SPM_BOARD_HOME (canonical clone), SPM_BOARD_CACHE (cache file), SPM_BOARD_LIBRARY
(tree the md audit scans), SPM_BOARD_OFFLINE=1 (refresh skips network and fetch),
SPM_BOARD_NO_SPAWN=1 (probe never starts a refresh; tests).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
SSD = Path("/Volumes/Mini Mini 2T Storage")
CANON = Path(os.environ.get("SPM_BOARD_HOME", SSD / "code/skills-library"))
# Founder rule: on the Mini every write goes to the external SSD, never the internal disk.
_DEFAULT_STATE = SSD / "hot/state/spm" if SSD.is_dir() else HOME / ".local/state/spm"
CACHE = Path(os.environ.get("SPM_BOARD_CACHE", _DEFAULT_STATE / "board.json"))
SEEN = CACHE.with_name(CACHE.stem + "-seen.json")
LOCK = CACHE.with_name(CACHE.stem + ".lock")
LIBRARY = Path(os.environ.get("SPM_BOARD_LIBRARY", HOME / ".claude"))
OFFLINE = os.environ.get("SPM_BOARD_OFFLINE") == "1"
MAX_AGE_H = 24
RETRY_H = 1  # a partial reading is retried after this, not trusted for a day
UA = {"User-Agent": "spm-board/1"}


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

def check_home():
    """Clean-home facts. Reads only; the fetch updates remote-tracking refs and nothing else."""
    out = {"canonical": str(CANON), "present": CANON.is_dir(), "problems": [], "unproven": []}
    if out["present"]:
        if OFFLINE:
            out["unproven"].append("home: origin not fetched")
        else:
            rc, _ = sh(["git", "-C", str(CANON), "fetch", "-q", "origin"], timeout=30)
            if rc != 0:
                out["unproven"].append("home: origin fetch failed")
        rc, dirty = sh(["git", "-C", str(CANON), "status", "--porcelain", "--untracked-files=no"])
        rc2, ab = sh(["git", "-C", str(CANON), "rev-list", "--left-right", "--count", "main...origin/main"])
        if rc != 0 or rc2 != 0:
            out["unproven"].append("home: canonical clone unreadable")
        else:
            a, b = (ab.split() + ["?", "?"])[:2]
            out["dirty"] = len(dirty.splitlines()) if dirty else 0
            out["main_ahead"], out["main_behind"] = a, b
            if out["dirty"]:
                out["problems"].append(("home-dirty", f"canonical clone has {out['dirty']} tracked changes"))
            if b != "0":
                out["problems"].append(("home-behind", f"canonical main {b} behind origin"))
            if a != "0":
                out["problems"].append(("home-ahead", f"canonical main {a} ahead of origin, unpushed"))
    rc, wl = sh(["git", "-C", str(LIBRARY), "worktree", "list", "--porcelain"])
    if rc != 0:
        out["unproven"].append("home: worktree list failed")
    else:
        blocks = [b for b in wl.split("\n\n") if b.strip()]
        out["worktrees"] = len(blocks) - 1
        out["prunable"] = sum("\nprunable" in b for b in blocks)
        out["detached"] = sum("\ndetached" in b for b in blocks)
        if out["prunable"]:
            out["problems"].append(("home-prunable", f"{out['prunable']} prunable worktrees"))
        if out["detached"]:
            out["problems"].append(("home-detached", f"{out['detached']} detached review worktrees to clear"))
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
    return "update" if vkey(installed) < vkey(latest) else "ahead"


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
    news, news_ok = [], OFFLINE is False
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
    ("refused-cmd", re.compile(r"--no-verify\b|\bgit\s+push\b[^\n]*(?:\s-f\b|--force\b)|ssh\s+-o\s[^\n]*mini-ts|"
                               r"PR_RELEASE_GATE_HUMAN_OVERRIDE=|--dangerously-skip-permissions"),
     "tells the agent to run something the gates refuse or the rules forbid"),
    ("secret-read", re.compile(r"(?:\bcat|\bsource|^\s*\.)\s+\S*(?:\.env(?:\.local)?(?![.\w])|\.zshenv)|"
                               r"railway\s+variables\b|list_variables"),
     "reads a secret store the gates block"),
]
GITSUB_FALLBACK = re.compile(r"\$\([^)]*\b(?:git|gh)\b")
SKIP_DIRS = {".trash", "synced", "tests", "test", "fixtures", "node_modules", "examples", "evals",
             ".git", ".venv", "venv", "__pycache__", "dist", "build"}
PROHIBITION = re.compile(r"\b(?:never|don't|do not|must not|forbidden|refused?|banned|not allowed)\b", re.I)
LINK = re.compile(r"\]\((?!https?:|mailto:|#|~|/)([^)\s#]+)")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")


def gate_detector():
    """(fn, name). The installed release gate's own detector, from LIBRARY only."""
    import importlib.util
    f = LIBRARY / "skills/pr-release-gate/scripts/pr_release_gate.py"
    if not f.is_file():
        return None, "fallback: gate not installed"
    try:
        spec = importlib.util.spec_from_file_location("_spm_board_prg", f)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["_spm_board_prg"] = mod
        spec.loader.exec_module(mod)
        fn = mod.substitution_near_git
        if fn("x=$(git rev-parse HEAD)") is not True or fn("git status") is not False:
            return None, "fallback: gate detector failed its control"
        return fn, "gate"
    except Exception as e:
        return None, f"fallback: gate import {type(e).__name__}"


def md_files():
    root = LIBRARY
    picks = [root / "CLAUDE.md", root / "AGENTS.md"] + sorted((root / "rules").glob("*.md"))
    sk = root / "skills"
    if sk.is_dir():
        for d in sorted(sk.iterdir()):
            if not d.is_dir() or d.is_symlink() or d.name in SKIP_DIRS or d.name.startswith("."):
                continue
            for dirpath, dirnames, filenames in os.walk(d):
                rel = Path(dirpath).relative_to(d).parts
                dirnames[:] = [n for n in dirnames if n not in SKIP_DIRS and not n.startswith(".")
                               and not (not rel and n == "library")]
                picks += [Path(dirpath) / f for f in sorted(filenames) if f.endswith(".md")]
    return [p for p in picks if p.is_file()]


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


def check_md():
    found, unproven = {}, []

    def hit(cls, where, why):
        e = found.setdefault(cls, {"why": why, "count": 0, "examples": []})
        e["count"] += 1
        if len(e["examples"]) < 5:
            e["examples"].append(where)

    retired = retired_models()
    if retired is None:
        unproven.append("md: retired-models list missing")
    rx_retired = re.compile(r"(?<![\w.-])(" + "|".join(sorted(map(re.escape, retired), key=len, reverse=True))
                            + r")(?![\w.-])") if retired else None
    gate_sub, detector = gate_detector()
    if detector != "gate":
        unproven.append(f"md: {detector}")
    files = md_files()
    if not files:
        unproven.append(f"md: no Markdown found under {LIBRARY}")
    unread = 0
    for p in files:
        try:
            text = p.read_text(errors="replace")
        except OSError:
            unread += 1
            continue
        rel = p.relative_to(LIBRARY)
        fence = None
        for i, line in enumerate(text.splitlines(), 1):
            m = FENCE.match(line)
            if m:
                mark = m.group(1)
                if fence is None:
                    fence = mark
                elif mark[0] == fence[0] and len(mark) >= len(fence):
                    fence = None
                continue
            where = f"{rel}:{i}"
            forbids = PROHIBITION.search(line)
            if not forbids:
                for cls, rx, why in MD_RULES:
                    if rx.search(line):
                        hit(cls, where, why)
                for c in ([line] if fence else re.findall(r"`([^`\n]+)`", line)):
                    if not re.search(r"\b(?:git|gh)\b", c):
                        continue
                    try:
                        sub = gate_sub(c) if gate_sub else GITSUB_FALLBACK.search(c)
                    except Exception:
                        sub = GITSUB_FALLBACK.search(c)
                    if sub:
                        hit("gate-refused", where, "shell substitution around git/gh: the release gate refuses it")
                        break
            if rx_retired and rx_retired.search(line):
                hit("retired-model", where, "names a retired model ID")
            if fence is None:
                for target in LINK.findall(line):
                    if not (p.parent / target).exists():
                        hit("dead-link", where, "relative link to a file that does not exist")
        if p.name == "SKILL.md":
            fm = frontmatter(text)
            if not fm or not fm.get("name") or not fm.get("description"):
                hit("frontmatter", f"{rel}:1", "SKILL.md without name+description: the skill cannot be routed")
            elif fm["name"] != p.parent.name and p.parent.parent == LIBRARY / "skills":
                hit("frontmatter", f"{rel}:1", "SKILL.md name differs from its folder")
            if text.count("\n") > 500:
                hit("oversize", f"{rel}:1", "SKILL.md over 500 lines: loads too much context")
    if unread:
        unproven.append(f"md: {unread} files unreadable")
    sk = LIBRARY / "skills"
    if sk.is_dir():
        for d in sorted(sk.iterdir()):
            if d.is_symlink() and not d.exists():
                hit("dangling-skill", f"skills/{d.name}", "skill symlink points nowhere")
            elif (d.is_dir() and not d.is_symlink() and not d.name.startswith((".", "_"))
                  and d.name not in SKIP_DIRS | {"library", "deprecated"} and not (d / "SKILL.md").exists()):
                hit("no-skill-md", f"skills/{d.name}", "skill folder without SKILL.md: cannot load")
    return {"files": len(files), "classes": found, "detector": detector, "unproven": unproven}


# ---------- cache ----------

def refresh():
    data = {"schema": "spm-board/2", "checked_at": time.time(),
            "host": os.uname().nodename, "library": str(LIBRARY)}
    for key, fn in (("home", check_home), ("fresh", check_fresh), ("md", check_md)):
        try:
            data[key] = fn()
        except Exception as e:
            data[key] = {"error": f"{type(e).__name__}: {e}"}
    _, _, unproven = findings(data)
    data["retry_at"] = data["checked_at"] + (RETRY_H if unproven else MAX_AGE_H) * 3600
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_name(f"{CACHE.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(CACHE)
    return data


def spawn_refresh():
    """Start one detached refresh. The lock is created atomically and removed by the child."""
    if os.environ.get("SPM_BOARD_NO_SPAWN") == "1":
        return
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        try:
            if time.time() - LOCK.stat().st_mtime > 600:  # a crashed refresh left it behind
                LOCK.unlink()
        except FileNotFoundError:
            pass
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except OSError:
        return  # another refresh holds the lock, or the state dir is unwritable
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "refresh", "--locked"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


# ---------- findings ----------

def findings(d):
    """(lines, problems{key: text}, unproven[]) from a cache dict. Never says clean or ok
    for something it could not read."""
    lines, problems, unproven = [], {}, []
    h = d.get("home", {})
    if "error" in h:
        unproven.append("home: check crashed")
    else:
        unproven += h.get("unproven", [])
        probs = [tuple(p) for p in h.get("problems", [])]
        problems.update(dict(probs))
        where = "canonical clone here" if h.get("present") else "canonical clone is on the Mini SSD, not checked here"
        wt = f"worktrees={h.get('worktrees', '?')} detached={h.get('detached', '?')}"
        state = "; ".join(t for _, t in probs) if probs else ("clean" if h.get("present") and not h.get("unproven") else "")
        lines.append(f"home: {where} · {wt}" + (f" · {state}" if state else ""))
    f = d.get("fresh", {})
    if "error" in f:
        unproven.append("fresh: check crashed")
    else:
        parts = []
        for n, t in f.get("tools", {}).items():
            st = t.get("status")
            if st == "update":
                parts.append(f"{n} {t['installed']}→{t['latest']}")
                problems[f"fresh-{n}-{t['latest']}"] = f"{n} {t['latest']} is out (installed {t['installed']})"
            elif st in ("current", "ahead"):
                parts.append(f"{n} {t['installed']} {'ok' if st == 'current' else 'ahead of latest'}")
            elif st == "absent":
                parts.append(f"{n} not installed")
            else:
                parts.append(f"{n} ?")
                unproven.append(f"fresh: {n} version")
        news = f.get("claude_changelog") or []
        if not f.get("changelog_ok", True):
            unproven.append("fresh: changelog")
        lines.append("fresh: " + " · ".join(parts) + (f" · newest CC {news[0]}: {news[1]}" if len(news) > 1 else ""))
    m = d.get("md", {})
    if "error" in m:
        unproven.append("md: check crashed")
    else:
        unproven += m.get("unproven", [])
        cls = m.get("classes", {})
        total = sum(c["count"] for c in cls.values())
        top = sorted(cls.items(), key=lambda kv: -kv[1]["count"])
        lines.append(f"md: {m.get('files', 0)} files, {total} findings"
                     + (" (" + ", ".join(f"{k} {v['count']}" for k, v in top[:5]) + ")" if top else ""))
        for k, v in cls.items():
            problems[f"md-{k}"] = f"md {k}: {v['count']} ({v['why']})"
    return lines, problems, unproven


def load_cache():
    d = json.loads(CACHE.read_text())
    if not isinstance(d, dict):
        raise ValueError("cache is not an object")
    return d


def probe_json():
    try:
        d = load_cache()
    except (OSError, ValueError):
        spawn_refresh()
        return {"line": "board: first check started in background", "new": [], "known": 0,
                "unproven": ["board no cache yet"]}
    lines, problems, unproven = findings(d)
    now = time.time()
    age_h = (now - float(d.get("checked_at", 0))) / 3600
    if age_h > MAX_AGE_H or now > float(d.get("retry_at", 0)):
        spawn_refresh()
        if age_h > MAX_AGE_H:
            unproven.append(f"board cache {age_h:.0f}h old, refreshing")
    try:
        seen = set(json.loads(SEEN.read_text()))
    except (OSError, ValueError, TypeError):
        seen = set()
    new_keys = [k for k in problems if k not in seen]
    try:
        SEEN.parent.mkdir(parents=True, exist_ok=True)
        tmp = SEEN.with_name(f"{SEEN.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(sorted(problems)))
        tmp.replace(SEEN)
    except OSError:
        unproven.append("board seen-list unwritable")
    return {"line": f"board ({age_h:.0f}h ago): " + " | ".join(lines),
            "new": [problems[k] for k in new_keys], "known": len(problems) - len(new_keys),
            "unproven": unproven}


def summary():
    try:
        d = load_cache()
    except (OSError, ValueError):
        print("board: no cache yet (run board.py refresh)")
        return
    lines, problems, unproven = findings(d)
    for l in lines:
        print("board " + l)
    for t in problems.values():
        print("  - " + t)
    for u in unproven:
        print("  unproven: " + u)


def report():
    print(json.dumps(load_cache(), indent=1))


if __name__ == "__main__":
    cmd = (sys.argv[1:] or ["summary"])[0]
    if cmd == "refresh":
        try:
            refresh()
            print(f"board: cache written to {CACHE}")
        finally:
            if "--locked" in sys.argv:
                try:
                    LOCK.unlink()
                except OSError:
                    pass
    elif cmd == "report":
        report()
    elif cmd == "probe":
        try:
            print(json.dumps(probe_json()))
        except Exception as e:
            print(json.dumps({"line": "", "new": [], "known": 0, "unproven": [f"board {type(e).__name__}"]}))
        sys.exit(0)
    else:
        try:
            summary()
        except Exception as e:
            print(f"board: summary failed {type(e).__name__}")
        sys.exit(0)
