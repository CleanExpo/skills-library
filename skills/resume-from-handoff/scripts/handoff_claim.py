#!/usr/bin/env python3
"""Exclusive claim on a session handoff file (UNI-3935). Python 3.9+, stdlib only.

On 13/12/2026 two Claude sessions resumed the same handoff and both acted on it, each
unaware of the other. A resume now takes a claim first: a sidecar file
`<handoff>.claim.json` holding session id, hostname and UTC times.

  acquire  create the sidecar with O_CREAT|O_EXCL. The same session renews it. Another
           session is refused while the claim is fresh and told who holds it. After the
           two-hour expiry a session may take it over.
  release  only the holder may release; the sidecar is then removed.
  status   print the claim, change nothing.

Every read-modify-write of the sidecar happens under a short flock on
`<handoff>.claim.lock`, so two contenders (including two racing for a stale takeover)
cannot both win. A malformed sidecar is evidence: the run stops and never overwrites it.
Symlinked handoff, sidecar or lock file are refused. A missing session identity is refused.

Exit codes: 0 done, 2 refused (fresh claim held by another / not the holder),
3 cannot proceed safely (malformed or unsafe claim, no identity, lock unavailable, bad input).

Limit: cross-machine exclusion needs a shared filesystem with atomic create and working
flock. Independently synced copies of a folder cannot guarantee it.

Usage: handoff_claim.py {acquire|release|status} <handoff-file> [--session ID] [--ttl SECONDS]
       [--now ISO-UTC]   (--now exists for tests)
Session id defaults to $CLAUDE_CODE_SESSION_ID, which Claude Code sets in every session.
"""
import argparse
import json
import os
import socket
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

try:
    import fcntl
except ImportError:  # no locking available: every command refuses rather than guess
    fcntl = None

TTL_SECONDS = 2 * 60 * 60
TTL_MIN, TTL_MAX = 60, 7 * 24 * 60 * 60  # a claim lasts at least a minute, at most a week
LOCK_WAIT_SECONDS = 10.0
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
FIELDS = ("session_id", "hostname", "acquired_at", "expires_at")


class ClaimError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _fmt(moment):
    return moment.strftime(TIME_FORMAT)


def _parse_time(text):
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=timezone.utc)


def _paths(handoff):
    handoff = os.path.abspath(handoff)
    return handoff, handoff + ".claim.json", handoff + ".claim.lock"


def _refuse_link(path):
    if os.path.islink(path):
        raise ClaimError(3, f"unsafe: {path} is a symbolic link; refusing")


def _checked_handoff(handoff):
    """The one place every command checks the handoff path: a regular file, never a link."""
    handoff, sidecar, lock_path = _paths(handoff)
    _refuse_link(handoff)
    if not os.path.isfile(handoff):
        raise ClaimError(3, f"handoff {handoff} is not a regular file; refusing")
    return handoff, sidecar, lock_path


def _checked_ttl(ttl):
    if not isinstance(ttl, int) or not TTL_MIN <= ttl <= TTL_MAX:
        raise ClaimError(3, f"expiry must be {TTL_MIN} to {TTL_MAX} seconds; refusing")
    return ttl


def _open_lock(lock_path):
    if fcntl is None:
        raise ClaimError(3, "locking unavailable on this platform; refusing")
    _refuse_link(lock_path)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise ClaimError(3, f"cannot open lock {lock_path}: {exc}")
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise ClaimError(3, f"lock {lock_path} busy for {LOCK_WAIT_SECONDS:.0f}s; refusing")
            time.sleep(0.01)


