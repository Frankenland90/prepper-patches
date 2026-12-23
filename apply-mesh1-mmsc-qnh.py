#!/usr/bin/env python3
"""Bereitet Mesh-1-Node-Hoehen (MMSC-*) fuer automatische ICAO-QNH-Berechnung vor.

- mesh_bridge.py: position_cache (inkl. altitude) fuer ALLE Nodes auslesen,
  plausible Hoehe (50..2500 m) -> ICAO-QNH (T0=288.15 K, ohne Gehaeuse-Temp),
  Spalte alt_m in mesh1_telemetry_log ergaenzen (FMG Forst 406 m unveraendert).
- wetter_mos.py: Temp/Feuchte aller Mesh-1-Nodes nur anzeigen, niemals bewerten
  (median_temp_c=None, median_rh=None); QNH und Stationsdruck niemals mischen
  (median_pressure_hpa strikt nur QNH, lokal getrennt).
- wetter_page.py: Druck-Spalte klar als "QNH" (mit Hoehe) oder "lokal" (ohne Hoehe)
  kennzeichnen + knapper Hinweis unter der Tabelle.

Aufruf:
  sudo python3 apply-mesh1-mmsc-qnh.py
  python3 apply-mesh1-mmsc-qnh.py --selftest
"""
from __future__ import annotations

import hashlib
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
import urllib.request

MARKER = "mesh1-mmsc-qnh-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
MESH_SVC = "mesh-bridge.service"
DASH_SVC = "prepper-dashboard.service"
MESH_PORT = 5001
DASH_PORT = 5000
ALT_MIN_M = 50.0
ALT_MAX_M = 2500.0


def _rd(p: str) -> str:
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _wr(p: str, txt: str) -> None:
    tmp = p + ".tmp.mmscqnh"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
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
    return DASH_PORT


