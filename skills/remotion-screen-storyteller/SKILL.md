---
name: remotion-screen-storyteller
description: Writes the on-screen script for a video — scene-by-scene voiceover, on-screen text, b-roll callouts, and CTA. Use when the brief is a goal or topic but lacks scene structure. Produces a Storyboard JSON consumed by remotion-composition-builder and remotion-render-pipeline (for ElevenLabs voiceover synthesis).
automation: automatic
intents: storyboard, script, scene-breakdown, video-script, narration-script
---

# remotion-screen-storyteller

The words and the cuts. Not the design (designer), not the build (composition-builder).

## Triggers

- Brief describes a goal/topic without scenes ("60s explainer for RA's NIR feature").
- User asks to rewrite voiceover or punch up a scene.

## Inputs

- `brand` — for voice constraints (tone, forbidden words, cadence)
- `topic` — what the video is about
- `durationSec` — total runtime
- `channel` — LinkedIn / YouTube / Instagram / training (sets pacing)
- Channel spec from `remotion-marketing-strategist` if available

## Method

1. **Three-act default**: hook (~13% of duration) / body (~74%) / CTA (~13%). For 60s → 8/44/8s.
2. **Hook line** — single declarative sentence stating the problem or the surprising fact. Reads in ≤3.5 seconds out loud.
3. **Body** — 2-4 micro-scenes, each ≤15s, each ending with a complete thought. Avoid lists with more than 3 items.
4. **CTA** — brand name + tagline + action verb. Reads in ≤4 seconds.
5. **Voice constraints** — every line passes `BrandConfig.voice.forbiddenWords` filter (no `we / our / I / us / my` per Pi-CEO conventions; brand-specific bans like CCW's "cheapest").
6. **Cadence** — short cadence brands (RA, CCW) prefer ≤12-word sentences; medium (DR, NRPG, CARSI) up to 18.

## Timing check for `/remotion-video`

As Script Producer, write marketing narration for one Synthex ElevenLabs voice at a calm 145-160 WPM. Prefer five scenes for 60 seconds. Split the 44-second body into problem, mechanism and proof.

Before rendering, budget 2.6 words/sec per scene. Shorten the copy or extend the scene within the total runtime and scene limits. Check the actual narration ends before every cut. Reject a second voice, multiple calls to action or a script that exceeds its budget.

## Output

Every scene requires `sceneId`, `sceneType`, `durationSec`, `voiceover` and `onScreenText`.

```jsonc
{
  "storyboard": [
    { "sceneId": "s1", "sceneType": "hook", "durationSec": 8, "voiceover": "How many bookings slip through the cracks?", "onScreenText": "Missed bookings?", "broll": null },
    { "sceneId": "s2", "sceneType": "problem", "durationSec": 14, "voiceover": "The cafe phone rings during the lunch rush. Nobody can put down a tray to take a booking.", "onScreenText": "The lunch rush", "broll": "cafe/counter.mp4" },
    { "sceneId": "s3", "sceneType": "mechanism", "durationSec": 15, "voiceover": "Guests choose a free table online. The booking appears on the same seating plan the staff use at the door.", "onScreenText": "One seating plan" },
    { "sceneId": "s4", "sceneType": "proof", "durationSec": 15, "voiceover": "Watch table four change from available to reserved as the guest confirms. The host can see the arrival time straight away.", "onScreenText": "Table four reserved" },
    { "sceneId": "s5", "sceneType": "cta", "durationSec": 8, "voiceover": "Table Clock. Lunch made simple. Book a demo.", "onScreenText": "Book a demo" }
  ]
}
```

Keep `onScreenText` readable and shorter than the narration. Break lines for rhythm and avoid pasting transcripts.

## Boundaries

- Never write more on-screen text than fits the screen (rough rule: ≤14 words at 72pt).
- Never include emojis in voiceover (TTS pronunciation is unreliable).
- Never assume a music bed exists — write so the video stands silent.

## Hands off to

`remotion-composition-builder` (uses the storyboard) and `remotion-render-pipeline` (synthesises voiceover via ElevenLabs).

Merged from remotion-script (15/12/2026) — single-voice timing, scene types, five-scene structure and pre-render checks.
