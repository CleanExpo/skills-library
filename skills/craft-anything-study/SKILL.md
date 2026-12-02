---
name: craft-anything-study
description: Runs Craft Anything (storytold/craft-anything, the craft-anything-cli binary) headless to study public reference websites or apps, then turns the captures into pattern notes we can design from. Use when asked to "study these sites", "reference study", "see how competitors lay out their pages", or to run Craft Anything in study or understand mode without the desktop app; covers the consent setup that works headless, what to keep, and what never to copy or commit.
---

# craft-anything-study

Study a reference, keep the pattern, leave the look. Craft Anything opens a site in a real
browser, captures it at several widths and reads its layout. We use that to learn how good
products structure pages, pricing and calls to action, then design our own. We never take a
site's wording, images, logos, colours or styling values, and never ship its assets.

For general investigation of shipped software (binaries, apps, bundles), the tool installs
its own `craft-anything` skill on each machine (`craft-anything-cli setup`, untracked here);
use that. This skill covers one job: a headless study run that ends in notes.

## 1. Check the install

```bash
craft-anything-cli --version     # 0.7.0 was the version this recipe ran on
craft-anything-cli doctor        # install, coding agents and engines
craft-anything-cli mcp --help    # confirm the flags below exist in your version
```

The binary is `craft-anything-cli`, built from a checkout with
`cargo install --path apps/craft-anything-cli` (source used: `~/Developer/craft-anything`).
Read that repo's README for current command names before relying on any here.

**Done when:** `doctor` passes and `mcp --help` lists `--allow-run`, `--deep` and `--project`.

## 2. Do not ask chat to approve opening a site

Opening a website "runs code or changes a device", so Craft Anything asks the person first.
In a headless run there is no person in the app. On 02/12/2026, `craft-anything-cli chat
--deep --project <dir>.cany ...` stopped at `web_site_open` with `consent_required`; approval
typed in chat does not count, and `core_action_approve` is a permission check for coding
agent actions, not site consent. The agent correctly stopped rather than fetch the site
another way. Do not work around this gate.

What worked: start the MCP server for this one run with the approval given on its command
line (`--allow-run`), and give Claude Code only that server.

## 3. Run the study

Make a fresh study folder per run. Write two files into it.

`mcp.json` (one server, a throwaway project folder inside the study folder):

```json
{
  "mcpServers": {
    "craft-anything": {
      "command": "<absolute path to craft-anything-cli>",
      "args": ["mcp", "--allow-run", "--deep", "--project", "<study-dir>/references.cany"]
    }
  }
}
```

`prompt.md`: for each site, `web_site_open` the URL, `web_site_capture` into
`<study-dir>/captures/<short-name>` (a folder that does not exist yet) at widths
`[1440, 390]`, `web_page_show` for the layout outline, then `web_site_close`. Then write
`<study-dir>/reference-study.md` with one section per site (navigation, section order and the
job of each section, how pricing is shown, calls to action and funnel steps, advertised
features), ending with "Patterns worth adopting" and "Patterns to avoid". Tell it to describe
patterns only, never copy wording, images, logos or styling values, to say when a site fails
to load, and to cite the capture folder for each claim.

The command that ran (on the Claude Max login; no `ANTHROPIC_API_KEY` in its environment):

```bash
timeout 2400 claude -p "<contents of prompt.md>" --mcp-config <study-dir>/mcp.json --strict-mcp-config --allowedTools "mcp__craft-anything__*" "Edit(<study-dir>/**)" --output-format text > <study-dir>/run.log 2>&1
```

- `--strict-mcp-config` means only this server is offered, whatever is in the user's MCP
  list. The user-scope `craft-anything` server can stay parked (`mcp-toggle off
  craft-anything`); MCP servers are off by default and this run does not need it on.
- `--allow-run` pre-approves every run-code tool on this server, so scope it to this one
  config file and this one prompt. Never put `--allow-run` on the user-scope server.
- The 02/12 run passed `Write(<study-dir>/**)`; Claude Code warned that file rules are
  matched as `Edit(...)` rules, so the line above uses `Edit`. The report was still written;
  check `run.log` for the same warning.
- Only the `--deep` run is proven. Clean room (`--clean-room`, the app default) reads only
  what a visitor sees and should be enough for page patterns, but it has not been run with
  this recipe; if you try it, say so in the notes.

**Done when:** `run.log` ends with the agent's summary, `reference-study.md` exists, and
every site either has a capture folder or is named as failed.

## 4. Read the output critically

From the 02/12 run (six sites): two did not serve the given address (one redirected to
another domain, one to a sale landing page with no full menu), each page was captured as it
first loaded (drop-downs, other tabs and closed FAQ answers were not read), and phone-width
screenshots stopped partway down for four sites. Record these gaps in the notes. Statistics
and testimonials on the sites are their own claims; mark them unchecked.

## 5. Turn it into pattern notes

- Keep: structure (section order and the job of each section), funnel steps, how pricing is
  framed, what the client portal is promised to do. Write each as a pattern in our words.
- Sort each pattern into adopt or avoid against the Nexus doctrine (wiki
  `nexus-doctrine.md`): 4.7 one unverifiable claim fails client copy, 4.12 advertise only
  what has shipped. Unsourced counters, first-name-only testimonials, mock dashboards with
  invented numbers and "coming soon" features go under avoid.
- Put the notes in the project's docs (for example `apps/web/docs/nexus-reference-study.md`
  in Unite-Group), with the capture date and the site list.

**Done when:** the notes file is in the project repo, every pattern is in our own words, and
the gaps from step 4 are listed.

## 6. What never leaves the study folder

The capture folders hold `screenshot-*.png`, `page.html` and `capture.json`, and the
`.cany` project holds evidence and a journal. These are working material only: never commit
them, never copy them into `public/` or any asset folder, and never use a captured image or
string in a design. Delete the study folder when the notes are written, and park the MCP
server again if you turned it on.

**Done when:** `git status` in the project shows only the notes file, and `mcp-toggle list`
shows `craft-anything` parked.
