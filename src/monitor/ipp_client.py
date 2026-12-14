"""Pure-Python read-only IPP 2.0 client for HP DesignJet T630.

Queries Get-Printer-Attributes and Get-Jobs over port 631 as a supplemental
status/media/IPP-queue source. Note: Windows jobs sent via WSD ports do not
appear in IPP Get-Jobs; those are tracked via Windows Spooler + EWS/CDM.
"""

from __future__ import annotations

import logging
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

logger = logging.getLogger(__name__)

IPP_PRINTER_STATE_MAP = {
    3: "idle",
    4: "processing",
    5: "stopped",
}


def _encode_ipp(op_id: int, attrs: list[tuple[int, str, Any]], req_id: int = 1) -> bytes:
    buf = bytearray()
    buf += struct.pack(">BBHI", 2, 0, op_id, req_id)
    buf.append(0x01)  # operation-attributes-tag
    for tag, name, val in attrs:
        nb = name.encode("utf-8")
        if isinstance(val, str):
            vb = val.encode("utf-8")
        elif isinstance(val, bytes):
            vb = val
        else:
            vb = str(val).encode("utf-8")
        buf.append(tag)
        buf += struct.pack(">H", len(nb)) + nb
        buf += struct.pack(">H", len(vb)) + vb
    buf.append(0x03)  # end-of-attributes-tag
    return bytes(buf)


def _parse_ipp(data: bytes) -> tuple[int, list[dict[str, Any]]]:
    if len(data) < 8:
        raise ValueError("Truncated IPP response")
    _, _, status, _ = struct.unpack(">BBHI", data[:8])
    pos = 8
    groups: list[dict[str, Any]] = []
    cur_group: Optional[dict[str, Any]] = None
    last_name: Optional[str] = None

    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            cur_group = {"tag": tag, "attrs": {}}
            groups.append(cur_group)
            last_name = None
            continue
        if pos + 2 > len(data):
            break
        nlen = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += 2
        name = data[pos : pos + nlen].decode("utf-8", errors="replace")
        pos += nlen
        if pos + 2 > len(data):
            break
        vlen = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += 2
        raw = data[pos : pos + vlen]
        pos += vlen
        if name:
            last_name = name

        if tag in (0x21, 0x23) and len(raw) == 4:
            val: Any = struct.unpack(">i", raw)[0]
        elif tag == 0x22 and len(raw) == 1:
            val = bool(raw[0])
        elif tag in (0x41, 0x42, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4A):
            val = raw.decode("utf-8", errors="replace")
        else:
            val = raw

        if cur_group is not None and last_name:
            cur_group["attrs"].setdefault(last_name, []).append(val)

    return status, groups


@dataclass
class IppPollResult:
    ok: bool
    latency_ms: int = 0
    error: str = ""
    printer_state: str = ""
    state_reasons: list[str] = field(default_factory=list)
    media_ready: list[str] = field(default_factory=list)
    queued_job_count: int = 0
    uptime_seconds: Optional[int] = None
    ipp_active_jobs: list[dict[str, Any]] = field(default_factory=list)


class IppPrinterClient:
    """Read-only IPP 2.0 client over port 631."""

    def __init__(self, host: str, port: int = 631, timeout: float = 3.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._session = requests.Session()
        self._session.trust_env = False

    def reconfigure(self, host: str) -> None:
        self.host = host

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    @property
    def endpoint_url(self) -> str:
        return f"http://{self.host}:{self.port}/ipp/print"

    def poll(self) -> IppPollResult:
        t0 = time.perf_counter()
        result = IppPollResult(ok=False)
        try:
            req_attrs = [
                (0x47, "attributes-charset", "utf-8"),
                (0x48, "attributes-natural-language", "en"),
                (0x45, "printer-uri", self.endpoint_url),
                (0x44, "requested-attributes", "printer-state"),
                (0x44, "", "printer-state-reasons"),
                (0x44, "", "media-ready"),
                (0x44, "", "queued-job-count"),
                (0x44, "", "printer-up-time"),
            ]
            resp = self._session.post(
                self.endpoint_url,
                data=_encode_ipp(0x000B, req_attrs, req_id=1),
                headers={"Content-Type": "application/ipp"},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            status, groups = _parse_ipp(resp.content)
            if status >= 0x0400:
                raise RuntimeError(f"IPP error status 0x{status:04x}")

            for grp in groups:
                if grp["tag"] != 0x04:  # printer-attributes-tag
                    continue
                attrs = grp["attrs"]
                st_vals = attrs.get("printer-state") or []
                if st_vals and isinstance(st_vals[0], int):
                    result.printer_state = IPP_PRINTER_STATE_MAP.get(st_vals[0], str(st_vals[0]))
                result.state_reasons = [str(r) for r in attrs.get("printer-state-reasons", []) if r != "none"]
                result.media_ready = [str(m) for m in attrs.get("media-ready", [])]
                q_vals = attrs.get("queued-job-count") or []
                if q_vals and isinstance(q_vals[0], int):
                    result.queued_job_count = q_vals[0]
                up_vals = attrs.get("printer-up-time") or []
                if up_vals and isinstance(up_vals[0], int):
                    result.uptime_seconds = up_vals[0]

            # Check for any IPP-submitted active jobs (read-only Get-Jobs)
            jobs_req = [
                (0x47, "attributes-charset", "utf-8"),
                (0x48, "attributes-natural-language", "en"),
                (0x45, "printer-uri", self.endpoint_url),
                (0x44, "which-jobs", "not-completed"),
                (0x44, "requested-attributes", "job-id"),
                (0x44, "", "job-name"),
                (0x44, "", "job-state"),
                (0x44, "", "job-originating-user-name"),
            ]
            jresp = self._session.post(
                self.endpoint_url,
                data=_encode_ipp(0x000A, jobs_req, req_id=2),
                headers={"Content-Type": "application/ipp"},
                timeout=self.timeout,
            )
            if jresp.status_code == 200:
                jst, jgrps = _parse_ipp(jresp.content)
                if jst < 0x0400:
                    for grp in jgrps:
                        if grp["tag"] == 0x02:  # job-attributes-tag
                            a = grp["attrs"]
                            result.ipp_active_jobs.append(
                                {
                                    "job_id": (a.get("job-id") or [None])[0],
                                    "job_name": (a.get("job-name") or [""])[0],
                                    "job_state": (a.get("job-state") or [None])[0],
                                    "user": (a.get("job-originating-user-name") or [""])[0],
                                }
                            )

            result.ok = True
        except Exception as exc:
            result.ok = False
            result.error = str(exc)
        finally:
            result.latency_ms = int((time.perf_counter() - t0) * 1000)

        return result
