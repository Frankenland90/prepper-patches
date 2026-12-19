#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funk-tbeam-kachel.py (funk-tbeam-1)

Integriert eine eigene, aus- und einklappbare Wettersonden-T-Beam-Kachel auf /funk:
  1. Neues Modul /home/fmg/prepper-dashboard/tbeam_status.py:
     - Hintergrund-Poller (60 s, Lazy-Start, Timeout 4 s, 2-Fail-Anti-Flatter-Puffer)
       fuer http://192.168.178.102/status.json und /live.json.
     - SQLite-WAL-Historie tbeam_batt_log (24 h Aufbewahrung) in lagezentrum.db.
     - 18650-Li-Ion-Entladekurve (4,20 V = 100 % bis 3,30 V = 0 %), 30-Min.-Trend,
       Betriebsmodus (Netzstrom / Laedt / Batteriebetrieb / Akku niedrig),
       Restlaufzeit-Schaetzung im Akkubetrieb, ehrlicher Akku-Gesundheitscheck
       (ohne erfundene SoH-Prozentzahl) und 3h-Inline-SVG-Verlaufskurve.
     - Letzte empfangene Sonde aus sonden_log (MEZ/MESZ) + Link zu /wetter & Web-UI.
     - JSON-API GET /api/funk/tbeam (rein lesend).
     - Technikstoerungen am T-Beam bleiben strikt auf /funk (nie Lage /).
  2. Minimaler Hook in dashboard.py (vor if __name__ == "__main__":):
     - Fuegt <div class="card full" id="tbeamFunkCard"> ins .grid auf /funk ein
       (laeuft VOR zusatzinfo._zi_after) und registriert GET /api/funk/tbeam.
  3. Regel funk.tbeam in zusatzinfo.py (RULES["/funk"]):
     - Kopfzeile (Titel + Status-Chips) immer sichtbar, Detailbereich (.tb-detail)
       serverseitig in zusatzinfo.json klappbar + persistiert.
  4. /home/fmg/fullcheck.sh:
     - Aktualisiert automatisch DASH_SHA16 und DASH_BYTES (mit Backup & Rollback).

Aufruf:
  python3 apply-funk-tbeam-kachel.py --selftest
  sudo python3 apply-funk-tbeam-kachel.py
"""
import argparse
import hashlib
import http.client
import json
import os
import pwd
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

MARKER = "funk-tbeam-1"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
DEFAULT_FULLCHECK = "/home/fmg/fullcheck.sh"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
SERVICE = "prepper-dashboard"
CHECK_PATHS = ("/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk", "/api/funk/tbeam")

# =============================================================================
# 1. Modul tbeam_status.py
# =============================================================================
TBEAM_MODULE_SRC = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tbeam_status.py (funk-tbeam-1)

Live-Status, 18650-Akku-Analyse, 3h-SVG-Verlaufskurve und /funk-Kachel fuer den
TTGO T-Beam Wettersonden-Empfaenger (rdzTTGOsonde, Standard 192.168.178.102).
Rein lesend gegen den T-Beam; schreibt nur minuetliche Spannungspunkte in
lagezentrum.db (Tabelle tbeam_batt_log, WAL, 24 h Aufbewahrung).
Technikstoerungen bleiben strikt auf /funk und aendern nie die Lage auf /.
"""
import datetime
import html as _html
import json
import os
import re
import sqlite3
import statistics
import threading
import time
import urllib.request

try:
    from zoneinfo import ZoneInfo
    _TZ_BERLIN = ZoneInfo("Europe/Berlin")
except Exception:
    _TZ_BERLIN = None

MARKER = "funk-tbeam-1"
DEFAULT_BASE_URL = "http://192.168.178.102"
DEFAULT_DB_PATH = "/home/fmg/prepper-dashboard/lagezentrum.db"
POLL_INTERVAL_S = 60.0
HTTP_TIMEOUT_S = 4.0
RETENTION_S = 24 * 3600
CHART_WINDOW_S = 3 * 3600

# 18650 Li-Ion Entladekurve (Abschaltgrenze 3,30 V)
_SOC_CURVE = (
    (3.30, 0.0),
    (3.40, 5.0),
    (3.50, 12.0),
    (3.60, 24.0),
    (3.70, 40.0),
    (3.80, 56.0),
    (3.90, 70.0),
    (4.00, 82.0),
    (4.10, 92.0),
    (4.20, 100.0),
)

_LOCK = threading.Lock()
_CFG = {
    "base_url": os.environ.get("TBEAM_URL", DEFAULT_BASE_URL).rstrip("/"),
    "db_path": DEFAULT_DB_PATH,
}
_STATE = {
    "online": None,
    "fail_streak": 0,
    "latency_ms": None,
    "last_ok_ts": None,
    "last_poll_ts": None,
    "last_err": "",
    "poll_count": 0,
    "data": {},
}
_BG_STARTED = False
_BG_STOP = threading.Event()

_RE_UPTIME = re.compile(r"Uptime:\s*([^,<]+)", re.I)
_RE_WIFI_UP = re.compile(r"WiFi\s+uptime:\s*([^,<]+)", re.I)
_RE_BATT = re.compile(r"Batt:\s*([0-9]+(?:[.,][0-9]+)?)\s*V", re.I)
_RE_ONBOARD_GPS = re.compile(r"On-board\s+GPS:\s*([^<]+)", re.I)
_RE_GPS_VALID = re.compile(r"(?:^|<br>|\n)\s*GPS:\s*valid=(\d+)", re.I)
_RE_STATION_POS = re.compile(
    r"Using\s+station\s+position:\s*valid=(\d+)\s+lat=([\-0-9.]+)\s+lon=([\-0-9.]+)", re.I
)
_RE_BOARD = re.compile(r"\(([^()]+(?:\([^()]*\)[^()]*)?)\)")

_DIV_RE = re.compile(r"<div\b[^>]*>|</div\s*>", re.I)
_GRID_RE = re.compile(r"""<div\b[^>]*\bclass=["'](?:[^"']*\s)?grid(?:\s[^"']*)?["'][^>]*>""", re.I)
_CARD_RE = re.compile(r"""<div\b[^>]*\bclass=["'](?:[^"']*\s)?card(?:\s[^"']*)?["']""", re.I)


def _resolve_db_path():
    p = _CFG.get("db_path")
    if p:
        return p
    try:
        import database as _db
        if getattr(_db, "DB_PATH", None):
            return _db.DB_PATH
    except Exception:
        pass
    return DEFAULT_DB_PATH


def configure(base_url=None, db_path=None):
    """Konfiguration anpassen (z.B. fuer Tests). Wirft nie."""
    try:
        with _LOCK:
            if base_url is not None:
                _CFG["base_url"] = str(base_url).rstrip("/")
            if db_path is not None:
                _CFG["db_path"] = str(db_path)
    except Exception:
        pass


def reset_state():
    """Setzt In-Memory-Zustand zurueck (fuer Tests)."""
    with _LOCK:
        _STATE.update({
            "online": None,
            "fail_streak": 0,
            "latency_ms": None,
            "last_ok_ts": None,
            "last_poll_ts": None,
            "last_err": "",
            "poll_count": 0,
            "data": {},
        })


def _fmt_de(val, decimals=2):
    try:
        return ("%." + str(decimals) + "f") % float(val)
    except Exception:
        return "–"


def _fmt_de_comma(val, decimals=2):
    return _fmt_de(val, decimals).replace(".", ",")


def _fmt_ts_berlin(ts):
    """Formatiert Unix-Timestamp in Europe/Berlin mit MEZ/MESZ-Kuerzel."""
    if not ts:
        return "–"
    try:
        if _TZ_BERLIN is not None:
            dt = datetime.datetime.fromtimestamp(float(ts), tz=_TZ_BERLIN)
            tz_name = dt.tzname() or "MEZ"
            if tz_name == "CET":
                tz_name = "MEZ"
            elif tz_name == "CEST":
                tz_name = "MESZ"
            return dt.strftime("%d.%m. %H:%M ") + tz_name
        lt = time.localtime(float(ts))
        return time.strftime("%d.%m. %H:%M", lt)
    except Exception:
        return "–"


def batt_v_to_soc(v):
    """Stueckweise lineare 18650-Li-Ion-Entladekurve (3,30 V = 0 % .. 4,20 V = 100 %)."""
    if v is None:
        return None
    try:
        fv = float(v)
    except Exception:
        return None
    if fv <= _SOC_CURVE[0][0]:
        return 0.0
    if fv >= _SOC_CURVE[-1][0]:
        return 100.0
    for i in range(len(_SOC_CURVE) - 1):
        v0, s0 = _SOC_CURVE[i]
        v1, s1 = _SOC_CURVE[i + 1]
        if v0 <= fv <= v1:
            return round(s0 + (fv - v0) / (v1 - v0) * (s1 - s0), 1)
    return 100.0


