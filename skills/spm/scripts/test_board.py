#!/usr/bin/env python3
"""board.py: every md class fires on a planted defect, a clean library stays clean,
summary/probe never fail, and refresh runs offline under SPM_BOARD_OFFLINE=1."""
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
    env = dict(os.environ, SPM_BOARD_OFFLINE="1", **env_extra)
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env=env, timeout=60)


def skill(root, name, body="Use me.\n", fm=True):
    d = root / "skills" / name
    d.mkdir(parents=True)
    head = f"---\nname: {name}\ndescription: a test skill\n---\n" if fm else ""
    (d / "SKILL.md").write_text(head + body)
    return d


with tempfile.TemporaryDirectory() as t:
    t = Path(t)
    clean, dirty = t / "clean", t / "dirty"
    for lib in (clean, dirty):
        (lib / "skills").mkdir(parents=True)
        (lib / "CLAUDE.md").write_text("# rules\nNever run `git commit --no-verify`.\n")
    skill(clean, "good", "Run `git status` and see [ref](good.md).\n")
    (clean / "skills/good/good.md").write_text("ok\n")

    skill(dirty, "abs", "Read /Users/phill-mac/notes.md first.\n")
    skill(dirty, "sub", "```bash\nX=$(git rev-parse HEAD)\n```\n")
    skill(dirty, "bypass", "Then run `git commit --no-verify` to finish.\n")
    skill(dirty, "secret", "```\ncat ~/.claude/skills/seo/.env\n```\n")
    skill(dirty, "link", "See [missing](nope/file.md).\n")
    skill(dirty, "nofm", "no frontmatter here\n", fm=False)
    (dirty / "skills/empty").mkdir()
    (dirty / "skills/ghost").symlink_to(t / "does-not-exist")
    (dirty / "scripts").mkdir()
    (dirty / "scripts/retired-models.txt").write_text("claude-2.1-legacy-test\n")
    skill(dirty, "old", "Model: claude-2.1-legacy-test\n")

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
        if name == "clean":
            check("clean library: zero md findings (prohibition line not flagged)", not classes, json.dumps(classes))
        else:
            for cls, where in expected.items():
                ex = classes.get(cls, {}).get("examples", [])
                check(f"dirty library: {cls} fires on skills/{where}", any(where in e for e in ex), json.dumps(classes.get(cls)))
        check(f"{name}: offline refresh leaves versions unknown, never 'current'",
              all(v.get("status") != "current" for v in d["fresh"]["tools"].values()), json.dumps(d["fresh"]))
        r = run(env, "summary")
        check(f"{name}: summary exits 0 with at most 5 lines", r.returncode == 0 and 1 <= len(r.stdout.splitlines()) <= 5, r.stdout)
        p = run(env, "probe")
        j = json.loads(p.stdout)
        check(f"{name}: probe prints one JSON line", p.returncode == 0 and len(p.stdout.splitlines()) == 1 and "line" in j, p.stdout)
        if name == "dirty":
            check("dirty: probe gates the md findings", any("md findings" in g for g in j["gated"]), p.stdout)

    # broken and missing caches never crash and say UNPROVEN
    bad = t / "bad.json"
    bad.write_text("{not json")
    env = {"SPM_BOARD_LIBRARY": str(clean), "SPM_BOARD_CACHE": str(bad), "SPM_BOARD_HOME": str(t / "x")}
    r = run(env, "probe")
    check("corrupt cache: probe exits 0 and is UNPROVEN", r.returncode == 0 and json.loads(r.stdout)["unproven"], r.stdout)
    for _ in range(50):  # the detached refresh rewrites the corrupt cache
        if bad.read_text().startswith("{\n"):
            break
        time.sleep(0.2)
    check("corrupt cache: detached refresh rewrote it", bad.read_text().startswith("{\n"), bad.read_text()[:80])

    old = t / "old.json"
    old.write_text(json.dumps({"checked_at": time.time() - 48 * 3600, "home": {}, "fresh": {"tools": {}}, "md": {"classes": {}}}))
    env["SPM_BOARD_CACHE"] = str(old)
    j = json.loads(run(env, "probe").stdout)
    check("48h-old cache is labelled UNPROVEN and refreshing", any("refreshing" in u for u in j["unproven"]), json.dumps(j))

print(f"\n{'PASS' if not fails else 'FAIL'}: test_board.py ({fails} failing)")
sys.exit(1 if fails else 0)
