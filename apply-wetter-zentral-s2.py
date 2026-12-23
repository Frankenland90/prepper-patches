#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-zentral-s2.py  (Marker wetter-zentral-s2)

Frank 23.12.2026 (Stufe 2): Echter Vorher-Nachher-Lernbeweis auf /wetter (auf Basis von Stufe 1).
  - wetter_mos.py:
      * Bei jeder Lern-Episode (vor Aufnahme in dq, echt out-of-sample):
        Roh-Fehler abs(s - lc) & Hit-Rate roh vs. kalibrierter Fehler abs(pred - lc) & Hit-Rate kalibriert.
      * Sichere SQLite-Migration (ALTER TABLE wetter_mos_regime) fuer n_vgl, hits_roh, hits_kal,
        err_roh_sum, err_kal_sum; Altbestaende behalten ihre Episoden ohne erfundene Werte; Reset loescht mit.
      * kalibrierung() liefert Gesamt-Block "vergleich" + pro Quelle x Regime mae_roh_c, mae_kal_c,
        delta_mae_c, hit_roh, hit_kal, n_vgl.
  - dashboard.py (Forst-QNH):
      * Echter Vorher-Nachher-Vergleich in hPa fuer forst_qnh_mos (err_roh_hpa, err_kal_hpa +
        Tabelle forst_qnh_mos_regime mit sicherer Migration & Reset).
      * kachel4 enthaelt forst_qnh_vergleich (und vergleich.forst_qnh) sowie pro Regime mae_roh_hpa/mae_kal_hpa/delta_mae_hpa.
  - wetter_page.py (wetterpage-4 -> wetterpage-5):
      * In Kachel 4 direkt unter "Trefferquote" immer sichtbar: "Vorher vs. Nachher" (Temperatur in °C +
        Trefferquote in % sowie ggf. Forst-QNH in hPa); klare Anzeige fuer Leerzustand, Lernphase (< 50 Ep.)
        und echte Verbesserung (gruen).
      * In der zugeklappten Tabelle "Lernphase je Quelle x Regime" kompakte Unterzeile mit Delta-Fehler
        in der Offset-Spalte (kein horizontaler Ueberlauf auf 360-390 px).
  - fullcheck.sh: DASH_SHA16 und DASH_BYTES automatisch auf den neuen Stand von dashboard.py aktualisiert.
  - Keine Neustart-Sperre. Backup, automatischer Rollback, fmg:fmg, idempotent.

Aufruf:
  sudo python3 /tmp/apply-wetter-zentral-s2.py
  python3 apply-wetter-zentral-s2.py --selftest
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

MARKER = "wetter-zentral-s2"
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


def _run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def _chown_owner(path: str) -> None:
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


# ------------------------------------------------------------------ 1. wetter_mos.py
MOS_ENSURE_HELPER = '''
# ===== wetterZentralS2: Vorher-Nachher-Spalten in wetter_mos_regime sicher nachruesten =====
_MOS_VGL_COLS = (
    ("n_vgl", "INTEGER NOT NULL DEFAULT 0"),
    ("hits_roh", "INTEGER NOT NULL DEFAULT 0"),
    ("hits_kal", "INTEGER NOT NULL DEFAULT 0"),
    ("err_roh_sum", "REAL NOT NULL DEFAULT 0"),
    ("err_kal_sum", "REAL NOT NULL DEFAULT 0"),
)


def _mos_ensure_cols(con):
    """Migriert bestehende wetter_mos_regime-Tabellen ohne Datenverlust um die Vorher-Nachher-Spalten."""
    try:
        vorh = {r[1] for r in con.execute("PRAGMA table_info(wetter_mos_regime)").fetchall()}
        for col, typ in _MOS_VGL_COLS:
            if col not in vorh:
                try:
                    con.execute("ALTER TABLE wetter_mos_regime ADD COLUMN %s %s" % (col, typ))
                except Exception:
                    pass
    except Exception:
        pass


def _mos_neu_met():
    return {"n_eval": 0, "hits": 0, "brier_sum": 0.0,
            "n_vgl": 0, "hits_roh": 0, "hits_kal": 0,
            "err_roh_sum": 0.0, "err_kal_sum": 0.0}
'''


