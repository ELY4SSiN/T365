"""Domain data models for HP DesignJet T630 monitoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class PrinterState(str, Enum):
    OFFLINE = "Offline"
    READY = "Ready"
    PRINTING = "Printing"
    WARNING = "Warning"
    ERROR = "Error"


class AlertSeverity(str, Enum):
    INFO = "Info"
    WARNING = "Warning"
    ERROR = "Error"
    CRITICAL = "Critical"


class JobStatus(str, Enum):
    PRINTED = "Printed"
    PRINTING = "Printing"
    VERIFYING = "Verifying"  # Removed from Windows spooler; awaiting printer hardware confirmation
    WAITING = "Waiting"
    PAUSED = "Paused"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    UNCONFIRMED = "Unconfirmed"  # Left spooler without printer hardware confirmation


@dataclass
class InkCartridge:
    color_code: str  # "C", "M", "Y", "K"
    name: str  # "Cyan", "Magenta", "Yellow", "Black"
    hex_color: str  # "#00BCD4", etc.
    level_percent: Optional[int] = None
    level_source: str = ""  # "SNMP (1%)" or "EWS (10%)"
    part_number: str = ""
    selectibility: str = ""  # e.g., "712" or "712 HIGH FILL"
    capacity_ml: Optional[float] = None
    state: str = "ok"  # "ok", "low", "veryLow", "empty", "missing", "newGenuineHP"
    expiration_date: str = ""
    is_genuine: Optional[bool] = None
    low_threshold: int = 15
    critical_threshold: int = 8

    @property
    def is_critical(self) -> bool:
        if self.state.lower() in ("empty", "missing", "verylow", "failure"):
            return True
        if self.level_percent is not None and self.level_percent <= self.critical_threshold:
            return True
        return False

    @property
    def is_low(self) -> bool:
        if self.is_critical:
            return True
        if self.state.lower() in ("low",):
            return True
        if self.level_percent is not None and self.level_percent <= self.low_threshold:
            return True
        return False


@dataclass
class PrintheadInfo:
    product_number: str = ""
    state: str = "unknown"
    warranty_status: str = ""
    install_date: str = ""


@dataclass
class MediaSource:
    bin_id: str  # "Roll1", "Tray1", "TopFeedTray"
    display_name: str  # "Paper Roll (36-in)", "Multi-Sheet Tray", "Manual Single Sheet"
    is_roll: bool = False
    is_loaded: bool = False
    tray_state: str = "unknown"  # engaged / installed / missing / error
    media_type: str = "Unknown"
    width_mm: Optional[int] = None
    length_mm: Optional[int] = None
    size_name: str = ""
    source: str = "EWS LEDM"

    @property
    def width_inches(self) -> Optional[float]:
        if self.width_mm and self.width_mm > 0:
            return round(self.width_mm / 25.4, 1)
        return None


@dataclass
class PrinterAlert:
    key: str  # Stable deduplication key, e.g., "roll_empty:Roll1"
    alert_id: str  # Raw LEDM/SNMP id, e.g., "trayEmpty", "sizeMismatchInTray"
    category: str  # "offline", "roll_empty", "paper_mismatch", "printer_error", "job_failed", "ink_critical", "tray_empty", "info"
    severity: AlertSeverity
    title: str
    message: str
    input_bin: str = ""
    marker_color: str = ""
    source: str = "EWS LEDM"
    notifiable: bool = True


@dataclass
class JobRecord:
    record_id: str  # Unique key in SQLite ("spool:<id>:<sub_ts>" or "cdm:<seq>")
    filename: str
    status: JobStatus
    submitted_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    pages_printed: int = 0
    total_pages: int = 0
    copies: int = 1
    user_name: str = ""
    media_source: str = ""
    media_type: str = ""
    print_quality: str = ""
    ink_used_ml: Optional[float] = None
    spooler_job_id: Optional[int] = None
    cdm_sequence: Optional[int] = None
    data_source: str = "Windows Spooler"  # "Printer Telemetry (CDM)", "Spooler + Printer Confirmed", "Windows Spooler"
    status_detail: str = ""
    full_path: str = ""
    paper_form: str = ""
    paper_width_mm: Optional[float] = None
    paper_length_mm: Optional[float] = None
    color_mode: str = ""
    resolution: str = ""
    orientation: str = ""
    duration_seconds: Optional[int] = None


@dataclass
class DataSourceHealth:
    name: str
    ok: bool
    latency_ms: Optional[int] = None
    detail: str = ""


@dataclass
class JobNotificationEvent:
    event_type: str  # "created", "updated", "finished", "cancelled", "failed"
    record_id: str
    filename: str
    title: str
    message: str
    severity: AlertSeverity = AlertSeverity.INFO


@dataclass
class ActivePrintJob:
    filename: str
    status: JobStatus
    pages_printed: int = 0
    total_pages: int = 0
    copies: int = 1
    hardware_sheets_done: int = 0
    progress_percent: Optional[int] = None  # None when single/unknown-total page job
    progress_label: str = ""
    started_at: Optional[datetime] = None
    user_name: str = ""
    source: str = ""
    printer_job_state: str = ""
    full_path: str = ""
    folder_path: str = ""
    paper_form: str = ""
    paper_width_mm: Optional[float] = None
    paper_length_mm: Optional[float] = None
    color_mode: str = ""
    resolution: str = ""
    orientation: str = ""
    datatype: str = ""
    size_bytes: int = 0
    spooler_job_id: Optional[int] = None
    queue_position: int = 0
    elapsed_seconds: Optional[int] = None
    eta_seconds: Optional[int] = None


@dataclass
class PrinterSnapshot:
    timestamp: datetime
    online: bool
    state: PrinterState
    state_reason: str = ""
    printer_ip: str = "192.168.1.58"
    model_name: str = "HP DesignJet T630 36-in"
    serial_number: str = ""
    product_number: str = ""
    firmware_version: str = ""
    hostname: str = ""
    windows_printer_name: str = ""
    total_impressions: Optional[int] = None
    printer_uptime_seconds: Optional[int] = None
    inks: list[InkCartridge] = field(default_factory=list)
    printhead: Optional[PrintheadInfo] = None
    media_sources: list[MediaSource] = field(default_factory=list)
    alerts: list[PrinterAlert] = field(default_factory=list)
    active_job: Optional[ActivePrintJob] = None
    active_jobs: list[ActivePrintJob] = field(default_factory=list)
    job_events: list[JobNotificationEvent] = field(default_factory=list)
    jobs_waiting: int = 0
    jobs_completed: int = 0
    jobs_failed_or_cancelled: int = 0
    job_history: list[JobRecord] = field(default_factory=list)
    sources: list[DataSourceHealth] = field(default_factory=list)
    tls_fingerprint: str = ""
    tls_trusted: bool = False
    last_error: str = ""

    @property
    def primary_roll(self) -> Optional[MediaSource]:
        for m in self.media_sources:
            if m.is_roll:
                return m
        return None
