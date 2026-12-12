"""HP DesignJet T630 Embedded Web Server (LEDM XML + CDM JSON) client.

All requests are strictly read-only (HTTP GET) and use per-host pinned TLS
verification via LocalCertTrustStore.
"""

from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import requests

from src.models import (
    AlertSeverity,
    InkCartridge,
    MediaSource,
    PrinterAlert,
    PrintheadInfo,
)
from src.monitor.tls_trust import LocalCertTrustStore, PinnedCertificateInfo

logger = logging.getLogger(__name__)

# Friendly media type display names from HP MediaHandlingCap.xml
MEDIA_TYPE_LABELS: dict[str, str] = {
    "plain": "Plain Paper",
    "plainGraphics": "Plain Paper (Graphics)",
    "coated": "Coated Paper",
    "heavyweightCoated": "Heavyweight Coated Paper",
    "HPBrightWhite": "HP Bright White Inkjet Paper",
    "HPUniversalBond": "HP Universal Bond Paper",
    "HPUniversalCoated": "HP Universal Coated Paper",
    "HPUniversalHeavyWeightCoated": "HP Universal Heavyweight Coated",
    "HPCoated": "HP Coated Paper",
    "HPHeavyweightCoated": "HP Heavyweight Coated Paper",
    "HPNaturalTracing": "HP Natural Tracing Paper",
    "genericNaturalTracing": "Natural Tracing Paper",
    "genericNaturalTracing65gsm": "Natural Tracing Paper (65 gsm)",
    "matteFilm": "Matte Film",
    "HPMatteFilm": "HP Matte Film",
    "HPClearFilm": "HP Clear Film",
    "photoGloss": "Photo Gloss Paper",
    "photoSatin": "Photo Satin Paper",
    "blueprint": "Blueprint Paper",
    "transparency": "Transparency Film",
    "adhesivePaper": "Adhesive Paper",
    "HPUniversalAdhesiveVinyl": "HP Universal Adhesive Vinyl",
}

INPUT_BIN_LABELS: dict[str, str] = {
    "Roll1": "Paper Roll (36-in)",
    "Tray1": "Multi-Sheet Tray (A4/A3)",
    "TopFeedTray": "Manual Single-Sheet Feed",
}

INK_COLOR_META: dict[str, tuple[str, str]] = {
    "C": ("Cyan", "#00B8D9"),
    "M": ("Magenta", "#E91E63"),
    "Y": ("Yellow", "#F5B800"),
    "K": ("Black", "#2D3748"),
}

