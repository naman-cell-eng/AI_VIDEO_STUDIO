# AI Studio

AI Studio analyzes videos, images and music on your computer and renders a playable MP4 from your prompt. You can also export an editable rough cut for **DaVinci Resolve Free**. Resolve is optional for MP4 export.

## Windows 11 quick start

1. Install [64-bit Python 3.11 or 3.12](https://www.python.org/downloads/).
2. Clone this repository or download and extract its ZIP. Run **Setup-Windows.cmd** to set up Python dependencies and install FFmpeg if needed.
3. Open **Start-AI-Studio.cmd**. Drag in videos or stills and choose a soundtrack.
4. Try *“30-second cinematic reel, vertical 9:16, beat-synced cuts.”* Under **MP4 framing**, choose **Fill** to crop the edges or **Fit** to keep the entire image.
5. Click **Generate MP4**, choose a new filename and wait for the export to finish. Click **Open last MP4** to play it in your default video player. The desktop app tests NVIDIA encoding and switches to CPU encoding if needed.

For a 30-second reel, start with at least 40 seconds of distinct, usable footage and a soundtrack with a clear beat. Save the edit with **Ctrl+S**. To render the same shots again without replanning, use **Project → Export current cuts as MP4**. Keep the sources available when reopening a saved project.

## Remix an already edited video

Import one finished video and try *“30-second cinematic montage, 16:9, keep original music, beat synced, natural, hard cuts.”* Choose **Fit** to keep the whole frame. Choose the aspect ratio that matches your source. A 30-second remix needs enough distinct material, so choose a shorter duration for a short clip.

AI Studio looks for hard cuts on small video frames at up to 60 fps. For a single edited video, Cinematic, Travel and the default Custom style can reorder short sequences while keeping their internal shot order. This needs at least eight usable takes, an edit of at least eight seconds and enough room for two distinct sequences. Otherwise the planner picks individual shots. Documentary retains its ordering preference.

The planner uses neighboring shots, color, exposure, motion and any available visual labels to estimate which moments belong together. It can keep a longer action intact and fit the whole cut to musical accents. It can still group unrelated shots or split a scene, especially across changes in lighting. Check the source times in the shot list.

For a 16:9 MP4 with portrait footage already embedded in a 16:9 video, add *“blur sides”* to the prompt and generate a new plan. When the sampled frames have consistent black side bars, the MP4 fills them with a dimmed, blurred copy. Omit the phrase to retain the original bars. This effect applies only to MP4 delivery.

**Keep original music** uses the entire audio mix from the start as one uninterrupted track, including any dialogue. You can also select the video and click **Use as music** with camera audio unchecked. Choose a separate song to replace the mix. For synchronized speech, keep the camera audio with its shots instead.

The planner uses visual scoring and timing. It can miss dissolves, confuse sudden motion with edits, or separate the setup and punchline of a joke. Black side bars are ignored for scoring and remain in the rendered picture. Videos longer than 280 seconds are sampled in ten windows.

## Optional editable timeline

Use **Project → Export current cuts to Resolve** to reuse the same shots, or **Generate Resolve timeline** to plan a new edit. Save a Resolve XML file and keep the generated `-resolve-music.wav` and source media at their original paths. In [DaVinci Resolve Free](https://www.blackmagicdesign.com/products/davinciresolve), choose **File → Import → Timeline** and select the XML. Windows timeline import remains under investigation. See the [Resolve testing notes](DEVELOPMENT_STATUS.md#resume-windows-acceptance-testing) if the project stays empty.

## What AI Studio automates

| Step | What it does |
| --- | --- |
| Footage analysis | Samples low-resolution frames to find scene cuts, motion peaks, sharp and well-exposed shots, frontal faces, and duplicates |
| Creative direction | Supports **Cinematic**, **Travel**, **Aesthetic**, **High Energy**, **Emotional**, **Luxury**, **Documentary** and **Custom**. The rule-based prompt handles duration, pacing, aspect ratio, beat alignment and timeline title. Optional local CLIP helps match subjects. |
| Sequencing | Ranks and trims source moments, varies pacing across the edit, and aligns eligible cuts with detected music onsets |
| Resolve handoff | Exports frame-aligned Resolve XML with the source clips, stills and a separate 48 kHz PCM soundtrack. FCPXML is also available. The soundtrack is trimmed or looped to fit. |

The default export is **30 seconds at 30 fps in 1080 × 1920**. MP4 supports preset looks and dips to black. Resolve timelines use straight cuts. Add titles, advanced grading and retiming in Resolve.

## Media that Resolve cannot decode

Enable **Prepare compatible media for Resolve** before exporting, or use `--prepare-media` in the CLI. AI Studio creates H.264 MP4 or PNG copies of selected sources that need conversion. It keeps already-compatible footage linked to its originals and retains short editing handles around the converted cuts. Keep the generated media folder beside the timeline. HDR sources stay linked to their originals for color management in Resolve.

## Optional local subtitles

Choose a local Faster-Whisper model folder for selectable MP4 subtitles or a synchronized `.srt` for Resolve. Keep camera audio enabled if the speech should be audible under your soundtrack. [Setup and model options](docs/THIRD_PARTY.md)

## Command line

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m ai_studio resolve ".\Footage" --music ".\Music\beat.wav" --output ".\Campus.xml" --project ".\Campus.studio.json" --prompt "30-second cinematic reel, vertical, beat synced"
```

`resolve` accepts individual media files or folders. Use `--preset Travel`, `--preset Aesthetic` or `--preset "High Energy"` to change the default direction. Use `export-resolve INPUT.studio.json OUTPUT.xml` to re-export a saved plan.

### Optional MP4 delivery

To render a review video locally from the same saved plan:

```powershell
.\.venv\Scripts\python.exe -m ai_studio export-mp4 ".\Campus.studio.json" ".\Campus-review.mp4" --encoder cpu
```

The command renders SDR H.264 with AAC audio when the plan contains a soundtrack or enabled camera audio. It uses the plan's dimensions, cut timing and soundtrack. Successful local transcription is added as a selectable MP4 subtitle track. Use `--look natural --transition cut` for an ungraded straight-cut file, or `--framing fit` to letterbox instead of center cropping. The `auto` look and transition use the saved preset and prompt. Use Resolve for HDR delivery and editable finishing.

The CLI defaults to CPU encoding. `--encoder auto` attempts an NVIDIA test encode and falls back to CPU if needed. `--encoder nvenc` requires a working NVIDIA encoder and reports a failure if it cannot use it. Analysis and local models use the CPU.

See the [Resolve import and validation guide](docs/RESOLVE.md), [roadmap](docs/ROADMAP.md), [architecture](docs/ARCHITECTURE.md), [troubleshooting](docs/TROUBLESHOOTING.md), and [optional model setup](docs/THIRD_PARTY.md).
