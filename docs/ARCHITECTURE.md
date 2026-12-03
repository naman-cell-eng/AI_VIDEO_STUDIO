# Architecture

```mermaid
flowchart TD
    A["Media library"] --> B["FFprobe validation"]
    B --> C["Proxy frames and music samples"]
    C --> D["Shot ranking and creative brief"]
    D --> E["Editable project timeline"]
    B --> F["Source file decoding"]
    F --> G["Per-shot effects and audio"]
    E --> G
    G --> H["Preview or MP4 export"]
```

## Module map

| Module | Responsibility |
| --- | --- |
| ai_studio/media.py | Media probing, thumbnails, FFmpeg jobs, cancellation, diagnostic logging, and NVENC capability testing |
| ai_studio/analysis.py | Small sampled frames, scene boundaries, motion, quality, duplicate detection, and focus estimates |
| ai_studio/audio.py | Bounded PCM decoding, batched spectral flux, music onset detection, and loop-aware beat positions |
| ai_studio/director.py | Offline prompt interpretation, preset strategy, scoring, shot selection, and beat-aware pacing |
| ai_studio/project.py | Versioned project data, source validation, frame-based overlaps, and atomic project saves |
| ai_studio/effects.py | Source trims, rate changes, source audio timing, reframing, grades, titles, and LUTs |
| ai_studio/render.py | Bounded working sections, hardware fallback, final audio mix, subtitle mux, and publish-on-success |
| ai_studio/models.py | Explicit local CLIP and Faster-Whisper adapters on CPU |
| ai_studio/desktop.py | Qt media library, source and edited monitors, project actions, work progress, and settings |
| ai_studio/timeline_widget.py | Interactive ruler, shot selection, seeking, and drag reordering |
| ai_studio/cli.py | Scriptable generation, rendering, and diagnostics |

## Execution choices

- Visual analysis uses frames with a long edge near 256 px sampled at 3 fps. Long videos sample up to ten 28-second windows. The app reports window sampling in its analysis notes. FFmpeg provides decode and timing, with OpenCV for image analysis.
- The renderer quantizes placements to output frames and renders one shot body or two-shot overlap at a time. A speed-ramped source is decoded via separate seeked phases. Working MOV sections hold final-quality H.264 video and uncompressed PCM. The final MP4 remuxes that video and encodes a single audio mix, so the video goes through one delivery encode.
- Preview runs at up to a 480 px short edge. Final export decodes originals. GPU use is limited to NVENC delivery encoding when available. Effects and optional models use the CPU to stay within a small GPU budget. Long renders need temporary disk space alongside the selected destination.
- A failed or cancelled render keeps the editable project. Completed exports publish only after assembly succeeds. Files already at the selected destination are protected from replacement. Original media remains read-only.
- PySide6 provides desktop widgets and playback. The CLI uses the same Python engine and can run with just the core dependencies.
- Compose integrations through file inputs and the versioned project format. A future AI Image Generator integration can pass generated image paths to ingestion. Prompt Studio can pass an editing prompt or a structured brief through a future public adapter.

## Project format

Schema **1** stores references to absolute source paths, source stream metadata, planning settings, export settings, and an ordered list of shot decisions. Each shot stores its source in-point and output duration in seconds, playback speed, grade, reframing coordinates, zoom, stabilization, and its incoming transition. The export frame rate determines the effective durations and overlap limits. The schema does not embed media, models, or previews.
