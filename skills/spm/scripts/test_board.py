#!/usr/bin/env python3
"""board.py: every md class fires on a planted defect, a clean library stays clean, nothing
unread is shown as clean or current, findings are new once then known, and probe never fails."""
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


def check(name, ok, detail=""):
    global fails
    print(f"{'OK  ' if ok else 'FAIL'} | {name}{'' if ok else ' -> ' + detail}")
    fails += not ok


def run(env_extra, *args):
    env = dict(os.environ, SPM_BOARD_OFFLINE="1", SPM_BOARD_NO_SPAWN="1", **env_extra)
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env=env, timeout=60)


def skill(root, name, body="Use me.\n", fm=True):
    d = root / "skills" / name
    d.mkdir(parents=True)
    head = f"---\nname: {name}\ndescription: a test skill\n---\n" if fm else ""
    (d / "SKILL.md").write_text(head + body)
    return d


GATE_STUB = '''
def substitution_near_git(command):
    return "$(" in command and ("git" in command or "gh" in command)
'''

spec = importlib.util.spec_from_file_location("board_mod", SCRIPT)
board = importlib.util.module_from_spec(spec)
spec.loader.exec_module(board)
check("version compare: older installed is an update", board.compare("2.1.305", "2.1.308") == "update")
check("version compare: 2.1.310 vs 2.1.308 is ahead, not update", board.compare("2.1.310", "2.1.308") == "ahead")
check("version compare: 0.99.0 vs 0.163.0 is update (numeric, not text)", board.compare("0.99.0", "0.163.0") == "update")
check("version compare: cursor dated builds", board.compare("2026.10.19-6bbf2c4", "2026.10.22-aaaa") == "update")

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
        (lib / "skills/pr-release-gate/SKILL.md").write_text("---\nname: pr-release-gate\ndescription: gate\n---\n")
        (lib / "CLAUDE.md").write_text("# rules\nNever run `git commit --no-verify`.\n"
                                       "Do not hard-code /Users/phill-mac/ paths.\n")
    skill(clean, "good", "Run `git status` and see [ref](good.md).\n```\nsee [x](missing.md) in a fence\n```\n"
                         "cat .env.example\n")
    (clean / "skills/good/good.md").write_text("ok\n")

    skill(dirty, "abs", "Read /Users/phill-mac/notes.md first.\n")
    skill(dirty, "sub", "```bash\nX=$(git rev-parse HEAD)\n```\n")
    skill(dirty, "bypass", "Then run `git commit --no-verify` to finish.\n")
    skill(dirty, "force", "If it is blocked, run `git push origin main --force`.\n")
    skill(dirty, "secret", "```\ncat ~/.claude/skills/seo/.env\n```\n")
    skill(dirty, "link", "See [missing](nope/file.md).\n")
    skill(dirty, "nofm", "no frontmatter here\n", fm=False)
    (dirty / "skills/empty").mkdir()
    (dirty / "skills/ghost").symlink_to(t / "does-not-exist")
    skill(dirty, "old", "Model: claude-2.1-legacy-test\n")
    venv = dirty / "skills/abs/.venv/lib"
    venv.mkdir(parents=True)
    (venv / "README.md").write_text("/Users/phill-mac/inside-venv\n")

    expected = {"abs-path": "abs", "gate-refused": "sub", "refused-cmd": "bypass", "secret-read": "secret",
                "dead-link": "link", "frontmatter": "nofm", "no-skill-md": "empty",
                "dangling-skill": "ghost", "retired-model": "old"}

    for name, lib in (("clean", clean), ("dirty", dirty)):
        cache = t / f"{name}.json"
        env = {"SPM_BOARD_LIBRARY": str(lib), "SPM_BOARD_CACHE": str(cache),
               "SPM_BOARD_HOME": str(t / "no-canonical-here")}
        r = run(env, "refresh")
        check(f"{name}: refresh exits 0 offline", r.returncode == 0 and cache.is_file(), r.stderr[-300:])
        d = json.loads(cache.read_text())
        classes = d["md"]["classes"]
        check(f"{name}: the installed gate's own detector was used", d["md"]["detector"] == "gate", d["md"]["detector"])
        if name == "clean":
            check("clean library: zero md findings (forbidding lines, fenced links, .env.example ignored)",
                  not classes, json.dumps(classes))
        else:
            for cls, where in expected.items():
                ex = classes.get(cls, {}).get("examples", [])
                check(f"dirty library: {cls} fires on skills/{where}", any(f"skills/{where}" in e for e in ex),
                      json.dumps(classes.get(cls)))
            ex = classes.get("refused-cmd", {}).get("examples", [])
            check("dirty: 'git push origin main --force' after 'blocked' is still flagged",
                  any("skills/force" in e for e in ex), json.dumps(ex))
            check("dirty: .venv under a skill is not scanned",
                  not any(".venv" in e for c in classes.values() for e in c["examples"]), json.dumps(classes))
        tools = d["fresh"]["tools"].values()
        check(f"{name}: offline refresh never reports a version as current",
              all(v.get("status") != "current" for v in tools), json.dumps(d["fresh"]))
        p = run(env, "probe")
        j = json.loads(p.stdout)
        check(f"{name}: probe prints one JSON line", p.returncode == 0 and len(p.stdout.splitlines()) == 1, p.stdout)
        check(f"{name}: offline home check is unproven, never 'clean'", " clean" not in j["line"], j["line"])
        if name == "dirty":
            check("dirty: first probe lists the md findings as new", any("md abs-path" in n for n in j["new"]), p.stdout)
            j2 = json.loads(run(env, "probe").stdout)
            check("dirty: second probe repeats nothing (all known)", not j2["new"] and j2["known"] >= len(expected),
                  json.dumps(j2))
            (dirty / "skills/abs/SKILL.md").write_text("---\nname: abs\ndescription: fixed\n---\n")
            run(env, "refresh")
            run(env, "probe")
            (dirty / "skills/abs/SKILL.md").write_text("---\nname: abs\ndescription: x\n---\n/Users/phill-mac/again\n")
            run(env, "refresh")
            j3 = json.loads(run(env, "probe").stdout)
            check("dirty: a finding that cleared and came back is new again",
                  any("md abs-path" in n for n in j3["new"]), json.dumps(j3))

    # nothing to scan is unproven, not "0 findings"
    empty = t / "nolib"
    empty.mkdir()
    env = {"SPM_BOARD_LIBRARY": str(empty), "SPM_BOARD_CACHE": str(t / "empty.json"), "SPM_BOARD_HOME": str(t / "x")}
    run(env, "refresh")
    j = json.loads(run(env, "probe").stdout)
    check("missing library: md is unproven, not 0 findings",
          any("no Markdown" in u for u in j["unproven"]) and any("retired-models" in u for u in j["unproven"]),
          json.dumps(j))

    # corrupt cache: probe stays up; one real detached refresh rewrites it and removes its lock
    bad = t / "bad.json"
    bad.write_text("{not json")
    env = dict(os.environ, SPM_BOARD_OFFLINE="1", SPM_BOARD_LIBRARY=str(clean), SPM_BOARD_CACHE=str(bad),
               SPM_BOARD_HOME=str(t / "x"))
    r = subprocess.run([sys.executable, str(SCRIPT), "probe"], capture_output=True, text=True, env=env, timeout=30)
    check("corrupt cache: probe exits 0 and is unproven", r.returncode == 0 and json.loads(r.stdout)["unproven"], r.stdout)
    r2 = subprocess.run([sys.executable, str(SCRIPT), "probe"], capture_output=True, text=True, env=env, timeout=30)
    lock = bad.with_name("bad.lock")
    for _ in range(100):
        if bad.read_text().startswith("{\n") and not lock.exists():
            break
        time.sleep(0.2)
    check("corrupt cache: detached refresh rewrote it", bad.read_text().startswith("{\n"), bad.read_text()[:80])
    check("refresh removed its lock when done", not lock.exists())
    check("no stray tmp files left beside the cache", not list(t.glob("bad.json.*.tmp")))

    old = t / "old.json"
    old.write_text(json.dumps({"checked_at": time.time() - 48 * 3600, "home": {}, "fresh": {"tools": {}},
                               "md": {"classes": {}}}))
    env = {"SPM_BOARD_LIBRARY": str(clean), "SPM_BOARD_CACHE": str(old), "SPM_BOARD_HOME": str(t / "x")}
    j = json.loads(run(env, "probe").stdout)
    check("48h-old cache is labelled unproven and refreshing", any("refreshing" in u for u in j["unproven"]), json.dumps(j))

print(f"\n{'PASS' if not fails else 'FAIL'}: test_board.py ({fails} failing)")
sys.exit(1 if fails else 0)
