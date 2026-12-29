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

OPTION: --environment-only
    Judges a Bash command by env_dump_reason alone: an environment, a secret-shaped variable
    or a job's variables printed. Vendor CLIs and credential files over Bash are then NOT
    judged. Only that exact single argument does this; anything else is the full gate. Read
    and MCP calls are always judged in full.

EXIT CODES: 0 = permit, 2 = block (stderr is shown to the agent).
"""

from __future__ import annotations

import ast
import datetime
import functools
import glob as _glob
import json
import os
import re
import struct
import shlex
import sys
import threading
import time
from pathlib import Path

ENVIRONMENT_ONLY = False   # set in the __main__ guard alone, from the exact option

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
# Where a name is FOUND (JSON_SECRET, SECRET_ASSIGN), every AUTH is read, AUTHOR
# included; where a name is CALLED a credential (ALWAYS_*, CREDENTIAL_WORD), AUTH above is
# used. So an author name is an ADJACENT name (NAME RULES below): found, and then the
# value decides. UNI-3575 used AUTH in the finders too, so an author name was never found
# and a token under GIT_AUTHOR_EMAIL walked through (UNI-3591).
AUTH_FOUND = r"AUTH"

# Credential stores are frequently JSON in this estate -- MCP configs, docker
# config.json, service-account files, k8s Secret manifests. SECRET_ASSIGN and
# CONFIG_POSITION both require shell/dotenv `KEY=value` shape, so every one of
# those read as clean: a file holding
# {"OP_SERVICE_ACCOUNT_TOKEN": "ops_..."} exited 0 while the same value in
# dotenv form exited 2. Same secret, same file, different punctuation.
JSON_SECRET = re.compile(
    r'"(?P<key>[A-Za-z0-9_.-]*'
    r'(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|SIGNING|SALT|DSN'
    r'|' + AUTH_FOUND + r'|SESSION|WEBHOOK|ACCESS|BEARER|CERT|_URL)'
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
    r"|" + AUTH_FOUND + r"|SESSION|WEBHOOK|ACCESS|BEARER|CERT)"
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
    was cleared by its `abc123` (review of 1d17806). A 16-character run was the only
    random shape asked about, so `example-Qz7pVn4L-Rx8Ta6Yc` (two 8-character mixed
    pieces) was cleared under every credential name; looks_generated, the one test of a
    generated value, is asked as well (UNI-3591 review).
    """
    if not PLACEHOLDER.search(val):
        return False
    if looks_generated(val):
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
# Four values are cleared under any name, because none can be a credential: a date and
# time that exists (a day its month has, an offset a clock keeps: is_timestamp), the NAME
# of an environment variable under a name that says it is one, and two that package files
# hold (UNI-3678): a version range (is_version_range) and a name that refers to itself
# (is_self_reference).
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
#
# Narrowed by UNI-3591: AUTHOR and AUTHORITY are no longer cleared whatever they hold.
# The finders read them (AUTH_FOUND), the credential words do not (AUTH), so an author
# name is the third ADJACENT kind beside KEY and SESSION: a name, an address or a sentence
# under it is cleared; a value that looks generated is refused, as under SESSION_ID.
# tests/test_cloud_secrets_gate_shipped.py runs every shipped script through this hook,
# so a rule that refuses one of our own scripts fails CI before it can stop the estate.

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


# PACKAGE FILES (UNI-3678, 28/12/2026). `js-tokens` holds the word TOKEN and
# `google-auth-library` the word AUTH, so every package-lock.json carrying the range
# "^3.0.0 || ^4.0.0" and every RestoreAssist package.json was refused as a live credential.
# The package NAMES are not listed: the next one would be refused too, and a real key under a
# listed name would pass. What cannot be a credential is the VALUE.
#
# Each comparator needs an operator and three numbers of one to three digits, so a dotted
# number code on its own is not a range. At most eight, and no prerelease or build suffix:
# free text in a suffix could be anything. ASCII digits only.
_COMPARATOR = r"(?:[~^=]|[<>]=?)[0-9]{1,3}(?:\.[0-9]{1,3}){2}"
VERSION_RANGE = re.compile(_COMPARATOR + r"(?:(?: \|\| | )" + _COMPARATOR + r"){1,7}")


def is_version_range(val: str) -> bool:
    return bool(VERSION_RANGE.fullmatch(val))


def is_self_reference(name: str, val: str) -> bool:
    """npm's override form: the value is a dollar sign and the very name beside it, so it says
    nothing the name does not. Any other name after the dollar sign is not cleared, nor is a
    name that itself reads as generated: a key pasted in as a name is still a key."""
    return val == "$" + name and not looks_generated(name)


# The label the Claude and Codex handoff gives a chat (Pi-Dev-Ops .handoff/PROTOCOL.md and its
# two mailbox files): a fixed prefix and the first eight characters of the chat's UUID. One such
# line in each file refused 189 calls in three days. The two prefixes are listed exactly, the
# way PUBLIC_DOCUMENT_HOSTS is, because a rule for "words, then hex" would admit a hand-made
# key of that shape. Asked only under the three names those files use, never under a credential
# name. A new prefix or name is refused until somebody lists it.
HANDOFF_LABEL = re.compile(r"codex-(?:thread|messiah)-[0-9a-f]{8}")
HANDOFF_NAMES = frozenset({"session", "from_session", "to_session"})


# AUTHOR NAMES: AN ALLOW-LIST, NOT looks_generated (UNI-3591). Two review rounds each
# found a generated value that looks_generated, a list of token shapes, does not name:
# a token behind a placeholder word, then QZAP-HRFK-MJDC-WTLV. A list of shapes to refuse
# can always miss one. So under a name whose only credential-looking word is AUTHOR,
# AUTHORS, AUTHORITY or AUTHORITIES, a value is cleared only when it is one of the two
# things an author field holds, and refused otherwise, as before UNI-3575:
#   an email address  whose local part does not look generated and whose domain labels are
#                     plain (a long lower-case word such as engineeringdivision is plain)
#   a person's name   two to five words separated by single spaces, each a capitalised
#                     word with a vowel (McGurk, O'Neil, Smith-Jones), an initial, or a
#                     version number
#   a label           lower-case words of 2 to 15 letters joined by - or _, each with a
#                     vowel: what an AUTHORITY field holds (nonmutating-only)
# A value under 16 characters is never matched at all (pr-release-gate).
# Named limit, accepted on purpose: a value written by hand to look like one of these
# (qzap-mojo-tika-lune) is cleared. Generated credentials carry digits or capitals, or a
# vowel-less group, and none of those is in the list; QZAP-HRFK-MJDC-WTLV is refused.
AUTHOR_WORD = re.compile(r"AUTHOR(?:S|ITY|ITIES)?(?![A-Za-z])", re.IGNORECASE)
CREDENTIAL_WORD_ANY_CASE = re.compile(CREDENTIAL_WORD.pattern, re.IGNORECASE)
EMAIL_SHAPE = re.compile(
    r"(?P<local>[A-Za-z0-9._%+-]{1,64})@(?P<domain>localhost|(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,24})")
NAME_WORD = re.compile(r"[A-Z][a-z]*(?:[A-Z][a-z]+)?(?:['-][A-Z]?[a-z]+)*|[A-Z]\.|[0-9]+(?:\.[0-9]+)*")
LABEL_SHAPE = re.compile(r"[a-z]{2,15}(?:[-_][a-z]{2,15})*")
# One piece of an author address (split at . _ + -): a lower-case word with at most a
# two-digit suffix (mail2), digits alone (a GitHub noreply id), or, before the @ only, a
# capitalised name (Phill, McGurk). At most one piece in the address may mix letters and
# digits. Pieces that mix case and digits (Ab12.Cd34.Ef56) are refused (UNI-3591 ruled round).
ADDRESS_PIECE = re.compile(r"[a-z]+[0-9]{0,2}|[0-9]+")
LOCAL_NAME_PIECE = re.compile(r"[A-Z][a-z]+(?:[A-Z][a-z]+)?")


