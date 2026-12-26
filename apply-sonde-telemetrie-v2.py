#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonde-telemetrie-v2.py
Bindet die Voll-Telemetrie der rdz_ttgo_sonde (http://<tbeam_ip>/decoder.json) auf BND-Prepper an (sonde-telemetrie-v2):
- wetter_mos.py:
  * Leichter stdlib-Poller (urllib.request, 8 s Intervall, 2.5 s Timeout) fuer /decoder.json (alle Kanaele in entries[])
  * Saubere Zusammenfuehrung mit Chasemapper-UDP (Port 55673) per Sonden-ID ohne Doppelzaehlung
  * Voll-Telemetrie mit Sentinel-Schutz: temp, humidity, pressure, vs (Vorrang vor dAlt/dt), hs, dir,
    rssi (dBm = -rssi / 2.0), afc, type/Subtyp, launchsite, batt, sats, frame, burstKT/launchKT/countKT
  * Atmosphaeren- & Luftfahrt-Physik: Taupunkt (Magnus), Spread, Wolkenuntergrenze (LCL),
    Feuchte-/Wolkenschichten, Vereisungszone (-20..0 C, RH >= 80 %), Nullgradgrenze,
    Tropopause (WMO < 2 C/km), Standard-Druckflaechen (850 / 700 / 500 / 300 hPa)
  * Aktive Einspeisung in /wetter (sonde_profil_auswerten, sonde_hoehenprofil_schichten) und ADS-B (sonde_wetter.json)
  * Lautlos stabil bei Offline-T-Beam (setzt Haupt-Lage auf / niemals auf AUFFAELLIG)
- sonde_page.py:
  * Idempotente DB-Migration fuer sonde_log und sonde_profile (alle neuen Telemetriespalten)
  * Live-Sonde-Kachel: Subtyp, Temperatur, Feuchte, Luftdruck, Taupunkt, Empfangsstaerke (dBm),
    Frequenzabweichung, Batterie, Satelliten, Abschalt-Timer
  * Hoehenprofil-Kachel: Taupunkt/Spread, Wolkenuntergrenze, Vereisungszone, Tropopause +
    zuklappbare Standard-Druckflaechen (850/700/500/300 hPa) & Wolkenschichten
  * Logbuch: Subtyp + beste Empfangsstaerke (dBm), 30-s-Live-Refresh aktualisiert alle Kennwerte
- Fremdanker-Pruefung (rc 2), Backup, py_compile, Dienstneustart, Healthcheck (Port aus config.py),
  Journal-Check (tb=0), automatischer Rollback, 100 % idempotent, 0 literale HTML-Entities.
"""

import base64
import datetime
import gzip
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
import urllib.request

PATCH_ID = "sonde-telemetrie-v2"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

BASE_WM_SHA = 'e45675b3a066c093f7854fab99162f5cdebcf6cffedf7c16794f434a80de2a2e'
NEW_WM_SHA = 'da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90'
BASE_SP_SHA = '9e7dc63e6f6f398c5a15702ee8dfbd3bf5f95f9ad5531802e9da261e545eb575'
NEW_SP_SHA = '791766c572d90b61812c7b9b0e40e97c1e5a9e25693c85432ddf8b5abf31d5e5'

WM_REPLACES = (
    ('def sonde_ingest_udp(raw, now=None, ehs_wind=None, base=None, db_path=None, push_opener=None):\n    """Verarbeitet ein UDP-Paket (Chasemapper/rdz_ttgo_sonde): GPS-Schutz, Multi-Sonden, Startort,\n    Aufstiegs-Profil, 5-Stufen-Landeprognose (40/30/20/10/5 km), Pushover (src_sonde, kein Mesh), DB. Wirft nie."""\n    now = time.time() if now is None else float(now)\n    pkt = _sonde_parse_packet(raw, now)\n    if pkt is None:\n        return None\n    pushes = []\n    profil_save = False\n    profil_force = False\n    with _SONDE_LOCK:\n        sid = pkt["serial"]\n        sd = _SONDEN_RAM.get(sid)\n        if sd is None:\n            st_name, st_tag = _sonde_startort(pkt["lat"], pkt["lon"], pkt["typ"])\n            sd = {\n                "serial": sid, "id": sid, "typ": pkt["typ"], "freq_mhz": pkt["freq_mhz"],\n                "startort": st_name, "tag": st_tag, "max_alt_m": pkt["alt"], "max_alt": pkt["alt"],\n                "status": "Aufstieg" if (pkt.get("vel_known") and pkt["vel_v"] > 1.5) else "Aktiv",\n                "first_ts": pkt["t"], "last_ts": pkt["t"], "letzte_t": pkt["t"],\n                "punkte": [], "nullgrad_m": None, "burst_ts": None, "burst_alt_m": None,\n                "had_ascent": False,\n                "_vv_ref_ts": pkt["t"], "_vv_ref_alt": pkt["alt"],\n                "_vv_ema": pkt["vel_v"] if pkt.get("vel_known") else None,\n                "sent_rings": set(), "end_sent": False,\n                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,\n                "pkt_count": 0, "temp_pkt_count": 0, "wetter_genutzt": 0,\n            }\n            _SONDEN_RAM[sid] = sd\n        else:\n            if pkt["typ"] and "SGM" in pkt["typ"].upper():\n                sd["typ"] = pkt["typ"]\n                if not sd.get("tag"):\n                    sd["tag"] = "[MILITÄR / ÜBUNGSPLATZ]"\n            if pkt["freq_mhz"] is not None:\n                sd["freq_mhz"] = pkt["freq_mhz"]\n            # sonde-auswertung-v1: fehlende Steigrate aus dAlt/dt (2..180 s) mit EMA berechnen\n            if not pkt.get("vel_known"):\n                ref_ts = _num(sd.get("_vv_ref_ts"))\n                ref_alt = _num(sd.get("_vv_ref_alt"))\n                if ref_ts is None or ref_alt is None:\n                    sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                else:\n                    dt = pkt["t"] - ref_ts\n                    if 2.0 <= dt <= 180.0:\n                        raw_vv = max(-60.0, min(25.0, (pkt["alt"] - ref_alt) / dt))\n                        prev_ema = _num(sd.get("_vv_ema"))\n                        ema = raw_vv if prev_ema is None else (0.45 * raw_vv + 0.55 * prev_ema)\n                        sd["_vv_ema"] = ema\n                        sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                        pkt["vel_v"] = round(ema, 2)\n                        pkt["vel_known"] = True\n                    elif 0.0 <= dt < 2.0:\n                        prev_ema = _num(sd.get("_vv_ema"))\n                        if prev_ema is not None:\n                            pkt["vel_v"] = round(prev_ema, 2)\n                            pkt["vel_known"] = True\n                    else:\n                        sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                        if dt > 180.0:\n                            sd["_vv_ema"] = None\n            else:\n                sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                sd["_vv_ema"] = pkt["vel_v"]\n        sd["last_lat"], sd["last_lon"], sd["last_alt_m"] = pkt["lat"], pkt["lon"], pkt["alt"]\n        sd["last_vel_v"], sd["last_vel_h"], sd["last_heading"] = pkt["vel_v"], pkt["vel_h"], pkt["heading"]\n        sd["last_ts"], sd["letzte_t"] = pkt["t"], pkt["t"]\n        snap_pkt = {\n            "t": pkt["t"], "serial": sid, "typ": sd.get("typ") or pkt.get("typ") or "",\n            "alt": pkt.get("alt"), "vel_v": pkt.get("vel_v") if pkt.get("vel_known") else None,\n            "vel_known": bool(pkt.get("vel_known")),\n            "temp": pkt.get("temp"), "hum": pkt.get("hum"), "pres": pkt.get("pres"),\n        }\n        rx = list(sd.get("rx_pkts") or [])\n        rx.append(snap_pkt)\n        sd["rx_pkts"] = rx[-3:]\n        if pkt.get("temp") is not None:\n            sd["hat_temp"] = 1\n        elif sd.get("hat_temp") is None:\n            sd["hat_temp"] = 0\n        if sd.get("pkt_count") is not None:\n            sd["pkt_count"] = int(sd["pkt_count"]) + 1\n            if sd.get("temp_pkt_count") is None:\n                sd["temp_pkt_count"] = 0\n            if pkt.get("temp") is not None:\n                sd["temp_pkt_count"] = int(sd["temp_pkt_count"]) + 1\n            if sd.get("wetter_genutzt") is None:\n                sd["wetter_genutzt"] = 0\n        if pkt["alt"] > (sd.get("max_alt_m") or 0.0):\n            sd["max_alt_m"] = pkt["alt"]\n            sd["max_alt"] = pkt["alt"]\n        dkm, brg = _peilung(HOME_LAT, HOME_LON, pkt["lat"], pkt["lon"])\n        sd["dist_km"], sd["bearing_deg"] = round(dkm, 1), round(brg, 0)\n\n        # Aufstieg: Profil + Nullgradgrenze (sonde-auswertung-v1: nur bei bekannter Steigrate > 1.5 m/s)\n        if pkt.get("vel_known") and pkt["vel_v"] > 1.5:\n            sd["status"] = "Aufstieg"\n            sd["had_ascent"] = True\n            sd["punkte"].append({\n                "t": pkt["t"], "alt": pkt["alt"], "lat": pkt["lat"], "lon": pkt["lon"],\n                "temp": pkt["temp"], "hum": pkt["hum"], "pres": pkt["pres"],\n                "vel_h": pkt["vel_h"], "heading": pkt["heading"],\n            })\n            if len(sd["punkte"]) > SONDE_MAX_PUNKTE:\n                sd["punkte"] = sd["punkte"][-SONDE_MAX_PUNKTE:]\n            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])\n            profil_save = True\n        elif pkt.get("vel_known") and pkt["vel_v"] < -1.0:\n            # Abstieg / Burst (sonde-auswertung-v1: nicht ins Aufstiegsprofil mischen)\n            if sd.get("burst_ts") is None:\n                sd["burst_ts"] = pkt["t"]\n                if sd.get("had_ascent") and sd.get("max_alt_m"):\n                    sd["burst_alt_m"] = sd["max_alt_m"]\n                profil_save = True\n                profil_force = True\n            sd["status"] = "Abstieg"\n            lp = _sonde_landeprognose(sd, ehs_wind=ehs_wind)\n            if lp:\n                sd["land_lat"], sd["land_lon"] = lp["lat"], lp["lon"]\n                sd["land_dist_km"], sd["land_bearing"], sd["land_eta_s"] = lp["dist_km"], lp["bearing"], lp["eta_s"]\n                # 5-Stufen-Ringe (40 / 30 / 20 / 10 / 5 km): bei Sprung nur innerster neuer Ring\n                erreicht = [r for r in SONDE_RINGS_KM if lp["dist_km"] <= r]\n                neu = [r for r in erreicht if r not in sd["sent_rings"]]\n                if neu:\n                    inner = min(neu)\n                    for r in erreicht:\n                        sd["sent_rings"].add(r)\n                    eta_m = max(1, int(round(lp["eta_s"] / 60.0)))\n                    url = _sonde_osm_url(lp["lat"], lp["lon"])\n                    txt = "🎈 %s <=%d km (%.1f km %s, %d m, ~%d Min.): %.5f, %.5f %s" % (\n                        sid, inner, lp["dist_km"], _sonde_dir_txt(lp["bearing"]),\n                        int(round(pkt["alt"])), eta_m, lp["lat"], lp["lon"], url,\n                    )\n                    pushes.append(txt)\n            # Bodenannaeherung < 800 m -> einmalige Endposition\n            if pkt["alt"] < SONDE_END_ALT_M and not sd.get("end_sent"):\n                sd["end_sent"] = True\n                sd["status"] = "Gelandet"\n                profil_save = True\n                profil_force = True\n                ela = sd["land_lat"] if sd.get("land_lat") is not None else pkt["lat"]\n                elo = sd["land_lon"] if sd.get("land_lon") is not None else pkt["lon"]\n                edk, ebr = _peilung(HOME_LAT, HOME_LON, ela, elo)\n                url = _sonde_osm_url(ela, elo)\n                pushes.append("📍 Sonden-Endposition %s (%.1f km %s, %d m): %.5f, %.5f %s" % (\n                    sid, edk, _sonde_dir_txt(ebr), int(round(pkt["alt"])), ela, elo, url))\n        snap = dict(sd)\n    _sonde_db_speichern(snap, db_path=db_path, now=now)\n    try:\n        import sonde_page as _sp_wm\n        _sp_wm.ingest_sonde_packet(pkt, snap=snap, db_path=db_path, now=now)\n    except Exception:\n        pass\n    if profil_save:\n        sonde_profil_speichern(snap, db_path=db_path, now=now, force=profil_force)\n    for txt in pushes:\n        _sonde_pushover(txt, base=base, db_path=db_path, now=now, opener=push_opener)\n    return snap', '# ------------------------------------------------------------------ sonde-telemetrie-v2: Voll-Telemetrie & Atmosphaeren-Physik\nSONDE_DRUCKFLAECHEN_HPA = (850, 700, 500, 300)\n_SONDE_WETTER_JSON_LAST = {}\n\n\ndef sonde_taupunkt_c(temp_c, hum_pct):\n    """Taupunkt in Grad C nach Magnus-Formel (a=17.625, b=243.04). Wirft nie -> None bei ungueltigen Werten."""\n    try:\n        t = _num(temp_c)\n        rh = _num(hum_pct)\n        if t is None or rh is None or not (-100.0 <= t <= 60.0) or not (0.5 <= rh <= 100.0):\n            return None\n        rh_c = max(0.5, min(100.0, rh))\n        a, b = 17.625, 243.04\n        gamma = math.log(rh_c / 100.0) + (a * t) / (b + t)\n        if a - gamma == 0.0:\n            return None\n        td = (b * gamma) / (a - gamma)\n        if not math.isfinite(td) or td > t + 0.1:\n            return round(t, 1)\n        return round(min(td, t), 1)\n    except Exception:\n        return None\n\n\ndef sonde_lcl_m(temp_c, dewpoint_c, base_alt_m=HOME_ALT_M):\n    """Wolkenuntergrenze (Kondensationsniveau, m ue. NN) aus Temperatur und Taupunkt (Espy: 125 m/K). Wirft nie."""\n    try:\n        t = _num(temp_c)\n        td = _num(dewpoint_c)\n        ba = _num(base_alt_m)\n        if t is None or td is None or ba is None:\n            return None\n        if not (-80.0 <= t <= 60.0) or not (-100.0 <= td <= 60.0):\n            return None\n        spread = max(0.0, t - td)\n        return round(ba + 125.0 * spread, 0)\n    except Exception:\n        return None\n\n\ndef _sonde_band_merge(items, max_gap_m=600.0):\n    """Fasst sortierte Hoehenpunkte [(alt, t, rh), ...] zu zusammenhaengenden Hoehenbaendern zusammen."""\n    bands = []\n    for alt, t, rh in items:\n        if not bands or (alt - bands[-1]["oben_m"]) > max_gap_m:\n            bands.append({\n                "unten_m": alt, "oben_m": alt,\n                "min_t": t, "max_t": t, "max_rh": rh,\n            })\n        else:\n            b = bands[-1]\n            b["oben_m"] = alt\n            if t is not None:\n                b["min_t"] = t if b["min_t"] is None else min(b["min_t"], t)\n                b["max_t"] = t if b["max_t"] is None else max(b["max_t"], t)\n            if rh is not None:\n                b["max_rh"] = rh if b["max_rh"] is None else max(b["max_rh"], rh)\n    return bands\n\n\ndef sonde_atmosphaere_auswerten(punkte, now=None):\n    """Berechnet reale Atmosphaeren- und Luftfahrt-Kennwerte aus Sonden-Profilpunkten (ohne Schaetzwerte):\n    - Taupunkt & Spread (unterster gueltiger Punkt)\n    - Wolkenuntergrenze (LCL in m ue. NN)\n    - Feuchte-/Wolkenschichten (RH >= 85 % oder T - Td <= 2,0 C)\n    - Vereisungszone (-20 C <= T <= 0 C und RH >= 80 %)\n    - Nullgradgrenze (0-C-Niveau)\n    - Tropopause (WMO: ueber 5.000 m, vertikale Abnahme < 2,0 C/km ueber >= 1.000 m)\n    - Standard-Druckflaechen (850 / 700 / 500 / 300 hPa, logarithmisch interpoliert).\n    Wirft nie."""\n    out = {\n        "taupunkt_c": None,\n        "spread_c": None,\n        "lcl_m": None,\n        "nullgrad_m": None,\n        "wolkenschichten": [],\n        "wolkenschichten_text": "Keine",\n        "vereisung": [],\n        "vereisung_text": "Keine",\n        "tropopause": None,\n        "tropopause_text": "—",\n        "druckflaechen": [],\n    }\n    try:\n        rows = []\n        for p in (punkte or []):\n            if not isinstance(p, dict):\n                continue\n            alt = _num(p.get("alt")) if p.get("alt") is not None else _num(p.get("alt_m"))\n            if alt is None or not (-500.0 <= alt <= 45000.0):\n                continue\n            t = _num(p.get("temp")) if p.get("temp") is not None else (_num(p.get("temp_c")) if p.get("temp_c") is not None else _num(p.get("tc")))\n            if t is not None and not (-110.0 <= t <= 60.0):\n                t = None\n            rh = None\n            for k in ("hum", "humidity_pct", "humidity", "rh"):\n                if p.get(k) is not None:\n                    rh = _num(p.get(k))\n                    break\n            if rh is not None and not (0.0 <= rh <= 100.0):\n                rh = None\n            pr = None\n            for k in ("pres", "pressure_hpa", "pres_hpa", "p"):\n                if p.get(k) is not None:\n                    pr = _num(p.get(k))\n                    break\n            if pr is not None and not (1.0 <= pr <= 1100.0):\n                pr = None\n            wkmh = _num(p.get("wind_kmh"))\n            if wkmh is None:\n                vh = _num(p.get("vel_h"))\n                if vh is not None and 0.0 <= vh <= 250.0:\n                    wkmh = round(vh * 3.6, 1)\n            wdir = _num(p.get("wind_dir")) if p.get("wind_dir") is not None else _num(p.get("heading"))\n            td = _num(p.get("dewpoint_c"))\n            if td is None and t is not None and rh is not None:\n                td = sonde_taupunkt_c(t, rh)\n            rows.append({\n                "alt": alt, "t": t, "rh": rh, "pr": pr,\n                "td": td, "wkmh": wkmh, "wdir": wdir,\n            })\n        if not rows:\n            return out\n        rows.sort(key=lambda r: r["alt"])\n\n        # 1. Nullgradgrenze\n        tpts = [(r["alt"], r["t"]) for r in rows if r["t"] is not None]\n        if len(tpts) >= 2:\n            for (a0, t0), (a1, t1) in zip(tpts, tpts[1:]):\n                if (t0 >= 0.0 and t1 <= 0.0) or (t0 <= 0.0 and t1 >= 0.0):\n                    if t0 != t1:\n                        out["nullgrad_m"] = round(a0 + (0.0 - t0) / (t1 - t0) * (a1 - a0), 0)\n                    else:\n                        out["nullgrad_m"] = round(a0, 0)\n                    break\n\n        # 2. Taupunkt, Spread & Wolkenuntergrenze (unterster Punkt mit Temp + Feuchte)\n        td_rows = [r for r in rows if r["t"] is not None and r["td"] is not None]\n        if td_rows:\n            low = td_rows[0]\n            out["taupunkt_c"] = round(low["td"], 1)\n            out["spread_c"] = round(max(0.0, low["t"] - low["td"]), 1)\n            if low["alt"] <= HOME_ALT_M + 2500.0:\n                out["lcl_m"] = sonde_lcl_m(low["t"], low["td"], base_alt_m=low["alt"])\n\n        # 3. Feuchte-/Wolkenschichten (RH >= 85 % oder T - Td <= 2,0 C)\n        cloud_pts = []\n        for r in rows:\n            is_cloud = False\n            if r["rh"] is not None and r["rh"] >= 85.0:\n                is_cloud = True\n            elif r["t"] is not None and r["td"] is not None and (r["t"] - r["td"]) <= 2.0:\n                is_cloud = True\n            if is_cloud:\n                cloud_pts.append((r["alt"], r["t"], r["rh"]))\n        if cloud_pts:\n            cbands = _sonde_band_merge(cloud_pts, max_gap_m=600.0)\n            for b in cbands:\n                u = int(round(b["unten_m"]))\n                o = int(round(b["oben_m"]))\n                txt = ("%d–%d m" % (u, o)) if o > u + 50 else ("%d m" % u)\n                out["wolkenschichten"].append({\n                    "unten_m": u, "oben_m": o,\n                    "max_rh": round(b["max_rh"], 0) if b["max_rh"] is not None else None,\n                    "text": txt,\n                })\n            out["wolkenschichten_text"] = ", ".join(x["text"] for x in out["wolkenschichten"][:3])\n\n        # 4. Vereisungszone (-20 C <= T <= 0 C und RH >= 80 %)\n        ice_pts = [\n            (r["alt"], r["t"], r["rh"])\n            for r in rows\n            if r["t"] is not None and r["rh"] is not None\n            and -20.0 <= r["t"] <= 0.0 and r["rh"] >= 80.0\n        ]\n        if ice_pts:\n            ibands = _sonde_band_merge(ice_pts, max_gap_m=600.0)\n            for b in ibands:\n                u = int(round(b["unten_m"]))\n                o = int(round(b["oben_m"]))\n                txt = ("%d–%d m" % (u, o)) if o > u + 50 else ("%d m" % u)\n                out["vereisung"].append({\n                    "unten_m": u, "oben_m": o,\n                    "min_t": round(b["min_t"], 1) if b["min_t"] is not None else None,\n                    "max_t": round(b["max_t"], 1) if b["max_t"] is not None else None,\n                    "text": txt,\n                })\n            out["vereisung_text"] = ", ".join(x["text"] for x in out["vereisung"][:3])\n\n        # 5. Tropopause (WMO: ab 5.000 m, vertikale Temperaturabnahme < 2,0 C/km ueber >= 1.000 m)\n        high_t = [r for r in rows if r["t"] is not None and r["alt"] >= 5000.0]\n        if len(high_t) >= 3:\n            # 250-m-Bins zur Rauschunterdrueckung\n            bins = {}\n            for r in high_t:\n                bk = int(r["alt"] // 250.0) * 250\n                bins.setdefault(bk, []).append(r)\n            b_list = []\n            for bk in sorted(bins.keys()):\n                xs = bins[bk]\n                pr_xs = [x["pr"] for x in xs if x["pr"] is not None]\n                b_list.append({\n                    "alt": bk + 125.0,\n                    "t": _median([x["t"] for x in xs]),\n                    "pr": _median(pr_xs) if pr_xs else None,\n                })\n            for i in range(len(b_list) - 1):\n                a0, t0 = b_list[i]["alt"], b_list[i]["t"]\n                # Suche ersten Punkt >= 1000 m darueber (bis 2500 m)\n                j = i + 1\n                while j < len(b_list) and (b_list[j]["alt"] - a0) < 1000.0:\n                    j += 1\n                if j >= len(b_list):\n                    break\n                dz_km = (b_list[j]["alt"] - a0) / 1000.0\n                if dz_km <= 0.0 or dz_km > 3.0:\n                    continue\n                lapse = (t0 - b_list[j]["t"]) / dz_km  # positiv bei Abkuehlung mit Hoehe\n                if lapse < 2.0:\n                    # Pruefe dass auch ein evtl. naechster Punkt (<= 2000 m) < 2.0 C/km bleibt\n                    ok_wmo = True\n                    for k in range(i + 1, min(len(b_list), j + 3)):\n                        dz2 = (b_list[k]["alt"] - a0) / 1000.0\n                        if 1.0 <= dz2 <= 2.5 and ((t0 - b_list[k]["t"]) / dz2) >= 2.0:\n                            ok_wmo = False\n                            break\n                    if ok_wmo:\n                        tp_alt = int(round(a0))\n                        tp_t = round(t0, 1)\n                        tp_p = round(b_list[i]["pr"], 0) if b_list[i]["pr"] is not None else None\n                        tp_txt = "%d m (%s °C)" % (tp_alt, ("%.1f" % tp_t).replace(".", ","))\n                        out["tropopause"] = {\n                            "alt_m": tp_alt, "temp_c": tp_t,\n                            "pres_hpa": tp_p, "text": tp_txt,\n                        }\n                        out["tropopause_text"] = tp_txt\n                        break\n\n        # 6. Standard-Druckflaechen (850, 700, 500, 300 hPa) aus realen Druckmessungen (ln(p)-Interpolation)\n        p_rows = [r for r in rows if r["pr"] is not None and r["pr"] > 0.0]\n        if len(p_rows) >= 2:\n            # Nach Druck absteigend sortieren (Boden -> Hoehe)\n            p_rows.sort(key=lambda r: r["pr"], reverse=True)\n            for target in SONDE_DRUCKFLAECHEN_HPA:\n                for r0, r1 in zip(p_rows, p_rows[1:]):\n                    p0, p1 = r0["pr"], r1["pr"]\n                    if p0 >= target >= p1 and p0 > p1:\n                        lp0, lp1, lpt = math.log(p0), math.log(p1), math.log(float(target))\n                        f = (lp0 - lpt) / (lp0 - lp1) if lp0 != lp1 else 0.0\n                        f = max(0.0, min(1.0, f))\n                        alt_i = round(r0["alt"] + f * (r1["alt"] - r0["alt"]), 0)\n                        t_i = round(r0["t"] + f * (r1["t"] - r0["t"]), 1) if (r0["t"] is not None and r1["t"] is not None) else None\n                        rh_i = round(r0["rh"] + f * (r1["rh"] - r0["rh"]), 0) if (r0["rh"] is not None and r1["rh"] is not None) else None\n                        td_i = sonde_taupunkt_c(t_i, rh_i) if (t_i is not None and rh_i is not None) else None\n                        w_i = round(r0["wkmh"] + f * (r1["wkmh"] - r0["wkmh"]), 0) if (r0["wkmh"] is not None and r1["wkmh"] is not None) else None\n                        wd_i = None\n                        if r0["wdir"] is not None and r1["wdir"] is not None:\n                            d0, d1 = math.radians(r0["wdir"]), math.radians(r1["wdir"])\n                            sx = (1.0 - f) * math.sin(d0) + f * math.sin(d1)\n                            cx = (1.0 - f) * math.cos(d0) + f * math.cos(d1)\n                            wd_i = int(round((math.degrees(math.atan2(sx, cx)) + 360.0) % 360.0)) % 360\n                        out["druckflaechen"].append({\n                            "hpa": int(target),\n                            "alt_m": int(alt_i),\n                            "temp_c": t_i,\n                            "hum_pct": rh_i,\n                            "dewpoint_c": td_i,\n                            "wind_kmh": w_i,\n                            "wind_dir": wd_i,\n                        })\n                        break\n    except Exception:\n        pass\n    return out\n\n\ndef _sonde_wetter_json_schreiben(sd, base=None, now=None, force=False):\n    """Schreibt sonde_wetter.json atomar fuer adsb_erweitert.py (Feuchtkugel-Schneefallgrenze + Atmosphaere). Wirft nie."""\n    try:\n        if not isinstance(sd, dict):\n            return False\n        sid = str(sd.get("serial") or "").strip()\n        if not sid:\n            return False\n        now = time.time() if now is None else float(now)\n        last_w = float(_SONDE_WETTER_JSON_LAST.get(sid) or 0.0)\n        if not force and last_w > 0.0 and (now - last_w) < 30.0:\n            return False\n        pts = sd.get("punkte") or []\n        prof = []\n        for p in pts[-600:]:\n            if not isinstance(p, dict):\n                continue\n            a = _num(p.get("alt"))\n            t = _num(p.get("temp"))\n            if a is None or t is None:\n                continue\n            item = {"alt_m": round(a, 1), "temp_c": round(t, 2)}\n            h = _num(p.get("hum"))\n            if h is not None and 0.0 <= h <= 100.0:\n                item["rh_pct"] = round(h, 1)\n            pr = _num(p.get("pres"))\n            if pr is not None and 1.0 <= pr <= 1100.0:\n                item["pres_hpa"] = round(pr, 1)\n            prof.append(item)\n        if len(prof) < 2:\n            return False\n        atmo = sonde_atmosphaere_auswerten(pts, now=now)\n        payload = {\n            "ts": round(float(sd.get("last_ts") or now), 1),\n            "serial": sid,\n            "typ": sd.get("typ") or "",\n            "subtype": sd.get("subtype") or sd.get("typ") or "",\n            "nullgrad_m": atmo.get("nullgrad_m"),\n            "lcl_m": atmo.get("lcl_m"),\n            "taupunkt_c": atmo.get("taupunkt_c"),\n            "spread_c": atmo.get("spread_c"),\n            "vereisung": atmo.get("vereisung") or [],\n            "wolkenschichten": atmo.get("wolkenschichten") or [],\n            "tropopause": atmo.get("tropopause"),\n            "druckflaechen": atmo.get("druckflaechen") or [],\n            "profil": prof,\n        }\n        bdir = base or _SONDE_UDP.get("base") or BASIS\n        if not os.path.isdir(bdir):\n            return False\n        dest = os.path.join(bdir, "sonde_wetter.json")\n        tmp = dest + ".tmp.%d" % os.getpid()\n        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")\n        with open(tmp, "wb") as fh:\n            fh.write(raw)\n        os.replace(tmp, dest)\n        _SONDE_WETTER_JSON_LAST[sid] = now\n        return True\n    except Exception:\n        return False\n\n\ndef sonde_parse_decoder_entry(entry, now=None):\n    """Parst einen Eintrag aus rdz_ttgo_sonde /decoder.json -> normiertes Paket-dict oder None.\n    Schuetzt gegen Sentinel-Werte (-273.15, 65535, NaN, empty:true). Wirft nie."""\n    now = time.time() if now is None else float(now)\n    try:\n        if not isinstance(entry, dict) or entry.get("empty") is True:\n            return None\n        sid = str(entry.get("ser") or entry.get("id") or "").strip()\n        if not sid:\n            return None\n        if entry.get("validId") == 0 and not entry.get("ser"):\n            return None\n        lat = _num(entry.get("lat"))\n        lon = _num(entry.get("lon"))\n        alt = _num(entry.get("alt"))\n        if not _sonde_gps_ok(lat, lon, alt):\n            return None\n        age = _num(entry.get("age"))\n        if age is not None and age > 1800.0:\n            return None\n        t_raw = _num(entry.get("time"))\n        if t_raw is not None and t_raw > 1e8 and (now - 3600.0) <= t_raw <= (now + 600.0):\n            ts = float(t_raw)\n        elif age is not None and 0.0 <= age <= 1800.0:\n            ts = now - age\n        else:\n            ts = now\n\n        # Direkte Steigrate vs hat Vorrang vor dAlt/dt\n        vs = _num(entry.get("vs"))\n        vel_known = vs is not None and (-100.0 <= vs <= 50.0)\n        vel_v = round(vs, 2) if vel_known else 0.0\n\n        hs = _num(entry.get("hs"))\n        vel_h = round(hs, 2) if (hs is not None and 0.0 <= hs <= 250.0) else None\n\n        hdg = _num(entry.get("dir"))\n        heading = round(hdg % 360.0, 1) if (hdg is not None and -360.0 <= hdg <= 360.0) else None\n\n        freq = _num(entry.get("freq"))\n        freq_mhz = round(freq, 3) if (freq is not None and 300.0 <= freq <= 500.0) else None\n\n        subtype = str(entry.get("type") or "").strip()\n        launchsite_fw = str(entry.get("launchsite") or "").strip()\n\n        temp = _num(entry.get("temp"))\n        if temp is not None and not (-110.0 <= temp <= 60.0):\n            temp = None\n\n        hum = _num(entry.get("humidity"))\n        if hum is not None and not (0.0 <= hum <= 100.0):\n            hum = None\n\n        pres = _num(entry.get("pressure"))\n        if pres is not None and not (1.0 <= pres <= 1100.0):\n            pres = None\n\n        dewpoint_c = sonde_taupunkt_c(temp, hum) if (temp is not None and hum is not None) else None\n\n        # rdz_ttgo_sonde liefert Roh-RSSI (0..255): dBm = -rssi / 2.0\n        rssi_raw = _num(entry.get("rssi"))\n        rssi_dbm = None\n        if rssi_raw is not None:\n            if 0.0 < rssi_raw <= 300.0:\n                rssi_dbm = round(-rssi_raw / 2.0, 1)\n            elif -160.0 <= rssi_raw < 0.0:\n                rssi_dbm = round(rssi_raw, 1)\n\n        afc_raw = _num(entry.get("afc"))\n        afc_hz = int(round(afc_raw)) if (afc_raw is not None and -50000.0 <= afc_raw <= 50000.0) else None\n\n        batt_raw = _num(entry.get("batt"))\n        batt_v = round(batt_raw, 2) if (batt_raw is not None and 0.5 <= batt_raw <= 15.0) else None\n\n        sats_raw = _num(entry.get("sats"))\n        sats = int(round(sats_raw)) if (sats_raw is not None and 0 <= sats_raw <= 64) else None\n\n        frame_raw = _num(entry.get("frame"))\n        frame_nr = int(round(frame_raw)) if (frame_raw is not None and 0 <= frame_raw <= 1000000000) else None\n\n        # RS41 Kill-Timer: 0 oder 65535 (0xffff) = inaktiv/nicht gesetzt\n        def _kt(v):\n            x = _num(v)\n            if x is None:\n                return None\n            xi = int(round(x))\n            return xi if (1 <= xi < 65535) else None\n\n        count_kt = _kt(entry.get("countKT"))\n        burst_kt_cfg = _kt(entry.get("burstKT"))\n        launch_kt = _kt(entry.get("launchKT"))\n        burst_kt = count_kt if count_kt is not None else burst_kt_cfg\n\n        return {\n            "serial": sid,\n            "typ": subtype,\n            "subtype": subtype,\n            "freq_mhz": freq_mhz,\n            "launchsite_fw": launchsite_fw,\n            "lat": round(lat, 6),\n            "lon": round(lon, 6),\n            "alt": round(alt, 1),\n            "vel_v": vel_v,\n            "vel_known": vel_known,\n            "vel_h": vel_h,\n            "heading": heading,\n            "temp": round(temp, 2) if temp is not None else None,\n            "hum": round(hum, 1) if hum is not None else None,\n            "pres": round(pres, 1) if pres is not None else None,\n            "dewpoint_c": dewpoint_c,\n            "rssi_dbm": rssi_dbm,\n            "afc_hz": afc_hz,\n            "batt_v": batt_v,\n            "sats": sats,\n            "frame_nr": frame_nr,\n            "burst_kt": burst_kt,\n            "count_kt": count_kt,\n            "launch_kt": launch_kt,\n            "t": ts,\n            "source": "decoder_json",\n        }\n    except Exception:\n        return None\n\n\ndef _sonde_ingest_parsed(pkt, now=None, ehs_wind=None, base=None, db_path=None, push_opener=None, count_pkt=True):\n    """Gemeinsamer Ingest-Kern fuer Chasemapper-UDP und T-Beam /decoder.json. Wirft nie."""\n    now = time.time() if now is None else float(now)\n    if not isinstance(pkt, dict):\n        return None\n    pushes = []\n    profil_save = False\n    profil_force = False\n    with _SONDE_LOCK:\n        sid = pkt["serial"]\n        sd = _SONDEN_RAM.get(sid)\n        is_dec = (pkt.get("source") == "decoder_json")\n        if sd is None:\n            st_name, st_tag = _sonde_startort(pkt["lat"], pkt["lon"], pkt["typ"])\n            sd = {\n                "serial": sid, "id": sid, "typ": pkt["typ"], "subtype": pkt.get("subtype") or pkt["typ"],\n                "freq_mhz": pkt["freq_mhz"],\n                "startort": st_name, "tag": st_tag, "max_alt_m": pkt["alt"], "max_alt": pkt["alt"],\n                "status": "Aufstieg" if (pkt.get("vel_known") and pkt["vel_v"] > 1.5) else "Aktiv",\n                "first_ts": pkt["t"], "last_ts": pkt["t"], "letzte_t": pkt["t"],\n                "punkte": [], "nullgrad_m": None, "burst_ts": None, "burst_alt_m": None,\n                "had_ascent": False,\n                "_vv_ref_ts": pkt["t"], "_vv_ref_alt": pkt["alt"],\n                "_vv_ema": pkt["vel_v"] if pkt.get("vel_known") else None,\n                "sent_rings": set(), "end_sent": False,\n                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,\n                "pkt_count": 0, "temp_pkt_count": 0, "wetter_genutzt": 0,\n                "last_temp_c": None, "last_hum_pct": None, "last_pres_hpa": None, "last_dewpoint_c": None,\n                "last_rssi_dbm": None, "max_rssi_dbm": None, "min_pres_hpa": None,\n                "last_afc_hz": None, "last_batt_v": None, "last_sats": None,\n                "burst_kt": None, "frame_nr": None, "launchsite_fw": "",\n                "_last_udp_ts": 0.0,\n            }\n            _SONDEN_RAM[sid] = sd\n        else:\n            if pkt["typ"] and ("SGM" in pkt["typ"].upper() or (is_dec and len(pkt["typ"]) > len(sd.get("typ") or ""))):\n                sd["typ"] = pkt["typ"]\n                if "SGM" in pkt["typ"].upper() and not sd.get("tag"):\n                    sd["tag"] = "[MILITÄR / ÜBUNGSPLATZ]"\n            if pkt.get("subtype"):\n                sd["subtype"] = pkt["subtype"]\n            if pkt["freq_mhz"] is not None:\n                sd["freq_mhz"] = pkt["freq_mhz"]\n            # Wenn /decoder.json direkt nach einem UDP-Paket (< 2.5 s, gleiche Hoehe +-3 m) kommt:\n            # Telemetrie zusammenfuehren ohne doppelte Paketzaehlung\n            if is_dec and (now - float(sd.get("_last_udp_ts") or 0.0)) < 2.5:\n                prev_alt = _num(sd.get("last_alt_m"))\n                if prev_alt is not None and abs(pkt["alt"] - prev_alt) <= 3.0:\n                    count_pkt = False\n            # sonde-auswertung-v1: fehlende Steigrate aus dAlt/dt (2..180 s) mit EMA berechnen\n            if not pkt.get("vel_known"):\n                ref_ts = _num(sd.get("_vv_ref_ts"))\n                ref_alt = _num(sd.get("_vv_ref_alt"))\n                if ref_ts is None or ref_alt is None:\n                    sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                else:\n                    dt = pkt["t"] - ref_ts\n                    if 2.0 <= dt <= 180.0:\n                        raw_vv = max(-60.0, min(25.0, (pkt["alt"] - ref_alt) / dt))\n                        prev_ema = _num(sd.get("_vv_ema"))\n                        ema = raw_vv if prev_ema is None else (0.45 * raw_vv + 0.55 * prev_ema)\n                        sd["_vv_ema"] = ema\n                        sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                        pkt["vel_v"] = round(ema, 2)\n                        pkt["vel_known"] = True\n                    elif 0.0 <= dt < 2.0:\n                        prev_ema = _num(sd.get("_vv_ema"))\n                        if prev_ema is not None:\n                            pkt["vel_v"] = round(prev_ema, 2)\n                            pkt["vel_known"] = True\n                    else:\n                        sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                        if dt > 180.0:\n                            sd["_vv_ema"] = None\n            else:\n                sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                sd["_vv_ema"] = pkt["vel_v"]\n\n        if not is_dec:\n            sd["_last_udp_ts"] = now\n\n        sd["last_lat"], sd["last_lon"], sd["last_alt_m"] = pkt["lat"], pkt["lon"], pkt["alt"]\n        sd["last_vel_v"], sd["last_vel_h"], sd["last_heading"] = pkt["vel_v"], pkt["vel_h"], pkt["heading"]\n        sd["last_ts"], sd["letzte_t"] = max(float(sd.get("last_ts") or 0.0), pkt["t"]), max(float(sd.get("letzte_t") or 0.0), pkt["t"])\n\n        # Voll-Telemetrie-Felder nachfuehren (vorhandene Werte nie mit None ueberschreiben)\n        if pkt.get("temp") is not None:\n            sd["last_temp_c"] = pkt["temp"]\n        if pkt.get("hum") is not None:\n            sd["last_hum_pct"] = pkt["hum"]\n        if pkt.get("pres") is not None:\n            sd["last_pres_hpa"] = pkt["pres"]\n            old_mp = _num(sd.get("min_pres_hpa"))\n            sd["min_pres_hpa"] = pkt["pres"] if old_mp is None else min(old_mp, pkt["pres"])\n        dp = pkt.get("dewpoint_c")\n        if dp is None and sd.get("last_temp_c") is not None and sd.get("last_hum_pct") is not None:\n            dp = sonde_taupunkt_c(sd["last_temp_c"], sd["last_hum_pct"])\n            pkt["dewpoint_c"] = dp\n        if dp is not None:\n            sd["last_dewpoint_c"] = dp\n        if pkt.get("rssi_dbm") is not None:\n            sd["last_rssi_dbm"] = pkt["rssi_dbm"]\n            old_mr = _num(sd.get("max_rssi_dbm"))\n            sd["max_rssi_dbm"] = pkt["rssi_dbm"] if old_mr is None else max(old_mr, pkt["rssi_dbm"])\n        if pkt.get("afc_hz") is not None:\n            sd["last_afc_hz"] = pkt["afc_hz"]\n        if pkt.get("batt_v") is not None:\n            sd["last_batt_v"] = pkt["batt_v"]\n        if pkt.get("sats") is not None:\n            sd["last_sats"] = pkt["sats"]\n        if pkt.get("burst_kt") is not None:\n            sd["burst_kt"] = pkt["burst_kt"]\n        if pkt.get("frame_nr") is not None:\n            sd["frame_nr"] = pkt["frame_nr"]\n        if pkt.get("launchsite_fw"):\n            sd["launchsite_fw"] = pkt["launchsite_fw"]\n\n        snap_pkt = {\n            "t": pkt["t"], "serial": sid, "typ": sd.get("typ") or pkt.get("typ") or "",\n            "alt": pkt.get("alt"), "vel_v": pkt.get("vel_v") if pkt.get("vel_known") else None,\n            "vel_known": bool(pkt.get("vel_known")),\n            "temp": pkt.get("temp"), "hum": pkt.get("hum"), "pres": pkt.get("pres"),\n            "rssi_dbm": pkt.get("rssi_dbm"),\n        }\n        rx = list(sd.get("rx_pkts") or [])\n        rx.append(snap_pkt)\n        sd["rx_pkts"] = rx[-3:]\n        if pkt.get("temp") is not None:\n            sd["hat_temp"] = 1\n        elif sd.get("hat_temp") is None:\n            sd["hat_temp"] = 0\n        if count_pkt and sd.get("pkt_count") is not None:\n            sd["pkt_count"] = int(sd["pkt_count"]) + 1\n            if sd.get("temp_pkt_count") is None:\n                sd["temp_pkt_count"] = 0\n            if pkt.get("temp") is not None:\n                sd["temp_pkt_count"] = int(sd["temp_pkt_count"]) + 1\n            if sd.get("wetter_genutzt") is None:\n                sd["wetter_genutzt"] = 0\n        elif (not count_pkt) and pkt.get("temp") is not None and sd.get("temp_pkt_count") is not None:\n            sd["temp_pkt_count"] = int(sd["temp_pkt_count"]) + 1\n        if pkt["alt"] > (sd.get("max_alt_m") or 0.0):\n            sd["max_alt_m"] = pkt["alt"]\n            sd["max_alt"] = pkt["alt"]\n        dkm, brg = _peilung(HOME_LAT, HOME_LON, pkt["lat"], pkt["lon"])\n        sd["dist_km"], sd["bearing_deg"] = round(dkm, 1), round(brg, 0)\n\n        # Aufstieg: Profil + Nullgradgrenze (nur bei bekannter Steigrate > 1.5 m/s)\n        if pkt.get("vel_known") and pkt["vel_v"] > 1.5:\n            sd["status"] = "Aufstieg"\n            sd["had_ascent"] = True\n            sd["punkte"].append({\n                "t": pkt["t"], "alt": pkt["alt"], "lat": pkt["lat"], "lon": pkt["lon"],\n                "temp": pkt["temp"], "hum": pkt["hum"], "pres": pkt["pres"],\n                "dewpoint_c": pkt.get("dewpoint_c"), "rssi_dbm": pkt.get("rssi_dbm"),\n                "vel_h": pkt["vel_h"], "heading": pkt["heading"],\n            })\n            if len(sd["punkte"]) > SONDE_MAX_PUNKTE:\n                sd["punkte"] = sd["punkte"][-SONDE_MAX_PUNKTE:]\n            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])\n            profil_save = True\n        elif pkt.get("vel_known") and pkt["vel_v"] < -1.0:\n            # Abstieg / Burst (nicht ins Aufstiegsprofil mischen)\n            if sd.get("burst_ts") is None:\n                sd["burst_ts"] = pkt["t"]\n                if sd.get("had_ascent") and sd.get("max_alt_m"):\n                    sd["burst_alt_m"] = sd["max_alt_m"]\n                profil_save = True\n                profil_force = True\n            sd["status"] = "Abstieg"\n            lp = _sonde_landeprognose(sd, ehs_wind=ehs_wind)\n            if lp:\n                sd["land_lat"], sd["land_lon"] = lp["lat"], lp["lon"]\n                sd["land_dist_km"], sd["land_bearing"], sd["land_eta_s"] = lp["dist_km"], lp["bearing"], lp["eta_s"]\n                # 5-Stufen-Ringe (40 / 30 / 20 / 10 / 5 km): bei Sprung nur innerster neuer Ring\n                erreicht = [r for r in SONDE_RINGS_KM if lp["dist_km"] <= r]\n                neu = [r for r in erreicht if r not in sd["sent_rings"]]\n                if neu:\n                    inner = min(neu)\n                    for r in erreicht:\n                        sd["sent_rings"].add(r)\n                    eta_m = max(1, int(round(lp["eta_s"] / 60.0)))\n                    url = _sonde_osm_url(lp["lat"], lp["lon"])\n                    txt = "🎈 %s <=%d km (%.1f km %s, %d m, ~%d Min.): %.5f, %.5f %s" % (\n                        sid, inner, lp["dist_km"], _sonde_dir_txt(lp["bearing"]),\n                        int(round(pkt["alt"])), eta_m, lp["lat"], lp["lon"], url,\n                    )\n                    pushes.append(txt)\n            # Bodenannaeherung < 800 m -> einmalige Endposition\n            if pkt["alt"] < SONDE_END_ALT_M and not sd.get("end_sent"):\n                sd["end_sent"] = True\n                sd["status"] = "Gelandet"\n                profil_save = True\n                profil_force = True\n                ela = sd["land_lat"] if sd.get("land_lat") is not None else pkt["lat"]\n                elo = sd["land_lon"] if sd.get("land_lon") is not None else pkt["lon"]\n                edk, ebr = _peilung(HOME_LAT, HOME_LON, ela, elo)\n                url = _sonde_osm_url(ela, elo)\n                pushes.append("📍 Sonden-Endposition %s (%.1f km %s, %d m): %.5f, %.5f %s" % (\n                    sid, edk, _sonde_dir_txt(ebr), int(round(pkt["alt"])), ela, elo, url))\n        snap = dict(sd)\n    _sonde_db_speichern(snap, db_path=db_path, now=now)\n    try:\n        import sonde_page as _sp_wm\n        _sp_wm.ingest_sonde_packet(pkt, snap=snap, db_path=db_path, now=now)\n    except Exception:\n        pass\n    if profil_save:\n        sonde_profil_speichern(snap, db_path=db_path, now=now, force=profil_force)\n        _sonde_wetter_json_schreiben(snap, base=base, now=now, force=profil_force)\n    for txt in pushes:\n        _sonde_pushover(txt, base=base, db_path=db_path, now=now, opener=push_opener)\n    return snap\n\n\ndef sonde_ingest_udp(raw, now=None, ehs_wind=None, base=None, db_path=None, push_opener=None):\n    """Verarbeitet ein UDP-Paket (Chasemapper/rdz_ttgo_sonde): GPS-Schutz, Multi-Sonden, Startort,\n    Aufstiegs-Profil, 5-Stufen-Landeprognose (40/30/20/10/5 km), Pushover (src_sonde, kein Mesh), DB. Wirft nie."""\n    now = time.time() if now is None else float(now)\n    pkt = _sonde_parse_packet(raw, now)\n    if pkt is None:\n        return None\n    return _sonde_ingest_parsed(pkt, now=now, ehs_wind=ehs_wind, base=base, db_path=db_path, push_opener=push_opener, count_pkt=True)\n\n\ndef sonde_ingest_decoder(payload, now=None, ehs_wind=None, base=None, db_path=None, push_opener=None):\n    """Verarbeitet eine komplette /decoder.json-Antwort des T-Beam (Multi-Sonden, Duplikat-Schutz je Frame).\n    -> Liste der uebernommenen Sonden-Snapshots. Wirft nie."""\n    now = time.time() if now is None else float(now)\n    out = []\n    try:\n        if isinstance(payload, (bytes, bytearray)):\n            payload = payload.decode("utf-8", errors="replace")\n        if isinstance(payload, str):\n            payload = json.loads(payload)\n        if not isinstance(payload, dict):\n            return out\n        entries = payload.get("entries")\n        if not isinstance(entries, list):\n            return out\n        for entry in entries:\n            pkt = sonde_parse_decoder_entry(entry, now=now)\n            if pkt is None:\n                continue\n            sid = pkt["serial"]\n            sig = (pkt.get("frame_nr"), pkt.get("alt"), pkt.get("temp"), pkt.get("hum"), pkt.get("pres"))\n            with _TBEAM_DEC_LOCK:\n                prev_sig = _TBEAM_DEC["last_frames"].get(sid)\n                if prev_sig is not None and prev_sig == sig:\n                    continue\n                _TBEAM_DEC["last_frames"][sid] = sig\n                if len(_TBEAM_DEC["last_frames"]) > 64:\n                    _TBEAM_DEC["last_frames"].pop(next(iter(_TBEAM_DEC["last_frames"])))\n                _TBEAM_DEC["entries_seen"] = int(_TBEAM_DEC.get("entries_seen") or 0) + 1\n            snap = _sonde_ingest_parsed(pkt, now=now, ehs_wind=ehs_wind, base=base, db_path=db_path, push_opener=push_opener, count_pkt=True)\n            if snap is not None:\n                out.append(snap)\n    except Exception:\n        pass\n    return out'),
    ('def tbeam_start(base=None):\n    """Startet den Check-Thread genau einmal (erster Check sofort). TBEAM_HOST leer -> aus. -> host oder \'\'. Wirft nie."""\n    try:\n        with _TBEAM_LOCK:\n            th = _TBEAM.get("thread")\n            if th is not None and th.is_alive():\n                return _TBEAM.get("host") or ""\n            host, port = _tbeam_cfg(base)\n            _TBEAM["host"], _TBEAM["port"] = host, port\n            if not host:\n                _TBEAM["state"] = "aus"\n                return ""\n            th = threading.Thread(target=_tbeam_loop, name="tbeam-health", daemon=True)\n            _TBEAM["thread"] = th\n        th.start()\n        return host\n    except Exception:\n        return ""', '# ------------------------------------------------------------------ sonde-telemetrie-v2: T-Beam /decoder.json Poller (stdlib)\nTBEAM_DECODER_TAKT_S = 8\nTBEAM_DECODER_TIMEOUT_S = 2.5\n_TBEAM_DEC = {\n    "running": False, "url": "", "last_ok_ts": None, "last_err": "",\n    "polls_ok": 0, "polls_err": 0, "entries_seen": 0, "thread": None,\n    "last_frames": {}, "base": BASIS,\n}\n_TBEAM_DEC_LOCK = threading.Lock()\n\n\ndef _tbeam_decoder_url(base=None, host=None, port=None):\n    """-> http://<host>[:<port>]/decoder.json oder \'\' wenn TBEAM_HOST leer. Wirft nie."""\n    try:\n        h, p = _tbeam_cfg(base)\n        if host is not None:\n            h = str(host).strip()\n        if port is not None:\n            p = int(port)\n        if not h:\n            return ""\n        return ("http://%s/decoder.json" % h) if int(p) == 80 else ("http://%s:%d/decoder.json" % (h, int(p)))\n    except Exception:\n        return ""\n\n\ndef tbeam_decoder_poll_once(host=None, port=None, now=None, base=None, db_path=None, opener=None):\n    """Fragt einmalig /decoder.json vom T-Beam ab (urllib.request, Timeout 2.5 s) und speist aktive Sonden ein.\n    Offline/Timeout bleibt lautlos und beeinflusst die Haupt-Lage niemals. -> Liste der Snapshots. Wirft nie."""\n    now = time.time() if now is None else float(now)\n    try:\n        b = base or _TBEAM_DEC.get("base") or _SONDE_UDP.get("base") or BASIS\n        url = _tbeam_decoder_url(base=b, host=host, port=port)\n        if not url:\n            return []\n        with _TBEAM_DEC_LOCK:\n            _TBEAM_DEC["url"] = url\n        if opener is not None:\n            raw = opener(url, TBEAM_DECODER_TIMEOUT_S)\n        else:\n            import urllib.request as _ur\n            req = _ur.Request(url, headers={"Accept": "application/json", "User-Agent": "prepper-dashboard/v2"})\n            with _ur.urlopen(req, timeout=TBEAM_DECODER_TIMEOUT_S) as resp:\n                raw = resp.read(262144)\n        snaps = sonde_ingest_decoder(raw, now=now, base=b, db_path=db_path)\n        with _TBEAM_DEC_LOCK:\n            _TBEAM_DEC["last_ok_ts"] = now\n            _TBEAM_DEC["last_err"] = ""\n            _TBEAM_DEC["polls_ok"] = int(_TBEAM_DEC.get("polls_ok") or 0) + 1\n        return snaps\n    except Exception as exc:\n        try:\n            with _TBEAM_DEC_LOCK:\n                _TBEAM_DEC["polls_err"] = int(_TBEAM_DEC.get("polls_err") or 0) + 1\n                _TBEAM_DEC["last_err"] = type(exc).__name__\n        except Exception:\n            pass\n        return []\n\n\ndef tbeam_decoder_status():\n    """Kompakter Status des /decoder.json-Pollers (ohne Thread-Objekt). Wirft nie."""\n    try:\n        with _TBEAM_DEC_LOCK:\n            d = {k: v for k, v in _TBEAM_DEC.items() if k not in ("thread", "last_frames")}\n        d["zeit"] = zeit_txt(d["last_ok_ts"])[-5:] if d.get("last_ok_ts") else ""\n        return d\n    except Exception:\n        return {"running": False}\n\n\ndef _tbeam_decoder_loop(base):\n    with _TBEAM_DEC_LOCK:\n        _TBEAM_DEC["running"] = True\n        _TBEAM_DEC["base"] = base or BASIS\n    while True:\n        try:\n            tbeam_decoder_poll_once(base=base)\n        except Exception:\n            pass\n        time.sleep(TBEAM_DECODER_TAKT_S)\n\n\ndef tbeam_decoder_start(base=None):\n    """Startet den /decoder.json-Poller genau einmal als Daemon-Thread. Wirft nie."""\n    try:\n        if os.environ.get("TBEAM_DECODER_NO_THREAD") == "1" or os.environ.get("SONDE_UDP_NO_THREAD") == "1":\n            return ""\n        b = base or _SONDE_UDP.get("base") or BASIS\n        url = _tbeam_decoder_url(base=b)\n        if not url:\n            return ""\n        with _TBEAM_DEC_LOCK:\n            th = _TBEAM_DEC.get("thread")\n            if th is not None and th.is_alive():\n                return _TBEAM_DEC.get("url") or url\n            _TBEAM_DEC["url"] = url\n            _TBEAM_DEC["base"] = b\n            th = threading.Thread(target=_tbeam_decoder_loop, args=(b,), name="tbeam-decoder", daemon=True)\n            _TBEAM_DEC["thread"] = th\n        th.start()\n        return url\n    except Exception:\n        return ""\n\n\ndef tbeam_start(base=None):\n    """Startet den Check-Thread und den /decoder.json-Poller genau einmal. TBEAM_HOST leer -> aus. -> host oder \'\'. Wirft nie."""\n    try:\n        with _TBEAM_LOCK:\n            th = _TBEAM.get("thread")\n            if th is not None and th.is_alive():\n                host_cur = _TBEAM.get("host") or ""\n                if host_cur:\n                    tbeam_decoder_start(base)\n                return host_cur\n            host, port = _tbeam_cfg(base)\n            _TBEAM["host"], _TBEAM["port"] = host, port\n            if not host:\n                _TBEAM["state"] = "aus"\n                return ""\n            th = threading.Thread(target=_tbeam_loop, name="tbeam-health", daemon=True)\n            _TBEAM["thread"] = th\n        th.start()\n        tbeam_decoder_start(base)\n        return host\n    except Exception:\n        return ""'),
    ('                pp = _num(p.get("p")) if p.get("p") is not None else _num(p.get("pressure_hpa"))', '                pp = _num(p.get("pres")) if p.get("pres") is not None else (_num(p.get("p")) if p.get("p") is not None else (_num(p.get("pressure_hpa")) if p.get("pressure_hpa") is not None else _num(p.get("pres_hpa"))))'),
    ('            cand = {\n                "sid": str(sid), "t": ts, "n_punkte": len(pts),\n                "nullgrad_m": ng, "sf_m": sf_m, "sf_modus": sf_modus,\n                "alter_gewicht": round(sonde_alter_gewicht(now - ts), 3),\n                "inversion": inv, "hat_temp": len(tpts) >= 2,\n                "wind_dir": w_dir, "wind_kmh": w_kmh,\n            }', '            atmo = sonde_atmosphaere_auswerten(pts, now=now)\n            cand = {\n                "sid": str(sid), "t": ts, "n_punkte": len(pts),\n                "nullgrad_m": ng, "sf_m": sf_m, "sf_modus": sf_modus,\n                "alter_gewicht": round(sonde_alter_gewicht(now - ts), 3),\n                "inversion": inv, "hat_temp": len(tpts) >= 2,\n                "wind_dir": w_dir, "wind_kmh": w_kmh,\n                "atmosphaere": atmo,\n                "taupunkt_c": atmo.get("taupunkt_c"),\n                "spread_c": atmo.get("spread_c"),\n                "lcl_m": atmo.get("lcl_m"),\n                "vereisung": atmo.get("vereisung"),\n                "vereisung_text": atmo.get("vereisung_text"),\n                "wolkenschichten": atmo.get("wolkenschichten"),\n                "tropopause": atmo.get("tropopause"),\n                "druckflaechen": atmo.get("druckflaechen"),\n            }'),
    ('                        "land_eta_min": max(1, int(round(sd["land_eta_s"] / 60.0))) if sd.get("land_eta_s") else None,\n                        "zeit": zeit_txt(sd["last_ts"]) if sd.get("last_ts") else "–",\n                    })\n        port = int(_SONDE_UDP.get("port") or _sonde_read_udp_port(_SONDE_UDP.get("base")))\n        tb = _tbeam_text(len(aktive), port)\n        t_st = tbeam_status()\n        if t_st.get("state") == "offline":\n            st_txt = "T-Beam nicht erreichbar (seit %s)" % (t_st.get("offline_since") or "–")\n        elif aktive:\n            st_txt = "%d Sonde%s aktiv · UDP %d" % (len(aktive), "" if len(aktive) == 1 else "n", port)\n        else:\n            st_txt = "0 Sonden aktiv · UDP %d" % port if port else "UDP deaktiviert"\n        return {\n            "port": port, "aktiv": bool(_SONDE_UDP.get("running")), "tbeam": t_st, "tbeam_qc": tb[0] if tb else "Standby",\n            "status": st_txt, "aktive": aktive, "verlauf_12h": sonde_verlauf_12h(db_path=db_path, now=now),\n            "zuletzt": sonde_zuletzt(db_path=db_path, now=now),\n        }', '                        "land_eta_min": max(1, int(round(sd["land_eta_s"] / 60.0))) if sd.get("land_eta_s") else None,\n                        "temp_c": sd.get("last_temp_c"), "hum_pct": sd.get("last_hum_pct"),\n                        "pres_hpa": sd.get("last_pres_hpa"), "dewpoint_c": sd.get("last_dewpoint_c"),\n                        "rssi_dbm": sd.get("last_rssi_dbm"), "subtype": sd.get("subtype") or sd.get("typ") or "",\n                        "batt_v": sd.get("last_batt_v"), "sats": sd.get("last_sats"), "burst_kt": sd.get("burst_kt"),\n                        "zeit": zeit_txt(sd["last_ts"]) if sd.get("last_ts") else "–",\n                    })\n        port = int(_SONDE_UDP.get("port") or _sonde_read_udp_port(_SONDE_UDP.get("base")))\n        tb = _tbeam_text(len(aktive), port)\n        t_st = tbeam_status()\n        if t_st.get("state") == "offline":\n            st_txt = "T-Beam nicht erreichbar (seit %s)" % (t_st.get("offline_since") or "–")\n        elif aktive:\n            st_txt = "%d Sonde%s aktiv · UDP %d" % (len(aktive), "" if len(aktive) == 1 else "n", port)\n        else:\n            st_txt = "0 Sonden aktiv · UDP %d" % port if port else "UDP deaktiviert"\n        return {\n            "port": port, "aktiv": bool(_SONDE_UDP.get("running")), "tbeam": t_st, "tbeam_qc": tb[0] if tb else "Standby",\n            "decoder": tbeam_decoder_status(),\n            "status": st_txt, "aktive": aktive, "verlauf_12h": sonde_verlauf_12h(db_path=db_path, now=now),\n            "zuletzt": sonde_zuletzt(db_path=db_path, now=now),\n        }'),
    ('        out = {"sid": sid, "t": t_last, "alter_s": max(0.0, now - t_last), "dist_km": _dist_km, "nullgrad_m": _hp_nullgrad(tpts),\n               "n_punkte": len(gut), "schichten": {}}', '        _atmo_hp = sonde_atmosphaere_auswerten([_p for _a, _t, _p in gut], now=now)\n        out = {"sid": sid, "t": t_last, "alter_s": max(0.0, now - t_last), "dist_km": _dist_km, "nullgrad_m": _hp_nullgrad(tpts),\n               "n_punkte": len(gut), "atmosphaere": _atmo_hp, "schichten": {}}')
)

