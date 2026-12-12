"""Phone & PhoneBox Companion dialog with scannable QR code and widget key guide."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.config import AppSettings
from src.mobile.phonebox_client import PHONEBOX_KEYS_DOC, PhoneBoxBridge
from src.mobile.web_server import MobileWebServer


def render_qr_pixmap(url: str, size: int = 210) -> Optional[QPixmap]:
    """Render a crisp scannable QR code using qrcode + QPainter (no Pillow dependency)."""
    try:
        import qrcode

        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=2,
        )
        qr.add_data(url)
        qr.make(fit=True)
        matrix = qr.get_matrix()
        n = len(matrix)
        if n == 0:
            return None

        pix = QPixmap(size, size)
        pix.fill(QColor("#FFFFFF"))
        painter = QPainter(pix)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#0F172A"))

        cell = size / float(n)
        for r, row in enumerate(matrix):
            for c, val in enumerate(row):
                if val:
                    x = int(round(c * cell))
                    y = int(round(r * cell))
                    w = int(round((c + 1) * cell)) - x
                    h = int(round((r + 1) * cell)) - y
                    painter.drawRect(x, y, max(1, w), max(1, h))
        painter.end()
        return pix
    except Exception:
        return None


class PhoneCompanionDialog(QDialog):
    """Shows the Mobile Web Dashboard QR code + PhoneBox Push/Notify setup."""

    def __init__(
        self,
        settings: AppSettings,
        web_server: MobileWebServer,
        phonebox: PhoneBoxBridge,
        on_apply: Callable[[AppSettings], None],
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Phone Dashboard & PhoneBox Integration")
        self.setMinimumSize(620, 540)
        self._settings = settings
        self._web_server = web_server
        self._phonebox = phonebox
        self._on_apply = on_apply

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self._build_mobile_web_tab(), "Phone Web Dashboard (QR)")
        tabs.addTab(self._build_phonebox_tab(), "PhoneBox Integration (ersinkoc/phonebox)")
        root.addWidget(tabs)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close
        )
        btns.accepted.connect(self._save_and_close)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _build_mobile_web_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        top = QHBoxLayout()
        self.mobile_chk = QCheckBox("Enable built-in Mobile Web Dashboard on local Wi-Fi")
        self.mobile_chk.setChecked(self._settings.mobile_server_enabled)
        top.addWidget(self.mobile_chk, 1)

        top.addWidget(QLabel("Port:"))
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(self._settings.mobile_server_port)
        top.addWidget(self.port_spin)
        layout.addLayout(top)

        url = self._web_server.get_lan_url()
        embed_url = self._web_server.get_embed_url()

        card = QFrame()
        card.setObjectName("SubCard")
        cl = QHBoxLayout(card)
        cl.setContentsMargins(14, 14, 14, 14)
        cl.setSpacing(16)

        qr_lbl = QLabel()
        qr_lbl.setFixedSize(216, 216)
        qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_lbl.setStyleSheet("background-color: #FFFFFF; border-radius: 10px; padding: 3px;")
        pix = render_qr_pixmap(url, 210)
        if pix is not None:
            qr_lbl.setPixmap(pix)
        else:
            qr_lbl.setText("QR unavailable")
        cl.addWidget(qr_lbl)

        info_col = QVBoxLayout()
        info_col.setSpacing(8)
        status_txt = (
            f"<b>Status:</b> Running on port {self._web_server.port}"
            if self._web_server.is_running
            else f"<b>Status:</b> Stopped ({self._web_server.last_error or 'disabled'})"
        )
        status_lbl = QLabel(status_txt)
        info_col.addWidget(status_lbl)

        url_lbl = QLabel(f"<b>Phone URL (iPhone &amp; Android):</b><br><code>{url}</code>")
        url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        url_lbl.setWordWrap(True)
        info_col.addWidget(url_lbl)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton("Copy URL")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(url))
        btn_row.addWidget(copy_btn)

        open_btn = QPushButton("Open Preview")
        open_btn.setObjectName("PrimaryButton")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        btn_row.addWidget(open_btn)
        btn_row.addStretch(1)
        info_col.addLayout(btn_row)

        embed_lbl = QLabel(
            f"<b>PhoneBox Web Widget URL (compact mode):</b><br><code>{embed_url}</code>"
        )
        embed_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        embed_lbl.setWordWrap(True)
        info_col.addWidget(embed_lbl)

        copy_embed_btn = QPushButton("Copy PhoneBox Embed URL")
        copy_embed_btn.clicked.connect(lambda: QApplication.clipboard().setText(embed_url))
        info_col.addWidget(copy_embed_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        info_col.addStretch(1)
        cl.addLayout(info_col, 1)
        layout.addWidget(card)

        tip = QLabel(
            "<b>How to use on your phone:</b> Make sure your phone is on the same Wi-Fi network "
            "as this PC, then scan the QR code with your phone camera. On iPhone Safari or Android "
            "Chrome, tap <i>Add to Home Screen</i> for a full-screen app experience, and tap the "
            "<b>Alerts</b> button in the mobile header to enable sound &amp; vibration chimes. "
            "If Windows Defender Firewall prompts on first LAN connection, allow Private networks."
        )
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        layout.addStretch(1)
        return page

    def _build_phonebox_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self.pb_chk = QCheckBox(
            "Push live T630 stats &amp; job/error notifications to local PhoneBox agent"
        )
        self.pb_chk.setChecked(self._settings.phonebox_enabled)
        layout.addWidget(self.pb_chk)

        form = QFormLayout()
        form.setSpacing(8)
        self.pb_url_edit = QLineEdit(self._settings.phonebox_url)
        self.pb_url_edit.setPlaceholderText("http://127.0.0.1:8765")
        form.addRow("PhoneBox Agent URL:", self.pb_url_edit)

        self.pb_page_edit = QLineEdit(self._settings.phonebox_notify_page)
        self.pb_page_edit.setPlaceholderText("(Optional) Page ID to switch to on alerts, e.g. printer")
        form.addRow("Auto-Switch Page ID:", self.pb_page_edit)

        self.pb_token_edit = QLineEdit(self._settings.phonebox_webhook_token)
        self.pb_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pb_token_edit.setPlaceholderText("(Not needed for 127.0.0.1 — only for remote PC)")
        form.addRow("Webhook Token:", self.pb_token_edit)
        layout.addLayout(form)

        test_row = QHBoxLayout()
        test_btn = QPushButton("Test PhoneBox Connection & Notify")
        test_btn.setObjectName("PrimaryButton")
        test_btn.clicked.connect(self._test_phonebox)
        test_row.addWidget(test_btn)

        self.pb_status_lbl = QLabel("")
        self.pb_status_lbl.setObjectName("Muted")
        test_row.addWidget(self.pb_status_lbl, 1)
        layout.addLayout(test_row)

        keys_title = QLabel("<b>PhoneBox 'Pushed value' Widget Keys Published Automatically:</b>")
        layout.addWidget(keys_title)

        table = QTableWidget(len(PHONEBOX_KEYS_DOC), 3)
        table.setHorizontalHeaderLabels(["Widget Key", "Style", "Live Data"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hdr = table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for row_idx, (k, style, desc) in enumerate(PHONEBOX_KEYS_DOC):
            table.setItem(row_idx, 0, QTableWidgetItem(k))
            table.setItem(row_idx, 1, QTableWidgetItem(style))
            table.setItem(row_idx, 2, QTableWidgetItem(desc))
        layout.addWidget(table, 1)

        note = QLabel(
            "Tip: In PhoneBox's visual editor, you can either add <b>Pushed value</b> widgets using the "
            "keys above OR add a single <b>Custom HTML / Web page</b> widget pointing to "
            f"<code>{self._web_server.get_embed_url()}</code>."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        return page

    def _test_phonebox(self) -> None:
        tmp = PhoneBoxBridge(
            enabled=True,
            base_url=self.pb_url_edit.text().strip() or "http://127.0.0.1:8765",
            notify_page=self.pb_page_edit.text().strip(),
            webhook_token=self.pb_token_edit.text().strip(),
        )
        ok, msg = tmp.test_connection()
        tmp.close()
        self.pb_status_lbl.setText(msg)
        if not ok:
            QMessageBox.information(
                self,
                "PhoneBox Connection Test",
                f"{msg}\n\nMake sure the PhoneBox desktop agent is installed and running on your PC.",
            )

    def _save_and_close(self) -> None:
        self._settings.mobile_server_enabled = self.mobile_chk.isChecked()
        self._settings.mobile_server_port = self.port_spin.value()
        self._settings.phonebox_enabled = self.pb_chk.isChecked()
        self._settings.phonebox_url = self.pb_url_edit.text().strip() or "http://127.0.0.1:8765"
        self._settings.phonebox_notify_page = self.pb_page_edit.text().strip()
        self._settings.phonebox_webhook_token = self.pb_token_edit.text().strip()
        self._settings.clamp()
        self._on_apply(self._settings)
        self.accept()
