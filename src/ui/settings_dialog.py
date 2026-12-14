"""Settings dialog with LAN printer auto-detection selector, language picker, alerts, and TLS/startup."""

from __future__ import annotations

import threading
from copy import deepcopy
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.config import AppSettings, set_windows_startup
from src.i18n import tr
from src.monitor.discovery import DiscoveredPrinter, discover_network_printers
from src.monitor.spooler_client import list_windows_printers
from src.monitor.tls_trust import LocalCertTrustStore


class SettingsDialog(QDialog):
    """Modal configuration dialog with Connection/Printer Selection, Alerts, and TLS/Language/Startup tabs."""

    _scan_completed = Signal(list)  # list[DiscoveredPrinter]

    def __init__(
        self,
        settings: AppSettings,
        trust_store: LocalCertTrustStore,
        on_test_notification: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(tr("settings_title"))
        self.setMinimumWidth(660)
        self._settings = deepcopy(settings)
        self._trust_store = trust_store
        self._on_test_notification = on_test_notification
        self._discovered: list[DiscoveredPrinter] = []
        self._scanning = False

        self._scan_completed.connect(self._on_scan_finished)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self._build_connection_tab(), tr("tab_connection"))
        tabs.addTab(self._build_alerts_tab(), tr("tab_alerts"))
        tabs.addTab(self._build_security_tab(), tr("tab_security"))
        root_layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("btn_save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("btn_cancel"))
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root_layout.addWidget(buttons)

        # Trigger automatic background LAN printer scan when Settings opens
        self._start_lan_scan()

    def _build_connection_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        # Auto-detect checkbox
        self.auto_ip_chk = QCheckBox(tr("lbl_auto_ip"))
        self.auto_ip_chk.setChecked(self._settings.auto_detect_printer_ip)
        form.addRow("", self.auto_ip_chk)

        # Network printer selector dropdown + Scan Network button
        detect_row = QHBoxLayout()
        detect_row.setSpacing(8)
        self.detected_combo = QComboBox()
        self.detected_combo.setMinimumWidth(260)
        self.detected_combo.addItem(tr("btn_scanning"), None)
        self.detected_combo.currentIndexChanged.connect(self._on_printer_selected)
        detect_row.addWidget(self.detected_combo, 1)

        self.scan_btn = QPushButton(tr("btn_scan_lan"))
        self.scan_btn.setObjectName("PrimaryButton")
        self.scan_btn.clicked.connect(self._start_lan_scan)
        detect_row.addWidget(self.scan_btn)
        form.addRow(tr("lbl_detected_printers"), detect_row)

        self.scan_status_lbl = QLabel(tr("scan_idle_hint"))
        self.scan_status_lbl.setObjectName("Muted")
        self.scan_status_lbl.setWordWrap(True)
        form.addRow("", self.scan_status_lbl)

        # Manual / active IP address
        self.ip_edit = QLineEdit(self._settings.printer_ip)
        self.ip_edit.setPlaceholderText("Auto (ou ex. 192.168.1.50)")
        form.addRow(tr("lbl_printer_ip"), self.ip_edit)

        # Windows printer queue selector
        self.win_printer_combo = QComboBox()
        self.win_printer_combo.setEditable(True)
        self.win_printer_combo.addItem(tr("win_queue_auto"), "")
        for name in list_windows_printers():
            self.win_printer_combo.addItem(name, name)
        if self._settings.windows_printer_name:
            idx = self.win_printer_combo.findData(self._settings.windows_printer_name)
            if idx >= 0:
                self.win_printer_combo.setCurrentIndex(idx)
            else:
                self.win_printer_combo.setEditText(self._settings.windows_printer_name)
        form.addRow(tr("lbl_win_queue"), self.win_printer_combo)

        self.snmp_comm_edit = QLineEdit(self._settings.snmp_community)
        form.addRow(tr("lbl_snmp_comm"), self.snmp_comm_edit)

        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(3, 60)
        self.poll_spin.setSuffix(tr("suffix_sec"))
        self.poll_spin.setValue(self._settings.poll_interval_seconds)
        form.addRow(tr("lbl_poll_interval"), self.poll_spin)

        self.enable_snmp_chk = QCheckBox(tr("chk_snmp"))
        self.enable_snmp_chk.setChecked(self._settings.enable_snmp)
        form.addRow("", self.enable_snmp_chk)

        self.enable_ipp_chk = QCheckBox(tr("chk_ipp"))
        self.enable_ipp_chk.setChecked(self._settings.enable_ipp)
        form.addRow("", self.enable_ipp_chk)

        self.enable_spooler_chk = QCheckBox(tr("chk_spooler"))
        self.enable_spooler_chk.setChecked(self._settings.enable_spooler)
        form.addRow("", self.enable_spooler_chk)

        return page

    def _start_lan_scan(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText(tr("btn_scanning"))
        self.scan_status_lbl.setText(tr("btn_scanning"))

        community = self.snmp_comm_edit.text().strip() if hasattr(self, "snmp_comm_edit") else self._settings.snmp_community
        hint_ip = self.ip_edit.text().strip() if hasattr(self, "ip_edit") else self._settings.printer_ip

        def _worker() -> None:
            printers = discover_network_printers(
                community=community or "public",
                preferred_serial=self._settings.preferred_printer_serial,
                windows_printer_name=self._settings.windows_printer_name,
                known_hostname=self._settings.preferred_printer_hostname,
                subnet_hint_ip=hint_ip,
            )
            self._scan_completed.emit(printers)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_scan_finished(self, printers: list[DiscoveredPrinter]) -> None:
        self._scanning = False
        self._discovered = printers
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText(tr("btn_scan_lan"))

        self.detected_combo.blockSignals(True)
        self.detected_combo.clear()
        if not printers:
            self.detected_combo.addItem(tr("scan_none"), None)
            self.scan_status_lbl.setText(tr("scan_none"))
        else:
            current_ip = self.ip_edit.text().strip()
            selected_idx = 0
            for idx, p in enumerate(printers):
                self.detected_combo.addItem(p.display_label, p)
                if p.ip == current_ip:
                    selected_idx = idx
            self.detected_combo.setCurrentIndex(selected_idx)
            self.scan_status_lbl.setText(tr("scan_found", n=len(printers)))
        self.detected_combo.blockSignals(False)

    def _on_printer_selected(self, index: int) -> None:
        printer = self.detected_combo.itemData(index)
        if isinstance(printer, DiscoveredPrinter):
            self.ip_edit.setText(printer.ip)
            self._settings.preferred_printer_serial = printer.serial_number
            self._settings.preferred_printer_hostname = printer.hostname
            self._refresh_pin_label(printer.ip)

    def _build_alerts_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.notif_chk = QCheckBox(tr("chk_notifs"))
        self.notif_chk.setChecked(self._settings.notifications_enabled)
        form.addRow("", self.notif_chk)

        self.job_notif_chk = QCheckBox(tr("chk_job_notifs"))
        self.job_notif_chk.setChecked(self._settings.notify_job_events)
        form.addRow("", self.job_notif_chk)

        self.sound_chk = QCheckBox(tr("chk_sound"))
        self.sound_chk.setChecked(self._settings.sound_alerts_enabled)
        form.addRow("", self.sound_chk)

        self.ink_low_spin = QSpinBox()
        self.ink_low_spin.setRange(5, 50)
        self.ink_low_spin.setSuffix(" %")
        self.ink_low_spin.setValue(self._settings.ink_low_threshold_percent)
        form.addRow(tr("lbl_ink_low"), self.ink_low_spin)

        self.ink_crit_spin = QSpinBox()
        self.ink_crit_spin.setRange(1, 30)
        self.ink_crit_spin.setSuffix(" %")
        self.ink_crit_spin.setValue(self._settings.ink_critical_threshold_percent)
        form.addRow(tr("lbl_ink_crit"), self.ink_crit_spin)

        self.tray_close_chk = QCheckBox(tr("chk_min_tray"))
        self.tray_close_chk.setChecked(self._settings.minimize_to_tray)
        form.addRow("", self.tray_close_chk)

        self.start_min_chk = QCheckBox(tr("chk_start_min"))
        self.start_min_chk.setChecked(self._settings.start_minimized)
        form.addRow("", self.start_min_chk)

        if self._on_test_notification is not None:
            test_btn = QPushButton(tr("btn_test_notif"))
            test_btn.clicked.connect(self._on_test_notification)
            form.addRow("", test_btn)

        return page

    def _build_security_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel(tr("lbl_language")))
        self.lang_combo = QComboBox()
        self.lang_combo.addItem("Français", "fr")
        self.lang_combo.addItem("English", "en")
        lang_idx = self.lang_combo.findData(self._settings.language)
        self.lang_combo.setCurrentIndex(lang_idx if lang_idx >= 0 else 0)
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch(1)
        layout.addLayout(lang_row)

        self.startup_chk = QCheckBox(tr("chk_startup"))
        self.startup_chk.setChecked(self._settings.start_with_windows)
        layout.addWidget(self.startup_chk)

        self.tls_pin_chk = QCheckBox(tr("chk_tls_pin"))
        self.tls_pin_chk.setChecked(self._settings.trust_printer_self_signed_cert)
        layout.addWidget(self.tls_pin_chk)

        self.pin_lbl = QLabel("")
        self.pin_lbl.setWordWrap(True)
        self.pin_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._refresh_pin_label(self._settings.printer_ip)
        layout.addWidget(self.pin_lbl)

        btn_row = QHBoxLayout()
        reset_btn = QPushButton(tr("btn_reset_cert"))
        reset_btn.setObjectName("DangerButton")
        reset_btn.clicked.connect(self._reset_cert_pin)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        note = QLabel(tr("tls_note"))
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        return page

    def _refresh_pin_label(self, host: str) -> None:
        if not hasattr(self, "pin_lbl"):
            return
        pin_info = self._trust_store.get_pinned(host)
        if pin_info:
            self.pin_lbl.setText(
                tr(
                    "pin_details",
                    host=pin_info.host,
                    cn=pin_info.subject_cn or "N/A",
                    exp=pin_info.not_after or "N/A",
                    fp=pin_info.sha256_hex,
                )
            )
        else:
            self.pin_lbl.setText(tr("pin_none"))

    def _reset_cert_pin(self) -> None:
        host = self.ip_edit.text().strip() or self._settings.printer_ip
        self._trust_store.reset_pin(host)
        self.pin_lbl.setText(tr("pin_cleared", host=host))

    def _on_save(self) -> None:
        self._settings.auto_detect_printer_ip = self.auto_ip_chk.isChecked()
        self._settings.printer_ip = self.ip_edit.text().strip() or self._settings.printer_ip
        self._settings.language = str(self.lang_combo.currentData() or "fr")

        selected_data = self.win_printer_combo.currentData()
        if selected_data is not None:
            self._settings.windows_printer_name = str(selected_data)
        else:
            txt = self.win_printer_combo.currentText().strip()
            self._settings.windows_printer_name = "" if txt.startswith("(") else txt

        self._settings.snmp_community = self.snmp_comm_edit.text().strip() or "public"
        self._settings.poll_interval_seconds = self.poll_spin.value()
        self._settings.enable_snmp = self.enable_snmp_chk.isChecked()
        self._settings.enable_ipp = self.enable_ipp_chk.isChecked()
        self._settings.enable_spooler = self.enable_spooler_chk.isChecked()

        self._settings.notifications_enabled = self.notif_chk.isChecked()
        self._settings.notify_job_events = self.job_notif_chk.isChecked()
        self._settings.sound_alerts_enabled = self.sound_chk.isChecked()
        self._settings.ink_low_threshold_percent = self.ink_low_spin.value()
        self._settings.ink_critical_threshold_percent = self.ink_crit_spin.value()
        self._settings.minimize_to_tray = self.tray_close_chk.isChecked()
        self._settings.start_minimized = self.start_min_chk.isChecked()
        self._settings.trust_printer_self_signed_cert = self.tls_pin_chk.isChecked()

        want_startup = self.startup_chk.isChecked()
        ok, err = set_windows_startup(want_startup)
        if not ok:
            QMessageBox.warning(
                self,
                tr("startup_err_title"),
                tr("startup_err_msg", err=err),
            )
        else:
            self._settings.start_with_windows = want_startup

        self._settings.clamp()
        self.accept()

    def get_settings(self) -> AppSettings:
        return self._settings
