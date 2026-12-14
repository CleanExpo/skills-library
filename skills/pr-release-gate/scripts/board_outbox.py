#!/usr/bin/env python3
"""Put a card on the fleet board, or keep it locally until the board can take it.

WHY (UNI-3575, 26/11/2026): the board lives on the Mini and is written over ssh. Every
card the shepherd and the bot lane raised was "best effort": with the Mini offline the
ssh failed, the card was dropped, and the only trace was a line in a report file nobody
reads. A failure that is detected but never reaches an owner is not handled.

Now a card the board cannot take is written to a local outbox
(~/.local/state/pr-shepherd/board-outbox.json, 0600, keyed by card id so a later status
for the same card replaces the earlier one), and every send first replays the outbox in
order. Nothing is lost while the Mini is away. Every card is written to the outbox
before the board is contacted, and only the replay pushes, so the board only ever receives
the latest status for an id: a finished card is never reopened by an older queued copy.

A card the board answers but does not take is kept, reported with the board's own words,
and passed over, so it never holds back the cards behind it. Only a board that does not
answer ends a send, and "unreachable" is said only when the ssh connection fails
(UNI-3662: one refused close held the whole queue under "board unreachable").

HOW A CARD CLOSES (UNI-3662). Callers send status "done" to mean "this alert no longer
applies". These cards are alerts, not delivered work, so the sender claims no delivery: the
board row becomes "superseded", with the caller's note saying what replaced it. The board's
Done rule gates only a new "done" claim (UNI-3298 already marks replaced reviews
"superseded"). A row that carries a pinned completion_contract is delivery work: "done" is
sent unchanged and the Done rule alone decides.

A CLAIMED ROW (UNI-3748). A "todo" write on an open row that somebody has claimed keeps that
row's status; the rest of the write applies, and a close still works.

This is the one owner of the board write; bot_receipt.py, pr_shepherd.py and
pr_shepherd_all.sh all call it.

CLI (used by pr_shepherd_all.sh):
  board_outbox.py card --id ID --title T --status todo|done --note TEXT
  board_outbox.py flush
"""
from __future__ import annotations

import argparse
import json
import os
import time
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_write  # noqa: E402  the one checked writer of state files
# The one cross-platform lock (hooks/lib/file_lock.py). Importing fcntl here made this
# module, and the shepherd that imports it, fail to load at all on Windows.
sys.path.append(str(Path(__file__).resolve().parents[3] / "hooks" / "lib"))
import file_lock  # noqa: E402

BOARD = "/Volumes/Mini Mini 2T Storage/ops/jobs.json"
SSH_TIMEOUT = 60

CARD_SCRIPT = r'''
import datetime, json, os, sys
sys.path.insert(0, os.path.expanduser("~/.local/bin"))
import jobs_lock
card = json.loads(sys.argv[1])
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
def m(d):
    jobs = d["jobs"] if isinstance(d, dict) else d
    closed = ("done", "superseded", "cancelled")
    for j in jobs:
        if j.get("id") == card["id"]:
            fields = {k: v for k, v in card.items() if k != "id"}
            if card["status"] == "done":
                if j.get("status") in closed:
                    return True
                if j.get("completion_contract") is None:
                    fields["status"] = "superseded"
                    if "needs_phill" in j:
                        fields["needs_phill"] = False
            elif card["status"] == "todo" and j.get("claimed_by") and j.get("status") not in closed:
                del fields["status"]  # somebody is on it: a todo write never takes it back
            j.update(fields, updated=now)
            return True
    if card["status"] != "done":
        jobs.append({**card, "claimed_by": None, "updated": now})
    return True
jobs_lock.update_jobs(sys.argv[2], m)
print("board ok")
'''


def state_dir() -> Path:
    return Path(os.environ.get("HOME") or Path.home()) / ".local/state/pr-shepherd"


def outbox_path() -> Path:
    return state_dir() / "board-outbox.json"


