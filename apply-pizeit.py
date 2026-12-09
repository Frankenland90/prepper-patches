#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-pizeit: Zeit im ganzen Dashboard aus der eigenen Zeitquelle des Pi statt aus der Geraetezeit (Frank, 09.12.2026).

Nur dashboard.py (Block nach lageUhr), nur Anzeige:
- gemeinsamer Zeitkern window.PZ, genau einmal frueh im <head> jeder HTML-Seite (after_request auf text/html, also auch
  Seiten aus lage_pages.py/zusatzinfo.py). Abgleich wie die Lage-Uhr: /api/zeit, kleinste Laufzeit, alle 60 s und beim
  Zurueckkehren in den Tab. PZ.now(), PZ.nowS(), PZ.status(), Berliner Formate hm/hms/dm/datum/wochentag/heute/gestern.
- Vor dem ersten Abgleich: Seitenstand = Serverzeit beim Ausliefern + vergangene Zeit (performance.now), nie die
  Geraeteuhr; auf der Lage-Uhr sichtbar 'Seitenstand · Abgleich laeuft'.
- Lage-Uhr nutzt den Kern (kein zweiter Abgleich), alte Zeile Zeit-Offset nur in der Lage-Uhr-Kachel entfernt.
- 34 Zeit-/Alter-Stellen in den Seiten gezielt per Anker umgestellt; Anker fehlt -> Stelle bleibt, WARNUNG im Journal.
- Date/Date.now werden nicht ueberschrieben. Server: Prozess-Zeitzone wird auf Europe/Berlin geprueft (sonst korrigiert).
- /pi: Zeile 'Zeitquelle' im Systemstatus (gruen raspberrypi2, gelb Internet, grau nicht synchron).
Lage, /api/lage_grund und Blinken unveraendert; technische Stoerungen aendern die Lage nicht.

Guards START/ENDE, Backup, atomar, Auto-Rollback (Seiten 5xx, Lage veraendert, Traceback, /api/zeit fehlt/unplausibel,
Lage ohne Zeitkern, Zeitkern doppelt). Neustart nur prepper-dashboard, dann /api/sysboot/status loading=false (max 240 s).
Keine Zeitsperre. Keine Seriennummern in Ausgaben.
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

KENNUNG = "pizeit"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("PIZEIT_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("PIZEIT_BOOT_MAX") or 240)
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
    DASH: ("e6b546ffff711314c9980567d43a3c6dc221330fcdfae95b597f9097d972d39e", 1533310),
}
ENDE = {
    DASH: ("9bba0feb95cb5346562e3da76276daad82d70e048f20b24de69242c69b8ea73b", 1564190),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/pi", "/karte", "/mesh", "/mesh2", "/news", "/zuhause",
          "/lokal", "/lokale-energie", "/pegel", "/medizin", "/speicher", "/luft", "/aprs", "/meteor", "/rundfunk", "/dabhist"]
APIS = ["/api/zeit", "/api/time", "/api/lage_grund", "/api/sdr/status", "/api/sdr/ui", "/api/zusatzinfo/status"]
HINWEIS_STATUS = "/api/pizeit/status"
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

OLD_MARK = '\n# ===== /lageUhr =====\n\n\nif __name__ == "__main__":\n'

