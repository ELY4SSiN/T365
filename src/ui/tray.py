"""Windows System Tray integration with dynamic status icon, queued toasts, and i18n."""

from __future__ import annotations

from collections import deque
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from src.alerts.notifier import AlertEvent
from src.i18n import tr, tr_media_type, tr_state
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
        self.tray.setToolTip(tr("tray_starting"))

        self._menu = QMenu()
        self.act_show = QAction(tr("tray_open"), self._menu)
        self.act_show.triggered.connect(self.show_requested.emit)
        self._menu.addAction(self.act_show)

        self.act_refresh = QAction(tr("tray_refresh"), self._menu)
        self.act_refresh.triggered.connect(self.refresh_requested.emit)
        self._menu.addAction(self.act_refresh)

        self.act_ews = QAction(tr("tray_web"), self._menu)
        self.act_ews.triggered.connect(self.open_ews_requested.emit)
        self._menu.addAction(self.act_ews)

        self.act_phone = QAction(tr("tray_phone"), self._menu)
        self.act_phone.triggered.connect(self.phone_requested.emit)
        self._menu.addAction(self.act_phone)

        self._menu.addSeparator()

        self.act_mute = QAction(tr("tray_mute"), self._menu)
        self.act_mute.setCheckable(True)
        self.act_mute.toggled.connect(self.toggle_mute_requested.emit)
        self._menu.addAction(self.act_mute)

        self.act_settings = QAction(tr("tray_settings"), self._menu)
        self.act_settings.triggered.connect(self.settings_requested.emit)
        self._menu.addAction(self.act_settings)

        self._menu.addSeparator()

        self.act_quit = QAction(tr("tray_quit"), self._menu)
        self.act_quit.triggered.connect(self.quit_requested.emit)
        self._menu.addAction(self.act_quit)

        self.tray.setContextMenu(self._menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.messageClicked.connect(self.show_requested.emit)

        self._toast_queue: deque[AlertEvent] = deque()
        self._toast_timer = QTimer(self)
        self._toast_timer.setInterval(1400)
        self._toast_timer.timeout.connect(self._flush_next_toast)

    def retranslate_ui(self) -> None:
        self.act_show.setText(tr("tray_open"))
        self.act_refresh.setText(tr("tray_refresh"))
        self.act_ews.setText(tr("tray_web"))
        self.act_phone.setText(tr("tray_phone"))
        self.act_mute.setText(tr("tray_mute"))
        self.act_settings.setText(tr("tray_settings"))
        self.act_quit.setText(tr("tray_quit"))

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
        lines.append(tr("tray_tip_status", state=tr_state(snap.state), reason=snap.state_reason))
        if snap.active_job:
            fname = snap.active_job.filename
            if len(fname) > 42:
                fname = fname[:39] + "..."
            lines.append(tr("tray_tip_job", name=fname))
        roll = snap.primary_roll
        if roll:
            lines.append(
                tr("tray_tip_roll_ok", media=tr_media_type(roll.media_type))
                if roll.is_loaded
                else tr("tray_tip_roll_empty")
            )
        if snap.inks:
            ink_str = " ".join(
                f"{c.color_code}:{c.level_percent}%" if c.level_percent is not None else f"{c.color_code}:?"
                for c in snap.inks
            )
            lines.append(tr("tray_tip_ink", summary=ink_str))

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