def is_author_only_name(name: str) -> bool:
    """AUTHOR (or AUTHORITY ...) is in the name and no credential word is."""
    return bool(AUTHOR_WORD.search(name)) and not CREDENTIAL_WORD_ANY_CASE.search(name)


def is_author_value(val: str) -> bool:
    m = EMAIL_SHAPE.fullmatch(val)
    if m:
        local = [x for x in re.split(r"[._+-]", m.group("local")) if x]
        domain = [x for x in re.split(r"[.-]", m.group("domain")) if x]
        pieces_ok = (all(ADDRESS_PIECE.fullmatch(x) or LOCAL_NAME_PIECE.fullmatch(x)
                         for x in local)
                     and all(ADDRESS_PIECE.fullmatch(x) for x in domain))
        mixed = sum(1 for x in local + domain if re.fullmatch(r"[a-z]+[0-9]+", x))
        # looks_generated asked of every piece holding a digit or a capital, not the
        # local part alone: a generated domain label (xqzvtrplm12) passed (UNI-3591,
        # approved extra round). Lower-case letters alone are a word such as
        # engineeringdivision; a letter-only code is the named limit UNI-3593.
        return (pieces_ok and mixed <= 1 and not looks_generated(m.group("local"))
                and not any(looks_generated(x) for x in local + domain
                            if re.search(r"[0-9A-Z]", x)))
    if LABEL_SHAPE.fullmatch(val):
        return all(re.search(r"[aeiouy]", w) for w in re.split(r"[-_]", val))
    words = val.split(" ")
    return (2 <= len(words) <= 5 and all(NAME_WORD.fullmatch(w) for w in words)
            and all(re.search(r"[aeiouyAEIOUY]", w) for w in words if len(w) > 2
                    and w[0].isalpha()))


def cleared_as_placeholder(name: str, val: str) -> bool:
    """The placeholder shortcut, asked before any name rule. Under an author name the
    allow-list is the only judge, so a placeholder word (an @example.com address) does not
    clear a value the allow-list refuses (UNI-3591 ruled round: Ab12.Cd34@example.com)."""
    return is_placeholder(val) and not is_author_only_name(name)


@functools.lru_cache(maxsize=1024)
def plausibly_a_credential(name: str, val: str, always: re.Pattern) -> bool:
    """What a name rule asks once placeholders are out of the way. Cached because a
    stream log repeats one pair thousands of times and this runs on every Bash call."""
    if len(name) > MAX_NAME:
        return True
    if is_timestamp(val) or is_credential_reference(name, val):
        return False
    if is_version_range(val) or is_self_reference(name, val):
        return False
    if is_author_only_name(name):
        return not is_author_value(val)
    return name_is_credential(name, always) or (
        looks_generated(val) and not (name in HANDOFF_NAMES and HANDOFF_LABEL.fullmatch(val)))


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

# Flags that hand a file to a program without printing it. They excuse only the file
# that is the flag's own value, and only for a program that loads such a file...
ENV_FILE_FLAG = re.compile(r"--env-file(?:=|\s)|--envfile(?:=|\s)|--dotenv(?:=|\s)")
# ...unless the same segment supplies the programme inline. `node --env-file=<store>
# -e 'console.log(process.env)'` loads every value and prints it (review of 1d17806).
INLINE_CODE_FLAG = re.compile(r"\s(?:-e|-c|-p|-r|--eval|--print|--command)(?:=|\s|$)")
ENV_FILE_WORD = re.compile(r"--(?:env-file|envfile|dotenv)(=.*)?", re.DOTALL)
# Programs that LOAD an env file. Allow-list: `cat --env-file=x <store>` printed the
# store because the flag excused every file beside it (UNI-3670).
ENV_FILE_LOADERS = frozenset({
    "node", "nodejs", "bun", "deno", "tsx", "ts-node", "nodemon", "vite", "next",
    "npm", "pnpm", "yarn", "vitest", "jest", "playwright", "docker", "podman",
    "nerdctl", "uv", "uvx", "uvicorn", "gunicorn", "celery", "flask", "pytest",
    "wrangler", "supabase", "vercel", "railway", "netlify", "fly", "flyctl", "pm2", "act",
    "just", "task", "make", "turbo", "nx", "go", "cargo", "dotnet", "ruby", "php", "op",
    "dotenv", "dotenvx", "trigger", "trigger.dev", "bash", "sh", "zsh", "dash", "ksh",
    "python", "python3",
})
SCRIPT_NAME = re.compile(r".+\.(?:py|sh|js|mjs|cjs|ts)|python\d+(?:\.\d+)?")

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


# COMPILED PROGRAMS ARE NOT CONFIG FILES (UNI-4056). The content scan below reads a file as text.
# A vendor CLI that must recognise its own token formats carries them as strings (the GitHub CLI
# holds `gho_` patterns, so a grep of it was refused as a live credential on 17/12/2026), and a
# 329 MB program was refused as "too large to scan" when an ssh command merely named it. Both
# are one kind: a program was judged as if it were a settings file. A Mach-O or ELF executable
# is a program; grep prints only "Binary file matches" for it, and nothing is emitted as text.
#
# The test is the file's own header, read and checked, never its name or its mode bits, and a
# magic number alone does not count: Java class files share the fat Mach-O magic, and a text file
# that merely starts with the four bytes must still be scanned. Named limit: a file built to start
# with a valid executable header and carry a credential after it reads as a program. This gate
# stops accidents, not an agent that sets out to evade it (see the threat model above), and the
# only way to place such a file is to have had the credential already.
_MACHO_THIN = {b"\xfe\xed\xfa\xce": (">", 28), b"\xfe\xed\xfa\xcf": (">", 32),
               b"\xce\xfa\xed\xfe": ("<", 28), b"\xcf\xfa\xed\xfe": ("<", 32)}
# executable, preload executable, dylib, bundle, dylib stub, dSYM, kext
_MACHO_PROGRAM_TYPES = frozenset({2, 6, 7, 8, 9, 10, 11})


# Largest header any check needs: a fat table of the most slices (16) in the wide form (32 bytes each)
# after its 8-byte start. Derived from the same numbers _macho_fat accepts, so they cannot drift apart.
_FAT_MAX_SLICES, _FAT_WIDE_ENTRY = 16, 32
_HEADER_READ = 8 + _FAT_MAX_SLICES * _FAT_WIDE_ENTRY


def _macho_thin(head: bytes, size: int) -> bool:
    spec = _MACHO_THIN.get(head[:4])
    if spec is None or len(head) < spec[1]:
        return False
    order, header_size = spec
    filetype, ncmds, sizeofcmds = struct.unpack(order + "III", head[12:24])
    return (filetype in _MACHO_PROGRAM_TYPES and 1 <= ncmds <= 4096
            and ncmds * 8 <= sizeofcmds and header_size + sizeofcmds <= size)


def _macho_fat(fh, head: bytes, size: int) -> bool:
    if head[:4] not in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf") or len(head) < 8:
        return False
    wide = head[3] == 0xBF
    count = struct.unpack(">I", head[4:8])[0]
    step = _FAT_WIDE_ENTRY if wide else 20
    if not 1 <= count <= _FAT_MAX_SLICES or len(head) < 8 + count * step:
        return False
    for n in range(count):
        entry = head[8 + n * step: 8 + (n + 1) * step]
        if wide:
            offset, length = struct.unpack(">QQ", entry[8:24])
        else:
            offset, length = struct.unpack(">II", entry[8:16])
        if length < 32 or offset + length > size:
            return False
        fh.seek(offset)
        inner = fh.read(64)
        if not _macho_thin(inner, length):
            return False
    return True


