#!/usr/bin/env python3
"""Controls for the two NAME rules in cloud_secrets_gate.py.

Until 11/11/2026 a credential word anywhere in a name was the whole verdict: any value
of 16+ characters under it was refused as "plausibly live". Two of those words are
ordinary nouns as well. SESSION names a chat or a terminal; KEY describes other things
as often as it names one (a key number, a key file, keywords). So the gate refused the
Foundation Audit's own script (it kept the chat's ID in a variable called SESSION), an
auditor's results file (a field called key_number), every Claude stream log (a field
called session_id), and the 2nd Brain seek script every session must run (a constant
holding the NAME of an environment variable).

Three groups. The group is printed with each case, so one run against the previous
gate reads at a glance:

  [clears]  ordinary work the gate refused on a name alone. Exits 2 on the gate as it
            stood before this change and must exit 0 now.
  [holds]   what must not move: the same verdict before and after.
  [says]    the refusal text: a plain next step, the line and the name, never the value.

Every secret-shaped value is generated when the suite runs, from a fixed seed so a
failure reproduces; none is written in this file. Names that carry a credential word
are assembled from pieces, as the main suite does, because this file has to be
readable under the gate it tests (the last [holds] cases check exactly that).
"""
import json, os, random, re, shutil, subprocess, sys, tempfile, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
TREE_GATE = os.path.join(os.path.dirname(HERE), "hooks", "PreToolUse", "cloud_secrets_gate.py")
# The copy in THIS tree unless told otherwise, so a review or CI run tests the code
# under review, and a run with GATE_PATH set can judge any other copy.
GATE = os.environ.get("GATE_PATH") or TREE_GATE
# The shared block log's own grouping, always from this tree: the last [says] cases ask
# it which rule a refusal is filed under.
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "hooks", "lib"))
from block_log import rule_from_reason  # noqa: E402
TMP = tempfile.mkdtemp(prefix="gate-names-")
# The gate appends every refusal to a log under the home directory. Point it at the
# fixture directory: the suite must not write to the machine's real log, and the
# [says] cases read this one.
FAKE_HOME = os.path.join(TMP, "home")
os.makedirs(FAKE_HOME)

rng = random.Random(20261111)
MIXED = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
UPPER = "GHJKLMNPQRSTUVWXYZ23456789"  # no hex letters: never reads as a commit id
HEX = "0123456789abcdef"
# Words the gate reads as "this is a placeholder". A generated value that happened to
# contain one could be cleared for that reason, and the case would prove nothing.
NOT_IN_A_FIXTURE = ("your", "my", "the", "example", "sample", "dummy", "placeholder",
                    "changeme", "change", "replace", "redacted", "real", "fake", "test",
                    "insert", "todo", "tbd", "xxx", "abc123", "foo", "bar", "s3cret",
                    "password", "hunter")


def mixes(text):
    return any(c.isdigit() for c in text) and any(c.isalpha() for c in text)


