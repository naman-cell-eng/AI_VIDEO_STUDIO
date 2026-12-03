import os
import time
from xml.etree import ElementTree as ET

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDropEvent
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
