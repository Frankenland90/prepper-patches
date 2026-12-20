#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funk-sonden-pakete.py

Erweitert die Kachel "Wettersonden · T-Beam (400-406 MHz)" auf /funk fuer Frank (20.12.2026):
  - wetter_mos.py:
    * sonden_log um Spalten pkt_count, temp_pkt_count, wetter_genutzt erweitert (Migration via ALTER TABLE)
    * Ab Installation werden pro neuer Sonde empfangene Pakete, Pakete mit Temperatur und
      die tatsaechliche Nutzung in der Wetterprognose (MOS, prognose() auf /wetter) erfasst
    * Aeltere Sonden aus der Zeit vor Installation bleiben ehrlich "unbekannt" (keine erfundenen Zahlen)
    * _sonde_db_laden stellt Zaehler und wetter_genutzt ueber Neustarts hinweg wieder her
    * sonde_funk_sicht liefert zusaetzlich pkt_count, temp_pkt_count, pkt_txt, temp_pkt_txt,
      wetter_genutzt, wetter_txt, startort_txt und kompaktes zeit_txt (Datum bei gleichem Tag nur 1x)
  - tbeam_status.py:
    * Uebersichtliche, iPhone-sichere Darstellung ohne Kachel-in-Kachel und ohne Ueberlauf:
      Titel-Frequenzband bleibt zusammen, klare Trennlinien, fixe 3-Spalten-Kennzahlen je Sonde
      (Pakete / Mit Temp. / Wetterprognose), verstaendliche Beschriftung ("Startort unbekannt")
    * MARKER = "funk-tbeam-1" bleibt unveraendert fuer fullcheck.sh

Unveraendert: SONDE_RINGS_KM = (40, 30, 20, 10, 5), Drohnen-Karte/BKG/CSP/Quellenangabe,
Kosmetik, 5/5 Sicherheits-Header, dashboard.py.

Aufruf:
  sudo python3 /home/fmg/apply-funk-sonden-pakete.py
  python3 apply-funk-sonden-pakete.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import importlib.util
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
import time
import urllib.error
import urllib.request
from typing import Any

MARKER = "funk-sonden-pakete-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("content-security-policy", "default-src 'self'"),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "SAMEORIGIN"),
    ("referrer-policy", "same-origin"),
    ("permissions-policy", "camera=()"),
)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _get_target_uid_gid(user: str) -> tuple[int | None, int | None]:
    try:
        pw = pwd.getpwnam(user)
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _chown_if_root(path: str, uid: int | None, gid: int | None) -> None:
    try:
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(path, uid, gid)
    except Exception:
        pass


def _atomic_write_text(path: str, content: str, owner: str | None = OWNER_USER) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    mode = None
    try:
        mode = os.stat(path).st_mode & 0o7777
    except OSError:
        mode = None
    fd, tmp_path = tempfile.mkstemp(prefix=".patch_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        if owner:
            uid, gid = _get_target_uid_gid(owner)
            _chown_if_root(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    seen: set[str] = set()
    for path in candidates:
        ap = os.path.abspath(path)
        if ap in seen:
            continue
        seen.add(ap)
        if os.path.isfile(ap):
            return ap
    return None


def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            text = _read_text(cfg)
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)\b", text)
            if m:
                port = int(m.group(1))
                if 1 <= port <= 65535 and port not in (8000, 8080):
                    return port
    except Exception:
        pass
    return 5000


def _http_req(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 25.0,
) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp.read(), hdrs
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), body, hdrs
    except Exception:
        return 0, b"", {}


def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        src = os.path.join(backup_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dest)
            _chown_if_root(dest, uid, gid)


