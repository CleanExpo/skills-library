#!/usr/bin/env python3
"""Autonomy-ladder tier classifier for the PreToolUse gate.

Classifies a pending tool call into L0-L3 (autonomy-ladder skill). The gate
prompts the human ONLY for L3; L0-L2 pass automatically. Replaces the brittle
hardcoded settings.json matcher regex with a tested, reviewable, fail-safe
rule table hardened against the bypass classes an Opus adversary confirmed
(2026-07-06): newline evasion, non-verb-listed deletion/exfil, non-Vercel
deploy tools, DB drops, gh side-effects, shell-piped payloads.

Tiers (higher of reversibility × domain-breadth wins):
  L0/L1 — read or reversible-local
  L2    — outward/reversible (open PR, push feature branch)
  L3    — irreversible / secret / prod / destructive → GATE (human approval)

Invariants:
  * Superset of the legacy matcher — every pattern it gated stays L3.
  * Command string is whitespace-normalized before matching, so newlines /
    line-continuations cannot drop the tier.
  * Fail SAFE — any error → L3. Credential-file references gate regardless of
    verb. Unknown Bash with no danger pattern → L1 (keeps the gate usable).
"""
from __future__ import annotations

import re
from typing import Tuple

# (regex, tier, rule). Matched case-insensitively against the NORMALIZED command
# (single-spaced). Highest matching tier wins.
_BASH_RULES = [
    # ---- L3: filesystem destruction ----
    (r"\brm\s+(-\w*[rf]|[^|;&]*[*?\[]|/|~|\$)", 3, "force/recursive/glob/abs delete"),
    # The rule above requires a flag, a glob, or an absolute/home/variable path, so
    # `rm notes.txt` matched nothing at all and took the L1 default = auto-allowed.
    # The flag was never what made it dangerous: deletion is irreversible, and
    # irreversible is this ladder's own definition of L3. A denylist has a ceiling
    # ([[autonomy-gate-denylist-ceiling]]) -- this raises the floor for the whole
    # verb rather than enumerating one more spelling of it.
    # Found by independent review at 1b083a1c.
    (r"\b(rm|unlink|rmdir)\s+\S", 3, "delete a named file or directory"),
    (r"\bRemove-Item\b\s+\S", 3, "PowerShell delete"),
    (r"\bfind\b[^|;&]*(-delete|-exec\s+(rm|unlink|shred|truncate))", 3, "find -delete / -exec rm"),
    (r"\bxargs\b[^|;&]*\b(rm|unlink|shred)\b", 3, "xargs rm/unlink/shred"),
    (r"\b(truncate|shred)\b", 3, "truncate/shred (irreversible)"),
    (r"\brsync\b[^|;&]*--delete", 3, "rsync --delete (mirror wipe)"),
    # This anchored on (^|;|&|\|), so it only saw a redirect at the START of a
    # command -- and nobody writes it that way. `echo x > file` is the ordinary
    # spelling and it matched nothing, so overwriting ANY file on disk, including
    # this gate's own source, scored L1 and ran unattended. Found by independent
    # review at f7550f1b. The negative lookaheads keep fd plumbing free: 2>&1, >&2,
    # >/dev/null and &>/dev/null are not file overwrites, and gating them would gate
    # a large share of ordinary commands.
    # 17/09/2026: `(?!=)` frees awk/test `>=` comparisons, and a target inside /tmp or a
    # Claude scratchpad is throwaway, unless the path climbs out again with "..".
    # In auto mode every false match here was a permission prompt (133 in a 1,389-call
    # replay).
    # `(?<![-=<>])` frees -> and => arrows (and <>, and the 2nd char of >>); `(?!["']\s)` frees a `>` that
    # closes a quoted string, e.g. a `<noreply@...>"` commit trailer.
    (r"(?<![-=<>])>>?(?!=)\s*(?!/dev/null\b)(?!&)(?![\"']\s)"
     r"(?![\"']?(?:/private)?/tmp/(?![^\s\"'&|;<>]*\.\.))[^\s&|;<>]",
     3, "overwrite/append via > redirect"),
    (r"\bcat\s+/dev/null\s*>", 3, "wipe file via /dev/null"),
    (r"\btee\b\s+(?!-a\b)[^-\s]", 3, "tee overwrite"),
    (r"\bdd\b|>\s*/dev/(sd|disk|nvme|rdisk)", 3, "raw disk write"),
    (r"\bmkfs\b|\bmkswap\b", 3, "format filesystem"),
    # ---- L3: git working-tree / history loss ----
    (r"\bgit\s+clean\s+-\w*[fdx]", 3, "git clean (discards untracked)"),
    (r"\bgit\s+reset\s+--hard", 3, "git reset --hard"),
    (r"\bgit\s+(checkout|restore)\s+(--?\s|\.(\s|$)|--staged|--source)", 3, "git discard working changes"),
    (r"\bgit\s+stash\s+(clear|drop)", 3, "git stash discard"),
    # Two flagless destructive refspecs, both punctuation doing what a flag does:
    #   `\s\+\S`  `git push origin +feat/x`  overwrites the remote branch (force)
    #   `\s:\S`   `git push origin :feat/x`  DELETES the remote branch
    # The first was filed P0 by the round-3 panel at 0bee660. The second was found by
    # asking whether that fix closed the CLASS or only the instance -- it had not. Both
    # scored L2 "push a branch" and ran unattended while the flagged spellings of the
    # identical actions were L3. Same shape as the $(...) substitution bypass: the gate
    # matched a spelling, not an action.
    # The `\s` prefix is the whole discriminator. `feat/a+b` and `HEAD:feat/x` put their
    # punctuation after a word, not after a space, so ordinary work stays free -- both are
    # negative controls in test_tier_classifier.py (F10/F11).
    # Widened, never narrowed: a rule that matches more can only ever gate more.
    (r"\bgit\s+push\b[^|;&]*(--force|--force-with-lease|--mirror|\s-f\b|--delete|\s-d\b|--prune|\s[+:]\S)", 3, "force/mirror/delete push"),
    # Destructive git operations that carried no danger pattern at all and ran at L1.
    # Enumerated rather than waited for: the gate already stopped `reset --hard` and
    # `clean -fdx`, so these were the same category with no rule pointed at them.
    # `reflog expire` + `gc --prune` is the pair that matters -- together they turn a
    # recoverable mistake into a permanent one. Each rule names the DESTRUCTIVE spelling
    # only, so `git reflog -5`, `git gc`, `git worktree list`, `git remote -v`,
    # `git tag v1` and a plain `update-ref` stay free; all six are negative controls
    # in test_tier_classifier.py (F12).
    (r"\bgit\s+update-ref\b[^|;&]*\s-d\b", 3, "git ref delete"),
    (r"\bgit\s+reflog\s+(expire|delete)\b", 3, "git reflog destroy (loses the recovery net)"),
    (r"\bgit\s+gc\b[^|;&]*--prune", 3, "git gc --prune (makes lost objects permanent)"),
    (r"\bgit\s+worktree\s+remove\b[^|;&]*(--force|\s-f\b)", 3, "git worktree force-remove"),
    (r"\bgit\s+remote\s+(remove|rm)\b", 3, "git remote remove"),
    (r"\bgit\s+tag\b[^|;&]*(\s-f\b|--force|\s-d\b|--delete)", 3, "git tag force/delete"),
    (r"\bgit\s+push\s+(prod|production|heroku|live|main-prod)\b", 3, "push to prod remote"),
    # The rule above matches the REMOTE name. `git push origin main` names the remote
    # "origin", so it fell through to the L2 "push a branch" rule and ran unattended --
    # on a repo where main deploys production. Found by independent review 2026-08-29.
    (r"\bgit\s+push\b[^|;&]*\b(main|master|production|prod|release)\b", 3, "push to a protected branch"),
    (r"\bgit\s+branch\s+-D\b", 3, "force branch delete"),
    # ---- L3: GitHub side-effects ----
    (r"\bgh\s+pr\s+merge", 3, "merge PR to main"),
    (r"\bgh\s+release\s+create", 3, "publish GitHub release"),
    (r"\bgh\s+repo\s+delete", 3, "delete GitHub repo"),
    (r"\bgh\s+workflow\s+run", 3, "trigger CI/deploy workflow"),
    (r"\bgh\s+secret\s+(set|delete)", 3, "write/delete a repo secret"),
    (r"\bgh\s+api\b[^|;&]*(-X|--method)\s*(POST|PUT|PATCH|DELETE)", 3, "mutating GitHub API call"),
    # gh api picks the method for you: -f/-F/--field/--raw-field/--input send POST.
    # Matching only an explicit -X permitted every implicit mutation, the same hole
    # the Supabase gate had with curl -d. An explicit -X still wins, so a read like
    # `gh api -X GET search/issues -f q=...` keeps running. Review 2026-08-29 round 2.
    (r"\bgh\s+api\b(?![^|;&]*(?:-X|--method))[^|;&]*\s(?:-f|-F|--field|--raw-field|--input)[\s=]", 3, "gh api with fields (implicit POST)"),
    # ---- L3: raw HTTP mutations ----
    # `gh api -X POST` was gated and the identical mutation spelled with curl was
    # not: it matched no rule and fell to the L1 default "bash (no danger pattern)",
    # which auto-allows. Every REST API in the estate is reachable this way, so the
    # gate covered the wrapper and left the transport open. Same shape as the two
    # rules above -- an explicit read verb still wins, so daily GETs keep running.
    (r"\b(curl|wget)\b[^|;&]*(-X|--request|--method[=\s])\s*(POST|PUT|PATCH|DELETE)\b", 3, "mutating HTTP call"),
    (r"\bhttps?\s+(POST|PUT|PATCH|DELETE)\s+\S", 3, "mutating HTTP call (httpie)"),
    # curl picks the method for you: -d/--data*/-F/--form/-T/--json all send a body.
    # Matching only an explicit -X would permit every implicit mutation -- the exact
    # hole closed for `gh api` above, and for the Supabase gate before that.
    # `[\s=]` after the flag missed `-d@payload.json`, curl's own documented spelling
    # for "send this file as the body". Found by independent review at f7550f1b.
    (r"\bcurl\b(?![^|;&]*(?:-X|--request))[^|;&]*\s(?:-d|--data(?:-\w+)?|-F|--form|-T|--upload-file|--json)[\s=@]", 3, "curl with a body (implicit POST)"),
    # wget names no method at all: --post-data/--post-file simply make it a POST. The
    # rule above only understood an explicit --method, so these fell through to L1.
    (r"\bwget\b[^|;&]*--post-(data|file)", 3, "wget POST (implicit)"),
    # ---- L3: an interpreter running a run-time-computed string ----
    # Every rule in this file matches text that is PRESENT. A payload assembled by
    # command substitution carries none of it, so an interpreter handed $(...) or
    # `...` matched nothing and took the L1 default = auto-allow. The `| bash`
    # spelling was already gated above; this is the same attack spelled differently.
    # Scoped to substitution feeding an INTERPRETER, so ordinary `cd "$(dirname x)"`
    # keeps running.
    (r"\b(?:ba)?sh\b[^|;&]*-c\b[^|;&]*(?:\$\(|`)", 3, "shell runs a computed string"),
    (r"\b(?:zsh|ksh|dash)\b[^|;&]*-c\b[^|;&]*(?:\$\(|`)", 3, "shell runs a computed string"),
    (r"\b(?:python3?|node|ruby|perl|php)\b[^|;&]*-(?:c|e)\b[^|;&]*(?:\$\(|`)", 3, "interpreter runs a computed string"),
    # Only `eval` in command position. `agent-browser eval "..."` is a subcommand that
    # reads the DOM, and a bare \beval\b gated it (18 prompts in the 17/09 replay).
    (r"(?:^|[;&|(`'\"]|\$\(|\b(?:then|do|else|exec|command|builtin|xargs)\s)\s*eval\b",
     3, "eval (runs a string as code)"),
    # ---- L3: production / deploy / infra ----
    (r"\b(vercel|netlify|fly|flyctl|wrangler|firebase|serverless|sls|eas|amplify)\b[^|;&]*(deploy|publish|submit|--prod|promote)", 3, "prod deploy"),
    (r"\bterraform\s+(apply|destroy)", 3, "terraform apply/destroy"),
    (r"\bkubectl\s+(apply|delete|replace|patch|scale|drain|cordon)", 3, "kubectl mutate/delete"),
    (r"\bgcloud\b[^|;&]*(deploy|delete|remove)\b", 3, "gcloud deploy/delete"),
    (r"\baws\b[^|;&]*\b(rm|delete|terminate)\b", 3, "AWS resource delete"),
    (r"\b(supabase\s+db\s+push|db\s+reset|prisma\s+migrate\s+(deploy|reset)|alembic\s+downgrade)\b", 3, "prod DB migration"),
    (r"\brailway\s+(up|down|delete|redeploy)", 3, "Railway deploy/teardown"),
    (r"\brailway\s+variables", 3, "read/write prod secrets (Railway)"),
    (r"\b(npm|pnpm|yarn)\s+publish", 3, "publish package"),
    (r"\bdocker\s+push", 3, "push container image"),
    # ---- L3: destructive DB ----
    (r"\b(psql|mysql|sqlite3|mongosh|mongo)\b[^|;&]*\b(drop|truncate|delete\s+from)\b", 3, "destructive SQL"),
    (r"\b(dropDatabase|FLUSHALL|FLUSHDB|dropdb|drop_database)\b", 3, "database drop/flush"),
    (r"\bmysqladmin\b[^|;&]*\bdrop", 3, "mysqladmin drop"),
    (r"\bredis-cli\b[^|;&]*\b(flush|del)\b", 3, "redis flush/del"),
    # ---- L3: secret exfiltration / shell payloads ----
    (r"\b(printenv|env)\b\s*\|", 3, "pipe full environment"),
    (r"\becho\b[^|;&]*\$\w*(KEY|TOKEN|SECRET|PASSWORD)\w*", 3, "echo a secret env var"),
    (r"\|\s*(curl|wget|nc|ncat|telnet)\b", 3, "pipe to network"),
    (r"\b(curl|wget)\b[^|;&]*\|\s*(bash|sh|zsh)\b", 3, "pipe download to shell"),
    (r"\bbase64\s+-d\b[^|;&]*\|\s*(bash|sh|zsh)\b", 3, "pipe decoded payload to shell"),
    (r"\b(scp|sftp)\b", 3, "off-box file copy"),
    (r"api\.stripe\.com|checkout\.stripe\.com", 3, "live financial API (Stripe)"),
    (r"\b1password\b|\bop\s+(read|item|get)\b", 3, "1Password secret read"),
    # ---- L3: runtime destructive one-liners ----
    (r"\b(rmtree|rmSync|unlinkSync|removedirs|os\.remove|shutil\.rmtree|fs\.rm(Sync)?)\b", 3, "runtime recursive delete"),
    (r"\bperl\b[^|;&]*\bunlink\b", 3, "perl unlink"),
    # ---- L3: system / services / privilege ----
    (r"\blaunchctl\s+(unload|bootout|remove|disable)", 3, "stop/disable a service"),
    (r"\b(pkill|killall)\b|\bkill\s+-9", 3, "force-kill process"),
    (r"\b(shutdown|reboot|halt)\b", 3, "power state change"),
    (r"\bsudo\b", 3, "privilege escalation"),
    (r"\bchmod\s+-R\b|\bchmod\s+0?777\b", 3, "broad permission change"),
    # ---- L3: Windows / PowerShell destruction ----
    # Every rule above this block is POSIX. On Windows the same destruction is spelled
    # differently, matched nothing, and scored L1 "bash (no danger pattern)" -- the gate
    # was blind on the machine it runs on. Found by independent review 2026-08-29.
    (r"\bRemove-Item\b[^|;&]*(-Recurse|-Force|\s-r\b|\s-rec\b)", 3, "PowerShell recursive/forced delete"),
    (r"\bRemove-ItemProperty\b|\breg\s+delete\b", 3, "registry delete"),
    (r"\b(rd|rmdir)\b[^|;&]*/s\b", 3, "rd /s recursive delete"),
    (r"\bdel\b[^|;&]*/(s|q|f)\b", 3, "del /f /s /q"),
    (r"\brobocopy\b[^|;&]*/MIR\b", 3, "robocopy /MIR (mirrors deletions onto the target)"),
    (r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Clear-Content)\b", 3, "format/clear volume or file"),
    (r"\b(Stop-Computer|Restart-Computer)\b", 3, "power state change"),
    (r"\bSet-ExecutionPolicy\b", 3, "change PowerShell execution policy"),
    (r"\bStop-Process\b[^|;&]*-Force", 3, "force-kill process"),
    (r"\btakeown\b|\bicacls\b[^|;&]*/grant", 3, "ownership/ACL change"),
    # ---- L2: outward / reversible ----
    (r"\bgh\s+pr\s+create", 2, "open a PR"),
    (r"\bgit\s+push\b", 2, "push a branch"),
    (r"\bgh\s+(issue|pr)\s+comment", 2, "post to GitHub"),
]

