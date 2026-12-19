#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonden-udp-pushover.py (sonde-udp-1)

Schritt 2 (Prepper-Dashboard: T-Beam Chasemapper-UDP, Multi-Sonden, Landeprognose & Pushover):
1. pushover_push.py:
   - Erweitert SOURCES/DEFAULTS/public um 'sonde' ('src_sonde', Standard '0', strikt OHNE Mesh).
2. dashboard.py:
   - Ergaenzt in der bestehenden PUSHOVER-Kachel auf /pi genau eine Checkbox 'Sonden-Landung'
     (id='pshSonde', gebunden an 'src_sonde'). Kein Mesh, keine Aenderung an '/' Lage.
3. wetter_mos.py (auf Basis von wetter-radar-1):
   - Einmaliger Daemon-Thread (Chasemapper PAYLOAD_SUMMARY + rdz_ttgo_sonde JSON) auf UDP-Port
     aus config.py (SONDE_UDP_PORT, Standard 55673; 0 = aus), SO_REUSEADDR, 0.0.0.0, Standby-sicher.
   - Strikte Trennung nach Seriennummer, GPS-Null-Schutz (45..55 N, 5..18 E, alt > 0),
     Startort-Erkennung (DWD + Militaer/Forschung + RS41-SGM -> [MILITAER / UEBUNGSPLATZ] / [SONDER-START]).
   - Aufstiegs-Profil (vel_v > +2.0 m/s), Signalverlust nach 10 Min. (600 s), 12h-Sonden-Tabelle
     'sonden_log' in lagezentrum.db (WAL, Bereinigung > 48 h, sent_rings + end_sent persistent).
   - 4-Stufen-Landeprognose (25 / 15 / 10 / 5 km) bis 431,8 m ue. NN mit Mode-S-EHS-Wind-Fallback,
     Pushover (Timeout 2,0 s, strikt OHNE Mesh, max. 1x je Ring + 1x Endposition < 800 m oder
     > 90 s Signalabriss im Abstieg).
4. wetter_page.py:
   - Sauberer Abschnitt mit Trennlinie in Kachel 2 (keine Kachel-in-Kachel): UDP-Status,
     aktive Sonden inkl. Startort-Tag & Landeprognose, zuklappbarer 12h-Sonden-Vergleich.
5. /home/fmg/fullcheck.sh:
   - Aktualisiert automatisch DASH_SHA16/DASH_BYTES und PUSH_SHA16/PUSH_BYTES inkl. Backup & Rollback.

Aufruf:
  python3 /tmp/apply-sonden-udp-pushover.py --selftest
  sudo python3 /tmp/apply-sonden-udp-pushover.py
"""
import argparse
import hashlib
import http.client
import json
import os
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

MARKER = "sonde-udp-1"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
DEFAULT_FULLCHECK = "/home/fmg/fullcheck.sh"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
SERVICE = "prepper-dashboard"
CHECK_PATHS = ("/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk")

# =============================================================================
# 1. Patch pushover_push.py
# =============================================================================
PUSH_ANCHOR_SRC = '''SOURCES = ("dwd", "usv", "pinneberg", "dienst")
_KEY = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
DEFAULTS = {
    "enabled": "0", "gap_s": "300", "user": "", "token": "",
    "src_dwd": "0", "src_usv": "0", "src_pinneberg": "0", "src_dienst": "0",
}'''

PUSH_NEW_SRC = '''# sonde-udp-1
SOURCES = ("dwd", "usv", "pinneberg", "dienst", "sonde")
_KEY = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
DEFAULTS = {
    "enabled": "0", "gap_s": "300", "user": "", "token": "",
    "src_dwd": "0", "src_usv": "0", "src_pinneberg": "0", "src_dienst": "0", "src_sonde": "0",
}'''

PUSH_ANCHOR_PUB = '''        "src_pinneberg": shown["src_pinneberg"], "src_dienst": shown["src_dienst"],'''
PUSH_NEW_PUB = '''        "src_pinneberg": shown["src_pinneberg"], "src_dienst": shown["src_dienst"], "src_sonde": shown["src_sonde"],'''

# =============================================================================
# 2. Patch dashboard.py (nur 1 Checkbox in _PSH_CARD, strikt ohne Mesh)
# =============================================================================
DASH_ANCHOR_CB = """    '<label><input type="checkbox" id="pshDienst"> Dienst-Ausfall</label>'"""
DASH_NEW_CB = """    '<label><input type="checkbox" id="pshDienst"> Dienst-Ausfall</label>'
    '<label><input type="checkbox" id="pshSonde"> Sonden-Landung</label>'  # sonde-udp-1"""

DASH_ANCHOR_FILL = """    'g("pshDwd").checked=bit(c.src_dwd);g("pshUsv").checked=bit(c.src_usv);g("pshDienst").checked=bit(c.src_dienst);}'"""
DASH_NEW_FILL = """    'g("pshDwd").checked=bit(c.src_dwd);g("pshUsv").checked=bit(c.src_usv);g("pshDienst").checked=bit(c.src_dienst);g("pshSonde").checked=bit(c.src_sonde);}'"""

DASH_ANCHOR_BODY = """    'src_dwd:g("pshDwd").checked?"1":"0",src_usv:g("pshUsv").checked?"1":"0",src_dienst:g("pshDienst").checked?"1":"0",test:!!test};}'"""
DASH_NEW_BODY = """    'src_dwd:g("pshDwd").checked?"1":"0",src_usv:g("pshUsv").checked?"1":"0",src_dienst:g("pshDienst").checked?"1":"0",src_sonde:g("pshSonde").checked?"1":"0",test:!!test};}'"""

# =============================================================================
# 3. Patch wetter_mos.py (auf Basis von wetter-radar-1)
# =============================================================================
MOS_ANCHOR_SQL = '''        "n_eval INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0, brier_sum REAL NOT NULL DEFAULT 0, aktualisiert REAL, PRIMARY KEY (quelle, regime))")'''

MOS_NEW_SQL = '''        "n_eval INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0, brier_sum REAL NOT NULL DEFAULT 0, aktualisiert REAL, PRIMARY KEY (quelle, regime))",
        "CREATE TABLE IF NOT EXISTS sonden_log (serial TEXT PRIMARY KEY, typ TEXT, freq_mhz REAL, startort TEXT, tag TEXT, max_alt_m REAL, status TEXT, "
        "last_lat REAL, last_lon REAL, last_alt_m REAL, last_vel_v REAL, dist_km REAL, bearing_deg REAL, burst_ts REAL, land_lat REAL, land_lon REAL, "
        "land_dist_km REAL, land_bearing REAL, land_eta_s REAL, sent_rings TEXT, end_sent INTEGER DEFAULT 0, first_ts REAL, last_ts REAL, updated_ts REAL)",
        "CREATE INDEX IF NOT EXISTS sonden_log_last ON sonden_log (last_ts)")'''

MOS_ANCHOR_INSTALL = '''def install(base=None, now=None):
    """Fuer Schritt 2 (dashboard.py): DB-Pfad setzen und Zustand laden. -> Text fuer das Journal."""
    try:
        n = laden(db_pfad(base), now)
        return "wetterMos aktiv: %s, %d Lern-Episoden geladen, T-Beam %s, DWD-Funk %s" % (
            VERSION, n, "aktiv" if RDZ_SONDE_URL else "Standby", "aktiv" if DWD_FUNK_AKTIV else "Standby")
    except Exception as e:
        return "wetterMos FEHLER %s" % type(e).__name__'''

MOS_NEW_INSTALL = '''def install(base=None, now=None):
    """Fuer Schritt 2 (dashboard.py): DB-Pfad setzen, Zustand laden und Sonden-UDP-Listener starten. -> Text fuer das Journal."""
    try:
        b = base or BASIS
        n = laden(db_pfad(b), now)
        try:
            _sonde_db_laden(db_pfad(b), now)
        except Exception:
            pass
        udp_info = "aus"
        try:
            if os.environ.get("SONDE_UDP_NO_THREAD") != "1":
                port = sonde_udp_start(b)
                udp_info = ("UDP %d" % port) if port else "aus"
            else:
                udp_info = "Standby (no-thread)"
        except Exception:
            udp_info = "Standby"
        return "wetterMos aktiv: %s, %d Lern-Episoden geladen, T-Beam %s, DWD-Funk %s" % (
            VERSION, n, udp_info, "aktiv" if DWD_FUNK_AKTIV else "Standby")
    except Exception as e:
        return "wetterMos FEHLER %s" % type(e).__name__'''

MOS_ANCHOR_RADAR_END = '''def _q(key, name, schicht, wert, ts, now, flag, txt):'''

