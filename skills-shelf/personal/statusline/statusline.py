#!/usr/bin/env python3
"""Claude Code status line, the same on the MacBook, Mac Mini and PC (Phill, 26/10/2026).

Order: account | project | context used/size | model | effort | PRs ready to merge | mode | projects active

Reads the JSON Claude Code passes on stdin. Never prints a secret. A value it could not read shows "?",
never a blank or a zero, so a failed read never looks like "nothing there".
Install: skills/personal/statusline/install.sh (wires settings.json on each machine).
"""
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time

CFG = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
CACHE = os.path.join(CFG, ".statusline-cache")
SEP = "  |  "
PR_TTL = 300          # seconds between GitHub lookups for ready PRs
ACTIVE_WINDOW = 900   # a project counts as active if its session log changed in the last 15 minutes
OWNER = "CleanExpo"
SHORT = {"Unite-Group": "UG", "Synthex": "SX", "CARSI": "CARSI", "RestoreAssist": "RA", "skills-library": "SKL",
         "Pi-Dev-Ops": "PDO", "DR-NRPG": "DR"}


def col(s, c):
    return f"\x1b[{c}m{s}\x1b[0m"


def atomic_write(path, text):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".sl.")
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        pass


def side_caches(raw, d):
    """Keep the two files other tools read: plan limits for the Ops Board, and a per-session payload
    copy for the context-ceiling hook (RA-7433). Nothing else from the payload is written."""
    if isinstance(d.get("rate_limits"), dict):
        atomic_write(os.path.join(CACHE, "ratelimits.json"), json.dumps({"rate_limits": d["rate_limits"]}))
    sid = str(d.get("session_id", ""))
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{7,127}", sid):
        atomic_write(os.path.join(CACHE, f"last-input-{sid}.json"), raw)
    atomic_write(os.path.join(CACHE, "last-input.json"), raw)


def account():
    for p in (os.path.join(CFG, ".claude.json"), os.path.expanduser("~/.claude.json")):
        try:
            with open(p) as f:
                e = (json.load(f).get("oauthAccount") or {}).get("emailAddress")
            if e:
                return e
        except (OSError, ValueError):
            continue
    return "?"


def git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=2,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def project(d):
    cwd = (d.get("workspace") or {}).get("current_dir") or d.get("cwd") or os.getcwd()
    top = git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return os.path.basename(cwd.rstrip("/")) or cwd
    # a worktree's folder name is not the project; the main checkout's name is
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    name = os.path.basename(os.path.dirname(common)) if common.endswith("/.git") else os.path.basename(top)
    branch = git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    return f"{name} {branch}" if branch and branch not in ("HEAD", "main", "master") else name


def context(d):
    cw = d.get("context_window") or {}
    size = cw.get("context_window_size") or 0
    cu = cw.get("current_usage") or {}
    used = sum(cu.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    if not size:
        return col("ctx ?", 90)
    k = lambda n: f"{n / 1_000_000:g}M" if n >= 1_000_000 else f"{round(n / 1000)}k"
    pct = 100 * used / size
    c = 32 if pct < 40 else (33 if pct < 45 else 31)
    return col(f"ctx {k(used) if used else '0k'}/{k(size)}", c)


def effort(d):
    e = (d.get("effort") or {}).get("level") if isinstance(d.get("effort"), dict) else None
    if not e:
        try:
            with open(os.path.join(CFG, "settings.json")) as f:
                e = json.load(f).get("effortLevel")
        except (OSError, ValueError):
            e = None
    return col(f"effort {e or '?'}", {"low": 90, "medium": 36, "high": 35, "xhigh": 31, "max": 31}.get(e, 37))


def mode(d):
    """Not in the status line payload, so read the last permissionMode the session log recorded."""
    tp = d.get("transcript_path")
    found = None
    if tp:
        try:
            with open(tp, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 1_500_000))
                hits = re.findall(rb'"permissionMode":"([A-Za-z]+)"', f.read())
                found = hits[-1].decode() if hits else None
        except OSError:
            pass
    if not found:
        try:
            with open(os.path.join(CFG, "settings.json")) as f:
                found = (json.load(f).get("permissions") or {}).get("defaultMode")
        except (OSError, ValueError):
            pass
    names = {"default": "ask", "acceptEdits": "accept edits", "plan": "plan", "auto": "auto",
             "bypassPermissions": "bypass", "dontAsk": "don't ask"}
    return col(f"mode {names.get(found, found or '?')}", 33 if found == "plan" else 36)


