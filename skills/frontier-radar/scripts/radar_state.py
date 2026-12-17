#!/usr/bin/env python3
"""frontier-radar state: the deterministic half of an always-on agent.

WHY. Anthropic's "Building always-on agents" (claude.com/blog/building-always-on-agents,
13 Nov 2026) says an always-on agent is short runs and long sleeps, held together by five
pieces: an event inbox, timers, memory, permissions and an outbox. Its multi-agent research
(anthropic.com/research/multi-agent-governance, 9 Dec 2026) adds two: ownership must be
explicit and must EXPIRE, and a shared rate limit needs a written rule. The model is good
at judging what a release means for Phill's systems. It is not good at remembering, across
fresh sessions, what it already saw, what it already told him, or who is working on what.
That is this file's job. Everything here is a measurement the run can trust; the model's
opinion goes in through `item` and `feedback`, never around them.

State lives in one directory, $FRONTIER_RADAR_HOME (default ~/.claude/state/frontier-radar):

    inbox.jsonl      one event per line; the single front door (sources and timers write here)
    seen.json        item key -> first-seen date; the "already saw it" memory
    items/<key>.json per-item progress file: status, score, verdict, claim, history
    told.jsonl       every digest line actually sent, so nothing is repeated
    learned.md       Phill's corrections and preferences, written only from his replies
    timers.json      follow-ups the agent set for itself + the schedules
    runs.jsonl       one line per run: started, ended, outcome (sent / quiet / asked)

Stdlib only. Every command exits 0 on success and prints JSON; a refusal exits 2 with a
reason. Nothing here touches the network.

    radar_state.py init
    radar_state.py enqueue --source S --key K --title T --url U [--date D]
    radar_state.py drain [--limit N]                      # batch the inbox; marks unseen keys
    radar_state.py claim --key K --run R [--ttl-min 90]
    radar_state.py release --key K --run R
    radar_state.py item --key K --run R --score N --verdict V --use TEXT --effort S|M|L
                         [--systems a,b] [--source-url U] [--status proposed|parked|dropped]
    radar_state.py timer-add --key K --due YYYY-MM-DD --why TEXT [--every-days N]
    radar_state.py timers-due                             # moves due timers into the inbox
    radar_state.py outbox [--bar 70] [--max 5] [--quiet-days 0]
                                                          # what (if anything) clears the bar
    radar_state.py mark-told --key K --line TEXT
    radar_state.py feedback --key K --reply yes|no|more|less --note TEXT
    radar_state.py run-log --run R --outcome sent|quiet|asked|failed [--note TEXT]
    radar_state.py selftest                               # proves each guard can fail
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{2,120}$")
VALID_REPLIES = {"yes", "no", "more", "less"}
VALID_STATUS = {"new", "proposed", "parked", "dropped", "adopted"}
VALID_OUTCOME = {"sent", "quiet", "asked", "failed"}


def now() -> dt.datetime:
    fixed = os.environ.get("FRONTIER_RADAR_NOW")  # tests pin the clock
    if fixed:
        return dt.datetime.fromisoformat(fixed)
    return dt.datetime.now(dt.timezone.utc)


def home() -> Path:
    return Path(os.environ.get("FRONTIER_RADAR_HOME", Path.home() / ".claude/state/frontier-radar"))


def out(obj: dict, code: int = 0) -> int:
    print(json.dumps(obj, indent=2, sort_keys=True))
    return code


def refuse(reason: str) -> int:
    return out({"ok": False, "refused": reason}, 2)


def read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)  # atomic on one filesystem: a crash never leaves half a file


def append_jsonl(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def item_path(key: str) -> Path:
    return home() / "items" / (key.replace(":", "__") + ".json")


def check_key(key: str) -> str | None:
    return None if KEY_RE.match(key or "") else f"bad key {key!r}: lower-case, digits, . _ : -, 3-121 chars"


# ---------------------------------------------------------------- commands

def cmd_init(_a) -> int:
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    (h / "items").mkdir(exist_ok=True)
    for name, default in (("seen.json", {}), ("timers.json", [])):
        if not (h / name).exists():
            write_json(h / name, default)
    for name in ("inbox.jsonl", "told.jsonl", "runs.jsonl"):
        (h / name).touch()
    learned = h / "learned.md"
    if not learned.exists():
        learned.write_text("# What Phill has told the radar\n\nWritten only from his replies "
                           "(`feedback`). Never from the agent's own guesses.\n", encoding="utf-8")
    return out({"ok": True, "home": str(h)})


def cmd_enqueue(a) -> int:
    bad = check_key(a.key)
    if bad:
        return refuse(bad)
    if not a.url.startswith("https://"):
        return refuse("url must be https: an item without a checkable primary link is memory, not news")
    inbox = home() / "inbox.jsonl"
    # Dedupe on the source identifier: the same release seen by two lanes is one event.
    if any(e.get("key") == a.key for e in read_jsonl(inbox)):
        return out({"ok": True, "queued": False, "reason": "already in inbox"})
    append_jsonl(inbox, {"key": a.key, "source": a.source, "title": a.title, "url": a.url,
                         "date": a.date, "queued_at": now().isoformat()})
    return out({"ok": True, "queued": True})


def cmd_drain(a) -> int:
    """Batch everything waiting. Only unseen keys come back; the inbox is emptied in one write."""
    h = home()
    inbox = h / "inbox.jsonl"
    events = read_jsonl(inbox)
    seen = read_json(h / "seen.json", {})
    fresh, dup = [], 0
    for e in events[: a.limit] if a.limit else events:
        if e["key"] in seen:
            dup += 1
            continue
        seen[e["key"]] = now().date().isoformat()
        fresh.append(e)
        if not item_path(e["key"]).exists():
            write_json(item_path(e["key"]), {"key": e["key"], "title": e["title"], "url": e["url"],
                                             "source": e["source"], "status": "new",
                                             "history": [{"at": now().isoformat(), "event": "seen"}]})
    rest = events[a.limit:] if a.limit else []
    write_json(h / "seen.json", seen)
    tmp = inbox.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in rest), encoding="utf-8")
    tmp.replace(inbox)
    return out({"ok": True, "fresh": fresh, "already_seen": dup, "left_in_inbox": len(rest)})


def _claim_live(item: dict) -> dict | None:
    c = item.get("claim")
    if not c:
        return None
    if dt.datetime.fromisoformat(c["expires"]) <= now():
        return None  # an expired claim is no claim: another run picks the item up
    return c


def cmd_claim(a) -> int:
    p = item_path(a.key)
    if not p.exists():
        return refuse("no such item; drain the inbox first")
    item = read_json(p, {})
    live = _claim_live(item)
    if live and live["run"] != a.run:
        return refuse(f"claimed by {live['run']} until {live['expires']}")
    expires = now() + dt.timedelta(minutes=a.ttl_min)
    item["claim"] = {"run": a.run, "expires": expires.isoformat()}
    item.setdefault("history", []).append({"at": now().isoformat(), "event": f"claimed by {a.run}"})
    write_json(p, item)
    return out({"ok": True, "claimed": a.key, "expires": expires.isoformat()})


def cmd_release(a) -> int:
    p = item_path(a.key)
    item = read_json(p, {})
    live = _claim_live(item)
    if live and live["run"] != a.run:
        return refuse(f"claimed by {live['run']}; only the owner releases")
    item.pop("claim", None)
    write_json(p, item)
    return out({"ok": True, "released": a.key})


def cmd_item(a) -> int:
    p = item_path(a.key)
    if not p.exists():
        return refuse("no such item")
    item = read_json(p, {})
    live = _claim_live(item)
    if not live or live["run"] != a.run:
        return refuse("write refused: claim the item first (ownership must be explicit)")
    if not 0 <= a.score <= 100:
        return refuse("score must be 0-100")
    if a.status not in VALID_STATUS:
        return refuse(f"status must be one of {sorted(VALID_STATUS)}")
    if a.score >= 60 and not (a.source_url or "").startswith("https://"):
        return refuse("a score of 60+ needs a verified primary source url (--source-url)")
    if a.effort not in ("S", "M", "L"):
        return refuse("effort must be S, M or L")
    item.update({"score": a.score, "verdict": a.verdict, "use": a.use, "effort": a.effort,
                 "systems": [s for s in (a.systems or "").split(",") if s],
                 "source_url": a.source_url, "status": a.status})
    item["history"].append({"at": now().isoformat(), "event": f"scored {a.score} by {a.run}"})
    write_json(p, item)
    return out({"ok": True, "item": a.key, "score": a.score, "status": a.status})


def cmd_timer_add(a) -> int:
    bad = check_key(a.key)
    if bad:
        return refuse(bad)
    timers = read_json(home() / "timers.json", [])
    timers = [t for t in timers if t["key"] != a.key]  # one timer per key, no double fires
    timers.append({"key": a.key, "due": a.due, "why": a.why, "every_days": a.every_days})
    write_json(home() / "timers.json", timers)
    return out({"ok": True, "timer": a.key, "due": a.due})


def cmd_timers_due(_a) -> int:
    """The scheduler: due timers go INTO the inbox, so everything still has one front door."""
    h = home()
    timers = read_json(h / "timers.json", [])
    today = now().date()
    fired, keep = [], []
    for t in timers:
        due = dt.date.fromisoformat(t["due"])
        if due <= today:
            stamp = f"{t['key']}:due-{t['due']}"
            append_jsonl(h / "inbox.jsonl", {"key": stamp, "source": "timer", "title": t["why"],
                                              "url": "https://timer.local/" + t["key"],
                                              "date": t["due"], "queued_at": now().isoformat()})
            fired.append(stamp)
            if t.get("every_days"):
                t["due"] = (due + dt.timedelta(days=int(t["every_days"]))).isoformat()
                keep.append(t)  # a schedule moves on; a follow-up is done
        else:
            keep.append(t)
    write_json(h / "timers.json", keep)
    return out({"ok": True, "fired": fired})


def cmd_outbox(a) -> int:
    """Decide what, if anything, is worth Phill's attention. Start quiet; earn attention."""
    h = home()
    told = {t["key"] for t in read_jsonl(h / "told.jsonl")}
    runs = read_jsonl(h / "runs.jsonl")
    if a.quiet_days:
        cutoff = now() - dt.timedelta(days=a.quiet_days)
        if any(r.get("outcome") == "sent" and dt.datetime.fromisoformat(r["at"]) > cutoff for r in runs):
            return out({"ok": True, "send": False, "reason": f"already sent within {a.quiet_days} day(s)",
                        "items": []})
    ready = []
    for p in sorted((h / "items").glob("*.json")):
        item = read_json(p, {})
        if item.get("key") in told or item.get("status") != "proposed":
            continue
        if item.get("score", 0) >= a.bar and str(item.get("source_url", "")).startswith("https://"):
            ready.append(item)
    ready.sort(key=lambda i: -i["score"])
    ready = ready[: a.max]
    return out({"ok": True, "send": bool(ready), "bar": a.bar,
                "reason": "items cleared the bar" if ready else "nothing worth sending",
                "items": [{k: i.get(k) for k in ("key", "title", "score", "use", "effort",
                                                  "systems", "source_url")} for i in ready]})


