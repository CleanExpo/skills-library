#!/usr/bin/env python3
"""board.py: the ticket board the cloudroom-router reads and writes. Stdlib only.

    board.py [--board specs/tickets/board.md] validate
    board.py [--board ...] next [--cap N] [--json]
    board.py [--board ...] set <id> <status> [--worker thr_...] [--human-approved]

Exit codes: 0 ok, 1 the board or the requested change is refused (reasons printed),
2 the board could not be read, written or locked. A board that cannot be read is never
"no work": `next` on an unreadable or invalid board prints nothing on stdout and exits
non-zero.

Board format (references/ticket-format.md): a markdown table with the columns
id | slug | status | mode | runs | worker, and one folder <id>-<slug>/ beside board.md
holding prd.md and eval.md. `runs` is `alongside` or `after 001[, 002]: reason`.
A blocked ticket records where it came from in its status cell: `blocked (was doing)`.

Writes (`set`) are safe against a human editing board.md at the same time:
  1. flock on the tickets folder serialises board.py writers;
  2. the board is read again under that lock, validated, and one row is changed;
  3. the file is replaced by rename only if its bytes are still the ones that were read,
     otherwise the whole read-validate-change cycle repeats (a human edit is never overwritten).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

COLUMNS = ["id", "slug", "status", "mode", "runs", "worker"]
STATUSES = ["draft", "ready", "doing", "review", "done", "blocked"]
RESUMABLE = ["draft", "ready", "doing", "review"]          # what a blocked ticket can remember
MODES = ["solo", "team"]
ID_RE = re.compile(r"^\d{3,}$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
WORKER_RE = re.compile(r"^[A-Za-z0-9_-]+$")
AFTER_RE = re.compile(r"^after\s+(\d{3,}(?:\s*,\s*\d{3,})*)\s*:\s*\S")
BLOCKED_RE = re.compile(r"^blocked \(was (draft|ready|doing|review)\)$")

# Every move the router may make, and nothing else. draft -> ready exists only for a human
# (--human-approved); blocked returns to the state it recorded and no other.
MOVES = {("ready", "doing"), ("doing", "review"), ("review", "doing"), ("review", "done"),
         ("doing", "doing")}                                # doing -> doing = hand over to a new worker
LOCK_SECONDS = 30
ATTEMPTS = 3


class BoardUnreadable(Exception):
    """The board file is missing or has no table. Distinct from 'valid and empty'."""


class BoardChanged(Exception):
    """board.md is not the bytes this process read. Nothing was written."""


class LockTimeout(Exception):
    pass


class Board:
    def __init__(self, path: Path, lines: list[str], head: int, rows: list[dict], digest: str):
        self.path = path
        self.lines = lines      # the whole file, verbatim, for the atomic rewrite
        self.head = head        # index of the header line
        self.rows = rows        # each row dict carries "_line": index into lines
        self.digest = digest    # sha256 of the bytes that were read

    def row(self, tid: str) -> dict | None:
        return next((r for r in self.rows if r["id"] == tid), None)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def load(path: Path) -> Board:
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise BoardUnreadable(f"cannot read {path}: {e}")
    lines = text.split("\n")
    head = next((i for i, ln in enumerate(lines)
                 if ln.lstrip().startswith("|") and [c.lower() for c in _cells(ln)][:2] == ["id", "slug"]), None)
    if head is None:
        raise BoardUnreadable(f"{path} has no table with an 'id | slug | ...' header")
    names = [c.lower() for c in _cells(lines[head])]
    missing = [c for c in COLUMNS if c not in names]
    if missing:
        raise BoardUnreadable(f"{path} header lacks columns: {', '.join(missing)}")
    rows: list[dict] = []
    i = head + 1
    if i < len(lines) and re.fullmatch(r"\s*\|[\s:|-]+\|\s*", lines[i]):
        i += 1
    while i < len(lines) and lines[i].lstrip().startswith("|"):
        cells = _cells(lines[i])
        row = {n: (cells[k] if k < len(cells) else "") for k, n in enumerate(names)}
        m = BLOCKED_RE.match(row["status"])
        row["prev"] = m.group(1) if m else ""
        if m:
            row["status"] = "blocked"
        row["_line"] = i
        rows.append(row)
        i += 1
    return Board(path, lines, head, rows, hashlib.sha256(raw).hexdigest())


def deps_of(row: dict) -> list[str] | None:
    """Ticket ids this row waits on. [] for 'alongside'; None when the cell is malformed."""
    runs = row["runs"].strip()
    if runs.lower() == "alongside":
        return []
    m = AFTER_RE.match(runs)
    return [d.strip() for d in m.group(1).split(",")] if m else None


def validate(board: Board) -> list[str]:
    errs: list[str] = []
    seen: set[str] = set()
    ids = {r["id"] for r in board.rows}
    graph: dict[str, list[str]] = {}
    for r in board.rows:
        tid = r["id"]
        if not ID_RE.match(tid):
            errs.append(f"{tid or '?'}: id must be 3+ digits")
        if tid in seen:
            errs.append(f"{tid}: duplicate id")
        seen.add(tid)
        if not SLUG_RE.match(r["slug"]):
            errs.append(f"{tid}: slug '{r['slug']}' must be lowercase words joined by hyphens")
        if r["status"] not in STATUSES:
            errs.append(f"{tid}: status '{r['status']}' is not one of {'|'.join(STATUSES)}")
        if r["mode"] not in MODES:
            errs.append(f"{tid}: mode '{r['mode']}' is not one of {'|'.join(MODES)}")
        if r["worker"] and not WORKER_RE.match(r["worker"]):
            errs.append(f"{tid}: worker '{r['worker']}' is not a thread id")
        if r["status"] in ("doing", "review") and not r["worker"]:
            errs.append(f"{tid}: status {r['status']} needs a worker thread id")
        if r["prev"] == "doing" or r["prev"] == "review":
            if not r["worker"]:
                errs.append(f"{tid}: blocked (was {r['prev']}) needs its worker thread id")
        folder = board.path.parent / f"{tid}-{r['slug']}"
        for name in ("prd.md", "eval.md"):
            f = folder / name
            if not f.is_file() or not f.read_text(encoding="utf-8", errors="replace").strip():
                errs.append(f"{tid}: {folder.name}/{name} is missing or empty")
        deps = deps_of(r)
        if deps is None:
            errs.append(f"{tid}: runs '{r['runs']}' must be 'alongside' or 'after NNN[, NNN]: reason'")
            deps = []
        for d in deps:
            if d not in ids:
                errs.append(f"{tid}: depends on {d}, which is not on the board")
            if d == tid:
                errs.append(f"{tid}: depends on itself")
        graph[tid] = [d for d in deps if d in ids]
    errs.extend(_cycles(graph))
    return errs


def _cycles(graph: dict[str, list[str]]) -> list[str]:
    errs: set[str] = set()
    state: dict[str, int] = {}   # 1 = on the current path, 2 = finished

    def visit(n: str, path: list[str]) -> None:
        state[n] = 1
        for d in graph.get(n, []):
            if state.get(d) == 1:
                errs.add("dependency cycle: " + " -> ".join(path[path.index(d):] + [d]))
            elif d not in state:
                visit(d, path + [d])
        state[n] = 2

    for n in graph:
        if n not in state:
            visit(n, [n])
    return sorted(errs)


def ready_tickets(board: Board) -> list[dict]:
    done = {r["id"] for r in board.rows if r["status"] == "done"}
    out = []
    for r in board.rows:
        deps = deps_of(r)
        if r["status"] == "ready" and deps is not None and all(d in done for d in deps):
            out.append(r)
    return out


def render_row(board: Board, row: dict) -> str:
    names = [c.lower() for c in _cells(board.lines[board.head])]
    cells = []
    for n in names:
        v = row[n]
        if n == "status" and v == "blocked" and row["prev"]:
            v = f"blocked (was {row['prev']})"
        cells.append(f" {v} |" if v else " |")
    return "|" + "".join(cells)


def set_status(board: Board, tid: str, status: str, worker: str | None, human: bool = False) -> tuple[str, str]:
    """Apply one transition in memory and return (old, new). Raises ValueError on refusal."""
    row = board.row(tid)
    if row is None:
        raise KeyError(tid)
    if status not in STATUSES:
        raise ValueError(f"status '{status}' is not one of {'|'.join(STATUSES)}")
    old, prev = row["status"], row["prev"]
    if old == "blocked":
        if not prev:
            raise ValueError("blocked with no recorded previous state: only a human editing board.md can release it")
        if status != prev:
            raise ValueError(f"blocked (was {prev}) can only return to {prev}")
    elif status == "blocked":
        if old not in RESUMABLE:
            raise ValueError(f"{old} -> blocked is not allowed")
    elif (old, status) == ("draft", "ready"):
        if not human:
            raise ValueError("draft -> ready is the human's call: edit board.md yourself, the router never flips it")
    elif (old, status) not in MOVES:
        raise ValueError(f"{old} -> {status} is not an allowed move")
    if worker is not None and not WORKER_RE.match(worker):
        raise ValueError(f"worker '{worker}' is not a thread id")
    if status in ("doing", "review"):
        if not (worker or row["worker"]):
            raise ValueError(f"{status} needs --worker <thread id>")
    if status == "doing":
        done = {r["id"] for r in board.rows if r["status"] == "done"}
        waiting = [d for d in (deps_of(row) or []) if d not in done]
        if waiting:
            raise ValueError(f"waiting on {', '.join(waiting)}, which is not done")
    if worker is not None:
        row["worker"] = worker
    row["status"] = status
    row["prev"] = old if status == "blocked" else ""
    row["_dirty"] = True
    return old, status


def write_atomic(board: Board) -> None:
    """Replace board.md by rename, but only if it is still the bytes `load` read."""
    try:
        current = hashlib.sha256(board.path.read_bytes()).hexdigest()
    except OSError as e:
        raise BoardChanged(f"{board.path} vanished or became unreadable: {e}")
    if current != board.digest:
        raise BoardChanged(f"{board.path} changed since it was read")
    for r in board.rows:
        if r.get("_dirty"):   # untouched rows keep their exact bytes
            board.lines[r["_line"]] = render_row(board, r)
    data = "\n".join(board.lines)
    fd, tmp = tempfile.mkstemp(dir=str(board.path.parent), prefix=".board-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, board.path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def locked(folder: Path, seconds: float = LOCK_SECONDS):
    """Exclusive flock on the tickets folder itself: no sidecar file to commit by accident."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise LockTimeout(f"{folder} stayed locked for {seconds:g}s")
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)   # closing the descriptor releases the lock


