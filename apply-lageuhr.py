#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-lageuhr: Lage-Kachel 'Uhrzeit' zeigt die Pi-Zeit (Europe/Berlin) statt der Geraetezeit (Frank, 09.12.2026).

Problem: Frank ist in UTC-1, die grosse Uhr auf der Lage-Seite (/) zeigt 12:21, die Pi-Daten 14:21. Die Uhr wird im
Browser aus der Geraetezeit gebildet (new Date(), Geraete-Zeitzone).

Nur dashboard.py, nur Anzeige:
- neue Schnittstelle GET /api/zeit: Serverzeit auf ms (als letztes gemessen) plus chronyc -c tracking (30 s gecacht,
  Zeitlimit 2 s): 192.168.178.15 = 'GPS/PPS ueber raspberrypi2' (gruen), andere Quelle = 'Internet-NTP' (gelb),
  nicht synchron/Fehler = 'nicht synchron' (grau); Genauigkeit = |Offset| + Root-Delay/2 + Root-Dispersion.
- Uhr-Kachel: 5 Abgleiche beim Laden (kleinste Laufzeit gewinnt), Abgleich alle 60 s und beim Zurueckkehren in den Tab,
  Anzeige in Europe/Berlin mit MEZ/MESZ, Statuszeile mit Genauigkeit, 'Ortszeit hh:mm - 2 h' nur bei anderer Zeitzone des
  Geraets, 'iPhone-Uhr weicht x s ab' ab 2 s. Keine Antwort/nicht synchron: grau mit Hinweis, kein stilles Zurueckfallen auf
  die Geraetezeit; nach 5 min ohne Abgleich grau.
- Alter-Faerbung der Lage-Kacheln (staleTsBoot) rechnet Pi-Zeitstempel in Berliner Zeit statt in der Geraetezeit.
Lage, /api/lage_grund, Blinken und alle anderen Seiten unveraendert; technische Stoerungen aendern die Lage nicht.

