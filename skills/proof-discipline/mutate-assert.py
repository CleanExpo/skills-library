#!/usr/bin/env python3
"""
mutate-assert - run a negative control that cannot silently no-op.

The failure this exists to prevent: you mutate a file to break a control, run the suite,
see it pass, and report "negative control passed". The mutation never applied - a typo in
the search string, an escaping slip, a moved line - and a control that was never disabled
reads exactly like a control that is working. Recorded three times in this estate before
being wired here; a lesson that keeps recurring is in the wrong container.

The wiring: the target must match, or nothing runs. Match failure exits 2 BEFORE the
command is invoked, so there is no result to misread. The file is always restored.

    mutate-assert.py --file <path> --find <regex> --replace <text> \
                     --run "<command>" [--expect-fail] [--count N] [--cwd DIR]

Exit codes:
    0  outcome matched expectation
    1  outcome did NOT match  (a negative control that failed to fire - the real finding)
    2  mutation target not found / wrong count - nothing was run

Bytes in, bytes out: line endings are preserved, so this will not renormalise a file whose
blob is mixed. See the .gitattributes note in Pi-Dev-Ops for why that matters.
"""
import argparse
import re
import subprocess
import sys


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--find", required=True, help="regex, matched against the decoded file")
    ap.add_argument("--replace", required=True)
    ap.add_argument("--run", required=True, help="command whose outcome is the control's verdict")
    ap.add_argument("--expect-fail", action="store_true",
                    help="the command SHOULD fail once mutated (the usual negative control)")
    ap.add_argument("--count", type=int, default=1, help="required number of matches (default 1)")
    ap.add_argument("--cwd", default=None)
    ap.add_argument("--literal", action="store_true",
                    help="treat --replace as literal text, not an re.sub template")
    a = ap.parse_args()

    with open(a.file, "rb") as fh:
        original = fh.read()
    text = original.decode("utf-8")

    matches = list(re.finditer(a.find, text))
    if len(matches) != a.count:
        print(f"MUTATION TARGET NOT APPLIED - found {len(matches)} match(es), required {a.count}.",
              file=sys.stderr)
        print(f"  file:  {a.file}", file=sys.stderr)
        print(f"  find:  {a.find}", file=sys.stderr)
        print("Nothing was run. A control you did not disable is not a control you tested.",
              file=sys.stderr)
        return 2

    try:
        # --literal is the default-safe path: re.sub treats backslashes in the REPLACEMENT as
        # template escapes, so a replacement containing \s or \d raises. Conflating that with
        # "the control did not fire" is the exact misread this tool exists to prevent, so it
        # exits 2 (nothing ran), never 1.
        repl = (lambda _m: a.replace) if a.literal else a.replace
        mutated = re.sub(a.find, repl, text, count=a.count).encode("utf-8")
    except re.error as exc:
        print(f"REPLACEMENT IS NOT A VALID re.sub TEMPLATE: {exc}", file=sys.stderr)
        print("Nothing was run. Pass --literal to treat the replacement as literal text "
              "(disables \1 backreferences).", file=sys.stderr)
        return 2
    if mutated == original:
        print("MUTATION PRODUCED NO CHANGE - the replacement is identical to the original.",
              file=sys.stderr)
        return 2

    print(f"mutation applied ({a.count} site) - {matches[0].group(0)[:70]!r}")
    try:
        with open(a.file, "wb") as fh:
            fh.write(mutated)
        proc = subprocess.run(a.run, shell=True, cwd=a.cwd)
        failed = proc.returncode != 0
    finally:
        with open(a.file, "wb") as fh:
            fh.write(original)
        print("file restored")

    if a.expect_fail and failed:
        print("PASS - the control fired when its subject was broken.")
        return 0
    if a.expect_fail and not failed:
        print("FAIL - the control stayed GREEN with its subject broken. It proves nothing.",
              file=sys.stderr)
        return 1
    if not a.expect_fail and not failed:
        print("PASS - command still succeeded under mutation, as expected.")
        return 0
    print("FAIL - command failed but was expected to survive the mutation.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
