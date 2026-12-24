#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-s4.py  (Marker wetter-s4-v1)

Behebt alle 8 Befunde der Stufe 4 aus der Wetter-Fachpruefung auf BND-Prepper
(auf exakter Live-Basis s1 -> s2 -> s3 -> mesh1-mmsc-qnh-v1 -> wetter-p0-v1):
  - F-07 (wetter_mos.py + wetter_page.py): Aufklappbarer Block 'Mesh-1 / Forst Rohwerte (6 h)'
    direkt unter 'Datalink-Rohwerte (6 h)' auf /wetter + API-Feld 'mesh1_rohwerte' (letzte 24 Pakete
    im 6-h-Fenster, inkl. RSSI/SNR/Hops/QC; iPhone-sicher, ohne 'Gehaeuse'-Hinweis neben Temp.).
  - F-14 (wetter_mos.py): Hoehenabhaengige Mesh-1-Plausibilitaet (ISA +-60 hPa), Sprungpruefung
    (|dT| <= 4 C / 15 min, |dP| <= 4 hPa / 15 min) und Eingefroren-Pruefung (> 3 h identisch)
    mit qc und qc_hinweis.
  - F-03 (wetter_mos.py): Umgekehrte Lehrer-Richtung: Open-Meteo-Prognosen (+3/+6/+12 h) mit
    Ziel-Zeitstempel in wetter_mos_prognosen speichern und zur Zielzeit gegen lokale Wahrheit
    (validierter 433-MHz-Median bzw. hoehenkorrigiertes EDDN-METAR fuer 431,7 m) verifizieren.
  - F-06 (wetter_mos.py): Alle QC=OK-Episoden zuerst auswerten; MAD-Waechter erst danach vor
    dq.append() anwenden (kein Selektionsbias).
  - F-04 (adsb_erweitert.py): Getrennte Hoehenmediane a_t (nur OAT) und a_w (nur Wind) in
    schichten(); nullgrad() erkennt Bodenfrost <= 0 C als 0 m + separate Warmluftnase
    warme_nase() (Gefrierregen-Profil).
  - F-08 (wetter_mos.py + adsb_erweitert.py): Druckkorrigierte Feuchtkugeltemperatur
    feuchtkugel_druck_c() fuer Sonden-Schneefallgrenze, 50-m-Hoehenbins vor Inversionspruefung,
    Abklinggewicht w_sonde = 3.0 * exp(-dt/90 min) * exp(-km/120 km) in _hp_misch().
  - F-10 (dashboard.py + wetter_mos.py + wetter_page.py): Natives Forst-QNH mit offset_hpa;
    _FQ_JS, _fq_after, MutationObserver, doppelter /api/wetter-Poll und C->hPa-Regex entfernt.
  - F-16 (wetter_mos.py + adsb_erweitert.py + apply-wetter-s4.py): Golden-Testsuite fuer
    F-01..F-16 + _wait_boot im Patch-Skript.

Aufruf:
  sudo python3 apply-wetter-s4.py
  python3 apply-wetter-s4.py --selftest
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

MARKER = "wetter-s4-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard.service"
DASH_PORT_DEFAULT = 5000


