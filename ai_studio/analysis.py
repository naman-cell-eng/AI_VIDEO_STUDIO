"""Bounded proxy-based scene detection, quality scoring and action detection."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event

import cv2
import numpy as np
from PIL import Image

from .media import MediaTools, Progress, check_cancel, number, quiet_progress
from .models import LocalVision
from .project import Asset, Cancelled, StudioError

SAMPLE_FPS = 3
WINDOW_SECONDS = 28
MAX_WINDOWS = 10


@dataclass(frozen=True)
class Scene:
    asset: Asset
    start: float
    end: float
    sharpness: float
    exposure: float
    motion: float
    face: float
    fingerprint: int
    color: tuple[float, ...]
    tags: tuple[str, ...] = ()
    peak: float | None = None
    shot_start: float | None = None
    picture_fraction: float = 1.

    @property
    def quality(self) -> float:
        return self.sharpness * 0.55 + self.exposure * 0.45


@dataclass
class Frame:
    thumb: np.ndarray
    sharpness: float
    exposure: float
    face: bool


@dataclass
class Analysis:
    scenes: list[Scene]
    warnings: list[str]
    duplicate_count: int
    cuts: int = 0


def _probe_size(asset: Asset, size: int = 256) -> tuple[int, int]:
    scale = size / max(asset.width, asset.height)
    return max(32, round(asset.width * scale)), max(32, round(asset.height * scale))


def _frame(frame: np.ndarray, face_detector, detect: bool) -> Frame:
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    thumb = cv2.resize(gray, (24, 16), interpolation=cv2.INTER_AREA)
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    sharp = float(np.clip(np.log1p(lap.var()) / 7.0, 0, 1))
    clipping = np.mean((gray < 13) | (gray > 247))
    exposure = float(np.clip(1 - abs(float(gray.mean()) - 125) / 160 - clipping * 0.7, 0, 1))
    faces = ()
    if detect and not face_detector.empty():
        faces = face_detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(22, 22))
    return Frame(thumb, sharp, exposure, bool(len(faces)))


def _hash(rgb: np.ndarray) -> int:
    small = cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (9, 8), interpolation=cv2.INTER_AREA)
    bits = np.packbits(small[:, 1:] > small[:, :-1])
    return int.from_bytes(bits.tobytes(), "big")


def _active_picture(image: np.ndarray) -> np.ndarray:
    """Ignore symmetric, nearly black side bars in already exported reels."""
    width = image.shape[1]
    occupied = np.flatnonzero(image.max(axis=0).max(axis=1) > 15)
    if not occupied.size:
        return image
    inset = min(int(occupied[0]), width - 1 - int(occupied[-1]))
    if width * .10 <= inset <= width * .40:
        return image[:, inset:width - inset]
    return image


def _describe(asset: Asset, images: list[np.ndarray], first: float, last: float, detector,
              cancel: Event | None) -> tuple[Scene, np.ndarray]:
    width = images[0].shape[1]
    images = [_active_picture(image) for image in images]
    # Only mark stable side bars. A full-width sample or inconsistent
    # borders veto the treatment, particularly in dim scenes.
    widths = [image.shape[1] for image in images]
    fraction = max(widths) / width if len(images) >= 2 and max(widths) - min(widths) <= 4 else 1.
    frames = []
    for index, image in enumerate(images):
        check_cancel(cancel)
        frames.append(_frame(image, detector, index % SAMPLE_FPS == 0))
    deltas = [0.] + [float(cv2.absdiff(a.thumb, b.thumb).mean() / 255)
                     for a, b in zip(frames, frames[1:])]
    motion = float(min(1, np.percentile(deltas, 75) * 5))
    peak = first + int(np.argmax(deltas)) * (last - first) / len(frames) if motion else None
    representative = images[len(images) // 2].copy()
    color = tuple(float(channel) for channel in representative.mean(axis=(0, 1)) / 255)
    return Scene(
        asset, first, last,
        float(np.median([frame.sharpness for frame in frames])),
        float(np.median([frame.exposure for frame in frames])),
        motion, float(any(frame.face for frame in frames)),
        _hash(representative), color, peak=peak, picture_fraction=fraction,
    ), representative


def _difference(a: np.ndarray, b: np.ndarray) -> float:
    # Keep chroma changes even when the two shots have similar brightness.
    active = max(_active_picture(a).size, _active_picture(b).size)
    return cv2.norm(a, b, cv2.NORM_L1) / active


def _hard_cuts(images: np.ndarray, cancel: Event | None) -> list[int]:
    """Locate abrupt changes above local camera motion, ignoring single-frame flashes."""
    changes = [0.]
    for a, b in zip(images, images[1:]):
        check_cancel(cancel)
        changes.append(_difference(a, b))
    cuts = []
    for i, change in enumerate(changes):
        if change < 12:
            continue
        neighbors = changes[max(1, i - 3):i] + changes[i + 1:i + 4]
        baseline = float(np.median(neighbors)) if neighbors else 0.
        if change < 9 + 2.5 * baseline:
            continue
        # If the image immediately returns, both edges belong to a flash.
        if i + 1 < len(images) and _difference(images[i - 1], images[i + 1]) < change * .42:
            continue
        if i >= 2 and _difference(images[i - 2], images[i]) < change * .42:
            continue
        cuts.append(i)
    return cuts


def _video_shots(tools: MediaTools, asset: Asset, offset: float, span: float,
                 cancel: Event | None) -> Iterator[tuple[float, float, list[np.ndarray]]]:
    """Decode small proxies in bounded batches. Carry shot samples across batch edges."""
    rate = min(asset.fps or 30., 60.)
    # Some phone exports report a slightly lower average because of held frames.
    if rate >= 1 and abs(rate - round(rate)) < .1:
        rate = round(rate)
    width, height = _probe_size(asset, 144)
    batch = max(1, round(rate * 10))
    total = max(1, round(span * rate))
    first = 0
    samples = []
    stride = max(1, round(rate / SAMPLE_FPS))
    for start in range(0, total, batch):
        # Four frames of context on both sides keep cut tests valid at batch boundaries.
        left = max(0, start - 4)
        stop = min(total, start + batch)
        right = min(total, stop + 4)
        args = tools.input(asset.path, "-threads", "2", "-ss", number(offset + left / rate))
        filters = f"fps={number(rate)}:start_time=0,scale={width}:{height}:flags=area"
        buffer = tools.capture(
            tools.command("-filter_threads", "2", *args, "-map", f"0:{asset.video_index}", "-an",
                          "-frames:v", str(right - left), "-vf", filters, "-threads", "1",
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"),
            timeout=120, cancel=cancel,
        )
        images = np.frombuffer(buffer, dtype=np.uint8).reshape(-1, height, width, 3)
        if left + len(images) < stop - 1:
            raise StudioError("Incomplete video proxy.")
        cuts = [left + i for i in _hard_cuts(images, cancel) if start <= left + i < stop]
        cursor = start
        for end in [*cuts, stop]:
            sample = cursor + (first - cursor) % stride
            samples.extend(image.copy() for image in images[sample - left:end - left:stride])
            if end != stop or stop == total:
                if samples:
                    last = span if end == total else end / rate
                    yield offset + first / rate, offset + last, samples
                first, samples = end, []
            cursor = end
        del images, buffer


def _pieces(first: float, last: float, images: list[np.ndarray]):
    # Only subdivide a long continuous take after locating its true boundaries.
    pieces = max(1, round((last - first) / 4.5))
    for index in range(pieces):
        left = round(index * len(images) / pieces)
        right = round((index + 1) * len(images) / pieces)
        if right > left:
            yield (first + (last - first) * index / pieces,
                   first + (last - first) * (index + 1) / pieces, images[left:right])


def _windows(duration: float) -> list[tuple[float, float]]:
    if duration <= MAX_WINDOWS * WINDOW_SECONDS:
        return [(0., duration)]
    return [(float(start), WINDOW_SECONDS)
            for start in np.linspace(0, duration - WINDOW_SECONDS, MAX_WINDOWS)]


def similar(first: Scene, second: Scene) -> bool:
    distance = (first.fingerprint ^ second.fingerprint).bit_count()
    color_gap = max(abs(a - b) for a, b in zip(first.color, second.color))
    if first.asset.path == second.asset.path and max(first.motion, second.motion) > 0.22:
        return False
    return distance <= 5 and color_gap < 0.075


def analyze(tools: MediaTools, assets: list[Asset], vision: LocalVision | None = None,
            progress: Progress = quiet_progress, cancel: Event | None = None) -> Analysis:
    visuals = [asset for asset in assets if asset.kind in ("video", "image")]
    if not visuals:
        raise StudioError("Import at least one video or image.")
    detector = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
    warnings = []
    scenes = []
    cuts = 0
    semantic_candidates: list[tuple[int, float, np.ndarray]] = []
    for index, asset in enumerate(visuals):
        check_cancel(cancel)
        if asset.hdr:
            warnings.append(f"{asset.name} uses HDR. Check clip compatibility and color management in Resolve.")
        if asset.kind == "image":
            windows = [(0, 1)]
        else:
            windows = _windows(asset.duration)
        if asset.duration > MAX_WINDOWS * WINDOW_SECONDS:
            warnings.append(f"Sampled {len(windows)} windows across {asset.name}.")
        asset_scenes = 0
        for window_index, (offset, span) in enumerate(windows):
            progress((index + window_index / len(windows)) / len(visuals), f"Analyzing {asset.name}")
            try:
                if asset.kind == "image":
                    width, height = _probe_size(asset)
                    buffer = tools.capture(tools.command(
                        *tools.input(asset.path), "-map", f"0:{asset.video_index}", "-an", "-frames:v", "1",
                        "-vf", f"scale={width}:{height}:flags=area", "-threads", "1",
                        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                    ), cancel=cancel)
                    shots = [(0., 1., [np.frombuffer(buffer, dtype=np.uint8).reshape(height, width, 3)])]
                else:
                    shots = _video_shots(tools, asset, offset, span, cancel)
                for shot_index, (first, last, images) in enumerate(shots):
                    if shot_index:
                        cuts += 1
                    if last - first < .12:
                        continue
                    for start, end, selected in _pieces(first, last, images):
                        scene, representative = _describe(asset, selected, start, end, detector, cancel)
                        scene = replace(scene, shot_start=first)
                        if vision is not None:
                            semantic_candidates.append((len(scenes), scene.quality, representative))
                            if len(semantic_candidates) > 48:
                                semantic_candidates.sort(key=lambda candidate: candidate[1], reverse=True)
                                semantic_candidates.pop()
                        scenes.append(scene)
                        asset_scenes += 1
            except Cancelled:
                raise
            except (StudioError, ValueError) as exc:
                warnings.append(f"Skipped a section of {asset.name}: {str(exc).splitlines()[0]}")
        if not asset_scenes:
            warnings.append(f"No usable frames found in {asset.name}.")
    if not scenes:
        raise StudioError("No usable visuals could be decoded. Check the source files.")
    if vision is not None and semantic_candidates:
        progress(0.97, "Applying local semantic labels")
        labels = vision.classify([Image.fromarray(frame) for _, _, frame in semantic_candidates], cancel)
        for (index, _, _), tags in zip(semantic_candidates, labels):
            scenes[index] = replace(scenes[index], tags=tags)

    unique: list[Scene] = []
    for scene in sorted(scenes, key=lambda item: item.quality, reverse=True):
        check_cancel(cancel)
        if not any(similar(scene, other) for other in unique):
            unique.append(scene)
    progress(1.0, "Media analysis complete")
    return Analysis(unique, warnings, len(scenes) - len(unique), cuts)
