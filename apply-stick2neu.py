#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-stick2neu: Stick 2 (ACARS/VDL2 + UKW-RDS) gegen den neuen Nooelec NESDR SMArt v5 tauschen (Frank, 05.12.2026).

Phase 1 (nur lesen, nie schreiben): Der neue Stick MUSS am selben Port 1-1.1.4.4 stecken wie der alte. Frank steckt vor oder WAEHREND des
  Laufs an; das Skript wartet bis 120 s auf ein RTL-Geraet an genau diesem Pfad und wertet danach aus:
  Kernel-Journal (nur Zeilen zu Port 1-1.1.4.4 und dessen Hub): Enumeration ok? Fehler -110/-71/-32, Reset, Disconnect, Over-current,
  'disabled by hub', Wiederholversuche; Spannung (vcgencmd get_throttled + Kernel 'Under-voltage'); sysfs/lsusb: Geraet am erwarteten
  Pfad, Speed, bMaxPower, Hub selbst-/busversorgt; Stabilitaet (keine Neuverbindung waehrend der Beobachtung).
  Diagnose:  'NEUER STICK SAUBER ERKANNT -> alter Stick war defekt'   oder   'GLEICHE FEHLER -> Port/Hub/Strom'  (oder unsauber/kein Ereignis).
Phase 2 (nur wenn Phase 1 sauber): neue Seriennummer aus sysfs lesen (wird NIE ausgegeben; nur 'neu, eindeutig' bzw. Kollision), pruefen:
  nur Ziffern (prepper-sdr akzeptiert nur 1-16 Ziffern), keine Werks-SN (00000000/00000001/leer), nicht gleich Stick 1, Stick 3 (Flugfunk),
  Airspy oder einem anderen angeschlossenen Geraet. Bei Werks-SN/Kollision: STOP mit Erklaerung; rtl_eeprom nur nach Franks Freigabe,
  nie automatisch. Sonst: in sdr_config.json (devs[] mit Rolle hobby = Stick 2; Rolle, Name, ppm, USB-ID bleiben) nur die alte Stick-2-SN
  durch die neue ersetzen (Textersatz, Rest der Datei byte-gleich; ggf. stick2.serial/sdr_serials.local.json nur wenn sie dieselbe alte SN
  tragen), Backup sdr_config.json.bak-stick2neu-<zeit>, atomar, nur prepper-sdr neu starten (ACARS/VDL2 und RDS laufen im Hobby-Planer
  von prepper-sdr, kein eigener Dienst; das Dashboard liest die Datei per mtime und braucht keinen Neustart).
  Danach: frischer SDR-Status (bis 180 s, Zeitstempel/Quelle nach Neustart; /api/sdr/status liegt unter 'status', Live-Stand oft in lagezentrum.db):
  Stick 2 (Rolle hobby, Planer s3) aktiv; Airspy/Stick 1/Stick 3 unveraendert; Journal ohne Traceback, acarsDatalink aktiv;
  ACARS/VDL2-Decoder (Information, laeuft nur im Slot); alle Seiten/APIs 200 (sequentiell); Lage unveraendert; Flugfunk wieder da.
  Auto-Rollback (sdr_config.json zurueck, prepper-sdr neu starten).
HARTE REGELN: kein USB-Reset, kein unbind/authorized/usbreset, nichts an Eaton-USV (1-1 Port 3), Airspy (1-1 Port 4) oder USB3-Hub 2.
  Das Skript ruft nur journalctl/dmesg/vcgencmd/lsusb/pgrep (lesen) und systemctl restart prepper-sdr auf. Keine Seriennummern in Ausgaben.
  Keine Zeitsperre. Nichts auf GitHub.
Optionen: --selftest (venv-Umschaltung) --nur-diagnose (nur Phase 1) --dry-run (Phase 1+2 ohne Schreiben/Neustart) --warte S (Standard 120)
  --port PFAD (Standard 1-1.1.4.4) --trotzdem (Phase 2 auch bei Warnungen, aber nie ohne Geraet am Port) --kein-neustart --basis DIR
  --phase2-only (Phase 1 kurz: Portpruefung 5 s, Stick steckt schon; sonst wie der volle Lauf)"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "stick2neu"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("STICK2NEU_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
PORT_SOLL = "1-1.1.4.4"
WARTE_GERAET_S = int(os.environ.get("STICK2NEU_WARTE_S") or 120)
STAB_S = int(os.environ.get("STICK2NEU_STAB_S") or 15)
WARTE_SDR_S = int(os.environ.get("STICK2NEU_SDR_S") or 180)
WARTE_FF_S = int(os.environ.get("STICK2NEU_FF_S") or 90)
ACARS_BEOB_S = int(os.environ.get("STICK2NEU_ACARS_S") or 180)
BOOT_MAX_S = int(os.environ.get("STICK2NEU_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
KETTE_LUECKE_S = 60            # Fehlerzeilen derselben Steck-Episode: Abstand hoechstens 60 s
VORLAUF_BEREITS_S = 1800       # war der Stick schon vor Skriptstart da: Journal bis 30 min zurueck, aber nur die letzte Episode
VORLAUF_NEU_S = 600            # Stick (noch) nicht da: Fehlerzeilen der letzten Steck-Episode bis 10 min vor Start (Frank steckt evtl. kurz vor dem Start an)
STATUS_API = "/api/sysboot/status"
CONFIG = "sdr_config.json"
SERIALS_LOCAL = "sdr_serials.local.json"
FF_ROLLE = "flugfunk_rolle.json"
FF_PY = "flugfunk.py"

RTL_IDS = ("0bda:2838", "0bda:2832")
AIRSPY_ID = "1d50:60a1"
WERKS_SN = ("", "00000000", "00000001")
SN_RE = re.compile(r"^[0-9]{1,16}$")
ROLLE_STICK2 = "hobby"

SEITEN = ["/", "/energie", "/speicher", "/luft", "/pegel", "/lokale-energie", "/umwelt", "/adsb", "/zuhause", "/mesh", "/pi", "/funk",
          "/karte", "/mesh2", "/news", "/system", "/aprs", "/rundfunk"]
APIS = ["/api/sdr/status", "/api/t4/status", "/api/flugfunk", "/api/lage_grund", "/api/acars", "/api/zusatzinfo", "/api/zusatzinfo/status"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]

# Testhaken (nur im Selbsttest gesetzt)
HOLE = None          # (pfad, timeout) -> (code, body)
RUN = None           # (cmd, timeout) -> (rc, stdout)
SYSFS = "/sys/bus/usb/devices"
UHR = None           # () -> epoch
SCHLAF = None        # (sekunden)
GEHEIM = set()       # Seriennummern, die nie ausgegeben werden


class Stop(Exception):
    pass


# ---------------------------------------------------------------- Helfer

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


def maske(text):
    """Bekannte Seriennummern ersetzen (laengste zuerst)."""
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def maske_streng(text):
    """Zusaetzlich jede lange Ziffern-/Hexfolge (fuer Journalzeilen)."""
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", maske(text))


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def merke_geheim(*werte):
    for w in werte:
        if isinstance(w, bool):
            continue
        if isinstance(w, (str, int)):
            s = str(w).strip()
            if len(s) >= 4:
                GEHEIM.add(s)
                GEHEIM.add(s.upper())
                GEHEIM.add(s.lower())


def lauf(cmd, timeout=15):
    """Einziger Prozessaufruf des Skripts. Erlaubt: journalctl/dmesg/vcgencmd/lsusb/pgrep lesen, systemctl show/restart prepper-sdr."""
    ok = False
    name = os.path.basename(cmd[0]) if cmd else ""
    if name in ("journalctl", "dmesg", "vcgencmd", "lsusb", "pgrep"):
        ok = True
    elif name == "systemctl" and len(cmd) >= 3 and (cmd[1] == "show" or (cmd[1] == "restart" and cmd[2] == D_SDR)):
        ok = True
    elif name == "sudo" and cmd[1:4] == ["systemctl", "restart", D_SDR] and len(cmd) == 4:
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:2]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr if name in ("dmesg",) else "")
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def lesen(pfad):
    try:
        with open(pfad, "r", encoding="utf-8", errors="replace") as h:
            return h.read().strip()
    except OSError:
        return None


# ---------------------------------------------------------------- sysfs

def sysfs_geraet(pfad, root=None):
    """USB-Geraet an genau diesem sysfs-Pfad (egal welche ID) oder None. Nur lesen."""
    root = SYSFS if root is None else root
    d = os.path.join(root, pfad)
    vid, pid = lesen(os.path.join(d, "idVendor")), lesen(os.path.join(d, "idProduct"))
    if not vid or not pid:
        return None
    g = {"pfad": pfad, "usb": "%s:%s" % (vid.lower(), pid.lower())}
    for k in ("speed", "devnum", "busnum", "bMaxPower", "bmAttributes", "product", "manufacturer", "serial", "version"):
        g[k] = lesen(os.path.join(d, k))
    return g


def sysfs_hub(pfad, root=None):
    """Elterngeraet (Hub) des Pfads: 1-1.1.4.4 -> 1-1.1.4. Nur lesen."""
    parent = pfad.rpartition(".")[0]
    if not parent:
        return None
    g = sysfs_geraet(parent, root)
    if g is not None:
        g["pfad"] = parent
    return g


def sysfs_alle_sdr(root=None):
    root = SYSFS if root is None else root
    out = []
    try:
        namen = sorted(os.listdir(root))
    except OSError:
        return out
    for n in namen:
        g = sysfs_geraet(n, root)
        if g and (g["usb"] in RTL_IDS or g["usb"] == AIRSPY_ID):
            out.append(g)
    return out


def hub_text(h):
    if not h:
        return "Hub nicht lesbar"
    attr = h.get("bmAttributes") or ""
    try:
        selbst = bool(int(attr, 16) & 0x40)
        art = "selbstversorgt" if selbst else "busversorgt"
    except ValueError:
        art = "Versorgung unbekannt"
    return "Hub %s: %s, bMaxPower %s, %s Mbit/s" % (h["pfad"], art, h.get("bMaxPower") or "?", h.get("speed") or "?")


# ---------------------------------------------------------------- Kernel-Journal

TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:[.,]\d+)?\s*(Z|[+-]\d{2}:?\d{2})?\s+(.*)$")


def parse_zeile(z):
    """-> (epoch oder None, Meldung)"""
    z = str(z).strip()
    m = TS_RE.match(z)
    if not m:
        return None, re.sub(r"^\[\s*\d+\.\d+\]\s*", "", z)
    y, mo, d, h, mi, s = [int(m.group(i)) for i in range(1, 7)]
    tz = m.group(7)
    try:
        if tz in ("Z",):
            ep = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
        elif tz:
            sign = -1 if tz[0] == "-" else 1
            digits = tz[1:].replace(":", "")
            off = sign * (int(digits[:2]) * 3600 + int(digits[2:4]) * 60)
            ep = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0)) - off
        else:
            ep = time.mktime((y, mo, d, h, mi, s, 0, 0, -1))
    except (ValueError, OverflowError):
        ep = None
    msg = m.group(8)
    msg = re.sub(r"^\S+\s+kernel:\s*", "", msg)
    msg = re.sub(r"^\[\s*\d+\.\d+\]\s*", "", msg)
    return ep, msg


def kernel_zeilen(seit_epoch):
    """Kernel-Journal seit seit_epoch -> Liste (epoch, Meldung) oder None (nicht lesbar)."""
    rc, out = lauf(["journalctl", "-k", "--since", lokal_text(seit_epoch), "-o", "short-iso", "--no-pager", "-n", "20000"], timeout=40)
    if rc != 0 or not out.strip():
        rc2, out2 = lauf(["dmesg", "--time-format", "iso"], timeout=20)
        if rc2 == 0 and out2.strip():
            out = out2
        elif rc != 0 and rc2 != 0:
            return None
    res = []
    for z in out.splitlines():
        if not z.strip() or z.startswith("-- "):
            continue
        ep, msg = parse_zeile(z)
        if ep is not None and ep < seit_epoch - 1:
            continue
        res.append((ep, msg))
    return res


def port_regex(pfad):
    parent, _, num = pfad.rpartition(".")
    p_dev = re.compile(r"(?<![\w.-])%s(?![\w.])" % re.escape(pfad))
    p_port = re.compile(r"(?<![\w.-])%s-port%s\b" % (re.escape(parent), re.escape(num))) if parent else None
    p_hub = re.compile(r"\bhub %s:1\.0\b.*\bport %s\b" % (re.escape(parent), re.escape(num))) if parent else None
    return p_dev, p_port, p_hub


