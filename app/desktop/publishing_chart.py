"""Small native chart of actual published-post observations."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class PublishingChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.values: list[tuple[str, float]] = []
        self.setMinimumHeight(130)

    def set_values(self, values: list[tuple[str, float]]) -> None:
        self.values = values[-8:]
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#111827"))
        painter.setPen(QPen(QColor("#526177"), 1))
        painter.drawLine(34, self.height() - 28, self.width() - 12, self.height() - 28)
        if not self.values:
            painter.setPen(QColor("#9aa8b8"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Actual post metrics will appear here when available")
            return
        maximum = max(value for _, value in self.values) or 1
        slot = max(32, (self.width() - 54) // len(self.values))
        for index, (label, value) in enumerate(self.values):
            x = 40 + index * slot
            height = int((self.height() - 54) * value / maximum)
            y = self.height() - 29 - height
            painter.fillRect(x, y, max(12, slot - 10), height, QColor("#4db6ac"))
            painter.setPen(QColor("#d5dee9"))
            painter.drawText(x - 2, self.height() - 8, label[:12])
            painter.drawText(x, max(12, y - 4), f"{value:.0f}")
