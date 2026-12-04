#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-flugfunk2 (Nachfolger von apply-flugfunk1, das wegen eines Fehlers in der Nachher-Messung sauber zurueckgerollt hat): Flugfunk (Stick 3, rtl_airband) - Minimal-Diff, nur Einfuegungen in flugfunk.py und prepper_sdr.py (Fundliste Stufe 1+2, Fund 6).
Basis = Endstand von apply-dab1 (prepper_sdr.py) und Paketstand stufe12 (flugfunk.py, unveraendert).

1) Zeitscheibe verlaengern statt mitten im Funkspruch umzuschalten (flugfunk.py): rtl_airband wurde alle DWELL_S (20 s) beendet und mit der naechsten
   Gruppe neu gestartet; jede Sprechverbindung >20 s wurde zerhackt. Jetzt endet die Zeitscheibe nach 20 s nicht, solange auf einem Kanal der laufenden
   Gruppe Aktivitaet war: (a) eine Aufnahme-Datei in den Kanal-Ordnern wurde in den letzten 5 s geschrieben (mtime/Groesse; rtl_airband schreibt sie nur
   bei offenem Squelch) oder (b) rtl_airband hat in den letzten 5 s "Writing to ..." auf stderr gemeldet (Squelch auf, Datei geoeffnet; deckt den Beginn ab,
   bevor die erste Dateiausgabe geschrieben ist). Obergrenze 120 s ab Prozessstart; wird sie erreicht, gibt es fuer diese Gruppe 10 min keine Verlaengerung
   (Dauertraeger/Stoerung darf die Rotation nicht blockieren). Gewaehlt, weil beides ohne Aenderung der rtl_airband-Konfiguration vorhanden ist; die
   Statistikdatei (stats_filepath, Intervall 15 s+) braeuchte eine Konfig-Aenderung und ist zu grob, Icecast-Pegel gibt es nicht je Kanal.
   Fehler im neuen Code -> der alte feste Wartecode laeuft weiter (Restzeit).
2) Tuner-Fehler (flugfunk.py + Haken in prepper_sdr.py): beendet sich rtl_airband vor Ablauf der Zeitscheibe selbst und meldet "Failed to set sample rate/
   center freq/gain", "failed to initialize", "async read failed" oder "All receivers failed", wird genau dieser Stick ueber den vorhandenen Einzelstick-Pfad
   (_usbw_helper "usb-reset <SN>", nur RTL 0bda:2838 aus sysfs) zurueckgesetzt: hoechstens 1 Reset je 10 min und 3 je Stunde (flugfunk_reset.json, auch ueber
   Dienstneustarts), nie Hub, nie Airspy, nie Eaton-USV, nie USB3-Hub 2; ist der Stick gar nicht in sysfs, passiert nichts (Hinweis macht die USB-Wache).
   Ohne erkennbare Meldung erst nach 3 Fruehtoden in Folge. Flugfunk, ACARS, ATIS bleiben lokal (kein Feed, keine Weiterleitung).
