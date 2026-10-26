#!/usr/bin/env python3
"""Jev/TypeSafe spend watcher (Guardian 2026-10-26). No model, no paid API.
Sums today's spend from the Pi-Dev-Ops Jev ledgers. Alerts once per day per threshold
(80% and 100% of cap) via the Hermes home Telegram bot and a W-TYPESAFE-CAP job in ops/jobs.json.
Ledger day = UTC date (that's how the ledgers key spend). Env overrides for testing:
JEV_WATCH_LEDGERS (colon list), JEV_WATCH_OPS, JEV_WATCH_STATE, JEV_WATCH_DRY=1, JEV_WATCH_CAP."""
import json, os, sqlite3, datetime, tempfile, urllib.request, urllib.parse
REPO = os.path.expanduser("~/relint/pdo")
CAP = float(os.environ.get("JEV_WATCH_CAP", "20"))
LEDGERS = os.environ.get("JEV_WATCH_LEDGERS", ":".join([
    f"{REPO}/.harness/skill-router-ledger.sqlite", f"{REPO}/.harness/jev-shadow-ledger.sqlite",
    f"{REPO}/.harness/jev-spend.json"])).split(":")
OPS = os.environ.get("JEV_WATCH_OPS", "/Volumes/Mini Mini 2T Storage/ops")
STATE = os.environ.get("JEV_WATCH_STATE", os.path.expanduser("~/.local/state/jev-cap-watcher.json"))
DRY = os.environ.get("JEV_WATCH_DRY") == "1"
DAY = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
NOW = datetime.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M%z")

def spent_today():
    total = 0.0
    for p in LEDGERS:
        if not p or not os.path.exists(p):
            continue
        try:
            if p.endswith(".json"):
                total += float(json.load(open(p)).get(DAY, 0.0))
            else:
                with sqlite3.connect(f"file:{p}?mode=ro", uri=True) as db:
                    total += db.execute("SELECT COALESCE(SUM(COALESCE(actual_usd, reserved_usd)),0) FROM calls WHERE day=?", (DAY,)).fetchone()[0]
        except Exception:
            pass
    return total

def telegram(text):
    env = {}
    try:
        for line in open(os.path.expanduser("~/.hermes/.env")):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1); env[k] = v.strip().strip('"').strip("'")
    except Exception:
        return "no hermes env"
    tok, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_HOME_CHANNEL") or env.get("TELEGRAM_ALERT_CHAT_ID")
    if not tok or not chat:
        return "telegram not configured"
    if DRY:
        return "dry-run (would send)"
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20)
        return "sent"
    except Exception as e:
        return f"send failed: {type(e).__name__}"

def job(level, spent, tg):
    path = os.path.join(OPS, "jobs.json")
    d = json.load(open(path))
    msg = f"TypeSafe (Jev) spend ${spent:.2f} today (UTC day {DAY}) reached {level}% of ${CAP:.0f}/day cap. Telegram: {tg}"
    j = next((x for x in d["jobs"] if x["id"] == "W-TYPESAFE-CAP"), None)
    if j is None:
        d["jobs"].append({"id": "W-TYPESAFE-CAP", "title": f"ALERT: {msg}", "owner": "Guardian Jev watcher",
                          "priority": "P1" if level >= 100 else "P2", "created": NOW, "updated": NOW,
                          "status": "open", "blocker": msg})
    else:
        j.update({"title": f"ALERT: {msg}", "updated": NOW, "status": "open", "blocker": msg,
                  "priority": "P1" if level >= 100 else "P2"})
    d["updated"] = NOW
    fd, tmp = tempfile.mkstemp(dir=OPS)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, path)

def main():
    spent = spent_today()
    st = json.load(open(STATE)) if os.path.exists(STATE) else {}
    if st.get("day") != DAY:
        st = {"day": DAY, "sent": []}
    for level in (80, 100):
        if spent >= CAP * level / 100 and level not in st["sent"]:
            text = (f"TypeSafe spend today is ${spent:.2f} — {level}% of your ${CAP:.0f} daily cap."
                    + (" New TypeSafe calls stop until the daily reset (10am Brisbane)." if level >= 100 else ""))
            tg = telegram(text)
            job(level, spent, tg)
            st["sent"].append(level)
            print(NOW, level, f"{spent:.2f}", tg)
    st["last_spent"] = round(spent, 4); st["last_run"] = NOW
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(st, open(STATE, "w"))

if __name__ == "__main__":
    main()
