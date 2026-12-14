"""Built-in read-only LAN Mobile Web Dashboard (PWA + SSE) for phones & PhoneBox Web Widget."""

from __future__ import annotations

import json
import logging
import queue
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

from src.alerts.notifier import AlertEvent
from src.mobile.serializer import get_lan_ip, snapshot_to_dict
from src.models import PrinterSnapshot

logger = logging.getLogger(__name__)

PLOTTER_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect x="4" y="4" width="56" height="56" rx="14" fill="#1E293B" stroke="#334155" stroke-width="2"/>
  <rect x="16" y="12" width="32" height="7" rx="3" fill="#94A3B8"/>
  <rect x="11" y="19" width="42" height="15" rx="4" fill="#E2E8F0"/>
  <rect x="17" y="32" width="30" height="17" rx="2" fill="#FFFFFF"/>
  <line x1="21" y1="37" x2="43" y2="37" stroke="#3B82F6" stroke-width="2.2"/>
  <line x1="21" y1="42" x2="36" y2="42" stroke="#3B82F6" stroke-width="2.2"/>
  <line x1="21" y1="46" x2="40" y2="46" stroke="#3B82F6" stroke-width="2.2"/>
  <circle cx="51" cy="51" r="8" fill="#22C55E" stroke="#0F172A" stroke-width="2.5"/>