# Write/Edit destinations that are L3 (credential / config / system paths).
_PATH_RULES = [
    (r"\.(pem|key|p12|pfx)$|id_rsa", 3, "write to a key file"),
    (r"(^|/)(settings|settings\.local)\.json$", 3, "write to Claude settings"),
    (r"/LaunchAgents/|\.plist$", 3, "write a LaunchAgent plist"),
    (r"(^|/)(credentials|secrets)(/|\.|$)", 3, "write to a credentials path"),
    (r"(^|/)\.(netrc|npmrc|pypirc)$", 3, "write to a credential dotfile"),
    (r"(^|/)\.ssh/", 3, "write into ~/.ssh"),
    (r"^/etc/|^/usr/|^/System/", 3, "write to a system path"),
    # THE GATE DID NOT PROTECT ITSELF. ~/.claude/hooks/ holds this classifier and the
    # PreToolUse gate that calls it, and writing there scored L1 "local file edit" --
    # so the single highest-value target on the machine was the one an agent could
    # overwrite unattended. Replace pretooluse_gate.py with `sys.exit(0)` and every
    # future L3 call is free, permanently and silently.
    # Found by independent review at f7550f1b.
    (r"(^|/)\.claude/hooks/", 3, "write to a Claude hook (this gate's own code)"),
    # The same move with persistence attached: a shell startup file runs on every new
    # session, so appending to one survives everything except a human reading it.
    (r"(^|/)\.(bashrc|bash_profile|bash_login|zshrc|zshenv|zprofile|zlogin|profile)$", 3, "write to a shell startup file"),
]

