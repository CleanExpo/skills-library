// Search guard for the library: every router row must be findable by the phrase it lists,
// task-phrased paraphrases must land, an exact router phrase pins its entry point, and the
// family report names heads. The index is THIS checkout's skills/ tree via a fixture HOME,
// so the test reads what the commit contains, never the live ~/.claude.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const HERE = path.dirname(new URL(import.meta.url).pathname);
const REPO_SKILLS = path.resolve(HERE, "../..");
const SHELF = path.join(HERE, "skill_shelf.mjs");
const FAMILIES = path.join(HERE, "skill_families.mjs");

function homeOver(skillsDir) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "router-eval-"));
  fs.mkdirSync(path.join(home, ".claude"), { recursive: true });
  fs.symlinkSync(skillsDir, path.join(home, ".claude/skills"));
  fs.mkdirSync(path.join(home, ".claude/skill-vault"));
  return home;
}

function findRows(home, query, limit = 5) {
  const out = spawnSync("node", [SHELF, "find", query, "--limit", String(limit), "--json"], {
    encoding: "utf8",
    env: { ...process.env, HOME: home },
  });
  if (out.status !== 0) return [];
  return JSON.parse(out.stdout);
}
const find = (home, query, limit) => findRows(home, query, limit).map((r) => r.name);

// Router rows: first quoted phrase that is not a slash command, and the first backticked name.
function routerRows(skillsDir) {
  const rows = [];
  for (const line of fs.readFileSync(path.join(skillsDir, "index.md"), "utf8").split("\n")) {
    const cells = line.split("|").map((c) => c.trim());
    if (cells.length < 4 || cells[1].startsWith("Intent") || cells[1].startsWith("---")) continue;
    const name = cells[2].match(/`([a-z0-9][a-z0-9:_-]*)`/)?.[1];
    const phrase = [...cells[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]).find((p) => !p.startsWith("/"));
    if (name && phrase) rows.push({ phrase, name });
  }
  return rows;
}

// Task-phrased, not router phrases. Each one landed in the top 5 on 18/09/2026; this is a
// regression floor, not a claim that search is perfect.
const PARAPHRASES = [
  ["is this ready to go live", ["readiness-architect"]],
  ["open a pull request for this branch", ["pr-release-gate"]],
  ["summarise this link for me", ["nexus-extract"]],
  ["help me decide whether we should do this", ["ceo-board"]],
  ["make me a marketing video", ["video-director", "brand-video"]],
  ["bill the client their deposit", ["stripe-milestone-invoice"]],
  ["which skills do I need for this task", ["skill-selector"]],
  ["hand off before I stop for the day", ["session-handoff"]],
  ["write the landing page copy", ["nexus-copywriter"]],
  ["set up a cron job for claude", ["curator-scheduled-tasks"]],
  ["use both machines for this build", ["fleet-compute"]],
  ["will this check fire when the defect is present", ["control-design"]],
];

test("H1 router eval: every index.md row is findable by its own phrase, and paraphrases land", () => {
  const home = homeOver(REPO_SKILLS);
  const rows = routerRows(REPO_SKILLS);
  assert.ok(rows.length >= 60, `expected the router to have 60+ rows, parsed ${rows.length}`);
  // Positive control: the parser and the tool must be able to return a hit at all.
  const control = find(home, rows[0].phrase);
  assert.ok(control.length > 0, `positive control returned nothing for "${rows[0].phrase}"`);
  const misses = [];
  for (const r of rows) {
    const got = find(home, r.phrase);
    if (!got.includes(r.name)) misses.push(`${r.name} <- "${r.phrase}" got [${got.join(", ")}]`);
  }
  assert.deepEqual(misses, [], `router rows not findable by their own phrase:\n  ${misses.join("\n  ")}`);
  const paraMisses = [];
  for (const [q, want] of PARAPHRASES) {
    const got = find(home, q);
    if (!want.some((w) => got.includes(w))) paraMisses.push(`${want.join("|")} <- "${q}" got [${got.join(", ")}]`);
  }
  assert.deepEqual(paraMisses, [], `paraphrases regressed:\n  ${paraMisses.join("\n  ")}`);
});

test("H2 entry-point pin: a query equal to a router phrase returns its entry point first", () => {
  const home = homeOver(REPO_SKILLS);
  // The three one-word phrases that sub-skills outranked on 18/09/2026.
  for (const [q, want] of [["SEO", "seo"], ["campaign", "marketing-orchestrator"], ["decision", "ceo-board"]]) {
    const rows = findRows(home, q);
    assert.equal(rows[0]?.name, want, `"${q}" should pin ${want} first, got [${rows.map((r) => r.name).join(", ")}]`);
    assert.equal(rows[0].pinned, true, `"${q}": the first row must be marked pinned`);
    assert.ok(rows.slice(1).every((r) => !r.pinned), "only one row may be pinned");
  }
  // A query that is not a router phrase is ranked on score alone and nothing is marked
  // pinned, which proves the pin is exact-match only.
  const free = findRows(home, "seo rankings for the client");
  assert.ok(free.length > 0 && free.every((r) => !r.pinned), `non-phrase query must pin nothing, got ${JSON.stringify(free.map((r) => [r.name, r.pinned]))}`);
});

test("H5 families: a family with a router head names it, one without is NO-HEAD", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "families-"));
  const skills = path.join(home, ".claude/skills");
  const mk = (name) => {
    fs.mkdirSync(path.join(skills, name), { recursive: true });
    fs.writeFileSync(path.join(skills, name, "SKILL.md"), `---\nname: ${name}\ndescription: ${name} does things.\n---\n# ${name}\n`);
  };
  for (const n of ["seo", "seo-plan", "seo-quick", "foo-a", "foo-b", "foo-c", "lone", "lone-b"]) mk(n);
  fs.writeFileSync(path.join(skills, "index.md"), '| Intent | Skill |\n|---|---|\n| "SEO" / "rank check" | `seo` |\n');
  fs.mkdirSync(path.join(home, ".claude/skill-vault"));
  const out = spawnSync("node", [FAMILIES, "--json"], { encoding: "utf8", env: { ...process.env, HOME: home } });
  assert.equal(out.status, 0, out.stderr);
  const fams = JSON.parse(out.stdout);
  const seo = fams.find((f) => f.stem === "seo");
  const foo = fams.find((f) => f.stem === "foo");
  assert.ok(seo && foo, `expected seo and foo families, got ${fams.map((f) => f.stem).join(", ")}`);
  assert.deepEqual(seo.heads, ["seo"]);
  assert.equal(seo.members.length, 3);
  assert.deepEqual(foo.heads, []);
  assert.ok(!fams.some((f) => f.stem === "lone"), "a two-member stem is not a family");
  // Read-only: nothing in the fixture changed.
  assert.deepEqual(fs.readdirSync(skills).sort(), ["foo-a", "foo-b", "foo-c", "index.md", "lone", "lone-b", "seo", "seo-plan", "seo-quick"]);
});