# =============================================================================
# 1. wetter_mos.py
# =============================================================================
SONDE_FUNK_FN_NEW = r'''_SONDE_WETTER_MARKED = set()


def _sonde_ensure_cols(con):
    """Spalten hat_temp, last_pkts, pkt_count, temp_pkt_count, wetter_genutzt nachziehen. Wirft nie nach aussen."""
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(sonden_log)").fetchall()}
        for col_name, col_type in (
            ("hat_temp", "INTEGER"),
            ("last_pkts", "TEXT"),
            ("pkt_count", "INTEGER"),
            ("temp_pkt_count", "INTEGER"),
            ("wetter_genutzt", "INTEGER"),
        ):
            if col_name not in cols:
                con.execute("ALTER TABLE sonden_log ADD COLUMN %s %s" % (col_name, col_type))
    except Exception:
        pass


def _sonde_mark_wetter_genutzt(sids, db_path=None):
    """Markiert Sonden als tatsaechlich in der Wetterprognose (MOS) verwendet. Wirft nie."""
    try:
        clean = [str(s).strip() for s in (sids or []) if str(s or "").strip()]
        if not clean:
            return
        try:
            with _SONDE_LOCK:
                for sid in clean:
                    sd = _SONDEN_RAM.get(sid)
                    if sd is not None:
                        sd["wetter_genutzt"] = 1
        except Exception:
            pass
        path = db_path or _S.get("db")
        if not path or not os.path.isfile(path):
            return
        todo = [sid for sid in clean if (path, sid) not in _SONDE_WETTER_MARKED]
        if not todo:
            return
        con = _con(path)
        try:
            _sonde_ensure_cols(con)
            with con:
                for sid in todo:
                    con.execute(
                        "UPDATE sonden_log SET wetter_genutzt=1 WHERE serial=? AND COALESCE(wetter_genutzt, 0) != 1",
                        (sid,),
                    )
        finally:
            con.close()
        if len(_SONDE_WETTER_MARKED) > 250:
            _SONDE_WETTER_MARKED.clear()
        for sid in todo:
            _SONDE_WETTER_MARKED.add((path, sid))
    except Exception:
        pass


def _fmt_sonde_zeit(ts, mit_datum=False):
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), tz=_TZ_BERLIN)
    except Exception:
        try:
            dt = datetime.datetime.fromtimestamp(float(ts))
        except Exception:
            return "–"
    if mit_datum:
        return dt.strftime("%d.%m.%Y %H:%M:%S")
    return dt.strftime("%H:%M:%S")


def _fmt_sonde_zeitraum(von_ts, bis_ts):
    """Kompakter Zeitraum in Europe/Berlin: Datum bei gleichem Tag nur einmal. Wirft nie."""
    try:
        if von_ts is None and bis_ts is None:
            return "–"
        if von_ts is not None and bis_ts is not None:
            try:
                dt1 = datetime.datetime.fromtimestamp(float(von_ts), tz=_TZ_BERLIN)
                dt2 = datetime.datetime.fromtimestamp(float(bis_ts), tz=_TZ_BERLIN)
            except Exception:
                dt1 = datetime.datetime.fromtimestamp(float(von_ts))
                dt2 = datetime.datetime.fromtimestamp(float(bis_ts))
            if dt1.date() == dt2.date():
                return "%s, %s–%s" % (dt1.strftime("%d.%m.%Y"), dt1.strftime("%H:%M:%S"), dt2.strftime("%H:%M:%S"))
            return "%s–%s" % (dt1.strftime("%d.%m.%Y %H:%M:%S"), dt2.strftime("%d.%m.%Y %H:%M:%S"))
        v = _fmt_sonde_zeit(von_ts, True) if von_ts is not None else "–"
        b = _fmt_sonde_zeit(bis_ts, True) if bis_ts is not None else "–"
        return "%s–%s" % (v, b)
    except Exception:
        return "–"


def sonde_funk_sicht(db_path=None, now=None):
    """Drei letzte Pakete der aktiven Sonde plus letzte 10 Sonden inkl. Pakete & Wetterprognose. Wirft nie."""
    now = time.time() if now is None else float(now)
    aktiv = None
    pkts = []
    try:
        with _SONDE_LOCK:
            cands = [sd for sd in _SONDEN_RAM.values() if sd.get("last_ts") and (now - float(sd.get("last_ts") or 0)) <= SONDE_TIMEOUT_S]
            if cands:
                sd = sorted(cands, key=lambda x: float(x.get("last_ts") or 0), reverse=True)[0]
                aktiv = {
                    "serial": sd.get("serial") or "",
                    "typ": sd.get("typ") or "",
                    "last_ts": sd.get("last_ts"),
                    "pkt_count": sd.get("pkt_count"),
                    "temp_pkt_count": sd.get("temp_pkt_count"),
                }
                pkts = list(sd.get("rx_pkts") or [])[-3:]
    except Exception:
        aktiv = None
        pkts = []
    if aktiv is None:
        try:
            path = db_path or _S.get("db")
            if path and os.path.isfile(path):
                con = _con(path)
                try:
                    _sonde_ensure_cols(con)
                    row = con.execute(
                        "SELECT serial, typ, last_ts, last_pkts, pkt_count, temp_pkt_count "
                        "FROM sonden_log ORDER BY last_ts DESC LIMIT 1"
                    ).fetchone()
                finally:
                    con.close()
                if row and row[2] is not None and (now - float(row[2])) <= SONDE_TIMEOUT_S:
                    aktiv = {
                        "serial": row[0] or "",
                        "typ": row[1] or "",
                        "last_ts": row[2],
                        "pkt_count": int(row[4]) if row[4] is not None else None,
                        "temp_pkt_count": int(row[5]) if row[5] is not None else None,
                    }
                    try:
                        pkts = json.loads(row[3] or "[]")
                    except Exception:
                        pkts = []
        except Exception:
            pass
    lines = []
    for p in reversed(pkts[-3:]):
        def _v(val, fmt):
            if val is None or val == "":
                return "–"
            try:
                return fmt % val
            except Exception:
                return "–"
        vel = p.get("vel_v")
        if not p.get("vel_known", vel is not None):
            vel_s = "–"
        else:
            try:
                vel_s = ("%+.1f m/s" % float(vel)).replace(".", ",")
            except Exception:
                vel_s = "–"
        lines.append({
            "zeit": _fmt_sonde_zeit(p.get("t")),
            "serial": p.get("serial") or (aktiv or {}).get("serial") or "–",
            "typ": p.get("typ") or (aktiv or {}).get("typ") or "–",
            "alt": _v(p.get("alt"), "%.0f m"),
            "vel": vel_s,
            "temp": _v(p.get("temp"), "%.1f °C").replace(".", ",") if p.get("temp") is not None else "–",
            "hum": _v(p.get("hum"), "%.0f %%") if p.get("hum") is not None else "–",
            "pres": _v(p.get("pres"), "%.1f hPa").replace(".", ",") if p.get("pres") is not None else "–",
        })
    liste = []
    try:
        path = db_path or _S.get("db")
        rows = []
        if path and os.path.isfile(path):
            con = _con(path)
            try:
                _sonde_ensure_cols(con)
                rows = con.execute(
                    "SELECT serial, typ, startort, first_ts, last_ts, max_alt_m, hat_temp, "
                    "pkt_count, temp_pkt_count, wetter_genutzt "
                    "FROM sonden_log ORDER BY last_ts DESC LIMIT 10"
                ).fetchall()
            finally:
                con.close()
        for r in rows:
            ht = int(r[6]) if r[6] is not None else None
            if ht is None:
                temp_txt = "Temperatur unbekannt"
            elif ht == 1:
                temp_txt = "Temperatur ja"
            else:
                temp_txt = "Temperatur nein"
            pkt_c = int(r[7]) if r[7] is not None else None
            temp_c = int(r[8]) if r[8] is not None else None
            wg = (int(r[9]) == 1) if r[9] is not None else None
            pkt_txt = str(pkt_c) if pkt_c is not None else "unbekannt"
            if temp_c is not None:
                temp_pkt_txt = str(temp_c)
            elif ht == 1:
                temp_pkt_txt = "ja (Anz. unbek.)"
            elif ht == 0:
                temp_pkt_txt = "0"
            else:
                temp_pkt_txt = "unbekannt"
            wetter_txt = "ja" if wg is True else ("nein" if wg is False else "unbekannt")
            startort_raw = str(r[2] or "").strip()
            startort = startort_raw or "Unbekannt"
            startort_txt = "Startort unbekannt" if (not startort_raw or startort_raw.lower() == "unbekannt") else startort_raw
            liste.append({
                "serial": r[0] or "",
                "typ": r[1] or "",
                "startort": startort,
                "startort_txt": startort_txt,
                "von": _fmt_sonde_zeit(r[3], True) if r[3] else "–",
                "bis": _fmt_sonde_zeit(r[4], True) if r[4] else "–",
                "zeit_txt": _fmt_sonde_zeitraum(r[3], r[4]),
                "von_ts": r[3],
                "bis_ts": r[4],
                "max_alt_m": int(round(r[5])) if r[5] is not None else None,
                "hat_temp": ht,
                "temp_txt": temp_txt,
                "pkt_count": pkt_c,
                "temp_pkt_count": temp_c,
                "pkt_txt": pkt_txt,
                "temp_pkt_txt": temp_pkt_txt,
                "wetter_genutzt": wg,
                "wetter_txt": wetter_txt,
            })
    except Exception:
        liste = []
    return {
        "aktiv": bool(aktiv),
        "aktiv_info": aktiv,
        "status": ("aktiv " + str((aktiv or {}).get("serial") or "")).strip() if aktiv else "Keine Sonde aktiv",
        "zeilen": lines,
        "liste": liste,
    }


'''


