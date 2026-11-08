G="C:/Users/Disaster Recovery 4/2nd Brain/2nd Brain/Grills/18-resume-run-error-kinds.md"; cat >> "$G" <<'EOF'
**Phill's answer (07/11):** "I dont know, thats why I have updated the Systems, so you can use them as now designed"
**Resolution:** DECIDED by delegation. Phill hands technical choices to the agent; the agent takes its recommendations for every question below. Only the founder-gated credential step stays with Phill.

Source check after the answer: the gate's source of truth is CleanExpo/skills-library (`~/.claude` is that repo; gate commits ae5fd6c2, e57ddea0). A backup `supabase_write_gate.py.bak-20261020-mnt-path` shows the /mnt path case was already patched once by hand and came back. So every fix below lands through one reviewed skills-library PR, never a local edit.

## Q2 (agent default): Kind 1 - how does the Bash side of the database gate change?
**Decision:** use the systems as designed. Keep the Supabase MCP allow-list exactly as is (the July incident path). For Bash and PowerShell, check only commands that name a database surface (supabase CLI, psql/pg tools, *.supabase.co, a postgres URL); leave every other command to Claude Code's own permission system and the auto-mode classifier, which already refused a production REST probe on 05/11. Add the PowerShell matcher so both tools follow one rule. Tests: a database write is blocked in both tools; the 07/11 `gh api rate_limit` script passes. The read-only database role (the real lock) is prepared but needs Phill's yes.
**Resolution:** DECIDED

## Q3 (agent default): Kinds 2 and 3 - how does the resume skill stop trusting stale or misplaced handoffs?
**Decision:** /resume-from-handoff gets a step 0: (a) search every handoff home (`docs/session-handoffs/`, `.session-handoff/`, `AppData/Roaming/Claude/side-session-notes/`) and take the newest; (b) for every "do not redo" item, check its evidence age against the gate's 24 h limit and mark it EXPIRED when older; (c) check GitHub for PRs already merged or closed before re-checking them by hand. /session-handoff writes a "valid until" time beside each piece of release evidence.
**Resolution:** DECIDED

## Q4 (agent default): Kind 4 - where do founder-only steps go?
**Decision:** every step refused for an agent becomes a card on the existing board (source-of-truth jobs.json, `sot_hook.py`) tagged founder, with the exact command and a file link. No new tool. The resume skill lists open founder cards oldest first.
**Resolution:** DECIDED

## Q5 (agent default): Kind 5 - how is machine decay caught early?
**Decision:** the resume skill's step 0 also runs the 10-call `gh` probe and one name-lookup timing on the release machine. A fail is reported at the start, before any release step, with the known fix (restart Tailscale or WSL) put on the founder board when it needs his say.
**Resolution:** DECIDED

---

## Final state

**Decided:**
- Q1/Q2: the hand-written Bash rules narrow to database surfaces in both Bash and PowerShell; the MCP allow-list stays; Claude Code's own permissions and auto-mode classifier cover the rest.
- Q3: resume step 0 searches all handoff homes, expires evidence older than 24 h, and checks GitHub first; handoffs carry "valid until".
- Q4: founder-only steps become founder cards on the existing board.
- Q5: resume step 0 runs the gh probe and a name-lookup timing.
- All changes land in one skills-library PR, joined with grill 17's step-2 PR if that branch is open.

**Rabbit holes (to be revisited):**
- The read-only database login per project (RestoreAssist production first): prepared by the build session, created only on Phill's yes (credential change).

**No-gos (explicitly excluded):**
- Local hand edits to the gate or skills outside a skills-library PR.
- Removing the Supabase MCP allow-list.
- Agents creating database logins themselves.

**Appetite:** 1w (one PR, together with grill 17 step 2)

**Next step:** build session on skills-library.
EOF
sed -i 's/^status: in-progress/status: resolved/' "$G"; sed -i 's/^status: grilling/status: grilled/' "C:/Users/Disaster Recovery 4/2nd Brain/2nd Brain/Sketches/18-resume-run-error-kinds.md"; tail -3 "$G"