#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-ffenster-test.py - Mess-/Testskript, aendert NICHTS dauerhaft.

Frage: Gehen Flugfunk 121,500 und 123,080 MHz in EINEM 2,4-MHz-Fenster (ein Stick, eine Mittenfrequenz)?

v4: Ein Signal auf/um einem Zielkanal (+-6 kHz, 8,33-Raster: 123,080 = 123,075 MHz) ist Nutzsignal
    (ATIS EDDN), keine Eigenstoerung, und blockiert keine Mittenfrequenz. Spur-Pruefung nur fuer
    Frequenzen abseits der Zielkanaele, inklusive Spiegel/Alias auf die Kanaele. DC, Spiegel und
    bekannte Spurs (120,000 / 125,000 / 125,007) duerfen nicht auf 121,500 oder 123,075 fallen.
    Fenstertest 90 s gegen Referenz je Kanal: ATIS-Qualitaet (Pegel/SNR/Modulationsgrad),
    121,500 Rauschboden/Squelch. Keine Sprachinhalte (TTDSG).

Ablauf: 1) Vorpruefung (Hash-Guard, Werkzeuge, Stick per Sysfs, nur lesend)
        2) Flugfunk-Stick kurz uebernehmen ueber die Pausendatei flugfunk_pause.json (siehe unten)
        3) rtl_power 119,5-125,5 MHz in zwei versetzten Laeufen, Spur-Erkennung, Mittenfrequenz-Vorschlag
        4) rtl_airband AM-Demodulation beider Kanaele im Fenster + je Kanal allein als Referenz
        5) Pausendatei entfernen, pruefen dass der Flugfunk wieder laeuft, Temp-Ordner loeschen

Uebergabe-Vertrag (Flugfunk-Haken, kein Kill): Datei <basis>/flugfunk_pause.json  {"bis": <epoch>, "von": "...", "id": "..."}.
Solange "bis" in der Zukunft liegt, startet der Flugfunk kein rtl_airband und beendet ein laufendes selbst. Das Skript erneuert
"bis" alle 10 s auf jetzt+60 s. Stirbt das Skript (auch kill -9), laeuft der Flugfunk nach spaetestens 60 s von selbst weiter.
Das Skript beendet nie ein fremdes Programm, fasst kein usb-reset, keinen Airspy, keine USV, keinen Hub an.
Ohne diesen Haken im Flugfunk bricht das Skript vor der Uebernahme ab und tut nichts.

