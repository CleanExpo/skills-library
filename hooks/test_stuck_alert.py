"""Controls for hooks/Notification/stuck_alert.py (RA-8140).

Runs the real script as a subprocess against a fake Telegram API on localhost, with
the 15-minute delay shortened to ~1s. No network, no real token.

No verdict depends on how fast this machine is (UNI-3598, UNI-3669). A claim about waiting is
read off a virtual clock, a claim that nothing was sent is made after the waiter has run to its
end, and HANG is the only wall-clock limit: only a stuck process reaches it.
    python3 hooks/test_stuck_alert.py      (exit 1 on any failure)
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Notification", "stuck_alert.py")
FAKE_TOKEN = "123456:FAKE-token-must-never-be-logged"
CHAT = 42424242
REQUESTS = []
HANG = 120  # seconds

# The real script on a virtual clock: sleeps are added up, not slept, and a child it would start
# is written down, not started. Writes {"slept": seconds, "spawned": [...]} to argv[1].
VIRTUAL = r"""
import json, os, runpy, subprocess, sys, time
record, script, args = sys.argv[1], sys.argv[2], sys.argv[3:]
seen, start = {"slept": 0.0, "spawned": []}, time.time()
def sleep(seconds):
    seen["slept"] += seconds
time.sleep = sleep
time.time = time.monotonic = lambda: start + seen["slept"]
class Spawn:
    def __init__(self, argv, **kw):
        if os.environ.get("STUCK_TEST_CRASH_SPAWN"):  # a crash planted inside arm() itself
            raise OSError("planted: the waiter could not start")
        seen["spawned"].append({"argv": argv, "kw": kw})
    def __getattr__(self, name):
        raise AssertionError("the hook waited on its child: " + name)
subprocess.Popen = Spawn
sys.argv = [script] + args
try:
    runpy.run_path(script, run_name="__main__")
finally:
    with open(record, "w") as fh:
        json.dump(seen, fh)
"""

# The real script with its send held open until the file <gate>.go appears.
HELD_SEND = r"""
import os, runpy, sys, time, urllib.request
gate, script, args = sys.argv[1], sys.argv[2], sys.argv[3:]
real = urllib.request.urlopen
def held(*a, **kw):
    open(gate + ".sending", "w").close()
    while not os.path.exists(gate + ".go"):
        time.sleep(0.05)
    return real(*a, **kw)
