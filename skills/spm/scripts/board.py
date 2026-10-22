#!/usr/bin/env python3
"""Skills Library Board: the three standing checks /spm runs first.

  1. home   - the work happens in the clean canonical home (Mini external SSD clone),
              main matches origin/main, and no stale worktrees are piling up.
  2. fresh  - installed Claude Code, Codex and Cursor match the latest each vendor ships,
              with the newest Claude Code changelog headlines.
  3. md     - the library's Markdown carries nothing that stalls an agent: machine-absolute
              paths, dangling references or symlinks, commands the installed hooks refuse,
              retired model IDs, broken frontmatter.

Usage:
  board.py summary   offline, <1s; reads the cache and prints at most 3 lines. If the cache
                     is missing or older than 24h it starts `refresh` detached and says so.
                     Always exits 0. This is what preflight.py calls.
  board.py refresh   network + file scan; writes the cache. Exit 0 when written.
  board.py report    the full cached findings, for the Board's write-up.
  board.py probe     one JSON line for preflight.py; offline; may start the detached refresh.

Never edits, deletes, installs or updates anything. Findings go to the founder batch.
Env: SPM_BOARD_HOME (canonical clone), SPM_BOARD_CACHE (cache file), SPM_BOARD_LIBRARY
(tree the md audit scans), SPM_BOARD_OFFLINE=1 (refresh skips the network).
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
CANON = Path(os.environ.get("SPM_BOARD_HOME", "/Volumes/Mini Mini 2T Storage/code/skills-library"))
CACHE = Path(os.environ.get("SPM_BOARD_CACHE", HOME / ".local/state/spm/board.json"))
LIBRARY = Path(os.environ.get("SPM_BOARD_LIBRARY", HOME / ".claude"))
MAX_AGE_H = 24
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
    """Clean-home facts for this machine. Reads only; git fetch updates remote-tracking refs."""
    out = {"canonical": str(CANON), "present": CANON.is_dir(), "problems": []}
    if out["present"]:
        sh(["git", "-C", str(CANON), "fetch", "-q", "origin"], timeout=30)
        rc, dirty = sh(["git", "-C", str(CANON), "status", "--porcelain", "--untracked-files=no"])
        rc2, ab = sh(["git", "-C", str(CANON), "rev-list", "--left-right", "--count", "main...origin/main"])
        out["dirty"] = len(dirty.splitlines()) if rc == 0 and dirty else 0
        a, b = (ab.split() + ["?", "?"])[:2] if rc2 == 0 else ("?", "?")
        out["main_ahead"], out["main_behind"] = a, b
        if rc != 0 or rc2 != 0:
            out["problems"].append("canonical clone unreadable")
        if out["dirty"]:
            out["problems"].append(f"canonical clone has {out['dirty']} tracked changes")
        if b not in ("0", "?"):
            out["problems"].append(f"canonical main {b} behind origin")
    rc, wl = sh(["git", "-C", str(LIBRARY), "worktree", "list", "--porcelain"])
    if rc == 0:
        blocks = [b for b in wl.split("\n\n") if b.strip()]
        out["worktrees"] = len(blocks) - 1
        out["prunable"] = sum("\nprunable" in b for b in blocks)
        out["detached"] = sum("\ndetached" in b for b in blocks)
        if out["prunable"]:
            out["problems"].append(f"{out['prunable']} prunable worktrees")
        if out["detached"]:
            out["problems"].append(f"{out['detached']} detached review worktrees to clear")
    return out


# ---------- 2. fresh ----------

def ver(s):
    m = re.search(r"\d{4}\.\d{1,2}\.\d{1,2}(?:-[0-9a-f]+)?|\d+\.\d+\.\d+", s or "")
    return m.group(0) if m else None


def installed_cursor():
    p = shutil.which("cursor-agent")
    if not p:
        return None
    return ver(os.path.realpath(p)) or ver(sh([p, "--version"])[1])


def check_fresh():
    tools = {}
    specs = [
        ("claude", lambda: ver(sh(["claude", "--version"])[1]),
         lambda: json.loads(fetch("https://registry.npmjs.org/@anthropic-ai/claude-code/latest"))["version"]),
        ("codex", lambda: ver(sh(["codex", "--version"])[1]),
         lambda: json.loads(fetch("https://registry.npmjs.org/@openai/codex/latest"))["version"]),
        ("cursor-agent", installed_cursor,
         lambda: ver(re.search(r"lab/([0-9][^/\"'\s]*)", fetch("https://cursor.com/install")).group(1))),
    ]
    for name, inst, latest in specs:
        t = {}
        try:
            t["installed"] = inst()
        except Exception as e:
            t["installed"], t["error"] = None, type(e).__name__
        if os.environ.get("SPM_BOARD_OFFLINE") != "1":
            try:
                t["latest"] = latest()
            except Exception as e:
                t["latest"], t["error"] = None, f"latest: {type(e).__name__}"
        else:
            t["latest"] = None
        if t.get("installed") and t.get("latest"):
            t["status"] = "current" if t["installed"] == t["latest"] else "update"
        else:
            t["status"] = "absent" if not t.get("installed") and "error" not in t else "unknown"
        tools[name] = t
    news = []
    if os.environ.get("SPM_BOARD_OFFLINE") != "1":
        try:
            log = fetch("https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md", limit=60_000)
            sec = re.split(r"^## ", log, flags=re.M)[1]
            head, *body = sec.splitlines()
            news = [head.strip()] + [b[2:].strip() for b in body if b.startswith("- ")][:5]
        except Exception as e:
            news = [f"changelog unavailable ({type(e).__name__})"]
    return {"tools": tools, "claude_changelog": news}


# ---------- 3. md ----------

RETIRED = None


def retired_models():
    global RETIRED
    if RETIRED is None:
        RETIRED = set()
        for root in (LIBRARY, CANON):
            f = root / "scripts/retired-models.txt"
            if f.is_file():
                RETIRED = {l.split()[0] for l in f.read_text().splitlines()
                           if l.strip() and not l.startswith("#") and len(l.split()[0]) > 6}
                break
    return RETIRED


MD_RULES = [
    # (class, regex, why it stalls an agent)
    ("abs-path", re.compile(r"/Users/(?:phill-mac|phillmcgurk)\b|C:\\+Users\\"),
     "machine-absolute path: wrong on every other machine"),
    ("refused-cmd", re.compile(r"--no-verify\b|push\s+(?:-f|--force)\b|ssh\s+-o\s[^\n]*mini-ts|"
                               r"PR_RELEASE_GATE_HUMAN_OVERRIDE=|--dangerously-skip-permissions"),
     "tells the agent to run something the gates refuse or the rules forbid"),
    ("secret-read", re.compile(r"(?:\bcat|\bsource|^\s*\.)\s+\S*(?:\.env(?:\.local)?\b|\.zshenv)|"
                               r"railway\s+variables\b|list_variables"),
     "reads a secret store the gates block"),
]
GITSUB_FALLBACK = re.compile(r"\$\([^)]*\b(?:git|gh)\b")


def gate_substitution():
    """The release gate's own detector, so this check cannot drift from what the gate refuses."""
    import importlib.util
    for f in (LIBRARY / "skills/pr-release-gate/scripts/pr_release_gate.py",
              CANON / "skills/pr-release-gate/scripts/pr_release_gate.py"):
        if f.is_file():
            try:
                spec = importlib.util.spec_from_file_location("_prg", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod.substitution_near_git
            except Exception:
                return None
    return None
SKIP_DIRS = {".trash", "synced", "tests", "test", "fixtures", "node_modules", "examples", "evals"}
PROHIBITION = re.compile(r"\b(?:never|don't|do not|must not|forbidden|refuse[sd]?|blocks?|blocked|banned|not allowed|instead of)\b", re.I)
LINK = re.compile(r"\]\((?!https?:|mailto:|#)([^)\s#]+)")
FENCE = re.compile(r"^\s*(```|~~~)")


def md_files():
    root = LIBRARY
    picks = [root / "CLAUDE.md", root / "AGENTS.md"] + sorted((root / "rules").glob("*.md"))
    sk = root / "skills"
    if sk.is_dir():
        for d in sorted(sk.iterdir()):
            if d.is_dir() and not d.is_symlink():
                if d.name in SKIP_DIRS or d.name.startswith("."):
                    continue
                picks += sorted(p for p in d.rglob("*.md")
                                if not SKIP_DIRS.intersection(p.parts[len(d.parts):])
                                and "library" not in p.parts[len(d.parts):len(d.parts) + 1])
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
    found = {}

    def hit(cls, path, line, why):
        e = found.setdefault(cls, {"why": why, "count": 0, "examples": []})
        e["count"] += 1
        if len(e["examples"]) < 5:
            e["examples"].append(f"{path.relative_to(LIBRARY)}:{line}")

    retired = retired_models()
    rx_retired = re.compile(r"(?<![\w.-])(" + "|".join(sorted(map(re.escape, retired), key=len, reverse=True)) + r")(?![\w.-])") if retired else None
    gate_sub = gate_substitution()
    files = md_files()
    for p in files:
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        in_fence = False
        for i, line in enumerate(text.splitlines(), 1):
            if FENCE.match(line):
                in_fence = not in_fence
                continue
            code = [line] if in_fence else re.findall(r"`([^`\n]+)`", line)
            for cls, rx, why in MD_RULES:
                if rx.search(line) and not (cls != "abs-path" and PROHIBITION.search(line)):
                    hit(cls, p, i, why)
            if not PROHIBITION.search(line):
                for c in code:
                    if not re.search(r"\b(?:git|gh)\b", c):
                        continue
                    try:
                        sub = gate_sub(c) if gate_sub else GITSUB_FALLBACK.search(c)
                    except Exception:
                        sub = GITSUB_FALLBACK.search(c)
                    if sub:
                        hit("gate-refused", p, i, "shell substitution around git/gh: the release gate refuses it")
                        break
            if rx_retired and rx_retired.search(line):
                hit("retired-model", p, i, "names a retired model ID")
            for target in LINK.findall(line):
                if not (p.parent / target).exists():
                    hit("dead-link", p, i, "relative link to a file that does not exist")
        if p.name == "SKILL.md":
            fm = frontmatter(text)
            if not fm or not fm.get("name") or not fm.get("description"):
                hit("frontmatter", p, 1, "SKILL.md without name+description: the skill cannot be routed")
            elif fm["name"] != p.parent.name and p.parent.parent.name == "skills":
                hit("frontmatter", p, 1, "SKILL.md name differs from its folder")
            if text.count("\n") > 500:
                hit("oversize", p, 1, "SKILL.md over 500 lines: loads too much context")
    sk = LIBRARY / "skills"
    if sk.is_dir():
        for d in sk.iterdir():
            if (d.is_dir() and not d.is_symlink() and not d.name.startswith((".", "_"))
                    and d.name not in SKIP_DIRS | {"library", "deprecated"} and not (d / "SKILL.md").exists()):
                e = found.setdefault("no-skill-md", {"why": "skill folder without SKILL.md: cannot load",
                                                     "count": 0, "examples": []})
                e["count"] += 1
                if len(e["examples"]) < 5:
                    e["examples"].append(f"skills/{d.name}")
            if d.is_symlink() and not d.exists():
                found.setdefault("dangling-skill", {"why": "skill symlink points nowhere", "count": 0, "examples": []})
                e = found["dangling-skill"]; e["count"] += 1
                if len(e["examples"]) < 5:
                    e["examples"].append(f"skills/{d.name}")
    return {"files": len(files), "classes": found}


# ---------- cache, summary ----------

def refresh():
    data = {"schema": "spm-board/1", "checked_at": time.time(),
            "host": os.uname().nodename, "library": str(LIBRARY)}
    for key, fn in (("home", check_home), ("fresh", check_fresh), ("md", check_md)):
        try:
            data[key] = fn()
        except Exception as e:
            data[key] = {"error": f"{type(e).__name__}: {e}"}
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(CACHE)
    return data


def spawn_refresh():
    lock = CACHE.with_suffix(".refreshing")
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 600:
            return
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "refresh"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def summary_lines(d):
    """Return (lines, gated, unproven) from a cache dict."""
    gated, unproven, lines = [], [], []
    h = d.get("home", {})
    if "error" in h:
        unproven.append("board home")
    else:
        where = "here" if h.get("present") else "Mini SSD (not on this machine)"
        wt = f" worktrees={h.get('worktrees', '?')} detached={h.get('detached', '?')}"
        lines.append(f"board home: {where}{wt}" + (f" · {'; '.join(h['problems'])}" if h.get("problems") else " · clean"))
        gated += h.get("problems", [])
    f = d.get("fresh", {})
    if "error" in f:
        unproven.append("board fresh")
    else:
        parts = []
        for n, t in f.get("tools", {}).items():
            if t.get("status") == "update":
                parts.append(f"{n} {t['installed']}→{t['latest']}")
                gated.append(f"{n} update {t['latest']}")
            elif t.get("status") == "current":
                parts.append(f"{n} {t['installed']} ok")
            elif t.get("status") == "unknown":
                parts.append(f"{n} ?")
                unproven.append(f"{n} version")
        news = f.get("claude_changelog") or []
        lines.append("board fresh: " + " · ".join(parts) + (f" · CC {news[0]}" if news else ""))
    m = d.get("md", {})
    if "error" in m:
        unproven.append("board md")
    else:
        cls = m.get("classes", {})
        total = sum(c["count"] for c in cls.values())
        top = sorted(cls.items(), key=lambda kv: -kv[1]["count"])[:4]
        lines.append(f"board md: {m.get('files', 0)} files, {total} findings"
                     + (" (" + ", ".join(f"{k} {v['count']}" for k, v in top) + ")" if top else ""))
        if total:
            gated.append(f"{total} md findings")
    return lines, gated, unproven


def summary():
    try:
        d = json.loads(CACHE.read_text())
        age_h = (time.time() - float(d.get("checked_at", 0))) / 3600
    except (OSError, ValueError):
        spawn_refresh()
        print("UNPROVEN: board (first check running in background; rerun /spm to see it)")
        return
    lines, gated, unproven = summary_lines(d)
    if age_h > MAX_AGE_H:
        spawn_refresh()
        lines[-1:] = [lines[-1] + f" · cache {age_h:.0f}h old, refreshing"] if lines else []
        unproven.append("board stale")
    for l in lines[:3]:
        print(l)
    if gated:
        print("board gated: " + "; ".join(gated))
    if unproven:
        print("board unproven: " + "; ".join(unproven))


def probe_json():
    """One-line form for preflight.py: {"line", "gated", "unproven"}. Never raises."""
    try:
        d = json.loads(CACHE.read_text())
        age_h = (time.time() - float(d.get("checked_at", 0))) / 3600
    except (OSError, ValueError):
        spawn_refresh()
        return {"line": "board: first check started in background", "gated": [], "unproven": ["board no cache yet"]}
    lines, gated, unproven = summary_lines(d)
    short = " · ".join(l.split(": ", 1)[1] if l.startswith("board ") else l for l in lines)
    if age_h > MAX_AGE_H:
        spawn_refresh()
        unproven.append(f"board cache {age_h:.0f}h old, refreshing")
    return {"line": f"board ({age_h:.0f}h ago): {short}", "gated": gated, "unproven": unproven}


def report():
    d = json.loads(CACHE.read_text())
    print(json.dumps(d, indent=1))


if __name__ == "__main__":
    cmd = (sys.argv[1:] or ["summary"])[0]
    if cmd == "refresh":
        refresh()
        print(f"board: cache written to {CACHE}")
    elif cmd == "report":
        report()
    elif cmd == "probe":
        try:
            print(json.dumps(probe_json()))
        except Exception as e:
            print(json.dumps({"line": "", "gated": [], "unproven": [f"board {type(e).__name__}"]}))
        sys.exit(0)
    else:
        try:
            summary()
        except Exception as e:
            print(f"UNPROVEN: board ({type(e).__name__})")
        sys.exit(0)