PZ_BLOCK = '# ===== piZeit: Zeit im ganzen Dashboard aus der eigenen Zeitquelle (Pi/chrony: raspberrypi2 GPS/PPS bzw. Internet-NTP) - gemeinsamer Zeitkern window.PZ in jeder Seite, Zeit-/Alter-Stellen gezielt per Anker umgestellt, Lage-Uhr nutzt den Kern, /pi Zeile Zeitquelle; Lage, /api/lage_grund und Blinken unveraendert =====\nimport json as _pz_json\nimport os as _pz_os\nimport re as _pz_re\nimport threading as _pz_thr\nimport time as _pz_time\n\nPZ_STATE = {"hook": 0, "route": 0, "tz": "unbekannt", "lu": 0, "antwort": 0}\n_PZ_KERN_JS = r"""(function(){\nvar W=window;\nif(W.PZ&&W.PZ.v)return;\nvar PZ={v:1,ok:false,state:\'seite\'};\nW.PZ=PZ;\nvar S0=__PZ_S0__;\nfunction pf(){try{if(W.performance&&W.performance.now)return W.performance.now();}catch(e){}return Date.now();}\nvar P0=pf();\nvar fmt=null;\ntry{fmt=new Intl.DateTimeFormat(\'de-DE\',{timeZone:\'Europe/Berlin\',hourCycle:\'h23\',weekday:\'long\',year:\'numeric\',month:\'2-digit\',day:\'2-digit\',hour:\'2-digit\',minute:\'2-digit\',second:\'2-digit\'});if(!fmt.formatToParts)fmt=null;}catch(e){fmt=null;}\nvar WT=[\'Sonntag\',\'Montag\',\'Dienstag\',\'Mittwoch\',\'Donnerstag\',\'Freitag\',\'Samstag\'];\nfunction two(n){return (n<10?\'0\':\'\')+n;}\nfunction lastSun(y,m){var d=new Date(Date.UTC(y,m+1,0,1,0,0));return d.getTime()-d.getUTCDay()*86400000;}\nfunction offEU(ms){var y=new Date(ms).getUTCFullYear();return (ms>=lastSun(y,2)&&ms<lastSun(y,9))?120:60;}\nfunction toMs(t){t=+t;return (t>100000000000||t<-100000000000)?t:t*1000;}\nfunction parts(ms){\n  ms=+ms;if(!isFinite(ms))return null;\n  if(fmt){try{var o={};var a=fmt.formatToParts(new Date(ms));for(var i=0;i<a.length;i++)o[a[i].type]=a[i].value;if(o.hour===\'24\')o.hour=\'00\';if(o.year&&o.month&&o.day&&o.hour&&o.minute&&o.second)return o;}catch(e){}}\n  var d=new Date(ms+offEU(ms)*60000);\n  return {year:String(d.getUTCFullYear()),month:two(d.getUTCMonth()+1),day:two(d.getUTCDate()),hour:two(d.getUTCHours()),minute:two(d.getUTCMinutes()),second:two(d.getUTCSeconds()),weekday:WT[d.getUTCDay()]};\n}\nfunction offMin(ms){var o=parts(ms);if(!o)return 60;return Math.round((Date.UTC(+o.year,+o.month-1,+o.day,+o.hour,+o.minute,+o.second)-Math.floor(ms/1000)*1000)/60000);}\nvar Z={off:null,okAt:null,info:null,tried:false,busy:false,L:[]};\nfunction now(){if(typeof Z.off===\'number\')return Date.now()+Z.off;return S0+(pf()-P0);}\nfunction berlin(y,mo,d,h,mi,s){var g=Date.UTC(y,mo-1,d,h||0,mi||0,s||0);if(!isFinite(g))return NaN;var r=g-offMin(g)*60000;return g-offMin(r)*60000;}\nfunction key(ms){var o=parts(ms);return o?o.year+\'-\'+o.month+\'-\'+o.day:\'\';}\nPZ.now=now;\nPZ.nowS=function(){return now()/1000;};\nPZ.parts=parts;\nPZ.offMin=offMin;\nPZ.tz=function(ms){var m=offMin(ms===undefined?now():+ms);return m===120?\'MESZ\':(m===60?\'MEZ\':\'\');};\nPZ.berlin=berlin;\nPZ.berlinHms=function(h,mi,s){var o=parts(now());if(!o)return NaN;var e=berlin(+o.year,+o.month,+o.day,h,mi,s);if(e-now()>7200000)e-=86400000;return e;};\nPZ.hm=function(t){var o=parts(toMs(t));return o?o.hour+\':\'+o.minute:\'\\u2013\';};\nPZ.hms=function(t){var o=parts(toMs(t));return o?o.hour+\':\'+o.minute+\':\'+o.second:\'\\u2013\';};\nPZ.dm=function(t){var o=parts(toMs(t));return o?o.day+\'.\'+o.month+\'.\':\'\\u2013\';};\nPZ.datum=function(t){var o=parts(toMs(t));return o?o.day+\'.\'+o.month+\'.\'+o.year:\'\\u2013\';};\nPZ.wochentag=function(t){var o=parts(toMs(t));return o?(o.weekday||\'\'):\'\';};\nPZ.tagKey=function(t){return key(toMs(t));};\nPZ.heute=function(t){var k=key(toMs(t));return !!k&&k===key(now());};\nPZ.gestern=function(t){var k=key(toMs(t)),o=parts(now());if(!k||!o)return false;return k===key(berlin(+o.year,+o.month,+o.day,12,0,0)-86400000);};\nPZ.tag=function(t){return PZ.heute(t)?\'heute\':(PZ.gestern(t)?\'gestern\':PZ.dm(t));};\nPZ.heuteDate=function(){var o=parts(now());if(!o)return new Date(NaN);return new Date(+o.year,+o.month-1,+o.day,12,0,0);};\nPZ.status=function(){\n  var s={state:\'seite\',sync:\'grau\',label:\'\',err_us:null,devOff:null,tried:Z.tried,ageMin:null,busy:Z.busy};\n  if(typeof Z.off===\'number\'){\n    var age=pf()-Z.okAt;s.devOff=Z.off;s.ageMin=Math.round(age/60000);\n    if(age>300000){s.state=\'alt\';}\n    else{var j=Z.info||{};s.state=\'sync\';s.sync=j.sync||\'grau\';s.label=j.label||\'\';s.err_us=(typeof j.err_us===\'number\')?j.err_us:null;s.tz_fix=(j.tz_fix===true);}\n  }\n  return s;\n};\nPZ.on=function(fn){if(typeof fn===\'function\')Z.L.push(fn);};\nfunction fire(){var s=PZ.status();PZ.state=s.state;PZ.ok=(s.state===\'sync\'&&s.sync!==\'grau\');for(var i=0;i<Z.L.length;i++){try{Z.L[i](s);}catch(e){}}}\nfunction probe(cb){\n  var t0=pf();\n  try{\n    if(!W.fetch){cb(null);return;}\n    W.fetch(\'/api/zeit\',{cache:\'no-store\',credentials:\'same-origin\'}).then(function(r){\n      var t1=pf(),d1=Date.now();\n      if(!r.ok)throw new Error(\'http\');\n      return r.json().then(function(j){\n        if(!j||typeof j.ms!==\'number\')throw new Error(\'json\');\n        var rtt=t1-t0;\n        try{cb({rtt:rtt,off:j.ms+rtt/2-d1,j:j});}catch(e){}\n      });\n    }).catch(function(){try{cb(null);}catch(e){}});\n  }catch(e){try{cb(null);}catch(e2){}}\n}\nfunction sync(n){\n  if(Z.busy)return;\n  Z.busy=true;\n  var left=n||3,best=null;\n  function step(){\n    probe(function(r){\n      if(r&&isFinite(r.off)&&(!best||r.rtt<best.rtt))best=r;\n      left--;\n      if(left>0){setTimeout(step,150);}\n      else{\n        Z.busy=false;Z.tried=true;\n        if(best&&best.rtt<4000){Z.off=best.off;Z.okAt=pf();Z.info=best.j;}\n        fire();\n      }\n    });\n  }\n  step();\n}\nPZ.sync=sync;\nW.luNow=now;W.luBerlin=berlin;W.luBerlinHms=PZ.berlinHms;W.luParts=parts;W.luBerlinOff=offMin;\ntry{\n  sync(5);\n  setInterval(function(){sync(3);},60000);\n  document.addEventListener(\'visibilitychange\',function(){if(!document.hidden)sync(3);});\n  W.addEventListener(\'pageshow\',function(ev){if(ev&&ev.persisted)sync(3);});\n  setInterval(function(){var s=PZ.status();if(s.state!==PZ.state)fire();},30000);\n}catch(e){}\n})();"""\n_PZ_LU_JS = \'<script id="lu-js">\\n\' + r"""(function(){try{\nvar W=window,PZ=W.PZ;\nvar T=document.getElementById(\'lu-time\'),D=document.getElementById(\'lu-date\'),Z=document.getElementById(\'lu-tz\'),S=document.getElementById(\'lu-status\'),O=document.getElementById(\'lu-ort\'),V=document.getElementById(\'lu-dev\');\nif(!T||!D||!S||!Z||!O||!V)return;\nif(!PZ||!PZ.now){S.textContent=\'Pi-Zeit nicht verf\\u00fcgbar\';return;}\nvar card=T.closest?T.closest(\'.card\'):null;\nvar COL={gruen:[\'#22c55e\',\'#22c55e66\'],gelb:[\'#eab308\',\'#eab30888\'],grau:[\'#94a3b8\',\'#64748b88\']};\nvar tmr=null;\nfunction two(n){return (n<10?\'0\':\'\')+n;}\nfunction acc(us){if(typeof us!==\'number\'||!isFinite(us)||us<0)return \'\';if(us<1000)return \'\\u00b1\'+Math.round(us)+\' \\u00b5s\';var ms=us/1000;if(ms<1000)return \'\\u00b1\'+(ms<10?ms.toFixed(1).replace(\'.\',\',\'):String(Math.round(ms)))+\' ms\';return \'\\u00b1\'+(ms/1000).toFixed(1).replace(\'.\',\',\')+\' s\';}\nfunction paint(k){var c=COL[k]||COL.grau;S.style.color=c[0];T.style.color=(k===\'grau\')?\'#94a3b8\':\'\';if(card)card.style.borderColor=c[1];}\nfunction show(el,txt){if(txt){el.textContent=txt;el.style.display=\'\';}else{el.textContent=\'\';el.style.display=\'none\';}}\nfunction render(){try{\n  var st=PZ.status(),ms=PZ.now(),o=PZ.parts(ms);\n  if(!o){T.textContent=\'--:--:--\';D.textContent=\'\\u00a0\';Z.textContent=\'\';S.textContent=\'Pi-Zeit nicht verf\\u00fcgbar\';paint(\'grau\');show(O,\'\');show(V,\'\');return;}\n  T.textContent=o.hour+\':\'+o.minute+\':\'+o.second;\n  D.textContent=(o.weekday||\'\')+\', \'+o.day+\'.\'+o.month+\'.\'+o.year;\n  var bo=PZ.offMin(ms);\n  Z.textContent=PZ.tz(ms);\n  var k=\'grau\',txt;\n  if(st.state===\'seite\'){txt=st.tried?\'Pi-Zeit nicht verf\\u00fcgbar \\u00b7 Seitenstand\':\'Seitenstand \\u00b7 Abgleich l\\u00e4uft \\u2026\';}\n  else if(st.state===\'alt\'){txt=\'Pi-Zeit nicht verf\\u00fcgbar \\u00b7 letzte Sync vor \'+st.ageMin+\' min\';}\n  else if(st.sync===\'grau\'){txt=\'nicht synchron\';}\n  else{k=st.sync;var a=acc(st.err_us);txt=(st.label||\'Pi-Zeit\')+(a?\' \\u00b7 \'+a:\'\');}\n  S.textContent=txt;paint(k);\n  var dl=new Date(ms),dv=-dl.getTimezoneOffset();\n  if(dv!==bo){var df=(dv-bo)/60;show(O,\'Ortszeit \'+two(dl.getHours())+\':\'+two(dl.getMinutes())+\' \\u00b7 \'+(df<0?\'\\u2212\':\'+\')+String(Math.abs(df)).replace(\'.\',\',\')+\' h\');}else{show(O,\'\');}\n  var ab=(typeof st.devOff===\'number\')?Math.abs(st.devOff):0;\n  if(ab>2000&&k!==\'grau\'){var sec=Math.round(ab/1000);show(V,\'iPhone-Uhr weicht \'+(sec<120?sec+\' s\':(sec<7200?Math.round(sec/60)+\' min\':Math.round(sec/3600)+\' h\'))+\' ab\');}else{show(V,\'\');}\n}catch(e){}}\nfunction tick(){\n  if(tmr)clearTimeout(tmr);\n  render();\n  var d=1000-(PZ.now()%1000)+15;\n  if(!isFinite(d))d=1000;\n  tmr=setTimeout(tick,Math.max(50,Math.min(1100,d)));\n}\nPZ.on(render);\ntick();\ndocument.addEventListener(\'visibilitychange\',function(){if(!document.hidden)tick();});\n}catch(e){}})();\n""" + \'</script>\'\n_PZ_PI_JS = \'<script id="pz-pi-js">\\n\' + r"""(function(){try{\nvar W=window,PZ=W.PZ,E=document.getElementById(\'pz-pi\');\nif(!E)return;\nif(!PZ||!PZ.status){E.textContent=\'Zeitquelle: nicht verf\\u00fcgbar\';return;}\nfunction acc(us){if(typeof us!==\'number\'||!isFinite(us)||us<0)return \'\';if(us<1000)return \'\\u00b1\'+Math.round(us)+\' \\u00b5s\';var ms=us/1000;if(ms<1000)return \'\\u00b1\'+(ms<10?ms.toFixed(1).replace(\'.\',\',\'):String(Math.round(ms)))+\' ms\';return \'\\u00b1\'+(ms/1000).toFixed(1).replace(\'.\',\',\')+\' s\';}\nvar COL={gruen:\'#22c55e\',gelb:\'#eab308\',grau:\'#94a3b8\'};\nfunction render(){try{\n  var st=PZ.status(),k=\'grau\',txt;\n  if(st.state===\'seite\'){txt=st.tried?\'nicht erreichbar \\u00b7 Seitenstand\':\'Abgleich l\\u00e4uft \\u2026\';}\n  else if(st.state===\'alt\'){txt=\'keine Sync seit \'+st.ageMin+\' min\';}\n  else if(st.sync===\'grau\'){txt=\'nicht synchron\';}\n  else{k=st.sync;var a=acc(st.err_us);txt=(st.label||\'Pi-Zeit\')+(a?\' \\u00b7 \'+a:\'\');}\n  if(st.tz_fix)txt+=\' \\u00b7 Pi-Zeitzone korrigiert\';\n  E.textContent=\'\\u25cf Zeitquelle: \'+txt;E.style.color=COL[k]||COL.grau;\n}catch(e){}}\nPZ.on(render);render();\n}catch(e){}})();\n""" + \'</script>\'\n_PZ_REGELN = [\n    (\'stale_ageof\', \'    var dt = new Date(+p[3], +p[2]-1, +p[1], +p[4], +p[5], +p[6]);\\n    return (Date.now() - dt.getTime())/1000;\', \'    var dt = new Date(PZ.berlin(+p[3], +p[2], +p[1], +p[4], +p[5], +p[6]));\\n    return (PZ.now() - dt.getTime())/1000;\', False),\n    (\'stale_agehms\', \'    var now = new Date();\\n    var dt = new Date(now.getFullYear(), now.getMonth(), now.getDate(), +p[1], +p[2], +p[3]);\\n    if (dt.getTime() - Date.now() > 2*3600*1000) dt.setDate(dt.getDate()-1);\\n    return (Date.now() - dt.getTime())/1000;\', \'    var dt = new Date(PZ.berlinHms(+p[1], +p[2], +p[3]));\\n    return (PZ.now() - dt.getTime())/1000;\', False),\n    (\'lage_ageof\', \'    var dt = new Date(window.luBerlin(+p[3], +p[2], +p[1], +p[4], +p[5], +p[6]));\\n    return ((window.luNow ? window.luNow() : Date.now()) - dt.getTime())/1000;\', \'    var dt = new Date(PZ.berlin(+p[3], +p[2], +p[1], +p[4], +p[5], +p[6]));\\n    return (PZ.now() - dt.getTime())/1000;\', False),\n    (\'lage_agehms\', \'    var dt = new Date(window.luBerlinHms(+p[1], +p[2], +p[3]));\\n    return ((window.luNow ? window.luNow() : Date.now()) - dt.getTime())/1000;\', \'    var dt = new Date(PZ.berlinHms(+p[1], +p[2], +p[3]));\\n    return (PZ.now() - dt.getTime())/1000;\', False),\n    (\'energie_heute\', \'const n = hist.length, out = new Array(n), now = new Date();\', \'const n = hist.length, out = new Array(n), now = PZ.heuteDate();\', False),\n    (\'fmt_p2\', "function fmt(t){if(!t)return \'\\\\u2013\';var d=new Date(t*1000);return p2(d.getDate())+\'.\'+p2(d.getMonth()+1)+\'. \'+p2(d.getHours())+\':\'+p2(d.getMinutes());}", "function fmt(t){if(!t)return \'\\\\u2013\';return PZ.dm(t)+\' \'+PZ.hm(t);}", False),\n    (\'ft_p2\', "function ft(t){if(!t)return \'\\\\u2013\';var d=new Date(t*1000);return p2(d.getDate())+\'.\'+p2(d.getMonth()+1)+\'. \'+p2(d.getHours())+\':\'+p2(d.getMinutes());}", "function ft(t){if(!t)return \'\\\\u2013\';return PZ.dm(t)+\' \'+PZ.hm(t);}", True),\n    (\'hm_p2\', "function hm(t){var d=new Date(t*1000);return p2(d.getHours())+\':\'+p2(d.getMinutes());}", \'function hm(t){return PZ.hm(t);}\', False),\n    (\'su_countdown\', \'-Math.round(Date.now()/1000);cd[i]\', \'-Math.round(PZ.nowS());cd[i]\', False),\n    (\'dh_n0\', \'N0=j.now||Math.round(Date.now()/1000);\', \'N0=j.now||Math.round(PZ.nowS());\', False),\n    (\'dh_ago\', "var d=new Date(t*1000);return p2(d.getDate())+\'.\'+p2(d.getMonth()+1)+\'. \'+hm(t);}", "return PZ.dm(t)+\' \'+hm(t);}", False),\n    (\'dh_rel\', "var d=new Date(t*1000);return p2(d.getDate())+\'.\'+p2(d.getMonth()+1)+\'.\';}", \'return PZ.dm(t);}\', False),\n    (\'hm_p\', "function hm(t){if(!t)return \'\';var d=new Date(t*1000);function p(x){return (x<10?\'0\':\'\')+x;}return p(d.getHours())+\':\'+p(d.getMinutes());}", "function hm(t){if(!t)return \'\';return PZ.hm(t);}", False),\n    (\'sdr_ago\', \'var a=Math.max(0,(now||Date.now()/1000)-t);return a<90\', \'var a=Math.max(0,(now||PZ.nowS())-t);return a<90\', False),\n    (\'sdr_col\', \'var a=(now||Date.now()/1000)-t;return a<lim\', \'var a=(now||PZ.nowS())-t;return a<lim\', False),\n    (\'sdr_hm\', "function sdrHM(t){if(!t)return \'–\';var d=new Date(t*1000);function p(x){return (x<10?\'0\':\'\')+x;}return p(d.getDate())+\'.\'+p(d.getMonth()+1)+\'. \'+p(d.getHours())+\':\'+p(d.getMinutes());}", "function sdrHM(t){if(!t)return \'–\';return PZ.dm(t)+\' \'+PZ.hm(t);}", False),\n    (\'hm_strich\', "function hm(t){if(!t)return \'-\';var d=new Date(t*1000);return (\'0\'+d.getHours()).slice(-2)+\':\'+(\'0\'+d.getMinutes()).slice(-2);}", "function hm(t){if(!t)return \'-\';return PZ.hm(t);}", False),\n    (\'dm_slice\', "function dm(t){var d=new Date(t*1000);return (\'0\'+d.getDate()).slice(-2)+\'.\'+(\'0\'+(d.getMonth()+1)).slice(-2)+\'. \'+hm(t);}", "function dm(t){return PZ.dm(t)+\' \'+hm(t);}", False),\n    (\'hm_d2\', "function hm(t){var d=new Date(t*1000);return d2(d.getHours())+\':\'+d2(d.getMinutes());}", \'function hm(t){return PZ.hm(t);}\', False),\n    (\'dm_d2_leer\', "function dm(t){if(!t)return \'–\';var d=new Date(t*1000);return d2(d.getDate())+\'.\'+d2(d.getMonth()+1)+\'. \'+hm(t);}", "function dm(t){if(!t)return \'–\';return PZ.dm(t)+\' \'+hm(t);}", False),\n    (\'dm_d2\', "function dm(t){var d=new Date(t*1000);return d2(d.getDate())+\'.\'+d2(d.getMonth()+1)+\'. \'+hm(t);}", "function dm(t){return PZ.dm(t)+\' \'+hm(t);}", False),\n    (\'uf_now\', "function ufNow(){return (typeof D.now===\'number\')?D.now:Math.floor(Date.now()/1000);}", "function ufNow(){return (typeof D.now===\'number\')?D.now:Math.floor(PZ.nowS());}", False),\n    (\'uf_now2\', \'var now=D.now||Math.floor(Date.now()/1000);\', \'var now=D.now||Math.floor(PZ.nowS());\', False),\n    (\'uf_pp\', "catch(e){var d=new Date(t*1000);o={day:(\'0\'+d.getDate()).slice(-2),month:(\'0\'+(d.getMonth()+1)).slice(-2),year:d.getFullYear(),hour:(\'0\'+d.getHours()).slice(-2),minute:(\'0\'+d.getMinutes()).slice(-2),second:(\'0\'+d.getSeconds()).slice(-2)};}", \'catch(e){o=PZ.parts(t*1000)||{};}\', False),\n    (\'pi_ack_t0\', \'t0=Math.floor(Date.now()/1000)-2;\', \'t0=Math.floor(PZ.nowS())-2;\', False),\n    (\'pi_kalib\', "new Date(C.t*1000).toLocaleString(\'de-DE\',{day:\'2-digit\',month:\'2-digit\',hour:\'2-digit\',minute:\'2-digit\'})", "PZ.dm(C.t)+\', \'+PZ.hm(C.t)", False),\n    (\'pi_when\', "function when(t){if(!t)return \'–\';var d=new Date(t*1000),h=new Date();var hm=pad(d.getHours())+\':\'+pad(d.getMinutes());\\nreturn d.toDateString()===h.toDateString()?hm:pad(d.getDate())+\'.\'+pad(d.getMonth()+1)+\'. \'+hm;}", "function when(t){if(!t)return \'–\';var hm=PZ.hm(t);\\nreturn PZ.heute(t)?hm:PZ.dm(t)+\' \'+hm;}", False),\n    (\'pi_ago\', \'var a=Math.max(0,Date.now()/1000-t);return a<3600\', \'var a=Math.max(0,PZ.nowS()-t);return a<3600\', False),\n    (\'pi_chart_max\', \'max:Math.max(Date.now(),pts[pts.length-1][0]*1000)\', \'max:Math.max(PZ.now(),pts[pts.length-1][0]*1000)\', False),\n    (\'pi_chart_tick\', "callback:function(v){var d=new Date(v);return pad(d.getDate())+\'.\'+pad(d.getMonth()+1)+\'.\';}", \'callback:function(v){return PZ.dm(v);}\', False),\n    (\'hm_slice\', "function hm(t){var d=new Date(t*1000);return (\'0\'+d.getHours()).slice(-2)+\':\'+(\'0\'+d.getMinutes()).slice(-2);}", \'function hm(t){return PZ.hm(t);}\', False),\n    (\'pi_stumm\', \'mu*1000>Date.now()\', \'mu*1000>PZ.now()\', False),\n    (\'kalib_when\', "var a=new Date(x*1000),n=new Date();var hh=(\'0\'+a.getHours()).slice(-2)+\':\'+(\'0\'+a.getMinutes()).slice(-2);return (a.toDateString()===n.toDateString()?\'heute \':(\'0\'+a.getDate()).slice(-2)+\'.\'+(\'0\'+(a.getMonth()+1)).slice(-2)+\'. \')+hh;", "return (PZ.heute(x)?\'heute \':PZ.dm(x)+\' \')+PZ.hm(x);", True),\n    (\'sdrr_alter\', \'var m=Math.round((Date.now()/1000-t)/60);\', \'var m=Math.round((PZ.nowS()-t)/60);\', True),\n]\n_PZ_SOLL = {\n    \'/\': (\'lage_ageof\', \'lage_agehms\'),\n    \'/adsb\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/aprs\': (\'stale_ageof\', \'stale_agehms\', \'sdr_ago\', \'sdr_col\', \'sdr_hm\'),\n    \'/dabhist\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/energie\': (\'stale_ageof\', \'stale_agehms\', \'energie_heute\'),\n    \'/funk\': (\'stale_ageof\', \'stale_agehms\', \'fmt_p2\', \'hm_p2\', \'su_countdown\', \'dh_n0\', \'dh_ago\', \'dh_rel\', \'hm_p\'),\n    \'/karte\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/lokal\': (\'stale_ageof\', \'stale_agehms\', \'hm_strich\', \'dm_slice\'),\n    \'/lokale-energie\': (\'stale_ageof\', \'stale_agehms\', \'hm_strich\', \'dm_slice\'),\n    \'/luft\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/medizin\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/mesh\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/mesh2\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/meteor\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/news\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/pegel\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/pi\': (\'stale_ageof\', \'stale_agehms\', \'pi_ack_t0\', \'pi_kalib\', \'pi_when\', \'pi_ago\', \'pi_chart_max\', \'pi_chart_tick\', \'hm_slice\', \'pi_stumm\'),\n    \'/rundfunk\': (\'stale_ageof\', \'stale_agehms\', \'sdr_ago\', \'sdr_col\', \'sdr_hm\', \'hm_d2\', \'dm_d2_leer\'),\n    \'/speicher\': (\'stale_ageof\', \'stale_agehms\'),\n    \'/system\': (\'stale_ageof\', \'stale_agehms\', \'hm_d2\', \'dm_d2\', \'uf_now\'),\n    \'/umwelt\': (\'stale_ageof\', \'stale_agehms\', \'hm_d2\', \'dm_d2\', \'uf_now\', \'uf_now2\', \'uf_pp\'),\n    \'/zuhause\': (\'stale_ageof\', \'stale_agehms\'),\n}\n_PZ_HEAD_RX = _pz_re.compile(r"<head(?:\\s[^>]*)?>", _pz_re.I)\n_PZ_META_RX = _pz_re.compile(r"\\s*<meta\\s+charset=[^>]*>", _pz_re.I)\n_PZ_CLOCKOFF_RX = _pz_re.compile(r\'\\n[ \\t]*<div class="small" id="clock-off"[^>]*>[^<]*</div>\\s*<div class="small" id="clock-off2">[^<]*</div>\')\n_PZ_PISYS_RX = _pz_re.compile(r\'(<div[^>]*class="card"[^>]*>\\s*<div class="title">[^<]{0,12}Systemstatus \\(Prepper-Pi\\)</div>.*?)(\\n</div>)\', _pz_re.S)\n_PZ_PI_ZEILE = \'\\n  <div class="small" id="pz-pi" style="color:#94a3b8">\\u25cf Zeitquelle: Abgleich l\\u00e4uft \\u2026</div>\' + _PZ_PI_JS\n_PZ_STAT = {"seiten": {}, "warn": set(), "n": 0}\n_PZ_LOCK = _pz_thr.Lock()\n\n\ndef _pz_pfad(p):\n    try:\n        return (str(p or "").rstrip("/") or "/")\n    except Exception:\n        return "/"\n\n\ndef _pz_kern(ms):\n    return \'<script id="pz-kern">\\n\' + _PZ_KERN_JS.replace("__PZ_S0__", str(int(ms))) + \'\\n</script>\'\n\n\ndef _pz_seite(pfad, body, ms):\n    """Reine Textumformung einer HTML-Seite -> (body, info). Ohne <head> oder schon umgeformt: unveraendert.\n    Ersetzungen nur, wenn der Kern eingehaengt wurde (sonst waere PZ undefiniert)."""\n    info = {"kern": 0, "treffer": [], "extra": [], "voll": False}\n    if not isinstance(body, str) or \'id="pz-kern"\' in body:\n        return body, info\n    m = _PZ_HEAD_RX.search(body)\n    if not m or len(_PZ_HEAD_RX.findall(body)) != 1:\n        return body, info\n    pos = m.end()\n    mc = _PZ_META_RX.match(body, pos)\n    if mc:\n        pos = mc.end()\n    b = body[:pos] + _pz_kern(ms) + body[pos:]\n    info["kern"] = 1\n    for rid, alt, neu, _bed in _PZ_REGELN:\n        try:\n            if alt in b:\n                b = b.replace(alt, neu)\n                info["treffer"].append(rid)\n        except Exception:\n            pass\n    p = _pz_pfad(pfad)\n    try:\n        if p == "/" and len(_PZ_CLOCKOFF_RX.findall(b)) == 1 and \'id="lu-time"\' in b:\n            b = _PZ_CLOCKOFF_RX.sub("", b, count=1)\n            info["extra"].append("lage_zeitoffset_weg")\n    except Exception:\n        pass\n    try:\n        if p == "/pi" and \'id="pz-pi"\' not in b and len(_PZ_PISYS_RX.findall(b)) == 1:\n            b = _PZ_PISYS_RX.sub(lambda mm: mm.group(1) + _PZ_PI_ZEILE + mm.group(2), b, count=1)\n            info["extra"].append("pi_zeitquelle")\n    except Exception:\n        pass\n    info["voll"] = (\'id="staleTsBoot"\' in b) or (\'id="lu-js"\' in b)\n    return b, info\n\n\ndef _pz_merke(pfad, info):\n    try:\n        p = _pz_pfad(pfad)\n        soll = _PZ_SOLL.get(p, ())\n        fehlt = [r for r in soll if r not in info.get("treffer", [])] if info.get("voll") else []\n        if p == "/pi" and info.get("voll") and "pi_zeitquelle" not in info.get("extra", []):\n            fehlt.append("pi_zeitquelle")\n        if p == "/" and info.get("voll") and \'lage_zeitoffset_weg\' not in info.get("extra", []):\n            fehlt.append("lage_zeitoffset_weg")\n        with _PZ_LOCK:\n            _PZ_STAT["n"] += 1\n            _PZ_STAT["seiten"][p] = {"kern": info.get("kern", 0), "voll": bool(info.get("voll")), "treffer": list(info.get("treffer", [])),\n                                     "extra": list(info.get("extra", [])), "fehlt": fehlt, "t": int(_pz_time.time())}\n            neu = [r for r in fehlt if (p, r) not in _PZ_STAT["warn"]]\n            for r in neu:\n                _PZ_STAT["warn"].add((p, r))\n        for r in neu:\n            print("piZeit WARNUNG: Anker %s auf %s nicht gefunden - Stelle bleibt unveraendert" % (r, p), flush=True)\n    except Exception as e:\n        print("piZeit merke:", type(e).__name__, flush=True)\n\n\ndef _pz_after(resp):\n    try:\n        if resp.status_code != 200 or resp.direct_passthrough or resp.headers.get("Content-Encoding"):\n            return resp\n        if (resp.mimetype or "") != "text/html":\n            return resp\n        body = resp.get_data(as_text=True)\n        if len(body) > 8000000 or "<head" not in body.lower():\n            return resp\n        from flask import request as _pz_rq\n        b2, info = _pz_seite(_pz_rq.path, body, _pz_time.time() * 1000)\n        if b2 != body:\n            resp.set_data(b2)\n        if info.get("kern"):\n            _pz_merke(_pz_rq.path, info)\n    except Exception as e:\n        print("piZeit Seite:", type(e).__name__, str(e)[:120], flush=True)\n    return resp\n\n\ndef _pz_status_json():\n    with _PZ_LOCK:\n        s = dict((k, dict(v)) for k, v in _PZ_STAT["seiten"].items())\n        n = _PZ_STAT["n"]\n    return {"ok": True, "tz": PZ_STATE.get("tz"), "regeln": len(_PZ_REGELN), "n": n, "seiten": s,\n            "lu": PZ_STATE.get("lu"), "antwort": PZ_STATE.get("antwort")}\n\n\ndef _pz_api_status():\n    from flask import Response\n    try:\n        body = _pz_json.dumps(_pz_status_json(), separators=(",", ":"))\n    except Exception as e:\n        body = _pz_json.dumps({"ok": False, "fehler": type(e).__name__})\n    r = Response(body, mimetype="application/json")\n    r.headers["Cache-Control"] = "no-store"\n    return r\n\n\ndef _pz_tz_pruefen(jetzt=None, setze=True):\n    """Prozess-Zeitzone muss Europe/Berlin entsprechen (Sommer und Winter). Sonst TZ=Europe/Berlin setzen. -> ok|korrigiert|falsch|unbekannt."""\n    try:\n        from datetime import datetime as _pz_dt\n        from zoneinfo import ZoneInfo as _pz_zi\n        z = _pz_zi("Europe/Berlin")\n        t0 = _pz_time.time() if jetzt is None else jetzt\n\n        def passt():\n            for t in (t0, t0 + 182 * 86400):\n                if int(_pz_time.localtime(t).tm_gmtoff) != int(_pz_dt.fromtimestamp(t, z).utcoffset().total_seconds()):\n                    return False\n            return True\n        if passt():\n            return "ok"\n        if not setze:\n            return "falsch"\n        _pz_os.environ["TZ"] = "Europe/Berlin"\n        _pz_time.tzset()\n        return "korrigiert" if passt() else "falsch"\n    except Exception:\n        return "unbekannt"\n\n\ndef _pz_antwort(runner=None):\n    """Wie lageUhr /api/zeit, zusaetzlich tz/tz_fix. Serverzeit als letztes, direkt vor dem Serialisieren."""\n    try:\n        st = _lu_status(runner)\n    except Exception:\n        st = _lu_grau("Status nicht lesbar")\n    d = {"ok": True, "sync": st.get("sync"), "label": st.get("label"), "ref": st.get("ref"), "stratum": st.get("stratum"),\n         "offset_us": st.get("offset_us"), "err_us": st.get("err_us"), "leap": st.get("leap"), "why": st.get("why"),\n         "tz": PZ_STATE.get("tz"), "tz_fix": PZ_STATE.get("tz") == "korrigiert"}\n    d["ms"] = int(_pz_time.time() * 1000)\n    try:\n        return _pz_json.dumps(d, separators=(",", ":"))\n    except Exception:\n        return \'{"ok":false,"ms":%d,"sync":"grau","label":"nicht synchron"}\' % int(_pz_time.time() * 1000)\n\n\ndef selftest_pizeit():\n    ids = [r[0] for r in _PZ_REGELN]\n    assert len(ids) == len(set(ids)) and len(ids) >= 30, "Regeln"\n    for rid, alt, neu, bed in _PZ_REGELN:\n        assert alt and alt != neu and "PZ." in neu, rid\n        for r2 in _PZ_REGELN:\n            assert r2[1] not in neu, (rid, r2[0])\n    for p, rs in _PZ_SOLL.items():\n        assert all(r in ids for r in rs), p\n    assert "__PZ_S0__" in _PZ_KERN_JS and "</script" not in _PZ_KERN_JS and "Date.prototype" not in _PZ_KERN_JS and "Date.now=" not in _PZ_KERN_JS.replace(" ", "")\n    for z in ("fetch(\'/api/zeit\'", "Europe/Berlin", "visibilitychange", "PZ.nowS", "PZ.heute", "PZ.heuteDate", "PZ.berlinHms", "lastSun"):\n        assert z in _PZ_KERN_JS, z\n    assert _PZ_LU_JS.count("<script") == 1 and "PZ.on(render)" in _PZ_LU_JS and _PZ_PI_JS.count("<script") == 1\n    k = _pz_kern(1765290000123)\n    assert "var S0=1765290000123;" in k and k.startswith(\'<script id="pz-kern">\')\n    alles = "\\n".join(r[1] for r in _PZ_REGELN)\n    seite = \'<!doctype html><html><head><meta charset="utf-8"><title>x</title></head><body><script>\\n\' + alles + \'\\n</script></body></html>\'\n    b, info = _pz_seite("/funk", seite, 1765290000000)\n    assert info["kern"] == 1 and b.count(\'id="pz-kern"\') == 1 and sorted(info["treffer"]) == sorted(ids), info\n    assert b.index(\'<meta charset="utf-8">\') < b.index(\'id="pz-kern"\') < b.index("<title>"), "Kern nach meta charset, vor allem anderen"\n    for rid, alt, neu, bed in _PZ_REGELN:\n        assert alt not in b and neu in b, rid\n    assert _pz_seite("/funk", b, 1)[0] == b, "idempotent"\n    assert _pz_seite("/x", "<html><body>ohne head</body></html>", 1)[1]["kern"] == 0\n    assert _pz_seite("/x", "<head></head><head></head>", 1)[1]["kern"] == 0\n    assert _pz_seite("/x", None, 1)[0] is None\n    b2, i2 = _pz_seite("/y", "<html><HEAD lang=\'de\'><script>var a=1;</script></HEAD></html>", 5)\n    assert i2["kern"] == 1 and b2.index(\'id="pz-kern"\') < b2.index("var a=1"), "Kern vor erstem Skript"\n    lage = (\'<html><head></head><body><div class="card full">\\n  <div class="clock"><span id="lu-time">--:--:--</span></div>\\n\'\n            \'  <div class="small" id="clock-off" data-src="none" title="t">Zeit-Offset: x</div>\\n  <div class="small" id="clock-off2">y</div>\\n\'\n            \'  <script>(function(){var e=document.getElementById(\\\'clock-off\\\');if(!e)return;})();</script>\\n</div><script id="lu-js"></script></body></html>\')\n    b3, i3 = _pz_seite("/", lage, 1)\n    assert \'id="clock-off"\' not in b3 and \'id="clock-off2"\' not in b3 and "lage_zeitoffset_weg" in i3["extra"] and "getElementById(\'clock-off\')" in b3, "Zeit-Offset-Zeile nur in der Lage-Uhr weg"\n    b3b, _i = _pz_seite("/energie", lage, 1)\n    assert \'id="clock-off"\' in b3b, "andere Seiten behalten clock-off"\n    pi = (\'<html><head></head><body><div data-zi="pi.system" class="card">\\n  <div class="title">\\U0001F5A5 Systemstatus (Prepper-Pi)</div>\\n  <div class="row">\\n    <div>CPU</div>\\n  </div>\\n\'\n          \'  <div class="small"></div>\\n</div>\\n\\n<div data-zi="pi.dienste" class="card">\\n  <div class="title">x</div>\\n</div><script id="staleTsBoot"></script></body></html>\')\n    b4, i4 = _pz_seite("/pi", pi, 1)\n    assert b4.count(\'id="pz-pi"\') == 1 and b4.index(\'id="pz-pi"\') < b4.index(\'data-zi="pi.dienste"\') and b4.index(\'<div class="small"></div>\') < b4.index(\'id="pz-pi"\'), "Zeile /pi im Systemstatus"\n    assert "pi_zeitquelle" in i4["extra"] and i4["voll"] is True\n    assert _pz_seite("/system", pi, 1)[0].count(\'id="pz-pi"\') == 0\n    # Warnungen nur bei voller Seite\n    alt_stat = (dict(_PZ_STAT["seiten"]), set(_PZ_STAT["warn"]), _PZ_STAT["n"])\n    try:\n        import io as _pz_io\n        import contextlib as _pz_cl\n        with _pz_cl.redirect_stdout(_pz_io.StringIO()):\n            _pz_merke("/pi", i4)\n            _pz_merke("/funk", {"kern": 1, "voll": False, "treffer": [], "extra": []})\n        f = _PZ_STAT["seiten"]["/pi"]["fehlt"]\n        assert set(f) == set(_PZ_SOLL.get("/pi", ())), f\n        assert _PZ_STAT["seiten"]["/funk"]["fehlt"] == []\n        j = _pz_status_json()\n        assert j["ok"] is True and "/pi" in j["seiten"]\n    finally:\n        with _PZ_LOCK:\n            _PZ_STAT["seiten"], _PZ_STAT["warn"], _PZ_STAT["n"] = alt_stat\n    assert _pz_tz_pruefen(setze=False) in ("ok", "falsch", "unbekannt")\n    if "_lu_status" in globals():\n        n = {"n": 0}\n\n        def runner():\n            n["n"] += 1\n            return "C0A8B20F,192.168.178.15,2,1765290000.1,0.000000012,0,0,0,0,0,0.000132,0.0001,64.0,Normal\\n"\n        c_alt = dict(_LU_CACHE)\n        try:\n            _LU_CACHE["t"], _LU_CACHE["v"] = None, None\n            jj = _pz_json.loads(_pz_antwort(runner))\n        finally:\n            _LU_CACHE.update(c_alt)\n        assert jj["ok"] is True and jj["sync"] == "gruen" and abs(jj["ms"] / 1000.0 - _pz_time.time()) < 5 and "tz_fix" in jj and n["n"] == 1, jj\n    return "pizeit ok (%d Anker, Kern, Lage-Uhr, /pi-Zeile, tz)" % len(_PZ_REGELN)\n\n\ntry:\n    PZ_STATE["tz"] = _pz_tz_pruefen()\n    if PZ_STATE["tz"] != "ok":\n        print("piZeit: Prozess-Zeitzone war nicht Europe/Berlin -> %s" % PZ_STATE["tz"], flush=True)\n    _pz_st = selftest_pizeit()\n    _pz_lt, _pz_lj = globals().get("_LU_TILE"), globals().get("_LU_JS")\n    if isinstance(_pz_lt, str) and isinstance(_pz_lj, str) and _pz_lt.count(_pz_lj) == 1:\n        _LU_TILE = _pz_lt.replace(_pz_lj, _PZ_LU_JS)\n        PZ_STATE["lu"] = 1\n    if all(n in globals() for n in ("_lu_status", "_lu_grau", "_lu_antwort")):\n        _lu_antwort = _pz_antwort\n        PZ_STATE["antwort"] = 1\n    _pz_app = globals().get("app")\n    if _pz_app is not None:\n        if "pz_api_status" not in _pz_app.view_functions:\n            _pz_app.add_url_rule("/api/pizeit/status", endpoint="pz_api_status", view_func=_pz_api_status, methods=["GET"])\n            PZ_STATE["route"] = 1\n        _pz_fs = _pz_app.after_request_funcs.setdefault(None, [])\n        if not any(getattr(f, "__name__", "") == "_pz_after" for f in _pz_fs):\n            _pz_i = 1 if (_pz_fs and getattr(_pz_fs[0], "__name__", "") == "_snm_after") else 0\n            _pz_fs.insert(_pz_i, _pz_after)      # laeuft nach allen anderen Haken, nur snMask (Index 0) danach\n            PZ_STATE["hook"] = 1\n    print("piZeit aktiv: Haken=%s, Route=%s, Lage-Uhr=%s, /api/zeit=%s, Zeitzone %s; %s" % (PZ_STATE["hook"], PZ_STATE["route"], PZ_STATE["lu"], PZ_STATE["antwort"], PZ_STATE["tz"], _pz_st), flush=True)\nexcept Exception as _pz_e:\n    print("piZeit FEHLER:", _pz_e, flush=True)\n# ===== /piZeit ====='


