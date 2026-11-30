#!/usr/bin/env python3
"""PreCompact hook: write a deterministic checkpoint before the context is compacted.

Why this exists: compaction (manual /compact, auto at the auto-compact window, or idle)
replaces the conversation with a lossy summary, and nothing durable survived it. This
writes what a resumed agent needs to re-find its place to
  ~/.local/state/session-checkpoints/<session_id>/<UTC-ts>.md  (+ latest.md symlink)
and hooks/SessionStart/compact_checkpoint_pointer.py points the post-compaction
session at it.

Contract: NEVER blocks compaction and never prints. Always exits 0, whatever the input,
and gives up on git work at a deadline so the hook finishes well inside 5 s. Prompts
pass through a secret filter: hooks/ has no shared redactor, so any line that looks
like credential material is dropped, not masked.

SESSION_CHECKPOINT_DIR overrides the root (tests use it).
"""
import concurrent.futures
import datetime
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.environ.get("SESSION_CHECKPOINT_DIR") or os.path.expanduser(
    "~/.local/state/session-checkpoints")
MAX_PROMPTS = 20
MAX_PROMPT_CHARS = 4000
DEADLINE = time.monotonic() + 2.8  # git budget; the transcript scan follows (~1 s at 200 MB)

# Credential MATERIAL, not the word "secret". Vendor prefixes mirror
# hooks/PreToolUse/cloud_secrets_gate.py VENDOR_TOKEN; the rest catch a value in an
# assignment, a bearer header, a JWT, or a password inside a connection string.
SECRET_LINE = re.compile(
    r"sk-ant-[A-Za-z0-9_-]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|sbp_[a-f0-9]{30,}|sb_secret_[A-Za-z0-9_-]{16,}"
    r"|dop_v1_[a-f0-9]{32,}|(?:sk|rk)_live_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{30,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@]{4,}@"
    r"|\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"
    r"|[A-Za-z0-9_]*(?:secret|token|passw(?:or)?d|api_?key|private_?key|access_?key)"
    r"[A-Za-z0-9_]*[\"']?\s*[:=]\s*[\"']?[^\s\"']{8,}",
    re.IGNORECASE,
)


def redact(text):
    out = []
    for line in text.splitlines():
        out.append("[line dropped: secret-shaped]" if SECRET_LINE.search(line) else line)
    return "\n".join(out)


def git(cwd, *args, timeout=1.5):
    left = DEADLINE - time.monotonic()
    if left <= 0.05:
        return None
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", cwd] + list(args), capture_output=True,
                           text=True, timeout=min(timeout, left))
    except Exception:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def status_count(cwd, untracked="normal"):
    out = git(cwd, "status", "--porcelain", "--untracked-files=" + untracked)
    return "unknown" if out is None else str(len(out.splitlines()))


