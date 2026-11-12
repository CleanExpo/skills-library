# Structural test template: only the owner modules read the rows

Copy one of these once the touch map has routed every reader through an owner function. It fails
the day a new module reads the data directly, so "another reader" shows up as a red test, not as
a review round. Source: RestoreAssist `lib/compliance/__tests__/make-safe-readers.ra8327.test.ts`
on branch `fix/ra-8327-fire-make-safe` (RA-8327, 12/11/2026), the test that ended five rounds.

Three parts are required; leave one out and the test can pass while proving nothing:

1. **OWNERS**: the allow-list of files that may read the rows, each exception with a reason
   (RA-8327 kept the SWMS generator because it only adds hazards).
2. **Planted-text check**: the read pattern matches planted reads (a model query, a relation
   select or include) and does NOT match a write, so the pattern is proven able to fire.
3. **Positive control**: the scan finds at least one owner. A scan that reaches no files returns
   an empty list and passes; this line makes that impossible.

Then plant a real reader in a scratch copy, run the test, watch it fail, and restore the file.

## TypeScript (vitest)

```ts
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const ROOT = process.cwd();
// EDIT: every file allowed to read the rows. Each exception gets a reason.
const OWNERS = new Set([
  "lib/<area>/<data>-list.ts",
  "lib/<area>/<data>-gate.ts",
]);
// EDIT: every way this codebase reads the rows (model query, relation select/include).
const READ = [
  /\b<model>\s*\.\s*(findMany|findFirst|findFirstOrThrow|findUnique|findUniqueOrThrow|count|aggregate|groupBy)\b/,
  /\b<relation>\s*:\s*(\{|true)/,
];

function sourceFiles(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === "node_modules" || name === "__tests__" || name.startsWith(".")) continue;
    const full = join(dir, name);
    if (statSync(full).isDirectory()) sourceFiles(full, out);
    else if (/\.(ts|tsx)$/.test(name) && !/\.(test|spec)\.tsx?$/.test(name)) out.push(full);
  }
  return out;
}

describe("only the owner modules read <data> rows", () => {
  it("the read pattern recognises planted reads and ignores a write", () => {
    const planted = [
      "await prisma.<model>.findMany({ where })",
      "await db.<model>\n  .count()",
      "select: { <relation>: { select: { id: true } } }",
      "include: { <relation>: true }",
    ];
    for (const text of planted) expect(READ.some((re) => re.test(text))).toBe(true);
    expect(READ.some((re) => re.test("tx.<model>.upsert({})"))).toBe(false);
  });

  it("no other module reads them", () => {
    const readers = ["app", "lib", "components"] // EDIT: every source root
      .flatMap((d) => sourceFiles(join(ROOT, d)))
      .filter((f) => READ.some((re) => re.test(readFileSync(f, "utf8"))))
      .map((f) => relative(ROOT, f).split("\\").join("/"));
    expect(readers).toContain("lib/<area>/<data>-list.ts"); // positive control
    expect(readers.filter((f) => !OWNERS.has(f))).toEqual([]);
  });
});
```

## Python (unittest)

```python
import re, subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # EDIT: repo root
OWNERS = {"app/<area>/<data>_store.py"}               # EDIT: allowed readers, with reasons
READ = [re.compile(r"\bfrom\s+<table>\b", re.I),      # EDIT: every read form
        re.compile(r"\.table\(\s*['\"]<table>['\"]\s*\)\.select\b")]


def tracked_sources():
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "*.py"],
                         capture_output=True, text=True, check=True).stdout.split()
    return [p for p in out if "/tests/" not in p and not p.startswith("tests/")]

class OnlyOwnersRead(unittest.TestCase):
    def test_pattern_fires_on_planted_reads(self):
        for text in ("SELECT id FROM <table>", "db.table('<table>').select('*')"):
            self.assertTrue(any(r.search(text) for r in READ), text)
        self.assertFalse(any(r.search("db.table('<table>').insert({})") for r in READ))

    def test_no_other_module_reads(self):
        readers = {p for p in tracked_sources()
                   if any(r.search((ROOT / p).read_text(errors="replace")) for r in READ)}
        self.assertIn("app/<area>/<data>_store.py", readers)   # positive control
        self.assertEqual(sorted(readers - OWNERS), [])
```