def patch_wetter_mos_py(text: str) -> tuple[str, int]:
    if MARKER in text:
        return text, 0
    out = text
    changes = 0

    # 1. Schema erweitern
    old_sql = (
        '"land_dist_km REAL, land_bearing REAL, land_eta_s REAL, sent_rings TEXT, '
        'end_sent INTEGER DEFAULT 0, first_ts REAL, last_ts REAL, updated_ts REAL, hat_temp INTEGER, last_pkts TEXT)",'
    )
    new_sql = (
        '"land_dist_km REAL, land_bearing REAL, land_eta_s REAL, sent_rings TEXT, '
        'end_sent INTEGER DEFAULT 0, first_ts REAL, last_ts REAL, updated_ts REAL, '
        'hat_temp INTEGER, last_pkts TEXT, pkt_count INTEGER, temp_pkt_count INTEGER, wetter_genutzt INTEGER)",'
    )
    if old_sql not in out:
        raise RuntimeError("wetter_mos.py: sonden_log Schema (nach apply-funk-jammer-sonden) nicht gefunden")
    out = out.replace(old_sql, new_sql, 1)
    changes += 1

    # 2. _sonde_ensure_cols .. sonde_funk_sicht ersetzen
    i_ens = out.find("def _sonde_ensure_cols(con):")
    i_ing = out.find("def sonde_ingest_udp(", i_ens if i_ens >= 0 else 0)
    if i_ens < 0 or i_ing < 0 or i_ing <= i_ens:
        raise RuntimeError("wetter_mos.py: Block _sonde_ensure_cols..sonde_ingest_udp nicht gefunden")
    out = out[:i_ens] + SONDE_FUNK_FN_NEW + out[i_ing:]
    changes += 1

    # 3. Neue Sonde in sonde_ingest_udp mit Zaehlern + wetter_genutzt=0 initialisieren
    old_sd_init = '                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,\n'
    new_sd_init = (
        '                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,\n'
        '                "pkt_count": 0, "temp_pkt_count": 0, "wetter_genutzt": 0,\n'
    )
    if old_sd_init not in out:
        raise RuntimeError("wetter_mos.py: sd-Initialisierung in sonde_ingest_udp nicht gefunden")
    out = out.replace(old_sd_init, new_sd_init, 1)
    changes += 1

    # 4. Paketzaehler in sonde_ingest_udp hochzaehlen
    old_ht = (
        '        if pkt.get("temp") is not None:\n'
        '            sd["hat_temp"] = 1\n'
        '        elif sd.get("hat_temp") is None:\n'
        '            sd["hat_temp"] = 0\n'
    )
    new_ht = (
        '        if pkt.get("temp") is not None:\n'
        '            sd["hat_temp"] = 1\n'
        '        elif sd.get("hat_temp") is None:\n'
        '            sd["hat_temp"] = 0\n'
        '        if sd.get("pkt_count") is not None:\n'
        '            sd["pkt_count"] = int(sd["pkt_count"]) + 1\n'
        '            if sd.get("temp_pkt_count") is None:\n'
        '                sd["temp_pkt_count"] = 0\n'
        '            if pkt.get("temp") is not None:\n'
        '                sd["temp_pkt_count"] = int(sd["temp_pkt_count"]) + 1\n'
        '            if sd.get("wetter_genutzt") is None:\n'
        '                sd["wetter_genutzt"] = 0\n'
    )
    if old_ht not in out:
        raise RuntimeError("wetter_mos.py: hat_temp-Block in sonde_ingest_udp nicht gefunden")
    out = out.replace(old_ht, new_ht, 1)
    changes += 1

    # 5. _sonde_db_speichern erweitern
    old_ins = (
        '                    "first_ts, last_ts, updated_ts, hat_temp, last_pkts) "\n'
        '                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "'
    )
    new_ins = (
        '                    "first_ts, last_ts, updated_ts, hat_temp, last_pkts, pkt_count, temp_pkt_count, wetter_genutzt) "\n'
        '                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "'
    )
    if old_ins not in out:
        raise RuntimeError("wetter_mos.py: INSERT-Spalten in _sonde_db_speichern nicht gefunden")
    out = out.replace(old_ins, new_ins, 1)
    changes += 1

    old_upd = '                    "last_pkts=excluded.last_pkts",'
    new_upd = (
        '                    "last_pkts=excluded.last_pkts, "\n'
        '                    "pkt_count=CASE WHEN excluded.pkt_count IS NOT NULL THEN MAX(COALESCE(sonden_log.pkt_count, 0), excluded.pkt_count) ELSE sonden_log.pkt_count END, "\n'
        '                    "temp_pkt_count=CASE WHEN excluded.temp_pkt_count IS NOT NULL THEN MAX(COALESCE(sonden_log.temp_pkt_count, 0), excluded.temp_pkt_count) ELSE sonden_log.temp_pkt_count END, "\n'
        '                    "wetter_genutzt=CASE WHEN excluded.wetter_genutzt=1 THEN 1 WHEN sonden_log.wetter_genutzt=1 THEN 1 WHEN excluded.wetter_genutzt IS NOT NULL THEN excluded.wetter_genutzt ELSE sonden_log.wetter_genutzt END",'
    )
    if old_upd not in out:
        raise RuntimeError("wetter_mos.py: ON CONFLICT in _sonde_db_speichern nicht gefunden")
    out = out.replace(old_upd, new_upd, 1)
    changes += 1

    old_vals = '                        sd.get("hat_temp"), json.dumps(sd.get("rx_pkts") or [], ensure_ascii=False),\n'
    new_vals = (
        '                        sd.get("hat_temp"), json.dumps(sd.get("rx_pkts") or [], ensure_ascii=False),\n'
        '                        sd.get("pkt_count"), sd.get("temp_pkt_count"), sd.get("wetter_genutzt"),\n'
    )
    if old_vals not in out:
        raise RuntimeError("wetter_mos.py: INSERT-Werte in _sonde_db_speichern nicht gefunden")
    out = out.replace(old_vals, new_vals, 1)
    changes += 1

    # 6. _sonde_db_laden: Zaehler + wetter_genutzt + hat_temp/last_pkts ueber Neustart erhalten
    old_load = (
        '        con = _con(db_path)\n'
        '        try:\n'
        '            rows = con.execute(\n'
        '                "SELECT serial, typ, freq_mhz, startort, tag, max_alt_m, status, last_lat, last_lon, last_alt_m, "\n'
        '                "last_vel_v, dist_km, bearing_deg, burst_ts, land_lat, land_lon, land_dist_km, land_bearing, "\n'
        '                "land_eta_s, sent_rings, end_sent, first_ts, last_ts FROM sonden_log WHERE last_ts >= ?",\n'
        '                (now - 12 * 3600,),\n'
        '            ).fetchall()\n'
        '        finally:\n'
        '            con.close()'
    )
    new_load = (
        '        con = _con(db_path)\n'
        '        try:\n'
        '            _sonde_ensure_cols(con)\n'
        '            rows = con.execute(\n'
        '                "SELECT serial, typ, freq_mhz, startort, tag, max_alt_m, status, last_lat, last_lon, last_alt_m, "\n'
        '                "last_vel_v, dist_km, bearing_deg, burst_ts, land_lat, land_lon, land_dist_km, land_bearing, "\n'
        '                "land_eta_s, sent_rings, end_sent, first_ts, last_ts, hat_temp, last_pkts, pkt_count, temp_pkt_count, wetter_genutzt "\n'
        '                "FROM sonden_log WHERE last_ts >= ?",\n'
        '                (now - 12 * 3600,),\n'
        '            ).fetchall()\n'
        '        finally:\n'
        '            con.close()'
    )
    if old_load not in out:
        raise RuntimeError("wetter_mos.py: SELECT in _sonde_db_laden nicht gefunden")
    out = out.replace(old_load, new_load, 1)
    changes += 1

    old_ram = '                    "punkte": [], "nullgrad_m": None, "max_alt": float(r[5] or 0.0),\n'
    new_ram = (
        '                    "punkte": [], "nullgrad_m": None, "max_alt": float(r[5] or 0.0),\n'
        '                    "hat_temp": r[23], "rx_pkts": (json.loads(r[24]) if r[24] else []),\n'
        '                    "pkt_count": r[25], "temp_pkt_count": r[26], "wetter_genutzt": r[27],\n'
    )
    if old_ram not in out:
        raise RuntimeError("wetter_mos.py: RAM-Dict in _sonde_db_laden nicht gefunden")
    out = out.replace(old_ram, new_ram, 1)
    changes += 1

    # 7. prognose(): tatsaechliche Nutzung einer Sonde in der Wetterprognose auf /wetter protokollieren
    old_prog = '        rfr = rad.get("front") if isinstance(rad, dict) else None\n'
    new_prog = (
        '        try:\n'
        '            _genutzte = set()\n'
        '            if sp and sp.get("sid"):\n'
        '                if (sp.get("sf_m") is not None or sp.get("inversion") or sp.get("hat_temp")\n'
        '                        or (sp.get("wind_dir") is not None and sp.get("wind_kmh") is not None)):\n'
        '                    _genutzte.add(str(sp["sid"]))\n'
        '            for _sid, _s in sd.items():\n'
        '                if _s.get("nullgrad_m") is not None:\n'
        '                    _genutzte.add(str(_sid))\n'
        '            if _genutzte:\n'
        '                _sonde_mark_wetter_genutzt(_genutzte)\n'
        '        except Exception:\n'
        '            pass\n'
        '        rfr = rad.get("front") if isinstance(rad, dict) else None\n'
    )
    if old_prog not in out:
        raise RuntimeError("wetter_mos.py: Anker rfr in prognose() nicht gefunden")
    out = out.replace(old_prog, new_prog, 1)
    changes += 1

    out = f"# {MARKER}\n" + out
    ast.parse(out)
    return out, changes


