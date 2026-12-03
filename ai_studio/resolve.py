"""Write editable timelines for DaVinci Resolve Free."""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from threading import Event
from xml.etree import ElementTree as ET

from .audio import SOUNDTRACK_RATE
from .captions import prepare_captions
from .director import generate
from .media import MediaTools, Progress, check_cancel, number, quiet_progress
from .project import Asset, Cancelled, PlacedClip, Project, StudioError, ensure_separate, publish_new
from .resolve_legacy import legacy_xml
from .resolve_media import prepare_media, publish_media

RESOLVE_FORMATS = (".xml", ".fcpxml")


@dataclass(frozen=True)
class ResolveExport:
    path: Path
    soundtrack: Path | None
    frames: int
    fps: int
    shots: int
    notes: tuple[str, ...]
    captions: Path | None = None
    media_folder: Path | None = None



@dataclass(frozen=True)
class ResolveCut:
    asset: Asset
    offset: int
    frames: int
    source_rate: Fraction
    source_start: Fraction
    source_origin: Fraction

def _time(seconds: Fraction | int) -> str:
    return f"{seconds}s"


def _rate(asset: Asset, timeline_fps: int) -> Fraction:
    if asset.frame_rate:
        try:
            reported = Fraction(asset.frame_rate)
            if reported > 0:
                return reported.limit_denominator(1_000_000)
        except (ValueError, ZeroDivisionError):
            pass
    return Fraction(asset.fps).limit_denominator(1001) if asset.fps > 0 else Fraction(timeline_fps)


def _timecode_origin(value: str, rate: Fraction) -> Fraction:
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
    return _timecode_origin(asset.timecode, rate) + Fraction(frame, rate)


def _picture(resources: ET.Element, asset: Asset, key: str, rate: Fraction) -> None:
    format_id = key + "f"
    picture_format = {"id": format_id, "width": str(asset.width), "height": str(asset.height)}
    attributes = {"id": key, "name": asset.name, "start": "0s", "hasVideo": "1", "format": format_id}
    if asset.kind == "image":
        picture_format["name"] = "FFVideoFormatRateUndefined"
        attributes["hasAudio"] = "0"
    else:
        picture_format["frameDuration"] = _time(1 / rate)
        attributes["start"] = _time(_timecode_origin(asset.timecode, rate))
        attributes["duration"] = _time(Fraction(str(asset.duration)).limit_denominator(1_000_000))
        if asset.audio_index >= 0:
            attributes.update(hasAudio="1", audioSources="1")
            if asset.audio_channels:
                attributes["audioChannels"] = str(asset.audio_channels)
            if asset.audio_rate:
                attributes["audioRate"] = str(asset.audio_rate)
    ET.SubElement(resources, "format", picture_format)
    source = ET.SubElement(resources, "asset", attributes)
    ET.SubElement(source, "media-rep", kind="original-media", src=Path(asset.path).resolve().as_uri())


def _compile_cuts(shots: list[PlacedClip], sources: dict[str, Asset], fps: int,
                  offsets: dict[str, Fraction] | None = None) -> list[ResolveCut]:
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
            if offsets is not None:
                wanted -= offsets.get(shot.asset.path, Fraction(0))
        rate = _rate(asset, fps)
        origin = _timecode_origin(asset.timecode, rate) if asset.kind == "video" else Fraction(0)
        start = _source_start(asset, wanted, Fraction(frames, fps), rate)
        cuts.append(ResolveCut(asset, offset, frames, rate, start, origin))
    return cuts


