"""Preset profiles, offline prompt interpretation and shot planning."""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .analysis import Analysis, Scene, analyze
from .audio import Beats, analyze_music
from .media import MediaTools, Progress, check_cancel, quiet_progress
from .models import LocalVision, VISUAL_LABELS
from .project import Clip, Project, StudioError


@dataclass(frozen=True)
class Style:
    shot: float
    variation: float
    motion: float
    face: float
    grade: str
    transitions: tuple[str, ...]
    overlap: float
    zoom: float
    music_sync: bool
    sequence: str
    tags: tuple[str, ...] = ()
    slow: bool = False
    ramp: bool = False


STYLES = {
    "Cinematic": Style(3.6, .65, .20, .18, "warm", ("fade", "cut", "fadeblack"), .34, .055,
                       True, "arc", ("landscape", "portrait"), slow=True),
    "Travel": Style(2.55, .60, .34, .03, "vivid", ("cut", "smoothleft", "cut", "fade"), .26,
                    .07, True, "establish", ("landscape", "city", "architecture", "water", "nature")),
    "Instagram Reel": Style(1.40, .32, .62, .22, "vivid", ("cut", "cut", "zoomin"), .19,
                            .06, True, "hook", ramp=True),
    "Aesthetic": Style(3.55, .48, -.12, .04, "pastel", ("fade", "fade", "fadewhite"), .42,
                       .095, False, "calm", ("sunset", "food", "indoor")),
    "High Energy": Style(1.05, .18, .82, .02, "vivid", ("cut", "cut", "hblur"), .17,
                         .045, True, "hook", ramp=True),
    "Documentary": Style(4.85, .75, .05, .46, "neutral", ("cut", "cut", "fade"), .27,
                         .025, False, "chronological", ("people", "portrait")),
    "Sports": Style(1.60, .53, 1.05, .03, "cool", ("cut", "smoothleft", "cut"), .22,
                    .035, True, "hook", ("sports",), slow=True, ramp=True),
    "Emotional": Style(4.20, .92, -.32, .47, "muted", ("fade", "fadeblack", "fade"), .48,
                       .065, False, "calm", ("portrait", "people", "sunset"), slow=True),
    "Product Advertisement": Style(2.00, .46, .25, -.09, "neutral", ("cut", "zoomin", "fadewhite"),
                                   .26, .085, True, "hero", ("product", "food", "vehicle")),
    "Luxury": Style(4.35, .58, -.23, .04, "luxury", ("fadeblack", "fade", "cut"), .45,
                    .045, False, "hero", ("product", "architecture", "night"), slow=True),
    "Anime-inspired": Style(1.85, .50, .57, .07, "anime", ("circleopen", "cut", "fadewhite"), .24,
                           .105, True, "hook", ramp=True),
    "Custom": Style(2.80, .50, .27, .12, "neutral", ("cut", "fade"), .30, .055, True, "arc"),
}
PRESETS = tuple(STYLES)


@dataclass(frozen=True)
class Brief:
    preset: str
    target: float
    shot: float
    grade: str
    transitions: tuple[str, ...]
    speed: float | None
    ramp: bool | None
    synchronize: bool
    stabilize: bool
    title: str | None
    tags: tuple[str, ...]
    ratio: str | None


_STYLE_PHRASES = {
    "travel": "Travel", "cinematic": "Cinematic", "instagram reel": "Instagram Reel",
    "reel": "Instagram Reel", "aesthetic": "Aesthetic", "high energy": "High Energy",
    "high-energy": "High Energy", "documentary": "Documentary", "sports": "Sports",
    "emotional": "Emotional", "product advertisement": "Product Advertisement",
    "product ad": "Product Advertisement", "luxury": "Luxury",
    "anime-inspired": "Anime-inspired", "anime": "Anime-inspired",
}


def _word(text: str, phrase: str) -> bool:
    return re.search(r"\b" + re.escape(phrase) + r"\b", text) is not None


