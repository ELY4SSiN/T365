"""Read-only Windows Print Spooler client using win32print.

Strictly read-only: never submits, pauses, resumes, restarts, or cancels print jobs.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from src.models import JobStatus

logger = logging.getLogger(__name__)


def _load_win32print():
    """Import win32print reliably in both normal Python and PyInstaller frozen EXEs."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = sys._MEIPASS  # type: ignore[attr-defined]
        for sub in ("win32", os.path.join("win32", "lib"), "pywin32_system32"):
            candidate = os.path.join(meipass, sub)
            if os.path.isdir(candidate):
                if candidate not in sys.path:
                    sys.path.insert(0, candidate)
                if hasattr(os, "add_dll_directory"):
                    try:
                        os.add_dll_directory(candidate)
                    except OSError:
                        pass
    try:
        import pywintypes  # noqa: F401
        import win32timezone  # noqa: F401  # Required by win32print.EnumJobs for Submitted datetime
        import win32print as _w32p

        return _w32p, ""
    except Exception as exc:
        logger.error("Failed to import win32print: %s", exc)
        return None, str(exc)


win32print, _WIN32PRINT_IMPORT_ERROR = _load_win32print()


# Standard Win32 JOB_STATUS bitmasks (from WinSpool.h)
JOB_STATUS_PAUSED = 0x00000001
JOB_STATUS_ERROR = 0x00000002
JOB_STATUS_DELETING = 0x00000004
JOB_STATUS_SPOOLING = 0x00000008
JOB_STATUS_PRINTING = 0x00000010
JOB_STATUS_OFFLINE = 0x00000020
JOB_STATUS_PAPEROUT = 0x00000040
JOB_STATUS_PRINTED = 0x00000080
JOB_STATUS_DELETED = 0x00000100
JOB_STATUS_BLOCKED_DEVQ = 0x00000200
JOB_STATUS_USER_INTERVENTION = 0x00000400
JOB_STATUS_RESTART = 0x00000800
JOB_STATUS_COMPLETE = 0x00001000
JOB_STATUS_RETAINED = 0x00002000
JOB_STATUS_RENDERING_LOCALLY = 0x00004000

PRINTER_STATUS_PAUSED = 0x00000001
PRINTER_STATUS_ERROR = 0x00000002
PRINTER_STATUS_PAPER_JAM = 0x00000008
PRINTER_STATUS_PAPER_OUT = 0x00000010
PRINTER_STATUS_PAPER_PROBLEM = 0x00000040
PRINTER_STATUS_OFFLINE = 0x00000080
PRINTER_STATUS_PRINTING = 0x00000400
PRINTER_STATUS_USER_INTERVENTION = 0x00100000
PRINTER_STATUS_DOOR_OPEN = 0x00400000


@dataclass
class SpoolerJob:
    job_id: int
    document: str
    display_filename: str
    folder_path: str
    user_name: str
    status_mask: int
    status_text: str
    mapped_status: JobStatus
    submitted_at: Optional[datetime]
    pages_printed: int
    total_pages: int
    size_bytes: int
    position: int
    copies: int = 1
    paper_form: str = ""
    paper_width_mm: Optional[float] = None
    paper_length_mm: Optional[float] = None
    orientation: str = ""
    color_mode: str = ""
    resolution: str = ""
    datatype: str = ""


@dataclass
class SpoolerPollResult:
    ok: bool
    latency_ms: int = 0
    error: str = ""
    printer_name: str = ""
    port_name: str = ""
    driver_name: str = ""
    printer_status_mask: int = 0
    printer_status_flags: list[str] = field(default_factory=list)
    jobs: list[SpoolerJob] = field(default_factory=list)


def list_windows_printers() -> list[str]:
    if win32print is None:
        return []
    try:
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        printers = win32print.EnumPrinters(flags, None, 2)
        return [p["pPrinterName"] for p in printers if p.get("pPrinterName")]
    except Exception as exc:
        logger.warning("Failed to enumerate Windows printers: %s", exc)
        return []


