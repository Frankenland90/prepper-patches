#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-radarkarte4: Welt- und EU-Ansicht der Blackout-Radar-Karte sitzen nicht - Minimal-Diff.

Basis am Pi: lage_pages.py 53575268.../232243 = Endstand von /workspace/apply-radarkarte3.py (01.12.).
Ursache: L.map hat minZoom:3 und maxBounds [[0,-1],[67,91]] mit Viscosity 0.8. Welt (w:[50,10,3])
wird damit nie weiter als Zoom 3, maxBounds schiebt bzw. klemmt EU/Welt an den Rand bei -1 Grad O.
fit() nimmt bei >=2 Zielen der Stufe fitBounds statt der Wunschansicht - bei EU/Welt beliebige Rahmen.
Die z2-Fallback-Ebene (maxNativeZoom:2) hat lokal nur eine Kachel (0-90 Grad O / 0-66 Grad N),
westlich von 0 Grad und suedlich davon bleibt es schwarz.

Aenderung nur lage_pages.py:
1) L.map minZoom:2, maxBounds [[-60,-180],[85,180]] ohne Viscosity (weltweit, klemmt EU/Welt nicht).
2) Neue unterste Ebene maxNativeZoom:0 (z0-Kachel deckt die ganze Welt, kein Schwarz) unter der
   bestehenden z2-Ebene; z2/z5-Ebenen minZoom:2; 200-km-Ebene (z10) unveraendert.
3) Welt-Knopf [35,10,2]; EU bleibt [50,10,4]; fit() rahmt EU und Welt immer per setView,
   DE/Bayern/Kalchreuth weiter per fitBounds - DE unveraendert.