</svg>"""

MANIFEST_JSON = json.dumps(
    {
        "name": "HP DesignJet T630 Monitor",
        "short_name": "T630 Monitor",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0F141B",
        "theme_color": "#0F141B",
        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
    }
)

MOBILE_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0F141B">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.json">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<title>HP DesignJet T630 — Moniteur Mobile</title>
<style>
  :root {
    --bg: #0F141B; --card: #161D27; --card2: #1C2532; --border: #263244;
    --text: #F1F5F9; --text2: #CBD5E1; --muted: #8A99AE;
    --accent: #3B82F6; --ok: #22C55E; --ok-bg: #122B20;
    --warn: #F59E0B; --warn-bg: #2E2311; --err: #EF4444; --err-bg: #33161B;
    --info: #38BDF8; --info-bg: #12263A; --neutral: #94A3B8; --neutral-bg: #1E293B;
  }
  body.light {
    --bg: #F3F6FA; --card: #FFFFFF; --card2: #F8FAFC; --border: #DCE3EE;
    --text: #0F172A; --text2: #334155; --muted: #64748B;
    --accent: #2563EB; --ok: #15803D; --ok-bg: #DCFCE7;
    --warn: #B45309; --warn-bg: #FEF3C7; --err: #DC2626; --err-bg: #FEE2E2;
    --info: #0369A1; --info-bg: #E0F2FE; --neutral: #475569; --neutral-bg: #E2E8F0;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text); font-size: 14px; line-height: 1.4;
    padding-bottom: max(20px, env(safe-area-inset-bottom));
  }
  header {
    position: sticky; top: 0; z-index: 20;
    background: var(--card); border-bottom: 1px solid var(--border);
    padding: 12px 14px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
  }
  body.embed header { padding: 8px 10px; }
  .h-title { flex: 1; min-width: 170px; }
  .h-title h1 { font-size: 16px; font-weight: 700; }
  .h-sub { font-size: 11px; color: var(--muted); }
  .pills { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
  .pill {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700;
    border: 1px solid currentColor; white-space: nowrap;
  }
  .p-ok { color: var(--ok); background: var(--ok-bg); }
  .p-info { color: var(--info); background: var(--info-bg); }
  .p-warn { color: var(--warn); background: var(--warn-bg); }
  .p-err { color: var(--err); background: var(--err-bg); }
  .p-neutral { color: var(--neutral); background: var(--neutral-bg); }
  .btn {
    background: var(--card2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 5px 10px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .btn.active { border-color: var(--accent); color: var(--info); }
  main { max-width: 960px; margin: 0 auto; padding: 12px; display: flex; flex-direction: column; gap: 12px; }
  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 13px;
  }
  .card-hdr { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; }
  .sec-title { font-size: 11px; font-weight: 800; letter-spacing: 0.5px; color: var(--muted); text-transform: uppercase; }
  .kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
  @media (max-width: 560px) { .kpis { grid-template-columns: repeat(2, 1fr); } }
  .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 11px 12px; }
  .kpi-val { font-size: 24px; font-weight: 800; margin-top: 2px; }
  .kpi-sub { font-size: 11px; color: var(--muted); }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  @media (max-width: 720px) { .grid2 { grid-template-columns: 1fr; } }
  .alert-row {
    padding: 8px 10px; border-radius: 8px; border: 1px solid; font-size: 12px;
    display: flex; justify-content: space-between; gap: 8px; margin-bottom: 6px;
  }
  .alert-row:last-child { margin-bottom: 0; }
  .job-name { font-size: 15px; font-weight: 700; word-break: break-word; }
  .job-folder { font-size: 11px; color: var(--muted); word-break: break-all; margin-top: 2px; }
  .bar-track {
    width: 100%; height: 9px; background: var(--bg); border: 1px solid var(--border);
    border-radius: 999px; overflow: hidden; margin: 9px 0 6px;
  }
  .bar-fill { height: 100%; border-radius: 999px; transition: width 0.35s ease; }
  .bar-indet {
    width: 40%; background: var(--accent);
    animation: slide 1.4s infinite ease-in-out;
  }
  @keyframes slide { 0% { margin-left: -40%; } 100% { margin-left: 100%; } }
  .meta-line { display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; font-size: 12px; color: var(--muted); }
  .sub-box {
    background: var(--card2); border: 1px solid var(--border);
    border-radius: 8px; padding: 9px 10px; margin-top: 9px;
  }
  .tiles { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  @media (max-width: 520px) { .tiles { grid-template-columns: repeat(2, 1fr); } }
  .tile-k { font-size: 10px; font-weight: 700; color: var(--muted); letter-spacing: 0.4px; }
  .tile-v { font-size: 12px; font-weight: 600; margin-top: 2px; }
  .sheets { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
  .q-row {
    background: var(--card); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 10px; display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-top: 6px;
  }
  .ink-row { margin-bottom: 9px; }
  .ink-row:last-child { margin-bottom: 0; }
  .ink-top { display: flex; justify-content: space-between; align-items: center; font-size: 12px; font-weight: 600; }
  .swatch { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; vertical-align: middle; }
  .media-row {
    background: var(--card2); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 10px; display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 7px;
  }
  .media-row:last-child { margin-bottom: 0; }
  .hist-item {
    border-top: 1px solid var(--border); padding: 9px 0;
    display: flex; justify-content: space-between; align-items: flex-start; gap: 10px;
  }
  .hist-item:first-child { border-top: none; padding-top: 2px; }
  .hist-fn { font-weight: 600; font-size: 13px; word-break: break-word; }
  .hist-meta { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .search {
    width: 100%; background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 10px; font-size: 13px; margin-bottom: 8px;
  }
  #toast-wrap {
    position: fixed; bottom: 14px; left: 12px; right: 12px; z-index: 50;
    display: flex; flex-direction: column; gap: 6px; pointer-events: none; max-width: 440px; margin: 0 auto;
  }
  .toast {
    background: var(--card); border: 1px solid var(--accent); border-left: 4px solid var(--accent);
    border-radius: 10px; padding: 10px 12px; box-shadow: 0 8px 24px rgba(0,0,0,0.4);
    font-size: 12px; pointer-events: auto;
  }
  .toast.err { border-color: var(--err); }
  .toast.warn { border-color: var(--warn); }
  footer { text-align: center; font-size: 11px; color: var(--muted); padding: 6px 12px 14px; }
</style>
</head>
<body>
<header>
  <div class="h-title">
    <h1 id="model">HP DesignJet T630 36-in</h1>
    <div class="h-sub" id="sub">Connexion au moniteur PC...</div>
  </div>
  <div class="pills">
    <span class="pill p-neutral" id="conn-pill">Connexion</span>
    <span class="pill p-neutral" id="state-pill">...</span>
    <button class="btn" id="sound-btn" title="Son et vibration lors des alertes">🔔 Alertes</button>
    <button class="btn" id="theme-btn">☀</button>
  </div>
</header>

<main>
  <section id="alerts-card" class="card" style="display:none"></section>

  <section class="kpis">
    <div class="kpi"><div class="sec-title" id="t-wait">En attente</div><div class="kpi-val" id="k-wait">—</div><div class="kpi-sub" id="ts-wait">File Windows</div></div>
    <div class="kpi"><div class="sec-title" id="t-done">Terminées</div><div class="kpi-val" id="k-done" style="color:var(--ok)">—</div><div class="kpi-sub" id="ts-done">Confirmées</div></div>
    <div class="kpi"><div class="sec-title" id="t-fail">Échecs / Annul.</div><div class="kpi-val" id="k-fail">—</div><div class="kpi-sub" id="ts-fail">Historique</div></div>
    <div class="kpi"><div class="sec-title" id="t-imp">Impressions</div><div class="kpi-val" id="k-imp">—</div><div class="kpi-sub" id="ts-imp">Compteur SNMP</div></div>
  </section>

  <section class="card">
    <div class="card-hdr">
      <span class="sec-title" id="t-active">Tâches d'impression actives</span>
      <div class="pills" id="active-pills"></div>
    </div>
    <div id="active-body"><div class="h-sub">En attente des données en direct...</div></div>
  </section>

  <div class="grid2">
    <section class="card">
      <div class="card-hdr">
        <span class="sec-title" id="t-inks">Cartouches d'encre (HP 712)</span>
        <span class="h-sub" id="ink-src"></span>
      </div>
      <div id="inks-body"></div>
      <div class="h-sub" id="printhead-lbl" style="margin-top:8px"></div>
    </section>

    <section class="card">
      <div class="card-hdr">
        <span class="sec-title" id="t-media">Rouleau &amp; papier</span>
        <span class="pill p-neutral" id="roll-pill">—</span>
      </div>
      <div id="media-body"></div>
    </section>
  </div>

  <section class="card" id="history-card">
    <div class="card-hdr">
      <span class="sec-title" id="t-hist">Historique vérifié</span>
      <span class="h-sub" id="hist-count"></span>
    </div>
    <input class="search" id="hist-search" type="search" placeholder="Rechercher un fichier, statut ou utilisateur...">
    <div id="hist-body"></div>
  </section>
</main>

<footer id="footer-sources">Connexion au flux en direct...</footer>
<div id="toast-wrap"></div>

<script>
const params = new URLSearchParams(location.search);
if (params.get('embed') === '1') {
  document.body.classList.add('embed');
  document.getElementById('history-card').style.display = 'none';
}

const savedTheme = localStorage.getItem('t630_theme') || 'dark';
if (savedTheme === 'light') document.body.classList.add('light');
const themeBtn = document.getElementById('theme-btn');
themeBtn.textContent = document.body.classList.contains('light') ? '🌙' : '☀';
themeBtn.onclick = () => {
  document.body.classList.toggle('light');
  const isL = document.body.classList.contains('light');
  localStorage.setItem('t630_theme', isL ? 'light' : 'dark');
  themeBtn.textContent = isL ? '🌙' : '☀';
};

let soundOn = localStorage.getItem('t630_sound') === '1';
const soundBtn = document.getElementById('sound-btn');
function updateSoundBtn() {
  soundBtn.classList.toggle('active', soundOn);
  const isEn = lastSnap && lastSnap.lang === 'en';
  soundBtn.textContent = soundOn ? (isEn ? '🔔 Alerts ON' : '🔔 Alertes ON') : (isEn ? '🔕 Alerts' : '🔕 Alertes');
}
updateSoundBtn();
soundBtn.onclick = () => {
  soundOn = !soundOn;
  localStorage.setItem('t630_sound', soundOn ? '1' : '0');
  updateSoundBtn();
  if (soundOn) {
    if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission();
    beep(660, 0.09);
  }
};

function beep(freq, dur) {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator(); const gain = ctx.createGain();
    osc.type = 'sine'; osc.frequency.value = freq; gain.gain.value = 0.08;
    osc.connect(gain); gain.connect(ctx.destination);
    osc.start(); osc.stop(ctx.currentTime + dur);
  } catch (e) {}
}

function showToast(ev) {
  const wrap = document.getElementById('toast-wrap');
  const el = document.createElement('div');
  const sev = (ev.severity || 'Info').toLowerCase();
  el.className = 'toast ' + (sev === 'critical' || sev === 'error' ? 'err' : sev === 'warning' ? 'warn' : '');
  el.innerHTML = '<strong>' + esc(ev.title) + '</strong><div style="margin-top:2px;color:var(--text2)">' + esc(ev.message) + '</div>';
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 7000);
  if (soundOn) {
    if (navigator.vibrate) navigator.vibrate(sev === 'critical' || sev === 'error' ? [180, 80, 180] : [100]);
    beep(sev === 'critical' || sev === 'error' ? 420 : 740, 0.14);
    if ('Notification' in window && Notification.permission === 'granted') {
      try { new Notification(ev.title, { body: ev.message, icon: '/icon.svg' }); } catch (e) {}
    }
  }
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function statusClass(st) {
  const s = (st || '').toLowerCase();
  if (s === 'ready' || s === 'printed') return 'p-ok';
  if (s === 'printing' || s === 'verifying') return 'p-info';
  if (s === 'warning' || s === 'paused' || s === 'cancelled') return 'p-warn';
  if (s === 'error' || s === 'failed') return 'p-err';
  return 'p-neutral';
}

let lastSnap = null;
document.getElementById('hist-search').addEventListener('input', () => { if (lastSnap) renderHistory(lastSnap); });

function render(s) {
  lastSnap = s;
  const fr = s.lang !== 'en';
  updateSoundBtn();
  document.getElementById('t-wait').textContent = fr ? 'En attente' : 'Waiting';
  document.getElementById('ts-wait').textContent = fr ? 'File Windows' : 'Spooler queue';
  document.getElementById('t-done').textContent = fr ? 'Terminées' : 'Completed';
  document.getElementById('ts-done').textContent = fr ? 'Confirmées' : 'Verified';
  document.getElementById('t-fail').textContent = fr ? 'Échecs / Annul.' : 'Failed / Cancel';
  document.getElementById('ts-fail').textContent = fr ? 'Historique' : 'History';
  document.getElementById('t-imp').textContent = 'Impressions';
  document.getElementById('ts-imp').textContent = fr ? 'Compteur SNMP' : 'Hardware count';
  document.getElementById('t-active').textContent = fr ? "Tâches d'impression actives" : 'Active Print Jobs';
  document.getElementById('t-inks').textContent = fr ? "Cartouches d'encre (HP 712)" : 'Ink Cartridges (HP 712)';
  document.getElementById('t-media').textContent = fr ? 'Rouleau & papier' : 'Paper Roll & Media';
  document.getElementById('t-hist').textContent = fr ? 'Historique vérifié' : 'Verified Job History';
  document.getElementById('hist-search').placeholder = fr ? 'Rechercher un fichier, statut ou utilisateur...' : 'Search filename, status, or user...';

  document.getElementById('model').textContent = s.model_name || 'HP DesignJet T630 36-in';
  document.getElementById('sub').textContent = `${s.printer_ip} · ${fr ? 'Màj' : 'Updated'} ${s.time_short || '—'}`;
  const cp = document.getElementById('conn-pill');
  cp.className = 'pill ' + (s.online ? 'p-ok' : 'p-err');
  cp.textContent = s.online ? (fr ? '● EN LIGNE' : '● ONLINE') : (fr ? '● HORS LIGNE' : '● OFFLINE');
  const sp = document.getElementById('state-pill');
  sp.className = 'pill ' + statusClass(s.state);
  sp.textContent = (s.state_label || s.state || '—').toUpperCase();

  // Alerts
  const ac = document.getElementById('alerts-card');
  if (s.alerts && s.alerts.length) {
    ac.style.display = 'block';
    ac.innerHTML = s.alerts.map(a => {
      const sev = a.severity.toLowerCase();
      const cls = (sev === 'critical' || sev === 'error') ? 'p-err' : (sev === 'warning' && a.notifiable ? 'p-warn' : 'p-info');
      return `<div class="alert-row ${cls}"><div><strong>${esc(a.title)}</strong> — ${esc(a.message)}</div><span style="opacity:.75">${esc(a.source)}</span></div>`;
    }).join('');
  } else {
    ac.style.display = 'none';
  }

  // KPIs
  document.getElementById('k-wait').textContent = s.jobs_waiting;
  document.getElementById('k-done').textContent = s.jobs_completed;
  const kf = document.getElementById('k-fail');
  kf.textContent = s.jobs_failed_or_cancelled;
  kf.style.color = s.jobs_failed_or_cancelled > 0 ? 'var(--err)' : '';
  document.getElementById('k-imp').textContent = s.total_impressions != null ? Number(s.total_impressions).toLocaleString(fr ? 'fr-FR' : 'en-US') : '—';

  // Active jobs
  const jobs = s.active_jobs || [];
  const ap = document.getElementById('active-pills');
  const ab = document.getElementById('active-body');
  if (!jobs.length) {
    ap.innerHTML = `<span class="pill ${s.online ? 'p-ok' : 'p-neutral'}">${s.online ? (fr ? 'Inactif' : 'Idle') : (fr ? 'Hors ligne' : 'Offline')}</span>`;
    ab.innerHTML = `<div class="job-name">${s.online ? (fr ? 'Aucune impression en cours' : 'No active print job') : (fr ? 'Imprimante inaccessible' : 'Printer unreachable')}</div><div class="h-sub" style="margin-top:4px">${s.online ? (fr ? 'Le traceur est prêt pour vos plans AutoCAD.' : 'Plotter is idle and ready.') : esc(s.last_error)}</div>`;
  } else {
    const j0 = jobs[0];
    ap.innerHTML = (jobs.length > 1 ? `<span class="pill p-info">${jobs.length} ${fr ? 'tâches actives' : 'Active Jobs'}</span>` : '') +
      `<span class="pill ${statusClass(j0.status)}">${esc(j0.status_label || j0.status)}</span>`;

    const barHtml = j0.progress_percent != null
      ? `<div class="bar-fill" style="width:${j0.progress_percent}%;background:var(--accent)"></div>`
      : (j0.status === 'Printing' ? `<div class="bar-fill bar-indet"></div>` : `<div class="bar-fill" style="width:0%"></div>`);

    let sheetsHtml = '';
    const totalSheets = j0.total_pages > 1 ? j0.total_pages : (j0.copies > 1 ? j0.copies : 0);
    if (totalSheets >= 2 && totalSheets <= 16) {
      const done = Math.min(totalSheets, j0.hardware_sheets_done || 0);
      const pills = [];
      for (let i = 1; i <= totalSheets; i++) {
        const sh = fr ? 'Feuille' : 'Sheet';
        if (i <= done) pills.push(`<span class="pill p-ok">${sh} ${i} ✓</span>`);
        else if (i === done + 1 && j0.status === 'Printing') pills.push(`<span class="pill p-info">${sh} ${i} ${fr ? 'Impression' : 'Printing'}</span>`);
        else if (i <= j0.pages_printed) pills.push(`<span class="pill p-info" style="opacity:.8">${sh} ${i} ${fr ? 'En tampon' : 'Buffered'}</span>`);
        else pills.push(`<span class="pill p-neutral">${sh} ${i} ${fr ? 'En attente' : 'Waiting'}</span>`);
      }
      sheetsHtml = `<div class="sub-box"><div class="tile-k">${fr ? 'PROGRESSION PAR FEUILLE' : 'PER-SHEET PROGRESS'} (${done}/${totalSheets} · ${fr ? 'spouleur' : 'sent'} ${j0.pages_printed}/${totalSheets})</div><div class="sheets">${pills.join('')}</div></div>`;
    }

    const dims = (j0.paper_width_mm && j0.paper_length_mm) ? `${j0.paper_width_mm} × ${j0.paper_length_mm} mm` : '';
    const paper = j0.paper_form ? (dims ? `${j0.paper_form} (${dims})` : j0.paper_form) : (dims || (fr ? 'Rouleau / Défaut' : 'Roll / Default'));
    const settings = [j0.color_mode, j0.resolution, j0.orientation].filter(Boolean).join(' · ') || (fr ? 'Défaut' : 'Default');
    const sheetsTxt = j0.total_pages > 0
      ? (j0.hardware_sheets_done > 0 ? `${j0.hardware_sheets_done}/${j0.total_pages} ${fr ? 'imprimées' : 'printed'}` : `${j0.pages_printed}/${j0.total_pages} ${fr ? 'envoyées' : 'sent'}`)
      : (j0.pages_printed > 0 ? `${j0.pages_printed} ${fr ? 'envoyées' : 'sent'}` : '—');
    const elapsedTxt = j0.eta ? `${j0.elapsed} (${fr ? 'Restant' : 'ETA'} ~${j0.eta})` : (j0.elapsed || '—');
    const userTxt = [j0.user_name, j0.started_at].filter(Boolean).join(' · ') || '—';
    const qTxt = [j0.spooler_job_id ? `#${j0.spooler_job_id}` : '', j0.datatype, j0.printer_job_state].filter(Boolean).join(' · ') || '—';

    let extraHtml = '';
    if (jobs.length > 1) {
      extraHtml = `<div class="sub-box"><div class="tile-k">${fr ? 'TÂCHES SUIVANTES' : 'NEXT IN QUEUE'} (${jobs.length - 1})</div>` +
        jobs.slice(1).map((ej, idx) => {
          const meta = [ej.paper_form, ej.copies > 1 ? `${ej.copies} copies` : (ej.total_pages ? `${ej.total_pages} p.` : ''), ej.color_mode, ej.resolution].filter(Boolean).join(' · ');
          return `<div class="q-row"><div><div class="hist-fn">#${ej.queue_position || idx + 2} ${esc(ej.filename)}</div><div class="hist-meta">${esc(meta || ej.progress_label)}</div></div><span class="pill ${statusClass(ej.status)}">${esc(ej.status_label || ej.status)}</span></div>`;
        }).join('') + `</div>`;
    }

    ab.innerHTML = `
      <div class="job-name">${esc(j0.filename)}</div>
      ${j0.folder_path ? `<div class="job-folder">${esc(j0.folder_path)}</div>` : ''}
      <div class="bar-track">${barHtml}</div>
      <div class="meta-line"><span>${esc(j0.progress_label)}</span><span>${esc(j0.source)}</span></div>
      ${sheetsHtml}
      <div class="sub-box"><div class="tiles">
        <div><div class="tile-k">${fr ? 'FORMAT / PAPIER' : 'PAPER / FORM'}</div><div class="tile-v">${esc(paper)}</div></div>
        <div><div class="tile-k">${fr ? 'FEUILLES / COPIES' : 'SHEETS / COPIES'}</div><div class="tile-v">${esc(sheetsTxt)}${j0.copies > 1 ? ` (${j0.copies} copies)` : ''}</div></div>
        <div><div class="tile-k">${fr ? 'PARAMÈTRES' : 'SETTINGS'}</div><div class="tile-v">${esc(settings)}</div></div>
        <div><div class="tile-k">${fr ? 'DURÉE / RESTANT' : 'ELAPSED / ETA'}</div><div class="tile-v">${esc(elapsedTxt)}</div></div>
        <div><div class="tile-k">${fr ? 'UTILISATEUR' : 'USER / TIME'}</div><div class="tile-v">${esc(userTxt)}</div></div>
        <div><div class="tile-k">${fr ? 'FILE / TRACEUR' : 'QUEUE / HW'}</div><div class="tile-v">${esc(qTxt)}</div></div>
      </div></div>
      ${extraHtml}`;
  }

  // Inks
  const inks = s.inks || [];
  document.getElementById('ink-src').textContent = inks.length ? inks[0].level_source : '';
  document.getElementById('inks-body').innerHTML = inks.length ? inks.map(c => {
    const pct = c.level_percent != null ? c.level_percent : 0;
    const barCol = c.is_critical ? 'var(--err)' : (c.color_code === 'K' && !document.body.classList.contains('light') ? '#94A3B8' : c.hex_color);
    const pctCol = c.is_critical ? 'var(--err)' : (c.is_low ? 'var(--warn)' : 'var(--text)');
    return `<div class="ink-row">
      <div class="ink-top">
        <span><span class="swatch" style="background:${c.hex_color};border:1px solid #64748B"></span>${esc(c.name)} (${esc(c.color_code)})${c.part_number ? ` · ${esc(c.part_number)}` : ''}</span>
        <span style="color:${pctCol};font-weight:800">${c.level_percent != null ? pct + '%' : 'N/D'}</span>
      </div>
      <div class="bar-track" style="margin:5px 0 2px"><div class="bar-fill" style="width:${pct}%;background:${barCol}"></div></div>
    </div>`;
  }).join('') : `<div class="h-sub">${fr ? 'Aucune donnée encre' : 'No ink data'}</div>`;

  document.getElementById('printhead-lbl').textContent = s.printhead && s.printhead.product_number
    ? `${fr ? "Tête d'impression" : 'Printhead'} : ${s.printhead.product_number} · ${fr ? 'État' : 'State'} : ${s.printhead.state.toUpperCase()}`
    : '';

  // Media
  const media = s.media_sources || [];
  const roll = media.find(m => m.is_roll);
  const rp = document.getElementById('roll-pill');
  if (roll) {
    rp.className = 'pill ' + (roll.is_loaded ? 'p-ok' : 'p-err');
    rp.textContent = roll.is_loaded ? (fr ? 'Rouleau chargé' : 'Roll Loaded') : (fr ? 'ROULEAU VIDE' : 'ROLL EMPTY');
  } else {
    rp.className = 'pill p-neutral'; rp.textContent = '—';
  }
  document.getElementById('media-body').innerHTML = media.length ? media.map(m => {
    const dims = m.width_mm ? `${m.width_mm} mm${m.width_inches ? ` (${m.width_inches} ${fr ? 'po' : 'in'})` : ''}` : '';
    const sub = [m.media_type, dims, `${fr ? 'état' : 'state'} : ${m.tray_state}`].filter(Boolean).join(' · ');
    const pillCls = m.is_loaded ? 'p-ok' : (m.is_roll ? 'p-err' : 'p-neutral');
    const pillTxt = m.is_loaded ? (fr ? 'Prêt' : 'Ready') : (m.is_roll ? (fr ? 'VIDE' : 'EMPTY') : (fr ? 'Vide' : 'Empty'));
    return `<div class="media-row"><div><div style="font-weight:700;font-size:13px">${esc(m.display_name)}</div><div class="hist-meta">${esc(sub)}</div></div><span class="pill ${pillCls}">${pillTxt}</span></div>`;
  }).join('') : `<div class="h-sub">${fr ? 'Aucune info papier' : 'No media info'}</div>`;

  renderHistory(s);

  document.getElementById('footer-sources').innerHTML = (s.sources || []).map(x =>
    `<span style="margin-right:10px"><span style="color:${x.ok ? 'var(--ok)' : 'var(--err)'}">●</span> ${esc(x.name)}${x.ok && x.latency_ms != null ? ` (${x.latency_ms}ms)` : ''}</span>`
  ).join('');
}

function renderHistory(s) {
  const fr = s.lang !== 'en';
  const q = (document.getElementById('hist-search').value || '').trim().toLowerCase();
  const list = (s.job_history || []).filter(r => !q || `${r.filename} ${r.status_label || r.status} ${r.user_name} ${r.paper_form}`.toLowerCase().includes(q));
  document.getElementById('hist-count').textContent = `${list.length} ${fr ? 'tâches' : 'jobs'}`;
  document.getElementById('hist-body').innerHTML = list.slice(0, 35).map(r => {
    const bits = [
      r.finished_at || r.submitted_at,
      r.duration && r.duration !== '—' ? r.duration : '',
      r.pages_printed ? `${r.pages_printed} ${fr ? 'f.' : 'sh'}` : '',
      r.paper_form || r.media_source,
      r.ink_used_ml != null ? `${r.ink_used_ml.toFixed(2)} mL` : '',
      r.data_source
    ].filter(Boolean).join(' · ');
    return `<div class="hist-item"><div><div class="hist-fn">${esc(r.filename)}</div><div class="hist-meta">${esc(bits)}</div></div><span class="pill ${statusClass(r.status)}">${esc(r.status_label || r.status)}</span></div>`;
  }).join('') || `<div class="h-sub">${fr ? 'Aucune tâche correspondante' : 'No matching jobs'}</div>`;
}

async function fetchInitial() {
  try {
    const r = await fetch('/api/snapshot');
    if (r.ok) { const d = await r.json(); if (d && d.timestamp) render(d); }
  } catch (e) {}
}

function connectStream() {
  const es = new EventSource('/api/stream');
  es.addEventListener('snapshot', e => { try { render(JSON.parse(e.data)); } catch (err) {} });
  es.addEventListener('alert', e => { try { showToast(JSON.parse(e.data)); } catch (err) {} });
  es.onerror = () => { es.close(); setTimeout(() => { fetchInitial(); connectStream(); }, 3000); };
}

fetchInitial();
connectStream();
setInterval(fetchInitial, 15000);
</script>
</body>
</html>
"""


