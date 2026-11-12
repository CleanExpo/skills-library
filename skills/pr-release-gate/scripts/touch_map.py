#!/usr/bin/env python3
"""Touch map: the readers-and-writers rows of a FAILURE-PATH INVENTORY.

Usage:
    touch_map.py [--repo PATH] [--out FILE] [--ignore-case] SYMBOL [SYMBOL ...]
    touch_map.py --self-test

Prints a `FAILURE-PATH INVENTORY` section in the shape the review brief needs: the Exits
and Races lines left for the builder to fill in, then one table row for every tracked line
in the repo that names one of the given symbols. Each row gives the file, line, symbol, a
read/write guess and the kind of file, and leaves the Decision column EMPTY. The builder
fills that column with convert (name the test) / leave (give the reason) / not-a-reader.

Content comes from git's object store, never the working tree: the git index lists every
tracked entry with its mode and blob id, and `git cat-file --batch` returns each blob. No
file on disk is opened, so no symlink, symlinked folder or untracked file can bring
content from outside the repo into the map. Stage edits (`git add`) before mapping them.
Every tracked entry is either scanned or listed under the table with its reason.

The read/write guess is a heuristic for sorting, never a verdict. Exit codes: 0 map
written with at least one row, 2 no row found (an empty map is not evidence that nothing
reads the data: check the symbol spelling and its other names), 1 usage or git error.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_BYTES = 2_000_000
REGULAR_MODES = {"100644", "100755"}
MODE_REASON = {"120000": "symlink, not followed", "160000": "submodule"}

WRITE = re.compile(
    r"\.\s*(create|createMany|update|updateMany|upsert|delete|deleteMany|insert|"
    r"save|remove|destroy|set|push|put|patch|write|executeRaw)\s*\("
    r"|\b(INSERT\s+INTO|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE|CREATE\s+TABLE|TRUNCATE)\b"
    r"|\bUPDATE\s+\S+\s+SET\b",
    re.IGNORECASE,
)
READ = re.compile(
    r"\.\s*(find\w*|get\w*|count|aggregate|groupBy|select|filter|map|some|every|"
    r"includes|has|read\w*|load\w*|fetch\w*|query\w*)\s*\("
    r"|\b(SELECT|FROM|JOIN|WHERE|include|select)\b",
    re.IGNORECASE,
)
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)(/|$)|[._-](test|spec)\.\w+$|(^|/)test_\w+\.py$")
PROMPT_EXT = {".md", ".mdx", ".txt", ".prompt", ".jinja", ".j2", ".hbs"}
SQL_EXT = {".sql", ".prisma"}
CONFIG_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".env"}


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], input=data,
                          capture_output=True, check=True).stdout


def tracked_entries(repo: Path) -> list[tuple[str, str, str]]:
    """(mode, blob id, path) for every entry in the git index, each path once."""
    seen: dict[str, tuple[str, str]] = {}
    for record in filter(None, git(repo, "ls-files", "-s", "-z").decode("utf-8", "surrogateescape").split("\0")):
        meta, _, path = record.partition("\t")
        mode, oid = meta.split(" ")[:2]
        seen.setdefault(path, (mode, oid))
    return [(mode, oid, path) for path, (mode, oid) in seen.items()]


def cat_blobs(repo: Path, oids: list[str]) -> dict[str, bytes]:
    """Blob content by id, from one `git cat-file --batch` call."""
    if not oids:
        return {}
    out = git(repo, "cat-file", "--batch", data=("\n".join(oids) + "\n").encode())
    blobs: dict[str, bytes] = {}
    pos = 0
    while pos < len(out):
        end = out.index(b"\n", pos)
        oid, _kind, size = out[pos:end].decode().split(" ")
        start = end + 1
        blobs[oid] = out[start:start + int(size)]
        pos = start + int(size) + 1
    return blobs


def load_tracked(repo: Path) -> tuple[list[tuple[str, bytes]], list[tuple[str, str]]]:
    """The ONE owner of what the map reads. Returns ([(path, content)], [(path, reason)]).
    Only regular-file blobs from the object store are read; every other entry is skipped
    with a reason, so nothing is dropped in silence and the working tree is never opened."""
    regular, skipped = [], []
    for mode, oid, path in tracked_entries(repo):
        if mode in REGULAR_MODES:
            regular.append((oid, path))
        else:
            skipped.append((path, MODE_REASON.get(mode, f"git mode {mode}")))
    sizes = {}
    if regular:
        check = git(repo, "cat-file", "--batch-check",
                    data=("\n".join(oid for oid, _ in regular) + "\n").encode()).decode()
        sizes = {line.split(" ")[0]: int(line.split(" ")[2]) for line in check.splitlines()}
    small = [(oid, path) for oid, path in regular if sizes[oid] <= MAX_BYTES]
    skipped += [(path, f"over {MAX_BYTES} bytes") for oid, path in regular if sizes[oid] > MAX_BYTES]
    blobs = cat_blobs(repo, sorted({oid for oid, _ in small}))
    files = []
    for oid, path in small:
        data = blobs[oid]
        if b"\0" in data[:8192]:
            skipped.append((path, "binary"))
        else:
            files.append((path, data))
    return files, skipped


def kind_of(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if TEST_PATH.search(path):
        return "test"
    if suffix in SQL_EXT:
        return "schema/sql"
    if suffix in PROMPT_EXT:
        return "prompt/doc"
    if suffix in CONFIG_EXT:
        return "config"
    return "code"


def access_of(line: str, symbol_at: int) -> str:
    """Guess from the text after the symbol first, then the whole line."""
    tail = line[symbol_at:]
    for text in (tail, line):
        if WRITE.search(text):
            return "write?"
        if READ.search(text):
            return "read?"
    return "ref"


def scan(repo: Path, symbols: list[str], ignore_case: bool) -> tuple[list[dict], list[tuple[str, str]]]:
    """Return (rows, skipped). Every tracked entry is either scanned or in skipped."""
    flags = re.IGNORECASE if ignore_case else 0
    patterns = [(s, re.compile(r"(?<![\w$])" + re.escape(s) + r"(?![\w$])", flags)) for s in symbols]
    rows: list[dict] = []
    files, skipped = load_tracked(repo)
    for rel, data in files:
        text = data.decode("utf-8", "replace")
        for number, line in enumerate(text.splitlines(), 1):
            for symbol, pattern in patterns:
                match = pattern.search(line)
                if match:
                    rows.append({
                        "file": rel, "line": number, "symbol": symbol,
                        "access": access_of(line, match.start()),
                        "kind": kind_of(rel), "text": line.strip(),
                    })
    return rows, skipped


def cell(text: str, limit: int = 100) -> str:
    text = text.replace("|", "\\|").replace("`", "'")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def render(rows: list[dict], skipped: list[tuple[str, str]], symbols: list[str], repo: Path) -> str:
    head = [
        "FAILURE-PATH INVENTORY",
        "- Exits: {every way the changed code can stop or return, each with its test}",
        "- Races: {every async or timing race, each with its test}",
        f"- Readers and writers: {len(rows)} rows in {len({r['file'] for r in rows})} files from "
        f"`touch_map.py` ({', '.join(symbols)}; tracked files of `{repo}`). Decide every row: "
        "convert (name its test) / leave (give the reason) / not-a-reader.",
        "",
        "| # | File | Line | Symbol | Access (guess) | Kind | Text | Decision | Reason / test |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    body = [
        f"| {i} | `{r['file']}` | {r['line']} | `{r['symbol']}` | {r['access']} | "
        f"{r['kind']} | {cell(r['text'])} |  |  |"
        for i, r in enumerate(rows, 1)
    ]
    binary = sum(1 for _, why in skipped if why == "binary")
    named = [f"- Not scanned ({why}; check by hand): `{p}`" for p, why in skipped if why != "binary"]
    if binary:
        named.append(f"- Not scanned: {binary} binary files")
    return "\n".join(head + body + ([""] + named if named else [])) + "\n"


# ---------------------------------------------------------------- self-test

PLANTED = {
    "lib/gate.ts": "const rows = await db.makeSafeAction.findMany({ where });\n",
    "lib/seed.ts": "await tx.makeSafeAction.upsert({ where, create, update });\n",
    "lib/guard.ts": "select: { makeSafeActions: true }\nconst makeSafeActionsCount = 1;\n",
    "db/schema.sql": "INSERT INTO make_safe_actions (id) VALUES (1);\n",
    "prompts/report.md": "List each make_safe_actions row the job still has open.\n",
    "lib/__tests__/gate.test.ts": "expect(makeSafeAction).toBeDefined();\n",
    "config/jobs.json": '{"table": "make_safe_actions"}\n',
    "pkg/reader.ts": "export const read = () => makeSafeAction.count();\n",
    "lib/unrelated.ts": "const notMakeSafeActionX = 1;\n",
}
BIG = "prompts/huge.md"
LINK_OUT = "lib/outside-link.ts"
LINK_BROKEN = "lib/broken-link.ts"
GITLINK = "vendor/sub"
UNTRACKED = {"scratch/notes.ts": "makeSafeAction.findMany()\n"}
EXPECT = {
    ("lib/gate.ts", 1, "makeSafeAction", "read?", "code"),
    ("lib/seed.ts", 1, "makeSafeAction", "write?", "code"),
    ("lib/guard.ts", 1, "makeSafeActions", "read?", "code"),
    ("db/schema.sql", 1, "make_safe_actions", "write?", "schema/sql"),
    ("prompts/report.md", 1, "make_safe_actions", "ref", "prompt/doc"),
    ("lib/__tests__/gate.test.ts", 1, "makeSafeAction", "ref", "test"),
    ("config/jobs.json", 1, "make_safe_actions", "ref", "config"),
    ("pkg/reader.ts", 1, "makeSafeAction", "read?", "code"),
}
EXPECT_SKIPPED = {
    (BIG, f"over {MAX_BYTES} bytes"),
    (LINK_OUT, "symlink, not followed"),
    (LINK_BROKEN, "symlink, not followed"),
    (GITLINK, "submodule"),
    ("lib/blob.bin", "binary"),
}


def plant(root: Path) -> Path:
    """Build the planted repo under root/repo. After staging, the working tree is made to
    lie: pkg/ becomes a symlink to an outside folder, so only a map read from the object
    store reports the staged content."""
    repo, outside = root / "repo", root / "outside"
    for rel, body in {**PLANTED, **UNTRACKED}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body)
    (repo / "lib" / "blob.bin").write_bytes(b"\0makeSafeAction\0")
    (repo / BIG).write_text("makeSafeAction.findMany()\n" + "x" * MAX_BYTES)
    outside.mkdir()
    for name in ("secret.ts", "reader.ts"):
        (outside / name).write_text("makeSafeAction.findMany() // OUTSIDE\n")
    (repo / LINK_OUT).symlink_to(outside / "secret.ts")
    (repo / LINK_BROKEN).symlink_to("nowhere.ts")
    git(repo, "init", "-q")
    git(repo, "add", *PLANTED, "lib/blob.bin", BIG, LINK_OUT, LINK_BROKEN)
    gitlink_oid = git(repo, "hash-object", "--stdin", data=b"gitlink").decode().strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{gitlink_oid},{GITLINK}")
    shutil.rmtree(repo / "pkg")
    (repo / "pkg").symlink_to(outside, target_is_directory=True)
    return repo


def self_test() -> int:
    """Plant readers, writers, a prompt, a config, a test, a near-miss name, a binary file,
    an oversized file, a symlink to an outside file, a broken symlink, a submodule entry,
    a tracked file under a folder later swapped for a symlink, and an untracked file. The
    map must hold exactly the expected rows and list exactly the expected skips, and no
    outside content may appear."""
    symbols = ["makeSafeAction", "makeSafeActions", "make_safe_actions"]
    with tempfile.TemporaryDirectory() as tmp:
        repo = plant(Path(tmp))
        rows, skipped = scan(repo, symbols, ignore_case=False)
        got = {(r["file"], r["line"], r["symbol"], r["access"], r["kind"]) for r in rows}
        text = render(rows, skipped, symbols, repo)
    problems = [f"missing row {row}" for row in sorted(EXPECT - got)]
    problems += [f"unexpected row {row}" for row in sorted(got - EXPECT)]
    if "OUTSIDE" in text:
        problems.append("content from outside the repo reached the map")
    if set(skipped) != EXPECT_SKIPPED:
        problems.append(f"skipped entries {sorted(set(skipped))} != {sorted(EXPECT_SKIPPED)}")
    for path in (BIG, LINK_OUT, LINK_BROKEN, GITLINK):
        if f"`{path}`" not in text:
            problems.append(f"skipped entry {path} not listed under the table")
    if not text.startswith("FAILURE-PATH INVENTORY\n") or "| Decision |" not in text:
        problems.append("output is not a FAILURE-PATH INVENTORY section with a Decision column")
    for line in problems:
        print(f"SELF-TEST FAIL: {line}")
    if problems:
        return 1
    print(f"SELF-TEST PASS: {len(EXPECT)} planted rows found from the object store; oversized, "
          "symlink, submodule and binary entries listed; untracked, outside and near-miss excluded")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("symbols", nargs="*", help="symbol, field or table names to map")
    ap.add_argument("--repo", default=".", help="repository to scan (default: cwd)")
    ap.add_argument("--out", help="write the markdown here instead of stdout")
    ap.add_argument("--ignore-case", action="store_true")
    ap.add_argument("--self-test", action="store_true", help="run the planted-repo check")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.symbols:
        ap.error("give at least one symbol, or --self-test")
    repo = Path(args.repo).resolve()
    try:
        rows, skipped = scan(repo, args.symbols, args.ignore_case)
    except subprocess.CalledProcessError as exc:
        print(f"touch_map: git failed in {repo}: {exc}", file=sys.stderr)
        return 1
    text = render(rows, skipped, args.symbols, repo)
    if args.out:
        Path(args.out).write_text(text)
        print(f"touch_map: {len(rows)} rows written to {args.out}")
    else:
        sys.stdout.write(text)
    if skipped:
        print(f"touch_map: {len(skipped)} tracked entries not scanned; they are listed under "
              "the table, check them by hand.", file=sys.stderr)
    if not rows:
        print("touch_map: NO ROWS. An empty map is not evidence; check the spelling and "
              "the other names this data goes by (table, model, relation, column).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
