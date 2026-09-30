"""Control pair for the codex stdin hang (proven 30/09/2026).

Run every mode under an OPEN parent pipe so the inherited stdin never sends EOF:
    sleep 200 | python codex_stdin_control.py <mode>

mode=old  : launch as codex_review.py / model-farm.py did (prompt in argv, stdin
            INHERITED). Expect: "Reading additional input from stdin...", hang,
            killed at 60 s.  -> exit 3
mode=new  : same launch with stdin=subprocess.DEVNULL. Expect nonce < 120 s. -> exit 0
mode=lane : the independent_review.py lane_codex shape (`exec -` with input=brief),
            which closes stdin after the write. Expect nonce < 120 s.        -> exit 0
Each invocation makes exactly ONE codex call. Model: $CODEX_MODEL, default gpt-5.6-sol
(gpt-6-sol returns 400 "not supported when using Codex with a ChatGPT account").
"""
import os, secrets, subprocess, sys, tempfile, time

mode = sys.argv[1]
model = os.environ.get("CODEX_MODEL", "gpt-5.6-sol")
nonce = "NONCE-" + secrets.token_hex(6)
work = tempfile.mkdtemp(prefix="codex-ctl-")
last = os.path.join(work, "last.txt")
prompt = f"Reply with exactly this token and nothing else: {nonce}"
cmd = ["node", r"C:/nvm/nodejs/node_modules/@openai/codex/bin/codex.js", "exec",
       "-m", model, "--sandbox", "read-only", "--skip-git-repo-check",
       "-C", work, "-o", last]
kw = dict(capture_output=True, text=True, encoding="utf-8", errors="replace")
if mode == "lane":
    cmd.append("-")
    kw["input"] = prompt
    kw["timeout"] = 120
elif mode == "new":
    cmd.append(prompt)
    kw["stdin"] = subprocess.DEVNULL
    kw["timeout"] = 120
else:
    cmd.append(prompt)
    kw["timeout"] = 60
print(f"mode={mode} model={model} nonce={nonce} stdin_isatty={sys.stdin.isatty()}", flush=True)
t0 = time.time()
try:
    r = subprocess.run(cmd, **kw)
    el = round(time.time() - t0, 1)
    body = open(last, encoding="utf-8").read() if os.path.exists(last) else ""
    # Success is the model's final answer, not an echo: stdout/stderr can carry the
    # prompt (which contains the nonce), so only a clean exit whose -o artefact IS the
    # nonce counts. A failed run that still echoed the nonce must exit non-zero.
    hit = r.returncode == 0 and body.strip() == nonce
    print(f"RESULT mode={mode} rc={r.returncode} elapsed={el}s nonce_echoed={hit}")
    print("stderr_tail:", (r.stderr or "")[-300:].replace("\n", " | "))
    sys.exit(0 if hit else 2)
except subprocess.TimeoutExpired as e:
    el = round(time.time() - t0, 1)
    err = e.stderr if isinstance(e.stderr, str) else (e.stderr or b"").decode("utf-8", "replace")
    print(f"RESULT mode={mode} TIMEOUT killed_after={el}s")
    print("stderr_tail:", err[-300:].replace("\n", " | "))
    sys.exit(3)