def patch_mos(txt: str) -> tuple[str, int]:
    if "# ===== wetterZentralS2:" in txt:
        return txt, 0

    out = txt
    # 1. _neu_state met dict
    out = _replace_once(
        out,
        '            "met": {(q, r): {"n_eval": 0, "hits": 0, "brier_sum": 0.0} for q in QUELLEN for r in REGIME},',
        '            "met": {(q, r): _mos_neu_met() for q in QUELLEN for r in REGIME},',
        "wetter_mos._neu_state",
    )
    # 2. Insert helper before def _neu_state():
    out = _replace_once(
        out,
        "def _neu_state():",
        MOS_ENSURE_HELPER.lstrip("\n") + "\n\ndef _neu_state():",
        "wetter_mos.helper",
    )
    # 3. init_db: call _mos_ensure_cols(con)
    out = _replace_once(
        out,
        "                try:\n                    _sonde_ensure_cols(con)\n                except Exception:\n                    pass",
        "                try:\n                    _mos_ensure_cols(con)\n                except Exception:\n                    pass\n"
        "                try:\n                    _sonde_ensure_cols(con)\n                except Exception:\n                    pass",
        "wetter_mos.init_db",
    )
    # 4. laden: load new columns
    out = _replace_once(
        out,
        '                for q, r, ne, hi, bs in con.execute("SELECT quelle, regime, n_eval, hits, brier_sum FROM wetter_mos_regime").fetchall():\n'
        '                    if (q, r) in st["met"]:\n'
        '                        st["met"][(q, r)] = {"n_eval": int(ne or 0), "hits": int(hi or 0), "brier_sum": float(bs or 0.0)}',
        '                for row in con.execute("SELECT quelle, regime, n_eval, hits, brier_sum, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum FROM wetter_mos_regime").fetchall():\n'
        '                    q, r, ne, hi, bs, nv, hr, hk, er, ek = row\n'
        '                    if (q, r) in st["met"]:\n'
        '                        st["met"][(q, r)] = {\n'
        '                            "n_eval": int(ne or 0), "hits": int(hi or 0), "brier_sum": float(bs or 0.0),\n'
        '                            "n_vgl": int(nv or 0), "hits_roh": int(hr or 0), "hits_kal": int(hk or 0),\n'
        '                            "err_roh_sum": float(er or 0.0), "err_kal_sum": float(ek or 0.0),\n'
        '                        }',
        "wetter_mos.laden",
    )
    # 5. _flush: ensure cols + save new columns
    out = _replace_once(
        out,
        '                    for s in _SQL:\n'
        '                        con.execute(s)\n'
        '                    for e in pend:',
        '                    for s in _SQL:\n'
        '                        con.execute(s)\n'
        '                    _mos_ensure_cols(con)\n'
        '                    for e in pend:',
        "wetter_mos._flush.ensure",
    )
    out = _replace_once(
        out,
        '                        con.execute("INSERT INTO wetter_mos_regime (quelle, regime, n, offset_c, mad_c, n_eval, hits, brier_sum, aktualisiert) VALUES (?,?,?,?,?,?,?,?,?) "\n'
        '                                    "ON CONFLICT(quelle, regime) DO UPDATE SET n=excluded.n, offset_c=excluded.offset_c, mad_c=excluded.mad_c, n_eval=excluded.n_eval, "\n'
        '                                    "hits=excluded.hits, brier_sum=excluded.brier_sum, aktualisiert=excluded.aktualisiert",\n'
        '                                    (q, r, len(dq), o, _mad([e["d"] for e in dq]), m["n_eval"], m["hits"], m["brier_sum"], now))',
        '                        con.execute("INSERT INTO wetter_mos_regime (quelle, regime, n, offset_c, mad_c, n_eval, hits, brier_sum, "\n'
        '                                    "n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum, aktualisiert) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "\n'
        '                                    "ON CONFLICT(quelle, regime) DO UPDATE SET n=excluded.n, offset_c=excluded.offset_c, mad_c=excluded.mad_c, "\n'
        '                                    "n_eval=excluded.n_eval, hits=excluded.hits, brier_sum=excluded.brier_sum, "\n'
        '                                    "n_vgl=excluded.n_vgl, hits_roh=excluded.hits_roh, hits_kal=excluded.hits_kal, "\n'
        '                                    "err_roh_sum=excluded.err_roh_sum, err_kal_sum=excluded.err_kal_sum, aktualisiert=excluded.aktualisiert",\n'
        '                                    (q, r, len(dq), o, _mad([e["d"] for e in dq]), m["n_eval"], m["hits"], m["brier_sum"],\n'
        '                                     int(m.get("n_vgl") or 0), int(m.get("hits_roh") or 0), int(m.get("hits_kal") or 0),\n'
        '                                     float(m.get("err_roh_sum") or 0.0), float(m.get("err_kal_sum") or 0.0), now))',
        "wetter_mos._flush.upsert",
    )
    # 6. reset_kalibrierung
    out = _replace_once(
        out,
        '                _S["met"][k] = {"n_eval": 0, "hits": 0, "brier_sum": 0.0}',
        '                _S["met"][k] = _mos_neu_met()',
        "wetter_mos.reset",
    )
    # 7. lernen: record Vorher-Nachher out-of-sample before dq.append(e)
    out = _replace_once(
        out,
        '                met["n_eval"] += 1\n'
        '                met["hits"] += 1 if abs(pred - lc) <= HIT_C else 0\n'
        '                met["brier_sum"] += (p_frost - (1.0 if lc <= 0 else 0.0)) ** 2',
        '                err_roh = abs(s - lc)\n'
        '                err_kal = abs(pred - lc)\n'
        '                hit_roh = 1 if err_roh <= HIT_C else 0\n'
        '                hit_kal = 1 if err_kal <= HIT_C else 0\n'
        '                met["n_eval"] += 1\n'
        '                met["hits"] += hit_kal\n'
        '                met["brier_sum"] += (p_frost - (1.0 if lc <= 0 else 0.0)) ** 2\n'
        '                met["n_vgl"] = int(met.get("n_vgl") or 0) + 1\n'
        '                met["hits_roh"] = int(met.get("hits_roh") or 0) + hit_roh\n'
        '                met["hits_kal"] = int(met.get("hits_kal") or 0) + hit_kal\n'
        '                met["err_roh_sum"] = float(met.get("err_roh_sum") or 0.0) + err_roh\n'
        '                met["err_kal_sum"] = float(met.get("err_kal_sum") or 0.0) + err_kal',
        "wetter_mos.lernen",
    )
    # 8. kalibrierung: per-regime fields + top-level vergleich
    old_kal = (
        '                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r],\n'
        '                                offset_c=round(o, 2) if (o is not None and ls["aktiv"]) else None, offset_lernend_c=round(o, 2) if o is not None else None,\n'
        '                                mad_c=_mad([e["d"] for e in _S["ep"][(q, r)]]), n_eval=m["n_eval"],\n'
        '                                hit_rate=round(m["hits"] / m["n_eval"], 3) if m["n_eval"] else None, brier=round(m["brier_sum"] / m["n_eval"], 4) if m["n_eval"] else None))\n'
        '        prz = int(summe * 100 // (AKTIV_AB * len(reg)))\n'
        '        n_akt = sum(1 for x in reg if x["aktiv"])\n'
        '        ne = sum(x["n_eval"] for x in reg)\n'
        '        hits = sum(_S["met"][k]["hits"] for k in _S["met"])\n'
        '        bs = sum(_S["met"][k]["brier_sum"] for k in _S["met"])\n'
        '        stufe = "reif" if n_akt == len(reg) else ("teilweise aktiv" if n_akt else "Lernphase")\n'
        '        g, grund = lehrer_sperre(now)\n'
        '        return {"regime": reg, "reifegrad": {"prozent": prz, "aktiv": n_akt, "gesamt": len(reg), "stufe": stufe,\n'
        '                                              "text": "Vertrauens-Reifegrad %d %% · %d/%d Regime aktiv (%s)" % (prz, n_akt, len(reg), stufe)},\n'
        '                "hit_rate": round(hits / ne, 3) if ne else None, "brier": round(bs / ne, 4) if ne else None, "n_eval": ne,\n'
        '                "lehrer": {"gesperrt": g, "grund": grund}, "letzter_lauf": zeit_txt(_S["letzter_lauf"]) if _S.get("letzter_lauf") else "–",\n'
        '                "grenzen": {"offset_max_c": OFFSET_MAX_C, "aktiv_ab": AKTIV_AB, "episoden_n": EPISODEN_N, "frisch_min": FRISCH_S // 60, "front_c_pro_h": FRONT_C_PRO_H},\n'
        '                "reset": "reset_kalibrierung"}'
    )
    new_kal = (
        '                nv = int(m.get("n_vgl") or 0)\n'
        '                mr = round(float(m.get("err_roh_sum") or 0.0) / nv, 2) if nv else None\n'
        '                mk = round(float(m.get("err_kal_sum") or 0.0) / nv, 2) if nv else None\n'
        '                hr = round(int(m.get("hits_roh") or 0) / nv, 3) if nv else None\n'
        '                hk = round(int(m.get("hits_kal") or 0) / nv, 3) if nv else None\n'
        '                dm = round(mr - mk, 2) if (mr is not None and mk is not None) else None\n'
        '                reg.append(dict(ls, quelle=q, quelle_name=QUELLEN_NAME[q], regime=r, regime_name=REGIME_NAME[r],\n'
        '                                offset_c=round(o, 2) if (o is not None and ls["aktiv"]) else None, offset_lernend_c=round(o, 2) if o is not None else None,\n'
        '                                mad_c=_mad([e["d"] for e in _S["ep"][(q, r)]]), n_eval=m["n_eval"],\n'
        '                                n_vgl=nv, mae_roh_c=mr, mae_kal_c=mk, delta_mae_c=dm, hit_roh=hr, hit_kal=hk,\n'
        '                                hit_rate=round(m["hits"] / m["n_eval"], 3) if m["n_eval"] else None, brier=round(m["brier_sum"] / m["n_eval"], 4) if m["n_eval"] else None))\n'
        '        prz = int(summe * 100 // (AKTIV_AB * len(reg)))\n'
        '        n_akt = sum(1 for x in reg if x["aktiv"])\n'
        '        ne = sum(x["n_eval"] for x in reg)\n'
        '        hits = sum(_S["met"][k]["hits"] for k in _S["met"])\n'
        '        bs = sum(_S["met"][k]["brier_sum"] for k in _S["met"])\n'
        '        nv_tot = sum(int(_S["met"][k].get("n_vgl") or 0) for k in _S["met"])\n'
        '        er_tot = sum(float(_S["met"][k].get("err_roh_sum") or 0.0) for k in _S["met"])\n'
        '        ek_tot = sum(float(_S["met"][k].get("err_kal_sum") or 0.0) for k in _S["met"])\n'
        '        hr_tot = sum(int(_S["met"][k].get("hits_roh") or 0) for k in _S["met"])\n'
        '        hk_tot = sum(int(_S["met"][k].get("hits_kal") or 0) for k in _S["met"])\n'
        '        v_mr = round(er_tot / nv_tot, 2) if nv_tot else None\n'
        '        v_mk = round(ek_tot / nv_tot, 2) if nv_tot else None\n'
        '        v_dm = round(v_mr - v_mk, 2) if (v_mr is not None and v_mk is not None) else None\n'
        '        v_hr = round(hr_tot * 100.0 / nv_tot, 1) if nv_tot else None\n'
        '        v_hk = round(hk_tot * 100.0 / nv_tot, 1) if nv_tot else None\n'
        '        v_dh = round(v_hk - v_hr, 1) if (v_hr is not None and v_hk is not None) else None\n'
        '        if nv_tot == 0:\n'
        '            v_st = "noch zu wenige Daten"\n'
        '        elif n_akt == 0:\n'
        '            v_st = "warte auf erste aktive Quelle"\n'
        '        elif v_dm is not None and v_dm > 0.01:\n'
        '            v_st = "besser"\n'
        '        elif v_dm is not None and v_dm < -0.01:\n'
        '            v_st = "schlechter"\n'
        '        else:\n'
        '            v_st = "gleich"\n'
        '        vergleich = {"n_eval": nv_tot, "mae_roh_c": v_mr, "mae_kal_c": v_mk, "delta_mae_c": v_dm,\n'
        '                     "hit_roh_pct": v_hr, "hit_kal_pct": v_hk, "delta_hit_pct": v_dh,\n'
        '                     "aktiv": n_akt > 0, "status": v_st}\n'
        '        stufe = "reif" if n_akt == len(reg) else ("teilweise aktiv" if n_akt else "Lernphase")\n'
        '        g, grund = lehrer_sperre(now)\n'
        '        return {"regime": reg, "reifegrad": {"prozent": prz, "aktiv": n_akt, "gesamt": len(reg), "stufe": stufe,\n'
        '                                              "text": "Vertrauens-Reifegrad %d %% · %d/%d Regime aktiv (%s)" % (prz, n_akt, len(reg), stufe)},\n'
        '                "hit_rate": round(hits / ne, 3) if ne else None, "brier": round(bs / ne, 4) if ne else None, "n_eval": ne,\n'
        '                "vergleich": vergleich,\n'
        '                "lehrer": {"gesperrt": g, "grund": grund}, "letzter_lauf": zeit_txt(_S["letzter_lauf"]) if _S.get("letzter_lauf") else "–",\n'
        '                "grenzen": {"offset_max_c": OFFSET_MAX_C, "aktiv_ab": AKTIV_AB, "episoden_n": EPISODEN_N, "frisch_min": FRISCH_S // 60, "front_c_pro_h": FRONT_C_PRO_H},\n'
        '                "reset": "reset_kalibrierung"}'
    )
    out = _replace_once(out, old_kal, new_kal, "wetter_mos.kalibrierung")

    ast.parse(out)
    return out, 1


