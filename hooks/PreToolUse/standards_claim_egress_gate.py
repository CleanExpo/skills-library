#!/usr/bin/env python3
"""PreToolUse egress interlock — standards-claim gate (2026-07-15 incident).

THE FAILURE. A CARSI brand post nearly published "Search the IICRC S520 for the
word 'hydroxyl' — it isn't there. Not once. Neither is 'ozone'." FALSE: S520:2024
§9.1.7 "Ozone Gas and Other Antimicrobial Devices" names both. It came from a web
scrape, was self-tagged unverified, and the orchestrator stripped that caveat.

WHY A HOOK, NOT A DOCUMENT. Every softer control (CI regex, skill checklists,
memory) either guards a surface the failure bypassed (repo files vs a browser
composer) or is prose the orchestrator can rewrite away. This gate inspects the
ACTUAL content of a publish tool-call at the moment it fires, mechanically, and
FAILS CLOSED — the orchestrator's intent is irrelevant. It is the egress interlock
the adversarial review named as the only real fix.

CONTRACT. Reads the tool-call JSON on stdin. If the outgoing content makes a
standards claim that is an ABSENCE claim, or asserts content without citing a
section that exists in the licensed index, it BLOCKS (exit 2). A verified,
section-cited claim passes. There is NO environment-variable override: one
proves nothing about who set it. Fix the claim, or get human sign-off.

SCOPE (honest). Guards agent-driven publish tool-calls on this harness: the
claude-in-chrome browser composer (the incident vector) and social/publish MCPs.
It does not police a human posting by hand (not the risk) or a publish primitive
outside the matcher. Ships cross-machine via install-standards-egress-gate.py.
"""
from __future__ import annotations
# os and sys are imported BEFORE the guard because they are what the guard's own
# handler needs. The first version imported them inside its except block, so if
# `import os` was what failed, the fallback `import os as _os` failed too - unhandled,
# exit 1, fail-open, in the handler written to prevent exactly that. Found by
# independent review at b0f45e37. If these two cannot be imported the interpreter
# is not functioning and no in-process guard can help; everything else stays
# inside the try below.
import os
import sys

# IMPORTS INSIDE THE EXIT-CODE GUARANTEE. This gate claims it exits 0 or 2 and
# nothing else, including when a dependency fails to import - and until now that
# claim was false here: an ImportError at module scope exits 1, before any handler
# exists, and Claude Code treats a non-2 exit as a non-blocking error, so the tool
# runs. Found by independent review at 5666f45a, which was enforcing the claim my
# own review brief made. A module cannot wrap its own scope without reindenting
# every line, but the imports are what the claim named, and they can be.
try:
    import json
    import re
except BaseException:  # noqa: BLE001 - a gate that cannot load has not consented
    try:
        sys.stderr.write("standards-claim-gate: BLOCKED - a dependency failed to import, "
                          "so the gate could not load. That is not consent.\n")
    except BaseException:
        pass
    os._exit(2)

# Licensed section index — top-level sections that EXIST (mirror of the owner's
# LICENSED standards, RestoreAssist lib/standards/s520-sections.ts / s500).
VALID_SECTIONS = {
    "S520": set(str(n) for n in range(1, 14)),   # §1–13
    "S500": set(str(n) for n in range(1, 15)),   # §1–14
}