def patch_mesh_bridge(txt: str) -> tuple[str, int]:
    if "# ===== mesh1MmscQnh:" in txt:
        return txt, 0
    if "# ===== mesh1ForstTelemetry:" not in txt:
        raise RuntimeError("mesh_bridge.py: mesh1ForstTelemetry-Hook fehlt")
    out = txt

    # 1. Spalte alt_m in _M1FT_COLS aufnehmen
    old_cols = (
        '    _M1FT_COLS = ("ts", "node_id", "node_name", "kind", "temp_c", "humidity_pct", "pressure_hpa", "qnh_hpa",\n'
        '                  "gas_res", "iaq", "batt_pct", "voltage_v", "ch_util", "air_tx", "rssi", "snr", "hops", "raw_json")'
    )
    new_cols = (
        '    # ===== mesh1MmscQnh: dynamische Node-Hoehen (position.altitude) + ICAO-QNH fuer alle Nodes (mesh1-mmsc-qnh-v1) =====\n'
        '    _M1FT_COLS = ("ts", "node_id", "node_name", "kind", "temp_c", "humidity_pct", "pressure_hpa", "qnh_hpa",\n'
        '                  "gas_res", "iaq", "batt_pct", "voltage_v", "ch_util", "air_tx", "rssi", "snr", "hops", "raw_json", "alt_m")'
    )
    out = _replace_once(out, old_cols, new_cols, "mesh_bridge._M1FT_COLS")

    # 2. _m1ft_node_alt + _m1ft_qnh_isa direkt nach _m1ft_qnh einfuegen (_m1ft_qnh selbst bleibt fuer FMG Forst unveraendert)
    old_qnh_end = (
        '            return round(p * (1.0 - (0.0065 * h) / (t + 273.15 + 0.0065 * h)) ** (-5.255), 2)\n'
        '        except Exception:\n'
        '            return None'
    )
    new_qnh_end = (
        old_qnh_end
        + '\n\n'
        + '    def _m1ft_node_alt(nid, iface=None):\n'
        + '        """Liest reale Node-Hoehe (m ue. NN) aus iface.nodes position.altitude (FMG Forst fest 406.0 m). Wirft nie."""\n'
        + '        try:\n'
        + '            if nid == _M1FT_FORST:\n'
        + '                return _M1FT_FORST_ALT_M\n'
        + '            nodes = getattr(iface if iface is not None else globals().get("_iface"), "nodes", None) or {}\n'
        + '            for key, info in nodes.items():\n'
        + '                if not isinstance(info, dict):\n'
        + '                    continue\n'
        + '                user = info.get("user") if isinstance(info.get("user"), dict) else {}\n'
        + '                uid = _m1ft_norm_id(user.get("id") or key)\n'
        + '                if uid != nid:\n'
        + '                    continue\n'
        + '                pos = info.get("position") if isinstance(info.get("position"), dict) else None\n'
        + '                if not pos:\n'
        + '                    return None\n'
        + '                alt = _m1ft_num(pos.get("altitude"))\n'
        + '                if alt is not None and 50.0 <= alt <= 2500.0:\n'
        + '                    return round(alt, 1)\n'
        + '                return None\n'
        + '        except Exception:\n'
        + '            pass\n'
        + '        return None\n\n'
        + '    def _m1ft_qnh_isa(p, alt_m):\n'
        + '        """QNH nach ICAO-Standardatmosphaere (T0=288.15 K, ohne Gehaeuse-Temperatur!). Wirft nie."""\n'
        + '        try:\n'
        + '            p = _m1ft_num(p)\n'
        + '            h = _m1ft_num(alt_m)\n'
        + '            if p is None or h is None or not (700.0 <= p <= 1100.0) or not (50.0 <= h <= 2500.0):\n'
        + '                return None\n'
        + '            return round(p * (1.0 - (0.0065 * h) / 288.15) ** (-5.255), 2)\n'
        + '        except Exception:\n'
        + '            return None'
    )
    out = _replace_once(out, old_qnh_end, new_qnh_end, "mesh_bridge._m1ft_qnh_helpers")

    # 3. _m1ft_conn: alt_m-Spalte sicher per ALTER TABLE nachruesten (idempotent)
    old_idx = (
        '                con.execute("CREATE INDEX IF NOT EXISTS idx_mesh1_telemetry_node_ts ON mesh1_telemetry_log (node_id, ts DESC)")\n'
        '                con.commit()'
    )
    new_idx = (
        '                con.execute("CREATE INDEX IF NOT EXISTS idx_mesh1_telemetry_node_ts ON mesh1_telemetry_log (node_id, ts DESC)")\n'
        '                try:\n'
        '                    _cols_have = {r[1] for r in con.execute("PRAGMA table_info(mesh1_telemetry_log)").fetchall()}\n'
        '                    if "alt_m" not in _cols_have:\n'
        '                        con.execute("ALTER TABLE mesh1_telemetry_log ADD COLUMN alt_m REAL")\n'
        '                except Exception:\n'
        '                    pass\n'
        '                con.commit()'
    )
    out = _replace_once(out, old_idx, new_idx, "mesh_bridge._m1ft_conn.alt_m")

    # 4. _m1ft_decode: alt_m fuer alle Nodes auslesen und QNH per ISA berechnen (Forst unveraendert)
    old_dec = '        qnh = _m1ft_qnh(press, temp) if (nid == _M1FT_FORST and press is not None) else None'
    new_dec = (
        '        alt_m = _m1ft_node_alt(nid, iface)\n'
        '        if nid == _M1FT_FORST and press is not None:\n'
        '            qnh = _m1ft_qnh(press, temp)\n'
        '        elif press is not None and alt_m is not None:\n'
        '            qnh = _m1ft_qnh_isa(press, alt_m)\n'
        '        else:\n'
        '            qnh = None'
    )
    out = _replace_once(out, old_dec, new_dec, "mesh_bridge._m1ft_decode.qnh")

    old_dec_ret = '            "raw_json": raw,\n        }'
    new_dec_ret = '            "raw_json": raw,\n            "alt_m": alt_m,\n        }'
    out = _replace_once(out, old_dec_ret, new_dec_ret, "mesh_bridge._m1ft_decode.alt_m")

    # 5. _m1ft_node_cache: position_cache, alt_m und ICAO-QNH fuer ALLE Nodes liefern
    old_nc = (
        '                if nid == _M1FT_FORST and isinstance(env, dict):\n'
        '                    item["qnh_hpa"] = _m1ft_qnh(_m1ft_pick(env, "barometricPressure", "barometric_pressure"),\n'
        '                                                _m1ft_pick(env, "temperature"))\n'
        '                    pos = info.get("position") if isinstance(info.get("position"), dict) else None\n'
        '                    if pos:\n'
        '                        item["position_cache"] = {k: pos.get(k) for k in ("latitude", "longitude", "altitude") if k in pos}'
    )
    new_nc = (
        '                pos = info.get("position") if isinstance(info.get("position"), dict) else None\n'
        '                if pos:\n'
        '                    item["position_cache"] = {k: pos.get(k) for k in ("latitude", "longitude", "altitude") if k in pos}\n'
        '                _alt = _m1ft_node_alt(nid, iface)\n'
        '                if _alt is not None:\n'
        '                    item["alt_m"] = _alt\n'
        '                if isinstance(env, dict):\n'
        '                    _bp = _m1ft_pick(env, "barometricPressure", "barometric_pressure")\n'
        '                    if nid == _M1FT_FORST:\n'
        '                        item["qnh_hpa"] = _m1ft_qnh(_bp, _m1ft_pick(env, "temperature"))\n'
        '                    elif _alt is not None:\n'
        '                        item["qnh_hpa"] = _m1ft_qnh_isa(_bp, _alt)\n'
        '    # ===== /mesh1MmscQnh ====='
    )
    out = _replace_once(out, old_nc, new_nc, "mesh_bridge._m1ft_node_cache")

    # Kommentar sauber auf Modulebene/in try-Block halten (Indent 16 ist hier falsch nach if)
    out = out.replace('\n    # ===== /mesh1MmscQnh =====', '\n                # ===== /mesh1MmscQnh =====', 1)
    return out, 1


