#!/usr/bin/env python3
"""Guardian watcher (2026-10-26). No AI model, no paid APIs, read-only checks.
Checks the live sites, the /grow + /cards buy links, and open PRs (via gh, if signed in).
Writes one job per failing check into ops/jobs.json (ids W-*), and marks it done when it recovers.
Only touches its own W-* entries."""
import json, os, subprocess, urllib.request, datetime, tempfile
OPS = "/Volumes/Mini Mini 2T Storage/ops"
NOW = datetime.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M%z")
GH = "/opt/homebrew/bin/gh"

def get(url):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "guardian-watcher"}), timeout=20)
        return r.status, r.read(400000).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return 0, str(e)

def checks():
    out = {}
    for key, url in [("W-SITE-UG", "https://unite-group.in/"), ("W-SITE-GROW", "https://unite-group.in/grow"),
                     ("W-SITE-CARDS", "https://unite-group.in/cards"), ("W-SITE-SYNTHEX", "https://synthex.social/")]:
        s, body = get(url)
        out[key] = (s == 200, f"{url} returned HTTP {s}" if s != 200 else "")
        if key == "W-SITE-GROW" and s == 200:
            ok = "buy.stripe.com" in body
            out["W-STRIPE-GROW-LINKS"] = (ok, "" if ok else "/grow has no live Stripe buy links yet (STRIPE_PAYMENT_LINK_* not set)")
        if key == "W-SITE-CARDS" and s == 200:
            ok = "buy.stripe.com" in body
            out["W-STRIPE-CARD-LINKS"] = (ok, "" if ok else "/cards page shows no Stripe buy link")
    if os.path.exists(GH):
        for repo, pr in [("CleanExpo/Unite-Group", "1271"), ("CleanExpo/Synthex", "1086")]:
            try:
                r = subprocess.run([GH, "pr", "view", pr, "-R", repo, "--json", "state,statusCheckRollup"],
                                   capture_output=True, text=True, timeout=60)
                if r.returncode != 0:
                    continue
                d = json.loads(r.stdout)
                if d["state"] != "OPEN":
                    out[f"W-PR-{pr}"] = (True, "")
                    continue
                bad = [c.get("name") for c in d["statusCheckRollup"] if c.get("conclusion") in ("FAILURE", "TIMED_OUT", "CANCELLED")]
                out[f"W-PR-{pr}"] = (not bad, f"{repo}#{pr} open with failing checks: {', '.join(bad[:5])}" if bad else "")
            except Exception:
                pass
    return out

def main():
    path = os.path.join(OPS, "jobs.json")
    with open(path) as f:
        d = json.load(f)
    jobs = {j["id"]: j for j in d["jobs"]}
    changed = False
    for jid, (ok, msg) in checks().items():
        j = jobs.get(jid)
        if not ok:
            if j is None or j["status"] == "done":
                new = {"id": jid, "title": f"ALERT: {msg}", "owner": "Guardian watcher", "priority": "P1",
                       "created": NOW, "updated": NOW, "status": "open", "blocker": msg}
                if j is None:
                    d["jobs"].append(new)
                else:
                    j.update({k: new[k] for k in ("title", "updated", "status", "blocker")})
                changed = True
        elif j is not None and j["status"] != "done":
            j.update({"status": "done", "updated": NOW, "blocker": ""})
            changed = True
    if changed:
        d["updated"] = NOW
        fd, tmp = tempfile.mkstemp(dir=OPS)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, path)
    with open(os.path.join(OPS, ".watcher-last-run"), "w") as f:
        f.write(NOW + "\n")

if __name__ == "__main__":
    main()
