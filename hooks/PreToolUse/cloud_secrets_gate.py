#!/usr/bin/env python3
"""Fail-closed gate on plaintext credential values reaching an agent.

WHY THIS EXISTS
    On 2026-09-20 this session leaked roughly 40 live RestoreAssist production
    credentials by calling `mcp__digitalocean-apps__apps-get-deployment-status`.
    A memory already banned `apps-get-info`. The agent reasoned that a tool named
    "deployment-status" was narrower, and it is not: it embeds `deployment.spec`,
    the identical full app spec, and emits every env value twice per call.

    Earlier, `mcp__railway__list_variables` printed all 33 Pi-Dev-Ops production
    secrets including two service-role keys and OP_SERVICE_ACCOUNT_TOKEN. The
    remediation both times was to add a tool NAME to a markdown file. Measured on
    2026-09-22: no deny rule, no ask rule and no hook matcher mentioned Railway or
    DigitalOcean at all, and `mcp__railway__get_logs` -- which routinely carries
    secrets -- was in the ALLOW list of both settings.json and settings.local.json.
    Only prose stood between an agent and the next dump.

THE DEFECT CLASS THIS CLOSES
    A guard written against an IDENTIFIER instead of against the EFFECT it forbids.
    `apps-get-info` was named; its sibling was not. `cat|head|tail` were denied on
    ~/.hermes/.env*; `less`, `bat`, `grep`, `awk`, `sed`, `xxd`, `strings` and
    `python3 -c` were not. A `*secret*` gitignore rule matched four security MEMOS
    and missed the credentials, so the memos silently never synced for a month.

    So this gate names no dangerous tool anywhere. FOUR surfaces, all default-deny:

    1. MCP. An explicit allowlist of tools that cannot structurally carry a config
       value. Everything else on the Railway and DigitalOcean surfaces is denied,
       including tools that do not exist yet. A tool DigitalOcean ships next month
       is refused on arrival because it is absent, not because someone predicted it.

    2. Vendor CLIs over Bash. Same shape: `railway`, `doctl`, `flyctl`, `vercel`,
       `heroku`, `supabase`, `gh secret`, `op`, `aws`, `wrangler`, `kubectl` and
       `docker` reach the same values without touching an MCP tool. A read
       subcommand must be named to run.

    3. Credential FILES over Bash. Here the check is on the file's CONTENT, not on
       its name and not on the reader's name. The gate opens each path the command
       names, decides whether it actually holds live credential material, and only
       then asks whether the consuming command emits it. This is why a sibling
       reader cannot walk through, and why a markdown memo that merely discusses
       secrets is permitted -- it has no credential-shaped lines in it.

    4. The Read tool, because an agent refused at `cat` reaches for Read next.

    For the file surface the direction of the default matters. Readers are
    default-DENIED and a small set of proven NON-EMITTING consumers is named
    (`cp`, `install`, `ls`, `stat`, `shasum`, `find-cred`), because those are finite
    and checkable while the set of programs that can print a file is not. A denied
    CLI subcommand outranks that list: `docker run --env-file <store> alpine env`
    hands the file to a program AND prints it, and my own control asserted it as a
    permit until an independent reviewer showed the second half.

WHAT AN INDEPENDENT REVIEW FOUND, AND WHY IT IS RECORDED HERE
    The first version of this file FAILED review with six P0s and two P1s, every
    one reproduced with a planted instance, and every one the same defect class the
    file is about -- a check written against a shape somebody thought of:

      * `cd <dir> && cat .env` exited 0: a relative path was resolved against the
        HOOK's cwd, not the one the command had arranged for itself.
      * `find <dir> -name s.env -exec cat {} ;` exited 0: a bare basename was never
        a candidate path.
      * `docker exec app env` exited 0: the docstring named docker, `CLI_ALLOW` did
        not.
      * `aws configure get aws_secret_access_key` exited 0: `s3` and `configure`
        were in the allow set and both print credential material.
      * `mcp__Railway__list_variables` exited 0: prefix matching was case-sensitive,
        so a capital letter fell through to "not ours" and PERMITTED.
      * A JSON credential object exited 0 while the same secret in dotenv form
        exited 2 -- same value, same file, different punctuation.
      * A credential past 256 KiB exited 0 while the gate still reported a verdict
        on the file.
      * The test harness bound to the INSTALLED gate, not the one in the repo, so
        in CI it could have gone green against a file that is not in the diff.

    They are listed rather than quietly fixed because the list is the argument for
    why the controls below have to stay: each one now has a mutant that kills it.

WHAT THIS CANNOT SEE
    PreToolUse runs before the call, so for an MCP tool the allowlist decision is
    the whole decision -- the gate never sees a response and cannot redact one.
    That is why the allowlist is narrow and why "plausibly safe" is not a reason to
    be on it. An entry earns its place by someone having read one real response and
    confirmed it carries no config. UNVERIFIED lists the ones that have not.

    The file branch is lexical. A command that computes a path at runtime, or reads
    a credential store through a network mount, is invisible here.

EXIT CODES: 0 = permit, 2 = block (stderr is shown to the agent).
"""

from __future__ import annotations

import datetime
import functools
import glob as _glob
import json
import os
import re
import shlex
import sys
from pathlib import Path

# --------------------------------------------------------------------------- #
# Surface 1: MCP tools.
#
# ALLOW is the whole permission. Absence is denial. Each entry is here because its
# response is structurally incapable of carrying a config value (identity, a name
# list, a numeric metric, documentation) or because a real response was read and
# confirmed clean. Nothing is here because it "sounds like a read".
# --------------------------------------------------------------------------- #

RAILWAY_ALLOW = frozenset({
    # identity and naming only
    "whoami", "list_workspaces", "list_projects", "list_services",
    # numeric observability; no config in the payload
    "service_metrics", "http_requests", "http_error_rate", "http_response_time",
    # public network facts
    "list_domains", "domain_status",
    # documentation
    "docs_search", "docs_fetch", "search_templates",
})

DIGITALOCEAN_ALLOW = frozenset({
    # The only two verified by reading a real response (2026-09-20).
    "apps-list", "region-list",
})

# Named so the reason for their absence is recorded rather than rediscovered.
# Moving one into an ALLOW set requires reading one real response first.
UNVERIFIED = {
    "mcp__railway__get_service_config":
        "returns source, build config, start command and a variable COUNT. The count "
        "alone is not a leak, so this entry is the weakest one here -- it stays denied "
        "because a config payload is where a variable would appear if the shape ever "
        "changed, and the response has not been read to confirm it does not",
    "mcp__railway__list_variables":
        "printed 33 Pi-Dev-Ops production secrets including two service-role keys",
    "mcp__railway__get_logs":
        "application logs routinely contain tokens; was wrongly in the allow list",
    "mcp__railway__list_deployments":
        "unverified whether a deployment record embeds its spec, which is the exact "
        "trap apps-get-deployment-status turned out to be",
    "mcp__railway__environment_status":
        "unverified whether the payload embeds variables",
    "mcp__railway__get_tcp_proxy":
        "unverified; a proxy record may carry connection credentials",
    "mcp__railway__list_tcp_proxies": "same as get_tcp_proxy",
    "mcp__digitalocean-apps__apps-get-info":
        "dumps the full app spec with every env value in plaintext",
    "mcp__digitalocean-apps__apps-get-deployment-status":
        "embeds deployment.spec, the same full spec, and emits every env value twice",
    "mcp__digitalocean-apps__apps-get-logs":
        "application logs routinely contain tokens",
}

MCP_SURFACES = (
    ("mcp__railway__", RAILWAY_ALLOW, "Railway"),
    ("mcp__digitalocean-apps__", DIGITALOCEAN_ALLOW, "DigitalOcean"),
)

# --------------------------------------------------------------------------- #
# Surface 2: vendor CLIs.
#
# Same default-deny. The subcommand must be named. `railway variables`,
# `doctl apps spec get`, `gh secret list --json`, `op item get` and
# `vercel env pull` all print credential values and none of them are named below.
# --------------------------------------------------------------------------- #

CLI_ALLOW: dict[str, frozenset[str]] = {
    # `logs` is deliberately absent from every entry below. The plan item that
    # authorised this gate says to take `get_logs` out of the allow list, and the
    # effect is identical whichever transport prints the line: application logs
    # routinely carry tokens. To widen it, read one real response, confirm what it
    # carries, and add a scoped form with that evidence.
    "railway":   frozenset({"whoami", "list", "status", "docs", "--version", "help"}),
    "doctl":     frozenset({"version", "account", "auth", "projects", "regions", "balance"}),
    "flyctl":    frozenset({"version", "status", "apps", "auth", "platform"}),
    "fly":       frozenset({"version", "status", "apps", "auth", "platform"}),
    "vercel":    frozenset({"--version", "whoami", "list", "ls", "inspect", "teams",
                            "projects", "domains", "deploy", "build", "dev"}),
    "heroku":    frozenset({"--version", "auth", "apps", "ps", "releases"}),
    # `status` and `start` print the local stack's anon, service_role and JWT secret
    # (review of 05bcda0). Start the local stack through the repo's own script.
    "supabase":  frozenset({"--version", "projects", "link", "migration",
                            "db", "functions", "gen", "stop"}),
    "wrangler":  frozenset({"--version", "whoami", "deployments", "dev"}),
    "op":        frozenset({"--version", "whoami", "account", "vault", "user"}),
    # `s3` and `configure` were here and both print credential material:
    # `aws s3 cp s3://b/secrets.env -` and `aws configure get
    # aws_secret_access_key` both exited 0 against the first version. Removed.
    # `s3api` was never listed and was correctly refused, which is what proved
    # the hole was the allow set rather than the branch.
    "aws":       frozenset({"--version", "sts", "ec2"}),
    # `describe` and `get -o yaml` print a pod's environment, literal values included.
    "kubectl":   frozenset({"version", "config", "cluster-info", "top"}),
    # `gh` is here so it reaches cli_reason at all. Without an entry, allow is None
    # and the function returns before the `gh secret` branch below can ever run --
    # a dead guard, which is the defect class this whole file exists to close.
    # The docstring named docker as covered and CLI_ALLOW had no docker entry, so
    # `docker exec app env`, `docker secret inspect`, `docker compose config` and
    # `docker run -v $HOME/.hermes:/d alpine cat /d/.env` all exited 0. A claim in
    # prose that the code does not implement is exactly this gate's subject
    # matter, reintroduced inside the gate. `exec`, `run`, `secret`, `cp`,
    # `compose` and `inspect` are absent on purpose: each can print an
    # environment or mount a credential store.
    "docker":    frozenset({"--version", "version", "ps", "images", "build",
                            "pull", "push", "start", "stop", "rm", "rmi",
                            "stats", "system", "volume", "network", "buildx"}),
    "gh":        frozenset({"--version", "auth", "repo", "pr", "issue", "run", "api",
                            "release", "workflow", "browse", "status", "search",
                            "label", "cache", "ruleset", "project", "gist"}),
}

# `gh secret`/`gh variable` list names only, but `--json`/`-j` can be asked for
# values on some subcommands, and the estate has a live `ghp_` token sitting inside
# GITHUB_WEBHOOK_SECRET. Treated as its own case rather than trusted to `gh`.
GH_SECRET_SUB = re.compile(r"\b(secret|variable)\b", re.IGNORECASE)

# A second guard on the CLI branch, because a named-read subcommand can still be
# asked for values: `vercel env ls --plain`, `op item get --reveal`.
#
# `--json` and `-o` were in this list and came straight back out: a control showed
# them refusing `gh pr view 2216 --json state`, which is ordinary work. A gate that
# refuses ordinary reads gets worked around, and then it protects nothing
# (supabase_write_gate.py learned the same thing on 2026-08-30 and is quoted here
# so it is not relearned). `kubectl get secret -o yaml` is still refused, by
# K8S_SECRET_NOUN naming the object rather than by the output flag.
CLI_VALUE_FLAGS = re.compile(
    r"(?:^|\s)--(?:show|reveal|plain|plaintext|decrypt|unmask|raw|values|"
    r"with-secrets|show-secrets)\b",
    re.IGNORECASE,
)
# Families whose members differ: one prints an identity, a sibling prints the token.
# Each family below names its safe members; every other member is refused. Round 3 of
# the review found `aws ec2 get-password-data` walking through an unscoped `ec2`, and a
# sweep of the rest found the same shape in `gh auth token`, `flyctl auth token`,
# `supabase projects api-keys` and `supabase db dump`.
SUBCOMMAND_ALLOW = {
    "aws": {
        "sts": frozenset({"get-caller-identity"}),
        "ec2": frozenset({"describe-instances", "describe-regions",
                          "describe-availability-zones", "describe-vpcs",
                          "describe-subnets", "describe-security-groups"}),
    },
    "kubectl": {
        "config": frozenset({"current-context", "get-contexts", "get-clusters"}),
        # bare `cluster-info` only: `cluster-info dump` writes pod logs verbatim.
        "cluster-info": frozenset({""}),
    },
    "gh": {"auth": frozenset({"status"})},
    "flyctl": {"auth": frozenset({"whoami"})},
    "fly": {"auth": frozenset({"whoami"})},
    "heroku": {"auth": frozenset({"whoami"})},
    "doctl": {"auth": frozenset({"list", "switch"})},
    "supabase": {
        "projects": frozenset({"list"}),
        "db": frozenset({"diff", "lint", "pull", "push", "reset", "start"}),
        # `functions secrets` lists and sets secrets; `gen bearer-jwt` mints a token.
        "functions": frozenset({"deploy", "serve", "new", "list", "download", "delete"}),
        "gen": frozenset({"types"}),
    },
}
K8S_SECRET_NOUN = re.compile(r"\bsecrets?\b|\bsecret/", re.IGNORECASE)