def port_zeile(msg, regs):
    p_dev, p_port, p_hub = regs
    return bool(p_dev.search(msg) or (p_port and p_port.search(msg)) or (p_hub and p_hub.search(msg)))


FEHLER_RE = re.compile(r"error -\d+|(?<![\w.-])-(?:110|71|32)\b|unable to enumerate|not accepting address|not responding to setup|"
                       r"Cannot enable|disabled by hub|over-current|unable to read config|can't set config|Maybe the USB cable is bad|"
                       r"device descriptor read|unable to read|attempt power cycle", re.I)
CODE_RE = re.compile(r"(?<![\w.-])-(110|71|32)\b")
FUND_RE = re.compile(r"New USB device found", re.I)
NEU_RE = re.compile(r"\bnew (?:low|full|high|super|SuperSpeed)[- ]?\w* ?(?:speed)?\s*USB device number", re.I)
DISC_RE = re.compile(r"USB disconnect", re.I)
RESET_RE = re.compile(r"\breset (?:low|full|high|super|SuperSpeed)[- ]?\w* ?(?:speed)?\s*USB device number", re.I)
OC_RE = re.compile(r"over-current", re.I)
HUBAUS_RE = re.compile(r"disabled by hub|Cannot enable port|Cannot enable\. Maybe|attempt power cycle", re.I)
UV_RE = re.compile(r"Under-voltage detected", re.I)


def episode(zeilen, regs, t0, schon_da):
    """Relevante Portzeilen der letzten Steck-Episode. -> dict mit Zaehlern.
    zeilen: [(epoch, msg)]; schon_da: Stick war bei Skriptstart schon am Port."""
    rel = [(ep, m) for ep, m in zeilen if port_zeile(m, regs)]
    boden = t0 - (VORLAUF_BEREITS_S if schon_da else VORLAUF_NEU_S)
    rel = [(ep, m) for ep, m in rel if ep is None or ep >= boden]
    idx = None
    for i, (ep, m) in enumerate(rel):
        if FUND_RE.search(m):
            idx = i

    def kette_start(ende):
        s_ = ende
        while s_ > 0:
            ep_a, ep_b = rel[s_ - 1][0], rel[s_][0]
            if ep_a is not None and ep_b is not None and ep_b - ep_a > KETTE_LUECKE_S:
                break
            s_ -= 1
        return s_

    if idx is not None:
        vor, nach = rel[kette_start(idx):idx + 1], rel[idx + 1:]
    elif rel:
        vor, nach = rel[kette_start(len(rel) - 1):], []   # nie erfolgreich: nur die letzte Steck-Episode
    else:
        vor, nach = [], []

    def zaehle(liste):
        c = {"fehler": 0, "c110": 0, "c71": 0, "c32": 0, "oc": 0, "hubaus": 0, "disc": 0, "reset": 0, "neu": 0, "fund": 0, "bsp": []}
        for _ep, m in liste:
            if FEHLER_RE.search(m):
                c["fehler"] += 1
                for code in CODE_RE.findall(m):
                    c["c" + code] += 1
                if len(c["bsp"]) < 3:
                    c["bsp"].append(maske_streng(m)[:110])
            if OC_RE.search(m):
                c["oc"] += 1
            if HUBAUS_RE.search(m):
                c["hubaus"] += 1
            if DISC_RE.search(m):
                c["disc"] += 1
            if RESET_RE.search(m):
                c["reset"] += 1
            if NEU_RE.search(m):
                c["neu"] += 1
            if FUND_RE.search(m):
                c["fund"] += 1
        return c

    vc, nc = zaehle(vor), zaehle(nach)
    # Wiederholversuche vor dem Fund: weitere 'new ... USB device number' ausser der erfolgreichen
    vc["retries"] = max(0, vc["neu"] - 1) if idx is not None else vc["neu"]
    uv = [m for ep, m in zeilen if UV_RE.search(m) and (ep is None or ep >= (vor[0][0] if vor and vor[0][0] else t0) - 2)]
    return {"fund": idx is not None, "vor": vc, "nach": nc, "zeilen": len(rel), "uv": len(uv), "mit_ts": all(ep is not None for ep, _ in rel)}


def drossel():
    """vcgencmd get_throttled -> (wert oder None)"""
    rc, out = lauf(["vcgencmd", "get_throttled"], timeout=8)
    m = re.search(r"0x([0-9a-fA-F]+)", out or "")
    if rc != 0 or not m:
        return None
    return int(m.group(1), 16)


def drossel_text(v):
    if v is None:
        return "vcgencmd nicht verfuegbar", False, False
    jetzt_uv = bool(v & 0x1)
    boot_uv = bool(v & 0x10000)
    teile = []
    if v & 0x1:
        teile.append("JETZT Unterspannung")
    if v & 0x2:
        teile.append("jetzt ARM-Takt begrenzt")
    if v & 0x4:
        teile.append("jetzt gedrosselt")
    if v & 0x8:
        teile.append("jetzt Temperaturgrenze")
    if v & 0x10000:
        teile.append("seit Boot Unterspannung aufgetreten")
    if v & 0x20000:
        teile.append("seit Boot Takt begrenzt")
    if v & 0x40000:
        teile.append("seit Boot gedrosselt")
    return ("vcgencmd get_throttled 0x%x: %s" % (v, ", ".join(teile) if teile else "alles ok")), jetzt_uv, boot_uv


# ---------------------------------------------------------------- Phase 1

def beobachte(pfad, warte, stab):
    """Wartet bis `warte` s auf ein Geraet am Pfad; danach `stab` s Stabilitaet. Nur lesen. -> dict"""
    t0 = jetzt()
    snap0 = {g["pfad"] for g in sysfs_alle_sdr()}
    g0 = sysfs_geraet(pfad)
    schon_da = g0 is not None
    ob = {"t0": t0, "schon_da": schon_da, "flaps": 0, "anders": [], "gesehen_nach": None, "geraet": None}
    if schon_da:
        ausgabe("Geraet am Port %s ist schon da - Beobachtung %d s (kein Warten noetig)." % (pfad, stab))
    else:
        ausgabe("Warte bis %d s auf ein neues RTL-Geraet am Port %s - bitte JETZT den neuen Stick genau dort anstecken (nicht umstecken, keine anderen Ports anfassen)." % (warte, pfad))
    fund_t, devnum0, letzte_meldung = None, None, t0
    while True:
        now = jetzt()
        g = sysfs_geraet(pfad)
        if g is not None:
            if fund_t is None:
                fund_t, devnum0 = now, g.get("devnum")
                ob["gesehen_nach"] = round(now - t0, 1)
                ausgabe("  Geraet am Port gesehen nach %.0f s (%s) - Stabilitaetsbeobachtung %d s ..." % (now - t0, g["usb"], stab))
            elif g.get("devnum") != devnum0:
                ob["flaps"] += 1
                devnum0, fund_t = g.get("devnum"), now
                ausgabe("  Geraet am Port hat sich neu verbunden (neue Geraetenummer) - Beobachtung beginnt neu")
            ob["geraet"] = g
            if now - fund_t >= stab:
                break
        else:
            if fund_t is not None:
                ob["flaps"] += 1
                fund_t = None
                ob["geraet"] = None
                ausgabe("  Geraet am Port ist wieder verschwunden")
            for x in sysfs_alle_sdr():
                if x["pfad"] != pfad and x["pfad"] not in snap0 and x["pfad"] not in ob["anders"]:
                    ob["anders"].append(x["pfad"])
                    ausgabe("  Hinweis: neues SDR-Geraet an ANDEREM Port %s (nicht am verlangten %s)" % (x["pfad"], pfad))
            if now - t0 >= warte:
                break
            if now - letzte_meldung >= 30:
                ausgabe("  ... noch nichts am Port (%d von %d s)" % (now - t0, warte))
                letzte_meldung = now
        schlaf(2)
    ob["t1"] = jetzt()
    return ob


def diagnose(pfad, ob, ep, uv_jetzt, uv_boot, kern_ok):
    """-> dict(urteil, text, hinweise, ok)"""
    g = ob.get("geraet")
    v, n = ep["vor"], ep["nach"]
    fehler_gesamt = v["fehler"] + n["fehler"]
    hinw = []
    if v["c110"] + v["c71"] + v["c32"] + n["c110"] + n["c71"] + n["c32"]:
        hinw.append("Kernel-Fehler -110/-71/-32 am Port (Enumeration/Kontakt)")
    if v["oc"] + n["oc"]:
        hinw.append("Over-current am Hub-Port (Strom/Kurzschluss)")
    if v["hubaus"] + n["hubaus"]:
        hinw.append("Hub hat den Port abgeschaltet (Kabel/Kontakt/EMI/Strom)")
    if ep["uv"] or uv_jetzt:
        hinw.append("Unterspannung (Netzteil/Kabel des Pi bzw. des Hubs)")
    unruhig = ob["flaps"] > 0 or n["disc"] > 0 or n["reset"] > 0
    if g is None:
        if ob["anders"]:
            return {"urteil": "anderer_port", "ok": False, "hinweise": hinw,
                    "text": "DIAGNOSE: NEUES SDR-GERAET NUR AN ANDEREM PORT (%s) - nicht am verlangten %s; der Port-Test ist damit nicht aussagekraeftig. Bitte wie besprochen an %s anstecken." % (", ".join(ob["anders"]), pfad, pfad)}
        if fehler_gesamt or v["oc"] or v["hubaus"] or ep["zeilen"] and v["neu"]:
            return {"urteil": "gleiche_fehler", "ok": False, "hinweise": hinw,
                    "text": "DIAGNOSE: GLEICHE FEHLER WIE BEIM ALTEN STICK (Geraet erscheint am Port %s nicht, Kernel meldet Fehler) -> Port/Hub/Strom, nicht der Stick." % pfad}
        return {"urteil": "kein_ereignis", "ok": False, "hinweise": hinw,
                "text": "DIAGNOSE: KEIN EREIGNIS in %d s - am Port %s ist nichts erschienen und der Kernel meldet nichts: Stick nicht (richtig) gesteckt oder kein Kontakt. Bitte pruefen und --nur-diagnose wiederholen." % (WARTE_GERAET_S if ob.get("warte") is None else ob["warte"], pfad)}
    if g["usb"] not in RTL_IDS:
        return {"urteil": "kein_rtl", "ok": False, "hinweise": hinw,
                "text": "DIAGNOSE: AM PORT %s steckt ein Geraet mit USB-ID %s - kein RTL-SDR (erwartet %s). Nichts geaendert." % (pfad, g["usb"], " oder ".join(RTL_IDS))}
    speed_ok = (g.get("speed") or "") in ("480", "5000", "10000")
    if not speed_ok:
        hinw.append("Geraet nur mit %s Mbit/s statt High-Speed 480 (Kabel/Port/Hub)" % (g.get("speed") or "?"))
    if v["retries"]:
        hinw.append("%d Wiederholversuch(e) vor der erfolgreichen Enumeration" % v["retries"])
    if unruhig:
        hinw.append("Geraet hat sich nach der Enumeration neu verbunden/zurueckgesetzt (Disconnect %d, Reset %d, Neuverbindungen %d)" % (n["disc"], n["reset"], ob["flaps"]))
    if not kern_ok:
        hinw.append("Kernel-Journal nicht lesbar - Beurteilung nur aus sysfs")
    sauber = (speed_ok and not fehler_gesamt and not v["retries"] and not unruhig and not v["oc"] + n["oc"] and not v["hubaus"] + n["hubaus"]
              and not ep["uv"] and not uv_jetzt and kern_ok)
    if sauber:
        return {"urteil": "sauber", "ok": True, "hinweise": hinw,
                "text": "DIAGNOSE: NEUER STICK SAUBER ERKANNT -> der alte Stick 2 war defekt. Port %s, Hub und Strom sind in Ordnung." % pfad}
    return {"urteil": "unsauber", "ok": False, "hinweise": hinw,
            "text": "DIAGNOSE: STICK ERKANNT, ABER NICHT SAUBER -> Port/Hub/Strom grenzwertig (siehe Hinweise); der Fehler liegt wahrscheinlich nicht nur am alten Stick."}


