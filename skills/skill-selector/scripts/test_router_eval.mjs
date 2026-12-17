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
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_SKILLS = path.resolve(HERE, "../..");
const SHELF = path.join(HERE, "skill_shelf.mjs");
const FAMILIES = path.join(HERE, "skill_families.mjs");

function homeOver(skillsDir) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "router-eval-"));
  fs.mkdirSync(path.join(home, ".claude"), { recursive: true });
  fs.symlinkSync(skillsDir, path.join(home, ".claude/skills"));
  fs.mkdirSync(path.join(home, ".claude/skill-vault"));
  // The synced shelf (18/12/2026 top-50 cull): shelved skills stay findable, so paraphrases
  // for them still land, as `shelf` results.
  const shelf = path.resolve(skillsDir, "../skills-shelf");
  if (fs.existsSync(shelf)) fs.symlinkSync(shelf, path.join(home, ".claude/skills-shelf"));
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

// Markdown table cells; `\|` inside a cell is a literal pipe, not a column break. The
// impeccable row ("audit\|critique\|polish\|craft") is the one that a naive split loses.
const splitCells = (line) => line.replace(/\\\|/g, "\u0000").split("|").map((c) => c.replace(/\u0000/g, "|").trim());

// The ONE reading of the router table: the header is the first "| Intent" line only, the
// delimiter only straight after it, and every later line up to the first blank line is a body
// row, even one that starts like the header or the delimiter (round-7/9 reviewer findings).
function tableBody(skillsDir) {
  const lines = fs.readFileSync(path.join(skillsDir, "index.md"), "utf8").split("\n");
  const start = lines.findIndex((l) => l.startsWith("| Intent"));
  if (start < 0) return [];
  const delim = /^\|(\s*:?-+:?\s*\|)+$/.test((lines[start + 1] ?? "").trim());
  const rest = lines.slice(start + (delim ? 2 : 1));
  const end = rest.findIndex((l) => !l.trim());
  return end < 0 ? rest : rest.slice(0, end);
}

// A row can route several intents, paired by position: `"a" · "b"` | `x` · `y` (the same
// rule skill_shelf.mjs applies). Unequal group counts leave the row as one group.
function groups(cells) {
  const phrases = cells[1].split(" · ");
  const names = cells[2].split(" · ");
  return phrases.length === names.length && names.length > 1 ? phrases.map((p, i) => [p, names[i]]) : [[cells[1], cells[2]]];
}

// Router entries: per group, the first backticked name (canonical) and the first quoted
// phrase that is not a slash command (may be absent for a group listing only a slash command).
function routerRows(skillsDir) {
  const rows = [];
  for (const line of tableBody(skillsDir)) {
    const cells = splitCells(line);
    if (cells.length < 4) continue;
    for (const [phraseCell, nameCell] of groups(cells)) {
      const name = nameCell.match(/`([a-z0-9][a-z0-9:_-]*)`/)?.[1];
      const phrase = [...phraseCell.matchAll(/"([^"]+)"/g)].map((m) => m[1]).find((p) => !p.startsWith("/"));
      if (name) rows.push({ phrase, name });
    }
  }
  return rows;
}

// Every table body row's groups, counted by a second, independent reading of the table that
// does not depend on backticks: what routerRows must account for, one for one. A parser
// that silently drops a row (an escaped pipe, a new markup, a name without backticks) fails
// here (round-5 reviewer finding, 29/09/2026).
const physicalRows = (skillsDir) =>
  tableBody(skillsDir).filter((l) => /^\| /.test(l))
    .map((l) => l.split("\\|").join("").split("|"))
    .map((c) => (c[1].split(" · ").length === c[2].split(" · ").length ? c[2].split(" · ").length : 1))
    .reduce((a, b) => a + b, 0);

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
  // 18/12/2026: the cron paraphrase left with curator-scheduled-tasks (shelved in the top-50 cut).
  ["research the competitive landscape for this market", ["nexus-research"]],
  // Shelf control (18/12/2026): a shelved skill must stay findable. Fails if `find` stops
  // reading ~/.claude/skills-shelf (watched red against the pre-shelf skill_shelf.mjs).
  ["build a programmatic SEO page set from a data source", ["seo-programmatic"]],
  ["use both machines for this build", ["fleet-compute"]],
  ["will this check fire when the defect is present", ["control-design"]],
  // Added 18/10/2026 with the /spm skill loadout: the learn lane and the writing gate.
  ["teach me a new topic over several sessions with lessons and quizzes", ["teach"]],
  ["make this lesson not sound like AI wrote it", ["unslop"]],
];

