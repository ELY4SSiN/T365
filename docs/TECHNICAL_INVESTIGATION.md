# HP DesignJet T630 36-in — Live Technical Investigation & Architecture

**Target Device:** HP DesignJet T630 36-in (`5HB11A`, Serial `CN1152M07N`, Firmware `SPRKLFPR2N001.2503A.00`)  
**Network Address:** `192.168.1.58`  
**Windows Printer Queue:** `HPFF0A81 (HP DesignJet T630 36-in)` (`HP DesignJet T630 36-in V4`, port `WSD-3488c6c0-3ede-4ee8-b0fa-7ee3f7a86520`)  

---

## 1. Live Interface Discovery Results

Every endpoint, OID, and API below was tested directly against the live printer at `192.168.1.58` using read-only queries.

### 1.1 Network Ports & Transport
| Port / Protocol | Status | Notes |
|---|---|---|
| TCP 443 (HTTPS) | **Open** | HP Embedded Web Server (EWS), LEDM XML API, CDM JSON Telemetry API, IPP over TLS |
| TCP 80 / 8080 (HTTP) | **Open** | Serves the same LEDM XML endpoints as 443 |
| UDP 161 (SNMP v1/v2c) | **Open** | Community `public` responds (`private` times out) |
| TCP 631 (IPP 2.0) | **Open** | `/ipp/print` responds to `Get-Printer-Attributes` and `Get-Jobs` |
| TCP 9100 (JetDirect) | **Open** | Raw print port (not used by monitor; read-only rule) |
| ICMP Ping | **Inconsistent** | PowerShell `Test-NetConnection` reported `PingSucceeded: False` on first check while TCP succeeded; therefore **TCP/HTTPS + SNMP liveness** is used instead of ICMP ping |

### 1.2 TLS Certificate Inspection (`https://192.168.1.58:443`)
- **TLS Version / Cipher:** `TLSv1.2`, `DHE-RSA-AES256-GCM-SHA384`
- **Certificate Type:** Self-signed X.509 v3 certificate
- **Subject / Issuer:** `CN=HPFF0A81, O=HP, OU=HP-IPG, L=Vancouver, ST=Washington, C=US`
- **Validity:** `2021-05-31` to `2031-05-29`
- **SHA-256 Fingerprint:** `ff9345a4c29293e31b72331307d5ad2738fcf90ec5866c4d27e0fcaf5da2f1fe`
- **Security Implication:** Because the certificate is self-signed and its Common Name is `HPFF0A81` (not the IP `192.168.1.58`), standard system CA validation fails. Rather than globally disabling TLS verification, the application implements **per-host certificate pinning (Trust-On-First-Use)**: it stores the printer's exact PEM certificate and SHA-256 fingerprint locally in `%LOCALAPPDATA%\HPDesignJetT630Monitor\certs\` and verifies every TLS handshake against that pinned certificate and fingerprint.

### 1.3 HP Embedded Web Server — LEDM XML API (`https://192.168.1.58/`)
Discovered via `/DevMgmt/DiscoveryTree.xml`:

