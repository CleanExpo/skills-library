#!/usr/bin/env python3
"""One machine-readable list of every skill, so /spm can pull skills by route, not by memory.

WHY. /spm picks skills with `skill_shelf.mjs find` and a grep over index.md and README.md
(skills/spm/SKILL.md, step 0b). That works, but nothing tells an agent in one read which skills
are live, which phase of the skill-selector table each entry point serves, what phrases route to
it, or which repo owns it. The 18/12/2026 audit (Phill: "they need to be pulled agentically by the
SPM") found 352 skill folders with that information spread over SKILL.md frontmatter, the index.md
router, the skill-selector phase table and HOMES.json. This script joins them into one file.

skills/registry.json is GENERATED. Do not edit it by hand: change a SKILL.md, index.md, the
skill-selector phase table or scripts/vendored-skills.txt, then regenerate.

    python3 scripts/build-skill-registry.py --write      # regenerate skills/registry.json
    python3 scripts/build-skill-registry.py              # the gate: fails if the file is stale
    python3 scripts/build-skill-registry.py --self-test  # proves the gate can fail

The gate fails when a live skill is missing from the registry, when a deprecated skill is still
listed as live, or when any field has drifted from its source. Stdlib only.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUARANTINE = {"deprecated": "deprecated", "personal": "personal", "in-progress": "in-progress"}
BUCKETS = {"engineering", "productivity", "misc"}  # 2-place rule buckets; empty today
NAME_RE = re.compile(r"`/?([a-z0-9][a-z0-9:_-]*)`")
QUOTED_RE = re.compile(r'"([^"\n]{2,60})"')


def frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    out: dict[str, str] = {}
    key = None
    for line in text[3:end].split("\n"):
        m = re.match(r"^([A-Za-z][\w-]*):\s?(.*)$", line)
        if m:
            key = m.group(1)
            out[key] = m.group(2).strip()
        elif key and line.startswith((" ", "\t")):
            out[key] = (out[key] + " " + line.strip()).strip()
    for k, v in out.items():
        v = v.strip()
        if v in (">", "|", ">-", "|-"):
            v = ""
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k] = v.replace('\\"', '"')
    return out


def router_rows(index_md: str) -> dict[str, list[str]]:
    """skill name -> trigger phrases, from the index.md router table (Intent | Skill)."""
    routes: dict[str, list[str]] = {}
    for line in index_md.splitlines():
        if not line.startswith("|") or line.startswith("|---") or "Intent / trigger" in line:
            continue
        line = line.replace("\\|", "\x00")  # an escaped pipe is text, not a cell edge
        cells = [c.strip().replace("\x00", "|") for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        intent, skill_cell = " | ".join(cells[:-1]), cells[-1]
        skill_cell = re.sub(r"\([^)]*\)", "", skill_cell)  # parentheticals name helper skills

        def split_phrases(text: str) -> list[str]:
            return [p.strip(" `'\"") for p in re.split(r"\s+/\s+", text) if p.strip(" `'\"")]

        names_by_group = [NAME_RE.findall(g) for g in skill_cell.split(" · ")]
        intent_groups = intent.split(" · ")
        positional = len(names_by_group) > 1 and len(names_by_group) == len(intent_groups)
        for i, names in enumerate(names_by_group):
            phrases = split_phrases(intent_groups[i]) if positional else split_phrases(intent.replace(" · ", " / "))
            for name in names:
                routes.setdefault(name, [])
                for p in phrases:
                    if p not in routes[name]:
                        routes[name].append(p)
    return routes


def phase_table(selector_md: str) -> dict[str, str]:
    """entry-point skill -> phase label, from skill-selector's 8-phase table."""
    phases: dict[str, str] = {}
    for line in selector_md.splitlines():
        m = re.match(r"^\|\s*(\d) ([A-Za-z +/]+?)\s*\|[^|]*\|(.*)\|\s*$", line)
        if not m:
            continue
        label = f"{m.group(1)} {m.group(2).strip()}"
        for name in NAME_RE.findall(m.group(3)):
            if ":" in name:  # plugin skills (superpowers:...) are not in this library
                continue
            phases.setdefault(name, label)
    return phases


def homes(root: Path) -> dict[str, str]:
    p = root / "skills" / "HOMES.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("homes", {})