NEW_SP_B64 = """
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
2iaHBFOzJLSbWMEsj46lNF/MLQTRm3Bro9/vL/S48vmf6vPDPvryJk7fEM4wuQdQ6VuQOxXRHBiK+AgqX5Mic+hkiWbPbxF02jrC
uyo49HNv7OvPENA691O/LgK/rFNMcKawehaOLqLWjwkauSl7C6nGZRFkHDFNr0ynIcxnqVBRYv19LdBMVa6RWXjPlviioh6Ly5Df
NIxU8oQvG+dmBkD5fU9DC3HCfBlwTb1w1EjeEbo9KO6WBQmZ1OFw5FtDFeF16B7ryhGbRwbmqeJCC81zHeZpBbSIk7MANgs85ACt
xdiBDUhndzC3enx4KDCd+7pJpbF3NZIYSG2/26nTpTKXB2h9L5wb0IOjlIx/lPehOL1M2oxam977OB01PUIr0eIRksQszy7STCNG
wxTrP4d7gN/omn2x32OXt/a7uGZf6Da4zlv76q7Zl7qxrXhrX8E92GInrrq39v/mmn011+wrxLKVWl/BQLWAV87AtnhVSXwg+Fxe
J0b9NLuG7vfZi44G2+zcgjmZlVvhPJH95Ridc/FJxtHUam/KsMEma6HaoSvT9ROUcoV/rUaEroSDro8F7Q4EXTlN9ZMBcKNZ/xLa
IkWkLW5A37bYQNDJgZQ28rPe1rkpbkASeuEQ8gY64HBEPq17WGcFr9Aihtwy5x2bXQpLi74bmFTRlA4ra/Ld8AXTVY4bpJKSORtZ
XJuzZ+V0hI9XuRyR7Fr4HHFD0vi2ckVi8+9anyT2Tb39LA9r1bjiYOYAaBjInvz1uWUr/2FbCFDP3IBEswhrFNFzQQFsUAdsyWCw
mvud4QqQ6wYs7yn2+LJU1xB7bImKJDVv3e75Imi0Y7KCPVmb9kmWaEevkbviAph8a2UANmvxRPsuK7SllgJbssLijK9rnoqLmxLx
Rw1YzTMogd4W5GiE4OnuGMkaumrn1dzixTMAqPGIXhAYOz5bk53zpX5DDZ0wVSKPLuq2mdJ6Whqf616tMyE9zC6VpNUtIwRT0lY9
TfDIt1Rsm1EEj1hLSTsySV/zvd2FAHUm0HskISxc9r1HC5aBDA9LnK6zkMK1SE0bXUniuozD8noLoejSCiu/IWFZgZs2NhdCElIQ
Kys5rZlcz20tyYkV31ELn0Qolrq7sB+aF6ENxUtQqmJ7QmcxgV0ytG32FHVdlpz26SJApDWoUFC7i/E4OgRsY/FMFgZ8sk1tsM0K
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
vj1/14MemixQ+KlW9h9M9JtBJe0BAA==
"""

