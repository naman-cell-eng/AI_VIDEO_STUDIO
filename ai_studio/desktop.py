"""Desktop controls for local planning, MP4 rendering and Resolve handoff."""

from __future__ import annotations

import logging
import sys
import tempfile
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import QObject, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QProgressBar, QPushButton, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from . import __version__
from .delivery import DeliveryOptions, DeliveryResult, render_mp4
from .director import PRESETS, generate
from .media import AUDIO, MEDIA_EXTENSIONS, MediaTools, check_cancel
from .project import (
    FRAME_RATES, PROJECT_SUFFIX, RATIOS, RESOLUTIONS, Asset, Cancelled, Export, Project, StudioError,
    load_project, save_project,
)
from .resolve import RESOLVE_FORMATS, ResolveExport, export_resolve, prepare_resolve
from .resolve_diagnostics import TimelineCheck, check_timeline, make_demo

LOG = logging.getLogger(__name__)
MEDIA_PATTERN = " ".join("*" + item for item in sorted(MEDIA_EXTENSIONS))
AUDIO_PATTERN = " ".join("*" + item for item in sorted(AUDIO))


def _label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _button(title: str, action) -> QPushButton:
    widget = QPushButton(title)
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
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(13, 12, 13, 12)
    layout.setSpacing(9)
    return frame, layout


class JobSignals(QObject):
    progress = Signal(float, str)
    finished = Signal(object, object)


