#!/usr/bin/env python3
"""The single source of truth for review lanes: what each one IS, not how it is called.

WHY THIS EXISTS
    Until 2026-09-23 a lane was described in three places that could disagree:
    `independent_review.py:685` (the LANES tuple list), a second hand-maintained
    credential map twenty lines below it, and `bin/lane-status`'s own `rows` dict.
    The LANES block already carried a comment recording that a hardcoded display had
    survived the ollama removal and gone on advertising a banned lane. The fix for that
    was to derive the display from LANES — and then a second hardcoded map was written
    directly underneath, which is the same defect one level down.

    So this file holds DATA and the rules that read it. It deliberately does not import
    the lane functions: the callable lives with the transport, the description lives
    here, and `independent_review.py` binds the two together at the bottom of its module.
    That is also why credential probes are declared as {kind, ...} rather than as
    lambdas — a probe needs `resolve_secret`, which lives in the caller, and importing
    it here would make the cycle this file exists to break.

TWO RULES THE MACHINE ENFORCES, so they stop depending on a reviewer remembering them:

  1. mutation needs a shell. Only a lane with a repo, a shell and tools can construct a
     mutant and watch it fail. Gemini and OpenRouter cannot, and on 2026-09-23 a gemini
     PASS on 5147cf93 sat beside a cursor FAIL on the same commit: cursor RAN the code
     and found a P0 that gemini had reasoned past. `refuse_route` makes recording that
     kind of PASS as mutation evidence a structural impossibility rather than a matter
     of discipline.

  2. a vendor's usage policy is data, not prose. BytePlus ModelArk's subscription terms
     say the Coding Plan is "Only available in AI coding tools… Not available for API
     calls", and that using its base URL outside a coding tool "may be identified as
     abuse… which could result in subscription deactivation or account suspension".
     A rule that only exists in a markdown file gets broken by the next agent that does
     not read it, so it is carried here as `api_calls_forbidden` and checked.
"""
from __future__ import annotations

import argparse
import sys

# capability vocabulary — a task asks for these, a lane offers them
SHELL = "shell"                      # has a repo, a shell and tools
MUTATION = "mutation"                # can build a mutant and watch a control fail
CORROBORATION = "corroboration"      # a second opinion; reasoning only
LONG_CONTEXT = "long_context"        # whole-repo sized input
FILE_REVIEW = "file_review"          # B2: runner supplies files; reviewer has no tools

# cost_class drives order: owned subscriptions and free before anything metered.
# Founder cost law, 29/08/2026 — OpenRouter's key is uncapped, so it is reached
# deliberately and last, never by default.
COST_ORDER = {"owned_subscription": 0, "free": 1, "prepaid": 2, "metered": 3}

# Phill, 19/12/2026: "Yes, use Grok". Named here because "auto" can pick a Claude model, which
# is not an independent reviewer of Claude-built code.
CURSOR_MODEL = "grok-4.7-high"

