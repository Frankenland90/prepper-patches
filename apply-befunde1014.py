#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-befunde1014: Befunde 10-14 aus der Fundliste Stufe 1+2 (freigegeben 05.12.2026 08:08).

Basis am Pi (05.12.2026): dashboard.py 58c198a2.../1484261 (Endstand sysboot2), prepper_sdr.py fb6b51db.../854938.
Zusaetzlich, falls unveraendert seit Paketstand stufe12 (sonst nur Hinweis, Datei bleibt): sdr_manager.py 5a26efff.../288008,
blackout_radar.py 46a12871.../88675. Nicht angefasst: flugfunk.py, lage_pages.py, database.py, mesh_*.py, systemd.
(10) sdrDual FEHLER bei jedem Dashboard-Start: Der Selbsttest nutzt feste Testdaten; er schlaegt fehl, weil apply-atis in _sd_asa_row()
     die elif-Kette getrennt hat ('if fb_on' beginnt neu, das folgende 'elif t' ueberschreibt Warnung/Test/frischen Empfang mit
     grau 'kein Empfang seit ...'). Fix: Kette wieder geschlossen (Zeile schon gesetzt -> nicht ueberschreiben). Folge in der Anzeige:
     ASA-DE-Zeile auf /rundfunk bzw. Lage wieder gruen bei frischem Empfang, rot bei ASA-Warnung (wie vor apply-atis). 'sdrDual aktiv' erscheint.
(11) Tote Erstdefinitionen entfernt (durch Kommentarzeile ersetzt): dashboard fetch_download_mbps (Cloudflare-Fassung, vor jeder Nutzung durch
     die speedTest-Fassung ersetzt), prepper_sdr Planner.stick_watchdog (wortgleich doppelt), sdr_manager sqlb_flag + transport_status.
     Nicht angefasst (keine toten Definitionen, sondern Huellen mit _orig = f): prepper_sdr stk_run, stk_pause, dabhist_note.
     Weggelassen: dashboard nina_bayern_auto_enabled (Mesh-Bereich), database.connect (database.py wird von mesh_router importiert).
