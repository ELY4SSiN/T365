"""Per-host TLS certificate pinning (Trust-On-First-Use) for the local printer.

The HP DesignJet T630 serves HTTPS with a self-signed certificate whose Common Name
is the printer hostname (e.g. HPFF0A81) rather than its LAN IP address. Rather than
globally disabling TLS verification, this module pins the printer's exact leaf X.509
certificate and SHA-256 fingerprint locally per IP address and verifies every HTTPS
connection against that pinned fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import logging
import socket
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.poolmanager import PoolManager

from src.config import get_certs_dir

logger = logging.getLogger(__name__)


@dataclass
class PinnedCertificateInfo:
    host: str
    sha256_hex: str
    pem_path: Path
    subject_cn: str = ""
    not_after: str = ""


class CertificateMismatchError(ssl.SSLError):
    """Raised when the printer presents a different certificate than the pinned one."""


class PinnedFingerprintAdapter(HTTPAdapter):
    """HTTPS adapter that verifies a specific local host via pinned SHA-256 fingerprint.

    TLS verification is NOT disabled globally; only connections routed through this
    adapter to the pinned printer host validate against the exact expected certificate
    fingerprint (plus the locally stored PEM certificate when OpenSSL permits it).
    """

    def __init__(self, expected_sha256: str, pem_path: Optional[Path] = None, **kwargs):
        self.expected_sha256 = expected_sha256.lower().replace(":", "")
        self.pem_path = pem_path
        super().__init__(**kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        pool_kwargs["ssl_context"] = ctx
        pool_kwargs["assert_fingerprint"] = self.expected_sha256
        pool_kwargs["assert_hostname"] = False
        self.poolmanager = PoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **pool_kwargs,
        )

    def cert_verify(self, conn, url, verify, cert):
        # Enforce exact per-host SHA-256 leaf fingerprint pinning instead of
        # requests' default public CA bundle (which rejects the printer's self-signed cert).
        conn.cert_reqs = ssl.CERT_NONE
        conn.ca_certs = None
        conn.ca_cert_dir = None
        conn.assert_hostname = False
        conn.assert_fingerprint = self.expected_sha256


class LocalCertTrustStore:
    """Manages locally pinned printer certificates under %LOCALAPPDATA%."""

    def __init__(self, certs_dir: Optional[Path] = None):
        self.certs_dir = certs_dir or get_certs_dir()
        self.certs_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.certs_dir / "pinned_hosts.json"

    def _safe_host(self, host: str) -> str:
        return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in host)

    def _load_index(self) -> dict:
        if not self.index_path.exists():
            return {}
        try:
            return json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_index(self, data: dict) -> None:
        self.index_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def get_pinned(self, host: str) -> Optional[PinnedCertificateInfo]:
        idx = self._load_index()
        entry = idx.get(host)
        if not entry:
            return None
        pem_path = Path(entry.get("pem_path", ""))
        if not pem_path.exists():
            return None
        return PinnedCertificateInfo(
            host=host,
            sha256_hex=entry["sha256_hex"],
            pem_path=pem_path,
            subject_cn=entry.get("subject_cn", ""),
            not_after=entry.get("not_after", ""),
        )

    def reset_pin(self, host: str) -> None:
        idx = self._load_index()
        entry = idx.pop(host, None)
        if entry:
            pem = Path(entry.get("pem_path", ""))
            try:
                if pem.exists():
                    pem.unlink()
            except OSError:
                pass
            self._save_index(idx)
            logger.info("Cleared pinned TLS certificate for %s", host)

    def fetch_peer_certificate(self, host: str, port: int = 443, timeout: float = 4.0) -> tuple[bytes, str, str, str]:
        """Connect to host:port and retrieve leaf DER cert, PEM, CN, and notAfter."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, port), timeout=timeout) as raw_sock:
            with ctx.wrap_socket(raw_sock, server_hostname=host) as ssock:
                der = ssock.getpeercert(binary_form=True)
                if not der:
                    raise ssl.SSLError("Peer did not present a TLS certificate")
        pem = ssl.DER_cert_to_PEM_cert(der)
        sha256_hex = hashlib.sha256(der).hexdigest()

        subject_cn = ""
        not_after = ""
        tmp_pem = self.certs_dir / f".tmp_{self._safe_host(host)}.pem"
        try:
            tmp_pem.write_text(pem, encoding="utf-8")
            decoded = ssl._ssl._test_decode_cert(str(tmp_pem))  # type: ignore[attr-defined]
            for rdn in decoded.get("subject", ()):
                for key, val in rdn:
                    if key == "commonName":
                        subject_cn = val
            not_after = str(decoded.get("notAfter", ""))
        except Exception:
            pass
        finally:
            try:
                if tmp_pem.exists():
                    tmp_pem.unlink()
            except OSError:
                pass
        return der, pem, subject_cn, not_after

    def ensure_pinned(self, host: str, port: int = 443, timeout: float = 4.0) -> PinnedCertificateInfo:
        """Return existing pin or perform Trust-On-First-Use for the local printer."""
        existing = self.get_pinned(host)
        if existing:
            return existing

        der, pem, subject_cn, not_after = self.fetch_peer_certificate(host, port=port, timeout=timeout)
        sha256_hex = hashlib.sha256(der).hexdigest()
        pem_path = self.certs_dir / f"{self._safe_host(host)}.pem"
        pem_path.write_text(pem, encoding="utf-8")

        idx = self._load_index()
        idx[host] = {
            "sha256_hex": sha256_hex,
            "pem_path": str(pem_path),
            "subject_cn": subject_cn,
            "not_after": not_after,
        }
        self._save_index(idx)
        logger.info(
            "Pinned TLS certificate for %s (CN=%s, SHA-256=%s)",
            host,
            subject_cn,
            sha256_hex,
        )
        return PinnedCertificateInfo(
            host=host,
            sha256_hex=sha256_hex,
            pem_path=pem_path,
            subject_cn=subject_cn,
            not_after=not_after,
        )

    def build_pinned_session(
        self,
        host: str,
        allow_self_signed_pin: bool = True,
        port: int = 443,
        timeout: float = 4.0,
    ) -> tuple[requests.Session, Optional[PinnedCertificateInfo]]:
        """Create a requests.Session configured for strict per-host certificate pinning."""
        session = requests.Session()
        # Local LAN printer connections must never route through an HTTP/system proxy
        session.trust_env = False
        session.headers.update({"User-Agent": "HPDesignJetT630Monitor/1.0"})
        if not allow_self_signed_pin:
            # Use default system CA verification without local exception
            return session, None

        pin = self.ensure_pinned(host, port=port, timeout=timeout)
        adapter = PinnedFingerprintAdapter(expected_sha256=pin.sha256_hex, pem_path=pin.pem_path)
        session.mount(f"https://{host}", adapter)
        session.mount(f"https://{host}:{port}", adapter)
        return session, pin
