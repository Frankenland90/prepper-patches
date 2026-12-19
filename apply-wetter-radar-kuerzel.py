#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-radar-kuerzel.py (wetter-radar-1)

Schritt 1 (Prepper-Dashboard /wetter + acars_wetter):
1. acars_wetter.py:
   - Erweitert die verifizierte ICAO/WMO-Tabelle luftfahrt_kuerzel (KUERZEL) um
     43 offiziell normierte Luftfahrt-/Wetter-Kuerzel (ICAO Doc 8400 / Doc 7910 /
     Annex 3 / Annex 10 / WMO FM 15), keine zweite parallele Map, kein Raten.
   - kuerzel_laden() synchronisiert fehlende Eintraege automatisch per kuerzel_init()
     in eine bestehende lagezentrum.db (idempotent).
   - kuerzel_uebersetzen(text) uebersetzt rohe Funk-/Warntexte aus dem RAM-Cache
     (0 % DB-Last) in verstaendliches Deutsch, ohne normalen deutschen Text zu veraendern.
2. wetter_mos.py:
   - 360-Grad-Sichtweiten- & Fronten-Radar (N / O / S / W) aus Flugzeugen (ACARS/Mode-S EHS)
     und Wettersonden (sobald aktiv), relativ zu acars_wetter.home() bzw. 49.557802, 11.155023.
   - Aktiver Anstroem-Sektor (+/- 45 Grad um den Hoehenwind in 1.500-5.000 m).
   - Generalisierte Front-ETA fuer den aktiven Sektor mit Zugfaktor max(15 km/h, Hoehenwind * 0,6)
     inkl. Fortschrittswert fuer den CSS-Countdown-Balken und Hinweis bei < 40 km Sichtweite.
3. wetter_page.py (Kachel 3):
   - Alle bestehenden Zeilen von Kachel 3 bleiben unveraendert.
   - Neuer Abschnitt mit Trennlinie (keine Kachel-in-Kachel): 4 Sektoren (N/O/S/W) mit
     Hervorhebung des aktiven Anstroem-Sektors, CSS-Countdown-Balken bei Front und
     Warnhinweis bei < 40 km Reichweite im aktiven Sektor.

Aufruf:
  python3 /tmp/apply-wetter-radar-kuerzel.py --selftest
  sudo python3 /tmp/apply-wetter-radar-kuerzel.py
