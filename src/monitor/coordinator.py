"""Monitor coordinator aggregating EWS/LEDM, CDM, SNMP, IPP, and Windows Spooler."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Optional

from src.config import AppSettings, save_settings
from src.i18n import tr, tr_bin_name, tr_ink_name, tr_media_type
from src.models import (
    AlertSeverity,
    DataSourceHealth,
    InkCartridge,
    MediaSource,
    PrinterAlert,
    PrinterSnapshot,
    PrinterState,
)
from src.monitor.discovery import find_best_t630_printer
from src.monitor.ews_client import (
    INK_COLOR_META,
    EwsPollResult,
    HpEwsClient,
)
from src.monitor.ipp_client import IppPollResult, IppPrinterClient
from src.monitor.job_tracker import JobTracker
from src.monitor.snmp_client import SnmpPollResult, SnmpPrinterClient
from src.monitor.spooler_client import SpoolerPollResult, WindowsSpoolerClient
from src.monitor.tls_trust import LocalCertTrustStore

logger = logging.getLogger(__name__)


class MonitorCoordinator:
    """Combines all live printer protocols + Windows spooler into a single PrinterSnapshot."""

    def __init__(
        self,
        settings: AppSettings,
        trust_store: Optional[LocalCertTrustStore] = None,
        job_tracker: Optional[JobTracker] = None,
    ):
        self.settings = settings
        self.trust_store = trust_store or LocalCertTrustStore()
        self.job_tracker = job_tracker or JobTracker()

        self.ews = HpEwsClient(
            host=settings.printer_ip,
            trust_store=self.trust_store,
            allow_self_signed_pin=settings.trust_printer_self_signed_cert,
        )
        self.snmp = SnmpPrinterClient(
            host=settings.printer_ip,
            community=settings.snmp_community,
        )
        self.ipp = IppPrinterClient(host=settings.printer_ip)
        self.spooler = WindowsSpoolerClient(
            printer_name=settings.windows_printer_name,
            target_ip=settings.printer_ip,
            target_hostname=settings.preferred_printer_hostname,
        )
        self._last_known_model = "HP DesignJet T630 36-in"
        self._last_known_serial = settings.preferred_printer_serial
        self._last_known_product = ""
        self._last_known_firmware = ""
        self._last_known_hostname = settings.preferred_printer_hostname
        self._consecutive_offline = 0
        self._last_discovery_attempt = 0.0
        self._first_poll = True

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.ews.reconfigure(settings.printer_ip, settings.trust_printer_self_signed_cert)
        self.snmp.reconfigure(settings.printer_ip, settings.snmp_community)
        self.ipp.reconfigure(settings.printer_ip)
        self.spooler.reconfigure(
            settings.windows_printer_name,
            settings.printer_ip,
            settings.preferred_printer_hostname,
        )

    def close(self) -> None:
        self.ews.close()
        self.ipp.close()
        self.job_tracker.close()

    def poll_once(self) -> PrinterSnapshot:
        now = datetime.now().astimezone()
        sources: list[DataSourceHealth] = []

        # Fresh install (empty printer_ip): go straight to auto-discovery without waiting for a timeout!
        if not self.settings.printer_ip:
            win_name_hint = self.spooler.resolve_printer_name() if self.settings.enable_spooler else ""
            now_mono = time.monotonic()
            if self.settings.auto_detect_printer_ip and (now_mono - self._last_discovery_attempt >= 15.0):
                self._last_discovery_attempt = now_mono
                found = find_best_t630_printer(
                    community=self.settings.snmp_community,
                    preferred_serial=self.settings.preferred_printer_serial or self._last_known_serial,
                    windows_printer_name=win_name_hint or self.settings.windows_printer_name,
                    known_hostname=self.settings.preferred_printer_hostname or self._last_known_hostname,
                )
                if found and found.ip:
                    logger.info("Fresh install auto-detected HP DesignJet T630 at %s (%s)", found.ip, found.model)
                    self.settings.printer_ip = found.ip
                    if found.serial_number:
                        self.settings.preferred_printer_serial = found.serial_number
                    if found.hostname:
                        self.settings.preferred_printer_hostname = found.hostname
                    save_settings(self.settings)
                    self.apply_settings(self.settings)

            if not self.settings.printer_ip:
                # Still not found on the LAN; return clean offline snapshot (still reads local spooler)
                spool_res = self.spooler.poll() if self.settings.enable_spooler else SpoolerPollResult(ok=False)
                if self.settings.enable_spooler:
                    sources.append(
                        DataSourceHealth(
                            name="Windows Print Spooler",
                            ok=spool_res.ok,
                            latency_ms=spool_res.latency_ms,
                            detail=f"{len(spool_res.jobs)} active job(s)" if spool_res.ok else spool_res.error[:90],
                        )
                    )
                return PrinterSnapshot(
                    timestamp=now,
                    online=False,
                    state=PrinterState.OFFLINE,
                    state_reason=tr("scan_none"),
                    printer_ip="",
                    model_name=self._last_known_model,
                    windows_printer_name=spool_res.printer_name if spool_res.ok else "",
                    alerts=[
                        PrinterAlert(
                            key="device:offline",
                            alert_id="offline",
                            category="offline",
                            severity=AlertSeverity.CRITICAL,
                            title=tr("alert_offline_title"),
                            message=tr("scan_none"),
                            source="Auto-Discovery",
                            notifiable=True,
                        )
                    ],
                    sources=sources,
                    last_error=tr("scan_none"),
                )

        # 1. Poll EWS (LEDM XML + CDM Telemetry JSON)
        ews_res: EwsPollResult = self.ews.poll(
            low_threshold=self.settings.ink_low_threshold_percent,
            critical_threshold=self.settings.ink_critical_threshold_percent,
        )
        sources.append(
            DataSourceHealth(
                name="HTTPS EWS / LEDM + CDM",
                ok=ews_res.ok,
                latency_ms=ews_res.latency_ms,
                detail="Pinned TLS OK" if ews_res.ok else ews_res.error[:90],
            )
        )

        # 2. Poll SNMP v2c (optional, enabled by default — provides 1%-precision ink & life count)
        if self.settings.enable_snmp:
            snmp_res: SnmpPollResult = self.snmp.poll()
            sources.append(
                DataSourceHealth(
                    name="SNMP v2c (Printer MIB)",
                    ok=snmp_res.ok,
                    latency_ms=snmp_res.latency_ms,
                    detail=snmp_res.hp_status_text or snmp_res.hr_printer_status if snmp_res.ok else snmp_res.error[:90],
                )
            )
        else:
            snmp_res = SnmpPollResult(ok=False, error="Disabled in settings")

        # 3. Poll IPP 2.0 (optional supplemental)
        if self.settings.enable_ipp:
            ipp_res: IppPollResult = self.ipp.poll()
            sources.append(
                DataSourceHealth(
                    name="IPP 2.0 (Port 631)",
                    ok=ipp_res.ok,
                    latency_ms=ipp_res.latency_ms,
                    detail=ipp_res.printer_state if ipp_res.ok else ipp_res.error[:90],
                )
            )
        else:
            ipp_res = IppPollResult(ok=False, error="Disabled in settings")

        # 4. Poll Windows Print Spooler (local)
        if self.settings.enable_spooler:
            spool_res: SpoolerPollResult = self.spooler.poll()
            if not spool_res.ok:
                logger.warning("Windows Print Spooler poll failed: %s", spool_res.error)
            sources.append(
                DataSourceHealth(
                    name="Windows Print Spooler",
                    ok=spool_res.ok,
                    latency_ms=spool_res.latency_ms,
                    detail=f"{len(spool_res.jobs)} active job(s)" if spool_res.ok else spool_res.error[:90],
                )
            )
        else:
            spool_res = SpoolerPollResult(ok=False, error="Disabled in settings")

        # Determine true network online status (NEVER rely on ICMP ping)
        online = bool(ews_res.ok or snmp_res.ok or ipp_res.ok)

        # Auto-detect new printer IP if offline (e.g. DHCP reassigned 192.168.1.58 -> 192.168.1.197)
        auto_detected_new_ip = ""
        if not online and self.settings.auto_detect_printer_ip:
            self._consecutive_offline += 1
            now_mono = time.monotonic()
            should_scan = (
                (self._first_poll or self._consecutive_offline >= 2)
                and (now_mono - self._last_discovery_attempt >= 60.0)
            )
            if should_scan:
                self._last_discovery_attempt = now_mono
                found = find_best_t630_printer(
                    community=self.settings.snmp_community,
                    preferred_serial=self.settings.preferred_printer_serial or self._last_known_serial,
                    windows_printer_name=spool_res.printer_name or self.settings.windows_printer_name,
                    known_hostname=self.settings.preferred_printer_hostname or self._last_known_hostname,
                    subnet_hint_ip=self.settings.printer_ip,
                )
                if found and found.ip and found.ip != self.settings.printer_ip:
                    logger.info(
                        "Auto-detected printer IP change: %s -> %s (%s)",
                        self.settings.printer_ip,
                        found.ip,
                        found.model or found.hostname,
                    )
                    self.settings.printer_ip = found.ip
                    if found.serial_number:
                        self.settings.preferred_printer_serial = found.serial_number
                    if found.hostname:
                        self.settings.preferred_printer_hostname = found.hostname
                    save_settings(self.settings)
                    self.apply_settings(self.settings)
                    auto_detected_new_ip = found.ip
                    self._consecutive_offline = 0
                    self._first_poll = False
                    # Re-poll immediately using the newly discovered IP
                    snap = self.poll_once()
                    snap.alerts.insert(
                        0,
                        PrinterAlert(
                            key=f"device:ip_changed:{found.ip}",
                            alert_id="ipChanged",
                            category="info",
                            severity=AlertSeverity.INFO,
                            title=tr("alert_ip_changed_title"),
                            message=tr("alert_ip_changed_msg", ip=found.ip),
                            source="Auto-Discovery",
                            notifiable=True,
                        ),
                    )
                    return snap
        else:
            self._consecutive_offline = 0

        self._first_poll = False

        # Update cached device identity & persist serial/hostname for future DHCP tracking
        if ews_res.model_name:
            self._last_known_model = ews_res.model_name
        if ews_res.serial_number or snmp_res.serial_number:
            self._last_known_serial = ews_res.serial_number or snmp_res.serial_number
            if not self.settings.preferred_printer_serial:
                self.settings.preferred_printer_serial = self._last_known_serial
                save_settings(self.settings)
        if ews_res.product_number:
            self._last_known_product = ews_res.product_number
        if ews_res.firmware_version:
            self._last_known_firmware = ews_res.firmware_version
        if snmp_res.hostname:
            self._last_known_hostname = snmp_res.hostname
            if not self.settings.preferred_printer_hostname:
                self.settings.preferred_printer_hostname = self._last_known_hostname
                save_settings(self.settings)

        # Merge ink levels: EWS metadata + 1%-precision SNMP levels when available
        inks = self._merge_inks(ews_res, snmp_res)

        # Merge media sources (EWS primary, IPP fallback for roll width if EWS failed)
        media_sources = list(ews_res.media_sources)
        if not media_sources and ipp_res.ok and ipp_res.media_ready:
            for m in ipp_res.media_ready:
                if "roll" in m.lower():
                    media_sources.append(
                        MediaSource(
                            bin_id="Roll1",
                            display_name="Paper Roll (36-in)",
                            is_roll=True,
                            is_loaded=True,
                            tray_state="engaged",
                            media_type="Loaded (IPP)",
                            width_mm=915 if "914" in m or "915" in m else None,
                            source="IPP 2.0",
                        )
                    )

        # Build comprehensive deduplicated alert list
        alerts = self._build_alerts(
            online=online,
            ews_res=ews_res,
            snmp_res=snmp_res,
            ipp_res=ipp_res,
            inks=inks,
            media_sources=media_sources,
        )

        # Determine printing state from hardware
        printer_is_printing = self._is_hardware_printing(ews_res, snmp_res, ipp_res)
        printer_has_error = any(
            a.severity in (AlertSeverity.ERROR, AlertSeverity.CRITICAL)
            and a.category not in ("tray_empty", "info")
            for a in alerts
        )

        # Update correlated JobTracker (never assumes printed from spooler removal alone!)
        (
            active_job,
            active_jobs,
            job_history,
            jobs_waiting,
            jobs_completed,
            jobs_failed_cancelled,
            newly_failed_jobs,
            job_events,
        ) = self.job_tracker.update(
            now=now,
            spooler_jobs=spool_res.jobs if spool_res.ok else [],
            device_active_jobs=ews_res.active_jobs if ews_res.ok else [],
            cdm_events=ews_res.cdm_job_events if ews_res.ok else [],
            printer_online=online,
            printer_is_printing=printer_is_printing,
            printer_has_error=printer_has_error,
            total_impressions=snmp_res.total_impressions if snmp_res.ok else None,
        )

        # Add alerts for newly failed print jobs (notifiable=False if already emitted via job_events to avoid double toast)
        already_notified_failed = {e.record_id for e in job_events if e.event_type == "failed"}
        for fj in newly_failed_jobs:
            alerts.append(
                PrinterAlert(
                    key=f"job_failed:{fj.record_id}",
                    alert_id="jobFailed",
                    category="job_failed",
                    severity=AlertSeverity.ERROR,
                    title=tr("alert_job_failed_title"),
                    message=tr("alert_job_failed_msg", name=fj.filename, detail=fj.status_detail or "Erreur"),
                    source=fj.data_source,
                    notifiable=fj.record_id not in already_notified_failed,
                )
            )

        # Determine overall printer state
        state, state_reason = self._compute_overall_state(
            online=online,
            printer_is_printing=printer_is_printing,
            alerts=alerts,
            ews_res=ews_res,
            snmp_res=snmp_res,
        )

        last_err = ""
        if not online:
            last_err = ews_res.error or snmp_res.error or "Printer unreachable on local network"

        return PrinterSnapshot(
            timestamp=now,
            online=online,
            state=state,
            state_reason=state_reason,
            printer_ip=self.settings.printer_ip,
            model_name=self._last_known_model,
            serial_number=self._last_known_serial,
            product_number=self._last_known_product,
            firmware_version=self._last_known_firmware,
            hostname=self._last_known_hostname,
            windows_printer_name=spool_res.printer_name or self.settings.windows_printer_name,
            total_impressions=snmp_res.total_impressions if snmp_res.ok else None,
            printer_uptime_seconds=ipp_res.uptime_seconds if ipp_res.ok else None,
            inks=inks,
            printhead=ews_res.printhead,
            media_sources=media_sources,
            alerts=alerts,
            active_job=active_job,
            active_jobs=active_jobs,
            job_events=job_events,
            jobs_waiting=jobs_waiting,
            jobs_completed=jobs_completed,
            jobs_failed_or_cancelled=jobs_failed_cancelled,
            job_history=job_history,
            sources=sources,
            tls_fingerprint=ews_res.tls_fingerprint,
            tls_trusted=ews_res.tls_trusted,
            last_error=last_err,
        )

    def _merge_inks(self, ews_res: EwsPollResult, snmp_res: SnmpPollResult) -> list[InkCartridge]:
        by_code: dict[str, InkCartridge] = {c.color_code: c for c in ews_res.inks}

        if snmp_res.ok:
            for code, reading in snmp_res.supplies.items():
                if code in by_code:
                    cart = by_code[code]
                    if reading.level_percent is not None:
                        cart.level_percent = reading.level_percent
                        cart.level_source = "SNMP (1% precision)"
                else:
                    name, hex_color = INK_COLOR_META.get(code, (code, "#64748B"))
                    by_code[code] = InkCartridge(
                        color_code=code,
                        name=name,
                        hex_color=hex_color,
                        level_percent=reading.level_percent,
                        level_source="SNMP (1% precision)",
                        part_number=reading.description,
                        low_threshold=self.settings.ink_low_threshold_percent,
                        critical_threshold=self.settings.ink_critical_threshold_percent,
                    )

        order = {"C": 0, "M": 1, "Y": 2, "K": 3}
        return sorted(by_code.values(), key=lambda c: order.get(c.color_code, 9))

    def _is_hardware_printing(
        self, ews_res: EwsPollResult, snmp_res: SnmpPollResult, ipp_res: IppPollResult
    ) -> bool:
        if ews_res.ok:
            if any(j.state.lower() == "processing" for j in ews_res.active_jobs):
                return True
            if any(cat.lower() == "processing" for cat in ews_res.status_categories):
                return True
        if snmp_res.ok:
            if snmp_res.hr_printer_status == "printing":
                return True
            if "PRINTING" in snmp_res.hp_status_text.upper():
                return True
        if ipp_res.ok and ipp_res.printer_state == "processing":
            return True
        return False

    def _build_alerts(
        self,
        online: bool,
        ews_res: EwsPollResult,
        snmp_res: SnmpPollResult,
        ipp_res: IppPollResult,
        inks: list[InkCartridge],
        media_sources: list[MediaSource],
    ) -> list[PrinterAlert]:
        alerts: list[PrinterAlert] = []
        seen_keys: set[str] = set()

        def add(alert: PrinterAlert) -> None:
            if alert.key not in seen_keys:
                seen_keys.add(alert.key)
                alerts.append(alert)

        if not online:
            add(
                PrinterAlert(
                    key="device:offline",
                    alert_id="offline",
                    category="offline",
                    severity=AlertSeverity.CRITICAL,
                    title=tr("alert_offline_title"),
                    message=tr("alert_offline_msg", ip=self.settings.printer_ip),
                    source="Network Check",
                    notifiable=True,
                )
            )
            return alerts

        # 1. EWS LEDM alerts (localize common categories cleanly)
        for a in ews_res.alerts:
            if a.category == "tray_empty":
                bname = tr_bin_name(a.input_bin, a.input_bin)
                a = PrinterAlert(
                    key=a.key,
                    alert_id=a.alert_id,
                    category=a.category,
                    severity=a.severity,
                    title=tr("alert_tray_empty_title", bin=bname),
                    message=tr("alert_tray_empty_msg", bin=bname),
                    input_bin=a.input_bin,
                    source=a.source,
                    notifiable=a.notifiable,
                )
            elif a.category == "roll_empty":
                a = PrinterAlert(
                    key=a.key,
                    alert_id=a.alert_id,
                    category=a.category,
                    severity=a.severity,
                    title=tr("alert_roll_empty_title"),
                    message=tr("alert_roll_empty_msg"),
                    input_bin=a.input_bin,
                    source=a.source,
                    notifiable=a.notifiable,
                )
            elif a.category == "paper_mismatch":
                bname = tr_bin_name(a.input_bin, a.input_bin or "source")
                a = PrinterAlert(
                    key=a.key,
                    alert_id=a.alert_id,
                    category=a.category,
                    severity=a.severity,
                    title=tr("alert_mismatch_title"),
                    message=tr("alert_mismatch_msg", bin=bname),
                    input_bin=a.input_bin,
                    source=a.source,
                    notifiable=a.notifiable,
                )
            add(a)

        # 2. Explicit Paper Roll Empty detection from MediaHandlingDyn.xml (Roll1)
        for src in media_sources:
            if src.is_roll and not src.is_loaded:
                add(
                    PrinterAlert(
                        key="roll_empty:Roll1",
                        alert_id="rollEmpty",
                        category="roll_empty",
                        severity=AlertSeverity.CRITICAL,
                        title=tr("alert_roll_empty_title"),
                        message=tr("alert_roll_empty_msg"),
                        input_bin="Roll1",
                        source=src.source,
                        notifiable=True,
                    )
                )

        # 3. Printer active job in ProcessingError state
        for dj in ews_res.active_jobs:
            if "error" in dj.state.lower():
                add(
                    PrinterAlert(
                        key=f"device_job_error:{dj.job_url}",
                        alert_id="jobProcessingError",
                        category="printer_error",
                        severity=AlertSeverity.ERROR,
                        title=tr("alert_job_error_title"),
                        message=tr("alert_job_error_msg", state=dj.state),
                        source="EWS /Jobs/JobList",
                        notifiable=True,
                    )
                )

        # 4. SNMP cover open / jam / service requested (if not already covered by EWS)
        if snmp_res.ok:
            for cover in snmp_res.open_covers:
                add(
                    PrinterAlert(
                        key=f"snmp:cover_open:{cover}",
                        alert_id="doorOpen",
                        category="printer_error",
                        severity=AlertSeverity.ERROR,
                        title=tr("alert_cover_open_title"),
                        message=tr("alert_cover_open_msg", cover=cover),
                        source="SNMP Printer MIB",
                        notifiable=True,
                    )
                )
            if "jammed" in snmp_res.error_flags and not any("jam" in a.alert_id.lower() for a in alerts):
                add(
                    PrinterAlert(
                        key="snmp:jammed",
                        alert_id="jammed",
                        category="printer_error",
                        severity=AlertSeverity.CRITICAL,
                        title=tr("alert_jam_title"),
                        message=tr("alert_jam_msg"),
                        source="SNMP Printer MIB",
                        notifiable=True,
                    )
                )
            if "serviceRequested" in snmp_res.error_flags:
                add(
                    PrinterAlert(
                        key="snmp:service_requested",
                        alert_id="serviceRequested",
                        category="printer_error",
                        severity=AlertSeverity.CRITICAL,
                        title=tr("alert_service_title"),
                        message=tr("alert_service_msg"),
                        source="SNMP Printer MIB",
                        notifiable=True,
                    )
                )

        # 5. IPP media mismatch reasons if not already in EWS
        if ipp_res.ok:
            for reason in ipp_res.state_reasons:
                rl = reason.lower()
                if "media-needed" in rl or "media-mismatch" in rl or "size-mismatch" in rl:
                    if not any(a.category == "paper_mismatch" for a in alerts):
                        add(
                            PrinterAlert(
                                key=f"ipp:{reason}",
                                alert_id=reason,
                                category="paper_mismatch",
                                severity=AlertSeverity.ERROR,
                                title=tr("alert_mismatch_title"),
                                message=tr("alert_mismatch_msg", bin=reason),
                                source="IPP 2.0",
                                notifiable=True,
                            )
                        )

        # 6. Critically low ink alerts
        for cart in inks:
            if cart.is_critical:
                lvl_txt = f"{cart.level_percent}%" if cart.level_percent is not None else cart.state
                cname = tr_ink_name(cart.color_code, cart.name)
                add(
                    PrinterAlert(
                        key=f"ink_critical:{cart.color_code}",
                        alert_id="inkCritical",
                        category="ink_critical",
                        severity=AlertSeverity.CRITICAL,
                        title=tr("alert_ink_crit_title", color=cname),
                        message=tr(
                            "alert_ink_crit_msg",
                            color=cname,
                            pn=cart.part_number or cart.selectibility or cart.color_code,
                            lvl=lvl_txt,
                        ),
                        marker_color=cname,
                        source=cart.level_source or "Printer",
                        notifiable=True,
                    )
                )

        return alerts

    def _compute_overall_state(
        self,
        online: bool,
        printer_is_printing: bool,
        alerts: list[PrinterAlert],
        ews_res: EwsPollResult,
        snmp_res: SnmpPollResult,
    ) -> tuple[PrinterState, str]:
        if not online:
            return PrinterState.OFFLINE, tr("reason_offline")

        critical_alerts = [
            a for a in alerts if a.severity in (AlertSeverity.CRITICAL, AlertSeverity.ERROR) and a.notifiable
        ]
        if critical_alerts:
            return PrinterState.ERROR, critical_alerts[0].title

        if printer_is_printing:
            if snmp_res.ok and snmp_res.hp_status_text:
                return PrinterState.PRINTING, tr("reason_hw", text=snmp_res.hp_status_text)
            return PrinterState.PRINTING, tr("reason_printing")

        warning_alerts = [
            a for a in alerts if a.severity == AlertSeverity.WARNING and a.notifiable
        ]
        if warning_alerts:
            return PrinterState.WARNING, warning_alerts[0].title

        if ews_res.ok and any(cat.lower() == "ready" for cat in ews_res.status_categories):
            return PrinterState.READY, tr("reason_ready")
        if snmp_res.ok and snmp_res.hr_printer_status == "idle":
            return PrinterState.READY, tr("reason_idle")
        return PrinterState.READY, tr("reason_connected")
