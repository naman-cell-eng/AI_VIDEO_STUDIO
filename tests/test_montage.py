from dataclasses import asdict, replace

import pytest

from ai_studio.analysis import Analysis, Scene
from ai_studio.audio import Beats
from ai_studio.director import interpret, plan_shots
from ai_studio.montage import Take, _groups, _takes, _timing
from ai_studio.project import Asset, Clip, Export, Project, StudioError, from_dict


def scene(start, end, *, motion=.3, light=.8):
    asset = Asset("edit.mp4", "video", 30, 1280, 720, 24, video_index=0)
    return Scene(asset, start, end, .9, light, motion, 0., 0, (light,) * 3,
                 peak=(start + end) / 2, shot_start=start)


def test_merge_preserves_lead_in_but_never_bridges_missing_material():
    opening = scene(0, 3)
    peak = replace(scene(3, 7, motion=.95), shot_start=0, peak=5.)
    gap = replace(scene(9, 11), shot_start=0)
    next_cut = scene(11, 14)
    takes = _takes([gap, peak, next_cut, opening], 24, 3.6)
    assert len(takes) == 3
    assert takes[0].scene.start == 0 and takes[0].scene.peak == 5
    assert takes[0].preferred > 4 * 24
    assert takes[0].scene.end < 7 and takes[1].scene.start > 9
    assert takes[1].scene.end < 11 < takes[2].scene.start
    assert _groups(takes, 24) == [[takes[0]], [takes[1], takes[2]]]


@pytest.mark.parametrize("fps", [24, 25, 30, 48, 50, 60])
def test_sequence_invariants(fps):
    intervals = [0, 1, 3, 5, 7, 8, 14, 17, 20, 22, 25, 29, 30]
    shots = [scene(a, b, light=.9 if a in (7, 8) else .7, motion=.95 if a == 8 else .2)
             for a, b in zip(intervals, intervals[1:])]
    project = Project(assets=[shots[0].asset], export=Export("16:9", 720, fps))
    analysis = Analysis(shots[::-1], [], 0, len(shots) - 1)
    beats = Beats(tuple(i * .43 for i in range(45)))
    brief = interpret("beat synced", "Cinematic", 19)
    project.clips = plan_shots(project, brief, analysis, beats)
    assert all("Sequence montage" in c.reason for c in project.clips)
    assert sum(c.frames for c in project.placements()) == 19 * fps
    assert project.clips[0].start == 0
    last = project.clips[-1]
    assert last.start + last.duration == pytest.approx(30)
    ids = [next(s.start for s in shots if c.start >= s.start and c.start + c.duration <= s.end + 1e-6)
           for c in project.clips]
    assert len(ids) == len(set(ids))
    assert ids.index(8) == ids.index(7) + 1
    assert ids != sorted(ids)
    assert plan_shots(project, replace(brief, synchronize=False), analysis, beats) == plan_shots(
        project, brief, analysis, Beats(()))


def test_global_timing_honors_beats_exact_capacity_and_short_tail():
    shot = scene(0, 4)
    takes = [Take(shot, 80, 60, 32), Take(shot, 48, 48, 48), Take(shot, 64, 60, 30)]
    assert _timing(takes, 168, 24, (2.375, 4.375), None) == [57, 48, 63]
    for target in range(110, 193):
        lengths = _timing(takes, target, 24, (1., 2., 3., 4.25, 6.), None)
        assert sum(lengths) == target
        assert all(t.minimum <= n <= t.capacity for t, n in zip(takes, lengths))


def test_saved_picture_width_and_legacy_project():
    asset = scene(0, 3).asset
    data = asdict(Project(assets=[asset], clips=[Clip(asset.path, 0, 3, picture_fraction=.32)]))
    assert from_dict(data).clips[0].picture_fraction == .32
    del data["clips"][0]["picture_fraction"]
    assert from_dict(data).clips[0].picture_fraction == 1
    data["clips"][0]["picture_fraction"] = 2
    with pytest.raises(StudioError):
        from_dict(data)