Guard: Basis 53575268.../232243 (auch radarkarte1 7f4c3605.../231679 und radarkarte2
f49bfc3c.../231706 fuehren zum selben Endstand) oder eigener Endstand.
Neustart nur prepper-dashboard. Vorher/Nachher 200, /pi nur Hinweis (30 s), HTML-Grep, Journal ohne
Traceback, keine Seriennummern, Rollback bei rc != 0. Optionen: --selftest --dry-run --kein-neustart --basis."""
from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import re
import shutil
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

KENNUNG = "radarkarte4"
BASIS = "/home/fmg/prepper-dashboard"
DIENST = "prepper-dashboard"
URL = os.environ.get("RADARKARTE_URL") or "http://127.0.0.1:5000"
FESTE_SN = ()
LP = "lage_pages.py"
LP_R1 = ("7f4c36052d5f9abebe26488ffc96c83e095cc9829f4fa6b8b9efe4bc4d20bdd6", 231679)
LP_R2 = ("f49bfc3c66d2985242709fa6530227d9e9219d6dc031978b82c645f49290447b", 231706)
LP_V3 = ("53575268841eb8ab6a77b93e7f652245c564c52151a63f4579dd14d5c2b05acb", 232243)
LP_ENDE = ("310ea77a4ee396a47db609e401ceb02c75c4713aea30a0df0115f94906ae9785", 232441)
BASEN = {LP_V3: "radarkarte3 (Pi)", LP_R1: "radarkarte1", LP_R2: "radarkarte2"}
ZOOM_PRE = "var zoom={k:[49.558,11.135,9],b:[48.9,11.4,7],d:[51.2,10.5,6],e:[50,10,4],"
ZOOM_ALTS = (ZOOM_PRE + "w:[50,10,3]};", ZOOM_PRE + "w:[20,0,2]};")
ZOOM_NEU = ZOOM_PRE + "w:[35,10,2]};"
CAP_ZEILE = "var cap={k:11,b:8,d:6,e:5,w:3};"
DE_MARKER = "d:[51.2,10.5,6]"
EU_MARKER = "e:[50,10,4]"
FILL_MARKER = "fillOpacity:0"

R1_ALT = (
    "        map=L.map('borMap',{zoomControl:false,attributionControl:false,keyboard:false}).setView([49.558,11.135],9);\n"
    "        map.on('popupopen',function(){var y=window.pageYOffset||0;requestAnimationFrame(function(){if(Math.abs((window.pageYOffset||0)-y)>2)window.scrollTo(0,y);});});\n"
    "        fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){\n"
    "          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:1}}).addTo(map);\n"
    "        }).catch(function(){\n"
    "          if(map&&!map._borT){map._borT=1;L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxZoom:8,attribution:''}).addTo(map);}\n"
    "        });\n"
)
R2_ALT = (
    "        map=L.map('borMap',{zoomControl:false,attributionControl:false,keyboard:false,minZoom:3,maxZoom:12}).setView([49.558,11.135],9);\n"
    "        map.on('popupopen',function(){var y=window.pageYOffset||0;requestAnimationFrame(function(){if(Math.abs((window.pageYOffset||0)-y)>2)window.scrollTo(0,y);});});\n"
    "        if(map&&!map._borT){map._borT=1;L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',{minZoom:3,maxNativeZoom:8,maxZoom:12,attribution:''}).addTo(map);}\n"
    "        fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){\n"
    "          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:0}}).addTo(map);\n"
    "        }).catch(function(){});\n"
)
V3_ALT = (
    "        map=L.map('borMap',{zoomControl:false,attributionControl:false,keyboard:false,minZoom:3,maxZoom:12,maxBounds:[[0,-1],[67,91]],maxBoundsViscosity:0.8}).setView([49.558,11.135],9);\n"
    "        map.on('popupopen',function(){var y=window.pageYOffset||0;requestAnimationFrame(function(){if(Math.abs((window.pageYOffset||0)-y)>2)window.scrollTo(0,y);});});\n"
    "        if(map&&!map._borT){map._borT=1;var u='/karte/res/tiles/{z}/{x}/{y}.png',b='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7',h=49.558,o=11.135,dn=200/111.32,de=200/(111.32*Math.cos(h*Math.PI/180));\n"
    "        L.tileLayer(u,{minZoom:3,maxNativeZoom:2,maxZoom:12,attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        L.tileLayer(u,{minZoom:3,maxNativeZoom:5,maxZoom:12,attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        L.tileLayer(u,{minZoom:6,maxNativeZoom:10,maxZoom:12,bounds:[[h-dn,o-de],[h+dn,o+de]],attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        setTimeout(function(){map.invalidateSize();},0);}\n"
    "        fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){\n"
    "          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:0}}).addTo(map);\n"
    "        }).catch(function(){});\n"
)
ALTE = (R1_ALT, R2_ALT, V3_ALT)
R3_NEU = (
    "        map=L.map('borMap',{zoomControl:false,attributionControl:false,keyboard:false,minZoom:2,maxZoom:12,maxBounds:[[-60,-180],[85,180]]}).setView([49.558,11.135],9);\n"
    "        map.on('popupopen',function(){var y=window.pageYOffset||0;requestAnimationFrame(function(){if(Math.abs((window.pageYOffset||0)-y)>2)window.scrollTo(0,y);});});\n"
    "        if(map&&!map._borT){map._borT=1;var u='/karte/res/tiles/{z}/{x}/{y}.png',b='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7',h=49.558,o=11.135,dn=200/111.32,de=200/(111.32*Math.cos(h*Math.PI/180));\n"
    "        L.tileLayer(u,{minZoom:2,maxNativeZoom:0,maxZoom:12,attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        L.tileLayer(u,{minZoom:2,maxNativeZoom:2,maxZoom:12,attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        L.tileLayer(u,{minZoom:2,maxNativeZoom:5,maxZoom:12,attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        L.tileLayer(u,{minZoom:6,maxNativeZoom:10,maxZoom:12,bounds:[[h-dn,o-de],[h+dn,o+de]],attribution:'',errorTileUrl:b}).addTo(map);\n"
    "        setTimeout(function(){map.invalidateSize();},0);}\n"
    "        fetch('/static/bor-kontur.json',{cache:'no-cache'}).then(function(r){if(!r.ok)throw new Error('kontur');return r.json();}).then(function(g){\n"
    "          L.geoJSON(g,{interactive:false,style:{color:'#dbe4f0',weight:1.2,opacity:1,fillColor:'#1a2740',fillOpacity:0}}).addTo(map);\n"
    "        }).catch(function(){});\n"
)
FIT_ALT = (
    "      function fit(key){\n"
    "        if(!map) return;\n"
    "        var lv=stufe[key], pts=[];\n"
    "        if(key==='k') pts.push([49.558,11.135]);\n"
    "        ((LAST&&LAST.targets)||[]).forEach(function(t){\n"
    "          if(t.reserve||t.level!==lv||typeof t.lat!=='number') return;\n"
    "          pts.push([t.lat,t.lon]);\n"
    "        });\n"
    "        if(pts.length<2){var z=zoom[key]; if(z) map.setView([z[0],z[1]],z[2],{animate:false}); return;}\n"
    "        map.fitBounds(pts,{padding:[22,22],maxZoom:cap[key]||8,animate:false});\n"
    "      }\n"
)
FIT_NEU = (
    "      function fit(key){\n"
    "        if(!map) return;\n"
    "        if(key==='e'||key==='w'){var z=zoom[key]; if(z) map.setView([z[0],z[1]],z[2],{animate:false}); return;}\n"
    "        var lv=stufe[key], pts=[];\n"
    "        if(key==='k') pts.push([49.558,11.135]);\n"
    "        ((LAST&&LAST.targets)||[]).forEach(function(t){\n"
    "          if(t.reserve||t.level!==lv||typeof t.lat!=='number') return;\n"
    "          pts.push([t.lat,t.lon]);\n"
    "        });\n"
    "        if(pts.length<2){var z=zoom[key]; if(z) map.setView([z[0],z[1]],z[2],{animate:false}); return;}\n"
    "        map.fitBounds(pts,{padding:[22,22],maxZoom:cap[key]||8,animate:false});\n"
    "      }\n"
)

SEITEN = ["/", "/lokale-energie", "/pi", "/system", "/umwelt", "/aprs", "/rundfunk", "/funk", "/karte", "/energie", "/adsb", "/mesh", "/news"]
APIS = ["/api/blackout/radar", "/api/sdr/status", "/api/t4/status"]
WEICH = ["/pi"]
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
    stt = os.stat(vorbild) if vorbild and os.path.exists(vorbild) else None
    if stt is not None:
        mode = stat.S_IMODE(stt.st_mode)
        if stat.S_ISDIR(stt.st_mode):
            mode = 0o644
        os.chmod(tmp, mode)
        try:
            os.chown(tmp, stt.st_uid, stt.st_gid)
        except OSError:
            pass
    else:
        os.chmod(tmp, 0o644)
    os.replace(tmp, pfad)


def _eins(text, alt, neu, name):
    if text.count(neu) == 1 and text.count(alt) == 0:
        return text
    c = text.count(alt)
    if c != 1 or text.count(neu) != 0:
        raise Stop("STOP %s: Anker %d mal gefunden, erwartet 1" % (name, c))
    return text.replace(alt, neu, 1)


def lp_neu(text):
    if (text.count(R3_NEU) == 1 and all(text.count(x) == 0 for x in ALTE)
            and text.count(ZOOM_NEU) == 1 and all(text.count(z) == 0 for z in ZOOM_ALTS)
            and text.count(FIT_NEU) == 1 and text.count(FIT_ALT) == 0):
        return text, "schon"
    treffer = [x for x in ALTE if text.count(x) == 1]
    if text.count(R3_NEU) != 0 or len(treffer) != 1 or any(text.count(x) > 1 for x in ALTE):
        raise Stop("STOP %s: Karten-Anker unpassend (r1=%d r2=%d r3pi=%d neu=%d)" % (
            LP, text.count(R1_ALT), text.count(R2_ALT), text.count(V3_ALT), text.count(R3_NEU)))
    text = text.replace(treffer[0], R3_NEU, 1)
    zt = [z for z in ZOOM_ALTS if text.count(z) == 1]
    if len(zt) != 1 or text.count(ZOOM_NEU) != 0 or len(re.findall(r"var zoom=\{", text)) != 1:
        raise Stop("STOP %s: zoom{}-Zeile nicht eindeutig (%d Treffer)" % (LP, len(zt)))
    text = text.replace(zt[0], ZOOM_NEU, 1)
    if text.count(CAP_ZEILE) != 1:
        raise Stop("STOP %s: cap{}-Zeile unbekannt" % LP)
    text = _eins(text, FIT_ALT, FIT_NEU, "fit()")
    if any(text.count("maxNativeZoom:%d" % z) != 1 for z in (0, 2, 5, 10)):
        raise Stop("STOP %s: Ebenen unerwartet" % LP)
    if "maxBoundsViscosity" in text or "maxBounds:[[0,-1]" in text or "maxBounds:[[-60,-180],[85,180]]" not in text:
        raise Stop("STOP %s: maxBounds unerwartet" % LP)
    if text.count(FILL_MARKER) < 1 or "errorTileUrl" not in text or DE_MARKER not in text or EU_MARKER not in text:
        raise Stop("STOP %s: Ergebnis unerwartet" % LP)
    pos = [text.find("maxNativeZoom:%d" % z) for z in (0, 2, 5, 10)]
    if pos != sorted(pos) or text.find("L.tileLayer(u") > text.find("L.geoJSON(g"):
        raise Stop("STOP %s: Ebenenreihenfolge" % LP)
    if "key==='e'||key==='w'" not in text:
        raise Stop("STOP %s: EU/Welt-Rahmen fehlt in fit()" % LP)
    return text, "neu"


def basis_ok(h, n, art):
    if (h, n) == LP_ENDE and art == "schon":
        return "Endstand"
    if (h, n) in BASEN and art == "neu":
        return "Basis " + BASEN[(h, n)]
    if art == "schon":
        raise Stop("STOP %s: schon gepatcht, aber Hash %s/%d ist nicht der Endstand %s/%d" % (
            LP, h[:16], n, LP_ENDE[0][:16], LP_ENDE[1]))
    raise Stop("STOP %s: Hash %s/%d ist nicht radarkarte1 (%s/%d) oder radarkarte2 (%s/%d)" % (
        LP, h[:16], n, LP_R1[0][:16], LP_R1[1], LP_R2[0][:16], LP_R2[1]))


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


def planen(root):
    lp = os.path.join(root, LP)
    if not os.path.isfile(lp):
        raise Stop("STOP: %s fehlt" % lp)
    raw = open(lp, "rb").read()
    h, n = stand(raw)
    text = raw.decode("utf-8")
    neu, art = lp_neu(text)
    lage = basis_ok(h, n, art)
    print("%s sha256 %s bytes %d (%s)" % (LP, h[:16], n, lage))
    return {"lp": lp, "raw": raw, "neu": neu.encode("utf-8"), "art": art, "lage": lage}


def datei_pruefen(plan, root):
    code = (
        "import sys,py_compile,re\n"
        "sys.path.insert(0,%r)\n"
        "py_compile.compile(%r,doraise=True,cfile=%r)\n"
        "import importlib.util as u\n"
        "sp=u.spec_from_file_location('lp_chk',%r)\n"
        "m=u.module_from_spec(sp);sp.loader.exec_module(m)\n"
        "s=m.page_lokale_energie('','')\n"
        "assert 'id=\"borMap\"' in s\n"
        "assert all(('maxNativeZoom:' + str(z)) in s for z in (0, 2, 5, 10))\n"
        "assert 'errorTileUrl' in s and 'fillOpacity:0' in s and 'w:[35,10,2]' in s and 'maxBounds:[[-60,-180],[85,180]]' in s and 'maxBoundsViscosity' not in s\n"
        "assert 'e:[50,10,4]' in s and 'd:[51.2,10.5,6]' in s\n"
        "assert \"key==='e'||key==='w'\" in s\n"
        "assert s.split('blackoutRadar')[-1].count('fillOpacity:1')==0\n"
        "assert not re.search(r\"tileLayer\\(\\s*['\\\"]https?:\", s)\n"
        "assert 'geodatenzentrum' not in s and 'openstreetmap' not in s.lower()\n"
        "print('render ok')\n"
    )
    tmp = tempfile.mkdtemp(prefix="apply-" + KENNUNG + "-")
    try:
        pfad = os.path.join(tmp, "lp_chk.py")
        with open(pfad, "wb") as handle:
            handle.write(plan["neu"])
        if stand(plan["neu"]) != LP_ENDE:
            raise Stop("STOP: Endhash %s/%d, erwartet %s/%d" % (stand(plan["neu"])[0], stand(plan["neu"])[1], LP_ENDE[0], LP_ENDE[1]))
        r = subprocess.run([sys.executable, "-c", code % (root, pfad, os.path.join(tmp, "x.pyc"), pfad)],
                           capture_output=True, text=True, timeout=60, cwd=tmp)
        if r.returncode != 0:
            raise Stop("STOP: lage_pages.py neu: %s" % ((r.stderr or r.stdout).strip().splitlines() or ["?"])[-1][:200])
        print("compile ok, Seite rendert, Ebenen z0/z2/z5/z10, EU/Welt-Rahmen, DE unveraendert")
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
    if any(("maxNativeZoom:%d" % z) not in txt for z in (0, 2, 5, 10)):
        return "die lokalen Ebenen (maxNativeZoom 0/2/5/10) fehlen"
    if "errorTileUrl" not in txt or "200/111.32" not in txt:
        return "errorTileUrl oder 200-km-Bounds fehlt"
    if ZOOM_NEU not in txt or EU_MARKER not in txt or DE_MARKER not in txt:
        return "Zoom-Vorgaben EU/Welt/DE unerwartet"
    if "key==='e'||key==='w'" not in txt:
        return "EU/Welt werden nicht fest gerahmt"
    if "maxBounds:[[-60,-180],[85,180]]" not in txt or "maxBoundsViscosity" in txt:
        return "maxBounds nicht weltweit"
    if "fillOpacity:0" not in txt:
        return "Umriss ohne fillOpacity:0"
    block = txt[txt.find("/* blackoutRadar */"):txt.find("</script>", txt.find("/* blackoutRadar */")) if "/* blackoutRadar */" in txt else len(txt)]
    if "fillOpacity:1" in block:
        return "Umriss hat noch fillOpacity:1"
    if re.search(r"tileLayer\(\s*['\"]https?:", txt) or "geodatenzentrum" in txt or "openstreetmap" in txt.lower():
        return "externe Kachel-URL"
    return None


def rahmen_pruefen():
    """Rechnerischer Rahmen-Test 390x260 (Karte im iPhone-Hochformat 390x844)."""
    import math

    def merc_y(lat):
        la = math.radians(max(-85.0511, min(85.0511, lat)))
        return (1.0 - math.asinh(math.tan(la)) / math.pi) / 2.0

    def lat_of(yn):
        return math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * yn))))

    def view(lat, lon, z, w=390, h=260):
        world = 256 * (2 ** z)
        lon_span = (w / 256.0) * (360.0 / (2 ** z))
        mid = merc_y(lat) * world
        return (lon - lon_span / 2.0, lon + lon_span / 2.0, lat_of((mid - h / 2.0) / world), lat_of((mid + h / 2.0) / world))

    def innen(lat, lon, box):
        a, b, n, s = box
        return a <= lon <= b and s <= lat <= n

    de = view(51.2, 10.5, 6)
    eu = view(50.0, 10.0, 4)
    we = view(35.0, 10.0, 2)
    # DE unveraendert: Kalchreuth und enger DE-Kasten
    if not innen(49.558, 11.135, de):
        raise Stop("STOP: DE-Rahmen enthaelt Kalchreuth nicht")
    if abs(de[0]-6.215) > 0.05 or abs(de[1]-14.785) > 0.05 or abs(de[2]-52.955) > 0.05 or abs(de[3]-49.375) > 0.05:
        raise Stop("STOP: DE-Ausschnitt hat sich verschoben")
    # EU: Europa (Paris, Berlin, Rom-Nord, Warschau-West) im Bild, nicht Afrika
    for lat, lon in ((48.9, 2.3), (52.5, 13.4), (50.0, 10.0), (47.0, 11.0)):
        if not innen(lat, lon, eu):
            raise Stop("STOP: EU-Rahmen ohne Punkt %.1f,%.1f" % (lat, lon))
    if innen(0.0, 20.0, eu):
        raise Stop("STOP: EU-Rahmen zeigt Afrika")
    # Welt: weiter als EU, Europa sichtbar, nicht nur Afrika
    if not innen(50.0, 10.0, we):
        raise Stop("STOP: Welt-Rahmen ohne Mitteleuropa")
    if not (we[1] - we[0] > (eu[1] - eu[0]) * 1.5):
        raise Stop("STOP: Welt ist nicht weiter als EU")
    if we[3] > 5:
        raise Stop("STOP: Welt-Rahmen reicht nicht nach Sueden (Weltblick)")
    print("Rahmen 390x260 ok: DE unveraendert, EU Europa, Welt weiter mit Europa im Bild")
    return {"de": de, "eu": eu, "we": we}


def _leaflet_dir():
    for p in (
        "/workspace/fs4/p_a3/static/leaflet",
        os.path.join(BASIS, "static", "leaflet"),
        "/home/fmg/prepper-dashboard/static/leaflet",
    ):
        if os.path.isfile(os.path.join(p, "leaflet.js")) and os.path.isfile(os.path.join(p, "leaflet.css")):
            return p
    return None


def _solid_png(rgb, size=256):
    try:
        from PIL import Image
        import io
        im = Image.new("RGB", (size, size), rgb)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        # 1x1 fallback, Leaflet skaliert
        import struct, zlib
        raw = b"\x00" + bytes(rgb) + b"\x00" * 0
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\x00" + bytes(rgb))) + chunk(b"IEND", b"")


def render_ansichten(html_src, ziel_ordner):
    """Headless 390x844: drei Ansichten. Gibt (ok, text) zurueck, wirft nicht bei fehlendem Chrome."""
    leaf = _leaflet_dir()
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not leaf or not chrome:
        return False, "kein Chrome oder Leaflet - Render uebersprungen"
    try:
        from PIL import Image
    except Exception:
        return False, "kein PIL - Render uebersprungen"

    os.makedirs(ziel_ordner, exist_ok=True)
    import math
    farbe = {0: _solid_png((70, 100, 130)), 1: _solid_png((80, 120, 140)), 2: _solid_png((90, 140, 150)),
             3: _solid_png((110, 150, 110)), 4: _solid_png((120, 160, 110)), 5: _solid_png((130, 170, 110)),
             6: _solid_png((180, 200, 140))}

    def tile_xy(lat, lon, z):
        n = 2 ** z
        x = int((lon + 180.0) / 360.0 * n)
        la = math.radians(max(-85.0511, min(85.0511, lat)))
        y = int((1.0 - math.asinh(math.tan(la)) / math.pi) / 2.0 * n)
        return max(0, min(n - 1, x)), max(0, min(n - 1, y))

    def kachel_da(z, x, y):
        """Abdeckung wie prepper-tiles-teil4.sh: z0-10 200 km, z11-13 60 km um Kalchreuth."""
        if z < 0 or z > 13:
            return False
        r = 200.0 if z <= 10 else 60.0
        lat, lon = 49.55782283, 11.15501383
        dlat = r / 111.32
        dlon = r / (111.32 * math.cos(math.radians(lat)))
        x0, y0 = tile_xy(lat + dlat, lon - dlon, z)
        x1, y1 = tile_xy(lat - dlat, lon + dlon, z)
        return x0 <= x <= x1 and y0 <= y <= y1

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(s):
            p = s.path.split("?")[0]
            try:
                if p in ("/leaflet.js", "/leaflet.css"):
                    data = open(os.path.join(leaf, p.lstrip("/")), "rb").read()
                    typ = "text/javascript" if p.endswith(".js") else "text/css"
                elif p.startswith("/view-"):
                    typ, data = "text/html; charset=utf-8", html_src.encode("utf-8")
                elif p.startswith("/karte/res/tiles/"):
                    parts = p.strip("/").split("/")
                    typ = "image/png"
                    try:
                        z = int(parts[-3]); x = int(parts[-2]); y = int(parts[-1].split(".")[0])
                    except (ValueError, IndexError):
                        s.send_response(404); s.end_headers(); return
                    data = farbe.get(min(z, 6)) if kachel_da(z, x, y) else None
                    if data is None:
                        s.send_response(404); s.end_headers(); return
                else:
                    s.send_response(404); s.end_headers(); return
                s.send_response(200)
                s.send_header("Content-Type", typ)
                s.send_header("Cache-Control", "no-store")
                s.end_headers()
                s.wfile.write(data)
            except Exception:
                try:
                    s.send_response(500); s.end_headers()
                except Exception:
                    pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), H)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        seiten = {}
        for key in ("d", "e", "w"):
            dest = os.path.join(ziel_ordner, "view-%s.png" % key)
            url = "http://127.0.0.1:%d/view-%s.html#%s" % (port, key, key)
            cmd = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
                   "--hide-scrollbars", "--window-size=390,844", "--virtual-time-budget=4000",
                   "--screenshot=" + dest, url]
            r = subprocess.run(cmd, capture_output=True, timeout=30)
            if r.returncode != 0 or not os.path.isfile(dest) or os.path.getsize(dest) < 1000:
                return False, "Chrome-Screenshot %s fehlgeschlagen" % key
            seiten[key] = dest
        # Map-Bereich: #borMap at top 200, height 260, width 390
        meld = []
        for key, pfad in seiten.items():
            im = Image.open(pfad).convert("RGB")
            if im.size[0] < 300 or im.size[1] < 400:
                return False, "Screenshot %s zu klein: %s" % (key, im.size)
            box = im.crop((0, 200, min(390, im.size[0]), min(460, im.size[1])))
            raw = box.tobytes()
            n = (len(raw) // 3) or 1
            leer = sum(1 for i in range(0, len(raw), 3) if raw[i] < 25 and raw[i+1] < 30 and raw[i+2] < 40)
            anteil = leer / n
            meld.append("%s leer=%.1f%%" % (key, anteil * 100))
            if key in ("e", "w") and anteil > 0.05:
                raise Stop("STOP: Headless %s hat %.0f%% schwarzen Rand (erwartet <5%%)" % (key, anteil * 100))
            if key == "d" and anteil > 0.05:
                raise Stop("STOP: Headless DE hat %.0f%% Schwarz" % (anteil * 100))
        return True, "Headless 390x844 ok: " + ", ".join(meld)
    except Stop:
        raise
    except (OSError, subprocess.TimeoutExpired, Exception) as exc:
        return False, "Headless nicht ausfuehrbar (%s)" % exc
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass


def render_html(seite_js):
    # seite_js = inneres Radar-Skript (ohne script-tag), plus wir rufen fit nach Init auf
    return """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=390,initial-scale=1">
