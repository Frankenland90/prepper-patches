#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sdrkill: prepper-sdr toetet sich selbst (Neustartschleife seit 01.12. 13:11) - Minimal-Diff.

Ursache: flugfunk.py icecast_sicher() -> _ice_aus(pids) macht os.kill(int(pid), 15) fuer jede PID aus flugfunk-icecast.pid.
Gibt es keine Live-Datei (datei == ""), schreibt icecast_sicher() die Datei mit tail_pid=0 und ffmpeg_pid=0. Beim naechsten
Aufruf (Datei/Relay passt nicht mehr) wird os.kill(0, SIGTERM) ausgefuehrt = SIGTERM an die EIGENE Prozessgruppe, also an
prepper-sdr selbst (manuell: 'Beendet', unter systemd: 'killed, signal=TERM' bzw. sauberes Ende durch den SIGTERM-Handler).
Die Pid-Datei bleibt auf der Platte, deshalb jeder Start danach nach ca. 1 s.

Aenderung:
1) flugfunk.py: _ice_aus() signalisiert nur noch PIDs, die > 1 sind, nicht die eigene PID/Eltern/Prozessgruppe, und die wirklich ein
   tail/ffmpeg bzw. unser Relay (python mit FLUGFUNK_PW_FILE) sind. _pid_lebt() lehnt PID <= 1 ab. _stop_proc() killt nie die eigene Prozessgruppe.
2) prepper_sdr.py: im Dienstlauf (run) werden os.kill/os.killpg nie auf PID <= 1, eigene PID, Eltern oder die eigene/elterliche
   Prozessgruppe ausgefuehrt (PermissionError + Journalzeile 'sdrKill: ... blockiert'). Journal beim Start: 'sdrKill aktiv:'.
   Nur im Dienstlauf, nicht im Dashboard-Prozess.
3) flugfunk.py _ice_stand(): Pid-Datei ohne Live-Datei hat nur 4 Felder ("relay 0 0 zeit") - bisher wurde die Zeit als Dateiname gelesen,
   dadurch passte der Stand nie und jeder Durchlauf rief _ice_aus() (Ausloeser). Jetzt: 4 Felder -> Datei leer, Zeit aus dem letzten Feld.
   Optional (nur wenn der Anker genau einmal passt).
Die Pid-Datei wird nicht geloescht und ist nach dem Fix harmlos.
Live-Pruefung zusaetzlich: 'Start dab' im Journal von prepper-sdr innerhalb von 300 s; fehlt es -> rc 3 OHNE Rollback
(der alte Stand toetet sich nachweislich selbst, ein Rueckbau wuerde nur die Neustartschleife zurueckbringen).

