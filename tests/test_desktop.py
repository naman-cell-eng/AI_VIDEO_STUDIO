import os
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from ai_studio.desktop import StudioWindow
from ai_studio.media import MediaTools
from ai_studio.project import StudioError, load_project


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def wait_for(app, predicate, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(25)
    pytest.fail("Timed out waiting for the desktop workflow.")


def test_desktop_import_generate_and_save_resolve_plan(app, tmp_path, monkeypatch):
    try:
        tools = MediaTools()
    except StudioError:
        pytest.skip("FFmpeg and FFprobe are required.")
    first = tmp_path / "Landscape.png"
    second = tmp_path / "Portrait.png"
    Image.new("RGB", (400, 240), (230, 126, 51)).save(first)
    Image.new("RGB", (200, 320), (45, 110, 172)).save(second)
    music = tmp_path / "music.wav"
    tools.capture(tools.command("-f", "lavfi", "-i", "sine=f=180:d=2", str(music)))
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = StudioWindow(tools, tmp_path, prefs)
    errors = []
    window._report_error = lambda error: errors.append(str(error))
    output = tmp_path / "Golden-hour.xml"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args, **_kwargs: (str(output), ""))
    window.show()
    try:
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in (first, second, music)])
        event = QDropEvent(QPointF(100, 100), Qt.DropAction.CopyAction, mime,
                           Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dropEvent(event)
        wait_for(app, lambda: window._job is None)
        assert window.library.count() == 3
        assert all(not window.library.item(i).icon().isNull() for i in range(2))
        assert window.project.music == str(music.resolve())

        window.prompt.setPlainText('4 seconds, a slow-paced adventure in 4:5. Title "Golden hour"')
        window.resolution.setCurrentIndex(window.resolution.findData(720))
        assert window.resolve_button.isEnabled()
        QTest.mouseClick(window.resolve_button, Qt.MouseButton.LeftButton)
        wait_for(app, lambda: window._job is None)
        assert not errors
        assert (tmp_path / "Golden-hour-resolve-music.wav").is_file()
        xml = ET.parse(output)
        assert xml.getroot().tag == "xmeml"
        assert xml.findtext("./sequence/duration") == "120"
        assert xml.findtext("./sequence/media/video/format/samplecharacteristics/height") == "900"
        assert "4.00s" in window.message.text() and "File → Import → Timeline" in window.message.text()

        saved = tmp_path / "Golden-hour.studio.json"
        assert window.save_to(saved)
        assert load_project(saved).title == "Golden hour"
        assert load_project(saved).clips
    finally:
        window.close()
        wait_for(app, lambda: not window.isVisible())


def test_desktop_generates_mp4_and_reuses_saved_cuts(app, tmp_path, monkeypatch):
    try:
        tools = MediaTools()
    except StudioError:
        pytest.skip("FFmpeg and FFprobe are required.")
    source = tmp_path / "Source video.mp4"
    tools.capture(tools.command(
        "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=5",
        "-c:v", "libx264", "-threads", "2", str(source),
    ))
    music = tmp_path / "Music.wav"
    tools.capture(tools.command("-f", "lavfi", "-i", "sine=f=220:d=1", str(music)))
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = StudioWindow(tools, tmp_path, prefs)
    errors = []
    window._report_error = lambda error: errors.append(str(error))
    output = tmp_path / "My reel.mp4"
    saved = tmp_path / "Edit.studio.json"
    paths = iter(["", str(output.with_suffix("")), str(output), str(tmp_path / "Replay.mp4")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (next(paths), ""))
    monkeypatch.setattr("ai_studio.delivery.nvenc_available", lambda *_: False)
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    window.show()
    try:
        assert not window.mp4_button.isEnabled()
        assert not window.mp4_export_action.isEnabled()
        window.import_paths([source, music])
        wait_for(app, lambda: window._job is None)
        window.prompt.setPlainText("2 seconds, square 1:1, hard cuts")
        window.resolution.setCurrentIndex(window.resolution.findData(720))
        window.framing.setCurrentIndex(window.framing.findData("fit"))
        window.mp4_button.click()  # Dismiss the file picker.
        assert window._job is None and not output.exists()
        window.mp4_button.click()
        assert not window.resolve_button.isEnabled() and not window.mp4_button.isEnabled()
        wait_for(app, lambda: window._job is None)
        assert not errors
        video = tools.probe(output)
        assert (video.width, video.height, video.duration, video.audio_channels) == (720, 720, 2, 2)
        assert "CPU" in window.message.text() and "CPU" in window.notes.toPlainText()
        assert window.open_video_button.isVisible()
        window.open_video_button.click()
        assert [Path(path) for path in opened] == [output]
        assert window.project.clips and window.save_to(saved)
        assert not list(tmp_path.glob("*.xml"))
        original = output.read_bytes()
        window.mp4_button.click()
        assert "already exists" in errors.pop() and output.read_bytes() == original

        window.open_project(saved)
        wait_for(app, lambda: window._job is None)
        assert not window.open_video_button.isVisible()
        assert window.mp4_export_action.isEnabled()
        window.prompt.setPlainText("4 seconds, landscape 16:9")
        window.mp4_export_action.trigger()
        wait_for(app, lambda: window._job is None)
        assert not errors
        assert tools.probe(tmp_path / "Replay.mp4").duration == 2
        assert window.project.clips == load_project(saved).clips
    finally:
        window.close()
        wait_for(app, lambda: not window.isVisible())