def phase1(pfad, warte, stab):
    """Nur lesen. -> (diag, ob, ep)"""
    t0 = jetzt()
    ausgabe("=== Stick-2-Tausch Phase 1: Diagnose Port %s (nur lesen, keine USB-Resets) ===" % pfad)
    ob = beobachte(pfad, warte, stab)
    ob["warte"] = warte
    seit = ob["t0"] - (VORLAUF_BEREITS_S if ob["schon_da"] else VORLAUF_NEU_S)
    zeilen = kernel_zeilen(seit)
    kern_ok = zeilen is not None
    if zeilen is None:
        zeilen = []
    regs = port_regex(pfad)
    ep = episode(zeilen, regs, ob["t0"], ob["schon_da"])
    g = ob.get("geraet")
    if g is not None:
        merke_geheim(g.get("serial"))
        ausgabe("  Geraet am Port: ja, USB-ID %s, Produkt '%s' (%s), Speed %s Mbit/s, bMaxPower %s, Geraetenummer %s" % (
            g["usb"], g.get("product") or "?", g.get("manufacturer") or "?", g.get("speed") or "?", g.get("bMaxPower") or "?", g.get("devnum") or "?"))
        ausgabe("  " + hub_text(sysfs_hub(pfad)))
        rc, out = lauf(["lsusb", "-s", "%s:%s" % (int(g["busnum"] or 0), int(g["devnum"] or 0))], timeout=8) if (g.get("busnum") or "").isdigit() and (g.get("devnum") or "").isdigit() else (1, "")
        if rc == 0 and out.strip():
            ausgabe("  lsusb: " + maske_streng(out.strip().splitlines()[0])[:120])
    else:
        ausgabe("  Geraet am Port: nein")
    if kern_ok:
        v, n = ep["vor"], ep["nach"]
        ausgabe("  Kernel-Journal (%d Zeilen zum Port %s/Hub): Enumeration %s; Wiederholversuche %d; Fehler -110: %d, -71: %d, -32: %d; Over-current %d; Hub-Abschaltung %d; danach Disconnect %d, Reset %d, weitere Fehler %d" % (
            ep["zeilen"], pfad, "ok (New USB device found)" if ep["fund"] else "NICHT erfolgreich", v["retries"], v["c110"] + n["c110"], v["c71"] + n["c71"], v["c32"] + n["c32"],
            v["oc"] + n["oc"], v["hubaus"] + n["hubaus"], n["disc"], n["reset"], n["fehler"]))
        for b in (v["bsp"] + n["bsp"])[:4]:
            ausgabe("    Beispiel: " + b)
        if ep["uv"]:
            ausgabe("  Kernel: %d x 'Under-voltage detected' im Zeitraum" % ep["uv"])
    else:
        ausgabe("  Kernel-Journal: nicht lesbar (journalctl/dmesg) - bitte mit sudo starten")
    txt, uv_jetzt, uv_boot = drossel_text(drossel())
    ausgabe("  Spannung: " + txt)
    ausgabe("  Stabilitaet: %d Neuverbindung(en) waehrend der Beobachtung" % ob["flaps"])
    d = diagnose(pfad, ob, ep, uv_jetzt, uv_boot, kern_ok)
    for h in d["hinweise"]:
        ausgabe("  Hinweis: " + h)
    if uv_boot and not uv_jetzt:
        ausgabe("  Hinweis: seit dem Boot gab es Unterspannung - fuer die Bewertung nur Information")
    ausgabe(d["text"])
    if d["urteil"] == "gleiche_fehler":
        ausgabe("  Naechste Schritte (nichts davon macht das Skript): Netzteil/Kabel des Pi und Hub pruefen, Stick kurz mit anderem Kabel/kurzer Verlaengerung testen, Hub-Netzteil;")
        ausgabe("  KEINE USB-Resets/unbind an Hub oder Nachbarn (Eaton-USV, Airspy, USB3-Hub 2). Phase 2 nicht ausgefuehrt, nichts geaendert.")
    elif d["urteil"] in ("unsauber", "kein_ereignis", "anderer_port", "kein_rtl"):
        ausgabe("  Phase 2 nicht ausgefuehrt, nichts geaendert.")
    ausgabe("  Phase 1 Dauer %.0f s" % (jetzt() - t0))
    return d, ob, ep


# ---------------------------------------------------------------- Konfiguration / Seriennummer

def lese_json(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as h:
            raw = h.read()
        return raw, json.loads(raw)
    except OSError:
        return None, None
    except ValueError as exc:
        raise Stop("STOP %s ist kein gueltiges JSON (%s) - nichts geaendert" % (os.path.basename(pfad), exc))


def alle_werte(o, pfad=(), d=0):
    """(pfad, wert) aller Strings/Ints als Blaetter."""
    if d > 10:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            yield from alle_werte(v, pfad + (str(k),), d + 1)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from alle_werte(v, pfad + (i,), d + 1)
    else:
        yield pfad, o


def zuordnung(root):
    """sdr_config.json lesen und die Stick-2-Stelle finden. -> dict oder Stop (statt zu raten)."""
    raw, cfg = lese_json(os.path.join(root, CONFIG))
    if cfg is None or not isinstance(cfg, dict):
        raise Stop("STOP %s fehlt oder ist kein Objekt in %s - Zuordnungsstelle unklar, nichts geaendert" % (CONFIG, root))
    z = {"raw": raw, "cfg": cfg, "modus": None, "alt": None, "name": None, "andere": {}}
    devs = cfg.get("devs") if isinstance(cfg.get("devs"), list) else None
    if cfg.get("devs_on") is True and devs:
        hob = [x for x in devs if isinstance(x, dict) and x.get("role") == ROLLE_STICK2]
        if len(hob) != 1:
            raise Stop("STOP in %s devs: %d Eintraege mit Rolle %s (erwartet genau 1) - Zuordnungsstelle unklar, nichts geaendert" % (CONFIG, len(hob), ROLLE_STICK2))
        e = hob[0]
        alt = str(e.get("serial") if e.get("serial") is not None else "").strip()
        if not alt:
            raise Stop("STOP Stick-2-Eintrag (Rolle %s) hat keine Seriennummer - Zuordnungsstelle unklar, nichts geaendert" % ROLLE_STICK2)
        z.update(modus="devs", alt=alt, name=str(e.get("name") or "Stick 2"))
        for x in devs:
            if isinstance(x, dict) and x is not e and x.get("serial") not in (None, ""):
                z["andere"][str(x.get("serial")).strip()] = "%s (Rolle %s)" % (str(x.get("name") or "Geraet"), x.get("role") or "ohne Rolle")
    else:
        s2 = cfg.get("stick2") if isinstance(cfg.get("stick2"), dict) else None
        if s2 and s2.get("enabled") and s2.get("serial"):
            z.update(modus="stick2", alt=str(s2.get("serial")).strip(), name="Stick 2")
            if cfg.get("serial"):
                z["andere"][str(cfg.get("serial")).strip()] = "Stick 1 (serial)"
        else:
            raise Stop("STOP kein devs-Register (devs_on) mit Rolle %s und kein aktives stick2.serial in %s - Zuordnungsstelle unklar, nichts geaendert" % (ROLLE_STICK2, CONFIG))
    merke_geheim(z["alt"], *z["andere"].keys())
    # weitere Stellen mit derselben alten SN (nur melden/mit ersetzen)
    z["stellen"] = [p for p, w in alle_werte(cfg) if isinstance(w, (str, int)) and not isinstance(w, bool) and str(w).strip() == z["alt"]]
    return z


def bekannte_sn(root, z):
    """Alle anderen Seriennummern mit Besitzer-Name (ohne Ausgabe der Nummern)."""
    bek = dict(z["andere"])
    cfg = z["cfg"]
    s2 = cfg.get("stick2") if isinstance(cfg.get("stick2"), dict) else {}
    if z["modus"] == "devs":
        if cfg.get("serial") not in (None, "") and str(cfg["serial"]).strip() != z["alt"]:
            bek.setdefault(str(cfg["serial"]).strip(), "Stick 1 (serial)")
        if s2.get("serial") not in (None, "") and str(s2["serial"]).strip() != z["alt"]:
            bek.setdefault(str(s2["serial"]).strip(), "stick2.serial")
    _raw, loc = lese_json(os.path.join(root, SERIALS_LOCAL))
    if isinstance(loc, dict):
        for k, v in loc.items():
            if isinstance(v, (str, int)) and str(v).strip() and str(v).strip() != z["alt"]:
                bek.setdefault(str(v).strip(), "%s (%s)" % (k, SERIALS_LOCAL))
    _raw, ff = lese_json(os.path.join(root, FF_ROLLE))
    if isinstance(ff, dict) and ff.get("serial"):
        bek.setdefault(str(ff["serial"]).strip(), "Stick 3 (Flugfunk, %s)" % FF_ROLLE)
    txt = lesen(os.path.join(root, FF_PY))
    if txt:
        m = re.search(r'^SERIAL\s*=\s*["\']([0-9A-Za-z]+)["\']', txt, re.M)
        if m:
            bek.setdefault(m.group(1), "Stick 3 (Flugfunk, Standard in %s)" % FF_PY)
    merke_geheim(*bek.keys())
    return bek


def sn_pruefen(root, z, pfad, g, andere_dev):
    """Phase 2 Pruefung. -> neue SN oder Stop. Gibt die SN nie aus."""
    neu = str((g or {}).get("serial") or "").strip()
    merke_geheim(neu)
    if neu in WERKS_SN:
        raise Stop("STOP Der neue Stick hat eine Werks-Seriennummer (%s) - die kann auf mehreren Sticks gleich sein und darf nie eine Rolle bekommen.\n"
                   "  Vorschlag (NUR nach Franks Freigabe, nicht automatisch): dem Stick mit rtl_eeprom -d INDEX -s NEUE_8STELLIGE_NUMMER eine eigene, freie Seriennummer geben\n"
                   "  (nur Ziffern, nicht gleich Stick 1/Stick 3/Airspy), danach Stick ab- und wieder anstecken und dieses Skript erneut starten. Nichts geaendert." % ("leer" if not neu else "00000000/00000001"))
    if not SN_RE.match(neu):
        raise Stop("STOP Die Seriennummer des neuen Sticks besteht nicht nur aus 1-16 Ziffern - prepper-sdr (SERIAL_RE) wuerde sie ablehnen.\n"
                   "  Vorschlag (NUR nach Franks Freigabe): mit rtl_eeprom -d INDEX -s NEUE_8STELLIGE_NUMMER eine reine Ziffern-Nummer schreiben, Stick ab- und anstecken, Skript erneut starten. Nichts geaendert.")
    bek = bekannte_sn(root, z)
    for sn, besitzer in bek.items():
        if sn.upper() == neu.upper():
            raise Stop("STOP Kollision: die Seriennummer des neuen Sticks ist schon vergeben an %s. Nichts geaendert.\n"
                       "  Vorschlag (NUR nach Franks Freigabe): neue, freie Ziffern-Seriennummer per rtl_eeprom -d INDEX -s NEUE_8STELLIGE_NUMMER schreiben." % besitzer)
    for x in andere_dev:
        if x["pfad"] != pfad and str(x.get("serial") or "").strip().upper() == neu.upper():
            raise Stop("STOP Doppelte Seriennummer: ein anderes angeschlossenes Geraet (Port %s) hat dieselbe Seriennummer wie der neue Stick. Nichts geaendert.\n"
                       "  Vorschlag (NUR nach Franks Freigabe): neue, freie Ziffern-Seriennummer per rtl_eeprom -d INDEX -s NEUE_8STELLIGE_NUMMER." % x["pfad"])
    ausgabe("  Seriennummer des neuen Sticks: neu, eindeutig (nur Ziffern, keine Werks-SN, keine Kollision mit Stick 1/Stick 3/Airspy/anderen Geraeten)")
    return neu


def text_ersetzen(raw, alt, neu, anzahl_json):
    """Alle JSON-String-Werte "alt" -> "neu" im Text; Anzahl muss anzahl_json entsprechen (sonst Stop). Rest byte-gleich."""
    muster = re.compile(r'(?<=")%s(?=")' % re.escape(alt))
    treffer = muster.findall(raw)
    if len(treffer) != anzahl_json:
        raise Stop("STOP die alte Seriennummer steht im Text %d mal als String, im JSON aber %d mal - ungewoehnliches Format (Zahl statt String?), Zuordnung unklar, nichts geaendert" % (len(treffer), anzahl_json))
    return muster.sub(neu, raw)


def sichern(pfad):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, stempel())
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(x for x in os.listdir(ordner) if x.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten):
    """Atomar (tmp + fsync + replace); Besitzer/Modus der alten Datei bleiben."""
    st = os.stat(pfad) if os.path.exists(pfad) else None
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as h:
        h.write(daten if isinstance(daten, bytes) else daten.encode("utf-8"))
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


# ---------------------------------------------------------------- Dienste / HTTP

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
    if dienst != D_SDR:
        raise RuntimeError("nur %s darf neu gestartet werden" % D_SDR)
    before = unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        rc, _out = lauf(cmd, timeout=180)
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
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


def warte_loading(maxs):
    """Dashboard fertig gestartet? /api/sysboot/status loading=false (404 = kein sysboot -> ok)."""
    t0 = jetzt()
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            if json_von(body).get("loading") is False:
                return True
        elif code == "404":
            return True
        if jetzt() - t0 > maxs:
            return False
        schlaf(3)