"""
import argparse
import hashlib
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

MARKER = "wetter-radar-1"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
SERVICE = "prepper-dashboard"
CHECK_PATHS = ("/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk")

# =============================================================================
# 1. Patch acars_wetter.py
# =============================================================================
ACARS_ANCHOR_KUERZEL = '    ("hoehe", "TOP", "Obergrenze", "ICAO Doc 8400"),\n)'
ACARS_EXTRA_KUERZEL = '''    ("hoehe", "TOP", "Obergrenze", "ICAO Doc 8400"),
    # --- wetter-radar-1: weitere offiziell normierte ICAO/WMO-Kuerzel ---
    ("status", "RWY CLSD", "Piste gesperrt", "ICAO Doc 8400"),
    ("sigmet", "MOD TURB", "mäßige Turbulenzen", "ICAO Doc 8400"),
    ("sigmet", "MOD ICE", "mäßige Vereisung", "ICAO Doc 8400"),
    ("sigmet", "LLWS", "Windscherung in Bodennähe", "ICAO Doc 8400"),
    ("sigmet", "WS", "Windscherung", "ICAO Doc 8400"),
    ("sigmet", "CB", "Gewitterwolke", "ICAO Doc 8400"),
    ("sigmet", "TCU", "mächtige Quellwolke", "ICAO Doc 8400"),
    ("sigmet", "VA", "Vulkanasche", "ICAO Annex 3"),
    ("sigmet", "RDOACT CLD", "radioaktive Wolke", "ICAO Annex 3"),
    ("sigmet", "MTW", "Leewellen", "ICAO Annex 3"),
    ("sigmet", "OBSC TS", "verdeckte Gewitter", "ICAO Annex 3"),
    ("sigmet", "FRQ TS", "häufige Gewitter", "ICAO Annex 3"),
    ("sigmet", "HVY GR", "starker Hagel", "ICAO Annex 3"),
    ("wetter", "RA", "Regen", "WMO FM 15"),
    ("wetter", "DZ", "Nieselregen", "WMO FM 15"),
    ("wetter", "TS", "Gewitter", "WMO FM 15"),
    ("wetter", "TSRA", "Gewitter mit Regen", "WMO FM 15"),
    ("wetter", "SHRA", "Regenschauer", "WMO FM 15"),
    ("wetter", "HZ", "trockener Dunst", "WMO FM 15"),
    ("wetter", "SQ", "Böenlinie", "WMO FM 15"),
    ("wetter", "FC", "Trichterwolke/Tornado", "WMO FM 15"),
    ("wetter", "CAVOK", "gute Sicht und Wolkenbedingungen", "WMO FM 15"),
    ("wetter", "NSC", "keine wesentliche Bewölkung", "WMO FM 15"),
    ("wetter", "BKN", "durchbrochene Bewölkung", "WMO FM 15"),
    ("wetter", "OVC", "geschlossene Wolkendecke", "WMO FM 15"),
    ("meldung", "AIRMET", "Flugwetter-Hinweis", "ICAO Annex 3"),
    ("meldung", "TAF", "Flugplatz-Wettervorhersage", "ICAO Doc 8400"),
    ("meldung", "PIREP", "Piloten-Wetterbericht", "ICAO Doc 8400"),
    ("betrieb", "DIV", "Ausweichlandung", "ICAO Doc 8400"),
    ("betrieb", "ALTN", "Ausweichflughafen", "ICAO Doc 8400"),
    ("betrieb", "PAX", "Passagiere", "ICAO Doc 8400"),
    ("betrieb", "ETA", "voraussichtliche Ankunftszeit", "ICAO Doc 8400"),
    ("betrieb", "ETD", "voraussichtliche Abflugzeit", "ICAO Doc 8400"),
    ("betrieb", "WX", "Wetter", "ICAO Doc 8400"),
    ("betrieb", "VIS", "Sichtweite", "ICAO Doc 8400"),
    ("betrieb", "QNH", "Luftdruck auf Meereshöhe", "ICAO Doc 8400"),
    ("betrieb", "MAYDAY", "Notruf (Lebensgefahr)", "ICAO Annex 10"),
    ("betrieb", "PAN PAN", "Dringlichkeitsmeldung", "ICAO Annex 10"),
    ("gebiet", "LKPR", "Flughafen Prag", "ICAO Doc 7910"),
    ("gebiet", "EDDS", "Flughafen Stuttgart", "ICAO Doc 7910"),
    ("gebiet", "EDDB", "Flughafen Berlin Brandenburg", "ICAO Doc 7910"),
    ("gebiet", "EDDH", "Flughafen Hamburg", "ICAO Doc 7910"),
    ("gebiet", "EDDK", "Flughafen Köln/Bonn", "ICAO Doc 7910"),
    ("gebiet", "EDDL", "Flughafen Düsseldorf", "ICAO Doc 7910"),
    ("gebiet", "EDDV", "Flughafen Hannover", "ICAO Doc 7910"),
    ("gebiet", "LOWW", "Flughafen Wien", "ICAO Doc 7910"),
    ("gebiet", "LSZH", "Flughafen Zürich", "ICAO Doc 7910"),
)'''

ACARS_ANCHOR_STAND = 'KZ_STAND = "2026-12-13"'
ACARS_NEW_STAND = 'KZ_STAND = "2026-12-19"'

ACARS_ANCHOR_LADEN = '''        if not m:
            raise ValueError("Tabelle leer")
        voll = {**KUERZEL_DE, **m}'''

ACARS_NEW_LADEN = '''        if not m:
            raise ValueError("Tabelle leer")
        if len(m) < len(KUERZEL_DE):
            try:
                if kuerzel_init(base, db) > len(m):
                    con2 = _con(db, path)
                    try:
                        for r in con2.execute("SELECT kategorie, kuerzel, deutsch, norm FROM luftfahrt_kuerzel").fetchall():
                            key = (r[0], r[1])
                            if key in KUERZEL_DE and isinstance(r[2], str) and r[2].strip() and len(r[2]) <= 160 and isinstance(r[3], str) and r[3].strip():
                                m[key] = r[2].strip()
                    finally:
                        con2.close()
            except Exception:
                pass
        voll = {**KUERZEL_DE, **m}'''

ACARS_ANCHOR_STATUS = '''def kuerzel_status():
    return {"tabelle": KZ_TABELLE, "quelle": _KZ["quelle"], "n": int(_KZ["n"]), "soll": len(KUERZEL)}'''

ACARS_NEW_STATUS = '''def kuerzel_status():
    return {"tabelle": KZ_TABELLE, "quelle": _KZ["quelle"], "n": int(_KZ["n"]), "soll": len(KUERZEL)}


_KZ_FREITEXT_KAT = ("status", "sigmet", "wetter", "meldung", "betrieb", "gebiet", "sperre", "quelle", "bewegung", "tendenz", "hoehe")
_KZ_FREITEXT_AUS = frozenset(("N", "S", "E", "W", "NE", "NW", "SE", "SW", "BA", "AD", "RA", "BR", "IC", "PL", "SG", "GR", "GS", "FG", "HZ", "NC", "WS"))
_KZ_FREITEXT_CACHE = {"src": None, "rx": None, "map": None}


def _kuerzel_freitext_kompilieren(m):
    """Baut aus der verifizierten luftfahrt_kuerzel-Map (RAM) ein Regex fuer rohe Funktexte.
    Nur eindeutige GROSSBUCHSTABEN-Kuerzel (>= 2 Zeichen), Mehrwort-Ausdruecke zuerst. Wirft nie."""
    try:
        pri = {k: i for i, k in enumerate(_KZ_FREITEXT_KAT)}
        best = {}
        for (kat, code), de in (m or KUERZEL_DE).items():
            if kat not in pri or not isinstance(code, str) or len(code) < 2 or not de:
                continue
            if not any("A" <= ch <= "Z" for ch in code) or code != code.upper():
                continue
            if code in _KZ_FREITEXT_AUS and " " not in code:
                # 2-Buchstaben-Codes wie RA/BR/GR/WS nur bei reinem Funktext-Kontext uebersetzen (separat unten)
                continue
            prev = best.get(code)
            if prev is None or pri[kat] < prev[0]:
                best[code] = (pri[kat], de)
        kurz2 = {}
        for (kat, code), de in (m or KUERZEL_DE).items():
            if kat in ("wetter", "sigmet", "status", "tendenz") and code in _KZ_FREITEXT_AUS and len(code) == 2:
                kurz2.setdefault(code, de)
        if not best:
            return None, {}, {}
        tokens = sorted(best.keys(), key=lambda x: (-len(x), x))
        pat = r"(?<![A-Z0-9/])(?:" + "|".join(re.escape(t) for t in tokens) + r")(?![A-Z0-9/])"
        rx = re.compile(pat)
        rx2 = None
        if kurz2:
            t2 = sorted(kurz2.keys(), key=lambda x: (-len(x), x))
            rx2 = re.compile(r"(?<![A-Z0-9/])(?:" + "|".join(re.escape(t) for t in t2) + r")(?![A-Z0-9/])")
        return rx, {k: v[1] for k, v in best.items()}, (rx2, kurz2)
    except Exception:
        return None, {}, (None, {})


def kuerzel_uebersetzen(text, now=None):
    """Uebersetzt verifizierte ICAO/WMO-Kuerzel in rohen Funk-/Warntexten aus dem RAM-Cache
    (luftfahrt_kuerzel, 0 % DB-Last) in klares Deutsch. Normaler deutscher Mischtext bleibt unangetastet. Wirft nie."""
    try:
        if not isinstance(text, str) or not text.strip():
            return text if isinstance(text, str) else ""
        src = _KZ.get("map") or KUERZEL_DE
        if _KZ_FREITEXT_CACHE["src"] is not src:
            rx, mp, k2 = _kuerzel_freitext_kompilieren(src)
            _KZ_FREITEXT_CACHE.update(src=src, rx=rx, map=mp, k2=k2)
        rx, mp = _KZ_FREITEXT_CACHE.get("rx"), _KZ_FREITEXT_CACHE.get("map") or {}
        if rx is None:
            return text
        out = rx.sub(lambda m: mp.get(m.group(0), m.group(0)), text)
        # 2-Buchstaben-Wettercodes (GR, WS, RA, FG ...) nur ersetzen, wenn der Ursprungstext ueberwiegend Funk-Grossschrift ist
        buch = [c for c in text if c.isalpha()]
        if buch and sum(1 for c in buch if c.isupper()) / float(len(buch)) >= 0.7:
            rx2, m2 = _KZ_FREITEXT_CACHE.get("k2") or (None, {})
            if rx2 is not None:
                out = rx2.sub(lambda m: m2.get(m.group(0), m.group(0)), out)
        return out
    except Exception:
        return text if isinstance(text, str) else ""'''

# =============================================================================
# 2. Patch wetter_mos.py
# =============================================================================
MOS_ANCHOR_FRONT = '''def front_eta(ring, now=None):
    """West-Ost-Front wie acars_wetter.front_eta: Hoehenwind 225-315 Grad > 90 km/h westlich (>= 20 km) mit Komponente > 20 km/h zu uns.
    Juengste Werte (<= 90 min) aus ACARS-Ring bzw. Mode-S. -> {min, km, ws, quelle} (frueheste Ankunft) oder None."""
    now = time.time() if now is None else now
    best = None
    try:
        for e in ring or []:
            if not isinstance(e, dict) or e.get("k") not in ("hoehe", None, "ehs"):
                continue
            wd, ws, la, lo, t = _num(e.get("wd")), _num(e.get("ws")), _num(e.get("la")), _num(e.get("lo")), _num(e.get("t"))
            if None in (wd, ws, la, lo, t) or now - t > 90 * 60 or not (225 <= wd <= 315) or ws <= 90:
                continue
            km, g_home = _peilung(HOME_LAT, HOME_LON, la, lo)
            if not (180 <= g_home <= 360) or km < 20:
                continue
            _k, g_zu = _peilung(la, lo, HOME_LAT, HOME_LON)
            zug = (wd + 180) % 360
            d = abs((zug - g_zu + 180) % 360 - 180)
            komp = ws * math.cos(math.radians(d))
            if komp <= 20:
                continue
            m = max(0.0, km / komp * 60.0 - (now - t) / 60.0)
            if best is None or m < best["min"]:
                best = {"min": int(round(m)), "km": int(round(km)), "ws": int(round(ws)), "quelle": "ACARS/VDL2" if e.get("k") == "hoehe" else "Mode-S EHS"}
    except Exception:
        _S["fehler"] += 1
    return best'''

MOS_NEW_FRONT = '''# --- wetter-radar-1: 360-Grad-Sichtweiten- & Fronten-Radar (N / O / S / W) ---
SEKTOR_ORD = ("N", "O", "S", "W")
SEKTOR_NAME = {"N": "Nord", "O": "Ost", "S": "Süd", "W": "West"}
SEKTOR_MITTE = {"N": 0.0, "O": 90.0, "S": 180.0, "W": 270.0}
RADAR_BLIND_KM = 40
RADAR_MAX_KM = 600.0
RADAR_BLIND_WARN = "⚠️ Aktiver Anström-Sektor aktuell ohne Fern-Messpunkte (Warnzeit < 1 Std.)"


def _sektor_aus_grad(g):
    """Peilung/Windrichtung (0..360 Grad) -> 'N'|'O'|'S'|'W'. Wirft nie."""
    try:
        a = float(g) % 360.0
        if a >= 315.0 or a < 45.0:
            return "N"
        if a < 135.0:
            return "O"
        if a < 225.0:
            return "S"
        return "W"
    except Exception:
        return None


def _winkeldiff(a, b):
    return abs((float(a) - float(b) + 180.0) % 360.0 - 180.0)


def _radar_home():
    """Standort (lat, lon) ueber acars_wetter.home(), Rueckfall HOME_LAT/HOME_LON. Wirft nie."""
    try:
        import acars_wetter as _aw
        h = _aw.home()
        if isinstance(h, (tuple, list)) and len(h) >= 2:
            la, lo = _num(h[0]), _num(h[1])
            if la is not None and lo is not None and -90 <= la <= 90 and -180 <= lo <= 180:
                return la, lo
    except Exception:
        pass
    return HOME_LAT, HOME_LON


def _hoehenwind_1500_5000(ring, adsb, now):
    """Mittlerer Hoehenwind (wd Grad, ws km/h) in 1.500-5.000 m aus Ring (ACARS/EHS) und Mode-S-Schichten tief/mittel.
    -> (wd_deg, ws_kmh) oder (None, None). Wirft nie."""
    try:
        vekt = []
        for e in ring or []:
            if not isinstance(e, dict) or e.get("k") not in ("hoehe", None, "ehs"):
                continue
            wd, ws, t = _num(e.get("wd")), _num(e.get("ws")), _num(e.get("t"))
            alt = _num(e.get("a")) if e.get("a") is not None else _num(e.get("z"))
            if None in (wd, ws, t) or now - t > 90 * 60 or ws <= 0:
                continue
            if alt is not None and 1500.0 <= alt <= 5000.0:
                vekt.append((wd, ws))
        if isinstance(adsb, dict) and adsb.get("ok") and adsb.get("online"):
            at = _num(adsb.get("t")) or now
            if now - at <= FRISCH_S:
                for key in ("tief", "mittel"):
                    s = _schicht(adsb, key)
                    if not s:
                        continue
                    wd, ws = _num(s.get("wd")), _num(s.get("ws"))
                    if wd is not None and ws is not None and ws > 0:
                        vekt.append((wd, ws))
        if not vekt:
            # Rueckfall: Hoehenwind aus Ring ohne explizite Hoehenangabe (<= 90 min)
            for e in ring or []:
                if not isinstance(e, dict) or e.get("k") not in ("hoehe", None, "ehs"):
                    continue
                wd, ws, t = _num(e.get("wd")), _num(e.get("ws")), _num(e.get("t"))
                if None not in (wd, ws, t) and now - t <= 90 * 60 and ws > 0:
                    vekt.append((wd, ws))
        if not vekt:
            return None, None
        sx = sum(ws * math.sin(math.radians(wd)) for wd, ws in vekt) / len(vekt)
        sy = sum(ws * math.cos(math.radians(wd)) for wd, ws in vekt) / len(vekt)
        ws_avg = math.hypot(sx, sy)
        if ws_avg < 1.0:
            return None, None
        wd_avg = (math.degrees(math.atan2(sx, sy)) + 360.0) % 360.0
        return int(round(wd_avg)) % 360, int(round(ws_avg))
    except Exception:
        _S["fehler"] += 1
        return None, None


def front_eta(ring, now=None, sektor=None, hoehenwind_dir=None, zug_faktor=None, home_lat=None, home_lon=None):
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
    return best


def sektor_radar(ring, adsb=None, sonden=None, now=None, home_lat=None, home_lon=None):
    """360-Grad-Sichtweiten- & Fronten-Radar (N/O/S/W) aus Flugzeugen (ACARS/Mode-S EHS) + Wettersonden.
    Bestimmt den aktiven Anstroem-Sektor (+/- 45 Grad um Hoehenwind 1.500-5.000 m), Front-ETA mit
    Zugfaktor max(15 km/h, Hoehenwind * 0,6) und Blindflug-Warnung bei < 40 km Reichweite. Wirft nie."""
    now = time.time() if now is None else now
    sekt = {s: {"km": 0, "n": 0, "name": SEKTOR_NAME[s]} for s in SEKTOR_ORD}
    out = {
        "sektoren": sekt,
        "aktiv_sektor": None,
        "aktiv_name": None,
        "hoehenwind_dir": None,
        "hoehenwind_kmh": None,
        "front": None,
        "blindflug_warn": False,
        "blindflug_text": "",
    }
    try:
        if home_lat is None or home_lon is None:
            hlat, hlon = _radar_home()
        else:
            hlat, hlon = float(home_lat), float(home_lon)
        for e in ring or []:
            if not isinstance(e, dict):
                continue
            la, lo, t = _num(e.get("la")), _num(e.get("lo")), _num(e.get("t"))
            if None in (la, lo, t) or now - t > 90 * 60:
                continue
            if not (-90 <= la <= 90 and -180 <= lo <= 180) or (la == 0.0 and lo == 0.0):
                continue
            km, g = _peilung(hlat, hlon, la, lo)
            if km > RADAR_MAX_KM:
                continue
            s = _sektor_aus_grad(g)
            if s in sekt:
                sekt[s]["n"] += 1
                ik = int(round(km))
                if ik > sekt[s]["km"]:
                    sekt[s]["km"] = ik
        for sid, sd in (sonden or {}).items():
            if not isinstance(sd, dict):
                continue
            for p in sd.get("punkte") or []:
                if not isinstance(p, dict):
                    continue
                la = _num(p.get("lat")) if p.get("lat") is not None else _num(p.get("la"))
                lo = _num(p.get("lon")) if p.get("lon") is not None else _num(p.get("lo"))
                t = _num(p.get("t"))
                if None in (la, lo, t) or now - t > 90 * 60 or (la == 0.0 and lo == 0.0):
                    continue
                km, g = _peilung(hlat, hlon, la, lo)
                if km > RADAR_MAX_KM:
                    continue
                s = _sektor_aus_grad(g)
                if s in sekt:
                    sekt[s]["n"] += 1
                    ik = int(round(km))
                    if ik > sekt[s]["km"]:
                        sekt[s]["km"] = ik
        wdir, wkmh = _hoehenwind_1500_5000(ring, adsb, now)
        out["hoehenwind_dir"] = wdir
        out["hoehenwind_kmh"] = wkmh
        if wdir is not None:
            ak = _sektor_aus_grad(wdir)
            out["aktiv_sektor"] = ak
            out["aktiv_name"] = SEKTOR_NAME.get(ak, ak)
            if sekt[ak]["km"] < RADAR_BLIND_KM:
                out["blindflug_warn"] = True
                out["blindflug_text"] = RADAR_BLIND_WARN
            fr = front_eta(ring, now, sektor=ak, hoehenwind_dir=wdir, zug_faktor=0.6, home_lat=hlat, home_lon=hlon)
        else:
            fr = front_eta(ring, now, sektor="ALLE", zug_faktor=0.6, home_lat=hlat, home_lon=hlon)
        if fr:
            out["front"] = {
                "erkannt": True,
                "sektor": fr["sektor"],
                "sektor_name": fr["sektor_name"],
                "km": fr["km"],
                "ws": fr["ws"],
                "zug_kmh": fr["zug_kmh"],
                "eta_min": fr["min"],
                "fortschritt_pct": fr["fortschritt_pct"],
                "quelle": fr["quelle"],
            }
    except Exception:
        _S["fehler"] += 1
    return out'''

MOS_ANCHOR_ROH = '''            "_roh": {"modes": vm, "acars": vac, "sonden": {k: v for k, v in sa["sonden"].items() if now - v["letzte_t"] < FRISCH_S}, "werte": werte, "qc": qc, "inversion": inv}}'''

MOS_NEW_ROH = '''            "_roh": {"modes": vm, "acars": vac, "sonden": {k: v for k, v in sa["sonden"].items() if now - v["letzte_t"] < FRISCH_S}, "werte": werte, "qc": qc, "inversion": inv,
                     "ring": e.get("acars_ring"), "adsb_roh": e.get("adsb")}}'''

MOS_ANCHOR_PROG_FRONT = '''        fe = ac.get("front") or (roh.get("front_modes"))
        if fe:
            z3, l3 = "Front aus West: Ankunft in ca. %d Min. (%s, Höhenwind %d km/h, %d km entfernt)" % (fe["min"], fe["quelle"], fe["ws"], fe["km"]), "gelb"
        else:
            z3, l3 = "Keine West-Ost-Front im Anmarsch erkannt", ""
        zeilen.append({"key": "front", "t": z3, "lvl": l3})'''

MOS_NEW_PROG_FRONT = '''        rad = sektor_radar(roh.get("ring"), roh.get("adsb_roh"), sd, now)
        rfr = rad.get("front") if isinstance(rad, dict) else None
        fe = ac.get("front") or (roh.get("front_modes"))
        if rfr and rfr.get("erkannt"):
            z3, l3 = "Front aus %s: Ankunft in ca. %d Min. (%s, Zug %d km/h, %d km entfernt)" % (
                rfr["sektor_name"], rfr["eta_min"], rfr["quelle"], rfr["zug_kmh"], rfr["km"]), "gelb"
        elif fe:
            z3, l3 = "Front aus %s: Ankunft in ca. %d Min. (%s, Höhenwind %d km/h, %d km entfernt)" % (
                fe.get("sektor_name", "West"), fe["min"], fe["quelle"], fe["ws"], fe["km"]), "gelb"
        else:
            z3, l3 = "Keine Front im Anmarsch erkannt", ""
        zeilen.append({"key": "front", "t": z3, "lvl": l3})'''

MOS_ANCHOR_PROG_RET = '''        return {"zeilen": zeilen, "autark": autark, "modus": "100 % Autark-Funk" if autark else "Online + Funk", "stand": zeit_txt(now)}'''

MOS_NEW_PROG_RET = '''        return {"zeilen": zeilen, "radar": rad, "autark": autark, "modus": "100 % Autark-Funk" if autark else "Online + Funk", "stand": zeit_txt(now)}'''

# =============================================================================
# 3. Patch wetter_page.py (Kachel 3 UI — keine Kachel-in-Kachel)
# =============================================================================
PAGE_ANCHOR_CSS = '.wp .bar{height:6px;border-radius:3px;background:#334155;overflow:hidden;margin:4px 0 2px}'
PAGE_NEW_CSS = (
    '.wp .bar{height:6px;border-radius:3px;background:#334155;overflow:hidden;margin:4px 0 2px}\n'
    '.wp .rad-g{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin:6px 0}\n'
    '.wp .rad-s{border:1px solid #334155;border-radius:8px;padding:5px 6px;text-align:center;font-size:.78rem;background:rgba(15,23,42,.35)}\n'
    '.wp .rad-s.ak{border-color:#38bdf8;background:rgba(56,189,248,.14)}\n'
    '.wp .rad-s .rk{font-weight:700;color:#e2e8f0;font-size:.82rem}\n'
    '.wp .rad-s .rv{color:#cbd5e1;font-size:.78rem;margin-top:1px}\n'
    '.wp .rad-s .ra{color:#7dd3fc;font-size:.66rem;font-weight:600;margin-top:2px}\n'
    '.wp .bar.fr i{background:#f59e0b}'
)

PAGE_ANCHOR_K3 = '''function k3(k){var h='<div class="title">🧠 Gemeinsame Prognose <span class="small">MOS-Fusion</span>'+(k&&k.modus?bd(k.modus,k.autark?'dr':'ok'):'')+'</div>';
var z=(k&&k.zeilen)||[];if(!z.length)return h+'<div class="small">noch keine Daten</div>';
for(var i=0;i<z.length;i++)h+=zl(esc(z[i].t),lv(z[i].lvl));
var kf=z[0]&&z[0].konfidenz,t='';'''

PAGE_NEW_K3 = '''/* wetter-radar-1 */
function k3Radar(r){if(!r||!r.sektoren)return '';var o=['N','O','S','W'],hw=(r.hoehenwind_dir!=null&&r.hoehenwind_kmh!=null)?('Höhenwind '+r.hoehenwind_dir+'° · '+r.hoehenwind_kmh+' km/h'):'';
var b='<div class="rad-g">';for(var i=0;i<o.length;i++){var s=o[i],x=r.sektoren[s]||{},ak=r.aktiv_sektor===s;
b+='<div class="rad-s'+(ak?' ak':'')+'"><div class="rk">'+s+'</div><div class="rv">'+(x.km>0?x.km+' km':'–')+'</div>'+(ak?'<div class="ra">Anströmung</div>':'')+'</div>';}
b+='</div>';
if(r.front&&r.front.erkannt){var f=r.front,p=Math.max(5,Math.min(100,f.fortschritt_pct||10));
b+='<div class="small">Front aus '+esc(f.sektor_name||f.sektor)+' · ETA ca. '+f.eta_min+' Min. · Zug '+f.zug_kmh+' km/h · '+f.km+' km</div><div class="bar fr"><i style="width:'+p+'%"></i></div>';}
if(r.blindflug_warn&&r.blindflug_text){b+=zl(esc(r.blindflug_text),'gelb');}
return sec('360°-Sichtweiten- & Fronten-Radar'+(hw?' · '+esc(hw):''),b);}
function k3(k){var h='<div class="title">🧠 Gemeinsame Prognose <span class="small">MOS-Fusion</span>'+(k&&k.modus?bd(k.modus,k.autark?'dr':'ok'):'')+'</div>';
var z=(k&&k.zeilen)||[];if(!z.length)return h+'<div class="small">noch keine Daten</div>';
for(var i=0;i<z.length;i++)h+=zl(esc(z[i].t),lv(z[i].lvl));
if(k&&k.radar)h+=k3Radar(k.radar);
var kf=z[0]&&z[0].konfidenz,t='';'''


# =============================================================================
# Transformations-Helfer
# =============================================================================
def _replace_once(src, old, new, label):
    n = src.count(old)
    if n != 1:
        raise RuntimeError("Anker %s: %d Treffer (erwartet 1)" % (label, n))
    return src.replace(old, new, 1)


def patch_acars_wetter(src):
    if MARKER in src:
        return src, False
    out = _replace_once(src, ACARS_ANCHOR_STAND, ACARS_NEW_STAND, "acars:KZ_STAND")
    out = _replace_once(out, ACARS_ANCHOR_KUERZEL, ACARS_EXTRA_KUERZEL, "acars:KUERZEL")
    out = _replace_once(out, ACARS_ANCHOR_LADEN, ACARS_NEW_LADEN, "acars:kuerzel_laden")
    out = _replace_once(out, ACARS_ANCHOR_STATUS, ACARS_NEW_STATUS, "acars:kuerzel_status")
    return out, True


def patch_wetter_mos(src):
    if MARKER in src:
        return src, False
    out = _replace_once(src, MOS_ANCHOR_FRONT, MOS_NEW_FRONT, "mos:front_eta")
    out = _replace_once(out, MOS_ANCHOR_ROH, MOS_NEW_ROH, "mos:funk_roh")
    out = _replace_once(out, MOS_ANCHOR_PROG_FRONT, MOS_NEW_PROG_FRONT, "mos:prognose_front")
    out = _replace_once(out, MOS_ANCHOR_PROG_RET, MOS_NEW_PROG_RET, "mos:prognose_ret")
    return out, True


def patch_wetter_page(src):
    if MARKER in src:
        return src, False
    out = _replace_once(src, PAGE_ANCHOR_CSS, PAGE_NEW_CSS, "page:css")
    out = _replace_once(out, PAGE_ANCHOR_K3, PAGE_NEW_K3, "page:k3")
    return out, True


TARGETS = (
    ("acars_wetter.py", patch_acars_wetter),
    ("wetter_mos.py", patch_wetter_mos),
    ("wetter_page.py", patch_wetter_page),
)


def atomic_write_preserve(path, content):
    st = os.stat(path)
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".patch_", dir=d)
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


def read_dashboard_port(app_dir):
    """Liest PORT=<Zahl> aus config.py (Standard 5000, nie 8000/8080)."""
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\s*PORT\s*=\s*(\d+)\b", line)
                    if m:
                        p = int(m.group(1))
                        if 1024 <= p <= 65535 and p != 8080:
                            return p
    except Exception:
        pass
    return 5000


def http_get_status(port, path, timeout=5.0):
    try:
        con = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            con.request("GET", path)
            resp = con.getresponse()
            resp.read(256)
            return resp.status
        finally:
            con.close()
    except Exception:
        return 0


def wait_http_ready(port, timeout_s=120.0):
    t0 = time.time()
    while time.time() - t0 <= timeout_s:
        if http_get_status(port, "/", timeout=3.0) == 200:
            return int(round(time.time() - t0))
        time.sleep(3.0)
    return None


def journal_tracebacks(since_str):
    try:
        p = subprocess.run(
            ["journalctl", "-u", SERVICE, "--since", since_str, "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=15
        )
        return sum(1 for ln in (p.stdout or "").splitlines() if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def verify_live(port, since_str):
    boot_s = wait_http_ready(port, 120.0)
    codes = {p: http_get_status(port, p, timeout=5.0) for p in CHECK_PATHS}
    tbs = journal_tracebacks(since_str)
    ok = boot_s is not None and all(v == 200 for v in codes.values()) and tbs == 0
    return ok, boot_s, codes, tbs


def restore_backups(backups):
    for orig_path, bak_path in backups:
        try:
            with open(bak_path, "r", encoding="utf-8") as fh:
                old = fh.read()
            atomic_write_preserve(orig_path, old)
        except Exception:
            pass


# =============================================================================
# Selbsttest (funktioniert auf Box /workspace/sta-audit UND auf Pi)
# =============================================================================
def run_selftest(app_dir):
    checks = []
    errors = []

    def ck(cond, msg):
        if cond:
            checks.append(msg)
        else:
            errors.append(msg)

    src_dir = app_dir if os.path.isfile(os.path.join(app_dir, "wetter_mos.py")) else "/workspace/sta-audit"
    tmp = tempfile.mkdtemp(prefix="wetter_radar_test_")
    try:
        # 1. Dateien in Temp kopieren und patchen
        for fname in ("acars_wetter.py", "wetter_mos.py", "wetter_page.py", "database.py"):
            sp = os.path.join(src_dir, fname)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(tmp, fname))

        orig_contents = {}
        for fname, fn in TARGETS:
            p = os.path.join(tmp, fname)
            ck(os.path.isfile(p), "Datei vorhanden: %s" % fname)
            if not os.path.isfile(p):
                continue
            src = open(p, "r", encoding="utf-8").read()
            orig_contents[fname] = src
            already = MARKER in src
            out, changed = fn(src)
            ck((not changed) if already else changed, "%s: Patch-Status ok" % fname)
            os.chmod(p, 0o644)
            atomic_write_preserve(p, out)
            ck((os.stat(p).st_mode & 0o777) == 0o644, "%s: Rechte erhalten (644)" % fname)
            # Idempotenz: 2. Lauf aendert nichts
            out2, changed2 = fn(out)
            ck((not changed2) and out2 == out, "%s: 2. Lauf idempotent" % fname)
            # py_compile
            py_compile.compile(p, doraise=True)
            ck(True, "%s: py_compile ok" % fname)

        # 2. Import aus Temp und Unit-Tests
        sys.path.insert(0, tmp)
        for mod in ("acars_wetter", "wetter_mos", "wetter_page"):
            sys.modules.pop(mod, None)
        import acars_wetter as aw
        import wetter_mos as wm
        import wetter_page as wp

        # 2a. Bestehende Modultests muessen weiter gruen sein
        aw_st = aw.selftest()
        ck("acarsWetter ok" in str(aw_st), "acars_wetter.selftest ok")
        wm_n, wm_err = wm.selftest()
        ck(wm_n >= 70 and not wm_err, "wetter_mos.selftest ok (%d, %s)" % (wm_n, wm_err))
        wp_st = wp.selftest()
        ck("selftest wetterPage ok" in str(wp_st), "wetter_page.selftest ok")

        # 2b. Kuerzel-DB Upsert + RAM-Cache + Uebersetzung
        db_dir = tempfile.mkdtemp(prefix="wr_db_")
        try:
            db_path = os.path.join(db_dir, "lagezentrum.db")
            con = sqlite3.connect(db_path)
            con.execute(aw._KZ_SQL_TAB)
            # Simuliere alte DB mit nur 1 Eintrag -> kuerzel_laden() muss automatisch nachfuellen
            con.execute("INSERT INTO luftfahrt_kuerzel VALUES ('CLSD','status','gesperrt','ICAO Doc 8400','2026-12-13')")
            con.commit()
            con.close()

            q = aw.kuerzel_laden(db_dir)
            st = aw.kuerzel_status()
            ck(q == "datenbank" and st["n"] == len(aw.KUERZEL) and len(aw.KUERZEL) >= 165,
               "luftfahrt_kuerzel auto-sync (%s, n=%d, soll=%d)" % (q, st["n"], st["soll"]))
            ck(aw.kz("betrieb", "DIV") == "Ausweichlandung" and aw.kz("betrieb", "ALTN") == "Ausweichflughafen"
               and aw.kz("betrieb", "PAX") == "Passagiere" and aw.kz("gebiet", "LKPR") == "Flughafen Prag",
               "neue verifizierte Kuerzel abrufbar")

            # Uebersetzung von Funk-Warntexten (Mehrwort + Einzelwort)
            t1 = aw.kuerzel_uebersetzen("SIGMET EDMM: EMBD TS SEV TURB SEV ICE FZRA RWY CLSD SNOWTAM")
            ck("Eingelagerte Gewitter" in t1 and "Schwere Turbulenzen" in t1 and "Starke Vereisung" in t1
               and "gefrierender Regen" in t1 and "Piste gesperrt" in t1 and "Pistenzustandsmeldung" in t1,
               "Funk-Uebersetzung Gefahren ok: %s" % t1)
            t2 = aw.kuerzel_uebersetzen("EDDN DIV ALTN EDDM EDDF LKPR 140 PAX")
            ck("Flughafen Nürnberg" in t2 and "Ausweichlandung" in t2 and "Ausweichflughafen" in t2
               and "Flughafen München" in t2 and "Flughafen Frankfurt" in t2 and "Flughafen Prag" in t2
               and "Passagiere" in t2, "Funk-Uebersetzung Flughaefen/Betrieb ok: %s" % t2)
            # Normaler deutscher Text darf NICHT beschaedigt werden
            de_ok = "Heute leichter Regen in Nürnberg, Sicht gut, kein Gewitter im Anmarsch."
            ck(aw.kuerzel_uebersetzen(de_ok) == de_ok, "deutscher Normaltext unveraendert")
        finally:
            shutil.rmtree(db_dir, ignore_errors=True)

        # 2c. 360-Grad-Sichtweiten- & Fronten-Radar
        T0 = 1797600000.0
        ring = [
            {"k": "ehs", "t": T0 - 60, "la": wm.HOME_LAT + 0.9, "lo": wm.HOME_LON, "wd": 0.0, "ws": 40.0, "a": 3000},     # N ~100 km
            {"k": "ehs", "t": T0 - 60, "la": wm.HOME_LAT, "lo": wm.HOME_LON + 0.8, "wd": 270.0, "ws": 50.0, "a": 2500},    # O ~58 km
            {"k": "hoehe", "t": T0 - 60, "la": wm.HOME_LAT - 1.1, "lo": wm.HOME_LON, "wd": 180.0, "ws": 120.0, "a": 3500}, # S ~122 km
            {"k": "ehs", "t": T0 - 60, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 1.5, "wd": 270.0, "ws": 110.0, "a": 4000},   # W ~108 km
        ]
        adsb_w = {"ok": True, "online": True, "t": T0, "schichten": [
            {"key": "tief", "wd": 270.0, "ws": 80.0, "a": 2000.0, "oat": 1.0, "n_t": 2},
            {"key": "mittel", "wd": 265.0, "ws": 100.0, "a": 4500.0},
        ]}
        rad = wm.sektor_radar(ring, adsb_w, {}, T0, wm.HOME_LAT, wm.HOME_LON)
        ck(rad["aktiv_sektor"] == "W" and rad["hoehenwind_dir"] is not None, "Anstroem-Sektor West erkannt: %s" % rad["aktiv_sektor"])
        ck(all(rad["sektoren"][s]["km"] > 40 for s in ("N", "O", "S", "W")), "alle 4 Sektoren > 40 km: %s" % rad["sektoren"])
        ck(rad["front"] is not None and rad["front"]["erkannt"] and rad["front"]["sektor"] == "W"
           and rad["front"]["zug_kmh"] == int(round(max(15.0, 110.0 * 0.6))) and not rad["blindflug_warn"],
           "West-Front mit Zugfaktor 0,6 erkannt: %s" % rad["front"])

        # Sued-Anstroemung mit Sued-Front + Sonde im Nord-Sektor
        adsb_s = {"ok": True, "online": True, "t": T0, "schichten": [{"key": "mittel", "wd": 180.0, "ws": 110.0, "a": 4000.0}]}
        sonden = {"S1": {"punkte": [{"lat": wm.HOME_LAT + 1.5, "lon": wm.HOME_LON, "t": T0 - 30}]}}
        rad_s = wm.sektor_radar([ring[2]], adsb_s, sonden, T0, wm.HOME_LAT, wm.HOME_LON)
        ck(rad_s["aktiv_sektor"] == "S" and rad_s["front"] is not None and rad_s["front"]["sektor"] == "S"
           and rad_s["sektoren"]["N"]["km"] >= 150, "Sued-Front + Sonden-Reichweite ok")

        # Blindflug-Warnung bei < 40 km im aktiven Sektor
        ring_nah = [{"k": "ehs", "t": T0 - 30, "la": wm.HOME_LAT, "lo": wm.HOME_LON - 0.2, "wd": 270.0, "ws": 45.0, "a": 2500}]
        rad_b = wm.sektor_radar(ring_nah, adsb_w, {}, T0, wm.HOME_LAT, wm.HOME_LON)
        ck(rad_b["blindflug_warn"] is True and rad_b["blindflug_text"] == wm.RADAR_BLIND_WARN
           and "Warnzeit < 1 Std." in rad_b["blindflug_text"], "Blindflug-Warnung < 40 km ok")

        # Kachel 3 Integration + HTML-Pruefung (keine Kachel-in-Kachel)
        ein = {"adsb": adsb_w, "acars_ring": ring}
        g = wm.berechnen(ein, T0)
        ck(g["ok"] and len(g["kachel3"]["zeilen"]) == 4 and "radar" in g["kachel3"], "berechnen liefert kachel3.radar + 4 Zeilen")
        html = wp.render_page("", g)
        ck("k3Radar" in html and "360°-Sichtweiten- & Fronten-Radar" in html and "rad-g" in html, "wetter_page HTML enthaelt 360-Grad-Radar")
        ck('class="card' not in html.split("function k3Radar")[1].split("function k3(")[0], "keine Kachel-in-Kachel in k3Radar")

        # Port-Lesetest
        p_tmp = os.path.join(tmp, "config.py")
        with open(p_tmp, "w", encoding="utf-8") as fh:
            fh.write("PORT = 5000\n")
        ck(read_dashboard_port(tmp) == 5000, "read_dashboard_port liest 5000")

        # Rollback-Test
        bak_dir = os.path.join(tmp, "bak")
        os.makedirs(bak_dir, exist_ok=True)
        baks = []
        for fname, orig in orig_contents.items():
            bp = os.path.join(bak_dir, fname + ".bak")
            with open(bp, "w", encoding="utf-8") as fh:
                fh.write(orig)
            baks.append((os.path.join(tmp, fname), bp))
        restore_backups(baks)
        ck(all(open(os.path.join(tmp, f), "r", encoding="utf-8").read() == o for f, o in orig_contents.items()),
           "Rollback stellt alle 3 Dateien byte-gleich wieder her")
    except Exception as e:
        errors.append("Ausnahme: %s: %s" % (type(e).__name__, e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return len(checks), errors, src_dir


def apply_patch(app_dir):
    if os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    staged = []
    backups = []
    changed_files = []

    try:
        for fname, fn in TARGETS:
            p = os.path.join(app_dir, fname)
            if not os.path.isfile(p):
                raise RuntimeError("Datei fehlt: %s" % p)
            src = open(p, "r", encoding="utf-8").read()
            out, changed = fn(src)
            staged.append((fname, p, src, out, changed))
            if changed:
                changed_files.append(fname)

        if not changed_files:
            port = read_dashboard_port(app_dir)
            codes = {p: http_get_status(port, p, timeout=5.0) for p in CHECK_PATHS}
            print("BEREITS AKTIV %s (keine Aenderung, Port %d, HTTP %s)" % (
                MARKER, port, " ".join("%s=%d" % (k, v) for k, v in codes.items())))
            return 0

        # Syntax vorab in Temp pruefen
        tmp_chk = tempfile.mkdtemp(prefix="wr_chk_")
        try:
            for fname, _p, _src, out, changed in staged:
                if changed:
                    tp = os.path.join(tmp_chk, fname)
                    with open(tp, "w", encoding="utf-8") as fh:
                        fh.write(out)
                    py_compile.compile(tp, doraise=True)
        finally:
            shutil.rmtree(tmp_chk, ignore_errors=True)

        # Backups sichern und atomar schreiben
        for fname, p, _src, out, changed in staged:
            if not changed:
                continue
            bak = os.path.join(BACKUP_DIR, "%s.%s.%s.bak" % (fname, MARKER, ts))
            shutil.copy2(p, bak)
            backups.append((p, bak))
            atomic_write_preserve(p, out)

        since_str = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=60)
        port = read_dashboard_port(app_dir)
        ok, boot_s, codes, tbs = verify_live(port, since_str)
        h_str = " ".join("%s=%d" % (k, v) for k, v in codes.items())
        if ok:
            print("OK %s: gepatcht [%s], Backups in %s, Port %d, Boot %s s, HTTP %s, Tracebacks %d" % (
                MARKER, ", ".join(changed_files), BACKUP_DIR, port, boot_s, h_str, tbs))
            return 0

        print("FEHLER nach Neustart (Port %d, HTTP %s, Tracebacks %d) - stelle zurueck" % (port, h_str, tbs))
        restore_backups(backups)
        since_rb = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        _ok2, _b2, codes2, tbs2 = verify_live(port, since_rb)
        print("Zurueckgestellt: HTTP %s, Tracebacks %d" % (
            " ".join("%s=%d" % (k, v) for k, v in codes2.items()), tbs2))
        return 1
    except Exception as e:
        print("FEHLER %s: %s: %s" % (MARKER, type(e).__name__, e), file=sys.stderr)
        if backups:
            restore_backups(backups)
            subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        return 1


def main():
    ap = argparse.ArgumentParser(description="Patch %s (360-Grad-Radar + verifizierte ICAO/WMO-Kuerzel)" % MARKER)
    ap.add_argument("--selftest", action="store_true", help="Nur Selbsttest ohne Systemaenderung")
    ap.add_argument("--app", default=DEFAULT_APP, help="App-Verzeichnis (Standard %s)" % DEFAULT_APP)
    args = ap.parse_args()
    if args.selftest:
        n_ok, errs, src_dir = run_selftest(args.app)
        if errs:
            for e in errs:
                print("  FEHLER:", e)
            print("SELFTEST FEHLER: %d ok, %d Fehler (Quelle %s)" % (n_ok, len(errs), src_dir))
            return 1
        print("SELFTEST OK: %d ok, 0 Fehler (Quelle %s)" % (n_ok, src_dir))
        return 0
    return apply_patch(args.app)


if __name__ == "__main__":
    sys.exit(main())