def _clean_board(raw):
    s = str(raw or "").strip()
    if not s:
        return "TTGO T-Beam"
    m = _RE_BOARD.search(s)
    if m:
        inner = m.group(1)
        inner = inner.split(",")[0].strip()
        inner = inner.replace("(V", "V").replace(")", "").strip()
        return inner or s
    return s


def parse_status_live(status_obj, live_obj=None):
    """Parst /status.json und /live.json von rdzTTGOsonde. Wirft nie."""
    out = {
        "version_id": "",
        "full_id": "",
        "board": "TTGO T-Beam",
        "uptime": "",
        "wifi_uptime": "",
        "batt_v": None,
        "gps_hw": "",
        "gps_fix": False,
        "station_lat": None,
        "station_lon": None,
        "station_alt": None,
        "gps_sats": 0,
        "chasemapper_raw": "",
        "chasemapper_active": False,
        "sonde_type": "",
        "sonde_id": "",
        "sonde_ser": "",
        "sonde_frame": 0,
        "sonde_sats": 0,
        "freq_mhz": None,
        "rssi_raw": None,
        "rssi_dbm": None,
        "afc": 0,
        "launchsite": "",
        "res": None,
        "receiving": False,
    }
    try:
        if isinstance(status_obj, dict):
            meta = status_obj.get("meta") if isinstance(status_obj.get("meta"), dict) else {}
            out["version_id"] = str(meta.get("versionId") or "").strip()
            out["full_id"] = str(meta.get("fullId") or out["version_id"] or "").strip()
            out["board"] = _clean_board(meta.get("board"))

            ttgo = str(status_obj.get("TTGO") or "")
            m = _RE_UPTIME.search(ttgo)
            if m:
                out["uptime"] = m.group(1).strip()
            m = _RE_WIFI_UP.search(ttgo)
            if m:
                out["wifi_uptime"] = m.group(1).strip()
            m = _RE_BATT.search(ttgo)
            if m:
                try:
                    out["batt_v"] = round(float(m.group(1).replace(",", ".")), 3)
                except Exception:
                    pass

            gps_str = str(status_obj.get("GPS") or "")
            m = _RE_ONBOARD_GPS.search(gps_str)
            if m:
                out["gps_hw"] = m.group(1).strip()
            m = _RE_GPS_VALID.search(gps_str)
            if m:
                out["gps_fix"] = (m.group(1) == "1")
            m = _RE_STATION_POS.search(gps_str)
            if m:
                try:
                    out["station_lat"] = float(m.group(2))
                    out["station_lon"] = float(m.group(3))
                except Exception:
                    pass

            cm = str(status_obj.get("Chasemapper") or "").strip()
            out["chasemapper_raw"] = cm
            out["chasemapper_active"] = cm.lower().startswith("active")
    except Exception:
        pass

    try:
        if isinstance(live_obj, dict):
            sd = live_obj.get("sonde") if isinstance(live_obj.get("sonde"), dict) else {}
            out["sonde_type"] = str(sd.get("type") or "").strip()
            out["sonde_id"] = str(sd.get("id") or "").strip()
            out["sonde_ser"] = str(sd.get("ser") or "").strip()
            try:
                out["sonde_frame"] = int(sd.get("frame") or 0)
            except Exception:
                out["sonde_frame"] = 0
            try:
                out["sonde_sats"] = int(sd.get("sats") or 0)
            except Exception:
                out["sonde_sats"] = 0
            if sd.get("freq") is not None:
                try:
                    out["freq_mhz"] = round(float(sd.get("freq")), 3)
                except Exception:
                    pass
            if sd.get("rssi") is not None:
                try:
                    rr = float(sd.get("rssi"))
                    out["rssi_raw"] = rr
                    out["rssi_dbm"] = round(-0.5 * rr if rr > 0 else rr, 1)
                except Exception:
                    pass
            try:
                out["afc"] = int(round(float(sd.get("afc") or 0)))
            except Exception:
                out["afc"] = 0
            out["launchsite"] = str(sd.get("launchsite") or "").strip()
            out["res"] = sd.get("res")
            out["receiving"] = bool(
                (out["sonde_ser"] or out["sonde_id"]) and (out["sonde_frame"] > 0 or out["res"] == 0)
            )

            lg = live_obj.get("gps") if isinstance(live_obj.get("gps"), dict) else {}
            if lg.get("lat") is not None and out["station_lat"] is None:
                try:
                    out["station_lat"] = float(lg.get("lat"))
                except Exception:
                    pass
            if lg.get("lon") is not None and out["station_lon"] is None:
                try:
                    out["station_lon"] = float(lg.get("lon"))
                except Exception:
                    pass
            if lg.get("alt") is not None:
                try:
                    out["station_alt"] = int(round(float(lg.get("alt"))))
                except Exception:
                    pass
            if lg.get("sat") is not None:
                try:
                    out["gps_sats"] = int(lg.get("sat") or 0)
                except Exception:
                    pass
    except Exception:
        pass
    return out


# =============================================================================
# SQLite WAL Historie (tbeam_batt_log) & letzte Sonde aus sonden_log
# =============================================================================
def _db_connect():
    db_path = _resolve_db_path()
    con = sqlite3.connect(db_path, timeout=5.0)
    try:
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    return con