def auto_detect_t630_printer(target_ip: str = "", target_hostname: str = "") -> str:
    """Find the installed local Windows printer queue for the user's HP DesignJet T630."""
    if win32print is None:
        return ""
    try:
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        printers = win32print.EnumPrinters(flags, None, 2)
        # Priority 1: Explicit T630 match (24-in or 36-in, any Windows printer name/driver)
        for p in printers:
            name = p.get("pPrinterName", "")
            driver = p.get("pDriverName", "")
            if "T630" in name.upper() or "T630" in driver.upper():
                return name
        # Priority 2: Matches discovered printer hostname (e.g. HPFF0A81)
        if target_hostname:
            th = target_hostname.upper()
            for p in printers:
                name = str(p.get("pPrinterName", ""))
                port = str(p.get("pPortName", ""))
                if th in name.upper() or th in port.upper():
                    return name
        # Priority 3: Standard TCP/IP port matches printer IP
        if target_ip:
            for p in printers:
                if target_ip in str(p.get("pPortName", "")):
                    return p.get("pPrinterName", "")
        # Priority 4: Any HP DesignJet (name or driver)
        for p in printers:
            name = p.get("pPrinterName", "")
            driver = p.get("pDriverName", "")
            if "DESIGNJET" in name.upper() or "DESIGNJET" in driver.upper():
                return name
    except Exception as exc:
        logger.warning("Auto-detect Windows printer failed: %s", exc)
    return ""


def clean_document_name(raw_doc: str) -> str:
    """Make AutoCAD full-path spooler names clean and readable while keeping full path in detail."""
    doc = (raw_doc or "").strip()
    if not doc:
        return "Untitled Print Job"
    # AutoCAD often puts full Windows paths like C:\Users\...\ALIMENTATION\-Plans...
    if "\\" in doc or "/" in doc:
        base = os.path.basename(doc.rstrip("\\/"))
        if base:
            return base
    return doc


def extract_folder_path(raw_doc: str) -> str:
    doc = (raw_doc or "").strip()
    if "\\" in doc or "/" in doc:
        return os.path.dirname(doc.rstrip("\\/"))
    return ""


def _extract_devmode_details(dm) -> dict:
    """Safely extract paper size, copies, orientation, color, and DPI from PyDEVMODEW."""
    out = {
        "copies": 1,
        "paper_form": "",
        "paper_width_mm": None,
        "paper_length_mm": None,
        "orientation": "",
        "color_mode": "",
        "resolution": "",
    }
    if dm is None:
        return out
    try:
        copies = getattr(dm, "Copies", None)
        if isinstance(copies, int) and 1 <= copies <= 9999:
            out["copies"] = copies

        form = getattr(dm, "FormName", "")
        if form:
            out["paper_form"] = str(form).strip("\x00 ").strip()

        # Win32 DEVMODE PaperWidth / PaperLength are in tenths of a millimeter
        pw = getattr(dm, "PaperWidth", None)
        pl = getattr(dm, "PaperLength", None)
        if isinstance(pw, int) and pw > 0:
            out["paper_width_mm"] = round(pw / 10.0, 1)
        if isinstance(pl, int) and pl > 0:
            out["paper_length_mm"] = round(pl / 10.0, 1)

        orient = getattr(dm, "Orientation", None)
        if orient == 1:
            out["orientation"] = "Portrait"
        elif orient == 2:
            out["orientation"] = "Landscape"

        color = getattr(dm, "Color", None)
        if color == 1:
            out["color_mode"] = "Monochrome"
        elif color == 2:
            out["color_mode"] = "Color"

        pq = getattr(dm, "PrintQuality", None)
        yres = getattr(dm, "YResolution", None)
        if isinstance(pq, int):
            if pq > 0:
                if isinstance(yres, int) and yres > 0 and yres != pq:
                    out["resolution"] = f"{pq} × {yres} DPI"
                else:
                    out["resolution"] = f"{pq} DPI"
            else:
                q_map = {-1: "Draft", -2: "Low", -3: "Medium", -4: "High"}
                out["resolution"] = q_map.get(pq, "")
    except Exception as exc:
        logger.debug("Could not inspect job DEVMODE: %s", exc)
    return out


