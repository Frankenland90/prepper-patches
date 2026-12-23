#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-zentral-s3.py  (Marker wetter-zentral-s3)

Frank 23.12.2026 (Stufe 3): Sonden-Persistenz + Mesh-1-Sensor-Steckplatz (auf Basis von Stufe 2).
  - wetter_mos.py:
      * Dauerhafte SQLite-Persistenz fuer Wettersonden-Aufstiegspunkte (Tabelle sonde_profil_cache
        in lagezentrum.db, max. 600 geduennte Punkte/Sonde, 30-s-Drosselung zum SSD-Schutz,
        sofortiges Flush bei Burst/Landung, 3-h-Ladefenster, 6-h-Bereinigung, kaputtes JSON
        wird still abgefangen).
      * Automatisches Laden bei install()/_sonde_db_laden() sowie Lazy-Load in
        sonde_hoehenprofil_schichten() -> Sondenwerte und Profil-Abdeckung % auf /adsb und
        /wetter ueberleben jeden Dashboard-Neustart.
      * Einheitlicher Mesh-1-Sensor-Steckplatz: mesh1_telemetry_laden() (nur lesend aus
        mesh1_telemetry_log in lagezentrum.db, Fallback 127.0.0.1:5001/telemetry?limit=80) +
        mesh1_sensoren_extrakt() mit Plausibilitaetsgrenzen, 45-Min./6-h-Alterung und
        sauberer Kennzeichnung von Forst-QNH (!8f582892) gegen Doppelzaehlung.
      * QUELLEN bleibt bewusst unveraendert (3 Quellen / 12 Regime), damit der Reifegrad nicht
        verfaelscht wird, solange noch kein externer Mesh-1-Temperatursensor dauerhaft liefert.
  - wetter_page.py (wetterpage-5 -> wetterpage-6):
      * 8. Sensor-Ampel-Eintrag (Mesh 1 Node-Sensoren) zeigt sofort echte Node-Werte (gruen/gelb)
        bzw. den ehrlichen Leerzustand 'Steckplatz aktiv' (ohne 'Stufe 3'-Platzhalter).
      * Standardmaessig zugeklapptes <details> (k2m: 'Mesh-1-Umwelt-Nodes (N)') bei der Sensor-Ampel.
  - dashboard.py, adsb_erweitert.py, fullcheck.sh bleiben unveraendert (Pins bleiben intakt).
  - Keine Neustart-Sperre. Backup, automatischer Rollback, fmg:fmg, idempotent.

Aufruf:
  sudo python3 /tmp/apply-wetter-zentral-s3.py
  python3 apply-wetter-zentral-s3.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

MARKER = "wetter-zentral-s3"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

