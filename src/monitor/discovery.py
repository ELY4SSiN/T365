"""Fast LAN printer auto-discovery for HP DesignJet T630 (hostname/mDNS + parallel SNMP scan)."""

from __future__ import annotations

import logging
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional

from src.mobile.serializer import get_lan_ip
from src.monitor.snmp_client import (
    OID_PRT_GENERAL_NAME,
    OID_PRT_GENERAL_SERIAL,
    SnmpPrinterClient,
)

logger = logging.getLogger(__name__)

OID_HR_DEVICE_DESCR = "1.3.6.1.2.1.25.3.2.1.3.1"
OID_SYS_DESCR = "1.3.6.1.2.1.1.1.0"


@dataclass
class DiscoveredPrinter:
    ip: str
    model: str = ""
    hostname: str = ""
    serial_number: str = ""
    source: str = "SNMP LAN Scan"

    @property
    def is_t630(self) -> bool:
        blob = f"{self.model} {self.hostname}".upper()
        return "T630" in blob or "DESIGNJET" in blob

    @property
    def display_label(self) -> str:
        name = self.model or self.hostname or "Network Printer"
        extra = f" ({self.hostname})" if self.hostname and self.hostname not in name else ""
        return f"{name}{extra} — {self.ip}"


def _clean_text(val) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").strip("\x00 ").strip()
    return "" if val is None else str(val).strip()


def probe_single_ip(ip: str, community: str = "public", timeout: float = 0.45) -> Optional[DiscoveredPrinter]:
    """Probe a single IPv4 address via read-only SNMP GET for printer identity."""
    cli = SnmpPrinterClient(ip, community=community or "public", timeout=timeout)
    try:
        vals = cli.get_many(
            [OID_HR_DEVICE_DESCR, OID_PRT_GENERAL_NAME, OID_PRT_GENERAL_SERIAL, OID_SYS_DESCR]
        )
        if not vals:
            return None
        model = _clean_text(vals.get(OID_HR_DEVICE_DESCR)) or _clean_text(vals.get(OID_SYS_DESCR))
        hostname = _clean_text(vals.get(OID_PRT_GENERAL_NAME))
        serial = _clean_text(vals.get(OID_PRT_GENERAL_SERIAL))
        if not model and not hostname and not serial:
            return None
        return DiscoveredPrinter(
            ip=ip,
            model=model,
            hostname=hostname,
            serial_number=serial,
            source="SNMP",
        )
    except Exception:
        return None


def _extract_hostname_hints(windows_printer_name: str = "", known_hostname: str = "") -> list[str]:
    hints: list[str] = []
    if known_hostname:
        hints.append(known_hostname.strip())
    if windows_printer_name:
        # e.g. "HPFF0A81 (HP DesignJet T630 36-in)" -> "HPFF0A81"
        m = re.match(r"^([A-Za-z0-9_-]{4,24})\b", windows_printer_name.strip())
        if m:
            hints.append(m.group(1))
    # Deduplicate while preserving order
    seen: set[str] = set()
    out: list[str] = []
    for h in hints:
        if h and h.lower() not in seen:
            seen.add(h.lower())
            out.append(h)
    return out


def resolve_by_hostname(
    windows_printer_name: str = "",
    known_hostname: str = "",
    community: str = "public",
) -> Optional[DiscoveredPrinter]:
    """Try fast DNS/NetBIOS/mDNS resolution for known HP hostname (e.g. HPFF0A81)."""
    for host in _extract_hostname_hints(windows_printer_name, known_hostname):
        for candidate in (host, f"{host}.local"):
            try:
                ip = socket.gethostbyname(candidate)
                if ip and not ip.startswith("127."):
                    probed = probe_single_ip(ip, community=community, timeout=0.8)
                    if probed:
                        probed.source = f"DNS ({candidate})"
                        return probed
                    return DiscoveredPrinter(ip=ip, hostname=host, source=f"DNS ({candidate})")
            except OSError:
                continue
    return None


def discover_network_printers(
    community: str = "public",
    preferred_serial: str = "",
    windows_printer_name: str = "",
    known_hostname: str = "",
    subnet_hint_ip: str = "",
) -> list[DiscoveredPrinter]:
    """Scan local /24 subnet via parallel SNMP GET (~1.5-2s) and rank T630 first."""
    found_by_ip: dict[str, DiscoveredPrinter] = {}

    # Local LAN subnet prefix (e.g. "192.168.1")
    local_ip = get_lan_ip(subnet_hint_ip or "192.168.1.1")
    prefixes: list[str] = []
    if local_ip and local_ip.count(".") == 3 and not local_ip.startswith("127."):
        prefixes.append(".".join(local_ip.split(".")[:3]))
    if subnet_hint_ip and subnet_hint_ip.count(".") == 3:
        hp = ".".join(subnet_hint_ip.split(".")[:3])
        if hp not in prefixes and not hp.startswith("127."):
            prefixes.append(hp)

    ips = [f"{p}.{i}" for p in prefixes for i in range(1, 255)]
    if ips:
        with ThreadPoolExecutor(max_workers=64) as pool:
            for res in pool.map(lambda addr: probe_single_ip(addr, community=community), ips):
                if res is not None:
                    found_by_ip[res.ip] = res

    # Also check hostname hints if not already found
    if not any(p.is_t630 for p in found_by_ip.values()):
        by_dns = resolve_by_hostname(windows_printer_name, known_hostname, community=community)
        if by_dns and by_dns.ip not in found_by_ip:
            found_by_ip[by_dns.ip] = by_dns

    printers = list(found_by_ip.values())

    def sort_key(p: DiscoveredPrinter) -> tuple[int, int, int, str]:
        serial_match = 0 if (preferred_serial and p.serial_number == preferred_serial) else 1
        t630_match = 0 if "T630" in f"{p.model} {p.hostname}".upper() else 1
        dj_match = 0 if "DESIGNJET" in f"{p.model} {p.hostname}".upper() else 1
        return (serial_match, t630_match, dj_match, p.ip)

    printers.sort(key=sort_key)
    logger.info("LAN printer discovery found %d printer(s): %s", len(printers), [(p.ip, p.model) for p in printers])
    return printers


def find_best_t630_printer(
    community: str = "public",
    preferred_serial: str = "",
    windows_printer_name: str = "",
    known_hostname: str = "",
    subnet_hint_ip: str = "",
) -> Optional[DiscoveredPrinter]:
    """Quickly find the HP DesignJet T630 IP on the LAN (hostname first, then SNMP /24 scan)."""
    # Fast path: hostname lookup
    by_dns = resolve_by_hostname(windows_printer_name, known_hostname, community=community)
    if by_dns is not None:
        if (preferred_serial and by_dns.serial_number == preferred_serial) or by_dns.is_t630:
            return by_dns

    # Full parallel /24 SNMP scan (~2 seconds)
    printers = discover_network_printers(
        community=community,
        preferred_serial=preferred_serial,
        windows_printer_name=windows_printer_name,
        known_hostname=known_hostname,
        subnet_hint_ip=subnet_hint_ip,
    )
    for p in printers:
        if preferred_serial and p.serial_number == preferred_serial:
            return p
    for p in printers:
        if p.is_t630:
            return p
    return None
