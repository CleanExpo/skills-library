#!/usr/bin/env python3
"""Skills Bench v1 runner: replay one pinned task and score it with a check the builder cannot see.

    python3 scripts/bench/skills_bench.py run --task 11 --arm full-library --out <dir>
    python3 scripts/bench/skills_bench.py isolate --task 11 --dest <dir>   # isolation only

Per task (tasks.json): build an isolated clone that holds ONLY history up to the parent
commit (the fix and every later commit are unreachable, asserted), give a headless
subscription Claude session the ticket text only, then overlay the task's check files from
the fix commit and run the check command. The verdict is the check's exit code.

Measures recorded per run: pass, review_rounds, tokens, minutes, human_touches, skills_loaded.
Subscription accounts only: ANTHROPIC_API_KEY is removed from the child environment.
"""
import argparse, json, os, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASKS = HERE / "tasks.json"
PROMPT_TAIL = (
    "\n\nWork in the current directory only. Make the change this ticket asks for, run the "
    "project's own checks that apply, and stop when the work is complete. Do not push, do not "
    "open pull requests, do not contact external services."
)


def sh(cmd, cwd=None, env=None, timeout=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd[:4]} rc={r.returncode}: {r.stderr.strip()[-400:]}")
    return r


def load_task(task_id):
    for t in json.loads(TASKS.read_text())["tasks"]:
        if str(t["task"]) == str(task_id):
            return t
    raise SystemExit(f"unknown task {task_id}")


def isolate(task, dest):
    """Fetch only the parent's history into a fresh repo; prove the fix is unreachable."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    sh(["git", "init", "-q", str(dest)])
    src = os.path.expanduser(task["local_clone"])
    sh(["git", "-c", "protocol.version=2", "-C", str(dest), "fetch", "-q", "--no-tags", src, task["parent_full"]])
    sh(["git", "-C", str(dest), "checkout", "-q", "--detach", "FETCH_HEAD"])
    for ref in ("FETCH_HEAD", "ORIG_HEAD"):
        (dest / ".git" / ref).unlink(missing_ok=True)
    head = sh(["git", "-C", str(dest), "rev-parse", "HEAD"]).stdout.strip()
    # A reviewer task with no fix may read its checklist at the parent itself; that is not hidden.
    hidden = [c for c in (task.get("fix_full"), task.get("check_ref")) if c and c != task["parent_full"]]
    leaked = [c for c in hidden
              if sh(["git", "-C", str(dest), "cat-file", "-e", c + "^{commit}"], check=False).returncode == 0]
    if not head.startswith(task["parent"]) or leaked:
        raise RuntimeError(f"isolation failed: head={head} reachable={leaked}")
    return head


def install(task, dest):
    cmd = task.get("install")
    if not cmd:
        return "none"
    r = subprocess.run(cmd, shell=True, cwd=dest, capture_output=True, text=True, timeout=1800)
    return f"rc={r.returncode}"


def child_env():
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    return env


def run_agent(task, arm, dest, log_path):
    """Headless subscription session. Returns parsed measures from the stream."""
    cmd = ["claude", "-p", task["ticket"] + PROMPT_TAIL, "--output-format", "stream-json",
           "--verbose", "--model", arm["model"], "--permission-mode", "acceptEdits",
           "--allowedTools", "Bash", "Read", "Edit", "Write", "Glob", "Grep", "Skill",
           "--max-turns", str(arm.get("max_turns", 150))]
    if arm.get("no_skills"):
        cmd.append("--disable-slash-commands")
    start = time.time()
    with open(log_path, "w") as log:
        r = subprocess.run(cmd, cwd=dest, env=child_env(), stdout=log, stderr=subprocess.STDOUT,
                           text=True, timeout=arm.get("timeout_s", 3600))
    return parse_stream(log_path, r.returncode, time.time() - start)


def parse_stream(log_path, rc, seconds):
    skills, usage, result = [], {}, {}
    for line in Path(log_path).read_text(errors="ignore").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "tool_use" and block.get("name") == "Skill":
                    skills.append(block.get("input", {}).get("skill"))
        if ev.get("type") == "result":
            result, usage = ev, ev.get("usage", {})
    tokens = sum(int(usage.get(k, 0)) for k in
                 ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return {"agent_rc": rc, "minutes": round(seconds / 60, 1), "tokens": tokens or None,
            "turns": result.get("num_turns"), "agent_result": result.get("subtype"),
            "skills_loaded": sorted(set(s for s in skills if s))}


def score(task, dest):
    """Overlay check files from the fix commit (builder never saw them) and run the check."""
    src = os.path.expanduser(task["local_clone"])
    for rel in task.get("check_files", []):
        blob = sh(["git", "-C", src, "show", f"{task['check_ref']}:{rel}"]).stdout
        target = Path(dest) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(blob)
    cmd = task["check_command"].replace("{BENCH}", str(HERE))
    r = subprocess.run(cmd, shell=True, cwd=dest, capture_output=True, text=True, timeout=1800)
    res = {"pass": r.returncode == 0, "check_rc": r.returncode, "check_tail": r.stdout[-600:] + r.stderr[-300:]}
    if task.get("check_kind") == "reviewer":
        # The mechanical pre-check can fail a run on its own; a pass still needs the reviewer.
        res["pass"] = False if r.returncode else None
        res["note"] = f"reviewer judgement required: {task.get('reviewer_checklist')}"
    return res


def cmd_run(args):
    task, arms = load_task(args.task), json.loads(TASKS.read_text())["arms"]
    arm = arms[args.arm]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    dest = Path(args.workdir) / f"task{task['task']}-{args.arm}"
    rec = {"task": task["task"], "repo": task["repo"], "pr": task["pr"], "arm": args.arm,
           "model": arm["model"], "parent": isolate(task, dest), "install": install(task, dest),
           "review_rounds": 0, "human_touches": 0}
    rec.update(run_agent(task, arm, dest, out / f"task{task['task']}-{args.arm}.stream.jsonl"))
    rec.update(score(task, dest))
    rec["observed_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (out / f"task{task['task']}-{args.arm}.json").write_text(json.dumps(rec, indent=2))
    print(json.dumps({k: rec[k] for k in ("task", "arm", "pass", "minutes", "tokens", "skills_loaded")}))


def cmd_isolate(args):
    print(isolate(load_task(args.task), args.dest))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--task", required=True)
    r.add_argument("--arm", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--workdir", default="/tmp/skills-bench")
    r.set_defaults(fn=cmd_run)
    i = sub.add_parser("isolate")
    i.add_argument("--task", required=True)
    i.add_argument("--dest", required=True)
    i.set_defaults(fn=cmd_isolate)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
