#!/usr/bin/env python3
"""Name-only credential inspector.

Prints, for each KEY=VALUE line of the given env-style file(s), ONLY:
    KEY | POPULATED(len=N) | EMPTY | PLACEHOLDER

It NEVER prints, returns, logs or exposes a single character of any value.
That is the whole point: per credential-custody, nothing should have to touch
the secret -- the agent included. This exists so "which accounts do I have and
are their keys set?" stops being a question that requires reading secrets.

Usage: cred-names.py <file> [<file> ...] [--filter SUBSTR]
"""
import sys, os, re

PLACEHOLDER = re.compile(r"^(your[_-]?|xxx|changeme|placeholder|<.*>|todo|example|\.\.\.)", re.I)

def main() -> int:
    args = [a for a in sys.argv[1:]]
    filt = None
    if "--filter" in args:
        i = args.index("--filter")
        filt = args[i + 1].upper()
        del args[i:i + 2]
    if not args:
        print("usage: cred-names.py <file> [...] [--filter SUBSTR]", file=sys.stderr)
        return 2
    for path in args:
        path = os.path.expanduser(path)
        print(f"===== {path}")
        if not os.path.exists(path):
            print("  (file does not exist)")
            continue
        try:
            lines = open(path, "r", errors="replace").read().splitlines()
        except Exception as exc:
            print(f"  (unreadable: {exc.__class__.__name__})")
            continue
        n = 0
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.replace("export ", "").strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
                continue
            if filt and filt not in key.upper():
                continue
            val = val.strip().strip('"').strip("'")
            if not val:
                state = "EMPTY"
            elif PLACEHOLDER.match(val):
                state = "PLACEHOLDER"
            else:
                state = f"POPULATED(len={len(val)})"
            print(f"  {key} | {state}")
            n += 1
        print(f"  -- {n} key(s) listed, 0 values exposed")
    return 0

if __name__ == "__main__":
    sys.exit(main())