def _elf(head: bytes, size: int) -> bool:
    if len(head) < 64 or head[:4] != b"\x7fELF" or head[4] not in (1, 2) or head[5] not in (1, 2) \
            or head[6] != 1:
        return False
    order = "<" if head[5] == 1 else ">"
    kind, = struct.unpack(order + "H", head[16:18])
    version, = struct.unpack(order + "I", head[20:24])
    if kind not in (2, 3) or version != 1:
        return False
    if head[4] == 2:
        phoff, shoff = struct.unpack(order + "QQ", head[32:48])
        ehsize, = struct.unpack(order + "H", head[52:54])
        want = 64
    else:
        phoff, shoff = struct.unpack(order + "II", head[28:36])
        ehsize, = struct.unpack(order + "H", head[40:42])
        want = 52
    return bool(ehsize == want and phoff < size and shoff < size and (phoff or shoff))


def is_compiled_program(path: Path) -> bool:
    """True when the file's own header says it is a Mach-O or ELF executable, library or bundle.

    Reads at most a few kilobytes whatever the file's size; a read error is not a program.
    """
    try:
        size = path.stat().st_size
        if size < 32:
            return False
        with path.open("rb") as fh:
            head = fh.read(_HEADER_READ)
            return _macho_thin(head, size) or _macho_fat(fh, head, size) or _elf(head, size)
    except (OSError, ValueError, struct.error):
        return False


def holds_live_credentials(path: Path, remote: bool = False) -> str | None:
    """Return why this file is a credential store, or None.

    Content only. The filename is never consulted, which is what stops a sibling
    reader walking through and what keeps the gate off a memo about secrets.

    `remote` is True for a path that sits inside the text an ssh command sends to another
    host. The file named there is the REMOTE one; this machine's file of the same name is
    only a coincidence. A real credential here is still refused (the same-named file is
    likely the same store), but "too large to scan" says nothing about a file that is not
    the one being read, so it is not a reason to refuse (UNI-4056).
    """
    try:
        if not path.is_file():
            return None
        if is_compiled_program(path):
            return None
        # A credential store is small. Skipping the big ones keeps this gate off the
        # critical path of ordinary commands -- it runs on EVERY Bash call, so its own
        # latency is a cost the founder pays all day.
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            if remote:
                return None   # a local file that is not the one the remote command reads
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

    # A complete, single-line example with exactly three literal dots in place
    # of key material. Normalise only this inert value, then scan the entire
    # file with every existing detector. Never use a filename as evidence.
    if "-----BEGIN " in text:
        # Keep line numbers and enforce the same anchored checks on Windows files.
        text = text.replace("\r\n", "\n")
        text = re.sub(
            r'(?m)^([A-Z][A-Z0-9_]*=)"-----BEGIN[ ]PRIVATE[ ]KEY-----\\n'
            r'\.\.\.\\n-----END PRIVATE KEY-----"$',
            r'\g<1>""', text,
        )
    hit = VENDOR_TOKEN.search(text)
    if hit:
        if hit.group(0).startswith("-----BEGIN "):
            return f"contains a private key marker (line {line_of(text, hit.start(), kept)}); protected pending review"
        return f"contains a vendor credential (line {line_of(text, hit.start(), kept)})"

    hit = CONFIG_POSITION.search(text)
    if hit:
        return "assigns a connection string or signed token in a config position"

    for m in JSON_SECRET.finditer(text):
        key = m.group("key")
        if key.lower() in NOT_A_CREDENTIAL_KEY:
            continue
        val = m.group("val")
        if cleared_as_placeholder(key, val) or len(set(val)) < 5:
            continue
        if is_bare_public_url(val):
            continue
        if not plausibly_a_credential(key, val, ALWAYS_JSON):
            continue
        return ("is a JSON object holding a secret-shaped key with a live-looking value "
                f"(line {line_of(text, m.start(), kept)}, key {shown_name(key)})")

    if K8S_SECRET_DOC.search(text):
        return "is a Kubernetes Secret manifest"

    for m in SECRET_ASSIGN.finditer(text):
        name, val = m.group("name"), m.group("val")
        if cleared_as_placeholder(name, val):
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
# any quoted name with no folder, looked up in the working folder only (UNI-3670)
QUOTED_WORD = re.compile(r"['\"]([^'\"\n/]{1,255})['\"]")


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


# A LINE BREAK ENDS A COMMAND, as it does in bash (30/11/2026, UNI-3649). shlex reads a
# line break as plain whitespace, so everything after line 1 was judged as ARGUMENTS of
# line 1: `ls` then `cat <store>` was allowed, so was `echo hi` then `env`, and
# `export PATH=...` then `mkdir -p d` was refused as `export -p`.
#
# _LineReader is NOT a bash parser. It follows only what it can follow exactly: '...',
# "...", backslash escapes, comments, ${NAME}, and the one heredoc form that carries a
# commit message, "$(cat <<'WORD' ... WORD )". At anything else it stops. It returns two
# lists of pieces, and _readings judges both, so either one can refuse:
#   every  one piece per command it followed, with continued lines joined as bash joins
#          them. After it stops, EVERY remaining line on its own, quoted or not: as typed,
#          joined, and again with quotes and backslashes removed and brackets set apart,
#          so no quote pairing can hide a command.
#   sure   the text AS TYPED, cut only after a command it followed. After it stops, all
#          the rest in one piece. So this is the one-piece reading the gate always made,
#          with certain line breaks added: nothing else about it changes.
_PLAIN_EXPANSION = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_MESSAGE_HEREDOC = re.compile(r'"\$\(cat <<\'([A-Za-z_]+)\'\n')
_MESSAGE_END = re.compile(r'[ \t\n]*\)"')
_CASE = re.compile(r"case(?![^\s;&|<>])")   # its `x)` arms are not commands
_WORD_BREAK = frozenset(" \t\n;&|<>")
# Quotes and backslashes dropped; brackets set apart, because shlex reads `);` as one word.
_BARE = str.maketrans({"'": None, '"': None, "\\": None, "(": " ( ", ")": " ) "})
_JOINED = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")


def _unquoted(line: str) -> str:
    """The line as _BARE leaves it. A final backslash stays: it continues the line, and
    without it `env -i \\` would read as `env` with no command."""
    return line.translate(_BARE) + ("\\" if line.endswith("\\") else "")