<link rel="stylesheet" href="/leaflet.css">
<style>
html,body{margin:0;background:#0b1220;width:390px;height:844px;overflow:hidden;}
#top{box-sizing:border-box;height:200px;color:#e2e8f0;font:18px sans-serif;padding:12px 10px;}
#borMap{width:390px;height:260px;background:#071018;border:0;}
#borLeg,#borHead,#borLv,#borReport{display:none;}
</style></head><body>
<div id="top">Blackout-Radar</div>
<div id="borMap"></div>
<div id="borLeg"></div><div id="borHead"></div><div id="borLv"></div><div id="borReport"></div>
<script src="/leaflet.js"></script>
<script>
""" + seite_js + """
var key=(location.hash||'#d').slice(1);
if(typeof fit==='function'){fit(key);}
</script></body></html>"""


def anwenden(root, dry, kein, live=True):
    plan = planen(root)
    datei_pruefen(plan, root)
    rahmen_pruefen()
    if plan["art"] == "schon":
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        print("dry-run: keine Datei geschrieben, kein Neustart (waere: lage_pages.py %s -> Endstand %d Bytes)" % (
            plan["lage"], LP_ENDE[1]))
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
            raise Stop("STOP: lage_pages.py nach Schreiben %s/%d, erwartet %s/%d" % (
                stand(nach)[0], stand(nach)[1], LP_ENDE[0], LP_ENDE[1]))
        print("geschrieben %s sha256 %s bytes %d" % (LP, stand(nach)[0], stand(nach)[1]))
        if not live or kein:
            print("Neustart uebersprungen%s" % (
                " (--kein-neustart): die Seite zeigt die Aenderung erst nach sudo systemctl restart %s" % DIENST if kein else ""))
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
            c0 = vorher_s.get(p)
            _fehl, seiten_pi = warte_200([p], timeout=30)
            if p in seiten_pi:
                print("GET %s -> 200" % p)
            else:
                c1 = _get(p)[0]
                print("Hinweis: %s antwortet %s (vorher %s, 30 s gewartet) - kein Rollback" % (p, c1, c0 or "?"))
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
        print("HTML-Grep ok: %s Ebenen 0/2/5/10, maxBounds weltweit, EU/Welt fest gerahmt, DE unveraendert, fillOpacity:0" % RADAR_SEITE)
        print("Hinweis: /static/bor-kontur.json -> %s" % _get("/static/bor-kontur.json")[0])
        print("Kachel z0 -> %s, z5 -> %s, z8 -> %s" % (
            _get("/karte/res/tiles/0/0/0.png")[0],
            _get("/karte/res/tiles/5/16/10.png")[0],
            _get("/karte/res/tiles/8/137/87.png")[0]))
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


def selftest(root=BASIS):
    assert "http://" not in R3_NEU and "https://" not in R3_NEU
    assert "geodatenzentrum" not in R3_NEU and "openstreetmap" not in R3_NEU
    assert R3_NEU.count("tileLayer") == 4 and all(("maxNativeZoom:%d" % z) in R3_NEU for z in (0, 2, 5, 10))
    assert "fillOpacity:0" in R3_NEU and "fillOpacity:1" not in R3_NEU
    assert "minZoom:2" in R3_NEU and "minZoom:3" not in R3_NEU and "maxBoundsViscosity" not in R3_NEU
    # synthetische Basis aus den Pi-Zeilen (grep 4166-4174, 4242/4243) + zoom/cap/fit
    q3 = chr(34) * 3
    pi_zoom = ZOOM_ALTS[0]
    kopf = "def page_lokale_energie(a, b):\n    return " + q3 + "\n      " + pi_zoom + "\n      " + CAP_ZEILE + "\n      if(window.L){\n"
    fuss = "        layer=L.layerGroup().addTo(map);\n      }\n" + FIT_ALT + q3 + "\n"
    for name, alt, z in (("Pi radarkarte3", V3_ALT, ZOOM_ALTS[0]), ("radarkarte2", R2_ALT, ZOOM_ALTS[1]), ("radarkarte1", R1_ALT, ZOOM_ALTS[1])):
        t = kopf.replace(pi_zoom, z) + alt + fuss
        n, a = lp_neu(t)
        assert a == "neu" and ZOOM_NEU in n and R3_NEU in n and FIT_NEU in n, name
        assert all(x not in n for x in ALTE) and FIT_ALT not in n and DE_MARKER in n and EU_MARKER in n
        n2, a2 = lp_neu(n)
        assert a2 == "schon" and n2 == n
        compile(n, "syn", "exec")
    for schlecht in ("kein anker", kopf + V3_ALT + V3_ALT + fuss, kopf + V3_ALT + fuss.replace(FIT_ALT, ""),
                     kopf.replace(pi_zoom, pi_zoom + "\n      " + pi_zoom) + V3_ALT + fuss,
                     kopf.replace(CAP_ZEILE, "var cap={k:11};") + V3_ALT + fuss):
        try:
            lp_neu(schlecht)
        except Stop:
            pass
        else:
            raise AssertionError("Anker-Guard")
    print("selftest synthetische Pi-Basis, Anker/Idempotenz (3 Basen), Anker-Stops ok")
    rahmen_pruefen()
    js = (
        ZOOM_NEU + "\n" + CAP_ZEILE + " var stufe={k:1,b:2,d:3,e:4,w:5}; var LAST=null, map=null, layer=null;\n"
        "if(window.L){\n" + R3_NEU + "        layer=L.layerGroup().addTo(map);\n      }\n" + FIT_NEU
    )
    tmp_r = tempfile.mkdtemp(prefix="apply-%s-rend-" % KENNUNG)
    try:
        ok, msg = render_ansichten(render_html(js), tmp_r)
        print(("selftest " + msg) if ok else ("selftest Hinweis: " + msg))
    finally:
        shutil.rmtree(tmp_r, ignore_errors=True)

    kandidaten = []
    lp = os.path.join(root, LP)
    for label, path in (("basis", lp),
                        ("pi", "/workspace/pk/radarkarte2/lage_pages.v3.py"),
                        ("r2", "/workspace/pk/radarkarte2/lage_pages.end.py"),
                        ("r1", "/workspace/pk/radarkarte2/lage_pages.live.py")):
        try:
            if os.path.isfile(path):
                h = stand(open(path, "rb").read())
                if h in BASEN and h not in [k[2] for k in kandidaten]:
                    kandidaten.append((label, path, h))
        except OSError:
            pass
    if not kandidaten:
        print("selftest: keine echte Basisdatei auf diesem Rechner - nur synthetische Basis (ok)")
        print("selftest gruen")
        return 0
    tmp = tempfile.mkdtemp(prefix="apply-%s-st-" % KENNUNG)
    try:
        for label, path, h0 in kandidaten:
            ziel = os.path.join(tmp, LP)
            for q in list(os.listdir(tmp)):
                os.remove(os.path.join(tmp, q))
            shutil.copy2(path, ziel)
            orig = open(ziel, "rb").read()
            assert anwenden(tmp, True, True, live=False) == 0
            assert open(ziel, "rb").read() == orig, "dry-run hat geschrieben"
            assert anwenden(tmp, False, True, live=False) == 0
            assert stand(open(ziel, "rb").read()) == LP_ENDE
            assert anwenden(tmp, False, True, live=False) == 0
            baks = [p for p in os.listdir(tmp) if ".bak-" + KENNUNG in p]
            assert baks, "kein Backup"
            rueckbau(tmp, [("datei", ziel, os.path.join(tmp, sorted(baks)[-1]))])
            assert open(ziel, "rb").read() == orig
            print("selftest Sandbox %s (%s/%d) ok" % (BASEN[h0], h0[0][:16], h0[1]))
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
