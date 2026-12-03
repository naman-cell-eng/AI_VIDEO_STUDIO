# Architecture

```mermaid
flowchart TD
    A["Videos, images and music"] --> B["Media probe"]
    B --> C["Proxy frames and audio onsets"]
    D["Prompt and preset"] --> E["Creative director"]
    C --> E
    E --> F["Frame-based cut plan"]
    F --> G["Resolve XML and WAV"]
    G --> H["Resolve Free"]
    F --> I["Optional FFmpeg MP4"]
```

| Component | Function |
| --- | --- |
| `media.py` | FFprobe metadata, bounded FFmpeg subprocesses, cancellation, thumbnails and codec diagnostics |
| `analysis.py` | Downscaled frames, hard-cut detection, quality and motion scoring, faces and near-duplicate suppression |
| `audio.py` | Spectral-flux onset detection, loop-aware beat positions and synchronized audio preparation |
| `director.py` | Local prompt interpretation, preset pacing, shot selection, exact duration planning and beat snapping |
| `project.py` | Versioned local plan data, source validation, frame timing and atomic writes |
| `timeline.py` | Shared timeline-frame boundaries and source in-points |
| `resolve.py` and `resolve_legacy.py` | FCPXML 1.10 and Final Cut Pro 7 XML export |
| `resolve_media.py` | Optional H.264/PNG conversion with source-time mapping |
| `delivery.py` | Optional headless SDR H.264 delivery, audio mixing and selectable subtitles |
| `captions.py` | Offline CPU speech transcription and timeline-aligned SRT |
| `desktop.py` and `cli.py` | Media selection, planning inputs, background progress and export |
| `models.py` | Optional local CPU CLIP adapter for semantic labels |

AI Studio samples pictures at 3 fps near a 256-pixel long edge. Long recordings are sampled in up to ten 28-second windows. Media used for final footage stays at the original file paths. AI Studio encodes the soundtrack and can optionally prepare compatible picture media for Resolve. The planner produces a reusable cut plan with no dependency on the Resolve API, GUI or exporter.

Plan schema 1 remains readable. Older rendering and appearance options are ignored. Retimed older projects require regenerating the cuts to export to Resolve.