def _ensure_table(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS tbeam_batt_log ("
        "ts INTEGER PRIMARY KEY, batt_v REAL, online INTEGER)"
    )


def record_batt_point(ts, batt_v, online, prune=False):
    """Speichert einen Messpunkt in tbeam_batt_log (WAL). Wirft nie."""
    try:
        con = _db_connect()
        try:
            _ensure_table(con)
            con.execute(
                "INSERT OR REPLACE INTO tbeam_batt_log (ts, batt_v, online) VALUES (?, ?, ?)",
                (int(ts), None if batt_v is None else float(batt_v), 1 if online else 0),
            )
            if prune:
                con.execute("DELETE FROM tbeam_batt_log WHERE ts < ?", (int(ts) - RETENTION_S,))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def load_batt_history(window_s=RETENTION_S, now_ts=None):
    """Laedt (ts, batt_v) Punkte mit gueltiger Spannung im Zeitfenster. Wirft nie."""
    now = int(now_ts if now_ts is not None else time.time())
    try:
        con = _db_connect()
        try:
            _ensure_table(con)
            rows = con.execute(
                "SELECT ts, batt_v FROM tbeam_batt_log "
                "WHERE ts >= ? AND batt_v IS NOT NULL ORDER BY ts ASC",
                (now - int(window_s),),
            ).fetchall()
            return [(int(r[0]), float(r[1])) for r in rows]
        finally:
            con.close()
    except Exception:
        return []


def load_last_sonde():
    """Liest die zuletzt empfangene Sonde aus sonden_log (nur lesend). Wirft nie."""
    try:
        db_path = _resolve_db_path()
        if not os.path.isfile(db_path):
            return None
        con = sqlite3.connect(db_path, timeout=5.0)
        try:
            con.execute("PRAGMA busy_timeout=5000")
            row = con.execute(
                "SELECT serial, typ, freq_mhz, startort, status, last_ts "
                "FROM sonden_log ORDER BY last_ts DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            return {
                "serial": str(row[0] or ""),
                "typ": str(row[1] or ""),
                "freq_mhz": float(row[2]) if row[2] is not None else None,
                "startort": str(row[3] or ""),
                "status": str(row[4] or ""),
                "last_ts": float(row[5]) if row[5] is not None else None,
            }
        finally:
            con.close()
    except Exception:
        return None


# =============================================================================
# Akku-Analyse: Trend, Modus, Restlaufzeit, ehrlicher Gesundheitscheck
# =============================================================================
def analyze_battery(batt_v, points_24h, now_ts=None):
    """Analysiert 18650-Spannung und 24h-Historie ehrlich ohne erfundene SoH-%."""
    now = float(now_ts if now_ts is not None else time.time())
    pts = sorted(
        [(float(t), float(v)) for t, v in (points_24h or []) if v is not None and t <= now + 60],
        key=lambda x: x[0],
    )
    soc = batt_v_to_soc(batt_v)

    if batt_v is None:
        return {
            "batt_v": None,
            "soc_pct": None,
            "trend_30m_v": None,
            "trend_text": "–",
            "mode": "unknown",
            "mode_label": "Keine Akkudaten",
            "mode_level": "muted",
            "runtime_text": "–",
            "runtime_h": None,
            "health_text": "Noch zu wenig Daten (wird über 24 h gelernt)",
            "health_level": "muted",
            "hist_min": 0.0,
        }

    fv = float(batt_v)
    hist_min = (now - pts[0][0]) / 60.0 if pts else 0.0

    # 30-Min.-Trend: bevorzugt Median im Fenster [now-35m .. now-25m], Fallback >= 5 Min.
    ref_v = None
    ref_dt_min = 0.0
    win30 = [p for p in pts if (now - 35 * 60) <= p[0] <= (now - 25 * 60)]
    if win30:
        ref_v = statistics.median([p[1] for p in win30])
        ref_dt_min = (now - statistics.median([p[0] for p in win30])) / 60.0
    else:
        cand = [p for p in pts if (now - 45 * 60) <= p[0] <= (now - 5 * 60)]
        if cand:
            ref_v = cand[0][1]
            ref_dt_min = (now - cand[0][0]) / 60.0

    trend_30m = None
    if ref_v is not None and ref_dt_min >= 5.0:
        raw_dv = fv - ref_v
        scale = min(2.0, 30.0 / max(ref_dt_min, 15.0))
        trend_30m = round(raw_dv * scale, 4)

    # Trend-Text
    if trend_30m is None:
        trend_text = "Trend wird gesammelt…"
    else:
        sign = "+" if trend_30m >= 0 else ""
        if trend_30m >= 0.015:
            arrow = "↗ steigend"
        elif trend_30m <= -0.015:
            arrow = "↘ fallend"
        else:
            arrow = "→ stabil"
        trend_text = "%s (%s%s V / 30 Min.)" % (arrow, sign, _fmt_de_comma(trend_30m, 2))

    # Betriebsmodus
    if fv < 3.60 and not (trend_30m is not None and trend_30m >= 0.03):
        mode, mode_label, mode_level = "low", "Akku niedrig", "red"
    elif trend_30m is not None and (trend_30m >= 0.025 or (fv < 4.12 and trend_30m >= 0.015)):
        mode, mode_label, mode_level = "charging", "Lädt", "blue"
    elif (trend_30m is not None and trend_30m <= -0.020) or (
        fv < 3.90 and hist_min >= 15.0 and not (trend_30m is not None and trend_30m >= 0.015)
    ):
        mode, mode_label, mode_level = "battery", "Batteriebetrieb", "yellow"
    elif fv >= 4.10 and (trend_30m is None or trend_30m > -0.020):
        mode, mode_label, mode_level = "mains", "Netzstrom", "green"
    elif hist_min < 5.0:
        mode, mode_label, mode_level = "collecting", "Trend wird gesammelt…", "muted"
    else:
        mode, mode_label, mode_level = "mains_stable", "Stabil · Netz/Erhaltung", "green"

    # Restlaufzeit bis 3,30 V (nur im Batteriebetrieb / Akku niedrig!)
    runtime_h = None
    drop_per_h = None
    discharge_dt_min = 0.0
    if mode in ("mains", "mains_stable"):
        runtime_text = "Netzstrom"
    elif mode == "charging":
        runtime_text = "Lädt (am Netz)"
    elif mode in ("battery", "low"):
        d_cand = [p for p in pts if (now - 60 * 60) <= p[0] <= (now - 15 * 60)]
        if d_cand and soc is not None:
            old_ts, old_v = d_cand[0]
            old_soc = batt_v_to_soc(old_v)
            dt_h = (now - old_ts) / 3600.0
            discharge_dt_min = dt_h * 60.0
            if old_soc is not None and dt_h >= 0.25:
                delta_soc = soc - old_soc
                if delta_soc < -0.5:
                    drop_per_h = (-delta_soc) / dt_h
                    runtime_h = round(max(0.2, min(36.0, soc / drop_per_h)), 1)
                    runtime_text = "~%s h bis 3,30 V" % _fmt_de_comma(runtime_h, 1)
                else:
                    runtime_text = "Entladerate noch gering"
            else:
                runtime_text = "Wird berechnet (min. 15 Min. Entladung)"
        else:
            runtime_text = "Wird berechnet (min. 15 Min. Entladung)"
    else:
        runtime_text = "Trend wird gesammelt…"

    # Ehrlicher 18650-Akku-Gesundheitscheck (keine erfundene SoH-%-Zahl!)
    max_v_24h = max([p[1] for p in pts] + [fv])
    span_h = (pts[-1][0] - pts[0][0]) / 3600.0 if len(pts) >= 2 else 0.0
    fast_drop = bool(
        mode in ("battery", "low")
        and drop_per_h is not None
        and discharge_dt_min >= 30.0
        and (100.0 / drop_per_h) < 6.0
    )
    if fast_drop:
        health_text = "Akku prüfen (schneller Spannungsabfall)"
        health_level = "yellow"
    elif span_h >= 3.0 and max_v_24h < 4.05 and mode in ("mains", "mains_stable"):
        health_text = "Akku prüfen (Ladeschluss < 4,05 V)"
        health_level = "yellow"
    elif max_v_24h >= 4.12:
        health_text = "Unauffällig (Ladeschluss ok)"
        health_level = "green"
    else:
        health_text = "Noch zu wenig Daten (wird über 24 h gelernt)"
        health_level = "muted"

    return {
        "batt_v": round(fv, 2),
        "soc_pct": int(round(soc)) if soc is not None else None,
        "trend_30m_v": trend_30m,
        "trend_text": trend_text,
        "mode": mode,
        "mode_label": mode_label,
        "mode_level": mode_level,
        "runtime_text": runtime_text,
        "runtime_h": runtime_h,
        "health_text": health_text,
        "health_level": health_level,
        "hist_min": round(hist_min, 1),
    }


# =============================================================================
# 3h-SVG-Verlaufskurve (Inline-SVG, keine externen Libs)
# =============================================================================
def render_batt_svg(points_3h, now_ts=None, mode="collecting"):
    """Rendert kompakte 3h-Spannungskurve als Inline-SVG (3,30 V .. 4,25 V)."""
    now = float(now_ts if now_ts is not None else time.time())
    t_start = now - CHART_WINDOW_S
    w, h = 360.0, 96.0
    ml, mr, mt, mb = 36.0, 10.0, 14.0, 18.0
    pw = w - ml - mr
    ph = h - mt - mb
    v_min, v_max = 3.30, 4.25

    def _y(v):
        cv = max(v_min, min(v_max, float(v)))
        return mt + (v_max - cv) / (v_max - v_min) * ph

    def _x(t):
        ct = max(t_start, min(now, float(t)))
        return ml + (ct - t_start) / CHART_WINDOW_S * pw

    colors = {
        "mains": "#22c55e",
        "mains_stable": "#22c55e",
        "charging": "#38bdf8",
        "battery": "#f59e0b",
        "low": "#ef4444",
    }
    stroke = colors.get(mode, "#94a3b8")

    parts = [
        '<svg viewBox="0 0 360 96" width="100%" height="96" role="img" '
        'aria-label="T-Beam Akkuspannung letzte 3 Stunden" '
        'style="display:block;max-width:100%;background:#0f172a;border:1px solid #1e293b;border-radius:8px">'
    ]

    # Horizontale Referenzlinien
    for rv, lbl, col, dash in (
        (4.20, "4,2V", "#334155", ""),
        (3.90, "3,9V", "#334155", ""),
        (3.60, "3,6V", "#f59e0b", ' stroke-dasharray="3,3"'),
        (3.30, "3,3V", "#ef4444", ' stroke-dasharray="2,2"'),
    ):
        yy = _y(rv)
        parts.append(
            '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1"%s opacity="0.65"/>'
            % (ml, yy, w - mr, yy, col, dash)
        )
        parts.append(
            '<text x="%.1f" y="%.1f" fill="#94a3b8" font-size="8.5" text-anchor="end">%s</text>'
            % (ml - 4, yy + 3, lbl)
        )

    # X-Achse Beschriftung
    for frac, lbl in ((0.0, "-3h"), (1.0 / 3.0, "-2h"), (2.0 / 3.0, "-1h"), (1.0, "Jetzt")):
        xx = ml + frac * pw
        anc = "start" if frac == 0.0 else ("end" if frac == 1.0 else "middle")
        parts.append(
            '<text x="%.1f" y="%.1f" fill="#94a3b8" font-size="8.5" text-anchor="%s">%s</text>'
            % (xx, h - 4, anc, lbl)
        )

    pts = sorted(
        [(float(t), float(v)) for t, v in (points_3h or []) if v is not None and t >= t_start - 60],
        key=lambda x: x[0],
    )
    if len(pts) < 2:
        parts.append(
            '<text x="%.1f" y="%.1f" fill="#94a3b8" font-size="10" text-anchor="middle">'
            'Verlauf sammelt sich (1 Punkt/Min.)</text>' % (ml + pw / 2.0, mt + ph / 2.0 + 3)
        )
    else:
        coords = " ".join("%.1f,%.1f" % (_x(t), _y(v)) for t, v in pts)
        parts.append(
            '<polyline fill="none" stroke="%s" stroke-width="2" stroke-linejoin="round" '
            'stroke-linecap="round" points="%s"/>' % (stroke, coords)
        )
        lx, ly = _x(pts[-1][0]), _y(pts[-1][1])
        parts.append('<circle cx="%.1f" cy="%.1f" r="3" fill="%s"/>' % (lx, ly, stroke))
        vmin_o = min(v for _, v in pts)
        vmax_o = max(v for _, v in pts)
        parts.append(
            '<text x="%.1f" y="10.5" fill="#cbd5e1" font-size="8.5" text-anchor="end">'
            'Min %s V · Max %s V</text>'
            % (w - mr, _fmt_de_comma(vmin_o, 2), _fmt_de_comma(vmax_o, 2))
        )

    parts.append("</svg>")
    return "".join(parts)


# =============================================================================
# Poller (HTTP GET /status.json + /live.json, 2-Fail-Anti-Flatter)
# =============================================================================
def _http_get_json(url, timeout=HTTP_TIMEOUT_S):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "prepper-tbeam/1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(65536).decode("utf-8", errors="replace")
        return json.loads(raw)


def poll_once(now_ts=None):
    """Fuehrt genau einen Poll gegen den T-Beam aus. Wirft nie."""
    now = float(now_ts if now_ts is not None else time.time())
    with _LOCK:
        base_url = _CFG["base_url"]
    t0 = time.monotonic()
    err = ""
    status_obj = None
    live_obj = None
    try:
        status_obj = _http_get_json(base_url + "/status.json", timeout=HTTP_TIMEOUT_S)
        try:
            live_obj = _http_get_json(base_url + "/live.json", timeout=HTTP_TIMEOUT_S)
        except Exception:
            live_obj = None
    except Exception as exc:
        err = "%s: %s" % (type(exc).__name__, str(exc)[:120])

    lat_ms = int(round((time.monotonic() - t0) * 1000.0))

    with _LOCK:
        _STATE["poll_count"] += 1
        _STATE["last_poll_ts"] = now
        prune = (_STATE["poll_count"] % 10 == 0)

        if isinstance(status_obj, dict):
            parsed = parse_status_live(status_obj, live_obj)
            _STATE["fail_streak"] = 0
            _STATE["online"] = True
            _STATE["latency_ms"] = lat_ms
            _STATE["last_ok_ts"] = now
            _STATE["last_err"] = ""
            _STATE["data"] = parsed
            batt_v = parsed.get("batt_v")
            record_online = True
        else:
            _STATE["fail_streak"] += 1
            _STATE["last_err"] = err or "keine Antwort"
            if _STATE["fail_streak"] >= 2:
                _STATE["online"] = False
                batt_v = None
                record_online = False
            else:
                # 1 einzelner Fehler: Anti-Flatter haelt vorherigen Online-Zustand
                batt_v = None
                record_online = None

    if record_online is True:
        record_batt_point(now, batt_v, True, prune=prune)
    elif record_online is False:
        record_batt_point(now, None, False, prune=prune)

    return get_snapshot(trigger_poll=False, now_ts=now)


def _bg_loop():
    while not _BG_STOP.is_set():
        try:
            poll_once()
        except Exception:
            pass
        _BG_STOP.wait(POLL_INTERVAL_S)


def ensure_started():
    """Startet den Hintergrund-Poller genau einmal (Daemon-Thread)."""
    global _BG_STARTED
    with _LOCK:
        if _BG_STARTED:
            return
        _BG_STARTED = True
    try:
        t = threading.Thread(target=_bg_loop, name="tbeam-poller", daemon=True)
        t.start()
    except Exception:
        pass


def get_snapshot(trigger_poll=True, now_ts=None):
    """Liefert den vollstaendigen, JSON-serialisierbaren T-Beam-Status."""
    now = float(now_ts if now_ts is not None else time.time())
    if trigger_poll:
        ensure_started()
        with _LOCK:
            need = (_STATE["last_poll_ts"] is None)
        if need:
            try:
                poll_once(now_ts=now)
            except Exception:
                pass

    with _LOCK:
        st = dict(_STATE)
        data = dict(_STATE.get("data") or {})
        base_url = _CFG["base_url"]

    pts_24h = load_batt_history(RETENTION_S, now_ts=now)
    pts_3h = [(t, v) for t, v in pts_24h if t >= now - CHART_WINDOW_S]
    batt = analyze_battery(data.get("batt_v"), pts_24h, now_ts=now)
    last_sonde = load_last_sonde()

    return {
        "marker": MARKER,
        "online": bool(st.get("online")) if st.get("online") is not None else False,
        "known": st.get("online") is not None,
        "fail_streak": int(st.get("fail_streak") or 0),
        "latency_ms": st.get("latency_ms"),
        "last_ok_ts": st.get("last_ok_ts"),
        "last_ok_text": _fmt_ts_berlin(st.get("last_ok_ts")),
        "last_poll_ts": st.get("last_poll_ts"),
        "last_err": st.get("last_err") or "",
        "web_url": base_url,
        "data": data,
        "battery": batt,
        "points_3h_count": len(pts_3h),
        "points_3h": pts_3h,
        "last_sonde": last_sonde,
    }


def api_payload():
    """Kompakte JSON-API-Antwort fuer GET /api/funk/tbeam."""
    snap = get_snapshot(trigger_poll=True)
    out = dict(snap)
    out.pop("points_3h", None)
    return out


# =============================================================================
# HTML-Rendering & Injektion in /funk
# =============================================================================
TB_CSS = """<style id="tbeam-funk-css">
#tbeamFunkCard{grid-column:1/-1;min-width:0;max-width:100%;box-sizing:border-box}
#tbeamFunkCard .tb-head{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;align-items:center}
#tbeamFunkCard .tb-chip{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;font-size:.82rem;font-weight:600;border:1px solid #334155;background:#0f172a;color:#e2e8f0;line-height:1.3}
#tbeamFunkCard .tb-chip.ok{border-color:#166534;background:rgba(34,197,94,.12);color:#86efac}
#tbeamFunkCard .tb-chip.blue{border-color:#075985;background:rgba(56,189,248,.12);color:#7dd3fc}
#tbeamFunkCard .tb-chip.warn{border-color:#a16207;background:rgba(245,158,11,.14);color:#fde047}
#tbeamFunkCard .tb-chip.bad{border-color:#991b1b;background:rgba(239,68,68,.15);color:#fca5a5}
#tbeamFunkCard .tb-chip.muted{border-color:#334155;background:rgba(148,163,184,.08);color:#cbd5e1}
#tbeamFunkCard .tb-detail{margin-top:10px}
#tbeamFunkCard .tb-hr{border:0;border-top:1px solid #1e293b;margin:10px 0}
#tbeamFunkCard .tb-sec{font-size:.8rem;font-weight:700;letter-spacing:.03em;text-transform:uppercase;color:#94a3b8;margin:0 0 6px}
#tbeamFunkCard .tb-kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:6px 14px;font-size:.88rem;line-height:1.4}
#tbeamFunkCard .tb-kv .k{color:#94a3b8;font-size:.78rem;display:block}
#tbeamFunkCard .tb-kv .v{color:#e2e8f0;font-weight:600;word-break:break-word}
#tbeamFunkCard .tb-svg-wrap{margin-top:8px}
#tbeamFunkCard .tb-foot{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;font-size:.84rem;color:#cbd5e1}
#tbeamFunkCard a.tb-link{color:#93c5fd;text-decoration:none;font-weight:600}
#tbeamFunkCard a.tb-link:hover{text-decoration:underline}
</style>"""


def _esc(s):
    return _html.escape("" if s is None else str(s), quote=True)


def render_card_html(snap=None, now_ts=None):
    """Rendert <div class="card full" id="tbeamFunkCard">...</div> fuer /funk."""
    try:
        if snap is None:
            snap = get_snapshot(trigger_poll=True, now_ts=now_ts)
        now = float(now_ts if now_ts is not None else time.time())
        online = bool(snap.get("online"))
        data = snap.get("data") or {}
        batt = snap.get("battery") or {}
        last_sonde = snap.get("last_sonde")

        # Chip 1: Erreichbarkeit
        if online:
            lat = snap.get("latency_ms")
            c_reach = '<span class="tb-chip ok">● Online%s</span>' % (
                (" · %d ms" % lat) if lat is not None else ""
            )
        else:
            zuletzt = snap.get("last_ok_text")
            c_reach = '<span class="tb-chip bad tb-alert-r">● Offline%s</span>' % (
                (" · Zuletzt %s" % _esc(zuletzt)) if zuletzt and zuletzt != "–" else ""
            )

        # Chip 2: Strom & Akku
        mode = batt.get("mode") or "unknown"
        bv = batt.get("batt_v")
        bv_s = ("%s V" % _fmt_de_comma(bv, 2)) if bv is not None else "–"
        if not online and bv is None:
            c_batt = '<span class="tb-chip muted">🔋 Keine Akkudaten</span>'
        elif mode == "low":
            rt = batt.get("runtime_text")
            extra = (" · " + rt) if rt and rt.startswith("~") else ""
            c_batt = '<span class="tb-chip bad tb-alert-r">🔴 Akku niedrig · %s%s</span>' % (_esc(bv_s), _esc(extra))
        elif mode == "battery":
            rt = batt.get("runtime_text")
            extra = (" (" + rt + ")") if rt and rt.startswith("~") else ""
            c_batt = '<span class="tb-chip warn tb-alert-y">⚠ Batteriebetrieb · %s%s</span>' % (_esc(bv_s), _esc(extra))
        elif mode == "charging":
            c_batt = '<span class="tb-chip blue">⚡ Lädt · %s</span>' % _esc(bv_s)
        elif mode in ("mains", "mains_stable"):
            lbl = "Netzstrom" if mode == "mains" else "Stabil · Netz"
            c_batt = '<span class="tb-chip ok">🔌 %s · %s</span>' % (lbl, _esc(bv_s))
        else:
            c_batt = '<span class="tb-chip muted">🔋 %s · %s</span>' % (_esc(bv_s), _esc(batt.get("mode_label") or "Sammelt…"))

        # Chip 3: Empfang / Scan
        freq = data.get("freq_mhz")
        freq_s = ("%s MHz" % _fmt_de_comma(freq, 2)) if freq is not None else ""
        site = data.get("launchsite") or ""
        styp = data.get("sonde_type") or ""
        if online and data.get("receiving"):
            c_rx = '<span class="tb-chip ok">📡 Empfängt %s · %s</span>' % (_esc(styp or "Sonde"), _esc(freq_s))
        elif online and freq_s:
            site_part = (" · " + _esc(site)) if site else ""
            c_rx = '<span class="tb-chip muted">📡 Scannt %s%s</span>' % (_esc(freq_s), site_part)
        else:
            c_rx = '<span class="tb-chip muted">📡 Kein Live-Scan</span>'

        # Detail 1: Strom & Akku + 3h SVG
        soc = batt.get("soc_pct")
        soc_s = ("%s V (ca. %d %%)" % (bv_s, soc)) if (bv is not None and soc is not None) else bv_s
        svg = render_batt_svg(snap.get("points_3h") or [], now_ts=now, mode=mode)

        # Detail 2: Funk & Weiterleitung
        rssi_dbm = data.get("rssi_dbm")
        rssi_s = ("%s dBm" % _fmt_de_comma(rssi_dbm, 1)) if rssi_dbm is not None else "–"
        afc = data.get("afc")
        afc_s = ("%+d Hz" % afc) if isinstance(afc, int) and afc != 0 else "0 Hz"
        cm_raw = data.get("chasemapper_raw") or "–"
        freq_full = ("%s MHz%s" % (_fmt_de_comma(freq, 2), (" · " + site) if site else "")) if freq is not None else "–"
        udp_last = _fmt_ts_berlin(last_sonde["last_ts"]) if (last_sonde and last_sonde.get("last_ts")) else "noch kein Paket"

        # Detail 3: System & GPS
        fw = " · ".join(x for x in (data.get("board"), data.get("full_id")) if x) or "–"
        up_s = data.get("uptime") or "–"
        wup_s = data.get("wifi_uptime") or "–"
        gps_hw = data.get("gps_hw") or "–"
        fix_s = "Fix aktiv (%d Sat)" % int(data.get("gps_sats") or 0) if data.get("gps_fix") else "kein Fix (Festposition aktiv)"
        if data.get("station_lat") is not None and data.get("station_lon") is not None:
            alt_s = (" · %d m" % data["station_alt"]) if data.get("station_alt") is not None else ""
            pos_s = "%.4f, %.4f%s" % (data["station_lat"], data["station_lon"], alt_s)
        else:
            pos_s = "–"

        # Detail 4: Letzte Sonde & Links
        if last_sonde:
            ls_parts = [
                last_sonde.get("typ") or "Sonde",
                last_sonde.get("startort") or "",
                ("%s MHz" % _fmt_de_comma(last_sonde["freq_mhz"], 2)) if last_sonde.get("freq_mhz") else "",
                _fmt_ts_berlin(last_sonde.get("last_ts")),
            ]
            ls_txt = " · ".join(p for p in ls_parts if p)
        else:
            ls_txt = "Noch keine Sonde im Log"

        web_url = snap.get("web_url") or DEFAULT_BASE_URL
        web_host = re.sub(r"^https?://", "", web_url).split("/")[0]

        return (
            '<div class="card full" id="tbeamFunkCard">'
            '<div class="title">🎈 Wettersonden · T-Beam (400–406 MHz)</div>'
            '<div class="tb-head">' + c_reach + c_batt + c_rx + '</div>'
            '<div class="tb-detail">'
            '<hr class="tb-hr">'
            '<div class="tb-sec">Strom &amp; Akku (18650)</div>'
            '<div class="tb-kv">'
            '<div><span class="k">Spannung &amp; Ladestand</span><span class="v">' + _esc(soc_s) + '</span></div>'
            '<div><span class="k">30-Min.-Trend</span><span class="v">' + _esc(batt.get("trend_text") or "–") + '</span></div>'
            '<div><span class="k">Restlaufzeit</span><span class="v">' + _esc(batt.get("runtime_text") or "–") + '</span></div>'
            '<div><span class="k">Akku-Gesundheitscheck</span><span class="v">' + _esc(batt.get("health_text") or "–") + '</span></div>'
            '</div>'
            '<div class="tb-svg-wrap">' + svg + '</div>'
            '<hr class="tb-hr">'
            '<div class="tb-sec">Funk &amp; Weiterleitung</div>'
            '<div class="tb-kv">'
            '<div><span class="k">Aktueller Kanal</span><span class="v">' + _esc(freq_full) + '</span></div>'
            '<div><span class="k">Signal / Rauschen</span><span class="v">' + _esc(rssi_s) + ' · AFC ' + _esc(afc_s) + '</span></div>'
            '<div><span class="k">Chasemapper (UDP)</span><span class="v">' + _esc(cm_raw) + '</span></div>'
            '<div><span class="k">Letztes UDP-Paket (Pi)</span><span class="v">' + _esc(udp_last) + '</span></div>'
            '</div>'
            '<hr class="tb-hr">'
            '<div class="tb-sec">System &amp; Onboard-GPS</div>'
            '<div class="tb-kv">'
            '<div><span class="k">Gerät &amp; Firmware</span><span class="v">' + _esc(fw) + '</span></div>'
            '<div><span class="k">Laufzeit / WLAN</span><span class="v">' + _esc(up_s) + ' / ' + _esc(wup_s) + '</span></div>'
            '<div><span class="k">Onboard-GPS</span><span class="v">' + _esc(gps_hw) + ' (' + _esc(fix_s) + ')</span></div>'
            '<div><span class="k">Stationsposition</span><span class="v">' + _esc(pos_s) + '</span></div>'
            '</div>'
            '<hr class="tb-hr">'
            '<div class="tb-foot">'
            '<div><strong>Letzte Sonde:</strong> ' + _esc(ls_txt) + ' · <a class="tb-link" href="/wetter">Sonden auf /wetter →</a></div>'
            '<div><a class="tb-link" href="' + _esc(web_url) + '" target="_blank" rel="noopener">T-Beam Web-UI (' + _esc(web_host) + ') ↗</a></div>'
            '</div>'
            '</div>'
            '</div>'
        )
    except Exception:
        return (
            '<div class="card full" id="tbeamFunkCard">'
            '<div class="title">🎈 Wettersonden · T-Beam (400–406 MHz)</div>'
            '<div class="tb-head"><span class="tb-chip muted">Status vorübergehend nicht lesbar</span></div>'
            '<div class="tb-detail"></div></div>'
        )


def _find_close(body, start):
    d = 0
    for m in _DIV_RE.finditer(body, start):
        if m.group(0).startswith("</"):
            d -= 1
            if d == 0:
                return m.start()
        else:
            d += 1
    return -1


def _find_main_grid(body):
    best = None
    for m in _GRID_RE.finditer(body):
        e = _find_close(body, m.start())
        if e < 0:
            continue
        n = len(_CARD_RE.findall(body, m.end(), e))
        if best is None or n > best[0]:
            best = (n, m.start(), e)
    return (best[1], best[2]) if best else None


def inject_into_funk_html(html_text, snap=None, now_ts=None):
    """Fuegt die T-Beam-Kachel ins Haupt-.grid von /funk ein (idempotent). Wirft nie."""
    try:
        if not isinstance(html_text, str) or 'id="tbeamFunkCard"' in html_text:
            return html_text
        g = _find_main_grid(html_text)
        if not g:
            return html_text
        card = render_card_html(snap=snap, now_ts=now_ts)
        out = html_text[:g[1]] + card + html_text[g[1]:]
        if 'id="tbeam-funk-css"' not in out:
            h = out.find("</head>")
            if h >= 0:
                out = out[:h] + TB_CSS + out[h:]
            else:
                b = out.rfind("</body>")
                if b >= 0:
                    out = out[:b] + TB_CSS + out[b:]
        return out
    except Exception:
        return html_text


def install(app):
    """Registriert GET /api/funk/tbeam und den /funk-after_request-Haken (VOR zusatzinfo)."""
    try:
        from flask import jsonify, request as _rq

        ensure_started()

        if not any(getattr(r, "rule", "") == "/api/funk/tbeam" for r in app.url_map.iter_rules()):
            def _tbeam_api():
                try:
                    r = jsonify(api_payload())
                    r.headers["Cache-Control"] = "no-store"
                    return r
                except Exception as exc:
                    r = jsonify({"ok": False, "error": type(exc).__name__})
                    r.status_code = 500
                    return r
            app.add_url_rule("/api/funk/tbeam", endpoint="tbeam_funk_api", view_func=_tbeam_api, methods=["GET"])

        def _tbeam_funk_after(resp):
            try:
                if (_rq.path or "").rstrip("/") != "/funk":
                    return resp
                if resp.status_code != 200 or getattr(resp, "direct_passthrough", False):
                    return resp
                if resp.headers.get("Content-Encoding"):
                    return resp
                mt = (resp.mimetype or "")
                if mt and mt != "text/html" and not mt.startswith("text/html"):
                    return resp
                body = resp.get_data(as_text=True)
                neu = inject_into_funk_html(body)
                if neu != body:
                    resp.set_data(neu)
            except Exception as exc:
                print("tbeam_status after:", type(exc).__name__, flush=True)
            return resp

        lst = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(f, "__name__", "") == "_tbeam_funk_after" for f in lst):
            # Flask fuehrt after_request rueckwaerts aus -> append laeuft VOR zusatzinfo (Index 0)!
            lst.append(_tbeam_funk_after)
        return True
    except Exception as exc:
        print("tbeam_status install:", type(exc).__name__, exc, flush=True)
        return False
