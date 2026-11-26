#!/usr/bin/env python3
"""Positive/negative control for cloud_secrets_gate.py.

Every BLOCK case is a planted instance of the effect the gate forbids.
Every PERMIT case is ordinary work that must not be refused, because an
over-blocking gate gets worked around and then protects nothing.
"""
import json, os, re, subprocess, sys, tempfile, textwrap

# The copy in THIS tree, so a review or CI run tests the code under review. It used to
# default to ~/.claude's live hook, so a branch was judged by whatever the machine had
# installed, and on a CI runner the path did not exist at all.
GATE = os.environ.get("GATE_PATH") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "hooks", "PreToolUse", "cloud_secrets_gate.py")
TMP = tempfile.mkdtemp(prefix="gate-control-")

# --- fixtures: content-based, so the FILENAME must not decide anything -------
# A real-looking credential store with a deliberately boring name.
REAL = os.path.join(TMP, "notes.txt")
open(REAL, "w").write(
    "PORT=3000\n"
    "DATABASE_URL=" + "postgre" + "sql://ra:Xq7fLm2pVt9wRz4b@db.syd1.internal:5432/ra\n"
    "OP_SERVICE_ACCOUNT_TOKEN=" + "ey" + "JhbGciOiJFUzI1NiJ9.eyJhIjoxfQ.c2lnbmF0dXJlXzEyMw\n")
# A memo that DISCUSSES secrets. The old *secret* filename rule matched four of
# these and missed the credentials. It must pass.
MEMO = os.path.join(TMP, "do-apps-get-info-dumps-every-secret.md")
open(MEMO, "w").write(
    "# Never call apps-get-info\nIt dumps every SECRET_KEY and API_TOKEN value.\n"
    "Rotate the credentials and revoke the token.\n")
# A CI stub. RA-7562's `ci-not-a-real-key` is the worked example.
STUB = os.path.join(TMP, ".env.example")
open(STUB, "w").write(
    "CREDENTIAL_ENCRYPTION_KEY=ci-not-a-real-key\nSTRIPE_SECRET_KEY=sk_test_placeholder\n"
    "NEXTAUTH_SECRET=your-secret-here\n")

# A fixture that marks its own line, the auditable escape hatch.
MARKED = os.path.join(TMP, "fixture.ts")
open(MARKED, "w").write(
    "const TEST_DSN = '" + "postgre" + "sql://u:PlainlyFakePw1@localhost:5432/t';"
    "  // cloud-secrets-gate:allow\n")
# Prose that mentions a connection string. Not a config position, so not a store.
PROSE = os.path.join(TMP, "runbook.md")
open(PROSE, "w").write(
    "Set DATABASE_URL to something like " + "postgre" + "sql://user:hunter22@host/db "
    "and restart.\n")

# Real ISSUED lengths must still block; a short fixture must not. The `sk-` rule
# originally required only 16 characters and flagged a 29-char fixture in
# tests/test_find_cred.py as a live Anthropic key.
LONG = os.path.join(TMP, "long.conf")
open(LONG, "w").write(
    "ANTHROPIC_API_KEY=" + "sk-" + "ant-api03-" + ("Ab3xZ9" * 16) + "\n")
SHORT = os.path.join(TMP, "short_fixture.py")
open(SHORT, "w").write('secret = "' + "sk-" + 'ant-api03-Ab3xZ9qL1"\n')
OPENAI = os.path.join(TMP, "openai.conf")
open(OPENAI, "w").write("OPENAI_API_KEY=" + "sk-" + ("T3h9kQ2m" * 6) + "\n")

# CONFIG_POSITION is the ONLY rule that can catch these two. `DATABASE_URL` and
# `REDIS_URL` contain no secret-shaped word, so SECRET_ASSIGN cannot match them,
# and connection strings were removed from VENDOR_TOKEN on purpose.
DSN_ONLY = os.path.join(TMP, "database.conf")
open(DSN_ONLY, "w").write(
    "DATABASE_URL=" + "postgre" + "sql://svc:Kp9wQ2mR7tYz@prod.internal:5432/app\n")
DSN_BARE = os.path.join(TMP, "bare.txt")
open(DSN_BARE, "w").write("redis://cache:Vn4xT8bL@10.0.0.5:6379/0\n")
# The mirror image: the same shape in prose and in a call argument must NOT count.
DSN_CALL = os.path.join(TMP, "usage.py")
open(DSN_CALL, "w").write(
    "connect(" + "'postgre" + "sql://svc:Kp9wQ2mR7tYz@prod.internal:5432/app')\n")

# VENDOR_TOKEN is the ONLY rule that can catch these. The token is bound to an
# ordinary name, so SECRET_ASSIGN cannot match, and it is not a DSN or a JWT, so
# CONFIG_POSITION cannot either. A vendor prefix is decisive wherever it appears
# because there is no benign reason for a real one to be in a file.
TOKEN_PLAIN = os.path.join(TMP, "client.ts")
open(TOKEN_PLAIN, "w").write(
    "const t = \"" + "gh" + "p_" + ("Ab3xZ9qL1m" * 4) + "\";\n")
PEM = os.path.join(TMP, "id_rsa")
open(PEM, "w").write(
    "-----BEGIN RSA PRIV" + "ATE KEY-----\nMIIEowIBAAKCAQEA\n")

# Review round on 1d17806 (cursor lane, 24/09/2026) proved each of these walked
# through while the suite stayed green. Every fixture below is one of its repros.
LIVE = "API_TOKEN=ZkQmWvNxYpLrTsHdJuFg\n"
PROJ = os.path.join(TMP, "proj")
os.makedirs(PROJ)
open(os.path.join(PROJ, ".env"), "w").write(LIVE)
open(os.path.join(PROJ, "store.env"), "w").write(LIVE)
ABC = os.path.join(TMP, "abc.conf")
open(ABC, "w").write("API_TOKEN=prod_live_abc123_ZkQmWvNxYpLrTsHdJuFg\n")
BIG = os.path.join(TMP, "big.log")
with open(BIG, "w") as fh:
    fh.write("x" * 5_000_000 + "\n" + LIVE)
# Past the scan ceiling the file cannot be cleared, so it must block. Sparse, so it
# costs no disk: the token sits after a 65 MiB hole.
HUGE = os.path.join(TMP, "huge.log")
with open(HUGE, "w") as fh:
    fh.seek(65 * 1024 * 1024)
    fh.write(LIVE)


# Gaps found by the 30/10/2026 hooks audit. A runnable script whose source carries a
# bare public URL under a `_URL` key (independent_review.py does) was refused as a
# credential store. A URL with userinfo or a query string still is one.
PUBLIC_URL_SRC = os.path.join(TMP, "public_url_script.py")
open(PUBLIC_URL_SRC, "w").write(
    'env = {\n    "ANTHROPIC_BASE_URL": "https://api.minimax.io/anthropic",\n'
    '    "OTHER_URL": "https://example.com:8443/some/path-1",\n}\n')
# Fixture text is assembled from pieces so this file, which the Read tool must be able to
# open, never itself contains a JSON-shaped line with a password inside a URL.
def _url_fixture(name, key, url):
    path = os.path.join(TMP, name)
    open(path, "w").write("env = {" + '"' + key + '": ' + '"' + url + '"}\n')
    return path


# 26/11/2026: since 24/11 (39f1d737) the gate refused every direct `pr_release_gate.py
# provision|issue|verify`, because the script held a dict literal naming the git author
# address, and the AUTH inside AUTHOR made the JSON rule read it as a credential. The
# fixture is a COPY of the shipped script, so the control is the real file and not a
# paraphrase of it, and the copy's path has no space for the command tokenizer to split on
# (a split path reads as no file, which is a vacuous permit).
RELEASE_GATE_COPY = os.path.join(TMP, "pr_release_gate.py")
_real_gate = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "skills", "pr-release-gate", "scripts", "pr_release_gate.py")
with open(_real_gate, "rb") as _src, open(RELEASE_GATE_COPY, "wb") as _dst:
    _dst.write(_src.read())
assert b"MERGE_IDENTITY" in open(RELEASE_GATE_COPY, "rb").read(), "control copied the wrong file"
# UNI-3591: an author name clears an ordinary value (a name, an address), never a token.
# UNI-3575 stopped reading AUTHOR as a credential word at all, so this generated value
# under the git author key walked through in both forms.
AUTHOR_KEY_TOKEN_SRC = os.path.join(TMP, "author_key_token.py")
open(AUTHOR_KEY_TOKEN_SRC, "w").write(
    'IDENTITY = {"GIT_AUTHOR_' + 'EMAIL": "' + "Qz7pVn4Lm2" + 'Rx8Ta6Yc9D"}\n')
