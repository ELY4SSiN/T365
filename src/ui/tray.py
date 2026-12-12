"""Windows System Tray integration with dynamic status icon and native notifications."""

from __future__ import annotations

from collections import deque
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from src.alerts.notifier import AlertEvent
from src.models import AlertSeverity, PrinterSnapshot, PrinterState
from src.ui.icons import create_plotter_icon


class SystemTrayController(QObject):
    """Manages the persistent Windows system tray icon, menu, and toast alerts."""

    show_requested = Signal()
    refresh_requested = Signal()
    open_ews_requested = Signal()
    phone_requested = Signal()
    settings_requested = Signal()
    toggle_mute_requested = Signal(bool)
    quit_requested = Signal()

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.tray = QSystemTrayIcon(create_plotter_icon(PrinterState.OFFLINE, 64), self)
        self.tray.setToolTip("HP DesignJet T630 Monitor — Starting...")

        self._menu = QMenu()
        self.act_show = QAction("Open Dashboard", self._menu)
        self.act_show.triggered.connect(self.show_requested.emit)
        self._menu.addAction(self.act_show)

        self.act_refresh = QAction("Refresh Now", self._menu)
        self.act_refresh.triggered.connect(self.refresh_requested.emit)
        self._menu.addAction(self.act_refresh)

        self.act_ews = QAction("Open Printer Web Interface", self._menu)
        self.act_ews.triggered.connect(self.open_ews_requested.emit)
        self._menu.addAction(self.act_ews)

        self.act_phone = QAction("Phone Dashboard / QR Code...", self._menu)
        self.act_phone.triggered.connect(self.phone_requested.emit)
        self._menu.addAction(self.act_phone)

        self._menu.addSeparator()

        self.act_mute = QAction("Mute Notifications", self._menu)
        self.act_mute.setCheckable(True)
        self.act_mute.toggled.connect(self.toggle_mute_requested.emit)
        self._menu.addAction(self.act_mute)

        self.act_settings = QAction("Settings...", self._menu)
        self.act_settings.triggered.connect(self.settings_requested.emit)
        self._menu.addAction(self.act_settings)

        self._menu.addSeparator()

        self.act_quit = QAction("Exit Monitor", self._menu)
        self.act_quit.triggered.connect(self.quit_requested.emit)
        self._menu.addAction(self.act_quit)

        self.tray.setContextMenu(self._menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.messageClicked.connect(self.show_requested.emit)

        # Queue consecutive notifications so Windows Action Center displays every job event
        # without overwriting back-to-back toasts, even when the main window is open.
        self._toast_queue: deque[AlertEvent] = deque()
        self._toast_timer = QTimer(self)
        self._toast_timer.setInterval(1400)
        self._toast_timer.timeout.connect(self._flush_next_toast)

    def show(self) -> None:
        self.tray.show()

    def hide(self) -> None:
        self.tray.hide()

    def set_muted(self, muted: bool) -> None:
        self.act_mute.blockSignals(True)
        self.act_mute.setChecked(muted)
        self.act_mute.blockSignals(False)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_requested.emit()

    def update_from_snapshot(self, snap: PrinterSnapshot) -> None:
        self.tray.setIcon(create_plotter_icon(snap.state, 64))

        lines = [f"HP DesignJet T630 ({snap.printer_ip})"]
        lines.append(f"Status: {snap.state.value} — {snap.state_reason}")
        if snap.active_job:
            fname = snap.active_job.filename
            if len(fname) > 42:
                fname = fname[:39] + "..."
            lines.append(f"Job: {fname}")
        roll = snap.primary_roll
        if roll:
            roll_txt = f"Loaded ({roll.media_type})" if roll.is_loaded else "EMPTY"
            lines.append(f"Roll: {roll_txt}")
        if snap.inks:
            ink_str = " ".join(
                f"{c.color_code}:{c.level_percent}%" if c.level_percent is not None else f"{c.color_code}:?"
                for c in snap.inks
            )
            lines.append(f"Ink: {ink_str}")

        # Windows tray tooltip max length is ~127 chars in older shells; keep concise
        tooltip = "\n".join(lines)[:125]
        self.tray.setToolTip(tooltip)

    def show_alert(self, event: AlertEvent) -> None:
        if not self.tray.isVisible():
            return
        if not self._toast_timer.isActive() and not self._toast_queue:
            self._emit_toast(event)
            self._toast_timer.start()
        else:
            self._toast_queue.append(event)
            if not self._toast_timer.isActive():
                self._toast_timer.start()

    def _flush_next_toast(self) -> None:
        if not self._toast_queue:
            self._toast_timer.stop()
            return
        event = self._toast_queue.popleft()
        self._emit_toast(event)

    def _emit_toast(self, event: AlertEvent) -> None:
        if not self.tray.isVisible():
            return
        if event.severity in (AlertSeverity.CRITICAL, AlertSeverity.ERROR):
            icon = QSystemTrayIcon.MessageIcon.Critical
        elif event.severity == AlertSeverity.WARNING:
            icon = QSystemTrayIcon.MessageIcon.Warning
        else:
            icon = QSystemTrayIcon.MessageIcon.Information
        self.tray.showMessage(event.title, event.message, icon, 7000)