STD_STRICT = re.compile(r"\b(?:ANSI/)?(?:IICRC[\s-]*)?S[\s\u2010-\u2015-]?5\d0\b|\bthe standard\b", re.I)
SEARCH_GIMMICK = re.compile(r"\bsearch(?:ing)?\s+(?:the\s+)?(?:ANSI/)?(?:IICRC[\s-]*)?S[\s\u2010-\u2015-]?5\d0\b[^.\n]{0,30}\bfor\b", re.I)
CLAIM_VERB = re.compile(
    r"\b(?:mention|contain|say|state|reference|address|cover|include|list|require|mandate|prohibit|ban|forbid|permit|allow|specif|stipulate|dictate|define|treat|classif|omit|lack|ignore|exclude)(?:s|es|ed|d|ing|y|ies)?\b"
    r"|\bis\s+silent\b|\bdoes\s*n['o]t\b|\bdoesn'?t\b|\bnever\b|\bno\s+(?:mention|reference|occurrence)\b|\bzero\b|\bonly\s+(?:once|twice|\d)\b|\bout\s+of\s+scope\b",
    re.I,
)
ABSENCE = re.compile(
    r"\b(?:does\s*n['o]t|doesn'?t|do\s*n['o]t|don'?t|never|is\s+silent|are\s+silent|no\s+(?:mention|reference|occurrence|instance|requirement|guidance|provision|statement)|zero\s+(?:mention|reference|occurrence|instance)|not\s+(?:found|mentioned|present|listed|referenced)\s+in|nowhere\s+in|out\s+of\s+scope|isn'?t\s+(?:there|in\b)|not\s+a\s+single|omits?|omitted|omitting|lacks?|lacking|excludes?|excluded|excluding|ignores?|ignored|makes\s+no\s+(?:mention|reference)|(?:contains?|has)\s+no\s+(?:mention|reference|occurrence|instance)|(?:has|have|had)\s+nothing\s+to\s+say|says?\s+nothing|said\s+nothing|absent\s+from|will\s+not\s+find|won'?t\s+find|missing\s+any\s+(?:mention|reference)"
    # Fourteen ordinary spellings of the SAME unverifiable absence measured
    # 2026-08-30: baseline "does not mention" blocked and every one of these
    # published. An absence claim does not become verifiable by being reworded.
    r"|(?:fails?|failed|declines?|declined|refuses?|refused|neglects?|neglected)\s+to\s+(?:mention|reference|address|say|state|discuss|define|specify|cover|include|list|note|name)"
    r"|(?:is|are|was|were|remains?|remained|stays?|stayed)\s+(?:\w+ly\s+){0,2}silent"
    r"|zero\s+(?:mentions|references|occurrences|instances|hits)"
    r"|not\s+(?:one|a\s+single)\s+word"
    r"|(?:conspicuously|notably|entirely|completely|wholly|totally)\s+absent"
    r"|unmentioned|unaddressed|unreferenced"
    r"|(?:come|comes|came|coming)\s+up\s+empty"
    r"|not\s+part\s+of\s+(?:it|them|the\s+standard|that\s+standard)"
    r"|nothing\s+in\s+(?:the\s+)?(?:ANSI/)?(?:IICRC[\s-]*)?(?:S[\s\u2010-\u2015-]?5\d0|standard)"
    r")\b",
    re.I,
)
# Three idioms too common in ordinary copy to ban outright -- a course can
# legitimately "stop short of" advanced content. They are banned ONLY when the
# STANDARD ITSELF is the grammatical subject, i.e. the standard reference is
# immediately followed by the verb. "We cover S500 SS12 ... then stop short of
# the advanced applicator content" stays publishable; "S520 stops short of
# naming hydroxyl" does not. Narrower than ABSENCE on purpose.
STD_SUBJECT_GAP = re.compile(
    r"(?:\bS[\s\u2010-\u2015-]?5\d0(?::\d{4})?\b|\bthe\s+standard\b)\s+(?:\w+ly\s+)?(?:"
    r"skips?\s+(?:over\s+)?[^.\n]{0,40}?\b(?:entirely|altogether|completely|whatsoever)\b"
    r"|leaves?\s+[^.\n]{0,40}?\bout\b"
    r"|stops?\s+short\s+of\b"
    r"|glosses?\s+over\b"
    r")",
    re.I,
)
# A paragraph opening with a finite verb has no subject of its own; it inherits
# the one named in an earlier paragraph. Used only to decide which paragraphs may
# be JOINED across a gap -- it never blocks anything by itself.
VERB_START = re.compile(
    r"^\W{0,3}(?:does\s*n['o]t|do\s*n['o]t|don'?t|doesn'?t|is\b|are\b|was\b|were\b"
    r"|has\b|have\b|had\b|never\b|no\b|not\b|nothing\b|fails?\b|failed\b|declines?\b"
    r"|refuses?\b|neglects?\b|omits?\b|lacks?\b|excludes?\b|ignores?\b|skips?\b"
    r"|leaves?\b|stops?\b|remains?\b|stays?\b|says?\b|states?\b|mentions?\b"
    r"|references?\b|contains?\b|covers?\b|includes?\b|lists?\b|requires?\b"
    r"|mandates?\b|prohibits?\b|specifies\b|you\s+(?:will|won'?t|wont|can'?t)\b"
    r"|search(?:ing|es)?\b|look(?:ing|s)?\b|read\b)",
    re.I,
)
TAG_LINE = re.compile(r"^(?:[#@]\w[\w-]*[\s,]*)+$")
SECTION_CITE = re.compile(r"(?:§|section)\s?(\d{1,2})(?:\.\d+)*", re.I)
# STRONG assertion of regulatory content — unambiguously claims what the standard
# itself requires/prohibits/says. Soft verbs (cover/include/reference/treat/list)
# are excluded: they appear in legit nominative copy ("aligned to S500 and covering
# the workflow") and would false-positive the uncited-claim rule at the egress moment.
STRONG_ASSERT = re.compile(
    r"\b(?:require|mandate|prohibit|forbid|ban|permit|allow|specif|stipulate|dictate)(?:s|es|ed|d|ing|y|ies)?\b|\b(?:states?|says?)\s+that\b",
    re.I,
)
# A numeric/count assertion about the standard ("references it only twice",
# "mentions X 3 times") is a false-positive-count evasion — block if uncited.
COUNT_CLAIM = re.compile(
    r"\b(?:only\s+)?(?:once|twice|thrice|\d+\s+times?"
    r"|(?:one|two|three|four|five|six|seven|eight|nine|ten)\s+times?)\b"
    r"|\bonly\s+\d+\b",
    re.I,
)