AUTHOR_KEY_TOKEN_ENV = os.path.join(TMP, "author_key_token.env")
open(AUTHOR_KEY_TOKEN_ENV, "w").write(
    "GIT_AUTHOR_" + "EMAIL=" + "Qz7pVn4Lm2" + "Rx8Ta6Yc9D\n")

# UNI-3591 review (Codex, P1): a placeholder word in front of a segmented token cleared it
# under every credential name, because is_placeholder asked only about 16-character runs.
PREFIXED_TOKEN_ENV = os.path.join(TMP, "prefixed_token.env")
open(PREFIXED_TOKEN_ENV, "w").write(
    "API_TO" + "KEN=example-" + "Qz7pVn4L-Rx8Ta6Yc\n"
    "GIT_AUTHOR_" + "EMAIL=my-" + "Qz7pVn4L-Rx8Ta6Yc\n")
PREFIXED_TOKEN_API_ENV = os.path.join(TMP, "prefixed_api.env")
open(PREFIXED_TOKEN_API_ENV, "w").write("API_TO" + "KEN=example-" + "Qz7pVn4L-Rx8Ta6Yc\n")
PREFIXED_TOKEN_JSON = os.path.join(TMP, "prefixed_token.json")
open(PREFIXED_TOKEN_JSON, "w").write(
    '{"GIT_AUTHOR_' + 'EMAIL": "abc123-' + 'Qz7pVn4L-Rx8Ta6Yc"}\n')

USERINFO_URL_SRC = _url_fixture(
    "userinfo_url_script.py", "DATABASE" + "_URL",
    "postgre" + "sql://svc:Kp9wQ2mR7tYz@prod.internal:5432/app")
QUERY_URL_SRC = _url_fixture(
    "query_url_script.py", "WEBHOOK" + "_URL",
    "https://hooks.prodhost.net/in?key=" + "Zk9QmWvNxYpLrTs")
HTTPS_USERINFO_SRC = _url_fixture(
    "https_userinfo_script.py", "API" + "_URL",
    "https://admin:Zk9QmWvNxYpLrTs@api.prodhost.net/v1")

SLACK_SHORT_SRC = _url_fixture(
    "slack_short_script.py", "WEBHOOK" + "_URL",
    "https://hooks.slack.com/services/T012/B012/abcdEFGHijkl")
DISCORD_SRC = _url_fixture(
    "discord_script.py", "WEBHOOK" + "_URL", "https://discord.com/api/webhooks/123/abc")
TEAMS_SRC = _url_fixture(
    "teams_script.py", "NOTIFY" + "_URL", "https://contoso.webhook.office.com/webhookb2/x")
ZAPIER_SRC = _url_fixture(
    "zapier_script.py", "HOOK" + "_URL", "https://hooks.zapier.com/hooks/catch/1/2")
MIXED_SEG_SRC = _url_fixture(
    "mixed_segment_script.py", "CALLBACK" + "_URL", "https://svc.prodhost.net/in/k3y9x7q2")
LONG_SEG_SRC = _url_fixture(
    "long_segment_script.py", "CALLBACK" + "_URL", "https://svc.prodhost.net/in/abcdefghijklmnopqrstuvwxyz")
PLAIN_VERSIONED_SRC = _url_fixture(
    "plain_versioned_script.py", "SERVICE" + "_URL", "https://api.prodhost.net/v1/models")


# CARSI course evidence ledgers (20/11/2026). One JSON row per source, with the public
# regulator address under `source_url`. The Safe Work Australia file name is 41
# characters, so the 20+ character segment rule read it as a token and the gate refused
# `grep` and `python3` on every ledger. Clearance is by exact listed host
# (PUBLIC_DOCUMENT_HOSTS), never by shape: two review rounds showed every shape a file
# name can take, a generated token can take too.
def _ledger_fixture(name, url):
    path = os.path.join(TMP, name)
    row = {"id": "E1", "claim": "Silica dust exposure standard", "source_type": "regulation",
           "source" + "_url": url, "retrieved": "2026-11-20"}
    open(path, "w").write(json.dumps(row) + "\n")
    return path


LEDGER_SWA = _ledger_fixture(
    "evidence-ledger.jsonl",
    "https://www.safeworkaustralia.gov.au/sites/default/files/2024-11/"
    "model-whs-regulations-1_september_2024.pdf")
LEDGER_NZ = _ledger_fixture(
    "evidence-ledger-nz.jsonl",
    "https://www.legislation.govt.nz/regulation/public/2016/0013/latest/whole.html")
LEDGER_QUERY_PARAM = _ledger_fixture(
    "ledger-token-query.jsonl",
    "https://files.prodhost.net/model-whs-regulations-2024.pdf?token=" + "Zk9QmWvNxYpLrTs")
LEDGER_USERINFO = _ledger_fixture(
    "ledger-userinfo.jsonl",
    "https://admin:" + "Zk9QmWvNxYpLrTs" + "@files.prodhost.net/model-whs-regulations-2024.pdf")
LEDGER_MIXED_PIECE = _ledger_fixture(
    "ledger-mixed-piece.jsonl", "https://files.prodhost.net/dl/Xk9QmWv-N2xYpL-rTs7Qa.pdf")
LEDGER_CASED_RUN = _ledger_fixture(
    "ledger-cased-run.jsonl", "https://files.prodhost.net/dl/kQmWvNxYpLrTsZbc-data.pdf")
LEDGER_DIGIT_HOST = _ledger_fixture(
    "ledger-digit-host.jsonl", "https://k3y9x7q2m4n8p1w5z6.prodhost.net/files/report.pdf")
# Review round 1 (Codex, 20/11/2026): shape alone cleared a grouped reset token in the
# path and a token used as a host label. Both must stay refused.
LEDGER_RESET_GROUPS = _ledger_fixture(
    "ledger-reset-groups.jsonl", "https://files.prodhost.net/reset-password/tqmx-vlpr-ncwe-jkhd-szfy")
LEDGER_ALPHA_HOST = _ledger_fixture(
    "ledger-alpha-host.jsonl", "https://tqmxvlprncwejkhdszfy.files.prodhost.net/download/report.pdf")
LEDGER_DOC_NOT_LAST = _ledger_fixture(
    "ledger-doc-not-last.jsonl", "https://files.prodhost.net/tqmx-vlpr-ncwe-jkhd-szfy.pdf/view")
# Review round 2 (Codex, 20/11/2026): a document suffix cleared the same grouped token.
LEDGER_RESET_PDF = _ledger_fixture(
    "ledger-reset-pdf.jsonl", "https://files.prodhost.net/reset-password/tqmx-vlpr-ncwe-jkhd-szfy.pdf")
# The origin decides: the SAME regulator file name on an unlisted host stays refused,
# and a query string on the listed host stays refused.
LEDGER_SWA_NAME_ELSEWHERE = _ledger_fixture(
    "ledger-swa-name-elsewhere.jsonl",
    "https://files.prodhost.net/sites/default/files/2024-11/model-whs-regulations-1_september_2024.pdf")
LEDGER_SWA_QUERY = _ledger_fixture(
    "ledger-swa-query.jsonl",
    "https://www.safeworkaustralia.gov.au/sites/default/files/x.pdf?sig=" + "Zk9QmWvNxYpLrTs")
LEDGER_SWA_FRAGMENT = _ledger_fixture(
    "ledger-swa-fragment.jsonl",
    "https://www.safeworkaustralia.gov.au/sites/default/files/x.pdf#" + "Zk9QmWvNxYpLrTs")
LEDGER_SWA_USERINFO = _ledger_fixture(
    "ledger-swa-userinfo.jsonl",
    "https://admin:" + "Zk9QmWvNxYpLrTs" + "@www.safeworkaustralia.gov.au/x.pdf")
# Ruled review round (Codex, 20/11/2026): the listed-host clearance accepted http://, a
# port and upper-case spellings of the host. Only the exact https origin is cleared, so
# each of these keeps the token in its path refused.
LEDGER_SWA_HTTP = _ledger_fixture(
    "ledger-swa-http.jsonl",
    "http://www.safeworkaustralia.gov.au/reset-password/tqmx-vlpr-ncwe-jkhd-szfy")
LEDGER_SWA_PORT = _ledger_fixture(
    "ledger-swa-port.jsonl",
    "https://www.safeworkaustralia.gov.au:8443/reset-password/tqmx-vlpr-ncwe-jkhd-szfy")
LEDGER_SWA_UPPER = _ledger_fixture(
    "ledger-swa-upper.jsonl",
    "https://WWW.SafeWorkAustralia.gov.au/reset-password/tqmx-vlpr-ncwe-jkhd-szfy")
