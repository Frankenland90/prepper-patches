#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-adsb-verlauf: /adsb - Kachel "Verlauf 14 Tage - Erkennung" (Graph Militaer + normale Fluege, Median) wieder immer sichtbar.

zusatzinfo.py   NUR diese Datei: die Regel adsb.verlauf wird entfernt. Sie blendete zugeklappt alle direkten Kind-divs der Kachel aus,
                auch die Ueberschrift samt Pfeil -> leere schmale Kachel, nicht antippbar. Ohne Regel wird die Kachel nicht markiert
                und bleibt immer offen. Alle anderen Kacheln/Regeln unveraendert (Regeln 51 -> 50).

Guard: zusatzinfo.py START d7492855716b6bc1.../48916 (oder schon ENDE). START wird auch in zusatzinfo.py.bak-* gesucht (Selbsttest).
Backup zusatzinfo.py.bak-adsb-verlauf-<zeit>, atomar, Auto-Rollback bei Fehler. Neustart NUR prepper-dashboard (prepper-sdr bleibt),
dann /api/sysboot/status loading=false (max 240 s), Seiten/APIs 200, /api/lage_grund unveraendert, kein Traceback im Dashboard-Journal.
Optionen: --selftest  --dry-run  --kein-neustart  --basis DIR
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import contextlib
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

KENNUNG = "adsb-verlauf"
BASIS = "/home/fmg/prepper-dashboard"
ZI = "zusatzinfo.py"
D_DASH = "prepper-dashboard"
URL = os.environ.get("ADSBVERLAUF_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("ADSBVERLAUF_BOOT_MAX") or 240)
START = ("d7492855716b6bc11fbb19a9307a14debce862252025be612e972a48daa4d1f2", 48916)
ENDE = ("9a61d80e62f479fd4728d26b80f43e82ce782972bad474f69935d0f871189d08", 48774)
ZEILE = '        _r("adsb.verlauf", [_C + "div", _C + ".small"], keep=[], qt=[[_C + "div", "nicht erreichbar|keine Daten"]], titel="Verlauf 14 Tage"),\n'
SEITEN = ["/", "/adsb", "/funk", "/pi", "/umwelt"]
APIS = ["/api/zusatzinfo/status", "/api/lage_grund"]

HOLE = None
RUN = None
SCHLAF = None
UHR = None


class Stop(Exception):
    pass


def jetzt():
    return UHR() if UHR is not None else time.time()


def schlaf(s):
    if SCHLAF is not None:
        SCHLAF(s)
    else:
        time.sleep(s)


def ausgabe(*t):
    print(" ".join(str(x) for x in t), flush=True)


def stand(raw):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def stempel():
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        return datetime.fromtimestamp(jetzt(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S", time.localtime(jetzt()))


def lokal_text(e):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e))


def pfad(root):
    return os.path.join(root, ZI)


def lesen(p):
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as h:
        return h.read()


def start_kopien(root):
    """START-Stand: Datei selbst, dann zusatzinfo.py.bak-* (jede Kennung, neueste zuerst)."""
    p0 = pfad(root)
    kand = [p0]
    try:
        pref = ZI + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    out = []
    for c in kand:
        try:
            raw = lesen(c)
            if raw is not None and stand(raw) == START:
                out.append(c)
        except Exception:
            pass
    return out


def patch_text(text):
    n = text.count(ZEILE)
    if n != 1:
        raise Stop("STOP Anker adsb.verlauf %d mal gefunden (erwartet 1). Nichts geschrieben." % n)
    neu = text.replace(ZEILE, "", 1)
    if "adsb.verlauf" in neu:
        raise Stop("STOP adsb.verlauf noch vorhanden. Nichts geschrieben.")
    return neu


def guard(root):
    raw = lesen(pfad(root))
    if raw is None:
        raise Stop("STOP Hash-Guard: %s fehlt" % ZI)
    got = stand(raw)
    if got not in (START, ENDE):
        raise Stop("STOP Hash-Guard: %s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (
            ZI, got[0][:16], got[1], START[0][:16], START[1], ENDE[0][:16], ENDE[1]))
    return raw, got


def berechne(root):
    raw, got = guard(root)
    if got == ENDE:
        return raw.decode("utf-8"), raw, got, True
    neu = patch_text(raw.decode("utf-8"))
    if stand(neu) != ENDE:
        h, n = stand(neu)
        raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (ZI, h[:16], n, ENDE[0][:16], ENDE[1]))
    compile(neu, ZI, "exec")
    return neu, raw, got, False