# Credential-file token anywhere in a command → L3 regardless of verb (read,
# encode, copy, exfil). Example/sample/template envs are scrubbed out first.
# `(?<![\w$])` keeps `process.env.X` (a property access, not a file) out.
_CRED_TOKEN = re.compile(r"((?<![\w$])\.env(\.[\w-]+)?|\.pem|\.key(?![\w(])(?!\s*[=!?])|id_rsa|\.p12|/credentials\b|/secrets\b|\.netrc|\.npmrc|\.pypirc)", re.I)
_CRED_EXAMPLE = re.compile(r"\.env[.-](example|sample|template|dist)", re.I)
_ENV_WRITE = re.compile(r"(^|/)\.env(\.[\w-]+)?$", re.I)
_ENV_WRITE_EXAMPLE = re.compile(r"\.env[.-](example|sample|template|dist)$", re.I)

# An MCP payload field whose VALUE is a command, so it earns the bash rules. "query"
# is deliberately absent: it usually carries a search string, and gating every search
# that mentions a dangerous word is how a gate gets switched off.
_COMMAND_FIELDS = frozenset((
    "command", "cmd", "script", "code", "sql", "statement", "shell", "exec",
))

# Destructive SQL with no client binary in front of it. The _BASH_RULES entry needs
# psql/mysql/sqlite3 to lead, which an MCP database tool never supplies -- it sends
# the statement alone.
_PAYLOAD_DANGER = re.compile(
    r"\b(drop\s+(table|database|schema|index)|truncate\s+table|delete\s+from"
    r"|alter\s+table\s+\w+\s+drop)\b", re.I)