def sdr_status():
    """Rohantwort von /api/sdr/status (Huelle mit 'status', 'age_s', 'now' - nicht der Registerstand selbst)."""
    code, body = hole("/api/sdr/status", END_TIMEOUT)
    j = json_von(body) if code == "200" else {}
    return j


def status_kern(st):
    """Echten Registerstand aus der API-Huelle oder aus einer flachen Datei/DB holen."""
    if not isinstance(st, dict) or not st:
        return {}
    innen = st.get("status")
    if isinstance(innen, dict) and (
        innen.get("devs") is not None or innen.get("t") is not None
        or innen.get("dual") is not None or innen.get("s3") is not None or innen.get("air") is not None
    ):
        return innen
    return st


def status_t(st):
    """Zeitstempel des Registerstands (innen 't', sonst 0). Nicht das 'now' der API-Huelle."""
    k = status_kern(st) if isinstance(st, dict) else {}
    t = k.get("t")
    try:
        if t is not None and not isinstance(t, bool):
            v = float(t)
            if v > 0:
                return v
    except (TypeError, ValueError):
        pass
    return 0.0


def status_fresh(st, t_restart):
    """Nur ein Stand mit Zeitstempel nach dem Neustart gilt als frisch. Fehlt 't', weiter warten."""
    t = status_t(st)
    return bool(t) and t >= float(t_restart) - 2


def lese_status_datei(root):
    raw, obj = lese_json(os.path.join(root, "sdr_status.json"))
    try:
        mt = os.path.getmtime(os.path.join(root, "sdr_status.json"))
    except OSError:
        mt = 0.0
    return (obj if isinstance(obj, dict) else None), mt


def lese_status_db(root):
    """Live-Stand aus lagezentrum.db (sqlC: JSON ist oft nur 10-min-Notkopie). Nur lesen, nie anlegen."""
    pfad = os.path.join(root, "lagezentrum.db")
    try:
        if not os.path.exists(pfad):
            return None, 0.0
        from urllib.parse import quote
        con = sqlite3.connect("file:%s?mode=ro" % quote(os.path.abspath(pfad)), uri=True, timeout=1.0)
        try:
            con.execute("PRAGMA busy_timeout=1000")
            r = con.execute("SELECT ts, src_t, json FROM state WHERE key=?", ("sdr_status",)).fetchone()
        finally:
            con.close()
        if not r:
            return None, 0.0
        obj = json.loads(r[2])
        ts = float(r[1] or r[0] or 0)
        return (obj if isinstance(obj, dict) else None), ts
    except Exception:
        return None, 0.0


def sammeln_status(root, t_restart):
    """Neuester unverhuellter Stand. Quelle: db (sqlC), Datei (Notkopie), API (SNs dort maskiert).
    -> (kern, quelle, frisch, roh_fuer_sn)  roh_fuer_sn ist None bei der API."""
    kand = []
    db, dbt = lese_status_db(root)
    if db:
        kand.append((max(status_t(db), dbt or 0), "db", status_kern(db), db))
    fi, fmt = lese_status_datei(root)
    if fi:
        kand.append((max(status_t(fi), fmt or 0), "datei", status_kern(fi), fi))
    api = sdr_status()
    if api:
        kand.append((status_t(api), "api", status_kern(api), None))
    if not kand:
        return {}, None, False, None
    kand.sort(key=lambda x: x[0])
    _t, quelle, kern, roh = kand[-1]
    if roh is None:
        for _t2, _q, _k, r in reversed(kand):
            if r is not None:
                roh = r
                break
    return kern, quelle, status_fresh(kern, t_restart), roh


def dev_zustand(st):
    """{rolle: {'state','present','name','active'}} aus dem unverhuellten Register (st['devs']). Ohne Rolle unter ''."""
    kern = status_kern(st)
    out = {}
    unbekannt = []
    for e in kern.get("devs") or []:
        if not isinstance(e, dict):
            continue
        r = e.get("role") or ""
        row = {"state": str(e.get("state") or ""), "present": bool(e.get("present")),
               "name": str(e.get("name") or ""), "active": str(e.get("active") or "")}
        if r:
            out[r] = row
        else:
            unbekannt.append(row)
    out[""] = unbekannt
    return out


def sn_im_stand(obj, sn):
    """Steht die (nicht ausgegebene) Seriennummer irgendwo im unverhuellten Stand? API nicht verwenden (maskiert)."""
    if not sn or not isinstance(obj, dict):
        return False
    want = str(sn).strip()
    if not want:
        return False

    def walk(o, d=0):
        if d > 8:
            return False
        if isinstance(o, dict):
            for k, v in o.items():
                if str(k).lower() in ("serial", "sn", "sn1", "sn2", "sn3", "sn4") and str(v).strip() == want:
                    return True
                if walk(v, d + 1):
                    return True
        elif isinstance(o, list):
            for x in o:
                if walk(x, d + 1):
                    return True
        elif isinstance(o, (str, int)) and not isinstance(o, bool) and str(o).strip() == want:
            return False
        return False

    return walk(obj)


def journal_maske(z):
    """Bekannte SNs maskieren, danach jede Ziffernfolge ab 6 Stellen (und lange Hex-SNs) durch *** ersetzen."""
    t = maske(z)
    t = re.sub(r"\d{6,}", "***", t)
    return re.sub(r"\b[0-9A-Fa-f]{8,}\b", "***", t)


def journal_gefiltert(zeilen, n=40):
    if not zeilen:
        return []
    treffer = [z for z in zeilen if re.search(r"stick|dev|serial|hobby|acars|vdl|rtl|sdrair|register|geraet|nicht angeschlossen|fehl", z, re.I)]
    return treffer[-n:]


def register_diagnose(kern, roh_sn, neu_sn, zeilen, quelle=None, frisch=False, fehler=None):
    """Bei Fehlschlag: Register ohne Seriennummern, ob neue SN gefunden, letzte gefilterte Journalzeilen."""
    if fehler:
        for f in fehler:
            ausgabe("STOP " + f)
    ausgabe("  Diagnose Register%s%s:" % (
        (" Quelle %s" % quelle) if quelle else "",
        (", frisch" if frisch else ", NICHT frisch (Zeitstempel vor dem Neustart oder fehlend)")))
    devs = (kern or {}).get("devs") if isinstance(kern, dict) else None
    if not devs:
        ausgabe("    (kein devs-Feld - Status leer, noch nicht geschrieben, oder falsche Struktur)")
    else:
        for e in devs:
            if not isinstance(e, dict):
                continue
            extra = []
            for k in ("hint", "err", "role_txt"):
                if e.get(k):
                    extra.append(maske_streng(str(e.get(k)))[:80])
            ausgabe("    %s  Rolle %s  Zustand %s  vorhanden %s  Kanal %s%s" % (
                e.get("name") or "?", e.get("role") or "ohne Rolle", e.get("state") or "?",
                "ja" if e.get("present") else "nein", e.get("active") or "-",
                ("  (%s)" % "; ".join(extra) if extra else "")))
    if isinstance(kern, dict):
        for k in ("err", "pin_err"):
            if kern.get(k):
                ausgabe("    Status.%s: %s" % (k, maske_streng(str(kern[k])[:160])))
        air = kern.get("air") if isinstance(kern.get("air"), dict) else {}
        if air.get("err"):
            ausgabe("    Register-Hinweise: %s" % maske_streng("; ".join(str(x) for x in air["err"])[:240]))
        s3 = kern.get("s3") if isinstance(kern.get("s3"), dict) else {}
        if s3:
            ausgabe("    Planer s3 (Stick 2 / Rolle hobby): Zustand pin_err=%s aktiv=%s err=%s" % (
                "ja" if s3.get("pin_err") else "nein", s3.get("active") or "-", maske_streng(str(s3.get("err") or "-"))[:80]))
    if sn_im_stand(roh_sn, neu_sn):
        txt = "ja"
    elif roh_sn is None:
        txt = "nicht in unmaskierter Quelle pruefbar (API maskiert Seriennummern)"
    else:
        txt = "nein"
    ausgabe("  Neue Seriennummer im Register gefunden: %s" % txt)
    filt = journal_gefiltert(zeilen, 40)
    ausgabe("  Letzte %d Journalzeilen (gefiltert auf stick/dev/serial/hobby/acars, SN maskiert):" % len(filt))
    if not filt:
        ausgabe("    (keine passenden Zeilen)")
    for z in filt:
        ausgabe("    " + journal_maske(z)[:200])


def lage_stand():
    code, body = hole("/api/lage_grund", END_TIMEOUT)
    j = json_von(body)
    jetzt_t = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jetzt_t.get("text")}, sort_keys=True, default=str)


