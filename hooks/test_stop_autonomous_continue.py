#!/usr/bin/env python3
"""Proves 02_autonomous_continue.py cannot lose a queue item without saying so.

The Stop hook pops queue[0] and saves the shorter queue BEFORE it looks for a
prompt. An item carrying no prompt/description/title then hit a bare `return 0`:
the item was gone, nothing was dispatched, the count had already been raised,
and the trace said "dispatched". The one record a human would read to find the
missing task asserted the opposite of what happened.

Asserts on the queue file and the trace file — never on a log line, and never on
the hook's exit code alone, which is 0 on both the good and the bad path.

Every path is redirected into a temp tree and _telegram_notify is stubbed, so
running this sends nothing and touches no live state.

Run: python hooks/test_stop_autonomous_continue.py
"""
import contextlib
import importlib.util
import io
import json
import pathlib
import shutil
import sys
import tempfile

HOOK = pathlib.Path(__file__).parent / "Stop" / "02_autonomous_continue.py"
spec = importlib.util.spec_from_file_location("ac", HOOK)
ac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ac)

PASS, FAIL = [], []
TMP = pathlib.Path(tempfile.mkdtemp(prefix="autocont-test-"))
SENT = []

ac.STATE_PATH = TMP / "autonomous.json"
ac.QUEUE_PATH = TMP / "queue.jsonl"
ac.TRACE_PATH = TMP / "trace.jsonl"
ac.HALT_PATH = TMP / "HALT"
ac.TG_HALT_PATH = TMP / "telegram-halt.jsonl"
ac._telegram_notify = lambda text: SENT.append(text) or True


def check(name, got, want, extra=""):
    if got == want:
        PASS.append(name); print("PASS  %s" % name)
    else:
        FAIL.append(name)
        print("FAIL  %s\n        got=%r want=%r  %s" % (name, got, want, extra))


def arm(items, count=0, max_count=99):
    ac.STATE_PATH.write_text(json.dumps(
        {"armed": True, "count": count, "max_count": max_count,
         "armed_at_epoch": 9e9}), encoding="utf-8")
    ac.QUEUE_PATH.write_text(
        "".join(json.dumps(i) + "\n" for i in items), encoding="utf-8")
    if ac.TRACE_PATH.exists():
        ac.TRACE_PATH.unlink()
    SENT.clear()


def fire(session_id="s1"):
    """Run the hook once. Returns (rc, stdout)."""
    buf = io.StringIO()
    real = sys.stdin
    sys.stdin = io.StringIO(json.dumps(
        {"session_id": session_id, "transcript_path": None}))
    try:
        with contextlib.redirect_stdout(buf):
            rc = ac.main()
    finally:
        sys.stdin = real
    return rc, buf.getvalue()


def events():
    if not ac.TRACE_PATH.exists():
        return []
    return [json.loads(ln)["event"]
            for ln in ac.TRACE_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]


def queue_ids():
    return [i.get("id") for i in ac._load_queue()]


# --- the defect ---------------------------------------------------------
GOOD = {"id": "good", "prompt": "do the thing"}
NOPROMPT = {"id": "no-prompt"}   # no prompt, no description, no title

arm([NOPROMPT, GOOD])
rc, out = fire()
check("t1_unusable_item_is_not_silently_lost",
      "no-prompt" in queue_ids() or "dropped_no_prompt" in events(), True,
      "queue=%r trace=%r" % (queue_ids(), events()))

arm([NOPROMPT, GOOD])
fire()
check("t2_trace_does_not_claim_a_dispatch_that_never_happened",
      "dispatched" in events(), False, "trace=%r" % (events(),))

arm([NOPROMPT, GOOD])
fire()
check("t3_unusable_item_does_not_consume_a_dispatch_slot",
      json.loads(ac.STATE_PATH.read_text(encoding="utf-8")).get("count"), 0)

arm([NOPROMPT, GOOD])
fire()
check("t4_the_drop_is_announced", bool(SENT), True, "notifications=%r" % (SENT,))

# An item whose only field is a title IS usable — the hook falls back to it.
arm([{"id": "titled", "title": "ship the thing"}])
rc, out = fire()
check("t5_title_only_item_is_still_dispatched", "ship the thing" in out, True, repr(out))

# --- behaviour that must NOT change -------------------------------------
arm([GOOD, {"id": "second", "prompt": "next"}])
rc, out = fire()
check("t6_normal_item_is_dispatched", json.loads(out or "{}").get("reason"), "do the thing")
check("t7_normal_item_leaves_the_queue", queue_ids(), ["second"])
check("t8_normal_dispatch_is_counted",
      json.loads(ac.STATE_PATH.read_text(encoding="utf-8")).get("count"), 1)

arm([GOOD], count=5, max_count=5)
rc, out = fire()
check("t9_count_cap_still_halts", out.strip(), "")
check("t10_count_cap_disarms",
      json.loads(ac.STATE_PATH.read_text(encoding="utf-8")).get("armed"), False)

arm([])
rc, out = fire()
check("t11_empty_queue_still_completes", "queue_empty" in events(), True, repr(events()))

# A crash after the pop must leave the item recoverable from the trace.
arm([GOOD])
real_emit = ac._emit_block
ac._emit_block = lambda p: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    rc, out = fire()
finally:
    ac._emit_block = real_emit
recs = [json.loads(ln) for ln in ac.TRACE_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
errs = [r for r in recs if r["event"] == "hook_error"]
check("t12_a_crash_after_the_pop_records_which_item_was_in_hand",
      bool(errs) and bool(errs[-1].get("item")), True, "hook_error=%r" % (errs,))

# A failed queue save must stop the dispatch, not ride over it.
# Filed P0 by the round-3 panel at 0bee660. _save_queue swallowed OSError, so on a failed
# write the shortened queue never reached disk while main() dispatched anyway -- the next
# Stop re-read the OLD queue and dispatched the SAME item again, silently, until the count
# cap. Not "queue loss": unbounded repetition of one item, which is worse because it looks
# like progress.
arm([GOOD, {"id": "second", "prompt": "next"}])
real_save = ac._save_queue
ac._save_queue = lambda items: False
try:
    rc, out = fire()
finally:
    ac._save_queue = real_save
check("t14_a_failed_queue_save_does_not_dispatch", bool(out.strip()), False, repr(out[:80]))
check("t15_a_failed_queue_save_is_traced", "queue_save_failed" in events(), True,
      "trace=%r" % (events(),))
check("t16_a_failed_queue_save_does_not_count_a_dispatch",
      json.loads(ac.STATE_PATH.read_text(encoding="utf-8")).get("count"), 0)

# --- positive control: this file can see a real loss --------------------
arm([NOPROMPT, GOOD])
ac.QUEUE_PATH.write_text(json.dumps(GOOD) + "\n", encoding="utf-8")   # simulate the loss
check("t13_control_the_assertions_can_see_a_missing_item",
      "no-prompt" in queue_ids(), False, "queue=%r" % (queue_ids(),))

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d/%d passed" % (len(PASS), len(PASS) + len(FAIL)))
sys.exit(1 if FAIL else 0)
