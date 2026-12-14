"""Unit tests for parsers, JobTracker correlation, AlertManager deduplication, and offline resilience."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.alerts.notifier import AlertEvent, AlertManager
from src.config import AppSettings
from src.models import (
    AlertSeverity,
    JobStatus,
    PrinterAlert,
    PrinterSnapshot,
    PrinterState,
)
from src.monitor.coordinator import MonitorCoordinator
from src.monitor.ews_client import (
    CdmJobEvent,
    parse_cdm_job_events,
    parse_consumables_xml,
    parse_job_list_xml,
    parse_media_handling_xml,
    parse_product_status_xml,
)
from src.monitor.job_tracker import JobTracker
from src.monitor.snmp_client import decode_error_state_bits, decode_oid, encode_oid
from src.monitor.spooler_client import (
    JOB_STATUS_COMPLETE,
    JOB_STATUS_DELETING,
    JOB_STATUS_ERROR,
    JOB_STATUS_PAUSED,
    JOB_STATUS_PRINTING,
    SpoolerJob,
    clean_document_name,
    decode_job_status,
)


def test_parse_media_handling_roll_loaded_vs_empty():
    xml_loaded = """<?xml version="1.0" encoding="UTF-8"?>
    <mhdyn:MediaHandlingDyn xmlns:dd="http://www.hp.com/schemas/imaging/con/dictionaries/1.0/"
                            xmlns:mhdyn="http://www.hp.com/schemas/imaging/con/ledm/mediahandlingdyn/2007/11/21">
      <mhdyn:InputTray>
        <dd:InputBin>Roll1</dd:InputBin>
        <dd:TrayState>engaged</dd:TrayState>
        <dd:MediaType>plain</dd:MediaType>
        <dd:MediaSizeDimensions><dd:Width>915</dd:Width><dd:Length>0</dd:Length></dd:MediaSizeDimensions>
        <mhdyn:MediaState>missing</mhdyn:MediaState>
      </mhdyn:InputTray>
      <mhdyn:InputTray>
        <dd:InputBin>Tray1</dd:InputBin>
        <dd:TrayState>installed</dd:TrayState>
        <dd:MediaType>plain</dd:MediaType>
        <dd:MediaSizeDimensions><dd:Width>210</dd:Width><dd:Length>297</dd:Length></dd:MediaSizeDimensions>
        <mhdyn:MediaState>missing</mhdyn:MediaState>
      </mhdyn:InputTray>
    </mhdyn:MediaHandlingDyn>"""
    sources = parse_media_handling_xml(xml_loaded)
    assert len(sources) == 2
    roll = sources[0]
    assert roll.bin_id == "Roll1"
    assert roll.is_roll is True
    assert roll.is_loaded is True
    assert roll.width_mm == 915
    assert roll.media_type == "Plain Paper"

    tray1 = sources[1]
    assert tray1.bin_id == "Tray1"
    assert tray1.is_loaded is False

    # Now test Roll1 empty (TrayState=installed, MediaState=missing)
    xml_empty = xml_loaded.replace("<dd:TrayState>engaged</dd:TrayState>", "<dd:TrayState>installed</dd:TrayState>")
    sources_empty = parse_media_handling_xml(xml_empty)
    assert sources_empty[0].is_loaded is False


def test_parse_product_status_alerts_distinguishes_tray1_vs_roll1_and_mismatch():
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
    <psdyn:ProductStatusDyn xmlns:dd="http://www.hp.com/schemas/imaging/con/dictionaries/1.0/"
                            xmlns:ad="http://www.hp.com/schemas/imaging/con/ledm/alertdetails/2007/10/31"
                            xmlns:pscat="http://www.hp.com/schemas/imaging/con/ledm/productstatuscategories/2007/10/31"
                            xmlns:psdyn="http://www.hp.com/schemas/imaging/con/ledm/productstatusdyn/2007/10/31">
      <psdyn:Status><pscat:StatusCategory>processing</pscat:StatusCategory></psdyn:Status>
      <psdyn:AlertTable>
        <psdyn:Alert>
          <ad:ProductStatusAlertID>trayEmpty</ad:ProductStatusAlertID>
          <ad:Severity>Warning</ad:Severity>
          <ad:AlertDetails><ad:AlertDetailsInputBin>Tray1</ad:AlertDetailsInputBin></ad:AlertDetails>
        </psdyn:Alert>
        <psdyn:Alert>
          <ad:ProductStatusAlertID>trayEmpty</ad:ProductStatusAlertID>
          <ad:Severity>Warning</ad:Severity>
          <ad:AlertDetails><ad:AlertDetailsInputBin>Roll1</ad:AlertDetailsInputBin></ad:AlertDetails>
        </psdyn:Alert>
        <psdyn:Alert>
          <ad:ProductStatusAlertID>sizeMismatchInTray</ad:ProductStatusAlertID>
          <ad:Severity>Warning</ad:Severity>
          <ad:AlertDetails>
            <ad:AlertDetailsInputBin>Roll1</ad:AlertDetailsInputBin>
            <ad:AlertDetailsMediaType>plain</ad:AlertDetailsMediaType>
            <ad:AlertDetailsExpectedMediaType>coated</ad:AlertDetailsExpectedMediaType>
          </ad:AlertDetails>
        </psdyn:Alert>
        <psdyn:Alert>
          <ad:ProductStatusAlertID>genuineHP</ad:ProductStatusAlertID>
          <ad:Severity>Info</ad:Severity>
        </psdyn:Alert>
      </psdyn:AlertTable>
    </psdyn:ProductStatusDyn>"""
    cats, _, alerts = parse_product_status_xml(xml_text)
    assert "processing" in cats
    # genuineHP info alert should be filtered out
    assert len(alerts) == 3
    by_cat = {a.category: a for a in alerts}
    assert by_cat["tray_empty"].notifiable is False
    assert by_cat["roll_empty"].notifiable is True
    assert by_cat["roll_empty"].severity == AlertSeverity.CRITICAL
    assert by_cat["paper_mismatch"].notifiable is True
    assert "Coated Paper" in by_cat["paper_mismatch"].message


