#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-hubaus: USB-Wache ohne Hub-Eingriff (Minimal-Diff, nur prepper_sdr.py).

Befund: usbwache hat bei fehlendem Stick den ganzen Genesys-Hub 1-1.1 angefasst (Stufe 0 authorized 1-1.1, danach
uhubctl -l 1-1 -p 1 -a cycle). Der Hub kam danach mehrfach nicht zurueck (error -71, unable to enumerate) und alle Sticks
daran (auch der des Flugfunks) waren weg. Dasselbe Hub-Ereignis stoert rtl_airband: Die Wache darf pro Stunde bis zu 4 Mal
eingreifen; jeder Eingriff trennt alle Sticks am Hub (Ursache fuer 'async read failed' / 'All receivers failed' im Takt von
rund einer Stunde, siehe Hinweis im Ergebnis).

Aenderung (prepper_sdr.py):
1) Kein hub-cycle, kein hub-port-auth mehr: _usbw_helper verweigert beides (rc 1, 'abgeschaltet'), _usbw_intervene ruft sie nicht auf.
2) Fehlender Stick (nicht in /sys): nur Hinweis 'fehlt seit ... kein Hub-Neustart' im Ereignis-Log (usbwBox /system, /pi,
   /api/sdr/usbw), je Ausfall einmal, gelb, keine Lage-Aenderung, kein rot. /funk zeigt 'Stick fehlt' wie bisher ueber den Stick-Waechter.
3) Sichtbarer, haengender Stick: usb-reset nur dieses einen Sticks (wie frueher), zaehlt gegen das Stundenlimit (4/h bleibt, rot bei Limit).
4) Altes rot (Stundenlimit abgelaufen) wird geloescht, wenn nichts mehr gesperrt ist.
sdrWd-USB-Stufe nutzt nur usb-reset einzelner Sticks (nie uhubctl) und bleibt unveraendert; Pi-Neustart ist dort schon abgeschaltet.
wdhelper und sudoers bleiben unveraendert (Hub-Funktionen dort ungenutzt). Nie USV (1-1 Port 3), Airspy (Port 4), Hub 2 angefasst.