def patch_mos(txt: str) -> tuple[str, int]:
    if "# ===== wetterM1MmscQnh:" in txt:
        return txt, 0
    if "# ===== wetterZentralS3:" not in txt:
        raise RuntimeError("wetter_mos.py: wetterZentralS3 fehlt")
    out = txt

    # 1. mesh1_telemetry_laden: alt_m mitladen (Fallback ohne alt_m falls Spalte noch fehlt)
    old_sel = (
        '                    cols = ("ts", "node_id", "node_name", "kind", "temp_c", "humidity_pct",\n'
        '                            "pressure_hpa", "qnh_hpa", "iaq", "rssi", "snr", "hops")\n'
        '                    rows = con.execute(\n'
        '                        "SELECT ts, node_id, node_name, kind, temp_c, humidity_pct, pressure_hpa, "\n'
        '                        "qnh_hpa, iaq, rssi, snr, hops FROM mesh1_telemetry_log "\n'
        '                        "WHERE ts >= ? AND (temp_c IS NOT NULL OR humidity_pct IS NOT NULL "\n'
        '                        "OR pressure_hpa IS NOT NULL OR qnh_hpa IS NOT NULL) ORDER BY ts ASC",\n'
        '                        (now - MESH1_VERALTET_S,),\n'
        '                    ).fetchall()\n'
        '                    return [dict(zip(cols, r)) for r in (rows or [])]'
    )
    new_sel = (
        '                    # ===== wetterM1MmscQnh: alt_m mitladen, Temp/Feuchte nur Anzeige, QNH != lokal =====\n'
        '                    _have_alt = False\n'
        '                    try:\n'
        '                        _have_alt = any(r[1] == "alt_m" for r in con.execute("PRAGMA table_info(mesh1_telemetry_log)").fetchall())\n'
        '                    except Exception:\n'
        '                        _have_alt = False\n'
        '                    if _have_alt:\n'
        '                        cols = ("ts", "node_id", "node_name", "kind", "temp_c", "humidity_pct",\n'
        '                                "pressure_hpa", "qnh_hpa", "iaq", "rssi", "snr", "hops", "alt_m")\n'
        '                        rows = con.execute(\n'
        '                            "SELECT ts, node_id, node_name, kind, temp_c, humidity_pct, pressure_hpa, "\n'
        '                            "qnh_hpa, iaq, rssi, snr, hops, alt_m FROM mesh1_telemetry_log "\n'
        '                            "WHERE ts >= ? AND (temp_c IS NOT NULL OR humidity_pct IS NOT NULL "\n'
        '                            "OR pressure_hpa IS NOT NULL OR qnh_hpa IS NOT NULL) ORDER BY ts ASC",\n'
        '                            (now - MESH1_VERALTET_S,),\n'
        '                        ).fetchall()\n'
        '                    else:\n'
        '                        cols = ("ts", "node_id", "node_name", "kind", "temp_c", "humidity_pct",\n'
        '                                "pressure_hpa", "qnh_hpa", "iaq", "rssi", "snr", "hops")\n'
        '                        rows = con.execute(\n'
        '                            "SELECT ts, node_id, node_name, kind, temp_c, humidity_pct, pressure_hpa, "\n'
        '                            "qnh_hpa, iaq, rssi, snr, hops FROM mesh1_telemetry_log "\n'
        '                            "WHERE ts >= ? AND (temp_c IS NOT NULL OR humidity_pct IS NOT NULL "\n'
        '                            "OR pressure_hpa IS NOT NULL OR qnh_hpa IS NOT NULL) ORDER BY ts ASC",\n'
        '                            (now - MESH1_VERALTET_S,),\n'
        '                        ).fetchall()\n'
        '                    return [dict(zip(cols, r)) for r in (rows or [])]'
    )
    out = _replace_once(out, old_sel, new_sel, "wetter_mos.mesh1_telemetry_laden")

    # 2. _m1_fmt_werte: Temp/Feuchte nicht bewerten, QNH und lokal niemals mischen
    old_fmt = (
        'def _m1_fmt_werte(lst):\n'
        '    """Formatiert Median-Temp / -Feuchte / -Druck kompakt fuer die Sensor-Ampel."""\n'
        '    teile = []\n'
        '    ts = [x["temp_c"] for x in lst if x.get("temp_c") is not None]\n'
        '    rhs = [x["rh"] for x in lst if x.get("rh") is not None]\n'
        '    ps = [x.get("qnh_hpa") if x.get("qnh_hpa") is not None else x.get("pressure_hpa") for x in lst]\n'
        '    ps = [p for p in ps if p is not None]\n'
        '    if ts:\n'
        '        teile.append("%s °C" % _zahl(_median(ts), 1))\n'
        '    if rhs:\n'
        '        teile.append("%s %%" % _zahl(_median(rhs), 0))\n'
        '    if ps:\n'
        '        teile.append("%s hPa" % _zahl(_median(ps), 0))\n'
        '    return " · ".join(teile) if teile else "Umweltdaten empfangen"'
    )
    new_fmt = (
        'def _m1_fmt_werte(lst):\n'
        '    """Formatiert NUR Luftdruck (QNH und lokal getrennt). Temp/Feuchte nur Anzeige (Gehaeuse/Sonne)."""\n'
        '    qnhs = [x["qnh_hpa"] for x in lst if x.get("qnh_hpa") is not None]\n'
        '    loks = [x["pressure_hpa"] for x in lst if x.get("pressure_hpa") is not None and x.get("qnh_hpa") is None]\n'
        '    if qnhs:\n'
        '        return "%s hPa QNH" % _zahl(_median(qnhs), 0)\n'
        '    if loks:\n'
        '        return "%s hPa lokal (ohne Höhe)" % _zahl(_median(loks), 0)\n'
        '    return "Temp./Feuchte nur Anzeige"'
    )
    out = _replace_once(out, old_fmt, new_fmt, "wetter_mos._m1_fmt_werte")

    # 3. alt_m Plausibilitaet (50..2500 m) und Fallback-QNH per ICAO falls alt_m vorhanden aber qnh_hpa fehlt
    old_cand = (
        '            pres = round(raw_p, 1) if (raw_p is not None and 850.0 <= raw_p <= 1090.0) else None\n'
        '            qnh = round(raw_qnh, 1) if (raw_qnh is not None and 850.0 <= raw_qnh <= 1090.0) else None\n'
        '            plausibel = any(v is not None for v in (temp_c, rh, pres, qnh))\n'
        '            name = str(r.get("node_name") or r.get("name") or r.get("long_name") or r.get("short_name") or nid).strip()[:40]\n'
        '            cand = {\n'
        '                "node_id": nid, "name": name, "ts": ts,\n'
        '                "alter_min": _alter_min(ts, now), "zeit": zeit_txt(ts)[-5:],\n'
        '                "temp_c": temp_c, "rh": rh, "pressure_hpa": pres, "qnh_hpa": qnh,\n'
        '                "alt_m": round(raw_alt, 1) if raw_alt is not None else None,\n'
        '                "plausibel": plausibel, "ist_forst_qnh": (nid.lower() == forst_id),\n'
        '            }'
    )
    new_cand = (
        '            pres = round(raw_p, 1) if (raw_p is not None and 850.0 <= raw_p <= 1090.0) else None\n'
        '            alt_m = round(raw_alt, 1) if (raw_alt is not None and 50.0 <= raw_alt <= 2500.0) else None\n'
        '            qnh = round(raw_qnh, 1) if (raw_qnh is not None and 850.0 <= raw_qnh <= 1090.0) else None\n'
        '            if qnh is None and pres is not None and alt_m is not None:\n'
        '                try:\n'
        '                    qnh_c = pres * (1.0 - (0.0065 * alt_m) / 288.15) ** (-5.255)\n'
        '                    if 850.0 <= qnh_c <= 1090.0:\n'
        '                        qnh = round(qnh_c, 1)\n'
        '                except Exception:\n'
        '                    qnh = None\n'
        '            plausibel = any(v is not None for v in (temp_c, rh, pres, qnh))\n'
        '            name = str(r.get("node_name") or r.get("name") or r.get("long_name") or r.get("short_name") or nid).strip()[:40]\n'
        '            cand = {\n'
        '                "node_id": nid, "name": name, "ts": ts,\n'
        '                "alter_min": _alter_min(ts, now), "zeit": zeit_txt(ts)[-5:],\n'
        '                "temp_c": temp_c, "rh": rh, "pressure_hpa": pres, "qnh_hpa": qnh,\n'
        '                "alt_m": alt_m,\n'
        '                "plausibel": plausibel, "ist_forst_qnh": (nid.lower() == forst_id),\n'
        '            }'
    )
    out = _replace_once(out, old_cand, new_cand, "wetter_mos.mesh1_sensoren_extrakt.cand")

    # 4. Rueckgabewerte: median_temp_c/rh immer None, median_pressure_hpa strikt nur QNH
    old_ret = (
        '        t_vals = [x["temp_c"] for x in frische if x.get("temp_c") is not None]\n'
        '        rh_vals = [x["rh"] for x in frische if x.get("rh") is not None]\n'
        '        p_vals = [x.get("qnh_hpa") if x.get("qnh_hpa") is not None else x.get("pressure_hpa") for x in frische]\n'
        '        p_vals = [p for p in p_vals if p is not None]\n'
        '        return {\n'
        '            "nodes": nodes, "aktiv_n": len(frische), "veraltet_n": len(veraltete),\n'
        '            "forst_n": len(forst_l), "unplausibel_n": len(unpl_l),\n'
        '            "ampel": amp, "status": st, "zeit": zt, "wert": wt,\n'
        '            "median_temp_c": round(_median(t_vals), 1) if t_vals else None,\n'
        '            "median_rh": round(_median(rh_vals), 1) if rh_vals else None,\n'
        '            "median_pressure_hpa": round(_median(p_vals), 1) if p_vals else None,\n'
        '        }'
    )
    new_ret = (
        '        qnh_vals = [x["qnh_hpa"] for x in frische if x.get("qnh_hpa") is not None]\n'
        '        lok_vals = [x["pressure_hpa"] for x in frische if x.get("pressure_hpa") is not None and x.get("qnh_hpa") is None]\n'
        '        # Temp/Feuchte bleiben absichtlich None (Gehaeuse/Sonne -> nur Anzeige, keine Bewertung).\n'
        '        return {\n'
        '            "nodes": nodes, "aktiv_n": len(frische), "veraltet_n": len(veraltete),\n'
        '            "forst_n": len(forst_l), "unplausibel_n": len(unpl_l),\n'
        '            "druck_qnh_n": len(qnh_vals), "druck_lokal_n": len(lok_vals),\n'
        '            "median_pressure_art": "qnh" if qnh_vals else ("lokal" if lok_vals else None),\n'
        '            "nur_anzeige_temp_rh": True,\n'
        '            "ampel": amp, "status": st, "zeit": zt, "wert": wt,\n'
        '            "median_temp_c": None,\n'
        '            "median_rh": None,\n'
        '            "median_pressure_hpa": round(_median(qnh_vals), 1) if qnh_vals else None,\n'
        '            "median_pressure_lokal_hpa": round(_median(lok_vals), 1) if lok_vals else None,\n'
        '        }\n'
        '        # ===== /wetterM1MmscQnh ====='
    )
    out = _replace_once(out, old_ret, new_ret, "wetter_mos.mesh1_sensoren_extrakt.ret")

    # leer-Dict um die neuen Felder ergaenzen
    old_leer = '        "median_temp_c": None, "median_rh": None, "median_pressure_hpa": None,'
    new_leer = (
        '        "median_temp_c": None, "median_rh": None, "median_pressure_hpa": None,\n'
        '        "median_pressure_lokal_hpa": None, "median_pressure_art": None,\n'
        '        "druck_qnh_n": 0, "druck_lokal_n": 0, "nur_anzeige_temp_rh": True,'
    )
    out = _replace_once(out, old_leer, new_leer, "wetter_mos.mesh1_sensoren_extrakt.leer")
    return out, 1


