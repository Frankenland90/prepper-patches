#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funklage-v1.py
Kachel "Funk-Lage" (#fuLage) auf /funk neu gegliedert:
  Kopf (Titel, Ampel-Pill, Grundzeile) -> Alarm & Warnung -> Empfaenger (mit "veraltet" > 150 s und Abruf-Fehlerhinweis)
  -> Weitere Funkdienste (Kurzstatus aus bereits geladenen DOM-Daten + Direktlinks) -> Technik & Details (aufklappbar,
  Standard zu, persistent ueber zusatzinfo.py Schluessel funk.lage, inkl. Daten-Watchdog mit sauberem Umbruch) -> Links.
- Idempotent (2. Lauf meldet ueberall :0)
- Fremdanker-Abbruch (rc 2 vor jeder Aenderung, kein Backup)
- Backup nach /home/fmg/prepper-patch-backups/funklage-v1-YYYYMMDD-HHMMSS + Rollback bei Fehler
- Keine Zeitsperre, fullcheck.sh unberuehrt, Lage-Regel (_los_lage) unveraendert
"""

import datetime
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

PATCH_ID = "funklage-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
MARK = "funklage-v1"

FL_JS = "/* ---- Funk-Lage funklage-v1: Kopf, Alarm & Warnung, Empfaenger, Weitere Funkdienste, Technik & Details (zusatzinfo funk.lage), Links ---- */\nvar LV={ok:['ok','OK'],probe:['probe','PROBE'],alarm:['alarm','ALARM'],pre:['pre','VORALARM'],offline:['offline','OFFLINE']};\nvar E4=0,E2=0,FLS='',FL_OLD=150;\nfunction flNow(){var t=(D2&&D2.now)||(D4&&D4.now);return (typeof t==='number'&&t>0)?t:Math.round(Date.now()/1000);}\nfunction flAge(t,now){return (typeof t==='number'&&t>0)?Math.max(0,Math.round(now-t)):null;}\nfunction flAgo(a){if(a==null)return '';if(a<120)return 'vor '+a+' s';if(a<7200)return 'vor '+Math.round(a/60)+' min';return 'vor '+Math.round(a/3600)+' h';}\nfunction flSec(cls,title){var s=el('div','fl-sec '+cls);if(title)s.appendChild(el('div','fl-sh',title));return s;}\nfunction flRow(box,k,v,col,bold){var r=el('div','fl-row');r.appendChild(el('span','fl-k',k));var x=el('span','fl-v',v);if(col)x.style.color=col;if(bold)x.style.fontWeight='600';r.appendChild(x);box.appendChild(r);return r;}\nfunction flBadge(p){p.appendChild(el('span','fl-old','veraltet'));}\nfunction flEnsure(c){if(c.querySelector(':scope>.fl-alarm'))return;\nvar keep={};['fu-hd','fu-sum'].forEach(function(k){keep[k]=c.querySelector(':scope>.'+k);});\nvar wd=document.getElementById('wdBox');c.textContent='';\nif(keep['fu-hd'])c.appendChild(keep['fu-hd']);if(keep['fu-sum'])c.appendChild(keep['fu-sum']);\nvar er=el('div','fl-err');er.style.display='none';c.appendChild(er);\nc.appendChild(flSec('fl-alarm','Alarm & Warnung'));\nc.appendChild(flSec('fl-rx','Empf\\u00e4nger'));\nc.appendChild(flSec('fl-more','Weitere Funkdienste'));\nvar th=el('div','fl-techh');th.setAttribute('data-zi-h','1');th.appendChild(el('span','fl-tht','Technik & Details'));c.appendChild(th);\nvar tb=el('div','fl-tech');tb.appendChild(flSec('fl-rxd','Empfangsdetails'));tb.appendChild(flSec('fl-dev','Weitere Ger\\u00e4te & Last'));\nvar ws=el('div','fl-wdslot');tb.appendChild(ws);if(wd)ws.appendChild(wd);\ntb.appendChild(el('div','fu-note fl-ber'));var dq=el('div','fl-dq');tb.appendChild(dq);c.appendChild(tb);\nvar ft=el('div','fl-foot');link(ft,'/karte','Karte: Masten, Funkhorizont, Gefahrenzonen');link(ft,'/dabhist','DAB-Meldungen & Technik-Verlauf');c.appendChild(ft);\nvar an=el('div','fu-kv fl-anchor');an.hidden=true;an.setAttribute('aria-hidden','true');c.appendChild(an);FLS='';}\nfunction flMoveWd(c){var wd=document.getElementById('wdBox'),ws=c.querySelector('.fl-wdslot');if(wd&&ws&&wd.parentNode!==ws)ws.appendChild(wd);}\nfunction flFill(box,rows){box.textContent='';rows.forEach(function(r){var x=flRow(box,r[0],r[1],r[2],r[3]);if(r[4])flBadge(x.querySelector('.fl-v'));});}\nfunction flMesh(nm){try{var card=null,ts=document.querySelectorAll('.card > .title');for(var i=0;i<ts.length;i++){if((ts[i].textContent||'').trim()==='Mesh-Status'){card=ts[i].parentNode;break;}}\nif(!card)return '';var bs=card.querySelectorAll('b');for(var j=0;j<bs.length;j++){if((bs[j].textContent||'').trim()!==nm)continue;var blk=bs[j].parentNode.parentNode;if(!blk)continue;var kv=blk.querySelector('.kv');if(!kv)continue;var out=[],ch=kv.children;\nfor(var k=0;k<ch.length-1;k++){var t=(ch[k].textContent||'').trim();if(ch[k].classList.contains('k')&&(t==='LAN'||t==='Funk'))out.push(t+' '+(ch[k+1].textContent||'').trim());}\nreturn out.join(' \\u00b7 ');}}catch(e){}return '';}\nfunction flTbeam(){try{var t=document.getElementById('tbeamFunkCard');if(!t)return '';var cs=t.querySelectorAll('.tb-chip'),a=[];for(var i=0;i<cs.length;i++){var s=(cs[i].textContent||'').replace(/\\s+/g,' ').trim();if(s)a.push(s);}return a.join(' \\u00b7 ');}catch(e){return '';}}\nfunction flMore(c){var g=c.querySelector('.fl-more .fl-grid');if(!g){g=el('div','fl-grid');c.querySelector('.fl-more').appendChild(g);}\nvar items=[['T-Beam / Wettersonde','/sonde',flTbeam()],['Mesh 1','/mesh',flMesh('Mesh 1')],['Mesh 2','/mesh2',flMesh('Mesh 2')],['APRS','/aprs',''],['433 MHz','/funk433',''],['DAB / UKW','/rundfunk',''],['Flugfunk & ADS-B','/adsb',''],['Drohnen','/drohnen','']];\nvar sig=JSON.stringify(items);if(g.dataset.sig===sig)return;g.dataset.sig=sig;g.textContent='';\nitems.forEach(function(it){var a=el('a','fl-svc'+(it[2]?'':' fl-chip'));a.href=it[1];var tx=el('span','fl-svt');tx.appendChild(el('span','fl-svn',it[0]));if(it[2])tx.appendChild(el('span','fl-svs',it[2]));a.appendChild(tx);a.appendChild(el('span','fl-go','\\u203A'));g.appendChild(a);});}\nfunction lage(){var c=card('fuLage');place(c);\nif(!D4&&!D2){if(!c.querySelector(':scope>.fu-hd')){head(c,'Funk-Lage',pill('aus','\\u2026'));}if(E4||E2){flEnsure(c);var e0=c.querySelector('.fl-err');if(e0){e0.textContent='Abruf fehlgeschlagen \\u2013 Stand ggf. veraltet';e0.style.display='';}}return;}\nflEnsure(c);flMoveWd(c);\nvar now=flNow();\nvar sig=JSON.stringify([D2&&D2.devs,D2&&D2.air,D2&&D2.fig,D4&&D4.level,D4&&D4.sdr,D4&&D4.pre,D4&&D4.release,D4&&D4.tr,D2&&D2.takeover,D2&&D2.roles,D2&&D2.asa,D2&&D2.autosend,D2&&D2.alarms,E4,E2,Math.floor(now/10)]);\nflMore(c);\nif(sig===FLS&&c.querySelector('.fl-alarm .fl-row'))return;FLS=sig;\nvar lv=(D4&&D4.level)||{},m=LV[lv.lvl]||['aus',lv.label||'?'];\nhead(c,'Funk-Lage',pill(m[0],m[1],lv.blink));var s=c.querySelector(':scope>.fu-sum');if(!s){s=el('div','fu-sum');var hd=c.querySelector(':scope>.fu-hd');if(hd&&hd.nextSibling)c.insertBefore(s,hd.nextSibling);else c.appendChild(s);}\ns.textContent=lv.why||lv.label||'';\nvar er=c.querySelector(':scope>.fl-err');if(er){var ef=[];if(E4)ef.push('/api/t4/status');if(E2)ef.push('/api/t2/status');er.textContent=ef.length?('Abruf fehlgeschlagen ('+ef.join(', ')+') \\u2013 Stand ggf. veraltet'):'';er.style.display=ef.length?'':'none';}\nvar sd=(D4&&D4.sdr)||{},s1=sd.s1||{},s2=sd.s2||{},to=(D2&&D2.takeover)||{},r=(D2&&D2.roles)||{},a=(D2&&D2.asa)||{},fig=(D2&&D2.fig)||{},f=fig['11D']||{},as=(D2&&D2.autosend)||{},pre=(D4&&D4.pre)||{},rl=(D4&&D4.release)||{},tr=(D4&&D4.tr)||null;\nvar AIR=!!(D2&&D2.air)||!!s1.fest;\n/* Block 1: Alarm & Warnung */\nvar ab=c.querySelector('.fl-alarm');var pb=ab.querySelector('.fu-pbox');var rows=ab.querySelector('.fl-rows');if(!rows){rows=el('div','fl-rows');ab.appendChild(rows);}\nvar real=((D2&&D2.alarms)||[]).filter(function(x){return x.real;});var A=[];\nA.push(['Alarm',real.length?('Echter Alarm: '+real[0].src+' \\u2013 '+real[0].text):'kein echter Alarm',real.length?'#f87171':null,!!real.length]);\nA.push(['Vor-Alarm',pre.on?('VORALARM '+(pre.kinds||[]).join('+')+' seit '+fmt(pre.since)+': '+(pre.why||'')):'kein Vor-Alarm (DSL/Netzfrequenz)',pre.on?'#fb923c':null]);\nA.push(['ASA-Dienst',(a.status||'\\u2013')+(a.text?' \\u00b7 '+a.text:''),a.status==='ASA_INTERRUPTED'?'#f87171':null]);\nA.push(['Auto-Versand','Mesh 1 '+(as.on?'AN':'AUS')+(as.hour_n!=null?' \\u00b7 letzte Stunde '+as.hour_n+'/'+as.limit_h:'')+((as.recent&&as.recent[0])?' \\u00b7 zuletzt '+fmt(as.recent[0].last_try)+' '+(as.recent[0].ok===1?'ok':'FEHLER'):''),as.on?'#4ade80':null]);\nif(pre.on)A.push(['Freigabe',(rl.ok?'m\\u00f6glich':'gesperrt')+' \\u2013 '+(rl.why||''),rl.ok?'#4ade80':'#fdba74']);\nflFill(rows,A);\nif(!pb){pb=el('div','fu-pbox');ab.appendChild(pb);proxy(pb,'fr');}pb.style.display=pre.on?'':'none';\n/* Block 2: Empfaenger */\nvar rb=c.querySelector('.fl-rx');var dl=rb.querySelector('.fl-devs');if(!dl){dl=el('div','fl-devs');rb.appendChild(dl);}dl.textContent='';\nfunction devAge(x,fx){var ag=(x&&typeof x.age_s==='number')?x.age_s:flAge(x&&x.t,now);var fa=flAge(fx&&fx.t,now);var old=(ag!=null&&ag>FL_OLD)||(fa!=null&&fa>FL_OLD);var show=ag!=null?ag:fa;return [show,old];}\nfunction dev(name,role,state,mhz,ag,col){var d=el('div','fl-dev1');var p=[name,role,state,(mhz?' '+n(mhz,3)+' MHz':'').trim(),ag[0]!=null?flAgo(ag[0]):''].filter(function(x){return x!==null&&x!==undefined&&String(x).trim()!=='';});\nvar t=el('span','fl-dt',p.join(' \\u00b7 '));if(col)t.style.color=col;d.appendChild(t);if(ag[1])flBadge(d);dl.appendChild(d);}\nvar n1=AIR?(s1.name||(r.s1||{}).name||'11D'):'Stick 1';\ndev(n1,(r.s1||{}).mode||s1.ch||'11D',(s1.absent?'nicht angeschlossen \\u2013 keine Aktion':(s1.state||'')),s1.f_mhz,devAge(s1,f),s1.absent?'#94a3b8':null);\nvar c5=s2.fb?'10C':'5C';\nif(AIR){dev(s2.name||'5C',((r.s2||{}).mode)||c5,s2.absent?('nicht angeschlossen \\u2013 5C/10C ohne Empfang, keine Aktion'):(s2.state||''),s2.f_mhz,s2.absent?[null,false]:devAge(s2,fig[c5]),s2.absent?'#94a3b8':(s2.fb?'#fb923c':null));}\nelse{var st2=to.on?('ALARM \\u2013 fest auf 5C seit '+fmt(to.since)+' ('+(to.src||'?')+((to.why_txt||to.why)?': '+(to.why_txt||to.why):'')+')'):((s2.state||'')+(to.end_t?' \\u00b7 \\u00dcbernahme aus seit '+fmt(to.end_t):''));\ndev('Stick 2',((r.s2||{}).mode)||'',st2,s2.f_mhz,(to.on||s2.takeover)?devAge(s2,fig['5C']):[flAge(s2.t,now),false],to.on?(s2.fb?'#fb923c':'#f87171'):null);}\nif(!dl.children.length)dl.appendChild(el('div','fl-empty','keine Empf\\u00e4ngerdaten'));\n/* Block 4: Technik & Details */\nvar xd=c.querySelector('.fl-rxd');var xr=xd.querySelector('.fl-rows');if(!xr){xr=el('div','fl-rows');xd.appendChild(xr);}var X=[];\nfunction teleOld(x){var ag=(x&&typeof x.age_s==='number')?x.age_s:flAge(x&&x.t,now);return ag!=null&&ag>FL_OLD;}\nfunction figRow(ch,fx){var ti=(fx.tii||[]).map(function(x){var c=p2(x.main)+'/'+p2(x.sub);return (x.mast&&!mname(ch,c))?tfix(x.mast,ch):tlab(ch,c,null);}).join(', ');var fa=flAge(fx.t,now);\nreturn [ch,(fx.ens||'\\u2013')+(fx.ecc?' \\u00b7 ECC '+fx.ecc:'')+(fx.lto!=null?' \\u00b7 LTO '+(fx.lto>=0?'+':'')+fx.lto+' h':'')+' \\u00b7 TII '+(ti||'\\u2013')+(fx.t?' \\u00b7 '+fmt(fx.t):''),'#cbd5e1',false,fa!=null&&fa>FL_OLD];}\nX.push(['Empfang 1 \\u00b7 '+n1,tele(s1)+(s1.sn?' \\u00b7 SN '+s1.sn:''),'#cbd5e1',false,teleOld(s1)]);\nif(f.t||f.ens||(f.tii||[]).length)X.push(figRow('11D',f));\nif(to.on||s2.takeover||(AIR&&!s2.absent)){X.push(['Empfang 2 \\u00b7 '+(AIR?(s2.name||'5C'):'Stick 2'),tele(s2)+(s2.sn?' \\u00b7 SN '+s2.sn:'')+(s2.fb?' \\u00b7 5C ohne Sync, R\\u00fcckfall 10C, 5C-Versuch alle '+Math.round((s2.retry_s||600)/60)+' min':''),s2.fb?'#fb923c':'#cbd5e1',false,teleOld(s2)]);\nvar f5=fig[c5]||{};if(f5.t||f5.ens||(f5.tii||[]).length)X.push(figRow(c5,f5));}\nflFill(xr,X);\nvar dd=c.querySelector('.fl-dev');var dr=dd.querySelector('.fl-rows');if(!dr){dr=el('div','fl-rows');dd.appendChild(dr);}var Y=[];\nif(AIR){var s3=sd.s3||{};if(s3.name)Y.push([s3.name,(s3.absent?'nicht angeschlossen \\u2013 keine Aktion':(s3.mode||s3.state||'\\u2013'))+(s3.sn?' \\u00b7 SN '+s3.sn:''),s3.absent?'#94a3b8':'#cbd5e1']);\nvar s4=sd.s4||{};if(s4.name){Y.push([s4.name,(s4.absent?'nicht angeschlossen \\u2013 keine Aktion':(s4.mode||s4.state||'\\u2013'))+(s4.sn?' \\u00b7 SN '+s4.sn:''),s4.absent?'#94a3b8':'#cbd5e1']);var c4=s4.cpu||{},g4=s4.gate||null;if(!s4.absent&&(c4.pct!=null||g4))Y.push(['Last '+(s4.dev_name||'Stick 3'),(c4.pct!=null?'CPU '+n(c4.pct,0)+' % eines Kerns (5 min \\u00d8 '+n(c4.avg,0)+' %)':'')+(g4?(c4.pct!=null?' \\u00b7 ':'')+g4.what+' verschoben: '+g4.why:''),'#94a3b8']);}\n((D2&&D2.devs)||[]).forEach(function(x){if(x.tag&&x.present)Y.push([x.label,(x.serial?'SN '+x.serial+' \\u00b7 ':'')+'USB '+x.usb+' \\u00b7 Hobby \\u2013 nur Beobachtung, wird nicht ge\\u00f6ffnet','#94a3b8']);if(!x.role&&!x.tag&&x.present)Y.push([x.label||'ohne Rolle',(x.serial?'SN '+x.serial+' \\u00b7 ':'')+'USB '+x.usb+' \\u00b7 erkannt, ohne Rolle \\u2013 nie benutzt'+(x.hint?' \\u00b7 '+x.hint:''),'#94a3b8']);});}\nflFill(dr,Y);dd.style.display=Y.length?'':'none';\nvar nt=c.querySelector('.fl-tech .fu-note');if(nt){nt.textContent=sd.ber_note||'';nt.style.display=sd.ber_note?'':'none';}\nvar dq=c.querySelector('.fl-dq');if(dq){dq.textContent='';if(tr)flRow(dq,'Datenquelle',tr.line||'',tr.ok?'#94a3b8':'#fdba74');dq.style.display=tr?'':'none';}\nsyncProxy('fr',false);}"

FL_CSS = '\n/* funklage-v1: Kachel Funk-Lage neu gegliedert (ein Rahmen, Abschnitte per Ueberschrift + Trennlinie) */\n#fuLage{overflow-wrap:anywhere;word-break:break-word}\n#fuLage .fl-anchor{display:none!important}\n#fuLage .fl-sec{margin-top:10px;padding-top:8px;border-top:1px solid #1e293b;min-width:0}\n#fuLage .fl-sh{font-size:.72rem;font-weight:700;color:#94a3b8;text-transform:uppercase;letter-spacing:.06em;margin:0 0 4px}\n#fuLage .fl-err{font-size:.8rem;color:#fde68a;background:#3a2a05;border:1px solid #a16207;border-radius:8px;padding:5px 8px;margin:4px 0 2px;overflow-wrap:anywhere}\n#fuLage .fl-row{display:grid;grid-template-columns:minmax(78px,30%) minmax(0,1fr);gap:2px 10px;font-size:.88rem;line-height:1.35;padding:2px 0;min-width:0}\n#fuLage .fl-k{color:#94a3b8;min-width:0;overflow-wrap:anywhere}\n#fuLage .fl-v{min-width:0;overflow-wrap:anywhere;word-break:break-word;color:#e2e8f0}\n#fuLage .fu-pbox{display:flex;flex-wrap:wrap;gap:8px;align-items:stretch;min-width:0}\n#fuLage .fu-pbox .fu-btn{flex:1 1 180px;width:auto;min-height:44px;margin-top:8px}\n#fuLage .fu-pbox .fu-res{flex:1 1 100%;margin-top:2px}\n#fuLage .fl-devs{display:flex;flex-direction:column;min-width:0}\n#fuLage .fl-dev1{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 6px;font-size:.88rem;line-height:1.4;padding:4px 0;border-top:1px solid #172033;min-width:0}\n#fuLage .fl-dev1:first-child{border-top:0}\n#fuLage .fl-dt{min-width:0;overflow-wrap:anywhere;word-break:break-word;color:#e2e8f0;font-variant-numeric:tabular-nums}\n#fuLage .fl-old{display:inline-block;flex:0 0 auto;font-size:.66rem;font-weight:700;letter-spacing:.04em;line-height:1.2;padding:1px 6px;border-radius:999px;border:1px solid #a16207;color:#fde68a;background:#3a2a05;white-space:nowrap}\n#fuLage .fl-empty{font-size:.85rem;color:#94a3b8}\n#fuLage .fl-grid{display:grid;grid-template-columns:minmax(0,1fr);gap:6px;min-width:0}\n@media (min-width:700px){#fuLage .fl-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}\n#fuLage .fl-svc{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:44px;padding:4px 10px;border:1px solid #334155;border-radius:10px;color:#e2e8f0!important;text-decoration:none!important;min-width:0;box-sizing:border-box;-webkit-tap-highlight-color:transparent}\n#fuLage .fl-svc.fl-chip{background:transparent}\n#fuLage .fl-svc:active{background:#0f172a}\n#fuLage .fl-svt{display:flex;flex-direction:column;min-width:0}\n#fuLage .fl-svn{font-size:.88rem;font-weight:600;color:#93c5fd;overflow-wrap:anywhere}\n#fuLage .fl-svs{font-size:.78rem;color:#94a3b8;overflow-wrap:anywhere;word-break:break-word}\n#fuLage .fl-go{flex:0 0 auto;font-size:1.4rem;line-height:1;color:#64748b}\n#fuLage .fl-techh{display:flex;align-items:center;gap:8px;min-height:44px;margin-top:10px;padding-top:4px;border-top:1px solid #1e293b;cursor:pointer;min-width:0}\n#fuLage .fl-tht{font-size:.9rem;font-weight:600;color:#cbd5e1}\n#fuLage .fl-tech{min-width:0}\n#fuLage .fl-tech .fl-sec{margin-top:6px}\n#fuLage .fl-dq{min-width:0}\n#fuLage .fl-foot{display:flex;flex-wrap:wrap;gap:0 16px;margin-top:8px;border-top:1px solid #334155;min-width:0}\n#fuLage .fl-foot .fu-link{flex:1 1 200px;min-height:44px;margin-top:0;border-top:0;min-width:0;overflow-wrap:anywhere}\n#fuLage #wdBox{margin-top:6px;min-width:0}\n#fuLage #wdBox .wd-r,#fuLage #wdBox .wd-s{height:auto!important;white-space:normal!important;overflow:visible!important;align-items:flex-start!important;overflow-wrap:anywhere!important;word-break:break-word!important}\n#fuLage #wdBox .wd-r>span:last-child{overflow:visible!important;text-overflow:clip!important;white-space:normal!important;overflow-wrap:anywhere!important;word-break:break-word!important}\n#fuLage #wdBox .wd-s{text-overflow:clip!important}'


def _read_port(app_dir):
    try:
        cfg = open(os.path.join(app_dir, "config.py"), encoding="utf-8").read()
        m = re.search(r"^PORT\s*=\s*(\d+)", cfg, re.M)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def _fmg_ids():
    try:
        p = pwd.getpwnam("fmg")
        return p.pw_uid, p.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data_bytes, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".funklage-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _once(src, needle, what):
    n = src.count(needle)
    if n != 1:
        raise ValueError("%s: Anker %d mal gefunden (erwartet 1)" % (what, n))


LAGE_START = "/* ---- Funk-Lage (Sticks & Alarm-Automatik + SDR-Status zusammen) ---- */"
LAGE_END = "/* ---- Steuerung (eingeklappt)"
LOAD4_OLD = "function load4(){fetch('/api/t4/status',{credentials:'same-origin'}).then(function(r){return r.json();}).then(function(j){if(j&&j.level){D4=j;lage();}}).catch(function(){});}"
LOAD4_NEW = "function load4(){fetch('/api/t4/status',{credentials:'same-origin'}).then(function(r){if(!r.ok)throw new Error('http');return r.json();}).then(function(j){if(j&&j.level){D4=j;E4=0;}else{E4=1;}lage();}).catch(function(){E4=1;try{lage();}catch(e){}});}"
LOAD2_OLD = "function load2(){fetch('/api/t2/status',{credentials:'same-origin'}).then(function(r){return r.json();}).then(function(j){if(j&&j.ok){D2=j;lage();}}).catch(function(){});}"
LOAD2_NEW = "function load2(){fetch('/api/t2/status',{credentials:'same-origin'}).then(function(r){if(!r.ok)throw new Error('http');return r.json();}).then(function(j){if(j&&j.ok){D2=j;E2=0;}else{E2=1;}lage();}).catch(function(){E2=1;try{lage();}catch(e){}});}"
CSS_END = "#fuMeteor .fu-mimg img{display:block;width:100%;height:auto;max-height:360px;object-fit:cover}\"\"\"\n_FU_JS = r\"\"\""
HOOK_OLD = "        if 'id=\"funkui-js\"' in body:\n            return resp\n        j = body.rfind(\"</body>\")"
HOOK_NEW = ("        if 'id=\"funkui-js\"' in body:\n            return resp\n"
            "        if 'id=\"fuLage\"' not in body:  # funklage-v1: Platzhalter, damit zusatzinfo die Kachel (funk.lage) markieren kann\n"
            "            _fl_k = body.find('<div class=\"card full\" id=\"stickTestCard\"')\n"
            "            _fl_ph = '<div class=\"card full\" id=\"fuLage\"></div>'\n"
            "            if _fl_k >= 0:\n"
            "                body = body[:_fl_k] + _fl_ph + body[_fl_k:]\n"
            "            else:\n"
            "                _fl_b = body.rfind('</body>')\n"
            "                if _fl_b >= 0:\n"
            "                    body = body[:_fl_b] + _fl_ph + body[_fl_b:]\n"
            "        j = body.rfind(\"</body>\")")
WD_OLD = "function box(){var c=document.getElementById('fuLage');if(!c||!c.querySelector('.fu-kv'))return;var b=document.getElementById('wdBox');\nif(!b){b=el('div');b.id='wdBox';var pb=c.querySelector('.fu-pbox');if(pb)c.insertBefore(b,pb);else c.appendChild(b);}"
WD_NEW = "function box(){var c=document.getElementById('fuLage');if(!c||!c.querySelector('.fu-kv'))return;var b=document.getElementById('wdBox');\nif(!b){b=el('div');b.id='wdBox';var ws=c.querySelector('.fl-wdslot');var pb=c.querySelector('.fu-pbox');if(ws)ws.appendChild(b);else if(pb)c.insertBefore(b,pb);else c.appendChild(b);} /* funklage-v1 */"
ZI_OLD = "        _r(\"funk.tbeam\", [\".tb-detail\"], keep=[], q=[\".tb-alert-y\", \".tb-alert-r\"], id=\"tbeamFunkCard\"),  # funk-tbeam-1\n"
ZI_NEW = ZI_OLD + "        _r(\"funk.lage\", [\".fl-tech\"], keep=[], kopf=\".fl-techh\", id=\"fuLage\"),  # funklage-v1: Technik & Details, Standard zu\n"


def transform_dashboard(src):
    if MARK in src:
        for need in ("fl-wdslot", LOAD4_NEW, LOAD2_NEW, "funklage-v1: Platzhalter", WD_NEW):
            if need not in src:
                raise ValueError("dashboard.py: Markierung vorhanden, aber Teil fehlt: %s" % need[:40])
        return src, 0
    out = src
    _once(out, LAGE_START, "dashboard.py Funk-Lage Start")
    _once(out, LAGE_END, "dashboard.py Funk-Lage Ende")
    i = out.find(LAGE_START)
    j = out.find(LAGE_END)
    if j <= i:
        raise ValueError("dashboard.py: Funk-Lage Blockreihenfolge unerwartet")
    old_block = out[i:j]
    if "function lage(){" not in old_block or "syncProxy('fr',false);}" not in old_block:
        raise ValueError("dashboard.py: Funk-Lage Blockinhalt unerwartet")
    out = out[:i] + FL_JS + "\n" + out[j:]
    _once(out, LOAD4_OLD, "dashboard.py load4")
    out = out.replace(LOAD4_OLD, LOAD4_NEW)
    _once(out, LOAD2_OLD, "dashboard.py load2")
    out = out.replace(LOAD2_OLD, LOAD2_NEW)
    _once(out, CSS_END, "dashboard.py _FU_CSS Ende")
    out = out.replace(CSS_END, FL_CSS + "\n" + CSS_END)
    _once(out, HOOK_OLD, "dashboard.py funkUI Hook")
    out = out.replace(HOOK_OLD, HOOK_NEW)
    _once(out, WD_OLD, "dashboard.py Watchdog-Kasten")
    out = out.replace(WD_OLD, WD_NEW)
    if "def _los_lage(" in src and src.count("def _los_lage(") != out.count("def _los_lage("):
        raise ValueError("dashboard.py: _los_lage veraendert")
    return out, 1


def transform_zi(src):
    if 'funk.lage' in src:
        if ZI_NEW not in src:
            raise ValueError("zusatzinfo.py: funk.lage vorhanden, aber anders")
        return src, 0
    _once(src, ZI_OLD, "zusatzinfo.py funk.tbeam")
    return src.replace(ZI_OLD, ZI_NEW), 1


def _clean_journal(txt):
    out = []
    for ln in (txt or "").splitlines():
        ln = re.sub(r"(?i)(password|passwort|token|secret|api[_-]?key)\s*[=:]\s*\S+", r"\1=[entfernt]", ln)
        out.append(ln[:300])
    return "\n".join(out[-10:])


def _journal_tail(service, since_ts, lines=10):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(["journalctl", "-u", service, "--since", since_str, "-n", str(lines), "--no-pager"],
                           capture_output=True, text=True, timeout=10)
        return _clean_journal(r.stdout)
    except Exception:
        return ""


def _journal_tracebacks(service, since_ts):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(["journalctl", "-u", service, "--since", since_str, "--no-pager"],
                           capture_output=True, text=True, timeout=10)
        return sum(1 for ln in (r.stdout or "").splitlines() if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


ENDPOINTS = ["/", "/funk", "/sonde", "/api/t4/status", "/api/t2/status", "/api/sdr/wd", "/api/zusatzinfo"]


def _wait_and_verify(port):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            if (st_r.stdout or "").strip() in ("failed",):
                return False, "Dienst %s failed" % SERVICE_NAME, {}
        except Exception:
            pass
        try:
            code, body = _http_get(base + "/funk", timeout=5)
            if code == 200 and 'id="sbLoading"' not in body:
                boot_ok = True
                break
        except Exception:
            pass
        time.sleep(1.5)
    if not boot_ok:
        return False, "Dashboard-Boot-Timeout auf Port %d" % port, {}
    results = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=15)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/funk":
                if 'id="fuLage"' not in body or "funklage-v1" not in body:
                    return False, "/funk ohne Funk-Lage-Platzhalter/Patch", results
                if 'data-zi="funk.lage"' not in body:
                    return False, "/funk ohne zusatzinfo-Markierung funk.lage", results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    return True, "OK", results


def _rollback(backup_dir, target_files):
    for name, full_path in target_files.items():
        try:
            bpath = os.path.join(backup_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, full_path)
                os.chmod(full_path, st.st_mode & 0o777)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=False)
        except Exception:
            pass


def main():
    app_dir = APP_DIR
    if not os.path.isdir(app_dir):
        print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
        return 2
    target_files = {"dashboard.py": os.path.join(app_dir, "dashboard.py"),
                    "zusatzinfo.py": os.path.join(app_dir, "zusatzinfo.py")}
    for name, p in target_files.items():
        if not os.path.isfile(p):
            print("FEHLER: Datei fehlt: %s" % p, file=sys.stderr)
            return 2
    try:
        orig = {k: open(p, "r", encoding="utf-8").read() for k, p in target_files.items()}
        new_dash, ch_dash = transform_dashboard(orig["dashboard.py"])
        new_zi, ch_zi = transform_zi(orig["zusatzinfo.py"])
    except ValueError as exc:
        print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:
        print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    changes = {"dashboard": ch_dash, "zusatzinfo": ch_zi}
    ch_str = ",".join("%s:%d" % (k, v) for k, v in changes.items())
    port = _read_port(app_dir)
    if sum(changes.values()) == 0:
        print("OK %s: port=%d, changes=%s (bereits aktuell)" % (PATCH_ID, port, ch_str))
        return 0
    try:
        with tempfile.TemporaryDirectory(prefix="fl-chk-") as td:
            for nm, txt in (("dashboard.py", new_dash), ("zusatzinfo.py", new_zi)):
                p = os.path.join(td, nm)
                open(p, "w", encoding="utf-8").write(txt)
                r = subprocess.run([sys.executable, "-m", "py_compile", p], capture_output=True, text=True)
                if r.returncode != 0:
                    print("ABBRUCH (py_compile %s): %s" % (nm, r.stderr.strip()), file=sys.stderr)
                    return 1
    except Exception as exc:
        print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
        return 1
    ts_lbl = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_lbl))
    try:
        os.makedirs(backup_dir, exist_ok=True)
        meta = {}
        for name, p in target_files.items():
            st = os.stat(p)
            meta[name] = (st.st_mode & 0o777, st.st_uid, st.st_gid)
            shutil.copy2(p, os.path.join(backup_dir, name))
    except Exception as exc:
        print("ABBRUCH (Backup): %s" % exc, file=sys.stderr)
        return 1
    since_ts = time.time() - 1
    try:
        if ch_dash:
            m, u, g = meta["dashboard.py"]
            _atomic_write(target_files["dashboard.py"], new_dash.encode("utf-8"), mode=m, uid=u, gid=g)
        if ch_zi:
            m, u, g = meta["zusatzinfo.py"]
            _atomic_write(target_files["zusatzinfo.py"], new_zi.encode("utf-8"), mode=m, uid=u, gid=g)
        if not SKIP_SYSTEMD:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=True)
            ok, reason, http_res = _wait_and_verify(port)
            tb = _journal_tracebacks(SERVICE_NAME, since_ts)
            if ok and tb > 0:
                ok, reason = False, "tb=%d im Journal" % tb
            if not ok:
                tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                print("ROLLBACK (%s) aus %s ..." % (reason, backup_dir), file=sys.stderr)
                if tail:
                    print(tail, file=sys.stderr)
                _rollback(backup_dir, target_files)
                return 1
            http_s = "/".join("%s:%d" % (k, v) for k, v in http_res.items())
            print("OK %s: port=%d, dienst=%s:active, http=%s, tb=%d, changes=%s, backup=%s" % (
                PATCH_ID, port, SERVICE_NAME, http_s, tb, ch_str, backup_dir))
        else:
            print("OK %s: port=%d, systemd=skipped, changes=%s, backup=%s" % (PATCH_ID, port, ch_str, backup_dir))
        return 0
    except Exception as exc:
        tail = _journal_tail(SERVICE_NAME, since_ts, lines=10) if not SKIP_SYSTEMD else ""
        print("ROLLBACK (%s: %s) aus %s ..." % (type(exc).__name__, exc, backup_dir), file=sys.stderr)
        if tail:
            print(tail, file=sys.stderr)
        _rollback(backup_dir, target_files)
        return 1


if __name__ == "__main__":
    sys.exit(main())