def _document(project: Project, cuts: list[ResolveCut], soundtrack: Path | None,
              keep_source_audio: bool) -> ET.Element:
    fps = project.export.fps
    width, height = project.export.dimensions()
    total = Fraction(cuts[-1].offset + cuts[-1].frames, fps)
    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    ET.SubElement(resources, "format", id="r1", frameDuration=_time(Fraction(1, fps)),
                  width=str(width), height=str(height))
    refs: dict[str, str] = {}
    for cut in cuts:
        if cut.asset.path not in refs:
            refs[cut.asset.path] = ref = f"r{len(refs) + 2}"
            _picture(resources, cut.asset, ref, cut.source_rate)
    if soundtrack:
        music = ET.SubElement(resources, "asset", id="rMusic", name=soundtrack.name, start="0s",
                              duration=_time(total), hasAudio="1", audioSources="1",
                              audioChannels="2", audioRate=str(SOUNDTRACK_RATE))
        ET.SubElement(music, "media-rep", kind="original-media", src=soundtrack.as_uri())

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", name="AI Studio")
    timeline = ET.SubElement(event, "project", name=project.title or project.name)
    sequence = ET.SubElement(timeline, "sequence", format="r1", duration=_time(total),
                             tcStart="0s", tcFormat="NDF", audioLayout="stereo", audioRate="48k")
    spine = ET.SubElement(sequence, "spine")

    for index, cut in enumerate(cuts):
        item = ET.SubElement(spine, "asset-clip", ref=refs[cut.asset.path], name=cut.asset.name,
                             offset=_time(Fraction(cut.offset, fps)), start=_time(cut.source_start),
                             duration=_time(Fraction(cut.frames, fps)))
        if soundtrack and not keep_source_audio and cut.asset.audio_index >= 0:
            item.set("srcEnable", "video")
        if soundtrack and index == 0:
            # Connected clips use the parent clip's source clock as their offset.
            ET.SubElement(item, "asset-clip", ref="rMusic", lane="-1", offset=_time(cut.source_start),
                          name=soundtrack.name, start="0s", duration=_time(total), srcEnable="audio", audioRole="music")
    return root


