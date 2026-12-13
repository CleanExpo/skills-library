#!/usr/bin/env python3
"""install_keep_working.py must never install or arm the keep-working Stop hook (founder
directive 12/11/2026: open board cards never prevent a session from ending), must remove an
old registration it finds, and must still install lockout_handoff. The hook has ONE owner,
hooks/PostToolUseFailure/10_lockout_handoff.py (UNI-3609, repeated-finding rule 29/11/2026: a
second copy under skills/keep-working/hooks was reinstalled over the fixed one by every
bootstrap), so the installed file must be byte-equal to that file and must write its handoff
private to the account under umask 022. Every case runs in a throwaway HOME; the real
~/.claude is never touched.

Run: python3 skills/keep-working/install/test_install_keep_working.py
"""
from __future__ import annotations
import json, os, shutil, stat, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALLER = HERE / "install_keep_working.py"
REPO = HERE.parents[2]
CANONICAL = REPO / "hooks" / "PostToolUseFailure" / "10_lockout_handoff.py"
STATE_WRITE = REPO / "skills" / "pr-release-gate" / "scripts" / "state_write.py"
LOCKOUT = "Claude Code could not evaluate this action and is blocking it"
MARKER = "DESK-PRIVATE-7f3a"
OLD = "06_keep_working.py"
UNRELATED_STOP = "/usr/bin/env python3 /x/hooks/Stop/03_quality_gate.py"
UNRELATED_PRE = "/usr/bin/env python3 /x/hooks/PreToolUse/guard.py"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def home() -> Path:
    """A throwaway HOME shaped like a fresh clone of this repo at ~/.claude: the hook's one
    dependency, state_write.py, is where the installed hook looks for it."""
    h = Path(tempfile.mkdtemp(prefix="kw-install-"))
    sw = h / ".claude" / "skills" / "pr-release-gate" / "scripts"
    sw.mkdir(parents=True)
    shutil.copyfile(STATE_WRITE, sw / "state_write.py")
    return h


def installed(h: Path) -> Path:
    return h / ".claude" / "hooks" / "PostToolUseFailure" / "10_lockout_handoff.py"


def run_installed_hook(h: Path, session: str) -> subprocess.CompletedProcess:
    """Run the hook the installer left behind, as the harness would, under umask 022."""
    (h / ".claude" / "state").mkdir(parents=True, exist_ok=True)
    (h / ".claude" / "state" / "live-desk.json").write_text(json.dumps(
        {"queue": [{"title": "T1", "detail": MARKER}], "ask": []}), encoding="utf-8")
    env = dict(os.environ, HOME=str(h), USERPROFILE=str(h))
    event = {"session_id": session, "tool_name": "Bash", "error": LOCKOUT, "transcript_path": "/t.jsonl", "cwd": "/w"}
    return subprocess.run([sys.executable, "-I", str(installed(h))], input=json.dumps(event), capture_output=True,
                          text=True, env=env, timeout=60, preexec_fn=lambda: os.umask(0o022))


def run(h: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(h), USERPROFILE=str(h))
    return subprocess.run([sys.executable, str(INSTALLER)], capture_output=True, text=True, env=env, timeout=120,
                          preexec_fn=lambda: os.umask(0o022))  # the mode an interactive shell gives


def cmds(settings: dict, event: str) -> list[str]:
    return [x.get("command", "") for g in settings.get("hooks", {}).get(event, []) for x in g.get("hooks", [])]


def entry(c: str) -> dict:
    return {"type": "command", "command": c, "timeout": 10}


def write_settings(h: Path, hooks: dict) -> Path:
    p = h / ".claude" / "settings.json"
    p.write_text(json.dumps({"hooks": hooks}, indent=2) + "\n", encoding="utf-8")
    return p


def exact(h: Path) -> str:
    """The exact command the old installer wrote for the Stop hook in this HOME."""
    dst = h / ".claude" / "hooks" / "Stop" / OLD
    if os.name == "nt":
        return f'"C:/Program Files/Python311/python.exe" "{dst.as_posix()}"'
    return f'/usr/bin/env python3 "{dst}"'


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
check("clean: lockout_handoff copied", installed(h).exists())
check("clean: installed hook is byte-equal to its one owner hooks/PostToolUseFailure/10_lockout_handoff.py",
      installed(h).exists() and installed(h).read_bytes() == CANONICAL.read_bytes())
check("clean: unrelated hooks kept",
      cmds(s, "Stop") == [UNRELATED_STOP] and cmds(s, "PreToolUse") == [UNRELATED_PRE], json.dumps(s))
shutil.rmtree(h)

# 2. Machine with the old registration and marker: both go, everything else stays.
h = home()
old_cmd = exact(h)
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

# 2b. Allow-list: only the exact command the old installer wrote is removed. Anything that
# merely names the file (an argument, a shell guard, another event, another shape) is kept.
h2 = home()
guard = "/usr/bin/env python3 /x/hooks/PreToolUse/security_guard.py --ignore-hook 06_keep_working.py"
shell_guard = "bash /x/hooks/Stop/security_gate.sh --inspect 06_keep_working.py"
other_stop = "/usr/bin/env python3 /x/hooks/Stop/03_quality_gate.py --skip 06_keep_working.py"
echo_stop = "echo 06_keep_working.py"
odd_shape = f"python3 {h2}/.claude/hooks/Stop/{OLD}"
other_event = f"/usr/bin/env python3 /x/hooks/PostToolUse/{OLD}"
sp2 = write_settings(h2, {"Stop": [{"hooks": [entry(other_stop)]},
                                   {"hooks": [entry(shell_guard), entry(exact(h2))]},
                                   {"hooks": [entry(echo_stop), entry(odd_shape)]}],
                          "PreToolUse": [{"matcher": "Bash", "hooks": [entry(guard)]}],
                          "PostToolUse": [{"hooks": [entry(other_event)]}]})