class _LineReader:
    """One pass over a command. Each step returns the next position, or None to stop."""

    def __init__(self, command: str):
        self.text = command
        self.every: list[str] = []
        self.sure: list[str] = []
        self.buf: list[str] = []
        self.quote = ""              # the open quote, if any
        self.notes: list[str] = []   # comment-only lines not yet judged
        self.last = ""               # the command above them
        self.start = 0               # where the current command began
        self.noted: int | None = None   # where in buf the current command's comment is

    def read(self) -> tuple[list[str], list[str]]:
        i: int | None = 0
        while i is not None and i < len(self.text):
            i = self.step(i)
        if i is None or self.quote:
            self.give_up()
        else:
            self.cut()
            self.end_notes()
        every = [_JOINED.sub(r"\1", p) for p in self.every]
        return [p for p in every if p.strip()], [p for p in self.sure if p.strip()]

    def give_up(self) -> None:
        self.end_notes()
        rest = self.text[self.start:]
        lines = rest.split("\n")
        joined = _JOINED.sub(r"\1", rest)
        if joined != rest:
            lines += joined.split("\n")
        bare = [(line, _unquoted(line)) for line in lines]
        self.every += lines + [b for line, b in bare if b != line]
        self.sure.append(rest)

    def take(self, i: int, end: int) -> int:
        self.buf.append(self.text[i:end])
        return end

    def step(self, i: int) -> int | None:
        ch = self.text[i]
        if self.quote == "'":
            if ch == "'":
                self.quote = ""
            return self.take(i, i + 1)
        if ch == "\\":
            return self.escape(i)
        if ch == "$":
            return self.dollar(i)
        if ch == "`":
            return None
        if self.quote:
            if ch == self.quote:
                self.quote = ""
            return self.take(i, i + 1)
        return self.in_code(i)

    def escape(self, i: int) -> int | None:
        if self.text[i + 1:i + 2] != "\n":
            return self.take(i, i + 2)
        if i and self.text[i - 1] not in " \t":
            return None   # joined to a word, it can form `case`, `<<` or `$(`
        return self.take(i, i + 2)

    def dollar(self, i: int) -> int | None:
        plain = _PLAIN_EXPANSION.match(self.text, i)
        if plain:
            return self.take(i, plain.end())
        follower = self.text[i + 1:i + 2]
        if follower in ("(", "[", "{") or (not self.quote and follower in ("'", '"')):
            return None
        return self.take(i, i + 1)

    def in_code(self, i: int) -> int | None:
        ch = self.text[i]
        if ch == "\n":
            return self.line_break(i)
        if ch == "#" and self.starts_word():
            return self.comment(i)
        if ch in "(){}" or self.text.startswith(("<<", "[["), i):
            return None
        if _CASE.match(self.text, i) and self.starts_word():
            return None
        if ch == '"':
            opened = _MESSAGE_HEREDOC.match(self.text, i)
            if opened:
                return self.message(i, opened)
        if ch in "'\"":
            self.quote = ch
        return self.take(i, i + 1)

    def starts_word(self) -> bool:
        for before in reversed(self.buf):
            if before != "\\\n":   # a continued line follows on from the text before it
                # an escaped character is part of a word
                return not before.startswith("\\") and before[-1] in _WORD_BREAK
        return True

    def message(self, i: int, opened: re.Match[str]) -> int | None:
        """A commit message passed as a heredoc is text, up to its own closing bracket."""
        word, at = opened.group(1), opened.end()
        while at < len(self.text):
            end = self.text.find("\n", at)
            end = len(self.text) if end < 0 else end
            if self.text.startswith(word, at):
                closed = _MESSAGE_END.match(self.text, end)
                if self.text[at:end] != word or not closed:
                    return None   # bash may end it somewhere else
                return self.take(i, closed.end())
            at = end + 1
        return None

    def comment(self, i: int) -> int:
        end = self.text.find("\n", i)
        end = len(self.text) if end < 0 else end
        # Never dropped: the gate has always read a comment's words with its command.
        note = self.text[i:end]
        code = "".join(self.buf)
        if code.strip():
            self.every.append(code)   # bash runs the line without it, so judge that too
            self.noted = len(self.buf)
            self.buf.append(note)
        else:
            self.notes.append(note)
        return end

    def line_break(self, i: int) -> int | None:
        # A line whose code ends in `<` or `>` is not followed: its file may be on the next
        # line, and in zsh `<->#x` is one word, not a redirect and then a comment.
        code = _JOINED.sub(r"\1", "".join(self.buf[:self.noted]))
        if code.rstrip().endswith(("<", ">")):
            return None
        self.cut()
        self.start = i + 1
        return i + 1

    def cut(self) -> None:
        piece = "".join(self.buf)
        self.buf, self.noted = [], None
        if piece.strip():
            self.end_notes()
            self.every.append(piece)
            self.sure.append(piece)
            self.last = piece

    def end_notes(self) -> None:
        """Comment-only lines are read with the command above them, as they always were."""
        if self.notes:
            joined = " ".join([self.last, *self.notes])
            self.every.append(joined)
            self.sure.append(joined)
            self.notes = []


def _command_lines(command: str) -> tuple[list[str], list[str]]:
    """The command cut two ways: (at every line break, only at certain ones)."""
    return _LineReader(command).read()


def _readings(command: str, cuts: tuple[list[str], list[str]] | None = None
              ) -> tuple[list[list[list[str]]], list[list[str]]]:
    """The segment lists to judge, and every word list folder discovery may use."""
    every, sure = cuts or _command_lines(command)
    readings: list[list[list[str]]] = []
    whole = _segments(command)
    # The one-piece words stay in discovery, so it never finds fewer folders than before.
    found = list(whole or [_loose_words(command)])
    for pieces in ([every] if every == sure else [every, sure]):
        segments: list[list[str]] = []
        for piece in pieces:
            if piece == command:   # already read, once is enough for a large command
                segments.extend(whole or [piece.split()])
                continue
            read = _segments(piece)
            segments.extend(read or [piece.split()])
            found.extend(read or [_loose_words(piece)])
        readings.append(segments)
    return readings, found


def _segments(command: str) -> list[list[str]]:
    """Split ONE piece of a command into argv segments across the shell separators.

    A bare line break is whitespace here; _command_lines decides which ones end a
    command. A QUOTED word that is only a line break still splits, as it always has.
    """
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
    if ENVIRONMENT_ONLY:
        return None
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


# Facts about the WHOLE command are read once, however many lines ask for them. Rules
# run once per line, so a rule that rereads the whole command for each line takes time
# that grows with the square of the line count (UNI-3649).
@functools.lru_cache(maxsize=16)
def _names_env_file(command: str) -> bool:
    return bool(ENV_FILE_FLAG.search(command))


def _loads_env_files(segment_tokens: list[str]) -> bool:
    """The command at the head of this segment loads an env file rather than showing it."""
    words = _at_command(_without_redirects(segment_tokens))
    heads = [_cmd_name(words), _word(words[0]) if words else ""]
    return any(h in ENV_FILE_LOADERS or SCRIPT_NAME.fullmatch(h) for h in heads)


def _env_file_values(segment_tokens: list[str]) -> set[int]:
    """Positions of the words that are the value of an env-file flag."""
    found: set[int] = set()
    waiting = False
    for i, tok in enumerate(segment_tokens):
        if waiting:
            found.add(i)
            waiting = tok.strip() in {"", "/", "\\"}  # what a continued line leaves behind
            continue
        flag = ENV_FILE_WORD.fullmatch(tok)
        if flag and flag.group(1) is not None:
            found.add(i)
        elif flag:
            waiting = True
    return found


def _own_folder() -> str | None:
    """Where this hook runs; None once that folder is deleted. It must not raise: an
    error here ends the whole judgement, and the commands after it are never read."""
    try:
        return os.getcwd()
    except OSError:
        return None


def _in_folder(token: str, folder: Path | None) -> list[Path]:
    """Files of the working folder that a word names without any path (UNI-3670)."""
    if folder is None:
        return []
    names = [token, token.lstrip("@<")]     # `cat -- -name` reads a file called `-name`
    if "=" in token:
        names.append(token.split("=", 1)[1].lstrip("@<"))
    names += QUOTED_WORD.findall(token)
    # a name with a path is already resolved by _expand
    found = [folder / name for name in names if name and "/" not in name]
    # `plain*` names the folder's files too. _expand globs where this hook runs, and skips a
    # word that starts with a dash, so those two cases are globbed here. A quoted pattern
    # inside a word is never expanded.
    if "/" not in token and any(ch in token for ch in "*?[") and token[:1] != "." \
            and (str(folder) != _own_folder() or token.startswith("-")):
        try:
            matches = _glob.glob(_glob.escape(str(folder)) + "/" + token)
        except (re.error, ValueError, OSError):   # not a file pattern
            matches = []
        found += map(Path, _within(matches, MAX_CANDIDATES, "glob matches"))
    out: list[Path] = []
    for path in found:
        if path not in out and _exists_as(path, "file"):
            out.append(path)
    return _within(out, MAX_CANDIDATES, "paths in one word")


