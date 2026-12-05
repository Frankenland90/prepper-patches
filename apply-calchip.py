#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-calchip: /funk Kalibrierung-Chip zeigt Stick 2 (s3.cal / ppm_cal2), nicht Airspy st.cal (Frank, 05.12.2026).

Der Chip 'Kalibrierung S2 AUTO vor 50 d' las st.cal des Airspy-Hauptplaners (cal_enable=false,
letzter Stempel Mitte Oktober). Stick 2 (Rolle hobby, Status s3, ppm_cal2) wurde heute
kalibriert (0,63 ppm, angewendet ppm2=1). Der Chip traegt schon das Abzeichen S2, die Werte
kommen aber von der falschen Quelle.

Fix nur in dashboard.py: _sdrui_funcs nutzt s3.cal, wenn vorhanden; sched.cal vom Airspy
(aus) wird nicht mehr verwendet (Standard-Stunde 4, wie cal_hour2). Ohne s3.cal bleibt
das bisherige Verhalten. Lage unveraendert. Kein Eingriff in prepper_sdr.

Guards auf den Pi-Stand nach 11dfix, Backup, atomar, Auto-Rollback. Neustart nur
prepper-dashboard, dann /api/sysboot/status loading=false (max 240 s). Keine Zeitsperre.
Keine USB-Resets. Keine Seriennummern in Ausgaben.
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