# --------------------------------------------------------------------------- #
# Surface 3: credential files.
#
# The discriminator is the file's content. These patterns describe live credential
# MATERIAL, not filenames and not the word "secret".
# --------------------------------------------------------------------------- #

# A vendor-issued token carries its own namespace prefix, so it is decisive wherever
# it appears -- there is no benign reason for a real one to be in a file.
# Each length below is the real issued length, not a guess at one. `sk-` with 16+
# characters was the first version and it flagged a 29-character fixture in
# tests/test_find_cred.py as a live Anthropic key; a real one is about 108. Matching
# the true length is a precision fix, not a weakening -- nothing shorter than an
# issued key can be an issued key.
VENDOR_TOKEN = re.compile(
    r"(?:sk-ant-(?:api|admin)[0-9]{2}-[A-Za-z0-9_-]{80,}"
    r"|sk-(?:proj-)?[A-Za-z0-9]{40,}"
    r"|ghp_[A-Za-z0-9]{36,}|gho_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|sbp_[a-f0-9]{40,}|sb_secret_[A-Za-z0-9_-]{16,}"
    r"|dop_v1_[a-f0-9]{32,}|dos_v1_[a-f0-9]{32,}"
    r"|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}"
    r"|-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----)"
)

# A connection string and a JWT are NOT decisive on their own. A control caught this
# gate refusing to read its own test harness, whose fixtures embed both on purpose --
# and documentation, `.env.example` files and test fixtures across the estate embed
# them constantly. A gate that refuses ordinary reads gets switched off, and then it
# protects nothing. So these two only count in a BARE CONFIG POSITION: alone on a
# line, or as the whole right-hand side of a top-level assignment. Inside a function
# call, a quoted argument or prose, they are treated as an example.
CONFIG_POSITION = re.compile(
    r"^[ \t]*(?:export[ \t]+)?(?:[A-Za-z0-9_]+[ \t]*[:=][ \t]*)?[\"']?"
    r"(?:(?:postgres|postgresql|mysql|mongodb|redis|amqp)(?:\+srv)?://[^:\s/@]+:[^\s@]{6,}@"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
    r"[^\s\"']*[\"']?[ \t]*$",
    re.MULTILINE,
)

# THE ONE SPELLING OF "AUTH". AUTH is a credential word (AUTH_TOKEN, X_AUTH, OAUTH,
# BASIC_AUTH, authHeader, AUTHORIZATION) but it also begins the ordinary nouns author and
# authority (GIT_AUTHOR_EMAIL, AUTHORITY_ID), which refused the release gate's own
# identity block and so every PR receipt (UNI-3575). Every pattern below that reads AUTH
# is built from this fragment, so a rule about it is changed here and nowhere else.
# AUTH is not read where it begins AUTHOR, AUTHORS, AUTHORITY or AUTHORITIES standing as
# a whole word or name segment (the next character is not a letter). AUTHORIZATION,
# AUTHORISATION, AUTHENTICATION, OAUTH and AUTH_TOKEN go on matching. camelCase
# (authorEmail) cannot be told from authOr... by a regex, so it is still refused: the
# safe direction, named here so nobody has to discover it.
AUTH = r"AUTH(?!OR(?:S|ITY|ITIES)?(?![A-Za-z]))"

# Credential stores are frequently JSON in this estate -- MCP configs, docker
# config.json, service-account files, k8s Secret manifests. SECRET_ASSIGN and
# CONFIG_POSITION both require shell/dotenv `KEY=value` shape, so every one of
# those read as clean: a file holding
# {"OP_SERVICE_ACCOUNT_TOKEN": "ops_..."} exited 0 while the same value in
# dotenv form exited 2. Same secret, same file, different punctuation.
JSON_SECRET = re.compile(
    r'"(?P<key>[A-Za-z0-9_.-]*'
    r'(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN'
    r'|' + AUTH + r'|SESSION|WEBHOOK|ACCESS|BEARER|CERT|_URL)'
    r'[A-Za-z0-9_.-]*)"\s*:\s*"(?P<val>[^"\\]{16,})"',
    re.IGNORECASE,
)

# A URL with no userinfo, query, fragment or `=` and no random-looking path segment is an
# address, not a credential, even under a `*_URL` key (independent_review.py names its
# model endpoint that way). A Slack-style webhook hides its secret in the PATH, so a
# random run in any segment keeps it refused. Anything with `user:pw@`, `?key=` stays
# refused because those characters are not in the pattern at all.
PUBLIC_URL = re.compile(r"https?://[A-Za-z0-9.-]+(?::\d+)?(?:/[A-Za-z0-9._~/%-]*)?")


# Hosts whose URLs ARE the credential: a webhook endpoint carries its secret in the path.
_WEBHOOK_HOSTS = ("hooks.slack.com", "discordapp.com", "hooks.zapier.com",
                  "webhook.office.com")
_WEBHOOK_PATHS = (("discord.com", "/api/webhooks"), ("outlook.office.com", "/webhook"))


def _token_like(seg: str) -> bool:
    """A path segment that reads as a secret: 20+ characters, or 8+ mixing letters and
    digits. `anthropic`, `v1`, `models`, `path-1` are not."""
    if len(seg) >= 20:
        return True
    return len(seg) >= 8 and any(c.isdigit() for c in seg) and any(c.isalpha() for c in seg)


# Two narrow allow-lists for published documents, UNI-3477 (20/11/2026). CARSI evidence
# ledgers cite https://www.safeworkaustralia.gov.au/.../model-whs-regulations-1_september_2024.pdf
# under source_url. Its 41-character file name tripped the 20+ segment rule in
# _token_like, and the 17-letter host label safeworkaustralia tripped the random-run
# rule, so the gate refused grep and python3 on every ledger.
#
# No clearance by SHAPE. Two review rounds proved a shape rule admits a secret of the
# same shape: lower-case word groups cleared a grouped reset token
# (/reset-password/tqmx-vlpr-ncwe-jkhd-szfy) and a token used as a host label; a
# document-file suffix then cleared the same token written as tqmx-vlpr-ncwe-jkhd-szfy.pdf.
# Any shape a public file name can take, a generated token can take too.
#
# So clearance is by ORIGIN: PUBLIC_DOCUMENT_HOSTS is a list of exact host names, never a
# suffix or a pattern, so widening it stays a visible decision, the way
# NOT_A_CREDENTIAL_KEY is. On a listed host the token-shaped path segment rule and the
# random-run rule are skipped, because those hosts publish documents and do not put
# credentials in a path. Query strings and userinfo are still refused there, by
# PUBLIC_URL, before anything else runs. Each entry names its evidence.
#
#   www.safeworkaustralia.gov.au
#     Safe Work Australia, the national WHS regulator. CARSI's evidence ledgers cite its
#     model WHS regulations PDF; the 41-character file name and the 17-letter host label
#     each read as random, and the gate refused grep and python3 on every ledger,
#     20/11/2026 (UNI-3477). Confirmed public by the address itself, a gov.au site.
#
#   UNI-3499 (20/11/2026). The other government sites CARSI cites, spelled exactly as
#   its Hard Floor Care lesson source lists write them (data/courses/hard-floor-care/
#   v1-draft/courses-catalog.json at 4ba3109d, citation count in brackets). Each answered
#   https on 20/11/2026 (police.govt.nz with a 403 bot check). Each is a gov.au or govt.nz
#   site, so confirmed public by the address itself:
#     www.worksafe.govt.nz         WorkSafe New Zealand, the NZ WHS regulator (4)
#     www.legislation.govt.nz      NZ Parliamentary Counsel Office legislation (3)
#     www.epa.nsw.gov.au           NSW Environment Protection Authority (3)
#     www.asbestos.nsw.gov.au      NSW Government asbestos information (1)
#     www.poisonsinfo.nsw.gov.au   NSW Poisons Information Centre (1)
#     www.ird.govt.nz              NZ Inland Revenue (1)
#     www.police.govt.nz           New Zealand Police (1)
#   Left out on purpose: classic.austlii.edu.au, poisons.co.nz, www.resene.com,
#   www.tnstone.com.au and res.cloudinary.com are cited but are not government sites.
#
# Given up, stated so nobody has to discover it: a secret placed in the PATH of a URL on
# a listed host is no longer refused by this function. Every other host is judged
# exactly as before.
#
# This limit is a founder ruling, not an oversight. Three review rounds (UNI-3477) each
# found a token the clearance let through, because the address CARSI needs is refused by
# the same two rules that refuse tokens. Phill ruled on 20/11/2026, "Accept the narrower
# rule": on an exact, reviewed list of government regulator hosts, a plain https URL with
# no query string, no fragment and no user:pass@ is public. A review blocks a new entry
# added without evidence, or a change that lets a query string, fragment, userinfo or
# webhook through, not the path limit above.
PUBLIC_DOCUMENT_HOSTS = frozenset({
    "www.safeworkaustralia.gov.au",
    "www.worksafe.govt.nz",
    "www.legislation.govt.nz",
    "www.epa.nsw.gov.au",
    "www.asbestos.nsw.gov.au",
    "www.poisonsinfo.nsw.gov.au",
    "www.ird.govt.nz",
    "www.police.govt.nz",
})


def is_bare_public_url(val: str) -> bool:
    if not PUBLIC_URL.fullmatch(val):
        return False
    rest = val.split("://", 1)[1]
    host = rest.split("/", 1)[0].split(":", 1)[0].lower()
    path = "/" + rest.split("/", 1)[1].lower() if "/" in rest else ""
    if any(host == h or host.endswith("." + h) for h in _WEBHOOK_HOSTS):
        return False
    if any((host == h or host.endswith("." + h)) and path.startswith(pp)
           for h, pp in _WEBHOOK_PATHS):
        return False
    # See PUBLIC_DOCUMENT_HOSTS: an exact, listed origin, not a shape. The origin is
    # matched as written, https only, no port, lower case, so http://, :8443 and
    # WWW.SafeWorkAustralia.gov.au fall through to the ordinary rules below.
    if any(val.startswith("https://" + h + "/") for h in PUBLIC_DOCUMENT_HOSTS):
        return True
    if any(_token_like(seg) for seg in path.split("/") if seg):
        return False
    return not any(len(set(r)) >= 10 for r in RANDOM_RUN.findall(val))


# Key names that CONTAIN a credential word but carry a LABEL, never a value.
# Exact names only, never a pattern, so widening this stays a visible decision
# rather than a regex quietly drifting. Each entry names the evidence, because
# "it looked fine" is not evidence.
#
#   reviewer_session_id
#     independent_review.py writes it into EVERY reviewer report, e.g.
#     gemini-3.1-pro-preview-20260922-memory-index. The name contains SESSION and
#     the value runs past 16 chars, so this rule fired on a label and refused
#     pr_release_gate.py issue -- blocking every release receipt on this machine,
#     22/09/2026. Confirmed a label by reading a real report.
#
# This skips the KEY-NAME heuristic ONLY. VENDOR_TOKEN and the other value-shape
# rules still run over the same text, so a real token parked in this field is
# still refused. Proven by control 3 in scripts/fix-gate-reviewer-session-id.sh,
# which rolls this change back if that stops being true.
NOT_A_CREDENTIAL_KEY = frozenset({
    "reviewer" "_session_id",
    #   github_server_url
    #     ci_mirror.py maps this key to GitHub's own public base address, the same
    #     string that appears in every Actions log. 18 characters, ends in _URL, so
    #     this rule fired on a public constant and refused to run the CI mirror at
    #     all on this machine -- the tool the release gate uses to decide whether a
    #     GitHub check would fail. Confirmed public by reading the value, 23/09/2026.
    "github" "_server_url",
})

# Names where KEY is the head of a LABEL, not of a credential. Exact names only, like
# NOT_A_CREDENTIAL_KEY, but weaker: the name is read as an ADJACENT name, so the value
# still decides (looks_generated) and a generated value parked here is still refused.
#
#   filler_key
#     skills/guardian/scripts/pc-board.py writes f"{repo}:{task}" (synthex-main:TESTS)
#     into every backlog-filler job on the ops board, to stop the same filler being
#     queued twice. 18 characters and KEY as the head of the name, so the gate refused
#     reading a copy of jobs.json, 20/11/2026. Confirmed a label on the Mini by shape
#     only (3 pieces, longest 7, separators `-` and `:`, no digits), never by value.
LABEL_KEY = frozenset({"filler" "_key"})

