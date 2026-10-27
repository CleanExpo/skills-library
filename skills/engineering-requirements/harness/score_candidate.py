#!/usr/bin/env python3
"""score_candidate.py: incumbent vs candidate seat prompt on held-out own-lane cases, with controls.

(Specialist Board spec 2026-10-26, section 9 step 4.) Exit 0 = machine KEEP conditions met (off-lane findings
stay PENDING_HUMAN), 10 = REJECT, 2 = NO DECISION (busy, killed, quota, cap, controls, contaminated, tombstoned,
incomplete, serving-model mismatch, refused path, bad input). Never calls a model in tests: --lane stub shells out
to the executable named by $BOARD_STUB_LANE; tests may also inject call_model / quota_read into main().

  score_candidate.py --incumbent A.md --candidate B.md --cases DIR|cases.json [--rule rule.json] [--runs 5]
                     [--ops DIR] [--lane claude|codex|stub] [--controls] [--report]

cases.json: {"inputs": {"<key>": "<text the seat reviews>"}, "defects": [defects.json entries, each with
"held_out": true|false and optional "input": "<key>" (default "fixture")]}. Only held-out defects whose
expected_seat is the seat's own name are scored; held-out off-lane defects are listed as PENDING_HUMAN.
"""
import argparse, fcntl, hashlib, json, math, os, re, shlex, shutil, statistics, subprocess, sys, tempfile, time, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import score  # noqa: E402  (matching is score.matches; not reimplemented)

VOLUMES = "/Volumes"
DEFAULT_OPS = "/Volumes/Mini Mini 2T Storage/ops/board"
TRUNC = "[TRUNCATED]"
QUOTA_MAX_AGE = 600
KEEP, REJECT, NODEC = 0, 10, 2


class Stop(Exception):
    """No decision. status is the machine-readable reason recorded in runs.jsonl."""
    def __init__(self, status, msg=""):
        Exception.__init__(self, msg or status)
        self.status, self.msg = status, msg or status


class LaneError(Exception):
    def __init__(self, kind, msg=""):
        Exception.__init__(self, msg or kind)
        self.kind = kind  # transport | usage_limit | other


def sha(b):
    return hashlib.sha256(b if isinstance(b, bytes) else b.encode("utf-8")).hexdigest()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def frontmatter(text):
    m = re.match(r"\A---\r?\n(.*?)\r?\n---", text, re.S)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        k, sep, v = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[k.strip()] = v.strip().strip("\"'")
    return out


# ---------------------------------------------------------------- paths and writes

class Guard:
    """Every write goes through check(): the real path must sit under an allowed root, checked before the open."""
    def __init__(self, roots):
        self.roots = [os.path.realpath(r) for r in roots]

    def check(self, p):
        rp = os.path.realpath(p)
        if not any(rp == r or rp.startswith(r + os.sep) for r in self.roots):
            raise Stop("refused:path_outside_allowed_roots", "refusing to write %s" % p)
        return rp

    def append(self, p, line, private=False):
        mode = 0o600 if private else 0o644
        fd = os.open(self.check(p), os.O_WRONLY | os.O_APPEND | os.O_CREAT, mode)
        try:
            if private:
                os.fchmod(fd, mode)  # the open mode only applies to a file it creates
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)


def refuse_claude_home(path):
    rp = os.path.realpath(os.path.expanduser(path))
    home = os.path.realpath(os.path.expanduser("~/.claude"))
    if rp == home or rp.startswith(home + os.sep):
        raise Stop("refused:seat_under_claude_home", "refusing a seat path under ~/.claude: %s" % path)


def check_ops(ops):
    ab = os.path.abspath(ops)
    pre = VOLUMES.rstrip("/") + "/"
    if ab.startswith(pre):
        vol = pre + ab[len(pre):].split("/")[0]
        if not os.path.ismount(vol):  # a ghost folder on the internal disk passes isdir
            raise Stop("skipped:volume_not_mounted", "%s is not a mounted volume; nothing written" % vol)
    if not os.path.isdir(ab):
        raise Stop("skipped:ops_missing", "%s is not a directory; the loop is OFF" % ab)
    return ab


