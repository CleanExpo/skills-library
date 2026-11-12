#!/usr/bin/env python3
"""install_keep_working.py must never install or arm the keep-working Stop hook (founder
directive 12/11/2026: open board cards never prevent a session from ending), must remove an
old registration it finds, and must still install lockout_handoff. Every case runs in a
throwaway HOME; the real ~/.claude is never touched.

Run: python3 skills/keep-working/install/test_install_keep_working.py
"""
from __future__ import annotations
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALLER = HERE / "install_keep_working.py"
HOOK_SRC = HERE.parent / "hooks"
OLD = "06_keep_working.py"
UNRELATED_STOP = "/usr/bin/env python3 /x/hooks/Stop/03_quality_gate.py"
UNRELATED_PRE = "/usr/bin/env python3 /x/hooks/PreToolUse/guard.py"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def home() -> Path:
    h = Path(tempfile.mkdtemp(prefix="kw-install-"))
    shutil.copytree(HOOK_SRC, h / ".claude" / "skills" / "keep-working" / "hooks")
    return h


def run(h: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(h), USERPROFILE=str(h))
    return subprocess.run([sys.executable, str(INSTALLER)], capture_output=True, text=True, env=env, timeout=120)


def cmds(settings: dict, event: str) -> list[str]:
    return [x.get("command", "") for g in settings.get("hooks", {}).get(event, []) for x in g.get("hooks", [])]


def entry(c: str) -> dict:
    return {"type": "command", "command": c, "timeout": 10}


def write_settings(h: Path, hooks: dict) -> Path:
    p = h / ".claude" / "settings.json"
    p.write_text(json.dumps({"hooks": hooks}, indent=2) + "\n", encoding="utf-8")
    return p


def marker(h: Path) -> Path:
    return h / ".claude" / "state" / "keep-working.on"


# 1. Clean machine: nothing about the Stop hook appears; lockout_handoff still installs.
h = home()
sp = write_settings(h, {"Stop": [{"hooks": [entry(UNRELATED_STOP)]}],
                        "PreToolUse": [{"matcher": "Bash", "hooks": [entry(UNRELATED_PRE)]}]})
r = run(h)
s = json.loads(sp.read_text(encoding="utf-8"))
check("clean: installer exits 0", r.returncode == 0, r.stdout + r.stderr)
check("clean: Stop hook not registered", not any(OLD in c for e in s["hooks"] for c in cmds(s, e)), json.dumps(s))
check("clean: Stop hook file not copied", not (h / ".claude" / "hooks" / "Stop" / OLD).exists())
check("clean: keep-working.on not created", not marker(h).exists())
check("clean: lockout_handoff registered", any("10_lockout_handoff.py" in c for c in cmds(s, "PostToolUseFailure")))
check("clean: lockout_handoff copied",
      (h / ".claude" / "hooks" / "PostToolUseFailure" / "10_lockout_handoff.py").exists())
check("clean: unrelated hooks kept",
      cmds(s, "Stop") == [UNRELATED_STOP] and cmds(s, "PreToolUse") == [UNRELATED_PRE], json.dumps(s))
shutil.rmtree(h)

# 2. Machine with the old registration and marker: both go, everything else stays.
h = home()
old_cmd = f'/usr/bin/env python3 "{h}/.claude/hooks/Stop/{OLD}"'
sp = write_settings(h, {
    "Stop": [{"hooks": [entry(UNRELATED_STOP)]},
             {"hooks": [entry(old_cmd)]},
             {"hooks": [entry(old_cmd), entry("/usr/bin/env python3 /x/hooks/Stop/04_evidence_gate.py")]}],
    "PreToolUse": [{"matcher": "Bash", "hooks": [entry(UNRELATED_PRE)]}]})
before = sp.read_text(encoding="utf-8")
marker(h).parent.mkdir(parents=True, exist_ok=True)
marker(h).touch()
r = run(h)
s = json.loads(sp.read_text(encoding="utf-8"))
check("legacy: installer exits 0", r.returncode == 0, r.stdout + r.stderr)
check("legacy: old Stop registration removed", not any(OLD in c for c in cmds(s, "Stop")), json.dumps(s["hooks"]["Stop"]))
check("legacy: other Stop hooks kept in order",
      cmds(s, "Stop") == [UNRELATED_STOP, "/usr/bin/env python3 /x/hooks/Stop/04_evidence_gate.py"], json.dumps(s))
check("legacy: group left empty is dropped", all(g.get("hooks") for g in s["hooks"]["Stop"]))
check("legacy: PreToolUse untouched", cmds(s, "PreToolUse") == [UNRELATED_PRE])
check("legacy: lockout_handoff registered", any("10_lockout_handoff.py" in c for c in cmds(s, "PostToolUseFailure")))
backups = list((h / ".claude").glob("settings.json.bak-keep-working-*"))
check("legacy: settings backed up before change", len(backups) == 1 and backups[0].read_text(encoding="utf-8") == before)
check("legacy: keep-working.on no longer present", not marker(h).exists())
check("legacy: marker set aside, not deleted", len(list(marker(h).parent.glob("keep-working.on.removed-*"))) == 1)

# 3. Second run on the same machine changes nothing.
snapshot = sp.read_text(encoding="utf-8")
r = run(h)
check("rerun: exits 0", r.returncode == 0, r.stdout + r.stderr)
check("rerun: settings unchanged", sp.read_text(encoding="utf-8") == snapshot)
check("rerun: no new backup", len(list((h / ".claude").glob("settings.json.bak-keep-working-*"))) == 1)
check("rerun: marker still absent", not marker(h).exists())
shutil.rmtree(h)

# 4. No settings.json: nothing registered, no marker.
h = home()
r = run(h)
check("no settings: exits 0", r.returncode == 0, r.stdout + r.stderr)
check("no settings: keep-working.on not created", not marker(h).exists())
check("no settings: Stop hook file not copied", not (h / ".claude" / "hooks" / "Stop" / OLD).exists())
shutil.rmtree(h)

print(f"\n{'FAIL' if failures else 'OK'}: {len(failures)} failing check(s)")
sys.exit(1 if failures else 0)
