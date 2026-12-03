import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from ai_studio.analysis import analyze
from ai_studio.audio import detect_onsets
from ai_studio.director import PRESETS, STYLES, generate, interpret
from ai_studio.media import MediaTools
from ai_studio.project import Clip, Export, Project, StudioError, load_project, save_project
from ai_studio.render import pieces, render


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


def metadata(tools, path):
    return json.loads(tools.capture([tools.ffprobe, "-v", "error", "-show_streams",
                                     "-show_format", "-of", "json", str(path)]))


def test_prompt_and_preset_profiles():
    brief = interpret('30-second cinematic travel reel, dramatic transitions, warm grading, smooth slow '
                      'motion and music-synchronised cuts; vertical, title "Sunset on the Ridge"',
                      "Custom", 8)
    assert (brief.target, brief.preset, brief.grade, brief.ratio) == (30, "Travel", "warm", "9:16")
    assert brief.transitions == ("fadeblack", "cut", "zoomin")
    assert brief.synchronize and brief.speed == .65
    assert brief.title == "Sunset on the Ridge"
    assert len(set(STYLES.values())) == len(PRESETS) == 12
    assert interpret("no slow motion, no transitions", "Sports", 12).speed == 1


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


def test_cpu_render_with_transition_music_ramp_and_title(tools, media, tmp_path):
    video, image, music = media
    before = {path: hashlib.sha256(path.read_bytes()).digest() for path in media}
    assets = [tools.probe(path) for path in (video, image)]
    project = Project(assets=assets, music=str(music), title="A 100% sunrise: the sky's glow",
                      export=Export("9:16", 720, 24, "Standard", "CPU"))
    project.clips = [
        Clip(assets[0].path, .2, 1.5, .8, "warm", ramp=True, zoom=.045, stabilize=True),
        Clip(assets[1].path, 0, 1.5, grade="vivid", transition="fade", overlap=.25, zoom=.12),
    ]
    assert [p.frames for p in pieces(project.placements())] == [30, 6, 30]
    output = tmp_path / "delivery.mp4"
    result = render(project, output, tools)
    assert result.duration == 2.75
    streams = metadata(tools, output)["streams"]
    assert (streams[0]["width"], streams[0]["height"], int(streams[0]["nb_frames"])) == (720, 1280, 66)
    assert streams[1]["codec_name"] == "aac"
    assert float(streams[1]["duration"]) == pytest.approx(2.75, abs=.035)
    assert all(hashlib.sha256(path.read_bytes()).digest() == digest for path, digest in before.items())
    with pytest.raises(StudioError, match="already exists"):
        render(project, output, tools)
    with pytest.raises(StudioError, match="source file"):
        render(project, video, tools)
    assert not list(tmp_path.glob(".studio-render-*"))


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
    from ai_studio.director import _build
    from ai_studio.project import Asset

    assets = [Asset(f"/source-{index}.mp4", "video", 10, 640, 360, 30, 0) for index in range(4)]
    reading = Analysis([
        Scene(asset, 0, 10, .8, .8, .2, 0, (.5, .5), (.5, .5), index, (index / 4, 0, 0))
        for index, asset in enumerate(assets)
    ], [], 0)
    project = Project(assets=assets, target=8, preset="High Energy")
    brief = interpret("hard cuts to the beat", project.preset, project.target)
    expected_beat = .98
    project.clips = _build(project, brief, reading, Beats((expected_beat, 2, 3, 4, 5, 6, 7)), None)
    assert len(project.clips) == 4
    assert project.placements()[1].start_frame / project.export.fps == pytest.approx(expected_beat, abs=.02)


def test_short_4k_export_lut_and_cpu_fallback(tools, tmp_path):
    image = tmp_path / "Red.png"
    Image.new("RGB", (640, 360), (220, 30, 30)).save(image)
    lut = tmp_path / "Swap red and blue.cube"
    lut.write_text("LUT_3D_SIZE 2\n" + "\n".join(
        f"{blue} {green} {red}" for blue in range(2) for green in range(2) for red in range(2)
    ) + "\n", encoding="ascii")
    source = tools.probe(image)
    project = Project(assets=[source], clips=[Clip(source.path, 0, .17)], lut=str(lut),
                      export=Export("16:9", 2160, 24, "Standard", "NVIDIA"))
    # Exercise the fallback path independently of the runner's physical hardware.
    tools._nvenc = False
    outcome = render(project, tmp_path / "2160p.mp4", tools)
    streams = metadata(tools, outcome.path)["streams"]
    assert outcome.encoder == "libx264"
    assert (streams[0]["width"], streams[0]["height"], int(streams[0]["nb_frames"])) == (3840, 2160, 4)
    pixels = tools.capture(tools.command(*tools.input(str(outcome.path)), "-vf", "scale=2:2",
                                        "-frames:v", "1", "-threads", "1",
                                        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"))
    assert pixels[2] > pixels[0] + 120


def test_cancellation_and_subtitle_mux(tools, media, tmp_path, monkeypatch):
    from threading import Event

    from ai_studio.project import Cancelled

    image = tmp_path / "Still.png"
    Image.new("RGB", (320, 180), (93, 110, 172)).save(image)
    source = tools.probe(image)
    project = Project(assets=[source], clips=[Clip(source.path, 0, .75)],
                      export=Export("1:1", 720, 30, "Standard", "CPU"))
    cancel = Event()
    cancelled = tmp_path / "cancelled.mp4"

    def stop_on_progress(fraction, status):
        cancel.set()

    with pytest.raises(Cancelled):
        render(project, cancelled, tools, progress=stop_on_progress, cancel=cancel)
    assert not cancelled.exists()
    assert not list(tmp_path.glob(".studio-render-*"))
    assert project.placements()

    model = tmp_path / "test-local-model"
    model.mkdir()
    audio_source = tools.probe(media[0])
    project.assets.append(audio_source)
    project.clips = [Clip(audio_source.path, .1, .75)]
    project.subtitle_model = str(model)

    def stub(model_path, waveform, destination, cancel):
        assert model_path == str(model)
        assert waveform.read_bytes().startswith(b"RIFF")
        destination.write_text("1\n00:00:00,000 --> 00:00:00,600\nTest caption\n", encoding="utf-8")
        return True

    monkeypatch.setattr("ai_studio.render.transcribe", stub)
    outcome = render(project, tmp_path / "subtitle-track.mp4", tools)
    assert outcome.subtitles
    assert any(stream["codec_name"] == "mov_text" for stream in metadata(tools, outcome.path)["streams"])
