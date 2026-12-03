# Importing into DaVinci Resolve Free

## Timeline formats

| Capability | Resolve Free | Resolve Studio |
| --- | --- | --- |
| Open a timeline interchange file | The **File → Import → Timeline** workflow accepts Final Cut Pro 7 XML and FCPXML | Same workflow |
| External app scripting | Blackmagic lists the external scripting preference as Studio-only | Supports local or network external scripting when enabled |
| Finish and render | Use **Deliver**. Windows codec support depends on the file and OS-supported profiles. | Adds codec profiles, hardware acceleration and selected advanced features. |

AI Studio defaults to **Resolve XML** (`.xml`, Final Cut Pro 7 XML v5). **Final Cut Pro XML** (`.fcpxml`, FCPXML 1.10) remains available in the export dialog and through the output file extension. Both use the same cut plan and keep media references editable. No Resolve scripting or plug-ins are required.

Sources: [Blackmagic Resolve Reference Manual, external scripting section](https://documents.blackmagicdesign.com/UserManuals/DaVinciResolveReferenceManual.pdf?_v=1668153611000#page=106), [Blackmagic Editor's Guide, timeline import](https://documents.blackmagicdesign.com/UserManuals/DaVinci-Resolve-18-Editors-Guide.pdf#page=136), [Windows codec list](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_20_Supported_Codec_List.pdf#page=7), [Apple FCPXML schema and timing](https://developer.apple.com/documentation/professional-video-applications/document-type-definition?changes=_2_2).

## First Windows acceptance check

1. Collect around 40–60 seconds of distinct footage. Include several different shots, one JPG or PNG, and a track with a strong beat. For the first check, use SDR H.264 video with 8-bit 4:2:0 color.
2. In AI Studio select **Cinematic**. Use this prompt: *“30-second cinematic reel, 9:16, beat synced, title ‘Between Classes’.”* Generate and save a **Resolve XML** (`.xml`) file.
3. Open Resolve Free and create an empty project. Use **File → Import → Timeline** and choose the XML. Allow the project settings and source media to follow the XML if Resolve offers those options. If prompted to set them manually, use 1080 × 1920 at 30 fps.
4. On **Edit**, confirm the timeline runs for 30 seconds, all video and still clips are online, there are separate music and picture tracks, and cuts meet cleanly. A stereo soundtrack may appear as two linked audio channels. Listen to the opening, middle and ending to check beat alignment. Check a horizontal shot in the vertical frame and adjust its scaling in Resolve if needed.
5. On **Deliver**, choose the timeline output format, add the job to the queue, and render. Play the result through once.

If a source shows **Media Offline**, relink it in Resolve or regenerate the XML after returning the file to its original location. A clip that plays in AI Studio can still use a codec profile that Resolve Free cannot decode. For an initial conform, use an SDR H.264 8-bit MP4 or DNxHR MOV that you have verified in Resolve. Keep originals separately when converting or creating proxies. HDR and complex camera timecode need representative manual checks.

If Resolve returns to an unchanged screen after selecting an FCPXML file, re-export as **Resolve XML** and import that new file. For a saved AI Studio plan, use **Project → Export current cuts to Resolve**. Otherwise, generate the timeline again with the same files and prompt. The `-resolve-music.wav` companion belongs to the `.xml` export.

## If the import does nothing

1. From AI Studio choose **Help → Generate Resolve test files**. Select an existing folder to hold the new **AI Studio Resolve Test** folder. The test reel uses synthetic H.264 8-bit footage and PCM audio.
2. Import **Resolve import test.xml** into an empty Resolve project using **File → Import → Timeline**. If it imports, test the original reel separately. If both fail, note the Resolve version and what the Media Pool shows.
3. Choose **Help → Check Resolve XML** for your reel to check layout and file references where they are stored. A file check does not start Resolve. It reports missing media and malformed XML.

Both actions are also available from PowerShell:

```powershell
.\.venv\Scripts\python.exe -m ai_studio resolve-demo ".\ResolveTest"
.\.venv\Scripts\python.exe -m ai_studio check-resolve ".\ResolveTest\Resolve import test.xml" --probe
```

Generate the test on the computer where you will import it. Keep the folder in place during the check because the XML uses local absolute media paths. Add `--probe` when collecting troubleshooting details. It lists the referenced video codecs, pixel formats, dimensions and frame rates, and reports audio rate, channel count and duration. It also surfaces files that exist but FFprobe cannot read.

The compatible-media option selects SDR sources that fall outside the conservative 8-bit H.264 MP4 or JPEG/PNG set. It creates separate copies at the timeline frame rate for video and bounds the long edge at 1920 pixels. It retains approximately one second of available media at either end of the selected range. Original absolute references are retained in the editable AI Studio plan.

## What transfers

- Timeline dimensions, frame rate, duration, source file references, in-points and straight cuts.
- Original source video and supported stills. The soundtrack becomes one connected WAV clip. Audio is trimmed or looped, peak-limited and lightly faded at both ends before handoff.
- Camera audio is disabled on picture clips when music is selected by default. Enable **Keep camera audio under the soundtrack** to request both. Verify the audio tracks and levels after importing.
- Optional plan files save the source list, prompt and cuts. Legacy straight-speed plans can be exported. Existing overlapping transitions become cuts at their midpoints, keeping the overall duration. Speed ramps and retimed legacy shots need a fresh plan or adjustment.

## Verification

The automated test generates a 30.000-second 1080 × 1920 reel at 30 fps from mixed-frame-rate H.264 clips, stills and a short rhythm track. It checks continuous frame-aligned offsets, beat-aligned cuts, file references, original-file hashes and a separate 30-second stereo WAV. Additional tests cover the desktop flow, timecode, insufficient footage and cancellation. The generated timelines were checked against Apple's published FCPXML 1.10 and Final Cut Pro XML v5 DTDs.

The Resolve Free application itself was unavailable during implementation. The Windows acceptance check above is the remaining test for import, media relinking, sound and playback in Resolve.