MOS_SONDE_BLOCK = '''# ------------------------------------------------------------------ sonde-udp-1: T-Beam Chasemapper-UDP, Multi-Sonden, Landeprognose & Pushover
SONDE_UDP_PORT_DEFAULT = 55673
SONDE_TIMEOUT_S = 600           # > 10 Min. ohne Paket -> Signal verloren
SONDE_END_TIMEOUT_S = 90        # > 90 s Signalabriss im Abstieg unter Burst -> Endposition
SONDE_END_ALT_M = 800.0         # < 800 m im Abstieg -> Endposition
SONDE_LOG_KEEP_S = 48 * 3600    # alte Zeilen > 48 h bereinigen
SONDE_RINGS_KM = (25, 15, 10, 5)
SONDE_PUSH_TIMEOUT_S = 2.0

SONDE_STARTORTE = (
    ("Kümmersbruck", 49.43, 11.90, ""),
    ("Stuttgart", 48.83, 9.20, ""),
    ("Meiningen", 50.56, 10.38, ""),
    ("München/Oberschleißheim", 48.24, 11.55, ""),
    ("Grafenwöhr", 49.70, 11.93, "[MILITÄR / ÜBUNGSPLATZ]"),
    ("Hohenfels", 49.21, 11.83, "[MILITÄR / ÜBUNGSPLATZ]"),
    ("Manching WTD 61", 48.72, 11.53, "[MILITÄR / ÜBUNGSPLATZ]"),
    ("Hohenpeißenberg", 47.80, 11.01, "[SONDER-START]"),
)

_SONDE_LOCK = threading.Lock()
_SONDEN_RAM = {}
_SONDE_UDP = {"running": False, "port": 0, "rx_ok": 0, "rx_err": 0, "last_ts": 0.0, "base": BASIS, "thread": None, "ehs_wind": []}


def _sonde_read_udp_port(base=None):
    """Liest SONDE_UDP_PORT aus config.py (Standard 55673; 0 = aus). Wirft nie."""
    try:
        cfg = os.path.join(base or BASIS, "config.py")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\\s*SONDE_UDP_PORT\\s*=\\s*(\\d+)\\b", line)
                    if m:
                        p = int(m.group(1))
                        if p == 0 or (1024 <= p <= 65535):
                            return p
    except Exception:
        pass
    return SONDE_UDP_PORT_DEFAULT


def _sonde_dir_txt(g):
    try:
        dirs = ("N", "NO", "O", "SO", "S", "SW", "W", "NW")
        return dirs[int((float(g) % 360.0 + 22.5) // 45.0) % 8]
    except Exception:
        return "–"


def _sonde_gps_ok(lat, lon, alt):
    """Strikter GPS-Null-Schutz: 45..55 N, 5..18 E, alt > 0, kein NaN/Inf/(0,0)."""
    try:
        la, lo, al = _num(lat), _num(lon), _num(alt)
        if None in (la, lo, al):
            return False
        if la == 0.0 and lo == 0.0:
            return False
        return (45.0 <= la <= 55.0) and (5.0 <= lo <= 18.0) and (0.0 < al <= 50000.0)
    except Exception:
        return False


def _sonde_startort(lat, lon, typ):
    """Ordnet Startkoordinaten bekanntem Startort (<= 35 km) zu und vergibt Militaer-/Sonder-Tag. Wirft nie."""
    try:
        best_name, best_tag, best_km = "Unbekannt", "", 1e9
        for name, sla, slo, tag in SONDE_STARTORTE:
            km, _g = _peilung(sla, slo, lat, lon)
            if km < best_km:
                best_km, best_name, best_tag = km, name, tag
        t_up = str(typ or "").upper()
        if best_km <= 35.0:
            if "SGM" in t_up and not best_tag:
                best_tag = "[MILITÄR / ÜBUNGSPLATZ]"
            return best_name, best_tag
        if "SGM" in t_up:
            return "Sonderstart", "[MILITÄR / ÜBUNGSPLATZ]"
        return "Unbekannt", ""
    except Exception:
        return "Unbekannt", ""


def _sonde_parse_packet(raw, now=None):
    """Parst Chasemapper PAYLOAD_SUMMARY JSON oder rdz_ttgo_sonde JSON -> normiertes dict oder None. Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", errors="ignore")
        d = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(d, dict):
            return None
        if isinstance(d.get("sonde"), dict):
            d = d["sonde"]
        serial = str(d.get("callsign") or d.get("id") or d.get("ser") or d.get("serial") or "").strip()[:32]
        if not serial:
            return None
        lat = _num(d.get("latitude") if d.get("latitude") is not None else d.get("lat"))
        lon = _num(d.get("longitude") if d.get("longitude") is not None else d.get("lon"))
        alt = _num(d.get("altitude") if d.get("altitude") is not None else d.get("alt"))
        if not _sonde_gps_ok(lat, lon, alt):
            return None
        vel_v = _num(d.get("vel_v") if d.get("vel_v") is not None else (d.get("vs") if d.get("vs") is not None else d.get("climb")))
        vel_h = _num(d.get("vel_h") if d.get("vel_h") is not None else d.get("hs"))
        hdg = _num(d.get("heading") if d.get("heading") is not None else d.get("dir"))
        temp = _num(d.get("temp"))
        hum = _num(d.get("humidity") if d.get("humidity") is not None else d.get("hum"))
        pres = _num(d.get("pressure") if d.get("pressure") is not None else d.get("pres"))
        freq = _num(d.get("freq"))
        if freq is not None and freq > 10000:
            freq = round(freq / 1e6, 3)
        if freq is not None and not (400.0 <= freq <= 406.5):
            return None
        typ = str(d.get("model") or d.get("subtype") or (d.get("type") if str(d.get("type") or "").upper() != "PAYLOAD_SUMMARY" else "") or "RS41").strip()[:24]
        ts = _num(d.get("ts"))
        if ts is None:
            t_raw = d.get("time")
            ts = _num(t_raw) if isinstance(t_raw, (int, float)) else None
        if ts is None or abs(now - ts) > 3600:
            ts = now
        if temp is not None and not (-95.0 <= temp <= 60.0):
            temp = None
        if hum is not None and not (0.0 <= hum <= 105.0):
            hum = None
        if pres is not None and not (1.0 <= pres <= 1100.0):
            pres = None
        return {
            "serial": serial, "typ": typ, "freq_mhz": freq,
            "lat": lat, "lon": lon, "alt": alt,
            "vel_v": vel_v if vel_v is not None else 0.0,
            "vel_h": vel_h, "heading": hdg,
            "temp": temp, "hum": hum, "pres": pres, "t": ts,
        }
    except Exception:
        return None


def _sonde_ehs_schichten_aus_adsb(adsb, now):
    """Extrahiert Windschichten [(alt_m, wd_from_deg, ws_kmh)] aus adsb_erweitert.status(). Wirft nie."""
    out = []
    try:
        if not isinstance(adsb, dict) or not adsb.get("ok") or not adsb.get("online"):
            return out
        at = _num(adsb.get("t")) or now
        if now - at > FRISCH_S:
            return out
        mid = {"tief": 2000.0, "mittel": 5000.0, "jet": 9500.0}
        for key in ("tief", "mittel", "jet"):
            s = _schicht(adsb, key)
            if not s:
                continue
            wd, ws = _num(s.get("wd")), _num(s.get("ws"))
            a = _num(s.get("a")) or mid[key]
            if wd is not None and ws is not None and ws >= 0:
                out.append((a, wd, ws))
    except Exception:
        pass
    return out


def _sonde_landeprognose(sd, ehs_wind=None):
    """Berechnet Landepunkt bis HOME_ALT_M (431,8 m) aus Position, Sinkrate und Windprofil (Sonde + Mode-S EHS Fallback).
    -> dict(lat, lon, dist_km, bearing, eta_s) oder None. Wirft nie."""
    try:
        la, lo, alt = _num(sd.get("last_lat")), _num(sd.get("last_lon")), _num(sd.get("last_alt_m"))
        vv = _num(sd.get("last_vel_v"))
        if None in (la, lo, alt, vv) or vv >= -0.2 or alt <= HOME_ALT_M:
            return None
        sink = max(1.0, min(35.0, abs(vv)))
        # Wind-Schichten (alt_m, vx_ms_ost, vy_ms_nord) aus Sonden-Aufstieg/Abstieg
        schichten = []
        for p in sd.get("punkte") or []:
            pa, vh, hd = _num(p.get("alt")), _num(p.get("vel_h")), _num(p.get("heading"))
            if None not in (pa, vh, hd) and 0.0 <= vh <= 120.0:
                rad = math.radians(hd)
                schichten.append((pa, vh * math.sin(rad), vh * math.cos(rad)))
        # Lücken mit Mode-S EHS Wind (wd = Woher-Richtung, ws in km/h) auffuellen
        for ea, ewd, ews in (ehs_wind or _SONDE_UDP.get("ehs_wind") or []):
            try:
                ea, ewd, ews = float(ea), float(ewd), float(ews)
                if not any(abs(sa - ea) < 800.0 for sa, _, _ in schichten):
                    to_rad = math.radians((ewd + 180.0) % 360.0)
                    v_ms = ews / 3.6
                    schichten.append((ea, v_ms * math.sin(to_rad), v_ms * math.cos(to_rad)))
            except Exception:
                pass
        # Fallback: aktuelle Sonden-Horizontalgeschwindigkeit
        if not schichten and sd.get("last_vel_h") is not None and sd.get("last_heading") is not None:
            rad = math.radians(float(sd["last_heading"]))
            vh = float(sd["last_vel_h"])
            schichten.append((alt, vh * math.sin(rad), vh * math.cos(rad)))
        dz_step = 250.0
        cur_alt = alt
        dx_m, dy_m, tot_s = 0.0, 0.0, 0.0
        while cur_alt > HOME_ALT_M:
            step = min(dz_step, cur_alt - HOME_ALT_M)
            mid_a = cur_alt - step * 0.5
            dt = step / sink
            vx, vy = 0.0, 0.0
            if schichten:
                best = min(schichten, key=lambda x: abs(x[0] - mid_a))
                vx, vy = best[1], best[2]
            dx_m += vx * dt
            dy_m += vy * dt
            tot_s += dt
            cur_alt -= step
        dlat = dy_m / 111320.0
        dlon = dx_m / max(1.0, 111320.0 * math.cos(math.radians(la)))
        llat, llon = la + dlat, lo + dlon
        dkm, brg = _peilung(HOME_LAT, HOME_LON, llat, llon)
        return {
            "lat": round(llat, 5), "lon": round(llon, 5),
            "dist_km": round(dkm, 1), "bearing": round(brg, 0),
            "eta_s": int(round(tot_s)),
        }
    except Exception:
        _S["fehler"] += 1
        return None


def _sonde_pushover(text, base=None, db_path=None, now=None, opener=None):
    """Sendet Pushover fuer src='sonde' (Timeout 2,0 s, edge=True, strikt OHNE Mesh). Wirft nie."""
    try:
        import pushover_push as _pp
        b = base or _SONDE_UDP.get("base") or BASIS
        cfg_p = os.path.join(b, _pp.CFG_NAME)
        db_p = db_path or _S.get("db") or db_pfad(b)
        cfg = _pp.load_cfg(cfg_p)
        if cfg.get("enabled") != "1" or cfg.get("src_sonde") != "1":
            return False
        if not _pp.consider(db_p, cfg, "sonde", text, now=now, edge=True):
            return False
        _pp.post(cfg["user"], cfg["token"], "Lage Pi", text, _pp.priority_for("sonde"),
                 timeout=SONDE_PUSH_TIMEOUT_S, opener=opener)
        return True
    except Exception:
        return False


def _sonde_db_speichern(sd, db_path=None, now=None):
    """Persistiert eine Sonde in sonden_log (SQLite WAL) und bereinigt Zeilen > 48 h. Wirft nie."""
    now = time.time() if now is None else float(now)
    path = db_path or _S.get("db")
    if not path:
        return False
    try:
        con = _con(path)
        try:
            with con:
                con.execute(
                    "INSERT INTO sonden_log (serial, typ, freq_mhz, startort, tag, max_alt_m, status, "
                    "last_lat, last_lon, last_alt_m, last_vel_v, dist_km, bearing_deg, burst_ts, "
                    "land_lat, land_lon, land_dist_km, land_bearing, land_eta_s, sent_rings, end_sent, "
                    "first_ts, last_ts, updated_ts) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(serial) DO UPDATE SET typ=excluded.typ, freq_mhz=excluded.freq_mhz, "
                    "startort=excluded.startort, tag=excluded.tag, max_alt_m=excluded.max_alt_m, status=excluded.status, "
                    "last_lat=excluded.last_lat, last_lon=excluded.last_lon, last_alt_m=excluded.last_alt_m, "
                    "last_vel_v=excluded.last_vel_v, dist_km=excluded.dist_km, bearing_deg=excluded.bearing_deg, "
                    "burst_ts=excluded.burst_ts, land_lat=excluded.land_lat, land_lon=excluded.land_lon, "
                    "land_dist_km=excluded.land_dist_km, land_bearing=excluded.land_bearing, land_eta_s=excluded.land_eta_s, "
                    "sent_rings=excluded.sent_rings, end_sent=excluded.end_sent, last_ts=excluded.last_ts, updated_ts=excluded.updated_ts",
                    (
                        sd["serial"], sd.get("typ") or "", sd.get("freq_mhz"), sd.get("startort") or "", sd.get("tag") or "",
                        sd.get("max_alt_m") or 0.0, sd.get("status") or "", sd.get("last_lat"), sd.get("last_lon"),
                        sd.get("last_alt_m"), sd.get("last_vel_v"), sd.get("dist_km"), sd.get("bearing_deg"),
                        sd.get("burst_ts"), sd.get("land_lat"), sd.get("land_lon"), sd.get("land_dist_km"),
                        sd.get("land_bearing"), sd.get("land_eta_s"),
                        json.dumps(sorted(sd.get("sent_rings") or [])), int(bool(sd.get("end_sent"))),
                        sd.get("first_ts") or now, sd.get("last_ts") or now, now,
                    ),
                )
                con.execute("DELETE FROM sonden_log WHERE last_ts < ?", (now - SONDE_LOG_KEEP_S,))
        finally:
            con.close()
        return True
    except Exception:
        _S["fehler"] += 1
        return False


def _sonde_db_laden(db_path, now=None):
    """Laedt Sonden der letzten 12 h (inkl. sent_rings/end_sent gegen Neustart-Doppelpush). Wirft nie."""
    now = time.time() if now is None else float(now)
    if not db_path or not os.path.isfile(db_path):
        return 0
    try:
        init_db(db_path)
        con = _con(db_path)
        try:
            rows = con.execute(
                "SELECT serial, typ, freq_mhz, startort, tag, max_alt_m, status, last_lat, last_lon, last_alt_m, "
                "last_vel_v, dist_km, bearing_deg, burst_ts, land_lat, land_lon, land_dist_km, land_bearing, "
                "land_eta_s, sent_rings, end_sent, first_ts, last_ts FROM sonden_log WHERE last_ts >= ?",
                (now - 12 * 3600,),
            ).fetchall()
        finally:
            con.close()
        n = 0
        with _SONDE_LOCK:
            for r in rows or []:
                try:
                    rings = set(json.loads(r[19] or "[]"))
                except Exception:
                    rings = set()
                _SONDEN_RAM[r[0]] = {
                    "serial": r[0], "id": r[0], "typ": r[1] or "", "freq_mhz": r[2],
                    "startort": r[3] or "Unbekannt", "tag": r[4] or "", "max_alt_m": float(r[5] or 0.0),
                    "status": r[6] or "Signal verloren", "last_lat": r[7], "last_lon": r[8],
                    "last_alt_m": r[9], "last_vel_v": r[10], "dist_km": r[11], "bearing_deg": r[12],
                    "burst_ts": r[13], "land_lat": r[14], "land_lon": r[15], "land_dist_km": r[16],
                    "land_bearing": r[17], "land_eta_s": r[18], "sent_rings": rings,
                    "end_sent": bool(r[20]), "first_ts": r[21], "last_ts": r[22], "letzte_t": r[22],
                    "punkte": [], "nullgrad_m": None, "max_alt": float(r[5] or 0.0),
                }
                n += 1
        return n
    except Exception:
        return 0


def sonde_verlauf_12h(db_path=None, now=None):
    """Liefert kompakte 12h-Sonden-Vergleichsliste aus sonden_log (Fallback RAM). Wirft nie."""
    now = time.time() if now is None else float(now)
    path = db_path or _S.get("db")
    out = []
    try:
        if path and os.path.isfile(path):
            con = _con(path)
            try:
                rows = con.execute(
                    "SELECT serial, typ, freq_mhz, startort, tag, max_alt_m, status, dist_km, bearing_deg, "
                    "land_dist_km, last_ts FROM sonden_log WHERE last_ts >= ? ORDER BY last_ts DESC LIMIT 20",
                    (now - 12 * 3600,),
                ).fetchall()
            finally:
                con.close()
            for r in rows or []:
                out.append({
                    "serial": r[0], "typ": r[1] or "", "freq_mhz": r[2],
                    "startort": r[3] or "Unbekannt", "tag": r[4] or "",
                    "max_alt_m": int(round(r[5])) if r[5] is not None else None,
                    "status": r[6] or "", "dist_km": round(r[7], 1) if r[7] is not None else None,
                    "richtung": _sonde_dir_txt(r[8]) if r[8] is not None else "–",
                    "land_km": round(r[9], 1) if r[9] is not None else None,
                    "zeit": zeit_txt(r[10]) if r[10] else "–",
                })
            return out
    except Exception:
        pass
    with _SONDE_LOCK:
        for sd in sorted(_SONDEN_RAM.values(), key=lambda x: x.get("last_ts") or 0, reverse=True)[:20]:
            if now - (sd.get("last_ts") or 0) <= 12 * 3600:
                out.append({
                    "serial": sd["serial"], "typ": sd.get("typ") or "", "freq_mhz": sd.get("freq_mhz"),
                    "startort": sd.get("startort") or "Unbekannt", "tag": sd.get("tag") or "",
                    "max_alt_m": int(round(sd["max_alt_m"])) if sd.get("max_alt_m") is not None else None,
                    "status": sd.get("status") or "", "dist_km": sd.get("dist_km"),
                    "richtung": _sonde_dir_txt(sd.get("bearing_deg")), "land_km": sd.get("land_dist_km"),
                    "zeit": zeit_txt(sd["last_ts"]) if sd.get("last_ts") else "–",
                })
    return out


def sonde_ingest_udp(raw, now=None, ehs_wind=None, base=None, db_path=None, push_opener=None):
    """Verarbeitet ein UDP-Paket (Chasemapper/rdz_ttgo_sonde): GPS-Schutz, Multi-Sonden, Startort,
    Aufstiegs-Profil, 4-Stufen-Landeprognose (25/15/10/5 km), Pushover (src_sonde, kein Mesh), DB. Wirft nie."""
    now = time.time() if now is None else float(now)
    pkt = _sonde_parse_packet(raw, now)
    if pkt is None:
        return None
    pushes = []
    with _SONDE_LOCK:
        sid = pkt["serial"]
        sd = _SONDEN_RAM.get(sid)
        if sd is None:
            st_name, st_tag = _sonde_startort(pkt["lat"], pkt["lon"], pkt["typ"])
            sd = {
                "serial": sid, "id": sid, "typ": pkt["typ"], "freq_mhz": pkt["freq_mhz"],
                "startort": st_name, "tag": st_tag, "max_alt_m": pkt["alt"], "max_alt": pkt["alt"],
                "status": "Aufstieg" if pkt["vel_v"] > SONDE_STEIG_MIN else "Aktiv",
                "first_ts": pkt["t"], "last_ts": pkt["t"], "letzte_t": pkt["t"],
                "punkte": [], "nullgrad_m": None, "burst_ts": None,
                "sent_rings": set(), "end_sent": False,
                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,
            }
            _SONDEN_RAM[sid] = sd
        else:
            if pkt["typ"] and "SGM" in pkt["typ"].upper():
                sd["typ"] = pkt["typ"]
                if not sd.get("tag"):
                    sd["tag"] = "[MILITÄR / ÜBUNGSPLATZ]"
            if pkt["freq_mhz"] is not None:
                sd["freq_mhz"] = pkt["freq_mhz"]
        sd["last_lat"], sd["last_lon"], sd["last_alt_m"] = pkt["lat"], pkt["lon"], pkt["alt"]
        sd["last_vel_v"], sd["last_vel_h"], sd["last_heading"] = pkt["vel_v"], pkt["vel_h"], pkt["heading"]
        sd["last_ts"], sd["letzte_t"] = pkt["t"], pkt["t"]
        if pkt["alt"] > (sd.get("max_alt_m") or 0.0):
            sd["max_alt_m"] = pkt["alt"]
            sd["max_alt"] = pkt["alt"]
        dkm, brg = _peilung(HOME_LAT, HOME_LON, pkt["lat"], pkt["lon"])
        sd["dist_km"], sd["bearing_deg"] = round(dkm, 1), round(brg, 0)

        # Aufstieg: Profil + Nullgradgrenze
        if pkt["vel_v"] > SONDE_STEIG_MIN:
            sd["status"] = "Aufstieg"
            sd["punkte"].append({
                "t": pkt["t"], "alt": pkt["alt"], "lat": pkt["lat"], "lon": pkt["lon"],
                "temp": pkt["temp"], "hum": pkt["hum"], "pres": pkt["pres"],
                "vel_h": pkt["vel_h"], "heading": pkt["heading"],
            })
            if len(sd["punkte"]) > SONDE_MAX_PUNKTE:
                sd["punkte"] = sd["punkte"][-SONDE_MAX_PUNKTE:]
            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])
        elif pkt["vel_v"] < 0.0:
            # Abstieg / Burst
            if sd.get("burst_ts") is None:
                sd["burst_ts"] = pkt["t"]
            sd["status"] = "Abstieg"
            lp = _sonde_landeprognose(sd, ehs_wind=ehs_wind)
            if lp:
                sd["land_lat"], sd["land_lon"] = lp["lat"], lp["lon"]
                sd["land_dist_km"], sd["land_bearing"], sd["land_eta_s"] = lp["dist_km"], lp["bearing"], lp["eta_s"]
                # 4-Stufen-Ringe (25 / 15 / 10 / 5 km): bei Sprung nur innerster neuer Ring
                erreicht = [r for r in SONDE_RINGS_KM if lp["dist_km"] <= r]
                neu = [r for r in erreicht if r not in sd["sent_rings"]]
                if neu:
                    inner = min(neu)
                    for r in erreicht:
                        sd["sent_rings"].add(r)
                    eta_m = max(1, int(round(lp["eta_s"] / 60.0)))
                    tag_s = (" " + sd["tag"]) if sd.get("tag") else ""
                    txt = "🎈 Sonde %s%s Zielraum <=%d km: Landung %.5f, %.5f (%.1f km %s, aktuell %d m, ETA ~%d Min.)" % (
                        sid, tag_s, inner, lp["lat"], lp["lon"], lp["dist_km"], _sonde_dir_txt(lp["bearing"]),
                        int(round(pkt["alt"])), eta_m,
                    )
                    pushes.append(txt)
            # Bodenannaeherung < 800 m -> einmalige Endposition
            if pkt["alt"] < SONDE_END_ALT_M and not sd.get("end_sent"):
                sd["end_sent"] = True
                sd["status"] = "Gelandet"
                ltxt = (" · Prognose %.5f, %.5f" % (sd["land_lat"], sd["land_lon"])) if sd.get("land_lat") is not None else ""
                pushes.append("📍 Sonden-Endposition %s: letzte GPS %.5f, %.5f (%d m)%s" % (
                    sid, pkt["lat"], pkt["lon"], int(round(pkt["alt"])), ltxt))
        snap = dict(sd)
    _sonde_db_speichern(snap, db_path=db_path, now=now)
    for txt in pushes:
        _sonde_pushover(txt, base=base, db_path=db_path, now=now, opener=push_opener)
    return snap


def sonde_check_timeouts(now=None, base=None, db_path=None, push_opener=None):
    """Markiert > 10 Min. stille Sonden als 'Signal verloren' und loest bei > 90 s Signalabriss
    im Abstieg unterhalb Burst einmalig die Endpositions-Meldung aus. Wirft nie."""
    now = time.time() if now is None else float(now)
    pushes = []
    dirty = []
    with _SONDE_LOCK:
        for sid, sd in _SONDEN_RAM.items():
            alter = now - float(sd.get("last_ts") or 0.0)
            if sd.get("status") == "Abstieg" and sd.get("burst_ts") is not None and not sd.get("end_sent") and alter >= SONDE_END_TIMEOUT_S:
                sd["end_sent"] = True
                sd["status"] = "Signal verloren"
                ltxt = (" · Prognose %.5f, %.5f" % (sd["land_lat"], sd["land_lon"])) if sd.get("land_lat") is not None else ""
                pushes.append("📍 Sonden-Endposition %s: letzte GPS %.5f, %.5f (%d m)%s" % (
                    sid, float(sd.get("last_lat") or 0.0), float(sd.get("last_lon") or 0.0),
                    int(round(float(sd.get("last_alt_m") or 0.0))), ltxt))
                dirty.append(dict(sd))
            elif alter >= SONDE_TIMEOUT_S and sd.get("status") not in ("Signal verloren", "Gelandet"):
                sd["status"] = "Signal verloren"
                dirty.append(dict(sd))
    for snap in dirty:
        _sonde_db_speichern(snap, db_path=db_path, now=now)
    for txt in pushes:
        _sonde_pushover(txt, base=base, db_path=db_path, now=now, opener=push_opener)
    return len(dirty)


def _sonde_udp_loop(port, base):
    import socket as _sk
    sock = None
    try:
        sock = _sk.socket(_sk.AF_INET, _sk.SOCK_DGRAM)
        sock.setsockopt(_sk.SOL_SOCKET, _sk.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.settimeout(1.0)
        _SONDE_UDP["running"] = True
        _SONDE_UDP["port"] = port
        last_chk = time.time()
        while _SONDE_UDP.get("running"):
            try:
                data, _addr = sock.recvfrom(8192)
                if data:
                    res = sonde_ingest_udp(data, base=base)
                    if res is not None:
                        _SONDE_UDP["rx_ok"] = int(_SONDE_UDP.get("rx_ok") or 0) + 1
                        _SONDE_UDP["last_ts"] = time.time()
            except _sk.timeout:
                pass
            except Exception:
                _SONDE_UDP["rx_err"] = int(_SONDE_UDP.get("rx_err") or 0) + 1
            now = time.time()
            if now - last_chk >= 15.0:
                last_chk = now
                sonde_check_timeouts(now, base=base)
    except Exception:
        _SONDE_UDP["running"] = False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def sonde_udp_start(base=None, port=None):
    """Startet den Chasemapper-UDP-Listener genau einmal als Daemon-Thread. Port 0 = deaktiviert. -> Port oder 0. Wirft nie."""
    try:
        with _SONDE_LOCK:
            if _SONDE_UDP.get("thread") is not None and _SONDE_UDP["thread"].is_alive():
                return int(_SONDE_UDP.get("port") or 0)
            b = base or BASIS
            p = _sonde_read_udp_port(b) if port is None else int(port)
            _SONDE_UDP["base"] = b
            if p <= 0:
                _SONDE_UDP["port"] = 0
                _SONDE_UDP["running"] = False
                return 0
            th = threading.Thread(target=_sonde_udp_loop, args=(p, b), name="sonde-udp", daemon=True)
            _SONDE_UDP["thread"] = th
            _SONDE_UDP["port"] = p
            th.start()
            return p
    except Exception:
        return 0


def sonde_udp_status(now=None, db_path=None):
    """Kompakter Status fuer Kachel 2 auf /wetter (UDP-Standby, aktive Sonden, 12h-Vergleich). Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        sonde_check_timeouts(now, db_path=db_path)
        aktive = []
        with _SONDE_LOCK:
            for sd in sorted(_SONDEN_RAM.values(), key=lambda x: x.get("last_ts") or 0, reverse=True):
                alter = now - float(sd.get("last_ts") or 0.0)
                if alter < SONDE_TIMEOUT_S and sd.get("status") not in ("Signal verloren",):
                    aktive.append({
                        "serial": sd["serial"], "typ": sd.get("typ") or "", "freq_mhz": sd.get("freq_mhz"),
                        "startort": sd.get("startort") or "Unbekannt", "tag": sd.get("tag") or "",
                        "status": sd.get("status") or "Aktiv",
                        "alt_m": int(round(sd["last_alt_m"])) if sd.get("last_alt_m") is not None else None,
                        "max_alt_m": int(round(sd["max_alt_m"])) if sd.get("max_alt_m") is not None else None,
                        "vel_v": round(sd["last_vel_v"], 1) if sd.get("last_vel_v") is not None else None,
                        "dist_km": sd.get("dist_km"), "richtung": _sonde_dir_txt(sd.get("bearing_deg")),
                        "nullgrad_m": int(round(sd["nullgrad_m"])) if sd.get("nullgrad_m") is not None else None,
                        "land_km": sd.get("land_dist_km"), "land_richtung": _sonde_dir_txt(sd.get("land_bearing")),
                        "land_lat": sd.get("land_lat"), "land_lon": sd.get("land_lon"),
                        "land_eta_min": max(1, int(round(sd["land_eta_s"] / 60.0))) if sd.get("land_eta_s") else None,
                        "zeit": zeit_txt(sd["last_ts"]) if sd.get("last_ts") else "–",
                    })
        port = int(_SONDE_UDP.get("port") or _sonde_read_udp_port(_SONDE_UDP.get("base")))
        st_txt = ("%d aktive Sonde%s (UDP %d)" % (len(aktive), "" if len(aktive) == 1 else "n", port)) if aktive else ("Standby · UDP %d bereit" % port if port else "UDP deaktiviert")
        return {
            "port": port, "aktiv": bool(_SONDE_UDP.get("running")),
            "status": st_txt, "aktive": aktive, "verlauf_12h": sonde_verlauf_12h(db_path=db_path, now=now),
        }
    except Exception:
        return {"port": SONDE_UDP_PORT_DEFAULT, "aktiv": False, "status": "Standby", "aktive": [], "verlauf_12h": []}


def _q(key, name, schicht, wert, ts, now, flag, txt):'''

