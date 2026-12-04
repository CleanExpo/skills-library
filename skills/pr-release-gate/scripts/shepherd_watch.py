#!/usr/bin/env python3
"""Watch the pull-request shepherd, and tell the founder what is waiting on him (UNI-3748, 9.6).

  shepherd_watch.py                 on the board host, started by the 2-minute receipt_autopublish.py job
  shepherd_watch.py --mac-check     on the shepherd's machine, once a cycle: is this watcher itself alive?
                                    A file send-test-once in the shepherd's state folder asks it for
                                    one labelled test message; the file is removed before it is sent.
  shepherd_watch.py --test-message  send one labelled test message; exit 0 only if delivery was confirmed

ALARMS, each held on its own, sent when it starts, repeated daily, and followed by an all clear:
the heartbeat is missing, unreadable or over 65 minutes old; no clean run for 65 minutes while not
paused; three failed runs in a row. A condition that cannot be judged is left as it was: not
being able to look is never an all clear. The founder lines are sent when their set changes.

STOPS: the file ops/pr-owner/PAUSE beside the board is checked before anything else, and no more
than 12 messages leave in a day. The day's count is on disk before a message leaves, so a run that
cannot record cannot send. Anything is recorded as sent only on confirmed delivery.

RECORDS: one run at a time holds a record, from its read to its last save. Nothing read from disk
is believed until board_outbox.stored_problem has judged it. A record of this script's own that
cannot be believed is set aside, and one message may leave that day, saying so.

The sender is guardian's telegram(); no credential is read here. Messages carry repository, pull
request number, link, class and a step the captain wrote, never a title or a body.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import importlib.util
import json
import os
import socket
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import board_outbox  # noqa: E402  the board, its folders and the heartbeat's neighbours
import state_write  # noqa: E402  the one checked writer of state files

SENDER = SCRIPTS.parents[1] / "guardian" / "scripts" / "jev-cap-watcher.py"
STALE = datetime.timedelta(minutes=65)
REPEAT = datetime.timedelta(hours=24)
DAY_CAP = 12
FAILED_RUNS = 3
FAILED_SENDS = 2
MAX_LINES = 20
LOCK_WAIT = 30  # seconds a run waits for its turn with a record
CAPPED = "the daily limit of messages is reached"
NO_SENDER = ("no sender", "no hermes env", "telegram not configured")
DELIVERY_CARD = "MAC-PR-OWNER-ALERT-DELIVERY"
STALE_CARD = "MAC-PR-OWNER-WATCHER-STALE"
TEST_REQUEST = "send-test-once"  # in the shepherd's state folder
CLEARED = {"heartbeat": "the shepherd is reporting again",
           "success": "the shepherd has had a clean run",
           "failures": "the shepherd has stopped failing in a row"}


def utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def said(when: datetime.datetime) -> str:
    return when.astimezone().strftime("%d/%m %H:%M")


def load_state(path: Path, now: datetime.datetime) -> dict:
    """The record at path. One that cannot be believed is kept aside and replaced by one with room
    for a single message today, which says so: the day's count is never started again."""
    if not os.path.lexists(path):
        return {}
    try:
        data = json.loads(path.read_text())
        why = board_outbox.stored_problem("state", data, now)
    except (OSError, ValueError, RecursionError) as exc:
        why = type(exc).__name__
    if why is None:
        return data
    aside = path.with_name(f"{path.stem}.unreadable-{time.time_ns()}.json")
    os.link(path, aside)  # raises: a record that cannot be kept is not replaced, and nothing is sent
    fresh = {"day": now.astimezone().date().isoformat(), "count": DAY_CAP - 1, "unreadable": path.name}
    save_state(path, fresh)
    print(f"shepherd_watch: {path} was unreadable ({why}); it is kept as {aside.name}", file=sys.stderr)
    return fresh


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state_write.write_atomic(path, json.dumps(state, indent=1).encode())


