"""Controls for hooks/Notification/stuck_alert.py (RA-8140).

Runs the real script as a subprocess against a fake Telegram API on localhost, with
the 15-minute delay shortened to ~1s. No network, no real token.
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
SLOW = {"s": 0}


class FakeTG(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        REQUESTS.append({"path": self.path, "body": json.loads(body)})
        time.sleep(SLOW["s"])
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


def hook(mode, env, payload, raw=None):
    t = time.time()
    p = subprocess.run([sys.executable, SCRIPT, mode], input=raw if raw is not None else json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=10)
    return p, time.time() - t


def note(sid="sess-abc-123", kind="idle_prompt"):
    return {"session_id": sid, "hook_event_name": "Notification", "notification_type": kind,
            "cwd": "/Users/x/Projects/Demo", "message": "Claude is waiting for your input"}


def wait_for(pred, timeout=6):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return pred()


def t_arm_then_timeout_sends_exactly_one(tmp):
    env = env_for(tmp)
    p, dt = hook("arm", env, note())
    assert p.returncode == 0 and p.stdout == "" and dt < 2, (p, dt)
    assert wait_for(lambda: len(REQUESTS) == 1), REQUESTS
    time.sleep(1.5)
    assert len(REQUESTS) == 1, REQUESTS
    r = REQUESTS[0]
    assert r["path"] == "/bot%s/sendMessage" % FAKE_TOKEN
    assert r["body"]["chat_id"] == str(CHAT)
    text = r["body"]["text"]
    assert "stuck" in text and "Demo" in text and "sess-abc" in text and "TEST" not in text, text


def t_clear_before_timeout_sends_nothing(tmp):
    env = env_for(tmp, delay="1.5")
    hook("arm", env, note())
    hook("clear", env, {"session_id": "sess-abc-123", "hook_event_name": "PreToolUse"})
    time.sleep(2.5)
    assert REQUESTS == [], REQUESTS


def t_rearm_while_waiting_does_not_double_send(tmp):
    env = env_for(tmp)
    hook("arm", env, note(kind="permission_prompt"))
    hook("arm", env, note(kind="idle_prompt"))
    hook("arm", env, note(kind="idle_prompt"))
    assert wait_for(lambda: len(REQUESTS) >= 1)
    time.sleep(1.5)
    assert len(REQUESTS) == 1, REQUESTS
    assert "permission" in REQUESTS[0]["body"]["text"]


def t_slow_send_never_overwrites_a_newer_arm(tmp):
    # review r1 P1: a waiter whose send is slow must not clobber the marker a later arm
    # wrote, or the new stuck episode never alerts.
    SLOW["s"] = 2
    try:
        env = env_for(tmp, delay="0.3")
        hook("arm", env, note())
        assert wait_for(lambda: len(REQUESTS) == 1)          # old send now held 2s
        hook("clear", env, {"session_id": "sess-abc-123"})
        hook("arm", dict(env, CC_STUCK_DELAY="3.5"), note())
        marker = os.path.join(env["CC_STUCK_TMP"], "cc-stuck", "sess-abc-123.json")
        if not os.path.exists(marker):
            marker = os.path.join(env["CC_STUCK_TMP"], "sess-abc-123.json")
        new_nonce = json.load(open(marker))["nonce"]
        time.sleep(2.5)                                       # old send has returned
        assert json.load(open(marker))["nonce"] == new_nonce, "old waiter overwrote marker"
        assert wait_for(lambda: len(REQUESTS) == 2, timeout=6), REQUESTS
    finally:
        SLOW["s"] = 0


def t_held_lock_never_stalls_arm_or_clear(tmp):
    # review r2 P1: a stuck lock holder must not stall a hook.
    env = env_for(tmp, delay="30")
    state = env["CC_STUCK_TMP"]
    os.makedirs(state, exist_ok=True)
    # The holder keeps the lock until it is killed, so a hook that waited for it would
    # never return inside hook()'s 10 s limit. A hook that returns while the holder is
    # still alive did not wait. No stopwatch: on a loaded runner a 1 s lock bound plus
    # interpreter start took 3.09 s against the old `dt < 3` (UNI-3598).
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time; f=open(sys.argv[1],'a'); "
                               "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); time.sleep(600)",
                               os.path.join(state, "sess-abc-123.lock")], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        p, dt = hook("arm", env, note())
        assert p.returncode == 0 and p.stdout == "", (p, dt)
        assert holder.poll() is None, "the lock was released before arm returned"
        open(os.path.join(state, "sess-abc-123.json"), "w").write('{"nonce": "x"}')
        p, dt = hook("clear", env, {"session_id": "sess-abc-123"})
        assert p.returncode == 0, (p, dt)
        assert holder.poll() is None, "the lock was released before clear returned"
        assert not os.path.exists(os.path.join(state, "sess-abc-123.json")), "clear lost to a held lock"
    finally:
        holder.kill()
        holder.wait()


def t_clear_works_while_disabled(tmp):
    # review r2 P1: disable, clear, re-enable before the timeout must not alert.
    env = env_for(tmp, delay="1.5")
    hook("arm", env, note())
    hook("clear", dict(env, CC_STUCK_ALERT="0"), {"session_id": "sess-abc-123"})
    time.sleep(2.5)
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
                       capture_output=True, text=True, env=env, timeout=20)
    assert json.loads(p.stdout)["ok"] is True, p
    remote = json.load(open(rec))[-1]
    toks = shlex.split(remote.replace("~/", "HOME/", 1))
    assert toks == ["python3", "HOME/dir with spaces;touch PWNED/stuck_alert.py", "relay"], toks


def t_off_switch_env(tmp):
    env = env_for(tmp, CC_STUCK_ALERT="0")
    hook("arm", env, note())
    time.sleep(2)
    assert REQUESTS == []


def t_off_switch_file(tmp):
    env = env_for(tmp)
    os.makedirs(env["CC_STUCK_TMP"], exist_ok=True)
    open(os.path.join(env["CC_STUCK_TMP"], "disabled"), "w").close()
    hook("arm", env, note())
    time.sleep(2)
    assert REQUESTS == []


def t_off_switch_after_arm_suppresses(tmp):
    env = env_for(tmp, delay="1.5")
    hook("arm", env, note())
    open(os.path.join(env["CC_STUCK_TMP"], "disabled"), "w").close()
    time.sleep(2.5)
    assert REQUESTS == []


def t_planted_crash_fails_open(tmp):
    # garbage stdin, missing session, a FILE where the state dir should be, unknown mode
    blocker = os.path.join(tmp, "blocker")
    open(blocker, "w").write("x")
    env = env_for(tmp, CC_STUCK_TMP=os.path.join(blocker, "sub"))
    for mode, raw in (("arm", "{not json"), ("arm", "[]"), ("clear", ""), ("bogus", "{}"),
                      ("arm", json.dumps(note()))):
        p, dt = hook(mode, env, None, raw=raw)
        assert p.returncode == 0 and p.stdout == "" and p.stderr == "" and dt < 2, (mode, p, dt)
    env = env_for(tmp)
    # review r5: the escape parent must EXIST, or the check passes with no sanitizer at all.
    outside = os.path.join(os.path.dirname(env["CC_STUCK_TMP"]), "outside")
    os.makedirs(outside, exist_ok=True)
    os.makedirs(env["CC_STUCK_TMP"], exist_ok=True)
    p, _ = hook("arm", env, {"session_id": "../outside/pwn"})
    assert p.returncode == 0
    assert os.listdir(outside) == [], os.listdir(outside)
    assert os.path.exists(os.path.join(env["CC_STUCK_TMP"], "outsidepwn.json"))


def t_no_config_and_no_relay_is_silent(tmp):
    env = env_for(tmp, tg=False)
    p, _ = hook("arm", env, note())
    assert p.returncode == 0
    # Wait for the waiter's own row, not a fixed 2 s: on a loaded runner the detached
    # waiter had not written it yet (UNI-3598).
    log_path = os.path.join(env["CC_STUCK_TMP"], "log.jsonl")
    read = lambda: open(log_path).read() if os.path.exists(log_path) else ""
    assert wait_for(lambda: "send_failed" in read(), timeout=60), read()
    assert REQUESTS == []


def t_token_never_in_log_or_output(tmp):
    env = env_for(tmp)
    hook("arm", env, note())
    assert wait_for(lambda: len(REQUESTS) == 1)
    time.sleep(0.5)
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