# `\s+` between the keywords is broken by a comment: `DROP /*! TABLE */ users` is
# valid SQL that the pattern above cannot see. Strip comments and collapse whitespace
# before matching, the same normalisation the Bash branch already does for newlines.
# Found by independent review at f7550f1b.
# `/*! ... */` is a MySQL EXECUTABLE comment -- MySQL runs what is inside it, so
# `DROP /*! TABLE */ users` really is `DROP TABLE users`. Stripping it the way an
# ordinary comment is stripped leaves "DROP users", which matches nothing: the
# obfuscation would have survived the fix for it. Unwrap those, strip the rest.
_SQL_EXEC_COMMENT = re.compile(r"/\*!(?:\d+)?(.*?)\*/", re.S)
_SQL_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*|#[^\n]*", re.S)


def _sql_norm(text: str) -> str:
    text = _SQL_EXEC_COMMENT.sub(r" \1 ", text)
    return re.sub(r"\s+", " ", _SQL_COMMENT.sub(" ", text)).strip()

_BASH_COMPILED = [(re.compile(p, re.IGNORECASE), t, r) for p, t, r in _BASH_RULES]
_PATH_COMPILED = [(re.compile(p, re.IGNORECASE), t, r) for p, t, r in _PATH_RULES]

# Tool-name tokens that mean the call leaves this machine or moves money. Matched as
# whole underscore/dash-delimited TOKENS, never substrings: "post" as a substring also
# matches get_posts_by_id, which is a read, and over-gating reads makes the gate get
# switched off. Found by independent review 2026-08-29 (gmail send scored L2).
_OUTWARD_TOKENS = frozenset((
    "send", "post", "reply", "forward", "tweet", "dm", "sms", "broadcast",
    "invite", "share", "comment", "charge", "refund", "payout", "transfer",
    "purchase", "buy", "write", "trash",
))

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _split_camel(name: str) -> str:
    """sendEmail -> send_Email, so token matching sees the verb."""
    return _CAMEL_BOUNDARY.sub("_", name)


