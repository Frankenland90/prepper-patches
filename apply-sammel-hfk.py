#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sammel-hfk: Sammelpatch Heilung + fullcheck + Kacheln mit ! zuklappen + QRM-Reste (Frank, 11.12.2026, 1A/2A).

prepper_sdr.py   Heilungen 24h: echtes rollendes 24-h-Fenster (heilung_ts), nur echte Aktionen (Prozess neu / USB-Reset ok) zaehlen,
                 "melden" und "nur gemeldet" nicht; alte 510 ohne Liste -> sofort echte Zahl (beim ersten Planer-Schritt nach Start).
zusatzinfo.py    1A: Kachel mit ! laesst sich zuklappen und bleibt zu (0 = bewusst zu wird gespeichert, auch nach Neustart), zugeklappt ganz zu,
                 nur das ! am Knopf bleibt. Unberuehrte Problem-Kachel ist wie bisher offen. Neu: x=1 vergisst einen Schluessel.
acars_kachel.py  rote/gelbe Fluege und Wetter-Zeile (/adsb): bewusst zugeklappt bleibt zu (ZS 0); alte Fluege werden vergessen statt zu.
dashboard.py     2A/QRM-Reste: Messung AUS (noise_enable=false oder Schalter AUS) -> Krisenzeile neutral 'Funkumfeld nicht gemessen (AUS)',
                 keine alten Stoerer/QRM-, Gewitter- und Trend-Zeilen, Gewitter /umwelt grau 'Messung aus'. Nur Anzeige, Lage unveraendert.
fullcheck.sh     FC_VERSION 2.12, Soll dashboard.py (neu) und lage_pages.py 310ea77a4ee396a4/232441 (gezielte Ersetzungen, bash -n).
acars_wetter.py, acars_klar.py, flugfunk.py, lage_pages.py, airports_offline.json.gz bleiben unveraendert (Hash-Pruefung).

