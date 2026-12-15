# AI Studio development status

Updated December 15, 2026 (IST).

## Current phase

The desktop app can generate and play a standalone MP4 through the default video player. Editable Resolve export remains available. Windows Resolve Free timeline import is still unverified.

### December 15 sequence planning

- The single-video planner can join adjacent analysis windows from the same take, rank short runs of related shots and rearrange those runs. It budgets the full duration before fitting cuts to music, with minimum holds for the opening and closing shots.
- One 30-second CPU export had 15 shots and 720 frames at 24 fps. All 14 detected joins matched the planned frames. Twelve fell within one frame of a detected audio onset. Both streams decoded successfully. This checks timing, not the creative quality of the edit.
- Optional *blur sides* fills stable black side bars for matching landscape formats during MP4 delivery. Existing projects default to the original frame. Resolve timelines do not receive this effect.
- Nine new planner and project regression cases pass locally, including all six supported output frame rates. Review of the new cut on the Windows laptop is pending.

### December 15 montage update

- Replaced the three-frame-per-second boundary test with a bounded proxy scan up to 60 fps. Shot quality is sampled separately. Tests cover a flash, equal-brightness color changes, vertical footage inside a wider frame, a short insert, decoder batch boundaries and continuous music.
- On a 30-second synthetic reel with nine known edits, the earlier planner missed all nine. The new detector found all nine. A separate 30-second montage render had 720 frames at 24 fps. Its 14 detected joins matched the planned timeline and the soundtrack remained continuous.
- Subjective shot selection, soft transitions and dialogue continuity still need review. The editor does not infer story or dialogue meaning from the visuals.

### December 15 verification

- The desktop **Generate MP4** action planned ten shots from test media and rendered a 30-second vertical reel on CPU. FFprobe reported 900 H.264 frames at 1080 × 1920 and 30 seconds of AAC audio. FFmpeg decoded both streams without errors. The desktop test ran offscreen on Linux.
- The regression suite passed 22 tests locally and skipped two Windows launcher tests. It covers selecting Fit, cancelling the save dialog, protecting existing files, automatic CPU fallback, handing the MP4 to the system player and exporting the saved cuts again after changing the prompt.
- The Windows inspection reported an NVENC API mismatch. FFmpeg required 13.1 and the driver exposed 13.0. The desktop uses automatic encoder selection. CPU export remains available. Playback on that laptop is pending.
- The inspected XML had seven missing references after the media folder moved, including a missing soundtrack. Regenerate the XML from the current media folder and check paths before import. This finding does not explain the earlier bundled OTIOZ failure.

## December 3 development interval

- The immediate run began around 15:47 IST. The prior checkpoint recorded approximately 22 minutes of wall-clock time through 16:09 IST. The local checkout had unpublished edits last modified around 16:11 IST.
- This continuation first measured the workspace clock at 19:48:13 IST. The published branch was still at `7704d64`, and no active coding session was evident. The continuation took over the compatible-media commit and the MP4 draft.
- This continuation recorded a wall-clock interval of 19:48:13–20:00:29 IST (12 minutes 16 seconds) through verification of both CI jobs. The planning cutoff is 20:47 IST. There is no measured total for active coding across the intervening hours.

## December 3 implementation and verification

