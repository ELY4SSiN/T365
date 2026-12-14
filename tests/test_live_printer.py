"""Live read-only verification against the HP DesignJet T630 with automatic IP discovery.

Run with: .venv\\Scripts\\python.exe tests\\test_live_printer.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests

from src.config import AppSettings, get_settings_path
from src.i18n import set_language
from src.monitor.coordinator import MonitorCoordinator
from src.monitor.discovery import find_best_t630_printer
from src.monitor.tls_trust import PinnedFingerprintAdapter


def main() -> int:
    set_language("fr")
    print("=== LIVE VERIFICATION: HP DesignJet T630 (Auto-Discovery + French UI) ===")

    # 1. Auto-detect printer IP on the local network
    found = find_best_t630_printer(community="public")
    assert found is not None, "Could not auto-detect HP DesignJet T630 on LAN!"
    print(f"[PASS] Auto-detected printer: {found.display_label} (SN={found.serial_number}, via {found.source})")

    # 2. Verify pinned TLS rejects a wrong certificate fingerprint
    bad_session = requests.Session()
    bad_session.trust_env = False
    bad_session.mount(f"https://{found.ip}", PinnedFingerprintAdapter("00" * 32))
    try:
        bad_session.get(f"https://{found.ip}/DevMgmt/ProductStatusDyn.xml", timeout=4)
        print("[FAIL] Mismatched TLS fingerprint was NOT rejected!")
        return 1
    except requests.exceptions.SSLError:
        print("[PASS] TLS pinning strictly rejects mismatched certificate fingerprint.")

    # 3. Simulate a true FRESH INSTALL (empty printer_ip & empty windows_printer_name!)
    # Preserve any existing user settings.json so running this test does not alter local prefs
    settings_file = get_settings_path()
    settings_backup = settings_file.read_text(encoding="utf-8") if settings_file.exists() else None
    try:
        settings = AppSettings()  # printer_ip="", auto_detect_printer_ip=True, windows_printer_name=""
        assert settings.printer_ip == ""
        assert settings.windows_printer_name == ""
        assert settings.language == "fr"
        coord = MonitorCoordinator(settings=settings)
        snap = coord.poll_once()
        coord.close()
    finally:
        if settings_backup is not None:
            settings_file.write_text(settings_backup, encoding="utf-8")

    assert snap.online, f"Expected printer online on fresh-install auto-detect, got error: {snap.last_error}"
    assert snap.windows_printer_name != "", "Expected local Windows Print Spooler queue to auto-detect!"
    print(f"[PASS] Fresh-install auto-detected IP: {snap.printer_ip} ({snap.model_name}, SN={snap.serial_number})")
    print(f"[PASS] Fresh-install auto-detected Windows Spooler: {snap.windows_printer_name}")
    print(f"[PASS] Status: {snap.state.value} ({snap.state_reason})")
    print(f"[PASS] Pinned TLS SHA-256: {snap.tls_fingerprint}")

    for src in snap.sources:
        status_str = "PASS" if src.ok else "WARN"
        print(f"[{status_str}] Source {src.name}: ok={src.ok}, latency={src.latency_ms}ms, detail={src.detail}")

    assert len(snap.inks) == 4, f"Expected 4 CMYK cartridges, got {len(snap.inks)}"
    ink_summary = ", ".join(f"{c.color_code}={c.level_percent}% ({c.level_source})" for c in snap.inks)
    print(f"[PASS] Ink Cartridges: {ink_summary}")

    roll = snap.primary_roll
    assert roll is not None, "Expected Roll1 in media_sources"
    print(
        f"[PASS] Paper Roll (Roll1): loaded={roll.is_loaded}, type={roll.media_type}, "
        f"width={roll.width_mm}mm, state={roll.tray_state}"
    )

    # 4. Verify French PySide6 MainWindow renders cleanly in Dark & Light themes
    os.environ.setdefault("QT_QPA_PLATFORM", "windows")
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow(settings)
    win._on_snapshot_ready(snap)
    assert win.history_table.rowCount() == len(snap.job_history)
    win.toggle_theme()
    win.toggle_theme()
    win.quit_application()
    print("[PASS] French PySide6 MainWindow rendered live snapshot cleanly.")
    print("=== ALL LIVE CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