# ------------------------------------------------------------------ 2. dashboard.py (Forst-QNH Vorher-Nachher in hPa)
def patch_dashboard(txt: str) -> tuple[str, int]:
    if "# wetter-zentral-s2:" in txt:
        return txt, 0

    out = txt
    # 1. _FQ state + _FQ_HIT_HPA + migration helper
    old_fq_init = (
        '    _FQ_OFFSET_MAX = 15.0\n'
        '    _FQ = {"ep": None, "lern_t": 0.0, "db": None}'
    )
    new_fq_init = (
        '    _FQ_OFFSET_MAX = 15.0\n'
        '    _FQ_HIT_HPA = 1.0  # wetter-zentral-s2: Treffer-Schwelle fuer Forst-QNH (hPa)\n'
        '    _FQ = {"ep": None, "met": None, "lern_t": 0.0, "db": None}\n'
        '\n'
        '    def _fq_neu_met():\n'
        '        return {r: {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0} for r in _FQ_REGIME}\n'
        '\n'
        '    def _fq_ensure_cols(con):\n'
        '        try:\n'
        '            con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_regime (regime TEXT PRIMARY KEY, "\n'
        '                        "n_vgl INTEGER NOT NULL DEFAULT 0, hits_roh INTEGER NOT NULL DEFAULT 0, hits_kal INTEGER NOT NULL DEFAULT 0, "\n'
        '                        "err_roh_sum REAL NOT NULL DEFAULT 0, err_kal_sum REAL NOT NULL DEFAULT 0)")\n'
        '            vorh = {r[1] for r in con.execute("PRAGMA table_info(forst_qnh_mos)").fetchall()}\n'
        '            for col, typ in (("err_roh_hpa", "REAL"), ("err_kal_hpa", "REAL")):\n'
        '                if col not in vorh:\n'
        '                    try:\n'
        '                        con.execute("ALTER TABLE forst_qnh_mos ADD COLUMN %s %s" % (col, typ))\n'
        '                    except Exception:\n'
        '                        pass\n'
        '        except Exception:\n'
        '            pass'
    )
    out = _replace_once(out, old_fq_init, new_fq_init, "dashboard._FQ_init")

    # 2. _fq_laden: load met + ensure cols
    old_fq_laden = (
        '    def _fq_laden(force=False):\n'
        '        if _FQ["ep"] is not None and not force and _FQ["db"] == _fq_db():\n'
        '            return _FQ["ep"]\n'
        '        ep = {r: [] for r in _FQ_REGIME}\n'
        '        lern_t = 0.0\n'
        '        try:\n'
        '            con = _fq_con(rw=True)\n'
        '            if con is not None:\n'
        '                try:\n'
        '                    with con:\n'
        '                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "\n'
        '                                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")\n'
        '                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")\n'
        '                    for r in _FQ_REGIME:\n'
        '                        rows = con.execute("SELECT t, delta_hpa FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?", (r, _FQ_MAX_N)).fetchall()\n'
        '                        ep[r] = [(float(a), float(b)) for a, b in reversed(rows) if _fwf_num(b) is not None]\n'
        '                    row = con.execute("SELECT v FROM forst_qnh_mos_meta WHERE k=\'lern_t\'").fetchone()\n'
        '                    if row:\n'
        '                        lern_t = _fwf_num(row[0]) or 0.0\n'
        '                finally:\n'
        '                    con.close()\n'
        '        except Exception:\n'
        '            pass\n'
        '        _FQ["ep"], _FQ["lern_t"], _FQ["db"] = ep, lern_t, _fq_db()\n'
        '        return ep'
    )
    new_fq_laden = (
        '    def _fq_laden(force=False):\n'
        '        if _FQ["ep"] is not None and _FQ.get("met") is not None and not force and _FQ["db"] == _fq_db():\n'
        '            return _FQ["ep"]\n'
        '        ep = {r: [] for r in _FQ_REGIME}\n'
        '        met = _fq_neu_met()\n'
        '        lern_t = 0.0\n'
        '        try:\n'
        '            con = _fq_con(rw=True)\n'
        '            if con is not None:\n'
        '                try:\n'
        '                    with con:\n'
        '                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "\n'
        '                                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")\n'
        '                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")\n'
        '                        _fq_ensure_cols(con)\n'
        '                    for r in _FQ_REGIME:\n'
        '                        rows = con.execute("SELECT t, delta_hpa FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?", (r, _FQ_MAX_N)).fetchall()\n'
        '                        ep[r] = [(float(a), float(b)) for a, b in reversed(rows) if _fwf_num(b) is not None]\n'
        '                    for rr, nv, hr, hk, er, ek in con.execute("SELECT regime, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum FROM forst_qnh_mos_regime").fetchall():\n'
        '                        if rr in met:\n'
        '                            met[rr] = {"n_vgl": int(nv or 0), "hits_roh": int(hr or 0), "hits_kal": int(hk or 0),\n'
        '                                       "err_roh_sum": float(er or 0.0), "err_kal_sum": float(ek or 0.0)}\n'
        '                    row = con.execute("SELECT v FROM forst_qnh_mos_meta WHERE k=\'lern_t\'").fetchone()\n'
        '                    if row:\n'
        '                        lern_t = _fwf_num(row[0]) or 0.0\n'
        '                finally:\n'
        '                    con.close()\n'
        '        except Exception:\n'
        '            pass\n'
        '        _FQ["ep"], _FQ["met"], _FQ["lern_t"], _FQ["db"] = ep, met, lern_t, _fq_db()\n'
        '        return ep'
    )
    out = _replace_once(out, old_fq_laden, new_fq_laden, "dashboard._fq_laden")

    # 3. _fq_lernen: record out-of-sample Vorher-Nachher before appending new delta
    old_fq_lernen = (
        '            r = _fq_regime(d, now)\n'
        '            con = _fq_con(rw=True)\n'
        '            if con is None:\n'
        '                return False\n'
        '            try:\n'
        '                with con:\n'
        '                    con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa) VALUES (?,?,?,?,?)",\n'
        '                                (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3)))\n'
        '                    con.execute("DELETE FROM forst_qnh_mos WHERE regime=? AND id NOT IN (SELECT id FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?)",\n'
        '                                (r, r, _FQ_MAX_N))\n'
        '                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES (\'lern_t\', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(now),))\n'
        '            finally:\n'
        '                con.close()\n'
        '            ep[r].append((now, round(delta, 3)))'
    )
    new_fq_lernen = (
        '            r = _fq_regime(d, now)\n'
        '            o_vorher = _fq_offset(r)\n'
        '            err_roh = abs(delta)\n'
        '            err_kal = abs(delta - o_vorher)\n'
        '            hit_roh = 1 if err_roh <= _FQ_HIT_HPA else 0\n'
        '            hit_kal = 1 if err_kal <= _FQ_HIT_HPA else 0\n'
        '            met_all = _FQ.get("met") or _fq_neu_met()\n'
        '            mr = met_all.setdefault(r, {"n_vgl": 0, "hits_roh": 0, "hits_kal": 0, "err_roh_sum": 0.0, "err_kal_sum": 0.0})\n'
        '            nv_neu = int(mr.get("n_vgl") or 0) + 1\n'
        '            hr_neu = int(mr.get("hits_roh") or 0) + hit_roh\n'
        '            hk_neu = int(mr.get("hits_kal") or 0) + hit_kal\n'
        '            er_neu = float(mr.get("err_roh_sum") or 0.0) + err_roh\n'
        '            ek_neu = float(mr.get("err_kal_sum") or 0.0) + err_kal\n'
        '            con = _fq_con(rw=True)\n'
        '            if con is None:\n'
        '                return False\n'
        '            try:\n'
        '                with con:\n'
        '                    _fq_ensure_cols(con)\n'
        '                    con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa, err_roh_hpa, err_kal_hpa) VALUES (?,?,?,?,?,?,?)",\n'
        '                                (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3), round(err_roh, 3), round(err_kal, 3)))\n'
        '                    con.execute("DELETE FROM forst_qnh_mos WHERE regime=? AND id NOT IN (SELECT id FROM forst_qnh_mos WHERE regime=? ORDER BY t DESC, id DESC LIMIT ?)",\n'
        '                                (r, r, _FQ_MAX_N))\n'
        '                    con.execute("INSERT INTO forst_qnh_mos_regime (regime, n_vgl, hits_roh, hits_kal, err_roh_sum, err_kal_sum) VALUES (?,?,?,?,?,?) "\n'
        '                                "ON CONFLICT(regime) DO UPDATE SET n_vgl=excluded.n_vgl, hits_roh=excluded.hits_roh, hits_kal=excluded.hits_kal, "\n'
        '                                "err_roh_sum=excluded.err_roh_sum, err_kal_sum=excluded.err_kal_sum",\n'
        '                                (r, nv_neu, hr_neu, hk_neu, er_neu, ek_neu))\n'
        '                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES (\'lern_t\', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(now),))\n'
        '            finally:\n'
        '                con.close()\n'
        '            mr["n_vgl"], mr["hits_roh"], mr["hits_kal"], mr["err_roh_sum"], mr["err_kal_sum"] = nv_neu, hr_neu, hk_neu, er_neu, ek_neu\n'
        '            _FQ["met"] = met_all\n'
        '            ep[r].append((now, round(delta, 3)))'
    )
    out = _replace_once(out, old_fq_lernen, new_fq_lernen, "dashboard._fq_lernen")

    # 4. _fq_reset: also clear forst_qnh_mos_regime + _FQ["met"]
    old_fq_reset = (
        '                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")\n'
        '                        con.execute("DELETE FROM forst_qnh_mos_meta")\n'
        '                finally:\n'
        '                    con.close()\n'
        '            _FQ["ep"] = {r: [] for r in _FQ_REGIME}\n'
        '            _FQ["lern_t"] = 0.0'
    )
    new_fq_reset = (
        '                        con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")\n'
        '                        con.execute("DELETE FROM forst_qnh_mos_meta")\n'
        '                        _fq_ensure_cols(con)\n'
        '                        con.execute("DELETE FROM forst_qnh_mos_regime")\n'
        '                finally:\n'
        '                    con.close()\n'
        '            _FQ["ep"] = {r: [] for r in _FQ_REGIME}\n'
        '            _FQ["met"] = _fq_neu_met()\n'
        '            _FQ["lern_t"] = 0.0'
    )
    out = _replace_once(out, old_fq_reset, new_fq_reset, "dashboard._fq_reset")

    # 5. _fq_kachel4: populate per-regime hPa metrics + k4["forst_qnh_vergleich"] + k4["vergleich"]["forst_qnh"]
    old_fq_k4 = (
        '            neu_f = []\n'
        '            for r in _FQ_REGIME:\n'
        '                n = len(ep.get(r) or [])\n'
        '                aktiv = n >= _FQ_AKTIV_AB\n'
        '                o = _fq_offset_roh(r)\n'
        '                p = int(min(n, _FQ_AKTIV_AB) * 100 // _FQ_AKTIV_AB)\n'
        '                base = dict(vorlage.get(r) or {})\n'
        '                base.update({"quelle": _FQ_QUELLE, "quelle_name": _FQ_NAME, "regime": r, "regime_name": _FQ_REGIME_NAME[r],\n'
        '                             "episoden": n, "ziel": _FQ_AKTIV_AB, "prozent": p, "aktiv": aktiv,\n'
        '                             "status_text": ("Aktiv (%d/%d)" % (n, _FQ_AKTIV_AB)) if aktiv else ("Lernphase: %d/%d (%d %%)" % (n, _FQ_AKTIV_AB, p)),\n'
        '                             "einheit": "hPa", "offset_hpa": round(o, 2) if (o is not None and aktiv) else None,\n'
        '                             "offset_lernend_hpa": round(o, 2) if o is not None else None,\n'
        '                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\\u2013",\n'
        '                             "offset_c": round(o, 2) if (o is not None and aktiv) else None, "offset_lernend_c": round(o, 2) if o is not None else None, "n_eval": 0, "hit_rate": None, "brier": None, "mad_c": None})\n'
        '                neu_f.append(base)'
    )
    new_fq_k4 = (
        '            met_all = _FQ.get("met") or _fq_neu_met()\n'
        '            neu_f = []\n'
        '            fq_nv_tot, fq_er_tot, fq_ek_tot, fq_hr_tot, fq_hk_tot, fq_akt_n = 0, 0.0, 0.0, 0, 0, 0\n'
        '            for r in _FQ_REGIME:\n'
        '                n = len(ep.get(r) or [])\n'
        '                aktiv = n >= _FQ_AKTIV_AB\n'
        '                if aktiv:\n'
        '                    fq_akt_n += 1\n'
        '                o = _fq_offset_roh(r)\n'
        '                p = int(min(n, _FQ_AKTIV_AB) * 100 // _FQ_AKTIV_AB)\n'
        '                m = met_all.get(r) or {}\n'
        '                nv = int(m.get("n_vgl") or 0)\n'
        '                er = float(m.get("err_roh_sum") or 0.0)\n'
        '                ek = float(m.get("err_kal_sum") or 0.0)\n'
        '                hr_n = int(m.get("hits_roh") or 0)\n'
        '                hk_n = int(m.get("hits_kal") or 0)\n'
        '                fq_nv_tot += nv; fq_er_tot += er; fq_ek_tot += ek; fq_hr_tot += hr_n; fq_hk_tot += hk_n\n'
        '                mr = round(er / nv, 2) if nv else None\n'
        '                mk = round(ek / nv, 2) if nv else None\n'
        '                dm = round(mr - mk, 2) if (mr is not None and mk is not None) else None\n'
        '                hr = round(hr_n / nv, 3) if nv else None\n'
        '                hk = round(hk_n / nv, 3) if nv else None\n'
        '                base = dict(vorlage.get(r) or {})\n'
        '                base.update({"quelle": _FQ_QUELLE, "quelle_name": _FQ_NAME, "regime": r, "regime_name": _FQ_REGIME_NAME[r],\n'
        '                             "episoden": n, "ziel": _FQ_AKTIV_AB, "prozent": p, "aktiv": aktiv,\n'
        '                             "status_text": ("Aktiv (%d/%d)" % (n, _FQ_AKTIV_AB)) if aktiv else ("Lernphase: %d/%d (%d %%)" % (n, _FQ_AKTIV_AB, p)),\n'
        '                             "einheit": "hPa", "offset_hpa": round(o, 2) if (o is not None and aktiv) else None,\n'
        '                             "offset_lernend_hpa": round(o, 2) if o is not None else None,\n'
        '                             "offset_text": _fq_hpa(o) if (o is not None and aktiv) else "\\u2013",\n'
        '                             "offset_c": round(o, 2) if (o is not None and aktiv) else None, "offset_lernend_c": round(o, 2) if o is not None else None,\n'
        '                             "n_eval": nv, "n_vgl": nv, "mae_roh_hpa": mr, "mae_kal_hpa": mk, "delta_mae_hpa": dm,\n'
        '                             "mae_roh_c": None, "mae_kal_c": None, "delta_mae_c": None,\n'
        '                             "hit_roh": hr, "hit_kal": hk, "hit_rate": hk, "brier": None, "mad_c": None})\n'
        '                neu_f.append(base)'
    )
    out = _replace_once(out, old_fq_k4, new_fq_k4, "dashboard._fq_kachel4.rows")

    old_fq_k4_end = (
        '            k4["reifegrad"] = rg\n'
        '            d = dict(d)\n'
        '            d["kachel4"] = k4\n'
        '            return d'
    )
    new_fq_k4_end = (
        '            k4["reifegrad"] = rg\n'
        '            fq_mr = round(fq_er_tot / fq_nv_tot, 2) if fq_nv_tot else None\n'
        '            fq_mk = round(fq_ek_tot / fq_nv_tot, 2) if fq_nv_tot else None\n'
        '            fq_dm = round(fq_mr - fq_mk, 2) if (fq_mr is not None and fq_mk is not None) else None\n'
        '            fq_hr = round(fq_hr_tot * 100.0 / fq_nv_tot, 1) if fq_nv_tot else None\n'
        '            fq_hk = round(fq_hk_tot * 100.0 / fq_nv_tot, 1) if fq_nv_tot else None\n'
        '            fq_dh = round(fq_hk - fq_hr, 1) if (fq_hr is not None and fq_hk is not None) else None\n'
        '            if fq_nv_tot == 0:\n'
        '                fq_st = "noch zu wenige Daten"\n'
        '            elif fq_akt_n == 0:\n'
        '                fq_st = "warte auf erste aktive Quelle"\n'
        '            elif fq_dm is not None and fq_dm > 0.01:\n'
        '                fq_st = "besser"\n'
        '            elif fq_dm is not None and fq_dm < -0.01:\n'
        '                fq_st = "schlechter"\n'
        '            else:\n'
        '                fq_st = "gleich"\n'
        '            fq_vgl = {"n_eval": fq_nv_tot, "mae_roh_hpa": fq_mr, "mae_kal_hpa": fq_mk, "delta_mae_hpa": fq_dm,\n'
        '                      "hit_roh_pct": fq_hr, "hit_kal_pct": fq_hk, "delta_hit_pct": fq_dh,\n'
        '                      "aktiv": fq_akt_n > 0, "status": fq_st}\n'
        '            k4["forst_qnh_vergleich"] = fq_vgl\n'
        '            if isinstance(k4.get("vergleich"), dict):\n'
        '                k4["vergleich"] = dict(k4["vergleich"], forst_qnh=fq_vgl)\n'
        '            d = dict(d)\n'
        '            d["kachel4"] = k4\n'
        '            return d'
    )
    out = _replace_once(out, old_fq_k4_end, new_fq_k4_end, "dashboard._fq_kachel4.vergleich")

    ast.parse(out)
    return out, 1