@functools.lru_cache(maxsize=None)
def _file_verdict(path: Path, remote: bool = False) -> str | None:
    """holds_live_credentials, read once per command: both readings name the same files,
    and a hook that runs out of time refuses ordinary work. bash_reason clears it."""
    return holds_live_credentials(path, remote)


# ssh options that take their value as the next word (or attached: -p22, -oKey=Value)
_SSH_VALUE_OPTIONS = frozenset("BbcDEeFIiJLlmOoPpQRSWw")


def _ssh_remote_start(tokens: list[str]) -> int | None:
    """Index of the first word of the command ssh sends to the remote host, or None when the
    host cannot be found. ssh's own options and the host come before it. Judged conservatively:
    if the host is not found, every word is read as before."""
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            return i + 2 if i + 1 < len(tokens) else None
        if tok.startswith("-") and len(tok) > 1:
            cluster = tok[1:]
            for n, letter in enumerate(cluster):
                if letter in _SSH_VALUE_OPTIONS:
                    if n == len(cluster) - 1:
                        i += 1   # the value is the next word
                    break
            i += 1
            continue
        return i + 1   # tokens[i] is the host
    return None


def file_reason(segment_tokens: list[str], whole_command: str,
                bases: list[Path] | None = None, folder: Path | None = None) -> str | None:
    """Block when a credential FILE would be emitted, whatever reads it."""
    if ENVIRONMENT_ONLY:
        return None
    name = _cmd_name(segment_tokens)
    segment = " " + " ".join(segment_tokens)
    # The flag excuses only its own value, in the command that carries it (UNI-3649, 3670).
    handed_over: set[int] = set()
    if ENV_FILE_FLAG.search(segment) and _names_env_file(whole_command) \
            and not INLINE_CODE_FLAG.search(segment) and _loads_env_files(segment_tokens):
        handed_over = _env_file_values(segment_tokens)
    # A segment headed by a bracket, or holding no command, is not read for bare names:
    # the second reading judges the command inside it, by that command's own name.
    here = folder if name and not _PUNCTUATION.fullmatch(name) else None
    # A program on NON_EMITTING prints no file, so no path it names can make this segment
    # refuse: the loop below can only `continue` for it. Expanding its words anyway let the
    # file-count cap refuse `ls dir/*` over 256 files (UNI-3584). diff and cmp print against
    # /dev/null, so they keep the full reading and the cap.
    if name in NON_EMITTING and name not in {"diff", "cmp"}:
        return None
    remote_from = _ssh_remote_start(segment_tokens) if name == "ssh" else None
    for i, tok in enumerate(segment_tokens[1:], 1):
        remote_word = remote_from is not None and i >= remote_from
        for path in _expand(tok, bases) + _in_folder(tok, here):
            why = _file_verdict(path, remote_word)
            if not why:
                continue
            if i in handed_over:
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


def embedded_reason(command: str, segments: list[list[str]]) -> str | None:
    for tokens in segments:
        real = _strip_wrappers(tokens)
        name = _word(real[0]) if real else ""
        text = " ".join(tokens)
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


_WRITE_METHODS = frozenset({"write", "write_text", "write_bytes"})
_PYTHON_NAME = re.compile(r"python(?:\d+(?:\.\d+)?)?$")


def _only_writes_text(code: str) -> bool:
    """True only for inline Python built wholly from this allow-list (UNI-3584):
        import pathlib | from pathlib import Path
        open(<constants>).write(<constant>)          Path(<constant>).write_text(<constant>)
        with open(<constants>) as f: f.write(<constant>)
    where every argument is a plain constant. Such code names no variable but `open`, `Path`,
    `pathlib` and the `with` target, calls nothing that could run a string, and reads nothing, so
    `os.environ` inside a constant is text it writes, not the environment it reads. It is an
    allow-list on purpose: any node not named here, a parse failure or a deep tree is False and
    the caller keeps the word-match verdict. Astra's review of the plan rejected a deny-list of
    calls (exec, eval, compile, ...) because a list of what to forbid is never finished."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    bound: set[str] = set()

    def constant(node) -> bool:
        return isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes, int, float, bool, type(None)))

    def args_ok(call: ast.Call) -> bool:
        return (all(constant(a) for a in call.args)
                and all(k.arg is not None and constant(k.value) for k in call.keywords))

    def opener(node) -> bool:   # open(...) or Path(...) with constants only
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in {"open", "Path"} and args_ok(node))

    def writer(node) -> bool:   # <opener or with-target>.write*(constant)
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _WRITE_METHODS and args_ok(node)):
            return False
        target = node.func.value
        return opener(target) or (isinstance(target, ast.Name) and target.id in bound)

    def statement(node) -> bool:
        if isinstance(node, ast.Import):
            return all(a.name == "pathlib" and a.asname is None for a in node.names)
        if isinstance(node, ast.ImportFrom):
            return (node.module == "pathlib" and node.level == 0
                    and all(a.name == "Path" and a.asname is None for a in node.names))
        if isinstance(node, ast.Expr):
            return writer(node.value)
        if isinstance(node, ast.With) and len(node.items) == 1 and not node.type_comment:
            item = node.items[0]
            if not (opener(item.context_expr) and isinstance(item.optional_vars, ast.Name)):
                return False
            bound.add(item.optional_vars.id)
            return bool(node.body) and all(isinstance(s, ast.Expr) and writer(s.value) for s in node.body)
        return False

    return bool(tree.body) and all(statement(s) for s in tree.body)


@functools.lru_cache(maxsize=16)
def _has_heredoc(command: str) -> bool:
    return "<<" in command


@functools.lru_cache(maxsize=16)
def _whole_code_env_reason(command: str) -> str | None:
    """_code_env_reason over the whole command, for a script fed on standard input."""
    return _code_env_reason(command)


# ANOTHER JOB'S ENVIRONMENT IS THE SAME STORE. `launchctl print` lists every variable a job
# holds and `ps eww` every variable of a process, values included (a live key reached a
# session record that way, 28/12/2026). `launchctl print` stays usable in one exact form,
# whose filter keeps five status lines and no variable line.
_JOB_FILTER = "grep -E '^[[:space:]](state|runs|pid|last exit code|path) = '"
_JOB_STATUS = re.compile(r"\s*(?:/bin/)?launchctl print [\w./@-]+(?: 2>&1| 2>/dev/null)? \| "
                         + re.escape(_JOB_FILTER) + r"\s*")
_PS_VALUE_LETTERS = "oOpuUtGg"    # the rest of the word is this option's value


def _launchctl_reason(args: list[str], command: str) -> str | None:
    verb = args[0] if args else ""
    if verb == "print" and not _JOB_STATUS.fullmatch(command):
        return ("`launchctl print` lists the job's environment values. For its status use exactly: "
                "launchctl print <domain/label> | " + _JOB_FILTER)
    if verb in {"export", "dumpstate", "procinfo"}:
        return f"`launchctl {verb}` prints environment values"
    if verb == "getenv" and (len(args) < 2 or any("$" in a or _SECRET_VAR_NAME.search(a) for a in args[1:])):
        return "`launchctl getenv` prints a secret-shaped or unnamed variable"
    return None


def _ps_reason(args: list[str]) -> str | None:
    """`ps e...` (no dash, first word) and a dashed `E` add each process's environment."""
    found = bool(args) and re.fullmatch(r"[A-Za-z]*[eE][A-Za-z]*", args[0]) is not None
    for a in args:
        if a.startswith("-") and not a.startswith("--"):
            flags = re.split(f"[{_PS_VALUE_LETTERS}]", a[1:], maxsplit=1)[0]
            found = found or "E" in flags
    return "`ps` with e or E prints each process's environment" if found else None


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
    elif name == "launchctl":
        return _launchctl_reason(args, command)
    elif name == "ps":
        return _ps_reason(args)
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
        if ("-" in args or not plain) and _has_heredoc(command):
            return _whole_code_env_reason(command)
        if INLINE_CODE_FLAG.search(" " + rest):
            # `python3 -c <code>` and nothing else on the line, and the code only writes text
            if _PYTHON_NAME.match(name) and len(args) == 2 and args[0] == "-c" \
                    and _only_writes_text(args[1]):
                return None
            return _code_env_reason(rest)
    return None


