#!/usr/bin/env python3
"""spm preflight: the snapshot /spm injects before the model reads the skill.

Contract (each line is a test in test_preflight.py):
- Takes no arguments and reads no user text. argv is ignored.
- Makes no network calls. Remote state comes from the last cached fetch only.
- Each probe gets at most 3s; the whole run gets 10s. A probe that runs out of
  time or raises prints `UNPROVEN: <probe> (<reason>)`.
- Prints at most 16 lines and always exits 0. A non-zero exit would abort the
  whole /spm invocation, which is the stall this exists to remove.

Test hooks (env): SPM_DONECTL, SPM_SETTINGS, SPM_BRAIN, SPM_SKILLS_DIR,
SPM_QUESTIONS, SPM_EXTRA_PROBE (a command run as one more probe).
"""
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

PROBE_TIMEOUT = 3.0
TOTAL_BUDGET = 10.0
MAX_LINES = 16
HOME = Path.home()
START = time.monotonic()
lines = []
gated = []


def remaining():
    return TOTAL_BUDGET - (time.monotonic() - START)


def run(argv, cwd=None):
    """Run one probe command under the per-probe and total budgets."""
    budget = min(PROBE_TIMEOUT, remaining())
    if budget <= 0.2:
        raise TimeoutError("budget")
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=budget)
    return r.returncode, r.stdout.strip()


def probe(name, fn):
    if remaining() <= 0.2:
        lines.append(f"UNPROVEN: {name} (budget)")
        return
    try:
        lines.append(fn())
    except subprocess.TimeoutExpired:
        lines.append(f"UNPROVEN: {name} (timeout)")
    except TimeoutError:
        lines.append(f"UNPROVEN: {name} (budget)")
    except Exception as e:  # any failure is a labelled unknown, never a crash
        lines.append(f"UNPROVEN: {name} ({type(e).__name__})")


def p_done():
    donectl = Path(os.environ.get("SPM_DONECTL", HOME / ".claude/skills/done-harness/scripts/donectl.py"))
    if not donectl.is_file():
        raise FileNotFoundError(str(donectl))
    rc, out = run([sys.executable, str(donectl), "status"])
    st = json.loads(out)
    rc2, _ = run([sys.executable, str(donectl), "selftest"])
    return (f"done: contract={st.get('contract_status')} evidence={st.get('criterion_evidence')} "
            f"selftest={'ok' if rc2 == 0 else 'FAIL (ENFORCEMENT_UNPROVEN)'}")


def p_cli():
    rc, out = run(["claude", "--version"])
    return f"cli: {out.splitlines()[0] if out else 'rc=' + str(rc)}"


def p_model():
    settings = Path(os.environ.get("SPM_SETTINGS", HOME / ".claude/settings.json"))
    model = json.loads(settings.read_text()).get("model") if settings.is_file() else None
    env_model = os.environ.get("ANTHROPIC_MODEL")
    seen = " ".join(str(x) for x in (model, env_model) if x)
    if "fable" in seen.lower():
        gated.append("fable")
        return f"BLOCKED: fable (settings={model} env={env_model}) · UNPROVEN: billing"
    return f"model: settings={model} env={env_model or '-'} · UNPROVEN: billing"


def git_state(repo, label):
    rc, top = run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"])
    if rc != 0:
        return f"{label}: not a git repo"
    _, dirty = run(["git", "-C", str(repo), "status", "--porcelain"])
    rc, ab = run(["git", "-C", str(repo), "rev-list", "--left-right", "--count", "HEAD...@{u}"])
    ahead, behind = (ab.split() + ["?", "?"])[:2] if rc == 0 else ("?", "?")
    return top, len(dirty.splitlines()) if dirty else 0, ahead, behind


def p_target():
    r = git_state(Path.cwd(), "target")
    if isinstance(r, str):
        return r
    br, dirty, a, b = r
    return f"target: {Path.cwd().name} {br} dirty={dirty} ahead={a} behind={b} (cached)"


def p_library():
    br, dirty, a, b = git_state(HOME / ".claude", "library")
    if b not in ("0", "?"):
        gated.append(f"library behind {b}")
    return f"library ~/.claude: {br} dirty={dirty} ahead={a} behind={b} (cached)"


def brain_path():
    if os.environ.get("SPM_BRAIN"):
        return Path(os.environ["SPM_BRAIN"])
    for c in (HOME / "2nd-brain", HOME / "2nd Brain"):
        if (c / ".git").exists():
            return c
    raise FileNotFoundError("brain")


def p_brain():
    repo = brain_path()
    br, dirty, a, b = git_state(repo, "brain")
    fh = repo / ".git" / "FETCH_HEAD"
    age = f"{(time.time() - fh.stat().st_mtime) / 3600:.0f}h" if fh.exists() else "never"
    if a not in ("0", "?") and b not in ("0", "?"):
        gated.append("brain diverged")
    return f"brain: ahead={a} behind={b} dirty={dirty} last-fetch={age} ago"


def p_skills():
    sd = Path(os.environ.get("SPM_SKILLS_DIR", HOME / ".claude/skills"))
    dangling = sorted(p.name for p in sd.iterdir() if p.is_symlink() and not p.exists())
    if dangling:
        gated.append(f"{len(dangling)} dangling skills")
    return f"skills: dangling={len(dangling)}" + (f" ({', '.join(dangling[:4])}{'…' if len(dangling) > 4 else ''})" if dangling else "")


def p_questions():
    q = Path(os.environ.get("SPM_QUESTIONS", HOME / ".local/state/spm/questions.jsonl"))
    if not q.exists():
        return "founder questions: open=0 (no queue yet)"
    open_n = 0
    for ln in q.read_text().splitlines():
        try:
            open_n += json.loads(ln).get("status") == "open"
        except ValueError:
            continue
    return f"founder questions: open={open_n}"


def p_extra():
    rc, out = run(shlex.split(os.environ["SPM_EXTRA_PROBE"]))
    return f"extra: rc={rc}"


def main():
    lines.append(f"SPM PREFLIGHT {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} host={socket.gethostname()} (offline, cached)")
    probe("donectl", p_done)
    probe("cli", p_cli)
    probe("model", p_model)
    probe("target", p_target)
    probe("library", p_library)
    probe("brain", p_brain)
    probe("skills", p_skills)
    probe("questions", p_questions)
    if os.environ.get("SPM_EXTRA_PROBE"):
        probe("extra", p_extra)
    verdict = "CLEAN" if not gated else f"GATED {len(gated)} ({'; '.join(gated)})"
    lines.append(f"verdict: {verdict} · FIXABLE 0 · took {time.monotonic() - START:.1f}s")
    print("\n".join(lines[:MAX_LINES]))


if __name__ == "__main__":
    try:
        main()
    except BaseException as e:  # never abort the /spm invocation
        print(f"UNPROVEN: preflight ({type(e).__name__})")
    sys.exit(0)
