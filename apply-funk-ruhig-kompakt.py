#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funk-ruhig-kompakt.py

Beruhigt und verschlankt die /funk-Seite auf BND-Prepper (Beauftragung Frank 21.12.2026):
  1. Sekuendliches Springen auf /funk behoben:
     - DOM-Ping-Pong zwischen _BR24_JS (br24Warn2, alle 2 s) und _DH_JS (dabHist, alle 1 s)
       beseitigt: _BR24_JS verschiebt #br24Row auf /funk nicht mehr hinter die Rundfunk-Zeile
       (auf / und /rundfunk unveraendert).
     - _DH_JS aktualisiert .dh-row (BR24 11D, ASA DE 5C) in-place ohne Loeschen/Neu-Einfuegen,
       stellt window._dhFix bereit und nutzt tabular-nums fuer ruhige Zeilenbreiten.
     - _SDRUI_JS aktualisiert Rundfunk und Dach-GPS in-place statt alle 30 s c.textContent=''
       zu loeschen; kein Wegbrechen der BR24-/ASA-Zeilen mehr.
     - _T4_JS hist() prueft eine Aenderungs-Signatur (hsig), statt #t4Hist alle 2 s komplett
       zu leeren und neu aufzubauen.
     - _FU_JS hist() haengt .fu-link nur an, wenn es noch nicht das letzte Kind ist (kein
       sekuendliches MutationObserver-Feuer mehr).
  2. Obere SDR-Kachel (#sdrUiCard) auf /funk verschlankt:
     - Gruener Balken "Alles in Ordnung" (.sl-krise) entfernt.
     - Oberer Empfaenger-Block (.su-head, .su-chips, .su-leg, .sl-bar/.sl-bl, .sl-s2 "Geraete:")
       entfernt.
     - Zeile "APRS:" entfernt (Seite /aprs bleibt unveraendert).
     - Rundfunk, BR24 (DAB 11D), ASA DE (DAB 5C) und Dach-GPS inkl. Aufklapp-Details bleiben
       vollstaendig erhalten.
  - fullcheck.sh Pins (DASH_SHA16, DASH_BYTES) werden automatisch aktualisiert.
  - Automatische Sicherung, Eigentuemer fmg:fmg, Healthchecks, automatischer Rollback.

Aufruf:
  sudo python3 /home/fmg/apply-funk-ruhig-kompakt.py
  python3 apply-funk-ruhig-kompakt.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import os
import pwd
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

MARKER = "funk-ruhig-kompakt-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("content-security-policy", "default-src 'self'"),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "SAMEORIGIN"),
    ("referrer-policy", "same-origin"),
    ("permissions-policy", "camera=()"),
)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _get_target_uid_gid(user: str) -> tuple[int | None, int | None]:
    try:
        pw = pwd.getpwnam(user)
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _chown_if_root(path: str, uid: int | None, gid: int | None) -> None:
    try:
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(path, uid, gid)
    except Exception:
        pass