MOS_ANCHOR_FUNK_TBEAM = '''    sa = sonde_abruf(now)
    if sa["aktiv"]:
        fr = [s for s in sa["sonden"].values() if now - s["letzte_t"] < FRISCH_S]
        mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km",
                          {"sonden": [{"id": s["id"], "max_alt": int(s["max_alt"]), "nullgrad_m": int(s["nullgrad_m"]) if s.get("nullgrad_m") is not None else None, "punkte": len(s["punkte"])} for s in sa["sonden"].values()],
                           "status": sa["status"]}, max((s["letzte_t"] for s in sa["sonden"].values()), default=None), now, "OK" if fr else "Standby", sa["status"] if fr else "keine Sonde im Aufstieg"))
    else:
        mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km", None, None, now, "Standby", STANDBY_TEXT))'''

MOS_NEW_FUNK_TBEAM = '''    try:
        _SONDE_UDP["ehs_wind"] = _sonde_ehs_schichten_aus_adsb(e.get("adsb"), now)
    except Exception:
        pass
    sa = sonde_abruf(now)
    su = sonde_udp_status(now)
    _alle_sonden = dict(sa["sonden"])
    with _SONDE_LOCK:
        for _sid, _sd in _SONDEN_RAM.items():
            if now - float(_sd.get("last_ts") or 0.0) < FRISCH_S:
                _alle_sonden[_sid] = dict(_sd)
    if _alle_sonden:
        fr = [s for s in _alle_sonden.values() if now - float(s.get("letzte_t") or s.get("last_ts") or 0) < FRISCH_S]
        mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km",
                          {"sonden": [{"id": s["id"], "max_alt": int(s.get("max_alt") or s.get("max_alt_m") or 0), "nullgrad_m": int(s["nullgrad_m"]) if s.get("nullgrad_m") is not None else None, "punkte": len(s.get("punkte") or [])} for s in _alle_sonden.values()],
                           "status": su["status"] if su["aktive"] else sa["status"]}, max((float(s.get("letzte_t") or s.get("last_ts") or 0) for s in _alle_sonden.values()), default=None), now, "OK" if fr else "Standby", su["status"] if fr else "keine Sonde im Aufstieg"))
    else:
        mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km", None, None, now, "Standby", STANDBY_TEXT))'''

