#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""diag-traeger123.py - Diagnose des Dauertraegers bei 123,075 MHz (lesend).

Frage: Stoert der Traeger den 123,080-MHz-Empfang (ATIS), und liefert er decodierbare Information?

Teil A (ohne Pause, nur lesen): Aufnahmen, Status und Journal der letzten 24 h je Kanal
        (Anzahl, Dauer, Groesse, Anteil 123,080, Stille-/Traeger-Anteil per RMS/Flachheit).
Teil B (kurze Pause ueber flugfunk_pause.json): IQ ca. 20 s um 123,075 MHz (rtl_sdr),
        dann sofort wiederherstellen; Analyse danach (Frequenz, Drift, Bandbreite,
        CW/AM/FM, Modulationsgrad, Audiospektrum, Periodizitaet, Harmonische bekannter Takte).

Uebergabe wie apply-ffenster-test: <basis>/flugfunk_pause.json {bis,von,id}, nur der
Flugfunk-Stick, Prozessfilter auf <basis>/flugfunk.conf (Pids sortiert). Pause hoechstens 60 s.
Kein Kill fremder Prozesse, kein usb-reset, Airspy/USV/Hub unberuehrt. Ohne ff5-Haken: nur Teil A.

Keine Konfig-/Dashboard-Aenderung, keine Dienst-Neustarts. Temp nur unter /tmp, am Ende geloescht.
Keine Sprachinhalte ausgeben (TTDSG), nur technische Merkmale. Keine Seriennummern in der Ausgabe.

Aufrufe: --selftest | --dry-run | (Messung)   Optionen: --basis DIR --iq-s N
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave

KENNUNG = "diag-traeger123"
HASH_SDR = ("2b97fd65fe74af866c1843275c954114d0ad96183eb4cf6a5e4768a04a80377b", 856187)
HASH_FF = ("4e0200d0facbca5d1965bb3490b23f1a93c4c4dbd048fb52ddf842af6d5c20e4", 160279)
HOOK_MARKER = "flugfunk_pause.json"
PAUSE_NAME = "flugfunk_pause.json"
ROLLE_NAME = "flugfunk_rolle.json"
STATUS_NAME = "flugfunk_status.json"
AUDIO_ORDNER = "flugfunk-audio"
DB_NAME = "flugfunk.db"
PAUSE_TTL_S = 20.0
PAUSE_BEAT_S = 5.0
PAUSE_DECKEL_S = 60.0
WARTE_FREI_S = 15.0
WIEDER_S = 30.0
FENSTER_S = 24 * 3600
KANAL_NOT = 121500000
KANAL_ATIS = 123080000
TRAEGER_HZ = 123075000
SPUR_A = 120000000
SPUR_B = 125000000
IQ_S = 20
IQ_RATE = 250000
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
TESTHOOK = None

SCRUB = set()
KINDER = []
STATE = {"pause": None, "tmp": None, "abbruch": False}
NP = None


def _numpy():
    global NP
    if NP is False:
        return None
    if NP is not None:
        return NP
    try:
        import numpy as np
        NP = np
        return np
    except ImportError:
        NP = False
        return None


# ---------------------------------------------------------------- Ausgabe
def scrub(text):
    s = str(text)
    for k in SCRUB:
        if k:
            s = s.replace(k, "***")
    return s


def p(text=""):
    try:
        print(scrub(text), flush=True)
    except Exception:
        pass


def mhz(hz, n=3):
    return ("%.*f" % (n, float(hz) / 1e6)).replace(".", ",")


def zahl(x, n=1):
    if x is None:
        return "-"
    return ("%.*f" % (n, x)).replace(".", ",")


def sha_gr(pfad):
    try:
        with open(pfad, "rb") as fh:
            roh = fh.read()
        return hashlib.sha256(roh).hexdigest(), len(roh), roh
    except OSError:
        return None, 0, b""


def basis_finden(arg=None):
    kandidaten = []
    if arg:
        kandidaten.append(arg)
    if os.environ.get("PREPPER_BASE"):
        kandidaten.append(os.environ["PREPPER_BASE"])
    try:
        kandidaten.append(os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        pass
    kandidaten += ["/home/fmg/prepper-dashboard", os.getcwd()]
    for k in kandidaten:
        try:
            if k and os.path.isfile(os.path.join(k, "flugfunk.py")) and os.path.isfile(os.path.join(k, "prepper_sdr.py")):
                return os.path.abspath(k)
        except Exception:
            continue
    return None


def guard(basis, ohne_hash=False):
    zeilen = []
    ok = True
    h_sdr, n_sdr, _r = sha_gr(os.path.join(basis, "prepper_sdr.py"))
    h_ff, n_ff, roh_ff = sha_gr(os.path.join(basis, "flugfunk.py"))
    text_ff = roh_ff.decode("utf-8", "replace")
    hook = HOOK_MARKER in text_ff
    if ohne_hash:
        zeilen.append("Hash-Guard: im Selbsttest uebersprungen")
        return True, zeilen, hook, text_ff
    if (h_sdr, n_sdr) == HASH_SDR:
        zeilen.append("Hash-Guard prepper_sdr.py: ok (%s.../%d)" % (h_sdr[:8], n_sdr))
    else:
        ok = False
        zeilen.append("Hash-Guard prepper_sdr.py: ABWEICHUNG (%s/%d, erwartet %s.../%d)" % (
            str(h_sdr)[:8], n_sdr, HASH_SDR[0][:8], HASH_SDR[1]))
    if (h_ff, n_ff) == HASH_FF:
        zeilen.append("Hash-Guard flugfunk.py: ok, Stand mit Pausen-Haken (%s.../%d)" % (h_ff[:8], n_ff))
    else:
        ok = False
        zeilen.append("Hash-Guard flugfunk.py: ABWEICHUNG (%s/%d, erwartet %s.../%d)" % (
            str(h_ff)[:8], n_ff, HASH_FF[0][:8], HASH_FF[1]))
    if not hook:
        zeilen.append("Hinweis: Pausen-Haken (flugfunk_pause.json) im Flugfunk nicht gefunden - Teil B entfaellt")
    return ok, zeilen, hook, text_ff


def json_lesen(pfad):
    try:
        with open(pfad, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def atomar_schreiben(pfad, doc):
    tmp = pfad + ".tmp-" + KENNUNG
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, pfad)


def produktiv_parameter(text_ff):
    par = {"gain": 40, "serial": None}
    try:
        m = re.search(r"^GAIN = (\d+)", text_ff, re.M)
        if m:
            par["gain"] = int(m.group(1))
        m = re.search(r'^SERIAL = "(\d{8})"', text_ff, re.M)
        if m:
            par["serial"] = m.group(1)
    except Exception:
        pass
    return par


def stick_laut_rolle(basis, par):
    rolle = json_lesen(os.path.join(basis, ROLLE_NAME)) or {}
    serial = rolle.get("serial") if re.fullmatch(r"\d{8}", str(rolle.get("serial") or "")) else par.get("serial")
    gain = rolle.get("gain") if isinstance(rolle.get("gain"), (int, float)) and 0 <= rolle.get("gain") <= 50 else par.get("gain", 40)
    return serial, int(gain), rolle


def stick_im_sysfs(serial, wurzel="/sys/bus/usb/devices"):
    try:
        for name in os.listdir(wurzel):
            try:
                with open(os.path.join(wurzel, name, "serial"), encoding="utf-8", errors="replace") as fh:
                    if fh.read().strip() == serial:
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def werkzeug_finden(name, basis, extra=None):
    if extra:
        k = os.path.join(extra, name)
        if os.path.isfile(k) and os.access(k, os.X_OK):
            return k
    fest = {"rtl_airband": "/usr/local/bin/rtl_airband", "rtl_sdr": "/usr/local/bin/rtl_sdr"}.get(name)
    if fest and os.path.isfile(fest) and os.access(fest, os.X_OK):
        return fest
    g = shutil.which(name)
    if g:
        return g
    k = os.path.join(basis, "bin", name)
    if os.path.isfile(k) and os.access(k, os.X_OK):
        return k
    return None


def _conf_pfad(teile, roh):
    try:
        s = roh.decode("utf-8", "surrogateescape") if isinstance(roh, (bytes, bytearray)) else str(roh)
        if not s or s.startswith("-"):
            return None
        return os.path.normpath(os.path.abspath(s))
    except Exception:
        return None


def _airband_conf(teile, conf):
    try:
        if not any(b"rtl_airband" in (t or b"") for t in teile):
            return False
        kandidaten = []
        for i, t in enumerate(teile):
            if t in (b"-c", b"--config") and i + 1 < len(teile):
                kandidaten.append(teile[i + 1])
            elif t and (t.endswith(b"flugfunk.conf") or t == b"flugfunk.conf"):
                kandidaten.append(t)
        if not kandidaten:
            return False
        if not conf:
            return True
        ziel = os.path.normpath(os.path.abspath(conf))
        if os.path.isdir(ziel):
            ziel = os.path.join(ziel, "flugfunk.conf")
        for k in kandidaten:
            p = _conf_pfad(teile, k)
            if p and p == ziel:
                return True
        return False
    except Exception:
        return False


def flugfunk_prozesse(proc="/proc", conf=None):
    """Pids von rtl_airband mit der Flugfunk-Konfig, aufsteigend sortiert. Nur lesen."""
    out = []
    try:
        for name in os.listdir(proc):
            if not name.isdigit():
                continue
            try:
                with open(os.path.join(proc, name, "cmdline"), "rb") as fh:
                    teile = fh.read().split(b"\0")
            except OSError:
                continue
            if _airband_conf(teile, conf):
                out.append(int(name))
    except OSError:
        pass
    return sorted(out)


class Pause(object):
    def __init__(self, basis, deckel_s, ttl=PAUSE_TTL_S, beat=PAUSE_BEAT_S):
        self.pfad = os.path.join(basis, PAUSE_NAME)
        self.id = uuid.uuid4().hex[:12]
        self.t0 = time.time()
        self.deckel = float(deckel_s)
        self.ttl = float(ttl)
        self.beat = float(beat)
        self.lock = threading.Lock()
        self.aktiv = False
        self.ende = threading.Event()
        self.thread = None

    def _schreiben(self):
        bis = min(time.time() + self.ttl, self.t0 + self.deckel)
        if bis <= time.time():
            return
        atomar_schreiben(self.pfad, {"bis": bis, "von": KENNUNG, "id": self.id})

    def fremd_aktiv(self):
        d = json_lesen(self.pfad)
        try:
            return bool(d and float(d.get("bis") or 0) > time.time() and d.get("id") != self.id)
        except (TypeError, ValueError):
            return False

    def start(self):
        with self.lock:
            self._schreiben()
            self.aktiv = True
        self.thread = threading.Thread(target=self._lauf, daemon=True)
        self.thread.start()

    def _lauf(self):
        while not self.ende.wait(self.beat):
            try:
                with self.lock:
                    if not self.aktiv:
                        return
                    if time.time() - self.t0 >= self.deckel:
                        continue
                    self._schreiben()
            except Exception:
                pass

    def stop(self):
        self.ende.set()
        with self.lock:
            self.aktiv = False
            try:
                d = json_lesen(self.pfad)
                if d is None or d.get("id") == self.id:
                    os.unlink(self.pfad)
            except FileNotFoundError:
                pass
            except Exception:
                pass
        try:
            wurzel = os.path.dirname(self.pfad)
            for n in os.listdir(wurzel):
                if n.startswith(PAUSE_NAME + ".tmp-" + KENNUNG):
                    os.unlink(os.path.join(wurzel, n))
        except Exception:
            pass


def kind_start(argv, stderr_pfad):
    fh = open(stderr_pfad, "wb")
    nice = shutil.which("nice")
    if nice:
        argv = [nice, "-n", "5"] + list(argv)
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=fh, start_new_session=True)
    finally:
        fh.close()
    KINDER.append(proc)
    return proc


