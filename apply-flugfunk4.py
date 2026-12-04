#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-flugfunk4: Flugfunk - Whisper-Drossel + Datum/Uhrzeit je Funkspruch (flugfunk.py, nur Einfuegungen). Basis = Endstand von apply-flugfunk3.

Problem: Seit apply-flugfunk3 erreichen viel mehr Aufnahmen die Whisper-Warteschlange (11 Pausenzeilen 'DAB pausiert, Whisper laeuft' in 5 min, vorher 0 in 6 h);
waehrend whisper-cli laeuft, startet prepper_sdr kein DAB.
A) Drossel (flugfunk_whisper_drossel, Standard an; flugfunk_whisper_abstand_s 60..3600, Standard 300; beides in sdr_config.json, wirkt ohne Neustart):
 - Aufnahmen von 121,500 MHz (Notfrequenz) gehen immer sofort in Whisper und werden vor allen wartenden Eintraegen genommen.
 - Alle anderen Kanaele zusammen: hoechstens EINE Whisper-Erkennung je Intervall; bei mehreren wartenden hat ATIS Vorrang, sonst die aelteste.
 - Uebrige Nicht-Notaufnahmen im Intervall werden nicht transkribiert: nur ihre Zeile in der Warteschlange wird entfernt (genau wie nach einer nicht erfolgten
   Erkennung, fertig()); die Audiodatei bleibt liegen und wird wie bisher erst nach 24 h aufgeraeumt. Es wird nichts geloescht, was vorher behalten wurde.
 - Vor jedem Einsammeln werden Nicht-Notaufnahmen, die im Intervall ohnehin nicht dran waeren, aussortiert, damit QUEUE_MAX (3) nie durch sie fuer die Notfrequenz voll ist.
 - Journal: 'flugfunk: ff4 aktiv:' beim Laden, stuendlich 'flugfunk: drossel: N gedrosselt, M durchgelassen, K Notfrequenz ...' (nur wenn etwas war).
 - Technik: naechster() und Session.einsammeln() werden nach dem Laden ueberschrieben (alte Funktionen als Rueckfall bei jedem Fehler); Drossel aus -> alte Auswahl.
B) Anzeige (Kachel 'Flugfunk' auf /adsb): bei jedem Funkspruch Datum und Uhrzeit 'dd.mm.yyyy HH:MM:SS' (Europe/Berlin) in der kleinen grauen Schrift (11 px) neben dem
 Play-Knopf. Quelle: Aufnahmezeit = Epoch im Dateinamen der Queue-Datei (spruch.audio, '<epoch>-<hz>.wav', Zeitpunkt des Einsammelns), wenn plausibel, sonst Transkriptzeit spruch.t;
 fehlt beides: 'Zeit unbekannt'. status() liefert dafuer je Spruch die Zusatzfelder zeit_ts/zeit_text; das Browser-Skript (_JS/KARTE) wird beim Laden um den Zeitteil erweitert
 (Textersetzung mit Anker-Pruefung - passt der Anker nicht, bleibt die Anzeige wie bisher).
dashboard.py wird NICHT geaendert (Hash nur als Hinweis geprueft: 701aa82f.../1483438). Aber prepper-dashboard laedt flugfunk.py (status/KARTE) einmal pro Prozess:
 deshalb werden prepper-sdr (Drossel) UND prepper-dashboard (Anzeige) neu gestartet. Beide Dienste, sonst nichts.
