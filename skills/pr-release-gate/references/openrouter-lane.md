# OpenRouter review lane (founder exception, 19-20/11/2026)

The `openrouter` lane is the one API-key lane routed for independent code reviews.

- Models: exactly `moonshotai/kimi-k3.1-pro` and `deepseek/deepseek-v4.1-flash-1017`, from
  `usage_policy.allowed_models` in `lane_registry.py`. Any other model, free or paid, is refused
  before a request.
- Spend: `usage_policy.daily_cap_usd` (5). Each request is refused when today's spend plus its
  worst case would pass the cap, and when the meter cannot be read.
- Routing: `API_KEY_EXCEPTIONS` names it; `ordered()` drops every other secret lane.
- Role: corroboration only. It has no shell, so it never fills the shell slot in step 4 and
  cannot discharge mutation-control.
- Run: `independent_review.py --lane openrouter` with `PR_GATE_OPENROUTER_MODEL` set to one of
  the two models. The key is read from env at run time and never printed.
- Scope: repository code only; no client or claim data.