LANES: list[dict] = [
    {
        "id": "codex",
        "transport": "cli",
        "capabilities": [SHELL, MUTATION, CORROBORATION],
        "cost_class": "owned_subscription",
        "enabled": True,
        "credential": {"kind": "binary", "bin": "codex"},
        "usage_policy": {},
        "note": "ChatGPT subscription, never API credits. Exits 0 on quota exhaustion, so "
                "it is judged on the report file and never on its exit code.",
    },
    {
        "id": "claude",
        "transport": "cli",
        "capabilities": [FILE_REVIEW, CORROBORATION],
        "cost_class": "owned_subscription",
        "enabled": True,
        "explicit_only": True,
        "credential": {"kind": "binary", "bin": "claude"},
        "usage_policy": {},
        "note": "B2 only: Codex implementation, complete file evidence and native-event "
                "admission. No command/tools. Never part of the default shell lane chain.",
    },
    {
        "id": "cursor",
        "transport": "cli",
        "capabilities": [SHELL, MUTATION, CORROBORATION],
        "cost_class": "owned_subscription",
        # Phill, 26/12/2026, asked "Keep Cursor as the backup reviewer once Codex is back
        # tomorrow?": "Yes, Codex first, Cursor backup". No end date. It replaces his 28/11/2026
        # removal (UNI-3617) and the 18/12 and 21/12/2026 rulings that put Cursor first.
        # Order is the declared order: keep this row below codex. While it is enabled, every
        # receipt reader accepts reviewer=cursor, so receipts already issued stay valid.
        "enabled": True,
        "credential": {"kind": "binary", "bin": "cursor-agent",
                       "also": "~/.local/bin/cursor-agent"},
        "usage_policy": {},
        "note": "BACKUP to Codex by founder ruling 26/12/2026, no end date. Cursor plan, never "
                "API credits; model " + CURSOR_MODEL + ".",
    },
    {
        "id": "minimax",
        "transport": "cli",
        "capabilities": [SHELL, MUTATION, CORROBORATION],
        "cost_class": "owned_subscription",
        "enabled": False,  # founder 26/10/2026: subscription accounts only, never API keys ("We are using Accounts not API calls")
        "credential": {"kind": "secret", "env": "MINIMAX_API_KEY"},
        "usage_policy": {},
        "note": "MiniMax-M3 on the founder's Token Plan, driven through the Claude Code CLI "
                "(Anthropic-compatible API), so it has a shell and can run mutants. Key in "
                "the Mac Mini's ~/.hermes/.env only; refuses below a 20% quota floor.",
    },
    {
        "id": "deepseek",
        "transport": "cli",
        "capabilities": [SHELL, MUTATION, CORROBORATION, LONG_CONTEXT],
        "cost_class": "owned_subscription",
        # Registered but NOT routed: no subscription and no driver yet. Declaring it
        # disabled is the honest state — it means lane-status reports it as a known lane
        # that is not live, rather than a future session "discovering" it is missing.
        "enabled": False,
        "credential": {"kind": "secret", "env": "BYTEPLUS_CODING_KEY"},
        "usage_policy": {
            "api_calls_forbidden": True,
            "must_drive_tool": True,
            "reason": "BytePlus ModelArk Coding Plan: 'Only available in AI coding tools… "
                      "Not available for API calls.' Using its base URL outside a coding "
                      "tool risks subscription deactivation or account suspension.",
        },
        "note": "DeepSeek-V4 via BytePlus ModelArk. NOT the same as DeepSeek direct "
                "(api.deepseek.com, prepaid key in ~/.hermes/.env) — different host, auth "
                "header and model ids. Do not reuse that connections.md row for this.",
    },
    {
        "id": "gemini",
        "transport": "http",
        "capabilities": [CORROBORATION],
        "cost_class": "free",
        "enabled": False,  # founder 26/10/2026: subscription accounts only, never API keys ("We are using Accounts not API calls")
        "credential": {"kind": "secret", "env": "GEMINI_API_KEY"},
        "usage_policy": {},
        "note": "No shell. Cannot discharge mutation-control, by construction.",
    },
    {
        "id": "openrouter",
        "transport": "http",
        "capabilities": [CORROBORATION],
        "cost_class": "metered",
        # Founder 19/11/2026 ("Approve, $5/day cap") and 20/11/2026 (the two named
        # models): independent code reviews run through OpenRouter on exactly these
        # models, orchestrated by Claude, capped at $5/day in code, repository code only.
        # Recorded in API_KEY_EXCEPTIONS below; every other API-key lane stays off.
        "enabled": True,
        "credential": {"kind": "secret", "env": "OPENROUTER_API_KEY"},
        "usage_policy": {
            "allowed_models": ["moonshotai/kimi-k3.1-pro", "deepseek/deepseek-v4.1-flash-1017"],
            "daily_cap_usd": 5,
            # Founder 25/12/2026 ("Yes, US$20 a month in total", for DeepSeek on this key):
            # DeepSeek stops when the key's spend this UTC month plus a request's worst case
            # would pass this. A second limit beside the daily cap. Every allowed model is
            # named in exactly one of these two rules, or the lane refuses it.
            "monthly_cap_usd": {"deepseek/deepseek-v4.1-flash-1017": 20},
            "no_monthly_cap": ["moonshotai/kimi-k3.1-pro"],
            # Sent as the request's `provider` object. Hosts of one model differ many times in
            # price, so the ceiling (USD: per million tokens, and per request) is what makes
            # the worst case real. A model with no ceiling here is refused.
            "provider": {
                "moonshotai/kimi-k3.1-pro": {
                    "max_price": {"prompt": 2, "completion": 10, "request": 0}},
                "deepseek/deepseek-v4.1-flash-1017": {
                    "max_price": {"prompt": 0.3, "completion": 1.2, "request": 0}}},
        },
        "note": "Corroboration only: no shell, so it cannot discharge mutation-control. "
                "Any model not in allowed_models is refused by the lane itself; each request "
                "is refused if today's spend plus its worst case would pass daily_cap_usd, or the "
                "month's spend would pass the model's monthly_cap_usd. "
                "Checked 19/12/2026: newer deepseek/deepseek-v4.1-flash-1214 exists; the swap "
                "waits for the founder (list fixed 20/11/2026). Recorded in the 19/12/2026 "
                "audit only: estate-latest.json keeps the gateway catalogue out.",
    },
]

# The founder's 26/10/2026 rule is "subscription accounts only, never API keys". A lane
# that authenticates with a secret may be routed ONLY if it is named here with the
# founder ruling that allows it. An allow-list, so a new API-key lane is refused by
# default rather than slipping through because nobody added it to a deny-list.
API_KEY_EXCEPTIONS = {
    "openrouter": "founder 19/11/2026: code reviews only, Claude orchestrates, $5/day cap; "
                  "20/11/2026: models Kimi k3.1-pro and DeepSeek v4.1-flash-1017 only",
}


def uses_api_key(row: dict) -> bool:
    return row["credential"].get("kind") == "secret"


def api_key_route_allowed(row: dict) -> bool:
    return not uses_api_key(row) or row["id"] in API_KEY_EXCEPTIONS


def lane(lane_id: str) -> dict | None:
    return next((l for l in LANES if l["id"] == lane_id), None)