# ------------------------------------------------------------------ 3. wetter_page.py (wetterpage-4 -> wetterpage-5)
def patch_wetter_page(txt: str) -> tuple[str, int]:
    if 'VERSION = "wetterpage-5"' in txt:
        return txt, 0

    out = txt
    out = _replace_once(out, 'VERSION = "wetterpage-4"', 'VERSION = "wetterpage-5"', "wetter_page.VERSION")

    old_k4 = (
        "function offTxt(x){if(x.offset_text&&x.offset_text!=='–')return esc(x.offset_text);if(x.offset_hpa!=null)return (x.offset_hpa>=0?'+':'−')+n(Math.abs(x.offset_hpa),1)+' hPa';if(x.offset_c!=null){var u=x.einheit||'°C';return (x.offset_c>0?'+':'')+n(x.offset_c,1)+' '+esc(u);}return '<span class=\"grau\">–</span>';}\n"
        "function k4(k){var lt=lehr(k),h='<div class=\"title\">🧪 Lernfortschritt · Kalibrierung <span class=\"small\">Regime-MOS</span>'+bd(lt[0],lt[1])+'</div>';\n"
        "if(!k||!k.regime){return h+'<div class=\"small\">noch keine Daten</div>';}\n"
        "var rg=k.reifegrad||{};h+='<div class=\"small\">'+esc(rg.text||'')+'</div><div class=\"bar\"><i style=\"width:'+Math.max(0,Math.min(100,rg.prozent||0))+'%\"></i></div>';\n"
        "h+=sec('Trefferquote',zl('Hit-Rate '+(k.hit_rate!=null?n(k.hit_rate*100,0)+' %':'–')+' · Brier '+(k.brier!=null?n(k.brier,3):'–')+' · '+pl(k.n_eval||0,'Prüfung','Prüfungen'),''));\n"
        "var rr=k.regime||[],by={},ord=[];for(var i=0;i<rr.length;i++){var r=rr[i];if(!by[r.quelle]){by[r.quelle]={name:r.quelle_name,l:[]};ord.push(r.quelle);}by[r.quelle].l.push(r);}\n"
        "var s='<table><tr><th>Quelle</th><th>Regime</th><th>Lernstand</th><th>Offset</th></tr>';\n"
        "for(var a=0;a<ord.length;a++){var g=by[ord[a]];for(var b=0;b<g.l.length;b++){var x=g.l[b];s+='<tr><td>'+(b?'':esc(g.name))+'</td><td>'+esc(x.regime_name)+'</td><td>'+(x.aktiv?'<span class=\"gruen\">aktiv '+x.episoden+'/'+x.ziel+'</span>':x.episoden+'/'+x.ziel+' ('+x.prozent+' %)')+'</td><td>'+offTxt(x)+'</td></tr>';}}"
    )
    new_k4 = (
        "function offTxt(x){if(x.offset_text&&x.offset_text!=='–')return esc(x.offset_text);if(x.offset_hpa!=null)return (x.offset_hpa>=0?'+':'−')+n(Math.abs(x.offset_hpa),1)+' hPa';if(x.offset_c!=null){var u=x.einheit||'°C';return (x.offset_c>0?'+':'')+n(x.offset_c,1)+' '+esc(u);}return '<span class=\"grau\">–</span>';}\n"
        "function deltaCell(x){if(!x||!x.aktiv||!(x.n_vgl>0))return '';var isH=x.delta_mae_hpa!=null,dm=isH?Number(x.delta_mae_hpa):Number(x.delta_mae_c);if(isNaN(dm))return '';var u=isH?' hPa':' °C';if(dm>0.01)return '<div class=\"small gruen\">−'+n(dm,1)+u+'</div>';if(dm<-0.01)return '<div class=\"small gelb\">+'+n(Math.abs(dm),1)+u+'</div>';return '<div class=\"small grau\">±0,0'+u+'</div>';}\n"
        "function vglBlock(k){var v=(k&&k.vergleich)||{},fq=(k&&k.forst_qnh_vergleich)||v.forst_qnh||null,out='';\n"
        "if(v.n_eval>0&&v.aktiv){var dm=Number(v.delta_mae_c||0),ht='';\n"
        "if(v.hit_roh_pct!=null&&v.hit_kal_pct!=null){var dh=Number(v.delta_hit_pct||0);ht=' · Treffer '+n(v.hit_roh_pct,0)+' % → '+n(v.hit_kal_pct,0)+' % ('+(dh>0?'+':(dh<0?'−':''))+n(Math.abs(dh),0)+' %)';}\n"
        "if(dm>0.01){out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (−'+n(dm,1)+' °C besser)'+ht,'gruen');}\n"
        "else if(dm<-0.01){out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (+'+n(Math.abs(dm),1)+' °C schlechter)'+ht,'gelb');}\n"
        "else{out+=zl('Fehler roh '+n(v.mae_roh_c,1)+' °C → kalibriert '+n(v.mae_kal_c,1)+' °C (gleich)'+ht,'');}}\n"
        "else if(v.n_eval>0){out+=zl('Roh-Fehler '+n(v.mae_roh_c,1)+' °C · noch Lernphase (aktiv ab 50 Episoden)','grau');}\n"
        "else{out+=zl('Wird ab dem nächsten Online-Lernlauf gemessen','grau');}\n"
        "if(fq&&fq.n_eval>0){if(fq.aktiv){var fdm=Number(fq.delta_mae_hpa||0);\n"
        "if(fdm>0.01){out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (−'+n(fdm,1)+' hPa)','gruen');}\n"
        "else if(fdm<-0.01){out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (+'+n(Math.abs(fdm),1)+' hPa)','gelb');}\n"
        "else{out+=zl('Forst-QNH: '+n(fq.mae_roh_hpa,1)+' hPa → '+n(fq.mae_kal_hpa,1)+' hPa (gleich)','');}}\n"
        "else{out+=zl('Forst-QNH: Roh-Fehler '+n(fq.mae_roh_hpa,1)+' hPa · noch Lernphase (ab 50 Ep.)','grau');}}\n"
        "return sec('Vorher vs. Nachher',out);}\n"
        "function k4(k){var lt=lehr(k),h='<div class=\"title\">🧪 Lernfortschritt · Kalibrierung <span class=\"small\">Regime-MOS</span>'+bd(lt[0],lt[1])+'</div>';\n"
        "if(!k||!k.regime){return h+'<div class=\"small\">noch keine Daten</div>';}\n"
        "var rg=k.reifegrad||{};h+='<div class=\"small\">'+esc(rg.text||'')+'</div><div class=\"bar\"><i style=\"width:'+Math.max(0,Math.min(100,rg.prozent||0))+'%\"></i></div>';\n"
        "h+=sec('Trefferquote',zl('Hit-Rate '+(k.hit_rate!=null?n(k.hit_rate*100,0)+' %':'–')+' · Brier '+(k.brier!=null?n(k.brier,3):'–')+' · '+pl(k.n_eval||0,'Prüfung','Prüfungen'),''));\n"
        "h+=vglBlock(k);\n"
        "var rr=k.regime||[],by={},ord=[];for(var i=0;i<rr.length;i++){var r=rr[i];if(!by[r.quelle]){by[r.quelle]={name:r.quelle_name,l:[]};ord.push(r.quelle);}by[r.quelle].l.push(r);}\n"
        "var s='<table><tr><th>Quelle</th><th>Regime</th><th>Lernstand</th><th>Offset</th></tr>';\n"
        "for(var a=0;a<ord.length;a++){var g=by[ord[a]];for(var b=0;b<g.l.length;b++){var x=g.l[b];s+='<tr><td>'+(b?'':esc(g.name))+'</td><td>'+esc(x.regime_name)+'</td><td>'+(x.aktiv?'<span class=\"gruen\">aktiv '+x.episoden+'/'+x.ziel+'</span>':x.episoden+'/'+x.ziel+' ('+x.prozent+' %)')+'</td><td>'+offTxt(x)+deltaCell(x)+'</td></tr>';}}"
    )
    out = _replace_once(out, old_k4, new_k4, "wetter_page.k4")

    old_st = '    assert "Datalink-Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html'
    new_st = '    assert "Datalink-Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html and "Vorher vs. Nachher" in html'
    out = _replace_once(out, old_st, new_st, "wetter_page.selftest")

    ast.parse(out)
    return out, 1


