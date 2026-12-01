#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-radarkarte: Blackout-Radar-Karte (Kachel /lokale-energie, #borMap) ohne Hintergrund - Minimal-Diff.

Ursache (aus dem Pi-Stand rekonstruiert, nicht am Pi gemessen): Die Radar-Karte steht NICHT in blackout_radar.py, sondern in lage_pages.py
(page_lokale_energie, Kachel BLACKOUT-RADAR). Sie hat keine Kachel-Ebene; der Hintergrund ("einfache Karte") ist allein der Laender-Umriss aus
static/bor-kontur.json, per fetch(...).catch(function(){}) geladen. Fehlt die Datei, ist sie kaputt oder liefert der Browser einen alten
Cache-Treffer (cache:'force-cache'), bleiben nur Punkte auf dunklem Grund - ohne Fehlermeldung. blackout_radar.py (88675 Bytes) ist unschuldig
(es haengt nur Punkte in die /karte-Seite).

Aenderung:
1) lage_pages.py: fetch mit cache:'no-cache' (Revalidierung statt Dauer-Cache), HTTP-Fehler zaehlt als Fehler, und NUR wenn der Umriss nicht
   kommt: einmalig L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxZoom:8,attribution:''}) als Notfall-Hintergrund
   (lokal, keine externe URL, kein Kachel-in-Kachel). Zoom damit 3-8. Anker: genau einmal.
2) static/bor-kontur.json: fehlt sie oder ist sie ungueltig, wird sie wiederhergestellt (sha256 siehe KONTUR_SHA); eine gueltige Datei bleibt.
Neustart nur prepper-dashboard. Vorher/Nachher: Seiten/APIs 200, HTML-Grep tileLayer in /lokale-energie, Kontur-Datei 200 und gueltig,
Journal ohne Traceback, keine Seriennummern; Rollback bei rc != 0. Optionen: --selftest --dry-run --kein-neustart --basis."""
from __future__ import annotations

import argparse
import base64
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
import zlib
from datetime import datetime

KENNUNG = "radarkarte"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
URL = os.environ.get("RADARKARTE_URL") or "http://127.0.0.1:5000"
FESTE_SN = ()
LP = "lage_pages.py"
KONTUR_REL = "static/bor-kontur.json"
KONTUR_SHA = "9481715d68db873ec4b74102a58ccadfd82b6e7d86fa8fe92ac9b67043bee91f"
KONTUR_LEN = 68480
LP_BEKANNT = ("e9ea014b5a4ff1214fc605be32c9b813fa1eee24c6394f83bdfe9108d43e5784", 230936)  # Stand nach haertungA3 (Rekonstruktion)
KACHEL_MARKER = "karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxZoom:8,attribution:''}"
LP_ALT = ("""fetch('/static/bor-kontur.json',{cache:'force-cache'}).then(function(r){return r.json();}).then(function(g){
          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:1}}).addTo(map);
        }).catch(function(){});
""")
LP_NEU = ("""fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){
          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:1}}).addTo(map);
        }).catch(function(){
          if(map&&!map._borT){map._borT=1;L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxZoom:8,attribution:''}).addTo(map);}
        });
