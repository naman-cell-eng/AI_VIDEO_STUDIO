import os
import time
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtMultimedia")
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtCore import QMimeData
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ai_studio.desktop import StudioWindow
from ai_studio.media import MediaTools
from ai_studio.project import StudioError, load_project
from ai_studio.theme import STYLE


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    application.setStyle("Fusion")
    application.setStyleSheet(STYLE)
    return application


def wait_for(app, predicate, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(25)
    pytest.fail("Timed out waiting for the desktop workflow.")


def click(button):
    assert button.isEnabled()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def test_desktop_import_generate_preview_edit_save_export(app, tmp_path):
    try:
        tools = MediaTools()
    except StudioError:
        pytest.skip("FFmpeg and FFprobe are required.")
    first = tmp_path / "Landscape.png"
    second = tmp_path / "Portrait.png"
    Image.new("RGB", (400, 240), (230, 126, 51)).save(first)
    Image.new("RGB", (200, 320), (45, 110, 172)).save(second)
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = StudioWindow(tools, tmp_path, prefs)
    errors = []
    window._report_error = lambda error: errors.append(str(error))
    window.show()
    try:
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))])
        event = QDropEvent(QPointF(100, 100), Qt.DropAction.CopyAction, mime,
                           Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dropEvent(event)
        wait_for(app, lambda: window._job is None)
        assert window.library.count() == 2
        assert all(not window.library.item(i).icon().isNull() for i in range(2))
        window.library.setCurrentRow(0)
        assert window.source_mode.isChecked() and window.screen.currentWidget() == window.image

        window.prompt.setPlainText('3 seconds, a warm slow-paced adventure. Title "Golden hour"')
        window.resolution.setCurrentIndex(window.resolution.findData(720))
        window.encoder.setCurrentIndex(window.encoder.findData("CPU"))
        window.ratio.setCurrentIndex(window.ratio.findData("4:5"))
        click(window.generate_button)
        wait_for(app, lambda: window._job is None and (bool(window.preview_path) or bool(errors)))
        assert not errors
        assert window.preview_path.is_file()
        assert window.edit_mode.isChecked()
        wait_for(app, lambda: window.player.duration() > 0)
        assert window.timeline.seconds == pytest.approx(3.0)
        saved = tmp_path / "Golden-hour.studio.json"
        assert window.save_to(saved)
        assert load_project(saved).title == "Golden hour"

        # Select a shot from the visible strip and change its grade.
        QTest.mouseClick(window.timeline, Qt.MouseButton.LeftButton, pos=QPoint(35, 58))
        assert window.selected == 0 and window.tabs.currentIndex() == 1
        window.grade.setCurrentIndex(window.grade.findData("cool"))
        window.apply_clip()
        assert window.project.clips[0].grade == "cool"
        assert window.preview_path is None

        output = tmp_path / "Golden-hour.mp4"
        window.export_to(output)
        wait_for(app, lambda: window._job is None)
        assert not errors
        assert output.is_file()
        rendered = tools.probe(Path(output))
        assert (rendered.width, rendered.height) == (720, 900)
        assert rendered.duration == pytest.approx(3.0, abs=.05)
        assert window.save_to(saved)
        assert load_project(saved).clips[0].grade == "cool"
    finally:
        window.close()
        wait_for(app, lambda: not window.isVisible())