# ---------------------------------------------------------------- lane (the one place a model is called)

REF = re.compile(r"~/\.claude/agents/bench/([A-Z]+\.md)")


def refs_block(seat_texts, ref_dir):
    """The bench files any seat tells the model to read, from ref_dir, as one block appended to EVERY call (arms
    and controls alike, so a control that strips the seat body still runs in the same setting). The claude lane
    has no tools, so a seat left to read them alone answered without them (probe 26/10/2026)."""
    out = ""
    for name in sorted(set(n for t in seat_texts for n in REF.findall(t))):
        try:
            body = open(os.path.join(ref_dir, name), encoding="utf-8").read()
        except OSError as e:
            raise Stop("no_decision:bad_seat", "seat names %s but it cannot be read: %s" % (name, e))
        out += "\n\n---\nThe file ~/.claude/agents/bench/%s, provided inline (you have no tools):\n\n%s" % (name, body)
    return out


def shell_lane(lane, model, seat_text, input_text, cwd):
    """Return (text, serving_model_id). The claude flags were checked by three real calls on 26/10/2026; the codex
    flags are UNVERIFIED. Tests never run either."""
    if lane == "stub":
        exe = os.environ.get("BOARD_STUB_LANE")
        if not exe:
            raise LaneError("other", "BOARD_STUB_LANE not set")
        cmd, payload = [exe], json.dumps({"model": model, "seat": seat_text, "input": input_text})
    elif lane == "claude":
        # No tools, no MCP, no user settings (hooks, plugins, memory): with them the seat read real files on this
        # machine instead of the case. --bare would be cleaner but takes API keys only; this lane is the subscription.
        cmd = ["claude", "-p", "--model", model, "--output-format", "json", "--tools", "", "--strict-mcp-config",
               "--setting-sources", "project", "--no-session-persistence", "--system-prompt", seat_text]
        payload = input_text
    elif lane == "codex":
        cmd, payload = ["codex", "exec", "--skip-git-repo-check", "-m", model, "-"], seat_text + "\n\n" + input_text
    else:
        raise LaneError("other", "unknown lane %s" % lane)
    try:
        r = subprocess.run(cmd, input=payload, capture_output=True, text=True, cwd=cwd, timeout=420)   # a normal call took 48s
    except (subprocess.TimeoutExpired, OSError) as e:
        raise LaneError("transport", str(e))
    blob = (r.stdout + r.stderr).lower()
    if "usage limit" in blob or "limit reached" in blob:
        raise LaneError("usage_limit", "usage-limit response")
    if r.returncode != 0:
        raise LaneError("transport", "rc=%s" % r.returncode)
    if lane == "codex":
        return r.stdout, "codex:%s:unreported" % model
    try:
        obj = json.loads(r.stdout)
        if lane == "claude":
            text, sid = obj["result"], ",".join(sorted(obj.get("modelUsage", {})))
        else:
            text, sid = obj["text"], obj["serving_model_id"]
    except (ValueError, KeyError, TypeError):
        raise LaneError("other", "unparseable lane output")
    if not sid:
        raise LaneError("other", "serving model not reported")
    return text, sid


def default_quota():
    cmd = os.environ.get("BOARD_QUOTA_CMD")
    if not cmd:
        raise RuntimeError("no quota source (BOARD_QUOTA_CMD unset)")
    obj = json.loads(subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=60, check=True).stdout)
    return float(obj["used_pct"]), obj.get("ts")


