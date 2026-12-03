"""Final Cut Pro 7 XML interchange for Resolve installations that reject FCPXML."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from .audio import SOUNDTRACK_RATE
from .project import Asset, Project

if TYPE_CHECKING:
    from .timeline import TimelineCut


def _fields(element: ET.Element, **fields: str | int) -> None:
    for key, value in fields.items():
        ET.SubElement(element, key).text = str(value)


def _rate(element: ET.Element, fps: Fraction | int) -> Fraction:
    nominal = max(1, round(fps))
    fractional = Fraction(nominal * 1000, 1001)
    ntsc = abs(fps - fractional) < abs(fps - nominal)
    _fields(ET.SubElement(element, "rate"), timebase=nominal, ntsc="TRUE" if ntsc else "FALSE")
    return fractional if ntsc else Fraction(nominal)


def _timecode(element: ET.Element, rate: Fraction | int, frame: int, *, drop: bool = False) -> None:
    tc = ET.SubElement(element, "timecode")
    _rate(tc, rate)
    _fields(tc, frame=frame, displayformat="DF" if drop else "NDF")


def _file_url(path: Path) -> str:
    uri = path.as_uri()
    if uri.startswith("file:///"):
        return "file://localhost" + uri[len("file://"):]
    return uri


def _video_format(element: ET.Element, fps: Fraction | int, width: int, height: int) -> None:
    sample = ET.SubElement(element, "samplecharacteristics")
    _rate(sample, fps)
    _fields(sample, width=width, height=height, anamorphic="FALSE",
            pixelaspectratio="square", fielddominance="none")


def _audio_format(element: ET.Element, samplerate: int) -> None:
    _fields(ET.SubElement(element, "samplecharacteristics"), depth=16, samplerate=samplerate)


def _file(element: ET.Element, asset: Asset, file_id: str, fps: Fraction | int, length: int,
          origin: Fraction = Fraction(0)) -> ET.Element:
    node = ET.SubElement(element, "file", id=file_id)
    _fields(node, name=asset.name, pathurl=_file_url(Path(asset.path).resolve()))
    _rate(node, fps)
    _fields(node, duration=length)
    _timecode(node, fps, round(origin * fps), drop=";" in asset.timecode)
    media = ET.SubElement(node, "media")
    if asset.kind in ("video", "image"):
        video = ET.SubElement(media, "video")
        _video_format(video, fps, asset.width, asset.height)
    if asset.audio_index >= 0:
        audio = ET.SubElement(media, "audio")
        _audio_format(audio, asset.audio_rate or SOUNDTRACK_RATE)
        _fields(audio, channelcount=asset.audio_channels or 2)
    return node


def _timing(node: ET.Element, asset: Asset, rate: Fraction | int, start: int, frames: int,
            source_in: int, source_frames: int) -> None:
    _fields(node, name=asset.name, enabled="TRUE", duration=source_frames)
    _rate(node, rate)
    _fields(node, start=start, end=start + frames, **{"in": source_in, "out": source_in + source_frames})


def _audio_item(track: ET.Element, item_id: str, asset: Asset, file_id: str,
                rate: Fraction | int, start: int, frames: int, source_in: int,
                source_frames: int, channel: int) -> ET.Element:
    node = ET.SubElement(track, "clipitem", id=item_id)
    _timing(node, asset, rate, start, frames, source_in, source_frames)
    ET.SubElement(node, "file", id=file_id)
    _fields(ET.SubElement(node, "sourcetrack"), mediatype="audio", trackindex=channel)
    return node


def _link(node: ET.Element, item_id: str, kind: str, track: int, index: int, group: int | None = None) -> None:
    link = ET.SubElement(node, "link")
    _fields(link, linkclipref=item_id, mediatype=kind, trackindex=track, clipindex=index)
    if group:
        _fields(link, groupindex=group)


def legacy_xml(project: Project, cuts: list[TimelineCut], soundtrack: Path | None,
               keep_source_audio: bool) -> ET.Element:
    fps = project.export.fps
    total = cuts[-1].offset + cuts[-1].frames
    root = ET.Element("xmeml", version="5")
    sequence = ET.SubElement(root, "sequence", id="sequence-1")
    _fields(sequence, name=project.title or project.name, duration=total)
    _rate(sequence, fps)
    _timecode(sequence, fps, 0)
    media = ET.SubElement(sequence, "media")
    video = ET.SubElement(media, "video")
    _video_format(ET.SubElement(video, "format"), fps, *project.export.dimensions())
    picture = ET.SubElement(video, "track")

    audio = ET.SubElement(media, "audio")
    _audio_format(ET.SubElement(audio, "format"), SOUNDTRACK_RATE)
    camera_tracks: dict[int, tuple[ET.Element, int]] = {}
    audio_count = 0
    if soundtrack:
        audio_count = 2
        audio_asset = Asset(str(soundtrack), "audio", total / fps, audio_index=0,
                            audio_channels=2, audio_rate=SOUNDTRACK_RATE)
        audio_nodes = []
        for channel in range(1, 3):
            track = ET.SubElement(audio, "track")
            item_id = f"music-{channel}"
            clip = _audio_item(track, item_id, audio_asset, "music-file", fps, 0, total, 0, total, channel)
            if channel == 1:
                clip.remove(clip.find("file"))
                _file(clip, audio_asset, "music-file", fps, total)
            audio_nodes.append(clip)
        for node in audio_nodes:
            for channel in range(1, 3):
                _link(node, f"music-{channel}", "audio", channel, 1, group=1)

    files: dict[str, str] = {}
    for number, cut in enumerate(cuts, start=1):
        asset = cut.asset
        still = asset.kind == "image"
        native = Fraction(fps) if still else cut.source_rate
        nominal = max(1, round(native))
        fractional = Fraction(nominal * 1000, 1001)
        rate = min((Fraction(nominal), fractional), key=lambda candidate: abs(candidate - native))
        source_frames = max(1, round(Fraction(cut.frames, fps) * rate))
        source_in = 0 if still else round((cut.source_start - cut.source_origin) * rate)
        length = source_frames if still else round(Fraction(str(asset.duration)) * rate)
        source_in = max(0, min(source_in, length - source_frames))
        clip_id = f"picture-{number}"
        node = ET.SubElement(picture, "clipitem", id=clip_id)
        _timing(node, asset, rate, cut.offset, cut.frames, source_in, source_frames)
        if still:
            _fields(node, stillframe="TRUE")
        file_id = files.get(asset.path)
        if file_id is None:
            files[asset.path] = file_id = f"file-{len(files) + 1}"
            if still:
                length = max(c.frames for c in cuts if c.asset.path == asset.path)
            _file(node, asset, file_id, rate, length, cut.source_origin)
        else:
            ET.SubElement(node, "file", id=file_id)

        if asset.audio_index < 0 or still or (soundtrack is not None and not keep_source_audio):
            continue
        audio_links = []
        for channel in range(1, (asset.audio_channels or 2) + 1):
            if channel not in camera_tracks:
                camera_tracks[channel] = (ET.SubElement(audio, "track"), 0)
            track, index = camera_tracks[channel]
            camera_tracks[channel] = (track, index + 1)
            audio_id = f"camera-{number}-{channel}"
            linked = _audio_item(track, audio_id, asset, file_id, rate, cut.offset, cut.frames,
                                 source_in, source_frames, channel)
            audio_links.append((linked, audio_id, audio_count + channel, index + 1))
        for linked in [node, *(item[0] for item in audio_links)]:
            _link(linked, clip_id, "video", 1, number)
            for _, audio_id, track_number, clip_index in audio_links:
                _link(linked, audio_id, "audio", track_number, clip_index, group=1)
    return root