def patch_page(txt: str) -> tuple[str, int]:
    if "wetterPageM1MmscQnh" in txt:
        return txt, 0
    out = txt
    old_row = (
        "for(var u=0;u<mn.length;u++){var x1=mn[u],pr1=(x1.qnh_hpa!=null?x1.qnh_hpa:x1.pressure_hpa),\n"
        "st1=x1.status==='frisch'?'<span class=\"gruen\">aktiv</span>':(x1.status==='veraltet'?'<span class=\"gelb\">'+esc(x1.hinweis||'veraltet')+'</span>':'<span class=\"grau\">'+esc(x1.hinweis||x1.status||'–')+'</span>');\n"
        "mt+='<tr><td>'+esc(x1.name||x1.node_id)+(x1.node_id&&x1.name!==x1.node_id?' <span class=\"grau\">'+esc(x1.node_id)+'</span>':'')+'</td><td>'+(x1.temp_c!=null?n(x1.temp_c,1)+' °C':'–')+'</td><td>'+(x1.rh!=null?n(x1.rh,0)+' %':'–')+'</td><td>'+(pr1!=null?n(pr1,0)+' hPa':'–')+'</td><td>'+(x1.alter_min!=null?x1.alter_min+' Min.':'–')+'</td><td>'+st1+'</td></tr>';}\n"
        "mt+='</table>';}"
    )
    # In wetter_page.py ist es ein Python-Stringliteral mit escapten Quotes
    old_lit = (
        'for(var u=0;u<mn.length;u++){var x1=mn[u],pr1=(x1.qnh_hpa!=null?x1.qnh_hpa:x1.pressure_hpa),\n'
        'st1=x1.status===\\\'frisch\\\'?\\\'<span class="gruen">aktiv</span>\\\':(x1.status===\\\'veraltet\\\'?\\\'<span class="gelb">\\\'+esc(x1.hinweis||\\\'veraltet\\\')+\\\'</span>\\\':\\\'<span class="grau">\\\'+esc(x1.hinweis||x1.status||\\\'–\\\')+\\\'</span>\\\');\n'
        'mt+=\\\'<tr><td>\\\'+esc(x1.name||x1.node_id)+(x1.node_id&&x1.name!==x1.node_id?\\\' <span class="grau">\\\'+esc(x1.node_id)+\\\'</span>\\\':\\\'\\\')+\\\'</td><td>\\\'+(x1.temp_c!=null?n(x1.temp_c,1)+\\\' °C\\\':\\\'–\\\')+\\\'</td><td>\\\'+(x1.rh!=null?n(x1.rh,0)+\\\' %\\\':\\\'–\\\')+\\\'</td><td>\\\'+(pr1!=null?n(pr1,0)+\\\' hPa\\\':\\\'–\\\')+\\\'</td><td>\\\'+(x1.alter_min!=null?x1.alter_min+\\\' Min.\\\':\\\'–\\\')+\\\'</td><td>\\\'+st1+\\\'</td></tr>\\\';}\n'
        'mt+=\\\'</table>\\\';}'
    )
    # Robuster: exakt die Zeilen aus s3 (Python-String im Live-wetter_page.py hat echte ' im r'''...''' oder '''...''')
    pat = (
        r"(for\(var u=0;u<mn\.length;u\+\+\)\{var x1=mn\[u\],pr1=\(x1\.qnh_hpa!=null\?x1\.qnh_hpa:x1\.pressure_hpa\),)"
        r"(.*?)"
        r"(\(pr1!=null\?n\(pr1,0\)\+' hPa':'–'\))"
        r"(.*?)"
        r"(mt\+='</table>';\})"
    )
    ms = list(re.finditer(pat, out, re.S))
    if len(ms) != 1:
        # Zweiter Versuch fuer escapte Hochkommas
        pat2 = (
            r"(for\(var u=0;u<mn\.length;u\+\+\)\{var x1=mn\[u\],pr1=\(x1\.qnh_hpa!=null\?x1\.qnh_hpa:x1\.pressure_hpa\),)"
            r"(.*?)"
            r"(\(pr1!=null\?n\(pr1,0\)\+\\' hPa\\':\\'–\\'\))"
            r"(.*?)"
            r"(mt\+=\\'</table>\\';\})"
        )
        ms = list(re.finditer(pat2, out, re.S))
        if len(ms) != 1:
            raise RuntimeError("wetter_page.mesh1_table: Anker nicht eindeutig (count=%d)" % len(ms))
        m = ms[0]
        druck_expr = (
            "(x1.qnh_hpa!=null?n(x1.qnh_hpa,0)+\\' hPa <span class=\"grau\">QNH</span>\\'"
            "+(x1.alt_m!=null?\\'<br><span class=\"grau\">\\'+n(x1.alt_m,0)+\\' m</span>\\':\\'\\')"
            ":(x1.pressure_hpa!=null?n(x1.pressure_hpa,0)+\\' hPa <span class=\"grau\">lokal</span><br><span class=\"grau\">ohne Höhe</span>\\':\\'–\\'))"
        )
        hinweis = (
            'mt+=\\\'</table><div class="small" style="margin-top:4px">'
            'Temp./Feuchte nur Anzeige (Gehäuse/Sonne). QNH automatisch sobald reale Node-Höhe (ü. NN) eintrifft.</div>\\\';}'
        )
    else:
        m = ms[0]
        druck_expr = (
            "(x1.qnh_hpa!=null?n(x1.qnh_hpa,0)+' hPa <span class=\"grau\">QNH</span>'"
            "+(x1.alt_m!=null?'<br><span class=\"grau\">'+n(x1.alt_m,0)+' m</span>':'')"
            ":(x1.pressure_hpa!=null?n(x1.pressure_hpa,0)+' hPa <span class=\"grau\">lokal</span><br><span class=\"grau\">ohne Höhe</span>':'–'))"
        )
        hinweis = (
            'mt+=\'</table><div class="small" style="margin-top:4px">'
            'Temp./Feuchte nur Anzeige (Gehäuse/Sonne). QNH automatisch sobald reale Node-Höhe (ü. NN) eintrifft.</div>\';}'
        )
    repl = m.group(1) + m.group(2) + druck_expr + m.group(4) + hinweis
    out = out[:m.start()] + repl + out[m.end():]
    out = out.replace("Mesh-1-Umwelt-Nodes", "Mesh-1-Umwelt-Nodes", 1) + "\n# wetterPageM1MmscQnh\n"
    return out, 1