Aufrufe: --selftest | --dry-run | (ohne Option: Messung)   Optionen: --basis DIR --spektrum-s N --demod-s N --referenz-s N --max-min N
Ausgabe: nur Konsole. Testaudio nur im Temp-Ordner (0700), am Ende geloescht, kein Versand, keine Seriennummern in der Ausgabe.
"""
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
import struct

KENNUNG = "ffenster-test"
HASH_SDR = ("2b97fd65fe74af866c1843275c954114d0ad96183eb4cf6a5e4768a04a80377b", 856187)
HASH_FF = ("0f542c15265f66a408410f7effc22747b754681d118914400b36206b0a5f610e", 150356)
HASH_FF_ENDE = ("4e0200d0facbca5d1965bb3490b23f1a93c4c4dbd048fb52ddf842af6d5c20e4", 160279)
HOOK_MARKER = "flugfunk_pause.json"
PAUSE_NAME = "flugfunk_pause.json"
ROLLE_NAME = "flugfunk_rolle.json"
PAUSE_TTL_S = 60.0
PAUSE_BEAT_S = 10.0
BAND_LO = 119500000
BAND_HI = 125500000
BAND_LO_B = 119100000     # zweiter Lauf: andere Hop-Lage, damit Hop-Mitten (DC-Spitzen) nicht an derselben Stelle liegen
BAND_HI_B = 125900000
BIN_HZ = 2000
KANAL_NOT = 121500000
KANAL_ATIS = 123080000      # 8,33-Kanalname; Sollfrequenz 123,075 MHz (siehe kanal_rf)
VERSION = "4"
RATE_HZ = 2400000
MAX_VERSATZ_HZ = 950000     # Kanal darf hoechstens so weit von der Mitte liegen (Flugfunk-Gruppen nutzen +-1,0 MHz)
DC_MARGE_HZ = 50000         # DC-Spitze (Mitte) mindestens so weit von jedem Kanal
SPUR_MARGE_HZ = 25000       # Spur / Alias mindestens so weit von jedem Kanal
SPUR_DB = 8.0
SPUR_MAX_BREITE_HZ = 15000
PERSIST_TOL_HZ = 6000
NUTZ_TOL_HZ = 6000          # Signal auf/um der 8,33-Sollfrequenz eines Zielkanals = Nutzsignal, keine Spur
KANAL_PEGEL_BREIT_HZ = 6000
BEKANNTE_SPURS = (120000000, 125000000, 125007000)
MAX_RUNTIME_MIN = 14
WARTE_FREI_S = 45
WIEDER_S = 90
NOISE_WARN_DB = 1.5
NOISE_FAIL_DB = 3.0
TESTHOOK = None             # nur Selbsttest: Funktion(phase) darf Abbruch ausloesen

SCRUB = set()
KINDER = []
STATE = {"pause": None, "tmp": None, "abbruch": False}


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


def khz(hz):
    return "%+d" % int(round(hz / 1000.0))


def kanal_rf(hz):
    """8,33-kHz-Kanalname in Hz -> Soll-Sendefrequenz in Hz. 123,080 bezeichnet 123,0750."""
    try:
        hz = int(round(float(hz)))
    except (TypeError, ValueError):
        return hz
    block = (hz // 100000) * 100000
    off = int(round((hz - block) / 5000.0)) * 5000
    tab = {
        0: 0, 5000: 0, 10000: 8333, 15000: 16667,
        25000: 25000, 30000: 25000, 35000: 33333, 40000: 41667,
        50000: 50000, 55000: 50000, 60000: 58333, 65000: 66667,
        75000: 75000, 80000: 75000, 85000: 83333, 90000: 91667,
    }
    if off in tab:
        return block + tab[off]
    return hz


def ziel_rf(kanaele=(KANAL_NOT, KANAL_ATIS)):
    """Sollfrequenzen der Zielkanaele, ohne Doppelte."""
    out = []
    for k in kanaele:
        rf = kanal_rf(k)
        if rf not in out:
            out.append(rf)
    return tuple(out)


def ist_nutzsignal(f, kanaele=(KANAL_NOT, KANAL_ATIS), tol=NUTZ_TOL_HZ):
    """True, wenn f auf/um einem Zielkanal liegt (nicht bei bekannten Eigenstoerungen)."""
    try:
        f = float(f)
    except (TypeError, ValueError):
        return False
    for sp in BEKANNTE_SPURS:
        if abs(f - sp) <= 2000:
            return False
    for k in kanaele:
        if abs(f - kanal_rf(k)) <= tol or abs(f - k) <= tol:
            return True
    return False


def nutz_name(f, kanaele=(KANAL_NOT, KANAL_ATIS)):
    """Kurze Bezeichnung eines Nutzsignals, oder None."""
    if not ist_nutzsignal(f, kanaele):
        return None
    try:
        f = float(f)
    except (TypeError, ValueError):
        return "Nutzsignal"
    for k, lab in ((KANAL_ATIS, "ATIS"), (KANAL_NOT, "Notfrequenz")):
        if abs(f - kanal_rf(k)) <= NUTZ_TOL_HZ or abs(f - k) <= NUTZ_TOL_HZ:
            if k == KANAL_ATIS:
                return "Nutzsignal %s (8,33-Kanal %s = Soll %s)" % (lab, mhz(k), mhz(kanal_rf(k)))
            return "Nutzsignal %s" % lab
    return "Nutzsignal auf Zielkanal"


# ---------------------------------------------------------------- Dateien und Hash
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
    """-> (ok, zeilen, hook_da, quelltext_flugfunk)"""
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
        zeilen.append("Hash-Guard prepper_sdr.py: ABWEICHUNG (%s/%d, erwartet %s.../%d)" % (str(h_sdr)[:8], n_sdr, HASH_SDR[0][:8], HASH_SDR[1]))
    if (h_ff, n_ff) == HASH_FF:
        zeilen.append("Hash-Guard flugfunk.py: ok, Stand ohne Pausen-Haken (%s.../%d)" % (h_ff[:8], n_ff))
    elif (h_ff, n_ff) == HASH_FF_ENDE:
        zeilen.append("Hash-Guard flugfunk.py: ok, Stand mit Pausen-Haken apply-flugfunk5 (%s.../%d)" % (h_ff[:8], n_ff))
    elif hook:
        zeilen.append("Hash-Guard flugfunk.py: Pausen-Haken vorhanden, Hash nicht der erwartete Endstand (%s.../%d, erwartet %s.../%d)" % (str(h_ff)[:8], n_ff, HASH_FF_ENDE[0][:8], HASH_FF_ENDE[1]))
    else:
        ok = False
        zeilen.append("Hash-Guard flugfunk.py: ABWEICHUNG (%s/%d, erwartet Basis %s.../%d oder Endstand %s.../%d)" % (str(h_ff)[:8], n_ff, HASH_FF[0][:8], HASH_FF[1], HASH_FF_ENDE[0][:8], HASH_FF_ENDE[1]))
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
    """Squelch usw. aus dem Quelltext des Flugfunks lesen (kein Import, keine Nebenwirkung)."""
    par = {"thr": "-32", "snr": "10", "rate": "2.4", "gain": 40, "serial": None}
    try:
        m = re.search(r"squelch_threshold = (-?\d+);", text_ff)
        if m:
            par["thr"] = m.group(1)
        m = re.search(r"squelch_snr_threshold = (\d+);", text_ff)
        if m:
            par["snr"] = m.group(1)
        m = re.search(r"sample_rate = ([0-9.]+);", text_ff)
        if m:
            par["rate"] = m.group(1)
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
    """Nur lesen: ist ein USB-Geraet mit dieser Seriennummer angesteckt?"""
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
    if name == "rtl_airband":
        fest = "/usr/local/bin/rtl_airband"
        if os.path.isfile(fest) and os.access(fest, os.X_OK):
            return fest
    g = shutil.which(name)
    if g:
        return g
    k = os.path.join(basis, "bin", name)
    if os.path.isfile(k) and os.access(k, os.X_OK):
        return k
    return None


def _conf_pfad(teile, roh):
    """Absoluter Pfad einer argv-Datei, oder None."""
    try:
        s = roh.decode("utf-8", "surrogateescape") if isinstance(roh, (bytes, bytearray)) else str(roh)
        if not s or s.startswith("-"):
            return None
        return os.path.normpath(os.path.abspath(s))
    except Exception:
        return None


def _airband_conf(teile, conf):
    """True, wenn die Kommandozeile rtl_airband ist und zur angegebenen flugfunk.conf gehoert.
    conf = Datei oder Ordner (dann <ordner>/flugfunk.conf). Ohne conf: jede .../flugfunk.conf (nur Fallback)."""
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
    """Pids von rtl_airband mit der Flugfunk-Konfig. Nur lesen.
    conf (Datei oder Basisordner) waehlt genau diese Instanz; ohne conf jede .../flugfunk.conf."""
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


# ---------------------------------------------------------------- Pause (Uebergabe)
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
        bis = min(time.time() + self.ttl, self.t0 + self.deckel + self.ttl)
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
                    if time.time() - self.t0 > self.deckel:
                        continue          # Obergrenze: nicht mehr verlaengern, Datei laeuft von selbst ab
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
            for n in os.listdir(os.path.dirname(self.pfad)):
                if n.startswith(PAUSE_NAME + ".tmp-" + KENNUNG):
                    os.unlink(os.path.join(os.path.dirname(self.pfad), n))
        except Exception:
            pass


# ---------------------------------------------------------------- Kindprozesse (nur eigene)
def kind_start(argv, stderr_pfad):
    fh = open(stderr_pfad, "wb")
    nice = shutil.which("nice")
    if nice:
        argv = [nice, "-n", "5"] + list(argv)      # nice ersetzt sich per exec, die Pid bleibt dieselbe
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=fh, start_new_session=True)
    finally:
        fh.close()
    KINDER.append(proc)
    return proc


def kind_ende(proc, warte=5.0):
    """Nur ein selbst gestarteter Prozess, nur dessen eigene Gruppe."""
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


# ---------------------------------------------------------------- Spektrum
def csv_lesen(pfad):
    """rtl_power-CSV -> (schritt, {bin: [dB,...]})"""
    zeilen = []
    schritte = []
    with open(pfad, encoding="utf-8", errors="replace") as fh:
        for z in fh:
            t = [x.strip() for x in z.split(",")]
            if len(t) < 8:
                continue
            try:
                lo = float(t[2])
                st = float(t[4])
                werte = [float(x) for x in t[6:]]
            except ValueError:
                continue
            if st <= 0:
                continue
            zeilen.append((lo, st, werte))
            schritte.append(st)
    if not zeilen:
        return None, {}
    schritte.sort()
    ref = schritte[len(schritte) // 2]
    bins = {}
    for lo, st, werte in zeilen:
        for i, v in enumerate(werte):
            if v != v or v in (float("inf"), float("-inf")):
                continue
            bins.setdefault(int(round((lo + i * st) / ref)), []).append(v)
    return ref, bins


def median(liste):
    s = sorted(liste)
    n = len(s)
    if not n:
        return 0.0
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def spektrum_median(ref, bins):
    if not bins:
        return [], []
    k0, k1 = min(bins), max(bins)
    freqs, db = [], []
    letzt = None
    for k in range(k0, k1 + 1):
        v = median(bins[k]) if k in bins else letzt
        if v is None:
            continue
        letzt = v
        freqs.append(k * ref)
        db.append(v)
    return freqs, db


def umgebung(db, i, w=40):
    n = len(db)
    return [db[j] for j in range(max(0, i - w), max(0, i - 3))] + [db[j] for j in range(min(n, i + 4), min(n, i + w + 1))]


def spurs_finden(freqs, db, step, schwelle=SPUR_DB):
    out = []
    n = len(db)
    for i in range(5, n - 5):
        v = db[i]
        if not (v >= db[i - 1] and v >= db[i + 1] and v >= db[i - 2] and v >= db[i + 2]):
            continue
        umg = umgebung(db, i)
        if len(umg) < 20:
            continue
        basis = median(umg)
        ex = v - basis
        if ex < schwelle:
            continue
        halb = basis + ex / 2.0
        l = r = i
        while l > 0 and db[l - 1] >= halb:
            l -= 1
        while r < n - 1 and db[r + 1] >= halb:
            r += 1
        breite = (r - l + 1) * step
        if breite > SPUR_MAX_BREITE_HZ:
            continue
        if out and abs(freqs[i] - out[-1]["f"]) <= 3 * step:
            if ex > out[-1]["ex"]:
                out[-1] = {"f": freqs[i], "ex": ex, "pegel": v, "breite": breite}
            continue
        out.append({"f": freqs[i], "ex": ex, "pegel": v, "breite": breite})
    return out


def exzess_bei(freqs, db, f0, tol=KANAL_PEGEL_BREIT_HZ):
    """Staerkste Erhebung in +-tol um f0 gegenueber der Umgebung (auch unter der Spur-Schwelle). -> dB oder None"""
    best = None
    for i, f in enumerate(freqs):
        if abs(f - f0) <= tol and 5 <= i < len(db) - 5:
            umg = umgebung(db, i)
            if len(umg) >= 20:
                e = db[i] - median(umg)
                best = e if best is None or e > best else best
    return best


def persistente(a, b, tol=PERSIST_TOL_HZ):
    pers, nur = [], []
    benutzt = set()
    for s in a:
        treffer = None
        for j, t in enumerate(b):
            if j not in benutzt and abs(s["f"] - t["f"]) <= tol:
                treffer = j
                break
        if treffer is None:
            nur.append(dict(s, lauf="A"))
        else:
            benutzt.add(treffer)
            t = b[treffer]
            pers.append({"f": 0.5 * (s["f"] + t["f"]), "ex": 0.5 * (s["ex"] + t["ex"]), "pegel": 0.5 * (s["pegel"] + t["pegel"]), "breite": max(s["breite"], t["breite"])})
    for j, t in enumerate(b):
        if j not in benutzt:
            nur.append(dict(t, lauf="B"))
    return pers, nur


def alias(f, c, rate=RATE_HZ):
    """Frequenz, auf der ein Signal bei f im Fenster mit Mitte c erscheint (ausserhalb des Fensters gefaltet)."""
    return c + ((f - c + rate / 2.0) % rate) - rate / 2.0


def _sperrliste(pers, kanaele=(KANAL_NOT, KANAL_ATIS)):
    """Spurs, die eine Mittenfrequenz blockieren koennen: persistent, ohne Nutzsignale, plus bekannte Eigenstoerungen."""
    out = []
    for s in pers or []:
        if ist_nutzsignal(s["f"], kanaele):
            continue
        out.append(s)
    for kf in BEKANNTE_SPURS:
        if not any(abs(s["f"] - kf) <= PERSIST_TOL_HZ for s in out):
            out.append({"f": float(kf), "ex": 0, "pegel": 0, "breite": 0, "bekannt": True})
    return out


def mittenfrequenz(pers, kanaele=(KANAL_NOT, KANAL_ATIS)):
    """-> (vorschlag-dict oder None, hinweise). Rasterung 5 kHz.

    Nutzsignale auf/um den Zielkanaelen (+-NUTZ_TOL_HZ, 8,33-Sollfrequenz) blockieren nicht.
    DC, Spiegel und bekannte Spurs duerfen nicht auf die Sollfrequenzen (121,500 / 123,075) fallen.
    """
    schutz = ziel_rf(kanaele)
    lo = max(schutz) - MAX_VERSATZ_HZ
    hi = min(schutz) + MAX_VERSATZ_HZ
    # Bevorzugte Mitte: arithmetisches Mittel der Kanalnamen (122,290); Schutz bleibt die Sollfrequenz.
    mitte = 0.5 * (min(kanaele) + max(kanaele))
    sperr = _sperrliste(pers, kanaele)
    beste, bester_rest = None, None
    c = int(math.ceil(lo / 5000.0) * 5000)
    while c <= hi:
        grund = None
        marge = min(abs(c - k) for k in schutz)
        if marge < DC_MARGE_HZ:
            grund = "DC-Spitze zu nah am Kanal"
        else:
            for s in sperr:
                direkt = abs(s["f"] - c) <= RATE_HZ / 2.0
                a = alias(s["f"], c)
                d = min(abs(a - k) for k in schutz)
                marge = min(marge, d)
                if d < SPUR_MARGE_HZ:
                    grund = "%s MHz (%s) faellt auf %s MHz" % (mhz(s["f"]), "direkt" if direkt else "als Alias", mhz(a))
                    break
        if grund is None:
            punkt = (min(marge, 150000.0), -abs(c - mitte))
            if beste is None or punkt > beste[0]:
                beste = (punkt, c, marge)
        else:
            bester_rest = grund
        c += 5000
    if beste is None:
        return None, [bester_rest or "kein Kandidat im erlaubten Bereich"]
    c = beste[1]
    hin = []
    for s in (pers or []):
        if ist_nutzsignal(s["f"], kanaele):
            hin.append("Dauertraeger auf %s MHz = %s, nicht als Spur gewertet" % (mhz(s["f"], 5), nutz_name(s["f"])))
        elif abs(s["f"] - c) > RATE_HZ / 2.0:
            hin.append("Spur %s MHz erscheint im Fenster als Alias bei %s MHz" % (mhz(s["f"]), mhz(alias(s["f"], c))))
    return {"c": c, "marge": beste[2], "versatz": [k - c for k in kanaele], "versatz_rf": [k - c for k in schutz]}, hin


# ---------------------------------------------------------------- Audio-Merkmale (kein Sprachinhalt)
def _pcm_lesen(pfad, max_s=8):
    """-> (rate, [float]) oder (None, None). Nur Pegel, kein Text."""
    try:
        with open(pfad, "rb") as fh:
            kopf = fh.read(12)
        if kopf.startswith(b"RIFF"):
            with wave.open(pfad, "rb") as w:
                rate = w.getframerate() or 8000
                nch = w.getnchannels() or 1
                sw = w.getsampwidth()
                nehmen = min(w.getnframes(), int(rate * max_s))
                roh = w.readframes(nehmen)
            if sw != 2 or nehmen <= 0:
                return None, None
            nfr = len(roh) // (2 * nch)
            vals = struct.unpack("<" + "h" * (nfr * nch), roh[:nfr * nch * 2])
            if nch == 1:
                return rate, [v / 32768.0 for v in vals]
            return rate, [vals[i] / 32768.0 for i in range(0, len(vals), nch)]
        ff = shutil.which("ffmpeg") or shutil.which("avconv")
        if not ff:
            return None, None
        import tempfile as _tf
        tmp = _tf.NamedTemporaryFile(prefix="ffenster-pcm-", suffix=".wav", dir="/tmp", delete=False)
        tmp.close()
        try:
            r = subprocess.run(
                [ff, "-loglevel", "error", "-t", str(int(max_s)), "-i", pfad, "-ac", "1", "-ar", "8000", "-f", "wav", "-y", tmp.name],
                capture_output=True, timeout=20)
            if r.returncode != 0 or not os.path.isfile(tmp.name) or os.path.getsize(tmp.name) < 44:
                return None, None
            return _pcm_lesen(tmp.name, max_s=max_s)
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
    except Exception:
        return None, None
    return None, None


def audio_merkmale(ordner, max_s=8):
    """Technische Merkmale der Testdateien (RMS, Modulationsgrad-Schaetzung). Kein Sprachinhalt."""
    out = {"rms": None, "mod_grad": None}
    try:
        if not os.path.isdir(ordner):
            return out
        files = []
        for n in os.listdir(ordner):
            pf = os.path.join(ordner, n)
            try:
                if os.path.isfile(pf) and os.path.getsize(pf) >= 44:
                    files.append(pf)
            except OSError:
                continue
        files.sort(key=lambda pf: (0 if pf.lower().endswith(".wav") else 1, -os.path.getsize(pf)))
        for pf in files:
            rate, xs = _pcm_lesen(pf, max_s=max_s)
            if not xs or len(xs) < 32:
                continue
            rms = math.sqrt(sum(x * x for x in xs) / float(len(xs)))
            out["rms"] = rms
            mean = sum(xs) / float(len(xs))
            # DC-behaftete Huelle (AM-Demod ohne Hochpass): klassischer Modulationsgrad
            if mean > 0.02 and mean > 0.05 * (max(xs) - min(xs) + 1e-12):
                ys = sorted(xs)
            else:
                ys = sorted(abs(x) for x in xs)
            nn = len(ys)
            p5 = ys[max(0, int(0.05 * nn))]
            p95 = ys[min(nn - 1, int(0.95 * nn))]
            if (p95 + p5) > 1e-9:
                out["mod_grad"] = (p95 - p5) / (p95 + p5)
            break
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- Demodulation
def config_bauen(serial, gain, center_hz, kanaele, wurzel, stats, par):
    z = ['stats_filepath = "%s";' % stats, "stats_update_interval = 5;", "devices = (", "{", '  type = "rtlsdr";',
         '  serial = "%s";' % serial, "  gain = %d;" % int(gain), "  sample_rate = %s;" % par["rate"],
         "  centerfreq = %.3f;" % (center_hz / 1e6), "  channels = ("]
    for hz in kanaele:
        z += ["  {", "    freq = %.3f;" % (hz / 1e6), '    modulation = "am";', "    squelch_threshold = %s;" % par["thr"],
              "    squelch_snr_threshold = %s;" % par["snr"], "    outputs = (", "    {", '      type = "file";',
              '      directory = "%s";' % os.path.join(wurzel, str(int(hz))), '      filename_template = "spruch";',
              "      continuous = false;", "    }", "    );", "  },"]
    z += ["  );", "}", ");"]
    return "\n".join(z) + "\n"


def stats_lesen(pfad):
    """Prometheus-Text von rtl_airband -> {kHz: {"noise":, "signal":, "squelch":, "aktiv":}}"""
    out = {}
    try:
        with open(pfad, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return out
    namen = {"channel_dbfs_noise_level": "noise", "channel_dbfs_signal_level": "signal",
             "channel_squelch_level": "squelch", "channel_activity_counter": "aktiv"}
    for m in re.finditer(r'^(channel_[a-z_]+)\{([^}]*)\}\s+(-?[0-9.eE+\-]+|nan|-inf|inf)\s*$', text, re.M):
        key = namen.get(m.group(1))
        f = re.search(r'freq="([0-9.]+)"', m.group(2))
        if not key or not f:
            continue
        try:
            v = float(m.group(3))
            k = int(round(float(f.group(1)) * 1000)) if float(f.group(1)) < 1e5 else int(round(float(f.group(1)) / 1000.0))
        except ValueError:
            continue
        if v != v or v in (float("inf"), float("-inf")):
            continue
        out.setdefault(k, {})[key] = v
    return out


def demod_lauf(binary, serial, gain, center_hz, kanaele, dauer_s, tmpdir, name, par, anlauf_s=8.0, takt=1.0):
    """AM-Demodulation; zaehlt Squelch-Oeffnungen (neue Dateien) und aktive Sekunden (Dateiwachstum). Audio liegt nur in tmpdir."""
    wurzel = os.path.join(tmpdir, name)
    for hz in kanaele:
        os.makedirs(os.path.join(wurzel, str(int(hz))), 0o700, exist_ok=True)
    stats = os.path.join(tmpdir, name + ".stats")
    cfg = os.path.join(tmpdir, name + ".conf")
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write(config_bauen(serial, gain, center_hz, kanaele, wurzel, stats, par))
    os.chmod(cfg, 0o600)
    errp = os.path.join(tmpdir, name + ".err")
    proc = kind_start([binary, "-f", "-c", cfg], errp)
    res = {"name": name, "fehler": [], "lief_s": 0.0, "kanal": {}}
    for hz in kanaele:
        res["kanal"][int(hz)] = {"oeffnungen": 0, "aktiv_s": 0.0, "noise": [], "signal": [], "squelch": None}
    groessen = {}
    t0 = time.time()
    letzte_stats = 0.0
    try:
        while time.time() - t0 < dauer_s:
            if proc.poll() is not None:
                res["fehler"].append("rtl_airband nach %d s beendet (rc %s) %s" % (time.time() - t0, proc.returncode, stderr_ende(errp)))
                break
            gewachsen = set()
            for hz in kanaele:
                ordner = os.path.join(wurzel, str(int(hz)))
                try:
                    namen = os.listdir(ordner)
                except OSError:
                    namen = []
                for n in namen:
                    pf = os.path.join(ordner, n)
                    try:
                        gr = os.path.getsize(pf)
                    except OSError:
                        continue
                    if pf not in groessen:
                        groessen[pf] = gr
                        res["kanal"][int(hz)]["oeffnungen"] += 1
                        gewachsen.add(int(hz))
                    elif gr > groessen[pf]:
                        groessen[pf] = gr
                        gewachsen.add(int(hz))
            for hz in gewachsen:
                res["kanal"][hz]["aktiv_s"] += takt
            jetzt = time.time()
            if jetzt - t0 >= anlauf_s and jetzt - letzte_stats >= 4.0:
                letzte_stats = jetzt
                st = stats_lesen(stats)
                for hz in kanaele:
                    k = int(round(hz / 1000.0))
                    if k in st:
                        if "noise" in st[k]:
                            res["kanal"][int(hz)]["noise"].append(st[k]["noise"])
                        if "signal" in st[k]:
                            res["kanal"][int(hz)]["signal"].append(st[k]["signal"])
                        if "squelch" in st[k]:
                            res["kanal"][int(hz)]["squelch"] = st[k]["squelch"]
            if TESTHOOK is not None:
                TESTHOOK("demod:" + name)
            time.sleep(takt)
        res["lief_s"] = time.time() - t0
    finally:
        kind_ende(proc)
    st = stats_lesen(stats)       # rtl_airband schreibt beim Beenden noch einmal
    for hz in kanaele:
        k = int(round(hz / 1000.0))
        if k in st and "noise" in st[k] and not res["kanal"][int(hz)]["noise"]:
            res["kanal"][int(hz)]["noise"].append(st[k]["noise"])
        if k in st and "signal" in st[k] and not res["kanal"][int(hz)]["signal"]:
            res["kanal"][int(hz)]["signal"].append(st[k]["signal"])
    for hz in kanaele:
        d = res["kanal"][int(hz)]
        d["noise_mittel"] = (sum(d["noise"]) / len(d["noise"])) if d["noise"] else None
        d["signal_mittel"] = (sum(d["signal"]) / len(d["signal"])) if d["signal"] else None
        if d["signal_mittel"] is not None and d["noise_mittel"] is not None:
            d["snr"] = d["signal_mittel"] - d["noise_mittel"]
        else:
            d["snr"] = None
        mer = audio_merkmale(os.path.join(wurzel, str(int(hz))))
        d["rms"] = mer.get("rms")
        d["mod_grad"] = mer.get("mod_grad")
    try:
        fehl = stderr_ende(errp, 6)
        for mark in ("Failed to", "failed to initialize", "async read failed", "All receivers failed", "usb_claim_interface", "No supported devices"):
            if mark in fehl:
                res["fehler"].append("Stick-Meldung: " + fehl[:120])
                break
    except Exception:
        pass
    try:
        shutil.rmtree(wurzel, ignore_errors=True)       # Testaudio sofort loeschen
    except Exception:
        pass
    return res


# ---------------------------------------------------------------- Bewertung
def bewerten(vorschlag, fenster, ref, demod_s, ref_s):
    """-> (ja, gruende, kanalzeilen). ATIS: Pegel/SNR/Modulationsgrad vs Referenz; 121,500: Rauschboden/Squelch."""
    gruende = []
    zeilen = []
    if vorschlag is None:
        return False, ["Spektrum: keine Mittenfrequenz ohne Stoerung auf den Kanaelen"], zeilen
    if fenster is None:
        return False, ["Demodulation nicht durchgefuehrt"], zeilen
    for f in fenster["fehler"]:
        gruende.append("Fenster: " + f)
    kan = (KANAL_NOT, KANAL_ATIS)
    for hz in kan:
        w = fenster["kanal"].get(hz) or {}
        r = (ref or {}).get(hz)
        lab = "Notfrequenz" if hz == KANAL_NOT else "ATIS"
        wn = w.get("noise_mittel")
        rn = r.get("noise_mittel") if r else None
        dn = (wn - rn) if (wn is not None and rn is not None) else None
        ws = w.get("signal_mittel")
        rs = r.get("signal_mittel") if r else None
        ds = (ws - rs) if (ws is not None and rs is not None) else None
        wsnr = w.get("snr")
        if wsnr is None and ws is not None and wn is not None:
            wsnr = ws - wn
        rsnr = r.get("snr") if r else None
        if rsnr is None and r and rs is not None and rn is not None:
            rsnr = rs - rn
        dsnr = (wsnr - rsnr) if (wsnr is not None and rsnr is not None) else None
        wmod = w.get("mod_grad")
        rmod = r.get("mod_grad") if r else None
        w_oeff = w.get("oeffnungen", 0)
        erwartet = (r["oeffnungen"] * demod_s / float(ref_s)) if (r and ref_s) else 0.0
        zeilen.append({
            "hz": hz, "lab": lab, "noise": wn, "ref_noise": rn, "dn": dn,
            "oeff": w_oeff, "ref_oeff": (r or {}).get("oeffnungen"),
            "aktiv": w.get("aktiv_s", 0.0), "ref_aktiv": (r or {}).get("aktiv_s"),
            "sig": ws, "ref_sig": rs, "ds": ds, "snr": wsnr, "ref_snr": rsnr, "dsnr": dsnr,
            "mod": wmod, "ref_mod": rmod, "rms": w.get("rms"), "ref_rms": (r or {}).get("rms"),
        })
        if wn is None:
            gruende.append("%s: kein Rauschpegel aus rtl_airband (Statistikdatei fehlt)" % lab)
        if dn is not None and dn > NOISE_FAIL_DB:
            gruende.append("%s: Rauschen im Fenster %.1f dB hoeher als einzeln" % (lab, dn))
        if hz == KANAL_NOT:
            grenze = int(math.ceil(erwartet * 1.5)) + 3
            if w_oeff > grenze:
                gruende.append("Notfrequenz: %d Squelch-Oeffnungen im Fenster (einzeln hochgerechnet %.1f) - Stoerung?" % (w_oeff, erwartet))
        if hz == KANAL_ATIS:
            if r and ref_s and r.get("aktiv_s", 0.0) / float(ref_s) >= 0.3:
                if w.get("aktiv_s", 0.0) / float(demod_s) < 0.5 * r["aktiv_s"] / float(ref_s):
                    gruende.append("ATIS: im Fenster deutlich seltener offen als einzeln")
            if dsnr is not None and dsnr < -NOISE_FAIL_DB:
                gruende.append("ATIS: SNR im Fenster %.1f dB schlechter als einzeln" % (-dsnr))
            if ds is not None and ds < -NOISE_FAIL_DB:
                gruende.append("ATIS: Pegel im Fenster %.1f dB niedriger als einzeln" % (-ds))
            if wmod is not None and rmod is not None and rmod >= 0.15 and wmod < 0.5 * rmod:
                gruende.append("ATIS: Modulationsgrad im Fenster deutlich geringer als einzeln (%.0f %% vs %.0f %%)" % (100 * wmod, 100 * rmod))
    if ref is None:
        zeilen.append(None)
    return (not gruende), gruende, zeilen


def zahl(x, n=1):
    return "-" if x is None else ("%.*f" % (n, x)).replace(".", ",")


# ---------------------------------------------------------------- Hauptablauf
class Abbruch(Exception):
    pass


def phase(name):
    if TESTHOOK is not None:
        TESTHOOK(name)


def ablauf(args, basis, werkzeug_dir=None, procroot="/proc", sysroot="/sys/bus/usb/devices", ohne_hash=False, kurz=False, tmp_wurzel=None):
    """-> exit code. Raeumt in jedem Fall auf.
    tmp_wurzel: nur Selbsttest (Temp-Dateien im Testordner); im Echtlauf ungesetzt -> /dev/shm oder Standard-Temp."""
    t_start = time.time()
    p("=== Flugfunk-Fenster-Test v%s: 121,500 + 123,080 MHz (Soll 123,075) in einem Fenster ===" % VERSION)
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
    if not serial:
        p("STOP: Flugfunk-Stick laut Rollendatei nicht bestimmbar (%s fehlt/unlesbar). Nichts veraendert." % ROLLE_NAME)
        return 3
    if rolle.get("rolle") != "flugfunk":
        p("STOP: Stick hat keine Flugfunk-Rolle. Nichts veraendert.")
        return 3
    fehlt = []
    rtl_power = werkzeug_finden("rtl_power", basis, werkzeug_dir)
    rtl_airband = werkzeug_finden("rtl_airband", basis, werkzeug_dir)
    if not rtl_power:
        fehlt.append("rtl_power (Paket rtl-sdr)")
    if not rtl_airband:
        fehlt.append("rtl_airband")
    if fehlt:
        p("STOP: Werkzeug fehlt: %s. Es wird nichts installiert. Nichts veraendert." % ", ".join(fehlt))
        return 3
    da = stick_im_sysfs(serial, sysroot)
    ff_conf = os.path.join(basis, "flugfunk.conf")
    laeuft = flugfunk_prozesse(procroot, conf=ff_conf)
    pause_pf = os.path.join(basis, PAUSE_NAME)
    pz = Pause(basis, args.max_min * 60.0)
    p("  Flugfunk-Stick: %s, Rolle Flugfunk, Verstaerkung %d dB; rtl_airband des Flugfunks: %s" % (
        "am USB sichtbar" if da else "NICHT am USB sichtbar", gain, "laeuft" if laeuft else "laeuft gerade nicht"))
    p("  Pausen-Haken im Flugfunk: %s" % ("vorhanden" if hook else "FEHLT"))
    if pz.fremd_aktiv():
        p("STOP: Es liegt bereits eine aktive Pausendatei eines anderen Aufrufers. Nichts veraendert.")
        return 3
    plan = ("Plan: Flugfunk pausiert ca. %d s (Notfrequenz in dieser Zeit nicht abgehoert): Uebernahme, 2 Spektrum-Laeufe a %d s, "
            "Fenstertest %d s%s, danach Pause beenden." % (
                int(2 * (args.spektrum_s + 6) + args.demod_s + 8 + (2 * (args.referenz_s + 8) if args.referenz_s else 0) + 10),
                args.spektrum_s, args.demod_s, (", Referenz je Kanal %d s" % args.referenz_s) if args.referenz_s else ""))
    p("  " + plan)
    if not da:
        p("STOP: Stick am USB nicht gefunden. Nichts veraendert.")
        return 3
    if not hook:
        p("STOP: Im Flugfunk fehlt der Pausen-Haken (%s). Ohne ihn kann der Stick nicht sauber freigegeben werden; es wird nichts beendet und nichts veraendert." % HOOK_MARKER)
        return 3
    if args.dry_run:
        p("DRY-RUN: alles Voraussetzungen ok, es wurde nichts gestartet, keine Datei geschrieben.")
        return 0

    tmp = None
    code = 2
    ergebnis = {}
    t_pause = None
    try:
        if tmp_wurzel is None:
            tmp_wurzel = "/dev/shm" if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK) else None
        tmp = tempfile.mkdtemp(prefix="ffenster-", dir=tmp_wurzel)
        os.chmod(tmp, 0o700)
        STATE["tmp"] = tmp
        STATE["pause"] = pz
        phase("uebernahme")
        pz.start()
        t_pause = time.time()
        t = t_pause
        frei = False
        while time.time() - t < args.frei_s:
            if not flugfunk_prozesse(procroot, conf=ff_conf):
                frei = True
                break
            time.sleep(0.5)
        if not frei:
            p("STOP: Flugfunk hat den Stick nach %d s nicht freigegeben (Haken ohne Wirkung?). Nichts beendet, Pause wird aufgehoben." % args.frei_s)
            return 2
        time.sleep(1.0)
        p("Uebernahme: Flugfunk pausiert, Stick frei nach %d s." % (time.time() - t))

        # ---- Spektrum
        spur_sets = []
        gitter = []
        for nr, (lo, hi) in enumerate(((BAND_LO, BAND_HI), (BAND_LO_B, BAND_HI_B))):
            phase("spektrum%d" % (nr + 1))
            csvp = os.path.join(tmp, "spek%d.csv" % nr)
            errp = os.path.join(tmp, "spek%d.err" % nr)
            argv = [rtl_power, "-f", "%d:%d:%d" % (lo, hi, BIN_HZ), "-i", "1", "-e", "%ds" % args.spektrum_s, "-g", str(gain), "-d", serial, csvp]
            proc = kind_start(argv, errp)
            try:
                proc.wait(timeout=args.spektrum_s + 40)
            except subprocess.TimeoutExpired:
                p("  rtl_power Lauf %d: Zeitueberschreitung" % (nr + 1))
            finally:
                kind_ende(proc)
            if not os.path.isfile(csvp) or os.path.getsize(csvp) == 0:
                p("STOP: rtl_power Lauf %d ohne Messdaten (%s)" % (nr + 1, stderr_ende(errp) or "keine Meldung"))
                return 2
            ref, bins = csv_lesen(csvp)
            os.unlink(csvp)
            if not bins:
                p("STOP: rtl_power Lauf %d lieferte keine auswertbaren Zeilen" % (nr + 1))
                return 2
            fr, db = spektrum_median(ref, bins)
            gitter.append((fr, db))
            spur_sets.append(spurs_finden(fr, db, ref))
        pers, nur = persistente(spur_sets[0], spur_sets[1])
        p("Spektrum %s-%s MHz (2 versetzte Laeufe a %d s):" % (mhz(BAND_LO, 1), mhz(BAND_HI, 1), args.spektrum_s))
        eigen = [s for s in pers if not ist_nutzsignal(s["f"])]
        nutz = [s for s in pers if ist_nutzsignal(s["f"])]
        p("  Eigenstoerungen (in beiden Laeufen, abseits der Zielkanaele): %d" % len(eigen))
        for s in sorted(eigen, key=lambda x: -x["ex"])[:8]:
            p("    %s MHz  +%.0f dB ueber Umgebung" % (mhz(s["f"]), s["ex"]))
        if nutz:
            p("  Nutzsignale auf/nahe Zielkanaelen (keine Spurs, blockieren die Mitte nicht): %d" % len(nutz))
            for s in sorted(nutz, key=lambda x: -x["ex"])[:6]:
                p("    %s MHz  +%.0f dB  (= %s)" % (mhz(s["f"], 5), s["ex"], nutz_name(s["f"])))
        if nur:
            p("  Nur in einem Lauf (Messartefakt/DC-Spitze der Messung, nicht gewertet): %d" % len(nur))
        for f0 in BEKANNTE_SPURS:
            e = [exzess_bei(fr, db, f0) for fr, db in gitter]
            p("  Pruefung %s MHz: %s" % (mhz(f0, 3), " / ".join(("%+.0f dB" % x) if x is not None else "n/a" for x in e)) +
              ("  -> Spur bestaetigt" if any(x is not None and x >= SPUR_DB for x in e) else "  -> keine deutliche Spur"))
        gesehen = set()
        for k in (KANAL_NOT, KANAL_ATIS):
            for f0 in (k, kanal_rf(k)):
                if f0 in gesehen:
                    continue
                gesehen.add(f0)
                e = [exzess_bei(fr, db, f0) for fr, db in gitter]
                lab = mhz(f0, 3)
                if f0 == kanal_rf(k) and f0 != k:
                    lab = "%s (Soll von %s)" % (mhz(f0, 3), mhz(k))
                mark = ""
                if any(x is not None and x >= SPUR_DB for x in e):
                    mark = "  (Nutzsignal)" if ist_nutzsignal(f0) else "  (Dauertraeger/Signal)"
                p("  Pegel auf %s MHz: %s%s" % (lab, " / ".join(("%+.0f dB" % x) if x is not None else "n/a" for x in e), mark))
        vorschlag, hinweise = mittenfrequenz(pers)
        if vorschlag is None:
            p("Mittenfrequenz: KEINE geeignete (%s)" % hinweise[0])
        else:
            p("Mittenfrequenz-Vorschlag: %s MHz (Kanaele bei %s / %s kHz Versatz, kleinster Abstand zu Stoerungen/DC %d kHz)" % (
                mhz(vorschlag["c"]), khz(vorschlag["versatz"][0]), khz(vorschlag["versatz"][1]), int(vorschlag["marge"] / 1000)))
            for h in hinweise[:4]:
                p("  Hinweis: " + h)

        # ---- Demodulation
        fenster, ref = None, None
        if vorschlag is not None:
            phase("fenster")
            p("Demodulation: beide Kanaele gleichzeitig, Mitte %s MHz, %d s ..." % (mhz(vorschlag["c"]), args.demod_s))
            fenster = demod_lauf(rtl_airband, serial, gain, vorschlag["c"], (KANAL_NOT, KANAL_ATIS), args.demod_s, tmp, "fenster", par,
                                 anlauf_s=args.anlauf_s, takt=args.takt)
            if args.referenz_s:
                ref = {}
                for hz in (KANAL_NOT, KANAL_ATIS):
                    phase("referenz%d" % hz)
                    r = demod_lauf(rtl_airband, serial, gain, hz, (hz,), args.referenz_s, tmp, "ref%d" % hz, par,
                                   anlauf_s=min(args.anlauf_s, args.referenz_s / 3.0), takt=args.takt)
                    ref[hz] = r["kanal"][hz]
                    for f in r["fehler"]:
                        fenster["fehler"].append("Referenz %s: %s" % (mhz(hz), f))
        ja, gruende, zeilen = bewerten(vorschlag, fenster, ref, args.demod_s, args.referenz_s)
        ergebnis = {"ja": ja, "gruende": gruende}
        if fenster is not None:
            p("  %-19s %8s %8s %6s %6s %6s %7s %7s %6s %7s" % (
                "Kanal (MHz)", "Rausch.", "einz.", "dR", "SNR", "einz.", "Pegel", "einz.", "Oeffn", "offen s"))
            p("  %-19s %8s %8s %6s %6s %6s %7s %7s %6s %7s" % (
                "", "dBFS", "dBFS", "dB", "dB", "dB", "dBFS", "dBFS", "Fenst.", ""))
            for z in zeilen:
                if not z:
                    continue
                p("  %-19s %8s %8s %6s %6s %6s %7s %7s %6s %7s" % (
                    mhz(z["hz"]) + (" Guard" if z["hz"] == KANAL_NOT else " ATIS"),
                    zahl(z["noise"]), zahl(z["ref_noise"]), zahl(z["dn"]),
                    zahl(z.get("snr")), zahl(z.get("ref_snr")),
                    zahl(z.get("sig")), zahl(z.get("ref_sig")),
                    z["oeff"], zahl(z["aktiv"], 0)))
                if z["hz"] == KANAL_ATIS and (z.get("mod") is not None or z.get("ref_mod") is not None):
                    p("    ATIS-Modulationsgrad: Fenster %s, einzeln %s (kein Sprachinhalt, nur Kennwert)" % (
                        (zahl(100 * z["mod"], 0) + " %") if z.get("mod") is not None else "-",
                        (zahl(100 * z["ref_mod"], 0) + " %") if z.get("ref_mod") is not None else "-"))
            if ref is None:
                p("  (ohne Einzel-Referenz: kein Vergleich moeglich)")
        p("")
        if ja:
            p("EMPFEHLUNG: JA - gemeinsames Fenster mit Mittenfrequenz %s MHz." % mhz(vorschlag["c"]))
        else:
            p("EMPFEHLUNG: NEIN" + ((" (bestes Fenster waere %s MHz)" % mhz(vorschlag["c"])) if vorschlag else "") + ":")
            for g in gruende:
                p("  - " + g)
        code = 0
    except KeyboardInterrupt:
        p("ABBRUCH durch Benutzer/Signal - Normalbetrieb wird wiederhergestellt.")
        code = 130
    except Exception as exc:
        p("FEHLER %s: %s - Normalbetrieb wird wiederhergestellt." % (type(exc).__name__, scrub(str(exc))[:150]))
        code = 2
    finally:
        try:
            aufraeumen(basis, pz, tmp, procroot, args.wieder_s, "ja" if code in (0, 2, 130) else "nein")
        except BaseException as exc2:
            p("WARNUNG Aufraeumen: %s" % type(exc2).__name__)
        unbeob = (time.time() - t_pause) if t_pause else 0.0
        p("Dauer: %d s. 121,5 war ca. %d s unbeobachtet (Pause+Messung, Obergrenze %d min)." % (
            time.time() - t_start, int(round(unbeob)), int(args.max_min)))
    return code


def aufraeumen(basis, pz, tmp, procroot, wieder_s, pruefen):
    """Immer: Kindprozesse beenden, Pausendatei weg, Temp-Ordner loeschen, Wiederanlauf pruefen."""
    ff_conf = os.path.join(basis, "flugfunk.conf")
    try:
        kinder_beenden()
    except BaseException:
        pass
    try:
        pz.stop()
    except BaseException:
        pass
    try:
        if tmp and os.path.isdir(tmp):
            shutil.rmtree(tmp, ignore_errors=True)
    except BaseException:
        pass
    STATE["tmp"] = None
    STATE["pause"] = None
    t = time.time()
    if pruefen != "ja":
        return
    while time.time() - t < wieder_s:
        if flugfunk_prozesse(procroot, conf=ff_conf):
            p("Wiederherstellung: Pausendatei entfernt, Temp-Audio geloescht, Flugfunk empfaengt wieder (nach %d s)." % (time.time() - t))
            return
        time.sleep(1.0)
    p("WARNUNG: Flugfunk-rtl_airband lief %d s nach Ende der Pause nicht wieder. Pausendatei ist entfernt, es wurde NICHTS neu gestartet - "
      "bitte Dienst pruefen (journalctl -u prepper-sdr)." % wieder_s)


def signal_handler(signum, _frame):
    STATE["abbruch"] = True
    raise KeyboardInterrupt()


# ---------------------------------------------------------------- Selbsttest
FAKE_POWER = r'''#!/usr/bin/env python3
import sys, random
a = sys.argv[1:]
f = a[a.index("-f") + 1].split(":")
lo, hi, st = int(f[0]), int(f[1]), int(f[2])
sek = int(a[a.index("-e") + 1].rstrip("s"))
out = a[-1]
random.seed(lo)
hop = 2400000
spurs = {120000000: 22.0, 125000000: 16.0, 125007000: 18.0, 123075000: 35.0}
n = int((hi - lo) / st)
zl = []
for s in range(sek):
    for k in range(0, hi - lo, hop):
        l = lo + k
        h = min(hi, l + hop)
        nb = int((h - l) / st)
        werte = []
        for i in range(nb):
            fr = l + i * st
            v = -50 + random.uniform(-0.6, 0.6)
            for sf, ex in spurs.items():
                if abs(fr - sf) <= st:
                    v += ex
                elif abs(fr - sf) <= 2 * st:
                    v += ex * 0.2
            mitte = l + hop // 2
            if abs(fr - mitte) <= st:
                v += 14
            werte.append("%.2f" % v)
        zl.append("2026-12-05, 09:00:%02d, %d, %d, %.2f, 100, %s" % (s % 60, l, h, st, ", ".join(werte)))
open(out, "w").write("\n".join(zl) + "\n")
'''

FAKE_AIRBAND = r'''#!/usr/bin/env python3
import sys, os, re, time, signal, math, struct, wave
cfg = sys.argv[sys.argv.index("-c") + 1]
t = open(cfg).read()
stats = re.search(r'stats_filepath = "([^"]+)"', t).group(1)
frs = re.findall(r"\n    freq = ([0-9.]+);", t)
dirs = re.findall(r'directory = "([^"]+)"', t)
laufend = [True]
def ende(*_):
    laufend[0] = False
signal.signal(signal.SIGTERM, ende)
def wav_am(pfad, sek=1.0, rate=8000):
    n = int(rate * sek)
    with wave.open(pfad, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        buf = bytearray()
        for i in range(n):
            tt = i / float(rate)
            env = 0.5 * (1.0 + 0.4 * math.sin(2 * math.pi * 3.0 * tt))
            x = env * math.sin(2 * math.pi * 700.0 * tt)
            buf += struct.pack("<h", int(max(-1, min(1, x)) * 30000))
        w.writeframes(bytes(buf))
def schreibe():
    z = []
    for f in frs:
        z.append('channel_dbfs_noise_level{freq="%s",label=""} %s' % (f, "-47.5" if f == "123.080" else "-48.2"))
        z.append('channel_dbfs_signal_level{freq="%s",label=""} %s' % (f, "-30.1" if f == "123.080" else "-47.9"))
        z.append('channel_squelch_level{freq="%s",label=""} -32' % f)
        z.append('channel_activity_counter{freq="%s",label=""} 5' % f)
    open(stats, "w").write("\n".join(z) + "\n")
schreibe()
i = 0
akt = dirs[frs.index("123.080")] if "123.080" in frs else None
if akt:
    wav_am(os.path.join(akt, "spruch.wav"), 1.0)
    open(akt + "/spruch_x.mp3", "wb").write(b"a")
while laufend[0]:
    i += 1
    if i % 2 == 0:
        schreibe()
    if akt:
        open(akt + "/spruch_x.mp3", "ab").write(b"a" * 100)
    if i == 3 and "121.500" in frs and len(frs) == 2:
        open(dirs[frs.index("121.500")] + "/spruch_y.mp3", "wb").write(b"b")
    time.sleep(0.5)
schreibe()
'''

SIM = r'''
import os, sys, time, json, subprocess
basis = sys.argv[1]
pause = os.path.join(basis, "flugfunk_pause.json")
dummy = None
t_end = time.time() + float(sys.argv[2])
log = open(os.path.join(basis, "sim.log"), "a")
while time.time() < t_end:
    try:
        d = json.load(open(pause))
        pausiert = float(d.get("bis", 0)) > time.time()
    except Exception:
        pausiert = False
    if pausiert and dummy is not None:
        try:
            dummy.terminate(); dummy.wait()
        except Exception as e:
            log.write("fehler %r\n" % (e,))
        dummy = None
        log.write("gestoppt %.1f\n" % time.time()); log.flush()
    if not pausiert and (dummy is None or dummy.poll() is not None):
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "rtl_airband", os.path.join(basis, "flugfunk.conf")])
        log.write("gestartet %.1f\n" % time.time()); log.flush()
    time.sleep(0.2)
if dummy is not None and dummy.poll() is None:
    dummy.terminate()
'''


def _args(**kw):
    a = argparse.Namespace(selftest=False, dry_run=False, basis=None, spektrum_s=4, demod_s=6, referenz_s=3, max_min=MAX_RUNTIME_MIN,
                           frei_s=10, wieder_s=10, anlauf_s=1.0, takt=0.5, werkzeug_dir=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def selftest():
    global TESTHOOK
    import io
    import contextlib
    print("selftest: Spur-Erkennung ...", flush=True)
    # synthetische Spektren: Spur bei 120,000 und 125,000, DC-Spitze nur in einem Lauf
    import random
    random.seed(5)

    def spek(lo, hi, extra, dc):
        fr = [lo + i * BIN_HZ for i in range(int((hi - lo) / BIN_HZ))]
        db = []
        for f in fr:
            v = -50 + random.uniform(-0.6, 0.6)
            for sf, ex in extra:
                if abs(f - sf) <= BIN_HZ:
                    v += ex
            for dcf in dc:
                if abs(f - dcf) <= BIN_HZ:
                    v += 14
            db.append(v)
        return fr, db
    ex = [(120000000, 20), (125000000, 15), (122500000, 9)]
    fa, da = spek(BAND_LO, BAND_HI, ex, [120700000, 123100000])
    fb, dbb = spek(BAND_LO_B, BAND_HI_B, ex, [121500000 + 400000])
    sa, sb = spurs_finden(fa, da, BIN_HZ), spurs_finden(fb, dbb, BIN_HZ)
    pers, nur = persistente(sa, sb)
    pf = sorted(round(s["f"] / 1000) for s in pers)
    assert len(pf) == 3 and all(abs(a - b) <= 3 for a, b in zip(pf, [120000, 122500, 125000])), pf
    assert len(nur) >= 2, nur       # beide DC-Spitzen
    assert exzess_bei(fa, da, 120000000) > 15 and exzess_bei(fa, da, 122000000) < 5
    # breite Erhebung (Signal) ist keine Spur
    fr2 = [lo for lo in range(121000000, 122000000, BIN_HZ)]
    d2 = [-50 + (15 if 121480000 <= f <= 121560000 else 0) for f in fr2]
    assert spurs_finden(fr2, d2, BIN_HZ) == []
    print("selftest: 8,33-Raster, Nutzsignal, Alias und Mittenfrequenz ...", flush=True)
    assert kanal_rf(KANAL_ATIS) == 123075000 and kanal_rf(KANAL_NOT) == KANAL_NOT
    assert kanal_rf(123080000) == 123075000 and kanal_rf(123075000) == 123075000
    assert ist_nutzsignal(123075490) and ist_nutzsignal(123080000) and ist_nutzsignal(123075000)
    assert ist_nutzsignal(121500000) and not ist_nutzsignal(120000000) and not ist_nutzsignal(125007000)
    assert not ist_nutzsignal(122500000)
    assert abs(alias(120000000, 122290000) - 122400000) < 1 and abs(alias(125000000, 122290000) - 122600000) < 1
    assert alias(122100000, 122290000) == 122100000
    v, h = mittenfrequenz(pers)
    assert v and abs(v["c"] - 122290000) <= 10000, v      # Mitte der beiden Kanaele, Spuren ausserhalb
    assert any("120,00" in x for x in h), h
    for s in pers:
        if ist_nutzsignal(s["f"]):
            continue
        a = alias(s["f"], v["c"])
        assert min(abs(a - k) for k in ziel_rf()) >= SPUR_MARGE_HZ, (s, a, v)
    # Energie genau auf 121,500 ist Nutzsignal (Kanal selbst) und blockiert die Mitte nicht
    v2, h2 = mittenfrequenz(pers + [{"f": 121500000.0, "ex": 12, "pegel": -38, "breite": 4000}])
    assert v2 is not None and abs(v2["c"] - 122290000) <= 10000, (v2, h2)
    assert any("Nutzsignal" in x and "Notfrequenz" in x for x in h2), h2
    v3, _h3 = mittenfrequenz([{"f": 120000000.0, "ex": 12, "pegel": -38, "breite": 4000}, {"f": 123080000.0 + 1000, "ex": 20, "pegel": -30, "breite": 4000}])
    assert v3 is not None and abs(v3["c"] - 122290000) <= 100000
    # Spur ausserhalb: Alias darf nie auf einem Kanal liegen
    v4, v4_h = mittenfrequenz([{"f": 119100000.0, "ex": 12, "pegel": -38, "breite": 4000}])
    assert v4 is None and "121,500" in v4_h[0], v4_h      # 119,100 + 2,4 MHz = 121,500: Alias auf dem Kanal, unabhaengig von der Mitte
    # ATIS-Dauertraeger bei 123,075 (Pi-Messung, 4,5 kHz neben dem Kanalnamen) zaehlt nicht als Spur
    v5, h5 = mittenfrequenz(pers + [{"f": 123075490.0, "ex": 35, "pegel": -15, "breite": 4000}])
    assert v5 is not None and abs(v5["c"] - 122290000) <= 10000, (v5, h5)
    assert any("Nutzsignal" in x and "ATIS" in x for x in h5), h5
    # nur der Pi-Traeger plus bekannte Spurs: es muss eine Mitte geben (v3 lieferte KEINE)
    v6, h6 = mittenfrequenz([
        {"f": 120000000.0, "ex": 17, "pegel": -33, "breite": 4000},
        {"f": 125000000.0, "ex": 20, "pegel": -30, "breite": 4000},
        {"f": 125007000.0, "ex": 23, "pegel": -27, "breite": 4000},
        {"f": 123075490.0, "ex": 44, "pegel": -10, "breite": 4000},
    ])
    assert v6 is not None, h6
    a125 = alias(125007000.0, v6["c"])
    assert min(abs(a125 - k) for k in ziel_rf()) >= SPUR_MARGE_HZ, (v6, a125)
    # Alias einer Spur auf 123,075 blockiert (nicht das Nutzsignal selbst)
    v7, h7 = mittenfrequenz([{"f": 123075000.0 - RATE_HZ, "ex": 12, "pegel": -38, "breite": 4000}])
    assert v7 is None and "123,075" in h7[0], (v7, h7)
    print("selftest: Statistik, Konfig, CSV ...", flush=True)
    par = {"thr": "-32", "snr": "10", "rate": "2.4", "gain": 40, "serial": None}
    c = config_bauen("12345678", 40, 122290000, (KANAL_NOT, KANAL_ATIS), "/t/x", "/t/x.stats", par)
    assert "centerfreq = 122.290;" in c and "freq = 121.500;" in c and "freq = 123.080;" in c and "live" not in c and c.count("outputs = (") == 2
    assert c.count("(") == c.count(")") and c.count("{") == c.count("}")
    pp = produktiv_parameter('x\n GAIN = 40\nSERIAL = "26102403"\n')
    assert pp["serial"] is None or len(pp["serial"]) == 8
    pp2 = produktiv_parameter('GAIN = 33\nSERIAL = "11112222"\n"    squelch_threshold = -30;"\n"  sample_rate = 2.4;"\n')
    assert pp2["gain"] == 33 and pp2["serial"] == "11112222" and pp2["thr"] == "-30"
    d = tempfile.mkdtemp(prefix="fft-self-")
    try:
        sp = os.path.join(d, "s.txt")
        open(sp, "w").write('# HELP x\nchannel_dbfs_noise_level{freq="121.500",label=""} -47.25\nchannel_dbfs_signal_level{freq="121.500",label=""} -40.5\n'
                            'channel_activity_counter{freq="121.500",label=""} 7\nchannel_dbfs_noise_level{freq="123.080",label="ATIS"} -45\n'
                            'channel_dbfs_noise_level{freq="1.0",label=""} nan\n')
        st = stats_lesen(sp)
        assert st[121500]["noise"] == -47.25 and st[121500]["signal"] == -40.5 and st[121500]["aktiv"] == 7 and st[123080]["noise"] == -45, st
        cp = os.path.join(d, "c.csv")
        open(cp, "w").write("2026-12-05, 09:00:00, 100000, 108000, 2000.00, 10, -50, -51, -50, -49\nmuell\n2026-12-05, 09:00:01, 100000, 108000, 2000.00, 10, -52, -51, nan, -49\n")
        ref, bins = csv_lesen(cp)
        assert ref == 2000 and len(bins) == 4 and len(bins[50 + 0]) == 2, (ref, bins)
        # Bewertung
        kan = {KANAL_NOT: {"noise_mittel": -48, "oeffnungen": 0, "aktiv_s": 0, "signal_mittel": -47}, KANAL_ATIS: {"noise_mittel": -47, "oeffnungen": 1, "aktiv_s": 5.0, "signal_mittel": -30}}
        fen = {"fehler": [], "kanal": kan}
        rf = {KANAL_NOT: {"noise_mittel": -48.5, "oeffnungen": 0, "aktiv_s": 0}, KANAL_ATIS: {"noise_mittel": -47.5, "oeffnungen": 1, "aktiv_s": 2.4}}
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert ja, g
        kan[KANAL_NOT]["noise_mittel"] = -44
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert not ja and any("Rauschen" in x for x in g)
        kan[KANAL_NOT]["noise_mittel"] = -48
        kan[KANAL_NOT]["oeffnungen"] = 9
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert not ja and any("Squelch" in x for x in g)
        kan[KANAL_NOT]["oeffnungen"] = 0
        kan[KANAL_ATIS]["aktiv_s"] = 0.0
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert not ja and any("ATIS" in x for x in g)
        kan[KANAL_ATIS]["aktiv_s"] = 5.0
        kan[KANAL_ATIS]["signal_mittel"] = -40
        kan[KANAL_ATIS]["snr"] = 7.0
        rf[KANAL_ATIS]["signal_mittel"] = -30
        rf[KANAL_ATIS]["snr"] = 17.0
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert not ja and any("SNR" in x or "Pegel" in x for x in g), g
        kan[KANAL_ATIS]["signal_mittel"] = -30
        kan[KANAL_ATIS]["snr"] = 17.0
        kan[KANAL_ATIS]["mod_grad"] = 0.10
        rf[KANAL_ATIS]["mod_grad"] = 0.44
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert not ja and any("Modulationsgrad" in x for x in g), g
        kan[KANAL_ATIS]["mod_grad"] = 0.40
        ja, g, _z = bewerten({"c": 1}, fen, rf, 6, 3)
        assert ja, g
        assert bewerten(None, None, None, 6, 3)[0] is False
        assert scrub_test()
    finally:
        shutil.rmtree(d, ignore_errors=True)

    print("selftest: Prozessfilter (nur die flugfunk.conf der Basis, fremder rtl_airband zaehlt nicht) ...", flush=True)
    pr = tempfile.mkdtemp(prefix="fft-proc-")
    try:
        def _put(pid, args):
            os.makedirs(os.path.join(pr, str(pid)))
            with open(os.path.join(pr, str(pid), "cmdline"), "wb") as fh:
                fh.write(b"\0".join(args) + b"\0")
        eigen = os.path.join(pr, "basis", "flugfunk.conf")
        fremd = os.path.join(pr, "anders", "flugfunk.conf")
        os.makedirs(os.path.dirname(eigen))
        os.makedirs(os.path.dirname(fremd))
        _put(11, [b"/usr/local/bin/rtl_airband", b"-f", b"-c", eigen.encode()])
        _put(22, [b"/usr/local/bin/rtl_airband", b"-f", b"-c", fremd.encode()])
        _put(33, [b"/somewhere/rtl_airband", b"-f"])
        _put(44, [sys.executable.encode(), b"-c", b"import time; time.sleep(600)", b"rtl_airband", eigen.encode()])
        _put(55, [b"sleep", b"600"])
        assert flugfunk_prozesse(pr, conf=eigen) == [11, 44], flugfunk_prozesse(pr, conf=eigen)
        assert flugfunk_prozesse(pr, conf=os.path.dirname(eigen)) == [11, 44]
        assert flugfunk_prozesse(pr, conf=fremd) == [22]
        assert 22 not in flugfunk_prozesse(pr, conf=eigen) and 33 not in flugfunk_prozesse(pr, conf=eigen)
        assert 11 in flugfunk_prozesse(pr) and 22 in flugfunk_prozesse(pr)  # ohne conf: beide flugfunk.conf
    finally:
        shutil.rmtree(pr, ignore_errors=True)

    print("selftest: Gesamtablauf mit Attrappen (Pause, Spektrum, Fenster, Aufraeumen) ...", flush=True)
    d = tempfile.mkdtemp(prefix="fft-self-")
    sim = None
    fremd_proc = None
    fremd_sleep_proc = None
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
        for n, t in (("rtl_power", FAKE_POWER), ("rtl_airband", FAKE_AIRBAND)):
            pf = os.path.join(binv, n)
            open(pf, "w").write(t)
            os.chmod(pf, 0o755)
        open(os.path.join(d, "sim.py"), "w").write(SIM)

        def ffproc():
            return flugfunk_prozesse(conf=os.path.join(basis, "flugfunk.conf"))

        def start_sim(sek=90):
            return subprocess.Popen([sys.executable, os.path.join(d, "sim.py"), basis, str(sek)])

        def lauf(*a, **k):
            kw = dict(sysroot=os.path.join(d, "sys"), tmp_wurzel=tmpw)
            kw.update(k)
            return ablauf(*a, **kw)

        # Fremder Prozess namens rtl_airband, parallel zum Selftest (wie ein echter Empfaenger auf dem Pi).
        # 1) Kopie von sleep, nur der Name rtl_airband. 2) gleicher Aufruf wie der Flugfunk (-f -c .../flugfunk.conf),
        #    aber eine andere Konfigdatei (genau der Fall, der auf dem Pi den alten Selftest stoerte).
        fremd_dir = os.path.join(d, "fremd")
        os.makedirs(os.path.join(fremd_dir, "cfg"))
        fremd_conf = os.path.join(fremd_dir, "cfg", "flugfunk.conf")
        open(fremd_conf, "w").write("# fremd, nicht die Test-Basis\n")
        src_sleep = shutil.which("sleep") or "/usr/bin/sleep"
        fremd_sleep = os.path.join(fremd_dir, "rtl_airband")
        shutil.copy2(src_sleep, fremd_sleep)
        os.chmod(fremd_sleep, 0o755)
        fremd_wrap = os.path.join(fremd_dir, "bin")
        os.makedirs(fremd_wrap)
        fremd_bin = os.path.join(fremd_wrap, "rtl_airband")
        with open(fremd_bin, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n%s 600\n" % src_sleep)  # kein exec: argv (-f -c konfig) und Name bleiben erhalten
        os.chmod(fremd_bin, 0o755)
        fremd_proc = subprocess.Popen(
            [fremd_bin, "-f", "-c", fremd_conf],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        fremd_sleep_proc = subprocess.Popen(
            [fremd_sleep, "600"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        time.sleep(0.2)
        assert fremd_proc.poll() is None, "fremder rtl_airband (mit flugfunk.conf) ist nicht gelaufen"
        assert fremd_sleep_proc.poll() is None, "fremder rtl_airband (sleep-Kopie) ist nicht gelaufen"
        assert fremd_proc.pid not in ffproc() and fremd_sleep_proc.pid not in ffproc(), "fremder rtl_airband darf nicht als Flugfunk der Test-Basis zaehlen"
        assert fremd_proc.pid in flugfunk_prozesse(conf=fremd_conf), "Filter muss den fremden Prozess ueber seine eigene Konfig finden"

        sim = start_sim()
        t = time.time()
        while not ffproc() and time.time() - t < 10:
            time.sleep(0.2)
        assert ffproc(), "Attrappe startet nicht"
        assert fremd_proc.poll() is None and fremd_sleep_proc.poll() is None
        assert fremd_proc.pid not in ffproc() and fremd_sleep_proc.pid not in ffproc()
        # Hash-Guard: falscher Stand ohne ohne_hash -> Stop, nichts geschrieben
        puffer = io.StringIO()
        with contextlib.redirect_stdout(puffer):
            rc = lauf(_args(), basis, binv, ohne_hash=False)
        assert rc == 3 and "ABWEICHUNG" in puffer.getvalue() and not os.path.exists(os.path.join(basis, PAUSE_NAME))
        # dry-run
        puffer = io.StringIO()
        with contextlib.redirect_stdout(puffer):
            rc = lauf(_args(dry_run=True), basis, binv, ohne_hash=True)
        assert rc == 0 and "DRY-RUN" in puffer.getvalue() and not os.path.exists(os.path.join(basis, PAUSE_NAME)) and ffproc()
        # ohne Haken: Stop ohne Wirkung
        ff0 = open(os.path.join(basis, "flugfunk.py")).read()
        open(os.path.join(basis, "flugfunk.py"), "w").write("GAIN = 40\n")
        puffer = io.StringIO()
        with contextlib.redirect_stdout(puffer):
            rc = lauf(_args(), basis, binv, ohne_hash=True)
        assert rc == 3 and "FEHLT" in puffer.getvalue() and ffproc() and not os.path.exists(os.path.join(basis, PAUSE_NAME))
        open(os.path.join(basis, "flugfunk.py"), "w").write(ff0)
        # voller Lauf
        puffer = io.StringIO()
        with contextlib.redirect_stdout(puffer):
            rc = lauf(_args(), basis, binv, ohne_hash=True)
        out = puffer.getvalue()
        assert rc == 0, out
        assert "EMPFEHLUNG: JA" in out and "122,290 MHz" in out, out
        assert "120,000" in out and "125,000" in out and "12345678" not in out, out
        assert "Nutzsignal" in out and "123,075" in out, out
        assert "keine Mittenfrequenz" not in out
        assert "unbeobachtet" in out
        assert "Modulationsgrad" in out or "ATIS-Modulationsgrad" in out
        assert not os.path.exists(os.path.join(basis, PAUSE_NAME)), "Pausendatei blieb"
        assert ffproc(), "Flugfunk-Attrappe lief nicht wieder"
        assert not [x for x in os.listdir(basis) if "tmp-" in x]
        assert not [x for x in os.listdir(tmpw) if x.startswith("ffenster-")], "Temp blieb im Testordner"
        assert not KINDER
        assert fremd_proc.poll() is None and fremd_sleep_proc.poll() is None, "fremder rtl_airband wurde beendet"
        # Abbruch mitten im Fenstertest (wie Ctrl-C)
        def haken(ph):
            if ph == "demod:fenster":
                raise KeyboardInterrupt()
        TESTHOOK = haken
        puffer = io.StringIO()
        with contextlib.redirect_stdout(puffer):
            rc = lauf(_args(), basis, binv, ohne_hash=True)
        TESTHOOK = None
        out = puffer.getvalue()
        assert rc == 130 and "ABBRUCH" in out and "Flugfunk empfaengt wieder" in out, out
        assert not os.path.exists(os.path.join(basis, PAUSE_NAME)) and ffproc() and not KINDER
        assert not [x for x in os.listdir(tmpw) if x.startswith("ffenster-")]
        assert fremd_proc.poll() is None and fremd_sleep_proc.poll() is None, "fremder rtl_airband wurde beendet"
        # Haken ohne Wirkung (Attrappe gestoppt, Prozess laeuft weiter): keine Beendigung durch das Skript
        sim.terminate()
        sim.wait()
        sim = None
        for pid in ffproc():
            os.kill(pid, signal.SIGTERM)
        t = time.time()
        while ffproc() and time.time() - t < 5:
            time.sleep(0.2)
        # Fremde Pausendatei blockiert
        atomar_schreiben(os.path.join(basis, PAUSE_NAME), {"bis": time.time() + 100, "von": "anderer", "id": "fremd"})
        puffer = io.StringIO()
        with contextlib.redirect_stdout(puffer):
            rc = lauf(_args(), basis, binv, ohne_hash=True)
        assert rc == 3 and "anderen Aufrufers" in puffer.getvalue()
        assert json_lesen(os.path.join(basis, PAUSE_NAME))["id"] == "fremd"
        os.unlink(os.path.join(basis, PAUSE_NAME))
        # Pause stirbt mit dem Skript (kill -9): Datei laeuft von selbst ab, Flugfunk laeuft weiter
        sim = start_sim(30)
        t = time.time()
        while not ffproc() and time.time() - t < 5:
            time.sleep(0.2)
        pz = Pause(basis, 600, ttl=1.5, beat=0.5)
        pz.start()
        t = time.time()
        while ffproc() and time.time() - t < 5:
            time.sleep(0.2)
        assert not ffproc(), "Pause wirkt nicht"
        pz.ende.set()
        pz.aktiv = False        # Heartbeat tot, Datei bleibt (wie kill -9)
        t = time.time()
        while not ffproc() and time.time() - t < 8:
            time.sleep(0.2)
        assert ffproc(), "Flugfunk lief nach Ablauf der Pause nicht von selbst weiter"
        os.unlink(os.path.join(basis, PAUSE_NAME))
        # Obergrenze: Datei wird nach dem Deckel nicht mehr verlaengert
        pz = Pause(basis, 1.0, ttl=1.0, beat=0.3)
        pz.start()
        time.sleep(3.0)
        assert float(json_lesen(os.path.join(basis, PAUSE_NAME))["bis"]) < time.time(), "Deckel greift nicht"
        pz.stop()
        assert not os.path.exists(os.path.join(basis, PAUSE_NAME))
        assert fremd_proc.poll() is None and fremd_sleep_proc.poll() is None, "fremder rtl_airband muss den ganzen Selftest ueberleben"
    finally:
        TESTHOOK = None
        kinder_beenden()
        try:
            for pid in ffproc():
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
        for pr in (fremd_proc, fremd_sleep_proc):
            if pr is not None and pr.poll() is None:
                try:
                    os.killpg(os.getpgid(pr.pid), signal.SIGTERM)
                except Exception:
                    try:
                        pr.terminate()
                    except Exception:
                        pass
        time.sleep(0.5)
        shutil.rmtree(d, ignore_errors=True)
    print("selftest: ok", flush=True)
    return 0


def scrub_test():
    SCRUB.add("98765432")
    puffer = []
    import io
    import contextlib
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        p("Stick 98765432 sichtbar?")
    SCRUB.discard("98765432")
    return "98765432" not in b.getvalue() and "***" in b.getvalue()


# ---------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Flugfunk-Fenster-Test v4: 121,500 + 123,080 (Soll 123,075) in einem Fenster (aendert nichts dauerhaft)")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true", dest="dry_run")
    ap.add_argument("--basis")
    ap.add_argument("--spektrum-s", type=int, default=20, dest="spektrum_s")
    ap.add_argument("--demod-s", type=int, default=90, dest="demod_s")
    ap.add_argument("--referenz-s", type=int, default=30, dest="referenz_s")
    ap.add_argument("--max-min", type=int, default=MAX_RUNTIME_MIN, dest="max_min")
    ap.add_argument("--werkzeug-dir", dest="werkzeug_dir", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.selftest:
        try:
            return selftest()
        except AssertionError as exc:
            import traceback
            traceback.print_exc()
            print("selftest: FEHLER", exc, flush=True)
            return 1
    args.spektrum_s = max(10, min(60, args.spektrum_s))
    args.demod_s = max(60, min(180, args.demod_s))
    args.referenz_s = 0 if args.referenz_s <= 0 else max(15, min(60, args.referenz_s))
    args.max_min = max(5, min(20, args.max_min))
    args.frei_s, args.wieder_s, args.anlauf_s, args.takt = WARTE_FREI_S, WIEDER_S, 8.0, 1.0
    basis = basis_finden(args.basis)
    if not basis:
        print("STOP: Basisordner mit flugfunk.py und prepper_sdr.py nicht gefunden (--basis DIR). Nichts veraendert.")
        return 3
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, signal_handler)
        except Exception:
            pass
    return ablauf(args, basis, args.werkzeug_dir)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