def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
    shutil.copy2(p, ziel)
    ordner = os.path.dirname(p) or "."
    name = os.path.basename(p) + ".bak-" + KENNUNG + "-"
    for x in sorted(f for f in os.listdir(ordner) if f.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, x))
        except OSError:
            pass
    return ziel


def schreibe(p, daten):
    st = os.stat(p) if os.path.exists(p) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = p + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as h:
        h.write(raw)
        h.flush()
        os.fsync(h.fileno())
    if st is not None:
        shutil.copymode(p, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(tmp, p)
    if st is not None:
        try:
            os.chmod(p, stat.S_IMODE(st.st_mode))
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


def _show(props):
    d = {}
    rc, out = lauf(["systemctl", "show", D_DASH] + [a for p in props for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def unit_snap():
    return _show(["MainPID", "ActiveEnterTimestamp", "ActiveState", "SubState", "NRestarts"])


def restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("ActiveState") in ("failed", "inactive", "deactivating"):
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


def lage_stand():
    code, body = hole("/api/lage_grund", 30)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dash(seit):
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", lokal_text(seit), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    return None if rc != 0 else out.splitlines()


def warten_loading(dauer):
    t0 = jetzt()
    loading = None
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if jetzt() - t0 >= dauer:
            break
        schlaf(5)
    return jetzt() - t0, loading is False


def endpruefung(vorher):
    fehler, info = [], []
    adsb_html = ""
    for p in SEITEN + APIS:
        codes, ok, saw5, body = [], False, False, b""
        for _i in range(3):
            code, body = hole(p, 30)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if p == "/adsb" and ok:
            adsb_html = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif vorher.get(p) == "200" and not ok:
            fehler.append("%s nach Neustart dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
        elif not ok and vorher.get(p) is None:
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    if adsb_html:
        if 'data-zi="adsb.verlauf"' in adsb_html:
            fehler.append("/adsb: Kachel Verlauf 14 Tage noch von Zusatzinfo markiert")
        if "Verlauf 14 Tage" not in adsb_html or 'id="adsbChart"' not in adsb_html:
            fehler.append("/adsb: Kachel Verlauf 14 Tage oder Graph fehlt im HTML")
        if 'data-zi="adsb.feeder"' not in adsb_html:
            fehler.append("/adsb: Zusatzinfo-Markierung anderer Kacheln fehlt")
        info.append("  /adsb: Verlauf 14 Tage %s, Graph %s, Zusatzinfo uebrige Kacheln %s" % (
            "vorhanden" if "Verlauf 14 Tage" in adsb_html else "FEHLT",
            "vorhanden" if 'id="adsbChart"' in adsb_html else "FEHLT",
            "aktiv" if 'data-zi="adsb.feeder"' in adsb_html else "FEHLT"))
    return fehler, info


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    neu, raw, got, schon = berechne(root)
    h1, n1 = stand(neu)
    ausgabe("%s %s/%d -> %s/%d" % (ZI, got[0][:16], got[1], h1[:16], n1))
    ausgabe("%s: %s" % (ZI, "schon neuer Stand (adsb.verlauf bereits entfernt)" if schon else
                        "Regel adsb.verlauf entfernt - Kachel 'Verlauf 14 Tage' auf /adsb immer sichtbar"))
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (
            "nichts (schon angewandt)" if schon else ZI, D_DASH))
        return 0
    alt = raw
    if schon:
        bak = [p for p in start_kopien(root) if ".bak-" in os.path.basename(p)]
        alt = lesen(bak[0]) if bak else None
        ausgabe("Rollback-Quelle: %s" % (os.path.basename(bak[0]) if bak else "keine (kein Backup mit START-Stand)"))
    else:
        try:
            b = sichern(pfad(root))
            ausgabe("Backup %s" % b)
            schreibe(pfad(root), neu)
            if stand(lesen(pfad(root))) != ENDE:
                raise OSError("Stand nach Schreiben falsch")
            ausgabe("geschrieben %s sha256 %s bytes %d" % (ZI, h1, n1))
        except Exception as exc:
            try:
                schreibe(pfad(root), raw)
            except Exception:
                pass
            raise Stop("STOP Schreiben fehlgeschlagen (%s) - zurueckgesetzt" % type(exc).__name__)
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart %s" % D_DASH)
        return 0
    vorher = {}
    lage0 = ("000", "{}")
    if live:
        ausgabe("Vorher:")
        for p in SEITEN + APIS:
            vorher[p] = hole(p, 15)[0]
            ausgabe("  Vorher %-24s %s" % (p, vorher[p]))
        s = unit_snap()
        ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, s.get("ActiveState"), s.get("NRestarts")))
        lage0 = lage_stand()

    def zurueck(grund):
        if alt is not None and stand(alt) == START:
            try:
                schreibe(pfad(root), alt)
                ausgabe("Rollback %s sha16 %s" % (ZI, START[0][:16]))
            except Exception as exc:
                ausgabe("Rollback %s fehlgeschlagen: %s" % (ZI, type(exc).__name__))
            restart_dash()
        else:
            ausgabe("Rollback nicht moeglich: kein START-Stand als Sicherung")
        raise Stop("STOP %s - Rollback" % grund)

    seit = jetzt()
    if restart_dash() != 0:
        zurueck("Neustart %s fehlgeschlagen" % D_DASH)
    if live:
        ausgabe("Warte auf loading=false (max %d s) ..." % boot_max)
        dt, ok_load = warten_loading(boot_max)
        ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, info = endpruefung(vorher)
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
            if tb:
                fehler.append("Traceback im Journal %s" % D_DASH)
        s = unit_snap()
        if s.get("ActiveState") and s.get("ActiveState") != "active":
            fehler.append("%s nicht active (%s)" % (D_DASH, s.get("ActiveState")))
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, int(jetzt() - t0)))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(c, m):
    _R.n += 1
    if not c:
        _R.fehler.append(m)


