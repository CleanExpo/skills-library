#!/usr/bin/env python3
"""Idempotently install the keep-working hooks on this machine (Windows or macOS).

- Stop hook keep_working.py -> ~/.claude/hooks/Stop/06_keep_working.py (sends a session back
  to work while the Live Desk lists open work; armed by ~/.claude/state/keep-working.on).
- PostToolUseFailure hook lockout_handoff.py -> ~/.claude/hooks/PostToolUseFailure/10_lockout_handoff.py
  (writes a handoff file when auto mode locks a session, so the next chat resumes by itself).

Probes each copy before registering it and backs up settings.json before changing it.
Run by bootstrap.sh, or directly: python3 ~/.claude/skills/keep-working/install/install_keep_working.py
"""
from __future__ import annotations
import json, os, shutil, subprocess, sys, time
from pathlib import Path

HOME = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
SKILL = HOME / ".claude" / "skills" / "keep-working" / "hooks"
HOOKS = [  # (source, destination, settings event)
    (SKILL / "keep_working.py", HOME / ".claude" / "hooks" / "Stop" / "06_keep_working.py", "Stop"),
    (SKILL / "lockout_handoff.py", HOME / ".claude" / "hooks" / "PostToolUseFailure" / "10_lockout_handoff.py",
     "PostToolUseFailure"),
]
SETTINGS = HOME / ".claude" / "settings.json"
MARKER = HOME / ".claude" / "state" / "keep-working.on"
PY = r"C:/Program Files/Python311/python.exe" if os.name == "nt" else "/usr/bin/env python3"


def command(dst: Path) -> str:
    return f'"{PY}" "{dst.as_posix()}"' if os.name == "nt" else f'{PY} "{dst}"'


def probe(path: Path) -> str | None:
    """The copy must answer {} without error and print nothing or valid JSON."""
    exe = [PY] if os.name == "nt" else ["/usr/bin/env", "python3"]
    r = subprocess.run(exe + [str(path)], input="{}", capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        return f"{path.name} exited {r.returncode}: {r.stderr.strip()[:200]}"
    if r.stdout.strip():
        try:
            json.loads(r.stdout)
        except ValueError:
            return f"{path.name} printed non-JSON: {r.stdout.strip()[:120]!r}"
    return None


def main() -> int:
    for src, dst, _ in HOOKS:
        if not src.exists():
            print(f"skip: {src} not found"); return 0
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(".install-tmp-" + dst.name)
        shutil.copyfile(src, tmp)
        reason = probe(tmp)
        if reason:
            tmp.unlink(missing_ok=True)
            print(f"FAIL: {reason}; {dst.name} not installed"); return 1
        os.replace(tmp, dst)
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.touch()
    if not SETTINGS.exists():
        print("note: no settings.json; hooks copied, not registered"); return 0
    s = json.loads(SETTINGS.read_text(encoding="utf-8"))
    added = []
    for _, dst, event in HOOKS:
        groups = s.setdefault("hooks", {}).setdefault(event, [])
        if not any(dst.name in h.get("command", "") for g in groups for h in g.get("hooks", [])):
            groups.append({"hooks": [{"type": "command", "command": command(dst), "timeout": 10}]})
            added.append(dst.name)
    if not added:
        print("already installed + registered; marker armed"); return 0
    backup = SETTINGS.with_name(f"settings.json.bak-keep-working-{time.strftime('%Y%m%d%H%M%S')}")
    shutil.copyfile(SETTINGS, backup)
    SETTINGS.write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    json.loads(SETTINGS.read_text(encoding="utf-8"))  # validity check
    print(f"installed + registered {', '.join(added)}; marker armed; backup {backup.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
