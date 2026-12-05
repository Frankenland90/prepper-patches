#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-qrmweg: /umwelt - Kachel 'STOERSENDER / QRM' entfernt, eigene Kachel 'DACH-GPS' an gleicher Stelle (Frank, 05.12.2026).

Frank: 'QRM-Kachel ganz entfernen, GPS-Zeilen woanders behalten'. Die QRM-Messung ist seit der Funk-Bereinigung
absichtlich aus (noise_enable=false); die Kachel zeigte 21 Tage alte Baender und eine gruene Ampel (vom Dach-GPS
hochgestuft) neben der roten Zeile 'QRM steht'.

Nur dashboard.py, nur Anzeige: das Anzeige-Skript der Umwelt-Kacheln (_SDRN_JS) bekommt
 - Kachel Dach-GPS (GPS- und GLONASS-Zeile, Live-gpsd vom Dach, Verlauf 24 h / 14 Tage, Lernzustand grau blinkend,
   eigene Ampel nur aus GPS/GLONASS, Verlauf und Erklaerung einklappbar, Zustand im Browser gemerkt),
 - keine Stoersender-/QRM-Kachel mehr (keine Baender 2 m/UKW/DAB/PMR/868, keine Zeile 'QRM steht'),
 - Gewitter-Kachel unveraendert (gleiche Messung, bleibt wie sie ist).
Der Ereignislog der Kachel Dach-GPS zeigt die Dach-GPS-Ereignisse (neuer Schluessel gps in /api/sdr/evlog).
APIs bleiben (/api/sdr/noise, /api/sdr/status, /api/sdr/evlog nur mit einem Zusatzschluessel). Lage, /funk, /pi und
alle anderen Seiten, prepper_sdr.py und alle Daten unveraendert.

Guards auf den Pi-Stand nach calchip, Backup, atomar, Auto-Rollback (Seiten 5xx, Lage veraendert, Traceback, /umwelt
ohne Kachel Dach-GPS oder noch mit 'QRM steht'). Neustart nur prepper-dashboard, dann /api/sysboot/status
loading=false (max 240 s). Keine Zeitsperre. Keine USB-Resets. Keine Seriennummern in Ausgaben.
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