def kind_ende(proc, warte=5.0):
    try:
        if proc.poll() is not None:
            return
        pg = None
        try:
            pg = os.getpgid(proc.pid)
        except OSError:
            pg = None
        eigen = pg is None or pg <= 1 or pg in (os.getpgrp(), os.getpid())
        if eigen:
            proc.terminate()
        else:
            os.killpg(pg, signal.SIGTERM)
        try:
            proc.wait(timeout=warte)
        except subprocess.TimeoutExpired:
            if eigen:
                proc.kill()
            else:
                os.killpg(pg, signal.SIGKILL)
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
    except Exception:
        pass


def kinder_beenden():
    for proc in list(KINDER):
        kind_ende(proc)
    del KINDER[:]


def stderr_ende(pfad, n=2):
    try:
        with open(pfad, "rb") as fh:
            zeilen = [z.strip() for z in fh.read().decode("utf-8", "replace").splitlines() if z.strip()]
        return " | ".join(zeilen[-n:])[:200]
    except OSError:
        return ""




# ---------------------------------------------------------------- Audio / Teil A
def datei_epoch(pfad, name=None, jetzt=None):
    """Aufnahmezeit aus Dateiname oder mtime."""
    name = os.path.basename(pfad) if name is None else name
    try:
        m = re.match(r"^(\d{9,11})-\d+", name)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    try:
        m = re.search(r"(20\d{6})[_-](\d{2,6})", name)
        if m:
            s = m.group(1) + m.group(2).ljust(6, "0")[:6]
            import datetime
            from zoneinfo import ZoneInfo
            dt = datetime.datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo("Europe/Berlin"))
            return int(dt.timestamp())
    except Exception:
        pass
    try:
        return int(os.path.getmtime(pfad))
    except OSError:
        return int(jetzt or time.time())


def mp3_dauer_s(roh):
    """Dauer aus MPEG-Frame-Headern (ohne neue Pakete). None wenn keine Frames."""
    try:
        if not roh or len(roh) < 8:
            return None
        i = 0
        if roh[:3] == b"ID3" and len(roh) >= 10:
            i = 10 + (roh[6] << 21 | roh[7] << 14 | roh[8] << 7 | roh[9])
        # MPEG-2.5 / 2 / 1, Layer III typische Tabellen
        br_tab = {
            0: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),   # 2.5 / 2 L3
            1: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0),
            3: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0),
        }
        sr_tab = {0: (11025, 12000, 8000), 1: (22050, 24000, 16000), 3: (44100, 48000, 32000)}
        smp = {0: 576, 1: 576, 3: 1152}  # Layer III
        dauer = 0.0
        n = 0
        while i + 4 <= len(roh):
            if roh[i] != 0xFF or (roh[i + 1] & 0xE0) != 0xE0:
                i += 1
                continue
            ver = (roh[i + 1] >> 3) & 3
            layer = (roh[i + 1] >> 1) & 3
            if ver == 1 or layer != 1:  # nur Layer III, ver 0/1/3
                i += 1
                continue
            bri = (roh[i + 2] >> 4) & 15
            sri = (roh[i + 2] >> 2) & 3
            pad = (roh[i + 2] >> 1) & 1
            if sri == 3 or bri == 0 or bri == 15:
                i += 1
                continue
            sr = sr_tab[ver][sri]
            br = br_tab[3 if ver == 3 else 0][bri] * 1000
            if ver == 3:
                laenge = (144 * br) // sr + pad
            else:
                laenge = (72 * br) // sr + pad
            if laenge < 4 or i + laenge > len(roh) + 64:
                i += 1
                continue
            dauer += smp[ver] / float(sr)
            n += 1
            i += laenge
            if n > 200000:
                break
        return dauer if n >= 2 else None
    except Exception:
        return None


def dauer_s(pfad):
    try:
        if not os.path.isfile(pfad):
            return 0.0
        with open(pfad, "rb") as fh:
            kopf = fh.read(12)
            if kopf.startswith(b"RIFF"):
                fh.seek(0)
                try:
                    with wave.open(fh, "rb") as w:
                        rate = w.getframerate()
                        return (w.getnframes() / float(rate)) if rate else 0.0
                except (wave.Error, EOFError):
                    return 0.0
            rest = kopf + fh.read(2 * 1024 * 1024)  # max 2 MB fuer Frame-Scan, sonst Groesse
            if len(rest) < os.path.getsize(pfad) and os.path.getsize(pfad) <= 4 * 1024 * 1024:
                fh.seek(0)
                rest = fh.read()
        d = mp3_dauer_s(rest)
        if d is not None:
            # bei nur angelesenem Anfang: hochrechnen
            try:
                gs = os.path.getsize(pfad)
                if gs > len(rest) and len(rest) > 1000:
                    d = d * (gs / float(len(rest)))
            except OSError:
                pass
            return d
        return os.path.getsize(pfad) / 2000.0  # 16 kbit/s typisch rtl_airband
    except Exception:
        try:
            return os.path.getsize(pfad) / 2000.0
        except OSError:
            return 0.0


def pcm_aus_datei(pfad, max_s=30):
    """-> (rate, list/array float -1..1) oder (None, None). Keine Sprachausgabe, nur Pegel."""
    try:
        with open(pfad, "rb") as fh:
            kopf = fh.read(12)
        if kopf.startswith(b"RIFF"):
            with wave.open(pfad, "rb") as w:
                rate = w.getframerate() or 8000
                nch = w.getnchannels() or 1
                sw = w.getsampwidth()
                n = w.getnframes()
                nehmen = min(n, int(rate * max_s))
                w.setpos(0)
                roh = w.readframes(nehmen)
            if sw == 2:
                nfr = len(roh) // (2 * nch)
                fmt = "<" + "h" * (nfr * nch)
                vals = struct.unpack(fmt, roh[:nfr * nch * 2])
                if nch == 1:
                    return rate, [v / 32768.0 for v in vals]
                return rate, [vals[i] / 32768.0 for i in range(0, len(vals), nch)]
            return None, None
        # MP3: ffmpeg/mpg123 falls vorhanden, sonst nicht
        ff = shutil.which("ffmpeg") or shutil.which("avconv")
        if not ff:
            return None, None
        tmp = tempfile.NamedTemporaryFile(prefix="diag123-pcm-", suffix=".wav", dir="/tmp", delete=False)
        tmp.close()
        try:
            r = subprocess.run(
                [ff, "-loglevel", "error", "-t", str(int(max_s)), "-i", pfad, "-ac", "1", "-ar", "8000", "-f", "wav", "-y", tmp.name],
                capture_output=True, timeout=20)
            if r.returncode != 0 or not os.path.isfile(tmp.name) or os.path.getsize(tmp.name) < 44:
                return None, None
            return pcm_aus_datei(tmp.name, max_s=max_s)
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
    except Exception:
        return None, None


def _rms(xs):
    if not xs:
        return 0.0
    return math.sqrt(sum(x * x for x in xs) / float(len(xs)))


