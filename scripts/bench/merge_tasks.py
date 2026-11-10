#!/usr/bin/env python3
"""Merge tasks-*.json fragments into tasks.json (a task id in a fragment replaces the same id).

    python3 scripts/bench/merge_tasks.py
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    main_path = HERE / "tasks.json"
    data = json.loads(main_path.read_text())
    by_id = {str(t["task"]): t for t in data["tasks"]}
    for frag in sorted(HERE.glob("tasks-*.json")):
        items = json.loads(frag.read_text())
        items = items["tasks"] if isinstance(items, dict) else items
        for t in items:
            by_id[str(t["task"])] = t
        print(f"merged {frag.name}: {[t['task'] for t in items]}")
    order = sorted(by_id.values(), key=lambda t: (t.get("priority") != "high", int(t["task"])))
    data["tasks"] = order
    main_path.write_text(json.dumps(data, indent=2) + "\n")
    print("tasks now:", [t["task"] for t in order])


if __name__ == "__main__":
    main()