Guards: alle Dateien START (aus Datei oder *.bak-*) bzw. ENDE; Backup *.bak-sammel-hfk-<zeit>, atomar. Neustart nur prepper-sdr und
prepper-dashboard, dann /api/sysboot/status loading=false (max 240 s). Auto-Rollback bei 5xx, Lage veraendert, Traceback (beide Journale),
Block fehlt. Keine Zeitsperre, keine USB-Resets, keine Seriennummern in Ausgaben.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR --fullcheck PFAD
"""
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
import urllib.error
import urllib.request
import zlib
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "sammel-hfk"
BASIS = "/home/fmg/prepper-dashboard"
FC_PFAD = "/home/fmg/fullcheck.sh"
D_DASH = "prepper-dashboard"
D_SDR = "prepper-sdr"
DIENSTE = (D_SDR, D_DASH)
URL = os.environ.get("SAMMELHFK_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SAMMELHFK_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
RUN = None
GEHEIM = set()

DASH = "dashboard.py"
ZI = "zusatzinfo.py"
PS = "prepper_sdr.py"
AK = "acars_kachel.py"
FCN = "fullcheck.sh"
FF = "flugfunk.py"
DATEIEN = (PS, ZI, AK, DASH, FCN)
NUR_LESEN = {
    'acars_wetter.py': ('d31e01733b74f7a734446590d3d31061123192c2bd2c1c30ba50cdf146064f7f', 86474),
    'acars_klar.py': ('f368592f3d31f2d8e855ed732ade6a15a4772be9683dd24955ed26526503cf49', 37817),
    'flugfunk.py': ('c1dc48da08634355a228d56e70a5b2f7a145b646992714a9023810d003fe6ecb', 213821),
    'airports_offline.json.gz': ('940461a64982858e5d3ba71fc9dc0bc24b1c5a02db132f14955e06ba5a27a9f9', 105477),
}
NUR_LESEN_HINWEIS = ("lage_pages.py",)
START = {
    PS: ('51b39f127746e80ac3496ef0dce22306adac8a138c318316f04eeec7bd801f0f', 863685),
    ZI: ('7ab12c38d2361bf6b5db82e9088cb7d1a237c793f8846b1f7af36c22fdf1bead', 47079),
    AK: ('84589107ffc084f527eb1c23931611398a03fb8689b974d58c0ee3f9874af4dd', 62907),
    DASH: ('2c21b15b71ce0e21e646c41bd074de7105712678a5cb77eb0490f5d1b3631f7d', 1574698),
    FCN: ('a1c2f832fad1fdf2df2c12653d34717642353c53cec68227237d6b8ef845b397', 99209),
}
ENDE = {
    PS: ('f7e621e2545926c551e219e26d8c4a787edf4109c4c5bed4f6b3728fb0d6d2ff', 865271),
    ZI: ('d7492855716b6bc11fbb19a9307a14debce862252025be612e972a48daa4d1f2', 48916),
    AK: ('68ccd668aef9d31246d514609c7274682a513e7ef21c9957fa5b36957bb63f56', 63142),
    DASH: ('4f19884209d417ba24730a602538572ab132818058b4150ede9d86e7bdb86755', 1581384),
    FCN: ('6391bbf81c21914a37bf6560fbbe2b364c8647a4c0004333136af8e885d790f8', 99209),
}

SEITEN = ["/", "/adsb", "/funk", "/pi", "/energie", "/umwelt", "/system", "/karte", "/mesh", "/zuhause"]
APIS = ["/api/acars", "/api/atis", "/api/flugfunk", "/api/lage_grund", "/api/zusatzinfo/status", "/api/sdr/status"]


class Stop(Exception):
    pass


def jetzt():
    return UHR() if UHR is not None else time.time()


def schlaf(s):
    if SCHLAF is not None:
        SCHLAF(s)
    else:
        time.sleep(s)


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        try:
            return datetime.fromtimestamp(jetzt(), ZoneInfo("Europe/Berlin"))
        except Exception:
            pass
    return datetime.fromtimestamp(jetzt())


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


def lokal_text(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def merke_geheim(*werte):
    for w in werte:
        if isinstance(w, (str, int)) and not isinstance(w, bool):
            s = str(w).strip()
            if len(s) >= 4:
                GEHEIM.add(s)
                GEHEIM.add(s.upper())
                GEHEIM.add(s.lower())


def geheim_aus_dateien(root):
    """Seriennummern aus den Konfigurationen merken (nur zum Maskieren der Ausgabe)."""
    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn|serials?", str(k)) and isinstance(v, (str, int)):
                    merke_geheim(v)
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)
    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as h:
                walk(json.load(h))
        except Exception:
            pass
    try:
        txt = open(os.path.join(root, FF), encoding="utf-8").read()
        m = re.search(r'^SERIAL = "([0-9A-Za-z]{4,})"', txt, re.M)
        if m:
            merke_geheim(m.group(1))
    except Exception:
        pass


def maske(text):
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name in ("journalctl", "pgrep") or (name == "systemctl" and len(cmd) >= 3 and (
        cmd[1] == "show" or (cmd[1] == "restart" and cmd[2] in DIENSTE)))
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] in DIENSTE:
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:3]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""




# ---------------------------------------------------------------- Patch (gezielte Ersetzungen, jeder Anker genau einmal)
PS_L = [('def stabil_tick(pl, now, echt=None):\n', 'HEILUNG_FENSTER_S = 24 * 3600   # sammelHfk: Heilungen 24h = echtes rollendes Fenster\n\n\ndef heilung_zaehlen(daten, now, neu=False):\n    """sammelHfk: heilung_ts (Epoch, nur echte Aktionen) auf 24 h kuerzen, heilung_24h = Anzahl. Alte Dateien ohne Liste -> 0."""\n    try:\n        roh = daten.get("heilung_ts") if isinstance(daten, dict) else None\n        ts = []\n        if isinstance(roh, list):\n            for x in roh:\n                if isinstance(x, (int, float)) and not isinstance(x, bool):\n                    ts.append(float(x))\n        grenze = float(now) - HEILUNG_FENSTER_S\n        ts = [x for x in ts if grenze < x <= float(now) + 300]\n        if neu:\n            ts.append(float(now))\n        ts = sorted(ts)[-500:]\n        daten["heilung_ts"] = [int(x) for x in ts]\n        daten["heilung_24h"] = len(ts)\n    except Exception:\n        try:\n            daten["heilung_ts"] = []\n            daten["heilung_24h"] = 0\n        except Exception:\n            pass\n    return daten\n\n\ndef stabil_tick(pl, now, echt=None):\n', 1), ('        daten["aktiv"] = True\n        daten["heilung_24h"] = int(daten.get("heilung_24h") or 0) + 1\n', '        daten["aktiv"] = True\n        daten = heilung_zaehlen(daten, now, neu=bool(ok) and akt in ("prozess", "usb"))  # sammelHfk: "melden"/nur gemeldet zaehlt nicht\n', 1), ('             "drossel": drossel, "heilung_24h": int(bisher.get("heilung_24h") or 0)}\n', '             "drossel": drossel, "heilung_24h": 0, "heilung_ts": bisher.get("heilung_ts")}\n    daten = heilung_zaehlen(daten, now)  # sammelHfk: alte 510 -> echte 24-h-Zahl\n', 1), ('    assert ff7_dab_argv(["/usr/bin/welle-cli", "-c", "10C"])[0] in ("cpulimit", "nice", "/usr/bin/welle-cli")\n    return "sdr-stabil ok"\n', '    assert ff7_dab_argv(["/usr/bin/welle-cli", "-c", "10C"])[0] in ("cpulimit", "nice", "/usr/bin/welle-cli")\n    # sammelHfk: rollendes 24-h-Fenster, alte 510 ohne Liste -> 0, melden zaehlt nicht\n    h = heilung_zaehlen({"heilung_24h": 510}, 100000)\n    assert h["heilung_24h"] == 0 and h["heilung_ts"] == []\n    h = heilung_zaehlen({"heilung_ts": [100000 - 90000, 100000 - 3600, "x", True]}, 100000, neu=True)\n    assert h["heilung_24h"] == 2 and h["heilung_ts"] == [96400, 100000]\n    assert heilung_zaehlen(h, 100000 + 86400)["heilung_24h"] == 0\n    return "sdr-stabil ok"\n', 1)]

ZI_L = [('    """zusatzinfo.json: {"v":1,"u":epoch,"s":{"seite.kachel":1,...}} - nur OFFENE Kacheln; fehlt ein Schluessel = zu (Standard)."""', '    """zusatzinfo.json: {"v":1,"u":epoch,"s":{"seite.kachel":1|0,...}} - 1 = offen, 0 = bewusst zu (sammelHfk); fehlt = Standard (zu, Problem-Kachel offen)."""', 1), ('                    if isinstance(k, str) and KEY_RE.match(k) and v == 1 and len(s) < MAX_KEYS:\n                        s[k] = 1\n', '                    if isinstance(k, str) and KEY_RE.match(k) and v in (0, 1) and not isinstance(v, bool) and len(s) < MAX_KEYS:\n                        s[k] = int(v)\n', 1), ('    def setzen(self, seite, kachel, offen):\n        """-> (code, text). kachel None = alle Regel-Kacheln der Seite."""\n', '    def setzen(self, seite, kachel, offen, vergessen=False):\n        """-> (code, text). kachel None = alle Regel-Kacheln der Seite. offen -> 1, sonst 0 (bewusst zu, sammelHfk); vergessen -> Schluessel weg."""\n', 1), ('            for k in keys:\n                if offen:\n                    neu[k] = 1\n                else:\n                    neu.pop(k, None)\n            if neu == s:\n                return 200, "unveraendert"\n            if len(neu) > MAX_KEYS:\n', '            for k in keys:\n                if vergessen:\n                    neu.pop(k, None)\n                else:\n                    neu[k] = 1 if offen else 0\n            if len(neu) > MAX_KEYS:\n                # sammelHfk: zuerst alte "bewusst zu"-Eintraege dynamischer Kacheln (Fluege) vergessen\n                for k in sorted(x for x, v in neu.items() if v == 0 and x not in keys and x not in fest):\n                    if len(neu) <= MAX_KEYS:\n                        break\n                    neu.pop(k, None)\n            if neu == s:\n                return 200, "unveraendert"\n            if len(neu) > MAX_KEYS:\n', 1), ('            if j.get("o") not in (0, 1) or isinstance(j.get("o"), bool):\n                return _antwort({"ok": False, "error": "ungueltig"}, 400)\n            code, text = _S.setzen(seite, j.get("k"), j.get("o") == 1)\n', '            if j.get("x") == 1 and not isinstance(j.get("x"), bool):\n                code, text = _S.setzen(seite, j.get("k"), False, vergessen=True)  # sammelHfk: Schluessel vergessen (z. B. alter Flug)\n            elif j.get("o") not in (0, 1) or isinstance(j.get("o"), bool):\n                return _antwort({"ok": False, "error": "ungueltig"}, 400)\n            else:\n                code, text = _S.setzen(seite, j.get("k"), j.get("o") == 1)\n', 1), ('    "html[data-zij] [data-zi]:not([data-zo]):not([data-zp]) .zi:not(.zi-keep){display:none!important}"', '    "html[data-zij] [data-zi]:not([data-zo]) .zi:not(.zi-keep){display:none!important}"', 1), ('_GENERISCH_KEEP = ["[data-zi] .zi-keep", ".hint.red", ".hint.yellow", ".warn"]', '_GENERISCH_KEEP = ["[data-zi] .zi-keep"]   # sammelHfk 1A: zugeklappt = ganz zu, auch Warnhinweise (nur das ! am Knopf bleibt)', 1), ("        teile.append('html[data-zij] %s:not([data-zo]):not([data-zp]) :is(%s):not(:is(%s)){display:none!important}' % (sel, z, keep))", "        teile.append('html[data-zij] %s:not([data-zo]) :is(%s):not(:is(%s)){display:none!important}' % (sel, z, keep))\n        teile.append('html[data-zij] %s[data-zp]:not([data-zo]) :is(%s):not(.zi-keep){display:none!important}' % (sel, z))", 1), ("function key(t){return t.getAttribute('data-zi')}", "function key(t){return t.getAttribute('data-zi')}\nfunction soll(t,p){var v=S[key(t)];if(v==1)return true;if(v===0)return false;return !!p}", 1), ("function chk(){R=0;var nw=0;tl.forEach(function(t){mk(t);var p=prob(t);if(p){if(!t.hasAttribute('data-zp'))nw=1;t.setAttribute('data-zp','1')}else t.removeAttribute('data-zp');", "function chk(){R=0;var nw=0;tl.forEach(function(t){mk(t);var p=prob(t);if(p){if(!t.hasAttribute('data-zp'))nw=1;t.setAttribute('data-zp','1')}else t.removeAttribute('data-zp');\nvar so=soll(t,p);if(so!==t.hasAttribute('data-zo')){setO(t,so);if(so)nw=1}", 1), ("tl.forEach(function(t){setO(t,S[key(t)]==1)});\ndocument.documentElement.setAttribute('data-zij','1');", "tl.forEach(function(t){setO(t,soll(t,t.hasAttribute('data-zp')))});\ndocument.documentElement.setAttribute('data-zij','1');", 1), ('then(function(j){if(j&&j.s){S=j.s;tl.forEach(function(t){setO(t,S[key(t)]==1)});setTimeout(rs,60)}})', "then(function(j){if(j&&j.s){S=j.s;tl.forEach(function(t){setO(t,soll(t,t.hasAttribute('data-zp')))});setTimeout(rs,60)}})", 1), ('        assert sp.setzen("/energie", None, False)[0] == 200 and sp.lesen()[0] == {}\n        assert sp.setzen("/energie", "energie.oel", True)[0] == 200 and sp.setzen("/energie", "energie.oel", False)[0] == 200\n', '        assert sp.setzen("/energie", None, False)[0] == 200 and set(sp.lesen()[0].values()) == {0} and len(sp.lesen()[0]) == 6\n        assert sp.setzen("/energie", "energie.oel", True)[0] == 200 and sp.setzen("/energie", "energie.oel", False)[0] == 200\n        # sammelHfk: 0 = bewusst zu bleibt gespeichert (auch nach Neustart), vergessen entfernt den Schluessel\n        assert sp.lesen()[0].get("energie.oel") == 0 and Speicher(tmp).lesen()[0].get("energie.oel") == 0\n        assert sp.setzen("/energie", "energie.oel", False, vergessen=True)[0] == 200 and "energie.oel" not in sp.lesen()[0]\n        assert ":not([data-zp])" not in _css(RULES.get("/energie", [])) and ".hint.red" not in ",".join(_GENERISCH_KEEP)\n        assert "if(v===0)return false" in JS_TEXT and "soll(t,p)" in JS_TEXT\n        sp.setzen("/energie", None, False, vergessen=True)\n', 1), ('assert v1.count("display:none!important") == 7 and "239, 68, 68" in v1', 'assert v1.count("display:none!important") == 13 and "239, 68, 68" in v1  # sammelHfk: je Regel + Problem-zu-Regel', 1), ('assert _S.setzen("/pegel", None, False)[0] == 200 and _S.lesen("/pegel")[0] == {}', 'assert _S.setzen("/pegel", None, False)[0] == 200 and set(_S.lesen("/pegel")[0].values()) <= {0}  # sammelHfk: 0 = bewusst zu', 1)]

AK_L = [('function istAuf(k,def){if(Object.prototype.hasOwnProperty.call(OPEN,k))return OPEN[k];if(ZS[ZK+k]==1)return true;return !!def;}', 'function istAuf(k,def){if(Object.prototype.hasOwnProperty.call(OPEN,k))return OPEN[k];if(ZS[ZK+k]==1)return true;if(ZS[ZK+k]===0)return false;return !!def;}\nfunction vergiss(k){try{fetch("/api/zusatzinfo",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-Zi-Post":"1"},body:JSON.stringify({p:"/adsb",k:ZK+k,x:1})}).catch(function(){});}catch(e){}}', 1), ('      PRUNE[key]=1;n++;delete ZS[key];post(key.slice(ZK.length),0);', '      PRUNE[key]=1;n++;delete ZS[key];vergiss(key.slice(ZK.length));', 1), ('      if(el.open)ZS[ZK+fk]=1;else delete ZS[ZK+fk];', '      ZS[ZK+fk]=el.open?1:0;', 1)]

FC_L = [('FC_VERSION="2.11"', 'FC_VERSION="2.12"', 1), ('DASH_SHA16="${FC_DASH_SHA16:-03344fb88acdcf90}"', 'DASH_SHA16="${FC_DASH_SHA16:-@D16@}"', 1), ('DASH_BYTES="${FC_DASH_BYTES:-1390854}"', 'DASH_BYTES="${FC_DASH_BYTES:-@DN@}"', 1), ('LAGE_SHA16="${FC_LAGE_SHA16:-696638fd9ea3cd17}"', 'LAGE_SHA16="${FC_LAGE_SHA16:-310ea77a4ee396a4}"', 1), ('LAGE_BYTES="${FC_LAGE_BYTES:-231498}"', 'LAGE_BYTES="${FC_LAGE_BYTES:-232441}"', 1)]


DASH_BLOCK = '# ===== sammelHfk: QRM-Reste - Messung AUS (noise_enable=false oder Schalter AUS) neutral: Krisenzeile \'Funkumfeld nicht gemessen (AUS)\', keine alten Stoerer/QRM-, Gewitter- und Trend-Zeilen, Gewitter /umwelt grau \'Messung aus\'; nur Anzeige, Lage unveraendert =====\n_HFK_C = {"t": 0.0, "v": False}\n\n\ndef _hfk_noise_aus():\n    """True, wenn die QRM-/Rausch-Messung absichtlich aus ist (Schalter AUS, Lage noise_enable false oder sdr_config noise_enable false). 20 s Zwischenspeicher."""\n    try:\n        import time as _t\n        if _t.time() - _HFK_C["t"] < 20:\n            return _HFK_C["v"]\n        aus = False\n        try:\n            lg = _sdr_mod.get_lage(_SDR_BASE) if _sdr_mod is not None and hasattr(_sdr_mod, "get_lage") else {}\n            lg = lg if isinstance(lg, dict) else {}\n            if (lg.get("sw") or {}).get("noise") == "aus" or lg.get("noise_enable") is False:\n                aus = True\n        except Exception:\n            pass\n        if not aus:\n            try:\n                import json as _j\n                import os as _o\n                with open(_o.path.join(_SDR_BASE, "sdr_config.json"), encoding="utf-8") as _h:\n                    cf = _j.load(_h)\n                if isinstance(cf, dict) and cf.get("noise_enable") is False:\n                    aus = True\n            except Exception:\n                pass\n        _HFK_C["t"], _HFK_C["v"] = _t.time(), aus\n        return aus\n    except Exception:\n        return False\n\n\ndef _hfk_noise_markieren(nz):\n    """noise-Dict (aus /api/sdr/noise bzw. status.noise) bei Messung AUS kennzeichnen. Werte bleiben, nur Anzeige-Flags."""\n    try:\n        if isinstance(nz, dict):\n            nz["aus"] = True\n            th = nz.get("thunder") if isinstance(nz.get("thunder"), dict) else {}\n            nz["thunder"] = dict(th, lvl="grau", aus=True, why="Messung aus")\n            q = nz.get("qrm") if isinstance(nz.get("qrm"), dict) else {}\n            nz["qrm"] = dict(q, lvl="grau", aus=True, trend=[])\n            for b in nz.get("bands") or []:\n                if isinstance(b, dict) and isinstance(b.get("trend"), dict):\n                    b["trend"] = dict(b["trend"], on=False)\n    except Exception:\n        pass\n    return nz\n\n\ntry:\n    _hfk_orig_krise = _sl_krise\n\n    def _sl_krise(d, st, br, lage, now):\n        try:\n            if _hfk_noise_aus():\n                lage = dict(lage or {})\n                lage["sw"] = dict(lage.get("sw") or {}, noise="aus")\n        except Exception:\n            pass\n        return _hfk_orig_krise(d, st, br, lage, now)\n    _hfk_k = "Krisenzeile"\nexcept Exception as _hfk_e:\n    _hfk_k = "Krisenzeile FEHLER %s" % type(_hfk_e).__name__\n\ntry:\n    _hfk_orig_sdrn = _sdrn_data\n\n    def _sdrn_data(*a, **kw):\n        d = _hfk_orig_sdrn(*a, **kw)\n        try:\n            if _hfk_noise_aus() and isinstance(d, dict):\n                d = _hfk_noise_markieren(d)\n        except Exception:\n            pass\n        return d\n    _hfk_n = "noise"\nexcept Exception as _hfk_e:\n    _hfk_n = "noise FEHLER %s" % type(_hfk_e).__name__\n\ntry:\n    _hfk_orig_status = _sdr_status\n\n    def _sdr_status(*a, **kw):\n        d = _hfk_orig_status(*a, **kw)\n        try:\n            if _hfk_noise_aus() and isinstance(d, dict):\n                s = d.get("status") if isinstance(d.get("status"), dict) else d\n                if isinstance(s.get("noise"), dict):\n                    _hfk_noise_markieren(s["noise"])\n        except Exception:\n            pass\n        return d\n    _hfk_s = "status"\nexcept Exception as _hfk_e:\n    _hfk_s = "status FEHLER %s" % type(_hfk_e).__name__\n\n_HFK_JS = (\n    ("ln(c,\'📡 Störer/QRM: \'", "if(!N.aus)ln(c,\'📡 Störer/QRM: \'"),\n    ("var t=N.thunder||{},tl=t.lvl||\'grau\';ln(c,\'⚡ Gewitter-Hinweis: \'", "var t=N.thunder||{},tl=t.lvl||\'grau\';if(!N.aus)ln(c,\'⚡ Gewitter-Hinweis: \'"),\n    ("if(tt.length)ln(c,\'↗ Trend steigend: \'", "if(tt.length&&!(((d.status||{}).noise||{}).aus))ln(c,\'↗ Trend steigend: \'"),\n    ("grau:\'nicht messbar\'}[tl]||tl)", "grau:((N.thunder||{}).aus?\'Messung aus\':\'nicht messbar\')}[tl]||tl)"),\n)\n\n\ndef _hfk_html(body):\n    """Reine Funktion: Anzeige-Skripte bei Messung AUS entschaerfen (Flags kommen aus den Daten). Ohne Treffer unveraendert."""\n    for a, b in _HFK_JS:\n        if a in body and b not in body:\n            body = body.replace(a, b)\n    return body\n\n\ndef _hfk_after(resp):\n    try:\n        if resp.status_code != 200 or resp.direct_passthrough or resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":\n            return resp\n        body = resp.get_data(as_text=True)\n        if "N.thunder" not in body and "Trend steigend: " not in body:\n            return resp\n        neu = _hfk_html(body)\n        if neu != body:\n            resp.set_data(neu)\n    except Exception as e:\n        print("sammelHfk html:", type(e).__name__, flush=True)\n    return resp\n\n\ndef selftest_sammelhfk():\n    t = "var N=s.noise||{};ln(c,\'📡 Störer/QRM: \'+1);var t=N.thunder||{},tl=t.lvl||\'grau\';ln(c,\'⚡ Gewitter-Hinweis: \'+2);if(tt.length)ln(c,\'↗ Trend steigend: \'+3);({grau:\'nicht messbar\'}[tl]||tl)"\n    n = _hfk_html(t)\n    assert n.count("if(!N.aus)") == 2 and "noise||{}).aus))ln(c,\'↗ Trend" in n and "\'Messung aus\'" in n and _hfk_html(n) == n\n    nz = _hfk_noise_markieren({"thunder": {"lvl": "gelb"}, "qrm": {"lvl": "gelb", "trend": ["2m"]}, "bands": [{"trend": {"on": True}}]})\n    assert nz["aus"] and nz["thunder"]["lvl"] == "grau" and nz["thunder"]["why"] == "Messung aus" and nz["qrm"]["trend"] == [] and not nz["bands"][0]["trend"]["on"]\n    sv = dict(_HFK_C)\n    try:\n        _HFK_C.update(t=9e18, v=True)\n        k = _sl_krise({"noise": {"stale": True}, "qrm": {"lvl": "grau"}}, {"stick_health": {"lvl": "ok", "txt": "Stick ok"}}, {"state": "gruen"}, {"sw": {}}, 0)\n        assert "Funkumfeld nicht gemessen (AUS)" in k["txt"] and k["lvl"] == "ok", k\n        _HFK_C.update(t=9e18, v=False)\n        k = _sl_krise({"noise": {"stale": True}, "qrm": {"lvl": "grau"}}, {"stick_health": {"lvl": "ok", "txt": "Stick ok"}}, {"state": "gruen"}, {"sw": {}}, 0)\n        assert "Funkumfeld nicht messbar" in k["txt"] and k["lvl"] == "gelb", k\n    finally:\n        _HFK_C.clear()\n        _HFK_C.update(sv)\n    return "sammelHfk ok"\n\n\ntry:\n    _hfk_l = app.after_request_funcs.setdefault(None, [])\n    if _hfk_after not in _hfk_l:\n        _hfk_l.insert(0, _hfk_after)   # Position 0 = laeuft als letzter Haken (nach allen Einfuegungen)\n    print("sammelHfk aktiv: %s; %s; %s; %s; Messung aus=%s" % (selftest_sammelhfk(), _hfk_k, _hfk_n, _hfk_s, _hfk_noise_aus()), flush=True)\nexcept Exception as _hfk_e:\n    print("sammelHfk FEHLER: %s: %s" % (type(_hfk_e).__name__, _hfk_e), flush=True)\n\n\n'
DASH_ANKER = '\nif __name__ == "__main__":\n'


def _ersetze(text, liste, name):
    for alt, neu, n in liste:
        if text.count(alt) != n:
            raise Stop("STOP %s: Anker %dx statt %dx: %s" % (name, text.count(alt), n, alt.strip()[:60]))
        text = text.replace(alt, neu)
    return text


def dash_neu(text):
    if "# ===== sammelHfk:" in text:
        raise Stop("STOP dashboard.py: Block sammelHfk schon da, aber Stand fremd")
    if text.count(DASH_ANKER) != 1:
        raise Stop("STOP dashboard.py: Anker main %dx" % text.count(DASH_ANKER))
    return text.replace(DASH_ANKER, "\n" + DASH_BLOCK + DASH_ANKER[1:])


def patch_text(name, text):
    if name == PS:
        return _ersetze(text, PS_L, name), ["Heilungen 24h rollend (heilung_ts), nur echte Aktionen, alte 510 -> echte Zahl"]
    if name == ZI:
        return _ersetze(text, ZI_L, name), ["0 = bewusst zu gespeichert, Kachel mit ! zuklappbar (ganz zu, nur ! am Knopf), x=1 vergessen"]
    if name == AK:
        return _ersetze(text, AK_L, name), ["rote/gelbe Fluege + Wetter-Zeile bleiben bewusst zu (ZS 0), alte Fluege vergessen"]
    if name == DASH:
        return dash_neu(text), ["Block sammelHfk: Messung AUS neutral (Krisenzeile), keine alten QRM/Gewitter/Trend-Zeilen, Gewitter grau Messung aus"]
    if name == FCN:
        d16, dn = ENDE[DASH][0][:16], ENDE[DASH][1]
        liste = [(a, b.replace("@D16@", d16).replace("@DN@", str(dn)), n) for a, b, n in FC_L]
        return _ersetze(text, liste, name), ["FC_VERSION 2.12, Soll dashboard.py %s/%d, lage_pages.py 310ea77a4ee396a4/232441" % (d16, dn)]
    raise Stop("STOP unbekannte Datei %s" % name)


def pfad(root, name):
    return FC_PFAD if name == FCN else os.path.join(root, name)


def _lesen(pf):
    if not os.path.isfile(pf):
        return None
    with open(pf, "rb") as fh:
        return fh.read()


def _stand_von(raw):
    return None if raw is None else (sha256(raw), len(raw))


def start_kopien(root, name):
    """START-Stand: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst)."""
    p0 = pfad(root, name)
    kand = [p0]
    try:
        ordner, pref = os.path.dirname(p0), os.path.basename(p0) + ".bak-"
        kand += [os.path.join(ordner, f) for f in sorted((x for x in os.listdir(ordner) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    treffer = []
    for cand in kand:
        try:
            raw = _lesen(cand)
            if raw is not None and (sha256(raw), len(raw)) == START[name]:
                treffer.append(cand)
        except Exception:
            pass
    return treffer


def basis_pruefen(root):
    fehl = []
    for name in DATEIEN:
        got = _stand_von(_lesen(pfad(root, name)))
        if got == ENDE[name] or got == START[name]:
            continue
        if got is None:
            fehl.append("%s fehlt" % name)
        else:
            fehl.append("%s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (name, got[0][:16], got[1], START[name][0][:16], START[name][1], ENDE[name][0][:16], ENDE[name][1]))
    for name, soll in NUR_LESEN.items():
        got = _stand_von(_lesen(os.path.join(root, name)))
        if got != soll:
            fehl.append("%s (bleibt unveraendert) Stand %s, erwartet %s/%d" % (name, ("%s/%d" % (got[0][:16], got[1])) if got else "fehlt", soll[0][:16], soll[1]))
    if fehl:
        raise Stop("STOP Hash-Guard: " + "; ".join(fehl))
    for name in NUR_LESEN_HINWEIS:
        if not os.path.isfile(os.path.join(root, name)):
            ausgabe("Hinweis: %s fehlt (nur fullcheck-Soll betroffen)" % name)


def _bash_n(text):
    """bash -n auf eine Temp-Kopie. -> (ok, meldung). Ohne bash: ok mit Hinweis."""
    bash = shutil.which("bash")
    if not bash:
        return True, "bash fehlt - Syntax nicht geprueft"
    fd, tmp = tempfile.mkstemp(prefix="sammelhfk-fc-", suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as h:
            h.write(text)
        r = subprocess.run([bash, "-n", tmp], capture_output=True, text=True, timeout=30)
        return r.returncode == 0, (r.stderr or "").strip()[:200]
    except Exception as exc:
        return False, type(exc).__name__
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def berechne(root):
    neu, info, raws, stands = {}, [], {}, {}
    schon = True
    for name in DATEIEN:
        raw = _lesen(pfad(root, name))
        raws[name] = raw
        stands[name] = _stand_von(raw)
        if stands[name] == ENDE[name]:
            neu[name] = raw.decode("utf-8")
            info.append("%s schon neuer Stand %s/%d" % (name, ENDE[name][0][:16], ENDE[name][1]))
            continue
        schon = False
        t2, inf = patch_text(name, raw.decode("utf-8"))
        neu[name] = t2
        info.extend("%s: %s" % (name, x) for x in inf)
        h, n = stand(t2)
        if (h, n) != ENDE[name]:
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (name, h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
        if name == FCN:
            ok, msg = _bash_n(t2)
            if not ok:
                raise Stop("STOP bash -n fullcheck.sh: %s. Nichts geschrieben." % msg)
        else:
            compile(t2, name, "exec")
    return neu, info, raws, stands, schon


def rollback_quellen(root):
    """Fuer den schon-angewandt-Pfad: START aus *.bak-* je Datei."""
    raws, backups = {}, {}
    try:
        for name in DATEIEN:
            bak = [p for p in start_kopien(root, name) if ".bak-" in os.path.basename(p)]
            if bak:
                raws[name] = _lesen(bak[0])
                backups[name] = bak[0]
        return raws, backups
    except Exception as exc:
        ausgabe("Hinweis: Backup-Suche fehlgeschlagen: %s" % type(exc).__name__)
        return {}, {}


def _rueckbau(root, alt):
    for name, raw in alt.items():
        pf = pfad(root, name)
        try:
            if raw is not None:
                schreibe(pf, raw)
                ausgabe("Rollback %s sha16 %s" % (name, sha256(raw)[:16]))
        except Exception as exc:
            ausgabe("Rollback %s fehlgeschlagen: %s" % (name, type(exc).__name__))



def sichern(pfad):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, stempel())
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for pth in sorted(x for x in os.listdir(ordner) if x.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, pth))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten):
    st = os.stat(pfad) if os.path.exists(pfad) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as h:
        h.write(raw)
        h.flush()
        os.fsync(h.fileno())
    if st is not None:
        shutil.copymode(pfad, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError:
            pass


def _show(dienst, props):
    d = {}
    rc, out = lauf(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def unit_props(dienst):
    return _show(dienst, ["ActiveState", "SubState", "NRestarts", "MainPID"])


def restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"] and before.get("ts") == after.get("ts"):
        return False
    return after.get("active") in ("active", "activating", "reloading") or (not after.get("active") and not before.get("active"))


def hole(pfad, timeout=8):
    if HOLE is not None:
        return HOLE(pfad, timeout)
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


def json_von(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "{}"))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def text_von(body):
    return body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


def lage_stand():
    code, body = hole("/api/lage_grund", END_TIMEOUT)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dienst(dienst, seit_epoch):
    rc, out = lauf(["journalctl", "-u", dienst, "--since", lokal_text(seit_epoch), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    if rc != 0:
        return None
    return out.splitlines()


def journal_pruefen(zeilen, dienst):
    if zeilen is None:
        return "Journal %s nicht lesbar" % dienst, 0
    treffer = [z for z in zeilen if "Traceback" in z or "TRACEBACK" in z]
    if treffer:
        return "Journal %s seit Neustart: Traceback (%d)" % (dienst, len(treffer)), len(treffer)
    return "Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)), 0


def endpruefung(pfade, vorher):
    fehler, info = [], []
    for p in pfade:
        codes, ok, saw5 = [], False, False
        for _i in range(END_VERSUCHE):
            code, _b = hole(p, END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif vorher.get(p) == "200" and not ok:
            fehler.append("%s nach Neustart dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
    return fehler, info



def boot_messung(pfade, dauer):
    t0 = jetzt()
    counts = dict((p, {"000": 0, "200": 0, "anderes": 0}) for p in pfade)
    loading = None
    while True:
        for p in pfade:
            code, _b = hole(p, 8)
            d = counts[p]
            d["000" if code == "000" else ("200" if code == "200" else "anderes")] += 1
        code, body = hole(STATUS_API, 8)
        loading = None
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if jetzt() - t0 >= dauer:
            break
        schlaf(SEITE_PAUSE_S)
    dt = jetzt() - t0
    zeilen = []
    for p in pfade:
        d = counts[p]
        teile = ["%s:%d" % (k, d[k]) for k in ("000", "200", "anderes") if d[k]]
        zeilen.append("  Boot %-24s %s" % (p, " ".join(teile) or "-"))
    return dt, loading is False, zeilen





def funktion_pruefen(journal_dash):
    """Nach dem Neustart: Block sammelHfk im Journal, /api/sdr/status und /api/zusatzinfo/status 200, /adsb mit vergiss(). -> (fehler, texte)."""
    fehler, texte = [], []
    if journal_dash is not None:
        if any("sammelHfk FEHLER" in z for z in journal_dash):
            fehler.append("Dashboard meldet sammelHfk FEHLER")
        elif any("sammelHfk aktiv:" in z for z in journal_dash):
            z = [x for x in journal_dash if "sammelHfk aktiv:" in x][-1]
            texte.append("  " + z.strip()[:200])
        else:
            fehler.append("Block sammelHfk nicht aktiv (keine Zeile 'sammelHfk aktiv:' im Journal)")
    code, body = hole("/api/zusatzinfo/status", END_TIMEOUT)
    texte.append("  /api/zusatzinfo/status %s" % code)
    code, body = hole("/adsb", END_TIMEOUT)
    if code == "200":
        t = text_von(body)
        if 'id="acarsBox"' in t and "function vergiss(" not in t:
            fehler.append("/adsb ACARS-Kachel ohne neuen Stand (vergiss fehlt)")
        if 'id="zi-js"' in t and "soll(t,p)" not in t:
            fehler.append("/adsb Zusatzinfo-Skript alt (soll fehlt)")
        texte.append("  /adsb: Zusatzinfo %s, ACARS %s" % ("neu" if "soll(t,p)" in t else "-", "neu" if "function vergiss(" in t else "-"))
    return fehler, texte


def restart_dienst(dienst):
    if dienst not in DIENSTE:
        raise RuntimeError("Dienst %s darf nicht neu gestartet werden" % dienst)
    before = unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap(dienst)):
            ausgabe("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    geheim_aus_dateien(root)
    basis_pruefen(root)
    neu, info, raws, stands, schon = berechne(root)
    for name in DATEIEN:
        h1, n1 = stand(neu[name])
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, stands[name][0][:16], h1[:16], h1, stands[name][1], n1))
    for z in info:
        ausgabe(z)
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur prepper-sdr + prepper-dashboard neu starten (Lage bleibt)."
                % (", ".join(n for n in DATEIEN if stands[n] != ENDE[n]) or "nichts (schon angewandt)"))
        return 0
    if schon and kein:
        ausgabe("Code schon angewandt; --kein-neustart: Dienste laufen weiter")
        return 0
    if schon:
        raws, backups = rollback_quellen(root)
        for name, p in backups.items():
            ausgabe("Rollback-Quelle %s: %s" % (name, os.path.basename(p)))
        if not backups:
            ausgabe("Hinweis: kein passendes Backup fuer Rollback gefunden")
    else:
        geschrieben = []
        try:
            for name in DATEIEN:
                if stands[name] == ENDE[name]:
                    continue
                pf = pfad(root, name)
                bak = sichern(pf)
                ausgabe("Backup %s" % bak)
                schreibe(pf, neu[name])
                geschrieben.append(name)
                ausgabe("geschrieben %s sha256 %s bytes %d" % (name, stand(neu[name])[0], stand(neu[name])[1]))
        except Exception as exc:
            _rueckbau(root, dict((n, raws[n]) for n in geschrieben))
            raise Stop("STOP Schreiben fehlgeschlagen (%s) - zurueckgesetzt" % type(exc).__name__)
        raws = dict((n, raws[n]) for n in DATEIEN if stands[n] != ENDE[n])
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart prepper-sdr prepper-dashboard (oder dieses Skript ohne Option)")
        return 0
    pfade = list(SEITEN) + list(APIS)
    vorher = {}
    if live:
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher = messen(pfade, 15)
        for p in pfade:
            ausgabe("  Vorher %-24s %s" % (p, vorher.get(p)))
        for d in DIENSTE:
            pr = unit_props(d)
            ausgabe("  Vorher %s %s NRestarts %s" % (d, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")

    def zurueck(grund):
        if raws:
            _rueckbau(root, raws)
            for d in DIENSTE:
                restart_dienst(d)
        raise Stop("STOP %s - Rollback" % grund)

    seit = jetzt()
    for d in DIENSTE:
        if restart_dienst(d) != 0:
            zurueck("Neustart %s fehlgeschlagen" % d)
    if live:
        ausgabe("Messung Boot-Phase: bis loading=false oder %d s ..." % boot_max)
        dt, ok_load, zeilen = boot_messung(SEITEN + APIS, boot_max)
        for z in zeilen:
            ausgabe(z)
        ausgabe("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, einfo = endpruefung(pfade, vorher)
        for z in einfo:
            ausgabe(z)
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
            ausgabe("  STOP Lage veraendert")
        else:
            ausgabe("  Lage /api/lage_grund %s (vorher %s): unveraendert" % (lage1[0], lage0[0]))
        zd = None
        for d in DIENSTE:
            zj = journal_dienst(d, seit)
            msg, ntb = journal_pruefen(zj, d)
            ausgabe("  " + msg)
            if ntb:
                fehler.append(msg)
            if d == D_DASH:
                zd = zj
        ff, ft = funktion_pruefen(zd)
        for z in ft:
            ausgabe(z)
        fehler += ff
        try:
            with open(os.path.join(root, "sdr_stabil.json"), encoding="utf-8") as h:
                ausgabe("  sdr_stabil.json: Heilungen 24h %s (wird beim ersten Planer-Schritt neu gezaehlt)" % int(json.load(h).get("heilung_24h") or 0))
        except Exception:
            pass
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-sdr, prepper-dashboard. fullcheck: bash /home/fmg/fullcheck.sh --kurz. Laufzeit %d s" % int(jetzt() - t0))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _py(cwd, args, timeout=300):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        r = subprocess.run([sys.executable] + args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "Zeitueberschreitung"
    except OSError as exc:
        return 127, type(exc).__name__


_T_PS = r"""
import json, os, tempfile, time
if hasattr(os, "geteuid") and os.geteuid() == 0:
    # sammelHfk: unter sudo (root) darf root auch 0444-Dateien schreiben -> selftest_stabil() wie als Nicht-root bewerten
    _hfk_acc = os.access
    def _hfk_access(pfad, modus, *a, **kw):
        if (modus & os.W_OK) and not kw.get("effective_ids"):
            try:
                return bool(os.stat(pfad).st_mode & 0o222)
            except OSError:
                return False
        return _hfk_acc(pfad, modus, *a, **kw)
    os.access = _hfk_access