def test_parse_consumables_and_job_list_and_cdm():
    cons_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <ccdyn:ConsumableConfigDyn xmlns:dd="http://www.hp.com/schemas/imaging/con/dictionaries/1.0/"
                               xmlns:ccdyn="http://www.hp.com/schemas/imaging/con/ledm/consumableconfigdyn/2007/11/19">
      <ccdyn:ConsumableInfo>
        <dd:ConsumableTypeEnum>ink</dd:ConsumableTypeEnum>
        <dd:ConsumableLabelCode>Y</dd:ConsumableLabelCode>
        <dd:ConsumablePercentageLevelRemaining>5</dd:ConsumablePercentageLevelRemaining>
        <dd:MaxCapacity>287</dd:MaxCapacity>
        <dd:Unit>tenthsOfMilliliters</dd:Unit>
        <dd:ProductNumber>3ED69A</dd:ProductNumber>
        <dd:ConsumableState>newGenuineHP</dd:ConsumableState>
      </ccdyn:ConsumableInfo>
    </ccdyn:ConsumableConfigDyn>"""
    inks, _ = parse_consumables_xml(cons_xml, low_threshold=15, critical_threshold=8)
    assert len(inks) == 1
    assert inks[0].color_code == "Y"
    assert inks[0].level_percent == 5
    assert inks[0].capacity_ml == 28.7
    assert inks[0].is_critical is True

    jl_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <j:JobList xmlns:j="http://www.hp.com/schemas/imaging/con/ledm/jobs/2009/04/30">
      <j:Job>
        <j:JobUrl>/Jobs/JobList/1</j:JobUrl>
        <j:JobCategory>Print</j:JobCategory>
        <j:JobState>Processing</j:JobState>
        <j:JobStateUpdate>1441-4</j:JobStateUpdate>
      </j:Job>
    </j:JobList>"""
    jobs = parse_job_list_xml(jl_xml)
    assert len(jobs) == 1
    assert jobs[0].state == "Processing"

    cdm = {
        "events": [
            {
                "sequenceNumber": 700,
                "eventDetail": {
                    "jobData": {
                        "jobState": "completed",
                        "createdAt": "2026-12-12T10:00:00.0Z",
                        "completedAt": "2026-12-12T10:02:00.0Z",
                        "sheetCount": 3,
                        "clientInfo": {"userName": "yassin"},
                        "printInfo": {
                            "mediaInputId": "roll",
                            "mediaType": "plain",
                            "printQuality": "normal",
                            "markingAgentUsed": [
                                {"amountUsed": {"amount": 2500000, "unit": "nanoliter"}}
                            ],
                        },
                    }
                },
            }
        ]
    }
    parsed = parse_cdm_job_events(cdm)
    assert len(parsed) == 1
    assert parsed[0].sequence_number == 700
    assert parsed[0].ink_used_ml == 2.5


