"""A scrubbable, selectable strip of timeline blocks."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .project import PlacedClip

COLORS = ("#696ab0", "#547f96", "#7b63a3", "#487e7b", "#866c8f", "#77799f")


class Timeline(QWidget):
    selected = Signal(int)
    seek = Signal(float)
    moved = Signal(int, int)

    def __init__(self) -> None:
        super().__init__()
        self.clips: list[PlacedClip] = []
        self.fps = 30
        self.selection = -1
        self.cursor = 0.0
        self.seconds = 0.0
        self.origin = 23
        self.scale = 88.0
        self.drag_index = -1
        self.drag_x = 0.0
        self.setFixedHeight(122)
        self.setMinimumWidth(705)
        self.setToolTip("Click a shot to select it. Drag to reorder it. Click the ruler to seek.")

    def load(self, clips: list[PlacedClip], fps: int, selection: int) -> None:
        self.clips, self.fps, self.selection = clips, fps, selection
        self.seconds = (clips[-1].start_frame + clips[-1].frames) / fps if clips else 0
        self.setMinimumWidth(max(705, int(self.seconds * self.scale + self.origin * 2)))
        self.update()

    def time(self, seconds: float) -> None:
        self.cursor = seconds
        self.update()

    def _left(self, shot: PlacedClip) -> float:
        return self.origin + shot.start_frame / self.fps * self.scale

    def _box(self, shot: PlacedClip) -> QRectF:
        return QRectF(self._left(shot), 42, max(3, shot.frames / self.fps * self.scale - 2), 51)

    def _index(self, point: QPointF) -> int:
        return next((i for i in range(len(self.clips) - 1, -1, -1)
                     if self._box(self.clips[i]).contains(point)), -1)

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QColor("#131722"))
            painter.fillRect(QRectF(0, 30, self.width(), 1), QColor("#30364a"))
            metrics = QFontMetrics(painter.font())
            if not self.clips:
                painter.setPen(QColor("#9ba5bd"))
                painter.drawText(23, 65, "Generate an edit to see the timeline.")
                return
            for sec in range(math.ceil(self.seconds) + 1):
                x = self.origin + sec * self.scale
                painter.setPen(QColor("#343d54"))
                painter.drawLine(QPointF(x, 25), QPointF(x, 104))
                painter.setPen(QColor("#a0aac0"))
                painter.drawText(QPointF(x + 3, 19), f"{sec // 60:02}:{sec % 60:02}")
            for i, shot in enumerate(self.clips):
                rect = self._box(shot)
                color = QColor(COLORS[i % len(COLORS)])
                painter.setBrush(color if i == self.selection else color.darker(137))
                painter.setPen(QPen(QColor("#dcddff") if i == self.selection else color, 1))
                painter.drawRoundedRect(rect, 6, 6)
                if rect.width() > 28:
                    painter.setPen(QColor("#f4f3ff"))
                    label_width = max(10, int(rect.width()) - 13)
                    name = metrics.elidedText(shot.asset.name, Qt.TextElideMode.ElideRight, label_width)
                    painter.drawText(QPointF(rect.x() + 7, 62), name)
                    painter.setPen(QColor("#d6d8ee"))
                    label = f"{shot.frames / self.fps:.2f}s"
                    painter.drawText(QPointF(rect.x() + 7, 81), metrics.elidedText(
                        label, Qt.TextElideMode.ElideRight, label_width
                    ))
                if shot.incoming:
                    painter.fillRect(QRectF(rect.x(), rect.y() + 3, shot.incoming / self.fps * self.scale,
                                            rect.height() - 6), QColor(216, 221, 255, 40))
            x = self.origin + max(0, min(self.seconds, self.cursor)) * self.scale
            painter.setPen(QPen(QColor("#c4c6ff"), 1.6))
            painter.drawLine(QPointF(x, 26), QPointF(x, 104))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self.clips:
            return
        point = event.position()
        index = self._index(point)
        if index >= 0:
            self.drag_index, self.drag_x = index, point.x()
            self.selected.emit(index)
        else:
            self.seek.emit(max(0.0, min(self.seconds, (point.x() - self.origin) / self.scale)))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        point = event.position()
        original = self.drag_index
        self.drag_index = -1
        if original < 0 or abs(self.drag_x - point.x()) < 12:
            return
        target = self._index(point)
        if target < 0 and point.x() > self._left(self.clips[-1]):
            target = len(self.clips) - 1
        if target >= 0 and target != original:
            self.moved.emit(original, target)