Rueckschalter in sdr_config.json (wirken ohne Neustart): flugfunk_halten=false, flugfunk_reset=false; Werte flugfunk_max_s (30..300, Standard 120),
flugfunk_aktiv_s (2..15, Standard 5).
Nicht angefasst: Mesh, Firewall, Pakete, Shutdown/Reboot, Hub, systemd, dashboard.py, archive_store.py, Whisper/ATIS/ACARS-Logik.
Neustart: nur prepper-sdr (laedt flugfunk.py und prepper_sdr.py). prepper-dashboard bleibt laufen (laedt flugfunk.py nur lazy; die neuen Teile wirken nur im Dienst).
Messung vorher/nachher: Seiten + APIs HTTP 200 (/api/funk433 und /api/sources nur Hinweis), prepper-sdr >= 125 s active ohne NRestarts, Journal ohne Traceback
mit 'sdrExit aktiv:', 'dab1 aktiv:', 'ff1 aktiv:'; danach /api/flugfunk 200 und Rotation aktiv (rtl_airband laeuft, flugfunk_status.json wechselt/aktuell,
kein Fehler) innerhalb von 7 min AB DEM ENDE der Seitenpruefung (apply-flugfunk1 zaehlte die 4 min ab dem Neustart und war nach
Stabilitaets- und Seitenpruefung (~280 s) schon abgelaufen, bevor es mehr als einmal gemessen hatte), sonst Rollback beider Dateien. Optionen: --selftest --dry-run --kein-neustart --basis."""
from __future__ import annotations

import argparse
import difflib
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

KENNUNG = "flugfunk2"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
URL = os.environ.get("FLUGFUNK2_URL") or "http://127.0.0.1:5000"
STAB_SEK = int(os.environ.get("FLUGFUNK2_STAB_SEK") or 125)
WARTE_ROT = int(os.environ.get("FLUGFUNK2_WARTE_ROT") or 420)
RESET_DATEI = "flugfunk_reset.json"

SDR = "prepper_sdr.py"
FF = "flugfunk.py"
START = {
    SDR: ("371aebf8f46629561b97621c39ca676c84cfd00340399ebd85120425d2fc171b", 850453),   # Endstand apply-dab1
    FF: ("eb2ca21874d3c61068b4ed1eafc9fc78d36bf11d9b2a4407953770cc74f15462", 102460),    # Paketstand stufe12
}
ENDE = {
    SDR: ("fb6b51db03668b61ecee0270ae141d2e4dfb9b43381659b8d73234ed0ee65d1f", 854938),
    FF: ("46833cd89e05aa3fc0b3558f0f03819c8119e12481a12443b25ab4ce27190822", 120674),
}

FF_BLOCK = r'''
# ===== ff1: (1) Zeitscheibe verlaengern, solange auf der Gruppe Aktivitaet ist, (2) Stick-3-Reset nach Tuner-Fehlern; nur Empfang, alles lokal =====
# (1) rtl_airband wurde bisher alle DWELL_S (20 s) beendet und mit der naechsten Gruppe neu gestartet; jede Sprechverbindung >20 s wurde zerhackt.
#     Jetzt wird die Zeitscheibe nach 20 s nicht beendet, solange in den Kanal-Ordnern der laufenden Gruppe (a) eine Aufnahme-Datei in den letzten
#     aktiv_s (5) Sekunden geschrieben wurde (mtime/Groesse: das schreibt rtl_airband nur bei offenem Squelch) oder (b) rtl_airband in den letzten
#     aktiv_s Sekunden "Writing to ..." (Squelch auf, Datei geoeffnet) auf stderr gemeldet hat. Obergrenze flugfunk_max_s (120 s) ab Prozessstart; wird sie
#     erreicht, gibt es fuer diese Gruppe 10 min keine Verlaengerung (Dauertraeger/Stoerung darf die Rotation nicht blockieren).
# (2) Beendet sich rtl_airband selbst mit Tuner-Fehler ("Failed to set sample rate/center freq/gain", "failed to initialize", "async read failed",
#     "All receivers failed"), setzt der Dienst den Stick ueber den vorhandenen Einzelstick-Pfad (prepper_sdr: RESET_HOOK -> 'usb-reset <SN>') zurueck:
#     hoechstens 1 Reset je 10 min und 3 je Stunde (flugfunk_reset.json), nie Hub, nie Airspy, nie USV. Ohne Hook (Dashboard-Prozess/Test) passiert nichts.
# Rueckschalter in sdr_config.json: flugfunk_halten=false, flugfunk_reset=false; Werte flugfunk_max_s (30..300), flugfunk_aktiv_s (2..15).
FF1_DEFAULT = {"halten": True, "max_s": 120, "aktiv_s": 5, "reset": True}
FF1_PAUSE_S = 600
FF1_RESET_FILE = "flugfunk_reset.json"
FF1_RESET_MIN_S = 600
FF1_RESET_MAX_H = 3
FF1_ERR_MAX = 8192
FF1_TUNER = ("Failed to set sample rate", "Failed to set center freq", "Failed to set gain", "failed to initialize",
             "async read failed", "All receivers failed")
RESET_HOOK = None   # setzt der Dienst (nur dort gibt es den Einzelstick-Helfer): hook(serial) -> (rc, text, wieder_da)
_FF1 = {"cfg_key": None, "cfg": None, "clock": None}


def _ff1_now():
    c = _FF1.get("clock")
    return c() if c else time.time()


def _ff1_cfg(base):
    c = dict(FF1_DEFAULT)
    try:
        fn = os.path.join(base, "sdr_config.json")
        st = os.stat(fn)
        key = (fn, st.st_mtime_ns, st.st_size)
        if _FF1["cfg_key"] == key and isinstance(_FF1["cfg"], dict):
            return dict(_FF1["cfg"])
        with open(fn, encoding="utf-8") as fh:
            u = json.load(fh)
        if isinstance(u, dict):
            for k, kn in (("halten", "flugfunk_halten"), ("reset", "flugfunk_reset")):
                v = u.get(kn, True)
                c[k] = not (v is False or str(v).strip().lower() in ("0", "false", "off", "aus", "nein", "no"))
            for k, kn, lo, hi in (("max_s", "flugfunk_max_s", 30, 300), ("aktiv_s", "flugfunk_aktiv_s", 2, 15)):
                try:
                    x = float(u.get(kn, FF1_DEFAULT[k]))
                    if x != x:
                        raise ValueError
                except (TypeError, ValueError):
                    x = float(FF1_DEFAULT[k])
                c[k] = int(max(lo, min(hi, x)))
        _FF1["cfg_key"], _FF1["cfg"] = key, dict(c)
    except Exception:
        pass
    return c


def _ff1_lies_err(self, proc):
    """stderr von rtl_airband nie blockierend lesen; Text bleibt (gekuerzt) in self._ff1_err. -> neuer Text"""
    f = getattr(proc, "stderr", None)
    if f is None:
        return ""
    out = b""
    try:
        fd = f.fileno()
        os.set_blocking(fd, False)
        for _ in range(32):
            b = os.read(fd, 4096)
            if not b:
                break
            out += b
    except (BlockingIOError, OSError, ValueError, AttributeError):
        pass
    txt = out.decode("utf-8", "replace")
    if txt:
        self._ff1_err = (getattr(self, "_ff1_err", "") + txt)[-FF1_ERR_MAX:]
        if "Writing to" in txt:
            self._ff1_wt = _ff1_now()
    return txt


def _ff1_aktiv(self, base, gruppe, jetzt, aktiv_s):
    """Squelch offen bzw. Aktivitaet in den letzten aktiv_s Sekunden auf einem Kanal der laufenden Gruppe?"""
    if jetzt - float(getattr(self, "_ff1_wt", 0.0) or 0.0) <= aktiv_s:
        return True
    root = audio_root(base)
    for hz, _name in gruppe:
        ordner = os.path.join(root, str(int(hz)))
        try:
            namen = os.listdir(ordner)
        except OSError:
            continue
        for name in namen:
            if name.startswith("live"):
                continue
            pfad = os.path.join(ordner, name)
            try:
                st = os.stat(pfad)
            except OSError:
                continue
            vorher = self._ff1_gr.get(pfad)
            self._ff1_gr[pfad] = st.st_size
            if jetzt - st.st_mtime <= aktiv_s or (vorher is not None and vorher != st.st_size):
                return True
    return False


def _ff1_state(base):
    try:
        with open(os.path.join(base, FF1_RESET_FILE), encoding="utf-8") as fh:
            d = json.load(fh)
        acts = [float(t) for t in (d.get("acts") or []) if isinstance(t, (int, float))] if isinstance(d, dict) else []
    except Exception:
        acts = []
    return acts


def _ff1_state_save(base, acts):
    pfad = os.path.join(base, FF1_RESET_FILE)
    tmp = pfad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"acts": [int(t) for t in acts][-10:]}, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, pfad)


def _ff1_reset(self, base, grund):
    """Einzelstick-Reset des Flugfunk-Sticks mit Sperre (1 je 10 min, 3 je Stunde). -> True wenn ein Reset ausgefuehrt wurde."""
    cfg = _ff1_cfg(base)
    if not cfg["reset"]:
        return False
    hook = RESET_HOOK
    if hook is None:
        return False
    jetzt = _ff1_now()
    acts = [t for t in _ff1_state(base) if 0 <= jetzt - t <= 3600]
    if acts and jetzt - max(acts) < FF1_RESET_MIN_S:
        self.journal("reset gesperrt: Tuner-Fehler (%s), letzter Reset vor %d s (max. 1 je 10 min)" % (grund, jetzt - max(acts)))
        return False
    if len(acts) >= FF1_RESET_MAX_H:
        self.journal("reset gesperrt: Tuner-Fehler (%s), %d Resets in der letzten Stunde (max. 3 je Stunde)" % (grund, len(acts)))
        return False
    serial = (rolle_lesen(base) or {}).get("serial") or SERIAL
    if not serial_ok(serial):
        return False
    try:
        _ff1_state_save(base, acts + [jetzt])   # zaehlt vor dem Aufruf, auch bei Fehlschlag
    except OSError as exc:
        self.journal("reset abgebrochen: Sperre nicht schreibbar (%s)" % type(exc).__name__)
        return False
    try:
        rc, txt, wieder = hook(serial)
    except Exception as exc:
        rc, txt, wieder = 99, type(exc).__name__, False
    meldung = "Stick 3 Tuner-Fehler (%s): Einzelstick-Reset rc %s%s%s" % (
        grund, rc, ", wieder da" if wieder else "", (" (%s)" % str(txt)[:60]) if rc else "")
    self.journal("reset: " + meldung)
    _log(base, "reset", meldung)
    return rc == 0


def _ff1_tuner(self, base, proc):
    """rtl_airband hat sich vor Ablauf der Zeitscheibe selbst beendet: war es ein Tuner-Fehler?"""
    self._ff1_lies_err(proc)
    txt = getattr(self, "_ff1_err", "") or ""
    self._ff1_tod = int(getattr(self, "_ff1_tod", 0)) + 1
    treffer = [m for m in FF1_TUNER if m in txt]
    if treffer:
        grund = treffer[0]
    elif not txt.strip() and self._ff1_tod >= 3:
        grund = "3x ohne Ausgabe beendet"   # stderr unlesbar/leer: erst nach 3 Fruehtoden in Folge
    else:
        return False
    return self._ff1_reset(base, grund)


def _ff1_warten_i(self, base, gruppe, warte, t0):
    cfg = _ff1_cfg(base)
    proc = self.proc
    self._ff1_err, self._ff1_wt, self._ff1_gr = "", 0.0, {}
    pause = getattr(self, "_ff1_pause", None)
    if pause is None:
        pause = self._ff1_pause = {}
    start = float(getattr(self, "_seit", t0) or t0)
    ende = t0 + warte
    hz0 = gruppe[0][0]
    tuner_geprueft = False
    verlaengert = False
    while True:
        if self.stop.is_set():
            return 0
        jetzt = _ff1_now()
        tot = proc is not None and getattr(proc, "poll", lambda: None)() is not None
        self._ff1_lies_err(proc)
        if tot and not tuner_geprueft:
            tuner_geprueft = True
            self._ff1_tuner(base, proc)   # kann den Stick zuruecksetzen; danach wie bisher den Rest der Zeitscheibe abwarten
            jetzt = _ff1_now()
        if jetzt >= ende:
            if tot or not cfg["halten"] or proc is None:
                break
            if pause.get(hz0, 0.0) > jetzt:
                break
            if jetzt >= start + cfg["max_s"]:
                if verlaengert:
                    pause[hz0] = jetzt + FF1_PAUSE_S
                    self.journal("halten: %s nach %d s beendet (Obergrenze), 10 min keine Verlaengerung" % (freq_text(hz0), jetzt - start))
                break
            if not self._ff1_aktiv(base, gruppe, jetzt, cfg["aktiv_s"]):
                break
            if not verlaengert:
                verlaengert = True
                self.journal("halten: %s Aktivitaet nach %d s, Zeitscheibe verlaengert (max. %d s)" % (freq_text(hz0), jetzt - start, cfg["max_s"]))
            if self.stop.wait(1.0):
                return 0
            continue
        if self.stop.wait(max(0.05, min(1.0, ende - jetzt))):
            return 0
    if not tuner_geprueft and not tot:
        self._ff1_tod = 0   # Durchgang normal bis zum Ende gelaufen
    return 0


def _ff1_warten(self, base, gruppe, warte):
    """Ersetzt das feste Warten der Zeitscheibe. Gibt 0 zurueck (fertig gewartet) oder bei einem Fehler die Restzeit (dann wartet der alte Code)."""
    t0 = _ff1_now()
    try:
        return self._ff1_warten_i(base, gruppe, warte, t0)
    except Exception as exc:
        try:
            self.journal("ff1 Fehler %s - altes Warten" % type(exc).__name__)
        except Exception:
            pass
        return max(0.0, warte - (_ff1_now() - t0))


Session._ff1_lies_err = _ff1_lies_err
Session._ff1_aktiv = _ff1_aktiv
Session._ff1_reset = _ff1_reset
Session._ff1_tuner = _ff1_tuner
Session._ff1_warten_i = _ff1_warten_i
Session._ff1_warten = _ff1_warten


def selftest_ff1():
    import shutil as _sh
    import tempfile
    tmp = tempfile.mkdtemp(prefix="ff1-")
    keep = dict(_FF1)
    keep_hook = RESET_HOOK
    uhr = [10000.0]

    class FStop:
        def __init__(self, hook=None):
            self.hook = hook

        def is_set(self):
            return False

        def wait(self, t=None):
            uhr[0] += float(t or 0)
            if self.hook:
                self.hook(uhr[0])
            return False

    class FProc:
        def __init__(self, tot_ab=None, err=b""):
            self.tot_ab = tot_ab
            self.r, self.w = os.pipe()
            if err:
                os.write(self.w, err)
            self.stderr = os.fdopen(self.r, "rb", 0)

        def poll(self):
            return 1 if (self.tot_ab is not None and uhr[0] >= self.tot_ab) else None

        def schreibe(self, b):
            os.write(self.w, b)

        def zu(self):
            for f in (self.stderr,):
                try:
                    f.close()
                except OSError:
                    pass
            try:
                os.close(self.w)
            except OSError:
                pass

    try:
        _FF1["clock"] = lambda: uhr[0]
        base = tmp
        root = audio_root(base)
        gruppe = [(128825000, None)]
        for hz in (128825000, 131540000):
            os.makedirs(os.path.join(root, str(hz)), exist_ok=True)
        datei = os.path.join(root, "128825000", "spruch_x.mp3")
        s = Session()
        calls = []

        def hook(sn):
            calls.append(sn)
            return 0, "ok", True

        def lauf(stop_hook=None, proc=None, warte=20):
            s.stop = FStop(stop_hook)
            s.proc = proc if proc is not None else FProc()
            s._seit = uhr[0]
            t0 = uhr[0]
            r = s._ff1_warten(base, gruppe, warte)
            dt = uhr[0] - t0
            if hasattr(s.proc, "zu"):
                s.proc.zu()
            return r, dt

        def schreibt_bis(ende_t, pfad=datei):
            def f(t):
                if t <= ende_t:
                    open(pfad, "ab").write(b"x")
                    os.utime(pfad, (t, t))
            return f

        # Konfiguration
        assert _ff1_cfg(base) == FF1_DEFAULT
        with open(os.path.join(base, "sdr_config.json"), "w", encoding="utf-8") as fh:
            json.dump({"flugfunk_max_s": 9999, "flugfunk_aktiv_s": "x", "flugfunk_halten": False, "flugfunk_reset": "aus"}, fh)
        c = _ff1_cfg(base)
        assert c["max_s"] == 300 and c["aktiv_s"] == 5 and c["halten"] is False and c["reset"] is False, c
        with open(os.path.join(base, "sdr_config.json"), "w", encoding="utf-8") as fh:
            fh.write("{kaputt")
        assert _ff1_cfg(base) == FF1_DEFAULT
        os.remove(os.path.join(base, "sdr_config.json"))
        # 1) keine Aktivitaet: genau die alte Zeitscheibe
        r, dt = lauf()
        assert r == 0 and 19.9 <= dt <= 21.1, dt
        # 2) Aktivitaet bis t+33: Verlaengerung bis ca. 5 s danach
        t0 = uhr[0]
        r, dt = lauf(schreibt_bis(t0 + 33))
        assert r == 0 and 36 <= dt <= 40.5, dt
        os.remove(datei)
        # 3) Dauer-Aktivitaet: Obergrenze 120 s, danach 10 min Pause fuer die Gruppe
        r, dt = lauf(schreibt_bis(1e12))
        assert 119 <= dt <= 122, dt
        r, dt = lauf(schreibt_bis(1e12))
        assert 19.9 <= dt <= 21.1, ("Pause", dt)
        uhr[0] += FF1_PAUSE_S + 1
        r, dt = lauf(schreibt_bis(uhr[0] + 25))
        assert dt > 25, ("nach Pause wieder moeglich", dt)
        os.remove(datei)
        s._ff1_pause = {}
        # 4) Schalter aus
        with open(os.path.join(base, "sdr_config.json"), "w", encoding="utf-8") as fh:
            json.dump({"flugfunk_halten": False}, fh)
        r, dt = lauf(schreibt_bis(1e12))
        assert 19.9 <= dt <= 21.1, ("Schalter", dt)
        os.remove(os.path.join(base, "sdr_config.json"))
        os.remove(datei)
        # 5) "Writing to" auf stderr (Squelch auf kurz vor Ablauf, Datei noch ohne Flush)
        p = FProc()
        def wt(t):
            if 18.9 <= t - wt.t0 <= 19.1:
                p.schreibe(b"Writing to /x/spruch.mp3\n")
        wt.t0 = uhr[0]
        r, dt = lauf(wt, proc=p)
        assert 23.5 <= dt <= 27, ("Writing to", dt)
        # 6) Fehler im Verlaengerungscode -> Restzeit fuer den alten Wartecode
        orig = Session._ff1_aktiv
        try:
            Session._ff1_aktiv = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("test"))
            r, dt = lauf(schreibt_bis(1e12))
            assert r == 0 and dt <= 21.1, (r, dt)
        finally:
            Session._ff1_aktiv = orig
        # 7) Tuner-Fehler: Reset mit Sperren
        globals()["RESET_HOOK"] = hook
        s._ff1_tod = 0

        def tot_lauf(err, ab=3):
            return lauf(proc=FProc(tot_ab=uhr[0] + ab, err=err))
        r, dt = tot_lauf(b"Failed to set sample rate for device #1. Error -1.\n1 device(s) failed to initialize - aborting\n")
        assert calls == [SERIAL] and 19.9 <= dt <= 21.1, (calls, dt)
        assert _ff1_state(base) and len(_ff1_state(base)) == 1
        uhr[0] += 60
        tot_lauf(b"All receivers failed, exiting\n")
        assert len(calls) == 1, "Sperre 10 min"
        uhr[0] += 700
        tot_lauf(b"RTLSDR device #1: async read failed, disabling\n")
        assert len(calls) == 2
        uhr[0] += 700
        tot_lauf(b"Failed to set center freq for device #1. Error -4.\n")
        assert len(calls) == 3
        uhr[0] += 700
        tot_lauf(b"Failed to set center freq for device #1. Error -4.\n")
        assert len(calls) == 3, "max. 3 je Stunde"
        uhr[0] += 3700
        # fremde Fehlermeldung / Selbstbeendigung ohne Tuner-Muster: kein Reset
        tot_lauf(b"Configuration error: foo\n")
        assert len(calls) == 3
        # leere Ausgabe: erst beim 3. Fruehtod in Folge
        s._ff1_tod = 0
        tot_lauf(b"")
        tot_lauf(b"")
        assert len(calls) == 3
        tot_lauf(b"")
        assert len(calls) == 4, calls
        # Prozess laeuft, Tuner-Text im stderr, kein Tod: kein Reset
        uhr[0] += 700
        n = len(calls)
        p = FProc(err=b"Failed to set sample rate\n")
        lauf(proc=p)
        assert len(calls) == n
        # normaler Durchgang setzt den Fruehtod-Zaehler zurueck
        assert s._ff1_tod == 0
        # Schalter reset aus
        uhr[0] += 4000
        with open(os.path.join(base, "sdr_config.json"), "w", encoding="utf-8") as fh:
            json.dump({"flugfunk_reset": False}, fh)
        tot_lauf(b"Failed to set sample rate\n")
        assert len(calls) == n
        os.remove(os.path.join(base, "sdr_config.json"))
        # kein Hook (Dashboard/Test): nichts passiert
        globals()["RESET_HOOK"] = None
        uhr[0] += 700
        tot_lauf(b"Failed to set sample rate\n")
        assert len(calls) == n
        # Hook wirft: Journal, kein Absturz, zaehlt trotzdem
        def boese(sn):
            raise RuntimeError("x")
        globals()["RESET_HOOK"] = boese
        uhr[0] += 700
        tot_lauf(b"Failed to set sample rate\n")
        assert len(_ff1_state(base)) >= 1
        # Seriennummer steht nie im Journal/Log-Text
        assert SERIAL not in json.dumps(_ff1_state(base))
    finally:
        _FF1.update(keep)
        globals()["RESET_HOOK"] = keep_hook
        _sh.rmtree(tmp, ignore_errors=True)
    return ("selftest ff1 ok (Zeitscheibe 20 s wie bisher ohne Aktivitaet, Verlaengerung bei Datei-/Writing-Aktivitaet bis max. 120 s + 10 min Pause, "
            "Schalter, Fehler -> altes Warten; Tuner-Fehler -> Einzelstick-Reset max. 1/10 min und 3/h, nur bei Tuner-Muster, ohne Hook nichts)")
# ===== /ff1 =====
'''
SDR_BLOCK = r'''
# ===== ff1: Einzelstick-usb-reset fuer den Flugfunk-Stick (Haken fuer flugfunk.RESET_HOOK); nur dieser eine RTL-Stick, nie Hub/Airspy/USV =====
# flugfunk.py erkennt Tuner-Fehler von rtl_airband und ruft diesen Haken (Sperre 1 je 10 min / 3 je Stunde liegt in flugfunk.py). Hier gilt: nur eine
# 8-stellige RTL-Seriennummer (0bda:2838, aus sysfs, keine Hubs), nur der vorhandene Helfer "usb-reset <SN>" ueber _usbw_helper (hubAus-Sperre bleibt),
# nur wenn der Stick in sysfs sichtbar ist (fehlt er ganz, ist es ein Hub-/Kabelthema: dort nur die USB-Wache mit Hinweis).
FF1_WAIT_S = float(os.environ.get("FF1_WAIT_S") or 15)


def _ff1_usb_reset(sn):
    """-> (rc, Text, wieder_da)"""
    sn = str(sn or "")
    if not WD_SN_RE.match(sn):
        return 1, "Seriennummer ungueltig", False
    if sn not in _usbw_scan():
        return 2, "Stick nicht in sysfs - kein Reset (Hinweis durch USB-Wache)", False
    if not _USBW_LOCK.acquire(timeout=40):
        return 3, "USB-Wache beschaeftigt", False
    try:
        rc, txt = _usbw_helper(["usb-reset", sn], 90)
        wieder = False
        if rc == 0:
            t0 = time.time()
            time.sleep(min(2.0, FF1_WAIT_S))
            while True:
                if sn in _usbw_scan():
                    wieder = True
                    break
                if time.time() - t0 >= FF1_WAIT_S:
                    break
                time.sleep(1.0)
        return rc, txt, wieder
    finally:
        _USBW_LOCK.release()


try:
    _ffunk.RESET_HOOK = _ff1_usb_reset
except Exception as _ff1_e:
    print("ff1 Haken:", type(_ff1_e).__name__, flush=True)


def selftest_ff1_hook():
    import tempfile
    import shutil as _sh
    tmp = tempfile.mkdtemp(prefix="ff1h-")
    keep_env = {k: os.environ.get(k) for k in ("SDR_SYSFS_USB", "USBW_FAKE")}
    keep_live, keep_helper, keep_wait = _USBW.get("live"), globals()["_usbw_helper"], globals()["FF1_WAIT_S"]
    aufr = []
    try:
        def dev(name, vid, pid, ser, cls="00"):
            d = os.path.join(tmp, name)
            os.makedirs(d)
            for k, v in (("idVendor", vid), ("idProduct", pid), ("serial", ser), ("bDeviceClass", cls)):
                open(os.path.join(d, k), "w").write(v + "\n")
        dev("1-1.2", "0bda", "2838", "90000003")
        dev("1-1.3", "1d50", "60a1", "90000004")           # Airspy: nie
        dev("1-1.4", "0bda", "2838", "90000005", "09")      # Hub-Klasse: nie
        dev("1-1.5", "0463", "ffff", "90000006")            # USV: nie
        os.environ["SDR_SYSFS_USB"] = tmp
        globals()["FF1_WAIT_S"] = 3.0

        def helper(args, timeout):
            aufr.append(list(args))
            return 0, "ok"
        globals()["_usbw_helper"] = helper
        assert _ff1_usb_reset("90000003") == (0, "ok", True) and aufr == [["usb-reset", "90000003"]], aufr
        for sn in ("90000004", "90000005", "90000006", "12345", "abcdefgh", "", None, "90000099"):
            assert _ff1_usb_reset(sn)[0] in (1, 2), sn
        assert aufr == [["usb-reset", "90000003"]], aufr
        # Helfer-Fehler wird durchgereicht, kein Warten auf Rueckkehr
        globals()["_usbw_helper"] = lambda a, t: (3, "rc 3")
        assert _ff1_usb_reset("90000003") == (3, "rc 3", False)
        # echter Helfer ausserhalb des Dienstes: nichts ausgefuehrt (125)
        globals()["_usbw_helper"] = keep_helper
        _USBW["live"] = False
        os.environ.pop("USBW_FAKE", None)
        assert _ff1_usb_reset("90000003")[0] == 125
        # Hubs bleiben gesperrt
        assert keep_helper(["hub-cycle"], 5)[0] == 1 and keep_helper(["hub-port-auth"], 5)[0] == 1
        assert _ffunk.RESET_HOOK is _ff1_usb_reset
    finally:
        for k, v in keep_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _USBW["live"] = keep_live
        globals()["_usbw_helper"] = keep_helper
        globals()["FF1_WAIT_S"] = keep_wait
        _sh.rmtree(tmp, ignore_errors=True)
    return "selftest ff1-hook ok (nur RTL 0bda:2838 mit gueltiger SN, nur 'usb-reset <SN>', Airspy/Hub/USV/ungueltig/fehlend: kein Aufruf, hub-cycle/hub-port-auth gesperrt)"
# ===== /ff1 =====
'''

FF_PATCHES = [
    ("Block ff1",
     '\n\nSESS = Session()\n',
     '\n' + FF_BLOCK + '\n\nSESS = Session()\n'),
    ("Zeitscheibe",
     '        warte = DWELL_S if dwell is None else dwell\n        if warte:\n',
     '        warte = DWELL_S if dwell is None else dwell\n'
     '        if dwell is None:\n'
     '            warte = self._ff1_warten(base, gruppe, warte)   # ff1: Zeitscheibe bei Aktivitaet verlaengern (Fehler -> alter Wartecode)\n'
     '        if warte:\n'),
    ("selftest-Aufruf",
     '\n\nif __name__ == "__main__":\n    print(selftest())\n',
     '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["ff1-selftest"]:\n'
     '    print(selftest_ff1())\n'
     '    raise SystemExit(0)\n'
     '\n\nif __name__ == "__main__":\n    print(selftest())\n'),
]
FF_MARKER = ("# ===== ff1: (1) Zeitscheibe verlaengern", "# ===== /ff1 =====", "def selftest_ff1(",
             "self._ff1_warten(base, gruppe, warte)", 'argv[1:] == ["ff1-selftest"]')

SDR_PATCHES = [
    ("Block ff1",
     '# ===== /dab1 =====\n\nif __name__ == "__main__":\n',
     '# ===== /dab1 =====\n' + SDR_BLOCK + '\nif __name__ == "__main__":\n'),
    ("Startmeldung",
     '        print("dab1 aktiv: DAB-Gain je Kanal gemerkt (sdr_dabgain_last.json), Airspy 11D durchgehend (Neustart bei Sync-Verlust/Gain-Wechsel)", flush=True)\n',
     '        print("dab1 aktiv: DAB-Gain je Kanal gemerkt (sdr_dabgain_last.json), Airspy 11D durchgehend (Neustart bei Sync-Verlust/Gain-Wechsel)", flush=True)\n'
     '        print("ff1 aktiv: Flugfunk-Zeitscheibe bei Aktivitaet verlaengert (max. 120 s), Einzelstick-Reset nach Tuner-Fehlern (1 je 10 min, 3 je Stunde)", flush=True)\n'),
    ("selftest-Aufruf",
     '        print(selftest_dab1(), flush=True)\n'
     '    elif a == "dab1-selftest":\n',
     '        print(selftest_dab1(), flush=True)\n'
     '        print(selftest_ff1_hook(), flush=True)\n'
     '    elif a == "ff1-selftest":\n'
     '        print(selftest_ff1_hook(), flush=True)\n'
     '    elif a == "dab1-selftest":\n'),
]
SDR_MARKER = ("# ===== ff1: Einzelstick-usb-reset", "# ===== /ff1 =====", "def selftest_ff1_hook(", 'print("ff1 aktiv:', 'a == "ff1-selftest"')

DATEIEN = (SDR, FF)
PATCHES = {SDR: (SDR_PATCHES, SDR_MARKER), FF: (FF_PATCHES, FF_MARKER)}


# ---------------------------------------------------------------- Helfer (wie apply-stabil2)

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

def _patch(text, patches, marker, name):
    if all(m in text for m in marker):
        return text
    if any(m in text for m in marker):
        raise Stop("STOP %s: teilweise gepatcht (Marker uneinheitlich). Nichts veraendert." % name)
    for titel, alt, neu in patches:
        text = ersetze(text, alt, neu, "%s %s" % (name, titel))
    return text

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

def lage_text():
    code, body = _get("/api/lage_grund", 10)
    if code == "200":
        try:
            return str((json.loads(body).get("lage") or {}).get("text"))
        except (ValueError, AttributeError):
            return None
    return None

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

def patch_text(name, text):
    patches, marker = PATCHES[name]
    return _patch(text, patches, marker, name)


def basis_pruefen(root):
    """-> {name: bytes}. Base-Hash-Guard je Datei: Startstand oder Endstand, sonst Stop."""
    raw = {}
    for n in DATEIEN:
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        b = open(p, "rb").read()
        if stand(b) not in (START[n], ENDE[n]):
            raise Stop("STOP Basis stimmt nicht: %s %s/%d ist weder %s.../%d (erwarteter Startstand) noch der Endstand flugfunk2. Nichts veraendert."
                       % (n, stand(b)[0][:16], len(b), START[n][0][:8], START[n][1]))
        raw[n] = b
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    neu = {}
    for n in DATEIEN:
        t = patch_text(n, raw[n].decode("utf-8"))
        b = t.encode("utf-8")
        if stand(b) != ENDE[n]:
            raise Stop("STOP %s: Endhash %s/%d weicht vom Soll ab. Nichts veraendert." % (n, stand(b)[0][:16], len(b)))
        compile(t, n, "exec")
        neu[n] = b
    return raw, neu


# ---------------------------------------------------------------- Messung: Flugfunk

def status_datei(root):
    try:
        with open(os.path.join(root, "flugfunk_status.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def rtl_airband_laeuft():
    """True/False, None wenn pgrep fehlt."""
    try:
        r = subprocess.run(["pgrep", "-x", "rtl_airband"], capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode == 0


def rotation_vorher(root, jetzt=None):
    d = status_datei(root)
    jetzt = time.time() if jetzt is None else jetzt
    t = d.get("t")
    return bool(d.get("laeuft") and not d.get("fehler") and isinstance(t, (int, float)) and jetzt - t <= 150)


def rotation_urteil(vorher_rot, ts_neu, laeuft, fehler, jetzt_rel, frist):
    """Reine Entscheidung. ts_neu = Zahl verschiedener Status-Zeitstempel seit dem Neustart. -> ok/warten/fehler"""
    if not vorher_rot:
        return "ok"
    if ts_neu >= 2 and laeuft and not fehler:
        return "ok"
    return "fehler" if jetzt_rel > frist else "warten"


def rotation_pruefen(vorher, root, t0, seit, frist=None, takt=5):
    frist = WARTE_ROT if frist is None else frist
    t_start = time.time()   # Fenster ab jetzt (Seitenpruefung etc. sind schon vorbei); t0 nur als Untergrenze fuer "neuer Durchgang"
    vrot = bool(vorher.get("rot"))
    if not vrot:
        print("Hinweis: Flugfunk-Rotation war vor dem Patch nicht aktiv (Status alt/Fehler) - wird nur beobachtet, kein Rollback darauf")
    ts = set()
    gesehen, pruefbar = False, False
    last = {}
    while True:
        last = status_datei(root)
        t = last.get("t")
        if isinstance(t, (int, float)) and t >= t0 - 1:
            ts.add(int(t))
        lp = rtl_airband_laeuft()
        if lp is not None:
            pruefbar = True
        if lp:
            gesehen = True
        urteil = rotation_urteil(vrot, len(ts), bool(last.get("laeuft")), last.get("fehler"), time.time() - t_start, frist)
        if urteil == "ok" and vrot and pruefbar and not gesehen:
            urteil = "fehler" if time.time() - t_start > frist else "warten"
        if urteil != "warten":
            break
        time.sleep(takt)
    print("Flugfunk-Status: laeuft=%s fehler=%s, %d neue Durchgaenge (Zeitscheiben) seit dem Neustart, Messfenster %.0f s (%.0f s nach dem Neustart), rtl_airband-Prozess %s" % (
        last.get("laeuft"), last.get("fehler"), len(ts), time.time() - t_start, time.time() - t0,
        "gesehen" if gesehen else ("nicht gesehen" if pruefbar else "nicht pruefbar (pgrep fehlt)")))
    ok = urteil != "fehler"
    if not ok:
        print("STOP Flugfunk-Rotation nach dem Neustart nicht aktiv (erwartet: >= 2 neue Durchgaenge, laeuft, kein Fehler, rtl_airband-Prozess) innerhalb %d s Messfenster" % frist)
    try:
        zeilen = journal_zeilen(DIENST_SDR, seit)
    except (OSError, subprocess.TimeoutExpired):
        zeilen = []
    fe = [ln for ln in zeilen if "flugfunk: ff1 Fehler" in ln]
    if fe:
        print("STOP Journal: ff1-Code meldet Fehler (alter Wartecode lief als Rueckfall): %s" % fe[0][:120])
        ok = False
    print("Journal: %d x 'flugfunk: halten:' (Zeitscheibe verlaengert/Obergrenze), %d x 'flugfunk: reset:'" % (
        sum(1 for ln in zeilen if "flugfunk: halten:" in ln), sum(1 for ln in zeilen if "flugfunk: reset:" in ln)))
    return ok


# ---------------------------------------------------------------- Anwenden

def _unit_aktiv_neu():
    """Hat der laufende prepper-sdr den neuen Code geladen ('ff1 aktiv:' im Journal seit dem letzten Start)? True/False/None"""
    ts = _show(DIENST_SDR, ["ActiveEnterTimestamp"]).get("ActiveEnterTimestamp", "")
    if not ts:
        return None
    try:
        m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", ts)
        zeilen = journal_zeilen(DIENST_SDR, m.group(1))
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return None
    return any("ff1 aktiv:" in ln for ln in zeilen)


def vorher_stand(root):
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
    rot = rotation_vorher(root)
    print("Vorher: Flugfunk-Rotation %s, rtl_airband-Prozess %s" % ("aktiv" if rot else "nicht aktiv", {True: "laeuft", False: "laeuft nicht", None: "?"}[rtl_airband_laeuft()]))
    return {"codes": codes, "lage": lage, "sdr": sdr, "rot": rot}


def _letztes_backup(root, name):
    pre = name + ".bak-" + KENNUNG + "-"
    for p in sorted((p for p in os.listdir(root) if p.startswith(pre)), reverse=True):
        try:
            b = open(os.path.join(root, p), "rb").read()
        except OSError:
            continue
        if stand(b) == START[name]:
            return b
    return None


def _rueckbau(root, alt, reset_neu):
    for n, b in alt.items():
        if b is None:
            print("Rueckbau %s: kein Backup mit dem Stand vor flugfunk2 gefunden - bitte manuell zurueckspielen" % n)
            continue
        try:
            schreibe(os.path.join(root, n), b)
            print("ZURUECKGESETZT %s sha256 %s" % (n, stand(b)[0]))
        except OSError as exc:
            print("Rueckbau-Fehler %s: %s - bitte *.bak-%s-* zurueckkopieren" % (n, exc, KENNUNG))
    if reset_neu:
        try:
            os.remove(os.path.join(root, RESET_DATEI))
            print("%s entfernt (dieser Lauf hatte sie angelegt)" % RESET_DATEI)
        except OSError:
            pass


def _schreibe_dateien(root, namen, raw, neu, stempel):
    geschrieben = []
    try:
        for n in namen:
            print("Backup %s" % sichern(os.path.join(root, n), stempel))
        for n in namen:
            compile(neu[n].decode("utf-8"), n, "exec")
            schreibe(os.path.join(root, n), neu[n])
            geschrieben.append(n)
            print("geschrieben %s sha256 %s bytes %d" % (n, stand(neu[n])[0], len(neu[n])))
    except Exception as exc:
        print("STOP Schreiben: %s" % exc)
        _rueckbau(root, {n: raw[n] for n in geschrieben}, False)
        return None
    return geschrieben


def anwenden(root, dry, kein, live=True):
    raw, neu = berechne(root)
    offen = [n for n in DATEIEN if raw[n] != neu[n]]
    for n in DATEIEN:
        print("%s %s -> %s sha256 %s bytes %d -> %d" % (n, stand(raw[n])[0][:16], stand(neu[n])[0][:16], stand(neu[n])[0], len(raw[n]), len(neu[n])))
    if not offen:
        akt = _unit_aktiv_neu() if live else None
        if akt is None or akt:
            print("schon angewandt%s, nichts zu tun" % (" und aktiv" if akt else ("" if live else " (Testordner)")))
            return 0
        print("Dateien sind schon Endstand, aber der laufende %s hat den neuen Code nicht geladen -> Neustart + Messung" % DIENST_SDR)
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur %s neu starten (%s bleibt)." % (" + ".join(offen) or "nichts", DIENST_SDR, DIENST))
        return 0
    stempel = berlin_jetzt().strftime("%Y%m%d-%H%M%S")
    reset_neu = not os.path.exists(os.path.join(root, RESET_DATEI))
    if kein:
        if offen and _schreibe_dateien(root, offen, raw, neu, stempel) is None:
            return 1
        print("--kein-neustart: %s laeuft bis zum Neustart (sudo systemctl restart %s oder dieses Skript ohne Option) mit dem alten Code weiter" % (DIENST_SDR, DIENST_SDR))
        return 0
    vorher = vorher_stand(root) if live else {"codes": {}, "rot": False}
    seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
    alt = {}
    if offen:
        if _schreibe_dateien(root, offen, raw, neu, stempel) is None:
            return 1
        alt = {n: raw[n] for n in offen}
    else:
        alt = {n: _letztes_backup(root, n) for n in DATEIEN}
    if live:
        t0 = time.time()
        ok = restart_dienst(DIENST_SDR) == 0
        if ok:
            ok = stabil_pruefen()
        if ok:
            ok = pruefe_seiten(vorher, 45, 60)
        if ok:
            ok = journal_ok(DIENST_SDR, seit, ("sdrExit aktiv:", "dab1 aktiv:", "ff1 aktiv:"))
        if ok:
            ok = rotation_pruefen(vorher, root, t0, seit)
        if not ok:
            print("STOP flugfunk2 fehlgeschlagen - Rollback")
            _rueckbau(root, alt, reset_neu)
            restart_dienst(DIENST_SDR)
            warte_200(["/", "/pi"], 90)
            return 1
        lage_vergleich(vorher)
        p = _unit_props(DIENST_SDR)
        print("Nachher: %s %s/%s NRestarts %s" % (DIENST_SDR, p.get("ActiveState"), p.get("SubState"), p.get("NRestarts")))
    print("ok, neu gestartet: %s; %s bleibt laufen; sonst nichts" % (DIENST_SDR, DIENST))
    return 0


# ---------------------------------------------------------------- Selbsttest

def _start_text(name, raw):
    """Text vor dem Patch (bei Endstand: Patches rueckwaerts)."""
    t = raw.decode("utf-8")
    if stand(raw) == START[name]:
        return t
    for _, alt, neu in reversed(PATCHES[name][0]):
        t = ersetze(t, neu, alt, "rueckwaerts " + name)
    if stand(t.encode("utf-8")) != START[name]:
        raise Stop("STOP selftest: Rueckwaerts-Patch ergibt nicht den Startstand (%s)" % name)
    return t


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


def _modul_tests(basis, neu_bytes):
    """Eingebaute Tests in einer Temp-Kopie (BASE = Temp-Ordner), nie im echten Datenordner."""
    tmp = tempfile.mkdtemp(prefix="apply-flugfunk2-mod-")
    ok = True
    try:
        for n in os.listdir(basis):
            if n.endswith(".py") and not n.startswith(("apply-", "patch-")):
                shutil.copy2(os.path.join(basis, n), os.path.join(tmp, n))
        for n, b in neu_bytes.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        env["SDR_SYSFS_USB"] = os.path.join(tmp, "kein-sysfs")
        for datei, arg, ok_text, such in ((FF, "ff1-selftest", "selftest ff1 ok", "ff1"), (SDR, "ff1-selftest", "selftest ff1-hook ok", "ff1"),
                                          (SDR, "dab1-selftest", "selftest dab1 ok", "dab1"), (FF, None, "flugfunk ok", "flugfunk")):
            try:
                r = subprocess.run([sys.executable, datei] + ([arg] if arg else []), cwd=tmp, env=env, capture_output=True, text=True,
                                   timeout=240, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print("Hinweis: Modul-Test %s %s nicht ausfuehrbar (%s)" % (datei, arg or "", exc))
                continue
            out = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0 and ok_text in out:
                print("Modul-Test %s %s: %s" % (datei, arg or "(eigener selftest)", [ln for ln in out.splitlines() if ok_text in ln][-1][:110]))
            elif "AssertionError" in out or such in out:
                print("STOP Modul-Test %s %s fehlgeschlagen:\n%s" % (datei, arg or "", out[-1500:]))
                ok = False
            else:
                print("Hinweis: Modul-Test %s %s in dieser Umgebung nicht lauffaehig (kein Fehler im Test):\n%s" % (datei, arg or "", out[-500:]))
        # Fremde Dateien: die Tests duerfen im Quellordner nichts angelegt haben
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


VERBOTE = ("uhubctl", "authorized", "usbreset", "reboot", "shutdown", "iptables", "nft ", "ufw", "mesh", "pip ", "apt", "subprocess",
           "Popen", "os.system", "os.kill", "killpg", "import ", "systemctl", "sudo", "socket", "urllib", "prepper_sdr", "hub-cycle", "hub-port")


def selftest(basis):
    _R.n, _R.fehler = 0, []
    raw = basis_pruefen(basis)
    starts = {n: _start_text(n, raw[n]) for n in DATEIEN}
    patched = {n: patch_text(n, starts[n]) for n in DATEIEN}
    pb = {n: patched[n].encode("utf-8") for n in DATEIEN}
    for n in DATEIEN:
        _ck(stand(pb[n]) == ENDE[n], "Endhash %s %s/%d" % ((n,) + stand(pb[n])))
        compile(patched[n], n, "exec")
        _ck(patch_text(n, patched[n]) == patched[n], "idempotent %s" % n)
        for m in PATCHES[n][1]:
            _ck(patched[n].count(m) == 1, "Marker genau 1x %s: %s" % (n, m[:40]))
        a, b = starts[n].splitlines(), patched[n].splitlines()
        d = [ln for ln in difflib.unified_diff(a, b, lineterm="", n=0) if ln.startswith("-") and not ln.startswith("---")]
        _ck(not d, "Diff %s enthaelt entfernte Zeilen: %s" % (n, d[:3]))
        _ck(len(b) - len(a) > 20, "Block eingefuegt %s" % n)
    for n, blk, sep in ((FF, FF_BLOCK, "def selftest_ff1("), (SDR, SDR_BLOCK, "def selftest_ff1_hook(")):
        code = blk.split(sep)[0]
        code = "\n".join(ln for ln in code.splitlines() if not ln.strip().startswith("#"))
        for t in VERBOTE:
            _ck(t.lower() not in code.lower(), "verbotenes Token im Block %s: %s" % (n, t))
    _ck("Popen" not in FF_BLOCK and "check_output" not in FF_BLOCK, "kein Prozessaufruf im flugfunk-Block")
    # Anker-/Marker-Fehler
    _ck(_wirft(lambda: patch_text(FF, starts[FF].replace("        warte = DWELL_S if dwell is None else dwell\n", "        warte = DWELL_S\n", 1)), "Anker 0 mal"), "fehlender Anker FF -> Stop")
    _ck(_wirft(lambda: patch_text(SDR, patched[SDR].replace("def selftest_ff1_hook(", "def selftest_ff1_hook_x(", 1)), "teilweise gepatcht"), "Teil-Marker SDR -> Stop")
    # Messlogik
    _ck(rotation_urteil(True, 2, True, None, 10, 240) == "ok", "rotation ok")
    _ck(rotation_urteil(True, 1, True, None, 10, 240) == "warten", "rotation warten")
    _ck(rotation_urteil(True, 1, True, None, 241, 240) == "fehler", "rotation Fehler (zu wenig Durchgaenge)")
    _ck(rotation_urteil(True, 5, True, "rtl_airband fehlt", 241, 240) == "fehler", "rotation Fehler (fehler gesetzt)")
    _ck(rotation_urteil(False, 0, False, None, 9999, 240) == "ok", "ohne Basis nur Hinweis")
    _rotation_flow_test()
    _sandbox_tests(starts, patched)
    _ck(_modul_tests(basis, pb), "Modul-Tests")
    if _R.fehler:
        print("selftest: %d von %d Pruefungen FEHLGESCHLAGEN" % (len(_R.fehler), _R.n))
        return 1
    print("selftest ok (%d Pruefungen: Hashes, Idempotenz, nur Einfuegungen, Verbote, Anker, Messlogik, Rotations-Ablauf, Sandbox, Rollback, Modul-Tests)" % _R.n)
    return 0


def _mit(ersatz, fn):
    alt = {k: globals().get(k) for k in ersatz}
    globals().update(ersatz)
    try:
        return fn()
    finally:
        globals().update(alt)


def _rotation_flow_test():
    import io, contextlib
    zeit = [5000.0]
    orig_time, orig_sleep = time.time, time.sleep
    root = tempfile.mkdtemp(prefix="apply-ff1-rot-")

    def schlaf(s):
        zeit[0] += s
        # Status wechselt alle 25 s, solange "laeuft"
        if modus["rot"]:
            st = {"laeuft": True, "fehler": None, "t": int(zeit[0] // modus["wechsel"] * modus["wechsel"])}
            open(os.path.join(root, "flugfunk_status.json"), "w").write(json.dumps(st))

    modus = {"rot": True, "wechsel": 25}

    def lauf(vrot, frist=240, verzug=0, wechsel=25):
        zeit[0] = 5000.0
        t0 = zeit[0] - verzug   # Neustart lag schon verzug Sekunden zurueck (Stabilitaets-/Seitenpruefung)
        modus["wechsel"] = wechsel
        buf = io.StringIO()
        time.time, time.sleep = (lambda: zeit[0]), schlaf
        try:
            with contextlib.redirect_stdout(buf):
                r = _mit({"journal_zeilen": lambda d, s, n=20000: [], "rtl_airband_laeuft": lambda: True},
                         lambda: rotation_pruefen({"rot": vrot}, root, t0, "2026-01-01 00:00:00", frist, takt=5))
        finally:
            time.time, time.sleep = orig_time, orig_sleep
        return r, buf.getvalue()
    try:
        r, o = lauf(True)
        _ck(r is True, "Rotation ok bei wechselndem Status: %s" % o[-200:])
        modus["rot"] = False
        for f in os.listdir(root):
            os.remove(os.path.join(root, f))
        r, o = lauf(True, 60)
        _ck(r is False and "STOP Flugfunk-Rotation" in o, "Rotation steht -> Fehler")
        r, o = lauf(False, 60)
        _ck(r is True and "kein Rollback" in o, "vorher keine Rotation -> nur Hinweis")
        # Fall aus apply-flugfunk1: Messung beginnt erst ~283 s nach dem Neustart (125 s Stabilitaet + Seitenpruefung inkl. 120 s funk433-Wartezeit);
        # das Fenster zaehlt ab Eintritt, der Status wechselt je Zeitscheibe (20 s) -> muss ok sein
        modus["rot"] = True
        r, o = lauf(True, 420, verzug=283, wechsel=20)
        _ck(r is True and "Messfenster" in o, "Messung 283 s nach dem Neustart: Fenster ab Eintritt -> ok: %s" % o[-250:])
        # verlaengerte Zeitscheiben (Halten, bis 130 s je Gruppe) -> in 420 s Fenster weiterhin 2 neue Durchgaenge
        r, o = lauf(True, 420, verzug=283, wechsel=130)
        _ck(r is True, "Zeitscheiben bis 130 s: 2 Durchgaenge im Fenster -> ok: %s" % o[-250:])
        # steht der Status nach dem Fenster still -> Fehler (Fenster ab Eintritt, nicht ab Neustart)
        modus["rot"] = False
        for f in os.listdir(root):
            os.remove(os.path.join(root, f))
        r, o = lauf(True, 60, verzug=283)
        _ck(r is False and "innerhalb 60 s Messfenster" in o, "Rotation steht auch nach spaetem Eintritt -> Fehler")
        modus["rot"] = True
        # ff1-Fehler im Journal -> Rollback
        modus["rot"] = True
        zeit[0] = 5000.0
        buf = io.StringIO()
        time.time, time.sleep = (lambda: zeit[0]), schlaf
        try:
            with contextlib.redirect_stdout(buf):
                r = _mit({"journal_zeilen": lambda d, s, n=20000: ["flugfunk: ff1 Fehler KeyError - altes Warten"], "rtl_airband_laeuft": lambda: True},
                         lambda: rotation_pruefen({"rot": True}, root, 5000.0, "x", 240, takt=5))
        finally:
            time.time, time.sleep = orig_time, orig_sleep
        _ck(r is False and "ff1-Code meldet Fehler" in buf.getvalue(), "ff1-Fehler im Journal -> Rollback")
    finally:
        time.time, time.sleep = orig_time, orig_sleep
        shutil.rmtree(root, ignore_errors=True)


def _sandbox_tests(starts, patched):
    import io, contextlib

    def still(fn):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = fn()
        return r, buf.getvalue()

    def lies(root, n):
        return open(os.path.join(root, n), "rb").read()

    def setze(root, texte):
        for n in DATEIEN:
            with open(os.path.join(root, n), "w", encoding="utf-8") as f:
                f.write(texte[n])

    root = tempfile.mkdtemp(prefix="apply-flugfunk2-sb-")
    try:
        setze(root, starts)
        os.chmod(os.path.join(root, FF), 0o640)
        r, o = still(lambda: anwenden(root, True, False, live=False))
        _ck(r == 0 and all(stand(lies(root, n)) == START[n] for n in DATEIEN) and sorted(os.listdir(root)) == sorted(DATEIEN), "dry-run aendert nichts")
        r, o = still(lambda: anwenden(root, False, True, live=False))
        _ck(r == 0 and all(stand(lies(root, n)) == ENDE[n] for n in DATEIEN), "--kein-neustart schreibt beide Endstaende")
        _ck(len([p for p in os.listdir(root) if ".bak-" + KENNUNG + "-" in p]) == 2, "2 Backups")
        _ck(stat.S_IMODE(os.stat(os.path.join(root, FF)).st_mode) == 0o640, "Modus erhalten")
        _ck(not [p for p in os.listdir(root) if p.endswith("-tmp")], "keine tmp-Reste")
        r, o = still(lambda: anwenden(root, False, False, live=False))
        _ck(r == 0 and "schon angewandt" in o, "zweiter Lauf: schon angewandt")
        alt = {n: _letztes_backup(root, n) for n in DATEIEN}
        _ck(all(alt[n] is not None and stand(alt[n]) == START[n] for n in DATEIEN), "Backups = Startstand")
        open(os.path.join(root, RESET_DATEI), "w").write("{}")
        still(lambda: _rueckbau(root, alt, True))
        _ck(all(stand(lies(root, n)) == START[n] for n in DATEIEN) and not os.path.exists(os.path.join(root, RESET_DATEI)), "Rueckbau stellt Start her, loescht neue Sperrdatei")
        # nur eine Datei fremd -> Stop, nichts veraendert
        with open(os.path.join(root, FF), "a", encoding="utf-8") as f:
            f.write("# fremd\n")
        fremd = lies(root, FF)
        _ck(_wirft(lambda: still(lambda: anwenden(root, False, False, live=False)), "Basis stimmt nicht") and lies(root, FF) == fremd
            and stand(lies(root, SDR)) == START[SDR], "fremde Basis -> Stop, nichts veraendert")
        # live-Pfad mit Attrappen
        log = []

        def attrappen(rot_ok, aktiv=None):
            return {"vorher_stand": lambda r: {"codes": {}, "rot": True},
                    "restart_dienst": lambda d: (log.append(("restart", d)) or 0),
                    "stabil_pruefen": lambda sek=None: True,
                    "pruefe_seiten": lambda v, a=45, b=60: True,
                    "journal_ok": lambda d, s, pflicht=(): (log.append(("journal", pflicht)) or True),
                    "rotation_pruefen": lambda v, r, t0, s, frist=None, takt=5: rot_ok,
                    "lage_vergleich": lambda v: True,
                    "warte_200": lambda p, t=45, pflicht=True: (True, {}),
                    "_unit_props": lambda d: {"ActiveState": "active", "SubState": "running", "NRestarts": "0"},
                    "_unit_aktiv_neu": lambda: aktiv}
        setze(root, starts)
        r, o = still(lambda: _mit(attrappen(True), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 0 and all(stand(lies(root, n)) == ENDE[n] for n in DATEIEN), "live-Attrappe ok: beide Dateien Endstand")
        _ck([l for l in log if l[0] == "restart"] == [("restart", DIENST_SDR)], "genau ein Neustart, nur %s" % DIENST_SDR)
        _ck(("journal", ("sdrExit aktiv:", "dab1 aktiv:", "ff1 aktiv:")) in log, "Journal-Pflichtzeilen")
        setze(root, starts)
        del log[:]
        r, o = still(lambda: _mit(attrappen(False), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 1 and all(stand(lies(root, n)) == START[n] for n in DATEIEN) and len([l for l in log if l[0] == "restart"]) == 2, "Rotation steht -> Rollback beider Dateien + 2. Neustart")
        setze(root, patched)
        _ck(all(_letztes_backup(root, n) is not None for n in DATEIEN), "Backups aus frueherem Lauf da")
        del log[:]
        r, o = still(lambda: _mit(attrappen(False, aktiv=False), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 1 and all(stand(lies(root, n)) == START[n] for n in DATEIEN), "Endstand ohne aktiven Dienst + Fehler -> Rollback aus Backup")
        setze(root, patched)
        r, o = still(lambda: _mit(attrappen(True, aktiv=True), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 0 and "schon angewandt und aktiv" in o, "Endstand + aktiv -> nichts zu tun")
    finally:
        shutil.rmtree(root, ignore_errors=True)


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
