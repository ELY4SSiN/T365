"""Alert deduplication state machine and optional Windows sound alerts.

Ensures that an unresolved alert (e.g., Printer Disconnected, Paper Roll Empty,
Paper Mismatch, Printer Error, Job Failed, Ink Critically Low) notifies the user
once when it appears and does NOT repeat on every poll cycle until it clears.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Callable

from src.i18n import tr, tr_state
from src.models import AlertSeverity, PrinterAlert, PrinterSnapshot

logger = logging.getLogger(__name__)

try:
    import winsound
except ImportError:  # pragma: no cover
    winsound = None  # type: ignore


@dataclass
class AlertEvent:
    title: str
    message: str
    severity: AlertSeverity
    category: str
    is_recovery: bool = False


def play_alert_sound(severity: AlertSeverity) -> None:
    """Play a brief, non-blocking Windows system sound matching alert severity."""
    if winsound is None:
        return

    def _play() -> None:
        try:
            if severity in (AlertSeverity.CRITICAL, AlertSeverity.ERROR):
                winsound.MessageBeep(winsound.MB_ICONHAND)
            elif severity == AlertSeverity.WARNING:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            else:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass

    threading.Thread(target=_play, daemon=True).start()


class AlertManager:
    """Tracks active alert keys across polls to suppress duplicate notifications."""

    def __init__(
        self,
        notifications_enabled: bool = True,
        sound_enabled: bool = True,
        notify_job_events: bool = True,
    ):
        self.notifications_enabled = notifications_enabled
        self.sound_enabled = sound_enabled
        self.notify_job_events = notify_job_events
        self._active_keys: dict[str, PrinterAlert] = {}
        self._was_offline: bool = False
        self._initialized: bool = False

    def configure(
        self,
        notifications_enabled: bool,
        sound_enabled: bool,
        notify_job_events: bool = True,
    ) -> None:
        self.notifications_enabled = notifications_enabled
        self.sound_enabled = sound_enabled
        self.notify_job_events = notify_job_events

    def evaluate(
        self,
        snapshot: PrinterSnapshot,
        dispatch: Callable[[AlertEvent], None],
    ) -> list[AlertEvent]:
        """Compare current snapshot alerts against active state and emit new events only."""
        emitted: list[AlertEvent] = []

        notifiable_now: dict[str, PrinterAlert] = {
            a.key: a for a in snapshot.alerts if a.notifiable
        }

        # Recovery notification if printer came back online after an outage
        if self._initialized and self._was_offline and snapshot.online:
            ev = AlertEvent(
                title=tr("alert_online_title"),
                message=tr("alert_online_msg", ip=snapshot.printer_ip, state=tr_state(snapshot.state)),
                severity=AlertSeverity.INFO,
                category="recovery",
                is_recovery=True,
            )
            emitted.append(ev)
            if self.notifications_enabled:
                dispatch(ev)

        self._was_offline = not snapshot.online

        # Emit notifications ONLY for newly appearing alert keys
        for key, alert in notifiable_now.items():
            if key not in self._active_keys:
                ev = AlertEvent(
                    title=alert.title,
                    message=alert.message,
                    severity=alert.severity,
                    category=alert.category,
                )
                emitted.append(ev)
                if self.notifications_enabled:
                    dispatch(ev)
                if self.sound_enabled:
                    play_alert_sound(alert.severity)
                logger.warning("Alert triggered [%s]: %s - %s", key, alert.title, alert.message)

        # Emit job lifecycle notifications (created, updated, finished, cancelled, failed)
        # Fires unconditionally when enabled — even if the dashboard window is open & focused.
        if self.notify_job_events and snapshot.job_events:
            for jev in snapshot.job_events:
                ev = AlertEvent(
                    title=jev.title,
                    message=jev.message,
                    severity=jev.severity,
                    category=f"job_{jev.event_type}",
                )
                emitted.append(ev)
                if self.notifications_enabled:
                    dispatch(ev)
                if self.sound_enabled:
                    play_alert_sound(jev.severity)
                logger.info("Job event [%s]: %s - %s", jev.event_type, jev.title, jev.message)

        # Remove resolved keys so if the issue recurs later, the user gets notified again
        resolved = set(self._active_keys.keys()) - set(notifiable_now.keys())
        for key in resolved:
            logger.info("Alert resolved [%s]", key)

        self._active_keys = notifiable_now
        self._initialized = True
        return emitted