# LEDM StatusCategory / AlertID human-readable mapping (verified against ProductStatusCap.xml)
ALERT_DESCRIPTIONS: dict[str, tuple[str, str, str, AlertSeverity]] = {
    # alert_id: (category, title, default_message, severity)
    "trayEmpty": ("tray_empty", "Paper Tray Empty", "Paper tray is empty.", AlertSeverity.WARNING),
    "trayEmptyOrOpen": ("tray_empty", "Paper Tray Empty or Open", "Paper tray is empty or open.", AlertSeverity.WARNING),
    "trayOpen": ("printer_error", "Paper Tray Open", "Paper tray is open.", AlertSeverity.WARNING),
    "sizeMismatchInTray": ("paper_mismatch", "Paper Size / Type Mismatch", "Loaded paper does not match the print job settings.", AlertSeverity.ERROR),
    "mediaMismatch": ("paper_mismatch", "Paper Mismatch", "Loaded media does not match the print job requirements.", AlertSeverity.ERROR),
    "mediaSizeMismatch": ("paper_mismatch", "Paper Size Mismatch", "Loaded paper size does not match the requested job size.", AlertSeverity.ERROR),
    "mediaTypeMismatch": ("paper_mismatch", "Paper Type Mismatch", "Loaded paper type does not match the requested job type.", AlertSeverity.ERROR),
    "carriageJam": ("printer_error", "Carriage Jam", "Printhead carriage is jammed. Check the printer.", AlertSeverity.CRITICAL),
    "jamInPrinter": ("printer_error", "Paper Jam", "Paper jam detected inside the plotter.", AlertSeverity.CRITICAL),
    "closeDoorOrCover": ("printer_error", "Cover or Door Open", "A printer cover or access door is open.", AlertSeverity.ERROR),
    "inSafeStopMode": ("printer_error", "Printer in Safe Stop Mode", "Printer entered safe stop mode due to a hardware error.", AlertSeverity.CRITICAL),
    "cartridgeMissing": ("printer_error", "Ink Cartridge Missing", "An ink cartridge is missing or not seated properly.", AlertSeverity.CRITICAL),
    "cartridgeFailure": ("printer_error", "Ink Cartridge Failure", "An ink cartridge has failed and must be replaced.", AlertSeverity.CRITICAL),
    "incompatibleConsumable": ("printer_error", "Incompatible Cartridge", "An incompatible ink cartridge was detected.", AlertSeverity.ERROR),
    "inkTooLowToPrime": ("ink_critical", "Ink Too Low to Prime", "Ink level is too low to prime the printhead.", AlertSeverity.CRITICAL),
    "cartridgeLow": ("ink_critical", "Ink Cartridge Low", "An ink cartridge is running low.", AlertSeverity.WARNING),
    "shuttingDown": ("printer_error", "Printer Shutting Down", "The printer is shutting down.", AlertSeverity.WARNING),
    "cutterNearEndOfLife": ("printer_error", "Cutter Near End of Life", "Paper cutter is nearing end of service life.", AlertSeverity.WARNING),
    "carriageSubsystemNearEndOfLife": ("printer_error", "Carriage Maintenance Warning", "Carriage subsystem is nearing end of service life.", AlertSeverity.WARNING),
    "improperShutdown": ("info", "Improper Shutdown", "Printer was previously powered off improperly.", AlertSeverity.INFO),
    "genuineHP": ("info", "Genuine HP Cartridge", "Genuine HP ink cartridge installed.", AlertSeverity.INFO),
}


@dataclass
class ActiveDeviceJob:
    job_url: str
    category: str
    state: str  # "Processing", "ProcessingError", etc.
    state_update: str = ""


@dataclass
class CdmJobEvent:
    sequence_number: int
    job_state: str  # "completed", "cancelled", "failed", "aborted", etc.
    created_at: Optional[datetime]
    processing_at: Optional[datetime]
    completed_at: Optional[datetime]
    sheet_count: int
    user_name: str
    media_input_id: str
    media_type: str
    print_quality: str
    ink_used_ml: Optional[float]
    roll_width_mm: Optional[int] = None
    roll_length_mm: Optional[int] = None


@dataclass
class EwsPollResult:
    ok: bool
    latency_ms: int = 0
    error: str = ""
    tls_fingerprint: str = ""
    tls_trusted: bool = False
    model_name: str = ""
    serial_number: str = ""
    product_number: str = ""
    firmware_version: str = ""
    status_categories: list[str] = field(default_factory=list)
    status_localized: list[str] = field(default_factory=list)
    alerts: list[PrinterAlert] = field(default_factory=list)
    media_sources: list[MediaSource] = field(default_factory=list)
    inks: list[InkCartridge] = field(default_factory=list)
    printhead: Optional[PrintheadInfo] = None
    active_jobs: list[ActiveDeviceJob] = field(default_factory=list)
    cdm_job_events: list[CdmJobEvent] = field(default_factory=list)


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_text(elem: ET.Element, local_name: str) -> str:
    for child in elem.iter():
        if _strip_ns(child.tag) == local_name and child.text:
            return child.text.strip()
    return ""


def _parse_iso_utc(raw: str) -> Optional[datetime]:
    if not raw:
        return None
    try:
        cleaned = raw.strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone()
    except Exception:
        return None