def export_resolve(project: Project, output: Path, tools: MediaTools, *, keep_source_audio: bool | None = None,
                   progress: Progress = quiet_progress, cancel: Event | None = None) -> ResolveExport:
    suffix = output.suffix.lower()
    if suffix not in RESOLVE_FORMATS:
        raise StudioError("Choose .xml or .fcpxml for the Resolve timeline.")
    keep_source_audio = project.keep_source_audio if keep_source_audio is None else keep_source_audio
    shots = project.placements()
    if not shots:
        raise StudioError("Generate or add some shots before exporting a timeline.")
    if any(shot.clip.speed != 1 or shot.clip.ramp for shot in shots if shot.asset.kind == "video"):
        raise StudioError("The Resolve XML exporter supports straight-speed shots. "
                          "Use the resolve command to plan a new cut, or reset speed and ramps before exporting.")
    protected = [asset.path for asset in project.assets] + [project.music]
    ensure_separate(output, protected)
    if output.exists() or output.is_symlink():
        raise StudioError(f"An export already exists at {output.name}. Choose a new filename.")
    output = output.absolute()
    music_suffix = "-resolve-music.wav" if suffix == ".xml" else "-music.wav"
    soundtrack = output.with_name(output.stem + music_suffix) if project.music else None
    if soundtrack:
        ensure_separate(soundtrack, protected)
        if soundtrack.exists() or soundtrack.is_symlink():
            raise StudioError(f"An export already exists at {soundtrack.name}. Choose a new timeline filename.")

    captions = None
    if project.subtitle_model:
        caption_suffix = "-resolve-captions.srt" if suffix == ".xml" else "-captions.srt"
        captions = output.with_name(output.stem + caption_suffix)
        ensure_separate(captions, protected)
        if captions.exists() or captions.is_symlink():
            raise StudioError(f"An export already exists at {captions.name}. Choose a new timeline filename.")

    notes = []
    if captions and soundtrack and not keep_source_audio:
        notes.append("Enable camera audio if you want the captioned speech to be audible in Resolve.")
    if any(shot.incoming for shot in shots):
        notes.append("Overlapping transitions were converted to straight cuts at their midpoints.")
    sources = {}
    for shot in shots:
        if shot.asset.path in sources:
            continue
        check_cancel(cancel)
        asset = tools.probe(Path(shot.asset.path), cancel)
        if asset.kind != shot.asset.kind:
            raise StudioError(f"The source type changed for {asset.name}. Replan with the current media.")
        sources[shot.asset.path] = asset
    fps = project.export.fps
    original_cuts = _compile_cuts(shots, sources, fps)
    frames = original_cuts[-1].offset + original_cuts[-1].frames
    duration = frames / fps
    media_suffix = "-resolve-media" if suffix == ".xml" else "-fcpxml-media"
    media_folder = output.with_name(output.stem + media_suffix)
    media_staged: tuple[Path, ...] = ()
    try:
        with tempfile.TemporaryDirectory(prefix=".studio-resolve-", dir=output.parent) as folder:
            work = Path(folder)
            cuts = original_cuts
            if project.prepare_media:
                prepared = prepare_media(sources, cuts, fps, work / "media", media_folder, tools,
                                         lambda ratio, label: progress(.55 * ratio, label), cancel)
                notes.extend(prepared.notes)
                media_staged = prepared.files
                if media_staged:
                    cuts = _compile_cuts(shots, prepared.sources, fps, prepared.offsets)
            if suffix == ".xml":
                root = legacy_xml(project, cuts, soundtrack, keep_source_audio)
            else:
                root = _document(project, cuts, soundtrack, keep_source_audio)
            xml = work / output.name
            ET.indent(root)
            doctype = f"<!DOCTYPE {root.tag}>\n".encode("ascii")
            xml.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n' + doctype
                            + ET.tostring(root, encoding="utf-8") + b"\n")
            audio = work / "music.wav"
            if soundtrack:
                music = tools.probe(Path(project.music), cancel)
                if music.audio_index < 0 or music.duration <= 0:
                    raise StudioError("The soundtrack needs a readable audio stream with a known duration.")
                seconds = number(duration)
                fade = min(.5, duration / 4)
                gain = project.music_volume if keep_source_audio else 1.0
                args = [
                    *tools.input(music.path, "-stream_loop", "-1", "-threads", "2"),
                    "-map", f"0:{music.audio_index}", "-vn", "-t", seconds, "-ac", "2", "-ar", str(SOUNDTRACK_RATE),
                    "-af", f"volume={number(gain)},alimiter=limit=.95:level=false:latency=true,"
                           f"afade=t=in:d={number(fade / 4)},"
                           f"afade=t=out:st={number(duration - fade)}:d={number(fade)}",
                    "-c:a", "pcm_s16le", str(audio),
                ]
                music_progress = .56 if media_staged else .15
                progress(music_progress, "Preparing Resolve soundtrack")
                tools.render_command(args, work, duration,
                                     lambda ratio, status: progress(music_progress + ratio * (.90 - music_progress), status),
                                     "Preparing Resolve soundtrack", cancel)
            caption_file = None
            if captions:
                try:
                    caption_file, note = prepare_captions(original_cuts, fps, tools, project.subtitle_model,
                                                          work, progress, cancel)
                    notes.append(note)
                except Cancelled:
                    raise
                except StudioError as exc:
                    notes.append(f"Subtitles skipped: {exc}")
            check_cancel(cancel)
            sidecars = [(audio, soundtrack), (caption_file, captions)]
            published = []
            published_media = []
            try:
                published_media = publish_media(media_staged, media_folder)
                for staged, target in sidecars:
                    if staged is not None and target is not None:
                        publish_new(staged, target)
                        published.append(target)
                publish_new(xml, output)
            except (OSError, StudioError):
                for path in [*published, *published_media]:
                    path.unlink(missing_ok=True)
                if published_media:
                    media_folder.rmdir()
                raise
    except OSError as exc:
        raise StudioError(f"Could not write the Resolve export: {exc}") from exc
    progress(1.0, f"Exported {len(shots)} shots for Resolve")
    return ResolveExport(output, soundtrack, frames, fps, len(shots), tuple(notes),
                         captions if caption_file is not None else None, media_folder if media_staged else None)

def prepare_resolve(project: Project, output: Path, tools: MediaTools, *,
                    progress: Progress = quiet_progress, cancel: Event | None = None
                    ) -> tuple[Project, ResolveExport]:
    """Analyze, plan, and publish a new rough cut using the same workflow as the desktop."""
    edit = generate(project, tools, lambda ratio, label: progress(.75 * ratio, label), cancel)
    exported = export_resolve(edit, output, tools,
                              progress=lambda ratio, label: progress(.75 + .25 * ratio, label),
                              cancel=cancel)
    return edit, exported