@contextlib.contextmanager
def state_of(path: Path, now: datetime.datetime):
    """The record at path, held by this run alone from the read to the last save."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a") as f:
        ends = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= ends:
                    raise TimeoutError(f"another run still holds {path.name}; nothing was sent") from None
                time.sleep(0.1)
        yield load_state(path, now)


def deliver(text: str) -> tuple[bool, str]:
    """(True, ...) only when the sender confirms delivery."""
    try:
        spec = importlib.util.spec_from_file_location("owner_sender", SENDER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        telegram = module.telegram
    except Exception as exc:  # a sender that cannot be loaded is no sender, and must not end the run
        print(f"shepherd_watch: no sender at {SENDER} ({type(exc).__name__})", file=sys.stderr)
        return False, "no sender"
    try:
        ok, detail = telegram(text)
    except Exception as exc:
        return False, f"send failed: {type(exc).__name__}"
    return ok is True, str(detail)


def send(state: dict, path: Path, text: str, now: datetime.datetime) -> tuple[bool, str]:
    """One message, counted against the day on disk before it leaves."""
    day = now.astimezone().date().isoformat()
    count = state.get("count", 0) if state.get("day") == day else 0
    if count >= DAY_CAP:
        return False, CAPPED
    if "unreadable" in state:
        text += (f"\nThe watcher's record {state['unreadable']} was unreadable. It is kept beside the "
                 "new one, and this is the only message that may leave today.")
    state.update(day=day, count=count + 1)
    save_state(path, state)  # raises: then nothing is sent
    ok, detail = deliver(text)
    if ok:
        state.pop("unreadable", None)
    else:
        state["count"] = count
    return ok, detail


def raise_card(card_id: str, title: str, note: str) -> bool:
    held, message = board_outbox.send_ok({"id": card_id, "title": title, "status": "todo", "note": note,
                                          "result": note, "needs_phill": True})
    print(f"shepherd_watch: {card_id}: {message}")
    return held


def close_card(card_id: str, title: str, note: str) -> bool:
    held, message = board_outbox.send_ok({"id": card_id, "title": title, "status": "done", "note": note,
                                          "result": note})
    print(f"shepherd_watch: {card_id}: {message}")
    return held


# ------------------------------------------------------------------ on the board host

def read_heartbeat(state: dict, now: datetime.datetime) -> tuple[dict | None, dict]:
    """(the heartbeat, or None; {condition: what is wrong, or False}). A condition that cannot be
    judged is left out."""
    try:
        beat = json.loads((board_outbox.ops_dir() / "heartbeat.json").read_text())
        why = board_outbox.stored_problem("heartbeat", beat, now)
    except FileNotFoundError:
        return None, {"heartbeat": "the shepherd has left no heartbeat"}
    except (OSError, ValueError, RecursionError) as exc:
        why = type(exc).__name__
    if why:
        print(f"shepherd_watch: the heartbeat is not believed: {why}", file=sys.stderr)
        return None, {"heartbeat": "the shepherd's heartbeat cannot be read"}
    ended, failed = board_outbox.instant(beat["ended_at"]), beat["consecutive_nonzero"]
    found = {"heartbeat": f"the shepherd has not reported since {said(ended)}" if now - ended > STALE else False}
    if beat["paused"]:
        return beat, found
    good = board_outbox.instant(beat.get("last_ok_at"))
    if good is None:
        since = board_outbox.instant(state.get("no_success_since")) or ended
        state["no_success_since"] = since.isoformat()
    else:
        since = good
        state.pop("no_success_since", None)
    # An alarm is cleared only by what is on record: a clean run, and a count back at none. A
    # heartbeat that lost its history has neither, so the condition is left out, not cleared.
    if now - since > STALE:
        found["success"] = f"the shepherd has had no clean run since {said(since)}"
    elif good is not None:
        found["success"] = False
    if failed >= FAILED_RUNS:
        found["failures"] = f"the shepherd has failed {failed} runs in a row"
    elif failed == 0:
        found["failures"] = False
    return beat, found


def render(line: dict) -> str:
    """One line of a message."""
    text = (f"- {line['class'][:40]}: {line['repo']} #{line['number']} "
            f"https://github.com/{line['repo']}/pull/{line['number']}")
    if line.get("step"):
        text += f" (first: {line['step'][:board_outbox.STEP_LIMIT]})"
    return text


def line_key(line: dict) -> tuple:
    """What makes a line already said: its commit and everything a message writes about it."""
    return (line["repo"], line["number"], line["head"], render(line))


def founder_lines(beat: dict, sent: list) -> list:
    """The lines to hold against what was last sent. An old line goes only when a complete cycle
    says it read that repository to the end, or no longer serves it, and does not name the pull
    request among those it could not read. Anything else keeps it: not seeing it is not the same
    as it being gone."""
    lines = list(beat["lines"])
    covered = set()
    if board_outbox.is_complete(beat):
        covered = {r.lower() for r in beat.get("repos_read", []) + beat.get("repos_dropped", [])}
        covered -= {r.lower() for r in beat.get("repos_unknown", [])}
    unread_prs = {(repo.lower(), number) for repo, number in beat.get("unknown_prs", [])}
    seen = {(line["repo"].lower(), line["number"]) for line in lines}
    for old in sent:
        pr = (old["repo"].lower(), old["number"])
        if pr not in seen and (pr[0] not in covered or pr in unread_prs):
            lines.append(old)
    return sorted(lines, key=line_key)


def message_lines(lines: list, clear: bool) -> str:
    if not lines:
        if not clear:
            return ("In the last run not everything was read, so this is not an all-clear: it lists "
                    "no pull request. See view.md on the shepherd machine.")
        return "No pull request on the last list is waiting on you now."
    out = ["Pull requests waiting on you:"] + [render(line) for line in lines[:MAX_LINES]]
    if len(lines) > MAX_LINES:
        out.append(f"and {len(lines) - MAX_LINES} more: see view.md on the shepherd machine.")
    return "\n".join(out)


def stamp(now: datetime.datetime, paused: bool) -> None:
    payload = dict(board_outbox.where(), at=now.isoformat(), paused=paused)
    state_write.write_atomic(board_outbox.ops_dir() / "watch.json", json.dumps(payload, indent=1).encode())


def paused_file() -> Path:
    return board_outbox.ops_dir() / "PAUSE"


def delivery_outcome(state: dict, ok: bool, detail: str) -> None:
    """Two failed deliveries in a row put the fact on the board; a delivery closes it again."""
    title = "Pull-request owner: messages are not reaching you"
    if ok:
        state["failed_sends"] = 0
        if state.get("delivery_card") and close_card(DELIVERY_CARD, title, "A message was delivered."):
            state["delivery_card"] = False
        return
    state["failed_sends"] = state.get("failed_sends", 0) + 1
    if state["failed_sends"] >= FAILED_SENDS and not state.get("delivery_card"):
        state["delivery_card"] = raise_card(
            DELIVERY_CARD, title, f"{state['failed_sends']} sends failed in a row ({detail}). "
            "Read ops/pr-owner on the Mini, or view.md on the MacBook, until delivery is repaired.")


def watch(now: datetime.datetime | None = None) -> int:
    now = now or utcnow()
    folder = board_outbox.ops_dir()
    if not folder.parent.is_dir():
        print(f"shepherd_watch: the board folder {folder.parent} is not there; run this on the board host",
              file=sys.stderr)
        return 1
    folder.mkdir(exist_ok=True)
    if os.path.lexists(paused_file()):
        stamp(now, paused=True)
        print(f"shepherd_watch: paused by {paused_file()}; nothing was sent")
        return 0
    try:
        if board_outbox.pending_ops():
            board_outbox.replay_holds()  # holds recorded on this machine while the board was busy
    except (OSError, ValueError) as exc:
        print(f"shepherd_watch: queued holds could not be replayed: {exc}", file=sys.stderr)
    path = board_outbox.state_dir() / "watch-state.json"
    with state_of(path, now) as state:
        tell_founder(state, path, now)
    stamp(now, paused=False)  # last: a stamp means a run got all the way through
    return 0


def tell_founder(state: dict, path: Path, now: datetime.datetime) -> None:
    """One run's alarms and list, over a record this run holds."""
    beat, found = read_heartbeat(state, now)
    conditions = state.setdefault("conditions", {})
    parts, on_delivery = [], []
    for key, wrong in found.items():
        record = conditions.get(key)
        if wrong:
            record = conditions.setdefault(key, {"since": now.isoformat(), "sent_at": None})
            last = board_outbox.instant(record.get("sent_at"))
            if last is None or now - last >= REPEAT:
                parts.append(f"ALARM: {wrong}.")
                on_delivery.append(lambda r=record: r.update(sent_at=now.isoformat()))
        elif record is not None:
            if record.get("sent_at"):
                parts.append(f"ALL CLEAR: {CLEARED[key]}.")
                on_delivery.append(lambda k=key: conditions.pop(k, None))
            else:
                del conditions[key]  # it went before anyone was told
    if beat and not beat["paused"] and found["heartbeat"] is False:
        sent = state.get("lines", [])
        lines = founder_lines(beat, sent)
        held = {line_key(x) for x in sent}
        if {line_key(x) for x in lines} != held:
            ordered = sorted(lines, key=lambda x: line_key(x) in held)  # what is new is written first
            clear = board_outbox.all_read(beat) and beat["consecutive_nonzero"] == 0
            parts.append(message_lines(ordered, clear))
            # a line is held as sent only once a message has written it out
            told = ordered[:MAX_LINES] + [x for x in ordered[MAX_LINES:] if line_key(x) in held]
            on_delivery.append(lambda new=told: state.update(lines=new))
    if parts or "unreadable" in state:
        ok, detail = send(state, path, "\n".join(["Pull-request owner"] + parts), now)
        print(f"shepherd_watch: message {'delivered' if ok else 'NOT delivered: ' + detail}")
        if detail != CAPPED:
            delivery_outcome(state, ok, detail)
        if ok:
            for record_sent in on_delivery:
                record_sent()
    save_state(path, state)