'''

# =============================================================================
# 2. Patch-Bloecke fuer dashboard.py & zusatzinfo.py
# =============================================================================
DASH_ANCHOR = 'if __name__ == "__main__":'
DASH_BLOCK = '''# ===== funkTbeam (''' + MARKER + '''): Wettersonden T-Beam Kachel auf /funk + /api/funk/tbeam (nie Lage) =====
try:
    import tbeam_status as _tb_st
    if "app" in globals():
        _tb_st.install(app)
        print("funkTbeam aktiv (''' + MARKER + '''): /funk-Kachel + /api/funk/tbeam", flush=True)
except Exception as _tb_e:
    print("funkTbeam FEHLER:", type(_tb_e).__name__, _tb_e, flush=True)
# ===== /funkTbeam =====
'''

ZI_ANCHOR = '''        _r("funk.mesh", [_C + "div:not(.title) > .small", _C + "div > .kv > :nth-child(n+5)", _C + ".small"], keep=[],
           qc=[".ampel", ".kv div[style]"], titel="Mesh-Status"),'''
ZI_NEW = (
    ZI_ANCHOR + "\n"
    '        _r("funk.tbeam", [".tb-detail"], keep=[], q=[".tb-alert-y", ".tb-alert-r"], id="tbeamFunkCard"),  # '
    + MARKER
)


def patch_dashboard(src):
    if MARKER in src:
        return src, False
    idx = src.rfind(DASH_ANCHOR)
    if idx < 0:
        raise RuntimeError("Anker '%s' in dashboard.py nicht gefunden" % DASH_ANCHOR)
    return src[:idx] + DASH_BLOCK + src[idx:], True


def patch_zusatzinfo(src):
    if MARKER in src and '"funk.tbeam"' in src:
        return src, False
    if ZI_ANCHOR not in src:
        raise RuntimeError("Anker funk.mesh in zusatzinfo.py nicht gefunden")
    if src.count(ZI_ANCHOR) != 1:
        raise RuntimeError("Anker funk.mesh in zusatzinfo.py nicht eindeutig")
    return src.replace(ZI_ANCHOR, ZI_NEW, 1), True


def patch_fullcheck(src, dash_sha16, dash_bytes):
    out, n1 = re.subn(
        r'^(DASH_SHA16="\$\{FC_DASH_SHA16:-)[^}]+(\}")',
        r'\g<1>' + dash_sha16 + r'\g<2>',
        src, count=1, flags=re.M,
    )
    out, n2 = re.subn(
        r'^(DASH_BYTES="\$\{FC_DASH_BYTES:-)[^}]+(\}")',
        r'\g<1>' + str(dash_bytes) + r'\g<2>',
        out, count=1, flags=re.M,
    )
    if n1 != 1 or n2 != 1:
        raise RuntimeError("fullcheck.sh DASH-Pins nicht gefunden: %s" % ((n1, n2),))
    return out, (out != src)


# =============================================================================
# Datei-, Backup-, Port-, Neustart- & Healthcheck-Helfer
# =============================================================================
def _read_text(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def file_sha16_bytes(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return hashlib.sha256(raw).hexdigest()[:16], len(raw)


def _chown_fmg(path):
    try:
        if os.geteuid() == 0:
            pw = pwd.getpwnam("fmg")
            os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def atomic_write_preserve(path, content, default_mode=0o644):
    existed = os.path.exists(path)
    st = os.stat(path) if existed else None
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".patch-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        if st is not None:
            os.chmod(tmp, st.st_mode & 0o7777)
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except Exception:
                pass
        else:
            os.chmod(tmp, default_mode)
            _chown_fmg(tmp)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def read_port(app_dir):
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    m = re.match(r"^\s*PORT\s*=\s*(\d+)", ln)
                    if m:
                        p = int(m.group(1))
                        if 1024 <= p <= 65535 and p not in (8000, 8080):
                            return p
    except Exception:
        pass
    return 5000


def http_get_status(port, path, timeout=25.0):
    try:
        con = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            con.request("GET", path)
            resp = con.getresponse()
            resp.read(512)
            return resp.status
        finally:
            con.close()
    except Exception:
        return 0


def wait_http_ready(port, timeout_s=120.0):
    t0 = time.time()
    while time.time() - t0 <= timeout_s:
        if http_get_status(port, "/", timeout=5.0) == 200:
            return int(round(time.time() - t0))
        time.sleep(2.5)
    return None


def journal_tracebacks(since_str):
    try:
        p = subprocess.run(
            ["journalctl", "-u", SERVICE, "--since", since_str, "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=15,
        )
        return sum(1 for ln in (p.stdout or "").splitlines() if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def verify_live(port, since_str):
    boot_s = wait_http_ready(port, 120.0)
    codes = {p: http_get_status(port, p, timeout=25.0) for p in CHECK_PATHS}
    tbs = journal_tracebacks(since_str)
    ok = (boot_s is not None) and all(v == 200 for v in codes.values()) and (tbs == 0)
    return ok, boot_s, codes, tbs


def restore_backups(backups, created_files):
    for p in created_files:
        try:
            if os.path.exists(p):
                os.unlink(p)
        except Exception:
            pass
    for orig_path, bak_path in backups:
        try:
            with open(bak_path, "r", encoding="utf-8") as fh:
                old = fh.read()
            atomic_write_preserve(orig_path, old)
        except Exception:
            pass


# =============================================================================
# Selbsttest (--selftest): isoliert in Temp-Dir mit echten Dateien + Mock-T-Beam
# =============================================================================
SAMPLE_STATUS_JSON = {
    "meta": {
        "versionName": "rdzTTGOsonde",
        "versionId": "dev20261204",
        "fullId": "dev20261204-C4",
        "board": 'Fingerprint 23 (TTGO T-Beam (V1.0), 0.9" OLED@21,22)',
        "mapCenter": [49.557802, 11.155023],
    },
    "TTGO": (
        'Autodetect info: Fingerprint 23 (TTGO T-Beam (V1.0), 0.9" OLED@21,22)<br>'
        "2026-12-19T16:51:06, Uptime: 0d 00:05:30, WiFi uptime: 0d 00:05:18, Batt: 3.94V <br>"
        " rdzwxGO app: not connected<br>DNS: 192.168.178.3"
    ),
    "GPS": (
        "On-board GPS: ok (810 NMEA, 0 bad)<br>"
        "GPS: valid=0 lat=0.000000 lon=0.000000 alt=0<br>"
        "Using station position: valid=1 lat=49.557802 lon=11.155023<br>"
        "Current NMEA: $GPGGA,165106.00,,,,,0,00,99.99,,,,,,*63"
    ),
    "Chasemapper": "active [192.168.178.99:55673]",
}

SAMPLE_LIVE_JSON = {
    "sonde": {
        "type": "RS41",
        "id": "",
        "ser": "",
        "frame": 0,
        "vframe": 0,
        "time": 0,
        "sats": 0,
        "freq": 402.90,
        "rssi": 230.0,
        "afc": 0,
        "launchsite": "Hohenpeissenberg",
        "res": 1,
    },
    "gps": {"lat": 49.557802, "lon": 11.155023, "alt": 432, "sat": 0, "speed": 0, "dir": 0, "hdop": 0},
}


def run_selftest(app_dir, fullcheck_path=None):
    src_dir = app_dir if os.path.isfile(os.path.join(app_dir, "dashboard.py")) else "/workspace/sta-audit"
    fc_src = fullcheck_path or (
        DEFAULT_FULLCHECK if os.path.isfile(DEFAULT_FULLCHECK) else os.path.join(src_dir, "fullcheck.sh")
    )
    ok_cnt = 0
    errs = []

    def ck(cond, msg):
        nonlocal ok_cnt
        if cond:
            ok_cnt += 1
        else:
            errs.append(msg)

    tmp = tempfile.mkdtemp(prefix="selftest-funk-tbeam-")
    server = None
    try:
        # 1. Kopiere echte Dateien
        orig = {}
        for fn in ("dashboard.py", "zusatzinfo.py"):
            sp = os.path.join(src_dir, fn)
            dp = os.path.join(tmp, fn)
            shutil.copy2(sp, dp)
            orig[fn] = _read_text(dp)
        fc_tmp = os.path.join(tmp, "fullcheck.sh")
        if os.path.isfile(fc_src):
            shutil.copy2(fc_src, fc_tmp)
            orig["fullcheck.sh"] = _read_text(fc_tmp)

        # 2. Patch + Idempotenz + py_compile
        d_out, d_ch = patch_dashboard(orig["dashboard.py"])
        ck(d_ch and MARKER in d_out, "dashboard.py gepatcht")
        d_out2, d_ch2 = patch_dashboard(d_out)
        ck((not d_ch2) and d_out2 == d_out, "dashboard.py idempotent")
        atomic_write_preserve(os.path.join(tmp, "dashboard.py"), d_out)

        z_out, z_ch = patch_zusatzinfo(orig["zusatzinfo.py"])
        ck(z_ch and '"funk.tbeam"' in z_out, "zusatzinfo.py gepatcht")
        z_out2, z_ch2 = patch_zusatzinfo(z_out)
        ck((not z_ch2) and z_out2 == z_out, "zusatzinfo.py idempotent")
        atomic_write_preserve(os.path.join(tmp, "zusatzinfo.py"), z_out)

        tb_path = os.path.join(tmp, "tbeam_status.py")
        atomic_write_preserve(tb_path, TBEAM_MODULE_SRC)

        if os.path.isfile(fc_tmp):
            ds16, dlen = file_sha16_bytes(os.path.join(tmp, "dashboard.py"))
            fc_new, _ = patch_fullcheck(orig["fullcheck.sh"], ds16, dlen)
            atomic_write_preserve(fc_tmp, fc_new)
            ck(ds16 in fc_new and str(dlen) in fc_new, "fullcheck.sh DASH-Pins aktualisiert")

        for fn in ("dashboard.py", "zusatzinfo.py", "tbeam_status.py"):
            py_compile.compile(os.path.join(tmp, fn), doraise=True)
        ck(True, "py_compile aller 3 Dateien OK")

        # 3. Mock-T-Beam-HTTP-Server starten
        mock_mode = {"fail": False}

        class _H(BaseHTTPRequestHandler):
            def do_GET(self):
                if mock_mode["fail"]:
                    self.send_response(503)
                    self.end_headers()
                    return
                if self.path == "/status.json":
                    body = json.dumps(SAMPLE_STATUS_JSON).encode("utf-8")
                elif self.path == "/live.json":
                    body = json.dumps(SAMPLE_LIVE_JSON).encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), _H)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()

        # 4. tbeam_status importieren & gegen Mock-Server testen
        sys.path.insert(0, tmp)
        for mod in ("tbeam_status", "zusatzinfo"):
            sys.modules.pop(mod, None)
        import tbeam_status as tbs
        import zusatzinfo as zi

        db_tmp = os.path.join(tmp, "lagezentrum.db")
        # sonden_log Fixture anlegen
        con = sqlite3.connect(db_tmp)
        con.execute(
            "CREATE TABLE sonden_log (serial TEXT PRIMARY KEY, typ TEXT, freq_mhz REAL, "
            "startort TEXT, status TEXT, last_ts REAL)"
        )
        con.execute(
            "INSERT INTO sonden_log VALUES (?, ?, ?, ?, ?, ?)",
            ("V1234567", "RS41", 402.70, "Kümmersbruck", "abstieg", time.time() - 600),
        )
        con.commit()
        con.close()

        tbs.configure(base_url="http://127.0.0.1:%d" % port, db_path=db_tmp)
        tbs.reset_state()
        snap = tbs.poll_once()
        d = snap["data"]
        ck(snap["online"] is True, "Poller Online OK")
        ck(d["batt_v"] == 3.94, "Batt 3.94V geparst")
        ck(d["uptime"] == "0d 00:05:30" and d["wifi_uptime"] == "0d 00:05:18", "Uptime & WiFi-Uptime geparst")
        ck(d["chasemapper_active"] is True and "192.168.178.99:55673" in d["chasemapper_raw"], "Chasemapper geparst")
        ck(d["freq_mhz"] == 402.9 and d["launchsite"] == "Hohenpeissenberg", "Live-Scan geparst")
        ck(d["rssi_dbm"] == -115.0, "RSSI 230.0 -> -115.0 dBm")
        ck("TTGO T-Beam V1.0" in d["board"] and d["full_id"] == "dev20261204-C4", "Board & Firmware geparst")
        ck(snap["last_sonde"] is not None and snap["last_sonde"]["startort"] == "Kümmersbruck", "sonden_log gelesen")

        # 5. 2-Fail-Anti-Flatter-Puffer
        mock_mode["fail"] = True
        s_f1 = tbs.poll_once()
        ck(s_f1["online"] is True and s_f1["fail_streak"] == 1, "1. Fehler bleibt Online (Anti-Flatter)")
        s_f2 = tbs.poll_once()
        ck(s_f2["online"] is False and s_f2["fail_streak"] == 2, "2. Fehler schaltet auf Offline")
        mock_mode["fail"] = False
        s_rec = tbs.poll_once()
        ck(s_rec["online"] is True and s_rec["fail_streak"] == 0, "Sofortige Erholung auf Online")

        # 6. Akku-Kurve, Modi, Restlaufzeit, Gesundheitscheck & 3h-SVG
        ck(tbs.batt_v_to_soc(4.20) == 100.0 and tbs.batt_v_to_soc(3.30) == 0.0 and 69 <= tbs.batt_v_to_soc(3.90) <= 71, "18650 Entladekurve OK")
        now = 1766160000.0
        # Netzstrom
        pts_mains = [(now - 3600 + i * 60, 4.18) for i in range(60)]
        b_mains = tbs.analyze_battery(4.18, pts_mains, now_ts=now)
        ck(b_mains["mode"] == "mains" and b_mains["runtime_text"] == "Netzstrom" and "Unauffällig" in b_mains["health_text"], "Netzstrom + Gesundheitscheck OK")
        # Laedt
        pts_chg = [(now - 1800, 3.92), (now - 900, 3.96), (now - 60, 4.00)]
        b_chg = tbs.analyze_battery(4.01, pts_chg, now_ts=now)
        ck(b_chg["mode"] == "charging" and "Lädt" in b_chg["runtime_text"], "Laedt-Modus OK")
        # Batteriebetrieb + Restlaufzeit
        pts_bat = [(now - 3600, 4.00), (now - 1800, 3.92), (now - 60, 3.85)]
        b_bat = tbs.analyze_battery(3.84, pts_bat, now_ts=now)
        ck(b_bat["mode"] == "battery" and b_bat["runtime_h"] is not None and "bis 3,30 V" in b_bat["runtime_text"], "Batteriebetrieb + Restlaufzeit OK")
        # Akku niedrig
        pts_low = [(now - 1800, 3.62), (now - 60, 3.55)]
        b_low = tbs.analyze_battery(3.54, pts_low, now_ts=now)
        ck(b_low["mode"] == "low", "Akku niedrig OK")
        # 3h SVG
        svg = tbs.render_batt_svg(pts_bat, now_ts=now, mode="battery")
        ck("<svg " in svg and "<polyline " in svg and "3,6V" in svg and "-3h" in svg, "3h-SVG gerendert")

        # 7. HTML-Injektion + zusatzinfo.py Regeln & Selftest
        zi_st = zi.selbsttest()
        ck("selbsttest ok" in zi_st, "zusatzinfo.selbsttest() OK")
        zi.init(tmp)
        funk_fixture = (
            '<!doctype html><html><head><title>Funk</title></head><body>'
            '<div class="grid">'
            '<div class="card"><div class="title">Kanalauslastung · Mesh 1</div><div class="big">12%</div></div>'
            '<div class="card"><div class="title">Mesh-Status</div><div class="small">ok</div></div>'
            '</div></body></html>'
        )
        inj = tbs.inject_into_funk_html(funk_fixture, snap=s_rec, now_ts=now)
        ck('id="tbeamFunkCard"' in inj and 'id="tbeam-funk-css"' in inj, "HTML-Injektion in /funk-Grid OK")
        ck(tbs.inject_into_funk_html(inj, snap=s_rec, now_ts=now) == inj, "HTML-Injektion idempotent")
        zi_html = zi.in_seite(inj, "/funk")
        ck('<div data-zi="funk.tbeam" class="card full" id="tbeamFunkCard">' in zi_html, 'zusatzinfo markiert data-zi="funk.tbeam"')
        ck('".tb-detail"' in zi_html or ".tb-detail" in zi_html, "zusatzinfo blendet .tb-detail ein/aus")
        ck("tb-head" in zi_html and "🎈 Wettersonden · T-Beam" in zi_html, "Kopfzeile & Detailbereich getrennt")

        # 8. Rollback testen
        baks = []
        for fn, content in orig.items():
            bp = os.path.join(tmp, fn + ".bak")
            atomic_write_preserve(bp, content)
            baks.append((os.path.join(tmp, fn), bp))
        restore_backups(baks, [tb_path])
        ck(not os.path.exists(tb_path), "Rollback entfernt tbeam_status.py")
        ck(all(_read_text(os.path.join(tmp, fn)) == orig[fn] for fn in orig), "Rollback stellt alle Dateien exakt wieder her")

    except Exception as exc:
        errs.append("Ausnahme: %s: %s" % (type(exc).__name__, exc))
    finally:
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if tmp in sys.path:
            sys.path.remove(tmp)
        shutil.rmtree(tmp, ignore_errors=True)

    return ok_cnt, errs, src_dir


# =============================================================================
# Live-Apply
# =============================================================================
def apply_patch(app_dir, fullcheck_path):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    _chown_fmg(BACKUP_DIR)
    ts = time.strftime("%Y%m%d-%H%M%S")
    backups = []
    created = []
    changed = []

    dash_p = os.path.join(app_dir, "dashboard.py")
    zi_p = os.path.join(app_dir, "zusatzinfo.py")
    tb_p = os.path.join(app_dir, "tbeam_status.py")

    for p in (dash_p, zi_p):
        if not os.path.isfile(p):
            print("FEHLER: Datei fehlt:", p, file=sys.stderr)
            return 2

    try:
        # 1. tbeam_status.py schreiben
        if os.path.isfile(tb_p):
            bak = os.path.join(BACKUP_DIR, "tbeam_status.py.%s.%s.bak" % (MARKER, ts))
            shutil.copy2(tb_p, bak)
            _chown_fmg(bak)
            backups.append((tb_p, bak))
            old_tb = _read_text(tb_p)
            if old_tb != TBEAM_MODULE_SRC:
                atomic_write_preserve(tb_p, TBEAM_MODULE_SRC)
                changed.append("tbeam_status.py")
        else:
            atomic_write_preserve(tb_p, TBEAM_MODULE_SRC, default_mode=0o644)
            created.append(tb_p)
            changed.append("tbeam_status.py")

        # 2. zusatzinfo.py patchen
        zi_src = _read_text(zi_p)
        zi_new, zi_ch = patch_zusatzinfo(zi_src)
        if zi_ch:
            bak = os.path.join(BACKUP_DIR, "zusatzinfo.py.%s.%s.bak" % (MARKER, ts))
            shutil.copy2(zi_p, bak)
            _chown_fmg(bak)
            backups.append((zi_p, bak))
            atomic_write_preserve(zi_p, zi_new)
            changed.append("zusatzinfo.py")

        # 3. dashboard.py patchen
        d_src = _read_text(dash_p)
        d_new, d_ch = patch_dashboard(d_src)
        if d_ch:
            bak = os.path.join(BACKUP_DIR, "dashboard.py.%s.%s.bak" % (MARKER, ts))
            shutil.copy2(dash_p, bak)
            _chown_fmg(bak)
            backups.append((dash_p, bak))
            atomic_write_preserve(dash_p, d_new)
            changed.append("dashboard.py")

        # 4. py_compile vor Neustart
        for p in (tb_p, zi_p, dash_p):
            py_compile.compile(p, doraise=True)

        # 5. fullcheck.sh DASH-Pins aktualisieren
        if fullcheck_path and os.path.isfile(fullcheck_path):
            ds16, dlen = file_sha16_bytes(dash_p)
            fc_src = _read_text(fullcheck_path)
            fc_new, fc_ch = patch_fullcheck(fc_src, ds16, dlen)
            if fc_ch:
                bak = os.path.join(BACKUP_DIR, "fullcheck.sh.%s.%s.bak" % (MARKER, ts))
                shutil.copy2(fullcheck_path, bak)
                _chown_fmg(bak)
                backups.append((fullcheck_path, bak))
                atomic_write_preserve(fullcheck_path, fc_new)
                changed.append("fullcheck.sh")

        if not changed:
            print("OK %s: bereits installiert (keine Aenderung)." % MARKER)
            return 0

        # 6. Dienst neu starten & Healthcheck
        since_str = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=60)
        port = read_port(app_dir)
        ok, boot_s, codes, tbs = verify_live(port, since_str)
        if not ok:
            print("FEHLER Healthcheck: boot=%s codes=%s tracebacks=%d -> Rollback!" % (boot_s, codes, tbs), file=sys.stderr)
            restore_backups(backups, created)
            subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
            return 1

        code_s = " ".join("%s=%d" % (k, v) for k, v in codes.items())
        print("OK %s: geaendert [%s], Boot %ss, HTTP %s, Tracebacks %d" % (
            MARKER, ", ".join(changed), boot_s, code_s, tbs
        ))
        return 0
    except Exception as exc:
        print("FEHLER %s: %s: %s -> Rollback!" % (MARKER, type(exc).__name__, exc), file=sys.stderr)
        restore_backups(backups, created)
        try:
            subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        except Exception:
            pass
        return 1


def main():
    ap = argparse.ArgumentParser(description="Apply-Skript %s (T-Beam Kachel auf /funk)" % MARKER)
    ap.add_argument("--selftest", action="store_true", help="Isolierter Selbsttest ohne Live-Aenderungen")
    ap.add_argument("--app", default=DEFAULT_APP, help="Pfad zu prepper-dashboard")
    ap.add_argument("--fullcheck", default=DEFAULT_FULLCHECK, help="Pfad zu fullcheck.sh")
    args = ap.parse_args()

    if args.selftest:
        n_ok, errs, src_dir = run_selftest(args.app, args.fullcheck if os.path.isfile(args.fullcheck) else None)
        if errs:
            print("SELFTEST FEHLER (%d OK, %d Fehler, Basis %s):" % (n_ok, len(errs), src_dir), file=sys.stderr)
            for e in errs:
                print("  -", e, file=sys.stderr)
            return 1
        print("SELFTEST OK (%s): %d/%d Pruefungen bestanden (Basis %s)" % (MARKER, n_ok, n_ok, src_dir))
        return 0

    return apply_patch(args.app, args.fullcheck)


if __name__ == "__main__":
    sys.exit(main())