def journal_dienst(dienst, seit_epoch):
    rc, out = lauf(["journalctl", "-u", dienst, "--since", lokal_text(seit_epoch), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    if rc != 0:
        return None
    return out.splitlines()


def prozess_laeuft(name):
    rc, _o = lauf(["pgrep", "-x", name], timeout=6)
    return rc == 0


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


# ---------------------------------------------------------------- Phase 2

def _bewerte_register(nach, vor):
    """Frischer Registerstand gegen Erwartung. -> Fehlerliste (leer = ok)."""
    fehler = []
    s2 = nach.get(ROLLE_STICK2)
    if not s2 or s2["state"] != "aktiv" or not s2["present"]:
        fehler.append("Stick 2 (Rolle %s) nicht aktiv: %s" % (ROLLE_STICK2, (s2 or {}).get("state", "nicht im Register")))
    for rolle, v in vor.items():
        if rolle in ("", ROLLE_STICK2):
            continue
        n = nach.get(rolle)
        if not n or n["state"] != v["state"] or n["present"] != v["present"]:
            fehler.append("%s (Rolle %s) vorher '%s', jetzt '%s'" % (v["name"], rolle, v["state"], (n or {}).get("state", "fehlt")))
    return fehler


def pruefe_dienste_nachher(vor, seit, t_restart, mit_acarszeile=True, root=BASIS, neu_sn=None):
    """Warten bis 180 s auf frischen SDR-Status nach dem Neustart, dann Register pruefen. -> ok"""
    t0 = jetzt()
    letzter_hinweis = t0 - 15
    kern = {}
    quelle, frisch, roh = None, False, None
    nach, fehler, akt = None, None, False
    while True:
        zeilen = journal_dienst(D_SDR, seit)
        props = unit_props(D_SDR)
        if zeilen is not None and any("Traceback" in z for z in zeilen):
            ausgabe("STOP %s: Traceback im Journal seit Neustart" % D_SDR)
            register_diagnose(kern, roh, neu_sn, zeilen, quelle, frisch)
            return False
        if props.get("ActiveState") in ("failed", "inactive"):
            ausgabe("STOP %s: %s" % (D_SDR, props.get("ActiveState")))
            register_diagnose(kern, roh, neu_sn, zeilen, quelle, frisch)
            return False
        kern, quelle, frisch, roh = sammeln_status(root, t_restart)
        nach = dev_zustand(kern) if frisch and kern else None
        akt = bool(zeilen is not None and any("acarsDatalink aktiv" in z for z in zeilen)) or not mit_acarszeile
        if nach is not None and props.get("ActiveState") == "active" and akt:
            fehler = _bewerte_register(nach, vor)
            if not fehler:
                ausgabe("%s aktiv nach %.0f s, NRestarts %s; Stick 2 (Rolle %s) aktiv; Airspy/Stick 1/Stick 3 unveraendert%s" % (
                    D_SDR, jetzt() - t0, props.get("NRestarts"), ROLLE_STICK2, "; 'acarsDatalink aktiv' im Journal" if mit_acarszeile else ""))
                return True
        if jetzt() - letzter_hinweis >= 15:
            s2txt = ((nach or {}).get(ROLLE_STICK2) or {}).get("state") if nach else None
            if not frisch:
                warum = "kein Stand" if not kern else "Zeitstempel vor dem Neustart (Quelle %s)" % (quelle or "?")
            else:
                warum = "Stick 2: %s" % (s2txt or "nicht im Register")
            ausgabe("  warte auf frischen SDR-Status (seit %.0f s, %s)" % (jetzt() - t0, warum))
            letzter_hinweis = jetzt()
        if jetzt() - t0 > WARTE_SDR_S:
            if not fehler:
                fehler = ["%s: nach %d s nicht vollstaendig (Dienst %s, Status %s, acarsDatalink-Zeile %s)" % (
                    D_SDR, WARTE_SDR_S, props.get("ActiveState"),
                    "nicht frisch" if not frisch else ("ok" if nach is not None else "leer"),
                    "da" if akt else "fehlt")]
            register_diagnose(kern, roh, neu_sn, zeilen, quelle, frisch, fehler)
            return False
        schlaf(3)


def acars_beobachten(frist):
    """Nur Information: laeuft dumpvdl2/acarsdec bzw. meldet der Hobby-Planer acars/vdl2? Kein Abbruchkriterium."""
    t0 = jetzt()
    while jetzt() - t0 <= frist:
        for exe in ("dumpvdl2", "acarsdec"):
            if prozess_laeuft(exe):
                ausgabe("  ACARS/VDL2: Decoder %s laeuft (gesehen nach %.0f s)" % (exe, jetzt() - t0))
                return True
        st = sdr_status()
        s3 = st.get("s3") if isinstance(st.get("s3"), dict) else {}
        if str(s3.get("active") or "") in ("acars", "vdl2"):
            ausgabe("  ACARS/VDL2: Hobby-Planer meldet '%s' (nach %.0f s)" % (s3.get("active"), jetzt() - t0))
            return True
        schlaf(5)
    ausgabe("  Hinweis: Decoder in %d s noch nicht im Slot gesehen (laeuft nur in den RDS-Luecken) - kein Abbruchgrund; spaeter pruefen: pgrep -a dumpvdl2" % frist)
    return False


def anwenden(root, pfad, warte, stab, nur_diag, dry, kein, trotzdem, live, nur_p2=False):
    t_start = jetzt()
    # Phase 1
    if nur_p2:
        ausgabe("--phase2-only: Phase 1 kurz (Portpruefung 5 s, ohne langes Warten) - der Stick sollte schon stecken.")
        warte, stab = 5, 5
    d, ob, ep = phase1(pfad, warte, stab)
    if nur_diag:
        ausgabe("--nur-diagnose: nur Phase 1, nichts geschrieben, nichts gestartet.")
        return 0 if d["ok"] else 3
    erlaubt = d["ok"] or (trotzdem and d["urteil"] == "unsauber" and ob.get("geraet") is not None)
    if not erlaubt:
        return 3
    if not d["ok"]:
        ausgabe("--trotzdem: Phase 2 trotz Warnungen (Geraet ist am Port vorhanden).")
    # Phase 2
    ausgabe("=== Phase 2: neue Seriennummer pruefen und in %s eintragen ===" % CONFIG)
    z = zuordnung(root)
    ausgabe("  Zuordnungsstelle: %s, Eintrag '%s' (%s); %d Stelle(n) mit der alten SN in %s" % (
        "devs[] Rolle %s" % ROLLE_STICK2 if z["modus"] == "devs" else "stick2.serial", z["name"], "Name/Rolle/ppm bleiben", len(z["stellen"]), CONFIG))
    if not z["alt"].endswith("505"):
        ausgabe("  Hinweis: die alte Stick-2-SN endet NICHT auf 505 (Franks Angabe) - ist das wirklich der defekte alte Stick? (nur Hinweis, Rolle hobby ist eindeutig)")
    else:
        ausgabe("  Endung der alten SN wie erwartet (505)")
    g = ob["geraet"]
    neu = sn_pruefen(root, z, pfad, g, sysfs_alle_sdr())
    gleich = (neu.upper() == z["alt"].upper())
    if gleich:
        ausgabe("  Die Seriennummer des neuen Sticks ist schon in %s eingetragen - keine Aenderung der Zuordnung noetig." % CONFIG)
    if dry:
        ausgabe("DRY-RUN: %s; nichts geschrieben, nichts gestartet." % ("wuerde nur pruefen (SN schon eingetragen)" if gleich else "wuerde in %s %d Stelle(n) mit der alten Stick-2-SN durch die neue ersetzen (Backup, atomar) und %s neu starten" % (CONFIG, len(z["stellen"]), D_SDR)))
        return 0
    if not live:
        ausgabe("Testordner: kein systemctl, keine HTTP-Messung - nur Datei schreiben.")
    # Vorher
    vor_s, vor_dev, vor_lage, ff_vorher, vor_pid, vor_dash = {}, {}, None, None, None, None
    if live:
        if not warte_loading(BOOT_MAX_S):
            raise Stop("STOP Dashboard meldet nach %d s noch loading - nichts geaendert" % BOOT_MAX_S)
        vor_s = messen(SEITEN + APIS)
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        for p in SEITEN + APIS:
            ausgabe("  Vorher %-24s %s" % (p, vor_s[p]))
        kern0, _, _, _ = sammeln_status(root, 0)
        st0 = kern0 or status_kern(sdr_status())
        vor_dev = dev_zustand(st0)
        vor_pid = st0.get("pid")
        for r in sorted(k for k in vor_dev if k):
            ausgabe("  Vorher Geraet Rolle %-6s %-22s %s" % (r, vor_dev[r]["name"], vor_dev[r]["state"]))
        vor_lage = lage_stand()
        ff_vorher = prozess_laeuft("rtl_airband")
        vor_dash = unit_props(D_DASH)
        ausgabe("  Vorher %s %s NRestarts %s, %s %s NRestarts %s" % (D_SDR, unit_props(D_SDR).get("ActiveState"), unit_props(D_SDR).get("NRestarts"), D_DASH, vor_dash.get("ActiveState"), vor_dash.get("NRestarts")))
    # Schreiben
    pfad_cfg = os.path.join(root, CONFIG)
    roh_alt = z["raw"]
    geschrieben = []
    if not gleich:
        neu_text = text_ersetzen(roh_alt, z["alt"], neu, len(z["stellen"]))
        try:
            soll = json.loads(roh_alt)
            for p in z["stellen"]:
                o = soll
                for k in p[:-1]:
                    o = o[k]
                o[p[-1]] = neu
            if json.loads(neu_text) != soll:
                raise ValueError("Ergebnis weicht von der erwarteten Aenderung ab")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise Stop("STOP Selbstpruefung des neuen %s fehlgeschlagen (%s) - nichts geaendert" % (CONFIG, exc))
        bak = sichern(pfad_cfg)
        schreibe(pfad_cfg, neu_text)
        geschrieben.append((pfad_cfg, roh_alt))
        ausgabe("Backup %s" % bak)
        ausgabe("geschrieben %s: Stick-2-Seriennummer ersetzt (%d Stelle(n), Nummern nicht angezeigt); Rolle %s, Name, ppm, USB-ID unveraendert; sha256 %s" % (
            CONFIG, len(z["stellen"]), ROLLE_STICK2, sha256(neu_text)[:16]))
        # sdr_serials.local.json nur wenn sie dieselbe alte SN traegt
        pl = os.path.join(root, SERIALS_LOCAL)
        raw_l, loc = lese_json(pl)
        if raw_l is not None and isinstance(loc, dict):
            stl = [p for p, w in alle_werte(loc) if isinstance(w, (str, int)) and not isinstance(w, bool) and str(w).strip() == z["alt"]]
            if stl:
                nl = text_ersetzen(raw_l, z["alt"], neu, len(stl))
                sichern(pl)
                schreibe(pl, nl)
                geschrieben.append((pl, raw_l))
                ausgabe("geschrieben %s: dieselbe alte SN dort ebenfalls ersetzt" % SERIALS_LOCAL)

    def rueckbau(grund):
        ausgabe("STOP %s - Rollback" % grund)
        for pf, alt_raw in reversed(geschrieben):
            try:
                schreibe(pf, alt_raw)
                ausgabe("Rollback: %s wiederhergestellt" % os.path.basename(pf))
            except OSError as exc:
                ausgabe("Rollback FEHLER %s: %s - Backup %s.bak-%s-* liegt daneben" % (os.path.basename(pf), exc, pf, KENNUNG))
        if live and geschrieben and not kein:
            restart_dienst(D_SDR)
            ausgabe("Rollback: Neustart %s mit altem Stand (Stick 2 bleibt ohne Geraet wie vorher)" % D_SDR)
        return 1

    if kein:
        ausgabe("--kein-neustart: %s laeuft mit der alten Zuordnung weiter bis: sudo systemctl restart %s" % (D_SDR, D_SDR))
        return 0
    if not live:
        ausgabe("ok (Testordner), Laufzeit %.0f s" % (jetzt() - t_start))
        return 0
    try:
        t_restart = jetzt()
        if not gleich:
            if restart_dienst(D_SDR) != 0:
                return rueckbau("Neustart %s fehlgeschlagen" % D_SDR)
        else:
            ausgabe("Kein Neustart noetig (Zuordnung unveraendert); der Planer erkennt den Stick selbst (Pruefung alle 15 s).")
        if not pruefe_dienste_nachher(vor_dev, t_restart - 1, t_restart if not gleich else t_restart - 300, mit_acarszeile=not gleich, root=root, neu_sn=neu):
            return rueckbau("Pruefung nach Neustart fehlgeschlagen") if not gleich else 1
        if ff_vorher:
            t0 = jetzt()
            gesehen = False
            while jetzt() - t0 <= WARTE_FF_S:
                if prozess_laeuft("rtl_airband"):
                    gesehen = True
                    break
                zl = [z_ for z_ in (journal_dienst(D_SDR, t_restart - 1) or []) if "flugfunk:" in z_]
                if zl:
                    gesehen = True
                    break
                schlaf(3)
            ausgabe("Flugfunk: %s" % ("wieder da" if gesehen else "nach %d s nicht wieder sichtbar" % WARTE_FF_S))
            if not gesehen and not gleich:
                return rueckbau("Flugfunk nach Neustart nicht wieder sichtbar")
        zeilen = journal_dienst(D_SDR, t_restart - 1) or []
        if any("Traceback" in z_ for z_ in zeilen):
            return rueckbau("Journal %s: Traceback" % D_SDR) if not gleich else 1
        ausgabe("  Journal %s seit Neustart (%d Zeilen): kein Traceback" % (D_SDR, len(zeilen)))
        fehler, info = endpruefung(SEITEN + APIS, vor_s)
        for i in info:
            ausgabe(i)
        for p in HINWEIS_APIS:
            ausgabe("  Hinweis %-24s %s (kein Kriterium)" % (p, hole(p, END_TIMEOUT)[0]))
        if fehler:
            return rueckbau("; ".join(fehler)[:300]) if not gleich else 1
        nach_dash = unit_props(D_DASH)
        if nach_dash.get("NRestarts") != vor_dash.get("NRestarts") or nach_dash.get("ActiveState") != "active":
            ausgabe("  Hinweis: %s Zustand %s, NRestarts vorher %s jetzt %s" % (D_DASH, nach_dash.get("ActiveState"), vor_dash.get("NRestarts"), nach_dash.get("NRestarts")))
        l_code, l_nach = lage_stand()
        ausgabe("  Lage: %s" % ("unveraendert" if l_nach == vor_lage[1] else "GEAENDERT (nur Hinweis, Ursache kann auch eine andere Quelle sein): vorher %s, jetzt %s" % (vor_lage[1][:160], l_nach[:160])))
        ausgabe("Zwischenstand ok. Beobachte ACARS/VDL2-Decoder (nur Information, bis %d s) ..." % ACARS_BEOB_S)
        acars_beobachten(ACARS_BEOB_S)
    except Stop:
        raise
    except Exception as exc:
        return rueckbau("Ausnahme %s: %s" % (type(exc).__name__, maske(str(exc))[:160]))
    ausgabe("ok, %s: %s; sonst nichts. Laufzeit %.0f s" % (
        "neu gestartet" if not gleich else "geprueft", D_SDR if not gleich else "kein Neustart", jetzt() - t_start))
    return 0


# ---------------------------------------------------------------- Selbsttest

class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("  FEHLER: %s" % (msg,), flush=True)


def _wirft(fn, teil):
    try:
        fn()
    except Stop as exc:
        return teil in str(exc)
    except Exception:
        return False
    return False


FAKE_SN = {"stick2_alt": "70000505", "neu": "61234567", "stick1": "72000001", "stick3": "73000003", "airspy": "AB12CD34EF560001"}


def _bau_basis(d, **opt):
    os.makedirs(d, exist_ok=True)
    cfg_text = json.dumps({
        "devs_on": True, "ppm": 1, "ppm2": 2, "ppm3": -3,
        "devs": [
            {"name": "Airspy R2", "kind": "airspy", "usb": AIRSPY_ID, "serial": FAKE_SN["airspy"], "role": "11D"},
            {"name": "Stick 1", "kind": "rtl", "usb": "0bda:2838", "serial": FAKE_SN["stick1"], "role": "5C", "ppm_sfx": ""},
            {"name": "Stick 2", "kind": "rtl", "usb": "0bda:2838", "serial": opt.get("alt", FAKE_SN["stick2_alt"]), "role": "hobby", "ppm_sfx": "2"},
            {"name": "Stick 3", "kind": "rtl", "usb": "0bda:2838", "serial": FAKE_SN["stick3"], "role": "hobby2"},
        ]}, indent=2) + "\n"
    with open(os.path.join(d, CONFIG), "w") as h:
        h.write(cfg_text)
    os.chmod(os.path.join(d, CONFIG), 0o600)
    with open(os.path.join(d, SERIALS_LOCAL), "w") as h:
        json.dump({"stick1": FAKE_SN["stick1"]}, h)
    with open(os.path.join(d, FF_ROLLE), "w") as h:
        json.dump({"rolle": "flugfunk", "serial": FAKE_SN["stick3"], "gain": 40}, h)
    with open(os.path.join(d, FF_PY), "w") as h:
        h.write('SERIAL = "%s"\n' % FAKE_SN["stick3"])
    return cfg_text


def _fake_usb(root, pfad, usb="0bda:2838", serial=FAKE_SN["neu"], speed="480", devnum="12", bmax="500mA", attr="e0"):
    os.makedirs(os.path.join(root, pfad), exist_ok=True)
    vid, pid = usb.split(":")
    for k, v in (("idVendor", vid), ("idProduct", pid), ("speed", speed), ("devnum", devnum), ("busnum", "1"), ("bMaxPower", bmax),
                 ("bmAttributes", attr), ("product", "RTL2838UHIDIR"), ("manufacturer", "Realtek"), ("serial", serial)):
        if v is not None:
            with open(os.path.join(root, pfad, k), "w") as h:
                h.write(str(v) + "\n")


class _Welt:
    """Attrappe: Uhr, Schlaf, Prozesse, HTTP."""
    def __init__(self, tmp):
        self.t = 1796000000.0
        self.sysfs = tempfile.mkdtemp(prefix="sysfs-", dir=tmp)
        self.kern = []
        self.befehle = []
        self.sdr_neu = False      # nach Neustart: Stick 2 aktiv?
        self.restarts = 0
        self.status_modus = "ok"  # ok | stick2_fehlt | stick1_weg | seite500
        self.drossel = "throttled=0x0"
        self.plug_bei = None
        self.plug = None
        self.rtl_airband = True
        self.dumpvdl2 = False
        self.journal_sdr = ["acarsDatalink aktiv: Stick 2 ACARS/VDL2 in RDS-Luecken, nur lokal"]
        self.lage = "gelb"
        self.verzogert_s = None
        self.restart_t = None

    def uhr(self):
        return self.t

    def schlaf(self, s):
        self.t += s
        if self.plug_bei is not None and self.t >= self.plug_bei and self.plug:
            self.plug()
            self.plug = None

    def kern_text(self):
        out = []
        for ep, msg in self.kern:
            out.append("%s host kernel: %s" % (_iso(ep), msg))
        return "\n".join(out) + "\n"

    def run(self, cmd, timeout):
        self.befehle.append(list(cmd))
        n = os.path.basename(cmd[0])
        if n == "journalctl" and "-k" in cmd:
            return 0, self.kern_text()
        if n == "journalctl":
            return 0, "\n".join(self.journal_sdr) + "\n"
        if n == "dmesg":
            return 1, ""
        if n == "vcgencmd":
            return 0, self.drossel + "\n"
        if n == "lsusb":
            return 0, "Bus 001 Device 012: ID 0bda:2838 Realtek Semiconductor Corp. RTL2838 DVB-T\n"
        if n == "pgrep":
            name = cmd[-1]
            return (0 if (name == "rtl_airband" and self.rtl_airband) or (name == "dumpvdl2" and self.dumpvdl2) else 1), ""
        if n == "systemctl" and cmd[1] == "show":
            unit = cmd[2]
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=active\nSubState=running\nNRestarts=0\n" % (
                1000 + (self.restarts if unit == D_SDR else 0), self.restarts if unit == D_SDR else 0)
        if n in ("systemctl", "sudo"):
            if cmd[-1] == D_SDR and "restart" in cmd:
                self.restarts += 1
                self.sdr_neu = True
                self.restart_t = self.t
                self.dumpvdl2 = True
                return 0, ""
        return 1, ""

    def hole(self, pfad, timeout):
        if pfad == STATUS_API:
            return "200", b'{"loading": false}'
        if pfad == "/api/sdr/status":
            innen = self.sdr_status()
            api = json.loads(json.dumps(innen))
            for e in api.get("devs") or []:
                if isinstance(e, dict) and "serial" in e:
                    e["serial"] = e.get("name") or "Stick"
            if isinstance(api.get("s3"), dict) and "sn" in api["s3"]:
                api["s3"]["sn"] = "Stick 2"
            huelle = {"ok": True, "module": True, "status": api, "age_s": (1 if self._ready() else 999),
                      "service": "laeuft" if self._ready() else "veraltet", "now": int(self.t), "mode": {"mode": "auto"}}
            return "200", json.dumps(huelle).encode()
        if pfad == "/api/lage_grund":
            return "200", json.dumps({"lage": self.lage, "jetzt": {"text": self.lage}}).encode()
        if pfad in HINWEIS_APIS:
            return "404", b""
        if pfad == "/pi" and self.status_modus == "seite500" and self.sdr_neu:
            return "500", b""
        return "200", b"{}"

    def _ready(self):
        if not self.sdr_neu:
            return False
        if self.verzogert_s is None:
            return True
        return self.restart_t is not None and self.t >= self.restart_t + self.verzogert_s

    def sdr_status(self):
        cfg = json.load(open(os.path.join(self.basis, CONFIG)))
        g_ = sysfs_geraet(PORT_SOLL, self.sysfs)
        neu_ok = bool(g_) and any(str(e.get("serial")) == str(g_.get("serial")) and e.get("role") == "hobby" for e in cfg["devs"])
        ready = self._ready()
        hobby_ok = bool(neu_ok and ready and self.status_modus != "stick2_fehlt")
        t_stat = int(self.t) if (ready or self.verzogert_s is None) else int((self.restart_t or self.t) - 30)
        devs = [
            {"name": "Airspy R2", "role": "11D", "state": "aktiv", "present": True, "serial": FAKE_SN["airspy"]},
            {"name": "Stick 1", "role": "5C", "state": "aktiv" if not (self.status_modus == "stick1_weg" and self.sdr_neu) else "nicht angeschlossen",
             "present": not (self.status_modus == "stick1_weg" and self.sdr_neu), "serial": FAKE_SN["stick1"]},
            {"name": "Stick 2", "role": "hobby", "state": "aktiv" if hobby_ok else "nicht angeschlossen",
             "present": hobby_ok, "serial": cfg["devs"][2]["serial"], "active": "vdl2" if hobby_ok else ""},
            {"name": "Stick 3", "role": "hobby2", "state": "aktiv", "present": True, "serial": FAKE_SN["stick3"]},
        ]
        return {"t": t_stat, "pid": 4000 + self.restarts, "devs": devs,
                "s3": {"active": "vdl2" if (self.dumpvdl2 and ready) else "rds", "pin_err": None if hobby_ok else "wartet",
                       "sn": cfg["devs"][2]["serial"]}}


def _iso(ep):
    lt = time.localtime(ep)
    off = -time.timezone if lt.tm_isdst <= 0 else -time.altzone
    sign = "+" if off >= 0 else "-"
    return time.strftime("%Y-%m-%dT%H:%M:%S", lt) + "%s%02d%02d" % (sign, abs(off) // 3600, abs(off) % 3600 // 60)


def _setze_haken(w):
    global HOLE, RUN, SYSFS, UHR, SCHLAF
    HOLE, RUN, SYSFS, UHR, SCHLAF = w.hole, w.run, w.sysfs, w.uhr, w.schlaf


def _loese_haken():
    global HOLE, RUN, SYSFS, UHR, SCHLAF
    HOLE = RUN = UHR = SCHLAF = None
    SYSFS = "/sys/bus/usb/devices"


def _lauf_still(fn, *a, **k):
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            rc = fn(*a, **k)
        except Stop as exc:
            rc = ("STOP", str(exc))
    return rc, buf.getvalue()


def selftest(root=BASIS):
    print("selftest: Parser (Kernelzeilen, Port-Filter, Fehlerklassen) ...", flush=True)
    ep, msg = parse_zeile("2026-12-05T14:21:05+0100 pi kernel: usb 1-1.1.4.4: New USB device found, idVendor=0bda, idProduct=2838")
    _ck(ep is not None and msg.startswith("usb 1-1.1.4.4: New USB device found"), "parse_zeile short-iso")
    ep2, msg2 = parse_zeile("2026-12-05T14:21:05,123456+01:00 usb 1-1.1.4.4: reset high-speed USB device number 9 using xhci_hcd")
    _ck(ep2 == ep and msg2.startswith("usb 1-1.1.4.4: reset"), "parse_zeile dmesg-iso")
    regs = port_regex("1-1.1.4.4")
    for m, soll in (("usb 1-1.1.4.4: device descriptor read/64, error -71", True), ("usb 1-1.1.4: new high-speed USB device number 5", False),
                    ("usb 1-1.1.4-port4: over-current condition", True), ("hub 1-1.1.4:1.0: Cannot enable port 4.  Maybe the USB cable is bad?", True),
                    ("hub 1-1.1.4:1.0: port 3 disabled by hub (EMI?), re-enabling...", False), ("usb 1-1.1.4.4.1: x", False),
                    ("usb 1-1.1.3.4: error -71", False), ("usb 1-1.1.4.4:1.0: dvb_usb_rtl28xxu: probe", True), ("usb 1-1.3: USB disconnect, device number 3", False)):
        _ck(port_zeile(m, regs) == soll, "Portfilter %s -> %s" % (m, soll))
    _ck(FEHLER_RE.search("usb 1-1.1.4.4: device descriptor read/64, error -110") and not FEHLER_RE.search("usb 1-1.1.4.4: New USB device found, idVendor=0bda"), "Fehlerregex")
    _ck(CODE_RE.findall("unable to read config index 0 descriptor/start: -71 and error -110") == ["71", "110"], "Fehlercodes")
    _ck(not CODE_RE.findall("usb 1-1.1.4.4: new high-speed USB device number 12"), "Fehlercode nicht aus Pfad")
    _ck(drossel_text(0x50005)[1] and drossel_text(0x50005)[2] and not drossel_text(0)[1] and not drossel_text(0x10000)[1] and drossel_text(0x10000)[2], "Drosselbits")
    _ck(drossel_text(None)[0].startswith("vcgencmd nicht"), "vcgencmd fehlt")

    tmp = tempfile.mkdtemp(prefix="stick2neu-")
    schlaf_alt = (UHR, SCHLAF)
    try:
        print("selftest: Diagnose-Faelle (sauber, Wiederholversuche, gleiche Fehler, kein Ereignis, anderer Port, Unterspannung, 12 Mbit, kein RTL) ...", flush=True)
        t0 = 1796000000.0

        def kz(sek, msg):
            return (t0 + sek, msg)
        P = "usb 1-1.1.4.4: "
        sauber = [kz(3, P + "new high-speed USB device number 12 using xhci_hcd"), kz(3.2, P + "New USB device found, idVendor=0bda, idProduct=2838, bcdDevice= 1.00"),
                  kz(3.3, P + "Product: RTL2838UHIDIR"), kz(3.4, P + "SerialNumber: %s" % FAKE_SN["neu"]), kz(3.5, "usb 1-1.1.4.4:1.0: Probe")]
        fehl = [kz(2, P + "device descriptor read/64, error -71"), kz(4, P + "device descriptor read/64, error -110"), kz(6, P + "new high-speed USB device number 13 using xhci_hcd"),
                kz(8, P + "device not accepting address 13, error -71"), kz(10, "hub 1-1.1.4:1.0: unable to enumerate USB device on port 4")]

        def diag(kern, geraet, **kw):
            w = _Welt(tmp)
            w.kern = kern
            _setze_haken(w)
            ob = {"t0": t0, "schon_da": kw.get("schon_da", False), "flaps": kw.get("flaps", 0), "anders": kw.get("anders", []), "geraet": geraet, "warte": 120, "gesehen_nach": 3}
            e = episode([(ep_, m_) for ep_, m_ in kern], port_regex(PORT_SOLL), t0, ob["schon_da"])
            return diagnose(PORT_SOLL, ob, e, kw.get("uv", False), False, kw.get("kern_ok", True))
        g_ok = {"pfad": PORT_SOLL, "usb": "0bda:2838", "speed": "480", "devnum": "12", "serial": FAKE_SN["neu"]}
        _ck(diag(sauber, g_ok)["urteil"] == "sauber" and diag(sauber, g_ok)["ok"], "sauber")
        _ck("alte Stick 2 war defekt" in diag(sauber, g_ok)["text"], "Text sauber")
        _ck(diag(fehl + sauber[1:], g_ok)["urteil"] == "unsauber", "Wiederholversuche -> unsauber")
        _ck(diag(fehl, None)["urteil"] == "gleiche_fehler" and "Port/Hub/Strom" in diag(fehl, None)["text"], "gleiche Fehler ohne Geraet")
        _ck(diag([], None)["urteil"] == "kein_ereignis", "kein Ereignis")
        _ck(diag([], None, anders=["1-1.2"])["urteil"] == "anderer_port", "anderer Port")
        _ck(diag(sauber, g_ok, uv=True)["urteil"] == "unsauber", "Unterspannung jetzt")
        _ck(diag(sauber + [kz(9, "Under-voltage detected!")], g_ok)["urteil"] == "unsauber", "Kernel Under-voltage")
        _ck(diag(sauber, dict(g_ok, speed="12"))["urteil"] == "unsauber", "12 Mbit")
        _ck(diag(sauber, dict(g_ok, usb="1234:5678"))["urteil"] == "kein_rtl", "kein RTL")
        _ck(diag(sauber, g_ok, flaps=1)["urteil"] == "unsauber", "Neuverbindung")
        _ck(diag(sauber + [kz(30, P + "USB disconnect, device number 12")], g_ok)["urteil"] == "unsauber", "Disconnect danach")
        _ck(diag(sauber, g_ok, kern_ok=False)["urteil"] == "unsauber", "Journal nicht lesbar -> nicht sauber")
        _ck(diag(sauber + [kz(5, "usb 1-1.1.4: over-current x"), kz(5.1, "usb 1-1.1.4-port4: over-current condition")], g_ok)["urteil"] == "unsauber", "Over-current")
        # Episode: alter Fehlerverlauf (vor Stunden) darf den sauberen Fund nicht verschmutzen, wenn Stick schon da war
        alt_fehler = [(t0 - 900 + i, P + "device descriptor read/64, error -71") for i in range(3)]
        neu_ok = [(t0 - 300, P + "new high-speed USB device number 20 using xhci_hcd"), (t0 - 299, P + "New USB device found, idVendor=0bda, idProduct=2838")]
        e = episode(alt_fehler + neu_ok, port_regex(PORT_SOLL), t0, True)
        _ck(e["fund"] and e["vor"]["fehler"] == 0 and e["vor"]["retries"] == 0, "alte Fehler der vorigen Episode zaehlen nicht (Kette > 60 s)")
        e = episode([(t0 - 305, P + "device descriptor read/64, error -110"), (t0 - 301, P + "new high-speed USB device number 21 using xhci_hcd")] + neu_ok, port_regex(PORT_SOLL), t0, True)
        _ck(e["vor"]["fehler"] == 1 and e["vor"]["retries"] >= 1, "Wiederholversuch kurz vor dem Fund zaehlt")
        e = episode([(t0 - 900, P + "device descriptor read/64, error -71")], port_regex(PORT_SOLL), t0, False)
        _ck(e["vor"]["fehler"] == 0 and not e["fund"], "aelter als 10 min ohne Stick ignoriert")
        e = episode([(t0 - 100, P + "device descriptor read/64, error -71"), (t0 - 97, P + "device descriptor read/64, error -110")], port_regex(PORT_SOLL), t0, False)
        _ck(e["vor"]["fehler"] == 2 and not e["fund"], "Fehler kurz vor Start (nie erfolgreich) zaehlen")
        e = episode([(t0 - 500, P + "device descriptor read/64, error -71"), (t0 - 100, P + "device descriptor read/64, error -110")], port_regex(PORT_SOLL), t0, False)
        _ck(e["vor"]["fehler"] == 1, "nur die letzte Steck-Episode (Kette) zaehlt")
        _ck(FEHLER_RE.search("usb 1-1.1.4-port4: attempt power cycle") is not None and diag([kz(-100, "usb 1-1.1.4-port4: unable to enumerate USB device"), kz(-98, "usb 1-1.1.4-port4: attempt power cycle")], None)["urteil"] == "gleiche_fehler", "Fehler vor Start, Geraet fehlt -> gleiche Fehler")

        print("selftest: Beobachtung mit Uhr-Attrappe (Anstecken waehrend des Wartens, Neuverbindung, Timeout) ...", flush=True)
        w = _Welt(tmp)
        _setze_haken(w)
        w.plug_bei = w.t + 20
        w.plug = lambda: _fake_usb(w.sysfs, PORT_SOLL)
        ob, out = _lauf_still(beobachte, PORT_SOLL, 120, 15)
        _ck(ob["geraet"] is not None and 20 <= ob["gesehen_nach"] <= 24 and ob["flaps"] == 0, "Anstecken nach 20 s erkannt")
        w = _Welt(tmp)
        _setze_haken(w)
        ob, out = _lauf_still(beobachte, PORT_SOLL, 120, 15)
        _ck(ob["geraet"] is None and w.t - 1796000000.0 >= 120, "Timeout ohne Geraet")
        w = _Welt(tmp)
        _setze_haken(w)
        w.plug_bei = w.t + 1
        w.plug = lambda: _fake_usb(w.sysfs, "1-1.2")
        ob, out = _lauf_still(beobachte, PORT_SOLL, 30, 15)
        _ck(ob["geraet"] is None and ob["anders"] == ["1-1.2"], "Geraet an anderem Port gemeldet")
        w = _Welt(tmp)
        _setze_haken(w)
        _fake_usb(w.sysfs, PORT_SOLL)
        n_ = {"i": 0}
        orig_sleep = w.schlaf

        def schlaf_flap(s):
            orig_sleep(s)
            n_["i"] += 1
            if n_["i"] == 3:
                _fake_usb(w.sysfs, PORT_SOLL, devnum="13")
        w.schlaf = schlaf_flap
        _setze_haken(w)
        ob, out = _lauf_still(beobachte, PORT_SOLL, 120, 15)
        _ck(ob["flaps"] == 1 and ob["geraet"] is not None, "Neuverbindung waehrend Beobachtung gezaehlt")

        print("selftest: Seriennummer-Pruefung (Werks-SN, Nicht-Ziffern, Kollisionen, gleich wie alt) ...", flush=True)
        GEHEIM.clear()
        b = os.path.join(tmp, "basis")
        _bau_basis(b)
        z = zuordnung(b)
        _ck(z["modus"] == "devs" and z["alt"] == FAKE_SN["stick2_alt"] and z["name"] == "Stick 2" and len(z["stellen"]) == 1, "Zuordnung devs Rolle hobby")
        gneu = lambda sn: {"pfad": PORT_SOLL, "usb": "0bda:2838", "serial": sn}
        _ck(_lauf_still(sn_pruefen, b, z, PORT_SOLL, gneu(FAKE_SN["neu"]), [])[0] == FAKE_SN["neu"], "gueltige neue SN")
        for sn, teil in (("00000001", "Werks-Seriennummer"), ("00000000", "Werks-Seriennummer"), ("", "Werks-Seriennummer"), ("12AB", "nicht nur aus"), ("123456789012345678", "nicht nur aus"),
                         (FAKE_SN["stick1"], "Kollision"), (FAKE_SN["stick3"], "Kollision")):
            _ck(_wirft(lambda sn=sn: sn_pruefen(b, z, PORT_SOLL, gneu(sn), []), teil), "SN %r -> %s" % (sn, teil))
        _ck(_wirft(lambda: sn_pruefen(b, z, PORT_SOLL, gneu(FAKE_SN["neu"]), [{"pfad": "1-1.2", "serial": FAKE_SN["neu"]}]), "Doppelte Seriennummer"), "SN doppelt am Bus")
        _ck(_wirft(lambda: sn_pruefen(b, z, PORT_SOLL, gneu("55555555"), [{"pfad": "1-1.4", "serial": "55555555"}]), "Doppelte"), "SN doppelt (anderes Geraet)")
        _ck("rtl_eeprom" in str(_stop_text(lambda: sn_pruefen(b, z, PORT_SOLL, gneu("00000001"), []))) and "Freigabe" in str(_stop_text(lambda: sn_pruefen(b, z, PORT_SOLL, gneu("00000001"), []))), "Vorschlag rtl_eeprom nur nach Freigabe")
        # Airspy-Hex-Kollision (Airspy-SN ist hex, wird nie Ziffern-SN; Kollision trotzdem erkannt, wenn jemand sie in sdr_config als Stick eintraegt)
        # Zuordnungsfehler -> Stop statt Raten
        for variante, teil in (({"devs_on": False}, "Zuordnungsstelle unklar"), ({"devs_on": True, "devs": [{"name": "A", "role": "11D", "serial": "1"}]}, "0 Eintraege"),
                               ({"devs_on": True, "devs": [{"role": "hobby", "serial": "11111111"}, {"role": "hobby", "serial": "22222222"}]}, "2 Eintraege"),
                               ({"devs_on": True, "devs": [{"role": "hobby", "serial": ""}]}, "keine Seriennummer")):
            b2 = os.path.join(tmp, "b2")
            os.makedirs(b2, exist_ok=True)
            with open(os.path.join(b2, CONFIG), "w") as h:
                json.dump(variante, h)
            _ck(_wirft(lambda: zuordnung(b2), teil), "Zuordnung unklar: %s" % teil)
        b3 = os.path.join(tmp, "b3")
        os.makedirs(b3, exist_ok=True)
        with open(os.path.join(b3, CONFIG), "w") as h:
            json.dump({"serial": FAKE_SN["stick1"], "stick2": {"serial": FAKE_SN["stick2_alt"], "enabled": True}}, h)
        z3 = zuordnung(b3)
        _ck(z3["modus"] == "stick2" and z3["alt"] == FAKE_SN["stick2_alt"], "Rueckfall: legacy stick2.serial")
        with open(os.path.join(b3, CONFIG), "w") as h:
            h.write("{kaputt")
        _ck(_wirft(lambda: zuordnung(b3), "kein gueltiges JSON"), "kaputtes JSON -> Stop")

        print("selftest: Textersatz, Backup, atomar, Modus, Rest byte-gleich ...", flush=True)
        raw = open(os.path.join(b, CONFIG)).read()
        z = zuordnung(b)
        neu_t = text_ersetzen(raw, z["alt"], FAKE_SN["neu"], 1)
        _ck(neu_t.replace(FAKE_SN["neu"], FAKE_SN["stick2_alt"]) == raw and FAKE_SN["stick2_alt"] not in neu_t, "Rest byte-gleich")
        _ck(_wirft(lambda: text_ersetzen(raw, z["alt"], FAKE_SN["neu"], 2), "ungewoehnliches Format"), "Anzahl passt nicht -> Stop")
        bak = sichern(os.path.join(b, CONFIG))
        _ck(os.path.exists(bak) and open(bak).read() == raw, "Backup vorhanden")
        schreibe(os.path.join(b, CONFIG), neu_t)
        _ck(stat.S_IMODE(os.stat(os.path.join(b, CONFIG)).st_mode) == 0o600 and open(os.path.join(b, CONFIG)).read() == neu_t and not os.path.exists(os.path.join(b, CONFIG) + ".%s-tmp" % KENNUNG), "atomar, Modus 600")
        schreibe(os.path.join(b, CONFIG), raw)

        print("selftest: API-Huelle und frischer Status (Struktur wie /api/sdr/status) ...", flush=True)
        huelle = {"ok": True, "now": 1796000100, "age_s": 2, "service": "laeuft",
                  "status": {"t": 1796000090, "devs": [{"name": "Stick 2", "role": "hobby", "state": "aktiv", "present": True}]}}
        _ck(status_kern(huelle).get("t") == 1796000090 and "hobby" in dev_zustand(huelle), "Huelle wird zu status.devs entpackt")
        _ck(status_fresh(huelle, 1796000080) and not status_fresh(huelle, 1796000095), "Frisch nur bei Zeitstempel nach Neustart")
        _ck(not status_fresh({"now": 1796000100, "ok": True}, 1796000000), "API-now allein gilt nicht als frisch")
        _ck(dev_zustand({"devs": []})[""] == [] and ROLLE_STICK2 not in dev_zustand({"ok": True, "now": 1}), "ohne devs kein Hobby im Register")
        GEHEIM.clear(); _ck(journal_maske("sdrAir: Stick 2 SN 61234567 Hobby gestartet") == "sdrAir: Stick 2 SN *** Hobby gestartet", "Journal maskiert Ziffernfolgen >= 6")
        flach = {"t": 50, "devs": [{"name": "Stick 2", "role": "hobby", "state": "aktiv", "present": True, "serial": FAKE_SN["neu"]}]}
        _ck(sn_im_stand(flach, FAKE_SN["neu"]) and not sn_im_stand(flach, FAKE_SN["stick1"]), "SN-Suche im flachen Stand")

        print("selftest: Gesamtablauf mit Attrappen (Erfolg, Rollback bei Stick-2-Fehler, Stick 1 weg, Seite 500, Dry-Run, nur-diagnose, Phase 2 nur wenn sauber) ...", flush=True)

        def welt(**opt):
            w = _Welt(tmp)
            bd = os.path.join(tmp, "live-%d" % int(time.time() * 1000000))
            _bau_basis(bd)
            w.basis = bd
            _setze_haken(w)
            _fake_usb(w.sysfs, PORT_SOLL)
            w.kern = [(w.t - 20, P + "new high-speed USB device number 12 using xhci_hcd"), (w.t - 19, P + "New USB device found, idVendor=0bda, idProduct=2838"),
                      (w.t - 19, P + "SerialNumber: %s" % FAKE_SN["neu"])]
            for k, v in opt.items():
                setattr(w, k, v)
            return w, bd
        GEHEIM.clear()
        w, bd = welt()
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
        cfg = json.load(open(os.path.join(bd, CONFIG)))
        _ck(rc == 0 and cfg["devs"][2]["serial"] == FAKE_SN["neu"] and cfg["devs"][2]["role"] == "hobby" and cfg["devs"][2]["name"] == "Stick 2" and cfg["devs"][2]["ppm_sfx"] == "2", ("Erfolg", rc, out[-600:]))
        _ck(w.restarts == 1 and any(c[:3] == ["systemctl", "restart", D_SDR] for c in w.befehle), "genau ein Neustart prepper-sdr")
        _ck(not any(D_DASH in c for c in w.befehle if "restart" in c), "Dashboard nicht neu gestartet")
        _ck(cfg["devs"][0]["serial"] == FAKE_SN["airspy"] and cfg["devs"][1]["serial"] == FAKE_SN["stick1"] and cfg["devs"][3]["serial"] == FAKE_SN["stick3"], "andere Geraete unveraendert")
        for s in set(FAKE_SN.values()):
            _ck(s not in out, "SN %s nicht in der Ausgabe" % s[:3])
        _ck("neu, eindeutig" in out and "NEUER STICK SAUBER ERKANNT" in out and "ok, neu gestartet" in out and "Decoder dumpvdl2 laeuft" in out and "Lage: unveraendert" in out, ("Ausgabetexte", out[-800:]))
        _ck("Vorher Geraet Rolle hobby" in out, "Vorher-Register aus der API-Huelle gelesen")

        print("selftest: verzoegerte Registrierung 40 s (Struktur wie echt, Status erst spaet frisch) ...", flush=True)
        w, bd = welt(verzogert_s=40)
        t_vor = w.t
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
        cfg = json.load(open(os.path.join(bd, CONFIG)))
        _ck(rc == 0 and cfg["devs"][2]["serial"] == FAKE_SN["neu"] and w.restarts == 1, ("verzoegert 40 s Erfolg", rc, out[-600:]))
        _ck("warte auf frischen SDR-Status" in out, "Wartezeile bei verzoegerter Registrierung")
        _ck("Stick 2 (Rolle hobby) aktiv" in out, "erst nach Registrierung ok")
        _ck(w.t - t_vor >= 40, ("mindestens 40 s gewartet", w.t - t_vor))
        for snv in set(FAKE_SN.values()):
            _ck(snv not in out, "SN nicht in verzoegert-Ausgabe")

        print("selftest: --phase2-only (Portpruefung 5 s) ...", flush=True)
        w, bd = welt()
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 5, 5, False, False, False, False, True, True)
        _ck(rc == 0 and "phase2-only" in out and "Phase 1 kurz" in out and w.restarts == 1, ("phase2-only Erfolg", rc, out[-400:]))
        for opt, teil in ((dict(status_modus="stick2_fehlt"), "Rollback"), (dict(status_modus="stick1_weg"), "Rollback"), (dict(status_modus="seite500"), "Rollback")):
            w, bd = welt(**opt)
            rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
            cfg = json.load(open(os.path.join(bd, CONFIG)))
            _ck(rc == 1 and cfg["devs"][2]["serial"] == FAKE_SN["stick2_alt"] and teil in out and w.restarts == 2, ("Rollback %s" % list(opt.values())[0], rc, out[-500:], w.restarts))
            _ck(open(os.path.join(bd, CONFIG)).read() == _bau_basis(os.path.join(tmp, "ref")), "Rollback stellt Datei byte-gleich her")
            if opt.get("status_modus") == "stick2_fehlt":
                _ck("Diagnose Register" in out and "Rolle hobby" in out and "warte auf frischen SDR-Status" in out, "Diagnose bei Fehlschlag")
            for s in set(FAKE_SN.values()):
                _ck(s not in out, "SN %s nicht in Rollback-Ausgabe" % s[:3])
        w, bd = welt()
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, True, False, False, True)
        _ck(rc == 0 and "DRY-RUN" in out and w.restarts == 0 and json.load(open(os.path.join(bd, CONFIG)))["devs"][2]["serial"] == FAKE_SN["stick2_alt"], ("Dry-Run schreibt nichts", rc, out[-400:]))
        w, bd = welt()
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, True, False, False, False, True)
        _ck(rc == 0 and "nur Phase 1" in out and w.restarts == 0 and json.load(open(os.path.join(bd, CONFIG)))["devs"][2]["serial"] == FAKE_SN["stick2_alt"], "nur-diagnose")
        w, bd = welt(kern=[])
        w.kern = [(w.t + 3, P + "device descriptor read/64, error -71")]
        os.remove(os.path.join(w.sysfs, PORT_SOLL, "idVendor"))
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 20, 15, False, False, False, False, True)
        _ck(rc == 3 and "GLEICHE FEHLER" in out and "Phase 2" in out and w.restarts == 0 and open(os.path.join(bd, CONFIG)).read() == _bau_basis(os.path.join(tmp, "ref2")), ("gleiche Fehler -> Phase 2 nicht", rc, out[-500:]))
        w, bd = welt(drossel="throttled=0x1")
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
        _ck(rc == 3 and w.restarts == 0 and "NICHT SAUBER" in out, "Unterspannung -> keine Phase 2")
        w, bd = welt(drossel="throttled=0x1")
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, True, True)
        _ck(rc == 0 and w.restarts == 1, ("--trotzdem erlaubt Phase 2 bei Warnung", rc, out[-300:]))
        w, bd = welt()
        _fake_usb(w.sysfs, PORT_SOLL, serial="00000001")
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
        _ck(rc[0] == "STOP" and "Werks-Seriennummer" in rc[1] and w.restarts == 0 and json.load(open(os.path.join(bd, CONFIG)))["devs"][2]["serial"] == FAKE_SN["stick2_alt"], ("Werks-SN stoppt", rc))
        w, bd = welt()
        _fake_usb(w.sysfs, PORT_SOLL, serial=FAKE_SN["stick1"])
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
        _ck(rc[0] == "STOP" and "Kollision" in rc[1] and "Stick 1" in rc[1] and FAKE_SN["stick1"] not in rc[1], ("Kollision stoppt, ohne SN", rc))
        w, bd = welt()
        _fake_usb(w.sysfs, PORT_SOLL, serial=FAKE_SN["stick2_alt"])
        w.sdr_neu = True   # Dienst laeuft schon, Planer erkennt den Stick selbst
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, True)
        _ck(rc == 0 and "keine Aenderung der Zuordnung" in out and w.restarts == 0, ("SN schon eingetragen: kein Neustart", rc, out[-300:]))
        w, bd = welt()
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, True, False, True)
        _ck(rc == 0 and w.restarts == 0 and json.load(open(os.path.join(bd, CONFIG)))["devs"][2]["serial"] == FAKE_SN["neu"], "--kein-neustart schreibt, startet nicht")
        w, bd = welt()
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, False)
        _ck(rc == 0 and "Testordner" in out and w.restarts == 0 and json.load(open(os.path.join(bd, CONFIG)))["devs"][2]["serial"] == FAKE_SN["neu"], "Testordner: nur Datei")
        # sdr_serials.local.json mit alter Stick-2-SN wird mit ersetzt
        w, bd = welt()
        with open(os.path.join(bd, SERIALS_LOCAL), "w") as h:
            json.dump({"stick1": FAKE_SN["stick1"], "stick2": FAKE_SN["stick2_alt"]}, h)
        rc, out = _lauf_still(anwenden, bd, PORT_SOLL, 120, 15, False, False, False, False, False)
        loc = json.load(open(os.path.join(bd, SERIALS_LOCAL)))
        _ck(rc == 0 and loc["stick2"] == FAKE_SN["neu"] and loc["stick1"] == FAKE_SN["stick1"], "sdr_serials.local.json: nur dieselbe alte SN ersetzt")

        print("selftest: harte Regeln (nur erlaubte Befehle, keine USB-Resets, Dashboard nie neu gestartet) ...", flush=True)
        alle = [c for _w in (w,) for c in _w.befehle]
        erlaubt_ = {"journalctl", "dmesg", "vcgencmd", "lsusb", "pgrep", "systemctl", "sudo"}
        _ck(all(os.path.basename(c[0]) in erlaubt_ for c in alle), "nur erlaubte Programme")
        _ck(not any(any(x in " ".join(c) for x in ("unbind", "authorized", "usbreset", "reset", "restart prepper-dashboard")) for c in alle), "kein reset/unbind/authorized")
        for schlecht in (["usbreset", "x"], ["systemctl", "restart", D_DASH], ["sudo", "tee", "/sys/x"], ["bash", "-c", "x"], ["systemctl", "stop", D_SDR]):
            try:
                RUN_alt = RUN
                lauf(schlecht)
                _ck(False, "verbotener Befehl %s nicht abgewiesen" % schlecht[0])
            except RuntimeError:
                _ck(True, "")
        try:
            restart_dienst(D_DASH)
            _ck(False, "Dashboard-Neustart nicht abgewiesen")
        except RuntimeError:
            _ck(True, "")
        src = open(os.path.abspath(__file__), encoding="utf-8").read()
        _ck(("os." + "system(") not in src and ("shell" + "=True") not in src and ("/sys/bus/usb/" + "drivers") not in src and ("USBDEVFS_" + "RESET") not in src and ("fcntl." + "ioctl") not in src, "Quelltext ohne Shell/Treiber-unbind/Reset-ioctl")
        GEHEIM.add(FAKE_SN["neu"])
        _ck(FAKE_SN["neu"] not in maske("SN %s ok" % FAKE_SN["neu"]) and "<SN>" in maske_streng("serial 1234ABCD9 x"), "Maskierung")
    finally:
        _loese_haken()
        GEHEIM.clear()
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", f)
        return 1
    print("selftest: ok", flush=True)
    return 0


