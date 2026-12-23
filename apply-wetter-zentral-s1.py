#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-zentral-s1.py  (Marker wetter-zentral-s1)

Frank 23.12.2026 (Stufe 1): Wetterseite (/wetter) buendeln und Doppelungen auf /adsb und /umwelt entfernen.
  - /wetter (wetter_page.py -> wetterpage-4, wetter_mos.py, dashboard.py):
      1. Kachel 1 "Online-Wetter" bleibt unveraendert ganz oben (inkl. DWD, WBI, Mesh-Wetter-Knopf/Status).
      2. Direkt darunter "Zentrale Prognose (3-12 h)": vereint MOS-Fusion + Datalink-Kurzprognose + 360°-Radar;
         Konfidenz & Quellen sowie Datalink-Rohwerte (6 h) standardmaessig zugeklappt.
      3. Darunter kompakte "Sensor-Ampel" (8 Quellen: 433 MHz, EDDN ATIS/METAR, Mode-S EHS inkl. Profil-Abdeckung %,
         ACARS/VDL2, Forst-QNH, T-Beam/Wettersonde, Open-Meteo, Mesh 1 Steckplatz); 433-MHz-/Sonden-Details zugeklappt.
      4. Unten "Lernfortschritt · Kalibrierung": Reifegrad + Trefferquote sichtbar; Quelle x Regime, Regeln & Reset zugeklappt.
  - /adsb (acars_wetter.py): doppelte Kurzprognose & Wetterliste aus #acWetter entfernt -> kompakter Link auf /wetter;
    Flugwetter & Sperrungen, Notfall-Oeffnung und "nur interessante"-Filter bleiben erhalten.
  - /umwelt (adsb_erweitert.py): doppelte "ADS-B Wetter · Prognose (3-12 h)"-Kachel + 30s-JS-Polling entfernt ->
    schlanke statische Verweis-Karte auf /wetter.
  - fullcheck.sh: DASH_SHA16 und DASH_BYTES automatisch auf den neuen Stand von dashboard.py aktualisiert.
  - Keine Neustart-Sperre. Backup, automatischer Rollback, fmg:fmg, idempotent.

Aufruf:
  sudo python3 /tmp/apply-wetter-zentral-s1.py
  python3 apply-wetter-zentral-s1.py --selftest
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
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

MARKER = "wetter-zentral-s1"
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