def test_snmp_oid_and_error_bitmask():
    oid = "1.3.6.1.2.1.43.11.1.1.9.1.1"
    encoded = encode_oid(oid)
    # Strip tag + length (first 2 bytes)
    assert decode_oid(encoded[2:]) == oid
    flags = decode_error_state_bits(bytes([0x40 | 0x08 | 0x04]))
    assert "noPaper" in flags
    assert "doorOpen" in flags
    assert "jammed" in flags


def test_spooler_status_never_assumes_printed():
    assert decode_job_status(JOB_STATUS_COMPLETE, None)[0] == JobStatus.VERIFYING
    assert decode_job_status(JOB_STATUS_PRINTING, None)[0] == JobStatus.PRINTING
    assert decode_job_status(JOB_STATUS_PAUSED, None)[0] == JobStatus.PAUSED
    assert decode_job_status(JOB_STATUS_ERROR, None)[0] == JobStatus.FAILED
    assert decode_job_status(JOB_STATUS_DELETING, None)[0] == JobStatus.CANCELLED
    assert clean_document_name(r"C:\CAD\Plans\Floor1.dwg") == "Floor1.dwg"


def test_job_tracker_does_not_assume_printed_and_correlates_cdm(tmp_path: Path):
    db_path = tmp_path / "test_jobs.db"
    tracker = JobTracker(db_path=db_path)
    t0 = datetime(2026, 12, 12, 11, 0, 0, tzinfo=timezone.utc).astimezone()

    # Baseline poll (simulates startup before new jobs arrive)
    tracker.update(
        now=t0 - timedelta(seconds=10),
        spooler_jobs=[],
        device_active_jobs=[],
        cdm_events=[],
        printer_online=True,
        printer_is_printing=False,
        printer_has_error=False,
        total_impressions=10070,
    )

    sj = SpoolerJob(
        job_id=42,
        document=r"C:\Projects\Building_A_Layout.dwg",
        display_filename="Building_A_Layout.dwg",
        folder_path=r"C:\Projects",
        user_name="yassin",
        status_mask=JOB_STATUS_PRINTING,
        status_text="Printing",
        mapped_status=JobStatus.PRINTING,
        submitted_at=t0,
        pages_printed=4,
        total_pages=0,
        size_bytes=500000,
        position=1,
        copies=8,
        paper_form="ZAHID 914x2000",
        paper_width_mm=914.0,
        paper_length_mm=2000.0,
        orientation="Portrait",
        color_mode="Color",
        resolution="300 DPI",
        datatype="RAW",
    )
    sj2 = SpoolerJob(
        job_id=43,
        document=r"C:\Projects\Building_B_Section.dwg",
        display_filename="Building_B_Section.dwg",
        folder_path=r"C:\Projects",
        user_name="yassin",
        status_mask=0,
        status_text="Queued",
        mapped_status=JobStatus.WAITING,
        submitted_at=t0 + timedelta(seconds=2),
        pages_printed=0,
        total_pages=0,
        size_bytes=300000,
        position=2,
        copies=3,
        paper_form="ZAHID 914x2000",
    )

    # Step 1: Two jobs created at once -> BOTH appear in active_jobs + 2 'created' events!
    active, active_jobs, hist, w, comp, fail, newly_failed, jevs = tracker.update(
        now=t0 + timedelta(seconds=120),
        spooler_jobs=[sj, sj2],
        device_active_jobs=[],
        cdm_events=[],
        printer_online=True,
        printer_is_printing=True,
        printer_has_error=False,
        total_impressions=10070,
    )
    assert active is not None and active.filename == "Building_A_Layout.dwg"
    assert len(active_jobs) == 2
    assert active_jobs[1].filename == "Building_B_Section.dwg"
    assert active.progress_percent == 50
    assert active.eta_seconds == 120
    assert active.paper_form == "ZAHID 914x2000"
    assert active.resolution == "300 DPI"
    assert comp == 0
    assert [e.event_type for e in jevs] == ["created", "created"]

    # Step 1b: Physical sheet completes on hardware (prtMarkerLifeCount +2) -> 'updated' event!
    active, active_jobs, hist, w, comp, fail, newly_failed, jevs = tracker.update(
        now=t0 + timedelta(seconds=150),
        spooler_jobs=[sj, sj2],
        device_active_jobs=[],
        cdm_events=[],
        printer_online=True,
        printer_is_printing=True,
        printer_has_error=False,
        total_impressions=10072,
    )
    assert active.hardware_sheets_done == 2
    assert any(e.event_type == "updated" and ("2 sur 8" in e.message or "Sheet 2 of 8" in e.message) for e in jevs)

    # Step 2: Windows removes job 42 from spooler -> MUST become VERIFYING, NOT PRINTED!
    active, active_jobs, hist, w, comp, fail, newly_failed, jevs = tracker.update(
        now=t0 + timedelta(seconds=170),
        spooler_jobs=[sj2],
        device_active_jobs=[],
        cdm_events=[],
        printer_online=True,
        printer_is_printing=True,
        printer_has_error=False,
        total_impressions=10072,
    )
    assert comp == 0
    assert any(r.filename == "Building_A_Layout.dwg" and r.status == JobStatus.VERIFYING for r in hist)
    assert any(e.event_type == "updated" for e in jevs)

    # Step 3: Printer emits CDM 'completed' event (even with +4h printer clock skew!) -> links & emits 'finished'!
    cdm_ev = CdmJobEvent(
        sequence_number=801,
        job_state="completed",
        created_at=t0 + timedelta(hours=4, seconds=2),
        processing_at=t0 + timedelta(hours=4, seconds=4),
        completed_at=t0 + timedelta(hours=4, seconds=185),
        sheet_count=8,
        user_name="yassin",
        media_input_id="roll",
        media_type="Plain Paper",
        print_quality="normal",
        ink_used_ml=1.8,
    )
    active, active_jobs, hist, w, comp, fail, newly_failed, jevs = tracker.update(
        now=t0 + timedelta(seconds=190),
        spooler_jobs=[sj2],
        device_active_jobs=[],
        cdm_events=[cdm_ev],
        printer_online=True,
        printer_is_printing=False,
        printer_has_error=False,
        total_impressions=10078,
    )
    assert comp == 1
    assert fail == 0
    matched = [r for r in hist if r.filename == "Building_A_Layout.dwg"]
    assert len(matched) == 1
    assert matched[0].status == JobStatus.PRINTED
    assert matched[0].data_source == "Spooler + Printer Confirmed"
    assert matched[0].pages_printed == 8
    assert any(e.event_type == "finished" and "Building_A_Layout.dwg" in e.message for e in jevs)

    # Step 3b: Job 43 cancelled in spooler -> emits 'cancelled' event!
    sj2_cancel = SpoolerJob(
        job_id=43,
        document=r"C:\Projects\Building_B_Section.dwg",
        display_filename="Building_B_Section.dwg",
        folder_path=r"C:\Projects",
        user_name="yassin",
        status_mask=JOB_STATUS_DELETING,
        status_text="Cancelling",
        mapped_status=JobStatus.CANCELLED,
        submitted_at=t0 + timedelta(seconds=2),
        pages_printed=0,
        total_pages=0,
        size_bytes=300000,
        position=1,
        copies=3,
    )
    _, _, _, _, _, _, _, jevs = tracker.update(
        now=t0 + timedelta(seconds=200),
        spooler_jobs=[sj2_cancel],
        device_active_jobs=[],
        cdm_events=[cdm_ev],
        printer_online=True,
        printer_is_printing=False,
        printer_has_error=False,
        total_impressions=10078,
    )
    assert any(e.event_type == "cancelled" and "Building_B_Section.dwg" in e.message for e in jevs)

    # Step 4: HP T630 leaves JobState='Completed' in /Jobs/JobList when idle -> active_job must be None!
    from src.monitor.ews_client import ActiveDeviceJob
    active_after, active_list_after, _, _, _, _, _, _ = tracker.update(
        now=t0 + timedelta(seconds=210),
        spooler_jobs=[],
        device_active_jobs=[ActiveDeviceJob(job_url="/Jobs/JobList/1", category="Print", state="Completed")],
        cdm_events=[cdm_ev],
        printer_online=True,
        printer_is_printing=False,
        printer_has_error=False,
        total_impressions=10078,
    )
    assert active_after is None
    assert active_list_after == []
    tracker.close()


