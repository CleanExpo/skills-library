#!/usr/bin/env python3
"""Turn the Mini's job board into the Overnight fleet board's rows.

Reads /Volumes/Mini Mini 2T Storage/ops/jobs.json over ssh (or --board FILE) and
writes JSON rows {order, machine, job, status, detail, evidence, updated, id}.
Shown: every open job (doing, todo, open, blocked, review) plus jobs done,
parked or cancelled in the last 24 hours. Fails loudly: an unreadable board
exits 1 and writes nothing, so a stale board never looks fresh.
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

BOARD = '/Volumes/Mini Mini 2T Storage/ops/jobs.json'
OPEN = {'doing': 'running', 'todo': 'queued', 'open': 'queued',
        'blocked': 'blocked', 'review': 'review'}
CLOSED = {'done': 'done', 'parked': 'parked', 'cancelled': 'cancelled'}
RANK = {'blocked': 0, 'running': 1, 'review': 2, 'queued': 3, 'done': 4,
        'parked': 5, 'cancelled': 6}


def when(s):
    try:
        d = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def clip(s, n):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1].rstrip() + '…'


def machine(j):
    m = str(j.get('assigned_to') or j.get('owner') or '').lower()
    for key, name in (('mini', 'Mac Mini'), ('guardian', 'Mac Mini'),
                      ('pc', 'PC'), ('win', 'PC'), ('mac', 'MacBook'),
                      ('phill', 'Phill')):
        if key in m:
            return name
    return clip(j.get('assigned_to') or j.get('owner') or 'Unassigned', 20)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--board', help='read a local copy instead of ssh mini')
    p.add_argument('--out', required=True)
    a = p.parse_args()
    if a.board:
        raw = open(a.board, encoding='utf-8').read()
    else:
        r = subprocess.run(['ssh', '-o', 'ConnectTimeout=15', 'mini', 'cat', f'"{BOARD}"'],
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            sys.exit(f'board unreadable: {r.stderr.strip()[:200]}')
        raw = r.stdout
    d = json.loads(raw)
    jobs = d['jobs'] if isinstance(d, dict) else d
    if not isinstance(jobs, list) or not jobs:
        sys.exit('board has no jobs list')
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    rows = []
    for j in jobs:
        st = str(j.get('status') or '')
        if st in OPEN:
            shown = OPEN[st]
        elif st in CLOSED and when(j.get('updated')) >= cutoff:
            shown = CLOSED[st]
        else:
            continue
        rows.append({
            'id': clip(j.get('id'), 80),
            'machine': machine(j),
            'job': clip(j.get('title') or j.get('id'), 120),
            'status': shown,
            'detail': clip(j.get('detail') or j.get('note'), 220),
            'evidence': clip(j.get('result'), 220),
            'updated': when(j.get('updated') or j.get('created')).astimezone(timezone.utc).isoformat(),
        })
    rows.sort(key=lambda r: r['updated'], reverse=True)
    rows.sort(key=lambda r: RANK[r['status']])
    for i, r in enumerate(rows, 1):
        r['order'] = i
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump(rows, f, ensure_ascii=False)
    print(f'FLEET_BOARD_OK {len(rows)} rows of {len(jobs)} jobs -> {a.out}')


main()
