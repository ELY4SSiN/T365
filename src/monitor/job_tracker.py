"""Correlated multi-source print job tracker with SQLite persistence & lifecycle events.

Core reliability guarantees:
- NEVER marks a job as 'Printed' merely because Windows removed it from the spooler.
- Correlates Windows Spooler jobs (filename + Win32 DevMode paper size/copies/DPI)
  with HP DesignJet T630 CDM hardware job telemetry and SNMP impression counters.
- Tracks ALL active/queued jobs (not just one) and tracks per-sheet physical progress
  via SNMP prtMarkerLifeCount deltas.
- Emits structured JobNotificationEvent objects for created, updated, finished,
  cancelled, and failed transitions.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.config import get_db_path
from src.models import (
    ActivePrintJob,
    AlertSeverity,
    JobNotificationEvent,
    JobRecord,
    JobStatus,
)
from src.monitor.ews_client import ActiveDeviceJob, CdmJobEvent
from src.monitor.spooler_client import SpoolerJob

logger = logging.getLogger(__name__)

# How long to wait after the printer becomes idle before finalizing a verifying spooler job
# if CDM telemetry is unavailable or did not emit a matching event.
VERIFY_IDLE_GRACE_SECONDS = 45


def format_duration(seconds: Optional[int]) -> str:
    if seconds is None or seconds < 0:
        return "—"
    hours, rem = divmod(int(seconds), 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {secs:02d}s"
    if mins > 0:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


@dataclass
class _TrackedSpoolJob:
    record_id: str
    spooler_job_id: int
    filename: str
    full_document: str
    folder_path: str
    user_name: str
    submitted_at: datetime
    started_at: Optional[datetime]
    last_seen_in_spooler: datetime
    last_status: JobStatus
    last_detail: str
    pages_printed: int
    total_pages: int
    copies: int
    paper_form: str
    paper_width_mm: Optional[float]
    paper_length_mm: Optional[float]
    orientation: str
    color_mode: str
    resolution: str
    datatype: str
    size_bytes: int
    queue_position: int
    baseline_impressions: Optional[int]
    hardware_sheets_done: int = 0
    left_spooler_at: Optional[datetime] = None
    printer_idle_since: Optional[datetime] = None
    saw_printer_error: bool = False


class JobTracker:
    """Maintains live multi-job queue, per-sheet progress, and persistent job history."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

        self._active_spool: dict[str, _TrackedSpoolJob] = {}
        self._verifying_spool: dict[str, _TrackedSpoolJob] = {}
        self._seen_cdm_sequences: set[int] = self._load_existing_cdm_sequences()
        self._baseline_initialized: bool = False
        self._device_job_started_at: Optional[datetime] = None
        self._last_device_job_token: str = ""
        self._network_job_baseline_impressions: Optional[int] = None

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS job_history (
                record_id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                status TEXT NOT NULL,
                submitted_at TEXT,
                started_at TEXT,
                finished_at TEXT,
                pages_printed INTEGER DEFAULT 0,
                total_pages INTEGER DEFAULT 0,
                copies INTEGER DEFAULT 1,
                user_name TEXT DEFAULT '',
                media_source TEXT DEFAULT '',
                media_type TEXT DEFAULT '',
                print_quality TEXT DEFAULT '',
                ink_used_ml REAL,
                spooler_job_id INTEGER,
                cdm_sequence INTEGER UNIQUE,
                data_source TEXT DEFAULT '',
                status_detail TEXT DEFAULT '',
                full_path TEXT DEFAULT '',
                paper_form TEXT DEFAULT '',
                paper_width_mm REAL,
                paper_length_mm REAL,
                color_mode TEXT DEFAULT '',
                resolution TEXT DEFAULT '',
                orientation TEXT DEFAULT '',
                duration_seconds INTEGER,
                updated_at TEXT NOT NULL
            )
            """
        )
        existing_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(job_history)").fetchall()
        }
        migrations = [
            ("full_path", "TEXT DEFAULT ''"),
            ("paper_form", "TEXT DEFAULT ''"),
            ("paper_width_mm", "REAL"),
            ("paper_length_mm", "REAL"),
            ("color_mode", "TEXT DEFAULT ''"),
            ("resolution", "TEXT DEFAULT ''"),
            ("orientation", "TEXT DEFAULT ''"),
            ("duration_seconds", "INTEGER"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                self._conn.execute(f"ALTER TABLE job_history ADD COLUMN {col_name} {col_def}")

        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_job_history_sort ON job_history (COALESCE(finished_at, submitted_at, updated_at) DESC)"
        )
        self._conn.commit()

    def _load_existing_cdm_sequences(self) -> set[int]:
        rows = self._conn.execute(
            "SELECT cdm_sequence FROM job_history WHERE cdm_sequence IS NOT NULL"
        ).fetchall()
        return {int(r["cdm_sequence"]) for r in rows}

    @staticmethod
    def _dt_to_str(dt: Optional[datetime]) -> Optional[str]:
        return dt.isoformat() if dt else None

    @staticmethod
    def _str_to_dt(raw: Optional[str]) -> Optional[datetime]:
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except Exception:
            return None

    @staticmethod
    def _calc_duration(
        start_dt: Optional[datetime], end_dt: Optional[datetime]
    ) -> Optional[int]:
        if start_dt is None or end_dt is None:
            return None
        secs = int((end_dt - start_dt).total_seconds())
        return secs if secs >= 0 else None

    @staticmethod
    def _target_sheets(total_pages: int, copies: int, pages_printed: int) -> int:
        if total_pages > 0:
            return total_pages
        if copies > 1 and pages_printed <= copies:
            return copies
        return 0

    def _upsert_record(self, rec: JobRecord) -> None:
        now_iso = datetime.now().astimezone().isoformat()
        self._conn.execute(
            """
            INSERT INTO job_history (
                record_id, filename, status, submitted_at, started_at, finished_at,
                pages_printed, total_pages, copies, user_name, media_source, media_type,
                print_quality, ink_used_ml, spooler_job_id, cdm_sequence, data_source,
                status_detail, full_path, paper_form, paper_width_mm, paper_length_mm,
                color_mode, resolution, orientation, duration_seconds, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(record_id) DO UPDATE SET
                filename = excluded.filename,
                status = excluded.status,
                submitted_at = COALESCE(excluded.submitted_at, job_history.submitted_at),
                started_at = COALESCE(excluded.started_at, job_history.started_at),
                finished_at = COALESCE(excluded.finished_at, job_history.finished_at),
                pages_printed = CASE WHEN excluded.pages_printed > 0 THEN excluded.pages_printed ELSE job_history.pages_printed END,
                total_pages = CASE WHEN excluded.total_pages > 0 THEN excluded.total_pages ELSE job_history.total_pages END,
                copies = CASE WHEN excluded.copies > 1 THEN excluded.copies ELSE job_history.copies END,
                user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE job_history.user_name END,
                media_source = CASE WHEN excluded.media_source != '' THEN excluded.media_source ELSE job_history.media_source END,
                media_type = CASE WHEN excluded.media_type != '' THEN excluded.media_type ELSE job_history.media_type END,
                print_quality = CASE WHEN excluded.print_quality != '' THEN excluded.print_quality ELSE job_history.print_quality END,
                ink_used_ml = COALESCE(excluded.ink_used_ml, job_history.ink_used_ml),
                spooler_job_id = COALESCE(excluded.spooler_job_id, job_history.spooler_job_id),
                cdm_sequence = COALESCE(excluded.cdm_sequence, job_history.cdm_sequence),
                data_source = excluded.data_source,
                status_detail = excluded.status_detail,
                full_path = CASE WHEN excluded.full_path != '' THEN excluded.full_path ELSE job_history.full_path END,
                paper_form = CASE WHEN excluded.paper_form != '' THEN excluded.paper_form ELSE job_history.paper_form END,
                paper_width_mm = COALESCE(excluded.paper_width_mm, job_history.paper_width_mm),
                paper_length_mm = COALESCE(excluded.paper_length_mm, job_history.paper_length_mm),
                color_mode = CASE WHEN excluded.color_mode != '' THEN excluded.color_mode ELSE job_history.color_mode END,
                resolution = CASE WHEN excluded.resolution != '' THEN excluded.resolution ELSE job_history.resolution END,
                orientation = CASE WHEN excluded.orientation != '' THEN excluded.orientation ELSE job_history.orientation END,
                duration_seconds = COALESCE(excluded.duration_seconds, job_history.duration_seconds),
                updated_at = excluded.updated_at
            """,
            (
                rec.record_id,
                rec.filename,
                rec.status.value,
                self._dt_to_str(rec.submitted_at),
                self._dt_to_str(rec.started_at),
                self._dt_to_str(rec.finished_at),
                rec.pages_printed,
                rec.total_pages,
                rec.copies,
                rec.user_name,
                rec.media_source,
                rec.media_type,
                rec.print_quality,
                rec.ink_used_ml,
                rec.spooler_job_id,
                rec.cdm_sequence,
                rec.data_source,
                rec.status_detail,
                rec.full_path,
                rec.paper_form,
                rec.paper_width_mm,
                rec.paper_length_mm,
                rec.color_mode,
                rec.resolution,
                rec.orientation,
                rec.duration_seconds,
                now_iso,
            ),
        )
        self._conn.commit()

    def _map_cdm_state(self, raw_state: str) -> JobStatus:
        s = (raw_state or "").lower()
        if s in ("completed", "complete", "succeeded", "printed"):
            return JobStatus.PRINTED
        if s in ("cancelled", "canceled", "abortedbyuser"):
            return JobStatus.CANCELLED
        if s in ("failed", "aborted", "error", "processingerror"):
            return JobStatus.FAILED
        return JobStatus.UNCONFIRMED

    def _find_matching_tracked_job(
        self, ev: CdmJobEvent, now: datetime
    ) -> Optional[_TrackedSpoolJob]:
        """Match a newly-arrived finished CDM event (1-to-1) to a tracked spooler job.

        Immune to printer RTC clock skew (e.g. HP T630 clock ahead/behind PC clock) by
        matching against jobs currently awaiting hardware confirmation in _verifying_spool
        using FIFO order + username + observation window rather than comparing raw clocks.
        """
        candidates = sorted(
            self._verifying_spool.values(),
            key=lambda c: c.left_spooler_at or c.submitted_at,
        )
        if not candidates:
            return None

        for cand in candidates:
            if ev.user_name and cand.user_name and ev.user_name.lower() != cand.user_name.lower():
                continue
            ref_time = cand.left_spooler_at or cand.submitted_at
            if ref_time is not None and (now - ref_time).total_seconds() <= 10800:
                return cand
        return None

    def update(
        self,
        now: datetime,
        spooler_jobs: list[SpoolerJob],
        device_active_jobs: list[ActiveDeviceJob],
        cdm_events: list[CdmJobEvent],
        printer_online: bool,
        printer_is_printing: bool,
        printer_has_error: bool,
        total_impressions: Optional[int],
    ) -> tuple[
        Optional[ActivePrintJob],
        list[ActivePrintJob],
        list[JobRecord],
        int,
        int,
        int,
        list[JobRecord],
        list[JobNotificationEvent],
    ]:
        newly_failed: list[JobRecord] = []
        job_events: list[JobNotificationEvent] = []
        can_notify = self._baseline_initialized

        # Filter /Jobs/JobList to only genuinely active printer-side states
        terminal_device_states = {"completed", "canceled", "cancelled", "aborted"}
        live_device_jobs = [
            dj for dj in device_active_jobs if (dj.state or "").lower() not in terminal_device_states
        ]

        # Track printer-side active job token (detects network jobs from other PCs)
        if live_device_jobs:
            token = f"{live_device_jobs[0].job_url}:{live_device_jobs[0].state_update}"
            if token != self._last_device_job_token:
                self._last_device_job_token = token
                self._device_job_started_at = now
                self._network_job_baseline_impressions = total_impressions
                if can_notify and not spooler_jobs and not self._verifying_spool:
                    job_events.append(
                        JobNotificationEvent(
                            event_type="created",
                            record_id=f"device:{token}",
                            filename="Network Print Job",
                            title="Network Print Job Started",
                            message="Plotter started processing a network print job from another device.",
                            severity=AlertSeverity.INFO,
                        )
                    )
        else:
            self._last_device_job_token = ""
            self._device_job_started_at = None
            self._network_job_baseline_impressions = None

        # 1. Process current Windows Spooler jobs (all queued & printing jobs)
        seen_spool_ids: set[str] = set()
        for sj in spooler_jobs:
            sub_ts = int(sj.submitted_at.timestamp()) if sj.submitted_at else 0
            rec_id = f"spool:{sj.job_id}:{sub_ts}"
            seen_spool_ids.add(rec_id)

            prev = self._active_spool.get(rec_id)
            if prev is None:
                prev = _TrackedSpoolJob(
                    record_id=rec_id,
                    spooler_job_id=sj.job_id,
                    filename=sj.display_filename,
                    full_document=sj.document,
                    folder_path=sj.folder_path,
                    user_name=sj.user_name,
                    submitted_at=sj.submitted_at or now,
                    started_at=now if sj.mapped_status == JobStatus.PRINTING else None,
                    last_seen_in_spooler=now,
                    last_status=sj.mapped_status,
                    last_detail=sj.status_text,
                    pages_printed=sj.pages_printed,
                    total_pages=sj.total_pages,
                    copies=sj.copies,
                    paper_form=sj.paper_form,
                    paper_width_mm=sj.paper_width_mm,
                    paper_length_mm=sj.paper_length_mm,
                    orientation=sj.orientation,
                    color_mode=sj.color_mode,
                    resolution=sj.resolution,
                    datatype=sj.datatype,
                    size_bytes=sj.size_bytes,
                    queue_position=sj.position,
                    baseline_impressions=total_impressions,
                )
                self._active_spool[rec_id] = prev

                # Emit Job Created notification (on subsequent polls, or if submitted within last 15s)
                is_brand_new = sj.submitted_at is not None and abs((now - sj.submitted_at).total_seconds()) <= 15
                if can_notify or is_brand_new:
                    meta = []
                    target = self._target_sheets(sj.total_pages, sj.copies, sj.pages_printed)
                    if target > 1:
                        meta.append(f"{target} sheets/copies")
                    if sj.paper_form:
                        meta.append(sj.paper_form)
                    if sj.color_mode:
                        meta.append(sj.color_mode)
                    if sj.resolution:
                        meta.append(sj.resolution)
                    meta_str = f" ({' · '.join(meta)})" if meta else ""
                    job_events.append(
                        JobNotificationEvent(
                            event_type="created",
                            record_id=rec_id,
                            filename=sj.display_filename,
                            title="Print Job Created",
                            message=f"{sj.display_filename}{meta_str} — {sj.mapped_status.value}",
                            severity=AlertSeverity.INFO,
                        )
                    )
            else:
                old_status = prev.last_status
                old_pages = prev.pages_printed
                old_hw = prev.hardware_sheets_done

                prev.last_seen_in_spooler = now
                prev.last_status = sj.mapped_status
                prev.last_detail = sj.status_text
                prev.pages_printed = max(prev.pages_printed, sj.pages_printed)
                prev.total_pages = max(prev.total_pages, sj.total_pages)
                prev.copies = max(prev.copies, sj.copies)
                prev.queue_position = sj.position
                prev.size_bytes = max(prev.size_bytes, sj.size_bytes)
                if sj.paper_form and not prev.paper_form:
                    prev.paper_form = sj.paper_form
                if sj.paper_width_mm and not prev.paper_width_mm:
                    prev.paper_width_mm = sj.paper_width_mm
                if sj.paper_length_mm and not prev.paper_length_mm:
                    prev.paper_length_mm = sj.paper_length_mm

                if sj.mapped_status == JobStatus.PRINTING:
                    if prev.started_at is None:
                        prev.started_at = now
                    if prev.baseline_impressions is None and total_impressions is not None:
                        prev.baseline_impressions = total_impressions
                    if prev.baseline_impressions is not None and total_impressions is not None:
                        delta = max(0, total_impressions - prev.baseline_impressions)
                        target = self._target_sheets(prev.total_pages, prev.copies, prev.pages_printed)
                        if target > 0:
                            delta = min(delta, target)
                        prev.hardware_sheets_done = max(prev.hardware_sheets_done, delta)

                # Emit Job Updated / Cancelled / Failed notifications on meaningful transitions
                if can_notify:
                    if sj.mapped_status != old_status:
                        if sj.mapped_status == JobStatus.CANCELLED:
                            job_events.append(
                                JobNotificationEvent(
                                    event_type="cancelled",
                                    record_id=rec_id,
                                    filename=prev.filename,
                                    title="Print Job Cancelled",
                                    message=f"{prev.filename} is being cancelled in Windows queue.",
                                    severity=AlertSeverity.WARNING,
                                )
                            )
                        elif sj.mapped_status == JobStatus.FAILED:
                            job_events.append(
                                JobNotificationEvent(
                                    event_type="failed",
                                    record_id=rec_id,
                                    filename=prev.filename,
                                    title="Print Job Failed",
                                    message=f"{prev.filename}: {sj.status_text}",
                                    severity=AlertSeverity.ERROR,
                                )
                            )
                        else:
                            job_events.append(
                                JobNotificationEvent(
                                    event_type="updated",
                                    record_id=rec_id,
                                    filename=prev.filename,
                                    title=f"Print Job Updated — {sj.mapped_status.value}",
                                    message=f"{prev.filename}: {old_status.value} → {sj.mapped_status.value}",
                                    severity=AlertSeverity.WARNING if sj.mapped_status == JobStatus.PAUSED else AlertSeverity.INFO,
                                )
                            )
                    elif prev.hardware_sheets_done > old_hw:
                        target = self._target_sheets(prev.total_pages, prev.copies, prev.pages_printed)
                        if target > 0:
                            pct = int(round((prev.hardware_sheets_done / target) * 100))
                            msg = f"{prev.filename}: Sheet {prev.hardware_sheets_done} of {target} physically printed ({pct}%)"
                        else:
                            msg = f"{prev.filename}: {prev.hardware_sheets_done} sheet(s) physically printed"
                        job_events.append(
                            JobNotificationEvent(
                                event_type="updated",
                                record_id=rec_id,
                                filename=prev.filename,
                                title="Print Progress Updated",
                                message=msg,
                                severity=AlertSeverity.INFO,
                            )
                        )
                    elif prev.pages_printed > old_pages and prev.hardware_sheets_done == 0:
                        target = self._target_sheets(prev.total_pages, prev.copies, prev.pages_printed)
                        if target > 1:
                            msg = f"{prev.filename}: Spooler sent sheet {prev.pages_printed} of {target} to plotter"
                        else:
                            msg = f"{prev.filename}: Spooler sent {prev.pages_printed} sheet(s) to plotter"
                        job_events.append(
                            JobNotificationEvent(
                                event_type="updated",
                                record_id=rec_id,
                                filename=prev.filename,
                                title="Print Job Updated",
                                message=msg,
                                severity=AlertSeverity.INFO,
                            )
                        )

            if printer_has_error:
                prev.saw_printer_error = True

            if sj.mapped_status == JobStatus.FAILED:
                rec = JobRecord(
                    record_id=rec_id,
                    filename=prev.filename,
                    status=JobStatus.FAILED,
                    submitted_at=prev.submitted_at,
                    started_at=prev.started_at,
                    finished_at=None,
                    pages_printed=prev.pages_printed,
                    total_pages=prev.total_pages,
                    copies=prev.copies,
                    user_name=prev.user_name,
                    spooler_job_id=prev.spooler_job_id,
                    data_source="Windows Spooler",
                    status_detail=prev.last_detail,
                    full_path=prev.full_document,
                    paper_form=prev.paper_form,
                    paper_width_mm=prev.paper_width_mm,
                    paper_length_mm=prev.paper_length_mm,
                    color_mode=prev.color_mode,
                    resolution=prev.resolution,
                    orientation=prev.orientation,
                )
                self._upsert_record(rec)

        # Update hardware sheet count for any job currently in _verifying_spool while printing
        if total_impressions is not None and len(self._verifying_spool) == 1 and not self._active_spool:
            ver_job = next(iter(self._verifying_spool.values()))
            if ver_job.baseline_impressions is not None:
                old_hw = ver_job.hardware_sheets_done
                delta = max(0, total_impressions - ver_job.baseline_impressions)
                target = self._target_sheets(ver_job.total_pages, ver_job.copies, ver_job.pages_printed)
                if target > 0:
                    delta = min(delta, target)
                ver_job.hardware_sheets_done = max(ver_job.hardware_sheets_done, delta)
                if can_notify and ver_job.hardware_sheets_done > old_hw:
                    if target > 0:
                        pct = int(round((ver_job.hardware_sheets_done / target) * 100))
                        msg = f"{ver_job.filename}: Sheet {ver_job.hardware_sheets_done} of {target} physically printed ({pct}%)"
                    else:
                        msg = f"{ver_job.filename}: {ver_job.hardware_sheets_done} sheet(s) physically printed"
                    job_events.append(
                        JobNotificationEvent(
                            event_type="updated",
                            record_id=ver_job.record_id,
                            filename=ver_job.filename,
                            title="Print Progress Updated",
                            message=msg,
                            severity=AlertSeverity.INFO,
                        )
                    )

        # 2. Detect jobs that disappeared from the Windows spooler
        disappeared_ids = [rid for rid in list(self._active_spool.keys()) if rid not in seen_spool_ids]
        for rid in disappeared_ids:
            tracked = self._active_spool.pop(rid)
            tracked.left_spooler_at = now
            if tracked.last_status == JobStatus.CANCELLED:
                rec = JobRecord(
                    record_id=tracked.record_id,
                    filename=tracked.filename,
                    status=JobStatus.CANCELLED,
                    submitted_at=tracked.submitted_at,
                    started_at=tracked.started_at,
                    finished_at=now,
                    pages_printed=tracked.pages_printed,
                    total_pages=tracked.total_pages,
                    copies=tracked.copies,
                    user_name=tracked.user_name,
                    spooler_job_id=tracked.spooler_job_id,
                    data_source="Windows Spooler",
                    status_detail="Cancelled in Windows print queue",
                    full_path=tracked.full_document,
                    paper_form=tracked.paper_form,
                    paper_width_mm=tracked.paper_width_mm,
                    paper_length_mm=tracked.paper_length_mm,
                    color_mode=tracked.color_mode,
                    resolution=tracked.resolution,
                    orientation=tracked.orientation,
                    duration_seconds=self._calc_duration(tracked.submitted_at, now),
                )
                self._upsert_record(rec)
            else:
                # NEVER mark as Printed solely because spooler removed it!
                tracked.last_status = JobStatus.VERIFYING
                self._verifying_spool[rid] = tracked
                rec = JobRecord(
                    record_id=tracked.record_id,
                    filename=tracked.filename,
                    status=JobStatus.VERIFYING,
                    submitted_at=tracked.submitted_at,
                    started_at=tracked.started_at,
                    finished_at=None,
                    pages_printed=tracked.pages_printed,
                    total_pages=tracked.total_pages,
                    copies=tracked.copies,
                    user_name=tracked.user_name,
                    spooler_job_id=tracked.spooler_job_id,
                    data_source="Spooler -> Awaiting Printer",
                    status_detail="Sent to printer; waiting for hardware completion confirmation",
                    full_path=tracked.full_document,
                    paper_form=tracked.paper_form,
                    paper_width_mm=tracked.paper_width_mm,
                    paper_length_mm=tracked.paper_length_mm,
                    color_mode=tracked.color_mode,
                    resolution=tracked.resolution,
                    orientation=tracked.orientation,
                )
                self._upsert_record(rec)
                if can_notify:
                    job_events.append(
                        JobNotificationEvent(
                            event_type="updated",
                            record_id=tracked.record_id,
                            filename=tracked.filename,
                            title="Print Job Sent to Plotter",
                            message=f"{tracked.filename} finished spooling — awaiting plotter hardware confirmation.",
                            severity=AlertSeverity.INFO,
                        )
                    )

        # 3. Process authoritative HP CDM hardware jobStatus events
        for ev in cdm_events:
            if ev.sequence_number in self._seen_cdm_sequences:
                continue

            mapped_status = self._map_cdm_state(ev.job_state)
            # Only correlate against local verifying jobs after initial baseline load
            matched = self._find_matching_tracked_job(ev, now) if can_notify else None

            media_src = "Roll (36-in)" if ev.media_input_id.lower() == "roll" else (ev.media_input_id or "")
            ev_dur = self._calc_duration(ev.processing_at or ev.created_at, ev.completed_at)
            if matched is not None:
                self._verifying_spool.pop(matched.record_id, None)
                dur = ev_dur or self._calc_duration(matched.submitted_at, now)
                rec = JobRecord(
                    record_id=matched.record_id,
                    filename=matched.filename,
                    status=mapped_status,
                    submitted_at=matched.submitted_at or ev.created_at,
                    started_at=matched.started_at or ev.processing_at,
                    finished_at=now,
                    pages_printed=ev.sheet_count or matched.pages_printed,
                    total_pages=ev.sheet_count or matched.total_pages,
                    copies=matched.copies,
                    user_name=matched.user_name or ev.user_name,
                    media_source=media_src,
                    media_type=ev.media_type,
                    print_quality=ev.print_quality,
                    ink_used_ml=ev.ink_used_ml,
                    spooler_job_id=matched.spooler_job_id,
                    cdm_sequence=ev.sequence_number,
                    data_source="Spooler + Printer Confirmed",
                    status_detail=f"Hardware confirmed: {ev.job_state}",
                    full_path=matched.full_document,
                    paper_form=matched.paper_form,
                    paper_width_mm=matched.paper_width_mm,
                    paper_length_mm=matched.paper_length_mm,
                    color_mode=matched.color_mode,
                    resolution=matched.resolution,
                    orientation=matched.orientation,
                    duration_seconds=dur,
                )
            else:
                media_desc = f"{media_src}" if media_src else "Plotter"
                if ev.media_type:
                    media_desc = f"{media_desc} · {ev.media_type}"
                label = f"Plotter Job #{ev.sequence_number} ({media_desc})"
                rec = JobRecord(
                    record_id=f"cdm:{ev.sequence_number}",
                    filename=label,
                    status=mapped_status,
                    submitted_at=ev.created_at,
                    started_at=ev.processing_at,
                    finished_at=ev.completed_at,
                    pages_printed=ev.sheet_count,
                    total_pages=ev.sheet_count,
                    user_name=ev.user_name,
                    media_source=media_src,
                    media_type=ev.media_type,
                    print_quality=ev.print_quality,
                    ink_used_ml=ev.ink_used_ml,
                    cdm_sequence=ev.sequence_number,
                    data_source="Printer Telemetry (CDM)",
                    status_detail=f"Hardware telemetry ({ev.job_state}); filename not exposed by printer",
                    duration_seconds=ev_dur,
                )

            self._upsert_record(rec)
            self._seen_cdm_sequences.add(ev.sequence_number)

            # Emit real-time completion / cancellation / failure notification (only after startup baseline)
            if can_notify:
                self._append_terminal_job_event(job_events, rec)
                if mapped_status == JobStatus.FAILED:
                    newly_failed.append(rec)

        # 4. Finalize any verifying jobs that waited past the idle grace period without CDM confirmation
        for rid, tracked in list(self._verifying_spool.items()):
            if printer_has_error:
                tracked.saw_printer_error = True

            if printer_is_printing or live_device_jobs:
                tracked.printer_idle_since = None
                continue

            if tracked.printer_idle_since is None:
                tracked.printer_idle_since = now
                continue

            idle_elapsed = (now - tracked.printer_idle_since).total_seconds()
            if idle_elapsed < VERIFY_IDLE_GRACE_SECONDS:
                continue

            self._verifying_spool.pop(rid, None)
            impressions_grew = (
                total_impressions is not None
                and tracked.baseline_impressions is not None
                and total_impressions > tracked.baseline_impressions
            )

            if impressions_grew and not tracked.saw_printer_error and printer_online:
                final_status = JobStatus.PRINTED
                src = "Spooler + Hardware Counter"
                detail = f"Printer impression counter increased (+{total_impressions - tracked.baseline_impressions})"
            elif tracked.saw_printer_error or not printer_online:
                final_status = JobStatus.FAILED
                src = "Spooler + Device Error"
                detail = "Printer went offline or reported an error before hardware confirmation"
            else:
                final_status = JobStatus.UNCONFIRMED
                src = "Windows Spooler Only"
                detail = "Cleared from Windows spooler; no hardware completion event received"

            rec = JobRecord(
                record_id=tracked.record_id,
                filename=tracked.filename,
                status=final_status,
                submitted_at=tracked.submitted_at,
                started_at=tracked.started_at,
                finished_at=now,
                pages_printed=tracked.hardware_sheets_done or tracked.pages_printed,
                total_pages=tracked.total_pages,
                copies=tracked.copies,
                user_name=tracked.user_name,
                spooler_job_id=tracked.spooler_job_id,
                data_source=src,
                status_detail=detail,
                full_path=tracked.full_document,
                paper_form=tracked.paper_form,
                paper_width_mm=tracked.paper_width_mm,
                paper_length_mm=tracked.paper_length_mm,
                color_mode=tracked.color_mode,
                resolution=tracked.resolution,
                orientation=tracked.orientation,
                duration_seconds=self._calc_duration(tracked.submitted_at, now),
            )
            self._upsert_record(rec)
            if can_notify:
                self._append_terminal_job_event(job_events, rec)
            if final_status == JobStatus.FAILED:
                newly_failed.append(rec)

        # 5. Build FULL active/queued jobs list (shows ALL jobs, not just one!)
        active_jobs = self._build_active_jobs_list(
            now=now,
            spooler_jobs=spooler_jobs,
            device_active_jobs=live_device_jobs,
            printer_is_printing=printer_is_printing,
            total_impressions=total_impressions,
        )
        primary_active = active_jobs[0] if active_jobs else None

        # 6. Merge live queue + verifying + persisted history for dashboard table
        history_records = self._load_combined_history(spooler_jobs)

        waiting_count = sum(
            1 for sj in spooler_jobs if sj.mapped_status in (JobStatus.WAITING, JobStatus.PAUSED)
        )
        completed_count = self._count_by_status(JobStatus.PRINTED)
        failed_cancelled_count = (
            self._count_by_status(JobStatus.FAILED) + self._count_by_status(JobStatus.CANCELLED)
        )

        self._baseline_initialized = True

        return (
            primary_active,
            active_jobs,
            history_records,
            waiting_count,
            completed_count,
            failed_cancelled_count,
            newly_failed,
            job_events,
        )

    @staticmethod
    def _append_terminal_job_event(
        events: list[JobNotificationEvent], rec: JobRecord
    ) -> None:
        details = []
        if rec.pages_printed > 0:
            details.append(f"{rec.pages_printed} sheet{'s' if rec.pages_printed != 1 else ''}")
        if rec.ink_used_ml is not None:
            details.append(f"{rec.ink_used_ml:.2f} mL ink")
        if rec.duration_seconds is not None:
            details.append(format_duration(rec.duration_seconds))
        extra = f" ({' · '.join(details)})" if details else ""

        if rec.status == JobStatus.PRINTED:
            events.append(
                JobNotificationEvent(
                    event_type="finished",
                    record_id=rec.record_id,
                    filename=rec.filename,
                    title="Print Job Finished",
                    message=f"{rec.filename} printed successfully{extra}.",
                    severity=AlertSeverity.INFO,
                )
            )
        elif rec.status == JobStatus.CANCELLED:
            events.append(
                JobNotificationEvent(
                    event_type="cancelled",
                    record_id=rec.record_id,
                    filename=rec.filename,
                    title="Print Job Cancelled",
                    message=f"{rec.filename} was cancelled{extra}.",
                    severity=AlertSeverity.WARNING,
                )
            )
        elif rec.status == JobStatus.FAILED:
            events.append(
                JobNotificationEvent(
                    event_type="failed",
                    record_id=rec.record_id,
                    filename=rec.filename,
                    title="Print Job Failed",
                    message=f"{rec.filename} failed — {rec.status_detail or 'Hardware error'}.",
                    severity=AlertSeverity.ERROR,
                )
            )

    @staticmethod
    def _compute_progress_and_eta(
        pages_printed: int,
        total_pages: int,
        copies: int,
        hardware_sheets_done: int,
        elapsed_seconds: Optional[int],
    ) -> tuple[Optional[int], str, Optional[int]]:
        """Compute accurate progress % and ETA preferring hardware sheets when available."""
        target_total = 0
        unit_label = "pages"
        if total_pages > 0:
            target_total = total_pages
            unit_label = "pages"
        elif copies > 1 and pages_printed <= copies:
            target_total = copies
            unit_label = "copies"

        if target_total > 0:
            # Prefer physical hardware sheets completed if we have live SNMP delta
            if hardware_sheets_done > 0:
                pct = max(0, min(100, int(round((hardware_sheets_done / target_total) * 100))))
                label = (
                    f"Physical sheet {hardware_sheets_done} of {target_total} printed ({pct}%) "
                    f"· Spooler sent {pages_printed}/{target_total}"
                )
                eta: Optional[int] = None
                if elapsed_seconds and elapsed_seconds > 10 and 0 < hardware_sheets_done < target_total:
                    sec_per_sheet = elapsed_seconds / float(hardware_sheets_done)
                    eta = int(round(sec_per_sheet * (target_total - hardware_sheets_done)))
                return pct, label, eta

            pct = max(0, min(100, int(round((pages_printed / target_total) * 100))))
            label = f"Spooler sheet {pages_printed} of {target_total} {unit_label} ({pct}%)"
            eta = None
            if elapsed_seconds and elapsed_seconds > 10 and 0 < pages_printed < target_total:
                sec_per_sheet = elapsed_seconds / float(pages_printed)
                eta = int(round(sec_per_sheet * (target_total - pages_printed)))
            return pct, label, eta

        if hardware_sheets_done > 0:
            return None, f"{hardware_sheets_done} physical sheet(s) printed so far", None
        if pages_printed > 0:
            return None, f"Printing sheet {pages_printed} (total sheets not declared by driver)", None
        return None, "Active plotting on printer hardware", None

    def _build_active_jobs_list(
        self,
        now: datetime,
        spooler_jobs: list[SpoolerJob],
        device_active_jobs: list[ActiveDeviceJob],
        printer_is_printing: bool,
        total_impressions: Optional[int],
    ) -> list[ActivePrintJob]:
        dev_state = device_active_jobs[0].state if device_active_jobs else ""
        active_list: list[ActivePrintJob] = []

        # 1. All current Windows Spooler jobs (printing first, then queued/paused in queue order)
        ordered_spool = sorted(
            spooler_jobs,
            key=lambda j: (0 if j.mapped_status == JobStatus.PRINTING else 1, j.position, j.job_id),
        )
        for sj in ordered_spool:
            sub_ts = int(sj.submitted_at.timestamp()) if sj.submitted_at else 0
            rec_id = f"spool:{sj.job_id}:{sub_ts}"
            tracked = self._active_spool.get(rec_id)
            hw_done = tracked.hardware_sheets_done if tracked else 0
            elapsed = self._calc_duration(sj.submitted_at, now)

            if sj.mapped_status == JobStatus.PRINTING:
                pct, label, eta = self._compute_progress_and_eta(
                    sj.pages_printed, sj.total_pages, sj.copies, hw_done, elapsed
                )
                src = (
                    "Spooler + Printer Confirmed"
                    if (device_active_jobs or printer_is_printing)
                    else "Windows Spooler"
                )
                p_state = dev_state or ("Processing" if printer_is_printing else "")
            else:
                target = self._target_sheets(sj.total_pages, sj.copies, sj.pages_printed)
                pct = 0 if target > 0 else None
                label = f"{sj.status_text} (Queue position #{sj.position})" if sj.position else sj.status_text
                eta = None
                src = "Windows Spooler"
                p_state = ""

            active_list.append(
                ActivePrintJob(
                    filename=sj.display_filename,
                    status=sj.mapped_status,
                    pages_printed=sj.pages_printed,
                    total_pages=sj.total_pages if sj.total_pages > 0 else (sj.copies if sj.copies > 1 else 0),
                    copies=sj.copies,
                    hardware_sheets_done=hw_done,
                    progress_percent=pct,
                    progress_label=label,
                    started_at=sj.submitted_at,
                    user_name=sj.user_name,
                    source=src,
                    printer_job_state=p_state,
                    full_path=sj.document,
                    folder_path=sj.folder_path,
                    paper_form=sj.paper_form,
                    paper_width_mm=sj.paper_width_mm,
                    paper_length_mm=sj.paper_length_mm,
                    color_mode=sj.color_mode,
                    resolution=sj.resolution,
                    orientation=sj.orientation,
                    datatype=sj.datatype,
                    size_bytes=sj.size_bytes,
                    spooler_job_id=sj.job_id,
                    queue_position=sj.position,
                    elapsed_seconds=elapsed,
                    eta_seconds=eta,
                )
            )

        # 2. Any verifying jobs still plotting on printer hardware (already left Windows spooler)
        if self._verifying_spool:
            for ver in sorted(
                self._verifying_spool.values(),
                key=lambda v: v.left_spooler_at or v.submitted_at,
            ):
                elapsed = self._calc_duration(ver.started_at or ver.submitted_at, now)
                pct, label, eta = self._compute_progress_and_eta(
                    ver.pages_printed,
                    ver.total_pages,
                    ver.copies,
                    ver.hardware_sheets_done,
                    elapsed,
                )
                active_list.append(
                    ActivePrintJob(
                        filename=ver.filename,
                        status=JobStatus.PRINTING if (device_active_jobs or printer_is_printing) else JobStatus.VERIFYING,
                        pages_printed=ver.pages_printed,
                        total_pages=ver.total_pages if ver.total_pages > 0 else (ver.copies if ver.copies > 1 else 0),
                        copies=ver.copies,
                        hardware_sheets_done=ver.hardware_sheets_done,
                        progress_percent=pct,
                        progress_label=f"{label} — verifying hardware completion",
                        started_at=ver.started_at or ver.submitted_at,
                        user_name=ver.user_name,
                        source="Spooler + EWS /Jobs/JobList",
                        printer_job_state=dev_state or ("Processing" if printer_is_printing else "Verifying"),
                        full_path=ver.full_document,
                        folder_path=ver.folder_path,
                        paper_form=ver.paper_form,
                        paper_width_mm=ver.paper_width_mm,
                        paper_length_mm=ver.paper_length_mm,
                        color_mode=ver.color_mode,
                        resolution=ver.resolution,
                        orientation=ver.orientation,
                        datatype=ver.datatype,
                        size_bytes=ver.size_bytes,
                        spooler_job_id=ver.spooler_job_id,
                        queue_position=0,
                        elapsed_seconds=elapsed,
                        eta_seconds=eta,
                    )
                )

        # 3. Network job from another workstation visible on printer /Jobs/JobList
        if not active_list and (device_active_jobs or printer_is_printing):
            started = self._device_job_started_at or now
            elapsed = self._calc_duration(started, now)
            hw_done = 0
            if self._network_job_baseline_impressions is not None and total_impressions is not None:
                hw_done = max(0, total_impressions - self._network_job_baseline_impressions)
            active_list.append(
                ActivePrintJob(
                    filename="Active Network Print Job (filename not exposed by printer)",
                    status=JobStatus.PRINTING,
                    pages_printed=hw_done,
                    total_pages=0,
                    hardware_sheets_done=hw_done,
                    progress_percent=None,
                    progress_label=f"Hardware state: {dev_state or 'Processing'} ({format_duration(elapsed)})",
                    started_at=started,
                    user_name="",
                    source="Printer EWS (/Jobs/JobList)",
                    printer_job_state=dev_state or "Processing",
                    elapsed_seconds=elapsed,
                )
            )

        return active_list

    def _count_by_status(self, status: JobStatus) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM job_history WHERE status = ?",
            (status.value,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def _load_combined_history(self, spooler_jobs: list[SpoolerJob], limit: int = 150) -> list[JobRecord]:
        live_records: list[JobRecord] = []
        live_ids: set[str] = set()
        now = datetime.now().astimezone()

        for sj in spooler_jobs:
            sub_ts = int(sj.submitted_at.timestamp()) if sj.submitted_at else 0
            rec_id = f"spool:{sj.job_id}:{sub_ts}"
            live_ids.add(rec_id)
            tracked = self._active_spool.get(rec_id)
            hw_done = tracked.hardware_sheets_done if tracked else 0
            live_records.append(
                JobRecord(
                    record_id=rec_id,
                    filename=sj.display_filename,
                    status=sj.mapped_status,
                    submitted_at=sj.submitted_at,
                    pages_printed=hw_done if hw_done > 0 else sj.pages_printed,
                    total_pages=sj.total_pages if sj.total_pages > 0 else (sj.copies if sj.copies > 1 else 0),
                    copies=sj.copies,
                    user_name=sj.user_name,
                    spooler_job_id=sj.job_id,
                    data_source="Windows Spooler (Live)",
                    status_detail=sj.status_text,
                    full_path=sj.document,
                    paper_form=sj.paper_form,
                    paper_width_mm=sj.paper_width_mm,
                    paper_length_mm=sj.paper_length_mm,
                    color_mode=sj.color_mode,
                    resolution=sj.resolution,
                    orientation=sj.orientation,
                    duration_seconds=self._calc_duration(sj.submitted_at, now),
                )
            )

        rows = self._conn.execute(
            """
            SELECT * FROM job_history
            ORDER BY COALESCE(finished_at, submitted_at, updated_at) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        persisted: list[JobRecord] = []
        for r in rows:
            if r["record_id"] in live_ids:
                continue
            try:
                st = JobStatus(r["status"])
            except ValueError:
                st = JobStatus.UNCONFIRMED
            sub_dt = self._str_to_dt(r["submitted_at"])
            start_dt = self._str_to_dt(r["started_at"])
            fin_dt = self._str_to_dt(r["finished_at"])
            dur = r["duration_seconds"]
            if dur is None:
                dur = self._calc_duration(start_dt or sub_dt, fin_dt)
            persisted.append(
                JobRecord(
                    record_id=r["record_id"],
                    filename=r["filename"],
                    status=st,
                    submitted_at=sub_dt,
                    started_at=start_dt,
                    finished_at=fin_dt,
                    pages_printed=int(r["pages_printed"] or 0),
                    total_pages=int(r["total_pages"] or 0),
                    copies=int(r["copies"] or 1),
                    user_name=r["user_name"] or "",
                    media_source=r["media_source"] or "",
                    media_type=r["media_type"] or "",
                    print_quality=r["print_quality"] or "",
                    ink_used_ml=r["ink_used_ml"],
                    spooler_job_id=r["spooler_job_id"],
                    cdm_sequence=r["cdm_sequence"],
                    data_source=r["data_source"] or "",
                    status_detail=r["status_detail"] or "",
                    full_path=r["full_path"] or "",
                    paper_form=r["paper_form"] or "",
                    paper_width_mm=r["paper_width_mm"],
                    paper_length_mm=r["paper_length_mm"],
                    color_mode=r["color_mode"] or "",
                    resolution=r["resolution"] or "",
                    orientation=r["orientation"] or "",
                    duration_seconds=dur,
                )
            )

        return live_records + persisted