def _read_claim(sidecar):
    """Return the claim dict, or None when no sidecar exists. Malformed raises code 3."""
    _refuse_link(sidecar)
    try:
        with open(sidecar, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ClaimError(3, f"cannot read {sidecar}: {exc}")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        for key in FIELDS:
            if not isinstance(data.get(key), str) or not data[key]:
                raise ValueError(f"missing or empty {key}")
        _parse_time(data["acquired_at"])
        _parse_time(data["expires_at"])
    except ValueError as exc:
        raise ClaimError(3, f"malformed claim {sidecar} ({exc}); left untouched, inspect it by hand")
    return data


def _record(session, hostname, acquired_at, now, ttl, extra=None):
    rec = {"session_id": session, "hostname": hostname, "acquired_at": _fmt(acquired_at),
           "expires_at": _fmt(now + timedelta(seconds=ttl))}
    if now != acquired_at:
        rec["renewed_at"] = _fmt(now)
    rec.update(extra or {})
    return rec


def _create_exclusive(sidecar, rec):
    fd = os.open(sidecar, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        try:
            os.unlink(sidecar)  # our own half-written file, created a moment ago
        except OSError:
            pass
        raise


def _replace_atomic(sidecar, rec):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(sidecar), prefix=".claim-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, sidecar)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _describe(claim):
    return (f"held by session {claim['session_id']} on {claim['hostname']}, "
            f"claimed {claim['acquired_at']}, expires {claim['expires_at']}")


def _need_session(session):
    if not session or not session.strip():
        raise ClaimError(3, "no session identity (pass --session or set CLAUDE_CODE_SESSION_ID); refusing")
    return session.strip()


def acquire(handoff, session, hostname=None, now=None, ttl=TTL_SECONDS):
    """Take, renew or take over the claim. Returns (outcome, record)."""
    session = _need_session(session)
    hostname = hostname or socket.gethostname()
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    ttl = _checked_ttl(ttl)
    handoff, sidecar, lock_path = _checked_handoff(handoff)
    lock_fd = _open_lock(lock_path)
    try:
        claim = _read_claim(sidecar)
        if claim is None:
            rec = _record(session, hostname, now, now, ttl)
            try:
                _create_exclusive(sidecar, rec)
            except FileExistsError:
                raise ClaimError(3, f"{sidecar} appeared while locked; another writer ignores the lock")
            return "CLAIMED", rec
        if claim["session_id"] == session:
            rec = _record(session, hostname, _parse_time(claim["acquired_at"]), now, ttl)
            _replace_atomic(sidecar, rec)
            return "RENEWED", rec
        if _parse_time(claim["expires_at"]) > now:
            raise ClaimError(2, "REFUSED: handoff " + _describe(claim))
        rec = _record(session, hostname, now, now, ttl,
                      {"took_over_from": claim["session_id"], "took_over_from_host": claim["hostname"]})
        _replace_atomic(sidecar, rec)
        return "TOOK_OVER", rec
    finally:
        os.close(lock_fd)  # closing the descriptor drops the flock


def release(handoff, session):
    session = _need_session(session)
    handoff, sidecar, lock_path = _checked_handoff(handoff)
    lock_fd = _open_lock(lock_path)
    try:
        claim = _read_claim(sidecar)
        if claim is None:
            return "NO_CLAIM", None
        if claim["session_id"] != session:
            raise ClaimError(2, "REFUSED: only the holder releases; handoff " + _describe(claim))
        os.unlink(sidecar)
        return "RELEASED", claim
    finally:
        os.close(lock_fd)


def status(handoff):
    """Read-only: never creates the lock. acquire always makes the lock before any claim, so
    no lock file means no claim can be mid-write."""
    handoff, sidecar, lock_path = _checked_handoff(handoff)
    _refuse_link(lock_path)
    if not os.path.exists(lock_path):
        return _read_claim(sidecar)
    lock_fd = _open_lock(lock_path)
    try:
        return _read_claim(sidecar)
    finally:
        os.close(lock_fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Exclusive claim on a session handoff.")
    parser.add_argument("command", choices=("acquire", "release", "status"))
    parser.add_argument("handoff")
    parser.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    parser.add_argument("--ttl", type=int, default=TTL_SECONDS)
    parser.add_argument("--now", default=None)
    args = parser.parse_args(argv)
    try:
        now = _parse_time(args.now) if args.now else None
        if args.command == "acquire":
            outcome, rec = acquire(args.handoff, args.session, now=now, ttl=args.ttl)
            print(f"{outcome}: session {rec['session_id']} on {rec['hostname']}, expires {rec['expires_at']}")
        elif args.command == "release":
            outcome, rec = release(args.handoff, args.session)
            print(outcome if rec is None else f"{outcome}: session {rec['session_id']}")
        else:
            claim = status(args.handoff)
            print("NO_CLAIM" if claim is None else "CLAIMED: " + _describe(claim))
        return 0
    except ValueError as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 3
    except ClaimError as exc:
        print(exc.message, file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