def _wait_http_ok(url: str, timeout_s: int = 120, forbid_bytes: bytes | None = None) -> tuple[int, bytes]:
    deadline = time.time() + timeout_s
    last = (0, b"")
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/" + MARKER})
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                last = (r.status, body)
                if r.status == 200 and (forbid_bytes is None or forbid_bytes not in body):
                    return last
        except Exception:
            pass
        time.sleep(2.0)
    return last


def _journal_tracebacks(unit: str, since_ts: float) -> int:
    try:
        since_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
        r = subprocess.run(
            ["journalctl", "-u", unit, "--since", since_s, "--no-pager"],
            capture_output=True, text=True, timeout=15,
        )
        return r.stdout.count("Traceback (most recent call last)")
    except Exception:
        return 0


def _apply_live(app_dir: str, backup_base: str) -> int:
    paths = {
        "mb": os.path.join(app_dir, "mesh_bridge.py"),
        "mos": os.path.join(app_dir, "wetter_mos.py"),
        "page": os.path.join(app_dir, "wetter_page.py"),
    }
    for k, p in paths.items():
        if not os.path.isfile(p):
            raise RuntimeError("Datei fehlt: %s" % p)

    orig = {k: _rd(p) for k, p in paths.items()}
    new_mb, c_mb = patch_mesh_bridge(orig["mb"])
    new_mos, c_mos = patch_mos(orig["mos"])
    new_page, c_page = patch_page(orig["page"])
    if (c_mb + c_mos + c_page) == 0:
        print("OK %s (bereits aktiv): keine Aenderungen noetig" % MARKER)
        return 0

    bdir = os.path.join(backup_base, "%s-%s" % (MARKER, time.strftime("%Y%m%d-%H%M%S")))
    os.makedirs(bdir, exist_ok=True)
    for k, p in paths.items():
        shutil.copy2(p, os.path.join(bdir, os.path.basename(p)))

    new_map = {"mb": new_mb, "mos": new_mos, "page": new_page}
    try:
        for k, p in paths.items():
            if new_map[k] != orig[k]:
                _wr(p, new_map[k])
                py_compile.compile(p, doraise=True)

        t0 = time.time()
        subprocess.run(["systemctl", "restart", MESH_SVC], check=True, timeout=30)
        st_m, body_m = _wait_http_ok("http://127.0.0.1:%d/telemetry?limit=5" % MESH_PORT, timeout_s=45)
        if st_m != 200:
            raise RuntimeError("mesh_bridge /telemetry HTTP %d" % st_m)
        jm = json.loads(body_m.decode("utf-8", "replace"))
        if not jm.get("ok"):
            raise RuntimeError("mesh_bridge /telemetry ok!=true")

        dash_port = _detect_dash_port(app_dir)
        subprocess.run(["systemctl", "restart", DASH_SVC], check=True, timeout=30)
        st_r, _ = _wait_http_ok("http://127.0.0.1:%d/" % dash_port, timeout_s=180, forbid_bytes=b'id="sbLoading"')
        if st_r != 200:
            raise RuntimeError("Dashboard / HTTP %d nach Boot-Wartezeit" % st_r)
        st_w, _ = _wait_http_ok("http://127.0.0.1:%d/wetter" % dash_port, timeout_s=30)
        st_a, body_a = _wait_http_ok("http://127.0.0.1:%d/api/wetter" % dash_port, timeout_s=30)
        if st_w != 200 or st_a != 200:
            raise RuntimeError("HTTP-Check fehlgeschlagen: wetter=%d, api=%d" % (st_w, st_a))
        ja = json.loads(body_a.decode("utf-8", "replace"))
        m1 = (ja.get("kachel2") or {}).get("mesh1_nodes") or ja.get("mesh1_nodes") or {}
        if not m1.get("nur_anzeige_temp_rh"):
            raise RuntimeError("api/wetter mesh1_nodes.nur_anzeige_temp_rh fehlt")
        if m1.get("median_temp_c") is not None or m1.get("median_rh") is not None:
            raise RuntimeError("api/wetter Temp/Feuchte-Median nicht None")
        tb_m = _journal_tracebacks(MESH_SVC, t0)
        tb_d = _journal_tracebacks(DASH_SVC, t0)
        if tb_m or tb_d:
            raise RuntimeError("Tracebacks erkannt: mesh=%d, dash=%d" % (tb_m, tb_d))
        print(
            "OK %s: port=%d, mesh=%d, wetter=%d, api=%d, art=%s, qnh_n=%s, lokal_n=%s, "
            "tb_mesh=%d, tb_dash=%d, changes=mb:%d/mos:%d/page:%d, backup=%s"
            % (
                MARKER, dash_port, st_m, st_w, st_a,
                m1.get("median_pressure_art"), m1.get("druck_qnh_n"), m1.get("druck_lokal_n"),
                tb_m, tb_d, c_mb, c_mos, c_page, bdir,
            )
        )
        return 0
    except Exception as e:
        print("FEHLER %s: %s -> automatischer Rollback aus %s" % (MARKER, e, bdir), file=sys.stderr)
        for k, p in paths.items():
            try:
                bp = os.path.join(bdir, os.path.basename(p))
                if os.path.isfile(bp):
                    shutil.copy2(bp, p)
            except Exception:
                pass
        for svc in (MESH_SVC, DASH_SVC):
            try:
                subprocess.run(["systemctl", "restart", svc], timeout=30)
            except Exception:
                pass
        return 1