Basis (nach haertungA3): prepper_sdr.py c5b73d26.../822011, dashboard.py cba07a04.../1478064, flugfunk.py 43a9ab58.../101414,
sdr_manager.py 5a26efff.../288008 (alle ausser prepper_sdr.py unveraendert). Neustart nur prepper-sdr.
Live: Seiten/APIs 200 wie vorher (Vorher-Messung), warte_bereit, Journal 'usbwache AN ... hubAus', kein uhubctl/authorized 1-1.1 im Journal,
rtl_airband laeuft (war er vorher aktiv), keine Seriennummern, Rollback bei Fehler. Keine Seriennummern in der Ausgabe."""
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
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "hubaus"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
FESTE_SN = ()
VORGAENGER = "haertungA3"
DASH_SOLL = ("cba07a04c120dc79f7b4dd0f34dadcfb81a548d7e1a048fe4895281929439d51", 1478064)
SDR_START = ("c5b73d264df47ad0782e624b1b900dae18830f0f3ee239904f48026c37567e99", 822011)
SDR_ENDE = ("09c24bae6757d5007d59b791e8007f46b62b9854ddec9d6480eadad5d495068e", 823506)
SM_SOLL = ("5a26efff608bf541a929fa775112d3593883a7423b6d9f6f29e61dc9b14db181", 288008)
FF_SOLL = ("43a9ab58fcadfec98d08eda160fa94d5599d456d93983288277fae93bd311fe5", 101414)
if os.environ.get("HUBAUS_FF_SOLL"):   # nur Sandbox-Test (Stand-in fuer flugfunk.py); auf dem Pi nicht setzen
    _ff_h, _ff_n = os.environ["HUBAUS_FF_SOLL"].split(":")
    FF_SOLL = (_ff_h, int(_ff_n))
WD_PREFIX = "1c129e21"
WD_PFAD = "/usr/local/sbin/prepper-sdr-wdhelper"
JOURNAL_PFLICHT_SDR = ["usbwache AN:", "hubAus"]
JOURNAL_VERBOTEN_SDR = ["uhubctl nur", "Stufe 0 authorized", "usbwache Start:"]

def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        return datetime.now(ZoneInfo("Europe/Berlin"))
    return datetime.now()


class Stop(Exception):
    pass


def _python_mit_flask(basis):
    cands = [sys.executable]
    ve = os.environ.get("VIRTUAL_ENV")
    if ve:
        cands.append(os.path.join(ve, "bin", "python"))
    for rel in (("venv", "bin", "python"), (".venv", "bin", "python"), ("venv", "bin", "python3")):
        cands.append(os.path.join(basis, *rel))
        cands.append(os.path.join(os.path.dirname(basis), *rel))
    cands += ["/workspace/feinschliff/venv/bin/python", "/home/fmg/prepper-dashboard/venv/bin/python"]
    seen = set()
    for py in cands:
        if not py or py in seen or not os.path.isfile(py):
            continue
        seen.add(py)
        try:
            r = subprocess.run([py, "-c", "import flask"], capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0:
            return py
    return None


def ersetze(text, alt, neu, name, n=1):
    c = text.count(alt)
    if c != n:
        raise Stop("STOP %s: Anker %d mal gefunden, erwartet %d" % (name, c, n))
    return text.replace(alt, neu)


def sichern(pfad, stempel):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, stempel)
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(p for p in os.listdir(ordner) if p.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten):
    st = os.stat(pfad) if os.path.exists(pfad) else None
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as handle:
        handle.write(daten)
        handle.flush()
        os.fsync(handle.fileno())
    if st is not None:
        shutil.copymode(pfad, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chown(pfad, st.st_uid, st.st_gid)
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError as exc:
            print("Hinweis: Besitzer/Modus %s nicht gesetzt (%s)" % (pfad, exc))


def _pyflakes_msgs(pfad):
    """Meldungen ohne Zeilennummern als Zaehler, oder None ohne pyflakes."""
    for cmd in (["pyflakes", pfad], ["python3", "-m", "pyflakes", pfad]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            continue
        err = (r.stderr or "") + (r.stdout or "")
        if "No module named" in err or "command not found" in err:
            continue
        out = {}
        for ln in err.splitlines():
            m = re.match(r"^.*?:\d+(?::\d+)?:? (.*)$", ln)
            k = m.group(1) if m else ln
            out[k] = out.get(k, 0) + 1
        return out
    return None


def pyflakes_vergleich(pfad_alt, pfad_neu):
    """True, wenn die neue Datei keine zusaetzliche pyflakes-Meldung hat (gegenueber der alten)."""
    a, n = _pyflakes_msgs(pfad_alt), _pyflakes_msgs(pfad_neu)
    if a is None or n is None:
        print("Hinweis: pyflakes nicht installiert, nur compile")
        return True
    neu = [k for k, c in n.items() if c > a.get(k, 0)]
    if neu:
        print("pyflakes %s: neue Meldungen:\n%s" % (os.path.basename(pfad_neu), "\n".join(neu[:20])))
        return False
    print("pyflakes %s: keine neue Meldung (alt %d, neu %d)" % (os.path.basename(pfad_neu), sum(a.values()), sum(n.values())))
    return True


def _unit_snap(dienst):
    snap = {"pid": "", "ts": "", "active": ""}
    try:
        r = subprocess.run(["systemctl", "show", dienst, "-p", "MainPID", "-p", "ActiveEnterTimestamp", "-p", "ActiveState"],
                           capture_output=True, text=True, timeout=8)
        for ln in (r.stdout or "").splitlines():
            if "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            if k == "MainPID":
                snap["pid"] = v.strip()
            elif k == "ActiveEnterTimestamp":
                snap["ts"] = v.strip()
            elif k == "ActiveState":
                snap["active"] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return snap


def _restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"]:
        if before.get("ts") and after.get("ts") and before["ts"] == after["ts"]:
            return False
    if after.get("active") in ("active", "activating", "reloading"):
        return True
    if not after.get("active") and not before.get("active") and rc == 0:
        return True
    return after.get("active") == "active"


def restart_dienst(dienst):
    before = _unit_snap(dienst)
    try:
        rc = subprocess.call(["systemctl", "restart", dienst])
    except OSError:
        rc = 127
    after = _unit_snap(dienst)
    if _restart_ok(rc, before, after):
        print("restart %s rc %s" % (dienst, rc))
        return 0
    try:
        rc2 = subprocess.call(["sudo", "systemctl", "restart", dienst])
    except OSError:
        rc2 = 127
    after = _unit_snap(dienst)
    if _restart_ok(rc2, before, after):
        print("restart %s rc %s (sudo)" % (dienst, rc2))
        return 0
    gesehen = rc2 if rc2 != 0 else rc
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return gesehen if gesehen != 0 else 1


URL = "http://127.0.0.1:5000"


def _get(pfad, timeout=6):
    ziel = tempfile.mktemp(prefix="apply-" + KENNUNG + "-")
    try:
        r = subprocess.run(["curl", "-sS", "-m", str(timeout), "-o", ziel, "-w", "%{http_code}", URL + pfad],
                           capture_output=True, text=True, timeout=timeout + 3)
        code = (r.stdout or "").strip() or "000"
        body = open(ziel, encoding="utf-8", errors="replace").read() if os.path.isfile(ziel) else ""
        return code, body
    except (OSError, subprocess.TimeoutExpired):
        return "000", ""
    finally:
        try:
            os.remove(ziel)
        except OSError:
            pass


def warte_200(pfade, timeout=45, pflicht=True):
    t0 = time.time()
    offen = list(pfade)
    seiten = {}
    while offen and time.time() - t0 < timeout:
        noch = []
        for p in offen:
            code, body = _get(p)
            if code == "200":
                print("GET %s -> 200 nach %.1f s" % (p, time.time() - t0))
                seiten[p] = body
            else:
                noch.append(p)
        offen = noch
        if offen:
            time.sleep(2)
    for p in offen:
        print("%s %s nicht 200 innerhalb %s s" % ("STOP" if pflicht else "Hinweis:", p, timeout))
    return (not offen), seiten


def echte_seriennummern(root):
    """Seriennummern aus den Konfigurations-/Statusdateien. Werte werden nie ausgegeben."""
    sns = set(FESTE_SN)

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
                elif re.fullmatch(r"[0-9A-Fa-f]{8,20}", ks) and any(c.isdigit() for c in ks) and isinstance(v, (dict, list)):
                    sns.add(ks)
                if re.fullmatch(r"stick[0-9]+", ks) and isinstance(v, (str, int)):
                    sns.add(str(v).strip())
                walk(v, d + 1)
        elif isinstance(o, list):
            for x in o[:200]:
                walk(x, d + 1)

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "sdr_wd.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as fh:
                walk(json.load(fh))
        except Exception:
            pass
    return sorted(s for s in sns if len(s) >= 6 and any(c.isdigit() for c in s) and re.fullmatch(r"[0-9A-Za-z]+", s))


def sn_treffer(text, sns):
    return sum(1 for s in sns if re.search(r"(?<![0-9A-Za-z])" + re.escape(s) + r"(?![0-9A-Za-z])", text, re.I))


def journal_zeilen(dienst, seit):
    r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "-o", "cat", "-n", "800"], capture_output=True, text=True, timeout=20)
    return (r.stdout or "").splitlines()

# ----------------------------------------------------------------- Paket

SDR_PATCHES = [('Kopfzeile', '# ===== usbwache: fehlender RTL-Stick in /sys > usbw_missing_s (60) -> Stufe 0 authorized 1-1.1, dann uhubctl nur -l 1-1 -p 1, dann prepper-sdr neu; max usbw_max_per_h (4)/h, sonst rot auf /system; Lage unberuehrt =====', '# ===== usbwache (hubAus): fehlender RTL-Stick in /sys > usbw_missing_s (60) -> nur Hinweis (kein authorized am Genesys 1-1.1, kein uhubctl, kein Neustart); sichtbarer haengender Stick: usb-reset nur dieses Sticks, max usbw_max_per_h (4)/h; Lage unberuehrt ====='), ('Helfer-Sperre', 'def _usbw_helper(args, timeout):\n    if not _USBW.get("live"):\n', 'def _usbw_helper(args, timeout):\n    if args and str(args[0]) in ("hub-cycle", "hub-port-auth"):\n        return 1, "Hub-Zyklus ist abgeschaltet (hubAus)"\n    if not _USBW.get("live"):\n'), ('Eingriff ohne Hub', 'def _usbw_intervene(base, d, now, cfg, missing, names):\n    """Ein Eingriff: Stufe 0, warten, bei Bedarf hub-cycle+Neustart. Zaehlt 1 gegen das Stundenlimit."""\n    label = ", ".join(names.get(s, "Stick") for s in missing) or "RTL-Stick"\n    if _usbw_capped(d, now, cfg):\n        d["rot"] = True\n        d["rot_why"] = "USB-Wache: %d Eingriffe in der letzten Stunde, naechster nach Ablauf der Stunde – Stick/Hub/Kabel pruefen" % cfg["usbw_max_per_h"]\n        if not d["events"] or d["events"][-1].get("act") != "limit":\n            _usbw_log(base, d, now, "limit", d["rot_why"], "rot", label)\n        return "limit"\n    d["acts"] = [t for t in (d.get("acts") or []) if now - t <= 3600] + [int(now)]\n    d["rot"] = False\n    d["rot_why"] = None\n    # Stufe 0: vorhandener Stick per usb-reset, sonst authorized am Genesys 1-1.1\n    seen = _usbw_scan()\n    did = []\n    for sn in missing:\n        if sn in seen:\n            rc, txt = _usbw_helper(["usb-reset", sn], 90)\n            did.append("usb-reset %s rc %d%s" % (names.get(sn, "Stick"), rc, (" (%s)" % txt[:60]) if rc else ""))\n        else:\n            rc, txt = _usbw_helper(["hub-port-auth"], 30)\n            did.append("Stufe 0 authorized 1-1.1 rc %d%s" % (rc, (" (%s)" % txt[:60]) if rc else ""))\n            break\n    _usbw_log(base, d, now, "nudge", ("%s fehlt seit %s · %s" % (label, _usbw_hm(d["missing_since"].get(missing[0], now), now), "; ".join(did)))[:200], "gelb", label)\n    _usbw_save(base, d, now)\n    time.sleep(USBW_WAIT_S)\n    now2 = time.time()\n    seen = _usbw_scan()\n    still = [s for s in missing if s not in seen]\n    if not still:\n        _usbw_log(base, d, now2, "back", "%s nach Stufe 0 wieder da" % label, "ok", label)\n        for s in missing:\n            d["missing_since"].pop(s, None)\n            d["last_seen"][s] = now2\n        return "nudge"\n    rc, txt = _usbw_helper(["hub-cycle"], 90)\n    if rc == 0 and "eigene Einheit" in txt:\n        # usbcycle: Zyklus + Neustart laufen in einer eigenen systemd-Einheit; das Ergebnis meldet die Wache nach dem Neustart\n        _usbw_log(base, d, now2, "cycle", "uhubctl nur -l 1-1 -p 1 (nicht USV/Airspy/Hub 2) + Neustart prepper-sdr in eigener systemd-Einheit gestartet, Ergebnis folgt nach dem Neustart", "gelb", label)\n    else:\n        _usbw_log(base, d, now2, "cycle", ("uhubctl nur -l 1-1 -p 1 (nicht USV/Airspy/Hub 2), dann prepper-sdr neu: rc %d %s" % (rc, txt))[:200], "gelb" if rc == 0 else "rot", label)\n    return "cycle"\n', 'def _usbw_intervene(base, d, now, cfg, missing, names):\n    """hubAus: kein Hub-Eingriff (kein authorized am Genesys 1-1.1, kein uhubctl, kein Neustart durch die Wache).\n    Fehlt ein Stick in /sys: nur ein Hinweis je Ausfall. Ist er noch sichtbar (haengt): usb-reset nur dieses einen Sticks (zaehlt gegen das Stundenlimit)."""\n    label = ", ".join(names.get(s, "Stick") for s in missing) or "RTL-Stick"\n    seen = _usbw_scan()\n    weg = [s for s in missing if s not in seen]\n    da = [s for s in missing if s in seen]\n    if weg:\n        since = max(float((d.get("missing_since") or {}).get(s) or now) for s in weg)\n        if not any(e.get("act") == "hint" and (e.get("t") or 0) >= since for e in (d.get("events") or [])):\n            lw = ", ".join(names.get(s, "Stick") for s in weg)\n            _usbw_log(base, d, now, "hint", ("%s fehlt seit %s - kein Hub-Neustart, Hub bleibt unberuehrt. Stick/Kabel pruefen" % (lw, _usbw_hm(since, now)))[:200], "gelb", lw)\n    if not da:\n        return "hint"\n    if _usbw_capped(d, now, cfg):\n        d["rot"] = True\n        d["rot_why"] = "USB-Wache: %d Eingriffe in der letzten Stunde, naechster nach Ablauf der Stunde – Stick/Hub/Kabel pruefen" % cfg["usbw_max_per_h"]\n        if not d["events"] or d["events"][-1].get("act") != "limit":\n            _usbw_log(base, d, now, "limit", d["rot_why"], "rot", label)\n        return "limit"\n    d["acts"] = [t for t in (d.get("acts") or []) if now - t <= 3600] + [int(now)]\n    d["rot"] = False\n    d["rot_why"] = None\n    did = []\n    for sn in da:\n        rc, txt = _usbw_helper(["usb-reset", sn], 90)\n        did.append("usb-reset %s rc %d%s" % (names.get(sn, "Stick"), rc, (" (%s)" % txt[:60]) if rc else ""))\n    dl = ", ".join(names.get(s, "Stick") for s in da)\n    _usbw_log(base, d, now, "nudge", ("%s haengt seit %s · %s" % (dl, _usbw_hm(d["missing_since"].get(da[0], now), now), "; ".join(did)))[:200], "gelb", dl)\n    _usbw_save(base, d, now)\n    time.sleep(USBW_WAIT_S)\n    now2 = time.time()\n    seen = _usbw_scan()\n    still = [s for s in da if s not in seen]\n    if not still:\n        _usbw_log(base, d, now2, "back", "%s nach usb-reset wieder da" % dl, "ok", dl)\n        for s in da:\n            d["missing_since"].pop(s, None)\n            d["last_seen"][s] = now2\n    return "nudge"'), ('Tick rot loeschen', '            return d\n        seen = _usbw_scan(root)\n        missing = []\n', '            return d\n        if d.get("rot") or d.get("rot_why"):\n            d["rot"] = False\n            d["rot_why"] = None\n        seen = _usbw_scan(root)\n        missing = []\n'), ('Startzeile', '"usbwache %s: fehlend %d s, max %d/h, nur Hub 1-1 Port 1 (nie USV/Airspy/Hub 2); Lage unberuehrt"', '"usbwache %s: fehlend %d s, max %d/h, hubAus (kein Hub-Zyklus, kein authorized 1-1.1; nur Hinweis und Einzelstick-Reset); Lage unberuehrt"'), ('selftest Eingriff', '        assert len(d["acts"]) == 1 and any(e["act"] == "nudge" for e in d["events"]), d\n', '        assert len(d["acts"]) == 0 and len([e for e in d["events"] if e["act"] == "hint"]) == 1 and not any(e["act"] in ("nudge", "cycle") for e in d["events"]), d\n        usbw_tick(tmp, t_act + 30, sysfs)\n        d = _usbw_state(tmp, t_act + 30)\n        assert len([e for e in d["events"] if e["act"] == "hint"]) == 1 and not d["acts"] and d["rot"] is False, d   # ein Hinweis je Ausfall, kein Hub-Eingriff\n'), ('selftest n_h', 'v["n_h"] == 1 and any("Stick 2" in r["txt"] for r in v["rows"])', 'v["n_h"] == 0 and any("Stick 2" in r["txt"] for r in v["rows"]) and any(e.get("act") == "hint" for e in v["events"]) and not v["rot"]'), ('selftest Ende', '        # Dry-run / nicht live: kein Helper\n        _USBW["live"] = False\n        os.environ.pop("USBW_FAKE", None)\n        rc, txt = _usbw_helper(["hub-cycle"], 5)\n        assert rc == 125 and "nichts ausgefuehrt" in txt\n        print("selftest usbwache ok (60 s, Stufe 0 dann Cycle nur als Fake, Limit 4/h, keine Seriennummer in der Ansicht, Lage unberuehrt)")\n', '        # hubAus: veraltetes rot (Stundenlimit abgelaufen) verschwindet, kein Hub-Aufruf, Einzelstick-Reset bleibt\n        d["acts"] = []\n        _USBW["d"] = d\n        usbw_tick(tmp, t_act + 3700, sysfs)\n        d = _usbw_state(tmp, t_act + 3700)\n        assert d["rot"] is False and not d["acts"], d\n        for hub in ("hub-cycle", "hub-port-auth"):\n            rc, txt = _usbw_helper([hub], 5)\n            assert rc == 1 and "abgeschaltet" in txt, (hub, rc, txt)\n        assert _usbw_helper(["usb-reset", "72055505"], 5)[0] == 0\n        mk("1-1.1.4.4", "0bda", "2838", "72055505")\n        d["missing_since"]["72055505"] = t_act\n        assert _usbw_intervene(tmp, d, t_act + 3800, usbw_cfg(tmp), ["72055505"], names) == "nudge" and len(d["acts"]) == 1\n        assert not any(e["act"] == "cycle" for e in d["events"]) and any(e["act"] == "back" for e in d["events"]), d["events"]\n        # Dry-run / nicht live: kein Helper\n        _USBW["live"] = False\n        os.environ.pop("USBW_FAKE", None)\n        rc, txt = _usbw_helper(["usb-reset", "72055505"], 5)\n        assert rc == 125 and "nichts ausgefuehrt" in txt\n        print("selftest usbwache ok (60 s, nur Hinweis ohne Hub-Eingriff, ein Hinweis je Ausfall, Einzelstick-Reset, Limit 4/h, hub-cycle/hub-port-auth gesperrt, keine Seriennummer in der Ansicht, Lage unberuehrt)")\n')]
MARKER_NEU = ("hubAus (kein Hub-Zyklus", "Hub-Zyklus ist abgeschaltet (hubAus)", 'def _usbw_intervene(base, d, now, cfg, missing, names):')


def schon_sdr(text):
    return all(m in text for m in MARKER_NEU) and 'rc, txt = _usbw_helper(["hub-cycle"], 90)' not in text and 'rc, txt = _usbw_helper(["hub-port-auth"], 30)' not in text


def patch_sdr(text):
    if schon_sdr(text):
        return text
    for name, alt, neu in SDR_PATCHES:
        text = ersetze(text, alt, neu, "prepper_sdr.py " + name)
    return text


def basis_pruefen(root):
    """-> {name: bytes}. Stop bei falscher Basis."""
    def lies(n):
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        return open(p, "rb").read()
    raw = {}
    for n, soll, vor in (("dashboard.py", DASH_SOLL, "haertungA3"), ("sdr_manager.py", SM_SOLL, "den fruehen Paketen"), ("flugfunk.py", FF_SOLL, "haertungA3")):
        b = lies(n)
        if stand(b) != soll:
            raise Stop("STOP Basis stimmt nicht: %s %s/%d ist nicht %s.../%d (Stand nach %s). Nichts veraendert." % (n, stand(b)[0][:16], len(b), soll[0][:8], soll[1], vor))
        raw[n] = b
    s = lies("prepper_sdr.py")
    ss = stand(s)
    if ss not in (SDR_START, SDR_ENDE):
        raise Stop("STOP Basis stimmt nicht: prepper_sdr.py %s/%d ist nicht %s.../%d (nach haertungA3) und nicht der Endstand. Nichts veraendert." % (ss[0][:16], ss[1], SDR_START[0][:8], SDR_START[1]))
    raw["prepper_sdr.py"] = s
    _anker_ok(s.decode("utf-8"))
    try:
        wd = open(WD_PFAD, "rb").read()
        wh = sha256(wd)
        print("wdhelper %s/%d (%s) - wird nicht angefasst" % (wh[:8], len(wd), "wie erwartet" if wh.startswith(WD_PREFIX) else "Hinweis: nicht 1c129e21"))
    except OSError:
        print("Hinweis: wdhelper nicht lesbar (%s) - wird nicht angefasst" % WD_PFAD)
    print("Basis ok: dashboard.py cba07a04, prepper_sdr.py %s (%s), sdr_manager.py 5a26efff, flugfunk.py 43a9ab58" % (
        ss[0][:16], "Stand nach haertungA3" if ss == SDR_START else "Endstand"))
    return raw


def _anker_ok(text):
    if schon_sdr(text):
        return True
    for titel, alt, neu in SDR_PATCHES:
        c = text.count(alt)
        if c != 1:
            raise Stop("STOP prepper_sdr.py: Anker '%s' %d mal gefunden, erwartet 1. Nichts veraendert." % (titel, c))
    return True


def berechne(root):
    raw = basis_pruefen(root)
    out = {"dashboard.py": None, "flugfunk.py": None}
    ts = raw["prepper_sdr.py"].decode("utf-8")
    ns = patch_sdr(ts).encode("utf-8")
    if stand(ns) != SDR_ENDE:
        raise Stop("STOP Ergebnis prepper_sdr.py %s/%d weicht vom erwarteten Endstand ab" % (stand(ns)[0][:16], len(ns)))
    out["prepper_sdr.py"] = None if ns == raw["prepper_sdr.py"] else ns
    return raw, out


# ----------------------------------------------------------------- Live-Pruefung
SEITEN_KERN = ["/", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk"]
SEITEN_MEHR = ["/energie", "/lokale-energie", "/speicher", "/luft", "/pegel", "/adsb", "/zuhause", "/mesh", "/mesh2", "/news",
               "/karte", "/medizin", "/meteor", "/dabhist"]
SEITEN_ALLE = SEITEN_KERN + SEITEN_MEHR
API_LESEN = ["/api/sdr/status", "/api/sdr/ui", "/api/sdr/wd", "/api/sdr/live", "/api/broadcast", "/api/t2/status", "/api/t4/status",
             "/api/sdr/usbw", "/api/snmask", "/api/aprs", "/api/funk433", "/api/sdr/activity", "/api/sdr/noise", "/api/uplink",
             "/api/inet_split", "/api/broadcast/events", "/api/pushover", "/api/flugfunk", "/api/lage_grund"]
API_KERN = ["/api/sdr/usbw", "/api/sdr/status", "/api/sdr/ui", "/api/sdr/wd", "/api/sdr/live",
            "/api/lage_grund", "/api/flugfunk", "/api/t4/status", "/api/snmask"]
API_WEICH = ["/api/funk433"]  # nach SDR-Neustart kann der 433-Empfaenger spaeter kommen; kein Rollback
FUNK_MARKER = ("flugfunkBox", "ffPush", "ffLive", "sdrui-css", "sdrui-data", "fuLage", "snm-js")

def _fehler_keys(zeilen):
    out = set()
    for ln in zeilen:
        if "Traceback" in ln or "FEHLER" in ln:
            out.add(re.sub(r"[0-9]+", "#", ln)[:48])
    return out

def journal_vorher():
    """FEHLER-/Traceback-Zeilen des laufenden Dienstes seit seinem Start (Vergleichsbasis). None, wenn der Start nicht im Journal zu sehen ist."""
    snap = _unit_snap(DIENST)
    for seit in (snap.get("ts") or "", "-3 days"):
        if not seit:
            continue
        try:
            r = subprocess.run(["journalctl", "-u", DIENST, "--since", seit, "-o", "cat", "-n", "6000"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            continue
        zeilen = (r.stdout or "").splitlines()
        if r.returncode == 0 and any("snMask aktiv:" in ln for ln in zeilen):
            return _fehler_keys(zeilen)
    return None

def vorher_stand():
    codes = {}
    marker = []
    for p in SEITEN_KERN + SEITEN_MEHR + API_LESEN:
        code, body = _get(p, 8)
        codes[p] = code
        if p == "/funk" and code == "200" and 'id="sbLoading"' not in body:
            marker = [m for m in FUNK_MARKER if m in body]
    nicht = [p for p in API_LESEN if codes.get(p) != "200"]
    if nicht:
        print("Vorher nicht 200 (nach dem Patch nur Hinweis, kein Rollback): %s" % ", ".join(nicht))
    lief = airband_laeuft()
    print("Vorher: rtl_airband %s" % ("laeuft" if lief else ("laeuft nicht" if lief == "" else "unbekannt")))
    return {"codes": codes, "funk_marker": marker, "fehler": journal_vorher(), "airband": lief}

def lage_check(timeout=None):
    """Die Lage gibt es weiter (/api/lage_grund) und der feinschliff4-Selbsttest im Dienst ist gruen. Unlesbar/noch nicht geladen -> Hinweis, kein Rollback."""
    timeout = timeout or int(os.environ.get("FS_LAGE_WAIT") or 120)
    t0 = time.time()
    g = None
    while time.time() - t0 < timeout:
        code, body = _get("/api/lage_grund", 10)
        if code == "200":
            try:
                g = json.loads(body)
            except ValueError:
                g = None
            if isinstance(g, dict) and isinstance(g.get("lage"), dict) and g["lage"].get("text") not in (None, "–"):
                break
        time.sleep(5)
    else:
        print("Hinweis: Lage nach %d s noch nicht geladen - bitte spaeter: curl -s %s/api/lage_grund | python3 -m json.tool" % (timeout, URL))
        return True
    lage = g["lage"]
    print("Lage: %s - %s" % (lage.get("text"), str(lage.get("reason") or "")[:100]))
    if not str(g.get("selftest") or "").startswith("feinschliff4 ok"):
        print("STOP feinschliff4-Selbsttest im Dienst: %s" % g.get("selftest"))
        return False
    return True

def _t4why_ok(body):
    """True, wenn die Lage-Seite serverseitig eine Alarm-Zeile mit Anker hat (oder den Platzhalter). Nie 'Status:'."""
    if not body:
        return False
    i = body.find('id="t4Why">')
    if i < 0:
        return False
    txt = body[i:i + 120]
    if "Status:" in txt:
        return False
    return "Alarm:" in txt

def warte_alarm(timeout=60, schon=None):
    """Mehrfach GET / bis zu timeout s. Akzeptiert 'Alarm:' oder 'Alarm: wird geprüft' an id=t4Why."""
    if schon and _t4why_ok(schon):
        print("GET / Alarm-Zeile schon im ersten 200-Lauf")
        return True, schon
    t0 = time.time()
    last = schon or ""
    while time.time() - t0 < timeout:
        code, body = _get("/", 20)
        if code == "200":
            last = body
            if _t4why_ok(body):
                print("GET / Alarm-Zeile ok nach %.1f s" % (time.time() - t0))
                return True, body
        time.sleep(2)
    print("STOP / ohne Alarm-Zeile (id=t4Why mit Alarm:, nicht Status:) innerhalb %s s" % timeout)
    return False, last

def warte_bereit(timeout=150):
    """Wartet auf das erste Voll-Update (sysBoot). Bis dahin liefert der Dienst bei manchen Seiten (/, /system, /umwelt, /energie, /speicher)
    mit 200 nur den Ladehinweis 'Dashboard startet' ohne Navigation - an diesem Zustand misst man kein Layout."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        code, body = _get("/api/sysboot/status", 8)
        if code == "200":
            try:
                st = json.loads(body)
            except ValueError:
                st = None
            if isinstance(st, dict) and st.get("loading") is False:
                print("Dashboard bereit nach %.0f s (erstes Voll-Update fertig)" % (time.time() - t0))
                return True
        elif code == "404":
            c2, b2 = _get("/", 15)
            if c2 == "200" and 'id="sbLoading"' not in b2:
                print("Dashboard bereit nach %.0f s" % (time.time() - t0))
                return True
        time.sleep(3)
    print("Hinweis: Dashboard nach %d s noch im Start (Ladehinweis) - Seiteninhalt wird nicht bewertet; spaeter pruefen: curl -s %s/api/sysboot/status" % (timeout, URL))
    return False