# ------------------------------------------------------------------ 4. fullcheck.sh
def patch_fullcheck(txt: str, dash_sha16: str, dash_bytes: int) -> tuple[str, int]:
    out, n1 = re.subn(r'^DASH_SHA16="[0-9a-f]{16}"$', 'DASH_SHA16="%s"' % dash_sha16, txt, count=1, flags=re.M)
    pat_b = r'^DASH_BYTES="' + r'\$' + r'\{FC_DASH_BYTES:-[0-9]+\}"$'
    rep_b = 'DASH_BYTES="' + '$' + '{FC_DASH_BYTES:-%d}"' % dash_bytes
    out, n2 = re.subn(pat_b, rep_b, out, count=1, flags=re.M)
    if n1 != 1 or n2 != 1:
        raise RuntimeError("fullcheck.sh: DASH_SHA16/DASH_BYTES-Anker nicht gefunden (n1=%d, n2=%d)" % (n1, n2))
    return out, (0 if out == txt else 1)


def rollback(bak_dir: str, targets: dict[str, str]) -> None:
    for name, dst in targets.items():
        src = os.path.join(bak_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dst)
            _chown_owner(dst)


def _find_fullcheck(app_dir: str, explicit: str | None = None) -> str:
    if explicit:
        p = os.path.abspath(explicit)
        if not os.path.isfile(p):
            raise RuntimeError("Zieldatei fehlt: " + p)
        return p
    cands = [
        os.path.join(app_dir, "fullcheck.sh"),
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        "/home/fmg/fullcheck.sh",
    ]
    seen: list[str] = []
    for c in cands:
        ac = os.path.abspath(c)
        if ac in seen:
            continue
        seen.append(ac)
        if os.path.isfile(ac):
            return ac
    raise RuntimeError("fullcheck.sh nicht gefunden (geprueft: %s)" % ", ".join(seen))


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