import prepper_sdr as m
print(m.selftest_stabil())
base = tempfile.mkdtemp(prefix="hfk-ps-")
json.dump({"aktiv": True, "heilung_24h": 510, "usb71": 0}, open(os.path.join(base, "sdr_stabil.json"), "w"))
now = time.time()
d = m.stabil_usb_merken(base, now)
st = json.load(open(os.path.join(base, "sdr_stabil.json")))
assert st["heilung_24h"] == 0 and st["heilung_ts"] == [] and "usb71" in st and "ports" in st and "drossel" in st, st
class PL(object):
    pass
pl = PL(); pl.base = base; pl.stickno = 2; pl.cfg = {}; pl.pin_err = None
pl.kill = lambda: None; pl.resolve = lambda: None
m.stabil_letzte = lambda p, n: (n - 99999, "rds")
r1 = m.stabil_tick(pl, now, echt=True)
r2 = m.stabil_tick(pl, now + 61, echt=True)
r3 = m.stabil_tick(pl, now + 300, echt=True)
st = json.load(open(os.path.join(base, "sdr_stabil.json")))
assert (r1, r2, r3) == ("prozess", "usb", "melden"), (r1, r2, r3)
assert st["heilung_24h"] == len(st["heilung_ts"]) and 1 <= st["heilung_24h"] <= 2, st
n0 = st["heilung_24h"]
m.stabil_usb_merken(base, now + 86400 + 400)
st = json.load(open(os.path.join(base, "sdr_stabil.json")))
assert st["heilung_24h"] == 0, st
print("PSOK melden zaehlt nicht, 510 -> 0, Fenster 24 h, echte Aktionen %d" % n0)
"""

_T_ZI = r"""
import zusatzinfo as z, acars_kachel as a
print(z.selbsttest())
open("zi.js", "w").write(z.JS_TEXT)
k = a.KARTE
i = k.find("<script"); j = k.find(">", i); e = k.find("</script>", j)
open("ak.js", "w").write(k[j + 1:e] if i >= 0 and e > j else k)
assert "if(ZS[ZK+k]===0)return false" in k and "function vergiss(" in k and "ZS[ZK+fk]=el.open?1:0;" in k and "delete ZS[key];vergiss(" in k
print("ZIOK")
"""

_T_DASH = r"""
import re, sys, types
t = open("dashboard.py", encoding="utf-8").read()
def fn(name):
    m = re.search(r"\ndef %s\(.*?(?=\n\S)" % name, t, re.S)
    return m.group(0)
