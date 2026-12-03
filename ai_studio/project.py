"""Versioned project, edit decisions and safe on-disk persistence."""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

RATIOS = ("16:9", "9:16", "1:1", "4:5")
RESOLUTIONS = (720, 1080, 2160)
FRAME_RATES = (24, 25, 30, 48, 50, 60)
QUALITIES = ("Standard", "High", "Master")
ENCODERS = ("Auto", "CPU", "NVIDIA")
TRANSITIONS = ("cut", "fade", "fadeblack", "fadewhite", "smoothleft", "hblur", "circleopen", "zoomin")
GRADES = ("neutral", "warm", "cool", "vivid", "muted", "luxury", "pastel", "anime")
FRAMING = ("Subject fill", "Fit with bars")
PROJECT_SUFFIX = ".studio.json"


class StudioError(Exception):
    """An actionable failure suitable for display in the desktop app."""


class Cancelled(StudioError):
    """An operation was cancelled before committing its result."""


@dataclass(frozen=True)
class Asset:
    path: str
    kind: str
    duration: float
    width: int = 0
    height: int = 0
    fps: float = 0
    video_index: int = -1
    audio_index: int = -1
    hdr: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path or self.kind not in ("image", "video", "audio"):
            raise StudioError("A media entry has an invalid path or media type.")
        if any(type(value) is not int or value < -1 for value in (self.video_index, self.audio_index)):
            raise StudioError("A media entry has an invalid stream index.")
        if not all(isinstance(value, (int, float)) and math.isfinite(value) and value >= 0
                   for value in (self.duration, self.fps)):
            raise StudioError("A media entry has an invalid duration or frame rate.")
        if self.kind in ("video", "image") and (
            self.video_index < 0 or any(type(value) is not int or value < 1 for value in (self.width, self.height))
        ):
            raise StudioError("A visual media entry is missing its stream or dimensions.")

    @property
    def name(self) -> str:
        return Path(self.path).name


@dataclass
class Export:
    ratio: str = "16:9"
    resolution: int = 1080
    fps: int = 30
    quality: str = "High"
    encoder: str = "Auto"

    def dimensions(self) -> tuple[int, int]:
        if self.ratio not in RATIOS or self.resolution not in RESOLUTIONS:
            raise StudioError("Choose a supported aspect ratio and resolution.")
        if self.fps not in FRAME_RATES or self.quality not in QUALITIES or self.encoder not in ENCODERS:
            raise StudioError("Choose a supported frame rate, quality and encoder.")
        a, b = map(int, self.ratio.split(":"))
        unit = self.resolution / min(a, b)
        return round(a * unit / 2) * 2, round(b * unit / 2) * 2


@dataclass
class Clip:
    asset: str
    start: float
    duration: float
    speed: float = 1.0
    grade: str = "neutral"
    transition: str = "cut"
    overlap: float = 0.0
    focus_start: tuple[float, float] = (0.5, 0.5)
    focus_end: tuple[float, float] = (0.5, 0.5)
    zoom: float = 0.0
    ramp: bool = False
    stabilize: bool = False
    reason: str = ""

    @property
    def rates(self) -> tuple[float, ...]:
        if self.ramp:
            return (self.speed * 0.8, self.speed, self.speed * 1.2)
        return (self.speed,)


@dataclass(frozen=True)
class PlacedClip:
    clip: Clip
    asset: Asset
    start_frame: int
    frames: int
    incoming: int


