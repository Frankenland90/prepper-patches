#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-acarswetter: Flugwetter, 7700-Sperre und Krisen-Hinweise in der ACARS-Kachel auf /adsb (Frank, 11.12.2026, Auswahl 1B/2A/3B).

acars_wetter.py  NEU. 7700-Sperre: Notfall nur bei ATC-/Freitext-Labels (RA, 80, 20, 25, 00, A6/B6, CPDLC) mit Schluesselwort,
                 H1-Wartungsdaten nie; Klartext-Grund mit Berliner Zeit und Entfernung/Richtung. RAM-Ringpuffer (500, 6 h)
                 fuer Hoehenwind, Temperatur, Boden-QNH, Holdings/Umleitungen, Vereisung; Sicherung alle 30 min und beim Beenden
                 (relStop + atexit) in lagezentrum.db (meta acars_wetter_ring), beim Start sofort geladen. Notfaelle und
                 Krisen-Warnungen ins Ereignis-Log (source acars, 15-min-Sperre, is_test=1: zaehlen nie fuer Lage/Alarm/Karte).
                 km/h, m ue. NN, hPa, °C; Standort gpsd 192.168.178.15:2947 (1 s, Cache 10 min) sonst fest 49.557802/11.155023, 431.8 m.
                 Schneefallgrenze < 700 m (EDDN), Inversion gegen Open-Meteo temperature_2m, 3-h-Trends, Front-Ankunft bei Westwind.
dashboard.py     Block acarsWetter nach /funkKachel: Einbau, relStop-Eintrag, eigene klappbare Zusatzinfo-Zeile unter den 5 Fluegen
                 (Schluessel adsb.acf__wetter). Lage, /api/lage_grund und Blinken bleiben unveraendert.
acars_kachel.py, acars_klar.py, database.py, zusatzinfo.py, prepper_sdr.py bleiben unveraendert (Hash-Pruefung).

