"""Inspect Resolve handoffs and generate safe synthetic media for an import check."""

from __future__ import annotations

import shutil
import wave
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit
from urllib.request import url2pathname
from xml.etree import ElementTree as ET

import numpy as np
from PIL import Image

from .media import MediaTools, Progress, check_cancel, quiet_progress
from .project import Project, StudioError
from .resolve import ResolveExport, prepare_resolve


@dataclass(frozen=True)
class TimelineCheck:
    format: str
    name: str
    duration: Fraction
    fps: Fraction
    width: int
    height: int
    pictures: int
    files: tuple[Path, ...]
    problems: tuple[str, ...]
    media_details: tuple[str, ...] = ()

    def lines(self) -> tuple[str, ...]:
        return (
            f"{self.format} · {self.name} · {float(self.duration):.3f}s",
            f"{self.width} × {self.height} · {float(self.fps):g} fps · {self.pictures} picture clips",
            f"{len(self.files)} local media references",
            *self.media_details,
            *self.problems,
        )


def _local_path(uri: str) -> Path:
    url = urlsplit(uri)
    if url.scheme.lower() != "file" or not url.path:
        raise ValueError("expected an absolute file URL")
    network = "" if url.netloc.lower() in ("", "localhost") else "//" + url.netloc
    path = Path(url2pathname(network + url.path))
    if not path.is_absolute():
        raise ValueError("expected an absolute media path")
    return path


def _media_files(uris: list[str], problems: list[str]) -> tuple[Path, ...]:
    paths = []
    for value in dict.fromkeys(uris):
        try:
            path = _local_path(value)
            paths.append(path)
            if not path.is_file():
                problems.append(f"Missing media: {path}")
        except (ValueError, OSError) as exc:
            problems.append(f"Invalid media reference {value!r}: {exc}")
    return tuple(paths)


def _seconds(value: str | None) -> Fraction:
    if not value or not value.endswith("s"):
        raise ValueError("missing or invalid time")
    return Fraction(value[:-1])


def _read_fcpxml(root: ET.Element, problems: list[str]) -> TimelineCheck:
    project = root.find(".//project")
    sequence = root.find(".//sequence")
    if project is None or sequence is None:
        raise ValueError("missing project or sequence")
    resources = {asset.get("id"): asset for asset in root.findall("./resources/*")}
    dimensions = resources[sequence.get("format")]
    primary = sequence.findall("./spine/asset-clip")
    refs = dict.fromkeys(item.get("ref") for item in sequence.findall(".//asset-clip"))
    uris = []
    for ref in refs:
        resource = resources.get(ref)
        if resource is None:
            problems.append(f"Missing asset definition: {ref}")
            continue
        media = resource.find("./media-rep[@kind='original-media']")
        uri = media.get("src") if media is not None else resource.get("src")
        if uri:
            uris.append(uri)
        else:
            problems.append(f"No original media path for asset: {ref}")
    return TimelineCheck(
        f"FCPXML {root.get('version', '')}", project.get("name", "Untitled"),
        _seconds(sequence.get("duration")), 1 / _seconds(dimensions.get("frameDuration")),
        int(dimensions.get("width")), int(dimensions.get("height")), len(primary),
        _media_files(uris, problems), tuple(problems),
    )


def _read_xmeml(root: ET.Element, problems: list[str]) -> TimelineCheck:
    sequence = root.find(".//sequence")
    if sequence is None:
        raise ValueError("missing sequence")
    media = sequence.find("./media")
    if media is None:
        raise ValueError("missing tracks")
    video = media.find("./video")
    if video is None:
        raise ValueError("missing picture track")
    dimensions = video.find("./format/samplecharacteristics")
    if dimensions is None:
        raise ValueError("missing picture format")
    fps = Fraction(int(sequence.findtext("./rate/timebase")))
    if sequence.findtext("./rate/ntsc") == "TRUE":
        fps *= Fraction(1000, 1001)
    definitions = {}
    file_refs = media.findall(".//clipitem/file")
    for node in file_refs:
        if node.findtext("pathurl"):
            definitions[node.get("id")] = node.findtext("pathurl")
    uris = []
    for node in file_refs:
        uri = node.findtext("pathurl") or definitions.get(node.get("id"))
        if uri:
            uris.append(uri)
        elif f"Missing file definition: {node.get('id')}" not in problems:
            problems.append(f"Missing file definition: {node.get('id')}")
    return TimelineCheck(
        f"Final Cut Pro XML {root.get('version', '')}", sequence.findtext("name", "Untitled"),
        Fraction(int(sequence.findtext("duration"))) / fps, fps,
        int(dimensions.findtext("width")), int(dimensions.findtext("height")),
        len(video.findall("./track/clipitem")), _media_files(uris, problems), tuple(problems),
    )


