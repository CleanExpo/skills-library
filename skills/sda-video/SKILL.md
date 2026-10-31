---
name: sda-video
description: The SDA short-form video production chain, choreographed and timed as one run. Margot presents (HeyGen avatar driven by her own ElevenLabs voice), Blender renders the 3D inserts, Claude edits, the transitions skills join the beats, Artlist supplies music and sound effects, and the SDA evidence gate decides release. Use for any Margot or brand short-form video, the daily 10-video batch, or when asked to "use the SDA skill".
---

# SDA video: one choreographed run

Founder rule, 31/10/2026: "SDA Skill uses blender for 3d rendering, claude for additional video
editing, you also have transitions skills, and artlist for background sounds and music all
choreographed and timed as a Skill." This file is that skill. Do not swap a stage for something else.

## The chain (in this order, every video)

| Step | Stage | Tool | Output |
|---|---|---|---|
| 1 | Script and timing sheet | Claude (nexus-copywriter rules) | `timing.json` |
| 2 | Margot's voice | ElevenLabs voice "Margot - Bright, friendly and upbeat", ID `tAtHhBlA3E0eKZJKNSKE` (pinned in Synthex `packages/brand-config/src/brands/*.ts` and `tests/unit/brand-config/product-voice.test.ts`); call it through the ElevenLabs connector, no key file needed | `voice.mp3` with word timestamps |
| 3 | Margot on camera | HeyGen avatar, audio-driven from step 2 (skill `heygen-director`) | `margot.mp4` |
| 4 | 3D inserts | Blender, headless: `scripts/blender_title.py` | `insert-N.mp4` |
| 5 | Edit | Claude through skills `video-use` and `video-editor` | rough cut |
| 6 | Transitions | skill `remotion-motion-language` (Remotion) or HyperFrames | joined cut |
| 7 | Music and sound effects | skill `artlist-mcp` (licensed bed plus SFX on real on-screen actions) | `music.wav`, `sfx/` |
| 8 | Mix | skill `video-sound-designer`: voice on top, music low, about -16 LUFS | final `.mp4` 1080x1920 |
| 9 | Gate | SDA evidence gate (below) | PASS or HOLD |

Never use a voice other than Margot's ElevenLabs voice. A clip made with any other voice is held,
not shipped.

## Timing sheet (the choreography)

Write `timing.json` before anything renders. Every stage reads it, so cuts, inserts, transitions
and sound hits land on the same frame.

```json
{"fps": 30, "length_s": 30, "beats": [
  {"t": 0.0, "dur": 2.0, "kind": "hook", "source": "margot", "line": "..."},
  {"t": 2.0, "dur": 3.0, "kind": "insert", "source": "blender", "text": "One card. | Every link."},
  {"t": 5.0, "dur": 0.4, "kind": "transition", "style": "push"},
  {"t": 5.0, "dur": 0.1, "kind": "sfx", "cue": "whoosh"}
]}
```

Rules: hold shots 3 to 5 seconds (no rapid cuts); full-frame type 1 second max unless it is a 3D
insert; the logo is the approved file composited in the edit, never generated; voice timestamps
from step 2 set the beat times, not the other way round.

## Blender insert (step 4)

```bash
~/Applications/Blender.app/Contents/MacOS/Blender -b --python \
  ~/.claude/skills/sda-video/scripts/blender_title.py -- \
  --text "One card. | Every link." --hex 0F2742 --accent F26B1D --seconds 3 --out insert-1.mp4
```

Blender 4.5 LTS lives at `~/Applications/Blender.app` on the MacBook (not `/Applications`). The
Mini has no Blender. `|` splits lines. Text is fitted to 80% of frame width. Use each brand's own
colours. Look at a frame of every insert before it goes into the cut.

## Gate (step 9)

```bash
python3 ~/.claude/skills/visual-qa/scripts/sda_evidence_gate.py <dir>/SDA_EVIDENCE_MANIFEST.json --release
```

Release mode needs the independent and human reviews recorded in the manifest. HOLD means not
done. Phill approves every video before it posts; nothing posts without him.

## Learning loop

Every correction Phill makes to a video goes into the video job's notes and becomes a change to
this file, the timing defaults or the brand brief, the same day. If he repeats a complaint, the
rule here is wrong: fix it here.
