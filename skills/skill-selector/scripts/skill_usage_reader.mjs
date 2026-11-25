// Reader for the Skill-usage telemetry log (UNI-3579 Phase 1, PR-A). Called by
// `skill_shelf.mjs usage`.
//
// A dead hook and zero use look the same in a count, so this reader never prints 0
// where it cannot prove the log is complete. Each line below that it cannot prove
// prints UNKNOWN with the reason:
//   - no log at all
//   - no `session` event in the last 26 h
//   - Skill calls in recent transcripts are newer than the newest telemetry event
//   - a transcript Skill tool_use_id after the newest `installed` event is not in the log
//     (`missing N of M`); for failures, an execution-time error with no `failed` event
// Skill calls rejected at validation (`<tool_use_error>`) fire no hook; they are printed
// as `rejected before run: N` and are not counted as missing. Skills typed as slash
// commands do not go through the Skill tool and are not seen at all (stated limit).
//
// Exit: 0 every line proven, 1 at least one UNKNOWN, 2 read error.
import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";

const DAY_MS = 24 * 3600 * 1000;
const FRESH_MS = 26 * 3600 * 1000;
const KEEP_MONTHS = 12;
const READ_CONCURRENCY = 64;
const SKILL_NEEDLE = Buffer.from('"name":"Skill"');

function monthsAgo(name, now) {
  const m = /^(\d{4})-(\d{2})\.jsonl$/.exec(name);
  if (!m) return null;
  return (now.getUTCFullYear() - Number(m[1])) * 12 + (now.getUTCMonth() + 1 - Number(m[2]));
}

export function readLog(dir, now = new Date()) {
  if (!fs.existsSync(dir)) return null;
  const records = [];
  for (const name of fs.readdirSync(dir).sort()) {
    const age = monthsAgo(name, now);
    if (age === null) continue;
    if (age > KEEP_MONTHS) {
      try {
        fs.unlinkSync(path.join(dir, name));
      } catch (e) {
        if (e.code !== "ENOENT") throw e;
      }
      continue;
    }
    for (const line of fs.readFileSync(path.join(dir, name), "utf8").split("\n")) {
      if (!line) continue;
      try {
        records.push(JSON.parse(line));
      } catch {}
    }
  }
  return records;
}

// Skill calls in transcripts modified in the last 26 h. Files are read 64 at a time and
// skipped after one byte search when they never mention the Skill tool, so 10,000 files
// stay under the 5 s budget (open+read is the cost on this estate, not parsing).
export async function readTranscripts(root, now = new Date()) {
  const calls = [];
  if (!fs.existsSync(root)) return calls;
  const cutoff = now.getTime() - FRESH_MS;
  const files = [];
  for (const proj of fs.readdirSync(root, { withFileTypes: true })) {
    if (!proj.isDirectory()) continue;
    const pdir = path.join(root, proj.name);
    for (const f of fs.readdirSync(pdir)) {
      if (!f.endsWith(".jsonl")) continue;
      const p = path.join(pdir, f);
      let st;
      try {
        st = fs.statSync(p);
      } catch {
        continue;
      }
      if (st.mtimeMs >= cutoff) files.push(p);
    }
  }
  let next = 0;
  const worker = async () => {
    while (next < files.length) {
      const p = files[next++];
      let buf;
      try {
        buf = await fsp.readFile(p);
      } catch {
        continue;
      }
      if (buf.indexOf(SKILL_NEEDLE) < 0) continue;
      calls.push(...parseTranscript(buf.toString("utf8")));
    }
  };
  await Promise.all(Array.from({ length: READ_CONCURRENCY }, worker));
  return calls;
}

function parseTranscript(text) {
      const byId = new Map();
      for (const line of text.split("\n")) {
        if (!line.includes('"name":"Skill"') && !line.includes("tool_result")) continue;
        let d;
        try {
          d = JSON.parse(line);
        } catch {
          continue;
        }
        const content = d?.message?.content;
        if (!Array.isArray(content)) continue;
        for (const c of content) {
          if (c?.type === "tool_use" && c.name === "Skill" && typeof c.id === "string") {
            byId.set(c.id, { session_id: d.sessionId, tool_use_id: c.id, ts: Date.parse(d.timestamp), outcome: "pending" });
          } else if (c?.type === "tool_result" && byId.has(c.tool_use_id)) {
            const text = typeof c.content === "string" ? c.content : JSON.stringify(c.content ?? "");
            byId.get(c.tool_use_id).outcome = c.is_error ? (text.includes("<tool_use_error>") ? "rejected" : "error") : "ok";
          }
        }
      }
      return [...byId.values()];
}

const age = (ms, now) => (ms === null ? "never" : `${((now - ms) / 3600000).toFixed(1)} h ago`);