def parse_product_config_xml(xml_text: str) -> dict[str, str]:
    root = ET.fromstring(xml_text)
    info = {
        "model_name": "",
        "serial_number": "",
        "product_number": "",
        "firmware_version": "",
    }
    for elem in root.iter():
        tag = _strip_ns(elem.tag)
        if tag == "ProductInformation":
            info["model_name"] = _find_text(elem, "MakeAndModel")
            info["serial_number"] = _find_text(elem, "SerialNumber")
            info["product_number"] = _find_text(elem, "ProductNumber")
            for child in elem:
                if _strip_ns(child.tag) == "Version":
                    info["firmware_version"] = _find_text(child, "Revision")
            break
    return info


def parse_product_status_xml(xml_text: str) -> tuple[list[str], list[str], list[PrinterAlert]]:
    root = ET.fromstring(xml_text)
    categories: list[str] = []
    localized: list[str] = []
    alerts: list[PrinterAlert] = []

    for elem in root:
        tag = _strip_ns(elem.tag)
        if tag == "Status":
            cat = _find_text(elem, "StatusCategory")
            loc = _find_text(elem, "LocString")
            if cat:
                categories.append(cat)
            if loc:
                localized.append(loc)
        elif tag == "AlertTable":
            for alert_el in elem:
                if _strip_ns(alert_el.tag) != "Alert":
                    continue
                alert_id = _find_text(alert_el, "ProductStatusAlertID")
                raw_sev = _find_text(alert_el, "Severity")
                input_bin = _find_text(alert_el, "AlertDetailsInputBin")
                marker_color = _find_text(alert_el, "AlertDetailsMarkerColor")
                expected_media = _find_text(alert_el, "AlertDetailsExpectedMediaType")
                actual_media = _find_text(alert_el, "AlertDetailsMediaType")

                if not alert_id:
                    continue

                # Skip purely informational genuine-cartridge acknowledgments from alerts list
                if alert_id == "genuineHP" and raw_sev.lower() == "info":
                    continue

                cat_key, title, default_msg, default_sev = ALERT_DESCRIPTIONS.get(
                    alert_id,
                    (
                        "printer_error",
                        alert_id,
                        f"Printer reported status: {alert_id}",
                        AlertSeverity.WARNING,
                    ),
                )

                sev = default_sev
                if raw_sev.lower() == "critical":
                    sev = AlertSeverity.CRITICAL
                elif raw_sev.lower() == "error":
                    sev = AlertSeverity.ERROR
                elif raw_sev.lower() == "warning" and sev == AlertSeverity.INFO:
                    sev = AlertSeverity.WARNING

                # Critical distinction verified on live T630:
                # trayEmpty on Tray1 (A4 sheet tray) != Roll1 empty!
                notifiable = True
                if alert_id in ("trayEmpty", "trayEmptyOrOpen"):
                    bin_label = INPUT_BIN_LABELS.get(input_bin, input_bin or "Paper source")
                    if input_bin == "Roll1":
                        cat_key = "roll_empty"
                        title = "Paper Roll Empty"
                        msg = "The 36-inch paper roll (Roll1) is empty or unloaded."
                        sev = AlertSeverity.CRITICAL
                    else:
                        cat_key = "tray_empty"
                        title = f"{bin_label} Empty"
                        msg = f"{bin_label} has no paper loaded."
                        # Don't spam desktop notifications for unused A4 tray when printing on roll
                        notifiable = False
                elif "mismatch" in alert_id.lower():
                    cat_key = "paper_mismatch"
                    bin_label = INPUT_BIN_LABELS.get(input_bin, input_bin or "active source")
                    exp_label = MEDIA_TYPE_LABELS.get(expected_media, expected_media)
                    act_label = MEDIA_TYPE_LABELS.get(actual_media, actual_media)
                    if exp_label and act_label and exp_label != act_label:
                        msg = f"Paper mismatch in {bin_label}: expected {exp_label}, loaded {act_label}."
                    else:
                        msg = f"Paper size or type mismatch detected in {bin_label}."
                elif marker_color:
                    msg = f"{default_msg} ({marker_color} cartridge)"
                else:
                    msg = default_msg

                dedup_key = f"ews:{alert_id}:{input_bin or marker_color or 'device'}"
                alerts.append(
                    PrinterAlert(
                        key=dedup_key,
                        alert_id=alert_id,
                        category=cat_key,
                        severity=sev,
                        title=title,
                        message=msg,
                        input_bin=input_bin,
                        marker_color=marker_color,
                        source="EWS LEDM",
                        notifiable=notifiable,
                    )
                )

    return categories, localized, alerts