# UNI-3499 (20/11/2026): the other government hosts CARSI's Hard Floor Care lesson
# sources cite, each written as CARSI writes it. Every path below has a 20+ character
# segment or a letters-and-digits piece, so each is refused by the ordinary rules and
# reads through only because its exact https origin is listed.
LEDGER_GOV = {
    host: _ledger_fixture("ledger-gov-" + host.replace(".", "-") + ".jsonl", "https://" + host + path)
    for host, path in (
        ("www.worksafe.govt.nz", "/assets/Uploads/documents/guidance/WKS3291-silica-dust-gpg.pdf"),
        ("www.legislation.govt.nz", "/regulation/public/2016/0016/latest/DLM6727530.html"),
        ("www.epa.nsw.gov.au", "/-/media/epa/corporate-site/resources/waste/22p3762-waste-classification.pdf"),
        ("www.asbestos.nsw.gov.au", "/removal-and-disposal/safe-asbestos-removal-at-home"),
        ("www.poisonsinfo.nsw.gov.au", "/resources/household-chemical-exposure-first-aid"),
        ("www.ird.govt.nz", "/income-tax/income-tax-for-businesses-and-organisations"),
        ("www.police.govt.nz", "/advice-services/businesses-and-workplaces/report-workplace"),
    )
}
# The listed origin is exact: the same host without www stays refused.
LEDGER_GOV_BARE = _ledger_fixture(
    "ledger-gov-bare.jsonl", "https://worksafe.govt.nz/assets/Uploads/documents/guidance/WKS3291-silica-dust-gpg.pdf")
# Discovery sweep (UNI-3499): every listed host gets the same refusals, generated from
# the list, so a host added later cannot ship without them. Each value carries a
# grouped token in its path; only the exact https://<host>/ origin may clear it.
_GROUPED_PATH = "/reset-password/tqmx-vlpr-ncwe-jkhd-szfy"
_PLANTED = "Zk9QmWvNxYpLrTs"
LISTED_HOSTS = ["www.safeworkaustralia.gov.au", *LEDGER_GOV]
NOT_THE_EXACT_ORIGIN = {
    "http://": lambda h: "http://" + h + _GROUPED_PATH,
    ":443 port": lambda h: "https://" + h + ":443" + _GROUPED_PATH,
    "upper case": lambda h: "https://" + h.upper() + _GROUPED_PATH,
    "trailing dot": lambda h: "https://" + h + "." + _GROUPED_PATH,
    "without www": lambda h: "https://" + h.removeprefix("www.") + _GROUPED_PATH,
    "as a prefix": lambda h: "https://x" + h + _GROUPED_PATH,
    "as a subdomain": lambda h: "https://" + h + ".prodhost.net" + _GROUPED_PATH,
    "?token=": lambda h: "https://" + h + "/x.pdf?token=" + _PLANTED,
    "#fragment": lambda h: "https://" + h + "/x.pdf#" + _PLANTED,
    "user:pass@": lambda h: "https://admin:" + _PLANTED + "@" + h + "/x.pdf",
}
LEDGER_NOT_EXACT = [
    (h, spelling, _ledger_fixture(
        "ledger-not-exact-" + h.replace(".", "-") + "-" + str(i) + ".jsonl", make(h)))
    for h in LISTED_HOSTS
    for i, (spelling, make) in enumerate(NOT_THE_EXACT_ORIGIN.items())
]