def decode_job_status(mask: int, raw_status: Optional[str]) -> tuple[JobStatus, str]:
    flags: list[str] = []
    if mask & JOB_STATUS_ERROR:
        flags.append("Error")
    if mask & JOB_STATUS_PAPEROUT:
        flags.append("Paper Out")
    if mask & JOB_STATUS_OFFLINE:
        flags.append("Offline")
    if mask & JOB_STATUS_USER_INTERVENTION:
        flags.append("User Intervention")
    if mask & JOB_STATUS_BLOCKED_DEVQ:
        flags.append("Blocked")
    if mask & JOB_STATUS_DELETING:
        flags.append("Cancelling")
    if mask & JOB_STATUS_DELETED:
        flags.append("Cancelled")
    if mask & JOB_STATUS_PAUSED:
        flags.append("Paused")
    if mask & JOB_STATUS_PRINTING:
        flags.append("Printing")
    if mask & JOB_STATUS_SPOOLING:
        flags.append("Spooling")
    if mask & JOB_STATUS_PRINTED:
        flags.append("Sent")
    if mask & JOB_STATUS_COMPLETE:
        flags.append("Spooler Complete")
    if mask & JOB_STATUS_RETAINED:
        flags.append("Retained")

    if raw_status:
        flags.append(raw_status)

    # Priority mapping (error/cancel/paused take precedence over printing/waiting)
    if mask & (JOB_STATUS_DELETING | JOB_STATUS_DELETED):
        mapped = JobStatus.CANCELLED
    elif mask & (JOB_STATUS_ERROR | JOB_STATUS_PAPEROUT | JOB_STATUS_OFFLINE | JOB_STATUS_USER_INTERVENTION | JOB_STATUS_BLOCKED_DEVQ):
        mapped = JobStatus.FAILED
    elif mask & JOB_STATUS_PAUSED:
        mapped = JobStatus.PAUSED
    elif mask & JOB_STATUS_PRINTING:
        mapped = JobStatus.PRINTING
    elif mask & (JOB_STATUS_PRINTED | JOB_STATUS_COMPLETE):
        # Do NOT mark as PRINTED solely from Windows spooler flag — verify against printer hardware!
        mapped = JobStatus.VERIFYING
    else:
        mapped = JobStatus.WAITING

    detail = ", ".join(flags) if flags else "Queued"
    return mapped, detail


def _decode_printer_status_flags(mask: int) -> list[str]:
    pairs = [
        (PRINTER_STATUS_PAUSED, "Paused"),
        (PRINTER_STATUS_ERROR, "Error"),
        (PRINTER_STATUS_PAPER_JAM, "Paper Jam"),
        (PRINTER_STATUS_PAPER_OUT, "Paper Out"),
        (PRINTER_STATUS_PAPER_PROBLEM, "Paper Problem"),
        (PRINTER_STATUS_OFFLINE, "Offline"),
        (PRINTER_STATUS_PRINTING, "Printing"),
        (PRINTER_STATUS_USER_INTERVENTION, "User Intervention"),
        (PRINTER_STATUS_DOOR_OPEN, "Door Open"),
    ]
    return [label for bit, label in pairs if mask & bit]


def _convert_pywintypes_dt(dt_val) -> Optional[datetime]:
    if dt_val is None:
        return None
    try:
        # pywintypes.datetime is UTC (SYSTEMTIME from spooler)
        if hasattr(dt_val, "tzinfo") and dt_val.tzinfo is not None:
            return datetime.fromtimestamp(dt_val.timestamp()).astimezone()
        return datetime(
            dt_val.year,
            dt_val.month,
            dt_val.day,
            dt_val.hour,
            dt_val.minute,
            dt_val.second,
            tzinfo=timezone.utc,
        ).astimezone()
    except Exception:
        return None


