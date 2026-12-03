"""FFmpeg filters for an individual shot and bounded timeline pieces."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .media import MediaTools, number
from .project import PlacedClip, Project, StudioError

GRADE_FILTERS = {
    "neutral": "",
    "warm": "eq=contrast=1.07:saturation=1.08:gamma=1.015,colorbalance=rs=.034:bs=-.027:rm=.025:bm=-.018",
    "cool": "eq=contrast=1.11:saturation=1.03,colorbalance=bs=.045:rs=-.024:bm=.026",
    "vivid": "eq=contrast=1.09:saturation=1.23:gamma=1.035,colorbalance=rm=.014:gm=.012",
    "muted": "eq=contrast=.96:saturation=.78:gamma=1.045,colorbalance=rs=.021:bs=.012",
    "luxury": "eq=contrast=1.14:saturation=.86:brightness=-.017,colorbalance=rm=.025:bm=-.013",
    "pastel": "eq=contrast=.92:saturation=.86:brightness=.02:gamma=1.04,colorbalance=rs=.024:bs=.020",
    "anime": "eq=contrast=1.16:saturation=1.35:gamma=1.025,unsharp=5:5:.45",
}
AUDIO_RATE = 48000


def prepare_effects(project: Project, directory: Path) -> bool:
    if project.lut:
        source = Path(project.lut)
        if source.suffix.lower() != ".cube" or not source.is_file():
            raise StudioError("Select a readable .cube LUT.")
        shutil.copyfile(source, directory / "grade.cube")
    if not project.title:
        return False
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates = (windows / "segoeui.ttf", windows / "arial.ttf",
                  Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                  Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
                  Path("/System/Library/Fonts/Supplemental/Arial.ttf"))
    font = next((candidate for candidate in candidates if candidate.is_file()), None)
    if font:
        shutil.copyfile(font, directory / "title.ttf")
    (directory / "title.txt").write_text(project.title, encoding="utf-8")
    return font is not None


def _pan(start: float, end: float, frames: int) -> str:
    return f"({number(start)}+({number(end - start)})*min(1,n/{max(1, frames - 1)}))"


def _geometry(shot: PlacedClip, width: int, height: int, fps: int, framing: str) -> list[str]:
    if framing == "Fit with bars":
        return [
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black",
        ]
    clip = shot.clip
    x = _pan(clip.focus_start[0], clip.focus_end[0], shot.frames)
    y = _pan(clip.focus_start[1], clip.focus_end[1], shot.frames)
    return [
        f"scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2:flags=lanczos",
        f"crop={width}:{height}:x='clip(iw*{x}-ow/2,0,iw-ow)':y='clip(ih*{y}-oh/2,0,ih-oh)'",
    ]


def _audio_speed(rate: float) -> str:
    if rate < .5:
        return f"atempo=.5,atempo={number(rate * 2)}"
    if rate > 2:
        return f"atempo=2,atempo={number(rate / 2)}"
    return f"atempo={number(rate)}"


def _source_filters(shot: PlacedClip, index: int, fps: int, graph: list[str]
                    ) -> tuple[list[str], str, str, int]:
    clip = shot.clip
    stem = f"s{index}"
    args: list[str] = []
    # Separate seeks avoid buffering original frames in a split/concat graph.
    rates = clip.rates if shot.frames >= 9 else (clip.speed,)
    boundaries = [round(i * shot.frames / len(rates)) for i in range(len(rates) + 1)]
    phases = [b - a for a, b in zip(boundaries, boundaries[1:])]
    weights = sum(frames * rate for frames, rate in zip(phases, rates))
    scalar = clip.duration * clip.speed * fps / weights
    real_rates = [rate * scalar for rate in rates]
    offset = clip.start
    for phase, (frames, rate) in enumerate(zip(phases, real_rates)):
        source_secs = frames / fps * rate
        duration = number(source_secs)
        args += MediaTools.input(shot.asset.path, "-threads", "2", "-ss", number(offset))
        video = f"{index + phase}:{shot.asset.video_index}"
        audio = f"{index + phase}:{shot.asset.audio_index}"
        graph.append(
            f"[{video}]trim=duration={duration},setpts=(PTS-STARTPTS)/{number(rate)},"
            f"fps={fps}:start_time=0:round=near,tpad=stop_mode=clone:stop_duration=1,"
            f"trim=end_frame={frames},setpts=N/({fps}*TB)[{stem}V{phase}]"
        )
        source_samples = frames * (AUDIO_RATE // fps)
        if shot.asset.audio_index >= 0:
            fade = number(min(.012, frames / fps / 5))
            fade_out = number(frames / fps - float(fade))
            graph.append(
                f"[{audio}]atrim=duration={duration},asetpts=PTS-STARTPTS,"
                f"aresample={AUDIO_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"{_audio_speed(rate)},apad,atrim=end_sample={source_samples},"
                f"afade=t=in:d={fade},afade=t=out:st={fade_out}:d={fade},asetpts=N/SR/TB[{stem}A{phase}]"
            )
        else:
            graph.append(f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end_sample={source_samples},"
                         f"asetpts=N/SR/TB[{stem}A{phase}]")
        offset += source_secs
    if len(rates) == 1:
        return args, f"{stem}V0", f"{stem}A0", index + 1
    inputs = "".join(f"[{stem}V{i}][{stem}A{i}]" for i in range(len(rates)))
    graph.append(f"{inputs}concat=n={len(rates)}:v=1:a=1[{stem}video][{stem}audio]")
    return args, f"{stem}video", f"{stem}audio", index + len(rates)


def shot_filters(project: Project, shot: PlacedClip, index: int, begin: int, end: int,
                 width: int, height: int, title_font: bool, with_title: bool,
                 graph: list[str]) -> tuple[list[str], str, str, int]:
    clip, asset = shot.clip, shot.asset
    fps = project.export.fps
    stem = f"s{index}"
    if asset.kind == "image":
        args = MediaTools.input(asset.path, "-threads", "2")
        next_index = index + 1
        video = f"{index}:{asset.video_index}"
        samples = shot.frames * (AUDIO_RATE // fps)
        audio = f"{stem}silence"
        graph.append(f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end_sample={samples}[{audio}]")
    else:
        args, video, audio, next_index = _source_filters(shot, index, fps, graph)
    filters = ["scale=w='max(2,round(iw*if(gt(sar,0),sar,1)/2)*2)':h=ih", "setsar=1"]
    if clip.stabilize and asset.kind == "video":
        filters.append("deshake=rx=16:ry=16:edge=mirror:blocksize=8")
    filters.extend(_geometry(shot, width, height, fps, project.framing))
    if asset.kind == "image" or (clip.zoom and project.framing == "Subject fill"):
        frames = shot.frames if asset.kind == "image" else 1
        zoom = clip.zoom if project.framing == "Subject fill" else 0.0
        progress = f"on/{max(1, shot.frames - 1)}"
        zoom_curve = f"{number(zoom)}*(.5-.5*cos(PI*min(1,{progress})))"
        if asset.kind == "image":
            x = f"(iw-iw/zoom)*(.35+.28*{progress})"
            y = "(ih-ih/zoom)*.55"
        else:
            x, y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
        filters += [f"zoompan=z='1+{zoom_curve}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={fps}"]
    if GRADE_FILTERS[clip.grade]:
        filters.append(GRADE_FILTERS[clip.grade])
    if project.lut:
        filters.append("lut3d=file=grade.cube:interp=tetrahedral")
    filters += ["setsar=1", f"settb=1/{fps}", "setpts=N"]
    if with_title:
        font_option = "fontfile=title.ttf:" if title_font else ""
        title_seconds = min(2.4, shot.frames / fps)
        filters.append(f"drawtext={font_option}textfile=title.txt:expansion=none:fontcolor=white:"
                       f"fontsize={max(20, round(width * .044))}:x=(w-tw)/2:y=h*.73:"
                       f"box=1:boxborderw={max(8, width // 110)}:boxcolor=black@.56:"
                       f"enable='between(t,0,{number(title_seconds)})'")
    filters += [f"trim=start_frame={begin}:end_frame={end}", "setpts=PTS-STARTPTS",
                "format=yuv444p", f"fps={fps}"]
    graph.append(f"[{video}]{','.join(filters)}[{stem}out]")
    a, b = begin * (AUDIO_RATE // fps), end * (AUDIO_RATE // fps)
    graph.append(f"[{audio}]atrim=start_sample={a}:end_sample={b},asetpts=N/SR/TB,"
                 f"aformat=sample_fmts=fltp:sample_rates={AUDIO_RATE}:channel_layouts=stereo[{stem}mix]")
    return args, f"{stem}out", f"{stem}mix", next_index