# =============================================================================
# 2. tbeam_status.py
# =============================================================================
TB_CSS_OLD = (
    "#tbeamFunkCard .tb-sonde-live{margin-top:8px;font-size:.84rem;line-height:1.35}"
    "#tbeamFunkCard .tb-sonde-ln,#tbeamFunkCard .tb-sonde-li{overflow-wrap:anywhere;margin:2px 0}"
    "#tbeamFunkCard .tb-sonde-off{color:#94a3b8}"
    "#tbeamFunkCard .tb-sonde-list{margin-top:6px;font-size:.8rem;color:#cbd5e1}"
)

TB_CSS_NEW = (
    "#tbeamFunkCard .title{font-size:.82rem;letter-spacing:.03em;line-height:1.3}"
    "#tbeamFunkCard .tb-band{white-space:nowrap;font-weight:500;opacity:.85}"
    "#tbeamFunkCard .tb-sonde-live{margin-top:8px;padding-top:8px;border-top:1px solid #1e293b;font-size:.8rem;line-height:1.35}"
    "#tbeamFunkCard .tb-sonde-hd{font-size:.7rem;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:#94a3b8;margin-bottom:4px}"
    "#tbeamFunkCard .tb-sonde-off{color:#94a3b8;font-size:.8rem}"
    "#tbeamFunkCard .tb-sonde-tbl{width:100%;table-layout:fixed;border-collapse:collapse;font-size:.73rem;line-height:1.3}"
    "#tbeamFunkCard .tb-sonde-tbl th{text-align:left;font-weight:600;color:#94a3b8;padding:3px 4px 3px 0;border-bottom:1px solid #1e293b;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-sonde-tbl td{padding:3px 4px 3px 0;color:#e2e8f0;border-bottom:1px solid #0f172a;vertical-align:top;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-sonde-list{margin-top:8px;padding-top:8px;border-top:1px solid #1e293b;font-size:.78rem;color:#cbd5e1}"
    "#tbeamFunkCard .tb-sonde-row{padding:6px 0;border-bottom:1px solid #1e293b}"
    "#tbeamFunkCard .tb-sonde-row:last-child{border-bottom:none;padding-bottom:0}"
    "#tbeamFunkCard .tb-sonde-top{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:3px 8px}"
    "#tbeamFunkCard .tb-sonde-id{font-weight:700;color:#f1f5f9;font-size:.82rem;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-sonde-typ{font-weight:500;color:#94a3b8;font-size:.75rem;margin-left:5px}"
    "#tbeamFunkCard .tb-sonde-ort{color:#94a3b8;font-size:.73rem;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-sonde-meta{color:#94a3b8;font-size:.73rem;margin:2px 0 5px;line-height:1.3;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-sonde-grid{width:100%;table-layout:fixed;border-collapse:collapse}"
    "#tbeamFunkCard .tb-sonde-grid th{text-align:left;font-weight:500;font-size:.68rem;color:#64748b;padding:0 4px 1px 0;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-sonde-grid td{text-align:left;font-weight:600;font-size:.75rem;color:#e2e8f0;padding:0 4px 0 0;overflow-wrap:anywhere}"
    "#tbeamFunkCard .tb-val-ok{color:#86efac}"
    "#tbeamFunkCard .tb-val-muted{color:#94a3b8;font-weight:500}"
)