def parse_media_handling_xml(xml_text: str) -> list[MediaSource]:
    """Parse /DevMgmt/MediaHandlingDyn.xml.

    Verified against HP's own /DataObjects/MediaHandlingDO.js on T630 firmware:
    TrayState == 'engaged' indicates loaded/ready media; 'installed', 'missing',
    'error', or 'notEngaged' indicate unloaded/empty media.
    """
    root = ET.fromstring(xml_text)
    sources: list[MediaSource] = []
    for elem in root:
        if _strip_ns(elem.tag) != "InputTray":
            continue
        bin_id = _find_text(elem, "InputBin")
        tray_state = _find_text(elem, "TrayState").lower()
        media_state = _find_text(elem, "MediaState").lower()
        raw_media_type = _find_text(elem, "MediaType")
        size_name = _find_text(elem, "MediaSizeName")

        width_mm: Optional[int] = None
        length_mm: Optional[int] = None
        for child in elem:
            if _strip_ns(child.tag) == "MediaSizeDimensions":
                w = _find_text(child, "Width")
                l = _find_text(child, "Length")
                if w.isdigit():
                    width_mm = int(w)
                if l.isdigit():
                    length_mm = int(l)

        is_roll = bin_id == "Roll1"
        # HP EWS MediaHandlingDO.js: TrayState == 'engaged' => loaded/ready
        is_loaded = (tray_state == "engaged") or (media_state == "present")

        display_name = INPUT_BIN_LABELS.get(bin_id, bin_id or "Unknown Source")
        media_label = MEDIA_TYPE_LABELS.get(raw_media_type, raw_media_type or "Unknown")

        sources.append(
            MediaSource(
                bin_id=bin_id,
                display_name=display_name,
                is_roll=is_roll,
                is_loaded=is_loaded,
                tray_state=tray_state or "unknown",
                media_type=media_label,
                width_mm=width_mm,
                length_mm=length_mm,
                size_name=size_name,
                source="EWS LEDM",
            )
        )
    # Sort so Roll1 always appears first
    sources.sort(key=lambda m: (0 if m.is_roll else 1, m.bin_id))
    return sources


def parse_consumables_xml(
    xml_text: str, low_threshold: int = 15, critical_threshold: int = 8
) -> tuple[list[InkCartridge], Optional[PrintheadInfo]]:
    root = ET.fromstring(xml_text)
    inks: list[InkCartridge] = []
    printhead: Optional[PrintheadInfo] = None

    for elem in root.iter():
        if _strip_ns(elem.tag) != "ConsumableInfo":
            continue
        ctype = _find_text(elem, "ConsumableTypeEnum").lower()
        if ctype == "printhead":
            printhead = PrintheadInfo(
                product_number=_find_text(elem, "ProductNumber"),
                state=_find_text(elem, "ConsumableState") or "ok",
                warranty_status=_find_text(elem, "WarrantyStatus"),
                install_date=_find_text(elem, "Date"),
            )
            continue

        if ctype != "ink":
            continue

        label_code = _find_text(elem, "ConsumableLabelCode").upper()
        if label_code not in INK_COLOR_META:
            continue

        name, hex_color = INK_COLOR_META[label_code]
        pct_str = _find_text(elem, "ConsumablePercentageLevelRemaining")
        level_pct = int(pct_str) if pct_str.isdigit() else None

        max_cap_str = _find_text(elem, "MaxCapacity")
        unit = _find_text(elem, "Unit")
        cap_ml: Optional[float] = None
        if max_cap_str.isdigit():
            val = int(max_cap_str)
            cap_ml = round(val / 10.0, 1) if "tenthsOfMilliliters" in unit else float(val)

        raw_state = _find_text(elem, "ConsumableState") or "ok"
        measured_state = _find_text(elem, "MeasuredQuantityState")
        if measured_state and measured_state.lower() != "ok":
            state = measured_state
        elif raw_state.lower() in ("newgenuinehp", "usedgenuinehp", "ok"):
            state = "ok"
        else:
            state = raw_state

        is_genuine: Optional[bool] = None
        if "genuine" in raw_state.lower():
            is_genuine = True
        elif "nonhp" in raw_state.lower() or "refilled" in raw_state.lower():
            is_genuine = False

        inks.append(
            InkCartridge(
                color_code=label_code,
                name=name,
                hex_color=hex_color,
                level_percent=level_pct,
                level_source="EWS (10% steps)",
                part_number=_find_text(elem, "ProductNumber"),
                selectibility=_find_text(elem, "ConsumableSelectibilityNumber"),
                capacity_ml=cap_ml,
                state=state,
                expiration_date=_find_text(elem, "ExpirationDate"),
                is_genuine=is_genuine,
                low_threshold=low_threshold,
                critical_threshold=critical_threshold,
            )
        )

    order = {"C": 0, "M": 1, "Y": 2, "K": 3}
    inks.sort(key=lambda c: order.get(c.color_code, 9))
    return inks, printhead