""")
KONTUR_Z = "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"

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/blackout/radar", "/api/sdr/status", "/api/t4/status"]
RADAR_SEITE = "/lokale-energie"


class Stop(Exception):
    pass


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def kontur_bytes():
    d = zlib.decompress(base64.b64decode(KONTUR_Z))
    if sha256(d) != KONTUR_SHA or len(d) != KONTUR_LEN:
        raise Stop("STOP: eingebettete Kontur kaputt")
    return d


def kontur_gueltig(data):
    try:
        j = json.loads(data.decode("utf-8"))
        return j.get("type") == "FeatureCollection" and len(j.get("features") or []) >= 100
    except Exception:
        return False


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
    """Atomar: temp im selben Ordner, fsync, os.replace; Modus/Besitzer vom Vorbild (Datei oder Ordner)."""
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as handle:
        handle.write(daten)
        handle.flush()
        os.fsync(handle.fileno())
    st = os.stat(vorbild) if vorbild and os.path.exists(vorbild) else None
    if st is not None:
        mode = stat.S_IMODE(st.st_mode)
        if stat.S_ISDIR(st.st_mode):
            mode = 0o644
        os.chmod(tmp, mode)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    else:
        os.chmod(tmp, 0o644)
    os.replace(tmp, pfad)


def lp_neu(text):
    """-> (neuer Text, Art). Art: 'neu' | 'schon'. Anker genau einmal, sonst Stop."""
    if text.count(LP_NEU) == 1 and text.count(LP_ALT) == 0:
        return text, "schon"
    c = text.count(LP_ALT)
    if c != 1 or text.count(LP_NEU) != 0:
        raise Stop("STOP %s: Anker %d mal gefunden, erwartet 1" % (LP, c))
    neu = text.replace(LP_ALT, LP_NEU)
    if neu.count(KACHEL_MARKER) != 1 or len(neu) - len(text) != len(LP_NEU) - len(LP_ALT):
        raise Stop("STOP %s: Ergebnis unerwartet" % LP)
    return neu, "neu"


# ---------------------------------------------------------------- Messung

def _get(pfad, timeout=8):
    ziel = tempfile.mktemp(prefix="apply-" + KENNUNG + "-")
    try:
        r = subprocess.run(["curl", "-sS", "-m", str(timeout), "-o", ziel, "-w", "%{http_code}", URL + pfad],
                           capture_output=True, text=True, timeout=timeout + 3)
        code = (r.stdout or "").strip() or "000"
        body = open(ziel, "rb").read() if os.path.isfile(ziel) else b""
        return code, body
    except (OSError, subprocess.TimeoutExpired):
        return "000", b""
    finally:
        try:
            os.remove(ziel)
        except OSError:
            pass


def messen(pfade):
    return {p: _get(p)[0] for p in pfade}


def warte_200(pfade, timeout=60):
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
                snap[{"MainPID": "pid", "ActiveEnterTimestamp": "ts", "ActiveState": "active"}.get(k, "x")] = v.strip()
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


def journal_traceback(seit):
    try:
        r = subprocess.run(["journalctl", "-u", DIENST, "--since", seit, "--no-pager", "-o", "cat"],
                           capture_output=True, text=True, timeout=20)
        return [ln for ln in (r.stdout or "").splitlines() if "Traceback" in ln]
    except (OSError, subprocess.TimeoutExpired):
        return []


# ---------------------------------------------------------------- Kern

def planen(root):
    """Liest nur. -> dict mit Plan oder raises Stop."""
    lp = os.path.join(root, LP)
    kp = os.path.join(root, KONTUR_REL)
    if not os.path.isfile(lp):
        raise Stop("STOP: %s fehlt" % lp)
    raw = open(lp, "rb").read()
    h, n = sha256(raw), len(raw)
    bekannt = (h, n) == LP_BEKANNT
    text = raw.decode("utf-8")
    neu, art = lp_neu(text)
    print("%s sha256 %s bytes %d (%s)" % (LP, h[:16], n, "Basis bekannt" if bekannt else "Hash unbekannt, Anker genau einmal ok" if art == "neu" else "schon gepatcht"))
    kont = kontur_bytes()
    if os.path.islink(kp):
        kart = "link"
    elif not os.path.exists(kp):
        kart = "fehlt"
    else:
        kd = open(kp, "rb").read()
        kart = "ok" if kontur_gueltig(kd) else "ungueltig"
        print("%s vorhanden: %d Bytes sha %s, %s" % (KONTUR_REL, len(kd), sha256(kd)[:16], "gueltig" if kart == "ok" else "UNGUELTIG"))
    if kart == "fehlt":
        print("%s FEHLT -> wird wiederhergestellt (%d Bytes, sha %s)" % (KONTUR_REL, len(kont), KONTUR_SHA[:16]))
    elif kart == "link":
        print("Hinweis: %s ist ein Symlink, bleibt unveraendert" % KONTUR_REL)
    return {"lp": lp, "kp": kp, "raw": raw, "neu": neu.encode("utf-8"), "art": art, "kart": kart, "kont": kont}


def datei_pruefen(plan, root):
    """Compile + Seite rendern + Grep (ohne Dienst)."""
    code = ("import sys,py_compile\nsys.path.insert(0,%r)\npy_compile.compile(%r,doraise=True,cfile=%r)\n"
            "import importlib.util as u\nsp=u.spec_from_file_location('lp_chk',%r)\nm=u.module_from_spec(sp);sp.loader.exec_module(m)\n"
            "s=m.page_lokale_energie('','')\nassert 'id=\"borMap\"' in s and %r in s and \"bor-kontur.json\" in s\nprint('render ok')\n")
    tmp = tempfile.mkdtemp(prefix="apply-" + KENNUNG + "-")
    try:
        pfad = os.path.join(tmp, "lp_chk.py")
        with open(pfad, "wb") as handle:
            handle.write(plan["neu"])
        r = subprocess.run([sys.executable, "-c", code % (root, pfad, os.path.join(tmp, "x.pyc"), pfad, KACHEL_MARKER)],
                           capture_output=True, text=True, timeout=60, cwd=tmp)
        if r.returncode != 0:
            raise Stop("STOP: lage_pages.py neu: %s" % ((r.stderr or r.stdout).strip().splitlines() or ["?"])[-1][:200])
        print("compile ok, Seite rendert, tileLayer im Quelltext")
        # JS-Syntik der Radar-Skripte, wenn node da ist
        if shutil.which("node"):
            r2 = subprocess.run([sys.executable, "-c",
                                 "import importlib.util as u,re\nsp=u.spec_from_file_location('m',%r)\nm=u.module_from_spec(sp);sp.loader.exec_module(m)\n"
                                 "s=m.page_lokale_energie('','')\ni=s.find('/* blackoutRadar */')\na=s.rfind('<script>',0,i)+8\nb=s.find('</script>',i)\nopen(%r,'w').write(s[a:b])\n"
                                 % (pfad, os.path.join(tmp, "bor.js"))], capture_output=True, text=True, timeout=60, cwd=tmp)
            if r2.returncode == 0 and subprocess.call(["node", "--check", os.path.join(tmp, "bor.js")]) == 0:
                print("node --check Radar-Skript ok")
            else:
                raise Stop("STOP: Radar-Skript JS-Syntax")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rueckbau(root, geaendert):
    """geaendert: Liste (art, pfad, backup|None)."""
    for art, pfad, bak in reversed(geaendert):
        try:
            if bak:
                schreibe(pfad, open(bak, "rb").read(), vorbild=bak)
                print("Rollback: %s aus %s" % (os.path.basename(pfad), os.path.basename(bak)))
            elif art == "neu_datei" and os.path.exists(pfad):
                os.remove(pfad)
                print("Rollback: %s entfernt" % os.path.basename(pfad))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (pfad, exc))


def anwenden(root, dry, kein, live=True):
    plan = planen(root)
    datei_pruefen(plan, root)
    tun_lp = plan["art"] == "neu"
    tun_k = plan["kart"] in ("fehlt", "ungueltig")
    if not tun_lp and not tun_k:
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart (waere: lage_pages.py %s, Kontur %s)" % ("patchen" if tun_lp else "unveraendert", plan["kart"]))
        return 0
    vorher_s = messen(SEITEN + APIS + ["/" + KONTUR_REL]) if live else {}
    if live:
        for p, c in sorted(vorher_s.items()):
            print("Vorher %s -> %s" % (p, c))
    sns = echte_seriennummern(root)
    st = stempel()
    geaendert = []
    seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
    try:
        if tun_k:
            kd = os.path.dirname(plan["kp"])
            os.makedirs(kd, exist_ok=True)
            if plan["kart"] == "ungueltig":
                bak = sichern(plan["kp"], st)
                print("Backup", bak)
                geaendert.append(("datei", plan["kp"], bak))
            else:
                geaendert.append(("neu_datei", plan["kp"], None))
            schreibe(plan["kp"], plan["kont"], vorbild=plan["kp"] if os.path.exists(plan["kp"]) else kd)
            if sha256(open(plan["kp"], "rb").read()) != KONTUR_SHA:
                raise Stop("STOP: Kontur nach Schreiben abweichend")
            print("geschrieben %s sha256 %s bytes %d" % (KONTUR_REL, KONTUR_SHA, KONTUR_LEN))
        if tun_lp:
            bak = sichern(plan["lp"], st)
            print("Backup", bak)
            geaendert.append(("datei", plan["lp"], bak))
            schreibe(plan["lp"], plan["neu"], vorbild=plan["lp"])
            nach = open(plan["lp"], "rb").read()
            if nach != plan["neu"]:
                raise Stop("STOP: lage_pages.py nach Schreiben abweichend")
            print("geschrieben %s sha256 %s bytes %d" % (LP, sha256(nach), len(nach)))
        if not live or kein:
            print("Neustart uebersprungen%s" % (" (--kein-neustart): die Seite zeigt die Aenderung erst nach sudo systemctl restart %s" % DIENST if kein else ""))
            return 0
        rc = restart_dienst(DIENST) if tun_lp else 0
        if rc != 0:
            raise Stop("STOP Neustart rc %s" % rc)
        fehl, seiten = warte_200([p for p in SEITEN if vorher_s.get(p) == "200"] + [a for a in APIS if vorher_s.get(a) == "200"], timeout=90)
        for p in seiten:
            print("GET %s -> 200" % p)
        if fehl:
            raise Stop("STOP: vorher 200, jetzt nicht: %s" % ", ".join(fehl))
        for p, c in vorher_s.items():
            if c != "200" and p != "/" + KONTUR_REL:
                print("Hinweis: %s war schon vorher %s" % (p, c))
        code, body = _get(RADAR_SEITE)
        txt = body.decode("utf-8", "replace")
        if code != "200" or "id=\"borMap\"" not in txt:
            raise Stop("STOP: %s ohne Radar-Kachel (HTTP %s)" % (RADAR_SEITE, code))
        if KACHEL_MARKER not in txt or txt.count("L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png'") < 1:
            raise Stop("STOP: tileLayer-Aufruf fehlt in der ausgelieferten Seite %s" % RADAR_SEITE)
        if re.search(r"tileLayer\(\s*['\"]https?:", txt):
            raise Stop("STOP: externe Kachel-URL in %s" % RADAR_SEITE)
        print("HTML-Grep ok: %s enthaelt L.tileLayer('/karte/res/tiles/...',{minZoom:3,maxZoom:8,...}) und Umriss-Fetch no-cache" % RADAR_SEITE)
        kc, kb = _get("/" + KONTUR_REL)
        if kc != "200" or not kontur_gueltig(kb):
            print("Hinweis: /%s liefert HTTP %s bzw. ungueltig - Notfall-Kacheln greifen" % (KONTUR_REL, kc))
        else:
            print("/%s -> 200, gueltig (%d Bytes)" % (KONTUR_REL, len(kb)))
        tk = _get("/karte/res/tiles/8/137/87.png")[0]
        print("Kachel z8 -> %s" % tk)
        for sn in sns:
            for p in (RADAR_SEITE,):
                if sn in txt:
                    raise Stop("STOP: Seriennummer in %s" % p)
        print("echte Seriennummern in der Seite: 0")
        tb = journal_traceback(seit)
        if tb:
            raise Stop("STOP: Traceback im Journal: %s" % tb[0][:150])
        print("Journal %s ohne Traceback seit Neustart" % DIENST)
        print("ok, Dienst: %s neu gestartet, sonst nichts" % DIENST)
        return 0
    except (Stop, OSError) as exc:
        print(exc if isinstance(exc, Stop) else "STOP: %s" % exc)
        rueckbau(root, geaendert)
        if live and not kein and tun_lp and geaendert:
            restart_dienst(DIENST)
        return 2 if isinstance(exc, Stop) else 1


# ---------------------------------------------------------------- Selbsttest

def selftest(root=BASIS):
    kontur_bytes()
    assert kontur_gueltig(kontur_bytes()) and not kontur_gueltig(b"{}") and not kontur_gueltig(b"")
    assert "http" not in LP_NEU and "\\" not in LP_NEU and '"""' not in LP_NEU
    assert LP_NEU.count("tileLayer") == 1 and "minZoom:3,maxZoom:8" in LP_NEU
    kopf, fuss = "x1\n    ", "      }\n"
    t = kopf + LP_ALT + fuss
    n, a = lp_neu(t)
    assert a == "neu" and n == kopf + LP_NEU + fuss
    n2, a2 = lp_neu(n)
    assert a2 == "schon" and n2 == n
    for schlecht in ("kein anker", t + LP_ALT, LP_NEU + LP_ALT):
        try:
            lp_neu(schlecht)
        except Stop:
            pass
        else:
            raise AssertionError("Anker-Guard")
    print("selftest Anker/Idempotenz ok")
    # Sandbox mit Kopie der Basis, wenn lage_pages.py vorhanden, sonst synthetisch nicht moeglich
    lp = os.path.join(root, LP)
    if not os.path.isfile(lp):
        print("selftest: %s nicht gefunden - Sandbox uebersprungen" % lp)
        return 0
    tmp = tempfile.mkdtemp(prefix="apply-%s-st-" % KENNUNG)
    try:
        shutil.copy2(lp, os.path.join(tmp, LP))
        os.makedirs(os.path.join(tmp, "static"))
        orig = open(os.path.join(tmp, LP), "rb").read()
        for fall in ("fehlt", "ungueltig", "ok"):
            kp = os.path.join(tmp, KONTUR_REL)
            if os.path.exists(kp):
                os.remove(kp)
            if fall == "ungueltig":
                open(kp, "wb").write(b"{}")
            if fall == "ok":
                open(kp, "wb").write(kontur_bytes())
            open(os.path.join(tmp, LP), "wb").write(orig)
            for q in [q for q in os.listdir(tmp) if ".bak-" + KENNUNG in q]:
                os.remove(os.path.join(tmp, q))
            assert anwenden(tmp, True, True, live=False) == 0
            assert open(os.path.join(tmp, LP), "rb").read() == orig, "dry-run hat geschrieben"
            assert anwenden(tmp, False, True, live=False) == 0
            assert sha256(open(kp, "rb").read()) == KONTUR_SHA or fall == "ok"
            assert KACHEL_MARKER.encode() in open(os.path.join(tmp, LP), "rb").read()
            assert anwenden(tmp, False, True, live=False) == 0   # zweiter Lauf: nichts zu tun
            baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG in p]
            assert baks, "kein Backup"
            assert not [p for p in os.listdir(tmp) if p.endswith("-tmp")]
            # Rollback-Pfad
            geaendert = [("datei", os.path.join(tmp, LP), os.path.join(tmp, sorted(baks)[-1]))]
            rueckbau(tmp, geaendert)
            assert open(os.path.join(tmp, LP), "rb").read() == orig
            print("selftest Sandbox %-9s ok (Patch, dry-run, Idempotenz, Backup, Rollback)" % fall)
        # Stop-Fall: Anker fehlt -> rc 2, nichts geaendert
        open(os.path.join(tmp, LP), "wb").write(b"def page_lokale_energie(a, b):\n    return 'x'\n")
        try:
            anwenden(tmp, False, True, live=False)
        except Stop:
            print("selftest Anker-Stop ok")
        else:
            raise AssertionError("Stop erwartet")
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
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=True)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
