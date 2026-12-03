"""Bounded proxy-based scene detection, quality scoring and reframing."""

from __future__ import annotations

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
    focus_start: tuple[float, float]
    focus_end: tuple[float, float]
    fingerprint: int
    color: tuple[float, ...]
    tags: tuple[str, ...] = ()

    @property
    def quality(self) -> float:
        return self.sharpness * 0.55 + self.exposure * 0.45


@dataclass
class Frame:
    thumb: np.ndarray
    histogram: np.ndarray
    sharpness: float
    exposure: float
    focus: tuple[float, float]
    face: bool


@dataclass
class Analysis:
    scenes: list[Scene]
    warnings: list[str]
    duplicate_count: int


def _probe_size(asset: Asset) -> tuple[int, int]:
    scale = 256 / max(asset.width, asset.height)
    return max(32, round(asset.width * scale)), max(32, round(asset.height * scale))


def _frame(frame: np.ndarray, face_detector, detect: bool) -> Frame:
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    thumb = cv2.resize(gray, (24, 16), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(frame, cv2.COLOR_RGB2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [12, 4], [0, 180, 0, 256]).ravel()
    hist /= max(1.0, hist.sum())
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    sharp = float(np.clip(np.log1p(lap.var()) / 7.0, 0, 1))
    clipping = np.mean((gray < 13) | (gray > 247))
    exposure = float(np.clip(1 - abs(float(gray.mean()) - 125) / 160 - clipping * 0.7, 0, 1))
    h, w = gray.shape
    if detect and not face_detector.empty():
        faces = face_detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(22, 22))
        if len(faces):
            x, y, fw, fh = max(faces, key=lambda item: item[2] * item[3])
            return Frame(thumb, hist, sharp, exposure, ((x + fw / 2) / w, (y + fh / 2) / h), True)
    weights = cv2.GaussianBlur(np.abs(lap), (7, 7), 0)
    weights[: h // 10] = 0
    weights[-max(1, h // 10):] = 0
    weights[:, : w // 10] = 0
    weights[:, -max(1, w // 10):] = 0
    moments = cv2.moments(weights)
    if moments["m00"] > 1:
        x = 0.5 + (moments["m10"] / moments["m00"] / w - 0.5) * 0.65
        y = 0.5 + (moments["m01"] / moments["m00"] / h - 0.5) * 0.65
        return Frame(thumb, hist, sharp, exposure, (x, y), False)
    return Frame(thumb, hist, sharp, exposure, (0.5, 0.5), False)


def _focus(frames: list[Frame]) -> tuple[float, float]:
    coordinates = [frame.focus for frame in frames if frame.face] or [frame.focus for frame in frames]
    x, y = np.median(coordinates, axis=0)
    return round(float(x), 3), round(float(y), 3)


def _hash(rgb: np.ndarray) -> int:
    small = cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (9, 8), interpolation=cv2.INTER_AREA)
    bits = np.packbits(small[:, 1:] > small[:, :-1])
    return int.from_bytes(bits.tobytes(), "big")


def _scenes(asset: Asset, rgb: np.ndarray, offset: float, span: float, detector,
            cancel: Event | None) -> list[tuple[Scene, np.ndarray]]:
    frames = []
    for index, image in enumerate(rgb):
        check_cancel(cancel)
        frames.append(_frame(image, detector, index % SAMPLE_FPS == 0))
    if not frames:
        return []
    starts = [0]
    deltas = [0.0]
    for index in range(1, len(frames)):
        previous, current = frames[index - 1], frames[index]
        delta = float(cv2.absdiff(previous.thumb, current.thumb).mean() / 255)
        histogram = float(cv2.compareHist(previous.histogram, current.histogram, cv2.HISTCMP_BHATTACHARYYA))
        cut = (delta > 0.135 and histogram > 0.40) or delta > 0.30
        if cut and index - starts[-1] >= 2:
            starts.append(index)
        deltas.append(0.0 if cut else delta)
    starts.append(len(frames))
    results = []
    for left, right in zip(starts, starts[1:]):
        count = right - left
        # Break up long takes so a busy moment can outrank an idle lead-in.
        count_pieces = max(1, round(count / (SAMPLE_FPS * 4.5)))
        bounds = [left + round(step * count / count_pieces) for step in range(count_pieces + 1)]
        for start, end in zip(bounds, bounds[1:]):
            selected = frames[start:end]
            first = offset + start / SAMPLE_FPS
            last = min(offset + span, offset + end / SAMPLE_FPS)
            if asset.kind == "video" and last - first < 0.12:
                continue
            motion = float(min(1, np.percentile(deltas[start:end], 75) * 5))
            center = (start + end - 1) // 2
            representative = rgb[center].copy()
            half = max(1, len(selected) // 2)
            color = tuple(float(channel) for channel in representative.mean(axis=(0, 1)) / 255)
            results.append((Scene(
                asset, first, last,
                float(np.median([frame.sharpness for frame in selected])),
                float(np.median([frame.exposure for frame in selected])),
                motion, float(any(frame.face for frame in selected)),
                _focus(selected[:half]), _focus(selected[-half:]), _hash(representative), color,
            ), representative))
    return results


def _windows(duration: float) -> list[tuple[float, float]]:
    if duration <= MAX_WINDOWS * WINDOW_SECONDS:
        return [(start, min(WINDOW_SECONDS, duration - start))
                for start in range(0, int(np.ceil(duration)), WINDOW_SECONDS)]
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
    semantic_candidates: list[tuple[int, float, np.ndarray]] = []
    for index, asset in enumerate(visuals):
        check_cancel(cancel)
        if asset.hdr:
            warnings.append(f"{asset.name} uses HDR. This release exports SDR and does not tone-map HDR.")
        if asset.kind == "image":
            windows = [(0, 1)]
        else:
            windows = _windows(asset.duration)
        if asset.duration > MAX_WINDOWS * WINDOW_SECONDS:
            warnings.append(f"Sampled {len(windows)} windows across {asset.name}.")
        asset_scenes = 0
        width, height = _probe_size(asset)
        for window_index, (offset, span) in enumerate(windows):
            progress((index + window_index / len(windows)) / len(visuals), f"Analyzing {asset.name}")
            filters = f"scale={width}:{height}:flags=area"
            if asset.kind == "video":
                filters = f"fps={SAMPLE_FPS}:start_time=0:round=up,{filters}"
            try:
                args = tools.input(asset.path, "-threads", "2", "-ss", number(offset))
                buffer = tools.capture(
                    tools.command("-filter_threads", "2", *args, "-map", f"0:{asset.video_index}", "-an",
                                  "-t", number(span), "-vf", filters, "-threads", "1",
                                  "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"),
                    timeout=120, cancel=cancel,
                )
                samples = np.frombuffer(buffer, dtype=np.uint8).reshape(-1, height, width, 3)
                for scene, representative in _scenes(asset, samples, offset, span, detector, cancel):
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
    return Analysis(unique, warnings, len(scenes) - len(unique))