def which_standard(text: str):
    m = re.search(r"\bS[\s\u2010-\u2015-]?5(\d)0\b", text, re.I)
    return f"S5{m.group(1)}0" if m else None


# Editors, phones and social composers silently substitute curly quotes, so a
# straight-apostrophe-only pattern misses the spelling most likely to be published.
# Normalising here covers every regex below at once, including the variants the
# 2026-08-29 review did not name. Found by independent review 2026-08-29.
APOSTROPHES = "\u2019\u2018\u02bc\u00b4"


def evaluate_line(text: str):
    for ch in APOSTROPHES:
        text = text.replace(ch, "'")
    if not STD_STRICT.search(text):
        return None
    if SEARCH_GIMMICK.search(text):
        return ('The "search the standard for the word X" framing is banned (2026-07-15) -- '
                "it invites an unprovable absence claim.")
    # ABSENCE is checked BEFORE CLAIM_VERB, not after. CLAIM_VERB lists reporting verbs
    # (mention, contain, state...), and an absence claim does not need one: "IICRC S520.
    # It isn't there at all." carries no CLAIM_VERB, so the ABSENCE branch below was
    # unreachable for it and the claim shipped. An absence assertion beside a standard
    # reference is the banned 2026-07-15 shape whatever verb carries it.
    if ABSENCE.search(text) or STD_SUBJECT_GAP.search(text):
        return ("ABSENCE claim about a standard is banned -- absence cannot be verified from a "
                "table-of-contents index. State what the standard DOES say, cited by section.")
    if not CLAIM_VERB.search(text):
        return None
    cite = SECTION_CITE.search(text)
    std = which_standard(text)
    asserts = bool(STRONG_ASSERT.search(text) or COUNT_CLAIM.search(text))
    if cite:
        top = str(int(cite.group(1)))  # normalise §09 -> "9"
        if std and std in VALID_SECTIONS:
            if top not in VALID_SECTIONS[std]:
                return (f"Cited section {cite.group(1)} does not exist in {std} -- a fabricated "
                        "section is worse than the original error. Verify against the licensed index.")
        elif asserts:
            # cite present but no verifiable standard (unnamed, or unsupported like S540)
            return ("A cited section could not be verified -- name the standard (S500/S520) and cite "
                    "a section that exists in the licensed index. An unverifiable citation is the 2026-07-15 failure.")
        return None
    if asserts:
        return ("A claim about what a standard requires/prohibits/says (or how many times it "
                "mentions something) must cite a section (section x[.x]) verified against the licensed "
                "index -- an uncited assertion is the 2026-07-15 failure.")
    return None


# Eight keys were read. Measured 2026-08-30 with the SAME absence claim as the
# value: it BLOCKED for the first eight and PUBLISHED for every one of the rest.
# A Gmail send carries the claim in `subject` with a bland `body`; a Slack post
# carries it in `blocks[].text.text`; a chrome form_input carries it in `value`.
# A publish key the extractor does not read is a publish key the gate does not
# guard. The hook only ever sees publish-shaped tool calls (settings.json matcher
# is chrome computer / telegram reply / mcp__*__(post|publish|tweet|create_post|
# send_message|create_draft)), so widening the key set does not reach Bash, Write
# or Edit payloads.
PUBLISH_KEYS = (
    "text", "message", "content", "body", "status", "caption", "post", "comment",
    "subject", "title", "html", "markdown", "value", "description", "summary",
    "note", "blocks", "prompt", "input",
)


