"""Background Qt polling worker running MonitorCoordinator off the UI thread."""

from __future__ import annotations

import logging
import threading
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from src.config import AppSettings
from src.models import PrinterSnapshot
from src.monitor.coordinator import MonitorCoordinator
from src.monitor.tls_trust import LocalCertTrustStore

logger = logging.getLogger(__name__)


class MonitorWorker(QObject):
    """Lives in a dedicated QThread and periodically emits PrinterSnapshot updates."""

    snapshot_ready = Signal(object)  # PrinterSnapshot
    poll_started = Signal()
    poll_finished = Signal()

    def __init__(
        self,
        settings: AppSettings,
        trust_store: Optional[LocalCertTrustStore] = None,
    ):
        super().__init__()
        self._settings = settings
        self._trust_store = trust_store or LocalCertTrustStore()
        self._coordinator: Optional[MonitorCoordinator] = None
        self._timer: Optional[QTimer] = None
        self._lock = threading.Lock()
        self._polling = False
        self._logged_initial_sources = False

    @Slot()
    def start_monitoring(self) -> None:
        self._coordinator = MonitorCoordinator(
            settings=self._settings,
            trust_store=self._trust_store,
        )
        self._timer = QTimer(self)
        self._timer.setInterval(self._settings.poll_interval_seconds * 1000)
        self._timer.timeout.connect(self.poll_now)
        self._timer.start()
        # Trigger immediate initial poll
        QTimer.singleShot(50, self.poll_now)

    @Slot()
    def stop_monitoring(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        if self._coordinator is not None:
            self._coordinator.close()
            self._coordinator = None

    @Slot(object)
    def update_settings(self, settings: AppSettings) -> None:
        self._settings = settings
        if self._coordinator is not None:
            self._coordinator.apply_settings(settings)
        if self._timer is not None:
            self._timer.setInterval(settings.poll_interval_seconds * 1000)
        self.poll_now()

    @Slot()
    def poll_now(self) -> None:
        if self._coordinator is None:
            return
        with self._lock:
            if self._polling:
                return
            self._polling = True

        self.poll_started.emit()
        try:
            snapshot: PrinterSnapshot = self._coordinator.poll_once()
            if not self._logged_initial_sources:
                self._logged_initial_sources = True
                src_summary = ", ".join(
                    f"{s.name}={'OK' if s.ok else 'FAIL'}({s.detail})" for s in snapshot.sources
                )
                logger.info("Initial poll sources: %s", src_summary)
            self.snapshot_ready.emit(snapshot)
        except Exception as exc:
            logger.exception("Unhandled error during monitor poll: %s", exc)
        finally:
            with self._lock:
                self._polling = False
            self.poll_finished.emit()