ENDPOINTS = ["/", "/sonde", "/wetter", "/api/sonde/full", "/api/sonde/tbeam_history"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _decode_sp():
    raw = gzip.decompress(base64.b64decode("".join(NEW_SP_B64.split())))
    if _sha(raw) != NEW_SP_SHA:
        raise RuntimeError("Eingebettete sonde_page.py Pruefsumme stimmt nicht")
    return raw


def _patch_wm(cur_bytes):
    text = cur_bytes.decode("utf-8")
    for idx, (old, new) in enumerate(WM_REPLACES, 1):
        cnt = text.count(old)
        if cnt != 1:
            raise ValueError("wetter_mos.py Anker %d nicht eindeutig (count=%d)" % (idx, cnt))
        text = text.replace(old, new, 1)
    out = text.encode("utf-8")
    if _sha(out) != NEW_WM_SHA:
        raise ValueError("wetter_mos.py Ziel-Hash weicht ab: %s" % _sha(out)[:16])
    return out


def plan_files(wm_cur, sp_cur):
    """Prueft beide Dateien vor jeder Aenderung. Gibt (wm_new_or_None, sp_new_or_None) zurueck oder wirft ValueError (rc 2)."""
    wm_sha = _sha(wm_cur)
    sp_sha = _sha(sp_cur)

    if wm_sha == NEW_WM_SHA:
        wm_plan = None
    elif wm_sha == BASE_WM_SHA:
        wm_plan = _patch_wm(wm_cur)
    else:
        raise ValueError("wetter_mos.py entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
            wm_sha[:16], BASE_WM_SHA[:16], NEW_WM_SHA[:16]))

    if sp_sha == NEW_SP_SHA:
        sp_plan = None
    elif sp_sha == BASE_SP_SHA:
        sp_plan = _decode_sp()
    else:
        raise ValueError("sonde_page.py entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
            sp_sha[:16], BASE_SP_SHA[:16], NEW_SP_SHA[:16]))

    return wm_plan, sp_plan


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _read_port(app_dir):
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            for line in open(cfg, "r", encoding="utf-8", errors="replace"):
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)\b", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535:
                        return p
    except Exception:
        pass
    return 5000


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _journal_lines(service, since_ts):
    try:
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "200"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "").splitlines()
    except Exception:
        return []


