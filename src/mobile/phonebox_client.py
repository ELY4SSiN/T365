"""ersinkoc/phonebox local webhook/push integration client.

Pushes live HP DesignJet T630 metrics to PhoneBox's local agent (default http://127.0.0.1:8765)
using documented /api/push/<key> and /api/notify endpoints. All calls execute off the UI thread
and fail softly when PhoneBox is not running.
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Any, Optional

import requests

from src.alerts.notifier import AlertEvent
from src.models import AlertSeverity, PrinterSnapshot, PrinterState

logger = logging.getLogger(__name__)

# Stable PhoneBox "Pushed value" widget keys published by this monitor
PHONEBOX_KEYS_DOC: list[tuple[str, str, str]] = [
    ("t630_status", "Value", "Printer state (Ready / Printing / Warning / Error / Offline)"),
    ("t630_job", "Value + Progress", "Current print job filename, sheet progress bar, and ETA"),
    ("t630_queue", "List", "All active & queued print jobs with status"),
    ("t630_roll", "Value", "36-inch paper roll status, width, and media type"),
    ("t630_inks", "List", "All 4 CMYK ink cartridge levels (1% SNMP precision)"),
    ("t630_ink_c", "Gauge / Progress", "Cyan ink level (%)"),
    ("t630_ink_m", "Gauge / Progress", "Magenta ink level (%)"),
    ("t630_ink_y", "Gauge / Progress", "Yellow ink level (%)"),
    ("t630_ink_k", "Gauge / Progress", "Black ink level (%)"),
    ("t630_counts", "List", "Waiting, Completed, Failed/Cancelled & Lifetime Impressions"),
]


class PhoneBoxBridge:
    """Asynchronous local HTTP publisher for ersinkoc/phonebox."""

    def __init__(
        self,
        enabled: bool = False,
        base_url: str = "http://127.0.0.1:8765",
        notify_page: str = "",
        webhook_token: str = "",
    ):
        self.enabled = enabled
        self.base_url = (base_url or "http://127.0.0.1:8765").rstrip("/")
        self.notify_page = notify_page.strip()
        self.webhook_token = webhook_token.strip()
        self._queue: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue(maxsize=64)
        self._stop_event = threading.Event()
        self._session = requests.Session()
        self._session.trust_env = False
        self._thread = threading.Thread(
            target=self._run_loop, name="PhoneBoxBridge", daemon=True
        )
        self._thread.start()
        self._last_error_logged = False

    def configure(
        self,
        enabled: bool,
        base_url: str,
        notify_page: str = "",
        webhook_token: str = "",
    ) -> None:
        self.enabled = enabled
        self.base_url = (base_url or "http://127.0.0.1:8765").rstrip("/")
        self.notify_page = notify_page.strip()
        self.webhook_token = webhook_token.strip()
        self._last_error_logged = False

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(("__stop__", {}))
        except queue.Full:
            pass
        try:
            self._session.close()
        except Exception:
            pass

    def _headers(self) -> dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if self.webhook_token:
            hdrs["Authorization"] = f"Bearer {self.webhook_token}"
        return hdrs

    def _enqueue(self, path: str, payload: dict[str, Any]) -> None:
        if not self.enabled:
            return
        try:
            if self._queue.full():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
            self._queue.put_nowait((path, payload))
        except Exception:
            pass

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                path, payload = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if path == "__stop__":
                break
            try:
                resp = self._session.post(
                    f"{self.base_url}{path}",
                    json=payload,
                    headers=self._headers(),
                    timeout=2.0,
                )
                if resp.status_code < 400:
                    self._last_error_logged = False
            except Exception as exc:
                if not self._last_error_logged:
                    logger.debug("PhoneBox push to %s%s skipped: %s", self.base_url, path, exc)
                    self._last_error_logged = True

    def test_connection(self) -> tuple[bool, str]:
        """Synchronously verify PhoneBox agent reachability and send a test notification."""
        try:
            r = self._session.get(
                f"{self.base_url}/api/push",
                headers=self._headers(),
                timeout=2.5,
            )
            if r.status_code >= 400:
                return False, f"PhoneBox returned HTTP {r.status_code}"
            nr = self._session.post(
                f"{self.base_url}/api/notify",
                json={
                    "title": "HP DesignJet T630 Connected",
                    "text": "Live plotter stats and job notifications are now linked to PhoneBox.",
                    "level": "ok",
                    "vibrate": True,
                    "sound": True,
                },
                headers=self._headers(),
                timeout=2.5,
            )
            if nr.status_code >= 400:
                return False, f"PhoneBox /api/notify returned HTTP {nr.status_code}"
            return True, f"Connected to PhoneBox at {self.base_url}"
        except Exception as exc:
            return False, f"Could not reach PhoneBox at {self.base_url}: {exc}"

    @staticmethod
    def _state_level(state: PrinterState) -> str:
        if state in (PrinterState.ERROR, PrinterState.OFFLINE):
            return "error"
        if state == PrinterState.WARNING:
            return "warn"
        return "ok"

    def push_snapshot(self, snap: PrinterSnapshot) -> None:
        """Push all T630 widget keys to PhoneBox."""
        if not self.enabled:
            return

        # 1. Overall status
        self._enqueue(
            "/api/push/t630_status",
            {
                "title": "HP T630 Status",
                "value": snap.state.value,
                "sub": f"{snap.state_reason} · {snap.printer_ip}",
                "level": self._state_level(snap.state),
            },
        )

        # 2. Primary active print job + progress bar
        jobs = snap.active_jobs or ([snap.active_job] if snap.active_job else [])
        if jobs:
            j0 = jobs[0]
            sub_bits = [j0.progress_label]
            if j0.paper_form:
                sub_bits.append(j0.paper_form)
            payload: dict[str, Any] = {
                "title": "T630 Active Job",
                "value": j0.filename[:48],
                "sub": " · ".join(b for b in sub_bits if b),
                "level": "error" if j0.status.value == "Failed" else ("warn" if j0.status.value == "Paused" else "ok"),
            }
            if j0.progress_percent is not None:
                payload["progress"] = j0.progress_percent
            self._enqueue("/api/push/t630_job", payload)
        else:
            self._enqueue(
                "/api/push/t630_job",
                {
                    "title": "T630 Active Job",
                    "value": "Idle" if snap.online else "Offline",
                    "sub": "Ready for AutoCAD drawings" if snap.online else "Printer disconnected",
                    "level": "ok" if snap.online else "error",
                    "progress": 0,
                },
            )

        # 3. Full active queue list
        queue_items = [
            {
                "label": j.filename[:36],
                "value": f"{j.status.value}" + (f" ({j.hardware_sheets_done}/{j.total_pages})" if j.total_pages and j.hardware_sheets_done else (f" ({j.copies}x)" if j.copies > 1 else "")),
                "level": "error" if j.status.value == "Failed" else ("warn" if j.status.value == "Paused" else "ok"),
            }
            for j in jobs[:8]
        ] or [{"label": "Queue", "value": "Empty", "level": "ok"}]
        self._enqueue(
            "/api/push/t630_queue",
            {
                "title": f"T630 Queue ({len(jobs)})",
                "value": f"{len(jobs)} active",
                "items": queue_items,
            },
        )

        # 4. Paper roll
        roll = snap.primary_roll
        if roll:
            dims = f"{roll.width_mm} mm" if roll.width_mm else ""
            self._enqueue(
                "/api/push/t630_roll",
                {
                    "title": "T630 Paper Roll",
                    "value": "Loaded" if roll.is_loaded else "EMPTY",
                    "sub": " · ".join(x for x in (roll.media_type, dims) if x),
                    "level": "ok" if roll.is_loaded else "error",
                },
            )

        # 5. Inks (combined list + individual C/M/Y/K progress gauges)
        if snap.inks:
            ink_items = []
            for c in snap.inks:
                lvl = "error" if c.is_critical else ("warn" if c.is_low else "ok")
                pct = c.level_percent if c.level_percent is not None else 0
                ink_items.append({"label": c.name, "value": f"{pct}%", "level": lvl})
                self._enqueue(
                    f"/api/push/t630_ink_{c.color_code.lower()}",
                    {
                        "title": f"T630 {c.name} Ink",
                        "value": pct,
                        "unit": "%",
                        "progress": pct,
                        "color": c.hex_color,
                        "level": lvl,
                        "sub": c.part_number,
                    },
                )
            self._enqueue(
                "/api/push/t630_inks",
                {
                    "title": "T630 Ink Levels",
                    "value": " ".join(f"{c.color_code}:{c.level_percent}%" for c in snap.inks if c.level_percent is not None),
                    "items": ink_items,
                },
            )

        # 6. Summary counters
        self._enqueue(
            "/api/push/t630_counts",
            {
                "title": "T630 Summary",
                "value": f"{snap.jobs_completed} printed",
                "items": [
                    {"label": "Waiting", "value": str(snap.jobs_waiting), "level": "warn" if snap.jobs_waiting else "ok"},
                    {"label": "Completed", "value": str(snap.jobs_completed), "level": "ok"},
                    {"label": "Failed / Cancel", "value": str(snap.jobs_failed_or_cancelled), "level": "error" if snap.jobs_failed_or_cancelled else "ok"},
                    {"label": "Lifetime Plots", "value": str(snap.total_impressions or "—"), "level": "ok"},
                ],
            },
        )

    def send_notification(self, event: AlertEvent, sound_enabled: bool = True) -> None:
        """Forward a job lifecycle event or printer alert to PhoneBox's phone notification overlay."""
        if not self.enabled:
            return
        if event.severity in (AlertSeverity.CRITICAL, AlertSeverity.ERROR):
            lvl = "error"
        elif event.severity == AlertSeverity.WARNING:
            lvl = "warn"
        else:
            lvl = "ok"

        payload: dict[str, Any] = {
            "title": event.title,
            "text": event.message,
            "level": lvl,
            "vibrate": True,
            "sound": bool(sound_enabled),
            "wake": event.severity in (AlertSeverity.CRITICAL, AlertSeverity.ERROR, AlertSeverity.WARNING),
        }
        if self.notify_page:
            payload["page"] = self.notify_page
        self._enqueue("/api/notify", payload)