def env_reason_for_command(command: str) -> str | None:
    for segments in _readings(command)[0]:
        for tokens in segments:
            reason = env_dump_reason(tokens, command)
            if reason:
                return reason
    return None


# WHAT HIDES A COMMAND FROM ITS FIRST WORD (UNI-3670). The rules above judge a segment by
# the word it starts with. Bash lets other things stand there or around it: a keyword, a
# redirect, an empty variable, a bracket, a `case` pattern, a substitution inside quotes,
# or text that `eval` parses again. This second reading uncovers the command and judges it
# with the SAME rules. It runs only on what the first reading permitted, so it can add a
# refusal and can never remove one. It is not a bash parser: where it cannot follow a
# text, it leaves that text to the first reading.
_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "while", "until", "do", "done",
                       "!", "{", "}", "coproc", "time", "builtin"})
_SUB = "$_sub"   # stands where a substitution stood: a word that may expand to nothing
_EMPTY_WORD = re.compile(r"(?:\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*])|"
                         r"\$\{(?:[A-Za-z_][A-Za-z0-9_]*(?:\[[^][{}]*\])?|[0-9@*]):?[-+]?\})+")
_NAMED_STREAM = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")   # `{fd}>file command`
_PUNCTUATION = re.compile(r"[();<>|&]+")
_PUNCTUATION_PIECE = re.compile(r"[()]|[^()]+")
_SHELL_FED = re.compile(r"(?:^|[\s;&|(/])(?:bash|sh|zsh|dash|ksh)(?=[\s;&|<>)]|$)")
_DELIMITER = re.compile(r"-?[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s;&|<>()'\"\\])+)")
# where bash reads `case` and `esac` as keywords, so a pattern's `)` closes nothing
_BEFORE_KEYWORD = re.compile(r"(?:^|[;&|({\n]|\b(?:then|do|else))[ \t]*$")
_ESAC = re.compile(r"esac(?![^\s;&|<>)`])")
MAX_NESTING = 12
_ANSI_C = re.compile(r"\\(?:([0-7]{1,3})|x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|"
                     r"U([0-9a-fA-F]{1,8})|c(.)|(.))", re.DOTALL)
_ANSI_C_LETTERS = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n",
                   "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}


def _ansi_c_character(found: re.Match) -> str:
    octal, hexed, short, wide, control, letter = found.groups()
    if letter is not None:
        return _ANSI_C_LETTERS.get(letter, found.group())
    if control is not None:
        return chr(ord(control) & 0x1f)
    code = int(octal, 8) if octal else int(hexed or short or wide, 16)
    if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:     # no such character: left as typed
        return found.group()
    return chr(code)


def _ansi_c(body: str) -> str:
    """What bash makes of the inside of $'...'. A zero character ends it."""
    return _ANSI_C.sub(_ansi_c_character, body).split("\0", 1)[0]


class _Uncover:
    """One pass over a text: what its substitutions run, and the text without them.

    `outer` is the text with each substitution replaced by _SUB, each $'...' and $"..."
    word written as bash reads it, comments dropped and heredoc bodies taken out. `inner`
    holds the texts that run as commands: substitution
    bodies and heredoc bodies fed to a shell. In `data` mode the text is a heredoc body:
    quote marks are ordinary characters and only substitutions matter.
    """

    def __init__(self, text: str, data: bool = False):
        self.text, self.data = text, data
        self.inner: list[str] = []
        self.outer: list[str] = []
        self.kept = 0                    # text before here is already in `outer`
        self.open: list[str] = []        # '"' "sub" "(" "((" or "case" still unclosed
        self.start = 0                   # where the outermost open substitution began
        self.sum = 0                     # where the last `$((` began
        self.unended = False             # a heredoc never ended: the rest is its body
        self.heredocs: list[tuple[str, bool, bool, bool]] = []

    def read(self) -> tuple[str, list[str]]:
        i = 0
        while i < len(self.text):
            i = self.step(i)
        if "sub" in self.open:           # never closed: judge what follows it too
            self.inner.append(self.text[self.start + 2:])
        self.outer.append(self.text[self.kept:])
        return "".join(self.outer), self.inner

    def drop(self, start: int, end: int, instead: str = "") -> None:
        if "sub" not in self.open:
            self.outer.append(self.text[self.kept:start] + instead)
            self.kept = end

    def step(self, i: int) -> int:
        ch = self.text[i]
        if ch == "\\":
            return i + 2
        if self.text.startswith("$(", i):
            return self.substitution(i)
        if ch == "`":
            return self.backtick(i)
        if self.open[-1:] == ['"']:
            if ch == '"':
                self.open.pop()
            return i + 1
        if self.data and not self.open:
            return i + 1
        return self.in_code(i)

    def substitution(self, i: int) -> int:
        if self.text.startswith("$((", i):      # a sum; close() checks that it ends as one
            self.sum = i
            self.open.append("((")
            return i + 3
        if "sub" not in self.open:
            self.start = i
        self.open.append("sub")
        return i + 2

    def backtick(self, i: int) -> int:
        end = i + 1
        while end < len(self.text) and self.text[end] != "`":
            end += 2 if self.text[end] == "\\" else 1
        if end >= len(self.text):
            return i + 1
        if "sub" not in self.open:
            self.inner.append(self.text[i + 1:end].replace("\\`", "`"))
            self.drop(i, end + 1, _SUB)
        return end + 1

    def in_code(self, i: int) -> int:
        ch = self.text[i]
        if ch == "'":
            return self.single_quoted(i)
        if ch == "$":
            return self.dollar(i)
        if ch == '"':
            self.open.append('"')
        elif ch in "<>" and self.text.startswith("(", i + 1):
            return self.substitution(i)
        elif ch in "ce" and self.keyword(i):
            return i + 4
        elif ch == "(":
            self.open.append("((" if self.text.startswith("((", i) else "(")
            return i + (2 if self.open[-1] == "((" else 1)
        elif ch == ")":
            return self.close(i)
        elif ch == "#" and (i == 0 or self.text[i - 1] in " \t\n;&|("):
            end = self.text.find("\n", i)
            end = len(self.text) if end < 0 else end
            self.drop(i, end)
            return end
        elif self.text.startswith("<<<", i):
            return i + 3
        elif self.text.startswith("<<", i) and "((" not in self.open and not self.unended:
            return self.opener(i)
        elif ch == "\n" and self.heredocs:
            return self.bodies(i)
        return i + 1

    def keyword(self, i: int) -> bool:
        """Open or close a `case`, so its pattern brackets close no substitution."""
        opens = _CASE.match(self.text, i)
        if not opens and not (self.open[-1:] == ["case"] and _ESAC.match(self.text, i)):
            return False
        if not _BEFORE_KEYWORD.search(self.text[max(0, i - 40):i]):
            return False
        if opens:
            self.open.append("case")
        else:
            self.open.pop()
        return True

    def single_quoted(self, i: int, escapes: bool = False) -> int:
        end = i + 1
        while end < len(self.text) and self.text[end] != "'":
            end += 2 if escapes and self.text[end] == "\\" else 1
        return end + 1 if end < len(self.text) else i + 1

    def dollar(self, i: int) -> int:
        """`$'...'` and `$"..."` become the word bash makes of them."""
        if self.text.startswith("$$", i):       # the process number; what follows is plain
            return i + 2
        if self.text.startswith('$"', i):
            self.drop(i, i + 1)
            return i + 1
        if not self.text.startswith("$'", i):
            return i + 1
        end = self.single_quoted(i + 1, escapes=True)
        if end > i + 2:                         # the quote closes
            self.drop(i, end, shlex.quote(_ansi_c(self.text[i + 2:end - 1])))
        return end

    def close(self, i: int) -> int:
        if self.open[-1:] == ["(("]:
            self.open.pop()
            if self.text.startswith("))", i):
                return i + 2
            if self.sum:                     # bash reads `$((a); b)` as commands
                self.inner.append(self.text[self.sum + 2:])
                self.sum = 0
            return i + 1
        if self.open[-1:] == ["("]:
            self.open.pop()
        elif self.open[-1:] == ["sub"]:
            self.open.pop()
            if "sub" not in self.open:
                self.inner.append(self.text[self.start + 2:i])
                self.drop(self.start, i + 1, _SUB)
        return i + 1

    def opener(self, i: int) -> int:
        found = _DELIMITER.match(self.text, i + 2)
        if not found:
            return i + 2
        raw = found.group(1)
        word = re.sub(r"[\\'\"]", "", raw)
        near = max(0, i - 400)
        line = self.text[max(near, self.text.rfind("\n", near, i) + 1):i]
        self.heredocs.append((word, word != raw, self.text[i + 2] == "-",
                              bool(_SHELL_FED.search(line))))
        return found.end()

    def bodies(self, newline: int) -> int:
        at = newline + 1
        for word, quoted, tabbed, shell_fed in self.heredocs:
            end, after = self.body_end(at, word, tabbed)
            if end is None:
                self.unended = True      # never closed: leave it to be read as it stands
                break
            body = self.text[at:end]
            if shell_fed:
                self.inner.append(body)
            elif not quoted:
                self.inner.extend(_Uncover(body, data=True).read()[1])
            self.drop(at, after)
            at = after
        self.heredocs = []
        return at

    def body_end(self, at: int, word: str, tabbed: bool) -> tuple[int | None, int]:
        while at < len(self.text):
            end = self.text.find("\n", at)
            end = len(self.text) if end < 0 else end
            line = self.text[at:end]
            stripped = line.lstrip("\t") if tabbed else line
            if stripped == word:
                return at, min(end + 1, len(self.text))
            if "sub" in self.open and stripped.startswith(word + ")"):
                return at, at + len(line) - len(stripped) + len(word)
            at = end + 1
        return None, at