KENNUNG = "calchip"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("CALCHIP_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("CALCHIP_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
RUN = None
GEHEIM = set()

DASH = "dashboard.py"
DATEIEN = (DASH,)

START = {
    DASH: ("99c75c87e345bc26850afdd45c081808e0122f0b5ee86bd2c075a0e4be85ba48", 1486641),
}
ENDE = {
    DASH: ("e7eb80b438ca4a81c16d3a2876bf125979a1b38dc106c71bfdc265f6f065cfb7", 1491088),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/karte", "/mesh"]
APIS = ["/api/sdr/status", "/api/sdr/ui", "/api/lage_grund", "/api/zusatzinfo/status"]
HINWEIS_404 = ["/api/funk433", "/api/sources"]
START_KOPIE = "/workspace/ana/calchip/base"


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


# ---------------------------------------------------------------- Patch

OLD_MARK = "\n# ===== /feinschliff8 =====\n\n\nif __name__ == \"__main__\":\n"

CALCHIP_BLOCK = '# ===== calChip: /funk Kalibrierung-Chip zeigt Stick 2 (s3.cal / ppm_cal2), nicht Airspy st.cal =====\n_CALCHIP_ST = "calchip"\n\n\ndef _calchip_src(st):\n    """s3.cal (Hobby/Stick 2) wenn vorhanden, sonst st.cal. Wirft nicht."""\n    try:\n        s3 = st.get("s3") if isinstance(st, dict) and isinstance(st.get("s3"), dict) else {}\n        c3 = s3.get("cal") if isinstance(s3.get("cal"), dict) else None\n        if c3:\n            return c3, s3, True\n    except Exception:\n        pass\n    try:\n        cal = (st.get("cal") if isinstance(st, dict) else None) or {}\n    except Exception:\n        cal, s3 = {}, {}\n    return cal, {}, False\n\n\ndef _calchip_status(st):\n    """Status fuer den Kalibrierung-Chip: Werte und sched.cal von Stick 2. Unveraendert ohne s3.cal."""\n    try:\n        cal, s3, hobby = _calchip_src(st)\n        if not hobby or not isinstance(st, dict):\n            return st\n        st2 = dict(st)\n        st2["cal"] = cal\n        sched = [x for x in (st.get("sched") or []) if isinstance(x, dict)]\n        cs3 = None\n        for r in (s3.get("sched") or []):\n            if isinstance(r, dict) and r.get("k") == "cal":\n                cs3 = dict(r)\n                break\n        if cs3 is None:\n            hour = cal.get("hour")\n            if not isinstance(hour, (int, float)):\n                hour = 4\n            cs3 = {"k": "cal", "on": bool(cal.get("on", True)), "hour": int(hour)}\n        st2["sched"] = [x for x in sched if x.get("k") != "cal"] + [cs3]\n        return st2\n    except Exception as ex:\n        print("calChip Status:", ex, flush=True)\n        return st\n\n\n_calchip_orig_funcs = _sdrui_funcs\n\n\ndef _sdrui_funcs(d, br=None, now=None):\n    d2 = d\n    try:\n        st = d.get("status") if isinstance(d, dict) else None\n        st2 = _calchip_status(st)\n        if st2 is not st:\n            d2 = dict(d)\n            d2["status"] = st2\n    except Exception as e:\n        print("calChip:", e, flush=True)\n        d2 = d\n    return _calchip_orig_funcs(d2, br, now)\n\n\ndef selftest_calchip():\n    now = 1700000000\n    st_alt = {\n        "cal": {"on": False, "t": now - 50 * 86400, "ppm": 0.66, "applied": 1},\n        "sched": [{"k": "cal", "on": False, "hour": 3}, {"k": "bc", "on": True}],\n        "s3": {"cal": {"on": True, "t": now - 2400, "ppm": 0.63, "applied": 1, "auto": True}},\n    }\n    st2 = _calchip_status(st_alt)\n    assert st2["cal"]["t"] == now - 2400 and st2["cal"]["ppm"] == 0.63 and st2["cal"]["applied"] == 1, st2["cal"]\n    cs = next(x for x in st2["sched"] if x.get("k") == "cal")\n    assert cs.get("on") is True and int(cs.get("hour")) == 4, cs\n    assert any(x.get("k") == "bc" for x in st2["sched"])\n    st0 = {"cal": {"on": True, "t": 1, "ppm": 1.5}, "sched": [{"k": "cal", "on": True, "hour": 3}]}\n    r0 = _calchip_status(st0)\n    assert r0["cal"]["t"] == 1 and r0["cal"]["ppm"] == 1.5 and r0["sched"][0]["hour"] == 3, r0\n    st3 = dict(st_alt)\n    st3["s3"] = dict(st_alt["s3"], sched=[{"k": "cal", "on": True, "hour": 5}])\n    assert next(x for x in _calchip_status(st3)["sched"] if x.get("k") == "cal")["hour"] == 5\n    if "_SDRUI_NAMES" in globals():\n        now2 = 2000000\n        base = {"mode": {"mode": "auto"}, "status": {\n            "mode": "auto",\n            "sched": [{"k": "cal", "on": False, "hour": 3}],\n            "cal": {"on": False, "t": now2 - 50 * 86400, "ppm": 0.66, "applied": 1},\n            "s3": {"cal": {"on": True, "t": now2 - 2400, "ppm": 0.63, "applied": 1}},\n        }}\n        f = dict((x["k"], x) for x in _sdrui_funcs(base, {}, now2)[0])\n        assert f["cal"]["last"] == now2 - 2400, f["cal"]\n        assert "+0.6" in str(f["cal"].get("info") or ""), f["cal"]\n        assert f["cal"]["state"] == "AUTO" and f["cal"]["lvl"] == "ok", f["cal"]\n        base0 = {"mode": {"mode": "auto"}, "status": {"mode": "auto", "sched": [{"k": "cal", "on": True, "hour": 3}],\n                 "cal": {"on": True, "t": now2 - 7 * 3600, "ppm": 1.5}}}\n        f0 = dict((x["k"], x) for x in _sdrui_funcs(base0, {}, now2)[0])\n        assert f0["cal"]["last"] == now2 - 7 * 3600 and "+1.5" in str(f0["cal"].get("info") or ""), f0["cal"]\n    return "calchip ok (S2/s3.cal, nicht Airspy st.cal)"\n\n\ntry:\n    _CALCHIP = {"selftest": selftest_calchip()}\n    print("calChip aktiv: %s" % _CALCHIP["selftest"], flush=True)\nexcept Exception as _calchip_e:\n    _CALCHIP = {"selftest": "FEHLER %s" % _calchip_e}\n    print("calChip FEHLER:", _calchip_e, flush=True)\n# ===== /calChip ====='


def _eingefuegt(text):
    return "# ===== calChip:" in text and "def _calchip_status(" in text and "def selftest_calchip(" in text and "# ===== /calChip =====" in text


def patch_dashboard(text):
    if _eingefuegt(text) and text.count("def _calchip_status(") == 1:
        return text, ["dashboard.py bereits auf calchip"]
    if text.count(OLD_MARK) != 1:
        raise Stop("STOP %s: Einfuegemarke /feinschliff8 + __main__ nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(OLD_MARK)))
    neu = text.replace(OLD_MARK, "\n# ===== /feinschliff8 =====\n\n" + CALCHIP_BLOCK + "\n\nif __name__ == \"__main__\":\n", 1)
    if not _eingefuegt(neu) or neu.count("# ===== calChip:") != 1:
        raise Stop("STOP %s: calChip-Block nicht eindeutig eingefuegt - nichts geaendert" % DASH)
    return neu, ["Kalibrierung-Chip nutzt s3.cal (Stick 2), nicht Airspy st.cal"]


def patch_text(name, text):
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


def start_kopien(root, name):
    """START-Stand von name: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann lokale Kopie."""
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    kand.append(os.path.join(START_KOPIE, name))
    treffer = []
    for cand in kand:
        try:
            if os.path.isfile(cand):
                raw = open(cand, "rb").read()
                if (sha256(raw), len(raw)) == START[name]:
                    treffer.append(cand)
        except Exception:
            pass
    return treffer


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
    for name in DATEIEN:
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


def rollback_quellen(root):
    """Fuer den schon-angewandt-Pfad: START-Bytes aus name.bak-* (Inhalt = START-Hash)."""
    raws, backups = {}, {}
    try:
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            # start_kopien nennt auch die Datei selbst und START_KOPIE; fuer Rollback nur .bak-
            bak = [p for p in treffer if os.path.basename(p).startswith(name + ".bak-")]
            if not bak:
                continue
            p = bak[0]
            raws[name] = open(p, "rb").read()
            backups[name] = p
        if len(backups) != len(DATEIEN):
            return {}, {}
        return raws, backups
    except Exception as exc:
        ausgabe("Hinweis: Backup-Suche fehlgeschlagen: %s" % type(exc).__name__)
        return {}, {}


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
    for name in DATEIEN:
        h0, n0 = stands[name]
        h1, n1 = sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, h0[:16], h1[:16], h1, n0, n1))
    for z in info:
        ausgabe(z)
    if dry:
        was = (DASH if not schon else "nichts (schon angewandt)")
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur prepper-dashboard neu starten (Lage bleibt)." % was)
        return 0
    if schon and kein:
        ausgabe("Code schon angewandt; --kein-neustart: Dienste laufen weiter")
        return 0
    backups = {}
    if schon:
        raws, backups = rollback_quellen(root)
        if backups:
            for name, p in backups.items():
                ausgabe("Rollback-Quelle %s" % os.path.basename(p))
        else:
            raws = {}
            ausgabe("Hinweis: kein passendes Backup fuer Rollback gefunden")
    else:
        for name in DATEIEN:
            if stands[name] == ENDE[name]:
                continue
            pf = os.path.join(root, name)
            bak = sichern(pf)
            backups[name] = bak
            ausgabe("Backup %s" % bak)
            schreibe(pf, neu[name])
            ausgabe("geschrieben %s sha256 %s bytes %d" % (name, sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))))
    if kein:
        ausgabe("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart prepper-dashboard (oder dieses Skript ohne Option)")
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
        pr = unit_props(D_DASH)
        ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")
    seit = jetzt()
    rc1 = restart_dienst(D_DASH)
    if rc1 != 0:
        if backups:
            _rueckbau(root, raws)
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
        msg, ntb = journal_pruefen(journal_dienst(D_DASH, seit), D_DASH)
        ausgabe("  " + msg)
        if ntb:
            fehler.append(msg)
        if fehler:
            if backups:
                _rueckbau(root, raws)
                restart_dienst(D_DASH)
            raise Stop("STOP nach Neustart: %s - Rollback" % "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-dashboard; sonst nichts. Laufzeit %d s" % int(jetzt() - t0))
    return 0


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _exec_calchip_tests(text):
    i = text.find("def _calchip_src(")
    k = text.find("\ntry:\n    _CALCHIP")
    _ck(i > 0 and k > i, "Marker calchip-Funktionen")
    if i > 0 and k > i:
        loc = {"_sdrui_funcs": lambda *a, **kw: ([], {})}
        exec(text[i:k], loc)
        msg = loc["selftest_calchip"]()
        _ck("calchip ok" in msg, "selftest_calchip: %s" % msg)
        return loc
    return {}