Guards auf den Pi-Stand nach usbwache, Backup, atomar, Auto-Rollback (Seiten 5xx, Lage veraendert, Traceback, /api/zeit fehlt
oder mit unplausibler Zeit). Neustart nur prepper-dashboard, dann /api/sysboot/status loading=false (max 240 s).
Keine Zeitsperre. Keine USB-Resets. Keine Seriennummern in Ausgaben.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR
"""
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

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "lageuhr"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("LAGEUHR_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("LAGEUHR_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
RUN = None
GEHEIM = set()

DASH = "dashboard.py"
DATEIEN = (DASH,)

START = {
    DASH: ("3c98297a9bc0a7d05d64b7ddaf4aad46eff8e804c8e6b02a0e3e0756dd8b4340", 1514621),
}
ENDE = {
    DASH: ("e6b546ffff711314c9980567d43a3c6dc221330fcdfae95b597f9097d972d39e", 1533310),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/pi", "/karte", "/mesh"]
APIS = ["/api/zeit", "/api/time", "/api/lage_grund", "/api/sdr/status", "/api/sdr/ui", "/api/zusatzinfo/status"]
HINWEIS_404 = ["/api/funk433", "/api/sources"]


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


def maske(text):
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def maske_streng(text):
    t = maske(text)
    t = re.sub(r"\d{6,}", "***", t)
    return re.sub(r"\b[0-9A-Fa-f]{8,}\b", "***", t)


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name in ("journalctl", "pgrep", "which") or (name == "systemctl" and len(cmd) >= 3 and (
        cmd[1] == "show" or (cmd[1] == "restart" and cmd[2] in (D_SDR, D_DASH))))
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] in (D_SDR, D_DASH):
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


# ---------------------------------------------------------------- Patch

OLD_MARK = "\n# ===== /usbwUi =====\n\n\nif __name__ == \"__main__\":\n"

LU_BLOCK = '# ===== lageUhr: Lage-Kachel \'Uhrzeit\' zeigt die Pi-Zeit (Europe/Berlin, ueber /api/zeit auf ms abgeglichen) statt der Geraetezeit; Alter-Faerbung der Lage in Berliner Zeit; Lage, /api/lage_grund und Blinken unveraendert =====\nimport json as _lu_json\nimport re as _lu_re\nimport subprocess as _lu_sp\nimport threading as _lu_thr\nimport time as _lu_time\n\nLU_STATE = {"route": 0, "hook": 0}\n_LU_GPS_IP = "192.168.178.15"\n_LU_CACHE_S = 30.0\n_LU_TIMEOUT_S = 2\n_LU_CACHE = {"t": None, "v": None}\n_LU_LOCK = _lu_thr.Lock()\n\n_LU_JS = r"""<script id="lu-js">\n(function(){\nvar W=window,TZ=\'Europe/Berlin\',fmt=null;\ntry{fmt=new Intl.DateTimeFormat(\'de-DE\',{timeZone:TZ,hourCycle:\'h23\',weekday:\'long\',year:\'numeric\',month:\'2-digit\',day:\'2-digit\',hour:\'2-digit\',minute:\'2-digit\',second:\'2-digit\'});}catch(e){fmt=null;}\nfunction parts(ms){var o={};fmt.formatToParts(new Date(ms)).forEach(function(x){o[x.type]=x.value;});if(o.hour===\'24\')o.hour=\'00\';return o;}\nfunction boff(ms){var o=parts(ms);return Math.round((Date.UTC(+o.year,+o.month-1,+o.day,+o.hour,+o.minute,+o.second)-Math.floor(ms/1000)*1000)/60000);}\nW.luOff=null;\nW.luNow=function(){return Date.now()+(typeof W.luOff===\'number\'?W.luOff:0);};\nW.luParts=fmt?parts:null;\nW.luBerlinOff=fmt?boff:null;\nW.luBerlin=function(y,mo,d,h,mi,s){if(!fmt)return NaN;var g=Date.UTC(y,mo-1,d,h,mi,s);var r=g-boff(g)*60000;return g-boff(r)*60000;};\nW.luBerlinHms=function(h,mi,s){if(!fmt)return NaN;var o=parts(W.luNow());var e=W.luBerlin(+o.year,+o.month,+o.day,h,mi,s);if(e-W.luNow()>7200000)e-=86400000;return e;};\nvar T=document.getElementById(\'lu-time\'),D=document.getElementById(\'lu-date\'),Z=document.getElementById(\'lu-tz\'),S=document.getElementById(\'lu-status\'),O=document.getElementById(\'lu-ort\'),V=document.getElementById(\'lu-dev\');\nif(!T||!D||!S||!Z||!O||!V)return;\nvar card=T.closest?T.closest(\'.card\'):null;\nif(!fmt){S.textContent=\'Pi-Zeit nicht verf\\u00fcgbar\';return;}\nvar COL={gruen:[\'#22c55e\',\'#22c55e66\'],gelb:[\'#eab308\',\'#eab30888\'],grau:[\'#94a3b8\',\'#64748b88\']};\nvar info=null,okAt=0,busy=false,tried=false,tmr=null,STALE=300000;\nfunction two(n){return (n<10?\'0\':\'\')+n;}\nfunction acc(us){if(typeof us!==\'number\'||!isFinite(us)||us<0)return \'\';if(us<1000)return \'\\u00b1\'+Math.round(us)+\' \\u00b5s\';var ms=us/1000;if(ms<1000)return \'\\u00b1\'+(ms<10?ms.toFixed(1).replace(\'.\',\',\'):String(Math.round(ms)))+\' ms\';return \'\\u00b1\'+(ms/1000).toFixed(1).replace(\'.\',\',\')+\' s\';}\nfunction paint(k){var c=COL[k]||COL.grau;S.style.color=c[0];T.style.color=(k===\'grau\')?\'#94a3b8\':\'\';if(card)card.style.borderColor=c[1];}\nfunction show(el,txt){if(txt){el.textContent=txt;el.style.display=\'\';}else{el.textContent=\'\';el.style.display=\'none\';}}\nfunction render(){try{\n  var have=(typeof W.luOff===\'number\');\n  if(!have){T.textContent=\'--:--:--\';D.textContent=\'\\u00a0\';Z.textContent=\'\';S.textContent=tried?\'Pi-Zeit nicht verf\\u00fcgbar\':\'Pi-Zeit wird geladen \\u2026\';paint(\'grau\');show(O,\'\');show(V,\'\');return;}\n  var ms=W.luNow(),o=W.luParts(ms);\n  T.textContent=o.hour+\':\'+o.minute+\':\'+o.second;\n  D.textContent=o.weekday+\', \'+o.day+\'.\'+o.month+\'.\'+o.year;\n  var bo=W.luBerlinOff(ms);\n  Z.textContent=(bo===120)?\'MESZ\':((bo===60)?\'MEZ\':\'\');\n  var age=performance.now()-okAt,j=info||{},k=j.sync||\'grau\',txt;\n  if(age>STALE){k=\'grau\';txt=\'Pi-Zeit nicht verf\\u00fcgbar \\u00b7 letzte Sync vor \'+Math.round(age/60000)+\' min\';}\n  else if(k===\'grau\'){txt=\'nicht synchron\';}\n  else{var a=acc(j.err_us);txt=(j.label||\'Pi-Zeit\')+(a?\' \\u00b7 \'+a:\'\');}\n  S.textContent=txt;paint(k);\n  var dl=new Date(ms),dv=-dl.getTimezoneOffset();\n  if(dv!==bo){var df=(dv-bo)/60;show(O,\'Ortszeit \'+two(dl.getHours())+\':\'+two(dl.getMinutes())+\' \\u00b7 \'+(df<0?\'\\u2212\':\'+\')+String(Math.abs(df)).replace(\'.\',\',\')+\' h\');}else{show(O,\'\');}\n  var ab=Math.abs(W.luOff);\n  if(ab>2000&&k!==\'grau\'){var sec=Math.round(ab/1000);show(V,\'iPhone-Uhr weicht \'+(sec<120?sec+\' s\':(sec<7200?Math.round(sec/60)+\' min\':Math.round(sec/3600)+\' h\'))+\' ab\');}else{show(V,\'\');}\n}catch(e){}}\nfunction probe(cb){\n  var t0=performance.now();\n  fetch(\'/api/zeit\',{cache:\'no-store\'}).then(function(r){\n    var t1=performance.now(),d1=Date.now();\n    if(!r.ok)throw new Error(\'http\');\n    return r.json().then(function(j){\n      if(!j||typeof j.ms!==\'number\')throw new Error(\'json\');\n      var rtt=t1-t0;\n      try{cb({rtt:rtt,off:j.ms+rtt/2-d1,j:j});}catch(e){}\n    });\n  }).catch(function(){try{cb(null);}catch(e){}});\n}\nfunction sync(n){\n  if(busy)return;\n  busy=true;\n  var left=n,best=null;\n  function step(){\n    probe(function(r){\n      if(r&&isFinite(r.off)&&(!best||r.rtt<best.rtt))best=r;\n      left--;\n      if(left>0){setTimeout(step,150);}\n      else{\n        busy=false;tried=true;\n        if(best&&best.rtt<4000){W.luOff=best.off;okAt=performance.now();info=best.j;}\n        render();\n      }\n    });\n  }\n  step();\n}\nfunction tick(){\n  if(tmr)clearTimeout(tmr);\n  render();\n  var have=(typeof W.luOff===\'number\');\n  var d=have?(1000-(W.luNow()%1000)+15):1000;\n  tmr=setTimeout(tick,Math.max(50,Math.min(1100,d)));\n}\nrender();\nsync(5);\ntick();\nsetInterval(function(){sync(3);},60000);\ndocument.addEventListener(\'visibilitychange\',function(){if(!document.hidden){sync(3);tick();}});\n})();\n</script>"""\n\n_LU_CLOCK_RX = _lu_re.compile(r\'<div class="clock"><span id="live-time">[^<]*</span></div>\\s*<div class="medium">[^<]*</div>\')\n_LU_TILE = (\'<div class="clock"><span id="lu-time" style="color:#94a3b8">--:--:--</span> <small id="lu-tz" style="font-size:.5em;font-weight:500;color:#94a3b8"></small></div>\\n\'\n            \'  <div class="medium" id="lu-date">&nbsp;</div>\\n\'\n            \'  <div class="small" id="lu-status" style="color:#94a3b8">Pi-Zeit wird geladen \\u2026</div>\\n\'\n            \'  <div class="small" id="lu-ort" style="display:none"></div>\\n\'\n            \'  <div class="small" id="lu-dev" style="display:none"></div>\\n  \') + _LU_JS\n_LU_SA1 = \'    var dt = new Date(+p[3], +p[2]-1, +p[1], +p[4], +p[5], +p[6]);\\n    return (Date.now() - dt.getTime())/1000;\'\n_LU_SN1 = \'    var dt = new Date(window.luBerlin(+p[3], +p[2], +p[1], +p[4], +p[5], +p[6]));\\n    return ((window.luNow ? window.luNow() : Date.now()) - dt.getTime())/1000;\'\n_LU_SA2 = (\'    var now = new Date();\\n    var dt = new Date(now.getFullYear(), now.getMonth(), now.getDate(), +p[1], +p[2], +p[3]);\\n\'\n           \'    if (dt.getTime() - Date.now() > 2*3600*1000) dt.setDate(dt.getDate()-1);\\n    return (Date.now() - dt.getTime())/1000;\')\n_LU_SN2 = \'    var dt = new Date(window.luBerlinHms(+p[1], +p[2], +p[3]));\\n    return ((window.luNow ? window.luNow() : Date.now()) - dt.getTime())/1000;\'\n_LU_STALE_TAG = \'<script id="staleTsBoot">\'\n\n\ndef _lu_float(x):\n    try:\n        v = float(str(x).strip())\n    except Exception:\n        return None\n    return v if (v == v and abs(v) != float("inf")) else None\n\n\ndef _lu_parse(text):\n    """Erste Zeile von chronyc -c tracking -> dict. Wirft ValueError bei unlesbarer Ausgabe."""\n    zeile = ""\n    for ln in str(text or "").splitlines():\n        if ln.strip():\n            zeile = ln.strip()\n            break\n    f = [x.strip() for x in zeile.split(",")]\n    if len(f) < 14:\n        raise ValueError("chronyc-Ausgabe unlesbar")\n    return {"refid": f[0], "name": f[1], "stratum": int(float(f[2])), "off": _lu_float(f[4]),\n            "delay": _lu_float(f[10]), "disp": _lu_float(f[11]), "leap": f[13]}\n\n\ndef _lu_ip(p):\n    n = p.get("name") or ""\n    if _lu_re.fullmatch(r"\\d{1,3}(\\.\\d{1,3}){3}", n):\n        return n\n    h = p.get("refid") or ""\n    if _lu_re.fullmatch(r"[0-9A-Fa-f]{8}", h):\n        try:\n            return ".".join(str(int(h[i:i + 2], 16)) for i in (0, 2, 4, 6))\n        except Exception:\n            return ""\n    return ""\n\n\ndef _lu_refclock(p):\n    """Lokale Referenzuhr (z. B. PPS/GPS direkt am Pi): Ref-ID ist ein kurzer ASCII-Name. \'\' wenn nicht."""\n    h = (p.get("refid") or "").strip()\n    n = p.get("name") or ""\n    if _lu_re.fullmatch(r"[0-9A-Fa-f]{8}", h) and not _lu_re.fullmatch(r"\\d{1,3}(\\.\\d{1,3}){3}", n):\n        try:\n            s = bytes.fromhex(h).rstrip(b"\\x00").decode("ascii")\n        except Exception:\n            return ""\n        if 2 <= len(s) <= 4 and s.isalpha() and s.isupper():\n            return s\n    return ""\n\n\ndef _lu_grau(warum):\n    return {"sync": "grau", "label": "nicht synchron", "ref": "", "stratum": None, "offset_us": None, "err_us": None, "leap": "", "why": str(warum)[:80]}\n\n\ndef _lu_bewerte(p):\n    """chronyc-Werte -> Status. gruen = Quelle 192.168.178.15 (GPS/PPS ueber raspberrypi2), gelb = andere Quelle (Internet-NTP), grau = nicht synchron."""\n    leap = (p.get("leap") or "").strip().lower()\n    st = p.get("stratum")\n    nullen = not (p.get("refid") or "").strip("0")\n    if not (leap in ("normal", "insert second", "delete second") and isinstance(st, int) and 1 <= st <= 15 and not nullen):\n        v = _lu_grau(p.get("leap") or "nicht synchron")\n        v["stratum"] = st\n        v["leap"] = p.get("leap") or ""\n        return v\n    ip = _lu_ip(p)\n    name = (p.get("name") or "").lower()\n    off, delay, disp = p.get("off"), p.get("delay"), p.get("disp")\n    err = None\n    if off is not None:\n        err = round((abs(off) + (abs(delay) / 2.0 if delay is not None else 0.0) + (abs(disp) if disp is not None else 0.0)) * 1e6, 1)\n    clk = _lu_refclock(p)\n    if ip == _LU_GPS_IP or name.startswith("raspberrypi2"):\n        sync, label = "gruen", "GPS/PPS \\u00fcber raspberrypi2"\n    elif clk:\n        sync, label = "gruen", "lokale Referenzuhr (%s)" % clk\n    else:\n        sync, label = "gelb", "Internet-NTP"\n    return {"sync": sync, "label": label, "ref": ip or (p.get("name") or ""), "stratum": st,\n            "offset_us": (round(off * 1e6, 1) if off is not None else None), "err_us": err, "leap": p.get("leap") or "", "why": ""}\n\n\ndef _lu_chronyc():\n    r = _lu_sp.run(["chronyc", "-c", "tracking"], capture_output=True, text=True, timeout=_LU_TIMEOUT_S)\n    if r.returncode != 0:\n        raise RuntimeError("chronyc Rueckgabe %s" % r.returncode)\n    return r.stdout or ""\n\n\ndef _lu_status(runner=None, mono=None, cache=None, lock=None):\n    """Status aus chronyc, 30 s gecacht, hoechstens eine Abfrage gleichzeitig (andere bekommen den Cache). Wirft nicht."""\n    c = _LU_CACHE if cache is None else cache\n    lk = _LU_LOCK if lock is None else lock\n    try:\n        jetzt = (mono or _lu_time.monotonic)()\n        if c.get("v") is not None and c.get("t") is not None and 0 <= jetzt - c["t"] < _LU_CACHE_S:\n            return c["v"]\n        if not lk.acquire(False):\n            return c["v"] if c.get("v") is not None else _lu_grau("Status wird ermittelt")\n        try:\n            try:\n                v = _lu_bewerte(_lu_parse((runner or _lu_chronyc)()))\n            except FileNotFoundError:\n                v = _lu_grau("chronyc nicht installiert")\n            except Exception as e:\n                v = _lu_grau("chronyc: %s" % type(e).__name__)\n            c["t"], c["v"] = jetzt, v\n            return v\n        finally:\n            lk.release()\n    except Exception as e:\n        return _lu_grau("Status: %s" % type(e).__name__)\n\n\ndef _lu_antwort(runner=None):\n    """JSON-Text fuer /api/zeit. Die Serverzeit wird als letztes genommen, direkt vor dem Serialisieren."""\n    try:\n        st = _lu_status(runner)\n    except Exception:\n        st = _lu_grau("Status nicht lesbar")\n    d = {"ok": True, "sync": st.get("sync"), "label": st.get("label"), "ref": st.get("ref"), "stratum": st.get("stratum"),\n         "offset_us": st.get("offset_us"), "err_us": st.get("err_us"), "leap": st.get("leap"), "why": st.get("why")}\n    d["ms"] = int(_lu_time.time() * 1000)\n    try:\n        return _lu_json.dumps(d, separators=(",", ":"))\n    except Exception:\n        return \'{"ok":false,"ms":%d,"sync":"grau","label":"nicht synchron"}\' % int(_lu_time.time() * 1000)\n\n\ndef _lu_api_zeit():\n    from flask import Response\n    r = Response(_lu_antwort(), mimetype="application/json")\n    r.headers["Cache-Control"] = "no-store"\n    return r\n\n\ndef _lu_seite(body):\n    """Reine Textumformung der Lage-Seite. Unerwarteter Aufbau -> unveraendert (alte Kachel bleibt)."""\n    if not isinstance(body, str) or \'id="lu-time"\' in body:\n        return body\n    if len(_LU_CLOCK_RX.findall(body)) != 1:\n        return body\n    b = _LU_CLOCK_RX.sub(lambda m: _LU_TILE, body, count=1)\n    if b.count(_LU_SA1) == 1 and b.count(_LU_SA2) == 1 and b.count(_LU_STALE_TAG) == 1 and b.index(\'id="lu-js"\') < b.index(_LU_STALE_TAG):\n        b = b.replace(_LU_SA1, _LU_SN1, 1).replace(_LU_SA2, _LU_SN2, 1)\n    return b\n\n\ndef _lu_after(resp):\n    try:\n        from flask import request as _lu_rq\n        if (_lu_rq.path.rstrip("/") or "/") != "/" or resp.status_code != 200 or resp.direct_passthrough:\n            return resp\n        if resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":\n            return resp\n        body = resp.get_data(as_text=True)\n        b2 = _lu_seite(body)\n        if b2 != body:\n            resp.set_data(b2)\n    except Exception as e:\n        print("lageUhr Seite:", e, flush=True)\n    return resp\n\n\ndef selftest_lageuhr():\n    gps = "C0A8B20F,192.168.178.15,2,1765290000.123456789,0.000000012,-0.000000008,0.000000050,1.234,0.002,0.050,0.000132000,0.000100000,64.0,Normal\\n"\n    net = "3E8A5C21,time.netzwerge.de,3,1765290000.5,-0.0012,0.0003,0.0010,2.0,0.01,0.2,0.0200,0.0030,128.0,Normal\\n"\n    nos = "00000000,,0,0.0,0.000000000,0.000000000,0.000000000,0.000,0.000,0.000,0.000000000,0.000000000,0.0,Not synchronised\\n"\n    pps = "50505300,PPS,1,1765290000.0,0.000000300,0.0,0.0000004,0.1,0.001,0.01,0.0,0.000001,16.0,Normal\\n"\n    a = _lu_bewerte(_lu_parse(gps))\n    assert a["sync"] == "gruen" and a["label"] == "GPS/PPS \\u00fcber raspberrypi2" and a["ref"] == _LU_GPS_IP and a["stratum"] == 2, a\n    assert abs(a["err_us"] - (0.012 + 66.0 + 100.0)) < 0.2 and abs(a["offset_us"] - 0.0) < 0.1, a\n    h = _lu_bewerte(_lu_parse(gps.replace("192.168.178.15", "raspberrypi2.fritz.box")))\n    assert h["sync"] == "gruen", h\n    b = _lu_bewerte(_lu_parse(net))\n    assert b["sync"] == "gelb" and b["label"] == "Internet-NTP" and b["stratum"] == 3 and abs(b["err_us"] - (1200 + 10000 + 3000)) < 1, b\n    c = _lu_bewerte(_lu_parse(nos))\n    assert c["sync"] == "grau" and c["label"] == "nicht synchron" and c["err_us"] is None, c\n    c2 = _lu_bewerte(_lu_parse(net.replace("Normal", "Not synchronised")))\n    assert c2["sync"] == "grau", c2\n    k = _lu_bewerte(_lu_parse(pps))\n    assert k["sync"] == "gruen" and "PPS" in k["label"], k\n    try:\n        _lu_parse("zu,kurz")\n        assert False, "unlesbar muss werfen"\n    except ValueError:\n        pass\n    # Cache 30 s, Fehler, Sperre\n    n = {"n": 0}\n\n    def runner():\n        n["n"] += 1\n        return gps\n\n    cache, uhr = {"t": None, "v": None}, {"t": 100.0}\n    lk = _lu_thr.Lock()\n    v1 = _lu_status(runner, lambda: uhr["t"], cache, lk)\n    uhr["t"] = 129.0\n    v2 = _lu_status(runner, lambda: uhr["t"], cache, lk)\n    assert n["n"] == 1 and v1 is v2, "Cache 30 s"\n    uhr["t"] = 131.0\n    _lu_status(runner, lambda: uhr["t"], cache, lk)\n    assert n["n"] == 2, "nach 30 s neu"\n    assert lk.acquire(False)\n    try:\n        uhr["t"] = 500.0\n        v3 = _lu_status(runner, lambda: uhr["t"], cache, lk)\n        assert n["n"] == 2 and v3["sync"] == "gruen", "gesperrt: Cache statt Abfrage"\n    finally:\n        lk.release()\n\n    def kaputt():\n        raise FileNotFoundError("chronyc")\n\n    def zeit():\n        raise _lu_sp.TimeoutExpired("chronyc", 2)\n\n    e1 = _lu_status(kaputt, None, {"t": None, "v": None}, _lu_thr.Lock())\n    e2 = _lu_status(zeit, None, {"t": None, "v": None}, _lu_thr.Lock())\n    assert e1["sync"] == "grau" and "nicht installiert" in e1["why"] and e2["sync"] == "grau", (e1, e2)\n    t0 = _lu_time.time()\n    cache_alt = dict(_LU_CACHE)\n    try:\n        _LU_CACHE["t"], _LU_CACHE["v"] = None, None\n        j = _lu_json.loads(_lu_antwort(lambda: net))\n    finally:\n        _LU_CACHE.update(cache_alt)\n    assert j["ok"] is True and j["sync"] == "gelb" and abs(j["ms"] / 1000.0 - _lu_time.time()) < 5 and abs(j["ms"] / 1000.0 - t0) < 5, j\n    # Seitenumformung\n    alt = (\'<html><body><div class="card full" style="margin-bottom:10px;text-align:center">\\n  <div class="title" id="fs8-uhr">Uhrzeit</div>\\n\'\n           \'  <div class="clock"><span id="live-time">14:21:05</span></div>\\n  <div class="medium">Mittwoch, 09.12.2026</div>\\n\'\n           \'  <div class="small" id="clock-off">Zeit-Offset: x</div>\\n</div>\\n<script id="staleTsBoot">\\n(function(){\\n\'\n           \'  function ageOf(text){\\n\' + _LU_SA1 + \'\\n  }\\n  function ageHms(text){\\n\' + _LU_SA2 + \'\\n  }\\n})();\\n</script></body></html>\')\n    neu = _lu_seite(alt)\n    assert neu != alt and \'id="live-time"\' not in neu and neu.count(\'id="lu-time"\') == 1 and neu.count(\'id="lu-js"\') == 1, "Kachel"\n    assert _LU_SA1 not in neu and _LU_SA2 not in neu and neu.count(_LU_SN1) == 1 and neu.count(_LU_SN2) == 1, "Alter-Faerbung"\n    assert neu.index(\'id="fs8-uhr"\') < neu.index(\'id="lu-time"\') < neu.index(\'id="clock-off"\') < neu.index(_LU_STALE_TAG), "Reihenfolge"\n    assert _lu_seite(neu) == neu, "idempotent"\n    ohne = alt.replace(\'<span id="live-time">\', \'<span id="live-zeit">\')\n    assert _lu_seite(ohne) == ohne and _lu_seite(None) is None and _lu_seite("x") == "x", "unerwartet -> unveraendert"\n    nur = alt.replace("dt.setDate(dt.getDate()-1)", "dt.setDate(dt.getDate()-2)")\n    n2 = _lu_seite(nur)\n    assert \'id="lu-time"\' in n2 and _LU_SA1 in n2 and _LU_SN1 not in n2, "Alter-Faerbung nur ganz oder gar nicht"\n    for z in ("fetch(\'/api/zeit\',{cache:\'no-store\'})", "performance.now()", "Europe/Berlin", "MESZ", "visibilitychange", "iPhone-Uhr weicht", "Pi-Zeit nicht verf"):\n        assert z in _LU_JS, z\n    assert "toLocale" not in _LU_JS and "getHours" in _LU_JS and _LU_JS.count("<script") == 1 and _LU_JS.count("</script>") == 1\n    return "lageuhr ok (chronyc gruen/gelb/grau, Cache 30 s, /api/zeit ms, Kachel + Alter-Faerbung Berlin)"\n\n\ntry:\n    _lu_st = selftest_lageuhr()\n    _lu_app = globals().get("app")\n    if _lu_app is not None:\n        if "lu_api_zeit" not in _lu_app.view_functions:\n            _lu_app.add_url_rule("/api/zeit", endpoint="lu_api_zeit", view_func=_lu_api_zeit, methods=["GET"])\n            LU_STATE["route"] = 1\n        if not any(getattr(f, "__name__", "") == "_lu_after" for f in _lu_app.after_request_funcs.get(None, [])):\n            _lu_app.after_request(_lu_after)       # angehaengt = laeuft zuerst, snMask (Index 0) bleibt der letzte\n            LU_STATE["hook"] = 1\n    print("lageUhr aktiv: Route=%s, Haken=%s; %s" % (LU_STATE["route"], LU_STATE["hook"], _lu_st), flush=True)\nexcept Exception as _lu_e:\n    print("lageUhr FEHLER:", _lu_e, flush=True)\n# ===== /lageUhr ====='


def _eingefuegt(text):
    return "# ===== lageUhr:" in text and "def selftest_lageuhr(" in text and "# ===== /lageUhr =====" in text


def patch_dashboard(text):
    if _eingefuegt(text) and text.count("def selftest_lageuhr(") == 1:
        return text, ["dashboard.py bereits auf lageuhr"]
    if text.count(OLD_MARK) != 1:
        raise Stop("STOP %s: Einfuegemarke /usbwUi + __main__ nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(OLD_MARK)))
    neu = text.replace(OLD_MARK, "\n# ===== /usbwUi =====\n\n\n" + LU_BLOCK + "\n\n\nif __name__ == \"__main__\":\n", 1)
    if not _eingefuegt(neu) or neu.count("# ===== lageUhr:") != 1:
        raise Stop("STOP %s: lageUhr-Block nicht eindeutig eingefuegt - nichts geaendert" % DASH)
    return neu, ["Lage-Kachel Uhrzeit zeigt die Pi-Zeit (Europe/Berlin) per neuer Schnittstelle /api/zeit statt der Geraetezeit",
                 "Alter-Faerbung der Lage-Kacheln rechnet in Berliner Zeit; Lage, /api/lage_grund und Blinken unveraendert"]


def patch_text(name, text):
    if name == DASH:
        return patch_dashboard(text)
    raise Stop("STOP unbekannte Datei %s" % name)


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


def lese(pfad):
    with open(pfad, "r", encoding="utf-8") as h:
        return h.read()


def lese_json(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as h:
            raw = h.read()
        return raw, json.loads(raw)
    except OSError:
        return None, None
    except ValueError as exc:
        raise Stop("STOP %s ist kein gueltiges JSON (%s)" % (os.path.basename(pfad), exc))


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


def restart_dienst(dienst):
    if dienst not in (D_SDR, D_DASH):
        raise RuntimeError("Dienst %s darf nicht neu gestartet werden" % dienst)
    before = unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap(dienst)):
            ausgabe("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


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
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


def warte_loading(maxs):
    t0 = jetzt()
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            if json_von(body).get("loading") is False:
                return True
        elif code == "404":
            return True
        if jetzt() - t0 > maxs:
            return False
        schlaf(3)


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


def prozess_laeuft(name):
    rc, _o = lauf(["pgrep", "-x", name], timeout=6)
    return rc == 0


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


def start_kopien(root, name):
    """START-Stand von name: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann (nur Tests) LAGEUHR_START_DIR."""
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    extra = os.environ.get("LAGEUHR_START_DIR")   # nur fuer Tests: Ordner mit dem START-Stand
    if extra:
        kand.append(os.path.join(extra, name))
    treffer = []
    for cand in kand:
        try:
            if os.path.isfile(cand):
                raw = open(cand, "rb").read()
                if (sha256(raw), len(raw)) == START[name]:
                    treffer.append(cand)
        except Exception:
            pass
    return treffer


def basis_pruefen(root):
    fehl = []
    for name, (h, n) in START.items():
        pf = os.path.join(root, name)
        if not os.path.isfile(pf):
            fehl.append("%s fehlt" % name)
            continue
        raw = open(pf, "rb").read()
        got = sha256(raw)
        if (got, len(raw)) == ENDE[name]:
            continue
        if (got, len(raw)) != (h, n):
            fehl.append("%s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (name, got[:16], len(raw), h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
    if fehl:
        raise Stop("STOP Hash-Guard: " + "; ".join(fehl))


def berechne(root):
    neu, info, raws, stands = {}, [], {}, {}
    schon = True
    for name in DATEIEN:
        pf = os.path.join(root, name)
        raw = open(pf, "rb").read()
        raws[name] = raw
        stands[name] = (sha256(raw), len(raw))
        text = raw.decode("utf-8")
        if stands[name] == ENDE[name]:
            neu[name] = text
            info.append("%s schon neuer Stand %s/%d" % (name, ENDE[name][0][:16], ENDE[name][1]))
            continue
        schon = False
        t2, inf = patch_text(name, text)
        neu[name] = t2
        info.extend("%s: %s" % (name, x) for x in inf)
        b = t2.encode("utf-8")
        h, n = sha256(b), len(b)
        if (h, n) != ENDE[name]:
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (name, h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
        compile(t2, name, "exec")
    return neu, info, raws, stands, schon


def rollback_quellen(root):
    """Fuer den schon-angewandt-Pfad: START-Bytes aus name.bak-* (Inhalt = START-Hash)."""
    raws, backups = {}, {}
    try:
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            # start_kopien nennt auch die Datei selbst; fuer Rollback nur .bak-
            bak = [p for p in treffer if os.path.basename(p).startswith(name + ".bak-")]
            if not bak:
                continue
            p = bak[0]
            raws[name] = open(p, "rb").read()
            backups[name] = p
        if len(backups) != len(DATEIEN):
            return {}, {}
        return raws, backups
    except Exception as exc:
        ausgabe("Hinweis: Backup-Suche fehlgeschlagen: %s" % type(exc).__name__)
        return {}, {}


def _rueckbau(root, alt):
    for name, raw in alt.items():
        try:
            schreibe(os.path.join(root, name), raw)
            ausgabe("Rollback %s sha16 %s" % (name, sha256(raw)[:16]))
        except Exception as exc:
            ausgabe("Rollback %s fehlgeschlagen: %s" % (name, type(exc).__name__))


def boot_messung(pfade, dauer):
    t0 = jetzt()
    counts = dict((p, {"000": 0, "200": 0, "anderes": 0}) for p in pfade)
    while True:
        for p in pfade:
            code, _b = hole(p, 8)
            d = counts[p]
            if code == "000":
                d["000"] += 1
            elif code == "200":
                d["200"] += 1
            else:
                d["anderes"] += 1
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
        teile = []
        if d["000"]:
            teile.append("000:%d" % d["000"])
        if d["200"]:
            teile.append("200:%d" % d["200"])
        if d["anderes"]:
            teile.append("anderes:%d" % d["anderes"])
        zeilen.append("  Boot %-24s %s" % (p, " ".join(teile) or "–"))
    return dt, loading is False, zeilen


def zeit_pruefen(ok_load):
    """Nach dem Neustart: /api/zeit liefert ok und eine plausible Serverzeit (+-5 s); die Lage-Seite hat die neue Uhr-Kachel. -> (fehler|None, texte)."""
    texte = []
    letzt = "keine Antwort"
    ok = False
    for i in range(8):
        t_vor = jetzt()
        code, body = hole("/api/zeit", END_TIMEOUT)
        t_nach = jetzt()
        if code == "200":
            j = json_von(body)
            ms = j.get("ms")
            if j.get("ok") is True and isinstance(ms, (int, float)) and not isinstance(ms, bool):
                d = ms / 1000.0 - (t_vor + t_nach) / 2.0
                if abs(d) <= 5.0:
                    texte.append("  /api/zeit: ok, Serverzeit weicht %.3f s von der Skriptzeit ab, Quelle %s" % (d, j.get("sync")))
                    ok = True
                    break
                letzt = "Serverzeit unplausibel (Abweichung %.1f s)" % d
            else:
                letzt = "Antwort ohne ok/ms"
        else:
            letzt = "Antwort %s" % code
        if i < 7:
            schlaf(SEITE_PAUSE_S)
    if not ok:
        return "/api/zeit: %s" % letzt, texte
    kachel = False
    letzt2 = "keine Antwort"
    for i in range(4):
        code, body = hole("/", END_TIMEOUT)
        txt = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        if code == "200":
            if 'id="lu-time"' in txt:
                kachel = True
                break
            letzt2 = "alte Uhr-Kachel noch da" if 'id="live-time"' in txt else "Uhr-Kachel nicht gefunden"
        else:
            letzt2 = "Antwort %s" % code
        if i < 3:
            schlaf(SEITE_PAUSE_S)
    if kachel:
        texte.append("  Lage /: neue Uhr-Kachel (Pi-Zeit) vorhanden")
    else:
        texte.append("  WARNUNG Lage /: Uhr-Kachel nicht umgestellt (%s) - /api/zeit laeuft, Lage selbst unveraendert; Seite im Aufbau oder Anker passt nicht" % letzt2)
    return None, texte


def journal_pruefen(zeilen, dienst):
    if zeilen is None:
        return "Journal %s nicht lesbar" % dienst, 0
    treffer = [z for z in zeilen if "Traceback" in z or "TRACEBACK" in z]
    if treffer:
        return "Journal %s seit Neustart: Traceback (%d, Auszug maskiert)" % (dienst, len(treffer)), len(treffer)
    return "Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)), 0


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    basis_pruefen(root)
    neu, info, raws, stands, schon = berechne(root)
    for name in DATEIEN:
        h0, n0 = stands[name]
        h1, n1 = sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, h0[:16], h1[:16], h1, n0, n1))
    for z in info:
        ausgabe(z)
    if dry:
        was = (DASH if not schon else "nichts (schon angewandt)")
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur prepper-dashboard neu starten (Lage bleibt; Lage-Kachel Uhrzeit zeigt die Pi-Zeit, neue Schnittstelle /api/zeit)." % was)
        return 0
    if schon and kein:
        ausgabe("Code schon angewandt; --kein-neustart: Dienste laufen weiter")
        return 0
    backups = {}
    if schon:
        raws, backups = rollback_quellen(root)
        if backups:
            for name, p in backups.items():
                ausgabe("Rollback-Quelle %s" % os.path.basename(p))
        else:
            raws = {}
            ausgabe("Hinweis: kein passendes Backup fuer Rollback gefunden")
    else:
        for name in DATEIEN:
            if stands[name] == ENDE[name]:
                continue
            pf = os.path.join(root, name)
            bak = sichern(pf)
            backups[name] = bak
            ausgabe("Backup %s" % bak)
            schreibe(pf, neu[name])
            ausgabe("geschrieben %s sha256 %s bytes %d" % (name, sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))))
    if kein:
        ausgabe("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart prepper-dashboard (oder dieses Skript ohne Option)")
        return 0
    pfade = list(SEITEN) + list(APIS)
    vorher = {}
    if live:
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher = messen(pfade, 15)
        for p in pfade:
            zus = " (nur Hinweis)" if p in HINWEIS_404 and vorher.get(p) != "200" else ""
            ausgabe("  Vorher %-24s %s%s" % (p, vorher.get(p), zus))
        stc, stb = hole(STATUS_API, 8)
        ausgabe("  Vorher %s -> %s loading=%s" % (STATUS_API, stc, json_von(stb).get("loading")))
        pr = unit_props(D_DASH)
        ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")
    seit = jetzt()
    rc1 = restart_dienst(D_DASH)
    if rc1 != 0:
        if backups:
            _rueckbau(root, raws)
            restart_dienst(D_DASH)
        raise Stop("STOP Neustart fehlgeschlagen - Rollback")
    if live:
        ausgabe("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        dt, ok_load, zeilen = boot_messung(SEITEN + APIS, boot_max)
        for z in zeilen:
            ausgabe(z)
        if ok_load:
            ausgabe("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % dt)
        else:
            ausgabe("  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, einfo = endpruefung(pfade, vorher)
        for z in einfo:
            ausgabe(z)
        for p in HINWEIS_404:
            if vorher.get(p) != "200":
                ausgabe("  Hinweis %s %s (vorher %s, kein Kriterium)" % (p, messen([p], 8).get(p), vorher.get(p)))
        ufehl, utexte = zeit_pruefen(ok_load)
        for z in utexte:
            ausgabe(z)
        if ufehl:
            fehler.append(ufehl)
            ausgabe("  STOP " + ufehl)
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
            ausgabe("  STOP Lage veraendert (vorher %s nachher %s)" % (lage0[1], lage1[1]))
        else:
            ausgabe("  Hinweis Lage /api/lage_grund jetzt %s (vorher %s; Lage unveraendert)" % (lage1[0], lage0[0]))
        msg, ntb = journal_pruefen(journal_dienst(D_DASH, seit), D_DASH)
        ausgabe("  " + msg)
        if ntb:
            fehler.append(msg)
        if fehler:
            if backups:
                _rueckbau(root, raws)
                restart_dienst(D_DASH)
            raise Stop("STOP nach Neustart: %s - Rollback" % "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-dashboard; sonst nichts. Laufzeit %d s" % int(jetzt() - t0))
    return 0


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _exec_lu_tests(text):
    import io
    import contextlib
    i = text.find("# ===== lageUhr:")
    k = text.find("# ===== /lageUhr =====")
    _ck(i > 0 and k > i, "Marker lageuhr-Block")
    if not (i > 0 and k > i):
        return {}
    blk = text[i:k]
    loc = {}
    with contextlib.redirect_stdout(io.StringIO()):
        exec(blk, loc)                # ohne app: keine Route, kein Haken; eigener Selbsttest laeuft beim Import
        msg = loc["selftest_lageuhr"]()
    _ck("lageuhr ok" in msg, "selftest_lageuhr: %s" % msg)
    _ck(loc.get("LU_STATE") == {"route": 0, "hook": 0}, "ohne app weder Route noch Haken: %s" % loc.get("LU_STATE"))
    js = loc.get("_LU_JS", "")
    nd = shutil.which("node")
    if nd and js:
        d = tempfile.mkdtemp(prefix="lageuhr-js-")
        try:
            fp = os.path.join(d, "t.js")
            with open(fp, "w", encoding="utf-8") as h:
                h.write(js[len('<script id="lu-js">'):js.rindex("</script>")])
            r = subprocess.run([nd, "--check", fp], capture_output=True, text=True, timeout=30)
            _ck(r.returncode == 0, "node --check: %s" % (r.stderr or "")[:200])
        except Exception as ex:
            _ck(False, "node --check: %s" % type(ex).__name__)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    try:
        import flask
    except Exception:
        flask = None
    if flask is not None:
        app = flask.Flask("lageuhr_test")
        seite = ('<html><body><div class="card full" style="margin-bottom:10px;text-align:center">\n  <div class="title" id="fs8-uhr">Uhrzeit</div>\n'
                 '  <div class="clock"><span id="live-time">14:21:05</span></div>\n  <div class="medium">Mittwoch, 09.12.2026</div>\n</div>\n'
                 '<script id="staleTsBoot">\n(function(){\n  function ageOf(text){\n' + "    var dt = new Date(+p[3], +p[2]-1, +p[1], +p[4], +p[5], +p[6]);\n    return (Date.now() - dt.getTime())/1000;" +
                 '\n  }\n  function ageHms(text){\n' + "    var now = new Date();\n    var dt = new Date(now.getFullYear(), now.getMonth(), now.getDate(), +p[1], +p[2], +p[3]);\n"
                 "    if (dt.getTime() - Date.now() > 2*3600*1000) dt.setDate(dt.getDate()-1);\n    return (Date.now() - dt.getTime())/1000;" + '\n  }\n})();\n</script></body></html>')

        @app.route("/")
        def _lu_t_start():
            return flask.Response(seite, mimetype="text/html")

        @app.route("/x")
        def _lu_t_x():
            return flask.Response(seite, mimetype="text/html")

        loc2 = {"app": app}
        with contextlib.redirect_stdout(io.StringIO()):
            exec(blk, loc2)
        _ck(loc2.get("LU_STATE") == {"route": 1, "hook": 1}, "mit app: Route und Haken: %s" % loc2.get("LU_STATE"))
        cl = app.test_client()
        r1 = cl.get("/")
        b1 = r1.get_data(as_text=True)
        _ck(r1.status_code == 200 and 'id="lu-time"' in b1 and 'id="live-time"' not in b1 and "luBerlinHms" in b1, "Lage-Seite umgeformt")
        _ck(cl.get("/x").get_data(as_text=True) == seite, "andere Seiten unveraendert")
        r2 = cl.get("/api/zeit")
        j2 = r2.get_json(silent=True) or {}
        _ck(r2.status_code == 200 and j2.get("ok") is True and abs(j2.get("ms", 0) / 1000.0 - time.time()) < 5 and j2.get("sync") in ("gruen", "gelb", "grau")
            and "no-store" in (r2.headers.get("Cache-Control") or ""), "/api/zeit: %s" % j2)
        with contextlib.redirect_stdout(io.StringIO()):
            exec(blk, loc2)           # zweiter Import: kein zweiter Haken, keine zweite Route
        _ck(loc2.get("LU_STATE") == {"route": 0, "hook": 0}, "zweiter Import doppelt nichts: %s" % loc2.get("LU_STATE"))
    return loc


NEU_SEITE = b'<html><div class="clock"><span id="lu-time">--:--:--</span></div></html>'
ALT_SEITE = b'<html><div class="clock"><span id="live-time">14:21:05</span></div></html>'


def _fake_live(tmp, pages="200"):
    """Live-Pfad mit Fake-RUN/HOLE, ganz stumm. pages: '200', '500' (Startseiten 5xx), 'zeit' (/api/zeit mit falscher Zeit),
    '404' (/api/zeit fehlt) oder 'alt' (Lage-Seite noch mit alter Uhr: nur Warnung, kein Rollback)."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"pid": "100", "ts": "T100", "fail": pages == "500", "alt": pages == "alt", "zeit": pages == "zeit", "n404": pages == "404", "n_restart": 0, "out": ""}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        name = os.path.basename(cmd[0]) if cmd else ""
        args = list(cmd)
        if name == "sudo":
            args = cmd[1:]
            name = os.path.basename(args[0]) if args else ""
        if name == "systemctl":
            if len(args) >= 2 and args[1] == "show":
                out = "MainPID=%s\nActiveEnterTimestamp=%s\nActiveState=active\nSubState=running\nNRestarts=0\n" % (state["pid"], state["ts"])
                return 0, out
            if len(args) >= 3 and args[1] == "restart":
                if args[2] != D_DASH:
                    return 1, "forbidden"
                state["n_restart"] += 1
                state["pid"] = str(int(state["pid"]) + 1)
                state["ts"] = "T" + state["pid"]
                return 0, ""
        if name == "journalctl":
            return 0, "started\nok\n"
        if name == "pgrep":
            return 0, "1\n"
        return 127, ""

    def fake_hole(pfad, timeout=8):
        if state["fail"] and state["n_restart"] >= 1 and pfad in ("/", "/funk"):
            return "500", b"err"
        if pfad == STATUS_API:
            return "200", b'{"loading": false}'
        if pfad == "/api/lage_grund":
            return "200", b'{"lage": "ruhig", "jetzt": {"text": "ok"}}'
        if pfad == "/api/zeit":
            if state["n_restart"] < 1 or state["n404"]:
                return "404", b"nf"
            ms = int(jetzt() * 1000) + (3600 * 1000 if state["zeit"] else 0)
            return "200", json.dumps({"ok": True, "ms": ms, "sync": "gruen", "label": "x"}).encode("utf-8")
        if pfad == "/":
            return "200", (ALT_SEITE if (state["n_restart"] < 1 or state["alt"]) else NEU_SEITE)
        return "200", b"ok"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN = fake_run
        HOLE = fake_hole
        SCHLAF = lambda s: None
        import io
        import contextlib
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, False, False, True, boot_max=1)
        finally:
            state["out"] = buf.getvalue()
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    tmp = tempfile.mkdtemp(prefix="apply-lageuhr-")
    try:
        # START-Quellen: Datei, name.bak-* im Root (jede Kennung), nur fuer Tests LAGEUHR_START_DIR
        quellen = {}
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            _ck(bool(treffer), "keine START-Kopie von %s gefunden" % name)
            if treffer:
                quellen[name] = treffer[0]
        if len(quellen) == len(DATEIEN):
            for name in DATEIEN:
                shutil.copy2(quellen[name], os.path.join(tmp, name))
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon, "nicht schon angewandt auf START")
            for name in DATEIEN:
                b = neu[name].encode("utf-8")
                _ck((sha256(b), len(b)) == ENDE[name], "%s ENDE %s/%d" % (name, sha256(b)[:16], len(b)))
                compile(neu[name], name, "exec")
            # Nur der Block kommt dazu: ohne ihn ist die Datei wieder genau START (nichts anderes veraendert)
            roh = neu[DASH].replace(LU_BLOCK + "\n\n\n", "", 1)
            _ck((sha256(roh.encode("utf-8")), len(roh.encode("utf-8"))) == START[DASH], "ohne lageUhr-Block genau START")
            _exec_lu_tests(neu[DASH])
            neu2, _inf2 = patch_dashboard(neu[DASH])
            _ck(neu2 == neu[DASH], "dashboard idempotent")
            try:
                basis_pruefen(tmp)
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            open(os.path.join(tmp, DASH), "a").write("#x\n")
            try:
                basis_pruefen(tmp)
                _ck(False, "Guard sollte fremden Stand ablehnen")
            except Stop as e:
                _ck("Hash-Guard" in str(e), "Guard-Text")
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))

            # Live-Pfad 1: erster Lauf, Fake-RUN, Erfolg
            rc, calls, st, err = _fake_live(tmp, pages="200")
            _ck(rc == 0 and err is None, "Live erster Lauf rc=%s err=%s" % (rc, err))
            got = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got), len(got)) == ENDE[DASH], "Live geschrieben ENDE")
            _ck(any("restart" in c and D_DASH in c for c in calls), "Live Neustart Dashboard")
            _ck(not any(D_SDR in c and "restart" in c for c in calls), "Live kein Neustart prepper-sdr")
            _ck(any(os.path.basename(x).startswith(DASH + ".bak-lageuhr-") for x in os.listdir(tmp)), "Live Backup angelegt")
            _ck("/api/zeit: ok" in st.get("out", "") and "neue Uhr-Kachel" in st.get("out", "") and "WARNUNG" not in st.get("out", ""), "Live Ausgabe /api/zeit ok, neue Kachel")

            # Live-Pfad 2: Wiederholung (schon ENDE), Backup als Rollback-Quelle, Erfolg
            rc2, calls2, st2, err2 = _fake_live(tmp, pages="200")
            _ck(rc2 == 0 and err2 is None, "Live Wiederholung rc=%s err=%s" % (rc2, err2))
            _ck((sha256(open(os.path.join(tmp, DASH), "rb").read()), os.path.getsize(os.path.join(tmp, DASH))) == ENDE[DASH], "Wiederholung bleibt ENDE")
            raws_b, baks = rollback_quellen(tmp)
            _ck(DASH in baks and (sha256(raws_b[DASH]), len(raws_b[DASH])) == START[DASH], "schon-angewandt Rollback-Quelle ist START")

            # Live-Pfad 3: schon ENDE, Seiten 500 -> Rollback auf START, erneuter Neustart
            rc3, calls3, st3, err3 = _fake_live(tmp, pages="500")
            _ck(rc3 == 2 and err3 is not None and "Rollback" in str(err3), "Live 5xx loest Rollback aus: %s" % err3)
            got3 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got3), len(got3)) == START[DASH], "Rollback stellt START wieder her")
            _ck(st3.get("n_restart", 0) >= 2, "Rollback startet Dashboard erneut (%s)" % st3.get("n_restart"))

            # Live-Pfad 4: erster Lauf, /api/zeit mit unplausibler Zeit -> Rollback
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
            rc4, calls4, st4, err4 = _fake_live(tmp, pages="zeit")
            _ck(rc4 == 2 and err4 is not None and "Rollback" in str(err4) and "api/zeit" in str(err4), "Live /api/zeit unplausibel loest Rollback aus: %s" % err4)
            got4 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got4), len(got4)) == START[DASH], "Rollback nach /api/zeit-Fehler stellt START wieder her")

            # Live-Pfad 5: erster Lauf, /api/zeit fehlt (404) -> Rollback
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
            rc5, calls5, st5, err5 = _fake_live(tmp, pages="404")
            _ck(rc5 == 2 and err5 is not None and "Rollback" in str(err5) and "api/zeit" in str(err5), "Live /api/zeit 404 loest Rollback aus: %s" % err5)
            got5 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got5), len(got5)) == START[DASH], "Rollback nach 404 stellt START wieder her")

            # Live-Pfad 6: erster Lauf, /api/zeit ok, Lage-Seite noch mit alter Uhr -> nur Warnung, kein Rollback
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
            rc6, calls6, st6, err6 = _fake_live(tmp, pages="alt")
            _ck(rc6 == 0 and err6 is None and "WARNUNG" in st6.get("out", ""), "Live alte Kachel: nur Warnung (rc=%s err=%s)" % (rc6, err6))
            got6 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got6), len(got6)) == ENDE[DASH], "alte Kachel: kein Rollback, ENDE bleibt")
        # Backup-Helfer
        f = os.path.join(tmp, "t.txt")
        open(f, "w").write("a")
        b1 = sichern(f)
        _ck(os.path.isfile(b1) and "bak-lageuhr-" in b1, "Backup")
        schreibe(f, "b")
        _ck(open(f).read() == "b", "atomar schreiben")
        # start_kopien findet bak im Root
        bak_root = tempfile.mkdtemp(prefix="lageuhr-bakroot-")
        try:
            _ck(DASH in quellen, "START-Kopie fuer bak-Test")
            open(os.path.join(bak_root, DASH), "w").write("ende-stand")
            if DASH in quellen:
                open(os.path.join(bak_root, DASH + ".bak-irgendwas-20261205-000000"), "wb").write(open(quellen[DASH], "rb").read())
            tre = start_kopien(bak_root, DASH)
            _ck(DASH not in quellen or any(x.endswith(".bak-irgendwas-20261205-000000") for x in tre), "START aus beliebigem bak-Name")
        finally:
            shutil.rmtree(bak_root, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        GEHEIM.clear()
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", f)
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("LAGEUHR_NOVENV") or os.environ.get("LAGEUHR_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["LAGEUHR_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError as exc:
        print("Hinweis: venv-Umschaltung nicht moeglich (%s) - weiter mit %s" % (exc, sys.executable))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=BASIS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-lageuhr.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