def test_alert_manager_deduplication_and_recovery():
    mgr = AlertManager(notifications_enabled=True, sound_enabled=False)
    dispatched: list[AlertEvent] = []
    now = datetime.now().astimezone()

    roll_alert = PrinterAlert(
        key="roll_empty:Roll1",
        alert_id="rollEmpty",
        category="roll_empty",
        severity=AlertSeverity.CRITICAL,
        title="Paper Roll Empty",
        message="Roll1 is empty",
        notifiable=True,
    )
    snap_err = PrinterSnapshot(
        timestamp=now, online=True, state=PrinterState.ERROR, alerts=[roll_alert]
    )

    # Poll 1: fires once
    mgr.evaluate(snap_err, dispatched.append)
    assert len(dispatched) == 1

    # Poll 2 & 3 with same unresolved error: MUST NOT repeat!
    mgr.evaluate(snap_err, dispatched.append)
    mgr.evaluate(snap_err, dispatched.append)
    assert len(dispatched) == 1

    # Poll 4: Error clears
    snap_ok = PrinterSnapshot(timestamp=now, online=True, state=PrinterState.READY, alerts=[])
    mgr.evaluate(snap_ok, dispatched.append)
    assert len(dispatched) == 1

    # Poll 5: Error recurs -> fires again!
    mgr.evaluate(snap_err, dispatched.append)
    assert len(dispatched) == 2

    # Poll 6: Offline -> Recovery
    offline_alert = PrinterAlert(
        key="device:offline",
        alert_id="offline",
        category="offline",
        severity=AlertSeverity.CRITICAL,
        title="Printer Disconnected",
        message="Offline",
        notifiable=True,
    )
    snap_off = PrinterSnapshot(
        timestamp=now, online=False, state=PrinterState.OFFLINE, alerts=[offline_alert]
    )
    mgr.evaluate(snap_off, dispatched.append)
    assert dispatched[-1].category == "offline"
    mgr.evaluate(snap_ok, dispatched.append)
    assert dispatched[-1].is_recovery is True


