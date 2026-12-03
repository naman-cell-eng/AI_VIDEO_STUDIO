"""Frame-accurate cut timing shared by Resolve and local delivery."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from threading import Event

from .media import MediaTools, check_cancel
from .project import Asset, PlacedClip, Project, StudioError


@dataclass(frozen=True)
class TimelineCut:
    asset: Asset
    offset: int
    frames: int
    source_rate: Fraction
    source_start: Fraction
    source_origin: Fraction


def _rate(asset: Asset, timeline_fps: int) -> Fraction:
    if asset.frame_rate:
        try:
            reported = Fraction(asset.frame_rate)
            if reported > 0:
                return reported.limit_denominator(1_000_000)
        except (ValueError, ZeroDivisionError):
            pass
    return Fraction(asset.fps).limit_denominator(1001) if asset.fps > 0 else Fraction(timeline_fps)


def timecode_origin(value: str, rate: Fraction) -> Fraction:
    match = re.fullmatch(r"(\d{2}):([0-5]\d):([0-5]\d)([:;])(\d{2,3})", value)
    if not match:
        return Fraction(0)
    hours, minutes, seconds, separator, frames = match.groups()
    nominal = round(rate)
    if not 0 <= int(frames) < nominal:
        return Fraction(0)
    mins = int(hours) * 60 + int(minutes)
    count = (mins * 60 + int(seconds)) * nominal + int(frames)
    if separator == ";" and nominal in (30, 60, 120) and rate == Fraction(nominal * 1000, 1001):
        count -= (nominal // 15) * (mins - mins // 10)
    return Fraction(count, rate)


def _source_start(asset: Asset, wanted: Fraction, duration: Fraction, rate: Fraction) -> Fraction:
    if asset.kind == "image":
        return Fraction(0)
    available = Fraction(str(asset.duration)) - duration
    if available < 0 or wanted > available + 1 / rate:
        raise StudioError(f"The selected trim extends beyond {asset.name}. Check whether the source has changed.")
    # Conform the in-point to a source frame while keeping the full shot in bounds.
    frame = min(round(wanted * rate), (available * rate).__floor__())
    return timecode_origin(asset.timecode, rate) + Fraction(frame, rate)


def compile_cuts(shots: list[PlacedClip], sources: dict[str, Asset], fps: int) -> list[TimelineCut]:
    # A legacy transition becomes a straight cut at the midpoint of the overlap.
    boundaries = [shot.start_frame + shot.incoming // 2 for shot in shots]
    boundaries.append(shots[-1].start_frame + shots[-1].frames)
    cuts = []
    for index, shot in enumerate(shots):
        asset = sources[shot.asset.path]
        offset = boundaries[index]
        frames = boundaries[index + 1] - offset
        wanted = Fraction(str(shot.clip.start))
        if asset.kind == "video":
            wanted += Fraction(offset - shot.start_frame, fps)
        rate = _rate(asset, fps)
        origin = timecode_origin(asset.timecode, rate) if asset.kind == "video" else Fraction(0)
        start = _source_start(asset, wanted, Fraction(frames, fps), rate)
        cuts.append(TimelineCut(asset, offset, frames, rate, start, origin))
    return cuts


def rebase_cuts(cuts: list[TimelineCut], sources: dict[str, Asset],
                offsets: dict[str, Fraction], fps: int) -> list[TimelineCut]:
    """Match each prepared copy to the in-point already selected on the original."""
    rebased = []
    for cut in cuts:
        if cut.asset.path not in offsets:
            rebased.append(cut)
            continue
        asset = sources[cut.asset.path]
        rate = _rate(asset, fps)
        origin = timecode_origin(asset.timecode, rate)
        wanted = cut.source_start - cut.source_origin - offsets[cut.asset.path]
        start = _source_start(asset, wanted, Fraction(cut.frames, fps), rate)
        rebased.append(replace(cut, asset=asset, source_rate=rate, source_start=start, source_origin=origin))
    return rebased


def load_source_cuts(project: Project, tools: MediaTools, cancel: Event | None = None
                     ) -> tuple[list[PlacedClip], dict[str, Asset]]:
    shots = project.placements()
    if not shots:
        raise StudioError("Generate or add some shots before exporting a timeline.")
    if any(shot.clip.speed != 1 or shot.clip.ramp for shot in shots if shot.asset.kind == "video"):
        raise StudioError("This exporter supports straight-speed shots. Regenerate the cut to replace legacy retiming.")
    sources = {}
    for shot in shots:
        if shot.asset.path in sources:
            continue
        check_cancel(cancel)
        asset = tools.probe(Path(shot.asset.path), cancel)
        if asset.kind != shot.asset.kind:
            raise StudioError(f"The source type changed for {asset.name}. Replan with the current media.")
        sources[shot.asset.path] = asset
    return shots, sources