def interpret(prompt: str, preset: str, target: float) -> Brief:
    if preset not in STYLES:
        raise StudioError("Choose a valid editing preset.")
    text = prompt.lower().replace("–", "-").replace("’", "'")
    explicit_title = re.search(r'\b(?:title|titled)\s*[:=]?\s*["“]([^"”\n]{1,120})["”]', prompt, re.I)
    if explicit_title:
        text = text[:explicit_title.start()] + text[explicit_title.end():]
    if preset == "Custom":
        for phrase, selected in _STYLE_PHRASES.items():
            if _word(text, phrase):
                preset = selected
                break
    style = STYLES[preset]
    seconds = re.search(r"\b(\d+(?:\.\d+)?)\s*[- ]?\s*(seconds?|secs?|minutes?|mins?)\b", text)
    if seconds:
        target = float(seconds.group(1)) * (60 if seconds.group(2).startswith("min") else 1)
    if not 1 <= target <= 600:
        raise StudioError("The requested edit duration must be between 1 and 600 seconds.")
    shot = style.shot
    if re.search(r"\b(?:fast[- ]paced|quick cuts|rapid cuts|punchy|fast cuts)\b", text):
        shot *= .64
    elif re.search(r"\b(?:slow[- ]paced|gentle pacing|long takes|slower pacing)\b", text):
        shot *= 1.36
    grade = style.grade
    for phrase, match in (
        ("natural colour", "neutral"), ("natural color", "neutral"), ("neutral", "neutral"),
        ("warm", "warm"), ("golden", "warm"), ("cool", "cool"), ("pastel", "pastel"),
        ("vivid", "vivid"), ("muted", "muted"), ("desaturated", "muted"),
    ):
        if _word(text, phrase):
            grade = match
            break
    transitions = style.transitions
    if re.search(r"\b(?:no transitions|hard cuts|straight cuts)\b", text):
        transitions = ("cut",)
    elif _word(text, "dramatic transitions"):
        transitions = ("fadeblack", "cut", "zoomin")
    elif re.search(r"\b(?:cross[- ]?fades?|dissolves?|smooth transitions)\b", text):
        transitions = ("fade",)
    speed = None
    if re.search(r"\b(?:real[- ]time|normal speed|no slow motion)\b", text):
        speed = 1.0
    elif re.search(r"\bslow[- ]motion\b", text):
        speed = .65
    elif _word(text, "fast motion"):
        speed = 1.3
    ramp = None
    if re.search(r"\bno speed ramps?\b", text):
        ramp = False
    elif re.search(r"\bspeed ramps?\b", text):
        ramp = True
    sync = style.music_sync
    if re.search(r"\b(?:off beat|no (?:beat|music) sync|ignore the beat)\b", text):
        sync = False
    elif re.search(r"\b(?:beat|synced|synchroni[sz]ed|synchroni[sz]e)\b", text):
        sync = True
    stabilize = re.search(r"\b(?:stabili[sz]e|stabili[sz]ation|steady camera)\b", text) is not None
    if re.search(r"\b(?:no|disable) stabili[sz]", text):
        stabilize = False
    tags = tuple(label for label in VISUAL_LABELS if re.search(r"\b" + label + r"s?\b", text))
    ratio_match = re.search(r"(?<!\d)(16:9|9:16|1:1|4:5)(?!\d)", text)
    ratio = ratio_match.group(1) if ratio_match else None
    if ratio is None and re.search(r"\b(?:vertical|portrait format)\b", text):
        ratio = "9:16"
    return Brief(preset, target, shot, grade, transitions, speed, ramp, sync, stabilize,
                 explicit_title.group(1) if explicit_title else None, tags, ratio)


def _score(scene: Scene, style: Style, brief: Brief, ordinal: int, elapsed: float,
           previous: Scene | None, chronology: dict[str, int]) -> float:
    score = scene.quality + style.motion * scene.motion + style.face * scene.face
    tags = set(scene.tags)
    score += .26 * len(tags.intersection(brief.tags)) + .09 * len(tags.intersection(style.tags))
    if previous and previous.asset.path == scene.asset.path:
        score -= .28
    if style.sequence == "chronological":
        position = chronology[scene.asset.path]
        score -= position * 2.0 + scene.start / max(1, scene.asset.duration)
    elif style.sequence == "establish" and ordinal == 0:
        score += .35 * (scene.asset.width >= scene.asset.height) + .25 * (1 - scene.face)
    elif style.sequence == "hook" and ordinal == 0:
        score += .55 * scene.motion + .15 * scene.face
    elif style.sequence == "arc":
        score += .35 * (1 - scene.motion if elapsed < brief.target * .2 else scene.motion)
    elif style.sequence == "hero":
        score += .29 * (1 - scene.motion) + .10 * scene.sharpness
    elif style.sequence == "calm":
        score += .14 * (1 - scene.motion)
    return score


def _nearest_beat(beats: Beats, desired: float, tolerance: float) -> float | None:
    index = bisect_left(beats.positions, desired)
    candidates = beats.positions[max(0, index - 1):index + 1]
    if not candidates:
        return None
    nearest = min(candidates, key=lambda value: abs(value - desired))
    return nearest if abs(nearest - desired) <= tolerance else None


