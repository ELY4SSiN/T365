"""Pure-Python SNMP v2c read-only client for HP DesignJet T630.

Avoids heavy external SNMP MIB packages (which can be fragile in PyInstaller builds)
while querying standard RFC 2790 (Host Resources MIB), RFC 3805 (Printer MIB),
and HP JetDirect OIDs verified live on the T630.
"""

from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Verified live OIDs on HP DesignJet T630 36-in
OID_HR_DEVICE_STATUS = "1.3.6.1.2.1.25.3.2.1.5.1"
OID_HR_PRINTER_STATUS = "1.3.6.1.2.1.25.3.5.1.1.1"
OID_HR_ERROR_STATE = "1.3.6.1.2.1.25.3.5.1.2.1"
OID_PRT_GENERAL_SERIAL = "1.3.6.1.2.1.43.5.1.1.17.1"
OID_PRT_GENERAL_NAME = "1.3.6.1.2.1.43.5.1.1.16.1"
OID_PRT_MARKER_LIFE_COUNT = "1.3.6.1.2.1.43.10.2.1.4.1.1"
OID_HP_JD_STATUS_TEXT = "1.3.6.1.4.1.11.2.3.9.1.1.3.0"

OID_PREFIX_COVERS = "1.3.6.1.2.1.43.6.1.1"
OID_PREFIX_SUPPLIES = "1.3.6.1.2.1.43.11.1.1"

HR_PRINTER_STATUS_MAP = {
    1: "other",
    2: "unknown",
    3: "idle",
    4: "printing",
    5: "warmup",
}

HR_DEVICE_STATUS_MAP = {
    1: "unknown",
    2: "running",
    3: "warning",
    4: "testing",
    5: "down",
}

# RFC 2790 hrPrinterDetectedErrorState bit positions (MSB-first in byte 0 / byte 1)
HR_ERROR_BITS = [
    (0, 0x80, "lowPaper"),
    (0, 0x40, "noPaper"),
    (0, 0x20, "lowToner"),
    (0, 0x10, "noToner"),
    (0, 0x08, "doorOpen"),
    (0, 0x04, "jammed"),
    (0, 0x02, "offline"),
    (0, 0x01, "serviceRequested"),
    (1, 0x80, "inputTrayMissing"),
    (1, 0x40, "outputTrayMissing"),
    (1, 0x20, "markerSupplyMissing"),
    (1, 0x10, "outputNearFull"),
    (1, 0x08, "outputFull"),
    (1, 0x04, "inputTrayEmpty"),
    (1, 0x02, "overduePreventMaint"),
]


def encode_oid(oid_str: str) -> bytes:
    parts = [int(x) for x in oid_str.strip(".").split(".")]
    out = bytearray([40 * parts[0] + parts[1]])
    for part in parts[2:]:
        if part < 128:
            out.append(part)
        else:
            enc = []
            while part:
                enc.append(part & 0x7F)
                part >>= 7
            enc.reverse()
            for i in range(len(enc) - 1):
                out.append(enc[i] | 0x80)
            out.append(enc[-1])
    return _encode_tlv(0x06, bytes(out))


def _encode_tlv(tag: int, val: bytes) -> bytes:
    length = len(val)
    if length < 128:
        lb = bytes([length])
    elif length < 256:
        lb = bytes([0x81, length])
    else:
        lb = bytes([0x82, length >> 8, length & 0xFF])
    return bytes([tag]) + lb + val


def _read_tlv(data: bytes, pos: int) -> tuple[int, bytes, int]:
    tag = data[pos]
    pos += 1
    length = data[pos]
    pos += 1
    if length & 0x80:
        nb = length & 0x7F
        length = int.from_bytes(data[pos : pos + nb], "big")
        pos += nb
    val = data[pos : pos + length]
    return tag, val, pos + length