TB_JS_NEW = r'''<script id="tbeam-sonde-js">(function(){
function esc(s){return String(s==null?"–":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");}
function paint(d){
  var live=document.getElementById("tbSondeLive");
  var list=document.getElementById("tbSondeList");
  if(!live||!d) return;
  if(!d.aktiv||!(d.zeilen&&d.zeilen.length)){
    live.innerHTML='<div class="tb-sonde-off">Keine Sonde aktiv</div>';
  }else{
    var ai=d.aktiv_info||{};
    var hd="Aktive Sonde"+(ai.serial?(" · "+esc(ai.serial)+(ai.typ?(" ("+esc(ai.typ)+")"):"")):"");
    var rows=d.zeilen.map(function(z){
      var hm=esc(z.alt)+(z.vel&&z.vel!=="–"?(" · "+esc(z.vel)):"");
      var th=esc(z.temp)+(z.hum&&z.hum!=="–"?(" · "+esc(z.hum)):"");
      return "<tr><td>"+esc(z.zeit)+"</td><td>"+hm+"</td><td>"+th+"</td><td>"+esc(z.pres)+"</td></tr>";
    }).join("");
    live.innerHTML='<div class="tb-sonde-hd">'+hd+'</div>'
      +'<table class="tb-sonde-tbl"><thead><tr><th>Zeit</th><th>Höhe / Steigen</th><th>Temp. / Feuchte</th><th>Druck</th></tr></thead><tbody>'+rows+'</tbody></table>';
  }
  if(list){
    var L=d.liste||[];
    if(!L.length){
      list.innerHTML='<div class="tb-sonde-hd">Letzte Sonden (48 h)</div><div class="tb-sonde-off">Noch keine Sonde in der Liste.</div>';
      return;
    }
    var items=L.map(function(s){
      var alt=(s.max_alt_m==null)?"–":(String(s.max_alt_m)+" m");
      var ort=s.startort_txt||((!s.startort||String(s.startort).toLowerCase()==="unbekannt")?"Startort unbekannt":s.startort);
      var zeit=s.zeit_txt||(esc(s.von)+"–"+esc(s.bis));
      var pkt=s.pkt_txt!=null?s.pkt_txt:(s.pkt_count!=null?String(s.pkt_count):"unbekannt");
      var tpkt=s.temp_pkt_txt!=null?s.temp_pkt_txt:(s.temp_pkt_count!=null?String(s.temp_pkt_count):"unbekannt");
      var wt=s.wetter_txt!=null?s.wetter_txt:(s.wetter_genutzt===true?"ja":(s.wetter_genutzt===false?"nein":"unbekannt"));
      var wcls=(wt==="ja")?"tb-val-ok":"tb-val-muted";
      var pcls=(pkt==="unbekannt")?"tb-val-muted":"";
      var tcls=(tpkt==="unbekannt"||tpkt==="0")?"tb-val-muted":"";
      return '<div class="tb-sonde-row">'
        +'<div class="tb-sonde-top"><span class="tb-sonde-id">'+esc(s.serial)+'<span class="tb-sonde-typ">'+esc(s.typ)+'</span></span>'
        +'<span class="tb-sonde-ort">'+esc(ort)+'</span></div>'
        +'<div class="tb-sonde-meta">'+esc(zeit)+' · max. '+esc(alt)+'</div>'
        +'<table class="tb-sonde-grid"><thead><tr><th>Pakete</th><th>Mit Temp.</th><th>Wetterprognose</th></tr></thead>'
        +'<tbody><tr><td class="'+pcls+'">'+esc(pkt)+'</td><td class="'+tcls+'">'+esc(tpkt)+'</td><td class="'+wcls+'">'+esc(wt)+'</td></tr></tbody></table>'
        +'</div>';
    }).join("");
    list.innerHTML='<div class="tb-sonde-hd">Letzte Sonden (48 h)</div>'+items;
  }
}
function load(){
  fetch("/api/funk/tbeam",{cache:"no-store",credentials:"same-origin"}).then(function(r){return r.ok?r.json():null;}).then(function(j){
    if(j&&j.sonde_sicht) paint(j.sonde_sicht);
  }).catch(function(){});
}
load();
setInterval(function(){ if(!document.hidden) load(); }, 5000);
})();<\/script>'''


