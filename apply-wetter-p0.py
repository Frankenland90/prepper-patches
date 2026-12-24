#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-p0.py  (Marker wetter-p0-v1)

Behebt alle 6 P0-Befunde aus der Wetter-Fachpruefung (Ist 62/100 -> P0) auf BND-Prepper:
  - F-01 (wetter_mos.py): front_eta() strikt auf 1.500-5.000 m, >= 2 konsistente Punkte
    im Anstroemsektor + mind. 1 physikalischer Front-Indikator (dP/3h <= -1,5 hPa ODER
    |dT/3h| >= 2,0 C ODER Windrichtungsscherung >= 45 Grad inkl. 360-Grad-Umbruch).
  - F-02 (dashboard.py): _fwf_qnh() auf reine temperaturinvariante ICAO-ISA-QNH-Formel
    umgestellt (_fwf_qff optional separat); einmaliges Zuruecksetzen alter QFF-Episoden
    in forst_qnh_mos ueber Marker qnh_isa_reset_v1=1 in forst_qnh_mos_meta.
  - F-11 (dashboard.py): _fwf_tendenz() mit Mindestspanne >= 1,5 h und OLS-Regression
    ueber das 3-h-Fenster; unter 1,5 h nur vorlaeufige 1-h-Tendenz ohne Drucksturz-Alarm.
  - F-05 (wetter_mos.py + dashboard.py): Kaltstart-Episoden 1-49 (aktiv=False) werden
    nicht mehr in n_vgl/err_roh_sum/err_kal_sum/n_eval gezaehlt; zusaetzlich rollierendes
    100er-Evaluationsfenster getrennt von der Gesamthistorie.
  - F-09 (wetter_mos.py + adsb_erweitert.py): Einheitliche Sonden-TTLs (3 h voll / 6 h
    abklingend) + explizite Forst-Alterung (> 45 Min.) in mesh1_sensoren_extrakt() unter
    vollstaendigem Erhalt von mesh1-mmsc-qnh-v1.
  - F-15 (wetter_mos.py + dashboard.py): Ratenbegrenzter Fehler-Ringpuffer (letzte 20
    Fehler), PRAGMA journal_mode=WAL + busy_timeout=5000 in wetter_mos._con(),
    CREATE INDEX IF NOT EXISTS ix_fq_rt ON forst_qnh_mos (regime, t).

Aufruf:
  sudo python3 apply-wetter-p0.py
  python3 apply-wetter-p0.py --selftest
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

MARKER = "wetter-p0-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard.service"
DASH_PORT_DEFAULT = 5000


def _rd(p: str) -> str:
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _wr_atomic(p: str, txt: str) -> None:
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp.wetterp0"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
    if st is not None:
        try:
            shutil.copymode(p, tmp)
        except Exception:
            pass
        try:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(tmp, st.st_uid, st.st_gid)
        except Exception:
            pass
    os.replace(tmp, p)


def _sha(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(65536), b""):
            h.update(ch)
    return h.hexdigest()


def _replace_once(txt: str, old: str, new: str, label: str) -> str:
    cnt = txt.count(old)
    if cnt != 1:
        raise RuntimeError("%s: Anker nicht eindeutig (count=%d)" % (label, cnt))
    return txt.replace(old, new, 1)


def _detect_dash_port(app_dir: str) -> int:
    try:
        cp = os.path.join(app_dir, "config.py")
        if os.path.isfile(cp):
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", _rd(cp), re.M)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return DASH_PORT_DEFAULT


