#!/usr/bin/env node
// skill-shelf: search -> pull -> use -> check-in for skills.
//
//   find "<task>" [--limit N] [--json]   search active + vault skills; prints only the top hits
//   checkout <name>                      symlink a vault skill into ~/.claude/skills (live-reloaded)
//   checkin <name> | --all | --stale H   remove links this tool made; never touches a real dir
//   pull <registry-name>                 fetch a reviewed, SHA-pinned outside repo into the vault
//   overrides [--write] [--keep a,b]     list the local long tail as name-only (settings.json)
//   status [--check]                     show checkouts; --check exits 3 on any inconsistency
//
// Search scoring is vendored unchanged from sorcerai/skill-router (MIT), see vendor/.
// Exit codes: 0 ok, 1 nothing found / nothing to do, 2 usage, 3 refused for safety.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { findSkillFiles, loadSkill, scoreItem, queryTokens, parseFrontmatter } from "./vendor/skill-router/lib.mjs";

const HOME = process.env.HOME ?? os.homedir();
const ACTIVE = path.join(HOME, ".claude/skills");
const VAULT = path.join(HOME, ".claude/skill-vault");
const ROUTER = path.join(ACTIVE, "index.md");
const REGISTRY = path.join(ACTIVE, "skill-watch/external-skills.json");
const SETTINGS = path.join(HOME, ".claude/settings.json");
const LEDGER = path.join(HOME, ".local/state/skill-shelf/checkouts.json");
const STALE_HOURS = Number(process.env.SKILL_SHELF_STALE_HOURS ?? 24);

const die = (code, msg) => {
  process.stderr.write(msg + "\n");
  process.exit(code);
};
const skipDir = (p) => /\/(node_modules|\.git|deprecated|in-progress)(\/|$)/.test(p);

// ---- index ---------------------------------------------------------------

// `| "phrase" / "phrase" | `skill` |` rows of the router. These are the words a person
// actually says, which is what retrieval studies found matters most in the indexed text.
const NAME_RE = /`([a-z0-9][a-z0-9:_-]*)`/g;
function routerPhrases() {
  const out = new Map();
  let text = "";
  try {
    text = fs.readFileSync(ROUTER, "utf8");
  } catch {
    return out;
  }
  for (const line of text.split("\n")) {
    const cells = line.split("|").map((c) => c.trim());
    if (cells.length < 4) continue;
    for (const m of cells[2].matchAll(NAME_RE)) {
      out.set(m[1], ((out.get(m[1]) ?? "") + " " + cells[1]).trim());
    }
  }
  return out;
}

// Exact router phrase -> the row's first (canonical) name. When the query IS one of these
// phrases, the entry point is what the person meant, even when a sub-skill carries the word
// in its name and would out-score it ("SEO" -> seo, not seo-plan).
function routerExact() {
  const out = new Map();
  let text = "";
  try {
    text = fs.readFileSync(ROUTER, "utf8");
  } catch {
    return out;
  }
  for (const line of text.split("\n")) {
    const cells = line.split("|").map((c) => c.trim());
    if (cells.length < 4) continue;
    const canonical = [...cells[2].matchAll(NAME_RE)][0]?.[1];
    if (!canonical) continue;
    for (const m of cells[1].matchAll(/"([^"]+)"/g)) {
      const phrase = m[1].toLowerCase().trim();
      if (!out.has(phrase)) out.set(phrase, canonical);
    }
  }
  return out;
}

// Every backticked name anywhere in the router, table row or prose (`plaud-shared`,
// `browser-routing`, `vercel-prod-debug` are routed in prose). Used only for the keep-list.
function routerNames() {
  try {
    return new Set([...fs.readFileSync(ROUTER, "utf8").matchAll(NAME_RE)].map((m) => m[1]));
  } catch {
    return new Set();
  }
}

async function loadRoot(dir, source) {
  const items = [];
  for (const file of await findSkillFiles(dir, skipDir)) {
    const item = await loadSkill(file, source);
    if (item) items.push(item);
  }
  return items;
}

async function buildIndex() {
  const phrases = routerPhrases();
  const active = await loadRoot(ACTIVE, "active");
  const vault = await loadRoot(VAULT, "vault");
  const byId = new Map();
  for (const item of [...active, ...vault]) {
    if (byId.has(item.id)) continue; // active wins a name collision
    const said = phrases.get(item.name);
    if (said) item.description = `${item.description} ${said}`;
    byId.set(item.id, item);
  }
  return { byId, active, vault };
}

// ---- ledger --------------------------------------------------------------

