#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-zusatzinfo-alle: Zusatzinfo je Kachel ein-/ausblendbar auf allen Seiten AUSSER der Lage-Seite ("/" wird nie markiert).
Freigegeben 05.12.2026. Entscheidungen: Standard zu, Zustand serverseitig geteilt (zusatzinfo.json, ueberlebt Neustart),
bei gelb/rot automatisch auf und danach wieder zu. Keine Kachel-in-Kachel, kurze Texte, keine Seriennummern.

Aendert NUR zusatzinfo.py (Version zi4-alle). dashboard.py (Haken _zi_after, /api/zusatzinfo), lage_pages.py, prepper_sdr.py,
fullcheck.sh und zusatzinfo.json werden nicht angefasst (dashboard.py nur gelesen).
Ausgang (tolerant, sonst STOP mit Hash-Ausgabe): Schritt 0 80a61ea8.../24387, Pilot zi1-energie 152f0b8e.../33740,
zi2-alle eafa11a8.../44741, zi3-alle 924d0c5f.../45243, oder schon der Endstand.
Seiten (50 Regeln): /energie 6 /speicher 3 /luft 5 /pegel (je Messstelle) /lokale-energie 4 /umwelt 5 /adsb 8 (Flugfunk, ACARS) /zuhause 2 /mesh 1
/pi 12 (Health Check, Datenquellen, USB-Wache) /funk 3 (Kanal Mesh 1, Kanal Mesh 2, Mesh-Status).
Nicht markiert: / (Lage), /karte, /news, /mesh2, /rundfunk, /aprs (JS-gerendert), Notrufe/Tierkliniken, Pushover/Audio/Heartbeat/Backup (immer voll sichtbar).
Neustart: nur prepper-dashboard, jederzeit (keine Zeitsperre). Aufruf: sudo python3 apply-zusatzinfo-alle.py --selftest | --dry-run | ohne Option. Messung wie befunde1014: vorher alle Seiten nacheinander, nach dem Neustart
Boot-Phase bis /api/sysboot/status loading=false (max 240 s, je Seite hoechstens alle 5 s), Endpruefung 3 Versuche a 30 s,
/api/funk433 und /api/sources nur Hinweis, Journal seit Neustart ohne Traceback und ohne 'zusatzinfo FEHLER', Lage-Seite unberuehrt,
/energie mit 6 markierten Kacheln. Sonst automatischer Rollback + Neustart.
Optionen: --selftest --dry-run --kein-neustart --basis --messdauer."""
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

KENNUNG = "zusatzinfo"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("ZUSATZINFO_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
BOOT_MAX_S = int(os.environ.get("ZUSATZINFO_BOOT_MAX") or 240)
SEITE_PAUSE_S = 5
END_TIMEOUT = 30
END_VERSUCHE = 3
STATUS_API = "/api/sysboot/status"
VERSION_NEU = "zi4-alle"

# bekannte Staende von zusatzinfo.py: sha256 -> (Name, Bytes)
BEKANNT = {
    "80a61ea8816ad57b65728f44ac09af979ef917536a0a0c3add17f5bfa772394e": ("Schritt 0 (zi0)", 24387),
    "152f0b8ea2ff421b221ecf0d82bc8b162a92480781e8f7fba8bcd581855f0400": ("Pilot /energie (zi1-energie)", 33740),
    "eafa11a83ec3593672bd5235cd19f3b487b23ba99853f8f0736a3127e49428a5": ("zi2-alle", 44741),
    "924d0c5fb3fa6722dc3d6d526c6075d4e2638d0c01d0552a0967364ff39db3ae": ("zi3-alle", 45243),
}
# dashboard.py: nur Information (Pflicht ist der Haken)
DASH_BEKANNT = {
    "7986149689af3a84e3190364262cd2725ac714024dc4858337dd32074c3e05d1": 1483826,
    "58c198a241be95fba667ffe2a45649f90a03e4a28aedd5421e065ed200d73513": 1484261,
}
HAKEN = ("import zusatzinfo as _zi", "def _zi_after", "/api/zusatzinfo")
MOD_SHA = "27087f9c6e25a37c226daaed28747b08fde55c2c8987f370d3185fbe8b360ac3"
MOD_N = 47086

# Seite -> (Regeln, markierte Kacheln mindestens, hart?)
ERWARTET = {
    "/energie": (6, 6, True), "/speicher": (3, 3, False), "/luft": (5, 4, False), "/pegel": (1, 1, False),
    "/lokale-energie": (4, 4, False), "/umwelt": (5, 5, False), "/adsb": (8, 7, False), "/zuhause": (2, 1, False),
    "/mesh": (1, 1, False), "/pi": (12, 10, False), "/funk": (3, 3, False),
}
SEITEN = ["/", "/energie", "/speicher", "/luft", "/pegel", "/lokale-energie", "/umwelt", "/adsb", "/zuhause", "/mesh", "/pi", "/funk",
          "/karte", "/mesh2", "/news"]
APIS = ["/api/zusatzinfo", "/api/zusatzinfo/status"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]

MOD_B64 = (
"""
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
iR7Is3nLEEMd6OurVuX/A/doe3g=
"""
)


class Stop(Exception):
    pass


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def berlin_jetzt():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Berlin"))
    except Exception:
        return datetime.now()


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


def modul_neu():
    data = zlib.decompress(base64.b64decode("".join(MOD_B64.split())))
    if sha256(data) != MOD_SHA or len(data) != MOD_N:
        raise Stop("STOP eingebettetes zusatzinfo.py beschaedigt")
    return data


def sichern(pfad, st):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, st)
    shutil.copy2(pfad, ziel)
    try:
        stt = os.stat(pfad)
        os.chown(ziel, stt.st_uid, stt.st_gid)
    except OSError:
        pass
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(p for p in os.listdir(ordner) if p.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten, vorbild=None):
    """Atomar: tmp + fsync + replace; Modus/Besitzer vom Vorbild."""
    tmp = pfad + ".%s-tmp" % KENNUNG
    try:
        with open(tmp, "wb") as handle:
            handle.write(daten)
            handle.flush()
            os.fsync(handle.fileno())
        stt = os.stat(vorbild) if vorbild and os.path.exists(vorbild) else None
        if stt is not None:
            os.chmod(tmp, stat.S_IMODE(stt.st_mode))
            try:
                os.chown(tmp, stt.st_uid, stt.st_gid)
            except OSError:
                pass
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, pfad)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def planen(root):
    """Liest nur. -> dict(art 'neu'|'schon', alt, neu, pfad, name, info)."""
    pm = os.path.join(root, "zusatzinfo.py")
    pd = os.path.join(root, "dashboard.py")
    for p in (pm, pd):
        if os.path.islink(p) or not os.path.isfile(p):
            raise Stop("STOP %s fehlt (Schritt 0 nicht installiert?) - nichts geschrieben" % os.path.basename(p))
    with open(pd, "rb") as handle:
        dash = handle.read()
    text = dash.decode("utf-8", "replace")
    fehlt = [h for h in HAKEN if h not in text]
    if fehlt:
        raise Stop("STOP dashboard.py hat den zusatzinfo-Haken nicht (%s). dashboard.py %s/%d. Nichts geschrieben." % (fehlt[0], sha256(dash)[:16], len(dash)))
    info = []
    dsha = sha256(dash)
    if dsha in DASH_BEKANNT and DASH_BEKANNT[dsha] == len(dash):
        info.append("dashboard.py bekannter Stand %s/%d, Haken vorhanden" % (dsha[:16], len(dash)))
    else:
        info.append("Hinweis: dashboard.py %s/%d ist ein neuerer/anderer Stand, Haken vorhanden - weiter (Datei wird nicht angefasst)" % (dsha[:16], len(dash)))
    with open(pm, "rb") as handle:
        alt = handle.read()
    neu = modul_neu()
    compile(neu, "zusatzinfo.py", "exec")
    if alt == neu:
        return {"art": "schon", "alt": alt, "neu": neu, "pfad": pm, "name": "Endstand", "info": info}
    sh = sha256(alt)
    if sh not in BEKANNT or BEKANNT[sh][1] != len(alt):
        raise Stop("STOP zusatzinfo.py unbekannter Stand: sha256 %s, %d Bytes. Bekannt: %s. Nichts geschrieben.\n"
                   "Bitte diese Ausgabe weitergeben (sha256sum %s)." % (
                       sh, len(alt), ", ".join("%s/%d" % (k[:8], v[1]) for k, v in BEKANNT.items()), pm))
    return {"art": "neu", "alt": alt, "neu": neu, "pfad": pm, "name": BEKANNT[sh][0], "info": info}


# ---------------------------------------------------------------- Messung (sequentiell)

HOLE = None  # Testhaken


def _get(pfad, timeout=8):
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


def messen(pfade, timeout=15):
    return dict((p, _get(p, timeout=timeout)[0]) for p in pfade)


def status_api(timeout=8):
    code, body = _get(STATUS_API, timeout=timeout)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    """Sequentiell, je Seite hoechstens alle SEITE_PAUSE_S s, bis loading=false oder dauer s. 000 waehrend des Boots ist kein Fehler."""
    erg = dict((p, []) for p in pfade)
    t0 = time.time()
    last = dict((p, -1e9) for p in pfade)
    last_st = -1e9
    x5 = []
    ende_t = None
    while time.time() - t0 < dauer:
        now = time.time()
        if now - last_st >= 2.0:
            _code, d = status_api(timeout=8)
            last_st = now
            if isinstance(d, dict) and d.get("loading") is False:
                ende_t = now - t0
                break
        due = [p for p in pfade if now - last[p] >= SEITE_PAUSE_S]
        if not due:
            time.sleep(0.25)
            continue
        p = due[0]
        ts = time.time()
        code, _body = _get(p, timeout=10)
        erg[p].append((round(ts - t0, 1), code))
        last[p] = ts
        if code.startswith("5"):
            x5.append((p, round(ts - t0, 1), code))
    return erg, ende_t, x5


def zaehle(body):
    t = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
    return t.count('<div data-zi="'), ('id="zi-js"' in t), ('id="zi-css"' in t)


def endpruefung(pfade, vorher_s):
    """Je Seite bis END_VERSUCHE Versuche a END_TIMEOUT s. -> (fehler, info, koerper)"""
    fehler, info, koerper = [], [], {}
    for p in pfade:
        codes, body, ok, saw5, n = [], b"", False, False, None
        for _i in range(END_VERSUCHE):
            code, body = _get(p, timeout=END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                n = zaehle(body)
                soll = ERWARTET.get(p)
                if soll is None or n[0] >= soll[1]:
                    ok = True
                    break
                ok = True  # Seite ok, Kacheln noch weniger als erwartet: weiter versuchen, am Ende nur Hinweis/hart
            time.sleep(1)
        koerper[p] = body
        extra = ""
        if n is not None:
            extra = " | %d Kacheln markiert" % n[0]
        info.append("  Endpruefung %-18s %s%s" % (p, " ".join(codes), extra))
        if saw5:
            fehler.append("%s nach Boot 5xx (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) == "200" and not ok:
            fehler.append("%s nach Boot dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) not in ("200", None) and not ok:
            info.append("    Hinweis: %s war schon vorher %s, jetzt %s" % (p, vorher_s.get(p), ",".join(codes)))
        if n is not None and ok:
            soll = ERWARTET.get(p)
            if p == "/":
                if n[0] or n[2] or n[1]:
                    fehler.append("Lage-Seite ist markiert (%d Kacheln, css=%s, js=%s)" % (n[0], n[2], n[1]))
            elif soll is not None:
                if n[0] < soll[1] or not n[1]:
                    msg = "%s: %d Kacheln markiert, erwartet >= %d" % (p, n[0], soll[1])
                    if soll[2]:
                        fehler.append(msg)
                    else:
                        info.append("    Hinweis: %s (Seite bleibt dort voll sichtbar)" % msg)
            elif n[0] or n[2] or n[1]:
                info.append("    Hinweis: %s ist markiert, obwohl nicht vorgesehen" % p)
    return fehler, info, koerper


def status_pruefen():
    """/api/zusatzinfo/status: Version, aktiv, Regeln, Fehlerzaehler. -> (fehler, info)"""
    code, body = _get("/api/zusatzinfo/status", timeout=END_TIMEOUT)
    try:
        j = json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        j = {}
    fehler, info = [], []
    if code != "200" or not isinstance(j, dict):
        return ["/api/zusatzinfo/status %s" % code], info
    if j.get("version") != VERSION_NEU or j.get("aktiv") is not True:
        fehler.append("Status %s aktiv=%s statt %s" % (j.get("version"), j.get("aktiv"), VERSION_NEU))
    reg = j.get("regeln") or {}
    for p, (r, _m, _h) in ERWARTET.items():
        if reg.get(p) != r:
            fehler.append("Regeln %s: %s statt %d" % (p, reg.get(p), r))
    if reg.get("/"):
        fehler.append("Lage-Seite hat Regeln")
    if j.get("fehler"):
        fehler.append("Zaehler fehler=%s" % j.get("fehler"))
    info.append("  Status: %s aktiv=%s, %d Seiten mit Regeln, Fehlerzaehler %s, Zustandsdatei-Fehler %s" % (
        j.get("version"), j.get("aktiv"), len(reg), j.get("fehler"), (j.get("datei") or {}).get("fehler")))
    return fehler, info


def echte_seriennummern(root):
    sns = set()

    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                ks = str(k)
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn", ks) and isinstance(v, (str, int)):
                    sns.add(str(v).strip())
                elif ks in ("others", "serials") and isinstance(v, list):
                    sns.update(str(x).strip() for x in v if isinstance(x, (str, int)))
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "sdr_wd.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                walk(json.load(handle))
        except (OSError, ValueError):
            pass
    return set(s for s in sns if len(s) >= 4)


def maske(text, sns):
    t = str(text)
    for s in sorted(sns, key=len, reverse=True):
        if s:
            t = t.replace(s, "<SN>")
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", t)


def _show(dienst, props):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)], capture_output=True, text=True, timeout=8)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def restart_dienst(dienst):
    before = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            rc = 127
        after = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
        neu = not (before.get("MainPID") and after.get("MainPID") == before.get("MainPID") and before.get("ActiveEnterTimestamp") == after.get("ActiveEnterTimestamp"))
        if rc == 0 and neu and after.get("ActiveState") in ("active", "activating", "reloading", ""):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def journal(dienst, seit):
    try:
        r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "--no-pager", "-o", "cat"], capture_output=True, text=True, timeout=30)
        return (r.stdout or "").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None


def journal_pruefen(zeilen, sns):
    """-> (fehler, info): kein Traceback, kein 'zusatzinfo FEHLER', 'zusatzinfo aktiv: ... zi3-alle' vorhanden."""
    if zeilen is None:
        return ["Journal %s nicht lesbar" % D_DASH], []
    fehler, info = [], []
    tb = [z for z in zeilen if "Traceback" in z]
    if tb:
        fehler.append("Journal seit Neustart: %s" % maske(tb[0][:150], sns))
    schlecht = [z for z in zeilen if z.startswith("zusatzinfo FEHLER") or z.startswith("zusatzinfo:")]
    if schlecht:
        fehler.append("Journal: %s" % maske(schlecht[0][:120], sns))
    aktiv = [z for z in zeilen if z.startswith("zusatzinfo aktiv:")]
    if not aktiv:
        fehler.append("Journal: 'zusatzinfo aktiv:' fehlt")
    elif VERSION_NEU not in aktiv[-1] or "selbsttest ok" not in aktiv[-1]:
        fehler.append("Journal: %s" % maske(aktiv[-1][:120], sns))
    if not fehler:
        info.append("  Journal %s seit Neustart (%d Zeilen): 'zusatzinfo aktiv', Selbsttest ok, kein Traceback" % (D_DASH, len(zeilen)))
    return fehler, info


def rueckbau(geaendert):
    for pfad, bak in reversed(geaendert):
        try:
            with open(bak, "rb") as handle:
                daten = handle.read()
            schreibe(pfad, daten, vorbild=bak)
            print("Rollback: %s aus %s" % (os.path.basename(pfad), os.path.basename(bak)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s - bitte %s zurueckkopieren" % (pfad, exc, os.path.basename(bak)))


NEUSTART = None   # Testhaken
JOURNAL = None    # Testhaken


def anwenden(root, dry, kein, live=True, boot_max=None):
    t_start = time.time()
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    plan = planen(root)
    for z in plan["info"]:
        print(z)
    if plan["art"] == "schon":
        print("schon angewandt (zusatzinfo.py %s), nichts zu tun" % VERSION_NEU)
        return 0
    neu = plan["neu"]
    print("zusatzinfo.py: %s %s/%d -> %s %s/%d (nur diese Datei)" % (
        plan["name"], sha256(plan["alt"])[:16], len(plan["alt"]), VERSION_NEU, sha256(neu)[:16], len(neu)))
    if dry:
        print("dry-run: nichts geschrieben, kein Neustart (waere: zusatzinfo.py ersetzen, Neustart %s)" % D_DASH)
        return 0
    sns = echte_seriennummern(root) if live else set()
    vorher_s = {}
    if live and not kein:
        print("Vorher (sequentiell, Timeout 15 s je Seite):")
        alle = SEITEN + APIS + HINWEIS_APIS
        vorher_s = messen(alle)
        for p in alle:
            print("  Vorher %-22s %s%s" % (p, vorher_s[p], " (nur Hinweis)" if p in HINWEIS_APIS else ""))
        c, d = status_api()
        print("  Vorher %s -> %s loading=%s" % (STATUS_API, c, d.get("loading") if isinstance(d, dict) else None))
    st = stempel()
    geaendert = []
    gestartet = False
    try:
        bak = sichern(plan["pfad"], st)
        print("Backup", bak)
        geaendert.append((plan["pfad"], bak))
        schreibe(plan["pfad"], neu, vorbild=bak)
        with open(plan["pfad"], "rb") as handle:
            nach = handle.read()
        if sha256(nach) != sha256(neu) or len(nach) != len(neu):
            raise Stop("STOP: zusatzinfo.py nach Schreiben %s/%d" % (sha256(nach)[:16], len(nach)))
        print("geschrieben zusatzinfo.py sha256 %s bytes %d" % (sha256(nach), len(nach)))
        if not live or kein:
            print("Neustart uebersprungen%s" % ((" (--kein-neustart): wirkt erst nach sudo systemctl restart %s" % D_DASH) if kein else " (Testordner)"))
            return 0
        seit_d = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(1.1)
        if (NEUSTART or restart_dienst)(D_DASH) != 0:
            raise Stop("STOP Neustart %s" % D_DASH)
        gestartet = True
        print("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        fehler = []
        erg, ende_t, x5 = boot_messung(SEITEN + APIS, boot_max)
        for p in SEITEN + APIS:
            codes = {}
            for _t, c in erg[p]:
                codes[c] = codes.get(c, 0) + 1
            print("  Boot %-22s %s" % (p, " ".join("%s:%d" % kv for kv in sorted(codes.items())) or "kein Abruf"))
        if x5:
            fehler.append("5xx in der Boot-Phase: %s @ %.1f s -> %s" % x5[0])
        if ende_t is None:
            fehler.append("%s: loading nach %d s nicht false" % (STATUS_API, boot_max))
        else:
            print("  Boot-Ende (loading=false) nach %.1f s; Endpruefung: bis zu %d Versuche, Timeout %d s ..." % (ende_t, END_VERSUCHE, END_TIMEOUT))
            fe, ei, koerper = endpruefung(SEITEN + APIS, vorher_s)
            for z in ei:
                print(z)
            fehler.extend(fe)
            sf, si = status_pruefen()
            fehler.extend(sf)
            for z in si:
                print(z)
            for p in HINWEIS_APIS:
                print("  Hinweis %-22s %s (vorher %s, kein Kriterium)" % (p, _get(p, timeout=END_TIMEOUT)[0], vorher_s.get(p)))
            txt = koerper.get("/", b"").decode("utf-8", "replace")
            if any(sn and sn in txt for sn in sns):
                fehler.append("Seriennummer in /")
            else:
                print("  echte Seriennummern in der Lage-Seite: 0")
        zeilen = (JOURNAL or journal)(D_DASH, seit_d)
        jf, ji = journal_pruefen(zeilen, sns)
        fehler.extend(jf)
        for z in ji:
            print(z)
        if fehler:
            raise Stop("STOP: " + "; ".join(fehler[:4]))
        print("ok, neu gestartet: %s; sonst nichts. Laufzeit %.0f s" % (D_DASH, time.time() - t_start))
        return 0
    except (Stop, OSError, SyntaxError) as exc:
        print(maske(exc, sns) if isinstance(exc, Stop) else "STOP: %s: %s" % (type(exc).__name__, str(exc)[:120]))
        rueckbau(geaendert)
        if live and not kein and gestartet:
            print("Rollback: Neustart %s mit altem Stand" % D_DASH)
            (NEUSTART or restart_dienst)(D_DASH)
        print("Laufzeit %.0f s" % (time.time() - t_start))
        return 2 if isinstance(exc, Stop) else 1


# ---------------------------------------------------------------- Selbsttest

class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("FEHLER: %s" % msg)


def _flask_ok():
    try:
        import flask
        return bool(flask)
    except ImportError:
        return False


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for p in (os.environ.get("ZUSATZINFO_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and os.path.abspath(p) != here and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


def _modul_laden():
    ns = {"__name__": "zusatzinfo"}
    exec(compile(modul_neu(), "zusatzinfo.py", "exec"), ns)
    return ns


def _sandbox():
    import contextlib
    import io
    global BEKANNT, HOLE, NEUSTART, JOURNAL
    tmp = tempfile.mkdtemp(prefix="apply-%s-sb-" % KENNUNG)
    alt_bekannt = dict(BEKANNT)
    try:
        dash = "x = 1\n" + "\n".join(HAKEN) + "\n"
        alt = b"AKTIV = False\n# alter Stand\n"
        BEKANNT = dict(BEKANNT)
        BEKANNT[sha256(alt)] = ("Testausgang", len(alt))

        def datei(n, inhalt):
            with open(os.path.join(tmp, n), "wb") as handle:
                handle.write(inhalt if isinstance(inhalt, bytes) else inhalt.encode("utf-8"))

        def lies(n):
            with open(os.path.join(tmp, n), "rb") as handle:
                return handle.read()

        datei("dashboard.py", dash)
        datei("zusatzinfo.py", alt)
        os.chmod(os.path.join(tmp, "zusatzinfo.py"), 0o640)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r1 = anwenden(tmp, True, False, live=False)
        _ck(r1 == 0 and lies("zusatzinfo.py") == alt and "dry-run" in buf.getvalue(), "dry-run schreibt nichts")
        with contextlib.redirect_stdout(io.StringIO()):
            r2 = anwenden(tmp, False, True, live=False)
        _ck(r2 == 0 and sha256(lies("zusatzinfo.py")) == MOD_SHA and len(lies("zusatzinfo.py")) == MOD_N, "--kein-neustart schreibt Endstand")
        _ck((os.stat(os.path.join(tmp, "zusatzinfo.py")).st_mode & 0o777) == 0o640, "Modus bleibt")
        baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG + "-" in p]
        _ck(len(baks) == 1 and open(os.path.join(tmp, baks[0]), "rb").read() == alt, "Backup mit altem Stand")
        _ck(lies("dashboard.py") == dash.encode(), "dashboard.py unveraendert")
        _ck(not [p for p in os.listdir(tmp) if p.endswith("-tmp")], "keine tmp-Reste")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r3 = anwenden(tmp, False, True, live=False)
        _ck(r3 == 0 and "schon angewandt" in buf.getvalue(), "zweiter Lauf: nichts zu tun")
        with contextlib.redirect_stdout(io.StringIO()):
            rueckbau([(os.path.join(tmp, "zusatzinfo.py"), os.path.join(tmp, baks[0]))])
        _ck(lies("zusatzinfo.py") == alt, "Rollback stellt Ausgang her")
        # unbekannter Stand -> Stop mit Hash
        datei("zusatzinfo.py", b"fremd\n")
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                anwenden(tmp, False, True, live=False)
            _ck(False, "unbekannter Stand muss stoppen")
        except Stop as e:
            _ck(sha256(b"fremd\n") in str(e) and "Nichts geschrieben" in str(e) and lies("zusatzinfo.py") == b"fremd\n", "unbekannter Stand -> STOP mit Hash, nichts geschrieben")
        # Haken fehlt
        datei("zusatzinfo.py", alt)
        datei("dashboard.py", "x = 1\n")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                anwenden(tmp, False, True, live=False)
            _ck(False, "fehlender Haken muss stoppen")
        except Stop as e:
            _ck("Haken" in str(e) and lies("zusatzinfo.py") == alt, "Haken fehlt -> STOP")
        datei("dashboard.py", dash)
        # Live-Ablauf mit Attrappen: gut / schlecht -> Rollback
        neu_modul = modul_neu()
        energie = _modul_laden()["_FIXTURE_ENERGIE"]
        marked = energie.replace('<div class="card', '<div data-zi="a.b" class="card', 6) + '<script id="zi-js"></script>'
        stat_ok = {"version": VERSION_NEU, "aktiv": True, "fehler": 0, "regeln": dict((p, v[0]) for p, v in ERWARTET.items()), "datei": {"fehler": None}}

        def mk_hole(lage="<html>ok</html>", status=None, loading=False, code_energie="200"):
            def h(pfad, t=8):
                if pfad == STATUS_API:
                    return "200", json.dumps({"loading": loading}).encode()
                if pfad == "/api/zusatzinfo/status":
                    return "200", json.dumps(status or stat_ok).encode()
                if pfad == "/":
                    return "200", lage.encode()
                if pfad == "/energie":
                    return code_energie, marked.encode()
                if pfad in ERWARTET:
                    n = ERWARTET[pfad][1]
                    return "200", ('<div data-zi="a.b" class="card"></div>' * n + '<script id="zi-js"></script>').encode()
                return "200", b"{}"
            return h

        gut_journal = lambda d, s: ["Dashboard start", "zusatzinfo aktiv: zusatzinfo selbsttest ok (%s, Regeln 46)" % VERSION_NEU]
        starts = []
        global SEITE_PAUSE_S, END_VERSUCHE
        alt_p, alt_v = SEITE_PAUSE_S, END_VERSUCHE
        SEITE_PAUSE_S, END_VERSUCHE = 0, 1
        try:
            def lauf(hole, journal_fn):
                globals()["HOLE"] = hole
                globals()["NEUSTART"] = lambda d: (starts.append(d), 0)[1]
                globals()["JOURNAL"] = journal_fn
                datei("zusatzinfo.py", alt)
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    rc = anwenden(tmp, False, False, live=True, boot_max=5)
                return rc, buf2.getvalue()
            rc, out = lauf(mk_hole(), gut_journal)
            _ck(rc == 0 and sha256(lies("zusatzinfo.py")) == MOD_SHA and starts == [D_DASH] and "ok, neu gestartet" in out, "Live-Ablauf gut (nur prepper-dashboard neu)")
            # keine Zeitsperre: auch in Minute 45 laeuft der Ablauf
            alt_bj = globals()["berlin_jetzt"]
            globals()["berlin_jetzt"] = lambda: datetime(2026, 12, 5, 8, 45, 0)
            try:
                starts[:] = []
                rc, out = lauf(mk_hole(), gut_journal)
                _ck(rc == 0 and starts == [D_DASH], "Minute 45: keine Zeitsperre, Ablauf ok")
            finally:
                globals()["berlin_jetzt"] = alt_bj
            starts[:] = []
            rc, out = lauf(mk_hole(lage="<html><div data-zi=\"x\"></div></html>"), gut_journal)
            _ck(rc == 2 and lies("zusatzinfo.py") == alt and len(starts) == 2 and "Lage-Seite ist markiert" in out, "Lage markiert -> Rollback + Neustart")
            starts[:] = []
            rc, out = lauf(mk_hole(), lambda d, s: ["Traceback (most recent call last):", "zusatzinfo aktiv: x"])
            _ck(rc == 2 and lies("zusatzinfo.py") == alt and "Traceback" in out, "Traceback im Journal -> Rollback")
            starts[:] = []
            rc, out = lauf(mk_hole(), lambda d, s: ["zusatzinfo FEHLER: ImportError - Seiten wie bisher"])
            _ck(rc == 2 and lies("zusatzinfo.py") == alt, "'zusatzinfo FEHLER' im Journal -> Rollback")
            rc, out = lauf(mk_hole(status=dict(stat_ok, version="zi2-alle")), gut_journal)
            _ck(rc == 2 and lies("zusatzinfo.py") == alt, "Status mit alter Version -> Rollback")
            rc, out = lauf(mk_hole(code_energie="500"), gut_journal)
            _ck(rc == 2 and lies("zusatzinfo.py") == alt and "5xx" in out, "5xx -> Rollback")
            rc, out = lauf(mk_hole(loading=True), gut_journal)
            _ck(rc == 2 and lies("zusatzinfo.py") == alt and "loading" in out, "loading bleibt true -> Rollback")
            # /energie mit zu wenig Kacheln: hart; andere Seite: nur Hinweis
            schwach = dict(stat_ok)
            h0 = mk_hole()

            def h_weniger(pfad, t=8):
                if pfad == "/pi":
                    return "200", b'<div data-zi="a.b"></div><script id="zi-js"></script>'
                return h0(pfad, t)
            rc, out = lauf(h_weniger, gut_journal)
            _ck(rc == 0 and "Hinweis: /pi" in out, "weniger Kacheln auf /pi nur Hinweis")
        finally:
            SEITE_PAUSE_S, END_VERSUCHE = alt_p, alt_v
            HOLE = None
            NEUSTART = None
            JOURNAL = None
    finally:
        BEKANNT = alt_bekannt
        shutil.rmtree(tmp, ignore_errors=True)


def _flask_tests():
    """Mini-App mit dem eingebetteten Modul: Seiten, Marker, API, 403, 304, Zustand ueber 'Neustart'."""
    import flask
    ns = _modul_laden()
    tmp = tempfile.mkdtemp(prefix="apply-%s-fl-" % KENNUNG)
    try:
        ns["init"](tmp)
        app = flask.Flask("zi_test")

        def same_origin(rq, header, need_json):
            o = rq.headers.get("Origin") or ""
            return rq.headers.get(header) == "1" and o.endswith("//" + rq.host) and (not need_json or "json" in (rq.content_type or ""))

        fix = ns["_FIXTURE_ENERGIE"]
        leer = "<html><head></head><body><div class=\"card\"><div class=\"title\">Lage</div></div></body></html>"

        @app.route("/energie")
        def energie():
            return flask.Response(fix, mimetype="text/html")

        @app.route("/")
        def lage():
            return flask.Response(leer, mimetype="text/html")

        @app.route("/news")
        def news():
            return flask.Response(leer, mimetype="text/html")

        @app.route("/api/zusatzinfo", methods=["GET", "POST"])
        def zi_api():
            return ns["api"](flask.request, same_origin)

        @app.route("/api/zusatzinfo/status")
        def zi_status():
            return ns["status_api"]()

        @app.after_request
        def nach(resp):
            return ns["nach_antwort"](resp, flask.request.path)

        c = app.test_client()
        e = c.get("/energie").get_data(as_text=True)
        _ck(e.count('<div data-zi="') == 6 and 'id="zi-js"' in e and 'id="zi-css"' in e, "Flask: /energie 6 Kacheln markiert")
        la = c.get("/").get_data(as_text=True)
        _ck(' data-zi="' not in la and 'id="zi-css"' not in la and 'id="zi-js"' not in la and la.count('"aktiv":false') == 1, "Flask: Lage nur inerter Marker")
        nw = c.get("/news").get_data(as_text=True)
        _ck(' data-zi="' not in nw and 'id="zi-css"' not in nw, "Flask: /news unberuehrt")
        H = {"Origin": "http://localhost", "X-Zi-Post": "1"}
        _ck(c.post("/api/zusatzinfo", json={"p": "/energie", "k": "energie.strom", "o": 1}).status_code == 403, "Flask: POST ohne Header 403")
        _ck(c.post("/api/zusatzinfo", json={"p": "/energie", "k": "energie.strom", "o": 1}, headers={"Origin": "http://evil.example", "X-Zi-Post": "1"}).status_code == 403, "Flask: POST fremder Origin 403")
        _ck(c.post("/api/zusatzinfo", json={"p": "/energie", "k": "energie.strom", "o": 1}, headers=H).status_code == 200, "Flask: POST ok")
        _ck(c.post("/api/zusatzinfo", json={"p": "/", "k": "lage.uhr", "o": 1}, headers=H).status_code == 400, "Flask: Lage-Schluessel abgewiesen")
        _ck(c.post("/api/zusatzinfo", json={"p": "/pegel", "k": "pegel.p24228009", "o": 1}, headers=H).status_code == 200, "Flask: Pegel-Serienschluessel ok")
        r = c.get("/api/zusatzinfo?p=/energie")
        _ck(r.status_code == 200 and r.get_json().get("s") == {"energie.strom": 1}, "Flask: GET Zustand je Seite")
        _ck(c.get("/api/zusatzinfo?p=/energie", headers={"If-None-Match": r.headers.get("ETag")}).status_code == 304, "Flask: ETag 304")
        e2 = c.get("/energie").get_data(as_text=True)
        _ck('"energie.strom":1' in e2, "Flask: Zustand in der Seite eingebettet")
        # 'Neustart': neues Modul + gleiche Datei -> Zustand bleibt
        ns2 = _modul_laden()
        ns2["init"](tmp)
        _ck('"energie.strom":1' in ns2["in_seite"](fix, "/energie"), "Flask: Zustand ueberlebt Neustart")
        st = c.get("/api/zusatzinfo/status").get_json()
        _ck(st.get("version") == VERSION_NEU and st.get("aktiv") is True and st.get("fehler") == 0, "Flask: Status zi4-alle aktiv, Fehlerzaehler 0")
        # Haken-Reihenfolge: ein SPAETER registrierter Haken (wie Datalink/ACARS) fuegt eine Kachel ein; nach dem ersten Request muss sie markiert sein
        ns3 = _modul_laden()
        ns3["init"](tmp)
        app3 = flask.Flask("zi_order")

        @app3.route("/adsb")
        def adsb3():
            return flask.Response('<html><head></head><body><div class="grid"></div></body></html>', mimetype="text/html")

        def _zi_after(resp):
            return ns3["nach_antwort"](resp, flask.request.path)

        def spaeter(resp):
            if flask.request.path == "/adsb" and resp.mimetype == "text/html":
                b = resp.get_data(as_text=True)
                karte = ('<div class="card full" id="acarsBox"><div style="font-weight:600">Datalink \u00b7 ACARS/VDL2</div>'
                         '<div id="acKopf">Noch keine Meldung</div><div id="acListe"></div><div id="acVerkehr"></div></div>')
                resp.set_data(b.replace('<div class="grid">', '<div class="grid">' + karte, 1))
            return resp
        lst3 = app3.after_request_funcs.setdefault(None, [])
        lst3.insert(0, _zi_after)
        lst3.insert(0, spaeter)
        c3 = app3.test_client()
        r1 = c3.get("/adsb").get_data(as_text=True)
        r2 = c3.get("/adsb").get_data(as_text=True)
        _ck('id="acarsBox"' in r1 and '<div data-zi="adsb.acars"' not in r1 and '<div data-zi="adsb.acars"' in r2, "Flask: spaeter Haken - ACARS-Kachel ab dem 2. Request markiert (Haken wandert nach hinten)")
        _ck(lst3[0].__name__ == "_zi_after", "Flask: _zi_after wieder an Index 0")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _node_check():
    import re as _re
    ns = _modul_laden()
    try:
        r = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        print("selftest: node nicht vorhanden - JS-Syntaxpruefung uebersprungen")
        return
    if r.returncode != 0:
        return
    tmp = tempfile.mkdtemp(prefix="apply-%s-js-" % KENNUNG)
    try:
        pfad = os.path.join(tmp, "zi.js")
        with open(pfad, "w") as handle:
            handle.write(ns["JS_TEXT"])
        rc = subprocess.run(["node", "--check", pfad], capture_output=True, text=True, timeout=30)
        _ck(rc.returncode == 0, "node --check JS")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("ZUSATZINFO_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: System-Python hat kein Flask, starte mit %s" % py, flush=True)
            os.environ["ZUSATZINFO_SKIP_VENV"] = "1"
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    _R.n, _R.fehler = 0, []
    ns = _modul_laden()
    meldung = ns["selbsttest"]()
    _ck("selbsttest ok" in meldung and VERSION_NEU in meldung, "Modul-Selbsttest: %s" % meldung[:80])
    print("selftest modul:", meldung)
    _ck(ns["VERSION"] == VERSION_NEU and ns["AKTIV"] is True and "/" not in ns["RULES"], "Version, aktiv, Lage ohne Regeln")
    _ck(dict((p, len(v)) for p, v in ns["RULES"].items()) == dict((p, v[0]) for p, v in ERWARTET.items()), "Regelzahlen je Seite = Erwartung")
    _ck(len(BEKANNT) == 4 and MOD_SHA not in BEKANNT, "bekannte Staende")
    # Anzeigetexte kurz, keine Seriennummern/Schluessel im Modul
    _ck(not re.search(r"(?i)api[_-]?key|token|passw", modul_neu().decode("utf-8")), "keine Geheimnisse im Modul")
    _sandbox()
    if _flask_ok():
        _flask_tests()
        flask_txt = "Flask-Mini-App (Seiten, API 403/200/304, Zustand ueber Neustart)"
    else:
        flask_txt = "Flask-Teil uebersprungen (kein Flask, kein venv-Python)"
        print("selftest: " + flask_txt)
    _node_check()
    if _R.fehler:
        print("selftest: %d von %d Pruefungen FEHLGESCHLAGEN" % (len(_R.fehler), _R.n))
        return 1
    print("selftest ok (%d Pruefungen: Modul-Selbsttest, Sandbox dry-run/kein-neustart/Backup/Rollback/Guards, Live-Ablauf mit/ohne Zeitsperre (Minute 45 ok) mit Attrappen inkl. "
          "Auto-Rollback, %s, node --check)" % (_R.n, flask_txt))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    parser.add_argument("--messdauer", type=int, default=None, help="max. Wartezeit auf loading=false in s (Standard 240)")
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live, boot_max=a.messdauer)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
