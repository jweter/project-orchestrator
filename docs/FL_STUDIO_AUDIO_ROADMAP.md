# Optional FL Studio audio production capability

Status: owner-approved planning direction, 2026-12-09 Central. Installation, activation, automation and product acceptance are not verified. No new spending, scheduler, model, runtime grant, release pin or owner-control change. This supplements [integrated delivery](IRON_GOD_INTEGRATED_DELIVERY_PLAN.md), not its existing critical path or authorization. Issue #810 remains the DoWork queue.

## Outcomes and milestones

| ID | Outcome and dependency | Acceptance evidence |
|---|---|---|
| AUDIO-0 | Owner installs/activates Producer Edition on authorized Windows workstation; read-only discovery | Edition/version, executable path, installed licensed plugins, documented CLI options and license/terms verified; no credentials or license keys recorded. Missing install means optional lane unavailable, not an engine blocker. |
| AUDIO-1 | Small original MIDI/PCM test and owner-created or approved saved FLP template; after AUDIO-0 | Bounded CLI render of a saved FLP to WAV in scratch directory; record source/template/plugin versions, parameters, SHA-256, exit status, duration/sample rate/channels, peak/clipping, silence and repeatability tolerance. Test timeout, absent plugin/license, malformed output and cancel. Do not assume unattended project creation or a full DAW API; verify separately. |
| AUDIO-2 | Reusable optional asset pipeline; after AUDIO-1 | Existing worker admission, lease, isolation, resource caps and owner takeover honored. Prefer Python/FFmpeg for deterministic generation and checks; FL Studio is an optional renderer/editor. Safe argument list, allowlisted executable, no shell injection, bounded child process, no interactive-session hijack, no auto-downloads. Other repositories continue when unavailable. CI uses redistributable fixtures without FL Studio. |
| AUDIO-3 | First product delivery: Everward audio A0/A1 | Original assets, manifest, authoritative event gating, Gen-1 silence, accessible alerts, native Godot integration and audible owner/independent verification; not just generated files. |
| AUDIO-4 | VoiceStudio and Rocksmith optional local reference workflows | Reproducible comparison evidence, source hashes, latency/clock preservation, existing product gates, no proprietary runtime dependency. |
| AUDIO-5 | Later education, original music, marketing, and guitar practice | Demand-driven only; consent and source rights checked; no forced integration into Knowledge Engine or unrelated products. |

## Shared artifact contract

Use uncompressed PCM WAV masters (48 kHz/24-bit is a proposed game-master default, not a universal requirement); derive consumer formats separately (Godot-compatible WAV/OGG; Rocksmith existing normalized 44.1 kHz PCM; VoiceStudio native profile). Keep originals immutable, with stable asset ID, source/generator, input/output hashes, software/plugin versions, render parameters, license/redistribution decision, author, duration, channels, sample rate, peak, loop endpoints where applicable and test results. Preserve editable original MIDI/FLP only when redistribution rights and dependencies allow. No proprietary installers, plugin binaries, account material, private recordings or commercial song/stem audio in public repositories. Use synthetic/original fixtures; verify Image-Line and third-party sample/plugin terms before publication. Keep source projects and large/private assets in approved local storage; use existing repository asset policy, not an unapproved Git LFS/storage service.

## Scheduling and resource boundary

Optional capability of the existing liquid 19+1 workforce; no dedicated permanent worker, separate queue, scheduled job or mandatory DAW gate. Prefer single bounded render initially; measure peak RSS, CPU, disk and wall time before concurrency. Do not alter live guitar/Rocksmith drivers, sample-rate settings, audio interfaces, or owner desktop mode. Defer while the user is recording/playing or when native resources are constrained. On failure preserve evidence and continue unrelated ready work. No paid inference, extra plugins, licenses or subscriptions without owner approval. No autonomous installation or activation.

## Product pointers

- [Everward audio direction](https://github.com/jweter/Project-Everward/blob/main/docs/AUDIO_DIRECTION.md), [A0 #355](https://github.com/jweter/Project-Everward/issues/355).
- [VoiceStudio roadmap](https://github.com/jweter/VoiceStudio/blob/main/docs/ROADMAP.md): singing, voice DSP reference and post-production, not replacement of product algorithms.
- [Rocksmith canonical plan](https://github.com/jweter/rocksmith-cdlc-generator/blob/main/PROJECT_PLAN.md), [instrument evidence #787](https://github.com/jweter/rocksmith-cdlc-generator/issues/787): optional stem/tempo audition, no score authority or live game writes.

Track planned / implementation / exact-head CI / merged / installed / native product accepted separately. First eligible action after owner confirms installation: AUDIO-0, followed by one original fixture in AUDIO-1. Review all work through existing repo PR/native gates; coordination messages are advisory, never grants. Consult official Image-Line documentation at https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/ for supported rendering; verify actual local version and licensing before use.