function readLedger() {
  try {
    return JSON.parse(fs.readFileSync(LEDGER, "utf8"));
  } catch {
    return { checkouts: [] };
  }
}
function writeLedger(ledger) {
  fs.mkdirSync(path.dirname(LEDGER), { recursive: true });
  fs.writeFileSync(LEDGER, JSON.stringify(ledger, null, 2));
}
const lstat = (p) => {
  try {
    return fs.lstatSync(p);
  } catch {
    return null;
  }
};
const insideVault = (p) => {
  try {
    return fs.realpathSync(p).startsWith(fs.realpathSync(VAULT) + path.sep);
  } catch {
    return false;
  }
};

// The one place a path is ever removed from ~/.claude/skills. It must be a symlink, directly
// inside the active dir, resolving into the vault. unlink (not rm -r) is the second guard: it
// cannot remove a directory even if the first guard were wrong.
function returnLink(row) {
  const st = lstat(row.link);
  if (!st) return "gone";
  // A dangling link (vault dir removed since checkout) still counts as ours when it reads back
  // exactly as the target we recorded, and that target resolves into the vault. A string prefix
  // is not enough ("<vault>/../../x" has one), so walk up to the deepest part of the target that
  // still exists and realpath that.
  const dangling = () => {
    try {
      const target = String(row.target);
      if (fs.existsSync(row.link) || fs.readlinkSync(row.link) !== target || target.split(/[\\/]/).includes("..")) return false;
      let anchor = path.resolve(target);
      while (!fs.existsSync(anchor)) anchor = path.dirname(anchor);
      const vaultReal = fs.realpathSync(VAULT);
      const real = fs.realpathSync(anchor);
      return real === vaultReal || real.startsWith(vaultReal + path.sep);
    } catch {
      return false;
    }
  };
  const ours = st.isSymbolicLink() && path.dirname(row.link) === ACTIVE && (insideVault(row.link) || dangling());
  if (!ours) return "refused";
  fs.unlinkSync(row.link);
  return "returned";
}

function checkinRows(pick) {
  const ledger = readLedger();
  const keep = [];
  const result = { returned: [], refused: [] };
  for (const row of ledger.checkouts) {
    if (!pick(row)) {
      keep.push(row);
      continue;
    }
    const outcome = returnLink(row);
    if (outcome === "refused") {
      result.refused.push(row.name);
      keep.push(row);
    } else result.returned.push(row.name);
  }
  writeLedger({ checkouts: keep });
  return result;
}

// ---- commands ------------------------------------------------------------

async function cmdFind(args) {
  const json = args.includes("--json");
  const li = args.indexOf("--limit");
  const limit = Math.min(Math.max(Number(li >= 0 ? args[li + 1] : 5) || 5, 1), 20);
  const query = args.filter((a, i) => !a.startsWith("--") && !(li >= 0 && i === li + 1)).join(" ").toLowerCase().trim();
  if (!query) die(2, 'usage: find "<the task in plain words>" [--limit N] [--json]');
  checkinRows((row) => Date.now() - Date.parse(row.at) > STALE_HOURS * 3600e3);
  const { byId } = await buildIndex();
  const q = queryTokens(query);
  const pinned = routerExact().get(query);
  const rows = [...byId.values()]
    .map((item) => ({ item, score: scoreItem(item, q, query) }))
    .filter((r) => r.score > 0 || r.item.name === pinned)
    .sort((a, b) => (b.item.name === pinned) - (a.item.name === pinned) || b.score - a.score)
    .slice(0, limit)
    .map(({ item, score }) => ({
      name: item.name,
      source: item.source,
      score: Number(score.toFixed(2)),
      description: item.description.slice(0, 200),
      path: item.path,
      ...(item.name === pinned ? { pinned: true } : {}),
    }));
  if (rows.length === 0) die(1, `no match for "${query}" in ${byId.size} indexed skills - try other words for the task`);
  if (json) return console.log(JSON.stringify(rows, null, 2));
  for (const r of rows) console.log(`${r.score}\t${r.source}\t${r.name}\t${r.description}`);
}

async function cmdCheckout(args) {
  const name = args[0];
  if (!name) die(2, "usage: checkout <vault skill name>");
  const { active, vault } = await buildIndex();
  const item = vault.find((v) => v.name === name);
  if (!item) {
    if (active.some((a) => a.name === name)) return console.log(`${name} is already active - invoke it directly`);
    die(1, `${name} is not in the vault (${VAULT})`);
  }
  const target = path.dirname(item.path);
  const link = path.join(ACTIVE, path.basename(target));
  const st = lstat(link);
  if (st?.isSymbolicLink() && insideVault(link) && fs.realpathSync(link) === fs.realpathSync(target)) {
    return console.log(`${name} is already checked out`);
  }
  const clash = active.find((a) => a.name === name && !insideVault(a.path));
  if (st || clash) {
    die(3, `refused: a local skill already owns the name "${name}" (${clash?.path ?? link}). The local one wins; read the vault copy at ${item.path} if you need it.`);
  }
  fs.symlinkSync(target, link, "dir");
  const ledger = readLedger();
  ledger.checkouts.push({ name, link, target, at: new Date().toISOString(), session: process.env.CLAUDE_SESSION_ID ?? null });
  writeLedger(ledger);
  console.log(`checked out ${name} -> ${link}\ncheck it in when the task is done: checkin ${name}`);
}

