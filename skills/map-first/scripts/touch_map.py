#!/usr/bin/env python3
"""Touch map: every tracked line in a repo that names one of the given symbols.

Usage:
    touch_map.py [--repo PATH] [--out FILE] [--ignore-case] SYMBOL [SYMBOL ...]
    touch_map.py --self-test

Files come from `git ls-files`, so untracked noise (build output, scratch files,
node_modules) never enters the map. Each hit becomes one row of a markdown table:
file, line, symbol, a read/write guess, the kind of file, and an EMPTY decision
column the builder fills with convert / leave (reason) / not-a-reader.

The read/write guess is a heuristic for sorting, never a verdict: a human or agent
still decides every row. Exit codes: 0 map written with at least one row, 2 no row
found (an empty map is not evidence that nothing reads the data: check the symbol
spelling and its other names), 1 usage or git error.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_BYTES = 2_000_000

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


def tracked_files(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "surrogateescape")
    return [p for p in out.split("\0") if p]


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


def scan(repo: Path, symbols: list[str], ignore_case: bool) -> list[dict]:
    flags = re.IGNORECASE if ignore_case else 0
    patterns = [(s, re.compile(r"(?<![\w$])" + re.escape(s) + r"(?![\w$])", flags)) for s in symbols]
    rows: list[dict] = []
    for rel in tracked_files(repo):
        full = repo / rel
        try:
            if not full.is_file() or full.stat().st_size > MAX_BYTES:
                continue
            data = full.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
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
    return rows


def cell(text: str, limit: int = 100) -> str:
    text = text.replace("|", "\\|").replace("`", "'")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def render(rows: list[dict], symbols: list[str], repo: Path) -> str:
    head = [
        f"# Touch map: {', '.join(symbols)}",
        "",
        f"Repo: `{repo}`. Source: `git ls-files` (tracked files only). "
        f"{len(rows)} rows in {len({r['file'] for r in rows})} files.",
        "Access is a guess for sorting. Fill Decision for EVERY row: "
        "convert / leave (give the reason) / not-a-reader. Every convert row needs a test.",
        "",
        "| # | File | Line | Symbol | Access (guess) | Kind | Text | Decision | Reason / test |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    body = [
        f"| {i} | `{r['file']}` | {r['line']} | `{r['symbol']}` | {r['access']} | "
        f"{r['kind']} | {cell(r['text'])} |  |  |"
        for i, r in enumerate(rows, 1)
    ]
    return "\n".join(head + body) + "\n"


# ---------------------------------------------------------------- self-test

PLANTED = {
    "lib/gate.ts": "const rows = await db.makeSafeAction.findMany({ where });\n",
    "lib/seed.ts": "await tx.makeSafeAction.upsert({ where, create, update });\n",
    "lib/guard.ts": "select: { makeSafeActions: true }\nconst makeSafeActionsCount = 1;\n",
    "db/schema.sql": "INSERT INTO make_safe_actions (id) VALUES (1);\n",
    "prompts/report.md": "List each make_safe_actions row the job still has open.\n",
    "lib/__tests__/gate.test.ts": "expect(makeSafeAction).toBeDefined();\n",
    "lib/unrelated.ts": "const notMakeSafeActionX = 1;\n",
}
UNTRACKED = {"scratch/notes.ts": "makeSafeAction.findMany()\n"}
EXPECT = {
    ("lib/gate.ts", 1, "makeSafeAction", "read?", "code"),
    ("lib/seed.ts", 1, "makeSafeAction", "write?", "code"),
    ("lib/guard.ts", 1, "makeSafeActions", "read?", "code"),
    ("db/schema.sql", 1, "make_safe_actions", "write?", "schema/sql"),
    ("prompts/report.md", 1, "make_safe_actions", "ref", "prompt/doc"),
    ("lib/__tests__/gate.test.ts", 1, "makeSafeAction", "ref", "test"),
}


def self_test() -> int:
    """Plant a repo with readers, writers, a prompt, a test, a near-miss name and an
    untracked file; the map must hold exactly the expected rows. Any miss, extra row or
    wrong guess fails, so a scanner that walks the disk or drops a kind cannot pass."""
    symbols = ["makeSafeAction", "makeSafeActions", "make_safe_actions"]
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        for rel, body in {**PLANTED, **UNTRACKED}.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(body)
        (repo / "lib" / "blob.bin").write_bytes(b"\0makeSafeAction\0")
        git = ["git", "-C", str(repo)]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", *PLANTED, "lib/blob.bin"], check=True)
        got = {(r["file"], r["line"], r["symbol"], r["access"], r["kind"])
               for r in scan(repo, symbols, ignore_case=False)}
        table = render(scan(repo, symbols, False), symbols, repo)
    problems = [f"missing row {row}" for row in sorted(EXPECT - got)]
    problems += [f"unexpected row {row}" for row in sorted(got - EXPECT)]
    if "| Decision |" not in table:
        problems.append("table has no Decision column")
    for line in problems:
        print(f"SELF-TEST FAIL: {line}")
    if problems:
        return 1
    print(f"SELF-TEST PASS: {len(EXPECT)} planted rows found, untracked, binary and near-miss excluded")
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
        rows = scan(repo, args.symbols, args.ignore_case)
    except subprocess.CalledProcessError as exc:
        print(f"touch_map: git ls-files failed in {repo}: {exc}", file=sys.stderr)
        return 1
    table = render(rows, args.symbols, repo)
    if args.out:
        Path(args.out).write_text(table)
        print(f"touch_map: {len(rows)} rows written to {args.out}")
    else:
        sys.stdout.write(table)
    if not rows:
        print("touch_map: NO ROWS. An empty map is not evidence; check the spelling and "
              "the other names this data goes by (table, model, relation, column).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