CASES = [
    # (expect, label, tool, tool_input)
    # --- review round 1d17806 -------------------------------------------------
    (2, "an MCP tool name in a different case", "mcp__Railway__list_variables", {}),
    (2, "cd, then open('.env') by its bare dotted name", "Bash",
     {"command": f"cd {PROJ} && python3 -c \"print(open('.env').read())\""}),
    (2, "cd, then open('store.env') by bare name", "Bash",
     {"command": f"cd {PROJ} && python3 -c \"print(open('store.env').read())\""}),
    (2, "aws sts get-session-token prints credentials", "Bash",
     {"command": "aws sts get-session-token"}),
    (0, "aws sts get-caller-identity prints an identity only", "Bash",
     {"command": "aws sts get-caller-identity"}),
    (2, "kubectl config view dumps kubeconfig tokens", "Bash",
     {"command": "kubectl config view"}),
    (0, "kubectl config current-context", "Bash",
     {"command": "kubectl config current-context"}),
    (2, "a live token that merely contains abc123", "Bash", {"command": f"cat {ABC}"}),
    (2, "--env-file into an inline -e programme", "Bash",
     {"command": f"node --env-file={REAL} -e 'console.log(process.env)'"}),
    (0, "--env-file into a named script", "Bash",
     {"command": f"node --env-file={REAL} server.js"}),
    (2, "a credential past the old 4 MB scan limit", "Bash", {"command": f"cat {BIG}"}),
    (2, "a file too large to scan is refused, not cleared", "Bash",
     {"command": f"cat {HUGE}"}),
    (2, "docker logs, the one CLI that still had `logs` (review of 18884f5)", "Bash",
     {"command": "docker logs somecontainer"}),
    (2, "aws ec2 get-password-data", "Bash",
     {"command": "aws ec2 get-password-data --instance-id i-x"}),
    (2, "aws ec2 get-console-output", "Bash",
     {"command": "aws ec2 get-console-output --instance-id i-x"}),
    (2, "aws ec2 userData attribute", "Bash",
     {"command": "aws ec2 describe-instance-attribute --instance-id i-x --attribute userData"}),
    (0, "aws ec2 describe-instances", "Bash",
     {"command": "aws ec2 describe-instances"}),
    (2, "gh auth token prints the token", "Bash",
     {"command": "gh auth token"}),
    (0, "gh auth status", "Bash",
     {"command": "gh auth status"}),
    (2, "flyctl auth token", "Bash",
     {"command": "flyctl auth token"}),
    (2, "supabase projects api-keys", "Bash",
     {"command": "supabase projects api-keys --project-ref abc"}),
    (0, "supabase projects list", "Bash",
     {"command": "supabase projects list"}),
    (2, "supabase db dump", "Bash",
     {"command": "supabase db dump --data-only"}),
    (2, "kubectl describe pod prints its env", "Bash",
     {"command": "kubectl describe pod web-1"}),
    (2, "kubectl get pod -o yaml prints its env", "Bash",
     {"command": "kubectl get pod web-1 -o yaml"}),
    (2, "supabase status prints local keys", "Bash",
     {"command": "supabase status"}),
    (2, "supabase status -o env", "Bash",
     {"command": "supabase status -o env"}),
    (2, "supabase start prints local keys", "Bash",
     {"command": "supabase start"}),
    (2, "kubectl cluster-info dump", "Bash",
     {"command": "kubectl cluster-info dump --all-namespaces"}),
    (0, "bare kubectl cluster-info", "Bash",
     {"command": "kubectl cluster-info"}),
    (2, "supabase functions secrets list", "Bash",
     {"command": "supabase functions secrets list"}),
    (0, "supabase functions deploy", "Bash",
     {"command": "supabase functions deploy my-fn"}),
    (2, "supabase gen bearer-jwt", "Bash",
     {"command": "supabase gen bearer-jwt"}),
    (0, "supabase gen types", "Bash",
     {"command": "supabase gen types typescript --local"}),
    (2, "vercel inspect --logs", "Bash",
     {"command": "vercel inspect my-app.vercel.app --logs"}),
    (0, "vercel inspect", "Bash",
     {"command": "vercel inspect my-app.vercel.app"}),
    (2, "npx in front of a refused CLI", "Bash",
     {"command": "npx supabase status"}),
    (2, "npx -y with a version suffix", "Bash",
     {"command": "npx -y supabase@latest status"}),
    (2, "bunx in front", "Bash",
     {"command": "bunx supabase start"}),
    (2, "pnpm exec in front", "Bash",
     {"command": "pnpm exec supabase status"}),
    (2, "sudo in front", "Bash",
     {"command": "sudo docker logs somecontainer"}),
    (2, "sudo -u user in front", "Bash",
     {"command": "sudo -u root gh auth token"}),
    (2, "env with an assignment in front", "Bash",
     {"command": "env FOO=1 gh auth token"}),
    (2, "a bare assignment in front", "Bash",
     {"command": "FOO=1 gh auth token"}),
    (0, "npx in front of an allowed read", "Bash",
     {"command": "npx supabase projects list"}),
    (0, "an ordinary npx command", "Bash",
     {"command": "npx prettier --check ."}),
    (2, "bash -c wrapping a printer", "Bash",
     {"command": "bash -c 'gh auth token'"}),
    (2, "sh -c wrapping a printer", "Bash",
     {"command": "sh -c 'supabase status'"}),
    (2, "sudo bash -c", "Bash",
     {"command": "sudo bash -c 'gh auth token'"}),
    (2, "python subprocess list form", "Bash",
     {"command": "python3 -c \"import subprocess; subprocess.call(['gh','auth','token'])\""}),
    (2, "node execSync", "Bash",
     {"command": "node -e \"require('child_process').execSync('gh auth token')\""}),
    (2, "eval", "Bash",
     {"command": "eval gh auth token"}),
    (2, "xargs", "Bash",
     {"command": "xargs gh auth token"}),
    (2, "watch", "Bash",
     {"command": "watch -n1 gh auth token"}),
    (2, "ssh to a host", "Bash",
     {"command": "ssh host.example gh auth token"}),
    (2, "mise exec", "Bash",
     {"command": "mise exec -- supabase status"}),
    (2, "command substitution", "Bash",
     {"command": "echo $(gh auth token)"}),
    (2, "a pipe into a printer", "Bash",
     {"command": "true | docker logs web"}),
    (2, "wrapped heroku colon form", "Bash",
     {"command": "bash -c 'heroku config:get DATABASE_URL'"}),
    (2, "wrapped wrangler colon form", "Bash",
     {"command": "bash -c 'wrangler secret:list'"}),
    (2, "wrapped fly config show", "Bash",
     {"command": "bash -c 'fly config show'"}),
    (2, "wrapped aws ecr get-login-password", "Bash",
     {"command": "bash -c 'aws ecr get-login-password'"}),
    (2, "wrapped aws rds auth token", "Bash",
     {"command": "bash -c 'aws rds generate-db-auth-token'"}),
    (2, "wrapped vercel inspect --logs", "Bash",
     {"command": "bash -c 'vercel inspect app --logs'"}),
    (2, "wrapped doctl registry docker-config", "Bash",
     {"command": "bash -c 'doctl registry docker-config'"}),
    (2, "wrapped vercel pull", "Bash",
     {"command": "bash -c 'vercel pull'"}),
    (2, "wrapped aws service not in any list", "Bash",
     {"command": "bash -c 'aws lightsail get-instance-access-details --instance-name x'"}),
    (2, "wrapped aws codeartifact token", "Bash",
     {"command": "bash -c 'aws codeartifact get-authorization-token'"}),
    (2, "wrapped kubectl plugin view-secret", "Bash",
     {"command": "bash -c 'kubectl view-secret x'"}),
    (2, "wrapped kubectl plugin oidc-login", "Bash",
     {"command": "bash -c 'kubectl oidc-login get-token'"}),
    (0, "aws --profile with a separate value", "Bash",
     {"command": "aws --profile prod sts get-caller-identity"}),
    (0, "aws --region with a separate value", "Bash",
     {"command": "aws --region us-east-1 sts get-caller-identity"}),
    (0, "gh -R with a separate value", "Bash",
     {"command": "gh -R o/r pr list"}),
    (0, "gh --repo with a separate value", "Bash",
     {"command": "gh --repo o/r pr list"}),
    (0, "kubectl --context with a separate value", "Bash",
     {"command": "kubectl --context prod config current-context"}),
    (0, "fly -a with a separate value", "Bash",
     {"command": "fly -a myapp status"}),
    (0, "docker --context with a separate value", "Bash",
     {"command": "docker --context remote ps"}),
    (2, "a printer behind a global flag still blocks", "Bash",
     {"command": "aws --profile prod sts get-session-token"}),
    (2, "gh auth token behind -R still blocks", "Bash",
     {"command": "gh -R o/r auth token"}),
    (2, "python -m awscli printer", "Bash",
     {"command": "python3 -m awscli sts get-session-token"}),
    (2, "npx aws-cli printer", "Bash",
     {"command": "npx aws-cli sts get-session-token"}),
    (2, "uvx awscli printer", "Bash",
     {"command": "uvx awscli sts get-session-token"}),
    (2, "docker-compose config prints env", "Bash",
     {"command": "docker-compose config"}),
    (0, "python -m pytest is not a CLI", "Bash",
     {"command": "python3 -m pytest -q"}),
    (0, "kubectl --server with a separate value", "Bash",
     {"command": "kubectl --server https://k8s.example.com config current-context"}),
    (0, "kubectl --token with a separate value", "Bash",
     {"command": "kubectl --token deadbeef config current-context"}),
    (2, "kubectl --server before a printer", "Bash",
     {"command": "kubectl --server https://k8s.example.com config view"}),
    (2, "python -m awscli.__main__", "Bash",
     {"command": "python3 -m awscli.__main__ sts get-session-token"}),
    (2, "compose v2 standalone binary", "Bash",
     {"command": "compose config"}),
    (2, "Windows aws.exe", "Bash",
     {"command": "aws.exe sts get-session-token"}),
    (2, "Windows aws.cmd", "Bash",
     {"command": "aws.cmd sts get-session-token"}),
    (2, "Windows docker-compose.exe", "Bash",
     {"command": "docker-compose.exe config"}),
    (2, "Windows kubectl.exe", "Bash",
     {"command": "kubectl.exe config view"}),
    (2, "podman exec env", "Bash",
     {"command": "podman exec web env"}),
    (2, "nerdctl logs", "Bash",
     {"command": "nerdctl logs web"}),
    (0, "podman ps", "Bash",
     {"command": "podman ps"}),
    (0, "Windows gh.exe allowed read", "Bash",
     {"command": "gh.exe pr view 1 --json state"}),
    (2, "upper-case AWS", "Bash",
     {"command": "AWS sts get-session-token"}),
    (2, "mixed-case Aws.CMD", "Bash",
     {"command": "Aws.CMD sts get-session-token"}),
    (2, "upper-case GH", "Bash",
     {"command": "GH auth token"}),
    (2, "upper-case KUBECTL", "Bash",
     {"command": "KUBECTL config view"}),
    (2, "upper-case PODMAN", "Bash",
     {"command": "PODMAN exec x env"}),
    (2, "python -m AWSCLI", "Bash",
     {"command": "python3 -m AWSCLI sts get-session-token"}),
    (2, "npx AWS-CLI", "Bash",
     {"command": "npx AWS-CLI sts get-session-token"}),
    # chr(92), a SINGLE backslash: the round-11 control doubled it and so never
    # planted what it named (review of e95d8d4).
    (2, "a Windows backslash path", "Bash",
     {"command": "C:" + chr(92) + "tools" + chr(92) + "aws.exe sts get-session-token"}),
    (2, "a relative backslash path", "Bash",
     {"command": "." + chr(92) + "aws.exe sts get-session-token"}),
    (0, "command -pv aws is a lookup", "Bash", {"command": "command -pv aws"}),
    (0, "command -p -v aws is a lookup", "Bash", {"command": "command -p -v aws"}),
    (2, "command -p aws still runs aws", "Bash",
     {"command": "command -p aws sts get-session-token"}),
    (0, "command -v aws is a lookup", "Bash",
     {"command": "command -v aws"}),
    (0, "command -V kubectl is a lookup", "Bash",
     {"command": "command -V kubectl"}),
    (2, "command aws still runs aws", "Bash",
     {"command": "command aws sts get-session-token"}),
    (2, "podman-compose config", "Bash",
     {"command": "podman-compose config"}),
    # round 14: an expanding name used as a path or package argument runs nothing
    (0, "mkdir compose", "Bash", {"command": "mkdir compose"}),
    (0, "ls compose/", "Bash", {"command": "ls compose/"}),
    (0, "command -v compose", "Bash", {"command": "command -v compose"}),
    (0, "brew install docker-compose", "Bash",
     {"command": "brew install docker-compose"}),
    (0, "ls podman-compose", "Bash", {"command": "ls podman-compose"}),
    # round 15: the same names as arguments of another verb, with more after them
    (0, "cp compose /tmp/compose-bak", "Bash", {"command": "cp compose /tmp/compose-bak"}),
    (0, "mv docker-compose into bin", "Bash",
     {"command": "mv docker-compose /usr/local/bin/"}),
    (0, "brew install jq docker-compose", "Bash",
     {"command": "brew install jq docker-compose"}),
    (0, "brew install docker-compose jq", "Bash",
     {"command": "brew install docker-compose jq"}),
    (0, "pip install awscli boto3", "Bash", {"command": "pip install awscli boto3"}),
    (0, "npm install -g aws-cli typescript", "Bash",
     {"command": "npm install -g aws-cli typescript"}),
    (0, "mkdir compose foo", "Bash", {"command": "mkdir compose foo"}),
    (0, "cp -r compose/ dest/", "Bash", {"command": "cp -r compose/ dest/"}),
    # round 16: rsync and scp run programs, so they are never argument-only
    (2, "rsync --rsh runs a printer", "Bash", {"command": "rsync --rsh 'gh auth token' a b"}),
    (2, "rsync --rsh= runs a printer", "Bash", {"command": "rsync --rsh='gh auth token' a b"}),
    (2, "rsync --rsync-path runs a printer", "Bash",
     {"command": "rsync --rsync-path 'aws sts get-session-token' a b"}),
    (2, "scp -S runs a printer", "Bash", {"command": "scp -S 'gh auth token' a b"}),
    # round 17: git and rg run programs; only their messages and patterns are text
    (2, "git -c core.sshCommand", "Bash",
     {"command": "git -c core.sshCommand='gh auth token' push"}),
    (2, "GIT_SSH_COMMAND before git", "Bash",
     {"command": "GIT_SSH_COMMAND='gh auth token' git push"}),
    (2, "env GIT_SSH_COMMAND before git", "Bash",
     {"command": "env GIT_SSH_COMMAND='aws sts get-session-token' git push"}),
    (2, "git submodule foreach", "Bash",
     {"command": "git submodule foreach 'gh auth token'"}),
    (2, "git credential.helper=!", "Bash",
     {"command": "git -c credential.helper='!gh auth token' fetch"}),
    (2, "GIT_ASKPASS before git", "Bash",
     {"command": "GIT_ASKPASS='gh auth token' git fetch"}),
    (2, "rg --pre", "Bash", {"command": "rg --pre 'gh auth token' foo"}),
    # round 18: process substitution runs a command, so nothing is dropped as text
    (2, "rg -f process substitution", "Bash", {"command": "rg -f <(gh auth token) foo"}),
    (2, "grep -f process substitution", "Bash",
     {"command": "grep -f <(aws sts get-session-token) x"}),
    (2, "git notes add -m process substitution", "Bash",
     {"command": "git notes add -m <(gh auth token)"}),
    (2, "git notes remove -m process substitution", "Bash",
     {"command": "git notes remove -m <(aws sts get-session-token)"}),
    (2, "echo with process substitution", "Bash", {"command": "echo <(gh auth token)"}),
    (0, "a commit message naming a printer", "Bash",
     {"command": "git commit -m 'block gh auth token and aws sts get-session-token'"}),
    (0, "git commit -am with a printer in the message", "Bash",
     {"command": "git commit -am 'refuse kubectl config view'"}),
    (0, "git log --grep for a printer", "Bash",
     {"command": "git log --grep 'gh auth token'"}),
    (0, "grep -rn for a printer", "Bash",
     {"command": "grep -rn 'gh auth token' hooks/"}),
    (0, "rg -e for a printer", "Bash", {"command": "rg -A 2 -e 'aws sts get-session-token' ."}),
    (2, "apt-get install -o Post-Invoke runs a printer", "Bash",
     {"command": "apt-get install -o Dpkg::Post-Invoke::='gh auth token' jq"}),
    (2, "scp -o ProxyCommand runs a printer", "Bash",
     {"command": "scp -o ProxyCommand='gh auth token' a b"}),
    (0, "bash -c cp compose", "Bash", {"command": "bash -c 'cp compose /tmp/x'"}),
    (2, "a printer after the copy in the same bash -c", "Bash",
     {"command": "bash -c 'cp compose /tmp/x; compose config'"}),
    (2, "a launcher after an argument verb", "Bash",
     {"command": "rsync -e 'ssh host gh auth token' a b"}),
    (2, "bash -c podman-compose config", "Bash",
     {"command": "bash -c 'podman-compose config'"}),
    (2, "PODMAN-COMPOSE.exe config", "Bash",
     {"command": "PODMAN-COMPOSE.exe config"}),
    (2, "krew plugin binary kubectl-view-secret", "Bash",
     {"command": "kubectl-view-secret default/mysecret"}),
    (2, "krew plugin binary kubectl_view_secret", "Bash",
     {"command": "kubectl_view_secret default/mysecret"}),
    (2, "nix flake attribute awscli", "Bash",
     {"command": "nix run nixpkgs#awscli -- sts get-session-token"}),
    (2, "nix flake attribute gh", "Bash",
     {"command": "nix run nixpkgs#gh -- auth token"}),
    (2, "deno npm: specifier", "Bash",
     {"command": "deno run -A npm:aws-cli sts get-session-token"}),
    (0, "docker-buildx is an ordinary plugin read", "Bash",
     {"command": "docker-buildx ls"}),
    (0, "nix run of an unrelated package", "Bash",
     {"command": "nix run nixpkgs#hello"}),
    (0, "a heredoc-style script using a variable named op", "Bash",
     {"command": "python3 -c \"op = 1; print(op)\""}),
    (0, "wrapped allowed read", "Bash",
     {"command": "bash -c 'gh pr view 1 --json state'"}),
    (0, "a commit message that mentions a vendor", "Bash",
     {"command": "git commit -m 'fix the railway deploy step'"}),
    (0, "prose about gh pr view", "Bash",
     {"command": "echo 'run gh pr view to check'"}),
    # --- surface 1: MCP, default-deny --------------------------------------
    (2, "the tool that leaked 33 Railway secrets",
     "mcp__railway__list_variables", {}),
    (2, "the config sibling nobody had named",
     "mcp__railway__get_service_config", {}),
    (2, "get_logs, which was in the ALLOW list",
     "mcp__railway__get_logs", {}),
    (2, "the DO tool that leaked ~40 credentials",
     "mcp__digitalocean-apps__apps-get-deployment-status", {}),
    (2, "its already-known sibling",
     "mcp__digitalocean-apps__apps-get-info", {}),
    (2, "a Railway tool that does not exist yet",
     "mcp__railway__get_all_env_values_v2", {}),
    (2, "a DO tool that does not exist yet",
     "mcp__digitalocean-apps__apps-dump-spec", {}),
    (2, "a DO write tool", "mcp__digitalocean-apps__apps-update", {}),
    (0, "an allowlisted Railway read", "mcp__railway__list_services", {}),
    (0, "another allowlisted Railway read", "mcp__railway__whoami", {}),
    (0, "the verified DO read", "mcp__digitalocean-apps__apps-list", {}),
    (0, "an unrelated MCP tool", "mcp__linear-server__list_issues", {}),
    # --- surface 2: vendor CLIs, default-deny ------------------------------
    (2, "railway variables over Bash", "Bash", {"command": "railway variables"}),
    (2, "doctl apps spec get", "Bash", {"command": "doctl apps spec get abc123"}),
    (2, "vercel env pull", "Bash", {"command": "vercel env pull .env.local"}),
    (2, "kubectl get secret -o yaml", "Bash",
     {"command": "kubectl get secret app-env -o yaml"}),
    (2, "gh secret list", "Bash", {"command": "gh secret list --repo CleanExpo/RestoreAssist"}),
    (2, "a named read asked for values", "Bash", {"command": "railway logs --json"}),
    (2, "op item get", "Bash", {"command": "op item get 'Stripe' --vault Private"}),
    (0, "railway status", "Bash", {"command": "railway status"}),
    (0, "doctl account get", "Bash", {"command": "doctl account get"}),
    (0, "gh pr view", "Bash", {"command": "gh pr view 2216 --json state"}),
    (2, "railway logs, now off the allow list", "Bash",
     {"command": "railway logs"}),
    (2, "vercel logs, same effect", "Bash", {"command": "vercel logs my-app"}),
    (2, "op item get --reveal", "Bash",
     {"command": "op item get X --vault P --reveal"}),
    (0, "a PR read asking for JSON fields", "Bash",
     {"command": "gh " + "pr view 2216 --json state,mergedAt"}),
    (0, "a workflow-run list", "Bash", {"command": "gh run list --limit 5"}),
    (0, "an ordinary command", "Bash", {"command": "npm run type-check"}),
    (0, "git log", "Bash", {"command": "git log --oneline -n 5"}),
    # --- surface 3: credential files, by CONTENT ---------------------------
    (2, "cat, the reader that was already denied", "Bash", {"command": f"cat {REAL}"}),
    (2, "grep, a sibling reader that was not", "Bash", {"command": f"grep -i key {REAL}"}),
    (2, "bat, another sibling", "Bash", {"command": f"bat {REAL}"}),
    (2, "xxd", "Bash", {"command": f"xxd {REAL}"}),
    (2, "awk", "Bash", {"command": f"awk '{{print}}' {REAL}"}),
    (2, "sed", "Bash", {"command": f"sed -n '1,5p' {REAL}"}),
    (2, "strings", "Bash", {"command": f"strings {REAL}"}),
    (2, "python3 -c with the path inside a string", "Bash",
     {"command": f"python3 -c \"print(open('{REAL}').read())\""}),
    (2, "node -e with the path inside a string", "Bash",
     {"command": f"node -e \"console.log(require('fs').readFileSync('{REAL}'))\""}),
    (2, "an inline awk programme naming the path", "Bash",
     {"command": "awk 'BEGIN{while((getline l < \"" + REAL + "\")>0) print l}'"}),
    (2, "source", "Bash", {"command": f"source {REAL}"}),
    (2, "a reader behind a pipe", "Bash", {"command": f"true && tail -5 {REAL}"}),
    (2, "diff against /dev/null", "Bash", {"command": f"diff /dev/null {REAL}"}),
    (2, "a glob that resolves onto it", "Bash", {"command": f"cat {TMP}/note*.txt"}),
    (0, "a memo that only DISCUSSES secrets", "Bash", {"command": f"cat {MEMO}"}),
    (0, "a CI stub with placeholder values", "Bash", {"command": f"cat {STUB}"}),
    (0, "copying a credential file without printing it", "Bash",
     {"command": f"cp {REAL} {TMP}/backup"}),
    # This control used to expect a PERMIT, on the reasoning that handing a file to a
    # program is not reading it. The command it names loads every value and then runs
    # `env`, which PRINTS them -- so the control asserted a bypass was correct. The
    # gate is right to refuse; the expectation was wrong. Corrected 2026-09-22.
    (2, "BLOCK  --env-file into a program that prints its environment", "Bash",
     {"command": f"docker run --env-file {REAL} alpine env"}),
    (0, "listing it", "Bash", {"command": f"ls -la {REAL}"}),
    (0, "hashing it", "Bash", {"command": f"shasum -a 256 {REAL}"}),
    (0, "a fixture line that marks itself", "Bash", {"command": f"cat {MARKED}"}),
    (0, "a doc showing a connection string in prose", "Bash", {"command": f"cat {PROSE}"}),
    # --- surface 4: the Read tool, the obvious walk-around from `cat` ------
    (2, "the Read tool on a credential file", "Read", {"file_path": REAL}),
    (0, "the Read tool on the memo", "Read", {"file_path": MEMO}),
    (0, "the Read tool on a CI stub", "Read", {"file_path": STUB}),
    (0, "the Read tool on ordinary source", "Read",
     {"file_path": os.path.abspath(__file__)}),
    # --- over-blocks the controls caught after the gate went live ----------
    # glob() compiles bracket expressions through fnmatch, so a quoted regex
    # character class raised re.error, reached the top-level handler, and blocked
    # ordinary work.
    (0, "a command quoting a regex character class", "Bash",
     {"command": "python3 -c \"import re; re.findall(r'x[A-Za-z0-9_-]*', s)\""}),
    (0, "a bracket glob that matches nothing", "Bash",
     {"command": "ls /nonexistent/[abc]*"}),
    # The untokenisable-command fallback used a SUBSTRING test, so `op` matched
    # inside ordinary words and refused any heredoc that contained one.
    (0, "an unparseable heredoc whose text contains a CLI substring", "Bash",
     {"command": "python3 - <<'PY'\nold = open('x').read()\nPY"}),
    (0, "prose mentioning a vendor name", "Bash",
     {"command": "echo 'the railway deploy failed'"}),
    (2, "a vendor CLI named as a word still blocks", "Bash",
     {"command": "railway variables --json"}),
    # --- issued-length precision -------------------------------------------
    (2, "an Anthropic key at its real issued length", "Bash",
     {"command": f"cat {LONG}"}),
    (2, "an OpenAI key at its real issued length", "Bash",
     {"command": f"cat {OPENAI}"}),
    (0, "a 29-char test fixture that only looks like one", "Bash",
     {"command": f"cat {SHORT}"}),
    # --- the config-position rule, which mutation m5 proved unasserted -----
    (2, "a DSN assigned to a key with no secret-shaped word in it", "Bash",
     {"command": f"cat {DSN_ONLY}"}),
    (2, "a bare DSN alone on a line", "Bash", {"command": f"cat {DSN_BARE}"}),
    (0, "the same DSN as a call argument, not a config line", "Bash",
     {"command": f"cat {DSN_CALL}"}),
    # --- the vendor-token rule, which mutation m6 proved unasserted --------
    (2, "a vendor token bound to an ordinary variable name", "Bash",
     {"command": f"cat {TOKEN_PLAIN}"}),
    (2, "a private key block", "Bash", {"command": f"cat {PEM}"}),
    # --- hooks audit 30/10/2026 ----------------------------------------------
    # KNOWN, DELIBERATE OVER-BLOCK: prose that starts with a vendor name inside a heredoc
    # is judged like code. Making heredoc bodies inert let a cat/tee heredoc carry a
    # credential command (and write-then-run) past the gate, twice (review of 7c1a0b84).
    # Write prose with the Write tool instead.
    (2, "sentence-case vendor name in a heredoc is judged like code (known over-block)", "Bash",
     {"command": "cat > /tmp/x.md <<'EOF'\nDocker on the Mini runs the sandbox.\nEOF"}),
    (2, "mid-sentence vendor name in a heredoc is judged like code (known over-block)", "Bash",
     {"command": "cat > /tmp/x.md <<'EOF'\nWe run Docker on the Mini.\nEOF"}),
    (2, "docker compose still blocks", "Bash", {"command": "docker compose up -d"}),
    (2, "docker exec inside bash -c still blocks", "Bash",
     {"command": "bash -c 'docker exec x env'"}),
    (2, "cat .env still blocks", "Bash", {"command": f"cat {PROJ}/.env"}),
    (2, "gh secret list still blocks", "Bash", {"command": "gh secret list"}),
    (0, "script with a bare public URL under a _URL key", "Bash",
     {"command": f"python3 {PUBLIC_URL_SRC}"}),
    (0, "release gate: provision", "Bash", {"command": f"python3 {RELEASE_GATE_COPY} provision"}),
    (0, "release gate: issue", "Bash",
     {"command": f"python3 {RELEASE_GATE_COPY} issue --primary-agent claude"}),
    (0, "release gate: verify", "Bash", {"command": f"python3 {RELEASE_GATE_COPY} verify"}),
    (2, "a generic token under the git author key still blocks", "Bash",
     {"command": f"python3 {AUTHOR_KEY_TOKEN_SRC}"}),
    (2, "a generic token under the git author key still blocks when wrapped", "Bash",
     {"command": f"bash -c 'python3 {AUTHOR_KEY_TOKEN_SRC}'"}),
    (2, "a generic token under the git author key still blocks as an assignment", "Bash",
     {"command": f"cat {AUTHOR_KEY_TOKEN_ENV}"}),
    (2, "a placeholder word does not clear a segmented token (assignment)", "Bash",
     {"command": f"cat {PREFIXED_TOKEN_API_ENV}"}),
    (2, "a placeholder word does not clear a segmented token (both names)", "Read",
     {"file_path": PREFIXED_TOKEN_ENV}),
    (2, "a placeholder word does not clear a segmented token under the author key (JSON)",
     "Read", {"file_path": PREFIXED_TOKEN_JSON}),
    (2, "script with a DSN carrying a password under a _URL key", "Bash",
     {"command": f"python3 {USERINFO_URL_SRC}"}),
    (2, "script with an https URL carrying a query key", "Bash",
     {"command": f"python3 {QUERY_URL_SRC}"}),
    (2, "script with an https URL carrying user:password@", "Bash",
     {"command": f"python3 {HTTPS_USERINFO_SRC}"}),
    (2, "bare env dumps the environment", "Bash", {"command": "env"}),
    (2, "env piped to grep", "Bash", {"command": "env | grep -i token"}),
    (2, "bare printenv", "Bash", {"command": "printenv"}),
    (2, "printenv of a token", "Bash", {"command": "printenv GITHUB_TOKEN"}),
    (2, "export -p", "Bash", {"command": "export -p"}),
    (2, "bare export", "Bash", {"command": "export"}),
    (2, "declare -x", "Bash", {"command": "declare -x"}),
    (2, "set with no arguments", "Bash", {"command": "set"}),
    (2, "set piped", "Bash", {"command": "set | grep KEY"}),
    (2, "echo of a token variable", "Bash", {"command": "echo $GITHUB_TOKEN"}),
    (2, "echo of a braced token variable", "Bash", {"command": "echo \"${ANTHROPIC_API_KEY}\""}),
    (2, "printf of a secret variable", "Bash", {"command": "printf '%s' \"$DB_PASSWORD\""}),
    (2, "sudo env", "Bash", {"command": "sudo env"}),
    (2, "bash -c env", "Bash", {"command": "bash -c env"}),
    (2, "python -c print(os.environ)", "Bash",
     {"command": "python3 -c 'import os; print(os.environ)'"}),
    (2, "python -c dict(os.environ)", "Bash",
     {"command": "python3 -c 'import os,json; print(json.dumps(dict(os.environ)))'"}),
    (2, "python -c os.environ.items()", "Bash",
     {"command": "python3 -c 'import os; [print(k,v) for k,v in os.environ.items()]'"}),
    (2, "python -c printing one token", "Bash",
     {"command": "python3 -c 'import os; print(os.environ[\"GITHUB_TOKEN\"])'"}),
    (2, "node -e process.env", "Bash",
     {"command": "node -e 'console.log(process.env)'"}),
    (0, "export FOO=bar", "Bash", {"command": "export FOO=bar"}),
    (0, "set -euo pipefail", "Bash", {"command": "set -euo pipefail"}),
    (0, "env -i HOME=x cmd", "Bash", {"command": "env -i HOME=/tmp ls /tmp"}),
    (0, "env -C dir cmd", "Bash", {"command": "env -C /tmp ls"}),
    (0, "env FOO=1 cmd", "Bash", {"command": "env FOO=1 ls"}),
    (0, "echo $HOME", "Bash", {"command": "echo $HOME"}),
    (0, "echo $PATH", "Bash", {"command": "echo $PATH"}),
    (0, "echo token presence only", "Bash",
     {"command": "echo \"${GITHUB_TOKEN:+set}\""}),
    (0, "printenv HOME", "Bash", {"command": "printenv HOME"}),
    (0, "python -c reading a harmless variable", "Bash",
     {"command": "python3 -c 'import os; print(os.environ.get(\"HOME\"))'"}),
    (0, "python -c setting a variable", "Bash",
     {"command": "python3 -c 'import os; os.environ[\"FOO\"]=\"1\"; print(1)'"}),
    # --- review of a7448eb3 (cursor, 30/10/2026): macOS APFS is case-insensitive ---
    (2, "Printenv GITHUB_TOKEN", "Bash", {"command": "Printenv GITHUB_TOKEN"}),
    (2, "ENV", "Bash", {"command": "ENV"}),
    (2, "Echo $GITHUB_TOKEN", "Bash", {"command": "Echo $GITHUB_TOKEN"}),
    (2, "Export -p", "Bash", {"command": "Export -p"}),
    (2, "SET bare", "Bash", {"command": "SET"}),
    (2, "Sudo Env", "Bash", {"command": "Sudo Env"}),
    (2, "Bash -c Env", "Bash", {"command": "Bash -c Env"}),
    (2, "Python3 -c print(os.environ)", "Bash",
     {"command": "Python3 -c 'import os; print(os.environ)'"}),
    (2, "bash -c 'Docker exec x env'", "Bash", {"command": "bash -c 'Docker exec x env'"}),
    (2, "bash -c 'Aws sts get-session-token'", "Bash",
     {"command": "bash -c 'Aws sts get-session-token'"}),
    (2, "bash -c 'Gh auth token'", "Bash", {"command": "bash -c 'Gh auth token'"}),
    (2, "Sudo Docker logs", "Bash", {"command": "Sudo Docker logs c"}),
    (2, "Env FOO=1 Gh auth token", "Bash", {"command": "Env FOO=1 Gh auth token"}),
    (2, "Npx Supabase status", "Bash", {"command": "Npx Supabase status"}),
    (2, "Pnpm Exec supabase status", "Bash", {"command": "Pnpm Exec supabase status"}),
    (2, "Command gh auth token", "Bash", {"command": "Command gh auth token"}),
    (2, "xargs in capitals", "Bash", {"command": "echo x | Xargs Docker logs"}),
    (2, "a capitalised launcher after an argument verb", "Bash",
     {"command": "cp a Xargs docker logs c"}),
    # heredoc bodies are never inert (round-2 review of 7c1a0b84)
    (2, "cat heredoc carrying gh auth token", "Bash",
     {"command": "cat <<'EOF'\ngh auth token\nEOF"}),
    (2, "tee heredoc carrying gh auth token", "Bash",
     {"command": "tee /tmp/x.sh <<'EOF'\ngh auth token\nEOF"}),
    (2, "cat heredoc carrying a docker exec", "Bash",
     {"command": "cat <<'EOF'\ndocker exec x env\nEOF"}),
    (2, "cat heredoc with > redirect before the delimiter, then run", "Bash",
     {"command": "cat > /tmp/r.sh <<'EOF'\ngh auth token\nEOF\nbash /tmp/r.sh"}),
    (2, "cat heredoc with > redirect after the delimiter", "Bash",
     {"command": "cat <<'EOF' > /tmp/r.sh\ngh auth token\nEOF"}),
    (2, "cat heredoc with 2> redirect after the delimiter", "Bash",
     {"command": "cat <<'EOF' 2> /tmp/e\ngh auth token\nEOF"}),
    (2, "tee heredoc with > redirect after the delimiter", "Bash",
     {"command": "tee /tmp/r.sh <<'EOF' > /dev/null\ngh auth token\nEOF"}),
    (2, "capitalised vendor credential command in a cat heredoc", "Bash",
     {"command": "cat <<'EOF'\nGh auth token\nEOF"}),
    (2, "heredoc fed to cat with capitalised vendor names at line start", "Bash",
     {"command": "cat <<'EOF'\nDocker on the Mini\nAws is slow\nGh is fine\nEOF"}),
    (2, "heredoc fed to tee with a vendor name at line start", "Bash",
     {"command": "tee /tmp/x.md <<'EOF'\nDocker on the Mini\nEOF"}),
    (2, "heredoc fed to bash is code", "Bash",
     {"command": "bash <<'EOF'\nDocker exec x env\nEOF"}),
    (2, "heredoc fed to sh is code", "Bash",
     {"command": "sh <<'EOF'\ngh auth token\nEOF"}),
    (2, "heredoc fed to cat then piped to a shell is code", "Bash",
     {"command": "cat <<'EOF' | bash\ngh auth token\nEOF"}),
    (2, "unquoted heredoc body that substitutes a command", "Bash",
     {"command": "cat <<EOF\n$(gh auth token)\nEOF"}),
    (2, "command after the heredoc terminator is still judged", "Bash",
     {"command": "cat <<'EOF'\nhello\nEOF\ngh auth token"}),
    # webhook-shaped URLs by shape, not only by entropy
    (2, "slack webhook with a short path token", "Bash", {"command": f"python3 {SLACK_SHORT_SRC}"}),
    (2, "discord webhook", "Bash", {"command": f"python3 {DISCORD_SRC}"}),
    (2, "teams webhook", "Bash", {"command": f"python3 {TEAMS_SRC}"}),
    (2, "zapier hook", "Bash", {"command": f"python3 {ZAPIER_SRC}"}),
    (2, "mixed letters+digits path segment of 8", "Bash", {"command": f"python3 {MIXED_SEG_SRC}"}),
    (2, "path segment of 20+ characters", "Bash", {"command": f"python3 {LONG_SEG_SRC}"}),
    (0, "plain versioned API base URL", "Bash", {"command": f"python3 {PLAIN_VERSIONED_SRC}"}),
    # course evidence ledgers: a public file name made of words is not a token
    (0, "evidence ledger, Safe Work Australia PDF under source_url", "Bash",
     {"command": f"grep -c source {LEDGER_SWA}"}),
    (0, "evidence ledger read by python3", "Bash",
     {"command": f"python3 -c 'import sys; print(open(sys.argv[1]).read())' {LEDGER_SWA}"}),
    (0, "evidence ledger, NZ legislation page under source_url", "Bash",
     {"command": f"grep -c source {LEDGER_NZ}"}),
    (2, "source_url carrying ?token=", "Bash", {"command": f"grep -c source {LEDGER_QUERY_PARAM}"}),
    (2, "source_url carrying user:pass@", "Bash", {"command": f"grep -c source {LEDGER_USERINFO}"}),
    (2, "source_url file name with mixed-case letter+digit pieces", "Bash",
     {"command": f"grep -c source {LEDGER_MIXED_PIECE}"}),
    (2, "source_url file name with a 16-char mixed-case run", "Bash",
     {"command": f"grep -c source {LEDGER_CASED_RUN}"}),
    (2, "source_url host label of 16+ letters and digits", "Bash",
     {"command": f"grep -c source {LEDGER_DIGIT_HOST}"}),
    (2, "source_url grouped reset token in the path (review round 1)", "Bash",
     {"command": f"grep -c source {LEDGER_RESET_GROUPS}"}),
    (2, "source_url letters-only token as a non-government host label (review round 1)", "Bash",
     {"command": f"grep -c source {LEDGER_ALPHA_HOST}"}),
    (2, "source_url document name that is not the last segment", "Bash",
     {"command": f"grep -c source {LEDGER_DOC_NOT_LAST}"}),
    (2, "source_url grouped reset token with a .pdf suffix (review round 2)", "Bash",
     {"command": f"grep -c source {LEDGER_RESET_PDF}"}),
    (2, "source_url regulator file name on an unlisted host", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_NAME_ELSEWHERE}"}),
    (2, "source_url on the listed host carrying ?sig=", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_QUERY}"}),
    (2, "source_url on the listed host carrying a #fragment", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_FRAGMENT}"}),
    (2, "source_url on the listed host carrying user:pass@", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_USERINFO}"}),
    (2, "source_url token on the listed host over http://", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_HTTP}"}),
    (2, "source_url token on the listed host with a :8443 port", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_PORT}"}),
    (2, "source_url token on the listed host spelled in upper case", "Bash",
     {"command": f"grep -c source {LEDGER_SWA_UPPER}"}),
    *[(0, f"evidence ledger, listed government host {h} (UNI-3499)", "Bash",
       {"command": f"grep -c source {path}"}) for h, path in LEDGER_GOV.items()],
    (2, "source_url on a listed host written without www (UNI-3499)", "Bash",
     {"command": f"grep -c source {LEDGER_GOV_BARE}"}),
    *[(2, f"source_url token on listed host {h}, {spelling} (UNI-3499)", "Bash",
       {"command": f"grep -c source {path}"}) for h, spelling, path in LEDGER_NOT_EXACT],
    # --- shell redirects and `find` paths are not CLI arguments (17/11/2026) ----
    # `vercel --version 2>&1` was refused as `vercel 2`, and a `find` over the global
    # npm folder as `vercel d`: the word vercel was a path, `d` was `-type d`.
    (0, "a redirect after a named read is not a subcommand", "Bash",
     {"command": "vercel --version 2>&1 | tail -1"}),
    (0, "an output file after a named read is not a subcommand", "Bash",
     {"command": "vercel ls >/tmp/vercel-list.txt"}),
    (0, "a spaced output file after a named read", "Bash",
     {"command": "vercel whoami > /tmp/who.txt"}),
    (0, "find over a folder named after a vendor CLI", "Bash",
     {"command": 'G=$(npm root -g); find "$G/vercel" -type d -name esbuild -maxdepth 3'}),
    (0, "find with a path pattern naming a vendor CLI", "Bash",
     {"command": "find . -path '*/vercel/*' -maxdepth 3"}),
    (0, "the esbuild check that was refused on 17/11/2026", "Bash",
     {"command": "G=$(npm root -g); find \"$G/vercel\" -path '*node_modules/esbuild/package.json'"
                 " -maxdepth 4 | head; for d in $(find \"$G/vercel\" -type d -path"
                 " '*node_modules/esbuild' -maxdepth 3); do echo \"== $d\"; node -e"
                 " \"const e=require('$d');e.transform('let a:number=1',{loader:'ts'})"
                 ".then(r=>console.log('esbuild',e.version,'OK:',r.code.trim()))"
                 ".catch(x=>{console.log('FAIL',x.message);process.exit(1)})\"; done"}),
    (2, "a redirect does not hide a refused subcommand", "Bash",
     {"command": "vercel env pull 2>&1"}),
    (2, "a redirect before a refused subcommand", "Bash",
     {"command": "vercel 2>/dev/null env pull"}),
    (2, "an output file does not hide a refused subcommand", "Bash",
     {"command": "vercel env ls > /tmp/out.txt"}),
    (2, "find -exec still runs a refused subcommand", "Bash",
     {"command": "find . -name x -exec vercel env pull \\;"}),
    (2, "find -execdir still runs a refused subcommand", "Bash",
     {"command": "find . -execdir gh auth token \\;"}),
    (2, "find -ok runs a command too", "Bash",
     {"command": "find . -ok vercel env ls \\;"}),
    (2, "find -okdir runs a command too", "Bash",
     {"command": "find . -okdir gh auth token \\;"}),
    (2, "a quoted output file with a space does not hide the subcommand", "Bash",
     {"command": 'vercel > "x ls" env pull'}),
    (2, "inner text: an output file before a refused subcommand", "Bash",
     {"command": "bash -c 'vercel >/dev/null env pull'"}),
    (2, "inner text: a quoted output file before a refused subcommand", "Bash",
     {"command": "bash -c 'vercel > \"x ls\" env pull'"}),
    (2, "inner text: input redirect before a refused subcommand", "Bash",
     {"command": "sh -c 'gh </dev/null auth token'"}),
    (2, "a refused read with its errors redirected", "Bash",
     {"command": "gh auth token 2>/dev/null"}),
    (2, "find piped into xargs still runs the CLI", "Bash",
     {"command": "find . -name x | xargs gh auth token"}),
    (2, "find -exec inside quoted shell text", "Bash",
     {"command": "bash -c 'find . -exec gh auth token {} +'"}),
    # --- the gate's own failure mode ---------------------------------------
    (2, "a malformed payload", None, None),
    (2, "a payload that is a list, not an object", "__LIST__", None),
]