def _flachheit(xs, rate):
    """Spektrale Flachheit 0..1 (1 = rauschartig, 0 = tonal)."""
    if not xs or len(xs) < 64:
        return None
    n = 1
    while n < min(len(xs), 2048):
        n *= 2
    n = min(n, len(xs))
    win = xs[:n]
    mag = _rfft_mag(win)
    ps = [max(1e-20, m * m) for m in mag[1:len(mag) // 2]]
    if not ps:
        return None
    logm = sum(math.log(v) for v in ps) / len(ps)
    mean = sum(ps) / len(ps)
    return math.exp(logm) / mean if mean > 0 else None


def audio_klasse(pfad, max_s=20):
    """-> dict rms, flach, cv (Pegel-Schwankung), klasse: stille|traeger|tonal|moduliert|unbekannt."""
    out = {"rms": None, "flach": None, "cv": None, "klasse": "unbekannt"}
    try:
        rate, xs = pcm_aus_datei(pfad, max_s=max_s)
        if not xs:
            return out
        rms = _rms(xs)
        out["rms"] = rms
        # Pegel in Bloecken von 50 ms
        bs = max(1, int((rate or 8000) * 0.05))
        bloecke = [_rms(xs[i:i + bs]) for i in range(0, len(xs) - bs + 1, bs)]
        if bloecke:
            m = sum(bloecke) / len(bloecke)
            var = sum((b - m) ** 2 for b in bloecke) / len(bloecke)
            out["cv"] = (math.sqrt(var) / m) if m > 1e-8 else 0.0
        out["flach"] = _flachheit(xs, rate or 8000)
        if rms < 0.015:
            out["klasse"] = "stille"
        elif out["cv"] is not None and out["cv"] < 0.18 and rms >= 0.015:
            if out["flach"] is not None and out["flach"] < 0.25:
                out["klasse"] = "tonal"
            else:
                out["klasse"] = "traeger"
        elif out["cv"] is not None and out["cv"] >= 0.18:
            out["klasse"] = "moduliert"
        else:
            out["klasse"] = "unbekannt"
    except Exception:
        pass
    return out


def kanal_aus_pfad(pfad, basis):
    try:
        teile = os.path.normpath(pfad).split(os.sep)
        for t in teile:
            if re.fullmatch(r"1[12]\d{7}", t):
                return int(t)
        name = os.path.basename(pfad)
        m = re.match(r"^\d{9,11}-(\d{8,12})", name)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return None


def dateien_24h(basis, jetzt, fenster=FENSTER_S):
    """Aufnahmen unter flugfunk-audio und queue mit Zeit in (jetzt-fenster, jetzt]."""
    root = os.path.join(basis, AUDIO_ORDNER)
    out = []
    if not os.path.isdir(root):
        return out
    try:
        for dirpath, _dirnames, namen in os.walk(root):
            for name in namen:
                if name.startswith("live") or name.startswith("."):
                    continue
                pfad = os.path.join(dirpath, name)
                try:
                    if not os.path.isfile(pfad):
                        continue
                    gr = os.path.getsize(pfad)
                    t = datei_epoch(pfad, name, jetzt)
                except OSError:
                    continue
                if jetzt - fenster <= t <= jetzt + 60:
                    hz = kanal_aus_pfad(pfad, basis)
                    out.append({"pfad": pfad, "name": name, "t": t, "gr": gr, "hz": hz})
    except OSError:
        pass
    return out


def db_sprueche(basis, jetzt, fenster=FENSTER_S):
    """Zaehlt spruch-Zeilen der letzten 24 h, ohne Text auszugeben. -> {hz: {n, leer, mit_inhalt}}"""
    pfad = os.path.join(basis, DB_NAME)
    out = {}
    if not os.path.isfile(pfad):
        return out
    con = None
    try:
        try:
            con = sqlite3.connect("file:%s?mode=ro" % pfad, uri=True, timeout=5)
        except sqlite3.Error:
            con = sqlite3.connect(pfad, timeout=5)
        rows = con.execute(
            "SELECT freq_hz, text FROM spruch WHERE t >= ? AND t <= ?",
            (int(jetzt - fenster), int(jetzt + 60)),
        ).fetchall()
        for hz, text in rows:
            try:
                k = int(hz or 0)
            except (TypeError, ValueError):
                k = 0
            box = out.setdefault(k, {"n": 0, "leer": 0, "mit": 0})
            box["n"] += 1
            s = (text or "").strip()
            if len(s) < 4:
                box["leer"] += 1
            else:
                box["mit"] += 1
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return out


def journal_lesen(seit, fake=None, timeout=30):
    if fake is not None:
        return list(fake)
    try:
        r = subprocess.run(
            ["journalctl", "-u", "prepper-sdr", "--since", seit, "-o", "cat", "-n", "40000"],
            capture_output=True, text=True, timeout=timeout,
        )
        return (r.stdout or "").splitlines()
    except Exception:
        return None


def journal_auswerten(zeilen):
    """Zaehlt halten/reset/drossel, ohne Seriennummern oder Sprache."""
    out = {"n": 0, "halten": 0, "halten_atis": 0, "halten_not": 0, "obergrenze": 0, "reset": 0, "drossel": 0, "pause_an": 0}
    if not zeilen:
        return out
    out["n"] = len(zeilen)
    for ln in zeilen:
        try:
            s = ln
            if "flugfunk: halten:" in s or "halten:" in s and "flugfunk:" in s:
                out["halten"] += 1
                if "123,080" in s or "123.080" in s:
                    out["halten_atis"] += 1
                if "121,500" in s or "121.500" in s:
                    out["halten_not"] += 1
                if "Obergrenze" in s:
                    out["obergrenze"] += 1
            if "flugfunk: reset:" in s:
                out["reset"] += 1
            if "flugfunk: drossel:" in s:
                out["drossel"] += 1
            if "flugfunk: pause: an" in s:
                out["pause_an"] += 1
        except Exception:
            continue
    return out


def teil_a(basis, jetzt, journal_fake=None, max_analyse=80):
    """Lesende 24h-Auswertung. -> dict."""
    res = {"status": None, "kanaele": {}, "db": {}, "journal": None, "journal_ok": True, "n_dateien": 0, "hinweis": []}
    try:
        res["status"] = json_lesen(os.path.join(basis, STATUS_NAME))
    except Exception:
        res["status"] = None
    dateien = dateien_24h(basis, jetzt)
    res["n_dateien"] = len(dateien)
    # Analyse: alle 123,08 und 121,5, vom Rest eine Stichprobe
    prio, rest = [], []
    for d in dateien:
        (prio if d.get("hz") in (KANAL_ATIS, KANAL_NOT, TRAEGER_HZ) else rest).append(d)
    rest.sort(key=lambda x: -x["t"])
    examine = prio + rest[: max(0, max_analyse - len(prio))]
    klassen = {}
    for d in examine:
        try:
            kl = audio_klasse(d["pfad"])
            d["klasse"] = kl.get("klasse")
            d["rms"] = kl.get("rms")
            klassen[d["pfad"]] = kl
        except Exception:
            d["klasse"] = "unbekannt"
    by = {}
    for d in dateien:
        hz = d.get("hz") or 0
        box = by.setdefault(hz, {"n": 0, "dauer": 0.0, "gr": 0, "stille": 0, "traeger": 0, "tonal": 0, "moduliert": 0, "unbekannt": 0})
        box["n"] += 1
        box["gr"] += int(d.get("gr") or 0)
        try:
            box["dauer"] += dauer_s(d["pfad"])
        except Exception:
            pass
        k = d.get("klasse")
        if k in box:
            box[k] += 1
        elif d["pfad"] not in klassen:
            box["unbekannt"] += 1
        else:
            box["unbekannt"] += 1
    res["kanaele"] = by
    try:
        res["db"] = db_sprueche(basis, jetzt)
    except Exception:
        res["db"] = {}
    try:
        import datetime
        from zoneinfo import ZoneInfo
        seit = datetime.datetime.fromtimestamp(jetzt - FENSTER_S, ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        seit = "24 hours ago"
    try:
        zl = journal_lesen(seit, fake=journal_fake)
        if zl is None:
            res["journal_ok"] = False
            res["journal"] = journal_auswerten([])
            res["hinweis"].append("Journal nicht lesbar (journalctl)")
        else:
            res["journal"] = journal_auswerten(zl)
    except Exception as exc:
        res["journal_ok"] = False
        res["journal"] = journal_auswerten([])
        res["hinweis"].append("Journal-Fehler %s" % type(exc).__name__)
    return res




# ---------------------------------------------------------------- FFT / IQ
def _naechste_2er(n):
    k = 1
    while k < n:
        k *= 2
    return k


def _fft_c(xs):
    """Radix-2 FFT, xs Liste komplex. Laenge Potenz von 2."""
    np = _numpy()
    if np is not None:
        a = np.asarray(xs, dtype=np.complex128)
        return [complex(x) for x in np.fft.fft(a)]
    n = len(xs)
    if n <= 1:
        return list(xs)
    if n & (n - 1):
        raise ValueError("fft laenge")
    gerade = _fft_c(xs[0::2])
    ungerade = _fft_c(xs[1::2])
    out = [0j] * n
    for k in range(n // 2):
        w = math.cos(-2 * math.pi * k / n) + 1j * math.sin(-2 * math.pi * k / n)
        t = w * ungerade[k]
        out[k] = gerade[k] + t
        out[k + n // 2] = gerade[k] - t
    return out


def _rfft_mag(xs):
    n = len(xs)
    m = _naechste_2er(n)
    if m > n:
        xs = list(xs) + [0.0] * (m - n)
        n = m
    c = _fft_c([complex(x, 0.0) for x in xs])
    return [abs(v) for v in c]


def _cfft_mag_shift(xs):
    """|FFT| mit DC in der Mitte. xs komplex."""
    n = len(xs)
    m = _naechste_2er(n)
    if m != n:
        xs = list(xs) + [0j] * (m - n)
        n = m
    # Fenster
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1 or 1)) for i in range(n)]
    xs = [xs[i] * win[i] for i in range(n)]
    np = _numpy()
    if np is not None:
        mag = np.abs(np.fft.fftshift(np.fft.fft(np.asarray(xs, dtype=np.complex128))))
        return [float(x) for x in mag]
    c = _fft_c(xs)
    return [abs(c[(i + n // 2) % n]) for i in range(n)]


def iq_laden(pfad, rate=IQ_RATE):
    """rtl_sdr uint8 I/Q -> Liste complex zentriert um 0."""
    with open(pfad, "rb") as fh:
        roh = fh.read()
    n = (len(roh) // 2) * 2
    out = []
    np = _numpy()
    if np is not None:
        a = np.frombuffer(roh[:n], dtype=np.uint8).astype(np.float64)
        a = (a - 127.5) / 127.5
        return a[0::2] + 1j * a[1::2]
    for i in range(0, n, 2):
        out.append(complex((roh[i] - 127.5) / 127.5, (roh[i + 1] - 127.5) / 127.5))
    return out


def iq_schreiben_u8(pfad, iq):
    """Nur Selbsttest: complex -> uint8 I/Q."""
    b = bytearray()
    for z in iq:
        i = int(max(0, min(255, round(z.real * 127.5 + 127.5))))
        q = int(max(0, min(255, round(z.imag * 127.5 + 127.5))))
        b.append(i)
        b.append(q)
    with open(pfad, "wb") as fh:
        fh.write(b)


def _fenster_iq(iq, rate, start_s, dauer_s, nfft):
    a = int(start_s * rate)
    b = min(len(iq), a + int(dauer_s * rate))
    if hasattr(iq, "tolist") and not isinstance(iq, list):
        stueck = [complex(x) for x in iq[a:b][:nfft]]
    else:
        stueck = list(iq[a:b][:nfft])
    if len(stueck) < nfft:
        stueck += [0j] * (nfft - len(stueck))
    return stueck[:nfft]


def peak_interp(mag, i, df):
    """Parabolische Interpolation um Bin i. -> Frequenzversatz relativ zur Mitte, Amplitude."""
    n = len(mag)
    mid = n // 2
    if i <= 0 or i >= n - 1:
        return (i - mid) * df, mag[i]
    a, b, c = mag[i - 1], mag[i], mag[i + 1]
    den = (a - 2 * b + c)
    if abs(den) < 1e-15:
        d = 0.0
    else:
        d = 0.5 * (a - c) / den
    return (i - mid + d) * df, b


def iq_analysieren(iq, rate, center_hz, nfft=8192):
    """Technische Merkmale des Traegers. Keine Sprache."""
    res = {
        "ok": False, "f": None, "versatz": None, "drift_hz": None, "bw_hz": None,
        "art": "unbekannt", "mod_grad": None, "ton_hz": [], "periode_s": None,
        "bursts": False, "baud": None, "amp_cv": None, "hinweis": [],
    }
    try:
        n = len(iq)
        if n < nfft:
            res["hinweis"].append("IQ zu kurz (%d Samples)" % n)
            return res
        df = rate / float(nfft)
        # gemitteltes Spektrum
        hop = nfft // 2
        acc = [0.0] * nfft
        nwin = 0
        i = 0
        while i + nfft <= n:
            st = iq[i:i + nfft]
            if hasattr(st, "tolist") and not isinstance(st, list):
                st = [complex(x) for x in st]
            else:
                st = list(st)
            mag = _cfft_mag_shift(st)
            for k, v in enumerate(mag):
                acc[k] += v
            nwin += 1
            i += hop
            if nwin >= 400:
                break
        if not nwin:
            return res
        acc = [v / nwin for v in acc]
        i0 = max(range(len(acc)), key=lambda k: acc[k])
        versatz, _amp = peak_interp(acc, i0, df)
        res["versatz"] = versatz
        res["f"] = center_hz + versatz
        # 3-dB-Bandbreite
        spitze = acc[i0]
        halb = spitze / math.sqrt(2.0)
        l = i0
        r = i0
        while l > 0 and acc[l] >= halb:
            l -= 1
        while r < len(acc) - 1 and acc[r] >= halb:
            r += 1
        res["bw_hz"] = max(df, (r - l) * df)
        # Drift: Peak je 0,5 s
        schritt = 0.5
        peaks = []
        t = 0.0
        dauer = n / float(rate)
        while t + 0.4 < dauer:
            st = _fenster_iq(iq, rate, t, nfft / rate, nfft)
            mag = _cfft_mag_shift(st)
            j = max(range(len(mag)), key=lambda k: mag[k])
            foff, _ = peak_interp(mag, j, df)
            peaks.append(foff)
            t += schritt
        if len(peaks) >= 2:
            res["drift_hz"] = max(peaks) - min(peaks)
        # Amplitude (Betrag) und Phase
        abs_s = []
        if hasattr(iq, "__getitem__"):
            step = max(1, int(rate / 8000))  # ~8 kHz Hüllkurve
            for k in range(0, n, step):
                try:
                    z = iq[k]
                    abs_s.append(abs(complex(z)))
                except Exception:
                    break
        if abs_s:
            m = sum(abs_s) / len(abs_s)
            var = sum((x - m) ** 2 for x in abs_s) / len(abs_s)
            res["amp_cv"] = (math.sqrt(var) / m) if m > 1e-9 else 0.0
            # Modulationsgrad AM: Perzentile der ungeglaetteten Huelle
            # (starke Glaettung wuerde kHz-Toene wegmitteln).
            xs = sorted(abs_s)
            nn = len(xs)
            p5 = xs[max(0, int(0.05 * nn))]
            p95 = xs[min(nn - 1, int(0.95 * nn))]
            res["mod_grad"] = ((p95 - p5) / (p95 + p5)) if (p95 + p5) > 1e-9 else 0.0
            # Glaettung nur fuer Burst-/Tast-Erkennung (zehn ms, nicht Audio-Toene)
            glatt = []
            w = max(2, int(round((rate / float(step)) * 0.01)))
            for i in range(0, len(abs_s), w):
                st = abs_s[i:i + w]
                glatt.append(sum(st) / len(st))
            # Audiospektrum der Huelle (AC)
            huelle = [x - m for x in abs_s]
            env_rate = rate / float(step)
            n2 = _naechste_2er(min(len(huelle), 8192))
            st = huelle[:n2] + [0.0] * max(0, n2 - len(huelle))
            mag_e = _rfft_mag(st[:n2])
            # Toene 20 Hz .. 4 kHz, ohne DC
            tones = []
            bin_hz = env_rate / float(n2)
            lo = max(1, int(20 / bin_hz))
            hi = min(len(mag_e) // 2, int(4000 / bin_hz))
            umg = sorted(mag_e[lo:hi]) if hi > lo else []
            schw = umg[len(umg) // 2] * 6 if umg else 0
            for i in range(lo + 2, hi - 2):
                if mag_e[i] >= mag_e[i - 1] and mag_e[i] >= mag_e[i + 1] and mag_e[i] > schw:
                    tones.append(i * bin_hz)
            # die 5 staerksten
            tones = sorted(tones, key=lambda f: -mag_e[int(round(f / bin_hz))])[:5]
            res["ton_hz"] = tones
            # Periodizitaet: Autokorrelation der Huelle (0,2 .. 40 s)
            periode = _periode(abs_s, env_rate, 0.2, 40.0)
            res["periode_s"] = periode
            # Bursts: grosse Luecken im Pegel
            if glatt:
                med = sorted(glatt)[len(glatt) // 2]
                schwelle = med * 0.45
                an = [1 if x >= schwelle else 0 for x in glatt]
                wechsel = sum(1 for i in range(1, len(an)) if an[i] != an[i - 1])
                res["bursts"] = wechsel >= 6 and 0.05 < (sum(an) / float(len(an))) < 0.9
                if res["bursts"] and periode and periode > 0:
                    res["baud"] = 1.0 / periode if periode < 0.5 else None
                    # alternativ: mittlere Einschaltdauer
                    if res["baud"] is None and wechsel:
                        res["baud"] = wechsel / (2.0 * (len(glatt) * w / env_rate))
        # Art. Die 3-dB-Breite eines reinen Tones ist durch Hann-Fenster
        # typisch 2 FFT-Bins (bei 250 kHz / 4096 also > 80 Hz) - nicht mit FM verwechseln.
        bw = res["bw_hz"] or 0.0
        cv = res["amp_cv"]
        md = res["mod_grad"]
        schmal = bw < max(250.0, 4.0 * df)
        if (md is None or md < 0.08) and (cv is None or cv < 0.08):
            # numerisches Rauschen der flachen Huellkurve ist keine Modulation
            res["ton_hz"] = []
            res["periode_s"] = None
            res["bursts"] = False
            res["baud"] = None
        if schmal and (cv is None or cv < 0.12) and (md is None or md < 0.15):
            res["art"] = "CW"
        elif (md is not None and md >= 0.15) or (cv is not None and cv >= 0.15):
            res["art"] = "AM"
            if res.get("ton_hz") and min(res["ton_hz"]) >= 200 and not res.get("bursts"):
                if any(300 <= t <= 3400 for t in res["ton_hz"]) or (res["periode_s"] and res["periode_s"] >= 5):
                    res["art"] = "AM (sprach-/schleifenartig)"
            if res.get("bursts"):
                res["art"] = "AM-Bursts/Daten"
        elif (not schmal) and (cv is None or cv < 0.12):
            res["art"] = "FM/FSK (oder breiter Traeger)"
        else:
            res["art"] = "unbekannt"
        res["ok"] = True
    except Exception as exc:
        res["hinweis"].append("%s" % type(exc).__name__)
    return res


def _periode(xs, rate, min_s, max_s):
    if not xs or rate <= 0:
        return None
    n = len(xs)
    lo = max(1, int(min_s * rate))
    hi = min(n // 2, int(max_s * rate))
    if hi <= lo + 2:
        return None
    # grobe Autokorrelation auf dezimierter Reihe
    dec = max(1, (hi - lo) // 4000)
    y = xs[::dec] if dec > 1 else xs
    r = rate / dec
    lo2, hi2 = max(1, int(min_s * r)), min(len(y) // 2, int(max_s * r))
    if hi2 <= lo2 + 2:
        return None
    m = sum(y) / len(y)
    z = [v - m for v in y]
    best, bestv = None, 0.0
    # Energie
    e = sum(v * v for v in z) or 1.0
    for lag in range(lo2, hi2):
        s = 0.0
        k = len(z) - lag
        if k < 16:
            break
        for i in range(k):
            s += z[i] * z[i + lag]
        s /= k
        if s > bestv:
            bestv, best = s, lag
    if best is None or bestv < 0.08 * (e / len(z)):
        return None
    return best / r


# ---------------------------------------------------------------- Harmonische
TAKTE = (
    ("25 MHz Ethernet", 25e6),
    ("24 MHz USB", 24e6),
    ("48 MHz USB", 48e6),
    ("28,8 MHz RTL-Quarz", 28.8e6),
    ("19,2 MHz Pi-Takt", 19.2e6),
    ("12 MHz USB", 12e6),
)


def harmonische(freq, spurs=(SPUR_A, SPUR_B), tol_genau=80.0, tol_nah=3000.0):
    """Prueft, ob freq eine Harmonische oder ein Mischprodukt bekannter Takte ist."""
    treffer = []
    f = float(freq)

    def merke(name, wert, art):
        rest = f - wert
        treffer.append({"name": name, "wert": wert, "rest": rest, "art": art, "abs": abs(rest)})

    for name, t in TAKTE:
        if t <= 0:
            continue
        n = int(round(f / t))
        if 1 <= n <= 40:
            merke("%d·%s" % (n, name), n * t, "harmonische")
    # Mischprodukte zweier Takte, kleine Koeffizienten
    for i, (n1, t1) in enumerate(TAKTE):
        for n2, t2 in TAKTE[i + 1:]:
            for a in range(-8, 9):
                for b in range(-8, 9):
                    if a == 0 and b == 0:
                        continue
                    if abs(a) + abs(b) > 8 or abs(a) > 6 or abs(b) > 6:
                        continue
                    wert = a * t1 + b * t2
                    if wert <= 0:
                        continue
                    if abs(f - wert) <= tol_nah:
                        merke("%d·%s %+d·%s" % (a, n1, b, n2), wert, "mischung")
    # Bezug zu den bekannten Eigenstoerungen 120 / 125 MHz
    for sp, lab in ((spurs[0], "120,000-Spur"), (spurs[1], "125,000-Spur")):
        merke("Abstand zu %s" % lab, sp, "abstand")
        for name, t in TAKTE:
            for k in range(-12, 13):
                if k == 0:
                    continue
                wert = sp + k * t
                if wert > 0 and abs(f - wert) <= tol_nah:
                    merke("%s %+d·%s" % (lab, k, name), wert, "spur+takt")
    # 123,080 (ATIS-Soll)
    merke("ATIS-Soll 123,080", float(KANAL_ATIS), "atis")
    treffer.sort(key=lambda x: (0 if x["art"] in ("harmonische", "mischung", "spur+takt") else 1, x["abs"]))
    genau = [x for x in treffer if x["art"] != "abstand" and x["abs"] <= tol_genau]
    nah = [x for x in treffer if x["art"] != "abstand" and tol_genau < x["abs"] <= tol_nah]
    return genau, nah, treffer




# ---------------------------------------------------------------- Ausgabe und Ablauf
def _kanalname(hz):
    if hz == KANAL_NOT:
        return "121,500 Notfrequenz"
    if hz == KANAL_ATIS:
        return "123,080 ATIS"
    if hz == 0:
        return "unbekannt"
    return mhz(hz) + " MHz"


def berichte_a(res):
    p("Teil A  (letzte 24 h, ohne Pause, nur gelesen):")
    st = res.get("status") or {}
    if st:
        freq = st.get("freq_hz")
        p("  Aktueller Status: laeuft=%s  freq=%s  stelle=%s  fehler=%s" % (
            st.get("laeuft"), mhz(freq) if freq else "-", st.get("stelle") or "-", st.get("fehler") or "-"))
    else:
        p("  Aktueller Status: Datei fehlt oder unlesbar")
    by = res.get("kanaele") or {}
    ges_n = sum(v["n"] for v in by.values()) or 0
    ges_d = sum(v["dauer"] for v in by.values()) or 0.0
    ges_g = sum(v["gr"] for v in by.values()) or 0
    p("  Aufnahmen insgesamt: %d Dateien, %.0f s, %.1f MB" % (ges_n, ges_d, ges_g / 1e6))
    # 123,08 zuerst, dann 121,5, dann Rest nach Anzahl
    reihe = sorted(by.keys(), key=lambda h: (0 if h == KANAL_ATIS else 1 if h == KANAL_NOT else 2, -by[h]["n"]))
    for hz in reihe:
        v = by[hz]
        anteil_n = (100.0 * v["n"] / ges_n) if ges_n else 0.0
        anteil_d = (100.0 * v["dauer"] / ges_d) if ges_d else 0.0
        p("    %-22s  %4d Dateien (%s %%)  %6.0f s (%s %%)  %5.1f MB  Stille %d  Traeger %d  tonal %d  moduliert %d" % (
            _kanalname(hz), v["n"], zahl(anteil_n, 0), v["dauer"], zahl(anteil_d, 0), v["gr"] / 1e6,
            v["stille"], v["traeger"], v["tonal"], v["moduliert"]))
    if KANAL_ATIS in by and ges_n:
        p("  Anteil 123,080 an allen Aufnahmen: %s %% (Anzahl), %s %% (Dauer)" % (
            zahl(100.0 * by[KANAL_ATIS]["n"] / ges_n, 0),
            zahl(100.0 * by[KANAL_ATIS]["dauer"] / ges_d, 0) if ges_d else "0"))
    db = res.get("db") or {}
    if db:
        p("  Transkript-Zaehler (nur Anzahl, kein Text):")
        for hz in sorted(db, key=lambda h: (0 if h == KANAL_ATIS else 1, -db[h]["n"])):
            b = db[hz]
            p("    %-22s  %d Eintraege, %d ohne/knapp Text, %d mit Inhalt" % (_kanalname(hz), b["n"], b["leer"], b["mit"]))
    else:
        p("  Transkript-Zaehler: keine Eintraege oder Datenbank unlesbar")
    j = res.get("journal") or {}
    if not res.get("journal_ok"):
        p("  Journal: nicht lesbar")
    else:
        p("  Journal prepper-sdr: %d Zeilen, halten %d (davon 123,080: %d, 121,500: %d, Obergrenze: %d), reset %d, drossel %d" % (
            j.get("n", 0), j.get("halten", 0), j.get("halten_atis", 0), j.get("halten_not", 0),
            j.get("obergrenze", 0), j.get("reset", 0), j.get("drossel", 0)))
    for h in res.get("hinweis") or []:
        p("  Hinweis: " + h)


def berichte_b(ana, genau, nah):
    p("Teil B  (IQ um %s MHz):" % mhz(TRAEGER_HZ))
    if not ana or not ana.get("ok"):
        p("  IQ-Auswertung nicht moeglich%s" % ((" (%s)" % "; ".join(ana.get("hinweis") or [])) if ana else ""))
        return
    p("  Genaue Frequenz: %s MHz  (Versatz %+.0f Hz zu 123,075, %+.0f Hz zu 123,080)" % (
        mhz(ana["f"], 5), (ana["f"] or 0) - TRAEGER_HZ, (ana["f"] or 0) - KANAL_ATIS))
    p("  Bandbreite (3 dB): %s Hz, Drift ueber die Aufnahme: %s Hz, Art: %s" % (
        zahl(ana.get("bw_hz"), 0), zahl(ana.get("drift_hz"), 0), ana.get("art") or "-"))
    if ana.get("mod_grad") is not None:
        p("  AM-Modulationsgrad: %s, Huellkurven-Schwankung (CV): %s" % (
            zahl(100 * ana["mod_grad"], 0) + " %", zahl(ana.get("amp_cv"), 2)))
    if ana.get("ton_hz"):
        p("  Toene in der Huellkurve: " + ", ".join("%s Hz" % zahl(f, 0) for f in ana["ton_hz"][:5]))
    else:
        p("  Toene in der Huellkurve: keine deutlichen")
    if ana.get("periode_s"):
        p("  Periodizitaet der Huellkurve: %s s" % zahl(ana["periode_s"], 2))
    if ana.get("bursts"):
        p("  Bursts/Tastung: ja%s" % ((" (Schaetzung %.0f Baud)" % ana["baud"]) if ana.get("baud") else ""))
    if genau:
        p("  Harmonische/Mischprodukte (genau, Rest <= 80 Hz):")
        for x in genau[:6]:
            p("    %s  -> %s MHz  (Rest %+d Hz)" % (x["name"], mhz(x["wert"], 5), int(round(x["rest"]))))
    elif nah:
        p("  Keine genaue Uhr-Harmonische. Naechste Mischprodukte (Rest <= 3 kHz):")
        for x in nah[:5]:
            p("    %s  -> %s MHz  (Rest %+d Hz)" % (x["name"], mhz(x["wert"], 5), int(round(x["rest"]))))
    else:
        p("  Keine Harmonische/Mischprodukt der Takte 12/19,2/24/25/28,8/48 MHz innerhalb 3 kHz.")
    p("  120,000- und 125,000-Spurs: Abstand zu 123,075 ist 3,075 bzw. 1,925 MHz (keine direkte Harmonische).")
    for h in ana.get("hinweis") or []:
        p("  Hinweis: " + h)


def diagnose(res_a, ana, genau):
    """Knappe Einschaetzung. Kein Sprachinhalt."""
    p("")
    p("Diagnose:")
    atis_n = (res_a.get("kanaele") or {}).get(KANAL_ATIS) or {}
    j = res_a.get("journal") or {}
    f = (ana or {}).get("f") if ana and ana.get("ok") else None
    art = (ana or {}).get("art") if ana else None
    d_atis = abs(f - KANAL_ATIS) if f else None
    d_mess = abs(f - TRAEGER_HZ) if f else None
    saetze = []
    # Stoerung 123,08
    if atis_n.get("n"):
        dauer = atis_n.get("dauer") or 0
        mod = atis_n.get("moduliert") or 0
        stille = (atis_n.get("stille") or 0) + (atis_n.get("traeger") or 0)
        if j.get("halten_atis", 0) >= 3 or dauer > 600:
            saetze.append("Auf 123,080 war in 24 h viel Aktivitaet (%d Aufnahmen, %.0f s, %d Zeitscheiben-Verlaengerungen) - typisch fuer einen Dauertraeger oder ATIS, wenn die Gruppe an der Reihe ist." % (
                atis_n["n"], dauer, j.get("halten_atis", 0)))
        if stille > mod and stille >= 3:
            saetze.append("Ein Teil der 123,080-Aufnahmen wirkt still oder traegerartig (kein wechselnder Pegel) - das kann ein unmodulierter Traeger im Kanalfilter sein.")
        elif mod >= stille and mod >= 1:
            saetze.append("Die 123,080-Aufnahmen zeigen überwiegend wechselnden Pegel (moduliert), nicht nur einen leeren Traeger.")
    else:
        saetze.append("In 24 h liegen keine oder keine auswertbaren Aufnahmen von 123,080 vor - der Einfluss auf den ATIS-Empfang laesst sich aus den Dateien nicht belegen.")
    # Identitaet
    if f and d_atis is not None and d_atis <= 800:
        saetze.append("Die gemessene Frequenz liegt nur %.0f Hz von 123,080 MHz (ATIS EDDN). Ein RTL-Stick mit einigen 10 ppm oder das 2-kHz-Raster der Voruntersuchung erklaert typischerweise 123,075 statt 123,080." % d_atis)
        lokal = False
        sender = True
    elif genau:
        saetze.append("Die Frequenz passt zu einem bekannten Takt (%s, Rest %.0f Hz) - das spricht fuer eine lokale Eigenstoerung (Stick/USB/Pi), nicht fuer einen Nutzsender." % (
            genau[0]["name"], genau[0]["abs"]))
        lokal, sender = True, False
    elif f and d_mess is not None and d_mess <= 200 and (art or "").startswith("CW"):
        saetze.append("Schmaler, unmodulierter Traeger bei %s MHz, ohne genaue Takt-Harmonische: Herkunft unklar (lokale Stoerung oder unbekannter Traeger)." % mhz(f, 5))
        lokal, sender = None, False
    else:
        saetze.append("Frequenz und Modulation passen nicht eindeutig zu einer Takt-Harmonischen; ein externer Traeger ist moeglich.")
        lokal, sender = None, None
    # Decodierbar
    if art and "sprach" in art:
        saetze.append("Technisch: AM mit sprach-/schleifenartiger Huellkurve. Inhalt wird hier nicht transkribiert (TTDSG). Das passt zu einer ATIS-Schleife, nicht zu einem Datenburst.")
        dec = "technisch typisch fuer ATIS/AM-Sprache (Inhalt nicht ausgegeben)"
    elif art == "AM-Bursts/Daten":
        saetze.append("Technisch: getastete AM-Bursts, moeglicherweise Daten. Keine Dekodierung eines Inhalts in diesem Lauf.")
        dec = "Bursts/Daten denkbar, hier nicht dekodiert"
    elif art == "AM" and (ana or {}).get("ton_hz"):
        saetze.append("Technisch: AM mit Toenen in der Huellkurve (%s). Kein Hinweis auf eine Daten-Baudrate mit klarem Raster." % (
            ", ".join("%s Hz" % zahl(t, 0) for t in (ana.get("ton_hz") or [])[:3])))
        dec = "AM-Toene messbar, kein klarer Datenkanal nachgewiesen"
    elif art == "CW":
        saetze.append("Technisch: unmodulierter oder kaum modulierter Traeger - keine nutzbare Information zum Dekodieren.")
        dec = "nein (unmodulierter Traeger)"
    else:
        saetze.append("Technisch: %s. Eine Nutzinformation zum Dekodieren ist nicht nachgewiesen." % (art or "unbekannt"))
        dec = "nein / nicht nachgewiesen"
    # Empfehlung
    if f and d_atis is not None and d_atis <= 800 and (art and ("sprach" in art or art == "AM")):
        emp = "Der Traeger ist sehr wahrscheinlich der ATIS-Sender auf 123,080, nicht eine zusaetzliche Stoerung. Im geplanten gemeinsamen Fenster mit 121,500 gehoert er auf diesen Kanal. Keine Massnahme gegen eine 'Stoerquelle' noetig; PPM-Kalibrierung kann die Anzeige von 123,075 auf 123,080 ruecken."
    elif lokal:
        emp = "Eher lokale Eigenstoerung. Im gemeinsamen Fenster die Mittenfrequenz so legen, dass dieser Traeger nicht auf 121,500 fällt; 123,080 bleibt empfindlich, wenn der Traeger im Kanalfilter liegt."
    else:
        emp = "Weiter beobachten. Wenn 123,080 durch einen Dauer-Squelch zu vielen leeren Aufnahmen fuehrt, kann die Zeiten-Obergrenze (ff1) das bereits begrenzen. Keine Konfigaenderung durch dieses Skript."
    for s in saetze:
        p("  " + s)
    p("  Herkunft: %s. Decodierbar: %s." % (
        "lokale Stoerquelle wahrscheinlich" if lokal else ("externer Sender wahrscheinlich" if sender else "unklar"),
        dec))
    p("  Empfehlung: " + emp)


def iq_aufnehmen(binary, serial, gain, center, rate, dauer_s, ziel, errp):
    n = int(rate * dauer_s)
    argv = [binary, "-d", str(serial), "-f", str(int(center)), "-s", str(int(rate)), "-g", str(int(gain)), "-n", str(n), ziel]
    proc = kind_start(argv, errp)
    try:
        proc.wait(timeout=dauer_s + 25)
    except subprocess.TimeoutExpired:
        p("  rtl_sdr: Zeitueberschreitung")
    finally:
        kind_ende(proc)
    if not os.path.isfile(ziel) or os.path.getsize(ziel) < 1024:
        return False, stderr_ende(errp) or "keine IQ-Datei"
    return True, None


def aufraeumen(basis, pz, tmp, procroot, wieder_s, pruefen):
    ff_conf = os.path.join(basis, "flugfunk.conf")
    try:
        kinder_beenden()
    except Exception:
        pass
    try:
        if pz is not None:
            pz.stop()
    except Exception:
        pass
    try:
        if tmp and os.path.isdir(tmp) and os.path.abspath(tmp).startswith("/tmp/"):
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    STATE["tmp"] = None
    STATE["pause"] = None
    if pruefen != "ja":
        return
    t = time.time()
    while time.time() - t < wieder_s:
        if flugfunk_prozesse(procroot, conf=ff_conf):
            p("Wiederherstellung: Pausendatei entfernt, Temp geloescht, Flugfunk empfaengt wieder (nach %d s)." % (time.time() - t))
            return
        time.sleep(0.5)
    p("WARNUNG: Flugfunk-rtl_airband lief %d s nach Ende der Pause nicht wieder. Pausendatei ist entfernt, es wurde NICHTS neu gestartet - bitte Dienst pruefen (journalctl -u prepper-sdr)." % wieder_s)


def ablauf(args, basis, werkzeug_dir=None, procroot="/proc", sysroot="/sys/bus/usb/devices",
          ohne_hash=False, journal_fake=None, tmp_wurzel=None):
    t_start = time.time()
    pause_s = 0.0
    p("=== Diagnose Traeger 123,075 MHz (121,500 / 123,080) ===")
    ok, zl, hook, text_ff = guard(basis, ohne_hash)
    for z in zl:
        p("  " + z)
    if not ok:
        p("STOP: Basis stimmt nicht mit dem erwarteten Stand ueberein. Nichts veraendert.")
        return 3
    par = produktiv_parameter(text_ff)
    serial, gain, rolle = stick_laut_rolle(basis, par)
    for s in (serial, par.get("serial")):
        if s:
            SCRUB.add(s)
    np = _numpy()
    p("  Analyse: %s" % ("numpy" if np is not None else "reine Python-FFT (numpy nicht gefunden, nichts installiert)"))

    # ----- Teil A immer zuerst, ohne Pause
    jetzt = time.time()
    try:
        res_a = teil_a(basis, jetzt, journal_fake=journal_fake)
    except Exception as exc:
        res_a = {"kanaele": {}, "db": {}, "journal": {}, "journal_ok": False, "hinweis": [type(exc).__name__], "status": None}
        p("  Teil A Fehler %s - weiter mit leerer Auswertung" % type(exc).__name__)
    berichte_a(res_a)

    if args.dry_run:
        p("DRY-RUN: Teil A (lesen) ausgeführt, Teil B (Pause/IQ) nicht. Nichts veraendert, keine Pause.")
        p("  Geplant fuer Teil B: rtl_sdr ca. %d s um %s MHz, Pause hoechstens %d s, Analyse nach der Freigabe." % (
            args.iq_s, mhz(TRAEGER_HZ), int(PAUSE_DECKEL_S)))
        p("Dauer: %d s. 121,5 war 0 s unbeobachtet." % (time.time() - t_start))
        return 0

    rtl_sdr = werkzeug_finden("rtl_sdr", basis, werkzeug_dir)
    ana, genau, nah = None, [], []
    pz = Pause(basis, PAUSE_DECKEL_S)
    tmp = None
    code = 0
    did_pause = False
    try:
        if not hook:
            p("Teil B: uebersprungen (Pausen-Haken fehlt). Teil A bleibt gültig.")
        elif not serial:
            p("Teil B: uebersprungen (Stick laut Rolle nicht bestimmbar).")
        elif rolle.get("rolle") != "flugfunk":
            p("Teil B: uebersprungen (keine Flugfunk-Rolle).")
        elif pz.fremd_aktiv():
            p("Teil B: uebersprungen (aktive Pausendatei eines anderen Aufrufers).")
        elif not stick_im_sysfs(serial, sysroot):
            p("Teil B: uebersprungen (Stick am USB nicht sichtbar).")
        elif not rtl_sdr:
            p("Teil B: uebersprungen (rtl_sdr fehlt, nichts installiert).")
        else:
            if tmp_wurzel is None:
                tmp_wurzel = "/tmp"
            tmp = tempfile.mkdtemp(prefix="diag-traeger123-", dir=tmp_wurzel)
            os.chmod(tmp, 0o700)
            STATE["tmp"] = tmp
            STATE["pause"] = pz
            ff_conf = os.path.join(basis, "flugfunk.conf")
            did_pause = True
            t_pause = time.time()
            pz.start()
            frei, t0 = False, time.time()
            while time.time() - t0 < args.frei_s:
                if not flugfunk_prozesse(procroot, conf=ff_conf):
                    frei = True
                    break
                time.sleep(0.3)
            if not frei:
                p("Teil B: STOP - Flugfunk hat den Stick nach %d s nicht freigegeben. Nichts beendet, Pause wird aufgehoben." % args.frei_s)
                code = 2
            else:
                p("  Uebernahme: Flugfunk pausiert, Stick frei nach %d s. IQ %d s ..." % (time.time() - t0, args.iq_s))
                ziel = os.path.join(tmp, "iq.bin")
                errp = os.path.join(tmp, "rtl_sdr.err")
                if TESTHOOK is not None:
                    TESTHOOK("iq")
                ok_iq, err = iq_aufnehmen(rtl_sdr, serial, gain, TRAEGER_HZ, IQ_RATE, args.iq_s, ziel, errp)
                # Pause sofort beenden, Analyse danach
                try:
                    pz.stop()
                except Exception:
                    pass
                did_pause_end = time.time()
                pause_s = did_pause_end - t_pause
                # auf Wiederanlauf kurz warten, aber Analyse nicht in der Pause halten
                t_w = time.time()
                wieder = False
                while time.time() - t_w < args.wieder_s:
                    if flugfunk_prozesse(procroot, conf=ff_conf):
                        p("  Wiederherstellung: Flugfunk empfaengt wieder (nach %d s)." % (time.time() - t_w))
                        wieder = True
                        break
                    time.sleep(0.4)
                if not wieder:
                    p("  WARNUNG: Flugfunk nach der Pause noch nicht sichtbar (Pausendatei ist entfernt, nichts neu gestartet).")
                if not ok_iq:
                    p("  rtl_sdr ohne nutzbare IQ-Daten (%s)" % (err or "unbekannt"))
                    code = 2
                else:
                    try:
                        iq = iq_laden(ziel, IQ_RATE)
                        ana = iq_analysieren(iq, IQ_RATE, TRAEGER_HZ)
                        genau, nah, _alle = harmonische(ana["f"] if ana and ana.get("f") else TRAEGER_HZ)
                    except Exception as exc:
                        p("  IQ-Analyse Fehler %s" % type(exc).__name__)
                        ana = {"ok": False, "hinweis": [type(exc).__name__]}
                        genau, nah = [], []
                berichte_b(ana, genau, nah)
                # tmp loeschen (IQ nicht behalten)
                try:
                    shutil.rmtree(tmp, ignore_errors=True)
                    tmp = None
                    STATE["tmp"] = None
                except Exception:
                    pass
                if pause_s == 0:
                    pause_s = time.time() - t_pause
    except KeyboardInterrupt:
        p("ABBRUCH - Normalbetrieb wird wiederhergestellt.")
        code = 130
    except Exception as exc:
        p("FEHLER %s: %s - Normalbetrieb wird wiederhergestellt." % (type(exc).__name__, scrub(str(exc))[:150]))
        code = 2
    finally:
        try:
            aufraeumen(basis, pz, tmp, procroot, args.wieder_s, "ja" if did_pause else "nein")
        except Exception as exc2:
            p("WARNUNG Aufraeumen: %s" % type(exc2).__name__)
    if ana is not None or res_a is not None:
        try:
            diagnose(res_a, ana, genau)
        except Exception as exc:
            p("  Diagnose-Fehler %s" % type(exc).__name__)
    p("Dauer: %d s. 121,5 war ca. %d s unbeobachtet (Pause+IQ, Obergrenze %d s)." % (
        time.time() - t_start, int(round(pause_s)), int(PAUSE_DECKEL_S)))
    return code


def signal_handler(signum, _frame):
    STATE["abbruch"] = True
    raise KeyboardInterrupt()




# ---------------------------------------------------------------- Selbsttest
def _args(**kw):
    a = argparse.Namespace(selftest=False, dry_run=False, basis=None, iq_s=4, frei_s=8, wieder_s=8)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def _wav(pfad, rate, samples):
    pcm = b"".join(struct.pack("<h", int(max(-1, min(1, x)) * 32000)) for x in samples)
    with wave.open(pfad, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def _sine(rate, sek, hz, amp=0.4, am_hz=0.0, am_d=0.0):
    n = int(rate * sek)
    out = []
    for i in range(n):
        env = 1.0 + am_d * math.sin(2 * math.pi * am_hz * i / rate) if am_d else 1.0
        out.append(amp * env * math.sin(2 * math.pi * hz * i / rate))
    return out


def _iq_tone(rate, sek, offset, amp=0.5, am_hz=0.0, am_d=0.0, start_ph=0.0):
    n = int(rate * sek)
    out = []
    for i in range(n):
        t = i / float(rate)
        env = 1.0 + am_d * math.sin(2 * math.pi * am_hz * t) if am_d else 1.0
        ph = start_ph + 2 * math.pi * offset * t
        out.append(complex(amp * env * math.cos(ph), amp * env * math.sin(ph)))
    return out


FAKE_RTL_SDR = r'''#!/usr/bin/env python3
import sys, os, math
a = sys.argv[1:]
ziel = a[-1]
# synthetischer AM-Traeger 5 kHz ueber der Mitte, 800 Hz, 40 %
rate, sek, off, am, d = 250000, 4, 5000.0, 800.0, 0.4
# Dauer aus -n, falls vorhanden
if "-n" in a:
    n = int(a[a.index("-n") + 1])
    sek = n / float(rate)
n = int(rate * sek)
# Markerdatei im selben Ordner: wenn "cw" heisst, unmoduliert
kind = os.environ.get("DIAG123_IQ", "am")
b = bytearray(n * 2)
for i in range(n):
    t = i / float(rate)
    env = (1.0 + d * math.sin(2 * math.pi * am * t)) if kind != "cw" else 1.0
    ph = 2 * math.pi * off * t
    re = 0.5 * env * math.cos(ph)
    im = 0.5 * env * math.sin(ph)
    b[2*i] = int(max(0, min(255, round(re * 127.5 + 127.5))))
    b[2*i+1] = int(max(0, min(255, round(im * 127.5 + 127.5))))
open(ziel, "wb").write(b)
'''

SIM = r'''
import os, sys, time, json, subprocess
basis = sys.argv[1]
pause = os.path.join(basis, "flugfunk_pause.json")
dummy = None
t_end = time.time() + float(sys.argv[2])
while time.time() < t_end:
    try:
        d = json.load(open(pause))
        pausiert = float(d.get("bis", 0)) > time.time()
    except Exception:
        pausiert = False
    if pausiert and dummy is not None:
        try:
            dummy.terminate(); dummy.wait()
        except Exception:
            pass
        dummy = None
    if not pausiert and (dummy is None or dummy.poll() is not None):
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "rtl_airband", os.path.join(basis, "flugfunk.conf")])
    time.sleep(0.2)
if dummy is not None and dummy.poll() is None:
    dummy.terminate()
'''


def selftest():
    import contextlib
    import io
    print("selftest: Harmonische, FFT, Audio, Prozessfilter ...", flush=True)
    # Harmonische / ATIS-Abstand
    g, n, alle = harmonische(KANAL_ATIS)
    assert any(x["art"] == "atis" and x["abs"] < 1 for x in alle)
    g2, n2, _ = harmonische(28.8e6 * 4)  # 115.2 MHz
    assert any(abs(x["wert"] - 115.2e6) < 1 and x["art"] == "harmonische" for x in g2 + n2)
    # 25*5 = 125 exactly
    g3, _, _ = harmonische(125e6)
    assert any("25 MHz" in x["name"] and x["abs"] < 1 for x in g3)
    # 123.075: Abstand zu ATIS 5 kHz, keine genaue Takt-Harmonische typischerweise
    g4, n4, a4 = harmonische(TRAEGER_HZ)
    assert any(x["art"] == "atis" and abs(x["abs"] - 5000) < 1 for x in a4)
    # CW IQ
    iq = _iq_tone(250000, 1.0, 5000.0, amp=0.5)
    ana = iq_analysieren(iq, 250000, TRAEGER_HZ, nfft=4096)
    assert ana["ok"] and abs((ana["f"] or 0) - (TRAEGER_HZ + 5000)) < 80, ana
    assert ana["art"] == "CW" or (ana.get("mod_grad") or 1) < 0.15, ana
    # AM
    iq_am = _iq_tone(250000, 1.2, 5000.0, amp=0.5, am_hz=800.0, am_d=0.4)
    ana_am = iq_analysieren(iq_am, 250000, TRAEGER_HZ, nfft=4096)
    assert ana_am["ok"] and ana_am["art"].startswith("AM"), ana_am
    assert ana_am.get("ton_hz") and min(abs(t - 800) for t in ana_am["ton_hz"]) < 80, ana_am
    assert 0.2 <= (ana_am.get("mod_grad") or 0) <= 0.7, ana_am
    # PCM-Klassen
    d = tempfile.mkdtemp(prefix="diag123-a-", dir="/tmp")
    try:
        wst = os.path.join(d, "stille.wav")
        _wav(wst, 8000, [0.001 * math.sin(2 * math.pi * 50 * i / 8000) for i in range(8000)])
        assert audio_klasse(wst)["klasse"] == "stille", audio_klasse(wst)
        wton = os.path.join(d, "ton.wav")
        _wav(wton, 8000, _sine(8000, 1.0, 400, amp=0.3))
        k = audio_klasse(wton)["klasse"]
        assert k in ("tonal", "traeger"), k
        wmod = os.path.join(d, "mod.wav")
        # Sprache-aehnlich: Ampel wechselnd, kein Text
        sm = []
        for i in range(16000):
            env = 0.5 + 0.5 * math.sin(2 * math.pi * 3 * i / 8000)
            sm.append(0.3 * env * math.sin(2 * math.pi * 700 * i / 8000))
        _wav(wmod, 8000, sm)
        assert audio_klasse(wmod)["klasse"] == "moduliert", audio_klasse(wmod)
        assert abs(dauer_s(wst) - 1.0) < 0.05
        # mp3-Dauer: 8 kHz 16 kbit, 10 Frames
        def frame(kbit=16, ver=0, sri=2, pad=0):
            br = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
            bri = br.index(kbit)
            sr = 8000
            laenge = 72 * kbit * 1000 // sr + pad
            return bytes([0xFF, 0xE0 | (ver << 3) | (1 << 1) | 1, (bri << 4) | (sri << 2) | (pad << 1), 0xC0]) + bytes([0x55]) * (laenge - 4)
        mp = os.path.join(d, "x.mp3")
        open(mp, "wb").write(b"".join(frame() for _ in range(20)))
        assert abs(dauer_s(mp) - 20 * 576 / 8000.0) < 0.05, dauer_s(mp)
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # Prozessfilter (sortiert, fremde Konfig zaehlt nicht)
    pr = tempfile.mkdtemp(prefix="diag123-proc-", dir="/tmp")
    try:
        def put(pid, args):
            os.makedirs(os.path.join(pr, str(pid)))
            open(os.path.join(pr, str(pid), "cmdline"), "wb").write(b"\0".join(args) + b"\0")
        eigen = os.path.join(pr, "basis", "flugfunk.conf")
        fremd = os.path.join(pr, "anders", "flugfunk.conf")
        os.makedirs(os.path.dirname(eigen))
        os.makedirs(os.path.dirname(fremd))
        put(22, [b"/usr/local/bin/rtl_airband", b"-f", b"-c", fremd.encode()])
        put(11, [b"/usr/local/bin/rtl_airband", b"-f", b"-c", eigen.encode()])
        put(33, [b"/somewhere/rtl_airband", b"-f"])
        assert flugfunk_prozesse(pr, conf=eigen) == [11], flugfunk_prozesse(pr, conf=eigen)
        assert flugfunk_prozesse(pr, conf=fremd) == [22]
        assert flugfunk_prozesse(pr) == [11, 22]  # sortiert
    finally:
        shutil.rmtree(pr, ignore_errors=True)

    print("selftest: Teil A mit Attrappen ...", flush=True)
    d = tempfile.mkdtemp(prefix="diag123-ta-", dir="/tmp")
    try:
        jetzt = time.time()
        root = os.path.join(d, AUDIO_ORDNER)
        for hz, name, gen, nfile in (
            (KANAL_ATIS, "spruch_atis.wav", lambda: _sine(8000, 2.0, 700, 0.3, 3.0, 0.5), 3),
            (KANAL_NOT, "spruch_not.wav", lambda: _sine(8000, 0.8, 400, 0.2), 1),
        ):
            od = os.path.join(root, str(hz))
            os.makedirs(od)
            for i in range(nfile):
                pf = os.path.join(od, "spruch_%d.wav" % i)
                _wav(pf, 8000, gen())
                os.utime(pf, (jetzt - 100, jetzt - 100))
        # stiller Traeger auf 123,08
        _wav(os.path.join(root, str(KANAL_ATIS), "spruch_stille.wav"), 8000,
             [0.002 * math.sin(2 * math.pi * 40 * i / 8000) for i in range(8000)])
        os.utime(os.path.join(root, str(KANAL_ATIS), "spruch_stille.wav"), (jetzt - 50, jetzt - 50))
        json.dump({"laeuft": True, "freq_hz": KANAL_ATIS, "stelle": "ATIS", "fehler": None, "t": int(jetzt)},
                  open(os.path.join(d, STATUS_NAME), "w"))
        # DB
        con = sqlite3.connect(os.path.join(d, DB_NAME))
        con.execute("CREATE TABLE spruch (id INTEGER PRIMARY KEY, t INTEGER, freq_hz INTEGER, text TEXT, audio TEXT)")
        con.execute("INSERT INTO spruch(t,freq_hz,text) VALUES (?,?,?)", (int(jetzt - 10), KANAL_ATIS, "x" * 20))
        con.execute("INSERT INTO spruch(t,freq_hz,text) VALUES (?,?,?)", (int(jetzt - 20), KANAL_ATIS, ""))
        con.commit()
        con.close()
        jfake = [
            "flugfunk: halten: 123,080 MHz Aktivitaet nach 20 s, Zeitscheibe verlaengert (max. 120 s)",
            "flugfunk: halten: 123,080 MHz nach 120 s beendet (Obergrenze), 10 min keine Verlaengerung",
            "flugfunk: halten: 121,500 MHz Aktivitaet nach 20 s, Zeitscheibe verlaengert (max. 120 s)",
            "flugfunk: reset: nicht in diesem Test",
        ]
        res = teil_a(d, jetzt, journal_fake=jfake)
        assert res["kanaele"][KANAL_ATIS]["n"] == 4
        assert res["kanaele"][KANAL_NOT]["n"] == 1
        assert res["db"][KANAL_ATIS]["n"] == 2 and res["db"][KANAL_ATIS]["leer"] == 1 and res["db"][KANAL_ATIS]["mit"] == 1
        assert res["journal"]["halten_atis"] == 2 and res["journal"]["obergrenze"] == 1 and res["journal"]["halten_not"] == 1
        assert res["status"]["freq_hz"] == KANAL_ATIS
        # kein Transkripttext in einer etwaigen Ausgabe
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            berichte_a(res)
        assert "x" * 20 not in buf.getvalue()
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("selftest: Gesamtablauf isoliert (Pause, IQ, Aufraeumen, fremder rtl_airband) ...", flush=True)
    d = tempfile.mkdtemp(prefix="diag123-full-", dir="/tmp")
    sim = None
    fremd_proc = None
    try:
        basis = os.path.join(d, "basis")
        binv = os.path.join(d, "bin")
        tmpw = os.path.join(d, "tmp")
        os.makedirs(basis)
        os.makedirs(binv)
        os.makedirs(tmpw)
        open(os.path.join(basis, "flugfunk.py"), "w").write('GAIN = 40\nSERIAL = "12345678"\n# %s\n' % HOOK_MARKER)
        open(os.path.join(basis, "prepper_sdr.py"), "w").write("#\n")
        json.dump({"rolle": "flugfunk", "serial": "12345678", "gain": 40}, open(os.path.join(basis, ROLLE_NAME), "w"))
        sysr = os.path.join(d, "sys", "1-1")
        os.makedirs(sysr)
        open(os.path.join(sysr, "serial"), "w").write("12345678\n")
        open(os.path.join(binv, "rtl_sdr"), "w").write(FAKE_RTL_SDR)
        os.chmod(os.path.join(binv, "rtl_sdr"), 0o755)
        open(os.path.join(d, "sim.py"), "w").write(SIM)
        # minimale Audio-Basis fuer Teil A
        od = os.path.join(basis, AUDIO_ORDNER, str(KANAL_ATIS))
        os.makedirs(od)
        _wav(os.path.join(od, "spruch_0.wav"), 8000, _sine(8000, 0.5, 500, 0.2, 2.0, 0.4))
        os.utime(os.path.join(od, "spruch_0.wav"), (time.time() - 10, time.time() - 10))

        def ffproc():
            return flugfunk_prozesse(conf=os.path.join(basis, "flugfunk.conf"))

        def start_sim(sek=80):
            return subprocess.Popen([sys.executable, os.path.join(d, "sim.py"), basis, str(sek)])

        def lauf(*a, **k):
            kw = dict(sysroot=os.path.join(d, "sys"), tmp_wurzel=tmpw, journal_fake=[], werkzeug_dir=binv)
            kw.update(k)
            return ablauf(*a, **kw)

        # fremder rtl_airband (sleep-Kopie + Konfig einer anderen Basis)
        fremd_dir = os.path.join(d, "fremd")
        os.makedirs(os.path.join(fremd_dir, "cfg"))
        fremd_conf = os.path.join(fremd_dir, "cfg", "flugfunk.conf")
        open(fremd_conf, "w").write("# fremd\n")
        src_sleep = shutil.which("sleep") or "/usr/bin/sleep"
        fremd_sleep = os.path.join(fremd_dir, "rtl_airband")
        shutil.copy2(src_sleep, fremd_sleep)
        os.chmod(fremd_sleep, 0o755)
        fremd_wrap = os.path.join(fremd_dir, "w")
        os.makedirs(fremd_wrap)
        fremd_bin = os.path.join(fremd_wrap, "rtl_airband")
        open(fremd_bin, "w").write("#!/bin/sh\n%s 600\n" % src_sleep)
        os.chmod(fremd_bin, 0o755)
        fremd_proc = subprocess.Popen([fremd_bin, "-f", "-c", fremd_conf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        fremd_sleep_proc = subprocess.Popen([fremd_sleep, "600"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(0.2)
        assert fremd_proc.poll() is None and fremd_sleep_proc.poll() is None
        assert fremd_proc.pid not in ffproc() and fremd_sleep_proc.pid not in ffproc()

        sim = start_sim()
        t = time.time()
        while not ffproc() and time.time() - t < 8:
            time.sleep(0.2)
        assert ffproc(), "Attrappe startet nicht"

        # Hash-Guard
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lauf(_args(), basis, ohne_hash=False)
        assert rc == 3 and "ABWEICHUNG" in buf.getvalue() and not os.path.exists(os.path.join(basis, PAUSE_NAME))
        # dry-run
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lauf(_args(dry_run=True), basis, ohne_hash=True)
        out = buf.getvalue()
        assert rc == 0 and "DRY-RUN" in out and "12345678" not in out and not os.path.exists(os.path.join(basis, PAUSE_NAME))
        assert "0 s unbeobachtet" in out
        assert ffproc()
        # voller Lauf
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lauf(_args(iq_s=2), basis, ohne_hash=True)
        out = buf.getvalue()
        assert rc == 0, out
        assert "12345678" not in out
        assert "Genaue Frequenz" in out
        # 5 kHz über 123,075 = 123,080
        assert "123,080" in out and "Art: AM" in out, out
        assert not os.path.exists(os.path.join(basis, PAUSE_NAME))
        assert ffproc(), "Flugfunk-Attrappe lief nicht wieder"
        assert not [x for x in os.listdir(tmpw) if x.startswith("diag-traeger123-")], "Temp blieb"
        assert fremd_proc.poll() is None and fremd_sleep_proc.poll() is None
        assert fremd_proc.pid not in ffproc()
        # Abbruch waehrend IQ
        def haken(ph):
            if ph == "iq":
                raise KeyboardInterrupt()
        global TESTHOOK
        TESTHOOK = haken
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lauf(_args(iq_s=2), basis, ohne_hash=True)
        TESTHOOK = None
        out = buf.getvalue()
        assert rc == 130 and "ABBRUCH" in out, out
        assert not os.path.exists(os.path.join(basis, PAUSE_NAME)) and ffproc()
        assert fremd_proc.poll() is None
        assert not [x for x in os.listdir(tmpw) if x.startswith("diag-traeger123-")]
    finally:
        TESTHOOK = None
        kinder_beenden()
        try:
            for pid in flugfunk_prozesse(conf=os.path.join(d, "basis", "flugfunk.conf")):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        except Exception:
            pass
        if sim is not None:
            try:
                sim.terminate()
            except Exception:
                pass
        for pr in (fremd_proc,):
            if pr is not None and pr.poll() is None:
                try:
                    os.killpg(os.getpgid(pr.pid), signal.SIGTERM)
                except Exception:
                    try:
                        pr.terminate()
                    except Exception:
                        pass
        try:
            if "fremd_sleep_proc" in locals() and fremd_sleep_proc is not None and fremd_sleep_proc.poll() is None:
                fremd_sleep_proc.terminate()
        except Exception:
            pass
        time.sleep(0.3)
        shutil.rmtree(d, ignore_errors=True)
    print("selftest: ok", flush=True)
    return 0


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for pth in (os.environ.get("DIAG123_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if pth and os.path.isfile(pth) and os.access(pth, os.X_OK) and os.path.abspath(pth) != here and pth not in out:
                out.append(pth)
        except OSError:
            pass
    return out


def _venv_hat_numpy(py):
    try:
        r = subprocess.run([py, "-c", "import numpy"], capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Diagnose Dauertraeger 123,075 MHz (aendert nichts dauerhaft)")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true", dest="dry_run")
    ap.add_argument("--basis")
    ap.add_argument("--iq-s", type=int, default=IQ_S, dest="iq_s")
    args = ap.parse_args(argv)
    if args.selftest:
        if _numpy() is None and os.environ.get("DIAG123_SKIP_VENV") != "1":
            for py in _venv_pythons():
                if _venv_hat_numpy(py):
                    print("selftest: wechsle auf venv-Python mit numpy (%s)" % py, flush=True)
                    os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
        try:
            return selftest()
        except AssertionError as exc:
            import traceback
            traceback.print_exc()
            print("selftest: FEHLER", exc, flush=True)
            return 1
    args.iq_s = max(8, min(25, args.iq_s))
    args.frei_s, args.wieder_s = WARTE_FREI_S, WIEDER_S
    basis = basis_finden(args.basis)
    if not basis:
        print("STOP: Basisordner mit flugfunk.py und prepper_sdr.py nicht gefunden (--basis DIR). Nichts veraendert.")
        return 3
    if _numpy() is None and os.environ.get("DIAG123_SKIP_VENV") != "1":
        for py in _venv_pythons():
            if _venv_hat_numpy(py):
                print("wechsle auf venv-Python mit numpy", flush=True)
                os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, signal_handler)
        except Exception:
            pass
    return ablauf(args, basis, tmp_wurzel="/tmp")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