def _fake_live(tmp, mode="200", dry=False, kein=False):
    global RUN, HOLE, SCHLAF
    calls = []
    st = {"n": 0, "pid": 20, "out": ""}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        a = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        if a[0] == "systemctl" and a[1] == "show":
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=active\nSubState=running\nNRestarts=0\n" % (st["pid"], st["pid"])
        if a[0] == "systemctl" and a[1] == "restart":
            st["n"] += 1
            st["pid"] += 1
            return 0, ""
        if a[0] == "journalctl":
            return 0, ("Traceback (most recent call last):\n" if mode == "tb" and st["n"] == 1 else "") + "zusatzinfo aktiv\n"
        return 127, ""

    def fake_hole(p, timeout=8):
        neu = st["n"] >= 1 and stand(lesen(pfad(tmp)) or b"") == ENDE
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/api/lage_grund":
            return "200", json.dumps({"lage": "gelb" if (mode == "lage" and neu) else "ruhig", "jetzt": {"text": "ok"}}).encode()
        if mode == "500" and neu and p == "/adsb":
            return "500", b"err"
        if p == "/adsb":
            mark = "" if neu else ' data-zi="adsb.verlauf"'
            return "200", ('<div data-zi="adsb.feeder" class="card"></div><div%s class="card"><div class="title">Verlauf 14 Tage</div>'
                           '<canvas id="adsbChart"></canvas></div>' % mark).encode("utf-8")
        return "200", b"{}"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN, HOLE, SCHLAF = fake_run, fake_hole, (lambda s: None)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, dry, kein, True, boot_max=1)
            return rc, calls, st, None, buf.getvalue()
        except Stop as exc:
            return 2, calls, st, exc, buf.getvalue()
    finally:
        RUN, HOLE, SCHLAF = prev


def _restarts(calls):
    return [c[-1] for c in calls if "restart" in c]