@dataclass
class Project:
    name: str = "Untitled edit"
    assets: list[Asset] = field(default_factory=list)
    music: str = ""
    prompt: str = ""
    preset: str = "Cinematic"
    target: float = 30.0
    clips: list[Clip] = field(default_factory=list)
    export: Export = field(default_factory=Export)
    title: str = ""
    framing: str = "Subject fill"
    music_volume: float = 0.32
    source_volume: float = 0.85
    duck_music: bool = True
    normalize: bool = True
    lut: str = ""
    subtitle_model: str = ""
    vision_model: str = ""
    notes: list[str] = field(default_factory=list)

    def validate_options(self) -> None:
        self.export.dimensions()
        if not math.isfinite(self.target) or not 1 <= self.target <= 600:
            raise StudioError("Choose a duration between 1 and 600 seconds.")
        if self.framing not in FRAMING:
            raise StudioError("Choose a supported framing mode.")
        for volume in (self.music_volume, self.source_volume):
            if not math.isfinite(volume) or not 0 <= volume <= 2:
                raise StudioError("Volume must be between 0 and 200%.")
        if len(self.title) > 120:
            raise StudioError("Titles can contain up to 120 characters.")

    def placements(self, fps: int | None = None) -> list[PlacedClip]:
        self.validate_options()
        fps = fps or self.export.fps
        if fps not in FRAME_RATES:
            raise StudioError("Choose a supported timeline frame rate.")
        assets = {asset.path: asset for asset in self.assets}
        placed: list[PlacedClip] = []
        end = 0
        for index, clip in enumerate(self.clips, 1):
            asset = assets.get(clip.asset)
            if asset is None or asset.kind not in ("video", "image"):
                raise StudioError(f"Shot {index} references missing visual media.")
            if not all(map(math.isfinite, (clip.start, clip.duration, clip.speed, clip.overlap, clip.zoom))):
                raise StudioError(f"Shot {index} contains an invalid time or speed.")
            if clip.start < 0 or not 0.12 <= clip.duration <= 60 or not 0.5 <= clip.speed <= 2:
                raise StudioError(f"Shot {index} needs a positive duration and a speed between 0.5× and 2×.")
            if clip.grade not in GRADES or clip.transition not in TRANSITIONS:
                raise StudioError(f"Shot {index} uses an unsupported grade or transition.")
            if not 0 <= clip.zoom <= 0.35 or not 0 <= clip.overlap <= 1.5:
                raise StudioError(f"Shot {index} exceeds the zoom or overlap range.")
            for focus in (clip.focus_start, clip.focus_end):
                if len(focus) != 2 or any(not math.isfinite(x) or not 0 <= x <= 1 for x in focus):
                    raise StudioError(f"Shot {index} has invalid framing coordinates.")
            frames = max(1, round(clip.duration * fps))
            if asset.kind == "video" and clip.start + clip.duration * clip.speed > asset.duration + 0.035:
                raise StudioError(f"Shot {index} extends beyond {asset.name}.")
            overlap = 0
            if placed and clip.transition != "cut":
                overlap = min(round(clip.overlap * fps), frames // 3, placed[-1].frames // 3)
            placed.append(PlacedClip(clip, asset, end - overlap, frames, overlap))
            end += frames - overlap
        return placed

    def copy(self) -> Project:
        return from_dict(asdict(self))


def from_dict(data: dict) -> Project:
    payload = dict(data)
    payload["assets"] = [Asset(**item) for item in payload.get("assets", [])]
    payload["clips"] = [Clip(**item) for item in payload.get("clips", [])]
    payload["export"] = Export(**payload.get("export", {}))
    project = Project(**payload)
    project.placements()
    return project


def load_project(path: Path) -> Project:
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or data.pop("schema", None) != 1:
            raise StudioError("This is not a supported AI Studio project (schema 1).")
        return from_dict(data)
    except (OSError, TypeError, ValueError, KeyError, AttributeError) as exc:
        raise StudioError(f"Could not open project {path.name}: {exc}") from exc


def ensure_separate(path: Path, protected: list[str]) -> None:
    resolved = path.resolve()
    for original in protected:
        if not original:
            continue
        source = Path(original)
        if resolved == source.resolve() or (path.exists() and source.exists() and path.samefile(source)):
            raise StudioError("The destination refers to a source file. Choose a different destination.")


def save_project(project: Project, path: Path) -> None:
    if not path.name.lower().endswith(PROJECT_SUFFIX):
        raise StudioError(f"Project filenames must end with {PROJECT_SUFFIX}.")
    ensure_separate(path, [asset.path for asset in project.assets] + [project.music, project.lut])
    project.placements()
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".studio-", delete=False
        ) as handle:
            temp = Path(handle.name)
            json.dump({"schema": 1, **asdict(project)}, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except (OSError, ValueError) as exc:
        raise StudioError(f"Could not save project: {exc}") from exc
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
