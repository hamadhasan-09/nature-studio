"""Minimalist dark forest-slate theme and programmatic app icon for PySide6."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap

DARK_QSS = """
QWidget {
    background-color: #0c100f;
    color: #e6ece9;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog {
    background-color: #0c100f;
}
QFrame#card, QGroupBox {
    background-color: #131917;
    border: 1px solid #25312d;
    border-radius: 10px;
}
QGroupBox {
    margin-top: 10px;
    padding: 12px;
    font-weight: 600;
    color: #cfe0d8;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 4px;
}
QTabWidget::pane {
    border: 1px solid #25312d;
    border-radius: 8px;
    background-color: #101614;
    padding: 8px;
}
QTabBar::tab {
    background-color: #131917;
    color: #8b9a94;
    border: 1px solid #25312d;
    border-bottom: none;
    padding: 8px 14px;
    margin-right: 4px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
}
QTabBar::tab:selected {
    background-color: #1d2c26;
    color: #d7ece2;
    border-color: #4f806b;
}
QPushButton {
    background-color: #1b2421;
    color: #e6ece9;
    border: 1px solid #2c3a35;
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 500;
}
QPushButton:hover { background-color: #24312c; }
QPushButton:disabled { color: #5b6964; border-color: #1d2522; }
QPushButton#primary {
    background-color: #6ea88f;
    color: #09130f;
    border-color: #6ea88f;
    font-weight: 600;
}
QPushButton#primary:hover { background-color: #7eb89f; }
QPushButton#warn {
    background-color: #362c18;
    color: #f0d39d;
    border-color: #7a5f2b;
}
QPushButton#danger {
    background-color: #351d1d;
    color: #f0b1b1;
    border-color: #7a3b3b;
}
QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QTextEdit, QPlainTextEdit {
    background-color: #171f1d;
    color: #e6ece9;
    border: 1px solid #293632;
    border-radius: 6px;
    padding: 6px 8px;
}
QTableWidget {
    background-color: #131917;
    alternate-background-color: #161d1b;
    border: 1px solid #25312d;
    border-radius: 8px;
    gridline-color: #1f2a26;
}
QHeaderView::section {
    background-color: #18211e;
    color: #8b9a94;
    border: none;
    border-bottom: 1px solid #25312d;
    padding: 7px 8px;
    font-weight: 600;
}
QTableWidget::item:selected {
    background-color: #233830;
    color: #e9f5ef;
}
QLabel#title {
    font-size: 20px;
    font-weight: 600;
}
QLabel#muted {
    color: #8b9a94;
    font-size: 12px;
}
QLabel#statValue {
    font-size: 24px;
    font-weight: 600;
    color: #e6ece9;
}
QLabel#badgeOk {
    background-color: #193027;
    color: #b7e3cf;
    border: 1px solid #3f765f;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#badgeWarn {
    background-color: #332916;
    color: #f0d39d;
    border: 1px solid #7f642c;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#badgeStop {
    background-color: #301c1c;
    color: #efb2b2;
    border: 1px solid #773a3a;
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
QStatusBar {
    background-color: #111715;
    border-top: 1px solid #25312d;
    color: #8b9a94;
}
"""


def create_studio_icon(size: int = 64) -> QIcon:
    """Render a crisp minimalist Nature Studio icon programmatically."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#244236"))
    grad.setColorAt(1.0, QColor("#6ea88f"))
    painter.setBrush(grad)
    painter.setPen(QPen(QColor("#a8d6c2"), 1.5))
    margin = 4
    painter.drawRoundedRect(margin, margin, size - margin * 2, size - margin * 2, 14, 14)

    # Minimalist horizon & mountain peak line
    painter.setPen(QPen(QColor("#e8f4ee"), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawLine(14, 42, 27, 25)
    painter.drawLine(27, 25, 36, 36)
    painter.drawLine(36, 36, 44, 28)
    painter.drawLine(44, 28, 50, 42)
    painter.drawLine(14, 46, 50, 46)
    painter.end()
    return QIcon(pixmap)