KENNUNG = "qrmweg"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("QRMWEG_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("QRMWEG_BOOT_MAX") or 240)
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
    DASH: ("e7eb80b438ca4a81c16d3a2876bf125979a1b38dc106c71bfdc265f6f065cfb7", 1491088),
}
ENDE = {
    DASH: ("fd691d26157081a87135239c7a27e333b45539f81ff01b8e7da17fd646b36e2e", 1507089),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/karte", "/mesh"]
APIS = ["/api/sdr/status", "/api/sdr/ui", "/api/lage_grund", "/api/zusatzinfo/status", "/api/sdr/noise", "/api/sdr/evlog"]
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


def sn_paare():
    out = []
    for raw, neu in _SN_PAAR:
        alt = base64.b64decode(raw).decode("ascii")
        merke_geheim(alt, neu)
        out.append((alt, neu))
    return out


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

OLD_MARK = "\n# ===== /calChip =====\n\nif __name__ == \"__main__\":\n"

QW_BLOCK = '# ===== qrmWeg: /umwelt - Kachel Stoersender/QRM entfernt, eigene Kachel Dach-GPS (nur GPS/GLONASS, Live-gpsd), Gewitter unveraendert; nur Anzeige, APIs und Lage unveraendert =====\n_QW_JS = r"""<script id="sdrn-js">\n(function(){var D;try{D=JSON.parse(document.getElementById(\'sdrnData\').textContent);}catch(e){return;}\nvar COL={gruen:\'#22c55e\',gelb:\'#eab308\',rot:\'#ef4444\',grau:\'#64748b\',trend:\'#f97316\'};\nfunction el(t,c,x){var e=document.createElement(t);if(c)e.className=c;if(x!==undefined&&x!==null)e.textContent=x;return e;}\nfunction d2(x){return x<10?\'0\'+x:\'\'+x;}function hm(t){var d=new Date(t*1000);return d2(d.getHours())+\':\'+d2(d.getMinutes());}\nfunction dm(t){var d=new Date(t*1000);return d2(d.getDate())+\'.\'+d2(d.getMonth()+1)+\'. \'+hm(t);}\nfunction nf(v,k){return (v===null||v===undefined)?\'–\':(k&&v>0?\'+\':\'\')+String(Math.round(v*10)/10).replace(\'.\',\',\');}\nvar SVG=\'http://www.w3.org/2000/svg\';/* umweltFlach */function ufNow(){return (typeof D.now===\'number\')?D.now:Math.floor(Date.now()/1000);}\nfunction ufAge(t){var s=Math.max(0,ufNow()-t);return s>=86400?Math.floor(s/86400)+\' d\':(s>=3600?Math.floor(s/3600)+\' h\':Math.max(1,Math.floor(s/60))+\' min\');}\nfunction ufStale(){var N=D.noise||{};if(N.run&&typeof N.run.stale===\'boolean\')return N.run.stale;return !N.t||(ufNow()-N.t)>UF_F*(D.iv||900);}\nfunction ufNo(k){if(k!==\'snr\'&&ufStale()){var N=D.noise||{},U={skip:(N.run||{}).why||(D.uf||{}).skip};return \'keine Kurve – \'+(N.t?\'letzte Messung vor \'+ufAge(N.t):\'noch keine Messung\')+\' (Messung läuft nicht\'+(U.skip?\': \'+U.skip:\'\')+\')\';}return \'noch zu wenig Messwerte für eine Kurve\';}\nfunction ufInfo(L){var d=el(\'details\',\'uf-i\');d.appendChild(el(\'summary\',\'\',\'ⓘ Erklärung\'));L.forEach(function(t){d.appendChild(el(\'div\',\'small\',t));});return d;}\nvar UF_F=3;\nfunction chart(box,pts,key,col,base){box.textContent=\'\';var W=320,H=90;var s=document.createElementNS(SVG,\'svg\');s.setAttribute(\'viewBox\',\'0 0 \'+W+\' \'+H);s.style.width=\'100%\';s.style.height=\'90px\';\nvar v=pts.filter(function(p){return typeof p[key]===\'number\';});if(v.length<2){box.appendChild(el(\'div\',\'small\',ufNo(key)));return;}\nvar x0=v[0].ts,x1=v[v.length-1].ts,ys=v.map(function(p){return p[key];});if(typeof base===\'number\')ys.push(base);var lo=Math.min.apply(null,ys),hi=Math.max.apply(null,ys);if(hi-lo<1){hi+=0.5;lo-=0.5;}\nfunction X(t){return 4+(W-8)*(t-x0)/Math.max(1,x1-x0);}function Y(y){return H-12-(H-22)*(y-lo)/(hi-lo);}\nif(typeof base===\'number\'){var b=document.createElementNS(SVG,\'line\');b.setAttribute(\'x1\',4);b.setAttribute(\'x2\',W-4);b.setAttribute(\'y1\',Y(base));b.setAttribute(\'y2\',Y(base));b.setAttribute(\'stroke\',\'#64748b\');b.setAttribute(\'stroke-dasharray\',\'4 3\');s.appendChild(b);}\nvar d=\'\';v.forEach(function(p,i){d+=(i?\'L\':\'M\')+X(p.ts).toFixed(1)+\' \'+Y(p[key]).toFixed(1);});var pa=document.createElementNS(SVG,\'path\');pa.setAttribute(\'d\',d);pa.setAttribute(\'fill\',\'none\');pa.setAttribute(\'stroke\',col);pa.setAttribute(\'stroke-width\',\'2\');s.appendChild(pa);\n[[lo,H-2],[hi,10]].forEach(function(q){var t=document.createElementNS(SVG,\'text\');t.setAttribute(\'x\',W-4);t.setAttribute(\'y\',q[1]);t.setAttribute(\'fill\',\'#64748b\');t.setAttribute(\'font-size\',\'9\');t.setAttribute(\'text-anchor\',\'end\');t.textContent=nf(q[0]);s.appendChild(t);});\nvar t0=document.createElementNS(SVG,\'text\');t0.setAttribute(\'x\',4);t0.setAttribute(\'y\',H-2);t0.setAttribute(\'fill\',\'#64748b\');t0.setAttribute(\'font-size\',\'9\');t0.textContent=dm(x0);s.appendChild(t0);box.appendChild(s);}\nfunction toggle(card,cb){var w=el(\'div\');w.style.margin=\'4px 0\';var on=\'d\';[[\'d\',\'24 h\'],[\'w\',\'14 Tage\']].forEach(function(o){var b=el(\'button\',\'sdrn-btn\'+(o[0]===on?\' on\':\'\'),o[1]);b.type=\'button\';b.onclick=function(){on=o[0];[].forEach.call(w.children,function(x){x.className=\'sdrn-btn\';});b.className=\'sdrn-btn on\';cb(on);};w.appendChild(b);});card.appendChild(w);return function(){return on;};}\n/* qrmWeg */\nvar GOPEN=null;\nfunction gopen(){if(GOPEN===null){GOPEN=false;try{GOPEN=window.localStorage.getItem(\'sdrnGpsOpen\')===\'1\';}catch(e){}}return GOPEN;}\nfunction render(){var N=D.noise||{},H=D.hist||{};var host=document.getElementById(\'sdrnHost\');if(!host)return;host.textContent=\'\';\n/* Dach-GPS */\nvar G=D.gps||{};var SY=G.sys||{};var sel=\'dachgps\';var box=el(\'div\');var rows=el(\'div\');rows.style.margin=\'6px 0\';var gq=function(){return \'d\';};\nfunction fx(m){return m>=3?\'3D\':(m===2?\'2D\':\'kein Fix\');}\nfunction drawQ(){var k0=sel===\'dachglo\'?\'R\':\'G\',S0=SY[k0]||{};var pts=((D.ghist_s||{})[k0]||{})[gq()]||[];if(!pts.length&&k0===\'G\')pts=((D.ghist||{})[gq()])||[];chart(box,pts,\'snr\',k0===\'G\'?\'#93c5fd\':\'#c4b5fd\',S0.b_snr);}\nfunction grow(id,nm,col,blink,txt,tip){var x=el(\'div\',\'sdrn-row\'+(sel===id?\' sel\':\'\'));var dd=el(\'span\',\'dot\'+(blink?\' blink\':\'\'));dd.style.background=col;x.appendChild(dd);x.appendChild(el(\'span\',\'nm\',nm));x.appendChild(el(\'span\',\'tx\',txt));x.title=tip;\nx.onclick=function(){sel=id;[].forEach.call(rows.children,function(y){y.classList.remove(\'sel\');});x.classList.add(\'sel\');drawQ();};return x;}\nvar bad=(G.lvl===\'gelb\'||G.lvl===\'rot\');\nfunction srow(k){var P=SY[k]||null,E=G[k]||null,head=(k===\'G\'?\'GPS\':\'GLONASS\');\nif(G.ok===false){return [COL.grau,false,(k===\'G\'?\'Dach-GPS nicht erreichbar\'+(G.since?\' seit \'+dm(G.since):\'\')+(typeof G.snr===\'number\'?\' · zuletzt \'+nf(G.snr)+\' dB-Hz, \'+G.used+\'/\'+G.seen+\' Sat (\'+dm(G.last_t)+\')\':\'\'):head+\': –\')];}\nif(!G.ok){return [COL.grau,false,head+\': \'+(G.why||\'noch keine Abfrage\')];}\nif(!P||P.state===\'keine Daten\'||(!P.now_n&&P.state!==\'bewertet\')){return [COL.grau,false,head+\': keine Satelliten/Daten\'+(P&&P.samples?\' (jetzt keine, \'+P.samples+\' Proben gespeichert)\':\'\')];}\nvar cur=head+\' \'+nf(P.now_ss)+\' dB-Hz · \'+P.now_n+\' Sat\'+(k===\'G\'?\' · \'+fx(G.mode)+(typeof G.hdop===\'number\'?\' · HDOP \'+nf(G.hdop):\'\'):\'\');\nif(P.state===\'lernt\'){return [COL.grau,true,cur+\' · lernt · \'+P.ref+\' Proben / ~\'+nf(P.eta_h)+\' h\'];}\nvar t=cur+(E&&typeof E.drop===\'number\'?\' · \'+nf(-E.drop,1)+\' dB\':\'\');\nvar hit=(k===\'G\')?bad&&G.cls!==\'GLONASS\':bad&&(G.cls===\'breitbandig\'||G.cls===\'GLONASS\');\nif(hit&&E&&typeof E.yel===\'number\')t+=\' · Schwelle -\'+nf(E.yel)+\'/-\'+nf(E.red)+\' dB\';\nif(k===\'G\'&&G.why&&G.why!==\'normal\')t+=\' · \'+G.why;if(k===\'R\'&&hit&&G.cls)t+=\' · \'+G.cls;\nreturn [hit?(COL[G.lvl]||COL.grau):COL.gruen,false,t];}\nvar tip=\'gpsd \'+(G.host||\'\')+\' (Dachantenne): Signalstärke je System und Höhenband (10–30°, 30–60°, >60°) gegen 7-Tage-Grundlinie; Dach gesamt \'+nf(G.snr)+\' dB-Hz, \'+(G.used||0)+\'/\'+(G.seen||0)+\' Sat. Grau blinkend = lernt noch (Bewertung ab 36 Proben über 12 h). Beide Systeme schwächer = breitbandig, nur GPS = L1-schmalbandig.\';\nif(G.src){var c=el(\'div\',\'sdrn-card card\');c.id=\'sdrnGps\';c.appendChild(el(\'div\',\'title\',\'🛰 Dach-GPS\'));\nvar lv,bt;\nif(G.ok===false){lv=\'grau\';bt=\'grau – Dach-GPS nicht erreichbar\'+(G.since?\' seit \'+dm(G.since):\'\');}\nelse if(!G.ok){lv=\'grau\';bt=\'grau – \'+(G.why||\'noch keine Abfrage\');}\nelse if(G.lvl===\'rot\'){lv=\'rot\';bt=\'rot – Signal stark gestört\';}\nelse if(G.lvl===\'gelb\'){lv=\'gelb\';bt=\'gelb – Signal schwächer\';}\nelse if(G.lvl===\'gruen\'){lv=\'gruen\';bt=\'grün – normal\';}\nelse{lv=\'grau\';bt=G.learning?\'grau – lernt Grundlinie (12–24 h)\':\'grau – \'+(G.why||\'keine Bewertung\');}\nvar big=el(\'div\',\'sdrn-big\',\'● \'+bt);big.style.color=COL[lv]||COL.grau;c.appendChild(big);\nvar a1=srow(\'G\'),a2=srow(\'R\');rows.appendChild(grow(\'dachgps\',\'GPS\',a1[0],a1[1],a1[2],tip));rows.appendChild(grow(\'dachglo\',\'GLO\',a2[0],a2[1],a2[2],tip));c.appendChild(rows);\nvar det=el(\'details\',\'uf-i\');det.id=\'sdrnGpsX\';det.appendChild(el(\'summary\',\'\',\'Verlauf · Erklärung\'));det.open=gopen();\ndet.addEventListener(\'toggle\',function(){GOPEN=det.open;try{window.localStorage.setItem(\'sdrnGpsOpen\',GOPEN?\'1\':\'0\');}catch(e){}});\ngq=toggle(det,drawQ);det.appendChild(box);drawQ();\ndet.appendChild(el(\'div\',\'small\',\'Kurve: mittlere Signalstärke (dB-Hz) des gewählten Systems, gestrichelt = Grundlinie (7 Tage). Zeile antippen wechselt GPS/GLONASS.\'));\ndet.appendChild(el(\'div\',\'small\',tip));c.appendChild(det);host.appendChild(c);}\n/* Gewitter */\nvar th=N.thunder||{};var g=el(\'div\',\'sdrn-card card\');g.id=\'sdrnThunder\';var tl=th.lvl||\'grau\';var UFR=(tl!==\'gelb\'&&tl!==\'rot\');var gH=g,gs=null;if(UFR){var gd=el(\'details\',\'uf-more\');gd.id=\'sdrnThunderX\';gs=el(\'summary\',\'uf-sum\');gs.appendChild(el(\'span\',\'uf-st\',\'⚡ Gewitter \'));gd.appendChild(gs);g.appendChild(gd);g=gd;}else{g.appendChild(el(\'div\',\'title\',\'⚡ Gewitter-Hinweis\'));}\nvar b2=el(\'div\',\'sdrn-big\',\'● \'+({gruen:\'grün – ruhig\',gelb:\'gelb – mehr Impulse als üblich\',rot:\'rot – stark impulsiv, steigend\',grau:\'nicht messbar\'}[tl]||tl));b2.style.color=COL[tl]||COL.grau;if(UFR){b2.className=\'uf-st2\';if(typeof th.bb_pm===\'number\')b2.textContent+=\' · \'+nf(th.bb_pm)+\'/min\';gs.appendChild(b2);}else{g.appendChild(b2);g.appendChild(el(\'div\',\'small\',"Grober Hinweis – keine Blitzortung, keine Unwetterwarnung."));}\ng.appendChild(el(\'div\',\'small\',(typeof th.bb_pm===\'number\'?\'Breitbandige Impulse \'+nf(th.bb_pm)+\'/min\'+(typeof th.base===\'number\'?\' (üblich \'+nf(th.base)+\'/min, \'+(th.src||\'\')+\')\':\'\')+((tl===\'gelb\'||tl===\'rot\')&&typeof th.yel===\'number\'?\' · Schwelle \'+nf(th.yel)+\'/\'+nf(th.red)+\' pro min\':\'\')+\' auf \'+(th.band===\'hf10\'?\'KW 10 MHz\':\'MW\')+\' · \':\'\')+(th.why||\'\')+\'.\'));\nvar box2=el(\'div\');function drawT(){chart(box2,(H.impulse||{})[gt()]||[],\'bb_pm\',COL[tl]||\'#93c5fd\',null);}var gt=toggle(g,drawT);g.appendChild(box2);drawT();\ng.appendChild(ufInfo(["Nur ein Hinweis: Blitze erzeugen kurze breitbandige Knackse (Sferics) auf Mittel-/Kurzwelle, aber auch Weidezäune, Zündanlagen und Schaltnetzteile. Braucht Direktabtastung (NESDR SMArt v5) und eine Draht-/KW-Antenne; keine Entfernungs- oder Blitzortung, keine Unwetterwarnung."]));host.appendChild(gH);}\nrender();var ufT=Date.now();function ufPoll(){if(document.hidden)return;ufT=Date.now();fetch(\'/api/sdr/noise?evl=1\',{credentials:\'same-origin\',cache:\'no-store\'}).then(function(r){return r.json();}).then(function(x){var ev=x.evl||null;delete x.evl;D=x;render();if(window.ufEvl)window.ufEvl(ev);}).catch(function(){});}\nsetInterval(ufPoll,120000);document.addEventListener(\'visibilitychange\',function(){if(!document.hidden&&Date.now()-ufT>=120000)ufPoll();});})();\n</script>"""\n_QW_EVL_ALT = "[[\'sdrnQrm\',\'evl-qrm\',\'qrm\',\'Ereignisse\'],[\'sdrnThunder\',\'evl-th\',\'th\',\'Ereignisse\']]"\n_QW_EVL_NEU = "[[\'sdrnGps\',\'evl-gps\',\'gps\',\'Ereignisse\'],[\'sdrnThunder\',\'evl-th\',\'th\',\'Ereignisse\']]"\n_QW_GPS_ROH = ("gps|floor", "gps|car", "gps|trend")   # Stick-L1-Band (Messung), nicht Dach-GPS\n\n\ndef _qw_gps_events(d, limit=10):\n    """Dach-GPS-Ereignisse (Schluessel gps|<Art>) aus sdr_events.json, neueste zuerst; Stick-L1-Messereignisse zaehlen nicht. Wirft nicht."""\n    out = []\n    try:\n        if not isinstance(d, dict):\n            return out\n        ev = []\n        for quelle, an in (("open", True), ("pend", False)):\n            for kk, e in list((d.get(quelle) or {}).items()):\n                if isinstance(e, dict):\n                    ev.append((str(kk), dict(e, on=an)))\n        ev += [("", dict(e, on=False)) for e in (d.get("last") or []) if isinstance(e, dict)]\n        for kk, e in ev:\n            k = str(e.get("key") or kk)\n            st = e.get("start")\n            if k.startswith("gps|") and k not in _QW_GPS_ROH and isinstance(st, (int, float)) and not isinstance(st, bool):\n                out.append(e)\n        out.sort(key=lambda e: -e["start"])\n    except Exception as ex:\n        print("qrmWeg Ereignisse:", ex, flush=True)\n    return out[:limit]\n\n\ndef _qw_apply():\n    """Stoersender-Kachel durch Dach-GPS ersetzen (nur das Anzeige-Skript): 0 = alter Stand bleibt, 1 = nur Kachel, 2 = Kachel + Ereignisse, 3 = schon umgebaut. Wirft nicht."""\n    global _SDRN_JS, _EVL_JS\n    try:\n        js = _SDRN_JS\n        if "c.id=\'sdrnGps\'" in js:\n            return 3\n        if not all(x in js for x in ("c.id=\'sdrnQrm\'", "g.id=\'sdrnThunder\'", "function render()", "D.ghist_s")):\n            return 0\n        _SDRN_JS = _QW_JS\n        n = 1\n        ev = _EVL_JS\n        if ev.count(_QW_EVL_ALT) == 1:\n            _EVL_JS = ev.replace(_QW_EVL_ALT, _QW_EVL_NEU, 1)\n            n += 1\n        return n\n    except Exception as ex:\n        print("qrmWeg Anwendung:", ex, flush=True)\n        return 0\n\n\nif "_evl_view" in globals():\n    _qw_orig_evl_view = _evl_view\n\n    def _evl_view():\n        """Wie bisher; zusaetzlich Schluessel gps (letzte 10 Dach-GPS-Ereignisse) fuer die Kachel Dach-GPS."""\n        d = _qw_orig_evl_view()\n        try:\n            if isinstance(d, dict):\n                d = dict(d)\n                d["gps"] = _qw_gps_events(_sdr_load("sdr_events.json", {}) or {})\n        except Exception as ex:\n            print("qrmWeg evl:", ex, flush=True)\n        return d\n\n\ndef selftest_qrmweg():\n    js = _QW_JS\n    assert js.startswith(\'<script id="sdrn-js">\') and js.rstrip().endswith("</script>"), "Skript-Rahmen"\n    for m in ("c.id=\'sdrnGps\'", "g.id=\'sdrnThunder\'", "D.ghist_s", "sdrnGpsOpen", "Dach-GPS", "/api/sdr/noise?evl=1"):\n        assert js.count(m) >= 1, "fehlt: %s" % m\n    for m in ("sdrnQrm", "QRM steht", "Störsender", "Messung alle", "qrmRun"):\n        assert m not in js, "darf nicht mehr vorkommen: %s" % m\n    assert js.count("function render()") == 1 and js.count("setInterval(ufPoll,") == 1\n    assert "sdrnGps" in _QW_EVL_NEU and "sdrnQrm" not in _QW_EVL_NEU\n    now = 1800000000\n    d = {"open": {"gps|L1": {"key": "gps|L1", "start": now - 100, "band": "GPS", "kind": "L1", "grp": "qrm", "lvl": "gelb"}},\n         "pend": {"gps|Signal/Fix": {"start": now - 500, "end": now - 400, "band": "GPS", "kind": "Signal/Fix", "grp": "qrm", "lvl": "gelb"}},\n         "last": [{"key": "gps|GLONASS", "start": now - 9000, "end": now - 8000, "band": "GLO", "kind": "GLONASS", "grp": "qrm"},\n                  {"key": "gps|floor", "start": now - 50, "band": "GPS", "kind": "Rauschboden", "grp": "qrm"},\n                  {"key": "n2m|floor", "start": now - 40, "band": "2 m", "kind": "Rauschboden", "grp": "qrm"},\n                  {"key": "thunder", "start": now - 30, "band": "MW", "kind": "Gewitter", "grp": "thunder"},\n                  {"key": "gps|X", "start": "x"}]}\n    g = _qw_gps_events(d)\n    assert [e.get("kind") for e in g] == ["L1", "Signal/Fix", "GLONASS"], g\n    assert g[0]["on"] is True and g[1]["on"] is False\n    assert _qw_gps_events(None) == [] and _qw_gps_events({"last": "x", "open": None}) == []\n    assert len(_qw_gps_events({"last": [{"key": "gps|L1", "start": now - i} for i in range(30)]}, 10)) == 10\n    fake = "c.id=\'sdrnQrm\';g.id=\'sdrnThunder\';function render(){}D.ghist_s"\n    evl = "var x=" + _QW_EVL_ALT + ".forEach(function(a){});"\n    sv = (globals().get("_SDRN_JS"), globals().get("_EVL_JS"))\n    try:\n        globals()["_SDRN_JS"], globals()["_EVL_JS"] = fake, evl\n        assert _qw_apply() == 2 and globals()["_SDRN_JS"] == js and _QW_EVL_NEU in globals()["_EVL_JS"] and _QW_EVL_ALT not in globals()["_EVL_JS"]\n        assert _qw_apply() == 3 and globals()["_SDRN_JS"] == js\n        globals()["_SDRN_JS"], globals()["_EVL_JS"] = "c.id=\'sdrnQrm\';ganz anderer Stand", evl\n        assert _qw_apply() == 0 and globals()["_SDRN_JS"].startswith("c.id=\'sdrnQrm\'") and globals()["_EVL_JS"] == evl\n        globals()["_SDRN_JS"], globals()["_EVL_JS"] = fake, "ohne Anker"\n        assert _qw_apply() == 1 and globals()["_SDRN_JS"] == js and globals()["_EVL_JS"] == "ohne Anker"\n    finally:\n        globals()["_SDRN_JS"], globals()["_EVL_JS"] = sv\n    return "qrmweg ok (Kachel Dach-GPS statt Stoersender/QRM, Gewitter und APIs unveraendert)"\n\n\ntry:\n    _QW = {"selftest": selftest_qrmweg()}\n    _QW["teile"] = _qw_apply()\n    print("qrmWeg aktiv: Teile=%s/2%s; %s" % (min(_QW["teile"], 2), "" if _QW["teile"] else " (Stoersender-Skript nicht im erwarteten Stand - alte Kachel bleibt)", _QW["selftest"]), flush=True)\nexcept Exception as _qw_e:\n    _QW = {"selftest": "FEHLER %s" % _qw_e, "teile": 0}\n    print("qrmWeg FEHLER (alte Kachel bleibt):", _qw_e, flush=True)\n# ===== /qrmWeg ====='


def _eingefuegt(text):
    return "# ===== qrmWeg:" in text and "def selftest_qrmweg(" in text and "# ===== /qrmWeg =====" in text


def patch_dashboard(text):
    if _eingefuegt(text) and text.count("def selftest_qrmweg(") == 1:
        return text, ["dashboard.py bereits auf qrmweg"]
    if text.count(OLD_MARK) != 1:
        raise Stop("STOP %s: Einfuegemarke /calChip + __main__ nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(OLD_MARK)))
    neu = text.replace(OLD_MARK, "\n# ===== /calChip =====\n\n" + QW_BLOCK + "\n\nif __name__ == \"__main__\":\n", 1)
    if not _eingefuegt(neu) or neu.count("# ===== qrmWeg:") != 1:
        raise Stop("STOP %s: qrmWeg-Block nicht eindeutig eingefuegt - nichts geaendert" % DASH)
    return neu, ["Kachel Stoersender/QRM auf /umwelt entfernt, Kachel Dach-GPS (GPS, GLONASS, Verlauf) an gleicher Stelle",
                 "Gewitter-Kachel, /api/sdr/noise, Lage, /funk und /pi unveraendert"]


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
    """START-Stand von name: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann (nur Tests) QRMWEG_START_DIR."""
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    extra = os.environ.get("QRMWEG_START_DIR")   # nur fuer Tests: Ordner mit dem START-Stand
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


def umwelt_pruefen(ok_load):
    """Nach dem Neustart: /umwelt hat die Kachel Dach-GPS und nicht mehr 'QRM steht'. -> (fehler|None, text)."""
    letzt = "keine Antwort"
    for i in range(8):
        code, body = hole("/umwelt", END_TIMEOUT)
        txt = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        if code == "200":
            hat = "c.id='sdrnGps'" in txt and "Dach-GPS" in txt
            alt = "QRM steht" in txt or "c.id='sdrnQrm'" in txt
            if hat and not alt:
                return None, "  /umwelt: Kachel Dach-GPS vorhanden, 'QRM steht' und Stoersender-Kachel nicht mehr"
            letzt = "Kachel Dach-GPS %s, 'QRM steht'/Stoersender-Kachel %s" % ("da" if hat else "fehlt", "noch da" if alt else "weg")
        else:
            letzt = "Antwort %s" % code
        if i < 7:
            schlaf(SEITE_PAUSE_S)
    if not ok_load:
        return None, "  Hinweis /umwelt Inhalt nicht pruefbar (loading nicht false): %s" % letzt
    return "/umwelt Inhalt falsch: %s" % letzt, ""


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
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur prepper-dashboard neu starten (Lage bleibt, Seite /umwelt: Kachel Dach-GPS statt Stoersender/QRM)." % was)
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
        ufehl, utxt = umwelt_pruefen(ok_load)
        if ufehl:
            fehler.append(ufehl)
            ausgabe("  STOP " + ufehl)
        else:
            ausgabe(utxt)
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


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _exec_qw_tests(text):
    import io
    import contextlib
    i = text.find('_QW_JS = r"""')
    k = text.find("\ntry:\n    _QW = ")
    _ck(i > 0 and k > i, "Marker qrmweg-Block")
    if not (i > 0 and k > i):
        return {}
    ev = {"open": {}, "pend": {}, "last": [{"key": "gps|L1", "start": 1800000000, "band": "GPS", "kind": "L1", "grp": "qrm"},
                                            {"key": "n2m|floor", "start": 1800000100, "band": "2 m", "kind": "Rauschboden", "grp": "qrm"}]}
    state = {"ev": ev}

    def stub_view():
        return {"ok": True, "qrm": [1], "th": [2], "kfz": []}

    def stub_load(fn, default):
        if state["ev"] is None:
            raise OSError("weg")
        return state["ev"]

    loc = {"_SDRN_JS": "x", "_EVL_JS": "y", "_evl_view": stub_view, "_sdr_load": stub_load}
    with contextlib.redirect_stdout(io.StringIO()):
        exec(text[i:k], loc)
        msg = loc["selftest_qrmweg"]()
    _ck("qrmweg ok" in msg, "selftest_qrmweg: %s" % msg)
    with contextlib.redirect_stdout(io.StringIO()):
        v = loc["_evl_view"]()
        state["ev"] = None
        v2 = loc["_evl_view"]()
    _ck(v.get("ok") is True and v.get("qrm") == [1] and v.get("th") == [2] and [e.get("key") for e in v.get("gps", [])] == ["gps|L1"], "evlog: gps-Schluessel, Rest unveraendert: %s" % v)
    _ck(v2.get("ok") is True and v2.get("qrm") == [1], "evlog: bei Fehler wie bisher: %s" % v2)
    nd = shutil.which("node")
    if nd:
        js = loc["_QW_JS"]
        d = tempfile.mkdtemp(prefix="qrmweg-js-")
        try:
            fp = os.path.join(d, "t.js")
            with open(fp, "w", encoding="utf-8") as h:
                h.write(js[len('<script id="sdrn-js">'):js.rindex("</script>")])
            r = subprocess.run([nd, "--check", fp], capture_output=True, text=True, timeout=30)
            _ck(r.returncode == 0, "node --check: %s" % (r.stderr or "")[:200])
        except Exception as ex:
            _ck(False, "node --check: %s" % type(ex).__name__)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    return loc


NEU_SEITE = b"<html><script>c.id='sdrnGps';x='Dach-GPS'</script></html>"
ALT_SEITE = b"<html><script>c.id='sdrnQrm';x='QRM steht - Messung'</script></html>"


def _fake_live(tmp, pages="200"):
    """Live-Pfad mit Fake-RUN/HOLE, ganz stumm. pages: '200', '500' (Startseiten 5xx) oder 'alt' (/umwelt noch mit QRM-Kachel)."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"pid": "100", "ts": "T100", "fail": pages == "500", "alt": pages == "alt", "n_restart": 0}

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
        if pfad == "/umwelt":
            return "200", (ALT_SEITE if (state["n_restart"] < 1 or state["alt"]) else NEU_SEITE)
        return "200", b"ok"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN = fake_run
        HOLE = fake_hole
        SCHLAF = lambda s: None
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            rc = anwenden(tmp, False, False, True, boot_max=1)
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    tmp = tempfile.mkdtemp(prefix="apply-qrmweg-")
    try:
        # START-Quellen: Datei, name.bak-* im Root (jede Kennung), nur fuer Tests QRMWEG_START_DIR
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
            roh = neu[DASH].replace(QW_BLOCK + "\n\n", "", 1)
            _ck((sha256(roh.encode("utf-8")), len(roh.encode("utf-8"))) == START[DASH], "ohne qrmWeg-Block genau START")
            _exec_qw_tests(neu[DASH])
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
            _ck(any(os.path.basename(x).startswith(DASH + ".bak-qrmweg-") for x in os.listdir(tmp)), "Live Backup angelegt")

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

            # Live-Pfad 4: erster Lauf, aber /umwelt zeigt noch die QRM-Kachel -> Rollback
            shutil.copy2(quellen[DASH], os.path.join(tmp, DASH))
            rc4, calls4, st4, err4 = _fake_live(tmp, pages="alt")
            _ck(rc4 == 2 and err4 is not None and "Rollback" in str(err4) and "umwelt" in str(err4).lower(), "Live /umwelt mit QRM-Kachel loest Rollback aus: %s" % err4)
            got4 = open(os.path.join(tmp, DASH), "rb").read()
            _ck((sha256(got4), len(got4)) == START[DASH], "Rollback nach /umwelt-Fehler stellt START wieder her")
        # Backup-Helfer
        f = os.path.join(tmp, "t.txt")
        open(f, "w").write("a")
        b1 = sichern(f)
        _ck(os.path.isfile(b1) and "bak-qrmweg-" in b1, "Backup")
        schreibe(f, "b")
        _ck(open(f).read() == "b", "atomar schreiben")
        # start_kopien findet bak im Root
        bak_root = tempfile.mkdtemp(prefix="qrmweg-bakroot-")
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
    if os.environ.get("QRMWEG_NOVENV") or os.environ.get("QRMWEG_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["QRMWEG_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-qrmweg.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