def decode_oid(raw: bytes) -> str:
    if not raw:
        return ""
    parts = [raw[0] // 40, raw[0] % 40]
    val = 0
    for byte in raw[1:]:
        val = (val << 7) | (byte & 0x7F)
        if not (byte & 0x80):
            parts.append(val)
            val = 0
    return ".".join(str(p) for p in parts)


def _decode_value(tag: int, raw: bytes) -> Any:
    if tag == 0x02:  # INTEGER
        return int.from_bytes(raw, "big", signed=True)
    if tag in (0x41, 0x42, 0x43, 0x46):  # Counter32, Gauge32, TimeTicks, Counter64
        return int.from_bytes(raw, "big", signed=False)
    if tag == 0x04:  # OCTET STRING
        return raw
    if tag == 0x06:  # OID
        return decode_oid(raw)
    if tag == 0x05:  # NULL
        return None
    return raw


def decode_error_state_bits(raw: bytes) -> list[str]:
    flags: list[str] = []
    for byte_idx, mask, label in HR_ERROR_BITS:
        if byte_idx < len(raw) and (raw[byte_idx] & mask):
            flags.append(label)
    return flags


def _as_text(val: Any) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip("\x00 ").strip()
    return "" if val is None else str(val).strip()


@dataclass
class SnmpSupplyReading:
    index: int
    description: str
    color_code: str  # "C", "M", "Y", "K"
    level_percent: Optional[int]
    max_capacity: int = 100


@dataclass
class SnmpPollResult:
    ok: bool
    latency_ms: int = 0
    error: str = ""
    hostname: str = ""
    serial_number: str = ""
    hr_device_status: str = ""
    hr_printer_status: str = ""
    error_flags: list[str] = field(default_factory=list)
    hp_status_text: str = ""
    total_impressions: Optional[int] = None
    open_covers: list[str] = field(default_factory=list)
    supplies: dict[str, SnmpSupplyReading] = field(default_factory=dict)


class SnmpPrinterClient:
    """Lightweight read-only SNMP v2c client for HP DesignJet T630."""

    def __init__(self, host: str, community: str = "public", port: int = 161, timeout: float = 2.5):
        self.host = host
        self.community = community
        self.port = port
        self.timeout = timeout
        self._req_id = 10

    def reconfigure(self, host: str, community: str) -> None:
        self.host = host
        self.community = community or "public"

    def _next_req_id(self) -> int:
        self._req_id = (self._req_id + 1) % 30000 + 1
        return self._req_id

    def _build_packet(self, pdu_tag: int, oids: list[str]) -> tuple[int, bytes]:
        req_id = self._next_req_id()
        varbinds = b"".join(_encode_tlv(0x30, encode_oid(oid) + b"\x05\x00") for oid in oids)
        vbl = _encode_tlv(0x30, varbinds)
        rid = _encode_tlv(0x02, req_id.to_bytes(2, "big"))
        pdu = _encode_tlv(pdu_tag, rid + _encode_tlv(0x02, b"\x00") + _encode_tlv(0x02, b"\x00") + vbl)
        pkt = _encode_tlv(
            0x30,
            _encode_tlv(0x02, b"\x01") + _encode_tlv(0x04, self.community.encode("ascii", errors="ignore")) + pdu,
        )
        return req_id, pkt

    def _parse_response(self, data: bytes) -> list[tuple[str, int, Any]]:
        _, msg, _ = _read_tlv(data, 0)
        _, _, pos = _read_tlv(msg, 0)  # version
        _, _, pos = _read_tlv(msg, pos)  # community
        _, pdu_val, _ = _read_tlv(msg, pos)
        _, _, pp = _read_tlv(pdu_val, 0)  # request-id
        _, err_status, pp = _read_tlv(pdu_val, pp)
        _, _, pp = _read_tlv(pdu_val, pp)  # error-index
        if int.from_bytes(err_status, "big") != 0:
            return []
        _, vbl_val, _ = _read_tlv(pdu_val, pp)
        out: list[tuple[str, int, Any]] = []
        vp = 0
        while vp < len(vbl_val):
            _, vb_val, vp = _read_tlv(vbl_val, vp)
            _, oid_raw, inner = _read_tlv(vb_val, 0)
            vtag, vraw, _ = _read_tlv(vb_val, inner)
            oid_str = decode_oid(oid_raw)
            if vtag in (0x80, 0x81, 0x82):  # noSuchObject / noSuchInstance / endOfMibView
                continue
            out.append((oid_str, vtag, _decode_value(vtag, vraw)))
        return out

    def get_many(self, oids: list[str]) -> dict[str, Any]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(self.timeout)
        try:
            _, pkt = self._build_packet(0xA0, oids)
            sock.sendto(pkt, (self.host, self.port))
            data, _ = sock.recvfrom(8192)
            rows = self._parse_response(data)
            return {oid: val for oid, _, val in rows}
        finally:
            sock.close()

    def walk(self, root_oid: str, max_rows: int = 48) -> list[tuple[str, Any]]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(self.timeout)
        results: list[tuple[str, Any]] = []
        cur = root_oid
        try:
            for _ in range(max_rows):
                _, pkt = self._build_packet(0xA1, [cur])
                sock.sendto(pkt, (self.host, self.port))
                data, _ = sock.recvfrom(8192)
                rows = self._parse_response(data)
                if not rows:
                    break
                oid_str, _, val = rows[0]
                if not oid_str.startswith(root_oid + ".") or oid_str == cur:
                    break
                results.append((oid_str, val))
                cur = oid_str
        finally:
            sock.close()
        return results

    def poll(self) -> SnmpPollResult:
        t0 = time.perf_counter()
        result = SnmpPollResult(ok=False)
        try:
            scalars = self.get_many(
                [
                    OID_HR_DEVICE_STATUS,
                    OID_HR_PRINTER_STATUS,
                    OID_HR_ERROR_STATE,
                    OID_PRT_GENERAL_NAME,
                    OID_PRT_GENERAL_SERIAL,
                    OID_PRT_MARKER_LIFE_COUNT,
                    OID_HP_JD_STATUS_TEXT,
                ]
            )
            if not scalars:
                raise RuntimeError("Empty SNMP response")

            dev_code = scalars.get(OID_HR_DEVICE_STATUS)
            prt_code = scalars.get(OID_HR_PRINTER_STATUS)
            err_raw = scalars.get(OID_HR_ERROR_STATE)
            life_count = scalars.get(OID_PRT_MARKER_LIFE_COUNT)

            result.hr_device_status = HR_DEVICE_STATUS_MAP.get(dev_code, str(dev_code or ""))
            result.hr_printer_status = HR_PRINTER_STATUS_MAP.get(prt_code, str(prt_code or ""))
            if isinstance(err_raw, bytes):
                result.error_flags = decode_error_state_bits(err_raw)
            result.hostname = _as_text(scalars.get(OID_PRT_GENERAL_NAME))
            result.serial_number = _as_text(scalars.get(OID_PRT_GENERAL_SERIAL))
            result.hp_status_text = _as_text(scalars.get(OID_HP_JD_STATUS_TEXT))
            if isinstance(life_count, int) and life_count >= 0:
                result.total_impressions = life_count

            # Walk ink supplies (1%-precision levels on T630!)
            supply_descs: dict[int, str] = {}
            supply_max: dict[int, int] = {}
            supply_lvl: dict[int, int] = {}
            for oid, val in self.walk(OID_PREFIX_SUPPLIES, max_rows=48):
                parts = oid.split(".")
                if len(parts) < 13:
                    continue
                col = int(parts[10])
                idx = int(parts[-1])
                if col == 6:
                    supply_descs[idx] = _as_text(val)
                elif col == 8 and isinstance(val, int):
                    supply_max[idx] = val
                elif col == 9 and isinstance(val, int):
                    supply_lvl[idx] = val

            for idx, desc in supply_descs.items():
                dl = desc.lower()
                code = ""
                if "cyan" in dl:
                    code = "C"
                elif "magenta" in dl:
                    code = "M"
                elif "yellow" in dl:
                    code = "Y"
                elif "black" in dl:
                    code = "K"
                if not code:
                    continue
                max_cap = supply_max.get(idx, 100)
                raw_lvl = supply_lvl.get(idx)
                pct: Optional[int] = None
                if isinstance(raw_lvl, int) and raw_lvl >= 0 and max_cap > 0:
                    pct = max(0, min(100, int(round((raw_lvl / max_cap) * 100))))
                result.supplies[code] = SnmpSupplyReading(
                    index=idx,
                    description=desc,
                    color_code=code,
                    level_percent=pct,
                    max_capacity=max_cap,
                )

            # Walk covers (3 = doorOpen, 4 = doorClosed)
            cover_names: dict[int, str] = {}
            cover_states: dict[int, int] = {}
            for oid, val in self.walk(OID_PREFIX_COVERS, max_rows=20):
                parts = oid.split(".")
                if len(parts) < 13:
                    continue
                col = int(parts[10])
                idx = int(parts[-1])
                if col == 2:
                    cover_names[idx] = _as_text(val)
                elif col == 3 and isinstance(val, int):
                    cover_states[idx] = val
            for idx, st in cover_states.items():
                if st in (3, 5):  # 3=doorOpen, 5=interlockOpen
                    result.open_covers.append(cover_names.get(idx, f"Cover {idx}"))

            result.ok = True
        except Exception as exc:
            result.ok = False
            result.error = str(exc)
        finally:
            result.latency_ms = int((time.perf_counter() - t0) * 1000)

        return result