def _sh(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


class BoardDown(Exception):
    """The board did not answer, so nothing queued behind this card can be sent either."""


def _last_line(text: str) -> str:
    """The remote error itself: the last line, after any login-shell noise and traceback."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else "no error text"


def _push(card: dict) -> tuple[bool, str]:
    """One ssh write to the Mini board. (True, '') taken; (False, why) the board answered but
    did not take this card; raises BoardDown when there was no answer."""
    host = os.environ.get("BOARD_SSH_HOST", "mini")
    try:
        r = subprocess.run(["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", host, "python3", "-c",
                            _sh(CARD_SCRIPT), _sh(json.dumps(card)), _sh(BOARD)],
                           capture_output=True, text=True, errors="replace", timeout=SSH_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise BoardDown(f"no answer from the board within {SSH_TIMEOUT} s") from None
    except OSError as exc:
        raise BoardDown(f"board not contacted, ssh did not start ({type(exc).__name__})") from None
    if r.returncode == 0:
        return True, ""
    why = f"ssh exit {r.returncode}: {_last_line(r.stderr or r.stdout)}"
    if r.returncode == 255:  # ssh's own exit: the connection failed
        raise BoardDown(f"board unreachable ({why})")
    if r.returncode < 0:
        raise BoardDown(f"no answer from the board, ssh was stopped by signal {-r.returncode}")
    return False, why


class _Locked:
    """Exclusive lock on the outbox for one read-modify-write."""

    def __enter__(self):
        state_dir().mkdir(parents=True, exist_ok=True)
        self.f = open(state_dir() / "board-outbox.lock", "w", encoding="utf-8")
        file_lock.lock(self.f)
        return self

    def __exit__(self, *exc):
        file_lock.unlock(self.f)
        self.f.close()


def _is_card(c) -> bool:
    return (isinstance(c, dict) and isinstance(c.get("id"), str) and c["id"]
            and isinstance(c.get("title"), str) and c.get("status") in ("todo", "done"))


def _salvage(raw: bytes) -> tuple[dict, int]:
    """Every parseable card object in an unusable outbox, keyed by card id (a later copy of
    an id wins, as in a normal send), and how many cards were lost. The file's bytes are
    never touched; this only reads them."""
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list):
        found = [c for c in data if _is_card(c)]
        lost = len(data) - len(found)
    else:
        # Unparseable (e.g. cut off mid-write) or a wrong-shape root: walk the text and keep
        # each complete card object. A card holds no nested object, so a hit is whole.
        dec, found, i = json.JSONDecoder(), [], 0
        while (i := text.find("{", i)) != -1:
            try:
                obj, end = dec.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            if _is_card(obj):
                found.append(obj)
                i = end
            else:
                i += 1
        lost = max(0, text.count('"id"') - len(found))
    return {c["id"]: c for c in found}, lost


def _set_aside(p: Path) -> dict:
    """Keep an unreadable outbox under a name no later one can overwrite, and return the
    queue to continue with: every salvageable card plus one MAC-OUTBOX-SET-ASIDE todo card
    naming the kept file and how many cards were salvaged or lost. Callers suppress a card
    once it is held, so without this the cards in the file would never be sent again.

    Order matters (review of e0e3613e): COPY the original bytes aside, then replace the
    outbox with the salvaged queue in one atomic step. The original is never renamed away
    first, so a failed write (a full disk) leaves board-outbox.json in place and unchanged,
    the exception reaches send_ok (which then reports not held), and the next run retries."""
    aside = p.with_name(f"{p.stem}.corrupt-{time.time_ns()}-{os.getpid()}.json")
    raw = p.read_bytes()
    cards, lost = _salvage(raw)
    note = (f"The board outbox could not be read and was set aside as {aside}. "
            f"Cards salvaged and re-queued: {len(cards)}; cards lost (not recoverable): {lost}. "
            f"Original bytes are intact in that file; inspect it and re-raise anything missing.")
    alert = {"id": f"MAC-OUTBOX-SET-ASIDE-{aside.name.split('corrupt-')[1][:-5]}", "title":
             f"PR shepherd outbox set aside ({aside.name}): salvaged {len(cards)}, lost {lost}",
             "status": "todo", "note": note, "result": note}
    cards[alert["id"]] = alert
    state_write.write_atomic(aside, raw)
    try:
        _write(cards)  # durable before anything else runs; replayed and sent like any queued card
    except OSError:
        try:
            aside.unlink()  # the original is still in place; do not leave a stray copy per retry
        except OSError:
            pass
        raise
    return cards


def _read() -> dict:
    p = outbox_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        # A corrupt outbox is kept aside, never silently emptied.
        return _set_aside(p)
    if not isinstance(data, dict):
        # Valid JSON of the wrong shape is corrupt too (review of fec9aaae): reading it as
        # empty let the next write discard its cards.
        return _set_aside(p)
    return data


def _write(cards: dict) -> None:
    p = outbox_path()
    if not cards:
        p.unlink(missing_ok=True)
        return
    state_write.write_atomic(p, json.dumps(cards, indent=1).encode())


def pending() -> dict:
    with _Locked():
        return _read()


def _replay(cards: dict) -> tuple[dict, str]:
    """Push queued cards in order, removing each one the board takes. A card the board does not
    take is kept, reported on stderr and passed over. A board that does not answer ends the run,
    so an offline board costs one connect timeout, not one per queued card.

    Returns ({card id: why it was not taken}, why the board did not answer or '')."""
    refused: dict = {}
    for cid in list(cards):
        try:
            ok, why = _push(cards[cid])
        except BoardDown as exc:
            print(f"board_outbox: {exc}; stopped at {cid}", file=sys.stderr)
            return refused, str(exc)
        if ok:
            del cards[cid]
        else:
            refused[cid] = why
            print(f"board_outbox: {cid} not taken, kept in outbox: {why}", file=sys.stderr)
    return refused, ""


def flush() -> int:
    """Replay queued cards in order; keep the ones the board does not take. Returns how many remain."""
    with _Locked():
        cards = _read()
        _replay(cards)
        _write(cards)
        return len(cards)


def send_ok(card: dict) -> tuple[bool, str]:
    """Replay the outbox, then push this card; queue it if the board cannot take it. Never raises.

    The only way to send a card, by design: two review rounds found callers that
    recorded a card as raised while ignoring whether it was held, so no form of send
    that drops `held` exists. Returns (held, message). held is True when the board has the card or the outbox
    holds it durably; False means it is NOWHERE, and the caller must try again later
    rather than record it as raised (review of 86521d63: a recorded-but-lost card
    suppressed every retry for that head).

    Write-ahead (review of c926dd9a): the card's newest status replaces any queued copy
    and is made durable in the outbox BEFORE the board is contacted. The outbox therefore
    only ever holds the latest status for an id. If the board takes the card and the clear
    afterwards fails, or the process dies in between, the next replay re-sends that same
    latest status (CARD_SCRIPT leaves an already closed card alone on a repeated close),
    never an older todo that would reopen a finished card.
    """
    try:
        lock = _Locked().__enter__()
    except OSError as exc:
        return False, f"board card NOT updated and NOT queued: {type(exc).__name__}"
    try:
        try:
            cards = _read()
            cards.pop(card["id"], None)  # this send supersedes any queued copy ...
            cards[card["id"]] = card     # ... and goes last, after what was queued before it
            _write(cards)                # durable first: from here the card is held
        except OSError as exc:
            return False, f"board card NOT updated and NOT queued: {type(exc).__name__}"
        try:
            refused, down = _replay(cards)
            _write(cards)
        except OSError as exc:
            # The outbox already holds this card's latest status; a later run replays it.
            return True, f"board card held in outbox; clearing it failed ({type(exc).__name__}), replayed next run"
    finally:
        lock.__exit__(None, None, None)
    return True, _outcome(card["id"], cards, refused, down)


def _outcome(cid: str, kept: dict, refused: dict, down: str) -> str:
    """What happened to this card, and how many others the board did not take."""
    if cid not in kept:
        msg = "board card updated"
    elif cid in refused:
        msg = f"board did not take this card ({refused[cid]}): card queued in outbox"
    else:
        msg = f"{down}: card queued in outbox"
    others = len(refused) - (cid in refused)
    if others:
        msg += f"; {others} other queued card(s) not taken by the board, kept (reasons on stderr)"
    return msg


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("card")
    c.add_argument("--id", required=True)
    c.add_argument("--title", required=True)
    c.add_argument("--status", choices=["todo", "done"], required=True)
    c.add_argument("--note", required=True)
    sub.add_parser("flush")
    a = ap.parse_args()
    if a.cmd == "flush":
        print(f"outbox remaining: {flush()}")
        return 0
    held, msg = send_ok({"id": a.id, "title": a.title, "status": a.status, "note": a.note, "result": a.note})
    print(msg)
    return 0 if held else 1


if __name__ == "__main__":
    sys.exit(main())
