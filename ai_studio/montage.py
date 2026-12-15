"""Reorder short runs of related shots from a finished edit."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Event

from .analysis import Scene
from .media import check_cancel
from .project import Clip


@dataclass(frozen=True)
class Take:
    scene: Scene
    capacity: int
    preferred: int
    minimum: int


def _takes(scenes: list[Scene], fps: int, pace: float) -> list[Take]:
    # Long shots are scored in separate windows. Join only touching windows
    # with the same detected cut, never across a missing or rejected window.
    merged: list[Scene] = []
    for scene in sorted(scenes, key=lambda s: s.start):
        if (merged and scene.shot_start is not None and scene.shot_start == merged[-1].shot_start
                and abs(scene.start - merged[-1].end) < 1e-5):
            first = merged.pop()
            best = max((first, scene), key=lambda s: s.quality + .35 * s.motion)
            scene = replace(best, start=first.start, end=scene.end,
                            picture_fraction=max(first.picture_fraction, scene.picture_fraction))
        merged.append(scene)
    takes = []
    for s in merged:
        handle = 1.5 / (s.asset.fps or fps)
        start = s.start + handle if s.start > 0 else 0.
        end = s.end - handle if s.end < s.asset.duration else s.end
        capacity = min(60 * fps, int((end - start) * fps + 1e-6))
        if capacity < round(.60 * fps):
            continue
        # Give a moving action more room than a cutaway or a still.
        preferred = round(pace * (.62 + .60 * s.motion) * fps)
        # When a later window wins, preserve the build-up to the peak.
        if s.peak is not None and s.motion > .5 and s.peak - start > pace:
            preferred = max(preferred, round(min(1.8 * pace, s.peak - start + .55 * pace) * fps))
        preferred = min(capacity, preferred)
        minimum = min(preferred, max(round(.60 * fps), round(.55 * preferred)))
        takes.append(Take(replace(s, start=start, end=end), capacity, preferred, minimum))
    return takes


def _groups(takes: list[Take], fps: int) -> list[list[Take]]:
    groups: list[list[Take]] = []
    for take in takes:
        if groups and len(groups[-1]) < 4:
            previous = groups[-1][-1]
            a, b = previous.scene, take.scene
            gap = b.start - a.end
            handle = 3 / (a.asset.fps or fps)
            color_delta = max(abs(x - y) for x, y in zip(a.color, b.color))
            # A brief insert can introduce a longer action. A long take
            # followed by an insert generally starts a new sequence.
            similar = color_delta <= .18 or set(a.tags).intersection(b.tags)
            # Start a new run when photos give way to a moving sequence.
            still_run = len(groups[-1]) >= 2 and all(t.scene.motion < .05 for t in groups[-1])
            if (gap <= handle + 1e-5 and previous.capacity <= 4.5 * fps
                    and (previous.capacity < 1.2 * fps or take.capacity < 4.5 * fps)
                    and sum(t.preferred for t in groups[-1]) < 5 * fps
                    and similar and not (still_run and b.motion >= .2)
                    and abs(a.exposure - b.exposure) < .4):
                groups[-1].append(take)
                continue
        groups.append([take])
    return groups


def _timing(takes: list[Take], target: int, fps: int, beats: tuple[float, ...],
            cancel: Event | None) -> list[int]:
    """Fit the whole sequence, retaining a feasible off-beat path at every step."""
    marks = {round(t * fps) for t in beats}
    onsets = sorted(marks)
    minimum = [t.minimum for t in takes]
    stretch = target >= sum(t.preferred for t in takes)
    low = [t.preferred for t in takes] if stretch else minimum
    high = [t.capacity if stretch else t.preferred for t in takes]
    # Interpolate all lengths together, rounding cumulative endpoints only.
    # Integer arithmetic keeps even a shot with no slack exactly in bounds.
    remainder = target - sum(low)
    span = max(1, sum(high) - sum(low))
    numerator = 0
    costs = {0: 0.}
    parents = []
    for i, take in enumerate(takes):
        check_cancel(cancel)
        amount = low[i] * span + remainder * (high[i] - low[i])
        numerator += amount
        ideal = amount / span
        elapsed = numerator / span
        center = (numerator + span // 2) // span
        candidates = {center}
        if i < len(takes) - 1:
            radius = round(.5 * fps)
            for beat in onsets[bisect_left(onsets, center - radius):bisect_right(onsets, center + radius)]:
                candidates.update((beat - 1, beat, beat + 1))
        next_costs = {}
        links = {}
        for end in sorted(candidates):
            for start, cost in costs.items():
                length = end - start
                if not minimum[i] <= length <= take.capacity:
                    continue
                penalty = ((length - ideal) / fps) ** 2 + .5 * ((end - elapsed) / fps) ** 2
                if beats and i < len(takes) - 1 and end not in marks:
                    penalty += .20 if end - 1 not in marks and end + 1 not in marks else .03
                if cost + penalty < next_costs.get(end, float("inf")):
                    next_costs[end] = cost + penalty
                    links[end] = start
        parents.append(links)
        costs = next_costs
    end = target
    lengths = []
    for links in reversed(parents):
        start = links[end]
        lengths.append(end - start)
        end = start
    return lengths[::-1]


def plan_montage(scenes: list[Scene], score: Callable[[Scene], float], pace: float,
                 fps: int, target: int, beats: tuple[float, ...],
                 cancel: Event | None) -> list[Clip]:
    """Return an empty plan when the individual-shot planner is a better fit."""
    takes = _takes(scenes, fps, pace)
    if len(takes) < 8 or target < 8 * fps or sum(t.capacity for t in takes) < target:
        return []
    first, last = takes[0].scene, takes[-1].scene
    opening = [takes.pop(0)] if first.start == 0 and first.quality >= .65 else []
    closing = [takes.pop()] if last.end == last.asset.duration and last.quality >= .65 else []
    groups = _groups(takes, fps)

    def rank(group: list[Take]) -> float:
        return sum(score(t.scene) for t in group) / len(group) + .07 * (len(group) - 1)

    selected = []
    budget = target - sum(t.preferred for t in opening + closing)
    for group in sorted(groups, key=rank, reverse=True):
        if budget <= 0:
            break
        selected.append(group)
        budget -= sum(t.preferred for t in group)
    if len(selected) < 2:
        return []
    # Lead with well-exposed passages and save the strongest for the
    # last third. Never reverse shots inside a group.
    climax = selected.pop(0)
    selected.sort(key=lambda g: sum(t.scene.exposure for t in g) / len(g), reverse=True)
    selected.insert(max(1, round(len(selected) * .67)), climax)
    if all(a[0].scene.start < b[0].scene.start for a, b in zip(selected, selected[1:])):
        # If the ranking reproduced the source edit, change the opening
        # passage while keeping every setup with its follow-through.
        selected[0], selected[1] = selected[1], selected[0]
    sequence = opening + [t for group in selected for t in group] + closing
    for i, bookend in ((0, opening), (-1, closing)):
        if bookend:
            take = bookend[0]
            sequence[i] = replace(take, minimum=max(take.minimum, min(take.preferred, round(1.2 * fps))))
    if sum(t.minimum for t in sequence) > target:
        return []
    lengths = _timing(sequence, target, fps, beats, cancel)
    clips = []
    for take, frames in zip(sequence, lengths):
        s = take.scene
        duration = frames / fps
        start = s.start
        if closing and s == last:
            start = s.end - duration
        elif not (opening and s == first) and s.peak is not None:
            start = min(s.end - duration, max(s.start, s.peak - .5 * duration))
        clips.append(Clip(s.asset.path, round(start, 6), duration,
                          picture_fraction=s.picture_fraction,
                          reason=f"Sequence montage · quality {s.quality:.0%} · motion {s.motion:.0%}"))
    return clips
