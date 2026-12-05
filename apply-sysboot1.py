#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sysboot1: KeyError 'loading' in sysBoot direkt nach dem Neustart von prepper-dashboard - Minimal-Diff.

Basis am Pi: dashboard.py 701aa82f.../1483438 (Stand nach stabil2).
Ursache (belegt): Zwei Bloecke benutzen denselben Modul-Global _SB.
  - sysBoot (Z. 17599): _SB = {"t0", "loading": True, "first_s", ..., "slow", "n_slow", "selftest"}
  - stabil1 (Z. 26565, kam spaeter dazu): _SB = {"hist", "down", "bad_t", "armed", "try_t", "sent_t", "loaded"}
  Der stabil1-Block steht weiter unten und ersetzt beim Import das sysBoot-Dict. Die sysBoot-Funktionen
  (_w Z. 17741, _sb_loading_after Z. 17646, _sb_api_status, _sb_note) lesen _SB erst zur Laufzeit -> sie sehen
  das stabil1-Dict ohne 'loading'. Folge: jede Seite wirft KeyError 'loading' (Flask -> Traceback, HTTP 500),
  der Hinweis-Haken loggt "sysBoot Hinweis: 'loading'", bis _sb_first_update() nach ~5 s _SB["loading"]=False
  setzt - dann existiert der Schluessel (im falschen Dict) und der Fehler verschwindet. Darum genau ~5 s.
  Nebenwirkung bisher: Ladeseite/Ladehinweis beim Start nie aktiv, /api/sysboot/status liefert nur {"error": "'t0'"}.
Aenderung nur dashboard.py:
  1) stabil1-Block: eigener Name _SB_PSH statt _SB (13 Stellen, nur zwischen '# ===== stabil1:' und '# ===== /stabil1 ====='),
     Logik unveraendert. Damit bleibt das sysBoot-_SB vollstaendig (Semantik wie geplant: beim Start Ladeseite bzw. Hinweis, danach normal).
  2) sysBoot defensiv: _w liest loading per _SB.get('loading') in try/except (fehlt er: normale Seite statt KeyError);
     _sb_loading_after und _sb_note ebenfalls _SB.get('loading').
Guard: Basis 701aa82f.../1483438 oder eigener Endstand, jeder Anker genau einmal.
Neustart nur prepper-dashboard. Messung >= 60 s ab Neustart: alle Seiten parallel jede Sekunde abrufen (auch in der Boot-Phase),
Seiten 200 (kein 5xx), /api/sysboot/status loading -> false, Journal prepper-dashboard seit Neustart ohne Traceback/KeyError/
'sysBoot Hinweis'. /pi nur Hinweis (30 s). Keine Seriennummern. Rollback bei Fehler.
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
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

KENNUNG = "sysboot1"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
URL = os.environ.get("SYSBOOT_URL") or "http://127.0.0.1:5000"
FESTE_SN = ()
DASH = "dashboard.py"
D_BASIS = ("701aa82feecbfa2cf97fe92b35dcd58ca89bab964f4646da66e36f278a8351db", 1483438)
D_ENDE = ("d8c0b9aea0982ee0a28d67cea2e5f35e05241d4ff2089cb512504fdd6038d8bd", 1483744)
MESS_SEK = int(os.environ.get("SYSBOOT_MESS_SEK") or 60)

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/blackout/radar", "/api/sdr/status", "/api/t4/status"]
WEICH = ["/pi"]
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


