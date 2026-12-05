#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-flugfunk5: Pausen-Haken in flugfunk.py fuer Messungen (freigegeben 05.12.2026 09:39).

Datei <basis>/flugfunk_pause.json: {"bis": epoch, "von": "...", "id": "..."}.
Pruefung am Anfang von einen_durchgang und in der Warteschleife _ff1_warten_i.
Solange bis in der Zukunft liegt und hoechstens jetzt+20 min (Sicherheitsdeckel, sonst die Datei ignorieren):
kein rtl_airband-Start, laufendes rtl_airband wird sauber beendet, kein usb_reset/Tuner-Reset waehrend der Pause.
Ohne Datei, bei kaputter Datei oder abgelaufenem bis: keinerlei Wirkung (Flugfunk laeuft wie bisher).
Journal: 'flugfunk: pause: an (von ..., noch N s)' beim Beginn, 'flugfunk: pause: aus' beim Ende; beim Laden 'flugfunk: ff5 aktiv:'.
Die Pause ist Technik: keine Status-Schreiben waehrend der Pause, keine Aenderung an Lage/Dashboard-Logik.
Basis flugfunk.py 0f542c15.../150356 (Guard: Basis oder Endstand). Nur prepper-sdr neu starten (Dashboard bleibt, Lage bleibt).
Messung sequentiell: vorher Seiten/APIs nacheinander; nach Neustart prepper-sdr aktiv, NRestarts unveraendert,
Journal ohne Traceback und mit 'ff5 aktiv:', Flugfunk laeuft wieder (rtl_airband-Prozess oder Flugfunk-Journalzeile
innerhalb 90 s), /api/flugfunk 200. Sonst automatischer Rollback + Neustart prepper-sdr. Keine Seriennummern.
Optionen: --selftest (venv-Umschaltung wie befunde1014) --dry-run --kein-neustart --basis.
Nicht angefasst: Mesh, Firewall, Pakete, Hub, systemd, Airspy, USV, dashboard.py, prepper_sdr.py, Lage. Flugfunk bleibt lokal."""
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

KENNUNG = "flugfunk5"
BASIS = "/home/fmg/prepper-dashboard"
DIENST_SDR = "prepper-sdr"
URL = os.environ.get("FLUGFUNK5_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
WARTE_SDR_S = int(os.environ.get("FLUGFUNK5_SDR_S") or 90)
WARTE_FF_S = int(os.environ.get("FLUGFUNK5_FF_S") or 90)

FF = "flugfunk.py"
SDR = "prepper_sdr.py"
SDR_ERWARTET = ("2b97fd65fe74af866c1843275c954114d0ad96183eb4cf6a5e4768a04a80377b", 856187)
START = {FF: ("0f542c15265f66a408410f7effc22747b754681d118914400b36206b0a5f610e", 150356)}
ENDE = {FF: ("4e0200d0facbca5d1965bb3490b23f1a93c4c4dbd048fb52ddf842af6d5c20e4", 160279)}

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/sdr/status", "/api/t4/status", "/api/flugfunk", "/api/lage_grund"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]

FF_PATCHES = [
    (r'''Block ff5''',
     r'''# ===== /ff4 =====
''',
     r'''# ===== /ff4 =====

# ===== ff5: Pausen-Haken (flugfunk_pause.json) =====
# Technik-Pause fuer Messungen. Datei im Basisordner: {"bis": epoch, "von": "...", "id": "..."}.
# Ohne Datei, kaputte Datei oder abgelaufenes bis: keinerlei Wirkung. bis weiter als jetzt+20 min: ignorieren (Deckel).
# Waehrend der Pause wird kein rtl_airband gestartet, ein laufendes sauber beendet, kein usb_reset/Tuner-Reset.
# Die Lage wird nicht veraendert (kein Status-Schreiben, keine Lagelogik).

FF5_DATEI = "flugfunk_pause.json"
FF5_DECKEL_S = 20 * 60
_FF5 = {"clock": None}


def _ff5_now():
    c = _FF5.get("clock")
    try:
        return float(c()) if c else time.time()
    except Exception:
        return time.time()


def _ff5_doc(base):
    """Rohdoc oder None (Datei fehlt/unlesbar/kein Objekt). Prueft nicht die Frist."""
    try:
        with open(os.path.join(base, FF5_DATEI), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _ff5_aktiv(base, jetzt=None):
    """True nur bei zahlenweisem bis in der Zukunft und hoechstens jetzt+20 min."""
    try:
        d = _ff5_doc(base)
        if not d:
            return False
        bis = float(d.get("bis"))
        if bis != bis or bis in (float("inf"), float("-inf")):
            return False
        jetzt = _ff5_now() if jetzt is None else float(jetzt)
        if bis <= jetzt or bis > jetzt + FF5_DECKEL_S:
            return False
        return True
    except Exception:
        return False


def _ff5_von(d):
    try:
        v = str((d or {}).get("von") or "").strip()[:40]
        if not v or re.fullmatch(r"\d{8}", v):
            return "?"
        return v
    except Exception:
        return "?"


def _ff5_halten(self, base):
    """Pause aktiv? Dann rtl_airband sauber beenden (kein Tuner-Reset), einmal 'pause: an' loggen, True.
    Beim Ende der Pause einmal 'pause: aus'. Fehler -> False (alte Logik unangetastet)."""
    try:
        an = _ff5_aktiv(base)
    except Exception:
        an = False
    war = bool(getattr(self, "_ff5_an", False))
    if an:
        try:
            proc = getattr(self, "proc", None)
            if proc is not None and getattr(proc, "poll", lambda: 1)() is None:
                self._stop_proc(base)
        except Exception:
            pass
        if not war:
            try:
                self._ff5_an = True
            except Exception:
                pass
            try:
                d = _ff5_doc(base) or {}
                try:
                    noch = max(0, int(float(d.get("bis") or 0) - _ff5_now()))
                except (TypeError, ValueError):
                    noch = 0
                print("flugfunk: pause: an (von %s, noch %d s)" % (_ff5_von(d), noch), flush=True)
            except Exception:
                try:
                    print("flugfunk: pause: an", flush=True)
                except Exception:
                    pass
        return True
    if war:
        try:
            self._ff5_an = False
        except Exception:
            pass
        try:
            print("flugfunk: pause: aus", flush=True)
        except Exception:
            pass
    return False


_ff5_orig_reset = Session._ff1_reset


def _ff5_reset(self, base, grund):
    """Kein usb_reset/Tuner-Reset, solange die Pause gilt."""
    try:
        if _ff5_aktiv(base):
            return False
    except Exception:
        pass
    return _ff5_orig_reset(self, base, grund)


Session._ff1_reset = _ff5_reset

print("flugfunk: ff5 aktiv: Pausen-Haken (Datei flugfunk_pause.json, ohne Datei keine Wirkung, Deckel 20 min, kein Reset waehrend Pause)", flush=True)


def selftest_ff5():
    import contextlib
    import io
    import shutil as _sh
    import tempfile
    tmp = tempfile.mkdtemp(prefix="ff5-")
    keep = dict(_FF5)
    uhr = [10000.0]

    def schreib(doc):
        pfad = os.path.join(tmp, FF5_DATEI)
        with open(pfad, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)

    def proc():
        class P(object):
            pid = 1 << 22
            def __init__(self):
                self.lebt = True
            def poll(self):
                return None if self.lebt else 0
            def wait(self, timeout=None):
                self.lebt = False
                return 0
            def terminate(self):
                self.lebt = False
            def kill(self):
                self.lebt = False
        return P()

    def spawn_fn(box):
        def spawn(cfg, gruppe):
            box.append((cfg, gruppe))
            return proc()
        return spawn

    try:
        _FF5["clock"] = lambda: uhr[0]
        base = tmp
        assert _ff5_aktiv(base) is False
        open(os.path.join(base, FF5_DATEI), "w", encoding="utf-8").write("{")
        assert _ff5_aktiv(base) is False
        open(os.path.join(base, FF5_DATEI), "w", encoding="utf-8").write("[]")
        assert _ff5_aktiv(base) is False
        schreib({"von": "t", "id": "x"})
        assert _ff5_aktiv(base) is False
        schreib({"bis": "x", "von": "t", "id": "x"})
        assert _ff5_aktiv(base) is False
        schreib({"bis": 9999.0, "von": "t", "id": "x"})
        assert _ff5_aktiv(base) is False
        schreib({"bis": uhr[0], "von": "t", "id": "x"})
        assert _ff5_aktiv(base) is False
        schreib({"bis": uhr[0] + FF5_DECKEL_S + 1, "von": "t", "id": "x"})
        assert _ff5_aktiv(base) is False, "Deckel muss zu weites bis ignorieren"
        schreib({"bis": uhr[0] + FF5_DECKEL_S, "von": "t", "id": "x"})
        assert _ff5_aktiv(base) is True
        schreib({"bis": uhr[0] + 60, "von": "ffenster-test", "id": "abc"})
        assert _ff5_aktiv(base) is True
        uhr[0] = 10000.0 + 60
        assert _ff5_aktiv(base) is False, "Auto-Ablauf: bis == jetzt zaehlt als abgelaufen"
        uhr[0] = 10000.0 + 59
        assert _ff5_aktiv(base) is True
        open(os.path.join(base, FF5_DATEI), "w", encoding="utf-8").write('{"bis": Infinity, "von": "t", "id": "x"}')
        assert _ff5_aktiv(base) is False
        open(os.path.join(base, FF5_DATEI), "w", encoding="utf-8").write('{"bis": NaN, "von": "t", "id": "x"}')
        assert _ff5_aktiv(base) is False
        uhr[0] = 10000.0
        schreib({"bis": 10060.0, "von": "ffenster-test", "id": "abc"})

        sess = Session()
        box = []
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = sess.einen_durchgang(base, dwell=0, spawn=spawn_fn(box))
        out = buf.getvalue()
        assert r == "pause" and box == [], (r, box, out)
        assert "flugfunk: pause: an" in out and "ffenster-test" in out and "noch" in out, out
        assert sess.proc is None
        assert not os.path.isfile(os.path.join(base, "flugfunk_status.json")) or not status_lesen(base).get("fehler")

        uhr[0] = 10061.0
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = sess.einen_durchgang(base, dwell=0, spawn=spawn_fn(box))
        out = buf.getvalue()
        assert r == "ok" and len(box) == 1, (r, box, out)
        assert "flugfunk: pause: aus" in out, out

        uhr[0] = 10000.0
        schreib({"bis": 10060.0, "von": "t", "id": "x"})
        resets = []
        orig = _ff5_orig_reset

        def spy(self, base, grund):
            resets.append(grund)
            return orig(self, base, grund)

        g = globals()
        g["_ff5_orig_reset"] = spy
        try:
            sess2 = Session()
            sess2.proc = proc()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert _ff5_halten(sess2, base) is True
            assert sess2.proc is None or sess2.proc.poll() is not None
            assert resets == []
            assert Session._ff1_reset(sess2, base, "async read failed") is False
            assert resets == []
            sess3 = Session()
            sess3.proc = proc()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sess3._ff1_warten_i(base, [(121500000, "x")], 30, uhr[0])
            assert rc == 0
            assert sess3.proc is None or sess3.proc.poll() is not None
            assert resets == []
        finally:
            g["_ff5_orig_reset"] = orig

        os.unlink(os.path.join(base, FF5_DATEI))
        assert _ff5_aktiv(base) is False
        sess4 = Session()
        box4 = []
        assert sess4.einen_durchgang(base, dwell=0, spawn=spawn_fn(box4)) == "ok" and len(box4) == 1
        return ("selftest ff5 ok (ohne Datei/kaputt/abgelaufen/Deckel keine Wirkung, Auto-Ablauf, "
                "einen_durchgang gibt pause und startet kein rtl_airband, laufendes wird beendet, "
                "kein Tuner-Reset waehrend Pause, Journal an/aus)")
    finally:
        _FF5.clear()
        _FF5.update(keep)
        _sh.rmtree(tmp, ignore_errors=True)
# ===== /ff5 =====
'''),
    (r'''einen_durchgang''',
     r'''    def einen_durchgang(self, base, dwell=None, spawn=None):
        docs = rolle_lesen(base) or {}
''',
     r'''    def einen_durchgang(self, base, dwell=None, spawn=None):
        try:
            if _ff5_halten(self, base):
                try:
                    g = getattr(self, "_gruppe", None)
                    if g:
                        self.einsammeln(base, g, time.time(), stabil=False)
                except Exception:
                    pass
                try:
                    self.stop.wait(2.0 if _FF5.get("clock") is None else 0.0)
                except Exception:
                    time.sleep(0.5 if _FF5.get("clock") is None else 0.0)
                try:
                    _ff5_halten(self, base)
                except Exception:
                    pass
                return "pause"
        except Exception:
            pass
        docs = rolle_lesen(base) or {}
'''),
    (r'''warten_i''',
     r'''        if self.stop.is_set():
            return 0
        jetzt = _ff1_now()
        tot = proc is not None and getattr(proc, "poll", lambda: None)() is not None
''',
     r'''        if self.stop.is_set():
            return 0
        jetzt = _ff1_now()
        try:
            if _ff5_halten(self, base):   # ff5: Pause, laufendes rtl_airband beenden, kein Tuner-Reset
                return 0
        except Exception:
            pass
        tot = proc is not None and getattr(proc, "poll", lambda: None)() is not None
'''),
    (r'''selftest-Aufruf''',
     r'''

if __name__ == "__main__" and __import__("sys").argv[1:] == ["ff4-selftest"]:
''',
     r'''

if __name__ == "__main__" and __import__("sys").argv[1:] == ["ff5-selftest"]:
    print(selftest_ff5())
    raise SystemExit(0)


if __name__ == "__main__" and __import__("sys").argv[1:] == ["ff4-selftest"]:
'''),
]
FF_MARKER = ("# ===== ff5: Pausen-Haken (flugfunk_pause.json)", "# ===== /ff5 =====",
             "def selftest_ff5(", "FF5_DATEI = \"flugfunk_pause.json\"",
             "def _ff5_aktiv(", "def _ff5_halten(", 'argv[1:] == ["ff5-selftest"]')
DATEIEN = (FF,)
PATCHES = {FF: (FF_PATCHES, FF_MARKER)}


# ---------------------------------------------------------------- Helfer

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
    return text.replace(alt, neu, n)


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


def _patch(text, patches, marker, name):
    if all(m in text for m in marker):
        return text
    if any(m in text for m in marker):
        raise Stop("STOP %s: teilweise gepatcht (Marker uneinheitlich). Nichts veraendert." % name)
    for titel, alt, neu in patches:
        text = ersetze(text, alt, neu, "%s %s" % (name, titel))
    return text


def patch_text(name, text):
    patches, marker = PATCHES[name]
    return _patch(text, patches, marker, name)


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
            rc = subprocess.call(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            rc = 127
        if _restart_ok(rc, before, _unit_snap(dienst)):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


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

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "sdr_wd.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                walk(json.load(handle))
        except (OSError, ValueError):
            pass
    return {s for s in sns if len(s) >= 4}


def maske(text, sns):
    t = str(text)
    for s in sorted(sns, key=len, reverse=True):
        if s:
            t = t.replace(s, "<SN>")
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", t)


def _get(pfad, timeout=8):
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


def messen(pfade, timeout=15):
    out = {}
    for p in pfade:
        out[p] = _get(p, timeout=timeout)[0]
    return out


def journal_zeilen(dienst, seit, n=20000):
    r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "-o", "cat", "-n", str(n)],
                       capture_output=True, text=True, timeout=40)
    return (r.stdout or "").splitlines()


def journal(dienst, seit):
    try:
        return journal_zeilen(dienst, seit)
    except (OSError, subprocess.TimeoutExpired):
        return None


def rtl_airband_laeuft():
    try:
        r = subprocess.run(["pgrep", "-x", "rtl_airband"], capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode == 0


def basis_pruefen(root):
    raw = {}
    for n in DATEIEN:
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        raw[n] = open(p, "rb").read()
        st = stand(raw[n])
        if st != START[n] and st != ENDE[n]:
            raise Stop("STOP %s: Hash %s/%d ist weder Basis (%s.../%d) noch Endstand (%s.../%d). Nichts veraendert." % (
                n, st[0], st[1], START[n][0][:8], START[n][1], ENDE[n][0][:8], ENDE[n][1]))
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    neu = {}
    for n in DATEIEN:
        t = raw[n].decode("utf-8")
        if stand(raw[n]) == ENDE[n]:
            neu[n] = raw[n]
            continue
        p = patch_text(n, t)
        b = p.encode("utf-8")
        if stand(b) != ENDE[n]:
            raise Stop("STOP %s: Patch ergibt %s/%d, erwartet Endstand %s/%d. Nichts veraendert." % (
                n, stand(b)[0], stand(b)[1], ENDE[n][0], ENDE[n][1]))
        neu[n] = b
    return raw, neu


def _schreibe_dateien(root, namen, raw, neu, stempel):
    geschrieben = []
    try:
        for n in namen:
            pfad = os.path.join(root, n)
            bak = sichern(pfad, stempel)
            print("Backup", bak)
            compile(neu[n].decode("utf-8"), n, "exec")
            schreibe(pfad, neu[n])
            nach = open(pfad, "rb").read()
            if stand(nach) != ENDE[n]:
                raise Stop("STOP: %s nach Schreiben %s/%d" % (n, stand(nach)[0][:16], len(nach)))
            print("geschrieben %s sha256 %s bytes %d" % (n, stand(nach)[0], len(nach)))
            geschrieben.append((pfad, bak, raw[n]))
        return geschrieben
    except (Stop, OSError):
        for pfad, bak, alt in reversed(geschrieben):
            try:
                schreibe(pfad, alt)
            except OSError:
                pass
        raise


def _letztes_backup(root, name):
    prefix = name + ".bak-" + KENNUNG + "-"
    kandidaten = sorted(p for p in os.listdir(root) if p.startswith(prefix))
    if not kandidaten:
        return None
    try:
        return open(os.path.join(root, kandidaten[-1]), "rb").read()
    except OSError:
        return None


def _rueckbau(root, alt):
    for n, daten in alt.items():
        if daten is None:
            print("WARNUNG Rollback %s: kein Backup" % n)
            continue
        try:
            schreibe(os.path.join(root, n), daten)
            print("Rollback: %s wiederhergestellt (%s.../%d)" % (n, stand(daten)[0][:8], len(daten)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (n, exc))


def sdr_pruefen(seit, frist=None):
    """prepper-sdr aktiv, Journal ohne Traceback, 'ff5 aktiv:' sichtbar. -> (ok, NRestarts)"""
    frist = WARTE_SDR_S if frist is None else frist
    t0 = time.time()
    while True:
        zeilen = journal(DIENST_SDR, seit)
        props = _unit_props(DIENST_SDR)
        if zeilen is not None and any("Traceback" in z for z in zeilen):
            print("STOP %s: Traceback im Journal seit Neustart" % DIENST_SDR)
            return False, props.get("NRestarts")
        if props.get("ActiveState") in ("failed", "inactive"):
            print("STOP %s: %s" % (DIENST_SDR, props.get("ActiveState")))
            return False, props.get("NRestarts")
        if zeilen is not None and any("ff5 aktiv:" in z for z in zeilen) and props.get("ActiveState") == "active":
            print("%s aktiv nach %.0f s, NRestarts %s, 'ff5 aktiv:' im Journal, %d Zeilen seit Neustart" % (
                DIENST_SDR, time.time() - t0, props.get("NRestarts"), len(zeilen)))
            return True, props.get("NRestarts")
        if time.time() - t0 > frist:
            print("STOP %s: nach %d s nicht aktiv bzw. ohne 'ff5 aktiv:' (%s)" % (DIENST_SDR, frist, props.get("ActiveState")))
            return False, props.get("NRestarts")
        time.sleep(3)


def flugfunk_wieder(seit, frist=None):
    """rtl_airband-Prozess oder eine Flugfunk-Journalzeile innerhalb frist s."""
    frist = WARTE_FF_S if frist is None else frist
    t0 = time.time()
    while time.time() - t0 <= frist:
        lp = rtl_airband_laeuft()
        if lp:
            print("Flugfunk: rtl_airband-Prozess gesehen nach %.0f s" % (time.time() - t0))
            return True
        zeilen = journal(DIENST_SDR, seit) or []
        ff = [z for z in zeilen if "flugfunk:" in z]
        if ff:
            print("Flugfunk: Journalzeile nach %.0f s (%s)" % (time.time() - t0, ff[-1][:120]))
            return True
        time.sleep(3)
    lp = rtl_airband_laeuft()
    print("STOP Flugfunk nach %d s nicht wieder sichtbar (rtl_airband=%s, keine Flugfunk-Journalzeile)" % (frist, lp))
    return False


def api_flugfunk_ok():
    codes = []
    for _i in range(3):
        code, _body = _get("/api/flugfunk", timeout=30)
        codes.append(code)
        if code == "200":
            print("/api/flugfunk 200 (%s)" % " ".join(codes))
            return True
        time.sleep(1)
    print("STOP /api/flugfunk nicht 200 (%s)" % " ".join(codes))
    return False


def _sdr_aktiv_neu():
    ts = _show(DIENST_SDR, ["ActiveEnterTimestamp"]).get("ActiveEnterTimestamp", "")
    if not ts:
        return None
    try:
        m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", ts)
        zeilen = journal_zeilen(DIENST_SDR, m.group(1))
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return None
    return any("ff5 aktiv:" in ln for ln in zeilen)


def anwenden(root, dry, kein, live=True):
    raw, neu = berechne(root)
    offen = [n for n in DATEIEN if raw[n] != neu[n]]
    try:
        sp = os.path.join(root, SDR)
        if os.path.isfile(sp) and stand(open(sp, "rb").read()) != SDR_ERWARTET:
            print("Hinweis: %s ist nicht der Stand nach befunde1014 (%s...) - dieser Patch aendert sie nicht" % (SDR, SDR_ERWARTET[0][:8]))
    except OSError:
        pass
    for n in DATEIEN:
        print("%s %s -> %s sha256 %s bytes %d -> %d" % (
            n, stand(raw[n])[0][:16], stand(neu[n])[0][:16], stand(neu[n])[0], len(raw[n]), len(neu[n])))
    if not offen:
        akt = _sdr_aktiv_neu() if live else None
        if akt is None or akt:
            print("schon angewandt%s, nichts zu tun" % (" und aktiv" if akt else ("" if live else " (Testordner)")))
            return 0
        print("Dateien sind schon Endstand, aber der laufende %s hat den neuen Code nicht geladen -> Neustart + Messung" % DIENST_SDR)
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur %s neu starten (Dashboard und Lage bleiben)." % (
            " + ".join(offen) or "nichts", DIENST_SDR))
        return 0
    stempel = berlin_jetzt().strftime("%Y%m%d-%H%M%S")
    if kein:
        if offen:
            _schreibe_dateien(root, offen, raw, neu, stempel)
        print("--kein-neustart: %s laeuft bis zum Neustart (sudo systemctl restart %s oder dieses Skript ohne Option) mit dem alten Code weiter" % (DIENST_SDR, DIENST_SDR))
        return 0
    sns = echte_seriennummern(root) if live else set()
    vorher_s = {}
    if live:
        print("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher_s = messen(SEITEN + APIS + HINWEIS_APIS)
        for p in SEITEN + APIS + HINWEIS_APIS:
            print("  Vorher %-22s %s%s" % (p, vorher_s[p], " (nur Hinweis)" if p in HINWEIS_APIS else ""))
        p0 = _unit_props(DIENST_SDR)
        print("  Vorher %s %s NRestarts %s" % (DIENST_SDR, p0.get("ActiveState"), p0.get("NRestarts")))
    seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
    if offen:
        _schreibe_dateien(root, offen, raw, neu, stempel)
        alt = {n: raw[n] for n in offen}
    else:
        alt = {n: _letztes_backup(root, n) for n in DATEIEN}
        if any(v is None for v in alt.values()):
            alt = {n: raw[n] for n in DATEIEN}
    if not live:
        print("Neustart uebersprungen (Testordner)")
        return 0
    try:
        time.sleep(1.1)
        if restart_dienst(DIENST_SDR) != 0:
            raise Stop("STOP Neustart %s" % DIENST_SDR)
        ok, nr_sdr = sdr_pruefen(seit)
        if not ok:
            raise Stop("STOP %s nach Neustart nicht in Ordnung" % DIENST_SDR)
        if not flugfunk_wieder(seit):
            raise Stop("STOP Flugfunk nach dem Neustart nicht wieder sichtbar")
        if not api_flugfunk_ok():
            raise Stop("STOP /api/flugfunk nicht 200")
        zs = journal(DIENST_SDR, seit)
        p1 = _unit_props(DIENST_SDR)
        if zs is None:
            raise Stop("STOP Journal %s nicht lesbar" % DIENST_SDR)
        if any("Traceback" in z for z in zs):
            raise Stop("STOP Journal %s seit Neustart mit Traceback" % DIENST_SDR)
        if p1.get("ActiveState") != "active" or (nr_sdr is not None and p1.get("NRestarts") != nr_sdr):
            raise Stop("STOP %s am Ende %s, NRestarts %s (nach Start %s)" % (
                DIENST_SDR, p1.get("ActiveState"), p1.get("NRestarts"), nr_sdr))
        print("  %s am Ende aktiv, NRestarts %s unveraendert, Journal ohne Traceback (%d Zeilen)" % (
            DIENST_SDR, p1.get("NRestarts"), len(zs or [])))
        if vorher_s.get("/api/lage_grund") == "200":
            code, _body = _get("/api/lage_grund", 10)
            print("  Hinweis Lage /api/lage_grund jetzt %s (vorher 200; Pause aendert die Lage nicht, Live-Daten koennen den Text aendern)" % code)
        print("ok, neu gestartet: %s; sonst nichts (Dashboard nicht neu gestartet)" % DIENST_SDR)
        return 0
    except (Stop, OSError) as exc:
        print(maske(exc, sns) if not isinstance(exc, OSError) else "STOP: %s" % exc)
        print("STOP flugfunk5 fehlgeschlagen - Rollback")
        _rueckbau(root, alt)
        restart_dienst(DIENST_SDR)
        return 1


# ---------------------------------------------------------------- Selbsttest / venv

def _flask_ok():
    try:
        import flask
        return bool(flask)
    except ImportError:
        return False


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for p in (os.environ.get("FLUGFUNK5_PYTHON") or os.environ.get("BEFUNDE_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and os.path.abspath(p) != here and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("FEHLER: %s" % msg)


def _wirft(fn, teil):
    try:
        fn()
    except Stop as exc:
        return teil in str(exc)
    except Exception:
        return False
    return False


def _start_text(name, raw):
    t = raw.decode("utf-8")
    if stand(raw) == START[name]:
        return t
    for _, alt, neu in reversed(PATCHES[name][0]):
        t = ersetze(t, neu, alt, "rueckwaerts " + name)
    if stand(t.encode("utf-8")) != START[name]:
        raise Stop("STOP selftest: Rueckwaerts-Patch ergibt nicht den Startstand (%s)" % name)
    return t


def _quellen(root):
    orte = [root, "/workspace/ana/ffenster/ref", "/home/fmg/prepper-dashboard", "/workspace/ana/base5"]
    for o in orte:
        p = os.path.join(o, FF)
        try:
            if os.path.isfile(p):
                raw = open(p, "rb").read()
                if stand(raw) in (START[FF], ENDE[FF]):
                    return {FF: raw}
        except OSError:
            continue
    return {}


def _modul_tests(neu_bytes):
    tmp = tempfile.mkdtemp(prefix="apply-flugfunk5-mod-")
    ok = True
    try:
        for n, b in neu_bytes.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        env["SDR_SYSFS_USB"] = os.path.join(tmp, "kein-sysfs")
        for arg, ok_text in (("ff5-selftest", "selftest ff5 ok"), ("ff1-selftest", "selftest ff1 ok"),
                             ("ff4-selftest", "selftest ff4 ok"), (None, "flugfunk ok")):
            try:
                r = subprocess.run([sys.executable, FF] + ([arg] if arg else []), cwd=tmp, env=env,
                                   capture_output=True, text=True, timeout=240, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print("Hinweis: Modul-Test %s nicht ausfuehrbar (%s)" % (arg or "selftest", exc))
                continue
            out = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0 and ok_text in out:
                print("Modul-Test %s: %s" % (arg or "(eigener selftest)", [ln for ln in out.splitlines() if ok_text in ln][-1][:140]))
            else:
                print("STOP Modul-Test %s fehlgeschlagen:\n%s" % (arg or "selftest", out[-1500:]))
                ok = False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("FLUGFUNK5_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: wechsle auf venv-Python %s" % py)
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    _R.n, _R.fehler = 0, []
    gefunden = _quellen(root)
    if FF not in gefunden:
        print("STOP selftest: keine Basisdatei flugfunk.py (Start oder Endstand) gefunden")
        return 1
    raw = gefunden[FF]
    start_t = _start_text(FF, raw)
    _ck(stand(start_t.encode("utf-8")) == START[FF], "Startstand Hash")
    neu_t = patch_text(FF, start_t)
    neu_b = neu_t.encode("utf-8")
    _ck(stand(neu_b) == ENDE[FF], "Patch ergibt Endstand %s/%d (ist %s/%d)" % (ENDE[FF][0], ENDE[FF][1], stand(neu_b)[0], stand(neu_b)[1]))
    _ck(patch_text(FF, neu_t) == neu_t, "Patch ist idempotent")
    zurueck = neu_t
    for _, alt, neu in reversed(FF_PATCHES):
        zurueck = ersetze(zurueck, neu, alt, "rueck")
    _ck(stand(zurueck.encode("utf-8")) == START[FF], "Rueckwaerts ergibt Startstand")
    for titel, alt, _n in FF_PATCHES:
        _ck(start_t.count(alt) == 1, "Anker eindeutig: %s" % titel)
    _ck(all(m in neu_t for m in FF_MARKER), "alle Marker im Endstand")
    _ck(neu_t.count("flugfunk_pause.json") >= 2, "Marker flugfunk_pause.json im Endstand")
    ff5 = neu_t[neu_t.find("# ===== ff5:"):neu_t.find("# ===== /ff5 =====")]
    _ck("lage_pages" not in ff5 and "lage_grund" not in ff5 and "lage_apply" not in ff5, "ff5-Block aendert keine Lagelogik")
    teil = neu_t.replace(FF_MARKER[0], "# ff5-teil", 1)
    _ck(_wirft(lambda: patch_text(FF, teil), "teilweise"), "teilweise gepatcht -> Stop")
    td = tempfile.mkdtemp(prefix="ff5-bad-")
    try:
        open(os.path.join(td, FF), "w").write("# nicht der Stand\n")
        _ck(_wirft(lambda: basis_pruefen(td), "weder Basis"), "falscher Hash -> Stop, nichts veraendert")
    finally:
        shutil.rmtree(td, ignore_errors=True)

    if not _modul_tests({FF: neu_b}):
        _ck(False, "Modul-Tests")

    box = tempfile.mkdtemp(prefix="apply-flugfunk5-box-")
    try:
        pf = os.path.join(box, FF)
        open(pf, "wb").write(start_t.encode("utf-8"))
        r = anwenden(box, dry=True, kein=False, live=False)
        _ck(r == 0 and stand(open(pf, "rb").read()) == START[FF] and not any(".bak-" in x for x in os.listdir(box)),
            "dry-run aendert nichts")
        r = anwenden(box, dry=False, kein=True, live=False)
        _ck(r == 0 and stand(open(pf, "rb").read()) == ENDE[FF], "--kein-neustart schreibt Endstand")
        _ck(len([p for p in os.listdir(box) if ".bak-" + KENNUNG + "-" in p]) == 1, "Backup angelegt")
        bak = _letztes_backup(box, FF)
        _ck(bak is not None and stand(bak) == START[FF], "Backup = Startstand")
        r2 = anwenden(box, dry=False, kein=True, live=False)
        _ck(r2 == 0 and stand(open(pf, "rb").read()) == ENDE[FF], "schon angewandt (kein-neustart) ist idempotent")
        _rueckbau(box, {FF: bak})
        _ck(stand(open(pf, "rb").read()) == START[FF], "Rollback stellt Startstand her")
    finally:
        shutil.rmtree(box, ignore_errors=True)

    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
    if _R.fehler:
        for f in _R.fehler:
            print("  - " + f)
        return 1
    print("selftest: ok")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