def token(n=24, alphabet=MIXED):
    """A random-looking run: letters and digits both present, varied, no placeholder
    word inside. Different every call, the same on every run."""
    while True:
        t = "".join(alphabet[rng.getrandbits(16) % len(alphabet)] for _ in range(n))
        if (mixes(t) and len(set(t)) >= min(10, n // 2)
                and not any(w in t.lower() for w in NOT_IN_A_FIXTURE)):
            return t


_digit_rng = random.Random(20261112)   # its own stream, so token() values do not move


def digits(n):
    """A run of digits: different every call, the same on every run."""
    return "".join(str(_digit_rng.getrandbits(16) % 10) for _ in range(n))


def sparse(n, alphabet):
    """An unbroken run with little variety: each character of a short alphabet once,
    then more of the same. As long as a token, and nothing like a random one."""
    return alphabet + "".join(alphabet[_digit_rng.getrandbits(16) % len(alphabet)]
                              for _ in range(n - len(alphabet)))


def ident():
    """A UUID: the shape of an identifier, which is what a chat session ID is. At
    least three of its groups mix letters and digits, so clearing it depends on the
    gate recognising the UUID shape, not on luck."""
    while True:
        u = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        if sum(1 for part in u.split("-") if mixes(part)) >= 3 and "abc123" not in u:
            return u


def n(*parts):
    """A name assembled from pieces, so it is not written whole in this file."""
    return "".join(parts)


_count = [0]


def put(name, text):
    _count[0] += 1
    path = os.path.join(TMP, "%03d-%s" % (_count[0], name))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def assigned(name, value, lead=("# made-up fixture, nothing here is real", "PORT=3000")):
    """An env-style file: the assignment sits on line len(lead) + 1."""
    return put("settings.txt", "\n".join(list(lead) + ["%s=%s" % (name, value), ""]))


def recorded(key, value, lead=(("auditor", "seat-03"), ("score", 4))):
    """A JSON results file, one field per line: the field sits on line len(lead) + 2."""
    return put("results.json", json.dumps(dict(list(lead) + [(key, value)]), indent=1))


def cat(path):
    return "Bash", {"command": "cat " + path}


def read(path):
    return "Read", {"file_path": path}


CASES = []


def case(group, expect, label, probe, *checks):
    CASES.append((group, expect, label, probe[0], probe[1], checks))


sess = n("SESS", "ION")
key_number = n("key", "_number")
session_id = n("session", "_id")
api_token = n("API_", "TOKEN")
client_secret = n("client_", "secret")
plain = "correct-horse-battery-staple"   # words, not a generated value
chat = "local_" + ident()

# ---- [clears]: refused on a name alone before; ordinary work ----------------------
# Z07, Foundation Audit Appendix E: the audit's own script kept the chat session's ID
# in a variable named SESSION.
z07 = put("collect.sh", "\n".join([
    "#!/bin/bash", "# gathers the audit's own output", "%s=%s" % (sess, chat),
    'echo "collected for $%s"' % sess, ""]))
case("clears", 0, "Z07: bash runs a script that keeps the chat's ID in a variable named SESSION",
     ("Bash", {"command": "bash " + z07}))
case("clears", 0, "Z07: cat of that script", cat(z07))
case("clears", 0, "Z07: Read of that script", read(z07))
z07py = put("collect.py", "\n".join([
    '"""made-up audit helper"""', '%s = "%s"' % (sess, chat), "print(%s[:5])" % sess, ""]))
case("clears", 0, "Z07: python3 runs a script with the same assignment, quoted",
     ("Bash", {"command": "python3 " + z07py}))

# Z08: an auditor's output file. Scores and citations, and a field named key_number.
z08 = recorded(key_number, "finding 7 of 12: no index in that handoff folder",
               lead=(("auditor", "seat-03"), ("score", 4),
                     ("citations", ["FOUNDATION-AUDIT-v1.md, section 5.8"])))
case("clears", 0, "Z08: python3 -m json.tool on a results file with a field named key_number",
     ("Bash", {"command": "python3 -m json.tool " + z08}))
case("clears", 0, "Z08: python3 -c opening that results file",
     ("Bash", {"command": "python3 -c \"import json; print(json.load(open('%s'))['score'])\"" % z08}))
case("clears", 0, "Z08: Read of that results file", read(z08))

# O03: the 2nd Brain seek script. Its constant holds the NAME of an environment
# variable, which is a pointer to a credential and not one.
env_key = n("ENV_", "KEY")
o03 = put("seek.py", "\n".join([
    '"""made-up stand-in for a seek script"""', "import os",
    '%s = "%s"' % (env_key, "_".join(["MADE", "UP", "SERVICE", "ROLE", "KEY"])),
    "print(bool(os.environ.get(%s)))" % env_key, ""]))
case("clears", 0, "O03: python3 runs a seek script whose constant names an environment variable",
     ("Bash", {"command": "python3 %s --seek" % o03}))
case("clears", 0, "O03: Read of that seek script", read(o03))

# A Claude stream log: the same session ID on every one of 2,000 lines.
stream_id = ident()
stream = put("stream.jsonl", "".join(
    json.dumps(dict([("type", "assistant"), (session_id, stream_id), ("seq", i)])) + "\n"
    for i in range(2000)))
case("clears", 0, "a stream log whose every line carries a session_id (cat)", cat(stream))
case("clears", 0, "a stream log whose every line carries a session_id (Read)", read(stream))
case("clears", 0, "a JSON field named sessionId holding a chat ID",
     cat(recorded(n("session", "Id"), chat)))

# An expiry time is a time, whatever the field is called.
case("clears", 0, "a JSON field named credential_expires_at holding a timestamp",
     cat(recorded(n("credential", "_expires_at"), "2026-11-10T22:28:58Z")))
case("clears", 0, "an assignment to TOKEN_EXPIRES_AT holding a timestamp with an offset",
     cat(assigned(n("TOKEN", "_EXPIRES_AT"), "2026-11-10T22:28:58+10:00")))
case("clears", 0, "a JSON field named credential_expires_at holding a timestamp to the nanosecond",
     cat(recorded(n("credential", "_expires_at"), "2026-11-10T22:28:58.%sZ" % digits(9))))
# The edges of what is real stay cleared: a leap day, the last year, the furthest offsets.
for real, what in [
        ("2024-02-29T22:28:58Z", "a leap day"), ("2000-02-29T22:28:58Z", "the leap day of 2000"),
        ("9999-12-31T23:59:59Z", "the last second there is"),
        ("2026-11-10T22:28:58+14:00", "the furthest offset east"),
        ("2026-11-10T22:28:58-12:00", "the furthest offset west"),
        ("2026-11-10T22:28:58+05:45", "an offset of a quarter hour")]:
    case("clears", 0, "a JSON field named credential_expires_at holding %s" % what,
         cat(recorded(n("credential", "_expires_at"), real)))

# A finding that quotes a short commit ID in a sentence.
case("clears", 0, "a key_number field whose sentence quotes a short commit id",
     cat(recorded(key_number, "regression introduced in commit %s on main" % token(10, HEX))))
case("clears", 0, "a key_number field whose three-word sentence quotes a short commit id",
     cat(recorded(key_number, "reverted in commit %s" % token(10, HEX))))
# Version labels are short mixed pieces too, and a sentence can be full of them.
case("clears", 0, "a key_number field whose sentence names three versions",
     cat(recorded(key_number, "upgrade python3 from v2 to v3 on x64 hosts")))

for name, value in [
        (n("KEY", "WORDS"), "water-damage,mould-remediation"),
        (n("SESS", "ION_NAME"), "tuesday-planning-call"),
        (n("KEY", "_FILE"), "/usr/local/share/app/layout.txt"),
        (n("TMUX_SESS", "ION"), "quarterly-planning-notes")]:
    case("clears", 0, "an assignment to %s holding ordinary words or a path" % name,
         cat(assigned(name, value)))
case("clears", 0, "a JSON field named keyboard_layout holding ordinary words",
     cat(recorded(n("key", "board_layout"), "australian-english-extended")))
# A second word counts where it ENDS a word of the name. key_phrases is a list of phrases.
case("clears", 0, "a JSON field named key_phrases holding ordinary words",
     cat(recorded(n("key", "_phrases"), "water damage, mould remediation, drying times")))

# The NAME of an environment variable under a name that says it is a name.
case("clears", 0, "a JSON field named client_secret_env naming an environment variable",
     cat(recorded(n("client_", "secret", "_env"), "_".join(["MADE", "UP", "CLIENT", "SECRET"]))))
case("clears", 0, "an assignment to SEAL_KEY_ENV naming an environment variable",
     cat(assigned(n("SEAL_", "KEY", "_ENV"), "_".join(["MADE", "UP", "SEAL", "KEY", "NAME"]))))
case("clears", 0, "an assignment to OP_TOKEN_SOURCE_NAME naming an environment variable",
     cat(assigned(n("OP_", "TOKEN", "_SOURCE_NAME"), "_".join(["MADE", "UP", "OP", "SERVICE", "TOKEN"]))))

# ---- [holds]: refused before, refused now ------------------------------------------
# A generated-looking value is still refused under the names cleared above.
for form, name, value, shape in [
        ("assign", sess, token(24), "a random run"),
        ("assign", n("SESS", "ION_ID"), token(32, HEX), "32 hex characters"),
        ("assign", n("SESS", "ION_ID"), token(16, HEX), "16 hex characters"),
        ("assign", n("KEY", "_FILE"), token(24), "a random run"),
        ("assign", n("SESS", "ION_DATA"), "%s:%s;%s" % (token(8, UPPER), token(8, UPPER), token(8, UPPER)),
         "three 8-character mixed pieces"),
        ("json", session_id, token(40), "a random run"),
        ("json", key_number, "%s/%s=" % (token(22), token(21)), "a base64 shape"),
        ("json", n("session", "Id"), "-".join(token(4, UPPER) for _ in range(4)),
         "a grouped licence-key shape")]:
    path = assigned(name, value) if form == "assign" else recorded(name, value)
    case("holds", 2, "%s under %s (%s)" % (shape, name, form), cat(path))
# A short hex run reads as a commit id only when a sentence quotes it. Standing alone,
# behind a prefix or beside a word or two, it is how a session token is written. The
# groups of a licence key are no more ordinary for being spaced out.
for form, name, value, shape in [
        ("assign", n("SESS", "ION_ID"), "sess_" + token(12, HEX), "a prefixed 12-character hex run"),
        ("assign", sess, "%s:%s" % (token(12, HEX), token(12, HEX)), "two short hex runs joined by a colon"),
        ("json", session_id, "current value %s" % token(12, HEX), "two words and a short hex run"),
        ("json", n("session", "Id"), " ".join(token(4, UPPER) for _ in range(4)),
         "a licence-key shape written with spaces")]:
    path = assigned(name, value) if form == "assign" else recorded(name, value)
    case("holds", 2, "%s under %s (%s)" % (shape, name, form), cat(path))
# Sixteen letters and digits with no break is long enough to be a token, however little
# variety is in it and whether or not a sentence carries it.
for form, name, value, shape in [
        ("assign", n("SESS", "ION_ID"), sparse(18, "12345678"), "18 digits with no break"),
        ("assign", sess, sparse(17, "abcdefg"), "17 letters with no break and little variety"),
        ("json", key_number, "see record %s for details" % sparse(18, "12345678"),
         "a sentence carrying 18 digits with no break"),
        ("assign", sess, sparse(16, "abcdefg"), "16 letters with no break, the shortest that counts")]:
    path = assigned(name, value) if form == "assign" else recorded(name, value)
    case("holds", 2, "%s under %s (%s)" % (shape, name, form), cat(path))
# One short of that, it is not long enough to be one.
case("clears", 0, "an assignment to %s of 15 letters with no break beside a word" % sess,
     cat(assigned(sess, sparse(15, "abcdefg") + "-notes")))

# Every other credential word keeps its verdict, with a value made of plain words.
for word in "SECRET TOKEN PASSWORD PASSWD CREDENTIAL PRIVATE SIGNING SALT DSN WEBHOOK ACCESS BEARER CERT AUTH".split():
    name = n("APP_", word, "_NOTE")
    case("holds", 2, "an assignment to %s keeps its verdict" % name, cat(assigned(name, plain)))
for word in "secret token password passwd credential private signing salt dsn webhook access bearer cert auth".split():
    name = n("app_", word, "_note")
    case("holds", 2, "a JSON field named %s keeps its verdict" % name, cat(recorded(name, plain)))
case("holds", 2, "a JSON field named callback_url holding something that is not an address",
     cat(recorded(n("callback", "_url"), plain)))

# KEY as the head of the name is still a key, whatever qualifies it.
for name in [n("API_", "KEY"), "KEY", n("SESS", "ION_", "KEY"), n("KEY", "_2"),
             n("MASTER_", "KEY", "_PROD"), n("MASTER_", "KEY", "_V2"), n("KEY", "_VALUE"),
             n("WRAPPING_", "KEY", "_PEM"), n("PASS", "KEY")]:
    case("holds", 2, "an assignment to %s keeps its verdict" % name, cat(assigned(name, plain)))
for name in [n("api", "Key"), n("x-api-", "key"), n("identity_", "key"), n("hot", "keys")]:
    case("holds", 2, "a JSON field named %s keeps its verdict" % name, cat(recorded(name, plain)))

# A second word that makes it a credential, whatever the head is.
for name in [n("SSH_", "KEY", "_PASSPHRASE"), n("SESS", "ION_COOKIE"), n("KEY", "_PIN")]:
    case("holds", 2, "an assignment to %s keeps its verdict" % name, cat(assigned(name, plain)))
case("holds", 2, "a JSON field named session_jwt keeps its verdict",
     cat(recorded(n("session", "_jwt"), plain)))
# Run together, the second word still ends the name: KEYPASS, keystorepass. AUTH counts
# wherever a word ends in it.
for name in [n("KEY", "PASS"), n("SESS", "ION", "AUTH"), n("SESS", "ION_O", "AUTH")]:
    case("holds", 2, "an assignment to %s keeps its verdict" % name, cat(assigned(name, plain)))
case("holds", 2, "a JSON field named keystorepass keeps its verdict",
     cat(recorded(n("key", "storepass"), plain)))
# API_KEY inside a longer name is a credential name, whatever the head of the name is.
case("holds", 2, "an assignment to %s keeps its verdict" % n("API_", "KEY", "_OWNER"),
     cat(assigned(n("API_", "KEY", "_OWNER"), plain)))

# A name longer than anybody chooses is judged as it always was: no exemption is read.
long_name = "_".join([sess] + ["LONG"] * 16)
for value, shape in [(chat, "a chat ID"), ("2026-11-10T22:28:58Z", "a timestamp")]:
    case("holds", 2, "a %d-character name containing SESSION, holding %s" % (len(long_name), shape),
         cat(assigned(long_name, value)))

# An identifier shape is only an identifier under an identifier's name.
case("holds", 2, "a UUID under API_TOKEN", cat(assigned(api_token, ident())))
case("holds", 2, "a UUID under a JSON client_secret", cat(recorded(client_secret, ident())))

# The environment-variable exemption is narrow on both sides.
case("holds", 2, "an upper-snake value under DB_PASSWORD, a name that is not a pointer",
     cat(assigned(n("DB_", "PASSWORD"), "_".join(["MADE", "UP", "UPPER", "SNAKE", "PASSWORD"]))))
case("holds", 2, "a generated upper-snake value under TOKEN_ENV",
     cat(assigned(n("TOKEN", "_ENV"), "%s_%s_TOKEN" % (token(8, UPPER), token(8, UPPER)))))
case("holds", 2, "plain lower-case words under SECRET_ENV", cat(assigned(n("SECRET", "_ENV"), plain)))
case("holds", 2, "an upper-snake value naming no credential under TOKEN_ENV",
     cat(assigned(n("TOKEN", "_ENV"), "MADE_UP_LONG_UPPER_NAME")))
case("holds", 2, "an upper-snake value longer than any variable name under TOKEN_ENV",
     cat(assigned(n("TOKEN", "_ENV"),
                  "_".join(["MADE", "UP", "LONG", "UPPER", "SNAKE"] * 4 + ["TOKEN", "NAME"]))))

# So is the timestamp exemption: the whole value has to be the timestamp.
case("holds", 2, "a timestamp with a random tail under API_TOKEN",
     cat(assigned(api_token, "2026-11-10T22:28:58Z" + token(8))))
case("holds", 2, "a date followed by a random run under a JSON client_secret",
     cat(recorded(client_secret, "2026-11-10 " + token(20))))
case("holds", 2, "a timestamp whose fraction is longer than any clock writes, under API_TOKEN",
     cat(assigned(api_token, "2026-11-10T22:28:58.%sZ" % digits(10))))
# And it has to be a time. Digits standing in a timestamp's frame are only digits.
for wrong, what in [
        ("2026-13-10T22:28:58Z", "a 13th month"), ("2026-11-32T22:28:58Z", "a 32nd day"),
        ("2026-11-10T24:28:58Z", "a 24th hour"), ("2026-11-10T22:60:58Z", "a 60th minute"),
        ("2026-11-10T22:28:61Z", "a 61st second"), ("2026-11-10T22:28:58+15:00", "an offset of 15 hours")]:
    case("holds", 2, "digits in a timestamp's frame with %s, under API_TOKEN" % what,
         cat(assigned(api_token, wrong)))
# And a real one. 2026-02-31 stands in a timestamp's frame as well as 2026-02-28 does,
# and so does an offset no clock keeps. Asked of both name rules, through Bash and Read.
for wrong, what in [
        ("2026-02-31T22:28:58Z", "the 31st of February"),
        ("2025-02-29T22:28:58Z", "the 29th of February in a year without one"),
        ("1900-02-29T22:28:58Z", "the 29th of February 1900"),
        ("2026-04-31T22:28:58Z", "the 31st of April"),
        ("0000-11-10T22:28:58Z", "the year 0000"),
        ("2026-11-10T22:28:60Z", "a 60th second"),
        ("2026-11-10T22:28:58+14:59", "an offset of 14 hours 59"),
        ("2026-11-10T22:28:58+14:15", "an offset past 14 hours east"),
        ("2026-11-10T22:28:58-12:15", "an offset past 12 hours west"),
        ("2026-11-10T22:28:58-13:00", "an offset of 13 hours west"),
        ("2026-11-10T22:28:58+05:17", "an offset that is not a quarter hour"),
        ("2026-11-10T22:28:58+00:60", "an offset of 60 minutes")]:
    case("holds", 2, "a timestamp that never was, with %s, under API_TOKEN" % what,
         cat(assigned(api_token, wrong)))
    case("holds", 2, "a timestamp that never was, with %s, in a JSON client_secret through Read" % what,
         read(recorded(client_secret, wrong)))
# Digits are the ten a clock shows. Written here by number, and only as an assignment:
# a JSON file would spell them as escapes.
case("holds", 2, "a timestamp whose year is in full-width digits, under API_TOKEN",
     cat(assigned(api_token, "２０２６-11-10T22:28:58Z")))

# Clearing one line clears that line only.
case("holds", 2, "a credential on the line after a cleared SESSION line",
     cat(put("mixed.txt", "%s=%s\n%s=%s\n" % (sess, chat, api_token, token(24)))))
case("holds", 2, "a JSON credential in the field after a cleared session_id",
     cat(put("mixed.json", json.dumps(dict([(session_id, stream_id), (client_secret, token(24))])))))
case("holds", 2, "a vendor-shaped token on a line no name rule reads, after a cleared line",
     cat(put("mixed.txt", "%s=%s\nnote %s\n" % (sess, chat, "gh" + "p_" + token(36)))))
case("holds", 2, "a connection string after a cleared SESSION line",
     cat(put("mixed.txt", "%s=%s\n%s=postgres://app:%s@db.internal:5432/app\n"
             % (sess, chat, n("DATABASE", "_URL"), token(16)))))
case("holds", 2, "the same plain words under SESSION_NAME and then under API_TOKEN",
     cat(put("mixed.txt", "%s=%s\n%s=%s\n" % (n("SESS", "ION_NAME"), plain, api_token, plain))))

# ---- [holds]: allowed before, allowed now -----------------------------------------
case("holds", 0, "a placeholder under API_KEY",
     cat(assigned(n("API_", "KEY"), "your-api-key-goes-here")))
case("holds", 0, "a short value under SESSION", cat(assigned(sess, "short-value")))
case("holds", 0, "this suite's own source is readable under the gate", read(os.path.abspath(__file__)))
case("holds", 0, "the gate's own source in this tree is readable under the gate", read(TREE_GATE))

# ---- [says]: what a refusal tells the agent ---------------------------------------
NEXT_STEP = ("What to do next", "do not read it", "false alarm", "pull request")


def has(pattern):
    return lambda err, logs: None if re.search(pattern, err) else "the refusal does not say /%s/" % pattern


def lacks(text, what):
    return lambda err, logs: "the refusal prints %s" % what if text in err else None


def log_has(text):
    return lambda err, logs: None if text in logs else "nothing under the fake home recorded %r" % text


def log_lacks(text, what):
    return lambda err, logs: "the log under the fake home holds %s" % what if text in logs else None


value = token(24)
told = assigned(api_token, value)
case("says", 2, "an assignment refusal names the line and the variable, never the value", cat(told),
     has(r"\(line 3, name `%s`\)" % api_token), lacks(value, "the value"),
     log_has('"decision": "BLOCK"'), log_lacks(value, "the value"))
value = token(24)
case("says", 2, "a JSON refusal names the line and the field, never the value",
     cat(recorded(client_secret, value)),
     has(r"\(line 4, key `%s`\)" % client_secret), lacks(value, "the value"), log_lacks(value, "the value"))
marker = "cloud-secrets-gate" + ":allow"
case("says", 2, "the line number is the file's own when a marked line comes first",
     cat(assigned(api_token, token(24), lead=("# fixture header  " + marker, "PORT=3000"))),
     has(r"\(line 3, name `%s`\)" % api_token))
odd_key, value = token(10) + "KEY" + token(10), token(24)
case("says", 2, "a field name that itself looks generated is withheld",
     cat(recorded(odd_key, value)), has(r"\(line 4, key `\[withheld[^`]*`\)"),
     lacks(odd_key, "the generated-looking name"),
     lacks(value, "the value"), log_lacks(odd_key, "the generated-looking name"))
long_key = n("aws", "Secret", "Access", "Key")
case("says", 2, "a camelCase field name of 16 letters or more is withheld: unbroken, it reads as a token does",
     cat(recorded(long_key, token(24))), has(r"\(line 4, key `\[withheld[^`]*`\)"),
     lacks(long_key, "the unbroken name"))
case("says", 2, "a name longer than anybody chooses is withheld, and so never printed",
     cat(assigned(long_name, token(24))), has(r"\(line 3, name `\[withheld[^`]*`\)"),
     lacks(long_name, "the over-long name"), log_lacks(long_name, "the over-long name"))
case("says", 2, "a Bash refusal ends with a plain next step", cat(told),
     *([has(re.escape(p)) for p in NEXT_STEP] + [lacks("add it to the allowlist in this file",
                                                     "advice to edit the installed gate")]))
case("says", 2, "a Read refusal ends with a plain next step", read(told),
     *[has(re.escape(p)) for p in NEXT_STEP])
case("says", 2, "an MCP refusal ends with a plain next step", ("mcp__Railway__list_variables", {}),
     *[has(re.escape(p)) for p in NEXT_STEP])


def one_rule(probe, other, other_says):
    """The shared block log (hooks/lib/block_log.py) files a refusal under a rule id made
    from its first line, so a week of blocks can be counted by rule. The line and the
    name sit in that first line now, and must not split one rule into many."""
    def check(err, logs):
        other_err = run(*other)[1]
        if not re.search(other_says, other_err):
            return "the second refusal does not say /%s/, so this compares the wrong pair" % other_says
        mine = rule_from_reason(err, probe[1]["command"])
        theirs = rule_from_reason(other_err, other[1]["command"])
        if not re.search(r"\(.{0,12}<n>", mine):
            return "the rule id stops before the line and the name, so nothing is compared: %r" % mine
        return None if mine == theirs else "one rule, two ids in the block log: %r / %r" % (mine, theirs)
    return check


first = cat(assigned(api_token, token(24)))
second = cat(assigned(n("DB_", "PASSWORD"), token(24), lead=("# one", "# two", "# three", "PORT=3000")))
case("says", 2, "two assignment refusals on different lines and names are one rule in the block log",
     first, one_rule(first, second, r"\(line 5, name `%s`\)" % n("DB_", "PASSWORD")))
first = cat(recorded(client_secret, token(24)))
second = cat(recorded(odd_key, token(24)))
case("says", 2, "a named field and a withheld one are one rule in the block log",
     first, one_rule(first, second, "withheld"))

_name_rng = random.Random(20261113)   # its own stream again, so nothing above moves


def letters(count, alphabet="abcdefghijklmnopqrstuvwxyz"):
    """A run of letters and nothing else: different every call, the same on every run."""
    return "".join(alphabet[_name_rng.getrandbits(16) % len(alphabet)] for _ in range(count))


def withheld(where, name, what):
    return [has(where + r" `\[withheld[^`]*`\)"), lacks(name, what), log_lacks(name, what)]


# A name is put to the test a value gets, as it stands in the file. Split at its changes
# of case first, a token used as a field name read as two ordinary words and was printed.
run_key = letters(12) + "KEY" + letters(12)
case("says", 2, "a field name that is one unbroken run of 27 letters is withheld",
     cat(recorded(run_key, token(24))), *withheld(r"\(line 4, key", run_key, "the run of letters"))
case("says", 2, "a variable name that is one unbroken run of 27 letters is withheld",
     cat(assigned(run_key, token(24))), *withheld(r"\(line 3, name", run_key, "the run of letters"))
edge_key = n("secret", "Access", "Key")
case("says", 2, "a camelCase field name of 15 letters is shown",
     cat(recorded(edge_key, token(24))), has(r"\(line 4, key `%s`\)" % edge_key))
# A UUID is cleared as a value, because identifiers are written that way. Printing one
# is another matter: nobody chose it.
uuid_key = "key-" + "-".join(letters(size, "abcdef") for size in (8, 4, 4, 4, 12))
case("says", 2, "a field name that carries a UUID is withheld",
     cat(recorded(uuid_key, token(24))), *withheld(r"\(line 4, key", uuid_key, "the UUID"))
# Random letters and digits split into short pieces, or carry digits in two places.
for odd, why in [(n("ab7_", "KEY", "_cd9"), "digits in two places"),
                 (n("aQz", "KEY", "rTpLm"), "pieces of a letter or two")]:
    case("says", 2, "a field name with %s is withheld" % why,
         cat(recorded(odd, token(24))), *withheld(r"\(line 4, key", odd, "the odd name"))


def run(tool, tool_input):
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    env = dict(os.environ, HOME=FAKE_HOME, USERPROFILE=FAKE_HOME)
    p = subprocess.run([sys.executable, GATE], input=payload, capture_output=True,
                       text=True, timeout=120, env=env)
    return p.returncode, (p.stderr or "")


def logs_written():
    found = []
    for folder, _, names in os.walk(FAKE_HOME):
        for name in names:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
                found.append(fh.read())
    return "\n".join(found)


assert len(set((c[0], c[2]) for c in CASES)) == len(CASES), "two cases share a label"
failed = 0
for group, expect, label, tool, tool_input, checks in CASES:
    code, err = run(tool, tool_input)
    problems = []
    if code != expect:
        problems.append("exit %s, expected %s" % (code, expect))
    logs = logs_written() if checks else ""
    for check in checks:
        problem = check(err, logs)
        if problem:
            problems.append(problem)
    print("%s [%s] %s" % ("FAIL" if problems else "ok  ", group, label))
    for problem in problems:
        print("         " + problem)
    if problems and code == 2 and expect != 2:
        print("         " + err.strip().splitlines()[0][:200])
    failed += bool(problems)

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d/%d controls held" % (len(CASES) - failed, len(CASES)))
sys.exit(1 if failed else 0)
