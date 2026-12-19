#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonden-upgrade-v2.py (sonde-ui-mos-1)

Folge-Patch nach wetter-radar-1 + sonde-udp-1 + tbeam-health-1.
Aendert NUR wetter_mos.py und wetter_page.py (dashboard.py, pushover_push.py & fullcheck.sh unberuehrt).
1. Kachel-2-Design (wetter_page.py): Wettersonden-Block im 2-Spalten-Raster mit rechtsbuendiger
   Uhrzeit + OK/Offline/Standby-Pill, ohne Doppelung zu T-Beam oben, keine Kachel-in-Kachel.
2. Sonden-Messwerte mit hoechster Prioritaet in MOS-Fusion (Kachel 3, wetter_mos.py):
   frische Sonden (<= 120 Min.) liefern echte 0-Grad-Grenze, Inversion (>= 100 m, >= 1,0 C)
   und Hoehenwind (1.500-5.000 m) fuer Schneefallgrenze/Inversion/360-Grad-Radar.
3. Tippbare OpenStreetMap-Links bei Landeprognose, 12h-Vergleich und Pushover (kompakt <= 180 Zeichen).
4. 'Zuletzt gehoert'-Zeile im Standby aus sonden_log (SQLite WAL).

Aufruf:
  python3 /tmp/apply-sonden-upgrade-v2.py --selftest
  sudo python3 /tmp/apply-sonden-upgrade-v2.py