--nur-guard: nur die Sperre in prepper_sdr.py (flugfunk.py unveraendert), falls der Anker in flugfunk.py nicht passt.
Basis: prepper_sdr.py 09c24bae.../823506 (nach hubaus), dashboard.py cba07a04.../1478064, flugfunk.py 43a9ab58.../101414, sdr_manager.py 5a26efff.../288008.
Neustart nur prepper-sdr. Live: prepper-sdr bleibt >= 120 s active, MainPID gleich, NRestarts steigt nicht; Seiten/APIs 200 wie vorher
(Vorher-Messung), warte_bereit, Journal 'sdrKill aktiv:', kein Traceback, keine Seriennummern, Rollback bei Fehler."""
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

KENNUNG = "sdrkill"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
FESTE_SN = ()
VORGAENGER = "hubaus"
DASH_SOLL = ("cba07a04c120dc79f7b4dd0f34dadcfb81a548d7e1a048fe4895281929439d51", 1478064)
SDR_START = ("09c24bae6757d5007d59b791e8007f46b62b9854ddec9d6480eadad5d495068e", 823506)
SDR_ENDE = ("bdfdb0aae9d50df869e4e3764c8d0fd2f819a9737b23b826ffd9223980f13d43", 825411)
SM_SOLL = ("5a26efff608bf541a929fa775112d3593883a7423b6d9f6f29e61dc9b14db181", 288008)
FF_SOLL = ("43a9ab58fcadfec98d08eda160fa94d5599d456d93983288277fae93bd311fe5", 101414)
if os.environ.get("SDRKILL_FF_SOLL"):   # nur Sandbox-Test (Stand-in fuer flugfunk.py); auf dem Pi nicht setzen
    _ff_h, _ff_n = os.environ["SDRKILL_FF_SOLL"].split(":")
    FF_SOLL = (_ff_h, int(_ff_n))
STAB_SEK = int(os.environ.get("SDRKILL_STAB_SEK") or 125)   # Beobachtungszeit prepper-sdr active (>= 120 s)
NUR_GUARD = False
JOURNAL_PFLICHT_SDR = ["sdrKill aktiv:", ("usbwache AN:", "usbwache AUS:")]
DAB_SEK = int(os.environ.get("SDRKILL_DAB_SEK") or 300)   # so lange auf 'Start dab' im Journal warten
JOURNAL_VERBOTEN_SDR = ["Traceback"]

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

SDR_PATCHES = [('sdrKill Sperre', '\n\nif __name__ == "__main__":\n    a = sys.argv[1] if len(sys.argv) > 1 else "status"\n    if a == "run":\n', '\n\n# ===== sdrKill: der Dienst signalisiert nie sich selbst, seine Eltern, die eigene Prozessgruppe oder PID <= 1 =====\n# Ursache 01.12.: flugfunk._ice_aus() rief os.kill(0, SIGTERM) aus einer Pid-Datei mit 0-Eintraegen auf = SIGTERM an die eigene Prozessgruppe.\n# Diese Sperre gilt nur im Dienstlauf (run), nicht im Dashboard (das dieses Modul nur importiert).\n_SK = {"on": False, "n": 0, "t": 0.0}\n\n\ndef _sk_pgs():\n    out = {os.getpgrp()}\n    try:\n        out.add(os.getpgid(os.getppid()))\n    except OSError:\n        pass\n    return out\n\n\ndef _sk_bad_pid(pid):\n    try:\n        v = int(pid)\n    except (TypeError, ValueError):\n        return True\n    return v <= 1 or v in (os.getpid(), os.getppid(), os.getpgrp())\n\n\ndef _sk_bad_pg(pg):\n    try:\n        v = int(pg)\n    except (TypeError, ValueError):\n        return True\n    return v <= 1 or v in _sk_pgs()\n\n\ndef _sk_log(what, a):\n    _SK["n"] += 1\n    if time.time() - _SK["t"] > 60:\n        _SK["t"] = time.time()\n        print("sdrKill: %s(%s) blockiert (eigene PID/PGID/Eltern oder PID <= 1), Zaehler %d" % (what, a, _SK["n"]), flush=True)\n\n\ndef _sk_install():\n    if _SK["on"]:\n        return\n    ok_kill, ok_pg = os.kill, os.killpg\n\n    def kill(pid, sig):\n        if sig != 0 and _sk_bad_pid(pid):\n            _sk_log("kill", "%s,%s" % (pid, int(sig)))\n            raise PermissionError(1, "sdrKill: eigene PID/PGID/Eltern blockiert")\n        return ok_kill(pid, sig)\n\n    def killpg(pg, sig):\n        if sig != 0 and _sk_bad_pg(pg):\n            _sk_log("killpg", "%s,%s" % (pg, int(sig)))\n            raise PermissionError(1, "sdrKill: eigene Prozessgruppe blockiert")\n        return ok_pg(pg, sig)\n\n    os.kill, os.killpg = kill, killpg\n    _SK["on"] = True\n    print("sdrKill aktiv: kill/killpg nie auf eigene PID, Eltern, eigene Prozessgruppe oder PID <= 1", flush=True)\n\n\nif __name__ == "__main__":\n    a = sys.argv[1] if len(sys.argv) > 1 else "status"\n    if a == "run":\n        _sk_install()   # sdrKill: vor allen Faeden und vor flugfunk\n')]
FF_PATCHES = [('_pid_lebt', 'def _pid_lebt(pid):\n    try:\n        os.kill(int(pid), 0)', 'def _pid_lebt(pid):\n    try:\n        if int(pid) <= 1:\n            return False\n        os.kill(int(pid), 0)'), ('_ice_aus', 'def _ice_aus(pids):\n    for pid in pids:\n        try:\n            os.kill(int(pid), 15)\n        except OSError:\n            pass\n', 'def _ice_pid_ok(pid):\n    """sdrKill: nur echte Relay-/tail-/ffmpeg-Prozesse aus der Pid-Datei. Nie PID <= 1, die eigene PID, Eltern oder Prozessgruppe (kill(0, 15) traf die eigene Gruppe)."""\n    try:\n        pid = int(pid)\n        if pid <= 1 or pid in (os.getpid(), os.getppid(), os.getpgrp()):\n            return False\n        with open("/proc/%d/comm" % pid, encoding="utf-8", errors="replace") as handle:\n            comm = handle.read().strip()\n        if comm in ("tail", "ffmpeg"):\n            return True\n        if comm.startswith("python"):\n            with open("/proc/%d/cmdline" % pid, "rb") as handle:\n                return b"FLUGFUNK_PW_FILE" in handle.read()\n    except (OSError, ValueError):\n        return False\n    return False\n\n\ndef _ice_aus(pids):\n    for pid in pids:\n        if not _ice_pid_ok(pid):\n            continue\n        try:\n            os.kill(int(pid), 15)\n        except OSError:\n            pass\n'), ('_stop_proc', '            os.killpg(os.getpgid(proc.pid), 15)\n', '            pgid = os.getpgid(proc.pid)\n            if pgid <= 1 or pgid in (os.getpgrp(), os.getpid()):\n                raise OSError("eigen")\n            os.killpg(pgid, 15)\n')]
FF_OPT = [("_ice_stand 4 Felder",
           '        datei = teile[3] if len(teile) > 3 else ""\n        seit = float(teile[4]) if len(teile) > 4 else 0.0\n',
           '        datei = teile[3] if len(teile) > 4 else ""   # sdrKill: ohne Live-Datei hat die Pid-Datei nur 4 Felder\n        seit = float(teile[-1]) if len(teile) > 3 else 0.0\n')]
FF_OPT_MARKER = "# sdrKill: ohne Live-Datei hat die Pid-Datei nur 4 Felder"
SDR_MARKER = ("def _sk_install():", "_sk_install()   # sdrKill")
FF_MARKER = ("def _ice_pid_ok(pid):", "if not _ice_pid_ok(pid):", "pgid in (os.getpgrp(), os.getpid())")


def schon_sdr(text):
    return all(m in text for m in SDR_MARKER)


def schon_ff(text):
    return all(m in text for m in FF_MARKER)


def patch_sdr(text):
    if schon_sdr(text):
        return text
    for name, alt, neu in SDR_PATCHES:
        text = ersetze(text, alt, neu, "prepper_sdr.py " + name)
    return text


def ff_anker_ok(text):
    return all(text.count(alt) == 1 for _n, alt, _neu in FF_PATCHES)


def patch_ff(text):
    if not schon_ff(text):
        for name, alt, neu in FF_PATCHES:
            text = ersetze(text, alt, neu, "flugfunk.py " + name)
    for name, alt, neu in FF_OPT:
        if FF_OPT_MARKER not in text and text.count(alt) == 1:
            text = text.replace(alt, neu)
    return text


def basis_pruefen(root):
    """-> {name: bytes}. Stop bei falscher Basis."""
    def lies(n):
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        return open(p, "rb").read()
    raw = {}
    for n, soll, vor in (("dashboard.py", DASH_SOLL, "haertungA3"), ("sdr_manager.py", SM_SOLL, "den fruehen Paketen")):
        b = lies(n)
        if stand(b) != soll:
            raise Stop("STOP Basis stimmt nicht: %s %s/%d ist nicht %s.../%d (Stand nach %s). Nichts veraendert." % (n, stand(b)[0][:16], len(b), soll[0][:8], soll[1], vor))
        raw[n] = b
    s = lies("prepper_sdr.py")
    ss = stand(s)
    if ss not in (SDR_START, SDR_ENDE):
        raise Stop("STOP Basis stimmt nicht: prepper_sdr.py %s/%d ist nicht %s.../%d (nach hubaus) und nicht der Endstand. Nichts veraendert." % (ss[0][:16], ss[1], SDR_START[0][:8], SDR_START[1]))
    raw["prepper_sdr.py"] = s
    for titel, alt, neu in SDR_PATCHES:
        if not schon_sdr(s.decode("utf-8")) and s.decode("utf-8").count(alt) != 1:
            raise Stop("STOP prepper_sdr.py: Anker '%s' nicht genau einmal. Nichts veraendert." % titel)
    f = lies("flugfunk.py")
    fs = stand(f)
    ft = f.decode("utf-8")
    if fs != FF_SOLL and not schon_ff(ft) and not NUR_GUARD:
        raise Stop("STOP Basis stimmt nicht: flugfunk.py %s/%d ist nicht %s.../%d (nach haertungA3). Nichts veraendert." % (fs[0][:16], len(f), FF_SOLL[0][:8], FF_SOLL[1]))
    raw["flugfunk.py"] = f
    ff_info = "schon gepatcht" if schon_ff(ft) else ("Anker ok" if ff_anker_ok(ft) else "ANKER PASSEN NICHT")
    if NUR_GUARD:
        ff_info = "nicht angefasst (--nur-guard)"
    elif ff_info == "ANKER PASSEN NICHT":
        print("Hinweis: flugfunk.py hat die erwarteten Anker nicht - nur die Sperre in prepper_sdr.py wird angewandt (wie --nur-guard); /funk-Icecast-Pid-Datei bleibt ohne Folgen")
    print("Basis ok: dashboard.py cba07a04, prepper_sdr.py %s (%s), sdr_manager.py 5a26efff, flugfunk.py %s/%d (%s)" % (
        ss[0][:16], "Stand nach hubaus" if ss == SDR_START else "Endstand", fs[0][:16], len(f), ff_info))
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    out = {"dashboard.py": None}
    ts = raw["prepper_sdr.py"].decode("utf-8")
    ns = patch_sdr(ts).encode("utf-8")
    if stand(ns) != SDR_ENDE:
        raise Stop("STOP Ergebnis prepper_sdr.py %s/%d weicht vom erwarteten Endstand ab" % (stand(ns)[0][:16], len(ns)))
    out["prepper_sdr.py"] = None if ns == raw["prepper_sdr.py"] else ns
    tf = raw["flugfunk.py"].decode("utf-8")
    if NUR_GUARD or (not schon_ff(tf) and not ff_anker_ok(tf)):
        out["flugfunk.py"] = None
    else:
        nf = patch_ff(tf).encode("utf-8")
        if not schon_ff(nf.decode("utf-8")):
            raise Stop("STOP flugfunk.py nach dem Patch ohne alle neuen Marker")
        out["flugfunk.py"] = None if nf == raw["flugfunk.py"] else nf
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


def _unit_props(dienst):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst, "-p", "ActiveState", "-p", "SubState", "-p", "NRestarts", "-p", "MainPID"],
                           capture_output=True, text=True, timeout=8)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


_STAB = {}


def stabil_pruefen(sek=None):
    """prepper-sdr bleibt >= sek s active, MainPID gleich, NRestarts steigt nicht (Basis: direkt nach dem Neustart)."""
    sek = STAB_SEK if sek is None else sek
    b = _STAB.get("basis") or _unit_props(DIENST_SDR)
    nr0 = b.get("NRestarts")
    pid0 = b.get("MainPID")
    t0 = time.time()
    last = b
    while time.time() - t0 < sek:
        time.sleep(5)
        p = _unit_props(DIENST_SDR)
        last = p
        st = p.get("ActiveState")
        if st in ("failed", "inactive", "deactivating"):
            print("STOP %s nicht mehr active nach %.0f s (ActiveState %s)" % (DIENST_SDR, time.time() - t0, st))
            return False
        if nr0 not in (None, "") and p.get("NRestarts") not in (None, "") and int(p["NRestarts"]) > int(nr0):
            print("STOP %s NRestarts %s -> %s nach %.0f s (Neustartschleife)" % (DIENST_SDR, nr0, p["NRestarts"], time.time() - t0))
            return False
        if pid0 not in (None, "", "0") and p.get("MainPID") not in (None, "", "0") and p["MainPID"] != pid0:
            print("STOP %s MainPID %s -> %s nach %.0f s (Neustart)" % (DIENST_SDR, pid0, p["MainPID"], time.time() - t0))
            return False
    if last.get("ActiveState") != "active":
        print("STOP %s nach %d s nicht active (ActiveState %s)" % (DIENST_SDR, sek, last.get("ActiveState")))
        return False
    print("%s %d s active, MainPID unveraendert, NRestarts %s unveraendert" % (DIENST_SDR, sek, nr0 if nr0 not in (None, "") else "(nicht lesbar)"))
    return True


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
    print("/api/sdr/usbw: 200, JSON ok, on=%s, rot=%s" % (d.get("on"), d.get("rot")))
    return True


def pruefe_live(seit, vorher, root=BASIS):
    if not stabil_pruefen():
        return False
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
                    alts = pflicht if isinstance(pflicht, tuple) else (pflicht,)
                    if not any(a in ln for a in alts for ln in zeilen):
                        print("STOP Journal %s ohne Zeile '%s'" % (dienst, " / ".join(alts)))
                        ok = False
                blk = [ln for ln in zeilen if "sdrKill:" in ln and "blockiert" in ln]
                if blk:
                    print("Hinweis: sdrKill hat %d Signal(e) auf eigene PID/Gruppe blockiert (Ursache lief noch): %s" % (len(blk), blk[0][:160]))
                if ok:
                    print("Journal %s: sdrKill aktiv vorhanden" % dienst)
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


def warte_dab(seit, sek=None):
    """Nach dem Fix muss der Planer wieder DAB starten: 'Start dab' im Journal von prepper-sdr seit dem Neustart."""
    sek = DAB_SEK if sek is None else sek
    t0 = time.time()
    while True:
        try:
            r = subprocess.run(["journalctl", "-u", DIENST_SDR, "--since", seit, "-o", "cat", "-n", "20000"], capture_output=True, text=True, timeout=40)
            z = [ln for ln in (r.stdout or "").splitlines() if "Start dab" in ln]
        except (OSError, subprocess.TimeoutExpired):
            z = []
        if z:
            print("Journal %s: 'Start dab' nach %.0f s (%d Zeile(n)), DAB-Planer laeuft wieder" % (DIENST_SDR, time.time() - t0, len(z)))
            return True
        if time.time() - t0 > sek:
            print("STOP Journal %s: kein 'Start dab' in %d s seit dem Neustart" % (DIENST_SDR, sek))
            return False
        time.sleep(10)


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


def _py_test(code, basis, dateien, timeout=60):
    """Testcode in einer eigenen Sitzung (setsid) und Kopie - ein Fehler beendet nur den Testprozess."""
    py = _python_mit_flask(basis) or sys.executable
    tmp = tempfile.mkdtemp(prefix="sdrkill-st-")
    try:
        for n in os.listdir(basis):
            if n.endswith(".py") and n not in ("dashboard.py", "prepper_sdr.py", "flugfunk.py") and os.path.isfile(os.path.join(basis, n)):
                shutil.copy2(os.path.join(basis, n), os.path.join(tmp, n))
        for n, data in dateien.items():
            with open(os.path.join(tmp, n), "wb") as fh:
                fh.write(data)
        env = dict(os.environ)
        for k in ("SDR_SYSFS_USB", "USBW_FAKE", "SDR_WD_HELPER", "NOTIFY_SOCKET"):
            env.pop(k, None)
        r = subprocess.run([py, "-c", code], cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout, start_new_session=True)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


TEST_GUARD = """
import os, signal, subprocess, sys, time
import prepper_sdr as m
m._sk_install()
print("pid", os.getpid(), "pgrp", os.getpgrp(), flush=True)
for f, a in ((os.kill, (0, 15)), (os.kill, (os.getpid(), 15)), (os.kill, (os.getppid(), 15)), (os.kill, (1, 15)), (os.kill, (-1, 15)),
             (os.killpg, (os.getpgrp(), 15)), (os.killpg, (0, 15))):
    try:
        f(*a)
    except PermissionError:
        continue
    print("FEHLT Sperre", f.__name__, a); sys.exit(3)
