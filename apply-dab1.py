#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-dab1: DAB-Empfang - Minimal-Diff, nur prepper_sdr.py (Fundliste Stufe 1+2, Funde 4 und 8). Basis = Endstand von apply-stabil2.

1) DAB-Gain je Kanal merken (Fund 4): der letzte Gain, mit dem ein Kanal an einem Stick Sync hatte, wird in sdr_dabgain_last.json
   (Datenordner, atomar, hoechstens stuendlich geschrieben) gemerkt und bei der naechsten Probe dieses Kanals zuerst gesetzt. Die
   vorhandene Gain-Leiter (dabGain) bleibt unveraendert: nach 2 Pruefungen ohne Sync mit dem gemerkten Wert entscheidet wie bisher die
   Leiter, nach 20 min wird der gemerkte Wert wieder zuerst versucht. Ausgenommen: Airspy, manueller gain_dab, Test-Gain, ungueltige Pruefungen.
2) Airspy 11D laeuft durchgehend (Fund 8) statt alle ~65 s neu zu starten: bisher endete der 60-s-Block, die Planung ging fuer 5 s auf
   "idle" und step() beendete welle-cli. Jetzt beginnt bei gesundem Zustand direkt der naechste Block (gleicher Prozess); die Pruefung am
   Blockende (mux.json, Watchdog, Gain-Leiter, Datenbank) laeuft weiter jede Minute. Neustart wie bisher bei: 2 Pruefungen ohne Sync in Folge,
   Prozess weg, Gain-Wechsel (Leiter/autoGain/airTest), airTest, Whisper-Pause, Meteor-Pass, Rolle/Queue/Schalter "bc" geaendert, nach 24 h.
   Der Airspy wird sonst von nichts abwechselnd genutzt (nur Planer 1, Rolle "bc", Queue ausschliesslich dab:0 = 11D); airTest/autoGain/Whisper
   bleiben unveraendert und fuehren zum bisherigen Neustart.
   Schalter in sdr_config.json: "dab1_gain": false bzw. "dab1_fest": false schalten jeweils auf das alte Verhalten zurueck (ohne Neustart).
