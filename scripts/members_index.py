#!/usr/bin/env python3
"""Generate members.json, the read-only index of the engineering bench, from the seat files themselves.

The roster comes from the seat table in skills/engineering-requirements/references/bench.md; the
agents/bench/eng-*.md glob is only a cross-check, and any mismatch either way exits 1 rather than
quietly deciding the roster. Nothing here writes a seat file. (Specialist Board spec 2026-10-26, AC-8.)

    python3 scripts/members_index.py [--root <repo>] [--out <path>]   # default out: <root>/members.json
"""
import argparse, hashlib, json, os, re, sys

ROW = re.compile(r"^\|\s*`([a-z][a-z0-9-]*)`\s*\|\s*([^|]+?)\s*\|", re.M)


def frontmatter(text):
    m = re.match(r"\A---\r?\n(.*?)\r?\n---", text, re.S)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        k, sep, v = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[k.strip()] = v.strip().strip("\"'")
    return out


def build(root):
    table = open(os.path.join(root, "skills/engineering-requirements/references/bench.md"), encoding="utf-8").read()
    roster = []
    for name, lens in ROW.findall(table):
        # bench.md also tables the ten categories (`data_model` ...); only the chair and eng-* rows are seats
        if (name == "boris" or name.startswith("eng-")) and name not in [r[0] for r in roster]:
            roster.append((name, lens))
    bench_dir = os.path.join(root, "agents/bench")
    globbed = sorted(f[:-3] for f in os.listdir(bench_dir) if f.startswith("eng-") and f.endswith(".md"))
    listed = sorted(n for n, _ in roster if n.startswith("eng-"))
    problems = []
    if globbed != listed:
        problems.append("roster and agents/bench disagree: only in bench.md %s, only on disk %s"
                        % (sorted(set(listed) - set(globbed)), sorted(set(globbed) - set(listed))))
    members, seen = [], set()
    for name, lens in roster:
        path = os.path.join(bench_dir if name.startswith("eng-") else os.path.join(root, "agents"), name + ".md")
        if not os.path.isfile(path):
            problems.append("%s has no seat file at %s" % (name, os.path.relpath(path, root))); continue
        raw = open(path, "rb").read()
        fm = frontmatter(raw.decode("utf-8", "replace"))
        mid = fm.get("name") or name
        if mid in seen:
            problems.append("member_id %s appears twice" % mid)
        seen.add(mid)
        members.append({"member_id": mid, "domain": lens.replace("`", "").strip(), "model": fm.get("model", ""),
                        "path": os.path.relpath(path, root), "prompt_sha": hashlib.sha256(raw).hexdigest(),
                        "panel": "engineering-bench"})
    return members, problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--out")
    a = ap.parse_args()
    members, problems = build(a.root)
    if problems:
        for p in problems: print("members_index: " + p, file=sys.stderr)
        return 1
    out = a.out or os.path.join(a.root, "members.json")
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "members": members}, f, indent=2)
    os.replace(out + ".tmp", out)
    print("members_index: %d members -> %s" % (len(members), out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
