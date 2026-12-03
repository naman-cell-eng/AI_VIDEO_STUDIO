# Troubleshooting

| Symptom | What to try |
| --- | --- |
| Setup cannot find Python | Install 64-bit Python 3.11 or 3.12 and reopen the terminal. |
| Setup or launch fails | Open the clone containing its own `.venv`. Run `.\Setup-Windows.cmd`, then `.\Start-AI-Studio.cmd`. |
| FFmpeg or FFprobe is missing | Run setup to install FFmpeg. For a manual install, put its `bin` folder on PATH and open a new shell. |
| The editor says there is too little footage | Add distinct shots or request a shorter reel. Long recordings use sampled windows. Highly repetitive footage can be omitted. |
| An FCPXML file or WAV with the same name exists | Save the timeline under a new name. An export reserves both filenames when it includes music. |
| Import returns to the same screen | In AI Studio export as **Resolve XML** (`.xml`) and import it through **File → Import → Timeline**. Check the Media Pool for a new timeline. Use **Help → Generate Resolve test files** to try a synthetic reel and **Help → Check Resolve XML** to check media paths. |
| Resolve shows Media Offline | Check that originals and the generated WAV are where they were saved. Relink the files or regenerate the XML. For SDR codec problems, regenerate with **Prepare compatible media for Resolve** enabled. Keep its media folder beside the XML. |
| Wrong orientation or resolution | Use a new Resolve project with the matching frame rate and timeline size. Use Resolve's scaling controls for horizontal sources in a vertical frame. |
| An old plan has speed ramps or retiming | Use **Generate Resolve timeline** to regenerate its cuts from the original media. |
| Local vision model fails to load | Confirm the model folder and install the vision extra. Clear the field to use regular scene analysis. |

Run `.\.venv\Scripts\python.exe -m ai_studio doctor` to check the local media tools. The desktop keeps a rotating `studio.log` and recovery draft in Qt's application-data folder. See the [Resolve validation guide](RESOLVE.md) for the playback checks.