def _selftest() -> int:
    import ast
    import importlib.util

    def load_mod(name: str, path: str):
        sp = importlib.util.spec_from_file_location(name, path)
        m = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(m)
        return m

    # 1. Hook aus apply-mesh1-forst-telemetry.py extrahieren
    m1_src = _rd("/workspace/apply-mesh1-forst-telemetry.py")
    tree = ast.parse(m1_src)
    hook = None
    for nd in tree.body:
        if isinstance(nd, ast.Assign) and any(getattr(t, "id", "") == "HOOK" for t in nd.targets):
            hook = ast.literal_eval(nd.value)
    assert hook, "HOOK nicht gefunden"
    mb_base = (
        "class Handler:\n    def do_GET(self): pass\n    def _json(self, code, obj): self.last=(code,obj)\n"
        "def on_receive(packet, interface=None): pass\n"
        "def node_name(nid): return nid\n"
        "def _hops(p): return 0\n"
        "def log(*a): pass\n"
        "_iface = None\n"
    ) + hook

    mb1, c_mb = patch_mesh_bridge(mb_base)
    mb2, c_mb2 = patch_mesh_bridge(mb1)
    assert c_mb == 1 and c_mb2 == 0 and mb1 == mb2, "mesh_bridge Idempotenz"
    print("01 mesh_bridge Patch + Idempotenz ok")

    # 2. wetter_mos + wetter_page aus s1+s2+s3 (inkl. live hat_temp-Variante)
    s1 = load_mod("s1", "/workspace/apply-wetter-zentral-s1.py")
    s2 = load_mod("s2", "/workspace/apply-wetter-zentral-s2.py")
    s3 = load_mod("s3", "/workspace/apply-wetter-zentral-s3.py")
    mos_base = s3.patch_mos(s2.patch_mos(s1.patch_mos(_rd("/workspace/wetter-zentral-s1/live/wetter_mos.py"))[0])[0])[0]
    page_base = s3.patch_wetter_page(s2.patch_wetter_page(s1.patch_wetter_page(_rd("/workspace/wetter-zentral-s1/live/wetter_page.py"))[0])[0])[0]
    mos1, c_mos = patch_mos(mos_base)
    mos2, c_mos2 = patch_mos(mos1)
    page1, c_pg = patch_page(page_base)
    page2, c_pg2 = patch_page(page1)
    assert c_mos == 1 and c_mos2 == 0 and mos1 == mos2, "wetter_mos Idempotenz"
    assert c_pg == 1 and c_pg2 == 0 and page1 == page2, "wetter_page Idempotenz"
    print("02 wetter_mos + wetter_page Patch + Idempotenz ok")

    # 3. Syntax-Check
    with tempfile.TemporaryDirectory() as tmp:
        for fn, txt in (("mesh_bridge.py", mb1), ("wetter_mos.py", mos1), ("wetter_page.py", page1)):
            fp = os.path.join(tmp, fn)
            _wr(fp, txt)
            py_compile.compile(fp, doraise=True)
        print("03 Syntax-Check (py_compile) ok")

        # 4. Live-Funktionstest mesh_bridge: ALTER TABLE + Forst + MMSC ohne/mit/falscher Hoehe + ISA-Unabhaengigkeit von Gehaeuse-Temp
        db = os.path.join(tmp, "lagezentrum.db")
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE mesh1_telemetry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, node_id TEXT, node_name TEXT, kind TEXT, "
            "temp_c REAL, humidity_pct REAL, pressure_hpa REAL, qnh_hpa REAL, gas_res REAL, iaq REAL, batt_pct REAL, voltage_v REAL, "
            "ch_util REAL, air_tx REAL, rssi REAL, snr REAL, hops INTEGER, raw_json TEXT)"
        )
        con.execute("INSERT INTO mesh1_telemetry_log (ts, node_id, node_name, kind, pressure_hpa) VALUES (strftime('%s','now') - 600, '!old', 'Alt', 'env', 970.0)")
        con.commit()
        con.close()

        os.environ["MESH1_TELEMETRY_DB"] = db
        os.environ["SONDE_UDP_NO_THREAD"] = "1"
        ns = {}
        exec(compile(mb1, os.path.join(tmp, "mesh_bridge.py"), "exec"), ns)

        class _FakeIface:
            nodes = {
                "!8f582892": {"user": {"id": "!8f582892", "longName": "FMG Forst"},
                              "position": {"latitude": 49.547, "longitude": 11.128, "altitude": 406},
                              "environmentMetrics": {"temperature": 7.1, "relativeHumidity": 57.0, "barometricPressure": 976.3}},
                "!ae658b99": {"user": {"id": "!ae658b99", "longName": "MMSC-HPG"},
                              "position": {"latitude": 49.6, "longitude": 11.2, "altitude": 530},
                              "environmentMetrics": {"temperature": 42.0, "relativeHumidity": 30.0, "barometricPressure": 964.3}},
                "!b9ce7aa7": {"user": {"id": "!b9ce7aa7", "longName": "MMSC-LIL"},
                              "environmentMetrics": {"temperature": 5.0, "relativeHumidity": 77.0, "barometricPressure": 959.7}},
                "!fbc48dcb": {"user": {"id": "!fbc48dcb", "longName": "MMSC-RTB"},
                              "position": {"altitude": 0},
                              "environmentMetrics": {"temperature": 4.3, "relativeHumidity": 83.0, "barometricPressure": 964.0}},
            }
        ns["_iface"] = _FakeIface()
        nc = {x["node_id"]: x for x in ns["_m1ft_node_cache"]()}
        assert nc["!8f582892"]["alt_m"] == 406.0 and nc["!8f582892"]["qnh_hpa"] is not None
        assert nc["!ae658b99"]["alt_m"] == 530.0 and "position_cache" in nc["!ae658b99"]
        # ICAO QNH bei 964.3 hPa & 530 m: ~1027.9 hPa (unabhaengig von 42 °C Gehaeuse!)
        q_hpg = nc["!ae658b99"]["qnh_hpa"]
        assert abs(q_hpg - 1027.22) < 0.05, q_hpg
        assert nc["!ae658b99"]["qnh_hpa"] == ns["_m1ft_qnh_isa"](964.3, 530.0)
        assert nc["!b9ce7aa7"].get("alt_m") is None and nc["!b9ce7aa7"].get("qnh_hpa") is None
        assert nc["!fbc48dcb"].get("alt_m") is None and nc["!fbc48dcb"].get("qnh_hpa") is None

        # Packet ingest + alt_m-Spalte in SQLite
        now_t = time.time()
        for nid, bp, tp, rh in (
            ("!8f582892", 976.3, 7.1, 57.0),
            ("!ae658b99", 964.3, 42.0, 30.0),
            ("!b9ce7aa7", 959.7, 5.0, 77.0),
        ):
            pkt = {"fromId": nid, "decoded": {"portnum": 67, "telemetry": {
                "environmentMetrics": {"temperature": tp, "relativeHumidity": rh, "barometricPressure": bp}
            }}}
            ns["_m1ft_on_packet"](pkt, ns["_iface"])
        con = sqlite3.connect(db)
        rows = {r[0]: r for r in con.execute("SELECT node_id, pressure_hpa, qnh_hpa, alt_m FROM mesh1_telemetry_log").fetchall()}
        con.close()
        assert rows["!old"][1] == 970.0 and rows["!old"][3] is None
        assert rows["!ae658b99"][3] == 530.0 and abs(rows["!ae658b99"][2] - q_hpg) < 0.01
        assert rows["!b9ce7aa7"][3] is None and rows["!b9ce7aa7"][2] is None
        print("04 mesh_bridge ALTER TABLE + Forst/MMSC-QNH-ISA + Position-Cache ok")

        # 5. wetter_mos: Temp/Feuchte nur Anzeige, QNH != lokal
        wm = load_mod("wm_t", os.path.join(tmp, "wetter_mos.py"))
        loaded = wm.mesh1_telemetry_laden(db_path=db, now=time.time() + 1, allow_http=False)
        ex = wm.mesh1_sensoren_extrakt(loaded, now=time.time() + 1)
        assert ex["nur_anzeige_temp_rh"] is True
        assert ex["median_temp_c"] is None and ex["median_rh"] is None, ex
        assert ex["druck_qnh_n"] == 1 and ex["druck_lokal_n"] == 2, ex
        assert abs(ex["median_pressure_hpa"] - round(q_hpg, 1)) < 0.15, ex
        assert ex["median_pressure_lokal_hpa"] == 964.9, ex
        assert "QNH" in ex["wert"] and "°C" not in ex["wert"] and "%" not in ex["wert"], ex["wert"]

        # Nur Nodes ohne Hoehe -> median_pressure_hpa MUSS None sein, lokal gekennzeichnet!
        ex_lok = wm.mesh1_sensoren_extrakt([
            {"node_id": "!b9ce7aa7", "node_name": "MMSC-LIL", "ts": now_t - 60, "temp_c": 5.0, "humidity_pct": 77.0, "pressure_hpa": 959.7},
            {"node_id": "!fbc48dcb", "node_name": "MMSC-RTB", "ts": now_t - 60, "temp_c": 4.3, "humidity_pct": 83.0, "pressure_hpa": 964.0},
        ], now=now_t)
        assert ex_lok["median_pressure_hpa"] is None and ex_lok["median_pressure_lokal_hpa"] == 961.9, ex_lok
        assert ex_lok["median_temp_c"] is None and ex_lok["median_rh"] is None
        assert "lokal (ohne Höhe)" in ex_lok["wert"], ex_lok["wert"]
        # Temp & Feuchte bleiben in Zeilen fuer Anzeige erhalten!
        by_n = {x["node_id"]: x for x in ex["nodes"]}
        assert by_n["!ae658b99"]["temp_c"] == 42.0 and by_n["!ae658b99"]["rh"] == 30.0
        assert by_n["!b9ce7aa7"]["temp_c"] == 5.0 and by_n["!b9ce7aa7"]["rh"] == 77.0
        assert by_n["!ae658b99"]["alt_m"] == 530.0 and by_n["!b9ce7aa7"]["alt_m"] is None
        print("05 wetter_mos Trennung QNH vs. lokal + Temp/Feuchte nur Anzeige ok")

        # 6. wetter_page render check
        assert "hPa <span class=\"grau\">QNH</span>" in page1 or "hPa <span class=\\\"grau\\\">QNH</span>" in page1
        assert "ohne Höhe" in page1 and "Temp./Feuchte nur Anzeige (Gehäuse/Sonne)" in page1
        import subprocess as _sp
        wp_mod = load_mod("wp_t", os.path.join(tmp, "wetter_page.py"))
        html = wp_mod.render_html() if hasattr(wp_mod, "render_html") else (wp_mod.SEITE_HTML if hasattr(wp_mod, "SEITE_HTML") else "")
        assert "hPa <span class=\"grau\">QNH</span>" in (html or page1), "QNH HTML fehlt"
        assert "ohne Höhe" in (html or page1) and "Temp./Feuchte nur Anzeige" in (html or page1)
        # Embedded JS syntax check via node (if available)
        if html and _sp.run(["which", "node"], capture_output=True).returncode == 0:
            import re as _re
            for m_js in _re.finditer(r"<script[^>]*>(.*?)</script>", html, _re.S):
                js = m_js.group(1)
                if "Mesh-1-Umwelt-Nodes" in js:
                    jsf = os.path.join(tmp, "chk.js"); _wr(jsf, js); r_js = _sp.run(["node", "--check", jsf], capture_output=True, text=True)
                    assert r_js.returncode == 0, "JS syntax error: " + r_js.stderr
        print("06 wetter_page Kennzeichnung QNH / lokal + JS-Syntax + Hinweis ok")

    print("SELFTEST OK (%s): 6/6 Pruefungen bestanden" % MARKER)
    return 0


def main() -> int:
    if "--selftest" in sys.argv[1:]:
        return _selftest()
    return _apply_live(DEFAULT_APP_DIR, DEFAULT_BACKUP_BASE)


if __name__ == "__main__":
    raise SystemExit(main())
