# Importing into DaVinci Resolve Free

## Why FCPXML

| Capability | Resolve Free | Resolve Studio |
| --- | --- | --- |
| Open a timeline interchange file | The **File → Import → Timeline** workflow accepts FCPXML | Same workflow |
| External app scripting | Blackmagic lists the external scripting preference as Studio-only | Supports local or network external scripting when enabled |
| Finish and render | Use **Deliver**. Windows codec support depends on the file and OS-supported profiles. | Adds codec profiles, hardware acceleration and selected advanced features. |

AI Studio supports Resolve Free through FCPXML 1.10. It does not use external Resolve scripting, UI macros or custom plug-ins. Use a current Resolve release. For older versions, FCPXML 1.10 compatibility may differ.

Sources: [Blackmagic Resolve Reference Manual, external scripting section](https://documents.blackmagicdesign.com/UserManuals/DaVinciResolveReferenceManual.pdf?_v=1668153611000#page=106), [Blackmagic Editor's Guide, timeline import](https://documents.blackmagicdesign.com/UserManuals/DaVinci-Resolve-18-Editors-Guide.pdf#page=136), [Windows codec list](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_20_Supported_Codec_List.pdf#page=7), [Apple FCPXML schema and timing](https://developer.apple.com/documentation/professional-video-applications/document-type-definition?changes=_2_2).

## First Windows acceptance check

1. Collect around 40–60 seconds of distinct footage. Include several different shots, one JPG or PNG, and a track with a strong beat. For the first check, use SDR H.264 video with 8-bit 4:2:0 color.
2. In AI Studio select **Cinematic**. Use this prompt: *“30-second cinematic reel, 9:16, beat synced, title ‘Between Classes’.”* Generate and save the XML.
3. Open Resolve Free and create an empty project. Use **File → Import → Timeline** and choose the XML. Allow the project settings and source media to follow the XML if Resolve offers those options. If prompted to set them manually, use 1080 × 1920 at 30 fps.
4. On **Edit**, confirm the timeline runs for 30 seconds, all video and still clips are online, there is a separate music clip, and cuts meet cleanly. Listen to the opening, middle and ending to check beat alignment. Check a horizontal shot in the vertical frame and adjust its scaling in Resolve if needed.
5. On **Deliver**, choose the timeline output format, add the job to the queue, and render. Play the result through once.

If a source shows **Media Offline**, relink it in Resolve or regenerate the XML after returning the file to its original location. A clip that plays in AI Studio can still use a codec profile that Resolve Free cannot decode. For an initial conform, use an SDR H.264 8-bit MP4 or DNxHR MOV that you have verified in Resolve. Keep originals separately when converting or creating proxies. HDR and complex camera timecode need representative manual checks.

## What transfers

- Timeline dimensions, frame rate, duration, source file references, in-points and straight cuts.
- Original source video and supported stills. The soundtrack becomes one connected WAV clip. Audio is trimmed or looped, peak-limited and lightly faded at both ends before handoff.
- Camera audio is disabled on picture clips when music is selected by default. Enable **Keep camera audio under the soundtrack** to request both. Verify the audio tracks and levels after importing.
- Optional plan files save the source list, prompt and cuts. Legacy straight-speed plans can be exported. Existing overlapping transitions become cuts at their midpoints, keeping the overall duration. Speed ramps and retimed legacy shots need a fresh plan or adjustment.

## Verification

The automated test generates a 30.000-second 1080 × 1920 reel at 30 fps from mixed-frame-rate H.264 clips, stills and a short rhythm track. It checks continuous frame-aligned offsets, beat-aligned cuts, file references, original-file hashes and a separate 30-second stereo WAV. Additional tests cover the desktop flow, timecode, insufficient footage and cancellation. The generated FCPXML passed Apple's published 1.10 DTD.

The Resolve Free application itself was unavailable during implementation. The Windows acceptance check above is the remaining test for import, media relinking, sound and playback in Resolve.