Guards START/ENDE (START auch aus *.bak-*), Backup *.bak-acarswetter-<zeit>, atomar. Neustart nur prepper-dashboard, dann
/api/sysboot/status loading=false (max 240 s). Auto-Rollback bei 5xx, Lage veraendert, Traceback, Block nicht aktiv.
Keine Seriennummern und keine Funkinhalte in Ausgaben. Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "acarswetter"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
D_SDR = "prepper-sdr"   # nur fuer die Seriennummern-Maske/Ausgabe; wird NICHT neu gestartet
URL = os.environ.get("ACARSWETTER_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("ACARSWETTER_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
RUN = None
GEHEIM = set()

DASH = "dashboard.py"
AW = "acars_wetter.py"
FF = "flugfunk.py"
DATEIEN = (DASH, AW)
NUR_LESEN = {
    'acars_kachel.py': ('85f7a86dd8f1192a8ac69bede67e649374ec3cf53ad777a78e3b6edefc3b860e', 48026),
    'acars_klar.py': ('f368592f3d31f2d8e855ed732ade6a15a4772be9683dd24955ed26526503cf49', 37817),
    'database.py': ('2754d0bdddca940046a357b8b304e833736f11b5b880a0314e680fa8b71a721d', 85123),
}
NUR_LESEN_HINWEIS = ("zusatzinfo.py", "atis_kachel.py", "eddn_atis.py")

START = {
    DASH: ('136792cba61732adebffce0f62f6d97c59db7601bf171c5f9886e5d84e14ca45', 1573137),
    AW: None,
}
ENDE = {
    DASH: ('2c21b15b71ce0e21e646c41bd074de7105712678a5cb77eb0490f5d1b3631f7d', 1574698),
    AW: ('fa5cd596fdd717f139b4fd2a25d63329f8cf4fb7e6e19413e24199175cccac99', 59008),
}

SEITEN = ["/", "/adsb", "/funk", "/pi", "/energie", "/umwelt", "/system", "/karte", "/mesh", "/zuhause"]
APIS = ["/api/acars", "/api/atis", "/api/flugfunk", "/api/lage_grund", "/api/zusatzinfo/status", "/api/sdr/status"]

DASH_ANKER = "# ===== /funkKachel =====\n"
AW_MARKE = "# ===== acarsWetter:"
AW_BLOCK = '# ===== acarsWetter: Flugwetter, 7700-Sperre und Krisen-Hinweise der Datalink-Kachel (/adsb, eigene Zusatzinfo-Zeile unter den Fluegen); nur lokal, sendet nichts, Lage unveraendert =====\n# Ereignisse source=acars mit is_test=1: zaehlen nie fuer Lage, Alarm, Karte oder Verlauf (Entscheidung 2A). Bodentemperatur nur Open-Meteo (1B).\ntry:\n    if "_ak" not in globals() or not getattr(_ak, "_klar_aktiv", False):\n        raise RuntimeError("acars_kachel/acars_klar nicht geladen")\n    import acars_wetter as _aw\n    import atexit as _aw_atexit\n\n    def _aw_boden():\n        try:\n            w = (globals().get("data_store") or {}).get("wetter") or {}\n            v = w.get("value") if isinstance(w, dict) else None\n            return v.get("temp") if isinstance(v, dict) else None\n        except Exception:\n            return None\n\n    def _aw_relstop():\n        return _aw.beenden()\n\n    _aw_st = _aw.selftest()\n    _aw_in = _aw.install(_ak, globals().get("_akl"), globals().get("_SDR_BASE") or "/home/fmg/prepper-dashboard", _aw_boden)\n    _aw_rs = "relStop fehlt"\n    if isinstance(globals().get("RS_ITEMS"), list):\n        if not any(n == "acarsWetter Ringpuffer" for n, f in RS_ITEMS):\n            RS_ITEMS.append(("acarsWetter Ringpuffer", _aw_relstop))\n        _aw_rs = "relStop"\n    _aw_atexit.register(_aw.beenden)\n    print("acarsWetter aktiv: %s; %s; Sicherung %s + atexit" % (_aw_st, _aw_in, _aw_rs), flush=True)\nexcept Exception as _aw_e:\n    print("acarsWetter FEHLER: %s: %s" % (type(_aw_e).__name__, _aw_e), flush=True)\n# ===== /acarsWetter ====='
AW_B64 = """eNrVfU1z28iS4F2/oh46egy0QYofoj7oZjtoibI11ldLtN1ttYYBEuDHIwmyAdCUZSliDxsbe9uI2dvEbuweNmL3+E5v9jCn7n8y
f2D3J2xmVhVQBYAS7fZMzPZ7tkGgKisrKysrMysr6xtW+K7AejN35A/qbBH1C7v4ZsMwDKfnBGFn6UWRF9TZ4WQx4M9s4bvsdTAK
Pb/wauQvPXhiziJkzf3mxeXm24PjCusvoJw78tiBEzmTkT8uvHZ6Q28C5fps03HDLjPPnbEXMWqFA7bZYeD4Y1YuF8uVYqVU2baK
Gxuni4BNZmNnYjNo0YUq/qg3jEKbjb2Rz068cMgfPXbpBSPP9xfTqRf48uXFbBh5N5HHoHBzEQ6crucz87f/yWqs3T64fAltFNjO
TqlUuJx7QeDV2eks6juTCTP/73/7h/9lMR8Q6Hoj1mzvFzYPA2+E4ArHAGcSMvOiabPdks0q+KdmsxL829zefLFts/3zg+N9i01H
EbvsDScLLwy9yXIWRM/Yq3LhnRNEC38Quk4ECPkjD/G4aJ4ULmAo5ot+Hyhout6vC49NnZsJlKkh7G02tDh5X828oecvR75rs7Y3
BeSdaAFEfDFzYWR+PH1lM2zDC6Ftb9T3/M03U3jARj2gzlsPuhLCj2cbjF0CSb0AfjDouMeqJcDap4GGnk/ZCw8pD2QLvMllNJtv
As43o8hCmk6cgXfr+VGwmBZdGNapFzlM5Z1OAB2ybA7pMgKUWDjrAxnYwJs4ABY73oIh9TjlPcBgU/AXdMAnfKGlkLUA44E/CgvH
swEzvQ/QKrBBOFsEPY83abNyrQCoi7Fkf/aIcTdfQt9cq8hGYQcIEjXKdeRO6HhrBJg73sBjt443nPCR4PQ9ho7BWE6cYGqz10hJ
BpQNkHATZGMHSBLA70vkCKBNC7ABKo5cJGOlWSfGIV4nFoOWhrzkeLoJLDtlC6/ITk9tNjx3bPbbX/afsQvkbKi+CbBg/H0akC4S
zXeRYOZgHrqsvFcplrd3i+Ud+FOrV/a2dqDfDDq/j5OMlWn0ngFh/DBifegvIUB8EcWMQujhtD2bA6FPvMibseSr16lMmeuFMIHD
YXfmBG6Y6mH5BUAFMbHRD2ZT1un0F1Stw0bTOeLq+P4scqIRILGxId71ZjC2Pf5OvPozYCmfp040lM+zuETgyadw1gORIX9Fw8Bz
UG7FL0ZTj2ODcwp/SVzk742Nt62Ly6OzU9ZghiJ5CmVj49XZSatzePQTfDK39oq12s5uqWKTMKrVSpWqxUs0j9udEyizVS0Xdzde
nl8eYAVDHxMDZAGMioXfO+2jk9bZm3bnEgqWiyV6t9/cf9WiN9ul0sbF0enLzkkTm67Jn/SNfceqWODytHnO6+/KX69bP8edUCea
sXHQOnjDS+9B4dbb1mkbSrf4K5jZ37Hd7S340j7af82BVuDHRev0gJeQjb46Oz7oHLZOL9uti6Tx1sHBqSDR1t7uDhGotLNbtjZA
PnaOmy9ax1gWhgGEQuhF5ifjogn0MHZL+HeF/40UMkr03NzGv19sG/fWxmW72YbRaWELn2B2MmZge0Y9pz2bvp3Qt91itVbdpW87
u9vy2yF+q5WKpWq1CkK6WNspbYtPl6La9u7ens32ipVKpWTZcYvnVLNc3KpU4TMuRtXtLVH1BX2rFKvb24hNtVgD+OLba9Hi7nYN
6u0Uy1uVHfHpWICs7O7BKrFd3Nne3lVafEWfq8XtamkLEdrb3a2ImvuiZrla2aUGd7Z3xLcfT0SDld3dPer+bm1LtPjjgSDb3u7W
Fn3bru5WZZPHr88vRN1yqYRwt4oVGHWse3z27p2gT7lcAtKVt4u17b0d8Y3Tbqe4s4dkBXxKpS0iwPHl+1fi29Y2yiQg+dZeJenl
3zbFZ+gdNgl4V/dqHN2Tpmhyq1Kr0re9all05fCV7MoWcsAOYFrdo0/Hxz+JT9sVxGYb1IYtGKmN+42XF2+ApVvIq9T+N8xMVmGb
XYDMvwG5PkHBfhPZIGQXfc9iLJhFUAeXfqkI2LhQdeHlP//Df/8///s/MX1tIuCmMXU+us5HYOXA+KV70vz5oPnzL13k7ONFPwJJ
iMskM/kHC99DO4YgjWnMHR/+L2qfN09/Cb/DvwnAAU7rCawMoM9E4dSbkPg14TuDP1lY4a+ozQhYlz++ab57bT6vg0yxngNY/Mbh
tkHZCuczXMUKoqegB3pM1M4A3X4A6LYEerjwx7CocP1pn8AhV+XBqz0Arybh4UL4+z8NUTUJOXa1HOw8UPgGAljrpHXxsnW6L8gv
lTkvGE9+/x+4hsYFslhNPXfUcyZyFFsHR/vNYw7nBD7djkD5QEUpVhEdH5bVwM0AAgVCQoFuHb5pHUOvYO7cwR94whd3J0en2OWT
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"""


class Stop(Exception):
    pass


def jetzt():
    return UHR() if UHR is not None else time.time()


def schlaf(s):
    if SCHLAF is not None:
        SCHLAF(s)
    else:
        time.sleep(s)


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        try:
            return datetime.fromtimestamp(jetzt(), ZoneInfo("Europe/Berlin"))
        except Exception:
            pass
    return datetime.fromtimestamp(jetzt())


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


def lokal_text(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def merke_geheim(*werte):
    for w in werte:
        if isinstance(w, (str, int)) and not isinstance(w, bool):
            s = str(w).strip()
            if len(s) >= 4:
                GEHEIM.add(s)
                GEHEIM.add(s.upper())
                GEHEIM.add(s.lower())


def geheim_aus_dateien(root):
    """Seriennummern aus den Konfigurationen merken (nur zum Maskieren der Ausgabe)."""
    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn|serials?", str(k)) and isinstance(v, (str, int)):
                    merke_geheim(v)
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)
    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as h:
                walk(json.load(h))
        except Exception:
            pass
    try:
        txt = open(os.path.join(root, FF), encoding="utf-8").read()
        m = re.search(r'^SERIAL = "([0-9A-Za-z]{4,})"', txt, re.M)
        if m:
            merke_geheim(m.group(1))
    except Exception:
        pass


def maske(text):
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name in ("journalctl", "pgrep") or (name == "systemctl" and len(cmd) >= 3 and (
        cmd[1] == "show" or (cmd[1] == "restart" and cmd[2] == D_DASH)))
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] == D_DASH:
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:3]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""