def cmd_set(path: Path, tid: str, status: str, worker: str | None, human: bool) -> int:
    for _ in range(ATTEMPTS):
        with locked(path.parent):
            board = load(path)
            errs = validate(board)
            if errs:
                for e in errs:
                    print(e, file=sys.stderr)
                print("REFUSED: board is invalid, nothing changed", file=sys.stderr)
                return 1
            try:
                old, new = set_status(board, tid, status, worker, human)
            except KeyError:
                print(f"UNKNOWN: ticket {tid} is not on the board", file=sys.stderr)
                return 2
            except ValueError as e:
                print(f"REFUSED: {tid}: {e}", file=sys.stderr)
                return 1
            try:
                write_atomic(board)
            except BoardChanged:
                continue        # a human edited board.md since we read it: read again, never overwrite
        print(f"{tid}: {old} -> {new}")
        return 0
    print(f"UNKNOWN: {path} kept changing underneath us ({ATTEMPTS} attempts); nothing written", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="board.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", default="specs/tickets/board.md")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    nx = sub.add_parser("next")
    nx.add_argument("--cap", type=int, help="concurrency cap: list only as many as there are free slots")
    nx.add_argument("--json", action="store_true")
    st = sub.add_parser("set")
    st.add_argument("id")
    st.add_argument("status")
    st.add_argument("--worker")
    st.add_argument("--human-approved", action="store_true",
                    help="draft -> ready only. For the human; the router never passes it.")
    args = ap.parse_args(argv)
    path = Path(args.board)

    try:
        if args.cmd == "set":
            return cmd_set(path, args.id, args.status, args.worker, args.human_approved)
        board = load(path)
    except BoardUnreadable as e:
        print(f"UNKNOWN: {e}", file=sys.stderr)
        return 2
    except LockTimeout as e:
        print(f"UNKNOWN: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"UNKNOWN: could not update {path}: {e}", file=sys.stderr)
        return 2

    if args.cmd == "validate":
        errs = validate(board)
        for e in errs:
            print(e)
        return 1 if errs else 0

    errs = validate(board)
    if errs:
        for e in errs:
            print(e, file=sys.stderr)
        print("REFUSED: board is invalid, nothing dispatched", file=sys.stderr)
        return 1
    picks = ready_tickets(board)
    if args.cap is not None:
        busy = sum(1 for r in board.rows if r["status"] == "doing")
        picks = picks[:max(0, args.cap - busy)]
    if args.json:
        print(json.dumps([{"id": r["id"], "slug": r["slug"], "mode": r["mode"]} for r in picks]))
    else:
        for r in picks:
            print(f"{r['id']} {r['slug']} {r['mode']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
