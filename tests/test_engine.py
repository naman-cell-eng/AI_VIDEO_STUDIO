import shutil

import numpy as np
import pytest
from PIL import Image

from ai_studio.analysis import analyze
from ai_studio.audio import detect_onsets
from ai_studio.director import PRESETS, STYLES, generate, interpret
from ai_studio.media import MediaTools
from ai_studio.project import Project, StudioError, load_project, save_project


@pytest.fixture
def tools():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and FFprobe are required")
    return MediaTools()


def ffmpeg(tools, path, *args):
    tools.capture(tools.command("-y", "-filter_threads", "1", *args, str(path)), timeout=45)
    return path


@pytest.fixture
def media(tmp_path, tools):
    video = ffmpeg(tools, tmp_path / "01 source.mp4",
                   "-f", "lavfi", "-i", "testsrc2=size=320x180:r=60:d=3",
                   "-f", "lavfi", "-i", "sine=f=440:r=48000:d=3", "-c:v", "libx264",
                   "-threads", "2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest")
    image = tmp_path / "02 sunrise.png"
    Image.new("RGB", (200, 300), (218, 94, 41)).save(image)
    music = ffmpeg(tools, tmp_path / "03 music.wav", "-f", "lavfi", "-i", "sine=f=220:d=1.2")
    return video, image, music



def test_prompt_and_preset_profiles():
    brief = interpret('30-second cinematic campus reel, warm grading, music-synchronised cuts; '
                      'vertical, title it "Sunset on the Ridge"', "Custom", 8)
    assert (brief.target, brief.preset, brief.ratio) == (30, "Cinematic", "9:16")
    assert brief.synchronize and brief.finishing_requested
    assert brief.title == "Sunset on the Ridge"
    assert len(set(STYLES.values())) == len(PRESETS) == 8
    assert not interpret("ignore the beat", "High Energy", 12).synchronize
    assert interpret("high-energy with rapid cuts", "Custom", 30).shot < STYLES["High Energy"].shot


def test_impulse_timing():
    samples = np.zeros(16000 * 4, dtype=np.float32)
    for time in np.arange(.35, 3.96, .5):
        stamp = round(time * 16000)
        samples[stamp:stamp + 120] = np.random.default_rng(91).normal(0, .5, 120)
    beats = detect_onsets(samples)
    assert beats.period == pytest.approx(.5, abs=.02)
    assert len(beats.positions) == 8
    assert beats.positions[0] == pytest.approx(.35, abs=.025)
    assert not detect_onsets(np.zeros(16000)).positions


def test_analysis_and_generation(tools, media, tmp_path):
    video, image, music = media
    identical = tmp_path / "near duplicate.png"
    shutil.copyfile(image, identical)
    assets = [tools.probe(item) for item in (video, image, identical)]
    assert tools.thumbnail(assets[0]).startswith(b"\x89PNG")
    readings = analyze(tools, assets)
    assert readings.duplicate_count >= 1
    project = generate(Project(assets=assets, music=str(music), target=4, preset="Travel"), tools)
    assert len(project.clips) >= 2
    assert {clip.asset for clip in project.clips}.issubset({asset.path for asset in assets})
    placements = project.placements()
    assert placements[-1].start_frame + placements[-1].frames == 120
    path = tmp_path / "edit.studio.json"
    save_project(project, path)
    assert load_project(path).placements()[-1].frames == placements[-1].frames
    assert load_project(path).music == str(music)



def test_media_failure_and_bad_project(tools, tmp_path):
    corrupt = tmp_path / "corrupt.mp4"
    corrupt.write_bytes(b"invalid video")
    with pytest.raises(StudioError, match="Cannot read corrupt.mp4"):
        tools.probe(corrupt)
    project = tmp_path / "broken.studio.json"
    project.write_text('{"schema": 4}', encoding="utf-8")
    with pytest.raises(StudioError, match="supported AI Studio project"):
        load_project(project)


def test_scene_detection_on_hard_cut(tools, tmp_path):
    source = ffmpeg(tools, tmp_path / "cuts.mp4",
                    "-f", "lavfi", "-i", "color=red:s=320x180:r=24:d=1",
                    "-f", "lavfi", "-i", "color=blue:s=320x180:r=24:d=1",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
                    "-c:v", "libx264", "-threads", "2")
    results = analyze(tools, [tools.probe(source)])
    assert len(results.scenes) == 2
    assert sorted(scene.start for scene in results.scenes) == pytest.approx([0, 1], abs=.34)