class WindowsSpoolerClient:
    """Read-only Windows print spooler observer."""

    def __init__(self, printer_name: str = "", target_ip: str = "", target_hostname: str = ""):
        self.configured_name = printer_name
        self.target_ip = target_ip
        self.target_hostname = target_hostname
        self._resolved_name = printer_name

    def reconfigure(self, printer_name: str, target_ip: str, target_hostname: str = "") -> None:
        self.configured_name = printer_name
        self.target_ip = target_ip
        if target_hostname:
            self.target_hostname = target_hostname
        self._resolved_name = printer_name

    def resolve_printer_name(self) -> str:
        if self.configured_name:
            self._resolved_name = self.configured_name
            return self._resolved_name
        if not self._resolved_name:
            self._resolved_name = auto_detect_t630_printer(self.target_ip, self.target_hostname)
        return self._resolved_name

    def poll(self) -> SpoolerPollResult:
        t0 = time.perf_counter()
        result = SpoolerPollResult(ok=False)
        if win32print is None:
            result.error = f"win32print unavailable: {_WIN32PRINT_IMPORT_ERROR or 'pywin32 not installed'}"
            return result

        pname = self.resolve_printer_name()
        if not pname:
            result.error = "HP DesignJet T630 Windows printer queue not found"
            result.latency_ms = int((time.perf_counter() - t0) * 1000)
            return result

        handle = None
        try:
            handle = win32print.OpenPrinter(pname)
            pinfo = win32print.GetPrinter(handle, 2)
            result.printer_name = pinfo.get("pPrinterName", pname)
            result.port_name = pinfo.get("pPortName", "")
            result.driver_name = pinfo.get("pDriverName", "")
            result.printer_status_mask = int(pinfo.get("Status", 0))
            result.printer_status_flags = _decode_printer_status_flags(result.printer_status_mask)

            raw_jobs = win32print.EnumJobs(handle, 0, 200, 2) or []
            for j in raw_jobs:
                mask = int(j.get("Status", 0))
                raw_status = j.get("pStatus")
                mapped, detail = decode_job_status(mask, raw_status)
                doc = str(j.get("pDocument") or "")
                dm_info = _extract_devmode_details(j.get("pDevMode"))
                result.jobs.append(
                    SpoolerJob(
                        job_id=int(j.get("JobId", 0)),
                        document=doc,
                        display_filename=clean_document_name(doc),
                        folder_path=extract_folder_path(doc),
                        user_name=str(j.get("pUserName") or ""),
                        status_mask=mask,
                        status_text=detail,
                        mapped_status=mapped,
                        submitted_at=_convert_pywintypes_dt(j.get("Submitted")),
                        pages_printed=int(j.get("PagesPrinted") or 0),
                        total_pages=int(j.get("TotalPages") or 0),
                        size_bytes=int(j.get("Size") or 0),
                        position=int(j.get("Position") or 0),
                        copies=dm_info["copies"],
                        paper_form=dm_info["paper_form"],
                        paper_width_mm=dm_info["paper_width_mm"],
                        paper_length_mm=dm_info["paper_length_mm"],
                        orientation=dm_info["orientation"],
                        color_mode=dm_info["color_mode"],
                        resolution=dm_info["resolution"],
                        datatype=str(j.get("pDatatype") or ""),
                    )
                )
            result.jobs.sort(key=lambda x: (x.position, x.job_id))
            result.ok = True
        except Exception as exc:
            result.ok = False
            result.error = str(exc)
            # Clear cached auto-detected name in case queue was renamed
            if not self.configured_name:
                self._resolved_name = ""
        finally:
            if handle is not None:
                try:
                    win32print.ClosePrinter(handle)
                except Exception:
                    pass
            result.latency_ms = int((time.perf_counter() - t0) * 1000)

        return result