def _strings(v, depth: int = 0):
    """Every string under a publish key, whatever container it arrived in.

    An `isinstance(v, str)` filter dropped {"text": ["claim"]} on the floor and
    exited 0, and Slack's blocks are a list of dicts by construction -- so the
    two richest publish shapes were invisible to a str-only read.
    """
    if isinstance(v, str):
        return [v] if v.strip() else []
    if depth >= 6:
        return []
    out = []
    if isinstance(v, list):
        for item in v:
            out += _strings(item, depth + 1)
    elif isinstance(v, dict):
        for item in v.values():
            out += _strings(item, depth + 1)
    return out


def extract_publish_text(tool_name: str, tool_input: dict) -> str:
    if not isinstance(tool_input, dict):
        return ""
    # claude-in-chrome browser composer: a `type` action carries the post text.
    if tool_name.endswith("__computer"):
        if str(tool_input.get("action", "")).lower() != "type":
            return ""
        return str(tool_input.get("text", ""))
    # social / publish MCPs: content lives under a handful of common keys.
    # EVERY key is read, not the first non-empty one. Returning the first meant a
    # filled metadata field hid everything after it: the identical absence claim
    # that blocked in `text` shipped from `body` behind text="Posting now". The
    # gate inspects what is being PUBLISHED, and all of these are published.
    parts = []
    for k in PUBLISH_KEYS:
        parts += _strings(tool_input.get(k))
    return "\n".join(parts)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception as exc:
        # This returned 0 with EMPTY output, which is byte-identical to a real
        # pass, so a malformed payload shipped unverified standards copy while
        # looking like a clean gate. A check that could not run must never look
        # like a check that passed. Found by independent review 2026-08-29.
        sys.stderr.write(
            "\nBLOCKED: standards-claim egress interlock -- DID NOT RUN\n\n"
            f"The hook payload could not be parsed ({type(exc).__name__}). This "
            "gate cannot tell whether the outgoing content makes an unverified "
            "claim about an IICRC standard, and the 2026-07-15 incident it guards "
            "is public and irreversible. Failing closed is the only honest answer.\n\n"
            "Re-issue the tool call. If this repeats the hook input is malformed "
            "and the harness needs fixing -- do not route around the gate.\n"
        )
        return 2
    tool_name = payload.get("tool_name", "")
    tool_input = payload.get("tool_input", {}) or {}

    text = extract_publish_text(tool_name, tool_input)
    # The floor used to run before anything looked for a standard, so "S520 omits
    # ozone." (17 chars) was exempt from the gate entirely -- and a short post is the
    # most publishable shape there is. The floor now only skips text that names no
    # standard at all. Review 2026-08-29 round 3.
    if not text.strip():
        return 0
    if len(text) < 20 and not STD_STRICT.search(text):
        return 0  # not a substantive publish payload

    # Scanning line by line meant a claim whose subject and verb landed on different
    # lines was never evaluated: "IICRC S520:\nDoes not mention hydroxyl." passed, and a
    # composer box that wraps was enough to walk past the interlock. Paragraphs are now
    # scanned too, with whitespace collapsed. Joining STOPS at a blank line on purpose --
    # flattening the whole payload would block legitimate copy whose standard reference
    # and unrelated absence wording sit in different paragraphs. Found by independent
    # review 2026-08-29.
    units = list(text.splitlines())
    paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text) if p.strip()]
    units += paras
    # ADJACENT paragraphs are also joined. A heading and its body are one claim that a
    # blank line happens to separate -- "IICRC S520" then "Does not mention hydroxyl"
    # is the incident shape, and paragraph-only scanning missed it. Pairs, not the whole
    # payload: joining everything would let a standard named at the top of a long
    # document combine with unrelated absence wording at the bottom. Review 2026-08-29 r3.
    units += [a + " " + b for a, b in zip(paras, paras[1:])]
    # Adjacency was the wrong axis. Measured 2026-08-30: "IICRC S520\n\nDoes not
    # mention hydroxyl." blocked and the identical claim with ONE photo caption
    # between them published, as did three paragraphs apart. A paragraph that
    # STARTS with its verb has an ELIDED SUBJECT -- "Does not mention hydroxyl."
    # is a sentence whose subject is the standard named further up -- so it binds
    # to the nearest preceding standard paragraph at any distance. A paragraph
    # that supplies its own noun subject ("The delivery docket is not mentioned in
    # the site manifest") binds to nothing, which is what keeps ordinary long-form
    # copy publishable. Subject elision, not proximity, is the real signal.
    for i, p in enumerate(paras):
        if STD_STRICT.search(p) or not VERB_START.match(p):
            continue
        for j in range(i - 1, -1, -1):
            if STD_STRICT.search(paras[j]):
                units.append(paras[j] + " " + p)
                break
    # A hashtag line is metadata for the WHOLE post, not for the paragraph it
    # happens to sit beside, so a standard named only in the tags binds to every
    # paragraph. Tags naming no standard bind nothing.
    for ti, t in enumerate(paras):
        if TAG_LINE.match(t) and STD_STRICT.search(t):
            units += [p + " " + t for pi, p in enumerate(paras) if pi != ti]
    findings = [f for f in (evaluate_line(u) for u in units) if f]
    if not findings:
        return 0

    # A STANDARDS_EGRESS_OVERRIDE=1 escape hatch used to sit here and it was removed.
    # It was labelled "human sign-off", but an environment variable proves nothing about
    # who set it: any process, script or agent in this session could set it, and the
    # stderr line recorded that an override happened without recording who authorised it.
    # That makes it a bypass wearing the word override. The gate protects a PUBLIC claim
    # about an IICRC standard after a real 2026-07-15 incident, so the honest way past it
    # is to fix the claim, not to set a variable. Same defect class as the
    # ESTATE_SYNC_VISIBILITY_GUARD and CLAUDE_ALLOW_DOWNGRADE bypasses closed today.

    sys.stderr.write(
        "\nBLOCKED: standards-claim egress interlock (2026-07-15 incident)\n\n"
        "This publish contains an unverified claim about an IICRC standard:\n  - "
        + "\n  - ".join(dict.fromkeys(findings))
        + "\n\nBefore publishing brand copy about a standard:\n"
        "  1. Verify against the LICENSED index (RestoreAssist lib/standards/*.ts + Drive RAG), never a scrape.\n"
        "  2. ABSENCE claims are banned; positive claims must cite a section that exists.\n"
        "  3. Get human sign-off (this is an L2 / irreversible-reputation action).\n"
        "Reword and retry. There is no environment-variable override to set.\n"
    )
    return 2