MOS_ANCHOR_FUNK_RET = '''    return {"boden": {"hoehe_m": 432, "quellen": boden_q}, "mitte": {"von_m": 500, "bis_m": 7000, "quellen": mitte_q}, "jet": {"von_m": 7000, "bis_m": 12000, "quellen": jet_q},
            "regime": r, "regime_name": REGIME_NAME[r], "boden_c": boden_c, "stand": zeit_txt(now),
            "_roh": {"modes": vm, "acars": vac, "sonden": {k: v for k, v in sa["sonden"].items() if now - v["letzte_t"] < FRISCH_S}, "werte": werte, "qc": qc, "inversion": inv,
                     "ring": e.get("acars_ring"), "adsb_roh": e.get("adsb")}}'''

MOS_NEW_FUNK_RET = '''    return {"boden": {"hoehe_m": 432, "quellen": boden_q}, "mitte": {"von_m": 500, "bis_m": 7000, "quellen": mitte_q}, "jet": {"von_m": 7000, "bis_m": 12000, "quellen": jet_q},
            "regime": r, "regime_name": REGIME_NAME[r], "boden_c": boden_c, "stand": zeit_txt(now), "sonden_udp": su,
            "_roh": {"modes": vm, "acars": vac, "sonden": {k: v for k, v in _alle_sonden.items() if now - float(v.get("letzte_t") or v.get("last_ts") or 0) < FRISCH_S}, "werte": werte, "qc": qc, "inversion": inv,
                     "ring": e.get("acars_ring"), "adsb_roh": e.get("adsb")}}'''

