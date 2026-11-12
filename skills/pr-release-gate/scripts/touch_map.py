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

Entries come from the git index (`git ls-files -s`), so untracked noise never enters the
map. Only regular files in the index are read, opened without following links, so a
tracked symlink can never pull in a file from outside the repo. Every tracked entry is
either scanned or listed under the table with its reason; nothing is dropped in silence.

The read/write guess is a heuristic for sorting, never a verdict. Exit codes: 0 map
written with at least one row, 2 no row found (an empty map is not evidence that nothing
reads the data: check the symbol spelling and its other names), 1 usage or git error.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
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


def tracked_entries(repo: Path) -> list[tuple[str, str]]:
    """(git index mode, path) for every tracked entry, each path once."""
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-s", "-z"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "surrogateescape")
    seen: dict[str, str] = {}
    for record in filter(None, out.split("\0")):
        meta, _, path = record.partition("\t")
        seen.setdefault(path, meta.split(" ", 1)[0])
    return [(mode, path) for path, mode in seen.items()]


def read_tracked(repo: Path, mode: str, rel: str) -> tuple[bytes | None, str]:
    """The ONE place that decides whether a tracked entry is read. Returns (data, "") or
    (None, reason). Only regular index entries are opened, with O_NOFOLLOW, and the open
    handle must be a regular file within the size cap."""
    if mode not in REGULAR_MODES:
        return None, MODE_REASON.get(mode, f"git mode {mode}")
    try:
        fd = os.open(repo / rel, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        return None, f"cannot open ({exc.strerror})"
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None, "not a regular file on disk"
        if info.st_size > MAX_BYTES:
            return None, f"over {MAX_BYTES} bytes"
        data = handle.read()
    if b"\0" in data[:8192]:
        return None, "binary"
    return data, ""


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
    """Return (rows, skipped). Every tracked entry is either scanned or in skipped with
    its reason."""
    flags = re.IGNORECASE if ignore_case else 0
    patterns = [(s, re.compile(r"(?<![\w$])" + re.escape(s) + r"(?![\w$])", flags)) for s in symbols]
    rows: list[dict] = []
    skipped: list[tuple[str, str]] = []
    for mode, rel in tracked_entries(repo):
        data, reason = read_tracked(repo, mode, rel)
        if data is None:
            skipped.append((rel, reason))
            continue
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
    "lib/unrelated.ts": "const notMakeSafeActionX = 1;\n",
}
BIG = "prompts/huge.md"
LINK_OUT = "lib/outside-link.ts"
LINK_BROKEN = "lib/broken-link.ts"
UNTRACKED = {"scratch/notes.ts": "makeSafeAction.findMany()\n"}
EXPECT = {
    ("lib/gate.ts", 1, "makeSafeAction", "read?", "code"),
    ("lib/seed.ts", 1, "makeSafeAction", "write?", "code"),
    ("lib/guard.ts", 1, "makeSafeActions", "read?", "code"),
    ("db/schema.sql", 1, "make_safe_actions", "write?", "schema/sql"),
    ("prompts/report.md", 1, "make_safe_actions", "ref", "prompt/doc"),
    ("lib/__tests__/gate.test.ts", 1, "makeSafeAction", "ref", "test"),
    ("config/jobs.json", 1, "make_safe_actions", "ref", "config"),
}
EXPECT_SKIPPED = {
    (BIG, f"over {MAX_BYTES} bytes"),
    (LINK_OUT, "symlink, not followed"),
    (LINK_BROKEN, "symlink, not followed"),
    ("lib/blob.bin", "binary"),
}


def plant(root: Path) -> Path:
    """Build the planted repo under root/repo, with a file outside it at root/outside."""
    repo = root / "repo"
    for rel, body in {**PLANTED, **UNTRACKED}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body)
    (repo / "lib" / "blob.bin").write_bytes(b"\0makeSafeAction\0")
    (repo / BIG).write_text("makeSafeAction.findMany()\n" + "x" * MAX_BYTES)
    (root / "outside").mkdir()
    (root / "outside" / "secret.ts").write_text("makeSafeAction.findMany() // OUTSIDE\n")
    os.symlink(root / "outside" / "secret.ts", repo / LINK_OUT)
    os.symlink("nowhere.ts", repo / LINK_BROKEN)
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", *PLANTED, "lib/blob.bin", BIG, LINK_OUT, LINK_BROKEN], check=True)
    return repo


def self_test() -> int:
    """Plant readers, writers, a prompt, a config, a test, a near-miss name, a binary file,
    an oversized file, a symlink to a file outside the repo, a broken symlink and an
    untracked file. The map must hold exactly the expected rows and list exactly the
    expected skips, so a scanner that walks the disk, follows a link, drops a kind or
    skips an entry in silence cannot pass."""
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
    for path in (BIG, LINK_OUT, LINK_BROKEN):
        if f"`{path}`" not in text:
            problems.append(f"skipped entry {path} not listed under the table")
    if not text.startswith("FAILURE-PATH INVENTORY\n") or "| Decision |" not in text:
        problems.append("output is not a FAILURE-PATH INVENTORY section with a Decision column")
    for line in problems:
        print(f"SELF-TEST FAIL: {line}")
    if problems:
        return 1
    print(f"SELF-TEST PASS: {len(EXPECT)} planted rows found; oversized, symlinked and binary "
          "entries listed; untracked and near-miss excluded")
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
        print(f"touch_map: git ls-files failed in {repo}: {exc}", file=sys.stderr)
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
