#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-stabil2 (Nachfolger von apply-stabil1, das am Drop-in-Konflikt sauber gestoppt hat): Stabilitaet prepper-sdr / Dashboard - Minimal-Diff, 5 Aenderungen aus der Fundliste (Stufe 1+2).

1) Hub-Eingriff dauerhaft aus: usbwache blockt hub-cycle/hub-port-auth schon (hubAus, unbedingt, kein Schalter). Neu: dieselbe Sperre
   auch in _wd_helper() (sdrWd), damit kein zweiter Weg zum Hub 1-1.1 bleibt. usb-reset je Einzelstick bleibt wie bisher. Eaton-USV
   (1-1 Port 3), Airspy (Port 4) und USB3-Hub 2 werden nicht angefasst (kein uhubctl-Aufruf im Code).
2) prepper-sdr: Beenden ohne systemd-Stopp (Selbst-Signal) -> Exitcode 1 statt 0 (sdrExit; Stopp durch systemd/systemctl bleibt Exit 0,
   Fatal/Traceback war schon Exit 1). systemd-Drop-in zzz-stabil1.conf (sortiert NACH dem vorhandenen zz-sdrhalt.conf, das unveraendert
   bleibt): Restart=on-failure, StartLimitIntervalSec=600, StartLimitBurst=20; RestartSec=20 s und WatchdogSec=300 aus zz-sdrhalt.conf bleiben
   (on-failure startet auch nach Watchdog-Timeout neu). Ein altes stabil.conf aus einem Teillauf wird nur entfernt, wenn es exakt unser alter Inhalt ist. Pushover: ab >10 Neustarts in 10 min oder >= 15 min nicht active genau EINE Meldung je Ausfall
   (Prio 0, eigener Merker in pushover_dauer.json, kein Mesh); die normale Sperre der Meldung 'Dienst ausgefallen' bleibt unveraendert.
3) archive_store.py: sorted(... key=lambda x: x[0]) (2 Stellen) - kein TypeError mehr bei gleichem Zeitstempel (freq_hist/ping_hist).
4) dashboard.py api_backup: TimeoutExpired/OSError -> JSON {"ok": false, "msg": ...} statt HTTP 500.
5) dashboard.py: _sw_parse war in dashboard.py nicht definiert (nur in tiles_sources.py) -> lokale Definition _pp_sw_parse (import
   von tiles_sources waere nicht sicher: das Modul braucht beim Import 'app').