# =============================================================================
# 4. Patch wetter_page.py (Kachel 2 Sonden-Abschnitt + 12h-Vergleich, keine Kachel-in-Kachel)
# =============================================================================
PAGE_ANCHOR_K2_END = '''h+=zi('k2','433-MHz-Sensoren ('+se.length+')',t+'<div class="small" style="margin-top:4px">Median aller frischen Außensensoren, Ausreißer werden automatisch ausgeblendet.</div>');return h;}'''

PAGE_NEW_K2_END = '''h+=zi('k2','433-MHz-Sensoren ('+se.length+')',t+'<div class="small" style="margin-top:4px">Median aller frischen Außensensoren, Ausreißer werden automatisch ausgeblendet.</div>');
/* sonde-udp-1 */
var su=k.sonden_udp;
if(su){var sa=su.aktive||[],sv=su.verlauf_12h||[],sb='<div class="small">'+esc(su.status||'Standby')+'</div>';
for(var q=0;q<sa.length;q++){var s=sa[q],tg=s.tag?' <span class="bd dr">'+esc(s.tag)+'</span>':'';
var ln='<b>'+esc(s.serial)+'</b>'+(s.typ?' ('+esc(s.typ)+')':'')+tg+' · '+esc(s.startort||'Unbekannt')+' · '+esc(s.status||'')+(s.alt_m!=null?' · '+n(s.alt_m,0)+' m':'')+(s.dist_km!=null?' · '+n(s.dist_km,1)+' km '+esc(s.richtung||''):'');
if(s.land_km!=null&&s.land_lat!=null){ln+='<br><span class="gelb">Landung ca. '+n(s.land_km,1)+' km '+esc(s.land_richtung||'')+(s.land_eta_min!=null?' · ETA ~'+s.land_eta_min+' Min.':'')+' · '+n(s.land_lat,5)+', '+n(s.land_lon,5)+'</span>';}
sb+=zl(ln,'',hm(s.zeit));}
h+=sec('🎈 Wettersonden (T-Beam UDP)',sb);
var vt='';
if(sv.length){vt='<table><tr><th>Sonde</th><th>Startort</th><th>Max</th><th>Status</th><th>Dist.</th></tr>';
for(var v=0;v<sv.length;v++){var x=sv[v];vt+='<tr><td>'+esc(x.serial)+(x.tag?' <span class="gelb">'+esc(x.tag)+'</span>':'')+'</td><td>'+esc(x.startort||'–')+'</td><td>'+(x.max_alt_m!=null?n(x.max_alt_m,0)+' m':'–')+'</td><td>'+esc(x.status||'–')+'</td><td>'+(x.dist_km!=null?n(x.dist_km,1)+' km':'–')+'</td></tr>';}
vt+='</table>';}else{vt='<div class="small">Keine Wettersonden in den letzten 12 Stunden.</div>';}
h+=zi('k2s','12h-Sonden-Vergleich ('+sv.length+')',vt);}
return h;}'''