function cmdCheckin(args) {
  let pick;
  if (args[0] === "--all") pick = () => true;
  else if (args[0] === "--stale") {
    const hours = Number(args[1] ?? STALE_HOURS);
    if (Number.isNaN(hours)) die(2, "usage: checkin --stale <hours>");
    pick = (row) => Date.now() - Date.parse(row.at) > hours * 3600e3;
  } else if (args[0]) pick = (row) => row.name === args[0];
  else die(2, "usage: checkin <name> | --all | --stale <hours>");
  const known = readLedger().checkouts.filter(pick).length;
  const { returned, refused } = checkinRows(pick);
  if (returned.length) console.log(`checked in: ${returned.join(", ")}`);
  if (refused.length) die(3, `refused: ${refused.join(", ")} - the path is not a skill-shelf symlink into the vault, so it was left alone`);
  if (!known) die(1, "nothing to check in");
}

function copyTree(src, dest, exclude, rel = "") {
  let copied = 0;
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const r = path.join(rel, entry.name);
    if (entry.name === ".git" || exclude.some((x) => r === x || r.startsWith(x + path.sep))) continue;
    const from = path.join(src, entry.name);
    const to = path.join(dest, entry.name);
    if (entry.isDirectory()) copied += copyTree(from, to, exclude, r);
    else if (entry.isFile()) {
      // symlinks are skipped on purpose: a link out of the repo must not land in the vault
      fs.mkdirSync(dest, { recursive: true });
      fs.copyFileSync(from, to);
      copied++;
    }
  }
  return copied;
}

function cmdPull(args) {
  const name = args[0];
  if (!name) die(2, "usage: pull <name in external-skills.json>");
  let reg;
  try {
    reg = JSON.parse(fs.readFileSync(REGISTRY, "utf8"));
  } catch (e) {
    die(1, `cannot read the registry at ${REGISTRY}: ${e.message}`);
  }
  const entry = (reg.skills ?? []).find((s) => s.name === name);
  if (!entry) die(1, `${name} is not in ${REGISTRY} - review it and add an entry first (see skill-watch)`);
  if (!entry.vault) die(3, `refused: ${name} is not marked "vault": true in the registry`);
  if (!entry.review || !String(entry.review).trim()) die(3, `refused: ${name} has no review text - review it before pulling`);
  if (!/^[0-9a-f]{40}$/.test(entry.pinned_sha ?? "")) die(3, `refused: ${name} needs a 40-char pinned_sha, not "${entry.pinned_sha}"`);
  if (!/^[a-z0-9][a-z0-9._-]*$/i.test(name)) die(3, `refused: "${name}" is not a safe directory name`);
  // Reviewer finding 18/09/2026: a `path` of ../.. walked the system temp dir into the vault.
  const sub = entry.path ?? ".";
  const unsafe = (p) => path.isAbsolute(p) || p.split(/[\\/]/).includes("..");
  if (unsafe(sub)) die(3, `refused: registry path "${sub}" must be relative and inside the repo (no .. segments)`);
  for (const x of entry.exclude ?? []) if (unsafe(x)) die(3, `refused: exclude entry "${x}" must be relative and inside the repo`);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "skill-shelf-pull-"));
  const git = (...a) => spawnSync("git", ["-C", tmp, ...a], { encoding: "utf8", env: { ...process.env, GIT_TERMINAL_PROMPT: "0" } });
  const dest = path.join(VAULT, name);
  const staging = `${dest}.incoming`;
  const bail = (code, msg) => {
    fs.rmSync(tmp, { recursive: true, force: true });
    fs.rmSync(staging, { recursive: true, force: true });
    die(code, msg);
  };
  git("init", "-q");
  const fetched = git("fetch", "-q", "--depth", "1", entry.repo, entry.pinned_sha);
  if (fetched.status !== 0) bail(1, `fetch failed for ${entry.repo}@${entry.pinned_sha.slice(0, 8)}: ${fetched.stderr.trim()}`);
  git("checkout", "-q", "FETCH_HEAD");
  const head = git("rev-parse", "HEAD").stdout.trim();
  if (head !== entry.pinned_sha) bail(3, `refused: fetched ${head}, registry pins ${entry.pinned_sha}`);
  // Second guard, after the fetch: the resolved source must sit inside the fetched tree.
  let src;
  try {
    src = fs.realpathSync(path.join(tmp, sub));
  } catch {
    bail(1, `registry path "${sub}" does not exist in ${entry.repo}@${head.slice(0, 8)}`);
  }
  const root = fs.realpathSync(tmp);
  if (src !== root && !src.startsWith(root + path.sep)) bail(3, `refused: registry path "${sub}" resolves outside the fetched repo`);
  fs.rmSync(staging, { recursive: true, force: true });
  const copied = copyTree(src, staging, entry.exclude ?? []);
  if (!copied) bail(1, `nothing to copy from ${sub}`);
  fs.rmSync(dest, { recursive: true, force: true });
  fs.renameSync(staging, dest);
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`pulled ${name}@${head.slice(0, 8)} into ${dest} (${copied} files). Nothing was added to the skill listing.`);
}

