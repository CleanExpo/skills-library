---
name: restoreassist-chrome-youtube
description: Use Chrome browser to complete YouTube Studio channel rebrand for RestoreAssist (RA-238)
---

# RestoreAssist — YouTube Studio Chrome Automation

## Purpose
Automate YouTube Studio channel rebrand for RA-238 using Chrome browser MCP tools.

## Steps

### 1. Navigate to YouTube Studio
```
mcp__Claude_in_Chrome__navigate: https://studio.youtube.com
```
Verify logged in as the RestoreAssist account. If not logged in, stop and ask user to sign in first.

### 2. Go to Channel Customisation
Navigate to: Settings → Channel → Basic info

### 3. Update Channel Name
- Change name to: **Phill McGurk | RestoreAssist**
- Handle: `@RestoreAssistAU`

### 4. Update Channel Description
Add description about RestoreAssist — Australia's leading restoration inspection platform.

### 5. Upload Channel Art
If user provides new channel art files, upload via Chrome.

### 6. Verify Changes
Take screenshot of updated channel profile to confirm.

## Constraints
- Do NOT change any connected Google Ads accounts
- Do NOT delete any existing videos
- The channel handle change may require Google review (up to 14 days)