class _Positions:
    """The words of each command in one reading, from the command's own first word."""

    def __init__(self):
        self.cases = 0
        self.pattern = False             # the next words are a `case` pattern

    def commands(self, segments: list[list[str]]):
        """Yield (the command's words, the files redirected into it, its here-strings)."""
        for segment in segments:
            part: list[str] = []
            for tok in segment:
                pieces = _PUNCTUATION_PIECE.findall(tok) \
                    if _PUNCTUATION.fullmatch(tok) else [tok]
                for piece in pieces:
                    if _PUNCTUATION.fullmatch(piece) and not set(piece) & set("()<>"):
                        yield from self.command(part)
                        part = []
                        self.pattern = self.pattern or (self.cases > 0 and ";" in piece
                                                        and piece != ";")
                    else:
                        part.append(piece)
            yield from self.command(part)

    def command(self, part: list[str]):
        fed = [tok for before, tok in zip(part, part[1:])
               if before in {"<", "<>"} and tok != "("]
        here = [tok for before, tok in zip(part, part[1:]) if before == "<<<"]
        words = _at_command(_without_redirects(part))
        if words[:1] == ["esac"]:
            self.cases, self.pattern = max(self.cases - 1, 0), False
            return
        if words[:1] == ["case"]:
            self.cases += 1
            self.pattern = True
        if self.pattern:
            if ")" not in words:
                return
            self.pattern = False
            words = _at_command(words[words.index(")") + 1:])
        if words or fed:
            yield words, fed, here


def _at_command(words: list[str]) -> list[str]:
    """`words` from the command itself: what bash allows in front of it is removed."""
    i = 0
    while i < len(words):
        word = words[i]
        if word == "function":
            i += 2
        elif words[i + 1:i + 3] == ["(", ")"]:
            i += 3
        elif word in _KEYWORDS or word in {"(", "((", ")", "()", "-p"} \
                or _is_assignment(word) or _EMPTY_WORD.fullmatch(word) \
                or _NAMED_STREAM.fullmatch(word):
            i += 1
        else:
            break
    end = len(words)
    while end > i and words[end - 1] == ")":
        end -= 1
    return _without_empty_arguments(words[i:end])


def _without_empty_arguments(words: list[str]) -> list[str]:
    """`env $x` and `set $x` are `env` and `set` when the variable is empty."""
    for k, word in enumerate(words):
        if _word(word) in {"env", "set"}:
            kept = words[:k + 1]
            for before, tok in zip(words[k:], words[k + 1:]):
                if not _EMPTY_WORD.fullmatch(tok) or before in _ENV_VALUE_FLAGS | {"-o", "+o"}:
                    kept.append(tok)
            return kept
        if not (_word(word) in _WRAPPERS or word.startswith("-") or _is_assignment(word)):
            break
    return words


def _env_split(words: list[str]) -> list[str]:
    """`env -S 'text' more` runs what `text` splits into, followed by `more`."""
    at = next((k for k, word in enumerate(words) if _word(word) == "env"), None)
    # env must stand where a command stands: only launchers and their flags before it
    if at is None or _strip_wrappers(words[:at] + ["_cmd"]) != ["_cmd"]:
        return []
    i = at + 1
    while i < len(words):
        word = words[i]
        if _word(word) == "env" or _is_assignment(word) or word == "-":
            i += 1
        elif word == "--" or not word.startswith("-"):
            break                                   # env's own options are over
        else:
            value, taken = _env_option(word)
            if value is None:
                i += taken
                continue
            rest = words[i + 1:]
            if not value and rest:
                value, rest = rest[0], rest[1:]
            return [" ".join([value, *map(shlex.quote, rest)])]
    return []


def _env_option(word: str) -> tuple[str | None, int]:
    """(the split-string value written in this env option, else None; words it takes up)."""
    if word.startswith("--"):
        name, equals, value = word.partition("=")
        if len(name) > 2 and "--split-string".startswith(name):     # `--split` works too
            return value, 1
        return None, 2 if name in {"--unset", "--chdir", "--argv0"} and not equals else 1
    for k, letter in enumerate(word[1:], 1):
        if letter == "S":
            return word[k + 1:], 1
        if letter in "uCPaLU":          # the rest of the word, or the next one, is its value
            return None, 2 if k == len(word) - 1 else 1
    return None, 1


def _shell_reads(args: list[str], here: list[str]) -> list[str]:
    """What a shell reads as commands: its `-c` text, or a here-string on its input."""
    runs = from_input = False
    i = 0
    while i < len(args):
        word = args[i]
        if word in {"-", "--"}:
            i += 1
            break
        if len(word) < 2 or word[0] not in "-+":
            break
        if word.startswith("--"):
            i += 2 if word in {"--rcfile", "--init-file", "--emulate"} else 1
            continue
        runs = runs or (word[0] == "-" and "c" in word)
        from_input = from_input or (word[0] == "-" and "s" in word)
        i += 1 + sum(letter in "oO" for letter in word[1:])     # each takes a name
    if runs:
        return args[i:i + 1]
    return here if from_input or i >= len(args) else []         # else it runs a script