WETTER_PAGE_NEW = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""wetter_page (wetterpage-4): Seite /wetter (Frank 23.12.2026; Stufe 1 wetter-zentral-s1:\n  1. Online-Wetter ganz oben (unveraendert inkl. DWD, WBI, Mesh-Wetter-Knopf/Status)\n  2. Zentrale Prognose (3-12 h): MOS-Fusion + Datalink-Kurzprognose + 360°-Radar + eingeklappte Konfidenz & Datalink-Rohwerte (6 h)\n  3. Kompakte Sensor-Ampel (8 Quellen inkl. Mode-S EHS Profil-Abdeckung %, Forst-QNH & Mesh-1-Steckplatz) + eingeklappte 433-MHz-/Sonden-Details\n  4. Lernfortschritt · Kalibrierung (Reifegrad + Trefferquote sichtbar; Quelle x Regime, Regeln & Reset standardmaessig zugeklappt)\nNur Python-Standardbibliothek, alles in try/except, wirft nie nach aussen. Kein Netz, kein Rohtext von Funkmeldungen (§ 5 TTDSG).\nStandort 49.557802° N, 11.155023° E · 431,8 m ü. NN, Zeiten Europe/Berlin."""\nfrom __future__ import annotations\n\nimport json\nimport math\nimport statistics\nimport time\n\nVERSION = "wetterpage-4"\nFRISCH_S = 45 * 60\nFORST_ALT_S = 6 * 3600\nSONDE_FENSTER_S = 3 * 3600\nAUSREISSER_MIN_C = 3.0          # Mindestabstand zum Median, ab dem ein Sensor als Ausreisser gilt\nAUSREISSER_MAD_K = 3.5\nINNEN_LEHRER_C = 8.0            # bei < 3 Sensoren: so weit ueber dem frischen Online-Wert = vermutlich Innensensor\nMAX_SENSOREN = 24\nSTANDORT_TXT = "49.557802° N, 11.155023° E · 431,8 m ü. NN"\nSTANDORT_FEST = (49.557802, 11.155023, 431.8)\nTZ_NAME = "Europe/Berlin"\n\n\ndef _num(v):\n    try:\n        if v is None or isinstance(v, bool):\n            return None\n        f = float(v)\n        return f if math.isfinite(f) else None\n    except Exception:\n        return None\n\n\ndef _s(v, n=40):\n    try:\n        return str(v if v is not None else "")[:n]\n    except Exception:\n        return ""\n\n\ndef _fmt(v, d=1):\n    x = _num(v)\n    if x is None:\n        return "–"\n    return ("%.*f" % (d, x)).replace(".", ",")\n\n\ndef sensoren_433(s433, now=None, lehrer_c=None):\n    """_sdr_433_data() -> (Liste fuer Kachel 2, gefiltertes s433 fuer wetter_mos). Median aller frischen Sensoren mit plausibler Temperatur;\n    Ausreisser (|T - Median| > max(3 °C, 3,5 x 1,4826 x MAD), ab 3 Sensoren) bzw. bei < 3 Sensoren deutlich ueber dem frischen Online-Wert\n    (vermutlich Innensensor) fliessen nicht ein. Wirft nie."""\n    now = time.time() if now is None else now\n    liste, ok_rows = [], []\n    try:\n        rows = [r for r in ((s433 or {}).get("sensors") or []) if isinstance(r, dict)]\n        kand = []\n        for r in rows:\n            t, tc = _num(r.get("t")), _num(r.get("temperature_C"))\n            e = {"name": _s(r.get("model"), 32) or "Sensor", "id": _s(r.get("id"), 12), "kanal": _s(r.get("channel"), 6) if r.get("channel") is not None else "",\n                 "temp_c": round(tc, 1) if tc is not None else None, "rh": int(_num(r.get("humidity"))) if (_num(r.get("humidity")) is not None and 0 < _num(r.get("humidity")) <= 100) else None,\n                 "alter_min": int(max(0, now - t) // 60) if t is not None else None, "einbezogen": False, "grund": ""}\n            if t is None or tc is None:\n                e["grund"] = "keine Temperatur"\n            elif now - t > FRISCH_S:\n                e["grund"] = "älter als 45 Min."\n            elif not (-40 <= tc <= 50):\n                e["grund"] = "unplausibel"\n            else:\n                kand.append((e, r, tc))\n            liste.append(e)\n        werte = [k[2] for k in kand]\n        med = statistics.median(werte) if werte else None\n        mad = statistics.median([abs(x - med) for x in werte]) if werte else None\n        grenze = max(AUSREISSER_MIN_C, AUSREISSER_MAD_K * 1.4826 * (mad or 0.0))\n        lc = _num(lehrer_c)\n        for e, r, tc in kand:\n            if len(kand) >= 3 and abs(tc - med) > grenze:\n                e["grund"] = "Ausreißer (%+.1f °C zum Median)" % (tc - med)\n                e["grund"] = e["grund"].replace(".", ",")\n            elif len(kand) < 3 and lc is not None and tc - lc > INNEN_LEHRER_C:\n                e["grund"] = "vermutlich Innensensor"\n            else:\n                e["einbezogen"] = True\n                ok_rows.append(r)\n        liste.sort(key=lambda x: (not x["einbezogen"], x["alter_min"] if x["alter_min"] is not None else 10 ** 9))\n        gef = dict(s433 or {}) if isinstance(s433, dict) else {}\n        gef["sensors"] = ok_rows\n        return liste[:MAX_SENSOREN], (gef if isinstance(s433, dict) else {})\n    except Exception:\n        return [], (s433 if isinstance(s433, dict) else {})\n\n\ndef standort_txt(lat, lon, alt_m):\n    """Formatiert Standort-Zeile fuer den Seitenkopf. Rueckfall: fester Standort."""\n    la, lo, al = _num(lat), _num(lon), _num(alt_m)\n    if la is None or lo is None or not (-90 <= la <= 90 and -180 <= lo <= 180):\n        return STANDORT_TXT\n    if al is None or not (-100 <= al <= 5000):\n        al = STANDORT_FEST[2]\n    ns = "N" if la >= 0 else "S"\n    ew = "E" if lo >= 0 else "W"\n    return ("%.6f° %s, %.6f° %s · %.1f m ü. NN" % (abs(la), ns, abs(lo), ew, al)).replace(".%d m" % int(round(al * 10) % 10), ",%d m" % int(round(al * 10) % 10))\n\n\ndef standort_dict(st=None):\n    """(lat, lon, alt_m, quelle) -> dict fuer /api/wetter und den Seitenkopf. Wirft nie."""\n    try:\n        if isinstance(st, (tuple, list)) and len(st) >= 3:\n            la, lo, al = _num(st[0]), _num(st[1]), _num(st[2])\n            q = _s(st[3], 12) if len(st) >= 4 else "GPS"\n            if la is not None and lo is not None and -90 <= la <= 90 and -180 <= lo <= 180:\n                al = STANDORT_FEST[2] if (al is None or not (-100 <= al <= 5000)) else al\n                return {"lat": round(la, 6), "lon": round(lo, 6), "alt_m": round(al, 1),\n                        "quelle": "GPS" if q == "GPS" else "fest", "txt": standort_txt(la, lo, al)}\n    except Exception:\n        pass\n    return {"lat": STANDORT_FEST[0], "lon": STANDORT_FEST[1], "alt_m": STANDORT_FEST[2], "quelle": "fest", "txt": STANDORT_TXT}\n\n\ndef mesh_norm(mesh=None):\n    """Normalisiert dwd_mesh_status + mesh_weather_status (rein lesend, fuer Kachel 1). Wirft nie."""\n    dwd_out, wx_out = None, {"auto": None, "manual": None}\n    try:\n        if isinstance(mesh, dict):\n            dm = mesh.get("dwd")\n            if isinstance(dm, dict):\n                dwd_out = {\n                    "ok": bool(dm.get("ok")) if dm.get("ok") is not None else None,\n                    "text": _s(dm.get("text"), 120) or None,\n                    "at": _s(dm.get("at"), 24) or None,\n                    "cleared": _s(dm.get("cleared"), 24) or None,\n                }\n                if not any(dwd_out[k] for k in ("text", "at", "cleared")):\n                    dwd_out = None\n            wm = mesh.get("weather")\n            if isinstance(wm, dict):\n                wx_out = {\n                    "auto": _s(wm.get("auto"), 32) or None,\n                    "manual": _s(wm.get("manual"), 32) or None,\n                }\n    except Exception:\n        pass\n    return dwd_out, wx_out\n\n\ndef _hhmm(ts):\n    try:\n        from datetime import datetime\n        from zoneinfo import ZoneInfo\n        return datetime.fromtimestamp(float(ts), ZoneInfo(TZ_NAME)).strftime("%H:%M")\n    except Exception:\n        try:\n            return time.strftime("%H:%M", time.localtime(float(ts)))\n        except Exception:\n            return ""\n\n\ndef _hm_str(z):\n    try:\n        s = str(z or "").strip()\n        if not s or s == "–":\n            return "–"\n        for tok in reversed(s.replace(".", " ").split()):\n            parts = tok.split(":")\n            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():\n                return "%02d:%02d" % (int(parts[0]), int(parts[1]))\n        return s[:8]\n    except Exception:\n        return "–"\n\n\ndef _sensoren_n(n):\n    return "%d Sensor%s" % (n, "" if n == 1 else "en")\n\n\ndef status_433(k2, sensoren, now=None):\n    """Praezisiert den 433-MHz-Status in Kachel 2, wenn Sensoren da sind, aber ausgefiltert oder veraltet (kein falscher Standby)."""\n    try:\n        if not isinstance(k2, dict) or not sensoren:\n            return\n        qs = ((k2.get("boden") or {}).get("quellen")) or []\n        q = next((x for x in qs if isinstance(x, dict) and x.get("key") == "433_mhz"), None)\n        if not q or q.get("wert") is not None:\n            return\n        if any(s.get("einbezogen") for s in sensoren if isinstance(s, dict)):\n            return\n        alt = [s for s in sensoren if isinstance(s, dict) and "älter" in str(s.get("grund") or "")]\n        fil = [s for s in sensoren if isinstance(s, dict) and s.get("grund") and s not in alt]\n        if fil and alt:\n            q["qc"], q["qc_text"] = "Ausgefiltert", "%s ausgefiltert · %d veraltet" % (_sensoren_n(len(fil)), len(alt))\n        elif fil:\n            g = _s(fil[0].get("grund"), 48)\n            q["qc"], q["qc_text"] = "Ausgefiltert", "%s ausgefiltert (%s)" % (_sensoren_n(len(fil)), g)\n        elif alt:\n            q["qc"], q["qc_text"] = "Veraltet", "%s veraltet (älter als 45 Min.)" % _sensoren_n(len(alt))\n        else:\n            return\n        mins = [s["alter_min"] for s in sensoren if isinstance(s, dict) and s.get("alter_min") is not None]\n        if mins and not q.get("t"):\n            q["zeit"] = _hhmm((time.time() if now is None else now) - min(mins) * 60)\n    except Exception:\n        pass\n\n\ndef _find_q(k2, layer, key):\n    try:\n        for q in (((k2 or {}).get(layer) or {}).get("quellen") or []):\n            if isinstance(q, dict) and q.get("key") == key:\n                return q\n    except Exception:\n        pass\n    return {}\n\n\ndef _qc_ampel(qc, hat_wert=False):\n    if qc == "OK" and hat_wert:\n        return "gruen", "fließt ein"\n    if qc == "OK":\n        return "gruen", "aktiv"\n    if qc in ("Drift", "Ausgefiltert", "Veraltet", "Frozen"):\n        return "gelb", str(qc).lower()\n    return "grau", "Standby"\n\n\ndef sensor_ampel(d, now=None):\n    """Kompakte 8-Quellen-Sensor-Ampel fuer /api/wetter und Kachel 3 auf /wetter. Wirft nie."""\n    now = time.time() if now is None else (_num(now) or time.time())\n    d = d if isinstance(d, dict) else {}\n    k1 = d.get("kachel1") if isinstance(d.get("kachel1"), dict) else {}\n    k2 = d.get("kachel2") if isinstance(d.get("kachel2"), dict) else {}\n    k3 = d.get("kachel3") if isinstance(d.get("kachel3"), dict) else {}\n    abd = d.get("abdeckung") if isinstance(d.get("abdeckung"), dict) else (k2.get("abdeckung") if isinstance(k2.get("abdeckung"), dict) else None)\n    dl = d.get("datalink_werte") if isinstance(d.get("datalink_werte"), dict) else (k3.get("datalink_werte") if isinstance(k3.get("datalink_werte"), dict) else {})\n    out = []\n    try:\n        # 1. 433 MHz\n        q433 = _find_q(k2, "boden", "433_mhz")\n        w = q433.get("wert") if isinstance(q433.get("wert"), dict) else None\n        amp, st = _qc_ampel(q433.get("qc"), bool(w))\n        if w:\n            wt = "%s °C" % _fmt(w.get("temp_c"), 1)\n            if w.get("temp_korr_c") is not None and w.get("temp_korr_c") != w.get("temp_c"):\n                wt += " (korr. %s °C)" % _fmt(w.get("temp_korr_c"), 1)\n            if w.get("rh") is not None:\n                wt += " · %s %%" % _fmt(w.get("rh"), 0)\n            if w.get("n_sensoren"):\n                wt += " · %s" % _sensoren_n(int(w["n_sensoren"]))\n        else:\n            wt = _s(q433.get("qc_text") or "kein frischer Sensor", 80)\n        out.append({"key": "433_mhz", "name": "433 MHz", "ampel": amp, "zeit": _hm_str(q433.get("zeit")), "wert": wt, "status": st})\n\n        # 2. EDDN ATIS/METAR\n        qa = _find_q(k2, "boden", "eddn_atis")\n        w = qa.get("wert") if isinstance(qa.get("wert"), dict) else None\n        amp, st = _qc_ampel(qa.get("qc"), bool(w))\n        if w:\n            parts = []\n            if w.get("temp_c") is not None:\n                parts.append("%s °C" % _fmt(w.get("temp_c"), 0))\n            if w.get("qnh") is not None:\n                parts.append("QNH %s hPa" % _fmt(w.get("qnh"), 0))\n            if w.get("kennung"):\n                parts.append("Info %s" % _s(w.get("kennung"), 4))\n            wt = " · ".join(parts) or "aktiv"\n        else:\n            wt = _s(qa.get("qc_text") or "keine frischen Daten", 80)\n        out.append({"key": "eddn_atis", "name": "EDDN ATIS/METAR", "ampel": amp, "zeit": _hm_str(qa.get("zeit")), "wert": wt, "status": st})\n\n        # 3. Mode-S EHS (1090 MHz) inkl. Profil-Abdeckung %\n        qm = _find_q(k2, "mitte", "mode_s_ehs")\n        qj = _find_q(k2, "jet", "mode_s_jet")\n        wm = qm.get("wert") if isinstance(qm.get("wert"), dict) else None\n        wj = qj.get("wert") if isinstance(qj.get("wert"), dict) else None\n        abd_txt = _s(abd.get("text"), 90) if isinstance(abd, dict) and abd.get("text") else ""\n        amp, st = _qc_ampel(qm.get("qc"), bool(wm))\n        if amp == "grau" and (wj or (isinstance(abd, dict) and int(abd.get("mit_sonde") or 0) > 0)):\n            amp, st = "gruen", "fließt ein"\n        parts = []\n        if wm and wm.get("nullgrad_m") is not None:\n            parts.append("0 °C %s m" % _fmt(wm.get("nullgrad_m"), 0))\n        if wj and wj.get("ws_kmh") is not None:\n            parts.append("Jet %s km/h" % _fmt(wj.get("ws_kmh"), 0))\n        if abd_txt:\n            parts.append(abd_txt)\n        wt = " · ".join(parts) or _s(qm.get("qc_text") or "keine frischen Daten", 80)\n        out.append({"key": "mode_s_ehs", "name": "Mode-S EHS", "ampel": amp, "zeit": _hm_str(qm.get("zeit") or qj.get("zeit")), "wert": wt, "status": st})\n\n        # 4. ACARS / VDL2\n        qac = _find_q(k2, "jet", "acars_vdl2")\n        wac = qac.get("wert") if isinstance(qac.get("wert"), dict) else None\n        n6 = int((wac or {}).get("werte_6h") or dl.get("n") or 0)\n        wn = int((wac or {}).get("warnungen") or 0)\n        amp, st = _qc_ampel(qac.get("qc"), bool(wac) and (n6 > 0 or wn > 0))\n        if amp == "grau" and n6 > 0:\n            amp, st = "gelb", "letzte 6 h"\n        if n6 > 0 or wn > 0:\n            wt = "%d Werte (6 h) · %s" % (n6, ("%d Warnung%s" % (wn, "" if wn == 1 else "en")) if wn else "keine Warnungen")\n        else:\n            wt = _s(qac.get("qc_text") or "keine Meldungen (6 h)", 80)\n        out.append({"key": "acars_vdl2", "name": "ACARS / VDL2", "ampel": amp, "zeit": _hm_str(qac.get("zeit") or dl.get("stand")), "wert": wt, "status": st})\n\n        # 5. Forst-QNH (406 m)\n        fb = k3.get("forst_baro") if isinstance(k3.get("forst_baro"), dict) else None\n        dz = next((z for z in (k3.get("zeilen") or []) if isinstance(z, dict) and z.get("key") == "druck" and z.get("quelle") == "Forst"), None)\n        if fb and _num(fb.get("qnh_hpa")) is not None:\n            fts = _num(fb.get("ts"))\n            age = (now - fts) if fts is not None else 0.0\n            if age <= FRISCH_S:\n                amp, st = "gruen", "fließt ein"\n            elif age <= FORST_ALT_S:\n                amp, st = "gelb", "veraltet"\n            else:\n                amp, st = "grau", "Standby"\n            q_val = _num((dz or {}).get("qnh_hpa")) or _num(fb.get("qnh_hpa"))\n            wt = "%s hPa QNH" % _fmt(q_val, 1)\n            d3 = _num(fb.get("d3_hpa"))\n            if d3 is not None:\n                wt += " · %s%s hPa/3 h" % ("+" if d3 >= 0 else "−", _fmt(abs(d3), 1))\n            off = _num((dz or {}).get("qnh_offset_hpa"))\n            if off is not None and off != 0:\n                wt += " · kal."\n            zt = _hhmm(fts) if fts is not None else _hm_str((dz or {}).get("stand"))\n        else:\n            amp, st, wt, zt = "grau", "Standby", "kein aktueller QNH-Wert", "–"\n        out.append({"key": "forst_qnh", "name": "Forst-QNH (406 m)", "ampel": amp, "zeit": zt, "wert": wt, "status": st})\n\n        # 6. T-Beam / Wettersonde (mit 3-h-Fenster)\n        qtb = _find_q(k2, "mitte", "t_beam")\n        su = k2.get("sonden_udp") if isinstance(k2.get("sonden_udp"), dict) else {}\n        sa = su.get("aktive") if isinstance(su.get("aktive"), list) else []\n        zl0 = su.get("zuletzt") if isinstance(su.get("zuletzt"), dict) else None\n        sonde_aktiv_hp = bool(isinstance(abd, dict) and abd.get("sonde_aktiv"))\n        if sa:\n            s0 = sa[0] if isinstance(sa[0], dict) else {}\n            amp, st = "gruen", "aktiv · fließt ein"\n            wt = "%s · %s m" % (_s(s0.get("serial") or "Sonde", 18), _fmt(s0.get("alt_m"), 0))\n            if len(sa) > 1:\n                wt += " (+%d)" % (len(sa) - 1)\n            zt = _hm_str((su.get("tbeam") or {}).get("zeit") or qtb.get("zeit"))\n        elif sonde_aktiv_hp:\n            amp, st = "gruen", "3-h-Fenster aktiv"\n            wt = ("Zuletzt %s · max %s m" % (_s(zl0.get("serial"), 18), _fmt(zl0.get("max_alt_m"), 0))) if zl0 else "Aufstieg im 3-h-Fenster"\n            zt = _hm_str(qtb.get("zeit") or (su.get("tbeam") or {}).get("zeit"))\n        elif zl0:\n            amp, st = "gelb", "letzte Sonde"\n            wt = "%s · max %s m · %s" % (_s(zl0.get("serial"), 18), _fmt(zl0.get("max_alt_m"), 0), _s(zl0.get("alter_txt") or "–", 24))\n            zt = _hm_str((su.get("tbeam") or {}).get("zeit") or qtb.get("zeit"))\n        else:\n            tqc = su.get("tbeam_qc") or qtb.get("qc") or "Standby"\n            amp = "gelb" if tqc == "OK" else "grau"\n            st = "bereit · 3-h-Fenster" if tqc == "OK" else "Standby"\n            wt = _s(su.get("status") or qtb.get("qc_text") or "0 Sonden aktiv (3-h-Fenster)", 80)\n            zt = _hm_str((su.get("tbeam") or {}).get("zeit") or qtb.get("zeit"))\n        out.append({"key": "t_beam", "name": "T-Beam / Wettersonde", "ampel": amp, "zeit": zt, "wert": wt, "status": st})\n\n        # 7. Open-Meteo (Online-Lehrer / Rückfall)\n        if k1.get("ok") and not k1.get("offline"):\n            amp, st = "gruen", "Online-Lehrer"\n            wt = "%s °C · %s" % (_fmt(k1.get("temp"), 1), _s(k1.get("quelle") or "Open-Meteo", 32))\n            zt = _hm_str(k1.get("zeit"))\n        elif k1.get("ok"):\n            amp, st = "gelb", "Offline-Cache"\n            wt = "%s °C · Cache (%s Min.)" % (_fmt(k1.get("temp"), 1), k1.get("alter_min") if k1.get("alter_min") is not None else "–")\n            zt = _hm_str(k1.get("zeit"))\n        else:\n            amp, st, wt, zt = "grau", "Standby", "kein Online-Stand", "–"\n        out.append({"key": "open_meteo", "name": "Open-Meteo", "ampel": amp, "zeit": zt, "wert": wt, "status": st})\n\n        # 8. Mesh 1 (Node-Sensoren) – vorbereiteter Steckplatz fuer Stufe 3\n        out.append({"key": "mesh1_nodes", "name": "Mesh 1 (Node-Sensoren)", "ampel": "grau", "zeit": "–",\n                    "wert": "Temp. / Feuchte / Druck", "status": "Vorbereitet · Stufe 3"})\n    except Exception:\n        pass\n    return out\n\n\ndef api_antwort(ergebnis, sensoren=None, now=None, standort=None, mesh=None):\n    """wetter_mos.berechnen() + Sensorliste + Live-Standort + Mesh-Status -> JSON fuer /api/wetter. Wirft nie."""\n    try:\n        d = dict(ergebnis or {})\n        k1 = dict(d.get("kachel1") or {})\n        dwd_m, wx_m = mesh_norm(mesh)\n        if dwd_m is not None or "dwd_mesh_status" not in k1:\n            k1["dwd_mesh_status"] = dwd_m\n        if mesh is not None or "mesh_weather_status" not in k1:\n            k1["mesh_weather_status"] = wx_m\n        d["kachel1"] = k1\n        k2 = dict(d.get("kachel2") or {})\n        k2["sensoren_433"] = list(sensoren or [])\n        status_433(k2, k2["sensoren_433"], now)\n        d["kachel2"] = k2\n        for k in ("kachel3", "kachel4"):\n            d.setdefault(k, {})\n        k3 = d.get("kachel3") if isinstance(d.get("kachel3"), dict) else {}\n        if "kurzprognose" not in d:\n            d["kurzprognose"] = k3.get("kurzprognose")\n        if "datalink_werte" not in d:\n            d["datalink_werte"] = k3.get("datalink_werte")\n        if "abdeckung" not in d:\n            d["abdeckung"] = k2.get("abdeckung")\n        d["sensor_ampel"] = sensor_ampel(d, now)\n        d["page"] = VERSION\n        so = standort_dict(standort)\n        d["standort_live"] = so\n        d["standort_txt"] = so["txt"]\n        return d\n    except Exception:\n        return {"ok": False, "page": VERSION, "standort_txt": STANDORT_TXT,\n                "kachel1": {"dwd_mesh_status": None, "mesh_weather_status": {"auto": None, "manual": None}},\n                "kachel2": {"sensoren_433": []}, "kachel3": {}, "kachel4": {},\n                "kurzprognose": None, "datalink_werte": None, "abdeckung": None, "sensor_ampel": []}\n\n\nCSS = r"""\n<style id="wetterPageCss">\nbody{margin:0;font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;padding:12px;max-width:100%}\n.wp-wrap{display:grid;grid-template-columns:minmax(0,1fr);gap:0 12px}\n@media (min-width:900px){.wp-wrap{grid-template-columns:repeat(2,minmax(0,1fr))}}\n.wp-kopf{font-size:.78rem;color:#94a3b8;margin:2px 2px 10px;overflow-wrap:anywhere}\n.wp-kopf .wq{opacity:.75}\n.card.wp{background:#1e293b;border-radius:12px;padding:14px;margin-bottom:12px;border:1px solid #334155;min-width:0;box-sizing:border-box}\n.wp .title{display:flex;align-items:center;gap:.5em;flex-wrap:wrap;font-size:1rem;font-weight:600;color:#e2e8f0;margin-bottom:8px}\n.wp .title .bd{margin-left:auto}\n.bd{display:inline-block;padding:1px 8px;border-radius:999px;font-size:.72rem;font-weight:600;line-height:1.5;white-space:nowrap;border:1px solid transparent}\n.bd.ok{color:#86efac;background:rgba(34,197,94,.12);border-color:rgba(34,197,94,.35)}\n.bd.dr{color:#fcd34d;background:rgba(245,158,11,.12);border-color:rgba(245,158,11,.4)}\n.bd.fr{color:#fca5a5;background:rgba(239,68,68,.12);border-color:rgba(239,68,68,.4)}\n.bd.sb{color:#94a3b8;background:rgba(148,163,184,.10);border-color:rgba(148,163,184,.3)}\n.bd.bl{color:#93c5fd;background:rgba(59,130,246,.12);border-color:rgba(59,130,246,.35)}\n.wp .big{font-size:1.9rem;font-weight:700;line-height:1.1}\n.wp .small{font-size:.8rem;color:#94a3b8;overflow-wrap:anywhere}\n.wp .sec{border-top:1px solid #334155;margin-top:10px;padding-top:8px}\n.wp .sh{font-size:.78rem;font-weight:600;color:#94a3b8;margin-bottom:4px}\n.wp .zl{display:flex;gap:8px;align-items:flex-start;font-size:.88rem;padding:3px 0;line-height:1.35}\n.wp .zl .n{flex:1;min-width:0;overflow-wrap:anywhere}\n.wp .zl .z{font-size:.72rem;color:#94a3b8;white-space:nowrap;flex:0 0 auto}\n.wp .rot{color:#fca5a5}.wp .gelb{color:#fcd34d}.wp .gruen{color:#86efac}.wp .grau{color:#94a3b8}\n.wp .kp-box{background:rgba(15,23,42,.55);border:1px solid #334155;border-radius:8px;padding:9px 10px;margin-bottom:8px}\n.wp .kp-txt{font-size:.94rem;font-weight:500;line-height:1.4;color:#f1f5f9;overflow-wrap:anywhere}\n.wp .kp-meta{font-size:.74rem;color:#94a3b8;margin-top:4px;overflow-wrap:anywhere}\n.wp .sa-list{display:flex;flex-direction:column;gap:4px}\n.wp .sa-row{display:flex;align-items:flex-start;gap:8px;padding:5px 0;border-bottom:1px solid #263449;font-size:.84rem;line-height:1.32}\n.wp .sa-row:last-child{border-bottom:none}\n.wp .sa-dot{width:9px;height:9px;border-radius:50%;flex:0 0 9px;margin-top:4px;background:#64748b}\n.wp .sa-dot.gruen{background:#22c55e;box-shadow:0 0 0 2px rgba(34,197,94,.2)}\n.wp .sa-dot.gelb{background:#eab308;box-shadow:0 0 0 2px rgba(234,179,8,.2)}\n.wp .sa-dot.grau{background:#64748b}\n.wp .sa-main{flex:1;min-width:0;overflow-wrap:anywhere}\n.wp .sa-top{display:flex;align-items:baseline;gap:6px;flex-wrap:wrap}\n.wp .sa-name{font-weight:600;color:#e2e8f0}\n.wp .sa-st{font-size:.72rem;color:#94a3b8;margin-left:auto;white-space:nowrap}\n.wp .sa-val{font-size:.78rem;color:#cbd5e1;margin-top:1px;overflow-wrap:anywhere}\n.wp .sa-val.grau{color:#94a3b8}\n.wp details.zi{border-top:1px solid #334155;margin-top:10px;padding-top:6px;font-size:.82rem;color:#cbd5e1}\n.wp details.zi>summary{cursor:pointer;color:#94a3b8;font-weight:600;list-style:none;min-height:34px;display:flex;align-items:center;-webkit-tap-highlight-color:transparent}\n.wp details.zi>summary::-webkit-details-marker{display:none}\n.wp details.zi>summary:before{content:"▸";display:inline-block;width:1.1em}\n.wp details.zi[open]>summary:before{content:"▾"}\n.wp table{width:100%;border-collapse:collapse;font-size:.78rem;table-layout:auto}\n.wp td,.wp th{padding:4px 4px;text-align:left;border-bottom:1px solid #263449;vertical-align:top;overflow-wrap:anywhere}\n.wp th{color:#94a3b8;font-weight:600}\n.wp .bar{height:6px;border-radius:3px;background:#334155;overflow:hidden;margin:4px 0 2px}\n.wp .bar>i{display:block;height:100%;background:#38bdf8}\n.wp .bar.fr>i{background:#f59e0b}\n.wp .rad-g{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin:6px 0}\n.wp .rad-s{background:#0f172a;border:1px solid #334155;border-radius:8px;padding:6px 4px;text-align:center}\n.wp .rad-s.ak{border-color:#38bdf8;background:rgba(56,189,248,.12)}\n.wp .rad-s .rk{font-size:.72rem;color:#94a3b8;font-weight:700}\n.wp .rad-s .rv{font-size:.9rem;font-weight:700;color:#e2e8f0;margin-top:2px}\n.wp .rad-s .ra{font-size:.66rem;color:#7dd3fc;margin-top:1px}\n.wp .btn{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:8px;padding:6px 12px;font-size:.82rem;cursor:pointer;min-height:36px}\n.wp .btn:active{background:#334155}\n.wp .btn.full{width:100%;text-align:center;font-weight:600}\n.wp .mesh-st{font-size:.78rem;color:#94a3b8;margin-top:5px;min-height:1em;overflow-wrap:anywhere}\n.wp .ml{font-size:.76rem;color:#94a3b8;margin-top:5px;line-height:1.4;overflow-wrap:anywhere}\n</style>\n"""\n\nJS = r"""\n<script id="wetterPageJs">(function(){\nvar D=null,ZK=\'wetterZi\',ZI={},MWS=null;\ntry{ZI=JSON.parse(localStorage.getItem(ZK)||\'{}\')||{};}catch(e){ZI={};}\nfunction esc(s){return String(s==null?\'\':s).replace(/[&<>"\']/g,function(c){return {\'&\':\'&\',\'<\':\'<\',\'>\':\'>\',\'"\':\'"\',"\'":\'&#39;\'}[c];});}\nfunction n(v,d){if(v===null||v===undefined||v===\'\'||isNaN(+v))return \'–\';return Number(v).toFixed(d||0).replace(\'.\',\',\');}\nfunction bd(t,c){return \'<span class="bd \'+c+\'">\'+esc(t)+\'</span>\';}\nfunction qcb(q){var c={\'OK\':\'ok\',\'Drift\':\'dr\',\'Frozen\':\'fr\',\'Standby\':\'sb\',\'Ausgefiltert\':\'dr\',\'Veraltet\':\'dr\'}[q]||\'sb\';return bd(q||\'Standby\',c);}\nfunction hm(z){var m=String(z==null?\'\':z).match(/(\\d{1,2}):(\\d{2})(?::\\d{2})?\\s*$/);if(!m)return \'\';return (m[1].length<2?\'0\':\'\')+m[1]+\':\'+m[2];}\nfunction pl(x,e,m){return x+\' \'+(x==1?e:m);}\nfunction lv(l){return l===\'rot\'?\'rot\':(l===\'gelb\'?\'gelb\':\'\');}\nfunction zi(k,titel,inner){var o=ZI[k]?\' open\':\'\';return \'<details class="zi" data-k="\'+esc(k)+\'"\'+o+\'><summary>\'+esc(titel)+\'</summary>\'+inner+\'</details>\';}\nfunction alt(m){if(m===null||m===undefined)return \'\';if(m<1)return \'gerade eben\';if(m<120)return \'vor \'+m+\' Min.\';return \'vor \'+n(m/60,1)+\' Std.\';}\nfunction sec(t,inner){return \'<div class="sec"><div class="sh">\'+esc(t)+\'</div>\'+inner+\'</div>\';}\nfunction zl(txt,cls,z,extra){return \'<div class="zl"><div class="n \'+(cls||\'\')+\'">\'+txt+\'</div>\'+(z?\'<div class="z">\'+esc(z)+\'</div>\':\'\')+(extra||\'\')+\'</div>\';}\nfunction k1(k){var h=\'\',b;\nif(!k||!k.ok){b=bd(\'Kein Stand\',\'sb\');}else if(k.offline){b=bd(\'Offline-Cache · \'+(alt(k.alter_min)||\'–\'),\'dr\');}else{b=bd(\'Online\',\'ok\');}\nh+=\'<div class="title">🌐 Online-Wetter <span class="small">DWD / Referenz-Lehrer</span>\'+b+\'</div>\';\nif(k&&k.ok){h+=\'<div class="big">\'+esc(k.icon||\'\')+\' \'+n(k.temp,1)+\' °C</div><div class="small">\'+esc(k.quelle||\'\')+\' · Stand \'+esc(k.zeit||\'–\')+(k.sunshine!=null?\' · Sonne heute \'+n(k.sunshine,1)+\' h\':\'\')+\'</div>\';}\nelse{h+=\'<div class="small">Noch kein gespeicherter Online-Stand.</div>\';}\nvar dw=(k&&k.dwd)||{},it=dw.items||[],s=\'\';\nif(!it.length){s=zl(\'Keine DWD-Warnungen\',\'gruen\');}\nelse{for(var i=0;i<it.length;i++){var w=it[i],c=w.level>=3?\'rot\':(w.level>=2?\'gelb\':\'\');s+=zl(esc(w.event||w.headline||\'Warnung\')+(w.level?\' (Stufe \'+w.level+\')\':\'\'),c,w.end?(\'bis \'+String(w.end).slice(0,16)):\'\');}}\nvar dm=k&&k.dwd_mesh_status;\nif(dm&&(dm.cleared||dm.text||dm.at)){var dmt=\'Mesh · \'+(dm.cleared?(\'Entwarnung \'+dm.cleared):(dm.text?String(dm.text).slice(0,80):\'–\'))+(dm.at?(\' · \'+dm.at):\'\');s+=\'<div class="mesh-st" id="dwdMeshLine">\'+esc(dmt)+\'</div>\';}\nh+=sec(\'DWD-Warnungen\',s);\nvar wb=k&&k.wbi;h+=sec(\'Waldbrand-Index (WBI)\',wb?zl(\'Stufe \'+n(wb.wbi,0)+\' · \'+esc(wb.station||\'\')+(wb.datum?\' · \'+esc(wb.datum):\'\')+(wb.stale?\' · alt\':\'\'),wb.wbi>=4?\'rot\':(wb.wbi>=3?\'gelb\':\'\')):zl(\'keine Daten\',\'grau\'));\nvar ds=(k&&k.days)||[],t=\'\';\nif(ds.length){t=\'<table><tr><th>Tag</th><th></th><th>Max</th><th>Min</th><th>Sonne</th></tr>\';for(var j=0;j<ds.length;j++){var x=ds[j];t+=\'<tr><td>\'+esc(x.weekday||\'\')+\' \'+esc(x.date||\'\')+\'</td><td>\'+esc(x.icon||\'\')+\'</td><td>\'+n(x.max,0)+\' °</td><td>\'+n(x.min,0)+\' °</td><td>\'+(x.sun!=null?n(x.sun,1)+\' h\':\'–\')+\'</td></tr>\';}t+=\'</table>\';}\nelse{t=\'<div class="small">keine Vorhersage gespeichert</div>\';}\nh+=zi(\'k1\',\'5-Tage-Vorhersage\',t);\nvar mw=(k&&k.mesh_weather_status)||{},ma=mw.auto||\'\',mm=mw.manual||\'\';\nvar mh=\'<button id="meshWeatherBtn" class="btn full" type="button">📡 Wetter an Mesh (Kalchreuth + Schnaittach)</button>\';\nmh+=\'<div id="meshWeatherStatus" class="mesh-st"\'+(MWS?\' style="color:\'+MWS.c+\'"\':\'\')+\'>\'+(MWS?esc(MWS.t):\'\')+\'</div>\';\nmh+=\'<div class="ml"><span id="meshAutoLine" style="color:\'+(ma?\'#22c55e\':\'#eab308\')+\'">A · \'+esc(ma||\'noch keine Auto-Sendung\')+\'</span> · <span id="meshManualLine">M · \'+esc(mm||\'–\')+\'</span> · auto alle 3 h</div>\';\nh+=sec(\'Mesh-Versand\',mh);return h;}\n/* wetter-radar-1 */\nfunction k3Radar(r){if(!r||!r.sektoren)return \'\';var o=[\'N\',\'O\',\'S\',\'W\'],hw=(r.hoehenwind_dir!=null&&r.hoehenwind_kmh!=null)?(\'Höhenwind \'+r.hoehenwind_dir+\'° · \'+r.hoehenwind_kmh+\' km/h\'):\'\';\nvar b=\'<div class="rad-g">\';for(var i=0;i<o.length;i++){var s=o[i],x=r.sektoren[s]||{},ak=r.aktiv_sektor===s;\nb+=\'<div class="rad-s\'+(ak?\' ak\':\'\')+\'"><div class="rk">\'+s+\'</div><div class="rv">\'+(x.km>0?x.km+\' km\':\'–\')+\'</div>\'+(ak?\'<div class="ra">Anströmung</div>\':\'\')+\'</div>\';}\nb+=\'</div>\';\nif(r.front&&r.front.erkannt){var f=r.front,p=Math.max(5,Math.min(100,f.fortschritt_pct||10));\nb+=\'<div class="small">Front aus \'+esc(f.sektor_name||f.sektor)+\' · ETA ca. \'+f.eta_min+\' Min. · Zug \'+f.zug_kmh+\' km/h · \'+f.km+\' km</div><div class="bar fr"><i style="width:\'+p+\'%"></i></div>\';}\nif(r.blindflug_warn&&r.blindflug_text){b+=zl(esc(r.blindflug_text),\'gelb\');}\nreturn sec(\'360°-Sichtweiten- & Fronten-Radar\'+(hw?\' · \'+esc(hw):\'\'),b);}\nfunction progBadge(k,k4){var l=(k4&&k4.lehrer)||{};if(k&&k.autark)return bd(\'Autark · Offline\',\'dr\');if(k&&(k.modus||!k.autark)){return l.gesperrt?bd(\'Online · pausiert\',\'dr\'):bd(\'Online · lernt\',\'ok\');}return bd(\'Standby\',\'sb\');}\nfunction k3(k){var k4d=(D&&D.kachel4)||{};\nvar h=\'<div class="title">🧠 Zentrale Prognose <span class="small">3–12 h · MOS + Datalink</span>\'+progBadge(k,k4d)+\'</div>\';\nvar kp=(k&&k.kurzprognose)||(D&&D.kurzprognose)||null;\nvar z=(k&&k.zeilen)||[];\nif(!kp&&!z.length)return h+\'<div class="small">noch keine Daten</div>\';\nif(kp&&kp.t){h+=\'<div class="kp-box"><div class="kp-txt \'+lv(kp.lvl)+\'">\'+esc(kp.t)+\'</div>\';\nvar km=[];if(kp.stand)km.push(\'Stand \'+kp.stand);if(kp.basis)km.push(kp.basis);\nif(km.length)h+=\'<div class="kp-meta">\'+esc(km.join(\' · \'))+\'</div>\';h+=\'</div>\';}\nfor(var i=0;i<z.length;i++)h+=zl(esc(z[i].t),lv(z[i].lvl));\nif(k&&k.radar)h+=k3Radar(k.radar);\nvar kf=z[0]&&z[0].konfidenz,t=\'\';\nif(kf){t=zl(\'Konfidenz: \'+kf.prozent+\' % (\'+esc(kf.stufe)+\')\',\'\')+zl(\'Frische Quellen: \'+(kf.quellen&&kf.quellen.length?esc(kf.quellen.join(\', \')):\'keine\'),\'grau\')+(kf.spread!=null?zl(\'Streuung der Quellen: \'+n(kf.spread,0)+\' m\',\'grau\'):\'\');}\nh+=zi(\'k3\',\'Konfidenz & Quellen\',t+\'<div class="small">Stand \'+esc((k&&k.stand)||\'–\')+\'</div>\');\nvar dl=(k&&k.datalink_werte)||(D&&D.datalink_werte)||null;\nvar dlz=(dl&&dl.zeilen)||[],dlt=\'\';\nif(dlz.length){for(var j=0;j<dlz.length;j++){var x=dlz[j];dlt+=zl(esc(x.t),lv(x.lvl),hm(x.zeit)||x.zeit||\'\');}}\nelse{dlt=\'<div class="small">Noch keine Wetterwerte aus Datalink (6 h).</div>\';}\nif(dl&&dl.fuss)dlt+=\'<div class="small" style="margin-top:4px">\'+esc(dl.fuss)+\'</div>\';\nh+=zi(\'k3dl\',\'Datalink-Rohwerte (6 h)\'+(dl&&dl.n?\' (\'+dl.n+\')\':\'\'),dlt);\nreturn h;}\nfunction k2(k){var h=\'<div class="title">📡 Sensor-Ampel <span class="small">Was liefert gerade?</span>\'+(k&&k.regime_name?bd(k.regime_name,\'bl\'):\'\')+\'</div>\';\nvar sa=(D&&D.sensor_ampel)||[];\nif(sa.length){var s=\'<div class="sa-list">\';\nfor(var i=0;i<sa.length;i++){var r=sa[i],ac=r.ampel===\'gruen\'?\'gruen\':(r.ampel===\'gelb\'?\'gelb\':\'grau\');\ns+=\'<div class="sa-row"><span class="sa-dot \'+ac+\'" aria-hidden="true"></span><div class="sa-main"><div class="sa-top"><span class="sa-name">\'+esc(r.name)+\'</span><span class="sa-st">\'+esc(r.status||\'\')+(r.zeit&&r.zeit!==\'–\'?\' · \'+esc(r.zeit):\'\')+\'</span></div><div class="sa-val\'+(ac===\'grau\'?\' grau\':\'\')+\'">\'+esc(r.wert||\'–\')+\'</div></div></div>\';}\ns+=\'</div>\';h+=s;}\nelse{h+=\'<div class="small">noch keine Sensordaten</div>\';}\n/* sonde-udp-1 *//* sonde-ui-mos-1 */\nvar su=k&&k.sonden_udp;\nif(su&&su.aktive&&su.aktive.length){var akt=\'\';\nfor(var q=0;q<su.aktive.length;q++){var so=su.aktive[q],tg=so.tag?\' \'+bd(so.tag,\'dr\'):\'\';\nvar ln=\'<b>\'+esc(so.serial)+\'</b>\'+(so.typ?\' (\'+esc(so.typ)+\')\':\'\')+tg+\' · \'+esc(so.status||\'\')+(so.alt_m!=null?\' · \'+n(so.alt_m,0)+\' m\':\'\');\nif(so.land_km!=null&&so.land_url){ln+=\' · <a href="\'+esc(so.land_url)+\'" target="_blank" rel="noopener" class="gelb" style="text-decoration:underline">Landung \'+n(so.land_km,1)+\' km \'+esc(so.land_richtung||\'\')+(so.land_eta_min!=null?\' (~\'+so.land_eta_min+\' Min.)\':\'\')+\'</a>\';}\nakt+=zl(ln,\'gelb\');}\nh+=sec(\'Aktive Wettersonde\',akt);}\nvar se=(k&&k.sensoren_433)||[],t=\'\';\nif(se.length){t=\'<table><tr><th>Sensor</th><th>Kanal</th><th>Temp.</th><th>Alter</th><th></th></tr>\';for(var m=0;m<se.length;m++){var x=se[m];t+=\'<tr><td>\'+esc(x.name)+(x.id?\' <span class="grau">#\'+esc(x.id)+\'</span>\':\'\')+\'</td><td>\'+esc(x.kanal||\'–\')+\'</td><td>\'+n(x.temp_c,1)+\' °C</td><td>\'+(x.alter_min!=null?x.alter_min+\' Min.\':\'–\')+\'</td><td>\'+(x.einbezogen?\'<span class="gruen">fließt ein</span>\':\'<span class="grau">\'+esc(x.grund)+\'</span>\')+\'</td></tr>\';}t+=\'</table>\';}\nelse{t=\'<div class="small">Zurzeit kein 433-MHz-Sensor empfangen.</div>\';}\nh+=zi(\'k2\',\'433-MHz-Einzelsensoren (\'+se.length+\')\',t+\'<div class="small" style="margin-top:4px">Median aller frischen Außensensoren, Ausreißer werden automatisch ausgeblendet.</div>\');\nif(su){var sv=su.verlauf_12h||[],vt=\'\';\nif(sv.length){vt=\'<table><tr><th>Sonde</th><th>Startort</th><th>Max</th><th>Status</th><th>Dist.</th></tr>\';\nfor(var v=0;v<sv.length;v++){var xv=sv[v],dk=(xv.dist_km!=null?n(xv.dist_km,1)+\' km\':\'–\');\nif(xv.osm_url)dk=\'<a href="\'+esc(xv.osm_url)+\'" target="_blank" rel="noopener" style="color:#7dd3fc">\'+dk+\'</a>\';\nvt+=\'<tr><td>\'+esc(xv.serial)+(xv.tag?\' <span class="gelb">\'+esc(xv.tag)+\'</span>\':\'\')+\'</td><td>\'+esc(xv.startort||\'–\')+\'</td><td>\'+(xv.max_alt_m!=null?n(xv.max_alt_m,0)+\' m\':\'–\')+\'</td><td>\'+esc(xv.status||\'–\')+\'</td><td>\'+dk+\'</td></tr>\';}\nvt+=\'</table>\';}else{vt=\'<div class="small">Keine Wettersonden in den letzten 12 Stunden.</div>\';}\nh+=zi(\'k2s\',\'12h-Sonden-Vergleich (\'+sv.length+\')\',vt);\nvar sd=\'<div class="small">\'+esc(su.status||\'Standby\')+\'</div>\';\nif(su.zuletzt){var zl0=su.zuletzt,ztxt=\'Zuletzt: \'+esc(zl0.serial)+(zl0.typ?\' (\'+esc(zl0.typ)+\')\':\'\')+\' · \'+esc(zl0.startort||\'Unbekannt\')+(zl0.max_alt_m!=null?\' · max \'+n(zl0.max_alt_m,0)+\' m\':\'\')+(zl0.alter_txt?\' · \'+esc(zl0.alter_txt):\'\');\nif(zl0.osm_url)ztxt+=\' · <a href="\'+esc(zl0.osm_url)+\'" target="_blank" rel="noopener" style="color:#7dd3fc">Karte</a>\';\nsd+=\'<div class="small" style="margin-top:4px">\'+ztxt+\'</div>\';}\nh+=zi(\'k2sd\',\'T-Beam & Sonden-Details\',sd);}\nreturn h;}\nfunction lehr(k){var l=(k&&k.lehrer)||{},g=String(l.grund||\'\');if(!l.gesperrt)return [\'Lernt\',\'ok\'];if(/Front/i.test(g))return [\'Pausiert (Front)\',\'dr\'];if(/offline|kein Online/i.test(g))return [\'Eingefroren (Offline)\',\'sb\'];return [\'Pausiert\',\'sb\'];}\nfunction offTxt(x){if(x.offset_text&&x.offset_text!==\'–\')return esc(x.offset_text);if(x.offset_hpa!=null)return (x.offset_hpa>=0?\'+\':\'−\')+n(Math.abs(x.offset_hpa),1)+\' hPa\';if(x.offset_c!=null){var u=x.einheit||\'°C\';return (x.offset_c>0?\'+\':\'\')+n(x.offset_c,1)+\' \'+esc(u);}return \'<span class="grau">–</span>\';}\nfunction k4(k){var lt=lehr(k),h=\'<div class="title">🧪 Lernfortschritt · Kalibrierung <span class="small">Regime-MOS</span>\'+bd(lt[0],lt[1])+\'</div>\';\nif(!k||!k.regime){return h+\'<div class="small">noch keine Daten</div>\';}\nvar rg=k.reifegrad||{};h+=\'<div class="small">\'+esc(rg.text||\'\')+\'</div><div class="bar"><i style="width:\'+Math.max(0,Math.min(100,rg.prozent||0))+\'%"></i></div>\';\nh+=sec(\'Trefferquote\',zl(\'Hit-Rate \'+(k.hit_rate!=null?n(k.hit_rate*100,0)+\' %\':\'–\')+\' · Brier \'+(k.brier!=null?n(k.brier,3):\'–\')+\' · \'+pl(k.n_eval||0,\'Prüfung\',\'Prüfungen\'),\'\'));\nvar rr=k.regime||[],by={},ord=[];for(var i=0;i<rr.length;i++){var r=rr[i];if(!by[r.quelle]){by[r.quelle]={name:r.quelle_name,l:[]};ord.push(r.quelle);}by[r.quelle].l.push(r);}\nvar s=\'<table><tr><th>Quelle</th><th>Regime</th><th>Lernstand</th><th>Offset</th></tr>\';\nfor(var a=0;a<ord.length;a++){var g=by[ord[a]];for(var b=0;b<g.l.length;b++){var x=g.l[b];s+=\'<tr><td>\'+(b?\'\':esc(g.name))+\'</td><td>\'+esc(x.regime_name)+\'</td><td>\'+(x.aktiv?\'<span class="gruen">aktiv \'+x.episoden+\'/\'+x.ziel+\'</span>\':x.episoden+\'/\'+x.ziel+\' (\'+x.prozent+\' %)\')+\'</td><td>\'+offTxt(x)+\'</td></tr>\';}}\ns+=\'</table>\';\nh+=zi(\'k4t\',\'Lernphase je Quelle × Regime (\'+ord.length+\' Quellen)\',s);\nvar l=k.lehrer||{},t=\'<div class="small">Lernstatus: \'+esc(l.grund||\'aktiv\')+\' · Letzter Lauf: \'+esc(k.letzter_lauf||\'–\')+\' · Offene Prüfungen: \'+(k.pending||0)+\'</div>\';\nt+=\'<div class="small" style="margin-top:4px">Regeln: höchstens 1×/Std. lernen, ab 50 Episoden je Regime aktiv, nur Online-Referenz, bei Front (> 2 hPa/3 h) oder Offline eingefroren.</div>\';\nt+=\'<div style="margin-top:10px;display:flex;gap:8px;align-items:center;flex-wrap:wrap"><button type="button" class="btn" id="wpReset">Kalibrierung zurücksetzen</button><span class="small" id="wpResetMsg"></span></div>\';\nh+=zi(\'k4\',\'Regeln, letzter Lauf & Zurücksetzen\',t);\nreturn h;}\nasync function sendMeshWeather(){var btn=document.getElementById(\'meshWeatherBtn\'),st=document.getElementById(\'meshWeatherStatus\');\nif(btn)btn.disabled=true;\nMWS={c:\'#94a3b8\',t:\'⏳ wird ans Mesh gesendet …\'};\nif(st){st.style.color=MWS.c;st.textContent=MWS.t;}\ntry{\nvar r=await fetch(\'/api/mesh_weather\',{method:\'POST\',credentials:\'same-origin\',headers:{\'Content-Type\':\'application/json\',\'X-Mesh-Post\':\'1\'},body:\'{}\'});\nvar d=await r.json();\nif(d&&d.ok){\nvar txt=\'✓ Wetter ins Mesh · \'+(d.at||\'\');\nMWS={c:\'#22c55e\',t:txt};\nif(st){st.style.color=\'#22c55e\';st.textContent=txt;}\nvar mEl=document.getElementById(\'meshManualLine\'),aEl=document.getElementById(\'meshAutoLine\');\nif(mEl&&d.manual)mEl.textContent=\'M · \'+d.manual;\nif(aEl&&d.auto){aEl.textContent=\'A · \'+d.auto;aEl.style.color=\'#22c55e\';}\nif(D&&D.kachel1){D.kachel1.mesh_weather_status=D.kachel1.mesh_weather_status||{};if(d.manual)D.kachel1.mesh_weather_status.manual=d.manual;if(d.auto)D.kachel1.mesh_weather_status.auto=d.auto;}\n}else{\nMWS={c:\'#ef4444\',t:\'✗ Nicht gesendet (oder zu früh)\'};\nif(st){st.style.color=\'#ef4444\';st.textContent=MWS.t;}\n}}catch(e){\nMWS={c:\'#ef4444\',t:\'✗ Netzwerkfehler\'};\nif(st){st.style.color=\'#ef4444\';st.textContent=MWS.t;}\n}\nif(btn)setTimeout(function(){var b=document.getElementById(\'meshWeatherBtn\');if(b)b.disabled=false;},3000);}\nwindow.sendMeshWeather=sendMeshWeather;\nfunction hook(){var ds=document.querySelectorAll(\'#wpWrap details.zi\');for(var i=0;i<ds.length;i++){ds[i].addEventListener(\'toggle\',function(){var k=this.getAttribute(\'data-k\');ZI[k]=this.open?1:0;try{localStorage.setItem(ZK,JSON.stringify(ZI));}catch(e){}});}\nvar b=document.getElementById(\'wpReset\');if(b)b.addEventListener(\'click\',reset);\nvar mb=document.getElementById(\'meshWeatherBtn\');if(mb)mb.addEventListener(\'click\',sendMeshWeather);}\nfunction set(id,f,d){var e=document.getElementById(id);if(!e)return;try{e.innerHTML=f(d);}catch(x){e.innerHTML=\'<div class="small">Anzeige nicht möglich</div>\';}}\nfunction render(d){if(!d)return;D=d;set(\'wk1\',k1,d.kachel1);set(\'wk3\',k3,d.kachel3);set(\'wk2\',k2,d.kachel2);set(\'wk4\',k4,d.kachel4);\nvar s=document.getElementById(\'wpStand\');if(s)s.textContent=\'Stand \'+(d.stand||\'–\')+\' · Europe/Berlin\';\nvar o=document.getElementById(\'wpOrt\'),so=d.standort_live||{};if(o&&d.standort_txt)o.textContent=d.standort_txt;var oq=document.getElementById(\'wpOrtQ\');if(oq)oq.textContent=so.quelle?\'(\'+(so.quelle===\'GPS\'?\'GPS\':\'fest\')+\')\':\'\';hook();}\nfunction laden(){fetch(\'/api/wetter\',{cache:\'no-store\'}).then(function(r){return r.json();}).then(function(d){if(d&&d.kachel1)render(d);}).catch(function(){});}\nfunction reset(){if(!confirm(\'Kalibrierung wirklich zurücksetzen? Alle gelernten Standort-Korrekturen und Lern-Episoden werden gelöscht.\'))return;\nvar m=document.getElementById(\'wpResetMsg\');if(m)m.textContent=\'setze zurück …\';\nfetch(\'/api/wetter/reset\',{method:\'POST\',cache:\'no-store\',headers:{\'Content-Type\':\'application/json\',\'X-Wetter-Reset\':\'1\'},body:\'{}\'}).then(function(r){return r.json();}).then(function(d){if(d&&d.kachel1){render(d);}var m2=document.getElementById(\'wpResetMsg\');if(m2)m2.textContent=(d&&d.reset_ok)?\'zurückgesetzt\':\'nicht möglich\';}).catch(function(){var m3=document.getElementById(\'wpResetMsg\');if(m3)m3.textContent=\'nicht möglich\';});}\ntry{var el=document.getElementById(\'wpInit\');if(el)render(JSON.parse(el.textContent||\'null\'));}catch(e){}\nsetInterval(laden,60000);if(!D)laden();\n})();</script>\n"""\n\n\ndef _json_einbetten(d):\n    try:\n        s = json.dumps(d if d is not None else None, ensure_ascii=False)\n    except Exception:\n        s = "null"\n    return s.replace("</", "<\\\\/").replace("<!--", "<\\\\!--")\n\n\ndef _kopf_ort(daten):\n    try:\n        t = str((daten or {}).get("standort_txt") or STANDORT_TXT)\n        return t.replace("&", "&").replace("<", "<").replace(">", ">")\n    except Exception:\n        return STANDORT_TXT\n\n\ndef render_page(nav="", daten=None):\n    """Komplette Seite /wetter (dunkles Mobile-First-Design wie /umwelt und /adsb, gemeinsame Navigation). Wirft nie."""\n    try:\n        return (\'<!doctype html><html lang="de"><head><meta charset="utf-8">\'\n                \'<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">\'\n                \'<title>Wetter · Käswasser</title>\' + CSS + \'</head><body>\\n<!-- \' + VERSION + \' -->\\n\' + (nav or "") +\n                \'\\n<div class="wp-kopf" data-wp="\' + VERSION + \'">Wetter · <span id="wpOrt">\' + _kopf_ort(daten) + \'</span> <span class="wq" id="wpOrtQ"></span> · <span id="wpStand">Stand –</span></div>\'\n                \'<div class="wp-wrap" id="wpWrap">\'\n                \'<div class="card wp" id="wk1" data-kachel="1"><div class="title">🌐 Online-Wetter</div><div class="small">lädt …</div></div>\'\n                \'<div class="card wp" id="wk3" data-kachel="3"><div class="title">🧠 Zentrale Prognose</div><div class="small">lädt …</div></div>\'\n                \'<div class="card wp" id="wk2" data-kachel="2"><div class="title">📡 Sensor-Ampel</div><div class="small">lädt …</div></div>\'\n                \'<div class="card wp" id="wk4" data-kachel="4"><div class="title">🧪 Lernfortschritt · Kalibrierung</div><div class="small">lädt …</div></div>\'\n                \'</div>\\n<script type="application/json" id="wpInit">\' + _json_einbetten(daten) + \'</script>\' + JS + \'</body></html>\')\n    except Exception as e:\n        return \'<!doctype html><html lang="de"><body><!-- %s -->Wetter-Seite nicht verfügbar (%s)</body></html>\' % (VERSION, type(e).__name__)\n\ndef js_quelltext():\n    """Fuer node --check im Patch-Selbsttest."""\n    return JS.split(">", 1)[1].rsplit("</script>", 1)[0]\n\n\ndef selftest():\n    now = 1765620000.0\n    s433 = {"sensors": [\n        {"model": "Bresser", "id": "1", "channel": 1, "temperature_C": 3.0, "humidity": 80, "t": now - 60},\n        {"model": "Bresser", "id": "2", "channel": 2, "temperature_C": 3.2, "humidity": 78, "t": now - 120},\n        {"model": "Nexus", "id": "3", "channel": 1, "temperature_C": 21.5, "humidity": 45, "t": now - 30},\n        {"model": "Alt", "id": "4", "channel": 3, "temperature_C": 2.9, "humidity": 82, "t": now - 3600},\n    ]}\n    lst, gef = sensoren_433(s433, now, 3.1)\n    assert len(lst) == 4 and len(gef["sensors"]) == 2 and sum(x["einbezogen"] for x in lst) == 2, (lst, gef)\n    assert any("Ausreißer" in x["grund"] for x in lst) and any("älter" in x["grund"] for x in lst), lst\n    lst2, gef2 = sensoren_433({"sensors": [{"model": "Innen", "id": "9", "temperature_C": 21.0, "t": now - 10}]}, now, 4.0)\n    assert len(gef2["sensors"]) == 0 and "Innensensor" in lst2[0]["grund"], lst2\n    lst3, gef3 = sensoren_433({"sensors": [{"model": "Aussen", "id": "8", "temperature_C": 3.5, "t": now - 10}]}, now, 4.0)\n    assert len(gef3["sensors"]) == 1 and lst3[0]["einbezogen"]\n    assert sensoren_433(None, now) == ([], {})\n    m = {"dwd": {"ok": True, "text": "DWD: Frost", "at": "11:20", "cleared": None}, "weather": {"auto": "09:00", "manual": "11:15"}}\n    ant = api_antwort({"ok": True, "kachel1": {"ok": True, "offline": False, "temp": 3.1, "quelle": "Open-Meteo", "zeit": "12:00"},\n                       "kachel2": {"abdeckung": {"text": "Profil-Abdeckung 100 % (ohne Sonde 86 %, +14 %)", "mit_sonde": 7, "sonde_aktiv": True}},\n                       "kachel3": {"kurzprognose": {"t": "Ruhig.", "basis": "QNH stabil", "stand": "12:00"},\n                                   "datalink_werte": {"n": 2, "zeilen": [{"t": "EDDN 1018 hPa", "zeit": "11:55"}]},\n                                   "forst_baro": {"ts": now - 120, "qnh_hpa": 1018.4, "d3_hpa": -0.5}},\n                       "kachel4": {}}, lst, now, mesh=m)\n    assert ant["page"] == VERSION and len(ant["kachel2"]["sensoren_433"]) == 4 and ant["standort_txt"] == STANDORT_TXT\n    assert ant["kachel1"]["dwd_mesh_status"]["at"] == "11:20" and ant["kachel1"]["mesh_weather_status"] == {"auto": "09:00", "manual": "11:15"}\n    assert len(ant["sensor_ampel"]) == 8, ant["sensor_ampel"]\n    keys = [x["key"] for x in ant["sensor_ampel"]]\n    assert keys == ["433_mhz", "eddn_atis", "mode_s_ehs", "acars_vdl2", "forst_qnh", "t_beam", "open_meteo", "mesh1_nodes"], keys\n    ehs_row = next(x for x in ant["sensor_ampel"] if x["key"] == "mode_s_ehs")\n    assert "Profil-Abdeckung 100 %" in ehs_row["wert"], ehs_row\n    forst_row = next(x for x in ant["sensor_ampel"] if x["key"] == "forst_qnh")\n    assert forst_row["ampel"] == "gruen" and "1018,4 hPa" in forst_row["wert"], forst_row\n    mesh1_row = next(x for x in ant["sensor_ampel"] if x["key"] == "mesh1_nodes")\n    assert mesh1_row["ampel"] == "grau" and "Stufe 3" in mesh1_row["status"], mesh1_row\n    html = render_page(\'<div class="nav">x</div>\', ant)\n    assert html.count(\'class="card wp"\') == 4 and VERSION in html and "/api/wetter" in html and "/api/wetter/reset" in html and "localStorage" in html\n    assert html.index(\'id="wk1"\') < html.index(\'id="wk3"\') < html.index(\'id="wk2"\') < html.index(\'id="wk4"\'), "Kachel-Reihenfolge"\n    assert "meshWeatherBtn" in html and "/api/mesh_weather" in html and "X-Mesh-Post" in html and "dwdMeshLine" in html and "sendMeshWeather" in html\n    assert "Datalink-Rohwerte (6 h)" in html and "Lernphase je Quelle" in html and "Lernfortschritt" in html\n    assert "</script>" not in _json_einbetten({"x": "</script>"})\n    # status_433\n    q0 = {"key": "433_mhz", "wert": None, "t": None, "zeit": "–", "qc": "Standby", "qc_text": "keine frischen Daten"}\n    a2 = api_antwort({"kachel2": {"boden": {"quellen": [dict(q0)]}}}, lst2, now, (49.5579, 11.1551, 432.0, "GPS"))\n    q2 = a2["kachel2"]["boden"]["quellen"][0]\n    assert q2["qc"] == "Ausgefiltert" and "1 Sensor ausgefiltert" in q2["qc_text"] and q2["zeit"] != "–", q2\n    assert a2["standort_live"]["quelle"] == "GPS" and "49.557900° N, 11.155100° E · 432,0 m ü. NN" == a2["standort_txt"], a2["standort_live"]\n    alt2 = [{"einbezogen": False, "grund": "älter als 45 Min.", "alter_min": 70}, {"einbezogen": False, "grund": "älter als 45 Min.", "alter_min": 90}]\n    a3 = api_antwort({"kachel2": {"boden": {"quellen": [dict(q0)]}}}, alt2, now)\n    q3 = a3["kachel2"]["boden"]["quellen"][0]\n    assert q3["qc"] == "Veraltet" and q3["qc_text"] == "2 Sensoren veraltet (älter als 45 Min.)" and a3["standort_txt"] == STANDORT_TXT, q3\n    mix = [{"einbezogen": False, "grund": "vermutlich Innensensor", "alter_min": 1}, {"einbezogen": False, "grund": "älter als 45 Min.", "alter_min": 60}]\n    a4 = api_antwort({"kachel2": {"boden": {"quellen": [dict(q0)]}}}, mix, now)\n    assert a4["kachel2"]["boden"]["quellen"][0]["qc_text"] == "1 Sensor ausgefiltert · 1 veraltet"\n    a5 = api_antwort({"kachel2": {"boden": {"quellen": [dict(q0)]}}}, [], now)\n    assert a5["kachel2"]["boden"]["quellen"][0]["qc"] == "Standby"\n    a7 = api_antwort({"kachel2": {"boden": {"quellen": [dict(q0, qc="OK", qc_text="plausibel")]}}}, alt2, now)\n    assert a7["kachel2"]["boden"]["quellen"][0]["qc"] == "Veraltet"\n    a8 = api_antwort({"kachel2": {"boden": {"quellen": [dict(q0, qc="OK", wert={"temp_c": 2.0})]}}}, alt2, now)\n    assert a8["kachel2"]["boden"]["quellen"][0]["qc"] == "OK"\n    assert \'<span id="wpOrt">\' + "49.557900° N, 11.155100° E · 432,0 m ü. NN" in render_page("", a2)\n    return "selftest wetterPage ok (%s: Online-Wetter oben, Zentrale Prognose + Datalink-Rohwerte, 8-Quellen-Sensor-Ampel inkl. EHS-Abdeckung & Forst-QNH & Mesh-1, Lernfortschritt eingeklappt)" % VERSION\n\n\nif __name__ == "__main__":\n    print(selftest())\n'

MOS_HELPER = """
# ===== wetterZentralS1: Abdeckung, Kurzprognose & Datalink-Werte (ohne Rohtext) fuer /api/wetter durchreichen =====
def _wzs1_anreichern(e, k2, k3):
    \"\"\"Extrahiert Profil-Abdeckung (adsb_erweitert) sowie Kurzprognose & Datalink-Zeilen (acars_wetter) fuer /api/wetter. Wirft nie.\"\"\"
    abd, kp, dl = None, None, None
    try:
        ad = e.get("adsb") if isinstance(e, dict) else None
        if isinstance(ad, dict) and isinstance(ad.get("abdeckung"), dict):
            abd = dict(ad["abdeckung"])
            if isinstance(k2, dict):
                k2["abdeckung"] = abd
    except Exception:
        abd = None
    try:
        ac = e.get("acars") if isinstance(e, dict) else None
        if isinstance(ac, dict):
            pr = ac.get("prognose")
            if isinstance(pr, dict) and pr.get("t"):
                kp = {
                    "t": str(pr.get("t"))[:320],
                    "basis": str(pr.get("basis") or "")[:320],
                    "lvl": str(pr.get("lvl") or "")[:12],
                    "ts": _num(pr.get("ts")),
                    "stand": str(pr.get("stand") or "")[:24],
                }
            zs = []
            for z in (ac.get("zeilen") or [])[:30]:
                if isinstance(z, dict) and z.get("t"):
                    zs.append({
                        "t": str(z.get("t"))[:240],
                        "lvl": str(z.get("lvl") or "")[:12],
                        "ts": _num(z.get("ts")),
                        "zeit": str(z.get("zeit") or "")[:16],
                    })
            dl = {
                "kopf": str(ac.get("kopf") or "Datalink-Rohwerte (6 h)")[:120],
                "zeilen": zs,
                "fuss": str(ac.get("fuss") or "")[:160],
                "n": int(ac.get("n") or len(zs)),
                "rot": bool(ac.get("rot")),
                "gelb": bool(ac.get("gelb")),
                "ts": _num(ac.get("ts")),
                "stand": str(ac.get("stand") or "")[:24],
            }
            if isinstance(k3, dict):
                k3["kurzprognose"] = kp
                k3["datalink_werte"] = dl
    except Exception:
        pass
    return abd, kp, dl
# ===== /wetterZentralS1 =====
"""

ACARS_NEU_FN = (
    "_K_NEU_FN = ('var WSIG=\"\";\\n'\n"
    "             '/* wetter-zentral-s1 */\\n'\n"
    "             'function wetter(w){\\n'\n"
    "             '  var el=document.getElementById(\"acWetter\"); if(!el) return;\\n'\n"
    "             '  if(!el._akT){el._akT=1;el.addEventListener(\"toggle\",umschalten,true);}\\n'\n"
    "             '  if(!w||!w.kopf){el.innerHTML=\"\";WSIG=\"\";return;}\\n'\n"
    "             '  var k=w.fk||\"acf__wetter\";\\n'\n"
    "             '  var sig=(w.n||0)+\"|\"+(w.rot?1:0)+\"|\"+(w.gelb?1:0)+\"|\"+(w.fuss||\"\")+\"|\"+JSON.stringify(w.flug||\"\")+\"|\"+(window.PZ&&PZ.tagKey?PZ.tagKey(PZ.now()):\"\");\\n'\n"
    "             '  if(sig===WSIG) return; WSIG=sig;\\n'\n"
    "             '  var auf=istAuf(k,w.rot||!!(w.flug&&w.flug.auf)); REND[k]=auf;\\n'\n"
    "             '  var kc=w.rot?\"#fecaca\":(w.gelb?\"#eab308\":\"#e2e8f0\");\\n'\n"
    "             '  var wl=\"<div style=\\'margin-top:4px;font-size:13px;color:#94a3b8\\'>Wetter, Kurzprognose & Datalink-Werte\"+(w.n?(\" (\"+w.n+\" Werte, 6 h)\"):\"\")+\" \\\\u2192 <a href=\\'/wetter\\' style=\\'color:#7dd3fc;text-decoration:underline;font-weight:600\\'>Wetterseite</a></div>\";\\n'\n"
    "             '  var fl=\"\";\\n'\n"
    "             '  if(w.flug&&w.flug.zeilen){\\n'\n"
    "             '    var F=w.flug,cm={rot:\"#fecaca\",orange:\"#fdba74\",gelb:\"#eab308\"},fz=\"\";\\n'\n"
    "             '    fz=F.zeilen.length?F.zeilen.map(function(x){return \"<div style=\\'margin-top:4px\\'><span>\"+esc(x.punkt||\"\")+\"</span> <span style=\\'color:\"+(cm[x.lvl]||\"#e2e8f0\")+\"\\'>\"+esc(x.t)+\"</span>\"+(x.d?\"<div style=\\'padding-left:22px;font-size:12px;color:#94a3b8\\'>\"+esc(x.d)+\"</div>\":\"\")+\"</div>\";}).join(\"\"):\"<div style=\\'margin-top:4px;color:#94a3b8\\'><span>\"+esc(F.punkt_ruhe||\"\")+\"</span> \"+esc(F.ruhe||\"\")+\"</div>\";\\n'\n"
    "             '    if(F.mehr) fz+=\"<div style=\\'margin-top:3px;font-size:12px;color:#94a3b8\\'>+ \"+F.mehr+\" weitere aktive Warnung\"+(F.mehr===1?\"\":\"en\")+\"</div>\";\\n'\n"
    "             '    fl=\"<div style=\\'margin-top:6px;padding-top:6px;border-top:1px solid #334155\\'><div style=\\'font-size:13px;font-weight:600;color:#94a3b8\\'>Flugwetter & Sperrungen</div>\"+fz+\"</div>\";\\n'\n"
    "             '  }\\n'\n"
    "             '  var f=w.fuss?(\"<div style=\\'margin-top:4px;font-size:12px;color:#94a3b8\\'>\"+esc(w.fuss)+\"</div>\"):\"\";\\n'\n"
    "             '  var titel=\"Flugwetter & Datalink-Hinweise\"+(w.n?(\" \\\\u00b7 \"+w.n+\" Werte\"):\"\");\\n'\n"
    "             '  el.innerHTML=\"<details class=\\'acW\\' data-fk=\\'\"+esc(k)+\"\\'\"+(auf?\" open\":\"\")+\" style=\\'padding:6px 0;border-top:1px solid #334155\\'><summary style=\\'cursor:pointer;font-weight:600;color:\"+kc+\"\\'>\"+titel+\" <span style=\\'font-weight:400;color:#94a3b8;font-size:13px\\'>\\\\u00b7 \"+esc(zt(w.ts,w.stand)||\"\\\\u2013\")+\"</span></summary>\"+wl+fl+f+\"</details>\";\\n'\n"
    "             '}\\n' + _K_ALT_FN)\n"
)

ADSB_UMW_NEW = """# wetter-zentral-s1: doppelte ADS-B-Prognose auf /umwelt durch schlanke Verweis-Karte auf /wetter ersetzt (ohne 30s-JS-Polling)
UMW_CSS = '<style id="adsbUmCss">#adsbUmWetter .aw-txt{font-size:.86rem;line-height:1.42;color:#cbd5e1;margin-top:4px;overflow-wrap:anywhere}</style>'
UMW_JS = ""


def umwelt_karte(cls="card full"):
    \"\"\"Schlanke statische Verweis-Karte auf /wetter (kein doppelter Wetterblock, kein JS-Polling auf /umwelt).\"\"\"
    return ('<div class="%s" id="%s">%s\\n    <div class="title">🌤 Wetter & Prognose</div>\\n'
            '    <div class="aw-txt">Online-Wetter, gemeinsame Prognose (inkl. ADS-B, Datalink & Sonde) und Sensor-Ampel liegen gebündelt auf der '
            '<a href="/wetter" style="color:#7dd3fc;text-decoration:underline;font-weight:600">Wetterseite →</a></div>\\n  </div>\\n' % (_e(cls), UMW_ID, UMW_MARK))


_UMW_CARD_RE = re.compile(r'<div\\b[^>]*\\bclass="(card\\b[^"]*)"[^>]*>(?:\\s|<!--.*?-->)*<div class="title[^"]*"[^>]*>([^<]*)</div>', re.S)
_UMW_DIV_RE = re.compile(r"<div\\b|</div\\s*>", re.I)


def _div_ende(body, start):
    \"\"\"Ende (Index hinter </div>) des bei start beginnenden <div ...> per Zaehlung; -1 wenn unausgeglichen.\"\"\"
    tiefe = 0
    for m in _UMW_DIV_RE.finditer(body, start):
        tiefe += -1 if m.group(0).startswith("</") else 1
        if tiefe == 0:
            return m.end()
    return -1


def umwelt_patch(body):
    \"\"\"/umwelt-HTML: schlanke Verweis-Karte auf /wetter (hinter Wetter Kalchreuth / vor DWD WBI / oben in #umwGrid); idempotent, ohne JS-Polling.\"\"\"
    try:
        if not isinstance(body, str) or UMW_MARK in body or 'id="%s"' % UMW_ID in body or "</body>" not in body:
            return body
        wetter = wbi = None
        for m in _UMW_CARD_RE.finditer(body):
            t = m.group(2)
            if wetter is None and "Wetter Kalchreuth" in t:
                wetter = m
            elif wbi is None and "DWD WBI" in t:
                wbi = m
        if wetter is not None:
            ende = _div_ende(body, wetter.start())
            if ende < 0 or (wbi is not None and not (wetter.start() < ende <= wbi.start())):
                return body
            pos, cls = ende, wetter.group(1)
        elif wbi is not None:
            pos, cls = wbi.start(), wbi.group(1)
        else:
            gm = re.search(r'<div\\b[^>]*\\bid="umwGrid"[^>]*>', body)
            if not gm:
                return body
            pos, cls = gm.end(), "card full"
        cls = " ".join(c for c in cls.split() if c in ("card", "full", "umw-wide")) or "card full"
        body = body[:pos] + "\\n  " + umwelt_karte(cls) + body[pos:]
        h = body.find("</head>")
        body = (body[:h] + UMW_CSS + body[h:]) if h >= 0 else UMW_CSS + body
        return body
    except Exception:
        return body


def zi_regel(zi):
    \"\"\"Schlanke Verweis-Karte braucht keine Zusatzinfo-Klappregel (kein totes Selektor-Ziel).\"\"\"
    try:
        if zi is None or not hasattr(zi, "RULES"):
            return False
        liste = zi.RULES.get("/umwelt")
        if not isinstance(liste, list):
            return False
        liste[:] = [x for x in liste if not (isinstance(x, dict) and x.get("k") == UMW_KEY)]
        return True
    except Exception:
        return False
"""

ADSB_UMW_SELFTEST_NEW = """def _umw_selftest():
    seite = ('<html><head><style></style></head><body><div class="grid" id="umwGrid">\\n  <div data-zi="umwelt.dwd" class="card full">\\n    <div class="title">⚠️ DWD Warnungen</div><div class="big">Stufe 0</div>\\n  </div>\\n'
             '  <div class="card full">\\n    <div class="title">🌤 Wetter Kalchreuth (90562)</div>\\n    <div class="big">☁️ 2.5 °C</div>\\n'
             '    <div style="display:grid"><div>Sa</div></div>\\n    <div class="umw-sub"><button>x</button><div class="umw-ml"><span>A</span></div></div>\\n  </div>\\n'
             '  <div class="card umw-wide full">\\n    <div class="title">🔥 DWD WBI · Waldbrand</div>\\n  </div>\\n</div></body></html>')
    p = umwelt_patch(seite)
    assert p.count('id="%s"' % UMW_ID) == 1 and p.count(UMW_MARK) == 1 and 'id="adsbUmJs"' not in p and p.count('id="adsbUmCss"') == 1, "einmal ohne JS"
    assert 'href="/wetter"' in p and "Prognose (3–12 h)" not in p, "Verweis auf /wetter statt doppelter Prognose"
    assert p.index("Wetter Kalchreuth") < p.index(UMW_MARK) < p.index("DWD WBI") and p.index('id="adsbUmCss"') < p.index("</head>"), "Position"
    ke = _div_ende(p, p.index('<div class="card full" id="%s"' % UMW_ID))
    assert ke > 0 and p[ke:p.index('<div class="card umw-wide')].strip() == "", "Kachel geschlossen"
    assert umwelt_patch(p) == p, "idempotent"
    ohne_w = '<html><head></head><body><div class="grid" id="umwGrid"><div class="card full"><div class="title">☢️ Strahlung (ODL)</div></div></div></body></html>'
    q = umwelt_patch(ohne_w)
    assert q.count(UMW_MARK) == 1 and 'href="/wetter"' in q and umwelt_patch(q) == q, "wetterfreies /umwelt"
    leer = "<html><body><div class='x'></div></body></html>"
    assert umwelt_patch(leer) == leer and umwelt_patch("kein html") == "kein html"
    kaputt = seite.replace("</div>\\n  </div>\\n  <div class=\\"card umw-wide", "</div>\\n  <div class=\\"card umw-wide", 1)
    assert umwelt_patch(kaputt) == kaputt, "unausgeglichen -> unveraendert"
    assert UMW_JS == ""

    class _Z(object):
        RULES = {"/umwelt": [{"k": "umwelt.wetter"}, {"k": UMW_KEY}, {"k": "umwelt.wbi"}]}
    assert zi_regel(_Z) and [r["k"] for r in _Z.RULES["/umwelt"]] == ["umwelt.wetter", "umwelt.wbi"], "keine tote Regel"
    assert not zi_regel(None) and umwelt_anbinden(None).startswith("/umwelt nein")
"""


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _write_text(path: str, data: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data)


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


def patch_mos(txt: str) -> tuple[str, int]:
    if "# ===== wetterZentralS1:" in txt:
        return txt, 0
    anchor_def = "def berechnen(eingaben=None, now=None):"
    if txt.count(anchor_def) != 1:
        raise RuntimeError("wetter_mos.py: Anker 'def berechnen' nicht eindeutig")
    old_ret = (
        '        k3 = prognose(k1, k2, now, e.get("druck"))\n'
        '        k4 = kalibrierung(now)\n'
        '        k2 = {k: v for k, v in k2.items() if k != "_roh"}\n'
        '        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},\n'
        '                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4, "fehler": _S["fehler"]}'
    )
    if txt.count(old_ret) != 1:
        raise RuntimeError("wetter_mos.py: Return-Block in berechnen() nicht gefunden")
    new_ret = (
        '        k3 = prognose(k1, k2, now, e.get("druck"))\n'
        '        k4 = kalibrierung(now)\n'
        '        k2 = {k: v for k, v in k2.items() if k != "_roh"}\n'
        '        _abd, _kp, _dl = _wzs1_anreichern(e, k2, k3)\n'
        '        return {"ok": True, "v": VERSION, "t": now, "stand": zeit_txt(now), "standort": {"lat": HOME_LAT, "lon": HOME_LON, "alt_m": HOME_ALT_M, "tz": TZ_NAME},\n'
        '                "kachel1": k1, "kachel2": k2, "kachel3": k3, "kachel4": k4,\n'
        '                "abdeckung": _abd, "kurzprognose": _kp, "datalink_werte": _dl, "fehler": _S["fehler"]}'
    )
    out = txt.replace(anchor_def, MOS_HELPER + "\n\n" + anchor_def, 1)
    out = out.replace(old_ret, new_ret, 1)
    ast.parse(out)
    return out, 1


def patch_wetter_page(txt: str) -> tuple[str, int]:
    if txt == WETTER_PAGE_NEW:
        return txt, 0
    ast.parse(WETTER_PAGE_NEW)
    return WETTER_PAGE_NEW, 1


def patch_acars(txt: str) -> tuple[str, int]:
    if "/* wetter-zentral-s1 */" in txt:
        return txt, 0
    s = txt.find("_K_NEU_FN = (")
    e = txt.find("\n\ndef karte_patch(karte):", s)
    if s < 0 or e < 0:
        raise RuntimeError("acars_wetter.py: _K_NEU_FN-Block nicht gefunden")
    out = txt[:s] + ACARS_NEU_FN.rstrip("\n") + txt[e:]
    old_st = '        assert "Kurzprognose (3\\\\u201312 h)" in kk and kk.index("Kurzprognose") < kk.index("+p+z+fl+f+"), "Prognose muss oben stehen"'
    old_st2 = '        assert kk.count("acf__wetter") >= 2 and "istAuf(k,w.rot||" in kk and "w.prognose" in kk and "w.flug" in kk and "Flugwetter & Sperrungen" in kk'
    if old_st not in out or old_st2 not in out:
        raise RuntimeError("acars_wetter.py: selftest-Anker nicht gefunden")
    out = out.replace(
        old_st,
        '        assert "href=\\x27/wetter\\x27" in kk and "Kurzprognose (3\\\\u201312 h)" not in kk, "Verweis auf /wetter statt doppelter Prognose"',
        1,
    )
    out = out.replace(
        old_st2,
        '        assert kk.count("acf__wetter") >= 2 and "istAuf(k,w.rot||" in kk and "w.flug" in kk and "Flugwetter & Sperrungen" in kk',
        1,
    )
    ast.parse(out)
    return out, 1


def patch_adsb(txt: str) -> tuple[str, int]:
    if "# wetter-zentral-s1:" in txt:
        return txt, 0
    s1 = txt.find("UMW_CSS = (")
    e1 = txt.find("\n\ndef umwelt_anbinden(app, zi=None):", s1)
    if s1 < 0 or e1 < 0:
        raise RuntimeError("adsb_erweitert.py: UMW_CSS/umwelt_patch-Block nicht gefunden")
    out = txt[:s1] + ADSB_UMW_NEW.rstrip("\n") + txt[e1:]
    s2 = out.find("def _umw_selftest():")
    e2 = out.find("\n\n# ---", s2)
    if e2 < 0:
        e2 = out.find("\n\ndef ", s2 + 20)
    if s2 < 0 or e2 < 0:
        raise RuntimeError("adsb_erweitert.py: _umw_selftest-Block nicht gefunden")
    out = out[:s2] + ADSB_UMW_SELFTEST_NEW.rstrip("\n") + out[e2:]
    ast.parse(out)
    return out, 1


def patch_dashboard(txt: str) -> tuple[str, int]:
    if "# wetter-zentral-s1" in txt:
        return txt, 0
    old_block = (
        '        k1["dwd_mesh_status"] = dwd_m\n'
        '        k1["mesh_weather_status"] = wx_m\n'
        '        d2["kachel1"] = k1\n'
        '        return d2'
    )
    if txt.count(old_block) != 1:
        raise RuntimeError("dashboard.py: _wpg_mit_mesh-Anker nicht eindeutig")
    new_block = (
        '        k1["dwd_mesh_status"] = dwd_m\n'
        '        k1["mesh_weather_status"] = wx_m\n'
        '        d2["kachel1"] = k1\n'
        '        # wetter-zentral-s1: Sensor-Ampel inkl. Forst-QNH (nach _fwf_wetter_einbau) aktuell halten\n'
        '        if hasattr(_wp2, "sensor_ampel"):\n'
        '            d2["sensor_ampel"] = _wp2.sensor_ampel(d2, d2.get("t"))\n'
        '        return d2'
    )
    out = txt.replace(old_block, new_block, 1)
    ast.parse(out)
    return out, 1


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


def _http_get(url: str, timeout: int = 30) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/" + MARKER})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, hdrs, resp.read()


def _wait_boot(base_url: str, max_s: int = 120) -> float:
    t0 = time.monotonic()
    last_err = ""
    while time.monotonic() - t0 < max_s:
        try:
            st, _, _ = _http_get(base_url + "/", timeout=25)
            if st == 200:
                return round(time.monotonic() - t0, 1)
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


def apply_live(app_dir: str, backup_root: str) -> int:
    files = ("wetter_mos.py", "wetter_page.py", "acars_wetter.py", "adsb_erweitert.py", "dashboard.py", "fullcheck.sh")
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
        patched["acars_wetter.py"], changes["acars"] = patch_acars(raw["acars_wetter.py"])
        patched["adsb_erweitert.py"], changes["adsb"] = patch_adsb(raw["adsb_erweitert.py"])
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

        base_url = "http://127.0.0.1:8080"
        boot_s = _wait_boot(base_url, max_s=120)

        st_root, hdr_root, _ = _http_get(base_url + "/", timeout=30)
        if st_root != 200:
            raise RuntimeError("/ HTTP %d" % st_root)
        h_ok = _check_headers(hdr_root)

        st_w, hdr_w, body_w = _http_get(base_url + "/wetter", timeout=30)
        _check_headers(hdr_w)
        html_w = body_w.decode("utf-8", errors="replace")
        if st_w != 200 or not (html_w.index('id="wk1"') < html_w.index('id="wk3"') < html_w.index('id="wk2"') < html_w.index('id="wk4"')):
            raise RuntimeError("/wetter Strukturpruefung fehlgeschlagen (HTTP %d)" % st_w)

        st_a, _, body_a = _http_get(base_url + "/adsb", timeout=30)
        html_a = body_a.decode("utf-8", errors="replace")
        if st_a != 200 or "href='/wetter'" not in html_a:
            raise RuntimeError("/adsb Pruefung fehlgeschlagen (HTTP %d)" % st_a)

        st_u, _, body_u = _http_get(base_url + "/umwelt", timeout=30)
        html_u = body_u.decode("utf-8", errors="replace")
        if st_u != 200 or "ADS-B Wetter · Prognose (3–12 h)" in html_u or 'id="adsbUmJs"' in html_u or 'href="/wetter"' not in html_u:
            raise RuntimeError("/umwelt Pruefung fehlgeschlagen (HTTP %d)" % st_u)

        st_api, _, body_api = _http_get(base_url + "/api/wetter", timeout=30)
        if st_api != 200:
            raise RuntimeError("/api/wetter HTTP %d" % st_api)
        api_j = json.loads(body_api.decode("utf-8"))
        for k in ("sensor_ampel", "kurzprognose", "datalink_werte", "abdeckung"):
            if k not in api_j:
                raise RuntimeError("/api/wetter Feld fehlt: " + k)
        if len(api_j.get("sensor_ampel") or []) != 8:
            raise RuntimeError("/api/wetter sensor_ampel Laenge != 8 (%d)" % len(api_j.get("sensor_ampel") or []))

        rc_alfa, out_alfa, _ = _run(["systemctl", "is-active", ALFA_SERVICE], timeout=15)
        alfa_st = out_alfa.strip() or ("active" if rc_alfa == 0 else "inactive")
        if alfa_st != "active":
            raise RuntimeError("%s nicht active: %s" % (ALFA_SERVICE, alfa_st))

        _, j_out, _ = _run(["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"], timeout=20)
        tb_n = j_out.count("Traceback (most recent call last):")
        if tb_n > 0:
            raise RuntimeError("Journal enthaelt %d Traceback(s) seit Neustart" % tb_n)

        chg_s = "/".join("%s:%d" % (k, v) for k, v in changes.items())
        print(
            "OK %s: boot_s=%s, headers=%d/5, wetter=%d, adsb=%d, umwelt=%d, "
            "api_wetter=%d(ampel=%d), alfa=%s, tracebacks=%d, dash_pin=%s/%d, changes=%s, backup=%s"
            % (MARKER, boot_s, h_ok, st_w, st_a, st_u, st_api, len(api_j["sensor_ampel"]),
               alfa_st, tb_n, dash_sha16, len(dash_bytes_b), chg_s, bak_dir)
        )
        return 0
    except Exception as exc:
        print("FEHLER %s: %s -> automatischer Rollback aus %s" % (MARKER, exc, bak_dir), file=sys.stderr)
        try:
            rollback(bak_dir, targets)
            _run(["systemctl", "restart", DASH_SERVICE], timeout=60)
        except Exception as rexc:
            print("Rollback-Warnung: %s" % rexc, file=sys.stderr)
        return 1


def selftest() -> int:
    src_dir = "/workspace/wetter-zentral-s1/live"
    files = ("wetter_mos.py", "wetter_page.py", "acars_wetter.py", "adsb_erweitert.py", "dashboard.py", "fullcheck.sh")
    if not all(os.path.isfile(os.path.join(src_dir, f)) for f in files):
        print("SELFTEST FEHLER: Live-Referenzdateien in %s fehlen" % src_dir, file=sys.stderr)
        return 1

    tmp = tempfile.mkdtemp(prefix=MARKER + "-st-")
    n_ok = 0
    try:
        app = os.path.join(tmp, "app")
        bak = os.path.join(tmp, "bak")
        os.makedirs(app)
        os.makedirs(bak)
        orig_sha = {}
        for extra in ("database.py", "adsb_sonder_offline.json"):
            ep = os.path.join(src_dir, extra)
            if os.path.isfile(ep):
                shutil.copy2(ep, os.path.join(app, extra))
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

        # 2. Alle 6 Dateien patchen
        raw = {f: _read_text(os.path.join(app, f)) for f in files}
        p_mos, c1 = patch_mos(raw["wetter_mos.py"])
        p_wp, c2 = patch_wetter_page(raw["wetter_page.py"])
        p_ac, c3 = patch_acars(raw["acars_wetter.py"])
        p_ad, c4 = patch_adsb(raw["adsb_erweitert.py"])
        p_da, c5 = patch_dashboard(raw["dashboard.py"])
        da_b = p_da.encode("utf-8")
        da_sha16 = _sha256_bytes(da_b)[:16]
        p_fc, c6 = patch_fullcheck(raw["fullcheck.sh"], da_sha16, len(da_b))
        assert (c1, c2, c3, c4, c5, c6) == (1, 1, 1, 1, 1, 1), (c1, c2, c3, c4, c5, c6)
        patched = {"wetter_mos.py": p_mos, "wetter_page.py": p_wp, "acars_wetter.py": p_ac,
                   "adsb_erweitert.py": p_ad, "dashboard.py": p_da, "fullcheck.sh": p_fc}
        for f, txt in patched.items():
            _write_text(os.path.join(app, f), txt)
        n_ok += 1
        print("02 Patch auf allen 6 Dateien ok (dash_pin=%s/%d)" % (da_sha16, len(da_b)))

        # 3. Idempotenz (2x anwenden = 0 Aenderungen)
        assert patch_mos(p_mos)[1] == 0
        assert patch_wetter_page(p_wp)[1] == 0
        assert patch_acars(p_ac)[1] == 0
        assert patch_adsb(p_ad)[1] == 0
        assert patch_dashboard(p_da)[1] == 0
        assert patch_fullcheck(p_fc, da_sha16, len(da_b))[1] == 0
        n_ok += 1
        print("03 Idempotenz (alle 6 Dateien) ok")

        # 4. Syntax-Checks (Python ast + bash -n fullcheck.sh)
        for f in files[:5]:
            ast.parse(patched[f])
        rc_b, _, err_b = _run(["bash", "-n", os.path.join(app, "fullcheck.sh")], timeout=15)
        assert rc_b == 0, err_b
        want_b = 'DASH_BYTES="' + '$' + '{FC_DASH_BYTES:-%d}"' % len(da_b)
        assert ('DASH_SHA16="%s"' % da_sha16) in p_fc and want_b in p_fc
        n_ok += 1
        print("04 Syntax & fullcheck.sh-Pins ok")

        # 5-8. Bestehende Modul-Selbsttests (wetter_page, wetter_mos, acars_wetter, adsb_erweitert)
        for idx, modname in ((5, "wetter_page.py"), (6, "wetter_mos.py"), (7, "acars_wetter.py"), (8, "adsb_erweitert.py")):
            cmd = [sys.executable, os.path.join(app, modname)]
            if modname == "wetter_mos.py":
                cmd.append("selftest")
            rc_m, out_m, err_m = _run(cmd, timeout=120)
            assert rc_m == 0 and "ok" in out_m.lower(), "%s: rc=%d out=%s err=%s" % (modname, rc_m, out_m[-300:], err_m[-300:])
            n_ok += 1
            print("%02d Modul-Selftest %s ok: %s" % (idx, modname, out_m.strip().splitlines()[-1][:100]))

        # 9. Import & Integration wetter_mos + wetter_page + forst_baro + hoehenprofil-abdeckung
        sys.path.insert(0, app)
        import importlib
        for mn in ("wetter_mos", "wetter_page", "acars_wetter", "adsb_erweitert"):
            if mn in sys.modules:
                del sys.modules[mn]
        wm = importlib.import_module("wetter_mos")
        wp = importlib.import_module("wetter_page")
        aw = importlib.import_module("acars_wetter")
        ax = importlib.import_module("adsb_erweitert")

        now = 1798000000.0
        db_p = os.path.join(tmp, "test.db")
        wm.init_db(db_p)
        wm.laden(db_p, now)
        eing = {
            "wetter": {"temp": 4.2, "icon": "⛅", "sunshine": 2.1, "days": [{"weekday": "Mi", "date": "23.12.", "max": 5, "min": -1, "sun": 2.0, "icon": "⛅"}]},
            "dwd": {"items": [], "max_level": 0},
            "wbi": {"wbi": 1, "date_fmt": "23.12.", "station_name": "Nürnberg"},
            "s433": {"sensors": [{"model": "Bresser", "id": "11", "channel": 1, "temperature_C": 3.8, "humidity": 79, "t": now - 90}]},
            "adsb": {"ok": True, "t": now - 30, "abdeckung": {"punkte": 7, "ohne_sonde": 6, "mit_sonde": 7, "abdeckung_ohne_sonde_pct": 86,
                                                             "abdeckung_mit_sonde_pct": 100, "delta_pct": 14, "sonde_aktiv": True,
                                                             "text": "Profil-Abdeckung 100 % (ohne Sonde 86 %, +14 %)"}},
            "acars": {"kopf": "Wetter & Lage aus Datalink (6 h) · 4 Werte", "n": 4, "rot": False, "gelb": False, "ts": now - 120, "stand": "12:15",
                      "prognose": {"t": "Ruhiges Hochdruckwetter, trocken.", "basis": "QNH 1020 hPa stabil", "lvl": "", "ts": now - 120, "stand": "12:15"},
                      "zeilen": [{"t": "EDDN ATIS QNH 1020 hPa", "lvl": "", "ts": now - 120, "zeit": "12:15"}], "fuss": "nur 131,725/136,975 MHz"},
        }
        sens, gef = wp.sensoren_433(eing["s433"], now, 4.2)
        eing["s433"] = gef
        erg = wm.berechnen(eing, now)
        assert erg["ok"] and erg["abdeckung"]["abdeckung_mit_sonde_pct"] == 100
        assert erg["kurzprognose"]["t"].startswith("Ruhiges Hochdruckwetter")
        assert erg["datalink_werte"]["n"] == 4 and len(erg["datalink_werte"]["zeilen"]) == 1
        erg["kachel3"]["forst_baro"] = {"ts": now - 180, "qnh_hpa": 1019.6, "d3_hpa": -0.4}
        erg["kachel4"]["regime"].insert(0, {"quelle": "forst_qnh", "quelle_name": "Forst (QNH)", "regime": "tag_normal",
                                            "regime_name": "Tag/Normal", "episoden": 52, "ziel": 50, "prozent": 100,
                                            "aktiv": True, "einheit": "hPa", "offset_hpa": 0.4, "offset_text": "+0,4 hPa", "offset_c": 0.4})
        api = wp.api_antwort(erg, sens, now, (49.5578, 11.1550, 431.7, "GPS"), {"dwd": None, "weather": {"auto": "09:00", "manual": "12:00"}})
        assert len(api["sensor_ampel"]) == 8
        n_ok += 1
        print("09 Integration wetter_mos + wetter_page + abdeckung + kurzprognose + forst_qnh ok")

        # 10. JS Syntax-Check (node --check) fuer wetter_page.py & acars_wetter.py
        js_wp = os.path.join(tmp, "wp.js")
        _write_text(js_wp, wp.js_quelltext())
        rc_n1, _, err_n1 = _run(["node", "--check", js_wp], timeout=15)
        assert rc_n1 == 0, err_n1
        ac_card = aw.karte_patch(aw._K_ALT_BOX + aw._K_ALT_DA + aw._K_ALT_ZEIGEN + aw._K_ALT_FN + "}\n")
        assert "href='/wetter'" in ac_card and "Kurzprognose (3\\u201312 h)" not in ac_card and "Flugwetter & Sperrungen" in ac_card
        n_ok += 1
        print("10 node --check wetter_page JS & /adsb Datalink-Karte ok")

        # 11. Node DOM-Render-Test: echte Ausfuehrung von wetter_page.js_quelltext() auf /api/wetter-JSON!
        dom_test = os.path.join(tmp, "dom_test.mjs")
        _write_text(os.path.join(tmp, "api.json"), json.dumps(api, ensure_ascii=False))
        _write_text(dom_test, r"""
import fs from "node:fs";
const api = JSON.parse(fs.readFileSync(process.argv[2], "utf-8"));
const js = fs.readFileSync(process.argv[3], "utf-8");
const els = {};
for (const id of ["wk1","wk2","wk3","wk4","wpStand","wpOrt","wpOrtQ","wpInit"]) {
  els[id] = { id, innerHTML: "", textContent: id === "wpInit" ? JSON.stringify(api) : "", addEventListener() {} };
}
const store = {};
globalThis.localStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };
globalThis.window = globalThis;
globalThis.document = {
  getElementById: id => els[id] || null,
  querySelectorAll: () => [],
};
globalThis.fetch = () => Promise.resolve({ json: () => Promise.resolve(api) });
globalThis.setInterval = () => 1;
globalThis.setTimeout = () => 1;
globalThis.confirm = () => false;
new Function(js)();
if (!els.wk1.innerHTML.includes("Online-Wetter") || !els.wk1.innerHTML.includes("meshWeatherBtn")) throw new Error("wk1 fehlt");
if (!els.wk3.innerHTML.includes("Zentrale Prognose") || !els.wk3.innerHTML.includes("Ruhiges Hochdruckwetter") || !els.wk3.innerHTML.includes("Datalink-Rohwerte (6 h)")) throw new Error("wk3 fehlt");
if (!els.wk2.innerHTML.includes("Sensor-Ampel") || !els.wk2.innerHTML.includes("Forst-QNH (406 m)") || !els.wk2.innerHTML.includes("Mesh 1 (Node-Sensoren)") || !els.wk2.innerHTML.includes("Profil-Abdeckung 100 %")) throw new Error("wk2 Ampel fehlt");
if ((els.wk2.innerHTML.match(/class="sa-row"/g) || []).length !== 8) throw new Error("sa-row != 8");
if (!els.wk4.innerHTML.includes("Lernfortschritt") || !els.wk4.innerHTML.includes("Kalibrierung") || !els.wk4.innerHTML.includes("+0,4 hPa")) throw new Error("wk4 fehlt oder Forst hPa falsch");
for (const id of ["wk1","wk2","wk3","wk4"]) {
  if (/<details\b[^>]*\bopen\b/.test(els[id].innerHTML)) throw new Error("details open im Startzustand in " + id);
}
console.log("DOM_RENDER_OK");
""")
        rc_d, out_d, err_d = _run(["node", dom_test, os.path.join(tmp, "api.json"), js_wp], timeout=20)
        assert rc_d == 0 and "DOM_RENDER_OK" in out_d, (out_d, err_d)
        n_ok += 1
        print("11 Node DOM-Render-Test (4 Kacheln, 8 Ampel-Zeilen, alle <details> zu, Forst hPa) ok")

        # 12. /umwelt + umweltWetterfrei Zusammenspiel pruefen
        umw_html = (
            '<html><head><style></style></head><body><div class="grid" id="umwGrid">\n'
            '  <div class="card full"><div class="title">⚠️ DWD Warnungen</div><div>ok</div></div>\n'
            '  <div class="card full"><div class="title">🌤 Wetter Kalchreuth (90562)</div><div>ok</div></div>\n'
            '  <div class="card umw-wide full"><div class="title">🔥 DWD WBI · Waldbrand</div><div>ok</div></div>\n'
            '  <div class="card full"><div class="title">☢️ Strahlung (ODL) · Umgebung</div></div>\n'
            '  <div class="card full"><div class="title">☀ Sonnenaktivität</div></div>\n'
            '</div></body></html>'
        )
        u1 = ax.umwelt_patch(umw_html)
        assert 'href="/wetter"' in u1 and "Prognose (3–12 h)" not in u1 and 'id="adsbUmJs"' not in u1
        assert '<div class="title">🌤 Wetter & Prognose</div>' in u1
        n_ok += 1
        print("12 /umwelt Verweis-Karte (ohne doppelte Prognose & ohne JS-Polling) ok")

        # 13. Rollback pruefen
        rollback(bak, {f: os.path.join(app, f) for f in files})
        assert {f: _sha256_file(os.path.join(app, f)) for f in files} == orig_sha
        n_ok += 1
        print("13 Rollback (alle 6 Dateien bitgenau wiederhergestellt) ok")

        print("SELFTEST OK (%s): %d/13 Pruefungen bestanden; dash_pin=%s/%d" % (MARKER, n_ok, da_sha16, len(da_b)))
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
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT, help="Backup-Basisverzeichnis")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    return apply_live(args.app, args.backup_root)


if __name__ == "__main__":
    sys.exit(main())