def cmd_mark_told(a) -> int:
    if any(t["key"] == a.key for t in read_jsonl(home() / "told.jsonl")):
        return refuse("already told: the told-log exists so Phill never hears the same item twice")
    append_jsonl(home() / "told.jsonl", {"key": a.key, "line": a.line, "at": now().isoformat()})
    return out({"ok": True, "told": a.key})


def cmd_feedback(a) -> int:
    if a.reply not in VALID_REPLIES:
        return refuse(f"reply must be one of {sorted(VALID_REPLIES)}")
    if not a.note.strip():
        return refuse("feedback needs Phill's words in --note; the agent may not invent them")
    h = home()
    with (h / "learned.md").open("a", encoding="utf-8") as f:
        f.write(f"- {now().date().isoformat()} [{a.reply}] {a.key}: {a.note.strip()}\n")
    p = item_path(a.key)
    if p.exists():
        item = read_json(p, {})
        item["status"] = {"yes": "adopted", "no": "dropped"}.get(a.reply, item.get("status"))
        item["history"].append({"at": now().isoformat(), "event": f"Phill said {a.reply}"})
        write_json(p, item)
    return out({"ok": True, "learned": a.key, "reply": a.reply})


def cmd_run_log(a) -> int:
    if a.outcome not in VALID_OUTCOME:
        return refuse(f"outcome must be one of {sorted(VALID_OUTCOME)}")
    append_jsonl(home() / "runs.jsonl", {"run": a.run, "outcome": a.outcome, "note": a.note,
                                         "at": now().isoformat()})
    return out({"ok": True})