def d_neu(text):
    """(neuer Text, 'neu'|'schon'). Jeder Anker genau einmal, sonst Stop."""
    i1, j1 = _block(text, ST1_ANF, ST1_END, "stabil1")
    st1 = text[i1:j1]
    schon_st1 = st1.count(ST1_DEF_NEU) == 1 and len(re.findall(r"\b_SB\b", st1)) == 0
    schon_sys = all(text.count(n) == 1 and text.count(a) == 0 for a, n, _ in ERSETZ)
    if schon_st1 and schon_sys:
        return text, "schon"
    if schon_st1 or any(text.count(n) for _a, n, _ in ERSETZ) or text.count("sysboot1") or re.search(r"\b_SB_PSH\b", text):
        raise Stop("STOP %s: teilweise gepatcht - bitte pruefen, nichts geaendert" % DASH)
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
    if re.search(r"_SB\[\"loading\"\]", neu[neu.index(SYS_ANF):neu.index(SYS_END)].split("def _sb_api_status")[0].split("def _sb_note")[0]
                 .split("def _sb_loading_after")[1].split("_SB_LOADING_PAGE")[0]):
        raise Stop("STOP: _sb_loading_after liest noch _SB['loading']")
    return neu, "neu"


def basis_ok(h, n, art):
    if (h, n) == D_ENDE and art == "schon":
        return "Endstand"
    if (h, n) == D_BASIS and art == "neu":
        return "Basis stabil2 (Pi)"
    if art == "schon":
        raise Stop("STOP %s: schon gepatcht, aber Hash %s/%d ist nicht der Endstand %s/%d" % (DASH, h[:16], n, D_ENDE[0][:16], D_ENDE[1]))
    raise Stop("STOP %s: Basis stimmt nicht: Hash %s/%d, erwartet %s/%d" % (DASH, h[:16], n, D_BASIS[0][:16], D_BASIS[1]))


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


def messen(pfade):
    return {p: _get(p)[0] for p in pfade}


def warte_200(pfade, timeout=90):
    t0 = time.time()
    offen = list(pfade)
    seiten = {}
    while offen and time.time() - t0 < timeout:
        noch = []
        for p in offen:
            code, body = _get(p)
            if code == "200":
                seiten[p] = body
            else:
                noch.append(p)
        offen = noch
        if offen:
            time.sleep(2)
    return offen, seiten


def status_api():
    code, body = _get(STATUS_API)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    """Ab sofort (direkt nach dem Neustart) jede Seite jede Sekunde abrufen, parallel, mindestens dauer s."""
    erg = {p: [] for p in pfade}
    stat_l = []
    ende = time.time() + dauer
    t0 = time.time()

    def lauf(p):
        while time.time() < ende:
            ts = time.time()
            code, body = _get(p, timeout=10)
            erg[p].append((round(ts - t0, 1), code, b'id="sbLoading"' in body))
            time.sleep(max(0.0, 1.0 - (time.time() - ts)))

    def lauf_status():
        while time.time() < ende:
            ts = time.time()
            code, d = status_api()
            stat_l.append((round(ts - t0, 1), code, d.get("loading") if isinstance(d, dict) else None,
                           (d.get("error") if isinstance(d, dict) else None)))
            time.sleep(max(0.0, 1.0 - (time.time() - ts)))

    fs = [threading.Thread(target=lauf, args=(p,), daemon=True) for p in pfade]
    fs.append(threading.Thread(target=lauf_status, daemon=True))
    for f in fs:
        f.start()
    for f in fs:
        f.join(dauer + 30)
    return erg, stat_l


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
        neu = not (before.get("pid") and after.get("pid") == before["pid"] and before.get("ts") == after.get("ts"))
        if rc == 0 and neu and after.get("active") in ("active", "activating", "reloading", ""):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def journal_fehler(seit):
    """Traceback, KeyError 'loading' und 'sysBoot Hinweis' im Journal von prepper-dashboard seit dem Neustart."""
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
        raise Stop("STOP: berechneter Endstand %s/%d, erwartet %s/%d" % (stand(neu)[0][:16], stand(neu)[1], D_ENDE[0][:16], D_ENDE[1]))
    compile(neu.decode("utf-8"), DASH, "exec")
    print("compile ok, Endstand %s/%d" % (D_ENDE[0][:16], D_ENDE[1]))