REQUIRED_SECURITY_HEADERS = (
    ("content-security-policy", "default-src 'self'"),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "SAMEORIGIN"),
    ("referrer-policy", "same-origin"),
    ("permissions-policy", "camera=()"),
)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write_text(path: str, txt: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(txt)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    with open(path, "rb") as fh:
        return _sha256_bytes(fh.read())


def _chown_owner(path: str) -> None:
    if os.geteuid() != 0:
        return
    try:
        pw = pwd.getpwnam(OWNER_USER)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _replace_once(txt: str, old: str, new: str, label: str) -> str:
    c = txt.count(old)
    if c != 1:
        raise RuntimeError("%s: Anker nicht eindeutig (count=%d)" % (label, c))
    return txt.replace(old, new, 1)


def _run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


# ------------------------------------------------------------------ 1. wetter_mos.py
WZS3_MOS_BLOCK = r'''
# ===== wetterZentralS3: Sonden-Aufstiegspersistenz (sonde_profil_cache) + Mesh-1-Sensor-Steckplatz (mesh1_telemetry_log) =====
WZS3_MARKER = "wetter-zentral-s3"
SONDE_PROFIL_MAX_PUNKTE = 600      # geduennte Aufstiegspunkte je Sonde
SONDE_PROFIL_THROTTLE_S = 30.0     # hoechstens alle 30 s je Sonde schreiben (SSD-Schutz)
SONDE_PROFIL_TTL_S = 3 * 3600      # 3 h Ladefenster (= HP_SONDE_MAX_S)
SONDE_PROFIL_PRUNE_S = 6 * 3600    # alte Profile > 6 h automatisch aufraeumen
_SONDE_PROFIL_META = {"last_save": {}, "loaded_db": None}

MESH1_FORST_NODE = "!8f582892"
MESH1_FRISCH_S = 45 * 60           # <= 45 Min. = gruen (frisch)
MESH1_VERALTET_S = 6 * 3600        # <= 6 h = gelb (veraltet)
MESH1_HTTP_URL = "http://127.0.0.1:5001/telemetry?limit=80"


def _sonde_profil_ensure(con):
    """Legt sonde_profil_cache idempotent an."""
    con.execute(
        "CREATE TABLE IF NOT EXISTS sonde_profil_cache ("
        "serial TEXT PRIMARY KEY, letzte_t REAL NOT NULL, nullgrad_m REAL, "
        "max_alt_m REAL, punkte_json TEXT NOT NULL, updated_ts REAL NOT NULL)"
    )
    con.execute("CREATE INDEX IF NOT EXISTS sonde_profil_cache_t ON sonde_profil_cache (letzte_t)")


def _sonde_profil_kompakt(punkte, max_n=SONDE_PROFIL_MAX_PUNKTE):
    """Filtert gueltige Aufstiegspunkte und duennt bei > max_n gleichmaessig aus (erster/letzter bleiben erhalten)."""
    gut = []
    for p in (punkte or []):
        if not isinstance(p, dict):
            continue
        a, t = _num(p.get("alt")), _num(p.get("t"))
        if a is None or t is None or not (-500.0 <= a <= 45000.0):
            continue
        if t > 1e11:
            t = t / 1000.0
        tp = _hp_temp(p)
        wd = _hp_wind(p)
        if tp is None and wd is None:
            continue
        it = {"t": round(t, 1), "alt": round(a, 1)}
        if tp is not None:
            it["temp"] = round(tp, 2)
        hu = _num(p.get("hum"))
        if hu is not None and 0.0 <= hu <= 100.0:
            it["hum"] = round(hu, 1)
        pr = _num(p.get("pres"))
        if pr is not None and 1.0 <= pr <= 1100.0:
            it["pres"] = round(pr, 1)
        if wd is not None:
            it["vel_h"] = round(float(_num(p.get("vel_h"))), 2)
            it["heading"] = round(float(_num(p.get("heading"))), 1)
        gut.append(it)
    if max_n and len(gut) > max_n:
        if max_n <= 1:
            return gut[-1:]
        step = (len(gut) - 1) / float(max_n - 1)
        idx = sorted({int(round(i * step)) for i in range(max_n)})
        gut = [gut[i] for i in idx if 0 <= i < len(gut)]
    return gut


def sonde_profil_speichern(sd, db_path=None, now=None, force=False):
    """Persistiert Aufstiegspunkte einer Sonde gedrosselt (alle 30 s oder force) in sonde_profil_cache. Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        if not isinstance(sd, dict):
            return False
        sid = str(sd.get("serial") or sd.get("id") or "").strip()
        if not sid:
            return False
        path = db_path or _S.get("db")
        if not path:
            return False
        with _SONDE_LOCK:
            last_sv = float(_SONDE_PROFIL_META["last_save"].get(sid) or 0.0)
        if not force and last_sv > 0.0 and (now - last_sv) < SONDE_PROFIL_THROTTLE_S:
            return False
        komp = _sonde_profil_kompakt(sd.get("punkte"))
        if not komp:
            return False
        letzte_t = max(float(p["t"]) for p in komp)
        max_alt = max(float(p["alt"]) for p in komp)
        ng = _num(sd.get("nullgrad_m"))
        if ng is None:
            tpts = sorted((float(p["alt"]), float(p["temp"])) for p in komp if p.get("temp") is not None)
            ng = _hp_nullgrad(tpts)
        pjson = json.dumps(komp, separators=(",", ":"), ensure_ascii=False)
        con = _con(path)
        try:
            _sonde_profil_ensure(con)
            with con:
                con.execute(
                    "INSERT INTO sonde_profil_cache (serial, letzte_t, nullgrad_m, max_alt_m, punkte_json, updated_ts) "
                    "VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(serial) DO UPDATE SET letzte_t=excluded.letzte_t, nullgrad_m=excluded.nullgrad_m, "
                    "max_alt_m=excluded.max_alt_m, punkte_json=excluded.punkte_json, updated_ts=excluded.updated_ts",
                    (sid, letzte_t, ng, max_alt, pjson, now),
                )
                con.execute("DELETE FROM sonde_profil_cache WHERE letzte_t < ?", (now - SONDE_PROFIL_PRUNE_S,))
        finally:
            con.close()
        with _SONDE_LOCK:
            _SONDE_PROFIL_META["last_save"][sid] = now
        return True
    except Exception:
        try:
            _S["fehler"] += 1
        except Exception:
            pass
        return False


def sonde_profil_laden(db_path=None, now=None, force=False):
    """Laedt Sonden-Aufstiegspunkte (<= 3 h alt) aus sonde_profil_cache in _SONDEN_RAM und raeumt > 6 h auf. Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        path = db_path or _S.get("db") or db_pfad(_SONDE_UDP.get("base") or BASIS)
        if not path or not os.path.isfile(path):
            return 0
        con = _con(path)
        rows = []
        try:
            has_tbl = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sonde_profil_cache'"
            ).fetchone()
            if not has_tbl:
                with _SONDE_LOCK:
                    _SONDE_PROFIL_META["loaded_db"] = path
                return 0
            try:
                with con:
                    con.execute("DELETE FROM sonde_profil_cache WHERE letzte_t < ?", (now - SONDE_PROFIL_PRUNE_S,))
            except Exception:
                pass
            rows = con.execute(
                "SELECT serial, letzte_t, nullgrad_m, max_alt_m, punkte_json FROM sonde_profil_cache "
                "WHERE letzte_t >= ? ORDER BY letzte_t DESC LIMIT 10",
                (now - SONDE_PROFIL_TTL_S,),
            ).fetchall()
        finally:
            con.close()
        geladen = 0
        with _SONDE_LOCK:
            for r in rows or []:
                sid = str(r[0] or "").strip()
                lt = _num(r[1])
                if not sid or lt is None or (now - lt) > SONDE_PROFIL_TTL_S or (lt - now) > 600.0:
                    continue
                try:
                    pts = json.loads(r[4] or "[]")
                except Exception:
                    continue
                if not isinstance(pts, list):
                    continue
                pts = [p for p in pts if isinstance(p, dict)]
                if not pts:
                    continue
                ng = _num(r[2])
                ma = _num(r[3]) or max((_num(p.get("alt")) or 0.0) for p in pts)
                ex = _SONDEN_RAM.get(sid)
                if isinstance(ex, dict):
                    ex_pts = ex.get("punkte") or []
                    ex_lt = _num(ex.get("letzte_t") or ex.get("last_ts")) or 0.0
                    if ex_pts and not force and ex_lt >= lt:
                        continue
                    ex["punkte"] = pts
                    if ng is not None:
                        ex["nullgrad_m"] = ng
                    if ma and ma > float(ex.get("max_alt_m") or 0.0):
                        ex["max_alt_m"] = ma
                        ex["max_alt"] = ma
                    if lt > ex_lt:
                        ex["letzte_t"] = lt
                        ex["last_ts"] = lt
                else:
                    _SONDEN_RAM[sid] = {
                        "serial": sid, "id": sid, "typ": "", "freq_mhz": None,
                        "startort": "Unbekannt", "tag": "", "max_alt_m": ma, "max_alt": ma,
                        "status": "Cache (Neustart)", "last_lat": None, "last_lon": None,
                        "last_alt_m": ma, "last_vel_v": None, "dist_km": None, "bearing_deg": None,
                        "burst_ts": None, "land_lat": None, "land_lon": None, "land_dist_km": None,
                        "land_bearing": None, "land_eta_s": None, "sent_rings": set(), "end_sent": False,
                        "first_ts": lt, "last_ts": lt, "letzte_t": lt,
                        "punkte": pts, "nullgrad_m": ng,
                    }
                geladen += 1
            _SONDE_PROFIL_META["loaded_db"] = path
        return geladen
    except Exception:
        return 0


def mesh1_telemetry_laden(db_path=None, now=None, allow_http=None):
    """Liest Mesh-1-Umwelttelemetrie der letzten 6 h nur lesend aus mesh1_telemetry_log (Fallback 127.0.0.1:5001/telemetry). Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        path = db_path or os.environ.get("MESH1_TELEMETRY_DB") or _S.get("db") or db_pfad()
        if path and os.path.isfile(path):
            try:
                con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2.0)
                try:
                    cols = ("ts", "node_id", "node_name", "kind", "temp_c", "humidity_pct",
                            "pressure_hpa", "qnh_hpa", "iaq", "rssi", "snr", "hops")
                    rows = con.execute(
                        "SELECT ts, node_id, node_name, kind, temp_c, humidity_pct, pressure_hpa, "
                        "qnh_hpa, iaq, rssi, snr, hops FROM mesh1_telemetry_log "
                        "WHERE ts >= ? AND (temp_c IS NOT NULL OR humidity_pct IS NOT NULL "
                        "OR pressure_hpa IS NOT NULL OR qnh_hpa IS NOT NULL) ORDER BY ts ASC",
                        (now - MESH1_VERALTET_S,),
                    ).fetchall()
                    return [dict(zip(cols, r)) for r in (rows or [])]
                finally:
                    con.close()
            except Exception:
                pass
        do_http = allow_http
        if do_http is None:
            do_http = (
                os.environ.get("SONDE_UDP_NO_THREAD") != "1"
                and path is not None
                and os.path.abspath(str(path)) == os.path.abspath(db_pfad())
            )
        if do_http:
            try:
                with urllib.request.urlopen(MESH1_HTTP_URL, timeout=1.5) as resp:
                    j = json.loads(resp.read().decode("utf-8", "replace"))
                items = list(j.get("recent") or [])
                for k in ("forst_latest_env",):
                    if isinstance(j.get(k), dict):
                        items.append(j[k])
                return items
            except Exception:
                pass
    except Exception:
        pass
    return []


def _m1_fmt_werte(lst):
    """Formatiert Median-Temp / -Feuchte / -Druck kompakt fuer die Sensor-Ampel."""
    teile = []
    ts = [x["temp_c"] for x in lst if x.get("temp_c") is not None]
    rhs = [x["rh"] for x in lst if x.get("rh") is not None]
    ps = [x.get("qnh_hpa") if x.get("qnh_hpa") is not None else x.get("pressure_hpa") for x in lst]
    ps = [p for p in ps if p is not None]
    if ts:
        teile.append("%s °C" % _zahl(_median(ts), 1))
    if rhs:
        teile.append("%s %%" % _zahl(_median(rhs), 0))
    if ps:
        teile.append("%s hPa" % _zahl(_median(ps), 0))
    return " · ".join(teile) if teile else "Umweltdaten empfangen"


def mesh1_sensoren_extrakt(mesh_daten, now=None, forst_node_id=MESH1_FORST_NODE):
    """Normalisiert beliebige Mesh-1-Umwelt-Nodes (Temp/Feuchte/Druck) mit Plausibilitaet, Alterung (45 Min./6 h)
    und Duplikat-Schutz fuer Forst-QNH (!8f582892). Wirft nie."""
    now = time.time() if now is None else float(now)
    leer = {
        "nodes": [], "aktiv_n": 0, "veraltet_n": 0, "forst_n": 0, "unplausibel_n": 0,
        "ampel": "grau", "status": "Steckplatz aktiv", "zeit": "–",
        "wert": "Noch kein Umwelt-Node auf Mesh 1",
        "median_temp_c": None, "median_rh": None, "median_pressure_hpa": None,
    }
    try:
        if isinstance(mesh_daten, dict):
            rows = mesh_daten.get("rows") or mesh_daten.get("recent") or mesh_daten.get("nodes") or []
        elif isinstance(mesh_daten, list):
            rows = mesh_daten
        else:
            rows = []
        by_node = {}
        forst_id = str(forst_node_id or MESH1_FORST_NODE).strip().lower()
        for r in rows:
            if not isinstance(r, dict):
                continue
            nid = str(r.get("node_id") or r.get("id") or "").strip()
            if not nid:
                continue
            ts = _num(r.get("ts") if r.get("ts") is not None else r.get("t"))
            if ts is None or ts > now + 300.0 or (now - ts) > MESH1_VERALTET_S:
                continue
            raw_t = _num(r.get("temp_c") if r.get("temp_c") is not None else r.get("temperature"))
            raw_rh = _num(
                r.get("humidity_pct") if r.get("humidity_pct") is not None
                else (r.get("rh") if r.get("rh") is not None else r.get("relativeHumidity"))
            )
            raw_p = _num(r.get("pressure_hpa") if r.get("pressure_hpa") is not None else r.get("barometricPressure"))
            raw_qnh = _num(r.get("qnh_hpa"))
            raw_alt = _num(r.get("alt_m"))
            if raw_t is None and raw_rh is None and raw_p is None and raw_qnh is None:
                continue
            temp_c = round(raw_t, 1) if (raw_t is not None and -45.0 <= raw_t <= 55.0) else None
            rh = round(raw_rh, 1) if (raw_rh is not None and 0.0 <= raw_rh <= 100.0) else None
            pres = round(raw_p, 1) if (raw_p is not None and 850.0 <= raw_p <= 1090.0) else None
            qnh = round(raw_qnh, 1) if (raw_qnh is not None and 850.0 <= raw_qnh <= 1090.0) else None
            plausibel = any(v is not None for v in (temp_c, rh, pres, qnh))
            name = str(r.get("node_name") or r.get("name") or r.get("long_name") or r.get("short_name") or nid).strip()[:40]
            cand = {
                "node_id": nid, "name": name, "ts": ts,
                "alter_min": _alter_min(ts, now), "zeit": zeit_txt(ts)[-5:],
                "temp_c": temp_c, "rh": rh, "pressure_hpa": pres, "qnh_hpa": qnh,
                "alt_m": round(raw_alt, 1) if raw_alt is not None else None,
                "plausibel": plausibel, "ist_forst_qnh": (nid.lower() == forst_id),
            }
            prev = by_node.get(nid.lower())
            if prev is None or ts > prev["ts"] or (ts == prev["ts"] and plausibel and not prev["plausibel"]):
                by_node[nid.lower()] = cand
        nodes = []
        for nd in by_node.values():
            if not nd["plausibel"]:
                nd["status"] = "unplausibel"
                nd["hinweis"] = "unplausible Werte"
            elif nd["ist_forst_qnh"]:
                nd["status"] = "forst_qnh"
                nd["hinweis"] = "Forst-QNH (separat)"
            elif (now - nd["ts"]) <= MESH1_FRISCH_S:
                nd["status"] = "frisch"
                nd["hinweis"] = "aktiv"
            else:
                nd["status"] = "veraltet"
                nd["hinweis"] = "älter als 45 Min."
            nodes.append(nd)
        prio = {"frisch": 0, "veraltet": 1, "forst_qnh": 2, "unplausibel": 3}
        nodes.sort(key=lambda x: (prio.get(x["status"], 9), -(x["ts"] or 0.0)))
        frische = [x for x in nodes if x["status"] == "frisch"]
        veraltete = [x for x in nodes if x["status"] == "veraltet"]
        forst_l = [x for x in nodes if x["ist_forst_qnh"]]
        unpl_l = [x for x in nodes if not x["plausibel"]]
        if frische:
            amp, st = "gruen", "aktiv · bereit"
            zt = max(frische, key=lambda x: x["ts"])["zeit"]
            wt = "%d %s · %s" % (len(frische), "Node" if len(frische) == 1 else "Nodes", _m1_fmt_werte(frische))
        elif veraltete:
            amp, st = "gelb", "älter als 45 Min."
            zt = max(veraltete, key=lambda x: x["ts"])["zeit"]
            wt = "%d %s · %s" % (len(veraltete), "Node" if len(veraltete) == 1 else "Nodes", _m1_fmt_werte(veraltete))
        else:
            amp, st, zt = "grau", "Steckplatz aktiv", "–"
            wt = "Noch kein weiterer Umwelt-Node (Forst-QNH separat)" if forst_l else "Noch kein Umwelt-Node auf Mesh 1"
        t_vals = [x["temp_c"] for x in frische if x.get("temp_c") is not None]
        rh_vals = [x["rh"] for x in frische if x.get("rh") is not None]
        p_vals = [x.get("qnh_hpa") if x.get("qnh_hpa") is not None else x.get("pressure_hpa") for x in frische]
        p_vals = [p for p in p_vals if p is not None]
        return {
            "nodes": nodes, "aktiv_n": len(frische), "veraltet_n": len(veraltete),
            "forst_n": len(forst_l), "unplausibel_n": len(unpl_l),
            "ampel": amp, "status": st, "zeit": zt, "wert": wt,
            "median_temp_c": round(_median(t_vals), 1) if t_vals else None,
            "median_rh": round(_median(rh_vals), 1) if rh_vals else None,
            "median_pressure_hpa": round(_median(p_vals), 1) if p_vals else None,
        }
    except Exception:
        return leer
# ===== /wetterZentralS3 =====
'''


def patch_mos(txt: str) -> tuple[str, int]:
    if "# ===== wetterZentralS3:" in txt:
        return txt, 0
    out = txt

    # 1a. _SQL um sonde_profil_cache ergaenzen
    old_sql = '        "CREATE INDEX IF NOT EXISTS sonden_log_last ON sonden_log (last_ts)")'
    new_sql = (
        '        "CREATE INDEX IF NOT EXISTS sonden_log_last ON sonden_log (last_ts)",\n'
        '        "CREATE TABLE IF NOT EXISTS sonde_profil_cache (serial TEXT PRIMARY KEY, letzte_t REAL NOT NULL, '
        'nullgrad_m REAL, max_alt_m REAL, punkte_json TEXT NOT NULL, updated_ts REAL NOT NULL)",\n'
        '        "CREATE INDEX IF NOT EXISTS sonde_profil_cache_t ON sonde_profil_cache (letzte_t)")'
    )
    out = _replace_once(out, old_sql, new_sql, "wetter_mos._SQL")

    # 1b. _sonde_db_laden ruft nach dem Laden von sonden_log automatisch sonde_profil_laden auf
    old_load = (
        '                    "punkte": [], "nullgrad_m": None, "max_alt": float(r[5] or 0.0),\n'
        '                }\n'
        '                n += 1\n'
        '        return n'
    )
    new_load = (
        '                    "punkte": [], "nullgrad_m": None, "max_alt": float(r[5] or 0.0),\n'
        '                }\n'
        '                n += 1\n'
        '        try:\n'
        '            sonde_profil_laden(db_path, now=now, force=True)\n'
        '        except Exception:\n'
        '            pass\n'
        '        return n'
    )
    out = _replace_once(out, old_load, new_load, "wetter_mos._sonde_db_laden")

    # 1c. sonde_ingest_udp persistiert Aufstiegspunkte gedrosselt (alle 30 s) bzw. sofort bei Burst/Landung
    old_ing_start = '    pushes = []\n    with _SONDE_LOCK:'
    new_ing_start = '    pushes = []\n    profil_save = False\n    profil_force = False\n    with _SONDE_LOCK:'
    out = _replace_once(out, old_ing_start, new_ing_start, "wetter_mos.sonde_ingest_udp.start")

    old_ing_ascent = '            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])\n        elif pkt["vel_v"] < 0.0:\n            # Abstieg / Burst\n            if sd.get("burst_ts") is None:\n                sd["burst_ts"] = pkt["t"]'
    new_ing_ascent = (
        '            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])\n'
        '            profil_save = True\n'
        '        elif pkt["vel_v"] < 0.0:\n'
        '            # Abstieg / Burst\n'
        '            if sd.get("burst_ts") is None:\n'
        '                sd["burst_ts"] = pkt["t"]\n'
        '                profil_save = True\n'
        '                profil_force = True'
    )
    out = _replace_once(out, old_ing_ascent, new_ing_ascent, "wetter_mos.sonde_ingest_udp.ascent")

    old_ing_land = (
        '            if pkt["alt"] < SONDE_END_ALT_M and not sd.get("end_sent"):\n'
        '                sd["end_sent"] = True\n'
        '                sd["status"] = "Gelandet"'
    )
    new_ing_land = (
        '            if pkt["alt"] < SONDE_END_ALT_M and not sd.get("end_sent"):\n'
        '                sd["end_sent"] = True\n'
        '                sd["status"] = "Gelandet"\n'
        '                profil_save = True\n'
        '                profil_force = True'
    )
    out = _replace_once(out, old_ing_land, new_ing_land, "wetter_mos.sonde_ingest_udp.land")

    old_ing_save = '        snap = dict(sd)\n    _sonde_db_speichern(snap, db_path=db_path, now=now)\n    for txt in pushes:'
    new_ing_save = (
        '        snap = dict(sd)\n'
        '    _sonde_db_speichern(snap, db_path=db_path, now=now)\n'
        '    if profil_save:\n'
        '        sonde_profil_speichern(snap, db_path=db_path, now=now, force=profil_force)\n'
        '    for txt in pushes:'
    )
    out = _replace_once(out, old_ing_save, new_ing_save, "wetter_mos.sonde_ingest_udp.save")

    # 1d. berechnen() reichert k2["mesh1_nodes"] und Top-Level "mesh1_nodes" an
    old_ber = (
        '        _abd, _kp, _dl = _wzs1_anreichern(e, k2, k3)\n'
        '        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},\n'
        '                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4,\n'
        '                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "fehler": _S["fehler"]}'
    )
    new_ber = (
        '        _abd, _kp, _dl = _wzs1_anreichern(e, k2, k3)\n'
        '        _m1_raw = e.get("mesh1_telemetry") if "mesh1_telemetry" in e else mesh1_telemetry_laden(now=now)\n'
        '        _m1 = mesh1_sensoren_extrakt(_m1_raw, now)\n'
        '        k2["mesh1_nodes"] = _m1\n'
        '        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},\n'
        '                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4,\n'
        '                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "fehler": _S["fehler"]}'
    )
    out = _replace_once(out, old_ber, new_ber, "wetter_mos.berechnen")

    # 1e. sonde_hoehenprofil_schichten laedt bei leerem RAM automatisch aus sonde_profil_cache (Lazy-Load nach Neustart)
    old_hp = (
        '    try:\n'
        '        kand = {}\n'
        '        with _SONDE_LOCK:\n'
        '            for sid, sd in list(_SONDEN_RAM.items()):\n'
        '                if isinstance(sd, dict):\n'
        '                    kand[str(sid)] = list(sd.get("punkte") or [])'
    )
    new_hp = (
        '    try:\n'
        '        with _SONDE_LOCK:\n'
        '            _hat_pts = any(isinstance(sd, dict) and sd.get("punkte") for sd in _SONDEN_RAM.values())\n'
        '            _cur_db = _S.get("db") or db_pfad(_SONDE_UDP.get("base") or BASIS)\n'
        '            _need_load = (not _hat_pts) and (_SONDE_PROFIL_META.get("loaded_db") != _cur_db)\n'
        '        if _need_load:\n'
        '            sonde_profil_laden(_cur_db, now=now)\n'
        '        kand = {}\n'
        '        with _SONDE_LOCK:\n'
        '            for sid, sd in list(_SONDEN_RAM.items()):\n'
        '                if isinstance(sd, dict):\n'
        '                    kand[str(sid)] = list(sd.get("punkte") or [])'
    )
    out = _replace_once(out, old_hp, new_hp, "wetter_mos.sonde_hoehenprofil_schichten")

    # 1f. WZS3_MOS_BLOCK direkt nach # ===== /hoehenprofilSonde ===== einfuegen
    old_end = '# ===== /hoehenprofilSonde ====='
    new_end = '# ===== /hoehenprofilSonde =====\n' + WZS3_MOS_BLOCK
    out = _replace_once(out, old_end, new_end, "wetter_mos.wzs3_block")

    ast.parse(out)
    return out, 1


# ------------------------------------------------------------------ 2. wetter_page.py
def patch_wetter_page(txt: str) -> tuple[str, int]:
    if 'VERSION = "wetterpage-6"' in txt and "Mesh-1-Umwelt-Nodes" in txt:
        return txt, 0
    out = txt

    out = _replace_once(out, 'VERSION = "wetterpage-5"', 'VERSION = "wetterpage-6"', "wetter_page.VERSION")

    old_m1_ampel = (
        '        # 8. Mesh 1 (Node-Sensoren) – vorbereiteter Steckplatz fuer Stufe 3\n'
        '        out.append({"key": "mesh1_nodes", "name": "Mesh 1 (Node-Sensoren)", "ampel": "grau", "zeit": "–",\n'
        '                    "wert": "Temp. / Feuchte / Druck", "status": "Vorbereitet · Stufe 3"})'
    )
    new_m1_ampel = (
        '        # 8. Mesh 1 (Node-Sensoren) – einheitlicher Steckplatz (wetter-zentral-s3)\n'
        '        m1 = k2.get("mesh1_nodes") if isinstance(k2.get("mesh1_nodes"), dict) else (\n'
        '            d.get("mesh1_nodes") if isinstance(d.get("mesh1_nodes"), dict) else None\n'
        '        )\n'
        '        if isinstance(m1, dict) and m1.get("ampel") in ("gruen", "gelb", "grau"):\n'
        '            out.append({"key": "mesh1_nodes", "name": "Mesh 1 (Node-Sensoren)",\n'
        '                        "ampel": m1.get("ampel"), "zeit": _hm_str(m1.get("zeit")),\n'
        '                        "wert": _s(m1.get("wert") or "Noch kein Umwelt-Node auf Mesh 1", 90),\n'
        '                        "status": _s(m1.get("status") or "Steckplatz aktiv", 40)})\n'
        '        else:\n'
        '            out.append({"key": "mesh1_nodes", "name": "Mesh 1 (Node-Sensoren)", "ampel": "grau", "zeit": "–",\n'
        '                        "wert": "Noch kein Umwelt-Node auf Mesh 1", "status": "Steckplatz aktiv"})'
    )
    out = _replace_once(out, old_m1_ampel, new_m1_ampel, "wetter_page.sensor_ampel.mesh1")

    old_api = (
        '        if "abdeckung" not in d:\n'
        '            d["abdeckung"] = k2.get("abdeckung")\n'
        '        d["sensor_ampel"] = sensor_ampel(d, now)'
    )
    new_api = (
        '        if "abdeckung" not in d:\n'
        '            d["abdeckung"] = k2.get("abdeckung")\n'
        '        if "mesh1_nodes" not in d:\n'
        '            d["mesh1_nodes"] = k2.get("mesh1_nodes")\n'
        '        d["sensor_ampel"] = sensor_ampel(d, now)'
    )
    out = _replace_once(out, old_api, new_api, "wetter_page.api_antwort")

    old_k2_433 = (
        'h+=zi(\'k2\',\'433-MHz-Einzelsensoren (\'+se.length+\')\',t+\'<div class="small" style="margin-top:4px">Median aller frischen Außensensoren, Ausreißer werden automatisch ausgeblendet.</div>\');'
    )
    new_k2_433 = (
        'h+=zi(\'k2\',\'433-MHz-Einzelsensoren (\'+se.length+\')\',t+\'<div class="small" style="margin-top:4px">Median aller frischen Außensensoren, Ausreißer werden automatisch ausgeblendet.</div>\');\n'
        'var m1o=(k&&k.mesh1_nodes)||(D&&D.mesh1_nodes)||null,mn=(m1o&&m1o.nodes)||[],mt=\'\';\n'
        'if(mn.length){mt=\'<table><tr><th>Node</th><th>Temp.</th><th>Feuchte</th><th>Druck</th><th>Alter</th><th></th></tr>\';\n'
        'for(var u=0;u<mn.length;u++){var x1=mn[u],pr1=(x1.qnh_hpa!=null?x1.qnh_hpa:x1.pressure_hpa),\n'
        'st1=x1.status===\'frisch\'?\'<span class="gruen">aktiv</span>\':(x1.status===\'veraltet\'?\'<span class="gelb">\'+esc(x1.hinweis||\'veraltet\')+\'</span>\':\'<span class="grau">\'+esc(x1.hinweis||x1.status||\'–\')+\'</span>\');\n'
        'mt+=\'<tr><td>\'+esc(x1.name||x1.node_id)+(x1.node_id&&x1.name!==x1.node_id?\' <span class="grau">\'+esc(x1.node_id)+\'</span>\':\'\')+\'</td><td>\'+(x1.temp_c!=null?n(x1.temp_c,1)+\' °C\':\'–\')+\'</td><td>\'+(x1.rh!=null?n(x1.rh,0)+\' %\':\'–\')+\'</td><td>\'+(pr1!=null?n(pr1,0)+\' hPa\':\'–\')+\'</td><td>\'+(x1.alter_min!=null?x1.alter_min+\' Min.\':\'–\')+\'</td><td>\'+st1+\'</td></tr>\';}\n'
        'mt+=\'</table>\';}\n'
        'else{mt=\'<div class="small">Noch kein Umwelt-Node auf Mesh 1 empfangen (Steckplatz aktiv für Temperatur, Feuchte und Luftdruck).</div>\';}\n'
        'h+=zi(\'k2m\',\'Mesh-1-Umwelt-Nodes (\'+mn.length+\')\',mt);'
    )
    out = _replace_once(out, old_k2_433, new_k2_433, "wetter_page.k2.mesh1_details")

    old_st_m1 = (
        '    mesh1_row = next(x for x in ant["sensor_ampel"] if x["key"] == "mesh1_nodes")\n'
        '    assert mesh1_row["ampel"] == "grau" and "Stufe 3" in mesh1_row["status"], mesh1_row'
    )
    new_st_m1 = (
        '    mesh1_row = next(x for x in ant["sensor_ampel"] if x["key"] == "mesh1_nodes")\n'
        '    assert mesh1_row["ampel"] == "grau" and "Steckplatz aktiv" in mesh1_row["status"] and "Stufe 3" not in mesh1_row["status"], mesh1_row\n'
        '    ant_m1 = api_antwort({"ok": True, "kachel2": {"mesh1_nodes": {"ampel": "gruen", "zeit": "12:05", "wert": "1 Node · 3,4 °C · 78 % · 1016 hPa", "status": "aktiv · bereit", "nodes": [{"node_id": "!a1b2c3d4", "name": "Garten", "temp_c": 3.4, "rh": 78.0, "pressure_hpa": 1016.0, "alter_min": 3, "status": "frisch", "hinweis": "aktiv"}]}}}, [], now)\n'
        '    m1r = next(x for x in ant_m1["sensor_ampel"] if x["key"] == "mesh1_nodes")\n'
        '    assert m1r["ampel"] == "gruen" and "3,4 °C" in m1r["wert"], m1r'
    )
    out = _replace_once(out, old_st_m1, new_st_m1, "wetter_page.selftest.mesh1")

    old_st_html = '    assert "Datalink-Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html and "Vorher vs. Nachher" in html'
    new_st_html = '    assert "Datalink-Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html and "Vorher vs. Nachher" in html and "Mesh-1-Umwelt-Nodes" in html'
    out = _replace_once(out, old_st_html, new_st_html, "wetter_page.selftest.html")

    ast.parse(out)
    return out, 1


def rollback(bak_dir: str, targets: dict[str, str]) -> None:
    for name, dst in targets.items():
        src = os.path.join(bak_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dst)
            _chown_owner(dst)


def _detect_port(app_dir: str, explicit: int | None = None) -> int:
    if explicit is not None:
        return int(explicit)
    try:
        cfg = _read_text(os.path.join(app_dir, "config.py"))
        for pat in (r"(?m)^\s*DASHBOARD_PORT\s*=\s*(\d+)", r"(?m)^\s*PORT\s*=\s*(\d+)"):
            m = re.search(pat, cfg)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return 5000


def _http_get(url: str, timeout: int = 30) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/" + MARKER})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, hdrs, b""


def _wait_boot(base_url: str, max_s: int = 180) -> float:
    t0 = time.monotonic()
    last_err = ""
    while time.monotonic() - t0 < max_s:
        try:
            st, _, body = _http_get(base_url + "/", timeout=25)
            if st == 200:
                if b'id="sbLoading"' in (body or b""):
                    last_err = "sbLoading"
                else:
                    return round(time.monotonic() - t0, 1)
            else:
                last_err = "HTTP %d" % st
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
        time.sleep(2.0)
    raise RuntimeError("Dashboard-Boot nach %ds nicht bereit (%s)" % (max_s, last_err))


def _check_headers(hdrs: dict[str, str]) -> int:
    ok = 0
    for k, needle in REQUIRED_SECURITY_HEADERS:
        v = hdrs.get(k, "")
        if needle.lower() not in v.lower():
            raise RuntimeError("Security-Header fehlt/abweichend: %s=%r (erwartet %r)" % (k, v, needle))
        ok += 1
    return ok


def apply_live(app_dir: str, backup_root: str, port: int | None = None) -> int:
    files = ("wetter_mos.py", "wetter_page.py")
    targets = {f: os.path.join(app_dir, f) for f in files}
    for f, p in targets.items():
        if not os.path.isfile(p):
            raise RuntimeError("Zieldatei fehlt: " + p)

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak_dir = os.path.join(backup_root, "%s-%s" % (MARKER, ts))
    os.makedirs(bak_dir, exist_ok=True)
    for f, p in targets.items():
        shutil.copy2(p, os.path.join(bak_dir, f))
    _chown_owner(bak_dir)

    try:
        changes: dict[str, int] = {}
        raw = {f: _read_text(targets[f]) for f in files}
        patched: dict[str, str] = {}
        patched["wetter_mos.py"], changes["mos"] = patch_mos(raw["wetter_mos.py"])
        patched["wetter_page.py"], changes["page"] = patch_wetter_page(raw["wetter_page.py"])

        for f in files:
            if patched[f] != raw[f]:
                mode = os.stat(targets[f]).st_mode
                tmp_p = targets[f] + ".tmp." + str(os.getpid())
                _write_text(tmp_p, patched[f])
                os.chmod(tmp_p, mode)
                _chown_owner(tmp_p)
                os.replace(tmp_p, targets[f])

        # Modul-Selftests vor Neustart
        for mod in ("wetter_mos.py", "wetter_page.py"):
            cmd = [sys.executable, targets[mod]] + (["selftest"] if mod == "wetter_mos.py" else [])
            rc, out, err = _run(cmd, timeout=120)
            if rc != 0:
                raise RuntimeError("%s selftest fehlgeschlagen: %s %s" % (mod, out[-300:], err[-300:]))

        # Dienst neu starten (keine Neustart-Sperre!)
        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rc, _, err = _run(["systemctl", "restart", DASH_SERVICE], timeout=45)
        if rc != 0:
            raise RuntimeError("systemctl restart %s fehlgeschlagen: %s" % (DASH_SERVICE, err.strip()))

        port_eff = _detect_port(app_dir, port)
        base_url = "http://127.0.0.1:%d" % port_eff
        boot_s = _wait_boot(base_url, max_s=120)

        statuses: dict[str, int] = {}
        hdr_n = 0
        api_j: dict = {}
        for path in ("/", "/wetter", "/adsb", "/umwelt", "/api/wetter"):
            st, hdrs, body = _http_get(base_url + path, timeout=30)
            statuses[path] = st
            if st != 200:
                raise RuntimeError("HTTP %d auf %s" % (st, path))
            if path == "/wetter":
                hdr_n = _check_headers(hdrs)
                html_w = body.decode("utf-8", "replace")
                if "wetterpage-6" not in html_w or "Mesh-1-Umwelt-Nodes" not in html_w:
                    raise RuntimeError("/wetter HTML-Marker (wetterpage-6 / Mesh-1-Umwelt-Nodes) fehlen")
            if path == "/api/wetter":
                api_j = json.loads(body.decode("utf-8", "replace"))

        if api_j.get("page") != "wetterpage-6":
            raise RuntimeError("/api/wetter liefert page=%r statt wetterpage-6" % api_j.get("page"))
        k2 = api_j.get("kachel2") or {}
        if not isinstance(k2.get("mesh1_nodes"), dict):
            raise RuntimeError("/api/wetter: kachel2.mesh1_nodes fehlt")
        sa = api_j.get("sensor_ampel") or []
        m1_row = next((x for x in sa if isinstance(x, dict) and x.get("key") == "mesh1_nodes"), None)
        if not m1_row or "Stufe 3" in str(m1_row.get("status") or ""):
            raise RuntimeError("/api/wetter: sensor_ampel mesh1_nodes ungueltig: %r" % (m1_row,))

        rc_a, out_a, _ = _run(["systemctl", "is-active", ALFA_SERVICE], timeout=15)
        alfa = out_a.strip() or ("rc=%d" % rc_a)
        if alfa != "active":
            raise RuntimeError("%s nicht active: %s" % (ALFA_SERVICE, alfa))

        _, j_out, _ = _run(
            ["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"],
            timeout=20,
        )
        tb_n = j_out.count("Traceback (most recent call last):")
        if tb_n > 0:
            raise RuntimeError("%d Traceback(s) im Journal nach Neustart" % tb_n)

        print(
            "OK %s: port=%d, boot_s=%.1f, headers=%d/5, root=%d, wetter=%d, adsb=%d, umwelt=%d, api=%d, "
            "page=%s, mesh1=%s, alfa=%s, tracebacks=%d, changes=mos:%d/page:%d, backup=%s"
            % (
                MARKER, port_eff, boot_s, hdr_n, statuses["/"], statuses["/wetter"], statuses["/adsb"],
                statuses["/umwelt"], statuses["/api/wetter"], api_j.get("page"),
                m1_row.get("ampel"), alfa, tb_n, changes["mos"], changes["page"], bak_dir,
            )
        )
        return 0
    except Exception as exc:
        print("FEHLER %s: %s -> automatischer Rollback aus %s" % (MARKER, exc, bak_dir), file=sys.stderr)
        try:
            rollback(bak_dir, targets)
            _run(["systemctl", "restart", DASH_SERVICE], timeout=45)
        except Exception as rb_exc:
            print("Rollback-Warnung: %s" % rb_exc, file=sys.stderr)
        return 1


# ------------------------------------------------------------------ Selbsttest (--selftest)
def _find_base_dir() -> str:
    for cand in (
        "/workspace/wetter-zentral-s3/base_s2",
        DEFAULT_APP_DIR,
    ):
        if os.path.isfile(os.path.join(cand, "wetter_mos.py")) and os.path.isfile(os.path.join(cand, "wetter_page.py")):
            return cand
    raise RuntimeError("Keine Basis-Dateien fuer --selftest gefunden")


def selftest() -> int:
    src_dir = _find_base_dir()
    tmp = tempfile.mkdtemp(prefix="selftest-wzs3-")
    n_ok = 0
    try:
        app = os.path.join(tmp, "app")
        bak = os.path.join(tmp, "bak")
        os.makedirs(app)
        os.makedirs(bak)
        all_files = ("wetter_mos.py", "wetter_page.py", "adsb_erweitert.py", "adsb_sonder_offline.json", "dashboard.py", "fullcheck.sh")
        patch_files = ("wetter_mos.py", "wetter_page.py")
        for f in all_files:
            sp = os.path.join(src_dir, f)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(app, f))
        for f in patch_files:
            shutil.copy2(os.path.join(app, f), os.path.join(bak, f))
        orig_sha = {f: _sha256_file(os.path.join(app, f)) for f in patch_files}

        # 1. Patch anwenden + Idempotenz (2x = 0 Aenderungen)
        p_mos = os.path.join(app, "wetter_mos.py")
        p_wp = os.path.join(app, "wetter_page.py")
        out_m, ch_m = patch_mos(_read_text(p_mos))
        out_w, ch_w = patch_wetter_page(_read_text(p_wp))
        assert ch_m == 1 and ch_w == 1, (ch_m, ch_w)
        _write_text(p_mos, out_m)
        _write_text(p_wp, out_w)
        out_m2, ch_m2 = patch_mos(_read_text(p_mos))
        out_w2, ch_w2 = patch_wetter_page(_read_text(p_wp))
        assert ch_m2 == 0 and ch_w2 == 0 and out_m2 == out_m and out_w2 == out_w
        n_ok += 1
        print("01 Patch + Idempotenz (2x = 0 Aenderungen) ok")

        # 2. Syntax + bash -n fullcheck.sh + keine Neustart-Sperren + Referrer-Policy
        ast.parse(out_m)
        ast.parse(out_w)
        p_fc = os.path.join(app, "fullcheck.sh")
        if os.path.isfile(p_fc):
            rc_b, _, err_b = _run(["bash", "-n", p_fc], timeout=15)
            assert rc_b == 0, "bash -n fullcheck.sh: " + err_b
            fc_txt = _read_text(p_fc)
            assert 'DASH_SHA16="fa65e750c47c7776"' in fc_txt and '1760973' in fc_txt, "fullcheck pins"
        self_txt = _read_text(__file__)
        assert not re.search(r"restart\.lock|neustart_sperre", self_txt.split("def selftest()")[0], re.I)
        assert ("referrer-policy", "same-origin") in REQUIRED_SECURITY_HEADERS
        n_ok += 1
        print("02 Syntax, bash -n fullcheck.sh, Pins unveraendert, keine Neustart-Sperren, Referrer-Policy ok")

        # 3. Modul-Selftests (wetter_mos, wetter_page, adsb_erweitert)
        for mod, args in (("wetter_mos.py", ["selftest"]), ("wetter_page.py", []), ("adsb_erweitert.py", ["selftest"])):
            mp = os.path.join(app, mod)
            if not os.path.isfile(mp):
                continue
            env = dict(os.environ, SONDE_UDP_NO_THREAD="1")
            p = subprocess.run([sys.executable, "-W", "error", mp] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, timeout=45)
            assert p.returncode == 0, "%s selftest failed: %s %s" % (mod, p.stdout[-400:], p.stderr[-400:])
        n_ok += 1
        print("03 Modul-Selftests (wetter_mos, wetter_page, adsb_erweitert mit -W error) ok")

        # Module frisch aus temp-app laden
        sys.path.insert(0, app)
        for mname in ("wetter_mos", "wetter_page", "adsb_erweitert"):
            sys.modules.pop(mname, None)
        import wetter_mos as wm
        import wetter_page as wp
        import adsb_erweitert as ae

        # 4. Sonden-Persistenz: Speichern (inkl. 30-s-Drosselung & Burst-Force), RAM leeren, Lazy-Load + adsb_erweitert Abdeckung
        db_s = os.path.join(tmp, "sonde_test.db")
        T0 = 1766480000.0
        wm.init_db(db_s)
        wm.laden(db_s, T0)
        wm._SONDEN_RAM.clear()
        wm._SONDE_PROFIL_META["last_save"].clear()
        wm._SONDE_PROFIL_META["loaded_db"] = None

        # Aufstiegspunkte ueber alle 3 Schichten (Tief 1-3 km, Mittel 3-7 km, Jet 7-12 km) mit Nullgradgrenze bei ~1500 m
        pkt1 = json.dumps({"type": "PAYLOAD_SUMMARY", "callsign": "S3PERSIST1", "model": "RS41",
                           "latitude": 49.55, "longitude": 11.15, "altitude": 1200.0, "vel_v": 5.2,
                           "vel_h": 12.0, "heading": 90.0, "temp": 2.0, "humidity": 75.0, "pressure": 880.0})
        pkt2 = json.dumps({"type": "PAYLOAD_SUMMARY", "callsign": "S3PERSIST1", "model": "RS41",
                           "latitude": 49.55, "longitude": 11.16, "altitude": 1800.0, "vel_v": 5.1,
                           "vel_h": 14.0, "heading": 95.0, "temp": -2.0, "humidity": 70.0, "pressure": 815.0})
        pkt3 = json.dumps({"type": "PAYLOAD_SUMMARY", "callsign": "S3PERSIST1", "model": "RS41",
                           "latitude": 49.56, "longitude": 11.18, "altitude": 4500.0, "vel_v": 5.3,
                           "vel_h": 22.0, "heading": 85.0, "temp": -15.0, "humidity": 50.0, "pressure": 575.0})
        pkt4 = json.dumps({"type": "PAYLOAD_SUMMARY", "callsign": "S3PERSIST1", "model": "RS41",
                           "latitude": 49.57, "longitude": 11.20, "altitude": 9200.0, "vel_v": 5.4,
                           "vel_h": 35.0, "heading": 80.0, "temp": -44.0, "humidity": 30.0, "pressure": 295.0})
        pkt_burst = json.dumps({"type": "PAYLOAD_SUMMARY", "callsign": "S3PERSIST1", "model": "RS41",
                                "latitude": 49.58, "longitude": 11.22, "altitude": 9100.0, "vel_v": -18.0,
                                "vel_h": 30.0, "heading": 80.0, "temp": -43.5})

        wm.sonde_ingest_udp(pkt1, now=T0, db_path=db_s)
        # 5 s spaeter -> gedrosselt (kein neuer DB-Write, nur 1 Punkt in DB)
        wm.sonde_ingest_udp(pkt2, now=T0 + 5.0, db_path=db_s)
        con = sqlite3.connect(db_s)
        cnt_throttled = len(json.loads(con.execute("SELECT punkte_json FROM sonde_profil_cache WHERE serial='S3PERSIST1'").fetchone()[0]))
        con.close()
        assert cnt_throttled == 1, "30-s-Drosselung fehlgeschlagen: %d" % cnt_throttled

        # 35 s spaeter -> speichert (jetzt 3 Punkte), danach +5 s + Burst -> force=True speichert alle 4 Punkte!
        wm.sonde_ingest_udp(pkt3, now=T0 + 35.0, db_path=db_s)
        wm.sonde_ingest_udp(pkt4, now=T0 + 40.0, db_path=db_s)
        wm.sonde_ingest_udp(pkt_burst, now=T0 + 42.0, db_path=db_s)
        con = sqlite3.connect(db_s)
        cnt_burst = len(json.loads(con.execute("SELECT punkte_json FROM sonde_profil_cache WHERE serial='S3PERSIST1'").fetchone()[0]))
        con.close()
        assert cnt_burst == 4, "Burst-Force-Save fehlgeschlagen: %d" % cnt_burst

        # Simulierter Dashboard-Neustart: RAM komplett leeren!
        wm._SONDEN_RAM.clear()
        wm._S["sonden"].clear()
        wm._SONDE_PROFIL_META["loaded_db"] = None
        ae._HP_CACHE["t"] = None
        ae._HP_CACHE["v"] = None

        hp = wm.sonde_hoehenprofil_schichten(now=T0 + 1800.0)
        assert hp is not None and hp["sid"] == "S3PERSIST1" and hp["n_punkte"] == 4, hp
        assert hp["nullgrad_m"] is not None and 1450.0 <= hp["nullgrad_m"] <= 1550.0, hp
        assert hp["schichten"]["tief"]["oat"] is not None and hp["schichten"]["mittel"]["oat"] is not None and hp["schichten"]["jet"]["oat"] is not None, hp

        # adsb_erweitert sieht die geladene Sonde und meldet Profil-Abdeckung 100 % (+100 % gegen 0 EHS)
        st_ae = ae.status(now=T0 + 1800.0)
        abd = st_ae.get("abdeckung") or {}
        assert abd.get("sonde_aktiv") is True and abd.get("mit_sonde") == 7 and "100 %" in str(abd.get("text") or ""), abd
        n_ok += 1
        print("04 Sonden-Persistenz (30-s-Drosselung, Burst-Flush, RAM-Clear -> Lazy-Load + adsb Abdeckung 100 %) ok")

        # 5. Ausduennung (> 600 Punkte -> 600), TTL (> 3 h ignoriert, > 6 h aufgeraeumt), defektes JSON wirft nicht
        viele = [{"t": T0 + i, "alt": 500.0 + i * 10.0, "temp": 10.0 - i * 0.05} for i in range(900)]
        assert wm.sonde_profil_speichern({"serial": "S3BIG", "punkte": viele}, db_path=db_s, now=T0 + 1000.0, force=True)
        con = sqlite3.connect(db_s)
        pts_big = json.loads(con.execute("SELECT punkte_json FROM sonde_profil_cache WHERE serial='S3BIG'").fetchone()[0])
        assert len(pts_big) == 600 and pts_big[0]["alt"] == 500.0 and pts_big[-1]["alt"] == 500.0 + 899 * 10.0
        # Alte Sonde (> 6 h) + defektes JSON einbauen
        with con:
            con.execute("INSERT OR REPLACE INTO sonde_profil_cache VALUES ('S3OLD', ?, 1200.0, 5000.0, '[{\"t\":1,\"alt\":1500,\"temp\":1.0}]', ?)",
                        (T0 - 7 * 3600, T0 - 7 * 3600))
            con.execute("INSERT OR REPLACE INTO sonde_profil_cache VALUES ('S3STALE', ?, 1200.0, 5000.0, '[{\"t\":1,\"alt\":1500,\"temp\":1.0}]', ?)",
                        (T0 - 4 * 3600, T0 - 4 * 3600))
            con.execute("INSERT OR REPLACE INTO sonde_profil_cache VALUES ('S3CORRUPT', ?, 1200.0, 5000.0, '{kaputtes json', ?)",
                        (T0, T0))
        con.close()
        wm._SONDEN_RAM.clear()
        wm._SONDE_PROFIL_META["loaded_db"] = None
        n_ld = wm.sonde_profil_laden(db_s, now=T0 + 1000.0, force=True)
        assert n_ld == 2 and "S3OLD" not in wm._SONDEN_RAM and "S3STALE" not in wm._SONDEN_RAM and "S3CORRUPT" not in wm._SONDEN_RAM, (n_ld, list(wm._SONDEN_RAM.keys()))
        con = sqlite3.connect(db_s)
        old_left = con.execute("SELECT COUNT(*) FROM sonde_profil_cache WHERE serial='S3OLD'").fetchone()[0]
        con.close()
        assert old_left == 0, "S3OLD (> 6 h) nicht aufgeraeumt"
        n_ok += 1
        print("05 Sonden-Ausduennung (900 -> 600), TTL (> 3 h ignoriert, > 6 h geloescht) + kaputtes JSON ok")

        # 6. Mesh-1-Steckplatz: 0 Nodes, frisch, veraltet, unplausibel, Forst-Duplikat + SQLite-Roundtrip
        m_leer = wm.mesh1_sensoren_extrakt([], now=T0)
        assert m_leer["ampel"] == "grau" and m_leer["status"] == "Steckplatz aktiv" and "Stufe 3" not in m_leer["status"] and m_leer["aktiv_n"] == 0, m_leer

        m_frisch = wm.mesh1_sensoren_extrakt([
            {"node_id": "!11223344", "node_name": "Garten-RAK", "ts": T0 - 300, "temp_c": 3.4, "humidity_pct": 78.0, "pressure_hpa": 1016.0},
            {"node_id": "!8f582892", "node_name": "FMG Forst", "ts": T0 - 120, "temp_c": 18.5, "humidity_pct": 45.0, "pressure_hpa": 968.0, "qnh_hpa": 1017.2},
            {"node_id": "!deadbeef", "node_name": "Defekt", "ts": T0 - 60, "temp_c": 140.0, "humidity_pct": 250.0, "pressure_hpa": 120.0},
        ], now=T0)
        assert m_frisch["ampel"] == "gruen" and m_frisch["aktiv_n"] == 1 and m_frisch["forst_n"] == 1 and m_frisch["unplausibel_n"] == 1, m_frisch
        assert "1 Node" in m_frisch["wert"] and "3,4 °C" in m_frisch["wert"] and "78 %" in m_frisch["wert"] and "1016 hPa" in m_frisch["wert"], m_frisch

        m_alt = wm.mesh1_sensoren_extrakt([
            {"node_id": "!11223344", "node_name": "Garten-RAK", "ts": T0 - 7200, "temp_c": 2.1, "humidity_pct": 82.0},
        ], now=T0)
        assert m_alt["ampel"] == "gelb" and m_alt["veraltet_n"] == 1 and "45 Min." in m_alt["status"], m_alt

        # Nur Forst-Node vorhanden -> Ampel bleibt grau (keine Doppelzaehlung!)
        m_nur_forst = wm.mesh1_sensoren_extrakt([
            {"node_id": "!8f582892", "node_name": "FMG Forst", "ts": T0 - 120, "temp_c": 18.5, "pressure_hpa": 968.0, "qnh_hpa": 1017.2},
        ], now=T0)
        assert m_nur_forst["ampel"] == "grau" and m_nur_forst["forst_n"] == 1 and "Forst-QNH separat" in m_nur_forst["wert"], m_nur_forst

        # SQLite-Roundtrip ueber mesh1_telemetry_log + wetter_mos.berechnen() + wetter_page.api_antwort()
        con = sqlite3.connect(db_s)
        with con:
            con.execute(
                "CREATE TABLE mesh1_telemetry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, node_id TEXT, node_name TEXT, kind TEXT, "
                "temp_c REAL, humidity_pct REAL, pressure_hpa REAL, qnh_hpa REAL, gas_res REAL, iaq REAL, batt_pct REAL, voltage_v REAL, "
                "ch_util REAL, air_tx REAL, rssi REAL, snr REAL, hops INTEGER, raw_json TEXT)"
            )
            con.execute(
                "INSERT INTO mesh1_telemetry_log (ts, node_id, node_name, kind, temp_c, humidity_pct, pressure_hpa) VALUES (?,?,?,?,?,?,?)",
                (T0 - 180, "!aabbccdd", "TBeam-Nord", "env", 4.2, 81.0, 1014.5),
            )
        con.close()
        ber = wm.berechnen({}, now=T0)
        assert ber["ok"] and ber["kachel2"]["mesh1_nodes"]["ampel"] == "gruen" and ber["kachel2"]["mesh1_nodes"]["aktiv_n"] == 1, ber.get("mesh1_nodes")
        ant = wp.api_antwort(ber, [], now=T0)
        m1_amp = next(x for x in ant["sensor_ampel"] if x["key"] == "mesh1_nodes")
        assert m1_amp["ampel"] == "gruen" and "4,2 °C" in m1_amp["wert"] and ant["page"] == "wetterpage-6", m1_amp
        n_ok += 1
        print("06 Mesh-1-Steckplatz (0 Nodes, frisch, veraltet, unplausibel, Forst-Duplikat, SQLite-Roundtrip) ok")

        # 7. Node-DOM-Render-Check von wetter_page.js_quelltext() (leer + aktiv, alle <details> zu)
        js_src = wp.js_quelltext()
        js_inner = re.sub(r'^\s*<script[^>]*>|<\/script>\s*$', '', js_src.strip())
        node_script = os.path.join(tmp, "dom_test.js")
        ant_leer = wp.api_antwort({"ok": True, "kachel1": {"ok": True}, "kachel2": {"mesh1_nodes": m_leer}, "kachel3": {}, "kachel4": {}}, [], now=T0)
        ant_akt = wp.api_antwort({"ok": True, "kachel1": {"ok": True}, "kachel2": {"mesh1_nodes": m_frisch}, "kachel3": {}, "kachel4": {}}, [], now=T0)
        payloads = {"leer": ant_leer, "aktiv": ant_akt}
        dom_js = (
            "const vm = require('vm');\n"
            "const payloads = " + json.dumps(payloads) + ";\n"
            "const code = " + json.dumps(js_inner) + ";\n"
            "function runOne(data) {\n"
            "  const els = { wk1:{innerHTML:''}, wk2:{innerHTML:''}, wk3:{innerHTML:''}, wk4:{innerHTML:''}, wpStand:{textContent:''}, wpOrt:{textContent:''}, wpOrtQ:{textContent:''}, wpInit:{textContent: JSON.stringify(data)} };\n"
            "  const ctx = {\n"
            "    window: {}, localStorage: { getItem: ()=>null, setItem: ()=>{} },\n"
            "    document: { getElementById: id => els[id] || null, querySelectorAll: () => [] },\n"
            "    setInterval: ()=>{}, setTimeout: ()=>{}, fetch: ()=>Promise.resolve({json:()=>Promise.resolve({})}),\n"
            "    confirm: ()=>false, console\n"
            "  };\n"
            "  vm.runInNewContext(code, ctx);\n"
            "  return els.wk2.innerHTML;\n"
            "}\n"
            "const hLeer = runOne(payloads.leer);\n"
            "if (!hLeer.includes('Steckplatz aktiv') || hLeer.includes('Stufe 3') || !hLeer.includes('Mesh-1-Umwelt-Nodes (0)')) throw new Error('leer fail: ' + hLeer);\n"
            "if (/<details[^>]*\\bopen\\b/i.test(hLeer)) throw new Error('leer details open: ' + hLeer);\n"
            "const hAkt = runOne(payloads.aktiv);\n"
            "if (!hAkt.includes('Garten-RAK') || !hAkt.includes('3,4 °C') || !hAkt.includes('Forst-QNH (separat)') || !hAkt.includes('Mesh-1-Umwelt-Nodes (3)')) throw new Error('aktiv fail: ' + hAkt);\n"
            "if (/<details[^>]*\\bopen\\b/i.test(hAkt)) throw new Error('aktiv details open: ' + hAkt);\n"
            "console.log('NODE_DOM_OK');\n"
        )
        _write_text(node_script, dom_js)
        rc_n, out_n, err_n = _run(["node", node_script], timeout=20)
        assert rc_n == 0 and "NODE_DOM_OK" in out_n, "Node DOM check failed: %s %s" % (out_n, err_n)
        n_ok += 1
        print("07 Node-DOM-Render (leer + aktiv + Forst-Hinweis + alle <details> zugeklappt) ok")

        # 8. Rollback pruefen
        rollback(bak, {f: os.path.join(app, f) for f in patch_files})
        assert {f: _sha256_file(os.path.join(app, f)) for f in patch_files} == orig_sha
        n_ok += 1
        print("08 Rollback (alle geaenderten Dateien bitgenau wiederhergestellt) ok")

        print("SELFTEST OK (%s): %d/8 Pruefungen bestanden" % (MARKER, n_ok))
        return 0
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print("SELFTEST FEHLER (%s) nach %d Pruefungen: %s" % (MARKER, n_ok, exc), file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Prepper-Pi Patch " + MARKER)
    ap.add_argument("--selftest", action="store_true", help="Selbsttest in Temp-Verzeichnis ausfuehren")
    ap.add_argument("--app", default=DEFAULT_APP_DIR, help="Pfad zu prepper-dashboard")
    ap.add_argument("--port", type=int, default=None, help="Optionaler Dashboard-Port (Standard aus config.py / 5000)")
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT, help="Backup-Basisverzeichnis")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    return apply_live(args.app, args.backup_root, port=args.port)


if __name__ == "__main__":
    sys.exit(main())