r = run(h2)
s2 = json.loads(sp2.read_text(encoding="utf-8"))
check("mention: installer exits 0", r.returncode == 0, r.stdout + r.stderr)
check("mention: exact old registration removed", exact(h2) not in cmds(s2, "Stop"), json.dumps(s2))
check("mention: PreToolUse guard naming the file kept", cmds(s2, "PreToolUse") == [guard], json.dumps(s2))
check("mention: Stop shell guard, python guard, echo and other shapes kept in order",
      cmds(s2, "Stop") == [other_stop, shell_guard, echo_stop, odd_shape], json.dumps(s2))
check("mention: same filename under another event kept", cmds(s2, "PostToolUse") == [other_event], json.dumps(s2))
check("mention: kept Stop entries naming the file are reported for a person",
      all(c in r.stdout for c in (shell_guard, odd_shape)), r.stdout)
check("mention: report says 1 removed", "removed 1 " in r.stdout, r.stdout)
shutil.rmtree(h2)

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

# 5. The installed hook, run under umask 022, writes its handoff private to the account.
# Red on the installer of 28/11/2026, which copied skills/keep-working/hooks/lockout_handoff.py
# (plain write_text: folder 0755, file 0644) over the fixed hook on every bootstrap.
h = home()
r = run(h)
check("private: installer exits 0", r.returncode == 0, r.stdout + r.stderr)
rh = run_installed_hook(h, "probe1")
hf = h / ".claude" / "handoffs" / "handoff-lockout-probe1.md"
check("private: installed hook exits 0 and writes the handoff", rh.returncode == 0 and hf.is_file(), rh.stderr)
fmode = stat.S_IMODE(os.stat(hf).st_mode) if hf.exists() else None
dmode = stat.S_IMODE(os.stat(hf.parent).st_mode) if hf.parent.exists() else None
check("private: handoff file is 0600 under umask 022", fmode == 0o600, f"file mode {oct(fmode) if fmode is not None else None}")
check("private: handoffs folder is 0700 under umask 022", dmode == 0o700, f"folder mode {oct(dmode) if dmode is not None else None}")
check("private: the Live Desk text still reaches the next session", hf.exists() and MARKER in hf.read_text(encoding="utf-8"))
shutil.rmtree(h)

# 6. The repo keeps no second copy of the hook for an installer to pick up.
check("one owner: no skills/keep-working/hooks/lockout_handoff.py in the repo",
      not (REPO / "skills" / "keep-working" / "hooks" / "lockout_handoff.py").exists())

# 7. The usual machine: the repo IS ~/.claude, so the installed path is the repo file. The
# installer copies nothing (no second writer of a path the repo owns), probes the file in
# place, registers it, and leaves no temp file. Run on a throwaway copy of the repo's parts,
# never on the real checkout.
h = Path(tempfile.mkdtemp(prefix="kw-install-"))
rc = h / ".claude"
for part in ("hooks/PostToolUseFailure", "hooks/lib", "skills/keep-working/install", "skills/pr-release-gate/scripts"):
    shutil.copytree(REPO / part, rc / part)
sp = write_settings(h, {"PreToolUse": [{"matcher": "Bash", "hooks": [entry(UNRELATED_PRE)]}]})
before_bytes = installed(h).read_bytes()
env = dict(os.environ, HOME=str(h), USERPROFILE=str(h))
r = subprocess.run([sys.executable, str(rc / "skills" / "keep-working" / "install" / "install_keep_working.py")],
                   capture_output=True, text=True, env=env, timeout=120, preexec_fn=lambda: os.umask(0o022))
s = json.loads(sp.read_text(encoding="utf-8"))
check("in place: installer exits 0", r.returncode == 0, r.stdout + r.stderr)
check("in place: repo file untouched", installed(h).read_bytes() == before_bytes)
check("in place: no temp file left", not list(installed(h).parent.glob(".install-tmp-*")))
check("in place: lockout_handoff registered", any("10_lockout_handoff.py" in c for c in cmds(s, "PostToolUseFailure")), json.dumps(s))
rh = run_installed_hook(h, "probe2")
hf2 = h / ".claude" / "handoffs" / "handoff-lockout-probe2.md"
check("in place: hook writes 0600 in 0700", hf2.is_file() and stat.S_IMODE(os.stat(hf2).st_mode) == 0o600
      and stat.S_IMODE(os.stat(hf2.parent).st_mode) == 0o700, rh.stderr)
shutil.rmtree(h)

# 8. A missing repo file is a failure, never a silent skip that leaves an older copy installed.
h = home()
broken = h / ".claude" / "skills" / "keep-working" / "install"
broken.mkdir(parents=True)
shutil.copyfile(INSTALLER, broken / "install_keep_working.py")  # a checkout without hooks/PostToolUseFailure
(h / ".claude" / "hooks" / "lib").mkdir(parents=True)  # every checkout has the home rule (UNI-3643)
shutil.copyfile(REPO / "hooks" / "lib" / "hook_entry.py", h / ".claude" / "hooks" / "lib" / "hook_entry.py")
r = subprocess.run([sys.executable, str(broken / "install_keep_working.py")], capture_output=True, text=True,
                   env=dict(os.environ, HOME=str(h), USERPROFILE=str(h)), timeout=120)
check("missing source: installer exits 1 and says FAIL", r.returncode == 1 and "FAIL" in r.stdout, r.stdout + r.stderr)
check("missing source: nothing installed", not installed(h).exists())
shutil.rmtree(h)

print(f"\n{'FAIL' if failures else 'OK'}: {len(failures)} failing check(s)")
sys.exit(1 if failures else 0)
