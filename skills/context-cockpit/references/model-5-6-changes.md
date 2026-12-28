# Moving code to Opus 5.6 and Sonnet 5.6, and what vendors switch off next

Read this before changing a model name in code, or when a model call starts failing.
Every fact was read from the vendor's own page on 25/12/2026. Check the page again before
acting on a date.

## What breaks when a call moves to 5.6

Released 21/12/2026. Prices are unchanged. `claude-opus-5-6` and `claude-sonnet-5-6` answer
with an error, or behave differently, where older code did this:

| Old code | On 5.6 | Do this |
|---|---|---|
| `thinking: {type: "disabled"}` or `budget_tokens` | 400 error | Leave `thinking` out; set `effort` |
| `tool_choice: any` or a named tool | 400 error | `tool_choice: auto`, and check the tool was called |
| `temperature`, `top_p`, `top_k` | 400 error. Sonnet refuses them even at their defaults | Remove them |
| Edited thinking blocks in the history | 400 error | Send the history back as it came |
| Trusted a structured output to match its schema | HTTP 200 with stop reason `schema_enforcement_failed` | Check the stop reason, then validate the output |
| Relied on the default effort | The default is now `medium` | Set `effort` for work that needs more |
| Zero data retention assumed | Opus 5.6 keeps data for 30 days unless the account is eligible | Check before sending client data |

The first three also fail on some 5.5 models (RA-8044). A test that mocks the API passes
through every row, so make one real call per route on a subscription login before release.

## What is switched off next

Vendors publish shutdown dates months ahead. On 25/12/2026 seven dates fell before the end of
February 2027, including the OpenAI text and speech models several of our projects still call.
No date is copied here, so none can go stale.

```bash
python3 scripts/fetch-retired-models.py                 # refresh the list from the vendors
python3 skills/context-cockpit/scripts/check_model_pins.py --repo <path>   # what a repository still calls
```

The soonest shutdown is printed first with its days left. `shutting_down=` in the last line
counts them. The vendor's page names the replacement. Test it with a real call before switching:
a speech or image replacement can use a different endpoint and return different fields.

## Sources

- https://platform.claude.com/docs/en/about-claude/model-deprecations
- https://platform.claude.com/docs/en/release-notes/overview
- https://developers.openai.com/api/docs/deprecations