class MobileWebServer:
    """Embedded read-only LAN HTTP + SSE server for mobile browsers & PhoneBox Web Widget."""

    def __init__(self, port: int = 8780, printer_ip: str = ""):
        self.port = port
        self.printer_ip = printer_ip
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._latest_json: str = json.dumps({"online": False, "state": "Starting", "alerts": [], "active_jobs": [], "inks": [], "media_sources": [], "job_history": [], "sources": []})
        self._clients: set[queue.Queue[tuple[str, str]]] = set()
        self.last_error: str = ""

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def get_lan_url(self) -> str:
        ip = get_lan_ip(self.printer_ip)
        return f"http://{ip}:{self.port}/"

    def get_embed_url(self) -> str:
        return f"{self.get_lan_url()}?embed=1"

    def start(self, port: Optional[int] = None) -> tuple[bool, str]:
        if port is not None:
            self.port = port
        self.stop()
        self.last_error = ""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                logger.debug("MobileHTTP: " + format, *args)

            def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                if path in ("/", "/index.html"):
                    self._send_bytes(MOBILE_DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/api/snapshot":
                    with outer._lock:
                        payload = outer._latest_json.encode("utf-8")
                    self._send_bytes(payload, "application/json; charset=utf-8")
                elif path == "/manifest.json":
                    self._send_bytes(MANIFEST_JSON.encode("utf-8"), "application/manifest+json; charset=utf-8")
                elif path == "/icon.svg":
                    self._send_bytes(PLOTTER_ICON_SVG.encode("utf-8"), "image/svg+xml")
                elif path == "/api/stream":
                    self._handle_sse()
                else:
                    self._send_bytes(b"Not Found", "text/plain", HTTPStatus.NOT_FOUND)

            def _handle_sse(self) -> None:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

                q: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=24)
                with outer._lock:
                    outer._clients.add(q)
                    initial = outer._latest_json
                try:
                    self.wfile.write(f"event: snapshot\ndata: {initial}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while outer._server is not None:
                        try:
                            ev_name, data = q.get(timeout=20)
                            chunk = f"event: {ev_name}\ndata: {data}\n\n".encode("utf-8")
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except queue.Empty:
                            # Keep-alive comment
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    with outer._lock:
                        outer._clients.discard(q)

        try:
            server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
            server.daemon_threads = True
            self._server = server
            self._thread = threading.Thread(
                target=server.serve_forever, name="MobileWebServer", daemon=True
            )
            self._thread.start()
            logger.info("Mobile web dashboard listening on %s", self.get_lan_url())
            return True, ""
        except OSError as exc:
            self.last_error = str(exc)
            logger.error("Failed to start mobile web dashboard on port %s: %s", self.port, exc)
            return False, str(exc)

    def stop(self) -> None:
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        with self._lock:
            self._clients.clear()

    def _broadcast(self, event_name: str, json_payload: str) -> None:
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait((event_name, json_payload))
            except Exception:
                pass

    def publish_snapshot(self, snapshot: PrinterSnapshot) -> None:
        payload = json.dumps(snapshot_to_dict(snapshot))
        with self._lock:
            self._latest_json = payload
        self._broadcast("snapshot", payload)

    def publish_alert(self, event: AlertEvent) -> None:
        payload = json.dumps(
            {
                "title": event.title,
                "message": event.message,
                "severity": event.severity.value,
                "category": event.category,
            }
        )
        self._broadcast("alert", payload)