def refresh_prs(path):
    q = ('query{search(query:"is:pr is:open draft:false archived:false user:%s",type:ISSUE,first:100)'
         '{nodes{...on PullRequest{number mergeStateStatus repository{name}}}}}' % OWNER)
    try:
        r = subprocess.run(["gh", "api", "graphql", "-f", f"query={q}"], capture_output=True, text=True, timeout=25,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        nodes = json.loads(r.stdout)["data"]["search"]["nodes"] if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        nodes = None
    if nodes is None:
        atomic_write(path, json.dumps({"ok": False, "at": time.time()}))
        return
    ready = [f"{SHORT.get(n['repository']['name'], n['repository']['name'])}#{n['number']}"
             for n in nodes if n and n.get("mergeStateStatus") == "CLEAN"]
    # GitHub works merge state out lazily: UNKNOWN means "not computed yet", never "not ready"
    pending = sum(1 for n in nodes if n and n.get("mergeStateStatus") in (None, "UNKNOWN"))
    atomic_write(path, json.dumps({"ok": True, "at": time.time(), "ready": ready, "pending": pending}))


def prs():
    path = os.path.join(CACHE, "prs-ready.json")
    try:
        with open(path) as f:
            c = json.load(f)
    except (OSError, ValueError):
        c = None
    stale = not c or time.time() - c.get("at", 0) > (60 if c.get("pending") else PR_TTL)
    lock = path + ".lock"
    if stale and not (os.path.exists(lock) and time.time() - os.path.getmtime(lock) < 60):
        atomic_write(lock, str(os.getpid()))
        # refresh in the background so the status line never waits on GitHub
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "--refresh-prs"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, creationflags=0x08000000 if os.name == "nt" else 0)  # no console flash on Windows
    if not c:
        return col("PRs ready ...", 90)
    if not c.get("ok"):
        return col("PRs ready ?", 31)
    r, pend = c.get("ready", []), c.get("pending", 0)
    tail = f" (+{pend} checking)" if pend else ""
    if not r:
        return col(f"PRs ready 0{tail}", 33 if pend else 90)
    shown = " ".join(r[:4]) + (f" +{len(r) - 4}" if len(r) > 4 else "")
    return col(f"PRs ready {len(r)}: {shown}{tail}", 32)


def active_projects():
    now, seen = time.time(), set()
    for p in glob.glob(os.path.join(CFG, "projects", "*", "*.jsonl")):
        try:
            if now - os.path.getmtime(p) < ACTIVE_WINDOW:
                seen.add(os.path.basename(os.path.dirname(p)))
        except OSError:
            continue
    return col(f"active {len(seen)}", 32 if seen else 90)


def main():
    if sys.argv[1:] == ["--refresh-prs"]:
        path = os.path.join(CACHE, "prs-ready.json")
        try:
            refresh_prs(path)
        finally:
            try:
                os.remove(path + ".lock")
            except OSError:
                pass
        return
    raw = sys.stdin.read()
    try:
        d = json.loads(raw or "{}")
    except ValueError:
        d = {}
    side_caches(raw, d)
    model = (d.get("model") or {}).get("display_name") or "?"
    parts = [col(account(), 90), col(project(d), 36), context(d), model, effort(d), prs(), mode(d), active_projects()]
    sys.stdout.write(SEP.join(parts))


if __name__ == "__main__":
    main()
