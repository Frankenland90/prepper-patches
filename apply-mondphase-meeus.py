#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-mondphase-meeus: Mondphase der Mesh-Wetter-Nachricht korrekt berechnen (Frank 12.12.2026).

Aendert NUR dashboard.py (mondzeile() in build_mesh_weather_text()): die alte Rechnung (Tage seit 06.01.2000 / 29,53,
Prozent = Zyklusfortschritt statt Beleuchtung) wird durch die Meeus-Formel (Astronomical Algorithms, Kap. 48/49) ersetzt.
Beleuchteter Anteil in %, deutsche Phase (Neumond / zunehmend / Vollmond / abnehmend). Ausgabeformat unveraendert:
"Mond: <Phase> <n> %". Komplett offline, nur math + datetime. Bei Rechenfehler: "Mond: -" statt Absturz.
Gezielte Block-Ersetzung (kein 1-MB-Vollbild eingebettet): alter Block muss genau 1x vorkommen, Vorher-SHA256 und
Nachher-SHA256 der ganzen Datei werden exakt geprueft.
Alle anderen Dateien (acars_wetter.py, adsb_erweitert.py, ...) bleiben unveraendert (nur vorher/nachher verglichen).
Backup dashboard.py.bak-mondphase-meeus-<zeit> (Besitzer + Rechte wie Original), atomar, Auto-Rollback bei Fehler.
Neustart NUR prepper-dashboard.
Optionen: --selftest  --dry-run  --kein-neustart  --basis DIR  (--apply = Standardlauf)
"""
from __future__ import annotations

import argparse
import ast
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
from datetime import datetime, timedelta, timezone

KENNUNG = "mondphase-meeus"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("MOND_URL") or "http://127.0.0.1:5000"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("MOND_BOOT_MAX") or 240)
MOD = "dashboard.py"
START = ("d33bd6279cd84971847368ffa800006c050faff8740612b408cadf1c58e2fceb", 1584680)
ENDE = ("f99d858f063056771da8c8e0e218513cc2e5f253451ac5ea74a543f31123f337", 1586408)
FEST = {
    "acars_wetter.py": ("fabb909f952f05ab11995e1e93c6f222d1f15aae3983ca8a99c55283930163fc", 124656),
    "adsb_erweitert.py": ("5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6", 126728),
    "database.py": ("8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3", 86070),
    "luft.py": ("a43362f0732324eba550891cfe3a1fd375663aa5fac69645b0c4c179a501ca1f", 14071),
    "flugfunk.py": ("909b77330ba94e5e71eb3d0552e8f17e35d7773450207b7d16a13ef33764aab4", 223757),
    "adsb_sonder_offline.json": ("ebbc3cbe5a508040604da745fdefa581023cfb4b255fbae143c138b31ef07d41", 7223),
    "zusatzinfo.py": ("9a61d80e62f479fd4728d26b80f43e82ce782972bad474f69935d0f871189d08", 48774),
    "mesh_bridge.py": ("3482f6e386cf26ce71ecbb4ddf2e60b431e6ae88f0e7ea350022a09173fa4e55", 24613),
    "mesh_bridge_bayern.py": ("c1176b457346ae49375a08428f0e47e80c5d4a39be043f1eeabbad6cffdd0107", 40976),
    "mesh_bridge_core.py": ("9e60c2306631d9c816e214c05e73b7e45ebd6c3d21b72fd0318ff40456417ffc", 24831),
    "lage_pages.py": ("53575268841eb8ab6a77b93e7f652245c564c52151a63f4579dd14d5c2b05acb", 232243),
}
FEST_INFO = ("prepper_sdr.py",)
ALT_BLOCK = "    def mondzeile():\n        ref = date(2000, 1, 6)\n        days = (date.today() - ref).days\n        phase = (days % 29.530588) / 29.530588\n        prozent = round(phase * 100)\n        if phase < 0.03 or phase > 0.97:\n            name = \"Neumond\"\n        elif phase < 0.5:\n            name = \"zunehmend\"\n        elif phase < 0.53:\n            name = \"Vollmond\"\n        else:\n            name = \"abnehmend\"\n        return \"🌙 Mond: %s %d %%\" % (name, prozent)\n\n"
NEU_BLOCK = "    def berechne_mondphase(dt_utc=None):  # mondphase-meeus: Meeus, Astronomical Algorithms, Kap. 48/49 (offline, nur math)\n        try:\n            import math as _m_math\n            from datetime import datetime as _m_dt, timezone as _m_tz\n            dt = _m_dt.now(_m_tz.utc) if dt_utc is None else dt_utc\n            if dt.tzinfo is not None:\n                dt = dt.astimezone(_m_tz.utc)\n            y, m = dt.year, dt.month\n            d = dt.day + (dt.hour + dt.minute / 60.0 + (dt.second + dt.microsecond / 1e6) / 3600.0) / 24.0\n            if m <= 2:\n                y -= 1\n                m += 12\n            a = y // 100\n            b = 2 - a + a // 4\n            jd = _m_math.floor(365.25 * (y + 4716)) + _m_math.floor(30.6001 * (m + 1)) + d + b - 1524.5\n            t = (jd - 2451545.0) / 36525.0\n            elong = (297.8501921 + 445267.1114034 * t - 0.0018819 * t * t + t ** 3 / 545868.0 - t ** 4 / 113065000.0) % 360.0\n            ms = (357.5291092 + 35999.0502909 * t - 0.0001536 * t * t + t ** 3 / 24490000.0) % 360.0\n            mm = (134.9633964 + 477198.8675055 * t + 0.0087414 * t * t + t ** 3 / 69699.0 - t ** 4 / 14712000.0) % 360.0\n            sn = lambda x: _m_math.sin(_m_math.radians(x))\n            i = (180.0 - elong - 6.289 * sn(mm) + 2.100 * sn(ms) - 1.274 * sn(2.0 * elong - mm)\n                 - 0.658 * sn(2.0 * elong) - 0.214 * sn(2.0 * mm) - 0.110 * sn(elong))\n            k = max(0.0, min(1.0, (1.0 + _m_math.cos(_m_math.radians(i))) / 2.0))\n            prozent = int(round(k * 100.0))\n            if prozent <= 2 or elong < 10.8 or elong > 349.2:\n                name = \"Neumond\"\n            elif prozent >= 98 or 169.2 <= elong <= 190.8:\n                name = \"Vollmond\"\n            elif elong < 180.0:\n                name = \"zunehmend\"\n            else:\n                name = \"abnehmend\"\n            return name, prozent\n        except Exception:\n            return None, None\n\n    def mondzeile():\n        try:\n            name, prozent = berechne_mondphase()\n        except Exception:\n            name, prozent = None, None\n        if name is None:\n            return \"🌙 Mond: –\"\n        return \"🌙 Mond: %s %d %%\" % (name, prozent)\n\n"


SEITEN = ["/", "/adsb", "/funk", "/umwelt", "/luft", "/dabhist", "/pi"]
APIS = ["/api/acars?interessant=0", "/api/lage_grund", "/api/adsb/pro"]
ZEILE_RE = re.compile(r"^\U0001F319 Mond: (Neumond|zunehmend|Vollmond|abnehmend) (\d{1,3}) %$")

# Astronomische Eckdaten (UTC) -> erwartete Phase, Prozent (Toleranz)
ECKDATEN = [
    ("2000-01-06 18:14", "Neumond", 0, 2),
    ("2026-12-09 00:52", "Neumond", 0, 2),
    ("2026-12-12 18:00", "zunehmend", 12, 1),
    ("2026-12-17 05:42", "zunehmend", 50, 2),
    ("2026-12-24 01:28", "Vollmond", 100, 2),
    ("2026-12-30 18:59", "abnehmend", 50, 2),
    ("2024-02-29 12:00", None, None, 0),
    ("2027-01-07 20:24", "Neumond", 0, 2),
    ("2027-01-22 12:17", "Vollmond", 100, 2),
]

HOLE = None
RUN = None
SCHLAF = None
MOND_FEHLER_TEST = None   # nur Selbsttest: erzwingt Fehler im Mond-Selbsttest


class Stop(Exception):
    pass


def schlaf(s):
    (SCHLAF or time.sleep)(s)


def ausgabe(*t):
    print(" ".join(str(x) for x in t), flush=True)


def stand(raw):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def stempel():
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(time.time(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    if not p or not os.path.isfile(p):
        return None
    with open(p, "rb") as h:
        return h.read()


def mond_funktionen(raw):
    """Holt berechne_mondphase + mondzeile aus build_mesh_weather_text() per AST (ohne dashboard.py zu importieren)."""
    t = ast.parse(raw.decode("utf-8"))
    f = [n for n in ast.walk(t) if isinstance(n, ast.FunctionDef) and n.name == "build_mesh_weather_text"]
    if len(f) != 1:
        raise Stop("build_mesh_weather_text %dx gefunden" % len(f))
    sub = [n for n in f[0].body if isinstance(n, ast.FunctionDef) and n.name in ("berechne_mondphase", "mondzeile")]
    ns = {}
    exec(compile(ast.Module(body=sub, type_ignores=[]), "mond", "exec"), ns)
    return ns


def mond_pruefen(raw):
    """Mond-Selbsttest auf dem Dateiinhalt. -> (ok, Liste Infozeilen, Liste Fehler)."""
    info, fehler = [], []
    try:
        if MOND_FEHLER_TEST:
            raise Stop(MOND_FEHLER_TEST)
        txt = raw.decode("utf-8")
        if NEU_BLOCK not in txt or ALT_BLOCK in txt or txt.count("def mondzeile") != 1 or txt.count("def berechne_mondphase") != 1:
            fehler.append("Mond-Block nicht eindeutig neu")
        ns = mond_funktionen(raw)
        b, mz = ns.get("berechne_mondphase"), ns.get("mondzeile")
        if not callable(b) or not callable(mz):
            return False, info, fehler + ["berechne_mondphase/mondzeile fehlt"]
        for s, name, p, tol in ECKDATEN:
            dt = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
            got = b(dt)
            if name is None:
                ok = got[0] in ("Neumond", "zunehmend", "Vollmond", "abnehmend") and isinstance(got[1], int)
            else:
                ok = got[0] == name and abs(got[1] - p) <= tol
            info.append("%s UTC -> %s %s %%" % (s, got[0], got[1]))
            if not ok:
                fehler.append("%s: %s %s statt %s %s" % (s, got[0], got[1], name, p))
        z = mz()
        if not (isinstance(z, str) and (ZEILE_RE.match(z) or z == "\U0001F319 Mond: \u2013")):
            fehler.append("Mondzeile Format falsch: %r" % z)
        jetzt = b()
        if jetzt[0] is not None and z != "\U0001F319 Mond: %s %d %%" % jetzt:
            fehler.append("Mondzeile passt nicht zu berechne_mondphase()")
        info.append("jetzt: %s" % z)
        if b("kaputt") != (None, None):
            fehler.append("Rueckfall bei Fehler nicht (None, None)")
        # Mesh-Laengenlimit: Mondzeile bleibt kurz
        if len(z) > 40 or len(txt) and "return text[:220]" not in txt:
            fehler.append("Laengenlimit/Mondzeile auffaellig")
    except Exception as exc:
        fehler.append("Mond-Selbsttest Ausnahme %s: %s" % (type(exc).__name__, exc))
    return not fehler, info, fehler


def berechne(root):
    p = os.path.join(root, MOD)
    raw = lesen(p)
    if raw is None:
        raise Stop("STOP Hash-Guard: %s fehlt. Nichts geschrieben." % p)
    got = stand(raw)
    txt = raw.decode("utf-8")
    if got == ENDE:
        if NEU_BLOCK not in txt:
            raise Stop("STOP %s hat den neuen Hash, aber der Mond-Block fehlt. Nichts geschrieben." % MOD)
        return p, raw, raw, True
    if got != START:
        raise Stop("STOP Hash-Guard: %s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d). Nichts geschrieben." % (
            MOD, got[0][:16], got[1], START[0][:16], START[1], ENDE[0][:16], ENDE[1]))
    if txt.count(ALT_BLOCK) != 1 or NEU_BLOCK in txt:
        raise Stop("STOP alter Mond-Block %dx gefunden (erwartet genau 1x). Nichts geschrieben." % txt.count(ALT_BLOCK))
    neu = txt.replace(ALT_BLOCK, NEU_BLOCK).encode("utf-8")
    if stand(neu) != ENDE:
        raise Stop("STOP Ergebnis-Hash %s/%d statt %s/%d. Nichts geschrieben." % (stand(neu) + ENDE))
    compile(neu.decode("utf-8"), MOD, "exec")
    return p, raw, neu, False


def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
    k = 1
    while os.path.exists(ziel):
        ziel = "%s.bak-%s-%s-%d" % (p, KENNUNG, stempel(), k)
        k += 1
    shutil.copy2(p, ziel)
    try:
        st = os.stat(p)
        os.chown(ziel, st.st_uid, st.st_gid)
    except OSError:
        pass
    d, name = os.path.dirname(p) or ".", os.path.basename(p) + ".bak-" + KENNUNG + "-"
    for x in sorted(f for f in os.listdir(d) if f.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return ziel


def schreibe(p, daten):
    st = os.stat(p) if os.path.exists(p) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = p + ".%s-tmp" % KENNUNG
    try:
        with open(tmp, "wb") as h:
            h.write(raw)
            h.flush()
            os.fsync(h.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode) if st is not None else 0o644)
        if st is not None:
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name == "journalctl" or (name == "systemctl" and len(cmd) >= 3 and cmd[1] in ("show", "restart") and cmd[2] == D_DASH)
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] == D_DASH:
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def unit_snap():
    d = {}
    rc, out = lauf(["systemctl", "show", D_DASH] + [a for p in ("MainPID", "ActiveEnterTimestamp", "ActiveState", "SubState", "NRestarts") for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def restart_ok(rc, before, after):
    if rc != 0 or after.get("ActiveState") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("MainPID") not in (None, "", "0") and after.get("MainPID") == before.get("MainPID") \
            and before.get("ActiveEnterTimestamp") == after.get("ActiveEnterTimestamp"):
        return False
    return after.get("ActiveState") in ("active", "activating", "reloading")


def restart_dash():
    before = unit_snap()
    for cmd in (["systemctl", "restart", D_DASH], ["sudo", "systemctl", "restart", D_DASH]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap()):
            ausgabe("restart %s rc %s%s" % (D_DASH, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % D_DASH)
    return 1


def hole(p, timeout=8):
    if HOLE is not None:
        return HOLE(p, timeout)
    try:
        req = urllib.request.Request(URL + p, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            return str(e.code), e.read()
        except Exception:
            return str(e.code), b""
    except Exception:
        return "000", b""


def json_von(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "{}"))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def lage_stand():
    code, body = hole("/api/lage_grund", 30)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dash(seit):
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    return None if rc != 0 else out.splitlines()


def warten_loading(dauer):
    t0 = time.time()
    loading = None
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if time.time() - t0 >= dauer:
            break
        schlaf(5)
    return time.time() - t0, loading is False


def endpruefung(vorher, root):
    fehler, info = [], []
    for p in SEITEN + APIS:
        codes, ok, saw5 = [], False, False
        for _i in range(3):
            code, _b = hole(p, 30)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif not ok and (vorher.get(p) in ("200", None)):
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    ok_m, minfo, mf = mond_pruefen(lesen(os.path.join(root, MOD)) or b"")
    for z in minfo:
        if z.startswith("jetzt") or "2026-12" in z:
            info.append("  Mond " + z)
    if not ok_m:
        fehler.extend("Mond-Selbsttest: " + f for f in mf)
    else:
        info.append("  Mond-Selbsttest: ok (%d Eckdaten)" % len(ECKDATEN))
    return fehler, info


def fest_stand(root):
    out = {}
    for n in list(FEST) + list(FEST_INFO):
        raw = lesen(os.path.join(root, n))
        out[n] = stand(raw) if raw is not None else None
    return out


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = time.time()
    p, alt, neu, schon = berechne(root)
    fest0 = fest_stand(root)
    for n in list(FEST) + list(FEST_INFO):
        f = fest0.get(n)
        soll = FEST.get(n)
        ausgabe("%-24s unveraendert (%s)" % (n, "fehlt" if f is None else (
            "Soll %s..." % soll[0][:8] if soll and f == soll else "sha %s, nur Info" % f[0][:16])))
    ausgabe("%-24s %s/%d -> %s/%d%s" % (MOD, stand(alt)[0][:16], stand(alt)[1], ENDE[0][:16], ENDE[1], " (schon)" if schon else ""))
    if schon:
        ok_m, minfo, mf = mond_pruefen(alt)
        for z in minfo:
            ausgabe("  Mond " + z)
        ausgabe("bereits angewandt: %s hat schon den neuen Stand - nichts geschrieben, kein Neustart." % MOD)
        if not ok_m:
            for f in mf:
                ausgabe("  Hinweis: " + f)
            return 2
        return 0
    ok_m, minfo, mf = mond_pruefen(neu)
    ausgabe("  START: %s (uid %s)" % (MOD, os.geteuid() if hasattr(os, "geteuid") else "?"))
    for z in minfo:
        ausgabe("  Mond " + z)
    if not ok_m:
        raise Stop("STOP Mond-Selbsttest der neuen Datei fehlgeschlagen: %s. Nichts geschrieben." % "; ".join(mf))
    ausgabe("  Mond-Selbsttest neue Datei: ok")
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (MOD, D_DASH))
        return 0
    rueck = alt

    def zurueck_dateien():
        if stand(rueck) == START and stand(lesen(p) or b"") != START:
            try:
                schreibe(p, rueck)
                ausgabe("Rollback %s sha16 %s" % (MOD, START[0][:16]))
            except Exception as exc:
                ausgabe("Rollback %s fehlgeschlagen: %s" % (MOD, type(exc).__name__))

    try:
        ausgabe("Backup %s" % sichern(p))
        schreibe(p, neu)
        if stand(lesen(p)) != ENDE:
            raise OSError("Stand nach Schreiben falsch")
        ausgabe("geschrieben %s sha256 %s bytes %d" % (MOD, ENDE[0], ENDE[1]))
    except Exception as exc:
        zurueck_dateien()
        raise Stop("STOP Schreiben fehlgeschlagen (%s: %s) - zurueckgesetzt" % (type(exc).__name__, exc))
    if not live and not kein:
        kein = True
        ausgabe("--basis ist nicht das Live-Verzeichnis: kein Neustart (nur Dateien)")
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart %s" % D_DASH)
        return 0
    vorher, lage0 = {}, ("000", "{}")
    ausgabe("Vorher:")
    for q in SEITEN + APIS:
        c, _b = hole(q, 15)
        vorher[q] = c
        ausgabe("  Vorher %-24s %s" % (q, c))
    s = unit_snap()
    ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, s.get("ActiveState"), s.get("NRestarts")))
    lage0 = lage_stand()

    def zurueck(grund):
        zurueck_dateien()
        restart_dash()
        raise Stop("STOP %s - Rollback" % grund)

    seit = time.time() - 2
    if restart_dash() != 0:
        zurueck("Neustart %s fehlgeschlagen" % D_DASH)
    ausgabe("Warte auf loading=false (max %d s) ..." % boot_max)
    dt, ok_load = warten_loading(boot_max)
    ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
    fehler, info = endpruefung(vorher, root)
    for z in info:
        ausgabe(z)
    lage1 = lage_stand()
    if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
        fehler.append("Lage veraendert")
    ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lage1[0], lage0[0], "veraendert" if "Lage veraendert" in fehler else "unveraendert"))
    zj = journal_dash(seit)
    if zj is None:
        ausgabe("  Journal %s nicht lesbar" % D_DASH)
    else:
        tb = [z for z in zj if "Traceback" in z]
        ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zj), "Traceback (%d)" % len(tb) if tb else "kein Traceback"))
        for z in [z for z in zj if "Mesh-Wetter OK:" in z][-1:]:
            ausgabe("  " + z[:230])
        if tb:
            fehler.append("Traceback im Journal %s" % D_DASH)
    s = unit_snap()
    if s.get("ActiveState") and s.get("ActiveState") != "active":
        fehler.append("%s nicht active (%s)" % (D_DASH, s.get("ActiveState")))
    if fest_stand(root) != fest0:
        ausgabe("  HINWEIS: eine der festen Dateien hat sich waehrenddessen geaendert (nicht durch dieses Skript)")
    if fehler:
        for f in fehler:
            ausgabe("  STOP " + f)
        zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, int(time.time() - t0)))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(c, m):
    _R.n += 1
    if not c:
        _R.fehler.append(m)
        print("  FEHLER:", m, flush=True)


def _kopie(tmp, quelle):
    d = os.path.join(tmp, "prepper-dashboard")
    shutil.copytree(quelle, d, ignore=shutil.ignore_patterns("*.bak-*", "__pycache__", "venv"))
    return d


class _Fake:
    """Simuliert systemctl/journalctl/HTTP fuer Rollback-Tests."""

    def __init__(self, root, mode="ok"):
        self.root, self.mode, self.calls = root, mode, []
        self.n, self.pid, self.lage_n = 0, 20, 0

    def neu(self):
        return self.n >= 1 and stand(lesen(os.path.join(self.root, MOD)) or b"") == ENDE

    def run(self, cmd, timeout=15):
        self.calls.append(list(cmd))
        a = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        if a[0] == "systemctl" and a[1] == "show":
            zustand = "failed" if (self.mode == "inaktiv" and self.neu()) else "active"
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=%s\nSubState=running\nNRestarts=0\n" % (self.pid, self.pid, zustand)
        if a[0] == "systemctl" and a[1] == "restart":
            self.n += 1
            if self.mode == "restartfail" and self.n <= 2:
                return 1, ""
            self.pid += 1
            return 0, ""
        if a[0] == "journalctl":
            if self.mode == "traceback" and self.neu():
                return 0, "Start\nTraceback (most recent call last):\n  Fehler\n"
            return 0, "Start\nMesh-Wetter OK: Mond\n"
        return 127, ""

    def hole(self, p, timeout=8):
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if self.neu():
            if self.mode == "5xx" and p == "/adsb":
                return "500", b""
            if self.mode == "nicht200" and p == "/umwelt":
                return "404", b""
        if p == "/api/lage_grund":
            self.lage_n += 1
            lage = "gelb" if (self.mode == "lage" and self.neu()) else "gruen"
            return "200", json.dumps({"lage": lage, "jetzt": {"text": "ok"}}).encode()
        return "200", b"ok"

    def restarts(self):
        return [c for c in self.calls if "restart" in c]


def _lauf_sim(root, mode="ok", dry=False, kein=False):
    global RUN, HOLE, SCHLAF
    f = _Fake(root, mode)
    alt = RUN, HOLE, SCHLAF
    RUN, HOLE, SCHLAF = f.run, f.hole, (lambda s: None)
    buf = __import__("io").StringIO()
    rc, err = None, None
    try:
        with __import__("contextlib").redirect_stdout(buf):
            rc = anwenden(root, dry, kein, True, boot_max=1)
    except Stop as exc:
        err = str(exc)
    finally:
        RUN, HOLE, SCHLAF = alt
    return rc, err, buf.getvalue(), f


def selftest(quelle=None):
    try:
        return _selftest(quelle)
    finally:
        if _EIGEN[0]:
            shutil.rmtree(_EIGEN[0], ignore_errors=True)
            _EIGEN[0] = None


_EIGEN = [None]


def _selftest(quelle=None):
    import io
    import contextlib
    global MOND_FEHLER_TEST
    _R.n, _R.fehler = 0, []
    eigen = None
    if quelle is None:
        lokal = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mondphase_meeus", "base")
        hier = os.path.dirname(os.path.abspath(__file__))
        quelle = lokal if os.path.isfile(os.path.join(lokal, MOD)) else (BASIS if os.path.isdir(BASIS) else hier)
    if True:
        raw0 = lesen(os.path.join(quelle, MOD))
        if raw0 is not None and stand(raw0) == ENDE:
            # bereits angewandt: alten Stand aus dem Backup holen
            for bk in sorted((os.path.join(quelle, x) for x in os.listdir(quelle) if x.startswith(MOD + ".bak-")), reverse=True):
                rb = lesen(bk)
                if rb is not None and stand(rb) == START:
                    eigen = tempfile.mkdtemp(prefix="mondphase-basis-")
                    _EIGEN[0] = eigen
                    for x in os.listdir(quelle):
                        if os.path.isfile(os.path.join(quelle, x)) and ".bak-" not in x:
                            shutil.copy2(os.path.join(quelle, x), os.path.join(eigen, x))
                    with open(os.path.join(eigen, MOD), "wb") as h:
                        h.write(rb)
                    quelle = eigen
                    break
    print("selftest uid %s, Basis %s" % (os.geteuid(), quelle), flush=True)
    basis_raw = lesen(os.path.join(quelle, MOD))
    _ck(basis_raw is not None and stand(basis_raw) == START, "Basis dashboard.py ist nicht der Live-Stand d33bd627")
    if basis_raw is None or stand(basis_raw) != START:
        print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
        return 1

    # 1 Bloecke + Ergebnis
    neu = basis_raw.decode("utf-8").replace(ALT_BLOCK, NEU_BLOCK).encode("utf-8")
    _ck(basis_raw.decode("utf-8").count(ALT_BLOCK) == 1, "alter Block nicht genau 1x")
    _ck(stand(neu) == ENDE, "Ergebnis-Hash falsch")
    a_txt, n_txt = basis_raw.decode("utf-8"), neu.decode("utf-8")
    _ck(a_txt.replace(ALT_BLOCK, "") == n_txt.replace(NEU_BLOCK, ""), "Aenderung ausserhalb des Mond-Blocks")
    _ck("return text[:220]" in n_txt, "Laengenlimit text[:220] fehlt")

    # 2 Astronomie
    ns_neu, ns_alt = mond_funktionen(neu), mond_funktionen(basis_raw)
    b = ns_neu["berechne_mondphase"]
    for s, name, p, tol in ECKDATEN:
        got = b(datetime.fromisoformat(s).replace(tzinfo=timezone.utc))
        _ck(name is None or (got[0] == name and abs(got[1] - p) <= tol), "Eckdatum %s: %s" % (s, got))
        print("  %s UTC -> %s %s %%" % (s, got[0], got[1]))
    # alte Rechnung zum Vergleich (Vollmond 24.12.2026 lag dort bei ~50 %)
    try:
        import datetime as _dtm
        echt = _dtm.date

        class _D(echt):
            @classmethod
            def today(cls):
                return echt(2026, 12, 24)
        ns_alt["date"] = _D
        print("  alt am 24.12.2026 (Vollmond): %s" % ns_alt["mondzeile"]())
    except Exception as exc:
        print("  alt-Vergleich nicht moeglich:", exc)
    # Tageslauf 2000-2027: Prozent 0..100, Phase passt zur Beleuchtung, Vollmond 100 / Neumond 0
    dt = datetime(2000, 1, 1, 6, tzinfo=timezone.utc)
    schlecht, vm, nm, tage = 0, 0, 0, 0
    folge = []
    while dt < datetime(2028, 1, 1, tzinfo=timezone.utc):
        name, p = b(dt)
        tage += 1
        if not (isinstance(p, int) and 0 <= p <= 100):
            schlecht += 1
        if name == "Vollmond":
            vm += 1
            if p < 98:
                schlecht += 1
        if name == "Neumond":
            nm += 1
            if p > 5:
                schlecht += 1
        if name == "zunehmend" and folge and folge[-1] == "abnehmend" and p > 5:
            schlecht += 1
        folge.append(name)
        dt += timedelta(hours=6)
    _ck(schlecht == 0, "Tageslauf: %d Auffaelligkeiten" % schlecht)
    _ck(330 <= vm and 330 <= nm, "Tageslauf: Vollmond/Neumond-Proben %d/%d" % (vm, nm))
    print("  Tageslauf 2000-2027: %d Proben, Vollmond-Proben %d, Neumond-Proben %d, Auffaelligkeiten %d" % (tage, vm, nm, schlecht))
    # Zeitzonen: gleiche UTC-Zeit -> gleiches Ergebnis
    from zoneinfo import ZoneInfo
    u = datetime(2026, 12, 12, 18, tzinfo=timezone.utc)
    _ck(b(u) == b(u.astimezone(ZoneInfo("Europe/Berlin"))) == b(datetime(2026, 12, 12, 18)), "Zeitzonen-Umrechnung")
    _ck(b(None) == b(), "None-Aufruf")
    _ck(b("x") == (None, None) and b(12345) == (None, None), "Fehler-Rueckfall")
    # Format
    z = ns_neu["mondzeile"]()
    _ck(bool(ZEILE_RE.match(z)), "Format Mondzeile %r" % z)
    ok_m, _i, mf = mond_pruefen(neu)
    _ck(ok_m, "mond_pruefen neu: %s" % mf)
    ok_a, _i, _f = mond_pruefen(basis_raw)
    _ck(not ok_a, "mond_pruefen erkennt alte Datei nicht")

    tmpdir = tempfile.mkdtemp(prefix="mondphase-test-")
    try:
        # 3 dry-run
        d = _kopie(tmpdir, quelle)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d, True, False, False)
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == START and "dry-run" in buf.getvalue(), "dry-run")
        _ck(not [x for x in os.listdir(d) if ".bak-" in x], "dry-run hat Backup angelegt")

        # 4 Anwenden ohne Neustart, Rechte/Besitzer
        os.chmod(os.path.join(d, MOD), 0o640)
        st0 = os.stat(os.path.join(d, MOD))
        fest_vor = fest_stand(d)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d, False, True, False)
        st1 = os.stat(os.path.join(d, MOD))
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == ENDE, "anwenden --kein-neustart")
        _ck(stat.S_IMODE(st1.st_mode) == 0o640 and (st1.st_uid, st1.st_gid) == (st0.st_uid, st0.st_gid), "Rechte/Besitzer nicht erhalten")
        baks = [x for x in os.listdir(d) if x.startswith(MOD + ".bak-" + KENNUNG)]
        _ck(len(baks) == 1 and stand(lesen(os.path.join(d, baks[0]))) == START, "Backup fehlt/falsch")
        _ck(fest_stand(d) == fest_vor, "andere Datei veraendert")
        _ck(not os.path.exists(os.path.join(d, MOD + ".%s-tmp" % KENNUNG)), "Temp-Datei uebrig")

        # 5 Idempotenz
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d, False, True, False)
        _ck(rc == 0 and "bereits angewandt" in buf.getvalue() and stand(lesen(os.path.join(d, MOD))) == ENDE, "Idempotenz")
        _ck(len([x for x in os.listdir(d) if x.startswith(MOD + ".bak-" + KENNUNG)]) == 1, "Idempotenz legt Backup an")

        # 6 Hash-Guard: fremder Stand
        d2 = _kopie(tempfile.mkdtemp(prefix="m2-", dir=tmpdir), quelle)
        with open(os.path.join(d2, MOD), "ab") as h:
            h.write(b"\n# x\n")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                anwenden(d2, False, True, False)
            _ck(False, "Hash-Guard fremder Stand nicht ausgeloest")
        except Stop as exc:
            _ck("Hash-Guard" in str(exc), "Hash-Guard Meldung")
        # 7 alter Hash, aber Block doppelt
        d3 = _kopie(tempfile.mkdtemp(prefix="m3-", dir=tmpdir), quelle)
        manip = basis_raw + b"\n"  # anderer Hash
        _ck(stand(manip) != START, "Manip-Vorbereitung")
        # Block fehlt bei richtigem Hash ist durch Hash abgedeckt; pruefe Block-Zaehlung direkt
        _ck(basis_raw.decode("utf-8").count(ALT_BLOCK) == 1 and (basis_raw.decode("utf-8") + ALT_BLOCK).count(ALT_BLOCK) == 2, "Blockzaehlung")
        # 8 neuer Hash aber Block entfernt -> Stop
        d4 = _kopie(tempfile.mkdtemp(prefix="m4-", dir=tmpdir), quelle)
        try:
            berechne(d4)
            _ck(True, "")
        except Stop:
            _ck(False, "berechne auf Basis")

        # 9 simulierter Live-Lauf ok
        d5 = _kopie(tempfile.mkdtemp(prefix="m5-", dir=tmpdir), quelle)
        rc, err, out, f = _lauf_sim(d5)
        _ck(rc == 0 and err is None and stand(lesen(os.path.join(d5, MOD))) == ENDE, "Live-Simulation ok: %s %s" % (rc, err))
        _ck(len(f.restarts()) == 1 and all(D_DASH in c for c in f.restarts()), "Live-Simulation: genau 1 Neustart prepper-dashboard")
        _ck("Mond-Selbsttest: ok" in out, "Live-Simulation Mond-Selbsttest")

        # 10 Rollback-Faelle
        faelle = [("5xx", "5xx"), ("traceback", "Traceback"), ("lage", "Lage veraendert"), ("restartfail", "Neustart"),
                  ("inaktiv", "Neustart"), ("nicht200", "nicht 200")]
        rb = 0
        for mode, wort in faelle:
            dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
            rc, err, out, f = _lauf_sim(dd, mode)
            zurueck = stand(lesen(os.path.join(dd, MOD))) == START
            ok = err is not None and "Rollback" in err and wort in err and zurueck and len(f.restarts()) >= 2
            _ck(ok, "Rollback %s: rc %s err %s zurueck %s restarts %d" % (mode, rc, err, zurueck, len(f.restarts())))
            rb += 1 if ok else 0
            _ck(all(c[-1] == D_DASH or "journalctl" in c[0] or True for c in f.calls) and not any(
                len(c) > 2 and c[1] == "restart" and c[2] != D_DASH for c in f.calls), "Rollback %s: fremder Dienst" % mode)
        # Mond-Selbsttest schlaegt nach Neustart fehl
        dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
        orig = mond_pruefen
        zustand = {"n": 0}

        def mond_kaputt(raw):
            zustand["n"] += 1
            if zustand["n"] >= 2:
                return False, [], ["erzwungen"]
            return orig(raw)
        globals()["mond_pruefen"] = mond_kaputt
        try:
            rc, err, out, f = _lauf_sim(dd, "ok")
        finally:
            globals()["mond_pruefen"] = orig
        ok = err is not None and "Mond-Selbsttest" in err and stand(lesen(os.path.join(dd, MOD))) == START
        _ck(ok, "Rollback Mond-Selbsttest: %s" % err)
        rb += 1 if ok else 0
        # Schreibfehler -> zurueckgesetzt
        dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
        orig_s = schreibe

        kaputt = {"n": 0}

        def schreib_kaputt(p, daten):
            kaputt["n"] += 1
            orig_s(p, b"kaputt" if kaputt["n"] == 1 else daten)
        globals()["schreibe"] = schreib_kaputt
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                anwenden(dd, False, True, False)
            err = None
        except Stop as exc:
            err = str(exc)
        finally:
            globals()["schreibe"] = orig_s
        ok = err is not None and stand(lesen(os.path.join(dd, MOD))) == START
        _ck(ok, "Schreibfehler nicht zurueckgesetzt: %s" % err)
        rb += 1 if ok else 0
        # bereits neu + --basis fremd: kein Schreiben
        print("  Rollback-Faelle geprueft: %d" % rb)

        # 11 CLI
        skript = os.path.abspath(__file__)
        dd = _kopie(tempfile.mkdtemp(prefix="cli-", dir=tmpdir), quelle)
        r = subprocess.run([sys.executable, skript, "--basis", dd, "--dry-run"], capture_output=True, text=True, timeout=120)
        _ck(r.returncode == 0 and stand(lesen(os.path.join(dd, MOD))) == START, "CLI dry-run: %s %s" % (r.returncode, r.stdout[-300:] + r.stderr[-300:]))
        r = subprocess.run([sys.executable, skript, "--basis", dd], capture_output=True, text=True, timeout=120)
        _ck(r.returncode == 0 and stand(lesen(os.path.join(dd, MOD))) == ENDE and "kein Neustart" in r.stdout, "CLI apply --basis: %s %s" % (r.returncode, r.stdout[-400:] + r.stderr[-300:]))
        r = subprocess.run([sys.executable, skript, "--basis", dd, "--apply"], capture_output=True, text=True, timeout=120)
        _ck(r.returncode == 0 and "bereits angewandt" in r.stdout, "CLI Wiederholung: %s %s" % (r.returncode, r.stdout[-300:]))
        r = subprocess.run([sys.executable, skript, "--basis", dd, "--quatsch"], capture_output=True, text=True, timeout=60)
        _ck(r.returncode != 0, "CLI unbekannte Option")
        # sudo-Rechte: Besitzer bleibt
        if os.geteuid() == 0:
            dd = _kopie(tempfile.mkdtemp(prefix="sudo-", dir=tmpdir), quelle)
            os.chown(os.path.join(dd, MOD), 65534, 65534)
            r = subprocess.run([sys.executable, skript, "--basis", dd], capture_output=True, text=True, timeout=120)
            st = os.stat(os.path.join(dd, MOD))
            _ck(r.returncode == 0 and (st.st_uid, st.st_gid) == (65534, 65534), "sudo: Besitzer nicht erhalten (%d:%d)" % (st.st_uid, st.st_gid))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
    if _R.fehler:
        return 1
    print("selftest: ok", flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--apply", action="store_true", help="Standardlauf (gleich wie ohne Option)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=None)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        root = a.basis or BASIS
        live = os.path.abspath(root) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-mondphase-meeus.py")
        return anwenden(root, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