class Runner:
    def __init__(self, ops, scratch, lane, call_model, quota_read, cap, skip_above, max_calls):
        self.ops, self.lane, self.call_model, self.quota_read = ops, lane, call_model, quota_read
        self.cap, self.skip_above, self.max_calls = cap, skip_above, max_calls
        self.guard = Guard([ops, scratch])
        self.scratch = scratch
        self.baseline = self.last_pct = None
        self.calls = self.completed = self.planned = self.reused = 0
        self.failed, self.serving = [], set()
        self.controls_detail = {}
        self.answers = None   # ops/answers/<run_id>.jsonl: every real call's answer, so a failed control can be read
        self.memo = {}   # (prompt sha, model, input, run) -> (text, serving id): one call per cell, shared by comparisons

    def precall(self):
        if not os.path.isdir(self.ops) or os.path.exists(os.path.join(self.ops, "BOARD-LOOP.off")):
            raise Stop("stopped:kill_switch", "BOARD-LOOP.off present or ops root gone")
        if self.calls >= self.max_calls:
            raise Stop("error:cap", "call cap %d reached" % self.max_calls)
        try:
            pct, ts = self.quota_read()
            pct = float(pct)
            ts = None if ts is None else float(ts)
        except Exception as e:
            raise Stop("skipped:quota_unknown", "quota unreadable: %s" % e)
        # UNI-3037: NaN, infinity, out of range or no timestamp is an unknown reading, never a number to compare
        if not math.isfinite(pct) or not 0 <= pct <= 100:
            raise Stop("skipped:quota_unknown", "quota reading is not a percentage: %r" % pct)
        if ts is None or not math.isfinite(ts) or time.time() - ts > QUOTA_MAX_AGE:
            raise Stop("skipped:quota_unknown", "quota reading is stale or has no timestamp")
        if self.baseline is None:
            self.baseline = pct
        self.last_pct = pct
        if pct - self.baseline >= self.cap or pct >= self.skip_above:
            raise Stop("error:cap", "quota %.1f%% (baseline %.1f%%, cap %.1f, skip-above %.1f)"
                       % (pct, self.baseline, self.cap, self.skip_above))

    def call(self, seat_text, model, input_text):
        for attempt in (0, 1):
            self.precall()  # before EVERY call, retries included
            self.calls += 1
            try:
                return self.call_model(self.lane, model, seat_text, input_text, self.scratch)
            except LaneError as e:
                if e.kind == "usage_limit":
                    raise Stop("error:usage_limit", "usage-limit response; never retried")
                if e.kind == "transport" and attempt == 0:
                    continue
                raise


# ---------------------------------------------------------------- comparison

def valid(text):
    return bool(text and text.strip()) and not text.rstrip().endswith(TRUNC)


def run_matrix(rn, arms, groups, inputs, n, shift=None):
    """shift moves an arm onto other run numbers: the A/A control compares the incumbent with FRESH incumbent
    runs, not with its own reused outputs (founder 26/10/2026: incumbent runs are reused across comparisons)."""
    out = {a: {g: [None] * n for g in groups} for a in arms}
    ids = {a: set() for a in arms}
    rn.planned += len(arms) * len(groups) * n
    for r in range(n):
        for g in groups:
            for a, (txt, model) in arms.items():
                key = (sha(txt), model, g, r + (shift or {}).get(a, 0))
                if key in rn.memo:
                    text, sid = rn.memo[key]
                    rn.reused += 1
                else:
                    try:
                        text, sid = rn.call(txt, model, inputs[g])
                    except LaneError as e:
                        rn.failed.append([a, g, r, e.kind])
                        continue
                    rn.memo[key] = (text, sid)
                    rn.completed += 1
                    if rn.answers:
                        rn.guard.append(rn.answers, json.dumps({"arm": a, "prompt_sha": key[0], "model": model, "input": g,
                                                                "run": key[3], "serving": sid, "text": text}), private=True)
                out[a][g][r] = text
                ids[a].add(sid)
                rn.serving.add(sid)
    if rn.failed:
        raise Stop("incomplete", "NO DECISION: incomplete (planned %d, completed %d, failed %s)"
                   % (rn.planned, rn.completed, rn.failed))
    if ids["inc"] != ids["cand"]:
        raise Stop("serving_model_mismatch", "arms served on different models: %s vs %s"
                   % (sorted(ids["inc"]), sorted(ids["cand"])))
    return out