def _stop_text(fn):
    try:
        fn()
    except Stop as exc:
        return str(exc)
    return ""


def venv_umschalten():
    """--selftest und Hauptlauf: auf das venv-Python des Dashboards wechseln (wie die anderen Apply-Skripte), falls vorhanden."""
    if os.environ.get("STICK2NEU_NOVENV") or os.environ.get("STICK2NEU_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["STICK2NEU_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError as exc:
        print("Hinweis: venv-Umschaltung nicht moeglich (%s) - weiter mit %s" % (exc, sys.executable))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--nur-diagnose", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--trotzdem", action="store_true")
    ap.add_argument("--phase2-only", action="store_true")
    ap.add_argument("--warte", type=int, default=WARTE_GERAET_S)
    ap.add_argument("--port", default=PORT_SOLL)
    ap.add_argument("--basis", default=BASIS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        if not re.fullmatch(r"\d+-\d+(\.\d+)*", a.port):
            raise Stop("STOP --port %r ist kein USB-Pfad wie 1-1.1.4.4" % a.port)
        if a.port != PORT_SOLL:
            ausgabe("Hinweis: anderer Port als vereinbart (%s statt %s) - der Port-Test ist dann nicht der von Frank gewollte." % (a.port, PORT_SOLL))
        live = os.path.abspath(a.basis) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0:
            raise Stop("STOP bitte mit sudo starten (Kernel-Journal lesen, sdr_config.json schreiben, prepper-sdr neu starten): sudo python3 apply-stick2neu.py ...")
        warte = 5 if a.phase2_only else max(10, a.warte)
        stab = 5 if a.phase2_only else STAB_S
        return anwenden(a.basis, a.port, warte, stab, a.nur_diagnose, a.dry_run, a.kein_neustart, a.trotzdem, live, nur_p2=a.phase2_only)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
