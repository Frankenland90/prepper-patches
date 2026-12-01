#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-radarkarte2: Blackout-Radar-Karte zeigt nur dunkle Flaeche trotz vorhandener Kontur - Minimal-Diff.

Ursache: Nach apply-radarkarte liegt die Karte in lage_pages.py (Kachel /lokale-energie, #borMap).
Start ist setView(..., 9), der Ausschnitt liegt komplett im DE-Polygon. L.geoJSON faerbt mit
fillOpacity:1 in '#1a2740' - die lokale Kachel-Ebene greift nur im Fehlerfall, also bleibt eine
dunkle Flaeche ohne Karte. Die Kontur-Datei und die Kacheln z3-z8 sind vorhanden (200).

Aenderung nur lage_pages.py:
1) L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxNativeZoom:8,maxZoom:12,attribution:''})
   immer zuerst (unterste Ebene, Guard map._borT). Start-Zoom 9 skaliert z8-Kacheln hoch, statt leer.
   L.map zusaetzlich minZoom:3, maxZoom:12 (Welt-Knopf Zoom 2 wird auf 3 begrenzt, kein leeres Rauszoomen).
2) Umriss danach mit fillOpacity:0 (nur Linie) darueber. Fetch/no-cache bleibt. Keine externen URLs.
Basis: lage_pages.py 7f4c3605.../231679 (Stand nach radarkarte). Endstand f49bfc3c.../231706.
Neustart nur prepper-dashboard. Vorher/Nachher Seiten/APIs 200 ( /pi nur Hinweis, kein Rollback ),
HTML-Grep tileLayer+fillOpacity:0 in /lokale-energie, Journal ohne Traceback, keine Seriennummern.
Rollback bei rc != 0. Optionen: --selftest --dry-run --kein-neustart --basis."""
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
from datetime import datetime

KENNUNG = "radarkarte2"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
URL = os.environ.get("RADARKARTE_URL") or "http://127.0.0.1:5000"
FESTE_SN = ()
LP = "lage_pages.py"
LP_START = ("7f4c36052d5f9abebe26488ffc96c83e095cc9829f4fa6b8b9efe4bc4d20bdd6", 231679)
LP_ENDE = ("f49bfc3c66d2985242709fa6530227d9e9219d6dc031978b82c645f49290447b", 231706)
KACHEL_MARKER = "karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxNativeZoom:8,maxZoom:12,attribution:''}"
FILL_MARKER = "fillOpacity:0"
LP_ALT = (
    "        map=L.map('borMap',{zoomControl:false,attributionControl:false,keyboard:false}).setView([49.558,11.135],9);\n"
    "        map.on('popupopen',function(){var y=window.pageYOffset||0;requestAnimationFrame(function(){if(Math.abs((window.pageYOffset||0)-y)>2)window.scrollTo(0,y);});});\n"
    "        fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){\n"
    "          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:1}}).addTo(map);\n"
    "        }).catch(function(){\n"
    "          if(map&&!map._borT){map._borT=1;L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxZoom:8,attribution:''}).addTo(map);}\n"
    "        });\n"
)
LP_NEU = (
    "        map=L.map('borMap',{zoomControl:false,attributionControl:false,keyboard:false,minZoom:3,maxZoom:12}).setView([49.558,11.135],9);\n"
    "        map.on('popupopen',function(){var y=window.pageYOffset||0;requestAnimationFrame(function(){if(Math.abs((window.pageYOffset||0)-y)>2)window.scrollTo(0,y);});});\n"
    "        if(map&&!map._borT){map._borT=1;L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxNativeZoom:8,maxZoom:12,attribution:''}).addTo(map);}\n"
    "        fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){\n"
    "          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:0}}).addTo(map);\n"
    "        }).catch(function(){});\n"
)

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/blackout/radar", "/api/sdr/status", "/api/t4/status"]
WEICH = ["/pi"]  # nach dem Neustart nur Hinweis, kein Rollback
RADAR_SEITE = "/lokale-energie"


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
    if text.count(LP_NEU) == 1 and text.count(LP_ALT) == 0:
        return text, "schon"
    c = text.count(LP_ALT)
    if c != 1 or text.count(LP_NEU) != 0:
        raise Stop("STOP %s: Anker %d mal gefunden, erwartet 1" % (LP, c))
    neu = text.replace(LP_ALT, LP_NEU, 1)
    if neu.count(KACHEL_MARKER) != 1 or neu.count(FILL_MARKER) < 1 or len(neu.encode()) - len(text.encode()) != len(LP_NEU.encode()) - len(LP_ALT.encode()):
        raise Stop("STOP %s: Ergebnis unerwartet" % LP)
    if neu.find(KACHEL_MARKER) > neu.find("fillOpacity:0"):
        raise Stop("STOP %s: tileLayer nicht vor dem Umriss" % LP)
    return neu, "neu"


def basis_ok(h, n, art):
    if (h, n) == LP_ENDE and art == "schon":
        return "Endstand"
    if (h, n) == LP_START and art == "neu":
        return "Basis"
    if art == "schon":
        raise Stop("STOP %s: schon gepatcht, aber Hash %s/%d ist nicht der Endstand %s/%d" % (LP, h[:16], n, LP_ENDE[0][:16], LP_ENDE[1]))
    raise Stop("STOP %s: Hash %s/%d ist nicht die Basis %s/%d (Stand nach radarkarte)" % (LP, h[:16], n, LP_START[0][:16], LP_START[1]))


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


def journal_traceback(seit):
    try:
        r = subprocess.run(["journalctl", "-u", DIENST, "--since", seit, "--no-pager", "-o", "cat"],
                           capture_output=True, text=True, timeout=20)
        return [ln for ln in (r.stdout or "").splitlines() if "Traceback" in ln]
    except (OSError, subprocess.TimeoutExpired):
        return []


# ---------------------------------------------------------------- Kern

def planen(root):
    lp = os.path.join(root, LP)
    if not os.path.isfile(lp):
        raise Stop("STOP: %s fehlt" % lp)
    raw = open(lp, "rb").read()
    h, n = stand(raw)
    text = raw.decode("utf-8")
    neu, art = lp_neu(text)
    lage = basis_ok(h, n, art)
    print("%s sha256 %s bytes %d (%s)" % (LP, h[:16], n, lage if lage != "Basis" else "Basis nach radarkarte"))
    return {"lp": lp, "raw": raw, "neu": neu.encode("utf-8"), "art": art}


def datei_pruefen(plan, root):
    code = (
        "import sys,py_compile\n"
        "sys.path.insert(0,%r)\n"
        "py_compile.compile(%r,doraise=True,cfile=%r)\n"
        "import importlib.util as u\n"
        "sp=u.spec_from_file_location('lp_chk',%r)\n"
        "m=u.module_from_spec(sp);sp.loader.exec_module(m)\n"
        "s=m.page_lokale_energie('','')\n"
        "assert 'id=\"borMap\"' in s\n"
        "assert %r in s and %r in s\n"
        "assert s.find(%r) < s.find('L.geoJSON')\n"
        "assert \"fillOpacity:1\" not in s.split('id=\"borMap\"')[-1] or s.split('id=\"borMap\"')[-1].find('fillOpacity:0')>=0\n"
        "assert 'fillOpacity:0' in s and s.split('blackoutRadar')[-1].count('fillOpacity:1')==0\n"
        "assert not __import__('re').search(r\"tileLayer\\(\\s*['\\\"]https?:\", s)\n"
        "print('render ok')\n"
    )
    tmp = tempfile.mkdtemp(prefix="apply-" + KENNUNG + "-")
    try:
        pfad = os.path.join(tmp, "lp_chk.py")
        with open(pfad, "wb") as handle:
            handle.write(plan["neu"])
        if stand(plan["neu"]) != LP_ENDE:
            raise Stop("STOP: Endhash %s/%d, erwartet %s/%d" % (stand(plan["neu"])[0], stand(plan["neu"])[1], LP_ENDE[0], LP_ENDE[1]))
        r = subprocess.run([sys.executable, "-c", code % (root, pfad, os.path.join(tmp, "x.pyc"), pfad, KACHEL_MARKER, FILL_MARKER, KACHEL_MARKER)],
                           capture_output=True, text=True, timeout=60, cwd=tmp)
        if r.returncode != 0:
            raise Stop("STOP: lage_pages.py neu: %s" % ((r.stderr or r.stdout).strip().splitlines() or ["?"])[-1][:200])
        print("compile ok, Seite rendert, tileLayer unter dem Umriss, fillOpacity:0")
        if shutil.which("node"):
            js = os.path.join(tmp, "bor.js")
            r2 = subprocess.run([sys.executable, "-c",
                                 "import importlib.util as u\nsp=u.spec_from_file_location('m',%r)\n"
                                 "m=u.module_from_spec(sp);sp.loader.exec_module(m)\n"
                                 "s=m.page_lokale_energie('','')\n"
                                 "i=s.find('/* blackoutRadar */')\n"
                                 "a=s.rfind('<script>',0,i)+8\n"
                                 "b=s.find('</script>',i)\n"
                                 "open(%r,'w').write(s[a:b])\n" % (pfad, js)],
                                capture_output=True, text=True, timeout=60, cwd=tmp)
            if r2.returncode != 0 or subprocess.call(["node", "--check", js]) != 0:
                raise Stop("STOP: Radar-Skript JS-Syntax")
            print("node --check Radar-Skript ok")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rueckbau(root, geaendert):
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


def html_ok(txt):
    if "id=\"borMap\"" not in txt:
        return "ohne Radar-Kachel"
    if KACHEL_MARKER not in txt:
        return "tileLayer-Aufruf (maxNativeZoom:8,maxZoom:12) fehlt"
    if txt.find(KACHEL_MARKER) > txt.find("L.geoJSON"):
        return "tileLayer steht nicht vor dem Umriss"
    if "fillOpacity:0" not in txt:
        return "Umriss ohne fillOpacity:0"
    block = txt[txt.find("/* blackoutRadar */"):txt.find("</script>", txt.find("/* blackoutRadar */")) if "/* blackoutRadar */" in txt else len(txt)]
    if "fillOpacity:1" in block:
        return "Umriss hat noch fillOpacity:1"
    if re.search(r"tileLayer\(\s*['\"]https?:", txt):
        return "externe Kachel-URL"
    return None


def anwenden(root, dry, kein, live=True):
    plan = planen(root)
    datei_pruefen(plan, root)
    if plan["art"] == "schon":
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart (waere: lage_pages.py patchen, %d -> %d Bytes)" % (LP_START[1], LP_ENDE[1]))
        return 0
    vorher_s = messen(SEITEN + APIS) if live else {}
    if live:
        for p, c in sorted(vorher_s.items()):
            print("Vorher %s -> %s" % (p, c))
    sns = echte_seriennummern(root)
    st = stempel()
    geaendert = []
    seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
    try:
        bak = sichern(plan["lp"], st)
        print("Backup", bak)
        geaendert.append(("datei", plan["lp"], bak))
        schreibe(plan["lp"], plan["neu"], vorbild=plan["lp"])
        nach = open(plan["lp"], "rb").read()
        if stand(nach) != LP_ENDE:
            raise Stop("STOP: lage_pages.py nach Schreiben %s/%d, erwartet %s/%d" % (stand(nach)[0], stand(nach)[1], LP_ENDE[0], LP_ENDE[1]))
        print("geschrieben %s sha256 %s bytes %d" % (LP, stand(nach)[0], stand(nach)[1]))
        if not live or kein:
            print("Neustart uebersprungen%s" % (" (--kein-neustart): die Seite zeigt die Aenderung erst nach sudo systemctl restart %s" % DIENST if kein else ""))
            return 0
        rc = restart_dienst(DIENST)
        if rc != 0:
            raise Stop("STOP Neustart rc %s" % rc)
        pflicht = [p for p in SEITEN + APIS if p not in WEICH and vorher_s.get(p) == "200"]
        if RADAR_SEITE not in pflicht:
            pflicht.append(RADAR_SEITE)
        fehl, seiten = warte_200(pflicht, timeout=90)
        for p in seiten:
            print("GET %s -> 200" % p)
        if fehl:
            raise Stop("STOP: vorher 200, jetzt nicht: %s" % ", ".join(fehl))
        for p in WEICH:
            c0, c1 = vorher_s.get(p), _get(p)[0]
            if c1 != "200":
                print("Hinweis: %s antwortet %s (vorher %s) - kein Rollback" % (p, c1, c0 or "?"))
            else:
                print("GET %s -> 200" % p)
        for p, c in vorher_s.items():
            if c != "200" and p not in WEICH:
                print("Hinweis: %s war schon vorher %s" % (p, c))
        code, body = _get(RADAR_SEITE)
        txt = body.decode("utf-8", "replace")
        if code != "200":
            raise Stop("STOP: %s HTTP %s" % (RADAR_SEITE, code))
        err = html_ok(txt)
        if err:
            raise Stop("STOP: %s in der ausgelieferten Seite %s" % (err, RADAR_SEITE))
        print("HTML-Grep ok: %s enthaelt tileLayer(...,maxNativeZoom:8,maxZoom:12) vor dem Umriss mit fillOpacity:0" % RADAR_SEITE)
        kc, kb = _get("/static/bor-kontur.json")
        print("Hinweis: /static/bor-kontur.json -> %s (%d Bytes)" % (kc, len(kb)))
        print("Kachel z8 -> %s, z9-Fallback unnoetig (maxNativeZoom 8, Startzoom 9)" % _get("/karte/res/tiles/8/137/87.png")[0])
        for sn in sns:
            if sn and sn in txt:
                raise Stop("STOP: Seriennummer in %s" % RADAR_SEITE)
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
        if live and not kein and geaendert:
            restart_dienst(DIENST)
        return 2 if isinstance(exc, Stop) else 1


# ---------------------------------------------------------------- Selbsttest

def selftest(root=BASIS):
    assert "http://" not in LP_NEU and "https://" not in LP_NEU and '"""' not in LP_NEU
    assert LP_NEU.count("tileLayer") == 1 and "maxNativeZoom:8,maxZoom:12" in LP_NEU
    assert "fillOpacity:0" in LP_NEU and "fillOpacity:1" not in LP_NEU
    assert LP_NEU.find("tileLayer") < LP_NEU.find("geoJSON")
    assert "minZoom:3,maxZoom:12" in LP_NEU
    kopf, fuss = "x1\n    ", "        layer=L.layerGroup().addTo(map);\n"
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
    lp = os.path.join(root, LP)
    if not os.path.isfile(lp):
        print("selftest: %s nicht gefunden - Sandbox uebersprungen" % lp)
        print("selftest gruen")
        return 0
    raw = open(lp, "rb").read()
    if stand(raw) not in (LP_START, LP_ENDE):
        print("selftest: %s Hash %s/%d ist nicht Basis/Endstand - Sandbox uebersprungen" % (LP, stand(raw)[0][:16], stand(raw)[1]))
        print("selftest gruen")
        return 0
    tmp = tempfile.mkdtemp(prefix="apply-%s-st-" % KENNUNG)
    try:
        ziel = os.path.join(tmp, LP)
        if stand(raw) == LP_ENDE:
            print("selftest: Basis ist schon Endstand - synthetische Basis aus Endstand rueckgebaut")
            text = raw.decode("utf-8")
            if text.count(LP_NEU) != 1:
                raise AssertionError("Endstand ohne Anker")
            open(ziel, "wb").write(text.replace(LP_NEU, LP_ALT, 1).encode("utf-8"))
        else:
            open(ziel, "wb").write(raw)
        assert stand(open(ziel, "rb").read()) == LP_START
        orig = open(ziel, "rb").read()
        assert anwenden(tmp, True, True, live=False) == 0
        assert open(ziel, "rb").read() == orig, "dry-run hat geschrieben"
        assert anwenden(tmp, False, True, live=False) == 0
        assert stand(open(ziel, "rb").read()) == LP_ENDE
        assert KACHEL_MARKER.encode() in open(ziel, "rb").read()
        assert b"fillOpacity:0" in open(ziel, "rb").read()
        assert anwenden(tmp, False, True, live=False) == 0
        baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG in p]
        assert baks, "kein Backup"
        assert not [p for p in os.listdir(tmp) if p.endswith("-tmp")]
        rueckbau(tmp, [("datei", ziel, os.path.join(tmp, sorted(baks)[-1]))])
        assert stand(open(ziel, "rb").read()) == LP_START
        print("selftest Sandbox ok (Patch, dry-run, Endhash, Idempotenz, Backup, Rollback)")
        open(ziel, "wb").write(b"def page_lokale_energie(a, b):\n    return 'x'\n")
        try:
            anwenden(tmp, False, True, live=False)
        except Stop:
            print("selftest Anker-Stop ok")
        else:
            # anwenden fängt Stop und gibt 2 zurueck, wenn es im try von anwenden landet - lp_neu wirft in planen
            raise AssertionError("Stop erwartet")
    except Stop as exc:
        if "Anker" in str(exc) or "Hash" in str(exc) or "nicht die Basis" in str(exc):
            print("selftest Anker-Stop ok")
        else:
            raise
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
