# OpenRouter review lane (founder exception, 19-20/11/2026)

The `openrouter` lane is the one API-key lane routed for independent code reviews.

- Models: exactly `moonshotai/kimi-k3.1-pro` and `deepseek/deepseek-v4.1-flash-1017`, from
  `usage_policy.allowed_models` in `lane_registry.py`. Any other model, free or paid, is refused
  before a request.
- Spend: `usage_policy.daily_cap_usd` (5). Each request is refused when today's spend plus its
  worst case would pass the cap, and when the meter cannot be read or is not a finite amount of
  zero or more.
- Monthly spend (founder, 25/12/2026, "Yes, US$20 a month in total", for DeepSeek on this key):
  `monthly_cap_usd` also refuses a DeepSeek request when the key's `usage_monthly` (UTC month,
  everything on that key) plus its worst case would pass 20. Never raise it or switch keys. Kimi
  has no monthly cap because `no_monthly_cap` names it. Every allowed model must be in exactly
  one of the two rules; a missing, empty or unreadable rule refuses the lane.
- Figures: the meter, prices, caps, holds and paid costs all go through one check (`_amount`), and
  JSON that holds them through one reader (`_money_json`). Amounts are exact decimals. Text, a
  negative, NaN, or an object that states a figure twice is refused, and a paid cost like that
  keeps the worst case held.
- Price ceiling: `provider` in the registry sends a `max_price` with every request, and the worst
  case is counted at that price, because hosts of one model differ many times in price. A model
  with no ceiling is refused.
- Requests started together: each holds its worst case in
  `~/.local/state/pr-release-gate/openrouter-holds.json` before it is sent, and other requests'
  holds count as spent. A hold becomes the reported cost, and lasts an hour; a failed request
  keeps its worst case held, because it may still be billed. Named limit: a tool or machine that
  does not write holds is seen only through the key's meter, and one using a different key is
  not seen at all.
- Log: each paid reply prints its host, tokens in and out, reasoning tokens and cost.
- Routing: `API_KEY_EXCEPTIONS` names it; `ordered()` drops every other secret lane.
- Role: corroboration only. It has no shell, so it never fills the shell slot in step 4 and
  cannot discharge mutation-control.
- Run: `independent_review.py --lane openrouter` with `PR_GATE_OPENROUTER_MODEL` set to one of
  the two models. The key is resolved at run time and never printed: `OPENROUTER_API_KEY` in
  the environment, then the macOS Keychain item `openrouter-api-key`, then the files in
  `CREDENTIAL_SOURCES` (which hold retired keys). A Keychain item that exists but cannot be
  read stops resolution rather than falling back. A 401 names the store that supplied the key.
- This lane is the only OpenRouter route in the library. The free-model swarm panel
  (`swarm_review.py`, `swarm_bench.py`, `bin/free-models`) enforced neither `allowed_models`
  nor the cap and was removed by UNI-3835 (10/12/2026). `tests/test_openrouter_routes.py`
  fails on any new file in `skills/` that names OpenRouter.
- Scope: repository code only; no client or claim data. Enforced in code by
  `_openrouter_scope_refusal`, before the key is read or any request is made: every changed file
  must be a source, config or repo-doc type (`OPENROUTER_CODE_SUFFIXES` / `OPENROUTER_CODE_NAMES`,
  an allow-list). A `.txt`, `.csv`, `.pdf`, image or unknown file refuses the lane; narrow with
  `--paths` or use a shell lane. Named limit: the content of an allowed file is not inspected.
- Authority: the same Keychain item also serves CARSI course research (reopened 20/11/2026, its
  own $20/day cap). That rule's "every other OpenRouter use stays closed" does not close this
  lane: Phill confirmed on 20/11/2026 that code reviews keep Kimi and DeepSeek, and the Mini
  SHARED-KNOWLEDGE entry was corrected to say so.
