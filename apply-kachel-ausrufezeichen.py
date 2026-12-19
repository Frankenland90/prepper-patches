#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-kachel-ausrufezeichen.py (zi-alertfix-1)

Kachel-Ausrufezeichen (! neben dem Klapp-Pfeil) korrigieren - nur zusatzinfo.py:
  1. Zeitstempel loesen nie ein ! aus (Zeitstempel-Text bzw. .small mit Zeitstempel wird bei Farbpruefung uebersprungen).
  2. Internet: aktiver Starlink-Ausfallschutz (#f59e0b in #inet-split) = gelbes !; Starlink-Wechsel-Historie nie.
  3. Unsichtbare Elemente (display:none, visibility:hidden, offsetParent null, versteckter Vorfahre) loesen nie aus.
     Das Zuklappen der Kachel selbst zaehlt nicht als versteckt (Pruefung laeuft wie aufgeklappt).
  4. ! nach Schwere: gelb #eab308 / rot #ef4444, rot hat Vorrang.
  5. Zuklappen und gemerkter Zustand bleiben unveraendert.
dashboard.py, lage_pages.py und fullcheck.sh werden NICHT angefasst (fullcheck.sh pinnt zusatzinfo.py nicht).

Aufruf:  python3 apply-kachel-ausrufezeichen.py              (auf dem Pi, Dienst wird neu gestartet)
         python3 apply-kachel-ausrufezeichen.py --selftest   (nur Pruefung auf Kopie, aendert nichts)
         Optional --dir PFAD (Standard /home/fmg/prepper-dashboard)
"""
import os
import sys
import json
import time
import shutil
import stat
import tempfile
import subprocess
import py_compile
import urllib.request
import urllib.error

MARKER = "zi-alertfix-1"
DEFAULT_DIR = "/home/fmg/prepper-dashboard"
DATEI = "zusatzinfo.py"
DIENST = "prepper-dashboard"
ENDPUNKTE = ("/", "/pi", "/energie", "/umwelt", "/wetter", "/adsb", "/funk")

# ------------------------------------------------------------------ Anker (exakt, je genau einmal)
A_CSS_ALT = '".zi-b[data-p]::after{content:\\"!\\";color:#ef4444;margin-left:2px;font-weight:700}"'
A_CSS_NEU = ('".zi-b[data-p]::after{content:\\"!\\";color:#ef4444;margin-left:2px;font-weight:700}"\n'
             '    ".zi-b[data-p=y]::after{color:#eab308}"  # ' + MARKER + ': gelbes ! bei Warnung, rot bei Problem')

A_RULE_ALT = '_r("pi.internet", [_C + ".small", "#stBox", "#uplink-hist"], keep=[], qc=[_C + ".row *"], qt=[[_C + ".row", "offline"]], titel="Internet"),'
A_RULE_NEU = ('_r("pi.internet", [_C + ".small", "#stBox", "#uplink-hist"], keep=[], qc=[_C + ".row *"], '
              'qy=["#inet-split span"], qt=[[_C + ".row", "offline"]], titel="Internet"),  # ' + MARKER + ': Starlink aktiv = gelb (DSL rot nur mit Starlink weg = rot), Historie nie')

A_Q_ALT = 'q[key] = {"s": r.get("q", []), "c": r.get("qc", []), "t": r.get("qt", [])}'
A_Q_NEU = 'q[key] = {"s": r.get("q", []), "c": r.get("qc", []), "t": r.get("qt", []), "y": r.get("qy", [])}  # ' + MARKER

A_CHK_ALT = "if(t._zb){if(p)t._zb.setAttribute('data-p','1');else t._zb.removeAttribute('data-p')}"
A_CHK_NEU = "if(t._zb){if(p)t._zb.setAttribute('data-p',p==='red'?'r':'y');else t._zb.removeAttribute('data-p')}"

PROB_START = "function prob(t){if(/accent-(red|yellow)/.test(t.className))return true;"
PROB_ENDE = "return false}\n"

PROB_NEU = (
    "/* " + MARKER + ": ! nach Schwere (''/'yellow'/'red'), nur sichtbare Elemente, Zeitstempel nie */\n"
    "var ZRR=/^rgb\\(239, 68, 68\\)$/,ZRY=/^rgb\\(234, 179, 8\\)$/,ZRA=/^rgb\\(245, 158, 11\\)$/;\n"
    "var ZT=/\\d{1,2}\\.\\d{1,2}\\.(\\d{2,4})?\\s*\\d{1,2}:\\d{2}|\\b\\d{1,2}:\\d{2}:\\d{2}\\b/;\n"
    "function zvis(e,t){try{var n=e;while(n&&n.nodeType===1){var cs=getComputedStyle(n);"
    "if(cs.display==='none'||cs.visibility==='hidden'||cs.visibility==='collapse')return false;if(n===t)break;n=n.parentElement}"
    "if(e.offsetParent===null&&getComputedStyle(e).position!=='fixed')return false;return true}catch(x){return false}}\n"
    "function zzeit(e,t){try{var s=e.closest?e.closest('.small'):null;if(s&&t.contains(s)&&ZT.test(s.textContent||''))return true;"
    "var x=(e.textContent||'').trim();return x.length<60&&ZT.test(x)}catch(x){return false}}\n"
    "function zall(t,s){try{return [].slice.call(t.querySelectorAll(s))}catch(x){return []}}\n"
    "function prob2(t){var red=0,yel=0,q=Q[key(t)]||{},i,j,l,c,re;\n"
    "if(/(^|\\s)accent-red(\\s|$)/.test(t.className))return 'red';if(/(^|\\s)accent-yellow(\\s|$)/.test(t.className))yel=1;\n"
    "l=zall(t,'.hint.red');for(i=0;i<l.length;i++){if(zvis(l[i],t))return 'red'}\n"
    "l=zall(t,'.hint.yellow,.warn');for(i=0;i<l.length;i++){if(zvis(l[i],t)){yel=1;break}}\n"
    "if(q.s){for(j=0;j<q.s.length;j++){var sv=/gelb|yellow|warn/i.test(q.s[j])?1:2;l=zall(t,q.s[j]);"
    "if(t.matches&&(function(){try{return t.matches(q.s[j])}catch(x){return false}})())l.push(t);"
    "for(i=0;i<l.length;i++){if(zvis(l[i],t)){if(sv===2)return 'red';yel=1;break}}}}\n"
    "if(q.c&&q.c.length){l=zall(t,q.c.join(','));for(i=0;i<l.length;i++){if(!zvis(l[i],t)||zzeit(l[i],t))continue;c=getComputedStyle(l[i]).color;"
    "if(ZRR.test(c))return 'red';if(ZRY.test(c))yel=1}}\n"
    "if(q.y&&q.y.length){var am=0,ry=0;l=zall(t,q.y.join(','));for(i=0;i<l.length;i++){if(!zvis(l[i],t)||zzeit(l[i],t))continue;c=getComputedStyle(l[i]).color;"
    "if(ZRA.test(c)||ZRY.test(c))am=1;else if(ZRR.test(c))ry=1}if(am)yel=1;else if(ry)return 'red'}\n"
    "if(q.t){for(j=0;j<q.t.length;j++){l=zall(t,q.t[j][0]);try{re=new RegExp(q.t[j][1])}catch(x){continue}"
    "for(i=0;i<l.length;i++){if(zvis(l[i],t)&&re.test((l[i].textContent||'').trim()))return 'red'}}}\n"
    "return yel?'yellow':''}\n"
    "function prob(t){var had=t.hasAttribute('data-zo');try{if(!had)t.setAttribute('data-zo','1');return prob2(t)}catch(e){return ''}"
    "finally{try{if(!had)t.removeAttribute('data-zo')}catch(e){}}}\n"
)


class PatchFehler(Exception):
    pass


def patch_text(src):
    """Reine Funktion: alter Text -> neuer Text. Idempotent (Marker). Wirft PatchFehler bei fehlendem Anker."""
    if MARKER in src:
        return src
    neu = src
    for alt, ers, name in ((A_CSS_ALT, A_CSS_NEU, "CSS"), (A_RULE_ALT, A_RULE_NEU, "Regel pi.internet"),
                           (A_Q_ALT, A_Q_NEU, "q-Daten"), (A_CHK_ALT, A_CHK_NEU, "chk data-p")):
        n = neu.count(alt)
        if n != 1:
            raise PatchFehler("Anker %s %dx gefunden (erwartet 1)" % (name, n))
        neu = neu.replace(alt, ers, 1)
    a = neu.find(PROB_START)
    if a < 0 or neu.count(PROB_START) != 1:
        raise PatchFehler("Anker prob() nicht eindeutig")
    b = neu.find(PROB_ENDE, a)
    if b < 0 or b - a > 2000:
        raise PatchFehler("Ende von prob() nicht gefunden")
    neu = neu[:a] + PROB_NEU + neu[b + len(PROB_ENDE):]
    return neu


# ------------------------------------------------------------------ Datei-Helfer
def atomar_schreiben(pfad, text, ref_stat):
    d = os.path.dirname(os.path.abspath(pfad))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(pfad) + ".", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat.S_IMODE(ref_stat.st_mode))
        try:
            os.chown(tmp, ref_stat.st_uid, ref_stat.st_gid)
        except PermissionError:
            if os.geteuid() == 0 or (ref_stat.st_uid, ref_stat.st_gid) != (os.getuid(), os.getgid()):
                if os.geteuid() == 0:
                    raise
        os.replace(tmp, pfad)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass
        raise


def eigentum_ok(pfad, ref_stat):
    s = os.stat(pfad)
    return (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == (ref_stat.st_uid, ref_stat.st_gid, stat.S_IMODE(ref_stat.st_mode))


def kompiliert(pfad):
    try:
        with tempfile.TemporaryDirectory() as td:
            py_compile.compile(pfad, cfile=os.path.join(td, "x.pyc"), doraise=True)
        return True, ""
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def modul_selbsttest(ordner):
    """zusatzinfo.selbsttest() in eigenem Prozess (importiert NUR aus ordner)."""
    try:
        code = "import sys;sys.path.insert(0,%r);import zusatzinfo as z;print(z.selbsttest())" % ordner
        r = subprocess.run([sys.executable, "-c", code], cwd=ordner, capture_output=True, text=True, timeout=120)
        out = (r.stdout or "").strip().splitlines()
        letzte = out[-1] if out else (r.stderr or "").strip()[-300:]
        return r.returncode == 0 and "selbsttest ok" in letzte, letzte
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def js_aus_modul(ordner):
    code = ("import sys,json;sys.path.insert(0,%r);import zusatzinfo as z;"
            "print(json.dumps({'js':z.JS_TEXT,'css':z.CSS_BASIS,'pi':[r for r in z.RULES['/pi'] if r['k']=='pi.internet'][0]}))") % ordner
    r = subprocess.run([sys.executable, "-c", code], cwd=ordner, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise PatchFehler("JS nicht lesbar: " + (r.stderr or "")[-300:])
    return json.loads(r.stdout.strip().splitlines()[-1])


# ------------------------------------------------------------------ JS-Test mit Mini-DOM (node)
JS_HARNESS = r"""
var SRC=require('fs').readFileSync(process.argv[2],'utf8');var CFG=JSON.parse(require('fs').readFileSync(process.argv[3],'utf8'));
var ok=0,fail=[];
function Node_(tag,o){o=o||{};this.nodeType=1;this.tagName=tag.toUpperCase();this.id=o.id||'';this.className=o.cls||'';this.style=Object.assign({},o.style||{});
this.attrs={};this.children=[];this.parentElement=null;this._text=o.text||'';}
Node_.prototype.append=function(){for(var i=0;i<arguments.length;i++){arguments[i].parentElement=this;this.children.push(arguments[i]);}return this;};
Node_.prototype.appendChild=function(c){this.append(c);return c};
Object.defineProperty(Node_.prototype,'textContent',{get:function(){return this._text+this.children.map(function(c){return c.textContent}).join('')},set:function(v){this._text=v;this.children=[]}});
Node_.prototype.hasAttribute=function(a){return Object.prototype.hasOwnProperty.call(this.attrs,a)};
Node_.prototype.getAttribute=function(a){return this.hasAttribute(a)?this.attrs[a]:null};
Node_.prototype.setAttribute=function(a,v){this.attrs[a]=String(v)};Node_.prototype.removeAttribute=function(a){delete this.attrs[a]};
Node_.prototype.contains=function(n){while(n){if(n===this)return true;n=n.parentElement}return false};
Node_.prototype.all=function(){var r=[];(function w(n){n.children.forEach(function(c){r.push(c);w(c)})})(this);return r};
function cmp(n,s){var m,re=/([#.]?)([\w-]+|\*)|\[(\w[\w-]*)(\*?=)"([^"]*)"\]/g,ok_=true,any=false;s=s.trim();
while((m=re.exec(s))){any=true;if(m[3]){var v=m[3]==='style'?JSON.stringify(n.style):(n.attrs[m[3]]||'');if(m[4]==='*='?v.indexOf(m[5])<0:v!==m[5])ok_=false;}
else if(m[2]==='*'){}else if(m[1]==='#'){if(n.id!==m[2])ok_=false}else if(m[1]==='.'){if((' '+n.className+' ').indexOf(' '+m[2]+' ')<0)ok_=false}
else if(n.tagName!==m[2].toUpperCase())ok_=false;}return any&&ok_}
function matchSel(n,sel,root){var parts=sel.trim().replace(/\s*>\s*/g,' > ').split(/\s+/);var i=parts.length-1;if(!cmp(n,parts[i]))return false;
function up(n,i){if(i<0)return true;var comb=' ';if(parts[i]==='>'){comb='>';i--}var p=n.parentElement;
while(p){if(cmp(p,parts[i])&&up(p,i-1))return true;if(comb==='>')return false;p=p.parentElement}return false}
return up(n,i-1)}
Node_.prototype.matches=function(s){var me=this;return s.split(',').some(function(x){return matchSel(me,x,null)})};
Node_.prototype.querySelectorAll=function(s){return this.all().filter(function(n){return n.matches(s)})};
Node_.prototype.querySelector=function(s){return this.querySelectorAll(s)[0]||null};
Node_.prototype.closest=function(s){var n=this;while(n){if(n.matches(s))return n;n=n.parentElement}return null};
var HEX={'#ef4444':'rgb(239, 68, 68)','#eab308':'rgb(234, 179, 8)','#f59e0b':'rgb(245, 158, 11)','#22c55e':'rgb(34, 197, 94)','#94a3b8':'rgb(148, 163, 184)','#e2e8f0':'rgb(226, 232, 240)'};
var CLSCOL={ok:'#22c55e',bad:'#ef4444',warn:'#eab308'};
function cs(n){var col=n.style.color,p=n;if(!col){for(var k in CLSCOL)if((' '+n.className+' ').indexOf(' '+k+' ')>=0)col=CLSCOL[k];}
var q=n;while(!col&&q.parentElement){q=q.parentElement;col=q.style.color}
var vis='visible';q=n;while(q){if(q.style.visibility){vis=q.style.visibility;break}q=q.parentElement}
var disp=n.style.display||'block';if(n._zi&&!(TILE&&TILE.hasAttribute('data-zo')))disp='none';
return {color:HEX[col]||HEX['#e2e8f0'],display:disp,visibility:vis,position:n.style.position||'static'}}
Object.defineProperty(Node_.prototype,'offsetParent',{get:function(){var n=this;while(n){if(cs(n).display==='none')return null;n=n.parentElement}return {}}});
var TILE=null;
global.getComputedStyle=cs;
var D=JSON.parse(JSON.stringify({}));
var m=SRC.match(/\/\* zi-alertfix-1[\s\S]*?\nfunction prob\(t\)[^\n]*\n/);if(!m){console.log('FAIL prob-Block nicht gefunden');process.exit(1)}
var Q={};function key(t){return t.getAttribute('data-zi')}
eval(m[0]);
function E(t,o,kids){var n=new Node_(t,o);if(kids)n.append.apply(n,kids);return n}
function inet(o){o=o||{};var row=E('div',{cls:'row'},[E('div',{text:'Verbindung'}),E('div',{},[E('b',{text:'Festnetz · Telekom'}),E('span',{cls:o.offline?'bad':'ok',text:o.offline?' · offline':' · online'})]),
E('div',{text:'Download',style:{display:'none'}}),E('div',{style:{display:'none'}},[E('b',{text:'55,5 Mbit/s'}),E('div',{cls:'small',text:'gemessen 19.12.2026 03:00:00',style:{color:'#ef4444'}})])]);
var sl=o.starlink?['aktiv','Ausfallschutz aktiv','#f59e0b']:(o.offline?['weg','ausgefallen','#ef4444']:['still','Bereitschaft nicht prüfbar','#94a3b8']);
var dsl=o.starlink?['ausgefallen','#ef4444']:(o.offline?['ausgefallen','#ef4444']:['OK','#22c55e']);
var split=E('div',{id:'inet-split'},[E('div',{},[E('span',{text:'● ',style:{color:dsl[1]}}),E('span',{text:dsl[0],style:{color:dsl[1]}})]),
E('div',{},[E('span',{text:'● ',style:{color:sl[2]}}),E('span',{text:sl[1],style:{color:sl[2]}})])]);
if(o.starlink){split.children[0].children.forEach(function(s){s.style.color='#ef4444'});}
var st=E('div',{id:'stBox'},[E('div',{cls:'stt-hl'},[E('span',{text:'↓',style:{color:'#ef4444'}}),E('span',{text:' 14.12. 10:41 · 27,8 Mbit/s'})])]);st._zi=1;
var hist=E('div',{id:'uplink-hist',style:{color:'#94a3b8'}},[E('div',{},[E('b',{text:'Starlink-Wechsel gesamt: 6',style:{color:'#e2e8f0'}})]),
E('div',{text:'12.12. 08:00 – 12.12. 08:05 Starlink',style:{color:'#94a3b8'}}),E('div',{text:'13.12. 09:00 – 13.12. 09:02 Starlink',style:{color:o.histOpen?'#f59e0b':'#94a3b8'}})]);hist._zi=1;
var card=E('div',{cls:'card'},[E('div',{cls:'title',text:'🌐 Internet'}),split,row,st,hist,E('div',{cls:'small',text:'Stand 19.12.2026 03:00:00',style:{color:'#ef4444'}})]);
card.setAttribute('data-zi','pi.internet');return card}
var PI=CFG.pi;Q['pi.internet']={s:PI.q||[],c:PI.qc||[],t:PI.qt||[],y:PI.qy||[]};
function T(name,card,want){TILE=card;var had=card.hasAttribute('data-zo');var got;try{got=prob(card)}catch(e){got='EXC '+e}
if(card.hasAttribute('data-zo')!==had){fail.push(name+': data-zo nicht wiederhergestellt');return}
if(got===want)ok++;else fail.push(name+': erwartet "'+want+'", bekommen "'+got+'"')}
T('Internet normal (versteckte rote gemessen-Zeile, roter Pfeil, graues Starlink, Historie)',inet(),'');
T('Internet normal zugeklappt',(function(){var c=inet();return c})(),'');
T('Internet aufgeklappt',(function(){var c=inet();c.setAttribute('data-zo','1');return c})(),'');
T('Historie mit offenem orangem Wechsel, DSL ok',inet({histOpen:true}),'');
T('Starlink aktiv (#f59e0b, DSL rot) -> gelb',inet({starlink:true}),'yellow');
T('offline -> rot',inet({offline:true}),'red');
// Starlink aktiv ohne rote DSL-Markierung -> reines gelb
T('Starlink aktiv, DSL grau -> gelb',(function(){var c=inet({starlink:true});c.querySelector('#inet-split').children[0].children.forEach(function(s){s.style.color='#94a3b8'});return c})(),'yellow');
Q['x.t']={s:['.usv-rot','.usv-gelb'],c:['.card > .big','.card > .small','.card > .row *'],t:[['.card > .row','offline']],y:[]};
function gen(kids,cls){var c=E('div',{cls:'card'+(cls?' '+cls:'')},[E('div',{cls:'title',text:'X'})].concat(kids));c.setAttribute('data-zi','x.t');return c}
T('versteckt rot -> nichts',gen([E('div',{cls:'big',text:'Fehler',style:{color:'#ef4444',display:'none'}})]),'');
T('visibility hidden rot -> nichts',gen([E('div',{cls:'big',text:'Fehler',style:{color:'#ef4444',visibility:'hidden'}})]),'');
T('versteckter Vorfahre -> nichts',gen([E('div',{style:{display:'none'}},[E('div',{cls:'hint red',text:'x'})])]),'');
T('veralteter Zeitstempel rot -> nichts',gen([E('div',{cls:'small',text:'Aktualisiert 19.12.2026 03:00:00',style:{color:'#ef4444'}})]),'');
T('Uhrzeit HH:MM:SS gelb -> nichts',gen([E('div',{cls:'small',text:'09:12:33',style:{color:'#eab308'}})]),'');
T('big rot sichtbar -> rot',gen([E('div',{cls:'big',text:'KRITISCH',style:{color:'#ef4444'}})]),'red');
T('big gelb -> gelb',gen([E('div',{cls:'big',text:'erhöht',style:{color:'#eab308'}})]),'yellow');
T('gelb + rot -> rot',gen([E('div',{cls:'big',text:'erhöht',style:{color:'#eab308'}}),E('div',{cls:'hint red',text:'Alarm'})]),'red');
T('rot vor gelb (Reihenfolge umgekehrt)',gen([E('div',{cls:'hint red',text:'Alarm'}),E('div',{cls:'warn',text:'w'})]),'red');
T('accent-yellow -> gelb',gen([],'accent-yellow'),'yellow');
T('accent-red -> rot',gen([],'accent-red'),'red');
T('accent-yellow + rot -> rot',gen([E('div',{cls:'big',text:'x',style:{color:'#ef4444'}})],'accent-yellow'),'red');
T('.hint.yellow -> gelb',gen([E('div',{cls:'hint yellow',text:'x'})]),'yellow');
T('.warn -> gelb',gen([E('span',{cls:'warn',text:'x'})]),'yellow');
T('.warn versteckt -> nichts',gen([E('span',{cls:'warn',text:'x',style:{display:'none'}})]),'');
T('usv-gelb -> gelb',gen([E('div',{cls:'usv-gelb',text:'x'})]),'yellow');
T('usv-rot -> rot',gen([E('div',{cls:'usv-rot',text:'x'})]),'red');
T('Text offline sichtbar -> rot',gen([E('div',{cls:'row',text:'Feeder offline'})]),'red');
T('Text offline versteckt -> nichts',gen([E('div',{cls:'row',text:'Feeder offline',style:{display:'none'}})]),'');
T('Problem im zugeklappten Zusatz -> zaehlt',(function(){var b=E('div',{cls:'hint red',text:'Alarm'});b._zi=1;return gen([b])})(),'red');
T('legende rot ohne Regel -> nichts',gen([E('span',{cls:'legend',text:'●',style:{color:'#ef4444'}})]),'');
T('alles normal -> nichts',gen([E('div',{cls:'big',text:'OK',style:{color:'#22c55e'}})]),'');
// Klapp-Logik unveraendert vorhanden
['function soll(t,p)','if(v===0)return false','function tog(t)','function setO(t,o)','post({p:P,k:key(t),o:o?1:0})',"t.setAttribute('data-zp','1')","p==='red'?'r':'y'"].forEach(function(s){if(SRC.indexOf(s)>=0)ok++;else fail.push('Klapp-Logik fehlt: '+s)});
if(/\.zi-b\[data-p=y\]::after\{color:#eab308\}/.test(CFG.css)&&/\.zi-b\[data-p\]::after\{content:"!";color:#ef4444/.test(CFG.css))ok++;else fail.push('CSS gelb/rot fehlt');
console.log(JSON.stringify({ok:ok,fail:fail}));
"""


def js_tests(ordner, tmpdir):
    """-> (ok_anzahl, fehlerliste, info)"""
    node = shutil.which("node")
    daten = js_aus_modul(ordner)
    jsdatei = os.path.join(tmpdir, "zi.js")
    with open(jsdatei, "w", encoding="utf-8") as f:
        f.write(daten["js"])
    if not node:
        fehl = []
        for s in ("function zvis(", "function zzeit(", "return yel?'yellow':''", "245, 158, 11", "p==='red'?'r':'y'", "function soll(t,p)"):
            if s not in daten["js"]:
                fehl.append("JS fehlt: " + s)
        return 6 - len(fehl), fehl, "node fehlt - nur Textpruefung"
    r = subprocess.run([node, "--check", jsdatei], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        return 0, ["node --check: " + (r.stderr or "")[-400:]], "node"
    h = os.path.join(tmpdir, "harness.js")
    cfg = os.path.join(tmpdir, "cfg.json")
    with open(h, "w", encoding="utf-8") as f:
        f.write(JS_HARNESS)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"css": daten["css"], "pi": daten["pi"]}, f)
    r = subprocess.run([node, h, jsdatei, cfg], capture_output=True, text=True, timeout=60)
    try:
        res = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception:
        return 0, ["Harness: " + ((r.stdout or "") + (r.stderr or ""))[-600:]], "node"
    return res["ok"] + 1, res["fail"], "node --check ok + Mini-DOM"


# ------------------------------------------------------------------ Selbsttest
def selftest(quelle):
    ok, fehl = 0, []

    def chk(bed, text):
        nonlocal ok
        if bed:
            ok += 1
        else:
            fehl.append(text)

    src = os.path.join(quelle, DATEI)
    if not os.path.isfile(src):
        print("SELFTEST FEHLER: %s fehlt" % src)
        return 1
    with tempfile.TemporaryDirectory(prefix="zi-alertfix-") as td:
        ziel = os.path.join(td, DATEI)
        shutil.copy2(src, ziel)
        os.chmod(ziel, 0o640)
        st0 = os.stat(ziel)
        with open(ziel, encoding="utf-8") as f:
            alt = f.read()
        schon = MARKER in alt
        chk(True, "")
        if not schon:
            for a, n in ((A_CSS_ALT, "CSS"), (A_RULE_ALT, "Regel"), (A_Q_ALT, "q"), (A_CHK_ALT, "chk"), (PROB_START, "prob")):
                chk(alt.count(a) == 1, "Anker %s nicht genau 1x" % n)
        try:
            neu = patch_text(alt)
            chk(True, "")
        except Exception as e:
            print("SELFTEST FEHLER: %s" % e)
            return 1
        chk(schon or neu != alt, "Patch aendert nichts")
        chk(neu.count(MARKER) >= 4, "Marker fehlt")
        chk("return true" not in neu[neu.find("function prob2"):neu.find("function prob(t)")], "prob2 liefert noch true")
        atomar_schreiben(ziel, neu, st0)
        chk(eigentum_ok(ziel, st0), "Eigentuemer/Modus nicht erhalten")
        k, info = kompiliert(ziel)
        chk(k, "Syntax: " + info)
        m, info = modul_selbsttest(td)
        chk(m, "zusatzinfo.selbsttest: " + info)
        # Idempotenz
        with open(ziel, encoding="utf-8") as f:
            jetzt = f.read()
        chk(patch_text(jetzt) == jetzt, "nicht idempotent")
        atomar_schreiben(ziel, patch_text(jetzt), st0)
        with open(ziel, encoding="utf-8") as f:
            chk(f.read() == jetzt, "2. Lauf veraendert Datei")
        chk(eigentum_ok(ziel, st0), "Eigentuemer/Modus nach 2. Lauf")
        try:
            jok, jfehl, jinfo = js_tests(td, td)
        except Exception as e:
            jok, jfehl, jinfo = 0, ["JS-Test: %s: %s" % (type(e).__name__, e)], "-"
        ok += jok
        fehl += jfehl
    print("SELFTEST %s: %d ok, %d Fehler (%s; Quelle %s%s)" % ("OK" if not fehl else "FEHLER", ok, len(fehl), jinfo, quelle,
                                                           ", bereits gepatcht" if schon else ""))
    for x in fehl:
        print("  - " + x)
    return 0 if not fehl else 1


# ------------------------------------------------------------------ Live-Lauf
def sudo_prefix():
    return [] if os.geteuid() == 0 else ["sudo", "-n"]


def dash_port(ordner):
    """Wie fullcheck.sh: nur die Zeile PORT=<Zahl> aus config.py, sonst 5000 (8080 ist Kiwix, 8000 ist nicht das Dashboard)."""
    try:
        import re
        with open(os.path.join(ordner, "config.py"), encoding="utf-8", errors="replace") as f:
            for z in f:
                m = re.match(r"^\s*PORT\s*=\s*([0-9]+)", z)
                if m:
                    return int(m.group(1))
    except Exception:
        pass
    return 5000


def http_code(pfad, port=5000, timeout=15):
    try:
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, pfad), headers={"User-Agent": "zi-alertfix"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


BOOT_MAX = 120


def dienst_neu(seit, ordner=DEFAULT_DIR):
    port = dash_port(ordner)
    t0 = time.time()
    try:
        r = subprocess.run(sudo_prefix() + ["systemctl", "restart", DIENST], capture_output=True, text=True, timeout=90)
        if r.returncode != 0:
            return False, "Neustart: " + (r.stderr or "").strip()[-200:]
    except Exception as e:
        return False, "Neustart: %s" % e
    boot = None
    while time.time() - t0 < BOOT_MAX:
        time.sleep(3)
        if http_code("/", port, 10) == 200:
            boot = time.time() - t0
            break
    codes = {p: http_code(p, port, 30) for p in ENDPUNKTE}
    tb = -1
    try:
        r = subprocess.run(sudo_prefix() + ["journalctl", "-u", DIENST, "--since", seit, "--no-pager", "-o", "cat"],
                           capture_output=True, text=True, timeout=60)
        tb = (r.stdout or "").count("Traceback")
    except Exception:
        pass
    gut = boot is not None and all(c == 200 for c in codes.values()) and tb == 0
    return gut, "Port %d, Boot %s, HTTP %s, Tracebacks %s" % (
        port, ("%.0f s" % boot) if boot is not None else ("> %d s" % BOOT_MAX),
        " ".join("%s=%s" % kv for kv in codes.items()), tb)


def apply(ordner):
    pfad = os.path.join(ordner, DATEI)
    try:
        st0 = os.stat(pfad)
        with open(pfad, encoding="utf-8") as f:
            alt = f.read()
    except Exception as e:
        print("FEHLER: %s nicht lesbar: %s" % (pfad, e))
        return 1
    if MARKER in alt:
        print("%s: bereits gepatcht (%s) - nichts zu tun" % (DATEI, MARKER))
        return 0
    try:
        neu = patch_text(alt)
    except Exception as e:
        print("FEHLER: %s - nichts geaendert" % e)
        return 1
    # Vorpruefung auf Kopie
    try:
        with tempfile.TemporaryDirectory(prefix="zi-alertfix-") as td:
            with open(os.path.join(td, DATEI), "w", encoding="utf-8") as f:
                f.write(neu)
            k, info = kompiliert(os.path.join(td, DATEI))
            if not k:
                print("FEHLER Syntax: %s - nichts geaendert" % info)
                return 1
            m, info = modul_selbsttest(td)
            if not m:
                print("FEHLER Modul-Selbsttest: %s - nichts geaendert" % info)
                return 1
    except Exception as e:
        print("FEHLER Vorpruefung: %s - nichts geaendert" % e)
        return 1
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(os.path.dirname(os.path.abspath(ordner)), "prepper-patch-backups")
    try:
        os.makedirs(bdir, exist_ok=True)
        try:
            os.chown(bdir, st0.st_uid, st0.st_gid)
        except Exception:
            pass
        bak = os.path.join(bdir, "%s.%s.%s.bak" % (DATEI, MARKER, stamp))
        shutil.copy2(pfad, bak)
        try:
            os.chown(bak, st0.st_uid, st0.st_gid)
        except Exception:
            pass
    except Exception as e:
        print("FEHLER Sicherung: %s - nichts geaendert" % e)
        return 1
    seit = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        atomar_schreiben(pfad, neu, st0)
        if not eigentum_ok(pfad, st0):
            raise PatchFehler("Eigentuemer/Modus abweichend")
    except Exception as e:
        print("FEHLER Schreiben: %s - stelle zurueck" % e)
        try:
            atomar_schreiben(pfad, alt, st0)
        except Exception as e2:
            print("RUECKSICHERUNG FEHLGESCHLAGEN: %s (Sicherung: %s)" % (e2, bak))
        return 1
    gut, info = dienst_neu(seit, ordner)
    if not gut:
        print("FEHLER nach Neustart (%s) - stelle zurueck" % info)
        try:
            atomar_schreiben(pfad, alt, st0)
            g2, i2 = dienst_neu(time.strftime("%Y-%m-%d %H:%M:%S"), ordner)
            print("Zurueckgestellt: %s" % i2)
        except Exception as e2:
            print("RUECKSICHERUNG FEHLGESCHLAGEN: %s (Sicherung: %s)" % (e2, bak))
        return 1
    print("OK %s: %s gepatcht, Sicherung %s, %s" % (MARKER, DATEI, bak, info))
    return 0


def main(argv):
    try:
        ordner = DEFAULT_DIR
        if "--dir" in argv:
            ordner = argv[argv.index("--dir") + 1]
        if "--selftest" in argv:
            return selftest(ordner)
        return apply(ordner)
    except Exception as e:
        print("FEHLER: %s: %s" % (type(e).__name__, e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
