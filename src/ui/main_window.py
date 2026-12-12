"""Main desktop dashboard window for HP DesignJet T630 Monitor."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Optional

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.alerts.notifier import AlertEvent, AlertManager, play_alert_sound
from src.config import AppSettings, get_logs_dir, save_settings
from src.mobile.phonebox_client import PhoneBoxBridge
from src.mobile.web_server import MobileWebServer
from src.models import AlertSeverity, JobRecord, JobStatus, PrinterSnapshot, PrinterState
from src.monitor.job_tracker import format_duration
from src.monitor.tls_trust import LocalCertTrustStore
from src.monitor.worker import MonitorWorker
from src.ui.icons import create_plotter_icon
from src.ui.phone_dialog import PhoneCompanionDialog
from src.ui.settings_dialog import SettingsDialog
from src.ui.theme import ThemePalette, build_stylesheet, get_palette
from src.ui.tray import SystemTrayController
from src.ui.widgets import (
    ActiveJobCard,
    AlertBannerWidget,
    DataSourcesFooter,
    InkCartridgeCard,
    KpiCard,
    MediaSourcesCard,
    StatusPill,
)

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """Primary responsive PySide6 dashboard window."""

    request_poll = Signal()
    request_settings_update = Signal(object)
    request_stop_worker = Signal()

    def __init__(self, settings: AppSettings):
        super().__init__()
        self.settings = settings
        self.palette_tokens: ThemePalette = get_palette(settings.theme)
        self.trust_store = LocalCertTrustStore()
        self.alert_manager = AlertManager(
            notifications_enabled=settings.notifications_enabled,
            sound_enabled=settings.sound_alerts_enabled,
            notify_job_events=settings.notify_job_events,
        )
        self.mobile_server = MobileWebServer(
            port=settings.mobile_server_port,
            printer_ip=settings.printer_ip,
        )
        self.phonebox = PhoneBoxBridge(
            enabled=settings.phonebox_enabled,
            base_url=settings.phonebox_url,
            notify_page=settings.phonebox_notify_page,
            webhook_token=settings.phonebox_webhook_token,
        )
        if settings.mobile_server_enabled:
            self.mobile_server.start(settings.mobile_server_port)
        self._last_snapshot: Optional[PrinterSnapshot] = None
        self._displayed_records: list[JobRecord] = []
        self._last_success_time: Optional[datetime] = None
        self._force_quit = False
        self._minimized_notice_shown = False

        self.setWindowTitle("HP DesignJet T630 — Desktop Monitor")
        self.setWindowIcon(create_plotter_icon(PrinterState.OFFLINE, 64))
        self.resize(1180, 820)
        self.setMinimumSize(900, 640)

        self._build_ui()
        self._apply_theme(settings.theme)
        self._setup_tray()
        self._setup_worker()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header Bar
        header_frame = QFrame()
        header_frame.setObjectName("HeaderBar")
        hl = QHBoxLayout(header_frame)
        hl.setContentsMargins(18, 12, 18, 12)
        hl.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.title_lbl = QLabel("HP DesignJet T630 36-in")
        self.title_lbl.setObjectName("PageTitle")
        title_col.addWidget(self.title_lbl)

        self.subtitle_lbl = QLabel(f"IP: {self.settings.printer_ip}  ·  Connecting...")
        self.subtitle_lbl.setObjectName("Subtitle")
        title_col.addWidget(self.subtitle_lbl)
        hl.addLayout(title_col)

        hl.addSpacing(8)
        self.conn_pill = StatusPill("Connecting...")
        hl.addWidget(self.conn_pill)

        self.state_pill = StatusPill("Starting")
        hl.addWidget(self.state_pill)

        hl.addStretch(1)

        self.updated_lbl = QLabel("Last update: —")
        self.updated_lbl.setObjectName("Muted")
        hl.addWidget(self.updated_lbl)

        self.refresh_btn = QPushButton("Refresh Now")
        self.refresh_btn.setObjectName("PrimaryButton")
        self.refresh_btn.clicked.connect(self.trigger_manual_refresh)
        hl.addWidget(self.refresh_btn)

        self.theme_btn = QPushButton("Light Mode" if self.settings.theme == "dark" else "Dark Mode")
        self.theme_btn.clicked.connect(self.toggle_theme)
        hl.addWidget(self.theme_btn)

        self.phone_btn = QPushButton("Phone / QR")
        self.phone_btn.setToolTip("Open dashboard on your phone (QR code) or link PhoneBox")
        self.phone_btn.clicked.connect(self.open_phone_companion)
        hl.addWidget(self.phone_btn)

        self.ews_btn = QPushButton("Web UI")
        self.ews_btn.setToolTip("Open HP Embedded Web Server in browser")
        self.ews_btn.clicked.connect(self.open_printer_web_ui)
        hl.addWidget(self.ews_btn)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.clicked.connect(self.open_settings)
        hl.addWidget(self.settings_btn)

        root.addWidget(header_frame)

        # Scrollable Dashboard Body
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 12, 16, 12)
        body_layout.setSpacing(12)

        # Active Alerts Banner
        self.alert_banner = AlertBannerWidget()
        body_layout.addWidget(self.alert_banner)

        # KPI Row
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(12)
        self.kpi_waiting = KpiCard("Jobs Waiting", "Windows print queue")
        self.kpi_completed = KpiCard("Completed Jobs", "Hardware-verified history")
        self.kpi_failed = KpiCard("Failed / Cancelled", "Hardware & spooler history")
        self.kpi_impressions = KpiCard("Lifetime Impressions", "SNMP hardware counter")
        kpi_grid.addWidget(self.kpi_waiting, 0, 0)
        kpi_grid.addWidget(self.kpi_completed, 0, 1)
        kpi_grid.addWidget(self.kpi_failed, 0, 2)
        kpi_grid.addWidget(self.kpi_impressions, 0, 3)
        body_layout.addLayout(kpi_grid)

        # Middle Two-Column Section: Left (Active Job + Media Roll), Right (CMYK Inks)
        mid_grid = QGridLayout()
        mid_grid.setSpacing(14)
        mid_grid.setColumnStretch(0, 11)
        mid_grid.setColumnStretch(1, 9)

        left_col = QVBoxLayout()
        left_col.setSpacing(14)
        self.active_job_card = ActiveJobCard()
        left_col.addWidget(self.active_job_card)
        self.media_card = MediaSourcesCard()
        left_col.addWidget(self.media_card)
        left_col.addStretch(1)

        self.ink_card = InkCartridgeCard()

        mid_grid.addLayout(left_col, 0, 0)
        mid_grid.addWidget(self.ink_card, 0, 1)
        body_layout.addLayout(mid_grid)

        # Job History Card
        history_card = QFrame()
        history_card.setObjectName("Card")
        hist_layout = QVBoxLayout(history_card)
        hist_layout.setContentsMargins(16, 14, 16, 14)
        hist_layout.setSpacing(10)

        hist_header = QHBoxLayout()
        hist_title_col = QVBoxLayout()
        hist_title_col.setSpacing(2)
        hist_title = QLabel("JOB QUEUE & VERIFIED PRINT HISTORY")
        hist_title.setObjectName("SectionTitle")
        hist_title_col.addWidget(hist_title)

        hist_hint = QLabel(
            "Correlates Windows Spooler filenames & DevMode settings with HP T630 CDM telemetry · Double-click any row for full job details"
        )
        hist_hint.setObjectName("Muted")
        hist_hint.setWordWrap(True)
        hist_title_col.addWidget(hist_hint)
        hist_header.addLayout(hist_title_col, 1)

        self.filter_combo = QComboBox()
        self.filter_combo.addItems(["All Statuses", "Active / Waiting", "Printed", "Failed / Cancelled"])
        self.filter_combo.setMinimumWidth(140)
        self.filter_combo.currentIndexChanged.connect(self._refresh_history_table)
        hist_header.addWidget(self.filter_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by filename or user...")
        self.search_edit.setFixedWidth(200)
        self.search_edit.textChanged.connect(self._refresh_history_table)
        hist_header.addWidget(self.search_edit)

        hist_layout.addLayout(hist_header)

        self.history_table = QTableWidget(0, 8)
        self.history_table.setHorizontalHeaderLabels(
            [
                "Status",
                "Filename / Job",
                "Submitted",
                "Finished",
                "Duration",
                "Sheets",
                "Paper / Settings / Ink",
                "Data Source",
            ]
        )
        self.history_table.setAlternatingRowColors(True)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setMinimumHeight(250)
        self.history_table.cellDoubleClicked.connect(self._on_history_row_double_clicked)

        hdr = self.history_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        hist_layout.addWidget(self.history_table)

        body_layout.addWidget(history_card, 1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # Footer Bar (Data Sources Health + Logs shortcut)
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(0)
        self.sources_footer = DataSourcesFooter()
        logs_btn = QPushButton("Logs")
        logs_btn.setToolTip("Open application log folder")
        logs_btn.clicked.connect(self.open_logs_folder)
        self.sources_footer.layout().addWidget(logs_btn)
        root.addWidget(self.sources_footer)

    # ------------------------------------------------------------------
    # Tray & Background Worker Setup
    # ------------------------------------------------------------------
    def _setup_tray(self) -> None:
        self.tray_ctrl = SystemTrayController(self)
        self.tray_ctrl.set_muted(not self.settings.notifications_enabled)
        self.tray_ctrl.show_requested.connect(self.bring_to_front)
        self.tray_ctrl.refresh_requested.connect(self.trigger_manual_refresh)
        self.tray_ctrl.open_ews_requested.connect(self.open_printer_web_ui)
        self.tray_ctrl.phone_requested.connect(self.open_phone_companion)
        self.tray_ctrl.settings_requested.connect(self.open_settings)
        self.tray_ctrl.toggle_mute_requested.connect(self._on_tray_mute_toggled)
        self.tray_ctrl.quit_requested.connect(self.quit_application)
        self.tray_ctrl.show()

    def _setup_worker(self) -> None:
        self._worker_thread = QThread(self)
        self._worker = MonitorWorker(self.settings, trust_store=self.trust_store)
        self._worker.moveToThread(self._worker_thread)

        self._worker_thread.started.connect(self._worker.start_monitoring)
        self.request_poll.connect(self._worker.poll_now)
        self.request_settings_update.connect(self._worker.update_settings)
        self.request_stop_worker.connect(self._worker.stop_monitoring)

        self._worker.poll_started.connect(self._on_poll_started)
        self._worker.poll_finished.connect(self._on_poll_finished)
        self._worker.snapshot_ready.connect(self._on_snapshot_ready)

        self._worker_thread.start()

    # ------------------------------------------------------------------
    # Theme & Window Actions
    # ------------------------------------------------------------------
    def _apply_theme(self, theme_name: str) -> None:
        self.settings.theme = theme_name
        self.palette_tokens = get_palette(theme_name)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_stylesheet(self.palette_tokens))
        self.theme_btn.setText("Light Mode" if theme_name == "dark" else "Dark Mode")
        if self._last_snapshot is not None:
            self._render_snapshot(self._last_snapshot)

    def toggle_theme(self) -> None:
        new_theme = "light" if self.settings.theme == "dark" else "dark"
        self._apply_theme(new_theme)
        save_settings(self.settings)

    def trigger_manual_refresh(self) -> None:
        self.request_poll.emit()

    def open_printer_web_ui(self) -> None:
        QDesktopServices.openUrl(QUrl(f"https://{self.settings.printer_ip}/"))

    def open_logs_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_logs_dir())))

    def open_phone_companion(self) -> None:
        dlg = PhoneCompanionDialog(
            settings=self.settings,
            web_server=self.mobile_server,
            phonebox=self.phonebox,
            on_apply=self._apply_mobile_settings,
            parent=self,
        )
        dlg.exec()

    def _apply_mobile_settings(self, new_settings: AppSettings) -> None:
        self.settings = new_settings
        save_settings(self.settings)
        self.mobile_server.printer_ip = self.settings.printer_ip
        if self.settings.mobile_server_enabled:
            if not self.mobile_server.is_running or self.mobile_server.port != self.settings.mobile_server_port:
                self.mobile_server.start(self.settings.mobile_server_port)
        else:
            self.mobile_server.stop()
        self.phonebox.configure(
            enabled=self.settings.phonebox_enabled,
            base_url=self.settings.phonebox_url,
            notify_page=self.settings.phonebox_notify_page,
            webhook_token=self.settings.phonebox_webhook_token,
        )
        if self._last_snapshot is not None:
            self.mobile_server.publish_snapshot(self._last_snapshot)
            self.phonebox.push_snapshot(self._last_snapshot)

    def open_settings(self) -> None:
        dlg = SettingsDialog(
            settings=self.settings,
            trust_store=self.trust_store,
            on_test_notification=self._send_test_notification,
            parent=self,
        )
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            self.settings = dlg.get_settings()
            save_settings(self.settings)
            self.alert_manager.configure(
                notifications_enabled=self.settings.notifications_enabled,
                sound_enabled=self.settings.sound_alerts_enabled,
                notify_job_events=self.settings.notify_job_events,
            )
            self.tray_ctrl.set_muted(not self.settings.notifications_enabled)
            self.request_settings_update.emit(self.settings)

    def _send_test_notification(self) -> None:
        ev = AlertEvent(
            title="HP DesignJet T630 — Test Alert",
            message="Desktop notifications and alert sounds are working properly.",
            severity=AlertSeverity.INFO,
            category="test",
        )
        self.tray_ctrl.show_alert(ev)
        if self.settings.sound_alerts_enabled:
            play_alert_sound(AlertSeverity.INFO)

    def _on_tray_mute_toggled(self, muted: bool) -> None:
        self.settings.notifications_enabled = not muted
        self.alert_manager.configure(
            notifications_enabled=self.settings.notifications_enabled,
            sound_enabled=self.settings.sound_alerts_enabled,
            notify_job_events=self.settings.notify_job_events,
        )
        save_settings(self.settings)

    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_application(self) -> None:
        self._force_quit = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._force_quit and self.settings.minimize_to_tray and self.tray_ctrl.tray.isVisible():
            event.ignore()
            self.hide()
            if not self._minimized_notice_shown:
                self._minimized_notice_shown = True
                self.tray_ctrl.show_alert(
                    AlertEvent(
                        title="HP DesignJet T630 Monitor",
                        message="Still monitoring in the system tray. Right-click the tray icon to exit.",
                        severity=AlertSeverity.INFO,
                        category="tray",
                    )
                )
            return

        # Clean shutdown
        self.mobile_server.stop()
        self.phonebox.close()
        self.request_stop_worker.emit()
        self._worker_thread.quit()
        self._worker_thread.wait(3000)
        self.tray_ctrl.hide()
        event.accept()

    # ------------------------------------------------------------------
    # Snapshot Handling & Rendering
    # ------------------------------------------------------------------
    def _on_poll_started(self) -> None:
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("Refreshing...")

    def _on_poll_finished(self) -> None:
        self.refresh_btn.setEnabled(True)
        self.refresh_btn.setText("Refresh Now")

    def _dispatch_notification(self, event: AlertEvent) -> None:
        self.tray_ctrl.show_alert(event)
        self.mobile_server.publish_alert(event)
        self.phonebox.send_notification(event, sound_enabled=self.settings.sound_alerts_enabled)

    def _on_snapshot_ready(self, snapshot: PrinterSnapshot) -> None:
        self._last_snapshot = snapshot
        if snapshot.online:
            self._last_success_time = snapshot.timestamp
        self._render_snapshot(snapshot)
        self.tray_ctrl.update_from_snapshot(snapshot)
        self.mobile_server.publish_snapshot(snapshot)
        self.phonebox.push_snapshot(snapshot)
        self.alert_manager.evaluate(snapshot, dispatch=self._dispatch_notification)

    def _render_snapshot(self, snap: PrinterSnapshot) -> None:
        p = self.palette_tokens

        # Window icon reflects live state
        self.setWindowIcon(create_plotter_icon(snap.state, 64))

        # Header identity
        self.title_lbl.setText(snap.model_name or "HP DesignJet T630 36-in")
        sub_parts = [f"IP: {snap.printer_ip}"]
        if snap.serial_number:
            sub_parts.append(f"SN: {snap.serial_number}")
        if snap.firmware_version:
            sub_parts.append(f"FW: {snap.firmware_version}")
        self.subtitle_lbl.setText("  ·  ".join(sub_parts))
        if snap.windows_printer_name:
            self.subtitle_lbl.setToolTip(f"Windows Printer Queue: {snap.windows_printer_name}")

        # Connection pill
        if snap.online:
            self.conn_pill.set_badge("● ONLINE", p.success, p.success_bg)
        else:
            self.conn_pill.set_badge("● OFFLINE", p.error, p.error_bg)

        # Printer status pill
        state_styles = {
            PrinterState.READY: (p.success, p.success_bg),
            PrinterState.PRINTING: (p.info, p.info_bg),
            PrinterState.WARNING: (p.warning, p.warning_bg),
            PrinterState.ERROR: (p.error, p.error_bg),
            PrinterState.OFFLINE: (p.neutral, p.neutral_bg),
        }
        fg, bg = state_styles.get(snap.state, (p.neutral, p.neutral_bg))
        self.state_pill.set_badge(snap.state.value.upper(), fg, bg)
        self.state_pill.setToolTip(snap.state_reason)

        # Last successful update timestamp
        if self._last_success_time:
            self.updated_lbl.setText(f"Last update: {self._last_success_time.strftime('%H:%M:%S')}")
        else:
            self.updated_lbl.setText(f"Last check: {snap.timestamp.strftime('%H:%M:%S')} (no reply)")

        # Alerts banner
        self.alert_banner.update_alerts(snap.alerts, p)

        # KPI cards
        self.kpi_waiting.set_value(
            str(snap.jobs_waiting),
            "Queued / paused in Windows spooler",
            accent_color=p.warning if snap.jobs_waiting > 0 else None,
        )
        self.kpi_completed.set_value(
            str(snap.jobs_completed),
            "Printer-confirmed completed jobs",
            accent_color=p.success,
        )
        self.kpi_failed.set_value(
            str(snap.jobs_failed_or_cancelled),
            "Failed or cancelled jobs",
            accent_color=p.error if snap.jobs_failed_or_cancelled > 0 else None,
        )
        imp_str = f"{snap.total_impressions:,}" if snap.total_impressions is not None else "—"
        self.kpi_impressions.set_value(imp_str, "Hardware prtMarkerLifeCount")

        # Main panels
        self.active_job_card.update_jobs(
            snap.active_jobs if snap.active_jobs else ([snap.active_job] if snap.active_job else []),
            snap.online,
            p,
        )
        self.media_card.update_media(snap.media_sources, snap.online, p)
        self.ink_card.update_inks(snap.inks, snap.printhead, snap.online, p)
        self.sources_footer.update_sources(snap.sources, snap.tls_fingerprint, p)

        self._refresh_history_table()

    def _refresh_history_table(self) -> None:
        if self._last_snapshot is None:
            return
        p = self.palette_tokens
        records = self._last_snapshot.job_history
        filter_idx = self.filter_combo.currentIndex()
        search_q = self.search_edit.text().strip().lower()

        filtered: list[JobRecord] = []
        for rec in records:
            if filter_idx == 1 and rec.status not in (
                JobStatus.PRINTING,
                JobStatus.WAITING,
                JobStatus.PAUSED,
                JobStatus.VERIFYING,
            ):
                continue
            if filter_idx == 2 and rec.status != JobStatus.PRINTED:
                continue
            if filter_idx == 3 and rec.status not in (JobStatus.FAILED, JobStatus.CANCELLED):
                continue
            if search_q:
                haystack = f"{rec.filename} {rec.user_name} {rec.status.value} {rec.data_source}".lower()
                if search_q not in haystack:
                    continue
            filtered.append(rec)

        self._displayed_records = filtered
        self.history_table.setRowCount(len(filtered))
        for row_idx, rec in enumerate(filtered):
            self._populate_history_row(row_idx, rec, p)

    def _on_history_row_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._displayed_records):
            self._show_job_details_dialog(self._displayed_records[row])

    def _show_job_details_dialog(self, rec: JobRecord) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Job Details — {rec.filename}")
        dlg.setMinimumWidth(500)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(8)

        def add_row(label: str, value: str) -> None:
            val_lbl = QLabel(value or "—")
            val_lbl.setWordWrap(True)
            val_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(f"<b>{label}:</b>", val_lbl)

        add_row("Filename", rec.filename)
        if rec.full_path and rec.full_path != rec.filename:
            add_row("Full File Path", rec.full_path)
        add_row("Status", f"{rec.status.value} ({rec.status_detail})" if rec.status_detail else rec.status.value)
        add_row("Data Source", rec.data_source)
        add_row("User", rec.user_name)
        add_row("Submitted", rec.submitted_at.strftime("%Y-%m-%d %H:%M:%S") if rec.submitted_at else "—")
        add_row("Started", rec.started_at.strftime("%Y-%m-%d %H:%M:%S") if rec.started_at else "—")
        add_row("Finished", rec.finished_at.strftime("%Y-%m-%d %H:%M:%S") if rec.finished_at else "—")
        add_row("Duration", format_duration(rec.duration_seconds))

        sheets_txt = f"{rec.pages_printed} / {rec.total_pages}" if rec.total_pages else (str(rec.pages_printed) if rec.pages_printed else "—")
        if rec.copies > 1:
            sheets_txt += f" ({rec.copies} copies)"
        add_row("Sheets / Copies", sheets_txt)

        paper_parts = []
        if rec.paper_form:
            paper_parts.append(rec.paper_form)
        if rec.paper_width_mm and rec.paper_length_mm:
            paper_parts.append(f"{rec.paper_width_mm:g} × {rec.paper_length_mm:g} mm")
        if paper_parts:
            add_row("Paper Form / Size", " · ".join(paper_parts))

        cfg_parts = [x for x in (rec.color_mode, rec.resolution, rec.orientation) if x]
        if cfg_parts:
            add_row("Driver Settings", " · ".join(cfg_parts))

        media_parts = [x for x in (rec.media_source, rec.media_type, rec.print_quality) if x]
        if media_parts:
            add_row("Media & Quality", " · ".join(media_parts))

        if rec.ink_used_ml is not None:
            add_row("Ink Consumed", f"{rec.ink_used_ml:.2f} mL (hardware telemetry)")

        id_parts = []
        if rec.spooler_job_id is not None:
            id_parts.append(f"Spooler Job #{rec.spooler_job_id}")
        if rec.cdm_sequence is not None:
            id_parts.append(f"Printer CDM Seq #{rec.cdm_sequence}")
        if id_parts:
            add_row("Identifiers", " · ".join(id_parts))

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dlg.reject)
        buttons.accepted.connect(dlg.accept)
        layout.addWidget(buttons)
        dlg.exec()

    def _populate_history_row(self, row_idx: int, rec: JobRecord, p: ThemePalette) -> None:
        status_colors = {
            JobStatus.PRINTED: p.success,
            JobStatus.PRINTING: p.info,
            JobStatus.VERIFYING: p.accent,
            JobStatus.WAITING: p.neutral,
            JobStatus.PAUSED: p.warning,
            JobStatus.FAILED: p.error,
            JobStatus.CANCELLED: p.warning,
            JobStatus.UNCONFIRMED: p.text_muted,
        }
        st_item = QTableWidgetItem(rec.status.value)
        st_item.setForeground(QColor(status_colors.get(rec.status, p.text_primary)))
        bold_font = QFont()
        bold_font.setBold(True)
        st_item.setFont(bold_font)
        st_item.setToolTip(rec.status_detail or rec.status.value)

        fname_item = QTableWidgetItem(rec.filename)
        tip_lines = [rec.full_path or rec.filename]
        if rec.user_name:
            tip_lines.append(f"User: {rec.user_name}")
        if rec.paper_form:
            dims = f" ({rec.paper_width_mm:g}×{rec.paper_length_mm:g} mm)" if rec.paper_width_mm and rec.paper_length_mm else ""
            tip_lines.append(f"Paper: {rec.paper_form}{dims}")
        if rec.color_mode or rec.resolution:
            tip_lines.append(f"Settings: {' · '.join(x for x in (rec.color_mode, rec.resolution, rec.orientation) if x)}")
        if rec.ink_used_ml is not None:
            tip_lines.append(f"Ink used: {rec.ink_used_ml:.2f} mL")
        if rec.status_detail:
            tip_lines.append(f"Detail: {rec.status_detail}")
        tip_lines.append("(Double-click row for full details)")
        fname_item.setToolTip("\n".join(tip_lines))

        sub_str = rec.submitted_at.strftime("%Y-%m-%d %H:%M:%S") if rec.submitted_at else "—"
        fin_str = rec.finished_at.strftime("%Y-%m-%d %H:%M:%S") if rec.finished_at else "—"
        dur_str = format_duration(rec.duration_seconds)

        if rec.total_pages > 0 and rec.pages_printed > 0 and rec.pages_printed != rec.total_pages:
            pages_str = f"{rec.pages_printed} / {rec.total_pages}"
        elif rec.pages_printed > 0:
            pages_str = str(rec.pages_printed)
        elif rec.total_pages > 0:
            pages_str = str(rec.total_pages)
        else:
            pages_str = "—"

        detail_parts = []
        if rec.paper_form:
            detail_parts.append(rec.paper_form)
        elif rec.media_source:
            detail_parts.append(rec.media_source)
        if rec.color_mode and rec.resolution:
            detail_parts.append(f"{rec.color_mode} {rec.resolution}")
        elif rec.print_quality:
            detail_parts.append(rec.print_quality)
        if rec.ink_used_ml is not None:
            detail_parts.append(f"{rec.ink_used_ml:.2f} mL")
        media_str = " · ".join(detail_parts) if detail_parts else "—"

        src_item = QTableWidgetItem(rec.data_source or "—")
        src_item.setForeground(QColor(p.text_muted))
        src_item.setToolTip(rec.status_detail or rec.data_source)

        self.history_table.setItem(row_idx, 0, st_item)
        self.history_table.setItem(row_idx, 1, fname_item)
        self.history_table.setItem(row_idx, 2, QTableWidgetItem(sub_str))
        self.history_table.setItem(row_idx, 3, QTableWidgetItem(fin_str))
        self.history_table.setItem(row_idx, 4, QTableWidgetItem(dur_str))
        self.history_table.setItem(row_idx, 5, QTableWidgetItem(pages_str))
        self.history_table.setItem(row_idx, 6, QTableWidgetItem(media_str))
        self.history_table.setItem(row_idx, 7, src_item)