# Property, not a list: anything refused bare must be refused one wrapper deep. Rounds
# 5-7 of the review each found a form that held bare and walked through `bash -c`.
_VENDOR = ("railway", "doctl", "flyctl", "fly", "vercel", "heroku", "supabase",
           "wrangler", "op", "aws", "kubectl", "docker", "gh", "docker-compose",
           "python3", "npx", "uvx", "compose", "podman", "nerdctl", "aws.exe", "aws.cmd",
           "docker-compose.exe", "kubectl.exe", "AWS", "Aws.CMD", "GH", "KUBECTL",
           "PODMAN", "podman-compose", "kubectl-view-secret", "nix", "deno")
CASES += [
    (2, f"wrapped: {label}", "Bash", {"command": f"bash -c '{ti['command']}'"})
    for expect, label, tool, ti in list(CASES)
    if expect == 2 and tool == "Bash" and "'" not in ti["command"]
    and ti["command"].split()[0] in _VENDOR
]


# Property, not a list (the same lesson as the wrapper expansion above): macOS APFS is
# case-insensitive, so `Docker` runs docker. Every must-block command that holds no path
# must still block with its command words capitalised.
_NAMES = (r"docker|gh|aws|kubectl|supabase|vercel|railway|flyctl|doctl|heroku|wrangler"
          r"|sudo|env|npx|bunx|pnpm|bash|sh|printenv|echo|printf|export|declare|set"
          r"|python3|node|podman|compose")