def parse_job_list_xml(xml_text: str) -> list[ActiveDeviceJob]:
    root = ET.fromstring(xml_text)
    jobs: list[ActiveDeviceJob] = []
    for elem in root:
        if _strip_ns(elem.tag) != "Job":
            continue
        jobs.append(
            ActiveDeviceJob(
                job_url=_find_text(elem, "JobUrl"),
                category=_find_text(elem, "JobCategory"),
                state=_find_text(elem, "JobState"),
                state_update=_find_text(elem, "JobStateUpdate"),
            )
        )
    return jobs


def parse_cdm_job_events(payload: dict) -> list[CdmJobEvent]:
    events: list[CdmJobEvent] = []
    for ev in payload.get("events", []):
        seq = ev.get("sequenceNumber")
        if seq is None:
            continue
        jd = ev.get("eventDetail", {}).get("jobData", {})
        if not jd:
            continue
        print_info = jd.get("printInfo", {}) or {}
        client_info = jd.get("clientInfo", {}) or {}

        ink_ml: Optional[float] = None
        marking = print_info.get("markingAgentUsed") or []
        total_nl = 0
        for m in marking:
            amt = (m.get("amountUsed") or {}).get("amount")
            unit = (m.get("amountUsed") or {}).get("unit", "")
            if isinstance(amt, (int, float)):
                if unit == "nanoliter":
                    total_nl += amt
        if total_nl > 0:
            ink_ml = round(total_nl / 1_000_000.0, 2)

        raw_media = print_info.get("mediaType", "")
        media_label = MEDIA_TYPE_LABELS.get(raw_media, raw_media)

        events.append(
            CdmJobEvent(
                sequence_number=int(seq),
                job_state=str(jd.get("jobState", "unknown")).lower(),
                created_at=_parse_iso_utc(jd.get("createdAt", "")),
                processing_at=_parse_iso_utc(jd.get("processingAt", "")),
                completed_at=_parse_iso_utc(jd.get("completedAt", "")),
                sheet_count=int(jd.get("sheetCount") or 0),
                user_name=str(client_info.get("userName", "")),
                media_input_id=str(print_info.get("mediaInputId", "")),
                media_type=media_label,
                print_quality=str(print_info.get("printQuality", "")),
                ink_used_ml=ink_ml,
                roll_width_mm=print_info.get("rollJobWidth"),
                roll_length_mm=print_info.get("rollJobLength"),
            )
        )
    events.sort(key=lambda e: e.sequence_number)
    return events


