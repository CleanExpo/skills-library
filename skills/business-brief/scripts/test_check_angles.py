#!/usr/bin/env python3
"""The angle checker must refuse each planted fault, and pass the clean set."""
import copy
import contextlib
import datetime as dt
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_angles as ca  # noqa: E402

EXAMPLE = json.loads((HERE.parent / "references" / "example-angles.json").read_text(encoding="utf-8"))


COPY_FIELDS = ("headline", "body", "cta")  # written out, so dropping one from the checker is caught


def run_cli(*args):
    return subprocess.run([sys.executable, str(HERE / "check_angles.py"), *map(str, args)],
                          capture_output=True, text=True, timeout=30)


def run_on(path, today):
    """The command itself, on a chosen day, so no test starts to fail when a real claim falls due."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = ca.main([str(path)], today)
    return code, out.getvalue()


def checked_on(rules):
    return max(dt.date.fromisoformat(c["checked"]) for c in rules["claims"])


class AngleSet(unittest.TestCase):
    def setUp(self):
        self.rules = ca.load_brief("restoreassist")
        self.today = checked_on(self.rules)
        self.data = copy.deepcopy(EXAMPLE)

    def problems(self):
        return ca.check_set(self.data, self.rules, self.today)

    def refused(self, *fragments):
        found = self.problems()
        for fragment in fragments:
            self.assertTrue(any(fragment in p for p in found), f"{fragment!r} not in {found}")

    def test_clean_set_passes(self):
        self.assertEqual(self.problems(), [])

    def test_missing_lens(self):
        self.data["angles"].pop()
        self.refused("lens limits: used 0 times")

    def test_repeated_and_unknown_lens(self):
        self.data["angles"][0]["lens"] = "time"
        self.data["angles"][2]["lens"] = "vibes"
        self.refused("lens time: used 2 times", "lens 'vibes': not one of the twelve")

    def test_near_copy(self):
        self.data["angles"][1]["headline"] = self.data["angles"][0]["headline"] + " Yet."
        self.refused("angles 1 and 2: headline is nearly the same")

    def test_the_same_ad_dressed_differently(self):
        one, two = self.data["angles"][:2]
        for first, second, field in (
                (("Start now", "See it here"), ("\u2018Start now\u2019", "\u2018See it here\u2019"), "headline"),
                (("Start now", "See it here"), ("Begin", "'See it here'"), "body"),
                (("Don't wait", "a b"), ("Don\u2019t wait", "c d"), "headline"),
                (("Start now", "See it here"), ("See it here", "Start now"), "whole ad"),
                (("Easy setup", "a b"), ("Easy set-up", "c d"), "headline"),
                (("Easy setup", "a b"), ("Easy set up", "c d"), "headline"),
                (("Don't wait", "a b"), ("Don\u2018t wait", "c d"), "headline")):
            with self.subTest(second=second):
                (one["headline"], one["body"]), (two["headline"], two["body"]) = first, second
                self.refused(f"angles 1 and 2: {field} is nearly the same")

    def test_a_field_needs_a_word(self):
        for field in ("headline", "body", "cta"):
            for text in ("...", " ", "42"):
                with self.subTest(field=field, text=text):
                    self.data = copy.deepcopy(EXAMPLE)
                    self.data["angles"][0][field] = text
                    self.refused(f"angle 1 (pain): {field} is empty")

    def test_the_offer_needs_a_word(self):
        for text in ("...", "$", " "):
            self.data["offer"] = text
            self.refused("offer: name the one offer")

    def test_broken_text_is_still_a_readable_refusal(self):
        self.data["angles"][0].update(lens="\ud800", headline="Certified")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "angles.json"
            path.write_text(json.dumps(self.data), encoding="utf-8")
            run = run_cli(path)
        self.assertEqual((run.returncode, run.stderr), (1, ""))
        self.assertIn("headline: says 'certif*'", run.stdout)

    def test_punctuation_does_not_split_a_banned_phrase(self):
        for text in ("Founding \u201ctrial\u201d", "Founding *trial*", "Founding: trial", "Founding_trial",
                     "Founding - trial", "Founding\u2026trial", "#FoundingTrial", "Found-ing trial"):
            for field in COPY_FIELDS:
                with self.subTest(field=field, text=text):
                    self.data = copy.deepcopy(EXAMPLE)
                    self.data["angles"][0][field] = text
                    self.refused(f"angle 1 (pain) {field}: says 'founding trial'")

    def test_a_phrase_cannot_hide_across_two_fields(self):
        angle = self.data["angles"][0]
        for change in ({"headline": "Founding", "body": "trial for every team"},
                       {"body": "It is founding", "cta": "Trial for you"}):
            with self.subTest(change=change):
                angle.update({"headline": "Look", "body": "Look here", "cta": "Look now", **change})
                self.refused("angle 1 (pain) as a whole: says 'founding trial'")
        angle.update({"headline": "Trial for you", "body": "Look here", "cta": "It is founding"})
        self.data["offer"] = "A founding"
        self.refused("angle 1 (pain) as a whole: says 'founding trial'")
        self.data.update(offer="A walkthrough", footer="Trial")
        self.refused("angle 1 (pain) as a whole: says 'founding trial'")

    def test_claims(self):
        self.data["angles"][0]["claims"] = []
        self.data["angles"][1]["claims"] = ["RA-99"]
        self.refused("cites no claim", "claim 'RA-99' is not in the brief")

    def test_claim_due_for_recheck(self):
        self.today = min(dt.date.fromisoformat(c["checked"]) + dt.timedelta(days=c["recheck_days"])
                         for c in self.rules["claims"])
        self.assertEqual(self.problems(), [], "the recheck date itself is the last good day")
        self.today += dt.timedelta(days=1)
        self.refused("due for a recheck")

    def test_a_number_needs_its_whole_sentence(self):
        good = "The trial covers 10 inspection reports over 15 days"
        for text, allowed in (
                (good, True), (good + ".", True), ("Look here. " + good + "! Then decide.", True),
                (good.upper(), True), ("Look here.\n" + good, True),
                ('"How many?" ' + good, True), ("\u201cHow many?\u201d " + good, True), ("(How many?) " + good, True),
                (f'"{good}."', True), (f'"{good}," they said.', False),
                (good.replace("reports over", "reports\nover"), True),
                (good.replace("reports over", "reports\r\nover"), True),
                ("Look here\n" + good, False), (good + "\n/seat", False),
                (good + ", every day.", False), (good + " (per month).", False), (good + "/week", False),
                (good + " per team.", False), ("Weekly: " + good, False), (good.replace("15", "115"), False),
                ("The trial covers 15 inspection reports over 10 days.", False),
                ("The trial covers 10 inspection visits.", False), ("Save 15% today.", False), ("#10reports", False),
                ("Only $15.", False), ("The plan is $99 a month including GST.", False)):
            for field in COPY_FIELDS:
                with self.subTest(text=text, field=field):
                    self.data = copy.deepcopy(EXAMPLE)
                    self.data["angles"][0].update({"claims": ["RA-1"], field: text})
                    self.assertEqual(any(p.startswith(f"angle 1 (pain) {field}: ") and "has a number" in p
                                         for p in self.problems()), not allowed)
                    if allowed and field == "body":
                        self.assertEqual(self.problems(), [], "nothing else may refuse it either")

    def test_a_price_keeps_its_currency(self):
        for text, allowed in (("The plan is $99 a month including GST.", True),
                              ("The plan is $99 a month including GST (USD).", False),
                              ("The plan is $99 a month including GST\n(USD).", False),
                              ("USD: The plan is $99 a month including GST.", False),
                              ("The plan is HKD $99 a month including GST.", False),
                              ("The plan is US$99 a month including GST.", False)):
            with self.subTest(text=text):
                self.data["angles"][5]["body"] = text
                self.assertEqual(any("has a number" in p for p in self.problems()), not allowed)

    def test_a_number_line_matches_itself_however_it_ends(self):
        for ending in ("", ".", ". ", "!\n"):
            with self.subTest(ending=ending):
                line = "The plan is $99 a month including GST" + ending
                next(c for c in self.rules["claims"] if c["id"] == "RA-3")["number_lines"][0] = line
                self.data["angles"][5]["body"] = line
                self.assertEqual(self.problems(), [])

    def test_offer_number_needs_its_claim(self):
        del self.data["offer_claims"]
        self.refused("offer: 'the restoreassist 15-day free trial' has a number")

    def test_offer_claims_are_checked_without_a_number(self):
        self.data["offer"] = "The RestoreAssist free trial"
        self.data["offer_claims"] = ["RA-99"]
        self.refused("offer: claim 'RA-99' is not in the brief")
        self.data["offer_claims"] = ["RA-6"]
        next(c for c in self.rules["claims"] if c["id"] == "RA-6")["due"] = self.today - dt.timedelta(days=1)
        self.refused("offer: claim RA-6 was due")

    def test_footer_numbers(self):
        self.data["footer"] = "Save 25%"
        self.refused("footer: 'save 25%' has a number")
        self.data["footer"] = "The trial lasts 15 days"
        self.assertEqual(self.problems(), [])

    def test_every_wrong_shape_is_unusable(self):
        """Each value in the file is swapped for a wrong type, dropped, and joined by a key nobody knows."""
        def places(node, path=()):
            yield path
            items = node.items() if isinstance(node, dict) else enumerate(node[:1]) if isinstance(node, list) else ()
            for key, item in items:
                yield from places(item, (*path, key))
        for path in places(EXAMPLE):
            for wrong in (None, 7, True, "RA-99", [7], {"x": 7}):
                data = copy.deepcopy(EXAMPLE)
                node = data
                for key in path[:-1]:
                    node = node[key]
                old = node[path[-1]] if path else data
                if type(wrong) is type(old) and wrong not in ([7], {"x": 7}):
                    continue
                if path:
                    node[path[-1]] = wrong
                else:
                    data = wrong
                with self.subTest(path=path, wrong=wrong), self.assertRaisesRegex(
                        ca.Unusable, "must be an? |must be [a-z]+, not |missing or unknown key"):
                    ca.check_set(data, self.rules, self.today)
        for where in (lambda d: d, lambda d: d["angles"][0]):
            data = copy.deepcopy(EXAMPLE)
            where(data)["offer_claim"] = ["RA-1"]
            with self.assertRaisesRegex(ca.Unusable, "offer_claim"):
                ca.check_set(data, self.rules, self.today)
        del self.data["angles"][0]["claims"]
        with self.assertRaisesRegex(ca.Unusable, "unknown key 'claims'"):
            self.problems()

    def test_banned_words_in_every_copy_field(self):
        self.assertEqual(ca.COPY_FIELDS, COPY_FIELDS)
        for field in COPY_FIELDS:
            for text in ("Fully certified", "FULLY CERTIFIED.", "Guaranteed results", "Join the founding-trial"):
                with self.subTest(field=field, text=text):
                    self.data = copy.deepcopy(EXAMPLE)
                    self.data["angles"][3][field] = text
                    self.refused(f"angle 4 (proof) {field}: says")

    def test_banned_word_in_offer_and_free_footer(self):
        self.data["offer"] = "A guaranteed result"
        self.data["footer"] = "Fully certified"
        self.refused("offer: says", "footer: says")

    def test_hidden_character(self):
        self.data["angles"][0]["body"] = "Fully certi\u200bfied"
        self.refused("outside the allowed set")

    def test_whole_words_only(self):
        self.assertFalse(ca.has_phrase("an unqualified guess", "qualified"))
        self.assertFalse(ca.has_phrase("every buyer", "buy"))
        self.assertTrue(ca.has_phrase("qualified to buy", "qualified"))
        self.assertTrue(ca.has_phrase("qualified to buy", "buy"))
        self.assertFalse(ca.has_phrase("decertified", "certif*"))
        self.assertTrue(ca.has_phrase("safe-to  reoccupy", "safe to reoccupy"))

    def test_empty_field_and_test_first(self):
        self.data["angles"][0]["stop_rule"] = " "
        self.data["test_first"] = ["pain", "pain", "time"]
        self.refused("stop_rule is empty", "test_first: name three different lenses")


class ClosedOffer(unittest.TestCase):
    """Colosseum is closed, so buying words and a missing neutral line are refused."""

    def setUp(self):
        self.rules = ca.load_brief("colosseum")
        self.rules["offer_open"] = False
        self.data = copy.deepcopy(EXAMPLE)
        self.data.update(brief="colosseum", offer="A private walkthrough", offer_claims=[],
            footer=self.rules["required_line"])
        for angle, noun in zip(self.data["angles"], ("leak", "photo", "worksheet", "log", "survey", "note",
                                                     "invoice", "diary", "sample", "question", "gap", "finding")):
            angle.update(claims=["COL-1"], headline=f"The {noun}", cta=self.rules["allowed_ctas"][0],
                         body=f"{noun} beside {noun}s")

    def problems(self):
        return ca.check_set(self.data, self.rules, checked_on(self.rules))

    def test_clean_closed_set_passes(self):
        self.assertEqual(self.problems(), [])

    def test_call_to_action_must_be_listed(self):
        for text in ("Order your report", "Pay now", "Get it at colosseum.com.au", "Sign up now", "Learn more",
                     self.rules["allowed_ctas"][0] + " today"):
            with self.subTest(text=text):
                self.data["angles"][0]["cta"] = text
                self.assertTrue(any(p.startswith("angle 1 (pain) cta: is not one") for p in self.problems()))

    def test_buying_words_and_addresses_elsewhere(self):
        for text in ("Buy a report", "Purchasing is easy", "Order your report", "Order a report today",
            "Ask for prices",
                     "Paying is simple", "Pay now", "Sign-ups open", "Sign ups are open", "Signups",
                     "Free \u201ctrial\u201d", "Order: now", "Go to check-out", "See #BuyNow", "Fast/buy it", "Only $",
                     "See https://example.com", "Visit colosseum.com.au", "Write to me@example"):
            for field in ("headline", "body"):
                with self.subTest(text=text, field=field):
                    before = self.data["angles"][0][field]
                    self.data["angles"][0][field] = text
                    self.assertTrue(any(p.startswith(f"angle 1 (pain) {field}:") and "not open" in p
                                        for p in self.problems()))
                    self.data["angles"][0][field] = before
            with self.subTest(text=text, field="offer"):
                self.data["offer"] = text
                self.assertTrue(any(p.startswith("offer:") and "not open" in p for p in self.problems()))
                self.data["offer"] = "A private walkthrough"

    def test_the_required_line_still_obeys_the_other_rules(self):
        for line, reason in (("Only 999 left", "has a number"), ("Reply at example.com", "has a web address"),
                             ("Order now", "says 'order now'"), ("Neutral\u200b", "outside the allowed set")):
            with self.subTest(line=line):
                self.rules["required_line"] = self.data["footer"] = line
                found = self.problems()
                self.assertTrue(any(p.startswith("footer: ") and reason in p for p in found), found)

    def test_rules_of_another_business(self):
        self.data["brief"] = "restoreassist"
        with self.assertRaisesRegex(ca.Unusable, "but these rules are for"):
            self.problems()

    def test_the_command_says_draft_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "closed.json"
            path.write_text(json.dumps(self.data), encoding="utf-8")
            last_day = min(c["due"] for c in self.rules["claims"])
            code, said = run_on(path, last_day)
            self.assertEqual(code, 0, said)
            self.assertIn("DRAFT ONLY", said)
            code, said = run_on(path, last_day + dt.timedelta(days=1))
            self.assertEqual(code, 1, said)
            self.assertIn("due for a recheck", said)

    def test_required_line(self):
        line = self.rules["required_line"]
        for footer, wrong in ((line, False), (line[:-1], True), ("", True)):
            self.data["footer"] = footer
            found = self.problems()
            self.assertEqual(any(p.startswith("footer") for p in found), wrong, footer)


class CommandLine(unittest.TestCase):
    def test_the_brief_check_names_overdue_claims(self):
        claims = ca.load_brief("carsi")["claims"]
        last_day = min(c["due"] for c in claims)
        first = next(c["id"] for c in claims if c["due"] == last_day)
        self.assertNotIn("RECHECK FIRST: carsi", run_on("--briefs", last_day)[1])
        self.assertIn(f"RECHECK FIRST: carsi claims {first}", run_on("--briefs", last_day + dt.timedelta(days=1))[1])

    def test_exit_codes(self):
        self.assertEqual(run_cli("--briefs").returncode, 0)
        self.assertEqual(run_cli().returncode, 2)
        whole = ca.BRIEFS
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ca.BRIEFS = Path(tmp)
                (ca.BRIEFS / "carsi.md").write_text((whole / "carsi.md").read_text(encoding="utf-8"), encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ca.main(["--briefs"]), 2, "two businesses are missing")
        finally:
            ca.BRIEFS = whole
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "short.json"
            path.write_text(json.dumps({**EXAMPLE, "angles": EXAMPLE["angles"][:11]}), encoding="utf-8")
            run = run_cli(path)
            self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
            self.assertNotIn("NO LISTED FAULT", run.stdout)


class BannedFamilies(unittest.TestCase):
    """One banned idea, every ordinary ending."""

    def test_every_listed_word_covers_its_endings(self):
        """Written out here, not built by the checker, so the two can disagree."""
        for listed, texts in {
                "final report": ("final report", "final reports", "Final-Reports", "the final report's page"),
                "price": ("price", "prices", "priced", "pricing", "price's"),
                "buy": ("buys", "buying"), "discount": ("discounts", "discounted", "discounting"),
                "ship": ("shipped", "shipping"), "supply": ("supplies", "supplied", "supplying"),
                "credit hours": ("credit hour", "credit hours"), "90 days": ("90 day", "90-day", "90 days"),
                "endorse*": ("endorsing", "endorsement")}.items():
            for text in texts:
                with self.subTest(listed=listed, text=text):
                    self.assertTrue(ca.has_phrase(f"See {text} here", listed))
        for listed, text in (("price", "priceless"), ("pay", "payload"), ("final report", "final reporter"),
                             ("90 days", "190 days"), ("rto", "the reporter")):
            with self.subTest(listed=listed, text=text):
                self.assertFalse(ca.has_phrase(text, listed))

    def test_a_rule_written_with_punctuation(self):
        for phrase in ("owner's", "mould/moisture", "C.E.C."):
            self.assertTrue(ca.has_phrase(f"See {phrase} here", phrase), phrase)

    def test_plurals_of_every_listed_phrase(self):
        for path in ca.BRIEFS.glob("*.md"):
            for phrase in [*ca.load_brief(path.stem)["banned"], *ca.SALES]:
                plain = phrase.replace("*", "")
                if plain[-1].isalpha() and plain[-1] != "s" and len(plain.split()[-1]) > 2:
                    with self.subTest(brief=path.stem, phrase=phrase):
                        self.assertTrue(ca.has_phrase(plain + "s", phrase))

    def test_variants(self):
        cases = {
            "carsi": ("Earn a certificate", "Earn certificates", "Get certified", "Earn a credit hour",
                      "Earn credit hours", "Fully accredited", "Our accreditation", "Get licensed", "A licence",
                      "Become qualified", "A qualification", "Nationally recognised", "Guaranteed", "Earn CECs",
                      "Finding leaks", "Find the leak", "Earn C.E.C.s", "I.I.C.R.C. training", "We are an R.T.O.",
                      "I.I.C.R.C.-approved courses", "C.E.C.-eligible", "R.T.O/approved",
                      "Leak finding training"),
            "colosseum": ("Certified", "A certificate", "Compliant", "Compliance", "Proven", "It proves", "Biased",
                          "Validated", "Guarantees", "Endorsement", "Scientifically", "An inspection",
                          "Safe to re-occupy", "Colosseum lists the gap", "Colosseum spots the conflict"),
            "restoreassist": ("Certified", "Compliance", "Guarantees", "Syncing with", "It syncs",
                              "Connected to Ascora", "Migrating from ServiceM8", "Integrates with", "Unlimited inspection reports"),
        }
        for slug, texts in cases.items():
            banned = ca.load_brief(slug)["banned"]
            for text in texts:
                with self.subTest(brief=slug, text=text):
                    self.assertTrue(any(ca.has_phrase(text, word) for word in banned))


class Briefs(unittest.TestCase):
    def test_every_brief_loads(self):
        names = sorted(p.stem for p in ca.BRIEFS.glob("*.md"))
        self.assertGreaterEqual(len(names), 3)
        for name in names:
            ca.load_brief(name)

    def test_broken_briefs_are_unusable(self):
        good = (ca.BRIEFS / "carsi.md").read_text(encoding="utf-8")
        faults = {
            "heading": good.replace("## Never say", "## Notes"),
            "json": good.replace('"claims": [', '"claims": [,'),
            "rung": good.replace('"rung": "PROVEN"', '"rung": "PENDING"', 1),
            "source": good.replace('"source": "https://carsi.com.au/pricing"', '"source": "  "', 1),
            "text type": good.replace('"text": "Team seats are sold per course."', '"text": 42'),
            "future": good.replace('"checked": "', '"checked": "9', 1).replace('"92026', '"2999'),
            "list rung": good.replace('"rung": "PROVEN"', '"rung": ["PROVEN"]', 1),
            "unknown key": good.replace('"rung": "PROVEN"', '"rung": "PROVEN", "expires": "never"', 1),
            "endless days": good.replace('"recheck_days": 30', '"recheck_days": 999999999', 1),
            "huge days": good.replace('"recheck_days": 30', '"recheck_days": 9999999999999999999', 1),
            "repeated key": good.replace('"offer_open": true', '"offer_open": false, "offer_open": true'),
            "repeated claim key": good.replace('"recheck_days": 30', '"recheck_days": 0, "recheck_days": 30', 1),
            "deep": good[:good.index("```json")] + "```json\n" + "[" * 200000 + "\n```\n",
            "other business": good.replace('"business": "CARSI"', '"business": "RestoreAssist"'),
            "no business": good.replace('"business": "CARSI"', '"business": ""'),
            "wrong file": good.replace('"business": "CARSI"', '"business": "Colosseum"').replace("# CARSI",
                "# Colosseum", 1),
            "block too early": good.replace("## Machine rules\n", "") + "\n## Machine rules\n",
            "title": good.replace("# CARSI", "# Another", 1),
            "near heading": good.replace("## Who it is", "### Who it is not"),
            "second heading": good + "\n## Never say\n",
            "open fence": good + "\n```json\n{}\n",
            "second block": good + "\n```json\n{}\n```\n",
            "zero days": good.replace('"recheck_days": 30', '"recheck_days": 0', 1),
            "missing key": good.replace('"recheck_days": 30', '"x": 30', 1),
            "stale figure": good.replace("is $795 a year and", "is $895 a year and"),
            "line without a number": good.replace("Courses start from $20, including GST", "Courses are cheap"),
            "line of two sentences": good.replace("Courses start from $20, including GST", "From $20. Every day"),
            "number the claim lost": good.replace("from $20, in Australian", "from $25, in Australian"),
            "no page status": good.replace("**Status:** open.", "**Status:** closed."),
            "nothing written": good.replace(good[good.index("## Who it helps") + 15:good.index("## The offer")], "\n"),
            "rules first": good[good.index("```json"):] + "\n" + good[:good.index("```json")],
            "wrong section": good.replace("```json", "## Retired rules\n```json"),
            "second title": good.replace("## Machine rules", "# Old\n\n## Machine rules"),
            "rule with no letters": good.replace('"iicrc":', '"...":'),
            "banned action": good.replace('"claims": [', '"allowed_ctas": ["Get certified"], "claims": [', 1),
            "blank line": good.replace('"required_line": ""', '"required_line": " "'),
            "number line list": good.replace('"number_lines": []', '"number_lines": ""', 1),
            "list": good[:good.index("```json")] + "```json\n[]\n```\n",
            "open or closed": good.replace('"offer_open": true', '"offer_open": false'),
            "closed": good.replace('"offer_open": true', '"offer_open": false').replace("** open.",
                "** not open for sale."),
            "date": good.replace('"checked": "', '"checked": "x', 1),
            "repeat": good.replace('"id": "CAR-2"', '"id": "CAR-1"'),
            "open": good.replace('"offer_open": true', '"offer_open": "yes"'),
        }
        # What each fault must be refused for, written by hand: a refusal for another reason hides a lost check.
        reasons = {
            "heading": "needs this heading once: ## Never say",
            "json": "not valid JSON",
            "rung": "CAR-1 has rung 'PENDING'",
            "source": "CAR-1 needs text and a source",
            "text type": "text: must be str, not int",
            "future": "was checked in the future",
            "list rung": "rung: must be str, not list",
            "unknown key": "unknown key 'expires'",
            "endless days": "CAR-1 needs a real checked date and recheck_days",
            "huge days": "CAR-1 needs a real checked date and recheck_days",
            "repeated key": "repeated key 'offer_open'",
            "repeated claim key": "repeated key 'recheck_days'",
            "deep": "not valid JSON (RecursionError)",
            "other business": "must be the same name",
            "no business": "must be the same name",
            "wrong file": "must be the same name",
            "block too early": "belongs under ## Machine rules",
            "title": "must be the same name",
            "near heading": "needs this heading once: ## Who it is",
            "second heading": "needs this heading once: ## Never say",
            "open fence": "exactly one json block",
            "second block": "exactly one json block",
            "zero days": "recheck_days must be 1 or more",
            "missing key": "unknown key 'recheck_days'",
            "stale figure": "$795 a year' has a number the claim does not",
            "line without a number": "must be one sentence with a number in it",
            "line of two sentences": "must be one sentence with a number in it",
            "number the claim lost": "has a number the claim does not",
            "no page status": "offer_open says it is open.",
            "nothing written": "nothing is written under ## Who it helps",
            "rules first": "belongs under ## Machine rules",
            "wrong section": "belongs under ## Machine rules",
            "second title": "must be the same name",
            "rule with no letters": "one could never match",
            "banned action": "'Get certified' breaks the brief's own rules",
            "blank line": "breaks the brief's own rules: no words",
            "number line list": "number_lines: must be a list",
            "list": "must be an object",
            "open or closed": "offer_open says it is not open for sale.",
            "closed": "a closed offer must list its allowed_ctas",
            "date": "CAR-1 needs a real checked date and recheck_days",
            "repeat": "claim id missing or repeated: 'CAR-1'",
            "open": "offer_open: must be bool, not str",
        }
        self.assertEqual(faults.keys(), reasons.keys())
        with tempfile.TemporaryDirectory() as tmp:
            for name, page in faults.items():
                with self.subTest(fault=name):
                    self.assertNotEqual(page, good, "the fault was not planted")
                    (Path(tmp) / "carsi.md").write_text(page, encoding="utf-8")
                    with self.assertRaises(ca.Unusable) as refusal:
                        ca.load_brief("carsi", Path(tmp))
                    self.assertIn(reasons[name], str(refusal.exception))
            (Path(tmp) / "carsi.md").write_text(good, encoding="utf-8")
            ca.load_brief("carsi", Path(tmp))  # the control: only the planted fault was refused

    def test_unreadable_input_is_never_a_pass(self):
        whole = json.dumps(EXAMPLE)
        cases = {
            "not JSON": ("not json", "not valid JSON"),
            "a list": ("[]", "must be an object"),
            "nested too deep": ("[" * 200000, "not valid JSON"),
            "no such brief": (json.dumps({**EXAMPLE, "brief": "nobody"}), "no brief called 'nobody'"),
            "path as brief": (json.dumps({**EXAMPLE, "brief": "../briefs/carsi"}), "is not a plain name"),
            "very long brief": (json.dumps({**EXAMPLE, "brief": "a" * 300}), "aaa"),
            "angles type": (json.dumps({**EXAMPLE, "angles": 1}), "angles: must be a list"),
            "repeated key": (whole.replace('"body": ', '"body": false, "body": ', 1), "repeated key 'body'"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, (text, reason) in cases.items():
                with self.subTest(case=name):
                    path = Path(tmp) / "angles.json"
                    path.write_text(text, encoding="utf-8")
                    run = run_cli(path)
                    self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
                    self.assertIn("COULD NOT CHECK", run.stdout)
                    self.assertIn(reason, run.stdout)
            self.assertEqual(run_cli(Path(tmp) / "absent.json").returncode, 2)


if __name__ == "__main__":
    unittest.main()