def build(root: Path) -> dict:
    skills_dir = root / "skills"
    index_md = (skills_dir / "index.md").read_text(encoding="utf-8") if (skills_dir / "index.md").exists() else ""
    sel = skills_dir / "skill-selector" / "SKILL.md"
    phases = phase_table(sel.read_text(encoding="utf-8")) if sel.exists() else {}
    routes = router_rows(index_md)
    home_map = homes(root)
    entries: list[dict] = []
    non_skill: list[str] = []

    def add(path: Path, status: str) -> None:
        text = (path / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        fm = frontmatter(text)
        name = path.name
        desc = fm.get("description", "")
        triggers = list(routes.get(name, []))
        for q in QUOTED_RE.findall(desc):
            q = q.strip()
            if q and q not in triggers and len(triggers) < 12:
                triggers.append(q)
        entries.append({
            "name": name,
            "status": status,
            "path": path.relative_to(root).as_posix(),
            "home": home_map.get(name, "library") if status == "live" else status,
            "description": desc,
            "triggers": triggers,
            "entry_point": name in routes,
            "phase": phases.get(name),
            "model_invocable": fm.get("disable-model-invocation", "").lower() != "true",
            "spm_pullable": status == "live",
        })

    for d in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        if d.name in QUARANTINE or d.name in BUCKETS:
            for s in sorted(p for p in d.iterdir() if p.is_dir()):
                if (s / "SKILL.md").exists():
                    add(s, "live" if d.name in BUCKETS else QUARANTINE[d.name])
            continue
        if (d / "SKILL.md").exists():
            add(d, "live")
        else:
            non_skill.append(d.name)
    live = [e for e in entries if e["status"] == "live"]
    return {
        "_about": "Generated by scripts/build-skill-registry.py --write. Do not edit by hand.",
        "how_spm_uses_it": "Filter status=live; match the task against triggers and description; "
                           "prefer entry_point skills, then their phase; load with the Skill tool or "
                           "skill_shelf checkout. Never pull status deprecated/personal.",
        "counts": {
            "live": len(live),
            "entry_points": sum(1 for e in live if e["entry_point"]),
            "deprecated": sum(1 for e in entries if e["status"] == "deprecated"),
            "personal": sum(1 for e in entries if e["status"] == "personal"),
        },
        "non_skill_folders": non_skill,
        "skills": entries,
    }


def render(data: dict) -> str:
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


def gate(root: Path) -> list[str]:
    target = root / "skills" / "registry.json"
    fresh = build(root)
    if not target.exists():
        return ["skills/registry.json is missing: run scripts/build-skill-registry.py --write"]
    try:
        current = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"skills/registry.json is not valid JSON: {exc}"]
    errors: list[str] = []
    have = {e["name"]: e for e in current.get("skills", [])}
    for e in fresh["skills"]:
        old = have.get(e["name"])
        if old is None:
            errors.append(f"{e['name']}: {e['status']} skill missing from the registry")
        elif old.get("status") != e["status"]:
            errors.append(f"{e['name']}: registry says {old.get('status')}, folder says {e['status']}")
    for name in sorted(set(have) - {e["name"] for e in fresh["skills"]}):
        errors.append(f"{name}: in the registry but no such skill folder")
    if not errors and render(current) != render(fresh):
        errors.append("skills/registry.json has drifted from its sources: run --write")
    return errors


def self_test() -> int:
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sk = root / "skills"
        (sk / "alpha").mkdir(parents=True)
        (sk / "alpha" / "SKILL.md").write_text('---\nname: alpha\ndescription: Use when "do alpha".\n---\nbody\n')
        (sk / "index.md").write_text(
            "| Intent / trigger phrase | Skill |\n|---|---|\n"
            "| \"do alpha\" / alpha it | `alpha` |\n"
            "| `gh pr create\\|merge` · \"gamma me\" | `alpha` · `gamma` (helper: `delta`) |\n")
        (sk / "registry.json").write_text(render(build(root)))

        def expect(label: str, want_fail: bool) -> None:
            nonlocal failures
            got = bool(gate(root))
            if got != want_fail:
                failures += 1
                print(f"SELF-TEST FAIL: {label}: gate {'failed' if got else 'passed'}")
            else:
                print(f"ok: {label}")

        expect("fresh registry passes", False)
        (sk / "beta").mkdir()
        (sk / "beta" / "SKILL.md").write_text("---\nname: beta\ndescription: Use when beta.\n---\n")
        expect("a new live skill missing from the registry fails", True)
        (sk / "registry.json").write_text(render(build(root)))
        expect("regenerated registry passes", False)
        (sk / "deprecated").mkdir()
        shutil.move(str(sk / "beta"), str(sk / "deprecated" / "beta"))
        expect("a skill moved to deprecated/ but still live in the registry fails", True)
        (sk / "registry.json").write_text(render(build(root)))
        data = json.loads((sk / "registry.json").read_text())
        data["skills"][0]["description"] = "hand edited"
        (sk / "registry.json").write_text(render(data))
        expect("a hand edit fails", True)
        e = {x["name"]: x for x in build(root)["skills"]}
        if e["alpha"]["triggers"][:2] != ["do alpha", "alpha it"] or not e["alpha"]["entry_point"]:
            failures += 1
            print(f"SELF-TEST FAIL: router triggers not read: {e['alpha']}")
        else:
            print("ok: router triggers read")
        routes = router_rows((sk / "index.md").read_text())
        if routes.get("gamma") != ["gamma me"] or "gh pr create|merge" not in routes.get("alpha", []) or "delta" in routes:
            failures += 1
            print(f"SELF-TEST FAIL: positional mapping or escaped pipe wrong: {routes}")
        else:
            print("ok: escaped pipe kept, '·' groups map to their own skill, helpers ignored")
        if e["beta"]["status"] != "deprecated" or e["beta"]["spm_pullable"]:
            failures += 1
            print("SELF-TEST FAIL: deprecated skill still pullable")
        else:
            print("ok: deprecated skill not pullable")
    print("self-test:", "FAILED" if failures else "passed")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    if "--write" in argv:
        (ROOT / "skills" / "registry.json").write_text(render(build(ROOT)), encoding="utf-8")
        print("wrote skills/registry.json")
        return 0
    errors = gate(ROOT)
    for e in errors:
        print("registry:", e)
    if errors:
        return 1
    data = json.loads((ROOT / "skills" / "registry.json").read_text(encoding="utf-8"))
    print(f"registry ok: {data['counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
