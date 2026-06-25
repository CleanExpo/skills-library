---
name: faceless-video
description: Produce a faceless YouTube-style video (hand-drawn doodle / simple-illustration channels like Zen, Nick Invest) end-to-end from a single topic. Reverse-engineers a proven reference video's script format, writes a new script in that format, generates an ElevenLabs voiceover with timestamps, creates one styled Artist.io image per timestamp, and stitches everything with FFmpeg — fully automated, no human recording. Use when the user says "faceless video", "/faceless-video", "doodle video", "make a YouTube short/long-form in the Zen style", or wants an organic faceless-channel content piece. Composes with video-distribution-strategist (channel/launch) and video-director (when motion/edit polish is wanted instead of stills).
---

# Faceless Video Pipeline

Build a faceless-channel video as a deterministic 4-stage pipeline. Source teardown:
`~/2nd Brain/2nd Brain/Wiki/research-faceless-youtube-claude-code-pipeline-2026-06-26.md`.

## Hard rules (platform risk + quality)
1. **Voice = ElevenLabs Voice Artist** (Phill's paid plan), NOT a human recording. The source video used own-voice because it feared YouTube flagging AI voice — Phill overrides this. **Mitigation is mandatory:** mark the upload as "altered/synthetic content" in YouTube Studio's disclosure field so the channel stays policy-compliant. This is the trade for full automation.
2. **One style token, every image.** Lock a single style description up front; every generated image carries it verbatim so the channel stays visually consistent.
3. **Authority from real facts.** Scripts must cite real studies / dates / stats — that's what the format's credibility rests on. Research before writing.
4. **Stills + voiceover, not motion graphics.** This is the doodle-channel format. If the user wants animation/edit polish, hand off to `video-director` instead.

## Substrate — IMPORTANT distinction
The source video uses **Higgsfield** (connected as a Claude Code MCP). **We do NOT use Higgsfield.** Phill's image-generation platform is **Artist.io**, driven in-browser (no MCP/API wired as of 2026-06-26).
- **Image gen (primary): Artist.io** via the `browser-harness` skill — generate each image in the Artist.io web app, download to the working folder.
- **Image gen (fallback): `mcp__margot__image_generate`** (Nano Banana 2) — only for fully-automated test runs where in-browser Artist.io isn't practical. Never Higgsfield.
- **Voiceover: ElevenLabs** TTS via REST API. Key + default voice in `~/.hermes/.env` (`ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`) — resolve programmatically, never paste. No human recording.
- Transcript pull: `yt-dlp` (installed). Timestamps: ElevenLabs alignment output (primary) or `whisper-cli` on the generated audio (fallback). Stitch: `ffmpeg`. All local except Artist.io + ElevenLabs.

## Working folder
Create `~/faceless-video/<topic-slug>/` and keep every artifact there: `reference-format.md`, `script.md`, `voiceover.mp3`, `transcript.json`, `images/NN.png`, `final.mp4`.

## Stage 0 — Style token (once per channel, then reuse)
Ask the user for 3–5 reference screenshots of the target visual style. Prompt the analysis:
> "Analyse this image's visual style for an AI image generator. Give (1) a short positive style description I can paste as a prompt, (2) a list of negative prompts to prevent drift toward polished/realistic output. Focus on style only, not subject matter."
Save the result as `style-token.md` in the channel root (reused across all videos for that channel).

## Stage 1 — Script
1. Ask for the **topic** and a **proven reference video URL** in the target format.
2. Pull the reference transcript: `yt-dlp --write-auto-sub --skip-download --sub-format vtt -o '%(id)s' '<URL>'` (or `--write-sub`). Read the `.vtt`.
3. Decompose the reference into: **hook (the 4 micro-beats), intro, the 3-pillar body, transition sentences, total length.** Save as `reference-format.md`.
4. Write a NEW script on the user's topic in that exact format. Research real facts first. Output a CLEAN script (no scene directions) to `script.md`.
5. Confirm the script with the user before generating the voiceover.

## Stage 2 — Voiceover + timestamps (ElevenLabs, automated)
1. Generate the voiceover from `script.md` via the ElevenLabs **with-timestamps** endpoint (returns audio + character alignment in one call):
   `curl -s -X POST "https://api.elevenlabs.io/v1/text-to-speech/$ELEVENLABS_VOICE_ID/with-timestamps" -H "xi-api-key: $ELEVENLABS_API_KEY" -H "content-type: application/json" -d '{"text":"<script>","model_id":"eleven_multilingual_v2"}'` → save base64 audio to `voiceover.mp3` and the alignment to `transcript.json`.
2. Derive per-phrase/sentence timestamp segments from the alignment — each segment becomes one image beat. (Fallback if alignment is unusable: `whisper-cli -f voiceover.wav -ml 1 --output-json -of transcript` after `ffmpeg -i voiceover.mp3 voiceover.wav`.)
3. No human pause — Stage 2 runs unattended.

## Stage 3 — One image per timestamp (Artist.io)
For each timestamp segment: write a scene prompt for that line and **append the locked style token verbatim**. Generate in **Artist.io** via `browser-harness` (Phill's platform — not Higgsfield), download each result to `images/NN.png` numbered in timestamp order. Keep prompts about the scene's subject; the style token controls the look. Fallback only for unattended test runs: `mcp__margot__image_generate` (note: it saves as `<save_as>.jpg`, e.g. `faceless-01.png.jpg` — account for that when copying to `images/NN.jpg`).

## Stage 4 — Stitch
Build an FFmpeg concat that holds each image for `(next_start - this_start)` seconds and muxes the voiceover:
1. Generate a concat list with per-image durations from the timestamps.
2. `ffmpeg -f concat -safe 0 -i list.txt -i voiceover.wav -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest final.mp4`
3. Recommend 2K source images for real uploads (low-res only for test runs).

## Output
`final.mp4` + a reusable `style-token.md`. Report the path and the per-stage artifact locations. For publishing/channel strategy hand off to `video-distribution-strategist`.
