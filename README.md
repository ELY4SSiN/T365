# HP DesignJet T630 — Windows Desktop Monitor

A lightweight, read-only Windows 10/11 desktop & mobile monitoring dashboard for the **HP DesignJet T630 36-in** large-format plotter, designed for monitoring AutoCAD drawing batches from another room or your phone without physically checking the printer screen.

**Zero-Config Fresh Install:** Ships with no hardcoded IP address or machine-specific printer name. On first launch on any Windows PC, it automatically discovers the HP DesignJet T630 on the local network (SNMP `/24` scan + hostname/WSD resolution), recovers automatically from DHCP IP changes, and auto-detects that PC's local Windows Print Spooler queue.

Built with **Python + PySide6**, combining four live data sources verified directly against the actual HP DesignJet T630 hardware:
1. **HP Embedded Web Server (HTTPS LEDM XML + CDM Telemetry JSON)** with per-host pinned TLS certificate verification.
2. **SNMP v2c (Printer MIB + Host Resources MIB + HP JetDirect)** for **1%-precision** ink levels, cover/door sensors, and hardware lifetime impression counts.
3. **IPP 2.0 (Port 631)** for supplemental printer state, media-ready verification, and IPP-submitted jobs.
4. **Windows Print Spooler (`win32print`)** for exact AutoCAD filenames, submission times, and active queue tracking.

Full technical investigation findings and verified endpoint/OID matrices are documented in [docs/TECHNICAL_INVESTIGATION.md](docs/TECHNICAL_INVESTIGATION.md).

---

## Features

