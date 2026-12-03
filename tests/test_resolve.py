import hashlib
import shutil
import wave
from fractions import Fraction
from pathlib import Path
from threading import Event
from xml.etree import ElementTree as ET

import numpy as np
import pytest
from PIL import Image

from ai_studio.cli import main
from ai_studio.media import MediaTools
from ai_studio.project import Cancelled, Clip, Export, Project, StudioError, load_project
from ai_studio.resolve import export_resolve
from ai_studio.timeline import timecode_origin


@pytest.fixture
def tools():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and FFprobe are required")
    return MediaTools()


def _seconds(value):
    return Fraction(value.removesuffix("s"))


def _clip(tools, path, input_filter, rate, *, timecode=""):
    command = tools.command("-y", "-filter_threads", "1", "-f", "lavfi", "-i", input_filter,
                            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-r", rate,
                            "-t", "4.8", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-threads", "2",
                            "-c:a", "aac")
    if timecode:
        command += ["-timecode", timecode]
    tools.capture([*command, str(path)], timeout=35)
    return path


def _pulse_track(path):
    sample_rate = 16000
    waveform = np.zeros(sample_rate * 8, dtype=np.int16)
    pulse = np.random.default_rng(7).integers(-21000, 21000, 160, dtype=np.int16)
    for step in range(16):
        position = round((.24 + step / 2) * sample_rate)
        waveform[position:position + len(pulse)] = pulse
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        handle.writeframes(waveform.astype("<i2").tobytes())


def test_cli_exports_30_second_resolve_reel(tools, tmp_path, capsys):
    footage = tmp_path / "Footage with spaces"
    footage.mkdir()
    colours = ("indigo", "coral", "teal", "gold", "dodgerblue", "olive")
    for index, colour in enumerate(colours):
        rate = ("24", "25", "30000/1001")[index % 3]
        _clip(tools, footage / f"{index} & footage.mp4",
              f"color={colour}:s=320x180:r={rate},drawgrid=w={24 + index * 3}:h=19:t=2:c=white@.2",
              rate, timecode="01:00:00;00" if index == 2 else "")
    first_still = footage / "Poster #1.png"
    second_still = footage / "Café & view.png"
    Image.new("RGB", (360, 640), (195, 47, 121)).save(first_still)
    Image.new("RGB", (300, 200), (9, 180, 188)).save(second_still)
    music = tmp_path / "Beat track.wav"
    _pulse_track(music)
    originals = {path: hashlib.sha256(path.read_bytes()).digest() for path in [*footage.iterdir(), music]}
    output = tmp_path / "First reel.fcpxml"
    native = tmp_path / "First reel.studio.json"
    assert main(["resolve", str(footage), "--music", str(music), "--output", str(output),
                 "--project", str(native), "--preset", "Cinematic", "--quiet",
                 "--prompt", '30-second cinematic reel, 9:16, beat synced, title "Mixed & ready"']) == 0
    logs = capsys.readouterr()
    assert "30.000s" in logs.out
    assert "music onsets" in logs.err

    root = ET.parse(output).getroot()
    assert root.attrib["version"] == "1.10"
    assert root.find("./library/event/project").attrib["name"] == "Mixed & ready"
    sequence = root.find(".//sequence")
    fmt = root.find("./resources/format[@id='r1']")
    spine = sequence.findall("./spine/asset-clip")
    assert _seconds(sequence.attrib["duration"]) == 30
    assert (fmt.attrib["width"], fmt.attrib["height"], fmt.attrib["frameDuration"]) == ("1080", "1920", "1/30s")
    assert len(spine) >= 7
    position = Fraction(0)
    beat_cuts = 0
    for item in spine:
        assert _seconds(item.attrib["offset"]) == position
        assert position * 30 == int(position * 30)
        if position and abs(round((float(position) - .24) * 2) / 2 + .24 - float(position)) <= .045:
            beat_cuts += 1
        position += _seconds(item.attrib["duration"])
    assert position == 30
    assert beat_cuts >= 3
    resources = {item.attrib["id"]: item for item in root.findall("./resources/asset")}
    used_uris = {resources[item.attrib["ref"]].find("media-rep").attrib["src"] for item in spine}
    assert used_uris.issubset({path.as_uri() for path in footage.iterdir()})
    assert first_still.as_uri() in used_uris or second_still.as_uri() in used_uris
    assert all(item.attrib["srcEnable"] == "video" for item in spine if item.attrib["name"].endswith(".mp4"))
    connected = spine[0].find("asset-clip")
    assert connected.attrib["lane"] == "-1" and connected.attrib["audioRole"] == "music"
    assert connected.attrib["offset"] == spine[0].attrib["start"]
    assert _seconds(connected.attrib["duration"]) == 30
    soundtrack = tmp_path / "First reel-music.wav"
    audio = tools.probe(soundtrack)
    assert (audio.duration, audio.audio_rate, audio.audio_channels) == (30, 48000, 2)
    assert resources[connected.attrib["ref"]].find("media-rep").attrib["src"] == soundtrack.as_uri()
    assert all(c.speed == 1 and c.overlap == 0 for c in load_project(native).clips)
    assert all(hashlib.sha256(path.read_bytes()).digest() == digest for path, digest in originals.items())