def _journal_tracebacks(service, since_ts):
    return sum(1 for ln in _journal_lines(service, since_ts) if "Traceback (most recent call last)" in ln)


def _journal_tail(service, since_ts, lines=10):
    raw = _journal_lines(service, since_ts)
    cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
    return chr(10).join(cleaned[-lines:])


def _wait_and_verify(port):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            if (st_r.stdout or "").strip() in ("failed",):
                return False, "Dienst %s failed" % SERVICE_NAME, {}
        except Exception:
            pass
        try:
            code, body = _http_get(base + "/sonde", timeout=5)
            if code == 200 and 'id="sbLoading"' not in body:
                boot_ok = True
                break
        except Exception:
            pass
        time.sleep(1.5)
    if not boot_ok:
        return False, "Dashboard-Boot-Timeout auf Port %d" % port, {}
    results = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=15)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/sonde":
                if 'id="spProfAtmoBar"' not in body or 'id="spProfDruckWrap"' not in body or 'id="spLiveBody"' not in body:
                    return False, "/sonde ohne neue Telemetrie-Elemente", results
            if ep == "/api/sonde/full":
                try:
                    j = json.loads(body)
                except Exception:
                    return False, "/api/sonde/full kein JSON", results
                if not isinstance(j, dict) or not j.get("ok") or "active_sondes" not in j:
                    return False, "/api/sonde/full ohne active_sondes", results
                an = ((j.get("profile") or {}).get("analysis") or {})
                if "druckflaechen" not in an or "vereisung" not in an:
                    return False, "/api/sonde/full ohne Atmosphaeren-Felder", results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    return True, "OK", results


