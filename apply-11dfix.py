#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-11dfix: Falschmeldung '11D liefert keine Daten' auf /funk entfernen, echte Ausfaelle bleiben Hinweis (Frank, 05.12.2026).

Ursache: Die rote Ampel-Zeile in der Empfaenger-Kachel kommt aus stick_health des Airspy-Planers
(Rolle 11D, intern bc). Die Pruefung nutzt noch das alte rtl_power-Kriterium (raw_fail / ndiag
'keine Daten vom Stick'). Der Airspy macht keine QRM-Sweeps; DAB 11D kann gleichzeitig gruen
sein (UKW/DAB AIR, zuletzt vor wenigen Sekunden). _air_h setzt den Namen (Fallback '11D') vor
'liefert keine Daten', funkAmpel haengt 'Stick einmal ab- und anstecken.' an - unpassend, weil
11D der Airspy ist, kein Stick.

Fix: Airspy-Health richtet sich nach frischem DAB-11D-Empfang (sbc oder dabfix, 180 s). Ist
Empfang da, wird die Falschmeldung auf ok gesetzt. Fehlt der Empfang mindestens 10 min, bleibt
die rote Zeile als Hinweis ('Airspy-Anschluss pruefen', kein Stick-Text). Technikstoerung
aendert die Lage nicht. Dashboard: Ampel-Hinweis fuer 11D/Airspy ohne 'Stick anstecken';
echter Stick-1-Ausfall unveraendert.

Guards auf den Pi-Stand nach stick2fein, Backup, atomar, Auto-Rollback. Neustart nur
prepper-sdr und prepper-dashboard, dann /api/sysboot/status loading=false (max 240 s).
Keine Zeitsperre. Keine USB-Resets, Eaton/Airspy/USB3-Hub 2 unangetastet. Keine Seriennummern
in Ausgaben.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR
"""
from __future__ import annotations

import argparse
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
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "11dfix"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("FIX11D_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("FIX11D_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
GEHEIM = set()
RUN = None

PS = "prepper_sdr.py"
DASH = "dashboard.py"

START = {
    PS: ("1f94202162e968f8011a6ceae181c3e77ad0b6f04214f4ebcd5e9446dfe36d74", 859061),
    DASH: ("6337bfac748ad138ef0d9d43563ba337a69bc71dc7821f74c5ba6383e11ff805", 1486054),
}
ENDE = {
    PS: ("51b39f127746e80ac3496ef0dce22306adac8a138c318316f04eeec7bd801f0f", 863685),
    DASH: ("99c75c87e345bc26850afdd45c081808e0122f0b5ee86bd2c075a0e4be85ba48", 1486641),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/karte", "/mesh"]
APIS = ["/api/sdr/status", "/api/sdr/ui", "/api/lage_grund", "/api/zusatzinfo/status"]
HINWEIS_404 = ["/api/funk433", "/api/sources"]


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


def sn_paare():
    out = []
    for raw, neu in _SN_PAAR:
        alt = base64.b64decode(raw).decode("ascii")
        merke_geheim(alt, neu)
        out.append((alt, neu))
    return out


def maske(text):
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def maske_streng(text):
    t = maske(text)
    t = re.sub(r"\d{6,}", "***", t)
    return re.sub(r"\b[0-9A-Fa-f]{8,}\b", "***", t)


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name in ("journalctl", "pgrep", "which") or (name == "systemctl" and len(cmd) >= 3 and (
        cmd[1] == "show" or (cmd[1] == "restart" and cmd[2] in (D_SDR, D_DASH))))
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] in (D_SDR, D_DASH):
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


# ---------------------------------------------------------------- Datei-Patches

FF_ASSERT_ALT = '        assert box["alarm"] and SERIAL not in json.dumps(box)'  # after patch
# Unique old assert is reconstructed from encoded SN at apply time.


# ---------------------------------------------------------------- Patch

OLD_AIR = """def _air_stick_health(self, now):
    r = _air_orig_stick_health(self, now)
    try:
        a = _air_pl(self)
        if a is not None:
            r = dict(r)
            r["name"] = a.get("name")
            if self.pin_err and str(self.pin_err).startswith("Stick ") or self.active == "nostick":
                r.update(lvl="grau", txt="%s nicht angeschlossen" % a.get("name"), why="%s SN %s nicht am USB – kein Empfang, Watchdog wartet (keine Aktion)" % (a.get("name"), a.get("sn")),
                         hint="anstecken – wird automatisch erkannt (Prüfung alle 15 s, kein Neustart nötig)", absent=True)
    except Exception as ex:
        print("sdrAir stick_health:", ex, flush=True)
    return r


