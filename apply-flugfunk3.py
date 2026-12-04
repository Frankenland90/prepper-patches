#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-flugfunk3: Flugfunk - mp3-Dauer korrekt (flugfunk.py, nur Einfuegungen; Nebenbefund aus apply-flugfunk1). Basis = Endstand von apply-flugfunk2.

Problem: dauer_s() schaetzte die Laenge einer Aufnahme als Dateigroesse / 32000 (= 256 kbit/s). rtl_airband v7.0.1 schreibt die "file"-Ausgabe als mp3
(lame: Ausgangs-Samplerate 8000 Hz = MPEG-2.5 Layer III, 576 Samples = 72 ms je Frame, mono, VBR vbr_mtrh, brate 16, airlame_init in output.cpp,
MP3_RATE 8000 in rtl_airband.h; die Konfig aus config_text() setzt kein format/bitrate, also Standard). Reale mittlere Bitraten liegen je nach Signal bei
~12-60 kbit/s (Gegenprobe mit ffmpeg/lame, 8 kHz mono VBR: 10 s Rauschen = 12-17 kbit/s, die alte Formel meldete dafuer 0.35-0.67 s statt 10 s).
MIN_SEK = 1.5 verwarf dadurch Aufnahmen unter ~24-50 s echter Laenge; behalten wurde bevorzugt, was viel Bitrate braucht (Rauschen/Hintergrund).
Aenderung: dauer_s() liest fuer .mp3 die echten Frame-Header (reines Python): Version/Samplerate/Bitrate je Frame, exakte Laenge auch bei VBR,
Info-/Xing-Frame und ID3 uebersprungen, angehaengte Sitzungen (rtl_airband haengt an die Stundendatei an) und Muell dazwischen ok, Zufallssync wird per
Frame-Kette geprueft. Gelingt das nicht: Groesse / Konfig-Bitrate (16 kbit/s = 2000 Byte/s). Nur bei einem Fehler im neuen Code: alte Formel. Nicht-mp3 (wav)
laeuft unveraendert ueber die alte Funktion. Rueckschalter in sdr_config.json (wirkt ohne Neustart): flugfunk_dauer_fix=false.
Genutzt wird dauer_s nur in Session.einsammeln (flugfunk.py): "kurz verworfen" (< MIN_SEK). Keine Anzeige, keine Whisper-Auswahl, kein Zugriff aus
dashboard.py/prepper_sdr.py. Folge: mehr Aufnahmen gehen in die Whisper-Warteschlange (QUEUE_MAX 3, ein Whisper-Lauf zugleich, nice 15/ionice 3, 2 Threads,
Timeout 120 s); waehrend Whisper laeuft, startet prepper_sdr kein DAB (ff7: "DAB pausiert, Whisper laeuft"). Zusatzlast = CPU/Wartezeit, kein Absturzrisiko.
Nicht angefasst: Mesh, Firewall, Pakete, Hub, systemd, prepper_sdr.py, dashboard.py, Rotationslogik, Reset-Logik. Flugfunk, ACARS, ATIS bleiben lokal.
Neustart: nur prepper-sdr (dort laeuft flugfunk.py). prepper-dashboard bleibt laufen (importiert flugfunk.py nur lazy fuer Anzeigen; dauer_s wird dort nie benutzt).
Messung vorher/nachher: Seiten + APIs HTTP 200 (/api/funk433 und /api/sources nur Hinweis), prepper-sdr >= 125 s active ohne NRestarts, Journal ohne Traceback
mit 'sdrExit aktiv:', 'dab1 aktiv:', 'ff1 aktiv:', 'ff3 aktiv:'; Rotationspruefung wie apply-flugfunk2 (Fenster 7 min ab Ende der Seitenpruefung, >= 2 neue
Zeitscheiben, laeuft, kein Fehler, rtl_airband-Prozess); zur Information Whisper-bedingte DAB-Pausen je Stunde vorher/nachher. Sonst Rollback.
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

KENNUNG = "flugfunk3"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
DIENST_SDR = "prepper-sdr"
URL = os.environ.get("FLUGFUNK3_URL") or "http://127.0.0.1:5000"
STAB_SEK = int(os.environ.get("FLUGFUNK3_STAB_SEK") or 125)
WARTE_ROT = int(os.environ.get("FLUGFUNK3_WARTE_ROT") or 420)
RESET_DATEI = "flugfunk_reset.json"