# ------------------------------------------------------------------ on the shepherd's machine

def watcher_state(state: dict, now: datetime.datetime):
    """What is wrong with the watcher on the board host: a sentence; False when it is seen to be
    alive; None when this cannot be told yet."""
    try:
        found = board_outbox.read()["watch"]
    except board_outbox.BoardUnreadable as exc:
        seen = board_outbox.instant(state.get("last_seen"))
        since = seen or board_outbox.instant(state.get("unread_since")) or now
        if not seen:
            state["unread_since"] = since.isoformat()
        if now - since <= STALE:
            return None
        return (f"the Mini's board cannot be read and its watcher has not been confirmed since {said(since)}"
                f" ({str(exc)[:120]})")
    state.pop("unread_since", None)
    why = board_outbox.stored_problem("stamp", found, now)
    if why:
        print(f"shepherd_watch: the watcher's stamp is not believed: {why}", file=sys.stderr)
        return "the watcher on the Mini has left no readable stamp (watch.json)"
    when = board_outbox.instant(found["at"])
    state["last_seen"] = when.isoformat()
    if now - when > STALE:
        return f"the watcher on the Mini has not run since {said(when)}"
    return False


def mac_check(now: datetime.datetime | None = None) -> int:
    """The watcher has no watcher on its own machine: if it stops while the Mini stays up, every
    message stops with it. So the shepherd's machine looks at its stamp and speaks for itself."""
    now = now or utcnow()
    path = board_outbox.state_dir() / "watch-alarm.json"
    with state_of(path, now) as state:
        check_watcher(state, path, now)
    return 0