def _rollback(backup_dir, targets):
    for name, path in targets:
        try:
            bpath = os.path.join(backup_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=False)
        except Exception:
            pass


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        wm_path = os.path.join(app_dir, "wetter_mos.py")
        sp_path = os.path.join(app_dir, "sonde_page.py")
        for p in (wm_path, sp_path):
            if not os.path.isfile(p):
                print("FEHLER: Datei fehlt: %s" % p, file=sys.stderr)
                return 2

        try:
            wm_cur = open(wm_path, "rb").read()
            sp_cur = open(sp_path, "rb").read()
            wm_new, sp_new = plan_files(wm_cur, sp_cur)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        ch_wm = 1 if wm_new is not None else 0
        ch_sp = 1 if sp_new is not None else 0
        if ch_wm == 0 and ch_sp == 0:
            print("OK %s: port=%d, changes=wetter_mos:0,sonde_page:0 (bereits aktuell)" % (PATCH_ID, port))
            return 0

        # Vorab py_compile auf Temp-Dateien
        try:
            with tempfile.TemporaryDirectory(prefix="st2-chk-") as td:
                for name, data in (("wetter_mos.py", wm_new), ("sonde_page.py", sp_new)):
                    if data is None:
                        continue
                    tp = os.path.join(td, name)
                    open(tp, "wb").write(data)
                    r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True)
                    if r.returncode != 0:
                        print("ABBRUCH (py_compile %s): %s" % (name, r.stderr.strip()), file=sys.stderr)
                        return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        targets = []
        if wm_new is not None:
            shutil.copy2(wm_path, os.path.join(backup_dir, "wetter_mos.py"))
            targets.append(("wetter_mos.py", wm_path))
        if sp_new is not None:
            shutil.copy2(sp_path, os.path.join(backup_dir, "sonde_page.py"))
            targets.append(("sonde_page.py", sp_path))

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            if wm_new is not None:
                _atomic_write(wm_path, wm_new, mode=0o644, uid=uid, gid=gid)
            if sp_new is not None:
                _atomic_write(sp_path, sp_new, mode=0o644, uid=uid, gid=gid)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1

        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=wetter_mos:%d,sonde_page:%d, backup=%s" % (
                PATCH_ID, port, ch_wm, ch_sp, backup_dir))
            return 0

        try:
            rr = subprocess.run(["systemctl", "restart", SERVICE_NAME], capture_output=True, text=True, timeout=45)
            if rr.returncode != 0:
                print("FEHLER systemctl restart: %s" % (rr.stderr or rr.stdout).strip(), file=sys.stderr)
                tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                if tail:
                    print(tail, file=sys.stderr)
                _rollback(backup_dir, targets)
                return 1
        except Exception as exc:
            print("FEHLER systemctl restart: %s" % exc, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1

        ok, msg, results = _wait_and_verify(port)
        tb = _journal_tracebacks(SERVICE_NAME, since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1

        st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
        svc_st = (st_r.stdout or "").strip() or "active"
        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=wetter_mos:%d,sonde_page:%d, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, svc_st, http_txt, tb, ch_wm, ch_sp, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
