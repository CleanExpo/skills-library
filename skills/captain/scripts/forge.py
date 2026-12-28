#!/usr/bin/env python3
"""Forge: which open pull requests can land together, in what order, and which really clash.

  forge.py OWNER/REPO [--near LOCAL_CLONE] [--json]

Works in memory from GitHub's own commits. It never merges, pushes, comments or marks anything ready.
The answer is a plan, not a pass: every pull request still needs its own checks and review.
"""
from __future__ import annotations
import argparse, collections, json, os, re, subprocess, sys, tempfile, time
from pathlib import Path

LIMIT = 600     # seconds any one command may take
GENERATED = re.compile(r"(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock)$")


def run(*cmd, cwd=None, ok=(0,), env=None):
    env = {**(env or os.environ), "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}       # never wait for a password
    try: p = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True, env=env, timeout=LIMIT)
    except subprocess.TimeoutExpired: raise RuntimeError(f"{' '.join(map(str, cmd[:3]))} did not finish in {LIMIT} seconds")
    if p.returncode not in ok:
        said = re.sub(r"://[^/@\s]+@", "://", (p.stderr or p.stdout).strip()[-300:])
        raise RuntimeError(f"{' '.join(map(str, cmd[:3]))} failed, exit {p.returncode}: {said}")
    return p


# ---------- merge train ----------

def try_merge(git, base: str, head: str):
    """(tree, []) when it merges cleanly, (None, files) when it does not. Works in memory; touches no checkout."""
    p = git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", base, head, ok=(0, 1))
    parts = p.stdout.split("\0")
    return (parts[0], []) if p.returncode == 0 else (None, sorted({x for x in parts[1:] if x}))


def plan(git, main: str, prs: list) -> dict:
    """prs: [{number, head, title, draft}]. Smallest first: small ones land, large ones move once, not many times."""
    rows = []
    for p in prs:
        if git("merge-base", "--is-ancestor", p["head"], main, ok=(0, 1)).returncode == 0:
            rows.append({**p, "state": "already in main", "files": [], "clash": []}); continue
        files = sorted({f for b in git("merge-base", "--all", main, p["head"]).stdout.split()
                        for f in git("diff", "--name-only", "-z", b, p["head"]).stdout.split("\0") if f})
        tree, clash = try_merge(git, main, p["head"])
        if tree and tree == git("rev-parse", main + "^{tree}").stdout.strip():
            rows.append({**p, "state": "changes nothing", "files": files, "clash": []}); continue
        rows.append({**p, "state": "clean" if tree else "lockfile only" if clash and all(GENERATED.search(f) for f in clash) else "clashes with main",
                     "files": files, "clash": clash})
    tip, train = main, []
    for r in sorted((r for r in rows if r["state"] == "clean"), key=lambda r: (len(r["files"]), r["number"])):
        tree, clash = try_merge(git, tip, r["head"])
        if tree:
            # One parent, like GitHub's squash button: work built on top of this pull request loses the shared history.
            tip = git("commit-tree", tree, "-p", tip, "-m", f"train {r['number']}").stdout.strip()
            train.append(r["number"])
        else:
            mine = set(clash)
            r["state"], r["clash"] = "after others", clash
            r["after"] = [q["number"] for q in rows if q["number"] in train and mine & set(q["files"])]
            r["after"] = r["after"] or [q["number"] for q in rows if q["number"] in train and
                                        git("merge-base", "--is-ancestor", q["head"], r["head"], ok=(0, 1)).returncode == 0]
    hot = collections.Counter(f for r in rows for f in r["clash"])
    return dict(train=train, rows=rows, hot=hot.most_common(8))


def train(repo: str, near: Path | None, tries: int = 3) -> dict:
    """Plan again if main or any pull request moved meanwhile. A plan for yesterday's code is worse than none."""
    url = f"https://github.com/{repo}.git"
    def look():
        prs = json.loads(run("gh", "pr", "list", "-R", repo, "--state", "open", "--limit", "500", "--json", "number,headRefOid,title,isDraft,baseRefName").stdout)
        if len(prs) >= 500: raise RuntimeError("500 or more open pull requests: the list may be cut short")
        main = run("git", "ls-remote", url, "refs/heads/main").stdout.split()
        if not main: raise RuntimeError(f"{repo} has no main branch to plan against")
        return main[0], sorted(prs, key=lambda p: p["number"])
    with tempfile.TemporaryDirectory(prefix="forge-train-") as tmp:
        run("git", "init", "-q", "--bare", tmp)
        if near:   # borrow objects already on this machine, so only new commits are downloaded
            objects = run("git", "rev-parse", "--path-format=absolute", "--git-path", "objects", cwd=near).stdout.strip()
            (Path(tmp) / "objects/info/alternates").write_text(objects + "\n")
        env = {**os.environ, **{f"GIT_{w}_{k}": v for w in ("AUTHOR", "COMMITTER") for k, v in (("NAME", "forge"), ("EMAIL", "forge@local"))}}
        git = lambda *a, ok=(0,): run("git", "-C", tmp, *a, ok=ok, env=env)
        seen = look()
        for _ in range(tries):
            main, every = seen; prs = [p for p in every if p["baseRefName"] == "main"]
            git("fetch", "-q", "--no-tags", url, main, *[p["headRefOid"] for p in prs])
            out = plan(git, main, [dict(number=p["number"], title=p["title"], draft=p["isDraft"], head=p["headRefOid"]) for p in prs])
            now = look()
            if now == seen: return dict(repo=repo, main=main, other_base=[p["number"] for p in every if p["baseRefName"] != "main"], **out)
            seen = now
    raise RuntimeError(f"{repo} kept changing while it was read: run it again")


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("repo"); a.add_argument("--near", type=Path); a.add_argument("--json", action="store_true")
    o = a.parse_args(argv)
    r = train(o.repo, o.near)
    drafts = r["drafts"] = [x["number"] for x in r["rows"] if x["number"] in r["train"] and x["draft"]]
    if o.json: print(json.dumps(r, indent=1)); return 0
    count = collections.Counter(x["state"] for x in r["rows"])
    print(f"{r['repo']} at main {r['main'][:10]}, read at {time.strftime('%H:%M:%S')}: {len(r['rows'])} open. " + ", ".join(f"{n} {k}" for k, n in count.most_common()))
    if r["other_base"]: print("Not built on main, so not planned:", " ".join(f"#{n}" for n in r["other_base"]))
    print("Can land together, in this order one at a time (each still needs its own checks and review):", " ".join(f"#{n}" for n in r["train"]) or "none")
    if drafts: print("Of those, still drafts, so not yet landable:", " ".join(f"#{n}" for n in drafts))
    for x in r["rows"]:
        if x["state"] not in ("clean",):
            extra = f" (after {', '.join('#%d' % n for n in x['after'])})" if x.get("after") else ""
            print(f"  #{x['number']} {x['state']}{extra}: {', '.join(x['clash'][:3])}{' and more' if len(x['clash']) > 3 else ''}")
    if r["hot"]: print("Files behind the most clashes:", "; ".join(f"{f} ({n})" for f, n in r["hot"] if n > 1) or "none shared")
    return 0


if __name__ == "__main__":
    try: sys.exit(main())
    except (RuntimeError, ValueError, OSError) as e: print(f"UNKNOWN: {e}", file=sys.stderr); sys.exit(2)