def apply_live(app_dir: str, backup_root: str, fullcheck_path: str | None = None, port: int | None = None) -> int:
    files = ("wetter_mos.py", "wetter_page.py", "dashboard.py", "fullcheck.sh")
    targets = {f: os.path.join(app_dir, f) for f in files if f != "fullcheck.sh"}
    targets["fullcheck.sh"] = _find_fullcheck(app_dir, fullcheck_path)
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
        patched["dashboard.py"], changes["dash"] = patch_dashboard(raw["dashboard.py"])
        dash_bytes_b = patched["dashboard.py"].encode("utf-8")
        dash_sha16 = _sha256_bytes(dash_bytes_b)[:16]
        patched["fullcheck.sh"], changes["fc"] = patch_fullcheck(raw["fullcheck.sh"], dash_sha16, len(dash_bytes_b))

        for f in files:
            if patched[f] != raw[f]:
                mode = os.stat(targets[f]).st_mode
                tmp_p = targets[f] + ".tmp." + MARKER
                with open(tmp_p, "w", encoding="utf-8") as fh:
                    fh.write(patched[f])
                os.chmod(tmp_p, mode)
                _chown_owner(tmp_p)
                os.replace(tmp_p, targets[f])

        rc_sh, _, err_sh = _run(["bash", "-n", targets["fullcheck.sh"]], timeout=15)
        if rc_sh != 0:
            raise RuntimeError("fullcheck.sh Syntaxfehler: " + err_sh[:200])

        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rc, _, err = _run(["systemctl", "restart", DASH_SERVICE], timeout=60)
        if rc != 0:
            raise RuntimeError("systemctl restart %s fehlgeschlagen: %s" % (DASH_SERVICE, err[:200]))

        port_eff = _detect_port(app_dir, port)
        base_url = "http://127.0.0.1:%d" % port_eff
        boot_s = _wait_boot(base_url, max_s=120)

        st_root, hdr_root, _ = _http_get(base_url + "/", timeout=30)
        if st_root != 200:
            raise RuntimeError("/ HTTP %d" % st_root)
        h_ok = _check_headers(hdr_root)

        st_w, hdr_w, body_w = _http_get(base_url + "/wetter", timeout=30)
        _check_headers(hdr_w)
        html_w = body_w.decode("utf-8", errors="replace")
        if st_w != 200 or "Vorher vs. Nachher" not in html_w or "wetterpage-5" not in html_w:
            raise RuntimeError("/wetter Pruefung fehlgeschlagen (HTTP %d)" % st_w)

        for route in ("/adsb", "/umwelt"):
            st_r, _, _ = _http_get(base_url + route, timeout=30)
            if st_r != 200:
                raise RuntimeError("%s HTTP %d" % (route, st_r))

        st_api, _, body_api = _http_get(base_url + "/api/wetter", timeout=30)
        if st_api != 200:
            raise RuntimeError("/api/wetter HTTP %d" % st_api)
        api_j = json.loads(body_api.decode("utf-8"))
        k4 = api_j.get("kachel4")
        if not isinstance(k4, dict) or not isinstance(k4.get("vergleich"), dict):
            raise RuntimeError("/api/wetter kachel4.vergleich fehlt")

        rc_alfa, out_alfa, _ = _run(["systemctl", "is-active", ALFA_SERVICE], timeout=15)
        alfa_st = out_alfa.strip() or ("active" if rc_alfa == 0 else "inactive")
        if alfa_st != "active":
            raise RuntimeError("%s nicht active: %s" % (ALFA_SERVICE, alfa_st))

        _, j_out, _ = _run(["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"], timeout=20)
        tb_n = j_out.count("Traceback (most recent call last):")
        if tb_n > 0:
            raise RuntimeError("%d Tracebacks im Journal nach Neustart" % tb_n)

        ch_s = "/".join("%s:%d" % (k, changes[k]) for k in ("mos", "page", "dash", "fc"))
        vgl = k4.get("vergleich") or {}
        print(
            "OK %s: port=%d, boot_s=%.1f, headers=%d/5, wetter=200, adsb=200, umwelt=200, api=200, alfa=%s, "
            "tracebacks=%d, vergleich_status=%s, n_eval=%s, dash_pin=%s/%d, fc=%s, changes=%s, backup=%s"
            % (MARKER, port_eff, boot_s, h_ok, alfa_st, tb_n, vgl.get("status"), vgl.get("n_eval"),
               dash_sha16, len(dash_bytes_b), targets["fullcheck.sh"], ch_s, bak_dir)
        )
        return 0
    except Exception as exc:
        print("FEHLER %s: %s — starte automatischen Rollback aus %s" % (MARKER, exc, bak_dir), file=sys.stderr)
        try:
            rollback(bak_dir, targets)
            _run(["systemctl", "restart", DASH_SERVICE], timeout=60)
        except Exception as rb_exc:
            print("Rollback-Warnung: %s" % rb_exc, file=sys.stderr)
        return 1