# Backslash paths never matched the L3 path rules, which anchor on "/" -- so
# C:\Users\...\.claude\settings.json scored L1 "local file edit". Normalising the
# separator fixes every path rule at once rather than one regex at a time.
def _norm_path(p: str) -> str:
    return p.replace("\\", "/")


def _credential_reference(values) -> bool:
    """True when any of these strings names a credential file.

    The module contract has always been "credential-file references gate regardless
    of verb". Bash honoured it; the tools whose entire job is reading did not.
    """
    # Scalars only was the bug: a credential path one level inside a list or a dict
    # was invisible here, and MCP payloads are nested by nature -- which is exactly
    # the shape this check was added to read. {"paths": [".env"]} scored L2.
    # Found by independent review at f7550f1b.
    flat: list[str] = []
    stack = list(values)
    seen = 0
    while stack and seen < 500:          # bounded: a payload is not a search space
        item = stack.pop()
        seen += 1
        if isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set)):
            stack.extend(item)
        elif isinstance(item, (str, int, float)):
            flat.append(str(item))
    blob = " ".join(flat)
    scrubbed = _CRED_EXAMPLE.sub("", blob)
    return bool(_CRED_TOKEN.search(scrubbed) or _CRED_TOKEN.search(_norm_path(scrubbed)))


