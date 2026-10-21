#!/usr/bin/env python3
"""PreToolUse hook: consult `donectl preflight` before any mutation-capable tool call.

PROPOSAL (20/10/2026, harness weakness #2) - NOT INSTALLED. donectl has always computed a
DENY for a Write while the contract is DRAFT, but nothing on this machine ever asked it:
`donectl doctor` reports hook_wired=false. This is the missing caller.

Registering it changes behaviour in every repository that holds a .claude/done tree, so it
needs the founder's explicit go (CLAUDE.md: installing a forcing hook is founder-gated).
Registration, when approved, is one PreToolUse entry:
    matcher: "Write|Edit|NotebookEdit|Bash"
    command: /opt/homebrew/bin/python3 ~/.claude/skills/done-harness/install/done_mutation_gate.py

Decisions taken here, each fail-closed:
- A Write/Edit is judged against the repository that holds the TARGET file, not the session
  cwd: a session started in ~ that edits ~/repo/x must meet ~/repo's contract.
- An internal error (donectl missing, unreadable payload) DENIES - except a Write/Edit inside
  the done-harness skill itself, so a broken gate can still be repaired instead of locking
  the machine out of its own fix.
"""
import json
import os
import subprocess
import sys
import tempfile

HARNESS = os.path.join(os.path.expanduser("~"), ".claude", "skills", "done-harness")
REPAIR_SCOPE = os.path.realpath(HARNESS) + os.sep


def _mesh_scratch(path) -> bool:
    """A mesh runner worktree: directly under the system temp dir and named mesh-* (21/10/2026).

    The runner's probe (`mesh-preflight-wt-*/wt`) and run worktrees (`mesh-<ID>-<run>`) hold no
    Done contract, so the gate refused every write and the Mini runner stalled. Only the first
    path component below the temp dir counts: <temp>/meshy-* or <temp>/x/mesh-* stay gated.

    The hook's own TMPDIR is not enough: ~/.zprofile points it at the SSD while the runner's
    worktrees sit in the macOS per-user temp dir, so that dir is checked too."""
    p = os.path.realpath(path)
    if os.sep + "mesh-" not in p:
        return False  # the common case: no getconf call on every gated tool use
    for root in _temp_roots():
        if p.startswith(root) and p[len(root):].split(os.sep, 1)[0].startswith("mesh-"):
            return True
    return False


def _temp_roots():
    roots = [tempfile.gettempdir()]
    try:
        out = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True,
                             text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            roots.append(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass  # off macOS or getconf missing: only the TMPDIR root counts (fails closed)
    return {os.path.realpath(r) + os.sep for r in roots}


def _repair_target(payload) -> bool:
    ti = (payload or {}).get("tool_input") or {}
    target = ti.get("file_path") or ti.get("notebook_path") or ""
    return bool(target) and os.path.realpath(target).startswith(REPAIR_SCOPE)


def main() -> int:
    payload = None
    try:
        payload = json.load(sys.stdin)
        sys.path.insert(0, os.path.join(HARNESS, "scripts"))
        import donectl  # noqa: E402

        tool = payload.get("tool_name", "")
        ti = payload.get("tool_input") or {}
        cwd = payload.get("cwd") or os.getcwd()
        target = ti.get("file_path") or ti.get("notebook_path")
        if target:
            if not os.path.isabs(target):
                target = os.path.join(cwd, target)
            d = os.path.dirname(os.path.realpath(target))
            while d and not os.path.isdir(d) and d != os.path.dirname(d):
                d = os.path.dirname(d)  # a new file in a new directory: nearest that exists
            cwd = d or cwd
        if _mesh_scratch(cwd):
            return 0
        res = donectl.preflight(tool, ti, cwd=cwd)
    except Exception as e:  # noqa: BLE001
        if _repair_target(payload):
            return 0
        sys.stderr.write("Done gate BLOCKED: ENFORCEMENT_UNPROVEN - the gate could not "
                         "decide (%s: %s); failing closed\n" % (type(e).__name__, e))
        return 2
    if res.get("decision") == "ALLOW":
        return 0
    sys.stderr.write("Done gate BLOCKED: %s. Only read-only recon and writes under "
                     ".claude/done are allowed until the contract is LOCKED "
                     "(donectl status / start / lock).\n" % res.get("reason"))
    return 2


if __name__ == "__main__":
    sys.exit(main())
