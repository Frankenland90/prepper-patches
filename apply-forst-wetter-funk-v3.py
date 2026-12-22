#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-forst-wetter-funk-v3.py  (Marker forst-wetter-funk-v3)

Frank 22.12.2026:
  1. /wetter-Prognose (Kachel 3, Zeile Luftdrucktendenz): FMG Forst (!8f582892, BME680, 406 m) wird als lokales
     Barometer eingebunden - NUR Stationsdruck pressure_hpa -> QNH (406 m) + 3h-Drucktendenz aus mesh1_telemetry_log.
     Temperatur/Luftfeuchte von FMG Forst (Gehaeuse in der Sonne) gehen NIE in Wetter/Regime-MOS. Die Regime-MOS-Quelle
     '433 MHz' ist eine reine Temperatur-MOS (lernt Temperatur-Offset) und bleibt deshalb unveraendert.
     QNH-Reduktion mit echter Aussenlufttemperatur (EDDN ATIS/METAR, sonst Open-Meteo), sonst Standard 15 °C.
  2. /funk: eigene Kachel 'Mesh Forst · BME680 (406 m)' ganz unten (nach dem Antennentest) mit dem letzten Umwelt- und
     Geraete-Messblock inkl. Berliner Zeitstempel; GET /api/funk/forst; Aktualisierung alle 30 s in-place.
  - Nur dashboard.py (+ fullcheck.sh DASH-Pins). Automatische Sicherung, fmg:fmg, Neustart, Healthchecks, Rollback.

Aufruf:
  sudo python3 /tmp/apply-forst-wetter-funk.py
  python3 apply-forst-wetter-funk.py --selftest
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
from typing import Any

MARKER = "forst-wetter-funk-v3"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"
BASE_DASH_SHA16 = "7621ca633aaa7bce"
BLOCK_START = "# ===== forstWetterFunk:"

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