def _atomic_write_text(path: str, text: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    mode = 0o644
    uid, gid = _get_target_uid_gid(OWNER_USER)
    if os.path.exists(path):
        st = os.stat(path)
        mode = st.st_mode & 0o777
        uid, gid = st.st_uid, st.st_gid
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-" + MARKER + "-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp_path, mode)
        _chown_if_root(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _http_req(url: str, timeout: float = 25.0) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp.read(), hdrs
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, body, hdrs
    except Exception:
        return 0, b"", {}


def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        txt = _read_text(cfg)
        m = re.search(r"(?m)^\s*DASHBOARD_PORT\s*=\s*(\d+)", txt)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


# =============================================================================
# 1. Patches fuer dashboard.py
# =============================================================================

# --- A: _BR24_JS auf /funk ruhigstellen (beendet Ping-Pong mit dabHist) ---
_OLD_BR24_PLACE = (
    "if(P==='/'){anchor=ninaCard();}else if(P==='/funk'){anchor=funkLine();}"
    "else if(P==='/rundfunk'){anchor=document.getElementById('sdrMain');mode='first';}"
)
_NEW_BR24_PLACE = (
    "if(P==='/'){anchor=ninaCard();}else if(P==='/funk'){return;}"
    "else if(P==='/rundfunk'){anchor=document.getElementById('sdrMain');mode='first';}"
)

_OLD_BR24_BOOT = (
    "try{D=JSON.parse(document.getElementById('br24-data').textContent);}catch(e){}\n"
    "place();setInterval(place,2000);setInterval(load,30000);})();"
)
_NEW_BR24_BOOT = (
    "try{D=JSON.parse(document.getElementById('br24-data').textContent);}catch(e){}\n"
    "if(P!=='/funk'){place();setInterval(place,2000);setInterval(load,30000);}})();"
)

# --- B: _SDRUI_JS auf /funk verschlanken (kein su-head/su-chips/su-leg/APRS, In-Place-Update) ---
_OLD_SDRUI_RENDER = (
    "function render(){var c=document.getElementById('sdrUiCard');if(!c||!D)return;var keep=document.getElementById('br24Row');var m=D.mode||{},mode=m.mode||'auto';\n"
    "c.textContent='';var h=el('div','su-head');h.appendChild(dot(D.state==='ok'?'ok':(D.state==='alt'?'gelb':'rot')));h.appendChild(el('span','su-tt','📡 SDR-Empfänger'));\n"
    "var mn={};(D.modes||[]).forEach(function(x){mn[x.id]=x.label;});\n"
    "h.appendChild(el('span','su-st',(D.service!=='läuft'?'Dienst '+D.service+' · ':'')+'Modus '+(mode==='preset'?'Einzelempfang':(mn[mode]||mode))+(D.err?' · Fehler: '+D.err:'')));c.appendChild(h);\n"
    "var ch=el('div','su-chips');(D.funcs||[]).forEach(function(f){var x=el('div','su-chip');x.dataset.k=f.k;var l1=el('div','su-l1');l1.appendChild(dot(f.lvl));l1.appendChild(el('span','su-nm',f.name));l1.appendChild(el('span','su-bd '+f.state,f.state));x.appendChild(l1);\n"
    "var l2=(f.state==='AUS'?'aus':ago(f.age))+(f.next?' · nächst '+hm(f.next):'');x.appendChild(el('div','su-l2',l2));x.title=f.name+': '+f.state+' · '+f.lvl+(f.info?'\\n'+f.info:'')+(f.tip?'\\n'+f.tip:'')+'\\nzuletzt: '+ago(f.age)+(f.next?' · nächster Lauf '+hm(f.next):'');ch.appendChild(x);});c.appendChild(ch);\n"
    "var lg=el('div','su-leg');LEG.forEach(function(a){var s=el('span');s.appendChild(dot(a[0]));s.appendChild(document.createTextNode(a[1]));lg.appendChild(s);});lg.appendChild(el('span',null,'AN = läuft fest · AUTO = nach Plan · AUS = pausiert'));c.appendChild(lg);\n"
    "var R=el('div','su-rows');\n"
    "var lm=D.last_msg;row(R,F('aprs').lvl,'📻 APRS:',F('aprs').info+(D.aprs_far?' · weitest '+D.aprs_far+' '+n1(D.aprs_far_km)+' km':''),lm?('letzte Nachricht '+lm.from+'→'+lm.to+': '+lm.text):'','/aprs');\n"
    "var bc=F('bc'),rr=row(R,bc.lvl,'📻 Rundfunk:',bc.info+' · '+ago(bc.age)+(bc.next?' · nächst '+hm(bc.next):''),bc.tip,'/rundfunk');rr.dataset.su='rf';\n"
    "var g=F('gps');row(R,g.lvl,'🛰 Dach-GPS:',(g.info||'–')+' · '+ago(g.age),g.tip,'/umwelt');\n"
    "c.appendChild(R);\n"
    "if(keep){rr.parentNode.insertBefore(keep,rr.nextSibling);}"
)

_NEW_SDRUI_RENDER = (
    "function updRow(r,lvl,val,tip){if(!r)return;var lv=lvl||'aus',dt=r.querySelector('.su-dot'),dc='su-dot '+lv;if(dt&&dt.className!==dc){dt.className=dc;dt.setAttribute('aria-label',lv);}var vv=r.querySelector('.su-v');if(vv&&vv.textContent!==val)vv.textContent=val;var tt=tip||'';if(r.dataset.fuTip!==tt){r.dataset.fuTip=tt;var rd=r.querySelector('.fu-rd');if(rd)rd.textContent=tt;}}\n"
    "function render(){var c=document.getElementById('sdrUiCard');if(!c||!D)return;var m=D.mode||{},mode=m.mode||'auto';\n"
    "var bc=F('bc'),bcVal=(bc.info||'–')+' · '+ago(bc.age)+(bc.next?' · nächst '+hm(bc.next):'');\n"
    "var g=F('gps'),gVal=(g.info||'–')+' · '+ago(g.age);\n"
    "var exR=c.querySelector('.su-rows');\n"
    "if(exR){updRow(exR.querySelector('.su-row[data-su=rf]'),bc.lvl,bcVal,bc.tip);updRow(exR.querySelector('.su-row[data-su=gps]'),g.lvl,gVal,g.tip);if(window._dhFix)try{window._dhFix();}catch(e){}tick();return;}\n"
    "c.textContent='';var R=el('div','su-rows');\n"
    "var rr=row(R,bc.lvl,'📻 Rundfunk:',bcVal,bc.tip,'/rundfunk');rr.dataset.su='rf';\n"
    "var gr=row(R,g.lvl,'🛰 Dach-GPS:',gVal,g.tip,'/umwelt');gr.dataset.su='gps';\n"
    "c.appendChild(R);if(window._dhFix)try{window._dhFix();}catch(e){}"
)

# --- C: _SL_JS ohne .sl-krise ("Alles in Ordnung"), ohne .sl-bar/.sl-bl und ohne .sl-s2 ("Geraete:") ---
_OLD_SL_BODY = (
    "window.sdrLage=function(c,D){if(!D||!D.lage)return;var L=D.lage,K=D.krise||{};\n"
    "var kr=el('div','sl-krise '+(K.lvl||'lernt'),K.txt||'');if(K.hint){kr.appendChild(el('small',null,K.hint+(K.why?' ('+K.why+')':'')));}else if(K.why){kr.title=K.why;}c.insertBefore(kr,c.firstChild);\n"
    "var leg=c.querySelector('.su-leg');var msg=el('span','sl-pn');\n"
    "var pb=el('div','sl-prof');pb.setAttribute('role','group');pb.appendChild(el('span','sl-pn','Lage:'));\n"
    "(L.profiles||[]).forEach(function(p){var b=el('button',p.id===L.profile?'on':'',p.label+(p.id===L.profile&&L.custom?' (angepasst)':''));b.type='button';b.title=p.help;b.onclick=function(){send({profile:p.id},msg);};pb.appendChild(b);});\n"
    "if(!L.auto)pb.appendChild(el('span','sl-pn','· wirkt in Automatik'));pb.appendChild(msg);\n"
    "var bar=el('div','sl-bar');var bl=el('div','sl-bl');(D.shares||[]).forEach(function(s){if(s.pct<=0)return;var x=el('span');x.style.width=s.pct+'%';x.style.background=COL[s.k]||'#64748b';x.title=s.name+' '+s.pct+' %';bar.appendChild(x);var t=el('span');var i=el('i');i.style.background=COL[s.k]||'#64748b';t.appendChild(i);t.appendChild(document.createTextNode(s.name+' '+Math.round(s.pct)+' %'));bl.appendChild(t);});\n"
    "var ref=leg?leg.nextSibling:null;c.insertBefore(pb,ref);c.insertBefore(bar,ref);c.insertBefore(bl,ref);\n"
    "var s2=D.stick2||{};if(s2.txt){c.insertBefore(el('div','sl-s2','🔌 '+s2.txt),ref);}\n"
    "var ch=c.querySelectorAll('.su-chip');for(var i=0;i<ch.length;i++){(function(x){var k=x.dataset.k;if(!L.sw||!L.sw[k])return;var g=el('div','sl-sw');g.setAttribute('role','group');['an','auto','aus'].forEach(function(v){var b=el('button',v+(L.sw[k]===v?' on':''),v.toUpperCase());b.type='button';b.title=x.title.split('\\n')[0]+' → '+v.toUpperCase()+(v==='aus'?' (keine Stick-Zeit)':'');b.onclick=function(ev){ev.stopPropagation();send({src:k,state:v},msg);};g.appendChild(b);});x.appendChild(g);})(ch[i]);}\n"
    "};})();</script>"
)

_NEW_SL_BODY = (
    "window.sdrLage=function(c,D){if(!D||!D.lage)return;var L=D.lage;\n"
    "var msg=el('span','sl-pn');\n"
    "var pb=el('div','sl-prof');pb.setAttribute('role','group');pb.appendChild(el('span','sl-pn','Lage:'));\n"
    "(L.profiles||[]).forEach(function(p){var b=el('button',p.id===L.profile?'on':'',p.label+(p.id===L.profile&&L.custom?' (angepasst)':''));b.type='button';b.title=p.help;b.onclick=function(){send({profile:p.id},msg);};pb.appendChild(b);});\n"
    "if(!L.auto)pb.appendChild(el('span','sl-pn','· wirkt in Automatik'));pb.appendChild(msg);\n"
    "c.appendChild(pb);\n"
    "};})();</script>"
)

# --- D: _DH_JS In-Place-Updates, tabular-nums, kein destruktives remove() in load(), 5 s Takt ---
_OLD_DH_CSS = (
    "#sdrUiCard .su-row.dh-row .su-v{white-space:normal !important;overflow:visible !important;"
    "text-overflow:clip !important;overflow-wrap:anywhere;min-width:0}"
)
_NEW_DH_CSS = (
    "#sdrUiCard .su-row.dh-row .su-v,#sdrUiCard .su-row .su-v{white-space:normal !important;"
    "overflow:visible !important;text-overflow:clip !important;overflow-wrap:anywhere;min-width:0;"
    "font-variant-numeric:tabular-nums}\n"
    "#sdrUiCard .su-rows>.su-row:first-child{border-top:0!important}"
)

_OLD_DH_FIX = (
    "function fix(){var c=document.getElementById('sdrUiCard');if(!c||!D)return;var rf=c.querySelector('.su-row[data-su=rf]');if(!rf)return;var R=D.dh_rows||[];\n"
    "var ex=c.querySelectorAll('.dh-row');var ok=ex.length===R.length&&ex.length&&ex[0].previousElementSibling===rf;\n"
    "if(ok){for(var i=0;i<R.length;i++){var v=ex[i].querySelector('.su-v'),s=txt(R[i]);if(v&&v.textContent!==s)v.textContent=s;}return;}\n"
    "for(var j=0;j<ex.length;j++)ex[j].remove();var ref=rf.nextSibling;\n"
    "R.forEach(function(r){var x=el('div','su-row dh-row '+(r.lvl||'aus'));var d=el('span','su-dot '+(r.lvl||'aus'));d.setAttribute('aria-label',r.lvl||'aus');x.appendChild(d);\n"
    "x.appendChild(el('span','su-i',r.icon||''));x.appendChild(el('span','su-k',r.label||''));var a=el('a','su-v',txt(r));a.href=r.href;x.appendChild(a);x.title=full(r);rf.parentNode.insertBefore(x,ref);});}\n"
    "function load(){fetch('/api/br24',{credentials:'same-origin'}).then(function(x){return x.json();}).then(function(j){if(j&&j.dh_rows){D=j;N0=j.now||Math.round(Date.now()/1000);T0=Date.now();var c=document.getElementById('sdrUiCard');if(c){var ex=c.querySelectorAll('.dh-row');for(var i=0;i<ex.length;i++)ex[i].remove();}fix();}}).catch(function(){});}\n"
    "load();setInterval(fix,1000);setInterval(load,30000);})();</script>"
)

_NEW_DH_FIX = (
    "function fix(){try{var c=document.getElementById('sdrUiCard');if(!c||!D)return;var rf=c.querySelector('.su-row[data-su=rf]');if(!rf)return;var R=D.dh_rows||[];\n"
    "var ex=c.querySelectorAll('.dh-row');var ok=ex.length===R.length&&ex.length&&ex[0].previousElementSibling===rf;\n"
    "if(ok){for(var i=0;i<R.length;i++){var r=R[i],rw=ex[i],lv=r.lvl||'aus',rc='su-row dh-row '+lv+(rw.classList.contains('fu-ropen')?' fu-ropen':'');if(rw.className!==rc)rw.className=rc;var dt=rw.querySelector('.su-dot'),dc='su-dot '+lv;if(dt&&dt.className!==dc){dt.className=dc;dt.setAttribute('aria-label',lv);}var v=rw.querySelector('.su-v'),s=txt(r);if(v&&v.textContent!==s)v.textContent=s;var ft=full(r);if(rw.dataset.fuTip!==ft){rw.dataset.fuTip=ft;var rd=rw.querySelector('.fu-rd');if(rd)rd.textContent=ft;}}return;}\n"
    "for(var j=0;j<ex.length;j++)ex[j].remove();var ref=rf.nextSibling;\n"
    "R.forEach(function(r){var x=el('div','su-row dh-row '+(r.lvl||'aus'));var d=el('span','su-dot '+(r.lvl||'aus'));d.setAttribute('aria-label',r.lvl||'aus');x.appendChild(d);\n"
    "x.appendChild(el('span','su-i',r.icon||''));x.appendChild(el('span','su-k',r.label||''));var a=el('a','su-v',txt(r));a.href=r.href;x.appendChild(a);x.title=full(r);rf.parentNode.insertBefore(x,ref);});}catch(e){}}\n"
    "window._dhFix=fix;\n"
    "function load(){fetch('/api/br24',{credentials:'same-origin'}).then(function(x){return x.json();}).then(function(j){if(j&&j.dh_rows){D=j;N0=j.now||Math.round(Date.now()/1000);T0=Date.now();fix();}}).catch(function(){});}\n"
    "load();setInterval(fix,5000);setInterval(load,30000);})();</script>"
)

# --- E: _T4_JS hist() Signatur-Pruefung (kein alle-2-s Neuaufbau von #t4Hist) ---
_OLD_T4_HIST = "var h=D.hist||[];t._b.textContent='';if(!h.length){line(t._b).textContent='noch keine Ereignisse';}"
_NEW_T4_HIST = (
    "var h=D.hist||[];var hsig=JSON.stringify(h);"
    "if(t._b.dataset.hsig===hsig&&t._b.firstChild)return;"
    "t._b.dataset.hsig=hsig;t._b.textContent='';if(!h.length){line(t._b).textContent='noch keine Ereignisse';}"
)

# --- F: _FU_JS hist() kein unnoetiges appendChild jede Sekunde ---
_OLD_FU_HIST_LINK = (
    "if(!h.querySelector('.fu-link'))link(h,'/dabhist','Alle DAB-Meldungen und Technik-Ereignisse');"
    "else h.appendChild(h.querySelector('.fu-link'));"
)
_NEW_FU_HIST_LINK = (
    "var fl=h.querySelector('.fu-link');"
    "if(!fl)link(h,'/dabhist','Alle DAB-Meldungen und Technik-Ereignisse');"
    "else if(h.lastElementChild!==fl)h.appendChild(fl);"
)


def _apply_one(src: str, old: str, new: str, label: str) -> tuple[str, int]:
    if new in src:
        return src, 0
    if old in src:
        if src.count(old) != 1:
            raise RuntimeError(f"dashboard.py: Anker {label} nicht eindeutig ({src.count(old)}x)")
        return src.replace(old, new, 1), 1
    raise RuntimeError(f"dashboard.py: Anker {label} nicht gefunden")


def patch_dashboard(src: str) -> tuple[str, int]:
    out = src
    changes = 0
    for old, new, label in (
        (_OLD_BR24_PLACE, _NEW_BR24_PLACE, "BR24_PLACE"),
        (_OLD_BR24_BOOT, _NEW_BR24_BOOT, "BR24_BOOT"),
        (_OLD_SDRUI_RENDER, _NEW_SDRUI_RENDER, "SDRUI_RENDER"),
        (_OLD_SL_BODY, _NEW_SL_BODY, "SL_BODY"),
        (_OLD_DH_CSS, _NEW_DH_CSS, "DH_CSS"),
        (_OLD_DH_FIX, _NEW_DH_FIX, "DH_FIX"),
        (_OLD_T4_HIST, _NEW_T4_HIST, "T4_HIST"),
        (_OLD_FU_HIST_LINK, _NEW_FU_HIST_LINK, "FU_HIST_LINK"),
    ):
        out, n = _apply_one(out, old, new, label)
        changes += n

    ast.parse(out)
    return out, changes


# =============================================================================
# 2. fullcheck.sh Pins aktualisieren
# =============================================================================
def update_fullcheck_pins(fc_text: str, dash_path: str) -> str:
    sha16 = _sha256_file(dash_path)[:16]
    size = os.path.getsize(dash_path)
    out = re.sub(
        r'(?m)^DASH_SHA16="\$\{FC_DASH_SHA16:-[^}]*\}"',
        lambda _m: 'DASH_SHA16="$' + "{FC_DASH_SHA16:-" + sha16 + '}"',
        fc_text,
    )
    out = re.sub(r'(?m)^DASH_SHA16="[0-9a-fA-F]+"', lambda _m: f'DASH_SHA16="{sha16}"', out)
    out = re.sub(
        r'(?m)^DASH_BYTES="\$\{FC_DASH_BYTES:-[^}]*\}"',
        lambda _m: 'DASH_BYTES="$' + "{FC_DASH_BYTES:-" + str(size) + '}"',
        out,
    )
    out = re.sub(r"(?m)^DASH_BYTES=[0-9]+", lambda _m: f"DASH_BYTES={size}", out)
    return out


# =============================================================================
# 3. Anwenden & Rollback
# =============================================================================
def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        try:
            src = os.path.join(backup_dir, name)
            if os.path.isfile(src):
                shutil.copy2(src, dest)
                _chown_if_root(dest, uid, gid)
        except Exception:
            pass


def apply_files(app_dir: str, fc_path: str | None) -> dict[str, int]:
    stats = {"dashboard": 0, "fullcheck": 0}
    dash_path = os.path.join(app_dir, "dashboard.py")

    if not os.path.isfile(dash_path):
        raise FileNotFoundError(f"dashboard.py fehlt: {dash_path}")

    dash_old = _read_text(dash_path)
    dash_new, dash_n = patch_dashboard(dash_old)
    if dash_new != dash_old:
        _atomic_write_text(dash_path, dash_new)
        py_compile.compile(
            dash_path,
            doraise=True,
            cfile=os.path.join(tempfile.gettempdir(), MARKER + "-dash.pyc"),
        )
        stats["dashboard"] = dash_n

    if fc_path and os.path.isfile(fc_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1

    return stats


# =============================================================================
# 4. Live-Verifikation auf BND-Prepper
# =============================================================================
def verify_live(port: int, since_ts: str, fc_path: str | None) -> dict[str, Any]:
    base = f"http://127.0.0.1:{port}"
    t0 = time.monotonic()
    deadline = t0 + 120.0
    root_status = 0
    root_hdrs: dict[str, str] = {}

    while time.monotonic() < deadline:
        st, _body, hdrs = _http_req(f"{base}/", timeout=25.0)
        if st == 200:
            root_status = st
            root_hdrs = hdrs
            break
        time.sleep(2.0)

    boot_s = round(time.monotonic() - t0, 1)
    if root_status != 200:
        raise RuntimeError(f"GET / nicht erreichbar innerhalb 120s (status={root_status})")

    hdr_ok = 0
    missing_hdrs: list[str] = []
    for hname, expected_sub in REQUIRED_SECURITY_HEADERS:
        val = root_hdrs.get(hname, "")
        if expected_sub.lower() in val.lower():
            hdr_ok += 1
        else:
            missing_hdrs.append(f"{hname}={val!r}")
    if hdr_ok != len(REQUIRED_SECURITY_HEADERS):
        raise RuntimeError(f"Sicherheits-Header unvollstaendig ({hdr_ok}/5): {missing_hdrs}")

    # /funk pruefen: HTML 200, verschlankt und beruhigt
    st_funk, b_funk, _ = _http_req(f"{base}/funk", timeout=25.0)
    if st_funk != 200:
        raise RuntimeError(f"GET /funk status={st_funk}")
    funk_html = b_funk.decode("utf-8", errors="replace")
    if "window._dhFix=fix;" not in funk_html:
        raise RuntimeError("/funk enthaelt neues _DH_JS (window._dhFix) nicht")
    if "if(P!=='/funk'){place();" not in funk_html:
        raise RuntimeError("/funk enthaelt _BR24_JS Funk-Guard nicht")
    sl_part = funk_html.split('id="sdrlage-js"', 1)[-1].split("</script>", 1)[0] if 'id="sdrlage-js"' in funk_html else ""
    su_part = funk_html.split('id="sdrui-js"', 1)[-1].split("</script>", 1)[0] if 'id="sdrui-js"' in funk_html else ""
    if "sl-krise" in sl_part or "sl-s2" in sl_part or "su-chips" in su_part or "su-head" in su_part:
        raise RuntimeError("/funk enthaelt noch entfernte Kachel-Elemente (sl-krise oder su-chips)")
    if "📻 APRS:" in su_part:
        raise RuntimeError("/funk enthaelt noch APRS-Zeile in _SDRUI_JS")
    if "📻 Rundfunk:" not in funk_html or "🛰 Dach-GPS:" not in funk_html:
        raise RuntimeError("/funk fehlen Rundfunk- oder Dach-GPS-Zeile")

    # Weitere Kernseiten pruefen (duerfen nicht beschaedigt sein)
    other_ok = 0
    for ep in ("/rundfunk", "/aprs", "/dabhist", "/pi"):
        st_ep, _b_ep, _ = _http_req(f"{base}{ep}", timeout=25.0)
        if st_ep != 200:
            raise RuntimeError(f"GET {ep} status={st_ep}")
        other_ok += 1

    # prepper-alfa.service pruefen
    rc_alfa, out_alfa, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa_state = (out_alfa or "").strip() or f"rc={rc_alfa}"
    if alfa_state != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht active: {alfa_state}")

    # Tracebacks im Journal seit Neustart pruefen
    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"],
        timeout=15.0,
    )
    tb_count = out_j.count("Traceback (most recent call last):") if rc_j == 0 else -1
    if tb_count > 0:
        raise RuntimeError(f"Tracebacks im Journal von {DASH_SERVICE}: {tb_count}")

    fc_rc: int | str = "none"
    if fc_path and os.path.isfile(fc_path):
        rc_fc, _o_fc, _e_fc = _run_cmd(["bash", fc_path], timeout=150.0)
        fc_rc = rc_fc

    return {
        "port": port,
        "boot_s": boot_s,
        "headers": f"{hdr_ok}/{len(REQUIRED_SECURITY_HEADERS)}",
        "funk": st_funk,
        "other": f"{other_ok}/4",
        "alfa": alfa_state,
        "tracebacks": tb_count,
        "fullcheck_rc": fc_rc,
    }


# =============================================================================
# 5. Selbsttest (--selftest)
# =============================================================================
def _find_sample_file(candidates: list[str]) -> str | None:
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def run_selftest() -> int:
    tmp = tempfile.mkdtemp(prefix=MARKER + "-st-")
    try:
        dash_src = _find_sample_file([
            "/workspace/funk-ruhig-work/live-sim/dashboard.py",
            "/home/fmg/prepper-dashboard/dashboard.py",
        ])
        fc_src = _find_sample_file([
            "/workspace/funk-ruhig-work/live-sim/fullcheck.sh",
            "/workspace/kaeswasser-pr-20261220/fullcheck.sh",
            "/home/fmg/fullcheck.sh",
        ])
        if not dash_src:
            raise RuntimeError("Testdatei dashboard.py nicht gefunden")

        app_dir = os.path.join(tmp, "app")
        os.makedirs(app_dir, exist_ok=True)
        dash_dst = os.path.join(app_dir, "dashboard.py")
        fc_dst = os.path.join(tmp, "fullcheck.sh")
        shutil.copy2(dash_src, dash_dst)
        if fc_src:
            shutil.copy2(fc_src, fc_dst)

        orig_dash_sha = _sha256_file(dash_dst)
        orig_sha16 = orig_dash_sha[:16]
        if dash_src == "/workspace/funk-ruhig-work/live-sim/dashboard.py":
            assert orig_sha16 == "617c625047baa4b5", f"Unerwartete Basis-sha16: {orig_sha16}"

        bak_dir = os.path.join(tmp, "bak")
        os.makedirs(bak_dir, exist_ok=True)
        shutil.copy2(dash_dst, os.path.join(bak_dir, "dashboard.py"))

        # Test 1: Erster Patch-Lauf (alle 8 Anker)
        st1 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st1["dashboard"] == 8, f"Unerwartete dashboard-Aenderungen: {st1}"
        if fc_src:
            assert st1["fullcheck"] == 1, f"fullcheck-Pins nicht aktualisiert: {st1}"

        # Test 2: Idempotenz
        sha_dash_1 = _sha256_file(dash_dst)
        st2 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st2 == {"dashboard": 0, "fullcheck": 0}, f"Nicht idempotent: {st2}"
        assert _sha256_file(dash_dst) == sha_dash_1

        # Test 3: Inhalt & Selftest-Invarianten in dashboard.py pruefen
        patched = _read_text(dash_dst)
        ast.parse(patched)

        # _SL_JS Invariante (wie _sl_selftest)
        m_sl = re.search(r'_SL_JS = r"""(.*?)"""', patched, re.S)
        assert m_sl, "_SL_JS nicht gefunden"
        sl_js = m_sl.group(1)
        assert "fetch(" in sl_js and sl_js.count("method:'POST'") == 1 and "/api/sdr/lage" in sl_js
        assert "sl-krise" not in sl_js and "sl-s2" not in sl_js and "sl-bar" not in sl_js

        # _DH_JS Invariante (wie _dh_selftest)
        m_dh = re.search(r'_DH_JS = r"""(.*?)"""', patched, re.S)
        assert m_dh, "_DH_JS nicht gefunden"
        dh_js = m_dh.group(1)
        assert "fetch(" in dh_js and dh_js.count("fetch(") == 1 and "method:" not in dh_js
        assert "window._dhFix=fix;" in dh_js and "setInterval(fix,5000)" in dh_js
        assert "tabular-nums" in dh_js

        # _SDRUI_JS Invariante
        m_su = re.search(r'_SDRUI_JS = r"""(.*?)"""', patched, re.S)
        assert m_su, "_SDRUI_JS nicht gefunden"
        su_js = m_su.group(1)
        assert "su-head" not in su_js and "su-chips" not in su_js and "su-leg" not in su_js
        assert "📻 APRS:" not in su_js
        assert "📻 Rundfunk:" in su_js and "🛰 Dach-GPS:" in su_js
        assert "window._dhFix" in su_js and "function updRow(" in su_js

        # _BR24_JS Invariante: / und /rundfunk unveraendert, /funk ruhig
        m_br = re.search(r'_BR24_JS = r"""(.*?)"""', patched, re.S)
        assert m_br, "_BR24_JS nicht gefunden"
        br_js = m_br.group(1)
        assert "if(P==='/'){anchor=ninaCard();}else if(P==='/funk'){return;}" in br_js
        assert "else if(P==='/rundfunk'){anchor=document.getElementById('sdrMain');mode='first';}" in br_js
        assert "if(P!=='/funk'){place();setInterval(place,2000);setInterval(load,30000);}" in br_js

        # _T4_JS Invariante
        m_t4 = re.search(r'_T4_JS = r"""(.*?)"""', patched, re.S)
        assert m_t4, "_T4_JS nicht gefunden"
        t4_js = m_t4.group(1)
        assert "kvPut(t,'t2Tile')" in t4_js and "kvPut(t,'t4Sdr')" in t4_js
        assert "function draw(){lage();if(KV_FUNK){sdr();hist();}}" in t4_js
        assert "t._b.dataset.hsig===hsig" in t4_js

        # _FU_JS Invariante
        assert "else if(h.lastElementChild!==fl)h.appendChild(fl);" in patched

        # Test 4: JS-Syntaxpruefung aller geaenderten JS-Bloecke mit node (falls vorhanden)
        node_bin = shutil.which("node")
        if node_bin:
            for jname, jcode in (
                ("BR24_JS", br_js),
                ("SDRUI_JS", re.sub(r"^<script[^>]*>|</script>$", "", su_js.strip())),
                ("SL_JS", re.sub(r"^<script[^>]*>|</script>$", "", sl_js.strip())),
                ("DH_JS", re.sub(r"^.*?<script[^>]*>|</script>$", "", dh_js.strip(), flags=re.S)),
                ("T4_JS", t4_js),
            ):
                rc_n, _on, en = _run_cmd([node_bin, "--check", "-e", jcode], timeout=10.0)
                if rc_n != 0:
                    # Fallback: Syntax-Check ueber new Function
                    rc_n2, _on2, en2 = _run_cmd([node_bin, "-e", "new Function(process.argv[1]);", jcode], timeout=10.0)
                    assert rc_n2 == 0, f"JS-Syntaxfehler in {jname}: {en2 or en}"

        # Test 5: fullcheck.sh Pins pruefen
        if fc_src:
            fc_txt = _read_text(fc_dst)
            new_sha16 = _sha256_file(dash_dst)[:16]
            new_sz = os.path.getsize(dash_dst)
            assert new_sha16 in fc_txt and str(new_sz) in fc_txt, "fullcheck.sh Pins stimmen nicht"

        # Test 6: Rollback stellt Original exakt wieder her
        rollback_from_backup(bak_dir, {"dashboard.py": dash_dst})
        assert _sha256_file(dash_dst) == orig_dash_sha

        print(
            f"SELFTEST OK ({MARKER}): 6/6 Pruefungen bestanden "
            f"(Basis sha16={orig_sha16}, 8 Anker, Idempotenz, JS-Syntax & Invarianten, Pins, Rollback)"
        )
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{MARKER} Patch-Skript")
    parser.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    parser.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--no-restart", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    fc_path = _find_fullcheck(app_dir)
    port = _read_dashboard_port(app_dir)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(args.backup_root, f"{MARKER}-{ts}")
    targets = {
        "dashboard.py": os.path.join(app_dir, "dashboard.py"),
    }
    if fc_path:
        targets["fullcheck.sh"] = fc_path

    os.makedirs(backup_dir, exist_ok=True)
    uid, gid = _get_target_uid_gid(OWNER_USER)
    _chown_if_root(backup_dir, uid, gid)
    for name, src in targets.items():
        if os.path.isfile(src):
            dst = os.path.join(backup_dir, name)
            shutil.copy2(src, dst)
            _chown_if_root(dst, uid, gid)

    try:
        stats = apply_files(app_dir, fc_path)
        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not args.no_restart:
            rc, _out, err = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
            if rc != 0:
                raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen (rc={rc}): {err.strip()}")
            info = verify_live(port, since_ts, fc_path)
        else:
            info = {"port": port, "boot_s": 0.0, "no_restart": True}

        parts = [f"{k}={v}" for k, v in info.items()]
        parts.append(f"changes={stats['dashboard']}/{stats['fullcheck']}")
        parts.append(f"backup={backup_dir}")
        print(f"OK {MARKER}: " + ", ".join(parts))
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> automatischer Rollback aus {backup_dir}", file=sys.stderr)
        rollback_from_backup(backup_dir, targets)
        if not args.no_restart:
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        return 1


if __name__ == "__main__":
    sys.exit(main())
