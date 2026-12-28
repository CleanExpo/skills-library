#!/usr/bin/env python3
"""Values that cannot be a credential, whatever word is in the name beside them (UNI-3678).

A dry run over three days of real tool calls on 28/12/2026 found the gate refusing every
RestoreAssist package.json and every package-lock.json: `js-tokens` holds the word TOKEN and
`google-auth-library` the word AUTH, and the name was the whole verdict. Three kinds of value
are now cleared because of what the VALUE is:

  a version range     two or more ^1.2.3 style comparators and nothing else
  a self reference    npm's "$name" beside that same name
  a handoff label     codex-thread- or codex-messiah- and eight hex characters, under a name
                      that is not a credential's

  [clears]  refused before this change, permitted now.
  [holds]   a real key in the same files, or a value one step away from a cleared one.

Every case goes through the real hook as a process. Nothing is executed. Secret-shaped values
are generated when the suite runs. GATE_PATH judges another copy of the gate.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))
from hook_entry import home_env  # noqa: E402

GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(HERE), "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-inert-")
HOMEDIR = os.path.join(TMP, "home")
os.makedirs(HOMEDIR)
BLOCK, PERMIT = 2, 0
REASONS = ("secret-shaped", "vendor credential")   # the content rules' own words
CASES = []


def live(n=24):
    """A generated value holding letters and digits, and no placeholder word."""
    while True:
        t = secrets.token_hex(n)
        if re.search(r"[a-f]", t) and re.search(r"\d", t) and "abc123" not in t:
            return t


def put(folder, name, text):
    os.makedirs(os.path.join(TMP, folder), exist_ok=True)
    path = os.path.join(TMP, folder, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def case(expect, label, path):
    CASES.append((expect, label + " (cat)", "Bash", {"command": f"cat '{path}'"}))
    CASES.append((expect, label + " (Read)", "Read", {"file_path": path}))


def field(expect, label, key, value):
    """One JSON field. ensure_ascii is off so the file holds the characters as written."""
    case(expect, label, put(f"j{len(CASES)}", "data.json",
                            json.dumps({"a": 1, key: value}, indent=2, ensure_ascii=False)))


TOKENS, AUTHLIB = "js-" + "tokens", "google-" + "auth-library"
RANGE = "^3.0.0 || ^4.0.0"
API_TOKEN, SECRET = "API_" + "TOKEN", "client_" + "secret"

# ---- the files that were refused ---------------------------------------------------
PACKAGE = {"name": "app", "overrides": {AUTHLIB: "$" + AUTHLIB},
           "dependencies": {AUTHLIB: "^10.9.1", TOKENS: RANGE}}
LOCK = {"name": "app", "lockfileVersion": 3, "packages": {
    "node_modules/" + TOKENS: {"version": "4.0.0", "license": "MIT"},
    "node_modules/loose-envify": {"dependencies": {TOKENS: RANGE}}}}
case(PERMIT, "[clears] a package.json with an override that refers to itself",
     put("project", "package.json", json.dumps(PACKAGE, indent=2)))
case(PERMIT, "[clears] a package-lock.json with a version range under js-tokens",
     put("project", "package-lock.json", json.dumps(LOCK, indent=2)))

# ---- a real key beside them, or inside them, is still refused ----------------------
case(BLOCK, "[holds] a .env beside that package.json",
     put("project", ".env", f"{API_TOKEN}={live()}\n"))
case(BLOCK, "[holds] a credentials.json beside that package.json",
     put("project", "credentials.json", json.dumps({SECRET: live()})))
case(BLOCK, "[holds] an npm login file beside that package.json",
     put("project", ".npmrc", "NPM_" + f"TOKEN={live()}\n"))
case(BLOCK, "[holds] a file named package.json that is really a key file",
     put("other", "package.json", json.dumps({"name": "app", SECRET: live()})))
case(BLOCK, "[holds] a package-lock.json with a key after a cleared range",
     put("other", "package-lock.json", json.dumps({**LOCK, SECRET: live()}, indent=2)))
field(BLOCK, "[holds] a key under js-tokens itself", TOKENS, live())
case(BLOCK, "[holds] a key under google-auth-library after its self reference",
     put("other", "two.json", '{"a": {"%s": "$%s"},\n "b": {"%s": "%s"}}'
         % (AUTHLIB, AUTHLIB, AUTHLIB, live())))

# ---- version ranges ----------------------------------------------------------------
for value in ("^3.0.0 || ^4.0.0 || ^5.0.0", ">=1.2.3 <2.0.0 || ^10.20.30", "~1.10.100 || =2.0.0"):
    field(PERMIT, f"[clears] the range {value} under js-tokens", TOKENS, value)
for what, value in (
        ("a range with a generated tail", RANGE + " || " + live()),
        ("a range with a generated prerelease", "^3.0.0-" + live(8) + " || ^4.0.0"),
        ("numbers in threes with no comparator", "481.920.117 330.402.918"),
        ("a comparator before long digit runs", "^48192011.7733.1 || ^4.0.0"),
        ("nine comparators, more than the rule reads", " || ".join(["^1.2.3"] * 8 + ["^4.5.6"])),
        ("a range in full-width digits", "^\uff13.0.0 || ^4.0.0 || ^5.0.0"),
        ("words", "correct-horse-battery-staple")):
    field(BLOCK, f"[holds] {what} under js-tokens", TOKENS, value)

# ---- self references ---------------------------------------------------------------
for what, value in (
        ("another name after the dollar sign", "$" + SECRET + "-other-name"),
        ("the same name with a tail", "$" + AUTHLIB + "-" + live(6)),
        ("the same name with no dollar sign", AUTHLIB),
        ("the same name in another case", "$" + AUTHLIB.upper())):
    field(BLOCK, f"[holds] {what} under google-auth-library", AUTHLIB, value)
PASTED = "k" + live(16) + "-token"
field(BLOCK, "[holds] a generated value used as the name and referred to", PASTED, "$" + PASTED)

# ---- handoff labels ----------------------------------------------------------------
def hexes(n):
    """Lower-case hex holding a letter and a digit."""
    while True:
        t = secrets.token_hex(n)[:n]
        if re.search(r"[a-f]", t) and re.search(r"\d", t) and "abc123" not in t:
            return t


CHAT = "sess" + "ion"
for name in (CHAT, "from_" + CHAT, "to_" + CHAT):
    for prefix in ("codex-thread-", "codex-messiah-"):
        field(PERMIT, f"[clears] a {prefix} label under {name}", name, prefix + hexes(8))
for what, name, value in (
        ("twelve hex characters", CHAT, "codex-thread-" + hexes(12)),
        ("sixteen hex characters", CHAT, "codex-thread-" + hexes(16)),
        ("two short IDs", CHAT, "codex-thread-" + hexes(8) + "-" + hexes(8)),
        ("a prefix nobody listed", CHAT, "claude-desk-" + hexes(8)),
        ("words before the listed prefix", CHAT, "my-codex-thread-" + hexes(8)),
        ("a tail that is not hex", CHAT, "codex-thread-k7m2x9qw"),
        ("an upper-case tail", CHAT, "codex-thread-" + hexes(8).upper()),
        ("the same label", CHAT + "_id", "codex-thread-" + hexes(8)),
        ("the same label", "keyboard", "codex-thread-" + hexes(8)),
        ("the same label", CHAT + "_token", "codex-thread-" + hexes(8)),
        ("the same label", CHAT + "_key", "codex-thread-" + hexes(8)),
        ("the same label", CHAT + "_cookie", "codex-thread-" + hexes(8)),
        ("the same label", "api" + "Key", "codex-thread-" + hexes(8))):
    field(BLOCK, f"[holds] {what} under {name}", name, value)


def main():
    failed = 0
    env = home_env(HOMEDIR)
    try:
        for expect, label, tool, tool_input in CASES:
            done = subprocess.run(
                [sys.executable, GATE], capture_output=True, text=True, env=env, cwd=TMP,
                input=json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": TMP}))
            ok = done.returncode == expect and (
                expect == PERMIT or any(r in done.stderr for r in REASONS))
            failed += not ok
            print("PASS" if ok else "FAIL", f"exit {done.returncode}", label)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"{len(CASES) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
