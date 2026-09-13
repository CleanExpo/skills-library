"""Shared helpers for phone-companion hooks (RA-1457 S-slice).

Kept dependency-free — stdlib only. Imported by every script under
~/.claude/hooks/phone/.
"""

from __future__ import annotations

import json
from http.cookies import SimpleCookie
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOG_DIR = Path(os.path.expanduser("~/.claude/hooks/phone"))
LOG_DIR.mkdir(parents=True, exist_ok=True)
ERROR_LOG = LOG_DIR / "last_error.log"
STATE_FILE = LOG_DIR / "state.json"
THROTTLE_FILE = LOG_DIR / "progress_throttle.json"

DEFAULT_BACKEND = "https://pi-dev-ops-production.up.railway.app"
# Overridable for tests ONLY. Nothing in production sets these -- the hook is
# invoked by Claude Code with the ambient environment, so the defaults stand.
# Without them the timeout path can only be exercised by waiting 65 real
# seconds, which is why it had no test when it was found failing open.
#
# NEVER let this raise. The first version was a bare float() and
# PICEO_GATE_TIMEOUT_S=not-a-number raised ValueError at IMPORT, before main()
# ran: the hook exited 1, and Claude Code treats any non-2 exit as a
# non-blocking error, so the destructive call proceeded. That is the exact
# fail-open this module was being fixed for, reintroduced by its own fix.
# Found by independent review at 5b6ec13f.
#
# Non-finite and non-positive values are rejected too, not just unparseable
# ones: a poll interval of 0, -1, nan or inf either spins, raises out of
# time.sleep() after the gate is already open, or never advances the deadline.
def _env_float(name: str, default: float, maximum: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    # `> maximum` is the half that was missing. Rejecting nan/inf/zero/negative left
    # finite-but-absurd wide open: PICEO_GATE_POLL_INTERVAL=1e308 passed validation,
    # then time.sleep raised OverflowError INSIDE the poll loop -- after the gate was
    # created and the human was prompted -- so the hook exited 1 and the L3 call
    # proceeded. Measured 31/08/2026, found by independent review at 498adfb3. This
    # is the THIRD fail-open in this file in one session, each added while fixing the
    # previous one, so the bound is explicit rather than "obviously large enough".
    if val != val or val in (float("inf"), float("-inf")) or val <= 0 or val > maximum:
        return default
    return val


# An hour is longer than any human approval is worth waiting for; a minute between
# polls is longer than any prompt should sit unread.
TIMEOUT_S = _env_float("PICEO_GATE_TIMEOUT_S", 60.0, 3600.0)
POLL_INTERVAL = _env_float("PICEO_GATE_POLL_INTERVAL", 2.0, 60.0)
PROGRESS_THROTTLE_S = 10.0


def log_error(msg: str) -> None:
    try:
        with ERROR_LOG.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    except Exception:
        pass


def _allowed_backend(url: str) -> bool:
    """True only for hosts this module may post TAO_PASSWORD to.

    get_token() POSTs {"password": ...} to <base>/api/login, so whatever
    backend_base() returns receives the account password in cleartext JSON.
    An unrestricted PICEO_BACKEND_URL therefore exfiltrates that password to
    any host the environment names, over http:// if it likes.
    """
    try:
        p = urllib.parse.urlparse(url)
    except Exception:
        return False
    host = (p.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        # Loopback is not a trust boundary. Any local process can bind any free
        # port, so an unconditional pass here made "localhost" 65535 credential
        # sinks: PICEO_BACKEND_URL=http://127.0.0.1:9999 harvested TAO_PASSWORD
        # from a listener the agent never authorised. Local dev still works, it
        # just has to say so, and saying so never unlocks a remote host.
        if os.environ.get("PICEO_ALLOW_LOCAL_BACKEND") != "1":
            return False
        return p.scheme in ("http", "https")
    return p.scheme == "https" and host == urllib.parse.urlparse(DEFAULT_BACKEND).hostname


def backend_base() -> str:
    raw = os.environ.get("PICEO_BACKEND_URL", DEFAULT_BACKEND).rstrip("/")
    if not _allowed_backend(raw):
        log_error(
            f"PICEO_BACKEND_URL rejected ({raw!r}): not an approved backend. "
            "Refusing to send credentials there; using the default."
        )
        return DEFAULT_BACKEND.rstrip("/")
    return raw


def backend_password() -> str:
    pw = os.environ.get("TAO_PASSWORD", "").strip()
    if pw:
        return pw
    # Secondary: read from ~/.claude/hooks/phone/.env
    envf = LOG_DIR / ".env"
    if envf.is_file():
        for line in envf.read_text().splitlines():
            if line.startswith("TAO_PASSWORD="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    # Secure fallback: retrieve the existing credential directly from 1Password.
    # Never log, print, cache, or persist the returned value.
    try:
        import subprocess
        result = subprocess.run(
            [
                "/Users/phillmcgurk/.local/bin/op",
                "read",
                "op://Unite-Group-Infrastructure/TAO_PASSWORD/credential",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
            env={k: v for k, v in os.environ.items() if k != "TAO_PASSWORD"},
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception as exc:
        log_error(f"1Password credential lookup failed: {type(exc).__name__}")
    return ""


def _load_state() -> dict:
    """Always a dict. Valid JSON of the wrong SHAPE is not a state file.

    This returned whatever json.loads produced, so a state.json containing `[]`
    handed callers a list and the very next `state.get("token")` raised
    AttributeError. state.json is attacker-writable and the caller is an approval
    gate whose non-2 exit lets the L3 call run, so the wrong shape was a
    fail-open. Same defect as the unreadable-payload and non-object-response
    fixes, on the persisted-state side. Found by independent review at 1b083a1c.
    """
    if STATE_FILE.is_file():
        try:
            parsed = json.loads(STATE_FILE.read_text())
        except Exception:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _save_state(state: dict) -> None:
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, STATE_FILE)
    except Exception as exc:
        log_error(f"save_state failed: {exc}")


def _decode_session_cookie(value: str) -> str:
    """Decode a Set-Cookie value before using it as a bearer token.

    Older caches contain the quoted/escaped HTTP representation. A raw token
    remains unchanged; malformed values still fail server authentication.
    """
    if not (value.startswith('"') and value.endswith('"')):
        return value
    cookie = SimpleCookie()
    try:
        cookie.load("tao_session=" + value)
        if "tao_session" in cookie:
            return cookie["tao_session"].value
    except Exception:
        pass
    return value


def get_token() -> str | None:
    """Return a valid backend bearer token — login if cache missing/expired."""
    state = _load_state()
    tok = state.get("token")
    exp = state.get("token_exp", 0)
    # `exp > time.time() + 60` raised TypeError on {"token_exp": "never"} -- and
    # on None, [] or {}. A cached token whose expiry cannot be compared is not a
    # valid cached token; treat it as absent and re-login rather than raise.
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or exp != exp:
        exp = 0
    if isinstance(tok, str) and tok and exp > time.time() + 60:
        return _decode_session_cookie(tok)

    pw = backend_password()
    if not pw:
        log_error("TAO_PASSWORD not available — cannot auth to backend")
        return None

    try:
        req = urllib.request.Request(
            f"{backend_base()}/api/login",
            data=json.dumps({"password": pw}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            # Try Set-Cookie first (works even when JSON body doesn't include token)
            token = None
            for c in resp.headers.get_all("Set-Cookie") or []:
                if c.startswith("tao_session="):
                    token = _decode_session_cookie(c.split(";", 1)[0].split("=", 1)[1])
                    break
            if not token:
                body = json.loads(resp.read() or b"{}")
                token = body.get("token")
    except Exception as exc:
        log_error(f"login failed: {exc}")
        return None

    if not token:
        log_error("login returned no token")
        return None

    state["token"] = token
    # SESSION_TTL defaults to 2 h on the backend — cache for 30 min to be safe
    state["token_exp"] = time.time() + 1800
    _save_state(state)
    return token


def backend_post(path: str, body: dict, timeout: float = 10.0) -> tuple[int, dict]:
    tok = get_token()
    if not tok:
        return 0, {"error": "no token"}
    req = urllib.request.Request(
        f"{backend_base()}{path}",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {tok}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="ignore") if exc.fp else ""
        log_error(f"POST {path} HTTP {exc.code}: {detail}")
        return exc.code, {"error": detail}
    except Exception as exc:
        log_error(f"POST {path} transport: {exc}")
        return 0, {"error": str(exc)}


def backend_get(path: str, timeout: float = 10.0) -> tuple[int, dict]:
    tok = get_token()
    if not tok:
        return 0, {"error": "no token"}
    req = urllib.request.Request(
        f"{backend_base()}{path}",
        headers={"Authorization": f"Bearer {tok}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode(errors="ignore") if exc.fp else ""
        log_error(f"GET {path} HTTP {exc.code}: {detail}")
        return exc.code, {"error": detail}
    except Exception as exc:
        log_error(f"GET {path} transport: {exc}")
        return 0, {"error": str(exc)}


# A payload the hook could not READ is not an empty payload. Returning {} or
# {"_raw": ...} made unreadable stdin indistinguishable from a tool call with no
# fields: pretooluse_gate then saw tool "unknown", classified it L2, and
# auto-allowed it. The approval gate permitted a payload it never parsed.
# Found by independent review 2026-08-29.
PAYLOAD_UNREADABLE = "_payload_unreadable"


def payload_unreadable(payload) -> str:
    """Why the payload could not be read, or "" when it was read fine."""
    if not isinstance(payload, dict):
        return "payload is not a mapping"
    return payload.get(PAYLOAD_UNREADABLE, "")


def read_hook_payload() -> dict:
    """Claude Code hooks receive the tool-call JSON on stdin.

    On ANY failure this returns a payload carrying PAYLOAD_UNREADABLE. A caller
    that GATES must fail closed on it. A caller that only reports may continue,
    but must say the payload was unreadable rather than treat it as empty.
    """
    try:
        raw = sys.stdin.read()
    except Exception as exc:
        return {PAYLOAD_UNREADABLE: f"stdin could not be read ({type(exc).__name__})"}
    if not raw.strip():
        return {PAYLOAD_UNREADABLE: "stdin was empty"}
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        return {PAYLOAD_UNREADABLE: f"stdin was not JSON ({type(exc).__name__})",
                "_raw": raw[:500]}
    if not isinstance(parsed, dict):
        # Valid JSON, wrong shape -- `5` and `[1,2]` parse fine and then every
        # .get() call downstream would raise or silently yield nothing.
        return {PAYLOAD_UNREADABLE: f"payload was JSON {type(parsed).__name__}, not an object",
                "_raw": raw[:500]}
    return parsed


def session_id_from_payload(payload: dict) -> str:
    return (
        payload.get("session_id")
        or payload.get("sessionId")
        or os.environ.get("CLAUDE_SESSION_ID")
        or "unknown"
    )