Nicht angefasst: Mesh, Firewall, Shutdown/Reboot, Pakete, flugfunk.py, config.py, wdhelper (/usr/local/sbin).
Neustart: prepper-sdr (prepper_sdr.py), danach Drop-in + daemon-reload (kein Neustart noetig), danach prepper-dashboard
(dashboard.py, archive_store.py). Reihenfolge ist Absicht: erst laeuft der neue Code (Exit 1), dann erst gilt Restart=on-failure.
Messung vorher/nachher: Seiten + APIs HTTP 200, prepper-sdr >= 120 s active ohne NRestarts, Journal ohne Traceback, Lage unveraendert.
Rollback: Fehler in Stufe 1 -> prepper_sdr.py zurueck; Fehler im Drop-in -> Drop-in weg; Fehler im Dashboard -> dashboard.py +
archive_store.py zurueck. Nie Drop-in aktiv mit altem prepper_sdr.py (alter Code beendet sich bei Selbst-Signal mit 0 und bliebe dann aus).
Optionen: --selftest --dry-run --kein-neustart --basis --systemd-dir."""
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
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "stabil2"
BASIS = "/home/fmg/prepper-dashboard"
SYSTEMD_DIR = "/etc/systemd/system"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
URL = os.environ.get("STABIL1_URL") or "http://127.0.0.1:5000"
FESTE_SN = ()
STAB_SEK = int(os.environ.get("STABIL1_STAB_SEK") or 125)

# Basis (Stand im Paket vom 01.12. 23:48) -> Endstand
SDR = "prepper_sdr.py"
DASH = "dashboard.py"
ARCH = "archive_store.py"
START = {
    SDR: ("bdfdb0aae9d50df869e4e3764c8d0fd2f819a9737b23b826ffd9223980f13d43", 825411),
    DASH: ("cba07a04c120dc79f7b4dd0f34dadcfb81a548d7e1a048fe4895281929439d51", 1478064),
    ARCH: ("dd9c88123705c2e4ff8516cd8899987a643b8700ec541bb58815788f0b976411", 35966),
}
ENDE = {
    SDR: ("a96bf095cf47689d07af2c4dc08b8be5075e9fabead7a0834287c53dce42b23e", 826780),
    DASH: ("701aa82feecbfa2cf97fe92b35dcd58ca89bab964f4646da66e36f278a8351db", 1483438),
    ARCH: ("f30c2b6f2e44415d1b8de55c4f4f7afc6470a9cbfc68112afe6d079a10f96b7d", 36064),
}

DROPIN_NAME = "zzz-stabil1.conf"
ALT_DROPIN_NAME = "stabil.conf"   # apply-stabil1 (nie geschrieben, nur Teillauf-Altlast)
ALT_DROPIN_TEXT = (
    "# apply-stabil1: Neustart nur bei Fehler, Start-Limit gegen Dauerschleifen (Neustart-Pause bleibt wie in der Einheit)\n"
    "[Unit]\n"
    "StartLimitIntervalSec=600\n"
    "StartLimitBurst=20\n"
    "\n"
    "[Service]\n"
    "Restart=on-failure\n"
)
ERWARTET = {"Restart": "on-failure", "StartLimitBurst": "20", "StartLimitIntervalUSec": "10min", "RestartUSec": "20s", "WatchdogUSec": "5min"}
DROPIN_TEXT = (
    "# apply-stabil2: Neustart nur bei Fehler (auch Watchdog-Timeout), Start-Limit gegen Dauerschleifen; sortiert nach zz-sdrhalt.conf, die Neustart-Pause und Watchdog setzt\n"
    "[Unit]\n"
    "StartLimitIntervalSec=600\n"
    "StartLimitBurst=20\n"
    "\n"
    "[Service]\n"
    "Restart=on-failure\n"
)

# ---------------------------------------------------------------- Patches (alt, neu, Anzahl)

SDR_PATCHES = [
    ("_wd_helper Hub-Sperre",
     '    """Root-Hilfsprogramm aufrufen (als root direkt, sonst sudo -n nur fuer genau dieses Programm). -> (rc, Text)"""\n'
     '    if args and str(args[0]) == "reboot":\n'
     '        return 1, "Pi-Neustart ist abgeschaltet"\n',
     '    """Root-Hilfsprogramm aufrufen (als root direkt, sonst sudo -n nur fuer genau dieses Programm). -> (rc, Text)"""\n'
     '    if args and str(args[0]) == "reboot":\n'
     '        return 1, "Pi-Neustart ist abgeschaltet"\n'
     '    if args and str(args[0]) in ("hub-cycle", "hub-port-auth"):   # stabil1: Hub 1-1.1 nie anfassen (wie usbwache hubAus)\n'
     '        return 1, "Hub-Zyklus ist abgeschaltet (hubAus)"\n'),
    ("sdrExit Funktion",
     '\nif __name__ == "__main__":\n    a = sys.argv[1] if len(sys.argv) > 1 else "status"\n',
     '''

# ===== sdrExit (stabil1): Beenden ohne systemd-Stopp (Selbst-Signal) = Exitcode 1, damit Restart=on-failure neu startet =====
# Ursache 01.12.: SIGTERM an die eigene Prozessgruppe -> sauberes Ende mit Exit 0 -> "Deactivated successfully", Neustart alle 21 s
# ohne Fehlerstatus. Stopp durch systemd/systemctl (ActiveState deactivating) und Lauf ausserhalb von systemd bleiben Exit 0.
def _sdrx_code(unit="prepper-sdr", run=None, env=None):
    env = os.environ if env is None else env
    if not env.get("INVOCATION_ID"):
        return 0
    run = run or subprocess.run
    try:
        r = run(["systemctl", "show", unit, "-p", "ActiveState", "--value"], capture_output=True, text=True, timeout=3)
        st = (r.stdout or "").strip()
    except Exception:
        st = "?"
    if st in ("deactivating", "inactive", "failed"):
        return 0
    print("sdrExit: Beenden ohne systemd-Stopp (ActiveState=%s) -> Exitcode 1, systemd startet neu" % (st or "?"), flush=True)
    return 1
# ===== /sdrExit =====

if __name__ == "__main__":
    a = sys.argv[1] if len(sys.argv) > 1 else "status"
'''),
    ("sdrExit Start-Meldung",
     '        _sk_install()   # sdrKill: vor allen Faeden und vor flugfunk\n',
     '        _sk_install()   # sdrKill: vor allen Faeden und vor flugfunk\n'
     '        print("sdrExit aktiv: Beenden ohne systemd-Stopp = Exitcode 1 (Restart=on-failure), systemd-Stopp = 0", flush=True)\n'),
    ("sdrExit Aufruf",
     '                _SQLB_W.flush_exit()   # sqlC: beim Beenden JSON immer aktuell\n    elif a == "selftest":\n',
     '                _SQLB_W.flush_exit()   # sqlC: beim Beenden JSON immer aktuell\n'
     '        sys.exit(_sdrx_code())   # sdrExit (stabil1)\n'
     '    elif a == "selftest":\n'),
]
SDR_MARKER = ("def _sdrx_code(", "sys.exit(_sdrx_code())", "# ===== /sdrExit =====", '"hub-cycle", "hub-port-auth"):   # stabil1')

ARCH_PATCHES = [
    ("sorted last",
     "new = sorted((t, v) for t, v in pts if t > last)\n",
     "new = sorted(((t, v) for t, v in pts if t > last), key=lambda x: x[0])   # stabil1: gleiche Zeit nie dict < dict\n"),
    ("sorted last+30",
     "new = sorted((t, v) for t, v in pts if t > last + 30)\n",
     "new = sorted(((t, v) for t, v in pts if t > last + 30), key=lambda x: x[0])   # stabil1\n"),
]
ARCH_MARKER = ("key=lambda x: x[0])   # stabil1: gleiche Zeit", "key=lambda x: x[0])   # stabil1\n")

DASH_PP_BLOCK = '''def _pp_sw_parse(s):
    """stabil1: lokale Kopie von tiles_sources._sw_parse (in dashboard.py war _sw_parse nicht definiert)."""
    import datetime as _ppd
    if isinstance(s, (int, float)) and not isinstance(s, bool):
        return float(s) / 1000.0 if s > 1e12 else (float(s) if s > 1e9 else None)
    if isinstance(s, _ppd.datetime):
        return s.timestamp()
    if not isinstance(s, str):
        return None
    s = s.strip()
    for f in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _ppd.datetime.strptime(s[:19], f).timestamp()
        except Exception:
            pass
    try:
        hh, mm = s[:5].split(":")
        t = _ppd.datetime.now().replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if t > _ppd.datetime.now() + _ppd.timedelta(minutes=5):
            t -= _ppd.timedelta(days=1)
        return t.timestamp()
    except Exception:
        return None


'''

DASH_SB_BLOCK = '''# ===== stabil1: Dauerausfall prepper-sdr -> genau eine Pushover-Meldung je Ausfall (normale Sperre unveraendert, Prio 0, kein Mesh) =====
import os as _sb_os, json as _sb_json, time as _sb_time, subprocess as _sb_sp
_SB_UNIT = "prepper-sdr"
SB_RESTARTS, SB_WIN_S, SB_DOWN_S, SB_GAP_S, SB_RETRY_S = 10, 600, 900, 3 * 3600, 300
_SB = {"hist": [], "down": None, "bad_t": 0.0, "armed": True, "try_t": 0.0, "sent_t": 0.0, "loaded": False}
_SB_FILE = _sb_os.path.join(_SDR_BASE, "pushover_dauer.json")


def _sb_load():
    try:
        with open(_SB_FILE, encoding="utf-8") as fh:
            _SB["sent_t"] = float((_sb_json.load(fh) or {}).get("sent_t") or 0.0)
    except Exception:
        _SB["sent_t"] = 0.0
    _SB["loaded"] = True


def _sb_save():
    try:
        tmp = _SB_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            _sb_json.dump({"sent_t": _SB["sent_t"]}, fh)
        _sb_os.replace(tmp, _SB_FILE)
    except Exception as e:
        print("pushoverKachel: Dauerausfall-Merker nicht gespeichert:", type(e).__name__, flush=True)


def _sb_state(unit=_SB_UNIT):
    """(ActiveState, NRestarts) oder (None, None), wenn systemctl nicht lesbar."""
    try:
        r = _sb_sp.run(["systemctl", "show", unit, "-p", "ActiveState", "-p", "NRestarts"], capture_output=True, text=True, timeout=3)
        d = {}
        for ln in (r.stdout or "").splitlines():
            k, _, v = ln.partition("=")
            d[k] = v.strip()
        st = d.get("ActiveState") or None
        nr = int(d["NRestarts"]) if (d.get("NRestarts") or "").isdigit() else None
        return st, nr
    except Exception:
        return None, None


def _sb_eval(st, nr, now, S):
    """Reine Rechnung: Text der Dauerausfall-Meldung oder None. Meldet nur, solange 'armed' (einmal je Ausfall)."""
    h = S["hist"]
    if nr is not None:
        if h and nr < h[-1][1]:
            del h[:]
        h.append((now, nr))
    h[:] = [x for x in h if now - x[0] <= SB_WIN_S]
    bad = st != "active"
    if bad:
        S["bad_t"] = now
        if S["down"] is None:
            S["down"] = now
    else:
        S["down"] = None
    n = (nr - h[0][1]) if (nr is not None and h) else 0
    reason = None
    if n > SB_RESTARTS:
        reason = "%d Neustarts in %d min" % (n, SB_WIN_S // 60)
    elif S["down"] is not None and now - S["down"] >= SB_DOWN_S:
        reason = "seit %d min nicht active (%s)" % ((now - S["down"]) // 60, st or "?")
    if not bad and n == 0 and now - S["bad_t"] > SB_WIN_S:
        S["armed"] = True
    if reason and S["armed"]:
        return ("Dauerausfall %s: %s" % (_SB_UNIT, reason))[:170]
    return None


def _sb_tick(now=None):
    """Alle 20 s aus _psh_loop. True nur, wenn eine Meldung rausging."""
    now = _sb_time.time() if now is None else now
    cfg = _psh.load_cfg(_PSH.cfg_path)
    if cfg.get("enabled") != "1" or cfg.get("src_dienst") != "1" or not cfg.get("user") or not cfg.get("token"):
        return False
    st, nr = _sb_state()
    if st is None:
        return False
    text = _sb_eval(st, nr, now, _SB)
    if not text or now - _SB["try_t"] < SB_RETRY_S:
        return False
    _SB["try_t"] = now
    if not _SB["loaded"]:
        _sb_load()
    if now - _SB["sent_t"] < SB_GAP_S:
        _SB["armed"] = False
        return False
    try:
        _psh.post(cfg["user"], cfg["token"], "Lage Pi", text, 0, opener=_PSH.opener)
    except Exception as e:
        print("pushoverKachel: Dauerausfall Versand fehlgeschlagen (%s)" % type(e).__name__, flush=True)
        return False
    _SB["armed"] = False
    _SB["sent_t"] = now
    _sb_save()
    print("pushoverKachel: Dauerausfall gesendet %s" % text, flush=True)
    return True


print("stabil1 aktiv: Dauerausfall-Meldung (>%d Neustarts/%d min oder >= %d min nicht active, einmal je Ausfall)" % (SB_RESTARTS, SB_WIN_S // 60, SB_DOWN_S // 60), flush=True)
# ===== /stabil1 =====


'''

DASH_PATCHES = [
    ("api_backup Timeout",
     '    ok, msg = api_backup_run(label)\n    return jsonify({"ok": ok, "msg": msg})\n',
     '    try:\n'
     '        ok, msg = api_backup_run(label)\n'
     '    except Exception as _bk_e:   # stabil1: Timeout/Startfehler als JSON statt HTTP 500\n'
     '        import subprocess as _bk_sp\n'
     '        if not isinstance(_bk_e, (_bk_sp.TimeoutExpired, OSError)):\n'
     '            raise\n'
     '        return jsonify({"ok": False, "msg": "Backup-Zeitueberschreitung (180 s)" if isinstance(_bk_e, _bk_sp.TimeoutExpired) else "Backup nicht gestartet: " + type(_bk_e).__name__})\n'
     '    return jsonify({"ok": ok, "msg": msg})\n'),
    ("_sw_parse lokal",
     'def _pp_tfield(o):\n    if not isinstance(o, dict):\n        return None, None\n    for f in ("updated", "at", "ts", "_keepLastTs", "fetched", "time", "updated_at"):\n        t = _sw_parse(o.get(f))\n',
     DASH_PP_BLOCK +
     'def _pp_tfield(o):\n    if not isinstance(o, dict):\n        return None, None\n    for f in ("updated", "at", "ts", "_keepLastTs", "fetched", "time", "updated_at"):\n        t = _pp_sw_parse(o.get(f))\n'),
    ("Dauerausfall",
     'def _psh_loop():\n    while True:\n        try:\n            for src, text in _psh_sample():\n                _psh_emit(src, text)\n        except Exception:\n            pass\n        _psh_time.sleep(20)\n',
     DASH_SB_BLOCK +
     'def _psh_loop():\n    while True:\n        try:\n            for src, text in _psh_sample():\n                _psh_emit(src, text)\n        except Exception:\n            pass\n'
     '        try:\n            _sb_tick()   # stabil1\n        except Exception:\n            pass\n'
     '        _psh_time.sleep(20)\n'),
]
DASH_MARKER = ("def _pp_sw_parse(", "# ===== /stabil1 =====", "_sb_tick()   # stabil1", "# stabil1: Timeout/Startfehler als JSON")


# ---------------------------------------------------------------- Hilfen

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


def ersetze(text, alt, neu, name, n=1):
    c = text.count(alt)
    if c != n:
        raise Stop("STOP %s: Anker %d mal gefunden, erwartet %d. Nichts veraendert." % (name, c, n))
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


def schreibe(pfad, daten, modus=None):
    """Atomar (tmp + fsync + replace), Besitzer/Modus der alten Datei bleiben."""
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
    elif modus is not None:
        os.chmod(tmp, modus)
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chown(pfad, st.st_uid, st.st_gid)
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError as exc:
            print("Hinweis: Besitzer/Modus %s nicht gesetzt (%s)" % (pfad, exc))


# ---------------------------------------------------------------- Patchen (rein)

def _patch(text, patches, marker, name):
    if all(m in text for m in marker):
        return text
    if any(m in text for m in marker):
        raise Stop("STOP %s: teilweise gepatcht (Marker uneinheitlich). Nichts veraendert." % name)
    for titel, alt, neu in patches:
        text = ersetze(text, alt, neu, "%s %s" % (name, titel))
    return text


def patch_sdr(text):
    return _patch(text, SDR_PATCHES, SDR_MARKER, SDR)


def patch_arch(text):
    return _patch(text, ARCH_PATCHES, ARCH_MARKER, ARCH)


def patch_dash(text):
    return _patch(text, DASH_PATCHES, DASH_MARKER, DASH)


PATCHER = {SDR: patch_sdr, DASH: patch_dash, ARCH: patch_arch}


def basis_pruefen(root):
    """-> {name: bytes}. Base-Hash-Guard: Startstand oder Endstand, sonst Stop."""
    raw = {}
    for n in (SDR, DASH, ARCH):
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        b = open(p, "rb").read()
        if stand(b) not in (START[n], ENDE[n]):
            raise Stop("STOP Basis stimmt nicht: %s %s/%d ist weder %s.../%d (Paketstand) noch der Endstand. Nichts veraendert."
                       % (n, stand(b)[0][:16], len(b), START[n][0][:8], START[n][1]))
        raw[n] = b
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    neu = {}
    for n in (SDR, DASH, ARCH):
        t = PATCHER[n](raw[n].decode("utf-8"))
        b = t.encode("utf-8")
        if stand(b) != ENDE[n]:
            raise Stop("STOP %s: Endhash %s/%d weicht vom Soll ab. Nichts veraendert." % (n, stand(b)[0][:16], len(b)))
        compile(t, n, "exec")
        neu[n] = b
    return raw, neu


# ---------------------------------------------------------------- systemd

def _show(dienst, props, timeout=8):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)],
                           capture_output=True, text=True, timeout=timeout)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def _unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def _unit_props(dienst):
    return _show(dienst, ["ActiveState", "SubState", "NRestarts", "MainPID"])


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
    return not after.get("active") and not before.get("active")


def restart_dienst(dienst):
    before = _unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd)
        except OSError:
            rc = 127
        if _restart_ok(rc, before, _unit_snap(dienst)):
            print("restart %s rc %s" % (dienst, rc))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def daemon_reload():
    for cmd in (["systemctl", "daemon-reload"], ["sudo", "systemctl", "daemon-reload"]):
        try:
            if subprocess.call(cmd) == 0:
                return True
        except OSError:
            pass
    return False


def sdr_unit_settings():
    """Wirksame Werte der Einheit (nur lesen)."""
    return _show(DIENST_SDR, ["Restart", "RestartUSec", "StartLimitIntervalUSec", "StartLimitBurst", "WatchdogUSec", "FragmentPath", "DropInPaths"])


def dropin_konflikte(settings, systemd_dir):
    """Drop-ins, die Restart/StartLimit setzen und NACH zzz-stabil1.conf einsortiert werden -> wuerden gewinnen. zz-sdrhalt.conf sortiert davor (erwartet)."""
    pfade = []
    if settings.get("FragmentPath"):
        pfade.append(settings["FragmentPath"])
    pfade += [p for p in (settings.get("DropInPaths") or "").split() if p]
    spaeter = []
    ziel = os.path.join(systemd_dir, DIENST_SDR + ".service.d", DROPIN_NAME)
    for p in pfade:
        if os.path.abspath(p) == os.path.abspath(ziel):
            continue
        try:
            text = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if re.search(r"(?m)^\s*(Restart|StartLimitIntervalSec|StartLimitInterval|StartLimitBurst)\s*=", text) and p.endswith(".conf") \
                and os.path.basename(p) > DROPIN_NAME and os.path.dirname(p).endswith(".service.d"):
            spaeter.append(p)
    return spaeter


def dropin_wirksam(settings, vorher=None):
    """Nachher-Pruefung (systemctl show): Restart/Burst/Intervall neu, RestartUSec und WatchdogUSec unveraendert (und wie erwartet)."""
    s = settings
    ok = s.get("Restart") == "on-failure" and s.get("StartLimitBurst") == "20" and s.get("StartLimitIntervalUSec") in ("10min", "600s", "600000000")
    ok = ok and s.get("RestartUSec") == ERWARTET["RestartUSec"] and s.get("WatchdogUSec") == ERWARTET["WatchdogUSec"]
    if vorher:
        for k in ("RestartUSec", "WatchdogUSec"):
            if vorher.get(k) and vorher.get(k) != s.get(k):
                ok = False
    return ok


# ---------------------------------------------------------------- Messung

SEITEN_KERN = ["/", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk"]
SEITEN_MEHR = ["/energie", "/lokale-energie", "/speicher", "/luft", "/pegel", "/adsb", "/zuhause", "/mesh", "/mesh2", "/news",
               "/karte", "/medizin", "/meteor", "/dabhist"]
API_LESEN = ["/api/sdr/status", "/api/sdr/ui", "/api/sdr/wd", "/api/sdr/live", "/api/broadcast", "/api/t2/status", "/api/t4/status",
             "/api/sdr/usbw", "/api/snmask", "/api/aprs", "/api/funk433", "/api/sdr/activity", "/api/sdr/noise", "/api/uplink",
             "/api/inet_split", "/api/broadcast/events", "/api/pushover", "/api/flugfunk", "/api/lage_grund", "/api/sources"]
API_KERN = ["/api/sdr/usbw", "/api/sdr/status", "/api/sdr/ui", "/api/sdr/wd", "/api/sdr/live", "/api/lage_grund", "/api/flugfunk",
            "/api/t4/status", "/api/snmask"]
API_WEICH = ["/api/funk433"]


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


def warte_bereit(timeout=150):
    """Erstes Voll-Update des Dashboards (sysBoot) abwarten; sonst nur Ladehinweis."""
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
    print("Hinweis: Dashboard nach %d s noch im Start - Inhalt wird nicht bewertet" % timeout)
    return False


def lage_text():
    code, body = _get("/api/lage_grund", 10)
    if code == "200":
        try:
            return str((json.loads(body).get("lage") or {}).get("text"))
        except (ValueError, AttributeError):
            return None
    return None


def vorher_stand():
    codes = {}
    for p in SEITEN_KERN + SEITEN_MEHR + API_LESEN:
        codes[p] = _get(p, 8)[0]
    nicht = [p for p in codes if codes[p] != "200"]
    if nicht:
        print("Vorher nicht 200 (nach dem Patch nur Hinweis, kein Rollback): %s" % ", ".join(nicht))
    else:
        print("Vorher: alle %d Seiten/APIs 200" % len(codes))
    lage = lage_text()
    print("Vorher: Lage %s" % lage)
    sdr = _unit_props(DIENST_SDR)
    print("Vorher: %s %s/%s NRestarts %s" % (DIENST_SDR, sdr.get("ActiveState"), sdr.get("SubState"), sdr.get("NRestarts") or "(nicht lesbar)"))
    return {"codes": codes, "lage": lage, "sdr": sdr, "settings": sdr_unit_settings()}


def journal_zeilen(dienst, seit, n=20000):
    r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "-o", "cat", "-n", str(n)], capture_output=True, text=True, timeout=40)
    return (r.stdout or "").splitlines()


def stabil_pruefen(sek=None):
    """prepper-sdr bleibt >= sek s active, MainPID gleich, NRestarts steigt nicht (Basis: direkt nach dem Neustart)."""
    sek = STAB_SEK if sek is None else sek
    b = _unit_props(DIENST_SDR)
    nr0, pid0 = b.get("NRestarts"), b.get("MainPID")
    t0 = time.time()
    last = b
    while time.time() - t0 < sek:
        time.sleep(5)
        p = _unit_props(DIENST_SDR)
        last = p
        if p.get("ActiveState") in ("failed", "inactive", "deactivating"):
            print("STOP %s nicht mehr active nach %.0f s (ActiveState %s)" % (DIENST_SDR, time.time() - t0, p.get("ActiveState")))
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


def journal_ok(dienst, seit, pflicht=()):
    ok = True
    try:
        zeilen = journal_zeilen(dienst, seit)
    except (OSError, subprocess.TimeoutExpired):
        print("STOP Journal %s unlesbar" % dienst)
        return False
    bad = [ln for ln in zeilen if "Traceback" in ln]
    if bad:
        print("STOP Journal %s enthaelt Traceback:" % dienst)
        for ln in bad[:5]:
            print("  " + ln[:160])
        ok = False
    else:
        print("Journal %s ohne Traceback (%d Zeilen)" % (dienst, len(zeilen)))
    for p in pflicht:
        if not any(p in ln for ln in zeilen):
            print("STOP Journal %s ohne Zeile '%s'" % (dienst, p))
            ok = False
    return ok


def pruefe_seiten(vorher, zeit_kern=45, zeit_rest=60):
    """Alle Kernseiten + Kern-APIs 200; vorher erreichbare APIs bleiben 200; nur Hinweis fuer vorher nicht erreichbare."""
    ok, seiten = warte_200(["/", "/pi", "/adsb", "/api/sdr/usbw"], zeit_kern)
    if not ok:
        return False
    pflicht = [p for p in (SEITEN_KERN + SEITEN_MEHR + API_KERN) if p not in seiten]
    ok2, mehr = warte_200(pflicht, zeit_rest) if pflicht else (True, {})
    seiten.update(mehr)
    ok = ok and ok2
    rest = [p for p in API_LESEN if p not in seiten and p not in API_WEICH]
    muss = [p for p in rest if vorher.get("codes", {}).get(p) == "200"]
    nur_h = [p for p in rest if vorher.get("codes", {}).get(p) != "200"]
    if muss:
        ok4, mehr = warte_200(muss, zeit_rest)
        seiten.update(mehr)
        ok = ok and ok4
    if nur_h:
        warte_200(nur_h, 20, pflicht=False)
    weich = [p for p in API_WEICH if p not in seiten]
    if weich:
        warte_200(weich, 120, pflicht=False)
    for p in ("/api/sdr/status", "/api/sdr/usbw", "/api/t4/status", "/api/lage_grund"):
        if p in seiten:
            try:
                json.loads(seiten[p])
            except ValueError:
                print("STOP %s kein gueltiges JSON" % p)
                ok = False
    print("%d Seiten/Antworten geprueft" % len(seiten))
    return ok


def lage_vergleich(vorher):
    nachher = lage_text()
    print("Nachher: Lage %s (vorher %s)" % (nachher, vorher.get("lage")))
    if vorher.get("lage") and nachher and nachher != vorher["lage"]:
        print("Hinweis: Lagetext hat sich geaendert (%s -> %s) - bitte pruefen; Ursache koennen Live-Daten sein, der Patch aendert keine Lagelogik" % (vorher["lage"], nachher))
    return True


# ---------------------------------------------------------------- Anwenden

def _dropin_pfad(systemd_dir):
    return os.path.join(systemd_dir, DIENST_SDR + ".service.d", DROPIN_NAME)


def _dropin_da(systemd_dir):
    try:
        return open(_dropin_pfad(systemd_dir), encoding="utf-8").read() == DROPIN_TEXT
    except OSError:
        return False


def alt_dropin_entfernen(systemd_dir, stempel):
    """Altes stabil.conf nur entfernen, wenn es exakt unser alter Inhalt ist; sonst nicht anfassen."""
    pfad = os.path.join(systemd_dir, DIENST_SDR + ".service.d", ALT_DROPIN_NAME)
    if not os.path.isfile(pfad):
        return False
    try:
        inhalt = open(pfad, encoding="utf-8").read()
    except OSError:
        return False
    if inhalt != ALT_DROPIN_TEXT:
        print("Hinweis: %s existiert mit fremdem Inhalt - nicht angefasst (sortiert vor zz-sdrhalt.conf, ohne Wirkung auf die Endwerte)" % pfad)
        return False
    sichern(pfad, stempel)
    os.remove(pfad)
    print("Altes %s (exakt unser Inhalt aus apply-stabil1) entfernt, Backup *.bak-%s-*" % (pfad, KENNUNG))
    return True


def dropin_schreiben(systemd_dir, stempel):
    pfad = _dropin_pfad(systemd_dir)
    alt = None
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    if os.path.isfile(pfad):
        alt = open(pfad, "rb").read()
        sichern(pfad, stempel)
    schreibe(pfad, DROPIN_TEXT.encode("utf-8"), modus=0o644)
    return alt


def dropin_zurueck(systemd_dir, alt):
    pfad = _dropin_pfad(systemd_dir)
    try:
        if alt is None:
            if os.path.isfile(pfad):
                os.remove(pfad)
        else:
            schreibe(pfad, alt, modus=0o644)
    except OSError as exc:
        print("Rueckbau-Fehler Drop-in: %s - bitte %s pruefen" % (exc, pfad))


def _rueckbau_dateien(geschrieben):
    for pfad, alt in geschrieben:
        try:
            schreibe(pfad, alt)
            print("ZURUECKGESETZT %s sha256 %s" % (os.path.basename(pfad), stand(alt)[0]))
        except OSError as exc:
            print("Rueckbau-Fehler %s: %s - bitte *.bak-%s-* zurueckkopieren" % (pfad, exc, KENNUNG))


def _schreibe_dateien(root, namen, raw, neu, stempel):
    geschrieben = []
    try:
        for n in namen:
            print("Backup %s" % sichern(os.path.join(root, n), stempel))
        for n in namen:
            pfad = os.path.join(root, n)
            compile(neu[n], n, "exec")
            schreibe(pfad, neu[n])
            geschrieben.append((pfad, raw[n]))
            print("geschrieben %s sha256 %s bytes %d" % (n, stand(neu[n])[0], len(neu[n])))
    except Exception as exc:
        print("STOP Schreiben: %s" % exc)
        _rueckbau_dateien(geschrieben)
        return None
    return geschrieben


def anwenden(root, dry, kein, systemd_dir=SYSTEMD_DIR, live=True):
    raw, neu = berechne(root)
    datei_offen = [n for n in (SDR, ARCH, DASH) if raw[n] != neu[n]]
    dropin_offen = not _dropin_da(systemd_dir)
    for n in (SDR, DASH, ARCH):
        print("%s %s -> %s sha256 %s bytes %d -> %d" % (n, stand(raw[n])[0][:16], stand(neu[n])[0][:16], stand(neu[n])[0], len(raw[n]), len(neu[n])))
    print("Drop-in %s: %s" % (_dropin_pfad(systemd_dir), "schon vorhanden" if not dropin_offen else "wird angelegt"))
    alt_da = os.path.isfile(os.path.join(systemd_dir, DIENST_SDR + ".service.d", ALT_DROPIN_NAME))
    if alt_da:
        print("Altes %s vorhanden: wird entfernt, wenn es exakt der Inhalt aus apply-stabil1 ist, sonst nicht angefasst" % ALT_DROPIN_NAME)
    if not datei_offen and not dropin_offen:
        print("schon angewandt, nichts zu tun")
        return 0
    settings = sdr_unit_settings() if live else {}
    if live:
        print("Einheit jetzt: Restart=%s RestartSec=%s StartLimitBurst=%s StartLimitInterval=%s WatchdogSec=%s (zz-sdrhalt.conf bleibt unveraendert)" % (
            settings.get("Restart"), settings.get("RestartUSec"), settings.get("StartLimitBurst"), settings.get("StartLimitIntervalUSec"), settings.get("WatchdogUSec")))
        konf = dropin_konflikte(settings, systemd_dir) if dropin_offen else []
        if konf:
            raise Stop("STOP Drop-in %s wuerde von %s ueberstimmt (setzt Restart/StartLimit, sortiert spaeter). Nichts veraendert." % (DROPIN_NAME, ", ".join(konf)))
    neustart = ["prepper-sdr (prepper_sdr.py)"] if SDR in datei_offen else []
    if dropin_offen:
        neustart.append("daemon-reload fuer das Drop-in (kein Neustart noetig)")
    if DASH in datei_offen or ARCH in datei_offen:
        neustart.append("prepper-dashboard (dashboard.py, archive_store.py)")
    print("Neustart/Reload: %s" % "; ".join(neustart))
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart, kein daemon-reload")
        return 0
    stempel = berlin_jetzt().strftime("%Y%m%dT%H%M%S")
    if kein:
        if datei_offen:
            if _schreibe_dateien(root, datei_offen, raw, neu, stempel) is None:
                return 1
        print("kein Neustart (--kein-neustart): Drop-in NICHT angelegt (erst nach neuem prepper_sdr.py sicher). Spaeter erneut ohne Option starten.")
        print("ok, Dateien geschrieben, Dienste nicht neu gestartet")
        return 0
    vorher = vorher_stand() if live else {"codes": {}, "settings": {}}
    # ---- Stufe 1: prepper_sdr.py
    if SDR in datei_offen:
        seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        g = _schreibe_dateien(root, [SDR], raw, neu, stempel)
        if g is None:
            return 1
        if live:
            ok = restart_dienst(DIENST_SDR) == 0
            ok = ok and stabil_pruefen()
            ok = ok and pruefe_seiten(vorher, 45, 60)
            ok = ok and journal_ok(DIENST_SDR, seit, ("sdrExit aktiv:",))
            if not ok:
                print("STOP Stufe 1 (prepper_sdr.py) fehlgeschlagen - Rollback")
                _rueckbau_dateien(g)
                restart_dienst(DIENST_SDR)
                warte_200(["/", "/pi"], 45)
                return 1
    # ---- Stufe 2: Drop-in (nur mit neuem prepper_sdr.py im Lauf)
    if dropin_offen:
        if live:
            snap = _unit_snap(DIENST_SDR)
            try:
                z = journal_zeilen(DIENST_SDR, snap.get("ts") or "-1h")
            except (OSError, subprocess.TimeoutExpired):
                z = []
            if not any("sdrExit aktiv:" in ln for ln in z):
                print("STOP Drop-in nicht angelegt: laufender prepper-sdr hat 'sdrExit aktiv:' nicht im Journal (alter Code). Erst sudo systemctl restart prepper-sdr, dann erneut starten.")
                return 1
        alt_entfernt = alt_dropin_entfernen(systemd_dir, stempel)
        alt = dropin_schreiben(systemd_dir, stempel)
        print("Drop-in geschrieben %s" % _dropin_pfad(systemd_dir))
        if live:
            ok = daemon_reload()
            s2 = sdr_unit_settings()
            wirksam = dropin_wirksam(s2, vorher["settings"])
            print("Einheit nachher: Restart=%s RestartSec=%s StartLimitBurst=%s StartLimitInterval=%s WatchdogSec=%s" % (
                s2.get("Restart"), s2.get("RestartUSec"), s2.get("StartLimitBurst"), s2.get("StartLimitIntervalUSec"), s2.get("WatchdogUSec")))
            if not (ok and wirksam) or _unit_props(DIENST_SDR).get("ActiveState") != "active":
                print("STOP Drop-in nicht wirksam (erwartet %s) oder RestartSec/Watchdog veraendert oder %s nicht active - nur %s wird entfernt" % (
                    ", ".join("%s=%s" % kv for kv in ERWARTET.items()), DIENST_SDR, DROPIN_NAME))
                dropin_zurueck(systemd_dir, alt)
                daemon_reload()
                return 1
            print("Drop-in wirksam: Restart=on-failure, StartLimitBurst=20 / 10 min, RestartSec 20s und Watchdog 5min unveraendert")
    # ---- Stufe 3: Dashboard + archive_store
    dd = [n for n in (DASH, ARCH) if n in datei_offen]
    if dd:
        seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        g = _schreibe_dateien(root, dd, raw, neu, stempel)
        if g is None:
            return 1
        if live:
            ok = restart_dienst(DIENST) == 0
            if ok:
                warte_bereit(150)
                ok = pruefe_seiten(vorher, 60, 90)
                ok = journal_ok(DIENST, seit, ("stabil1 aktiv:",)) and ok
                ok = journal_ok(DIENST_SDR, seit) and ok
            if not ok:
                print("STOP Stufe 3 (dashboard.py/archive_store.py) fehlgeschlagen - Rollback")
                _rueckbau_dateien(g)
                restart_dienst(DIENST)
                warte_200(["/", "/pi"], 90)
                return 1
            lage_vergleich(vorher)
    if live:
        p = _unit_props(DIENST_SDR)
        print("Nachher: %s %s/%s NRestarts %s" % (DIENST_SDR, p.get("ActiveState"), p.get("SubState"), p.get("NRestarts")))
    dienste = ([DIENST_SDR] if SDR in datei_offen else []) + ([DIENST] if dd else [])
    print("ok, neu gestartet: %s; Drop-in %s; sonst nichts" % (" + ".join(dienste) or "nichts", "angelegt (daemon-reload)" if dropin_offen else "unveraendert"))
    return 0


# ---------------------------------------------------------------- Selbsttest

def _funcs(text, namen, glob):
    tree = ast.parse(text)
    sel = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in namen:
            node.decorator_list = []
            sel.append(node)
    assert {n.name for n in sel} == set(namen), "Funktionen nicht gefunden: %s" % (set(namen) - {n.name for n in sel})
    exec(compile(ast.Module(body=sel, type_ignores=[]), "<stabil1-test>", "exec"), glob)
    return glob


class _R:
    def __init__(self, out):
        self.stdout = out


def selftest_funktionen(neu):
    ts, td, ta = (neu[n].decode("utf-8") for n in (SDR, DASH, ARCH))
    # sdrExit
    g = _funcs(ts, ["_sdrx_code"], {"os": os, "subprocess": subprocess, "sys": sys})
    f = g["_sdrx_code"]
    assert f(env={}) == 0                                                    # ausserhalb systemd
    assert f(env={"INVOCATION_ID": "x"}, run=lambda *a, **k: _R("deactivating\n")) == 0   # systemctl stop/restart
    assert f(env={"INVOCATION_ID": "x"}, run=lambda *a, **k: _R("inactive\n")) == 0
    assert f(env={"INVOCATION_ID": "x"}, run=lambda *a, **k: _R("active\n")) == 1         # Selbst-Signal
    assert f(env={"INVOCATION_ID": "x"}, run=lambda *a, **k: _R("")) == 1
    def _boom(*a, **k):
        raise OSError("x")
    assert f(env={"INVOCATION_ID": "x"}, run=_boom) == 1
    i_run, i_exit = ts.index('if a == "run":'), ts.index("sys.exit(_sdrx_code())")
    assert i_run < ts.index("_sk_install()   # sdrKill") < ts.index('print("sdrExit aktiv:') < i_exit < ts.index('elif a == "selftest":')
    assert ts.index("def _sdrx_code") < ts.index('\nif __name__ == "__main__":')
    print("selftest sdrExit ok (systemd-Stopp 0, Selbst-Signal 1, ohne systemd 0, Fehler 1; Aufruf nach loop())")
    # _wd_helper
    g = _funcs(ts, ["_wd_helper"], {"os": os, "subprocess": subprocess, "_WD": {"live": False}, "WD_HELPER": "/nonexistent"})
    h = g["_wd_helper"]
    assert h(["hub-cycle"], 1)[0] == 1 and h(["hub-port-auth"], 1)[0] == 1 and h(["reboot"], 1)[0] == 1
    assert h(["check"], 1)[0] == 125 and h(["usb-reset", "1"], 1)[0] == 125     # sonst unveraendert (nicht im Dienst)
    assert "uhubctl" not in ts.replace("kein uhubctl", "").replace("uhubctl nur", "").split("def _wd_helper")[1].split("def wd_helper_state")[0]
    print("selftest _wd_helper ok (hub-cycle/hub-port-auth/reboot gesperrt, sonst wie bisher)")
    # archive_store
    pts = [(5.0, {"a": 1}), (5.0, {"a": 2}), (7.0, {"a": 3})]
    last = 0
    try:
        sorted((t, v) for t, v in pts if t > last)
        raise AssertionError("Negativkontrolle: alter Ausdruck haette TypeError werfen muessen")
    except TypeError:
        pass
    assert ta.count("key=lambda x: x[0])") == 2 and "sorted((t, v) for t, v in pts" not in ta
    assert sorted(((t, v) for t, v in pts if t > last), key=lambda x: x[0])[0][0] == 5.0
    print("selftest archive_store ok (gleiche Zeit, dict-Werte: alter Ausdruck TypeError, neuer sortiert)")
    # api_backup
    class _Rq:
        @staticmethod
        def get_json(silent=True):
            return {"label": "x y"}
    calls = {}
    def _run(label):
        calls["l"] = label
        r = calls.get("r")
        if isinstance(r, BaseException):
            raise r
        return r
    g = _funcs(td, ["api_backup"], {"request": _Rq, "jsonify": lambda d: d, "api_backup_run": _run, "re": re})
    ab = g["api_backup"]
    calls["r"] = (True, "ok")
    assert ab() == {"ok": True, "msg": "ok"} and calls["l"] == "xy"
    calls["r"] = subprocess.TimeoutExpired(["backup.sh"], 180)
    d = ab()
    assert d["ok"] is False and "Zeitueberschreitung" in d["msg"]
    calls["r"] = FileNotFoundError("x")
    d = ab()
    assert d["ok"] is False and "nicht gestartet" in d["msg"]
    calls["r"] = ValueError("anderer Fehler")
    try:
        ab()
        raise AssertionError("ValueError muss weiterlaufen")
    except ValueError:
        pass
    print("selftest api_backup ok (TimeoutExpired/OSError -> JSON ok:false, sonstiges wie bisher)")
    # _pp_sw_parse
    g = _funcs(td, ["_pp_sw_parse"], {})
    p = g["_pp_sw_parse"]
    assert p(1.7e9) == 1.7e9 and p(1.7e12) == 1.7e9 and p(None) is None and p(True) is None and p("kein Datum") is None
    assert abs(p("01.12.2026 10:00:00") - datetime(2026, 12, 1, 10, 0, 0).timestamp()) < 1
    assert "t = _sw_parse(" not in td and "t = _pp_sw_parse(o.get(f))" in td
    print("selftest _pp_sw_parse ok (kein NameError mehr)")
    # Dauerausfall-Meldung
    a = td.index("# ===== stabil1: Dauerausfall")
    b = td.index("# ===== /stabil1 =====") + len("# ===== /stabil1 =====")
    blk = td[a:b]
    d0 = tempfile.mkdtemp(prefix="stabil1-sb-")
    try:
        sent = []
        cfg = {"enabled": "1", "src_dienst": "1", "user": "U", "token": "T"}
        class _Psh:
            @staticmethod
            def load_cfg(path):
                return dict(cfg)
            @staticmethod
            def post(user, token, title, message, prio, timeout=3, opener=None):
                sent.append((title, message, prio))
        class _Hub:
            cfg_path = "x"
            opener = None
        ns = {"_SDR_BASE": d0, "_psh": _Psh, "_PSH": _Hub, "__name__": "sb"}
        exec(compile(blk, "<stabil1-sb>", "exec"), ns)
        fresh = lambda: {"hist": [], "down": None, "bad_t": 0.0, "armed": True, "try_t": 0.0, "sent_t": 0.0, "loaded": False}
        ev = ns["_sb_eval"]
        # normal: 3 Neustarts in 10 min -> nichts
        S = fresh()
        t0 = 1_000_000.0
        nr = 5
        for i in range(60):
            if i in (5, 20, 40):
                nr += 1
            st = "active"
            assert ev(st, nr, t0 + i * 20, S) is None
        # Schleife: Neustart alle 21 s -> Meldung nach > 10 Neustarts
        S = fresh()
        first = None
        for i in range(40):
            txt = ev("activating" if i % 2 else "active", 100 + i, t0 + i * 20, S)
            if txt and first is None:
                first = (i, txt)
        assert first and first[0] <= 12 and "Neustarts" in first[1], first
        # Dienst 15 min aus (failed)
        S = fresh()
        got = None
        for i in range(70):
            txt = ev("failed", 20, t0 + i * 20, S)
            if txt and got is None:
                got = (i, txt)
        assert got and 44 <= got[0] <= 46 and "nicht active" in got[1], got
        # Zaehler zurueckgesetzt (manueller Neustart): kein Absturz, kein Alarm
        S = fresh()
        for nr_, st in ((50, "active"), (0, "active"), (1, "active")):
            assert ev(st, nr_, t0, S) is None
            t0 += 20
        # Tick: einmal je Ausfall, nie zweimal, Merker ueberlebt Dashboard-Neustart, neuer Ausfall nach Pause
        state = {"st": "activating", "nr": 0}
        ns["_sb_state"] = lambda unit=None: (state["st"], state["nr"])
        ns["_SB"].update(fresh())
        T = 2_000_000.0
        for i in range(120):                       # 40 min Schleife
            state["nr"] += 1
            state["st"] = "activating" if i % 2 else "active"
            ns["_sb_tick"](T + i * 20)
        assert len(sent) == 1 and sent[0][2] == 0 and sent[0][0] == "Lage Pi" and "Dauerausfall prepper-sdr" in sent[0][1], sent
        assert "U" not in sent[0][1].replace("Dauerausfall", "").replace("prepper-sdr", "").replace("Neustarts", "")
        assert os.path.isfile(os.path.join(d0, "pushover_dauer.json"))
        ns["_SB"].update(fresh())                    # Dashboard neu gestartet mitten im Ausfall
        for i in range(120, 180):
            state["nr"] += 1
            ns["_sb_tick"](T + i * 20)
        assert len(sent) == 1, sent
        state.update(st="active", nr=state["nr"])    # Erholung > 10 min
        for i in range(180, 260):
            ns["_sb_tick"](T + i * 20)
        assert ns["_SB"]["armed"] is True and len(sent) == 1
        T2 = T + 4 * 3600                            # neuer Ausfall nach > 3 h
        for i in range(60):
            state["nr"] += 1
            state["st"] = "activating" if i % 2 else "active"
            ns["_sb_tick"](T2 + i * 20)
        assert len(sent) == 2, sent
        sent.clear()
        cfg["src_dienst"] = "0"                      # Schalter aus -> nichts
        ns["_SB"].update(fresh())
        ns["_SB"]["sent_t"] = 0.0
        ns["_SB"]["loaded"] = True
        for i in range(60):
            state["nr"] += 1
            ns["_sb_tick"](T2 + 10 * 3600 + i * 20)
        assert sent == []
        cfg["src_dienst"] = "1"
        ns["_sb_state"] = lambda unit=None: (None, None)   # systemctl unlesbar -> nichts
        ns["_SB"].update(fresh())
        for i in range(120):
            ns["_sb_tick"](T2 + 20 * 3600 + i * 20)
        assert sent == []
    finally:
        shutil.rmtree(d0, ignore_errors=True)
    assert "def _sb_tick" in td and td.index("# ===== stabil1: Dauerausfall") < td.index("def _psh_loop():") < td.index("_sb_tick()   # stabil1")
    print("selftest Dauerausfall-Meldung ok (Schleife -> 1 Meldung, 15 min failed -> 1 Meldung, normal still, Merker ueberlebt Neustart, Schalter aus/ systemctl unlesbar still, Prio 0)")


SDRHALT_TEXT = (
    "# sdrHalt: Drop-in fuer prepper-sdr ...\n[Unit]\nStartLimitIntervalSec=0\n[Service]\nRestart=always\nRestartSec=20\n"
    "WatchdogSec=300\nNotifyAccess=main\nLimitCORE=0\n")

# systemd.service(5), Tabelle "Exit causes and the effect of the Restart= settings": Restart=on-failure startet bei ...
ON_FAILURE_STARTET = {"sauberer Exit 0": False, "Exit-Code != 0": True, "unsauberes Signal": True, "Timeout": True, "Watchdog": True}
ALWAYS_STARTET = {"sauberer Exit 0": True, "Exit-Code != 0": True, "unsauberes Signal": True, "Timeout": True, "Watchdog": True}


def _drop_in_merge(dateien):
    """Wie systemd: Drop-ins nach Dateiname sortiert, spaeter ueberschreibt frueher (hier einfache Schluessel)."""
    eff = {}
    for name, txt in sorted(dateien.items()):
        cur = None
        for ln in txt.splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            if ln.startswith("["):
                cur = ln
                continue
            k, v = ln.split("=", 1)
            eff[k] = v
    return eff


def selftest_systemd(systemd_dir):
    txt = DROPIN_TEXT
    sek = {}
    cur = None
    for ln in txt.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("["):
            cur = ln
            continue
        k, v = ln.split("=", 1)
        sek[(cur, k)] = v
    assert sek == {("[Unit]", "StartLimitIntervalSec"): "600", ("[Unit]", "StartLimitBurst"): "20", ("[Service]", "Restart"): "on-failure"}, sek
    body = "\n".join(l for l in txt.splitlines() if not l.startswith("#"))
    assert "RestartSec" not in body and "WatchdogSec" not in body and "OnFailure" not in body and "ExecStart" not in body
    assert DROPIN_NAME == "zzz-stabil1.conf" and DROPIN_NAME > "zz-sdrhalt.conf" and "stabil.conf" != DROPIN_NAME
    # Endwerte: zz-sdrhalt.conf unveraendert + unser Drop-in (zzz sortiert zuletzt)
    eff = _drop_in_merge({"zz-sdrhalt.conf": SDRHALT_TEXT, DROPIN_NAME: DROPIN_TEXT})
    assert eff["Restart"] == "on-failure" and eff["StartLimitIntervalSec"] == "600" and eff["StartLimitBurst"] == "20", eff
    assert eff["RestartSec"] == "20" and eff["WatchdogSec"] == "300" and eff["NotifyAccess"] == "main" and eff["LimitCORE"] == "0", eff
    assert _drop_in_merge({"zz-sdrhalt.conf": SDRHALT_TEXT, "stabil.conf": ALT_DROPIN_TEXT})["Restart"] == "always"   # Beleg fuer den Stop von apply-stabil1
    # Watchdog-Timeout zaehlt als Failure: on-failure startet neu (wie bisher always), nur sauberer Exit 0 nicht mehr
    assert ON_FAILURE_STARTET["Watchdog"] and ALWAYS_STARTET["Watchdog"]
    assert all(ON_FAILURE_STARTET[k] == ALWAYS_STARTET[k] for k in ON_FAILURE_STARTET if k != "sauberer Exit 0")
    assert ON_FAILURE_STARTET["sauberer Exit 0"] is False and eff["WatchdogSec"] == "300"
    ev = {"Restart": "on-failure", "StartLimitBurst": "20", "StartLimitIntervalUSec": "10min", "RestartUSec": "20s", "WatchdogUSec": "5min"}
    vor = {"Restart": "always", "RestartUSec": "20s", "WatchdogUSec": "5min", "StartLimitBurst": "4", "StartLimitIntervalUSec": "0"}
    assert dropin_wirksam(ev, vor) and dropin_wirksam(ev)
    assert not dropin_wirksam(dict(ev, Restart="always"), vor)
    assert not dropin_wirksam(dict(ev, RestartUSec="100ms"), vor)
    assert not dropin_wirksam(dict(ev, WatchdogUSec="0"), vor)
    assert not dropin_wirksam(dict(ev, StartLimitBurst="4"), vor)
    assert not dropin_wirksam(ev, dict(vor, WatchdogUSec="10min"))
    d = tempfile.mkdtemp(prefix="stabil2-sd-")
    try:
        dd = os.path.join(d, DIENST_SDR + ".service.d")
        os.makedirs(dd)
        halt = os.path.join(dd, "zz-sdrhalt.conf")
        open(halt, "w").write(SDRHALT_TEXT)
        spaet = os.path.join(dd, "zzzz-spaeter.conf")
        open(spaet, "w").write("[Service]\nRestart=always\n")
        gen = os.path.join(d, "prepper-.service.d")
        os.makedirs(gen)
        spaet2 = os.path.join(gen, "zzzzz-allgemein.conf")
        open(spaet2, "w").write("[Unit]\nStartLimitBurst=3\n")
        harmlos = os.path.join(dd, "zzzzzz-harmlos.conf")
        open(harmlos, "w").write("[Service]\nLimitCORE=0\n")
        ziel = os.path.join(dd, DROPIN_NAME)
        assert dropin_konflikte({"FragmentPath": "", "DropInPaths": halt}, d) == []                     # zz-sdrhalt ist erwartet
        assert dropin_konflikte({"FragmentPath": "", "DropInPaths": "%s %s" % (halt, ziel)}, d) == []
        k = dropin_konflikte({"FragmentPath": "", "DropInPaths": "%s %s %s %s %s" % (halt, spaet, spaet2, harmlos, ziel)}, d)
        assert k == [spaet, spaet2], k                                                                    # nur spaeter sortierte mit Restart/StartLimit
        # altes stabil.conf aus Teillauf
        alt = os.path.join(dd, ALT_DROPIN_NAME)
        open(alt, "w").write(ALT_DROPIN_TEXT)
        assert alt_dropin_entfernen(d, "T1") is True and not os.path.exists(alt)
        assert [p for p in os.listdir(dd) if p.startswith(ALT_DROPIN_NAME + ".bak-")]
        assert open(halt).read() == SDRHALT_TEXT
        fremd_txt = ALT_DROPIN_TEXT + "# von Hand\n"
        open(alt, "w").write(fremd_txt)
        assert alt_dropin_entfernen(d, "T2") is False and open(alt).read() == fremd_txt
        os.remove(alt)
        assert alt_dropin_entfernen(d, "T3") is False
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("selftest Drop-in ok (zzz-stabil1.conf nur Restart/StartLimit; mit zz-sdrhalt.conf: on-failure, 600s/20, RestartSec 20, Watchdog 300; "
          "Watchdog-Timeout = Failure -> Neustart; nur spaeter sortierte Drop-ins = Stop; altes stabil.conf nur bei exakt unserem Inhalt entfernt; zz-sdrhalt.conf unberuehrt)")


def selftest(basis=BASIS):
    tmp = None
    try:
        assert _restart_ok(1, {"pid": "10", "ts": "A", "active": "active"}, {"pid": "11", "ts": "B", "active": "active"}) is False
        assert _restart_ok(0, {"pid": "10", "ts": "A", "active": "active"}, {"pid": "10", "ts": "A", "active": "active"}) is False
        assert _restart_ok(0, {"pid": "10", "ts": "A", "active": "active"}, {"pid": "11", "ts": "B", "active": "active"}) is True
        print("selftest Neustart-Check ok")
        raw, neu = berechne(basis)
        for n in (SDR, DASH, ARCH):
            t = raw[n].decode("utf-8")
            assert PATCHER[n](neu[n].decode("utf-8")) == neu[n].decode("utf-8"), n + " nicht idempotent"
            assert stand(neu[n]) == ENDE[n]
            print("selftest %s Endhash ok %s/%d (Basis %s/%d)" % (n, ENDE[n][0][:16], ENDE[n][1], stand(raw[n])[0][:16], len(raw[n])))
        selftest_funktionen(neu)
        tmp = tempfile.mkdtemp(prefix="stabil2-st-")
        sd = os.path.join(tmp, "systemd")
        os.makedirs(sd)
        selftest_systemd(sd)
        root = os.path.join(tmp, "dash")
        os.makedirs(root)
        for n in (SDR, DASH, ARCH):
            open(os.path.join(root, n), "wb").write(raw[n] if stand(raw[n]) == START[n] else b"")
        if any(stand(open(os.path.join(root, n), "rb").read()) != START[n] for n in (SDR, DASH, ARCH)):
            print("Hinweis: Basis ist schon der Endstand - Sandbox-Lauf (Patch/Rollback) uebersprungen, Funktionstests oben gelaufen")
            print("selftest gruen")
            return 0
        assert anwenden(root, True, False, sd, live=False) == 0
        assert all(stand(open(os.path.join(root, n), "rb").read()) == START[n] for n in (SDR, DASH, ARCH)) and not os.listdir(sd)
        assert anwenden(root, False, True, sd, live=False) == 0                      # --kein-neustart: nur Dateien, kein Drop-in
        assert all(stand(open(os.path.join(root, n), "rb").read()) == ENDE[n] for n in (SDR, DASH, ARCH))
        assert not os.path.exists(_dropin_pfad(sd))
        dd0 = os.path.join(sd, DIENST_SDR + ".service.d")
        os.makedirs(dd0)
        open(os.path.join(dd0, "zz-sdrhalt.conf"), "w").write(SDRHALT_TEXT)           # vorhanden wie auf dem Pi, darf nicht anecken
        open(os.path.join(dd0, ALT_DROPIN_NAME), "w").write(ALT_DROPIN_TEXT)         # Altlast aus Teillauf
        assert anwenden(root, False, False, sd, live=False) == 0                     # Drop-in nachziehen
        assert open(os.path.join(dd0, "zz-sdrhalt.conf")).read() == SDRHALT_TEXT and not os.path.exists(os.path.join(dd0, ALT_DROPIN_NAME))
        assert open(_dropin_pfad(sd), encoding="utf-8").read() == DROPIN_TEXT and (os.stat(_dropin_pfad(sd)).st_mode & 0o777) == 0o644
        assert anwenden(root, False, False, sd, live=False) == 0                     # idempotent
        baks = [p for p in os.listdir(root) if ".bak-" + KENNUNG in p]
        assert len(baks) == 3 and not [p for p in os.listdir(root) if p.endswith("-tmp")], baks
        for n in (SDR, DASH, ARCH):                                                  # Rollback aus Backup
            b = [p for p in baks if p.startswith(n + ".bak-")][0]
            _rueckbau_dateien([(os.path.join(root, n), open(os.path.join(root, b), "rb").read())])
            assert stand(open(os.path.join(root, n), "rb").read()) == START[n]
        dropin_zurueck(sd, None)
        assert not os.path.exists(_dropin_pfad(sd)) and open(os.path.join(dd0, "zz-sdrhalt.conf")).read() == SDRHALT_TEXT   # Rollback nur zzz-stabil1.conf
        print("selftest Sandbox ok (dry-run schreibt nichts, --kein-neustart ohne Drop-in, Endhashes, Idempotenz, Backups, Rollback)")
        p = os.path.join(root, SDR)
        open(p, "ab").write(b"# fremd\n")
        try:
            anwenden(root, True, False, sd, live=False)
        except Stop as exc:
            assert "Basis stimmt nicht" in str(exc)
            print("selftest Base-Hash-Guard ok (fremde Datei -> Stop, nichts veraendert)")
        else:
            raise AssertionError("Stop erwartet")
        open(p, "wb").write(raw[SDR] if stand(raw[SDR]) == START[SDR] else b"")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    print("selftest gruen")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    parser.add_argument("--systemd-dir", default=SYSTEMD_DIR)
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS and os.path.abspath(a.systemd_dir) == SYSTEMD_DIR
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, a.systemd_dir, live=live)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