class StudioWindow(QMainWindow):

    def __init__(self, tools: MediaTools, app_data: Path, settings: QSettings) -> None:
        super().__init__()
        self.tools = tools
        self.app_data = app_data
        self.settings = settings
        self.project = Project()
        self.project_path: Path | None = None
        self.last_video: Path | None = None
        self.thumbnails: dict[str, bytes] = {}
        self._loading = False
        self._closing = False
        self._job: Event | None = None
        self._after_job = None
        self._dirty = False
        self.job_signals = JobSignals(self)
        self.job_signals.progress.connect(self._progress)
        self.job_signals.finished.connect(self._finished)
        self.autosave = QTimer(self, singleShot=True, interval=500)
        self.autosave.timeout.connect(self._draft)

        self.setWindowTitle("AI Studio")
        self.resize(980, 690)
        self.setMinimumSize(760, 590)
        self.setAcceptDrops(True)
        self._menus()
        self._layout()
        self._load_options()
        self._refresh()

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
        self.mp4_export_action = project.addAction(
            "Export current cuts as MP4…", lambda: self.mp4_dialog(plan=False)
        )
        self.resolve_export_action = project.addAction(
            "Export current cuts to Resolve…", lambda: self.resolve_dialog(plan=False)
        )
        project.addSeparator()
        project.addAction("E&xit", "Ctrl+Q", self.close)
        help_menu = self.menuBar().addMenu("&Help")
        self.check_action = help_menu.addAction("Check Resolve XML…", self.check_resolve_dialog)
        self.demo_action = help_menu.addAction("Generate Resolve test files…", self.resolve_demo_dialog)
        help_menu.addAction("About AI Studio", lambda: QMessageBox.about(
            self, "About AI Studio", f"AI Studio {__version__}\nLocal video editing and Resolve timeline export."
        ))

    def _layout(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(14, 12, 14, 12)
        header = QHBoxLayout()
        header.addWidget(_label("AI Studio"))
        self.project_name = _label("")
        header.addWidget(self.project_name)
        header.addStretch()
        self.resolve_button = _button("Generate Resolve timeline…", self.resolve_dialog)
        header.addWidget(self.resolve_button)
        self.mp4_button = _button("Generate MP4…", self.mp4_dialog)
        self.mp4_button.setToolTip("Plan a new edit from your media and prompt, then render it locally.")
        self.mp4_button.setDefault(True)
        header.addWidget(self.mp4_button)
        layout.addLayout(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.library_panel = self._library()
        self.plan_panel = self._planner()
        splitter.addWidget(self.library_panel)
        splitter.addWidget(self.plan_panel)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([275, 680])
        layout.addWidget(splitter, 1)

        status = QHBoxLayout()
        self.message = _label("Import source footage and choose a soundtrack.")
        self.message.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFixedWidth(130)
        self.bar.setTextVisible(False)
        self.cancel_button = _button("Cancel", self.cancel)
        self.open_video_button = _button("Open last MP4", self.open_video)
        status.addWidget(self.message, 1)
        status.addWidget(self.open_video_button)
        status.addWidget(self.bar)
        status.addWidget(self.cancel_button)
        layout.addLayout(status)

    def _library(self) -> QFrame:
        frame, layout = _panel()
        frame.setMinimumWidth(210)
        frame.setMaximumWidth(380)
        heading = QHBoxLayout()
        heading.addWidget(_label("Media"), 1)
        heading.addWidget(_button("Import…", self.import_dialog))
        layout.addLayout(heading)
        self.media_hint = _label("Drop videos or images here")
        layout.addWidget(self.media_hint)
        self.library = QListWidget()
        self.library.setIconSize(QSize(69, 43))
        layout.addWidget(self.library, 1)
        row = QHBoxLayout()
        row.addWidget(_button("Use as music", self.use_selected_music))
        row.addWidget(_button("Remove", self.remove_media))
        layout.addLayout(row)
        self.music_label = _label("No music selected")
        self.music_label.setWordWrap(True)
        layout.addWidget(self.music_label)
        row = QHBoxLayout()
        row.addWidget(_button("Choose music…", self.music_dialog))
        row.addWidget(_button("Clear", self.clear_music))
        layout.addLayout(row)
        return frame

    def _planner(self) -> QFrame:
        frame, layout = _panel()
        layout.addWidget(_label("Creative direction"))
        self.prompt = QTextEdit()
        self.prompt.setAcceptRichText(False)
        self.prompt.setPlaceholderText("30-second cinematic reel\nVertical 9:16, beat-synced cuts")
        self.prompt.setMaximumHeight(100)
        layout.addWidget(self.prompt)
        self.preset = _choices(PRESETS)
        self.target = _number(1, 600, 1, " s")
        self.title = QLineEdit()
        self.title.setPlaceholderText("Optional timeline name")
        self.title.setMaxLength(120)
        self.ratio = _choices(RATIOS)
        self.resolution = _choices(RESOLUTIONS)
        self.fps = _choices(FRAME_RATES)
        self.keep_source_audio = QCheckBox("Keep camera audio under the soundtrack")
        self.compatible_media = QCheckBox("Prepare compatible media for Resolve")
        self.compatible_media.setToolTip("Create separate H.264 or PNG copies for selected sources that need conversion.")
        form = QFormLayout()
        for title, widget in (("Preset", self.preset), ("Duration", self.target), ("Timeline name", self.title),
                              ("Aspect ratio", self.ratio), ("Short edge", self.resolution), ("FPS", self.fps)):
            form.addRow(title, widget)
        form.addRow(self.keep_source_audio)
        form.addRow(self.compatible_media)
        layout.addLayout(form)
        self.export_summary = _label("")
        output = QHBoxLayout()
        output.addWidget(self.export_summary, 1)
        output.addWidget(_label("MP4 framing"))
        self.framing = QComboBox()
        self.framing.addItem("Fill · crop edges", "fill")
        self.framing.addItem("Fit · keep full frame", "fit")
        output.addWidget(self.framing)
        layout.addLayout(output)

        self.vision = self._model_field(layout, "Optional local CLIP model", "Choose CLIP folder")
        self.subtitles = self._model_field(layout, "Optional local Whisper model for subtitles",
                                           "Choose Whisper folder")

        self.notes = QTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setPlaceholderText("The suggested cuts and analysis notes will appear here.")
        layout.addWidget(self.notes, 1)

        self.prompt.textChanged.connect(self._changed)
        self.title.textChanged.connect(self._changed)
        self.vision.textChanged.connect(self._changed)
        self.subtitles.textChanged.connect(self._changed)
        self.target.valueChanged.connect(self._changed)
        self.keep_source_audio.toggled.connect(self._changed)
        self.compatible_media.toggled.connect(self._changed)
        for widget in (self.preset, self.ratio, self.resolution, self.fps):
            widget.currentIndexChanged.connect(self._changed)
        return frame

    def _model_field(self, layout: QVBoxLayout, hint: str, title: str) -> QLineEdit:
        field = QLineEdit()
        field.setPlaceholderText(hint)

        def choose() -> None:
            path = QFileDialog.getExistingDirectory(self, title)
            if path:
                field.setText(path)

        row = QHBoxLayout()
        row.addWidget(field, 1)
        row.addWidget(_button(title + "…", choose))
        layout.addLayout(row)
        return field

    def _load_options(self) -> None:
        self._loading = True
        project = self.project
        self.prompt.setPlainText(project.prompt)
        self.title.setText(project.title)
        self.target.setValue(project.target)
        self.vision.setText(project.vision_model)
        self.subtitles.setText(project.subtitle_model)
        self.keep_source_audio.setChecked(project.keep_source_audio)
        self.compatible_media.setChecked(project.prepare_media)
        for widget, value in ((self.preset, project.preset), (self.ratio, project.export.ratio),
                              (self.resolution, project.export.resolution), (self.fps, project.export.fps)):
            widget.setCurrentIndex(max(0, widget.findData(value)))
        self._loading = False
        self._summarize_export()

    def _output_settings(self) -> Export:
        return Export(self.ratio.currentData(), self.resolution.currentData(), self.fps.currentData())

    def _summarize_export(self) -> None:
        settings = self._output_settings()
        width, height = settings.dimensions()
        self.export_summary.setText(f"{width} × {height} · {settings.fps} fps")

    def _snapshot(self) -> Project:
        project = self.project.copy()
        project.prompt = self.prompt.toPlainText()
        project.title = self.title.text().strip()
        project.preset = self.preset.currentData()
        project.target = self.target.value()
        project.export = self._output_settings()
        project.vision_model = self.vision.text().strip()
        project.subtitle_model = self.subtitles.text().strip()
        project.keep_source_audio = self.keep_source_audio.isChecked()
        project.prepare_media = self.compatible_media.isChecked()
        return project

    def _changed(self, *args) -> None:
        if not self._loading:
            self._summarize_export()
            self._mark_dirty()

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

    def _refresh(self) -> None:
        self.project_name.setText(self.project.name + (" *" if self._dirty else ""))
        self.music_label.setText(Path(self.project.music).name if self.project.music else "No music selected")
        self.music_label.setToolTip(self.project.music)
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
        can_generate = idle and any(asset.kind in ("image", "video") for asset in self.project.assets)
        self.resolve_button.setEnabled(can_generate)
        self.mp4_button.setEnabled(can_generate)
        self.mp4_export_action.setEnabled(idle and bool(self.project.clips))
        self.open_video_button.setVisible(idle and self.last_video is not None)
        self.resolve_export_action.setEnabled(idle and bool(self.project.clips))
        self.check_action.setEnabled(idle)
        self.demo_action.setEnabled(idle)
        self.library_panel.setEnabled(idle)
        self.plan_panel.setEnabled(idle)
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
        fps = self.project.export.fps
        placed = self.project.placements()
        lines = list(self.project.notes)
        if placed:
            duration = (placed[-1].start_frame + placed[-1].frames) / fps
            lines += ["", f"{len(placed)} shots · {duration:.2f}s"]
            for shot in placed:
                source = shot.asset.name
                if shot.asset.kind == "video":
                    source += f" from {shot.clip.start:.2f}s"
                lines.append(f"{shot.start_frame / fps:06.2f}s · {source} · {shot.frames / fps:.2f}s")
        self.notes.setPlainText("\n".join(lines).strip())

    def _start(self, label, work, success) -> None:
        if self._job is not None:
            return
        self._job = Event()
        cancel = self._job
        self._after_job = success
        self.message.setToolTip("")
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
            if errors:
                self.project.notes.extend(errors)
            self._refresh()
            self.message.setText(f"Imported {len(items)} files" + (f" · {len(errors)} skipped" if errors else ""))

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
            self._refresh()

    def clear_music(self) -> None:
        if self.project.music:
            self.project.music = ""
            self._mark_dirty()
            self._refresh()

    def remove_media(self) -> None:
        asset = self._current_asset()
        if asset is None:
            return
        regenerate = any(clip.asset == asset.path for clip in self.project.clips)
        if regenerate:
            self.project.clips.clear()
        if self.project.music == asset.path:
            self.project.music = ""
        self.project.assets.remove(asset)
        self.thumbnails.pop(asset.path, None)
        self._mark_dirty()
        self._refresh()
        if regenerate:
            self.message.setText("Source removed from this plan. Generate a new timeline when ready.")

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

    def _apply_plan(self, project: Project) -> None:
        self.project = project
        self._load_options()
        self._mark_dirty()
        self._draft()
        self._refresh()

    def check_resolve_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Check timeline", "", "Resolve timelines (*.xml *.fcpxml)")
        if not path:
            return

        def complete(result: TimelineCheck) -> None:
            if result.problems:
                QMessageBox.warning(self, "Resolve file check", "\n".join(result.lines()))
            else:
                QMessageBox.information(self, "Resolve file check", "\n".join(
                    [*result.lines(), "Open the timeline in Resolve to confirm playback."]
                ))

        self._start("Checking XML and media paths", lambda _progress, _cancel: check_timeline(Path(path)),
                    complete)

    def resolve_demo_dialog(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Choose where to create the Resolve test folder")
        if not directory:
            return
        destination = Path(directory) / "AI Studio Resolve Test"

        def complete(result: ResolveExport) -> None:
            self.message.setText("Test reel ready. Import the XML in Resolve.")
            QMessageBox.information(self, "Resolve test reel", str(result.path))

        self._start("Creating test footage", lambda progress, cancel: make_demo(
            destination, self.tools, progress=progress, cancel=cancel
        ), complete)

    def mp4_dialog(self, *, plan: bool = True) -> None:
        directory = self.settings.value("export_directory", str(Path.home()), type=str)
        default = Path(directory) / (self.project.name + ".mp4")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save video", str(default), "MP4 video (*.mp4)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        output = Path(path if path.lower().endswith(".mp4") else path + ".mp4")
        if output.exists() or output.is_symlink():
            self._report_error(StudioError(f"{output.name} already exists. Choose a new filename."))
            return
        project = self._snapshot()
        options = DeliveryOptions(encoder="auto", framing=self.framing.currentData())

        def work(progress, cancel) -> tuple[Project, DeliveryResult]:
            edit = project
            if plan:
                edit = generate(project, self.tools, lambda ratio, label: progress(.35 * ratio, label), cancel)
            check_cancel(cancel)
            offset = .35 if plan else 0
            result = render_mp4(
                edit, output, self.tools, options, cancel=cancel,
                progress=lambda ratio, label: progress(offset + (1 - offset) * ratio, label),
            )
            return edit, result

        def complete(payload: tuple[Project, DeliveryResult]) -> None:
            edit, result = payload
            self.last_video = result.path
            self.settings.setValue("export_directory", str(result.path.parent))
            self.open_video_button.setToolTip(str(result.path))
            if plan:
                self._apply_plan(edit)
            else:
                self._refresh_timeline()
                self._buttons()
            encoder = "NVIDIA" if result.encoder == "h264_nvenc" else "CPU"
            self.message.setText(f"Saved {result.path.name} · {float(result.duration):.2f}s · {encoder}")
            self.message.setToolTip(str(result.path))
            if result.notes:
                self.notes.setPlainText("\n".join([self.notes.toPlainText(), "", *result.notes]))

        self.last_video = None
        self._start("Preparing MP4", work, complete)

    def open_video(self) -> None:
        if self.last_video is None:
            return
        if not self.last_video.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_video))):
            self._report_error(StudioError(f"Could not open the video at {self.last_video}"))

    def resolve_dialog(self, *, plan: bool = True) -> None:
        directory = self.settings.value("export_directory", str(Path.home()), type=str)
        default = str(Path(directory) / (self.project.name + ".xml"))
        path, selected = QFileDialog.getSaveFileName(
            self, "Save Resolve timeline", default,
            "Resolve XML (*.xml);;Final Cut Pro XML (*.fcpxml)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            extension = ".fcpxml" if "(*.fcpxml)" in selected else ".xml"
            output = Path(path if Path(path).suffix.lower() in RESOLVE_FORMATS else path + extension)
            self.resolve_to(output, plan=plan)

    def resolve_to(self, output: Path, *, plan: bool = True) -> None:
        project = self._snapshot()

        def work(progress, cancel) -> tuple[Project, ResolveExport]:
            if not plan:
                return project, export_resolve(project, output, self.tools, progress=progress, cancel=cancel)
            return prepare_resolve(project, output, self.tools, progress=progress, cancel=cancel)

        def complete(payload: tuple[Project, ResolveExport]) -> None:
            edit, result = payload
            if plan:
                self._apply_plan(edit)
            self.settings.setValue("export_directory", str(result.path.parent))
            suffix = " Subtitle file saved." if result.captions else ""
            self.message.setText(f"Saved {result.path.name} · {result.frames / result.fps:.2f}s · "
                                 "In Resolve, choose File → Import → Timeline." + suffix)
            paths = [str(path) for path in (result.path, result.soundtrack, result.captions, result.media_folder) if path]
            self.message.setToolTip("\n".join([*paths, *result.notes]))

        self._start("Preparing Resolve edit", work, complete)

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
            self._replace_project(Project(), None)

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
        self.project = project
        self.project_path = path
        self.last_video = None
        self.thumbnails.clear()
        self._dirty = False
        self._load_options()
        self._refresh()

    def closeEvent(self, event) -> None:
        if self._job is not None:
            self._closing = True
            self.cancel()
            event.ignore()
            return
        self._draft()
        event.accept()

def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("AI Studio")
    app.setOrganizationName("AI Studio")
    app.setStyle("Fusion")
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
