#!/usr/bin/env python3
"""Stuck-session alert: tell Phill on Telegram when a Claude Code session has been
waiting on him for 15 minutes (RA-8140).

Wired as hooks (NEW entries only; nothing existing changes):
  Notification  matcher "permission_prompt|idle_prompt"   ->  stuck_alert.py arm
  UserPromptSubmit, PreToolUse, Stop, SessionEnd          ->  stuck_alert.py clear

`arm` writes <tmp>/cc-stuck/<session>.json and starts one detached child that sleeps
CC_STUCK_DELAY seconds (default 900). If the marker is still there with the same nonce
when it wakes, the session is still waiting: one alert is sent and the marker is marked
sent, so it never repeats until something clears it. Any activity (`clear`) deletes it.

FAIL-OPEN, ALWAYS. Every path is wrapped; the hook prints nothing, exits 0, and never
blocks or slows a session (arm/clear do only a file write/unlink and a spawn).

Off switch: CC_STUCK_ALERT=0 in the environment, or a file <tmp>/cc-stuck/disabled.

Sending. On a machine with the Telegram channel config (~/.claude/channels/telegram:
.env holding TELEGRAM_BOT_TOKEN, access.json holding allowFrom) the child posts directly.
The token is read only inside the child, only into memory, sent only in the request URL
to api.telegram.org, and never logged, printed or put on a command line. A machine
without that config (the MacBook) relays: `ssh -o BatchMode=yes <host> python3 <this
script> relay` with a small JSON of allow-listed fields on stdin, so the token never
leaves the Mini and is never copied. Relay host: CC_STUCK_RELAY_HOST (default nexus-mini).

Other modes: `test-send` sends ONE alert labelled TEST and prints {ok, http, message_id}.
Test-only overrides: CC_STUCK_TMP, CC_STUCK_DELAY, CC_STUCK_TG_DIR, CC_STUCK_API_BASE,
CC_STUCK_RELAY_HOST=none (disables relay).
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid

KINDS = {"permission_prompt": "waiting for a permission decision",
         "idle_prompt": "idle, waiting for your input"}


def _tmpdir():
    d = os.environ.get("CC_STUCK_TMP") or os.path.join(tempfile.gettempdir(), "cc-stuck")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _disabled():
    if os.environ.get("CC_STUCK_ALERT", "1").strip().lower() in ("0", "false", "off", "no"):
        return True
    try:
        return os.path.exists(os.path.join(_tmpdir(), "disabled"))
    except OSError:
        return True


def _safe_id(s):
    s = "".join(ch for ch in str(s or "") if ch.isalnum() or ch in "-_")[:80]
    return s or None


def _marker(sid):
    return os.path.join(_tmpdir(), sid + ".json")


class _SessionLock(object):
    """Exclusive per-session lock around every marker transition (arm/clear/wait), so a
    waiter whose send was slow cannot overwrite a marker a later arm wrote (review r1).
    Never held across the network send. No fcntl -> no-op (fail open).
    Acquire is bounded (review r2): a stuck holder never stalls a hook; after
    `timeout` seconds `held` is False and the caller decides what is safe."""

    def __init__(self, sid, timeout=1.0):
        self.path = os.path.join(_tmpdir(), sid + ".lock")
        self.fh = None
        self.timeout = timeout
        self.held = True

    def __enter__(self):
        try:
            import fcntl
        except ImportError:
            return self
        self.fh = open(self.path, "a")
        end = time.time() + self.timeout
        while True:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (BlockingIOError, OSError):
                if time.time() >= end:
                    self.held = False
                    return self
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self.fh is not None:
            self.fh.close()         # closing releases the flock
        return False


def _read_marker(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _log(event, **fields):
    """Small local trace. Callers pass only allow-listed, non-secret fields."""
    try:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **fields}
        with open(os.path.join(_tmpdir(), "log.jsonl"), "a") as fh:
            fh.write(json.dumps(rec) + "\n")
    except Exception:
        pass


def _read_stdin():
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        d = json.loads(sys.stdin.read() or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _delay():
    try:
        return max(0.0, float(os.environ.get("CC_STUCK_DELAY", "900")))
    except ValueError:
        return 900.0


def _write_atomic(path, obj):
    tmp = path + ".tmp-%d" % os.getpid()
    with open(tmp, "w") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


# ---- hook modes ------------------------------------------------------------------

def arm(payload):
    sid = _safe_id(payload.get("session_id"))
    if not sid:
        return
    kind = payload.get("notification_type") or ""
    if kind not in KINDS:
        msg = (payload.get("message") or "").lower()
        kind = "permission_prompt" if "permission" in msg else "idle_prompt"
    path = _marker(sid)
    m = {"session_id": sid, "nonce": uuid.uuid4().hex, "armed_at": time.time(),
         "kind": kind, "project": os.path.basename(str(payload.get("cwd") or ""))[:60],
         "host": socket.gethostname().split(".")[0][:40], "sent": False}
    with _SessionLock(sid) as lk:
        if not lk.held:
            return                  # lock stuck: skip this arm rather than stall (fail open)
        if os.path.exists(path):
            return                  # already waiting: keep the original clock, no 2nd child
        _write_atomic(path, m)
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "_wait", sid, m["nonce"]],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    _log("armed", session=sid[:8], kind=kind)


def clear(payload):
    sid = _safe_id(payload.get("session_id"))
    if sid:
        if not os.path.exists(_marker(sid)):
            return                  # common case: nothing armed, skip the lock entirely
        with _SessionLock(sid):    # unlink even if the lock is stuck: clearing is always safe
            try:
                os.unlink(_marker(sid))
                _log("cleared", session=sid[:8])
            except FileNotFoundError:
                pass


def wait(sid, nonce):
    time.sleep(_delay())
    path = _marker(sid)
    with _SessionLock(sid, timeout=30) as lk:
        if not lk.held:
            return
        m = _read_marker(path)
        if (m is None or m.get("nonce") != nonce or m.get("sent") or m.get("sending")
                or _disabled()):
            return                  # cleared, re-armed, already sent, or switched off
        m["sending"] = True         # claim it, so a duplicate waiter for this nonce stops
        _write_atomic(path, m)
    mins = max(1, int(round((time.time() - float(m.get("armed_at", time.time()))) / 60)))
    res = send({"host": m.get("host"), "project": m.get("project"), "kind": m.get("kind"),
                "session": sid[:8], "minutes": mins, "test": False})
    with _SessionLock(sid, timeout=30) as lk:
        if not lk.held:
            return
        cur = _read_marker(path)
        if cur is None or cur.get("nonce") != nonce:
            return                  # cleared or re-armed during the send: never overwrite
        cur["sent"] = True
        cur["send_ok"] = bool(res.get("ok"))
        _write_atomic(path, cur)


# ---- sending ---------------------------------------------------------------------

def _clean(v, n):
    return "".join(ch for ch in str(v or "") if ch.isprintable())[:n]


def compose(f):
    kind = KINDS.get(f.get("kind"), "waiting")
    head = "TEST ALERT (no action needed) - " if f.get("test") else ""
    return ("%sClaude Code session stuck %s min: %s\nmachine: %s\nproject: %s\nsession: %s"
            % (head, _clean(f.get("minutes"), 4) or "?", kind, _clean(f.get("host"), 40),
               _clean(f.get("project"), 60) or "?", _clean(f.get("session"), 8)))


def _tg_dir():
    return os.environ.get("CC_STUCK_TG_DIR") or os.path.expanduser("~/.claude/channels/telegram")


def _tg_config():
    """(token, chat_id) or (None, None). Token stays a local variable of the caller."""
    d = _tg_dir()
    try:
        token = None
        with open(os.path.join(d, ".env")) as fh:
            for line in fh:
                if line.startswith("TELEGRAM_BOT_TOKEN="):
                    token = line.split("=", 1)[1].strip().strip("'\"")
        with open(os.path.join(d, "access.json")) as fh:
            allow = json.load(fh).get("allowFrom") or []
        chat = str(allow[0]) if allow else None
        return (token, chat) if token and chat else (None, None)
    except Exception:
        return None, None


def _send_direct(text):
    import urllib.request
    token, chat = _tg_config()
    if not token:
        return {"ok": False, "via": "direct", "error": "no telegram config"}
    base = os.environ.get("CC_STUCK_API_BASE", "https://api.telegram.org")
    req = urllib.request.Request(
        "%s/bot%s/sendMessage" % (base, token),
        data=json.dumps({"chat_id": chat, "text": text,
                         "disable_web_page_preview": True}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    del token
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read().decode() or "{}")
            return {"ok": bool(body.get("ok")), "via": "direct", "http": r.status,
                    "message_id": (body.get("result") or {}).get("message_id")}
    except Exception as e:          # the exception text can carry the URL: never keep it
        return {"ok": False, "via": "direct", "error": type(e).__name__,
                "http": getattr(e, "code", None)}


def _send_relay(fields):
    host = os.environ.get("CC_STUCK_RELAY_HOST", "nexus-mini")
    if host.lower() == "none":
        return {"ok": False, "via": "relay", "error": "relay disabled"}
    script = os.path.abspath(__file__)
    home = os.path.expanduser("~")
    import shlex
    remote = ("~/" + shlex.quote(os.path.relpath(script, home))
              if script.startswith(home + os.sep) else shlex.quote(script))
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host,
                            "python3 %s relay" % remote],
                           input=json.dumps(fields), capture_output=True, text=True, timeout=40)
        out = json.loads((p.stdout or "{}").strip().splitlines()[-1])
        out["via"] = "relay:" + out.get("via", "?")
        return out
    except Exception as e:
        return {"ok": False, "via": "relay", "error": type(e).__name__}


def send(fields):
    token, _ = _tg_config()
    local = bool(token)
    del token
    res = _send_direct(compose(fields)) if local else _send_relay(fields)
    _log("sent" if res.get("ok") else "send_failed", test=bool(fields.get("test")),
         **{k: res.get(k) for k in ("via", "http", "message_id", "error")})
    return res


def relay(payload):
    allowed = {k: payload.get(k) for k in ("host", "project", "kind", "session", "minutes", "test")}
    token, _ = _tg_config()
    ok = bool(token)
    del token
    res = _send_direct(compose(allowed)) if ok else {"ok": False, "error": "no telegram config"}
    _log("relayed" if res.get("ok") else "relay_failed", test=bool(allowed.get("test")),
         http=res.get("http"), error=res.get("error"))
    print(json.dumps({k: res.get(k) for k in ("ok", "via", "http", "message_id", "error")}))


def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    try:
        if mode == "test-send":
            res = send({"host": socket.gethostname().split(".")[0], "project": "stuck_alert.py",
                        "kind": "idle_prompt", "session": "test", "minutes": 15, "test": True})
            print(json.dumps({k: res.get(k) for k in ("ok", "via", "http", "message_id", "error")}))
            return 0
        if mode == "relay":
            relay(_read_stdin())
            return 0
        if mode == "_wait" and len(argv) >= 4:
            wait(argv[2], argv[3])
            return 0
        payload = _read_stdin()
        if mode == "clear":         # clear even when switched off (review r2)
            clear(payload)
            return 0
        if _disabled():
            return 0
        if mode == "arm":
            arm(payload)
        elif mode == "clear":
            clear(payload)
    except BaseException:           # fail open, whatever happened
        try:
            _log("error", mode=mode)
        except BaseException:
            pass
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv)
        sys.stdout.flush()
    except BaseException:
        pass
    sys.exit(0)