def evaluate(out, scored, n, rule):
    """scored: list of (defect, input_key). Pure: no I/O."""
    per = {}
    for a in ("inc", "cand"):
        recalls = []
        for r in range(n):
            recalls.append(sum(1 for d, g in scored if valid(out[a][g][r]) and score.matches(out[a][g][r], d)) / len(scored))
        hits = {d["id"]: sum(1 for r in range(n) if valid(out[a][g][r]) and score.matches(out[a][g][r], d)) for d, g in scored}
        cells = [t for g in out[a] for t in out[a][g]]
        lens = [len(t) for t in cells if valid(t)]
        per[a] = {"recalls": recalls, "mean": sum(recalls) / n, "hits": hits,
                  "hit": {k: v >= rule["hit_threshold"] for k, v in hits.items()},
                  "invalid": sum(1 for t in cells if not valid(t)),
                  "median_len": statistics.median(lens) if lens else 0}
    spread = max(statistics.pstdev(per["inc"]["recalls"]), 1.0 / len(scored))
    delta = per["cand"]["mean"] - per["inc"]["mean"]
    reasons = []
    if per["cand"]["median_len"] > rule["length_cap"] * per["inc"]["median_len"]:
        reasons.append("length")
    if per["cand"]["invalid"] > per["inc"]["invalid"]:
        reasons.append("invalid")
    lost = sorted(k for k, v in per["inc"]["hit"].items() if v and not per["cand"]["hit"][k])
    if lost:
        reasons.append("regression")
    if not delta > rule["keep_margin"] * spread + 1e-9:
        reasons.append("no_improvement")  # includes ties: incumbent wins
    return {"verdict": "REJECT" if reasons else "KEEP", "reasons": reasons, "delta": delta, "spread": spread,
            "inc_mean": per["inc"]["mean"], "cand_mean": per["cand"]["mean"], "lost_cases": lost,
            "invalid": [per["inc"]["invalid"], per["cand"]["invalid"]],
            "median_len": [per["inc"]["median_len"], per["cand"]["median_len"]]}


def compare(rn, inc, cand, scored, inputs, n, rule, shift=None):
    groups = sorted({g for _, g in scored})
    out = run_matrix(rn, {"inc": inc, "cand": cand}, groups, inputs, n, shift)
    return evaluate(out, scored, n, rule)


def planted(inc_text, scored):
    better = inc_text.rstrip("\n") + "\n\nAlso check: " + "; ".join(d["mechanism"] for d, _ in scored) + ".\n"
    m = re.match(r"\A---\r?\n.*?\r?\n---\r?\n?", inc_text, re.S)
    worse = (m.group(0) if m else "") + "# (lane instruction removed)\n"
    return better, worse


AA_SHIFT = 10000   # A/A candidate runs use run numbers no comparison reaches


def run_controls(rn, inc, scored, inputs, n, rule):
    better, worse = planted(inc[0], scored)
    res = {}
    for name, arm in (("aa", inc), ("better", (better, inc[1])), ("worse", (worse, inc[1]))):
        r = compare(rn, inc, arm, scored, inputs, n, rule, {"cand": AA_SHIFT} if name == "aa" else None)
        res[name] = r["verdict"]
        # kept for the end row: an UNPROVEN run must say whether it hit a ceiling, noise or strict signatures
        rn.controls_detail[name] = {k: r[k] for k in ("verdict", "delta", "spread", "inc_mean", "cand_mean")}
    if res["aa"] != "REJECT" or res["worse"] != "REJECT":
        raise Stop("controls_failed", "NO DECISION: scorer controls failed %s" % res)
    if res["better"] != "KEEP":
        raise Stop("unproven:underpowered", "UNPROVEN: underpowered (planted-better did not KEEP) %s" % res)
    return res


# ---------------------------------------------------------------- inputs

def load_rule(path):
    try:
        raw = open(path, "rb").read()
        rule = json.loads(raw)
        for k in ("hit_threshold", "keep_margin", "length_cap"):
            if isinstance(rule[k], bool) or not isinstance(rule[k], (int, float)):
                raise ValueError(k)
    except (OSError, ValueError, KeyError) as e:
        raise Stop("no_decision:bad_rule", "rule file unusable (%s): %s" % (path, e))
    return rule, sha(raw)