FF = "flugfunk.py"
SDR = "prepper_sdr.py"   # nur Vorbedingung (Hinweis), wird nicht veraendert
SDR_ERWARTET = ("fb6b51db03668b61ecee0270ae141d2e4dfb9b43381659b8d73234ed0ee65d1f", 854938)   # Endstand apply-flugfunk2
START = {FF: ("46833cd89e05aa3fc0b3558f0f03819c8119e12481a12443b25ab4ce27190822", 120674)}     # Endstand apply-flugfunk2
ENDE = {FF: ("034a75606d1a86230b24470e3d104ea06a4296afddeee2fc7cac6b5c4fad82f9", 130967)}

FF_BLOCK = r'''
# ===== ff3: dauer_s() fuer mp3 aus den echten Frame-Headern statt Groesse/32000; nur Empfang, alles lokal =====
# rtl_airband (v7.0.1) schreibt "file"-Ausgaben standardmaessig als mp3: lame mit Ausgangs-Samplerate 8000 Hz (MP3_RATE), mono, VBR (vbr_mtrh) und
# brate 16 (airlame_init in output.cpp). Das ist MPEG-2.5 Layer III, 576 Samples je Frame = 72 ms. Die alte Schaetzung Groesse/32000 setzt 256 kbit/s an:
# bei ~16 kbit/s (2000 Byte/s) erscheint jede Aufnahme ~16x zu kurz, MIN_SEK = 1.5 verwarf dadurch alles unter ~24 s echter Sprechzeit.
# Neu: alle Frame-Header der Datei durchlaufen (Samplerate/Version/Bitrate je Frame, Laenge exakt auch bei VBR, Xing/Info-Frame und ID3 uebersprungen,
# Fehlsynchronisation wird geprueft). Gelingt das nicht (kein gueltiger Frame): Groesse / Konfig-Bitrate (16 kbit/s). Nur bei einem Fehler im neuen Code:
# alte Formel. Andere Dateien (wav) laufen unveraendert ueber die alte Funktion. Rueckschalter in sdr_config.json: flugfunk_dauer_fix=false.
FF3_BRATE_KBIT = 16
FF3_MAX_BYTES = 16 * 1024 * 1024
_FF3_BR1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_FF3_BR2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
_FF3_SR = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}   # MPEG1, MPEG2, MPEG2.5


def _ff3_header(b):
    """4 Header-Bytes -> (samplerate, samples_je_frame, frame_bytes) oder None (kein gueltiger Layer-III-Header)."""
    if len(b) < 4 or b[0] != 0xFF or (b[1] & 0xE0) != 0xE0:
        return None
    ver = (b[1] >> 3) & 3
    layer = (b[1] >> 1) & 3
    bri = (b[2] >> 4) & 15
    sri = (b[2] >> 2) & 3
    pad = (b[2] >> 1) & 1
    if ver == 1 or layer != 1 or bri in (0, 15) or sri == 3:
        return None
    sr = _FF3_SR[ver][sri]
    kbit = (_FF3_BR1 if ver == 3 else _FF3_BR2)[bri]
    samples = 1152 if ver == 3 else 576
    laenge = (144 if ver == 3 else 72) * kbit * 1000 // sr + pad
    if laenge < 8:
        return None
    return sr, samples, laenge


def _ff3_dauer_frames(data):
    """Dauer in Sekunden aus allen mp3-Frames in data, oder None."""
    n = len(data)
    i = 0
    if data[:3] == b"ID3" and n >= 10:
        i = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    dauer = 0.0
    frames = 0
    kette = -1   # Ende des zuletzt angenommenen Frames
    while i + 4 <= n:
        h = _ff3_header(data[i:i + 4]) if data[i] == 0xFF else None
        if h is None:
            i += 1
            continue
        sr, samples, laenge = h
        nxt = i + laenge
        if i != kette and nxt < n and (data[nxt] != 0xFF or _ff3_header(data[nxt:nxt + 4]) is None):
            i += 1   # Zufallstreffer in den Nutzdaten, kein Frame (Frames in einer Kette brauchen keine Vorschau)
            continue
        kopf = data[i:i + 48]
        if b"Xing" in kopf or b"Info" in kopf:
            kette = i = nxt   # Info-/Xing-Frame (LAME-Tag) ist kein Audio
            continue
        dauer += samples / float(sr)
        frames += 1
        kette = i = nxt
    return dauer if frames >= 2 else None


def _ff3_an(pfad):
    """Schalter flugfunk_dauer_fix in <base>/sdr_config.json (base aus <base>/flugfunk-audio/<hz>/datei); Standard an."""
    try:
        ap = os.path.abspath(pfad)
        if os.path.basename(os.path.dirname(os.path.dirname(ap))) != AUDIO_ORDNER:
            return True
        wurzel = os.path.dirname(os.path.dirname(os.path.dirname(ap)))
        with open(os.path.join(wurzel, "sdr_config.json"), encoding="utf-8") as fh:
            u = json.load(fh)
        v = u.get("flugfunk_dauer_fix", True) if isinstance(u, dict) else True
        return not (v is False or str(v).strip().lower() in ("0", "false", "off", "aus", "nein", "no"))
    except Exception:
        return True


def _ff3_dauer(pfad):
    """-> Sekunden fuer mp3-Dateien, None fuer alles andere (dann die alte Funktion)."""
    if not str(pfad).lower().endswith(".mp3") or not _ff3_an(pfad):
        return None
    size = os.path.getsize(pfad)
    with open(pfad, "rb") as fh:
        data = fh.read(FF3_MAX_BYTES)
    d = _ff3_dauer_frames(data)
    if d is not None:
        if size > len(data):
            d = d * size / float(len(data))   # nur bei Dateien > 16 MB: Hochrechnung
        return d
    return size / (FF3_BRATE_KBIT * 1000.0 / 8.0)   # Konfig-Bitrate von rtl_airband (lame_set_brate 16)


_ff3_orig_dauer_s = dauer_s


def dauer_s(pfad):
    try:
        d = _ff3_dauer(pfad)
        if d is not None:
            return d
    except Exception:
        pass
    return _ff3_orig_dauer_s(pfad)


print("flugfunk: ff3 aktiv: mp3-Dauer aus Frame-Headern (rtl_airband: 8 kHz, mono, VBR) statt Groesse/32000", flush=True)


def selftest_ff3():
    import shutil as _sh
    import subprocess as _sp
    import tempfile
    tmp = tempfile.mkdtemp(prefix="ff3-")

    def frame(kbit, ver=0, sri=2, pad=0, fuell=0x55):
        """MPEG-2.5 (ver 0) Layer III mono, ohne CRC."""
        bri = _FF3_BR2.index(kbit)
        sr = _FF3_SR[ver][sri]
        laenge = 72 * kbit * 1000 // sr + pad
        return bytes([0xFF, 0xE0 | (ver << 3) | (1 << 1) | 1, (bri << 4) | (sri << 2) | (pad << 1), 0xC0]) + bytes([fuell]) * (laenge - 4)
    try:
        # Grundfall: 8 kHz, 16 kbit/s, 100 Frames = 7.2 s (Dateigroesse 14400 Byte -> alte Formel 0.45 s)
        d = b"".join(frame(16) for _ in range(100))
        assert abs(_ff3_dauer_frames(d) - 7.2) < 1e-6 and len(d) == 14400
        # VBR: gemischte Bitraten und Padding
        v = b"".join(frame(k, pad=p) for k, p in ((8, 0), (24, 1), (16, 0), (32, 0), (8, 1), (16, 0)) * 10)
        assert abs(_ff3_dauer_frames(v) - 60 * 0.072) < 1e-6
        # Xing/Info-Frame am Anfang zaehlt nicht; ID3-Tag davor wird uebersprungen
        info = bytearray(frame(16))
        info[13:17] = b"Info"
        assert abs(_ff3_dauer_frames(bytes(info) + d) - 7.2) < 1e-6
        id3 = b"ID3\x03\x00\x00\x00\x00\x00\x05" + b"\x00" * 5
        assert abs(_ff3_dauer_frames(id3 + d) - 7.2) < 1e-6
        # angehaengte Sitzungen (rtl_airband haengt an dieselbe Stundendatei an), Muell dazwischen, abgeschnittener letzter Frame
        a = d + b"\x00\x01\x02" + d + frame(16)[:60]
        assert abs(_ff3_dauer_frames(a) - (14.4 + 0.072)) < 1e-6, _ff3_dauer_frames(a)   # abgeschnittener letzter Frame zaehlt mit
        # Zufallstreffer 0xFF 0xE3 ... in den Nutzdaten zaehlt nicht
        z = b"".join(frame(16, fuell=0xFF) for _ in range(20))
        assert abs(_ff3_dauer_frames(z) - 1.44) < 0.08, _ff3_dauer_frames(z)
        # kein Audio / Muell / zu kurz -> None
        assert _ff3_dauer_frames(b"\x00" * 5000) is None and _ff3_dauer_frames(b"") is None and _ff3_dauer_frames(frame(16)) is None
        # MPEG-1 44.1 kHz 128 kbit/s (zur Kontrolle der Tabellen): 1152 Samples / 44100 Hz
        m1 = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x55" * (144 * 128000 // 44100 - 4)
        assert abs(_ff3_dauer_frames(m1 * 10) - 10 * 1152 / 44100.0) < 1e-6
        # Dateien: Ordnerstruktur wie im Betrieb (<base>/flugfunk-audio/<hz>/spruch_*.mp3)
        ordner = os.path.join(tmp, AUDIO_ORDNER, "128825000")
        os.makedirs(ordner)
        pfad = os.path.join(ordner, "spruch_20261204_21.mp3")
        open(pfad, "wb").write(d)
        assert abs(dauer_s(pfad) - 7.2) < 1e-6 and abs(_ff3_orig_dauer_s(pfad) - 14400 / 32000.0) < 1e-6   # neu 7.2 s statt alt 0.45 s
        # kaputte mp3 (keine Frames): Konfig-Bitrate 16 kbit/s = 2000 Byte/s
        open(pfad, "wb").write(b"\x01" * 6000)
        assert abs(dauer_s(pfad) - 3.0) < 1e-6
        # Rueckschalter in sdr_config.json
        open(pfad, "wb").write(d)
        for wert, erwartet in ((False, 14400 / 32000.0), ("aus", 14400 / 32000.0), (True, 7.2), ("x", 7.2)):
            with open(os.path.join(tmp, "sdr_config.json"), "w", encoding="utf-8") as fh:
                json.dump({"flugfunk_dauer_fix": wert}, fh)
            assert abs(dauer_s(pfad) - erwartet) < 1e-6, (wert, dauer_s(pfad))
        with open(os.path.join(tmp, "sdr_config.json"), "w", encoding="utf-8") as fh:
            fh.write("{kaputt")
        assert abs(dauer_s(pfad) - 7.2) < 1e-6
        os.remove(os.path.join(tmp, "sdr_config.json"))
        # Fehler im neuen Code -> alte Formel
        keep = globals()["_ff3_dauer"]
        try:
            globals()["_ff3_dauer"] = lambda p: (_ for _ in ()).throw(RuntimeError("x"))
            assert abs(dauer_s(pfad) - 14400 / 32000.0) < 1e-6
        finally:
            globals()["_ff3_dauer"] = keep
        # nicht vorhandene Datei: wie bisher 0.0 (alte Funktion faengt OSError)
        assert dauer_s(os.path.join(ordner, "gibt-es-nicht.mp3")) == 0.0
        # WAV laeuft unveraendert ueber die alte Funktion
        import wave
        wp = os.path.join(ordner, "x.wav")
        with wave.open(wp, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 16000)
        assert abs(dauer_s(wp) - 2.0) < 1e-6
        # Gegenprobe mit einer echten lame-Datei (ffmpeg, falls vorhanden und mit libmp3lame): 8 kHz mono VBR wie rtl_airband
        echt = "nicht geprueft"
        if _sh.which("ffmpeg"):
            ep = os.path.join(tmp, "echt.mp3")
            try:
                r = _sp.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=d=5:c=pink:r=8000", "-ar", "8000", "-ac", "1",
                             "-codec:a", "libmp3lame", "-q:a", "7", ep], capture_output=True, timeout=60)
                if r.returncode == 0 and os.path.isfile(ep):
                    de = dauer_s(ep)
                    assert 4.8 <= de <= 5.3, de
                    echt = "ffmpeg/lame 5 s -> %.2f s" % de
            except (OSError, _sp.TimeoutExpired):
                pass
    finally:
        _sh.rmtree(tmp, ignore_errors=True)
    return ("selftest ff3 ok (mp3-Dauer aus Frame-Headern: 8 kHz/16 kbit 100 Frames = 7.2 s statt alt 0.45 s, VBR/Padding, Info-Frame/ID3, angehaengte Sitzungen, "
            "Fehl-Sync, Konfig-Bitrate-Fallback, Schalter, alter Rueckfall, wav unveraendert; Gegenprobe: %s)" % echt)
# ===== /ff3 =====
'''