def rueckbau(geaendert):
    for pfad, bak in reversed(geaendert):
        try:
            schreibe(pfad, open(bak, "rb").read(), vorbild=bak)
            print("Rollback: %s aus %s" % (os.path.basename(pfad), os.path.basename(bak)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (pfad, exc))


def auswerten(erg, stat_l, pflicht, sns):
    """-> (fehler-liste, info-zeilen)"""
    fehler, info = [], []
    n_boot = 0
    for p in sorted(erg):
        r = erg[p]
        codes = {}
        for _t, c, _lb in r:
            codes[c] = codes.get(c, 0) + 1
        boot = sum(1 for _t, c, lb in r if c == "200" and lb)
        n_boot += boot
        info.append("  %-22s %3d Abrufe %s, davon %d mit Ladehinweis (Boot-Phase)" % (
            p, len(r), " ".join("%s:%d" % kv for kv in sorted(codes.items())), boot))
        if p in WEICH:
            continue
        x5 = [(t, c) for t, c, _lb in r if c.startswith("5")]
        if x5 and p in pflicht:
            fehler.append("%s antwortet %s nach %.1f s" % (p, x5[0][1], x5[0][0]))
        letzte = [c for _t, c, _lb in r if c != "000"][-3:]
        if p in pflicht and (not letzte or any(c != "200" for c in letzte)):
            fehler.append("%s am Ende nicht 200 (%s)" % (p, ",".join(letzte) or "keine Antwort"))
    lade = [s for s in stat_l if s[1] == "200"]
    t_true = [s[0] for s in lade if s[2] is True]
    t_false = [s[0] for s in lade if s[2] is False]
    errs = sorted({s[3] for s in lade if s[3]})
    if t_true:
        info.append("  %s: loading=true bis %.1f s, loading=false ab %s s" % (STATUS_API, max(t_true), min(t_false) if t_false else "?"))
    elif t_false:
        info.append("  %s: loading=false ab %.1f s (Boot-Phase nicht erwischt)" % (STATUS_API, min(t_false)))
    if errs:
        fehler.append("%s meldet Fehler %s" % (STATUS_API, errs[0][:80]))
    if lade and not (lade[-1][2] is False):
        fehler.append("%s: loading am Ende nicht false" % STATUS_API)
    if not lade:
        info.append("  Hinweis: %s nicht erreichbar" % STATUS_API)
    info.append("  Abrufe mit Ladehinweis (Boot-Phase) gesamt: %d" % n_boot)
    return fehler, info, n_boot


def anwenden(root, dry, kein, live=True, mess_sek=MESS_SEK):
    plan = planen(root)
    datei_pruefen(plan)
    if plan["art"] == "schon":
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart (waere: %s %s -> Endstand %s/%d)" % (DASH, plan["lage"], D_ENDE[0][:16], D_ENDE[1]))
        return 0
    vorher_s = messen(SEITEN + APIS) if live else {}
    if live:
        for p, c in sorted(vorher_s.items()):
            print("Vorher %s -> %s" % (p, c))
        c, d = status_api()
        print("Vorher %s -> %s %s" % (STATUS_API, c, json.dumps({k: d.get(k) for k in ("loading", "error", "selftest")}, ensure_ascii=False)[:200]))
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
            raise Stop("STOP: %s nach Schreiben %s/%d, erwartet %s/%d" % (DASH, stand(nach)[0], stand(nach)[1], D_ENDE[0], D_ENDE[1]))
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
        pflicht = [p for p in SEITEN + APIS if p not in WEICH and vorher_s.get(p) == "200"]
        print("Messung %d s: %d Seiten/APIs parallel jede Sekunde ab Neustart (Boot-Phase eingeschlossen) ..." % (mess_sek, len(SEITEN + APIS)))
        erg, stat_l = boot_messung(SEITEN + APIS, mess_sek)
        fehl_rest, _s = warte_200([p for p in pflicht if not erg.get(p) or erg[p][-1][1] != "200"], timeout=30)
        fehler, info, n_boot = auswerten(erg, stat_l, pflicht, sns)
        for z in info:
            print(z)
        if fehl_rest:
            fehler.append("vorher 200, jetzt nicht: %s" % ", ".join(fehl_rest))
        if n_boot == 0:
            print("Hinweis: Boot-Phase war zu kurz, keine Seite mit Ladehinweis erwischt - Journal-Pruefung zaehlt")
        for p in WEICH:
            r = [c for _t, c, _lb in erg.get(p, [])]
            if "200" not in r:
                _f, ok = warte_200([p], timeout=30)
                print("Hinweis: %s %s (vorher %s, 30 s gewartet) - kein Rollback" % (p, "200" if p in ok else _get(p)[0], vorher_s.get(p) or "?"))
        for p, c in vorher_s.items():
            if c != "200" and p not in WEICH:
                print("Hinweis: %s war schon vorher %s" % (p, c))
        code, body = _get("/")
        txt = body.decode("utf-8", "replace")
        for sn in sns:
            if sn and sn in txt:
                raise Stop("STOP: Seriennummer in /")
        print("echte Seriennummern in der Seite: 0")
        if 'id="sbLoading"' in txt:
            fehler.append("/ zeigt nach %d s noch den Ladehinweis" % mess_sek)
        zeilen, jf = journal_fehler(seit)
        if zeilen is None:
            fehler.append("Journal nicht lesbar")
        elif jf:
            fehler.append("Journal seit Neustart: %s" % jf[0][:150])
        else:
            n_hw = sum(1 for z in zeilen if "Seite vor dem ersten Voll-Update" in z)
            print("Journal %s seit Neustart (%d Zeilen) ohne Traceback / KeyError 'loading' / 'sysBoot Hinweis'%s" % (
                DIENST, len(zeilen), (", %d x Ladeseite statt Fehler" % n_hw) if n_hw else ""))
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

def _sim(text, label):
    """sysBoot- und stabil1-Block in Original-Reihenfolge mit Flask ausfuehren; Boot-Phase nachstellen."""
    try:
        import flask
    except Exception:
        print("selftest Hinweis: flask fehlt hier - Laufzeit-Simulation uebersprungen")
        return None
    i2, j2 = _block(text, SYS_ANF, SYS_END, "sysBoot")
    i1, j1 = _block(text, ST1_ANF, ST1_END, "stabil1")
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

    import io
    import contextlib
    import threading as _thr
    ns = {"__name__": "sim", "app": app, "threading": _thr, "update_all": lambda: gate.wait(5),
          "background_loop": lambda: calls.__setitem__("bg", calls["bg"] + 1), "_lz_kick": lambda *a, **k: None,
          "_rw_start": lambda: None, "_alarm_status": lambda: None, "_rw_status": lambda: None, "_LZK": {},
          "_SDR_BASE": tempfile.gettempdir(), "_psh": None, "_PSH": None}
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        exec(compile(text[i2:j2] + "\n\n" + text[i1:j1] + "\n", "sim_" + label, "exec"), ns)
    app.logger.disabled = True
    c = app.test_client()
    res = {"log": log.getvalue()}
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
        res["psh"] = (txt is None and psh["down"] == 1000.0 and "loading" not in psh, "loading" in ns["_SB"] and "hist" not in ns["_SB"])
    return res


def selftest(root=BASIS):
    kandidaten = []
    for label, path in (("basis", os.path.join(root, DASH)), ("pi-kopie", "/workspace/ana/base5/dashboard.py"),
                        ("pi-kopie2", "/workspace/ana/base2/dashboard.py")):
        try:
            if os.path.isfile(path):
                raw = open(path, "rb").read()
                if stand(raw) in (D_BASIS, D_ENDE):
                    kandidaten.append((label, path, raw))
                    break
        except OSError:
            pass
    # synthetische Basis: Anker + Stops
    syn = ("x = 1\n" + SYS_ANF + " ...\n_SB = {\"loading\": True}\n" + "def _sb_loading_after(resp):\n    try:\n" + LA_ALT +
           "    except Exception:\n        pass\n_SB_LOADING_PAGE = 1\ndef _sb_note():\n    x = " + NOTE_ALT + "\ndef _sb_wrap_view(fn):\n" + W_ALT +
           SYS_END + "\n" + ST1_ANF + " =====\n" + ST1_DEF_ALT + "".join("y%d = _SB\n" % k for k in range(ST1_ALT_N - 1)) + ST1_END + "\n")
    n, a = d_neu(syn)
    assert a == "neu" and d_neu(n) == (n, "schon")
    compile(n, "syn", "exec")
    for schlecht in (syn.replace(ST1_END, ""), syn.replace(W_ALT, W_ALT + W_ALT), syn + "z = _SB_PSH\n",
                     syn.replace("y0 = _SB\n", ""), syn.replace(NOTE_ALT, "0")):
        try:
            d_neu(schlecht)
        except Stop:
            pass
        else:
            raise AssertionError("Anker-Guard")
    print("selftest synthetische Basis: Anker genau 1x, Idempotenz, Stops ok")
    if not kandidaten:
        print("selftest: keine echte Basisdatei auf diesem Rechner - nur synthetisch (ok)")
        print("selftest gruen")
        return 0
    label, path, raw = kandidaten[0]
    text = raw.decode("utf-8")
    if stand(raw) == D_BASIS:
        neu, art = d_neu(text)
        assert art == "neu" and stand(neu.encode("utf-8")) == D_ENDE, "Endstand %s/%d" % stand(neu.encode("utf-8"))
        assert d_neu(neu) == (neu, "schon")
        compile(neu, DASH, "exec")
        print("selftest echte Basis (%s %s/%d) -> Endstand %s/%d, Idempotenz ok" % (label, D_BASIS[0][:16], D_BASIS[1], D_ENDE[0][:16], D_ENDE[1]))
        alt = _sim(text, "alt")
        if alt is not None:
            assert alt["sb_keys_loading"] is False, "Ursache nicht nachgestellt"
            assert alt["boot"][0] == 500 and alt["boot"][2] == 500, alt["boot"][:4]
            assert "sysBoot Hinweis: 'loading'" in alt["log"]
            print("selftest Ursache nachgestellt (alt): _SB nach Import = stabil1-Dict ohne 'loading' -> Boot-Phase HTTP %d/%d, "
                  "\"sysBoot Hinweis: 'loading'\", Status-API %s" % (alt["boot"][0], alt["boot"][2], json.dumps(alt["boot"][4])[:60]))
            assert alt["nach"][0] == 200, "alt nach Boot"
            print("selftest alt nach erstem Voll-Update: wieder 200 (passt zum ~5-s-Fenster am Pi)")
        nn = _sim(neu, "neu")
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
    else:
        print("selftest: Basis ist schon Endstand (%s)" % label)
        neu = text
    tmp = tempfile.mkdtemp(prefix="apply-%s-st-" % KENNUNG)
    try:
        ziel = os.path.join(tmp, DASH)
        open(ziel, "wb").write(raw)
        assert anwenden(tmp, True, True, live=False) == 0 and open(ziel, "rb").read() == raw, "dry-run hat geschrieben"
        assert anwenden(tmp, False, True, live=False) == 0 and stand(open(ziel, "rb").read()) == D_ENDE
        assert anwenden(tmp, False, True, live=False) == 0
        baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG in p]
        if stand(raw) == D_BASIS:
            assert baks, "kein Backup"
            rueckbau([(ziel, os.path.join(tmp, sorted(baks)[-1]))])
            assert open(ziel, "rb").read() == raw
        open(ziel, "ab").write(b"# fremd\n")
        try:
            anwenden(tmp, False, True, live=False)
        except Stop as exc:
            assert "Basis stimmt nicht" in str(exc) or "nicht der Endstand" in str(exc)
        else:
            raise AssertionError("Hash-Guard")
        print("selftest Sandbox: dry-run schreibt nichts, Endhash, Idempotenz, Backup, Rollback, Hash-Guard ok")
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
    parser.add_argument("--messdauer", type=int, default=MESS_SEK)
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS or bool(os.environ.get("SYSBOOT_LIVE"))
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live, mess_sek=max(60, a.messdauer))
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