def patch_tbeam_status_py(text: str) -> tuple[str, int]:
    if MARKER in text:
        return text, 0
    out = text
    changes = 0

    if 'MARKER = "funk-tbeam-1"' not in out:
        raise RuntimeError("tbeam_status.py: MARKER = 'funk-tbeam-1' nicht gefunden")

    # 1. CSS ersetzen
    if TB_CSS_OLD not in out:
        raise RuntimeError("tbeam_status.py: TB_CSS_ADD (nach apply-funk-jammer-sonden) nicht gefunden")
    out = out.replace(TB_CSS_OLD, TB_CSS_NEW, 1)
    changes += 1

    # 2. TB_SONDE_JS ersetzen
    m_js = re.search(r'(?m)^TB_SONDE_JS = .*$', out)
    if not m_js:
        raise RuntimeError("tbeam_status.py: TB_SONDE_JS nicht gefunden")
    out = out[:m_js.start()] + ("TB_SONDE_JS = " + repr(TB_JS_NEW)) + out[m_js.end():]
    changes += 1

    # 3. Titel-Frequenzband sauber zusammenhalten (kein einsames MHZ) auf iPhone)
    old_title = '<div class="title">🎈 Wettersonden · T-Beam (400–406 MHz)</div>'
    new_title = '<div class="title">🎈 Wettersonden · T-Beam <span class="tb-band">(400–406 MHz)</span></div>'
    if old_title not in out:
        raise RuntimeError("tbeam_status.py: Kachel-Titel nicht gefunden")
    out = out.replace(old_title, new_title)
    changes += 1

    out = f"# {MARKER}\n" + out
    ast.parse(out)
    return out, changes


# =============================================================================
# 3. Anwenden & Live-Verifikation
# =============================================================================
def apply_files(app_dir: str) -> dict[str, int]:
    wm_path = os.path.join(app_dir, "wetter_mos.py")
    tb_path = os.path.join(app_dir, "tbeam_status.py")
    stats = {"wetter_mos": 0, "tbeam_status": 0}

    wm_new, wm_n = patch_wetter_mos_py(_read_text(wm_path))
    if wm_n:
        _atomic_write_text(wm_path, wm_new)
        py_compile.compile(wm_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + "-wm.pyc"))
        stats["wetter_mos"] = wm_n

    tb_new, tb_n = patch_tbeam_status_py(_read_text(tb_path))
    if tb_n:
        _atomic_write_text(tb_path, tb_new)
        py_compile.compile(tb_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + "-tb.pyc"))
        stats["tbeam_status"] = tb_n

    return stats


def verify_live_dashboard(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"
    rc_r, _, err_r = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
    if rc_r != 0:
        raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err_r.strip()[:250]}")

    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, b, _h = _http_req(base + "/", timeout=25.0)
        if code == 200 and len(b) > 200:
            boot_ok = True
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    c_fk, b_fk, h_fk = _http_req(base + "/funk", timeout=30.0)
    if c_fk != 200:
        raise RuntimeError(f"/funk lieferte HTTP {c_fk}")
    if b"tbeamFunkCard" not in b_fk or b"tb-sonde-grid" not in b_fk or b"Wetterprognose" not in b_fk:
        raise RuntimeError("/funk enthaelt neue Sonden-Formatierung nicht")
    missing = [h for h, exp in REQUIRED_SECURITY_HEADERS if exp not in h_fk.get(h, "")]
    if missing:
        raise RuntimeError("Fehlende Security-Header auf /funk: " + ", ".join(missing))

    c_api, b_api, _ = _http_req(base + "/api/funk/tbeam", timeout=25.0)
    if c_api != 200:
        raise RuntimeError(f"/api/funk/tbeam lieferte HTTP {c_api}")
    try:
        j_api = json.loads(b_api.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"/api/funk/tbeam kein gueltiges JSON: {exc}")
    sicht = j_api.get("sonde_sicht")
    if not isinstance(sicht, dict) or not isinstance(sicht.get("liste"), list):
        raise RuntimeError("/api/funk/tbeam: sonde_sicht fehlt oder ungueltig")

    for ep in ("/wetter", "/api/wetter", "/drohnen"):
        c_e, _, _ = _http_req(base + ep, timeout=30.0)
        if c_e != 200:
            raise RuntimeError(f"{ep} lieferte HTTP {c_e}")

    _rc, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa = out_a.strip() or "unknown"
    if alfa != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht aktiv ({alfa})")

    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "--since", f"@{since_epoch}", "--no-pager", "-q"],
        timeout=15.0,
    )
    tracebacks = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tracebacks:
        raise RuntimeError(f"{tracebacks} Traceback(s) im Journal nach Neustart")

    fc_rc = -1
    fc = _find_fullcheck(app_dir)
    if fc:
        fc_rc, _o, _e = _run_cmd(["bash", fc], timeout=180.0)

    return {
        "port": port,
        "boot_s": boot_s,
        "funk": c_fk,
        "api_tbeam": c_api,
        "sonden_in_liste": len(sicht.get("liste") or []),
        "headers_ok": len(REQUIRED_SECURITY_HEADERS),
        "alfa": alfa,
        "tracebacks": tracebacks,
        "fullcheck_rc": fc_rc,
    }


