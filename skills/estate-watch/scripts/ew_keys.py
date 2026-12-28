"""estate-watch: key health (KEY-HEALTH.md). See estate_watch.py for the command line."""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

import ew_common as c
from ew_common import *  # noqa: F401,F403  constants and helpers shared by every report
import base64

# ---------------------------------------------------------------- key health

def scan_logs(text: str) -> List[str]:
    """Pattern NAMES found in a log. The text itself is never returned or stored."""
    return sorted({k for k, rx in LOG_PATTERNS if rx.search(text or "")})


def names_in_log(text: str, candidates: List[str]) -> List[str]:
    """Which of the known secret NAMES appear in the log. Names only, never values."""
    return sorted({n for n in candidates if re.search(r"\b%s\b" % re.escape(n), text or "")})


def workflow_files(full: str, branch: str) -> List[Dict[str, Any]]:
    try:
        listing = api("repos/%s/contents/.github/workflows?ref=%s" % (full, enc(branch)))
    except Unavailable as e:
        if "repository is empty" in str(e):
            return []
        # a 404 is also how GitHub says "you may not read this": the folder is only absent when the
        # folder above it can be listed and does not hold it
        if "HTTP 404" in str(e):
            for above, child in (("", ".github"), ("/.github", "workflows")):
                held = api("repos/%s/contents%s?ref=%s" % (full, above, enc(branch)))
                if child not in [x["name"] for x in held]:
                    return []
        raise
    files = []
    for item in listing or []:
        if not str(item.get("name", "")).endswith((".yml", ".yaml")):
            continue
        body = api("repos/%s/contents/.github/workflows/%s?ref=%s" % (full, enc(item["name"]), enc(branch)))
        text = base64.b64decode(body.get("content") or "").decode("utf-8", "replace")
        files.append({"path": item["path"], "text": text})
    return files


def parse_workflow(text: str) -> Dict[str, Any]:
    code = re.sub(r"(?m)(^|\s)#.*$", r"\1", text)      # YAML comments name no real input
    refs = sorted({m for m in SECRET_REF.findall(code) if m != "GITHUB_TOKEN"})
    scheduled = bool(re.search(r"^\s*schedule\s*:", text, re.M)) and "cron" in text
    name = re.search(r"^name\s*:\s*['\"]?(.+?)['\"]?\s*$", text, re.M)
    return {"secrets": refs, "scheduled": scheduled, "name": name.group(1) if name else None}


def repo_secret_names(full: str) -> Tuple[Optional[set], Optional[str]]:
    try:
        names = {s["name"] for s in paged("repos/%s/actions/secrets" % full, "secrets", 3, whole=True)}
        envs = [e for e in paged("repos/%s/environments" % full, "environments", whole=True)
                if "-pr-" not in e["name"].lower()]
        for env in envs:
            try:
                # names such as "app / production" hold a slash: encode it, or the path breaks
                names |= {s["name"] for s in paged("repos/%s/environments/%s/secrets" % (
                    full, enc(env["name"])), "secrets", 3, whole=True)}
            except Unavailable as e:
                # a key could live in this environment: without its list, absence is unproven
                # (no name: anyone who can deploy can name an environment, so it is outside text)
                return None, "environment secret list unreadable: %s" % why(e)
        return names, None
    except Unavailable as e:
        return None, str(e)


def activity(full: str, branch: str, file: str) -> str:
    """'disabled', 'idle' (no run in 30 days), 'green', 'red' or 'unknown' for one workflow file."""
    try:
        w = api("repos/%s/actions/workflows/%s" % (full, enc(file)))
        if w.get("state") != "active":
            return "disabled"
        runs = api("repos/%s/actions/workflows/%s/runs?branch=%s&per_page=30&exclude_pull_requests=true"
                   % (full, enc(file), enc(branch))).get("workflow_runs") or []
    except Unavailable as e:
        # 404: GitHub has no such workflow registered (a fork whose Actions were never
        # enabled, or a file Actions does not load), so it never runs
        return "disabled" if "404" in str(e) else "unknown"
    if not runs:
        return "idle"
    last = parse_ts(runs[0].get("created_at"))
    if last is None:
        return "unknown"
    if (c.NOW() - last).days > 30:
        return "idle"
    said = next((r["conclusion"] for r in runs if r.get("conclusion") in DECISIVE), None)
    return "unknown" if said is None else "green" if said == "success" else "red"