def _fake_live(tmp, pages="200"):
    """Live-Pfad mit Fake-RUN/HOLE. pages: '200' oder '500' nach dem Neustart."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"pid": "100", "ts": "T100", "fail": pages == "500", "n_restart": 0}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        name = os.path.basename(cmd[0]) if cmd else ""
        args = list(cmd)
        if name == "sudo":
            args = cmd[1:]
            name = os.path.basename(args[0]) if args else ""
        if name == "systemctl":
            if len(args) >= 2 and args[1] == "show":
                out = "MainPID=%s\nActiveEnterTimestamp=%s\nActiveState=active\nSubState=running\nNRestarts=0\n" % (state["pid"], state["ts"])
                return 0, out
            if len(args) >= 3 and args[1] == "restart":
                if args[2] != D_DASH:
                    return 1, "forbidden"
                state["n_restart"] += 1
                state["pid"] = str(int(state["pid"]) + 1)
                state["ts"] = "T" + state["pid"]
                return 0, ""
        if name == "journalctl":
            return 0, "started\nok\n"
        if name == "pgrep":
            return 0, "1\n"
        return 127, ""

    def fake_hole(pfad, timeout=8):
        if state["fail"] and state["n_restart"] >= 1 and pfad in ("/", "/funk"):
            return "500", b"err"
        if pfad == STATUS_API:
            return "200", b'{"loading": false}'
        if pfad == "/api/lage_grund":
            return "200", b'{"lage": "ruhig", "jetzt": {"text": "ok"}}'
        return "200", b"ok"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN = fake_run
        HOLE = fake_hole
        SCHLAF = lambda s: None
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            rc = anwenden(tmp, False, False, True, boot_max=1)
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    tmp = tempfile.mkdtemp(prefix="apply-calchip-")
    try:
        # START-Quellen: Datei, name.bak-* im Root, lokale Kopie
        quellen = {}
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            _ck(bool(treffer), "keine START-Kopie von %s gefunden" % name)
            if treffer:
                quellen[name] = treffer[0]
        if len(quellen) == len(DATEIEN):
            for name in DATEIEN:
                shutil.copy2(quellen[name], os.path.join(tmp, name))
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon, "nicht schon angewandt auf START")
            for name in DATEIEN:
                b = neu[name].encode("utf-8")
                _ck((sha256(b), len(b)) == ENDE[name], "%s ENDE %s/%d" % (name, sha256(b)[:16], len(b)))
                compile(neu[name], name, "exec")
            _exec_calchip_tests(neu[DASH])
            neu2, _inf2 = patch_dashboard(neu[DASH])
            _ck(neu2 == neu[DASH], "dashboard idempotent")
            try:
                basis_pruefen(tmp)
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            open(os.path.join(tmp, DASH), "a").write("#x\n")
            try:
                basis_pruefen(tmp)
                _ck(False, "Guard sollte fremden Stand ablehnen")
            except Stop as e:
                _ck("Hash-Guard" in str(e), "Guard-Text")
            # Datei wieder auf START
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))

            # Live-Pfad 1: erster Lauf, Fake-RUN, Erfolg
            rc, calls, st, err = _fake_live(tmp, pages="200")
            _ck(rc == 0 and err is None, "Live erster Lauf rc=%s err=%s" % (rc, err))
            got = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got), len(got)) == ENDE[DASH], "Live geschrieben ENDE")
            _ck(any(len(c) >= 3 and c[-2] == "restart" and c[-1] == D_DASH for c in calls) or
                any("restart" in c and D_DASH in c for c in calls), "Live Neustart Dashboard")
            _ck(not any(D_SDR in c and "restart" in c for c in calls), "Live kein Neustart prepper-sdr")
            _ck(any(os.path.basename(x).startswith(DASH + ".bak-calchip-") for x in os.listdir(tmp)), "Live Backup angelegt")

            # Live-Pfad 2: Wiederholung (schon ENDE), Backup als Rollback-Quelle, Erfolg
            rc2, calls2, st2, err2 = _fake_live(tmp, pages="200")
            _ck(rc2 == 0 and err2 is None, "Live Wiederholung rc=%s err=%s" % (rc2, err2))
            _ck((sha256(open(os.path.join(tmp, DASH), "rb").read()), os.path.getsize(os.path.join(tmp, DASH))) == ENDE[DASH], "Wiederholung bleibt ENDE")
            raws_b, baks = rollback_quellen(tmp)
            _ck(DASH in baks and (sha256(raws_b[DASH]), len(raws_b[DASH])) == START[DASH], "schon-angewandt Rollback-Quelle ist START")

            # Live-Pfad 3: schon ENDE, Seiten 500 -> Rollback auf START, erneuter Neustart
            rc3, calls3, st3, err3 = _fake_live(tmp, pages="500")
            _ck(rc3 == 2 and err3 is not None and "Rollback" in str(err3), "Live 5xx loest Rollback aus: %s" % err3)
            got3 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got3), len(got3)) == START[DASH], "Rollback stellt START wieder her")
            _ck(st3.get("n_restart", 0) >= 2, "Rollback startet Dashboard erneut (%s)" % st3.get("n_restart"))
        # Backup-Helfer
        f = os.path.join(tmp, "t.txt")
        open(f, "w").write("a")
        b1 = sichern(f)
        _ck(os.path.isfile(b1) and "bak-calchip-" in b1, "Backup")
        schreibe(f, "b")
        _ck(open(f).read() == "b", "atomar schreiben")
        # start_kopien findet bak im Root
        bak_root = tempfile.mkdtemp(prefix="calchip-bakroot-")
        try:
            _ck(DASH in quellen, "START-Kopie fuer bak-Test")
            open(os.path.join(bak_root, DASH), "w").write("ende-stand")
            if DASH in quellen:
                open(os.path.join(bak_root, DASH + ".bak-irgendwas-20261205-000000"), "wb").write(open(quellen[DASH], "rb").read())
            tre = start_kopien(bak_root, DASH)
            _ck(DASH not in quellen or any(x.endswith(".bak-irgendwas-20261205-000000") for x in tre), "START aus beliebigem bak-Name")
        finally:
            shutil.rmtree(bak_root, ignore_errors=True)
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
    if os.environ.get("CALCHIP_NOVENV") or os.environ.get("CALCHIP_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["CALCHIP_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-calchip.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