ch = subprocess.Popen(["sleep", "30"], start_new_session=True)
os.killpg(ch.pid, 15); ch.wait(timeout=5)
ch2 = subprocess.Popen(["sleep", "30"]); os.kill(ch2.pid, 15); ch2.wait(timeout=5)
os.kill(os.getpid(), 0)
print("sdrKill Sperre ok (eigene PID/Eltern/Gruppe/PID<=1 blockiert, Kinder wie bisher beendbar)")
"""

TEST_FF = """
import os, sys, time, importlib.util
spec = importlib.util.spec_from_file_location("flugfunk", "flugfunk.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
base = os.path.join(os.getcwd(), "ffbase"); os.makedirs(base, exist_ok=True)
open(os.path.join(base, "icecast-flugfunk.pw"), "w").write("x\\n")
calls = []
real_kill = os.kill
def rec(pid, sig):
    calls.append((pid, sig))
    if sig != 0 and (pid <= 1 or pid in (os.getpid(), os.getppid(), os.getpgrp())):
        print("FEHLER kill(%s,%s) trifft sich selbst" % (pid, sig)); sys.exit(3)
    return real_kill(pid, sig)
os.kill = rec
m._port_auf = lambda h, p: True
m.live_mp3 = lambda b: ""
class _P:
    pid = 424242
    stdout = None
m.subprocess.Popen = lambda *a, **k: _P()
m.shutil.which = lambda n: "/usr/bin/" + n
open(os.path.join(base, "flugfunk-icecast.pid"), "w").write("999999 0 0  %.0f\\n" % time.time())
for i in range(3):
    m.icecast_sicher(base)
    open(os.path.join(base, "flugfunk-icecast.pid"), "w").write("%s 0 0  %.0f\\n" % (i + 424242, time.time()))
assert not [c for c in calls if c[1] != 0 and (c[0] <= 1)], calls
assert m._ice_pid_ok(0) is False and m._ice_pid_ok(1) is False and m._ice_pid_ok(os.getpid()) is False and m._ice_pid_ok(os.getppid()) is False
assert m._pid_lebt(0) is False and m._pid_lebt(-1) is False
if "sdrKill: ohne Live-Datei" in open("flugfunk.py", encoding="utf-8").read():
    open(os.path.join(base, "flugfunk-icecast.pid"), "w").write("123 0 0  1700000000\\n")
    assert m._ice_stand(base) == ([123, 0, 0], "", 1700000000.0), m._ice_stand(base)
    open(os.path.join(base, "flugfunk-icecast.pid"), "w").write("123 4 5 /x/a.mp3 1700000000\\n")
    assert m._ice_stand(base) == ([123, 4, 5], "/x/a.mp3", 1700000000.0), m._ice_stand(base)
    print("flugfunk _ice_stand 4/5 Felder ok", flush=True)
print("flugfunk Pid-Datei mit 0-Eintraegen ok (kein kill(0/1/eigene PID), Relay-Pruefung)")
"""


def selftest_extra(raw, neu, basis=BASIS):
    ts = neu["prepper_sdr.py"].decode("utf-8") if neu.get("prepper_sdr.py") else raw["prepper_sdr.py"].decode("utf-8")
    tf = neu["flugfunk.py"].decode("utf-8") if neu.get("flugfunk.py") else raw["flugfunk.py"].decode("utf-8")
    assert "_sk_install()   # sdrKill" in ts and ts.index("def _sk_install") < ts.index('if __name__ == "__main__":')
    # Sperre nur im Dienstlauf: nicht beim Import (das Dashboard importiert prepper_sdr)
    j = ts.index('if __name__ == "__main__":')
    assert ts.count("_sk_install()") == 2 and ts.index("_sk_install()   # sdrKill") > j
    rc, out = _py_test(TEST_GUARD, basis, {"prepper_sdr.py": ts.encode("utf-8"), "flugfunk.py": tf.encode("utf-8")})
    if rc != 0 or "sdrKill Sperre ok" not in out:
        raise AssertionError("sdrKill-Sperre rc %d: %s" % (rc, out.strip()[-500:]))
    print([ln for ln in out.splitlines() if ln.startswith("sdrKill Sperre ok")][0])
    if schon_ff(tf):
        rc, out = _py_test(TEST_FF, basis, {"prepper_sdr.py": ts.encode("utf-8"), "flugfunk.py": tf.encode("utf-8")})
        if rc != 0 or "flugfunk Pid-Datei" not in out:
            raise AssertionError("flugfunk-Test rc %d: %s" % (rc, out.strip()[-500:]))
        for ln in out.splitlines():
            if ln.startswith("flugfunk "):
                print(ln)
    else:
        print("selftest flugfunk: nicht gepatcht (--nur-guard oder Anker passen nicht) - nur Sperre geprueft")


def anwenden(root, dry, kein):
    raw, neu = berechne(root)
    aender = [(n, neu[n]) for n in ("prepper_sdr.py", "flugfunk.py") if neu.get(n) is not None]
    if not aender:
        print("schon angewandt (Endstand), nichts zu tun")
        return 0
    for n, data in aender:
        alt = raw[n]
        print("%s %d -> %d Bytes sha256 %s" % (n, len(alt), len(data), sha256(data)))
    print("Neustart: nur %s (dashboard.py, sdr_manager.py, wdhelper unveraendert)" % DIENST_SDR)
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
            tmpc = tempfile.NamedTemporaryFile(prefix="sdrkill-%s-" % n, suffix=".py", delete=False)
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
    nr_vor = _unit_props(DIENST_SDR).get("NRestarts")
    print("Vorher: %s NRestarts %s" % (DIENST_SDR, nr_vor if nr_vor not in (None, "") else "(nicht lesbar)"))
    rc_s = restart_dienst(DIENST_SDR)
    rc_d = 0
    _STAB["basis"] = _unit_props(DIENST_SDR)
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
    if not warte_dab(seit):
        p = _unit_props(DIENST_SDR)
        print("%s: ActiveState %s, NRestarts %s" % (DIENST_SDR, p.get("ActiveState"), p.get("NRestarts")))
        print("KEIN Rollback: der alte Stand toetet sich nachweislich selbst (kill(0, SIGTERM)); der Fix bleibt, DAB-Start bitte separat pruefen")
        return 3
    print("ok, Dienst: %s (neu gestartet, stabil, DAB laeuft), %s unveraendert" % (DIENST_SDR, DIENST))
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
        tf0 = raw["flugfunk.py"].decode("utf-8")
        if not NUR_GUARD and (schon_ff(tf0) or ff_anker_ok(tf0)):
            tf = patch_ff(tf0)
            assert patch_ff(tf) == tf, "flugfunk nicht idempotent"
            compile(tf, "flugfunk.py", "exec")
            print("selftest flugfunk Endstand sha256 %s bytes %d (Live-Endhash, kein fester Soll-Hash)" % stand(tf.encode("utf-8")))
        else:
            tf = tf0
        print("selftest compile ok")
        neu = {"dashboard.py": None, "flugfunk.py": tf.encode("utf-8") if tf != tf0 or schon_ff(tf0) else None, "prepper_sdr.py": ts.encode("utf-8")}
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
    parser.add_argument("--nur-guard", action="store_true", help="nur die Sperre in prepper_sdr.py, flugfunk.py unveraendert")
    parser.add_argument("--basis", default=BASIS)
    args = parser.parse_args(argv)
    global NUR_GUARD
    NUR_GUARD = bool(args.nur_guard)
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