# ---------------------------------------------------------------- self-test

def cmd_selftest(_a) -> int:
    """Each guard is driven to its refusal. A guard that never refuses guards nothing."""
    me = Path(__file__).resolve()
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, FRONTIER_RADAR_HOME=tmp, FRONTIER_RADAR_NOW="2026-12-18T00:00:00+00:00")

        def run(*args, now_=None):
            import subprocess
            e = dict(env)
            if now_:
                e["FRONTIER_RADAR_NOW"] = now_
            p = subprocess.run([sys.executable, str(me), *args], capture_output=True, text=True, env=e)
            return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else {})

        def expect(name, got, code):
            results.append({"check": name, "ok": got[0] == code})

        run("init")
        expect("http url refused", run("enqueue", "--source", "s", "--key", "a.one", "--title", "t", "--url", "http://x"), 2)
        expect("enqueue ok", run("enqueue", "--source", "s", "--key", "a.one", "--title", "t", "--url", "https://x"), 0)
        rc, o = run("enqueue", "--source", "s2", "--key", "a.one", "--title", "t", "--url", "https://x")
        results.append({"check": "inbox dedupes", "ok": o.get("queued") is False})
        rc, o = run("drain")
        results.append({"check": "drain returns fresh", "ok": len(o.get("fresh", [])) == 1})
        run("enqueue", "--source", "s", "--key", "a.one", "--title", "t", "--url", "https://x")
        rc, o = run("drain")
        results.append({"check": "seen memory blocks repeat", "ok": o.get("fresh") == [] and o.get("already_seen") == 1})
        expect("write without claim refused", run("item", "--key", "a.one", "--run", "r1", "--score", "80",
               "--verdict", "v", "--use", "u", "--effort", "S", "--source-url", "https://x", "--status", "proposed"), 2)
        expect("claim ok", run("claim", "--key", "a.one", "--run", "r1", "--ttl-min", "30"), 0)
        expect("second owner refused", run("claim", "--key", "a.one", "--run", "r2"), 2)
        expect("expired claim taken over", run("claim", "--key", "a.one", "--run", "r2",
               now_="2026-12-18T01:00:00+00:00"), 0)
        expect("high score needs source", run("item", "--key", "a.one", "--run", "r2", "--score", "80",
               "--verdict", "v", "--use", "u", "--effort", "S", "--status", "proposed",
               now_="2026-12-18T01:00:00+00:00"), 2)
        expect("item ok", run("item", "--key", "a.one", "--run", "r2", "--score", "80", "--verdict", "v",
               "--use", "u", "--effort", "S", "--source-url", "https://x", "--status", "proposed",
               now_="2026-12-18T01:00:00+00:00"), 0)
        rc, o = run("outbox", "--bar", "90")
        results.append({"check": "below bar stays quiet", "ok": o.get("send") is False})
        rc, o = run("outbox", "--bar", "70")
        results.append({"check": "above bar sends", "ok": o.get("send") is True})
        run("mark-told", "--key", "a.one", "--line", "x")
        expect("told twice refused", run("mark-told", "--key", "a.one", "--line", "x"), 2)
        rc, o = run("outbox", "--bar", "70")
        results.append({"check": "told item not resent", "ok": o.get("send") is False})
        expect("feedback without words refused", run("feedback", "--key", "a.one", "--reply", "yes", "--note", " "), 2)
        expect("feedback ok", run("feedback", "--key", "a.one", "--reply", "more", "--note", "more like this"), 0)
        run("timer-add", "--key", "check.back", "--due", "2026-12-18", "--why", "recheck")
        rc, o = run("timers-due")
        results.append({"check": "due timer goes to inbox", "ok": len(o.get("fired", [])) == 1})
        rc, o = run("timers-due")
        results.append({"check": "follow-up fires once", "ok": o.get("fired") == []})
        run("run-log", "--run", "r2", "--outcome", "sent")
        run("enqueue", "--source", "s", "--key", "b.two", "--title", "t", "--url", "https://y")
        run("drain")
        run("claim", "--key", "b.two", "--run", "r3")
        run("item", "--key", "b.two", "--run", "r3", "--score", "95", "--verdict", "v", "--use", "u",
            "--effort", "M", "--source-url", "https://y", "--status", "proposed")
        rc, o = run("outbox", "--bar", "70", "--quiet-days", "1")
        results.append({"check": "daily cap holds", "ok": o.get("send") is False})
    ok = all(r["ok"] for r in results)
    return out({"ok": ok, "results": results}, 0 if ok else 1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="frontier-radar state")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init")
    e = sp.add_parser("enqueue")
    for f in ("--source", "--key", "--title", "--url"):
        e.add_argument(f, required=True)
    e.add_argument("--date", default="")
    d = sp.add_parser("drain")
    d.add_argument("--limit", type=int, default=0)
    for name in ("claim", "release"):
        c = sp.add_parser(name)
        c.add_argument("--key", required=True)
        c.add_argument("--run", required=True)
        if name == "claim":
            c.add_argument("--ttl-min", type=int, default=90)
    i = sp.add_parser("item")
    for f in ("--key", "--run", "--verdict", "--use", "--effort"):
        i.add_argument(f, required=True)
    i.add_argument("--score", type=int, required=True)
    i.add_argument("--systems", default="")
    i.add_argument("--source-url", default="")
    i.add_argument("--status", default="proposed")
    t = sp.add_parser("timer-add")
    for f in ("--key", "--due", "--why"):
        t.add_argument(f, required=True)
    t.add_argument("--every-days", type=int, default=0)
    sp.add_parser("timers-due")
    o = sp.add_parser("outbox")
    o.add_argument("--bar", type=int, default=70)
    o.add_argument("--max", type=int, default=5)
    o.add_argument("--quiet-days", type=int, default=0)
    m = sp.add_parser("mark-told")
    m.add_argument("--key", required=True)
    m.add_argument("--line", required=True)
    f = sp.add_parser("feedback")
    f.add_argument("--key", required=True)
    f.add_argument("--reply", required=True)
    f.add_argument("--note", required=True)
    r = sp.add_parser("run-log")
    r.add_argument("--run", required=True)
    r.add_argument("--outcome", required=True)
    r.add_argument("--note", default="")
    sp.add_parser("selftest")
    a = ap.parse_args(argv)
    return {"init": cmd_init, "enqueue": cmd_enqueue, "drain": cmd_drain, "claim": cmd_claim,
            "release": cmd_release, "item": cmd_item, "timer-add": cmd_timer_add,
            "timers-due": cmd_timers_due, "outbox": cmd_outbox, "mark-told": cmd_mark_told,
            "feedback": cmd_feedback, "run-log": cmd_run_log, "selftest": cmd_selftest}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
