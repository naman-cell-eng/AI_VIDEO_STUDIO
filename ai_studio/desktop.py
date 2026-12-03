"""Windows-first desktop editor with a local, background processing workflow."""

from __future__ import annotations

import logging
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from PySide6.QtCore import QObject, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from . import __version__
from .director import PRESETS, generate
from .media import AUDIO, MEDIA_EXTENSIONS, MediaTools, check_cancel
from .project import (
    ENCODERS, FRAME_RATES, FRAMING, GRADES, PROJECT_SUFFIX, QUALITIES, RATIOS,
    RESOLUTIONS, TRANSITIONS, Asset, Cancelled, Clip, Export, Project, StudioError, load_project, save_project,
)
from .render import RenderResult, render
from .theme import STYLE
from .timeline_widget import Timeline

LOG = logging.getLogger(__name__)
MEDIA_PATTERN = " ".join("*" + item for item in sorted(MEDIA_EXTENSIONS))
AUDIO_PATTERN = " ".join("*" + item for item in sorted(AUDIO))


def _label(text: str, style: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        label.setObjectName(style)
    return label


def _button(title: str, action=None, *, primary: bool = False) -> QPushButton:
    widget = QPushButton(title)
    if primary:
        widget.setProperty("primary", True)
    if action:
        widget.clicked.connect(lambda: action())
    return widget


def _choices(values) -> QComboBox:
    widget = QComboBox()
    for value in values:
        widget.addItem(str(value), value)
    return widget


def _number(low: float, high: float, step: float, suffix: str = "") -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setDecimals(2)
    spin.setSuffix(suffix)
    spin.setKeyboardTracking(False)
    return spin


def _panel() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("panel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(13, 12, 13, 12)
    layout.setSpacing(9)
    return frame, layout


def _clock(milliseconds: int) -> str:
    seconds, ms = divmod(max(0, milliseconds), 1000)
    return f"{seconds // 60:02}:{seconds % 60:02}.{ms // 10:02}"


class JobSignals(QObject):
    progress = Signal(float, str)
    finished = Signal(object, object)


class StudioWindow(QMainWindow):
    def __init__(self, tools: MediaTools, app_data: Path, settings: QSettings) -> None:
        super().__init__()
        self.tools = tools
        self.app_data = app_data
        self.settings = settings
        self.project = Project(preset="Custom")
        self.project_path: Path | None = None
        self.scratch = tempfile.TemporaryDirectory(prefix="ai-studio-preview-", ignore_cleanup_errors=True)
        self.preview_path: Path | None = None
        self.thumbnails: dict[str, bytes] = {}
        self.selected = -1
        self._loading = False
        self._closing = False
        self._job: Event | None = None
        self._after_job = None
        self._pending_seek: int | None = None
        self._source_path = ""
        self._timeline_position = 0
        self._dirty = False
        self.job_signals = JobSignals(self)
        self.job_signals.progress.connect(self._progress)
        self.job_signals.finished.connect(self._finished)
        self.autosave = QTimer(self, singleShot=True, interval=500)
        self.autosave.timeout.connect(self._draft)

        self.setWindowTitle("AI Studio")
        self.resize(1410, 920)
        self.setMinimumSize(1050, 730)
        self.setAcceptDrops(True)
        self._menus()
        self._layout()
        self._load_options()
        self._refresh()
        self._clear_player("Import clips and generate an edit to start.")

    def _menus(self) -> None:
        project = self.menuBar().addMenu("&Project")
        project.addAction("&New", "Ctrl+N", self.new_project)
        project.addAction("&Open…", "Ctrl+O", self.open_project)
        self.recent = project.addMenu("Recent projects")
        self.recent.aboutToShow.connect(self._populate_recent)
        project.addAction("Recover draft", self.recover_draft)
        project.addSeparator()
        project.addAction("&Save", "Ctrl+S", self.save)
        project.addAction("Save &as…", "Ctrl+Shift+S", lambda: self.save(choose=True))
        project.addSeparator()
        project.addAction("E&xit", "Ctrl+Q", self.close)
        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction("Check NVIDIA encoding", self.check_hardware)
        help_menu.addAction("About AI Studio", lambda: QMessageBox.about(
            self, "About AI Studio", f"AI Studio {__version__}\nLocal video editing with FFmpeg and Qt."
        ))

    def _layout(self) -> None:
        root = QWidget()
        root.setObjectName("workspace")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QFrame()
        header.setObjectName("header")
        brand = QHBoxLayout(header)
        brand.setContentsMargins(18, 7, 18, 10)
        brand.setSpacing(15)
        brand.addWidget(_label("AI STUDIO", "logo"))
        self.project_name = _label("", "projectName")
        brand.addWidget(self.project_name)
        brand.addStretch()
        self.preview_button = _button("Render preview", self.preview)
        self.export_button = _button("Export MP4", self.export, primary=True)
        brand.addWidget(self.preview_button)
        brand.addWidget(self.export_button)
        layout.addWidget(header)

        content = QVBoxLayout()
        content.setContentsMargins(12, 11, 12, 8)
        content.setSpacing(9)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        top = QSplitter(Qt.Orientation.Horizontal)
        top.setChildrenCollapsible(False)
        self.library_panel = self._library()
        self.plan_panel = self._planner()
        top.addWidget(self.library_panel)
        top.addWidget(self._monitor())
        top.addWidget(self.plan_panel)
        top.setStretchFactor(0, 0)
        top.setStretchFactor(1, 1)
        top.setStretchFactor(2, 0)
        top.setSizes([250, 770, 328])
        splitter.addWidget(top)
        splitter.addWidget(self._timeline())
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([610, 183])
        content.addWidget(splitter, 1)

        status = QHBoxLayout()
        self.message = _label("Ready", "meta")
        self.message.setMinimumWidth(100)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFixedSize(145, 7)
        self.bar.setTextVisible(False)
        self.bar.hide()
        self.cancel_button = _button("Cancel", self.cancel)
        self.cancel_button.hide()
        status.addWidget(self.message, 1)
        status.addWidget(self.bar)
        status.addWidget(self.cancel_button)
        content.addLayout(status)
        layout.addLayout(content, 1)

    def _library(self) -> QFrame:
        frame, layout = _panel()
        frame.setMinimumWidth(210)
        frame.setMaximumWidth(380)
        heading = QHBoxLayout()
        heading.addWidget(_label("Media", "section"), 1)
        heading.addWidget(_button("Import…", self.import_dialog))
        layout.addLayout(heading)
        self.media_hint = _label("Drop videos or images here", "hint")
        layout.addWidget(self.media_hint)
        self.library = QListWidget()
        self.library.setIconSize(QSize(69, 43))
        self.library.currentItemChanged.connect(self._source_selection)
        layout.addWidget(self.library, 1)
        row = QHBoxLayout()
        row.addWidget(_button("Use as music", self.use_selected_music))
        row.addWidget(_button("Remove", self.remove_media))
        layout.addLayout(row)
        self.music_label = _label("No music selected", "meta")
        self.music_label.setWordWrap(True)
        layout.addWidget(self.music_label)
        row = QHBoxLayout()
        row.addWidget(_button("Choose music…", self.music_dialog))
        row.addWidget(_button("Clear", self.clear_music))
        layout.addLayout(row)
        return frame

    def _monitor(self) -> QFrame:
        frame, layout = _panel()
        frame.setMinimumWidth(360)
        row = QHBoxLayout()
        row.addWidget(_label("Preview", "section"))
        row.addStretch()
        self.source_mode = _button("Original")
        self.edit_mode = _button("Edited")
        comparison = QButtonGroup(frame)
        for button in (self.source_mode, self.edit_mode):
            button.setCheckable(True)
            comparison.addButton(button)
            row.addWidget(button)
        comparison.buttonClicked.connect(self._switch_monitor)
        self.edit_mode.setChecked(True)
        layout.addLayout(row)

        self.screen = QStackedWidget()
        self.screen.setMinimumHeight(225)
        self.screen.setObjectName("screen")
        self.empty = _label("Import clips and generate an edit to start.", "empty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setMargin(24)
        self.image = _label("")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(0, 0)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.video = QVideoWidget()
        self.screen.addWidget(self.empty)
        self.screen.addWidget(self.image)
        self.screen.addWidget(self.video)
        self.picture = QPixmap()
        layout.addWidget(self.screen, 1)
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(.72)
        self.player.setAudioOutput(self.audio_output)
        self.player.setVideoOutput(self.video)
        self.player.positionChanged.connect(self._position)
        self.player.durationChanged.connect(self._duration)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(self._playback_error)
        self.player.playbackStateChanged.connect(self._play_state)
        controls = QHBoxLayout()
        self.play = _button("Play", self.toggle_play)
        self.play.setMinimumWidth(63)
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.time_label = _label("00:00.00 / 00:00.00", "time")
        controls.addWidget(self.play)
        controls.addWidget(self.seek, 1)
        controls.addWidget(self.time_label)
        layout.addLayout(controls)
        return frame

    def _tab(self, tabs: QTabWidget, title: str) -> tuple[QWidget, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("workspace")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(10, 9, 10, 10)
        layout.setSpacing(8)
        scroll.setWidget(body)
        tabs.addTab(scroll, title)
        return body, layout

    def _planner(self) -> QFrame:
        frame, layout = _panel()
        frame.setMinimumWidth(310)
        frame.setMaximumWidth(435)
        layout.addWidget(_label("Editor", "section"))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        _, direction = self._tab(self.tabs, "Direction")
        direction.addWidget(_label("Creative prompt"))
        self.prompt = QTextEdit()
        self.prompt.setAcceptRichText(False)
        self.prompt.setPlaceholderText("30-second cinematic travel reel\nWarm grading and beat-synced cuts")
        self.prompt.setMinimumHeight(93)
        self.prompt.setMaximumHeight(130)
        direction.addWidget(self.prompt)
        self.preset = _choices(PRESETS)
        self.target = _number(1, 600, 1, " s")
        self.title = QLineEdit()
        self.title.setPlaceholderText("Optional opening title")
        self.title.setMaxLength(120)
        form = QFormLayout()
        form.addRow("Style", self.preset)
        form.addRow("Target duration", self.target)
        form.addRow("Title", self.title)
        direction.addLayout(form)
        self.generate_button = _button("Generate edit", self.generate, primary=True)
        direction.addWidget(self.generate_button)
        self.notes = QTextEdit()
        self.notes.setObjectName("notes")
        self.notes.setReadOnly(True)
        self.notes.setPlaceholderText("Analysis notes appear after generation.")
        self.notes.setMinimumHeight(78)
        direction.addWidget(self.notes, 1)

        _, shot_layout = self._tab(self.tabs, "Shot")
        self.shot_name = _label("Select a shot on the timeline.", "hint")
        self.shot_name.setWordWrap(True)
        shot_layout.addWidget(self.shot_name)
        self.clip_form = QWidget()
        shot_form = QFormLayout(self.clip_form)
        self.start = _number(0, 86400, .05, " s")
        self.length = _number(.12, 60, .05, " s")
        self.speed = _number(.5, 2, .05, "×")
        self.grade = _choices(GRADES)
        self.transition = _choices(TRANSITIONS)
        self.overlap = _number(0, 1.5, .05, " s")
        self.zoom = _number(0, .35, .01)
        for widget in (self.start, self.length, self.overlap, self.zoom):
            widget.setDecimals(3)
        self.ramp = QCheckBox("Three-stage speed ramp")
        self.stabilize = QCheckBox("Video stabilization")
        for label, widget in (("Source in", self.start), ("Duration", self.length), ("Speed", self.speed),
                              ("Grade", self.grade), ("Incoming transition", self.transition),
                              ("Overlap", self.overlap), ("Zoom", self.zoom)):
            shot_form.addRow(label, widget)
        shot_form.addRow(self.ramp)
        shot_form.addRow(self.stabilize)
        shot_form.addRow(_button("Apply shot changes", self.apply_clip))
        shot_layout.addWidget(self.clip_form)
        shot_layout.addStretch()

        _, export_layout = self._tab(self.tabs, "Export")
        form = QFormLayout()
        self.ratio = _choices(RATIOS)
        self.resolution = _choices(RESOLUTIONS)
        self.fps = _choices(FRAME_RATES)
        self.quality = _choices(QUALITIES)
        self.encoder = _choices(ENCODERS)
        self.framing = _choices(FRAMING)
        for title, widget in (("Aspect", self.ratio), ("Short edge", self.resolution), ("FPS", self.fps),
                              ("Quality", self.quality), ("Encoder", self.encoder), ("Framing", self.framing)):
            form.addRow(title, widget)
        export_layout.addLayout(form)
        self.export_summary = _label("", "meta")
        export_layout.addWidget(self.export_summary)
        export_layout.addStretch()

        _, advanced = self._tab(self.tabs, "Settings")
        form = QFormLayout()
        self.source_gain = _number(0, 200, 5, "%")
        self.music_gain = _number(0, 200, 5, "%")
        self.duck = QCheckBox("Lower music under source audio")
        self.normalize = QCheckBox("Normalize final audio")
        form.addRow("Source", self.source_gain)
        form.addRow("Music", self.music_gain)
        form.addRow(self.duck)
        form.addRow(self.normalize)
        advanced.addLayout(form)
        self.lut = self._path_row(advanced, "Color LUT (.cube)", False)
        self.vision = self._path_row(advanced, "Local CLIP model", True)
        self.subtitles = self._path_row(advanced, "Local Whisper model", True)
        self.hardware = _label("NVIDIA encoding is checked at export.", "hint")
        self.hardware.setWordWrap(True)
        advanced.addWidget(self.hardware)
        advanced.addWidget(_button("Check NVIDIA encoding", self.check_hardware))
        advanced.addStretch()

        self.prompt.textChanged.connect(self._changed)
        for widget in (self.title, self.lut, self.vision, self.subtitles):
            widget.textChanged.connect(self._changed)
        for widget in (self.preset, self.ratio, self.resolution, self.fps, self.quality, self.encoder, self.framing):
            widget.currentIndexChanged.connect(self._changed)
        for widget in (self.target, self.source_gain, self.music_gain):
            widget.valueChanged.connect(self._changed)
        self.duck.toggled.connect(self._changed)
        self.normalize.toggled.connect(self._changed)
        return frame

    def _path_row(self, layout: QVBoxLayout, label: str, directory: bool) -> QLineEdit:
        layout.addWidget(_label(label))
        box = QLineEdit()
        box.setPlaceholderText("Optional")

        def browse() -> None:
            if directory:
                path = QFileDialog.getExistingDirectory(self, label)
            else:
                path, _ = QFileDialog.getOpenFileName(self, label, "", "Cube LUT (*.cube)")
            if path:
                box.setText(path)

        row = QHBoxLayout()
        row.addWidget(box, 1)
        row.addWidget(_button("Browse…", browse))
        layout.addLayout(row)
        return box

    def _timeline(self) -> QFrame:
        frame, layout = _panel()
        frame.setMinimumHeight(184)
        heading = QHBoxLayout()
        heading.addWidget(_label("Timeline", "section"))
        self.timeline_meta = _label("", "meta")
        heading.addWidget(self.timeline_meta, 1)
        heading.addWidget(_button("Add shot", self.add_shot))
        self.timeline_actions = QWidget()
        row = QHBoxLayout(self.timeline_actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(_button("Move left", lambda: self.shift_clip(-1)))
        row.addWidget(_button("Move right", lambda: self.shift_clip(1)))
        row.addWidget(_button("Remove shot", self.delete_clip))
        heading.addWidget(self.timeline_actions)
        layout.addLayout(heading)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.timeline = Timeline()
        self.timeline.selected.connect(self.select_clip)
        self.timeline.seek.connect(self.seek_timeline)
        self.timeline.moved.connect(self.move_clip)
        scroll.setWidget(self.timeline)
        layout.addWidget(scroll)
        return frame

    def _load_options(self) -> None:
        self._loading = True
        project = self.project
        self.prompt.setPlainText(project.prompt)
        self.title.setText(project.title)
        self.target.setValue(project.target)
        self.lut.setText(project.lut)
        self.vision.setText(project.vision_model)
        self.subtitles.setText(project.subtitle_model)
        self.source_gain.setValue(project.source_volume * 100)
        self.music_gain.setValue(project.music_volume * 100)
        self.duck.setChecked(project.duck_music)
        self.normalize.setChecked(project.normalize)
        for widget, value in ((self.preset, project.preset), (self.ratio, project.export.ratio),
                              (self.resolution, project.export.resolution), (self.fps, project.export.fps),
                              (self.quality, project.export.quality), (self.encoder, project.export.encoder),
                              (self.framing, project.framing)):
            widget.setCurrentIndex(max(0, widget.findData(value)))
        self._loading = False
        self._summarize_export()

    def _output_settings(self) -> Export:
        return Export(self.ratio.currentData(), self.resolution.currentData(), self.fps.currentData(),
                      self.quality.currentData(), self.encoder.currentData())

    def _summarize_export(self) -> None:
        settings = self._output_settings()
        width, height = settings.dimensions()
        self.export_summary.setText(f"{width} × {height} · {settings.fps} fps · H.264 MP4")

    def _snapshot(self) -> Project:
        project = self.project.copy()
        project.prompt = self.prompt.toPlainText()
        project.title = self.title.text().strip()
        project.preset = self.preset.currentData()
        project.target = self.target.value()
        project.export = self._output_settings()
        project.framing = self.framing.currentData()
        project.source_volume = self.source_gain.value() / 100
        project.music_volume = self.music_gain.value() / 100
        project.duck_music = self.duck.isChecked()
        project.normalize = self.normalize.isChecked()
        project.lut = self.lut.text().strip()
        project.vision_model = self.vision.text().strip()
        project.subtitle_model = self.subtitles.text().strip()
        return project

    def _changed(self, *args) -> None:
        if self._loading:
            return
        self._summarize_export()
        self._mark_dirty()
        if self.sender() not in (self.prompt, self.preset, self.target, self.vision, self.subtitles, self.encoder):
            self._invalidate_preview()
        self._refresh_timeline()

    def _mark_dirty(self) -> None:
        self._dirty = True
        self.project_name.setText(self.project.name + " *")
        self.autosave.start()

    def _draft(self) -> None:
        if self._dirty:
            try:
                save_project(self._snapshot(), self.app_data / ("draft" + PROJECT_SUFFIX))
            except StudioError as exc:
                LOG.warning("Could not save the draft: %s", exc)

    def _invalidate_preview(self) -> None:
        if self.preview_path:
            if self.edit_mode.isChecked():
                self._clear_player("The edit changed. Render a preview to see the update.")
            try:
                self.preview_path.unlink(missing_ok=True)
            except OSError as exc:
                LOG.debug("Preview remains in the temporary cache: %s", exc)
            self.preview_path = None
            self._timeline_position = 0

    def _refresh(self) -> None:
        self.project_name.setText(self.project.name + (" *" if self._dirty else ""))
        self.music_label.setText(Path(self.project.music).name if self.project.music else "No music selected")
        self.music_label.setToolTip(self.project.music)
        self.notes.setPlainText("\n".join(self.project.notes))
        current = self._current_asset()
        self.library.blockSignals(True)
        self.library.clear()
        for asset in self.project.assets:
            detail = "Image"
            if asset.kind == "video":
                detail = f"{asset.duration:.1f}s · {asset.width} × {asset.height}"
            elif asset.kind == "audio":
                detail = f"Audio · {asset.duration:.1f}s"
            item = QListWidgetItem(f"{asset.name}\n{detail}")
            item.setData(Qt.ItemDataRole.UserRole, asset.path)
            item.setToolTip(asset.path)
            image = QPixmap()
            if self.thumbnails.get(asset.path) and image.loadFromData(self.thumbnails[asset.path]):
                item.setIcon(QIcon(image))
            self.library.addItem(item)
            if current and current.path == asset.path:
                self.library.setCurrentItem(item)
        self.library.blockSignals(False)
        count = len(self.project.assets)
        self.media_hint.setText(f"{count} files in project" if count else "Drop videos or images here")
        self._refresh_timeline()
        self._buttons()

    def _buttons(self) -> None:
        idle = self._job is None
        visual = any(asset.kind in ("image", "video") for asset in self.project.assets)
        self.preview_button.setEnabled(idle and bool(self.project.clips))
        self.export_button.setEnabled(idle and bool(self.project.clips))
        self.generate_button.setEnabled(idle and visual)
        self.timeline_actions.setEnabled(idle and bool(self.project.clips))
        self.library_panel.setEnabled(idle)
        self.plan_panel.setEnabled(idle)
        self.timeline.setEnabled(idle)
        self.bar.setVisible(not idle)
        self.cancel_button.setVisible(not idle)
        self.cancel_button.setEnabled(not idle and not self._job.is_set())

    def _current_asset(self) -> Asset | None:
        item = self.library.currentItem()
        if item is None:
            return None
        path = item.data(Qt.ItemDataRole.UserRole)
        return next((asset for asset in self.project.assets if asset.path == path), None)

    def _refresh_timeline(self) -> None:
        settings = self._output_settings()
        placed = self.project.placements(settings.fps)
        self.timeline.load(placed, settings.fps, self.selected)
        length = self.timeline.seconds
        self.timeline_meta.setText(f"{len(placed)} shots · {length:.2f}s" if placed else "No shots")
        self.clip_form.setEnabled(0 <= self.selected < len(self.project.clips))

    def _start(self, label, work, success) -> None:
        if self._job is not None:
            return
        self._job = Event()
        cancel = self._job
        self._after_job = success
        self._progress(0, label)
        self._buttons()

        def execute() -> None:
            try:
                result = work(self.job_signals.progress.emit, cancel)
            except Exception as exc:
                if not isinstance(exc, (StudioError, Cancelled)):
                    LOG.exception("Background job failed")
                self.job_signals.finished.emit(None, exc)
            else:
                self.job_signals.finished.emit(result, None)

        Thread(target=execute, name="ai-studio-job", daemon=True).start()

    def _finished(self, result, error) -> None:
        success = self._after_job
        self._job = None
        self._after_job = None
        self._buttons()
        if self._closing:
            self.close()
        elif error:
            if isinstance(error, Cancelled):
                self.message.setText(str(error))
            else:
                self._report_error(error)
        elif success:
            try:
                success(result)
            except (StudioError, OSError) as exc:
                self._report_error(exc)

    def _progress(self, fraction: float, label: str) -> None:
        self.bar.setValue(round(fraction * 1000))
        self.message.setText(label)

    def _report_error(self, error) -> None:
        self.message.setText(str(error).splitlines()[0])
        QMessageBox.warning(self, "AI Studio", str(error))

    def cancel(self) -> None:
        if self._job is not None:
            self._job.set()
            self.cancel_button.setEnabled(False)
            self.message.setText("Cancelling…")

    def import_dialog(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Import media", "", f"Supported media ({MEDIA_PATTERN})")
        if paths:
            self.import_paths([Path(path) for path in paths])

    def music_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose music", "", f"Audio ({AUDIO_PATTERN})")
        if path:
            self.import_paths([Path(path)], as_music=True)

    def import_paths(self, paths: list[Path], as_music: bool = False) -> None:
        existing = {asset.path for asset in self.project.assets}

        def work(progress, cancel):
            imported, thumbs, errors = [], {}, []
            chosen = ""
            for index, path in enumerate(paths):
                check_cancel(cancel)
                progress(index / len(paths), f"Importing {path.name}")
                try:
                    asset = self.tools.probe(path, cancel)
                    if as_music and asset.audio_index < 0:
                        raise StudioError("This file does not contain audio.")
                    if as_music:
                        chosen = asset.path
                    if asset.path in existing:
                        continue
                    if asset.kind != "audio":
                        pixels = self.tools.thumbnail(asset, cancel)
                        if not pixels:
                            raise StudioError("No frame could be decoded.")
                        thumbs[asset.path] = pixels
                    imported.append(asset)
                    existing.add(asset.path)
                except Cancelled:
                    raise
                except StudioError as exc:
                    errors.append(f"{path.name} · {str(exc).splitlines()[0]}")
            return imported, thumbs, errors, chosen

        def complete(result) -> None:
            items, thumbs, errors, chosen = result
            self.project.assets.extend(items)
            self.thumbnails.update(thumbs)
            if not chosen and not self.project.music:
                chosen = next((asset.path for asset in items if asset.kind == "audio"), "")
            if chosen:
                self.project.music = chosen
            if items or chosen:
                self._mark_dirty()
                if chosen:
                    self._invalidate_preview()
            if errors:
                self.project.notes.extend(errors)
            self._refresh()
            self.message.setText(f"Imported {len(items)} files" + (f" · {len(errors)} skipped" if errors else ""))
            if errors:
                self.tabs.setCurrentIndex(0)

        self._start("Importing media", work, complete)

    def use_selected_music(self) -> None:
        asset = self._current_asset()
        if asset is None:
            self.message.setText("Select an audio or video file with a soundtrack.")
        elif asset.audio_index < 0:
            self.message.setText("The selected file has no soundtrack.")
        else:
            self.project.music = asset.path
            self._mark_dirty()
            self._invalidate_preview()
            self._refresh()

    def clear_music(self) -> None:
        if self.project.music:
            self.project.music = ""
            self._mark_dirty()
            self._invalidate_preview()
            self._refresh()

    def remove_media(self) -> None:
        asset = self._current_asset()
        if asset is None:
            return
        if any(clip.asset == asset.path for clip in self.project.clips):
            self.message.setText("Remove this file’s shots from the timeline first.")
            return
        if self.project.music == asset.path:
            self.clear_music()
        self.project.assets.remove(asset)
        self.thumbnails.pop(asset.path, None)
        if self._source_path == asset.path:
            self._clear_player("Choose a media file to preview.")
        self._mark_dirty()
        self._refresh()

    def add_shot(self) -> None:
        if self._job is not None:
            return
        asset = self._current_asset()
        if asset is None or asset.kind == "audio":
            self.message.setText("Select a video or image in the media library.")
            return
        self.project.clips.append(Clip(asset.path, 0, min(3, asset.duration) if asset.kind == "video" else 3))
        self._mark_dirty()
        self._invalidate_preview()
        self._refresh()
        self.select_clip(len(self.project.clips) - 1)

    def dragEnterEvent(self, event) -> None:
        if self._job is None and event.mimeData().hasUrls():
            if any(url.isLocalFile() for url in event.mimeData().urls()):
                event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        if self._job is not None:
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.import_paths(paths)

    def generate(self) -> None:
        project = self._snapshot()

        def complete(result: Project) -> None:
            self.project = result
            self.selected = -1
            self._invalidate_preview()
            self._load_options()
            self._mark_dirty()
            self._draft()
            self._refresh()
            self.select_clip(0, edit_tab=False)
            self.preview()

        self._start("Analyzing footage", lambda progress, cancel: generate(project, self.tools, progress, cancel),
                    complete)

    def preview(self) -> None:
        if self.preview_path:
            self.edit_mode.setChecked(True)
            self._switch_monitor()
            return
        project = self._snapshot()
        path = Path(self.scratch.name) / f"preview-{uuid4().hex}.mp4"

        def complete(result: RenderResult) -> None:
            self.preview_path = result.path
            self.edit_mode.setChecked(True)
            self._switch_monitor()
            self.message.setText(f"Preview ready · {result.duration:.2f}s")

        self._start("Rendering preview", lambda progress, cancel: render(
            project, path, self.tools, preview=True, progress=progress, cancel=cancel), complete)

    def export(self) -> None:
        directory = self.settings.value("export_directory", str(Path.home()), type=str)
        default = str(Path(directory) / (self.project.name + ".mp4"))
        path, _ = QFileDialog.getSaveFileName(
            self, "Export video", default, "MP4 video (*.mp4)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        output = Path(path)
        if output.suffix.lower() != ".mp4":
            output = Path(path + ".mp4")
        self.export_to(output)

    def export_to(self, output: Path) -> None:
        project = self._snapshot()
        self._draft()

        def complete(result: RenderResult) -> None:
            self.settings.setValue("export_directory", str(result.path.parent))
            backend = "NVIDIA" if result.encoder == "h264_nvenc" else "CPU"
            captions = " · subtitles embedded" if result.subtitles else ""
            self.message.setText(f"Exported {result.path.name} · {backend}{captions}")
            self.message.setToolTip(str(result.path))

        self._start("Starting MP4 export", lambda progress, cancel: render(
            project, output, self.tools, progress=progress, cancel=cancel), complete)

    def select_clip(self, index: int, *, edit_tab: bool = True) -> None:
        if not 0 <= index < len(self.project.clips):
            self.selected = -1
            self.shot_name.setText("Select a shot on the timeline.")
            self._refresh_timeline()
            return
        self.selected = index
        clip = self.project.clips[index]
        self.start.setValue(clip.start)
        self.length.setValue(clip.duration)
        self.speed.setValue(clip.speed)
        self.overlap.setValue(clip.overlap)
        self.zoom.setValue(clip.zoom)
        self.grade.setCurrentIndex(self.grade.findData(clip.grade))
        self.transition.setCurrentIndex(self.transition.findData(clip.transition))
        self.ramp.setChecked(clip.ramp)
        self.stabilize.setChecked(clip.stabilize)
        self.shot_name.setText(Path(clip.asset).name + (f"\n{clip.reason}" if clip.reason else ""))
        self._refresh_timeline()
        if edit_tab:
            self.tabs.setCurrentIndex(1)
        if self.source_mode.isChecked():
            self._switch_monitor()
        elif self.preview_path and edit_tab:
            self.player.setPosition(round(self.timeline.clips[index].start_frame / self.timeline.fps * 1000))

    def apply_clip(self) -> None:
        if not 0 <= self.selected < len(self.project.clips):
            return
        project = self._snapshot()
        project.clips[self.selected] = replace(
            project.clips[self.selected], start=self.start.value(), duration=self.length.value(),
            speed=self.speed.value(), grade=self.grade.currentData(), transition=self.transition.currentData(),
            overlap=self.overlap.value(), zoom=self.zoom.value(), ramp=self.ramp.isChecked(),
            stabilize=self.stabilize.isChecked(),
        )
        try:
            project.placements()
        except StudioError as exc:
            self._report_error(exc)
            return
        self.project = project
        self._mark_dirty()
        self._invalidate_preview()
        self._refresh()
        self.message.setText("Shot updated.")

    def move_clip(self, origin: int, destination: int) -> None:
        if 0 <= origin < len(self.project.clips) and 0 <= destination < len(self.project.clips):
            self.project.clips.insert(destination, self.project.clips.pop(origin))
            self._mark_dirty()
            self._invalidate_preview()
            self.select_clip(destination)

    def shift_clip(self, direction: int) -> None:
        self.move_clip(self.selected, self.selected + direction)

    def delete_clip(self) -> None:
        if 0 <= self.selected < len(self.project.clips):
            self.project.clips.pop(self.selected)
            self._mark_dirty()
            self._invalidate_preview()
            self.select_clip(min(self.selected, len(self.project.clips) - 1))
            self._buttons()

    def _clear_player(self, message: str) -> None:
        self._pending_seek = None
        self._source_path = ""
        self.player.stop()
        self.player.setSource(QUrl())
        self.empty.setText(message)
        self.screen.setCurrentWidget(self.empty)
        self.play.setEnabled(False)
        self.seek.setEnabled(False)

    def _play_file(self, path: Path, milliseconds: int = 0) -> None:
        if not path.is_file():
            self._clear_player("This file is missing.")
            return
        encoded = str(path)
        self.play.setEnabled(True)
        self.seek.setEnabled(True)
        self.screen.setCurrentWidget(self.video)
        if encoded == self._source_path:
            self.player.setPosition(milliseconds)
        else:
            self._pending_seek = milliseconds
            self._source_path = encoded
            self.player.stop()
            self.player.setSource(QUrl.fromLocalFile(encoded))

    def _show_original(self, asset: Asset, milliseconds: int = 0) -> None:
        if asset.kind == "image":
            self._clear_player("Image unavailable.")
            self.picture = QPixmap(asset.path)
            if self.picture.isNull() and self.thumbnails.get(asset.path):
                self.picture.loadFromData(self.thumbnails[asset.path])
            if not self.picture.isNull():
                self.screen.setCurrentWidget(self.image)
                self._fit_image()
        else:
            self._play_file(Path(asset.path), milliseconds)

    def _source_selection(self, item, previous) -> None:
        asset = self._current_asset()
        if asset:
            self.source_mode.setChecked(True)
            self._show_original(asset)

    def _switch_monitor(self, button=None) -> None:
        if self.edit_mode.isChecked():
            if self.preview_path:
                self._play_file(self.preview_path, self._timeline_position)
            elif self.project.clips:
                self._clear_player("Render a preview to see the edited timeline.")
            else:
                self._clear_player("Import clips and generate an edit to start.")
            return
        if 0 <= self.selected < len(self.timeline.clips):
            shot = self.timeline.clips[self.selected]
            self._show_original(shot.asset, round(shot.clip.start * 1000))
        else:
            asset = self._current_asset()
            if asset:
                self._show_original(asset)
            else:
                self._clear_player("Select an original file from the media library.")

    def _media_status(self, status) -> None:
        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            if self._pending_seek is not None:
                desired, self._pending_seek = self._pending_seek, None
                self.player.setPosition(desired)

    def _playback_error(self, error, description: str) -> None:
        if error != QMediaPlayer.Error.NoError:
            self.message.setText(description or "This media could not be previewed.")
            LOG.info("Playback error: %s", description)

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        elif self._source_path:
            self.player.play()

    def _play_state(self, state) -> None:
        self.play.setText("Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play")

    def _duration(self, duration: int) -> None:
        self.seek.setMaximum(duration)
        self._position(self.player.position())

    def _position(self, position: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.setValue(position)
        self.time_label.setText(f"{_clock(position)} / {_clock(self.player.duration())}")
        if self.edit_mode.isChecked() and self.preview_path and self._source_path == str(self.preview_path):
            self._timeline_position = position
            self.timeline.time(position / 1000)

    def seek_timeline(self, seconds: float) -> None:
        self._timeline_position = round(seconds * 1000)
        self.timeline.time(seconds)
        if self.edit_mode.isChecked() and self.preview_path:
            self.player.setPosition(self._timeline_position)
            return
        if self.source_mode.isChecked():
            frame = min(round(seconds * self.timeline.fps),
                        max(0, round(self.timeline.seconds * self.timeline.fps) - 1))
            for i, shot in reversed(list(enumerate(self.timeline.clips))):
                if shot.start_frame <= frame < shot.start_frame + shot.frames:
                    self.select_clip(i, edit_tab=False)
                    source = shot.clip.start + (frame - shot.start_frame) / self.timeline.fps * shot.clip.speed
                    self._show_original(shot.asset, round(source * 1000))
                    break

    def _fit_image(self) -> None:
        if not self.picture.isNull():
            self.image.setPixmap(self.picture.scaled(
                self.screen.size() - QSize(8, 8), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "screen") and self.screen.currentWidget() == self.image:
            self._fit_image()

    def check_hardware(self) -> None:
        def done(value: bool) -> None:
            text = "NVIDIA H.264 encoding ready." if value else "NVIDIA H.264 unavailable here. Export uses CPU."
            self.hardware.setText(text)
            self.message.setText(text)

        self._start("Testing NVIDIA encoding", lambda progress, cancel: self.tools.nvenc_available(cancel), done)

    def _remember(self, path: Path) -> None:
        paths = self._recent_paths()
        resolved = str(path.resolve())
        self.settings.setValue("recent_projects", [resolved, *(p for p in paths if p != resolved)][:10])

    def _recent_paths(self) -> list[str]:
        value = self.settings.value("recent_projects", [])
        return [value] if isinstance(value, str) else list(value or [])

    def _populate_recent(self) -> None:
        self.recent.clear()
        for path in self._recent_paths():
            action = self.recent.addAction(Path(path).name)
            action.setToolTip(path)
            action.triggered.connect(lambda checked=False, name=path: self.open_project(Path(name)))
        if not self.recent.actions():
            self.recent.addAction("No recent projects").setEnabled(False)

    def save(self, *, choose: bool = False) -> bool:
        if self._job is not None:
            return False
        path = self.project_path
        if path is None or choose:
            name, _ = QFileDialog.getSaveFileName(
                self, "Save project", (path.name if path else self.project.name + PROJECT_SUFFIX),
                "AI Studio projects (*.studio.json)",
            )
            if not name:
                return False
            path = Path(name) if name.lower().endswith(PROJECT_SUFFIX) else Path(name + PROJECT_SUFFIX)
        return self.save_to(path)

    def save_to(self, path: Path) -> bool:
        snapshot = self._snapshot()
        snapshot.name = path.name[:-len(PROJECT_SUFFIX)]
        try:
            save_project(snapshot, path)
        except StudioError as exc:
            self._report_error(exc)
            return False
        self._remember(path)
        self.project = snapshot
        self.project_path = path
        self._dirty = False
        self._refresh()
        self.message.setText(f"Saved {path.name}")
        return True

    def _confirm_replace(self) -> bool:
        if self._job is not None:
            return False
        if not self._dirty:
            return True
        choice = QMessageBox.question(
            self, "Save current project?", "Save your changes before switching projects?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Save:
            return self.save()
        return choice == QMessageBox.StandardButton.Discard

    def new_project(self) -> None:
        if self._confirm_replace():
            self._replace_project(Project(preset="Custom"), None)

    def open_project(self, path: Path | None = None) -> None:
        if self._job is not None:
            return
        if path is None:
            selected, _ = QFileDialog.getOpenFileName(self, "Open project", "", "AI Studio projects (*.studio.json)")
            if not selected:
                return
            path = Path(selected)
        self._read_project(path, recover=False)

    def recover_draft(self) -> None:
        self._read_project(self.app_data / ("draft" + PROJECT_SUFFIX), recover=True)

    def _read_project(self, path: Path, recover: bool) -> None:
        if not self._confirm_replace():
            return
        if recover and not path.is_file():
            self.message.setText("No saved recovery draft.")
            return
        try:
            project = load_project(path)
        except StudioError as exc:
            self._report_error(exc)
            return
        self._replace_project(project, None if recover else path)
        if recover:
            self._mark_dirty()
        else:
            self._remember(path)
        visuals = [asset for asset in project.assets if asset.kind != "audio"]

        def load_thumbs(progress, cancel):
            images = {}
            for index, asset in enumerate(visuals):
                check_cancel(cancel)
                progress(index / len(visuals), f"Reading {asset.name}")
                try:
                    images[asset.path] = self.tools.thumbnail(asset, cancel)
                except Cancelled:
                    raise
                except StudioError as exc:
                    LOG.info("Thumbnail unavailable: %s", exc)
            return images

        def complete(images):
            self.thumbnails = images
            self._refresh()
            missing = [asset.name for asset in project.assets if not Path(asset.path).is_file()]
            self.message.setText(f"Missing source files: {', '.join(missing)}" if missing
                                 else f"Opened {project.name}")

        if visuals:
            self._start("Reading thumbnails", load_thumbs, complete)

    def _replace_project(self, project: Project, path: Path | None) -> None:
        self._invalidate_preview()
        self._clear_player("Import clips and generate an edit to start.")
        self.project = project
        self.project_path = path
        self.thumbnails.clear()
        self.selected = -1
        self._dirty = False
        self.edit_mode.setChecked(True)
        self._load_options()
        self._refresh()
        self.select_clip(-1)

    def closeEvent(self, event) -> None:
        if self._job is not None:
            self._closing = True
            self.cancel()
            event.ignore()
            return
        self._draft()
        self._clear_player("")
        try:
            self.scratch.cleanup()
        except OSError as exc:
            LOG.debug("Could not remove the preview cache: %s", exc)
        event.accept()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("AI Studio")
    app.setOrganizationName("AI Studio")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    app_data = Path(location) if location else Path(tempfile.gettempdir()) / "ai-studio"
    try:
        app_data.mkdir(parents=True, exist_ok=True)
        from logging.handlers import RotatingFileHandler

        log = RotatingFileHandler(app_data / "studio.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logging.getLogger().addHandler(log)
        logging.getLogger().setLevel(logging.INFO)
        tools = MediaTools()
    except (OSError, StudioError) as exc:
        QMessageBox.critical(None, "AI Studio setup", str(exc))
        return 1
    window = StudioWindow(tools, app_data, QSettings())
    window.show()
    return app.exec()