test("H1 router eval: every index.md row is findable by its own phrase, and paraphrases land", () => {
  const home = homeOver(REPO_SKILLS);
  const rows = routerRows(REPO_SKILLS);
  // Every physical row must parse to a canonical name: a dropped row is a skill that
  // silently left the cap, the pin and this eval (round-2 reviewer finding, 18/09/2026).
  assert.equal(rows.length, physicalRows(REPO_SKILLS), "every backticked table row must parse to a canonical name");
  // Every line of the table block (header to first blank line) must be a canonical row;
  // a row Markdown would render without outer pipes is invisible to every reader here
  // (round-6 reviewer finding, 29/09/2026).
  const block = fs.readFileSync(path.join(REPO_SKILLS, "index.md"), "utf8").split("\n");
  const start = block.findIndex((l) => l.startsWith("| Intent"));
  const end = block.findIndex((l, i) => i > start && !l.trim());
  // Only the exact delimiter straight after the header is exempt; a data row that merely
  // starts "|---" is checked like any other (round-7 reviewer finding, 29/09/2026).
  assert.match(block[start + 1] ?? "", /^\|(\s*:?-+:?\s*\|)+$/, "the line after the header must be the table delimiter");
  const odd = block.slice(start + 2, end < 0 ? undefined : end).filter((l) => !(l.startsWith("| ") && l.trimEnd().endsWith("|")));
  assert.deepEqual(odd, [], "router table lines must all be `| intent | skill |` rows");
  assert.ok(rows.some((r) => r.name === "pr-release-gate"), "the escaped-pipe row (pr-release-gate) must parse");
  assert.ok(rows.some((r) => r.name === "geo-optimization"), "a non-first group (geo-optimization) must parse");
  // Every name any group routes to must exist, phrased or slash-only, first or not
  // (round-2 reviewer finding, 29/09/2026: `x` · `ghost` passed both guards).
  const skillCells = tableBody(REPO_SKILLS).map(splitCells).filter((c) => c.length >= 4);
  const routed = skillCells.flatMap((c) => [...c[2].matchAll(/`([a-z0-9][a-z0-9:_-]*)`/g)].map((m) => m[1]));
  const absent = routed.filter((n) => !fs.existsSync(path.join(REPO_SKILLS, n, "SKILL.md")));
  assert.deepEqual(absent, [], `index.md routes to skills that are not in this checkout: ${absent.join(", ")}`);
  const phrased = rows.filter((r) => r.phrase);
  // Floor, not target: 59 on 29/09/2026 after index.md was cut to 60 lines; 40 on 18/12/2026
  // after the router was cut to the top 50 skills. It proves the parser still reads the
  // table; the one-for-one count above is the exact check.
  assert.ok(phrased.length >= 35, `expected 35+ router entries with a spoken phrase, got ${phrased.length}`);
  // Positive control: the parser and the tool must be able to return a hit at all.
  const control = find(home, phrased[0].phrase);
  assert.ok(control.length > 0, `positive control returned nothing for "${phrased[0].phrase}"`);
  const misses = [];
  for (const r of phrased) {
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
  // One-word phrases that sub-skills outranked on 18/09/2026, the ceo-board phrase, and
  // "GEO", which sits in the second group of the seo row and must pin that group's name.
  for (const [q, want] of [["SEO", "seo"], ["campaign", "marketing-orchestrator"], ["help me decide", "ceo-board"], ["GEO", "geo-optimization"],
    // 18/12/2026: SwiftUI and teach left the router in the top-50 cut; these pin routed rows.
    ["prove it", "proving-ground"], ["/unslop", "unslop"]]) {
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

test("H3 a multi-skill row whose groups do not pair pins nothing", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "router-unequal-"));
  const skills = path.join(home, ".claude/skills");
  for (const n of ["alpha", "beta", "gamma"]) {
    fs.mkdirSync(path.join(skills, n), { recursive: true });
    fs.writeFileSync(path.join(skills, n, "SKILL.md"), `---\nname: ${n}\ndescription: ${n} handles zebra work.\n---\n# ${n}\n`);
  }
  fs.writeFileSync(path.join(skills, "index.md"), '| Intent | Skill |\n|---|---|\n| "zebra" · "yak" | `alpha` · `beta` · `gamma` |\n| "quail" | `gamma` |\n');
  fs.mkdirSync(path.join(home, ".claude/skill-vault"));
  const unequal = findRows(home, "zebra");
  assert.ok(unequal.length > 0, "positive control: the fixture must be searchable");
  assert.ok(unequal.every((r) => !r.pinned), `unequal row must pin nothing, got ${JSON.stringify(unequal.map((r) => [r.name, r.pinned]))}`);
  const single = findRows(home, "quail");
  assert.equal(single[0]?.name, "gamma");
  assert.equal(single[0]?.pinned, true, "a one-skill row still pins");
});

test("H4 a row after the router table's first blank line routes nothing", () => {
  // The guards read the table up to its first blank line; the runtime must read no further
  // (round-10 reviewer finding, 29/09/2026: a second table pinned an unguarded skill).
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "router-second-table-"));
  const skills = path.join(home, ".claude/skills");
  for (const n of ["alpha", "beta"]) {
    fs.mkdirSync(path.join(skills, n), { recursive: true });
    fs.writeFileSync(path.join(skills, n, "SKILL.md"), `---\nname: ${n}\ndescription: ${n} handles zebra work.\n---\n# ${n}\n`);
  }
  fs.writeFileSync(path.join(skills, "index.md"), '| Intent | Skill |\n|---|---|\n| "quail" | `alpha` |\n\n| Intent | Skill |\n|---|---|\n| "ghost-after-table" | `beta` |\n');
  fs.mkdirSync(path.join(home, ".claude/skill-vault"));
  assert.equal(findRows(home, "quail")[0]?.pinned, true, "positive control: a first-table row pins");
  const ghost = findRows(home, "ghost-after-table");
  assert.ok(ghost.every((r) => !r.pinned), `second-table row must pin nothing, got ${JSON.stringify(ghost.map((r) => [r.name, r.pinned]))}`);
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
