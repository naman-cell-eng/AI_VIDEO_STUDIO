import json
import shutil
import wave
from fractions import Fraction
from threading import Event
from xml.etree import ElementTree as ET

import numpy as np
import pytest
from PIL import Image

from ai_studio.captions import Caption
from ai_studio.cli import main
from ai_studio.delivery import DeliveryOptions, render_mp4
from ai_studio.media import MediaTools
from ai_studio.project import Cancelled, Clip, Export, Project, StudioError, save_project
from ai_studio.resolve import export_resolve


@pytest.fixture
def tools():
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and FFprobe are required")
    return MediaTools()


def _probe(tools, output, *options):
    return json.loads(tools.capture([tools.ffprobe, "-v", "error", *options, "-of", "json", str(output)]))


def _music(path):
    rate = 48000
    time = np.arange(rate // 2) / rate
    signal = np.where((time >= .10) & (time < .20), np.sin(2 * np.pi * 1370 * time) * 9000, 0)
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        handle.writeframes(signal.astype("<i2").tobytes())


def _level(samples, at, freq):
    window = samples[round(at * 48000):round((at + .05) * 48000)]
    basis = np.exp(-2j * np.pi * freq * np.arange(len(window)) / 48000)
    return abs(window @ basis) / len(window)


def test_cli_mp4_matches_resolve_cuts_and_loops_the_soundtrack(tools, tmp_path, capsys, monkeypatch):
    video = tmp_path / "Camera & audio.mov"
    tools.capture(tools.command(
        "-filter_threads", "1", "-f", "lavfi", "-i",
        "color=red:s=320x180:r=25:d=2,drawbox=c=lime:t=fill:enable='gte(t,0.84)'",
        "-f", "lavfi", "-i", "sine=f=430:r=48000:d=0.65",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "2",
        "-c:a", "pcm_s16le", "-timecode", "01:00:00:00", str(video),
    ))
    image = tmp_path / "Café blue.png"
    Image.new("RGB", (120, 200), (0, 0, 255)).save(image)
    music = tmp_path / "Pulse.wav"
    _music(music)
    camera, still = (tools.probe(path) for path in (video, image))
    project = Project(assets=[camera, still], music=str(music), keep_source_audio=True, music_volume=.7,
                      subtitle_model=str(tmp_path / "local-model"), export=Export("9:16", 720, 24),
                      clips=[Clip(camera.path, .4, 13 / 24), Clip(still.path, 0, 11 / 24),
                             Clip(camera.path, .92, 15 / 24)])
    monkeypatch.setattr("ai_studio.captions.transcribe", lambda *_: [Caption(.02, .21, "Test caption")])
    resolve = export_resolve(project, tmp_path / "Cut.xml", tools)
    assert resolve.frames == 39
    items = ET.parse(resolve.path).findall(".//video/track/clipitem")
    starts = [int(item.findtext("start")) for item in items]
    assert starts == [0, 13, 24]
    plan, output = tmp_path / "Cut.studio.json", tmp_path / "Cut for review.mp4"
    save_project(project, plan)
    command = ["export-mp4", str(plan), str(output), "--look", "natural", "--framing", "fit", "--quiet"]
    originals = {path: path.read_bytes() for path in (video, image, music, plan)}
    assert main(command) == 0
    assert "1.625s · 39 frames · libx264" in capsys.readouterr().out
    streams = _probe(tools, output, "-show_streams")["streams"]
    video_stream, audio_stream, caption_stream = streams
    assert (video_stream["codec_name"], video_stream["width"], video_stream["height"]) == ("h264", 720, 1280)
    assert video_stream["avg_frame_rate"] == "24/1"
    assert (audio_stream["codec_name"], audio_stream["channels"], audio_stream["sample_rate"]) == ("aac", 2, "48000")
    assert caption_stream["codec_name"] == "mov_text"
    packets = _probe(tools, output, "-select_streams", "v:0", "-show_packets", "-show_entries",
                     "packet=pts,dts,duration")["packets"]
    clock = Fraction(video_stream["time_base"])
    assert [p["pts"] * clock for p in packets] == [Fraction(i, 24) for i in range(39)]
    assert all(p["pts"] == p["dts"] and p["duration"] * clock == Fraction(1, 24) for p in packets)
    decoded = tools.capture(tools.command(
        *tools.input(str(output)), "-map", "0:v", "-vf", "scale=16:16", "-threads", "1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ))
    frames = np.frombuffer(decoded, dtype=np.uint8).reshape(-1, 16, 16, 3)
    for index, dominant in ((0, 0), (10, 0), (11, 1), (12, 1), (13, 2), (23, 2), (24, 1), (38, 1)):
        pixel = frames[index, 8, 8]
        assert pixel[dominant] > 200 and np.count_nonzero(pixel > 80) == 1
    assert frames[0, 0].max() < 15  # Fit letterboxes the landscape video.

    decoded = tools.capture(tools.command(
        *tools.input(str(output)), "-map", "0:a", "-ac", "1", "-f", "s16le", "pipe:1",
    ))
    samples = np.frombuffer(decoded, dtype="<i2")
    assert abs(len(samples) - round(1.625 * 48000)) < 1024
    assert _level(samples, .05, 430) > 800   # The camera trim retains audible source.
    assert _level(samples, .75, 430) < 30    # No camera sound during the still.
    assert _level(samples, 1.25, 430) < 30   # This video trim is after its source audio ends.
    assert _level(samples, .13, 1370) > 300  # The music starts on the project clock.
    assert _level(samples, .63, 1370) > 300 and _level(samples, 1.13, 1370) > 300
    assert _level(samples, .83, 1370) < 30
    srt = tools.capture(tools.command(*tools.input(str(output)), "-map", "0:s", "-f", "srt", "pipe:1"))
    assert b"00:00:00,020 --> 00:00:00,210" in srt and b"Test caption" in srt
    assert all(path.read_bytes() == original for path, original in originals.items())
    assert main(command) == 1
    assert "already exists" in capsys.readouterr().err
    assert not list(tmp_path.glob(".studio-delivery-*"))


def test_optional_nvenc_fallback_finishing_and_cancellation(tools, tmp_path, monkeypatch):
    image = tmp_path / "Still.png"
    Image.new("RGB", (180, 100), (130, 99, 112)).save(image)
    photo = tools.probe(image)
    project = Project(assets=[photo], export=Export("1:1", 720, 25),
                      prompt="Warm, with smooth transitions", clips=[Clip(photo.path, 0, .4)] * 2)
    output = tmp_path / "Fallback.mp4"
    monkeypatch.setattr("ai_studio.delivery.nvenc_available", lambda *_: False)
    with pytest.raises(StudioError, match="NVIDIA H.264 encoding is unavailable"):
        render_mp4(project, output, tools, DeliveryOptions(encoder="nvenc"))
    assert not output.exists()
    cancel = Event()
    with pytest.raises(Cancelled):
        render_mp4(project, output, tools, cancel=cancel, progress=lambda *_: cancel.set())
    assert not output.exists() and not list(tmp_path.glob(".studio-delivery-*"))

    result = render_mp4(project, output, tools, DeliveryOptions(encoder="auto"))
    assert (result.frames, result.duration, result.encoder, result.subtitles) == (20, Fraction(4, 5), "libx264", False)
    assert any("Used CPU H.264" in note for note in result.notes)
    streams = _probe(tools, output, "-show_streams")["streams"]
    assert len(streams) == 1 and int(streams[0]["nb_frames"]) == 20
    decoded = tools.capture(tools.command(
        *tools.input(str(output)), "-vf", "scale=8:8", "-threads", "1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ))
    frames = np.frombuffer(decoded, dtype=np.uint8).reshape(20, 8, 8, 3)
    assert frames[9:11].max() < 20
    assert min(frames[0].mean(), frames[-1].mean()) > 70
    assert frames[0, 0, 0].max() > 70  # Fill covers the square without letterboxing.
    neutral = tmp_path / "Neutral.mp4"
    render_mp4(project, neutral, tools, DeliveryOptions(look="natural"))
    plain = tools.capture(tools.command(
        *tools.input(str(neutral)), "-vf", "scale=8:8", "-frames:v", "1", "-threads", "1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ))
    before = np.frombuffer(plain, dtype=np.uint8).reshape(8, 8, 3)[4, 4].astype(int)
    after = frames[0, 4, 4].astype(int)
    assert after[0] - after[2] > before[0] - before[2]