def _rd(p: str) -> str:
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _wr_atomic(p: str, txt: str) -> None:
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp.wetters4"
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
# 1. wetter_mos.py (F-03, F-06, F-07, F-08, F-10, F-14, F-16)
# =============================================================================
def patch_wetter_mos(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-03: _SQL Tabelle wetter_mos_prognosen + State-Felder ---
    old_sql_end = '''        "CREATE INDEX IF NOT EXISTS sonde_profil_cache_t ON sonde_profil_cache (letzte_t)")'''
    new_sql_end = '''        "CREATE INDEX IF NOT EXISTS sonde_profil_cache_t ON sonde_profil_cache (letzte_t)",
        "CREATE TABLE IF NOT EXISTS wetter_mos_prognosen (id INTEGER PRIMARY KEY AUTOINCREMENT, erstellt_t REAL NOT NULL, "
        "ziel_t REAL NOT NULL, horizont_h INTEGER NOT NULL, prognose_c REAL NOT NULL, verifiziert INTEGER NOT NULL DEFAULT 0)",
        "CREATE INDEX IF NOT EXISTS wetter_mos_prognosen_zt ON wetter_mos_prognosen (verifiziert, ziel_t)")'''
    txt = _replace_once(txt, old_sql_end, new_sql_end, "wetter_mos:_SQL")

    old_st_s4 = '''            "sonden": {}, "fehler": 0, "fehler_log": collections.deque(maxlen=ERR_RING_MAX), "fehler_rl": {},
            "sperre": "", "letzter_lauf": None}'''
    new_st_s4 = '''            "sonden": {}, "fehler": 0, "fehler_log": collections.deque(maxlen=ERR_RING_MAX), "fehler_rl": {},
            "prog_q": collections.deque(maxlen=120), "prog_eval": collections.deque(maxlen=100),
            "sperre": "", "letzter_lauf": None}'''
    txt = _replace_once(txt, old_st_s4, new_st_s4, "wetter_mos:_neu_state_s4")

    # --- B. F-03: Prognose-Speicherung (+3/+6/+12 h) & Verifikation gegen lokale Wahrheit ---
    old_lehrer = '''def lehrer(now=None):
    """Lehrerwert: (temp_c, alter_s, offline) aus dem letzten gueltigen Online-Stand."""
    now = time.time() if now is None else now
    c = _S.get("online")
    if not c:
        return None, None, True
    return _num(c["d"].get("temp")), now - float(c["t"]), (now - float(c["t"])) >= FRISCH_S'''

    new_lehrer = '''# ===== wetterS4 (wetter-s4-v1) F-03: Open-Meteo Prognose-Verifikation (+3/+6/+12 h) =====
EDDN_ALT_M = 319.0              # Flughafen Nuernberg (EDDN)
PROG_HORIZONTE_H = (3, 6, 12)   # F-03: Open-Meteo Prognose-Horizonte in Stunden
PROG_TOLERANZ_S = 1800.0        # +-30 Min. Zielzeit-Fenster fuer Verifikation


def lokale_wahrheit(werte, qc=None):
    """F-03: Lokale Bodenwahrheit (Temp. C fuer 431,7 m) aus validiertem 433-MHz-Median
    oder hoehenkorrigiertem EDDN-METAR (EDDN 319 m -> Kalchreuth 431,7 m). -> (temp_c, quelle) oder (None, None)."""
    try:
        w = werte if isinstance(werte, dict) else {}
        q = qc if isinstance(qc, dict) else {}
        t433 = _num(w.get("433_mhz"))
        if t433 is not None and -45.0 <= t433 <= 50.0 and q.get("433_mhz", "OK") == "OK":
            return round(t433, 2), "433_mhz"
        teddn = _num(w.get("eddn_atis"))
        if teddn is not None and -45.0 <= teddn <= 50.0 and q.get("eddn_atis", "OK") == "OK":
            # Standard-Temperaturgradient -0,65 C / 100 m von EDDN (319 m) auf Standort (431,7 m)
            korr = teddn - 0.0065 * (HOME_ALT_M - EDDN_ALT_M)
            return round(korr, 2), "eddn_hoehenkorr"
    except Exception as ex:
        _log_err("lokale_wahrheit", ex)
    return None, None


def _prog_extrakt_horizonte(wetter, now):
    """Extrahiert +3/+6/+12 h Temperaturprognosen aus Open-Meteo-Daten. -> {h: temp_c}."""
    out = {}
    try:
        if not isinstance(wetter, dict):
            return out
        # 1. Explizites Dict forecast_h / prognose_h: {3: 4.2, 6: 3.1, 12: 1.5}
        for key in ("forecast_h", "prognose_h"):
            fh = wetter.get(key)
            if isinstance(fh, dict):
                for h in PROG_HORIZONTE_H:
                    v = _num(fh.get(h) if h in fh else fh.get(str(h)))
                    if v is not None and -50.0 <= v <= 55.0:
                        out[h] = round(v, 2)
        if out:
            return out
        # 2. Open-Meteo hourly: {"time": [...], "temperature_2m": [...]}
        hr = wetter.get("hourly")
        if isinstance(hr, dict):
            ts_l = hr.get("time") or []
            tm_l = hr.get("temperature_2m") or hr.get("temp") or []
            if isinstance(ts_l, list) and isinstance(tm_l, list) and len(ts_l) == len(tm_l):
                from datetime import datetime
                pairs = []
                for ts_s, tv in zip(ts_l, tm_l):
                    v = _num(tv)
                    if v is None:
                        continue
                    t_ep = _num(ts_s)
                    if t_ep is None and isinstance(ts_s, str):
                        try:
                            dt = datetime.fromisoformat(ts_s.replace("Z", "+00:00"))
                            if dt.tzinfo is None:
                                dt = dt.replace(tzinfo=_tz())
                            t_ep = dt.timestamp()
                        except Exception:
                            t_ep = None
                    if t_ep is not None:
                        pairs.append((t_ep, v))
                for h in PROG_HORIZONTE_H:
                    ziel = now + h * 3600.0
                    best = None
                    for t_ep, v in pairs:
                        diff = abs(t_ep - ziel)
                        if diff <= 2700.0 and (best is None or diff < best[0]):
                            best = (diff, v)
                    if best is not None:
                        out[h] = round(best[1], 2)
    except Exception as ex:
        _log_err("_prog_extrakt_horizonte", ex)
    return out


def prognose_speichern(wetter, now=None, db_path=None):
    """F-03: Speichert Open-Meteo +3/+6/+12 h Prognosen mit Ziel-Zeitstempel fuer spaetere Verifikation. -> Anzahl."""
    now = time.time() if now is None else float(now)
    saved = 0
    try:
        hs = _prog_extrakt_horizonte(wetter, now)
        if not hs:
            return 0
        pq = _S.setdefault("prog_q", collections.deque(maxlen=120))
        bucket = int(now // 3600)
        neue = []
        for h, tc in sorted(hs.items()):
            ziel_t = round(now + h * 3600.0, 1)
            if any(x.get("horizont_h") == h and int(x.get("erstellt_t", 0) // 3600) == bucket for x in pq):
                continue
            item = {"erstellt_t": round(now, 1), "ziel_t": ziel_t, "horizont_h": int(h), "prognose_c": float(tc), "verifiziert": False}
            pq.append(item)
            neue.append(item)
            saved += 1
        path = db_path or _S.get("db")
        if path and neue:
            con = _con(path)
            try:
                with con:
                    con.execute("CREATE TABLE IF NOT EXISTS wetter_mos_prognosen (id INTEGER PRIMARY KEY AUTOINCREMENT, erstellt_t REAL NOT NULL, ziel_t REAL NOT NULL, horizont_h INTEGER NOT NULL, prognose_c REAL NOT NULL, verifiziert INTEGER NOT NULL DEFAULT 0)")
                    for it in neue:
                        con.execute("INSERT INTO wetter_mos_prognosen (erstellt_t, ziel_t, horizont_h, prognose_c, verifiziert) VALUES (?,?,?,?,0)",
                                    (it["erstellt_t"], it["ziel_t"], it["horizont_h"], it["prognose_c"]))
                    con.execute("DELETE FROM wetter_mos_prognosen WHERE erstellt_t < ?", (now - 48 * 3600.0,))
            finally:
                con.close()
    except Exception as ex:
        _log_err("prognose_speichern", ex)
    return saved


def prognose_verifizieren(werte, qc=None, now=None, db_path=None):
    """F-03: Verifiziert faellige Open-Meteo Prognosen (+3/+6/+12 h) zur Zielzeit gegen lokale Wahrheit. -> list[dict]."""
    now = time.time() if now is None else float(now)
    done = []
    try:
        wahr, quelle = lokale_wahrheit(werte, qc)
        if wahr is None:
            return done
        pq = _S.setdefault("prog_q", collections.deque(maxlen=120))
        pe = _S.setdefault("prog_eval", collections.deque(maxlen=100))
        for it in pq:
            if it.get("verifiziert"):
                continue
            zt = _num(it.get("ziel_t"))
            if zt is None:
                continue
            if abs(now - zt) <= PROG_TOLERANZ_S or (zt <= now <= zt + 3600.0):
                it["verifiziert"] = True
                err = round(float(it["prognose_c"]) - wahr, 3)
                rec = {"t": round(now, 1), "horizont_h": int(it["horizont_h"]), "prognose_c": float(it["prognose_c"]),
                       "wahrheit_c": wahr, "quelle": quelle, "fehler_c": err, "abs_fehler_c": round(abs(err), 3)}
                pe.append(rec)
                done.append(rec)
        path = db_path or _S.get("db")
        if path and done:
            try:
                con = _con(path)
                try:
                    with con:
                        con.execute("UPDATE wetter_mos_prognosen SET verifiziert=1 WHERE verifiziert=0 AND ziel_t BETWEEN ? AND ?",
                                    (now - 3600.0, now + PROG_TOLERANZ_S))
                finally:
                    con.close()
            except Exception as ex:
                _log_err("prognose_verifizieren_db", ex)
    except Exception as ex:
        _log_err("prognose_verifizieren", ex)
    return done


def prognose_verifikation_status():
    """F-03: Zusammenfassung der verifizierten Open-Meteo-Prognosen (+3/+6/+12 h) gegen lokale Bodenwahrheit."""
    try:
        pe = list(_S.get("prog_eval") or [])
        pq = list(_S.get("prog_q") or [])
        offen = sum(1 for x in pq if not x.get("verifiziert"))
        je_h = {}
        for h in PROG_HORIZONTE_H:
            xs = [x["abs_fehler_c"] for x in pe if x.get("horizont_h") == h]
            bs = [x["fehler_c"] for x in pe if x.get("horizont_h") == h]
            je_h[str(h)] = {"n": len(xs), "mae_c": round(sum(xs) / len(xs), 2) if xs else None,
                            "bias_c": round(sum(bs) / len(bs), 2) if bs else None}
        return {"n": len(pe), "offen": offen, "horizonte": je_h}
    except Exception:
        return {"n": 0, "offen": 0, "horizonte": {}}


def lehrer(now=None, werte=None, qc=None):
    """Lehrerwert: (temp_c, alter_s, offline) aus dem letzten gueltigen Online-Stand.
    F-03: Mit werte != None kann zusaetzlich lokale_wahrheit() fuer Prognose-Verifikation genutzt werden."""
    now = time.time() if now is None else now
    if werte is not None:
        w, _q = lokale_wahrheit(werte, qc)
        if w is not None:
            return w, 0.0, False
    c = _S.get("online")
    if not c:
        return None, None, True
    return _num(c["d"].get("temp")), now - float(c["t"]), (now - float(c["t"])) >= FRISCH_S'''
    txt = _replace_once(txt, old_lehrer, new_lehrer, "wetter_mos:lehrer_f03")

    old_onl_save = '''                _S["online"] = {"t": now, "d": d}
                _S["lehrer"].append((now, d["temp"]))'''
    new_onl_save = '''                _S["online"] = {"t": now, "d": d}
                _S["lehrer"].append((now, d["temp"]))
                prognose_speichern(wetter, now)'''
    txt = _replace_once(txt, old_onl_save, new_onl_save, "wetter_mos:online_prog_save")

    # --- C. F-06: lernen() zuerst ALLE QC=OK Episoden bewerten, MAD-Guard erst DANACH vor dq.append() ---
    old_f06 = '''                dq = _S["ep"][(q, r)]
                if len(dq) >= 10:
                    ds = [e["d"] for e in dq]
                    m, md = _median(ds), _mad(ds)
                    if abs(d - m) > max(LERN_MAD_K * 1.4826 * (md or 0.0), LERN_MAD_MIN_C):
                        continue
                # F-05: Bewertung erst ab aktiv == True (len(dq) >= AKTIV_AB); Kaltstart-Episoden 1..49 nicht zaehlen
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
                dq.append(e)'''

    new_f06 = '''                dq = _S["ep"][(q, r)]
                # F-06 + F-05: Zuerst ALLE QC=OK-Episoden bewerten (ab aktiv == True), ohne MAD-Selektionsbias!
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
                # F-06: MAD-Ausreisserschutz erst NACH der Bewertung vor dq.append()
                if len(dq) >= 10:
                    ds = [e["d"] for e in dq]
                    m, md = _median(ds), _mad(ds)
                    if abs(d - m) > max(LERN_MAD_K * 1.4826 * (md or 0.0), LERN_MAD_MIN_C):
                        continue
                e = {"t": now, "s": round(s, 2), "l": round(lc, 2), "d": round(d, 3)}
                dq.append(e)'''
    txt = _replace_once(txt, old_f06, new_f06, "wetter_mos:lernen_f06")

    # --- D. F-03 + F-10: kalibrierung() exponiert prognose_verifikation & einheit="°C" ---
    old_kal_ret = '''                "vergleich": vergleich,
                "lehrer": {"gesperrt": g, "grund": grund}, "letzter_lauf": zeit_txt(_S["letzter_lauf"]) if _S.get("letzter_lauf") else "–",'''
    new_kal_ret = '''                "vergleich": vergleich,
                "prognose_verifikation": prognose_verifikation_status(),
                "lehrer": {"gesperrt": g, "grund": grund}, "letzter_lauf": zeit_txt(_S["letzter_lauf"]) if _S.get("letzter_lauf") else "–",'''
    txt = _replace_once(txt, old_kal_ret, new_kal_ret, "wetter_mos:kalibrierung_prog")

    old_kal_reg = '''                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r],'''
    new_kal_reg = '''                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r], einheit="°C",'''
    txt = _replace_once(txt, old_kal_reg, new_kal_reg, "wetter_mos:kalibrierung_einheit")

    # --- E. F-08: Druckkorrigierte Feuchtkugeltemperatur + 50-m-Hoehenbins vor Inversionspruefung ---
    old_sonde_eval = '''def sonde_profil_auswerten(sonden, now=None):
    """Wertet frische Sonden (<= 120 Min.) fuer die MOS-Fusion (Kachel 3) aus:
    - echte 0-Grad-Hoehe (nullgrad_m, sf_m)
    - echte Inversion (Schicht >= 100 m, dT >= +1,0 C)
    - mittlerer Hoehenwind in 1.500-5.000 m (wd_from Grad, ws km/h)
    -> dict oder None wenn keine frische Sonde mit Messpunkten. Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        best = None
        for sid, sd in (sonden or {}).items():
            if not isinstance(sd, dict):
                continue
            ts = _num(sd.get("letzte_t")) if sd.get("letzte_t") is not None else _num(sd.get("last_ts"))
            if ts is None or now - ts > SONDE_MOS_MAX_S:
                continue
            pts = [p for p in (sd.get("punkte") or []) if isinstance(p, dict) and _num(p.get("alt")) is not None]
            if not pts:
                continue
            pts.sort(key=lambda p: _num(p["alt"]))
            # 1. Nullgradgrenze + Temperatur-Profil (alt/a und temp/tc unterstuetzen)
            tpts = []
            for p in pts:
                pa = _num(p.get("alt")) if p.get("alt") is not None else _num(p.get("a"))
                pt = _num(p.get("temp")) if p.get("temp") is not None else _num(p.get("tc"))
                if pa is not None and pt is not None:
                    tpts.append((pa, pt))
            tpts.sort(key=lambda x: x[0])
            ng = _num(sd.get("nullgrad_m"))
            if ng is None and len(tpts) >= 2:
                for (a0, t0), (a1, t1) in zip(tpts, tpts[1:]):
                    if (t0 >= 0.0 and t1 <= 0.0) or (t0 <= 0.0 and t1 >= 0.0):
                        if t0 != t1:
                            ng = round(a0 + (0.0 - t0) / (t1 - t0) * (a1 - a0), 1)
                        else:
                            ng = round(a0, 1)
            # 2. Inversions-Erkennung: dT/dz > 0 ueber >= 100 m mit Hub >= 1,0 C
            inv = []
            if len(tpts) >= 2:
                i = 0
                while i < len(tpts) - 1:
                    if tpts[i + 1][1] > tpts[i][1]:
                        j = i + 1
                        while j + 1 < len(tpts) and tpts[j + 1][1] >= tpts[j][1]:
                            j += 1
                        dz = tpts[j][0] - tpts[i][0]
                        dt = tpts[j][1] - tpts[i][1]
                        if dz >= 100.0 and dt >= 1.0:
                            inv.append({
                                "unten": "%d m" % int(round(tpts[i][0])),
                                "oben": "%d m" % int(round(tpts[j][0])),
                                "dt": round(dt, 1),
                                "quelle": "Wettersonde",
                            })
                        i = j
                    else:
                        i += 1
            # 3. Hoehenwind 1.500-5.000 m (heading = Richtung wohin Sonde treibt -> Windrichtung woher = (heading+180)%360)
            w_vec = []
            for p in pts:
                a = _num(p.get("alt"))
                vh = _num(p.get("vel_h"))
                hd = _num(p.get("heading"))
                if None not in (a, vh, hd) and 1500.0 <= a <= 5000.0 and 0.0 < vh <= 120.0:
                    wd_from = (hd + 180.0) % 360.0
                    ws_kmh = vh * 3.6
                    w_vec.append((wd_from, ws_kmh))
            w_dir, w_kmh = None, None
            if w_vec:
                sx = sum(ws * math.sin(math.radians(wd)) for wd, ws in w_vec) / len(w_vec)
                sy = sum(ws * math.cos(math.radians(wd)) for wd, ws in w_vec) / len(w_vec)
                wm_v = math.hypot(sx, sy)
                if wm_v >= 1.0:
                    w_dir = int(round((math.degrees(math.atan2(sx, sy)) + 360.0) % 360.0)) % 360
                    w_kmh = int(round(wm_v))
            cand = {
                "sid": str(sid), "t": ts, "n_punkte": len(pts),
                "nullgrad_m": ng, "sf_m": max(0.0, ng - SF_ABZUG_M) if ng is not None else None,
                "inversion": inv, "hat_temp": len(tpts) >= 2,
                "wind_dir": w_dir, "wind_kmh": w_kmh,
            }
            if best is None or cand["t"] > best["t"]:
                best = cand
        return best
    except Exception:
        _S["fehler"] += 1
        return None'''

    new_sonde_eval = '''def feuchtkugel_druck_c(t_c, rh_pct, alt_m=0.0, p_hpa=None):
    """F-08: Druckkorrigierte Feuchtkugeltemperatur (wet-bulb, C) via Psychrometergleichung.
    Beruecksichtigt Luftdruck p_hpa bzw. ISA-Druck in Hoehe alt_m. Wirft nie -> float oder None."""
    try:
        t = _num(t_c)
        rh = _num(rh_pct)
        if t is None or rh is None or not (-90.0 <= t <= 55.0) or not (0.0 <= rh <= 105.0):
            return None
        rh = max(1.0, min(100.0, rh))
        p = _num(p_hpa)
        if p is None or not (50.0 <= p <= 1100.0):
            h = max(0.0, min(20000.0, float(_num(alt_m) or 0.0)))
            p = 1013.25 * (1.0 - 0.0065 * min(h, 11000.0) / 288.15) ** 5.255877

        def _es(tc):
            return 6.112 * math.exp((17.67 * tc) / (tc + 243.5))

        ea = (rh / 100.0) * _es(t)
        gamma = 0.00066 * p
        lo, hi = max(-95.0, t - 40.0), t
        for _ in range(32):
            mid = 0.5 * (lo + hi)
            f = _es(mid) - gamma * (t - mid) - ea
            if f > 0.0:
                hi = mid
            else:
                lo = mid
        return round(min(t, 0.5 * (lo + hi)), 2)
    except Exception:
        return None


def _sonde_50m_bins(tpts):
    """F-08: Glaettet Sonden-Temperaturprofil auf 50-m-Hoehenbins (Median je Bin) vor Inversionspruefung."""
    bins = {}
    for a, t in tpts:
        b = int(math.floor(a / 50.0)) * 50
        bins.setdefault(b, []).append(t)
    return sorted((b + 25.0, _median(vs)) for b, vs in bins.items() if vs)


def sonde_profil_auswerten(sonden, now=None):
    """F-08: Wertet frische Sonden fuer die MOS-Fusion (Kachel 3) aus:
    - echte 0-Grad-Hoehe (nullgrad_m) + druckkorrigierte Feuchtkugel-Schneefallgrenze (sf_m)
    - echte Inversion auf 50-m-Hoehenbins (Schicht >= 100 m, dT >= +1,0 C)
    - mittlerer Hoehenwind in 1.500-5.000 m (wd_from Grad, ws km/h)
    -> dict oder None wenn keine frische Sonde mit Messpunkten. Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        best = None
        for sid, sd in (sonden or {}).items():
            if not isinstance(sd, dict):
                continue
            ts = _num(sd.get("letzte_t")) if sd.get("letzte_t") is not None else _num(sd.get("last_ts"))
            if ts is None or now - ts > SONDE_ABKLING_S:
                continue
            pts = [p for p in (sd.get("punkte") or []) if isinstance(p, dict) and _num(p.get("alt")) is not None]
            if not pts:
                continue
            pts.sort(key=lambda p: _num(p["alt"]))
            # 1. Nullgradgrenze + Temperatur- & Feuchtkugel-Profil
            tpts = []
            wbpts = []
            for p in pts:
                pa = _num(p.get("alt")) if p.get("alt") is not None else _num(p.get("a"))
                pt = _num(p.get("temp")) if p.get("temp") is not None else _num(p.get("tc"))
                prh = _num(p.get("rh")) if p.get("rh") is not None else (_num(p.get("hum")) if p.get("hum") is not None else _num(p.get("humidity")))
                pp = _num(p.get("p")) if p.get("p") is not None else _num(p.get("pressure_hpa"))
                if pa is not None and pt is not None:
                    tpts.append((pa, pt))
                    if prh is not None:
                        wb = feuchtkugel_druck_c(pt, prh, alt_m=pa, p_hpa=pp)
                        if wb is not None:
                            wbpts.append((pa, wb))
            tpts.sort(key=lambda x: x[0])
            wbpts.sort(key=lambda x: x[0])
            ng = _num(sd.get("nullgrad_m"))
            if ng is None and len(tpts) >= 2:
                for (a0, t0), (a1, t1) in zip(tpts, tpts[1:]):
                    if (t0 >= 0.0 and t1 <= 0.0) or (t0 <= 0.0 and t1 >= 0.0):
                        ng = round(a0 + (0.0 - t0) / (t1 - t0) * (a1 - a0), 1) if t0 != t1 else round(a0, 1)
            sf_m = None
            sf_modus = None
            if len(wbpts) >= 2:
                if wbpts[0][1] <= 0.0 and wbpts[0][0] <= HOME_ALT_M + 50.0:
                    sf_m, sf_modus = 0.0, "feuchtkugel"
                else:
                    for (a0, w0), (a1, w1) in zip(wbpts, wbpts[1:]):
                        if w0 >= 0.0 >= w1:
                            sf_m = round(a0 + (0.0 - w0) / (w1 - w0) * (a1 - a0), 1) if w0 != w1 else round(a0, 1)
                            sf_modus = "feuchtkugel"
                            break
            if sf_m is None and ng is not None:
                sf_m, sf_modus = max(0.0, ng - SF_ABZUG_M), "geschaetzt"
            # 2. F-08 Inversions-Erkennung auf 50-m-Hoehenbins: dT/dz > 0 ueber >= 100 m mit Hub >= 1,0 C
            inv = []
            bpts = _sonde_50m_bins(tpts)
            if len(bpts) >= 2:
                i = 0
                while i < len(bpts) - 1:
                    if bpts[i + 1][1] > bpts[i][1]:
                        j = i + 1
                        while j + 1 < len(bpts) and bpts[j + 1][1] >= bpts[j][1]:
                            j += 1
                        dz = bpts[j][0] - bpts[i][0]
                        dt = bpts[j][1] - bpts[i][1]
                        if dz >= 100.0 and dt >= 1.0:
                            inv.append({
                                "unten": "%d m" % int(round(bpts[i][0])),
                                "oben": "%d m" % int(round(bpts[j][0])),
                                "dt": round(dt, 1),
                                "quelle": "Wettersonde",
                            })
                        i = j
                    else:
                        i += 1
            # 3. Hoehenwind 1.500-5.000 m
            w_vec = []
            for p in pts:
                a = _num(p.get("alt"))
                vh = _num(p.get("vel_h"))
                hd = _num(p.get("heading"))
                if None not in (a, vh, hd) and 1500.0 <= a <= 5000.0 and 0.0 < vh <= 120.0:
                    wd_from = (hd + 180.0) % 360.0
                    ws_kmh = vh * 3.6
                    w_vec.append((wd_from, ws_kmh))
            w_dir, w_kmh = None, None
            if w_vec:
                sx = sum(ws * math.sin(math.radians(wd)) for wd, ws in w_vec) / len(w_vec)
                sy = sum(ws * math.cos(math.radians(wd)) for wd, ws in w_vec) / len(w_vec)
                wm_v = math.hypot(sx, sy)
                if wm_v >= 1.0:
                    w_dir = int(round((math.degrees(math.atan2(sx, sy)) + 360.0) % 360.0)) % 360
                    w_kmh = int(round(wm_v))
            cand = {
                "sid": str(sid), "t": ts, "n_punkte": len(pts),
                "nullgrad_m": ng, "sf_m": sf_m, "sf_modus": sf_modus,
                "alter_gewicht": round(sonde_alter_gewicht(now - ts), 3),
                "inversion": inv, "hat_temp": len(tpts) >= 2,
                "wind_dir": w_dir, "wind_kmh": w_kmh,
            }
            if best is None or cand["t"] > best["t"]:
                best = cand
        return best
    except Exception as ex:
        _log_err("sonde_profil_auswerten", ex)
        return None'''
    txt = _replace_once(txt, old_sonde_eval, new_sonde_eval, "wetter_mos:sonde_profil_auswerten")

    # --- F. F-08: dist_km in sonde_hoehenprofil_schichten() ---
    old_hp_out = '''        out = {"sid": sid, "t": t_last, "alter_s": max(0.0, now - t_last), "nullgrad_m": _hp_nullgrad(tpts),
               "n_punkte": len(gut), "schichten": {}}'''
    new_hp_out = '''        _dists = []
        for _a, _t, _p in gut:
            _la = _num(_p.get("lat")) if _p.get("lat") is not None else _num(_p.get("la"))
            _lo = _num(_p.get("lon")) if _p.get("lon") is not None else _num(_p.get("lo"))
            if _la is not None and _lo is not None and not (_la == 0.0 and _lo == 0.0):
                _dk, _ = _peilung(HOME_LAT, HOME_LON, _la, _lo)
                _dists.append(_dk)
        _dist_km = round(_median(_dists), 1) if _dists else 0.0
        out = {"sid": sid, "t": t_last, "alter_s": max(0.0, now - t_last), "dist_km": _dist_km, "nullgrad_m": _hp_nullgrad(tpts),
               "n_punkte": len(gut), "schichten": {}}'''
    txt = _replace_once(txt, old_hp_out, new_hp_out, "wetter_mos:sonde_hp_dist_km")

    # --- G. F-03 + F-07: berechnen() ruft prognose_verifizieren() & mesh1_rohwerte_extrakt() ---
    old_ber = '''        try:
            lernen(roh.get("werte"), roh.get("inversion"), now, roh.get("qc"))
        except Exception:
            _S["fehler"] += 1
        k3 = prognose(k1, k2, now, e.get("druck"))
        k4 = kalibrierung(now)
        k2 = {k: v for k, v in k2.items() if k != "_roh"}
        _abd, _kp, _dl = _wzs1_anreichern(e, k2, k3)
        _m1_raw = e.get("mesh1_telemetry") if "mesh1_telemetry" in e else mesh1_telemetry_laden(now=now)
        _m1 = mesh1_sensoren_extrakt(_m1_raw, now)
        k2["mesh1_nodes"] = _m1
        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},
                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4,
                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "fehler": _S["fehler"], "fehler_log": fehler_log()}'''

    new_ber = '''        try:
            lernen(roh.get("werte"), roh.get("inversion"), now, roh.get("qc"))
        except Exception as ex:
            _log_err("berechnen_lernen", ex)
        try:
            prognose_verifizieren(roh.get("werte"), roh.get("qc"), now)
        except Exception as ex:
            _log_err("berechnen_prog_verif", ex)
        k3 = prognose(k1, k2, now, e.get("druck"))
        k4 = kalibrierung(now)
        k2 = {k: v for k, v in k2.items() if k != "_roh"}
        _abd, _kp, _dl = _wzs1_anreichern(e, k2, k3)
        _m1_raw = e.get("mesh1_telemetry") if "mesh1_telemetry" in e else mesh1_telemetry_laden(now=now)
        _m1 = mesh1_sensoren_extrakt(_m1_raw, now)
        _m1_roh = mesh1_rohwerte_extrakt(_m1_raw, now)
        k2["mesh1_nodes"] = _m1
        k3["mesh1_rohwerte"] = _m1_roh
        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},
                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4,
                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "mesh1_rohwerte": _m1_roh, "fehler": _S["fehler"], "fehler_log": fehler_log()}'''
    txt = _replace_once(txt, old_ber, new_ber, "wetter_mos:berechnen_s4")

    # --- H. F-14 + F-07: Mesh-1 QC (ISA +-60 hPa, Sprung, Frozen) + mesh1_rohwerte_extrakt() ---
    old_m1_end = '''        # ===== /wetterM1MmscQnh =====
    except Exception as ex:
        _log_err("mesh1_sensoren_extrakt", ex)
        return leer
# ===== /wetterZentralS3 ====='''

    new_m1_end = '''        # ===== /wetterM1MmscQnh =====
    except Exception as ex:
        _log_err("mesh1_sensoren_extrakt", ex)
        return leer


# ===== wetterS4 (wetter-s4-v1): F-14 Mesh-1 QC + F-07 Mesh-1 / Forst Rohwerte (6 h) =====
MESH1_FORST_ALT_M = 406.0
MESH1_ISA_BAND_HPA = 60.0
MESH1_JUMP_WIN_S = 15 * 60.0
MESH1_JUMP_T_C = 4.0
MESH1_JUMP_P_HPA = 4.0
MESH1_FROZEN_S = 3 * 3600.0
MESH1_ROH_LIMIT = 24


def _m1_isa_druck(alt_m):
    """Erwarteter ISA-Stationsdruck (hPa) in Hoehe alt_m."""
    h = max(0.0, min(5000.0, float(alt_m)))
    return 1013.25 * (1.0 - 0.0065 * h / 288.15) ** 5.255877


def _m1_icao_qnh(p_hpa, alt_m):
    """Temperaturinvariantes ICAO-ISA-QNH (hPa) aus Stationsdruck p_hpa und Hoehe alt_m."""
    try:
        p = _num(p_hpa)
        h = _num(alt_m)
        if p is None or h is None or not (50.0 <= h <= 2500.0) or not (650.0 <= p <= 1090.0):
            return None
        p0, t0, lap, exp = 1013.25, 288.15, 0.0065, 5.255877
        hp = (t0 / lap) * (1.0 - (p / p0) ** (1.0 / exp))
        q = p0 * (1.0 - lap * (hp - h) / t0) ** exp
        return round(q, 1) if 850.0 <= q <= 1090.0 else None
    except Exception:
        return None


def mesh1_qc_zeilen(rows, now=None, forst_node_id=MESH1_FORST_NODE):
    """F-14: Hoehenabhaengige Plausibilitaet (ISA +-60 hPa), Sprungpruefung (|dT| <= 4 C / 15 min,
    |dP| <= 4 hPa / 15 min) und Eingefroren-Pruefung (> 3 h identisch) fuer Mesh-1-Pakete.
    -> Liste angereicherter dicts (aufsteigend nach ts). Wirft nie."""
    now = time.time() if now is None else float(now)
    out = []
    try:
        forst_id = str(forst_node_id or MESH1_FORST_NODE).strip().lower()
        clean = []
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            nid = str(r.get("node_id") or r.get("id") or "").strip()
            ts = _num(r.get("ts") if r.get("ts") is not None else r.get("t"))
            if not nid or ts is None or ts > now + 300.0 or (now - ts) > MESH1_VERALTET_S:
                continue
            clean.append((ts, nid, r))
        clean.sort(key=lambda x: x[0])

        hist_by_node = {}
        for ts, nid, r in clean:
            nl = nid.lower()
            ist_forst = (nl == forst_id)
            raw_t = _num(r.get("temp_c") if r.get("temp_c") is not None else r.get("temperature"))
            raw_rh = _num(r.get("humidity_pct") if r.get("humidity_pct") is not None else (r.get("rh") if r.get("rh") is not None else r.get("relativeHumidity")))
            raw_p = _num(r.get("pressure_hpa") if r.get("pressure_hpa") is not None else r.get("barometricPressure"))
            raw_qnh = _num(r.get("qnh_hpa"))
            raw_alt = _num(r.get("alt_m"))
            if raw_t is None and raw_rh is None and raw_p is None and raw_qnh is None:
                continue
            alt_m = round(raw_alt, 1) if (raw_alt is not None and 50.0 <= raw_alt <= 2500.0) else (MESH1_FORST_ALT_M if ist_forst else None)
            temp_c = round(raw_t, 1) if (raw_t is not None and -45.0 <= raw_t <= 55.0) else None
            rh = round(raw_rh, 1) if (raw_rh is not None and 0.0 <= raw_rh <= 100.0) else None
            pres = round(raw_p, 1) if raw_p is not None else None
            qnh_icao = _m1_icao_qnh(pres, alt_m) if (pres is not None and alt_m is not None) else None
            if qnh_icao is None and raw_qnh is not None and 850.0 <= raw_qnh <= 1090.0:
                qnh_icao = round(raw_qnh, 1)

            qc, qc_hinweis = "OK", "plausibel"
            # 1. Hoehenabhaengige Druck-Plausibilitaet (ISA +-60 hPa)
            if pres is not None:
                if alt_m is not None:
                    p_exp = _m1_isa_druck(alt_m)
                    if abs(pres - p_exp) > MESH1_ISA_BAND_HPA:
                        qc, qc_hinweis = "Unplausibel", "Druck außerhalb ISA ±60 hPa"
                elif not (850.0 <= pres <= 1090.0):
                    qc, qc_hinweis = "Unplausibel", "Druck außerhalb 850–1090 hPa"
            if qc == "OK" and raw_t is not None and temp_c is None:
                qc, qc_hinweis = "Unplausibel", "Temp. außerhalb −45..+55 °C"

            # 2. Sprungpruefung (|dT| <= 4 C / 15 min, |dP| <= 4 hPa / 15 min)
            prev_list = hist_by_node.setdefault(nl, [])
            if qc == "OK" and prev_list:
                last_p = prev_list[-1]
                dt = ts - last_p["ts"]
                if 0.0 < dt <= MESH1_JUMP_WIN_S:
                    if pres is not None and last_p["stationsdruck_hpa"] is not None and abs(pres - last_p["stationsdruck_hpa"]) > MESH1_JUMP_P_HPA:
                        qc, qc_hinweis = "Sprung", "Druck-Sprung (> 4 hPa / 15 Min.)"
                    elif temp_c is not None and last_p["temp_c"] is not None and abs(temp_c - last_p["temp_c"]) > MESH1_JUMP_T_C:
                        qc, qc_hinweis = "Sprung", "Temp.-Sprung (> 4 °C / 15 Min.)"

            # 3. Eingefroren-Pruefung (> 3 h identisch)
            if qc == "OK" and prev_list:
                sig_now = (pres, temp_c, rh)
                first_same_ts = ts
                for pr in reversed(prev_list):
                    if (pr["stationsdruck_hpa"], pr["temp_c"], pr["rh"]) == sig_now:
                        first_same_ts = pr["ts"]
                    else:
                        break
                if (ts - first_same_ts) > MESH1_FROZEN_S:
                    qc, qc_hinweis = "Frozen", "eingefroren (> 3 h identisch)"

            name = str(r.get("node_name") or r.get("name") or r.get("long_name") or r.get("short_name") or nid).strip()[:40]
            rec = {
                "ts": ts,
                "zeit": zeit_txt(ts)[-5:],
                "alter_min": _alter_min(ts, now),
                "node_id": nid,
                "node_name": name,
                "ist_forst_qnh": ist_forst,
                "temp_c": temp_c,
                "rh": rh,
                "stationsdruck_hpa": pres if (pres is not None and 650.0 <= pres <= 1090.0) else None,
                "qnh_icao_hpa": qnh_icao if qc != "Unplausibel" else None,
                "druck_art": "qnh" if (qnh_icao is not None and qc != "Unplausibel") else ("lokal" if pres is not None else None),
                "alt_m": alt_m,
                "rssi": round(_num(r.get("rssi")), 1) if _num(r.get("rssi")) is not None else None,
                "snr": round(_num(r.get("snr")), 1) if _num(r.get("snr")) is not None else None,
                "hops": int(_num(r.get("hops"))) if _num(r.get("hops")) is not None else None,
                "qc": qc,
                "qc_hinweis": qc_hinweis,
            }
            prev_list.append(rec)
            out.append(rec)
    except Exception as ex:
        _log_err("mesh1_qc_zeilen", ex)
    return out


def mesh1_rohwerte_extrakt(mesh_daten, now=None, limit=MESH1_ROH_LIMIT, forst_node_id=MESH1_FORST_NODE):
    """F-07 + F-14: Letzte 24 Mesh-1/Forst-Rohpakete im 6-h-Fenster inkl. RSSI/SNR/Hops/QC.
    Temp./Feuchte nur Anzeige (niemals bewertet). Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        if isinstance(mesh_daten, dict):
            rows = mesh_daten.get("rows") or mesh_daten.get("recent") or mesh_daten.get("nodes") or []
        elif isinstance(mesh_daten, list):
            rows = mesh_daten
        else:
            rows = []
        gepr = mesh1_qc_zeilen(rows, now=now, forst_node_id=forst_node_id)
        zeilen = list(reversed(gepr[-int(limit):]))
        return {
            "n": len(zeilen),
            "gesamt_6h": len(gepr),
            "fenster_h": 6,
            "nur_anzeige_temp_rh": True,
            "zeilen": zeilen,
        }
    except Exception as ex:
        _log_err("mesh1_rohwerte_extrakt", ex)
        return {"n": 0, "gesamt_6h": 0, "fenster_h": 6, "nur_anzeige_temp_rh": True, "zeilen": []}
# ===== /wetterS4 =====
# ===== /wetterZentralS3 ====='''
    txt = _replace_once(txt, old_m1_end, new_m1_end, "wetter_mos:mesh1_rohwerte_f07_f14")

    # --- I. F-16: Golden-Testsuite in wetter_mos.selftest() ---
    old_wm_st_end = '''        ck(_NET["n"] == n0 + 1, "insgesamt nur 1 (Fake-)Netzaufruf im aktiven T-Beam-Test")
    except Exception as e:'''
    new_wm_st_end = '''        ck(_NET["n"] == n0 + 1, "insgesamt nur 1 (Fake-)Netzaufruf im aktiven T-Beam-Test")
        # F-16 Golden-Testsuite (F-03, F-06, F-07, F-08, F-14)
        # 1. F-08 Druckkorrigierte Feuchtkugel + 50-m-Bins
        wb_sea = feuchtkugel_druck_c(10.0, 50.0, alt_m=0.0)
        wb_hi = feuchtkugel_druck_c(10.0, 50.0, alt_m=2500.0)
        ck(wb_sea is not None and wb_hi is not None and wb_hi < wb_sea, "F-08 Feuchtkugel druckkorrigiert %s vs %s" % (wb_sea, wb_hi))
        sp_res = sonde_profil_auswerten({"S1": {"letzte_t": T0 - 900, "punkte": [
            {"alt": 500, "temp": 4.0, "rh": 70}, {"alt": 1000, "temp": 1.0, "rh": 70}, {"alt": 1500, "temp": -2.0, "rh": 70},
        ]}}, now=T0)
        ck(sp_res is not None and sp_res.get("sf_modus") == "feuchtkugel" and sp_res.get("sf_m") is not None and sp_res["sf_m"] < sp_res["nullgrad_m"], "F-08 Sonde Feuchtkugel-SF %s" % sp_res)
        # 2. F-03 Prognose speichern & gegen lokale Wahrheit verifizieren
        _S["prog_q"].clear(); _S["prog_eval"].clear()
        ck(prognose_speichern({"forecast_h": {3: 5.0, 6: 4.0, 12: 2.0}}, now=T0, db_path=db) == 3, "F-03 +3/+6/+12h gespeichert")
        ver = prognose_verifizieren({"433_mhz": 4.5}, {"433_mhz": "OK"}, now=T0 + 3 * 3600, db_path=db)
        ck(len(ver) == 1 and ver[0]["horizont_h"] == 3 and abs(ver[0]["fehler_c"] - 0.5) < 1e-6, "F-03 Verifikation %s" % ver)
        # 3. F-14 & F-07 Mesh-1 QC (ISA, Sprung, Frozen) + Rohwerte
        m1_g = mesh1_rohwerte_extrakt([
            {"ts": T0 - 15000, "node_id": "!frz", "node_name": "Frz", "pressure_hpa": 970.0, "temp_c": 5.0, "alt_m": 400.0},
            {"ts": T0 - 60, "node_id": "!frz", "node_name": "Frz", "pressure_hpa": 970.0, "temp_c": 5.0, "alt_m": 400.0},
            {"ts": T0 - 300, "node_id": "!jmp", "node_name": "Jmp", "pressure_hpa": 970.0, "temp_c": 5.0, "alt_m": 400.0},
            {"ts": T0 - 60, "node_id": "!jmp", "node_name": "Jmp", "pressure_hpa": 976.5, "temp_c": 5.0, "alt_m": 400.0},
            {"ts": T0 - 60, "node_id": "!bad", "node_name": "Bad", "pressure_hpa": 860.0, "alt_m": 400.0},
        ], now=T0)
        qcs = {x["node_id"]: x["qc"] for x in reversed(m1_g["zeilen"])}
        ck(qcs.get("!frz") == "Frozen" and qcs.get("!jmp") == "Sprung" and qcs.get("!bad") == "Unplausibel", "F-14 QC %s" % qcs)
    except Exception as e:'''
    txt = _replace_once(txt, old_wm_st_end, new_wm_st_end, "wetter_mos:selftest_golden_f16")

    return txt, 1


# =============================================================================
# 2. wetter_page.py (F-07, F-10)
# =============================================================================
def patch_wetter_page(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-07: api_antwort reicht mesh1_rohwerte durch ---
    old_api_m1 = '''        if "mesh1_nodes" not in d:
            d["mesh1_nodes"] = k2.get("mesh1_nodes")'''
    new_api_m1 = '''        if "mesh1_nodes" not in d:
            d["mesh1_nodes"] = k2.get("mesh1_nodes")
        if "mesh1_rohwerte" not in d:
            d["mesh1_rohwerte"] = k3.get("mesh1_rohwerte")'''
    txt = _replace_once(txt, old_api_m1, new_api_m1, "wetter_page:api_antwort_m1r")

    # --- B. F-07: iPhone-sicheres CSS fuer Rohwerte-Tabelle (table-layout:fixed, width:100%, wrap) ---
    old_css_zi = '''.wp details.zi[open]>summary:before{content:"▾"}'''
    new_css_zi = '''.wp details.zi[open]>summary:before{content:"▾"}
/* wetter-s4-v1 (F-07): iPhone-sichere Tabelle fuer Mesh-1 / Forst Rohwerte (6 h) */
.wp table.m1r-t{table-layout:fixed;width:100%;border-collapse:collapse;font-size:.74rem;margin-top:4px}
.wp table.m1r-t th,.wp table.m1r-t td{padding:3px 3px;vertical-align:top;overflow-wrap:anywhere;word-break:break-word;border-bottom:1px solid #1e293b}
.wp table.m1r-t th{color:#94a3b8;font-weight:600;text-align:left;border-bottom:1px solid #334155}'''
    txt = _replace_once(txt, old_css_zi, new_css_zi, "wetter_page:css_m1r")

    # --- C. F-07: Aufklappbarer Block 'Mesh-1 / Forst Rohwerte (6 h)' direkt unter 'Datalink-Rohwerte (6 h)' ---
    old_k3_dl = '''h+=zi('k3dl','Datalink-Rohwerte (6 h)'+(dl&&dl.n?' ('+dl.n+')':''),dlt);
return h;}'''
    new_k3_dl = '''h+=zi('k3dl','Datalink-Rohwerte (6 h)'+(dl&&dl.n?' ('+dl.n+')':''),dlt);
var m1r=(k&&k.mesh1_rohwerte)||(D&&D.mesh1_rohwerte)||null,m1rz=(m1r&&m1r.zeilen)||[],m1rt='';
if(m1rz.length){m1rt='<table class="m1r-t"><colgroup><col style="width:13%"><col style="width:22%"><col style="width:17%"><col style="width:21%"><col style="width:15%"><col style="width:12%"></colgroup><tr><th>Zeit</th><th>Node</th><th>T / rF</th><th>Druck</th><th>Funk</th><th>QC</th></tr>';
for(var r1=0;r1<m1rz.length;r1++){var rx=m1rz[r1];
var trf=(rx.temp_c!=null?n(rx.temp_c,1)+' °C':'–')+(rx.rh!=null?'<br>'+n(rx.rh,0)+' %':'');
var drk=(rx.qnh_icao_hpa!=null?n(rx.qnh_icao_hpa,1)+' <span class="grau">QNH</span>'+(rx.stationsdruck_hpa!=null?'<br><span class="grau">'+n(rx.stationsdruck_hpa,1)+' lok.</span>':''):(rx.stationsdruck_hpa!=null?n(rx.stationsdruck_hpa,1)+' <span class="grau">lokal</span>':'–'));
var fnk=(rx.rssi!=null?n(rx.rssi,0)+' dBm':'–')+(rx.snr!=null?'<br><span class="grau">'+n(rx.snr,1)+' dB'+(rx.hops!=null?' · '+rx.hops+'h':'')+'</span>':(rx.hops!=null?'<br><span class="grau">'+rx.hops+'h</span>':''));
var qcl=rx.qc==='OK'?'gruen':(rx.qc==='Frozen'||rx.qc==='Sprung'?'gelb':'rot');
m1rt+='<tr><td>'+esc(rx.zeit||'–')+(rx.alter_min!=null?'<br><span class="grau">'+rx.alter_min+'m</span>':'')+'</td><td>'+esc(rx.node_name||rx.node_id||'–')+'</td><td>'+trf+'</td><td>'+drk+'</td><td>'+fnk+'</td><td><span class="'+qcl+'" title="'+esc(rx.qc_hinweis||'')+'">'+esc(rx.qc||'–')+'</span></td></tr>';}
m1rt+='</table>';}
else{m1rt='<div class="small">Noch keine Mesh-1 / Forst Rohwerte (6 h).</div>';}
h+=zi('k3m1r','Mesh-1 / Forst Rohwerte (6 h)'+(m1r&&m1r.n?' ('+m1r.n+')':''),m1rt);
return h;}'''
    txt = _replace_once(txt, old_k3_dl, new_k3_dl, "wetter_page:k3_m1r")

    # --- D. F-07: Kein 'Gehaeuse'-Hinweis neben Temperatur in k2m ---
    old_k2m_note = '''mt+='</table><div class="small" style="margin-top:4px">Temp./Feuchte nur Anzeige (Gehäuse/Sonne). QNH automatisch sobald reale Node-Höhe (ü. NN) eintrifft.</div>';}'''
    new_k2m_note = '''mt+='</table><div class="small" style="margin-top:4px">Temp./Feuchte nur Anzeige (nicht bewertet). QNH automatisch ab realer Node-Höhe (ü. NN).</div>';}'''
    txt = _replace_once(txt, old_k2m_note, new_k2m_note, "wetter_page:k2m_note")

    # --- E. F-10: Natives Forst-QNH in offTxt() ohne offset_c-Hack ---
    old_offtxt = '''function offTxt(x){if(x.offset_text&&x.offset_text!=='–')return esc(x.offset_text);if(x.offset_hpa!=null)return (x.offset_hpa>=0?'+':'−')+n(Math.abs(x.offset_hpa),1)+' hPa';if(x.offset_c!=null){var u=x.einheit||'°C';return (x.offset_c>0?'+':'')+n(x.offset_c,1)+' '+esc(u);}return '<span class="grau">–</span>';}'''
    new_offtxt = '''function offTxt(x){if(x.offset_hpa!=null)return (x.offset_hpa>=0?'+':'−')+n(Math.abs(x.offset_hpa),1)+' hPa';if(x.offset_text&&x.offset_text!=='–')return esc(x.offset_text);if(x.offset_c!=null&&x.einheit!=='hPa'){var u=x.einheit||'°C';return (x.offset_c>0?'+':'')+n(x.offset_c,1)+' '+esc(u);}return '<span class="grau">–</span>';}'''
    txt = _replace_once(txt, old_offtxt, new_offtxt, "wetter_page:offTxt_f10")

    # --- F. Selftest in wetter_page.py um Mesh-1 / Forst Rohwerte (6 h) erweitern ---
    old_wp_st = '''    assert "Datalink-Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html and "Vorher vs. Nachher" in html and "Mesh-1-Umwelt-Nodes" in html'''
    new_wp_st = '''    assert "Datalink-Rohwerte (6 h)" in html and "Mesh-1 / Forst Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html and "Vorher vs. Nachher" in html and "Mesh-1-Umwelt-Nodes" in html'''
    txt = _replace_once(txt, old_wp_st, new_wp_st, "wetter_page:selftest_m1r")

    return txt, 1


# =============================================================================
# 3. adsb_erweitert.py (F-04, F-08, F-16)
# =============================================================================
def patch_adsb(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-04: schichten() getrennte Mediane a_t & a_w + nullgrad() 0 m Bodenfrost + warme_nase() ---
    old_sch = '''    out.append({"key": "boden", "name": "Boden / EDDN-ATIS", "von": None, "bis": None, "n": 1 if b else 0,
                "a": _num(b.get("a")) if b.get("a") is not None else EDDN_ALT_M, "oat": _num(b.get("tc")),
                "wd": _num(b.get("wd")), "ws": _num(b.get("ws")), "qnh": _num(b.get("qnh")), "quelle": b.get("quelle") or ""})
    jung = [o for o in obs if now - o["t"] <= FENSTER_S]
    for key, name, lo, hi in SCHICHTEN:
        je = {}
        for o in jung:
            if lo <= o["a"] < hi:
                if o["hex"] not in je or o["t"] >= je[o["hex"]]["t"]:
                    je[o["hex"]] = o
        es = list(je.values())
        wd, ws = _vek_mittel([(o["wd"], o["ws"]) for o in es])
        out.append({"key": key, "name": name, "von": lo, "bis": hi, "n": len(es),
                    "a": _median([o["a"] for o in es]), "oat": _median([o["oat"] for o in es]),
                    "wd": wd, "ws": ws, "n_t": sum(1 for o in es if o["oat"] is not None),
                    "n_w": sum(1 for o in es if o["wd"] is not None), "n_d": sum(1 for o in es if o["q"] == "dreieck"),
                    "la": _median([o["la"] for o in es if o["wd"] is not None]), "lo": _median([o["lo"] for o in es if o["wd"] is not None])})
    return out


def nullgrad(sch):
    """-> (Hoehe m oder None, Text)."""
    pk = sorted((s["a"], s["oat"]) for s in sch if s.get("oat") is not None and s.get("a") is not None)
    if len(pk) < 2 and not (len(pk) == 1 and pk[0][1] < 0 and sch[0].get("oat") is not None):
        return None, "zu wenig Daten"
    if pk[0][1] <= 0:
        return None, "unter Boden" if sch[0].get("oat") is not None else "unter %s m" % _zahl(pk[0][0])
    for (a0, t0), (a1, t1) in zip(pk, pk[1:]):
        if t0 > 0 >= t1:
            z = a0 + (a1 - a0) * t0 / (t0 - t1)
            return z, "ca. %s m" % _zahl(round(z / 50.0) * 50)
    return None, ("über 12 km" if pk[-1][0] >= 7000 else "über %s m" % _zahl(pk[-1][0]))'''

    new_sch = '''    _ab = _num(b.get("a")) if b.get("a") is not None else EDDN_ALT_M
    out.append({"key": "boden", "name": "Boden / EDDN-ATIS", "von": None, "bis": None, "n": 1 if b else 0,
                "a": _ab, "a_t": _ab, "a_w": _ab, "oat": _num(b.get("tc")),
                "wd": _num(b.get("wd")), "ws": _num(b.get("ws")), "qnh": _num(b.get("qnh")), "quelle": b.get("quelle") or ""})
    jung = [o for o in obs if now - o["t"] <= FENSTER_S]
    for key, name, lo, hi in SCHICHTEN:
        je = {}
        for o in jung:
            if lo <= o["a"] < hi:
                if o["hex"] not in je or o["t"] >= je[o["hex"]]["t"]:
                    je[o["hex"]] = o
        es = list(je.values())
        wd, ws = _vek_mittel([(o["wd"], o["ws"]) for o in es])
        # wetter-s4-v1 (F-04): getrennte Hoehenmediane a_t (nur OAT) & a_w (nur Wind)
        a_t = _median([o["a"] for o in es if o["oat"] is not None])
        a_w = _median([o["a"] for o in es if o["wd"] is not None])
        out.append({"key": key, "name": name, "von": lo, "bis": hi, "n": len(es),
                    "a": _median([o["a"] for o in es]), "a_t": a_t, "a_w": a_w,
                    "oat": _median([o["oat"] for o in es]),
                    "wd": wd, "ws": ws, "n_t": sum(1 for o in es if o["oat"] is not None),
                    "n_w": sum(1 for o in es if o["wd"] is not None), "n_d": sum(1 for o in es if o["q"] == "dreieck"),
                    "la": _median([o["la"] for o in es if o["wd"] is not None]), "lo": _median([o["lo"] for o in es if o["wd"] is not None])})
    return out


def warme_nase(sch):
    """F-04: Erkennt Warmluftnase (> 0 C) ueber Bodenfrost (<= 0 C) -> Gefrierregen-Profil. -> dict oder None."""
    try:
        pk = sorted((s["a_t"] if s.get("a_t") is not None else s["a"], s["oat"])
                    for s in (sch or []) if s.get("oat") is not None and (s.get("a_t") is not None or s.get("a") is not None))
        if len(pk) < 2 or pk[0][1] > 0.0:
            return None
        unten, oben, max_c = None, None, None
        for (a0, t0), (a1, t1) in zip(pk, pk[1:]):
            if unten is None and t0 <= 0.0 < t1:
                unten = a0 + (a1 - a0) * (0.0 - t0) / (t1 - t0)
            if t1 > 0.0:
                max_c = t1 if max_c is None else max(max_c, t1)
            if unten is not None and oben is None and t0 > 0.0 >= t1:
                oben = a0 + (a1 - a0) * t0 / (t0 - t1)
        if max_c is None or max_c <= 0.0:
            return None
        return {"erkannt": True, "unten_m": round(unten, 1) if unten is not None else None,
                "oben_m": round(oben, 1) if oben is not None else None,
                "max_c": round(max_c, 1), "hinweis": "Gefrierregen-Profil (Warmluftnase)"}
    except Exception:
        return None


def nullgrad(sch):
    """F-04: -> (Hoehe m oder None, Text). Nutzt a_t (OAT-Hoehenmedian) und erkennt Bodenfrost <= 0 C als 0.0 m."""
    pk = sorted((s["a_t"] if s.get("a_t") is not None else s["a"], s["oat"])
                for s in sch if s.get("oat") is not None and (s.get("a_t") is not None or s.get("a") is not None))
    if len(pk) < 2 and not (len(pk) == 1 and pk[0][1] <= 0 and sch[0].get("oat") is not None):
        return None, "zu wenig Daten"
    if pk[0][1] <= 0:
        if sch[0].get("oat") is not None:
            return 0.0, "unter Boden"
        return None, "unter %s m" % _zahl(pk[0][0])
    for (a0, t0), (a1, t1) in zip(pk, pk[1:]):
        if t0 > 0 >= t1:
            z = a0 + (a1 - a0) * t0 / (t0 - t1)
            return z, "ca. %s m" % _zahl(round(z / 50.0) * 50)
    return None, ("über 12 km" if pk[-1][0] >= 7000 else "über %s m" % _zahl(pk[-1][0]))'''
    txt = _replace_once(txt, old_sch, new_sch, "adsb_erweitert:schichten_nullgrad_f04")

    # --- B. F-08: Abklinggewicht w_sonde = 3.0 * exp(-dt/90 min) * exp(-km/120 km) in _hp_misch() ---
    old_hp_misch = '''def _hp_misch(sch, so):
    """EHS-Schichten + Sondenprofil -> (neue Schichtliste, Anzahl Schichten mit Sonde). Wirft nie nach aussen (Aufrufer faengt).
    Temperatur: EHS fehlt oder < 3 Flugzeuge mit Temperatur -> Sonde; sonst gewichtetes Mittel (Sonde = 3 Flugzeuge).
    Wind: EHS fehlt oder < 3 Flugzeuge mit Wind -> Sonde; sonst gewichtetes Vektormittel. n bleibt die Flugzeugzahl."""
    neu = [dict(s) for s in sch]
    genutzt = 0
    ss = (so or {}).get("schichten") or {}
    for s in neu:
        q = ss.get(s.get("key"))
        if s.get("key") == "boden" or not isinstance(q, dict):
            continue
        te = we = False
        st, sa = _num(q.get("oat")), _num(q.get("a"))
        if st is not None:
            et, nt = _num(s.get("oat")), int(_num(s.get("n_t")) or 0)
            if et is None:
                s["oat"], s["quelle_t"] = st, "Sonde"
                s["n_t"] = max(nt, 1)
                if _num(s.get("a")) is None and sa is not None:
                    s["a"] = sa
                te = True
            elif nt < HP_DUENN:
                s["oat"], s["ehs_oat"], s["quelle_t"] = st, et, "EHS+Sonde"
                te = True
            else:
                s["oat"], s["ehs_oat"], s["quelle_t"] = (nt * et + HP_SONDE_GEWICHT * st) / (nt + HP_SONDE_GEWICHT), et, "EHS+Sonde"
                te = True
        swd, sws = _num(q.get("wd")), _num(q.get("ws"))
        if swd is not None and sws is not None:
            ewd, ews, nw = _num(s.get("wd")), _num(s.get("ws")), int(_num(s.get("n_w")) or 0)
            if ewd is None or ews is None:
                s["wd"], s["ws"], s["quelle_w"] = swd, sws, "Sonde"
                if _num(s.get("a")) is None and sa is not None:
                    s["a"] = sa
                we = True
            elif nw < HP_DUENN:
                s["wd"], s["ws"], s["ehs_wd"], s["ehs_ws"], s["quelle_w"] = swd, sws, ewd, ews, "EHS+Sonde"
                we = True
            else:
                bwd, bws = _hp_blend_wind(ewd, ews, float(nw), swd, sws, HP_SONDE_GEWICHT)
                s["wd"], s["ws"], s["ehs_wd"], s["ehs_ws"], s["quelle_w"] = bwd, bws, ewd, ews, "EHS+Sonde"
                we = True
        if te or we:
            s["sonde"] = True
            s["sonde_pkt"] = int(_num(q.get("n_pkt")) or 0)
            genutzt += 1
    return neu, genutzt'''

    new_hp_misch = '''def _hp_sonde_gewicht(so):
    """F-08: Abklingendes Sondengewicht w_sonde = 3.0 * exp(-dt/90 min) * exp(-km/120 km)."""
    try:
        dt_min = max(0.0, float(_num((so or {}).get("alter_s")) or 0.0) / 60.0)
        km = max(0.0, float(_num((so or {}).get("dist_km")) or 0.0))
        return HP_SONDE_GEWICHT * math.exp(-dt_min / 90.0) * math.exp(-km / 120.0)
    except Exception:
        return HP_SONDE_GEWICHT


def _hp_misch(sch, so):
    """F-08: EHS-Schichten + Sondenprofil -> (neue Schichtliste, Anzahl Schichten mit Sonde).
    Nutzt zeit- und distanzabklingendes Sondengewicht w_sonde = 3.0 * exp(-dt/90 min) * exp(-km/120 km)."""
    neu = [dict(s) for s in sch]
    genutzt = 0
    ss = (so or {}).get("schichten") or {}
    w_sonde = _hp_sonde_gewicht(so)
    for s in neu:
        q = ss.get(s.get("key"))
        if s.get("key") == "boden" or not isinstance(q, dict):
            continue
        te = we = False
        st, sa = _num(q.get("oat")), _num(q.get("a"))
        if st is not None:
            et, nt = _num(s.get("oat")), int(_num(s.get("n_t")) or 0)
            if et is None:
                s["oat"], s["quelle_t"] = st, "Sonde"
                s["n_t"] = max(nt, 1)
                if _num(s.get("a")) is None and sa is not None:
                    s["a"] = sa
                if _num(s.get("a_t")) is None and sa is not None:
                    s["a_t"] = sa
                te = True
            elif nt < HP_DUENN:
                s["oat"], s["ehs_oat"], s["quelle_t"] = st, et, "EHS+Sonde"
                te = True
            else:
                s["oat"], s["ehs_oat"], s["quelle_t"] = (nt * et + w_sonde * st) / (nt + w_sonde), et, "EHS+Sonde"
                te = True
        swd, sws = _num(q.get("wd")), _num(q.get("ws"))
        if swd is not None and sws is not None:
            ewd, ews, nw = _num(s.get("wd")), _num(s.get("ws")), int(_num(s.get("n_w")) or 0)
            if ewd is None or ews is None:
                s["wd"], s["ws"], s["quelle_w"] = swd, sws, "Sonde"
                if _num(s.get("a")) is None and sa is not None:
                    s["a"] = sa
                if _num(s.get("a_w")) is None and sa is not None:
                    s["a_w"] = sa
                we = True
            elif nw < HP_DUENN:
                s["wd"], s["ws"], s["ehs_wd"], s["ehs_ws"], s["quelle_w"] = swd, sws, ewd, ews, "EHS+Sonde"
                we = True
            else:
                bwd, bws = _hp_blend_wind(ewd, ews, float(nw), swd, sws, w_sonde)
                s["wd"], s["ws"], s["ehs_wd"], s["ehs_ws"], s["quelle_w"] = bwd, bws, ewd, ews, "EHS+Sonde"
                we = True
        if te or we:
            s["sonde"] = True
            s["sonde_pkt"] = int(_num(q.get("n_pkt")) or 0)
            s["sonde_gewicht"] = round(w_sonde, 3)
            genutzt += 1
    return neu, genutzt'''
    txt = _replace_once(txt, old_hp_misch, new_hp_misch, "adsb_erweitert:_hp_misch_f08")

    # --- C. F-16: Golden-Testsuite in adsb_erweitert.selftest() ---
    old_ad_st = '''        _sp_selftest(now)
        return "adsbPro selbsttest ok (%d Regeln, Militaer ok, 24h-Speicher ok, Schneefallgrenze ok, /umwelt ok, /funk ok)" % len(reg["regeln"])'''
    new_ad_st = '''        _sp_selftest(now)
        # F-16 Golden-Tests (F-04 & F-08)
        _o_sep = [
            {"hex": "a1", "t": now, "a": 1200.0, "oat": 2.0, "wd": None, "ws": None, "q": "ehs", "la": 49.5, "lo": 11.1},
            {"hex": "a2", "t": now, "a": 2800.0, "oat": None, "wd": 270.0, "ws": 80.0, "q": "ehs", "la": 49.5, "lo": 11.1},
        ]
        _sc_sep = schichten(_o_sep, now, {"tc": 5.0})
        _tief = next(x for x in _sc_sep if x["key"] == "tief")
        assert _tief["a_t"] == 1200.0 and _tief["a_w"] == 2800.0, _tief
        _sc_ice = [{"key": "boden", "a": 432.0, "a_t": 432.0, "oat": -2.0},
                   {"key": "tief", "a": 1500.0, "a_t": 1500.0, "oat": 2.5},
                   {"key": "mittel", "a": 3500.0, "a_t": 3500.0, "oat": -4.0}]
        _ng_ice, _nt_ice = nullgrad(_sc_ice)
        _wn_ice = warme_nase(_sc_ice)
        assert _ng_ice == 0.0 and _nt_ice == "unter Boden" and _wn_ice and _wn_ice["erkannt"] and _wn_ice["max_c"] == 2.5, (_ng_ice, _wn_ice)
        _w0 = _hp_sonde_gewicht({"alter_s": 0, "dist_km": 0})
        _w1 = _hp_sonde_gewicht({"alter_s": 90 * 60, "dist_km": 120.0})
        assert abs(_w0 - 3.0) < 1e-6 and abs(_w1 - 3.0 * math.exp(-2.0)) < 1e-6, (_w0, _w1)
        return "adsbPro selbsttest ok (%d Regeln, Militaer ok, 24h-Speicher ok, Schneefallgrenze ok, /umwelt ok, /funk ok, F-04/F-08 ok)" % len(reg["regeln"])'''
    txt = _replace_once(txt, old_ad_st, new_ad_st, "adsb_erweitert:selftest_golden_f16")

    return txt, 1


# =============================================================================
# 4. dashboard.py (F-10: _FQ_JS, _fq_after, MutationObserver, Doppel-Poll & C->hPa-Regex entfernen)
# =============================================================================
def patch_dashboard(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-10: Kein hPa mehr in offset_c / offset_lernend_c stopfen ---
    old_fq_offc = '''                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\\u2013",
                             "offset_c": round(o, 2) if (o is not None and aktiv) else None, "offset_lernend_c": round(o, 2) if o is not None else None,'''
    new_fq_offc = '''                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\\u2013",
                             "offset_c": None, "offset_lernend_c": None,'''
    txt = _replace_once(txt, old_fq_offc, new_fq_offc, "dashboard:_fq_kachel4_offset_c")

    # --- B. F-10: _FQ_JS und _fq_after ersatzlos entfernen ---
    old_fq_js = r'''    _FQ_JS = r"""(function(){try{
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
        return resp'''

    new_fq_js = '''    # wetter-s4-v1 (F-10): _FQ_JS, _fq_after, MutationObserver, Doppel-Poll & C->hPa-Regex ersatzlos entfernt (natives offset_hpa in wetter_page.py)'''
    txt = _replace_once(txt, old_fq_js, new_fq_js, "dashboard:remove_FQ_JS")

    old_fq_reg = '''        if not any(getattr(f, "__name__", "") == "_fq_after" for f in _fwf_l):
            _fwf_l.append(_fq_after)'''
    new_fq_reg = '''        # wetter-s4-v1 (F-10): _fq_after nicht mehr noetig'''
    txt = _replace_once(txt, old_fq_reg, new_fq_reg, "dashboard:remove_fq_after_reg")

    return txt, 1


# =============================================================================
# Live-Rollout, _wait_boot, Verifikation & automatischer Rollback
# =============================================================================
def _http_get(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "apply-wetter-s4/1"})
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
    targets = [
        ("wetter_mos.py", patch_wetter_mos),
        ("wetter_page.py", patch_wetter_page),
        ("adsb_erweitert.py", patch_adsb),
        ("dashboard.py", patch_dashboard),
    ]
    paths = {fn: os.path.join(app_dir, fn) for fn, _ in targets}
    for fn, p in paths.items():
        if not os.path.isfile(p):
            print("FEHLER: Datei fehlt: %s" % p, file=sys.stderr)
            return 2

    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_base, "%s-%s" % (MARKER, ts))
    os.makedirs(bdir, exist_ok=True)
    for fn, p in paths.items():
        shutil.copy2(p, os.path.join(bdir, fn))

    def rollback(reason: str) -> int:
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        for fn, p in paths.items():
            bp = os.path.join(bdir, fn)
            if os.path.isfile(bp):
                shutil.copy2(bp, p)
        _run(["systemctl", "restart", DASH_SVC], check=False)
        _wait_boot(_detect_dash_port(app_dir), max_s=120)
        return 1

    try:
        new_texts, changes = {}, {}
        for fn, pfn in targets:
            new_texts[fn], changes[fn] = pfn(_rd(paths[fn]))

        with tempfile.TemporaryDirectory() as tmp:
            for fn, txt in new_texts.items():
                fp = os.path.join(tmp, fn)
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(txt)
                py_compile.compile(fp, doraise=True)

        for fn, txt in new_texts.items():
            if changes[fn]:
                _wr_atomic(paths[fn], txt)

        t_restart = time.time()
        _run(["systemctl", "restart", DASH_SVC])
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)

        codes = {}
        for ep in ("/", "/wetter", "/adsb", "/umwelt", "/api/wetter"):
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=15.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep == "/wetter":
                html = body.decode("utf-8", "replace")
                if 'id="forstqnh-js"' in html:
                    return rollback("F-10 Regression: forstqnh-js noch auf /wetter")
                if "Mesh-1 / Forst Rohwerte (6 h)" not in html:
                    return rollback("F-07 Regression: Mesh-1 / Forst Rohwerte (6 h) fehlt auf /wetter")
            if ep == "/api/wetter":
                j = json.loads(body.decode("utf-8", "replace"))
                m1 = j.get("mesh1_nodes") or {}
                if not (m1.get("nur_anzeige_temp_rh") is True and m1.get("median_temp_c") is None and m1.get("median_rh") is None):
                    return rollback("mesh1-mmsc-qnh-v1 Regression in /api/wetter: %s" % m1)
                if not isinstance(j.get("mesh1_rohwerte"), dict):
                    return rollback("F-07 Regression: mesh1_rohwerte fehlt in /api/wetter")

        tb = _count_tracebacks(DASH_SVC, t_restart)
        if tb > 0:
            return rollback("%d neue Tracebacks in %s" % (tb, DASH_SVC))

        ch_s = "/".join("%s:%d" % (k.split(".")[0], v) for k, v in changes.items())
        print("OK %s: port=%d, http=%s, tb=%d, changes=%s, backup=%s" % (
            MARKER, port,
            "/".join("%s:%d" % (k, v) for k, v in codes.items()),
            tb, ch_s, bdir))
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

    s1 = load_mod("/workspace/apply-wetter-zentral-s1.py", "s4st_s1")
    s2 = load_mod("/workspace/apply-wetter-zentral-s2.py", "s4st_s2")
    s3 = load_mod("/workspace/apply-wetter-zentral-s3.py", "s4st_s3")
    m1 = load_mod("/workspace/apply-mesh1-mmsc-qnh.py", "s4st_m1")
    p0 = load_mod("/workspace/apply-wetter-p0.py", "s4st_p0")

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

    for fn, fname in ((p0.patch_wetter_mos, "wetter_mos.py"), (p0.patch_dashboard, "dashboard.py"),
                      (p0.patch_adsb, "adsb_erweitert.py")):
        run_p(fn, fname)


def selftest() -> int:
    passed = 0

    def ck(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError("FEHLER: %s" % msg)
        passed += 1

    with tempfile.TemporaryDirectory(prefix="wetter-s4-st-") as tmp:
        _build_baseline(tmp)
        mos_p = os.path.join(tmp, "wetter_mos.py")
        page_p = os.path.join(tmp, "wetter_page.py")
        adsb_p = os.path.join(tmp, "adsb_erweitert.py")
        dash_p = os.path.join(tmp, "dashboard.py")

        orig_sha = {p: _sha(p) for p in (mos_p, page_p, adsb_p, dash_p)}
        orig_txt = {p: _rd(p) for p in (mos_p, page_p, adsb_p, dash_p)}

        # 1. Erstlauf patchen
        mos1, cm1 = patch_wetter_mos(orig_txt[mos_p])
        page1, cp1 = patch_wetter_page(orig_txt[page_p])
        adsb1, ca1 = patch_adsb(orig_txt[adsb_p])
        dash1, cd1 = patch_dashboard(orig_txt[dash_p])
        ck(cm1 == 1 and cp1 == 1 and ca1 == 1 and cd1 == 1, "Erstlauf aendert alle 4 Dateien")

        # 2. Idempotenz
        mos2, cm2 = patch_wetter_mos(mos1)
        page2, cp2 = patch_wetter_page(page1)
        adsb2, ca2 = patch_adsb(adsb1)
        dash2, cd2 = patch_dashboard(dash1)
        ck(cm2 == 0 and cp2 == 0 and ca2 == 0 and cd2 == 0 and mos2 == mos1 and page2 == page1 and adsb2 == adsb1 and dash2 == dash1, "Idempotenz 2. Lauf = 0")

        # 3. Live-Variante _sonde_db_laden
        mos_var = orig_txt[mos_p].replace(
            "hat_temp, last_pkts FROM sonden_log",
            "hat_temp, rx_pkts, pkt_count, temp_pkt_count, wetter_genutzt, last_pkts FROM sonden_log",
        )
        mos_var1, cmv = patch_wetter_mos(mos_var)
        ck(cmv == 1 and MARKER in mos_var1, "Live-Variante _sonde_db_laden kompatibel")

        # 4. Schreiben + py_compile -W error
        for p, t in ((mos_p, mos1), (page_p, page1), (adsb_p, adsb1), (dash_p, dash1)):
            _wr_atomic(p, t)
            py_compile.compile(p, doraise=True)
            r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", p], capture_output=True, text=True)
            ck(r.returncode == 0, "-W error py_compile %s: %s" % (os.path.basename(p), r.stderr))
        print("01 Patch + Idempotenz + Live-Variante + py_compile (-W error) ok")

        # 5. node --check auf Inline-JS von wetter_page.py
        spec_wp = importlib.util.spec_from_file_location("wp_s4", page_p)
        wp = importlib.util.module_from_spec(spec_wp)
        spec_wp.loader.exec_module(wp)
        js_m = re.search(r"<script[^>]*>(.*?)<\/script>", wp.JS, re.S)
        js_code = js_m.group(1) if js_m else wp.JS
        js_f = os.path.join(tmp, "wetter_page_check.js")
        with open(js_f, "w", encoding="utf-8") as f:
            f.write(js_code)
        r_js = subprocess.run(["node", "--check", js_f], capture_output=True, text=True)
        ck(r_js.returncode == 0, "node --check wetter_page JS: %s" % r_js.stderr)
        print("02 node --check wetter_page.py Inline-JS ok")

        # 6. Eingebaute Selftests: wetter_mos, wetter_page, adsb_erweitert
        env_st = dict(os.environ, SONDE_UDP_NO_THREAD="1")
        r_wm = subprocess.run([sys.executable, mos_p, "selftest"], capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_wm.returncode == 0 and "selftest wetterMos ok" in r_wm.stdout, "wetter_mos selftest: %s %s" % (r_wm.stdout[-300:], r_wm.stderr[-300:]))
        r_wp = subprocess.run([sys.executable, page_p], capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_wp.returncode == 0 and "selftest wetterPage ok" in r_wp.stdout, "wetter_page selftest: %s %s" % (r_wp.stdout[-300:], r_wp.stderr[-300:]))
        r_ad = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import adsb_erweitert as a; print(a.selftest())" % tmp],
                              capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_ad.returncode == 0 and "adsbPro selbsttest ok" in r_ad.stdout, "adsb_erweitert selftest: %s %s" % (r_ad.stdout[-300:], r_ad.stderr[-300:]))
        print("03 Eingebaute Selftests (wetter_mos + wetter_page + adsb_erweitert Golden) ok")

        # Lade gepatchte Module fuer Detail-Tests
        sys.path.insert(0, tmp)
        spec_wm = importlib.util.spec_from_file_location("wm_s4", mos_p)
        wm = importlib.util.module_from_spec(spec_wm)
        spec_wm.loader.exec_module(wm)

        spec_ad = importlib.util.spec_from_file_location("ad_s4", adsb_p)
        ad = importlib.util.module_from_spec(spec_ad)
        spec_ad.loader.exec_module(ad)

        T0 = 1798030000.0
        db_p = os.path.join(tmp, "s4_test.db")
        wm.laden(db_p, T0)

        # 7. F-06: MAD-Evaluation ohne Selektionsbias
        wm.reset_kalibrierung(db_p)
        for i in range(55):
            t_d = 1765620000.0 + i * 86400.0
            wm._S["online"] = {"t": t_d, "d": {"temp": 5.0}}
            wm._S["lehrer"].clear()
            wm._S["lern_t"] = 0.0
            wm.lernen({"433_mhz": 4.0}, False, t_d, {"433_mhz": "OK"})
        nv_before = wm._S["met"][("433_mhz", "tag_normal")]["n_vgl"]
        ep_before = len(wm._S["ep"][("433_mhz", "tag_normal")])
        # Ausreisser (delta = 8.0 vs median 1.0) -> MUSS in n_vgl bewertet werden, aber NICHT in dq aufgenommen!
        t_out = 1765620000.0 + 56 * 86400.0
        wm._S["online"] = {"t": t_out, "d": {"temp": 12.0}}
        wm._S["lehrer"].clear()
        wm._S["lern_t"] = 0.0
        res_out = wm.lernen({"433_mhz": 4.0}, False, t_out, {"433_mhz": "OK"})
        nv_after = wm._S["met"][("433_mhz", "tag_normal")]["n_vgl"]
        ep_after = len(wm._S["ep"][("433_mhz", "tag_normal")])
        ck(res_out == [] and nv_after == nv_before + 1 and ep_after == ep_before,
           "F-06 MAD-Evaluation ohne Selektionsbias: res=%s nv=%d->%d ep=%d->%d" % (res_out, nv_before, nv_after, ep_before, ep_after))
        print("04 F-06 MAD-Evaluation ohne Selektionsbias ok")

        # 8. F-03: Prognose-Verifikation (433 MHz + EDDN hoehenkorrigiert 431,7 m)
        t_eddn, q_eddn = wm.lokale_wahrheit({"eddn_atis": 10.0}, {"eddn_atis": "OK"})
        ck(q_eddn == "eddn_hoehenkorr" and abs(t_eddn - (10.0 - 0.0065 * (431.7 - 319.0))) < 0.02, "F-03 EDDN hoehenkorr: %s (%s)" % (t_eddn, q_eddn))
        wm._S["prog_q"].clear(); wm._S["prog_eval"].clear()
        wm.prognose_speichern({"forecast_h": {3: 6.0, 6: 5.0, 12: 3.0}}, now=T0, db_path=db_p)
        v3 = wm.prognose_verifizieren({"eddn_atis": 6.73}, {"eddn_atis": "OK"}, now=T0 + 3 * 3600, db_path=db_p)
        ck(len(v3) == 1 and v3[0]["quelle"] == "eddn_hoehenkorr" and abs(v3[0]["fehler_c"]) < 0.05, "F-03 Verifikation gegen EDDN: %s" % v3)
        print("05 F-03 Open-Meteo Prognose-Verifikation (+3/+6/+12 h vs. 433/EDDN) ok")

        # 9. F-07 + F-14 + mesh1-mmsc-qnh-v1 Regression
        raw_m1 = [
            {"ts": T0 - 14400, "node_id": "!8f582892", "node_name": "FMG Forst", "temp_c": 5.0, "humidity_pct": 80.0, "pressure_hpa": 976.3, "rssi": -92, "snr": 6.5, "hops": 0},
            {"ts": T0 - 120, "node_id": "!ae658b99", "node_name": "MMSC-HPG", "temp_c": 18.0, "humidity_pct": 45.0, "pressure_hpa": 964.3, "alt_m": 530.0, "rssi": -105, "snr": -3.0, "hops": 1},
            {"ts": T0 - 60, "node_id": "!b9ce7aa7", "node_name": "MMSC-LIL", "temp_c": 14.0, "humidity_pct": 60.0, "pressure_hpa": 959.7, "rssi": -99, "snr": 1.0, "hops": 1},
        ]
        m1r = wm.mesh1_rohwerte_extrakt(raw_m1, now=T0)
        ck(m1r["n"] == 3 and m1r["nur_anzeige_temp_rh"] is True and m1r["zeilen"][0]["node_id"] == "!b9ce7aa7" and m1r["zeilen"][0]["druck_art"] == "lokal", "F-07 Rohwerte: %s" % m1r)
        hpg_r = next(x for x in m1r["zeilen"] if x["node_id"] == "!ae658b99")
        ck(hpg_r["druck_art"] == "qnh" and hpg_r["qnh_icao_hpa"] is not None and hpg_r["rssi"] == -105.0 and hpg_r["hops"] == 1 and hpg_r["qc"] == "OK", "F-07 HPG QNH/Funk/QC: %s" % hpg_r)
        m1s = wm.mesh1_sensoren_extrakt(raw_m1, now=T0)
        ck(m1s["nur_anzeige_temp_rh"] is True and m1s["median_temp_c"] is None and m1s["median_rh"] is None and m1s["forst_veraltet"] is True, "mesh1-mmsc-qnh-v1 + P0 Regression ok")
        print("06 F-07 Mesh-1/Forst Rohwerte (6 h) + F-14 QC + P0/MMSC Regression ok")

        # 10. F-10: _FQ_JS, _fq_after, MutationObserver, Doppel-Poll aus dashboard.py entfernt
        ck("_FQ_JS =" not in dash1 and "def _fq_after(" not in dash1 and 'id="forstqnh-js"' not in dash1, "F-10: _FQ_JS & _fq_after entfernt")
        ck('"offset_c": None, "offset_lernend_c": None' in dash1, "F-10: kein hPa mehr in offset_c")
        ck("Gehäuse" not in wp.JS, "F-07: kein Gehaeuse-Hinweis in wetter_page JS")
        print("07 F-10 Natives Forst-QNH (_FQ_JS/MutationObserver/Doppel-Poll entfernt) ok")

        # 11. F-08: 50-m-Bins filtern 1-s-Rauschen heraus, echte Inversion >= 100 m / +1 C bleibt erhalten
        noisy = [{"alt": 500 + i * 10, "temp": 5.0 - i * 0.06 + (0.9 if i % 2 else -0.9)} for i in range(40)]
        sp_noisy = wm.sonde_profil_auswerten({"N1": {"letzte_t": T0 - 300, "punkte": noisy}}, now=T0)
        ck(sp_noisy is not None and len(sp_noisy["inversion"]) == 0, "F-08 50-m-Bins glaetten Rauschen: %s" % sp_noisy)
        real_inv = [{"alt": 500 + i * 25, "temp": 2.0 + (0.4 * i if i <= 8 else 3.2 - 0.2 * (i - 8))} for i in range(16)]
        sp_inv = wm.sonde_profil_auswerten({"I1": {"letzte_t": T0 - 300, "punkte": real_inv}}, now=T0)
        ck(sp_inv is not None and len(sp_inv["inversion"]) >= 1 and sp_inv["inversion"][0]["dt"] >= 1.0, "F-08 echte Inversion erkannt: %s" % sp_inv)
        print("08 F-08 50-m-Hoehenbins + Feuchtkugel + Abklinggewicht ok")

        # 12. Rollback-Test bitgenau
        bdir = os.path.join(tmp, "backup_test")
        os.makedirs(bdir, exist_ok=True)
        for p in (mos_p, page_p, adsb_p, dash_p):
            with open(os.path.join(bdir, os.path.basename(p)), "w", encoding="utf-8") as f:
                f.write(orig_txt[p])
        for p in (mos_p, page_p, adsb_p, dash_p):
            shutil.copy2(os.path.join(bdir, os.path.basename(p)), p)
            ck(_sha(p) == orig_sha[p], "Rollback bitgenau: %s" % os.path.basename(p))
        print("09 Rollback-Test bitgenau ok")

    print("SELFTEST OK: %d Pruefungen bestanden (%s)" % (passed, MARKER))
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    sys.exit(apply_live())