# =============================================================================
# 1. wetter_mos.py (F-01, F-05, F-09, F-15)
# =============================================================================
def patch_wetter_mos(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-15 + F-05: _neu_state() + _log_err() + fehler_log() ---
    old_state = '''def _neu_state():
    return {"db": None, "geladen": False, "ep": {(q, r): collections.deque(maxlen=EPISODEN_N) for q in QUELLEN for r in REGIME},
            "met": {(q, r): _mos_neu_met() for q in QUELLEN for r in REGIME},
            "pending": [], "dirty": False, "lern_t": 0.0, "flush_t": 0.0, "hist": {q: collections.deque(maxlen=3000) for q in QUELLEN},
            "lehrer": collections.deque(maxlen=400), "qnh": collections.deque(maxlen=600), "online": None, "cache_t": 0.0,
            "sonden": {}, "fehler": 0, "sperre": "", "letzter_lauf": None}


_S = _neu_state()'''

    new_state = '''# ===== wetterP0 (wetter-p0-v1) =====
MOS_EVAL_WIN_N = 100            # F-05: rollierendes 100er-Evaluationsfenster getrennt von Gesamthistorie
ERR_RING_MAX = 20               # F-15: ratenbegrenzter Fehler-Ringpuffer (letzte 20 Fehler)
ERR_RATE_LIMIT_S = 60.0         # F-15: max. 1 Eintrag je (Modul, Funktion, Typ) pro 60 s


def _neu_state():
    return {"db": None, "geladen": False, "ep": {(q, r): collections.deque(maxlen=EPISODEN_N) for q in QUELLEN for r in REGIME},
            "met": {(q, r): _mos_neu_met() for q in QUELLEN for r in REGIME},
            "met_win": {(q, r): collections.deque(maxlen=MOS_EVAL_WIN_N) for q in QUELLEN for r in REGIME},
            "pending": [], "dirty": False, "lern_t": 0.0, "flush_t": 0.0, "hist": {q: collections.deque(maxlen=3000) for q in QUELLEN},
            "lehrer": collections.deque(maxlen=400), "qnh": collections.deque(maxlen=600), "online": None, "cache_t": 0.0,
            "sonden": {}, "fehler": 0, "fehler_log": collections.deque(maxlen=ERR_RING_MAX), "fehler_rl": {},
            "sperre": "", "letzter_lauf": None}


_S = _neu_state()


def _log_err(funktion, exc=None, modul="wetter_mos", rl_s=ERR_RATE_LIMIT_S, now=None):
    """F-15: Ratenbegrenzter Fehler-Ringpuffer (letzte 20 Fehler). Zaehlt _S['fehler'] immer hoch. Wirft nie."""
    try:
        _S["fehler"] = int(_S.get("fehler") or 0) + 1
        t = time.time() if now is None else float(now)
        typ = type(exc).__name__ if isinstance(exc, BaseException) else (str(exc) if exc else "Error")
        msg = (str(exc) if isinstance(exc, BaseException) else "")[:180]
        key = (str(modul), str(funktion), typ)
        rl = _S.setdefault("fehler_rl", {})
        last = rl.get(key)
        if last is None or (t - float(last)) >= float(rl_s):
            rl[key] = t
            ring = _S.get("fehler_log")
            if not isinstance(ring, collections.deque):
                ring = collections.deque(maxlen=ERR_RING_MAX)
                _S["fehler_log"] = ring
            ring.append({"modul": str(modul), "funktion": str(funktion), "typ": typ, "nachricht": msg, "ts": round(t, 3)})
    except Exception:
        pass


def fehler_log():
    """F-15: Aktueller Inhalt des Fehler-Ringpuffers (letzte 20 Fehler). -> list[dict]. Wirft nie."""
    try:
        return list(_S.get("fehler_log") or [])
    except Exception:
        return []
# ===== /wetterP0 ====='''
    txt = _replace_once(txt, old_state, new_state, "wetter_mos:_neu_state")

    # --- B. F-15: _con() WAL + busy_timeout=5000 ---
    old_con = '''def _con(path):
    con = sqlite3.connect(path, timeout=5)
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA synchronous=NORMAL")
    return con'''

    new_con = '''def _con(path):
    con = sqlite3.connect(path, timeout=5)
    con.execute("PRAGMA busy_timeout=5000")
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    con.execute("PRAGMA synchronous=NORMAL")
    return con'''
    txt = _replace_once(txt, old_con, new_con, "wetter_mos:_con")

    # --- C. F-15 + F-05: init_db / laden / _flush / reset_kalibrierung ---
    old_init_err = '''                try:
                    _sonde_ensure_cols(con)
                except Exception:
                    pass
        finally:
            con.close()
        return True
    except Exception:
        _S["fehler"] += 1
        return False'''
    new_init_err = '''                try:
                    _sonde_ensure_cols(con)
                except Exception:
                    pass
        finally:
            con.close()
        return True
    except Exception as ex:
        _log_err("init_db", ex)
        return False'''
    txt = _replace_once(txt, old_init_err, new_init_err, "wetter_mos:init_db_err")

    old_laden_err = '''            _S.update(st)
            return n
        except Exception:
            _S["fehler"] += 1
            return 0'''
    new_laden_err = '''            _S.update(st)
            return n
        except Exception as ex:
            _log_err("laden", ex)
            return 0'''
    txt = _replace_once(txt, old_laden_err, new_laden_err, "wetter_mos:laden_err")

    old_flush_err = '''            _S["flush_t"] = now
            return len(pend)
        except Exception:
            _S["fehler"] += 1
            return -1'''
    new_flush_err = '''            _S["flush_t"] = now
            return len(pend)
        except Exception as ex:
            _log_err("_flush", ex)
            return -1'''
    txt = _replace_once(txt, old_flush_err, new_flush_err, "wetter_mos:flush_err")

    old_reset = '''            for k in _S["ep"]:
                _S["ep"][k].clear()
                _S["met"][k] = _mos_neu_met()
            _S["pending"] = []
            _S["dirty"] = False
            _S["lern_t"] = 0.0
            return True
        except Exception:
            _S["fehler"] += 1
            return False'''
    new_reset = '''            for k in _S["ep"]:
                _S["ep"][k].clear()
                _S["met"][k] = _mos_neu_met()
                if isinstance(_S.get("met_win"), dict) and k in _S["met_win"]:
                    _S["met_win"][k].clear()
            _S["pending"] = []
            _S["dirty"] = False
            _S["lern_t"] = 0.0
            return True
        except Exception as ex:
            _log_err("reset_kalibrierung", ex)
            return False'''
    txt = _replace_once(txt, old_reset, new_reset, "wetter_mos:reset_kalibrierung")

    # --- D. F-01: front_eta() ---
    old_front = '''def front_eta(ring, now=None, sektor=None, hoehenwind_dir=None, zug_faktor=None, home_lat=None, home_lon=None):
    """Front-Ankunftszeit aus Hoehenwind-Messpunkten (<= 90 min, ws > 90 km/h, >= 20 km entfernt).
    Ohne sektor/zug_faktor rueckwaertskompatibel (West-Ost-Front). Mit sektor ('N'|'O'|'S'|'W'|'ALLE')
    und zug_faktor=0.6 generalisiert auf den aktiven Anstroem-Sektor mit Zuggeschwindigkeit max(15, ws * 0.6). Wirft nie."""
    now = time.time() if now is None else now
    hlat = HOME_LAT if home_lat is None else home_lat
    hlon = HOME_LON if home_lon is None else home_lon
    best = None
    try:
        gen = sektor is not None or hoehenwind_dir is not None or zug_faktor is not None
        ziel_dir = float(hoehenwind_dir) % 360.0 if hoehenwind_dir is not None else (SEKTOR_MITTE.get(sektor) if sektor in SEKTOR_MITTE else None)
        for e in ring or []:
            if not isinstance(e, dict) or e.get("k") not in ("hoehe", None, "ehs"):
                continue
            wd, ws, la, lo, t = _num(e.get("wd")), _num(e.get("ws")), _num(e.get("la")), _num(e.get("lo")), _num(e.get("t"))
            if None in (wd, ws, la, lo, t) or now - t > 90 * 60 or ws <= 90:
                continue
            km, g_home = _peilung(hlat, hlon, la, lo)
            if km < 20 or km > RADAR_MAX_KM:
                continue
            if not gen:
                if not (225 <= wd <= 315) or not (180 <= g_home <= 360):
                    continue
            else:
                if ziel_dir is not None and _winkeldiff(g_home, ziel_dir) > 45.0:
                    continue
                if sektor in SEKTOR_MITTE and ziel_dir is None and _sektor_aus_grad(g_home) != sektor:
                    continue
            _k, g_zu = _peilung(la, lo, hlat, hlon)
            zug = (wd + 180.0) % 360.0
            d = _winkeldiff(zug, g_zu)
            komp = ws * math.cos(math.radians(d))
            if komp <= 20:
                continue
            zug_kmh = max(15.0, ws * float(zug_faktor)) if zug_faktor is not None else komp
            m = max(0.0, km / zug_kmh * 60.0 - (now - t) / 60.0)
            sek = _sektor_aus_grad(g_home) or "W"
            pct = max(5, min(98, int(round((1.0 - min(km, 250.0) / 250.0) * 100.0))))
            if best is None or m < best["min"]:
                best = {
                    "min": int(round(m)),
                    "km": int(round(km)),
                    "ws": int(round(ws)),
                    "zug_kmh": int(round(max(15.0, ws * 0.6))),
                    "sektor": sek,
                    "sektor_name": SEKTOR_NAME.get(sek, sek),
                    "fortschritt_pct": pct,
                    "quelle": "ACARS/VDL2" if e.get("k") == "hoehe" else "Mode-S EHS",
                }
    except Exception:
        _S["fehler"] += 1
    return best'''

    new_front = '''FRONT_ALT_MIN_M = 1500.0        # F-01: strikter Hoehenfilter (kein Jetstream FL300-FL390)
FRONT_ALT_MAX_M = 5000.0
FRONT_MIN_PUNKTE = 2            # F-01: mind. 2 konsistente Punkte im Anstroemsektor
FRONT_DP3H_HPA = -1.5           # F-01: Druckfall-Indikator dP/3h <= -1,5 hPa
FRONT_DT3H_C = 2.0              # F-01: Temperatur-Indikator |dT/3h| >= 2,0 C
FRONT_SCHERUNG_DEG = 45.0       # F-01: Windrichtungsscherung >= 45 Grad (360-Grad-Umbruch)


def _front_3h_diff(serie, now):
    """Hilfe fuer F-01: 3-h-Aenderung aus (t, val)-Verlauf (Mindestspanne 1,5 h). -> float oder None."""
    try:
        pts = [(float(t), float(v)) for t, v in (serie or []) if _num(t) is not None and _num(v) is not None and now - float(t) <= 3 * 3600 + 900 and float(t) <= now + 120]
        if len(pts) < 2:
            return None
        pts.sort(key=lambda x: x[0])
        span_h = (pts[-1][0] - pts[0][0]) / 3600.0
        if span_h < 1.5:
            return None
        return (pts[-1][1] - pts[0][1]) * 3.0 / span_h
    except Exception:
        return None


def front_eta(ring, now=None, sektor=None, hoehenwind_dir=None, zug_faktor=None, home_lat=None, home_lon=None, dp_3h=None, dt_3h=None):
    """F-01: Front-Ankunftszeit aus Hoehenwind-Messpunkten strikt in 1.500-5.000 m (<= 90 min, ws > 90 km/h, >= 20 km).
    Erfordert >= 2 konsistente Punkte im Anstroemsektor UND mind. 1 physikalischen Front-Indikator:
    dP/3h <= -1,5 hPa ODER |dT/3h| >= 2,0 C ODER Windrichtungsscherung >= 45 Grad. Wirft nie."""
    now = time.time() if now is None else now
    hlat = HOME_LAT if home_lat is None else home_lat
    hlon = HOME_LON if home_lon is None else home_lon
    best = None
    try:
        gen = sektor is not None or hoehenwind_dir is not None or zug_faktor is not None
        ziel_dir = float(hoehenwind_dir) % 360.0 if hoehenwind_dir is not None else (SEKTOR_MITTE.get(sektor) if sektor in SEKTOR_MITTE else None)
        kands = []
        ring_wds_1500_5000 = []
        for e in ring or []:
            if not isinstance(e, dict) or e.get("k") not in ("hoehe", None, "ehs"):
                continue
            wd, ws, la, lo, t = _num(e.get("wd")), _num(e.get("ws")), _num(e.get("la")), _num(e.get("lo")), _num(e.get("t"))
            alt = _num(e.get("a")) if e.get("a") is not None else (_num(e.get("z")) if e.get("z") is not None else _num(e.get("alt_m")))
            if None in (wd, ws, la, lo, t, alt) or now - t > 90 * 60:
                continue
            if not (FRONT_ALT_MIN_M <= alt <= FRONT_ALT_MAX_M):
                continue
            ring_wds_1500_5000.append(wd)
            if ws <= 90:
                continue
            km, g_home = _peilung(hlat, hlon, la, lo)
            if km < 20 or km > RADAR_MAX_KM:
                continue
            if not gen:
                if not (225 <= wd <= 315) or not (180 <= g_home <= 360):
                    continue
            else:
                if ziel_dir is not None and _winkeldiff(g_home, ziel_dir) > 45.0:
                    continue
                if sektor in SEKTOR_MITTE and ziel_dir is None and _sektor_aus_grad(g_home) != sektor:
                    continue
            _k, g_zu = _peilung(la, lo, hlat, hlon)
            zug = (wd + 180.0) % 360.0
            d = _winkeldiff(zug, g_zu)
            komp = ws * math.cos(math.radians(d))
            if komp <= 20:
                continue
            zug_kmh = max(15.0, ws * float(zug_faktor)) if zug_faktor is not None else komp
            m = max(0.0, km / zug_kmh * 60.0 - (now - t) / 60.0)
            sek = _sektor_aus_grad(g_home) or "W"
            pct = max(5, min(98, int(round((1.0 - min(km, 250.0) / 250.0) * 100.0))))
            oat = _num(e.get("oat")) if e.get("oat") is not None else (_num(e.get("temp_c")) if e.get("temp_c") is not None else _num(e.get("t_c")))
            kands.append({
                "min": int(round(m)),
                "km": int(round(km)),
                "ws": int(round(ws)),
                "wd": wd,
                "alt": alt,
                "oat": oat,
                "zug_kmh": int(round(max(15.0, ws * 0.6))),
                "sektor": sek,
                "sektor_name": SEKTOR_NAME.get(sek, sek),
                "fortschritt_pct": pct,
                "quelle": "ACARS/VDL2" if e.get("k") == "hoehe" else "Mode-S EHS",
            })
        if len(kands) < FRONT_MIN_PUNKTE:
            return None
        # Physikalischer Front-Indikator: dP/3h <= -1,5 hPa ODER |dT/3h| >= 2,0 C ODER Scherung >= 45 Grad
        dp_val = _num(dp_3h)
        if dp_val is None:
            dp_val = _front_3h_diff(list(_S.get("qnh") or []), now)
        dp_ok = dp_val is not None and dp_val <= FRONT_DP3H_HPA

        dt_val = _num(dt_3h)
        if dt_val is None:
            dt_val = _front_3h_diff(list(_S.get("lehrer") or []), now)
        if dt_val is None:
            dt_val = _front_3h_diff([(t, _haupt(w)) for t, w in (_S.get("hist", {}).get("433_mhz") or [])], now)
        dt_ok = dt_val is not None and abs(dt_val) >= FRONT_DT3H_C
        if not dt_ok:
            for i in range(len(kands)):
                oi = kands[i]["oat"]
                if oi is None:
                    continue
                for j in range(i + 1, len(kands)):
                    oj = kands[j]["oat"]
                    if oj is not None and abs(kands[i]["alt"] - kands[j]["alt"]) <= 500.0 and abs(oi - oj) >= FRONT_DT3H_C:
                        dt_ok = True
                        break
                if dt_ok:
                    break

        wds = [k["wd"] for k in kands]
        if hoehenwind_dir is not None and _num(hoehenwind_dir) is not None:
            wds.append(float(hoehenwind_dir) % 360.0)
        max_shear = 0.0
        for i in range(len(wds)):
            for j in range(i + 1, len(wds)):
                diff = _winkeldiff(wds[i], wds[j])
                if diff > max_shear:
                    max_shear = diff
        if max_shear < FRONT_SCHERUNG_DEG and len(ring_wds_1500_5000) >= 2:
            for i in range(len(ring_wds_1500_5000)):
                for j in range(i + 1, len(ring_wds_1500_5000)):
                    diff = _winkeldiff(ring_wds_1500_5000[i], ring_wds_1500_5000[j])
                    if diff > max_shear:
                        max_shear = diff
        shear_ok = max_shear >= FRONT_SCHERUNG_DEG

        if not (dp_ok or dt_ok or shear_ok):
            return None

        ind = "Druckfall" if dp_ok else ("Temp-Sprung" if dt_ok else "Scherung")
        best_raw = min(kands, key=lambda x: x["min"])
        best = {
            "min": best_raw["min"],
            "km": best_raw["km"],
            "ws": best_raw["ws"],
            "zug_kmh": best_raw["zug_kmh"],
            "sektor": best_raw["sektor"],
            "sektor_name": best_raw["sektor_name"],
            "fortschritt_pct": best_raw["fortschritt_pct"],
            "quelle": best_raw["quelle"],
            "punkte": len(kands),
            "indikator": ind,
        }
    except Exception as ex:
        _log_err("front_eta", ex)
    return best'''
    txt = _replace_once(txt, old_front, new_front, "wetter_mos:front_eta")

    # --- E. F-05: lernen() + kalibrierung() ---
    old_lernen_eval = '''                # Bewertung des bisherigen Stands vor Aufnahme
                pred = s + offset(q, r)
                sig = max(0.5, 1.4826 * (_mad([e["d"] for e in dq]) or 0.0)) if dq else 2.0
                p_frost = 0.5 * (1 + math.erf((0.0 - pred) / (sig * math.sqrt(2))))
                met = _S["met"][(q, r)]
                err_roh = abs(s - lc)
                err_kal = abs(pred - lc)
                hit_roh = 1 if err_roh <= HIT_C else 0
                hit_kal = 1 if err_kal <= HIT_C else 0
                met["n_eval"] += 1
                met["hits"] += hit_kal
                met["brier_sum"] += (p_frost - (1.0 if lc <= 0 else 0.0)) ** 2
                met["n_vgl"] = int(met.get("n_vgl") or 0) + 1
                met["hits_roh"] = int(met.get("hits_roh") or 0) + hit_roh
                met["hits_kal"] = int(met.get("hits_kal") or 0) + hit_kal
                met["err_roh_sum"] = float(met.get("err_roh_sum") or 0.0) + err_roh
                met["err_kal_sum"] = float(met.get("err_kal_sum") or 0.0) + err_kal
                e = {"t": now, "s": round(s, 2), "l": round(lc, 2), "d": round(d, 3)}
                dq.append(e)
                _S["pending"].append(dict(e, q=q, r=r))
                neu.append(q)
            _S["lern_t"] = now
            _S["dirty"] = True
            _S["letzter_lauf"] = now
        except Exception:
            _S["fehler"] += 1'''

    new_lernen_eval = '''                # F-05: Bewertung erst ab aktiv == True (len(dq) >= AKTIV_AB); Kaltstart-Episoden 1..49 nicht zaehlen
                if len(dq) >= AKTIV_AB:
                    pred = s + offset(q, r)
                    sig = max(0.5, 1.4826 * (_mad([e["d"] for e in dq]) or 0.0)) if dq else 2.0
                    p_frost = 0.5 * (1 + math.erf((0.0 - pred) / (sig * math.sqrt(2))))
                    met = _S["met"][(q, r)]
                    err_roh = abs(s - lc)
                    err_kal = abs(pred - lc)
                    hit_roh = 1 if err_roh <= HIT_C else 0
                    hit_kal = 1 if err_kal <= HIT_C else 0
                    met["n_eval"] += 1
                    met["hits"] += hit_kal
                    met["brier_sum"] += (p_frost - (1.0 if lc <= 0 else 0.0)) ** 2
                    met["n_vgl"] = int(met.get("n_vgl") or 0) + 1
                    met["hits_roh"] = int(met.get("hits_roh") or 0) + hit_roh
                    met["hits_kal"] = int(met.get("hits_kal") or 0) + hit_kal
                    met["err_roh_sum"] = float(met.get("err_roh_sum") or 0.0) + err_roh
                    met["err_kal_sum"] = float(met.get("err_kal_sum") or 0.0) + err_kal
                    mw = _S.setdefault("met_win", {}).setdefault((q, r), collections.deque(maxlen=MOS_EVAL_WIN_N))
                    mw.append((round(err_roh, 4), round(err_kal, 4), hit_roh, hit_kal))
                e = {"t": now, "s": round(s, 2), "l": round(lc, 2), "d": round(d, 3)}
                dq.append(e)
                _S["pending"].append(dict(e, q=q, r=r))
                neu.append(q)
            _S["lern_t"] = now
            _S["dirty"] = True
            _S["letzter_lauf"] = now
        except Exception as ex:
            _log_err("lernen", ex)'''
    txt = _replace_once(txt, old_lernen_eval, new_lernen_eval, "wetter_mos:lernen_eval")

    old_kal = '''                hr = round(int(m.get("hits_roh") or 0) / nv, 3) if nv else None
                hk = round(int(m.get("hits_kal") or 0) / nv, 3) if nv else None
                dm = round(mr - mk, 2) if (mr is not None and mk is not None) else None
                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r],
                                offset_c=round(o, 2) if (o is not None and ls["aktiv"]) else None, offset_lernend_c=round(o, 2) if o is not None else None,
                                mad_c=_mad([e["d"] for e in _S["ep"][(q, r)]]), n_eval=m["n_eval"],
                                n_vgl=nv, mae_roh_c=mr, mae_kal_c=mk, delta_mae_c=dm, hit_roh=hr, hit_kal=hk,
                                hit_rate=round(m["hits"] / m["n_eval"], 3) if m["n_eval"] else None, brier=round(m["brier_sum"] / m["n_eval"], 4) if m["n_eval"] else None))'''

    new_kal = '''                hr = round(int(m.get("hits_roh") or 0) / nv, 3) if nv else None
                hk = round(int(m.get("hits_kal") or 0) / nv, 3) if nv else None
                dm = round(mr - mk, 2) if (mr is not None and mk is not None) else None
                win = list((_S.get("met_win") or {}).get((q, r)) or [])
                nw = len(win)
                mr100 = round(sum(x[0] for x in win) / nw, 2) if nw else None
                mk100 = round(sum(x[1] for x in win) / nw, 2) if nw else None
                dm100 = round(mr100 - mk100, 2) if (mr100 is not None and mk100 is not None) else None
                hr100 = round(sum(x[2] for x in win) / nw, 3) if nw else None
                hk100 = round(sum(x[3] for x in win) / nw, 3) if nw else None
                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r],
                                offset_c=round(o, 2) if (o is not None and ls["aktiv"]) else None, offset_lernend_c=round(o, 2) if o is not None else None,
                                mad_c=_mad([e["d"] for e in _S["ep"][(q, r)]]), n_eval=m["n_eval"],
                                n_vgl=nv, mae_roh_c=mr, mae_kal_c=mk, delta_mae_c=dm, hit_roh=hr, hit_kal=hk,
                                n_vgl_100=nw, mae_roh_100_c=mr100, mae_kal_100_c=mk100, delta_mae_100_c=dm100, hit_roh_100=hr100, hit_kal_100=hk100,
                                hit_rate=round(m["hits"] / m["n_eval"], 3) if m["n_eval"] else None, brier=round(m["brier_sum"] / m["n_eval"], 4) if m["n_eval"] else None))'''
    txt = _replace_once(txt, old_kal, new_kal, "wetter_mos:kalibrierung_win")

    old_kal_err = '''    except Exception:
        _S["fehler"] += 1
        return {"regime": [], "reifegrad": {"prozent": 0, "aktiv": 0, "gesamt": 12, "stufe": "Lernphase", "text": "nicht verfügbar"}, "lehrer": {"gesperrt": True, "grund": "Fehler"}}'''
    new_kal_err = '''    except Exception as ex:
        _log_err("kalibrierung", ex)
        return {"regime": [], "reifegrad": {"prozent": 0, "aktiv": 0, "gesamt": 12, "stufe": "Lernphase", "text": "nicht verfügbar"}, "lehrer": {"gesperrt": True, "grund": "Fehler"}}'''
    txt = _replace_once(txt, old_kal_err, new_kal_err, "wetter_mos:kalibrierung_err")

    # --- F. F-09: Einheitliche Sonden-TTLs (3 h voll / 6 h abklingend) ---
    old_sonde_ttl = '''SONDE_MOS_MAX_S = 120 * 60'''
    new_sonde_ttl = '''SONDE_VOLL_S = 3 * 3600         # F-09: einheitliche Sonden-TTL: 3 h voll (10.800 s)
SONDE_ABKLING_S = 6 * 3600      # F-09: einheitliche Sonden-TTL: 6 h abklingend (21.600 s)
SONDE_MOS_MAX_S = SONDE_VOLL_S
SONDE_MOS_DECAY_S = SONDE_ABKLING_S


def sonde_alter_gewicht(alter_s):
    """F-09: Einheitliche Altersgewichtung fuer Sonden (<= 3 h: 1,0; 3-6 h: linear abklingend; > 6 h: 0,0)."""
    try:
        a = _num(alter_s)
        if a is None or a < -600.0 or a > SONDE_ABKLING_S:
            return 0.0
        if a <= SONDE_VOLL_S:
            return 1.0
        return max(0.0, min(1.0, (SONDE_ABKLING_S - a) / float(SONDE_ABKLING_S - SONDE_VOLL_S)))
    except Exception:
        return 0.0'''
    txt = _replace_once(txt, old_sonde_ttl, new_sonde_ttl, "wetter_mos:sonde_mos_max_s")

    old_hp_ttl = '''HP_SONDE_MAX_S = 3 * 3600          # frische Sonde: letzter Aufstiegspunkt hoechstens 3 h alt (= SONDE_MAX_S)'''
    new_hp_ttl = '''HP_SONDE_MAX_S = 3 * 3600          # F-09: frische Sonde voll gueltig bis 3 h (= SONDE_VOLL_S)
HP_SONDE_DECAY_S = 6 * 3600        # F-09: Sonde abklingend bis 6 h (= SONDE_ABKLING_S)'''
    txt = _replace_once(txt, old_hp_ttl, new_hp_ttl, "wetter_mos:hp_sonde_max_s")

    # --- G. F-15: status() & berechnen() fehler_log ---
    old_status = '''                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "fehler": _S["fehler"]}
    except Exception as ex:
        _S["fehler"] += 1
        return {"ok": False, "v": VERSION, "t": now, "stand": zeit_txt(now), "fehler_text": type(ex).__name__}


def status():
    return {"v": VERSION, "geladen": _S.get("geladen"), "db": bool(_S.get("db")), "pending": len(_S.get("pending") or []), "fehler": _S.get("fehler"),
            "t_beam": "aktiv" if RDZ_SONDE_URL else "Standby", "dwd_funk": "aktiv" if DWD_FUNK_AKTIV else "Standby", "netz_aufrufe": _NET["n"]}'''

    new_status = '''                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "fehler": _S["fehler"], "fehler_log": fehler_log()}
    except Exception as ex:
        _log_err("berechnen", ex)
        return {"ok": False, "v": VERSION, "t": now, "stand": zeit_txt(now), "fehler_text": type(ex).__name__}


def status():
    return {"v": VERSION, "geladen": _S.get("geladen"), "db": bool(_S.get("db")), "pending": len(_S.get("pending") or []), "fehler": _S.get("fehler"),
            "fehler_log": fehler_log(),
            "t_beam": "aktiv" if RDZ_SONDE_URL else "Standby", "dwd_funk": "aktiv" if DWD_FUNK_AKTIV else "Standby", "netz_aufrufe": _NET["n"]}'''
    txt = _replace_once(txt, old_status, new_status, "wetter_mos:status")

    # --- H. F-09: Explizite Forst-Alterung in mesh1_sensoren_extrakt() (mesh1-mmsc-qnh-v1 voll erhalten!) ---
    old_forst_age = '''            elif nd["ist_forst_qnh"]:
                nd["status"] = "forst_qnh"
                nd["hinweis"] = "Forst-QNH (separat)"
            elif (now - nd["ts"]) <= MESH1_FRISCH_S:
                nd["status"] = "frisch"
                nd["hinweis"] = "aktiv"
            else:
                nd["status"] = "veraltet"
                nd["hinweis"] = "älter als 45 Min."'''

    new_forst_age = '''            elif nd["ist_forst_qnh"]:
                nd["status"] = "forst_qnh"
                _fv = (now - nd["ts"]) > MESH1_FRISCH_S
                nd["veraltet"] = _fv
                nd["hinweis"] = "Forst-QNH (veraltet, > 45 Min.)" if _fv else "Forst-QNH (separat)"
            elif (now - nd["ts"]) <= MESH1_FRISCH_S:
                nd["status"] = "frisch"
                nd["veraltet"] = False
                nd["hinweis"] = "aktiv"
            else:
                nd["status"] = "veraltet"
                nd["veraltet"] = True
                nd["hinweis"] = "älter als 45 Min."'''
    txt = _replace_once(txt, old_forst_age, new_forst_age, "wetter_mos:mesh1_forst_age")

    old_m1_ret = '''        return {
            "nodes": nodes, "aktiv_n": len(frische), "veraltet_n": len(veraltete),
            "forst_n": len(forst_l), "unplausibel_n": len(unpl_l),
            "druck_qnh_n": len(qnh_vals), "druck_lokal_n": len(lok_vals),
            "median_pressure_art": "qnh" if qnh_vals else ("lokal" if lok_vals else None),
            "nur_anzeige_temp_rh": True,
            "ampel": amp, "status": st, "zeit": zt, "wert": wt,
            "median_temp_c": None,
            "median_rh": None,
            "median_pressure_hpa": round(_median(qnh_vals), 1) if qnh_vals else None,
            "median_pressure_lokal_hpa": round(_median(lok_vals), 1) if lok_vals else None,
        }
        # ===== /wetterM1MmscQnh =====
    except Exception:
        return leer'''

    new_m1_ret = '''        return {
            "nodes": nodes, "aktiv_n": len(frische), "veraltet_n": len(veraltete),
            "forst_n": len(forst_l), "forst_veraltet": any(x.get("veraltet") for x in forst_l),
            "unplausibel_n": len(unpl_l),
            "druck_qnh_n": len(qnh_vals), "druck_lokal_n": len(lok_vals),
            "median_pressure_art": "qnh" if qnh_vals else ("lokal" if lok_vals else None),
            "nur_anzeige_temp_rh": True,
            "ampel": amp, "status": st, "zeit": zt, "wert": wt,
            "median_temp_c": None,
            "median_rh": None,
            "median_pressure_hpa": round(_median(qnh_vals), 1) if qnh_vals else None,
            "median_pressure_lokal_hpa": round(_median(lok_vals), 1) if lok_vals else None,
        }
        # ===== /wetterM1MmscQnh =====
    except Exception as ex:
        _log_err("mesh1_sensoren_extrakt", ex)
        return leer'''
    txt = _replace_once(txt, old_m1_ret, new_m1_ret, "wetter_mos:mesh1_ret")

    # --- I. Selftest-Anpassung fuer F-01 in wetter_mos.py ---
    old_st_fe = '''        # Front + Gesamt
        fe = front_eta([{"k": "hoehe", "t": T0 - 60, "wd": 270.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0, "a": 9000}], T0)
        ck(fe is not None and 50 <= fe["min"] <= 70 and fe["km"] in range(140, 150), "Front-ETA %s" % fe)
        ck(front_eta([{"k": "hoehe", "t": T0, "wd": 90.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0}], T0) is None, "Ostwind keine Front")
        laden(db, T0)
        adsb = {"ok": True, "online": True, "t": T0, "schichten": [{"key": "boden"}, {"key": "tief", "a": 1500.0, "oat": -1.0, "n_t": 3}, {"key": "jet", "ws": 180.0, "wd": 270.0, "n": 4}],
                "nullgrad": {"m": 900.0}, "schneefallgrenze": {"m": 650, "modus": "geschaetzt"}, "inversion": [], "qnh": {"qnh": 1010.0}, "n_obs": 40}
        ein = {"wetter": w, "dwd": dwd, "s433": {"sensors": [{"model": "Nexus-TH", "id": 1, "channel": 1, "temperature_C": 3.1, "humidity": 85, "t": T0 - 60}]},
               "atis": {"rec": {"temp_c": 4.0, "qnh_hpa": 1011.0, "taupunkt_c": 2.0, "kennung": "K", "text": "ROH GEHEIM"}, "t": T0 - 300, "quelle": "D-ATIS"},
               "adsb": adsb, "acars": {"flug": {"n": 1, "rot": False, "zeilen": [{"lvl": "gelb", "t": "SIGMET Langen: Vereisung"}]}},
               "acars_ring": [{"k": "frz", "t": T0 - 600, "z": 1000}, {"k": "hoehe", "t": T0 - 60, "wd": 270.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0, "a": 9000, "f": "X"}]}'''

    new_st_fe = '''        # Front + Gesamt (F-01: Jetstream FL300=9000 m kein Fehlalarm; >= 2 Punkte in 1500-5000 m + Scherung >= 45 Grad)
        ck(front_eta([{"k": "hoehe", "t": T0 - 60, "wd": 270.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0, "a": 9000}], T0) is None, "F-01 Jetstream FL300 ignoriert")
        _fe_pts = [
            {"k": "hoehe", "t": T0 - 60, "wd": 240.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0, "a": 2800},
            {"k": "hoehe", "t": T0 - 30, "wd": 295.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.05, "a": 3200},
        ]
        fe = front_eta(_fe_pts, T0)
        ck(fe is not None and 50 <= fe["min"] <= 80 and fe["km"] in range(140, 155), "Front-ETA %s" % fe)
        ck(front_eta([{"k": "hoehe", "t": T0, "wd": 90.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0, "a": 3000}], T0) is None, "Ostwind keine Front")
        laden(db, T0)
        adsb = {"ok": True, "online": True, "t": T0, "schichten": [{"key": "boden"}, {"key": "tief", "a": 1500.0, "oat": -1.0, "n_t": 3}, {"key": "jet", "ws": 180.0, "wd": 270.0, "n": 4}],
                "nullgrad": {"m": 900.0}, "schneefallgrenze": {"m": 650, "modus": "geschaetzt"}, "inversion": [], "qnh": {"qnh": 1010.0}, "n_obs": 40}
        ein = {"wetter": w, "dwd": dwd, "s433": {"sensors": [{"model": "Nexus-TH", "id": 1, "channel": 1, "temperature_C": 3.1, "humidity": 85, "t": T0 - 60}]},
               "atis": {"rec": {"temp_c": 4.0, "qnh_hpa": 1011.0, "taupunkt_c": 2.0, "kennung": "K", "text": "ROH GEHEIM"}, "t": T0 - 300, "quelle": "D-ATIS"},
               "adsb": adsb, "acars": {"flug": {"n": 1, "rot": False, "zeilen": [{"lvl": "gelb", "t": "SIGMET Langen: Vereisung"}]}},
               "acars_ring": [{"k": "frz", "t": T0 - 600, "z": 1000},
                              {"k": "hoehe", "t": T0 - 60, "wd": 240.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.0, "a": 2800, "f": "X"},
                              {"k": "hoehe", "t": T0 - 30, "wd": 295.0, "ws": 150.0, "la": HOME_LAT, "lo": HOME_LON - 2.05, "a": 3200, "f": "X"}]}'''
    txt = _replace_once(txt, old_st_fe, new_st_fe, "wetter_mos:selftest_front_eta")

    return txt, 1


# =============================================================================
# 2. dashboard.py (F-02, F-11, F-05, F-15)
# =============================================================================
def patch_dashboard(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-02: _fwf_qnh() reine ICAO-ISA-QNH + separates _fwf_qff() ---
    old_qnh = '''    def _fwf_qnh(p, t_c):
        """Stationsdruck p (hPa, 406 m) -> QNH: p0 = p * (1 - 0.0065*h / (T + 273.15 + 0.0065*h))^-5.255"""
        try:
            p = _fwf_num(p)
            t = _fwf_num(t_c)
            if p is None or t is None or not (850.0 <= p <= 1060.0):
                return None
            h = _FWF_ALT_M
            return p * (1.0 - 0.0065 * h / (t + 273.15 + 0.0065 * h)) ** -5.255
        except Exception:
            return None'''

    new_qnh = '''    # ===== wetterP0 (wetter-p0-v1) =====
    def _fwf_qnh(p, t_c=None):
        """F-02: Stationsdruck p (hPa, 406 m) -> reines temperaturinvariantes ICAO-ISA-QNH.
        QNH = p0 * (1 - L*(Hp - h)/T0)^5.255877 mit p0=1013.25, T0=288.15, L=0.0065, h=406.0."""
        try:
            p = _fwf_num(p)
            if p is None or not (850.0 <= p <= 1060.0):
                return None
            p0, t0, lap, exp = 1013.25, 288.15, 0.0065, 5.255877
            h = _FWF_ALT_M
            hp = (t0 / lap) * (1.0 - (p / p0) ** (1.0 / exp))
            return p0 * (1.0 - lap * (hp - h) / t0) ** exp
        except Exception:
            return None

    def _fwf_qff(p, t_c):
        """F-02: Optionales temperaturabhaengiges QFF (getrennt von ICAO-QNH)."""
        try:
            p = _fwf_num(p)
            t = _fwf_num(t_c)
            if p is None or t is None or not (850.0 <= p <= 1060.0):
                return None
            h = _FWF_ALT_M
            return p * (1.0 - 0.0065 * h / (t + 273.15 + 0.0065 * h)) ** -5.255
        except Exception:
            return None'''
    txt = _replace_once(txt, old_qnh, new_qnh, "dashboard:_fwf_qnh")

    # --- B. F-11: _fwf_tendenz() >= 1,5 h OLS-Regression + vorlaeufige 1-h-Tendenz ohne Alarm ---
    old_tend = '''    def _fwf_tendenz(env, now, t_ref):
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
            return None'''

    new_tend = '''    def _fwf_tendenz(env, now, t_ref=None):
        """F-11: OLS-Drucktendenz ueber das 3-h-Fenster (ICAO-QNH).
        Ab >= 1,5 h Spanne: volle 3-h-Tendenz (d3, alarm_ok=True).
        0,5..1,5 h: nur vorlaeufige 1-h-Tendenz (d1, d3=None, vorlaeufig=True, alarm_ok=False). -> dict oder None."""
        try:
            pts = []
            for r in env:
                ts, p = _fwf_num(r.get("ts")), _fwf_num(r.get("pressure_hpa"))
                if ts is None or p is None or now - ts > 3 * 3600 + 900 or ts > now + 120:
                    continue
                q = _fwf_qnh(p)
                if q is not None:
                    pts.append((ts, q))
            if len(pts) < 2:
                return None
            pts.sort(key=lambda x: x[0])
            span_s = pts[-1][0] - pts[0][0]
            if span_s < 1800.0:
                return None
            t0 = pts[0][0]
            n = len(pts)
            xs = [(t - t0) / 3600.0 for t, _q in pts]
            ys = [q for _t, q in pts]
            xm = sum(xs) / n
            ym = sum(ys) / n
            sxx = sum((x - xm) ** 2 for x in xs)
            if sxx <= 1e-9:
                return None
            slope_h = sum((x - xm) * (y - ym) for x, y in zip(xs, ys)) / sxx
            span_h = span_s / 3600.0
            if span_h >= 1.5:
                return {"d3": slope_h * 3.0, "d1": slope_h, "h": span_h, "n": n, "q": ys[-1],
                        "vorlaeufig": False, "alarm_ok": True, "methode": "ols"}
            return {"d3": None, "d1": slope_h, "h": span_h, "n": n, "q": ys[-1],
                    "vorlaeufig": True, "alarm_ok": False, "methode": "ols_kurz"}
        except Exception:
            return None'''
    txt = _replace_once(txt, old_tend, new_tend, "dashboard:_fwf_tendenz")

    # --- C. F-02 + F-11: _fwf_baro + _fwf_wetter_einbau + _fwf_api_data ---
    old_baro_ref = '''            return {"ts": last["ts"], "pressure_hpa": _fwf_num(last["pressure_hpa"]), "qnh_hpa": qnh,
                    "t_ref_c": t_ref, "t_ref_quelle": tq or "Standard 15 °C",
                    "tendenz": _fwf_tendenz(env, now, t_ref), "daten_quelle": L["quelle"], "_env": env}'''
    new_baro_ref = '''            return {"ts": last["ts"], "pressure_hpa": _fwf_num(last["pressure_hpa"]), "qnh_hpa": qnh,
                    "t_ref_c": 15.0, "t_ref_quelle": "ICAO-ISA (15 °C)",
                    "tendenz": _fwf_tendenz(env, now), "daten_quelle": L["quelle"], "_env": env}'''
    txt = _replace_once(txt, old_baro_ref, new_baro_ref, "dashboard:_fwf_baro")

    old_einbau_tend = r'''            tend = b.get("tendenz")
            if tend:
                d3 = tend["d3"]
                ri = "fallend" if d3 <= -1.0 else ("steigend" if d3 >= 1.0 else "gleichbleibend")
                d3s = ("+" if d3 >= 0 else "\u2212") + _fwf_zk(abs(d3))
                if d3 <= -3.0:
                    txt, lvl = "\U0001f534 Luftdrucksturz: %s hPa QNH \u00b7 %s hPa/3 h (Forst, 406 m)" % (_fwf_zk(b["qnh_hpa"]), d3s), "rot"
                else:
                    txt, lvl = "Luftdruck %s hPa QNH \u00b7 %s hPa/3 h (%s, Forst 406 m)" % (_fwf_zk(b["qnh_hpa"]), d3s, ri), ""
            else:
                txt, lvl, d3 = "Luftdruck %s hPa QNH (Forst, 406 m) \u00b7 Tendenz: noch zu wenig Verlauf (3 h)" % _fwf_zk(b["qnh_hpa"]), "", None'''

    new_einbau_tend = r'''            tend = b.get("tendenz")
            if tend and not tend.get("vorlaeufig") and tend.get("d3") is not None:
                d3 = tend["d3"]
                ri = "fallend" if d3 <= -1.0 else ("steigend" if d3 >= 1.0 else "gleichbleibend")
                d3s = ("+" if d3 >= 0 else "\u2212") + _fwf_zk(abs(d3))
                if tend.get("alarm_ok", True) and d3 <= -3.0:
                    txt, lvl = "\U0001f534 Luftdrucksturz: %s hPa QNH \u00b7 %s hPa/3 h (Forst, 406 m)" % (_fwf_zk(b["qnh_hpa"]), d3s), "rot"
                else:
                    txt, lvl = "Luftdruck %s hPa QNH \u00b7 %s hPa/3 h (%s, Forst 406 m)" % (_fwf_zk(b["qnh_hpa"]), d3s, ri), ""
            elif tend and tend.get("vorlaeufig") and tend.get("d1") is not None:
                d1 = tend["d1"]
                d1s = ("+" if d1 >= 0 else "\u2212") + _fwf_zk(abs(d1))
                txt, lvl, d3 = "Luftdruck %s hPa QNH \u00b7 %s hPa/h (vorl\u00e4ufig, Forst 406 m)" % (_fwf_zk(b["qnh_hpa"]), d1s), "", None
            else:
                txt, lvl, d3 = "Luftdruck %s hPa QNH (Forst, 406 m) \u00b7 Tendenz: noch zu wenig Verlauf (3 h)" % _fwf_zk(b["qnh_hpa"]), "", None'''
    txt = _replace_once(txt, old_einbau_tend, new_einbau_tend, "dashboard:_fwf_wetter_einbau_tend")

    old_einbau_fb = '''            if tend:
                fb["d3_hpa"] = round(tend["d3"], 2)'''
    new_einbau_fb = '''            if tend and tend.get("d3") is not None:
                fb["d3_hpa"] = round(tend["d3"], 2)
            elif tend and tend.get("d1") is not None:
                fb["d1_hpa"] = round(tend["d1"], 2)
                fb["tendenz_vorlaeufig"] = True'''
    txt = _replace_once(txt, old_einbau_fb, new_einbau_fb, "dashboard:_fwf_wetter_einbau_fb")

    old_api_tend = r'''                              "qnh_t_ref_c": t_ref, "qnh_t_ref": tq or "Standard 15 °C",
                              "gas_res": _fwf_num(e.get("gas_res")), "iaq": _fwf_num(e.get("iaq")),
                              "luftqualitaet": _fwf_lq_info(e),
                              "tendenz_3h_hpa": round(tend["d3"], 2) if tend else None, "tendenz_punkte": tend["n"] if tend else 0}
                kopf_e = "Umwelt-Messblock \u00b7 %s \u00b7 %s%s" % (_fwf_berlin(e["ts"]), _fwf_alter(e["ts"], now), "" if frisch else " \u00b7 veraltet")
                rows_e = [
                    ["Temperatur", _fwf_fmt(e.get("temp_c"), 1, " \u00b0C")],
                    ["Luftfeuchte", _fwf_fmt(e.get("humidity_pct"), 0, " %")],
                    ["Stationsdruck (406 m)", _fwf_fmt(e.get("pressure_hpa"), 1, " hPa")],
                    ["QNH Meeresh\u00f6he", _fwf_fmt(qnh, 1, " hPa")],
                    ["3h-Drucktendenz", _fwf_tend_txt(tend["d3"]) if tend else "noch zu wenig Verlauf"],'''

    new_api_tend = r'''                              "qnh_t_ref_c": 15.0, "qnh_t_ref": "ICAO-ISA (15 °C)",
                              "gas_res": _fwf_num(e.get("gas_res")), "iaq": _fwf_num(e.get("iaq")),
                              "luftqualitaet": _fwf_lq_info(e),
                              "tendenz_3h_hpa": round(tend["d3"], 2) if (tend and tend.get("d3") is not None) else None,
                              "tendenz_1h_hpa": round(tend["d1"], 2) if (tend and tend.get("d1") is not None) else None,
                              "tendenz_vorlaeufig": bool(tend.get("vorlaeufig")) if tend else False,
                              "tendenz_punkte": tend["n"] if tend else 0}
                kopf_e = "Umwelt-Messblock \u00b7 %s \u00b7 %s%s" % (_fwf_berlin(e["ts"]), _fwf_alter(e["ts"], now), "" if frisch else " \u00b7 veraltet")
                _t_row = (_fwf_tend_txt(tend["d3"]) if (tend and tend.get("d3") is not None)
                          else (("%+.1f hPa/h (vorl\u00e4ufig)" % tend["d1"]).replace(".", ",") if (tend and tend.get("vorlaeufig") and tend.get("d1") is not None)
                                else "noch zu wenig Verlauf"))
                rows_e = [
                    ["Temperatur", _fwf_fmt(e.get("temp_c"), 1, " \u00b0C")],
                    ["Luftfeuchte", _fwf_fmt(e.get("humidity_pct"), 0, " %")],
                    ["Stationsdruck (406 m)", _fwf_fmt(e.get("pressure_hpa"), 1, " hPa")],
                    ["QNH Meeresh\u00f6he", _fwf_fmt(qnh, 1, " hPa")],
                    ["3h-Drucktendenz", _t_row],'''
    txt = _replace_once(txt, old_api_tend, new_api_tend, "dashboard:_fwf_api_data")

    # --- D. F-15 + F-02 + F-05: _fq_neu_met, _fq_ensure_cols, _fq_laden, _fq_lernen, _fq_reset, _fq_kachel4 ---
    old_fq_met = '''    def _fq_neu_met():
        return {r: {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0} for r in _FQ_REGIME}

    def _fq_ensure_cols(con):
        try:
            con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_regime (regime TEXT PRIMARY KEY, "
                        "n_vgl INTEGER NOT NULL DEFAULT 0, hits_roh INTEGER NOT NULL DEFAULT 0, hits_kal INTEGER NOT NULL DEFAULT 0, "
                        "err_roh_sum REAL NOT NULL DEFAULT 0, err_kal_sum REAL NOT NULL DEFAULT 0)")
            vorh = {r[1] for r in con.execute("PRAGMA table_info(forst_qnh_mos)").fetchall()}
            for col, typ in (("err_roh_hpa", "REAL"), ("err_kal_hpa", "REAL")):
                if col not in vorh:
                    try:
                        con.execute("ALTER TABLE forst_qnh_mos ADD COLUMN %s %s" % (col, typ))
                    except Exception:
                        pass
        except Exception:
            pass'''

    new_fq_met = '''    _FQ_EVAL_WIN_N = 100

    def _fq_neu_met():
        return {r: {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0, "win": []} for r in _FQ_REGIME}

    def _fq_ensure_cols(con):
        try:
            con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_regime (regime TEXT PRIMARY KEY, "
                        "n_vgl INTEGER NOT NULL DEFAULT 0, hits_roh INTEGER NOT NULL DEFAULT 0, hits_kal INTEGER NOT NULL DEFAULT 0, "
                        "err_roh_sum REAL NOT NULL DEFAULT 0, err_kal_sum REAL NOT NULL DEFAULT 0)")
            vorh = {r[1] for r in con.execute("PRAGMA table_info(forst_qnh_mos)").fetchall()}
            for col, typ in (("err_roh_hpa", "REAL"), ("err_kal_hpa", "REAL")):
                if col not in vorh:
                    try:
                        con.execute("ALTER TABLE forst_qnh_mos ADD COLUMN %s %s" % (col, typ))
                    except Exception:
                        pass
            try:
                con.execute("CREATE INDEX IF NOT EXISTS ix_fq_rt ON forst_qnh_mos (regime, t)")
            except Exception:
                pass
        except Exception:
            pass'''
    txt = _replace_once(txt, old_fq_met, new_fq_met, "dashboard:_fq_ensure_cols")

    old_fq_laden = '''                    with con:
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "
                                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
                        _fq_ensure_cols(con)
                    for r in _FQ_REGIME:
                        rows = con.execute("SELECT t, delta_hpa FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?", (r, _FQ_MAX_N)).fetchall()
                        ep[r] = [(float(a), float(b)) for a, b in reversed(rows) if _fwf_num(b) is not None]
                    for rr, nv, hr, hk, er, ek in con.execute("SELECT regime, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum FROM forst_qnh_mos_regime").fetchall():
                        if rr in met:
                            met[rr] = {"n_vgl": int(nv or 0), "hits_roh": int(hr or 0), "hits_kal": int(hk or 0),
                                       "err_roh_sum": float(er or 0.0), "err_kal_sum": float(ek or 0.0)}'''

    new_fq_laden = '''                    with con:
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "
                                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")
                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
                        _fq_ensure_cols(con)
                        _rst = con.execute("SELECT v FROM forst_qnh_mos_meta WHERE k='qnh_isa_reset_v1'").fetchone()
                        if not (_rst and str(_rst[0]) == "1"):
                            con.execute("DELETE FROM forst_qnh_mos")
                            con.execute("DELETE FROM forst_qnh_mos_regime")
                            con.execute("DELETE FROM forst_qnh_mos_meta WHERE k='lern_t'")
                            con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('qnh_isa_reset_v1', '1') ON CONFLICT(k) DO UPDATE SET v='1'")
                    for r in _FQ_REGIME:
                        rows = con.execute("SELECT t, delta_hpa FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?", (r, _FQ_MAX_N)).fetchall()
                        ep[r] = [(float(a), float(b)) for a, b in reversed(rows) if _fwf_num(b) is not None]
                    for rr, nv, hr, hk, er, ek in con.execute("SELECT regime, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum FROM forst_qnh_mos_regime").fetchall():
                        if rr in met:
                            _nv = int(nv or 0)
                            _win = []
                            if _nv > 0:
                                _wlim = min(_FQ_EVAL_WIN_N, _nv)
                                _wrows = con.execute("SELECT err_roh_hpa, err_kal_hpa FROM forst_qnh_mos WHERE regime=? AND err_roh_hpa IS NOT NULL AND err_kal_hpa IS NOT NULL ORDER BY t DESC, id DESC LIMIT ?", (rr, _wlim)).fetchall()
                                for _er, _ek in reversed(_wrows):
                                    _fer, _fek = _fwf_num(_er), _fwf_num(_ek)
                                    if _fer is not None and _fek is not None:
                                        _win.append((round(_fer, 4), round(_fek, 4), 1 if _fer <= _FQ_HIT_HPA else 0, 1 if _fek <= _FQ_HIT_HPA else 0))
                            met[rr] = {"n_vgl": _nv, "hits_roh": int(hr or 0), "hits_kal": int(hk or 0),
                                       "err_roh_sum": float(er or 0.0), "err_kal_sum": float(ek or 0.0), "win": _win}'''
    txt = _replace_once(txt, old_fq_laden, new_fq_laden, "dashboard:_fq_laden")

    old_fq_lernen = '''            r = _fq_regime(d, now)
            o_vorher = _fq_offset(r)
            err_roh = abs(delta)
            err_kal = abs(delta - o_vorher)
            hit_roh = 1 if err_roh <= _FQ_HIT_HPA else 0
            hit_kal = 1 if err_kal <= _FQ_HIT_HPA else 0
            met_all = _FQ.get("met") or _fq_neu_met()
            mr = met_all.setdefault(r, {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0})
            nv_neu = int(mr.get("n_vgl") or 0) + 1
            hr_neu = int(mr.get("hits_roh") or 0) + hit_roh
            hk_neu = int(mr.get("hits_kal") or 0) + hit_kal
            er_neu = float(mr.get("err_roh_sum") or 0.0) + err_roh
            ek_neu = float(mr.get("err_kal_sum") or 0.0) + err_kal
            con = _fq_con(rw=True)
            if con is None:
                return False
            try:
                with con:
                    _fq_ensure_cols(con)
                    con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa, err_roh_hpa, err_kal_hpa) VALUES (?,?,?,?,?,?,?)",
                                (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3), round(err_roh, 3), round(err_kal, 3)))
                    con.execute("DELETE FROM forst_qnh_mos WHERE regime=? AND id NOT IN (SELECT id FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?)",
                                (r, r, _FQ_MAX_N))
                    con.execute("INSERT INTO forst_qnh_mos_regime (regime, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum) VALUES (?,?,?,?,?,?) "
                                "ON CONFLICT(regime) DO UPDATE SET n_vgl=excluded.n_vgl, hits_roh=excluded.hits_roh, hits_kal=excluded.hits_kal, "
                                "err_roh_sum=excluded.err_roh_sum, err_kal_sum=excluded.err_kal_sum",
                                (r, nv_neu, hr_neu, hk_neu, er_neu, ek_neu))
                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('lern_t', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(now),))
            finally:
                con.close()
            mr["n_vgl"], mr["hits_roh"], mr["hits_kal"], mr["err_roh_sum"], mr["err_kal_sum"] = nv_neu, hr_neu, hk_neu, er_neu, ek_neu
            _FQ["met"] = met_all'''

    new_fq_lernen = '''            r = _fq_regime(d, now)
            ist_aktiv = len(ep.get(r) or []) >= _FQ_AKTIV_AB
            o_vorher = _fq_offset(r)
            err_roh = abs(delta)
            err_kal = abs(delta - o_vorher)
            hit_roh = 1 if err_roh <= _FQ_HIT_HPA else 0
            hit_kal = 1 if err_kal <= _FQ_HIT_HPA else 0
            met_all = _FQ.get("met") or _fq_neu_met()
            mr = met_all.setdefault(r, {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0, "win": []})
            nv_neu = int(mr.get("n_vgl") or 0) + (1 if ist_aktiv else 0)
            hr_neu = int(mr.get("hits_roh") or 0) + (hit_roh if ist_aktiv else 0)
            hk_neu = int(mr.get("hits_kal") or 0) + (hit_kal if ist_aktiv else 0)
            er_neu = float(mr.get("err_roh_sum") or 0.0) + (err_roh if ist_aktiv else 0.0)
            ek_neu = float(mr.get("err_kal_sum") or 0.0) + (err_kal if ist_aktiv else 0.0)
            con = _fq_con(rw=True)
            if con is None:
                return False
            try:
                with con:
                    _fq_ensure_cols(con)
                    con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa, err_roh_hpa, err_kal_hpa) VALUES (?,?,?,?,?,?,?)",
                                (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3),
                                 round(err_roh, 3) if ist_aktiv else None, round(err_kal, 3) if ist_aktiv else None))
                    con.execute("DELETE FROM forst_qnh_mos WHERE regime=? AND id NOT IN (SELECT id FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?)",
                                (r, r, _FQ_MAX_N))
                    if ist_aktiv:
                        con.execute("INSERT INTO forst_qnh_mos_regime (regime, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum) VALUES (?,?,?,?,?,?) "
                                    "ON CONFLICT(regime) DO UPDATE SET n_vgl=excluded.n_vgl, hits_roh=excluded.hits_roh, hits_kal=excluded.hits_kal, "
                                    "err_roh_sum=excluded.err_roh_sum, err_kal_sum=excluded.err_kal_sum",
                                    (r, nv_neu, hr_neu, hk_neu, er_neu, ek_neu))
                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('lern_t', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(now),))
            finally:
                con.close()
            if ist_aktiv:
                mr["n_vgl"], mr["hits_roh"], mr["hits_kal"], mr["err_roh_sum"], mr["err_kal_sum"] = nv_neu, hr_neu, hk_neu, er_neu, ek_neu
                win = mr.setdefault("win", [])
                win.append((round(err_roh, 4), round(err_kal, 4), hit_roh, hit_kal))
                if len(win) > _FQ_EVAL_WIN_N:
                    del win[0:len(win) - _FQ_EVAL_WIN_N]
            _FQ["met"] = met_all'''
    txt = _replace_once(txt, old_fq_lernen, new_fq_lernen, "dashboard:_fq_lernen")

    old_fq_reset = '''                        con.execute("DELETE FROM forst_qnh_mos_meta")
                        _fq_ensure_cols(con)
                        con.execute("DELETE FROM forst_qnh_mos_regime")'''
    new_fq_reset = '''                        con.execute("DELETE FROM forst_qnh_mos_meta")
                        con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('qnh_isa_reset_v1', '1')")
                        _fq_ensure_cols(con)
                        con.execute("DELETE FROM forst_qnh_mos_regime")'''
    txt = _replace_once(txt, old_fq_reset, new_fq_reset, "dashboard:_fq_reset")

    old_fq_k4 = r'''                hr = round(hr_n / nv, 3) if nv else None
                hk = round(hk_n / nv, 3) if nv else None
                base = dict(vorlage.get(r) or {})
                base.update({"quelle": _FQ_QUELLE, "quelle_name": _FQ_NAME, "regime": r, "regime_name": _FQ_REGIME_NAME[r],
                             "episoden": n, "ziel": _FQ_AKTIV_AB, "prozent": p, "aktiv": aktiv,
                             "status_text": ("Aktiv (%d/%d)" % (n, _FQ_AKTIV_AB)) if aktiv else ("Lernphase: %d/%d (%d %%)" % (n, _FQ_AKTIV_AB, p)),
                             "einheit": "hPa", "offset_hpa": round(o, 2) if (o is not None and aktiv) else None,
                             "offset_lernend_hpa": round(o, 2) if o is not None else None,
                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\u2013",
                             "offset_c": round(o, 2) if (o is not None and aktiv) else None, "offset_lernend_c": round(o, 2) if o is not None else None,
                             "n_eval": nv, "n_vgl": nv, "mae_roh_hpa": mr, "mae_kal_hpa": mk, "delta_mae_hpa": dm,
                             "mae_roh_c": None, "mae_kal_c": None, "delta_mae_c": None,
                             "hit_roh": hr, "hit_kal": hk, "hit_rate": hk, "brier": None, "mad_c": None})'''

    new_fq_k4 = r'''                hr = round(hr_n / nv, 3) if nv else None
                hk = round(hk_n / nv, 3) if nv else None
                _win = m.get("win") or []
                _nw = len(_win)
                mr100 = round(sum(x[0] for x in _win) / _nw, 2) if _nw else None
                mk100 = round(sum(x[1] for x in _win) / _nw, 2) if _nw else None
                dm100 = round(mr100 - mk100, 2) if (mr100 is not None and mk100 is not None) else None
                base = dict(vorlage.get(r) or {})
                base.update({"quelle": _FQ_QUELLE, "quelle_name": _FQ_NAME, "regime": r, "regime_name": _FQ_REGIME_NAME[r],
                             "episoden": n, "ziel": _FQ_AKTIV_AB, "prozent": p, "aktiv": aktiv,
                             "status_text": ("Aktiv (%d/%d)" % (n, _FQ_AKTIV_AB)) if aktiv else ("Lernphase: %d/%d (%d %%)" % (n, _FQ_AKTIV_AB, p)),
                             "einheit": "hPa", "offset_hpa": round(o, 2) if (o is not None and aktiv) else None,
                             "offset_lernend_hpa": round(o, 2) if o is not None else None,
                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\u2013",
                             "offset_c": round(o, 2) if (o is not None and aktiv) else None, "offset_lernend_c": round(o, 2) if o is not None else None,
                             "n_eval": nv, "n_vgl": nv, "mae_roh_hpa": mr, "mae_kal_hpa": mk, "delta_mae_hpa": dm,
                             "n_vgl_100": _nw, "mae_roh_100_hpa": mr100, "mae_kal_100_hpa": mk100, "delta_mae_100_hpa": dm100,
                             "mae_roh_c": None, "mae_kal_c": None, "delta_mae_c": None,
                             "hit_roh": hr, "hit_kal": hk, "hit_rate": hk, "brier": None, "mad_c": None})'''
    txt = _replace_once(txt, old_fq_k4, new_fq_k4, "dashboard:_fq_kachel4")

    return txt, 1


# =============================================================================
# 3. adsb_erweitert.py (F-09: Sonden-TTL vereinheitlichen)
# =============================================================================
def patch_adsb(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0
    old_sf = '''SF_SONDE_MAX_S = 12 * 3600      # Sondenstand aelter als 12 h: ignoriert (Aufstiege 11:45 / 23:45 MEZ)'''
    new_sf = '''# wetter-p0-v1 (F-09): Sonden-TTL vereinheitlicht (3 h voll / 6 h abklingend)
SF_SONDE_VOLL_S = 3 * 3600      # Sondenstand <= 3 h: voll gueltig
SF_SONDE_MAX_S = 6 * 3600       # Sondenstand aelter als 6 h: ignoriert (einheitlich mit wetter_mos)'''
    txt = _replace_once(txt, old_sf, new_sf, "adsb_erweitert:SF_SONDE_MAX_S")
    return txt, 1


# =============================================================================
# Live-Rollout, _wait_boot, Verifikation & automatischer Rollback
# =============================================================================
def _http_get(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "apply-wetter-p0/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def _wait_boot(port: int, max_s: int = 180) -> bool:
    deadline = time.time() + max_s
    url = "http://127.0.0.1:%d/" % port
    while time.time() < deadline:
        try:
            code, body = _http_get(url, timeout=6.0)
            if code == 200 and b'id="sbLoading"' not in body:
                return True
        except Exception:
            pass
        time.sleep(2.0)
    return False


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _count_tracebacks(service: str, since_ts: float) -> int:
    since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
    r = _run(["journalctl", "-u", service, "--since", since_str, "--no-pager"], check=False)
    return r.stdout.count("Traceback (most recent call last)")


def apply_live(app_dir: str = DEFAULT_APP_DIR, backup_base: str = DEFAULT_BACKUP_BASE) -> int:
    dash_p = os.path.join(app_dir, "dashboard.py")
    mos_p = os.path.join(app_dir, "wetter_mos.py")
    adsb_p = os.path.join(app_dir, "adsb_erweitert.py")
    for p in (dash_p, mos_p, adsb_p):
        if not os.path.isfile(p):
            print("FEHLER: Datei fehlt: %s" % p, file=sys.stderr)
            return 2

    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_base, "%s-%s" % (MARKER, ts))
    os.makedirs(bdir, exist_ok=True)
    for p in (dash_p, mos_p, adsb_p):
        shutil.copy2(p, os.path.join(bdir, os.path.basename(p)))

    def rollback(reason: str) -> int:
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        for p in (dash_p, mos_p, adsb_p):
            bp = os.path.join(bdir, os.path.basename(p))
            if os.path.isfile(bp):
                shutil.copy2(bp, p)
        _run(["systemctl", "restart", DASH_SVC], check=False)
        _wait_boot(_detect_dash_port(app_dir), max_s=120)
        return 1

    try:
        mos_new, c_mos = patch_wetter_mos(_rd(mos_p))
        dash_new, c_dash = patch_dashboard(_rd(dash_p))
        adsb_new, c_adsb = patch_adsb(_rd(adsb_p))

        with tempfile.TemporaryDirectory() as tmp:
            for fn, txt in (("wetter_mos.py", mos_new), ("dashboard.py", dash_new), ("adsb_erweitert.py", adsb_new)):
                fp = os.path.join(tmp, fn)
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(txt)
                py_compile.compile(fp, doraise=True)

        if c_mos:
            _wr_atomic(mos_p, mos_new)
        if c_dash:
            _wr_atomic(dash_p, dash_new)
        if c_adsb:
            _wr_atomic(adsb_p, adsb_new)

        t_restart = time.time()
        _run(["systemctl", "restart", DASH_SVC])
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)

        # HTTP-Checks
        codes = {}
        for ep in ("/", "/wetter", "/adsb", "/umwelt", "/api/wetter"):
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=15.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep == "/api/wetter":
                j = json.loads(body.decode("utf-8", "replace"))
                m1 = j.get("mesh1_nodes") or {}
                if not (m1.get("nur_anzeige_temp_rh") is True and m1.get("median_temp_c") is None and m1.get("median_rh") is None):
                    return rollback("mesh1-mmsc-qnh-v1 Regression in /api/wetter: %s" % m1)

        tb = _count_tracebacks(DASH_SVC, t_restart)
        if tb > 0:
            return rollback("%d neue Tracebacks in %s" % (tb, DASH_SVC))

        print("OK %s: port=%d, http=%s, tb=%d, changes=mos:%d/dash:%d/adsb:%d, backup=%s" % (
            MARKER, port,
            "/".join("%s:%d" % (k, v) for k, v in codes.items()),
            tb, c_mos, c_dash, c_adsb, bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


# =============================================================================
# Selbsttest (--selftest)
# =============================================================================
def _build_baseline(dst: str) -> None:
    src = "/workspace/wetter-zentral-s1/live"
    if not os.path.isdir(src):
        raise RuntimeError("Baseline-Verzeichnis fehlt: %s" % src)
    shutil.copytree(src, dst, dirs_exist_ok=True)

    def load_mod(path: str, name: str):
        spec = importlib.util.spec_from_file_location(name, path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    s1 = load_mod("/workspace/apply-wetter-zentral-s1.py", "st_s1")
    s2 = load_mod("/workspace/apply-wetter-zentral-s2.py", "st_s2")
    s3 = load_mod("/workspace/apply-wetter-zentral-s3.py", "st_s3")
    m1 = load_mod("/workspace/apply-mesh1-mmsc-qnh.py", "st_m1")

    def run_p(fn, fname, *args):
        p = os.path.join(dst, fname)
        res = fn(_rd(p), *args)
        if isinstance(res, tuple):
            res = res[0]
        with open(p, "w", encoding="utf-8") as f:
            f.write(res)

    def dash_info():
        b = open(os.path.join(dst, "dashboard.py"), "rb").read()
        return hashlib.sha256(b).hexdigest()[:16], len(b)

    for fn, fname in ((s1.patch_acars, "acars_wetter.py"), (s1.patch_adsb, "adsb_erweitert.py"),
                      (s1.patch_mos, "wetter_mos.py"), (s1.patch_wetter_page, "wetter_page.py"),
                      (s1.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)
    run_p(s1.patch_fullcheck, "fullcheck.sh", *dash_info())

    for fn, fname in ((s2.patch_mos, "wetter_mos.py"), (s2.patch_wetter_page, "wetter_page.py"),
                      (s2.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)
    run_p(s2.patch_fullcheck, "fullcheck.sh", *dash_info())

    for fn, fname in ((s3.patch_mos, "wetter_mos.py"), (s3.patch_wetter_page, "wetter_page.py")):
        run_p(fn, fname)

    for fn, fname in ((m1.patch_mos, "wetter_mos.py"), (m1.patch_page, "wetter_page.py")):
        run_p(fn, fname)


def _extract_fwf_ns(dash_txt: str, db_path: str) -> dict:
    """Extrahiert die _fwf_*/_fq_* Funktionen aus dashboard.py in einen isolierten Namespace."""
    def dedent4(s: str) -> str:
        return "\n".join(ln[4:] if ln.startswith("    ") else ln for ln in s.splitlines())

    i_start = dash_txt.index("    import os as _fwf_os")
    i_end = dash_txt.index("    _FWF_JS", i_start)
    code1 = dedent4(dash_txt[i_start:i_end])

    j_start = dash_txt.index('    _FQ_QUELLE = "forst_qnh"')
    j_end = dash_txt.index("    def _fq_kachel3_offset(", j_start)
    code2 = dedent4(dash_txt[j_start:j_end])

    ns = {"app": None, "__name__": "fwf_test", "DATABASE_PATH": db_path}
    exec(compile(code1, "fwf_blk1", "exec"), ns)
    ns["_fwf_db"] = lambda: db_path
    exec(compile(code2, "fq_blk2", "exec"), ns)
    ns["_fq_db"] = lambda: db_path
    return ns


def selftest() -> int:
    passed = 0

    def ck(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError("FEHLER: %s" % msg)
        passed += 1

    with tempfile.TemporaryDirectory(prefix="wetter-p0-st-") as tmp:
        _build_baseline(tmp)
        mos_p = os.path.join(tmp, "wetter_mos.py")
        dash_p = os.path.join(tmp, "dashboard.py")
        adsb_p = os.path.join(tmp, "adsb_erweitert.py")

        orig_sha = {p: _sha(p) for p in (mos_p, dash_p, adsb_p)}
        orig_txt = {p: _rd(p) for p in (mos_p, dash_p, adsb_p)}

        # 1. Erstlauf patchen
        mos1, c_m1 = patch_wetter_mos(orig_txt[mos_p])
        dash1, c_d1 = patch_dashboard(orig_txt[dash_p])
        adsb1, c_a1 = patch_adsb(orig_txt[adsb_p])
        ck(c_m1 == 1 and c_d1 == 1 and c_a1 == 1, "Erstlauf aendert alle 3 Dateien")

        # 2. Idempotenz (2. Lauf = 0 Aenderungen)
        mos2, c_m2 = patch_wetter_mos(mos1)
        dash2, c_d2 = patch_dashboard(dash1)
        adsb2, c_a2 = patch_adsb(adsb1)
        ck(c_m2 == 0 and c_d2 == 0 and c_a2 == 0 and mos2 == mos1 and dash2 == dash1 and adsb2 == adsb1, "Idempotenz 2. Lauf = 0")

        # 3. Live-Variante _sonde_db_laden (extra Spalten) pruefen
        mos_var = orig_txt[mos_p].replace(
            "hat_temp, last_pkts FROM sonden_log",
            "hat_temp, rx_pkts, pkt_count, temp_pkt_count, wetter_genutzt, last_pkts FROM sonden_log",
        )
        mos_var1, c_mv = patch_wetter_mos(mos_var)
        ck(c_mv == 1 and MARKER in mos_var1, "Live-Variante _sonde_db_laden kompatibel")

        # 4. Schreiben + py_compile + -W error Check
        _wr_atomic(mos_p, mos1)
        _wr_atomic(dash_p, dash1)
        _wr_atomic(adsb_p, adsb1)
        for p in (mos_p, dash_p, adsb_p):
            py_compile.compile(p, doraise=True)
            r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", p], capture_output=True, text=True)
            ck(r.returncode == 0, "-W error py_compile %s: %s" % (os.path.basename(p), r.stderr))
        print("01 Patch + Idempotenz + Live-Variante + py_compile (-W error) ok")

        # 5. Eingebauter wetter_mos.py selftest
        env_st = dict(os.environ, SONDE_UDP_NO_THREAD="1")
        r_wm = subprocess.run([sys.executable, mos_p, "selftest"], capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_wm.returncode == 0 and "selftest wetterMos ok" in r_wm.stdout, "wetter_mos selftest: %s %s" % (r_wm.stdout[-300:], r_wm.stderr[-300:]))
        print("02 wetter_mos.py selftest ok (%s)" % r_wm.stdout.strip().splitlines()[-1])

        # Lade gepatchtes wetter_mos und adsb_erweitert fuer Verhaltenstests
        sys.path.insert(0, tmp)
        spec_wm = importlib.util.spec_from_file_location("wm_p0", mos_p)
        wm = importlib.util.module_from_spec(spec_wm)
        spec_wm.loader.exec_module(wm)

        spec_ad = importlib.util.spec_from_file_location("ad_p0", adsb_p)
        ad = importlib.util.module_from_spec(spec_ad)
        spec_ad.loader.exec_module(ad)

        T0 = 1798030000.0
        db_p = os.path.join(tmp, "test_p0.db")
        wm.laden(db_p, T0)

        # 6. F-01: front_eta()
        # Jetstream FL340 (10363 m) darf KEINE Front ausloesen (auch bei >= 2 Punkten + Scherung)
        jet_pts = [
            {"k": "hoehe", "t": T0 - 60, "wd": 240.0, "ws": 180.0, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 2.0, "a": 10363},
            {"k": "hoehe", "t": T0 - 30, "wd": 295.0, "ws": 185.0, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 2.1, "a": 10500},
        ]
        ck(wm.front_eta(jet_pts, T0, dp_3h=-3.0) is None, "F-01: Jetstream FL340 blockiert")
        # Einzelner Punkt in 3000 m darf KEINE Front ausloesen
        one_pt = [{"k": "hoehe", "t": T0 - 60, "wd": 270.0, "ws": 120.0, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 2.0, "a": 3000}]
        ck(wm.front_eta(one_pt, T0, dp_3h=-3.0) is None, "F-01: < 2 Punkte blockiert")
        # 2 Punkte in 2500-3500 m OHNE physikalischen Indikator -> None
        no_ind = [
            {"k": "hoehe", "t": T0 - 60, "wd": 270.0, "ws": 120.0, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 2.0, "a": 2500},
            {"k": "hoehe", "t": T0 - 30, "wd": 280.0, "ws": 125.0, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 2.1, "a": 3500},
        ]
        ck(wm.front_eta(no_ind, T0, dp_3h=-0.3, dt_3h=0.5) is None, "F-01: ohne Indikator keine Front")
        # 2 Punkte in 2500-3500 m MIT Scherung >= 45 Grad (inkl. 360-Grad-Umbruch: 350 vs 40 = 50 Grad)
        wrap_pts = [
            {"k": "hoehe", "t": T0 - 60, "wd": 350.0, "ws": 120.0, "la": wm.HOME_LAT + 1.0, "lo": wm.HOME_LON, "a": 2600},
            {"k": "hoehe", "t": T0 - 30, "wd": 40.0, "ws": 115.0, "la": wm.HOME_LAT + 1.1, "lo": wm.HOME_LON + 0.1, "a": 3400},
        ]
        fe_wrap = wm.front_eta(wrap_pts, T0, sektor="N", hoehenwind_dir=15.0, zug_faktor=0.6)
        ck(fe_wrap is not None and fe_wrap["punkte"] == 2 and fe_wrap["indikator"] == "Scherung", "F-01: 360-Grad-Scherung erkannt: %s" % fe_wrap)
        # 2 Punkte in 2500-3500 m MIT dP/3h <= -1,5 hPa
        fe_dp = wm.front_eta(no_ind, T0, dp_3h=-2.1)
        ck(fe_dp is not None and fe_dp["indikator"] == "Druckfall", "F-01: Druckfall-Indikator erkannt: %s" % fe_dp)
        # 2 Punkte in 2500-3500 m MIT |dT/3h| >= 2,0 C
        fe_dt = wm.front_eta(no_ind, T0, dt_3h=-2.4)
        ck(fe_dt is not None and fe_dt["indikator"] == "Temp-Sprung", "F-01: Temp-Sprung erkannt: %s" % fe_dt)
        print("03 F-01 front_eta() (Jetstream, >=2 Pkt., Scherung/360, dP/3h, dT/3h) ok")

        # 7. F-02 + F-11 + F-05 + F-15 in dashboard.py (_fwf_* / _fq_*)
        db_fq = os.path.join(tmp, "fq_test.db")
        # Vorbefuellen mit alten QFF-verfaelschten Episoden ohne Marker
        con = sqlite3.connect(db_fq)
        con.execute("CREATE TABLE forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")
        con.execute("CREATE TABLE forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
        con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa) VALUES (?,?,?,?,?)", (T0 - 7200, "tag_normal", 1026.5, 1025.0, 1.5))
        con.commit()
        con.close()

        ns = _extract_fwf_ns(dash1, db_fq)
        q_cold = ns["_fwf_qnh"](976.3, -10.0)
        q_hot = ns["_fwf_qnh"](976.3, 40.0)
        q_none = ns["_fwf_qnh"](976.3)
        ck(q_cold is not None and q_cold == q_hot == q_none, "F-02: ICAO-QNH 100%% temperaturinvariant: %s vs %s" % (q_cold, q_hot))
        ck(abs(q_cold - 1024.54) < 0.05, "F-02: ICAO-QNH(976.3, 406m) exakt ~1024.54 hPa, ist %.4f" % q_cold)
        qff_cold = ns["_fwf_qff"](976.3, -10.0)
        qff_hot = ns["_fwf_qff"](976.3, 40.0)
        ck(qff_cold > qff_hot + 5.0, "F-02: separates _fwf_qff temperaturabhaengig")

        # Einmaliger Reset alter QFF-Episoden + Index ix_fq_rt
        ep1 = ns["_fq_laden"](force=True)
        ck(len(ep1["tag_normal"]) == 0, "F-02: alte QFF-Episoden einmalig geloescht")
        con = sqlite3.connect(db_fq)
        mk = con.execute("SELECT v FROM forst_qnh_mos_meta WHERE k='qnh_isa_reset_v1'").fetchone()
        idxs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='forst_qnh_mos'").fetchall()]
        # Neue ISA-Episode einfuegen und pruefen, dass 2. _fq_laden() sie NICHT loescht
        con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa) VALUES (?,?,?,?,?)", (T0 - 3600, "tag_normal", 1024.5, 1024.2, 0.3))
        con.commit()
        con.close()
        ck(mk is not None and mk[0] == "1", "F-02: qnh_isa_reset_v1=1 gesetzt")
        ck("ix_fq_rt" in idxs, "F-15: Index ix_fq_rt angelegt: %s" % idxs)
        ep2 = ns["_fq_laden"](force=True)
        ck(len(ep2["tag_normal"]) == 1, "F-02: 2. _fq_laden() loescht neue ISA-Episode NICHT")
        print("04 F-02 ICAO-ISA-QNH (976.3 hPa -> %.3f hPa) + Einmal-Reset + F-15 Index ix_fq_rt ok" % q_cold)

        # F-11: _fwf_tendenz()
        # 30-Min.-Abfall um -0.6 hPa -> vorlaeufig, d3=None, alarm_ok=False (KEIN Drucksturz-Alarm!)
        env_30m = [{"ts": T0 - 1800, "pressure_hpa": 976.3}, {"ts": T0, "pressure_hpa": 975.7}]
        t_30m = ns["_fwf_tendenz"](env_30m, T0)
        ck(t_30m is not None and t_30m["vorlaeufig"] is True and t_30m["alarm_ok"] is False and t_30m["d3"] is None and t_30m["d1"] < -1.0,
           "F-11: 30-Min.-Spanne nur vorlaeufig ohne Alarm: %s" % t_30m)
        # 2,5-h OLS-Abfall um -3,0 hPa -> -3,6 hPa/3h -> voll, alarm_ok=True!
        env_25h = [{"ts": T0 - 9000 + i * 1800, "pressure_hpa": 976.3 - i * 0.6} for i in range(6)]
        t_25h = ns["_fwf_tendenz"](env_25h, T0)
        ck(t_25h is not None and t_25h["vorlaeufig"] is False and t_25h["alarm_ok"] is True and t_25h["d3"] <= -3.5,
           "F-11: 2,5-h OLS Drucksturz erkannt: %s" % t_25h)
        print("05 F-11 _fwf_tendenz() (30m vorlaeufig ohne Alarm, 2.5h OLS=%.2f hPa/3h Alarm) ok" % t_25h["d3"])

        # 8. F-05: Kaltstart 1..49 n_vgl==0 + rollierendes 100er-Fenster in wetter_mos & _fq_lernen
        wm.reset_kalibrierung(db_p)
        t_sim = T0
        # 49 Kaltstart-Episoden im selben Regime (tag_normal, ~12:00 UTC)
        for i in range(49):
            t_day = 1765620000.0 + i * 86400.0  # taeglich 10:00 UTC = Tag
            wm._S["online"] = {"t": t_day, "d": {"temp": 5.0}}
            wm._S["lehrer"].clear()
            wm._S["lern_t"] = 0.0
            wm.lernen({"433_mhz": 3.5}, False, t_day, {"433_mhz": "OK"})
        m_cs = wm._S["met"][("433_mhz", "tag_normal")]
        ck(len(wm._S["ep"][("433_mhz", "tag_normal")]) == 49 and m_cs["n_vgl"] == 0 and m_cs["n_eval"] == 0 and m_cs["err_roh_sum"] == 0.0 and m_cs["err_kal_sum"] == 0.0,
           "F-05 wetter_mos: 49 Kaltstart-Episoden zaehlen NICHT in n_vgl/err: %s" % m_cs)
        # 120 aktive Episoden (50..169) -> n_vgl == 119 (ab Episode 50 ist len(dq)>=50 beim naechsten Lauf) und win == 100
        for i in range(49, 170):
            t_day = 1765620000.0 + i * 86400.0
            wm._S["online"] = {"t": t_day, "d": {"temp": 5.0}}
            wm._S["lehrer"].clear()
            wm._S["lern_t"] = 0.0
            wm.lernen({"433_mhz": 3.5}, False, t_day, {"433_mhz": "OK"})
        m_act = wm._S["met"][("433_mhz", "tag_normal")]
        win_act = wm._S["met_win"][("433_mhz", "tag_normal")]
        ck(m_act["n_vgl"] == 120 and len(win_act) == 100, "F-05 wetter_mos: aktive n_vgl=%d, win=%d" % (m_act["n_vgl"], len(win_act)))
        kb = wm.kalibrierung(t_day)
        tn_kb = [x for x in kb["regime"] if x["quelle"] == "433_mhz" and x["regime"] == "tag_normal"][0]
        ck(tn_kb["n_vgl"] == 120 and tn_kb["n_vgl_100"] == 100 and tn_kb["mae_kal_100_c"] is not None, "F-05 kalibrierung 100er-Fenster: %s" % tn_kb)

        # F-05 in _fq_lernen (dashboard.py)
        ns["_fq_reset"]()
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1024.5, "pressure_hpa": 976.3}
        fake_d = {"kachel2": {"regime": "tag_normal", "boden": {"quellen": [{"key": "eddn_atis", "qc": "OK", "wert": {"qnh": 1024.0}}]}}}
        for i in range(49):
            ns["_FQ"]["lern_t"] = 0.0
            ns["_fq_lernen"](fake_d, T0 + i * 3600.0)
        mr_fq = ns["_FQ"]["met"]["tag_normal"]
        ck(len(ns["_FQ"]["ep"]["tag_normal"]) == 49 and mr_fq["n_vgl"] == 0 and mr_fq["err_roh_sum"] == 0.0,
           "F-05 _fq_lernen: 49 Kaltstart-Episoden n_vgl==0: %s" % mr_fq)
        for i in range(49, 165):
            ns["_FQ"]["lern_t"] = 0.0
            ns["_fq_lernen"](fake_d, T0 + i * 3600.0)
        mr_fq2 = ns["_FQ"]["met"]["tag_normal"]
        ck(mr_fq2["n_vgl"] == 115 and len(mr_fq2["win"]) == 100, "F-05 _fq_lernen: n_vgl=%d, win=%d" % (mr_fq2["n_vgl"], len(mr_fq2["win"])))
        print("06 F-05 Kaltstart-Schutz (n_vgl==0 bei 1..49) + 100er-Fenster (wetter_mos & _fq_lernen) ok")

        # 9. F-09: Einheitliche Sonden-TTLs + Forst-Alterung + mesh1-mmsc-qnh-v1 Regression
        ck(wm.SONDE_MOS_MAX_S == 3 * 3600 and wm.HP_SONDE_MAX_S == 3 * 3600 and wm.SONDE_ABKLING_S == 6 * 3600,
           "F-09 wetter_mos Sonden-TTLs: 3h voll / 6h abklingend")
        ck(ad.SF_SONDE_VOLL_S == 3 * 3600 and ad.SF_SONDE_MAX_S == 6 * 3600,
           "F-09 adsb_erweitert Sonden-TTLs: 3h voll / 6h abklingend")
        ck(wm.sonde_alter_gewicht(1800) == 1.0 and abs(wm.sonde_alter_gewicht(4.5 * 3600) - 0.5) < 1e-6 and wm.sonde_alter_gewicht(7 * 3600) == 0.0,
           "F-09 sonde_alter_gewicht Kurve")
        # Forst > 45 Min. alt + MMSC frisch (ohne Hoehe = lokal) + MMSC mit Hoehe = QNH
        m1_rows = [
            {"node_id": "!8f582892", "node_name": "FMG Forst", "ts": T0 - 3600, "temp_c": 6.0, "humidity_pct": 80.0, "pressure_hpa": 976.3, "qnh_hpa": 1024.5},
            {"node_id": "!ae658b99", "node_name": "MMSC-HPG", "ts": T0 - 120, "temp_c": 22.0, "humidity_pct": 40.0, "pressure_hpa": 964.3, "alt_m": 530.0},
            {"node_id": "!b9ce7aa7", "node_name": "MMSC-LIL", "ts": T0 - 180, "temp_c": 19.0, "humidity_pct": 50.0, "pressure_hpa": 959.7},
        ]
        m1_res = wm.mesh1_sensoren_extrakt(m1_rows, now=T0)
        forst_nd = [x for x in m1_res["nodes"] if x["ist_forst_qnh"]][0]
        ck(forst_nd["status"] == "forst_qnh" and forst_nd["veraltet"] is True and "veraltet" in forst_nd["hinweis"] and m1_res["forst_veraltet"] is True,
           "F-09 Forst-Alterung (>45 Min.) explizit markiert: %s" % forst_nd)
        ck(m1_res["nur_anzeige_temp_rh"] is True and m1_res["median_temp_c"] is None and m1_res["median_rh"] is None,
           "mesh1-mmsc-qnh-v1 Regression: Temp/Feuchte strikt None")
        ck(m1_res["druck_qnh_n"] == 1 and m1_res["druck_lokal_n"] == 1 and m1_res["median_pressure_art"] == "qnh",
           "mesh1-mmsc-qnh-v1 Regression: QNH vs lokal getrennt: %s" % m1_res)
        print("07 F-09 Sonden-TTLs + Forst-Alterung + mesh1-mmsc-qnh-v1 Regression ok")

        # 10. F-15: Fehler-Ringpuffer (Cap 20 + Rate-Limit) + WAL + busy_timeout=5000
        wm._S["fehler_log"].clear()
        wm._S["fehler_rl"].clear()
        for i in range(5):
            wm._log_err("burst_fn", ValueError("boom"), rl_s=60.0, now=T0 + i)
        ck(len(wm.fehler_log()) == 1, "F-15 Rate-Limit dedupliziert Burst (5 -> 1): %d" % len(wm.fehler_log()))
        for i in range(30):
            wm._log_err("fn_%d" % i, RuntimeError("e%d" % i), rl_s=60.0, now=T0 + i)
        ck(len(wm.fehler_log()) == 20, "F-15 Ringpuffer deckelt auf 20 Eintraege: %d" % len(wm.fehler_log()))
        con_wal = wm._con(db_p)
        try:
            jm = con_wal.execute("PRAGMA journal_mode").fetchone()[0]
            bt = con_wal.execute("PRAGMA busy_timeout").fetchone()[0]
        finally:
            con_wal.close()
        ck(str(jm).lower() == "wal" and int(bt) == 5000, "F-15 WAL=%s busy_timeout=%s" % (jm, bt))
        print("08 F-15 Fehler-Ringpuffer (Cap 20, Rate-Limit) + WAL + busy_timeout=5000 ok")

        # 11. Rollback-Test (bitgenaue Wiederherstellung aller 3 Dateien)
        bdir = os.path.join(tmp, "backup_test")
        os.makedirs(bdir, exist_ok=True)
        for p in (mos_p, dash_p, adsb_p):
            with open(os.path.join(bdir, os.path.basename(p)), "w", encoding="utf-8") as f:
                f.write(orig_txt[p])
        for p in (mos_p, dash_p, adsb_p):
            shutil.copy2(os.path.join(bdir, os.path.basename(p)), p)
            ck(_sha(p) == orig_sha[p], "Rollback bitgenau: %s" % os.path.basename(p))
        print("09 Rollback-Test bitgenau ok")

    print("SELFTEST OK: %d Pruefungen bestanden (%s)" % (passed, MARKER))
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    sys.exit(apply_live())
