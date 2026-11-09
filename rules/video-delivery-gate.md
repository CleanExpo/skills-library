# Video Delivery Gate — Always-On Rule

> **Authority**: Always loaded. Founder directive, 09/11/2026 (Phill): verify the
> entire video or presentation is 100% ready, with every part of the full effect
> in place, before it is sent to a paying client. Companion to
> Synthex `verification-gate.md` and `fabel-evidence-standard.md`.
>
> **Scope**: every project, on every machine (Phill, 09/11/2026). The check lives in
> the Synthex repository, so run it from a Synthex checkout, whichever project made
> the video. If you cannot run it, the video is not ready.

## Why

On 09/11/2026 Toby (CCW) replied to week 1: "Is there supposed to be any sound?"
Every file had a levelled sound track, and every check passed, because the checks
asked "is there a track?" and not "will the client hear it?". Six of the ten
files carried 96 kHz sound, which Windows plays as silence (Microsoft: "Sampling
rates above 48 kHz are not supported",
learn.microsoft.com/en-us/windows/win32/medfound/aac-decoder). The video gate
checked size and duration only. This is the recurring "no sound" fault.

## The rule

No video goes to a client (email, Drive, portal, board, upload or link) until
the **exact file being sent** passes:

```bash
npx tsx scripts/check-video-delivery.ts --files <id-to-path.json> --ccw-scripts   # CCW
npx tsx scripts/check-video-delivery.ts --files <id-to-path.json> --expect <id-to-script.json>
```

It exits 0 only when every file is READY. It checks, on the delivered file:

- mp4, faststart, one h264 yuv420p picture at the expected frame size, under the size cap
- one AAC-LC stereo sound track at 44.1 or 48 kHz, running the full length of the picture
- loudness on target (-16 LUFS), peaks under -0.5 dB, no silent stretch over 3 s, not silent
- the spoken words match the script (whisper.cpp transcript, 90% or better)

A check that cannot run (no script, no speech model, unmeasurable loudness) is a
failure, never a pass. The code lives in one place,
`lib/video/delivery-readiness.ts`; call it, never copy it.
`scripts/render-ccw-shortform.ts` refuses a delivery copy that fails it, and
`scripts/load-ccw-studio-drafts.ts` refuses to put one on the client board.

## Before you send

1. Run the check on the files you will send. Paste the READY lines (with sha256)
   into the handoff or the send request.
2. Upload those exact files; the sha256 must match.
3. Watch and listen to at least one delivered file end to end where the client
   will see it (Drive preview, board), and say which one you checked.
4. Sending itself still needs Phill's approval of the batch.

"Ready", "sent" or "delivered" without the READY output is a defect.
