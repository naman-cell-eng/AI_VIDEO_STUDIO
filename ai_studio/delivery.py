"""Headless MP4 delivery from the same cut plan used for Resolve."""

from __future__ import annotations

import json
import logging
import re
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from threading import Event

from .audio import SOUNDTRACK_RATE, render_soundtrack, write_camera_audio
from .captions import prepare_captions
from .media import MediaTools, Progress, check_cancel, number, quiet_progress
from .project import Cancelled, Project, StudioError, ensure_separate, publish_new
from .timeline import TimelineCut, compile_cuts, load_source_cuts

LOG = logging.getLogger(__name__)
LOOKS = {
    "natural": "",
    "warm": "colorbalance=rs=.025:rm=.085:rh=.02:bs=-.025:bm=-.085:bh=-.02,eq=contrast=1.06:saturation=1.08",
    "cool": "colorbalance=rs=-.025:rm=-.075:rh=-.02:bs=.025:bm=.075:bh=.02,eq=contrast=1.05:saturation=1.04",
    "muted": "eq=contrast=1.04:saturation=.81",
    "vivid": "eq=contrast=1.08:saturation=1.18",
}
ENCODERS = ("auto", "cpu", "nvenc")
TRANSITIONS = ("auto", "cut", "dip")
FRAMING = ("fill", "fit")


@dataclass(frozen=True)
class DeliveryOptions:
    encoder: str = "cpu"
    look: str = "auto"
    transition: str = "auto"
    framing: str = "fill"


@dataclass(frozen=True)
class DeliveryResult:
    path: Path
    duration: Fraction
    frames: int
    encoder: str
    subtitles: bool
    notes: tuple[str, ...]


def _encoder_args(encoder: str, fps: int) -> list[str]:
    if encoder == "h264_nvenc":
        args = ["-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", "20", "-b:v", "0"]
    else:
        args = ["-preset", "veryfast", "-crf", "18", "-threads", "4"]
    return ["-c:v", encoder, *args, "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-bf", "0", "-g", str(fps * 2)]


def nvenc_available(tools: MediaTools, cancel: Event | None = None) -> bool:
    try:
        tools.capture(tools.command("-f", "lavfi", "-i", "color=s=128x128:r=24", "-frames:v", "1",
                                    "-c:v", "h264_nvenc", "-f", "null", "-"), timeout=12, cancel=cancel)
        return True
    except Cancelled:
        raise
    except StudioError:
        return False


def _look(project: Project, options: DeliveryOptions) -> str:
    if options.look != "auto":
        return options.look
    prompt = project.prompt.casefold()
    for look in LOOKS:
        if re.search(r"\b" + look + r"\b", prompt):
            return look
    return {
        "Cinematic": "warm", "Travel": "vivid", "High Energy": "vivid",
        "Emotional": "muted", "Aesthetic": "muted",
    }.get(project.preset, "natural")


def _transition(project: Project, options: DeliveryOptions) -> str:
    if options.transition != "auto":
        return options.transition
    if re.search(r"\b(?:hard cuts?|no transitions?)\b", project.prompt, re.I):
        return "cut"
    return "dip" if re.search(r"\b(?:smooth transitions?|fade to black|dip to black)\b",
                             project.prompt, re.I) else "cut"


def _geometry(cut: TimelineCut, width: int, height: int, framing: str) -> str:
    asset = cut.asset
    scale = (max if framing == "fill" else min)(width / asset.width, height / asset.height)
    w, h = (max(2, round(value * scale / 2) * 2) for value in (asset.width, asset.height))
    if framing == "fill":
        crop = f"crop={width}:{height}:(iw-ow)/2:(ih-oh)/2"
        return f"scale={max(w, width)}:{max(h, height)}:flags=lanczos,{crop},setsar=1"
    pad = f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"
    return f"scale={min(w, width)}:{min(h, height)}:flags=lanczos,{pad},setsar=1"


def _blur_sides(width: int, height: int, fraction: float) -> str:
    # Keep the central picture at native aspect, then extend only the
    # background. Blur a small copy to limit the cost of high-res export.
    active = round(width * fraction / 4) * 4
    return (f"crop={active}:ih,split=2[front][back];"
            f"[back]scale=192:108:force_original_aspect_ratio=increase,crop=192:108,"
            f"gblur=sigma=12,eq=brightness=-.16:saturation=.78,scale={width}:{height},setsar=1[soft];"
            "[soft][front]overlay=(W-w)/2:0,setsar=1")