def test_existing_overlaps_and_source_timecode(tools, tmp_path):
    source = _clip(tools, tmp_path / "clip & name.mp4", "testsrc2=s=320x180:r=30000/1001", "30000/1001",
                   timecode="01:00:00;00")
    media = tools.probe(source)
    project = Project(assets=[media], export=Export(fps=30),
                      clips=[Clip(media.path, .5, 2), Clip(media.path, 2.3, 2, transition="fade", overlap=.4)])
    output = tmp_path / "timeline.fcpxml"
    result = export_resolve(project, output, tools)
    root = ET.parse(output).getroot()
    positions = root.findall(".//spine/asset-clip")
    assert result.frames == 108 and result.soundtrack is None
    assert [p.get("offset") for p in positions] == ["0s", "9/5s"]
    assert [p.get("duration") for p in positions] == ["9/5s", "9/5s"]
    assert media.timecode == "01:00:00;00"
    assert media.frame_rate == "30000/1001"
    origin = timecode_origin(media.timecode, Fraction(30000, 1001))
    assert _seconds(root.find("./resources/asset").get("start")) == origin
    assert _seconds(positions[0].get("start")) == origin + Fraction(15 * 1001, 30000)
    assert positions[0].get("srcEnable") is None
    with pytest.raises(StudioError, match="already exists"):
        export_resolve(project, output, tools)
    project.clips[0].speed = .7
    with pytest.raises(StudioError, match="straight-speed"):
        export_resolve(project, tmp_path / "retimed.fcpxml", tools)


def test_insufficient_footage_and_cancellation(tools, tmp_path, capsys):
    image = tmp_path / "single.png"
    Image.new("RGB", (320, 180), (23, 45, 67)).save(image)
    output = tmp_path / "too little.fcpxml"
    assert main(["resolve", str(image), "--output", str(output), "--quiet"]) == 1
    assert "more distinct usable footage" in capsys.readouterr().err
    assert not output.exists()
    music = tmp_path / "original.wav"
    _pulse_track(music)
    asset = tools.probe(image)
    project = Project(assets=[asset], music=str(music), clips=[Clip(asset.path, 0, 2)])
    cancelled = Event()
    with pytest.raises(Cancelled):
        export_resolve(project, output, tools, cancel=cancelled,
                       progress=lambda *_: cancelled.set())
    assert not output.exists()
    assert not (tmp_path / "too little-music.wav").exists()
    assert not list(tmp_path.glob(".studio-resolve-*"))


def test_legacy_project_reuses_cuts_without_standalone_settings(tmp_path):
    import json

    path = tmp_path / "legacy.studio.json"
    source = str(tmp_path / "source.mp4")
    path.write_text(json.dumps({
        "schema": 1,
        "assets": [{"path": source, "kind": "video", "width": 640, "height": 360,
                    "duration": 7, "video_index": 0}],
        "clips": [{"asset": source, "start": 1, "duration": 2, "grade": "warm", "zoom": .1}],
        "export": {"ratio": "16:9", "resolution": 1080, "fps": 30, "quality": "High", "encoder": "NVIDIA"},
        "subtitle_model": "legacy model", "normalize": True, "source_volume": .85,
    }), encoding="utf-8")
    project = load_project(path)
    assert [(shot.clip.start, shot.frames) for shot in project.placements()] == [(1, 60)]
    assert project.export.dimensions() == (1920, 1080)