def check_watcher(state: dict, path: Path, now: datetime.datetime) -> None:
    """One look at the watcher's stamp, over a record this run holds."""
    wrong = watcher_state(state, now)
    title = "Pull-request owner: the watcher on the Mini is not running"
    if wrong:
        last = board_outbox.instant(state.get("sent_at"))
        if last is None or now - last >= REPEAT:
            ok, detail = send(state, path, f"Pull-request owner (shepherd machine)\nALARM: {wrong}.", now)
            print(f"shepherd_watch: alarm {'delivered' if ok else 'NOT delivered: ' + detail}")
            if ok:
                state.update(sent_at=now.isoformat(), failed_sends=0)
            elif detail != CAPPED:
                state["failed_sends"] = state.get("failed_sends", 0) + 1
                if (detail in NO_SENDER or state["failed_sends"] >= FAILED_SENDS) and not state.get("card"):
                    state["card"] = raise_card(STALE_CARD, title, f"{wrong}. No message could be sent ({detail}).")
    elif wrong is False:
        if state.get("sent_at"):
            ok, detail = send(state, path, "Pull-request owner (shepherd machine)\n"
                              "ALL CLEAR: the watcher on the Mini is running again.", now)
            print(f"shepherd_watch: all clear {'delivered' if ok else 'NOT delivered: ' + detail}")
            if ok:
                state.pop("sent_at")
        state["failed_sends"] = 0
        if state.get("card") and close_card(STALE_CARD, title, "The watcher's stamp is fresh again."):
            state["card"] = False
    if "unreadable" in state and not wrong:  # no alarm above is carrying the news
        ok, detail = send(state, path, "Pull-request owner (shepherd machine)", now)
        print(f"shepherd_watch: unreadable record: {'told' if ok else 'NOT told: ' + detail}")
    save_state(path, state)  # the alarm's record is kept whatever a test request does next
    test_once(state, path, now)
    save_state(path, state)