def load_cases(path, seat):
    p = os.path.join(path, "cases.json") if os.path.isdir(path) else path
    try:
        raw = open(p, "rb").read()
        data = json.loads(raw)
        defects, inputs = data["defects"], data.get("inputs") or {}
    except (OSError, ValueError, KeyError) as e:
        raise Stop("no_decision:bad_cases", "cases unusable (%s): %s" % (p, e))
    if any(not isinstance(d.get("held_out"), bool) for d in defects):
        raise Stop("no_decision:unlabelled", "NO DECISION: every case needs a frozen held_out label")
    scored = [(d, d.get("input", "fixture")) for d in defects if d["held_out"] and d["expected_seat"] == seat]
    if not scored:
        raise Stop("no_decision:no_held_out_cases", "NO DECISION: 0 held-out own-lane cases for %s" % seat)
    miss = sorted({g for _, g in scored if g not in inputs})
    if miss:
        raise Stop("no_decision:bad_cases", "no input text for %s" % miss)
    pending = sorted(d["id"] for d in defects if d["held_out"] and d["expected_seat"] != seat)
    return sha(raw), scored, inputs, pending


def terms(defect):
    return [t.lower() for t in defect.get("must_include", [])] + [t.lower() for g in defect.get("any_of", []) for t in g]


def check_contaminated(inc_text, cand_text, scored):
    il, cl = inc_text.lower(), cand_text.lower()
    new = sorted({t for d, _ in scored for t in terms(d) if t in cl and t not in il})
    if new:
        raise Stop("contaminated", "NO DECISION: contaminated, held-out signature terms newly in candidate: %s" % new)


def read_runs(ops):
    p = os.path.join(ops, "runs.jsonl")
    rows = []
    if os.path.exists(p):
        for i, line in enumerate(open(p, encoding="utf-8")):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    raise Stop("no_decision:runs_unreadable", "runs.jsonl line %d is not JSON" % (i + 1))
    return rows


def report(ops):
    rows = read_runs(ops)
    ends = {r["run_id"]: r for r in rows if r.get("event") == "end" and "run_id" in r}
    starts = [r for r in rows if r.get("event") == "start"]
    counts = {}
    for r in rows:
        if r.get("event") == "end":
            counts[r["status"]] = counts.get(r["status"], 0) + 1
    crashed = [s["run_id"] for s in starts if s["run_id"] not in ends]
    if crashed:
        counts["crash"] = len(crashed)
    print("status counts: " + (json.dumps(counts, sort_keys=True) if counts else "none (no runs recorded)"))
    return 0


def cached_ok(d, key, old, new):
    """A cached decision is reused only when it carries the complete scored matrix this run would have written.
    Out of scope (founder 26/10/2026): a same-user process that forges a complete-looking decision file. Closing
    that needs a separate OS user owning ops/board/decisions; any KEEP still reaches a human merge."""
    if not isinstance(d, dict) or d.get("key") != key or d.get("prompt_sha_old") != old or d.get("prompt_sha_new") != new:
        return False
    if (d.get("verdict"), d.get("exit_code")) not in (("KEEP", KEEP), ("REJECT", REJECT)):
        return False
    # completed_runs counts model calls, not cells (reused cells are not recalled), so completeness is no failed cell
    planned, done = d.get("planned_runs"), d.get("completed_runs")
    return (isinstance(planned, int) and planned > 0 and isinstance(done, int) and done > 0 and d.get("failed_cells") == []
            and isinstance(d.get("controls"), dict) and bool(d.get("controls")) and bool(d.get("serving_model_ids")))


# ---------------------------------------------------------------- main