# ---------------------------------------------------------------- Patch
def _b64(name, raw):
    d = zlib.decompress(base64.b64decode("".join(raw.split()))).decode("utf-8")
    if stand(d) != ENDE[name]:
        raise Stop("STOP eingebettetes %s beschaedigt" % name)
    return d


def patch_dashboard(text):
    if text.count(AW_MARKE) == 1 and AW_BLOCK in text:
        return text, ["dashboard.py bereits auf acarswetter"]
    if text.count(DASH_ANKER) != 1 or AW_MARKE in text:
        raise Stop("STOP %s: Marke /funkKachel nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(DASH_ANKER)))
    neu = text.replace(DASH_ANKER, DASH_ANKER + AW_BLOCK + "\n", 1)
    return neu, ["Block acarsWetter: 7700-Sperre, Ringpuffer + relStop, Zusatzinfo-Zeile Wetter & Lage unter den Fluegen (adsb.acf__wetter)"]


def patch_text(name, text):
    if name == DASH:
        return patch_dashboard(text)
    if name == AW:
        return _b64(AW, AW_B64), ["neu: Flugwetter-Uebersetzer, Notfallgrund, Trends, Ereignis-Log (source acars, Lage unberuehrt)"]
    raise Stop("STOP unbekannte Datei %s" % name)


def _lesen(pf):
    """-> Bytes oder None (Datei fehlt)."""
    if not os.path.isfile(pf):
        return None
    with open(pf, "rb") as fh:
        return fh.read()


def _stand_von(raw):
    return None if raw is None else (sha256(raw), len(raw))


def start_kopien(root, name):
    """START-Stand: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann (nur Tests) ACARSWETTER_START_DIR.
    Fuer die neue Datei (START None) ist 'fehlt' der START-Stand -> [] bzw. ["<fehlt>"]."""
    if START[name] is None:
        return ["<fehlt>"] if not os.path.exists(os.path.join(root, name)) or _stand_von(_lesen(os.path.join(root, name))) == ENDE[name] else []
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    extra = os.environ.get("ACARSWETTER_START_DIR")
    if extra:
        kand.append(os.path.join(extra, name))
    treffer = []
    for cand in kand:
        try:
            raw = _lesen(cand)
            if raw is not None and (sha256(raw), len(raw)) == START[name]:
                treffer.append(cand)
        except Exception:
            pass
    return treffer


def basis_pruefen(root):
    fehl = []
    for name in DATEIEN:
        got = _stand_von(_lesen(os.path.join(root, name)))
        if got == ENDE[name]:
            continue
        if START[name] is None:
            if got is not None:
                fehl.append("%s existiert schon mit fremdem Stand %s/%d" % (name, got[0][:16], got[1]))
            continue
        if got is None:
            fehl.append("%s fehlt" % name)
        elif got != START[name]:
            fehl.append("%s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (name, got[0][:16], got[1], START[name][0][:16], START[name][1], ENDE[name][0][:16], ENDE[name][1]))
    for name, soll in NUR_LESEN.items():
        got = _stand_von(_lesen(os.path.join(root, name)))
        if got != soll:
            fehl.append("%s (bleibt unveraendert) Stand %s, erwartet %s/%d" % (name, ("%s/%d" % (got[0][:16], got[1])) if got else "fehlt", soll[0][:16], soll[1]))
    if fehl:
        raise Stop("STOP Hash-Guard: " + "; ".join(fehl))
    for name in NUR_LESEN_HINWEIS:
        if not os.path.isfile(os.path.join(root, name)):
            ausgabe("Hinweis: %s fehlt (nur Anzeige betroffen)" % name)


def berechne(root):
    neu, info, raws, stands = {}, [], {}, {}
    schon = True
    for name in DATEIEN:
        raw = _lesen(os.path.join(root, name))
        raws[name] = raw
        stands[name] = _stand_von(raw)
        if stands[name] == ENDE[name]:
            neu[name] = raw.decode("utf-8")
            info.append("%s schon neuer Stand %s/%d" % (name, ENDE[name][0][:16], ENDE[name][1]))
            continue
        schon = False
        t2, inf = patch_text(name, raw.decode("utf-8") if raw is not None else "")
        neu[name] = t2
        info.extend("%s: %s" % (name, x) for x in inf)
        h, n = stand(t2)
        if (h, n) != ENDE[name]:
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (name, h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
        compile(t2, name, "exec")
    return neu, info, raws, stands, schon


def rollback_quellen(root):
    """Fuer den schon-angewandt-Pfad: dashboard.py START aus *.bak-*; acars_wetter.py -> None (= Datei entfernen)."""
    raws, backups = {}, {}
    try:
        bak = [p for p in start_kopien(root, DASH) if os.path.basename(p).startswith(DASH + ".bak-")]
        if not bak:
            return {}, {}
        raws[DASH] = _lesen(bak[0])
        backups[DASH] = bak[0]
        raws[AW] = None
        backups[AW] = "(neu - Rollback entfernt die Datei)"
        return raws, backups
    except Exception as exc:
        ausgabe("Hinweis: Backup-Suche fehlgeschlagen: %s" % type(exc).__name__)
        return {}, {}


def _rueckbau(root, alt):
    for name, raw in alt.items():
        pf = os.path.join(root, name)
        try:
            if raw is None:
                if os.path.exists(pf):
                    os.replace(pf, pf + ".bak-%s-entfernt-%s" % (KENNUNG, stempel()))
                ausgabe("Rollback %s entfernt (als .bak-%s-entfernt-* abgelegt)" % (name, KENNUNG))
            else:
                schreibe(pf, raw)
                ausgabe("Rollback %s sha16 %s" % (name, sha256(raw)[:16]))
        except Exception as exc:
            ausgabe("Rollback %s fehlgeschlagen: %s" % (name, type(exc).__name__))


def sichern(pfad):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, stempel())
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for pth in sorted(x for x in os.listdir(ordner) if x.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, pth))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten):
    st = os.stat(pfad) if os.path.exists(pfad) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as h:
        h.write(raw)
        h.flush()
        os.fsync(h.fileno())
    if st is not None:
        shutil.copymode(pfad, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError:
            pass


def _show(dienst, props):
    d = {}
    rc, out = lauf(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def unit_props(dienst):
    return _show(dienst, ["ActiveState", "SubState", "NRestarts", "MainPID"])


def restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"] and before.get("ts") == after.get("ts"):
        return False
    return after.get("active") in ("active", "activating", "reloading") or (not after.get("active") and not before.get("active"))


def restart_dienst(dienst):
    if dienst != D_DASH:
        raise RuntimeError("Dienst %s darf nicht neu gestartet werden" % dienst)
    before = unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap(dienst)):
            ausgabe("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def hole(pfad, timeout=8):
    if HOLE is not None:
        return HOLE(pfad, timeout)
    try:
        req = urllib.request.Request(URL + pfad, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return str(e.code), body
    except Exception:
        return "000", b""


def json_von(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "{}"))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def text_von(body):
    return body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


def lage_stand():
    code, body = hole("/api/lage_grund", END_TIMEOUT)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dienst(dienst, seit_epoch):
    rc, out = lauf(["journalctl", "-u", dienst, "--since", lokal_text(seit_epoch), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    if rc != 0:
        return None
    return out.splitlines()


def journal_pruefen(zeilen, dienst):
    if zeilen is None:
        return "Journal %s nicht lesbar" % dienst, 0
    treffer = [z for z in zeilen if "Traceback" in z or "TRACEBACK" in z]
    if treffer:
        return "Journal %s seit Neustart: Traceback (%d)" % (dienst, len(treffer)), len(treffer)
    return "Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)), 0


def endpruefung(pfade, vorher):
    fehler, info = [], []
    for p in pfade:
        codes, ok, saw5 = [], False, False
        for _i in range(END_VERSUCHE):
            code, _b = hole(p, END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif vorher.get(p) == "200" and not ok:
            fehler.append("%s nach Neustart dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
    return fehler, info



def boot_messung(pfade, dauer):
    t0 = jetzt()
    counts = dict((p, {"000": 0, "200": 0, "anderes": 0}) for p in pfade)
    loading = None
    while True:
        for p in pfade:
            code, _b = hole(p, 8)
            d = counts[p]
            d["000" if code == "000" else ("200" if code == "200" else "anderes")] += 1
        code, body = hole(STATUS_API, 8)
        loading = None
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if jetzt() - t0 >= dauer:
            break
        schlaf(SEITE_PAUSE_S)
    dt = jetzt() - t0
    zeilen = []
    for p in pfade:
        d = counts[p]
        teile = ["%s:%d" % (k, d[k]) for k in ("000", "200", "anderes") if d[k]]
        zeilen.append("  Boot %-24s %s" % (p, " ".join(teile) or "-"))
    return dt, loading is False, zeilen



def funktion_pruefen():
    """Nach dem Dashboard-Neustart: Wetter-Zeile in /api/acars und /adsb. -> (fehler, texte). Fehler -> Rollback."""
    fehler, texte = [], []
    code, body = "000", b""
    for _i in range(3):
        code, body = hole("/api/acars", END_TIMEOUT)
        if code == "200":
            break
        schlaf(SEITE_PAUSE_S)
    j = json_von(body)
    if code != "200" or not isinstance(j.get("wetter"), dict):
        fehler.append("/api/acars %s ohne wetter - Block acarsWetter nicht aktiv" % code)
    else:
        w = j["wetter"]
        texte.append("  /api/acars: %s Fluege; Wetter & Lage: %s Werte, %d Zeilen%s" % (
            j.get("fluege_n"), w.get("n"), len(w.get("zeilen") or []), " (Hinweis aktiv)" if (w.get("rot") or w.get("gelb")) else ""))
    code, body = hole("/adsb", END_TIMEOUT)
    if code == "200":
        t = text_von(body)
        if 'id="acarsBox"' in t:
            if t.count('id="acWetter"') != 1:
                fehler.append("/adsb Wetter-Zeile %dx" % t.count('id="acWetter"'))
            if "acF" not in t:
                fehler.append("/adsb ACARS-Kachel ohne Flug-Darstellung")
        a, c = t.find("<!--atis-->"), t.find("<!--acars-->")
        if a >= 0 and c >= 0:
            texte.append("  /adsb: ATIS %s ACARS, Wetter-Zeile unter den Fluegen" % ("vor" if a < c else "NACH (WARNUNG)"))
        else:
            texte.append("  WARNUNG /adsb: ATIS- oder ACARS-Marker fehlt (Kachel nicht geladen?)")
    return fehler, texte


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    geheim_aus_dateien(root)
    basis_pruefen(root)
    neu, info, raws, stands, schon = berechne(root)
    for name in DATEIEN:
        h1, n1 = stand(neu[name])
        if stands[name] is None:
            ausgabe("%s neu sha256 %s bytes %d" % (name, h1, n1))
        else:
            ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, stands[name][0][:16], h1[:16], h1, stands[name][1], n1))
    for z in info:
        ausgabe(z)
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur prepper-dashboard neu starten (Lage bleibt)."
                % (", ".join(n for n in DATEIEN if stands[n] != ENDE[n]) or "nichts (schon angewandt)"))
        return 0
    if schon and kein:
        ausgabe("Code schon angewandt; --kein-neustart: Dienst laeuft weiter")
        return 0
    backups = {}
    if schon:
        raws, backups = rollback_quellen(root)
        if backups:
            for name, p in backups.items():
                ausgabe("Rollback-Quelle %s: %s" % (name, os.path.basename(p)))
        else:
            raws = {}
            ausgabe("Hinweis: kein passendes Backup fuer Rollback gefunden")
    else:
        geschrieben = []
        try:
            for name in DATEIEN:
                if stands[name] == ENDE[name]:
                    continue
                pf = os.path.join(root, name)
                if stands[name] is not None:
                    bak = sichern(pf)
                    backups[name] = bak
                    ausgabe("Backup %s" % bak)
                schreibe(pf, neu[name])
                geschrieben.append(name)
                ausgabe("geschrieben %s sha256 %s bytes %d" % (name, stand(neu[name])[0], stand(neu[name])[1]))
        except Exception as exc:
            _rueckbau(root, dict((n, raws[n]) for n in geschrieben))
            raise Stop("STOP Schreiben fehlgeschlagen (%s) - zurueckgesetzt" % type(exc).__name__)
        raws = dict((n, raws[n]) for n in DATEIEN if stands[n] != ENDE[n])
    if kein:
        ausgabe("--kein-neustart: Dashboard laeuft mit dem alten Code weiter bis: sudo systemctl restart prepper-dashboard (oder dieses Skript ohne Option)")
        return 0
    pfade = list(SEITEN) + list(APIS)
    vorher = {}
    if live:
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher = messen(pfade, 15)
        for p in pfade:
            ausgabe("  Vorher %-24s %s" % (p, vorher.get(p)))
        pr = unit_props(D_DASH)
        ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")

    def zurueck(grund):
        if raws:
            _rueckbau(root, raws)
            restart_dienst(D_DASH)
        raise Stop("STOP %s - Rollback" % grund)

    seit_d = jetzt()
    if restart_dienst(D_DASH) != 0:
        zurueck("Neustart prepper-dashboard fehlgeschlagen")
    if live:
        ausgabe("Messung Boot-Phase: bis loading=false oder %d s ..." % boot_max)
        dt, ok_load, zeilen = boot_messung(SEITEN + APIS, boot_max)
        for z in zeilen:
            ausgabe(z)
        ausgabe("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, einfo = endpruefung(pfade, vorher)
        for z in einfo:
            ausgabe(z)
        ff, ft = funktion_pruefen()
        for z in ft:
            ausgabe(z)
        fehler += ff
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
            ausgabe("  STOP Lage veraendert")
        else:
            ausgabe("  Lage /api/lage_grund %s (vorher %s): unveraendert" % (lage1[0], lage0[0]))
        zd = journal_dienst(D_DASH, seit_d)
        msg, ntb = journal_pruefen(zd, D_DASH)
        ausgabe("  " + msg)
        if ntb:
            fehler.append(msg)
        if zd is not None:
            if any("acarsWetter FEHLER" in z or "acarsKlar FEHLER" in z or "acarsKachel FEHLER" in z for z in zd):
                fehler.append("Dashboard meldet acarsWetter/acars FEHLER")
            elif any("acarsWetter aktiv:" in z for z in zd):
                ausgabe("  'acarsWetter aktiv:' im Journal")
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-dashboard; prepper-sdr unberuehrt. Laufzeit %d s" % int(jetzt() - t0))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _py(cwd, args, timeout=300):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        r = subprocess.run([sys.executable] + args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "Zeitueberschreitung"
    except OSError as exc:
        return 127, type(exc).__name__


_T_MOD = r"""
import json, os, sys, tempfile, time
import acars_kachel as a, acars_klar as k, acars_wetter as w, database as db
print(w.selftest())
print(k.install(a))
base = tempfile.mkdtemp(prefix="aw-base-")
now = time.time()
# Altbestand wie von prepper-sdr geschrieben (alte Regel: H1 mit 7700 = rot)
a.schreiben(base, {"timestamp": now - 300, "label": "H1", "flight": "DLH9X", "text": "#M1BBSM 7700 0123,4567,8910,1112,1314"}, "acars", now)
a.schreiben(base, {"timestamp": now - 200, "label": "80", "flight": "EWG7AB", "text": "MAYDAY MAYDAY ENG FAIL POS N4926 E01000"}, "acars", now)
a.schreiben(base, {"timestamp": now - 3 * 3600 + 60, "label": "5U", "flight": "DLH2", "text": "EDDN 110950Z 27010KT 9999 01/M03 Q1011"}, "acars", now)
a.schreiben(base, {"timestamp": now - 100, "label": "5U", "flight": "DLH1", "text": "EDDN 111250Z 27015KT 9999 M02/M05 Q1006"}, "acars", now)
alt = [r for r in a.laden(base, now) if r["flight"] == "DLH9X"][0]
assert alt["rot"], "Vorbedingung: alter Stand markiert H1-7700 rot"
karte0 = a.KARTE
print(w.install(a, k, base, lambda: -1.5, start_faden=False))
assert w.install(a, k, base) == "acarsWetter schon aktiv"
assert a.HOME == w.HOME_FIX and a._dist(49.4987, 11.0781)[1] == "SW"
st = a.status(base, adsb_idx={}, interessant_filter=True, now=now)
fl = dict((g["id"], g) for g in st["fluege"])
assert not fl["DLH9X"]["rot"] and "Notfall" not in json.dumps(fl["DLH9X"]["zeilen"], ensure_ascii=False), fl["DLH9X"]
assert fl["EWG7AB"]["rot"] and fl["EWG7AB"]["zeilen"][0]["klar"] == "🚨 Luftnotlage (MAYDAY)" and st["lvl"] == "rot"
assert fl["DLH1"]["zeilen"][0]["klar"].startswith("Bodenwetter EDDN · 1006 hPa")
we = st["wetter"]
txt = json.dumps(we, ensure_ascii=False)
assert we["fk"] == "acf__wetter" and we["rot"] and "🚨 EWG7AB: Luftnotlage (MAYDAY) · 85 km W" in txt and "Luftdrucksturz EDDN" in txt, txt
assert "Boden 432 m (Open-Meteo): -1,5 °C" in txt and all(z.get("zeit") for z in we["zeilen"]), txt
assert st["fluege_n"] == 4 and st["fenster_h"] == 6 and "acF" in a.KARTE
# Ringpuffer klein, Snapshot + Ereignis-Log ueber lagezentrum.db
for i in range(600):
    w.ring_add([{"t": now - i, "k": "hoehe", "a": 10668, "wd": 270.0, "ws": 222.2, "tc": -52.0, "la": 49.55, "lo": 9.1234, "f": "DLH1234567"}], now)
assert len(w.ring_liste(now)) == 500 and len(json.dumps(w.ring_liste(now))) < 100 * 1024
assert w.sichern(base, now=now).startswith("gespeichert (500 Werte")
assert w.laden(base, now=now) == 500
n = w.protokollieren(a.laden(base, now), {}, a, now, base)
assert n >= 2 and w.protokollieren(a.laden(base, now), {}, a, now + 60, base) == 0
p = os.path.join(base, "lagezentrum.db")
assert db.active_events(now, p) == [] and db.recent_events(10, p) == [], "acars darf nie aktiv/sichtbar sein"
assert all(e["source"] == "acars" and e["is_test"] == 1 for e in db.recent_events(50, p, include_test=True))
# Kachel-HTML/JS (3B): Zeile unter den Fluegen, eigener Schluessel, Aufraeumen laesst ihn stehen
html = a.seite("<html><body><p>x</p></body></html>")
i_l, i_w, i_v = html.index('id="acListe"'), html.index('id="acWetter"'), html.index('id="acVerkehr"')
assert i_l < i_w < i_v and html.count('id="acWetter"') == 1 and 'da[ZK+"acf__wetter"]=1' in html and "function wetter(w)" in html
assert w.karte_patch(a.KARTE) == a.KARTE and w.karte_patch("kaputt") == "kaputt"
kt = a.KARTE
open("ak.js", "w").write(kt[kt.index('<script id="acars-js">') + len('<script id="acars-js">'):kt.rindex("</script>")])
print("AWOK")
"""

_T_BLOCK = r"""
import io, contextlib
src = open("dashboard.py", encoding="utf-8").read()
i = src.index("# ===== acarsWetter:")
k = src.index("# ===== /acarsWetter =====") + len("# ===== /acarsWetter =====")
blk = src[i:k]
import acars_kachel as _ak, acars_klar as _akl
_akl.install(_ak)
import acars_wetter as _aw
_aw.faden_start = lambda *x, **y: False
RS_ITEMS = [("uplinkDetect uplink_state.json", lambda: "x")]
data_store = {"wetter": {"value": {"temp": 2.5}}}
g = {"_ak": _ak, "_akl": _akl, "_SDR_BASE": __import__("tempfile").mkdtemp(), "RS_ITEMS": RS_ITEMS, "data_store": data_store, "__name__": "awblock"}
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    exec(compile(blk, "acarsWetter", "exec"), g)
out = buf.getvalue()
assert "acarsWetter aktiv:" in out and "FEHLER" not in out, out
assert [n for n, f in RS_ITEMS] == ["uplinkDetect uplink_state.json", "acarsWetter Ringpuffer"], RS_ITEMS
assert _aw.boden_temp() == 2.5
assert RS_ITEMS[1][1]().startswith("gespeichert")
g2 = {"__name__": "awblock2"}
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    exec(compile(blk, "acarsWetter", "exec"), g2)
assert "acarsWetter FEHLER" in buf.getvalue(), "ohne acars_kachel muss der Block still melden"
print("BLOCKOK")
"""


def _modul_tests(neu, root):
    d = tempfile.mkdtemp(prefix="acarswetter-mod-")
    try:
        for name in DATEIEN:
            with open(os.path.join(d, name), "w", encoding="utf-8") as h:
                h.write(neu[name])
        fehlt = []
        for name in list(NUR_LESEN) + list(NUR_LESEN_HINWEIS):
            q = os.path.join(root, name)
            if os.path.isfile(q):
                shutil.copy2(q, os.path.join(d, name))
            elif name in NUR_LESEN:
                fehlt.append(name)
        _ck(not fehlt, "Pi-Dateien fehlen fuer Modultests: %s" % ", ".join(fehlt))
        ausgabe("  Modultest-Ordner: %s" % ", ".join(sorted(os.listdir(d))))
        rc, out = _py(d, ["-c", _T_MOD], 300)
        _ck(rc == 0 and "AWOK" in out, "acars_wetter Modultest: %s" % maske(out[-600:]))
        ausgabe("  acars_wetter Modultest (7700-Sperre, Ring, Snapshot, 15-min-Sperre, Trends, Kachel) %s" % ("ok" if rc == 0 and "AWOK" in out else "FEHLER"))
        rc2, out2 = _py(d, ["-c", _T_BLOCK], 300)
        _ck(rc2 == 0 and "BLOCKOK" in out2, "Dashboard-Block acarsWetter: %s" % maske(out2[-600:]))
        ausgabe("  Dashboard-Block acarsWetter %s" % ("ok" if rc2 == 0 and "BLOCKOK" in out2 else "FEHLER"))
        nd = shutil.which("node")
        if nd and rc == 0 and os.path.isfile(os.path.join(d, "ak.js")):
            r = subprocess.run([nd, "--check", os.path.join(d, "ak.js")], capture_output=True, text=True, timeout=60)
            _ck(r.returncode == 0, "JS ak.js: %s" % (r.stderr or "")[:200])
            ausgabe("  JS-Syntax (node --check) %s" % ("ok" if r.returncode == 0 else "FEHLER"))
        elif not nd:
            ausgabe("  Hinweis: node fehlt - JS-Syntax nicht geprueft (kein Kriterium)")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _neue_seite(p, mode):
    if p == "/adsb":
        w = "" if mode == "nowx" else '<div id="acWetter"></div>'
        return ('<html><body><!--atis--><div id="atisBox"></div><!--/atis--><!--acars--><div id="acarsBox"></div>' + w +
                '<script id="acars-js">acF</script><!--/acars--></body></html>').encode("utf-8")
    return b"<html><body>neu</body></html>"


def _fake_live(tmp, mode="200", dry=False, kein=False):
    """Live-Pfad mit Fake-RUN/HOLE, stumm. mode: 200 | 500 | nowx | tb | lage | apiold."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"n": {D_DASH: 0}, "pid": {D_DASH: 20}, "out": ""}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        args = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        name = os.path.basename(args[0])
        if name == "systemctl" and args[1] == "show":
            d = args[2]
            return 0, "MainPID=%s\nActiveEnterTimestamp=T%s\nActiveState=active\nSubState=running\nNRestarts=0\n" % (state["pid"].get(d, 1), state["pid"].get(d, 1))
        if name == "systemctl" and args[1] == "restart":
            state["n"][args[2]] = state["n"].get(args[2], 0) + 1
            state["pid"][args[2]] = state["pid"].get(args[2], 1) + 1
            return 0, ""
        if name == "journalctl":
            tb = "Traceback (most recent call last):\n" if mode == "tb" and state["n"][D_DASH] == 1 else ""
            return 0, tb + "acarsWetter aktiv: ok\n"
        if name == "pgrep":
            return 0, "1\n"
        return 127, ""

    def fake_hole(p, timeout=8):
        neu = state["n"][D_DASH] >= 1
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/api/lage_grund":
            lg = "gelb" if (mode == "lage" and neu) else "ruhig"
            return "200", json.dumps({"lage": lg, "jetzt": {"text": "ok"}}).encode("utf-8")
        if p == "/api/acars":
            if neu and mode != "apiold":
                return "200", b'{"fenster_h": 6, "fluege_n": 5, "wetter": {"n": 3, "zeilen": [], "kopf": "x"}}'
            return "200", b'{"fenster_h": 6, "fluege_n": 5}'
        if p in SEITEN:
            if mode == "500" and neu and p in ("/", "/adsb"):
                return "500", b"err"
            return "200", (_neue_seite(p, mode) if neu else b"<html><body>alt</body></html>")
        return "200", b"{}"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN, HOLE, SCHLAF = fake_run, fake_hole, (lambda s: None)
        import io
        import contextlib
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, dry, kein, True, boot_max=1)
        finally:
            state["out"] = buf.getvalue()
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def _alle_stand(tmp, soll):
    for name in DATEIEN:
        if _stand_von(_lesen(os.path.join(tmp, name))) != soll[name]:
            return False
    return True


def _restarts(calls):
    return [c[-1] for c in calls if "restart" in c]


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    geheim_aus_dateien(root)
    tmp = tempfile.mkdtemp(prefix="apply-acarswetter-")
    try:
        quellen = {}
        q = start_kopien(root, DASH)
        _ck(bool(q), "keine START-Kopie von %s gefunden" % DASH)
        if q:
            quellen[DASH] = q[0]
            ausgabe("  START %s aus %s" % (DASH, os.path.basename(q[0])))
        fehl = [n for n in NUR_LESEN if not os.path.isfile(os.path.join(root, n))]
        _ck(not fehl, "unveraenderte Dateien fehlen: %s" % fehl)
        if quellen and not fehl:
            def frisch():
                for x in os.listdir(tmp):
                    os.remove(os.path.join(tmp, x))
                shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
                for nm in list(NUR_LESEN) + [x for x in NUR_LESEN_HINWEIS if os.path.isfile(os.path.join(root, x))]:
                    shutil.copy2(os.path.join(root, nm), os.path.join(tmp, nm))
            frisch()
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon and stands[AW] is None, "nicht schon angewandt auf START")
            for name in DATEIEN:
                h, n = stand(neu[name])
                _ck((h, n) == ENDE[name], "%s ENDE %s/%d" % (name, h[:16], n))
            roh = neu[DASH].replace(AW_BLOCK + "\n", "", 1)
            _ck(stand(roh) == START[DASH], "dashboard ohne acarsWetter-Block genau START")
            _ck(patch_text(DASH, neu[DASH])[0] == neu[DASH], "dashboard idempotent")
            _modul_tests(neu, root)
            # Guards
            try:
                basis_pruefen(tmp)
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            for nm, inhalt in ((DASH, None), (AW, "fremd\n"), ("acars_kachel.py", None), ("database.py", None)):
                frisch()
                if inhalt is None:
                    with open(os.path.join(tmp, nm), "a") as h:
                        h.write("#x\n")
                else:
                    with open(os.path.join(tmp, nm), "w") as h:
                        h.write(inhalt)
                try:
                    basis_pruefen(tmp)
                    _ck(False, "Guard sollte fremden Stand %s ablehnen" % nm)
                except Stop as e:
                    _ck("Hash-Guard" in str(e) and nm in str(e), "Guard-Text %s" % nm)
            frisch()
            rc, calls, st, err = _fake_live(tmp, dry=True)
            _ck(rc == 0 and _alle_stand(tmp, START) and not _restarts(calls) and not os.path.exists(os.path.join(tmp, AW)), "dry-run aendert nichts")
            rc, calls, st, err = _fake_live(tmp, kein=True)
            _ck(rc == 0 and _alle_stand(tmp, ENDE) and not _restarts(calls), "kein-neustart: geschrieben ohne Neustart")
            frisch()
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and err is None, "Live erster Lauf rc=%s err=%s out=%s" % (rc, err, st["out"][-300:]))
            _ck(_alle_stand(tmp, ENDE), "Live: beide Dateien ENDE")
            _ck(_restarts(calls) == [D_DASH], "Live: nur prepper-dashboard neu gestartet: %s" % _restarts(calls))
            _ck(any(x.startswith(DASH + ".bak-acarswetter-") for x in os.listdir(tmp)), "Live: Backup dashboard")
            _ck("acarsWetter aktiv" in st["out"] and "Wetter & Lage" in st["out"] and "Lage /api/lage_grund 200" in st["out"], "Live Ausgabe: %s" % st["out"][-400:])
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and _alle_stand(tmp, ENDE), "Wiederholung ok")
            rb, bk = rollback_quellen(tmp)
            _ck(len(bk) == 2 and stand(rb[DASH]) == START[DASH] and rb[AW] is None, "schon-angewandt: Rollback-Quelle START")
            rc, calls, st, err = _fake_live(tmp, "500")
            _ck(rc == 2 and "Rollback" in str(err) and _alle_stand(tmp, START), "5xx nach Wiederholung -> Rollback START: %s" % err)
            _ck(_restarts(calls) == [D_DASH, D_DASH], "Rollback startet nur Dashboard neu: %s" % _restarts(calls))
            for mode, merk in (("apiold", "acarsWetter nicht aktiv"), ("tb", "Traceback"), ("lage", "Lage veraendert"), ("nowx", "Wetter-Zeile")):
                frisch()
                rc, calls, st, err = _fake_live(tmp, mode)
                _ck(rc == 2 and "Rollback" in str(err) and merk in str(err), "%s -> Rollback: %s" % (mode, err))
                _ck(_alle_stand(tmp, START) and not os.path.exists(os.path.join(tmp, AW)), "%s: START wiederhergestellt, acars_wetter.py entfernt" % mode)
                _ck(_restarts(calls) == [D_DASH, D_DASH], "%s: Neustarts %s" % (mode, _restarts(calls)))
            # nach Rollback erneut anwendbar
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and _alle_stand(tmp, ENDE), "nach Rollback erneut anwendbar: %s" % err)
            f = os.path.join(tmp, "t.txt")
            with open(f, "w") as h:
                h.write("a")
            b1 = sichern(f)
            _ck(os.path.isfile(b1) and ".bak-acarswetter-" in b1, "Backup-Name")
            schreibe(f, "b")
            with open(f) as h:
                _ck(h.read() == "b", "atomar schreiben")
            bak_root = tempfile.mkdtemp(prefix="acarswetter-bak-")
            try:
                with open(os.path.join(bak_root, DASH), "w") as h:
                    h.write("anderer Stand")
                shutil.copy2(quellen[DASH], os.path.join(bak_root, DASH + ".bak-irgendwas-20261205-000000"))
                _ck(any(x.endswith(".bak-irgendwas-20261205-000000") for x in start_kopien(bak_root, DASH)), "START aus beliebigem bak-Namen")
            finally:
                shutil.rmtree(bak_root, ignore_errors=True)
            try:
                lauf(["systemctl", "restart", D_SDR])
                _ck(False, "prepper-sdr-Neustart darf nicht erlaubt sein")
            except RuntimeError:
                _ck(True, "prepper-sdr gesperrt")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", maske(f))
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("ACARSWETTER_NOVENV") or os.environ.get("ACARSWETTER_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["ACARSWETTER_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError as exc:
        print("Hinweis: venv-Umschaltung nicht moeglich (%s) - weiter mit %s" % (exc, sys.executable))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=BASIS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-acarswetter.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2
    except Exception as exc:
        print(maske("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc)))
        return 3


if __name__ == "__main__":
    sys.exit(main())