def _find_base_s1_dir() -> str:
    candidates = [
        "/workspace/wetter-zentral-s2/base_s1",
        DEFAULT_APP_DIR,
    ]
    for c in candidates:
        if all(os.path.isfile(os.path.join(c, f)) for f in ("wetter_mos.py", "wetter_page.py", "dashboard.py", "fullcheck.sh")):
            return c
    raise RuntimeError("Kein Ausgangsverzeichnis mit Stufe-1-Stand gefunden")


def _extract_fq_namespace(dash_src: str, db_path: str) -> dict:
    """Extrahiert den _FQ-Block aus dashboard.py in einen isolierten Test-Namespace."""
    s = dash_src.find('    _FQ_QUELLE = "forst_qnh"')
    e = dash_src.find('    _FQ_JS = r"""', s)
    if s < 0 or e < 0:
        raise RuntimeError("dashboard.py: _FQ-Block nicht gefunden")
    block = dash_src[s:e]
    lines = [ln[4:] if ln.startswith("    ") else ln for ln in block.splitlines()]
    code = "\n".join(lines)
    ns: dict = {
        "_fwf_sql": sqlite3,
        "_fwf_os": os,
        "_fwf_num": lambda v: float(v) if (v is not None and not isinstance(v, bool)) else None,
        "_fwf_db": lambda: db_path,
        "_fwf_baro": lambda d, now: d.get("_test_baro"),
        "_fwf_zk": lambda v: ("%.1f" % float(v)).replace(".", ","),
    }
    exec(compile(code, "<fq_test>", "exec"), ns)
    return ns


