#!/usr/bin/env python3
"""Idempotently install the keep-working hooks on this machine (Windows or macOS).

- The Stop hook keep_working.py is deliberately NOT installed or registered (founder directive
  12/11/2026): board cards never prevent a session from ending. On a machine that still has
  it registered, the registration is removed and ~/.claude/state/keep-working.on is set aside.
- PostToolUseFailure hook hooks/PostToolUseFailure/10_lockout_handoff.py (writes a handoff file
  when auto mode locks a session, so the next chat can resume). That repo file is the hook's ONE
  owner (UNI-3609, repeated-finding rule 29/11/2026): until then the skill kept its own copy under
  skills/keep-working/hooks/, and every bootstrap copied that older plain-write copy over the fixed
  hook, so the installed hook wrote a 0644 handoff in a 0755 folder again. Now the installer owns
  no copy: with the repo at ~/.claude the installed path IS the repo file and nothing is copied;
  with the repo elsewhere the repo file is copied to ~/.claude/hooks/PostToolUseFailure/ byte for
  byte. Either way the installed file is probed before it is registered.

Backs up settings.json before changing it.
Run by bootstrap.sh, or directly: python3 ~/.claude/skills/keep-working/install/install_keep_working.py
"""
from __future__ import annotations
import json, os, shutil, subprocess, sys, time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]  # skills/keep-working/install -> the checkout
# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, str(REPO / "hooks" / "lib"))
from user_home import user_home  # noqa: E402

HOME = Path(user_home())
CANONICAL = REPO / "hooks" / "PostToolUseFailure"  # the one owner of every hook this installer places
# The keep_working.py Stop hook is NOT installed (founder directive 12/11/2026: "open board cards
# must never prevent a session from ending"). Boards track work; they do not control whether a
# conversation may end. Do not add it back to this list and do not recreate keep-working.on.
HOOKS = [  # (source: the repo file, destination, settings event)
    (CANONICAL / "10_lockout_handoff.py", HOME / ".claude" / "hooks" / "PostToolUseFailure" / "10_lockout_handoff.py",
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


RETIRED = "06_keep_working.py"
# Allow-list, not a parser: the only Stop entry removed is the exact command this installer
# used to write for the retired hook. A command that differs in any byte (another hook, or one
# that merely names the file as an argument) is never removed; it is reported for a person.
RETIRED_COMMAND = command(HOME / ".claude" / "hooks" / "Stop" / RETIRED)


def retire_registration(s: dict) -> tuple[int, list[str]]:
    """Remove Stop entries whose command is exactly RETIRED_COMMAND; drop Stop groups left
    empty. Returns (removed count, other Stop commands that mention the retired filename)."""
    groups = s.get("hooks", {}).get("Stop")
    if not groups:
        return 0, []
    removed, kept_groups, unsure = 0, [], []
    for g in groups:
        hooks = g.get("hooks", [])
        kept = [h for h in hooks if h.get("command") != RETIRED_COMMAND]
        removed += len(hooks) - len(kept)
        unsure += [h.get("command", "") for h in kept if RETIRED in h.get("command", "")]
        if kept or not hooks:
            kept_groups.append(dict(g, hooks=kept) if hooks else g)
    s["hooks"]["Stop"] = kept_groups
    return removed, unsure


def main() -> int:
    if MARKER.exists():  # set aside, not deleted, so it can be inspected
        aside = MARKER.with_name(f"keep-working.on.removed-{time.strftime('%Y%m%d%H%M%S')}")
        MARKER.rename(aside)
        print(f"keep-working.on set aside as {aside.name}")
    for src, dst, _ in HOOKS:
        if not src.exists():
            print(f"FAIL: {src} not found; {dst.name} not installed"); return 1
        if dst.exists() and os.path.samefile(src, dst):
            # The repo is ~/.claude: the installed hook is the repo file itself. Nothing to copy;
            # a copy here would be a second writer of the path the repo owns.
            reason = probe(dst)
            if reason:
                print(f"FAIL: {reason}; {dst.name} is the repo file and is not registered"); return 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(".install-tmp-" + dst.name)
        shutil.copyfile(src, tmp)
        reason = probe(tmp)
        if reason:
            tmp.unlink(missing_ok=True)
            print(f"FAIL: {reason}; {dst.name} not installed"); return 1
        os.replace(tmp, dst)
    if not SETTINGS.exists():
        print("note: no settings.json; hooks copied, not registered"); return 0
    s = json.loads(SETTINGS.read_text(encoding="utf-8"))
    removed, unsure = retire_registration(s)
    for c in unsure:
        print(f"note: left in place, not an exact match; check by hand: {c}")
    added = []
    for _, dst, event in HOOKS:
        groups = s.setdefault("hooks", {}).setdefault(event, [])
        if not any(dst.name in h.get("command", "") for g in groups for h in g.get("hooks", [])):
            groups.append({"hooks": [{"type": "command", "command": command(dst), "timeout": 10}]})
            added.append(dst.name)
    if not added and not removed:
        print("already installed + registered"); return 0
    backup = SETTINGS.with_name(f"settings.json.bak-keep-working-{time.strftime('%Y%m%d%H%M%S')}")
    shutil.copyfile(SETTINGS, backup)
    SETTINGS.write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    json.loads(SETTINGS.read_text(encoding="utf-8"))  # validity check
    done = [f"installed + registered {', '.join(added)}"] if added else []
    if removed:
        done.append(f"removed {removed} {RETIRED} registration(s)")
    print(f"{'; '.join(done)}; backup {backup.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