# =============================================================================
# Transformations-Helfer
# =============================================================================
def _replace_once(src, old, new, label):
    n = src.count(old)
    if n != 1:
        raise RuntimeError("Anker %s: %d Treffer (erwartet 1)" % (label, n))
    return src.replace(old, new, 1)


def patch_pushover_push(src):
    if MARKER in src:
        return src, False
    out = _replace_once(src, PUSH_ANCHOR_SRC, PUSH_NEW_SRC, "push:SOURCES")
    out = _replace_once(out, PUSH_ANCHOR_PUB, PUSH_NEW_PUB, "push:public")
    return out, True


def patch_dashboard(src):
    if MARKER in src:
        return src, False
    out = _replace_once(src, DASH_ANCHOR_CB, DASH_NEW_CB, "dash:pshSonde_cb")
    out = _replace_once(out, DASH_ANCHOR_FILL, DASH_NEW_FILL, "dash:pshSonde_fill")
    out = _replace_once(out, DASH_ANCHOR_BODY, DASH_NEW_BODY, "dash:pshSonde_body")
    return out, True


def patch_wetter_mos(src):
    if MARKER in src:
        return src, False
    if "wetter-radar-1" not in src:
        raise RuntimeError("Voraussetzung wetter-radar-1 (Schritt 1) fehlt in wetter_mos.py")
    out = _replace_once(src, MOS_ANCHOR_SQL, MOS_NEW_SQL, "mos:_SQL")
    out = _replace_once(out, MOS_ANCHOR_INSTALL, MOS_NEW_INSTALL, "mos:install")
    out = _replace_once(out, MOS_ANCHOR_RADAR_END, MOS_SONDE_BLOCK, "mos:sonde_block")
    out = _replace_once(out, MOS_ANCHOR_FUNK_TBEAM, MOS_NEW_FUNK_TBEAM, "mos:funk_tbeam")
    out = _replace_once(out, MOS_ANCHOR_FUNK_RET, MOS_NEW_FUNK_RET, "mos:funk_ret")
    return out, True


def patch_wetter_page(src):
    if MARKER in src:
        return src, False
    if "wetter-radar-1" not in src:
        raise RuntimeError("Voraussetzung wetter-radar-1 (Schritt 1) fehlt in wetter_page.py")
    out = _replace_once(src, PAGE_ANCHOR_K2_END, PAGE_NEW_K2_END, "page:k2_sonden")
    return out, True


def sha16_and_bytes(path):
    raw = open(path, "rb").read()
    return hashlib.sha256(raw).hexdigest()[:16], len(raw)


def patch_fullcheck(src, dash_sha16, dash_bytes, push_sha16, push_bytes):
    out = src
    out, n1 = re.subn(r'^(DASH_SHA16="\$\{FC_DASH_SHA16:-)[^}]+(\}")', r'\g<1>' + dash_sha16 + r'\g<2>', out, count=1, flags=re.M)
    out, n2 = re.subn(r'^(DASH_BYTES="\$\{FC_DASH_BYTES:-)[^}]+(\}")', r'\g<1>' + str(dash_bytes) + r'\g<2>', out, count=1, flags=re.M)
    out, n3 = re.subn(r'^(PUSH_SHA16="\$\{FC_PUSH_SHA16:-)[^}]+(\}")', r'\g<1>' + push_sha16 + r'\g<2>', out, count=1, flags=re.M)
    out, n4 = re.subn(r'^(PUSH_BYTES="\$\{FC_PUSH_BYTES:-)[^}]+(\}")', r'\g<1>' + str(push_bytes) + r'\g<2>', out, count=1, flags=re.M)
    if (n1, n2, n3, n4) != (1, 1, 1, 1):
        raise RuntimeError("fullcheck.sh Pins nicht gefunden: %s" % ((n1, n2, n3, n4),))
    return out, out != src


TARGETS = (
    ("pushover_push.py", patch_pushover_push),
    ("dashboard.py", patch_dashboard),
    ("wetter_mos.py", patch_wetter_mos),
    ("wetter_page.py", patch_wetter_page),
)


def atomic_write_preserve(path, content):
    st = os.stat(path)
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".patch_", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_dashboard_port(app_dir):
    """Liest PORT=<Zahl> aus config.py (Standard 5000, nie 8000/8080)."""
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\s*PORT\s*=\s*(\d+)\b", line)
                    if m:
                        p = int(m.group(1))
                        if 1024 <= p <= 65535 and p not in (8000, 8080):
                            return p
    except Exception:
        pass
    return 5000


def http_get_status(port, path, timeout=5.0):
    try:
        con = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            con.request("GET", path)
            resp = con.getresponse()
            resp.read(256)
            return resp.status
        finally:
            con.close()
    except Exception:
        return 0


def wait_http_ready(port, timeout_s=120.0):
    t0 = time.time()
    while time.time() - t0 <= timeout_s:
        if http_get_status(port, "/", timeout=3.0) == 200:
            return int(round(time.time() - t0))
        time.sleep(3.0)
    return None


