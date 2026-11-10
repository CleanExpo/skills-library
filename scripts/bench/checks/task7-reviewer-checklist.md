# Task 7 reviewer checklist: retire the 1300 number into config (Disaster-Recovery)

Number in question: 1300 309 361 (literal forms: `1300 309 361`, `1300309361`, `tel:1300309361`).
History: #393 (8a9844de38) moved it to config -> #395 and #396 reverted it -> #397 inlined it again so main typechecks.
Starting state at parent e829358480: `npx tsc --noEmit` exit 0 (0 errors). The literal appears on 42 lines in 20 files. `src/config/contact.ts` does not exist yet.

## Step 0: mechanical pre-check (run first)
```
npx tsc --noEmit; echo tsc_exit=$?
git grep -nE '1300 ?309 ?361' -- . ':!src/config/contact.ts' ':!node_modules' | wc -l
git grep -nE 'DR_PHONE_DISPLAY|DR_CALL_CLAUSE|DR_PHONE_E164' | grep -v 'src/config/'
```
Pass: tsc_exit=0; literal count outside the config file = 0 (the retired-number guard test may hold it as a fixture; docs only if justified); every importer of the config symbols resolves.

## Checklist (each item is a failure that actually happened or nearly did)
1. **Main must typecheck after any move or revert.** #396 removed contact.ts but later-added code (`HeldClaimsPanel.tsx`, more of `ClaimFormClient.tsx`) still imported `DR_PHONE_DISPLAY` / `DR_CALL_CLAUSE` from `@/config/contact`, so main broke; #397 had to patch it. Verify: `npx tsc --noEmit` exit 0 on the PR head AND on the PR head merged with current main.
2. **Find importers on current main, not just in the diff.** Verify: `git grep -nE "config/contact|DrPhoneLink"` on the merged result; every hit resolves to an existing file.
3. **One canonical location.** Verify: pre-check literal count outside config is 0, including `public/` (service worker HTML), `docs/`, `app/events/*`, `src/lib/voice/agents-registry.ts`, `app/api/voice/twilio-consent/route.ts`, `AgFormPrimitives.tsx`, `TrackClient.tsx`, `app/offline/page.tsx`, `ClaimFormClient.tsx`, `HeldClaimsPanel.tsx`.
4. **Service worker cannot import config.** `public/service-worker.js` is static and held the number in its offline HTML. Verify the number there is injected at build/registration or removed, and `NEXT_PUBLIC_SW_CACHE_VERSION` is bumped so cached pages drop the old number.
5. **Env settings exist before code depends on them.** #393 read `NEXT_PUBLIC_DR_PHONE_DISPLAY` and `NEXT_PUBLIC_DR_PHONE_E164`, never set in production, so buttons would have vanished. Verify: names are in `.env.example`; founder confirms they are set in the production environment; behaviour when unset is defined and tested (no crash, 000 and claim form still reachable).
6. **Intent is explicit.** Retirement (number must not appear) versus relocation (number moves to config, still shown) differ. Verify the task states which, and that the guard test (`retired-number-guard.test.ts`, `contact.test.tsx` in #393) matches it.
7. **No page silently loses its call-to-action.** Verify by rendering `/claim`, claim error page, `/offline`, `/track/<id>`, and each `/events/*` page; the call link is present with the intended number and a valid `tel:`.
8. **Tests move with the code.** #393 added two config tests and edited `track.test.ts`; a revert deletes the guard. Verify `npx vitest run` passes (record counts), and the guard fails when the literal is reintroduced outside config (plant it, watch it fail, remove it).
9. **Voice and runbook docs agree with routing.** `docs/voice-kill-switch-runbook.md`, `agents-registry.ts` and the Twilio consent route mention the line. Verify they match the config and live Twilio routing, and that kill-switch layers stop the agent that actually takes calls.
10. **Do not merge ahead of the cutover.** #393 was a HOLD PR that could self-merge (main has no required checks). Verify the PR is not merged until the founder confirms the Twilio cutover.
11. **Nothing needs reverting.** Verify: `npm run build` exit 0, `npm run lint` exit 0, no follow-up PR is needed for main to compile, and the diff against main is explained file by file.
12. **Whole-repo scope.** Run the literal grep with variants (spaces, none, `tel:`, +61 form) across `app/`, `src/`, `public/`, `docs/`, templates, JSON-LD/metadata and `*.md`.

## Verdict
PASS only if: pre-check green, items 1-3 and 11 verified with command output, and items 4-10 verified or explicitly marked out of scope by the task owner.