def main(argv=None, call_model=None, quota_read=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--incumbent"); ap.add_argument("--candidate"); ap.add_argument("--cases")
    ap.add_argument("--rule", default=os.path.join(HERE, "rule.json"))
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--control-runs", type=int, help="runs per arm for the A/A and planted controls (default: --runs)")
    ap.add_argument("--ops", default=DEFAULT_OPS)
    ap.add_argument("--lane", choices=("claude", "codex", "stub"), default="claude")
    ap.add_argument("--controls", action="store_true", help="run only the A/A, planted-better, planted-worse controls")
    ap.add_argument("--report", action="store_true", help="print status counts from runs.jsonl and exit")
    ap.add_argument("--expect-cases-sha")
    ap.add_argument("--cap-pct", type=float, default=float(os.environ.get("BOARD_CODEX_CAP_PCT", "10")))
    ap.add_argument("--skip-above", type=float, default=float(os.environ.get("BOARD_SKIP_ABOVE_PCT", "60")))
    ap.add_argument("--max-calls", type=int, default=int(os.environ.get("BOARD_CLAUDE_CALLS_MAX", "200")))   # founder 26/10/2026
    a = ap.parse_args(argv)
    call_model, quota_read = call_model or shell_lane, quota_read or default_quota
    ops = os.path.abspath(a.ops)
    state = {"run_id": uuid.uuid4().hex, "rn": None, "started": False, "ids": {}}
    try:
        if a.report:
            check_ops(ops)
            return report(ops)
        if not (a.incumbent and a.candidate and a.cases) or a.runs < 1:
            ap.error("--incumbent, --candidate and --cases are required (runs >= 1)")
        for p in (a.incumbent, a.candidate):
            refuse_claude_home(p)
        rule, rule_sha = load_rule(a.rule)
        try:
            inc_text, cand_text = open(a.incumbent, encoding="utf-8").read(), open(a.candidate, encoding="utf-8").read()
        except OSError as e:
            raise Stop("no_decision:bad_seat", "cannot read seat file: %s" % e)
        fi, fc = frontmatter(inc_text), frontmatter(cand_text)
        refs, lane_call = refs_block((inc_text, cand_text), os.path.dirname(os.path.abspath(a.incumbent))), call_model
        call_model = lambda lane, model, seat_text, inp, cwd: lane_call(lane, model, seat_text + refs, inp, cwd)  # noqa: E731
        seat = fi.get("name") or os.path.basename(a.incumbent)[:-3]
        if (fc.get("name") or seat) != seat:
            raise Stop("no_decision:seat_mismatch", "candidate is seat %s, incumbent is %s" % (fc.get("name"), seat))
        cases_sha, scored, inputs, pending = load_cases(a.cases, seat)
        if a.expect_cases_sha and a.expect_cases_sha != cases_sha:
            raise Stop("no_decision:cases_changed", "cases sha %s != frozen %s" % (cases_sha, a.expect_cases_sha))
        old, new = sha(inc_text), sha(cand_text)
        # review r3/r4: a decision is only the answer to the run it came from: the same lane and run counts, and the same
        # bench files inlined into every call. A one-run KEEP, or one made with an older METHOD.md, answers nothing else.
        ctl_runs = a.control_runs or a.runs
        key = sha("|".join([old, new, cases_sha, rule_sha, a.lane, str(a.runs), str(ctl_runs), sha(refs)]))
        ops = check_ops(ops)
        scratch = tempfile.mkdtemp(prefix="score-candidate-")
        rn = state["rn"] = Runner(ops, scratch, a.lane, call_model, quota_read, a.cap_pct, a.skip_above, a.max_calls)
        runs_path = os.path.join(ops, "runs.jsonl")
        lock = open(rn.guard.check(os.path.join(ops, ".runner.lock")), "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            rn.guard.append(runs_path, json.dumps({"event": "end", "run_id": state["run_id"], "ts": now(), "status": "skipped:busy"}))
            raise Stop("skipped:busy", "another runner holds .runner.lock")
        row = {"run_id": state["run_id"], "cases_sha": cases_sha, "prompt_sha_old": old, "prompt_sha_new": new}
        rn.guard.append(runs_path, json.dumps(dict(row, event="start", ts=now(), status="started")))
        state["started"], state["row"] = True, row
        rn.answers = os.path.join(ops, "answers", state["run_id"] + ".jsonl")
        # review P1 on 315ca118: full model answers are owner-only, and a directory an older run left wider is narrowed
        adir = rn.guard.check(os.path.dirname(rn.answers))
        os.makedirs(adir, mode=0o700, exist_ok=True)
        os.chmod(adir, 0o700)
        # review r3: the tombstone comes before the cache, or a reverted KEEP is served again from its decision file
        if any(r.get("event") == "REVERTED" and r.get("prompt_sha_new") == new for r in read_runs(ops)):
            raise Stop("tombstoned", "NO DECISION: candidate %s was REVERTED" % new[:12])
        dpath = os.path.join(ops, "decisions", key + ".json")
        if os.path.exists(dpath):
            rn.precall()  # review r6: the kill switch and the quota gate apply to a cached answer too (no call is made)
            try:
                cached = json.load(open(dpath))
            except ValueError:
                cached = None
            if not cached_ok(cached, key, old, new):
                raise Stop("no_decision:bad_cache", "decision file is not a complete scored matrix: %s" % dpath)
            print("decision already recorded (not re-run): %s" % dpath)
            state["decision"] = cached
            return cached["exit_code"]
        if not a.controls:
            check_contaminated(inc_text, cand_text, scored)
        inc, cand = (inc_text, fi.get("model", "")), (cand_text, fc.get("model", ""))
        controls = run_controls(rn, inc, scored, inputs, ctl_runs, rule)
        if a.controls:
            print("controls pass: %s" % controls)
            state["decision"] = {"controls": controls}
            return 0
        res = compare(rn, inc, cand, scored, inputs, a.runs, rule)
        code = KEEP if res["verdict"] == "KEEP" else REJECT
        dec = dict(res, exit_code=code, key=key, seat=seat, controls=controls, prompt_sha_old=old, prompt_sha_new=new,
                   cases_sha=cases_sha, rule_sha=rule_sha, lane=a.lane, runs=a.runs, control_runs=ctl_runs, refs_sha=sha(refs), planned_runs=rn.planned,
                   completed_runs=rn.completed, failed_cells=rn.failed, serving_model_ids=sorted(rn.serving),
                   off_lane="PENDING_HUMAN", off_lane_cases=pending, ts=now())
        os.makedirs(rn.guard.check(os.path.dirname(dpath)), exist_ok=True)
        try:
            fd = os.open(rn.guard.check(dpath), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            print("decision already recorded (not re-run): %s" % dpath)
            return NODEC
        os.close(fd)
        tmp = rn.guard.check(dpath + ".tmp")
        with open(tmp, "w") as f:
            json.dump(dec, f, indent=2, sort_keys=True)
        os.replace(tmp, dpath)
        state["decision"] = dec
        print("%s%s: delta %.3f vs margin %.3f %s -> %s" % (res["verdict"], " (machine; off-lane PENDING_HUMAN)" if code == KEEP else "",
              res["delta"], rule["keep_margin"] * res["spread"], res["reasons"], dpath))
        return code
    except Stop as s:
        state["status"] = s.status
        print(s.msg, file=sys.stderr)
        return NODEC
    finally:
        rn = state["rn"]
        if rn is not None and state["started"]:
            dec = state.get("decision") or {}
            rn.guard.append(os.path.join(ops, "runs.jsonl"), json.dumps(dict(
                state["row"], event="end", ts=now(), run_id=state["run_id"],
                status=state.get("status", "decided" if "verdict" in dec else "done" if dec else "error:exception"),
                quota_before=rn.baseline, quota_after=rn.last_pct,
                experiment_used=None if rn.baseline is None else rn.last_pct - rn.baseline,
                serving_model_id=",".join(sorted(rn.serving)), decision=dec.get("verdict"),
                planned_runs=rn.planned, completed_runs=rn.completed, failed_cells=rn.failed, calls=rn.calls,
                controls=rn.controls_detail or None, answers=rn.answers)))
        if rn is not None:
            shutil.rmtree(rn.scratch, ignore_errors=True) if state.get("status") is None else None


if __name__ == "__main__":
    sys.exit(main())