class HpEwsClient:
    """Read-only HTTPS client for HP DesignJet T630 LEDM XML and CDM JSON endpoints."""

    def __init__(
        self,
        host: str,
        trust_store: Optional[LocalCertTrustStore] = None,
        allow_self_signed_pin: bool = True,
        timeout: float = 4.0,
    ):
        self.host = host
        self.trust_store = trust_store or LocalCertTrustStore()
        self.allow_self_signed_pin = allow_self_signed_pin
        self.timeout = timeout
        self._session: Optional[requests.Session] = None
        self._pin: Optional[PinnedCertificateInfo] = None
        self._cached_product_info: dict[str, str] = {}

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None

    def reconfigure(self, host: str, allow_self_signed_pin: bool) -> None:
        if host != self.host or allow_self_signed_pin != self.allow_self_signed_pin:
            self.close()
            self.host = host
            self.allow_self_signed_pin = allow_self_signed_pin
            self._pin = None
            self._cached_product_info = {}

    def _ensure_session(self) -> requests.Session:
        if self._session is None:
            self._session, self._pin = self.trust_store.build_pinned_session(
                self.host,
                allow_self_signed_pin=self.allow_self_signed_pin,
                timeout=self.timeout,
            )
        return self._session

    def _get(self, path: str) -> requests.Response:
        session = self._ensure_session()
        url = f"https://{self.host}{path}"
        resp = session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp

    def poll(self, low_threshold: int = 15, critical_threshold: int = 8) -> EwsPollResult:
        t0 = time.perf_counter()
        result = EwsPollResult(ok=False)
        try:
            # 1. Product Status (primary liveness + alerts)
            status_resp = self._get("/DevMgmt/ProductStatusDyn.xml")
            cats, locs, alerts = parse_product_status_xml(status_resp.text)
            result.status_categories = cats
            result.status_localized = locs
            result.alerts = alerts

            # 2. Product Config (cached once per connection)
            if not self._cached_product_info:
                try:
                    cfg_resp = self._get("/DevMgmt/ProductConfigDyn.xml")
                    self._cached_product_info = parse_product_config_xml(cfg_resp.text)
                except Exception as exc:
                    logger.debug("ProductConfigDyn fetch failed: %s", exc)
            result.model_name = self._cached_product_info.get("model_name", "")
            result.serial_number = self._cached_product_info.get("serial_number", "")
            result.product_number = self._cached_product_info.get("product_number", "")
            result.firmware_version = self._cached_product_info.get("firmware_version", "")

            # 3. Media Handling (Paper roll & trays)
            try:
                media_resp = self._get("/DevMgmt/MediaHandlingDyn.xml")
                result.media_sources = parse_media_handling_xml(media_resp.text)
            except Exception as exc:
                logger.debug("MediaHandlingDyn fetch failed: %s", exc)

            # 4. Consumables (Ink metadata + 10%-step fallback levels + printhead)
            try:
                cons_resp = self._get("/DevMgmt/ConsumableConfigDyn.xml")
                inks, ph = parse_consumables_xml(
                    cons_resp.text,
                    low_threshold=low_threshold,
                    critical_threshold=critical_threshold,
                )
                result.inks = inks
                result.printhead = ph
            except Exception as exc:
                logger.debug("ConsumableConfigDyn fetch failed: %s", exc)

            # 5. Live active printer-side job(s)
            try:
                jobs_resp = self._get("/Jobs/JobList")
                result.active_jobs = parse_job_list_xml(jobs_resp.text)
            except Exception as exc:
                logger.debug("/Jobs/JobList fetch failed: %s", exc)

            # 6. Authoritative hardware job telemetry history (last 20 jobs)
            try:
                cdm_resp = self._get("/cdm/telemetry/v1/eventing/events/jobStatus")
                result.cdm_job_events = parse_cdm_job_events(cdm_resp.json())
            except Exception as exc:
                logger.debug("CDM jobStatus telemetry fetch failed: %s", exc)

            result.ok = True
            if self._pin:
                result.tls_fingerprint = self._pin.sha256_hex
                result.tls_trusted = True
        except Exception as exc:
            result.ok = False
            result.error = str(exc)
            # Reset session so next poll cleanly reconnects if network dropped
            self.close()
        finally:
            result.latency_ms = int((time.perf_counter() - t0) * 1000)

        return result