def airband_laeuft():
    try:
        r = subprocess.run(["pgrep", "-a", "rtl_airband"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode == 0 and (r.stdout or "").strip():
        return re.sub(r"[0-9]{8,}", "***", (r.stdout or "").strip().splitlines()[0])[:120]
    return ""


def warte_airband(timeout=45, vorher_lief=True):
    """rtl_airband muss nach dem Neustart von prepper-sdr wieder laufen. Lief er vorher nicht (z. B. Ausfall im Stundenfenster): nur Hinweis."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        zeile = airband_laeuft()
        if zeile:
            print("rtl_airband laeuft nach %.1f s: %s" % (time.time() - t0, zeile))
            return True
        time.sleep(2)
    if not vorher_lief:
        print("Hinweis: rtl_airband laeuft nach %s s nicht - lief auch vor dem Patch nicht (Hardware/USB), kein Rollback" % timeout)
        return True
    print("STOP rtl_airband laeuft nicht innerhalb %s s" % timeout)
    return False


def live_extra(seiten):
    body = seiten.get("/api/sdr/usbw")
    if body is None:
        print("STOP /api/sdr/usbw fehlt in der Live-Pruefung")
        return False
    try:
        d = json.loads(body)
    except ValueError:
        print("STOP /api/sdr/usbw kein JSON")
        return False
    if not isinstance(d, dict):
        print("STOP /api/sdr/usbw unerwartete Antwort")
        return False
    evs = [e for e in (d.get("events") or []) if isinstance(e, dict)]
    print("/api/sdr/usbw: 200, JSON ok, on=%s, rot=%s, Ereignisse %d" % (d.get("on"), d.get("rot"), len(evs)))
    print("usbwache seit hubAus: Eingriff nur als Hinweis oder Einzelstick-Reset, kein Hub-Zyklus (Journal geprueft)")
    return True


def pruefe_live(seit, vorher, root=BASIS):
    ok, seiten = warte_200(["/", "/pi", "/adsb"] + [p for p in API_KERN if p == "/api/sdr/usbw"], 45)
    if not ok:
        return False
    pflicht = [p for p in (SEITEN_ALLE + API_KERN) if p not in seiten]
    ok2, mehr = warte_200(pflicht, 60) if pflicht else (True, {})
    seiten.update(mehr)
    if not ok2:
        print("STOP eine Seite oder Kern-API antwortet nicht mit 200")
        ok = False
    weich = [p for p in API_WEICH if p not in seiten]
    if weich:
        ok3, mehr = warte_200(weich, 180, pflicht=False)
        seiten.update(mehr)
        if not ok3:
            print("Hinweis: %s nach 180 s nicht 200 (vermutlich 433-Empfaenger nach prepper-sdr-Neustart) - kein Rollback" % ", ".join(weich))
    rest = [p for p in API_LESEN if p not in seiten and p not in API_WEICH]
    muss = [p for p in rest if vorher.get("codes", {}).get(p) == "200"]
    nur_h = [p for p in rest if vorher.get("codes", {}).get(p) != "200"]
    if muss:
        ok4, mehr = warte_200(muss, 60)
        seiten.update(mehr)
        if not ok4:
            print("STOP eine vorher erreichbare API antwortet nicht mehr mit 200")
            ok = False
    if nur_h:
        ok5, mehr = warte_200(nur_h, 30, pflicht=False)
        seiten.update(mehr)
        if not ok5:
            print("Hinweis: APIs, die schon vor dem Patch nicht 200 waren, weiterhin nicht 200: %s - kein Rollback" % ", ".join(p for p in nur_h if p not in mehr))
    warte_bereit(int(os.environ.get("FS_BEREIT_WAIT") or 150))
    laed = set()
    for p in list(seiten):
        if 'id="sbLoading"' in seiten[p]:
            code, body = _get(p, 20)
            if code == "200":
                seiten[p] = body
            if 'id="sbLoading"' in seiten[p]:
                laed.add(p)
    if laed:
        print("Hinweis: noch Ladehinweis auf %s - Inhalt dort nicht bewertet" % ", ".join(sorted(laed)))
    sns = echte_seriennummern(root)
    gesamt = 0
    for p, body in seiten.items():
        t = sn_treffer(body, sns)
        gesamt += t
        if t:
            print("STOP %s enthaelt %d echte Seriennummer(n)" % (p, t))
            ok = False
    print("%d Seiten/Antworten geprueft (%d Seriennummern aus der Konfiguration), echte Seriennummern: %d" % (len(seiten), len(sns), gesamt))
    hinweise = []
    fm = [m for m in vorher.get("funk_marker", []) if "/funk" in seiten and "/funk" not in laed and m not in seiten["/funk"]]
    if fm:
        hinweise.append("/funk ohne %s gegenueber vorher" % ", ".join(fm))
    for p, marker in (("/", ("snm-js", "inet-split-js")), ("/pi", ("snm-js", "usbwBox", "pushoverBox")), ("/funk", ("snm-js",)),
                      ("/rundfunk", ("snm-js",)), ("/aprs", ("snm-js",))):
        if p in seiten and p not in laed:
            fehlt = [m for m in marker if m not in seiten[p]]
            if fehlt:
                hinweise.append("%s ohne %s" % (p, ", ".join(fehlt)))
    if "/" in seiten and "/" not in laed and not _t4why_ok(seiten["/"]):
        hinweise.append("/ ohne Alarm-Zeile (t4Why)")
    for p in ("/api/snmask", "/api/inet_split", "/api/t4/status", "/api/sdr/status", "/api/sdr/usbw"):
        if p in seiten:
            try:
                json.loads(seiten[p])
            except ValueError:
                hinweise.append("%s kein gueltiges JSON" % p)
    for h in hinweise:
        print("Hinweis: %s (Layout/Funktion anderer Pakete, kein Rollback-Grund)" % h)
    if not hinweise:
        print("Layout-Marker wie vorher (nur Hinweis-Pruefung)")
    try:
        ok = bool(live_extra(seiten)) and ok
    except Exception as exc:
        print("STOP Paket-Pruefung: %s: %s" % (type(exc).__name__, exc))
        ok = False
    if not warte_airband(45, vorher_lief=vorher.get("airband") is not False and vorher.get("airband") != ""):
        ok = False
    for dienst in (DIENST, DIENST_SDR):
        try:
            zeilen = journal_zeilen(dienst, seit)
            bad = [ln for ln in zeilen if "Traceback" in ln]
            if bad:
                print("STOP Journal %s enthaelt Traceback" % dienst)
                for ln in bad[:6]:
                    print(ln[:160])
                ok = False
            else:
                print("Journal %s ohne Traceback (%d Zeilen)" % (dienst, len(zeilen)))
            if dienst == DIENST:
                if vorher.get("fehler") is None:
                    print("Hinweis: Journal vor dem Neustart nicht lesbar - kein Vergleich neuer FEHLER-Zeilen")
                else:
                    neu_f = sorted(_fehler_keys(zeilen) - vorher["fehler"])
                    if neu_f:
                        print("STOP Journal hat neue FEHLER-/Traceback-Zeilen (nicht vor dem Neustart):")
                        for k in neu_f[:6]:
                            print("  " + k)
                        ok = False
                    else:
                        print("Journal: keine neuen FEHLER-Zeilen gegenueber vor dem Neustart (%d bekannte)" % len(vorher["fehler"]))
            if dienst == DIENST_SDR:
                try:
                    r2 = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "-o", "cat", "-n", "20000"], capture_output=True, text=True, timeout=40)
                    zeilen = (r2.stdout or "").splitlines() or zeilen
                except (OSError, subprocess.TimeoutExpired):
                    pass
                for pflicht in JOURNAL_PFLICHT_SDR:
                    if not any(pflicht in ln for ln in zeilen):
                        print("STOP Journal %s ohne Zeile '%s'" % (dienst, pflicht))
                        ok = False
                for kennung in JOURNAL_VERBOTEN_SDR:
                    if any(kennung in ln for ln in zeilen):
                        print("STOP Journal %s meldet '%s' (Hub-Eingriff?)" % (dienst, kennung))
                        ok = False
                if ok:
                    print("Journal %s: usbwache AN ... hubAus vorhanden, kein uhubctl/authorized 1-1.1" % dienst)
        except (OSError, subprocess.TimeoutExpired):
            print("STOP Journal %s unlesbar" % dienst)
            ok = False
    code, body = _get("/api/lage_grund", 10)
    if code == "200":
        try:
            print("Lage (Info): %s" % str((json.loads(body).get("lage") or {}).get("text")))
        except ValueError:
            pass
    return ok


def _rueckbau(geaendert, neustart):
    """geaendert: Liste (pfad, alt-bytes)."""
    try:
        for pfad, alt in geaendert:
            schreibe(pfad, alt)
            print("ZURUECKGESETZT %s sha256 %s" % (os.path.basename(pfad), stand(alt)[0]))
        if neustart:
            if restart_dienst(DIENST_SDR) == 0:
                warte_200(["/", "/pi"], 45)
    except Exception as exc:
        print("Rueckbau-Fehler: %s - bitte *.bak-%s-* zurueckkopieren" % (exc, KENNUNG))


def _usbw_selbsttest(basis, ts_neu):
    """Der Selbsttest der USB-Wache laeuft gegen den neuen Text in einer Kopie (kein Geraet, kein Dienst, nichts im Live-Ordner)."""
    py = _python_mit_flask(basis) or sys.executable
    tmp = tempfile.mkdtemp(prefix="hubaus-st-")
    try:
        for n in os.listdir(basis):
            if n.endswith(".py") and n not in ("dashboard.py", "prepper_sdr.py") and os.path.isfile(os.path.join(basis, n)):
                shutil.copy2(os.path.join(basis, n), os.path.join(tmp, n))
        with open(os.path.join(tmp, "prepper_sdr.py"), "wb") as fh:
            fh.write(ts_neu)
        env = dict(os.environ)
        for k in ("SDR_SYSFS_USB", "USBW_FAKE", "SDR_WD_HELPER"):
            env.pop(k, None)
        r = subprocess.run([py, "-c", "import prepper_sdr as m; print(m.selftest_usbwache())"], cwd=tmp, env=env,
                           capture_output=True, text=True, timeout=240)
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0 or "selftest usbwache ok" not in out:
            raise AssertionError("usbwache-Selbsttest: rc %d: %s" % (r.returncode, out.strip()[-400:]))
        return [ln for ln in out.splitlines() if ln.startswith("selftest usbwache ok")][0]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def selftest_extra(raw, neu, basis=BASIS):
    ts = neu["prepper_sdr.py"].decode("utf-8") if neu["prepper_sdr.py"] else raw["prepper_sdr.py"].decode("utf-8")
    i = ts.index("def _usbw_intervene(")
    j = ts.index("\nUSBW_CYC_FILE", i)
    fn = ts[i:j]
    assert '["hub' not in fn and "subprocess" not in fn, "Eingriff ruft noch Hub-Funktionen auf"
    assert '"usb-reset", sn' in fn and '"hint"' in fn
    a0 = ts.index("def selftest_usbwache(")
    prod = ts[:a0] + ts[ts.index("_usbw_orig_loop = ", a0):]
    aufrufe = re.findall(r'_usbw_helper\(\[([^\]]*)\]', prod)
    assert all(a.startswith('"usb-reset"') for a in aufrufe), "unerwarteter Helper-Aufruf: %s" % aufrufe
    assert 'return 1, "Hub-Zyklus ist abgeschaltet (hubAus)"' in ts
    # sdrWd nutzt nur Einzelstick-Reset und kein uhubctl
    wd = re.findall(r'_wd_helper\(\[([^\]]*)\]', ts)
    assert all(a.split(",")[0].strip('" ') in ("check", "usb-reset", "usb-reset-air", "reboot") for a in wd), wd
    print("selftest Text ok (Eingriff ohne Aufruf von hub-cycle/hub-port-auth, sdrWd nur usb-reset einzelner Sticks)")
    print(_usbw_selbsttest(basis, ts.encode("utf-8")))


def anwenden(root, dry, kein):
    raw, neu = berechne(root)
    aender = [(n, neu[n]) for n in ("prepper_sdr.py",) if neu[n] is not None]
    if not aender:
        print("schon angewandt (Endstand), nichts zu tun")
        return 0
    for n, data in aender:
        alt = raw[n]
        print("%s %d -> %d Bytes sha256 %s" % (n, len(alt), len(data), sha256(data)))
    print("Neustart: nur %s (dashboard.py, flugfunk.py, sdr_manager.py, wdhelper unveraendert)" % DIENST_SDR)
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart")
        return 0
    stempel = berlin_jetzt().strftime("%Y%m%dT%H%M%S")
    vorher = vorher_stand()
    seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
    geschrieben = []
    try:
        for n, data in aender:
            pfad = os.path.join(root, n)
            bak = sichern(pfad, stempel)
            print("Backup %s" % bak)
        for n, data in aender:
            pfad = os.path.join(root, n)
            compile(data, n, "exec")
            tmpc = tempfile.NamedTemporaryFile(prefix="hubaus-%s-" % n, suffix=".py", delete=False)
            try:
                tmpc.write(data)
                tmpc.close()
                if not pyflakes_vergleich(pfad, tmpc.name):
                    raise Stop("STOP pyflakes %s hat neue Meldungen" % n)
            finally:
                try:
                    os.remove(tmpc.name)
                except OSError:
                    pass
            schreibe(pfad, data)
            geschrieben.append((pfad, raw[n]))
            print("geschrieben %s sha256 %s bytes %d" % (n, stand(data)[0], len(data)))
    except Exception as exc:
        print("STOP Schreiben: %s" % exc)
        if geschrieben:
            _rueckbau(geschrieben, False)
        return 1
    if kein:
        print("kein Neustart (--kein-neustart)")
        print("ok, Dateien geschrieben, Dienste nicht neu gestartet")
        return 0
    rc_s = restart_dienst(DIENST_SDR)
    rc_d = 0
    if rc_s != 0:
        print("STOP Neustart fehlgeschlagen - Rollback")
        _rueckbau(geschrieben, True)
        return 1
    try:
        live_ok = pruefe_live(seit, vorher, root)
    except Exception as exc:
        print("STOP Live-Pruefung: %s: %s" % (type(exc).__name__, exc))
        live_ok = False
    if not live_ok:
        print("STOP Live-Pruefung fehlgeschlagen - Rollback")
        _rueckbau(geschrieben, True)
        return 1
    print("ok, Dienst: %s (neu gestartet), %s unveraendert" % (DIENST_SDR, DIENST))
    return 0


def selftest(basis=BASIS):
    try:
        assert _restart_ok(1, {"pid": "10", "ts": "A", "active": "active"}, {"pid": "11", "ts": "B", "active": "active"}) is False
        assert _restart_ok(0, {"pid": "10", "ts": "A", "active": "active"}, {"pid": "10", "ts": "A", "active": "active"}) is False
        assert _restart_ok(0, {"pid": "10", "ts": "A", "active": "active"}, {"pid": "11", "ts": "B", "active": "active"}) is True
        print("selftest Neustart-Check ok")
        raw = basis_pruefen(basis)
        ts = patch_sdr(raw["prepper_sdr.py"].decode("utf-8"))
        assert patch_sdr(ts) == ts, "prepper_sdr nicht idempotent"
        assert stand(ts.encode("utf-8")) == SDR_ENDE, "Endhash prepper_sdr %s" % stand(ts.encode("utf-8"))[0][:16]
        print("selftest prepper_sdr Endhash ok %s/%d" % (SDR_ENDE[0][:16], SDR_ENDE[1]))
        compile(ts, "prepper_sdr.py", "exec")
        print("selftest compile ok")
        neu = {"dashboard.py": None, "flugfunk.py": None, "prepper_sdr.py": ts.encode("utf-8")}
        selftest_extra(raw, neu, basis)
        td = raw["dashboard.py"].decode("utf-8")
        for name in ("snMask aktiv:", "def _psh_cfg_sauber", "def _fs4_t4_after", "usbwache Anzeige:"):
            assert name in td, "Erhaltenes fehlt: %s" % name
        print("selftest Paket ok")
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print("STOP selftest FEHLER: %s" % exc)
        return 1
    print("selftest gruen")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    args = parser.parse_args(argv)
    try:
        if args.selftest:
            return selftest(args.basis)
        return anwenden(args.basis, args.dry_run, args.kein_neustart)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler: %s: %s" % (type(exc).__name__, exc))
        return 9


if __name__ == "__main__":
    sys.exit(main())
