"""Programmatic crisp vector icons for the application window and system tray."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap

from src.models import PrinterState

STATE_BADGE_COLORS: dict[PrinterState, str] = {
    PrinterState.READY: "#22C55E",
    PrinterState.PRINTING: "#3B82F6",
    PrinterState.WARNING: "#F59E0B",
    PrinterState.ERROR: "#EF4444",
    PrinterState.OFFLINE: "#64748B",
}


def create_plotter_icon(state: PrinterState = PrinterState.READY, size: int = 64) -> QIcon:
    """Draw a clean minimalist wide-format plotter icon with a live status dot."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    # Dark slate rounded tile background
    bg_rect = QRectF(s * 0.06, s * 0.06, s * 0.88, s * 0.88)
    painter.setBrush(QBrush(QColor("#1E293B")))
    painter.setPen(QPen(QColor("#334155"), max(1.5, s * 0.03)))
    painter.drawRoundedRect(bg_rect, s * 0.22, s * 0.22)

    # Wide-format plotter body
    body_rect = QRectF(s * 0.17, s * 0.30, s * 0.66, s * 0.24)
    painter.setBrush(QBrush(QColor("#E2E8F0")))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(body_rect, s * 0.06, s * 0.06)

    # Top paper roll cylinder
    roll_rect = QRectF(s * 0.25, s * 0.19, s * 0.50, s * 0.11)
    painter.setBrush(QBrush(QColor("#94A3B8")))
    painter.drawRoundedRect(roll_rect, s * 0.04, s * 0.04)

    # Emerging CAD blueprint sheet
    sheet_rect = QRectF(s * 0.27, s * 0.50, s * 0.46, s * 0.27)
    painter.setBrush(QBrush(QColor("#FFFFFF")))
    painter.drawRoundedRect(sheet_rect, s * 0.03, s * 0.03)

    # Blueprint CAD lines on sheet
    painter.setPen(QPen(QColor("#3B82F6"), max(1.0, s * 0.032)))
    painter.drawLine(int(s * 0.33), int(s * 0.58), int(s * 0.67), int(s * 0.58))
    painter.drawLine(int(s * 0.33), int(s * 0.65), int(s * 0.57), int(s * 0.65))
    painter.drawLine(int(s * 0.33), int(s * 0.71), int(s * 0.62), int(s * 0.71))

    # Plotter stand legs
    painter.setPen(QPen(QColor("#64748B"), max(1.5, s * 0.045)))
    painter.drawLine(int(s * 0.22), int(s * 0.54), int(s * 0.22), int(s * 0.80))
    painter.drawLine(int(s * 0.78), int(s * 0.54), int(s * 0.78), int(s * 0.80))

    # Live status indicator dot (bottom-right)
    badge_color = QColor(STATE_BADGE_COLORS.get(state, "#64748B"))
    dot_r = s * 0.16
    dot_rect = QRectF(s - dot_r * 2 - s * 0.04, s - dot_r * 2 - s * 0.04, dot_r * 2, dot_r * 2)
    painter.setBrush(QBrush(badge_color))
    painter.setPen(QPen(QColor("#0F172A"), max(1.5, s * 0.04)))
    painter.drawEllipse(dot_rect)

    painter.end()
    return QIcon(pixmap)