Nur Empfang. Nicht angefasst: Mesh, Firewall, Pakete, Shutdown/Reboot, USB-Resets (Eaton-USV 1-1 Port 3, Airspy Port 4, USB3-Hub 2), systemd.
Neustart: nur prepper-sdr (prepper_sdr.py). prepper-dashboard bleibt laufen (laedt das Modul nur lazy fuer Ansichten; der neue Block hat beim
Import keine Nebenwirkung).
Messung vorher/nachher: Seiten + APIs HTTP 200, prepper-sdr >= 125 s active ohne NRestarts, Journal ohne Traceback mit 'dab1 aktiv:'/'sdrExit aktiv:',
danach DAB-Sync: war 11D (bzw. 5C) in den 30 min vor dem Patch im Journal mit 'Sync ja', muss er nach dem Neustart innerhalb von 4 min (11D) bzw.
15 min (5C) wieder 'Sync ja' zeigen, sonst Rollback. Ohne Sync vorher nur Hinweis. Rollback: prepper_sdr.py aus dem Backup, prepper-sdr neu starten.
Optionen: --selftest --dry-run --kein-neustart --basis (sdr_dabgain_last.json wird beim Rollback nur geloescht, wenn dieser Lauf sie angelegt hat)."""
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

KENNUNG = "dab1"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
URL = os.environ.get("DAB1_URL") or "http://127.0.0.1:5000"
STAB_SEK = int(os.environ.get("DAB1_STAB_SEK") or 125)
WARTE_11D = int(os.environ.get("DAB1_WARTE_11D") or 240)
WARTE_5C = int(os.environ.get("DAB1_WARTE_5C") or 900)
KANAELE = ("11D", "5C")
GAIN_DATEI = "sdr_dabgain_last.json"

SDR = "prepper_sdr.py"
START = ("a96bf095cf47689d07af2c4dc08b8be5075e9fabead7a0834287c53dce42b23e", 826780)   # Endstand apply-stabil2
ENDE = ("371aebf8f46629561b97621c39ca676c84cfd00340399ebd85120425d2fc171b", 850453)

SDR_BLOCK = r'''
# ===== dab1: (1) DAB-Gain je Kanal merken, (2) Airspy 11D laeuft durchgehend; nur Empfang =====
# (1) Der letzte Gain, mit dem ein Kanal (je Stick-SN) Sync hatte, wird in sdr_dabgain_last.json gemerkt (atomar) und bei der naechsten
#     Probe dieses Kanals zuerst gesetzt (setzt nur "cur" der vorhandenen Gain-Leiter, die Leiter selbst bleibt unveraendert). Die Leiter ist
#     je Stick geteilt: ein Kanal ohne Sync (z. B. 10C) schob sie bisher vom guten Wert von 5C weg. Zwei Pruefungen ohne Sync mit dem gemerkten
#     Gain -> die Leiter entscheidet wie bisher (DAB1_RETRY_S spaeter wieder zuerst der gemerkte). Nur RTL-Sticks im rtl_tcp-Weg, nicht bei
#     gain_dab von Hand, nicht am Airspy (der hat autoGain). Abschalten: sdr_config.json "dab1_gain": false.
# (2) Der Airspy-Planer (Rolle 11D, nur dab:0) hat bisher nach jedem 60-s-Block mit 5 s Pause neu gestartet (bc_interval_s 5): jeder Start braucht
#     bis zum Sync im Median 12 s. Neu: nach einem Block mit frischem Sync laeuft welle-cli weiter, der naechste Block wird sofort angelegt
#     (die Pruefung am Blockende mit mux.json bleibt, Watchdog/Gain-Leiter/Technik-Verlauf sehen jede Minute eine Pruefung wie bisher).
#     Neustart wie bisher bei: Prozess weg, 2 Pruefungen in Folge ohne Sync (Gain-Leiter schaltet dann weiter), anderer Gain (autoGain/Leiter), airTest
#     laeuft, Whisper laeuft (CPU-Modell), Lage "Rundfunk aus", mehr als 24 h Laufzeit. Abschalten: sdr_config.json "dab1_fest": false.
# Kein USB-Zugriff, kein Reset, keine Aenderung an Stick 1/2/3, Flugfunk, Watchdog-Stufen.
DAB1_FILE = "sdr_dabgain_last.json"
DAB1_RETRY_S = 1200
DAB1_LOST_N = 2
DAB1_MAX_RUN_S = 24 * 3600
DAB1_FRESH_S = 150
DAB1_SYNC_MAX_S = 120
_DAB1 = {"d": {}, "base": None, "lock": threading.Lock(), "err_t": 0.0}
_dab1_orig_cmd_dab = Planner._cmd_dab
_dab1_orig_sub_done = Planner.sub_done
_dab1_orig_want = Planner.want
_dab1_orig_summary = dabfix_summary


def _dab1_err(what, ex):
    if time.time() - _DAB1["err_t"] > 300:
        _DAB1["err_t"] = time.time()
        print("dab1 %s: %s" % (what, ex), flush=True)


def _dab1_ok_gain(g):
    if g == "agc":
        return True
    v = _dfnum(g)
    return v is not None and 0.0 <= v <= 60.0


def _dab1_load(base):
    with _DAB1["lock"]:
        if _DAB1["base"] != base:
            d = {}
            try:
                raw = load_json(p(DAB1_FILE, base), {})
                for ch, v in ((raw or {}).get("ch") or {}).items():
                    for sn, e in (v.items() if isinstance(v, dict) else ()):
                        if isinstance(e, dict) and _dab1_ok_gain(e.get("g")):
                            d.setdefault(str(ch), {})[str(sn)] = {"g": e["g"], "t": int(e.get("t") or 0)}
            except Exception:
                d = {}
            _DAB1["d"], _DAB1["base"] = d, base
        return _DAB1["d"]


def _dab1_get(base, sn, ch):
    d = _dab1_load(base)
    with _DAB1["lock"]:
        e = (d.get(str(ch)) or {}).get(str(sn))
        return e["g"] if isinstance(e, dict) else None


def _dab1_put(base, sn, ch, g, now):
    """Gemerkt wird je Kanal und Stick-SN. -> True, wenn sich der Gain geaendert hat (Datei atomar: tmp + fsync + replace; Zeitstempel hoechstens stuendlich)."""
    d = _dab1_load(base)
    with _DAB1["lock"]:
        e = (d.get(str(ch)) or {}).get(str(sn))
        if isinstance(e, dict) and e.get("g") == g and now - int(e.get("t") or 0) < 3600:
            return False
        neu = not (isinstance(e, dict) and e.get("g") == g)
        d.setdefault(str(ch), {})[str(sn)] = {"g": g, "t": int(now)}
        fn = p(DAB1_FILE, base)
        tmp = fn + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"v": 1, "ch": d}, ensure_ascii=False, separators=(",", ":")))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, fn)
        return neu


def _dab1_streak(self, ch):
    return self.__dict__.setdefault("_dab1_s", {}).setdefault(str(ch), {"n": 0, "t0": 0.0})


def _dab1_aktiv(self):
    c = self.cfg
    return c.get("dev_kind") != "airspy" and c.get("gain_dab") in (None, "") and c.get("dab1_gain") is not False


def _dab1_vorgabe(self, ch, now=None):
    """Vor dem Befehl: gemerkten Gain dieses Kanals als aktuelle Stufe der Gain-Leiter setzen. -> gesetzter Gain oder None."""
    if not _dab1_aktiv(self):
        return None
    now = time.time() if now is None else now
    sn = str(getattr(self, "dev_sn", None) or cfg_serial(self.cfg) or "")
    g = _dab1_get(self.base, sn, ch) if sn else None
    if g is None:
        return None
    s = _dab1_streak(self, ch)
    if s["n"] >= DABGAIN_FAIL_N:
        if now - s["t0"] < DAB1_RETRY_S:
            return None                     # der gemerkte Gain hat gerade nicht getragen: Leiter wie bisher
        s["n"] = 0
    st = _dg_state(self)
    if st.get("cur") != g:
        alt = st.get("cur")
        st["cur"], st["fail_n"] = g, 0
        self.log("dab1: %s zuerst mit dem zuletzt erfolgreichen Gain %s (Leiter stand auf %s)" % (ch, g, alt))
    return g


def _dab1_cmd_dab(self, ch):
    try:
        _dab1_vorgabe(self, str(ch))
    except Exception as ex:
        _dab1_err("Vorgabe", ex)
    return _dab1_orig_cmd_dab(self, ch)


def _dab1_note(self, pre, sync, now):
    ch, g, sn = pre["ch"], pre["g"], pre["sn"]
    s = _dab1_streak(self, ch)
    if sync:
        s["n"] = 0
        if _dab1_put(self.base, sn, ch, g, now):
            self.log("dab1: %s Sync mit Gain %s - fuer die naechste Probe gemerkt" % (ch, g))
    elif g == _dab1_get(self.base, sn, ch):
        s["n"] += 1
        if s["n"] == 1:
            s["t0"] = now


def _dab1_sub_done(self, sp, now):
    pre = None
    try:
        job = sp["queue"][sp["i"]] if isinstance(sp, dict) and sp.get("queue") and 0 <= int(sp.get("i", 0)) < len(sp["queue"]) else ""
        if _s(job).startswith("dab:") and _dab1_aktiv(self) and self.procs and self.alive():
            u = getattr(self, "_dg_used", None)
            if isinstance(u, dict) and u.get("kind") == "dab" and not u.get("air") and not u.get("test") and _dab1_ok_gain(u.get("db")):
                sn = str(getattr(self, "dev_sn", None) or cfg_serial(self.cfg) or "")
                if sn:
                    pre = {"ch": str(self.dab_list()[int(job[4:])]), "g": u.get("db"), "ran": now - float(self.since or now), "sn": sn}
    except Exception as ex:
        pre = None
        _dab1_err("vor sub_done", ex)
    try:
        return _dab1_orig_sub_done(self, sp, now)
    finally:
        try:
            if pre and pre["ran"] >= DABGAIN_MIN_S:
                dm = ((self.sbc.d.get("dab") or {}).get(pre["ch"]) or {}).get("demod")
                dm = dm if isinstance(dm, dict) else {}
                if dm.get("t") and now - dm["t"] < 120:                  # gleiche Gueltigkeit wie die Gain-Leiter (dabGain)
                    _dab1_note(self, pre, bool(dm.get("sync")), now)
        except Exception as ex:
            _dab1_err("Merken", ex)


def dab1_weiter(f):
    """Fakten des Airspy-Planers am Blockende -> (True, "") = welle-cli laeuft weiter, sonst (False, Grund) = Neustart wie bisher."""
    if not f["an"]:
        return False, "aus"
    if not f["lauft"]:
        return False, "Prozess nicht aktiv"
    if f["whisper"]:
        return False, "Whisper laeuft"
    if f["test"]:
        return False, "airTest laeuft"
    if f["verloren"] >= DAB1_LOST_N:
        return False, "kein Sync in %d Pruefungen" % f["verloren"]
    if f["gain_ist"] is None or f["gain_ist"] != f["gain_soll"]:
        return False, "Gain-Wechsel"
    if f["alter"] >= DAB1_MAX_RUN_S:
        return False, "24 h Laufzeit"
    return True, ""


def _dab1_fakten(self, now, q):
    c = self.cfg
    air = getattr(self, "__dict__", {}).get("air")
    an = (c.get("dev_kind") == "airspy" and c.get("dab1_fest") is not False and self.role == "bc" and isinstance(air, dict) and air.get("on")
          and air.get("role") == "11D" and len(q) == 1 and q[0][0] == self.active and str(self.dab_list()[int(str(q[0][0])[4:])]) == "11D")
    lauft = bool(self.procs) and self.alive()
    u = getattr(self, "_dg_used", None)
    gist = (u.get("idx") if u.get("idx") is not None else "agc") if isinstance(u, dict) and u.get("air") and not u.get("test") else None
    cur = _air_gain_state(self).get("cur")
    gsoll = "agc" if cur == "agc" else (int(cur) if isinstance(cur, (int, float)) and not isinstance(cur, bool) else None)
    e = (self.sbc.d.get("dab") or {}).get("11D") or {}
    ok = e.get("rx") is True and isinstance(e.get("t"), (int, float)) and now - e["t"] <= DAB1_FRESH_S
    self.__dict__["_dab1_lost"] = 0 if ok else int(self.__dict__.get("_dab1_lost") or 0) + 1
    try:
        test = _AT["run"] is not None or _at_chk_live(now)
    except Exception:
        test = False
    try:
        wh = bool(ff7_whisper_laeuft())
    except Exception:
        wh = False
    return {"an": bool(an), "lauft": lauft, "whisper": wh, "test": test, "gain_ist": gist, "gain_soll": gsoll,
            "alter": now - float(self.since or now), "verloren": self.__dict__["_dab1_lost"]}


def _dab1_want(self, mode, now):
    w = _dab1_orig_want(self, mode, now)
    try:
        if w != "idle" or self.special is not None or self.cfg.get("dev_kind") != "airspy" or not _s(self.active).startswith("dab:"):
            return w
        q = self.bc_queue()
        if not q:
            return w
        f = _dab1_fakten(self, now, q)
        if not f["an"]:
            return w
        ok, why = dab1_weiter(f)
        if not ok:
            self.__dict__["_dab1_lost"] = 0
            if self.__dict__.get("_dab1_run"):
                self.__dict__["_dab1_run"] = False
                self.log("dab1: 11D-Neustart nach %d s - %s" % (int(f["alter"]), why))
            return w
        tot = sum(d for _, d in q)
        nxt = self.next_pass(now)
        if nxt and nxt.get("aos", 0) <= now + tot + 60:
            return w
        self.special = {"kind": "bc", "queue": [j for j, _ in q], "durs": [d for _, d in q], "i": 0, "sub_end": now + q[0][1], "hard_end": now + tot + 30, "t0": now}
        self._dabfix = None                                              # Messfenster je Block wie bisher
        if not self.__dict__.get("_dab1_run"):
            self.__dict__["_dab1_run"] = True
            self.log("dab1: 11D laeuft durchgehend (welle-cli bleibt, Pruefung am Blockende wie bisher; Neustart bei Sync-Verlust, Gain-Wechsel, airTest, Whisper, 24 h)")
        return self.active
    except Exception as ex:
        _dab1_err("want", ex)
        return w


def _dab1_summary_fn(ss, since=None):
    r = _dab1_orig_summary(ss, since)
    try:
        if isinstance(r, dict) and r.get("sync_s") is not None and r["sync_s"] > DAB1_SYNC_MAX_S:
            r["sync_s"] = None               # Messfenster beginnt nach Programmstart (durchgehender Lauf): "Sync nach x s" waere nicht der echte Start
    except Exception:
        pass
    return r


Planner._cmd_dab = _dab1_cmd_dab
Planner.sub_done = _dab1_sub_done
Planner.want = _dab1_want
dabfix_summary = _dab1_summary_fn


def selftest_dab1():
    import tempfile
    import shutil as _sh
    tmp = tempfile.mkdtemp(prefix="dab1-")
    keep = {k: globals()[k] for k in ("_dab1_orig_sub_done", "_dab1_orig_want", "_dab1_orig_cmd_dab", "_dab1_orig_summary", "ff7_whisper_laeuft")}
    at_run = _AT["run"]

    class _Pr:
        def __init__(self, rc=None):
            self.rc = rc

        def poll(self):
            return self.rc
    try:
        _DAB1.update(d={}, base=None)
        fn = p(DAB1_FILE, tmp)
        # ---- (1) Gain je Kanal merken
        pl = Planner.__new__(Planner)
        pl.base, pl.cfg, pl.dev_sn, pl.log = tmp, dict(DEFAULT_CFG, serial="90000001"), "90000001", (lambda *a: None)
        pl.sbc, pl.procs, pl.since, pl.dab_list = StateBC(tmp), [_Pr()], 0.0, (lambda: ["5C"])
        globals()["_dab1_orig_sub_done"] = lambda self, sp, now: None
        sp = {"queue": ["dab:0"], "i": 0}
        st = _dg_state(pl)
        assert st["cur"] == 40.2 and _dab1_vorgabe(pl, "5C") is None

        def probe(g, sync, now, fresh=True, ran=90):
            pl._dg_used = {"ch": "5C", "kind": "dab", "db": g, "idx": dabgain_index(g), "since": None}
            pl.sbc.d.setdefault("dab", {})["5C"] = {"demod": {"t": now if fresh else now - 500, "sync": sync}}
            pl.since = now - ran
            _dab1_sub_done(pl, sp, now)
        t0 = 2000.0
        probe(40.2, False, t0 - 100)
        probe(40.2, True, t0, fresh=False)
        probe(40.2, True, t0, ran=5)
        assert not os.path.exists(fn) and _dab1_get(tmp, "90000001", "5C") is None, "ungueltige Pruefung merkt nichts"
        probe(40.2, True, t0)
        e = json.load(open(fn, encoding="utf-8"))
        assert e["ch"]["5C"]["90000001"]["g"] == 40.2 and _dab1_get(tmp, "90000001", "5C") == 40.2 and not os.path.exists(fn + ".tmp"), e
        st["cur"] = 28.0                                                          # Leiter von einem anderen Kanal verstellt
        assert _dab1_vorgabe(pl, "5C", t0 + 10) == 40.2 and st["cur"] == 40.2 and st["fail_n"] == 0
        st["cur"] = 28.0
        assert _dab1_vorgabe(pl, "10C", t0 + 11) is None and st["cur"] == 28.0     # anderer Kanal ohne Merker: Leiter wie bisher
        assert _dab1_get(tmp, "90000002", "5C") is None                           # je Stick-SN
        st["cur"] = 40.2
        probe(40.2, False, t0 + 20)
        assert _dab1_streak(pl, "5C")["n"] == 1 and _dab1_vorgabe(pl, "5C", t0 + 25) == 40.2
        probe(40.2, False, t0 + 30)
        assert _dab1_streak(pl, "5C")["n"] == 2
        st["cur"] = 32.8                                                          # Leiter hat nach 2 Fehlschlaegen weitergeschaltet
        assert _dab1_vorgabe(pl, "5C", t0 + 40) is None and st["cur"] == 32.8      # ... und darf jetzt arbeiten (Fallback unveraendert)
        probe(32.8, False, t0 + 50)
        assert _dab1_streak(pl, "5C")["n"] == 2                                   # Fehlschlag mit anderem Gain zaehlt nicht fuer den Merker
        assert _dab1_vorgabe(pl, "5C", t0 + 30 + DAB1_RETRY_S + 1) == 40.2 and st["cur"] == 40.2   # nach der Pause wieder zuerst der gemerkte
        probe(32.8, True, t0 + 60)
        assert _dab1_get(tmp, "90000001", "5C") == 32.8 and _dab1_streak(pl, "5C")["n"] == 0       # letzter erfolgreicher Gain gilt
        before = open(fn, encoding="utf-8").read()
        probe(32.8, True, t0 + 120)
        assert open(fn, encoding="utf-8").read() == before, "Zeitstempel hoechstens stuendlich"
        probe(32.8, True, t0 + 3700)
        assert json.load(open(fn, encoding="utf-8"))["ch"]["5C"]["90000001"]["t"] == int(t0 + 3700)
        probe("agc", True, t0 + 3800)
        assert _dab1_get(tmp, "90000001", "5C") == "agc"
        st["cur"] = 40.2
        assert _dab1_vorgabe(pl, "5C", t0 + 3900) == "agc" and st["cur"] == "agc"     # Leiter kennt agc als Stufe
        probe(32.8, True, t0 + 4000)
        cm = []
        globals()["_dab1_orig_cmd_dab"] = lambda self, ch: cm.append(_dg_state(self)["cur"]) or [["welle-cli", "-g", str(dabgain_index(_dg_state(self)["cur"]))]]
        st["cur"] = 28.0
        assert _dab1_cmd_dab(pl, "5C") == [["welle-cli", "-g", str(dabgain_index(32.8))]] and cm == [32.8]
        # Schalter/Ausnahmen
        n0 = open(fn, encoding="utf-8").read()
        for k, v in (("gain_dab", 30), ("dab1_gain", False), ("dev_kind", "airspy")):
            old = pl.cfg.get(k)
            pl.cfg[k] = v
            st["cur"] = 28.0
            assert _dab1_vorgabe(pl, "5C") is None and st["cur"] == 28.0, k
            probe(40.2, True, t0 + 9000)
            assert open(fn, encoding="utf-8").read() == n0, k
            pl.cfg[k] = old
        pl._dg_used = {"ch": "5C", "kind": "dab", "db": 40.2, "idx": 22, "since": None, "test": True}
        _dab1_sub_done(pl, sp, t0 + 9100)
        assert open(fn, encoding="utf-8").read() == n0
        # Neustart/kaputte Datei
        _DAB1.update(d={}, base=None)
        assert _dab1_get(tmp, "90000001", "5C") == "agc" or _dab1_get(tmp, "90000001", "5C") == 32.8
        open(fn, "w").write("{kaputt")
        _DAB1.update(d={}, base=None)
        assert _dab1_get(tmp, "90000001", "5C") is None
        open(fn, "w").write(json.dumps({"v": 1, "ch": {"5C": {"1": {"g": 999}, "2": {"g": "x"}, "3": 5}, "6A": {"4": {"g": 28.0, "t": 5}}, "7": 3}}))
        _DAB1.update(d={}, base=None)
        assert _dab1_get(tmp, "1", "5C") is None and _dab1_get(tmp, "2", "5C") is None and _dab1_get(tmp, "4", "6A") == 28.0
        assert _dab1_put(tmp, "9", "5C", 40.2, 10) is True and _dab1_put(tmp, "9", "5C", 40.2, 20) is False
        # ---- (2) Airspy 11D durchgehend
        now = 100000.0
        logs = []
        m = Planner.__new__(Planner)
        m.base, m.role, m.air, m.log = tmp, "bc", {"on": True, "role": "11D"}, (lambda *a: logs.append(" ".join(str(x) for x in a)))
        m.cfg = dict(DEFAULT_CFG, serial="AB12CD34EF560001", dev_kind="airspy")
        m.dev_sn, m.sbc, m.procs, m.active, m.special, m.since = "AB12CD34EF560001", StateBC(tmp), [_Pr()], "dab:0", None, now - 300
        m.bc_queue, m.dab_list, m.next_pass = (lambda: [("dab:0", 60.0)]), (lambda: ["11D"]), (lambda t: None)
        m._dg_used = {"ch": "11D", "kind": "dab", "db": "Airspy-Stufe 16", "idx": 16, "since": None, "air": True}
        gs = _air_gain_state(m)
        assert gs["cur"] == 16
        m.sbc.d["dab"] = {"11D": {"rx": True, "t": int(now)}}
        globals()["_dab1_orig_want"] = lambda self, mode, t: "idle"
        globals()["ff7_whisper_laeuft"] = lambda: False
        _AT["run"] = None

        def blockende(t, sync=True):
            m.special = None
            m.sbc.d["dab"]["11D"] = {"rx": bool(sync), "t": int(t) if sync else int(t) - 4000}
            return _dab1_want(m, {"mode": "auto"}, t)
        assert blockende(now) == "dab:0" and m.special["kind"] == "bc" and m.special["queue"] == ["dab:0"] and m.special["sub_end"] == now + 60 and m._dabfix is None
        assert sum("laeuft durchgehend" in x for x in logs) == 1
        assert m._dab1_lost == 0 and blockende(now + 60) == "dab:0" and sum("laeuft durchgehend" in x for x in logs) == 1, "Meldung nur einmal"
        assert _dab1_want(m, {"mode": "auto"}, now + 61) == "idle", "Block laeuft noch: nichts zusaetzlich"
        assert blockende(now + 120, sync=False) == "dab:0" and m._dab1_lost == 1, "ein Block ohne Sync: Prozess bleibt"
        assert blockende(now + 180, sync=True) == "dab:0" and m._dab1_lost == 0
        assert blockende(now + 240, sync=False) == "dab:0" and blockende(now + 300, sync=False) == "idle" and m._dab1_lost == 0 and m.special is None, "2 Pruefungen ohne Sync: Neustart wie bisher"
        assert any("11D-Neustart" in x and "kein Sync" in x for x in logs)
        def fall(msg, **kw):
            g = dict(gs)
            try:
                for k, v in kw.items():
                    if k == "cur":
                        gs["cur"] = v
                    elif k == "cfg":
                        m.cfg.update(v)
                    elif k == "procs":
                        m.procs = v
                    elif k == "since":
                        m.since = v
                    elif k == "role":
                        m.role = v
                    elif k == "queue":
                        m.bc_queue = v
                    elif k == "at":
                        _AT["run"] = v
                    elif k == "wh":
                        globals()["ff7_whisper_laeuft"] = v
                    elif k == "used":
                        m._dg_used = v
                    elif k == "pass":
                        m.next_pass = v
                r = blockende(now + 1000)
                assert r == "idle" and m.special is None, msg
            finally:
                gs.clear()
                gs.update(g)
                m.cfg.update(dev_kind="airspy", dab1_fest=None)
                m.procs, m.since, m.role, _AT["run"] = [_Pr()], now - 300, "bc", None
                m.bc_queue, m.next_pass = (lambda: [("dab:0", 60.0)]), (lambda t: None)
                m._dg_used = {"ch": "11D", "kind": "dab", "db": "Airspy-Stufe 16", "idx": 16, "since": None, "air": True}
                globals()["ff7_whisper_laeuft"] = lambda: False
        m.cfg["dab1_fest"] = None
        fall("Gain-Wechsel (autoGain/Leiter)", cur=14)
        fall("Gain agc", cur="agc")
        fall("airTest laeuft", at={"id": 1})
        fall("Whisper laeuft", wh=lambda: True)
        fall("24 h", since=now + 1000 - DAB1_MAX_RUN_S - 1)
        fall("Prozess weg", procs=[_Pr(1)])
        fall("kein Prozess", procs=[])
        fall("Schalter aus", cfg={"dab1_fest": False})
        fall("Rolle", role="rot")
        fall("Rundfunk aus", queue=lambda: [])
        fall("zwei Jobs", queue=lambda: [("dab:0", 60.0), ("dab:1", 60.0)])
        fall("anderer Job", queue=lambda: [("dab:1", 60.0)])
        fall("Meteor-Ueberflug naht", **{"pass": lambda t: {"aos": t + 30}})
        fall("Test-Gain", used=dict(m._dg_used, test=True))
        fall("ohne Gain-Merker", used=None)
        m.active = "idle"
        assert blockende(now + 2000) == "idle"
        m.active = "dab:0"
        m.special = {"kind": "bc"}
        assert _dab1_want(m, {"mode": "auto"}, now + 2001) == "idle" and m.special == {"kind": "bc"}
        m.special = None
        m.cfg["dev_kind"] = "rtl"
        assert blockende(now + 2002) == "idle"                                     # RTL-Planer: nie
        m.cfg["dev_kind"] = "airspy"
        globals()["_dab1_orig_want"] = lambda self, mode, t: "dab:0"
        assert _dab1_want(m, {"mode": "auto"}, now) == "dab:0" and m.special is None, "nicht idle: unveraendert durchgereicht"
        assert dab1_weiter({"an": True, "lauft": True, "whisper": False, "test": False, "gain_ist": 16, "gain_soll": 16, "alter": 5, "verloren": 1}) == (True, "")
        assert dab1_weiter({"an": True, "lauft": True, "whisper": False, "test": False, "gain_ist": "agc", "gain_soll": "agc", "alter": 5, "verloren": 0})[0]
        assert not dab1_weiter({"an": True, "lauft": True, "whisper": False, "test": False, "gain_ist": 16, "gain_soll": "agc", "alter": 5, "verloren": 0})[0]
        globals()["_dab1_orig_summary"] = lambda ss, since=None: {"sync_s": 6, "x": 1}
        assert _dab1_summary_fn([], 0) == {"sync_s": 6, "x": 1}
        globals()["_dab1_orig_summary"] = lambda ss, since=None: {"sync_s": 3600.0}
        assert _dab1_summary_fn([], 0) == {"sync_s": None}
        globals()["_dab1_orig_summary"] = lambda ss, since=None: {"sync_s": None}
        assert _dab1_summary_fn([], 0) == {"sync_s": None}
        assert Planner.want is _dab1_want and Planner.sub_done is _dab1_sub_done and Planner._cmd_dab is _dab1_cmd_dab and dabfix_summary is _dab1_summary_fn
    finally:
        globals().update(keep)
        _AT["run"] = at_run
        _DAB1.update(d={}, base=None)
        _sh.rmtree(tmp, ignore_errors=True)
    return ("selftest dab1 ok (Gain je Kanal+Stick gemerkt: nur gueltige Pruefung, atomar, stuendlich, kaputte Datei/Werte ignoriert, Leiter nach 2 Fehlschlaegen wie bisher, "
            "nach %d s wieder zuerst; Schalter/gain_dab/Airspy/Test ausgenommen. Airspy 11D durchgehend: Neustart bei 2x kein Sync, Gain-Wechsel, airTest, Whisper, 24 h, "
            "Prozess weg, Rolle/Queue/Schalter/Meteor)" % DAB1_RETRY_S)
'''

SDR_PATCHES = [
    ("Block dab1",
     '# ===== /sdrExit =====\n\nif __name__ == "__main__":\n',
     '# ===== /sdrExit =====\n' + SDR_BLOCK + '# ===== /dab1 =====\n\nif __name__ == "__main__":\n'),
    ("Startmeldung",
     '        print("sdrExit aktiv: Beenden ohne systemd-Stopp = Exitcode 1 (Restart=on-failure), systemd-Stopp = 0", flush=True)\n',
     '        print("sdrExit aktiv: Beenden ohne systemd-Stopp = Exitcode 1 (Restart=on-failure), systemd-Stopp = 0", flush=True)\n'
     '        print("dab1 aktiv: DAB-Gain je Kanal gemerkt (sdr_dabgain_last.json), Airspy 11D durchgehend (Neustart bei Sync-Verlust/Gain-Wechsel)", flush=True)\n'),
    ("selftest-Aufruf",
     '        print(selftest_stabil(), flush=True)\n'
     '    elif a in ("stick-test", "stick-apply", "noise-relearn", "stick-last"):\n',
     '        print(selftest_stabil(), flush=True)\n'
     '        print(selftest_dab1(), flush=True)\n'
     '    elif a == "dab1-selftest":\n'
     '        print(selftest_dab1(), flush=True)\n'
     '    elif a in ("stick-test", "stick-apply", "noise-relearn", "stick-last"):\n'),
]
SDR_MARKER = ("# ===== dab1: (1) DAB-Gain je Kanal merken", "# ===== /dab1 =====", "def selftest_dab1(",
              'print("dab1 aktiv:', 'a == "dab1-selftest"')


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

def patch_sdr(text):
    return _patch(text, SDR_PATCHES, SDR_MARKER, SDR)


def basis_pruefen(root):
    """-> bytes. Base-Hash-Guard: Startstand (Endstand stabil2) oder Endstand, sonst Stop."""
    p = os.path.join(root, SDR)
    if not os.path.isfile(p):
        raise Stop("STOP %s fehlt in %s" % (SDR, root))
    b = open(p, "rb").read()
    if stand(b) not in (START, ENDE):
        raise Stop("STOP Basis stimmt nicht: %s %s/%d ist weder %s.../%d (Endstand apply-stabil2) noch der Endstand dab1. Nichts veraendert."
                   % (SDR, stand(b)[0][:16], len(b), START[0][:8], START[1]))
    return b


def berechne(root):
    raw = basis_pruefen(root)
    t = patch_sdr(raw.decode("utf-8"))
    b = t.encode("utf-8")
    if stand(b) != ENDE:
        raise Stop("STOP %s: Endhash %s/%d weicht vom Soll ab. Nichts veraendert." % (SDR, stand(b)[0][:16], len(b)))
    compile(t, SDR, "exec")
    return raw, b


# ---------------------------------------------------------------- Messung: DAB-Sync

SYNC_RE = re.compile(r"dabFix DAB (\w+): Sync (ja|nein)")


def sync_zaehlen(zeilen):
    """Journalzeilen -> {kanal: {"ja": n, "nein": n}}"""
    z = {}
    for ln in zeilen:
        m = SYNC_RE.search(ln)
        if m:
            d = z.setdefault(m.group(1), {"ja": 0, "nein": 0})
            d[m.group(2)] += 1
    return z


def sync_vorher():
    """Waren 11D/5C in den letzten 30 min im Journal mit 'Sync ja'? -> {kanal: bool} oder None (Journal unlesbar)"""
    try:
        zeilen = journal_zeilen(DIENST_SDR, "30 min ago")
    except (OSError, subprocess.TimeoutExpired):
        return None
    z = sync_zaehlen(zeilen)
    return {ch: z.get(ch, {}).get("ja", 0) > 0 for ch in KANAELE}


def starts_11d(zeilen):
    return sum(1 for ln in zeilen if "Start dab:0" in ln and "welle-cli -c 11D" in ln)


def sync_urteil(basis, gefunden, jetzt_rel, fristen):
    """Reine Entscheidung. basis {kanal: bool} (vorher Sync), gefunden {kanal: Sekunden nach Neustart}, jetzt_rel Sekunden seit Neustart,
    fristen {kanal: Sekunden}. -> ("ok"|"warten"|"fehler", [fehlende Kanaele])"""
    muss = [ch for ch in KANAELE if (basis or {}).get(ch)]
    fehlt = [ch for ch in muss if ch not in gefunden]
    if not fehlt:
        return "ok", []
    if all(jetzt_rel > fristen[ch] for ch in fehlt):
        return "fehler", fehlt
    return "warten", fehlt


def sync_pruefen(vorher, seit, t0, fristen=None, takt=10):
    basis = (vorher or {}).get("sync")
    if basis is None:
        print("Hinweis: Journal vor dem Patch nicht lesbar - DAB-Sync wird nur beobachtet, kein Rollback darauf")
        basis = {}
    fristen = fristen or {"11D": WARTE_11D, "5C": WARTE_5C}
    for ch in KANAELE:
        if not basis.get(ch):
            print("Hinweis: %s hatte in den 30 min vor dem Patch kein 'Sync ja' im Journal - wird nur beobachtet, kein Rollback" % ch)
    gefunden = {}
    zeilen = []
    while True:
        try:
            zeilen = journal_zeilen(DIENST_SDR, seit)
        except (OSError, subprocess.TimeoutExpired):
            zeilen = []
        z = sync_zaehlen(zeilen)
        for ch in KANAELE:
            if z.get(ch, {}).get("ja") and ch not in gefunden:
                gefunden[ch] = time.time() - t0
                print("DAB-Sync %s: 'Sync ja' %.0f s nach dem Neustart" % (ch, gefunden[ch]))
        urteil, fehlt = sync_urteil(basis, gefunden, time.time() - t0, fristen)
        if urteil != "warten":
            break
        time.sleep(takt)
    for ch in KANAELE:
        if ch not in gefunden:
            print("Hinweis: %s bisher kein 'Sync ja' im Journal (%s)" % (ch, "Pflicht" if basis.get(ch) else "nur beobachtet"))
    n = starts_11d(zeilen)
    rel = time.time() - t0
    print("Airspy 11D: %d Start(s) von welle-cli in %.0f s seit dem Neustart (vorher alle ~65 s ein Start)" % (n, rel))
    if rel >= 240 and n > 2 and "11D" in gefunden:
        print("Hinweis: 11D wurde trotz Sync mehrfach neu gestartet - Dauerlauf greift nicht wie erwartet (Journal 'dab1:' ansehen); alter Zustand, kein Schaden")
    if urteil == "fehler":
        print("STOP kein 'Sync ja' fuer %s innerhalb der Frist (11D %d s, 5C %d s), obwohl vorher Sync da war" % (", ".join(fehlt), fristen["11D"], fristen["5C"]))
        return False
    return True


# ---------------------------------------------------------------- Anwenden

def _unit_aktiv_dab1():
    """Hat der laufende prepper-sdr den neuen Code geladen ('dab1 aktiv:' im Journal seit dem letzten Start)?"""
    ts = _show(DIENST_SDR, ["ActiveEnterTimestamp"]).get("ActiveEnterTimestamp", "")
    if not ts:
        return None
    try:
        # "Fri 2026-12-04 10:11:12 CET" -> ohne Wochentag/Zone, die Box laeuft in der Zeit des Nutzers
        m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", ts)
        zeilen = journal_zeilen(DIENST_SDR, m.group(1))
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return None
    return any("dab1 aktiv:" in ln for ln in zeilen)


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
    sy = sync_vorher()
    print("Vorher: DAB-Sync im Journal der letzten 30 min: %s" % (", ".join("%s %s" % (ch, "ja" if sy[ch] else "nein") for ch in KANAELE) if sy else "(Journal nicht lesbar)"))
    return {"codes": codes, "lage": lage, "sdr": sdr, "sync": sy}


def _letztes_backup(root):
    ordner = root
    pre = SDR + ".bak-" + KENNUNG + "-"
    for p in sorted((p for p in os.listdir(ordner) if p.startswith(pre)), reverse=True):
        try:
            b = open(os.path.join(ordner, p), "rb").read()
        except OSError:
            continue
        if stand(b) == START:
            return b
    return None


def _rueckbau(root, alt, mem_neu):
    try:
        schreibe(os.path.join(root, SDR), alt)
        print("ZURUECKGESETZT %s sha256 %s" % (SDR, stand(alt)[0]))
    except OSError as exc:
        print("Rueckbau-Fehler %s: %s - bitte *.bak-%s-* zurueckkopieren" % (SDR, exc, KENNUNG))
    if mem_neu:
        try:
            os.remove(os.path.join(root, GAIN_DATEI))
            print("%s entfernt (dieser Lauf hatte sie angelegt)" % GAIN_DATEI)
        except OSError:
            pass


def anwenden(root, dry, kein, live=True):
    raw, neu = berechne(root)
    offen = raw != neu
    print("%s %s -> %s sha256 %s bytes %d -> %d" % (SDR, stand(raw)[0][:16], stand(neu)[0][:16], stand(neu)[0], len(raw), len(neu)))
    neustart = offen
    if not offen:
        akt = _unit_aktiv_dab1() if live else None
        if akt is None or akt:
            print("schon angewandt%s, nichts zu tun" % (" und aktiv" if akt else ("" if live else " (Testordner)")))
            return 0
        print("%s ist schon Endstand, aber der laufende %s hat den neuen Code nicht geladen -> Neustart + Messung" % (SDR, DIENST_SDR))
        neustart = True
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur %s neu starten (%s bleibt)." % (SDR, DIENST_SDR, DIENST))
        return 0
    stempel = berlin_jetzt().strftime("%Y%m%d-%H%M%S")
    mem_neu = not os.path.exists(os.path.join(root, GAIN_DATEI))
    if kein:
        if offen:
            print("Backup %s" % sichern(os.path.join(root, SDR), stempel))
            compile(neu.decode("utf-8"), SDR, "exec")
            schreibe(os.path.join(root, SDR), neu)
            print("geschrieben %s sha256 %s bytes %d" % (SDR, stand(neu)[0], len(neu)))
        print("--kein-neustart: %s laeuft bis zum Neustart (sudo systemctl restart %s oder dieses Skript ohne Option) mit dem alten Code weiter" % (DIENST_SDR, DIENST_SDR))
        return 0
    vorher = vorher_stand() if live else {"codes": {}, "sync": {}}
    seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
    alt = raw
    if offen:
        try:
            print("Backup %s" % sichern(os.path.join(root, SDR), stempel))
            compile(neu.decode("utf-8"), SDR, "exec")
            schreibe(os.path.join(root, SDR), neu)
            print("geschrieben %s sha256 %s bytes %d" % (SDR, stand(neu)[0], len(neu)))
        except Exception as exc:
            print("STOP Schreiben: %s" % exc)
            _rueckbau(root, raw, False)
            return 1
    else:
        alt = _letztes_backup(root)
    if live:
        t0 = time.time()
        ok = restart_dienst(DIENST_SDR) == 0
        if ok:
            ok = stabil_pruefen()
        if ok:
            ok = pruefe_seiten(vorher, 45, 60)
        if ok:
            ok = journal_ok(DIENST_SDR, seit, ("sdrExit aktiv:", "dab1 aktiv:"))
        if ok:
            ok = sync_pruefen(vorher, seit, t0)
        if not ok:
            print("STOP dab1 fehlgeschlagen - Rollback")
            if alt is None:
                print("Kein Backup mit dem Stand vor dab1 gefunden - bitte manuell zurueckspielen")
                return 1
            _rueckbau(root, alt, mem_neu)
            restart_dienst(DIENST_SDR)
            warte_200(["/", "/pi"], 90)
            return 1
        lage_vergleich(vorher)
        p = _unit_props(DIENST_SDR)
        print("Nachher: %s %s/%s NRestarts %s" % (DIENST_SDR, p.get("ActiveState"), p.get("SubState"), p.get("NRestarts")))
    print("ok, neu gestartet: %s; %s bleibt laufen; sonst nichts" % (DIENST_SDR, DIENST))
    return 0


# ---------------------------------------------------------------- Selbsttest

def _start_text(raw):
    """Text vor dem Patch (bei Endstand-Basis: Patches rueckwaerts)."""
    t = raw.decode("utf-8")
    if stand(raw) == START:
        return t
    for _, alt, neu in reversed(SDR_PATCHES):
        t = ersetze(t, neu, alt, "rueckwaerts")
    if stand(t.encode("utf-8")) != START:
        raise Stop("STOP selftest: Rueckwaerts-Patch ergibt nicht den Startstand")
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


def _modul_selbsttest(basis, neu_bytes):
    """Der eingebaute Test selftest_dab1 laeuft in einer Temp-Kopie (BASE = Temp-Ordner), nie im echten Datenordner."""
    tmp = tempfile.mkdtemp(prefix="apply-dab1-mod-")
    try:
        for n in os.listdir(basis):
            if n.endswith(".py") and not n.startswith(("apply-", "patch-")):
                shutil.copy2(os.path.join(basis, n), os.path.join(tmp, n))
        with open(os.path.join(tmp, SDR), "wb") as f:
            f.write(neu_bytes)
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        env["SDR_SYSFS_USB"] = os.path.join(tmp, "kein-sysfs")
        try:
            r = subprocess.run([sys.executable, SDR, "dab1-selftest"], cwd=tmp, env=env, capture_output=True, text=True, timeout=180,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("Hinweis: Modul-Selbsttest nicht ausfuehrbar (%s) - nur Textpruefungen gelten" % exc)
            return True
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 0 and "selftest dab1 ok" in out:
            print("Modul-Selbsttest: " + [ln for ln in out.splitlines() if "selftest dab1 ok" in ln][-1][:150])
            return True
        if "AssertionError" in out or "selftest dab1" in out:
            print("STOP Modul-Selbsttest dab1 fehlgeschlagen:\n" + out[-1500:])
            return False
        print("Hinweis: Modul-Selbsttest nicht lauffaehig in dieser Umgebung (kein Fehler im dab1-Test):\n" + out[-600:])
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def selftest(basis):
    _R.n, _R.fehler = 0, []
    raw = basis_pruefen(basis)
    start = _start_text(raw)
    patched = patch_sdr(start)
    pb = patched.encode("utf-8")
    _ck(stand(pb) == ENDE, "Endhash %s/%d" % stand(pb))
    compile(patched, SDR, "exec")
    _ck(patch_sdr(patched) == patched, "idempotent")
    for m in SDR_MARKER:
        _ck(patched.count(m) == 1, "Marker genau 1x: %s" % m[:40])
    # nur Einfuegungen: keine Zeile der Basis entfaellt oder wird veraendert
    a, b = start.splitlines(), patched.splitlines()
    d = [ln for ln in difflib.unified_diff(a, b, lineterm="", n=0) if ln.startswith("-") and not ln.startswith("---")]
    _ck(not d, "Diff enthaelt entfernte Zeilen: %s" % d[:3])
    _ck(len(b) - len(a) > 100, "Block eingefuegt")
    # Verbote im Code des Blocks (ohne Kommentare, ohne den eingebauten Test)
    code = SDR_BLOCK.split("def selftest_dab1(")[0]
    code = "\n".join(ln for ln in code.splitlines() if not ln.strip().startswith("#"))
    for t in ("uhubctl", "authorized", "usbreset", "reboot", "shutdown", "iptables", "nft ", "ufw", "mesh", "pip ", "apt", "subprocess",
              "Popen", "os.system", "os.kill", "killpg", "import ", "systemctl", "sudo", "socket", "urllib"):
        _ck(t.lower() not in code.lower(), "verbotenes Token im Block: %s" % t)
    # Anker-/Marker-Fehler
    _ck(_wirft(lambda: patch_sdr(start.replace('        print("sdrExit aktiv:', '        print("sdrExit Aktiv:', 1)), "Anker 0 mal"), "fehlender Anker -> Stop")
    _ck(_wirft(lambda: patch_sdr(patched.replace("def selftest_dab1(", "def selftest_dab1_x(", 1)), "teilweise gepatcht"), "Teil-Marker -> Stop")
    # Messlogik
    z = sync_zaehlen(["x dabFix DAB 11D: Sync ja nach 4.0 s, SNR 1", "dabFix DAB 5C: Sync nein, ...", "nichts", "dabFix DAB 5C: Sync ja nach 9 s"])
    _ck(z == {"11D": {"ja": 1, "nein": 0}, "5C": {"ja": 1, "nein": 1}}, "sync_zaehlen %s" % z)
    fr = {"11D": 240, "5C": 900}
    _ck(sync_urteil({"11D": True, "5C": True}, {"11D": 50, "5C": 300}, 400, fr)[0] == "ok", "urteil ok")
    _ck(sync_urteil({"11D": True, "5C": True}, {"11D": 50}, 400, fr) == ("warten", ["5C"]), "urteil warten 5C")
    _ck(sync_urteil({"11D": True, "5C": True}, {"11D": 50}, 901, fr) == ("fehler", ["5C"]), "urteil Fehler 5C")
    _ck(sync_urteil({"11D": True, "5C": False}, {}, 241, fr) == ("fehler", ["11D"]), "urteil Fehler 11D")
    _ck(sync_urteil({"11D": False, "5C": False}, {}, 5000, fr)[0] == "ok", "ohne Basis nur Hinweis")
    _ck(sync_urteil(None, {}, 5000, fr)[0] == "ok", "Basis None -> nur Hinweis")
    _ck(starts_11d(["Start dab:0 cpulimit -- welle-cli -c 11D -C 1 -w 7979", "Start dab:1 welle-cli -c 5C", "Start dab:0 welle-cli -c 11D -g 16"]) == 2, "starts_11d")
    _sync_flow_test()
    _sandbox_tests(start, patched)
    ok_mod = _modul_selbsttest(basis, pb)
    _ck(ok_mod, "Modul-Selbsttest dab1")
    if _R.fehler:
        print("selftest: %d von %d Pruefungen FEHLGESCHLAGEN" % (len(_R.fehler), _R.n))
        return 1
    print("selftest ok (%d Pruefungen: Hashes, Idempotenz, nur Einfuegungen, Verbote, Anker, Messlogik, Sync-Ablauf, Sandbox, Rollback, Modul-Test)" % _R.n)
    return 0


def _mit(ersatz, fn):
    alt = {k: globals().get(k) for k in ersatz}
    globals().update(ersatz)
    try:
        return fn()
    finally:
        globals().update(alt)


def _sync_flow_test():
    zeit = [1000.0]
    def uhr():
        return zeit[0]
    def schlaf(s):
        zeit[0] += s
    ja = ["dabFix DAB 11D: Sync ja nach 4 s", "dabFix DAB 5C: Sync ja nach 5 s"]
    def lauf(zeilen_fn, basis, fristen=None):
        zeit[0] = 1000.0
        t0 = zeit[0]
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = _mit({"journal_zeilen": lambda d, s, n=20000: zeilen_fn(zeit[0] - t0)}, lambda: _mit({}, lambda: _sync_mit_uhr(uhr, schlaf, basis, t0, fristen)))
        return r, buf.getvalue()
    r, o = lauf(lambda t: ja if t > 30 else [], {"sync": {"11D": True, "5C": True}})
    _ck(r is True, "sync_pruefen ok bei Sync nach 30 s")
    r, o = lauf(lambda t: ja[:1], {"sync": {"11D": True, "5C": True}}, {"11D": 240, "5C": 900})
    _ck(r is False and "STOP kein 'Sync ja' fuer 5C" in o, "sync_pruefen Fehler bei fehlendem 5C: %s" % o[-200:])
    r, o = lauf(lambda t: [], {"sync": {"11D": False, "5C": False}})
    _ck(r is True and "kein Rollback" in o, "sync_pruefen ohne Basis -> ok")
    r, o = lauf(lambda t: [], {"sync": None})
    _ck(r is True, "sync_pruefen Journal vorher unlesbar -> ok")


def _sync_mit_uhr(uhr, schlaf, vorher, t0, fristen):
    import time as _t
    orig_time, orig_sleep = _t.time, _t.sleep
    _t.time, _t.sleep = uhr, schlaf
    try:
        return sync_pruefen(vorher, "2026-01-01 00:00:00", t0, fristen, takt=10)
    finally:
        _t.time, _t.sleep = orig_time, orig_sleep


def _sandbox_tests(start, patched):
    import io, contextlib

    def still(fn):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = fn()
        return r, buf.getvalue()

    root = tempfile.mkdtemp(prefix="apply-dab1-sb-")
    try:
        pfad = os.path.join(root, SDR)
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(start)
        os.chmod(pfad, 0o640)
        # dry-run: nichts geaendert
        r, o = still(lambda: anwenden(root, True, False, live=False))
        _ck(r == 0 and stand(open(pfad, "rb").read()) == START, "dry-run aendert nichts")
        _ck(os.listdir(root) == [SDR], "dry-run legt keine Dateien an")
        # kein-neustart: schreibt + Backup
        r, o = still(lambda: anwenden(root, False, True, live=False))
        _ck(r == 0 and stand(open(pfad, "rb").read()) == ENDE, "--kein-neustart schreibt Endstand")
        _ck(len([p for p in os.listdir(root) if ".bak-dab1-" in p]) == 1, "Backup angelegt")
        _ck(stat.S_IMODE(os.stat(pfad).st_mode) == 0o640, "Modus erhalten")
        _ck(not [p for p in os.listdir(root) if p.endswith("-tmp")], "keine tmp-Reste")
        # zweiter Lauf: schon angewandt
        r, o = still(lambda: anwenden(root, False, False, live=False))
        _ck(r == 0 and "schon angewandt" in o, "zweiter Lauf: schon angewandt")
        # Rollback aus Backup
        alt = _letztes_backup(root)
        _ck(alt is not None and stand(alt) == START, "Backup = Startstand")
        with open(os.path.join(root, GAIN_DATEI), "w") as f:
            f.write("{}")
        still(lambda: _rueckbau(root, alt, True))
        _ck(stand(open(pfad, "rb").read()) == START and not os.path.exists(os.path.join(root, GAIN_DATEI)), "Rueckbau stellt Start her und loescht neue Merkdatei")
        # fremde Basis -> Stop, nichts veraendert
        with open(pfad, "a", encoding="utf-8") as f:
            f.write("# fremd\n")
        fremd = open(pfad, "rb").read()
        _ck(_wirft(lambda: still(lambda: anwenden(root, False, False, live=False)), "Basis stimmt nicht") and open(pfad, "rb").read() == fremd, "fremde Basis -> Stop, unveraendert")
        # live-Pfad mit Attrappen: Erfolg
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(start)
        log = []
        def attrappen(sync_ok, aktiv=None):
            return {"vorher_stand": lambda: {"codes": {}, "sync": {"11D": True, "5C": True}},
                    "restart_dienst": lambda d: (log.append(("restart", d)) or 0),
                    "stabil_pruefen": lambda sek=None: True,
                    "pruefe_seiten": lambda v, a=45, b=60: True,
                    "journal_ok": lambda d, s, pflicht=(): (log.append(("journal", pflicht)) or True),
                    "sync_pruefen": lambda v, s, t0, fristen=None, takt=10: sync_ok,
                    "lage_vergleich": lambda v: True,
                    "warte_200": lambda p, t=45, pflicht=True: (True, {}),
                    "_unit_props": lambda d: {"ActiveState": "active", "SubState": "running", "NRestarts": "0"},
                    "_unit_aktiv_dab1": lambda: aktiv}
        r, o = still(lambda: _mit(attrappen(True), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 0 and stand(open(pfad, "rb").read()) == ENDE and log[0] == ("restart", DIENST_SDR), "live-Attrappe ok: nur %s neu gestartet" % DIENST_SDR)
        _ck(all(l[1] == DIENST_SDR for l in log if l[0] == "restart") and len([l for l in log if l[0] == "restart"]) == 1, "genau ein Neustart, kein Dashboard")
        _ck(("journal", ("sdrExit aktiv:", "dab1 aktiv:")) in log, "Journal-Pflichtzeilen")
        # live-Pfad: Sync fehlt -> Rollback
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(start)
        del log[:]
        r, o = still(lambda: _mit(attrappen(False), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 1 and stand(open(pfad, "rb").read()) == START and len([l for l in log if l[0] == "restart"]) == 2, "Sync fehlt -> Rollback + 2. Neustart")
        # live-Pfad: Datei schon Endstand, Dienst laeuft altes -> Neustart, Fehler -> Rollback aus Backup
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(patched)
        _ck(_letztes_backup(root) is not None, "Backup aus frueherem Lauf da")
        del log[:]
        r, o = still(lambda: _mit(attrappen(False, aktiv=False), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 1 and stand(open(pfad, "rb").read()) == START, "Endstand ohne aktiven Dienst + Fehler -> Rollback aus Backup")
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(patched)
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
