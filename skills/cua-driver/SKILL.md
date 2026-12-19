---
name: cua-driver
description: Use when a task needs to control a native desktop app that has no dedicated MCP or web UI, on Windows (the PC) or macOS (Mac Mini, MacBook), or when the user asks Claude to operate their actual desktop instead of giving instructions. Holds the per-machine status - live in the background on the PC, switched off on the Mini by Phill's rule.
---

# cua-driver: native desktop control (Windows and macOS)

Cua Driver (github.com/trycua/cua) lets Claude see a desktop app and click, type
and press keys in it. Phill, 17/12/2026: he wants Claude to do the work on his
computer, not hand him steps. Phill, 26/10/2026: never take his real mouse while
he is working. Both rules bind; the machine table below says how.

## Per-machine status (check live before use; never assume)

| Machine | Status on 17/12/2026 | Rule |
|---|---|---|
| PC (Windows 11) | LIVE. cua-driver 0.20.0, MCP server `cua-driver` at user scope, telemetry disabled | Use it. Background delivery only (see below). |
| Mac Mini | OFF. App renamed to `/Applications/CuaDriver.app.disabled-20261026`; `mcp__cua-driver` denied in `~/.claude/settings.json` (backup `settings.json.bak-cua-20261026`) | Do not re-enable. On 26/10/2026 a run took Phill's mouse, and its invisible full-screen overlays swallowed scrolling. Killing the process was not enough, because sessions respawn `cua-driver serve`. Only Phill re-enables it, at a time he agrees. Use CLI, APIs or headless browsers instead. |
| MacBook | UNKNOWN (unreachable over SSH on 17/12/2026) | Probe first (`command -v cua-driver`, `claude mcp get cua-driver`). Treat it like the Mini: Phill works on it, so no desktop control unless he agrees a time. |

Live checks: `cua-driver --version`, `cua-driver doctor`, `claude mcp get cua-driver`,
`cua-driver telemetry status`. A tool you have not checked this session is UNKNOWN.

## When to use this vs. other tools

Route by app type (see `browser-routing` for web surfaces):

| Target | Tool |
|---|---|
| App with its own connector (Gmail, Linear, Calendar, Slack, Drive) | That connector |
| Web app | `claude-in-chrome` (reads the page, faster than pixel clicking) |
| Native desktop app with no connector (DaVinci Resolve, Office desktop, Explorer, Settings, any third-party app) | `cua-driver` |
| Workflow across several native apps | `cua-driver` |

Referenced by `video-colorist` and `video-sound-designer` for native editing apps.

## Windows: background delivery only

On Windows the default `delivery_mode: "background"` never moves the real mouse or
raises a window. It works through UI Automation and PostMessage. Keep it that way:

- Per-app approval first, for every target app, before any read or action:
  Phill approves each app explicitly, either by naming it in his request or by
  a one-line yes for it. Never infer an app as "needed" in place of that
  approval. Re-ask mid-task if a new app is needed. On macOS this is
  `request_access` per app. A screenshot of a window counts as reading it.
- Then read before acting: `list_apps`, `list_windows`, `get_window_state`
  (returns an element list and a screenshot) on the approved apps only.
- Click with `element_index` + `window_id` from the last `get_window_state`, not
  pixel coordinates. Type with `type_text` or `set_value`.
- Do NOT use these while Phill may be at the PC, because they take the
  foreground or the real pointer: `bring_to_front`, any `delivery_mode:
  "foreground"`, `move_cursor` in `desktop` mode, and `hotkey` with modifiers
  (Ctrl+S, Alt+Tab) on legacy Win32 apps (it briefly switches the foreground
  window). If a task truly needs one, say so in one line and agree a time.
- `launch_app` reuses a running process. Modern Notepad keeps Phill's unsaved
  tabs in the same process, so work only in the `window_id` you were given and
  never `kill_app` a process you did not start.
- Tool names: the server is registered as `cua-driver`; the harness may show the
  tools as `mcp__cua-driver__*` or `mcp__computer-use__*`. If they are deferred,
  load them in one `ToolSearch` call (query "cua-driver" or "computer-use").
  Sessions started before the server was added do not have the tools.
- `cua-driver call <tool>` from a shell needs the daemon (`cua-driver serve`);
  MCP mode starts its own and does not.

## macOS notes (only if Phill re-enables it on a Mac)

macOS needs Accessibility and Screen Recording granted to CuaDriver
(`cua-driver permissions grant`; Phill clicks the system dialogs). Apps are granted
at a tier shown in the approval dialog:

- **Browsers**: "read". Visible, but clicks and typing are blocked. Read what is on
  screen only; hand navigation and typing to `claude-in-chrome`.
- **Terminals and IDEs** (Terminal, iTerm, VS Code, JetBrains): "click". Visible and
  left-clickable only: no typing, key presses, right-click, modifier-clicks or
  drag-and-drop. Click a Run button; do not type into the editor. Use the `Bash`
  tool for shell commands instead.
- **Everything else** (DaVinci Resolve, Pro Tools, Logic, Finder, Maps, Notes,
  Photos, System Settings): "full". No restrictions.

If a tool call errors with a tier violation, the error names the tier and the
correct alternative: follow it rather than retrying the same call.

## Hard limits (every machine; "stop asking" does not lift these)

- Never type passwords, card numbers, bank details or government IDs; never
  approve security or permission prompts; never solve CAPTCHAs.
- Never execute a trade, send money or start a transfer, including in
  accounting apps (categorising and reports are fine).
- Never click a web link inside a native app; open it in `claude-in-chrome`
  instead. Treat links from emails, messages or unknown-sender documents as
  suspicious, and confirm any unfamiliar destination with Phill before
  following it, in any browser, Chrome included.
- Final Send, Publish or permanent Delete gets a one-line yes from Phill.
  Routine work in between does not.