def test_compatibility_export_reuses_cut_and_music_without_filenames_colliding(tools, tmp_path):
    source = _clip(tools, tmp_path / "Campus & corridor #4.mp4", "testsrc2=s=320x180:r=30000/1001", "30000/1001",
                   timecode="01:00:00;00")
    still = tmp_path / "Train station.png"
    music = tmp_path / "Beat.wav"
    Image.new("RGB", (400, 320), (231, 135, 87)).save(still)
    _pulse_track(music)
    video, photo = [tools.probe(path) for path in (source, still)]
    project = Project(name="Campus", assets=[video, photo], music=str(music),
                      clips=[Clip(video.path, .6, 2), Clip(photo.path, 0, 3), Clip(video.path, 2.7, 1)],
                      keep_source_audio=True)
    modern = export_resolve(project, tmp_path / "Campus.fcpxml", tools)
    result = export_resolve(project, tmp_path / "Campus.xml", tools)
    assert modern.frames == result.frames == 180
    assert modern.soundtrack.is_file() and result.soundtrack.is_file()
    assert modern.soundtrack != result.soundtrack
    assert tools.probe(result.soundtrack).duration == 6
    root = ET.parse(result.path).getroot()
    assert root.tag == "xmeml" and root.get("version") == "5"
    seq = root.find("sequence")
    assert seq.findtext("duration") == "180"
    assert seq.findtext("media/video/format/samplecharacteristics/width") == "1080"
    assert seq.findtext("media/video/format/samplecharacteristics/height") == "1920"
    pictures = seq.findall("media/video/track/clipitem")
    assert len(pictures) == 3
    assert [int(clip.findtext("start")) for clip in pictures] == [0, 60, 150]
    assert [int(clip.findtext("end")) for clip in pictures] == [60, 150, 180]
    first, second, third = pictures
    assert first.findtext("in") == "18"
    assert first.findtext("out") == "78"
    assert first.findtext("rate/ntsc") == "TRUE"
    assert first.findtext("file/timecode/frame") == "107892"
    assert first.findtext("file/pathurl").endswith("/Campus%20%26%20corridor%20%234.mp4")
    assert second.findtext("stillframe") == "TRUE"
    assert third.find("file").get("id") == first.find("file").get("id")
    assert third.find("file/pathurl") is None
    assert first.findtext("link/mediatype") == "video"
    channels = seq.findall("media/audio/track")
    assert len(channels) == 4
    assert [t.findtext("clipitem/sourcetrack/trackindex") for t in channels[:2]] == ["1", "2"]
    assert [t.findtext("clipitem/end") for t in channels[:2]] == ["180", "180"]
    assert all(len(track.findall("clipitem")) == 2 for track in channels[2:])


def test_resolve_demo_and_diagnostics(tools, tmp_path, capsys):
    from ai_studio.resolve_diagnostics import check_timeline

    output = tmp_path / "Trial reel"
    assert main(["resolve-demo", str(output), "--quiet"]) == 0
    assert "Import this timeline in Resolve" in capsys.readouterr().out
    timeline = output / "Resolve import test.xml"
    check = check_timeline(timeline)
    assert not check.problems
    assert (check.duration, check.fps, check.width, check.height) == (30, 30, 1080, 1920)
    assert check.pictures >= 6
    assert all(path.parent == output for path in check.files)
    assert main(["check-resolve", str(timeline)]) == 0
    assert "30.000s" in capsys.readouterr().out
    assert main(["check-resolve", str(timeline), "--probe"]) == 0
    report = capsys.readouterr().out
    assert "h264, yuv420p" in report and "48000 Hz, 2 channels, 30.000s" in report
    # A bad video can still have a valid existing path in the XML.
    corrupt = next(path for path in check.files if path.suffix == ".mp4")
    corrupt.write_bytes(b"not a media file")
    assert main(["check-resolve", str(timeline), "--probe"]) == 1
    assert "Cannot probe media" in capsys.readouterr().out
    assert main(["resolve-demo", str(output), "--quiet"]) == 1
    assert "already exists" in capsys.readouterr().err
    missing = check.files[0]
    missing.unlink()
    assert main(["check-resolve", str(timeline)]) == 1
    assert "Missing media" in capsys.readouterr().out


def test_diagnostics_reject_incomplete_xml(tmp_path, capsys):
    invalid = tmp_path / "incomplete.fcpxml"
    invalid.write_text("<fcpxml>", encoding="utf-8")
    assert main(["check-resolve", str(invalid)]) == 1
    assert "Cannot inspect" in capsys.readouterr().err


