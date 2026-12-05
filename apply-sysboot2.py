#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sysboot2: Nachfolger von apply-sysboot1 (am Pi Rollback, weil loading nach 60 s noch true und /funk keine Antwort).

Gleicher Kern-Patch wie sysboot1, zusaetzlich Sicherheits-Timeout fuer den Ladehinweis.

Basis am Pi: dashboard.py 701aa82f.../1483438 (Stand nach stabil2). Auch Endstand von sysboot1
d8c0b9ae.../1483744 wird auf denselben neuen Endstand gefuehrt (nur Timeout dazu).
Ursache KeyError (belegt, unveraendert): Zwei Bloecke nutzen denselben Modul-Global _SB.
  - sysBoot (Z. 17599): _SB = {"t0", "loading": True, ...}
  - stabil1 (Z. 26565): _SB = {"hist", "down", ...} ohne 'loading' - ueberschreibt beim Import das sysBoot-Dict.
Befund loading-Ende (belegt im Code, nicht nur vermutet):
  _sb_first_update() setzt loading=False ausschliesslich NACH Rueckkehr von update_all() (auch nach Ausnahme).
  Zusaetzlich nur der except-Pfad in _sb_start_updates(), falls der Faden nicht startet. Kein Maximal-Timeout.
  update_all() holt ~40 Quellen hintereinander (Timeouts typisch 4-25 s, einzelne bis 45 s). Unter leichter Last
  kann das in ~5-30 s fertig sein (so das ~5-s-Fenster am 04.12.: sobald update_all fertig war, schrieb
  _sb_first_update loading=False - damals ins falsche Dict, deshalb endete der KeyError). Es ging nicht
  'frueher schnell', weil Schluessel fehlten; die fehlenden Schluessel haben den KeyError erst erzeugt.
  Der sysBoot-Selftest laeuft beim Import (noch mit dem richtigen _SB, vor dem stabil1-Block) und haelt
  loading nicht. Am 05.12. blieb loading bei der sysboot1-Messung ueber 60 s true: 16 parallele Abrufe/s
  gegen waitress mit 8 Arbeitsfaeden, /funk und /pi durchgehend 000 (8-s-Timeout) - die Messung selbst
  hat den Dienst und vermutlich update_all ausgebremst. Ohne Gesamt-Timeout kann loading haengen, wenn
  update_all blockiert.
Aenderung nur dashboard.py:
  1-2) wie sysboot1: stabil1-Dict heisst _SB_PSH (13 Stellen); _w/_sb_loading_after/_sb_note lesen
     _SB.get('loading') (Semantik: beim Start Ladeseite bzw. Hinweis, danach normal).
  3) sysboot2: SB_LOAD_MAX_S = 180, Waechter-Faden in _sb_first_update. Haengt update_all laenger,
     wird nur der Ladehinweis beendet (loading=False); update_all laeuft weiter, die Folge-Faeden
     (weather_mesh/freq/alarm/background_loop) starten wie bisher erst danach.
Guard: Basis 701aa82f.../1483438 oder sysboot1-Endstand d8c0b9ae.../1483744 oder eigener Endstand.
  Jeder Anker genau einmal.
Neustart nur prepper-dashboard. Messung ab Neustart: sequentiell, je Seite hoechstens alle 5 s, bis
  loading=false oder 240 s. Danach Endpruefung aller Seiten, 30 s Timeout, bis zu 3 Versuche.
  Rollback nur bei 5xx, Traceback/KeyError/'sysBoot Hinweis' im Journal, loading nach 240 s nicht false,
  oder Seiten nach Boot-Ende dauerhaft nicht 200 (die vorher 200 waren). Keine Seriennummern.
  Selftest: fehlt Flask im System-Python, Laufzeit-Simulation mit
  /home/fmg/prepper-dashboard/venv/bin/python.