# ONE GUARD FOR THE CLASS. Claude Code blocks a PreToolUse call on exit 2 and treats
# every other non-zero exit as a NON-BLOCKING error, so the tool runs. An uncaught
# traceback in a gate is therefore not a crash, it is a silent approval.
#
# Ported from hooks/phone/pretooluse_gate.py, where this shape was closed over three
# review rounds. Independent review at a664be4a found it still open here, and it was
# reproduced before being fixed: this gate exited 1 on a JSON list payload.
# Three properties, all load-bearing:
#
#   * main() is called INSIDE the guard, so anything it raises is caught;
#   * the explaining print is itself wrapped, because printing to a broken stderr raised
#     out of the handler whose whole job is catching exceptions, and exited 1;
#   * the exit goes through os._exit, because sys.exit runs interpreter shutdown and a
#     stream that fails to flush there changes the status to 120 - non-2 by another route.
try:  # one block-log format for every blocking hook: hooks/lib/block_log.py
    import os as _bl_os
    sys.path.append(_bl_os.path.join(_bl_os.path.dirname(_bl_os.path.realpath(__file__)), '..', 'lib'))
    from block_log import run_logged
except ImportError:  # not installed beside this hook: decide exactly as before, unlogged
    def run_logged(_hook, fn):
        return fn()


if __name__ == "__main__":
    try:
        _code = run_logged("standards_claim_egress_gate", main)
    except BaseException as _exc:  # noqa: BLE001 - deliberate, see above
        _code = _exc.code if isinstance(_exc, SystemExit) else None
        try:
            sys.stderr.write(
                "standards-claim-gate: BLOCKED - the gate failed to run ("
                + type(_exc).__name__ + ": " + str(_exc) + "). A gate that could not run "
                "has not granted consent.\n")
        except BaseException:
            pass  # a gate that cannot explain itself still has to block
    _status = 0 if _code == 0 else 2
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.flush()
        except BaseException:
            pass
    os._exit(_status)
