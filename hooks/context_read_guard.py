"""Claude Read PreToolUse guard: preserve context by requiring bounded text input.
Exit 0 allow, exit 2 block. No project writes, no secrets logged.
"""
import json
import os
import sys
from pathlib import Path

KIB = 1024
NOT_TEXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.pdf', '.heic', '.svg', '.ico', '.bmp'}
DATA = {'.jsonl', '.ndjson', '.log', '.csv'}


def check(event):
    if not isinstance(event, dict) or event.get('tool_name') not in (None, 'Read'):
        return 0, ''
    tool = event.get('tool_input')
    if not isinstance(tool, dict):
        return 0, ''
    name = tool.get('file_path') or tool.get('path')
    if not isinstance(name, str) or not name:
        return 0, ''
    target = Path(os.path.expandvars(os.path.expanduser(name)))
    if not target.is_absolute():
        cwd = event.get('cwd')
        target = Path(cwd if isinstance(cwd, str) and cwd else os.getcwd()) / target
    try:
        if not target.is_file():
            return 0, ''
        size = target.stat().st_size
    except OSError:
        return 0, ''
    suffix = target.suffix.lower()
    if suffix in NOT_TEXT:
        return 0, ''
    if size > 1024 * KIB:
        return 2, ('Large text file: direct Read blocked (>1 MiB). Use a streaming parser or a targeted '
                   'search returning <=12 KiB; never paste whole logs into context.')
    if suffix in DATA and size > 128 * KIB:
        return 2, ('Large log/data file: direct Read blocked (>128 KiB, including giant single lines). Use '
                   'streaming line-size analysis, counters, or filtered excerpts <=12 KiB.')
    if size > 128 * KIB:
        try:
            limit = int(tool.get('limit') or 0)
        except (TypeError, ValueError, OverflowError):
            limit = 0
        if not 1 <= limit <= 120:
            return 2, ('Text file >128 KiB: supply Read limit=120 or fewer and an offset. Keep context bounded.')
    return 0, ''


def main():
    try:  # bytes, so a file name outside this machine's own encoding is read correctly
        event = json.loads(sys.stdin.buffer.read())
    except (ValueError, OSError):
        return 0
    code, msg = check(event)
    if msg:
        print('[context guard] ' + msg, file=sys.stderr)
    return code


try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == '__main__':
    sys.exit(run_logged('context_read_guard', main))
