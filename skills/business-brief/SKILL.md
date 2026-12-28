---
name: business-brief
description: "One-page brief for each Unite Group business (who it is, who it helps, the offer, how it talks, what it never says, and the claims it may make with sources), plus the 12-angle ad method and a first-filter checker for unsourced numbers and banned wording. Use before writing any public words for Colosseum, RestoreAssist or CARSI, or when the user asks for a business brief, ad angles, a campaign, a new hook, or different reasons to buy."
allowed-tools: Read, Bash
---

# Business brief and 12 angles

Read the brief first, then write. An AI that starts from a blank page invents claims.

## 1. Read the brief

Open `briefs/<business>.md`: `colosseum`, `restoreassist` or `carsi`. Read the whole page.

- If the business has no brief, write one from sources you opened today. Copy the headings and the
  machine rules block of an existing brief. Do not write public copy until `--briefs` passes.
- If the business's own client folder or claims register names a stricter rule, the stricter rule wins.
- The last block in each brief, "Machine rules", is the single source for claims and banned words.
  Change a claim there, with its source and the date it was checked.

## 2. Write 12 angles for one offer

One offer, twelve different reasons to act. Each angle uses one lens, and each lens is used once:

| Lens | The question it answers |
|---|---|
| `pain` | What is going wrong today? |
| `time` | Where do the hours go? |
| `clarity` | What becomes easy to see? |
| `proof` | What can the reader check for themselves? |
| `gap` | What is missing that nobody has noticed? |
| `risk` | What does it cost to act on a wrong reading? |
| `handover` | What happens when it passes to the next person? |
| `comparison` | How does it differ from the way it is done now? |
| `objection` | What is the first reason to say no, answered honestly? |
| `moment` | What event makes this matter today? |
| `role` | What does this mean for one named job? |
| `limits` | What does it not do? |

Write each angle as: audience, headline, body, call to action, the claim ids it relies on, what you
expect to happen, and the result that stops it. Format: `references/example-angles.json`.

## 3. Check it

```bash
python3 scripts/check_angles.py --briefs            # every brief is valid
python3 scripts/check_angles.py my-angles.json      # one angle set
```

Run from this folder. This is a first filter, like a spelling check: exit 0 means it found no listed
fault, not that the words are true. It refuses a missing or repeated lens, near copies, a claim that is
not in the brief or is past its recheck date (that date is its last good day), a banned word and a missing
required line. Two rules are allow-lists, so anything not listed is refused:

- **Numbers.** Each claim lists its `number_lines`: whole sentences that carry a number. Copy may use a
  number only in one of those sentences, word for word. To say it another way, add the sentence to the
  brief. A line with a number the claim no longer has makes the brief unusable. A number in `offer` or
  `footer` needs its claim in `offer_claims`.
- **An offer that is not open.** The call to action must be one of the brief's `allowed_ctas`, word for
  word. Buying words and web addresses are refused everywhere else.

A listed word also stops its ordinary endings: `price` stops prices, priced and pricing. For a wider
family add a trailing `*`: `certif*` stops certificate, certified and certify. An irregular form, such as
paid for pay, needs its own line. Punctuation in or between words makes no difference, and each ad is also
read as a whole, so a phrase cannot hide across two parts of it. The required line may contain banned
words, because it denies them; every other rule still applies to it. Buying words are a fixed list in the
script, so a new phrasing can get past them.

A wrong type, a missing, repeated or unknown key, or a brief whose file name, title and business differ
exits 2, which is never a pass.

**What it cannot see:** numbers written as words, a false statement in plain words (including a true
number line beside words that change its meaning), a banned idea in words nobody listed or typed in an
unusual way, and text inside pictures or video. So the finished copy still goes through
`nexus-copywriter`, `claim-verifier` and a reader from a different AI vendor.

## 4. Test three, then learn

Name three angles in `test_first`, chosen to be as different as possible. Show them to the same kind of
reader, for the same time, with one change between them: the angle. Keep the one that earns replies or
enquiries. Stop any that hits its stop rule. Write what happened into the next set.

A pass never means "publish". Every post, email or ad needs Phill's yes on the exact words.