blk = t[t.index("# ===== sammelHfk:"):t.index('\nif __name__ == "__main__":\n')]
g = {"_sdr_mod": None, "_SDR_BASE": "/nicht/da"}
exec(fn("_sl_ago") + "\n" + fn("_sl_krise"), g)
g["_sdrn_data"] = lambda: {"thunder": {"lvl": "gelb"}, "qrm": {"lvl": "gelb"}, "bands": []}
g["_sdr_status"] = lambda: {"status": {"noise": {"thunder": {"lvl": "grau"}}}}
class App(object):
    after_request_funcs = {None: ["alt"]}
g["app"] = App()
exec(blk, g)
assert g["app"].after_request_funcs[None][0] is g["_hfk_after"]
g["_HFK_C"].update(t=9e18, v=True)
assert g["_sdrn_data"]()["thunder"]["why"] == "Messung aus" and g["_sdr_status"]()["status"]["noise"]["aus"]
g["_HFK_C"].update(t=9e18, v=False)
assert "aus" not in g["_sdrn_data"]()
import json as _json, os as _os, tempfile as _tf
tb = _tf.mkdtemp(prefix="hfk-cfg-")
g["_SDR_BASE"] = tb
_json.dump({"noise_enable": False}, open(_os.path.join(tb, "sdr_config.json"), "w"))
g["_HFK_C"].update(t=0.0, v=False)
assert g["_hfk_noise_aus"]() is True, "sdr_config noise_enable false -> AUS"
_json.dump({"noise_enable": True}, open(_os.path.join(tb, "sdr_config.json"), "w"))
g["_HFK_C"].update(t=0.0, v=False)
assert g["_hfk_noise_aus"]() is False
print("DASHOK (Messung-AUS-Erkennung sdr_config, Krisenzeile, Daten-Flags, HTML-Filter)")
"""


def _modul_tests(neu, root):
    d = tempfile.mkdtemp(prefix="sammelhfk-mod-")
    try:
        for x in os.listdir(root):
            q = os.path.join(root, x)
            if x.endswith(".py") and os.path.isfile(q) and x not in DATEIEN:
                shutil.copy2(q, os.path.join(d, x))
        for name in DATEIEN:
            if name != FCN:
                with open(os.path.join(d, name), "w", encoding="utf-8") as h:
                    h.write(neu[name])
        for name, merk, code in ((PS, "PSOK", _T_PS), (ZI, "ZIOK", _T_ZI), (DASH, "DASHOK", _T_DASH)):
            rc, out = _py(d, ["-c", code], 300)
            ok = rc == 0 and merk in out
            _ck(ok, "Modultest %s: %s" % (name, maske(out[-600:])))
            ausgabe("  Modultest %s %s" % (name, ("ok - " + [x for x in out.splitlines() if merk in x][-1][:110]) if ok else "FEHLER"))
        nd = shutil.which("node")
        if nd:
            for js in ("zi.js", "ak.js"):
                if os.path.isfile(os.path.join(d, js)):
                    r = subprocess.run([nd, "--check", os.path.join(d, js)], capture_output=True, text=True, timeout=60)
                    _ck(r.returncode == 0, "JS %s: %s" % (js, (r.stderr or "")[:200]))
                    ausgabe("  JS-Syntax %s (node --check) %s" % (js, "ok" if r.returncode == 0 else "FEHLER"))
        else:
            ausgabe("  Hinweis: node fehlt - JS-Syntax nicht geprueft (kein Kriterium)")
        ok, msg = _bash_n(neu[FCN])
        _ck(ok, "bash -n fullcheck: %s" % msg)
        _ck('FC_VERSION="2.12"' in neu[FCN] and "FC_LAGE_SHA16:-310ea77a4ee396a4}" in neu[FCN] and "FC_DASH_SHA16:-%s}" % ENDE[DASH][0][:16] in neu[FCN], "fullcheck Soll")
        ausgabe("  fullcheck.sh: bash -n %s, FC_VERSION 2.12, Soll dashboard %s/%d, lage_pages 310ea77a4ee396a4/232441" % ("ok" if ok else "FEHLER", ENDE[DASH][0][:16], ENDE[DASH][1]))
        bad, _m = _bash_n("if then fi\n")
        _ck(not bad, "bash -n erkennt Syntaxfehler")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _fake_live(tmp, mode="200", dry=False, kein=False):
    """mode: 200 | 500 | tbsdr | lage | noblock"""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"n": {D_DASH: 0, D_SDR: 0}, "pid": {D_DASH: 20, D_SDR: 30}, "out": ""}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        args = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        name = os.path.basename(args[0])
        if name == "systemctl" and args[1] == "show":
            p = state["pid"].get(args[2], 1)
            return 0, "MainPID=%s\nActiveEnterTimestamp=T%s\nActiveState=active\nSubState=running\nNRestarts=0\n" % (p, p)
        if name == "systemctl" and args[1] == "restart":
            state["n"][args[2]] = state["n"].get(args[2], 0) + 1
            state["pid"][args[2]] = state["pid"].get(args[2], 1) + 1
            return 0, ""
        if name == "journalctl":
            d = args[args.index("-u") + 1]
            erst = state["n"][D_DASH] == 1
            if d == D_SDR:
                return 0, ("Traceback (most recent call last):\n" if mode == "tbsdr" and erst else "") + "prepper-sdr laeuft\n"
            return 0, "" if (mode == "noblock" and erst) else "sammelHfk aktiv: sammelHfk ok; Krisenzeile; noise; status; Messung aus=True\n"
        return 127, ""

    def fake_hole(p, timeout=8):
        neu = state["n"][D_DASH] >= 1
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/api/lage_grund":
            return "200", json.dumps({"lage": "gelb" if (mode == "lage" and neu) else "ruhig", "jetzt": {"text": "ok"}}).encode("utf-8")
        if p in SEITEN:
            if mode == "500" and neu and p in ("/", "/adsb"):
                return "500", b"err"
            if p == "/adsb" and neu:
                return "200", b'<div id="acarsBox"></div><script>function vergiss(k){}</script><script id="zi-js">function soll(t,p){}</script>'
            return "200", b"<html><body>ok</body></html>"
        return "200", b"{}"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN, HOLE, SCHLAF = fake_run, fake_hole, (lambda s: None)
        import io
        import contextlib
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, dry, kein, True, boot_max=1)
        finally:
            state["out"] = buf.getvalue()
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def _alle_stand(tmp, soll):
    return all(_stand_von(_lesen(pfad(tmp, n))) == soll[n] for n in DATEIEN)


def _restarts(calls):
    return [c[-1] for c in calls if "restart" in c]


def selftest(root=BASIS):
    global FC_PFAD
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    geheim_aus_dateien(root)
    fc_live = FC_PFAD
    tmp = tempfile.mkdtemp(prefix="apply-sammelhfk-")
    try:
        quellen = {}
        for name in DATEIEN:
            q = start_kopien(root, name)
            _ck(bool(q), "keine START-Kopie von %s gefunden" % name)
            if q:
                quellen[name] = q[0]
        ausgabe("  START: %s" % ", ".join("%s aus %s" % (n, os.path.basename(p)) for n, p in quellen.items()))
        fehl = [n for n in NUR_LESEN if not os.path.isfile(os.path.join(root, n))]
        _ck(not fehl, "unveraenderte Dateien fehlen: %s" % fehl)
        if len(quellen) == len(DATEIEN) and not fehl:
            FC_PFAD = os.path.join(tmp, "home", FCN)

            def frisch():
                shutil.rmtree(tmp, ignore_errors=True)
                os.makedirs(os.path.join(tmp, "home"))
                for n in DATEIEN:
                    shutil.copy2(quellen[n], pfad(tmp, n))
                for nm in list(NUR_LESEN) + [x for x in NUR_LESEN_HINWEIS if os.path.isfile(os.path.join(root, x))]:
                    shutil.copy2(os.path.join(root, nm), os.path.join(tmp, nm))
                with open(os.path.join(tmp, "sdr_stabil.json"), "w") as h:
                    h.write('{"aktiv": true, "heilung_24h": 510}')
            frisch()
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon and _alle_stand(tmp, START), "nicht schon angewandt auf START")
            for name in DATEIEN:
                _ck(stand(neu[name]) == ENDE[name], "%s ENDE" % name)
            _modul_tests(neu, root)
            try:
                basis_pruefen(tmp)
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            for nm in list(DATEIEN) + list(NUR_LESEN):
                frisch()
                with open(pfad(tmp, nm) if nm in DATEIEN else os.path.join(tmp, nm), "ab") as h:
                    h.write(b"#x\n")
                try:
                    basis_pruefen(tmp)
                    _ck(False, "Guard sollte fremden Stand %s ablehnen" % nm)
                except Stop as e:
                    _ck("Hash-Guard" in str(e) and nm in str(e), "Guard-Text %s" % nm)
            frisch()
            t = _lesen(pfad(tmp, FCN)).decode("utf-8")
            try:
                patch_text(FCN, t.replace('FC_VERSION="2.11"', 'FC_VERSION="2.11"\nFC_VERSION="2.11"'))
                _ck(False, "Anker doppelt muss stoppen")
            except Stop as e:
                _ck("Anker" in str(e), "Anker-Text")
            rc, calls, st, err = _fake_live(tmp, dry=True)
            _ck(rc == 0 and _alle_stand(tmp, START) and not _restarts(calls), "dry-run aendert nichts")
            rc, calls, st, err = _fake_live(tmp, kein=True)
            _ck(rc == 0 and _alle_stand(tmp, ENDE) and not _restarts(calls), "kein-neustart: geschrieben ohne Neustart")
            frisch()
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and err is None, "Live erster Lauf rc=%s err=%s out=%s" % (rc, err, st["out"][-300:]))
            _ck(_alle_stand(tmp, ENDE), "Live: alle Dateien ENDE")
            _ck(_restarts(calls) == [D_SDR, D_DASH], "Live: nur prepper-sdr + prepper-dashboard: %s" % _restarts(calls))
            for n in DATEIEN:
                ordner, b = os.path.split(pfad(tmp, n))
                _ck(any(x.startswith(b + ".bak-sammel-hfk-") for x in os.listdir(ordner)), "Backup %s" % n)
            _ck("sammelHfk aktiv:" in st["out"] and "Lage /api/lage_grund 200" in st["out"] and "Heilungen 24h 510" in st["out"], "Live Ausgabe: %s" % st["out"][-400:])
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and _alle_stand(tmp, ENDE), "Wiederholung ok")
            rb, bk = rollback_quellen(tmp)
            _ck(len(bk) == len(DATEIEN) and all(stand(rb[n]) == START[n] for n in DATEIEN), "schon-angewandt: Rollback-Quellen START")
            rc, calls, st, err = _fake_live(tmp, "500")
            _ck(rc == 2 and "Rollback" in str(err) and _alle_stand(tmp, START), "5xx nach Wiederholung -> Rollback START: %s" % err)
            _ck(_restarts(calls) == [D_SDR, D_DASH, D_SDR, D_DASH], "Rollback-Neustarts: %s" % _restarts(calls))
            for mode, merk in (("tbsdr", "Traceback"), ("lage", "Lage veraendert"), ("noblock", "sammelHfk nicht aktiv")):
                frisch()
                rc, calls, st, err = _fake_live(tmp, mode)
                _ck(rc == 2 and "Rollback" in str(err) and merk in str(err), "%s -> Rollback: %s" % (mode, err))
                _ck(_alle_stand(tmp, START), "%s: START wiederhergestellt" % mode)
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and _alle_stand(tmp, ENDE), "nach Rollback erneut anwendbar: %s" % err)
            f = os.path.join(tmp, "t.txt")
            with open(f, "w") as h:
                h.write("a")
            b1 = sichern(f)
            _ck(os.path.isfile(b1) and ".bak-sammel-hfk-" in b1, "Backup-Name")
            schreibe(f, "b")
            with open(f) as h:
                _ck(h.read() == "b", "atomar schreiben")
            for bad in (["systemctl", "restart", "mesh-bridge"], ["reboot"], ["bash", "-c", "x"]):
                try:
                    lauf(bad)
                    _ck(False, "Befehl %s darf nicht erlaubt sein" % bad[0])
                except RuntimeError:
                    _ck(True, "gesperrt")
            ausgabe("  Ablauf: Guards, dry-run, kein-neustart, Live, Wiederholung, Rollback 5xx/Traceback prepper-sdr/Lage/Block fehlt, erneut anwendbar ok" if not _R.fehler else "  Ablauf: FEHLER")
    finally:
        FC_PFAD = fc_live
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", maske(f))
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("SAMMELHFK_NOVENV") or os.environ.get("SAMMELHFK_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["SAMMELHFK_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError as exc:
        print("Hinweis: venv-Umschaltung nicht moeglich (%s) - weiter mit %s" % (exc, sys.executable))


def main(argv=None):
    global FC_PFAD
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=BASIS)
    ap.add_argument("--fullcheck", default=FC_PFAD)
    a = ap.parse_args(argv)
    FC_PFAD = a.fullcheck
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-sammel-hfk.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2
    except Exception as exc:
        print(maske("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc)))
        return 3


if __name__ == "__main__":
    sys.exit(main())
