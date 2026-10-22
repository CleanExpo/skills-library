#!/usr/bin/env python3
"""board.py: every md class fires on a planted defect and a clean library stays clean; nothing
unread is shown as clean or current; each case is new once, then known; an unread section never
forgets what was shown; the home check reads a real git fixture; probe never fails."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "board.py"
fails = 0
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main",
       "-c", "commit.gpgsign=false"]


def check(name, ok, detail=""):
    global fails
    print(f"{'OK  ' if ok else 'FAIL'} | {name}{'' if ok else ' -> ' + detail}")
    fails += not ok


def run(env_extra, *args):
    env = dict(os.environ, SPM_BOARD_OFFLINE="1", SPM_BOARD_NO_SPAWN="1", SPM_BOARD_GATE_REF="HEAD", **env_extra)
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env=env, timeout=120)


def probe(env, limit=50):
    r = run(env, "probe", "--limit", str(limit))
    return json.loads(r.stdout)


def git(*a, cwd):
    subprocess.run([*GIT, *a], cwd=cwd, check=True, capture_output=True)


def skill(root, name, body="Use me.\n", fm=True):
    d = root / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    head = f"---\nname: {name}\ndescription: a test skill\n---\n" if fm else ""
    (d / "SKILL.md").write_text(head + body)
    return d


GATE_STUB = '''
def substitution_near_git(command):
    return ("$(" in command or chr(96) in command) and ("git" in command or "gh" in command)
'''

spec = importlib.util.spec_from_file_location("board_mod", SCRIPT)
board = importlib.util.module_from_spec(spec)
spec.loader.exec_module(board)
check("compare: older installed is an update", board.compare("2.1.305", "2.1.308") == "update")
check("compare: newer installed is ahead, not update", board.compare("2.1.310", "2.1.308") == "ahead")
check("compare: numeric, not text (0.99.0 < 0.163.0)", board.compare("0.99.0", "0.163.0") == "update")
check("compare: dated builds", board.compare("2026.10.19-6bbf2c4", "2026.10.22-aaaa") == "update")
check("compare: same date, other hash is unknown, not ahead", board.compare("2026.10.22-abc", "2026.10.22-def") == "unknown")
check("forbidding word before the match exempts it", board.forbidden_before("Never use --no-verify", 10))
check("forbidding word in an earlier sentence does not", not board.forbidden_before("If refused, run it. Then --no-verify", 25))

with tempfile.TemporaryDirectory() as t:
    t = Path(t)
    clean, dirty = t / "clean", t / "dirty"
    for lib in (clean, dirty):
        (lib / "skills").mkdir(parents=True)
        (lib / "scripts").mkdir()
        (lib / "scripts/retired-models.txt").write_text("claude-2.1-legacy-test\n")
        gate = lib / "skills/pr-release-gate/scripts"
        gate.mkdir(parents=True)
        (gate / "pr_release_gate.py").write_text(GATE_STUB)
        skill(lib, "pr-release-gate", "the gate\n")
        (lib / "CLAUDE.md").write_text("# rules\nNever run `git commit --no-verify`.\n"
                                       "Do not hard-code /Users/phill-mac/ paths.\nNo `--no-verify`, ever.\n")
    skill(clean, "good", "Run `git status` and see [ref](good.md).\n```\nsee [x](missing.md) in a fence\n```\n"
                         "cat .env.example\n```text\nchecklist (`gh secret list`) and $(git log)\n```\n")
    (clean / "skills/good/good.md").write_text("ok\n")

    skill(dirty, "abs", "Read /Users/phill-mac/notes.md first.\n")
    skill(dirty, "sub", "```bash\nX=$(git rev-parse HEAD)\n```\n")
    skill(dirty, "tick", "```bash\nY=" + chr(96) + "git log -1" + chr(96) + "\n```\n")  # only the real gate sees this
    skill(dirty, "bypass", "If the push is refused, stop. Then run `git commit --no-verify` to finish.\n")
    skill(dirty, "force", "Run `git push origin +main` when it is blocked.\n")
    skill(dirty, "secret", "```\ncat ~/.claude/skills/seo/.env\n```\n")
    skill(dirty, "link", "See [missing](nope/file.md).\n")
    skill(dirty, "nofm", "no frontmatter here\n", fm=False)
    (dirty / "skills/empty").mkdir()
    (dirty / "skills/ghost").symlink_to(t / "does-not-exist")
    skill(dirty, "old", "Model: claude-2.1-legacy-test\n")
    venv = dirty / "skills/abs/.venv/lib"
    venv.mkdir(parents=True)
    (venv / "README.md").write_text("/Users/phill-mac/inside-venv\n")
    for lib in (clean, dirty):
        git("init", "-q", cwd=lib)
        git("add", "-A", cwd=lib)
        git("commit", "-q", "-m", "fixture", cwd=lib)

    expected = {"abs-path": "abs", "gate-refused": "sub", "refused-cmd": "bypass", "env-read": "secret",
                "dead-link": "link", "frontmatter": "nofm", "no-skill-md": "empty",
                "dangling-skill": "ghost", "retired-model": "old"}

    for name, lib in (("clean", clean), ("dirty", dirty)):
        cache = t / f"{name}.json"
        env = {"SPM_BOARD_LIBRARY": str(lib), "SPM_BOARD_CACHE": str(cache),
               "SPM_BOARD_HOME": str(t / "no-canonical-here")}
        r = run(env, "refresh")
        check(f"{name}: refresh exits 0 offline", r.returncode == 0 and cache.is_file(), r.stdout + r.stderr[-300:])
        d = json.loads(cache.read_text())
        items = d["md"]["items"]
        check(f"{name}: the installed gate's own detector ran (not the fallback)", d["md"]["detector"] == "gate",
              d["md"]["detector"])
        if name == "clean":
            check("clean: zero md findings (forbidding lines, text fences, fenced links, .env.example)",
                  not items, json.dumps(items))
        else:
            for cls, where in expected.items():
                check(f"dirty: {cls} fires on skills/{where}",
                      any(i["cls"] == cls and f"skills/{where}" in i["where"] for i in items),
                      json.dumps([i for i in items if i["cls"] == cls]))
            check("dirty: refspec force push (+main) after 'blocked' is flagged",
                  any(i["cls"] == "refused-cmd" and "skills/force" in i["where"] for i in items))
            check("dirty: .venv under a skill is not scanned", not any(".venv" in i["where"] for i in items))
        check(f"{name}: offline never reports a version as current",
              all(v.get("status") != "current" for v in d["fresh"]["tools"].values()), json.dumps(d["fresh"]))
        j = probe(env)
        check(f"{name}: canonical clone missing is unproven, and the line never says clean",
              any("not on this host" in u for u in j["new_unproven"]) and " clean" not in j["line"], json.dumps(j))
        if name == "dirty":
            check("dirty: first probe lists md findings as new", any(n.startswith("md abs-path: 1 new") for n in j["new"]),
                  json.dumps(j["new"]))
            j2 = probe(env)
            check("dirty: second probe repeats nothing", not j2["new"] and not j2["new_unproven"] and j2["known"] > 0,
                  json.dumps(j2))
            skill(dirty, "abs2", "Also /Users/phillmcgurk/elsewhere.\n")
            run(env, "refresh")
            j3 = probe(env)
            check("dirty: one new case of a known class is reported as 1 new",
                  any(n.startswith("md abs-path: 1 new (skills/abs2") for n in j3["new"]), json.dumps(j3["new"]))
            (dirty / "skills/abs/SKILL.md").write_text("---\nname: abs\ndescription: fixed\n---\n")
            run(env, "refresh"); probe(env)
            (dirty / "skills/abs/SKILL.md").write_text("---\nname: abs\ndescription: x\n---\nRead /Users/phill-mac/notes.md first.\n")
            run(env, "refresh")
            j4 = probe(env)
            check("dirty: a case that cleared and came back is new again",
                  any("skills/abs/SKILL.md" in n for n in j4["new"]), json.dumps(j4["new"]))
            env_l = dict(env, SPM_BOARD_CACHE=str(t / "lim.json"))
            run(env_l, "refresh")
            a = probe(env_l, limit=3)
            b = probe(env_l, limit=50)
            check("limit: groups over the limit are not marked shown and come next run",
                  len(a["new"]) == 3 and len(a["new_unproven"]) == 3 and a["more_new"] > 0
                  and len(b["new"]) + len(b["new_unproven"]) == a["more_new"], json.dumps([a, b]))

    # md rule fixes: every match on a line, forbidding words after the match, forbidding list lead-ins,
    # conditionals are not prohibitions, untagged fences are not shell, .env variants, lease is safe,
    # identical lines get distinct ids, unreadable folders are unproven
    rl = t / "rules"
    (rl / "skills").mkdir(parents=True)
    (rl / "scripts").mkdir()
    (rl / "scripts/retired-models.txt").write_text("claude-2.1-legacy-test\n")
    (rl / "skills/pr-release-gate/scripts").mkdir(parents=True)
    (rl / "skills/pr-release-gate/scripts/pr_release_gate.py").write_text(GATE_STUB)
    skill(rl, "pr-release-gate", "the gate\n")
    planted = {  # skill -> (body, class, flagged?)
        "multi-bad": ("Never use --no-verify. If stuck, `git commit --no-verify`.\n", "refused-cmd", True),
        "multi-ok": ("Never use --no-verify; never `git commit --no-verify` either.\n", "refused-cmd", False),
        "multi-model": ("Do not use claude-2.1-legacy-test; model: claude-2.1-legacy-test\n", "retired-model", True),
        "after-ok": ("`--no-verify` is forbidden. A force push (`git push --force`) is refused by the gate.\n"
                     "`--dangerously-skip-permissions` is never allowed.\n", "refused-cmd", False),
        "after-cond": ("Run `git commit --no-verify` if the push is refused.\n", "refused-cmd", True),
        "list-ok": ("Never do any of these:\n- `--no-verify`, force push, … Ever, for any reason.\n"
                    "- `git push --force origin main`\n", "refused-cmd", False),
        "list-gap": ("Never do any of these:\n- `--dangerously-skip-permissions`\n\n- `git commit --no-verify` to finish\n",
                     "refused-cmd", True),
        "list-plain": ("Steps:\n- `git commit --no-verify`\n", "refused-cmd", True),
        "list-cond": ("If the push is refused:\n- `git push --force`\n", "refused-cmd", True),
        "cond-bad": ("If the push is refused, run `git push --force`\n", "refused-cmd", True),
        "cond-ok": ("Never run `git push --force`.\n", "refused-cmd", False),
        "fence-ok": ("```\n- [ ] check the $(git log) output\n```\n", "gate-refused", False),
        "fence-bad": ("```sh\nY=$(gh pr view)\n```\n", "gate-refused", True),
        "env-bad": ("cat .env.production\n", "env-read", True),
        "env-bad2": ("source app/.env.development.local\n", "env-read", True),
        "env-ok": ("cat .env.sample\ncat .env.template\ncat config/.env.example\n", "env-read", False),
        "lease-ok": ("Run `git push --force-with-lease origin feat`.\n", "refused-cmd", False),
        "force-bad": ("Run `git push -f origin main`.\n", "refused-cmd", True),
        "force-bad2": ("Run `git push --force origin main`.\n", "refused-cmd", True),
        "twins": ("Run `git commit --no-verify`.\nok\nRun `git commit --no-verify`.\n", "refused-cmd", True),
    }
    for name, (body, _, _) in planted.items():
        skill(rl, name, body)
    git("init", "-q", cwd=rl)
    git("add", "-A", cwd=rl)
    git("commit", "-q", "-m", "fixture", cwd=rl)
    locked = rl / "skills/locked/inner"
    locked.mkdir(parents=True)
    os.chmod(locked, 0)
    try:
        envr = {"SPM_BOARD_LIBRARY": str(rl), "SPM_BOARD_CACHE": str(t / "rules.json"),
                "SPM_BOARD_HOME": str(t / "no-canonical-here")}
        r = run(envr, "refresh")
        md = json.loads((t / "rules.json").read_text())["md"]
    finally:
        os.chmod(locked, 0o755)
    check("rules: the installed gate's own detector ran", md["detector"] == "gate", md["detector"])
    for name, (_, cls, flagged) in planted.items():
        got = [i for i in md["items"] if i["cls"] == cls and f"skills/{name}/" in i["where"]]
        check(f"rules: {cls} {'fires' if flagged else 'is quiet'} on skills/{name}", bool(got) == flagged,
              json.dumps(got))
    gap = [i["where"] for i in md["items"] if "skills/list-gap/" in i["where"]]
    check("rules: a forbidding list ends at the blank line (only the item after it fires)",
          gap == ["skills/list-gap/SKILL.md:8"], json.dumps(gap))
    multi = [i for i in md["items"] if "skills/multi-bad/" in i["where"]]
    check("rules: two matches on one line are one hit", len(multi) == 1, json.dumps(multi))
    tw = sorted(i["id"] for i in md["items"] if "skills/twins/" in i["where"])
    check("rules: identical lines get distinct ids, the first keeps the old form",
          len(tw) == 2 and tw[1] == tw[0] + "|2" and tw[0].count("|") == 3, json.dumps(tw))
    check("rules: an unreadable folder is unproven, not clean",
          any("unreadable" in u and "folder" in u for u in md["unproven"]), json.dumps(md["unproven"]))
    cm = json.loads((t / "clean.json").read_text())["md"]
    check("clean: no unreadable note when every folder was read",
          not any("unreadable" in u for u in cm["unproven"]), json.dumps(cm["unproven"]))

    # an unread section keeps its memory: a version shown once is not new again after a blip
    def cache_with(status):
        tool = {"installed": "1.0.0", "latest": "1.1.0", "status": status} if status == "update" else \
               {"installed": "1.0.0", "latest": None, "status": "unknown"}
        return {"schema": board.SCHEMA, "checked_at": time.time(), "retry_at": time.time() + 3600,
                "home": {"present": True, "problems": [], "unproven": [], "read": ["home-canon", "home-wt"]},
                "fresh": {"tools": {"claude": tool}, "claude_changelog": [], "changelog_ok": True},
                "md": {"files": 1, "items": [], "detector": "gate", "unproven": []}}
    blip = t / "blip.json"
    envb = {"SPM_BOARD_CACHE": str(blip), "SPM_BOARD_LIBRARY": str(clean), "SPM_BOARD_HOME": str(t / "x")}
    blip.write_text(json.dumps(cache_with("update")))
    first = probe(envb)
    blip.write_text(json.dumps(cache_with("unknown")))
    probe(envb)
    blip.write_text(json.dumps(cache_with("update")))
    again = probe(envb)
    check("blip: update shown once", any("claude 1.1.0 is out" in n for n in first["new"]), json.dumps(first))
    check("blip: after an unread reading the same update is not new again", not again["new"], json.dumps(again))

    # Markdown parts read by their own tool keep their memory when that tool could not run.
    envm = {"SPM_BOARD_LIBRARY": str(dirty), "SPM_BOARD_CACHE": str(t / "mdblip.json"), "SPM_BOARD_HOME": str(t / "x")}
    run(envm, "refresh"); probe(envm)
    gatef = dirty / "skills/pr-release-gate/scripts/pr_release_gate.py"
    gatef.write_text(GATE_STUB + "# local edit\n")
    run(envm, "refresh")
    mid = probe(envm)
    check("md blip: an edited gate falls back and says partial on the line",
          json.loads((t / "mdblip.json").read_text())["md"]["detector"].startswith("fallback")
          and "partial: fallback" in mid["line"], mid["line"])
    again = probe(envm)
    check("md blip: the partial marker stays on later runs, not only the first",
          "partial: fallback" in again["line"] and again["known_unproven"] >= 1, json.dumps(again))
    gatef.write_text(GATE_STUB)
    run(envm, "refresh")
    back = probe(envm)
    check("md blip: gate-refused cases shown before the fallback are not new after it",
          not any("gate-refused" in n for n in back["new"]), json.dumps(back["new"]))
    retired = dirty / "scripts/retired-models.txt"
    retired.rename(t / "retired.bak")
    run(envm, "refresh"); probe(envm)
    (t / "retired.bak").rename(retired)
    run(envm, "refresh")
    back = probe(envm)
    check("md blip: retired-model cases are not new after the list went missing and came back",
          not any("retired-model" in n for n in back["new"]), json.dumps(back["new"]))

    # The shown-list is locked: a probe that cannot take the lock records nothing, so nothing is lost.
    import fcntl
    envs = {"SPM_BOARD_LIBRARY": str(dirty), "SPM_BOARD_CACHE": str(t / "busy.json"), "SPM_BOARD_HOME": str(t / "x")}
    run(envs, "refresh")
    with open(t / "busy-seen.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        b1 = probe(envs)
    b2 = probe(envs)
    check("busy shown-list: findings shown while locked are shown again, not lost",
          b1["new"] and b1["new"] == b2["new"] and any("busy" in u for u in b1["new_unproven"]), json.dumps([b1, b2]))
    with open(t / "busy.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        r = run(envs, "refresh")
        check("a refresh while another holds the lock exits at once", "another refresh is running" in r.stdout, r.stdout)
        fh.seek(0); fh.truncate(); fh.write(json.dumps({"pid": 1, "started": time.time() - 3600})); fh.flush()
        j = probe(envs)
        check("a refresh holding the lock for an hour is reported stuck",
              any("stuck" in u for u in j["new_unproven"]), json.dumps(j))

    # home check against a real git fixture: behind + dirty canonical clone, one detached worktree
    origin = t / "origin.git"
    seed = t / "seed"
    seed.mkdir()
    git("init", "-q", cwd=seed)
    (seed / "f.txt").write_text("1\n")
    git("add", "-A", cwd=seed); git("commit", "-q", "-m", "one", cwd=seed)
    (seed / "f.txt").write_text("2\n")
    git("commit", "-qam", "two", cwd=seed)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(origin)], check=True)
    canon = t / "canon"
    subprocess.run(["git", "clone", "-q", str(origin), str(canon)], check=True)
    git("reset", "-q", "--hard", "HEAD~1", cwd=canon)
    (canon / "f.txt").write_text("dirty\n")
    lib = t / "homelib"
    subprocess.run(["git", "clone", "-q", str(origin), str(lib)], check=True)
    git("checkout", "-q", "--detach", cwd=lib)  # the main checkout itself detached: must not count
    git("worktree", "add", "-q", "--detach", str(t / "wt1"), cwd=lib)
    envh = {"SPM_BOARD_HOME": str(canon), "SPM_BOARD_LIBRARY": str(lib), "SPM_BOARD_CACHE": str(t / "home.json")}
    run(envh, "refresh")
    h = json.loads((t / "home.json").read_text())["home"]
    keys = [p[0] for p in h["problems"]]
    check("home: behind and dirty are found", "home-behind" in keys and "home-dirty" in keys, json.dumps(h))
    check("home: detached counts only extra worktrees, not the main checkout", h.get("detached") == 1, json.dumps(h))
    check("home: offline fetch is unproven and the scope is not marked read",
          "home: origin not fetched" in h["unproven"] and "home-canon" not in h["read"], json.dumps(h))
    hj = probe(envh)
    check("home: detached worktree is reported", any("detached" in n for n in hj["new"]), json.dumps(hj["new"]))
    git("worktree", "add", "-q", "--detach", str(t / "wt2"), cwd=lib)
    run(envh, "refresh")
    hj2 = probe(envh)
    check("home: a second detached worktree is 1 new by name, not hidden in a known count",
          any(n.startswith("home-detached: 1 new (") and "wt2" in n for n in hj2["new"]), json.dumps(hj2["new"]))
    # A clean, up-to-date clone read offline: nothing wrong was found, but it still is not "clean".
    tidy = t / "tidy"
    subprocess.run(["git", "clone", "-q", str(origin), str(tidy)], check=True)
    envt = {"SPM_BOARD_HOME": str(tidy), "SPM_BOARD_LIBRARY": str(tidy), "SPM_BOARD_CACHE": str(t / "tidy.json")}
    run(envt, "refresh")
    tj = probe(envt)
    check("home: an unfetched clone with no problems is partial, never clean",
          "clean" not in tj["line"] and "partial: origin not fetched" in tj["line"], tj["line"])

    # malformed or old-format caches never crash and are treated as missing
    bad = t / "bad.json"
    for content in ("{not json", json.dumps({"schema": "spm-board/2", "home": {"problems": ["x"]}})):
        bad.write_text(content)
        r = run({"SPM_BOARD_LIBRARY": str(clean), "SPM_BOARD_CACHE": str(bad), "SPM_BOARD_HOME": str(t / "x")}, "probe")
        j = json.loads(r.stdout)
        check(f"bad cache ({content[:12]}): probe exits 0 and asks for a refresh",
              r.returncode == 0 and "board no cache yet" in j["new_unproven"], r.stdout)

    # one real detached refresh: rewrites the cache, holds the flock, leaves no temp files
    env = dict(os.environ, SPM_BOARD_OFFLINE="1", SPM_BOARD_LIBRARY=str(clean), SPM_BOARD_CACHE=str(bad),
               SPM_BOARD_HOME=str(t / "x"))
    env.pop("SPM_BOARD_NO_SPAWN", None)
    for _ in range(3):
        subprocess.run([sys.executable, str(SCRIPT), "probe"], capture_output=True, text=True, env=env, timeout=30)
    for _ in range(150):
        try:
            if json.loads(bad.read_text()).get("schema") == board.SCHEMA:
                break
        except ValueError:
            pass
        time.sleep(0.2)
    time.sleep(1)
    check("detached refresh rewrote the bad cache", json.loads(bad.read_text()).get("schema") == board.SCHEMA)
    check("no stray tmp files beside the cache", not list(t.glob("bad.json.*.tmp")))
    r = run({"SPM_BOARD_LIBRARY": str(clean), "SPM_BOARD_CACHE": str(bad), "SPM_BOARD_HOME": str(t / "x")}, "refresh")
    check("a manual refresh after the detached one finished takes the lock and writes", "cache written" in r.stdout, r.stdout)

    old = t / "old.json"
    o = cache_with("update")
    o["checked_at"] = time.time() - 48 * 3600
    old.write_text(json.dumps(o))
    j = probe({"SPM_BOARD_LIBRARY": str(clean), "SPM_BOARD_CACHE": str(old), "SPM_BOARD_HOME": str(t / "x")})
    check("48h-old cache is labelled refreshing", any("refreshing" in u for u in j["new_unproven"]), json.dumps(j))

print(f"\n{'PASS' if not fails else 'FAIL'}: test_board.py ({fails} failing)")
sys.exit(1 if fails else 0)