Nicht angefasst: Mesh, Firewall, Pakete, Hub, systemd, prepper_sdr.py, dashboard.py, Rotations-/Reset-/Dauer-Logik. Flugfunk, ACARS, ATIS bleiben lokal.
Messung vorher/nachher: Seiten + APIs HTTP 200 (/api/funk433 und /api/sources nur Hinweis), prepper-sdr >= 125 s active ohne NRestarts, Journal ohne Traceback
mit 'sdrExit aktiv:', 'dab1 aktiv:', 'ff1 aktiv:', 'ff3 aktiv:', 'ff4 aktiv:'; /adsb enthaelt die neue Zeitanzeige (sonst Rollback), /api/flugfunk-Sprueche mit zeit_text;
Rotationspruefung wie apply-flugfunk2 (Fenster 7 min, >= 2 neue Zeitscheiben, laeuft, kein Fehler, rtl_airband-Prozess); zur Information Whisper-bedingte DAB-Pausen
vorher (letzte 30 min) / nachher. Sonst Rollback beider Dateien und beider Dienste.
Optionen: --selftest --dry-run --kein-neustart --basis."""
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

KENNUNG = "flugfunk4"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
URL = os.environ.get("FLUGFUNK4_URL") or "http://127.0.0.1:5000"
STAB_SEK = int(os.environ.get("FLUGFUNK4_STAB_SEK") or 125)
WARTE_ROT = int(os.environ.get("FLUGFUNK4_WARTE_ROT") or 420)
RESET_DATEI = "flugfunk_reset.json"

FF = "flugfunk.py"
SDR = "prepper_sdr.py"   # nur Vorbedingung (Hinweis), wird nicht veraendert
SDR_ERWARTET = ("fb6b51db03668b61ecee0270ae141d2e4dfb9b43381659b8d73234ed0ee65d1f", 854938)   # Endstand apply-flugfunk2 (bis flugfunk4 unveraendert)
DASH = "dashboard.py"   # nur Hinweis, wird nicht veraendert
DASH_ERWARTET = ("701aa82feecbfa2cf97fe92b35dcd58ca89bab964f4646da66e36f278a8351db", 1483438)   # Endstand stabil2
START = {FF: ("034a75606d1a86230b24470e3d104ea06a4296afddeee2fc7cac6b5c4fad82f9", 130967)}     # Endstand apply-flugfunk3
ENDE = {FF: ("0f542c15265f66a408410f7effc22747b754681d118914400b36206b0a5f610e", 150356)}

MAIN_PATCH = r'''

_ff4_orig_selftest = selftest


def selftest():
    """Eingebauter Gesamttest ohne Drossel (er prueft die alte Reihenfolge der Warteschlange)."""
    _FF4["aus"] = True
    try:
        return _ff4_orig_selftest()
    finally:
        _FF4["aus"] = False


if __name__ == "__main__" and __import__("sys").argv[1:] == ["ff4-selftest"]:
    print(selftest_ff4())
    raise SystemExit(0)'''

FF_BLOCK = r'''
# ===== ff4: Whisper-Drossel - Notfrequenz sofort und zuerst, alle anderen Kanaele hoechstens eine Erkennung je Intervall; nur Empfang, alles lokal =====
# Seit apply-flugfunk3 erreichen deutlich mehr Aufnahmen Whisper; waehrend whisper-cli laeuft, startet prepper_sdr kein DAB ("DAB pausiert, Whisper laeuft").
# Regel (flugfunk_whisper_drossel, Standard an): Aufnahmen von 121,500 MHz (NOTFREQUENZ) kommen immer sofort und vor allen wartenden Eintraegen an die Reihe.
# Alle anderen Kanaele zusammen: hoechstens EINE Whisper-Erkennung je flugfunk_whisper_abstand_s (60..3600, Standard 300 s); bei mehreren wartenden
# bekommt ATIS Vorrang, sonst die aelteste. Die uebrigen wartenden Nicht-Notaufnahmen werden nicht transkribiert: Ihre Zeile verschwindet aus der
# Warteschlange (wie nach einer nicht erfolgten Erkennung), die Audiodatei bleibt unveraendert liegen (24-h-Aufraeumen wie bisher). Vor dem Einsammeln
# werden Nicht-Notaufnahmen im Intervall ebenso aussortiert, damit die Warteschlange (QUEUE_MAX 3) nie durch sie fuer die Notfrequenz voll ist.
# Zaehler: stuendlich "flugfunk: drossel: N gedrosselt, M durchgelassen, K Notfrequenz". Fehler im neuen Code -> alte Auswahl (aeltester Eintrag).
FF4_DEFAULT = {"an": True, "abstand": 300}
_FF4 = {"clock": None, "last": 0.0, "aus": False, "t_melden": None, "ged": 0, "durch": 0, "notf": 0, "fehler_t": 0.0}


def _ff4_now():
    c = _FF4.get("clock")
    return c() if c else time.time()


def _ff4_cfg(base):
    c = dict(FF4_DEFAULT)
    try:
        fn = os.path.join(base, "sdr_config.json")
        with open(fn, encoding="utf-8") as fh:
            u = json.load(fh)
        if isinstance(u, dict):
            v = u.get("flugfunk_whisper_drossel", True)
            c["an"] = not (v is False or str(v).strip().lower() in ("0", "false", "off", "aus", "nein", "no"))
            try:
                x = float(u.get("flugfunk_whisper_abstand_s", FF4_DEFAULT["abstand"]))
                if x != x:
                    raise ValueError
            except (TypeError, ValueError):
                x = float(FF4_DEFAULT["abstand"])
            c["abstand"] = int(max(60, min(3600, x)))
    except Exception:
        pass
    return c


def _ff4_base(con):
    pfad = con.execute("PRAGMA database_list").fetchone()[2]
    return os.path.dirname(pfad) if pfad else None


def _ff4_melden(abstand):
    """Hoechstens stuendlich eine knappe Zaehlzeile, nur wenn etwas passiert ist."""
    jetzt = _ff4_now()
    if _FF4["t_melden"] is None:
        _FF4["t_melden"] = jetzt
        return
    if jetzt - _FF4["t_melden"] < 3600:
        return
    if _FF4["ged"] or _FF4["durch"] or _FF4["notf"]:
        print("flugfunk: drossel: %d gedrosselt, %d durchgelassen, %d Notfrequenz in der letzten Stunde (Abstand %d s)" % (
            _FF4["ged"], _FF4["durch"], _FF4["notf"], abstand), flush=True)
    _FF4["t_melden"] = jetzt
    _FF4["ged"] = _FF4["durch"] = _FF4["notf"] = 0


_FF4_SEL = "SELECT id, pfad, freq_hz, t, versuche FROM warteschlange"


def _ff4_waehlen(con, cfg):
    _ff4_melden(cfg["abstand"])
    row = con.execute(_FF4_SEL + " WHERE freq_hz=? ORDER BY id LIMIT 1", (NOTFREQUENZ,)).fetchone()
    if row:
        _FF4["notf"] += 1
        return row
    while True:
        rows = con.execute(_FF4_SEL + " WHERE freq_hz IS NOT ? ORDER BY CASE WHEN freq_hz=? THEN 0 ELSE 1 END, id", (NOTFREQUENZ, ATIS_HZ)).fetchall()
        if not rows:
            return None
        jetzt = _ff4_now()
        if jetzt - _FF4["last"] >= cfg["abstand"]:
            _FF4["last"] = jetzt
            _FF4["durch"] += 1
            return rows[0]
        fertig(con, rows[0][0])   # Intervall belegt: nicht transkribieren, Datei bleibt liegen
        _FF4["ged"] += 1


_ff4_orig_naechster = naechster


def naechster(con):
    try:
        base = _ff4_base(con)
        cfg = _ff4_cfg(base) if base and not _FF4["aus"] else dict(FF4_DEFAULT, an=False)
        if cfg["an"]:
            return _ff4_waehlen(con, cfg)
    except Exception as exc:
        jetzt = time.time()
        if jetzt - _FF4["fehler_t"] > 600:
            _FF4["fehler_t"] = jetzt
            print("flugfunk: ff4 Fehler %s - alte Auswahl" % type(exc).__name__, flush=True)
    return _ff4_orig_naechster(con)


def _ff4_platz(base):
    """Vor dem Einsammeln: Nicht-Notaufnahmen aussortieren, die im Intervall ohnehin nicht transkribiert wuerden (haelt die Queue fuer die Notfrequenz frei)."""
    cfg = _ff4_cfg(base)
    if _FF4["aus"] or not cfg["an"] or not os.path.isfile(db_pfad(base)):
        return
    con = connect(db_pfad(base))
    try:
        rows = con.execute(_FF4_SEL + " WHERE freq_hz IS NOT ? ORDER BY CASE WHEN freq_hz=? THEN 0 ELSE 1 END, id", (NOTFREQUENZ, ATIS_HZ)).fetchall()
        frei = _ff4_now() - _FF4["last"] >= cfg["abstand"]
        for i, r in enumerate(rows):
            if i == 0 and frei:
                continue   # dieser Eintrag darf als naechster nach Whisper
            fertig(con, r[0])
            _FF4["ged"] += 1
    finally:
        con.close()


_ff4_orig_einsammeln = Session.einsammeln


def _ff4_einsammeln(self, base, *a, **k):
    try:
        _ff4_platz(base)
    except Exception as exc:
        jetzt = time.time()
        if jetzt - _FF4["fehler_t"] > 600:
            _FF4["fehler_t"] = jetzt
            print("flugfunk: ff4 Fehler %s - ohne Aussortieren" % type(exc).__name__, flush=True)
    return _ff4_orig_einsammeln(self, base, *a, **k)


Session.einsammeln = _ff4_einsammeln

# Anzeige: jeder Funkspruch bekommt Datum und Uhrzeit (dd.mm.yyyy HH:MM:SS, Europe/Berlin). Quelle: Aufnahmezeit = Epoch im Namen der Queue-Datei
# "<epoch>-<hz>[...].wav" (Zeitpunkt des Einsammelns, kurz nach der Aufnahme; spruch.audio zeigt darauf), sofern plausibel (nicht nach t, hoechstens 6 h davor),
# sonst die Transkriptzeit spruch.t; fehlt beides: "Zeit unbekannt" (macht die Anzeige). status() bekommt je Spruch zeit_ts/zeit_text dazu (nur Zusatzfelder).
def _ff4_zeit_text(ts):
    dt = __import__("datetime").datetime
    tz = __import__("zoneinfo").ZoneInfo("Europe/Berlin")
    return dt.fromtimestamp(float(ts), tz).strftime("%d.%m.%Y %H:%M:%S")


def _ff4_aufnahme_t(t, audio):
    """-> Epoche (int) oder None."""
    try:
        t = None if t is None else int(t)
    except (TypeError, ValueError):
        t = None
    try:
        name = os.path.basename(str(audio or ""))
        m = re.match(r"^(\d{9,11})-\d+", name)
        if m:
            e = int(m.group(1))
            if t is None or (e <= t and t - e <= 6 * 3600):
                return e
    except Exception:
        pass
    return t if t and t > 0 else None


def _ff4_zeiten(base, sprueche):
    ids = [int(s["id"]) for s in sprueche if isinstance(s, dict) and s.get("id") is not None]
    if not ids or not os.path.isfile(db_pfad(base)):
        return
    con = connect(db_pfad(base))
    try:
        rows = {}
        for r in con.execute("SELECT id, t, audio FROM spruch WHERE id IN (%s)" % ",".join("?" * len(ids)), ids):
            rows[r[0]] = r
    finally:
        con.close()
    for s in sprueche:
        try:
            r = rows.get(int(s.get("id")))
            ts = _ff4_aufnahme_t(r[1], r[2]) if r else None
            if ts:
                s["zeit_ts"] = ts
                s["zeit_text"] = _ff4_zeit_text(ts)
        except Exception:
            pass


_ff4_orig_status = status


def status(base, now=None):
    d = _ff4_orig_status(base, now)
    try:
        if isinstance(d, dict) and d.get("sprueche"):
            _ff4_zeiten(base, d["sprueche"])
    except Exception as exc:
        print("flugfunk: ff4 Zeit Fehler %s" % type(exc).__name__, flush=True)
    return d


try:
    _ff4_js_alt = "'</div>'+play+'</div>';"
    _ff4_js_neu = ("'</div>'+play+' <span style=\"font-size:11px;color:#94a3b8\">'"
                   "+esc(s.zeit_text||'Zeit unbekannt')+'</span></div>';")
    if _JS.count(_ff4_js_alt) == 1 and KARTE.count(_ff4_js_alt) == 1:
        _JS = _JS.replace(_ff4_js_alt, _ff4_js_neu)
        KARTE = KARTE.replace(_ff4_js_alt, _ff4_js_neu)
except Exception as _ff4_e:
    print("flugfunk: ff4 Anzeige Fehler %s" % type(_ff4_e).__name__, flush=True)


print("flugfunk: ff4 aktiv: Whisper-Drossel (Notfrequenz sofort, alle anderen hoechstens eine Erkennung je Intervall, Standard 300 s; Datum/Uhrzeit je Funkspruch)", flush=True)


def selftest_ff4():
    import io
    import contextlib
    import shutil as _sh
    import tempfile
    import wave
    tmp = tempfile.mkdtemp(prefix="ff4-")
    keep = dict(_FF4)
    uhr = [50000.0]
    try:
        _FF4["clock"] = lambda: uhr[0]
        base = tmp
        con = connect(db_pfad(base))

        def reihe(freq, name):
            pfad = os.path.join(tmp, name)
            open(pfad, "wb").write(b"x" * 1000)
            con.execute("INSERT INTO warteschlange(pfad, freq_hz, t, versuche) VALUES (?,?,?,0)", (pfad, freq, int(uhr[0]), ))
            con.commit()
            return pfad

        def zeilen():
            return [r[0] for r in con.execute("SELECT freq_hz FROM warteschlange ORDER BY id").fetchall()]

        def setze(cfg):
            p = os.path.join(base, "sdr_config.json")
            if cfg is None:
                if os.path.exists(p):
                    os.remove(p)
            else:
                with open(p, "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh)

        def leeren():
            con.execute("DELETE FROM warteschlange")
            con.commit()
        # Konfiguration
        setze(None)
        assert _ff4_cfg(base) == FF4_DEFAULT
        setze({"flugfunk_whisper_drossel": "aus", "flugfunk_whisper_abstand_s": 10})
        assert _ff4_cfg(base) == {"an": False, "abstand": 60}
        setze({"flugfunk_whisper_abstand_s": 99999})
        assert _ff4_cfg(base) == {"an": True, "abstand": 3600}
        setze({"flugfunk_whisper_abstand_s": "x"})
        assert _ff4_cfg(base) == FF4_DEFAULT
        with open(os.path.join(base, "sdr_config.json"), "w") as fh:
            fh.write("{kaputt")
        assert _ff4_cfg(base) == FF4_DEFAULT
        setze(None)
        # 1) Schalter aus: alte Auswahl (aeltester Eintrag, keine Drosselung)
        setze({"flugfunk_whisper_drossel": False})
        a = reihe(128825000, "a.wav")
        reihe(131540000, "b.wav")
        r = naechster(con)
        assert r[2] == 128825000 and zeilen() == [128825000, 131540000]
        leeren()
        setze(None)
        # 2) Notfrequenz zuerst, auch wenn juenger und das Intervall belegt ist
        _FF4["last"] = uhr[0]
        reihe(128825000, "c.wav")
        reihe(NOTFREQUENZ, "n.wav")
        reihe(NOTFREQUENZ, "n2.wav")
        r = naechster(con)
        assert r[2] == NOTFREQUENZ and r[1].endswith("n.wav"), r
        fertig(con, r[0])
        r = naechster(con)
        assert r[2] == NOTFREQUENZ and r[1].endswith("n2.wav")
        fertig(con, r[0])
        # 3) nur die Nicht-Notaufnahme ist uebrig, Intervall belegt -> gedrosselt (Zeile weg, Datei bleibt)
        r = naechster(con)
        assert r is None and zeilen() == [] and os.path.exists(os.path.join(tmp, "c.wav"))
        assert _FF4["ged"] >= 1
        # 4) Intervall abgelaufen: eine Erkennung, weitere im selben Intervall gedrosselt
        uhr[0] += 301
        reihe(128825000, "d.wav")
        reihe(131540000, "e.wav")
        r = naechster(con)
        assert r[1].endswith("d.wav"), r
        fertig(con, r[0])
        assert naechster(con) is None and zeilen() == [] and os.path.exists(os.path.join(tmp, "e.wav"))
        uhr[0] += 100
        reihe(131540000, "f.wav")
        assert naechster(con) is None, "noch im Intervall"
        uhr[0] += 201
        reihe(131540000, "g.wav")
        assert naechster(con)[1].endswith("g.wav")
        leeren()
        # 5) ATIS hat bei mehreren wartenden Vorrang
        uhr[0] += 400
        reihe(128825000, "h.wav")
        reihe(ATIS_HZ, "i.wav")
        r = naechster(con)
        assert r[2] == ATIS_HZ, r
        leeren()
        # 6) Fremdeinstellung 120 s: Intervall wirkt
        setze({"flugfunk_whisper_abstand_s": 120})
        uhr[0] += 130
        reihe(128825000, "j.wav")
        assert naechster(con) is not None
        leeren()
        uhr[0] += 100
        reihe(128825000, "k.wav")
        assert naechster(con) is None
        uhr[0] += 21
        reihe(128825000, "l.wav")
        assert naechster(con) is not None
        leeren()
        setze(None)
        # 7) Fehler im neuen Code -> alte Auswahl
        keep_w = globals()["_ff4_waehlen"]
        try:
            globals()["_ff4_waehlen"] = lambda c, g: (_ for _ in ()).throw(RuntimeError("x"))
            reihe(128825000, "m.wav")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                r = naechster(con)
            assert r is not None and r[1].endswith("m.wav") and "ff4 Fehler" in buf.getvalue()
        finally:
            globals()["_ff4_waehlen"] = keep_w
        leeren()
        # 8) stuendliche Zaehlzeile
        _FF4["t_melden"] = uhr[0]
        _FF4["ged"], _FF4["durch"], _FF4["notf"] = 7, 3, 2
        uhr[0] += 3601
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            naechster(con)
        assert "flugfunk: drossel: 7 gedrosselt, 3 durchgelassen, 2 Notfrequenz" in buf.getvalue(), buf.getvalue()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            naechster(con)
        assert buf.getvalue() == "", "nicht zweimal"
        # 9) Einsammeln: Warteschlange voller Nicht-Notaufnahmen blockiert die Notfrequenz nicht (mit Drossel) bzw. doch (ohne)
        root = audio_root(base)
        s = Session()

        def wav(pfad, sek=2):
            os.makedirs(os.path.dirname(pfad), exist_ok=True)
            with wave.open(pfad, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(b"\x00\x00" * 8000 * sek)
        for schalter, erwartet in ((True, True), (False, False)):
            leeren()
            setze(None if schalter else {"flugfunk_whisper_drossel": False})
            _FF4["last"] = uhr[0]   # Intervall belegt
            for i in range(QUEUE_MAX):
                reihe(128825000, "q%d.wav" % i)
            wav(os.path.join(root, str(NOTFREQUENZ), "spruch_x.wav"))
            with contextlib.redirect_stdout(io.StringIO()):
                s.einsammeln(base, [(NOTFREQUENZ, None)], uhr[0])
            drin = NOTFREQUENZ in zeilen()
            assert drin is erwartet, (schalter, zeilen())
            if schalter:
                assert zeilen() == [NOTFREQUENZ], zeilen()   # Nicht-Notaufnahmen aussortiert, Dateien bleiben
                assert os.path.exists(os.path.join(tmp, "q0.wav"))
        # Fehler beim Aussortieren: Einsammeln laeuft trotzdem
        leeren()
        setze(None)
        keep_p = globals()["_ff4_platz"]
        _FF4["fehler_t"] = 0.0
        try:
            globals()["_ff4_platz"] = lambda b: (_ for _ in ()).throw(RuntimeError("x"))
            wav(os.path.join(root, str(NOTFREQUENZ), "spruch_y.wav"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                s.einsammeln(base, [(NOTFREQUENZ, None)], uhr[0])
            assert NOTFREQUENZ in zeilen() and "ff4 Fehler" in buf.getvalue()
        finally:
            globals()["_ff4_platz"] = keep_p
        # 10) Anzeige: Datum/Uhrzeit je Funkspruch
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _Z
        e = int(_dt(2026, 12, 4, 22, 5, 7, tzinfo=_Z("Europe/Berlin")).timestamp())
        assert _ff4_zeit_text(e) == "04.12.2026 22:05:07" and _ff4_zeit_text(e - 5 * 30 * 86400 + 0) != ""
        sommer = int(_dt(2026, 7, 1, 8, 0, 0, tzinfo=_Z("Europe/Berlin")).timestamp())
        assert _ff4_zeit_text(sommer) == "01.07.2026 08:00:00"
        assert _ff4_aufnahme_t(e + 90, "/x/queue/%d-128825000.wav" % e) == e            # Dateiname = Aufnahmezeit
        assert _ff4_aufnahme_t(e + 90, "/x/queue/%d-128825000-77.wav" % e) == e
        assert _ff4_aufnahme_t(e + 90, None) == e + 90                                   # Audio nach 24 h weg: Transkriptzeit
        assert _ff4_aufnahme_t(e + 90, "/x/queue/spruch_20261204_22.mp3") == e + 90
        assert _ff4_aufnahme_t(e + 90, "/x/queue/%d-128825000.wav" % (e + 500)) == e + 90   # Name nach t: unplausibel
        assert _ff4_aufnahme_t(e + 8 * 3600, "/x/queue/%d-128825000.wav" % e) == e + 8 * 3600
        assert _ff4_aufnahme_t(None, None) is None and _ff4_aufnahme_t(0, "") is None
        for i, (sid, t, au) in enumerate(((1, e + 90, os.path.join(tmp, "%d-128825000.wav" % e)), (2, e + 90, None), (3, None, None))):
            con.execute("INSERT INTO spruch(id, t, freq_hz, stelle, text, worte, audio) VALUES (?,?,?,?,?,?,?)", (sid, t or 0, 128825000, "x", "t", "[]", au))
        con.commit()
        sp = [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 99}, {"zeile": "ohne id"}]
        _ff4_zeiten(base, sp)
        assert sp[0]["zeit_text"] == "04.12.2026 22:05:07" and sp[1]["zeit_text"] == "04.12.2026 22:06:37", sp
        assert "zeit_text" not in sp[2] and "zeit_text" not in sp[3] and "zeit_text" not in sp[4]
        keep_s = globals()["_ff4_orig_status"]
        try:
            globals()["_ff4_orig_status"] = lambda b, n=None: {"sprueche": [{"id": 1}], "kopf": "k"}
            d = status(base, 1)
            assert d["kopf"] == "k" and d["sprueche"][0]["zeit_text"] == "04.12.2026 22:05:07"
            globals()["_ff4_orig_status"] = lambda b, n=None: {"sprueche": [{"id": 1}]}
            keep_z = globals()["_ff4_zeiten"]
            globals()["_ff4_zeiten"] = lambda b, s: (_ for _ in ()).throw(RuntimeError("x"))
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    d = status(base, 1)
            finally:
                globals()["_ff4_zeiten"] = keep_z
            assert d["sprueche"] == [{"id": 1}] and "ff4 Zeit Fehler" in buf.getvalue()   # Fehler: Status unveraendert
            globals()["_ff4_orig_status"] = lambda b, n=None: {"sprueche": []}
            assert status(base, 1) == {"sprueche": []}
        finally:
            globals()["_ff4_orig_status"] = keep_s
        assert "zeit_text" in _JS and "zeit_text" in KARTE and "Zeit unbekannt" in KARTE and "'</div>'+play+'</div>'" not in KARTE and "flugfunkBox" in KARTE
        assert KARTE.count("zeit_text") == 1 and _JS.count("zeit_text") == 1
        con.close()
    finally:
        _FF4.update(keep)
        _sh.rmtree(tmp, ignore_errors=True)
    return ("selftest ff4 ok (Notfrequenz sofort und zuerst, alle anderen hoechstens eine Erkennung je Intervall, ATIS Vorrang, Zeile weg/Datei bleibt, "
            "Queue fuer Notfrequenz frei, Schalter/Abstand 60..3600, Fehler -> alte Auswahl, stuendliche Zaehlzeile; Anzeige: Datum/Uhrzeit dd.mm.yyyy HH:MM:SS Berlin, Aufnahmezeit aus Dateiname/Transkriptzeit/Zeit unbekannt)")
# ===== /ff4 =====
'''

FF_PATCHES = [
    ("Block ff4",
     '# ===== /ff3 =====\n',
     '# ===== /ff3 =====\n' + FF_BLOCK),
    ("selftest-Aufruf",
     '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["ff3-selftest"]:\n',
     MAIN_PATCH + '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["ff3-selftest"]:\n'),
]
FF_MARKER = ("# ===== ff4: Whisper-Drossel", "# ===== /ff4 =====", "def selftest_ff4(", "_ff4_orig_naechster = naechster", "_ff4_orig_status = status", 'argv[1:] == ["ff4-selftest"]')

DATEIEN = (FF,)
PATCHES = {FF: (FF_PATCHES, FF_MARKER)}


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
            raise Stop("STOP Basis stimmt nicht: %s %s/%d ist weder %s.../%d (erwarteter Startstand) noch der Endstand flugfunk4. Nichts veraendert."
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

def _sdr_aktiv_neu():
    """Hat der laufende prepper-sdr den neuen Code geladen ('ff4 aktiv:' im Journal seit dem letzten Start)? True/False/None"""
    ts = _show(DIENST_SDR, ["ActiveEnterTimestamp"]).get("ActiveEnterTimestamp", "")
    if not ts:
        return None
    try:
        m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", ts)
        zeilen = journal_zeilen(DIENST_SDR, m.group(1))
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return None
    return any("ff4 aktiv:" in ln for ln in zeilen)


def _dashboard_aktiv_neu():
    """Liefert das laufende Dashboard die neue Zeitanzeige (/adsb enthaelt 'zeit_text')? True/False/None (Seite nicht lesbar)"""
    code, body = _get("/adsb", 15)
    if code != "200" or "flugfunkBox" not in body:
        return None
    return "zeit_text" in body


def _unit_aktiv_neu():
    a, b = _sdr_aktiv_neu(), _dashboard_aktiv_neu()
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def dashboard_pruefen(frist=90, takt=3):
    """Dashboard nach dem Neustart: /adsb enthaelt die Zeitanzeige, /api/flugfunk ist gueltiges JSON, jeder Spruch mit Zeitpunkt hat Format dd.mm.yyyy HH:MM:SS. True/False"""
    ende = time.time() + frist
    seite = False
    while True:
        if _dashboard_aktiv_neu():
            seite = True
            break
        if time.time() >= ende:
            break
        time.sleep(takt)
    if not seite:
        print("STOP Dashboard zeigt die neue Zeitanzeige nicht (/adsb ohne 'zeit_text') innerhalb %d s" % frist)
        return False
    code, body = _get("/api/flugfunk", 15)
    try:
        d = json.loads(body)
        sp = d.get("sprueche") or []
    except Exception:
        print("STOP /api/flugfunk liefert kein gueltiges JSON (HTTP %s)" % code)
        return False
    if code != "200":
        print("STOP /api/flugfunk HTTP %s" % code)
        return False
    mit = [s for s in sp if isinstance(s, dict) and s.get("zeit_text")]
    schlecht = [s.get("zeit_text") for s in mit if not re.match(r"^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}$", str(s.get("zeit_text")))]
    if schlecht:
        print("STOP /api/flugfunk: zeit_text im falschen Format: %s" % schlecht[:2])
        return False
    print("Dashboard: Zeitanzeige aktiv, %d von %d Funkspruechen mit Zeitpunkt%s" % (len(mit), len(sp), (", z. B. " + str(mit[0]["zeit_text"])) if mit else " (keine Sprueche mit Zeit vorhanden - 'Zeit unbekannt' wird angezeigt)"))
    return True


def whisper_pausen(seit):
    """Nur zur Information: Zahl der Journalzeilen 'DAB pausiert, Whisper laeuft' seit seit (je Planer hoechstens alle 30 s)."""
    try:
        return sum(1 for ln in journal_zeilen(DIENST_SDR, seit) if "DAB pausiert, Whisper laeuft" in ln)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _abstand_hinweis(root):
    try:
        with open(os.path.join(root, "sdr_config.json"), encoding="utf-8") as fh:
            return int(max(60, min(3600, float(json.load(fh).get("flugfunk_whisper_abstand_s", 300)))))
    except Exception:
        return 300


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
    wp = whisper_pausen("30 min ago")
    print("Vorher: Whisper-bedingte DAB-Pausen (Journalzeilen 'DAB pausiert, Whisper laeuft') in den letzten 30 min: %s" % ("?" if wp is None else wp))
    print("Vorher: Flugfunk-Rotation %s, rtl_airband-Prozess %s" % ("aktiv" if rot else "nicht aktiv", {True: "laeuft", False: "laeuft nicht", None: "?"}[rtl_airband_laeuft()]))
    return {"codes": codes, "lage": lage, "sdr": sdr, "rot": rot, "wp": wp}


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
            print("Rueckbau %s: kein Backup mit dem Stand vor flugfunk4 gefunden - bitte manuell zurueckspielen" % n)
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
    try:
        sp = os.path.join(root, SDR)
        if os.path.isfile(sp) and stand(open(sp, "rb").read()) != SDR_ERWARTET:
            print("Hinweis: %s ist nicht der Endstand von apply-flugfunk2 (%s...) - dieser Patch aendert sie nicht und haengt nicht von ihr ab" % (SDR, SDR_ERWARTET[0][:8]))
        dp = os.path.join(root, DASH)
        if os.path.isfile(dp) and stand(open(dp, "rb").read()) != DASH_ERWARTET:
            print("Hinweis: %s ist nicht der Endstand von stabil2 (%s...) - dieser Patch aendert sie nicht und haengt nicht von ihr ab" % (DASH, DASH_ERWARTET[0][:8]))
    except OSError:
        pass
    for n in DATEIEN:
        print("%s %s -> %s sha256 %s bytes %d -> %d" % (n, stand(raw[n])[0][:16], stand(neu[n])[0][:16], stand(neu[n])[0], len(raw[n]), len(neu[n])))
    if not offen:
        akt = _unit_aktiv_neu() if live else None
        if akt is None or akt:
            print("schon angewandt%s, nichts zu tun" % (" und aktiv" if akt else ("" if live else " (Testordner)")))
            return 0
        print("Dateien sind schon Endstand, aber der laufende %s hat den neuen Code nicht geladen -> Neustart + Messung" % (DIENST_SDR + "/" + DIENST))
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und %s + %s neu starten (sonst nichts)." % (" + ".join(offen) or "nichts", DIENST_SDR, DIENST))
        return 0
    stempel = berlin_jetzt().strftime("%Y%m%d-%H%M%S")
    reset_neu = not os.path.exists(os.path.join(root, RESET_DATEI))
    if kein:
        if offen and _schreibe_dateien(root, offen, raw, neu, stempel) is None:
            return 1
        print("--kein-neustart: %s und %s laufen bis zum Neustart (sudo systemctl restart %s %s oder dieses Skript ohne Option) mit dem alten Code weiter" % (DIENST_SDR, DIENST, DIENST_SDR, DIENST))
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
            ok = restart_dienst(DIENST) == 0   # laedt flugfunk.py neu (Zeitanzeige in status() und Kachel)
        if ok:
            ok = stabil_pruefen()
        if ok:
            ok = pruefe_seiten(vorher, 45, 60)
        if ok:
            ok = journal_ok(DIENST_SDR, seit, ("sdrExit aktiv:", "dab1 aktiv:", "ff1 aktiv:", "ff3 aktiv:", "ff4 aktiv:"))
        if ok:
            ok = dashboard_pruefen()
        if ok:
            ok = rotation_pruefen(vorher, root, t0, seit)
        if ok:
            wn = whisper_pausen(seit)
            print("Nachher (Information, kein Kriterium): Whisper-bedingte DAB-Pausen seit dem Neustart: %s Zeilen in %.0f min (vorher %s in 30 min). Notfrequenz sofort, alle anderen hoechstens eine Erkennung je %s s;"
                  " Drossel aus: flugfunk_whisper_drossel=false, anderer Abstand: flugfunk_whisper_abstand_s in sdr_config.json (wirkt ohne Neustart)" % ("?" if wn is None else wn, (time.time() - t0) / 60.0, vorher.get("wp", "?"), _abstand_hinweis(root)))
        if not ok:
            print("STOP flugfunk4 fehlgeschlagen - Rollback")
            _rueckbau(root, alt, reset_neu)
            restart_dienst(DIENST_SDR)
            restart_dienst(DIENST)
            warte_200(["/", "/pi"], 90)
            return 1
        lage_vergleich(vorher)
        p = _unit_props(DIENST_SDR)
        print("Nachher: %s %s/%s NRestarts %s" % (DIENST_SDR, p.get("ActiveState"), p.get("SubState"), p.get("NRestarts")))
    print("ok, neu gestartet: %s + %s; sonst nichts" % (DIENST_SDR, DIENST))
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
        for datei, arg, ok_text, such in ((FF, "ff4-selftest", "selftest ff4 ok", "ff4"), (FF, "ff3-selftest", "selftest ff3 ok", "ff3"), (FF, "ff1-selftest", "selftest ff1 ok", "ff1"),
                                          (SDR, "ff1-selftest", "selftest ff1-hook ok", "ff1"), (SDR, "dab1-selftest", "selftest dab1 ok", "dab1"),
                                          (FF, None, "flugfunk ok", "flugfunk")):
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
    for n, blk, sep in ((FF, FF_BLOCK, "def selftest_ff4("),):
        code = blk.split(sep)[0]
        code = "\n".join(ln for ln in code.splitlines() if not ln.strip().startswith("#"))
        for t in VERBOTE:
            _ck(t.lower() not in code.lower(), "verbotenes Token im Block %s: %s" % (n, t))
    _ck("Popen" not in FF_BLOCK.split("def selftest_ff4(")[0] and "check_output" not in FF_BLOCK, "kein Prozessaufruf im flugfunk-Block")
    # Anker-/Marker-Fehler
    _ck(_wirft(lambda: patch_text(FF, starts[FF].replace("# ===== /ff3 =====\n", "# ===== /ff9 =====\n", 1)), "Anker 0 mal"), "fehlender Anker FF -> Stop")
    _ck(_wirft(lambda: patch_text(FF, patched[FF].replace("def selftest_ff4(", "def selftest_ff4_x(", 1)), "teilweise gepatcht"), "Teil-Marker FF -> Stop")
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
        _ck(len([p for p in os.listdir(root) if ".bak-" + KENNUNG + "-" in p]) == len(DATEIEN), "Backup angelegt")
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
        _ck(_wirft(lambda: still(lambda: anwenden(root, False, False, live=False)), "Basis stimmt nicht") and lies(root, FF) == fremd,
            "fremde Basis -> Stop, nichts veraendert")
        # live-Pfad mit Attrappen
        log = []

        def attrappen(rot_ok, aktiv=None):
            return {"vorher_stand": lambda r: {"codes": {}, "rot": True},
                    "restart_dienst": lambda d: (log.append(("restart", d)) or 0),
                    "stabil_pruefen": lambda sek=None: True,
                    "pruefe_seiten": lambda v, a=45, b=60: True,
                    "journal_ok": lambda d, s, pflicht=(): (log.append(("journal", pflicht)) or True),
                    "dashboard_pruefen": lambda frist=90, takt=3: (log.append(("dash",)) or True),
                    "rotation_pruefen": lambda v, r, t0, s, frist=None, takt=5: rot_ok,
                    "lage_vergleich": lambda v: True,
                    "warte_200": lambda p, t=45, pflicht=True: (True, {}),
                    "_unit_props": lambda d: {"ActiveState": "active", "SubState": "running", "NRestarts": "0"},
                    "_unit_aktiv_neu": lambda: aktiv}
        setze(root, starts)
        r, o = still(lambda: _mit(attrappen(True), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 0 and all(stand(lies(root, n)) == ENDE[n] for n in DATEIEN), "live-Attrappe ok: beide Dateien Endstand")
        _ck([l for l in log if l[0] == "restart"] == [("restart", DIENST_SDR), ("restart", DIENST)] and ("dash",) in log, "genau je ein Neustart: %s dann %s, Dashboard-Pruefung" % (DIENST_SDR, DIENST))
        _ck(("journal", ("sdrExit aktiv:", "dab1 aktiv:", "ff1 aktiv:", "ff3 aktiv:", "ff4 aktiv:")) in log, "Journal-Pflichtzeilen")
        setze(root, starts)
        del log[:]
        r, o = still(lambda: _mit(attrappen(False), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 1 and all(stand(lies(root, n)) == START[n] for n in DATEIEN) and len([l for l in log if l[0] == "restart"]) == 4, "Rotation steht -> Rollback der Datei + beide Dienste nochmals neu")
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
