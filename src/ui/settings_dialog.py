"""Settings dialog for HP DesignJet T630 Desktop Monitor."""

from __future__ import annotations

from copy import deepcopy
from typing import Callable, Optional

from PySide6.QtCore import Qt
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
from src.monitor.spooler_client import list_windows_printers
from src.monitor.tls_trust import LocalCertTrustStore


class SettingsDialog(QDialog):
    """Modal configuration dialog with Connection, Alerts, and Security/Startup tabs."""

    def __init__(
        self,
        settings: AppSettings,
        trust_store: LocalCertTrustStore,
        on_test_notification: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Settings — HP DesignJet T630 Monitor")
        self.setMinimumWidth(520)
        self._settings = deepcopy(settings)
        self._trust_store = trust_store
        self._on_test_notification = on_test_notification

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self._build_connection_tab(), "Connection & Sources")
        tabs.addTab(self._build_alerts_tab(), "Alerts & Behavior")
        tabs.addTab(self._build_security_tab(), "TLS & Startup")
        root_layout.addWidget(tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        root_layout.addWidget(buttons)

    def _build_connection_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.ip_edit = QLineEdit(self._settings.printer_ip)
        self.ip_edit.setPlaceholderText("192.168.1.58")
        form.addRow("Printer IP Address:", self.ip_edit)

        self.win_printer_combo = QComboBox()
        self.win_printer_combo.setEditable(True)
        self.win_printer_combo.addItem("(Auto-detect HP DesignJet T630)", "")
        for name in list_windows_printers():
            self.win_printer_combo.addItem(name, name)
        if self._settings.windows_printer_name:
            idx = self.win_printer_combo.findData(self._settings.windows_printer_name)
            if idx >= 0:
                self.win_printer_combo.setCurrentIndex(idx)
            else:
                self.win_printer_combo.setEditText(self._settings.windows_printer_name)
        form.addRow("Windows Printer Queue:", self.win_printer_combo)

        self.snmp_comm_edit = QLineEdit(self._settings.snmp_community)
        form.addRow("SNMP Community (read-only):", self.snmp_comm_edit)

        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(3, 60)
        self.poll_spin.setSuffix(" sec")
        self.poll_spin.setValue(self._settings.poll_interval_seconds)
        form.addRow("Refresh Interval:", self.poll_spin)

        self.enable_snmp_chk = QCheckBox("Enable SNMP v2c (1%-precision ink levels & impression counter)")
        self.enable_snmp_chk.setChecked(self._settings.enable_snmp)
        form.addRow("", self.enable_snmp_chk)

        self.enable_ipp_chk = QCheckBox("Enable IPP 2.0 (supplemental media & printer state)")
        self.enable_ipp_chk.setChecked(self._settings.enable_ipp)
        form.addRow("", self.enable_ipp_chk)

        self.enable_spooler_chk = QCheckBox("Enable Windows Print Spooler (AutoCAD filenames & queue)")
        self.enable_spooler_chk.setChecked(self._settings.enable_spooler)
        form.addRow("", self.enable_spooler_chk)

        return page

    def _build_alerts_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.notif_chk = QCheckBox("Enable Windows desktop notifications (even when dashboard is open)")
        self.notif_chk.setChecked(self._settings.notifications_enabled)
        form.addRow("", self.notif_chk)

        self.job_notif_chk = QCheckBox("Notify on every job event (created, updated, finished, cancelled)")
        self.job_notif_chk.setChecked(self._settings.notify_job_events)
        form.addRow("", self.job_notif_chk)

        self.sound_chk = QCheckBox("Play sound alert on new warnings / errors / job events")
        self.sound_chk.setChecked(self._settings.sound_alerts_enabled)
        form.addRow("", self.sound_chk)

        self.ink_low_spin = QSpinBox()
        self.ink_low_spin.setRange(5, 50)
        self.ink_low_spin.setSuffix(" %")
        self.ink_low_spin.setValue(self._settings.ink_low_threshold_percent)
        form.addRow("Low Ink Warning Threshold:", self.ink_low_spin)

        self.ink_crit_spin = QSpinBox()
        self.ink_crit_spin.setRange(1, 30)
        self.ink_crit_spin.setSuffix(" %")
        self.ink_crit_spin.setValue(self._settings.ink_critical_threshold_percent)
        form.addRow("Critical Ink Alert Threshold:", self.ink_crit_spin)

        self.tray_close_chk = QCheckBox("Minimize to Windows system tray when closing window")
        self.tray_close_chk.setChecked(self._settings.minimize_to_tray)
        form.addRow("", self.tray_close_chk)

        self.start_min_chk = QCheckBox("Start minimized in system tray")
        self.start_min_chk.setChecked(self._settings.start_minimized)
        form.addRow("", self.start_min_chk)

        if self._on_test_notification is not None:
            test_btn = QPushButton("Send Test Notification")
            test_btn.clicked.connect(self._on_test_notification)
            form.addRow("", test_btn)

        return page

    def _build_security_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        self.startup_chk = QCheckBox("Start automatically when Windows starts (current user)")
        self.startup_chk.setChecked(self._settings.start_with_windows)
        layout.addWidget(self.startup_chk)

        self.tls_pin_chk = QCheckBox(
            "Pin printer's self-signed HTTPS certificate locally (per-host TOFU)"
        )
        self.tls_pin_chk.setChecked(self._settings.trust_printer_self_signed_cert)
        layout.addWidget(self.tls_pin_chk)

        pin_info = self._trust_store.get_pinned(self._settings.printer_ip)
        if pin_info:
            pin_txt = (
                f"<b>Pinned Host:</b> {pin_info.host}<br>"
                f"<b>Certificate CN:</b> {pin_info.subject_cn or 'N/A'}<br>"
                f"<b>Valid Until:</b> {pin_info.not_after or 'N/A'}<br>"
                f"<b>SHA-256:</b> <code>{pin_info.sha256_hex}</code>"
            )
        else:
            pin_txt = "No certificate pinned yet for this IP address. It will be pinned on first HTTPS connection."

        self.pin_lbl = QLabel(pin_txt)
        self.pin_lbl.setWordWrap(True)
        self.pin_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.pin_lbl)

        btn_row = QHBoxLayout()
        reset_btn = QPushButton("Reset Pinned Certificate")
        reset_btn.setObjectName("DangerButton")
        reset_btn.clicked.connect(self._reset_cert_pin)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        note = QLabel(
            "Note: TLS verification is never disabled globally. Only connections to the "
            "configured printer IP are verified against its locally pinned SHA-256 leaf fingerprint. "
            "No printer passwords or credentials are stored."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        return page

    def _reset_cert_pin(self) -> None:
        host = self.ip_edit.text().strip() or self._settings.printer_ip
        self._trust_store.reset_pin(host)
        self.pin_lbl.setText(f"Pinned certificate cleared for {host}. It will be re-pinned on next poll.")

    def _on_save(self) -> None:
        self._settings.printer_ip = self.ip_edit.text().strip() or "192.168.1.58"
        selected_data = self.win_printer_combo.currentData()
        if selected_data is not None:
            self._settings.windows_printer_name = str(selected_data)
        else:
            txt = self.win_printer_combo.currentText().strip()
            self._settings.windows_printer_name = "" if txt.startswith("(Auto-detect") else txt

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
                "Startup Setting",
                f"Could not update Windows Startup registry entry:\n{err}",
            )
        else:
            self._settings.start_with_windows = want_startup

        self._settings.clamp()
        self.accept()

    def get_settings(self) -> AppSettings:
        return self._settings