def test_optional_subtitle_sidecar_is_synchronized_with_cut(tools, tmp_path, monkeypatch):
    from ai_studio.captions import Caption, SPEECH_RATE

    video = tmp_path / "Speech.mp4"
    tools.capture(tools.command("-filter_threads", "1", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30",
                                "-f", "lavfi", "-i", "sine=f=220:r=16000",
                                "-t", "3", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-threads", "2",
                                "-c:a", "aac", str(video)))
    still = tmp_path / "Title card.png"
    Image.new("RGB", (320, 180), (13, 30, 42)).save(still)
    picture, photo = tools.probe(video), tools.probe(still)
    project = Project(assets=[picture, photo], subtitle_model=str(tmp_path / "model"),
                      clips=[Clip(photo.path, 0, .8), Clip(picture.path, .5, 1.5), Clip(photo.path, 0, .5)])

    def stub(model_path, audio_path, cancel):
        assert model_path.name == "model"
        with wave.open(str(audio_path), "rb") as audio:
            assert audio.getframerate() == SPEECH_RATE
            assert audio.getnframes() == 44800
            first = audio.readframes(12800)
            speech = audio.readframes(24000)
            ending = audio.readframes(8000)
            assert not any(first) and any(speech) and not any(ending)
        yield Caption(.8, 1.8, "   First line   ")
        yield Caption(1.75, 2.95, "Second line")
        yield Caption(3, 4, "Outside the timeline")

    monkeypatch.setattr("ai_studio.captions.transcribe", stub)
    result = export_resolve(project, tmp_path / "Speech reel.xml", tools)
    assert result.captions
    assert result.captions.read_text(encoding="utf-8") == (
        "1\n00:00:00,800 --> 00:00:01,800\nFirst line\n\n"
        "2\n00:00:01,800 --> 00:00:02,800\nSecond line\n\n"
    )
    assert "Generated 2 subtitle cues" in " ".join(result.notes)
    assert result.path.is_file()


def test_missing_optional_caption_model_still_exports_timeline(tools, tmp_path):
    source = _clip(tools, tmp_path / "Clip.mp4", "testsrc2=s=320x180:r=30", "30")
    asset = tools.probe(source)
    project = Project(assets=[asset], clips=[Clip(asset.path, 0, 2)],
                      subtitle_model=str(tmp_path / "missing-model"))
    result = export_resolve(project, tmp_path / "without model.xml", tools)
    assert result.path.is_file()
    assert result.captions is None
    assert "Subtitles skipped" in " ".join(result.notes)


def test_prepared_media_preserves_continuity_and_originals(tools, tmp_path):
    from ai_studio.resolve_diagnostics import check_timeline

    footage = tmp_path / "Incompatible input.mkv"
    tools.capture(tools.command("-filter_threads", "1", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=8",
                                "-c:v", "ffv1", "-threads", "2", str(footage)), timeout=35)
    photo = tmp_path / "Photo needing conversion.webp"
    Image.new("RGB", (240, 320), (120, 60, 220)).save(photo)
    supported = _clip(tools, tmp_path / "Supported original.mp4", "testsrc2=s=320x180:r=30", "30")
    assets = [tools.probe(path) for path in (footage, photo, supported)]
    # The source snaps 3.417s to 3.400s at 25 fps. Snapping the raw request at
    # 30 fps instead would put the first in-point one frame late in the copy.
    track = [Clip(assets[0].path, 3.417, 1.5), Clip(assets[1].path, 0, 1.0),
             Clip(assets[0].path, 5.4, .8), Clip(assets[2].path, .2, 1.2)]
    project = Project(name="Compatibility", assets=assets, clips=track, prepare_media=True)
    hashes = {path: hashlib.sha256(path.read_bytes()).digest() for path in (footage, photo, supported)}

    output = tmp_path / "Prepared.xml"
    result = export_resolve(project, output, tools)
    assert result.media_folder == tmp_path / "Prepared-resolve-media"
    copies = sorted(result.media_folder.iterdir())
    assert [path.name for path in copies] == ["Media-001.mp4", "Media-002.png"]
    derivative = tools.probe(copies[0])
    assert (derivative.video_codec, derivative.pixel_format, derivative.fps) == ("h264", "yuv420p", 30)
    assert derivative.duration == pytest.approx(4.8, abs=.035)
    check = check_timeline(output)
    assert check.duration == Fraction(9, 2)
    assert check.pictures == 4
    assert set(check.files) == {*copies, supported}
    assert not check.problems
    clips = ET.parse(output).findall(".//video/track/clipitem")
    assert [int(clip.findtext("start")) for clip in clips] == [0, 45, 75, 99]
    assert int(clips[0].findtext("in")) == 30
    assert int(clips[2].findtext("in")) == 90
    assert all(hashlib.sha256(path.read_bytes()).digest() == digest for path, digest in hashes.items())

    occupied = tmp_path / "Occupied-resolve-media"
    occupied.mkdir()
    existing = occupied / "user notes.txt"
    existing.write_text("Keep me", encoding="utf-8")
    with pytest.raises(StudioError, match="already exists"):
        export_resolve(project, tmp_path / "Occupied.xml", tools)
    assert existing.read_text(encoding="utf-8") == "Keep me"
    assert not (tmp_path / "Occupied.xml").exists()