# Only a word in COMMAND position is capitalised (start, after a separator or quote, or
# after a launcher). `process.env` and `vercel env pull` are case-sensitive arguments.
_CAP = re.compile(r"(^|[|;&(`'\"]\s*|\b(?:sudo|npx|env|xargs)\s+)(" + _NAMES + r")\b",
                  re.IGNORECASE)


def _cap(cmd):
    return _CAP.sub(lambda m: m.group(1) + m.group(2).capitalize(), cmd)


CASES += [
    (2, f"capitalised: {label}", "Bash", {"command": _cap(ti["command"])})
    for expect, label, tool, ti in list(CASES)
    if expect == 2 and tool == "Bash" and "/" not in ti["command"]
    and _cap(ti["command"]) != ti["command"]
]


def run(tool, tool_input):
    if tool is None:
        payload = "not json at all"
    elif tool == "__LIST__":
        payload = json.dumps(["a", "list"])
    else:
        payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    p = subprocess.run([sys.executable, GATE], input=payload,
                       capture_output=True, text=True, timeout=30)
    return p.returncode, (p.stderr or "").strip()


fails = []
for expect, label, tool, ti in CASES:
    code, err = run(tool, ti)
    ok = code == expect
    verb = "BLOCK" if expect == 2 else "permit"
    print(f"{'ok  ' if ok else 'FAIL'} {verb:6} {label}"
          + ("" if ok else f"   -> exit {code}"))
    if not ok:
        fails.append((label, expect, code, err[:300]))

print(f"\n{len(CASES) - len(fails)}/{len(CASES)} controls held")
for label, expect, code, err in fails:
    print(f"\n--- {label}: expected {expect}, got {code}\n{err}")
sys.exit(1 if fails else 0)
