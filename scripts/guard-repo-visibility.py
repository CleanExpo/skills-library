#!/usr/bin/env python3
"""Fail if a repository that must stay PRIVATE has become public.

Why this exists
---------------
`CleanExpo/skills-library` is the `origin` for `~/.claude`, and a scheduled task pushes to it
every 15 minutes. Session handoffs were removed from `.gitignore` on 2026-08-16 because the repo
was believed public. It is private as of 2026-08-29. Anything re-enabled on the strength of
"it is private" needs a control that notices if that stops being true.

How it decides
--------------
A repo is public exactly when an **anonymous** caller can read it. `gh` is authenticated as the
owner and returns 200 for private repos too, so it cannot answer this question. This sends no
credentials.

    anonymous 200  -> PUBLIC     -> exit 1   (the failure this guard exists for)
    anonymous 404  -> private    -> exit 0
    anything else  -> UNKNOWN    -> exit 2   (fail-closed: unknown is never a pass)
    control fails  -> BROKEN     -> exit 3   (the instrument is void; ignore its verdict)

The positive control is the point
---------------------------------
A blocked network, a DNS failure or a proxy returning 404 would all look exactly like "private,
all good". So every run also fetches a repo known to be public. If that does not return 200 the
instrument cannot detect PUBLIC, and this script refuses to report a pass. A gate's green scores
nothing until it is proven able to fail.

Usage
-----
    guard-repo-visibility.py                # cached, quiet when private
    guard-repo-visibility.py --verbose      # show the work
    guard-repo-visibility.py --no-cache     # force a live check
    guard-repo-visibility.py --repo o/r     # check a different repo
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

MUST_STAY_PRIVATE = "CleanExpo/skills-library"
PUBLIC_CONTROL = "anthropics/claude-plugins-community"  # must always answer 200 anonymously
CACHE = os.path.join(os.path.expanduser("~"), ".claude", "cache", "repo-visibility.json")
# Default 6h suits a per-session check. estate-sync publishes every 15 minutes, so it sets
# REPO_VISIBILITY_TTL=900 — a 6-hour-old verdict would allow ~24 pushes to a repo that had
# already gone public. Anonymous GitHub API is 60 req/hr per IP; two probes per 15 min is 8/hr.
try:
    TTL_SECONDS = int(os.environ.get("REPO_VISIBILITY_TTL", 6 * 60 * 60))
except ValueError:
    TTL_SECONDS = 6 * 60 * 60
TIMEOUT = 15

EXIT_PRIVATE, EXIT_PUBLIC, EXIT_UNKNOWN, EXIT_BROKEN = 0, 1, 2, 3


def probe(repo):
    """Anonymous GET. Returns (status_code, error_text). No credentials are sent."""
    req = urllib.request.Request(
        "https://api.github.com/repos/%s" % repo,
        headers={"User-Agent": "guard-repo-visibility", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, None
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except Exception as exc:  # network down, DNS, proxy, TLS
        return None, str(exc)


def repo_exists_authenticated(repo):
    """True / False / None(cannot tell). Used ONLY to separate 'private' from 'deleted'.

    Never used to judge visibility: `gh` is authenticated as the owner and returns 200 for
    private repos, so it cannot answer the public/private question at all.
    """
    import subprocess
    try:
        r = subprocess.run(
            ["gh", "api", "repos/%s" % repo, "--jq", ".full_name"],
            capture_output=True, text=True, timeout=TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None  # gh missing or not runnable
    if r.returncode == 0 and r.stdout.strip():
        return True
    if "Not Found" in (r.stderr or "") or "404" in (r.stderr or ""):
        return False
    return None  # auth failure, rate limit, network — cannot tell


def emit(exit_code, message, verbose, detail):
    if verbose:
        for line in detail:
            print(line)
    if exit_code != EXIT_PRIVATE:
        # SessionStart surfaces systemMessage to the user; stderr covers manual runs.
        print(json.dumps({"systemMessage": message}))
        sys.stderr.write(message + "\n")
    elif verbose:
        print(message)
    return exit_code


def main(argv):
    verbose = "--verbose" in argv
    no_cache = "--no-cache" in argv
    repo = MUST_STAY_PRIVATE
    if "--repo" in argv:
        repo = argv[argv.index("--repo") + 1]

    if not no_cache and repo == MUST_STAY_PRIVATE:
        try:
            with open(CACHE, encoding="utf-8") as fh:
                c = json.load(fh)
            if c.get("repo") == repo and time.time() - c.get("at", 0) < TTL_SECONDS:
                if c.get("verdict") == "private":
                    if verbose:
                        print("cached: private (age %ds)" % int(time.time() - c["at"]))
                    return EXIT_PRIVATE
        except (OSError, ValueError, KeyError):
            pass  # no usable cache -> fall through to a live check

    control_code, control_err = probe(PUBLIC_CONTROL)
    detail = ["control  %-46s -> %s" % (PUBLIC_CONTROL, control_err or control_code)]
    if control_code != 200:
        return emit(
            EXIT_BROKEN,
            "repo-visibility guard is BROKEN: the positive control (%s) returned %s, so this "
            "check cannot detect a public repo. Its verdict is void — do not read it as a pass."
            % (PUBLIC_CONTROL, control_err or control_code),
            verbose, detail)

    code, err = probe(repo)
    detail.append("subject  %-46s -> %s" % (repo, err or code))

    if code == 404:
        # GitHub returns 404 for BOTH "private" and "does not exist". Without a second signal a
        # deleted or renamed repo reports as "private, all good" forever. Confirm it exists using
        # an authenticated call — for EXISTENCE only, never for visibility.
        exists = repo_exists_authenticated(repo)
        detail.append("exists?  %-46s -> %s" % (repo, exists))
        if exists is False:
            return emit(
                EXIT_UNKNOWN,
                "%s returned 404 anonymously AND is not visible to your authenticated account. "
                "That is not 'private' — the repo is missing, renamed, or your access was "
                "removed. Unknown is not a pass." % repo,
                verbose, detail)
        if exists is None:
            return emit(
                EXIT_UNKNOWN,
                "%s returned 404 anonymously, but `gh` could not confirm the repo still exists, "
                "so private and deleted cannot be told apart. Unknown is not a pass." % repo,
                verbose, detail)
        try:
            os.makedirs(os.path.dirname(CACHE), exist_ok=True)
            with open(CACHE, "w", encoding="utf-8") as fh:
                json.dump({"repo": repo, "verdict": "private", "at": time.time()}, fh)
        except OSError:
            pass
        return emit(EXIT_PRIVATE,
                    "%s is private (anonymous 404, exists when authenticated)." % repo,
                    verbose, detail)

    if code == 200:
        return emit(
            EXIT_PUBLIC,
            "SECURITY: %s is PUBLIC. An anonymous request read it. ~/.claude auto-pushes there "
            "every 15 minutes, so anything tracked is now world-readable. Re-check .gitignore "
            "before the next sync." % repo,
            verbose, detail)

    return emit(
        EXIT_UNKNOWN,
        "repo-visibility guard could not determine visibility of %s (%s). Unknown is not a pass."
        % (repo, err or code),
        verbose, detail)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:  # a guard bug must not read as safe
        sys.stderr.write("repo-visibility guard crashed: %s\n" % exc)
        sys.exit(EXIT_BROKEN)
