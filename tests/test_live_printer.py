"""Live read-only verification against the actual HP DesignJet T630 at 192.168.1.58.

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

from src.config import AppSettings
from src.monitor.coordinator import MonitorCoordinator
from src.monitor.tls_trust import PinnedFingerprintAdapter


def main() -> int:
    print("=== LIVE VERIFICATION: HP DesignJet T630 (192.168.1.58) ===")

    # 1. Verify pinned TLS rejects a wrong certificate fingerprint
    bad_session = requests.Session()
    bad_session.mount("https://192.168.1.58", PinnedFingerprintAdapter("00" * 32))
    try:
        bad_session.get("https://192.168.1.58/DevMgmt/ProductStatusDyn.xml", timeout=4)
        print("[FAIL] Mismatched TLS fingerprint was NOT rejected!")
        return 1
    except requests.exceptions.SSLError:
        print("[PASS] TLS pinning strictly rejects mismatched certificate fingerprint.")

    # 2. Live multi-source poll
    settings = AppSettings(printer_ip="192.168.1.58")
    coord = MonitorCoordinator(settings=settings)
    snap = coord.poll_once()
    coord.close()

    assert snap.online, f"Expected printer online, got error: {snap.last_error}"
    print(f"[PASS] Printer Online: {snap.model_name} (SN={snap.serial_number}, FW={snap.firmware_version})")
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

    print(
        f"[PASS] Jobs Summary: waiting={snap.jobs_waiting}, completed={snap.jobs_completed}, "
        f"failed/cancelled={snap.jobs_failed_or_cancelled}, history_rows={len(snap.job_history)}"
    )
    if snap.active_job:
        print(
            f"[PASS] Active Job: {snap.active_job.filename} | {snap.active_job.status.value} | "
            f"{snap.active_job.progress_label}"
        )

    # 3. Verify PySide6 MainWindow renders live snapshot cleanly in both Dark & Light mode
    os.environ.setdefault("QT_QPA_PLATFORM", "windows")
    from PySide6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow(settings)
    win._on_snapshot_ready(snap)
    assert win.history_table.rowCount() == len(snap.job_history)
    win.toggle_theme()  # Switch Dark -> Light
    win.toggle_theme()  # Switch Light -> Dark
    win.quit_application()
    print("[PASS] PySide6 MainWindow rendered live snapshot cleanly in Dark & Light themes.")
    print("=== ALL LIVE CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