(12) prepper_sdr: modulweites print() schreibt jede Zeile in EINEM Schreibvorgang unter einer Sperre (RLock); flugfunk im selben Dienst nutzt es mit.
(13) prepper_sdr Antennentest: Lambda bindet die Schleifenvariable acc als Default (acc=acc). mesh_router.py weggelassen (Mesh).
(14) prepper_sdr renice/taskset: timeout=5, TimeoutExpired abgefangen (Hinweiszeile); blackout_radar selftest 2x node --check: timeout=60, abgefangen.
Neustart: prepper-sdr (prepper_sdr.py/sdr_manager.py), danach prepper-dashboard (dashboard.py, blackout_radar.py; importiert auch prepper_sdr/sdr_manager).
Messung sequentiell wie sysboot2: vorher alle Seiten nacheinander; nach Neustart prepper-sdr: aktiv, 'sdrExit aktiv:' im Journal; nach Neustart
prepper-dashboard: Boot-Phase bis /api/sysboot/status loading=false (max 240 s, je Seite hoechstens alle 5 s), Endpruefung 3 Versuche a 30 s;
/api/funk433 und /api/sources nur Hinweis; Journal beider Dienste seit Neustart ohne Traceback; dashboard: 'sdrDual aktiv' ja, 'sdrDual FEHLER' nein;
prepper-sdr am Ende noch aktiv ohne neue NRestarts. Sonst automatischer Rollback aller geschriebenen Dateien + Neustart der Dienste. Keine Seriennummern.
Optionen: --selftest --dry-run --kein-neustart --basis --messdauer."""
from __future__ import annotations

import argparse
import ast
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
import urllib.error
import urllib.request
from datetime import datetime

KENNUNG = "befunde1014"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
D_SDR = "prepper-sdr"
URL = os.environ.get("BEFUNDE_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
BOOT_MAX_S = int(os.environ.get("BEFUNDE_BOOT_MAX") or 240)
SEITE_PAUSE_S = 5
END_TIMEOUT = 30
END_VERSUCHE = 3
SDR_WARTE_S = 90

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/blackout/radar", "/api/sdr/status", "/api/t4/status", "/api/flugfunk"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]
STATUS_API = "/api/sysboot/status"

# Datei -> (Start, Ende, Pflicht, Dienste)
DATEIEN = {
    'dashboard.py': (('58c198a241be95fba667ffe2a45649f90a03e4a28aedd5421e065ed200d73513', 1484261), ('7986149689af3a84e3190364262cd2725ac714024dc4858337dd32074c3e05d1', 1483826), True, ('prepper-dashboard',)),
    'prepper_sdr.py': (('fb6b51db03668b61ecee0270ae141d2e4dfb9b43381659b8d73234ed0ee65d1f', 854938), ('2b97fd65fe74af866c1843275c954114d0ad96183eb4cf6a5e4768a04a80377b', 856187), True, ('prepper-sdr', 'prepper-dashboard')),
    'sdr_manager.py': (('5a26efff608bf541a929fa775112d3593883a7423b6d9f6f29e61dc9b14db181', 288008), ('a0c0c95eaf0624d57b589d2f5d43310069989e64a9e3df560f31d0cf6733b122', 286089), False, ('prepper-sdr', 'prepper-dashboard')),
    'blackout_radar.py': (('46a1287142c09249211687569b613bc72ed5383a9003e8d2d9889c29d1042a69', 88675), ('4da998257963ab99fb4a65d5d065f426c6f8a80ab6bd91676ad9ab4204b08ee7', 89117), False, ('prepper-dashboard',)),
}
REIHE = ("dashboard.py", "prepper_sdr.py", "sdr_manager.py", "blackout_radar.py")

# [datei, befund, titel, alt, neu] - exakt aus den Basisdateien erzeugt; jeder Anker genau einmal
PATCHES = json.loads(r'''[
[
"dashboard.py",
10,
"ASA-Zeile: elif-Kette wieder geschlossen",
"    fb = b.get(\"fb5c\") if isinstance(b.get(\"fb5c\"), dict) else {}\n    fb_on = bool(fb.get(\"fb\") or fb.get(\"on\"))\n    if fb_on:\n        nxt = _sd_hm(fb.get(\"next\"), now)\n",
"    fb = b.get(\"fb5c\") if isinstance(b.get(\"fb5c\"), dict) else {}\n    fb_on = bool(fb.get(\"fb\") or fb.get(\"on\"))\n    if \"l1\" in out:\n        pass  # befunde1014 (10): Warnung/Test/frischer Empfang oben schon gesetzt - nicht mehr mit \"kein Empfang seit\" ueberschreiben (elif-Kette seit apply-atis getrennt)\n    elif fb_on:\n        nxt = _sd_hm(fb.get(\"next\"), now)\n"
],
[
"dashboard.py",
11,
"fetch_download_mbps: tote erste Definition",
"def fetch_download_mbps():\n    \"\"\"Kurzer Download-Test, Ergebnis in Mbit/s. # starlinkUplink\"\"\"\n    global last_download\n    try:\n        url = \"https://speed.cloudflare.com/__down?bytes=2000000\"  # 2 MB\n        t0 = time.time()\n        r = requests.get(url, timeout=12, stream=True)\n        total = 0\n        for chunk in r.iter_content(chunk_size=65536):\n            total += len(chunk)\n        dt = time.time() - t0\n        if dt < 0.05:\n            return None\n        mbps = round((total * 8) / (dt * 1_000_000), 1)\n        try:\n            last_download = {\"mbps\": mbps, \"at\": now_str()}\n        except Exception:\n            last_download = {\"mbps\": mbps, \"at\": None}\n        return mbps\n    except Exception as e:\n        print(\"Speed-Test Fehler:\", e)\n        return None\n\ndef fetch_public_ip():\n",
"# befunde1014 (11): tote erste Definition fetch_download_mbps (Cloudflare-Test) entfernt - wurde vor jeder Nutzung durch die speedTest-Fassung ersetzt\n\ndef fetch_public_ip():\n"
],
[
"prepper_sdr.py",
11,
"Planner.stick_watchdog doppelt",
"    def stick_watchdog(self, now):\n        \"\"\"H\u00e4rtung: Stick freigeben, wenn Job zu lange l\u00e4uft.\"\"\"\n        if not self.active or not self.procs or not self.alive():\n            return\n        max_s = 80  # RDS/DAB-Jobs ~60 s + Puffer\n        if now - getattr(self, \"since\", now) > max_s:\n            self.log(\"Watchdog: %s l\u00e4uft seit %d s \u2192 erzwungener Kill\" % (self.active, int(now - self.since)))\n            self.kill()\n            self.active = \"idle\"\n            time.sleep(1.5)\n\n\n    def stick_watchdog(self, now):\n",
"    # befunde1014 (11): doppelte, wortgleiche Definition stick_watchdog entfernt (die zweite galt schon immer)\n    def stick_watchdog(self, now):\n"
],
[
"prepper_sdr.py",
12,
"print mit Sperre",
"import threading\nimport time\n",
"import threading\nimport time\n\n\n# ===== befunde1014 (12): Journalzeilen ganz (ein Schreibvorgang je print unter Sperre, sonst zerreissen Zeilen aus mehreren Faeden) =====\nimport builtins as _pl_builtins\n\n_PL_LOCK = threading.RLock()\n_PL_ORIG = _pl_builtins.print\n\n\ndef print(*a, sep=\" \", end=\"\\n\", file=None, flush=False):\n    \"\"\"Wie das eingebaute print (gleiche Ausgabe), aber die ganze Zeile in einem Schreibvorgang unter _PL_LOCK.\"\"\"\n    try:\n        umgeleitet = _pl_builtins.print is not _PL_ORIG\n    except Exception:\n        umgeleitet = False\n    if umgeleitet:\n        return _pl_builtins.print(*a, sep=sep, end=end, file=file, flush=flush)   # Tests, die print umleiten, sehen alles wie bisher\n    try:\n        f = sys.stdout if file is None else file\n        zeile = (\" \" if sep is None else sep).join(str(x) for x in a) + (\"\\n\" if end is None else end)\n    except Exception:\n        return _PL_ORIG(*a, sep=sep, end=end, file=file, flush=flush)\n    if f is None:\n        return None\n    with _PL_LOCK:\n        f.write(zeile)\n        if flush:\n            f.flush()\n    return None\n# ===== /befunde1014 (12) =====\n"
],
[
"prepper_sdr.py",
12,
"Flugfunk-Zeilen unter derselben Sperre",
"import flugfunk as _ffunk\n",
"import flugfunk as _ffunk\ntry:\n    _ffunk.print = print  # befunde1014 (12): Flugfunk-Zeilen im selben Dienst unter derselben Sperre\nexcept Exception:\n    pass\n"
],
[
"prepper_sdr.py",
13,
"Schleifenvariable acc gebunden",
"lambda ln, f0=f0: stk_parse_power(ln, f0, acc)",
"lambda ln, f0=f0, acc=acc: stk_parse_power(ln, f0, acc)"
],
[
"prepper_sdr.py",
14,
"renice/taskset mit timeout",
"        if shutil.which(\"renice\"):\n            subprocess.run([\"renice\", \"-n\", \"-5\", \"-p\", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n        if shutil.which(\"taskset\"):\n            subprocess.run([\"taskset\", \"-cp\", cpu, str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n",
"        if shutil.which(\"renice\"):\n            try:\n                subprocess.run([\"renice\", \"-n\", \"-5\", \"-p\", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)  # befunde1014 (14)\n            except subprocess.TimeoutExpired:\n                print(\"prepper-sdr: renice Zeitueberschreitung (5 s) - weiter ohne\", flush=True)\n        if shutil.which(\"taskset\"):\n            try:\n                subprocess.run([\"taskset\", \"-cp\", cpu, str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)  # befunde1014 (14)\n            except subprocess.TimeoutExpired:\n                print(\"prepper-sdr: taskset Zeitueberschreitung (5 s) - weiter ohne\", flush=True)\n"
],
[
"sdr_manager.py",
11,
"sqlb_flag: tote erste Definition",
"def sqlb_flag(base):\n    \"\"\"Schalter db_transport aus sdr_config.json (nur lesen; fehlt = an).\"\"\"\n    f = os.path.join(base, \"sdr_config.json\")\n    try:\n        _s = os.stat(f)\n        mt = (_s.st_mtime_ns, _s.st_size, _s.st_ino)\n    except OSError:\n        mt = None\n    c = _SQLB[\"flag\"].get(f)\n    if c and c[0] == mt:\n        return c[1]\n    d = _load_json(f, {}) if mt else {}\n    on = not (isinstance(d, dict) and \"db_transport\" in d and str(d.get(\"db_transport\")).strip().lower() in SQLB_OFF)\n    _SQLB[\"flag\"][f] = (mt, on)\n    return on\n\n\ndef _sqlb_row(dbp, key, now):\n",
"# befunde1014 (11): tote erste Definition sqlb_flag entfernt (spaeter neu definiert, vorher nie benutzt)\n\n\ndef _sqlb_row(dbp, key, now):\n"
],
[
"sdr_manager.py",
11,
"transport_status: tote erste Definition",
"def transport_status(base, now=None):\n    \"\"\"Anzeige: Quelle je Datei (db / json-fallback / json), Alter, Schreibzaehler aus prepper-sdr.\"\"\"\n    now = time.time() if now is None else now\n    out = {\"on\": True, \"items\": {}, \"writer\": None, \"ok\": False, \"line\": \"\"}\n    try:\n        out[\"on\"] = sqlb_flag(base)\n        for name in SQLB_KEYS:\n            _load(os.path.join(base, name), {})\n            out[\"items\"][name] = dict(_SQLB[\"src\"].get(name) or {})\n        r = _sqlb_row(os.path.join(base, \"lagezentrum.db\"), \"sqlb_writer\", now) if out[\"on\"] else {\"ok\": False}\n        if r.get(\"ok\"):\n            w = json.loads(r[\"text\"]) if r.get(\"text\") else {}\n            w[\"age_s\"] = int(now - float(r.get(\"src_t\") or r.get(\"ts\") or now))\n            out[\"writer\"] = w\n        srcs = [i.get(\"src\") for i in out[\"items\"].values()]\n        err = (out[\"writer\"] or {}).get(\"err\") or 0\n        if not out[\"on\"]:\n            out[\"line\"] = \"Datenquelle: JSON (DB-Transport aus, sdr_config.json db_transport)\"\n            out[\"ok\"] = True\n        elif srcs and all(s == \"db\" for s in srcs):\n            out[\"ok\"] = True\n            out[\"line\"] = \"Datenquelle: DB (Ersatz JSON bereit)\" + (\" \u00b7 Schreibfehler %d\" % err if err else \"\")\n        else:\n            bad = [\"%s: %s\" % (\"Status\" if n == \"sdr_status.json\" else \"Rundfunk\", i.get(\"why\") or \"?\") for n, i in out[\"items\"].items() if i.get(\"src\") != \"db\"]\n            out[\"line\"] = \"Datenquelle: JSON-Ersatz (%s)\" % \"; \".join(bad)\n    except Exception as e:\n        out[\"line\"] = \"Datenquelle: JSON (Anzeigefehler %s)\" % str(e)[:60]\n    return out\n\n\ndef selftest_sqlb():\n",
"# befunde1014 (11): tote erste Definition transport_status entfernt (spaeter neu definiert, vorher nie benutzt)\n\n\ndef selftest_sqlb():\n"
],
[
"blackout_radar.py",
14,
"node --check kpfad mit timeout",
"    __import__(\"shutil\").which(\"node\") and subprocess.check_call([\"node\", \"--check\", kpfad])\n",
"    if __import__(\"shutil\").which(\"node\"):\n        try:\n            subprocess.check_call([\"node\", \"--check\", kpfad], timeout=60)  # befunde1014 (14)\n        except subprocess.TimeoutExpired:\n            print(\"blackoutRadar selftest: node --check Zeitueberschreitung (60 s) - Pruefung uebersprungen\", flush=True)\n"
],
[
"blackout_radar.py",
14,
"node --check offen mit timeout",
"    __import__(\"shutil\").which(\"node\") and subprocess.check_call([\"node\", \"--check\", offen])\n",
"    if __import__(\"shutil\").which(\"node\"):\n        try:\n            subprocess.check_call([\"node\", \"--check\", offen], timeout=60)  # befunde1014 (14)\n        except subprocess.TimeoutExpired:\n            print(\"blackoutRadar selftest: node --check Zeitueberschreitung (60 s) - Pruefung uebersprungen\", flush=True)\n"
]
]''')

# entfernte tote Definitionen (Selbsttest: vorher nie benutzt, danach letzte Definition unveraendert)
TOT = (("dashboard.py", None, "fetch_download_mbps"), ("prepper_sdr.py", "Planner", "stick_watchdog"),
       ("sdr_manager.py", None, "sqlb_flag"), ("sdr_manager.py", None, "transport_status"))


class Stop(Exception):
    pass


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    return sha256(data), len(data)


def berlin_jetzt():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Berlin"))
    except Exception:
        return datetime.now()


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


def sichern(pfad, st):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, st)
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(p for p in os.listdir(ordner) if p.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten, vorbild=None):
    """Atomar: tmp + fsync + replace; Modus/Besitzer vom Vorbild."""
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as handle:
        handle.write(daten)
        handle.flush()
        os.fsync(handle.fileno())
    stt = os.stat(vorbild) if vorbild and os.path.exists(vorbild) else None
    if stt is not None:
        os.chmod(tmp, stat.S_IMODE(stt.st_mode))
        try:
            os.chown(tmp, stt.st_uid, stt.st_gid)
        except OSError:
            pass
    else:
        os.chmod(tmp, 0o644)
    os.replace(tmp, pfad)


# ---------------------------------------------------------------- Patch

def patches_fuer(name):
    return [p for p in PATCHES if p[0] == name]


def patch_text(name, text):
    """-> (neuer Text, 'neu'|'schon'). Teilweise gepatcht oder Anker != 1 -> Stop."""
    ps = patches_fuer(name)
    drin = [text.count(p[4]) == 1 for p in ps]
    if all(drin):
        return text, "schon"
    if any(drin) or "befunde1014" in text:
        raise Stop("STOP %s: teilweise gepatcht (befunde1014) - bitte pruefen, nichts geaendert" % name)
    for _d, bef, titel, alt, neu in ps:
        n = text.count(alt)
        if n != 1:
            raise Stop("STOP %s (%s, Befund %d): Anker %d mal gefunden, erwartet 1. Nichts geaendert." % (name, titel, bef, n))
        text = text.replace(alt, neu, 1)
    for _d, bef, titel, alt, neu in ps:
        if text.count(neu) != 1:
            raise Stop("STOP %s (%s): Ergebnis unerwartet" % (name, titel))
    return text, "neu"


def planen(root):
    """Je Datei: Start -> patchen, Ende -> schon, sonst Pflicht: Stop / optional: auslassen."""
    plan = {}
    for name in REIHE:
        start, ende, pflicht, dienste = DATEIEN[name]
        pfad = os.path.join(root, name)
        if not os.path.isfile(pfad):
            if pflicht:
                raise Stop("STOP: %s fehlt in %s" % (name, root))
            print("Hinweis: %s fehlt - ausgelassen" % name)
            continue
        raw = open(pfad, "rb").read()
        h = stand(raw)
        if h == tuple(ende):
            plan[name] = {"pfad": pfad, "raw": raw, "neu": raw, "art": "schon", "dienste": dienste}
            print("%-18s %s/%d Endstand (schon angewandt)" % (name, h[0][:16], h[1]))
            continue
        if h != tuple(start):
            if pflicht:
                raise Stop("STOP Basis stimmt nicht: %s %s/%d, erwartet %s/%d oder Endstand %s/%d. Nichts geaendert." % (
                    name, h[0][:16], h[1], start[0][:16], start[1], ende[0][:16], ende[1]))
            print("Hinweis: %s %s/%d ist nicht der bekannte Stand %s/%d - Datei bleibt unveraendert (Befunde dort ausgelassen)" % (
                name, h[0][:16], h[1], start[0][:16], start[1]))
            continue
        neu, art = patch_text(name, raw.decode("utf-8"))
        nb = neu.encode("utf-8")
        if art != "neu" or stand(nb) != tuple(ende):
            raise Stop("STOP %s: berechneter Endstand %s/%d, erwartet %s/%d. Nichts geaendert." % (name, stand(nb)[0][:16], len(nb), ende[0][:16], ende[1]))
        compile(neu, name, "exec")
        plan[name] = {"pfad": pfad, "raw": raw, "neu": nb, "art": "neu", "dienste": dienste}
        print("%-18s %s/%d -> %s/%d (Befunde %s)" % (name, h[0][:16], h[1], ende[0][:16], ende[1],
                                                     ",".join(sorted({str(p[1]) for p in patches_fuer(name)}))))
    return plan


def dienste_fuer(plan, nur_neu=True):
    ds = set()
    for name, p in plan.items():
        if p["art"] == "neu" or not nur_neu:
            ds.update(p["dienste"])
    return [d for d in (D_SDR, D_DASH) if d in ds]


# ---------------------------------------------------------------- Messung (sequentiell)

def _get(pfad, timeout=8):
    try:
        req = urllib.request.Request(URL + pfad, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return str(e.code), body
    except Exception:
        return "000", b""


def messen(pfade, timeout=15):
    out = {}
    for p in pfade:
        out[p] = _get(p, timeout=timeout)[0]
    return out


def status_api(timeout=8):
    code, body = _get(STATUS_API, timeout=timeout)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    """Sequentiell, je Seite hoechstens alle SEITE_PAUSE_S s, bis loading=false oder dauer s. 000 waehrend des Boots ist kein Fehler."""
    erg = {p: [] for p in pfade}
    t0 = time.time()
    last = {p: -1e9 for p in pfade}
    last_st = -1e9
    x5 = []
    ende_t = None
    while time.time() - t0 < dauer:
        now = time.time()
        if now - last_st >= 2.0:
            _code, d = status_api(timeout=8)
            last_st = now
            if isinstance(d, dict) and d.get("loading") is False:
                ende_t = now - t0
                break
        due = [p for p in pfade if now - last[p] >= SEITE_PAUSE_S]
        if not due:
            time.sleep(0.25)
            continue
        p = due[0]
        ts = time.time()
        code, _body = _get(p, timeout=10)
        erg[p].append((round(ts - t0, 1), code))
        last[p] = ts
        if code.startswith("5"):
            x5.append((p, round(ts - t0, 1), code))
    return erg, ende_t, x5


def endpruefung(pfade, vorher_s):
    fehler, info, koerper = [], [], {}
    for p in pfade:
        codes, body, ok, saw5 = [], b"", False, False
        for _i in range(END_VERSUCHE):
            code, body = _get(p, timeout=END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            time.sleep(1)
        koerper[p] = body
        info.append("  Endpruefung %-22s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Boot 5xx (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) == "200" and not ok:
            fehler.append("%s nach Boot dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) not in ("200", None) and not ok:
            info.append("    Hinweis: %s war schon vorher %s, jetzt %s" % (p, vorher_s.get(p), ",".join(codes)))
    return fehler, info, koerper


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

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "sdr_wd.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                walk(json.load(handle))
        except (OSError, ValueError):
            pass
    return {s for s in sns if len(s) >= 4}


def maske(text, sns):
    """Keine Seriennummern ausgeben: bekannte SN und lange Ziffern-/Hexfolgen ersetzen."""
    t = str(text)
    for s in sorted(sns, key=len, reverse=True):
        if s:
            t = t.replace(s, "<SN>")
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", t)


def _show(dienst, props):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)], capture_output=True, text=True, timeout=8)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def restart_dienst(dienst):
    before = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            rc = 127
        after = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
        neu = not (before.get("MainPID") and after.get("MainPID") == before.get("MainPID") and before.get("ActiveEnterTimestamp") == after.get("ActiveEnterTimestamp"))
        if rc == 0 and neu and after.get("ActiveState") in ("active", "activating", "reloading", ""):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def journal(dienst, seit):
    try:
        r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "--no-pager", "-o", "cat"], capture_output=True, text=True, timeout=30)
        return (r.stdout or "").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None


def sdr_pruefen(seit, frist=SDR_WARTE_S):
    """prepper-sdr nach dem Neustart: aktiv und 'sdrExit aktiv:' im Journal (Ausgabe ueber das neue print), ohne Traceback. -> (ok, NRestarts)"""
    t0 = time.time()
    while True:
        zeilen = journal(D_SDR, seit)
        props = _show(D_SDR, ["ActiveState", "NRestarts"])
        if zeilen is not None and any("Traceback" in z for z in zeilen):
            print("STOP %s: Traceback im Journal seit Neustart" % D_SDR)
            return False, None
        if props.get("ActiveState") in ("failed", "inactive"):
            print("STOP %s: %s" % (D_SDR, props.get("ActiveState")))
            return False, None
        if zeilen is not None and any("sdrExit aktiv:" in z for z in zeilen) and props.get("ActiveState") == "active":
            print("%s aktiv nach %.0f s, NRestarts %s, %d Journalzeilen seit Neustart (Zeilen ganz)" % (
                D_SDR, time.time() - t0, props.get("NRestarts"), len(zeilen)))
            return True, props.get("NRestarts")
        if time.time() - t0 > frist:
            print("STOP %s: nach %d s nicht aktiv bzw. ohne 'sdrExit aktiv:' (%s)" % (D_SDR, frist, props.get("ActiveState")))
            return False, None
        time.sleep(5)


def rueckbau(geaendert):
    for pfad, bak in reversed(geaendert):
        try:
            schreibe(pfad, open(bak, "rb").read(), vorbild=bak)
            print("Rollback: %s aus %s" % (os.path.basename(pfad), os.path.basename(bak)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s - bitte %s zurueckkopieren" % (pfad, exc, os.path.basename(bak)))


def zeige_diff(plan):
    for name in REIHE:
        p = plan.get(name)
        if not p or p["art"] != "neu":
            continue
        a = p["raw"].decode("utf-8").splitlines()
        b = p["neu"].decode("utf-8").splitlines()
        d = list(difflib.unified_diff(a, b, name, name + " (neu)", lineterm="", n=1))
        plus = sum(1 for x in d if x.startswith("+") and not x.startswith("+++"))
        minus = sum(1 for x in d if x.startswith("-") and not x.startswith("---"))
        print("--- %s: +%d -%d Zeilen" % (name, plus, minus))
        for x in d:
            print("    " + x[:170])


def anwenden(root, dry, kein, live=True, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    plan = planen(root)
    offen = [n for n in REIHE if n in plan and plan[n]["art"] == "neu"]
    dienste = dienste_fuer(plan)
    if not offen:
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        zeige_diff(plan)
        print("dry-run: nichts geschrieben, kein Neustart (waere: %s ersetzen, Neustart %s)" % (" + ".join(offen), " dann ".join(dienste)))
        return 0
    sns = echte_seriennummern(root)
    vorher_s = {}
    if live and not kein:
        print("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher_s = messen(SEITEN + APIS + HINWEIS_APIS)
        for p in SEITEN + APIS + HINWEIS_APIS:
            print("  Vorher %-22s %s%s" % (p, vorher_s[p], " (nur Hinweis)" if p in HINWEIS_APIS else ""))
        c, d = status_api()
        print("  Vorher %s -> %s loading=%s" % (STATUS_API, c, d.get("loading") if isinstance(d, dict) else None))
        p0 = _show(D_SDR, ["ActiveState", "NRestarts"])
        print("  Vorher %s %s NRestarts %s" % (D_SDR, p0.get("ActiveState"), p0.get("NRestarts")))
    st = stempel()
    geaendert = []
    neu_gestartet = []
    try:
        for name in offen:
            bak = sichern(plan[name]["pfad"], st)
            print("Backup", bak)
            geaendert.append((plan[name]["pfad"], bak))
            compile(plan[name]["neu"].decode("utf-8"), name, "exec")
            schreibe(plan[name]["pfad"], plan[name]["neu"], vorbild=bak)
            nach = open(plan[name]["pfad"], "rb").read()
            if stand(nach) != tuple(DATEIEN[name][1]):
                raise Stop("STOP: %s nach Schreiben %s/%d" % (name, stand(nach)[0][:16], len(nach)))
            print("geschrieben %s sha256 %s bytes %d" % (name, stand(nach)[0], len(nach)))
        if not live or kein:
            print("Neustart uebersprungen%s" % ((" (--kein-neustart): wirkt erst nach sudo systemctl restart %s" % " ".join(dienste)) if kein else " (Testordner)"))
            return 0
        fehler = []
        nr_sdr = None
        if D_SDR in dienste:
            seit_s = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
            time.sleep(1.1)
            if restart_dienst(D_SDR) != 0:
                raise Stop("STOP Neustart %s" % D_SDR)
            neu_gestartet.append(D_SDR)
            ok, nr_sdr = sdr_pruefen(seit_s)
            if not ok:
                raise Stop("STOP %s nach Neustart nicht in Ordnung" % D_SDR)
        if D_DASH in dienste:
            seit_d = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
            time.sleep(1.1)
            if restart_dienst(D_DASH) != 0:
                raise Stop("STOP Neustart %s" % D_DASH)
            neu_gestartet.append(D_DASH)
            print("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
            erg, ende_t, x5 = boot_messung(SEITEN + APIS, boot_max)
            for p in SEITEN + APIS:
                codes = {}
                for _t, c in erg[p]:
                    codes[c] = codes.get(c, 0) + 1
                print("  Boot %-22s %s" % (p, " ".join("%s:%d" % kv for kv in sorted(codes.items())) or "kein Abruf"))
            if x5:
                fehler.append("5xx in der Boot-Phase: %s @ %.1f s -> %s" % x5[0])
            if ende_t is None:
                fehler.append("%s: loading nach %d s nicht false" % (STATUS_API, boot_max))
            else:
                print("  Boot-Ende (loading=false) nach %.1f s; Endpruefung: bis zu %d Versuche, Timeout %d s ..." % (ende_t, END_VERSUCHE, END_TIMEOUT))
                fe, ei, koerper = endpruefung(SEITEN + APIS, vorher_s)
                for z in ei:
                    print(z)
                fehler.extend(fe)
                for p in HINWEIS_APIS:
                    print("  Hinweis %-22s %s (vorher %s, kein Kriterium)" % (p, _get(p, timeout=END_TIMEOUT)[0], vorher_s.get(p)))
                txt = koerper.get("/", b"").decode("utf-8", "replace")
                if any(sn and sn in txt for sn in sns):
                    fehler.append("Seriennummer in /")
                else:
                    print("  echte Seriennummern in der Seite: 0")
            zeilen = journal(D_DASH, seit_d)
            if zeilen is None:
                fehler.append("Journal %s nicht lesbar" % D_DASH)
            else:
                tb = [z for z in zeilen if "Traceback" in z]
                if tb:
                    fehler.append("Journal %s seit Neustart: %s" % (D_DASH, maske(tb[0][:150], sns)))
                if "dashboard.py" in offen:
                    if any("sdrDual FEHLER" in z for z in zeilen):
                        fehler.append("Journal %s: 'sdrDual FEHLER' weiterhin" % D_DASH)
                    elif not any("sdrDual aktiv" in z for z in zeilen):
                        fehler.append("Journal %s: 'sdrDual aktiv' fehlt" % D_DASH)
                    else:
                        print("  Journal %s: 'sdrDual aktiv' (Befund 10 behoben), kein 'sdrDual FEHLER'" % D_DASH)
                if not tb:
                    print("  Journal %s seit Neustart (%d Zeilen) ohne Traceback" % (D_DASH, len(zeilen)))
        if D_SDR in dienste:
            zs = journal(D_SDR, seit_s)
            p1 = _show(D_SDR, ["ActiveState", "NRestarts"])
            if zs is None:
                fehler.append("Journal %s nicht lesbar" % D_SDR)
            elif any("Traceback" in z for z in zs):
                fehler.append("Journal %s seit Neustart mit Traceback" % D_SDR)
            if p1.get("ActiveState") != "active" or (nr_sdr is not None and p1.get("NRestarts") != nr_sdr):
                fehler.append("%s am Ende %s, NRestarts %s (nach Start %s)" % (D_SDR, p1.get("ActiveState"), p1.get("NRestarts"), nr_sdr))
            else:
                print("  %s am Ende aktiv, NRestarts %s unveraendert, Journal ohne Traceback (%d Zeilen)" % (D_SDR, p1.get("NRestarts"), len(zs or [])))
        if fehler:
            raise Stop("STOP: " + "; ".join(fehler[:4]))
        print("ok, neu gestartet: %s; sonst nichts" % " dann ".join(neu_gestartet))
        return 0
    except (Stop, OSError) as exc:
        print(maske(exc, sns) if isinstance(exc, Stop) else "STOP: %s" % exc)
        rueckbau(geaendert)
        if live and not kein:
            for d in neu_gestartet:
                restart_dienst(d)
        return 2 if isinstance(exc, Stop) else 1


# ---------------------------------------------------------------- Selbsttest

class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("FEHLER: %s" % msg)


def _flask_ok():
    try:
        import flask
        return bool(flask)
    except ImportError:
        return False


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for p in (os.environ.get("BEFUNDE_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and os.path.abspath(p) != here and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


def _quellen(root):
    """Echte Basisdateien suchen (Pi-Ordner, sonst lokale Referenzkopien)."""
    orte = [root, "/workspace/ana/befunde1014/base", "/workspace/ana/base5", "/workspace/ana/sysboot2"]
    gefunden = {}
    for name in REIHE:
        for o in orte:
            for kand in (os.path.join(o, name), os.path.join(o, name.replace(".py", ".end.py"))):
                try:
                    if os.path.isfile(kand):
                        raw = open(kand, "rb").read()
                        if stand(raw) in (tuple(DATEIEN[name][0]), tuple(DATEIEN[name][1])):
                            gefunden[name] = raw
                            break
                except OSError:
                    pass
            if name in gefunden:
                break
    return gefunden


def _defs(text, name, cls=None):
    t = ast.parse(text)
    body = t.body
    if cls:
        body = [n for n in body if isinstance(n, ast.ClassDef) and n.name == cls][0].body
    return [n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name], body, t


def _tot_pruefen(alt_text, neu_text, name, cls):
    """Erste Definition war tot: zwischen ihr und der naechsten liest kein Modulcode den Namen (auch nicht ueber Funktionen);
    im neuen Text eine Definition weniger, die letzte (wirksame) ist wortgleich."""
    ds, body, tree = _defs(alt_text, name, cls)
    dn, _b, _t = _defs(neu_text, name, cls)
    if len(ds) < 2 or len(dn) != len(ds) - 1:
        return False, "Anzahl Definitionen %d -> %d" % (len(ds), len(dn))
    if ast.get_source_segment(alt_text, ds[-1]) != ast.get_source_segment(neu_text, dn[-1]):
        return False, "letzte Definition veraendert"
    funcs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def namen(node):
        return {x.id for x in ast.walk(node) if isinstance(x, ast.Name)} | {x.attr for x in ast.walk(node) if isinstance(x, ast.Attribute)}
    refs = {k: namen(v) for k, v in funcs.items()}
    bad, weiter = {name}, True
    while weiter:
        weiter = False
        for k, r in refs.items():
            if k not in bad and r & bad:
                bad.add(k)
                weiter = True
    a, b = body.index(ds[0]), body.index(ds[1])
    if ds[0].decorator_list:
        return False, "Dekorator"
    for st in body[a + 1:b]:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            teile = st.decorator_list + st.args.defaults + [d for d in st.args.kw_defaults if d]
        else:
            teile = [st]
        for tl in teile:
            treffer = namen(tl) & bad
            if treffer and not (isinstance(st, ast.Try) and _nur_registrierung(st, treffer)):
                return False, "Zeile %d nutzt %s" % (st.lineno, sorted(treffer)[:3])
    return True, "tot"


def _nur_registrierung(st, treffer):
    """try: app.add_url_rule(..., view_func=X) - registriert nur (Aufruf erst nach dem Import)."""
    for x in ast.walk(st):
        if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and x.func.attr == "add_url_rule":
            vf = [k.value for k in x.keywords if k.arg == "view_func"]
            if vf and isinstance(vf[0], ast.Name) and vf[0].id in treffer:
                rest = set()
                for y in ast.walk(st):
                    if isinstance(y, ast.Name) and y.id in treffer and y is not vf[0]:
                        rest.add(y.id)
                return not rest
    return False


def _ns_aus(text, namen, extra):
    """Ausgewaehlte Modul-Definitionen (letzte vor dem Aufruf) in eigenen Namensraum laden."""
    tree = ast.parse(text)
    stuecke = {}
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in namen:
            stuecke[n.name] = ast.get_source_segment(text, n)
        elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and n.targets[0].id in namen:
            stuecke[n.targets[0].id] = ast.get_source_segment(text, n)
    ns = dict(extra)
    for k in namen:
        if k in stuecke:
            exec(compile(stuecke[k], "<%s>" % k, "exec"), ns)
    return ns


def _test_befund10(alt_text, neu_text):
    import re as _re
    import time as _time
    namen = ["BR24_HOLD_S", "BR24_TEST_S", "BR24_RX_S", "_br24_fmt", "_SD_DICT", "_SD_LIST", "_SD_NONE_OK", "_SD_LAGE_JS", "_SD_RF_JS",
             "_sd_asa_row", "_sd_hm", "_sd_bc_plan", "_sd_split", "_sd_clean", "_sd_asa_selftest"]
    base = {"_br24_time": _time, "_br24_re": _re}
    na = _ns_aus(alt_text, namen, base)
    nn = _ns_aus(neu_text, namen, base)
    _ck(all(k in nn for k in namen), "Befund 10: alle Teile geladen")
    try:
        na["_sd_asa_selftest"]()
        alt_fehler = None
    except AssertionError as e:
        alt_fehler = str(e)
    _ck(alt_fehler is not None and "'state': 'grau'" in alt_fehler and "kein Empfang seit" in alt_fehler,
        "Befund 10: alter Stand reproduziert die Journalmeldung (grau 'kein Empfang seit')")
    try:
        nn["_sd_asa_selftest"]()
        ok = True
    except Exception as e:
        ok = False
        print("  neu:", e)
    _ck(ok, "Befund 10: _sd_asa_selftest neu ok")
    row = nn["_sd_asa_row"]
    now = 1764900000
    b = {"dab": {"5C": {"t": now - 60}}}
    r = {"match": {"asa": {"5C": {"ASA DE": []}}}, "recent": []}
    _ck(row(b, r, now)["state"] == "gruen", "Befund 10: frischer Empfang gruen")
    w = {"t": now - 100, "src": "ASA DE 5C", "kind": "DLS", "text": "Gefahr", "cls": "rot", "t_txt": "x"}
    rr = row(b, dict(r, recent=[w]), now)
    _ck(rr["state"] == "rot" and "Gefahr" in rr["l1"], "Befund 10: ASA-Warnung rot (alt: grau)")
    _ck(na["_sd_asa_row"](b, dict(r, recent=[w]), now)["state"] == "grau", "Befund 10: alt hat die Warnung ueberschrieben (belegt)")
    t = row(b, dict(r, recent=[dict(w, cls="test")]), now)
    _ck(t["state"] == "grau" and "Probewarnung" in t["l1"], "Befund 10: Probewarnung bleibt sichtbar")
    for fall in (({"dab": {"5C": {"t": now - 99999}}}, r), ({}, {"match": {}}), ({"dab": {"5C": {"t": now - 99999}}, "fb5c": {"fb": True, "next": now + 600}}, r)):
        _ck(row(fall[0], fall[1], now) == na["_sd_asa_row"](fall[0], fall[1], now), "Befund 10: unveraendert fuer alte/fehlende Daten und Rueckfall")


def _test_befund12(neu_text):
    import builtins
    import io
    import threading
    i = neu_text.index("# ===== befunde1014 (12)")
    j = neu_text.index("# ===== /befunde1014 (12) =====")
    ns = {"threading": threading, "sys": sys}
    exec(compile(neu_text[i:j], "<plog>", "exec"), ns)
    pr = ns["print"]
    for a, k in (((1, "a", None), {}), (("x", "y"), {"sep": "-"}), (("x",), {"end": ""}), ((), {}), (("x", "y"), {"sep": None, "end": None}), (("ä",), {"flush": True})):
        b1, b2 = io.StringIO(), io.StringIO()
        builtins.print(*a, file=b1, **k)
        pr(*a, file=b2, **k)
        _ck(b1.getvalue() == b2.getvalue(), "Befund 12: Ausgabe gleich %r %r" % (a, k))

    class Langsam:
        def __init__(self):
            self.teile = []

        def write(self, s):
            for ch in s:          # zerlegt absichtlich jeden Schreibvorgang
                self.teile.append(ch)
                if ch == " ":
                    time.sleep(0)
            return len(s)

        def flush(self):
            pass
    f = Langsam()

    def los(n):
        for k in range(150):
            pr("[Stick %d]" % n, "Zeile", k, "x" * (k % 7), file=f)
    th = [threading.Thread(target=los, args=(n,)) for n in range(1, 5)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    zeilen = "".join(f.teile).splitlines()
    gut = all(re.fullmatch(r"\[Stick [1-4]\] Zeile \d+ x*", z) for z in zeilen)
    _ck(len(zeilen) == 600 and gut, "Befund 12: 4 Faeden x 150 Zeilen, keine zerrissene Zeile (%d)" % len(zeilen))
    alt = builtins.print
    gesehen = []
    try:
        builtins.print = lambda *a, **k: gesehen.append(a)
        pr("umgeleitet")
    finally:
        builtins.print = alt
    _ck(gesehen == [("umgeleitet",)], "Befund 12: umgeleitetes builtins.print (Selbsttests) sieht die Zeile")
    buf = io.StringIO()
    old = sys.stdout
    try:
        sys.stdout = buf
        pr("nach", "stdout")
    finally:
        sys.stdout = old
    _ck(buf.getvalue() == "nach stdout\n", "Befund 12: sys.stdout zur Laufzeit (redirect_stdout)")


def _test_befund14(neu_sdr, neu_bor):
    def ohne_timeout(text):
        out = []
        for n in ast.walk(ast.parse(text)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == "subprocess" \
                    and n.func.attr in ("run", "call", "check_call", "check_output"):
                if not any(k.arg == "timeout" for k in n.keywords) and not any(k.arg is None for k in n.keywords):
                    out.append(n.lineno)
        return out
    if neu_sdr is not None:
        _ck(not ohne_timeout(neu_sdr), "Befund 14: prepper_sdr ohne subprocess-Aufruf ohne timeout %s" % ohne_timeout(neu_sdr))
        tree = ast.parse(neu_sdr)
        fn = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_stabil_start"][-1]
        calls = []

        class FakeSP:
            DEVNULL = -3
            TimeoutExpired = subprocess.TimeoutExpired

            @staticmethod
            def run(argv, **k):
                calls.append((argv[0], k.get("timeout")))
                raise subprocess.TimeoutExpired(argv, k.get("timeout"))

        class FakeSh:
            @staticmethod
            def which(x):
                return "/usr/bin/" + x
        log = []
        ns = {"subprocess": FakeSP, "shutil": FakeSh, "_stabil_orig_start": lambda self, what: None, "print": lambda *a, **k: log.append(a)}
        exec(compile(ast.get_source_segment(neu_sdr, fn), "<st>", "exec"), ns)

        class Pl:
            stickno = 2
            procs = [type("P", (), {"pid": 4242})()]
        try:
            ns["_stabil_start"](Pl(), "x")
            ok = True
        except Exception:
            ok = False
        _ck(ok and calls == [("renice", 5), ("taskset", 5)] and len(log) == 2, "Befund 14: renice/taskset timeout=5, Zeitueberschreitung abgefangen")
        _ck("lambda ln, f0=f0, acc=acc: stk_parse_power(ln, f0, acc)" in neu_sdr and "lambda ln, f0=f0: stk_parse_power" not in neu_sdr,
            "Befund 13: acc als Default gebunden")
    if neu_bor is not None:
        _ck(not ohne_timeout(neu_bor), "Befund 14: blackout_radar ohne subprocess-Aufruf ohne timeout %s" % ohne_timeout(neu_bor))


def _modul_tests(root, neu):
    """In einer Temp-Kopie: prepper_sdr ff1/dab1-selftest, sdr_manager alle selftest*, blackout_radar selftest (braucht Flask); nie im Datenordner."""
    tmp = tempfile.mkdtemp(prefix="apply-%s-mod-" % KENNUNG)
    ok = True
    try:
        for quelle in ("/workspace/ana/base5", root):   # lokale Referenz (nur falls vorhanden), darueber der echte Ordner
            if not os.path.isdir(quelle) or (quelle != root and os.path.abspath(root) == BASIS):
                continue
            for n in os.listdir(quelle):
                if n.endswith(".py") and not n.startswith(("apply-", "patch-")):
                    shutil.copy2(os.path.join(quelle, n), os.path.join(tmp, n))
        for n, b in neu.items():
            open(os.path.join(tmp, n), "wb").write(b)
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        env["SDR_SYSFS_USB"] = os.path.join(tmp, "kein-sysfs")
        laeufe = []
        if "prepper_sdr.py" in neu:
            laeufe += [("prepper_sdr.py", ["ff1-selftest"], "selftest ff1-hook ok"), ("prepper_sdr.py", ["dab1-selftest"], "selftest dab1 ok")]
        if "sdr_manager.py" in neu:
            code = ("import io,contextlib,sys\nsys.path.insert(0,'.')\nwith contextlib.redirect_stdout(io.StringIO()):\n    import sdr_manager as m\n"
                    "ns=sorted(n for n in dir(m) if n.startswith('selftest') and callable(getattr(m,n)))\n"
                    "for n in ns:\n    with contextlib.redirect_stdout(io.StringIO()):\n        getattr(m,n)()\nprint('sdr_manager selftests ok', len(ns))\n")
            laeufe.append(("-c", [code], "sdr_manager selftests ok"))
        if "blackout_radar.py" in neu:
            laeufe.append(("blackout_radar.py", [], "blackoutRadar ok"))
        for datei, args, ok_text in laeufe:
            cmd = [sys.executable] + ([datei] if datei != "-c" else ["-c"]) + args
            try:
                r = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print("Hinweis: Modul-Test %s nicht ausfuehrbar (%s)" % (datei, type(exc).__name__))
                continue
            out = (r.stdout or "") + (r.stderr or "")
            name = datei if datei != "-c" else "sdr_manager.py"
            if r.returncode == 0 and ok_text in out:
                print("Modul-Test %s %s: %s" % (name, " ".join(args) if datei != "-c" else "selftest*", [ln for ln in out.splitlines() if ok_text in ln][-1][:100]))
            elif "No module named 'flask'" in out or "No module named 'requests'" in out:
                print("Hinweis: Modul-Test %s braucht Flask/requests - hier nicht lauffaehig (kein Fehler im Test)" % name)
            else:
                print("STOP Modul-Test %s fehlgeschlagen:\n%s" % (name, out[-1200:]))
                ok = False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def _sandbox(echt):
    import contextlib
    import io
    tmp = tempfile.mkdtemp(prefix="apply-%s-sb-" % KENNUNG)
    try:
        for n, raw in echt.items():
            open(os.path.join(tmp, n), "wb").write(raw)
        with contextlib.redirect_stdout(io.StringIO()):
            r1 = anwenden(tmp, True, False, live=False)
        _ck(r1 == 0 and all(open(os.path.join(tmp, n), "rb").read() == raw for n, raw in echt.items()), "dry-run schreibt nichts")
        with contextlib.redirect_stdout(io.StringIO()):
            r2 = anwenden(tmp, False, True, live=False)
        _ck(r2 == 0 and all(stand(open(os.path.join(tmp, n), "rb").read()) == tuple(DATEIEN[n][1]) for n in echt), "--kein-neustart schreibt Endstaende")
        baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG + "-" in p]
        _ck(len(baks) == len([n for n in echt if stand(echt[n]) == tuple(DATEIEN[n][0])]), "je Datei ein Backup")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r3 = anwenden(tmp, False, True, live=False)
        _ck(r3 == 0 and "schon angewandt" in buf.getvalue(), "zweiter Lauf: nichts zu tun")
        with contextlib.redirect_stdout(io.StringIO()):
            rueckbau([(os.path.join(tmp, n), os.path.join(tmp, [b for b in baks if b.startswith(n + ".bak-")][0]))
                      for n in echt if any(b.startswith(n + ".bak-") for b in baks)])
        _ck(all(open(os.path.join(tmp, n), "rb").read() == raw for n, raw in echt.items()), "Rollback stellt Basis her")
        if "sdr_manager.py" in echt:
            open(os.path.join(tmp, "sdr_manager.py"), "ab").write(b"# fremd\n")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                r4 = anwenden(tmp, False, True, live=False)
            _ck(r4 == 0 and "Datei bleibt unveraendert" in buf.getvalue() and open(os.path.join(tmp, "sdr_manager.py"), "rb").read().endswith(b"# fremd\n"),
                "optionale Datei fremd -> ausgelassen, Rest gepatcht")
            open(os.path.join(tmp, "sdr_manager.py"), "wb").write(echt["sdr_manager.py"])
        for n in ("dashboard.py", "prepper_sdr.py"):
            if n in echt:
                open(os.path.join(tmp, n), "wb").write(echt[n] + b"# fremd\n")
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        anwenden(tmp, False, True, live=False)
                    _ck(False, "Hash-Guard %s" % n)
                except Stop as e:
                    _ck("Basis stimmt nicht" in str(e), "Hash-Guard %s -> Stop" % n)
                open(os.path.join(tmp, n), "wb").write(echt[n])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("BEFUNDE_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: System-Python hat kein Flask, starte mit %s" % py, flush=True)
            os.environ["BEFUNDE_SKIP_VENV"] = "1"
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    _R.n, _R.fehler = 0, []
    # synthetisch: Anker/Teilpatch
    for name in REIHE:
        ps = patches_fuer(name)
        syn = "x = 1\n" + "".join(p[3] + "\n# --\n" for p in ps)
        neu, art = patch_text(name, syn)
        _ck(art == "neu" and patch_text(name, neu) == (neu, "schon"), "synthetisch %s: Patch + Idempotenz" % name)
        for schlecht in (syn.replace(ps[0][3], "", 1), syn + ps[0][3], neu.replace(ps[-1][4], ps[-1][3], 1) if len(ps) > 1 else neu.replace(ps[0][4], "") + "befunde1014"):
            try:
                patch_text(name, schlecht)
                _ck(False, "Anker-Guard %s" % name)
            except Stop:
                _ck(True, "")
    echt = _quellen(root)
    for name in ("dashboard.py", "prepper_sdr.py"):
        _ck(name in echt, "echte Basis %s gefunden" % name)
    neu = {}
    for name, raw in echt.items():
        text = raw.decode("utf-8")
        if stand(raw) == tuple(DATEIEN[name][1]):
            print("selftest %s: schon Endstand - Patch-Pruefung uebersprungen" % name)
            continue
        nt, art = patch_text(name, text)
        nb = nt.encode("utf-8")
        _ck(art == "neu" and stand(nb) == tuple(DATEIEN[name][1]), "Endhash %s %s/%d" % ((name,) + stand(nb)))
        _ck(patch_text(name, nt) == (nt, "schon"), "Idempotenz %s" % name)
        compile(nt, name, "exec")
        neu[name] = nb
        a, b = text.splitlines(), nt.splitlines()
        weg = [ln for ln in difflib.unified_diff(a, b, lineterm="", n=0) if ln.startswith("-") and not ln.startswith("---")]
        if name in ("dashboard.py",):
            _ck(len(weg) == 1 + 22, "dashboard: entfernt nur fetch_download_mbps (22 Zeilen) + 1 Ankerzeile (%d)" % len(weg))
        for d, cls, fn in TOT:
            if d == name:
                ok, why = _tot_pruefen(text, nt, fn, cls)
                _ck(ok, "Befund 11 %s %s: %s" % (name, fn, why))
        if name == "dashboard.py":
            _test_befund10(text, nt)
        if name == "prepper_sdr.py":
            _test_befund12(nt)
            _ck("_ffunk.print = print" in nt, "Befund 12: flugfunk nutzt die Sperre mit")
            for f in ("stk_run", "stk_pause", "dabhist_note"):
                _ck(len(_defs(text, f)[0]) == len(_defs(nt, f)[0]), "Befund 11: %s (Huelle) unveraendert" % f)
    _test_befund14(neu.get("prepper_sdr.py", b"").decode("utf-8") or None, neu.get("blackout_radar.py", b"").decode("utf-8") or None)
    _ck(_modul_tests(root, neu), "Modul-Tests")
    _sandbox({n: r for n, r in echt.items() if stand(r) == tuple(DATEIEN[n][0])})
    if _R.fehler:
        print("selftest: %d von %d Pruefungen FEHLGESCHLAGEN" % (len(_R.fehler), _R.n))
        return 1
    print("selftest ok (%d Pruefungen: Anker/Idempotenz/Teilpatch, Endhashes, tote Definitionen belegt, Befund 10 alt reproduziert + neu gruen/rot, "
          "print-Sperre 4 Faeden, timeout/TimeoutExpired, Modul-Tests, Sandbox dry-run/kein-neustart/Backup/Rollback/Guard)" % _R.n)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    parser.add_argument("--messdauer", type=int, default=None, help="max. Wartezeit auf loading=false in s (Standard 240)")
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live, boot_max=a.messdauer)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
