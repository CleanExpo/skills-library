#!/usr/bin/env python3
"""notify.py — outbound-only Telegram notifier for the fence.

ASYMMETRIC BY CONSTRUCTION. This script SENDS. It has no inbound path, no command
parser, and no way to act on a reply. It cannot be used by an agent to send
arbitrary text: it accepts a KIND and a PATH to a fence-generated artifact, reads
that artifact off disk, and sends it. There is no free-text argument.

That matters because the official Anthropic Telegram plugin is BIDIRECTIONAL — it
turns a Telegram DM into a Claude Code instruction. If that plugin is installed,
the inbound restriction is NOT enforced here; it is enforced by the fence, which
does not care where an instruction came from. A DM saying "deploy to prod" is
refused by exactly the same rule as a keystroke saying it.

Bot: PiCeoEmpire_Bot
Token: from BotFather -> TELEGRAM_BOT_TOKEN. FOUNDER-SUPPLIED. Not obtainable by
an agent, and deliberately not stored in this repo.

Usage:  python notify.py incident <path>
        python notify.py drift    <path>
        python notify.py brief    <path>
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

KINDS = {
    "incident": "\U0001F6D1 FENCE INCIDENT — agent frozen",
    "drift":    "\U000026A0 FENCE DRIFT — reality and fence.json disagree",
    "brief":    "\U0001F4CB Morning brief",
    # Added 2026-08-31 for ~/.claude/watchdog/blocked_agents_watch.py. Three
    # background agents sat in state `blocked` for thirteen days because no
    # consumer outlived VS Code. A new KIND, not a new sender: the asymmetric
    # kind+path contract is the reason this file cannot become a free-text
    # egress channel, and a second sender would have thrown that away.
    "agent-blocked": "\U0001F6A7 AGENT BLOCKED — waiting on your decision",
}
MAX = 3800   # Telegram hard limit is 4096


def send(kind: str, path: Path) -> int:
    if kind not in KINDS:
        print(f"unknown kind '{kind}'; allowed: {', '.join(KINDS)}", file=sys.stderr)
        return 2
    if not path.exists():
        print(f"nothing to send: {path} does not exist", file=sys.stderr)
        return 2

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        # Inert, loudly. Never silently "succeed" with nothing sent.
        print("NOT SENT — TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are not set.\n"
              "This is the one-time founder step: create the token with BotFather for\n"
              "PiCeoEmpire_Bot, then set both variables. Until then the fence still\n"
              "freezes and still writes incident notes to disk — you just don't get pinged.",
              file=sys.stderr)
        return 3

    body = path.read_text(encoding="utf-8", errors="replace")
    if len(body) > MAX:
        body = body[:MAX] + "\n\n[truncated — full note on the desktop]"
    text = f"{KINDS[kind]}\n\n{body}"

    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text,
                         "disable_web_page_preview": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            resp = json.loads(r.read())
        # Report the RECEIPT, not merely the absence of an exception. A caller
        # that sees only exit 0 cannot tell a delivered message from a swallowed
        # one; message_id comes from Telegram's own response and is the only
        # thing proving the message exists on their side. The chat id is
        # deliberately NOT echoed -- it stays a credential, like the token.
        if resp.get("ok", False):
            res = resp.get("result") or {}
            print(f"sent message_id={res.get('message_id')} date={res.get('date')}",
                  file=sys.stderr)
            return 0
        print(f"telegram rejected the message: error_code={resp.get('error_code')} "
              f"{resp.get('description', '')}"[:250], file=sys.stderr)
        return 1
    except urllib.error.HTTPError as exc:
        # Telegram puts the ACTIONABLE reason ("chat not found", "message is too
        # long") in the RESPONSE BODY of a 4xx, and urllib raises before the
        # success path can read it. Reporting only "HTTP Error 400: Bad Request"
        # throws away the one field that says what to fix.
        try:
            detail = json.loads(exc.read()).get("description", "")
        except Exception:
            detail = "(error body unreadable)"
        print(f"send failed: HTTP {exc.code}: {detail}"[:250], file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"send failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    sys.exit(send(sys.argv[1], Path(sys.argv[2])))