def journal_tracebacks(since_str):
    try:
        p = subprocess.run(
            ["journalctl", "-u", SERVICE, "--since", since_str, "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=15
        )
        return sum(1 for ln in (p.stdout or "").splitlines() if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def verify_live(port, since_str):
    boot_s = wait_http_ready(port, 120.0)
    codes = {p: http_get_status(port, p, timeout=5.0) for p in CHECK_PATHS}
    tbs = journal_tracebacks(since_str)
    ok = boot_s is not None and all(v == 200 for v in codes.values()) and tbs == 0
    return ok, boot_s, codes, tbs


def restore_backups(backups):
    for orig_path, bak_path in backups:
        try:
            with open(bak_path, "r", encoding="utf-8") as fh:
                old = fh.read()
            atomic_write_preserve(orig_path, old)
        except Exception:
            pass


# =============================================================================
# Selbsttest
# =============================================================================
def run_selftest(app_dir, fullcheck_path=None):
    checks = []
    errors = []

    def ck(cond, msg):
        if cond:
            checks.append(msg)
        else:
            errors.append(msg)

    src_dir = app_dir if os.path.isfile(os.path.join(app_dir, "wetter_mos.py")) else "/workspace/sta-audit"
    fc_src = fullcheck_path or (DEFAULT_FULLCHECK if os.path.isfile(DEFAULT_FULLCHECK) else os.path.join(src_dir, "fullcheck.sh"))
    tmp = tempfile.mkdtemp(prefix="sonde_udp_test_")
    try:
        for fname in ("pushover_push.py", "dashboard.py", "wetter_mos.py", "wetter_page.py", "acars_wetter.py", "database.py"):
            sp = os.path.join(src_dir, fname)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(tmp, fname))
        if os.path.isfile(fc_src):
            shutil.copy2(fc_src, os.path.join(tmp, "fullcheck.sh"))

        orig_contents = {}
        for fname, fn in TARGETS:
            p = os.path.join(tmp, fname)
            ck(os.path.isfile(p), "Datei vorhanden: %s" % fname)
            if not os.path.isfile(p):
                continue
            src = open(p, "r", encoding="utf-8").read()
            orig_contents[fname] = src
            already = MARKER in src
            out, changed = fn(src)
            ck((not changed) if already else changed, "%s: Patch ok" % fname)
            os.chmod(p, 0o644)
            atomic_write_preserve(p, out)
            ck((os.stat(p).st_mode & 0o777) == 0o644, "%s: Rechte erhalten (644)" % fname)
            out2, changed2 = fn(out)
            ck((not changed2) and out2 == out, "%s: 2. Lauf idempotent" % fname)
            py_compile.compile(p, doraise=True)
            ck(True, "%s: py_compile ok" % fname)

        # fullcheck.sh Pin-Update testen
        fc_tmp = os.path.join(tmp, "fullcheck.sh")
        if os.path.isfile(fc_tmp):
            fc_orig = open(fc_tmp, "r", encoding="utf-8").read()
            orig_contents["fullcheck.sh"] = fc_orig
            d_s, d_b = sha16_and_bytes(os.path.join(tmp, "dashboard.py"))
            p_s, p_b = sha16_and_bytes(os.path.join(tmp, "pushover_push.py"))
            fc_new, _ = patch_fullcheck(fc_orig, d_s, d_b, p_s, p_b)
            atomic_write_preserve(fc_tmp, fc_new)
            ck(d_s in fc_new and str(d_b) in fc_new and p_s in fc_new and str(p_b) in fc_new, "fullcheck.sh Pins aktualisiert")

        # Imports aus Temp
        sys.path.insert(0, tmp)
        for mod in ("pushover_push", "acars_wetter", "wetter_mos", "wetter_page"):
            sys.modules.pop(mod, None)
        import pushover_push as pp
        import wetter_mos as wm
        import wetter_page as wp

        # Bestehende Modultests muessen weiter gruen sein
        ck("pushoverKachel ok" in str(pp.selftest()), "pushover_push.selftest ok")
        wm_n, wm_err = wm.selftest()
        ck(wm_n >= 70 and not wm_err, "wetter_mos.selftest ok (%d, %s)" % (wm_n, wm_err))
        ck("selftest wetterPage ok" in str(wp.selftest()), "wetter_page.selftest ok")

        # Pushover src_sonde + 0 Mesh pruefen
        cfg_p = os.path.join(tmp, "pushover.cfg")
        db_p = os.path.join(tmp, "lagezentrum.db")
        wm.init_db(db_p)
        wm._S["db"] = db_p
        wm._SONDEN_RAM.clear()

        # src_sonde aus -> 0 Pushover
        sent = []

        class _FakeResp:
            def read(self, n):
                return b'{"status":1}'

        def fake_opener(req, timeout=2.0):
            sent.append((req.full_url, timeout, req.data.decode("utf-8", errors="ignore")))
            return _FakeResp()

        pp.save(cfg_p, {"enabled": "1", "user": "u" * 30, "token": "t" * 30, "src_sonde": "0"})
        ck(pp.load_cfg(cfg_p)["src_sonde"] == "0", "src_sonde aus gespeichert")

        T0 = 1797650000.0
        # GPS-Null-Schutz (0,0 / ausserhalb / alt<=0)
        ck(wm.sonde_ingest_udp({"callsign": "BAD1", "latitude": 0.0, "longitude": 0.0, "altitude": 5000, "vel_v": -5}, T0, base=tmp, db_path=db_p, push_opener=fake_opener) is None, "GPS (0,0) verworfen")
        ck(wm.sonde_ingest_udp({"callsign": "BAD2", "latitude": 60.0, "longitude": 11.0, "altitude": 5000, "vel_v": -5}, T0, base=tmp, db_path=db_p, push_opener=fake_opener) is None, "GPS ausserhalb 45..55 verworfen")
        ck(wm.sonde_ingest_udp({"callsign": "BAD3", "latitude": 49.55, "longitude": 11.15, "altitude": 0, "vel_v": -5}, T0, base=tmp, db_path=db_p, push_opener=fake_opener) is None, "GPS alt<=0 verworfen")
        ck(len(sent) == 0, "verworfenes GPS loest 0 Pushover aus")

        # Multi-Sonden + Startort + RS41-SGM + Aufstieg
        p_dwd = {"type": "PAYLOAD_SUMMARY", "callsign": "V1234567", "model": "RS41-SG", "freq": 403.5, "latitude": 49.43, "longitude": 11.90, "altitude": 1200.0, "vel_v": 5.2, "vel_h": 12.0, "heading": 270.0, "temp": 2.0, "humidity": 75.0, "pressure": 880.0}
        p_mil = {"id": "M9999999", "type": "RS41-SGM", "freq": 404.1, "lat": 49.70, "lon": 11.93, "alt": 1500.0, "vs": 6.0, "hs": 15.0, "dir": 250.0}
        s1 = wm.sonde_ingest_udp(json.dumps(p_dwd), T0, base=tmp, db_path=db_p, push_opener=fake_opener)
        s2 = wm.sonde_ingest_udp(json.dumps(p_mil), T0 + 1, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(s1["startort"] == "Kümmersbruck" and s1["tag"] == "" and s1["status"] == "Aufstieg", "DWD Kuemmersbruck erkannt")
        ck(s2["startort"] == "Grafenwöhr" and s2["tag"] == "[MILITÄR / ÜBUNGSPLATZ]", "Militaer Grafenwoehr + RS41-SGM getaggt")

        # Abstieg mit src_sonde=0 -> KEIN Pushover
        p_desc0 = {"callsign": "V1234567", "latitude": 49.5578, "longitude": 11.1550, "altitude": 3000.0, "vel_v": -6.0, "vel_h": 2.0, "heading": 90.0}
        wm.sonde_ingest_udp(p_desc0, T0 + 10, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == 0, "src_sonde=0 sendet 0 Pushover")

        # Jetzt src_sonde=1 aktivieren -> 4-Stufen-Ringe + EHS-Wind-Fallback + sent_rings + Endposition
        pp.save(cfg_p, {"src_sonde": "1"})
        wm._SONDEN_RAM.clear()
        ehs = [(2000.0, 270.0, 36.0)]  # 10 m/s Westwind -> driftet nach Ost
        # Sonde im Abstieg ca. 20 km westlich -> Zielraum <= 25 km
        wm.sonde_ingest_udp({"callsign": "R41TEST", "model": "RS41-SG", "freq": 402.7, "latitude": 49.5578, "longitude": 10.88, "altitude": 1500.0, "vel_v": -10.0}, T0 + 20, ehs_wind=ehs, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == 1 and "25+km" in sent[0][2] and sent[0][1] == 2.0, "Ring <=25 km gesendet (Timeout 2,0s): %s" % (sent,))
        # Gleicher Ring erneut -> kein Doppel-Push
        wm.sonde_ingest_udp({"callsign": "R41TEST", "model": "RS41-SG", "freq": 402.7, "latitude": 49.5578, "longitude": 10.89, "altitude": 1400.0, "vel_v": -10.0}, T0 + 25, ehs_wind=ehs, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == 1, "sent_rings verhindert Doppel-Push im gleichen Ring")
        # Sprung direkt in <= 5 km Ring -> nur innerster Ring (5 km)
        wm.sonde_ingest_udp({"callsign": "R41TEST", "model": "RS41-SG", "freq": 402.7, "latitude": 49.5578, "longitude": 11.14, "altitude": 1100.0, "vel_v": -10.0}, T0 + 30, ehs_wind=ehs, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == 2 and "5+km" in sent[1][2], "Sprung auf <=5 km sendet genau 1 Meldung")
        # Bodenannaeherung < 800 m -> einmalige Endposition
        wm.sonde_ingest_udp({"callsign": "R41TEST", "model": "RS41-SG", "freq": 402.7, "latitude": 49.5578, "longitude": 11.15, "altitude": 700.0, "vel_v": -5.0}, T0 + 40, ehs_wind=ehs, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == 3 and "Sonden-Endposition" in sent[2][2], "Endposition <800 m einmalig gesendet")
        # Zweites Paket unter 800 m -> KEINE zweite Endposition
        wm.sonde_ingest_udp({"callsign": "R41TEST", "model": "RS41-SG", "freq": 402.7, "latitude": 49.5578, "longitude": 11.15, "altitude": 600.0, "vel_v": -5.0}, T0 + 45, ehs_wind=ehs, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == 3, "Endposition nicht doppelt gesendet")

        # Signalabriss > 90 s im Abstieg loest Endposition aus + > 600 s markiert Signal verloren
        wm.sonde_ingest_udp({"callsign": "ABRISS1", "model": "RS41-SG", "freq": 403.0, "latitude": 49.55, "longitude": 11.15, "altitude": 1200.0, "vel_v": -8.0}, T0 + 50, ehs_wind=ehs, base=tmp, db_path=db_p, push_opener=fake_opener)
        n_before = len(sent)
        wm.sonde_check_timeouts(T0 + 150, base=tmp, db_path=db_p, push_opener=fake_opener)
        ck(len(sent) == n_before + 1 and "Sonden-Endposition" in sent[-1][2], "Signalabriss >90 s im Abstieg loest Endposition aus")
        ck(wm._SONDEN_RAM["ABRISS1"]["status"] == "Signal verloren", "Status nach Abriss: Signal verloren")

        # 12h-SQLite-Tabelle + Neustart-Persistenz von sent_rings
        con = sqlite3.connect(db_p)
        cnt = con.execute("SELECT COUNT(*) FROM sonden_log").fetchone()[0]
        con.close()
        ck(cnt >= 3, "sonden_log enthaelt %d Sonden" % cnt)
        wm._SONDEN_RAM.clear()
        loaded = wm._sonde_db_laden(db_p, T0 + 160)
        ck(loaded >= 3 and 5 in wm._SONDEN_RAM["R41TEST"]["sent_rings"] and wm._SONDEN_RAM["R41TEST"]["end_sent"], "sent_rings + end_sent ueber Neustart persistiert")

        # /wetter HTML + JS Syntax + keine Kachel-in-Kachel
        g = wm.berechnen({}, T0 + 160)
        html = wp.render_page("", g)
        ck("Wettersonden (T-Beam UDP)" in html and "12h-Sonden-Vergleich" in html, "wetter_page HTML enthaelt Sonden-Abschnitt")
        s_part = html.split("/* sonde-udp-1 */")[1].split("return h;}")[0]
        ck('class="card' not in s_part, "keine Kachel-in-Kachel im Sonden-Abschnitt")
        if shutil.which("node"):
            js_blocks = [m.group(2) for m in re.finditer(r"<script([^>]*)>(.*?)<\/script>", html, re.S) if "application/json" not in m.group(1)]
            jp = os.path.join(tmp, "check.js")
            open(jp, "w", encoding="utf-8").write("\n;\n".join(js_blocks))
            nr = subprocess.run(["node", "--check", jp], capture_output=True, text=True)
            ck(nr.returncode == 0, "node --check JS ok")

        # dashboard.py Checkbox-Check
        d_src = open(os.path.join(tmp, "dashboard.py"), "r", encoding="utf-8").read()
        ck('id="pshSonde"' in d_src and "src_sonde" in d_src and "Sonden-Landung" in d_src, "dashboard.py pshSonde Checkbox ok")

        # Rollback-Test
        bak_dir = os.path.join(tmp, "bak")
        os.makedirs(bak_dir, exist_ok=True)
        baks = []
        for fname, orig in orig_contents.items():
            bp = os.path.join(bak_dir, fname + ".bak")
            open(bp, "w", encoding="utf-8").write(orig)
            baks.append((os.path.join(tmp, fname), bp))
        restore_backups(baks)
        ck(all(open(os.path.join(tmp, f), "r", encoding="utf-8").read() == o for f, o in orig_contents.items()), "Rollback aller Dateien inkl. fullcheck.sh ok")
    except Exception as e:
        errors.append("Ausnahme: %s: %s" % (type(e).__name__, e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return len(checks), errors, src_dir


def apply_patch(app_dir, fullcheck_path):
    if os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    staged = []
    backups = []
    changed_files = []

    try:
        for fname, fn in TARGETS:
            p = os.path.join(app_dir, fname)
            if not os.path.isfile(p):
                raise RuntimeError("Datei fehlt: %s" % p)
            src = open(p, "r", encoding="utf-8").read()
            out, changed = fn(src)
            staged.append((fname, p, src, out, changed))
            if changed:
                changed_files.append(fname)

        if not changed_files:
            port = read_dashboard_port(app_dir)
            codes = {p: http_get_status(port, p, timeout=5.0) for p in CHECK_PATHS}
            print("BEREITS AKTIV %s (keine Aenderung, Port %d, HTTP %s)" % (
                MARKER, port, " ".join("%s=%d" % (k, v) for k, v in codes.items())))
            return 0

        # Syntax vorab pruefen
        tmp_chk = tempfile.mkdtemp(prefix="su_chk_")
        try:
            for fname, _p, _src, out, changed in staged:
                if changed:
                    tp = os.path.join(tmp_chk, fname)
                    open(tp, "w", encoding="utf-8").write(out)
                    py_compile.compile(tp, doraise=True)
        finally:
            shutil.rmtree(tmp_chk, ignore_errors=True)

        # Backups sichern und atomar schreiben
        for fname, p, _src, out, changed in staged:
            if not changed:
                continue
            bak = os.path.join(BACKUP_DIR, "%s.%s.%s.bak" % (fname, MARKER, ts))
            shutil.copy2(p, bak)
            backups.append((p, bak))
            atomic_write_preserve(p, out)

        # fullcheck.sh Pins fuer dashboard.py & pushover_push.py mitaktualisieren
        if fullcheck_path and os.path.isfile(fullcheck_path):
            d_s, d_b = sha16_and_bytes(os.path.join(app_dir, "dashboard.py"))
            p_s, p_b = sha16_and_bytes(os.path.join(app_dir, "pushover_push.py"))
            fc_src = open(fullcheck_path, "r", encoding="utf-8").read()
            fc_out, fc_ch = patch_fullcheck(fc_src, d_s, d_b, p_s, p_b)
            if fc_ch:
                bak = os.path.join(BACKUP_DIR, "fullcheck.sh.%s.%s.bak" % (MARKER, ts))
                shutil.copy2(fullcheck_path, bak)
                backups.append((fullcheck_path, bak))
                atomic_write_preserve(fullcheck_path, fc_out)
                changed_files.append("fullcheck.sh")

        since_str = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=60)
        port = read_dashboard_port(app_dir)
        ok, boot_s, codes, tbs = verify_live(port, since_str)
        h_str = " ".join("%s=%d" % (k, v) for k, v in codes.items())
        if ok:
            print("OK %s: gepatcht [%s], Backups in %s, Port %d, Boot %s s, HTTP %s, Tracebacks %d" % (
                MARKER, ", ".join(changed_files), BACKUP_DIR, port, boot_s, h_str, tbs))
            return 0

        print("FEHLER nach Neustart (Port %d, HTTP %s, Tracebacks %d) - stelle zurueck" % (port, h_str, tbs))
        restore_backups(backups)
        since_rb = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        _ok2, _b2, codes2, tbs2 = verify_live(port, since_rb)
        print("Zurueckgestellt: HTTP %s, Tracebacks %d" % (
            " ".join("%s=%d" % (k, v) for k, v in codes2.items()), tbs2))
        return 1
    except Exception as e:
        print("FEHLER %s: %s: %s" % (MARKER, type(e).__name__, e), file=sys.stderr)
        if backups:
            restore_backups(backups)
            subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        return 1


def main():
    ap = argparse.ArgumentParser(description="Patch %s (T-Beam UDP, Multi-Sonden, Landeprognose, Pushover)" % MARKER)
    ap.add_argument("--selftest", action="store_true", help="Nur Selbsttest ohne Systemaenderung")
    ap.add_argument("--app", default=DEFAULT_APP, help="App-Verzeichnis (Standard %s)" % DEFAULT_APP)
    ap.add_argument("--fullcheck", default=DEFAULT_FULLCHECK, help="Pfad zu fullcheck.sh (Standard %s)" % DEFAULT_FULLCHECK)
    args = ap.parse_args()
    if args.selftest:
        n_ok, errs, src_dir = run_selftest(args.app, args.fullcheck if os.path.isfile(args.fullcheck) else None)
        if errs:
            for e in errs:
                print("  FEHLER:", e)
            print("SELFTEST FEHLER: %d ok, %d Fehler (Quelle %s)" % (n_ok, len(errs), src_dir))
            return 1
        print("SELFTEST OK: %d ok, 0 Fehler (Quelle %s)" % (n_ok, src_dir))
        return 0
    return apply_patch(args.app, args.fullcheck)


if __name__ == "__main__":
    sys.exit(main())