def git_section(cwd):
    if not cwd or not os.path.isdir(cwd):
        return ["- cwd is not a readable directory; no git state recorded."]
    if git(cwd, "rev-parse", "--is-inside-work-tree") != "true":
        return ["- cwd is not inside a git work tree."]
    lines = ["- cwd: branch `%s`, HEAD `%s`, %s changed/untracked paths" % (
        git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or "unknown",
        git(cwd, "rev-parse", "--short", "HEAD") or "unknown",
        status_count(cwd))]
    porcelain = git(cwd, "worktree", "list", "--porcelain")
    if porcelain is None:
        return lines + ["- worktree list unavailable (git failed or deadline hit)."]
    worktrees, cur = [], {}
    for line in porcelain.splitlines() + [""]:
        if not line:
            if cur.get("worktree"):
                worktrees.append(cur)
            cur = {}
        else:
            key, _, val = line.partition(" ")
            cur[key] = val
    worktrees = [w for w in worktrees if w.get("HEAD") and "bare" not in w]
    # One call finds every commit not on origin across all heads; a head in that set
    # is ahead. Repos with 150+ worktrees made per-head calls blow the deadline.
    unpushed = git(cwd, "rev-list", *sorted({w["HEAD"] for w in worktrees}), "--not",
                   "--remotes=origin", timeout=2.0)
    if unpushed is None:
        return lines + ["- %d worktree(s) NOT checked (git failed or deadline hit); state unknown."
                        % len(worktrees)]
    unpushed = set(unpushed.split())
    ahead = [w for w in worktrees if w["HEAD"] in unpushed]

    def row(wt):
        n = git(cwd, "rev-list", "--count", wt["HEAD"], "--not", "--remotes=origin")
        branch = wt.get("branch", "(detached)").replace("refs/heads/", "")
        return "  - `%s` on `%s` @ `%s`: %s commit(s) not on origin, %s changed tracked paths" % (
            wt["worktree"], branch, wt["HEAD"][:9], n or "unknown", status_count(wt["worktree"], "no"))

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        rows = list(pool.map(row, ahead))
    lines.append("- worktrees with local commits not on origin: %d of %d" % (len(ahead), len(worktrees)))
    lines += rows
    unknown = sum("unknown" in r for r in rows)
    if unknown:
        lines.append("- %d of those rows have an unknown count or changed-path count (git failed or deadline hit)."
                     % unknown)
    return lines


def user_text(entry):
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return None
    msg = entry.get("message") or {}
    if msg.get("role", "user") != "user":
        return None
    content = msg.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    else:
        return None
    text = text.strip()
    if not text or text.startswith("<local-command-stdout>"):
        return None
    return text


def last_prompts(path):
    prompts = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"user"' not in line:  # cheap pre-filter; most lines are other roles
                continue
            try:
                text = user_text(json.loads(line))
            except Exception:
                continue
            if text:
                prompts.append(text)
                del prompts[:-MAX_PROMPTS]
    return prompts


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return
    if not isinstance(data, dict):
        return
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("session_id") or ""))[:80]
    if not sid:  # not a hook payload; write nothing rather than an orphan checkpoint
        return
    cwd = str(data.get("cwd") or "")
    trigger = str(data.get("trigger") or "unknown")
    transcript = str(data.get("transcript_path") or "")
    now = datetime.datetime.now(datetime.timezone.utc)

    body = ["# Pre-compaction checkpoint", "",
            "- session: `%s`" % sid,
            "- trigger: `%s`" % trigger,
            "- written: %s" % now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "- cwd: `%s`" % cwd, "", "## Git"]
    body += git_section(cwd)
    body += ["", "## Last %d user prompts (oldest first, secret-shaped lines dropped)" % MAX_PROMPTS]
    try:
        prompts = last_prompts(transcript)
    except Exception as exc:
        prompts = None
        body.append("- transcript unreadable (%s); prompts NOT recorded." % type(exc).__name__)
    if prompts is not None and not prompts:
        body.append("- transcript read; it holds no user-typed prompts.")
    for i, p in enumerate(prompts or [], 1):
        if len(p) > MAX_PROMPT_CHARS:
            p = p[:MAX_PROMPT_CHARS] + "\n[... %d more chars truncated]" % (len(p) - MAX_PROMPT_CHARS)
        body += ["", "### %d" % i, "", "~~~text", redact(p).replace("~~~", "~ ~ ~"), "~~~"]

    d = os.path.join(ROOT, sid)
    os.makedirs(d, mode=0o700, exist_ok=True)
    stem = now.strftime("%Y%m%dT%H%M%SZ")
    name, n = stem + ".md", 1
    while os.path.exists(os.path.join(d, name)):
        n += 1
        name = "%s-%d.md" % (stem, n)
    fd = os.open(os.path.join(d, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(body) + "\n")
    tmp = os.path.join(d, ".latest.%d" % os.getpid())
    os.symlink(name, tmp)
    os.replace(tmp, os.path.join(d, "latest.md"))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # stderr only; stdout stays empty and compaction proceeds
        sys.stderr.write("precompact checkpoint not written: %s\n" % type(exc).__name__)
    sys.exit(0)
