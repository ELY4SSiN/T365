"""Phone & PhoneBox Companion dialog with scannable QR code and full French/English i18n."""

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
from src.i18n import get_language, tr
from src.mobile.phonebox_client import PHONEBOX_KEYS_DOC, PhoneBoxBridge
from src.mobile.web_server import MobileWebServer

PHONEBOX_KEYS_DOC_FR: list[tuple[str, str, str]] = [
    ("t630_status", "Valeur", "État du traceur (Prêt / Impression / Avertissement / Erreur / Hors ligne)"),
    ("t630_job", "Valeur + Barre", "Fichier en cours, barre de progression par feuille et temps restant"),
    ("t630_queue", "Liste", "Toutes les tâches actives et en attente avec leur statut"),
    ("t630_roll", "Valeur", "État du rouleau 36 pouces, largeur et type de papier"),
    ("t630_inks", "Liste", "Les 4 cartouches CMJN (précision SNMP à 1 %)"),
    ("t630_ink_c", "Jauge", "Niveau d'encre Cyan (%)"),
    ("t630_ink_m", "Jauge", "Niveau d'encre Magenta (%)"),
    ("t630_ink_y", "Jauge", "Niveau d'encre Jaune (%)"),
    ("t630_ink_k", "Jauge", "Niveau d'encre Noir (%)"),
    ("t630_counts", "Liste", "En attente, Terminées, Échecs/Annulées et Impressions totales"),
]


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
        self.setWindowTitle(tr("phone_title"))
        self.setMinimumSize(640, 560)
        self._settings = settings
        self._web_server = web_server
        self._phonebox = phonebox
        self._on_apply = on_apply

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        tabs = QTabWidget()
        tabs.addTab(self._build_mobile_web_tab(), tr("tab_phone_qr"))
        tabs.addTab(self._build_phonebox_tab(), tr("tab_phonebox"))
        root.addWidget(tabs)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close
        )
        btns.button(QDialogButtonBox.StandardButton.Save).setText(tr("btn_save"))
        btns.button(QDialogButtonBox.StandardButton.Close).setText(tr("btn_close"))
        btns.accepted.connect(self._save_and_close)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _build_mobile_web_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        top = QHBoxLayout()
        self.mobile_chk = QCheckBox(tr("chk_mobile_srv"))
        self.mobile_chk.setChecked(self._settings.mobile_server_enabled)
        top.addWidget(self.mobile_chk, 1)

        top.addWidget(QLabel(tr("lbl_port")))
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
            qr_lbl.setText(tr("qr_unavailable"))
        cl.addWidget(qr_lbl)

        info_col = QVBoxLayout()
        info_col.setSpacing(8)
        status_txt = (
            tr("srv_running", port=self._web_server.port)
            if self._web_server.is_running
            else tr("srv_stopped", reason=self._web_server.last_error or tr("disabled"))
        )
        info_col.addWidget(QLabel(status_txt))

        url_lbl = QLabel(tr("lbl_phone_url", url=url))
        url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        url_lbl.setWordWrap(True)
        info_col.addWidget(url_lbl)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton(tr("btn_copy_url"))
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(url))
        btn_row.addWidget(copy_btn)

        open_btn = QPushButton(tr("btn_open_preview"))
        open_btn.setObjectName("PrimaryButton")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        btn_row.addWidget(open_btn)
        btn_row.addStretch(1)
        info_col.addLayout(btn_row)

        embed_lbl = QLabel(tr("lbl_embed_url", url=embed_url))
        embed_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        embed_lbl.setWordWrap(True)
        info_col.addWidget(embed_lbl)

        copy_embed_btn = QPushButton(tr("btn_copy_embed"))
        copy_embed_btn.clicked.connect(lambda: QApplication.clipboard().setText(embed_url))
        info_col.addWidget(copy_embed_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        info_col.addStretch(1)
        cl.addLayout(info_col, 1)
        layout.addWidget(card)

        tip = QLabel(tr("phone_tip"))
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

        self.pb_chk = QCheckBox(tr("chk_pb_enable"))
        self.pb_chk.setChecked(self._settings.phonebox_enabled)
        layout.addWidget(self.pb_chk)

        form = QFormLayout()
        form.setSpacing(8)
        self.pb_url_edit = QLineEdit(self._settings.phonebox_url)
        self.pb_url_edit.setPlaceholderText("http://127.0.0.1:8765")
        form.addRow(tr("lbl_pb_url"), self.pb_url_edit)

        self.pb_page_edit = QLineEdit(self._settings.phonebox_notify_page)
        self.pb_page_edit.setPlaceholderText(tr("ph_pb_page"))
        form.addRow(tr("lbl_pb_page"), self.pb_page_edit)

        self.pb_token_edit = QLineEdit(self._settings.phonebox_webhook_token)
        self.pb_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pb_token_edit.setPlaceholderText(tr("ph_pb_token"))
        form.addRow(tr("lbl_pb_token"), self.pb_token_edit)
        layout.addLayout(form)

        test_row = QHBoxLayout()
        test_btn = QPushButton(tr("btn_pb_test"))
        test_btn.setObjectName("PrimaryButton")
        test_btn.clicked.connect(self._test_phonebox)
        test_row.addWidget(test_btn)

        self.pb_status_lbl = QLabel("")
        self.pb_status_lbl.setObjectName("Muted")
        test_row.addWidget(self.pb_status_lbl, 1)
        layout.addLayout(test_row)

        layout.addWidget(QLabel(tr("lbl_pb_keys")))

        keys_doc = PHONEBOX_KEYS_DOC_FR if get_language() == "fr" else PHONEBOX_KEYS_DOC
        table = QTableWidget(len(keys_doc), 3)
        table.setHorizontalHeaderLabels([tr("col_pb_key"), tr("col_pb_style"), tr("col_pb_data")])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hdr = table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for row_idx, (k, style, desc) in enumerate(keys_doc):
            table.setItem(row_idx, 0, QTableWidgetItem(k))
            table.setItem(row_idx, 1, QTableWidgetItem(style))
            table.setItem(row_idx, 2, QTableWidgetItem(desc))
        layout.addWidget(table, 1)

        note = QLabel(tr("pb_tip", url=self._web_server.get_embed_url()))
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
                tr("pb_test_title"),
                tr("pb_test_hint", msg=msg),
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