def _eingefuegt(text):
    return "# ===== piZeit:" in text and "def selftest_pizeit(" in text and "# ===== /piZeit =====" in text


def patch_dashboard(text):
    if _eingefuegt(text) and text.count("def selftest_pizeit(") == 1:
        return text, ["dashboard.py bereits auf pizeit"]
    if text.count(OLD_MARK) != 1:
        raise Stop("STOP %s: Einfuegemarke /lageUhr + __main__ nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(OLD_MARK)))
    neu = text.replace(OLD_MARK, "\n# ===== /lageUhr =====\n\n\n" + PZ_BLOCK + "\n\n\nif __name__ == \"__main__\":\n", 1)
    if not _eingefuegt(neu) or neu.count("# ===== piZeit:") != 1:
        raise Stop("STOP %s: piZeit-Block nicht eindeutig eingefuegt - nichts geaendert" % DASH)
    return neu, ["Zeitkern PZ in jeder HTML-Seite (Pi-Zeit ueber /api/zeit, vorher Seitenstand), 34 Zeitstellen per Anker",
                 "Lage-Uhr nutzt den Kern; /pi Zeile Zeitquelle; Server-Zeitzone Europe/Berlin geprueft; Lage unveraendert"]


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
    """START-Stand von name: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann (nur Tests) PIZEIT_START_DIR."""
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    extra = os.environ.get("PIZEIT_START_DIR")   # nur fuer Tests: Ordner mit dem START-Stand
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
    """Nach dem Neustart: /api/zeit ok und plausibel (+-5 s); Zeitkern genau einmal je Seite; Lage-Uhr auf dem Kern.
    Kernelemente (Fehler -> Rollback): /api/zeit, Kern + neue Lage-Uhr auf /, nie doppelter Kern.
    Sonst nur WARNUNG (Seite bleibt wie vorher). -> (fehler|None, texte)."""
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
                    texte.append("  /api/zeit: ok, Serverzeit weicht %.3f s von der Skriptzeit ab, Quelle %s, Zeitzone %s" % (d, j.get("sync"), j.get("tz")))
                    if j.get("tz") == "korrigiert":
                        texte.append("  Hinweis: Prozess-Zeitzone des Dashboards war nicht Europe/Berlin - im Dienst korrigiert")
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
    fehler, ohne, mit = [], [], 0
    for p in SEITEN:
        n, lu, code = -1, False, "000"
        for i in range(3):
            code, body = hole(p, END_TIMEOUT)
            if code == "200":
                txt = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
                n = txt.count('id="pz-kern"')
                lu = 'id="lu-js"' in txt and "PZ.on(" in txt
                if n == 1 and (p != "/" or lu):
                    break
            if i < 2:
                schlaf(SEITE_PAUSE_S)
        if code != "200":
            texte.append("  Hinweis %s: Antwort %s - Zeitkern nicht pruefbar (Endpruefung zaehlt)" % (p, code))
        elif n > 1:
            fehler.append("%s Zeitkern %dx" % (p, n))
        elif p == "/" and (n != 1 or not lu):
            fehler.append("Lage / ohne Zeitkern/Lage-Uhr")
        elif n != 1:
            ohne.append(p)
        else:
            mit += 1
    texte.append("  Zeitkern: %d von %d Seiten genau einmal" % (mit, len(SEITEN)))
    if ohne:
        texte.append("  WARNUNG ohne Zeitkern (bleiben wie vorher): %s" % ", ".join(ohne))
    if fehler:
        return "Zeitkern: %s" % "; ".join(fehler), texte
    code, body = hole("/api/pizeit/status", END_TIMEOUT)
    j = json_von(body) if code == "200" else {}
    if code == "200" and j.get("ok") is True:
        seiten = j.get("seiten") if isinstance(j.get("seiten"), dict) else {}
        warn = 0
        for p in sorted(seiten):
            s = seiten.get(p) if isinstance(seiten.get(p), dict) else {}
            tr = s.get("treffer") if isinstance(s.get("treffer"), list) else []
            ex = s.get("extra") if isinstance(s.get("extra"), list) else []
            texte.append("  %-16s %2d Stellen umgestellt%s" % (p, len(tr), (" + " + ", ".join(str(x) for x in ex)) if ex else ""))
            for r in (s.get("fehlt") if isinstance(s.get("fehlt"), list) else []):
                warn += 1
                texte.append("  WARNUNG Anker %s auf %s nicht gefunden - Stelle bleibt unveraendert" % (r, p))
        texte.append("  /api/pizeit/status: %d Seiten, %d Anker-Warnungen, Lage-Uhr=%s" % (len(seiten), warn, j.get("lu")))
    else:
        texte.append("  WARNUNG /api/pizeit/status: Antwort %s - Statistik fehlt, Seiten laufen" % code)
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
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur prepper-dashboard neu starten (Lage bleibt; alle Seiten rechnen Zeiten mit der Pi-Zeit)." % was)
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


def _node_lauf(nd, code, tz=None, timeout=30):
    d = tempfile.mkdtemp(prefix="pizeit-js-")
    try:
        fp = os.path.join(d, "t.js")
        with open(fp, "w", encoding="utf-8") as h:
            h.write(code)
        env = dict(os.environ)
        if tz:
            env["TZ"] = tz
        r1 = subprocess.run([nd, "--check", fp], capture_output=True, text=True, timeout=timeout)
        if r1.returncode != 0:
            return "check", (r1.stderr or "")[:200]
        if tz is None:
            return "ok", ""
        r2 = subprocess.run([nd, fp], capture_output=True, text=True, timeout=timeout, env=env)
        return ("ok" if r2.returncode == 0 else "lauf"), ((r2.stdout or "") + (r2.stderr or ""))[:300]
    except Exception as ex:
        return "fehler", type(ex).__name__
    finally:
        shutil.rmtree(d, ignore_errors=True)


_PZ_NODE_TEST = r"""
var window=globalThis;window.fetch=function(){return Promise.reject(new Error('x'));};
var document={hidden:false,addEventListener:function(){}};window.addEventListener=function(){};
__KERN__
var P=window.PZ,f=[];
function ck(c,m){if(!c)f.push(m);}
ck(P&&P.v===1,'PZ');
ck(P.hm(1767225600)==='01:00'&&P.datum(1767225600)==='01.01.2026','Winter');
ck(P.hm(1782864000)==='02:00'&&P.dm(1782864000000)==='01.07.','Sommer');
ck(P.hm(1774745940)==='01:59'&&P.hm(1774746000)==='03:00','Maerz');
ck(P.hm(1792889940)==='02:59'&&P.hm(1792890000)==='02:00','Oktober');
ck(P.wochentag(1798759800)==='Freitag','Wochentag');
ck(Math.abs(P.now()-1796825641000)<5000,'Seitenstand');
ck(P.status().state==='seite','Status seite');
ck(typeof Date.now==='function'&&Date.now.toString().indexOf('native')>0,'Date unberuehrt');
if(f.length){console.log('FEHLER '+f.join(','));process.exit(1);}
console.log('ok');process.exit(0);
"""


def _exec_pz_tests(text):
    import io
    import contextlib
    i = text.find("# ===== piZeit:")
    k = text.find("# ===== /piZeit =====")
    _ck(i > 0 and k > i, "Marker piZeit-Block")
    if not (i > 0 and k > i):
        return {}
    blk = text[i:k]
    tz_alt = os.environ.get("TZ")

    def tz_zurueck():
        try:
            if tz_alt is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = tz_alt
            time.tzset()
        except Exception:
            pass

    loc = {}
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(blk, loc)                # ohne app: kein Haken, keine Route; Block-Selbsttest laeuft beim Import
            msg = loc["selftest_pizeit"]()
    finally:
        tz_zurueck()
    _ck("pizeit ok" in msg, "selftest_pizeit: %s" % msg)
    stt = loc.get("PZ_STATE", {})
    _ck(stt.get("hook") == 0 and stt.get("route") == 0 and stt.get("lu") == 0 and stt.get("antwort") == 0, "ohne app/lageUhr nichts eingehaengt: %s" % stt)
    seite_f = loc["_pz_seite"]
    regeln = loc["_PZ_REGELN"]
    # Seite mit allen Ankern: Kern genau einmal nach meta charset, alle Anker umgestellt, idempotent
    alle = "\n".join(r[1] for r in regeln)
    roh = '<!doctype html><html><head>\n<meta charset="utf-8">\n<title>t</title></head><body><script id="staleTsBoot">\n' + alle + '\n</script></body></html>'
    b1, inf = seite_f("/x", roh, 1796825641000)
    _ck(inf.get("kern") == 1 and b1.count('id="pz-kern"') == 1 and b1.index('id="pz-kern"') > b1.index("charset") and "__PZ_S0__" not in b1 and "var S0=1796825641000;" in b1, "Kern genau einmal, frueh im head")
    _ck(sorted(inf.get("treffer", [])) == sorted(r[0] for r in regeln), "alle Anker umgestellt: %d/%d" % (len(inf.get("treffer", [])), len(regeln)))
    _ck(not any(r[1] in b1 for r in regeln), "keine alte Stelle uebrig")
    _ck(seite_f("/x", b1, 1)[0] == b1, "zweite Umformung aendert nichts")
    _ck(seite_f("/x", "<html><body>" + alle + "</body></html>", 1)[0] == "<html><body>" + alle + "</body></html>", "ohne head unveraendert (keine Ersetzung ohne Kern)")
    zwei = "<html><head></head><head></head>" + alle + "</html>"
    _ck(seite_f("/x", zwei, 1)[0] == zwei, "zwei head: unveraendert")
    _ck(seite_f("/x", None, 1)[0] is None, "kein Text: unveraendert")
    # Lage: Zeit-Offset-Zeile nur mit neuer Lage-Uhr weg; /pi: Zeile Zeitquelle in Systemstatus
    off = '\n  <div class="small" id="clock-off" style="x">Zeit-Offset</div>\n  <div class="small" id="clock-off2"></div>'
    lg = '<html><head></head><body><div class="card"><span id="lu-time"></span>' + off + '\n</div></body></html>'
    bl, il = seite_f("/", lg, 1)
    _ck("clock-off" not in bl and "lage_zeitoffset_weg" in il.get("extra", []), "Lage: alte Zeit-Offset-Zeile weg")
    lg2 = lg.replace('<span id="lu-time"></span>', "")
    _ck("clock-off" in seite_f("/", lg2, 1)[0], "Lage ohne neue Uhr: Zeit-Offset bleibt")
    _ck("clock-off" in seite_f("/funk", lg, 1)[0], "andere Seite: Zeit-Offset bleibt")
    pi = '<html><head></head><body><div class="card">\n  <div class="title">Systemstatus (Prepper-Pi)</div>\n  <div>x</div>\n</div></body></html>'
    bp, ip = seite_f("/pi", pi, 1)
    _ck(bp.count('id="pz-pi"') == 1 and "pi_zeitquelle" in ip.get("extra", []) and bp.index('id="pz-pi"') < bp.index("</div></body>"), "/pi: Zeile Zeitquelle in Systemstatus")
    _ck('id="pz-pi"' not in seite_f("/funk", pi, 1)[0], "nur /pi bekommt Zeile Zeitquelle")
    # Warnung bei fehlendem Anker: einmal je Seite und Anker, nur bei voller Seite
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        loc["_pz_merke"]("/funk", {"kern": 1, "voll": True, "treffer": ["stale_ageof"], "extra": []})
        loc["_pz_merke"]("/funk", {"kern": 1, "voll": True, "treffer": ["stale_ageof"], "extra": []})
        loc["_pz_merke"]("/adsb", {"kern": 1, "voll": False, "treffer": [], "extra": []})
    w = buf.getvalue()
    _ck(w.count("WARNUNG: Anker hm_p2 auf /funk") == 1 and "/adsb" not in w, "Anker-Warnung einmalig")
    js_ = loc["_pz_status_json"]()
    _ck(js_.get("ok") is True and "/funk" in js_.get("seiten", {}) and "hm_p2" in js_["seiten"]["/funk"]["fehlt"], "Status-Statistik")
    # Zeitzone und /api/zeit-Antwort
    try:
        _ck(loc["_pz_tz_pruefen"](setze=False) in ("ok", "falsch", "unbekannt"), "Zeitzonen-Pruefung")
    finally:
        tz_zurueck()
    loc["_lu_status"] = lambda r=None: {"sync": "gruen", "label": "GPS", "err_us": 5}
    loc["_lu_grau"] = lambda w=None: {"sync": "grau", "label": "nicht synchron"}
    a = json.loads(loc["_pz_antwort"]())
    _ck(a.get("ok") is True and a.get("sync") == "gruen" and "tz" in a and abs(a.get("ms", 0) / 1000.0 - time.time()) < 5 and list(a)[-1] == "ms", "/api/zeit-Antwort mit tz, ms zuletzt")
    def _kaputt(r=None):
        raise RuntimeError("x")
    loc["_lu_status"] = _kaputt
    a2 = json.loads(loc["_pz_antwort"]())
    _ck(a2.get("ok") is True and a2.get("sync") == "grau", "/api/zeit-Antwort bei Fehler grau")
    # JS: node --check, Kern-Funktionstest in mehreren Zeitzonen
    nd = shutil.which("node")
    if nd:
        kern = loc["_PZ_KERN_JS"].replace("__PZ_S0__", "1796825641000")
        for name, js in (("Kern", kern), ("Lage-Uhr", loc["_PZ_LU_JS"]), ("/pi-Zeile", loc["_PZ_PI_JS"])):
            if js.startswith("<script"):
                js = js[js.index(">") + 1:js.rindex("</script>")]
            st, out = _node_lauf(nd, js)
            _ck(st == "ok", "node --check %s: %s" % (name, out))
        for tz in ("Atlantic/Cape_Verde", "Europe/Berlin", "Asia/Tokyo", "America/New_York"):
            st, out = _node_lauf(nd, _PZ_NODE_TEST.replace("__KERN__", kern), tz=tz)
            _ck(st == "ok" and "ok" in out, "Kern-Test %s: %s" % (tz, out.strip()[:160]))
    else:
        print("selftest: node fehlt - JS-Pruefung uebersprungen (Hinweis)", flush=True)
    # Lage-Uhr-Uebernahme mit lageUhr-Namen (Stubs)
    loc3 = {"_LU_JS": '<script id="lu-js">alt</script>', "_LU_TILE": 'A<script id="lu-js">alt</script>B',
            "_lu_status": lambda r=None: ({"sync": "gruen"} if (r is not None and r()) else {"sync": "grau"}), "_lu_grau": lambda w=None: {},
            "_lu_antwort": lambda r=None: "alt", "_LU_CACHE": {"t": None, "v": None}}
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(blk, loc3)
    finally:
        tz_zurueck()
    _ck(loc3["_LU_TILE"] == "A" + loc3["_PZ_LU_JS"] + "B" and loc3["_lu_antwort"] is loc3["_pz_antwort"] and loc3["PZ_STATE"].get("lu") == 1 and loc3["PZ_STATE"].get("antwort") == 1, "Lage-Uhr nutzt Kern, /api/zeit mit tz")
    try:
        import flask
    except Exception:
        flask = None
    if flask is None:
        print("selftest: Flask fehlt - Haken-Test uebersprungen (Hinweis)", flush=True)
        return loc
    app = flask.Flask("pizeit_test")

    @app.after_request
    def _snm_after(resp):
        return resp

    @app.route("/x")
    def _pz_t_x():
        return flask.Response(roh, mimetype="text/html")

    @app.route("/j")
    def _pz_t_j():
        return flask.Response('{"a":"<head>"}', mimetype="application/json")

    loc2 = {"app": app}
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(blk, loc2)
    finally:
        tz_zurueck()
    fs = app.after_request_funcs.get(None, [])
    _ck(loc2["PZ_STATE"].get("hook") == 1 and loc2["PZ_STATE"].get("route") == 1, "mit app: Haken und Route")
    _ck(len(fs) == 2 and fs[0].__name__ == "_snm_after" and fs[1].__name__ == "_pz_after", "Haken laeuft vor snMask, nach allen anderen")
    cl = app.test_client()
    bx = cl.get("/x").get_data(as_text=True)
    _ck(bx.count('id="pz-kern"') == 1 and not any(r[1] in bx for r in regeln), "Seite ueber Haken umgeformt")
    _ck(cl.get("/j").get_data(as_text=True) == '{"a":"<head>"}', "JSON unveraendert")
    rs = cl.get("/api/pizeit/status")
    js2 = rs.get_json(silent=True) or {}
    _ck(rs.status_code == 200 and js2.get("ok") is True and "/x" in js2.get("seiten", {}), "/api/pizeit/status")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            exec(blk, loc2)
    finally:
        tz_zurueck()
    fs = app.after_request_funcs.get(None, [])
    _ck(sum(1 for f in fs if f.__name__ == "_pz_after") == 1 and loc2["PZ_STATE"].get("hook") == 0, "zweiter Import: kein zweiter Haken")
    return loc


def _kopf(extra=""):
    return '<html><head><meta charset="utf-8"><script id="pz-kern">1</script>' + extra + '</head><body>x</body></html>'


ALT_SEITE = b'<html><head><meta charset="utf-8"></head><body><span id="lu-time"></span></body></html>'
NEU_LAGE = _kopf('<script id="lu-js">PZ.on(render)</script>').encode("utf-8")
NEU_SEITE = _kopf().encode("utf-8")


def _fake_live(tmp, pages="200"):
    """Live-Pfad mit Fake-RUN/HOLE, ganz stumm. pages: '200', '500' (Startseiten 5xx), 'zeit' (/api/zeit mit falscher Zeit),
    '404' (/api/zeit fehlt), 'kern' (Lage / ohne Kern -> Rollback), 'doppelt' (/funk mit 2 Kernen -> Rollback),
    'warn' (/medizin ohne Kern, /api/pizeit/status fehlt, Anker fehlt: nur Warnung)."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"pid": "100", "ts": "T100", "fail": pages == "500", "mode": pages, "zeit": pages == "zeit", "n404": pages == "404", "n_restart": 0, "out": ""}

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
        neu = state["n_restart"] >= 1
        m = state["mode"]
        if state["fail"] and neu and pfad in ("/", "/funk"):
            return "500", b"err"
        if pfad == STATUS_API:
            return "200", b'{"loading": false}'
        if pfad == "/api/lage_grund":
            return "200", b'{"lage": "ruhig", "jetzt": {"text": "ok"}}'
        if pfad == "/api/zeit":
            if not neu or state["n404"]:
                return "404", b"nf"
            ms = int(jetzt() * 1000) + (3600 * 1000 if state["zeit"] else 0)
            return "200", json.dumps({"ok": True, "ms": ms, "sync": "gruen", "label": "x", "tz": "ok"}).encode("utf-8")
        if pfad == "/api/pizeit/status":
            if not neu or m == "warn":
                return "404", b"nf"
            return "200", json.dumps({"ok": True, "lu": 1, "seiten": {"/": {"treffer": ["lage_ageof"], "extra": ["lage_zeitoffset_weg"], "fehlt": []}}}).encode("utf-8")
        if pfad in SEITEN:
            if not neu:
                return "200", ALT_SEITE
            if pfad == "/":
                return "200", (ALT_SEITE if m == "kern" else NEU_LAGE)
            if pfad == "/funk" and m == "doppelt":
                return "200", _kopf('<script id="pz-kern">2</script>').encode("utf-8")
            if pfad == "/medizin" and m == "warn":
                return "200", ALT_SEITE
            return "200", NEU_SEITE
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
    tmp = tempfile.mkdtemp(prefix="apply-pizeit-")
    try:
        # START-Quellen: Datei, name.bak-* im Root (jede Kennung), nur fuer Tests PIZEIT_START_DIR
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
            roh = neu[DASH].replace(PZ_BLOCK + "\n\n\n", "", 1)
            _ck((sha256(roh.encode("utf-8")), len(roh.encode("utf-8"))) == START[DASH], "ohne piZeit-Block genau START")
            _exec_pz_tests(neu[DASH])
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
            _ck(any(os.path.basename(x).startswith(DASH + ".bak-pizeit-") for x in os.listdir(tmp)), "Live Backup angelegt")
            _ck("/api/zeit: ok" in st.get("out", "") and "Zeitkern: %d von %d Seiten" % (len(SEITEN), len(SEITEN)) in st.get("out", "") and "WARNUNG" not in st.get("out", ""), "Live Ausgabe /api/zeit ok, Kern ueberall: %s" % st.get("out", "")[-300:])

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

            # Live-Pfad 6: erster Lauf, eine Seite ohne Kern, Statistik fehlt -> nur Warnung, kein Rollback
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
            rc6, calls6, st6, err6 = _fake_live(tmp, pages="warn")
            _ck(rc6 == 0 and err6 is None and "WARNUNG ohne Zeitkern" in st6.get("out", "") and "WARNUNG /api/pizeit/status" in st6.get("out", ""), "Live Warnfall: nur Warnung (rc=%s err=%s)" % (rc6, err6))
            got6 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got6), len(got6)) == ENDE[DASH], "Warnfall: kein Rollback, ENDE bleibt")

            # Live-Pfad 7/8: Lage ohne Kern bzw. Kern doppelt -> Rollback
            for modus in ("kern", "doppelt"):
                shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
                rc7, calls7, st7, err7 = _fake_live(tmp, pages=modus)
                _ck(rc7 == 2 and err7 is not None and "Rollback" in str(err7) and "Zeitkern" in str(err7), "Live %s loest Rollback aus: %s" % (modus, err7))
                got7 = open(os.path.join(tmp, DASH), "rb").read()
                _ck((sha256(got7), len(got7)) == START[DASH], "Rollback %s stellt START wieder her" % modus)
                _ck(sum(1 for c in calls7 if "restart" in c) == 2, "Rollback %s: zweiter Neustart" % modus)
        # Backup-Helfer
        f = os.path.join(tmp, "t.txt")
        open(f, "w").write("a")
        b1 = sichern(f)
        _ck(os.path.isfile(b1) and "bak-pizeit-" in b1, "Backup")
        schreibe(f, "b")
        _ck(open(f).read() == "b", "atomar schreiben")
        # start_kopien findet bak im Root
        bak_root = tempfile.mkdtemp(prefix="pizeit-bakroot-")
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
    if os.environ.get("PIZEIT_NOVENV") or os.environ.get("PIZEIT_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["PIZEIT_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-pizeit.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