| Work | Status | Evidence |
| --- | --- | --- |
| Editable Resolve XML and FCPXML | Implemented and structurally verified. | Prior Apple XML v5 and FCPXML 1.10 DTD checks passed. The generated 30.000-second test reel resolves its picture and audio paths. A fresh OpenTimelineIO read found nine picture clips and two music channels, each track spanning 30 seconds. |
| Opt-in Resolve-compatible media | Implemented and automated. | FFV1/MKV and WebP fixtures produced 8-bit H.264 MP4 and PNG copies. Compatible sources stayed linked to their originals. A 25-to-30 fps regression verifies that the prepared copy uses the original conformed trim. Tests check continuous offsets, retained handles and unchanged source hashes. |
| Resolve media diagnostics | Implemented and automated. | `check-resolve --probe` reported H.264/yuv420p footage and a 48 kHz stereo WAV. A test corrupts an existing file and verifies that the probe reports it. |
| Creative presets and local captions | Implemented and automated. | Preset and pacing tests pass. SRT tests verify synchronized cues and missing-model handling. The prior checkpoint recorded an offline Faster-Whisper Tiny English run on synthetic speech. This continuation exercised real audio assembly and subtitle muxing with a transcription stub. The model host timed out during the attempted recheck. |
| Headless CPU MP4 | Implemented and verified with FFmpeg. | A full 1080 × 1920, 30 fps render produced 900 H.264 frames and 30.000 seconds of AAC audio. Full decode passed. Short renders passed at 24, 25, 30, 48, 50 and 60 fps. Short 2160p renders also passed in 16:9 and 4:5. An integration test checks each packet timestamp, decoded cut boundaries, soundtrack loop timing, camera-audio gaps, selectable subtitles, source preservation and cancellation. |
| Headless finishing | Implemented. | Decoded CPU tests verify fill, fit, the warm look and a dip to black without dropping frames. Additional look presets are selectable. HDR delivery uses Resolve's color-managed workflow. |
| Optional NVIDIA encoding | Implemented. Physical verification pending. | The real encoder probe in this environment selected CPU fallback. Tests cover missing-NVENC fallback and explicit NVENC failure. Actual accelerated encoding on the RTX 3050 requires the laptop. |
| Resolve Free import, sound and delivery | Paused after failed Windows import tests. | Final Cut Pro 7 XML and an independently generated OTIOZ diagnostic bundle both returned to an empty project in Resolve 20 on Windows. An earlier FCPXML attempt also produced no visible timeline. Resolve media playback and rendering remain unverified. |

Local Python 3.12 and FFmpeg 7.1.5 verification completed with 21 passes and two Windows-only skips. The full CLI render and decode also passed. A fresh wheel built from the source distribution contains the MP4 command and excludes the removed standalone editor modules. The installed wheel passed the Resolve media probe.

## Recent commits

- `1f30792` prepares Resolve-compatible copies with editable source references.
- `5f21aa5` keeps copied media aligned to the original conformed source trims. [Linux and Windows CI](https://github.com/naman-cell-eng/AI_VIDEO_STUDIO/actions/runs/47125738322) passed.
- `4a91715` adds optional MP4 delivery, shared soundtrack preparation and the Resolve media probe. [Linux and Windows CI](https://github.com/naman-cell-eng/AI_VIDEO_STUDIO/actions/runs/47127025143) passed.

## Resume Windows acceptance testing

The failed XML contained ten cuts spanning 900 frames at 30 fps. The diagnostic OTIOZ bundled the same cuts and test media. The separate 30-second MP4 preview fully decoded outside Resolve. The cause of the timeline import failure is still open.

1. Drag the preview MP4 into the Media Pool of a blank Resolve project. Record whether it appears and plays.
2. Reproduce one failed timeline import. Note whether the Load XML or Load OTIO dialog appears, then choose **Help → Create Diagnostics Log on Desktop** and inspect the log for that attempt.
3. After isolating the failure, verify the built-in Resolve fixture. From the updated repository with FFmpeg installed, choose a fresh test folder name and run these commands in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m ai_studio resolve-demo ".\ResolveTest"
.\.venv\Scripts\python.exe -m ai_studio check-resolve ".\ResolveTest\Resolve import test.xml" --probe
```

Open an empty Resolve Free project and choose **File → Import → Timeline**. Select `Resolve import test.xml` and keep the fixture folder in place. Confirm **1080 × 1920 at 30 fps**, a **30-second timeline**, all nine picture clips online and a separate stereo soundtrack. Play the opening, middle and ending, then render and play the result from **Deliver**. Repeat with an actual reel and **Prepare compatible media for Resolve** if its sources need conversion. If import fails, record the Resolve version, any import message, whether entries appear in the Media Pool and the `--probe` output.

For the separate GPU check, export a saved SDR plan to a fresh filename with `export-mp4 PLAN.studio.json RTX-review.mp4 --encoder nvenc`. Confirm the command reports `h264_nvenc` and play the file through.