def selftest() -> int:
    src_dir = _find_base_s1_dir()
    files = ("wetter_mos.py", "wetter_page.py", "dashboard.py", "fullcheck.sh")
    tmp = tempfile.mkdtemp(prefix="selftest-wzs2-")
    n_ok = 0
    try:
        app = os.path.join(tmp, "app")
        bak = os.path.join(tmp, "bak")
        os.makedirs(app)
        os.makedirs(bak)
        orig_sha = {}
        for f in files:
            shutil.copy2(os.path.join(src_dir, f), os.path.join(app, f))
            shutil.copy2(os.path.join(src_dir, f), os.path.join(bak, f))
            orig_sha[f] = _sha256_file(os.path.join(app, f))

        # 1. Keine Neustart-Sperren & Referrer-Policy: same-origin
        self_txt = _read_text(__file__)
        assert ("referrer-policy", "same-origin") in REQUIRED_SECURITY_HEADERS
        assert "Neustart-Sperre" not in self_txt or "Keine Neustart-Sperre" in self_txt
        n_ok += 1
        print("01 Sicherheitsheader & keine Neustart-Sperre ok")

        # 2. Alle 4 Dateien patchen
        raw = {f: _read_text(os.path.join(app, f)) for f in files}
        p_mos, c1 = patch_mos(raw["wetter_mos.py"])
        p_wp, c2 = patch_wetter_page(raw["wetter_page.py"])
        p_da, c3 = patch_dashboard(raw["dashboard.py"])
        da_b = p_da.encode("utf-8")
        da_sha16 = _sha256_bytes(da_b)[:16]
        p_fc, c4 = patch_fullcheck(raw["fullcheck.sh"], da_sha16, len(da_b))
        assert (c1, c2, c3, c4) == (1, 1, 1, 1), (c1, c2, c3, c4)
        patched = {"wetter_mos.py": p_mos, "wetter_page.py": p_wp, "dashboard.py": p_da, "fullcheck.sh": p_fc}
        for f, txt in patched.items():
            _write_text(os.path.join(app, f), txt)
        n_ok += 1
        print("02 Patch auf allen 4 Dateien ok (dash_pin=%s/%d)" % (da_sha16, len(da_b)))

        # 3. Idempotenz (2x anwenden = 0 Aenderungen)
        assert patch_mos(p_mos)[1] == 0
        assert patch_wetter_page(p_wp)[1] == 0
        assert patch_dashboard(p_da)[1] == 0
        assert patch_fullcheck(p_fc, da_sha16, len(da_b))[1] == 0
        n_ok += 1
        print("03 Idempotenz (2x anwenden = 0 Aenderungen) ok")

        # 4. Syntax + bash -n + Modul-Selftests (wetter_mos, wetter_page)
        rc_sh, _, err_sh = _run(["bash", "-n", os.path.join(app, "fullcheck.sh")], timeout=15)
        assert rc_sh == 0, err_sh
        env = dict(os.environ, PYTHONPATH=app, SONDE_UDP_NO_THREAD="1")
        for mod in ("wetter_mos", "wetter_page"):
            p_sub = subprocess.run([sys.executable, "-W", "error", "-c", "import %s as m; print(m.selftest())" % mod],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
            assert p_sub.returncode == 0, "%s selftest failed: %s %s" % (mod, p_sub.stdout, p_sub.stderr)
        n_ok += 1
        print("04 bash -n + Modul-Selftests (wetter_mos, wetter_page) ok")

        # Import patched modules for behavioral tests
        sys.path.insert(0, app)
        import importlib
        for mn in ("wetter_mos", "wetter_page"):
            if mn in sys.modules:
                del sys.modules[mn]
        wm = importlib.import_module("wetter_mos")
        wp = importlib.import_module("wetter_page")

        # 5. Leerzustand (n_eval == 0) + Migration einer Alt-DB ohne die neuen Spalten
        db_mos = os.path.join(tmp, "mos.db")
        con_old = sqlite3.connect(db_mos)
        with con_old:
            con_old.execute(
                "CREATE TABLE wetter_mos_regime (quelle TEXT NOT NULL, regime TEXT NOT NULL, n INTEGER NOT NULL, "
                "offset_c REAL, mad_c REAL, n_eval INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0, "
                "brier_sum REAL NOT NULL DEFAULT 0, aktualisiert REAL, PRIMARY KEY (quelle, regime))"
            )
            con_old.execute(
                "INSERT INTO wetter_mos_regime (quelle, regime, n, offset_c, mad_c, n_eval, hits, brier_sum, aktualisiert) "
                "VALUES ('eddn_atis', 'tag_normal', 12, 0.5, 0.2, 12, 9, 0.5, 1700000000)"
            )
        con_old.close()
        wm.laden(db_mos, now=1700000100.0)
        k4_leer = wm.kalibrierung(now=1700000100.0)
        vgl0 = k4_leer["vergleich"]
        assert vgl0["n_eval"] == 0 and vgl0["status"] == "noch zu wenige Daten" and vgl0["mae_roh_c"] is None, vgl0
        assert k4_leer["n_eval"] == 12, "Alt-n_eval muss erhalten bleiben"
        n_ok += 1
        print("05 Migration Alt-DB + Leerzustand (n_eval=0, nichts erfunden) ok")

        # 6. Lernphase (< 50 Episoden): ehrlich offset=0, mae_roh == mae_kal
        wm.reset_kalibrierung(db_mos)
        t0 = 1700040000.0
        orig_reg = wm.regime
        try:
            wm.regime = lambda now=None, inv=False: "tag_normal"
            for i in range(10):
                ti = t0 + i * 3700.0
                wm._S["online"] = {"t": ti, "d": {"ok": True, "temp": 10.0, "offline": False}}
                wm._S["lehrer"].clear()
                wm._S["lehrer"].append((ti, 10.0))
                wm.lernen({"eddn_atis": 8.5}, False, now=ti, qc={"eddn_atis": "OK"})
            k4_lern = wm.kalibrierung(now=t0 + 10 * 3700.0)
            vgll = k4_lern["vergleich"]
            assert vgll["n_eval"] == 10 and not vgll["aktiv"] and vgll["status"] == "warte auf erste aktive Quelle", vgll
            assert abs(vgll["mae_roh_c"] - 1.5) < 0.05 and vgll["mae_roh_c"] == vgll["mae_kal_c"] and vgll["delta_mae_c"] == 0.0, vgll
            n_ok += 1
            print("06 Lernphase (< 50 Ep.): ehrlich offset=0, mae_roh==mae_kal=%.2f ok" % vgll["mae_roh_c"])

            # 7. Aktive Quelle (>= 50 Ep., Bias +1.5 C): echte messbare Verbesserung + Persistenz ueber Reload
            for i in range(10, 70):
                ti = t0 + i * 3700.0
                wm._S["online"] = {"t": ti, "d": {"ok": True, "temp": 10.0, "offline": False}}
                wm._S["lehrer"].clear()
                wm._S["lehrer"].append((ti, 10.0))
                wm.lernen({"eddn_atis": 8.5}, False, now=ti, qc={"eddn_atis": "OK"})
            wm._flush(t0 + 70 * 3700.0, force=True)
            k4_akt = wm.kalibrierung(now=t0 + 70 * 3700.0)
            vgla = k4_akt["vergleich"]
            assert vgla["aktiv"] and vgla["status"] == "besser", vgla
            assert vgla["mae_kal_c"] < vgla["mae_roh_c"] and vgla["delta_mae_c"] > 0.3, vgla
            assert vgla["hit_kal_pct"] > vgla["hit_roh_pct"], vgla
            # Reload from SQLite and verify exact persistence
            wm.laden(db_mos, now=t0 + 71 * 3700.0)
            k4_re = wm.kalibrierung(now=t0 + 71 * 3700.0)
            assert k4_re["vergleich"] == vgla, (k4_re["vergleich"], vgla)
        finally:
            wm.regime = orig_reg
        n_ok += 1
        print("07 Aktive Quelle (>=50 Ep.): mae %.2f -> %.2f C (besser), hit %.1f%% -> %.1f%%, Persistenz ok"
              % (vgla["mae_roh_c"], vgla["mae_kal_c"], vgla["hit_roh_pct"], vgla["hit_kal_pct"]))

        # 8. Reset loescht Vergleichs-Metriken sauber
        assert wm.reset_kalibrierung(db_mos)
        k4_rst = wm.kalibrierung(now=t0 + 72 * 3700.0)
        assert k4_rst["vergleich"]["n_eval"] == 0 and k4_rst["vergleich"]["mae_roh_c"] is None, k4_rst["vergleich"]
        wm.laden(db_mos, now=t0 + 72 * 3700.0)
        assert wm.kalibrierung(now=t0 + 72 * 3700.0)["vergleich"]["n_eval"] == 0
        n_ok += 1
        print("08 Reset loescht Vorher-Nachher-Metriken in RAM & SQLite ok")

        # 9. Forst-QNH Vorher-Nachher in hPa inkl. Migration einer Alt-DB ohne neue Spalten
        db_fq = os.path.join(tmp, "fq.db")
        con_fq = sqlite3.connect(db_fq)
        with con_fq:
            con_fq.execute(
                "CREATE TABLE forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "
                "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)"
            )
            con_fq.execute(
                "INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa) VALUES (1700000000, 'tag_normal', 1015.5, 1014.0, 1.5)"
            )
        con_fq.close()
        fq_ns = _extract_fq_namespace(p_da, db_fq)
        fq_ns["_fq_laden"](force=True)
        d_mock = {
            "kachel2": {"regime": "tag_normal", "boden": {"quellen": [{"key": "eddn_atis", "qc": "OK", "wert": {"qnh": 1014.0}}]}},
            "kachel4": k4_akt,
            "_test_baro": {"qnh_hpa": 1015.5},
        }
        # 65 Lernlaeufe (1 Altzeile + 49 Lernphase + 15 aktiv) mit Bias +1.5 hPa
        for i in range(65):
            assert fq_ns["_fq_lernen"](d_mock, 1700100000.0 + i * 3700.0)
        d_out = fq_ns["_fq_kachel4"](d_mock)
        fq_v = d_out["kachel4"]["forst_qnh_vergleich"]
        assert fq_v["aktiv"] and fq_v["status"] == "besser", fq_v
        assert fq_v["mae_kal_hpa"] < fq_v["mae_roh_hpa"] and fq_v["delta_mae_hpa"] > 0.25, fq_v
        assert fq_v["hit_kal_pct"] > fq_v["hit_roh_pct"], fq_v
        assert d_out["kachel4"]["vergleich"]["forst_qnh"] == fq_v
        # Reload from SQLite
        fq_ns["_FQ"]["ep"] = None
        fq_ns["_FQ"]["met"] = None
        fq_ns["_fq_laden"](force=True)
        d_out2 = fq_ns["_fq_kachel4"](d_mock)
        assert d_out2["kachel4"]["forst_qnh_vergleich"] == fq_v
        # Reset Forst-QNH
        assert fq_ns["_fq_reset"]()
        d_out_rst = fq_ns["_fq_kachel4"](d_mock)
        assert d_out_rst["kachel4"]["forst_qnh_vergleich"]["n_eval"] == 0
        n_ok += 1
        print("09 Forst-QNH Migration + Vorher-Nachher in hPa (%.2f -> %.2f hPa) + Reset ok"
              % (fq_v["mae_roh_hpa"], fq_v["mae_kal_hpa"]))

        # 10. Node-DOM-Render-Check von wetter_page.js_quelltext() fuer alle 3 Zustaende + zugeklappte <details>
        js_src = wp.js_quelltext()
        js_inner = re.sub(r'^\s*<script[^>]*>|<\/script>\s*$', '', js_src.strip())
        node_script = os.path.join(tmp, "dom_test.js")
        payloads = {
            "leer": {"kachel1": {"ok": True}, "kachel2": {"sensoren_433": []}, "kachel3": {}, "kachel4": k4_leer, "stand": "12:00", "standort_txt": "Test"},
            "lern": {"kachel1": {"ok": True}, "kachel2": {"sensoren_433": []}, "kachel3": {}, "kachel4": k4_lern, "stand": "12:00", "standort_txt": "Test"},
            "aktiv": {"kachel1": {"ok": True}, "kachel2": {"sensoren_433": []}, "kachel3": {}, "kachel4": d_out["kachel4"], "stand": "12:00", "standort_txt": "Test"},
        }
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
            "  return els.wk4.innerHTML;\n"
            "}\n"
            "const hLeer = runOne(payloads.leer);\n"
            "if (!hLeer.includes('Vorher vs. Nachher') || !hLeer.includes('Wird ab dem nächsten Online-Lernlauf gemessen')) throw new Error('leer fail: ' + hLeer);\n"
            "const hLern = runOne(payloads.lern);\n"
            "if (!hLern.includes('Roh-Fehler 1,5 °C') || !hLern.includes('noch Lernphase')) throw new Error('lern fail: ' + hLern);\n"
            "const hAkt = runOne(payloads.aktiv);\n"
            "if (!hAkt.includes('class=\"n gruen\"') || !hAkt.includes('besser)') || !hAkt.includes('Forst-QNH:') || !hAkt.includes('hPa')) throw new Error('aktiv fail: ' + hAkt);\n"
            "if (/<details[^>]*\\bopen\\b/i.test(hAkt)) throw new Error('details should be closed by default: ' + hAkt);\n"
            "console.log('NODE_DOM_OK');\n"
        )
        _write_text(node_script, dom_js)
        rc_n, out_n, err_n = _run(["node", node_script], timeout=20)
        assert rc_n == 0 and "NODE_DOM_OK" in out_n, "Node DOM check failed: %s %s" % (out_n, err_n)
        n_ok += 1
        print("10 Node-DOM-Render (leer, Lernphase, aktiv+gruen+Forst-QNH, alle <details> zu) ok")

        # 11. Rollback pruefen
        rollback(bak, {f: os.path.join(app, f) for f in files})
        assert {f: _sha256_file(os.path.join(app, f)) for f in files} == orig_sha
        n_ok += 1
        print("11 Rollback (alle 4 Dateien bitgenau wiederhergestellt) ok")

        print("SELFTEST OK (%s): %d/11 Pruefungen bestanden; dash_pin=%s/%d" % (MARKER, n_ok, da_sha16, len(da_b)))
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
    ap.add_argument("--fullcheck", default=None, help="Optionaler Pfad zu fullcheck.sh")
    ap.add_argument("--port", type=int, default=None, help="Optionaler Dashboard-Port (Standard aus config.py / 5000)")
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT, help="Backup-Basisverzeichnis")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    return apply_live(args.app, args.backup_root, fullcheck_path=args.fullcheck, port=args.port)


if __name__ == "__main__":
    sys.exit(main())