def _parsed_again(words: list[str], here: list[str]) -> list[str]:
    """Every text this command hands over to be read as commands again."""
    real = _strip_wrappers(words)
    head = _word(real[0]) if real else ""
    args = real[1:]
    texts = _env_split(words)
    if head in {"eval", "trap"} and args[:1] == ["--"]:
        args = args[1:]
    if head == "eval":
        texts.append(" ".join(args))
    elif head == "trap" and len(args) > 1 and not args[0].startswith("-"):
        texts.append(args[0])                   # the action; the rest name the signals
    elif head in _SHELLS:
        texts += _shell_reads(args, here)
    # `eval "x=\$(env)"`: inside double quotes bash drops that backslash before the text
    # is read again. The quoting is gone by now, so both spellings are judged.
    return texts + [t.replace("\\$", "$").replace("\\`", "`") for t in texts]


def _command_reason(words: list[str], fed: list[str], text: str, command: str,
                    bases: list[Path], folder: Path | None) -> str | None:
    """One uncovered command: its words, then the files redirected into it."""
    reason = None
    if words:
        reason = (cli_reason(words) or env_dump_reason(words, text)
                  or file_reason(words, command, bases, folder))
    if not reason and fed:   # `$(<file)` and `done < file` read the file too
        reason = file_reason([words[0] if words else "cat", *fed], command, bases, folder)
    return reason


def _uncovered_reason(text: str, command: str, bases: list[Path], folder: Path | None,
                      depth: int = 0) -> str | None:
    """The first reading's rules, applied to every command this text can be seen to run."""
    if depth > MAX_NESTING:
        raise TooManyToCheck(f"the command nests more than {MAX_NESTING} commands inside "
                             "each other, more than this gate checks")
    outer, inner = _Uncover(text).read()
    outer = _JOINED.sub(r"\1", outer)   # continued lines as bash joins them; comments are out
    for segments in _readings(outer)[0]:
        for words, fed, here in _Positions().commands(segments):
            reason = _command_reason(words, fed, outer, command, bases, folder)
            if reason:
                return reason + " (found behind or inside another word of the command)"
            inner += _parsed_again(words, here)
    for nested in dict.fromkeys(inner):
        if nested != text:
            reason = _uncovered_reason(nested, command, bases, folder, depth + 1)
            if reason:
                return reason
    return None


def bash_reason(command: str, cwd: str | None = None) -> str | None:
    _file_verdict.cache_clear()
    try:
        folder: Path | None = Path(cwd or os.getcwd())
    except OSError:
        folder = None
    try:
        reason = _bash_reason(command, folder=folder)
        if reason is None and "\\" in command:
            # shlex treats `\` as an escape, so `C:\tools\aws.exe` reached _canon as
            # `C:toolsaws.exe` (review of e95d8d4). Judge the command a second time with
            # backslashes read as Windows path separators; this can only add refusals.
            # Line by line, a backslash that ends a line stays, since it joins the lines.
            # In one piece every backslash is read so, as before, with the cuts the
            # ORIGINAL text is certain of, so that reading is not lost (UNI-3649).
            sure = [p.replace("\\", "/") for p in _command_lines(command)[1]]
            every = _command_lines(re.sub(r"\\(?!\n)", "/", command))[0]
            reason = _bash_reason(command.replace("\\", "/"), (every, sure), folder)
        if reason is None and command.strip():
            bases = cd_targets(_readings(command)[1])
            reason = _uncovered_reason(command, command, bases, folder)
    except TooManyToCheck as exc:
        return str(exc)
    return reason


# Heredoc bodies are judged exactly like any other command text. Making a cat/tee body
# inert was tried and reverted: it let a credential command (and write-then-run) through
# the gate, and every redirect form after the delimiter had to be chased. Known,
# deliberate over-block: prose that begins a heredoc line with a vendor name ("Docker on
# the Mini") is refused. Write prose with the Write tool instead.
def _bash_reason(command: str, cuts: tuple[list[str], list[str]] | None = None,
                 folder: Path | None = None) -> str | None:
    if not command.strip():
        return None
    # Where shlex cannot read a piece, that is a statement about QUOTING, not about
    # intent -- a heredoc carrying a script is unparseable and completely ordinary. The
    # supabase gate's "unparseable means denied" rule is right for a SQL statement,
    # where the text IS the thing being judged; here the text is a shell programme and
    # refusing all of them makes the terminal unusable, so _readings falls back to a
    # whitespace split and the same rules apply to it. A naive split still finds
    # `cat /path/.env` and `railway variables`.
    readings, found = _readings(command, cuts)
    bases = cd_targets(found)
    for segments in readings:
        for tokens in segments:
            reason = cli_reason(tokens)
            if reason:
                return reason
            reason = env_dump_reason(tokens, command)
            if reason:
                return reason
            reason = file_reason(tokens, command, bases, folder)
            if reason:
                return reason
        reason = embedded_reason(command, segments)
        if reason:
            return reason
    return None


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
# With --environment-only every Bash refusal is about an environment, so it can hand over
# forms that work. tests/test_cloud_secrets_gate_environment_only.py proves each is permitted.
ENVIRONMENT_NEXT_STEP = (
    "What to do instead. These forms are permitted, so carry on with one that fits:\n"
    "  1. Is a variable set and not empty? `echo \"${NAME:+set}\"` says so without\n"
    "     its value.\n"
    "  2. The value of one ordinary variable: `echo \"$NODE_ENV\"`. A name that looks\n"
    "     like a credential stays refused.\n"
    "  3. A program that needs the environment already inherits it. Change one\n"
    "     variable with `NAME=value program`, or os.environ[\"NAME\"] = \"value\" in\n"
    "     inline Python, rather than copying the whole environment.\n"
    "  4. Text that only mentions these commands: write it with the Write tool.\n"
    "If none fits, stop and report it. Do not reach the values another way.\n"
)


def block(reason: str, tool: str) -> int:
    audit({"decision": "BLOCK", "tool": tool, "reason": reason})
    if ENVIRONMENT_ONLY and tool == "Bash":
        sys.stderr.write(f"Cloud secrets gate BLOCKED: {reason}\n\n{ENVIRONMENT_NEXT_STEP}")
        return 2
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


# A hook that runs out of time does not refuse, so this gate keeps its own, shorter
# limit (UNI-3649: review found slow checks twice). One rule, granted in one place,
# main(): a call is permitted only when its check FINISHED inside the limit. The timer
# ends a check that is still running; the clock in main() refuses one that finished
# late, whether or not the timer has had its turn. A single call inside Python's own C
# code that never returns, such as one regular-expression search, is not interrupted.
CHECK_SECONDS = 20.0
REPORT_SECONDS = 1.0  # the longest a late refusal may take to be written and recorded


def _end_now() -> None:
    try:
        os.write(2, b"Cloud secrets gate BLOCKED: over its time limit\n")
    finally:
        os._exit(2)   # from a timer thread, only this ends the process


def _after(seconds: float, action) -> threading.Timer:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()
    return timer


def _refuse_late() -> int:
    _after(REPORT_SECONDS, _end_now)  # a record that stalls cannot hold the refusal back
    return block(f"checking this call took more than {CHECK_SECONDS:g} seconds, so it "
                 "was not fully checked. Split a long command into smaller ones, and "
                 "write long file contents with the Write tool", "time limit")


def _out_of_time() -> None:
    try:
        _refuse_late()
        sys.stderr.flush()
    finally:
        os._exit(2)


def main() -> int:
    deadline = time.monotonic() + CHECK_SECONDS
    limit = _after(CHECK_SECONDS, _out_of_time)
    try:
        code = _decide()
    finally:
        limit.cancel()
    if code == 0 and time.monotonic() >= deadline:
        return _refuse_late()
    return code


def _decide() -> int:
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
        cwd = payload.get("cwd")   # the folder the command will run in
        try:
            reason = bash_reason(command, *([cwd] if isinstance(cwd, str) and cwd else []))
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
    ENVIRONMENT_ONLY = sys.argv[1:] == ["--environment-only"]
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
