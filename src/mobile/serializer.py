"""JSON snapshot serialization and LAN IP detection for mobile clients."""

from __future__ import annotations

import socket
from datetime import datetime
from typing import Any, Optional

from src.i18n import (
    get_language,
    tr_bin_name,
    tr_ink_name,
    tr_job_status,
    tr_media_type,
    tr_setting_token,
    tr_source,
    tr_state,
    tr_tray_state,
)
from src.models import PrinterSnapshot
from src.monitor.job_tracker import format_duration


def get_lan_ip(target_ip: str = "") -> str:
    """Return this PC's active LAN IPv4 address on the route toward the printer or LAN."""
    probes = [p for p in (target_ip, "192.168.1.1", "10.0.0.1", "8.8.8.8") if p]
    for probe_ip in probes:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe_ip, 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            sock.close()
    return "127.0.0.1"


def _fmt_dt(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


def _fmt_time(dt: Optional[datetime]) -> str:
    return dt.strftime("%H:%M:%S") if dt else ""


def snapshot_to_dict(snap: PrinterSnapshot) -> dict[str, Any]:
    """Serialize PrinterSnapshot to a clean JSON-ready dictionary for web/mobile clients."""
    return {
        "lang": get_language(),
        "timestamp": _fmt_dt(snap.timestamp),
        "time_short": _fmt_time(snap.timestamp),
        "online": snap.online,
        "state": snap.state.value,
        "state_label": tr_state(snap.state),
        "state_reason": snap.state_reason,
        "printer_ip": snap.printer_ip,
        "model_name": snap.model_name,
        "serial_number": snap.serial_number,
        "firmware_version": snap.firmware_version,
        "windows_printer_name": snap.windows_printer_name,
        "total_impressions": snap.total_impressions,
        "jobs_waiting": snap.jobs_waiting,
        "jobs_completed": snap.jobs_completed,
        "jobs_failed_or_cancelled": snap.jobs_failed_or_cancelled,
        "last_error": snap.last_error,
        "alerts": [
            {
                "key": a.key,
                "category": a.category,
                "severity": a.severity.value,
                "title": a.title,
                "message": a.message,
                "source": a.source,
                "notifiable": a.notifiable,
            }
            for a in snap.alerts
        ],
        "active_jobs": [
            {
                "filename": j.filename,
                "folder_path": j.folder_path,
                "full_path": j.full_path,
                "status": j.status.value,
                "status_label": tr_job_status(j.status),
                "pages_printed": j.pages_printed,
                "total_pages": j.total_pages,
                "copies": j.copies,
                "hardware_sheets_done": j.hardware_sheets_done,
                "progress_percent": j.progress_percent,
                "progress_label": j.progress_label,
                "started_at": _fmt_time(j.started_at),
                "user_name": j.user_name,
                "source": tr_source(j.source),
                "printer_job_state": j.printer_job_state,
                "paper_form": j.paper_form,
                "paper_width_mm": j.paper_width_mm,
                "paper_length_mm": j.paper_length_mm,
                "color_mode": tr_setting_token(j.color_mode) if j.color_mode else "",
                "resolution": j.resolution,
                "orientation": tr_setting_token(j.orientation) if j.orientation else "",
                "datatype": j.datatype,
                "spooler_job_id": j.spooler_job_id,
                "queue_position": j.queue_position,
                "elapsed": format_duration(j.elapsed_seconds),
                "eta": format_duration(j.eta_seconds) if j.eta_seconds is not None else "",
            }
            for j in (snap.active_jobs or ([snap.active_job] if snap.active_job else []))
        ],
        "media_sources": [
            {
                "bin_id": m.bin_id,
                "display_name": tr_bin_name(m.bin_id, m.display_name),
                "is_roll": m.is_roll,
                "is_loaded": m.is_loaded,
                "tray_state": tr_tray_state(m.tray_state),
                "media_type": tr_media_type(m.media_type),
                "width_mm": m.width_mm,
                "width_inches": m.width_inches,
            }
            for m in snap.media_sources
        ],
        "inks": [
            {
                "color_code": c.color_code,
                "name": tr_ink_name(c.color_code, c.name),
                "hex_color": c.hex_color,
                "level_percent": c.level_percent,
                "level_source": tr_source(c.level_source),
                "part_number": c.part_number,
                "capacity_ml": c.capacity_ml,
                "expiration_date": c.expiration_date,
                "is_low": c.is_low,
                "is_critical": c.is_critical,
                "is_genuine": c.is_genuine,
            }
            for c in snap.inks
        ],
        "printhead": {
            "product_number": snap.printhead.product_number,
            "state": snap.printhead.state,
            "warranty_status": snap.printhead.warranty_status,
        }
        if snap.printhead
        else None,
        "job_history": [
            {
                "status": r.status.value,
                "status_label": tr_job_status(r.status),
                "filename": r.filename,
                "submitted_at": _fmt_dt(r.submitted_at),
                "finished_at": _fmt_dt(r.finished_at),
                "duration": format_duration(r.duration_seconds),
                "pages_printed": r.pages_printed,
                "total_pages": r.total_pages,
                "copies": r.copies,
                "paper_form": r.paper_form,
                "media_source": r.media_source,
                "media_type": tr_media_type(r.media_type) if r.media_type else "",
                "print_quality": tr_setting_token(r.print_quality) if r.print_quality else "",
                "color_mode": tr_setting_token(r.color_mode) if r.color_mode else "",
                "resolution": r.resolution,
                "ink_used_ml": r.ink_used_ml,
                "user_name": r.user_name,
                "data_source": tr_source(r.data_source),
                "status_detail": r.status_detail,
            }
            for r in snap.job_history[:60]
        ],
        "sources": [
            {
                "name": tr_source(s.name),
                "ok": s.ok,
                "latency_ms": s.latency_ms,
                "detail": s.detail,
            }
            for s in snap.sources
        ],
    }