Optionen: --selftest --dry-run --kein-neustart --basis --messdauer."""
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
import urllib.error
import urllib.request
from datetime import datetime

KENNUNG = "sysboot2"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
URL = os.environ.get("SYSBOOT_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
FESTE_SN = ()
DASH = "dashboard.py"
D_BASIS = ("701aa82feecbfa2cf97fe92b35dcd58ca89bab964f4646da66e36f278a8351db", 1483438)
D_SYS1 = ("d8c0b9aea0982ee0a28d67cea2e5f35e05241d4ff2089cb512504fdd6038d8bd", 1483744)
D_ENDE = ("58c198a241be95fba667ffe2a45649f90a03e4a28aedd5421e065ed200d73513", 1484261)
BOOT_MAX_S = int(os.environ.get("SYSBOOT_BOOT_MAX") or 240)
SEITE_PAUSE_S = 5
END_TIMEOUT = 30
END_VERSUCHE = 3

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/blackout/radar", "/api/sdr/status", "/api/t4/status"]
STATUS_API = "/api/sysboot/status"

ST1_ANF = "# ===== stabil1: Dauerausfall prepper-sdr -> genau eine Pushover-Meldung je Ausfall"
ST1_END = "# ===== /stabil1 ====="
SYS_ANF = "# ===== sysBoot: Start ohne Warten"
SYS_END = "# ===== /sysBoot ====="
ST1_ALT_N = 13
ST1_DEF_ALT = '_SB = {"hist": [], "down": None, "bad_t": 0.0, "armed": True, "try_t": 0.0, "sent_t": 0.0, "loaded": False}\n'
ST1_DEF_NEU = ('_SB_PSH = {"hist": [], "down": None, "bad_t": 0.0, "armed": True, "try_t": 0.0, "sent_t": 0.0, "loaded": False}'
               '  # sysboot1: eigener Name, vorher derselbe wie das sysBoot-Dict (ueberschrieb es -> KeyError loading beim Start)\n')

W_ALT = (
    "    def _w(*a, **kw):\n"
    "        if not _SB[\"loading\"]:\n"
    "            return fn(*a, **kw)\n"
)
W_NEU = (
    "    def _w(*a, **kw):\n"
    "        try:\n"
    "            _ld = bool(_SB.get(\"loading\"))  # sysboot1: nie KeyError\n"
    "        except Exception:\n"
    "            _ld = False\n"
    "        if not _ld:\n"
    "            return fn(*a, **kw)\n"
)
LA_ALT = (
    "        if not _SB[\"loading\"]:\n"
    "            return resp\n"
    "        from flask import request as _sb_req\n"
)
LA_NEU = (
    "        if not _SB.get(\"loading\"):  # sysboot1\n"
    "            return resp\n"
    "        from flask import request as _sb_req\n"
)
NOTE_ALT = "\" (Start laeuft)\" if _SB[\"loading\"] else \"\""
NOTE_NEU = "\" (Start laeuft)\" if _SB.get(\"loading\") else \"\""
ERSETZ = ((W_ALT, W_NEU, "sysBoot _w"), (LA_ALT, LA_NEU, "sysBoot _sb_loading_after"), (NOTE_ALT, NOTE_NEU, "sysBoot _sb_note"))

LOAD_ALT = (
    "SB_SLOW_S = 3.0\n"
    "\n"
    "\n"
    "def _sb_first_update():\n"
    "    \"\"\"Erstes Voll-Update im Hintergrund, danach dieselben Faeden in derselben Reihenfolge wie vorher.\"\"\"\n"
    "    t0 = _sb_time.time()\n"
    "    try:\n"
    "        update_all()\n"
)
LOAD_NEU = (
    "SB_SLOW_S = 3.0\n"
    "SB_LOAD_MAX_S = 180  # sysboot2: Ladehinweis spaetestens nach 180 s beenden\n"
    "\n"
    "\n"
    "def _sb_first_update():\n"
    "    \"\"\"Erstes Voll-Update im Hintergrund, danach dieselben Faeden in derselben Reihenfolge wie vorher.\"\"\"\n"
    "    t0 = _sb_time.time()\n"
    "    def _sb_load_max():\n"
    "        # sysboot2: loading nie dauerhaft, falls update_all haengt\n"
    "        _sb_time.sleep(SB_LOAD_MAX_S)\n"
    "        if _SB.get(\"loading\"):\n"
    "            _SB[\"loading\"] = False\n"
    "            print(\"sysBoot: Ladehinweis nach %d s beendet (Voll-Update laeuft noch)\" % SB_LOAD_MAX_S, flush=True)\n"
    "    try:\n"
    "        _sb_thr.Thread(target=_sb_load_max, daemon=True, name=\"sysBootLoadMax\").start()\n"
    "    except Exception:\n"
    "        pass\n"
    "    try:\n"
    "        update_all()\n"
)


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
    return berlin_jetzt().strftime("%Y%m%dT%H%M%S")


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


def _block(text, anf, end, name):
    a = text.count(anf)
    e = text.count(end)
    if a != 1 or e != 1:
        raise Stop("STOP %s: Blockgrenzen %d/%d mal gefunden, erwartet 1/1" % (name, a, e))
    i = text.index(anf)
    j = text.index(end, i) + len(end)
    if j <= i:
        raise Stop("STOP %s: Blockgrenzen vertauscht" % name)
    return i, j


def _sysboot1(text):
    """sysboot1-Teil: _SB_PSH + .get('loading'). (text, 'neu'|'schon')."""
    i1, j1 = _block(text, ST1_ANF, ST1_END, "stabil1")
    st1 = text[i1:j1]
    schon_st1 = st1.count(ST1_DEF_NEU) == 1 and len(re.findall(r"\b_SB\b", st1)) == 0
    schon_sys = all(text.count(n) == 1 and text.count(a) == 0 for a, n, _ in ERSETZ)
    if schon_st1 and schon_sys:
        return text, "schon"
    if schon_st1 or any(text.count(n) for _a, n, _ in ERSETZ) or re.search(r"\b_SB_PSH\b", text):
        raise Stop("STOP %s: teilweise gepatcht (sysboot1) - bitte pruefen, nichts geaendert" % DASH)
    n_sb = len(re.findall(r"\b_SB\b", st1))
    if n_sb != ST1_ALT_N or st1.count(ST1_DEF_ALT) != 1:
        raise Stop("STOP stabil1: _SB %d mal / Definition %d mal, erwartet %d/1" % (n_sb, st1.count(ST1_DEF_ALT), ST1_ALT_N))
    i2, j2 = _block(text, SYS_ANF, SYS_END, "sysBoot")
    if not j2 < i1:
        raise Stop("STOP: sysBoot-Block steht nicht vor stabil1 (Ursache passt nicht)")
    sysb = text[i2:j2]
    for alt, _neu, name in ERSETZ:
        if text.count(alt) != 1 or sysb.count(alt) != 1:
            raise Stop("STOP %s: Anker %d mal gefunden (im Block %d), erwartet 1" % (name, text.count(alt), sysb.count(alt)))
    if len(re.findall(r"(?m)^_SB = \{", text)) != 2:
        raise Stop("STOP: erwartet genau zwei Modul-Definitionen '_SB = {' (sysBoot + stabil1)")
    st1n = re.sub(r"\b_SB\b", "_SB_PSH", st1)
    st1n = st1n.replace(ST1_DEF_ALT.replace("_SB = ", "_SB_PSH = ", 1), ST1_DEF_NEU, 1)
    sysn = sysb
    for alt, neu, _name in ERSETZ:
        sysn = sysn.replace(alt, neu, 1)
    neu = text[:i2] + sysn + text[j2:i1] + st1n + text[j1:]
    if len(re.findall(r"(?m)^_SB = \{", neu)) != 1 or len(re.findall(r"\b_SB_PSH\b", neu)) != ST1_ALT_N:
        raise Stop("STOP: Ergebnis unerwartet (_SB/_SB_PSH)")
    return neu, "neu"


def _timeout(text):
    if text.count(LOAD_NEU) == 1 and text.count(LOAD_ALT) == 0:
        return text, "schon"
    if "SB_LOAD_MAX_S" in text or "_sb_load_max" in text or "sysboot2:" in text:
        raise Stop("STOP %s: teilweise gepatcht (Timeout) - bitte pruefen, nichts geaendert" % DASH)
    if text.count(LOAD_ALT) != 1:
        raise Stop("STOP sysBoot Timeout: Anker %d mal gefunden, erwartet 1" % text.count(LOAD_ALT))
    return text.replace(LOAD_ALT, LOAD_NEU, 1), "neu"


def d_neu(text):
    t, a1 = _sysboot1(text)
    t, a2 = _timeout(t)
    return t, "schon" if a1 == "schon" and a2 == "schon" else "neu"


def basis_ok(h, n, art):
    if (h, n) == D_ENDE and art == "schon":
        return "Endstand"
    if (h, n) == D_BASIS and art == "neu":
        return "Basis stabil2 (Pi)"
    if (h, n) == D_SYS1 and art == "neu":
        return "Basis sysboot1"
    if art == "schon":
        raise Stop("STOP %s: schon gepatcht, aber Hash %s/%d ist nicht der Endstand %s/%d" % (
            DASH, h[:16], n, D_ENDE[0][:16], D_ENDE[1]))
    raise Stop("STOP %s: Basis stimmt nicht: Hash %s/%d, erwartet %s/%d oder sysboot1 %s/%d" % (
        DASH, h[:16], n, D_BASIS[0][:16], D_BASIS[1], D_SYS1[0][:16], D_SYS1[1]))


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
    return {p: _get(p, timeout=timeout)[0] for p in pfade}


def status_api(timeout=8):
    code, body = _get(STATUS_API, timeout=timeout)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    """Sequentiell, je Seite hoechstens alle SEITE_PAUSE_S s, bis loading=false oder dauer s.

    000 waehrend des Boots zaehlt nicht als Fehler (Dienst startet noch). 5xx wird vermerkt.
    """
    erg = {p: [] for p in pfade}
    stat_l = []
    t0 = time.time()
    last = {p: -1e9 for p in pfade}
    last_st = -1e9
    x5 = []
    ende_t = None
    while time.time() - t0 < dauer:
        now = time.time()
        if now - last_st >= min(2.0, float(SEITE_PAUSE_S)):
            code, d = status_api(timeout=8)
            loading = d.get("loading") if isinstance(d, dict) else None
            err = d.get("error") if isinstance(d, dict) else None
            stat_l.append((round(now - t0, 1), code, loading, err))
            last_st = now
            if loading is False:
                ende_t = now - t0
                break
        due = [p for p in pfade if now - last[p] >= SEITE_PAUSE_S]
        if not due:
            time.sleep(0.25)
            continue
        p = due[0]
        ts = time.time()
        code, body = _get(p, timeout=10)
        erg[p].append((round(ts - t0, 1), code, b'id="sbLoading"' in body or b"Dashboard startet" in body))
        last[p] = ts
        if code.startswith("5"):
            x5.append((p, round(ts - t0, 1), code))
    return erg, stat_l, ende_t, x5


def endpruefung(pfade, vorher_s):
    """Nach Boot-Ende: jede Seite bis zu END_VERSUCHE mal, Timeout END_TIMEOUT s."""
    fehler, info = [], []
    koerper = {}
    for p in pfade:
        codes = []
        body = b""
        ok = False
        saw5 = False
        for _i in range(END_VERSUCHE):
            code, body = _get(p, timeout=END_TIMEOUT)
            codes.append(code)
            if code.startswith("5"):
                saw5 = True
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


def _unit_snap(dienst):
    snap = {"pid": "", "ts": "", "active": ""}
    try:
        r = subprocess.run(["systemctl", "show", dienst, "-p", "MainPID", "-p", "ActiveEnterTimestamp", "-p", "ActiveState"],
                           capture_output=True, text=True, timeout=8)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                key = {"MainPID": "pid", "ActiveEnterTimestamp": "ts", "ActiveState": "active"}.get(k)
                if key:
                    snap[key] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return snap


def restart_dienst(dienst):
    before = _unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd)
        except OSError:
            rc = 127
        after = _unit_snap(dienst)
        neu = not (before.get("pid") and after.get("pid") == before["pid"] and before.get("ts") == after["ts"])
        if rc == 0 and neu and after.get("active") in ("active", "activating", "reloading", ""):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def journal_fehler(seit):
    try:
        r = subprocess.run(["journalctl", "-u", DIENST, "--since", seit, "--no-pager", "-o", "cat"],
                           capture_output=True, text=True, timeout=20)
        zeilen = (r.stdout or "").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None, []
    fehl = [ln for ln in zeilen if "Traceback" in ln or "KeyError: 'loading'" in ln or "sysBoot Hinweis" in ln]
    return zeilen, fehl


def planen(root):
    pfad = os.path.join(root, DASH)
    if not os.path.isfile(pfad):
        raise Stop("STOP: %s fehlt" % pfad)
    raw = open(pfad, "rb").read()
    h, n = stand(raw)
    neu, art = d_neu(raw.decode("utf-8"))
    lage = basis_ok(h, n, art)
    print("%s sha256 %s bytes %d (%s)" % (DASH, h[:16], n, lage))
    return {"pfad": pfad, "raw": raw, "neu": neu.encode("utf-8"), "art": art, "lage": lage}


def datei_pruefen(plan):
    neu = plan["neu"]
    if plan["art"] == "neu" and stand(neu) != D_ENDE:
        raise Stop("STOP: berechneter Endstand %s/%d, erwartet %s/%d" % (
            stand(neu)[0][:16], stand(neu)[1], D_ENDE[0][:16], D_ENDE[1]))
    compile(neu.decode("utf-8"), DASH, "exec")
    print("compile ok, Endstand %s/%d" % (D_ENDE[0][:16], D_ENDE[1]))


def rueckbau(geaendert):
    for pfad, bak in reversed(geaendert):
        try:
            schreibe(pfad, open(bak, "rb").read(), vorbild=bak)
            print("Rollback: %s aus %s" % (os.path.basename(pfad), os.path.basename(bak)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (pfad, exc))


def _boot_info(erg, stat_l, ende_t, x5):
    info = []
    n_boot = 0
    for p in sorted(erg):
        r = erg[p]
        codes = {}
        for _t, c, _lb in r:
            codes[c] = codes.get(c, 0) + 1
        boot = sum(1 for _t, c, lb in r if c == "200" and lb)
        n_boot += boot
        info.append("  %-22s %3d Abrufe %s, davon %d mit Ladehinweis (Boot-Phase)" % (
            p, len(r), " ".join("%s:%d" % kv for kv in sorted(codes.items())) or "keine", boot))
    lade = [s for s in stat_l if s[1] == "200"]
    t_true = [s[0] for s in lade if s[2] is True]
    t_false = [s[0] for s in lade if s[2] is False]
    if t_true and t_false:
        info.append("  %s: loading=true bis %.1f s, loading=false ab %.1f s" % (STATUS_API, max(t_true), min(t_false)))
    elif t_false:
        info.append("  %s: loading=false ab %.1f s" % (STATUS_API, min(t_false)))
    elif t_true:
        info.append("  %s: loading=true bis %.1f s, nicht false geworden" % (STATUS_API, max(t_true)))
    elif not lade:
        info.append("  Hinweis: %s waehrend der Boot-Phase nicht erreichbar" % STATUS_API)
    if ende_t is not None:
        info.append("  Boot-Ende (loading=false) nach %.1f s" % ende_t)
    info.append("  Abrufe mit Ladehinweis (Boot-Phase) gesamt: %d" % n_boot)
    if x5:
        info.append("  5xx in der Boot-Phase: %s" % ", ".join("%s@%.1fs=%s" % e for e in x5[:8]))
    return info, n_boot


def anwenden(root, dry, kein, live=True, boot_max=None):
    if boot_max is None:
        boot_max = BOOT_MAX_S
    plan = planen(root)
    datei_pruefen(plan)
    if plan["art"] == "schon":
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart (waere: %s %s -> Endstand %s/%d)" % (
            DASH, plan["lage"], D_ENDE[0][:16], D_ENDE[1]))
        return 0
    vorher_s = messen(SEITEN + APIS) if live else {}
    if live:
        for p, c in sorted(vorher_s.items()):
            print("Vorher %s -> %s" % (p, c))
        c, d = status_api()
        print("Vorher %s -> %s %s" % (STATUS_API, c, json.dumps(
            {k: d.get(k) for k in ("loading", "error", "selftest", "first_update_s")}, ensure_ascii=False)[:220]))
    sns = echte_seriennummern(root)
    st = stempel()
    geaendert = []
    try:
        bak = sichern(plan["pfad"], st)
        print("Backup", bak)
        geaendert.append((plan["pfad"], bak))
        schreibe(plan["pfad"], plan["neu"], vorbild=plan["pfad"])
        nach = open(plan["pfad"], "rb").read()
        if stand(nach) != D_ENDE:
            raise Stop("STOP: %s nach Schreiben %s/%d, erwartet %s/%d" % (
                DASH, stand(nach)[0], stand(nach)[1], D_ENDE[0], D_ENDE[1]))
        print("geschrieben %s sha256 %s bytes %d" % (DASH, stand(nach)[0], stand(nach)[1]))
        if not live or kein:
            print("Neustart uebersprungen%s" % (
                " (--kein-neustart): wirkt erst nach sudo systemctl restart %s" % DIENST if kein else ""))
            return 0
        seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(1.1)
        rc = restart_dienst(DIENST)
        if rc != 0:
            raise Stop("STOP Neustart rc %s" % rc)
        print("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (
            SEITE_PAUSE_S, boot_max))
        erg, stat_l, ende_t, x5 = boot_messung(SEITEN + APIS, boot_max)
        info, n_boot = _boot_info(erg, stat_l, ende_t, x5)
        for z in info:
            print(z)
        fehler = []
        if x5:
            fehler.append("5xx in der Boot-Phase: %s @ %.1f s -> %s" % (x5[0][0], x5[0][1], x5[0][2]))
        if ende_t is None:
            fehler.append("%s: loading nach %d s nicht false" % (STATUS_API, boot_max))
        else:
            print("Endpruefung nach Boot-Ende: alle Seiten, bis zu %d Versuche, Timeout %d s ..." % (
                END_VERSUCHE, END_TIMEOUT))
            fe, ei, koerper = endpruefung(SEITEN + APIS, vorher_s)
            for z in ei:
                print(z)
            fehler.extend(fe)
            body = koerper.get("/", b"")
            txt = body.decode("utf-8", "replace")
            for sn in sns:
                if sn and sn in txt:
                    raise Stop("STOP: Seriennummer in /")
            print("echte Seriennummern in der Seite: 0")
            if 'id="sbLoading"' in txt:
                fehler.append("/ zeigt nach Boot-Ende noch den Ladehinweis")
        zeilen, jf = journal_fehler(seit)
        if zeilen is None:
            fehler.append("Journal nicht lesbar")
        elif jf:
            fehler.append("Journal seit Neustart: %s" % jf[0][:150])
        else:
            n_hw = sum(1 for z in zeilen if "Seite vor dem ersten Voll-Update" in z)
            n_to = sum(1 for z in zeilen if "Ladehinweis nach" in z and "beendet" in z)
            extra = []
            if n_hw:
                extra.append("%d x Ladeseite statt Fehler" % n_hw)
            if n_to:
                extra.append("%d x Sicherheits-Timeout" % n_to)
            print("Journal %s seit Neustart (%d Zeilen) ohne Traceback / KeyError 'loading' / 'sysBoot Hinweis'%s" % (
                DIENST, len(zeilen), (", " + ", ".join(extra)) if extra else ""))
        if fehler:
            raise Stop("STOP: " + "; ".join(fehler[:4]))
        print("ok, Dienst: %s neu gestartet, sonst nichts" % DIENST)
        return 0
    except (Stop, OSError) as exc:
        print(exc if isinstance(exc, Stop) else "STOP: %s" % exc)
        rueckbau(geaendert)
        if live and not kein and geaendert:
            restart_dienst(DIENST)
        return 2 if isinstance(exc, Stop) else 1


# ---------------------------------------------------------------- selftest

def _flask_ok():
    try:
        import flask
        return bool(flask)

    except ImportError:
        return False


def _venv_pythons():
    cands = []
    env = os.environ.get("SYSBOOT_PYTHON")
    if env:
        cands.append(env)
    cands.extend([VENV_PY, VENV_PY + "3",
                  os.path.join(BASIS, "venv", "bin", "python"),
                  os.path.join(BASIS, "venv", "bin", "python3")])
    # nicht realpath: venv/bin/python ist oft ein Symlink auf denselben System-Interpreter,
    # execv dieses Pfads setzt aber sys.prefix auf das venv (Flask liegt dort).
    here = os.path.abspath(sys.executable)
    out = []
    for p in cands:
        try:
            ap = os.path.abspath(p)
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and ap != here and ap not in out and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


def _sim_ns(text, app, extras):
    import threading as _thr
    i2, j2 = _block(text, SYS_ANF, SYS_END, "sysBoot")
    i1, j1 = _block(text, ST1_ANF, ST1_END, "stabil1")
    ns = {"__name__": "sim", "app": app, "threading": _thr,
          "update_all": extras.get("update_all", lambda: None),
          "background_loop": extras.get("background_loop", lambda: None),
          "_lz_kick": lambda *a, **k: None, "_rw_start": lambda: None,
          "_alarm_status": lambda: None, "_rw_status": lambda: None, "_LZK": {},
          "_SDR_BASE": tempfile.gettempdir(), "_psh": None, "_PSH": None}
    ns.update({k: v for k, v in extras.items() if k not in ns or k in ("update_all", "background_loop")})
    return ns, compile(text[i2:j2] + "\n\n" + text[i1:j1] + "\n", "sim_dash", "exec")


def _sim(text, label):
    """sysBoot- und stabil1-Block in Original-Reihenfolge mit Flask; Boot-Phase nachstellen."""
    if not _flask_ok():
        print("selftest Hinweis: flask fehlt hier - Laufzeit-Simulation uebersprungen")
        return None
    import contextlib
    import io
    import threading
    import flask
    app = flask.Flask("sim_" + label)
    gate = threading.Event()
    calls = {"bg": 0}

    @app.route("/")
    def idx():
        return "<html><body><p>Uebersicht</p></body></html>"

    @app.route("/umwelt")
    def umwelt():
        if not gate.is_set():
            raise KeyError("noch keine Daten")
        return "<html><body>Umwelt</body></html>"

    def upd():
        gate.wait(5)

    ns, code = _sim_ns(text, app, {"update_all": upd, "background_loop": lambda: calls.__setitem__("bg", 1)})
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        exec(code, ns)
    app.logger.disabled = True
    c = app.test_client()
    res = {}
    sb = ns["_SB"]
    res["sb_keys_loading"] = "loading" in sb
    res["selftest"] = sb.get("selftest") if isinstance(sb, dict) else None
    with contextlib.redirect_stdout(log):
        r1 = c.get("/")
        r2 = c.get("/umwelt")
        r3 = c.get(STATUS_API)
    res["boot"] = (r1.status_code, 'id="sbLoading"' in r1.get_data(as_text=True), r2.status_code,
                   "Dashboard startet" in r2.get_data(as_text=True), r3.get_json())
    with contextlib.redirect_stdout(log):
        ns["_sb_start_updates"]()
        time.sleep(0.2)
        gate.set()
        for _ in range(50):
            if calls["bg"]:
                break
            time.sleep(0.1)
        r4 = c.get("/")
        r5 = c.get("/umwelt")
        r6 = c.get(STATUS_API)
    res["nach"] = (r4.status_code, 'id="sbLoading"' in r4.get_data(as_text=True), r5.status_code, r6.get_json())
    res["log"] = log.getvalue()
    psh = ns.get("_SB_PSH")
    if psh is not None:
        txt = ns["_sb_eval"]("failed", 5, 1000.0, psh)
        res["psh"] = (txt is None and psh["down"] == 1000.0 and "loading" not in psh,
                      "loading" in ns["_SB"] and "hist" not in ns["_SB"])
    return res


def _sim_timeout(text):
    """update_all haengt: nach SB_LOAD_MAX_S=1 muss loading=False sein, Voll-Update laeuft weiter."""
    if not _flask_ok():
        return None
    import contextlib
    import io
    import threading
    import flask
    app = flask.Flask("sim_to")
    hold = threading.Event()
    done = {"n": 0}

    def upd():
        hold.wait(30)
        done["n"] = 1

    ns, code = _sim_ns(text, app, {"update_all": upd, "background_loop": lambda: done.__setitem__("bg", 1)})
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        exec(code, ns)
        ns["SB_LOAD_MAX_S"] = 1
        ns["_sb_start_updates"]()
        time.sleep(1.6)
        loading = bool(ns["_SB"].get("loading"))
        first_done = ns["_SB"].get("first_done_t")
        hold.set()
        for _ in range(30):
            if done["n"]:
                break
            time.sleep(0.1)
    return {
        "loading_after_1s": loading,
        "first_done_at_timeout": first_done,
        "update_finished_later": done["n"] == 1,
        "log": log.getvalue(),
    }


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("SYSBOOT_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: System-Python hat kein Flask, starte mit %s" % py, flush=True)
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    syn = ("x = 1\n" + SYS_ANF + " ...\n_SB = {\"loading\": True}\n" + "def _sb_loading_after(resp):\n    try:\n" + LA_ALT +
           "    except Exception:\n        pass\n_SB_LOADING_PAGE = 1\ndef _sb_note():\n    x = " + NOTE_ALT +
           "\ndef _sb_wrap_view(fn):\n" + W_ALT + LOAD_ALT + "    except Exception:\n        pass\n" + SYS_END + "\n" +
           ST1_ANF + " =====\n" + ST1_DEF_ALT + "".join("y%d = _SB\n" % k for k in range(ST1_ALT_N - 1)) + ST1_END + "\n")
    n, a = d_neu(syn)
    assert a == "neu" and d_neu(n) == (n, "schon")
    compile(n, "syn", "exec")
    assert "SB_LOAD_MAX_S = 180" in n and "_sb_load_max" in n
    for schlecht in (syn.replace(ST1_END, ""), syn.replace(W_ALT, W_ALT + W_ALT), syn + "z = _SB_PSH\n",
                     syn.replace("y0 = _SB\n", ""), syn.replace(NOTE_ALT, "0"),
                     syn.replace(LOAD_ALT, LOAD_ALT + "SB_LOAD_MAX_S = 1\n")):
        try:
            d_neu(schlecht)
        except Stop:
            pass
        else:
            raise AssertionError("Anker-Guard")
    print("selftest synthetische Basis: Anker genau 1x, Idempotenz, Stops ok")

    kandidaten = []
    seen = set()
    for label, path in (("basis", os.path.join(root, DASH)),
                        ("pi-kopie", "/workspace/ana/base5/dashboard.py"),
                        ("pi-kopie2", "/workspace/ana/base2/dashboard.py"),
                        ("sysboot1", "/workspace/ana/sysboot1/dashboard.end.py")):
        try:
            if os.path.isfile(path):
                raw = open(path, "rb").read()
                h = stand(raw)
                if h in (D_BASIS, D_SYS1, D_ENDE) and h not in seen:
                    kandidaten.append((label, path, raw, h))
                    seen.add(h)
        except OSError:
            pass
    if not kandidaten:
        print("selftest: keine echte Basisdatei auf diesem Rechner - nur synthetisch (ok)")
        if not _flask_ok():
            print("selftest Hinweis: flask fehlt hier - kein venv-Python gefunden, Laufzeit-Simulation uebersprungen")
        print("selftest gruen")
        return 0

    neu_text = None
    for label, path, raw, h in kandidaten:
        text = raw.decode("utf-8")
        if h == D_ENDE:
            assert d_neu(text) == (text, "schon")
            print("selftest Endstand bereits angewandt (%s)" % label)
            neu_text = text
            continue
        neu, art = d_neu(text)
        assert art == "neu" and stand(neu.encode("utf-8")) == D_ENDE, "Endstand %s/%d" % stand(neu.encode("utf-8"))
        assert d_neu(neu) == (neu, "schon")
        compile(neu, DASH, "exec")
        print("selftest echte Basis (%s %s/%d) -> Endstand %s/%d, Idempotenz ok" % (
            label, h[0][:16], h[1], D_ENDE[0][:16], D_ENDE[1]))
        neu_text = neu
        if h == D_BASIS:
            alt = _sim(text, "alt")
            if alt is not None:
                assert alt["sb_keys_loading"] is False, "Ursache nicht nachgestellt"
                assert alt["boot"][0] == 500 and alt["boot"][2] == 500, alt["boot"][:4]
                assert "sysBoot Hinweis: 'loading'" in alt["log"]
                print("selftest Ursache nachgestellt (alt): _SB nach Import = stabil1-Dict ohne 'loading' -> Boot-Phase HTTP %d/%d, "
                      "\"sysBoot Hinweis: 'loading'\"" % (alt["boot"][0], alt["boot"][2]))
                assert alt["nach"][0] == 200
                print("selftest alt nach erstem Voll-Update: wieder 200 (loading=False erst nach update_all, auch im falschen Dict)")

    if neu_text:
        nn = _sim(neu_text, "neu")
        if nn is not None:
            assert nn["sb_keys_loading"] is True and str(nn["selftest"]).startswith("sysBoot selftest ok"), nn["selftest"]
            b = nn["boot"]
            assert b[0] == 200 and b[1] and b[2] == 200 and b[3] and b[4].get("loading") is True and "error" not in b[4], b
            v = nn["nach"]
            assert v[0] == 200 and not v[1] and v[2] == 200 and v[3].get("loading") is False and "error" not in v[3], v
            assert "sysBoot Hinweis" not in nn["log"] and "Traceback" not in nn["log"]
            assert nn["psh"] == (True, True), nn["psh"]
            print("selftest neu: Boot-Phase / -> 200 + Ladehinweis, Fehlerseite -> 200 Ladeseite, Status loading=true; "
                  "danach 200 ohne Hinweis, loading=false; sysBoot-selftest ok; stabil1 rechnet auf _SB_PSH getrennt")
        to = _sim_timeout(neu_text)
        if to is not None:
            assert to["loading_after_1s"] is False, to
            assert to["first_done_at_timeout"] is None, "Timeout darf update_all nicht abbrechen"
            assert to["update_finished_later"] is True
            assert "Ladehinweis nach 1 s beendet" in to["log"]
            print("selftest Timeout: update_all haengt, loading nach 1 s false, Voll-Update laeuft weiter")

    tmp = tempfile.mkdtemp(prefix="apply-%s-st-" % KENNUNG)
    try:
        for label, path, raw, h in kandidaten:
            if h == D_ENDE:
                continue
            ziel = os.path.join(tmp, DASH)
            for q in list(os.listdir(tmp)):
                os.remove(os.path.join(tmp, q))
            open(ziel, "wb").write(raw)
            assert anwenden(tmp, True, True, live=False) == 0 and open(ziel, "rb").read() == raw, "dry-run hat geschrieben"
            assert anwenden(tmp, False, True, live=False) == 0 and stand(open(ziel, "rb").read()) == D_ENDE
            assert anwenden(tmp, False, True, live=False) == 0
            baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG in p]
            assert baks, "kein Backup"
            rueckbau([(ziel, os.path.join(tmp, sorted(baks)[-1]))])
            assert open(ziel, "rb").read() == raw
            print("selftest Sandbox %s: dry-run, Endhash, Idempotenz, Backup, Rollback ok" % label)
        ziel = os.path.join(tmp, DASH)
        open(ziel, "wb").write(kandidaten[0][2] if kandidaten else b"x")
        if stand(open(ziel, "rb").read()) in (D_BASIS, D_SYS1, D_ENDE):
            open(ziel, "ab").write(b"# fremd\n")
            try:
                anwenden(tmp, False, True, live=False)
            except Stop as exc:
                assert "Basis stimmt nicht" in str(exc) or "nicht der Endstand" in str(exc)
            else:
                raise AssertionError("Hash-Guard")
            print("selftest Sandbox: Hash-Guard ok")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest gruen")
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
        live = os.path.abspath(a.basis) == BASIS or bool(os.environ.get("SYSBOOT_LIVE"))
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live, boot_max=a.messdauer)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