def _build(project: Project, brief: Brief, analysis: Analysis, beats: Beats,
           cancel: Event | None) -> list[Clip]:
    style = STYLES[brief.preset]
    chronology = {asset.path: index for index, asset in enumerate(project.assets)}
    available = analysis.scenes.copy()
    previous = None
    elapsed = 0
    clips: list[Clip] = []
    fps = project.export.fps
    target_frames = round(brief.target * fps)
    minimum = max(3, round(.16 * fps))
    while available and target_frames - elapsed >= minimum:
        check_cancel(cancel)
        index = len(clips)
        scene = max(available, key=lambda s: _score(s, style, brief, index, elapsed / fps, previous, chronology))
        available.remove(scene)
        is_image = scene.asset.kind == "image"
        speed = 1.0 if is_image else (brief.speed or 1.0)
        if not is_image and brief.speed is None and style.slow and scene.asset.fps >= fps * 1.4:
            if index % 3 == 1 or scene.motion > .44:
                speed = .72
        ramp_allowed = brief.ramp if brief.ramp is not None else style.ramp and scene.motion > .28
        ramp = bool(not is_image and ramp_allowed and scene.end - scene.start >= 1.25)
        source_limit = target_frames if is_image else int((scene.end - scene.start) / speed * fps + 1e-6)
        if source_limit < minimum:
            continue
        pattern = (0.4, -0.45, 0.75, -0.2, -0.6)
        desired = brief.shot + style.variation * pattern[index % len(pattern)]
        if is_image and len(available) == 0:
            desired = min(10, max(desired, (target_frames - elapsed) / fps))
        transition = brief.transitions[(index - 1) % len(brief.transitions)] if index else "cut"
        overlap = 0 if transition == "cut" else min(round(style.overlap * fps),
                                                    round(clips[-1].duration * fps) // 3)
        frames = min(max(minimum, round(desired * fps)), source_limit)
        overlap = min(overlap, frames // 3)
        if brief.synchronize and available and elapsed + frames - overlap < target_frames - minimum:
            following = brief.transitions[index % len(brief.transitions)]
            split = 0 if following == "cut" else min(overlap or round(style.overlap * fps), frames // 3) / 2
            beat = _nearest_beat(beats, (elapsed + frames - overlap - split) / fps,
                                 min(.36, desired * .24))
            if beat is not None:
                proposed = round(beat * fps + overlap + split - elapsed)
                if minimum <= proposed <= source_limit and overlap <= proposed // 3:
                    frames = proposed
        # A transition cannot consume more than one-third of either shot.
        frames = min(frames, target_frames - elapsed + overlap)
        overlap = min(overlap, frames // 3)
        frames = min(frames, target_frames - elapsed + overlap)
        remaining = target_frames - elapsed + overlap - frames
        if 0 < remaining < minimum:
            frames = min(source_limit, frames + remaining)
        if not available and not is_image:
            frames = min(source_limit, target_frames - elapsed + overlap, max(frames, round(10 * fps)))
        source_duration = frames / fps * speed
        trim = 0 if is_image else max(0, scene.end - scene.start - source_duration)
        trim *= .38 if scene.motion > .26 else .18
        reason = f"Quality {scene.quality:.0%} • motion {scene.motion:.0%}"
        if scene.face:
            reason += " • face detected"
        if scene.tags:
            reason += " • " + ", ".join(scene.tags)
        clips.append(Clip(
            scene.asset.path, round(scene.start + trim, 6), frames / fps, speed, brief.grade,
            transition, overlap / fps, scene.focus_start, scene.focus_end,
            style.zoom * (1 if is_image else .40), ramp, brief.stabilize and not is_image, reason,
        ))
        elapsed += frames - overlap
        previous = scene
    if not clips:
        raise StudioError("The selected scenes do not contain enough playable video.")
    return clips


def generate(project: Project, tools: MediaTools, progress: Progress = quiet_progress,
             cancel: Event | None = None) -> Project:
    result = project.copy()
    brief = interpret(result.prompt, result.preset, result.target)
    result.target = brief.target
    if brief.title is not None:
        result.title = brief.title
    if brief.ratio is not None:
        result.export.ratio = brief.ratio
    result.notes = []
    vision = None
    if result.vision_model:
        progress(.01, "Loading the local visual model")
        vision = LocalVision(result.vision_model)
    readings = analyze(tools, result.assets, vision,
                       lambda fraction, message: progress(.05 + fraction * .65, message), cancel)
    result.notes.extend(readings.warnings)
    if readings.duplicate_count:
        result.notes.append(f"Omitted {readings.duplicate_count} repeated or near-identical scenes.")
    beats = Beats(())
    if result.music:
        progress(.73, "Analyzing music")
        track = tools.probe(Path(result.music), cancel)
        if track.audio_index < 0:
            raise StudioError("The selected music file has no usable audio.")
        if brief.synchronize:
            beats = analyze_music(tools, track, brief.target, cancel)
            if beats.positions:
                result.notes.append(f"Detected {len(beats.positions)} music onsets for cut alignment.")
            else:
                result.notes.append("Music onsets were too weak for beat alignment.")
    progress(.91, f"Planning a {brief.preset.lower()} edit")
    result.clips = _build(result, brief, readings, beats, cancel)
    placed = result.placements()
    duration = (placed[-1].start_frame + placed[-1].frames) / result.export.fps
    if duration < brief.target - .2:
        result.notes.append(f"Selected media supports {duration:.1f}s of varied footage for a {brief.target:g}s target.")
    progress(1.0, f"Planned {len(result.clips)} shots · {duration:.2f}s")
    return result
