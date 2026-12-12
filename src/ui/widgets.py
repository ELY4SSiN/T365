"""Reusable modern dashboard widgets for HP DesignJet T630 Monitor."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.models import (
    ActivePrintJob,
    AlertSeverity,
    DataSourceHealth,
    InkCartridge,
    JobStatus,
    MediaSource,
    PrinterAlert,
    PrintheadInfo,
)
from src.monitor.job_tracker import format_duration
from src.ui.theme import ThemePalette


class StatusPill(QLabel):
    """Compact rounded status badge with semantic background & text colors."""

    def __init__(self, text: str = "Unknown", parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_badge(self, text: str, fg: str, bg: str, border: Optional[str] = None) -> None:
        self.setText(text)
        b = border or fg
        self.setStyleSheet(
            f"""
            QLabel {{
                color: {fg};
                background-color: {bg};
                border: 1px solid {b};
                border-radius: 11px;
                padding: 3px 10px;
                font-size: 11px;
                font-weight: 700;
            }}
            """
        )


class KpiCard(QFrame):
    """Top summary metric card."""

    def __init__(self, title: str, subtitle: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumHeight(88)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)

        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("KpiLabel")
        layout.addWidget(self.title_lbl)

        self.value_lbl = QLabel("—")
        self.value_lbl.setObjectName("KpiValue")
        layout.addWidget(self.value_lbl)

        self.sub_lbl = QLabel(subtitle)
        self.sub_lbl.setObjectName("Muted")
        layout.addWidget(self.sub_lbl)

    def set_value(self, value: str, subtitle: Optional[str] = None, accent_color: Optional[str] = None) -> None:
        self.value_lbl.setText(value)
        if subtitle is not None:
            self.sub_lbl.setText(subtitle)
        if accent_color:
            self.value_lbl.setStyleSheet(f"font-size: 26px; font-weight: 700; color: {accent_color};")
        else:
            self.value_lbl.setStyleSheet("")


class AlertBannerWidget(QFrame):
    """Displays active printer alerts with severity-colored rows."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 10, 14, 10)
        self._layout.setSpacing(6)
        self.setVisible(False)

    def update_alerts(self, alerts: list[PrinterAlert], palette: ThemePalette) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not alerts:
            self.setVisible(False)
            return

        self.setVisible(True)
        for alert in alerts:
            row = QFrame()
            if alert.severity in (AlertSeverity.CRITICAL, AlertSeverity.ERROR):
                fg, bg = palette.error, palette.error_bg
            elif alert.severity == AlertSeverity.WARNING and alert.notifiable:
                fg, bg = palette.warning, palette.warning_bg
            else:
                fg, bg = palette.info, palette.info_bg

            row.setStyleSheet(
                f"QFrame {{ background-color: {bg}; border: 1px solid {fg}; border-radius: 8px; }}"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 6, 10, 6)
            rl.setSpacing(10)

            sev_lbl = QLabel(alert.severity.value.upper())
            sev_lbl.setStyleSheet(f"color: {fg}; font-weight: 800; font-size: 11px; border: none;")
            sev_lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            rl.addWidget(sev_lbl)

            msg_lbl = QLabel(f"<b>{alert.title}</b> — {alert.message}")
            msg_lbl.setWordWrap(True)
            msg_lbl.setStyleSheet(f"color: {palette.text_primary}; font-size: 12px; border: none;")
            rl.addWidget(msg_lbl, 1)

            src_lbl = QLabel(alert.source)
            src_lbl.setStyleSheet(f"color: {palette.text_muted}; font-size: 11px; border: none;")
            rl.addWidget(src_lbl)

            self._layout.addWidget(row)


