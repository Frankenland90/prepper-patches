#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-adsb-tar1090-links-v2.py (Frank 13.12.2026): /adsb - blaue tar1090-Links jetzt auch in Datalink ACARS/VDL2 und Flugfunk EDDN.
adsblinks-2 ersetzt den Block adsbLiveLinks adsblinks-1 in dashboard.py: Links auch in aufklappbaren Koepfen (summary; Tipp auf den Link
oeffnet tar1090 mit stopPropagation, Tipp daneben klappt wie gewohnt), Kennzeichen mit/ohne Bindestrich (LX-SCV/LXSCV), ACARS-Flugnummer
(CV0352) ueber das Live-Kennzeichen im selben Kopf, Flugfunk EDDN Rufzeichen ohne Gross-/Kleinschreibung (lop1308 = LOP1308, nur exakter
Treffer im Live-Bestand, nur mit Ziffer). acars_kachel.py/flugfunk.py unveraendert.
Geaendert: dashboard.py (1 Block ersetzt: adsbLiveLinks adsblinks-1 -> adsblinks-2),
/home/fmg/fullcheck.sh (nur DASH_SHA16/DASH_BYTES, damit es bei 100/100 bleibt).
In Reichweite = 6-stelliger ICAO-Hex (klein, ohne ~ TIS-B) mit seen < 60 s im letzten aircraft.json-Abruf des laufenden adsb-pro-Fadens
(passiver Abgriff, kein eigener HTTP-Abruf, Abruf hoechstens 45 s alt). Link = Basis des Links 'tar1090 Livekarte' + '?icao=<hex>'.
Im Browser werden Hex, Rufzeichen und Kennzeichen in allen /adsb-Kacheln verlinkt (Militaer, Squawk/Notlage inkl. Historie,
Sonder-Squawks, Sonderfluege nach Rufzeichen/Typ, Kreisflug, Datalink/ACARS ...); alle 15 s /api/adsb/live_links - nicht mehr
empfangen -> wieder normaler Text. Lage /, adsb_erweitert.py und andere Seiten unveraendert (per Hash-Guard geprueft).
Aufruf: sudo python3 apply-adsb-tar1090-links-v2.py --selftest && sudo python3 apply-adsb-tar1090-links-v2.py
Optionen: --basis DIR, --fullcheck DATEI, --kein-neustart. Neustart nur prepper-dashboard; bei jedem Fehler Komplett-Rollback beider Dateien + Neustart."""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

KENNUNG = "adsb-tar1090-links-v2"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SF_BOOT_MAX") or 240)
V = "adsblinks-2"
V_ALT = "adsblinks-1"
DASH_ALT = ("bffb905868e19ff83e97726d7a48958853cee2f3d47fff7f5d48d2278ef377ac", 1623693)
DASH_NEU = ("9e83450a696346ddf20111ea4f1a88ee00609aa10fc2543e9598a15c663348d8", 1625822)
FC_ALT = ("ef1c1b67ce1f23b8730dc2aea9601b82ef564620c09e8efea1240cedb96aa9e6", 99411)
FC_NEU = ("ecf473d1a7fabade638d54790b1851abcab77b60e7fa237c9bfc5e76dad16dc6", 99411)
FEST = {
        'adsb_erweitert.py': ('5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6', 126728),
        'acars_wetter.py': ('36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724', 151135),
        'wetter_page.py': ('883f7a1f6851ed8b038ad657f3bd8e7413d51f2162dc2aa482fd75a752c2de93', 29714),
        'wetter_mos.py': ('9e33bd7f3ddbef57181b14ff7d98fca3ff3c97395c0c04a3b40024b46888f574', 69954),
        'flugfunk.py': ('be2bb336a1f077886b8469c27bc262bbefd178878808cde80b21f6f57fa6cc63', 236229),
        'database.py': ('8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3', 86070),
}
D = chr(36) + "{"
FC_ERSATZ = (((('DASH_SHA16="' + D + 'FC_DASH_SHA16:-%s}"') % DASH_ALT[0][:16]).encode(), (('DASH_SHA16="' + D + 'FC_DASH_SHA16:-%s}"') % DASH_NEU[0][:16]).encode()),
             (('DASH_BYTES="' + D + 'FC_DASH_BYTES:-%d}"' % DASH_ALT[1]).encode(), ('DASH_BYTES="' + D + 'FC_DASH_BYTES:-%d}"' % DASH_NEU[1]).encode()))
BLK_START = b"# ===== adsbLiveLinks:"
BLK_ENDE = b"# ===== /adsbLiveLinks =====\n"
SEITEN = ["/", "/adsb", "/umwelt", "/wetter", "/api/lage_grund", "/api/adsb/live_links"]
VORHER = ["/", "/adsb", "/umwelt", "/wetter", "/api/lage_grund"]
START_ZEILE = "adsbLiveLinks aktiv"
LIVE_BASIS = "http://192.168.178.15/tar1090/"
BLOCK_B64 = [
    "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",
    "wio8UEKHAYc9qYSe0kOPdDHxIAW2wqXGfbmaCoG11ZT5UeN1C0TGxdq0PWBPUBlZgMcsl2hK2icfz7osnZJLEoRWZRiYhWcrQRZB",
    "7ikwnwa92u5x/gM7BA3VtMfIRfAd3UapKHMAecRQGhRLvqOiDO1GE2QVay2YXQxrevK4ECjjiFuLFYhmsRau4086RUNEY3UjgqLb",
    "OmRHZd+RVPkyRV33WOm0u6Ym+qbWbK3G1XsjnUJKM07T2EqnsB/jBl61xFkmQpgT6W4WcyVEa4QJEoTEIAb0jv4UUdrcT7VxZ0Mv",
    "VK6WQzgsJihjZc6GG1A5GwktJW1KDldbnSZG0KL7yCYpePjWDptRVZVEDoZPTiILsO6WsN3RKOEzMRqtdHVBlzvK8eAlsyZKW8oQ",
    "sOx3J4vZPLcmDhNJvsjEiOd+FHlX2QJTGjHnGS/SLPcsw4HgxeiC+XYzMY85+EDjCJs+f150Os99Q2s/rtuF3r5btR+8NFCzpQnF",
    "8w/LPMqLuxhyq4lnFJjm0aHcaZ4bx9ylhtgpH7o34ImBd/d+GqdZ94eXHX4Y8Gcyw+FJ0SsgmW9NhJ8C9mjlFng0GkNAInuq11Ya",
    "BLkougfzZc/U5cT0FxnIR3eeRglI1qpamfsFBDrlwr889w+DSb3w6qhNu8AzAtzbb7i1zDRhcz64mGJtd7/B5qxgkfiIpGXfg/G5",
    "jwLrNkom6S3wFJhkS4b19DZvv7dzwzP2xhuRlXlzcnUyGsm2d3957caxT9uBuPKiD63qlORz+zOdk1THJG3n6sPvXhvPXXjra3kE",
    "Ix8/qyMb1dG+dt6ef/oVgFmf859sqzoMOnCer+h86H7fOVzRIc99xzlY0UnP5xxZPv55+PA3uy3RvPz97KN3f9Lddy5PL84+XuHD",
    "1T/O+/D39aerqw/v4eGq/9fVyUUfB529//iJxvTP+6f48OHj1RkNOj15/+fJJXb9+Sv8fv+hgnd1dkXw3vVP3nT3V3JdYLYHmgTe",
    "CX6jc5J/EvyLSumZplN8mHodZ5Z6ySKOnfEiv/MC0mQ0/xm19nZKrrH0NrFSZ2rfK836MP4i/MKdZ2mRona6Ic8/3CYfsxRii+LO",
    "9Xkc04TeqgairNw9ojgGHHooCfjCc2+S+ouZSAr3f8G73V2KGMCn2QlAMbkL0mzaPYhlLRwdeZ1edMRzF2zWdRH2or09GwXK4vkg",
    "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",
    "qP9tQbsJVf5/Av4PliofJA==",
]
BLOCK_ALT_B64 = [
    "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",
    "pdSTLVWcb+SvDBtVqOJnff8F8K9Lrw==",
]

RUN = None      # Testhaken: subprocess
HOLE = None     # Testhaken: HTTP
SCHLAF = None   # Testhaken: sleep
SCHREIB_FEHLER = None   # Testhaken: Dateiname, bei dem das Schreiben scheitert
OUT = []
STILL = False


def ausgabe(t):
    OUT.append(t)
    if not STILL:
        print(t, flush=True)


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def lesen(p):
    with open(p, "rb") as f:
        return f.read()


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def fc_pfad(basis, fc=None):
    if fc:
        return fc
    return os.path.join(os.path.dirname(os.path.abspath(basis)), "fullcheck.sh")


def schreiben_atomar(p, daten, m):
    """Temp-Datei im selben Verzeichnis, fsync, Besitzer/Rechte setzen, os.replace."""
    d = os.path.dirname(os.path.abspath(p))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(p) + ".tmp-" + KENNUNG + "-", dir=d)
    try:
        if SCHREIB_FEHLER and os.path.basename(p) == SCHREIB_FEHLER:
            raise OSError("Testfehler beim Schreiben von %s" % p)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(daten)
            f.flush()
            os.fsync(f.fileno())
        if os.geteuid() == 0:
            os.chown(tmp, m[0], m[1])
        os.chmod(tmp, m[2])
        os.replace(tmp, p)
        tmp = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    if lesen(p) != daten or (os.geteuid() == 0 and meta(p) != m) or meta(p)[2] != m[2]:
        raise RuntimeError("Nachpruefung %s fehlgeschlagen" % p)


def block_inhalt():
    return zlib.decompress(base64.b64decode("".join(BLOCK_B64)))


def block_alt():
    return zlib.decompress(base64.b64decode("".join(BLOCK_ALT_B64)))


def dash_neu(alt):
    a = block_alt()
    if alt.count(BLK_START) != 1 or alt.count(BLK_ENDE) != 1:
        raise RuntimeError("Block adsbLiveLinks nicht genau 1x in dashboard.py")
    if alt.count(a) != 1:
        raise RuntimeError("Block adsbLiveLinks %s nicht genau 1x (byte-gleich) in dashboard.py" % V_ALT)
    return alt.replace(a, block_inhalt(), 1)


def dash_alt(neu):
    b = block_inhalt()
    if neu.count(b) != 1:
        raise RuntimeError("Neuer Block nicht genau 1x in dashboard.py")
    return neu.replace(b, block_alt(), 1)


def fc_neu(alt):
    for a, b in FC_ERSATZ:
        if alt.count(a) != 1:
            raise RuntimeError("fullcheck.sh: Zeile %s nicht genau 1x" % a[:20].decode())
        alt = alt.replace(a, b, 1)
    return alt


def plan(basis, fc=None):
    """-> dict(status: 'neu'|'fertig'|'stop', grund, ...). Liest nur."""
    dp, fp = os.path.join(basis, "dashboard.py"), fc_pfad(basis, fc)
    try:
        for n, (h, b) in FEST.items():
            p = os.path.join(basis, n)
            if not os.path.isfile(p):
                return {"status": "stop", "grund": "%s fehlt" % n}
            x = lesen(p)
            if sha256(x) != h or (b is not None and len(x) != b):
                return {"status": "stop", "grund": "%s weicht ab (%s/%d, Soll %s...)" % (n, sha256(x)[:16], len(x), h[:8])}
        if not os.path.isfile(dp):
            return {"status": "stop", "grund": "dashboard.py fehlt"}
        if not os.path.isfile(fp):
            return {"status": "stop", "grund": "fullcheck.sh fehlt (%s)" % fp}
        d, f = lesen(dp), lesen(fp)
        hd, hf = (sha256(d), len(d)), (sha256(f), len(f))
        if hd == DASH_NEU and hf == FC_NEU:
            return {"status": "fertig", "grund": "schon angewendet"}
        if hd != DASH_ALT:
            return {"status": "stop", "grund": "dashboard.py weicht ab (%s/%d, Soll %s.../%d)" % (hd[0][:16], hd[1], DASH_ALT[0][:8], DASH_ALT[1])}
        if hf != FC_ALT:
            return {"status": "stop", "grund": "fullcheck.sh weicht ab (%s/%d, Soll %s.../%d)" % (hf[0][:16], hf[1], FC_ALT[0][:8], FC_ALT[1])}
        dn, fn = dash_neu(d), fc_neu(f)
        if (sha256(dn), len(dn)) != DASH_NEU or (sha256(fn), len(fn)) != FC_NEU:
            return {"status": "stop", "grund": "Neubau ergibt nicht den geprueften Stand"}
        compile(dn, dp, "exec")
        return {"status": "neu", "grund": "", "dp": dp, "fp": fp, "dn": dn, "fn": fn, "d": d, "f": f, "md": meta(dp), "mf": meta(fp)}
    except Exception as e:
        return {"status": "stop", "grund": "%s: %s" % (type(e).__name__, e)}


def _dateien(pl):
    return ((pl["dp"], pl["d"], pl["dn"], pl["md"]), (pl["fp"], pl["f"], pl["fn"], pl["mf"]))


def anwenden(pl, stempel=None):
    stempel = stempel or time.strftime("%Y%m%d-%H%M%S")
    baks = []
    for p, alt, neu, m in _dateien(pl):
        b = p + ".bak-%s-%s" % (KENNUNG, stempel)
        shutil.copy2(p, b)
        if os.geteuid() == 0:
            os.chown(b, m[0], m[1])
        baks.append(b)
    try:
        for p, alt, neu, m in _dateien(pl):
            schreiben_atomar(p, neu, m)
    except Exception:
        rueckbau(pl)
        raise
    return baks


def rueckbau(pl):
    fehler = []
    for p, alt, neu, m in _dateien(pl):
        try:
            if not os.path.exists(p) or lesen(p) != alt or meta(p) != m:
                schreiben_atomar(p, alt, m)
        except Exception as e:
            fehler.append("%s: %s" % (os.path.basename(p), e))
    return fehler


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name == "journalctl" or (name == "systemctl" and len(cmd) >= 3 and cmd[1] in ("show", "restart") and cmd[2] == D_DASH)
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def schlaf(s):
    (SCHLAF or time.sleep)(s)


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


def json_von(b):
    try:
        x = json.loads(b.decode("utf-8", "replace") if isinstance(b, bytes) else b)
        return x if isinstance(x, dict) else {}
    except Exception:
        return {}


def unit_snap():
    rc, out = lauf(["systemctl", "show", D_DASH, "-p", "MainPID", "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestamp"], timeout=10)
    d = {}
    for z in (out or "").splitlines():
        if "=" in z:
            k, v = z.split("=", 1)
            d[k] = v.strip()
    return d


def neustart():
    vor = unit_snap()
    rc, _ = lauf(["systemctl", "restart", D_DASH], timeout=120)
    nach = unit_snap()
    ausgabe("restart %s rc %d" % (D_DASH, rc))
    if rc != 0 or nach.get("ActiveState") not in ("active", "activating", "reloading"):
        return False
    if vor.get("MainPID") not in (None, "", "0") and vor.get("MainPID") == nach.get("MainPID") and vor.get("ActiveEnterTimestamp") == nach.get("ActiveEnterTimestamp"):
        return False
    return True


def warten_loading(dauer):
    t0 = time.time()
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200" and json_von(body).get("loading") is False:
            return time.time() - t0, True
        if time.time() - t0 >= dauer:
            return time.time() - t0, False
        schlaf(5)


def lage_kern(b):
    d = json_von(b)
    l = d.get("lage") if isinstance(d.get("lage"), dict) else {}
    return (l.get("text"), l.get("color"))


def _txt(b):
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)


def pruefen_nachher(seit, lage_vor):
    fehler = []
    codes = {}
    for p in SEITEN:
        c, b = hole(p, 15)
        codes[p] = (c, b)
        ausgabe("  Nachher %-26s %s" % (p, c))
        if c != "200":
            fehler.append("%s HTTP %s" % (p, c))
    c, b = codes["/adsb"]
    s = _txt(b)
    if c == "200":
        if s.count('id="t1090LinksJs"') != 1 or 'id="t1090LinksCss"' not in s or "tar1090 Livekarte" not in s:
            fehler.append("/adsb: Link-Skript fehlt oder doppelt")
        else:
            ausgabe("  /adsb: Link-Skript 1x, Link 'tar1090 Livekarte' da (%d Bytes)" % len(s))
    c, b = codes["/api/adsb/live_links"]
    d = json_von(b)
    if c == "200":
        if d.get("v") != V or not str(d.get("base") or "").startswith("http") or not isinstance(d.get("hex"), list):
            fehler.append("/api/adsb/live_links: kein gueltiges JSON (%s)" % V)
        else:
            ausgabe("  /api/adsb/live_links: %s, Basis %s?icao=<hex>, %d Fluege in Reichweite (Abruf %s s alt, ok %s)" % (
                V, d.get("base"), len(d.get("hex") or []), d.get("alter_s"), d.get("ok")))
    c, b = codes["/api/lage_grund"]
    lk = lage_kern(b)
    ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lk[0], lage_vor[0], "unveraendert" if lk == lage_vor else "anders (Lage lebt, Lage-Dateien nicht geaendert)"))
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    zeilen = (out or "").splitlines()
    tb = sum(1 for z in zeilen if "Traceback" in z)
    st = [z for z in zeilen if START_ZEILE in z]
    ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zeilen), "kein Traceback" if not tb else "%d Traceback" % tb))
    if tb:
        fehler.append("Journal: %d Traceback" % tb)
    if not st or "selftest adsbLiveLinks ok" not in st[-1]:
        fehler.append("Journal: Startzeile adsbLiveLinks fehlt oder ohne Selbsttest")
    else:
        ausgabe("  " + st[-1][:220])
        if "Abgriff adsb-pro aktiv" not in st[-1]:
            ausgabe("  Hinweis: kein Abgriff am adsb-pro-Faden - Links bleiben aus (kein Fehler fuer andere Seiten)")
    return fehler


def live(basis, fc=None, kein_neustart=False):
    t0 = time.time()
    for n, (h, b) in FEST.items():
        try:
            ausgabe("%-24s unveraendert (Soll %s... %s)" % (n, h[:8], "ok" if sha256(lesen(os.path.join(basis, n))) == h else "ABWEICHUNG"))
        except Exception:
            pass
    pl = plan(basis, fc)
    if pl["status"] == "fertig":
        ausgabe("ok: schon angewendet (dashboard.py %s, fullcheck.sh %s) - nichts zu tun" % (DASH_NEU[0][:16], FC_NEU[0][:16]))
        return 0
    if pl["status"] != "neu":
        ausgabe("STOP: %s - nichts geschrieben" % pl["grund"])
        return 2
    lage_vor = (None, None)
    if not kein_neustart:
        ausgabe("Vorher:")
        for p in VORHER:
            c, b = hole(p, 15)
            ausgabe("  Vorher  %-26s %s" % (p, c))
            if c != "200":
                ausgabe("STOP: %s vorher HTTP %s - nichts geschrieben" % (p, c))
                return 3
            if p == "/api/lage_grund":
                lage_vor = lage_kern(b)
    try:
        baks = anwenden(pl)
    except Exception as e:
        ausgabe("FEHLER beim Schreiben (%s) - Rollback: beide Dateien wie vorher" % e)
        return 4
    for p, alt, neu, m in _dateien(pl):
        ausgabe("%-24s %s/%d -> %s/%d" % (os.path.basename(p), sha256(alt)[:16], len(alt), sha256(neu)[:16], len(neu)))
    for b in baks:
        ausgabe("Backup %s" % b)
    for p, alt, neu, m in _dateien(pl):
        ausgabe("geschrieben %s sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o" % ((os.path.basename(p), sha256(neu), len(neu)) + meta(p)))
    ausgabe("fullcheck.sh: DASH_SHA16 %s / DASH_BYTES %d" % (DASH_NEU[0][:16], DASH_NEU[1]))
    if kein_neustart:
        ausgabe("--kein-neustart: neuer Stand wirkt erst nach: sudo systemctl restart %s" % D_DASH)
        return 0
    seit = time.time() - 1
    fehler = []
    if not neustart():
        fehler.append("Neustart fehlgeschlagen")
    else:
        ausgabe("Warte auf loading=false (max %d s) ..." % BOOT_MAX_S)
        dt, ok = warten_loading(BOOT_MAX_S)
        if not ok:
            fehler.append("loading=false nicht erreicht (%d s)" % dt)
        else:
            ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt)
            fehler = pruefen_nachher(seit, lage_vor)
    if fehler:
        ausgabe("FEHLER: %s -> Komplett-Rollback beider Dateien + Neustart" % "; ".join(fehler))
        rf = rueckbau(pl)
        ausgabe("Rollback: %s" % ("ok, dashboard.py/fullcheck.sh byte-gleich wie vorher" if not rf else "FEHLER " + "; ".join(rf)))
        if neustart():
            dt, ok3 = warten_loading(BOOT_MAX_S)
            ausgabe("  alter Stand laeuft wieder (loading=false: %s)" % ("ja" if ok3 else "nein"))
        else:
            ausgabe("  Neustart nach Rollback fehlgeschlagen - bitte: sudo systemctl restart %s" % D_DASH)
        return 5
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, time.time() - t0))
    return 0


class _Ck:
    def __init__(self):
        self.n, self.f = 0, []

    def __call__(self, bed, txt):
        self.n += 1
        if not bed:
            self.f.append(txt)
            sys.__stdout__.write("  FEHLER: %s\n" % txt)
            sys.__stdout__.flush()
        return bed


def _snap(basis, fc):
    out = {}
    for n in sorted(os.listdir(basis)):
        p = os.path.join(basis, n)
        if os.path.isfile(p) and (n.endswith(".py") or n.endswith(".sh")):
            out[n] = (sha256(lesen(p)), meta(p))
    if os.path.isfile(fc):
        out["../fullcheck.sh"] = (sha256(lesen(fc)), meta(fc))
    return out


def _root_db(basis, vorher):
    return sorted(n for n in os.listdir(basis) if n not in vorher and (n.endswith(".db") or n.endswith("-wal") or n.endswith("-shm")) and os.stat(os.path.join(basis, n)).st_uid == 0)


def _eigene(basis):
    return sorted(n for n in os.listdir(basis) if KENNUNG in n or n == "__pycache__")


def _wal_schreiber(db, stop):
    import sqlite3
    try:
        con = sqlite3.connect(db, timeout=5)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS _sim_dienst (t REAL)")
        while not stop.is_set():
            with con:
                con.execute("INSERT INTO _sim_dienst VALUES (?)", (time.time(),))
            time.sleep(0.02)
        con.close()
    except Exception:
        pass


class _Resp:
    def __init__(self, data, mimetype="text/html", status=200):
        self.data = data.encode("utf-8") if isinstance(data, str) else data
        self.mimetype, self.status_code, self.direct_passthrough, self.headers = mimetype, status, False, {}

    def get_data(self, as_text=False):
        return self.data.decode("utf-8") if as_text else self.data

    def set_data(self, d):
        self.data = d.encode("utf-8") if isinstance(d, str) else d


def _block_ns(page_adsb):
    """Fuehrt den Block adsbLiveLinks in einem Ersatz-Namensraum aus (ohne Server, ohne Netz, mit Ersatz-adsb_erweitert)."""
    class Rule:
        def __init__(self, r):
            self.rule = r

    class Map:
        def __init__(self, app):
            self.app = app

        def iter_rules(self):
            return [Rule(r) for r, m in self.app.regeln]

    class App:
        def __init__(self):
            self.view_functions, self.after_request_funcs, self.regeln = {}, {None: [lambda r: r]}, []
            self.url_map = Map(self)

        def add_url_rule(self, rule, endpoint=None, view_func=None, methods=None):
            self.view_functions[endpoint] = view_func
            self.regeln.append((rule, tuple(methods or ())))

    class Rq:
        path = "/adsb"
    ax = types.ModuleType("adsb_erweitert")
    ax.gerufen = []

    def verarbeiten(acs, now, regeln=None):
        ax.gerufen.append((len(acs or []), now))
        return len(acs or [])
    ax.verarbeiten = verarbeiten
    alt_ax = sys.modules.get("adsb_erweitert")
    alt_cfg = sys.modules.get("config")
    sys.modules["adsb_erweitert"] = ax
    cfg = types.ModuleType("config")
    cfg.ADSB_MAP_URL = LIVE_BASIS
    sys.modules["config"] = cfg
    ns = {"__name__": "dashboard_test", "app": App(), "request": Rq(), "PAGE_ADSB": page_adsb,
          "jsonify": lambda d: _Resp(json.dumps(d), "application/json")}
    so = sys.stdout
    sys.stdout = io.StringIO()
    try:
        exec(compile(block_inhalt().decode("utf-8"), "adsbLiveLinks-Block", "exec"), ns)
        ns["_zeile"] = sys.stdout.getvalue()
        exec(compile(block_inhalt().decode("utf-8"), "adsbLiveLinks-Block", "exec"), ns)
        ns["_zeile2"] = sys.stdout.getvalue()[len(ns["_zeile"]):]
    finally:
        sys.stdout = so
        for k, v in (("adsb_erweitert", alt_ax), ("config", alt_cfg)):
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    ns["_ax"] = ax
    return ns


def _js_kern(s):
    s = s.strip()
    if s.startswith("<script"):
        s = s.split(">", 1)[1]
    e = "</" + "script>"
    return s.rsplit(e, 1)[0] if s.endswith(e) else s


def _node_ok(js, tmp, name):
    node = shutil.which("node")
    if not node:
        return None
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(js)
    r = subprocess.run([node, "--check", p], capture_output=True, text=True)
    return r.returncode == 0


def _lage_page_adsb(basis):
    """Echte /adsb-Vorlage aus lage_pages.py (nur Text) - ohne Import-Nebenwirkung."""
    ns = {"__name__": "lage_pages_test"}
    exec(compile(lesen(os.path.join(basis, "lage_pages.py")).decode("utf-8"), "lage_pages", "exec"), ns)
    return ns["page_adsb"]('<div class="nav-unify" id="navUnify"><div class="nr"><a href="/">Lage</a><a href="/adsb">ADSB</a></div></div>')


def selftest(basis, fc=None):
    global RUN, HOLE, SCHLAF, SCHREIB_FEHLER, STILL
    t_start = time.time()
    ck = _Ck()
    fcp = fc_pfad(basis, fc)
    print("selftest uid %d, Basis %s, fullcheck %s, Block %s -> %s (dashboard.py %s -> %s)" % (os.geteuid(), basis, fcp, V_ALT, V, DASH_ALT[0][:16], DASH_NEU[0][:16]), flush=True)
    vorher = _snap(basis, fcp)
    eigene0, dateien0 = _eigene(basis), set(os.listdir(basis))
    pl0 = plan(basis, fc)
    ck(pl0["status"] in ("neu", "fertig"), "Basis: %s" % pl0.get("grund"))
    tmp = tempfile.mkdtemp(prefix="selftest-" + KENNUNG + "-")
    STILL = True
    try:
        quelle_d = lesen(os.path.join(basis, "dashboard.py"))
        if sha256(quelle_d) == DASH_NEU[0]:
            quelle_d = dash_alt(quelle_d)
        ck(sha256(quelle_d) == DASH_ALT[0], "Ausgangs-dashboard.py rekonstruierbar")
        quelle_f = lesen(fcp)
        if sha256(quelle_f) == FC_NEU[0]:
            for a, b in FC_ERSATZ:
                quelle_f = quelle_f.replace(b, a, 1)
        ck(sha256(quelle_f) == FC_ALT[0], "Ausgangs-fullcheck.sh rekonstruierbar")

        def frisch(name, owner=None):
            b = os.path.join(tmp, name, "prepper-dashboard")
            if os.path.exists(os.path.dirname(b)):
                shutil.rmtree(os.path.dirname(b))
            os.makedirs(b)
            for n in FEST:
                shutil.copy2(os.path.join(basis, n), os.path.join(b, n))
            with open(os.path.join(b, "dashboard.py"), "wb") as f:
                f.write(quelle_d)
            os.chmod(os.path.join(b, "dashboard.py"), 0o664)
            fp = os.path.join(os.path.dirname(b), "fullcheck.sh")
            with open(fp, "wb") as f:
                f.write(quelle_f)
            os.chmod(fp, 0o755)
            if owner is not None and os.geteuid() == 0:
                for p in [os.path.join(b, n) for n in os.listdir(b)] + [fp]:
                    os.chown(p, owner, owner)
            return b

        # 1) Diff / Inhalt
        dn = dash_neu(quelle_d)
        bl = block_inhalt().decode("utf-8")
        ck(quelle_d.count(block_alt()) == 1 and dn.count(block_inhalt()) == 1 and dn.count(BLK_START) == 1 and dn.count(BLK_ENDE) == 1 and dn.count(block_alt()) == 0 and ('T1L_VERSION = "%s"' % V).encode() in dn, "Diff: Block adsbLiveLinks %s genau 1x durch %s ersetzt" % (V_ALT, V))
        ck(dash_alt(dn) == quelle_d and len(dn) - len(quelle_d) == len(block_inhalt()) - len(block_alt()) and dn.index(BLK_START) == quelle_d.index(BLK_START) and dn[:dn.index(BLK_START)] == quelle_d[:quelle_d.index(BLK_START)], "Diff umkehrbar (nur der Block ersetzt, davor/danach byte-gleich)")
        ck(dn[dn.index(BLK_ENDE) + len(BLK_ENDE):] == quelle_d[quelle_d.index(BLK_ENDE) + len(BLK_ENDE):], "Diff: Rest nach dem Block byte-gleich")
        fn = fc_neu(quelle_f)
        ck((sha256(dn), len(dn)) == DASH_NEU and (sha256(fn), len(fn)) == FC_NEU, "Soll-Hashes dashboard.py/fullcheck.sh")
        ck(all(k not in bl for k in ("requests.", "urlopen", "socket.", "subprocess", "open(")), "Block: kein Netz, keine Dateien, kein subprocess")
        ck(bl.count("try:") >= 10 and "TODO" not in bl and "XXX" not in bl, "Block: try/except, keine Platzhalter")
        ck(fn.count(('DASH_BYTES="' + D + 'FC_DASH_BYTES:-%d}"' % DASH_NEU[1]).encode()) == 1 and fn.count(DASH_NEU[0][:16].encode()) == 1, "fullcheck: DASH_SHA16/DASH_BYTES neu")
        ck(sum(1 for a, b in zip(quelle_f.splitlines(), fn.splitlines()) if a != b) == 2 and len(quelle_f.splitlines()) == len(fn.splitlines()), "fullcheck: genau 2 Zeilen anders")
        fcd = os.path.join(tmp, "fc.sh")
        with open(fcd, "wb") as f:
            f.write(fn)
        r = subprocess.run(["bash", "-n", fcd], capture_output=True, text=True)
        ck(r.returncode == 0, "fullcheck.sh bash -n")
        print("  Diff: 1 Block in dashboard.py ersetzt (adsbLiveLinks %s %d Zeilen -> %s %d Zeilen), fullcheck.sh nur DASH_SHA16/DASH_BYTES (bash -n ok)" % (V_ALT, block_alt().count(b"\n"), V, bl.count("\n")), flush=True)

        # 2) Funktion: Block im Ersatz-Namensraum mit der echten /adsb-Vorlage
        pa = _lage_page_adsb(basis)
        ck('<a class="ext" href="%s">tar1090 Livekarte</a>' % LIVE_BASIS in pa, "Vorlage /adsb: Link 'tar1090 Livekarte' = %s" % LIVE_BASIS)
        ns = _block_ns(pa)
        z1, z2 = ns["_zeile"], ns["_zeile2"]
        ck("adsbLiveLinks aktiv: selftest adsbLiveLinks ok (%s)" % V in z1 and "Basis %s?icao=<hex>" % LIVE_BASIS in z1 and "Abgriff adsb-pro aktiv" in z1, "Block-Start: %s" % z1.strip()[:160])
        ck("Abgriff schon aktiv" in z2 and len(ns["app"].regeln) == 1 and sum(1 for f in ns["app"].after_request_funcs[None] if getattr(f, "__name__", "") == "_t1l_after") == 1, "zweiter Start: kein Doppel-Abgriff/-Route/-Haken")
        ck(ns["app"].regeln == [("/api/adsb/live_links", ("GET",))] and ns["app"].after_request_funcs[None][0].__name__ == "_t1l_after", "Route /api/adsb/live_links (GET), Haken an Position 0")
        u = ns["_t1l_url"]
        ck(ns["_t1l_basis_aus"](pa) == LIVE_BASIS and u("3C6444") == LIVE_BASIS + "?icao=3c6444" and u("3c6444") == LIVE_BASIS + "?icao=3c6444", "URL = Livekarte-Basis + ?icao=<hex> (Gross/Klein)")
        ck(u("ae062b", "http://bnd-prepper.tail1234.ts.net/tar1090") == "http://bnd-prepper.tail1234.ts.net/tar1090/?icao=ae062b" and "//?" not in u("3c6444") and u("3c6444").count("?") == 1, "URL-Aufbau ohne doppeltes / (auch Tailscale-Host)")
        ck(all(u(x) is None for x in ("javascript:alert(1)", "", None, "3c644", "3c64445", "~3c6444", "zz6444", '3c6444"><b>')), "ungueltiger Hex (javascript:/leer/zu kurz/~/Sonderzeichen) -> kein Link")
        ax = ns["_ax"]
        acs = [{"hex": "3C6444", "flight": "DLH4AB  ", "r": "D-AIBC", "seen": 1}, {"hex": "AE4F12", "flight": "RCH4992", "seen": 2}, {"hex": "~2a0b0c", "flight": "TISB1", "seen": 0},
               {"hex": "ae062b", "flight": "OLD7700", "seen": 120}, {"hex": "3c4a11", "flight": "CHX16", "seen": 59.9}]
        ax.verarbeiten(acs, time.time())
        ck(ns["_t1l_stand"]()["hex"] == [] and len(ax.gerufen) == 1, "Aufruf ausserhalb des adsb-pro-Fadens (z. B. Selbsttest): Original gerufen, Live-Bestand leer")
        th = threading.Thread(target=lambda: ax.verarbeiten(acs, time.time()), name="adsb-pro")
        th.start()
        th.join(5)
        s = ns["_t1l_stand"]()
        ck(len(ax.gerufen) == 2 and s["ok"] and s["hex"] == ["3c4a11", "3c6444", "ae4f12"], "Faden adsb-pro: in Reichweite nur seen<60 + gueltiger ICAO-Hex (%s)" % s["hex"])
        ck(s["cs"] == {"CHX16": "3c4a11", "DLH4AB": "3c6444", "RCH4992": "ae4f12"} and s["reg"] == {"D-AIBC": "3c6444"}, "Sonderfluege/ACARS: Rufzeichen/Kennzeichen -> Hex")
        ck(not ns["_t1l_stand"](time.time() + 60)["ok"] and ns["_t1l_stand"](time.time() + 60)["hex"] == [], "Abruf aelter als 45 s -> nichts in Reichweite (keine Links)")
        api = json_von(ns["_t1l_api"]().get_data())
        ck(api.get("v") == V and api.get("base") == LIVE_BASIS and "ae4f12" in api.get("hex"), "/api/adsb/live_links JSON")
        seite = pa.replace("{{", "{").replace("}}", "}") + "</body></html>" if "</body>" not in pa else pa
        rsp = _Resp(seite)
        ns["request"].path = "/adsb"
        ns["_t1l_after"](rsp)
        h1 = rsp.get_data(True)
        ck(h1.count('id="t1090LinksJs"') == 1 and h1.count('id="t1090LinksCss"') == 1 and h1.index('id="t1090LinksJs"') < h1.rindex("</body>") and '"3c6444"' in h1, "/adsb: CSS + Skript mit Live-Stand 1x vor </body>")
        r2 = _Resp(h1)
        ns["_t1l_after"](r2)
        ck(r2.get_data(True) == h1, "/adsb: idempotent")
        for pfad, mt, code in (("/", "text/html", 200), ("/umwelt", "text/html", 200), ("/adsb", "application/json", 200), ("/adsb", "text/html", 500)):
            ns["request"].path = pfad
            r3 = _Resp(seite, mt, code)
            ns["_t1l_after"](r3)
            ck(r3.get_data(True) == seite, "andere Seite/Typ/Status unveraendert: %s %s %d" % (pfad, mt, code))
        ns["request"].path = "/adsb"
        ck("\\u003cx" in ns["_t1l_json_sicher"]({"cs": {"<x": "1"}}) and "</" + "script" not in ns["_t1l_json_sicher"]({"a": "</" + "script>"}), "eingebettetes JSON XSS-sicher")
        js = ns["T1L_JS"]
        ck("HX=/^[0-9a-f]{6}$/" in js and "base+'?icao='+h" in js and "'tar1090 Livekarte'" in js and "rel='noopener'" in js and "target='_blank'" in js and "MutationObserver" in js
           and "/api/adsb/live_links" in js and "setInterval(hole,15000)" in js and "replaceChild(document.createTextNode(a.textContent||''),a)" in js, "JS: Basis vom Livekarte-Link, Hex-Pruefung, neuer Tab, 15-s-Refresh, Entlinken")
        sk = js[js.index("var SKIP="):js.index("}", js.index("var SKIP="))]
        ck("SUMMARY" not in sk and "BUTTON:1" in sk and "A:1" in sk and "e.stopPropagation()" in js and "a.addEventListener('click',stopP)" in js, "JS: aufklappbare Koepfe (summary) mit Links, Tipp mit stopPropagation, Knoepfe/Links weiter ausgelassen")
        ck("e.id==='flugfunkBox')cx.ci=true" in js and "if(tok!==u&&!ci)return null" in js and "dig&&!hy&&own(cs,u)" in js, "JS: Flugfunk Rufzeichen ohne Gross-/Kleinschreibung, nur mit Ziffer, nur exakter Live-Treffer")
        ck("e.id==='acarsBox')cx.ac=true" in js and "regn[n]=h" in js and "data-t1090v" in js and "function acarsFlug()" in js and "sumHex(sumOf(a.parentNode))" in js, "JS: ACARS Kennzeichen mit/ohne Bindestrich, Flugnummer nur ueber Live-Kennzeichen im selben Kopf (entlinkt mit)")
        ck("#60a5fa" in ns["T1L_CSS"] and "underline" in ns["T1L_CSS"], "Linkfarbe #60a5fa unterstrichen")
        nj = _node_ok(_js_kern(js.replace("__T1L_DATA__", "{}")), tmp, "t1l.js")
        if nj is not None:
            ck(nj, "node --check Link-Skript")
        print("  node --check: %s" % ("ok (Link-Skript)" if nj else ("FEHLER" if nj is not None else "node fehlt")), flush=True)
        print("  Funktion: Abgriff nur Faden adsb-pro, seen<60, Hex/Rufzeichen/Kennzeichen, 45-s-Frische, URL lokal + Tailscale, ungueltige Hex, /adsb-Einbau idempotent, andere Seiten unveraendert, XSS-sicher; ACARS-Koepfe/Flugfunk (summary, stopPropagation, Kennzeichen +/- Bindestrich, Rufzeichen gross/klein)", flush=True)

        # 3) Anwenden / Idempotenz / Hash-Guards / Rechte
        fremd = 1234 if os.geteuid() == 0 else None
        b2 = frisch("anw", fremd)
        fp2 = fc_pfad(b2)
        stop = threading.Event()
        th = threading.Thread(target=_wal_schreiber, args=(os.path.join(b2, "lagezentrum.db"), stop), daemon=True)
        th.start()
        time.sleep(0.2)
        md0, mf0 = meta(os.path.join(b2, "dashboard.py")), meta(fp2)
        rc = live(b2, None, kein_neustart=True)
        stop.set()
        th.join(3)
        ck(rc == 0 and sha256(lesen(os.path.join(b2, "dashboard.py"))) == DASH_NEU[0] and sha256(lesen(fp2)) == FC_NEU[0], "Anwenden: 2 Dateien neu (mit WAL-Schreiber)")
        ck(meta(os.path.join(b2, "dashboard.py")) == md0 and meta(fp2) == mf0, "Besitzer/Rechte beider Dateien gleich")
        ck(md0[2] == 0o664 and mf0[2] == 0o755 and (fremd is None or (md0[0] == fremd and mf0[0] == fremd)), "0664/0755, fremder Besitzer unter root erhalten")
        ck(len([n for n in os.listdir(b2) if ".bak-" + KENNUNG in n]) == 1 and len([n for n in os.listdir(os.path.dirname(b2)) if ".bak-" + KENNUNG in n]) == 1, "je 1 Backup")
        ck(not [n for n in os.listdir(b2) + os.listdir(os.path.dirname(b2)) if ".tmp-" + KENNUNG in n], "keine Temp-Reste")
        ck(plan(b2)["status"] == "fertig" and live(b2, None, kein_neustart=True) == 0 and len([n for n in os.listdir(b2) if ".bak-" + KENNUNG in n]) == 1, "Idempotenz: zweiter Lauf aendert nichts")

        def anh(p):
            with open(p, "ab") as f:
                f.write(b"# x\n")
        guards = [("dashboard.py", lambda b: anh(os.path.join(b, "dashboard.py")), "dashboard.py weicht ab"),
                  ("dashboard.py fehlt", lambda b: os.unlink(os.path.join(b, "dashboard.py")), "dashboard.py fehlt"),
                  ("fullcheck.sh", lambda b: anh(fc_pfad(b)), "fullcheck.sh weicht ab"),
                  ("fullcheck fehlt", lambda b: os.unlink(fc_pfad(b)), "fullcheck.sh fehlt")]
        for n in FEST:
            guards.append((n, (lambda nn: lambda b: anh(os.path.join(b, nn)))(n), "%s weicht ab" % n))
        for name, fn_mod, erwart in guards:
            b3 = frisch("guard")
            fn_mod(b3)
            s0 = _snap(b3, fc_pfad(b3))
            rc = live(b3, None, kein_neustart=True)
            ck(rc == 2 and _snap(b3, fc_pfad(b3)) == s0 and any(erwart in z for z in OUT[-2:]), "Hash-Guard %s: STOP, nichts geschrieben" % name)
        print("  Anwenden/Idempotenz/Hash-Guards (%d)/Rechte geprueft (fremder Besitzer unter root: %s, paralleler WAL-Schreiber)" % (len(guards), "ja" if fremd else "nein, uid %d" % os.geteuid()), flush=True)

        # 4) simulierter Live-Lauf + Fehlerfaelle
        def sim(fall):
            global RUN, HOLE, SCHLAF, SCHREIB_FEHLER, BOOT_MAX_S
            b4 = frisch("live", fremd)
            s0 = _snap(b4, fc_pfad(b4))
            zs = {"pid": 100, "restart": 0}

            def ist_neu():
                return sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0]

            def run(cmd, timeout):
                if cmd[0] == "systemctl" and cmd[1] == "show":
                    return 0, "MainPID=%d\nActiveState=active\nNRestarts=0\nActiveEnterTimestamp=t%d\n" % (zs["pid"], zs["pid"])
                if cmd[0] == "systemctl" and cmd[1] == "restart":
                    zs["restart"] += 1
                    if fall == "restart" and zs["restart"] == 1:
                        return 1, ""
                    zs["pid"] += 1
                    return 0, ""
                if cmd[0] == "journalctl":
                    z = ["start", "adsbPro aktiv: ok"]
                    if ist_neu() and fall != "startzeile":
                        z.append("adsbLiveLinks aktiv: selftest adsbLiveLinks ok (%s); Basis %s?icao=<hex>; Abgriff adsb-pro aktiv; /api/adsb/live_links" % (V, LIVE_BASIS))
                    if fall == "traceback":
                        z.append("Traceback (most recent call last):")
                    return 0, "\n".join(z)
                return 1, ""

            def http(p, timeout):
                neu = ist_neu() and zs["restart"] >= 1
                if p == STATUS_API:
                    return ("200", b'{"loading": true}') if fall == "loading" else ("200", b'{"loading": false}')
                if fall == "vorher500" and p == "/adsb":
                    return "500", b""
                if p == "/api/lage_grund":
                    return "200", b'{"lage": {"text": "NORMAL", "color": "#22c55e"}}'
                if p == "/adsb":
                    if fall == "adsb500" and neu:
                        return "500", b""
                    sk = '<style id="t1090LinksCss"></style><script id="t1090LinksJs"></script>' if neu and fall != "ohneskript" else ""
                    return "200", ('<html><body><a class="ext" href="%s">tar1090 Livekarte</a>%s</body></html>' % (LIVE_BASIS, sk)).encode()
                if p == "/api/adsb/live_links":
                    if not neu:
                        return "404", b""
                    if fall == "apijson":
                        return "200", b"<html>"
                    return "200", json.dumps({"ok": True, "v": V, "base": LIVE_BASIS, "hex": ["3c6444"], "cs": {}, "reg": {}, "alter_s": 3.0}).encode()
                return "200", b"<html></html>"
            alt_boot = BOOT_MAX_S
            RUN, HOLE, SCHLAF, BOOT_MAX_S = run, http, (lambda s: None), 0
            SCHREIB_FEHLER = "fullcheck.sh" if fall == "schreibfehler" else None
            try:
                rc = live(b4)
            finally:
                RUN = HOLE = SCHLAF = SCHREIB_FEHLER = None
                BOOT_MAX_S = alt_boot
            return rc, b4, s0, zs

        rc, b4, s0, z = sim("ok")
        ck(rc == 0 and sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0] and sha256(lesen(fc_pfad(b4))) == FC_NEU[0] and z["restart"] == 1, "simulierter Live-Lauf ok (1 Neustart)")
        faelle = (("vorher500", 3, 0), ("adsb500", 5, 2), ("ohneskript", 5, 2), ("apijson", 5, 2), ("startzeile", 5, 2), ("traceback", 5, 2),
                  ("restart", 5, 2), ("loading", 5, 2), ("schreibfehler", 4, 0))
        for fall, rc_soll, restarts in faelle:
            rc, b4, s0, z = sim(fall)
            ck(rc == rc_soll and _snap(b4, fc_pfad(b4)) == s0 and z["restart"] == restarts and not [n for n in os.listdir(b4) if ".tmp-" + KENNUNG in n],
               "Fehlerfall %s: rc %s, Komplett-Rollback, Neustarts %d" % (fall, rc, z["restart"]))
        print("  simulierter Live-Lauf ok + %d Fehlerfaelle (vorher 500, /adsb 500, Skript fehlt, API kein JSON, Startzeile fehlt, Traceback, Neustart, loading, Schreibfehler) mit Komplett-Rollback" % len(faelle), flush=True)
    except Exception as e:
        import traceback
        ck(False, "Selbsttest-Ausnahme %s: %s %s" % (type(e).__name__, e, traceback.format_exc()[-600:]))
    finally:
        STILL = False
        shutil.rmtree(tmp, ignore_errors=True)
    n_f = len(ck.f)
    ck(_snap(basis, fcp) == vorher, "Basis: Code-Dateien byte-gleich, Besitzer/Rechte gleich")
    ck(_eigene(basis) == eigene0, "Basis: keine eigenen Backups/Temp-Dateien/__pycache__")
    ck(not _root_db(basis, dateien0), "Basis: keine neuen root-eigenen Datenbank-Dateien")
    print("  Basis unveraendert (Code-Dateien byte-gleich, Besitzer/Rechte gleich, keine eigenen Backups/Temp-Dateien, kein __pycache__, keine neuen root-eigenen Datenbank-Dateien): %s" % ("ja" if len(ck.f) == n_f else "NEIN"), flush=True)
    print("selftest: %d Pruefungen, %d Fehler (%.1f s)" % (ck.n, len(ck.f), time.time() - t_start), flush=True)
    return 0 if not ck.f else 1


def main(argv):
    basis, fc, kn, st = BASIS, None, False, False
    i = 0
    try:
        while i < len(argv):
            a = argv[i]
            if a == "--basis":
                basis, i = argv[i + 1], i + 1
            elif a == "--fullcheck":
                fc, i = argv[i + 1], i + 1
            elif a == "--kein-neustart":
                kn = True
            elif a == "--selftest":
                st = True
            else:
                print("unbekannte Option %s" % a)
                return 64
            i += 1
    except IndexError:
        print("Option ohne Wert")
        return 64
    basis = os.path.abspath(basis)
    if st:
        return selftest(basis, fc)
    if os.geteuid() != 0 and not kn:
        print("bitte mit sudo starten (Neustart prepper-dashboard)")
        return 1
    return live(basis, fc, kn)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