| Endpoint | HTTP | Verified Data Exposed |
|---|---|---|
| `/DevMgmt/ProductConfigDyn.xml` | 200 | Model (`HP DesignJet T630 36-in`), serial number, product number (`5HB11A`), firmware revision, device language |
| `/DevMgmt/ProductStatusDyn.xml` | 200 | Live `StatusCategory` (`ready`, `processing`, `trayEmpty`, `sizeMismatchInTray`, `carriageJam`, `jamInPrinter`, `closeDoorOrCover`, `cartridgeLow`, `cartridgeMissing`, `cartridgeFailure`, `inSafeStopMode`, etc.) and `AlertTable` with `Severity` (`Info`, `Warning`, `Critical`), `AlertDetailsInputBin`, `AlertDetailsMarkerColor`, and localized status string |
| `/DevMgmt/MediaHandlingDyn.xml` | 200 | Input sources: `Roll1` (36-in roll, `Width=915 mm`), `Tray1` (multi-sheet A4 tray), `TopFeedTray` (single-sheet manual feed). **Critical firmware finding (verified in HP's `/DataObjects/MediaHandlingDO.js`):** HP EWS determines loaded vs empty status from `<dd:TrayState>` (`engaged` = loaded/ready; `installed`/`missing`/`error` = not loaded/empty), NOT `<mhdyn:MediaState>` (which reads `missing` on `Roll1` even while a 915 mm plain roll is actively printing) |
| `/DevMgmt/ConsumableConfigDyn.xml` | 200 | All 4 ink cartridges (`Y / 3ED69A`, `M / 3ED68A`, `C / 3ED67A`, `K / 3ED71A`) + printhead (`HP 713 / 3ED58A`), capacity in 0.1 mL, state (`newGenuineHP`, `ok`, `low`, etc.), expiration date, warranty status, and percentage remaining (rounded to 10% increments) |
| `/DevMgmt/ProductUsageDyn.xml` | 200 | Hardware lifetime counters (`TotalImpressions`, `MonochromeImpressions`, `ColorImpressions`, `A4EquivalentImpressions`). Large payload (~269 KB), so SNMP `prtMarkerLifeCount` is preferred for fast polling |
| `/Jobs/JobList` | 200 | Currently active printer-side print job(s): `JobUrl`, `JobCategory` (`Print`), `JobState` (`Processing`, `ProcessingError`, etc.), `JobStateUpdate`. Does **not** include filename or historical jobs |
| `/DevMgmt/ProductLogsDyn.xml` | 200 | Firmware event code history (timestamps and hex event codes, max 50 entries) |

### 1.4 HP CDM Telemetry JSON API (`https://192.168.1.58/cdm/...`) — Key Discovery
Discovered via `/cdm/servicesDiscovery` and `/cdm/telemetry/v1/eventing/eventCapabilities`:

| Endpoint | HTTP | Verified Data Exposed |
|---|---|---|
| `/cdm/telemetry/v1/eventing/events/jobStatus` | 200 | **Hardware-confirmed rolling buffer of the last 20 finished print jobs!** Each event contains `sequenceNumber`, authoritative `jobState` (`completed`, `cancelled`, etc.), `createdAt`, `processingAt`, `completedAt`, `sheetCount`, `mediaType`, `mediaInputId` (`roll`), `printQuality`, `rollJobLength`/`rollJobWidth`, `markingAgentUsed` (nanoliters), and `clientInfo.userName`. **Limitation:** Does not contain the document filename; ring buffer holds only the 20 most recent jobs |
| `/cdm/telemetry/v1/eventing/events/systemError` | 200 | Firmware assert / system error events (buffer depth 80) |
| `/cdm/system/v1/status`, `/cdm/jobManagement/v1/jobs` | 404 | Not implemented on DesignJet T630 (Sirius/LEDM hybrid firmware) |

### 1.5 SNMP v1 / v2c (`UDP 161`, community `public`)
| MIB / OID | Verified Live Value | Purpose |
|---|---|---|
| `1.3.6.1.2.1.25.3.2.1.5.1` (`hrDeviceStatus`) | `3` (warning) | Device health (`2`=running, `3`=warning, `5`=down) |
| `1.3.6.1.2.1.25.3.5.1.1.1` (`hrPrinterStatus`) | `4` (printing) | Live print engine state (`3`=idle, `4`=printing, `5`=warmup) |
| `1.3.6.1.2.1.25.3.5.1.2.1` (`hrPrinterDetectedErrorState`) | `0x80` (lowPaper/Tray1) | RFC 2790 hardware error bitmask |
| `1.3.6.1.2.1.43.6.1.1.2/3` (`prtCover`) | Top cover `4` (closed) | Cover/door open detection |
| `1.3.6.1.2.1.43.8.2.1` (`prtInput`) | `Roll1`, `Tray 1`, `TopFeedTray` | Media names and types |
| `1.3.6.1.2.1.43.10.2.1.4.1.1` (`prtMarkerLifeCount`) | `10065` | Exact hardware lifetime impression counter (matches `ProductUsageDyn.xml`) |
| `1.3.6.1.2.1.43.11.1.1.6/8/9` (`prtMarkerSupplies`) | Y=24%, M=93%, C=92%, K=27% | **1%-precision ink levels** (higher resolution than LEDM/IPP's 10% rounding!) |
| `1.3.6.1.2.1.43.18.1.1` (`prtAlert`) | Active alert table | RFC 3805 alerts (severity, code, string ID) |
| `1.3.6.1.4.1.11.2.3.9.1.1.3.0` (HP JetDirect) | `'PRINTING'` | Live HP status text (`READY`, `PRINTING`, etc.) |
| `1.3.6.1.2.1.43.16.5.1.2.1.1` (`prtConsoleDisplayBuffer`) | `''` (empty) | Front panel display text is **not populated** by T630 firmware |
| `1.3.6.1.4.1.11.2.3.9.4.2.1.1.6` (HP PML Jobs) | `'none'` | PML job history is **not populated** by T630 firmware |

### 1.6 IPP 2.0 (`http://192.168.1.58:631/ipp/print`)
- `Get-Printer-Attributes` exposes 158 attributes including `printer-state`, `printer-state-reasons` (`media-empty-report`, etc.), `media-ready` (`roll_current_914.95x0mm`), `marker-levels`, `queued-job-count`.
- `Get-Jobs` (`completed`, `not-completed`, `all`) returns HTTP 200 / IPP `successful-ok`, **but returns 0 jobs for prints submitted over Windows WSD** (`WSD-3488c6c0-...`). It only lists jobs submitted via IPP (e.g., mobile/AirPrint or IPP-configured PCs).

### 1.7 Windows Print Spooler & Event Logs
- `win32print.EnumPrinters` / `EnumJobs` exposes active jobs in the `HPFF0A81 (HP DesignJet T630 36-in)` queue with exact AutoCAD filename (`pDocument`), `JobId`, `pUserName`, `Submitted`, `Status` flags (`PRINTING`, `SPOOLING`, `PAUSED`, `ERROR`, `DELETING`, `PAPEROUT`, `OFFLINE`, `USER_INTERVENTION`, `COMPLETE`, `RETAINED`), `PagesPrinted`, `TotalPages`, and `Size`.
- `Microsoft-Windows-PrintService/Operational` Event Log is **disabled by default** on this workstation (`IsEnabled=False`). The app reads it passively if the user chooses to enable it, without requiring admin rights.

---

## 2. Proposed Multi-Source Architecture

Because no single protocol exposes every needed metric, the application combines all four sources with clear source attribution:

```
┌────────────────────────────────────────────────────────────────────────┐
│                      PySide6 Desktop Dashboard                         │
│   Main Window (Dark/Light)  │  System Tray  │  Windows Notifications   │
└──────────────▲──────────────────────▲───────────────────▲──────────────┘
               │ Qt Signals           │                   │
┌──────────────┴──────────────────────┴───────────────────┴──────────────┐
│                 Background Polling Worker (QThread)                    │
│        MonitorCoordinator  ──►  AlertManager (deduplicated)            │
│               │                                                        │
│               ├──► JobTracker (SQLite + Hardware Correlation Engine)   │
│               │                                                        │
│   ┌───────────┼───────────────┬──────────────────┬─────────────────┐   │
│   ▼           ▼               ▼                  ▼                 ▼   │
│ EWS/LEDM   CDM Telemetry    SNMP v2c          IPP 2.0        Win Spooler│
│ (HTTPS     (HTTPS JSON      (UDP 161          (TCP 631       (win32print│
│  Pinned)    Pinned)          Pure Python)      Pure Python)   Read-only)│
└────────────────────────────────────────────────────────────────────────┘
```

### Data Authority Matrix
| Metric | Primary Source | Secondary / Fallback |
|---|---|---|
| Online / Offline | HTTPS LEDM + SNMP reachability | IPP reachability (never ICMP alone) |
| Printer Status (Ready / Printing / Warning / Error) | LEDM `ProductStatusDyn.xml` + `/Jobs/JobList` | SNMP `hrPrinterStatus` + HP JetDirect status + IPP `printer-state` |
| Ink Cartridge Levels | **SNMP `prtMarkerSupplies` (1% precision)** + LEDM `ConsumableConfigDyn.xml` (part numbers, capacity, expiry, genuine state) | LEDM 10%-step levels if SNMP blocked |
| Paper Roll & Trays | LEDM `MediaHandlingDyn.xml` (`TrayState=engaged`, width mm, media type) | IPP `media-ready` + SNMP `prtInput` |
| Active Alerts (Roll Empty, Paper Mismatch, Jam, Door Open, Ink Low) | LEDM `ProductStatusDyn.xml` `AlertTable` (distinguishes `Roll1` vs `Tray1`!) | SNMP `hrPrinterDetectedErrorState` + `prtCover` + `prtAlert` |
| Active Job Filename & Queue | Windows Spooler (`win32print.EnumJobs`) | LEDM `/Jobs/JobList` (shows active network job even from another PC) |
| **Authoritative Job Completion / Cancellation / Failure** | **CDM `/cdm/telemetry/v1/eventing/events/jobStatus`** correlated with Windows Spooler jobs + local SQLite persistence | Hardware `prtMarkerLifeCount` delta (never assumes printed solely from spooler removal) |
| Print Progress | Windows Spooler `PagesPrinted / TotalPages` (when reported) + live elapsed time while `/Jobs/JobList` is `Processing` | Clearly labeled indeterminate active plotting for single-sheet CAD plots |