export async function report({ logDir, transcriptRoot, now = new Date() }) {
  const lines = [];
  let unknown = false;
  const say = (s) => lines.push(s);
  const unk = (s) => {
    unknown = true;
    lines.push(`UNKNOWN: ${s}`);
  };

  const all = readLog(logDir, now);
  if (all === null || all.length === 0) {
    unk("no telemetry log (hook not installed, or it has never written)");
    say("invoked: UNKNOWN");
    say("failed: UNKNOWN");
    return { text: lines.join("\n"), unknown: true };
  }
  const probeSessions = new Set(all.filter((r) => r.event === "install_probe").map((r) => r.session_id));
  const isProbe = (sid) => probeSessions.has(sid) || /^(install-probe|installed)-/.test(sid ?? "");
  const recs = all.filter((r) => !isProbe(r.session_id) || r.event === "installed" || r.event === "install_probe");
  const t = (r) => Date.parse(r.ts);
  const newest = Math.max(...recs.map(t).filter(Number.isFinite));
  const installs = recs.filter((r) => r.event === "installed");
  const installedAt = installs.length ? Math.max(...installs.map(t)) : null;
  const hook = [...recs].reverse().find((r) => r.hook)?.hook ?? "unknown";
  say(`hook sha: ${hook}`);

  const machines = [...new Set(recs.map((r) => r.machine).filter(Boolean))].sort();
  for (const m of machines) {
    const mine = recs.filter((r) => r.machine === m);
    const last = (ev) => {
      const xs = mine.filter((r) => r.event === ev).map(t);
      return xs.length ? Math.max(...xs) : null;
    };
    say(`machine ${m}: last session ${age(last("session"), now)}, last invoked ${age(last("invoked"), now)}`);
  }
  const sentinel = path.join(logDir, ".write-failed");
  if (fs.existsSync(sentinel)) say(`write-failed sentinel: set ${age(fs.statSync(sentinel).mtimeMs, now)}`);

  const lastSession = recs.filter((r) => r.event === "session" && !isProbe(r.session_id)).map(t);
  if (!lastSession.length || now - Math.max(...lastSession) > FRESH_MS) unk("no session event in the last 26 h");
  if (installedAt === null) unk("no installed event; telemetry was never installed here");

  const calls = (await readTranscripts(transcriptRoot, now)).filter((c) => !isProbe(c.session_id));
  const newerThanLog = calls.filter((c) => c.ts > newest && c.outcome !== "rejected");
  if (newerThanLog.length) unk(`${newerThanLog.length} transcript Skill call(s) are newer than the newest telemetry event`);

  const seen = new Set(recs.filter((r) => r.event === "invoked" || r.event === "failed").map((r) => `${r.session_id} ${r.tool_use_id}`));
  const failedSeen = new Set(recs.filter((r) => r.event === "failed" && r.skill).map((r) => `${r.session_id} ${r.tool_use_id}`));
  const afterInstall = installedAt === null ? calls : calls.filter((c) => c.ts > installedAt);
  const rejected = afterInstall.filter((c) => c.outcome === "rejected");
  const runnable = afterInstall.filter((c) => c.outcome !== "rejected");
  const missing = runnable.filter((c) => !seen.has(`${c.session_id} ${c.tool_use_id}`));
  say(`rejected before run: ${rejected.length}`);
  if (missing.length) unk(`missing ${missing.length} of ${runnable.length} transcript Skill calls`);
  const failMissing = runnable.filter((c) => c.outcome === "error" && !failedSeen.has(`${c.session_id} ${c.tool_use_id}`));

  const counted = new Map();
  for (const r of recs) {
    if ((r.event !== "invoked" && r.event !== "failed") || !r.skill || isProbe(r.session_id)) continue;
    counted.set(`${r.session_id} ${r.tool_use_id}`, r);
  }
  const by = (ev) => {
    const m = new Map();
    for (const r of counted.values()) if (r.event === ev) m.set(r.skill, (m.get(r.skill) ?? 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  };
  const block = (ev, extraUnknown) => {
    if (unknown || extraUnknown) {
      say(`${ev}: UNKNOWN`);
      return;
    }
    const rows = by(ev);
    say(`${ev}: ${rows.reduce((s, [, n]) => s + n, 0)}`);
    for (const [k, n] of rows) say(`  ${k} ${n}`);
  };
  block("invoked", false);
  if (failMissing.length) unk(`${failMissing.length} failed Skill call(s) have no failed event`);
  block("failed", failMissing.length > 0);
  const hookErrors = recs.filter((r) => r.event === "failed" && !r.skill).length;
  if (hookErrors) say(`hook errors (not skill failures): ${hookErrors}`);
  say("limit: skills typed as slash commands are not seen by this telemetry");
  return { text: lines.join("\n"), unknown };
}