class ActiveJobCard(QFrame):
    """Displays ALL active & queued print jobs, per-sheet physical progress, and DevMode details."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.title_lbl = QLabel("ACTIVE PRINT JOBS")
        self.title_lbl.setObjectName("SectionTitle")
        header.addWidget(self.title_lbl)
        header.addStretch(1)
        self.count_pill = StatusPill("")
        self.count_pill.setVisible(False)
        header.addWidget(self.count_pill)
        self.status_pill = StatusPill("Idle")
        header.addWidget(self.status_pill)
        layout.addLayout(header)

        self.filename_lbl = QLabel("No active print job")
        self.filename_lbl.setWordWrap(True)
        self.filename_lbl.setStyleSheet("font-size: 15px; font-weight: 700;")
        layout.addWidget(self.filename_lbl)

        self.folder_lbl = QLabel("")
        self.folder_lbl.setObjectName("Muted")
        self.folder_lbl.setWordWrap(True)
        self.folder_lbl.setVisible(False)
        layout.addWidget(self.folder_lbl)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(10)
        layout.addWidget(self.progress_bar)

        meta_row = QHBoxLayout()
        self.progress_lbl = QLabel("Plotter is idle and ready for AutoCAD drawings")
        self.progress_lbl.setObjectName("Muted")
        self.progress_lbl.setWordWrap(True)
        meta_row.addWidget(self.progress_lbl, 1)

        self.source_lbl = QLabel("")
        self.source_lbl.setObjectName("Muted")
        meta_row.addWidget(self.source_lbl)
        layout.addLayout(meta_row)

        # Per-sheet status strip for multi-sheet / multi-copy jobs (e.g., 3 papers printed in one go)
        self.sheets_frame = QFrame()
        self.sheets_frame.setObjectName("SubCard")
        sheets_outer = QVBoxLayout(self.sheets_frame)
        sheets_outer.setContentsMargins(10, 7, 10, 7)
        sheets_outer.setSpacing(5)
        self.sheets_caption = QLabel("PER-SHEET STATUS")
        self.sheets_caption.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.4px;")
        self.sheets_caption.setObjectName("Muted")
        sheets_outer.addWidget(self.sheets_caption)
        self._sheets_grid = QGridLayout()
        self._sheets_grid.setSpacing(6)
        sheets_outer.addLayout(self._sheets_grid)
        self.sheets_frame.setVisible(False)
        layout.addWidget(self.sheets_frame)

        # Structured 2x3 detail grid for the primary active job
        self.details_frame = QFrame()
        self.details_frame.setObjectName("SubCard")
        self._details_grid = QGridLayout(self.details_frame)
        self._details_grid.setContentsMargins(12, 9, 12, 9)
        self._details_grid.setHorizontalSpacing(14)
        self._details_grid.setVerticalSpacing(8)
        self._tiles: list[tuple[QLabel, QLabel]] = []
        tile_titles = [
            "PAPER / FORM SIZE",
            "SHEETS & COPIES",
            "PRINT SETTINGS",
            "ELAPSED & ETA",
            "USER & SUBMITTED",
            "QUEUE & HARDWARE",
        ]
        for idx, tlabel in enumerate(tile_titles):
            box = QVBoxLayout()
            box.setSpacing(1)
            k = QLabel(tlabel)
            k.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.4px;")
            k.setObjectName("Muted")
            v = QLabel("—")
            v.setWordWrap(True)
            v.setStyleSheet("font-size: 12px; font-weight: 600;")
            box.addWidget(k)
            box.addWidget(v)
            self._details_grid.addLayout(box, idx // 3, idx % 3)
            self._tiles.append((k, v))
        self.details_frame.setVisible(False)
        layout.addWidget(self.details_frame)

        # Additional queued / active jobs list (when printing 2+ jobs in one go!)
        self.queue_frame = QFrame()
        self.queue_frame.setObjectName("SubCard")
        q_outer = QVBoxLayout(self.queue_frame)
        q_outer.setContentsMargins(10, 8, 10, 8)
        q_outer.setSpacing(6)
        self.queue_title = QLabel("NEXT IN QUEUE")
        self.queue_title.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.4px;")
        self.queue_title.setObjectName("Muted")
        q_outer.addWidget(self.queue_title)
        self._queue_rows = QVBoxLayout()
        self._queue_rows.setSpacing(5)
        q_outer.addLayout(self._queue_rows)
        self.queue_frame.setVisible(False)
        layout.addWidget(self.queue_frame)

    @staticmethod
    def _clear_layout(lay) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    @staticmethod
    def _format_paper_tile(job: ActivePrintJob) -> str:
        dims = ""
        if job.paper_width_mm and job.paper_length_mm:
            dims = f"{job.paper_width_mm:g} × {job.paper_length_mm:g} mm"
        elif job.paper_width_mm:
            dims = f"{job.paper_width_mm:g} mm wide"
        if job.paper_form and dims:
            return f"{job.paper_form}\n({dims})"
        return job.paper_form or dims or "Roll / Driver default"

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        if size_bytes <= 0:
            return ""
        if size_bytes >= 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.1f} MB"
        return f"{max(1, size_bytes // 1024)} KB"

    def _render_per_sheet_strip(self, job: ActivePrintJob, palette: ThemePalette) -> None:
        self._clear_layout(self._sheets_grid)
        total = job.total_pages if job.total_pages > 1 else (job.copies if job.copies > 1 else 0)
        if total < 2 or total > 16:
            self.sheets_frame.setVisible(False)
            return

        if job.hardware_sheets_done > 0:
            done_count = min(total, job.hardware_sheets_done)
            self.sheets_caption.setText(
                f"PER-SHEET HARDWARE PROGRESS ({done_count}/{total} physically printed via SNMP · {job.pages_printed}/{total} sent by spooler)"
            )
        else:
            done_count = 0
            self.sheets_caption.setText(
                f"PER-SHEET STATUS ({total} sheets in job · spooler sent {job.pages_printed}/{total} · tracking physical output via SNMP)"
            )

        cols = min(total, 4)
        for idx in range(total):
            sheet_num = idx + 1
            pill = StatusPill()
            if sheet_num <= done_count:
                pill.set_badge(f"Sheet {sheet_num} ✓", palette.success, palette.success_bg)
            elif sheet_num == done_count + 1 and job.status == JobStatus.PRINTING:
                pill.set_badge(f"Sheet {sheet_num} Printing", palette.info, palette.info_bg)
            elif sheet_num <= job.pages_printed:
                pill.set_badge(f"Sheet {sheet_num} Buffered", palette.accent, palette.info_bg)
            else:
                pill.set_badge(f"Sheet {sheet_num} Waiting", palette.neutral, palette.neutral_bg)
            self._sheets_grid.addWidget(pill, idx // cols, idx % cols)

        self.sheets_frame.setVisible(True)

    def _render_extra_queue(self, extra_jobs: list[ActivePrintJob], palette: ThemePalette) -> None:
        self._clear_layout(self._queue_rows)
        if not extra_jobs:
            self.queue_frame.setVisible(False)
            return

        self.queue_title.setText(f"ADDITIONAL ACTIVE / QUEUED JOBS ({len(extra_jobs)})")
        for idx, ej in enumerate(extra_jobs, start=2):
            row = QFrame()
            row.setStyleSheet(
                f"QFrame {{ background-color: {palette.bg_card}; border: 1px solid {palette.border}; border-radius: 6px; }}"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 6, 10, 6)
            rl.setSpacing(8)

            pos_lbl = QLabel(f"#{ej.queue_position or idx}")
            pos_lbl.setStyleSheet(f"font-weight: 800; color: {palette.text_muted}; border: none;")
            rl.addWidget(pos_lbl)

            info_col = QVBoxLayout()
            info_col.setSpacing(1)
            fn = QLabel(ej.filename)
            fn.setStyleSheet("font-weight: 600; font-size: 12px; border: none;")
            fn.setToolTip(ej.full_path or ej.filename)
            info_col.addWidget(fn)

            sub_bits = []
            if ej.paper_form:
                sub_bits.append(ej.paper_form)
            if ej.copies > 1:
                sub_bits.append(f"{ej.copies} copies")
            elif ej.total_pages > 0:
                sub_bits.append(f"{ej.total_pages} pages")
            if ej.color_mode:
                sub_bits.append(ej.color_mode)
            if ej.resolution:
                sub_bits.append(ej.resolution)
            if ej.user_name:
                sub_bits.append(ej.user_name)
            sub_lbl = QLabel(" · ".join(sub_bits) if sub_bits else ej.progress_label)
            sub_lbl.setObjectName("Muted")
            sub_lbl.setStyleSheet(f"font-size: 11px; color: {palette.text_muted}; border: none;")
            info_col.addWidget(sub_lbl)
            rl.addLayout(info_col, 1)

            st_pill = StatusPill()
            if ej.status == JobStatus.PRINTING:
                st_pill.set_badge("Printing", palette.info, palette.info_bg)
            elif ej.status == JobStatus.VERIFYING:
                st_pill.set_badge("Verifying", palette.accent, palette.info_bg)
            elif ej.status == JobStatus.PAUSED:
                st_pill.set_badge("Paused", palette.warning, palette.warning_bg)
            elif ej.status == JobStatus.FAILED:
                st_pill.set_badge("Error", palette.error, palette.error_bg)
            else:
                st_pill.set_badge(ej.status.value, palette.neutral, palette.neutral_bg)
            rl.addWidget(st_pill)

            self._queue_rows.addWidget(row)

        self.queue_frame.setVisible(True)

    def update_jobs(
        self,
        jobs: list[ActivePrintJob],
        online: bool,
        palette: ThemePalette,
    ) -> None:
        job = jobs[0] if jobs else None
        extra_jobs = jobs[1:] if len(jobs) > 1 else []

        if len(jobs) > 1:
            self.count_pill.set_badge(f"{len(jobs)} Active Jobs", palette.accent, palette.info_bg)
            self.count_pill.setVisible(True)
        else:
            self.count_pill.setVisible(False)

        if not online and job is None:
            self.status_pill.set_badge("Offline", palette.neutral, palette.neutral_bg)
            self.filename_lbl.setText("Printer unreachable")
            self.folder_lbl.setVisible(False)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_lbl.setText("Waiting for network connection to HP DesignJet T630")
            self.source_lbl.setText("")
            self.sheets_frame.setVisible(False)
            self.details_frame.setVisible(False)
            self.queue_frame.setVisible(False)
            return

        if job is None:
            self.status_pill.set_badge("Idle", palette.success, palette.success_bg)
            self.filename_lbl.setText("No active print job")
            self.folder_lbl.setVisible(False)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_lbl.setText("Plotter is idle and ready for incoming jobs.")
            self.source_lbl.setText("")
            self.sheets_frame.setVisible(False)
            self.details_frame.setVisible(False)
            self.queue_frame.setVisible(False)
            return

        if job.status == JobStatus.PRINTING:
            self.status_pill.set_badge("Printing", palette.info, palette.info_bg)
        elif job.status == JobStatus.VERIFYING:
            self.status_pill.set_badge("Verifying", palette.accent, palette.info_bg)
        elif job.status == JobStatus.PAUSED:
            self.status_pill.set_badge("Paused", palette.warning, palette.warning_bg)
        elif job.status == JobStatus.FAILED:
            self.status_pill.set_badge("Error", palette.error, palette.error_bg)
        else:
            self.status_pill.set_badge(job.status.value, palette.neutral, palette.neutral_bg)

        self.filename_lbl.setText(job.filename)
        self.filename_lbl.setToolTip(job.full_path or job.filename)
        if job.folder_path:
            self.folder_lbl.setText(f"Folder: {job.folder_path}")
            self.folder_lbl.setToolTip(job.full_path)
            self.folder_lbl.setVisible(True)
        else:
            self.folder_lbl.setVisible(False)

        if job.progress_percent is not None:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(job.progress_percent)
        elif job.status == JobStatus.PRINTING:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)

        self.progress_lbl.setText(job.progress_label or job.status.value)
        self.source_lbl.setText(f"Source: {job.source}" if job.source else "")

        # Per-sheet strip (for multi-sheet/multi-copy jobs)
        self._render_per_sheet_strip(job, palette)

        # Populate rich 6-tile detail grid
        paper_txt = self._format_paper_tile(job)

        if job.total_pages > 0:
            if job.hardware_sheets_done > 0:
                sheets_txt = f"{job.hardware_sheets_done} / {job.total_pages} printed\n(spooler sent {job.pages_printed}/{job.total_pages})"
            else:
                sheets_txt = f"{job.pages_printed} / {job.total_pages} sent"
        elif job.hardware_sheets_done > 0:
            sheets_txt = f"{job.hardware_sheets_done} printed"
        elif job.pages_printed > 0:
            sheets_txt = f"{job.pages_printed} sent"
        else:
            sheets_txt = "—"
        if job.copies > 1 and "spooler sent" not in sheets_txt:
            sheets_txt += f"\n({job.copies} copies requested)"

        settings_bits = [x for x in (job.color_mode, job.resolution, job.orientation) if x]
        settings_txt = " · ".join(settings_bits) if settings_bits else "Driver default"

        elapsed_txt = format_duration(job.elapsed_seconds) if job.elapsed_seconds is not None else "—"
        if job.eta_seconds is not None:
            elapsed_txt += f"\nETA: ~{format_duration(job.eta_seconds)}"

        user_parts = []
        if job.user_name:
            user_parts.append(job.user_name)
        if job.started_at:
            user_parts.append(job.started_at.strftime("%H:%M:%S"))
        user_txt = " · ".join(user_parts) if user_parts else "—"

        queue_parts = []
        if job.spooler_job_id is not None:
            q_str = f"Job #{job.spooler_job_id}"
            if job.queue_position > 0:
                q_str += f" (Pos {job.queue_position})"
            queue_parts.append(q_str)
        if job.datatype:
            queue_parts.append(job.datatype)
        sz = self._format_size(job.size_bytes)
        if sz:
            queue_parts.append(sz)
        if job.printer_job_state:
            queue_parts.append(f"Plotter: {job.printer_job_state}")
        queue_txt = " · ".join(queue_parts) if queue_parts else "—"

        values = [paper_txt, sheets_txt, settings_txt, elapsed_txt, user_txt, queue_txt]
        for (_, val_lbl), text in zip(self._tiles, values):
            val_lbl.setText(text)

        self.details_frame.setVisible(True)
        self._render_extra_queue(extra_jobs, palette)

    def update_job(self, job: Optional[ActivePrintJob], online: bool, palette: ThemePalette) -> None:
        self.update_jobs([job] if job else [], online, palette)


class MediaSourcesCard(QFrame):
    """Displays 36-inch Paper Roll status prominently plus Tray 1 & Manual Feed."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("PAPER ROLL & MEDIA SOURCES")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.roll_pill = StatusPill("Unknown")
        header.addWidget(self.roll_pill)
        layout.addLayout(header)

        self._rows_container = QVBoxLayout()
        self._rows_container.setSpacing(8)
        layout.addLayout(self._rows_container)

    def update_media(self, sources: list[MediaSource], online: bool, palette: ThemePalette) -> None:
        while self._rows_container.count():
            item = self._rows_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not sources:
            self.roll_pill.set_badge("Offline" if not online else "No Data", palette.neutral, palette.neutral_bg)
            empty = QLabel("Paper source details unavailable while printer is offline." if not online else "Reading paper status...")
            empty.setObjectName("Muted")
            self._rows_container.addWidget(empty)
            return

        roll = next((m for m in sources if m.is_roll), None)
        if roll:
            if roll.is_loaded:
                self.roll_pill.set_badge("Roll Loaded", palette.success, palette.success_bg)
            else:
                self.roll_pill.set_badge("Roll Empty", palette.error, palette.error_bg)
        else:
            self.roll_pill.set_badge("Unknown", palette.neutral, palette.neutral_bg)

        for src in sources:
            sub = QFrame()
            sub.setObjectName("SubCard")
            sl = QHBoxLayout(sub)
            sl.setContentsMargins(12, 8, 12, 8)
            sl.setSpacing(10)

            left = QVBoxLayout()
            left.setSpacing(2)
            name_lbl = QLabel(src.display_name)
            name_lbl.setStyleSheet("font-weight: 700; font-size: 13px;" if src.is_roll else "font-weight: 600; font-size: 12px;")
            left.addWidget(name_lbl)

            details = [f"Type: {src.media_type}"]
            if src.width_mm and src.width_mm > 0:
                inches = src.width_inches
                details.append(f"Width: {src.width_mm} mm ({inches} in)" if inches else f"Width: {src.width_mm} mm")
            elif src.size_name and src.size_name != "unknown":
                details.append(f"Size: {src.size_name}")
            details.append(f"State: {src.tray_state}")
            det_lbl = QLabel("  ·  ".join(details))
            det_lbl.setObjectName("Muted")
            left.addWidget(det_lbl)
            sl.addLayout(left, 1)

            pill = StatusPill()
            if src.is_loaded:
                pill.set_badge("Ready", palette.success, palette.success_bg)
            elif src.is_roll:
                pill.set_badge("EMPTY", palette.error, palette.error_bg)
            else:
                pill.set_badge("Empty", palette.neutral, palette.neutral_bg)
            sl.addWidget(pill)

            self._rows_container.addWidget(sub)