# =============================================================================
# 4. Selbsttest
# =============================================================================
def run_selftest() -> int:
    fails = 0

    def chk(cond: bool, msg: str) -> None:
        nonlocal fails
        print(("OK   " if cond else "FAIL ") + msg)
        if not cond:
            fails += 1

    try:
        src_wm = "/workspace/kaeswasser-sync/tree/wetter_mos.py"
        src_tb = "/workspace/kaeswasser-sync/tree/tbeam_status.py"
        src_jam = "/workspace/pr3-review/apply-funk-jammer-sonden-33f849d.py"
        chk(os.path.isfile(src_wm) and os.path.isfile(src_tb) and os.path.isfile(src_jam), "Referenzdateien vorhanden")

        spec_j = importlib.util.spec_from_file_location("_selftest_jam", src_jam)
        jam = importlib.util.module_from_spec(spec_j)
        spec_j.loader.exec_module(jam)

        with tempfile.TemporaryDirectory(prefix="st_sonden_pakete_") as td:
            app = os.path.join(td, "app")
            os.makedirs(app)
            wm_base, _ = jam.patch_wetter(_read_text(src_wm))
            wm_base = wm_base.replace("SONDE_RINGS_KM = (25, 15, 10, 5)", "SONDE_RINGS_KM = (40, 30, 20, 10, 5)", 1)
            tb_base, _ = jam.patch_tbeam(_read_text(src_tb))

            wm_path = os.path.join(app, "wetter_mos.py")
            tb_path = os.path.join(app, "tbeam_status.py")
            _atomic_write_text(wm_path, wm_base, owner=None)
            _atomic_write_text(tb_path, tb_base, owner=None)

            # 1. Erster Patch-Lauf
            st1 = apply_files(app)
            chk(st1["wetter_mos"] > 0 and st1["tbeam_status"] > 0, f"Erster Patch-Lauf angewendet ({st1})")

            # 2. Idempotenz
            h_wm1, h_tb1 = _sha256_file(wm_path), _sha256_file(tb_path)
            st2 = apply_files(app)
            chk(st2["wetter_mos"] == 0 and st2["tbeam_status"] == 0, "Zweiter Lauf idempotent (0 Aenderungen)")
            chk(_sha256_file(wm_path) == h_wm1 and _sha256_file(tb_path) == h_tb1, "Hashes nach zweitem Lauf identisch")

            # 3. Bestehende Live-Features erhalten
            wm_txt = _read_text(wm_path)
            tb_txt = _read_text(tb_path)
            chk("SONDE_RINGS_KM = (40, 30, 20, 10, 5)" in wm_txt, "SONDE_RINGS_KM (40..5 km) erhalten")
            chk('MARKER = "funk-tbeam-1"' in tb_txt, "tbeam_status MARKER funk-tbeam-1 erhalten")
            chk("tb-sonde-grid" in tb_txt and "table-layout:fixed" in tb_txt, "iPhone-sicheres CSS (table-layout:fixed) vorhanden")

            # 4. Funktionstest wetter_mos (Alt-Sonde + Neu-Sonde + MOS-Nutzung + Neustart)
            spec_wm = importlib.util.spec_from_file_location("_selftest_wm", wm_path)
            wm = importlib.util.module_from_spec(spec_wm)
            spec_wm.loader.exec_module(wm)

            db_path = os.path.join(td, "test_lage.db")
            wm.init_db(db_path)
            wm._S["db"] = db_path
            now = 1797777000.0  # 20.12.2026

            # Alt-Sonde direkt einfuegen (ohne pkt_count/temp_pkt_count/wetter_genutzt)
            con = sqlite3.connect(db_path)
            try:
                con.execute(
                    "INSERT INTO sonden_log (serial, typ, startort, max_alt_m, first_ts, last_ts, updated_ts, hat_temp) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("OLD001", "RS41", "Unbekannt", 6801.0, now - 7200, now - 6600, now - 6600, 1),
                )
                con.execute(
                    "INSERT INTO sonden_log (serial, typ, startort, max_alt_m, first_ts, last_ts, updated_ts, hat_temp) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("OLD002", "RS41", "", 7749.0, now - 14400, now - 13800, now - 13800, None),
                )
                con.commit()
            finally:
                con.close()

            # Neue Sonde mit 3 Paketen (2 mit Temp., 1 ohne Temp.) im Aufstieg
            for i, (alt, temp) in enumerate(((1200.0, 2.0), (2200.0, -3.0), (2800.0, None))):
                pkt = json.dumps({
                    "type": "PAYLOAD_SUMMARY", "callsign": "NEW100", "model": "RS41",
                    "latitude": 49.56, "longitude": 11.16, "altitude": alt,
                    "vel_v": 5.0, "vel_h": 10.0, "heading": 90.0,
                    "temp": temp, "humidity": 65.0, "pressure": 850.0,
                    "freq": 402.70, "ts": now - 60 + i * 10,
                })
                wm.sonde_ingest_udp(pkt, now=now - 60 + i * 10, db_path=db_path)

            sicht1 = wm.sonde_funk_sicht(db_path=db_path, now=now)
            by_id1 = {x["serial"]: x for x in sicht1["liste"]}
            chk(by_id1["OLD001"]["pkt_txt"] == "unbekannt" and by_id1["OLD001"]["wetter_txt"] == "unbekannt", "Alt-Sonde OLD001: Pakete & Wetter ehrlich unbekannt")
            chk(by_id1["OLD001"]["temp_pkt_txt"] == "ja (Anz. unbek.)", "Alt-Sonde OLD001 (hat_temp=1): Temp. als ja (Anz. unbek.)")
            chk(by_id1["OLD001"]["startort_txt"] == "Startort unbekannt", "Alt-Sonde OLD001: Startort unbekannt beschriftet")
            chk(by_id1["OLD002"]["temp_pkt_txt"] == "unbekannt", "Alt-Sonde OLD002 (hat_temp=None): Temp. unbekannt")
            chk(by_id1["NEW100"]["pkt_count"] == 3 and by_id1["NEW100"]["temp_pkt_count"] == 2, "Neu-Sonde NEW100: 3 Pakete, davon 2 mit Temp.")
            chk(by_id1["NEW100"]["wetter_genutzt"] is False and by_id1["NEW100"]["wetter_txt"] == "nein", "Neu-Sonde NEW100 vor MOS-Lauf: wetter_txt=nein")

            # MOS-Prognose laufen lassen -> NEW100 hat Nullgradgrenze + Temp -> muss wetter_genutzt=True setzen
            k1 = {"offline": False, "temp": 4.0}
            k2 = {"boden_c": 4.0, "_roh": {"modes": None, "acars": {}, "sonden": dict(wm._SONDEN_RAM), "ring": [], "adsb_roh": None}}
            wm.prognose(k1, k2, now)

            sicht2 = wm.sonde_funk_sicht(db_path=db_path, now=now)
            by_id2 = {x["serial"]: x for x in sicht2["liste"]}
            chk(by_id2["NEW100"]["wetter_genutzt"] is True and by_id2["NEW100"]["wetter_txt"] == "ja", "Neu-Sonde NEW100 nach MOS-Prognose: wetter_txt=ja")
            chk(by_id2["OLD001"]["wetter_txt"] == "unbekannt", "Alt-Sonde OLD001 bleibt nach MOS-Lauf unveraendert unbekannt")

            # Neustart-Simulation: RAM leeren, _sonde_db_laden, weiteres Paket -> Zaehler laeuft weiter (3 -> 4), wetter_genutzt bleibt ja
            wm._SONDEN_RAM.clear()
            wm._SONDE_WETTER_MARKED.clear()
            wm._sonde_db_laden(db_path, now=now)
            pkt4 = json.dumps({
                "type": "PAYLOAD_SUMMARY", "callsign": "NEW100", "model": "RS41",
                "latitude": 49.56, "longitude": 11.16, "altitude": 3200.0,
                "vel_v": 5.0, "temp": -5.5, "freq": 402.70, "ts": now,
            })
            wm.sonde_ingest_udp(pkt4, now=now, db_path=db_path)
            sicht3 = wm.sonde_funk_sicht(db_path=db_path, now=now)
            by_id3 = {x["serial"]: x for x in sicht3["liste"]}
            chk(by_id3["NEW100"]["pkt_count"] == 4 and by_id3["NEW100"]["temp_pkt_count"] == 3 and by_id3["NEW100"]["wetter_txt"] == "ja", "Neustart-Persistenz: Zaehler 3->4, Temp 2->3, Wetter bleibt ja")

            # 5. HTML-Rendering tbeam_status pruefen
            spec_tb = importlib.util.spec_from_file_location("_selftest_tb", tb_path)
            tb = importlib.util.module_from_spec(spec_tb)
            spec_tb.loader.exec_module(tb)
            html_in = '<html><head></head><body><div class="grid"><div class="card">x</div></div></body></html>'
            html_out = tb.inject_into_funk_html(html_in, snap={"online": True, "known": True, "latency_ms": 200, "data": {"freq_mhz": 402.7, "launchsite": "Kuemmersbruck_Id"}, "battery": {"mode": "mains", "batt_v": 4.17}, "points_3h": []})
            chk('class="tb-band"' in html_out and 'id="tbeam-sonde-js"' in html_out and "tb-sonde-grid" in html_out, "tbeam_status HTML/CSS/JS-Injektion OK")

            # 6. Rollback-Test
            bdir = os.path.join(td, "bak")
            os.makedirs(bdir)
            _atomic_write_text(os.path.join(bdir, "wetter_mos.py"), wm_base, owner=None)
            _atomic_write_text(os.path.join(bdir, "tbeam_status.py"), tb_base, owner=None)
            rollback_from_backup(bdir, {"wetter_mos.py": wm_path, "tbeam_status.py": tb_path})
            chk(MARKER not in _read_text(wm_path) and MARKER not in _read_text(tb_path), "Rollback stellt Originaldateien wieder her")

    except Exception as exc:
        print(f"FAIL Ausnahme im Selbsttest: {type(exc).__name__}: {exc}")
        fails += 1

    print(f"SELFTEST: {'OK' if fails == 0 else 'FEHLER'} ({fails} Fehler)")
    return 0 if fails == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Patch Sonden-Kachel Pakete, Wetterprognose und iPhone-Formatierung")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--no-restart", action="store_true")
    args = ap.parse_args(argv)

    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    targets = {
        "wetter_mos.py": os.path.join(app_dir, "wetter_mos.py"),
        "tbeam_status.py": os.path.join(app_dir, "tbeam_status.py"),
    }
    for name, path in targets.items():
        if not os.path.isfile(path):
            print(f"FEHLER Datei fehlt: {path}", file=sys.stderr)
            return 2

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(args.backup_root, f"{MARKER}-{ts}")
    os.makedirs(backup_dir, exist_ok=True)
    uid, gid = _get_target_uid_gid(OWNER_USER)
    _chown_if_root(backup_dir, uid, gid)
    for name, src in targets.items():
        dst = os.path.join(backup_dir, name)
        shutil.copy2(src, dst)
        _chown_if_root(dst, uid, gid)

    since_epoch = int(time.time())
    try:
        stats = apply_files(app_dir)
        if args.no_restart:
            print(f"OK {MARKER} (no-restart): stats={stats}, backup={backup_dir}")
            return 0
        info = verify_live_dashboard(app_dir, since_epoch)
        print(
            f"OK {MARKER}: port={info['port']}, boot={info['boot_s']}s, funk={info['funk']}, "
            f"api_tbeam={info['api_tbeam']}, sonden={info['sonden_in_liste']}, "
            f"headers={info['headers_ok']}/{len(REQUIRED_SECURITY_HEADERS)}, alfa={info['alfa']}, "
            f"tracebacks={info['tracebacks']}, fullcheck_rc={info['fullcheck_rc']}, backup={backup_dir}"
        )
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {type(exc).__name__}: {exc} -> Rollback", file=sys.stderr)
        try:
            rollback_from_backup(backup_dir, targets)
            if not args.no_restart:
                _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        except Exception as rb_exc:
            print(f"FEHLER Rollback: {type(rb_exc).__name__}: {rb_exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