# A DEPENDENCY NAME IS NOT A CREDENTIAL NAME (20/11/2026). JSON_SECRET reads AUTH, KEY,
# TOKEN ... anywhere in a key, so a package manifest naming google-auth-library or
# next-auth was a "JSON object holding a secret-shaped key" whenever its spec ran to 16
# characters (an npm alias, a git ref, an override reference), and grep and cat on
# RestoreAssist's package.json were refused. Both halves must hold to clear a pair:
#   the key is spelled as an npm package name (lower case, `-` `.` `~`, optional
#   @scope/; no `_`, which is how config keys are spelled), and
#   the value is a dependency spec by grammar: a semver range, npm:<pkg>@<range>,
#   $<the same key> (an overrides reference), workspace:, file:/link:/portal: with a
#   path, or github:/gitlab:/bitbucket:<owner>/<repo>[#<ref>].
# And then the value must still not look generated (a commit id after `#` set aside),
# so a token written as a prerelease tag, an alias version or a git ref is refused.
_NPM_PKG = r"(?:@[a-z0-9][a-z0-9.~-]*/)?[a-z0-9][a-z0-9.~-]*"
NPM_PACKAGE_NAME = re.compile(_NPM_PKG)
_SEMVER = (r"v?(?:\d{1,9}|[xX*])(?:\.(?:\d{1,9}|[xX*])){0,2}"
           r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
_COMPARATOR = r"(?:\^|~>?|>=|<=|>|<|=)?[ ]*" + _SEMVER
_RANGE = (_COMPARATOR + r"(?:[ ]+-[ ]+" + _SEMVER + r"|[ ]*\|\|[ ]*" + _COMPARATOR
          + r"|[ ]+" + _COMPARATOR + r")*")
DEPENDENCY_SPEC = re.compile(
    r"(?:" + _RANGE + r"|\*|latest|next"
    r"|npm:" + _NPM_PKG + r"@(?:" + _RANGE + r"|latest)"
    r"|workspace:(?:\*|\^|~|" + _RANGE + r")"
    r"|(?:file|link|portal):[A-Za-z0-9._~/@-]+"
    r"|(?:github|gitlab|bitbucket):[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+"
    r"(?:#(?:semver:" + _RANGE + r"|[A-Za-z0-9._/-]+))?)")
_COMMIT_REF = re.compile(r"#[0-9a-f]{7,40}$")


def is_dependency_spec(key: str, val: str) -> bool:
    """The key names a package and the value says which version of it to install."""
    if not NPM_PACKAGE_NAME.fullmatch(key):
        return False
    if val.startswith("$"):
        return val[1:] == key
    return (bool(DEPENDENCY_SPEC.fullmatch(val))
            and not looks_generated(_COMMIT_REF.sub("", val)))

# base64 `data:` blocks in a k8s Secret carry the value in encoded form, so no
# plaintext rule can see them. The MANIFEST shape is the evidence instead.
K8S_SECRET_DOC = re.compile(
    r"^\s*kind:\s*[\"']?Secret[\"']?\s*$", re.IGNORECASE | re.MULTILINE)

# An explicit, auditable escape hatch, the same shape gitleaks and trufflehog use.
# A fixture or a doc marks its own line and the gate skips that line. It is a marker
# someone had to write and that shows up in a diff -- unlike the silent omission that
# is this gate's whole subject.
ALLOW_MARKER = "cloud-secrets-gate:allow"

# A secret-shaped assignment: a key whose name claims to hold credential material,
# carrying a value long enough to be one. The key name alone proves nothing -- the
# value has to be plausibly live, which is what excludes documentation and CI stubs.
# Which names claim that, and when the value decides instead, is NAME RULES below.
SECRET_ASSIGN = re.compile(
    r"^[ \t]*(?:export[ \t]+)?(?P<name>[A-Za-z0-9_]*"
    r"(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN"
    r"|" + AUTH + r"|SESSION|WEBHOOK|ACCESS|BEARER|CERT)"
    r"[A-Za-z0-9_]*)[ \t]*=[ \t]*[\"']?(?P<val>[^\s\"']{16,})[\"']?[ \t]*$",
    re.MULTILINE,
)

# A value that is obviously not live. Keeps the gate off documentation, .env.example
# files and CI stubs -- an over-blocking gate gets worked around, and then it
# protects nothing. `ci-not-a-real-key` (RA-7562) is the worked example.
PLACEHOLDER = re.compile(
    r"^(?:x{3,}|y{3,}|0{6,}|1{6,}|\.{3,}|\$\{.*\}|<.*>|%.*%)$|"
    r"(?:your|my|the)[-_.]|"
    r"(?:example|sample|dummy|placeholder|changeme|change[-_]me|replace|redacted"
    r"|not[-_]a[-_]real|fake|test[-_]?only|insert|todo|tbd|xxx|abc123|foo|bar"
    r"|s3cret|password123|hunter2)",
    re.IGNORECASE,
)

# A random-looking run: 16+ word characters with at least 10 distinct ones.
RANDOM_RUN = re.compile(r"[A-Za-z0-9]{16,}")


def is_placeholder(val: str) -> bool:
    """A placeholder word clears a value only when nothing random rides along with it.

    PLACEHOLDER is a substring search, so `prod_live_abc123_ZkQmWvNxYpLrTsHdJuFg`
    was cleared by its `abc123` (review of 1d17806).
    """
    if not PLACEHOLDER.search(val):
        return False
    return not any(len(set(r)) >= 10 for r in RANDOM_RUN.findall(val))


# ---- NAME RULES: which names are credentials ------------------------------------------
# JSON_SECRET and SECRET_ASSIGN find a credential WORD anywhere in a name. Until
# 11/11/2026 that word was the whole verdict: any value of 16+ characters under it was
# "plausibly live". Two of the words are ordinary nouns as well. SESSION names a chat, a
# terminal, a login. KEY describes other things as often as it names one: a key number,
# a key file, keywords. Three refusals in the Foundation Audit of 10/11/2026 were this:
# the audit's own script (it kept the chat's ID in a variable called SESSION), an
# auditor's results file (a field called key_number) and the 2nd Brain seek script every
# session is told to run (a constant holding the NAME of an environment variable).
# Measured on 11/11/2026, names and shapes only and never a value, files refused on a
# name alone: 55 files in that audit's folder and, of tracked files, 34 in this
# repo, 69 in Pi-Dev-Ops and 52 in brain-1. The commonest name was a field called
# session_id, nearly always holding a UUID: 9,450 occurrences, 540 of them in one file.
# An over-blocking gate gets worked around, and then it protects nothing.
#
# So a matched name is sorted into two kinds, and only the second kind is new:
#
#   a credential name   the name says the value IS a credential. Every word except KEY
#                       and SESSION, exactly as before; KEY where it is the head of the
#                       name (API_KEY, SESSION_KEY, KEY_2, MASTER_KEY_PROD, apiKey); and
#                       any name where a companion word ends a word (PASSPHRASE, COOKIE,
#                       PIN, AUTH ...: KEY_PASSPHRASE, KEYPASS, SESSION_OAUTH).
#                       Verdict unchanged: any plausibly live value is refused.
#   an adjacent name    KEY or SESSION is in it but it describes something else
#                       (SESSION, SESSION_ID, key_number, KEY_FILE, keywords). The VALUE
#                       decides, by looks_generated below. Refused: a run of 16 or more
#                       letters and digits, a piece of 8 or more mixing the two, three
#                       short mixed pieces. Cleared: words, numbers, a path, a UUID,
#                       and a sentence, where a commit id or a few short labels are
#                       ordinary.
#
# Two values are cleared under any name, because neither can be a credential: a date
# and time that exists (a day its month has, an offset a clock keeps: is_timestamp), and
# the NAME of an environment variable under a name that says it is one.
#
# A refusal prints the line, and the name unless the name itself reads as generated,
# which is how a token used as a field name reads (shown_name). It never prints the
# value.
#
# What this gives up, stated here so nobody has to discover it. Under an ADJACENT name
# only, a real secret is no longer refused when it does not look generated: a passphrase
# made of words, a UUID used as a bearer token, letters alone or digits alone in runs
# shorter than 16, one or two short codes mixing the two, or more of them written into
# a sentence. Under a credential name nothing changed. The vendor-token and
# connection-string rules never consulted a name and still do not.
#
# Left alone on purpose, each still refused and each needing its own change: KEY as the
# head of a label (identity_key, STATE_KEY), *_url fields whose address is not bare, and
# a credential word inside an ordinary one (the ACCESS in networkAccess). With the names
# that really are credentials, those are the 110 of the 210 files above that this change
# does not clear.
#
# Cleared by UNI-3575, by the one AUTH fragment defined above JSON_SECRET: AUTHOR,
# AUTHORS, AUTHORITY and AUTHORITIES as a whole word or name segment (GIT_AUTHOR_NAME,
# GIT_AUTHOR_EMAIL, author_name, AUTHORITY_ID, $GIT_AUTHOR_NAME). Still refused: every
# other AUTH (AUTHORIZATION, AUTHORISATION, AUTH_TOKEN, OAUTH, X_AUTH, BASIC_AUTH,
# authHeader) and, as the safe direction, camelCase authorEmail. Assignments used to
# read only _AUTH and AUTH_, so AUTHORIZATION=value and OAUTH=value passed, and
# AUTHORIZATION_AUTHOR was refused only through its _AUTHOR (review of 3fa07874, P1).
# Now that AUTH itself excludes AUTHOR, assignments read AUTH the way JSON always did:
# every AUTH except AUTHOR and AUTHORITY is a credential word in every form.

# Every credential word except KEY and SESSION, as the two name rules spell them. Read
# without regard to case here, which can only keep a name refused.
ALWAYS_ASSIGN = re.compile(
    r"SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN"
    r"|" + AUTH + r"|WEBHOOK|ACCESS|BEARER|CERT", re.IGNORECASE)
ALWAYS_JSON = re.compile(
    r"SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN"
    r"|" + AUTH + r"|WEBHOOK|ACCESS|BEARER|CERT|_URL", re.IGNORECASE)
# After KEY, these still leave the name meaning "a key": which environment or rotation
# it belongs to, or how it is written down.
STILL_THE_KEY = frozenset(
    "PROD PRODUCTION LIVE STAGING STAGE DEV DEVELOPMENT TEST LOCAL OLD NEW CURRENT "
    "PREVIOUS PRIMARY SECONDARY BACKUP VALUE VAL DATA STRING STR CONTENT CONTENTS BODY "
    "PEM B64 BASE64 HEX BYTES RAW TEXT PLAIN PLAINTEXT ENC ENCRYPTED MATERIAL".split())
# A second word that makes the thing a credential whatever the head of the name is. It
# is read where it ENDS a word, so run together as well (KEYPASS, keystorepass,
# SESSIONAUTH), and not where it starts one: key_phrases is a list of phrases.
SECRET_COMPANION = frozenset(
    "PASSPHRASE PASSCODE PASS PWD PIN PHRASE MNEMONIC SEED COOKIE COOKIES JWT OTP "
    "TOTP AUTH".split())
# A name that says its value is the NAME of something.
POINTER_WORD = frozenset("ENV ENVVAR VAR VARIABLE NAME".split())
ENV_VAR_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
CREDENTIAL_WORD = re.compile(
    r"KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN"
    r"|" + AUTH + r"|SESSION|WEBHOOK|ACCESS|BEARER|CERT")
UUID_SHAPE = re.compile(
    r"(?<![A-Za-z0-9])[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}"
    r"-[0-9A-Fa-f]{12}(?![A-Za-z0-9])")
# 8 to 12 lower-case hex characters is how a commit id is quoted in a sentence, and it
# is read as one only there: see looks_generated.
SHORT_HEX = re.compile(r"[0-9a-f]{8,12}")
# A word as a sentence writes one, with any punctuation round it.
PLAIN_WORD = re.compile(r"[^\w\s]*[A-Za-z]{2,}[^\w\s]*")
# The frame of a whole ISO 8601 date and time of day: plain digits, and a fraction that
# stops at nanoseconds. The frame is not the test. is_timestamp below asks the calendar
# and the clock whether that instant exists, so digits standing in a timestamp's frame
# are not waved through under a credential name. The year is left open: 9999-12-31 is
# how "never expires" is written.
TIMESTAMP = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})"
    r"(?::([0-9]{2})(?:\.[0-9]{1,9})?)?"
    r"(?:Z|([+-])([0-9]{2}):?([0-9]{2}))?")
# A name longer than this is not a name anybody chose. It is judged as before and none
# of the analysis below runs on it: a megabyte "name" must not be able to stall a gate
# that runs on every Bash call.
MAX_NAME = 80
# Printed in place of a name a refusal will not print. Like a printed name it sits in
# backticks, which the shared block log (hooks/lib/block_log.py) reads as the part that
# varies, so one rule stays one line of the block report whichever name tripped it.
WITHHELD_NAME = "`[withheld: not a name anybody chose]`"


