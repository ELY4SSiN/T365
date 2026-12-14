"""Application configuration, persistence, and Windows startup integration."""

from __future__ import annotations

import json
import logging
import os
import sys
import winreg
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

APP_DIR_NAME = "HPDesignJetT630Monitor"
STARTUP_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_VALUE_NAME = "HPDesignJetT630Monitor"


def get_app_data_dir() -> Path:
    """Return per-user application data directory under %LOCALAPPDATA%."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    path = Path(base) / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_certs_dir() -> Path:
    path = get_app_data_dir() / "certs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_logs_dir() -> Path:
    path = get_app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_db_path() -> Path:
    return get_app_data_dir() / "job_history.db"


def get_settings_path() -> Path:
    return get_app_data_dir() / "settings.json"


@dataclass
class AppSettings:
    printer_ip: str = ""  # Empty on fresh install -> immediate LAN auto-discovery
    auto_detect_printer_ip: bool = True
    preferred_printer_serial: str = ""
    preferred_printer_hostname: str = ""
    windows_printer_name: str = ""  # Empty = auto-detect local Windows Print Spooler queue
    snmp_community: str = "public"
    poll_interval_seconds: int = 6
    ink_low_threshold_percent: int = 15
    ink_critical_threshold_percent: int = 8
    language: str = "fr"  # "fr" (default) or "en"
    theme: str = "dark"  # "dark" or "light"
    notifications_enabled: bool = True
    notify_job_events: bool = True
    sound_alerts_enabled: bool = True
    minimize_to_tray: bool = True
    start_minimized: bool = False
    start_with_windows: bool = False
    trust_printer_self_signed_cert: bool = True
    enable_snmp: bool = True
    enable_ipp: bool = True
    enable_spooler: bool = True
    # Mobile Web Dashboard (LAN PWA)
    mobile_server_enabled: bool = True
    mobile_server_port: int = 8780
    # ersinkoc/phonebox local webhook/push integration
    phonebox_enabled: bool = False
    phonebox_url: str = "http://127.0.0.1:8765"
    phonebox_notify_page: str = ""
    phonebox_webhook_token: str = ""

    def clamp(self) -> None:
        self.poll_interval_seconds = max(3, min(60, int(self.poll_interval_seconds)))
        self.ink_low_threshold_percent = max(5, min(50, int(self.ink_low_threshold_percent)))
        self.ink_critical_threshold_percent = max(
            1, min(self.ink_low_threshold_percent, int(self.ink_critical_threshold_percent))
        )
        if self.theme not in ("dark", "light"):
            self.theme = "dark"
        if self.language not in ("fr", "en"):
            self.language = "fr"
        self.printer_ip = self.printer_ip.strip()
        self.snmp_community = self.snmp_community.strip() or "public"
        self.mobile_server_port = max(1024, min(65535, int(self.mobile_server_port)))
        self.phonebox_url = (self.phonebox_url.strip() or "http://127.0.0.1:8765").rstrip("/")
        self.phonebox_notify_page = self.phonebox_notify_page.strip()
        self.phonebox_webhook_token = self.phonebox_webhook_token.strip()


def load_settings() -> AppSettings:
    path = get_settings_path()
    settings = AppSettings()
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for key, value in raw.items():
                if hasattr(settings, key):
                    setattr(settings, key, value)
        except Exception as exc:
            logger.warning("Failed to read settings file %s: %s", path, exc)
    settings.clamp()
    # Reflect real Windows Run registry state
    settings.start_with_windows = is_windows_startup_enabled()
    return settings


def save_settings(settings: AppSettings) -> None:
    settings.clamp()
    path = get_settings_path()
    try:
        data = asdict(settings)
        # Never persist optional remote webhook tokens in plaintext on disk
        data.pop("phonebox_webhook_token", None)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.error("Failed to save settings to %s: %s", path, exc)


def _startup_command() -> str:
    """Build the command line registered in HKCU\\...\\Run."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    project_root = Path(__file__).resolve().parent.parent
    main_script = project_root / "main.py"
    python_exe = Path(sys.executable)
    pythonw = python_exe.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else python_exe
    return f'"{exe}" "{main_script}" --minimized'


def is_windows_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_windows_startup(enabled: bool) -> tuple[bool, Optional[str]]:
    """Enable or disable starting automatically with Windows for current user."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, STARTUP_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, STARTUP_VALUE_NAME, 0, winreg.REG_SZ, _startup_command())
            else:
                try:
                    winreg.DeleteValue(key, STARTUP_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True, None
    except OSError as exc:
        logger.error("Failed to update Windows startup registry: %s", exc)
        return False, str(exc)