### Real-Time Dashboard
- **Connection & Printer Status:** Online/Offline (determined via HTTPS + SNMP + IPP reachability, never ICMP ping alone) and Ready / Printing / Warning / Error states.
- **Current Print Job:** Displays active AutoCAD filename, user, submission time, pages rendered/sent, and printer hardware job state (`/Jobs/JobList`).
- **Job Counters:** Waiting jobs, hardware-confirmed completed jobs, failed/cancelled jobs, and hardware lifetime impressions (`prtMarkerLifeCount`).
- **Paper Roll & Media Sources:** Clearly separates the **36-inch Paper Roll (`Roll1`)** (loaded status, media type, 915 mm width) from `Tray1` (multi-sheet A4/A3 tray) and `TopFeedTray` (manual sheet feed). Uses HP's verified `TrayState == "engaged"` rule from the T630 firmware so an empty A4 tray never triggers a false "Roll Empty" alarm.
- **Ink Cartridges (HP 712 C/M/Y/K + HP 713 Printhead):** Live 1%-precision levels from SNMP `prtMarkerSupplies` enriched with LEDM cartridge part numbers, capacities (mL), genuine status, and expiration dates.
- **Dark & Light Mode & French / English UI:** Toggle Dark/Light mode from the toolbar and switch between Français (default) and English in Settings.
- **Auto-Discovery & Printer Selector:** Automatically finds the HP DesignJet T630 on the LAN (and follows DHCP IP changes), or lets you pick any discovered network printer and local Windows Print Spooler queue from **Settings**.
- **Phone Dashboard & PhoneBox Support:** Built-in LAN Mobile Web Dashboard (PWA + live Server-Sent Events + QR code on port `8780`) plus optional [`phonebox`](https://github.com/ersinkoc/phonebox) push/notification integration.

### Hardware-Verified Job Monitoring (No False "Printed" Assumptions)
- Windows removes a print job from the spooler as soon as data finishes transmitting to the plotter — **not** when the sheet finishes printing.
- This monitor **never** marks a job as `Printed` just because Windows cleared it from the spooler:
  1. When a job leaves the Windows spooler, it transitions to **`Verifying`** (awaiting hardware confirmation).
  2. The monitor watches the HP DesignJet T630's hardware telemetry endpoint (`/cdm/telemetry/v1/eventing/events/jobStatus`), which emits an authoritative firmware record (`completed`, `cancelled`, or `failed`) with exact completion time, sheet count, media source, and ink consumption.
  3. The local AutoCAD filename is correlated 1-to-1 with the hardware event and persisted to a local SQLite database (`%LOCALAPPDATA%\HPDesignJetT630Monitor\job_history.db`), extending history well beyond the printer's 20-job firmware ring buffer.
  4. Every row in the Job History table explicitly shows its **Data Source** (`Spooler + Printer Confirmed`, `Printer Telemetry (CDM)`, `Windows Spooler (Live)`, `Spooler + Hardware Counter`, or `Windows Spooler Only`).

### Alerts & Windows System Tray
- Runs continuously in the **Windows system tray** with a live color-coded status icon (green = Ready, blue = Printing, amber = Warning, red = Error, gray = Offline).
- Native Windows desktop notifications and optional sound alerts for:
  - Printer disconnected (and recovery notification when back online)
  - Paper roll empty (`Roll1`)
  - Paper size/type mismatch
  - Printer hardware errors (paper jam, carriage jam, cover/door open, cartridge failure/missing, safe stop mode)
  - Print job failure
  - Ink critically low (configurable threshold)
- **Strict Deduplication:** Unresolved errors notify **once** when they begin and do not repeat until cleared and re-triggered.
- Optional **Start with Windows** toggle (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`).

---

## Supported vs. Unsupported Features (Verified on Live T630 Firmware `SPRKLFPR2N001.2503A.00`)

| Feature | Status | Data Source & Notes |
|---|---|---|
| Online / Offline detection | **Supported (Live Tested)** | HTTPS LEDM + SNMP + IPP reachability |
| Ready / Printing / Warning / Error status | **Supported (Live Tested)** | LEDM `ProductStatusDyn.xml`, `/Jobs/JobList`, SNMP `hrPrinterStatus` + HP JetDirect |
| Ink cartridge levels (1% precision) + part numbers | **Supported (Live Tested)** | SNMP `prtMarkerSupplies` (1% precision) + LEDM `ConsumableConfigDyn.xml` |
| 36-in Paper Roll status, width & media type | **Supported (Live Tested)** | LEDM `MediaHandlingDyn.xml` (`TrayState=engaged`) + IPP `media-ready` |
| Active AutoCAD job filename & queue | **Supported (Live Tested)** | Windows Print Spooler (`win32print.EnumJobs`) |
| Authoritative job completion & cancellation history | **Supported (Live Tested)** | HP CDM `/cdm/telemetry/v1/eventing/events/jobStatus` correlated with Windows Spooler + SQLite |
| Paper roll empty / mismatch / jam / door open / critical ink alerts | **Supported (Unit Tested; live printer had roll loaded & no hardware fault during testing)** | Parsed from verified `ProductStatusCap.xml` alert IDs, `MediaHandlingDyn.xml`, and SNMP `prtCover`/`hrPrinterDetectedErrorState` |
| Single-sheet carriage-pass % progress | **Not Exposed by Hardware** | Neither HP LEDM, CDM, SNMP, nor IPP reports intra-page plot % on the T630. Multi-sheet jobs display `PagesPrinted / TotalPages` when reported by the driver, and single/unknown-total AutoCAD plots display an active progress bar + current sheet count + elapsed time |
| Filenames for jobs printed from *other* PCs (or before app launch) | **Not Exposed by Hardware** | HP CDM `jobStatus` telemetry reports timestamp, user, sheet count, roll media, ink used, and `completed`/`cancelled` state, but does **not** store the document filename. These appear as `Plotter Job #<seq> (Roll · Plain Paper)` with source `Printer Telemetry (CDM)` |
| Front-panel LCD screen text (`prtConsoleDisplayBuffer`) | **Empty on T630 Firmware** | Verified live: OID `1.3.6.1.2.1.43.16.5.1.2.1.1` returns `""` |
| IPP `Get-Jobs` for Windows WSD prints | **Empty for WSD Prints** | Windows prints via `WSD-3488c6c0-...` do not appear in IPP `Get-Jobs`; handled instead via Windows Spooler + EWS `/Jobs/JobList` + CDM telemetry |
| Submitting, pausing, or cancelling jobs | **Intentionally Unsupported** | Application is strictly read-only by design |

---

## Security & Reliability

- **No Global TLS Bypass:** The T630 serves HTTPS with a self-signed certificate (`CN=HPFF0A81`). Rather than disabling TLS verification globally, the app uses **per-host SHA-256 leaf certificate pinning** (Trust-On-First-Use) stored under `%LOCALAPPDATA%\HPDesignJetT630Monitor\certs\`. If a different certificate is ever presented at that IP, HTTPS requests are rejected with `SSLError` (you can explicitly reset the pin in **Settings -> TLS & Startup** if you regenerate the printer's certificate).
- **No Plaintext Credentials:** No printer admin passwords are requested or stored.
- **Strictly Read-Only:** Never submits, pauses, restarts, or cancels print jobs.
- **Graceful Network Recovery:** Network drops or printer power-offs transition cleanly to `Offline` without crashing or freezing the UI, and automatically reconnect when the plotter returns.
- **Rotating Logs:** Diagnostic logs are stored at `%LOCALAPPDATA%\HPDesignJetT630Monitor\logs\t630_monitor.log`.

---

## Installation & Running

### Option 1: Standalone Windows Executable (No Python Required)
Run the prebuilt standalone executable:
```bat
dist\HPDesignJetT630Monitor.exe
```
Or double-click `launch.bat` (which automatically launches `dist\HPDesignJetT630Monitor.exe` if built, or falls back to `.venv`).

### Option 2: Run from Python Source
1. Ensure Python 3.10+ (Windows 10/11) is installed.
2. Create a virtual environment and install dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. Launch the monitor:
   ```bat
   launch.bat
   ```
   Or directly via Python:
   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```
   Optional flags: `--minimized` (start directly in system tray), `--debug` (verbose logging).

### Building the Standalone Executable Yourself
```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\build_exe.bat
```
Output: `dist\HPDesignJetT630Monitor.exe`.

---

## Running Tests

Unit tests (parsers, alert deduplication, spooler-to-CDM job correlation, offline resilience):
```powershell
.\.venv\Scripts\python.exe -m pytest -v tests\test_parsers.py
```

Live read-only verification (simulates a fresh install with empty IP & spooler auto-discovery):
```powershell
.\.venv\Scripts\python.exe tests\test_live_printer.py
```

---

## Project Structure

```text
T365/
├── main.py                         # Single-instance entry point & Qt lifecycle
├── requirements.txt                # Runtime dependencies
├── launch.bat                      # Windows launcher (EXE or venv/pythonw)
├── build_exe.bat                   # PyInstaller standalone EXE builder
├── README.md                       # Documentation
├── docs/
│   └── TECHNICAL_INVESTIGATION.md  # Live printer investigation & architecture
├── src/
│   ├── config.py                   # JSON settings + Windows Startup registry
│   ├── logging_setup.py            # Rotating file logger
│   ├── models.py                   # Snapshot, Ink, Media, Alert, Job dataclasses
│   ├── monitor/
│   │   ├── tls_trust.py            # Per-host SHA-256 certificate pinning
│   │   ├── ews_client.py           # HP LEDM XML + CDM Telemetry JSON client
│   │   ├── snmp_client.py          # Pure-Python SNMP v2c client
│   │   ├── ipp_client.py           # Pure-Python IPP 2.0 client
│   │   ├── spooler_client.py       # Read-only Windows Print Spooler client
│   │   ├── job_tracker.py          # Multi-source job correlation + SQLite DB
│   │   ├── coordinator.py          # Unified multi-source aggregator
│   │   └── worker.py               # Background QThread polling worker
│   ├── alerts/
│   │   └── notifier.py             # Deduplicated alert engine + sound alerts
│   └── ui/
│       ├── theme.py                # Dark & Light QSS stylesheets
│       ├── icons.py                # Programmatic vector plotter & tray icons
│       ├── widgets.py              # KPI, Ink, Media, Active Job, Alert widgets
│       ├── settings_dialog.py      # Tabbed Settings & TLS pin dialog
│       ├── tray.py                 # System tray icon, menu & Windows toasts
│       └── main_window.py          # Main responsive dashboard window
└── tests/
    ├── test_parsers.py             # Automated unit tests
    └── test_live_printer.py        # Live read-only printer verification
```
