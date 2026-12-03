# Changelog

## Unreleased

- Added a self-contained 30-second Resolve test reel and XML/media path diagnostics to the desktop and CLI.
- Added Documentary, Emotional and Luxury presets with distinct shot ranking and pacing.
- Added optional local Faster-Whisper transcription and a synchronized SRT export for Resolve.
- Added optional compatible SDR source conversion with time-mapped trimming and protected originals.
- Added an opt-in headless SDR MP4 export from a saved Resolve cut plan, with synchronized audio, CPU encoding and optional NVIDIA encoding.

## 0.2.1

- Added Final Cut Pro 7 XML v5 as the default Resolve export. FCPXML 1.10 remains available.
- Preserved source in-points, timeline frame counts, mixed-rate file metadata, stills and separate linked stereo music channels in the alternate format.
- Validated both exports against Apple's schemas. Actual Resolve import on the target laptop remains an acceptance check.

## 0.2.0

- Reoriented AI Studio around DaVinci Resolve Free. Removed the standalone MP4 renderer, timeline editor and their dependencies.
- Added a local input-to-FCPXML workflow with editable cuts and a separate synced WAV soundtrack.
- Reused scene analysis, lightweight optional semantic labels and music onset detection. Added target-duration planning and a cinematic pacing arc.
- Added CLI and desktop export entry points, legacy cut import, Windows Resolve guidance and automated checks for the 30-second milestone.

## 0.1.0

- Added local media import, proxy-frame shot analysis, scene and duplicate detection, face-aware framing, and creative planning with twelve presets.
- Added music-synced edits, overlapping transitions, speed changes, still animation, stabilization, grading, `.cube` LUTs, opening titles, normalization, and ducking.
- Added a dark desktop editor with media thumbnails, original and edited playback, editable shot timeline, background rendering, project history, and draft recovery.
- Added H.264 MP4 deliverables with four aspect ratios, 720p through 2160p, adjustable frame rate and quality, and an NVENC capability check with CPU fallback.
- Added optional local CLIP labels and Faster-Whisper subtitle generation, Windows setup and launcher scripts, and automated engine and desktop tests.
