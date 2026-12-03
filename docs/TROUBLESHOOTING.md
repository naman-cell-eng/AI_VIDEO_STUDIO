# Troubleshooting

| Symptom | What to check |
| --- | --- |
| Setup cannot find Python | Use 64-bit Python 3.11 or 3.12. Check `py -3.11 --version` from PowerShell if using the Python Launcher. |
| FFmpeg or FFprobe missing | Install a full FFmpeg build, add its `bin` folder to user PATH, and open a fresh terminal. Windows users can install `Gyan.FFmpeg` via WinGet. |
| Encoder or filter missing | Run `python -m ai_studio doctor` from the project environment. It verifies required encoders and effects. |
| NVIDIA encoding unavailable | AI Studio tests an actual H.264 encode. Confirm a current NVIDIA driver and an FFmpeg build with `h264_nvenc`. CPU remains available under **Export → Encoder**. |
| Video imports but original playback fails | FFmpeg and the Qt player have different codec support. Try an edited preview or convert the source to H.264/AAC in an MP4 container. |
| A source was skipped | Read the notes in **Direction**. Verify the file opens in a video player and has a valid duration. Restore missing files at their original paths. |
| The edit is shorter than requested | Add more usable footage or choose a shorter duration. Edit shot lengths and add shots manually when you want a specific cut. |
| A transition feels too short | Incoming overlaps are limited to one-third of either neighboring shot. Lengthen those shots or select a different cut. |
| The edited preview is stale | Click **Render preview** after changing the timeline, grading, framing, or mix. |
| Export says the destination exists | Choose a new MP4 filename. AI Studio protects existing outputs and source files. |
| Export is slow or runs out of disk | Try 1080p or 720p first, lower the frame rate, and export to a drive with room for working sections. |
| Local model fails to load | Install the relevant optional dependency, select the complete checkpoint directory, and verify its model format. Clear the setting to continue with the regular editing pipeline. |
| Subtitle track unavailable | Enable the local subtitle model and export with a source that contains speech. If available, select the subtitle track in your player. Previews omit subtitles. |

For CLI diagnostics, run `python -m ai_studio --verbose doctor`. To launch the desktop from a console on Windows, use `.venv\Scripts\python.exe -m ai_studio desktop`. The desktop keeps a rotating `studio.log` and a recovery draft in Qt’s local application-data directory. Use **Project → Recover draft** to reopen the latest unsaved edit.