def _wd_name(n, i):
"""

NEW_AIR = """def _air_11d_rx(pl, now):
    \"\"\"Letzter DAB-11D-Empfang (sbc oder dabfix-Probe). -> (ok_frisch, t oder None). Wirft nicht.\"\"\"
    t = None
    ok = False
    try:
        dab = ((getattr(getattr(pl, "sbc", None), "d", None) or {}).get("dab") or {})
        e = dab.get("11D") if isinstance(dab, dict) else None
        if isinstance(e, dict):
            rt = e.get("t")
            if isinstance(rt, (int, float)) and rt > 0:
                t = float(rt)
            if e.get("rx") is True and t is not None and (now - t) <= 180:
                ok = True
    except Exception:
        pass
    try:
        if not ok:
            df = getattr(pl, "_dabfix", None) or {}
            ss = df.get("s") if isinstance(df, dict) else None
            last = ss[-1] if isinstance(ss, list) and ss else None
            if isinstance(last, dict) and last.get("sync"):
                lt = last.get("t")
                if isinstance(lt, (int, float)) and (now - lt) <= 180:
                    ok = True
                    if t is None or lt > t:
                        t = float(lt)
    except Exception:
        pass
    return ok, t


def _air_11d_health(pl, now, r):
    \"\"\"Airspy 11D: Zustand nach DAB-Empfang, nicht nach rtl_power-ndiag. Technikstoerung nie lagewirksam.\"\"\"
    try:
        a = _air_pl(pl)
        if not a or a.get("kind") != "airspy" or r.get("absent") or getattr(pl, "pin_err", None):
            return r
        r = dict(r)
        ok, t = _air_11d_rx(pl, now)
        nm = a.get("name") or "11D"
        if ok:
            age = int(max(0, now - t)) if t is not None else 0
            r.update(lvl="ok", txt="%s ok" % nm, why="DAB 11D empfangen, zuletzt vor %d s" % age, hint="", since=int(t or now))
            return r
        age = (now - t) if t is not None else None
        if age is not None and age >= 600:
            r.update(lvl="rot", txt="%s liefert keine Daten" % nm,
                     why="kein DAB-11D-Empfang seit %d min" % int(age // 60),
                     hint="Airspy-Anschluss prüfen (kein Stick)", since=int(t))
            return r
        txt = str(r.get("txt") or "")
        if r.get("lvl") == "rot" or "keine Daten" in txt or "liefert keine" in txt:
            r.update(lvl="grau", txt="%s wird geprüft" % nm,
                     why=("noch kein frischer DAB-11D-Empfang seit Start" if t is None else "letzter DAB-11D-Empfang vor %d min" % int(age // 60)),
                     hint="Watchdog prüft weiter, keine Aktion", since=int(t) if t is not None else None)
        return r
    except Exception as ex:
        print("sdrAir 11D-Health:", ex, flush=True)
        return r


def _air_stick_health(self, now):
    r = _air_orig_stick_health(self, now)
    try:
        a = _air_pl(self)
        if a is not None:
            r = dict(r)
            r["name"] = a.get("name")
            if self.pin_err and str(self.pin_err).startswith("Stick ") or self.active == "nostick":
                r.update(lvl="grau", txt="%s nicht angeschlossen" % a.get("name"), why="%s SN %s nicht am USB – kein Empfang, Watchdog wartet (keine Aktion)" % (a.get("name"), a.get("sn")),
                         hint="anstecken – wird automatisch erkannt (Prüfung alle 15 s, kein Neustart nötig)", absent=True)
            else:
                r = _air_11d_health(self, now, r)
    except Exception as ex:
        print("sdrAir stick_health:", ex, flush=True)
    return r


def selftest_11dfix():
    class _B(object):
        pass

    now = 1000000.0

    def pl(kind="airspy", name="Airspy R2", pin=None, rx=True, t=now - 30, dabfix=None):
        p = _B()
        p.pin_err = pin
        p.active = "dab:0"
        p.air = {"on": True, "kind": kind, "name": name, "role": "11D", "sn": "00"}
        p.sbc = _B()
        rec = {"rx": rx, "ch": "11D"}
        if t is not None:
            rec["t"] = t
        p.sbc.d = {"dab": {"11D": rec}}
        p._dabfix = dabfix
        return p

    r0 = {"lvl": "rot", "txt": "Stick liefert keine Daten", "hint": "Stick einmal ab- und wieder anstecken", "why": "5 Messungen"}
    r = _air_11d_health(pl(), now, dict(r0))
    assert r["lvl"] == "ok" and r["txt"] == "Airspy R2 ok" and "DAB 11D" in str(r.get("why") or "") and r.get("hint") == "", r
    r2 = _air_11d_health(pl(rx=True, t=now - 1200), now, dict(r0))
    assert r2["lvl"] == "rot" and "liefert keine Daten" in r2["txt"] and "Airspy" in str(r2.get("hint") or "") and "Stick einmal" not in str(r2.get("hint") or ""), r2
    r3 = _air_11d_health(pl(rx=False, t=None), now, dict(r0))
    assert r3["lvl"] == "grau" and "geprüft" in r3["txt"] and r3.get("since") is None, r3
    r4 = _air_11d_health(pl(kind="rtl", name="Stick 1"), now, dict(r0))
    assert r4["lvl"] == "rot" and r4["txt"] == "Stick liefert keine Daten", r4
    r5 = _air_11d_health(pl(pin="Stick x fehlt"), now, {"lvl": "grau", "txt": "Airspy R2 nicht angeschlossen", "absent": True})
    assert r5.get("absent") and r5["lvl"] == "grau" and r5["txt"] == "Airspy R2 nicht angeschlossen", r5
    p6 = pl(rx=False, t=None, dabfix={"s": [{"sync": True, "t": now - 10}]})
    r6 = _air_11d_health(p6, now, dict(r0))
    assert r6["lvl"] == "ok" and r6["txt"] == "Airspy R2 ok", r6
    return "11dfix ok (Airspy-Health nach DAB 11D, nicht ndiag; echter Ausfall bleibt Hinweis ohne Lage)"


def _wd_name(n, i):
"""

OLD_CALL = """        selftest_sdrair()
        selftest_sdrair2()
"""
NEW_CALL = """        selftest_sdrair()
        selftest_11dfix()
        selftest_sdrair2()
"""

OLD_TUN = """    if "keine daten" in t or "liefert keine" in t:
        return "Stick einmal ab- und anstecken."
"""
NEW_TUN = """    if "keine daten" in t or "liefert keine" in t:
        if "airspy" in t or "11d liefert" in t or t.startswith("11d ") or t.startswith("11d:"):
            return "Airspy-Anschluss prüfen (kein Stick)."
        return "Stick einmal ab- und anstecken."
"""

OLD_AMPEL = """    k4 = _ampel_krise({"txt": "11D fehlt · Keine Warnung im Rundfunk", "lvl": "rot"})
    assert k4["lvl"] == "rot" and "11D fehlt" in k4["txt"] and "USB" in k4["txt"], k4
    assert _ampel_air_sdrui is _air_sdrui
    return True
"""
NEW_AMPEL = """    k4 = _ampel_krise({"txt": "11D fehlt · Keine Warnung im Rundfunk", "lvl": "rot"})
    assert k4["lvl"] == "rot" and "11D fehlt" in k4["txt"] and "USB" in k4["txt"], k4
    k5 = _ampel_krise({"txt": "Keine Warnung im Rundfunk · 11D liefert keine Daten", "lvl": "rot"})
    assert k5["lvl"] == "rot" and "11D liefert keine Daten" in k5["txt"] and "Airspy" in k5["txt"] and "Stick einmal" not in k5["txt"], k5
    k6 = _ampel_krise({"txt": "Airspy R2 · 11D liefert keine Daten", "lvl": "rot"})
    assert k6["lvl"] == "rot" and "Airspy-Anschluss" in k6["txt"] and "Stick einmal" not in k6["txt"], k6
    assert _ampel_air_sdrui is _air_sdrui
    return True
"""


def patch_prepper_sdr(text):
    info = []
    neu = text
    if "def _air_11d_health(" in neu and "def selftest_11dfix(" in neu:
        if "selftest_11dfix()" in neu:
            return neu, ["prepper_sdr.py bereits auf 11dfix"]
    if neu.count(OLD_AIR) != 1:
        raise Stop("STOP %s: Einfuegemarke _air_stick_health nicht eindeutig (%d) - nichts geaendert" % (PS, neu.count(OLD_AIR)))
    neu = neu.replace(OLD_AIR, NEW_AIR, 1)
    if neu.count(OLD_CALL) != 1:
        raise Stop("STOP %s: Einfuegemarke selftest_sdrair nicht eindeutig - nichts geaendert" % PS)
    neu = neu.replace(OLD_CALL, NEW_CALL, 1)
    if "def _air_11d_health(" not in neu or neu.count("def selftest_11dfix(") != 1:
        raise Stop("STOP %s: 11D-Health nicht eindeutig eingefuegt - nichts geaendert" % PS)
    info.append("Airspy-Health nach DAB 11D, nicht ndiag; selftest_11dfix")
    return neu, info


def patch_dashboard(text):
    info = []
    neu = text
    if 'return "Airspy-Anschluss prüfen (kein Stick)."' in neu and "k5 = _ampel_krise" in neu:
        return neu, ["dashboard.py bereits auf 11dfix"]
    if neu.count(OLD_TUN) != 1:
        raise Stop("STOP %s: Einfuegemarke _ampel_tun nicht eindeutig (%d) - nichts geaendert" % (DASH, neu.count(OLD_TUN)))
    neu = neu.replace(OLD_TUN, NEW_TUN, 1)
    if neu.count(OLD_AMPEL) != 1:
        raise Stop("STOP %s: Einfuegemarke selftest_funkampel nicht eindeutig - nichts geaendert" % DASH)
    neu = neu.replace(OLD_AMPEL, NEW_AMPEL, 1)
    if 'return "Airspy-Anschluss prüfen (kein Stick)."' not in neu or "k5 = _ampel_krise" not in neu:
        raise Stop("STOP %s: Ampel-Hinweis nicht eindeutig eingefuegt - nichts geaendert" % DASH)
    info.append("Ampel: 11D/Airspy-Hinweis ohne Stick-Text; echter Stick-Ausfall unveraendert")
    return neu, info


def patch_text(name, text):
    if name == PS:
        return patch_prepper_sdr(text)
    if name == DASH:
        return patch_dashboard(text)
    raise Stop("STOP unbekannte Datei %s" % name)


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


def lese(pfad):
    with open(pfad, "r", encoding="utf-8") as h:
        return h.read()


def lese_json(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as h:
            raw = h.read()
        return raw, json.loads(raw)
    except OSError:
        return None, None
    except ValueError as exc:
        raise Stop("STOP %s ist kein gueltiges JSON (%s)" % (os.path.basename(pfad), exc))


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
    if dienst not in (D_SDR, D_DASH):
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
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


def warte_loading(maxs):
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


def basis_pruefen(root):
    fehl = []
    for name, (h, n) in START.items():
        pf = os.path.join(root, name)
        if not os.path.isfile(pf):
            fehl.append("%s fehlt" % name)
            continue
        raw = open(pf, "rb").read()
        got = sha256(raw)
        if (got, len(raw)) == ENDE[name]:
            continue
        if (got, len(raw)) != (h, n):
            fehl.append("%s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (name, got[:16], len(raw), h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
    if fehl:
        raise Stop("STOP Hash-Guard: " + "; ".join(fehl))


def berechne(root):
    neu, info, raws, stands = {}, [], {}, {}
    schon = True
    for name in (PS, DASH):
        pf = os.path.join(root, name)
        raw = open(pf, "rb").read()
        raws[name] = raw
        stands[name] = (sha256(raw), len(raw))
        text = raw.decode("utf-8")
        if stands[name] == ENDE[name]:
            neu[name] = text
            info.append("%s schon neuer Stand %s/%d" % (name, ENDE[name][0][:16], ENDE[name][1]))
            continue
        schon = False
        t2, inf = patch_text(name, text)
        neu[name] = t2
        info.extend("%s: %s" % (name, x) for x in inf)
        b = t2.encode("utf-8")
        h, n = sha256(b), len(b)
        if (h, n) != ENDE[name]:
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (name, h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
        compile(t2, name, "exec")
    return neu, info, raws, stands, schon


def _letztes_backup(root, name):
    pref = name + ".bak-" + KENNUNG + "-"
    kandidaten = sorted(x for x in os.listdir(root) if x.startswith(pref))
    return os.path.join(root, kandidaten[-1]) if kandidaten else None


def _rueckbau(root, alt):
    for name, raw in alt.items():
        try:
            schreibe(os.path.join(root, name), raw)
            ausgabe("Rollback %s sha16 %s" % (name, sha256(raw)[:16]))
        except Exception as exc:
            ausgabe("Rollback %s fehlgeschlagen: %s" % (name, type(exc).__name__))


def boot_messung(pfade, dauer):
    t0 = jetzt()
    counts = dict((p, {"000": 0, "200": 0, "anderes": 0}) for p in pfade)
    while True:
        for p in pfade:
            code, _b = hole(p, 8)
            d = counts[p]
            if code == "000":
                d["000"] += 1
            elif code == "200":
                d["200"] += 1
            else:
                d["anderes"] += 1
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
        teile = []
        if d["000"]:
            teile.append("000:%d" % d["000"])
        if d["200"]:
            teile.append("200:%d" % d["200"])
        if d["anderes"]:
            teile.append("anderes:%d" % d["anderes"])
        zeilen.append("  Boot %-24s %s" % (p, " ".join(teile) or "–"))
    return dt, loading is False, zeilen


def journal_pruefen(zeilen, dienst):
    if zeilen is None:
        return "Journal %s nicht lesbar" % dienst, 0
    treffer = [z for z in zeilen if "Traceback" in z or "TRACEBACK" in z]
    if treffer:
        return "Journal %s seit Neustart: Traceback (%d, Auszug maskiert)" % (dienst, len(treffer)), len(treffer)
    return "Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)), 0


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    basis_pruefen(root)
    neu, info, raws, stands, schon = berechne(root)
    for name in (PS, DASH):
        h0, n0 = stands[name]
        h1, n1 = sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, h0[:16], h1[:16], h1, n0, n1))
    for z in info:
        ausgabe(z)
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und prepper-sdr + prepper-dashboard neu starten (Lage bleibt)." % ((PS + " und " + DASH) if not schon else "nichts (schon angewandt)"))
        return 0
    if schon and kein:
        ausgabe("Code schon angewandt; --kein-neustart: Dienste laufen weiter")
        return 0
    backups = {}
    if schon:
        try:
            for name in (PS, DASH):
                kand = sorted(f for f in os.listdir(root) if f.startswith(name + ".bak-11dfix-"))
                for f in reversed(kand):
                    b = open(os.path.join(root, f), "rb").read()
                    if (sha256(b), len(b)) == START[name]:
                        raws[name] = b
                        backups[name] = os.path.join(root, f)
                        ausgabe("Rollback-Quelle %s" % f)
                        break
            if len(backups) != 2:
                raws.clear()
                backups.clear()
                ausgabe("Hinweis: kein passendes Backup fuer Rollback gefunden")
        except Exception as exc:
            raws.clear()
            backups.clear()
            ausgabe("Hinweis: Backup-Suche fehlgeschlagen: %s" % type(exc).__name__)
    if not schon:
        for name in (PS, DASH):
            if stands[name] == ENDE[name]:
                continue
            pf = os.path.join(root, name)
            bak = sichern(pf)
            backups[name] = bak
            ausgabe("Backup %s" % bak)
            schreibe(pf, neu[name])
            ausgabe("geschrieben %s sha256 %s bytes %d" % (name, sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))))
    if kein:
        ausgabe("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart prepper-sdr && sudo systemctl restart prepper-dashboard (oder dieses Skript ohne Option)")
        return 0
    pfade = list(SEITEN) + list(APIS)
    vorher = {}
    if live:
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher = messen(pfade, 15)
        for p in pfade:
            zus = " (nur Hinweis)" if p in HINWEIS_404 and vorher.get(p) != "200" else ""
            ausgabe("  Vorher %-24s %s%s" % (p, vorher.get(p), zus))
        stc, stb = hole(STATUS_API, 8)
        ausgabe("  Vorher %s -> %s loading=%s" % (STATUS_API, stc, json_von(stb).get("loading")))
        for d in (D_SDR, D_DASH):
            pr = unit_props(d)
            ausgabe("  Vorher %s %s NRestarts %s" % (d, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")
    seit = jetzt()
    rc1 = restart_dienst(D_SDR)
    rc2 = restart_dienst(D_DASH)
    if rc1 != 0 or rc2 != 0:
        if backups:
            _rueckbau(root, raws)
            restart_dienst(D_SDR)
            restart_dienst(D_DASH)
        raise Stop("STOP Neustart fehlgeschlagen - Rollback")
    if live:
        ausgabe("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        dt, ok_load, zeilen = boot_messung(SEITEN + APIS, boot_max)
        for z in zeilen:
            ausgabe(z)
        if ok_load:
            ausgabe("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % dt)
        else:
            ausgabe("  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, einfo = endpruefung(pfade, vorher)
        for z in einfo:
            ausgabe(z)
        for p in HINWEIS_404:
            if vorher.get(p) != "200":
                ausgabe("  Hinweis %s %s (vorher %s, kein Kriterium)" % (p, messen([p], 8).get(p), vorher.get(p)))
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
            ausgabe("  STOP Lage veraendert (vorher %s nachher %s)" % (lage0[1], lage1[1]))
        else:
            ausgabe("  Hinweis Lage /api/lage_grund jetzt %s (vorher %s; Lage unveraendert)" % (lage1[0], lage0[0]))
        for d in (D_SDR, D_DASH):
            msg, ntb = journal_pruefen(journal_dienst(d, seit), d)
            ausgabe("  " + msg)
            if ntb:
                fehler.append(msg)
        if fehler:
            if backups:
                _rueckbau(root, raws)
                restart_dienst(D_SDR)
                restart_dienst(D_DASH)
            raise Stop("STOP nach Neustart: %s - Rollback" % "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-sdr + prepper-dashboard; sonst nichts. Laufzeit %d s" % int(jetzt() - t0))
    return 0


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    # Hash-Pfad: Stand START -> ENDE
    tmp = tempfile.mkdtemp(prefix="apply-11dfix-")
    try:
        quellen = {}
        for name in (PS, DASH):
            kand = [os.path.join(root, name)]
            try:
                kand += [os.path.join(root, f) for f in sorted(os.listdir(root), reverse=True) if f.startswith(name + ".bak-11dfix-")]
            except Exception:
                pass
            kand.append(os.path.join("/workspace/ana/11dfix/base", name))
            for cand in kand:
                try:
                    if os.path.isfile(cand):
                        raw = open(cand, "rb").read()
                        if (sha256(raw), len(raw)) == START[name]:
                            quellen[name] = cand
                            break
                except Exception:
                    pass
            _ck(name in quellen, "keine START-Kopie von %s gefunden" % name)
        basis = len(quellen) == 2
        if basis:
            for name in (PS, DASH):
                shutil.copy2(quellen[name], os.path.join(tmp, name))
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon, "nicht schon angewandt auf START")
            for name in (PS, DASH):
                b = neu[name].encode("utf-8")
                _ck((sha256(b), len(b)) == ENDE[name], "%s ENDE %s/%d" % (name, sha256(b)[:16], len(b)))
                compile(neu[name], name, "exec")
            # Funktions-Tests aus dem neuen Stand
            ns = {"_air_pl": None}
            # _air_pl aus neuem prepper_sdr ziehen und selftest_11dfix ausfuehren
            s = neu[PS]
            i0 = s.find("def _air_pl(")
            i1 = s.find("\ndef air_on(")
            i2 = s.find("def _air_11d_rx(")
            i3 = s.find("\ndef _air_stick_health(")
            _ck(i0 > 0 and i2 > 0, "Marker Health")
            if i0 > 0 and i2 > 0:
                blob = s[i0:i1] + "\n" + s[i2:i3]
                i4 = s.find("def selftest_11dfix(")
                i5 = s.find("\ndef _wd_name(", i4) if i4 > 0 else -1
                _ck(i4 > 0 and i5 > i4, "Marker selftest_11dfix")
                if i4 > 0 and i5 > i4:
                    blob += "\n" + s[i4:i5]
                    loc = {}
                    exec(blob, loc)
                    msg = loc["selftest_11dfix"]()
                    _ck("11dfix ok" in msg, "selftest_11dfix: %s" % msg)
            d = neu[DASH]
            i0 = d.find("def _ampel_norm(")
            i1 = d.find("\n_AMPEL_ORIG")
            _ck(i0 > 0, "Marker Ampel")
            if i0 > 0:
                loc = {"re": re}
                exec(d[i0:i1], loc)
                k2 = loc["_ampel_krise"]({"txt": "Keine Warnung im Rundfunk · Stick 1 liefert keine Daten", "lvl": "rot"})
                _ck(k2["lvl"] == "rot" and "Stick einmal" in k2["txt"], "Stick-1-Ausfall bleibt")
                k5 = loc["_ampel_krise"]({"txt": "Keine Warnung im Rundfunk · 11D liefert keine Daten", "lvl": "rot"})
                _ck(k5["lvl"] == "rot" and "Airspy" in k5["txt"] and "Stick einmal" not in k5["txt"], "11D-Ampel ohne Stick-Text")
            # Idempotenz
            neu2, _inf2 = patch_prepper_sdr(neu[PS])
            _ck(neu2 == neu[PS], "prepper_sdr idempotent")
            neu3, _inf3 = patch_dashboard(neu[DASH])
            _ck(neu3 == neu[DASH], "dashboard idempotent")
            # Falscher Stand -> Guard
            open(os.path.join(tmp, "x.py"), "w").write("x")
            try:
                basis_pruefen(tmp)  # files are already ENDE after... wait, tmp still has START copies on disk
                # disk still START, ok
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            # mutate one file
            open(os.path.join(tmp, PS), "a").write("#x\n")
            try:
                basis_pruefen(tmp)
                _ck(False, "Guard sollte fremden Stand ablehnen")
            except Stop as e:
                _ck("Hash-Guard" in str(e), "Guard-Text")
        # Backup-Helfer
        f = os.path.join(tmp, "t.txt")
        open(f, "w").write("a")
        b1 = sichern(f)
        _ck(os.path.isfile(b1) and "bak-11dfix-" in b1, "Backup")
        schreibe(f, "b")
        _ck(open(f).read() == "b", "atomar schreiben")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        GEHEIM.clear()
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", f)
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("FIX11D_NOVENV") or os.environ.get("FIX11D_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["FIX11D_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-11dfix.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
