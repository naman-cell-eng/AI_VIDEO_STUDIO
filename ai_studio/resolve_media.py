"""Optional compatible media for Resolve while keeping source files intact."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from .audio import SOUNDTRACK_RATE
from .media import MediaTools, Progress, check_cancel, number
from .project import Asset, StudioError, publish_new

if TYPE_CHECKING:
    from .timeline import TimelineCut


@dataclass(frozen=True)
class PreparedMedia:
    sources: dict[str, Asset]
    offsets: dict[str, Fraction]
    files: tuple[Path, ...]
    notes: tuple[str, ...]


def _needs_conversion(asset: Asset) -> bool:
    suffix = Path(asset.path).suffix.lower()
    if asset.kind == "image":
        return suffix not in {".jpg", ".jpeg", ".png"}
    return not (suffix == ".mp4" and asset.video_codec == "h264" and asset.pixel_format == "yuv420p")


def _scaled_dimensions(asset: Asset) -> tuple[int, int]:
    scale = min(1, 1920 / max(asset.width, asset.height))
    return max(2, round(asset.width * scale / 2) * 2), max(2, round(asset.height * scale / 2) * 2)


def _window(cuts: list[TimelineCut], fps: int) -> tuple[Fraction, Fraction]:
    starts = [cut.source_start - cut.source_origin for cut in cuts]
    low = max(0, math.floor(min(starts) * fps) - fps)
    high = max(start + Fraction(cut.frames, fps) for start, cut in zip(starts, cuts))
    high = min(Fraction(str(cuts[0].asset.duration)), high + 1)
    # Round upward so conversion cannot shorten the media available for the last trim.
    return Fraction(low, fps), Fraction(max(1, math.ceil(high * fps) - low), fps)


def _transcode(tools: MediaTools, asset: Asset, cuts: list[TimelineCut], output: Path, fps: int,
               progress: Progress, cancel: Event | None) -> Fraction:
    width, height = _scaled_dimensions(asset)
    size = f"scale={width}:{height}:flags=lanczos,setsar=1"
    if asset.kind == "image":
        args = [*tools.input(asset.path, "-threads", "2"), "-map", f"0:{asset.video_index}", "-an",
                "-vf", size, "-frames:v", "1", "-threads", "1", str(output)]
        tools.capture(tools.command("-y", *args), timeout=45, cancel=cancel)
        progress(1.0, f"Prepared {asset.name}")
        return Fraction(0)

    seek, duration = _window(cuts, fps)
    filters = f"{size},fps={fps},tpad=stop_mode=clone:stop_duration=1"
    args = [*tools.input(asset.path, "-threads", "2", "-ss", number(float(seek))), "-map", f"0:{asset.video_index}"]
    if asset.audio_index >= 0:
        args += ["-map", f"0:{asset.audio_index}", "-af", "apad", "-ar", str(SOUNDTRACK_RATE), "-ac", "2",
                 "-c:a", "aac", "-b:a", "160k"]
    else:
        args += ["-an"]
    args += ["-vf", filters, "-t", number(float(duration)), "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "veryfast", "-crf", "18", "-threads", "3", "-map_metadata", "-1",
             "-movflags", "+faststart", str(output)]
    tools.render_command(args, output.parent, float(duration), progress, f"Preparing {asset.name}", cancel)
    return seek


def prepare_media(sources: dict[str, Asset], cuts: list[TimelineCut], fps: int, working: Path,
                  destination: Path, tools: MediaTools, progress: Progress,
                  cancel: Event | None) -> PreparedMedia:
    candidates = [path for path, asset in sources.items() if _needs_conversion(asset) and not asset.hdr]
    notes = [f"Kept HDR source for Resolve color management: {asset.name}."
             for asset in sources.values() if asset.hdr]
    if not candidates:
        return PreparedMedia(sources, {}, (), tuple(notes))
    if destination.exists() or destination.is_symlink():
        raise StudioError(f"A media folder already exists at {destination.name}. Choose a new timeline filename.")
    working.mkdir()
    by_path: dict[str, list[TimelineCut]] = defaultdict(list)
    for cut in cuts:
        by_path[cut.asset.path].append(cut)

    result = dict(sources)
    offsets = {}
    staged = []
    for index, key in enumerate(candidates):
        check_cancel(cancel)
        asset = sources[key]
        suffix = ".png" if asset.kind == "image" else ".mp4"
        name = f"Media-{index + 1:03}{suffix}"
        path = working / name
        progress(index / len(candidates), f"Preparing {asset.name}")

        def report(ratio: float, label: str) -> None:
            progress((index + ratio) / len(candidates), label)

        offsets[key] = _transcode(tools, asset, by_path[asset.path], path, fps, report, cancel)
        result[key] = replace(tools.probe(path, cancel), path=str(destination / name))
        staged.append(path)
        notes.append(f"Prepared {asset.name} as {name}. The original remains in your media list.")
    return PreparedMedia(result, offsets, tuple(staged), tuple(notes))


def publish_media(staged: tuple[Path, ...], destination: Path) -> list[Path]:
    if not staged:
        return []
    try:
        destination.mkdir()
    except FileExistsError as exc:
        raise StudioError(f"A media folder already exists at {destination.name}.") from exc
    written = []
    try:
        for source in staged:
            path = destination / source.name
            publish_new(source, path)
            written.append(path)
    except (OSError, StudioError):
        for path in written:
            path.unlink(missing_ok=True)
        destination.rmdir()
        raise
    return written