GATE_TIER = 3  # tiers >= this require human approval

_HARNESS_INTERNAL = frozenset(("SendMessage", "TaskOutput", "TaskStop", "ListAgents"))


def classify(tool_name: str, tool_input: dict) -> Tuple[int, str]:
    """Return (tier, rule). Never raises for normal input."""
    try:
        if not isinstance(tool_input, dict):
            return 3, "unparseable tool input (fail-safe)"

        if tool_name == "Bash":
            raw = str(tool_input.get("command", ""))
            # A line CONTINUATION is a backslash followed by the newline, and collapsing
            # \s+ alone left the backslash behind: `rm \<newline>-rf /tmp/x` became
            # `rm \ -rf /tmp/x`, which matches no rule and took the L1 default. That is
            # the evasion this normaliser exists to stop, spelled one character
            # differently. Found by independent review of the drain merge, 31/08/2026.
            # Continuations are removed FIRST, then whitespace is collapsed.
            norm = re.sub(r"\\[ \t]*\r?\n", " ", raw)
            norm = re.sub(r"\s+", " ", norm)  # closes newline-evasion

            # QUOTES SPLIT A TOKEN WITHOUT CHANGING WHAT RUNS. bash reassembles
            # `"rm" -rf /` and `r"m" -rf /` into exactly `rm -rf /`, but \brm\b never
            # matches either, so both scored L1 and ran unattended. Measured; both also
            # parse. Found by independent review at a664be4a.
            #
            # Matching a DE-QUOTED copy as well as the literal one can only ever raise a
            # tier, never lower it, so it cannot unblock anything that is gated today.
            # The quoted form is kept too, because removing quotes changes word
            # boundaries and a rule may depend on the original spacing.
            # THREE SPELLINGS OF ONE EVASION, found one round apart. The shell lets a
            # token be split by a newline continuation, by quotes, or by a backslash
            # escape, and reassembles all three into the same command:
            #
            #     rm \<newline>-rf /   "rm" -rf /   r"m" -rf /   r\m -rf /
            #
            # all run `rm -rf /`, and \brm\b matches none of the last three. Measured
            # ungated at L1; bash resolves the first word of each to exactly "rm".
            # Rather than a fourth special case later, the classifier now matches every
            # de-obfuscated form of the command as well as the literal one.
            #
            # This can only ever RAISE a tier, never lower one, so it cannot unblock
            # anything gated today. The literal form is kept in the set because removing
            # quotes or backslashes changes word boundaries, and a rule may depend on the
            # original spacing.
            dequoted = norm.replace('"', "").replace("'", "")
            unescaped = re.sub(r"\\(.)", r"\1", norm)
            both = re.sub(r"\\(.)", r"\1", dequoted)
            candidates = tuple({norm, dequoted, unescaped, both})

            # Credential-file access, verb-independent (scrub example/sample envs first).
            scrubbed = _CRED_EXAMPLE.sub("", norm)
            # Checked against the slash-normalised form too: _CRED_TOKEN anchors on
            # "/credentials" and "/secrets", which a Windows path spells with backslashes.
            # Same blind spot as the Write/Edit path rules below.
            if _CRED_TOKEN.search(scrubbed) or _CRED_TOKEN.search(_norm_path(scrubbed)):
                return 3, "credential-file access"
            for cand in candidates:
                if cand == norm:
                    continue
                sc = _CRED_EXAMPLE.sub("", cand)
                if _CRED_TOKEN.search(sc) or _CRED_TOKEN.search(_norm_path(sc)):
                    return 3, "credential-file access (obfuscation removed)"

            best = (1, "bash (no danger pattern)")
            for rx, tier, rule in _BASH_COMPILED:
                if tier > best[0] and any(rx.search(cand) for cand in candidates):
                    best = (tier, rule)
                    if tier == 3:
                        break
            return best

        if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            path = _norm_path(str(tool_input.get("file_path", "")))
            if _ENV_WRITE.search(path) and not _ENV_WRITE_EXAMPLE.search(path):
                return 3, "write to a .env file"
            for rx, tier, rule in _PATH_COMPILED:
                if rx.search(path):
                    return tier, rule
            return 1, "local file edit"

        if tool_name in ("Read", "Grep", "Glob", "WebFetch", "WebSearch"):
            # These returned L0 without ever looking at what they were aimed at, so
            # reading a private key was tier zero while `cat` of the same file was
            # L3. Exfiltration does not need a write verb. The docstring already
            # promised this behaviour; only the code disagreed.
            # Found by independent review at 1b083a1c.
            if _credential_reference(tool_input.values()):
                return 3, "credential-file access"
            return 0, "read-only"

        # Claude Code's own agent plumbing. SendMessage reaches this machine's
        # sub-agents and the founder's own sessions, never a third party.
        if tool_name in _HARNESS_INTERNAL:
            return 1, f"harness-internal tool: {tool_name}"

        low = tool_name.lower()
        if any(k in low for k in ("deploy", "delete", "remove", "merge", "publish",
                                   "secret", "rotate", "prod", "eval", "script", "exec", "shell")):
            return 3, f"sensitive MCP/tool: {tool_name}"
        # Split camelCase BEFORE lowering. Lowering first collapsed sendEmail to
        # "sendemail", which is not the token "send", so every camelCase MCP server
        # walked through the outward-send check untouched. Review 2026-08-29 round 2.
        if _OUTWARD_TOKENS & set(re.split(r"[^a-z0-9]+", _split_camel(tool_name).lower())):
            return 3, f"outward send/post tool: {tool_name}"
        # The name was the only thing read. An unknown MCP tool's payload -- the part
        # that says what the call actually DOES -- was discarded, so mcp__box__run
        # with {"command": "rm -rf /data"} scored L2 on the strength of its name.
        # Found by independent review at 1b083a1c.
        if _credential_reference(tool_input.values()):
            return 3, f"credential-file reference in {tool_name} payload"
        for key, val in tool_input.items():
            if not isinstance(val, str) or str(key).lower() not in _COMMAND_FIELDS:
                continue
            tier, rule = classify("Bash", {"command": val})
            if tier >= GATE_TIER:
                return 3, f"{tool_name} payload runs: {rule}"
            if _PAYLOAD_DANGER.search(_sql_norm(val)):
                return 3, f"{tool_name} payload: destructive statement"
        return 2, f"non-bash tool: {tool_name}"
    except Exception as exc:  # pragma: no cover - defensive
        return 3, f"classifier error (fail-safe): {exc}"