def check_timeline(path: Path, *, tools: MediaTools | None = None) -> TimelineCheck:
    """Check timeline metadata and referenced files, optionally probing media streams."""
    try:
        root = ET.parse(path).getroot()
        problems = []
        if root.tag == "fcpxml":
            check = _read_fcpxml(root, problems)
        elif root.tag == "xmeml":
            check = _read_xmeml(root, problems)
        else:
            raise ValueError(f"unexpected document element {root.tag!r}")
        if check.pictures == 0 or check.duration <= 0:
            raise ValueError("timeline has no picture cuts or has zero duration")
    except (ET.ParseError, OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        raise StudioError(f"Cannot inspect {path.name}: {exc}") from exc
    if tools is None:
        return check

    details = []
    for media in check.files:
        if not media.is_file():
            continue
        try:
            asset = tools.probe(media)
        except StudioError as exc:
            problems.append(f"Cannot probe media: {media} — {exc}")
            continue
        if asset.kind == "audio":
            description = f"{asset.audio_rate} Hz, {asset.audio_channels} channels, {asset.duration:.3f}s"
        else:
            description = f"{asset.video_codec}, {asset.pixel_format}, {asset.width} × {asset.height}"
            if asset.kind == "video":
                description += f", {asset.frame_rate} fps, {asset.duration:.3f}s"
            if asset.hdr:
                description += ", HDR"
        details.append(f"{asset.kind.title()}: {media} — {description}")
    return replace(check, problems=tuple(problems), media_details=tuple(details))


def _click_track(path: Path) -> None:
    sample_rate = 16000
    rng = np.random.default_rng(71)
    samples = np.zeros(sample_rate * 8, dtype="<i2")
    for beat in range(16):
        offset = sample_rate // 4 + sample_rate * beat // 2
        samples[offset:offset + 128] = rng.integers(-20000, 20000, 128, dtype=np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        handle.writeframes(samples.tobytes())


def make_demo(directory: Path, tools: MediaTools, *, progress: Progress = quiet_progress,
              cancel: Event | None = None) -> ResolveExport:
    """Generate a 30-second import fixture with standard local media."""
    folder = directory.absolute()
    check_cancel(cancel)
    try:
        folder.mkdir()
    except FileExistsError as exc:
        raise StudioError(f"{folder.name} already exists. Choose a new test folder.") from exc
    except OSError as exc:
        raise StudioError(f"Cannot create the test folder: {exc}") from exc
    finished = False
    try:
        paths = []
        colors = ("indigo", "coral", "teal", "gold", "dodgerblue", "olive", "tomato", "orchid")
        for index, color in enumerate(colors, 1):
            check_cancel(cancel)
            path = folder / f"Picture {index:02}.mp4"
            progress(index * .05, f"Creating test shot {index} of {len(colors)}")
            tools.capture(tools.command(
                "-filter_threads", "1", "-f", "lavfi", "-i",
                f"color={color}:s=320x180:r=30,drawgrid=w={19 + 3 * index}:h=21:t=1:c=white@.25",
                "-t", "4.8", "-pix_fmt", "yuv420p", "-c:v", "libx264",
                "-threads", "2", "-preset", "ultrafast", str(path),
            ), timeout=30, cancel=cancel)
            paths.append(path)
        image = folder / "Picture 09.png"
        Image.new("RGB", (200, 320), (195, 47, 121)).save(image)
        paths.append(image)
        music = folder / "Beat source.wav"
        _click_track(music)
        project = Project(name="Resolve import test", assets=[tools.probe(path, cancel) for path in paths],
                          music=str(music), prompt="30-second cinematic reel, vertical, beat synced")
        _, result = prepare_resolve(project, folder / "Resolve import test.xml", tools,
                                    progress=lambda ratio, label: progress(.4 + .6 * ratio, label),
                                    cancel=cancel)
        finished = True
        return result
    finally:
        if not finished:
            shutil.rmtree(folder, ignore_errors=True)