urllib.request.urlopen = held
sys.argv = [script] + args
runpy.run_path(script, run_name="__main__")
"""


class FakeTG(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        REQUESTS.append({"path": self.path, "body": json.loads(body)})
        out = json.dumps({"ok": True, "result": {"message_id": 777}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


SRV = http.server.HTTPServer(("127.0.0.1", 0), FakeTG)
threading.Thread(target=SRV.serve_forever, daemon=True).start()


def env_for(tmp, delay="1", tg=True, **extra):
    tgdir = os.path.join(tmp, "tg")
    os.makedirs(tgdir, exist_ok=True)
    if tg:
        open(os.path.join(tgdir, ".env"), "w").write("TELEGRAM_BOT_TOKEN=%s\n" % FAKE_TOKEN)
        json.dump({"allowFrom": [str(CHAT)]}, open(os.path.join(tgdir, "access.json"), "w"))
    e = {k: v for k, v in os.environ.items() if not k.startswith("CC_STUCK")}
    e.update({"CC_STUCK_TMP": os.path.join(tmp, "state"), "CC_STUCK_DELAY": delay,
              "CC_STUCK_TG_DIR": tgdir, "CC_STUCK_RELAY_HOST": "none",
              "CC_STUCK_API_BASE": "http://127.0.0.1:%d" % SRV.server_port})
    e.update(extra)
    return e


def hook(mode, env, payload):
    return subprocess.run([sys.executable, SCRIPT, mode], input=json.dumps(payload),
                          capture_output=True, text=True, env=env, timeout=HANG)


def quick(mode, env, payload, raw=None):
    """One hook run on the virtual clock: (process, seconds it slept, children it started)."""
    with tempfile.TemporaryDirectory() as td:
        record = os.path.join(td, "seen.json")
        p = subprocess.run([sys.executable, "-c", VIRTUAL, record, SCRIPT, mode],
                           input=raw if raw is not None else json.dumps(payload),
                           capture_output=True, text=True, env=env, timeout=HANG)
        with open(record) as fh:
            seen = json.load(fh)
    return p, seen["slept"], seen["spawned"]


def armed(env, payload):
    """arm, holding its waiter back so the test decides when that runs."""
    p, _, spawned = quick("arm", env, payload)
    assert p.returncode == 0 and len(spawned) == 1, (p, spawned)
    return spawned[0]["argv"]


def fire(env, waiter):
    """Run a held-back waiter to its end, now."""
    p = subprocess.run(waiter, env=dict(env, CC_STUCK_DELAY="0"), capture_output=True, text=True,
                       timeout=HANG)
    assert p.returncode == 0, p


def state(env, name):
    return os.path.join(env["CC_STUCK_TMP"], name)


def note(sid="sess-abc-123", kind="idle_prompt"):
    return {"session_id": sid, "hook_event_name": "Notification", "notification_type": kind,
            "cwd": "/Users/x/Projects/Demo", "message": "Claude is waiting for your input"}


def wait_for(pred, timeout=HANG):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return pred()


def t_arm_then_timeout_sends_exactly_one(tmp):
    env = env_for(tmp)
    p = hook("arm", env, note())
    assert p.returncode == 0 and p.stdout == "", p
    assert wait_for(lambda: len(REQUESTS) == 1), REQUESTS
    time.sleep(1.5)
    assert len(REQUESTS) == 1, REQUESTS
    r = REQUESTS[0]
    assert r["path"] == "/bot%s/sendMessage" % FAKE_TOKEN
    assert r["body"]["chat_id"] == str(CHAT)
    text = r["body"]["text"]
    assert "stuck" in text and "Demo" in text and "sess-abc" in text and "TEST" not in text, text


def t_arm_and_clear_neither_wait_nor_send(tmp):
    env = env_for(tmp)
    p, slept, spawned = quick("arm", env, note())
    assert p.returncode == 0 and p.stdout == "" and slept == 0, (p, slept)
    (child,) = spawned
    assert child["argv"][2:4] == ["_wait", "sess-abc-123"], child
    kw = child["kw"]            # detached, or the hook's caller would wait on its output
    assert kw["start_new_session"] and kw["stdout"] == kw["stderr"] == subprocess.DEVNULL, kw
    assert '"armed"' in open(state(env, "log.jsonl")).read(), "arm did not reach its end"
    p, slept, spawned = quick("clear", env, {"session_id": "sess-abc-123"})
    assert p.returncode == 0 and slept == 0 and spawned == [], (p, slept, spawned)
    assert not os.path.exists(state(env, "sess-abc-123.json"))
    assert REQUESTS == [], REQUESTS


def t_clear_before_timeout_sends_nothing(tmp):
    env = env_for(tmp)
    waiter = armed(env, note())
    hook("clear", env, {"session_id": "sess-abc-123", "hook_event_name": "PreToolUse"})
    fire(env, waiter)
    assert REQUESTS == [], REQUESTS
    fire(env, armed(env, note()))               # control: without a clear the same steps send
    assert len(REQUESTS) == 1, REQUESTS


def t_rearm_while_waiting_does_not_double_send(tmp):
    env = env_for(tmp)
    waiter = armed(env, note(kind="permission_prompt"))
    for _ in range(2):
        p, _, spawned = quick("arm", env, note(kind="idle_prompt"))
        assert p.returncode == 0 and spawned == [], spawned
    fire(env, waiter)
    fire(env, waiter)
    assert len(REQUESTS) == 1, REQUESTS
    assert "permission" in REQUESTS[0]["body"]["text"]


def t_slow_send_never_overwrites_a_newer_arm(tmp):
    # review r1 P1: a waiter whose send is slow must not clobber the marker a later arm
    # wrote, or the new stuck episode never alerts.
    env = env_for(tmp)
    first = armed(env, note())
    gate = os.path.join(tmp, "gate")
    old = subprocess.Popen([sys.executable, "-c", HELD_SEND, gate, *first[1:]],
                           env=dict(env, CC_STUCK_DELAY="0"), stdin=subprocess.DEVNULL)
    try:
        assert wait_for(lambda: os.path.exists(gate + ".sending")), "the old waiter never sent"
        hook("clear", env, {"session_id": "sess-abc-123"})
        second = armed(env, note())
        newer = open(state(env, "sess-abc-123.json")).read()
        open(gate + ".go", "w").close()
        assert old.wait(HANG) == 0
        assert len(REQUESTS) == 1, REQUESTS                  # the old send has returned
        assert open(state(env, "sess-abc-123.json")).read() == newer, "old waiter overwrote marker"
        fire(env, second)
        assert len(REQUESTS) == 2, REQUESTS
    finally:
        old.kill()
        old.wait()


def t_held_lock_never_stalls_arm_or_clear(tmp):
    # review r2 P1: a stuck lock holder must not stall a hook.
    env = env_for(tmp, delay="30")
    os.makedirs(env["CC_STUCK_TMP"], exist_ok=True)
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys; f=open(sys.argv[1],'a'); "
                               "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); "
                               "sys.stdin.read()", state(env, "sess-abc-123.lock")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        p, slept, spawned = quick("arm", env, note())
        assert p.returncode == 0 and p.stdout == "" and spawned == [], (p, spawned)
        assert 0 < slept <= 1.5, slept          # it tried for about a second, then gave up
        open(state(env, "sess-abc-123.json"), "w").write('{"nonce": "x"}')
        p, slept, _ = quick("clear", env, {"session_id": "sess-abc-123"})
        assert p.returncode == 0 and 0 < slept <= 1.5, (p, slept)
        assert not os.path.exists(state(env, "sess-abc-123.json")), "clear lost to a held lock"
        assert holder.poll() is None, "the lock was not held throughout"
    finally:
        holder.kill()
        holder.wait()


def t_clear_works_while_disabled(tmp):
    # review r2 P1: disable, clear, re-enable before the timeout must not alert.
    env = env_for(tmp)
    waiter = armed(env, note())
    hook("clear", dict(env, CC_STUCK_ALERT="0"), {"session_id": "sess-abc-123"})
    fire(env, waiter)
    assert REQUESTS == [], REQUESTS


def t_relay_quotes_the_remote_path(tmp):
    # review r2 P1: a path with spaces/shell punctuation must reach the remote as ONE arg.
    import shlex
    home = os.path.join(tmp, "home")
    odd = os.path.join(home, "dir with spaces;touch PWNED")
    os.makedirs(odd)
    shutil.copy(SCRIPT, odd)
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir)
    rec = os.path.join(tmp, "ssh-argv.json")
    # sh wrapper: a shebang cannot carry an interpreter path with spaces (CI mirror venv)
    fake = os.path.join(tmp, "fake_ssh.py")
    open(fake, "w").write(
        "import json,sys\njson.dump(sys.argv[1:], open(%r,'w'))\n"
        "print(json.dumps({'ok': True, 'via': 'direct', 'http': 200, 'message_id': 1}))\n" % rec)
    open(os.path.join(bindir, "ssh"), "w").write(
        "#!/bin/sh\nexec %s %s \"$@\"\n" % (shlex.quote(sys.executable), shlex.quote(fake)))
    os.chmod(os.path.join(bindir, "ssh"), 0o755)
    env = env_for(tmp, tg=False, HOME=home, CC_STUCK_RELAY_HOST="fake-mini",
                  CC_STUCK_TG_DIR=os.path.join(tmp, "nope"),
                  PATH=bindir + os.pathsep + os.environ.get("PATH", ""))
    p = subprocess.run([sys.executable, os.path.join(odd, "stuck_alert.py"), "test-send"],
                       capture_output=True, text=True, env=env, timeout=HANG)
    assert json.loads(p.stdout)["ok"] is True, p
    remote = json.load(open(rec))[-1]
    toks = shlex.split(remote.replace("~/", "HOME/", 1))
    assert toks == ["python3", "HOME/dir with spaces;touch PWNED/stuck_alert.py", "relay"], toks


def t_off_switch_env(tmp):
    env = env_for(tmp, CC_STUCK_ALERT="0")
    p, _, spawned = quick("arm", env, note())
    assert p.returncode == 0 and spawned == [] and REQUESTS == [], (p, spawned)


def t_off_switch_file(tmp):
    env = env_for(tmp)
    os.makedirs(env["CC_STUCK_TMP"], exist_ok=True)
    open(state(env, "disabled"), "w").close()
    p, _, spawned = quick("arm", env, note())
    assert p.returncode == 0 and spawned == [] and REQUESTS == [], (p, spawned)


def t_off_switch_after_arm_suppresses(tmp):
    env = env_for(tmp)
    waiter = armed(env, note())
    open(state(env, "disabled"), "w").close()
    fire(env, waiter)
    assert REQUESTS == [], REQUESTS
    os.unlink(state(env, "disabled"))           # control: only the switch held it back
    fire(env, waiter)
    assert len(REQUESTS) == 1, REQUESTS


def t_planted_crash_inside_arm_fails_open(tmp):
    # UNI-3686: the crashes below all end before arm() runs (a FILE where the state dir should
    # be is caught in _disabled()). This one is planted inside arm(): the marker is written, then
    # starting the waiter fails. The hook must still exit 0 and silent, and log the error.
    env = env_for(tmp)
    p, slept, spawned = quick("arm", dict(env, STUCK_TEST_CRASH_SPAWN="1"), note())
    assert p.returncode == 0 and p.stdout == "" and p.stderr == "" and slept == 0, (p, slept)
    assert spawned == [], spawned
    assert os.path.exists(state(env, "sess-abc-123.json")), "the crash came before arm() ran"
    events = [json.loads(ln) for ln in open(state(env, "log.jsonl"))]
    assert {"event": "error", "mode": "arm"}.items() <= events[-1].items(), events


def t_planted_crash_fails_open(tmp):
    # garbage stdin, missing session, a FILE where the state dir should be, unknown mode
    blocker = os.path.join(tmp, "blocker")
    open(blocker, "w").write("x")
    env = env_for(tmp, CC_STUCK_TMP=os.path.join(blocker, "sub"))
    for mode, raw in (("arm", "{not json"), ("arm", "[]"), ("clear", ""), ("bogus", "{}"),
                      ("arm", json.dumps(note()))):
        p, slept, _ = quick(mode, env, None, raw=raw)
        assert p.returncode == 0 and p.stdout == "" and p.stderr == "" and slept == 0, (mode, p, slept)
    env = env_for(tmp)
    # review r5: the escape parent must EXIST, or the check passes with no sanitizer at all.
    outside = os.path.join(os.path.dirname(env["CC_STUCK_TMP"]), "outside")
    os.makedirs(outside, exist_ok=True)
    os.makedirs(env["CC_STUCK_TMP"], exist_ok=True)
    p, _, _ = quick("arm", env, {"session_id": "../outside/pwn"})
    assert p.returncode == 0
    assert os.listdir(outside) == [], os.listdir(outside)
    assert os.path.exists(os.path.join(env["CC_STUCK_TMP"], "outsidepwn.json"))


def t_no_config_and_no_relay_is_silent(tmp):
    env = env_for(tmp, tg=False)
    fire(env, armed(env, note()))
    assert REQUESTS == []
    log = open(state(env, "log.jsonl")).read()
    assert "send_failed" in log, log


def t_token_never_in_log_or_output(tmp):
    env = env_for(tmp)
    fire(env, armed(env, note()))
    assert len(REQUESTS) == 1, REQUESTS
    p = subprocess.run([sys.executable, SCRIPT, "test-send"], capture_output=True, text=True, env=env)
    out = json.loads(p.stdout)
    assert out["ok"] is True and out["message_id"] == 777 and out["http"] == 200, out
    assert "TEST ALERT" in REQUESTS[-1]["body"]["text"]
    blob = p.stdout + p.stderr
    for root, _, files in os.walk(env["CC_STUCK_TMP"]):
        for f in files:
            blob += open(os.path.join(root, f)).read()
    assert FAKE_TOKEN not in blob and "FAKE-token" not in blob


def t_relay_mode_allow_lists_fields(tmp):
    env = env_for(tmp)
    payload = {"host": "MacBook", "project": "P", "kind": "idle_prompt", "session": "abcd1234",
               "minutes": 15, "test": True, "text": "INJECTED", "chat_id": 1}
    p = subprocess.run([sys.executable, SCRIPT, "relay"], input=json.dumps(payload),
                       capture_output=True, text=True, env=env)
    assert json.loads(p.stdout)["ok"] is True, p.stdout
    body = REQUESTS[-1]["body"]
    assert body["chat_id"] == str(CHAT) and "INJECTED" not in body["text"], body
    assert "MacBook" in body["text"] and "TEST ALERT" in body["text"]


def t_settings_entry_shape_is_documented(tmp):
    doc = open(SCRIPT).read()
    assert 'matcher "permission_prompt|idle_prompt"' in doc and "CC_STUCK_ALERT=0" in doc


def t_default_delay_is_15_minutes(tmp):
    e = {k: v for k, v in os.environ.items() if not k.startswith("CC_STUCK")}
    p = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import stuck_alert; "
                        "print(stuck_alert._delay())" % os.path.dirname(SCRIPT)],
                       capture_output=True, text=True, env=e)
    assert p.stdout.strip() == "900.0", p


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("t_")]


def main():
    failed = 0
    for t in TESTS:
        REQUESTS.clear()
        tmp = tempfile.mkdtemp(prefix="stuck-alert-")
        try:
            t(tmp)
            print("PASS", t.__name__)
        except Exception:
            failed += 1
            print("FAIL", t.__name__)
            traceback.print_exc()
        finally:
            time.sleep(0.3)
            shutil.rmtree(tmp, ignore_errors=True)
    print("%d/%d passed" % (len(TESTS) - failed, len(TESTS)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
