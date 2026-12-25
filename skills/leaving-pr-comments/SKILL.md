---
name: leaving-pr-comments
description: "Formats every GitHub comment an agent posts on Phill's behalf: a robot-marked attribution note naming the model, then a direct reply that leads with the conclusion and cites the code, check or reproduction. Use whenever posting a PR comment, inline review comment, reply to a bot or reviewer, or the explanation before resolving or dismissing feedback."
---

# Leaving PR Comments

Adapted from Theo Browne's `leaving-pr-comments` (t3dotgg/tstack, MIT; see [NOTICE.md](NOTICE.md)).

Start every agent-written comment with this GitHub note callout:

```md
> [!NOTE]
> 🤖 **<model> responding on behalf of Phill**

Actual comment starts here.
```

- Use the human-readable model name the harness reports. If it exposes none, use the harness
  name alone. Never guess or substitute another model's name.
- Keep the attribution inside the note and the reply outside it. The context line starts with
  the robot emoji. No horizontal rule, heading, signature or second attribution.
- Apply it to top-level PR comments, inline review comments, replies to bots or reviewers, and
  explanations written before resolving or dismissing feedback. Not to PR descriptions, commit
  messages, or text Phill asked to post word for word.

Write the reply itself directly, in AU English:

- Lead with the conclusion.
- Cite the code, behaviour, check or reproduction it rests on.
- Keep it short: no filler, canned thanks or status narration.
- Separate verified facts from judgement.

Before posting, check the whole comment, quotes and attachments for secrets and private
details. Preview the Markdown so quoting and blank lines render as intended. After posting,
confirm GitHub returned the comment or review URL. Resolve a review thread only after its
reply posted successfully.