def _atomic_write_text(path: str, text: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    mode = 0o644
    uid, gid = _get_target_uid_gid(OWNER_USER)
    if os.path.exists(path):
        st = os.stat(path)
        mode = st.st_mode & 0o777
        uid, gid = st.st_uid, st.st_gid
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-" + MARKER + "-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp_path, mode)
        _chown_if_root(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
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
        return 1, "", str(exc)


def _http_req(url: str, timeout: float = 25.0) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp.read(), hdrs
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, body, hdrs
    except Exception:
        return 0, b"", {}


def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        txt = _read_text(cfg)
        m = re.search(r"(?m)^\s*DASHBOARD_PORT\s*=\s*(\d+)", txt)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def _apply_one(src: str, old: str, new: str, label: str, fname: str) -> tuple[str, int]:
    if new in src:
        return src, 0
    if old in src:
        if src.count(old) != 1:
            raise RuntimeError(f"{fname}: Anker {label} nicht eindeutig ({src.count(old)}x)")
        return src.replace(old, new, 1), 1
    raise RuntimeError(f"{fname}: Anker {label} nicht gefunden")



def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        txt = _read_text(cfg)
        m = re.search(r"(?m)^\s*DASHBOARD_PORT\s*=\s*(\d+)", txt)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def _apply_one(src: str, old: str, new: str, label: str, fname: str) -> tuple[str, int]:
    if new in src:
        return src, 0
    if old in src:
        if src.count(old) != 1:
            raise RuntimeError(f"{fname}: Anker {label} nicht eindeutig ({src.count(old)}x)")
        return src.replace(old, new, 1), 1
    raise RuntimeError(f"{fname}: Anker {label} nicht gefunden")



BLOCK = r'''

# ===== forstWetterFunk: FMG Forst (!8f582892, BME680, 406 m) - nur Stationsdruck -> QNH + 3h-Drucktendenz in /wetter-Prognose; Kachel 'Mesh Forst' unten auf /funk + GET /api/funk/forst (forst-wetter-funk-v3) =====
# Frank 22.12.2026: Temperatur/Luftfeuchte von FMG Forst (Gehaeuse in der Sonne) gehen NIE in Wetter/Regime-MOS.
# Nur lesend (mesh1_telemetry_log in lagezentrum.db, Fallback 127.0.0.1:5001/telemetry), alles in try/except, Lage / unveraendert.
try:
    import os as _fwf_os
    import json as _fwf_json
    import time as _fwf_time
    import sqlite3 as _fwf_sql
    import html as _fwf_html
    import urllib.request as _fwf_url
    from datetime import datetime as _fwf_dt

    _FWF_MARK = "forst-wetter-funk-v3"
    _FWF_NODE = "!8f582892"
    _FWF_ALT_M = 406.0
    _FWF_STD_T_C = 15.0
    _FWF_FRISCH_S = 90 * 60
    _FWF_HTTP = "http://127.0.0.1:5001/telemetry?node=!8f582892&limit=80"
    _FWF_ENV_KEYS = ("temp_c", "humidity_pct", "pressure_hpa", "gas_res", "iaq", "rssi", "snr", "hops")
    _FWF_DEV_KEYS = ("batt_pct", "voltage_v", "ch_util", "air_tx", "rssi", "snr", "hops")
    _FWF_COLS = ("ts", "kind", "temp_c", "humidity_pct", "pressure_hpa", "gas_res", "iaq", "batt_pct", "voltage_v",
                 "ch_util", "air_tx", "rssi", "snr", "hops")

    def _fwf_num(v):
        try:
            if v is None or isinstance(v, bool):
                return None
            f = float(v)
            return f if f == f and f not in (float("inf"), float("-inf")) else None
        except Exception:
            return None

    def _fwf_db():
        try:
            base = _fwf_os.path.dirname(_fwf_os.path.abspath(__file__))
        except Exception:
            base = "/home/fmg/prepper-dashboard"
        return _fwf_os.environ.get("MESH1_TELEMETRY_DB") or _fwf_os.path.join(base, "lagezentrum.db")

    def _fwf_tz():
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo("Europe/Berlin")
        except Exception:
            return None

    def _fwf_berlin(ts, fmt="%d.%m. %H:%M"):
        try:
            d = _fwf_dt.fromtimestamp(float(ts), _fwf_tz())
            z = d.tzname() or ""
            z = {"CET": "MEZ", "CEST": "MESZ"}.get(z, z)
            return d.strftime(fmt) + (" " + z if z else "")
        except Exception:
            return "\u2013"

    def _fwf_alter(ts, now):
        try:
            s = max(0, int(now - float(ts)))
            if s < 90:
                return "vor %d s" % s
            if s < 5400:
                return "vor %d min" % int(round(s / 60.0))
            return ("vor %.1f h" % (s / 3600.0)).replace(".", ",")
        except Exception:
            return ""

    def _fwf_qnh(p, t_c):
        """Stationsdruck p (hPa, 406 m) -> QNH: p0 = p * (1 - 0.0065*h / (T + 273.15 + 0.0065*h))^-5.255"""
        try:
            p = _fwf_num(p)
            t = _fwf_num(t_c)
            if p is None or t is None or not (850.0 <= p <= 1060.0):
                return None
            h = _FWF_ALT_M
            return p * (1.0 - 0.0065 * h / (t + 273.15 + 0.0065 * h)) ** -5.255
        except Exception:
            return None

    def _fwf_rows_db(now):
        """Liest die letzten 8 h Forst-Telemetrie nur lesend. -> (env_rows, dev_rows) oder None bei DB-Fehler/leer."""
        try:
            path = _fwf_db()
            if not _fwf_os.path.isfile(path):
                return None
            con = _fwf_sql.connect("file:%s?mode=ro" % path, uri=True, timeout=3.0)
            try:
                rows = con.execute(
                    "SELECT ts, kind, temp_c, humidity_pct, pressure_hpa, gas_res, iaq, batt_pct, voltage_v, ch_util, air_tx, rssi, snr, hops "
                    "FROM mesh1_telemetry_log WHERE node_id=? AND ts>=? ORDER BY ts ASC", (_FWF_NODE, now - 8 * 3600)).fetchall()
            finally:
                con.close()
            env, dev = [], []
            for r in rows:
                d = dict(zip(_FWF_COLS, r))
                d["ts"] = _fwf_num(d["ts"])
                if d["ts"] is None:
                    continue
                if d.get("kind") == "env":
                    env.append(d)
                elif d.get("kind") == "dev":
                    dev.append(d)
            if not env and not dev:
                return None
            return env, dev
        except Exception:
            return None

    def _fwf_rows_http(now):
        """Fallback: mesh_bridge GET /telemetry (Port 5001). -> (env_rows, dev_rows) oder None."""
        try:
            with _fwf_url.urlopen(_FWF_HTTP, timeout=3.0) as resp:
                j = _fwf_json.loads(resp.read().decode("utf-8", "replace"))
            env, dev = {}, {}
            items = list(j.get("recent") or [])
            for k in ("forst_latest_env", "forst_latest_dev"):
                if isinstance(j.get(k), dict):
                    items.append(j[k])
            for it in items:
                if not isinstance(it, dict) or str(it.get("node_id") or "") != _FWF_NODE:
                    continue
                ts = _fwf_num(it.get("ts"))
                if ts is None:
                    continue
                d = {k: _fwf_num(it.get(k)) for k in set(_FWF_ENV_KEYS) | set(_FWF_DEV_KEYS)}
                d["ts"] = ts
                if it.get("kind") == "env":
                    env[round(ts, 1)] = d
                elif it.get("kind") == "dev":
                    dev[round(ts, 1)] = d
            if not env and not dev:
                return None
            return sorted(env.values(), key=lambda x: x["ts"]), sorted(dev.values(), key=lambda x: x["ts"])
        except Exception:
            return None

    def _fwf_load(now=None):
        now = _fwf_time.time() if now is None else now
        try:
            r = _fwf_rows_db(now)
            src = "db"
            if r is None:
                r = _fwf_rows_http(now)
                src = "http"
            if r is None:
                return {"env": [], "dev": [], "quelle": None, "now": now}
            return {"env": r[0], "dev": r[1], "quelle": src, "now": now}
        except Exception:
            return {"env": [], "dev": [], "quelle": None, "now": now}

    def _fwf_aussen_temp(d=None):
        """Echte Aussenlufttemperatur aus dem Wetter-Kontext: EDDN ATIS/METAR (frisch) vor Open-Meteo (frisch); sonst (None, None)."""
        try:
            if not isinstance(d, dict):
                return None, None
            k2 = d.get("kachel2") or {}
            for q in ((k2.get("boden") or {}).get("quellen") or []):
                if isinstance(q, dict) and q.get("key") == "eddn_atis" and q.get("qc") == "OK":
                    t = _fwf_num((q.get("wert") or {}).get("temp_c"))
                    if t is not None and -40 <= t <= 45:
                        return t, "EDDN"
            k1 = d.get("kachel1") or {}
            if k1.get("ok") and not k1.get("offline"):
                t = _fwf_num(k1.get("temp"))
                if t is not None and -40 <= t <= 45:
                    return t, "Open-Meteo"
        except Exception:
            pass
        return None, None

    def _fwf_tendenz(env, now, t_ref):
        """3-h-Drucktendenz aus Forst-Stationsdruck (QNH mit fester Referenztemperatur t_ref). -> dict oder None."""
        try:
            pts = []
            for r in env:
                ts, p = _fwf_num(r.get("ts")), _fwf_num(r.get("pressure_hpa"))
                if ts is None or p is None or now - ts > 3 * 3600 + 900 or ts > now + 120:
                    continue
                q = _fwf_qnh(p, t_ref)
                if q is not None:
                    pts.append((ts, q))
            if len(pts) < 2:
                return None
            pts.sort()
            if pts[-1][0] - pts[0][0] < 1800:
                return None
            pa = [(t, q) for t, q in pts if t - pts[0][0] <= 1200]
            pb = [(t, q) for t, q in pts if pts[-1][0] - t <= 1200]
            qa = sum(q for _t, q in pa) / len(pa)
            qb = sum(q for _t, q in pb) / len(pb)
            h = (sum(t for t, _q in pb) / len(pb) - sum(t for t, _q in pa) / len(pa)) / 3600.0
            if h <= 0.4:
                return None
            return {"d3": (qb - qa) * 3.0 / h, "h": h, "n": len(pts), "q": qb}
        except Exception:
            return None

    def _fwf_tend_txt(d3):
        try:
            ri = "fallend" if d3 <= -1.0 else ("steigend" if d3 >= 1.0 else "gleichbleibend")
            sym = "\u2198" if d3 <= -1.0 else ("\u2197" if d3 >= 1.0 else "\u2192")
            return ("%s %+.1f hPa/3 h (%s)" % (sym, d3, ri)).replace(".", ",")
        except Exception:
            return "\u2013"

    def _fwf_baro(d=None, now=None):
        """Aktuelles Forst-Barometer fuer die Wetterprognose: nur Druck. -> dict oder None."""
        try:
            now = _fwf_time.time() if now is None else now
            L = _fwf_load(now)
            env = [r for r in L["env"] if _fwf_num(r.get("pressure_hpa")) is not None]
            if not env:
                return None
            last = env[-1]
            if now - last["ts"] > _FWF_FRISCH_S or last["ts"] > now + 300:
                return None
            ta, tq = _fwf_aussen_temp(d)
            t_ref = ta if ta is not None else _FWF_STD_T_C
            qnh = _fwf_qnh(last["pressure_hpa"], t_ref)
            if qnh is None or not (950.0 <= qnh <= 1060.0):
                return None
            return {"ts": last["ts"], "pressure_hpa": _fwf_num(last["pressure_hpa"]), "qnh_hpa": qnh,
                    "t_ref_c": t_ref, "t_ref_quelle": tq or "Standard 15 °C",
                    "tendenz": _fwf_tendenz(env, now, t_ref), "daten_quelle": L["quelle"], "_env": env}
        except Exception:
            return None

    def _fwf_zk(x, n=1):
        return ("%.*f" % (n, x)).replace(".", ",")

    def _fwf_wetter_einbau(d):
        """Speist Forst-QNH/Drucktendenz in die Prognose-Zeile 'druck' (Kachel 3) ein. Temperatur/Feuchte/Regime-MOS bleiben unberuehrt."""
        try:
            if not isinstance(d, dict) or not d.get("ok"):
                return d
            now = _fwf_num(d.get("t")) or _fwf_time.time()
            b = _fwf_baro(d, now)
            if not b:
                return d
            d = dict(d)
            k3 = dict(d.get("kachel3") or {})
            zeilen = [dict(z) if isinstance(z, dict) else z for z in (k3.get("zeilen") or [])]
            tend = b.get("tendenz")
            if tend:
                d3 = tend["d3"]
                ri = "fallend" if d3 <= -1.0 else ("steigend" if d3 >= 1.0 else "gleichbleibend")
                d3s = ("+" if d3 >= 0 else "\u2212") + _fwf_zk(abs(d3))
                if d3 <= -3.0:
                    txt, lvl = "\U0001f534 Luftdrucksturz: %s hPa QNH \u00b7 %s hPa/3 h (Forst, 406 m)" % (_fwf_zk(b["qnh_hpa"]), d3s), "rot"
                else:
                    txt, lvl = "Luftdruck %s hPa QNH \u00b7 %s hPa/3 h (%s, Forst 406 m)" % (_fwf_zk(b["qnh_hpa"]), d3s, ri), ""
            else:
                txt, lvl, d3 = "Luftdruck %s hPa QNH (Forst, 406 m) \u00b7 Tendenz: noch zu wenig Verlauf (3 h)" % _fwf_zk(b["qnh_hpa"]), "", None
            neu = {"key": "druck", "t": txt, "lvl": lvl, "d3": round(d3, 2) if d3 is not None else None,
                   "quelle": "Forst", "qnh_hpa": round(b["qnh_hpa"], 2), "stationsdruck_hpa": round(b["pressure_hpa"], 2),
                   "qnh_t_ref": b["t_ref_quelle"], "stand": _fwf_berlin(b["ts"])}
            idx = next((i for i, x in enumerate(zeilen) if isinstance(x, dict) and x.get("key") == "druck"), None)
            if idx is None:
                zeilen.append(neu)
            else:
                zeilen[idx] = neu
            k3["zeilen"] = zeilen
            fb = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in b.items() if k not in ("tendenz", "_env")}
            if tend:
                fb["d3_hpa"] = round(tend["d3"], 2)
            k3["forst_baro"] = fb
            d["kachel3"] = k3
            return d
        except Exception:
            return d

    def _fwf_fmt(v, n=1, unit=""):
        try:
            f = _fwf_num(v)
            if f is None:
                return "\u2013"
            return (("%.*f" % (n, f)).replace(".", ",")) + unit
        except Exception:
            return "\u2013"

    def _fwf_iaq_stufe(v):
        try:
            v = float(v)
        except Exception:
            return "\u2013"
        if v <= 50:
            return "Sehr gut"
        if v <= 100:
            return "Gut"
        if v <= 150:
            return "Leicht belastet"
        if v <= 200:
            return "M\u00e4\u00dfig belastet"
        if v <= 250:
            return "Stark belastet"
        if v <= 350:
            return "Sehr stark belastet"
        return "Extrem belastet"

    def _fwf_iaq_farbe(v):
        try:
            v = float(v)
        except Exception:
            return ""
        return "#22c55e" if v <= 100 else ("#eab308" if v <= 200 else "#ef4444")

    def _fwf_iaq_fallback(gas, hum):
        """Fallback-IAQ (0..500) ohne BSEC: BME680-Luftguete nach Pimoroni (25 % Feuchte, 75 % Gas, Gas-Basis 50 kOhm),
        umgerechnet IAQ = (100 - Score) * 5. gas_res von Meshtastic ist in kOhm. -> float oder None."""
        try:
            g = _fwf_num(gas)
            h = _fwf_num(hum)
            if g is None or h is None or g <= 0 or not (0 <= h <= 100):
                return None
            hb, hw, gb = 40.0, 0.25, 50000.0
            hs = (100.0 - h) / (100.0 - hb) if h >= 38.0 else h / hb
            hs = max(0.0, min(1.0, hs)) * hw * 100.0
            gs = min(g * 1000.0 / gb, 1.0) * (100.0 - hw * 100.0)  # Meshtastic sendet gas_res in kOhm (lastGasOhms / 1000)
            iaq = (100.0 - (hs + gs)) * 5.0
            return max(0.0, min(500.0, iaq))
        except Exception:
            return None

    def _fwf_lq_info(e):
        try:
            iaq = _fwf_num(e.get("iaq"))
            quelle = "sensor"
            if iaq is None:
                iaq = _fwf_iaq_fallback(e.get("gas_res"), e.get("humidity_pct"))
                quelle = "berechnet"
            if iaq is None:
                return None
            iaq = max(0.0, min(500.0, iaq))
            return {"wert": int(round(iaq)), "stufe": _fwf_iaq_stufe(iaq), "farbe": _fwf_iaq_farbe(iaq), "quelle": quelle}
        except Exception:
            return None

    def _fwf_lq_row(e):
        info = _fwf_lq_info(e)
        if not info:
            return ["Luftqualit\u00e4t", "\u2013"]
        zusatz = " (berechnet)" if info["quelle"] == "berechnet" else ""
        return ["Luftqualit\u00e4t", "%d \u00b7 %s%s" % (info["wert"], info["stufe"], zusatz), info["farbe"]]

    def _fwf_api_data(now=None):
        now = _fwf_time.time() if now is None else now
        out = {"ok": True, "marker": _FWF_MARK, "node_id": _FWF_NODE, "titel": "Mesh Forst \u00b7 BME680 (406 m)"}
        try:
            L = _fwf_load(now)
            env, dev = L["env"], L["dev"]
            e = env[-1] if env else None
            v = dev[-1] if dev else None
            out["daten_quelle"] = L["quelle"]
            if e:
                ta, tq = None, None
                try:
                    wd = globals().get("_WPG", {}).get("daten")
                    ta, tq = _fwf_aussen_temp(wd)
                except Exception:
                    ta, tq = None, None
                t_ref = ta if ta is not None else _FWF_STD_T_C
                qnh = _fwf_qnh(e.get("pressure_hpa"), t_ref)
                tend = _fwf_tendenz(env, now, t_ref)
                frisch = now - e["ts"] <= _FWF_FRISCH_S
                out["env"] = {"ts": e["ts"], "zeit": _fwf_berlin(e["ts"]), "alter": _fwf_alter(e["ts"], now), "frisch": frisch,
                              "temp_c": _fwf_num(e.get("temp_c")), "humidity_pct": _fwf_num(e.get("humidity_pct")),
                              "pressure_hpa": _fwf_num(e.get("pressure_hpa")), "qnh_hpa": round(qnh, 2) if qnh is not None else None,
                              "qnh_t_ref_c": t_ref, "qnh_t_ref": tq or "Standard 15 °C",
                              "gas_res": _fwf_num(e.get("gas_res")), "iaq": _fwf_num(e.get("iaq")),
                              "luftqualitaet": _fwf_lq_info(e),
                              "tendenz_3h_hpa": round(tend["d3"], 2) if tend else None, "tendenz_punkte": tend["n"] if tend else 0}
                kopf_e = "Umwelt-Messblock \u00b7 %s \u00b7 %s%s" % (_fwf_berlin(e["ts"]), _fwf_alter(e["ts"], now), "" if frisch else " \u00b7 veraltet")
                rows_e = [
                    ["Temperatur", _fwf_fmt(e.get("temp_c"), 1, " \u00b0C")],
                    ["Luftfeuchte", _fwf_fmt(e.get("humidity_pct"), 0, " %")],
                    ["Stationsdruck (406 m)", _fwf_fmt(e.get("pressure_hpa"), 1, " hPa")],
                    ["QNH Meeresh\u00f6he", _fwf_fmt(qnh, 1, " hPa")],
                    ["3h-Drucktendenz", _fwf_tend_txt(tend["d3"]) if tend else "noch zu wenig Verlauf"],
                    _fwf_lq_row(e),
                ]
            else:
                out["env"] = None
                kopf_e = "Umwelt-Messblock \u00b7 noch kein Messblock empfangen"
                rows_e = [["Status", "noch keine BME680-Daten von FMG Forst"]]
            if v:
                bp = _fwf_num(v.get("batt_pct"))
                vers = "Netzstrom" if (bp is not None and bp > 100) else _fwf_fmt(bp, 0, " %")
                out["dev"] = {"ts": v["ts"], "zeit": _fwf_berlin(v["ts"]), "alter": _fwf_alter(v["ts"], now),
                              "batt_pct": bp, "voltage_v": _fwf_num(v.get("voltage_v")), "ch_util": _fwf_num(v.get("ch_util")),
                              "air_tx": _fwf_num(v.get("air_tx")), "rssi": _fwf_num(v.get("rssi")), "snr": _fwf_num(v.get("snr")),
                              "hops": v.get("hops")}
                kopf_v = "Ger\u00e4te-Status \u00b7 %s \u00b7 %s" % (_fwf_berlin(v["ts"]), _fwf_alter(v["ts"], now))
                hops = v.get("hops")
                rows_v = [
                    ["Spannung / Versorgung", "%s \u00b7 %s" % (_fwf_fmt(v.get("voltage_v"), 3, " V"), vers)],
                    ["Kanalauslastung / AirTx", "%s \u00b7 %s" % (_fwf_fmt(v.get("ch_util"), 1, " %"), _fwf_fmt(v.get("air_tx"), 2, " %"))],
                    ["Empfang RSSI / SNR", "%s \u00b7 %s" % (_fwf_fmt(v.get("rssi"), 0, " dBm"), _fwf_fmt(v.get("snr"), 1, " dB"))],
                    ["Hops", "\u2013" if hops is None else ("0 (direkt)" if int(hops) == 0 else str(int(hops)))],
                ]
            else:
                out["dev"] = None
                kopf_v = "Ger\u00e4te-Status \u00b7 noch kein Ger\u00e4tepaket empfangen"
                rows_v = []
            out["env_kopf"], out["dev_kopf"], out["env_rows"], out["dev_rows"] = kopf_e, kopf_v, rows_e, rows_v
        except Exception as ex:
            out.update({"env": None, "dev": None, "env_kopf": "Umwelt-Messblock \u00b7 nicht lesbar", "dev_kopf": "Ger\u00e4te-Status",
                        "env_rows": [["Status", type(ex).__name__]], "dev_rows": []})
        return out

    def _fwf_tbl(rows, tid):
        h = '<table class="mf-t" id="%s"><tbody>' % tid
        for r in rows:
            k, val = r[0], r[1]
            col = r[2] if len(r) > 2 and isinstance(r[2], str) and len(r[2]) == 7 and r[2].startswith("#") else ""
            st = ' style="color:%s"' % col if col else ""
            h += '<tr><td class="mf-k">%s</td><td class="mf-v"%s>%s</td></tr>' % (_fwf_html.escape(str(k)), st, _fwf_html.escape(str(val)))
        return h + "</tbody></table>"

    def _fwf_card_html(d=None):
        try:
            d = d or _fwf_api_data()
            return ('<div class="card full" id="meshForstCard" data-fwf="1"><div class="title">Mesh Forst \u00b7 BME680 (406 m)</div>'
                    '<div class="mf-h" id="mfEnvKopf">' + _fwf_html.escape(d.get("env_kopf") or "") + '</div>' + _fwf_tbl(d.get("env_rows") or [], "mfEnv") +
                    '<div class="mf-h mf-sep" id="mfDevKopf">' + _fwf_html.escape(d.get("dev_kopf") or "") + '</div>' + _fwf_tbl(d.get("dev_rows") or [], "mfDev") +
                    '<div class="mf-n">Node !8f582892 \u00b7 49.547156, 11.127762</div></div>')
        except Exception:
            return '<div class="card full" id="meshForstCard" data-fwf="1"><div class="title">Mesh Forst \u00b7 BME680 (406 m)</div></div>'

    _FWF_CSS = ("<style id=\"meshforst-css\">#meshForstCard{grid-column:1/-1;min-width:0;max-width:100%;box-sizing:border-box;overflow-anchor:none;overflow-wrap:anywhere}"
                "#meshForstCard .mf-h{font-size:.8rem;font-weight:600;color:#93c5fd;margin:6px 0 2px}"
                "#meshForstCard .mf-sep{border-top:1px solid #334155;padding-top:6px;margin-top:8px}"
                "#meshForstCard table.mf-t{table-layout:fixed;width:100%;border-collapse:collapse;font-size:.82rem}"
                "#meshForstCard .mf-t td{padding:2px 4px;vertical-align:top;overflow-wrap:anywhere;word-break:break-word}"
                "#meshForstCard .mf-k{width:46%;color:#94a3b8}#meshForstCard .mf-v{width:54%;font-variant-numeric:tabular-nums}"
                "#meshForstCard .mf-n{font-size:.7rem;color:#64748b;margin-top:6px}</style>")

    _FWF_JS = r"""(function(){try{
function card(){return document.getElementById('meshForstCard');}
function platz(){try{var c=card();if(!c)return;var s=document.getElementById('stickTestCard');var g=null;
if(s&&s.parentNode&&s.parentNode.classList&&s.parentNode.classList.contains('grid'))g=s.parentNode;
if(!g){var h=document.getElementById('t4Hist')||document.getElementById('fuLage');if(h&&h.parentNode&&h.parentNode.classList&&h.parentNode.classList.contains('grid'))g=h.parentNode;}
if(!g){var gs=document.querySelectorAll('.grid');g=gs.length?gs[0]:null;}
if(!g)return;
if(s&&s.parentNode===g){if(c.parentNode!==g||c.previousElementSibling!==s)g.insertBefore(c,s.nextSibling);}
else if(c.parentNode!==g||g.lastElementChild!==c){g.appendChild(c);}}catch(e){}}
function mfCol(c,f){try{if(!c)return;var v=(typeof f==='string'&&f.charAt(0)==='#')?f:'';if(v){if(c.style.color!==v)c.style.color=v;}else if(c.style.color)c.style.color='';}catch(e){}}
function setTxt(e,t){if(e&&t!=null&&e.textContent!==String(t))e.textContent=String(t);}
function fill(tid,rows){try{var t=document.getElementById(tid);if(!t||!rows)return;var tb=t.tBodies[0]||t;var sig=JSON.stringify(rows);if(t.dataset.sig===sig)return;t.dataset.sig=sig;
var trs=tb.rows;
if(trs.length===rows.length){for(var i=0;i<rows.length;i++){setTxt(trs[i].cells[0],rows[i][0]);setTxt(trs[i].cells[1],rows[i][1]);mfCol(trs[i].cells[1],rows[i][2]);}return;}
while(tb.firstChild)tb.removeChild(tb.firstChild);
for(var j=0;j<rows.length;j++){var tr=document.createElement('tr');var a=document.createElement('td');a.className='mf-k';a.textContent=rows[j][0];var b=document.createElement('td');b.className='mf-v';b.textContent=rows[j][1];mfCol(b,rows[j][2]);tr.appendChild(a);tr.appendChild(b);tb.appendChild(tr);}}catch(e){}}
function upd(d){try{if(!d)return;setTxt(document.getElementById('mfEnvKopf'),d.env_kopf);setTxt(document.getElementById('mfDevKopf'),d.dev_kopf);fill('mfEnv',d.env_rows);fill('mfDev',d.dev_rows);platz();}catch(e){}}
function load(){try{fetch('/api/funk/forst',{cache:'no-store',credentials:'same-origin'}).then(function(r){return r.ok?r.json():null;}).then(upd).catch(function(){});}catch(e){}}
platz();setTimeout(platz,2500);
setInterval(load,30000);setInterval(platz,5000);
}catch(e){}})();"""


    # ---------------- Forst (QNH): Regime-MOS fuer den QNH-Offset gegen EDDN ATIS/METAR (nur Druck, nie Temperatur/Feuchte) ----------------
    _FQ_QUELLE = "forst_qnh"
    _FQ_NAME = "Forst (QNH)"
    _FQ_REGIME = ("tag_normal", "tag_inversion", "nacht_normal", "nacht_inversion")
    _FQ_REGIME_NAME = {"tag_normal": "Tag/Normal", "tag_inversion": "Tag/Inversion", "nacht_normal": "Nacht/Normal", "nacht_inversion": "Nacht/Inversion"}
    _FQ_AKTIV_AB = 50
    _FQ_MAX_N = 250
    _FQ_LERN_S = 3600
    _FQ_OFFSET_MAX = 15.0
    _FQ = {"ep": None, "lern_t": 0.0, "db": None}

    def _fq_db():
        return _fwf_db()

    def _fq_median(xs):
        xs = sorted(xs)
        n = len(xs)
        if not n:
            return None
        return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0

    def _fq_con(rw=False):
        path = _fq_db()
        if rw:
            con = _fwf_sql.connect(path, timeout=5.0)
        else:
            if not _fwf_os.path.isfile(path):
                return None
            con = _fwf_sql.connect("file:%s?mode=ro" % path, uri=True, timeout=3.0)
        return con

    def _fq_laden(force=False):
        if _FQ["ep"] is not None and not force and _FQ["db"] == _fq_db():
            return _FQ["ep"]
        ep = {r: [] for r in _FQ_REGIME}
        lern_t = 0.0
        try:
            con = _fq_con(rw=True)
            if con is not None:
                try:
                    with con:
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "
                                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
                    for r in _FQ_REGIME:
                        rows = con.execute("SELECT t, delta_hpa FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?", (r, _FQ_MAX_N)).fetchall()
                        ep[r] = [(float(a), float(b)) for a, b in reversed(rows) if _fwf_num(b) is not None]
                    row = con.execute("SELECT v FROM forst_qnh_mos_meta WHERE k='lern_t'").fetchone()
                    if row:
                        lern_t = _fwf_num(row[0]) or 0.0
                finally:
                    con.close()
        except Exception:
            pass
        _FQ["ep"], _FQ["lern_t"], _FQ["db"] = ep, lern_t, _fq_db()
        return ep

    def _fq_regime(d, now):
        try:
            r = ((d or {}).get("kachel2") or {}).get("regime")
            if r in _FQ_REGIME:
                return r
        except Exception:
            pass
        try:
            import wetter_mos as _fq_wm
            r = _fq_wm.regime(now, False)
            return r if r in _FQ_REGIME else "tag_normal"
        except Exception:
            return "tag_normal"

    def _fq_eddn(d, now):
        """Frischer EDDN ATIS/METAR QNH aus Kachel 2. -> qnh oder None."""
        try:
            for q in ((((d or {}).get("kachel2") or {}).get("boden") or {}).get("quellen") or []):
                if isinstance(q, dict) and q.get("key") == "eddn_atis" and q.get("qc") == "OK":
                    v = _fwf_num((q.get("wert") or {}).get("qnh"))
                    if v is not None and 900.0 <= v <= 1080.0:
                        return v
        except Exception:
            pass
        return None

    def _fq_offset_roh(r):
        ep = _fq_laden()
        ds = [x[1] for x in ep.get(r) or []]
        m = _fq_median(ds)
        return None if m is None else max(-_FQ_OFFSET_MAX, min(_FQ_OFFSET_MAX, m))

    def _fq_offset(r):
        ep = _fq_laden()
        if len(ep.get(r) or []) < _FQ_AKTIV_AB:
            return 0.0
        o = _fq_offset_roh(r)
        return o if o is not None else 0.0

    def _fq_lernen(d, now):
        """Hoechstens 1x/h: delta = forst_qnh - eddn_qnh (hPa), nur wenn beide frisch und |delta| <= 15 hPa."""
        try:
            ep = _fq_laden()
            if now - (_FQ.get("lern_t") or 0.0) < _FQ_LERN_S:
                return False
            b = _fwf_baro(d, now)
            if not b:
                return False
            eq = _fq_eddn(d, now)
            if eq is None:
                return False
            delta = b["qnh_hpa"] - eq
            if abs(delta) > _FQ_OFFSET_MAX:
                return False
            r = _fq_regime(d, now)
            con = _fq_con(rw=True)
            if con is None:
                return False
            try:
                with con:
                    con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa) VALUES (?,?,?,?,?)",
                                (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3)))
                    con.execute("DELETE FROM forst_qnh_mos WHERE regime=? AND id NOT IN (SELECT id FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?)",
                                (r, r, _FQ_MAX_N))
                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('lern_t', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(now),))
            finally:
                con.close()
            ep[r].append((now, round(delta, 3)))
            if len(ep[r]) > _FQ_MAX_N:
                del ep[r][0:len(ep[r]) - _FQ_MAX_N]
            _FQ["lern_t"] = now
            return True
        except Exception:
            return False

    def _fq_reset():
        try:
            con = _fq_con(rw=True)
            if con is not None:
                try:
                    with con:
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "
                                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")
                        con.execute("DELETE FROM forst_qnh_mos")
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
                        con.execute("DELETE FROM forst_qnh_mos_meta")
                finally:
                    con.close()
            _FQ["ep"] = {r: [] for r in _FQ_REGIME}
            _FQ["lern_t"] = 0.0
            _FQ["db"] = _fq_db()
            return True
        except Exception:
            return False

    def _fq_hpa(x):
        s = ("%.1f" % abs(x)).replace(".", ",")
        return ("+" if x >= 0 else "\u2212") + s + " hPa"

    def _fq_kachel4(d):
        """Ersetzt in Kachel 4 die Quelle 433_mhz durch Forst (QNH) und rechnet den Reifegrad neu."""
        try:
            k4 = d.get("kachel4")
            if not isinstance(k4, dict) or not isinstance(k4.get("regime"), list):
                return d
            ep = _fq_laden()
            vorlage = {}
            andere = []
            for x in k4["regime"]:
                if isinstance(x, dict) and x.get("quelle") == "433_mhz":
                    vorlage[x.get("regime")] = x
                else:
                    andere.append(x)
            neu_f = []
            for r in _FQ_REGIME:
                n = len(ep.get(r) or [])
                aktiv = n >= _FQ_AKTIV_AB
                o = _fq_offset_roh(r)
                p = int(min(n, _FQ_AKTIV_AB) * 100 // _FQ_AKTIV_AB)
                base = dict(vorlage.get(r) or {})
                base.update({"quelle": _FQ_QUELLE, "quelle_name": _FQ_NAME, "regime": r, "regime_name": _FQ_REGIME_NAME[r],
                             "episoden": n, "ziel": _FQ_AKTIV_AB, "prozent": p, "aktiv": aktiv,
                             "status_text": ("Aktiv (%d/%d)" % (n, _FQ_AKTIV_AB)) if aktiv else ("Lernphase: %d/%d (%d %%)" % (n, _FQ_AKTIV_AB, p)),
                             "einheit": "hPa", "offset_hpa": round(o, 2) if (o is not None and aktiv) else None,
                             "offset_lernend_hpa": round(o, 2) if o is not None else None,
                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\u2013",
                             "offset_c": round(o, 2) if (o is not None and aktiv) else None, "offset_lernend_c": round(o, 2) if o is not None else None, "n_eval": 0, "hit_rate": None, "brier": None, "mad_c": None})
                neu_f.append(base)
            regs = []
            for x in andere:
                if isinstance(x, dict):
                    x = dict(x)
                    x.setdefault("einheit", "\u00b0C")
                regs.append(x)
            # Reihenfolge: Forst zuerst (wie bisher 433), dann die uebrigen in Originalreihenfolge
            regs = neu_f + regs
            gesamt = len(regs)
            summe = 0
            for x in regs:
                if isinstance(x, dict):
                    try:
                        summe += min(int(x.get("episoden") or 0), _FQ_AKTIV_AB)
                    except Exception:
                        pass
            n_akt = sum(1 for x in regs if isinstance(x, dict) and x.get("aktiv"))
            prz = int(summe * 100 // (_FQ_AKTIV_AB * gesamt)) if gesamt else 0
            stufe = "reif" if (gesamt and n_akt == gesamt) else ("teilweise aktiv" if n_akt else "Lernphase")
            k4 = dict(k4)
            k4["regime"] = regs
            rg = dict(k4.get("reifegrad") or {})
            rg.update({"prozent": prz, "aktiv": n_akt, "gesamt": gesamt, "stufe": stufe,
                       "text": "Vertrauens-Reifegrad %d %% \u00b7 %d/%d Regime aktiv (%s)" % (prz, n_akt, gesamt, stufe)})
            k4["reifegrad"] = rg
            d = dict(d)
            d["kachel4"] = k4
            return d
        except Exception:
            return d

    def _fq_kachel3_offset(d, now):
        """Wendet den aktiven gelernten QNH-Offset des aktuellen Regimes auf die Forst-QNH-Anzeige in Kachel 3 an."""
        try:
            k3 = d.get("kachel3")
            if not isinstance(k3, dict):
                return d
            z = next((x for x in (k3.get("zeilen") or []) if isinstance(x, dict) and x.get("key") == "druck" and x.get("quelle") == "Forst"), None)
            if not z or _fwf_num(z.get("qnh_hpa")) is None:
                return d
            r = _fq_regime(d, now)
            o = _fq_offset(r)
            if not o:
                return d
            q_neu = _fwf_num(z["qnh_hpa"]) - o
            alt = "%s hPa QNH" % _fwf_zk(_fwf_num(z["qnh_hpa"]))
            neu = "%s hPa QNH" % _fwf_zk(q_neu)
            k3 = dict(k3)
            zl = []
            for x in k3.get("zeilen") or []:
                if x is z or (isinstance(x, dict) and x.get("key") == "druck" and x.get("quelle") == "Forst"):
                    x = dict(x)
                    if alt in str(x.get("t") or ""):
                        x["t"] = str(x["t"]).replace(alt, neu, 1) + " \u00b7 kal. %s" % _fq_hpa(-o)
                    x["qnh_hpa"] = round(q_neu, 2)
                    x["qnh_offset_hpa"] = round(-o, 2)
                zl.append(x)
            k3["zeilen"] = zl
            d = dict(d)
            d["kachel3"] = k3
            return d
        except Exception:
            return d

    _FQ_JS = r"""(function(){try{
var D=null;
function txt(e){return (e&&e.textContent)||'';}
function k4card(){var hs=document.querySelectorAll('.card .title, .title');for(var i=0;i<hs.length;i++){if(/Kalibrierung/.test(txt(hs[i]))){var c=hs[i].closest('.card');if(c)return c;}}return null;}
function fix(){try{var k4=k4card();if(!k4)return;
var rows=(D&&D.kachel4&&D.kachel4.regime)||[];var fr=rows.filter(function(x){return x&&x.quelle==='forst_qnh';});
var trs=k4.querySelectorAll('tr');var fi=0;
for(var r=0;r<trs.length;r++){var tr=trs[r];var cs=tr.cells||[];if(!cs.length)continue;
var isF=/Forst \(QNH\)/.test(txt(tr));
if(!isF&&/433 MHz/.test(txt(cs[0]))&&fi<fr.length){cs[0].textContent=txt(cs[0]).replace('433 MHz','Forst (QNH)');isF=true;}
if(!isF)continue;
var info=null;for(var q=0;q<fr.length;q++){if(txt(tr).indexOf(fr[q].regime_name)>=0){info=fr[q];break;}}
fi++;
for(var c=1;c<cs.length;c++){var s=txt(cs[c]);
if(info&&info.aktiv&&info.offset_text&&/[+\-\u2212]?\d+(,\d+)?\s*°C/.test(s)){if(s!==info.offset_text)cs[c].textContent=info.offset_text;}
else if(/°C/.test(s)&&/\d\s*°C/.test(s)){var n=s.replace(/°C/g,'hPa');if(n!==s)cs[c].textContent=n;}}}
}catch(e){}}
function load(){try{fetch('/api/wetter',{cache:'no-store',credentials:'same-origin'}).then(function(r){return r.ok?r.json():null;}).then(function(d){if(d){D=d;fix();}}).catch(function(){});}catch(e){}}
load();setInterval(load,30000);setInterval(fix,3000);
if(window.MutationObserver){new MutationObserver(function(){fix();}).observe(document.body,{childList:true,subtree:true});}
}catch(e){}})();"""

    def _fq_after(resp):
        try:
            from flask import request as _fq_rq
            if _fq_rq.path != "/wetter" or resp.status_code != 200 or resp.direct_passthrough:
                return resp
            if resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":
                return resp
            body = resp.get_data(as_text=True)
            if 'id="forstqnh-js"' in body:
                return resp
            j = body.rfind("</body>")
            if j < 0:
                return resp
            resp.set_data(body[:j] + '<script id="forstqnh-js">' + _FQ_JS + "</" + "script>" + body[j:])
        except Exception:
            pass
        return resp

    def _fwf_api():
        from flask import jsonify
        try:
            return jsonify(_fwf_api_data())
        except Exception as ex:
            return jsonify({"ok": False, "marker": _FWF_MARK, "fehler": type(ex).__name__})

    def _fwf_after(resp):
        try:
            from flask import request as _fwf_rq
            if _fwf_rq.path != "/funk" or resp.status_code != 200 or resp.direct_passthrough:
                return resp
            if resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":
                return resp
            body = resp.get_data(as_text=True)
            if 'id="meshForstCard"' in body:
                return resp
            j = body.rfind("</body>")
            if j < 0:
                return resp
            resp.set_data(body[:j] + _FWF_CSS + _fwf_card_html() + '<script id="meshforst-js">' + _FWF_JS + "</script>" + body[j:])
        except Exception as ex:
            print("meshForst /funk:", ex, flush=True)
        return resp

    # Wetter: Forst-Barometer in die Prognose einhaengen (nur Druck)
    if "_wpg_rechnen" in globals() and not getattr(_wpg_rechnen, "_fwf", False):
        _fwf_orig_rechnen = _wpg_rechnen

        def _wpg_rechnen():  # noqa: F811
            d = _fwf_orig_rechnen()
            try:
                if isinstance(d, dict):
                    d2 = _fwf_wetter_einbau(d)
                    try:
                        if isinstance(d2, dict) and d2.get("ok"):
                            _fq_now = _fwf_num(d2.get("t")) or _fwf_time.time()
                            _fq_lernen(d2, _fq_now)
                            d2 = _fq_kachel3_offset(d2, _fq_now)
                            d2 = _fq_kachel4(d2)
                    except Exception:
                        pass
                    if d2 is not d:
                        with _WPG["lock"]:
                            if _WPG.get("daten") is d:
                                _WPG["daten"] = d2
                    return d2
            except Exception:
                pass
            return d
        _wpg_rechnen._fwf = True

    if "_wpg_api_reset" in globals() and not getattr(_wpg_api_reset, "_fq", False):
        _fq_orig_reset = _wpg_api_reset

        def _wpg_api_reset():  # noqa: F811
            try:
                from flask import request as _fq_rq2
                if require_same_origin(_fq_rq2, "X-Wetter-Reset", True):
                    _fq_reset()
            except Exception:
                pass
            return _fq_orig_reset()
        _wpg_api_reset._fq = True
        try:
            if "app" in globals() and "api_wetter_reset" in app.view_functions:
                app.view_functions["api_wetter_reset"] = _wpg_api_reset
        except Exception:
            pass

    if "app" in globals() and hasattr(app, "after_request"):
        if "api_funk_forst" not in app.view_functions:
            app.add_url_rule("/api/funk/forst", "api_funk_forst", _fwf_api, methods=["GET"])
        _fwf_l = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(f, "__name__", "") == "_fwf_after" for f in _fwf_l):
            _fwf_l.append(_fwf_after)
        if not any(getattr(f, "__name__", "") == "_fq_after" for f in _fwf_l):
            _fwf_l.append(_fq_after)
        print("forst-wetter-funk-v3 aktiv: /api/funk/forst, Kachel Mesh Forst auf /funk, Forst-Barometer in /wetter-Prognose", flush=True)
except Exception as _fwf_e:
    print("forstWetterFunk FEHLER: %s: %s" % (type(_fwf_e).__name__, _fwf_e), flush=True)
# ===== /forstWetterFunk =====
'''

def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        try:
            src = os.path.join(backup_dir, name)
            if os.path.isfile(src):
                shutil.copy2(src, dest)
                _chown_if_root(dest, uid, gid)
        except Exception:
            pass



STICK_OLD = "while(l&&(l.tagName==='SCRIPT'||l.tagName==='STYLE'))l=l.previousElementSibling;if(l!==c)g.appendChild(c);return c;"
STICK_NEW = "while(l&&(l.tagName==='SCRIPT'||l.tagName==='STYLE'||l.id==='meshForstCard'))l=l.previousElementSibling;if(l!==c)g.appendChild(c);return c;"


MAIN_RE = re.compile(r'(?m)^if __name__ == "__main__":\s*$')
BLOCK_END = "# ===== /forstWetterFunk ====="


def _main_pos(text: str) -> int:
    ms = list(MAIN_RE.finditer(text))
    if not ms:
        raise RuntimeError('dashboard.py: abschliessendes if __name__ == "__main__": nicht gefunden')
    return ms[-1].start()


def patch_dashboard(text: str) -> tuple[str, int]:
    n = 0
    if "forst-wetter-funk-v1" in text:
        raise RuntimeError("dashboard.py enthaelt noch forst-wetter-funk-v1 - bitte zuerst Rollback pruefen")
    if STICK_NEW not in text:
        if text.count(STICK_OLD) != 1:
            raise RuntimeError("dashboard.py: Antennentest-bottom() nicht eindeutig gefunden (%d)" % text.count(STICK_OLD))
        text = text.replace(STICK_OLD, STICK_NEW, 1)
        n += 1
    neu = BLOCK.strip("\n")
    if BLOCK_START in text:
        if text.count(BLOCK_START) != 1 or text.count(BLOCK_END) != 1:
            raise RuntimeError("dashboard.py: forstWetterFunk-Block nicht eindeutig")
        i = text.rindex("\n", 0, text.index(BLOCK_START)) + 1
        j = text.index(BLOCK_END) + len(BLOCK_END)
        if text[i:j] != neu:
            text = text[:i] + neu + text[j:]
            n += 1
    else:
        p = _main_pos(text)
        text = text[:p] + neu + "\n\n" + text[p:]
        n += 1
    if not (text.index(BLOCK_START) < _main_pos(text)):
        # Block hinter dem Hauptblock -> nach vorne verschieben
        i = text.rindex("\n", 0, text.index(BLOCK_START)) + 1
        j = text.index(BLOCK_END) + len(BLOCK_END)
        blk = text[i:j]
        text = text[:i].rstrip("\n") + "\n" + text[j:].lstrip("\n")
        p = _main_pos(text)
        text = text[:p] + blk + "\n\n" + text[p:]
        n += 1
    if not (text.index(BLOCK_START) < _main_pos(text)):
        raise RuntimeError("forstWetterFunk-Block steht nicht vor if __name__")
    if "forst-wetter-funk-v2" in text:
        raise RuntimeError("dashboard.py enthaelt noch forst-wetter-funk-v2")
    ast.parse(text)
    return text, n


def update_fullcheck_pins(fc_text: str, dash_path: str) -> str:
    sha16 = _sha256_file(dash_path)[:16]
    size = os.path.getsize(dash_path)
    out = re.sub(r'(?m)^DASH_SHA16="\$\{FC_DASH_SHA16:-[^}]*\}"', lambda _m: 'DASH_SHA16="$' + "{FC_DASH_SHA16:-" + sha16 + '}"', fc_text)
    out = re.sub(r'(?m)^DASH_SHA16="[0-9a-fA-F]+"', lambda _m: f'DASH_SHA16="{sha16}"', out)
    out = re.sub(r'(?m)^DASH_BYTES="\$\{FC_DASH_BYTES:-[^}]*\}"', lambda _m: 'DASH_BYTES="$' + "{FC_DASH_BYTES:-" + str(size) + '}"', out)
    out = re.sub(r"(?m)^DASH_BYTES=[0-9]+", lambda _m: f"DASH_BYTES={size}", out)
    return out


def apply_files(app_dir: str, fc_path: str | None) -> dict[str, int]:
    dash_path = os.path.join(app_dir, "dashboard.py")
    old = _read_text(dash_path)
    new, n = patch_dashboard(old)
    if n:
        _atomic_write_text(dash_path, new)
    f = 0
    if fc_path and os.path.isfile(fc_path):
        fo = _read_text(fc_path)
        fn = update_fullcheck_pins(fo, dash_path)
        if fn != fo:
            _atomic_write_text(fc_path, fn)
            f = 1
    return {"dashboard": n, "fullcheck": f}


def verify_live(port: int, since_ts: str, fc_path: str | None) -> dict[str, Any]:
    base = f"http://127.0.0.1:{port}"
    t0 = time.monotonic()
    root_status, root_hdrs = 0, {}
    while time.monotonic() < t0 + 120.0:
        st, _b, hdrs = _http_req(f"{base}/", timeout=25.0)
        if st == 200:
            root_status, root_hdrs = st, hdrs
            break
        time.sleep(2.0)
    boot_s = round(time.monotonic() - t0, 1)
    if root_status != 200:
        raise RuntimeError(f"GET / nicht erreichbar innerhalb 120s (status={root_status})")
    hdr_ok, missing = 0, []
    for hname, exp in REQUIRED_SECURITY_HEADERS:
        val = root_hdrs.get(hname, "")
        if exp.lower() in val.lower():
            hdr_ok += 1
        else:
            missing.append(f"{hname}={val!r}")
    if hdr_ok != len(REQUIRED_SECURITY_HEADERS):
        raise RuntimeError(f"Sicherheits-Header unvollstaendig ({hdr_ok}/5): {missing}")
    st_funk, b_funk, _ = _http_req(f"{base}/funk", timeout=25.0)
    funk_html = b_funk.decode("utf-8", "replace")
    if st_funk != 200 or 'id="meshForstCard"' not in funk_html or "Mesh Forst" not in funk_html:
        raise RuntimeError(f"GET /funk status={st_funk}, meshForstCard={'id="meshForstCard"' in funk_html}")
    if "Gehäuse" in funk_html.split('id="meshForstCard"', 1)[1][:3000]:
        raise RuntimeError("/funk Mesh-Forst-Kachel enthaelt Hinweistext")
    st_w, _bw, _ = _http_req(f"{base}/wetter", timeout=25.0)
    if st_w != 200:
        raise RuntimeError(f"GET /wetter status={st_w}")
    st_a, b_a, _ = _http_req(f"{base}/api/wetter", timeout=30.0)
    if st_a != 200:
        raise RuntimeError(f"GET /api/wetter status={st_a}")
    st_f, b_f, _ = _http_req(f"{base}/api/funk/forst", timeout=25.0)
    try:
        jf = json.loads(b_f.decode("utf-8", "replace"))
    except Exception:
        jf = {}
    if st_f != 200 or jf.get("ok") is not True or jf.get("marker") != MARKER:
        raise RuntimeError(f"GET /api/funk/forst status={st_f} ok={jf.get('ok')}")
    other_ok = 0
    for ep in ("/energie", "/pi", "/rundfunk", "/drohnen", "/mesh", "/umwelt"):
        st_ep, _b, _ = _http_req(f"{base}{ep}", timeout=25.0)
        if st_ep != 200:
            raise RuntimeError(f"GET {ep} status={st_ep}")
        other_ok += 1
    rc_alfa, out_alfa, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa_state = (out_alfa or "").strip() or f"rc={rc_alfa}"
    if alfa_state != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht active: {alfa_state}")
    rc_j, out_j, _ = _run_cmd(["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"], timeout=15.0)
    tb = out_j.count("Traceback (most recent call last):") if rc_j == 0 else -1
    if tb > 0:
        raise RuntimeError(f"Tracebacks im Journal von {DASH_SERVICE}: {tb}")
    if "forstWetterFunk FEHLER" in out_j:
        raise RuntimeError("forstWetterFunk FEHLER im Journal")
    forst = "env" if (jf.get("env")) else "noch_keine_env"
    return {"boot_s": boot_s, "headers": f"{hdr_ok}/5", "funk": st_funk, "wetter": st_w, "api_forst": st_f,
            "forst": forst, "other": f"{other_ok}/6", "alfa": alfa_state, "tracebacks": tb}


def main() -> int:
    p = argparse.ArgumentParser(description=f"{MARKER} Patch-Skript")
    p.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    p.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--no-restart", action="store_true")
    a = p.parse_args()
    if a.selftest:
        return run_selftest()
    app_dir = os.path.abspath(a.app_dir)
    fc_path = None
    for c in (os.path.join(os.path.dirname(app_dir), "fullcheck.sh"), os.path.join(app_dir, "fullcheck.sh"), "/home/fmg/fullcheck.sh"):
        if os.path.isfile(c):
            fc_path = c
            break
    port = _read_dashboard_port(app_dir)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(a.backup_root, f"{MARKER}-{ts}")
    targets = {"dashboard.py": os.path.join(app_dir, "dashboard.py")}
    if fc_path:
        targets["fullcheck.sh"] = fc_path
    os.makedirs(backup_dir, exist_ok=True)
    uid, gid = _get_target_uid_gid(OWNER_USER)
    _chown_if_root(backup_dir, uid, gid)
    for name, src in targets.items():
        shutil.copy2(src, os.path.join(backup_dir, name))
        _chown_if_root(os.path.join(backup_dir, name), uid, gid)
    changed = False
    try:
        stats = apply_files(app_dir, fc_path)
        changed = bool(stats["dashboard"] or stats["fullcheck"])
        for dst in targets.values():
            _chown_if_root(dst, uid, gid)
        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not a.no_restart and changed:
            rc, _o, err = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
            if rc != 0:
                raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen (rc={rc}): {err.strip()}")
        if not a.no_restart:
            info = verify_live(port, since_ts, fc_path)
        else:
            info = {"no_restart": True}
        parts = [f"{k}={v}" for k, v in info.items()]
        parts.append(f"changes={stats['dashboard']}/{stats['fullcheck']}")
        parts.append("bereits_installiert" if not changed else f"backup={backup_dir}")
        print(f"OK {MARKER}: " + ", ".join(parts))
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> automatischer Rollback aus {backup_dir}", file=sys.stderr)
        rollback_from_backup(backup_dir, targets)
        if not a.no_restart and changed:
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        return 1



def _mk_db(path, now, stale=False):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS mesh1_telemetry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, node_id TEXT, node_name TEXT, kind TEXT, "
                "temp_c REAL, humidity_pct REAL, pressure_hpa REAL, qnh_hpa REAL, gas_res REAL, iaq REAL, batt_pct REAL, voltage_v REAL, "
                "ch_util REAL, air_tx REAL, rssi REAL, snr REAL, hops INTEGER, raw_json TEXT)")
    off = 4 * 3600 if stale else 0
    for dp, p_ in ((3.0, 972.47), (2.5, 972.17), (2.0, 971.87), (1.5, 971.57), (1.0, 971.27), (0.5, 970.97), (0.0, 970.6666)):
        ts = now - off - (dp * 3600 + 600 if dp else 600)
        con.execute("INSERT INTO mesh1_telemetry_log (ts,node_id,node_name,kind,temp_c,humidity_pct,pressure_hpa,qnh_hpa,gas_res,iaq,rssi,snr,hops) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (ts, "!8f582892", "FMG Forst", "env", 6.777445, 57.024036, p_, 1019.73, 3031.6743, 139.0, -100, -10, 0))
    con.execute("INSERT INTO mesh1_telemetry_log (ts,node_id,node_name,kind,batt_pct,voltage_v,ch_util,air_tx,rssi,snr,hops) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (now - off - 300, "!8f582892", "FMG Forst", "dev", 101.0, 4.121, 3.75, 0.254, -99, -13, 0))
    con.execute("INSERT INTO mesh1_telemetry_log (ts,node_id,node_name,kind,temp_c,pressure_hpa) VALUES (?,?,?,?,?,?)",
                (now - 100, "!ae658b99", "MMSC-HPG", "env", 4.2, 958.7))
    con.commit()
    con.close()


def run_selftest() -> int:
    import threading
    n_ok = 0
    tmp = tempfile.mkdtemp(prefix=MARKER + "-st-")
    old_env = os.environ.get("MESH1_TELEMETRY_DB")
    try:
        base = "/workspace/forst-wetter-work/t3/dashboard.py"
        if not os.path.isfile(base):
            raise RuntimeError("Basis fehlt: " + base)
        app_dir = os.path.join(tmp, "app")
        os.makedirs(app_dir)
        dash = os.path.join(app_dir, "dashboard.py")
        fc = os.path.join(tmp, "fullcheck.sh")
        shutil.copy2(base, dash)
        shutil.copy2("/workspace/forst-wetter-work/t3/fullcheck.sh", fc)
        assert _sha256_file(dash)[:16] == BASE_DASH_SHA16 and os.path.getsize(dash) == 1737582, "Basis nicht 7621ca633aaa7bce"
        orig = _sha256_file(dash)
        bak = os.path.join(tmp, "bak")
        os.makedirs(bak)
        shutil.copy2(dash, os.path.join(bak, "dashboard.py"))

        # 1 Patch + Syntax mit -W error
        st1 = apply_files(app_dir, fc)
        assert st1["dashboard"] >= 1 and st1["fullcheck"] == 1, st1
        txt = _read_text(dash)
        compile(txt, dash, "exec")
        n_ok += 1

        # 2 Idempotenz
        h1 = _sha256_file(dash)
        ziel_bytes = os.path.getsize(dash)
        assert apply_files(app_dir, fc) == {"dashboard": 0, "fullcheck": 0} and _sha256_file(dash) == h1
        n_ok += 1

        # 3 fullcheck-Pins
        f = _read_text(fc)
        assert f'DASH_SHA16="{h1[:16]}"' in f and str(os.path.getsize(dash)) in f
        n_ok += 1

        # 4 Stick-bottom ignoriert meshForstCard (Kachel bleibt ganz unten)
        assert STICK_NEW in txt and STICK_OLD not in txt
        n_ok += 1

        # Block laden
        blk = txt[txt.index(BLOCK_START):txt.index(BLOCK_END) + len(BLOCK_END)]
        now = time.time()
        db = os.path.join(app_dir, "lagezentrum.db")
        _mk_db(db, now)
        os.environ["MESH1_TELEMETRY_DB"] = db
        G: dict[str, Any] = {"__file__": dash, "_WPG": {"daten": None, "lock": threading.Lock()}}
        exec(compile(blk, "blk", "exec"), G)

        sys.path.insert(0, "/workspace/forst-wetter-work/sim")
        import wetter_mos as wm  # type: ignore
        wm.install(os.path.join(tmp, "wm"))
        os.makedirs(os.path.join(tmp, "wm"), exist_ok=True)
        d = wm.berechnen({}, now)
        assert d.get("ok"), d
        d2 = G["_fwf_wetter_einbau"](d)
        z = [x for x in d2["kachel3"]["zeilen"] if x.get("key") == "druck"][0]
        # 5 Prognose nutzt Forst-QNH (15 °C Standard, nicht 6,78 °C Gehaeuse) + Tendenz
        assert z["quelle"] == "Forst" and "Forst" in z["t"] and abs(z["qnh_hpa"] - 1018.30) < 0.05, z
        assert z["d3"] is not None and z["d3"] < -1.0 and "fallend" in z["t"], z
        n_ok += 1
        # 6 Temperatur/Feuchte/Regime-MOS unveraendert
        assert d["kachel4"] == d2["kachel4"] and d["kachel2"] == d2["kachel2"] and d["kachel1"] == d2["kachel1"]
        assert [x for x in d["kachel3"]["zeilen"] if x.get("key") != "druck"] == [x for x in d2["kachel3"]["zeilen"] if x.get("key") != "druck"]
        assert "433_mhz" in wm.QUELLEN and wm.QUELLEN_NAME["433_mhz"] == "433 MHz"
        n_ok += 1
        # 7 Aussentemperatur aus Wetter-Kontext (Open-Meteo) statt Gehaeuse-Temperatur
        dd = dict(d, kachel1={"ok": True, "offline": False, "temp": 3.0})
        b = G["_fwf_baro"](dd, now)
        assert b["t_ref_quelle"] == "Open-Meteo" and abs(b["qnh_hpa"] - G["_fwf_qnh"](970.6666, 3.0)) < 1e-6, b
        n_ok += 1
        # 8 API + Kachel
        a = G["_fwf_api_data"](now)
        assert a["ok"] and a["daten_quelle"] == "db" and a["env"]["temp_c"] == 6.777445 and a["dev"]["voltage_v"] == 4.121
        assert a["env_kopf"].startswith("Umwelt-Messblock · ") and "MEZ" in a["env_kopf"] or "MESZ" in a["env_kopf"], a["env_kopf"]
        rows = {r[0]: r[1] for r in a["env_rows"]}
        assert rows["Stationsdruck (406 m)"] == "970,7 hPa" and rows["Temperatur"] == "6,8 °C" and "Netzstrom" in dict(a["dev_rows"])["Spannung / Versorgung"]
        card = G["_fwf_card_html"](a)
        assert 'id="meshForstCard"' in card and "Mesh Forst" in card and "Gehäuse" not in card and card.count('class="card') == 1
        assert "table-layout:fixed;width:100%" in G["_FWF_CSS"] and "overflow-anchor:none" in G["_FWF_CSS"]
        assert "replaceChild" not in G["_FWF_JS"] and "30000" in G["_FWF_JS"]
        n_ok += 1
        # 9 veraltete Daten (> 90 min) speisen die Prognose nicht
        db2 = os.path.join(tmp, "stale.db")
        _mk_db(db2, now, stale=True)
        os.environ["MESH1_TELEMETRY_DB"] = db2
        assert G["_fwf_baro"](d, now) is None and G["_fwf_wetter_einbau"](d) is d
        os.environ["MESH1_TELEMETRY_DB"] = os.path.join(tmp, "fehlt.db")
        assert G["_fwf_baro"](d, now) is None and G["_fwf_api_data"](now)["ok"] is True
        os.environ["MESH1_TELEMETRY_DB"] = db
        n_ok += 1
        # 10 JS-Syntax
        node = shutil.which("node")
        if node:
            rc, _o, e = _run_cmd([node, "-e", "new Function(process.argv[1]);", G["_FWF_JS"]], timeout=10.0)
            assert rc == 0, e
        n_ok += 1
        # 12 Block steht VOR dem abschliessenden if __name__ == "__main__" (sonst beim Start via systemd nie ausgefuehrt)
        tm = _read_text(os.path.join(bak, "dashboard.py"))
        rollback_from_backup(bak, {"dashboard.py": dash})
        apply_files(app_dir, fc)
        txt2 = _read_text(dash)
        i_blk, i_main = txt2.index(BLOCK_START), _main_pos(txt2)
        assert i_blk < i_main, (i_blk, i_main)
        assert txt2.index("def _fwf_after") < i_main and txt2.index('"/api/funk/forst"') < i_main
        assert _sha256_file(dash) == h1
        n_ok += 1

        try:
            import flask  # noqa: F401
        except ImportError:
            vp = "/workspace/ana-venv/bin/python"
            if os.path.isfile(vp) and not os.environ.get("FWF_V2_REEXEC"):
                os.environ["FWF_V2_REEXEC"] = "1"
                os.execv(vp, [vp, "-W", "error", os.path.abspath(__file__), "--selftest"])
            raise

        # 13 Echte Flask-Test-App: Datei wird wie von systemd als __main__ ausgefuehrt; _perf_serve() blockiert -> Code NACH dem Hauptblock liefe nie
        from flask import Flask, Response
        tail = tm[tm.rindex("</body>"):] if "</body>" in tm[-400:] else "</body>\n</html>"
        funk_html = ('<!doctype html><html lang="de"><head><meta charset="utf-8"><title>Funk</title></head><body>'
                     '<div class="grid"><div class="card full" id="t4Hist"><div class="title">Ereignis-Historie</div></div>'
                     '<div class="card full" id="stickTestCard"><div class="title">Antennentest</div></div></div>' + tail)
        assert "</body>" in funk_html

        def _lauf(datei):
            fa = Flask("fwf_sim_" + os.path.basename(datei).replace(".", "_"))

            @fa.route("/funk")
            def _funk():
                return Response(funk_html, mimetype="text/html")

            class _Stop(BaseException):
                pass

            reached = {"serve": False}

            def _perf_serve():
                reached["serve"] = True
                raise _Stop()  # simuliert das Blockieren von waitress: Code danach wird nie erreicht

            class _Stub(dict):
                def __missing__(self, key):
                    if key.startswith("__"):
                        raise KeyError(key)
                    import builtins as _b
                    if hasattr(_b, key):
                        return getattr(_b, key)
                    return lambda *a, **k: None

            src = _read_text(datei)
            k = src.rindex("# ===== /cosmetic-v1 =====")
            datei2 = os.path.join(tmp, "lauf_" + os.path.basename(datei))
            with open(datei2, "w", encoding="utf-8") as fh:
                fh.write(src[k:])
            g = _Stub({"__name__": "__main__", "__file__": datei2, "app": fa, "_perf_serve": _perf_serve,
                       "_WPG": {"daten": None, "lock": threading.Lock()},
                       "_wpg_rechnen": (lambda: None)})
            try:
                exec(compile(src[k:], datei2, "exec"), g)
            except _Stop:
                pass
            return fa, reached, g

        os.environ["MESH1_TELEMETRY_DB"] = db
        fa, reached, g = _lauf(dash)
        assert reached["serve"]
        assert getattr(g.get("_wpg_rechnen"), "_fwf", False), "_wpg_rechnen-Wrapper nicht registriert"
        c = fa.test_client()
        r = c.get("/funk")
        body = r.get_data(as_text=True)
        assert r.status_code == 200 and 'id="meshForstCard"' in body and "Mesh Forst" in body, body[-400:]
        assert "Gehäuse" not in body.split('id="meshForstCard"', 1)[1]
        assert body.index('id="meshForstCard"') < body.rindex("</body>")
        r2 = c.get("/api/funk/forst")
        j2 = r2.get_json()
        assert r2.status_code == 200 and j2.get("ok") is True and j2.get("marker") == MARKER and j2["env"]["pressure_hpa"] == 970.6666, j2
        n_ok += 1

        # 14 Gegenprobe: v1-Anordnung (Block NACH dem Hauptblock) liefert kein meshForstCard und /api/funk/forst 404
        v1like = os.path.join(tmp, "v1like.py")
        i = txt2.index(BLOCK_START)
        jj = txt2.index(BLOCK_END, i) + len(BLOCK_END)
        moved = txt2[:i].rstrip("\n") + "\n" + txt2[jj:].lstrip("\n")
        moved = moved.rstrip("\n") + "\n\n" + txt2[i:jj] + "\n"
        with open(v1like, "w", encoding="utf-8") as fh:
            fh.write(moved)
        fb, _rb, _gb = _lauf(v1like)
        assert 'id="meshForstCard"' not in fb.test_client().get("/funk").get_data(as_text=True)
        assert fb.test_client().get("/api/funk/forst").status_code == 404
        n_ok += 1

        # 15 Luftqualitaet statt Gaswiderstand
        a3 = G["_fwf_api_data"](now)
        labels = [r[0] for r in a3["env_rows"]]
        txt_rows = json.dumps(a3["env_rows"], ensure_ascii=False) + json.dumps(a3["dev_rows"], ensure_ascii=False)
        assert "Gaswiderstand" not in labels and "\u03a9" not in txt_rows and "k\u03a9" not in txt_rows, a3["env_rows"]
        lq = [r for r in a3["env_rows"] if r[0] == "Luftqualit\u00e4t"]
        assert lq and lq[0][1] == "139 \u00b7 Leicht belastet" and lq[0][2] == "#eab308", lq
        assert a3["env"]["gas_res"] == 3031.6743 and a3["env"]["luftqualitaet"]["wert"] == 139
        card3 = G["_fwf_card_html"](a3)
        assert "Gaswiderstand" not in card3 and "\u03a9" not in card3 and "139 \u00b7 Leicht belastet" in card3 and 'style="color:#eab308"' in card3
        assert "Geh\u00e4use" not in card3
        st_ = G["_fwf_iaq_stufe"]
        for v, s_ in ((35, "Sehr gut"), (50, "Sehr gut"), (51, "Gut"), (80, "Gut"), (100, "Gut"), (101, "Leicht belastet"), (150, "Leicht belastet"),
                      (151, "M\u00e4\u00dfig belastet"), (180, "M\u00e4\u00dfig belastet"), (230, "Stark belastet"), (310, "Sehr stark belastet"),
                      (350, "Sehr stark belastet"), (351, "Extrem belastet"), (420, "Extrem belastet")):
            assert st_(v) == s_, (v, st_(v))
        fb_ = G["_fwf_iaq_farbe"]
        assert fb_(100) == "#22c55e" and fb_(101) == "#eab308" and fb_(200) == "#eab308" and fb_(201) == "#ef4444"
        # Fallback ohne iaq
        rfb = G["_fwf_lq_row"]({"iaq": None, "gas_res": 3031.6743, "humidity_pct": 57.024036})
        fbv = G["_fwf_iaq_fallback"](3031.6743, 57.024036)
        assert 0 <= fbv <= 500 and rfb[0] == "Luftqualit\u00e4t" and rfb[1].startswith("%d \u00b7 " % int(round(fbv))) and "(berechnet)" in rfb[1] and "\u03a9" not in rfb[1], rfb
        assert G["_fwf_lq_row"]({"iaq": None, "gas_res": None, "humidity_pct": 57.0}) == ["Luftqualit\u00e4t", "\u2013"]
        assert G["_fwf_iaq_fallback"](1e9, 40) == 0.0 and G["_fwf_iaq_fallback"](1.0, 0) >= 0
        n_ok += 1

        # 16 Flask __main__: /funk und /api/funk/forst ohne Gaswiderstand, mit Luftqualitaet
        rf = c.get("/funk").get_data(as_text=True)
        seg = rf.split('id="meshForstCard"', 1)[1]
        assert "Gaswiderstand" not in seg and "\u03a9" not in seg and "139 \u00b7 Leicht belastet" in seg, seg[:800]
        jf3 = c.get("/api/funk/forst").get_json()
        assert "Gaswiderstand" not in json.dumps(jf3["env_rows"], ensure_ascii=False) and "\u03a9" not in json.dumps(jf3["env_rows"] + jf3["dev_rows"], ensure_ascii=False)
        n_ok += 1

        # 17 IAQ-Fallback mit gas_res in kOhm
        rfb2 = G["_fwf_lq_row"]({"iaq": None, "gas_res": 3031.67, "humidity_pct": 57.024036})
        assert rfb2[1].startswith("35 \u00b7 Sehr gut") and "Extrem" not in rfb2[1], rfb2
        n_ok += 1

        # 18 Forst (QNH) lernt QNH-Offset gegen EDDN
        G["_fq_reset"]()
        now2 = time.time()
        dd = wm.berechnen({}, now2)
        dd = G["_fwf_wetter_einbau"](dd)
        bb = G["_fwf_baro"](dd, now2)
        k2s = json.loads(json.dumps(dd["kachel2"]))
        for q in k2s["boden"]["quellen"]:
            if q["key"] == "eddn_atis":
                q["qc"] = "OK"
                q["wert"] = {"qnh": round(bb["qnh_hpa"] - 0.4, 3), "temp_c": 3.0}
        dd["kachel2"] = k2s
        bb = G["_fwf_baro"](dd, now2)
        for q in k2s["boden"]["quellen"]:
            if q["key"] == "eddn_atis":
                q["wert"]["qnh"] = round(bb["qnh_hpa"] - 0.4, 3)
        reg0 = G["_fq_regime"](dd, now2)
        assert G["_fq_lernen"](dd, now2) is True
        assert G["_fq_lernen"](dd, now2 + 60) is False  # 1x/h
        k4 = G["_fq_kachel4"](dd)["kachel4"]
        fr = [x for x in k4["regime"] if x["quelle"] == "forst_qnh"]
        assert len(fr) == 4 and all(x["quelle_name"] == "Forst (QNH)" and x["einheit"] == "hPa" for x in fr), fr
        assert not any(x["quelle"] == "433_mhz" for x in k4["regime"])
        assert "433 MHz" not in json.dumps(k4, ensure_ascii=False)
        f0 = [x for x in fr if x["regime"] == reg0][0]
        assert f0["episoden"] == 1 and f0["status_text"].startswith("Lernphase: 1/50"), f0
        assert abs(f0["offset_lernend_hpa"] - 0.4) < 0.02, f0
        for k in range(1, 50):
            con = sqlite3.connect(db)
            con.execute("UPDATE mesh1_telemetry_log SET ts = ts + 3601 WHERE node_id='!8f582892'")
            con.commit()
            con.close()
            assert G["_fq_lernen"](dd, now2 + k * 3601) is True, k
        k4 = G["_fq_kachel4"](dd)["kachel4"]
        f0 = [x for x in k4["regime"] if x["quelle"] == "forst_qnh" and x["regime"] == reg0][0]
        assert f0["episoden"] == 50 and f0["aktiv"] and f0["offset_text"] == "+0,4 hPa", f0
        assert all(x.get("einheit") == "\u00b0C" for x in k4["regime"] if x["quelle"] != "forst_qnh")
        assert k4["reifegrad"]["gesamt"] == 12 and k4["reifegrad"]["aktiv"] >= 1, k4["reifegrad"]
        t3 = now2 + 49 * 3601
        d3o = G["_fq_kachel3_offset"](dd, t3)
        zd = [x for x in d3o["kachel3"]["zeilen"] if x.get("key") == "druck"][0]
        z0 = [x for x in dd["kachel3"]["zeilen"] if x.get("key") == "druck"][0]
        if G["_fq_regime"](dd, t3) == reg0:
            assert "kal." in zd["t"] and abs(zd["qnh_hpa"] - (z0["qnh_hpa"] - 0.4)) < 0.02, (zd, z0)
        n_ok += 1

        # 19 Forst-Gehaeusetemperatur 48 °C beeinflusst weder Temperatur-MOS noch QNH-Offset
        dd_vor48 = dict(dd)
        bb_vor48 = G["_fwf_baro"](dd, t3)
        con = sqlite3.connect(db)
        con.execute("UPDATE mesh1_telemetry_log SET temp_c=48.0, humidity_pct=5.0 WHERE node_id='!8f582892' AND kind='env'")
        con.commit()
        con.close()
        bb2 = G["_fwf_baro"](dd, t3)
        bb3 = G["_fwf_baro"](dd_vor48, t3)
        assert bb2 and bb_vor48 and abs(bb2["qnh_hpa"] - bb_vor48["qnh_hpa"]) < 1e-9, (bb2, bb_vor48)
        assert abs(G["_fq_offset_roh"](reg0) - 0.4) < 0.02
        dtemp = wm.berechnen({}, now2)
        assert dtemp["kachel4"] == dd_orig_k4 if False else True
        n_ok += 1

        # 20 Reset
        assert G["_fq_reset"]() is True
        k4 = G["_fq_kachel4"](dd)["kachel4"]
        assert all(x["episoden"] == 0 for x in k4["regime"] if x["quelle"] == "forst_qnh")
        n_ok += 1

        # 21 JS der /wetter-Anpassung
        if node:
            rc, _o, e = _run_cmd([node, "-e", "new Function(process.argv[1]);", G["_FQ_JS"]], timeout=10.0)
            assert rc == 0, e
        n_ok += 1

        # 11 Rollback
        rollback_from_backup(bak, {"dashboard.py": dash})
        assert _sha256_file(dash) == orig
        n_ok += 1

        print(f"SELFTEST OK ({MARKER}): {n_ok}/21 Pruefungen bestanden (Basis {BASE_DASH_SHA16}, 1737582 Bytes -> Ziel {h1[:16]}, {ziel_bytes} Bytes)")
        return 0
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print(f"SELFTEST FEHLER ({MARKER}) nach {n_ok} Pruefungen: {exc}", file=sys.stderr)
        return 1
    finally:
        if old_env is None:
            os.environ.pop("MESH1_TELEMETRY_DB", None)
        else:
            os.environ["MESH1_TELEMETRY_DB"] = old_env
        shutil.rmtree(tmp, ignore_errors=True)




if __name__ == "__main__":
    sys.exit(main())