def _render_sections(cuts: list[TimelineCut], project: Project, tools: MediaTools, work: Path,
                     options: DeliveryOptions, encoder: str, progress: Progress, cancel: Event | None) -> None:
    fps = project.export.fps
    width, height = project.export.dimensions()
    total = cuts[-1].offset + cuts[-1].frames
    grade = LOOKS[_look(project, options)]
    dip = _transition(project, options) == "dip"
    blur = re.search(r"\bblur(?:red)? (?:side bars|sides|background)\b", project.prompt, re.I)
    manifest = ["ffconcat version 1.0\n"]
    for index, cut in enumerate(cuts):
        check_cancel(cancel)
        label = f"Encoding shot {index + 1} of {len(cuts)}"
        asset = cut.asset
        seek = number(float(cut.source_start - cut.source_origin))
        inputs = tools.input(asset.path, "-threads", "2", "-ss", seek)
        filters = [f"fps={fps}:start_time=0", _geometry(cut, width, height, options.framing)]
        fraction = project.clips[index].picture_fraction
        if (blur and .2 <= fraction <= .8 and width > height
                and asset.width * height == asset.height * width):
            filters.append(_blur_sides(width, height, fraction))
        if grade:
            filters.append(grade)
        filters.extend((f"tpad=stop_mode=clone:stop={cut.frames}",
                        f"trim=end_frame={cut.frames}", "setpts=PTS-STARTPTS"))
        fade = min(round(fps * .16), cut.frames // 4)
        if dip and fade:
            if index:
                filters.append(f"fade=t=in:s=0:n={fade}")
            if index < len(cuts) - 1:
                filters.append(f"fade=t=out:s={cut.frames - fade - 1}:n={fade}")
        name = f"shot-{index + 1:04}.mov"
        # A MOV edit list can hide a section's final packet when its duration rounds down.
        command = ["-xerror", *inputs, "-map", f"0:{asset.video_index}", "-an", "-vf", ",".join(filters),
                   *_encoder_args(encoder, fps), "-video_track_timescale", str(fps * 1000),
                   "-map_metadata", "-1", "-use_editlist", "0", "-write_tmcd", "0", name]

        def report(ratio: float, message: str) -> None:
            progress(.04 + .72 * (cut.offset + ratio * cut.frames) / total, message)

        report(0, label)
        tools.render_command(command, work, cut.frames / fps, report, label, cancel)
        manifest.append(f"file '{name}'\nduration {number(cut.frames / fps)}\n")
    (work / "shots.ffconcat").write_text("".join(manifest), encoding="ascii")


def _prepare_audio(cuts: list[TimelineCut], project: Project, tools: MediaTools, work: Path, duration: Fraction,
                   progress: Progress, cancel: Event | None) -> list[Path]:
    tracks = []
    use_camera = not project.music or project.keep_source_audio
    if use_camera and any(cut.asset.kind == "video" and cut.asset.audio_index >= 0 for cut in cuts):
        progress(.77, "Preparing camera audio")
        camera = work / "camera.wav"
        write_camera_audio(cuts, project.export.fps, camera, tools,
                           sample_rate=SOUNDTRACK_RATE, channels=2, cancel=cancel)
        tracks.append(camera)
    if project.music:
        progress(.81, "Preparing synchronized soundtrack")
        music = work / "music.wav"
        gain = project.music_volume if project.keep_source_audio else 1.0
        render_soundtrack(tools, Path(project.music), music, float(duration), gain,
                          lambda fraction, label: progress(.81 + .07 * fraction, label),
                          "Preparing synchronized soundtrack", cancel)
        tracks.append(music)
    return tracks


def _mux(tools: MediaTools, work: Path, fps: int, duration: Fraction, audio: list[Path], captions: Path | None,
         progress: Progress, cancel: Event | None) -> None:
    inputs = tools.input("shots.ffconcat", "-f", "concat", "-safe", "1")
    for track in audio:
        inputs += tools.input(track.name)
    if captions:
        inputs += tools.input(captions.name)
    command = [*inputs, "-map", "0:v", "-c:v", "copy"]
    # MOV's per-section durations can round at every join. Since every shot
    # has the same FPS and no B-frames, timestamp the MP4 packets on one grid.
    scale = fps * 1000
    command += ["-bsf:v", f"setts=pts=N*1000:dts=N*1000:duration=1000:time_base=1/{scale}",
                "-video_track_timescale", str(scale)]
    if len(audio) == 2:
        command += ["-filter_complex", "[1:a][2:a]amix=inputs=2:duration=first:normalize=0,"
                    "alimiter=limit=.95:level=false:latency=true[audio]", "-map", "[audio]"]
    elif audio:
        command += ["-map", "1:a"]
    if audio:
        command += ["-c:a", "aac", "-b:a", "192k"]
    if captions:
        command += ["-map", f"{len(audio) + 1}:s", "-c:s", "mov_text"]
    command += ["-movflags", "+faststart", "delivery.mp4"]
    tools.render_command(command, work, float(duration),
                         lambda fraction, label: progress(.94 + .05 * fraction, label), "Finalizing MP4", cancel)


def _verify_picture(tools: MediaTools, path: Path, frames: int, fps: int, cancel: Event | None) -> None:
    command = [tools.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=codec_name,nb_frames,time_base,duration_ts", "-of", "json", str(path)]
    try:
        data = json.loads(tools.capture(command, timeout=20, cancel=cancel))
        stream = data["streams"][0]
        duration = int(stream["duration_ts"]) * Fraction(stream["time_base"])
        valid = (stream["codec_name"] == "h264" and int(stream["nb_frames"]) == frames
                 and duration == Fraction(frames, fps))
    except (ValueError, TypeError, ZeroDivisionError, IndexError, KeyError):
        valid = False
    if not valid:
        raise StudioError(f"Export did not contain the expected {frames} H.264 frames at {fps} fps.")


def render_mp4(project: Project, output: Path, tools: MediaTools, options: DeliveryOptions = DeliveryOptions(),
               *, progress: Progress = quiet_progress, cancel: Event | None = None) -> DeliveryResult:
    """Render the editable cut as an optional delivery file."""
    if output.suffix.lower() != ".mp4":
        raise StudioError("Choose an .mp4 destination for the delivery video.")
    if (options.encoder not in ENCODERS or options.look not in (*LOOKS, "auto")
            or options.transition not in TRANSITIONS or options.framing not in FRAMING):
        raise StudioError("Choose a supported delivery encoder, look, transition and framing option.")
    ensure_separate(output, [asset.path for asset in project.assets] + [project.music])
    if output.exists() or output.is_symlink():
        raise StudioError(f"An export already exists at {output.name}. Choose a new filename.")
    output = output.absolute()
    shots, assets = load_source_cuts(project, tools, cancel)
    fps = project.export.fps
    cuts = compile_cuts(shots, assets, fps)
    hdr = next((cut.asset.name for cut in cuts if cut.asset.hdr), None)
    if hdr:
        raise StudioError(f"{hdr} uses HDR. Render this plan in Resolve with its color management.")
    frames = cuts[-1].offset + cuts[-1].frames
    duration = Fraction(frames, fps)
    notes = []
    encoder = "libx264"
    if options.encoder != "cpu":
        progress(.01, "Checking NVIDIA H.264 encoding")
        if nvenc_available(tools, cancel):
            encoder = "h264_nvenc"
        elif options.encoder == "nvenc":
            raise StudioError("NVIDIA H.264 encoding is unavailable. Use --encoder cpu or --encoder auto.")
        else:
            notes.append("NVIDIA encoding was unavailable. Used CPU H.264 encoding.")
    try:
        with tempfile.TemporaryDirectory(prefix=".studio-delivery-", dir=output.parent) as folder:
            work = Path(folder)
            try:
                _render_sections(cuts, project, tools, work, options, encoder, progress, cancel)
            except Cancelled:
                raise
            except StudioError:
                if encoder != "h264_nvenc" or options.encoder != "auto":
                    raise
                LOG.info("NVIDIA export failed. Re-encoding all sections consistently on CPU.", exc_info=True)
                encoder = "libx264"
                notes.append("NVIDIA encoding failed during export. Re-encoded on the CPU.")
                _render_sections(cuts, project, tools, work, options, encoder, progress, cancel)
            audio = _prepare_audio(cuts, project, tools, work, duration, progress, cancel)
            captions = None
            if project.subtitle_model:
                try:
                    captions, note = prepare_captions(cuts, fps, tools, project.subtitle_model, work,
                                                      lambda ratio, label: progress(.89 + .04 * ratio, label), cancel)
                    notes.append(note)
                except Cancelled:
                    raise
                except StudioError as exc:
                    notes.append(f"Subtitles skipped: {exc}")
            _mux(tools, work, fps, duration, audio, captions, progress, cancel)
            video = work / "delivery.mp4"
            _verify_picture(tools, video, frames, fps, cancel)
            check_cancel(cancel)
            publish_new(video, output)
    except OSError as exc:
        raise StudioError(f"Could not write the delivery video: {exc}") from exc
    progress(1.0, f"Saved {output.name}")
    return DeliveryResult(output, duration, frames, encoder, bool(captions), tuple(notes))