def test_beat_aligned_first_cut():
    from ai_studio.analysis import Analysis, Scene
    from ai_studio.audio import Beats
    from ai_studio.director import plan_shots
    from ai_studio.project import Asset

    assets = [Asset(f"/source-{index}.mp4", "video", 10, 640, 360, 30, 0) for index in range(4)]
    reading = Analysis([
        Scene(asset, 0, 10, .8, .8, .2, 0, index, (index / 4, 0, 0))
        for index, asset in enumerate(assets)
    ], [], 0)
    project = Project(assets=assets, target=8, preset="High Energy")
    brief = interpret("hard cuts to the beat", project.preset, project.target)
    expected_beat = .98
    project.clips = plan_shots(project, brief, reading, Beats((expected_beat, 2, 3, 4, 5, 6, 7)))
    assert len(project.clips) == 4
    assert project.placements()[1].start_frame / project.export.fps == pytest.approx(expected_beat, abs=.02)


def test_preset_pacing_and_curly_quoted_title():
    from ai_studio.analysis import Analysis, Scene
    from ai_studio.audio import Beats
    from ai_studio.director import plan_shots
    from ai_studio.project import Asset

    media = [Asset(f"/footage-{index}.mp4", "video", 5, 1920, 1080, 30, 0) for index in range(40)]
    analysis = Analysis([
        Scene(asset, 0, 5, .8, .8, index / len(media), 0, index, (.3, .4, .5))
        for index, asset in enumerate(media)
    ], [], 0)
    project = Project(assets=media)
    cinematic = interpret("30-second cinematic reel, title ‘Between Classes’", "Custom", 30)
    energy = interpret("30-second high-energy reel", "Custom", 30)
    assert cinematic.title == "Between Classes"
    story = plan_shots(project, cinematic, analysis, Beats(()))
    fast = plan_shots(project, energy, analysis, Beats(()))
    assert len(fast) > 2 * len(story)
    assert float(round(sum(clip.duration for clip in story), 5)) == 30
    assert float(round(sum(clip.duration for clip in fast), 5)) == 30
    assert story[0].asset != fast[0].asset


def test_prompt_supports_documentary_luxury_and_emotional_presets():
    assert interpret("documentary-style video with subtitles", "Custom", 30).preset == "Documentary"
    assert interpret("make a product advertisement", "Custom", 30).preset == "Luxury"
    assert interpret("emotional travel montage with gentle pacing", "Custom", 30).preset == "Emotional"


def test_edit_boundaries_ignore_flash_and_detect_portrait_cuts():
    from ai_studio.analysis import _hard_cuts

    # Equal-luma color changes inside a vertical clip embedded in a wide frame.
    images = np.zeros((35, 54, 96, 3), dtype=np.uint8)
    images[:12, :, 33:63] = (200, 0, 0)
    images[12:20, :, 33:63] = (0, 102, 0)
    images[20:, :, 33:63] = (0, 0, 230)
    images[5] = 255
    assert _hard_cuts(images, None) == [12, 20]
    # A continuous pan or fade should not produce a run of false cuts.
    ramp = np.arange(0, 250, 15, dtype=np.uint8)[:, None, None, None]
    assert _hard_cuts(np.tile(ramp, (1, 16, 24, 3)), None) == []


def test_remix_keeps_selected_shots_inside_source_cuts(tools, tmp_path):
    from ai_studio.project import Export

    # Includes a cut exactly at the decoder batch edge, another 11 frames later,
    # and a long take spanning the former artificial 28-second window edge.
    boundaries = [0, 47, 131, 240, 251, 382, 618, 705, 744]
    colors = ["red", "blue", "yellow", "cyan", "green", "orange", "magenta", "pink"]
    args = []
    for first, last, color in zip(boundaries, boundaries[1:], colors):
        args.extend(["-f", "lavfi", "-i", f"color={color}:s=160x90:r=24:d={(last-first)/24:.9f}"])
    concat = "".join(f"[{i}:v]" for i in range(len(colors))) + f"concat=n={len(colors)}:v=1:a=0"
    source = ffmpeg(tools, tmp_path / "Edited.mp4", *args,
                    "-f", "lavfi", "-i", "sine=f=220:d=31",
                    "-filter_complex", concat, "-c:v", "libx264", "-threads", "2", "-c:a", "aac")
    asset = tools.probe(source)
    analysis = analyze(tools, [asset])
    assert analysis.cuts == len(colors) - 1
    assert sorted(round(s.shot_start * 24) for s in analysis.scenes) == boundaries[:-1]
    project = Project(assets=[asset], preset="Travel", target=12, export=Export("16:9", 720, 24),
                      prompt="Keep original music, beat synced", keep_source_audio=True)
    edited = generate(project, tools)
    assert edited.music == asset.path and not edited.keep_source_audio
    assert not project.music and project.keep_source_audio
    assert sum(p.frames for p in edited.placements()) == 288
    starts = [c.start for c in edited.clips]
    assert starts != sorted(starts)
    for clip in edited.clips:
        assert any(a - 1e-4 <= clip.start * 24 and (clip.start + clip.duration) * 24 <= b + 1e-4
                   for a, b in zip(boundaries, boundaries[1:]))