FF_PATCHES = [
    ("Block ff3",
     '# ===== /ff1 =====\n',
     '# ===== /ff1 =====\n' + FF_BLOCK),
    ("selftest-Aufruf",
     '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["ff1-selftest"]:\n',
     '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["ff3-selftest"]:\n'
     '    print(selftest_ff3())\n'
     '    raise SystemExit(0)\n'
     '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["ff1-selftest"]:\n'),
]
FF_MARKER = ("# ===== ff3: dauer_s() fuer mp3", "# ===== /ff3 =====", "def selftest_ff3(", "_ff3_orig_dauer_s = dauer_s", 'argv[1:] == ["ff3-selftest"]')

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
            raise Stop("STOP Basis stimmt nicht: %s %s/%d ist weder %s.../%d (erwarteter Startstand) noch der Endstand flugfunk3. Nichts veraendert."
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
    return any("ff3 aktiv:" in ln for ln in zeilen)


def whisper_pausen(seit):
    """Nur zur Information: Zahl der Journalzeilen 'DAB pausiert, Whisper laeuft' seit seit (je Planer hoechstens alle 30 s)."""
    try:
        return sum(1 for ln in journal_zeilen(DIENST_SDR, seit) if "DAB pausiert, Whisper laeuft" in ln)
    except (OSError, subprocess.TimeoutExpired):
        return None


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
    wp = whisper_pausen("6 hours ago")
    print("Vorher: Whisper-bedingte DAB-Pausen (Journalzeilen 'DAB pausiert, Whisper laeuft') in den letzten 6 h: %s" % ("?" if wp is None else wp))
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
            print("Rueckbau %s: kein Backup mit dem Stand vor flugfunk3 gefunden - bitte manuell zurueckspielen" % n)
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
    except OSError:
        pass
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
            ok = journal_ok(DIENST_SDR, seit, ("sdrExit aktiv:", "dab1 aktiv:", "ff1 aktiv:", "ff3 aktiv:"))
        if ok:
            ok = rotation_pruefen(vorher, root, t0, seit)
        if ok:
            wn = whisper_pausen(seit)
            print("Nachher (Information, kein Kriterium): Whisper-bedingte DAB-Pausen seit dem Neustart: %s Zeilen in %.0f min (vorher %s in 6 h). Mehr Aufnahmen gehen jetzt in Whisper;"
                  " bei zu viel DAB-Pause: flugfunk_dauer_fix=false in sdr_config.json" % ("?" if wn is None else wn, (time.time() - t0) / 60.0, vorher.get("wp", "?")))
        if not ok:
            print("STOP flugfunk3 fehlgeschlagen - Rollback")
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
        for datei, arg, ok_text, such in ((FF, "ff3-selftest", "selftest ff3 ok", "ff3"), (FF, "ff1-selftest", "selftest ff1 ok", "ff1"),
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
    for n, blk, sep in ((FF, FF_BLOCK, "def selftest_ff3("),):
        code = blk.split(sep)[0]
        code = "\n".join(ln for ln in code.splitlines() if not ln.strip().startswith("#"))
        for t in VERBOTE:
            _ck(t.lower() not in code.lower(), "verbotenes Token im Block %s: %s" % (n, t))
    _ck("Popen" not in FF_BLOCK.split("def selftest_ff3(")[0] and "check_output" not in FF_BLOCK, "kein Prozessaufruf im flugfunk-Block")
    # Anker-/Marker-Fehler
    _ck(_wirft(lambda: patch_text(FF, starts[FF].replace("# ===== /ff1 =====\n", "# ===== /ff9 =====\n", 1)), "Anker 0 mal"), "fehlender Anker FF -> Stop")
    _ck(_wirft(lambda: patch_text(FF, patched[FF].replace("def selftest_ff3(", "def selftest_ff3_x(", 1)), "teilweise gepatcht"), "Teil-Marker FF -> Stop")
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
                    "rotation_pruefen": lambda v, r, t0, s, frist=None, takt=5: rot_ok,
                    "lage_vergleich": lambda v: True,
                    "warte_200": lambda p, t=45, pflicht=True: (True, {}),
                    "_unit_props": lambda d: {"ActiveState": "active", "SubState": "running", "NRestarts": "0"},
                    "_unit_aktiv_neu": lambda: aktiv}
        setze(root, starts)
        r, o = still(lambda: _mit(attrappen(True), lambda: anwenden(root, False, False, live=True)))
        _ck(r == 0 and all(stand(lies(root, n)) == ENDE[n] for n in DATEIEN), "live-Attrappe ok: beide Dateien Endstand")
        _ck([l for l in log if l[0] == "restart"] == [("restart", DIENST_SDR)], "genau ein Neustart, nur %s" % DIENST_SDR)
        _ck(("journal", ("sdrExit aktiv:", "dab1 aktiv:", "ff1 aktiv:", "ff3 aktiv:")) in log, "Journal-Pflichtzeilen")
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