def name_words(name: str) -> list[str]:
    """apiKeyV2, API_KEY_V2 and x-api-key.v2 all read as API, KEY, V2."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", spaced)
    return [w for w in re.split(r"[^A-Za-z0-9]+", spaced.upper()) if w]


def key_is_head(ws: list[str]) -> bool:
    """KEY is what the name IS, not what it describes: KEY, API_KEYS, KEY_2 and
    MASTER_KEY_PROD, but not KEY_FILE or KEYWORDS."""
    ws = list(ws)
    while ws and (re.fullmatch(r"V?\d+", ws[-1]) or ws[-1] in STILL_THE_KEY):
        ws.pop()
    return bool(ws) and bool(re.search(r"KEYS?$", re.sub(r"\d+$", "", ws[-1])))


def name_is_credential(name: str, always: re.Pattern) -> bool:
    if always.search(name):
        return True
    ws = name_words(name)
    if (any(w.endswith(c) for w in ws for c in SECRET_COMPANION)
            or re.search(r"API_?KEY", "_".join(ws))):
        return True
    return key_is_head(ws)


def reads_as_prose(val: str) -> bool:
    """A sentence: at least three plain words with spaces between them."""
    return sum(1 for w in val.split() if PLAIN_WORD.fullmatch(w)) >= 3


def looks_generated(val: str) -> bool:
    """Made by a machine to be unguessable, as against written or assigned by a person.

    A delimited UUID is set aside first: it is how identifiers are written. Under a
    credential name it is still refused, because this function is not asked there.
    """
    pieces = [p for p in re.split(r"[^A-Za-z0-9]+", UUID_SHAPE.sub(" ", val)) if p]
    mixed = [p for p in pieces
             if any(c.isdigit() for c in p) and any(c.isalpha() for c in p)]
    # 16 characters is the length the name rules have always gone by. Here it is asked
    # of each unbroken run, whatever is in it: digits alone, or a few letters repeated.
    if any(len(p) >= 16 for p in pieces):
        return True
    # Letters and digits mixed is how a token is written, and 8 of them is enough.
    if any(len(p) >= 8 and not SHORT_HEX.fullmatch(p) for p in mixed):
        return True
    # What is left is short: a commit id (the only mixed piece of 8 or more to get this
    # far), or several pieces such as the groups of a licence key, AB12-CD34-EF56. A
    # sentence quotes a commit id and names a few versions. Standing alone, behind a
    # prefix or beside a word or two, the same characters are how a token is written.
    if any(len(p) >= 8 for p in mixed) or len(mixed) >= 3:
        return not reads_as_prose(val)
    return False


def is_timestamp(val: str) -> bool:
    """The whole value is a date and time that exists: a day that month has in that
    year, a time a clock shows, and an offset a clock keeps, which is a quarter of an
    hour at a time from 12 hours west to 14 hours east. A leap second is refused with
    the rest, since nothing here can tell whether one happened."""
    m = TIMESTAMP.fullmatch(val)
    if not m:
        return False
    year, month, day, hour, minute, second, sign, off_hours, off_minutes = m.groups()
    try:
        datetime.datetime(int(year), int(month), int(day),
                          int(hour), int(minute), int(second or 0))
    except ValueError:
        return False
    if sign is None:
        return True
    east_or_west = int(off_hours) * 60 + int(off_minutes)
    return (int(off_minutes) in (0, 15, 30, 45)
            and east_or_west <= (14 * 60 if sign == "+" else 12 * 60))


def is_credential_reference(name: str, val: str) -> bool:
    """The value is the NAME of an environment variable and the name on the left says
    so, as in a constant ENV_KEY holding SOME_SERVICE_ROLE_KEY. Both halves are
    required: an upper-snake value under DB_PASSWORD is refused, and so is anything
    that looks generated."""
    if len(val) > MAX_NAME or not POINTER_WORD.intersection(name_words(name)):
        return False
    return bool(ENV_VAR_NAME.fullmatch(val) and CREDENTIAL_WORD.search(val)
                and not looks_generated(val))


@functools.lru_cache(maxsize=1024)
def plausibly_a_credential(name: str, val: str, always: re.Pattern) -> bool:
    """What a name rule asks once placeholders are out of the way. Cached because a
    stream log repeats one pair thousands of times and this runs on every Bash call."""
    if len(name) > MAX_NAME:
        return True
    if is_timestamp(val) or is_credential_reference(name, val):
        return False
    if name.lower() in LABEL_KEY:
        return looks_generated(val)
    return name_is_credential(name, always) or looks_generated(val)


def shown_name(name: str) -> str:
    """The name is printed so a false alarm can be recognised without opening the file.
    The value never is. A token used as a JSON key is as secret as one used as a value,
    so the name is put to the test a value gets, and as it stands in the file: split at
    its changes of case first, 27 random letters read as two ordinary words. A UUID is
    withheld as well (cleared as a value, but nobody chose it), and so is a name over
    MAX_NAME and what random letters and digits split into: very short pieces, or
    digits in more than one place. The line is always printed. A name that gets here
    holds letters, digits, `_`, `.` and `-` and nothing else, because the two patterns
    that find one admit nothing else: no space, quote or line break from the file."""
    if len(name) > MAX_NAME or UUID_SHAPE.search(name) or looks_generated(name):
        return WITHHELD_NAME
    ws = name_words(name)
    with_digits = sum(1 for w in ws if any(c.isdigit() for c in w))
    if not ws or with_digits >= 2 or sum(map(len, ws)) < 3 * len(ws):
        return WITHHELD_NAME
    return "`%s`" % name


def line_of(text: str, offset: int, kept: list[int] | None) -> int:
    """The line, in the file as it is on disk, of a match found at `offset`. `kept`
    maps lines of the scanned text back to the file when marked lines were dropped."""
    index = text.count("\n", 0, offset)
    return (kept[index] if kept is not None else index) + 1


# Consumers that take a credential file WITHOUT printing it. Default-deny means this
# list is the exception, and it is short on purpose. Anything not here is refused,
# including a reader nobody has thought of yet.
NON_EMITTING = frozenset({
    "cp", "mv", "install", "chmod", "chown", "ln", "mkdir", "touch", "rm",
    "ls", "stat", "file", "wc", "test", "[", "shasum", "sha256sum", "md5", "md5sum",
    "cmp", "diff",          # report difference, not content -- see note below
    "dotenv", "direnv", "find-cred", "op",
    "git", "gitleaks", "trufflehog",
})
# `diff`/`cmp` are on that list deliberately and narrowly: `cmp` prints only a byte
# offset, and `diff` between two files the agent may not read is a comparison, not a
# dump. `diff /dev/null <secret>` WOULD print it, so /dev/null is refused as a peer
# below rather than trusted to the command name.

# Flags that hand a file to a program without printing it.
ENV_FILE_FLAG = re.compile(r"--env-file(?:=|\s)|--envfile(?:=|\s)|--dotenv(?:=|\s)")
# ...unless the same segment supplies the programme inline. `node --env-file=<store>
# -e 'console.log(process.env)'` loads every value and prints it (review of 1d17806).
INLINE_CODE_FLAG = re.compile(r"\s(?:-e|-c|-p|-r|--eval|--print|--command)(?:=|\s|$)")

# A credential store is small. Files above this are not scanned AND not cleared --
# holds_live_credentials returns None for them, and the caller treats an
# unreadable path as unknown rather than safe.
MAX_FILE_BYTES = 64 * 1024 * 1024
HOME = Path(os.environ.get("HOME") or Path.home())
AUDIT = HOME / ".claude" / "logs" / "cloud-secrets-gate.jsonl"


def audit(record: dict) -> None:
    try:
        AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    except Exception:  # noqa: BLE001 - an unwritable log never decides a call
        pass


def _exists_as(p: Path, kind: str) -> bool:
    """is_dir()/is_file() that answers False instead of raising.

    A heredoc line split on whitespace yields tokens like a 2,000-character Python
    line containing a `/`. Path.is_dir() on that raises OSError(63, 'File name too
    long') rather than returning False, and the crash failed closed on ordinary
    work: 23 GATE_ERRORs in the audit log by 24/09/2026, blocking three agents in one
    day. A name the OS cannot even look up cannot be a file holding credentials, so
    False is the true answer here, not a loosening.
    """
    try:
        return p.is_dir() if kind == "dir" else p.is_file()
    except (OSError, ValueError):
        return False


def holds_live_credentials(path: Path) -> str | None:
    """Return why this file is a credential store, or None.

    Content only. The filename is never consulted, which is what stops a sibling
    reader walking through and what keeps the gate off a memo about secrets.
    """
    try:
        if not path.is_file():
            return None
        # A credential store is small. Skipping the big ones keeps this gate off the
        # critical path of ordinary commands -- it runs on EVERY Bash call, so its own
        # latency is a cost the founder pays all day.
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            # Returning None here CLEARED the file: a token after a 5 MB pad exited 0
            # (review of 1d17806). Too large to scan is unknown, and unknown blocks.
            return f"is {size} bytes, too large to scan, so it cannot be cleared"
        # Reading only the first 256 KiB meant a credential past that offset was
        # invisible while the gate still reported a verdict on the file -- measured:
        # a DATABASE_URL at offset 262144 exited 0. A file small enough to scan is
        # scanned WHOLE; anything larger is refused a verdict above rather than
        # given a false clean one.
        with path.open("rb") as fh:
            blob = fh.read(MAX_FILE_BYTES)
    except (OSError, ValueError):
        # Cannot read it, so cannot clear it. Callers treat None as "not a
        # credential store"; an unreadable path is handled by the caller instead.
        return None

    text = blob.decode("utf-8", errors="replace")
    # Drop every line that marks itself, before any rule runs. `kept` remembers where
    # each surviving line sat, so a refusal can name the line as the file has it.
    kept = None
    if ALLOW_MARKER in text:
        lines = text.splitlines()
        kept = [i for i, l in enumerate(lines) if ALLOW_MARKER not in l]
        text = "\n".join(lines[i] for i in kept)

    hit = VENDOR_TOKEN.search(text)
    if hit:
        return f"contains a live {hit.group(0)[:12]!r}-shaped credential"

    hit = CONFIG_POSITION.search(text)
    if hit:
        return "assigns a connection string or signed token in a config position"

    for m in JSON_SECRET.finditer(text):
        key = m.group("key")
        if key.lower() in NOT_A_CREDENTIAL_KEY:
            continue
        val = m.group("val")
        if is_placeholder(val) or len(set(val)) < 5:
            continue
        if is_bare_public_url(val):
            continue
        if is_dependency_spec(key, val):
            continue
        if not plausibly_a_credential(key, val, ALWAYS_JSON):
            continue
        return ("is a JSON object holding a secret-shaped key with a live-looking value "
                f"(line {line_of(text, m.start(), kept)}, key {shown_name(key)})")

    if K8S_SECRET_DOC.search(text):
        return "is a Kubernetes Secret manifest"

    for m in SECRET_ASSIGN.finditer(text):
        name, val = m.group("name"), m.group("val")
        if is_placeholder(val):
            continue
        if len(set(val)) < 5:  # aaaaaaaa..., 00000000...
            continue
        if not plausibly_a_credential(name, val, ALWAYS_ASSIGN):
            continue
        return ("contains a secret-shaped assignment with a plausibly live value "
                f"(line {line_of(text, m.start('name'), kept)}, name {shown_name(name)})")
    return None


# A path can sit INSIDE a token rather than be one. A control showed
# `python3 -c "print(open('/path/.env').read())"` walking straight through, because
# the whole -c argument is a single token that is not itself a path. Any token is
# therefore also mined for path-shaped substrings, which covers -c, -e, --eval,
# inline awk and sed programmes, and a heredoc body, without naming any of them.
EMBEDDED_PATH = re.compile(r"(?:~|\.{0,2})/[^\s'\"();|&>]{2,}")
# THE QUOTE ENDS A QUOTED PATH, NOT WHITESPACE (UNI-3383). EMBEDDED_PATH stops at a space,
# so `open('<a b>/f')` and awk's `getline < "<a b>/f"` were read as `<a`, which is no file,
# and a credential file walked through only because its folder name had a space. A path
# that sits between a pair of quotes is mined whole first; EMBEDDED_PATH stays as the
# fallback for an unquoted path inside a word.
QUOTED_PATH = re.compile(r"(['\"])((?:~|\.{0,2})/[^'\"\n]+)\1")

# A BARE filename inside quotes -- `open('store.env')`, `readFileSync("x.json")`.
# EMBEDDED_PATH only matches tokens containing `/`, so these were invisible, and
# `cd <dir> && python3 -c "print(open('store.env').read())"` walked through. Only
# used when the command named a directory to resolve them against.
# The first form required a character before the dot, so `open('.env')` -- the most
# common credential filename there is -- never matched (review of 1d17806).
QUOTED_BARE_NAME = re.compile(r"['\"]([A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+)['\"]")


MAX_BASES = 64        # folders a command arranges for itself (cd targets, directory args)
MAX_CANDIDATES = 256  # paths one token can name (its own text, quoted/embedded paths, globs)


class TooManyToCheck(Exception):
    """More folders or paths than the gate reads. It refuses; it never truncates.

    Two review rounds of UNI-3383 found the same kind of hole: a silent cap (`[:8]`,
    then `[:32]`) let harmless items queued first push the one credential item out, so
    the gate passed a command base refused. Every cap in this gate now raises this
    instead, the way supabase_write_gate refuses past its depth and file caps.
    """


def _within(items: list, limit: int, what: str) -> list:
    if len(items) > limit:
        raise TooManyToCheck(f"the command names more than {limit} {what}, more than this "
                             "gate checks; it refuses rather than check only some of them")
    return items


def cd_targets(segments: list[list[str]], depth: int = 0) -> list[Path]:
    """Directories a command changes into, plus directories it names outright.

    `cd <dir> && cat .env` emitted credentials and exited 0, because a relative
    token was resolved against the HOOK's cwd rather than the one the command had
    arranged for itself. Directory arguments are included for the same reason
    `find <dir> -name x -exec cat {} ;` walked through: the payload's directory is
    named even when the file is not.

    The words come from _segments, the gate's one shell reader (UNI-3383). This used
    to split the raw command on whitespace, so `cd '<a b>'` named `'<a`, which is no
    folder, and `cd '<a b>' && cat .env` exited 0 only because of the space. A word
    that itself holds shell text (`sh -c "cd <dir>; ..."`) is read by the same
    reader, to the same bounded depth, so a cd inside it still counts. Where shlex
    cannot read a text (an odd quote) or the depth is spent, that text falls back to
    _loose_words, the separator-blind split this replaced, so discovery never finds
    fewer folders than it did before.

    Every cd target, at any depth, is ranked ahead of every directory argument
    before the cap, as the old reader did. Interleaving them per segment let nine
    earlier directory arguments push a later `cd <secret dir>` past the cap (review
    of 00cfa247). Duplicates are dropped first so a repeated folder cannot fill it.
    """
    cds, dirs = _cd_and_dir_targets(segments, depth)
    out: list[Path] = []
    for p in cds + dirs:
        if p not in out:
            out.append(p)
    return _within(out, MAX_BASES, "folders")


def _cd_and_dir_targets(segments: list[list[str]], depth: int) -> tuple[list[Path], list[Path]]:
    """(cd/pushd targets, directory arguments) of the segments, nested shell text included."""
    cds: list[Path] = []
    dirs: list[Path] = []
    for toks in segments:
        for i, t in enumerate(toks):
            if t in ("cd", "pushd") and i + 1 < len(toks):
                raw = os.path.expanduser(os.path.expandvars(toks[i + 1].strip("\"'")))
                p = Path(raw)
                if _exists_as(p, "dir"):
                    cds.append(p)
        for t in toks:
            cleaned = t.strip("\"'")
            if "/" in cleaned:
                raw = os.path.expanduser(os.path.expandvars(cleaned))
                p = Path(raw)
                if _exists_as(p, "dir"):
                    dirs.append(p)
        for t in toks:
            if any(ch.isspace() for ch in t):
                inner = _segments(t) if depth < 2 else []
                inner_cds, inner_dirs = _cd_and_dir_targets(inner or [_loose_words(t)], depth + 1)
                cds.extend(inner_cds)
                dirs.extend(inner_dirs)
    return cds, dirs


def _loose_words(text: str) -> list[str]:
    """Words of a text shlex cannot read: separators blanked, then a whitespace split."""
    return text.replace("&&", " ").replace(";", " ").replace("|", " ").split()


def _expand(token: str, bases: list[Path] | None = None) -> list[Path]:
    """Resolve a token to candidate paths, including globs, ~ and embedded paths."""
    if not token:
        return []
    candidates: list[str] = []
    if not token.startswith("-"):
        candidates.append(token)
    candidates.extend(m.group(2) for m in QUOTED_PATH.finditer(token))
    candidates.extend(EMBEDDED_PATH.findall(token))

    out: list[Path] = []
    for cand in candidates:
        try:
            raw = os.path.expanduser(os.path.expandvars(cand))
        except Exception:  # noqa: BLE001
            continue
        if any(ch in raw for ch in "*?["):
            try:
                matches = _glob.glob(raw)
            except Exception:  # noqa: BLE001
                # glob compiles bracket expressions through fnmatch, so a token
                # carrying a regex character class -- `[A-Za-z0-9_-]`, which any
                # command quoting a pattern has -- raises re.error here. That
                # propagated to the top-level handler, which fails closed on a
                # credential-adjacent command, so this bug BLOCKED ordinary work.
                # Caught by the gate's own fail-closed message on 2026-09-22.
                continue
            out.extend(Path(p) for p in _within(matches, MAX_CANDIDATES, "glob matches"))
        elif "/" in raw or raw.startswith("."):
            out.append(Path(raw))

        # A BARE name -- `.env`, `store.env`, the `{}` of a find -exec. It is only a
        # path relative to somewhere, so it is resolved against every directory the
        # command arranged for itself. Without this, `cd d && cat .env` and
        # `find d -name s.env -exec cat {} ;` both exited 0.
        #
        # This sits INSIDE the candidate loop deliberately. A first version ran it
        # once after the loop, reading whichever `raw` happened to survive -- which
        # raised UnboundLocalError the moment `candidates` was empty (any token
        # starting with `-` and carrying no embedded path). The gate failed closed,
        # correctly, and blocked ordinary commands until it was fixed.
        for b in (bases or ()):
            for name in [os.path.basename(raw)] + QUOTED_BARE_NAME.findall(raw):
                extra = b / name
                if _exists_as(extra, "file") and extra not in out:
                    out.append(extra)
    return _within(out, MAX_CANDIDATES, "paths in one word")


def _segments(command: str) -> list[list[str]]:
    """Split a command into argv segments across the usual shell separators."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        # shlex ends a word at `#`; bash does not (`nixpkgs#awscli` is one word). Off, so
        # nothing after a mid-word `#` is dropped unjudged (review of d8e18db).
        lexer.commenters = ""
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in {"|", "||", "&&", ";", "&", "|&", "\n"}:
            segments.append([])
        else:
            segments[-1].append(tok)
    return [s for s in segments if s]


# Launchers that run the NEXT word as the command. Every CLI rule below read only the
# first word, so `npx supabase status`, `sudo docker logs x` and `env A=1 gh auth
# token` walked past all of them (review of 05bcda0 sweep). Each launcher's own flags
# are skipped; those listed in _WRAPPER_VALUE_FLAGS also consume the next token.
_WRAPPERS = {"sudo", "env", "command", "exec", "time", "nice", "nohup", "npx", "bunx",
             "pnpx", "doas", "caffeinate", "stdbuf", "timeout", "gtimeout"}
_RUNNER_VERBS = {"npm": {"exec", "x"}, "pnpm": {"exec", "dlx"}, "yarn": {"dlx", "exec"},
                 "bun": {"x"}, "uv": {"run"}, "uvx": set(), "pipx": {"run"}}
_WRAPPER_VALUE_FLAGS = {"-u", "-g", "-p", "-n", "--user", "--group", "--package",
                        "-C", "--chdir"}


_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?")
# The same CLI installed under another name. `npx aws-cli`, `uvx awscli` and the
# compose v1 binary `docker-compose` each reached a refused printer (review of
# e86474d). The first layer and the wrapped-command layer both resolve these.
CLI_ALIASES = {
    "awscli": "aws", "aws-cli": "aws", "aws2": "aws",
    "docker-compose": "docker compose",
    "@railway/cli": "railway", "railway-cli": "railway",
    "@heroku/cli": "heroku", "heroku-cli": "heroku",
    "supabase-cli": "supabase", "@supabase/cli": "supabase",
    "@cloudflare/wrangler": "wrangler",
    "@1password/cli": "op",
    "gh-cli": "gh",
    "compose": "docker compose",
    # docker-compatible engines: same verbs, same printers (exec, logs, inspect)
    "podman": "docker", "nerdctl": "docker",
}
_EXE_SUFFIX = re.compile(r"\.(?:exe|cmd|bat|ps1)$", re.IGNORECASE)
_REGISTRY_PREFIX = re.compile(r"^(?:npm|jsr|pypi|pkg|github|gh|nixpkgs|flake):")
_PLUGIN_BINARY = re.compile(r"(kubectl|docker|podman|nerdctl|gh)[-_]([a-z][a-z0-9_-]*)")


def _canon(word: str) -> list[str]:
    """The CLI a command word runs, as the tokens cli_reason expects.

    ONE normaliser for both layers (review of 168d8c6 found three spellings the
    alias table alone missed): path -> basename, `pkg@1.2` -> `pkg`, Windows
    `aws.exe` / `aws.cmd` -> `aws`, then the alias table.
    """
    # Case-folded: macOS and Windows file systems are case-insensitive, so `AWS`,
    # `Aws.CMD` and `aws` run the same binary (review of ac79885). Backslash paths
    # are Windows paths.
    w = word.replace("\\", "/").lower()
    # A package reference names the CLI after its registry or flake prefix:
    # `nixpkgs#awscli`, `npm:aws-cli`, `jsr:x`, `pypi:awscli` (review of d8e18db).
    w = w.rsplit("#", 1)[-1]
    w = _REGISTRY_PREFIX.sub("", w)
    bare = w.rsplit("@", 1)[0] if "@" in w[1:] else w
    name = _EXE_SUFFIX.sub("", Path(bare).name)
    alias = CLI_ALIASES.get(bare) or CLI_ALIASES.get(name)
    if alias:
        return alias.split()
    # Plugin binaries: kubectl (krew), docker and gh install subcommands as their own
    # executables, `kubectl-view-secret`, `docker-compose`, `podman-compose`, `gh-foo`.
    # They are the CLI running that subcommand, so judge them as `<cli> <plugin>`.
    m = _PLUGIN_BINARY.fullmatch(name)
    if m:
        head = CLI_ALIASES.get(m.group(1), m.group(1)).split()
        return head + [m.group(2).replace("_", "-")]
    return [name]


def _word(tok: str) -> str:
    """A command word as comparisons must see it. macOS and Windows file systems are
    case-insensitive, so `Printenv`, `ENV`, `Sudo` and `Docker` run the real binaries.
    EVERY comparison of a command name goes through here (or _canon, which folds too);
    a bare `Path(tok).name` compare is the defect (review of a7448eb3)."""
    return _EXE_SUFFIX.sub("", Path(tok).name.casefold())


def _is_assignment(tok: str) -> bool:
    return "=" in tok and not tok.startswith("/") and tok.split("=")[0].isidentifier()


def _strip_wrappers(tokens: list[str]) -> list[str]:
    """The tokens from the real command onward, launchers and assignments removed."""
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        base = _word(tok)
        if _is_assignment(tok) or tok == "--":
            i += 1
            continue
        if base == "command":
            j = i + 1
            while j < n and tokens[j].startswith("-") and tokens[j] != "--":
                if tokens[j][1:2] != "-" and ("v" in tokens[j] or "V" in tokens[j]):
                    return []  # `command -v/-V/-pv aws` looks the name up; runs nothing
                j += 1
        if base in _WRAPPERS or base == "uvx":
            i += 1
            while i < n and (tokens[i].startswith("-") or _is_assignment(tokens[i])
                             or (base in {"timeout", "gtimeout"} and tokens[i][:1].isdigit())):
                i += 2 if tokens[i] in _WRAPPER_VALUE_FLAGS else 1
            continue
        if base in _RUNNER_VERBS and i + 1 < n and tokens[i + 1].casefold() in _RUNNER_VERBS[base]:
            i += 2
            while i < n and tokens[i].startswith("-"):
                i += 2 if tokens[i] in _WRAPPER_VALUE_FLAGS else 1
            continue
        break
    out = tokens[i:]
    # `python3 -m awscli ...` / `-m awscli.__main__`: the top-level package is the
    # command (reviews of e86474d and 168d8c6).
    if len(out) > 2 and _PYTHON.fullmatch(_EXE_SUFFIX.sub("", Path(out[0]).name.lower())) \
            and out[1] == "-m":
        out = [out[2].split(".", 1)[0]] + out[3:]
    if out:
        out = _canon(out[0]) + out[1:]
    return out


def _cmd_name(tokens: list[str]) -> str:
    real = _strip_wrappers(tokens)
    return _word(real[0]) if real else ""


# Global options that take their value as the NEXT token. Without this,
# `aws --profile prod sts get-caller-identity` read `prod` as the subcommand and was
# refused (review of eb5742a); `--profile=prod` worked only because it is one token.
# A misparse here can only move the subcommand onto a word the allow set does not
# name, which refuses: it cannot turn a printer into a permitted read.
_GLOBAL_VALUE_FLAGS = frozenset({
    "--profile", "--region", "--output", "--endpoint-url", "--query", "--color",
    "--context", "--kubeconfig", "--namespace", "-n", "--cluster", "--user",
    "--repo", "-R", "--hostname",
    "--app", "-a", "--config", "--org", "-o",
    "--host", "-H", "--team", "--scope", "--cwd", "--project-ref", "--workdir",
    "--account", "--vault", "--env", "-e",
    # kubectl (review of e86474d: --server/--token values read as subcommands)
    "--server", "-s", "--token", "--certificate-authority", "--client-certificate",
    "--client-key", "--as", "--as-group", "--as-uid", "--tls-server-name",
    "--request-timeout", "--cache-dir", "--password", "--username",
    # aws
    "--ca-bundle", "--cli-read-timeout", "--cli-connect-timeout",
    # vercel / doctl / fly / op / wrangler / heroku / docker
    "-t", "--access-token", "--api-url", "--local-config", "--global-config", "-A", "-Q",
    "--session", "-c", "--remote", "-r", "--log-level", "-l", "--tlscacert",
    "--tlscert", "--tlskey",
})


# A shell redirect is not an argument. shlex (punctuation_chars) gives the operator its
# own token, so `vercel --version 2>&1` arrived as `vercel --version 2 >& 1` and was
# refused as `vercel 2` (17/11/2026). The operator and its target are dropped, and an
# all-digit word right before the operator is its file descriptor. `<(`, `>(` keep their
# `(` and are not operators here, so process substitution is still judged. Limit: a
# digit argument spaced from a redirect (`vercel 2 >x ls`) is read as a descriptor; that
# can only move the subcommand onto a later word, which must itself be named to pass.
_REDIRECT_OP = re.compile(r"[<>&|]*[<>][<>&|-]*")


def _without_redirects(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if _REDIRECT_OP.fullmatch(tokens[i]):
            if out and out[-1].isdigit():
                out.pop()
            i += 2
            continue
        out.append(tokens[i])
        i += 1
    return out


def _positional(rest: list[str]) -> list[str]:
    out, skip = [], False
    for t in rest:
        if skip:
            skip = False
            continue
        if t.startswith("-"):
            skip = t in _GLOBAL_VALUE_FLAGS
            continue
        out.append(t)
    return out


def cli_reason(tokens: list[str]) -> str | None:
    """Default-deny on the vendor CLIs. The subcommand must be named to run."""
    tokens = _strip_wrappers(_without_redirects(tokens))
    name = _cmd_name(tokens)
    allow = CLI_ALLOW.get(name)
    if allow is None:
        return None

    args = _positional(tokens[1:])
    flags = " ".join(t for t in tokens[1:] if t.startswith("-"))
    sub = args[0] if args else ""

    if GH_SECRET_SUB.search(sub):
        return f"`{name} {sub}` reaches secret material"
    if not sub:
        if any(t in allow for t in tokens[1:]):
            return None
        return f"`{name}` with no named read subcommand"
    if sub not in allow:
        return (f"`{name} {sub}` is not a named read-only subcommand "
                f"(named: {', '.join(sorted(allow))})")
    # `sts` and `config` are families, not reads: `aws sts get-session-token` and
    # `kubectl config view` both print credential material (review of 1d17806). Only
    # the named member of each family is permitted.
    verb = args[1] if len(args) > 1 else ""
    if name in SUBCOMMAND_ALLOW and sub in SUBCOMMAND_ALLOW[name] \
            and verb not in SUBCOMMAND_ALLOW[name][sub]:
        return (f"`{name} {sub} {verb}` is not a named read "
                f"(named: {', '.join(sorted(SUBCOMMAND_ALLOW[name][sub]))})")
    if name == "vercel" and sub == "inspect" and any(
            t in ("-l", "--logs") or t.startswith("--logs=") for t in tokens[1:]):
        return "`vercel inspect --logs` prints build logs"
    if name == "kubectl" and K8S_SECRET_NOUN.search(" ".join(args)):
        return f"`kubectl {sub}` targets a Secret object"
    if CLI_VALUE_FLAGS.search(" " + flags):
        return (f"`{name} {sub}` is a named read, but {flags.strip()} can ask it for "
                "values rather than names")
    return None


def file_reason(segment_tokens: list[str], whole_command: str,
                bases: list[Path] | None = None) -> str | None:
    """Block when a credential FILE would be emitted, whatever reads it."""
    name = _cmd_name(segment_tokens)
    for tok in segment_tokens[1:]:
        for path in _expand(tok, bases):
            why = holds_live_credentials(path)
            if not why:
                continue
            if ENV_FILE_FLAG.search(whole_command) and not INLINE_CODE_FLAG.search(
                    " " + " ".join(segment_tokens)):
                continue  # handed to a program, not printed
            if name in NON_EMITTING:
                if name in {"diff", "cmp"} and any(
                    "/dev/null" in t for t in segment_tokens
                ):
                    return (f"`{name}` against /dev/null prints {path} in full")
                continue
            return (f"`{name}` would emit {path}, which {why}. Point the tool that "
                    "needs the value at the file instead; nothing has to read it, "
                    "you included")
    return None


# A vendor CLI named as a WORD. The first version of this test was a substring
# check, and `"op" in command` matched inside ordinary words, so any unparseable
# command containing one was refused. Two of this gate's own edits were blocked
# that way within a minute of it going live.
CLI_WORD = re.compile(r"(?:^|[\s;|&(])(?:" + "|".join(
    sorted(CLI_ALLOW, key=len, reverse=True)) + r")(?=[\s;|&)]|$)", re.IGNORECASE)


# SECOND LAYER: the first layer's own rules, applied wherever a CLI is invoked.
#
# The first layer (cli_reason) is default-deny, but it only sees the command a
# segment starts with. Round 5 of the review showed that one level of indirection
# walks past it: `bash -c 'gh auth token'`, `xargs`, `ssh host ...`, `watch`, `eval`,
# and `python3 -c "subprocess.call(['gh','auth','token'])"`. Round 6 showed that a
# hand-kept DENY list for those positions drifts from the first layer: six forms the
# first layer refused were missing from it.
#
# So there is one policy. Wherever the text names a vendor CLI followed by a
# command-shaped word, the words from there are judged by cli_reason itself. Segments whose command only prints or searches text (echo,
# printf, git, grep, rg) are skipped unless they contain a command substitution.
#
# THREAT MODEL, stated so no one reads more into this file than it gives: the gate
# stops an agent emitting a credential BY ACCIDENT. It does not stop an agent that
# sets out to evade it (string concatenation, base64, a script written to disk and
# then run). That is a conduct breach, visible in the transcript, and out of scope
# for any name-based check.
# Round 7 showed a vocabulary of "real" subcommands is a third list that drifts: aws
# has hundreds of services (lightsail, codeartifact, redshift...) and kubectl takes
# plugins (view-secret, oidc-login). So nothing is enumerated. Any command-shaped
# word after a vendor CLI name is treated as an invocation and judged by cli_reason;
# only punctuation, capitals and assignments (`op = 1`) read as prose.
_INVOCATION_WORD = re.compile(r"[a-z][a-z0-9-]*(?::[a-z0-9-]+)?")
# `=` too: `--rsh=gh auth token`, `ProxyCommand=gh auth token` (review round 16)
_EMBED_SPLIT = re.compile(r"[\s\"'`,;|&(){}\[\]$<>=!]+")  # `!`: git's `!command` helpers
_TEXT_ONLY = {"echo", "printf", "git", "grep", "egrep", "fgrep", "rg", "ag"}


# Round 15: a vendor name that is the ARGUMENT of a verb runs nothing
# (`cp compose /tmp/x`, `pip install awscli boto3`, `brew install jq
# docker-compose`). Inside one command (text between separators), a name
# after one of these verbs is skipped, unless a launcher comes between them
# (`rsync -e 'ssh host gh auth token'`). Unknown verbs are still judged, so a
# verb missing from this list over-blocks; it never lets a printer through.
# rsync and scp are NOT here: they run programs (`--rsh`, `-S`, `--rsync-path`,
# `-o ProxyCommand=`), so what follows them is judged (review round 16).
_ARG_ONLY = {"cp", "mv", "mkdir", "rmdir", "ls", "rm", "touch", "ln",
             "stat", "file", "du", "chmod", "chown", "which", "type", "whereis",
             "install", "uninstall", "add", "remove", "upgrade", "info", "search",
             # find takes paths and tests; it runs a program only after -exec,
             # -execdir, -ok or -okdir, each on _RELAUNCH (17/11/2026: a find over
             # "$G/vercel" was refused as `vercel d`, from `-type d`)
             "find"}
_RELAUNCH = _WRAPPERS | {"bash", "sh", "zsh", "dash", "ksh", "fish", "eval", "xargs",
                         "ssh", "watch", "-c", "-e", "-exec", "-execdir", "-ok", "-okdir",
                         "-o"}  # apt-get install -o Dpkg::Post-Invoke::=<command>
_CHUNK_SPLIT = re.compile(r"[;|&()`\n]+|\$\(")


# A redirect inside quoted shell text, operator and target. The word scan splits on
# `<>&`, so the target was left standing where the subcommand goes, and the scan read
# `bash -c 'vercel 2>/dev/null env pull'` as prose and let it through (17/11/2026).
# Not `<(` / `>(`: process substitution runs a command and stays judged.
_REDIRECT_TEXT = re.compile(
    r"\d*(?:&>>?|>&|<&|>>|>\||<>|<<<|<<-?|>|<)(?!\()"
    r"\s*(?:&?-|&?\d+(?![\w./])|(?:\"[^\"]*\"|'[^']*'|[^\s;|&()<>\"'])+)?")


def _embedded_in(text: str) -> str | None:
    # Judged twice, as written and with redirects removed. The second reading can only
    # add refusals: it is never used to permit what the first reading refused.
    for reading in (text, _REDIRECT_TEXT.sub(" ", text)):
        for chunk in _CHUNK_SPLIT.split(reading):
            reason = _embedded_words([w for w in _EMBED_SPLIT.split(chunk) if w])
            if reason:
                return reason
    return None


def _embedded_words(words: list[str]) -> str | None:
    as_argument = False
    for i, w in enumerate(words):
        base = _word(w)
        if base in _RELAUNCH:
            as_argument = False
        elif base in _ARG_ONLY:
            as_argument = True
        if as_argument:
            continue
        # after `-m` the word is a Python module path; its top-level package runs
        canon = _canon(w.split(".", 1)[0] if i and words[i - 1] == "-m" else w)
        name = canon[0]
        if name not in CLI_ALLOW:
            continue
        # A spelling that expands (compose -> docker compose, kubectl-view-secret
        # -> kubectl view-secret) already carries its subcommand, but it still
        # needs an argument after it: `mkdir compose` and `brew install
        # docker-compose` name the tool, they do not run it (review round 14).
        rest = _positional(words[i + 1:])
        if not rest:
            continue
        if len(canon) == 1 and not _INVOCATION_WORD.fullmatch(rest[0]):
            continue  # prose, not an invocation
        reason = cli_reason(canon + words[i + 1:i + 12])
        if reason:
            return reason + " (found inside the command, not at its start)"
    return None


_GIT_PROSE = {"-m", "--message", "--grep", "-S", "-G", "--format", "--pretty"}
# grep-family flags whose next word is a value, not the pattern
_GREP_VALUE = {"-e", "--regexp", "-f", "--file", "-A", "-B", "-C", "-m", "-g", "--glob",
               "-t", "--type", "-T", "--type-not", "-r", "--replace", "-j", "--threads"}
# flags that run a program; their presence means nothing is dropped
_GREP_EXEC = ("--pre", "--pager")


def _without_prose(tokens: list[str], real: list[str], name: str) -> list[str]:
    """`tokens` minus the words that are only text: a message or a search pattern."""
    head = tokens[:len(tokens) - len(real)]  # assignments and launchers stay judged
    out, i = head + real[:1], 1
    if name == "git":
        while i < len(real):
            t = real[i]
            if t in _GIT_PROSE or re.fullmatch(r"-[a-zA-Z]*m", t):  # -m, -am
                i += 2
                continue
            if t.split("=", 1)[0] in _GIT_PROSE and "=" in t:
                i += 1
                continue
            out.append(t)
            i += 1
        return out
    if any(t.startswith(_GREP_EXEC) for t in real):
        return tokens
    dropped = False
    while i < len(real):
        t = real[i]
        if t in {"-e", "--regexp"}:
            i += 2  # an explicit pattern
            dropped = True
            continue
        if t in _GREP_VALUE:
            out += real[i:i + 2]
            i += 2
            continue
        if not t.startswith("-") and not dropped:
            dropped = True  # the first bare word is the pattern
            i += 1
            continue
        out.append(t)
        i += 1
    return out


# A SED SUBSTITUTION'S TEXT IS DATA (20/11/2026). `sed -i '' 's/old/the supabase
# authority decides/' notes.md` was refused as `supabase authority`. sed runs a command
# only through the `e` command or flag (GNU) and writes through `w`, so an ALLOW-LIST
# of the script shape that cannot do either: one or more `[address]s<d>pattern<d>
# replacement<d>[gpiIM0-9]` joined by `;`, on one line.
#
# WHAT MAY SURROUND IT IS AN ALLOW-LIST TOO (review of ffbd4317, four P0s of one kind).
# The first form asked "does any segment RUN text?" against a list of shells and
# interpreters, and every program that list did not name (busybox sh, ash, csh, pwsh,
# make, awk, `sort --compress-program`) ran sed's output; and it blanked each s///
# word on its own, so a separate `-e e` executed the pattern space. A list of what can
# run text is never complete. So the exemption holds only when the WHOLE command is
# known inert, and _inert_pipeline is the one owner of that decision (the heredoc
# exemption below asks the same helpers):
#   * one line, and no word that expands as the shell reads it ($, backtick, parentheses:
#     `cat $(sh)` reads the pipe as its stdin and runs it);
#   * every segment passes _output_stays_on_screen, the one owner: a sed whose every
#     option is on _SED_FLAGS and whose every script is an s/// chain (no -f, no
#     --expression, no `-e e`, no -i), a filter on _SCREEN_ONLY, or tee with no file;
#     input redirections only, to a target that expands nothing; so the text is never
#     run and never written to a file.
# Anything else, including a launcher or a path as the program, keeps the old judgement.
_SED = {"sed", "gsed"}
_SED_ADDR = r"(?:\d+|\$|/(?:[^/\\\n]|\\.)*/)"
_SED_SUB = re.compile(
    r"[ \t]*(?:" + _SED_ADDR + r"(?:[ \t]*,[ \t]*" + _SED_ADDR + r")?[ \t]*)?"
    r"s([^\\\n\sA-Za-z0-9])(?:(?!\1)[^\\\n]|\\.)*\1(?:(?!\1)[^\\\n]|\\.)*\1"
    r"[gpiIM0-9]*[ \t]*")
# sed options that neither run nor read a script nor write a file: -n, -E, -r, -s, -u,
# -z in any cluster. -e is read with its script. NOT -i / --in-place, in any spelling:
# NAMED LIMIT (Codex review of fda2ae98, lead ruling 20/11/2026). `sed -i '' 's/.*/<a
# credential command>/' later-run.sh` stages a script a later, uninspected call runs,
# so text sed writes into a file stays judged, and the 12:00 `sed -i` notes.md false
# alarm that started this change is refused again. Only sed output that stays on the
# screen (_output_stays_on_screen, the one owner) is data. `w`/`W` were never on the
# allow-list: _SED_SUB's flags are [gpiIM0-9] and a `w` command is not an s/// chain.
_SED_FLAGS = re.compile(r"-[nErsuz]+")
# THE ONE SET of programs either exemption may run beside its text: filters that write
# only to stdout and run none of it. Not sort (-o FILE, --compress-program) or uniq (its
# second operand is an output file); tee only with no file (_output_stays_on_screen).
# An ALLOW-LIST: a program not named here may run or write what it reads.
_SCREEN_ONLY = frozenset({"cat", "grep", "egrep", "fgrep", "head", "tail", "wc", "cut",
                          "tr", "nl"})
_OUTPUT_OPS = frozenset({">", ">>", ">|", "&>", "&>>", "<>", ">&"})
_REDIRECTS = frozenset({">", ">>", "<", ">&", "<&", ">|", "&>", "&>>", "<>"})
_EXPANDING = frozenset("$`()")


def _is_sed_substitution(tok: str) -> bool:
    pos = 0
    while True:
        m = _SED_SUB.match(tok, pos)
        if not m:
            return False
        pos = m.end()
        if pos == len(tok):
            return True
        if tok[pos] != ";":
            return False
        pos += 1
        if pos == len(tok):
            return True


def _words_without_redirects(args: list[str], extra_ops: frozenset = frozenset()):
    """The words of a segment with each redirection and its target set aside, or None
    when any word or target can run something as the shell expands it."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if any(c in _EXPANDING for c in a):
            return None
        if a in _REDIRECTS or a in extra_ops:
            if i + 1 >= len(args) or any(c in _EXPANDING for c in args[i + 1]):
                return None
            i += 2
            continue
        if a and all(c in "<>&|" for c in a):
            return None  # an operator not on the list: `<<<`, `>>&`
        out.append(a)
        i += 1
    return out


# AN EXEMPTION MATCHES THE LITERAL PROGRAM WORD (Codex review of 2ca9428c, P0, kind K5).
# _program folded the word through _word, which strips .exe/.cmd/.bat/.ps1 and case, so
# `cat.cmd <<'EOF'` was read as cat and its body blanked. Normalising is right for the
# REFUSING rules (they may over-match) and wrong for an exemption (it must under-match).
# So an exemption compares the word byte for byte with its set: no folding, no suffix,
# no basename. A path, a wrapper (env, command, sudo...) or an assignment prefix is
# simply not on any set. The tokeniser removes quotes and backslashes, so _literal_heads
# also checks each segment's program word as TYPED (`"cat"`, `c\at`).
# NAMED LIMIT L-path-shadow: a binary literally named `cat` earlier on PATH is trusted
# as cat, exactly as on main; not introduced here.
def _program(seg: list[str]) -> str:
    """The program word exactly as tokenised; membership in a set is the whole test."""
    return seg[0] if seg else ""


def _literal_heads(text: str, segments: list[list[str]]) -> bool:
    """Every segment's program word was typed with no quote or escape: the raw words
    (shlex non-POSIX keeps quotes and backslashes) equal the tokenised ones."""
    try:
        lexer = shlex.shlex(text, posix=False, punctuation_chars=True)
        lexer.commenters = ""
        lexer.whitespace_split = True
        raw: list[list[str]] = [[]]
        for tok in lexer:
            if tok in {"|", "||", "&&", ";", "&", "|&", "\n"}:
                raw.append([])
            else:
                raw[-1].append(tok)
    except ValueError:
        return False
    raw = [s for s in raw if s]
    return len(raw) == len(segments) and all(r[0] == s[0] for r, s in zip(raw, segments))


def _output_stays_on_screen(seg: list[str], extra_ops: frozenset = frozenset()) -> bool:
    """THE ONE OWNER for both exemptions: this segment runs nothing and cannot write
    what it reads to a file. No word expands; no output redirect (2>&1 included, an
    over-block); and the program is on _SCREEN_ONLY, is tee with no file, or is a sed
    _inert_sed_segment accepts (no -i, no w, every script an s/// chain)."""
    if any(t in _OUTPUT_OPS for t in seg):
        return False
    words = _words_without_redirects(seg[1:], extra_ops)
    if words is None:
        return False
    program = _program(seg)
    if program in _SCREEN_ONLY:
        return True
    if program in _SED:
        return _inert_sed_segment(seg)
    return program == "tee" and all(w.startswith("-") and w != "-" for w in words)


def _inert_sed_segment(seg: list[str]) -> bool:
    """sed with only inert options, and every script it will run an s/// chain."""
    if _program(seg) not in _SED:
        return False
    words = _words_without_redirects(seg[1:])
    if words is None:
        return False
    scripts, implicit, options_done, i = 0, False, False, 0
    while i < len(words):
        w = words[i]
        if not options_done and w == "--":
            options_done = True
        elif not options_done and w.startswith("-") and w != "-":
            if w == "-e":
                if i + 1 >= len(words) or not _is_sed_substitution(words[i + 1]):
                    return False
                scripts += 1
                i += 1
            elif not _SED_FLAGS.fullmatch(w):
                return False  # -i, -f, --expression, -l, anything not known inert
        elif scripts == 0 and not implicit:
            # GNU sed reads the first operand as the script only when no -e is given;
            # if an -e follows, this word is a file and the -e script is checked too
            if not _is_sed_substitution(w):
                return False
            implicit = True
            scripts += 1
        i += 1
    return scripts > 0


def _inert_pipeline(command: str, segments: list[list[str]]) -> bool:
    """The whole command is sed substitutions and text filters, and runs nothing.
    One line only: _segments reads a newline as a space, so `sed ... > f` and
    `busybox sh f` on the next line would be one segment."""
    if "\n" in command or "\r" in command:
        return False
    return (bool(segments) and _literal_heads(command, segments)
            and all(_output_stays_on_screen(seg) for seg in segments))


def embedded_reason(command: str, segments: list[list[str]]) -> str | None:
    for tokens in segments:
        real = _strip_wrappers(tokens)
        name = _word(real[0]) if real else ""
        text = " ".join(tokens)
        if _inert_sed_segment(tokens) and _inert_pipeline(command, segments):
            tokens = tokens[:1] + ["_" if _is_sed_substitution(t) else t for t in tokens[1:]]
        # the splitter spaces `$(` apart, so match it with optional whitespace
        # ...and process substitution `<(`, `>(`, zsh `=(`: each runs a command, so
        # a segment carrying one is judged whole (review round 18)
        if name in _TEXT_ONLY and not re.search(r"\$\s*\(|`|[<>=]\s*\(", text):
            if name in {"echo", "printf"}:
                continue
            # git and the grep family can run programs (core.sshCommand,
            # GIT_SSH_COMMAND, submodule foreach, credential.helper=!, rg --pre),
            # so only their free text is dropped: a commit message, a search
            # pattern. Everything else is judged (review round 17).
            tokens = _without_prose(tokens, real, name)
        kept = ["_" if _is_sentence_argument(tokens, i) else t for i, t in enumerate(tokens)]
        reason = _embedded_in(" ".join(kept))
        if reason:
            if any(any(c.isspace() for c in t) for t in kept):
                reason += _QUOTED_TEXT_HINT
            return reason
    return None


# THE SENTENCE EXEMPTION (UNI-3352, designs v2 and v3). The word scan above refused a
# note that only NAMES a vendor tool, passed as one quoted argument ("Hosted services on
# Railway and Vercel are not involved"). Deciding which quoted text a program runs failed
# three times (kind K1): any program can run its argument as a command, so a deny-list
# of execution positions is never complete. So nothing is re-parsed, main's rule is
# unchanged, and ONE kind of token leaves the scan (replaced by `_`, so its neighbours
# are not joined), chosen by allow-list. All must hold:
#   1. the token right before it is a note or message flag on PROSE_FLAGS. A positional
#      argument is never exempt, whatever the program, and `--flag=value` is not either;
#   2. no shell punctuation or newline in it, so it can hold only one simple command;
#   3. a sentence: three plain words, first character an upper-case letter;
#   4. its first word is not a vendor tool, a wrapper, a runner or a launcher, and no
#      word names a vendor tool after `:` or `/` (`npm:<tool>`, `/usr/bin/<tool>`);
#   and, as a second guard only, the segment head is not a shell, a launcher, an
#   interpreter given inline code, eval, ssh, xargs, watch, tmux or screen.
# Limits: notes passed positionally, over ssh, with `--flag=`, in lower case, starting
# with a tool name or carrying shell punctuation are still refused, with the next step
# (L1); accidental emission is the threat model, and a program that runs the value of
# its own --message flag is out of scope (L2); heredoc bodies are unchanged (L3).
PROSE_FLAGS = frozenset({"--note-append", "--note", "--message", "-m", "--body",
                         "--title", "--comment", "--description", "--summary", "--reason"})
_SENTENCE_BREAKS = frozenset("$`;|&<>(){}#=\\\n")
_RUNS_ITS_ARGUMENTS = frozenset({"eval", "ssh", "xargs", "watch", "tmux", "screen"})
_QUOTED_TEXT_HINT = (
    " (quoted text in this command was read as part of a command. If it is prose, write "
    "it with the Write tool, or pass it after a note flag such as --note or --message, "
    "start it with an ordinary capitalised word and leave out shell punctuation)")
_EDGE_PUNCTUATION = ".,!?\"'"


def _names_a_tool_in_a_path(word: str) -> bool:
    """`npm:<tool>`, `/opt/bin/<tool>`: a tool spelled as a package or a path. A
    sentence names a tool by its plain name."""
    pieces = [p.strip(_EDGE_PUNCTUATION) for p in re.split(r"[:/]", word)[1:]]
    return any(_canon(p)[0] in CLI_ALLOW for p in pieces if p)


def _is_sentence_argument(tokens: list[str], i: int) -> bool:
    tok = tokens[i]
    words = tok.split()
    if len(words) < 2:
        return False
    # rule 1: the value of a note or message flag, nothing else
    if i == 0 or tokens[i - 1] not in PROSE_FLAGS:
        return False
    # head guard: a program that runs text (second line only)
    real = _strip_wrappers(tokens)
    head = _word(real[0]) if real else ""
    if head in _SHELLS or head in _RELAUNCH or head in _RUNS_ITS_ARGUMENTS:
        return False
    if _INTERP.match(head) and INLINE_CODE_FLAG.search(" " + " ".join(real[1:])):
        return False
    # rule 2: one simple command at most
    if any(c in _SENTENCE_BREAKS for c in tok):
        return False
    # rule 3: a sentence
    if not (reads_as_prose(tok) and tok[0].isalpha() and tok[0].isupper()):
        return False
    # rule 4b: no tool spelled as a package or a path
    if any(_names_a_tool_in_a_path(w) for w in words):
        return False
    # rule 4: an ordinary first word
    first = _word(words[0])
    if first in _RELAUNCH or first in _WRAPPERS or first in _RUNNER_VERBS or first == "uvx":
        return False
    stripped = _strip_wrappers(words)
    return bool(stripped) and len(stripped) >= len(words) and stripped[0] not in CLI_ALLOW


# THE ENVIRONMENT IS A CREDENTIAL STORE. Every other rule here judges a file or a vendor
# CLI, so `env`, `printenv`, `export -p`, a bare `set` and `echo $GITHUB_TOKEN` printed
# live tokens straight through the gate (hooks audit, 30/10/2026). Ordinary use stays
# open: `export FOO=bar`, `set -euo pipefail`, `env -i HOME=x cmd`, `echo $HOME`.
_SECRET_VAR_NAME = re.compile(
    r"(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|PRIVATE|API_?KEY|" + AUTH + r"|BEARER"
    r"|DSN|SIGNING|COOKIE)|(?:^|_)KEY$", re.IGNORECASE)
# `$NAME` and `${NAME...}`; `${#NAME}` (length) never matches, `${NAME:+set}` is judged below
_VAR_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)(\}|[:+\-=?#%/^,@\[]\+?)?")
_SAFE_PRINTENV = {"HOME", "PATH", "PWD", "OLDPWD", "USER", "LOGNAME", "SHELL", "LANG", "TERM",
                  "TMPDIR", "EDITOR", "HOSTNAME", "SHLVL", "TZ", "COLORTERM", "LC_ALL"}
_ENV_PRINTERS = {"export", "declare", "typeset", "readonly", "compgen"}
_ENV_ECHOERS = {"echo", "printf", "print"}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
_ENV_VALUE_FLAGS = {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}
_INTERP = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|node(?:js)?|bun|deno|ruby|perl)$")
# Reading the whole environment from inline code. A single named, non-secret key is
# ordinary (`os.environ.get("HOME")`, `os.environ["FOO"] = "1"`).
_CODE_DUMP = (
    re.compile(r"\bos\.environ\b(?!\s*(?:\[|\.get\s*\(|\.setdefault\s*\(|\.pop\s*\())"),
    re.compile(r"\bprocess\.env\b(?!\s*(?:\.[A-Za-z_]|\[))"),
    re.compile(r"(?<![A-Za-z_$])ENV\b(?!\s*(?:\[|\.fetch\b))"),   # ruby
    re.compile(r"%ENV\b"),                                            # perl
)
_CODE_KEY = re.compile(
    r"(?:os\.environ(?:\.get\s*\(|\s*\[)|os\.getenv\s*\(|process\.env(?:\.|\s*\[)|"
    r"ENV(?:\.fetch\s*\(|\s*\[))\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)")
_CODE_OUTPUT = re.compile(r"\b(?:print|puts|say|echo|write|log|dump|dumps)\b")


def _code_env_reason(text: str) -> str | None:
    if any(p.search(text) for p in _CODE_DUMP):
        return "inline code reads the whole process environment"
    if _CODE_OUTPUT.search(text):
        for m in _CODE_KEY.finditer(text):
            if _SECRET_VAR_NAME.search(m.group(1)):
                return f"inline code prints the secret-shaped variable {m.group(1)}"
    return None


def env_dump_reason(tokens: list[str], command: str = "") -> str | None:
    """Why this segment would print the environment, or None."""
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        base = _word(tok)
        if _is_assignment(tok) or tok == "--":
            i += 1
        elif base == "env":
            i += 1
            while i < n and (tokens[i].startswith("-") or _is_assignment(tokens[i])):
                flag = tokens[i]
                i += 1
                if flag in _ENV_VALUE_FLAGS and i < n:
                    if flag in {"-S", "--split-string"}:
                        try:
                            tokens = tokens[:i] + shlex.split(tokens[i]) + tokens[i + 1:]
                            n = len(tokens)
                        except ValueError:
                            return "`env -S` with an unparseable string"
                    else:
                        i += 1
            if i >= n:
                return "`env` with no command prints the whole environment"
        elif base in _WRAPPERS:
            i += 1
            while i < n and (tokens[i].startswith("-") or _is_assignment(tokens[i])
                             or (base in {"timeout", "gtimeout"} and tokens[i][:1].isdigit())):
                i += 2 if tokens[i] in _WRAPPER_VALUE_FLAGS else 1
        else:
            break
    if i >= n:
        return None
    real = tokens[i:]
    name = _word(real[0])
    args = real[1:]
    plain = [a for a in args if not a.startswith("-")]
    if any(re.search(r"/proc/[^/\s]+/environ", a) for a in real):
        return "reads a process's environment from /proc"
    if name == "printenv":
        bad = [a for a in plain if a not in _SAFE_PRINTENV]
        if not plain or bad:
            return "`printenv` prints environment values"
    elif name == "set" and not args:
        return "a bare `set` prints every shell variable"
    elif name in _ENV_PRINTERS:
        if not plain or "-p" in args:
            return f"`{name}` with no assignment prints the environment"
    elif name in _ENV_ECHOERS:
        for a in args:
            for m in _VAR_REF.finditer(a):
                if _SECRET_VAR_NAME.search(m.group(1)) and (m.group(2) or "") not in {":+", "+"} \
                        and not (m.group(2) or "").endswith("+"):
                    return f"`{name}` prints the secret-shaped variable {m.group(1)}"
    elif name in _SHELLS:
        for j, a in enumerate(args[:-1]):
            if a == "-c" or (a.startswith("-") and not a.startswith("--") and a.endswith("c")):
                reason = env_reason_for_command(args[j + 1])
                if reason:
                    return reason
    elif _INTERP.match(name):
        rest = " ".join(args)
        stdin_script = ("-" in args or not plain) and "<<" in command
        if INLINE_CODE_FLAG.search(" " + rest) or stdin_script:
            return _code_env_reason(command if stdin_script else rest)
    return None


def env_reason_for_command(command: str) -> str | None:
    for tokens in _segments(command):
        reason = env_dump_reason(tokens, command)
        if reason:
            return reason
    return None


def bash_reason(command: str) -> str | None:
    try:
        reason = _bash_reason(command)
        if reason is None and "\\" in command:
            # shlex treats `\` as an escape, so `C:\tools\aws.exe` reached _canon as
            # `C:toolsaws.exe` (review of e95d8d4). Judge the command a second time with
            # backslashes read as Windows path separators; this can only add refusals.
            reason = _bash_reason(command.replace("\\", "/"))
    except TooManyToCheck as exc:
        return str(exc)
    return reason


# Heredoc bodies were judged exactly like any other command text. Making a cat/tee body
# inert was tried here and reverted: it let a credential command (and write-then-run)
# through, and every redirect form after the delimiter had to be chased.
#
# A QUOTED-DELIMITER BODY GIVEN TO A DATA CONSUMER IS DATA (20/11/2026). `cat >> notes
# <<'EOF'` with "the Supabase read-only query_logs tool" in it was refused as
# `supabase read-only`. With a quoted delimiter the shell expands nothing in the body,
# and cat or tee only copy it. This gate does not decide that again: it asks the
# supabase write gate, whose split_heredocs is the one owner of "who consumes this
# body" (a shell or a pipe into one keeps the body; an interpreter's body comes back
# separately and is judged here as before; only a KNOWN data consumer's body is
# blanked). This gate adds only refusals to use it at all: any unquoted delimiter
# (its body expands $VAR and $( )), a marker line holding a quote, backslash, `#`, `$`
# or backtick before `<<` (a marker that may sit inside quotes), process substitution
# anywhere, a heredoc owned by anything but cat or tee, and any segment that is not a
# text filter (see below). If that module cannot load, nothing is blanked: the old
# over-block, never a pass.
_QUOTED_HEREDOC_HINT = re.compile(r"<<-?\s*['\"]")
_HEREDOC_OWNER: list = []
_HEREDOC_OPS = frozenset({"<<"})  # `<<<` is a here-string: its next LINE is a command
_HEREDOC_DATA = frozenset({"cat", "tee"})


def _heredoc_owner():
    """supabase_write_gate.py beside this file, loaded once, by path."""
    if not _HEREDOC_OWNER:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.realpath(__file__)),
                            "supabase_write_gate.py")
        spec = importlib.util.spec_from_file_location("_cloud_gate_heredoc_owner", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _HEREDOC_OWNER.append(mod)
    return _HEREDOC_OWNER[0]


def _data_heredocs_blanked(command: str) -> str:
    if "<<" not in command or not _QUOTED_HEREDOC_HINT.search(command):
        return command
    if re.search(r"[<>=]\(", command):  # zsh =( ) as well (review of ffbd4317)
        return command
    try:
        owner = _heredoc_owner()
        marks = list(owner.HEREDOC.finditer(command))
        if not marks:
            return command
        for m in marks:
            if not m.group(1):
                return command
            prefix = command[command.rfind("\n", 0, m.start()) + 1:m.start()]
            if any(c in prefix for c in "'\"\\#$`"):
                return command
        shell, foreign = owner.split_heredocs(command)
        if foreign:
            return command  # an interpreter owns a body: judge the command as written
        blanked = list(owner.HEREDOC.finditer(shell))
        if not blanked or any(m.group(3) for m in blanked):
            return command  # some body was kept: judge the command as written
        # each heredoc as its marker line alone, so a terminator is not read as a program
        lines = owner.HEREDOC.sub(lambda m: m.group(0).split("\n", 1)[0], shell)
    except Exception:  # noqa: BLE001 -- unknown keeps the body judged
        return command
    # WHAT ELSE THE COMMAND DOES IS AN ALLOW-LIST (review of ffbd4317). The first form
    # kept the body only when some segment was on a list of programs that RUN text, and
    # `busybox sh f`, `ash f`, `pwsh -File f`, `make` and `awk -f f` after the
    # terminator each ran the body that had been blanked; split_heredocs also blanks for
    # mail, patch, git and the rest of its DATA_CONSUMERS. Now every segment on every
    # line must be a text filter the sed exemption also accepts (_output_stays_on_screen, the
    # one owner), and the segment that owns a heredoc must be cat or tee. Line by line:
    # _segments reads a newline as a space. A line that cannot be tokenised is unknown,
    # and unknown keeps the body.
    # AND THE BODY MUST NOT PERSIST (Codex review of fda2ae98, P0; lead ruling). `cat >
    # later-run.sh <<'EOF'` with a credential command in it staged a script that a later
    # `sh later-run.sh` runs, and this gate never inspects a script it is asked to run.
    # So the body is data only when nothing in the command can write it to a file:
    # _output_stays_on_screen, below, is the one owner of that.
    for line in lines.split("\n"):
        if not line.strip():
            continue
        parsed = _segments(line)
        if not parsed or not _literal_heads(line, parsed):
            return command
        for seg in parsed:
            if not _output_stays_on_screen(seg, _HEREDOC_OPS):
                return command
            if "<<" in seg and _program(seg) not in _HEREDOC_DATA:
                return command
    return shell


def _bash_reason(command: str) -> str | None:
    if not command.strip():
        return None
    command = _data_heredocs_blanked(command)
    segments = _segments(command)
    tokenised = bool(segments)
    if not segments:
        # shlex failed, which is a statement about QUOTING, not about intent -- a
        # heredoc carrying a script is unparseable and completely ordinary. The
        # supabase gate's "unparseable means denied" rule is right for a SQL
        # statement, where the text IS the thing being judged; here the text is a
        # shell programme and refusing all of them makes the terminal unusable, so
        # fall back to a whitespace split and apply the same rules to it. A naive
        # split still finds `cat /path/.env` and `railway variables`.
        segments = [command.split()]
        if CLI_WORD.search(command) and not any(segments[0]):
            return ("command could not be tokenised and names a credential CLI, "
                    "so a credential read cannot be told from an ordinary one")
    # After the fallback, so an untokenisable command still keeps the folders it names.
    bases = cd_targets(segments if tokenised else [_loose_words(command)])
    for tokens in segments:
        reason = cli_reason(tokens)
        if reason:
            return reason
        reason = env_dump_reason(tokens, command)
        if reason:
            return reason
        reason = file_reason(tokens, command, bases)
        if reason:
            return reason
    return embedded_reason(command, segments)


# What every refusal ends with. Three plain cases, because an agent told only "blocked"
# reaches for the next tool, and the next tool is how the leak this gate exists for
# happened. The third case replaced advice to add an entry "to the allowlist in this
# file", which on an installed machine means editing the live hook in place.
NEXT_STEP = (
    "What to do next:\n"
    "  1. You need the secret itself: do not read it. Give the file or the store to\n"
    "     the tool that needs it, so the value never enters this conversation. To\n"
    "     find WHERE a credential lives without printing it, run\n"
    "     `~/.claude/bin/find-cred <service>`.\n"
    "  2. You need facts about a file, not its contents: `ls`, `stat`, `wc` and\n"
    "     `shasum` are allowed on it.\n"
    "  3. This is a false alarm and nothing named above is a credential: do not retry\n"
    "     through another tool or a reworded command. Report the file, and the line\n"
    "     and name when they are shown above. The rule is changed by a pull request\n"
    "     to hooks/PreToolUse/cloud_secrets_gate.py in CleanExpo/skills-library, with\n"
    "     a test, and never by editing the installed copy. For a tool that is not on\n"
    "     a read allowlist, the evidence is ONE real response confirmed to carry no\n"
    "     config.\n"
)


def block(reason: str, tool: str) -> int:
    audit({"decision": "BLOCK", "tool": tool, "reason": reason})
    sys.stderr.write(
        f"Cloud secrets gate BLOCKED: {reason}\n"
        f"  tool: {tool}\n\n"
        + NEXT_STEP +
        "\nWhy it is strict: this gate is default-deny. It permits a named set and\n"
        "refuses everything else, including tools and readers nobody has thought of\n"
        "yet. It is not hunting for dangerous names -- that is the design that leaked\n"
        "~40 live credentials on 2026-09-20 when a sibling tool went unnamed.\n"
    )
    return 2


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.stderr.write("Cloud secrets gate BLOCKED: malformed hook payload\n")
        return 2
    if not isinstance(payload, dict):
        sys.stderr.write("Cloud secrets gate BLOCKED: hook payload is not an object\n")
        return 2

    tool = str(payload.get("tool_name") or payload.get("tool") or "")

    if tool == "Bash":
        command = str((payload.get("tool_input") or {}).get("command", ""))
        try:
            reason = bash_reason(command)
        except Exception as exc:  # noqa: BLE001
            # Deliberately NOT a blanket fail-closed. This branch sees every Bash
            # command, so a bug here that exits 2 blocks the terminal itself -- a
            # self-inflicted outage worse than the risk. Fail closed only when the
            # command is credential-adjacent, and never silently.
            # Word match, not substring: `any(v in command ...)` found "op" inside
            # ordinary words, so nearly every crash counted as adjacent and blocked.
            adjacent = bool(CLI_WORD.search(command)) or ".env" in command
            audit({"decision": "GATE_ERROR", "tool": tool,
                   "error": repr(exc), "adjacent": adjacent})
            sys.stderr.write(
                f"Cloud secrets gate DID NOT RUN on this command ({type(exc).__name__}). "
                + ("Blocking: it touches a credential surface.\n" if adjacent
                   else "Permitting: it names no credential surface.\n"))
            return 2 if adjacent else 0
        if reason:
            return block(reason, tool)
        return 0

    # The Read tool reaches a credential file without a shell, so gating `cat` and
    # leaving this open would be the same one-transport mistake the docstring is
    # about: an agent refused at `cat` reaches for Read next. Same content check,
    # and no NON_EMITTING exception, because Read exists only to emit.
    if tool in {"Read", "NotebookRead"}:
        target = str((payload.get("tool_input") or {}).get("file_path", ""))
        if target:
            try:
                paths = _expand(target)
            except TooManyToCheck as exc:
                return block(str(exc), tool)
            for path in paths:
                why = holds_live_credentials(path)
                if why:
                    return block(f"reading {path}, which {why}", tool)
        return 0

    # Matching was case-SENSITIVE, so `mcp__Railway__list_variables` matched no
    # surface and fell through to `return 0  # not ours` -- a non-allowlisted tool
    # PERMITTED by a capital letter. Default-deny that can be skipped by spelling
    # is not default-deny. Compared case-folded now.
    lowered = tool.lower()
    for prefix, allow, vendor in MCP_SURFACES:
        if not lowered.startswith(prefix):
            continue
        bare = lowered[len(prefix):]
        if bare in allow:
            return 0
        known = UNVERIFIED.get(tool)
        detail = f": {known}" if known else ""
        return block(
            f"`{bare}` is not on the verified read allowlist for {vendor}{detail}",
            tool,
        )

    return 0  # not ours


# ONE GUARD FOR THE CLASS. Claude Code blocks a PreToolUse call on exit 2 and treats
# every other non-zero exit as a NON-BLOCKING error, so the tool runs. An uncaught
# traceback in a gate is therefore not a crash, it is a silent approval. Three
# properties are load-bearing, all three ported from supabase_write_gate.py where
# this shape was closed over three review rounds: main() is called INSIDE the guard;
# the explaining write is itself wrapped, because printing to a broken stderr raised
# out of the handler whose whole job is catching exceptions; and the exit goes
# through os._exit, because sys.exit runs interpreter shutdown and a stream that
# fails to flush there changes the status to 120 -- non-2 by another route.
try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == "__main__":
    try:
        _code = run_logged("cloud_secrets_gate", main)
    except BaseException as _exc:  # noqa: BLE001 - deliberate, see above
        _code = _exc.code if isinstance(_exc, SystemExit) else None
        try:
            sys.stderr.write(
                "cloud-secrets-gate: BLOCKED - the gate failed to run ("
                + type(_exc).__name__ + ": " + str(_exc) + "). A gate that could "
                "not run has not granted consent.\n")
        except BaseException:
            pass  # a gate that cannot explain itself still has to block
    _status = 0 if _code == 0 else 2
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.flush()
        except BaseException:
            pass
    os._exit(_status)