function cmdOverrides(args) {
  const write = args.includes("--write");
  const ki = args.indexOf("--keep");
  // Gates the model must be able to reach on its own that the router does not name.
  const GATES = ["merge-gate", "task-completion-gate", "dead-checks", "supabase-write-gate", "claim-verifier", "adversarial-review", "spec-development"];
  const keep = new Set([...routerNames(), ...GATES, ...(ki >= 0 ? args[ki + 1].split(",") : [])]);
  const settings = JSON.parse(fs.readFileSync(SETTINGS, "utf8"));
  const existing = settings.skillOverrides ?? {};
  const plan = { active: 0, kept_full: [], name_only: [], already_hidden: [], chars_saved: 0 };
  for (const entry of fs.readdirSync(ACTIVE, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue; // checkouts are symlinks: temporary, never overridden
    let raw;
    try {
      raw = fs.readFileSync(path.join(ACTIVE, entry.name, "SKILL.md"), "utf8");
    } catch {
      continue;
    }
    plan.active++;
    const fm = parseFrontmatter(raw);
    const name = fm.name || entry.name;
    const fmEnd = raw.startsWith("---") ? raw.indexOf("\n---", 3) : -1;
    if (fmEnd > 0 && /^disable-model-invocation:\s*true/m.test(raw.slice(0, fmEnd))) plan.already_hidden.push(name);
    else if (keep.has(name) || existing[name]) plan.kept_full.push(name);
    else {
      plan.name_only.push(name);
      plan.chars_saved += (fm.description ?? "").length;
    }
  }
  plan.tokens_saved_estimate = Math.round(plan.chars_saved / 4);
  if (write) {
    const backup = `${SETTINGS}.bak-skill-shelf-${new Date().toISOString().replace(/[:.]/g, "-")}`;
    fs.copyFileSync(SETTINGS, backup);
    settings.skillOverrides = { ...existing, ...Object.fromEntries(plan.name_only.map((n) => [n, "name-only"])) };
    fs.writeFileSync(SETTINGS, JSON.stringify(settings, null, 2) + "\n");
    plan.backup = backup;
  }
  plan.wrote = write;
  if (args.includes("--json")) return console.log(JSON.stringify(plan, null, 2));
  console.log(
    `${plan.active} active skills: ${plan.kept_full.length} keep a full listing, ${plan.name_only.length} become name-only, ` +
      `${plan.already_hidden.length} already hidden. About ${plan.tokens_saved_estimate} listing tokens saved.` +
      (write ? `\nwrote ${SETTINGS} (backup: ${plan.backup})` : "\ndry run - nothing written. Add --write to apply."),
  );
}

function cmdStatus(args) {
  const rows = readLedger().checkouts.map((row) => {
    const st = lstat(row.link);
    return { ...row, ok: Boolean(st?.isSymbolicLink() && insideVault(row.link)) };
  });
  const tracked = new Set(rows.map((r) => r.link));
  const strays = (fs.existsSync(ACTIVE) ? fs.readdirSync(ACTIVE) : [])
    .map((n) => path.join(ACTIVE, n))
    .filter((p) => lstat(p)?.isSymbolicLink() && insideVault(p) && !tracked.has(p));
  console.log(JSON.stringify({ vault: VAULT, checkouts: rows, untracked_vault_links: strays }, null, 2));
  if (args.includes("--check") && (rows.some((r) => !r.ok) || strays.length)) process.exit(3);
}

const [cmd, ...rest] = process.argv.slice(2);
const commands = { find: cmdFind, checkout: cmdCheckout, checkin: cmdCheckin, pull: cmdPull, overrides: cmdOverrides, status: cmdStatus };
if (!commands[cmd]) die(2, `usage: skill_shelf.mjs <${Object.keys(commands).join("|")}> ...`);
await commands[cmd](rest);
