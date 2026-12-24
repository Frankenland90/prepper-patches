#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-s5.py  (Marker wetter-s5-v1)

Behebt alle 3 Befunde der Stufe 5 (Profi-Niveau) aus der Wetter-Fachpruefung auf BND-Prepper
(auf exakter Live-Basis s1 -> s2 -> s3 -> mesh1-mmsc-qnh-v1 -> wetter-p0-v1 -> wetter-s4-v1):
  - F-12 (wetter_mos.py + dashboard.py): Empirical-Bayes-Shrinkage
    Delta_eff = (n / (n + 20)) * Delta_median,w (sanft aktiv ab n >= 10, keine 50er-Klippe)
    + exponentieller Zeitabklang (~30 Tage Halbwertszeit: w = 0.5 ** (age_days / 30.0))
    im gewichteten Median fuer wetter_mos und forst_qnh_mos.
  - F-13 (wetter_mos.py + wetter_page.py + dashboard.py):
    * Skill Score SS = 1 - MAE_modell / MAE_persistenz (+ Vergleich gegen Roh-Open-Meteo)
      in Kachel 4 (Division durch 0 sauber -> None, iPhone-fest, kompakt).
    * MAD- und Drucksturz-Filter (|dP/3h| >= 3,0 hPa) in dashboard.py:_fq_lernen() mit
      getrennter Auswertung analog F-05/F-06.
  - F-17 (wetter_mos.py + wetter_page.py):
    * safeUrl(u) im Inline-JS von wetter_page.py (nur https://, http://, relativ /;
      blockt javascript:, data:, vbscript:, //) auf allen 3 dynamischen URL-Sinks.
    * Sichtbarer Warnhinweis auf /wetter bei > 6 h eingefrorenem/driftendem Sensor ODER
      anhaltend negativem MOS-Skill (MAE_kal > MAE_roh + 0,2 C) — Haupt-Lage / bleibt
      unberuehrt.

Aufruf:
  sudo python3 apply-wetter-s5.py
  python3 apply-wetter-s5.py --selftest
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

MARKER = "wetter-s5-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard.service"
DASH_PORT_DEFAULT = 5000


def _rd(p: str) -> str:
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _wr_atomic(p: str, txt: str) -> None:
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp.wetters5"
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
# 1. wetter_mos.py (F-12, F-13, F-17)
# =============================================================================
def patch_wetter_mos(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. State-Erweiterung fuer F-13 Persistenz-Baseline & F-17 QC-Dauer ---
    old_st = '''            "prog_q": collections.deque(maxlen=120), "prog_eval": collections.deque(maxlen=100),
            "sperre": "", "letzter_lauf": None}'''
    new_st = '''            "prog_q": collections.deque(maxlen=120), "prog_eval": collections.deque(maxlen=100),
            "pers_met": {(q, r): {"n": 0, "err_sum": 0.0} for q in QUELLEN for r in REGIME},
            "qc_seit": {},
            "sperre": "", "letzter_lauf": None}'''
    txt = _replace_once(txt, old_st, new_st, "wetter_mos:_neu_state_s5")

    old_reset = '''                if isinstance(_S.get("met_win"), dict) and k in _S["met_win"]:
                    _S["met_win"][k].clear()'''
    new_reset = '''                if isinstance(_S.get("met_win"), dict) and k in _S["met_win"]:
                    _S["met_win"][k].clear()
                if isinstance(_S.get("pers_met"), dict) and k in _S["pers_met"]:
                    _S["pers_met"][k] = {"n": 0, "err_sum": 0.0}'''
    txt = _replace_once(txt, old_reset, new_reset, "wetter_mos:reset_s5")

    # --- B. F-12 (Empirical-Bayes-Shrinkage + 30-Tage-Halbwertszeit) & F-13 (Skill Score) ---
    old_off = '''def offset_roh(q, r):
    dq = _S["ep"].get((q, r)) or []
    m = _median([e["d"] for e in dq])
    return None if m is None else max(-OFFSET_MAX_C, min(OFFSET_MAX_C, m))


def offset(q, r):
    """Aktiver Offset (°C) oder 0.0 solange < 50 Episoden."""
    dq = _S["ep"].get((q, r)) or []
    o = offset_roh(q, r)
    return o if (o is not None and len(dq) >= AKTIV_AB) else 0.0


def korrigiert(q, r, wert):
    w = _num(wert)
    return None if w is None else round(w + offset(q, r), 1)


def lernstand(q, r):
    n = len(_S["ep"].get((q, r)) or [])
    p = int(min(n, AKTIV_AB) * 100 // AKTIV_AB)
    aktiv = n >= AKTIV_AB
    return {"episoden": n, "ziel": AKTIV_AB, "prozent": p, "aktiv": aktiv,
            "status_text": ("Aktiv (%d/%d)" % (n, AKTIV_AB)) if aktiv else ("Lernphase: %d/%d (%d %%)" % (n, AKTIV_AB, p))}'''

    new_off = '''# ===== wetterS5 (wetter-s5-v1) F-12: Empirical-Bayes-Shrinkage + 30-Tage-Zeitabklang =====
MOS_SHRINK_AB = 10              # F-12: sanfte Aktivierung ab n >= 10 (keine 50er-Klippe)
MOS_SHRINK_K = 20.0             # F-12: Delta_eff = (n / (n + 20)) * Delta_median,w
MOS_HALBWERT_TAGE = 30.0        # F-12: exponentieller Zeitabklang (~30 Tage Halbwertszeit)
WARN_SENSOR_STALE_S = 6 * 3600  # F-17: Warnhinweis auf /wetter bei > 6 h Frozen/Drift
WARN_NEG_SKILL_C = 0.2          # F-17: Warnhinweis bei MAE_kal > MAE_roh + 0,2 C


def _weighted_median(pairs):
    """F-12: Gewichteter Median ueber [(wert, gewicht), ...]. -> float oder None."""
    try:
        pts = sorted((float(v), float(w)) for v, w in (pairs or []) if _num(v) is not None and _num(w) is not None and float(w) > 0.0)
        if not pts:
            return None
        tot = sum(w for _v, w in pts)
        if tot <= 0.0:
            return None
        half = 0.5 * tot
        acc = 0.0
        for v, w in pts:
            acc += w
            if acc >= half:
                return v
        return pts[-1][0]
    except Exception:
        return None


def skill_score(mae_modell, mae_ref):
    """F-13: Skill Score SS = 1 - MAE_modell / MAE_ref. Division durch 0 sauber -> None."""
    try:
        mm = _num(mae_modell)
        mr = _num(mae_ref)
        if mm is None or mr is None or mr <= 1e-9:
            return None
        return round(1.0 - mm / mr, 3)
    except Exception:
        return None


def offset_roh(q, r, now=None):
    """F-12: Zeitgewichteter Median (Halbwertszeit 30 Tage), gedeckelt auf +-OFFSET_MAX_C."""
    dq = _S["ep"].get((q, r)) or []
    if not dq:
        return None
    ts_list = [_num(e.get("t")) for e in dq if _num(e.get("t")) is not None]
    ref = float(now) if now is not None else (max(ts_list) if ts_list else time.time())
    pairs = []
    for e in dq:
        d = _num(e.get("d"))
        if d is None:
            continue
        t = _num(e.get("t"))
        age_d = max(0.0, (ref - float(t)) / 86400.0) if t is not None else 0.0
        w = 0.5 ** (age_d / MOS_HALBWERT_TAGE)
        pairs.append((d, w))
    m = _weighted_median(pairs)
    return None if m is None else max(-OFFSET_MAX_C, min(OFFSET_MAX_C, m))


def offset(q, r, now=None):
    """F-12: Empirical-Bayes-Shrinkage Delta_eff = (n / (n + 20)) * Delta_median,w ab n >= 10 (sonst 0.0)."""
    dq = _S["ep"].get((q, r)) or []
    n = len(dq)
    if n < MOS_SHRINK_AB:
        return 0.0
    o = offset_roh(q, r, now=now)
    if o is None:
        return 0.0
    eff = (float(n) / (float(n) + MOS_SHRINK_K)) * o
    return round(max(-OFFSET_MAX_C, min(OFFSET_MAX_C, eff)), 4)


def korrigiert(q, r, wert, now=None):
    w = _num(wert)
    return None if w is None else round(w + offset(q, r, now=now), 1)


def lernstand(q, r):
    n = len(_S["ep"].get((q, r)) or [])
    p = int(min(n, AKTIV_AB) * 100 // AKTIV_AB)
    aktiv = n >= MOS_SHRINK_AB
    sh = round(float(n) / (float(n) + MOS_SHRINK_K), 3) if aktiv else 0.0
    if n >= AKTIV_AB:
        st = "Aktiv (%d/%d)" % (n, AKTIV_AB)
    elif aktiv:
        st = "Aktiv · Shrinkage (%d/%d)" % (n, AKTIV_AB)
    else:
        st = "Lernphase: %d/%d (%d %%)" % (n, AKTIV_AB, p)
    return {"episoden": n, "ziel": AKTIV_AB, "prozent": p, "aktiv": aktiv, "shrinkage": sh, "status_text": st}'''
    txt = _replace_once(txt, old_off, new_off, "wetter_mos:offset_f12")

    # --- C. F-12 + F-13: lernen() ab MOS_SHRINK_AB bewerten + Persistenz-Fehler mitfuehren ---
    old_lern_ev = '''                # F-06 + F-05: Zuerst ALLE QC=OK-Episoden bewerten (ab aktiv == True), ohne MAD-Selektionsbias!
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
                    mw.append((round(err_roh, 4), round(err_kal, 4), hit_roh, hit_kal))'''

    new_lern_ev = '''                # F-12 + F-06 + F-05: Zuerst ALLE QC=OK-Episoden ab Shrinkage > 0 (n >= MOS_SHRINK_AB) bewerten!
                if len(dq) >= MOS_SHRINK_AB:
                    pred = s + offset(q, r, now=now)
                    sig = max(0.5, 1.4826 * (_mad([e["d"] for e in dq]) or 0.0)) if dq else 2.0
                    p_frost = 0.5 * (1 + math.erf((0.0 - pred) / (sig * math.sqrt(2))))
                    met = _S["met"][(q, r)]
                    err_roh = abs(s - lc)
                    err_kal = abs(pred - lc)
                    err_pers = abs(float(dq[-1]["l"]) - lc) if dq and _num(dq[-1].get("l")) is not None else None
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
                    if err_pers is not None:
                        pm = _S.setdefault("pers_met", {}).setdefault((q, r), {"n": 0, "err_sum": 0.0})
                        pm["n"] = int(pm.get("n") or 0) + 1
                        pm["err_sum"] = float(pm.get("err_sum") or 0.0) + err_pers
                    mw = _S.setdefault("met_win", {}).setdefault((q, r), collections.deque(maxlen=MOS_EVAL_WIN_N))
                    mw.append((round(err_roh, 4), round(err_kal, 4), hit_roh, hit_kal, round(err_pers, 4) if err_pers is not None else None))'''
    txt = _replace_once(txt, old_lern_ev, new_lern_ev, "wetter_mos:lernen_f12_f13")

    # --- D. F-12 + F-13: kalibrierung() nutzt Shrinkage-Offset + liefert Skill Score (Persistenz & Roh) ---
    old_kal_blk = '''                m = _S["met"][(q, r)]
                o = offset_roh(q, r)
                nv = int(m.get("n_vgl") or 0)
                mr = round(float(m.get("err_roh_sum") or 0.0) / nv, 2) if nv else None
                mk = round(float(m.get("err_kal_sum") or 0.0) / nv, 2) if nv else None
                hr = round(int(m.get("hits_roh") or 0) / nv, 3) if nv else None
                hk = round(int(m.get("hits_kal") or 0) / nv, 3) if nv else None
                dm = round(mr - mk, 2) if (mr is not None and mk is not None) else None
                win = list((_S.get("met_win") or {}).get((q, r)) or [])
                nw = len(win)
                mr100 = round(sum(x[0] for x in win) / nw, 2) if nw else None
                mk100 = round(sum(x[1] for x in win) / nw, 2) if nw else None
                dm100 = round(mr100 - mk100, 2) if (mr100 is not None and mk100 is not None) else None
                hr100 = round(sum(x[2] for x in win) / nw, 3) if nw else None
                hk100 = round(sum(x[3] for x in win) / nw, 3) if nw else None
                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r], einheit="°C",
                                offset_c=round(o, 2) if (o is not None and ls["aktiv"]) else None, offset_lernend_c=round(o, 2) if o is not None else None,
                                mad_c=_mad([e["d"] for e in _S["ep"][(q, r)]]), n_eval=m["n_eval"],
                                n_vgl=nv, mae_roh_c=mr, mae_kal_c=mk, delta_mae_c=dm, hit_roh=hr, hit_kal=hk,
                                n_vgl_100=nw, mae_roh_100_c=mr100, mae_kal_100_c=mk100, delta_mae_100_c=dm100, hit_roh_100=hr100, hit_kal_100=hk100,
                                hit_rate=round(m["hits"] / m["n_eval"], 3) if m["n_eval"] else None, brier=round(m["brier_sum"] / m["n_eval"], 4) if m["n_eval"] else None))'''

    new_kal_blk = '''                m = _S["met"][(q, r)]
                o = offset_roh(q, r, now=now)
                o_eff = offset(q, r, now=now) if ls["aktiv"] else None
                nv = int(m.get("n_vgl") or 0)
                mr = round(float(m.get("err_roh_sum") or 0.0) / nv, 2) if nv else None
                mk = round(float(m.get("err_kal_sum") or 0.0) / nv, 2) if nv else None
                pm = (_S.get("pers_met") or {}).get((q, r)) or {}
                np_n = int(pm.get("n") or 0)
                mp = round(float(pm.get("err_sum") or 0.0) / np_n, 2) if np_n else None
                hr = round(int(m.get("hits_roh") or 0) / nv, 3) if nv else None
                hk = round(int(m.get("hits_kal") or 0) / nv, 3) if nv else None
                dm = round(mr - mk, 2) if (mr is not None and mk is not None) else None
                win = list((_S.get("met_win") or {}).get((q, r)) or [])
                nw = len(win)
                mr100 = round(sum(x[0] for x in win) / nw, 2) if nw else None
                mk100 = round(sum(x[1] for x in win) / nw, 2) if nw else None
                dm100 = round(mr100 - mk100, 2) if (mr100 is not None and mk100 is not None) else None
                hr100 = round(sum(x[2] for x in win) / nw, 3) if nw else None
                hk100 = round(sum(x[3] for x in win) / nw, 3) if nw else None
                ps100 = [x[4] for x in win if len(x) >= 5 and x[4] is not None]
                mp100 = round(sum(ps100) / len(ps100), 2) if ps100 else mp
                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r], einheit="°C",
                                offset_c=round(o_eff, 2) if o_eff is not None else None, offset_lernend_c=round(o, 2) if o is not None else None,
                                mad_c=_mad([e["d"] for e in _S["ep"][(q, r)]]), n_eval=m["n_eval"],
                                n_vgl=nv, mae_roh_c=mr, mae_kal_c=mk, mae_pers_c=mp, delta_mae_c=dm,
                                skill_pers=skill_score(mk100 if mk100 is not None else mk, mp100),
                                skill_roh=skill_score(mk100 if mk100 is not None else mk, mr100 if mr100 is not None else mr),
                                hit_roh=hr, hit_kal=hk,
                                n_vgl_100=nw, mae_roh_100_c=mr100, mae_kal_100_c=mk100, delta_mae_100_c=dm100, hit_roh_100=hr100, hit_kal_100=hk100,
                                hit_rate=round(m["hits"] / m["n_eval"], 3) if m["n_eval"] else None, brier=round(m["brier_sum"] / m["n_eval"], 4) if m["n_eval"] else None))'''
    txt = _replace_once(txt, old_kal_blk, new_kal_blk, "wetter_mos:kalibrierung_s5_reg")

    old_vgl = '''        vergleich = {"n_eval": nv_tot, "mae_roh_c": v_mr, "mae_kal_c": v_mk, "delta_mae_c": v_dm,
                     "hit_roh_pct": v_hr, "hit_kal_pct": v_hk, "delta_hit_pct": v_dh,
                     "aktiv": n_akt > 0, "status": v_st}'''
    new_vgl = '''        pm_tot_n = sum(int(((_S.get("pers_met") or {}).get(k) or {}).get("n") or 0) for k in _S["met"])
        pm_tot_s = sum(float(((_S.get("pers_met") or {}).get(k) or {}).get("err_sum") or 0.0) for k in _S["met"])
        v_mp = round(pm_tot_s / pm_tot_n, 2) if pm_tot_n else None
        all_w = [x for k in _S["met"] for x in ((_S.get("met_win") or {}).get(k) or [])]
        v_mr100 = round(sum(x[0] for x in all_w) / len(all_w), 2) if all_w else None
        v_mk100 = round(sum(x[1] for x in all_w) / len(all_w), 2) if all_w else None
        vergleich = {"n_eval": nv_tot, "mae_roh_c": v_mr, "mae_kal_c": v_mk, "mae_pers_c": v_mp, "delta_mae_c": v_dm,
                     "mae_roh_100_c": v_mr100, "mae_kal_100_c": v_mk100,
                     "skill_pers": skill_score(v_mk, v_mp), "skill_roh": skill_score(v_mk, v_mr),
                     "hit_roh_pct": v_hr, "hit_kal_pct": v_hk, "delta_hit_pct": v_dh,
                     "aktiv": n_akt > 0, "status": v_st}'''
    txt = _replace_once(txt, old_vgl, new_vgl, "wetter_mos:kalibrierung_s5_vgl")

    # --- E. F-17: wetter_warnungen() fuer /wetter (> 6 h Frozen/Drift ODER MAE_kal > MAE_roh + 0,2 C) ---
    old_ber_ret = '''        k2["mesh1_nodes"] = _m1
        k3["mesh1_rohwerte"] = _m1_roh
        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},
                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4,
                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "mesh1_rohwerte": _m1_roh, "fehler": _S["fehler"], "fehler_log": fehler_log()}'''

    new_ber_ret = '''        k2["mesh1_nodes"] = _m1
        k3["mesh1_rohwerte"] = _m1_roh
        _ww = wetter_warnungen(k2, k4, _m1_roh, now)
        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},
                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4, "wetter_warnungen": _ww,
                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "mesh1_nodes": _m1, "mesh1_rohwerte": _m1_roh, "fehler": _S["fehler"], "fehler_log": fehler_log()}'''
    txt = _replace_once(txt, old_ber_ret, new_ber_ret, "wetter_mos:berechnen_s5_warn")

    old_s4_end = '''# ===== /wetterS4 =====
# ===== /wetterZentralS3 ====='''
    new_s4_end = '''# ===== /wetterS4 =====


def wetter_warnungen(k2, k4, m1_roh=None, now=None):
    """F-17: Warnhinweise NUR fuer /wetter (nie Haupt-Lage /):
    1. Sensor > 6 h Frozen oder Drift (433/EDDN/EHS oder Mesh-1)
    2. Anhaltend negativer MOS-Skill (MAE_kal > MAE_roh + 0,2 C im aktiven/rollierenden Fenster).
    -> list[dict]. Wirft nie."""
    now = time.time() if now is None else float(now)
    out = []
    try:
        # 1. Sensor > 6 h Frozen / Drift
        qc_seit = _S.setdefault("qc_seit", {})
        for sch in ("boden", "mitte", "jet"):
            for q in ((k2 or {}).get(sch) or {}).get("quellen") or []:
                if not isinstance(q, dict):
                    continue
                key = str(q.get("key") or "")
                fl = str(q.get("qc") or "")
                if fl in ("Frozen", "Drift"):
                    seit = qc_seit.setdefault(key, now)
                    dauer_s = max(0.0, now - float(seit))
                    # Zusaetzlich Verlauf > 6 h pruefen fuer sofortige Erkennung bei Frozen
                    if fl == "Frozen" and key in (_S.get("hist") or {}):
                        h = list(_S["hist"][key])
                        if len(h) >= 2:
                            last_v = _haupt(h[-1][1])
                            first_t = h[-1][0]
                            for ht, hv in reversed(h):
                                if _haupt(hv) == last_v:
                                    first_t = ht
                                else:
                                    break
                            dauer_s = max(dauer_s, now - float(first_t))
                    if dauer_s > WARN_SENSOR_STALE_S:
                        nm = str(q.get("name") or key)
                        out.append({"typ": "sensor", "lvl": "gelb", "quelle": key,
                                    "t": "Sensor-Hinweis: %s > 6 h %s" % (nm, fl)})
                elif key in qc_seit:
                    qc_seit.pop(key, None)

        # Mesh-1 Frozen > 6 h pruefen
        m1_seen = set()
        for r in ((m1_roh or {}).get("zeilen") or []):
            if not isinstance(r, dict):
                continue
            nid = str(r.get("node_id") or "")
            if not nid or nid in m1_seen:
                continue
            m1_seen.add(nid)
            if r.get("qc") == "Frozen":
                seit = qc_seit.setdefault("m1:" + nid, now)
                if (now - float(seit)) > WARN_SENSOR_STALE_S:
                    out.append({"typ": "sensor", "lvl": "gelb", "quelle": nid,
                                "t": "Sensor-Hinweis: %s > 6 h Frozen" % str(r.get("node_name") or nid)})
            else:
                qc_seit.pop("m1:" + nid, None)

        # 2. Anhaltend negativer MOS-Skill: MAE_kal > MAE_roh + 0,2 C
        v = (k4 or {}).get("vergleich") if isinstance(k4, dict) else None
        if isinstance(v, dict) and v.get("aktiv"):
            mr = _num(v.get("mae_roh_100_c")) if _num(v.get("mae_roh_100_c")) is not None else _num(v.get("mae_roh_c"))
            mk = _num(v.get("mae_kal_100_c")) if _num(v.get("mae_kal_100_c")) is not None else _num(v.get("mae_kal_c"))
            if mr is not None and mk is not None and mk > mr + WARN_NEG_SKILL_C:
                out.append({"typ": "mos_skill", "lvl": "gelb",
                            "t": "MOS-Hinweis: Kalibriert schlechter als roh (%s vs. %s °C)" % (_zahl(mk, 2), _zahl(mr, 2))})
    except Exception as ex:
        _log_err("wetter_warnungen", ex)
    return out
# ===== /wetterZentralS3 ====='''
    txt = _replace_once(txt, old_s4_end, new_s4_end, "wetter_mos:wetter_warnungen_f17")

    # --- F. Selftest-Anpassung fuer F-12 Shrinkage in wetter_mos.py ---
    old_st_off = '''        ls = lernstand("433_mhz", "tag_normal")
        ck(not ls["aktiv"] and ls["status_text"] == "Lernphase: 49/50 (98 %)" and offset("433_mhz", "tag_normal") == 0.0, "49 = Lernphase %s" % ls)
        ck(lernstand("mode_s_ehs", "tag_normal")["status_text"] == "Lernphase: 0/50 (0 %)", "Lernstand 0/50")
        _S["ep"][("433_mhz", "tag_normal")].append({"t": T0 + 50, "s": 0.0, "l": 3.0, "d": 3.0})
        _S["ep"][("eddn_atis", "tag_normal")].append({"t": T0 + 50, "s": 2.0, "l": 3.0, "d": 1.0})
        ls = lernstand("433_mhz", "tag_normal")
        ck(ls["aktiv"] and ls["status_text"] == "Aktiv (50/50)" and ls["prozent"] == 100, "50 = aktiv %s" % ls)
        ck(offset("433_mhz", "tag_normal") == 2.5, "Deckelung +2,5 (roh 3,0) %s" % offset("433_mhz", "tag_normal"))
        ck(offset("eddn_atis", "tag_normal") == 1.0 and offset("eddn_atis", "nacht_normal") == 0.0 and offset("mode_s_ehs", "tag_normal") == 0.0, "Quellen/Regime getrennt")
        for i in range(60):
            _S["ep"][("mode_s_ehs", "nacht_inversion")].append({"t": T0 + i, "s": 0.0, "l": 0.0, "d": -4.0})
        ck(offset("mode_s_ehs", "nacht_inversion") == -2.5 and korrigiert("mode_s_ehs", "nacht_inversion", 1.0) == -1.5, "Deckelung -2,5")'''

    new_st_off = '''        ls = lernstand("433_mhz", "tag_normal")
        ck(ls["aktiv"] and abs(offset("433_mhz", "tag_normal", now=T0 + 50) - (49.0 / 69.0) * 2.5) < 0.02, "F-12 Shrinkage bei 49 Ep. %s" % ls)
        ck(lernstand("mode_s_ehs", "tag_normal")["status_text"] == "Lernphase: 0/50 (0 %)", "Lernstand 0/50")
        _S["ep"][("433_mhz", "tag_normal")].append({"t": T0 + 50, "s": 0.0, "l": 3.0, "d": 3.0})
        _S["ep"][("eddn_atis", "tag_normal")].append({"t": T0 + 50, "s": 2.0, "l": 3.0, "d": 1.0})
        ls = lernstand("433_mhz", "tag_normal")
        ck(ls["aktiv"] and ls["status_text"] == "Aktiv (50/50)" and ls["prozent"] == 100, "50 = aktiv %s" % ls)
        ck(abs(offset("433_mhz", "tag_normal", now=T0 + 50) - (50.0 / 70.0) * 2.5) < 0.02, "F-12 Shrinkage bei 50 Ep. %s" % offset("433_mhz", "tag_normal", now=T0 + 50))
        ck(abs(offset("eddn_atis", "tag_normal", now=T0 + 50) - (50.0 / 70.0) * 1.0) < 0.02 and offset("eddn_atis", "nacht_normal") == 0.0 and offset("mode_s_ehs", "tag_normal") == 0.0, "Quellen/Regime getrennt")
        for i in range(60):
            _S["ep"][("mode_s_ehs", "nacht_inversion")].append({"t": T0 + i, "s": 0.0, "l": 0.0, "d": -4.0})
        ck(abs(offset("mode_s_ehs", "nacht_inversion", now=T0 + 60) - (60.0 / 80.0) * (-2.5)) < 0.02 and korrigiert("mode_s_ehs", "nacht_inversion", 1.0, now=T0 + 60) == round(1.0 + (60.0 / 80.0) * (-2.5), 1), "F-12 Deckelung -2,5 mit Shrinkage")'''
    txt = _replace_once(txt, old_st_off, new_st_off, "wetter_mos:selftest_f12")

    return txt, 1


# =============================================================================
# 2. wetter_page.py (F-13 Skill Score in Kachel 4 + F-17 safeUrl & Warnungen)
# =============================================================================
def patch_wetter_page(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    # --- A. F-17: api_antwort reicht wetter_warnungen durch ---
    old_api_m1r = '''        if "mesh1_rohwerte" not in d:
            d["mesh1_rohwerte"] = k3.get("mesh1_rohwerte")'''
    new_api_m1r = '''        if "mesh1_rohwerte" not in d:
            d["mesh1_rohwerte"] = k3.get("mesh1_rohwerte")
        d.setdefault("wetter_warnungen", [])'''
    txt = _replace_once(txt, old_api_m1r, new_api_m1r, "wetter_page:api_antwort_ww")

    # --- B. F-17: safeUrl(u) nach esc(s) einfuegen ---
    old_esc = '''function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&','<':'<','>':'>','"':'"',"'":'&#39;'}[c];});}'''
    new_esc = r'''function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&','<':'<','>':'>','"':'"',"'":'&#39;'}[c];});}
/* wetter-s5-v1 (F-17): safeUrl erlaubt nur https://, http:// und relative /-Pfade */
function safeUrl(u){if(!u)return '';var s=String(u).trim();if(!s)return '';return /^(https?:\/\/|\/(?!\/))/i.test(s)?s:'';}'''
    txt = _replace_once(txt, old_esc, new_esc, "wetter_page:safeUrl_def")

    # --- C. F-17: Alle 3 dynamischen URL-Sinks ueber safeUrl() absichern + Sensor-Warnung in k2 ---
    old_url1 = '''if(so.land_km!=null&&so.land_url){ln+=' · <a href="'+esc(so.land_url)+'" target="_blank" rel="noopener" class="gelb" style="text-decoration:underline">Landung '+n(so.land_km,1)+' km '+esc(so.land_richtung||'')+(so.land_eta_min!=null?' (~'+so.land_eta_min+' Min.)':'')+'</a>';}'''
    new_url1 = '''var _lu=safeUrl(so.land_url);if(so.land_km!=null&&_lu){ln+=' · <a href="'+esc(_lu)+'" target="_blank" rel="noopener" class="gelb" style="text-decoration:underline">Landung '+n(so.land_km,1)+' km '+esc(so.land_richtung||'')+(so.land_eta_min!=null?' (~'+so.land_eta_min+' Min.)':'')+'</a>';}'''
    txt = _replace_once(txt, old_url1, new_url1, "wetter_page:safeUrl_land")

    old_url2 = '''if(xv.osm_url)dk='<a href="'+esc(xv.osm_url)+'" target="_blank" rel="noopener" style="color:#7dd3fc">'+dk+'</a>';'''
    new_url2 = '''var _ou=safeUrl(xv.osm_url);if(_ou)dk='<a href="'+esc(_ou)+'" target="_blank" rel="noopener" style="color:#7dd3fc">'+dk+'</a>';'''
    txt = _replace_once(txt, old_url2, new_url2, "wetter_page:safeUrl_osm1")

    old_url3 = '''if(zl0.osm_url)ztxt+=' · <a href="'+esc(zl0.osm_url)+'" target="_blank" rel="noopener" style="color:#7dd3fc">Karte</a>';'''
    new_url3 = '''var _zu=safeUrl(zl0.osm_url);if(_zu)ztxt+=' · <a href="'+esc(_zu)+'" target="_blank" rel="noopener" style="color:#7dd3fc">Karte</a>';'''
    txt = _replace_once(txt, old_url3, new_url3, "wetter_page:safeUrl_osm2")

    old_k2_top = '''function k2(k){var h='<div class="title">📡 Sensor-Ampel <span class="small">Was liefert gerade?</span>'+(k&&k.regime_name?bd(k.regime_name,'bl'):'')+'</div>';'''
    new_k2_top = '''function k2(k){var h='<div class="title">📡 Sensor-Ampel <span class="small">Was liefert gerade?</span>'+(k&&k.regime_name?bd(k.regime_name,'bl'):'')+'</div>';
var _ws=(D&&D.wetter_warnungen)||[];for(var _wi=0;_wi<_ws.length;_wi++){if(_ws[_wi]&&_ws[_wi].typ==='sensor')h+=zl(esc(_ws[_wi].t),'gelb');}'''
    txt = _replace_once(txt, old_k2_top, new_k2_top, "wetter_page:k2_sensor_warn")

    # --- D. F-13 (Skill Score in Kachel 4) + F-17 (MOS-Skill-Warnung in Kachel 4) ---
    old_vgl_js = '''if(dm>0.01){out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (−'+n(dm,1)+' °C besser)'+ht,'gruen');}
else if(dm<-0.01){out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (+'+n(Math.abs(dm),1)+' °C schlechter)'+ht,'gelb');}
else{out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (gleich)'+ht,'');}}
else if(v.n_eval>0){out+=zl('Roh-Fehler '+n(v.mae_roh_c,1)+' °C · noch Lernphase (aktiv ab 50 Episoden)','grau');}
else{out+=zl('Wird ab dem nächsten Online-Lernlauf gemessen','grau');}
if(fq&&fq.n_eval>0){if(fq.aktiv){var fdm=Number(fq.delta_mae_hpa||0);
if(fdm>0.01){out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (−'+n(fdm,1)+' hPa)','gruen');}
else if(fdm<-0.01){out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (+'+n(Math.abs(fdm),1)+' hPa)','gelb');}
else{out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (gleich)','');}}
else{out+=zl('Forst-QNH: Roh-Fehler '+n(fq.mae_roh_hpa,1)+' hPa · noch Lernphase (ab 50 Ep.)','grau');}}'''

    new_vgl_js = '''var ss='';if(v.skill_pers!=null)ss+=' · SS '+(v.skill_pers>=0?'+':'−')+n(Math.abs(v.skill_pers),2)+' (Pers.)';if(v.skill_roh!=null)ss+=' · '+(v.skill_roh>=0?'+':'−')+n(Math.abs(v.skill_roh),2)+' (Roh)';
if(dm>0.01){out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (−'+n(dm,1)+' °C besser)'+ht+ss,'gruen');}
else if(dm<-0.01){out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (+'+n(Math.abs(dm),1)+' °C schlechter)'+ht+ss,'gelb');}
else{out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (gleich)'+ht+ss,'');}}
else if(v.n_eval>0){out+=zl('Roh-Fehler '+n(v.mae_roh_c,1)+' °C · noch Lernphase (ab 10 Ep.)','grau');}
else{out+=zl('Wird ab dem nächsten Online-Lernlauf gemessen','grau');}
if(fq&&fq.n_eval>0){if(fq.aktiv){var fdm=Number(fq.delta_mae_hpa||0),fss='';
if(fq.skill_pers!=null)fss+=' · SS '+(fq.skill_pers>=0?'+':'−')+n(Math.abs(fq.skill_pers),2)+' (Pers.)';
if(fq.skill_roh!=null)fss+=' · '+(fq.skill_roh>=0?'+':'−')+n(Math.abs(fq.skill_roh),2)+' (Roh)';
if(fdm>0.01){out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (−'+n(fdm,1)+' hPa)'+fss,'gruen');}
else if(fdm<-0.01){out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (+'+n(Math.abs(fdm),1)+' hPa)'+fss,'gelb');}
else{out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (gleich)'+fss,'');}}
else{out+=zl('Forst-QNH: Roh-Fehler '+n(fq.mae_roh_hpa,1)+' hPa · noch Lernphase (ab 10 Ep.)','grau');}}'''
    txt = _replace_once(txt, old_vgl_js, new_vgl_js, "wetter_page:vglBlock_f13")

    old_k4_top = '''function k4(k){var lt=lehr(k),h='<div class="title">🧪 Lernfortschritt · Kalibrierung <span class="small">Regime-MOS</span>'+bd(lt[0],lt[1])+'</div>';'''
    new_k4_top = '''function k4(k){var lt=lehr(k),h='<div class="title">🧪 Lernfortschritt · Kalibrierung <span class="small">Regime-MOS</span>'+bd(lt[0],lt[1])+'</div>';
var _wm=(D&&D.wetter_warnungen)||[];for(var _mi=0;_mi<_wm.length;_mi++){if(_wm[_mi]&&_wm[_mi].typ==='mos_skill')h+=zl(esc(_wm[_mi].t),'gelb');}'''
    txt = _replace_once(txt, old_k4_top, new_k4_top, "wetter_page:k4_skill_warn")

    return txt, 1


# =============================================================================
# 3. dashboard.py (F-12 Shrinkage+Zeitabklang + F-13 Skill Score + MAD/Drucksturz-Filter in _fq_lernen)
# =============================================================================
def patch_dashboard(txt: str) -> tuple[str, int]:
    if MARKER in txt:
        return txt, 0

    old_fq_off = '''    def _fq_offset_roh(r):
        ep = _fq_laden()
        ds = [x[1] for x in ep.get(r) or []]
        m = _fq_median(ds)
        return None if m is None else max(-_FQ_OFFSET_MAX, min(_FQ_OFFSET_MAX, m))

    def _fq_offset(r):
        ep = _fq_laden()
        if len(ep.get(r) or []) < _FQ_AKTIV_AB:
            return 0.0
        o = _fq_offset_roh(r)
        return o if o is not None else 0.0'''

    new_fq_off = '''    # wetter-s5-v1 (F-12 + F-13): Shrinkage + 30-Tage-Halbwertszeit + Skill Score + MAD/Drucksturz-Filter
    _FQ_SHRINK_AB = 10
    _FQ_SHRINK_K = 20.0
    _FQ_HALBWERT_T = 30.0
    _FQ_MAD_K = 3.5
    _FQ_MAD_MIN_HPA = 1.5
    _FQ_STURZ_HPA_3H = 3.0

    def _fq_wmedian(pairs):
        pts = sorted((float(v), float(w)) for v, w in (pairs or []) if _fwf_num(v) is not None and _fwf_num(w) is not None and float(w) > 0.0)
        if not pts:
            return None
        tot = sum(w for _v, w in pts)
        if tot <= 0.0:
            return None
        half, acc = 0.5 * tot, 0.0
        for v, w in pts:
            acc += w
            if acc >= half:
                return v
        return pts[-1][0]

    def _fq_skill_score(mae_m, mae_r):
        try:
            mm, mr = _fwf_num(mae_m), _fwf_num(mae_r)
            if mm is None or mr is None or mr <= 1e-9:
                return None
            return round(1.0 - mm / mr, 3)
        except Exception:
            return None

    def _fq_offset_roh(r, now=None):
        ep = _fq_laden()
        xs = ep.get(r) or []
        if not xs:
            return None
        ref = float(now) if now is not None else max(float(t) for t, _d in xs)
        pairs = [(d, 0.5 ** (max(0.0, (ref - float(t)) / 86400.0) / _FQ_HALBWERT_T)) for t, d in xs]
        m = _fq_wmedian(pairs)
        return None if m is None else max(-_FQ_OFFSET_MAX, min(_FQ_OFFSET_MAX, m))

    def _fq_offset(r, now=None):
        ep = _fq_laden()
        n = len(ep.get(r) or [])
        if n < _FQ_SHRINK_AB:
            return 0.0
        o = _fq_offset_roh(r, now=now)
        if o is None:
            return 0.0
        eff = (float(n) / (float(n) + _FQ_SHRINK_K)) * o
        return round(max(-_FQ_OFFSET_MAX, min(_FQ_OFFSET_MAX, eff)), 4)'''
    txt = _replace_once(txt, old_fq_off, new_fq_off, "dashboard:_fq_offset_f12")

    old_fq_lern = '''            r = _fq_regime(d, now)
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
            _FQ["met"] = met_all
            ep[r].append((now, round(delta, 3)))
            if len(ep[r]) > _FQ_MAX_N:
                del ep[r][0:len(ep[r]) - _FQ_MAX_N]
            _FQ["lern_t"] = now
            return True'''

    new_fq_lern = '''            # F-13: Drucksturz-Filter (starke Front >= 3,0 hPa/3h sperrt Lernaufnahme)
            _tend = b.get("tendenz")
            if isinstance(_tend, dict) and not _tend.get("vorlaeufig") and _tend.get("d3") is not None and abs(float(_tend["d3"])) >= _FQ_STURZ_HPA_3H:
                return False
            r = _fq_regime(d, now)
            ist_aktiv = len(ep.get(r) or []) >= _FQ_SHRINK_AB
            o_vorher = _fq_offset(r, now=now)
            err_roh = abs(delta)
            err_kal = abs(delta - o_vorher)
            _prev_eq = _FQ.get("last_eddn")
            err_pers = abs(float(_prev_eq) - eq) if _prev_eq is not None else None
            _FQ["last_eddn"] = eq
            hit_roh = 1 if err_roh <= _FQ_HIT_HPA else 0
            hit_kal = 1 if err_kal <= _FQ_HIT_HPA else 0
            met_all = _FQ.get("met") or _fq_neu_met()
            mr = met_all.setdefault(r, {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0, "win": []})
            nv_neu = int(mr.get("n_vgl") or 0) + (1 if ist_aktiv else 0)
            hr_neu = int(mr.get("hits_roh") or 0) + (hit_roh if ist_aktiv else 0)
            hk_neu = int(mr.get("hits_kal") or 0) + (hit_kal if ist_aktiv else 0)
            er_neu = float(mr.get("err_roh_sum") or 0.0) + (err_roh if ist_aktiv else 0.0)
            ek_neu = float(mr.get("err_kal_sum") or 0.0) + (err_kal if ist_aktiv else 0.0)
            # F-13: MAD-Ausreisserfilter erst NACH Auswertung (analog F-06) vor Aufnahme in ep[r] / DB
            mad_skip = False
            if len(ep.get(r) or []) >= 10:
                _ds = [x[1] for x in ep[r]]
                _m = _fq_median(_ds)
                _md = _fq_median([abs(x - _m) for x in _ds]) if _m is not None else None
                if _m is not None and abs(delta - _m) > max(_FQ_MAD_K * 1.4826 * (_md or 0.0), _FQ_MAD_MIN_HPA):
                    mad_skip = True
            con = _fq_con(rw=True)
            if con is None:
                return False
            try:
                with con:
                    _fq_ensure_cols(con)
                    if not mad_skip:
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
                win.append((round(err_roh, 4), round(err_kal, 4), hit_roh, hit_kal, round(err_pers, 4) if err_pers is not None else None))
                if len(win) > _FQ_EVAL_WIN_N:
                    del win[0:len(win) - _FQ_EVAL_WIN_N]
            _FQ["met"] = met_all
            _FQ["lern_t"] = now
            if mad_skip:
                return False
            ep[r].append((now, round(delta, 3)))
            if len(ep[r]) > _FQ_MAX_N:
                del ep[r][0:len(ep[r]) - _FQ_MAX_N]
            return True'''
    txt = _replace_once(txt, old_fq_lern, new_fq_lern, "dashboard:_fq_lernen_f13")

    old_fq_k4_vgl = '''                aktiv = n >= _FQ_AKTIV_AB
                if aktiv:
                    fq_akt_n += 1
                o = _fq_offset_roh(r)'''
    new_fq_k4_vgl = '''                aktiv = n >= _FQ_SHRINK_AB
                if aktiv:
                    fq_akt_n += 1
                o = _fq_offset(r) if aktiv else _fq_offset_roh(r)'''
    txt = _replace_once(txt, old_fq_k4_vgl, new_fq_k4_vgl, "dashboard:_fq_kachel4_aktiv")

    old_fq_vgl_dict = '''            fq_vgl = {"n_eval": fq_nv_tot, "mae_roh_hpa": fq_mr, "mae_kal_hpa": fq_mk, "delta_mae_hpa": fq_dm,
                      "hit_roh_pct": fq_hr, "hit_kal_pct": fq_hk, "delta_hit_pct": fq_dh,
                      "aktiv": fq_akt_n > 0, "status": fq_st}'''
    new_fq_vgl_dict = '''            _fq_ps = [x[4] for rr in _FQ_REGIME for x in ((met_all.get(rr) or {}).get("win") or []) if len(x) >= 5 and x[4] is not None]
            fq_mp = round(sum(_fq_ps) / len(_fq_ps), 2) if _fq_ps else None
            fq_vgl = {"n_eval": fq_nv_tot, "mae_roh_hpa": fq_mr, "mae_kal_hpa": fq_mk, "mae_pers_hpa": fq_mp, "delta_mae_hpa": fq_dm,
                      "skill_pers": _fq_skill_score(fq_mk, fq_mp), "skill_roh": _fq_skill_score(fq_mk, fq_mr),
                      "hit_roh_pct": fq_hr, "hit_kal_pct": fq_hk, "delta_hit_pct": fq_dh,
                      "aktiv": fq_akt_n > 0, "status": fq_st}'''
    txt = _replace_once(txt, old_fq_vgl_dict, new_fq_vgl_dict, "dashboard:_fq_kachel4_skill")

    return txt, 1


# =============================================================================
# Live-Rollout, _wait_boot, Verifikation & automatischer Rollback
# =============================================================================
def _http_get(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "apply-wetter-s5/1"})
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
                if "safeUrl(" not in html:
                    return rollback("F-17 Regression: safeUrl fehlt auf /wetter")
                if "Mesh-1 / Forst Rohwerte (6 h)" not in html:
                    return rollback("F-07 Regression: Mesh-1 / Forst Rohwerte fehlt auf /wetter")
            if ep == "/api/wetter":
                j = json.loads(body.decode("utf-8", "replace"))
                m1 = j.get("mesh1_nodes") or {}
                if not (m1.get("nur_anzeige_temp_rh") is True and m1.get("median_temp_c") is None and m1.get("median_rh") is None):
                    return rollback("mesh1-mmsc-qnh-v1 Regression in /api/wetter: %s" % m1)
                if not isinstance(j.get("wetter_warnungen"), list):
                    return rollback("F-17 Regression: wetter_warnungen fehlt in /api/wetter")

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

    s1 = load_mod("/workspace/apply-wetter-zentral-s1.py", "s5st_s1")
    s2 = load_mod("/workspace/apply-wetter-zentral-s2.py", "s5st_s2")
    s3 = load_mod("/workspace/apply-wetter-zentral-s3.py", "s5st_s3")
    m1 = load_mod("/workspace/apply-mesh1-mmsc-qnh.py", "s5st_m1")
    p0 = load_mod("/workspace/apply-wetter-p0.py", "s5st_p0")
    s4 = load_mod("/workspace/apply-wetter-s4.py", "s5st_s4")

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

    for fn, fname in ((s4.patch_wetter_mos, "wetter_mos.py"), (s4.patch_wetter_page, "wetter_page.py"),
                      (s4.patch_adsb, "adsb_erweitert.py"), (s4.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)


def _extract_fq_ns(dash_txt: str, db_path: str) -> dict:
    def dedent4(s: str) -> str:
        return "\n".join(ln[4:] if ln.startswith("    ") else ln for ln in s.splitlines())
    i_start = dash_txt.index("    import os as _fwf_os")
    i_end = dash_txt.index("    _FWF_JS", i_start)
    j_start = dash_txt.index('    _FQ_QUELLE = "forst_qnh"')
    j_end = dash_txt.index("    def _fq_kachel3_offset(", j_start)
    ns = {"app": None, "__name__": "fq_s5_test", "DATABASE_PATH": db_path}
    exec(compile(dedent4(dash_txt[i_start:i_end]), "fwf_s5", "exec"), ns)
    ns["_fwf_db"] = lambda: db_path
    exec(compile(dedent4(dash_txt[j_start:j_end]), "fq_s5", "exec"), ns)
    ns["_fq_db"] = lambda: db_path
    return ns


def selftest() -> int:
    passed = 0

    def ck(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError("FEHLER: %s" % msg)
        passed += 1

    with tempfile.TemporaryDirectory(prefix="wetter-s5-st-") as tmp:
        _build_baseline(tmp)
        mos_p = os.path.join(tmp, "wetter_mos.py")
        page_p = os.path.join(tmp, "wetter_page.py")
        dash_p = os.path.join(tmp, "dashboard.py")
        adsb_p = os.path.join(tmp, "adsb_erweitert.py")

        orig_sha = {p: _sha(p) for p in (mos_p, page_p, dash_p)}
        orig_txt = {p: _rd(p) for p in (mos_p, page_p, dash_p)}

        # 1. Erstlauf patchen
        mos1, cm1 = patch_wetter_mos(orig_txt[mos_p])
        page1, cp1 = patch_wetter_page(orig_txt[page_p])
        dash1, cd1 = patch_dashboard(orig_txt[dash_p])
        ck(cm1 == 1 and cp1 == 1 and cd1 == 1, "Erstlauf aendert alle 3 Dateien")

        # 2. Idempotenz
        mos2, cm2 = patch_wetter_mos(mos1)
        page2, cp2 = patch_wetter_page(page1)
        dash2, cd2 = patch_dashboard(dash1)
        ck(cm2 == 0 and cp2 == 0 and cd2 == 0 and mos2 == mos1 and page2 == page1 and dash2 == dash1, "Idempotenz 2. Lauf = 0")

        # 3. Live-Variante _sonde_db_laden
        mos_var = orig_txt[mos_p].replace(
            "hat_temp, last_pkts FROM sonden_log",
            "hat_temp, rx_pkts, pkt_count, temp_pkt_count, wetter_genutzt, last_pkts FROM sonden_log",
        )
        mos_var1, cmv = patch_wetter_mos(mos_var)
        ck(cmv == 1 and MARKER in mos_var1, "Live-Variante _sonde_db_laden kompatibel")

        # 4. Schreiben + py_compile -W error
        for p, t in ((mos_p, mos1), (page_p, page1), (dash_p, dash1)):
            _wr_atomic(p, t)
            py_compile.compile(p, doraise=True)
            r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", p], capture_output=True, text=True)
            ck(r.returncode == 0, "-W error py_compile %s: %s" % (os.path.basename(p), r.stderr))
        print("01 Patch + Idempotenz + Live-Variante + py_compile (-W error) ok")

        # 5. node --check + F-17 safeUrl Unit-Test direkt in Node.js!
        spec_wp = importlib.util.spec_from_file_location("wp_s5", page_p)
        wp = importlib.util.module_from_spec(spec_wp)
        spec_wp.loader.exec_module(wp)
        js_m = re.search(r"<script[^>]*>(.*?)<\/script>", wp.JS, re.S)
        js_code = js_m.group(1) if js_m else wp.JS
        js_f = os.path.join(tmp, "wetter_page_s5.js")
        with open(js_f, "w", encoding="utf-8") as f:
            f.write(js_code)
        r_js = subprocess.run(["node", "--check", js_f], capture_output=True, text=True)
        ck(r_js.returncode == 0, "node --check wetter_page JS: %s" % r_js.stderr)

        # Extrahiere safeUrl aus wp.JS und teste reale XSS-Payloads & valide URLs in Node
        su_m = re.search(r"function safeUrl\(u\)\{.*?\}", js_code)
        ck(su_m is not None, "safeUrl Funktion im JS gefunden")
        node_test = su_m.group(0) + r"""
        const assert = require('assert');
        assert.strictEqual(safeUrl('https://www.openstreetmap.org/?mlat=49.5'), 'https://www.openstreetmap.org/?mlat=49.5');
        assert.strictEqual(safeUrl('http://127.0.0.1:5000/wetter'), 'http://127.0.0.1:5000/wetter');
        assert.strictEqual(safeUrl('/wetter?x=1'), '/wetter?x=1');
        assert.strictEqual(safeUrl('javascript:alert(1)'), '');
        assert.strictEqual(safeUrl('  JaVaScRiPt:alert(1)'), '');
        assert.strictEqual(safeUrl('data:text/html,<script>alert(1)<\/script>'), '');
        assert.strictEqual(safeUrl('vbscript:msgbox(1)'), '');
        assert.strictEqual(safeUrl('//evil.example/phish'), '');
        assert.strictEqual(safeUrl(''), '');
        console.log('SAFEURL_OK');
        """
        r_su = subprocess.run(["node", "-e", node_test], capture_output=True, text=True)
        ck(r_su.returncode == 0 and "SAFEURL_OK" in r_su.stdout, "F-17 safeUrl Node-Test: %s %s" % (r_su.stdout, r_su.stderr))
        print("02 node --check + F-17 safeUrl() XSS-Tests ok")

        # 6. Eingebaute Selftests: wetter_mos, wetter_page, adsb_erweitert
        env_st = dict(os.environ, SONDE_UDP_NO_THREAD="1")
        r_wm = subprocess.run([sys.executable, mos_p, "selftest"], capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_wm.returncode == 0 and "selftest wetterMos ok" in r_wm.stdout, "wetter_mos selftest: %s %s" % (r_wm.stdout[-300:], r_wm.stderr[-300:]))
        r_wp = subprocess.run([sys.executable, page_p], capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_wp.returncode == 0 and "selftest wetterPage ok" in r_wp.stdout, "wetter_page selftest: %s %s" % (r_wp.stdout[-300:], r_wp.stderr[-300:]))
        r_ad = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import adsb_erweitert as a; print(a.selftest())" % tmp],
                              capture_output=True, text=True, env=env_st, cwd=tmp)
        ck(r_ad.returncode == 0 and "adsbPro selbsttest ok" in r_ad.stdout, "adsb_erweitert selftest: %s %s" % (r_ad.stdout[-300:], r_ad.stderr[-300:]))
        print("03 Eingebaute Selftests (wetter_mos + wetter_page + adsb_erweitert) ok")

        # Lade gepatchtes wetter_mos fuer Detail-Tests
        sys.path.insert(0, tmp)
        spec_wm = importlib.util.spec_from_file_location("wm_s5", mos_p)
        wm = importlib.util.module_from_spec(spec_wm)
        spec_wm.loader.exec_module(wm)

        T0 = 1798030000.0
        db_p = os.path.join(tmp, "s5_test.db")
        wm.laden(db_p, T0)

        # 7. F-12: Empirical-Bayes-Shrinkage (n=9, 10, 20, 100) + 30-Tage-Halbwertszeit
        wm.reset_kalibrierung(db_p)
        dq = wm._S["ep"][("433_mhz", "tag_normal")]
        for i in range(9):
            dq.append({"t": T0, "s": 0.0, "l": 2.0, "d": 2.0})
        ck(wm.offset("433_mhz", "tag_normal", now=T0) == 0.0, "F-12 n=9 -> 0.0")
        dq.append({"t": T0, "s": 0.0, "l": 2.0, "d": 2.0})
        ck(abs(wm.offset("433_mhz", "tag_normal", now=T0) - (10.0 / 30.0) * 2.0) < 1e-4, "F-12 n=10 -> 1/3 * 2.0")
        for i in range(10):
            dq.append({"t": T0, "s": 0.0, "l": 2.0, "d": 2.0})
        ck(abs(wm.offset("433_mhz", "tag_normal", now=T0) - (20.0 / 40.0) * 2.0) < 1e-4, "F-12 n=20 -> 0.5 * 2.0")
        for i in range(80):
            dq.append({"t": T0, "s": 0.0, "l": 2.0, "d": 2.0})
        ck(abs(wm.offset("433_mhz", "tag_normal", now=T0) - (100.0 / 120.0) * 2.0) < 1e-4, "F-12 n=100 -> 5/6 * 2.0")
        # 30-Tage-Halbwertszeit: 10 alte Episoden (90 Tage alt, w=0.125 -> Summe 1.25, d=0.0) vs 5 frische Episoden (0 Tage, w=1.0 -> Summe 5.0, d=2.0) -> gewichteter Median = 2.0!
        dq.clear()
        for i in range(10):
            dq.append({"t": T0 - 90 * 86400.0, "s": 0.0, "l": 0.0, "d": 0.0})
        for i in range(5):
            dq.append({"t": T0, "s": 0.0, "l": 2.0, "d": 2.0})
        ck(wm.offset_roh("433_mhz", "tag_normal", now=T0) == 2.0, "F-12 30-Tage-Halbwertszeit dominiert frische Werte")
        print("04 F-12 Empirical-Bayes-Shrinkage (n=9/10/20/100) + 30-Tage-Halbwertszeit ok")

        # 8. F-13: Skill Score (positiv, negativ, MAE_pers==0 -> None) + _fq_lernen() MAD & Drucksturz-Filter
        ck(wm.skill_score(0.5, 1.0) == 0.5, "F-13 SS positiv")
        ck(wm.skill_score(1.5, 1.0) == -0.5, "F-13 SS negativ")
        ck(wm.skill_score(0.5, 0.0) is None and wm.skill_score(None, 1.0) is None, "F-13 SS div/0 -> None")

        db_fq = os.path.join(tmp, "fq_s5.db")
        ns = _extract_fq_ns(dash1, db_fq)
        ns["_fq_reset"]()
        fake_d = {"kachel2": {"regime": "tag_normal", "boden": {"quellen": [{"key": "eddn_atis", "qc": "OK", "wert": {"qnh": 1024.0}}]}}}
        # Drucksturz >= 3.0 hPa/3h -> blockiert!
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1024.5, "pressure_hpa": 976.3, "tendenz": {"d3": -3.5, "vorlaeufig": False}}
        ns["_FQ"]["lern_t"] = 0.0
        ck(ns["_fq_lernen"](fake_d, T0) is False and len(ns["_FQ"]["ep"]["tag_normal"]) == 0, "F-13 Drucksturz blockiert _fq_lernen")
        # 12 normale Episoden -> aktiv ab 10, dann MAD-Ausreisser (+8 hPa) -> bewertet aber NICHT in ep aufgenommen!
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1024.5, "pressure_hpa": 976.3, "tendenz": {"d3": -0.5, "vorlaeufig": False}}
        for i in range(12):
            ns["_FQ"]["lern_t"] = 0.0
            ns["_fq_lernen"](fake_d, T0 + (i + 1) * 3600.0)
        nv_b = ns["_FQ"]["met"]["tag_normal"]["n_vgl"]
        ep_b = len(ns["_FQ"]["ep"]["tag_normal"])
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1032.5, "pressure_hpa": 984.0, "tendenz": {"d3": -0.2, "vorlaeufig": False}}
        ns["_FQ"]["lern_t"] = 0.0
        res_mad = ns["_fq_lernen"](fake_d, T0 + 20 * 3600.0)
        ck(res_mad is False and ns["_FQ"]["met"]["tag_normal"]["n_vgl"] == nv_b + 1 and len(ns["_FQ"]["ep"]["tag_normal"]) == ep_b,
           "F-13 _fq_lernen MAD-Filter: res=%s nv=%d->%d ep=%d->%d" % (res_mad, nv_b, ns["_FQ"]["met"]["tag_normal"]["n_vgl"], ep_b, len(ns["_FQ"]["ep"]["tag_normal"])))
        print("05 F-13 Skill Score (pos/neg/div0) + _fq_lernen() MAD & Drucksturz-Filter ok")

        # 9. F-17: Warnhinweise auf /wetter (> 6 h Frozen & MAE_kal > MAE_roh + 0.2 C)
        wm._S["qc_seit"].clear()
        wm._S["hist"]["433_mhz"].clear()
        wm._S["hist"]["433_mhz"].append((T0 - 7 * 3600.0, 5.0))
        wm._S["hist"]["433_mhz"].append((T0 - 60.0, 5.0))
        k2_f = {"boden": {"quellen": [{"key": "433_mhz", "name": "433 MHz", "qc": "Frozen"}]}, "mitte": {"quellen": []}, "jet": {"quellen": []}}
        k4_bad = {"vergleich": {"aktiv": True, "mae_roh_c": 1.0, "mae_kal_c": 1.35, "mae_roh_100_c": 1.0, "mae_kal_100_c": 1.35}}
        ww = wm.wetter_warnungen(k2_f, k4_bad, None, now=T0)
        typs = {w["typ"] for w in ww}
        ck("sensor" in typs and "mos_skill" in typs, "F-17 Warnungen >6h Frozen & negativer Skill: %s" % ww)
        print("06 F-17 Warnhinweise (> 6 h Frozen + MAE_kal > MAE_roh + 0.2 C) ok")

        # 10. Rollback-Test bitgenau
        bdir = os.path.join(tmp, "backup_test")
        os.makedirs(bdir, exist_ok=True)
        for p in (mos_p, page_p, dash_p):
            with open(os.path.join(bdir, os.path.basename(p)), "w", encoding="utf-8") as f:
                f.write(orig_txt[p])
        for p in (mos_p, page_p, dash_p):
            shutil.copy2(os.path.join(bdir, os.path.basename(p)), p)
            ck(_sha(p) == orig_sha[p], "Rollback bitgenau: %s" % os.path.basename(p))
        print("07 Rollback-Test bitgenau ok")

    print("SELFTEST OK: %d Pruefungen bestanden (%s)" % (passed, MARKER))
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    sys.exit(apply_live())