def test_once(state: dict, path: Path, now: datetime.datetime) -> None:
    """One labelled test message from the scheduled shepherd job, asked for by a request file
    (the founder's proof after merge, UNI-3768). The file is removed first and only a removal
    that worked sends: a file that stayed would send on every cycle. A message that fails is
    not retried; another try takes a new file. The alarm goes first, so it has the day's room."""
    request = board_outbox.state_dir() / TEST_REQUEST
    try:
        request.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        print(f"shepherd_watch: test request: NOT delivered: {request} could not be removed "
              f"({type(exc).__name__}), so nothing was sent")
        return
    ok, detail = send(state, path, "Pull-request owner (shepherd machine)\n"
                      f"TEST message from the scheduled pull-request shepherd job on {socket.gethostname()} "
                      f"at {said(now)}. Phill, please say that it arrived. No other action is needed.", now)
    print(f"shepherd_watch: test request: {'delivered' if ok else 'NOT delivered: ' + detail}")


def test_message(now: datetime.datetime | None = None) -> int:
    now = now or utcnow()
    if os.path.lexists(paused_file()):
        print(f"shepherd_watch: paused by {paused_file()}; no test message was sent", file=sys.stderr)
        return 1
    path = board_outbox.state_dir() / "watch-state.json"
    with state_of(path, now) as state:
        ok, detail = send(state, path, f"TEST message from the pull-request owner watcher on "
                          f"{socket.gethostname()} at {said(now)}. No action is needed.", now)
        save_state(path, state)
    print(f"shepherd_watch: test message {'delivered' if ok else 'NOT delivered: ' + detail}")
    return 0 if ok else 1


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--mac-check", action="store_true")
    mode.add_argument("--test-message", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.mac_check:
            return mac_check()
        if a.test_message:
            return test_message()
        return watch()
    except OSError as exc:  # a record that cannot be held, kept aside or saved: nothing more is sent
        print(f"shepherd_watch: stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