def _ist(tmp, s):
    raw = lesen(pfad(tmp))
    return raw is not None and stand(raw) == s


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    tmp = tempfile.mkdtemp(prefix="apply-adsbverlauf-")
    ziel = os.path.join(tmp, "basis")
    try:
        q = start_kopien(root)
        _ck(bool(q), "keine START-Kopie von %s (Datei oder *.bak-*) in %s gefunden" % (ZI, root))
        if not q:
            raise Stop("kein START")
        ausgabe("  START: %s aus %s (uid %s)" % (ZI, os.path.basename(q[0]), os.geteuid() if hasattr(os, "geteuid") else "?"))

        def frisch(bak=False):
            shutil.rmtree(ziel, ignore_errors=True)
            os.makedirs(ziel)
            if bak:
                shutil.copy2(q[0], os.path.join(ziel, ZI + ".bak-test-1"))
                with open(pfad(ziel), "w") as h:
                    h.write("# fremd\n")
            else:
                shutil.copy2(q[0], pfad(ziel))

        frisch()
        neu, raw, got, schon = berechne(ziel)
        _ck(not schon and got == START and stand(neu) == ENDE, "Patch START -> ENDE")
        compile(neu, ZI, "exec")
        _ck(neu.count("\n") == raw.decode("utf-8").count("\n") - 1 and "adsb.verlauf" not in neu, "genau eine Zeile entfernt")
        # Modul-Selbsttest der neuen Datei
        d = os.path.join(tmp, "mod")
        os.makedirs(d)
        with open(os.path.join(d, ZI), "w", encoding="utf-8") as h:
            h.write(neu)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, ZI], cwd=d, capture_output=True, text=True, timeout=300, env=env)
        out = (r.stdout or "") + (r.stderr or "")
        _ck(r.returncode == 0 and "zusatzinfo selbsttest ok" in out and "Regeln 50" in out, "zusatzinfo.selbsttest neu: %s" % out[-300:])
        ausgabe("  zusatzinfo.selbsttest (neu): %s" % (out.strip().splitlines() or ["-"])[-1][:120])
        try:
            patch_text(raw.decode("utf-8").replace(ZEILE, ZEILE + ZEILE, 1))
            _ck(False, "doppelter Anker muss stoppen")
        except Stop as e:
            _ck("Anker" in str(e), "Anker-Text")
        # Guard
        frisch()
        with open(pfad(ziel), "ab") as h:
            h.write(b"#x\n")
        try:
            guard(ziel)
            _ck(False, "Guard sollte fremden Stand ablehnen")
        except Stop as e:
            _ck("Hash-Guard" in str(e), "Guard-Text")
        frisch(bak=True)
        _ck(start_kopien(ziel) and ".bak-" in os.path.basename(start_kopien(ziel)[0]), "START aus *.bak-* gefunden")
        # Ablauf
        frisch()
        rc, calls, s, err, o = _fake_live(ziel, dry=True)
        _ck(rc == 0 and _ist(ziel, START) and not _restarts(calls), "dry-run aendert nichts")
        rc, calls, s, err, o = _fake_live(ziel, kein=True)
        _ck(rc == 0 and _ist(ziel, ENDE) and not _restarts(calls), "kein-neustart: geschrieben ohne Neustart")
        _ck(any(x.startswith(ZI + ".bak-adsb-verlauf-") for x in os.listdir(ziel)), "Backup .bak-adsb-verlauf-*")
        rc, calls, s, err, o = _fake_live(ziel)
        _ck(rc == 0 and err is None and _ist(ziel, ENDE), "Wiederholung (schon angewandt): %s" % err)
        _ck(_restarts(calls) == [D_DASH], "nur prepper-dashboard neu gestartet: %s" % _restarts(calls))
        frisch()
        rc, calls, s, err, o = _fake_live(ziel)
        _ck(rc == 0 and _ist(ziel, ENDE) and _restarts(calls) == [D_DASH], "Live erster Lauf: %s %s" % (err, o[-300:]))
        _ck("Verlauf 14 Tage vorhanden" in o and "Lage /api/lage_grund 200" in o and "kein Traceback" in o, "Live-Ausgabe: %s" % o[-400:])
        for mode, merk in (("500", "5xx"), ("tb", "Traceback"), ("lage", "Lage veraendert")):
            frisch()
            rc, calls, s, err, o = _fake_live(ziel, mode)
            _ck(rc == 2 and "Rollback" in str(err) and merk in str(err), "%s -> Rollback: %s" % (mode, err))
            _ck(_ist(ziel, START), "%s: START wiederhergestellt" % mode)
            _ck(_restarts(calls) == [D_DASH, D_DASH] and D_DASH not in [x for x in _restarts(calls) if x != D_DASH], "%s: Rollback-Neustart nur Dashboard" % mode)
        frisch()
        rc, calls, s, err, o = _fake_live(ziel)
        _ck(rc == 0 and _ist(ziel, ENDE), "nach Rollback erneut anwendbar")
        _ck(not any("prepper-sdr" in " ".join(c) for c in calls), "prepper-sdr nie beruehrt")
        for bad in (["systemctl", "restart", "prepper-sdr"], ["sudo", "systemctl", "restart", "mesh-bridge"], ["reboot"]):
            try:
                lauf(bad)
                _ck(False, "Befehl %s darf nicht erlaubt sein" % " ".join(bad))
            except RuntimeError:
                _ck(True, "gesperrt")
        f = os.path.join(tmp, "t.txt")
        with open(f, "w") as h:
            h.write("a")
        schreibe(f, "b")
        _ck(open(f).read() == "b" and not os.path.exists(f + ".%s-tmp" % KENNUNG), "atomar schreiben")
    except Stop as exc:
        if str(exc) != "kein START":
            _R.fehler.append(str(exc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    for f in _R.fehler[:20]:
        print("  FEHLER:", f)
    if _R.fehler:
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("ADSBVERLAUF_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            os.environ["ADSBVERLAUF_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError:
        pass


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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-adsb-verlauf.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