def test_offline_printer_handled_gracefully(tmp_path: Path):
    settings = AppSettings(
        printer_ip="192.0.2.254",  # RFC 5737 non-routable TEST-NET-1
        auto_detect_printer_ip=False,
        enable_snmp=True,
        enable_ipp=True,
        enable_spooler=False,
    )
    tracker = JobTracker(db_path=tmp_path / "offline.db")
    coord = MonitorCoordinator(settings=settings, job_tracker=tracker)
    coord.ews.timeout = 0.6
    coord.snmp.timeout = 0.4
    coord.ipp.timeout = 0.6
    snap = coord.poll_once()
    coord.close()
    assert snap.online is False
    assert snap.state == PrinterState.OFFLINE
    assert any(a.category == "offline" for a in snap.alerts)


def test_fresh_install_defaults_and_empty_ip_resilience(tmp_path: Path):
    fresh = AppSettings()
    fresh.clamp()
    assert fresh.printer_ip == ""
    assert fresh.windows_printer_name == ""
    assert fresh.preferred_printer_serial == ""
    assert fresh.preferred_printer_hostname == ""
    assert fresh.auto_detect_printer_ip is True
    assert fresh.language == "fr"

    # When auto-detect is disabled and IP is empty, poll_once must stay safe & offline
    fresh.auto_detect_printer_ip = False
    fresh.enable_spooler = False
    tracker = JobTracker(db_path=tmp_path / "fresh_offline.db")
    coord = MonitorCoordinator(settings=fresh, job_tracker=tracker)
    snap = coord.poll_once()
    coord.close()
    assert snap.online is False
    assert snap.state == PrinterState.OFFLINE
    assert snap.printer_ip == ""
    assert any(a.category == "offline" for a in snap.alerts)


def test_mobile_web_server_and_phonebox_payloads():
    import requests
    from src.mobile.phonebox_client import PhoneBoxBridge
    from src.mobile.web_server import MobileWebServer

    srv = MobileWebServer(port=0, printer_ip="192.168.1.58")
    # Pick a free high port
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]

    ok, err = srv.start(port=free_port)
    assert ok, err
    try:
        snap = PrinterSnapshot(
            timestamp=datetime.now().astimezone(),
            online=True,
            state=PrinterState.READY,
            state_reason="Plotter ready",
            printer_ip="192.168.1.58",
            jobs_completed=20,
        )
        srv.publish_snapshot(snap)
        sess = requests.Session()
        sess.trust_env = False
        r_html = sess.get(f"http://127.0.0.1:{free_port}/", timeout=3)
        assert r_html.status_code == 200
        assert "HP DesignJet T630" in r_html.text

        r_json = sess.get(f"http://127.0.0.1:{free_port}/api/snapshot", timeout=3)
        assert r_json.status_code == 200
        data = r_json.json()
        assert data["online"] is True
        assert data["jobs_completed"] == 20

        r_manifest = sess.get(f"http://127.0.0.1:{free_port}/manifest.json", timeout=3)
        assert r_manifest.status_code == 200
    finally:
        srv.stop()

    # Verify PhoneBox bridge enqueues expected keys cleanly without crashing when offline
    pb = PhoneBoxBridge(enabled=True, base_url="http://127.0.0.1:1")
    pb.push_snapshot(snap)
    pb.send_notification(
        AlertEvent(
            title="Print Job Finished",
            message="Plan.dwg printed",
            severity=AlertSeverity.INFO,
            category="job_finished",
        )
    )
    pb.close()