def ordered(enabled_only: bool = True) -> list[dict]:
    """Lanes in cost-law order. Ties keep their declared order, so a deliberate
    ordering inside one cost class is preserved rather than sorted arbitrarily."""
    # Routing is where the API-key allow-list is enforced: an enabled secret lane that
    # is not in API_KEY_EXCEPTIONS is never routed, so flipping "enabled" alone cannot
    # open an API-key lane (Codex review, 20/11/2026).
    rows = [l for l in LANES
            if not enabled_only or (l["enabled"] and api_key_route_allowed(l))]
    return sorted(rows, key=lambda l: COST_ORDER[l["cost_class"]])


def refuse_route(lane_id: str, needs: list[str], via_tool: bool = False) -> str | None:
    """Return a refusal reason, or None if the route is allowed.

    A refusal is a REASON, never a silent downgrade to a weaker lane. Quietly picking a
    shell-less lane for a mutation task is exactly how a review that could not run gets
    recorded as a review that found nothing.
    """
    row = lane(lane_id)
    if row is None:
        return f"unknown lane {lane_id!r}; known: {', '.join(l['id'] for l in LANES)}"
    missing = [c for c in needs if c not in row["capabilities"]]
    if missing:
        return (f"lane {lane_id!r} cannot supply {', '.join(missing)} — it offers "
                f"{', '.join(row['capabilities'])}")
    if row["usage_policy"].get("api_calls_forbidden") and not via_tool:
        return (f"lane {lane_id!r} forbids direct API calls: "
                f"{row['usage_policy']['reason']}")
    return None


def _self_test(require_refusal_control: bool) -> int:
    failed = 0

    def check(ok: bool, name: str, detail: str = "") -> None:
        nonlocal failed
        print(f"{'ok  ' if ok else 'FAIL'}  {name}{(' — ' + detail) if detail else ''}")
        failed += 0 if ok else 1

    ids = [l["id"] for l in LANES]
    check(len(ids) == len(set(ids)), "lane ids are unique")
    check(all(l["cost_class"] in COST_ORDER for l in LANES), "every cost_class is known")
    check(all(MUTATION not in l["capabilities"] or SHELL in l["capabilities"]
              for l in LANES),
          "no lane claims mutation without a shell",
          "a shell-less lane claiming mutation would defeat the guard")

    order = [l["id"] for l in ordered()]
    check(all(api_key_route_allowed(l) for l in ordered()),
          "no routed lane authenticates with an API key unless founder-excepted "
          "(26/10/2026 rule, 19/11/2026 openrouter exception)", f"order={order}")
    chain = [l["id"] for l in ordered() if not l.get("explicit_only")]
    check(chain[:2] == ["codex", "cursor"], "Codex (ChatGPT Pro login) is tried first and Cursor "
          "is its backup (founder ruling 26/12/2026, no end date)", f"chain={chain}")

    if require_refusal_control:
        # The guard has to be watched REFUSING, not merely allowing. A guard only ever
        # exercised on the happy path is indistinguishable from `return None`.
        got = refuse_route("gemini", [MUTATION])
        check(got is not None and "cannot supply" in got,
              "REFUSAL: shell-less gemini is refused a mutation task", str(got))

        got = refuse_route("codex", [MUTATION])
        check(got is None, "shell lane codex is allowed a mutation task", str(got))

        got = refuse_route("deepseek", [CORROBORATION])
        check(got is not None and "forbids direct API calls" in got,
              "REFUSAL: a policy-restricted lane is refused the direct API route", str(got))

        got = refuse_route("deepseek", [CORROBORATION], via_tool=True)
        check(got is None, "the same lane is allowed when driven through its tool", str(got))

        got = refuse_route("nosuchlane", [CORROBORATION])
        check(got is not None and "unknown lane" in got,
              "REFUSAL: an unknown lane name is named, not silently ignored", str(got))

    print("\nself-test: " + ("all controls held" if not failed else f"{failed} BROKEN"))
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--require-refusal-control", action="store_true",
                    help="also prove the guard REFUSES, not just that it allows")
    ap.add_argument("--assert-policy", nargs=2, metavar=("LANE", "FLAG"),
                    help="exit 0 only if LANE declares FLAG true in usage_policy")
    ap.add_argument("--list", action="store_true", help="print the registry, in order")
    args = ap.parse_args()

    if args.assert_policy:
        lane_id, flag = args.assert_policy
        row = lane(lane_id)
        if row is None:
            print(f"unknown lane {lane_id!r}")
            return 1
        if not row["usage_policy"].get(flag):
            print(f"lane {lane_id!r} does not declare {flag!r}")
            return 1
        print(f"{lane_id}: {flag}=True — {row['usage_policy'].get('reason', '')}")
        return 0

    if args.list:
        for i, l in enumerate(ordered(enabled_only=False), 1):
            state = "live" if l["enabled"] else "registered, not routed"
            print(f"{i}  {l['id']:<11} {l['transport']:<4} {l['cost_class']:<19} "
                  f"{state:<24} {','.join(l['capabilities'])}")
        return 0

    if args.self_test:
        return _self_test(args.require_refusal_control)

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