class InkCartridgeCard(QFrame):
    """Displays C, M, Y, K ink cartridge bars, part numbers, precision source, and printhead."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("INK CARTRIDGES (HP 712)")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.precision_lbl = QLabel("")
        self.precision_lbl.setObjectName("Muted")
        header.addWidget(self.precision_lbl)
        layout.addLayout(header)

        self._bars_layout = QVBoxLayout()
        self._bars_layout.setSpacing(10)
        layout.addLayout(self._bars_layout)

        self.printhead_lbl = QLabel("")
        self.printhead_lbl.setObjectName("Muted")
        layout.addWidget(self.printhead_lbl)

    def update_inks(
        self,
        inks: list[InkCartridge],
        printhead: Optional[PrintheadInfo],
        online: bool,
        palette: ThemePalette,
    ) -> None:
        while self._bars_layout.count():
            item = self._bars_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not inks:
            self.precision_lbl.setText("")
            lbl = QLabel("Ink levels unavailable while printer is offline." if not online else "Reading ink levels...")
            lbl.setObjectName("Muted")
            self._bars_layout.addWidget(lbl)
            self.printhead_lbl.setText("")
            return

        sources = {c.level_source for c in inks if c.level_source}
        self.precision_lbl.setText(", ".join(sorted(sources)))

        for cart in inks:
            row = QFrame()
            row.setObjectName("SubCard")
            rl = QVBoxLayout(row)
            rl.setContentsMargins(12, 8, 12, 8)
            rl.setSpacing(6)

            top = QHBoxLayout()
            swatch = QLabel()
            swatch.setFixedSize(12, 12)
            swatch_border = "#64748B" if cart.color_code == "K" else cart.hex_color
            swatch.setStyleSheet(
                f"background-color: {cart.hex_color}; border: 1px solid {swatch_border}; border-radius: 6px;"
            )
            top.addWidget(swatch)

            name_text = f"{cart.name} ({cart.color_code})"
            if cart.part_number:
                name_text += f"  ·  {cart.part_number}"
            if cart.capacity_ml:
                name_text += f" ({cart.capacity_ml:.0f} mL)"
            name_lbl = QLabel(name_text)
            name_lbl.setStyleSheet("font-weight: 600; font-size: 12px;")
            top.addWidget(name_lbl, 1)

            pct_txt = f"{cart.level_percent}%" if cart.level_percent is not None else "N/A"
            pct_lbl = QLabel(pct_txt)
            if cart.is_critical:
                pct_lbl.setStyleSheet(f"font-weight: 800; font-size: 13px; color: {palette.error};")
            elif cart.is_low:
                pct_lbl.setStyleSheet(f"font-weight: 800; font-size: 13px; color: {palette.warning};")
            else:
                pct_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
            top.addWidget(pct_lbl)
            rl.addLayout(top)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(cart.level_percent if cart.level_percent is not None else 0)
            bar.setTextVisible(False)
            bar.setFixedHeight(10)
            bar_color = cart.hex_color
            if cart.color_code == "K" and palette.name == "dark":
                bar_color = "#94A3B8"
            if cart.is_critical:
                bar_color = palette.error
            bar.setStyleSheet(
                f"""
                QProgressBar {{
                    background-color: {palette.bg_input};
                    border: 1px solid {palette.border};
                    border-radius: 5px;
                }}
                QProgressBar::chunk {{
                    background-color: {bar_color};
                    border-radius: 4px;
                }}
                """
            )
            rl.addWidget(bar)

            meta_bits = []
            if cart.is_critical:
                meta_bits.append("CRITICALLY LOW")
            elif cart.is_low:
                meta_bits.append("Low ink")
            else:
                meta_bits.append("Healthy")
            if cart.is_genuine is True:
                meta_bits.append("Genuine HP")
            if cart.expiration_date:
                meta_bits.append(f"Exp: {cart.expiration_date}")
            meta_lbl = QLabel("  ·  ".join(meta_bits))
            meta_lbl.setObjectName("Muted")
            rl.addWidget(meta_lbl)

            self._bars_layout.addWidget(row)

        if printhead and printhead.product_number:
            ph_parts = [f"Printhead: {printhead.product_number}", f"State: {printhead.state.upper()}"]
            if printhead.warranty_status:
                ph_parts.append(f"Warranty: {printhead.warranty_status}")
            self.printhead_lbl.setText("  ·  ".join(ph_parts))
        else:
            self.printhead_lbl.setText("")


class DataSourcesFooter(QFrame):
    """Footer bar showing real-time connectivity & latency of each data source."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("FooterBar")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(16, 8, 16, 8)
        self._layout.setSpacing(14)

        self.sources_container = QHBoxLayout()
        self.sources_container.setSpacing(12)
        self._layout.addLayout(self.sources_container)
        self._layout.addStretch(1)

        self.tls_lbl = QLabel("")
        self.tls_lbl.setObjectName("Muted")
        self._layout.addWidget(self.tls_lbl)

    def update_sources(
        self,
        sources: list[DataSourceHealth],
        tls_fingerprint: str,
        palette: ThemePalette,
    ) -> None:
        while self.sources_container.count():
            item = self.sources_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        for src in sources:
            dot_color = palette.success if src.ok else palette.error
            ms = f" ({src.latency_ms}ms)" if src.latency_ms is not None and src.ok else ""
            lbl = QLabel(f"<span style='color:{dot_color};'>●</span> <b>{src.name}</b>{ms}")
            lbl.setToolTip(src.detail or ("Connected" if src.ok else "Unavailable"))
            lbl.setStyleSheet(f"font-size: 11px; color: {palette.text_secondary};")
            self.sources_container.addWidget(lbl)

        if tls_fingerprint:
            self.tls_lbl.setText(f"TLS Pinned SHA-256: {tls_fingerprint[:12]}…")
            self.tls_lbl.setToolTip(f"Pinned printer certificate SHA-256:\n{tls_fingerprint}")
        else:
            self.tls_lbl.setText("TLS: Not pinned yet")