"""
import argparse
import http.client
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

MARKER = "sonde-ui-mos-1"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
SERVICE = "prepper-dashboard"
CHECK_PATHS = ("/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk")

# =============================================================================
# 1. wetter_mos.py Patches
# =============================================================================
MOS_A_TBEAM_TXT = '''def _tbeam_text(n_aktiv, port):
    """-> (qc, text) fuer Quellenzeile und Sonden-Abschnitt, oder None wenn kein echter Wert (Standby wie bisher)."""
    try:
        t = tbeam_status()
        if t.get("state") == "online":
            if n_aktiv:
                return "OK", "T-Beam online · %d Sonde%s aktiv" % (n_aktiv, "" if n_aktiv == 1 else "n")
            return "OK", "T-Beam online%s · UDP %d bereit" % ((" (%d ms)" % t["rtt_ms"]) if t.get("rtt_ms") is not None else "", port)
        if t.get("state") == "offline":
            return "Offline", "T-Beam nicht erreichbar (seit %s)" % (t.get("offline_since") or "–")
    except Exception:
        pass
    return None'''

MOS_N_TBEAM_TXT = '''# ------------------------------------------------------------------ sonde-ui-mos-1: OSM-Links, Sonden-MOS-Fusion, Zuletzt-gehoert
SONDE_MOS_MAX_S = 120 * 60


def _sonde_osm_url(lat, lon):
    """Tippbarer OpenStreetMap-Koordinatenlink oder '' bei ungueltigen Koordinaten. Wirft nie."""
    try:
        la, lo = _num(lat), _num(lon)
        if None in (la, lo) or (la == 0.0 and lo == 0.0) or not (-90 <= la <= 90 and -180 <= lo <= 180):
            return ""
        return "https://www.openstreetmap.org/?mlat=%.5f&mlon=%.5f#map=14/%.5f/%.5f" % (la, lo, la, lo)
    except Exception:
        return ""


def _sonde_alter_txt(alter_s):
    try:
        a = max(0, int(round(float(alter_s))))
        if a < 60:
            return "gerade eben"
        if a < 3600:
            return "vor %d Min." % max(1, a // 60)
        if a < 48 * 3600:
            return "vor %d h" % max(1, int(round(a / 3600.0)))
        return "vor %d T." % max(1, a // 86400)
    except Exception:
        return ""


def sonde_zuletzt(db_path=None, now=None):
    """Zuletzt empfangene Sonde aus sonden_log (auch > 12 h, Fallback RAM) fuer Standby-Zeile. Wirft nie."""
    now = time.time() if now is None else float(now)
    path = db_path or _S.get("db")
    try:
        if path and os.path.isfile(path):
            con = _con(path)
            try:
                r = con.execute(
                    "SELECT serial, typ, startort, max_alt_m, last_ts, land_lat, land_lon, last_lat, last_lon "
                    "FROM sonden_log ORDER BY last_ts DESC LIMIT 1"
                ).fetchone()
            finally:
                con.close()
            if r and r[0]:
                la = r[5] if r[5] is not None else r[7]
                lo = r[6] if r[6] is not None else r[8]
                return {
                    "serial": r[0], "typ": r[1] or "RS41", "startort": r[2] or "Unbekannt",
                    "max_alt_m": int(round(r[3])) if r[3] is not None else None,
                    "last_ts": r[4], "alter_txt": _sonde_alter_txt(now - float(r[4])) if r[4] else "",
                    "osm_url": _sonde_osm_url(la, lo),
                }
    except Exception:
        pass
    try:
        with _SONDE_LOCK:
            vals = [x for x in _SONDEN_RAM.values() if x.get("last_ts")]
        if vals:
            sd = max(vals, key=lambda x: float(x.get("last_ts") or 0.0))
            la = sd.get("land_lat") if sd.get("land_lat") is not None else sd.get("last_lat")
            lo = sd.get("land_lon") if sd.get("land_lon") is not None else sd.get("last_lon")
            return {
                "serial": sd["serial"], "typ": sd.get("typ") or "RS41", "startort": sd.get("startort") or "Unbekannt",
                "max_alt_m": int(round(sd["max_alt_m"])) if sd.get("max_alt_m") is not None else None,
                "last_ts": sd["last_ts"], "alter_txt": _sonde_alter_txt(now - float(sd["last_ts"])),
                "osm_url": _sonde_osm_url(la, lo),
            }
    except Exception:
        pass
    return None


def sonde_profil_auswerten(sonden, now=None):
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
        return None


def _tbeam_text(n_aktiv, port):
    """-> (qc, text) fuer Quellenzeile oben (knapp, ohne Doppelung zum Sonden-Block unten), oder None wenn Standby."""
    try:
        t = tbeam_status()
        if t.get("state") == "online":
            if n_aktiv:
                return "OK", "%d Sonde%s aktiv" % (n_aktiv, "" if n_aktiv == 1 else "n")
            return "OK", "online · %d ms" % t["rtt_ms"] if t.get("rtt_ms") is not None else "online"
        if t.get("state") == "offline":
            return "Offline", "nicht erreichbar (seit %s)" % (t.get("offline_since") or "–")
    except Exception:
        pass
    return None'''

MOS_A_PUSH_RING = '''                    tag_s = (" " + sd["tag"]) if sd.get("tag") else ""
                    txt = "🎈 Sonde %s%s Zielraum <=%d km: Landung %.5f, %.5f (%.1f km %s, aktuell %d m, ETA ~%d Min.)" % (
                        sid, tag_s, inner, lp["lat"], lp["lon"], lp["dist_km"], _sonde_dir_txt(lp["bearing"]),
                        int(round(pkt["alt"])), eta_m,
                    )
                    pushes.append(txt)'''

MOS_N_PUSH_RING = '''                    url = _sonde_osm_url(lp["lat"], lp["lon"])
                    txt = "🎈 %s <=%d km (%.1f km %s, %d m, ~%d Min.): %.5f, %.5f %s" % (
                        sid, inner, lp["dist_km"], _sonde_dir_txt(lp["bearing"]),
                        int(round(pkt["alt"])), eta_m, lp["lat"], lp["lon"], url,
                    )
                    pushes.append(txt)'''

MOS_A_PUSH_END1 = '''                ltxt = (" · Prognose %.5f, %.5f" % (sd["land_lat"], sd["land_lon"])) if sd.get("land_lat") is not None else ""
                pushes.append("📍 Sonden-Endposition %s: letzte GPS %.5f, %.5f (%d m)%s" % (
                    sid, pkt["lat"], pkt["lon"], int(round(pkt["alt"])), ltxt))'''

MOS_N_PUSH_END1 = '''                ela = sd["land_lat"] if sd.get("land_lat") is not None else pkt["lat"]
                elo = sd["land_lon"] if sd.get("land_lon") is not None else pkt["lon"]
                edk, ebr = _peilung(HOME_LAT, HOME_LON, ela, elo)
                url = _sonde_osm_url(ela, elo)
                pushes.append("📍 Sonden-Endposition %s (%.1f km %s, %d m): %.5f, %.5f %s" % (
                    sid, edk, _sonde_dir_txt(ebr), int(round(pkt["alt"])), ela, elo, url))'''

MOS_A_PUSH_END2 = '''                ltxt = (" · Prognose %.5f, %.5f" % (sd["land_lat"], sd["land_lon"])) if sd.get("land_lat") is not None else ""
                pushes.append("📍 Sonden-Endposition %s: letzte GPS %.5f, %.5f (%d m)%s" % (
                    sid, float(sd.get("last_lat") or 0.0), float(sd.get("last_lon") or 0.0),
                    int(round(float(sd.get("last_alt_m") or 0.0))), ltxt))'''

MOS_N_PUSH_END2 = '''                ela = sd["land_lat"] if sd.get("land_lat") is not None else float(sd.get("last_lat") or 0.0)
                elo = sd["land_lon"] if sd.get("land_lon") is not None else float(sd.get("last_lon") or 0.0)
                edk, ebr = _peilung(HOME_LAT, HOME_LON, ela, elo)
                url = _sonde_osm_url(ela, elo)
                pushes.append("📍 Sonden-Endposition %s (%.1f km %s, %d m): %.5f, %.5f %s" % (
                    sid, edk, _sonde_dir_txt(ebr), int(round(float(sd.get("last_alt_m") or 0.0))), ela, elo, url))'''

MOS_A_VERLAUF = '''                rows = con.execute(
                    "SELECT serial, typ, freq_mhz, startort, tag, max_alt_m, status, dist_km, bearing_deg, "
                    "land_dist_km, last_ts FROM sonden_log WHERE last_ts >= ? ORDER BY last_ts DESC LIMIT 20",
                    (now - 12 * 3600,),
                ).fetchall()
            finally:
                con.close()
            for r in rows or []:
                out.append({
                    "serial": r[0], "typ": r[1] or "", "freq_mhz": r[2],
                    "startort": r[3] or "Unbekannt", "tag": r[4] or "",
                    "max_alt_m": int(round(r[5])) if r[5] is not None else None,
                    "status": r[6] or "", "dist_km": round(r[7], 1) if r[7] is not None else None,
                    "richtung": _sonde_dir_txt(r[8]) if r[8] is not None else "–",
                    "land_km": round(r[9], 1) if r[9] is not None else None,
                    "zeit": zeit_txt(r[10]) if r[10] else "–",
                })'''

MOS_N_VERLAUF = '''                rows = con.execute(
                    "SELECT serial, typ, freq_mhz, startort, tag, max_alt_m, status, dist_km, bearing_deg, "
                    "land_dist_km, last_ts, land_lat, land_lon, last_lat, last_lon FROM sonden_log WHERE last_ts >= ? ORDER BY last_ts DESC LIMIT 20",
                    (now - 12 * 3600,),
                ).fetchall()
            finally:
                con.close()
            for r in rows or []:
                ula = r[11] if r[11] is not None else r[13]
                ulo = r[12] if r[12] is not None else r[14]
                out.append({
                    "serial": r[0], "typ": r[1] or "", "freq_mhz": r[2],
                    "startort": r[3] or "Unbekannt", "tag": r[4] or "",
                    "max_alt_m": int(round(r[5])) if r[5] is not None else None,
                    "status": r[6] or "", "dist_km": round(r[7], 1) if r[7] is not None else None,
                    "richtung": _sonde_dir_txt(r[8]) if r[8] is not None else "–",
                    "land_km": round(r[9], 1) if r[9] is not None else None,
                    "zeit": zeit_txt(r[10]) if r[10] else "–",
                    "osm_url": _sonde_osm_url(ula, ulo),
                })'''

MOS_A_UDP_STATUS = '''                        "land_lat": sd.get("land_lat"), "land_lon": sd.get("land_lon"),
                        "land_eta_min": max(1, int(round(sd["land_eta_s"] / 60.0))) if sd.get("land_eta_s") else None,
                        "zeit": zeit_txt(sd["last_ts"]) if sd.get("last_ts") else "–",
                    })
        port = int(_SONDE_UDP.get("port") or _sonde_read_udp_port(_SONDE_UDP.get("base")))
        st_txt = ("%d aktive Sonde%s (UDP %d)" % (len(aktive), "" if len(aktive) == 1 else "n", port)) if aktive else ("Standby · UDP %d bereit" % port if port else "UDP deaktiviert")
        tb = _tbeam_text(len(aktive), port)
        if tb:
            st_txt = tb[1]
        return {
            "port": port, "aktiv": bool(_SONDE_UDP.get("running")), "tbeam": tbeam_status(), "tbeam_qc": tb[0] if tb else "Standby",
            "status": st_txt, "aktive": aktive, "verlauf_12h": sonde_verlauf_12h(db_path=db_path, now=now),
        }'''

MOS_N_UDP_STATUS = '''                        "land_lat": sd.get("land_lat"), "land_lon": sd.get("land_lon"),
                        "land_url": _sonde_osm_url(sd.get("land_lat"), sd.get("land_lon")) or _sonde_osm_url(sd.get("last_lat"), sd.get("last_lon")),
                        "land_eta_min": max(1, int(round(sd["land_eta_s"] / 60.0))) if sd.get("land_eta_s") else None,
                        "zeit": zeit_txt(sd["last_ts"]) if sd.get("last_ts") else "–",
                    })
        port = int(_SONDE_UDP.get("port") or _sonde_read_udp_port(_SONDE_UDP.get("base")))
        tb = _tbeam_text(len(aktive), port)
        t_st = tbeam_status()
        if t_st.get("state") == "offline":
            st_txt = "T-Beam nicht erreichbar (seit %s)" % (t_st.get("offline_since") or "–")
        elif aktive:
            st_txt = "%d Sonde%s aktiv · UDP %d" % (len(aktive), "" if len(aktive) == 1 else "n", port)
        else:
            st_txt = "0 Sonden aktiv · UDP %d" % port if port else "UDP deaktiviert"
        return {
            "port": port, "aktiv": bool(_SONDE_UDP.get("running")), "tbeam": t_st, "tbeam_qc": tb[0] if tb else "Standby",
            "status": st_txt, "aktive": aktive, "verlauf_12h": sonde_verlauf_12h(db_path=db_path, now=now),
            "zuletzt": sonde_zuletzt(db_path=db_path, now=now),
        }'''

MOS_A_PROGNOSE = '''        sf = []
        if ms and ms.get("sf_m") is not None:
            sf.append((ms["sf_m"], ms["t"], "Mode-S EHS"))
        if ac.get("frz_m") is not None:
            sf.append((max(0.0, ac["frz_m"] - SF_ABZUG_M), ac["frz_t"], "ACARS/VDL2"))
        for sid, s in sd.items():
            if s.get("nullgrad_m") is not None:
                sf.append((max(0.0, s["nullgrad_m"] - SF_ABZUG_M), s["letzte_t"], "T-Beam " + sid))
        kf = konfidenz(sf, now)
        if kf["m"] is None:
            z1 = "Schneefallgrenze: keine frischen Funkdaten · Konfidenz niedrig"
            lvl1 = ""
        else:
            ort = " · Schnee bis in den Ort möglich" if kf["m"] <= HOME_ALT_M else ""
            z1 = "Schneefallgrenze %s m ± %s m · %d %% Konfidenz (%s) aus %d Funkquelle%s%s" % (
                _zahl(kf["m"]), _zahl(kf["unsicher"]), kf["prozent"], kf["stufe"], kf["n"], "" if kf["n"] == 1 else "n", ort)
            lvl1 = "gelb" if kf["m"] <= HOME_ALT_M + 100 else ""
        zeilen.append({"key": "schnee", "t": z1, "lvl": lvl1, "konfidenz": kf})
        boden = k2.get("boden_c")
        inv = (ms or {}).get("inversion") or []
        oben_warm = ms is not None and ms.get("tief_oat") is not None and ms["tief_oat"] > 0
        if boden is not None and boden <= 0.5 and (oben_warm or ac.get("ice")) and (inv or ac.get("ice")):
            z2, l2 = "🧊 Eisregen-Gefahr für %s m ü. NN: Boden %s °C, darüber Warmluft%s" % (_zahl(HOME_ALT_M), _zahl(boden, 1), " (ACARS meldet Vereisung)" if ac.get("ice") else ""), "rot"
        elif inv:
            dt = max(_num(x.get("dt")) or 0 for x in inv)
            z2, l2 = "Inversion über %s m ü. NN: +%s °C (%s → %s)" % (_zahl(HOME_ALT_M), _zahl(dt, 1), inv[0].get("unten", ""), inv[0].get("oben", "")), "gelb" if (boden is not None and boden <= 2) else ""
        elif ms is None:
            z2, l2 = "Inversion/Eisregen: keine frischen Mode-S-Daten", ""
        else:
            z2, l2 = "Keine Inversion, kein Eisregen-Signal für %s m ü. NN" % _zahl(HOME_ALT_M), ""
        zeilen.append({"key": "inversion", "t": z2, "lvl": l2})
        rad = sektor_radar(roh.get("ring"), roh.get("adsb_roh"), sd, now)'''

MOS_N_PROGNOSE = '''        sp = sonde_profil_auswerten(sd, now)
        sf = []
        if sp and sp.get("sf_m") is not None:
            sf.append((sp["sf_m"], sp["t"], "Wettersonde " + sp["sid"]))
        if ms and ms.get("sf_m") is not None:
            sf.append((ms["sf_m"], ms["t"], "Mode-S EHS"))
        if ac.get("frz_m") is not None:
            sf.append((max(0.0, ac["frz_m"] - SF_ABZUG_M), ac["frz_t"], "ACARS/VDL2"))
        for sid, s in sd.items():
            if sp and sid == sp["sid"]:
                continue
            if s.get("nullgrad_m") is not None:
                sf.append((max(0.0, s["nullgrad_m"] - SF_ABZUG_M), s.get("letzte_t") or s.get("last_ts") or now, "Wettersonde " + sid))
        kf = konfidenz(sf, now)
        # Frische Wettersonde hat hoechste Prioritaet fuer die Schneefallgrenze und hebt Konfidenz
        if sp and sp.get("sf_m") is not None and kf["m"] is not None:
            kf = dict(kf)
            kf["m"] = int(round(sp["sf_m"]))
            kf["prozent"] = min(98, max(kf["prozent"], 75 if kf["n"] == 1 else 88))
            kf["stufe"] = "hoch" if kf["prozent"] >= 75 else "mittel"
            if not any("Wettersonde" in q for q in kf.get("quellen") or []):
                kf["quellen"] = ["Wettersonde " + sp["sid"]] + list(kf.get("quellen") or [])
        if kf["m"] is None:
            z1 = "Schneefallgrenze: keine frischen Funkdaten · Konfidenz niedrig"
            lvl1 = ""
        else:
            ort = " · Schnee bis in den Ort möglich" if kf["m"] <= HOME_ALT_M else ""
            s_tag = " · Priorität Wettersonde" if (sp and sp.get("sf_m") is not None) else ""
            z1 = "Schneefallgrenze %s m ± %s m · %d %% Konfidenz (%s) aus %d Funkquelle%s%s%s" % (
                _zahl(kf["m"]), _zahl(kf["unsicher"]), kf["prozent"], kf["stufe"], kf["n"], "" if kf["n"] == 1 else "n", s_tag, ort)
            lvl1 = "gelb" if kf["m"] <= HOME_ALT_M + 100 else ""
        zeilen.append({"key": "schnee", "t": z1, "lvl": lvl1, "konfidenz": kf})
        boden = k2.get("boden_c")
        inv = (sp["inversion"] if (sp and sp.get("inversion")) else None) or ((ms or {}).get("inversion") or [])
        inv_src = " (Wettersonde)" if (sp and sp.get("inversion")) else ""
        oben_warm = (ms is not None and ms.get("tief_oat") is not None and ms["tief_oat"] > 0) or bool(sp and sp.get("inversion"))
        if boden is not None and boden <= 0.5 and (oben_warm or ac.get("ice")) and (inv or ac.get("ice")):
            z2, l2 = "🧊 Eisregen-Gefahr für %s m ü. NN: Boden %s °C, darüber Warmluft%s%s" % (_zahl(HOME_ALT_M), _zahl(boden, 1), inv_src, " (ACARS meldet Vereisung)" if ac.get("ice") else ""), "rot"
        elif inv:
            dt = max(_num(x.get("dt")) or 0 for x in inv)
            z2, l2 = "Inversion über %s m ü. NN: +%s °C (%s → %s)%s" % (_zahl(HOME_ALT_M), _zahl(dt, 1), inv[0].get("unten", ""), inv[0].get("oben", ""), inv_src), "gelb" if (boden is not None and boden <= 2) else ""
        elif ms is None and not (sp and sp.get("hat_temp")):
            z2, l2 = "Inversion/Eisregen: keine frischen Mode-S-Daten", ""
        else:
            z2, l2 = "Keine Inversion, kein Eisregen-Signal für %s m ü. NN%s" % (_zahl(HOME_ALT_M), " (Wettersonde)" if (sp and sp.get("hat_temp") and ms is None) else ""), ""
        zeilen.append({"key": "inversion", "t": z2, "lvl": l2})
        rad = sektor_radar(roh.get("ring"), roh.get("adsb_roh"), sd, now)
        if sp and sp.get("wind_dir") is not None and sp.get("wind_kmh") is not None and isinstance(rad, dict):
            rad = dict(rad)
            rad["hoehenwind_dir"] = sp["wind_dir"]
            rad["hoehenwind_kmh"] = sp["wind_kmh"]
            ak = _sektor_aus_grad(sp["wind_dir"])
            rad["aktiv_sektor"] = ak
            rad["aktiv_name"] = SEKTOR_NAME.get(ak, ak)
            rad["wind_quelle"] = "Wettersonde"
            if ak and (rad.get("sektoren") or {}).get(ak, {}).get("km", 0) < RADAR_BLIND_KM:
                rad["blindflug_warn"] = True
                rad["blindflug_text"] = RADAR_BLIND_WARN'''

MOS_A_FUNK_SONDE_FRISCH = '''    with _SONDE_LOCK:
        for _sid, _sd in _SONDEN_RAM.items():
            if now - float(_sd.get("last_ts") or 0.0) < FRISCH_S:
                _alle_sonden[_sid] = dict(_sd)'''

MOS_N_FUNK_SONDE_FRISCH = '''    with _SONDE_LOCK:
        for _sid, _sd in _SONDEN_RAM.items():
            if now - float(_sd.get("last_ts") or 0.0) < SONDE_MOS_MAX_S:
                _alle_sonden[_sid] = dict(_sd)'''

MOS_A_FUNK_ROH_SONDE = '''"_roh": {"modes": vm, "acars": vac, "sonden": {k: v for k, v in _alle_sonden.items() if now - float(v.get("letzte_t") or v.get("last_ts") or 0) < FRISCH_S},'''
MOS_N_FUNK_ROH_SONDE = '''"_roh": {"modes": vm, "acars": vac, "sonden": {k: v for k, v in _alle_sonden.items() if now - float(v.get("letzte_t") or v.get("last_ts") or 0) < SONDE_MOS_MAX_S},'''

# =============================================================================
# 2. wetter_page.py Patch (sauberes 2-Spalten-Raster, OSM-Links, Zuletzt-gehoert)
# =============================================================================
PAGE_A_BLOCK = '''/* sonde-udp-1 */
var su=k.sonden_udp;
if(su){var sa=su.aktive||[],sv=su.verlauf_12h||[],sb=(function(){/* tbeam-health-1 */var tq=su.tbeam_qc,tz=(su.tbeam&&su.tbeam.zeit)?' <span class="grau">'+esc(su.tbeam.zeit)+'</span>':'';
if(tq==='OK')return '<div class="small">'+bd('OK','ok')+' '+esc(su.status||'')+tz+'</div>';
if(tq==='Offline')return '<div class="small">'+bd('Offline','sb')+' '+esc(su.status||'')+'</div>';
return '<div class="small">'+esc(su.status||'Standby')+'</div>';})();
for(var q=0;q<sa.length;q++){var s=sa[q],tg=s.tag?' <span class="bd dr">'+esc(s.tag)+'</span>':'';
var ln='<b>'+esc(s.serial)+'</b>'+(s.typ?' ('+esc(s.typ)+')':'')+tg+' · '+esc(s.startort||'Unbekannt')+' · '+esc(s.status||'')+(s.alt_m!=null?' · '+n(s.alt_m,0)+' m':'')+(s.dist_km!=null?' · '+n(s.dist_km,1)+' km '+esc(s.richtung||''):'');
if(s.land_km!=null&&s.land_lat!=null){ln+='<br><span class="gelb">Landung ca. '+n(s.land_km,1)+' km '+esc(s.land_richtung||'')+(s.land_eta_min!=null?' · ETA ~'+s.land_eta_min+' Min.':'')+' · '+n(s.land_lat,5)+', '+n(s.land_lon,5)+'</span>';}
sb+=zl(ln,'',hm(s.zeit));}
h+=sec('🎈 Wettersonden (T-Beam UDP)',sb);
var vt='';
if(sv.length){vt='<table><tr><th>Sonde</th><th>Startort</th><th>Max</th><th>Status</th><th>Dist.</th></tr>';
for(var v=0;v<sv.length;v++){var x=sv[v];vt+='<tr><td>'+esc(x.serial)+(x.tag?' <span class="gelb">'+esc(x.tag)+'</span>':'')+'</td><td>'+esc(x.startort||'–')+'</td><td>'+(x.max_alt_m!=null?n(x.max_alt_m,0)+' m':'–')+'</td><td>'+esc(x.status||'–')+'</td><td>'+(x.dist_km!=null?n(x.dist_km,1)+' km':'–')+'</td></tr>';}
vt+='</table>';}else{vt='<div class="small">Keine Wettersonden in den letzten 12 Stunden.</div>';}
h+=zi('k2s','12h-Sonden-Vergleich ('+sv.length+')',vt);}'''

PAGE_N_BLOCK = '''/* sonde-udp-1 *//* sonde-ui-mos-1 */
var su=k.sonden_udp;
if(su){var sa=su.aktive||[],sv=su.verlauf_12h||[],tq=su.tbeam_qc||'Standby',tz=(su.tbeam&&su.tbeam.zeit)||'';
var sb=zl('<b>Wettersonden (T-Beam UDP)</b><br><span class="small">'+esc(su.status||'Standby')+'</span>','',tz,qcb(tq));
if(!sa.length&&su.zuletzt){var zl0=su.zuletzt,ztxt='Zuletzt: '+esc(zl0.serial)+(zl0.typ?' ('+esc(zl0.typ)+')':'')+' · '+esc(zl0.startort||'Unbekannt')+(zl0.max_alt_m!=null?' · max '+n(zl0.max_alt_m,0)+' m':'')+(zl0.alter_txt?' · '+esc(zl0.alter_txt):'');
if(zl0.osm_url)ztxt+=' · <a href="'+esc(zl0.osm_url)+'" target="_blank" rel="noopener" style="color:#7dd3fc">Karte</a>';
sb+='<div class="small" style="margin-top:2px">'+ztxt+'</div>';}
for(var q=0;q<sa.length;q++){var s=sa[q],tg=s.tag?' '+bd(s.tag,'dr'):'';
var ln='<b>'+esc(s.serial)+'</b>'+(s.typ?' ('+esc(s.typ)+')':'')+tg+'<br><span class="small">'+esc(s.startort||'Unbekannt')+' · '+esc(s.status||'')+(s.alt_m!=null?' · '+n(s.alt_m,0)+' m':'')+(s.vel_v!=null?' ('+(s.vel_v>0?'+':'')+n(s.vel_v,1)+' m/s)':'')+'</span>';
if(s.land_km!=null&&s.land_url){ln+='<br><a href="'+esc(s.land_url)+'" target="_blank" rel="noopener" class="gelb" style="text-decoration:underline">Karte · '+n(s.land_km,1)+' km '+esc(s.land_richtung||'')+(s.land_eta_min!=null?' · ETA ~'+s.land_eta_min+' Min.':'')+'</a>';}
else if(s.land_url&&s.dist_km!=null){ln+='<br><a href="'+esc(s.land_url)+'" target="_blank" rel="noopener" style="color:#7dd3fc">Karte · '+n(s.dist_km,1)+' km '+esc(s.richtung||'')+'</a>';}
var rbd=(s.land_km!=null&&s.land_km<=25)?bd('≤'+(s.land_km<=5?5:s.land_km<=10?10:s.land_km<=15?15:25)+' km','dr'):(s.dist_km!=null?bd(n(s.dist_km,1)+' km '+esc(s.richtung||''),'bl'):'');
sb+=zl(ln,'',hm(s.zeit),rbd);}
h+='<div class="sec">'+sb+'</div>';
var vt='';
if(sv.length){vt='<table><tr><th>Sonde</th><th>Startort</th><th>Max</th><th>Status</th><th>Dist.</th></tr>';
for(var v=0;v<sv.length;v++){var x=sv[v],dk=(x.dist_km!=null?n(x.dist_km,1)+' km':'–');
if(x.osm_url)dk='<a href="'+esc(x.osm_url)+'" target="_blank" rel="noopener" style="color:#7dd3fc">'+dk+'</a>';
vt+='<tr><td>'+esc(x.serial)+(x.tag?' <span class="gelb">'+esc(x.tag)+'</span>':'')+'</td><td>'+esc(x.startort||'–')+'</td><td>'+(x.max_alt_m!=null?n(x.max_alt_m,0)+' m':'–')+'</td><td>'+esc(x.status||'–')+'</td><td>'+dk+'</td></tr>';}
vt+='</table>';}else{vt='<div class="small">Keine Wettersonden in den letzten 12 Stunden.</div>';}
h+=zi('k2s','12h-Sonden-Vergleich ('+sv.length+')',vt);}'''


def _rep(src, a, n, lab):
    c = src.count(a)
    if c != 1:
        raise RuntimeError("Anker %s: %d Treffer (erwartet 1)" % (lab, c))
    return src.replace(a, n, 1)


def patch_mos(src):
    if MARKER in src:
        return src, False
    for req in ("wetter-radar-1", "sonde-udp-1", "tbeam-health-1"):
        if req not in src:
            raise RuntimeError("Voraussetzung %s fehlt in wetter_mos.py" % req)
    o = _rep(src, MOS_A_TBEAM_TXT, MOS_N_TBEAM_TXT, "mos:tbeam_text")
    o = _rep(o, MOS_A_PUSH_RING, MOS_N_PUSH_RING, "mos:push_ring")
    o = _rep(o, MOS_A_PUSH_END1, MOS_N_PUSH_END1, "mos:push_end1")
    o = _rep(o, MOS_A_PUSH_END2, MOS_N_PUSH_END2, "mos:push_end2")
    o = _rep(o, MOS_A_VERLAUF, MOS_N_VERLAUF, "mos:verlauf")
    o = _rep(o, MOS_A_UDP_STATUS, MOS_N_UDP_STATUS, "mos:udp_status")
    o = _rep(o, MOS_A_PROGNOSE, MOS_N_PROGNOSE, "mos:prognose")
    o = _rep(o, MOS_A_FUNK_SONDE_FRISCH, MOS_N_FUNK_SONDE_FRISCH, "mos:funk_frisch")
    o = _rep(o, MOS_A_FUNK_ROH_SONDE, MOS_N_FUNK_ROH_SONDE, "mos:funk_roh_sonde")
    return o, True


def patch_page(src):
    if MARKER in src:
        return src, False
    if "tbeam-health-1" not in src or "sonde-udp-1" not in src:
        raise RuntimeError("Voraussetzung sonde-udp-1 + tbeam-health-1 fehlt in wetter_page.py")
    return _rep(src, PAGE_A_BLOCK, PAGE_N_BLOCK, "page:sonde_block"), True


TARGETS = (("wetter_mos.py", patch_mos), ("wetter_page.py", patch_page))


def atomic_write(path, content):
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".patch_", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_port(app):
    try:
        with open(os.path.join(app, "config.py"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"^\s*PORT\s*=\s*(\d+)\b", line)
                if m and 1024 <= int(m.group(1)) <= 65535 and int(m.group(1)) not in (8000, 8080):
                    return int(m.group(1))
    except Exception:
        pass
    return 5000


def http_status(port, path, timeout=25.0):
    for attempt in range(2):
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
            try:
                c.request("GET", path)
                r = c.getresponse()
                r.read(256)
                if r.status != 0:
                    return r.status
            finally:
                c.close()
        except Exception:
            if attempt == 0:
                time.sleep(2.0)
    return 0


def verify(port, since):
    t0, boot = time.time(), None
    while time.time() - t0 <= 120:
        if http_status(port, "/", 10.0) == 200:
            boot = int(round(time.time() - t0))
            break
        time.sleep(3)
    codes = {p: http_status(port, p, 25.0) for p in CHECK_PATHS}
    tbs = 0
    try:
        out = subprocess.run(["journalctl", "-u", SERVICE, "--since", since, "--no-pager", "-o", "cat"],
                             capture_output=True, text=True, timeout=15).stdout
        tbs = out.count("Traceback (most recent call last)")
    except Exception:
        pass
    return boot is not None and all(v == 200 for v in codes.values()) and tbs == 0, boot, codes, tbs


def restore(baks):
    for orig, bak in baks:
        try:
            atomic_write(orig, open(bak, encoding="utf-8").read())
        except Exception:
            pass


def selftest(app):
    ok, err = [], []

    def ck(c, m):
        (ok if c else err).append(m)

    src = app if os.path.isfile(os.path.join(app, "wetter_mos.py")) else "/workspace/sta-audit"
    tmp = tempfile.mkdtemp(prefix="test-sonde-v2_")
    try:
        for f in ("wetter_mos.py", "wetter_page.py", "acars_wetter.py", "database.py", "pushover_push.py"):
            if os.path.isfile(os.path.join(src, f)):
                shutil.copy2(os.path.join(src, f), os.path.join(tmp, f))
        origs = {}
        for f, fn in TARGETS:
            p = os.path.join(tmp, f)
            s0 = open(p, encoding="utf-8").read()
            origs[f] = s0
            o, ch = fn(s0)
            ck(ch != (MARKER in s0), "%s Patch" % f)
            os.chmod(p, 0o644)
            atomic_write(p, o)
            ck((os.stat(p).st_mode & 0o777) == 0o644, "%s Rechte" % f)
            o2, ch2 = fn(o)
            ck(not ch2 and o2 == o, "%s idempotent" % f)
            py_compile.compile(p, doraise=True)
            ck(True, "%s py_compile" % f)

        os.environ["SONDE_UDP_NO_THREAD"] = "1"
        sys.path.insert(0, tmp)
        for m in ("wetter_mos", "wetter_page", "acars_wetter", "pushover_push"):
            sys.modules.pop(m, None)
        import wetter_mos as wm
        import wetter_page as wp
        import pushover_push as pp

        # Bestehende Modultests
        n, fe = wm.selftest()
        ck(n >= 70 and not fe, "wetter_mos.selftest (%d, %s)" % (n, fe))
        ck("selftest wetterPage ok" in str(wp.selftest()), "wetter_page.selftest ok")

        db_p = os.path.join(tmp, "lagezentrum.db")
        cfg_p = os.path.join(tmp, "pushover.cfg")
        wm.init_db(db_p)
        wm._S["db"] = db_p
        wm._SONDEN_RAM.clear()
        pp.save(cfg_p, {"enabled": "1", "user": "u" * 30, "token": "t" * 30, "src_sonde": "1"})

        T0 = 1797800000.0
        # 1. Sonden-Aufstieg mit 0-Grad-Grenze + Inversion (>=100 m, >=1.0 C) + Hoehenwind (1500-5000 m)
        pts_up = [
            (600.0, -1.0, 8.0, 90.0),    # Boden kalt (-1 C)
            (900.0, 1.5, 10.0, 90.0),    # Inversion +2.5 C ueber 300 m!
            (1200.0, 0.5, 12.0, 90.0),
            (1800.0, -1.5, 15.0, 90.0),  # 0-Grad-Grenze zwischen 1200 m (+0.5) und 1800 m (-1.5) -> ~1350 m; heading 90 -> Wind aus West (270) 54 km/h
            (3000.0, -6.0, 20.0, 90.0),  # 72 km/h Westwind
        ]
        for idx, (alt, tc, vh, hd) in enumerate(pts_up):
            wm.sonde_ingest_udp({
                "callsign": "V8888", "model": "RS41-SG", "freq": 403.5,
                "latitude": 49.43, "longitude": 11.90, "altitude": alt,
                "vel_v": 5.5, "vel_h": vh, "heading": hd, "temp": tc, "humidity": 70.0,
            }, T0 + idx * 10, base=tmp, db_path=db_p)

        wm._TBEAM.update(state="online", rtt_ms=42, last_check_ts=T0 + 50, fail_streak=0)
        g_up = wm.berechnen({}, T0 + 60)
        z1 = g_up["kachel3"]["zeilen"][0]
        z2 = g_up["kachel3"]["zeilen"][1]
        rad = g_up["kachel3"]["radar"]
        ck("Priorität Wettersonde" in z1["t"] and any("Wettersonde" in q for q in z1["konfidenz"]["quellen"]), "MOS Kachel 3 nutzt Wettersonde fuer Schneefallgrenze: %s" % z1["t"])
        ck("Inversion" in z2["t"] and "(Wettersonde)" in z2["t"], "MOS Kachel 3 nutzt Wettersonde fuer Inversion: %s" % z2["t"])
        ck(rad["wind_quelle"] == "Wettersonde" and rad["aktiv_sektor"] == "W" and rad["hoehenwind_dir"] == 270, "MOS Kachel 3 nutzt Sonden-Hoehenwind (West): %s" % rad)

        # 2. Pushover-OSM-Links bei Ring <=5 km & Endposition (< 180 Zeichen, vollstaendiger OSM-Link)
        sent = []

        class _R:
            def read(self, n):
                return b'{"status":1}'

        def fake_open(req, timeout=2.0):
            import urllib.parse
            qs = urllib.parse.parse_qs(req.data.decode("utf-8"))
            sent.append(qs["message"][0])
            return _R()

        wm.sonde_ingest_udp({
            "callsign": "V8888", "model": "RS41-SG", "freq": 403.5,
            "latitude": 49.5578, "longitude": 11.1500, "altitude": 1100.0, "vel_v": -8.0, "vel_h": 2.0, "heading": 90.0,
        }, T0 + 100, base=tmp, db_path=db_p, push_opener=fake_open)
        wm.sonde_ingest_udp({
            "callsign": "V8888", "model": "RS41-SG", "freq": 403.5,
            "latitude": 49.5578, "longitude": 11.1520, "altitude": 650.0, "vel_v": -5.0, "vel_h": 1.0, "heading": 90.0,
        }, T0 + 120, base=tmp, db_path=db_p, push_opener=fake_open)
        ck(len(sent) == 2, "2 Pushover-Meldungen (Ring + Endposition): %d" % len(sent))
        ck(all("https://www.openstreetmap.org/?mlat=" in m and "#map=14/" in m and len(m) <= 180 for m in sent), "OSM-Link vollstaendig & <=180 Zeichen: %s" % sent)

        # 3. Zuletzt-gehoert-Zeile im Standby (3 Stunden spaeter, 0 aktive Sonden)
        wm._SONDEN_RAM.clear()
        g_sb = wm.berechnen({}, T0 + 3 * 3600)
        su_sb = g_sb["kachel2"]["sonden_udp"]
        tq_sb = [q for q in g_sb["kachel2"]["mitte"]["quellen"] if q["key"] == "t_beam"][0]
        ck(tq_sb["wert"]["status"] == "online · 42 ms" and su_sb["status"] == "0 Sonden aktiv · UDP 55673", "keine Doppelung oben/unten: %s | %s" % (tq_sb["wert"]["status"], su_sb["status"]))
        ck(su_sb["zuletzt"] is not None and su_sb["zuletzt"]["serial"] == "V8888" and "vor 3 h" in su_sb["zuletzt"]["alter_txt"], "Zuletzt-gehoert aus DB: %s" % su_sb["zuletzt"])

        # 4. UI-Rendering + node --check (keine Kachel-in-Kachel, rechtsbuendige Pill via zl(..., qcb(tq)))
        h1 = wp.render_page("", g_up)
        h2 = wp.render_page("", g_sb)
        ck("sonde-ui-mos-1" in h1 and "Wettersonden (T-Beam UDP)" in h1 and "target=\"_blank\"" in h1 and "qcb(tq)" in h1, "HTML Layout + OSM-Links + Pill ok")
        ck("Zuletzt:" in h2, "Zuletzt-gehoert im Template vorhanden")
        blk = h1.split("/* sonde-ui-mos-1 */")[1].split("return h;}")[0]
        ck('class="card' not in blk, "keine Kachel-in-Kachel")
        if shutil.which("node"):
            js = [m.group(2) for m in re.finditer(r"<script([^>]*)>(.*?)<\/script>", h1, re.S) if "application/json" not in m.group(1)]
            jp = os.path.join(tmp, "c.js")
            open(jp, "w", encoding="utf-8").write("\n;\n".join(js))
            r = subprocess.run(["node", "--check", jp], capture_output=True, text=True)
            ck(r.returncode == 0, "node --check ok")

        # 5. Rollback
        for f, s0 in origs.items():
            bp = os.path.join(tmp, f + ".bak")
            open(bp, "w", encoding="utf-8").write(s0)
            restore([(os.path.join(tmp, f), bp)])
        ck(all(open(os.path.join(tmp, f), encoding="utf-8").read() == s0 for f, s0 in origs.items()), "Rollback ok")
    except Exception as e:
        import traceback
        err.append("Ausnahme %s: %s" % (type(e).__name__, traceback.format_exc()[-500:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return len(ok), err, src


def apply(app):
    if os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1
    baks = []
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        staged = []
        for f, fn in TARGETS:
            p = os.path.join(app, f)
            o, ch = fn(open(p, encoding="utf-8").read())
            staged.append((f, p, o, ch))
        port = read_port(app)
        if not any(x[3] for x in staged):
            print("BEREITS AKTIV %s (keine Aenderung, Port %d)" % (MARKER, port))
            return 0
        d = tempfile.mkdtemp()
        try:
            for f, p, o, ch in staged:
                if ch:
                    open(os.path.join(d, f), "w", encoding="utf-8").write(o)
                    py_compile.compile(os.path.join(d, f), doraise=True)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        for f, p, o, ch in staged:
            if ch:
                b = os.path.join(BACKUP_DIR, "%s.%s.%s.bak" % (f, MARKER, ts))
                shutil.copy2(p, b)
                baks.append((p, b))
                atomic_write(p, o)
        since = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=60)
        good, boot, codes, tbs = verify(port, since)
        hs = " ".join("%s=%d" % kv for kv in codes.items())
        if good:
            print("OK %s: wetter_mos.py + wetter_page.py, Backups %s, Port %d, Boot %s s, HTTP %s, Tracebacks %d" % (
                MARKER, BACKUP_DIR, port, boot, hs, tbs))
            return 0
        print("FEHLER nach Neustart (Port %d, HTTP %s, Tracebacks %d) - stelle zurueck" % (port, hs, tbs))
        restore(baks)
        since = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        _g, _b, c2, t2 = verify(port, since)
        print("Zurueckgestellt: HTTP %s, Tracebacks %d" % (" ".join("%s=%d" % kv for kv in c2.items()), t2))
        return 1
    except Exception as e:
        print("FEHLER %s: %s: %s" % (MARKER, type(e).__name__, e), file=sys.stderr)
        if baks:
            restore(baks)
            subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        return 1


def main():
    ap = argparse.ArgumentParser(description="Patch %s (Sonden-UI, MOS-Fusion, OSM-Links, Zuletzt-gehoert)" % MARKER)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--app", default=DEFAULT_APP)
    a = ap.parse_args()
    if a.selftest:
        n, e, s = selftest(a.app)
        for x in e:
            print("  FEHLER:", x)
        print("SELFTEST %s: %d ok, %d Fehler (Quelle %s)" % ("OK" if not e else "FEHLER", n, len(e), s))
        return 1 if e else 0
    return apply(a.app)


if __name__ == "__main__":
    sys.exit(main())