def key_health_repo(repo: Dict[str, Any], red: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    full, branch = repo["full_name"], repo.get("default_branch") or "main"
    res: Dict[str, Any] = {"repo": full, "rows": [], "error": None}
    try:
        wfs = workflow_files(full, branch)
    except Unavailable as e:
        res["error"] = str(e)
        return res
    needed: Dict[str, List[Tuple[str, str]]] = {}   # key -> [(file, workflow name)]
    for w in wfs:
        p = parse_workflow(w["text"])
        if not p["scheduled"]:
            continue
        for s in p["secrets"]:
            needed.setdefault(s, []).append((os.path.basename(w["path"]),
                                             p["name"] or w["path"]))
    if not needed:
        return res
    present, err = repo_secret_names(full)
    # Red workflows on the default branch, by name. Logs are read only for real failures.
    red_wf = {f.get("name"): f for f in (red or {}).get("failing", [])
              if f.get("source") == "actions"}
    evidence: Dict[str, Tuple[List[str], List[str], Any]] = {}
    for name, f in red_wf.items():
        if f.get("kind") == "budget" or not f.get("run_id"):
            continue
        rc, out, _ = c.RUN(["gh", "run", "view", str(f["run_id"]), "-R", full, "--log-failed"],
                         timeout=120)
        if rc != 0:
            continue                       # absent from evidence: its log was not read
        pats = scan_logs(out)
        hit = names_in_log(out, list(needed))
        out = ""  # drop the log text now; nothing below may use it
        evidence[name] = (pats, hit, f["run_id"])
    for key, uses in sorted(needed.items()):
        wnames = {w for _, w in uses}
        state, ev, who = "unknown", "-", None
        if present is None:
            ev = "UNAVAILABLE secret list: %s" % cell(err, 80)
        elif key not in present:
            state, ev = "missing", "not a repo or environment secret"
            for n in {w for _, w in uses}:
                pats = evidence.get(n, ([], [], None))
                if set(pats[0]) & MISSING_PATTERNS:
                    ev += "; run %s: %s" % (pats[2], ",".join(sorted(set(pats[0]) & MISSING_PATTERNS)))
                    break
            acts = {activity(full, branch, f) for f, _ in uses}
            if "red" in acts or "unknown" in acts:
                pass
            elif acts <= {"disabled", "idle"}:
                who = "nobody: workflow disabled or not run in 30 days"
            elif acts <= {"green", "disabled", "idle"}:
                who = "nobody: optional, the workflow passes without it"
        else:
            red_here = [n for n in wnames if n in red_wf]
            unread = [n for n in red_here if red_wf[n].get("kind") != "budget" and n not in evidence]
            if not red_here and (red is None or red.get("error") or red.get("gaps")):
                ev = "present; UNAVAILABLE: this repository's red-main scan is missing or incomplete"
            elif not red_here:
                state, ev = "ok", "present; its scheduled workflows are not red on %s" % branch
            elif all(red_wf[n].get("kind") == "budget" for n in red_here):
                ev = "present; workflow never started (Actions budget), so untested"
            else:
                ev = ("present; run %s: log UNAVAILABLE" % red_wf[unread[0]].get("run_id") if unread
                      else "present; workflow red, log names no auth failure for it")
                for n in red_here:
                    pats, hit, run_id = evidence.get(n, ([], [], red_wf[n].get("run_id")))
                    # the key IS listed, so a "not set" pattern belongs to another input;
                    # only an authentication failure can point at this key
                    auth = sorted(set(pats) & AUTH_PATTERNS)
                    if not auth:
                        other = sorted(set(pats) & MISSING_PATTERNS)
                        if other:
                            ev = "present; run %s fails on another input (%s)" % (
                                run_id, ",".join(other))
                        continue
                    sole = len([k for k, u in needed.items() if n in {w for _, w in u}]) == 1
                    if key in hit or sole:
                        state = "dead"
                        ev = "run %s: %s%s" % (run_id, ",".join(auth),
                                               "" if key in hit else " (only secret it uses)")
                        break
                    ev = "present; run %s shows %s but does not name it" % (run_id, ",".join(auth))
        res["rows"].append({"key": key, "where": "%s (%s)" % (full.split("/")[1], ", ".join(
            sorted({f for f, _ in uses}))), "state": state, "evidence": ev,
            "who": who or "Phill (secret entry)" if state in ("missing", "dead") else
            "estate-watch" if state == "unknown" else "-"})
    return res


def probe_clis() -> List[Dict[str, str]]:
    """Login state of local CLIs. Only a derived state is kept; output is discarded."""
    rows = []

    def row(key, cmd, ok_rx, how, dead_rx):
        """dead needs the tool's own logged-out wording: a timeout or an outage is not a dead login."""
        rc, out, err = c.RUN(cmd, timeout=20)
        text = (out or "") + (err or "")
        if rc == 0 and not text.strip():
            text = "lists nothing"
        if rc == 127:
            state = "missing"
        elif rc == 0 and re.search(ok_rx, text) and text != "lists nothing":
            state = "ok"
        elif rc == 124 or not re.search(dead_rx, text, re.I):
            state = "unknown"              # failed for another reason, such as a rate limit
        else:
            state = "dead"
        rows.append({"key": key, "where": "this Mac", "state": state,
                     "evidence": "`%s` exit %s" % (how, rc),
                     "who": "Phill (re-login)" if state == "dead" else "-"})

    # the rate_limit endpoint costs no quota, and only a rejected token returns 401 there
    row("gh CLI login", ["gh", "api", "rate_limit", "--jq", ".rate.limit"],
        r"^\d+", "gh api rate_limit", dead_rx=r"Bad credentials|HTTP 401")
    row("Vercel CLI login", ["vercel", "whoami"], r"\S", "vercel whoami",
        r"not logged in|no existing credentials|token (?:provided )?(?:is )?(?:not valid|invalid)|vercel login")
    row("1Password CLI account", ["op", "account", "list"], r"\S", "op account list (no item reads)",
        r"lists nothing|no accounts? configured|not (?:currently )?signed in")
    row("Codex login (ChatGPT)", ["codex", "login", "status"], r"Logged in", "codex login status",
        r"not logged in")
    row("Claude Code login", [os.path.join(HOME, ".local", "bin", "claude"), "auth", "status"],
        r'"loggedIn":\s*true', "claude auth status", r'"loggedIn":\s*false|not logged in')
    label = "Supabase CLI login"
    rows.append({"key": label, "where": "this Mac", "state": "unknown",
                 "evidence": "not probed: the supabase-write-gate hook refuses the supabase CLI "
                             "in agent shells; a read-only probe is not yet on its allow-list",
                 "who": "estate-watch"})
    return rows


def key_health(red: Optional[Dict[str, Any]] = None,
               repos: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    try:
        repos = repos if repos is not None else list_repos()
    except Unavailable as e:
        return {"error": str(e), "rows": [], "cli": probe_clis()}
    by_repo = {r["repo"]: r for r in (red or {}).get("repos", [])}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        res = list(ex.map(lambda r: guarded(key_health_repo, r, by_repo.get(r["full_name"])), repos))
    rows = [x for r in res for x in r["rows"]]
    return {"error": None, "rows": rows, "cli": probe_clis(),
            "unavailable": [(r["repo"], r["error"]) for r in res if r["error"]]}


def render_key_health(kh: Dict[str, Any]) -> str:
    order = {"dead": 0, "missing": 1, "unknown": 2, "ok": 3}
    out = ["# Key health", "",
           "Generated %s AEST by estate-watch key health (read-only). Secret NAMES only: the "
           "GitHub secrets endpoint returns names, never values, and log text is scanned in "
           "memory with only the pattern name and run id kept." % fmt_ts(c.NOW()), ""]
    if kh.get("error"):
        out += ["UNAVAILABLE: %s" % cell(kh["error"], 300), ""]
    rows = sorted(kh.get("cli", []) + kh.get("rows", []),
                  key=lambda r: (not str(r.get("who", "")).startswith("Phill"),
                                 order.get(r["state"], 9), r["where"], r["key"]))
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in order}
    yours = sum(1 for r in rows if str(r.get("who", "")).startswith("Phill"))
    out += ["%d dead, %d missing, %d unknown, %d ok (scheduled workflows' secrets plus local "
            "CLI logins). %d need Phill; they are listed first." % (
                counts["dead"], counts["missing"], counts["unknown"], counts["ok"], yours),
            "", "| Key | Where it is needed | State | Evidence | Who fixes |", "|---|---|---|---|---|"]
    for r in rows:
        out.append("| %s | %s | %s | %s | %s |" % (cell(r["key"], 50), cell(r["where"], 90),
                                                 r["state"], cell(r["evidence"], 110), r["who"]))
    un = kh.get("unavailable") or []
    out += ["", "## UNAVAILABLE (%d)" % len(un), ""]
    out += ["- %s: %s" % (repo, cell(e, 160)) for repo, e in un] or ["None."]
    return "\n".join(out) + "\n"


