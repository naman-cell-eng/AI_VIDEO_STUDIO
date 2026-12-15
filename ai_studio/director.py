"""Renderer-neutral creative direction and frame-accurate shot planning."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event

from .analysis import Analysis, Scene, analyze
from .audio import Beats, analyze_music
from .media import MediaTools, Progress, check_cancel, quiet_progress
from .models import LocalVision, VISUAL_LABELS
from .montage import plan_montage
from .project import Clip, Project, StudioError


@dataclass(frozen=True)
class Style:
    shot: float
    variation: float
    motion: float
    face: float
    music_sync: bool
    sequence: str
    tags: tuple[str, ...] = ()


STYLES = {
    "Cinematic": Style(3.6, .65, .20, .18, True, "arc", ("landscape", "portrait")),
    "Travel": Style(2.55, .60, .34, .03, True, "establish", ("landscape", "city", "architecture", "water", "nature")),
    "Aesthetic": Style(3.55, .48, -.12, .04, False, "calm", ("sunset", "food", "indoor")),
    "Emotional": Style(4.1, .75, -.27, .56, False, "calm", ("people", "portrait", "sunset")),
    "Luxury": Style(3.3, .40, -.23, -.12, False, "detail", ("product", "food", "architecture")),
    "Documentary": Style(4.45, .65, .08, .50, False, "chronology", ("people", "portrait", "indoor")),
    "High Energy": Style(1.05, .18, .82, .02, True, "hook", ("sports", "people")),
    "Custom": Style(2.80, .50, .27, .12, True, "arc"),
}
PRESETS = tuple(STYLES)


@dataclass(frozen=True)
class Brief:
    preset: str
    target: float
    shot: float
    synchronize: bool
    title: str | None
    tags: tuple[str, ...]
    ratio: str | None
    finishing_requested: bool


def interpret(prompt: str, preset: str, target: float) -> Brief:
    if preset not in STYLES:
        raise StudioError("Choose a valid editing preset.")
    explicit_title = re.search(
        r"\b(?:title(?:\s+it)?|titled)\s*[:=]?\s*(?:"
        r'"([^"\n]{1,120})"|“([^”\n]{1,120})”'
        r"|'([^'\n]{1,120})'|‘([^’\n]{1,120})’)",
        prompt, re.I,
    )
    if explicit_title:
        text = prompt[:explicit_title.start()] + " " + prompt[explicit_title.end():]
    else:
        text = prompt
    text = text.lower().replace("–", "-").replace("’", "'")
    if preset == "Custom":
        for phrase, selected in (
            (r"high[- ]energy", "High Energy"), ("cinematic", "Cinematic"),
            ("documentary", "Documentary"), (r"luxury|product advertisement", "Luxury"),
            ("emotional", "Emotional"), ("travel", "Travel"), ("aesthetic", "Aesthetic"),
        ):
            if re.search(r"\b(?:" + phrase + r")\b", text):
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
    sync = style.music_sync
    if re.search(r"\b(?:off beat|no (?:beat|music) sync|ignore the beat)\b", text):
        sync = False
    elif re.search(r"\b(?:beat|synced|synchroni[sz]ed|synchroni[sz]e)\b", text):
        sync = True
    tags = tuple(label for label in VISUAL_LABELS if re.search(r"\b" + label + r"s?\b", text))
    ratio_match = re.search(r"(?<!\d)(16:9|9:16|1:1|4:5)(?!\d)", text)
    ratio = ratio_match.group(1) if ratio_match else None
    if ratio is None:
        if re.search(r"\b(?:vertical|portrait format)\b", text):
            ratio = "9:16"
        elif re.search(r"\b(?:horizontal|landscape format)\b", text):
            ratio = "16:9"
    finishing = re.search(r"\b(?:grading|colou?r grade|slow[- ]motion|stabili[sz]e|dissolve|transition|speed ramp)", text)
    title = next((part for part in explicit_title.groups() if part is not None), None) if explicit_title else None
    return Brief(preset, target, shot, sync, title, tags, ratio, bool(finishing))


def _score(scene: Scene, style: Style, brief: Brief, ordinal: int, progress: float,
           previous: Scene | None, order: dict[str, int]) -> float:
    score = scene.quality + style.motion * scene.motion + style.face * scene.face
    tags = set(scene.tags)
    score += .26 * len(tags.intersection(brief.tags)) + .09 * len(tags.intersection(style.tags))
    if previous and previous.asset.path == scene.asset.path:
        score -= .28
    if style.sequence == "establish" and ordinal == 0:
        score += .34 * (1 - scene.motion) + .25 * (1 - scene.face)
    elif style.sequence == "hook" and ordinal == 0:
        score += .55 * scene.motion + .15 * scene.face
    elif style.sequence == "arc":
        if ordinal == 0:
            score += .34 * (1 - scene.motion) + .17 * (1 - scene.face)
        elif progress >= .80:
            score += .30 * (1 - scene.motion) + .14 * scene.sharpness
        else:
            score += .28 * scene.motion
    elif style.sequence == "calm":
        score += .14 * (1 - scene.motion)
    elif style.sequence == "detail":
        score += .44 * scene.sharpness + .14 * (1 - scene.motion)
    elif style.sequence == "chronology":
        score -= .26 * order.get(scene.asset.path, 0) + .01 * scene.start
        if previous and scene.asset.path == previous.asset.path and scene.start < previous.start:
            score -= .65
    return score


def _beat_frames(beats: Beats, elapsed: int, frames: int, low: int, high: int,
                 tolerance: float, fps: int) -> int:
    if high < low:
        return frames
    target = (elapsed + frames) / fps
    first = bisect_left(beats.positions, target - tolerance)
    last = bisect_right(beats.positions, target + tolerance)
    choices = (round(onset * fps) - elapsed for onset in beats.positions[first:last])
    return min((choice for choice in choices if low <= choice <= high),
               key=lambda choice: abs(choice - frames), default=frames)


def _variety(scene: Scene, selected: list[Scene], used: set[float]) -> float:
    """Prefer unused original shots, different moments and contrasting compositions."""
    if not selected:
        return 0.
    previous = selected[-1]
    distance = abs(scene.start - previous.start)
    score = -.36 * max(0., 1 - distance / 6)
    color_gap = max(abs(a - b) for a, b in zip(scene.color, previous.color))
    if (scene.fingerprint ^ previous.fingerprint).bit_count() <= 12 and color_gap < .15:
        score -= .48
    if scene.shot_start in used:
        score -= .95
    # Fade the temporal penalty after a few cuts so a location can return later.
    for age, other in enumerate(reversed(selected[-4:]), start=1):
        score -= .21 / age * max(0., 1 - abs(scene.start - other.start) / 10)
    return score


def plan_shots(project: Project, brief: Brief, analysis: Analysis, beats: Beats,
               cancel: Event | None = None) -> list[Clip]:
    style = STYLES[brief.preset]
    fps = project.export.fps
    target = round(brief.target * fps)
    minimum = max(3, round(.16 * fps))
    preferred = max(minimum, round(min(.55, brief.target) * fps))
    still_limit = round(max(3, min(7, brief.shot * 1.7)) * fps)
    scenes = [(s, still_limit if s.asset.kind == "image" else int((s.end - s.start) * fps + 1e-6))
              for s in analysis.scenes]
    remix = analysis.cuts >= 2 and len({s.asset.path for s, _ in scenes}) == 1 and style.sequence != "chronology"
    if remix and style.sequence in ("arc", "establish") and brief.shot >= 1.5:
        grouped = plan_montage(analysis.scenes, lambda s: _score(s, style, brief, 1, .5, None, {}),
                               brief.shot, fps, target, beats.positions if brief.synchronize else (), cancel)
        if grouped:
            return grouped
    if remix:
        preferred = max(minimum, round(.30 * fps))
    available = [(s, frames) for s, frames in scenes if frames >= preferred]
    if remix:
        # Leave handles at baked-in cuts, especially when conforming a VFR phone
        # export to a different output rate. Never sacrifice a feasible target.
        guarded = []
        for scene, frames in available:
            guard = 1.5 / max(1., scene.asset.fps or fps)
            if frames - 2 * guard * fps >= preferred:
                scene = replace(scene, start=scene.start + guard, end=scene.end - guard)
                frames = int((scene.end - scene.start) * fps + 1e-6)
            guarded.append((scene, frames))
        if sum(frames for _, frames in guarded) >= target:
            available = guarded
    material_remaining = sum(frames for _, frames in available)
    if material_remaining < target:
        raise StudioError(f"The {brief.target:g}s edit needs more distinct usable footage. "
                          f"Analysis found about {material_remaining / fps:.1f}s. Add footage or shorten the prompt.")

    clips = []
    order = {asset.path: index for index, asset in enumerate(project.assets)}
    # Retain a strong closing image when there is room for a distinct middle.
    # Reserve its time before planning so an undersized leftover cannot end the edit.
    closing = None
    if remix and target >= 6 * fps and len(available) >= 4:
        last = max(available, key=lambda item: item[0].end)
        final, capacity = last
        hold = min(capacity, round(brief.shot * fps), target // 4)
        if (final.end >= .95 * final.asset.duration and final.quality >= .65
                and hold >= round(.65 * fps) and material_remaining - capacity >= target - hold):
            available.remove(last)
            material_remaining -= capacity
            target -= hold
            closing = Clip(final.asset.path, round(final.end - hold / fps, 6), hold / fps,
                           picture_fraction=final.picture_fraction, reason="Closing shot from the original edit")
    selected = []
    used: set[float] = set()
    previous = None
    elapsed = 0
    while elapsed < target:
        check_cancel(cancel)
        index = len(clips)
        position = elapsed / target
        remaining = target - elapsed

        def rank(i: int) -> float:
            candidate, capacity = available[i]
            score = _score(candidate, style, brief, index, position, previous, order)
            if remix:
                score += _variety(candidate, selected, used)
                # Avoid a cluster of tiny inserts or a stray few frames at the end.
                score -= .28 * max(0., 1 - capacity / min(remaining, brief.shot * fps))
                if 0 < remaining - capacity < preferred:
                    score -= .55
                if index == 0:
                    score += .24 * min(candidate.motion, .65)
                    if style.sequence in ("arc", "establish") and candidate.start < 1:
                        score += .38
                if position >= .80:
                    score += .22 * candidate.start / candidate.asset.duration
            return score

        choice = max(range(len(available)), key=rank)
        scene, source_limit = available.pop(choice)
        selected.append(scene)
        if scene.shot_start is not None:
            used.add(scene.shot_start)
        material_remaining -= source_limit
        required = min(remaining, max(minimum, remaining - material_remaining))
        pattern = (.4, -.45, .75, -.2, -.6)
        desired = brief.shot + style.variation * pattern[index % len(pattern)]
        if style.sequence in ("arc", "establish"):
            desired *= 1.20 if index == 0 or position >= .80 else (.84 if position >= .38 else 1)
        frames = min(max(required, round(desired * fps)), source_limit, remaining)
        if remix and 0 < remaining - frames < preferred and source_limit >= remaining:
            frames = remaining
        if 0 < remaining - frames < minimum:
            frames = remaining if source_limit >= remaining else remaining - minimum
        if brief.synchronize and available and frames < remaining:
            tail = preferred if remix else minimum
            low = max(required, min(frames, round(.65 * fps))) if remix else required
            frames = _beat_frames(beats, elapsed, frames, low, min(source_limit, remaining - tail),
                                  min(.36, desired * .24), fps)

        source_duration = frames / fps
        trim = 0.0
        if scene.asset.kind == "video":
            spare = max(0.0, scene.end - scene.start - source_duration)
            if scene.peak is not None and scene.motion > .20:
                trim = min(spare, max(0, scene.peak - scene.start - source_duration * .42))
            else:
                trim = spare * .18
        reason = f"Quality {scene.quality:.0%} · motion {scene.motion:.0%}"
        if scene.face:
            reason += " · face detected"
        if scene.tags:
            reason += " · " + ", ".join(scene.tags)
        clips.append(Clip(scene.asset.path, round(scene.start + trim, 6), source_duration,
                          reason=reason, picture_fraction=scene.picture_fraction))
        elapsed += frames
        previous = scene
    if closing is not None:
        clips.append(closing)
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
    if readings.cuts:
        result.notes.append(f"Detected {readings.cuts} hard cuts in the analyzed footage.")
    if readings.duplicate_count:
        result.notes.append(f"Omitted {readings.duplicate_count} repeated or near-identical scenes.")
    videos = [a for a in result.assets if a.kind == "video"]
    if (len(videos) == 1 and result.music in ("", videos[0].path) and videos[0].audio_index >= 0
            and re.search(r"\b(?:keep|use|preserve) (?:the )?original (?:music|soundtrack)\b", result.prompt, re.I)):
        result.music = videos[0].path
        result.keep_source_audio = False
        result.notes.append("Using the original soundtrack continuously under the new shot order.")
    beats = Beats(())
    if result.music:
        progress(.73, "Analyzing music")
        track = next((asset for asset in result.assets if asset.path == result.music), None)
        track = track or tools.probe(Path(result.music), cancel)
        if track.audio_index < 0:
            raise StudioError("The selected music file has no usable audio.")
        if brief.synchronize:
            beats = analyze_music(tools, track, brief.target, cancel)
            note = (f"Detected {len(beats.positions)} music onsets for cut alignment."
                    if beats.positions else "Music onsets were too weak for beat alignment.")
            result.notes.append(note)
    if brief.finishing_requested:
        result.notes.append("MP4 supports preset looks, cuts and dips to black. Use Resolve for advanced effects or retiming.")
    if re.search(r"\b(?:captions?|subtitles?)\b", result.prompt, re.I) and not result.subtitle_model:
        result.notes.append("Select a local Whisper model for automatic subtitles.")
    progress(.91, f"Planning a {brief.preset.lower()} edit")
    result.clips = plan_shots(result, brief, readings, beats, cancel)
    placed = result.placements()
    duration = (placed[-1].start_frame + placed[-1].frames) / result.export.fps
    progress(1.0, f"Planned {len(result.clips)} shots · {duration:.2f}s")
    return result
