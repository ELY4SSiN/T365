"""Dark and Light theme palettes and Qt StyleSheets (QSS)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg_window: str
    bg_card: str
    bg_card_alt: str
    bg_input: str
    border: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    success: str
    success_bg: str
    warning: str
    warning_bg: str
    error: str
    error_bg: str
    info: str
    info_bg: str
    neutral: str
    neutral_bg: str
    table_alt: str
    table_selected: str


DARK_PALETTE = ThemePalette(
    name="dark",
    bg_window="#0F141B",
    bg_card="#161D27",
    bg_card_alt="#1C2532",
    bg_input="#111822",
    border="#263244",
    border_strong="#36465E",
    text_primary="#F1F5F9",
    text_secondary="#CBD5E1",
    text_muted="#8A99AE",
    accent="#3B82F6",
    accent_hover="#2563EB",
    success="#22C55E",
    success_bg="#122B20",
    warning="#F59E0B",
    warning_bg="#2E2311",
    error="#EF4444",
    error_bg="#33161B",
    info="#38BDF8",
    info_bg="#12263A",
    neutral="#94A3B8",
    neutral_bg="#1E293B",
    table_alt="#1A222E",
    table_selected="#1E3A5F",
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    bg_window="#F3F6FA",
    bg_card="#FFFFFF",
    bg_card_alt="#F8FAFC",
    bg_input="#FFFFFF",
    border="#DCE3EE",
    border_strong="#BCC8DA",
    text_primary="#0F172A",
    text_secondary="#334155",
    text_muted="#64748B",
    accent="#2563EB",
    accent_hover="#1D4ED8",
    success="#15803D",
    success_bg="#DCFCE7",
    warning="#B45309",
    warning_bg="#FEF3C7",
    error="#DC2626",
    error_bg="#FEE2E2",
    info="#0369A1",
    info_bg="#E0F2FE",
    neutral="#475569",
    neutral_bg="#E2E8F0",
    table_alt="#F8FAFC",
    table_selected="#DBEAFE",
)


def get_palette(theme_name: str) -> ThemePalette:
    return LIGHT_PALETTE if theme_name == "light" else DARK_PALETTE


def build_stylesheet(p: ThemePalette) -> str:
    return f"""
    QMainWindow, QDialog {{
        background-color: {p.bg_window};
        color: {p.text_primary};
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
    }}

    QWidget {{
        color: {p.text_primary};
        font-family: "Segoe UI", "Inter", sans-serif;
    }}

    QFrame#Card {{
        background-color: {p.bg_card};
        border: 1px solid {p.border};
        border-radius: 12px;
    }}

    QFrame#SubCard {{
        background-color: {p.bg_card_alt};
        border: 1px solid {p.border};
        border-radius: 8px;
    }}

    QFrame#HeaderBar {{
        background-color: {p.bg_card};
        border-bottom: 1px solid {p.border};
    }}

    QFrame#FooterBar {{
        background-color: {p.bg_card};
        border-top: 1px solid {p.border};
    }}

    QLabel#PageTitle {{
        font-size: 18px;
        font-weight: 700;
        color: {p.text_primary};
    }}

    QLabel#Subtitle {{
        font-size: 12px;
        color: {p.text_muted};
    }}

    QLabel#SectionTitle {{
        font-size: 13px;
        font-weight: 700;
        color: {p.text_primary};
        letter-spacing: 0.3px;
    }}

    QLabel#KpiValue {{
        font-size: 26px;
        font-weight: 700;
        color: {p.text_primary};
    }}

    QLabel#KpiLabel {{
        font-size: 11px;
        font-weight: 600;
        color: {p.text_muted};
        text-transform: uppercase;
    }}

    QLabel#Muted {{
        font-size: 12px;
        color: {p.text_muted};
    }}

    QPushButton {{
        background-color: {p.bg_card_alt};
        color: {p.text_primary};
        border: 1px solid {p.border};
        border-radius: 8px;
        padding: 6px 12px;
        font-weight: 600;
        font-size: 12px;
    }}
    QPushButton:hover {{
        border-color: {p.border_strong};
        background-color: {p.border};
    }}
    QPushButton:pressed {{
        background-color: {p.bg_input};
    }}
    QPushButton:disabled {{
        color: {p.text_muted};
    }}

    QPushButton#PrimaryButton {{
        background-color: {p.accent};
        color: #FFFFFF;
        border: 1px solid {p.accent};
    }}
    QPushButton#PrimaryButton:hover {{
        background-color: {p.accent_hover};
        border-color: {p.accent_hover};
    }}

    QPushButton#DangerButton {{
        background-color: {p.error_bg};
        color: {p.error};
        border: 1px solid {p.error};
    }}

    QLineEdit, QSpinBox, QComboBox {{
        background-color: {p.bg_input};
        color: {p.text_primary};
        border: 1px solid {p.border};
        border-radius: 7px;
        padding: 5px 10px;
        font-size: 12px;
        min-height: 22px;
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
        border-color: {p.accent};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {p.bg_card};
        color: {p.text_primary};
        border: 1px solid {p.border};
        selection-background-color: {p.table_selected};
    }}

    QCheckBox {{
        spacing: 8px;
        color: {p.text_primary};
        font-size: 13px;
    }}

    QProgressBar {{
        background-color: {p.bg_input};
        border: 1px solid {p.border};
        border-radius: 5px;
        height: 10px;
        text-align: center;
    }}
    QProgressBar::chunk {{
        background-color: {p.accent};
        border-radius: 4px;
    }}

    QTableWidget {{
        background-color: {p.bg_card};
        alternate-background-color: {p.table_alt};
        color: {p.text_primary};
        gridline-color: {p.border};
        border: 1px solid {p.border};
        border-radius: 8px;
        selection-background-color: {p.table_selected};
        selection-color: {p.text_primary};
        font-size: 12px;
    }}
    QTableWidget::item {{
        padding: 6px 8px;
        border-bottom: 1px solid {p.border};
    }}
    QHeaderView::section {{
        background-color: {p.bg_card_alt};
        color: {p.text_muted};
        padding: 7px 8px;
        border: none;
        border-bottom: 1px solid {p.border};
        font-weight: 700;
        font-size: 11px;
        text-transform: uppercase;
    }}

    QScrollArea {{
        border: none;
        background-color: {p.bg_window};
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: {p.bg_window};
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 0px;
    }}
    QScrollBar::handle:vertical {{
        background: {p.border_strong};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
    }}
    QScrollBar::handle:horizontal {{
        background: {p.border_strong};
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
    }}

    QTabWidget::pane {{
        border: 1px solid {p.border};
        border-radius: 8px;
        background-color: {p.bg_card};
    }}
    QTabBar::tab {{
        background-color: {p.bg_card_alt};
        color: {p.text_muted};
        padding: 7px 14px;
        border: 1px solid {p.border};
        border-bottom: none;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        margin-right: 4px;
        font-weight: 600;
    }}
    QTabBar::tab:selected {{
        background-color: {p.bg_card};
        color: {p.text_primary};
        border-color: {p.border_strong};
    }}
    """
