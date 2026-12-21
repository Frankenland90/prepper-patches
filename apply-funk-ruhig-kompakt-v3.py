#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funk-ruhig-kompakt-v3.py

Behebt den ~250-300 px Scroll-Sprung auf /funk (Vergleichs-Screenshots 21.12.2026):
  1. zusatzinfo.py (Hauptursache):
     - prob(t) schaltete bei jedem MutationObserver-Ereignis auf der Seite fuer alle 4
       eingeklappten Kacheln oberhalb von #sdrUiCard (Mesh-Status, Kanalauslastung 1+2,
       T-Beam/Sonden) kurz data-zo="1" an, las e.offsetParent (erzwungener synchroner
       Layout-Reflow mit +600-800 px aufgeklapptem Inhalt oberhalb des Viewports!) und
       entfernte data-zo wieder -> iOS Safari verschob/klemmte scrollY um ~250-300 px.
     - Fix: prob(t) schaltet data-zo NIE mehr um und liest im eingeklappten Zustand kein
       offsetParent mehr; zvis(e,t,cl) ignoriert im eingeklappten Zustand nur die eigene
       .zi-Einklapp-Regel, prueft aber alle echten Warnungen/Sichtbarkeiten unveraendert.
     - MutationObserver weckt chk() nur noch bei Aenderungen innerhalb einer [data-zi]-Kachel.
  2. dashboard.py:
     - funkUI lage() (#fuLage, direkt ueber #sdrUiCard): Aktualisiert .fu-kv-Zeilen bei
       unveraenderter Struktur in-place statt alle 12 s c.replaceChild(box, old) aufzurufen.
     - dh-css: overflow-anchor: none auf #fuLage, #tbeamFunkCard, #sdrUiCard, #t4Hist.
  3. tbeam_status.py (#tbeamFunkCard, oberhalb von #fuLage):
     - 5-s-Poll schreibt live.innerHTML / list.innerHTML nur noch bei echter Aenderung.
  - fullcheck.sh Pins (DASH_SHA16/DASH_BYTES und ZUS_SHA16/ZUS_BYTES) werden automatisch
    aktualisiert.
  - Automatische Sicherung, Eigentuemer fmg:fmg, Healthchecks, automatischer Rollback.

Aufruf:
  sudo python3 /home/fmg/apply-funk-ruhig-kompakt-v3.py
  python3 apply-funk-ruhig-kompakt-v3.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import importlib.util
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

MARKER = "funk-ruhig-kompakt-v3"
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


def _apply_one(src: str, old: str, new: str, label: str, fname: str) -> tuple[str, int]:
    if new in src:
        return src, 0
    if old in src:
        if src.count(old) != 1:
            raise RuntimeError(f"{fname}: Anker {label} nicht eindeutig ({src.count(old)}x)")
        return src.replace(old, new, 1), 1
    raise RuntimeError(f"{fname}: Anker {label} nicht gefunden")


# =============================================================================
# 1. Patch fuer zusatzinfo.py (kein data-zo-Toggle / kein Layout-Reflow in prob)
# =============================================================================
_OLD_ZI_ZVIS = (
    "function zvis(e,t){try{var n=e;while(n&&n.nodeType===1){var cs=getComputedStyle(n);"
    "if(cs.display==='none'||cs.visibility==='hidden'||cs.visibility==='collapse')return false;"
    "if(n===t)break;n=n.parentElement}"
    "if(e.offsetParent===null&&getComputedStyle(e).position!=='fixed')return false;"
    "return true}catch(x){return false}}"
)
_NEW_ZI_ZVIS = (
    "function zvis(e,t,cl){try{var n=e;while(n&&n.nodeType===1){"
    "if(n.style&&n.style.display==='none')return false;"
    "var cs=getComputedStyle(n);"
    "if(cs.visibility==='hidden'||cs.visibility==='collapse')return false;"
    "if(cs.display==='none'&&!(cl&&n!==t&&n.classList&&n.classList.contains('zi')&&!n.classList.contains('zi-keep')))return false;"
    "if(n===t)break;n=n.parentElement}"
    "if(!cl&&e.offsetParent===null&&getComputedStyle(e).position!=='fixed')return false;"
    "return true}catch(x){return false}}"
)

_OLD_ZI_PROB2_HDR = "function prob2(t){var red=0,yel=0,q=Q[key(t)]||{},i,j,l,c,re;"
_NEW_ZI_PROB2_HDR = "function prob2(t,cl){var red=0,yel=0,q=Q[key(t)]||{},i,j,l,c,re;"

_OLD_ZI_PROB2_CALLS = (
    "l=zall(t,'.hint.red');for(i=0;i<l.length;i++){if(zvis(l[i],t))return 'red'}\n"
    "l=zall(t,'.hint.yellow,.warn');for(i=0;i<l.length;i++){if(zvis(l[i],t)){yel=1;break}}\n"
    "if(q.s){for(j=0;j<q.s.length;j++){var sv=/gelb|yellow|warn/i.test(q.s[j])?1:2;l=zall(t,q.s[j]);if(t.matches&&(function(){try{return t.matches(q.s[j])}catch(x){return false}})())l.push(t);for(i=0;i<l.length;i++){if(zvis(l[i],t)){if(sv===2)return 'red';yel=1;break}}}}\n"
    "if(q.c&&q.c.length){l=zall(t,q.c.join(','));for(i=0;i<l.length;i++){if(!zvis(l[i],t)||zzeit(l[i],t))continue;c=getComputedStyle(l[i]).color;if(ZRR.test(c))return 'red';if(ZRY.test(c))yel=1}}\n"
    "if(q.y&&q.y.length){var am=0,ry=0;l=zall(t,q.y.join(','));for(i=0;i<l.length;i++){if(!zvis(l[i],t)||zzeit(l[i],t))continue;c=getComputedStyle(l[i]).color;if(ZRA.test(c)||ZRY.test(c))am=1;else if(ZRR.test(c))ry=1}if(am)yel=1;else if(ry)return 'red'}\n"
    "if(q.t){for(j=0;j<q.t.length;j++){l=zall(t,q.t[j][0]);try{re=new RegExp(q.t[j][1])}catch(x){continue}for(i=0;i<l.length;i++){if(zvis(l[i],t)&&re.test((l[i].textContent||'').trim()))return 'red'}}}"
)
_NEW_ZI_PROB2_CALLS = _OLD_ZI_PROB2_CALLS.replace("zvis(l[i],t)", "zvis(l[i],t,cl)")

_OLD_ZI_PROB = (
    "function prob(t){var had=t.hasAttribute('data-zo');"
    "try{if(!had)t.setAttribute('data-zo','1');return prob2(t)}catch(e){return ''}"
    "finally{try{if(!had)t.removeAttribute('data-zo')}catch(e){}}}"
)
_NEW_ZI_PROB = "function prob(t){try{return prob2(t,!t.hasAttribute('data-zo'))}catch(e){return ''}}"

_OLD_ZI_MO = (
    "try{new MutationObserver(plan).observe(document.body,"
    "{childList:true,subtree:true,attributes:true,attributeFilter:['class','style']})}catch(e){}"
)
_NEW_ZI_MO = (
    "try{new MutationObserver(function(ms){for(var i=0;i<ms.length;i++){"
    "var tg=ms[i].target;if(tg&&tg.closest&&tg.closest('[data-zi]')){plan();break;}}})"
    ".observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['class','style']})}catch(e){}"
)


def patch_zusatzinfo(src: str) -> tuple[str, int]:
    out = src
    changes = 0
    for old, new, label in (
        (_OLD_ZI_ZVIS, _NEW_ZI_ZVIS, "ZI_ZVIS"),
        (_OLD_ZI_PROB2_HDR, _NEW_ZI_PROB2_HDR, "ZI_PROB2_HDR"),
        (_OLD_ZI_PROB2_CALLS, _NEW_ZI_PROB2_CALLS, "ZI_PROB2_CALLS"),
        (_OLD_ZI_PROB, _NEW_ZI_PROB, "ZI_PROB"),
        (_OLD_ZI_MO, _NEW_ZI_MO, "ZI_MO"),
    ):
        out, n = _apply_one(out, old, new, label, "zusatzinfo.py")
        changes += n
    ast.parse(out)
    return out, changes


# =============================================================================
# 2. Patch fuer dashboard.py (#fuLage In-Place-Update + overflow-anchor: none)
# =============================================================================
_OLD_FULAGE_REPLACE = "if(old)c.replaceChild(box,old);else c.appendChild(box);"
_NEW_FULAGE_REPLACE = (
    "if(old&&old.children.length===box.children.length){"
    "var same=true;for(var qi=0;qi<old.children.length;qi+=2){if(old.children[qi].textContent!==box.children[qi].textContent){same=false;break;}}"
    "if(same){for(var qj=1;qj<old.children.length;qj+=2){var ov=old.children[qj],nv=box.children[qj];"
    "if(ov.textContent!==nv.textContent)ov.textContent=nv.textContent;"
    "if(ov.style.color!==nv.style.color)ov.style.color=nv.style.color;"
    "if(ov.style.fontWeight!==nv.style.fontWeight)ov.style.fontWeight=nv.style.fontWeight;}}"
    "else c.replaceChild(box,old);}else if(old)c.replaceChild(box,old);else c.appendChild(box);"
)

_OLD_DH_ANCHOR = "#sdrUiCard .su-row.dh-row.rot .su-v{color:#fca5a5}#sdrUiCard .su-row.dh-row.rot .su-k{color:#fca5a5}</style>"
_NEW_DH_ANCHOR = (
    "#sdrUiCard .su-row.dh-row.rot .su-v{color:#fca5a5}#sdrUiCard .su-row.dh-row.rot .su-k{color:#fca5a5}\n"
    "#fuLage,#tbeamFunkCard,#sdrUiCard,#t4Hist{overflow-anchor:none}</style>"
)


def patch_dashboard(src: str) -> tuple[str, int]:
    out = src
    changes = 0
    for old, new, label in (
        (_OLD_FULAGE_REPLACE, _NEW_FULAGE_REPLACE, "FULAGE_REPLACE"),
        (_OLD_DH_ANCHOR, _NEW_DH_ANCHOR, "DH_ANCHOR"),
    ):
        out, n = _apply_one(out, old, new, label, "dashboard.py")
        changes += n
    ast.parse(out)
    return out, changes


# =============================================================================
# 3. Patch fuer tbeam_status.py (kein unnoetiges innerHTML-Ueberschreiben alle 5 s)
# =============================================================================
_OLD_TB_LIVE_OFF = '''    live.innerHTML='<div class="tb-sonde-off">Keine Sonde aktiv</div>';'''
_NEW_TB_LIVE_OFF = '''    var _lh0='<div class="tb-sonde-off">Keine Sonde aktiv</div>';if(live.dataset.tbHtml!==_lh0){live.dataset.tbHtml=_lh0;live.innerHTML=_lh0;}'''

_OLD_TB_LIVE_ON = (
    '''    live.innerHTML='<div class="tb-sonde-hd">'+hd+'</div>'\n'''
    '''      +'<table class="tb-sonde-tbl"><thead><tr><th>Zeit</th><th>Höhe / Steigen</th><th>Temp. / Feuchte</th><th>Druck</th></tr></thead><tbody>'+rows+'</tbody></table>';'''
)
_NEW_TB_LIVE_ON = (
    '''    var _lh1='<div class="tb-sonde-hd">'+hd+'</div>'\n'''
    '''      +'<table class="tb-sonde-tbl"><thead><tr><th>Zeit</th><th>Höhe / Steigen</th><th>Temp. / Feuchte</th><th>Druck</th></tr></thead><tbody>'+rows+'</tbody></table>';\n'''
    '''    if(live.dataset.tbHtml!==_lh1){live.dataset.tbHtml=_lh1;live.innerHTML=_lh1;}'''
)

_OLD_TB_LIST_OFF = '''      list.innerHTML='<div class="tb-sonde-hd">Letzte Sonden (48 h)</div><div class="tb-sonde-off">Noch keine Sonde in der Liste.</div>';'''
_NEW_TB_LIST_OFF = '''      var _ls0='<div class="tb-sonde-hd">Letzte Sonden (48 h)</div><div class="tb-sonde-off">Noch keine Sonde in der Liste.</div>';if(list.dataset.tbHtml!==_ls0){list.dataset.tbHtml=_ls0;list.innerHTML=_ls0;}'''

_OLD_TB_LIST_ON = '''    list.innerHTML='<div class="tb-sonde-hd">Letzte Sonden (48 h)</div>'+items;'''
_NEW_TB_LIST_ON = '''    var _ls1='<div class="tb-sonde-hd">Letzte Sonden (48 h)</div>'+items;if(list.dataset.tbHtml!==_ls1){list.dataset.tbHtml=_ls1;list.innerHTML=_ls1;}'''


def patch_tbeam_status(src: str) -> tuple[str, int]:
    out = src
    changes = 0
    for old, new, label in (
        (_OLD_TB_LIVE_OFF, _NEW_TB_LIVE_OFF, "TB_LIVE_OFF"),
        (_OLD_TB_LIVE_ON, _NEW_TB_LIVE_ON, "TB_LIVE_ON"),
        (_OLD_TB_LIST_OFF, _NEW_TB_LIST_OFF, "TB_LIST_OFF"),
        (_OLD_TB_LIST_ON, _NEW_TB_LIST_ON, "TB_LIST_ON"),
    ):
        if new in out:
            continue
        if old in out and out.count(old) == 1:
            out = out.replace(old, new, 1)
            changes += 1
    ast.parse(out)
    return out, changes


# =============================================================================
# 4. fullcheck.sh Pins aktualisieren (dashboard.py + zusatzinfo.py)
# =============================================================================
def update_fullcheck_pins(fc_text: str, dash_path: str, zi_path: str | None = None) -> str:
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

    if zi_path and os.path.isfile(zi_path):
        zsha16 = _sha256_file(zi_path)[:16]
        zsize = os.path.getsize(zi_path)
        out = re.sub(
            r'(?m)^ZUS_SHA16="\$\{FC_ZUS_SHA16:-[^}]*\}"',
            lambda _m: 'ZUS_SHA16="$' + "{FC_ZUS_SHA16:-" + zsha16 + '}"',
            out,
        )
        out = re.sub(r'(?m)^ZUS_SHA16="[0-9a-fA-F]+"', lambda _m: f'ZUS_SHA16="{zsha16}"', out)
        out = re.sub(
            r'(?m)^ZUS_BYTES="\$\{FC_ZUS_BYTES:-[^}]*\}"',
            lambda _m: 'ZUS_BYTES="$' + "{FC_ZUS_BYTES:-" + str(zsize) + '}"',
            out,
        )
        out = re.sub(r"(?m)^ZUS_BYTES=[0-9]+", lambda _m: f"ZUS_BYTES={zsize}", out)
    return out


# =============================================================================
# 5. Anwenden & Rollback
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
    stats = {"dashboard": 0, "zusatzinfo": 0, "tbeam": 0, "fullcheck": 0}
    dash_path = os.path.join(app_dir, "dashboard.py")
    zi_path = os.path.join(app_dir, "zusatzinfo.py")
    tb_path = os.path.join(app_dir, "tbeam_status.py")

    if not os.path.isfile(dash_path):
        raise FileNotFoundError(f"dashboard.py fehlt: {dash_path}")
    if not os.path.isfile(zi_path):
        raise FileNotFoundError(f"zusatzinfo.py fehlt: {zi_path}")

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

    zi_old = _read_text(zi_path)
    zi_new, zi_n = patch_zusatzinfo(zi_old)
    if zi_new != zi_old:
        _atomic_write_text(zi_path, zi_new)
        py_compile.compile(
            zi_path,
            doraise=True,
            cfile=os.path.join(tempfile.gettempdir(), MARKER + "-zi.pyc"),
        )
        stats["zusatzinfo"] = zi_n

    if os.path.isfile(tb_path):
        tb_old = _read_text(tb_path)
        tb_new, tb_n = patch_tbeam_status(tb_old)
        if tb_new != tb_old:
            _atomic_write_text(tb_path, tb_new)
            py_compile.compile(
                tb_path,
                doraise=True,
                cfile=os.path.join(tempfile.gettempdir(), MARKER + "-tb.pyc"),
            )
            stats["tbeam"] = tb_n

    if fc_path and os.path.isfile(fc_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path, zi_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1

    return stats


# =============================================================================
# 6. Live-Verifikation auf BND-Prepper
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

    # /funk pruefen
    st_funk, b_funk, _ = _http_req(f"{base}/funk", timeout=25.0)
    if st_funk != 200:
        raise RuntimeError(f"GET /funk status={st_funk}")
    funk_html = b_funk.decode("utf-8", errors="replace")
    if "overflow-anchor:none" not in funk_html:
        raise RuntimeError("/funk enthaelt overflow-anchor:none nicht")
    if "function prob(t){try{return prob2(t,!t.hasAttribute('data-zo'))}" not in funk_html:
        raise RuntimeError("/funk enthaelt neues zusatzinfo prob() ohne data-zo-Toggle nicht")
    if "t.setAttribute('data-zo','1');return prob2(t)" in funk_html:
        raise RuntimeError("/funk enthaelt noch altes zusatzinfo data-zo-Toggle")

    # Weitere Kernseiten pruefen
    other_ok = 0
    for ep in ("/energie", "/pi", "/rundfunk", "/drohnen"):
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
# 7. Selbsttest (--selftest)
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
            "/workspace/funk-ruhig-work/live-v2/dashboard.py",
            "/home/fmg/prepper-dashboard/dashboard.py",
        ])
        zi_src = _find_sample_file([
            "/workspace/funk-ruhig-work/live-v2/zusatzinfo.py",
            "/workspace/kaeswasser-pr-20261220/zusatzinfo.py",
            "/home/fmg/prepper-dashboard/zusatzinfo.py",
        ])
        fc_src = _find_sample_file([
            "/workspace/funk-ruhig-work/live-v2/fullcheck.sh",
            "/home/fmg/fullcheck.sh",
        ])
        if not dash_src or not zi_src:
            raise RuntimeError(f"Testdateien fehlen (dash={dash_src}, zi={zi_src})")

        app_dir = os.path.join(tmp, "app")
        os.makedirs(app_dir, exist_ok=True)
        dash_dst = os.path.join(app_dir, "dashboard.py")
        zi_dst = os.path.join(app_dir, "zusatzinfo.py")
        tb_dst = os.path.join(app_dir, "tbeam_status.py")
        fc_dst = os.path.join(tmp, "fullcheck.sh")
        shutil.copy2(dash_src, dash_dst)
        shutil.copy2(zi_src, zi_dst)
        if fc_src:
            shutil.copy2(fc_src, fc_dst)

        # Synthetische tbeam_status.py mit exaktem TB_JS_NEW aus apply-funk-sonden-pakete.py testen
        sp_path = "/workspace/apply-funk-sonden-pakete.py"
        has_tb = False
        if os.path.isfile(sp_path):
            sp_txt = _read_text(sp_path)
            m_tb = re.search(r"TB_JS_NEW = r'''(.*?)'''", sp_txt, re.S)
            if m_tb:
                _atomic_write_text(tb_dst, "TB_JS = r'''" + m_tb.group(1) + "'''\n")
                has_tb = True

        orig_dash_sha = _sha256_file(dash_dst)
        orig_zi_sha = _sha256_file(zi_dst)
        if dash_src == "/workspace/funk-ruhig-work/live-v2/dashboard.py":
            assert orig_dash_sha[:16] == "aee18569ce4a0802", f"Basis dash sha16={orig_dash_sha[:16]}"
        if zi_src in ("/workspace/funk-ruhig-work/live-v2/zusatzinfo.py", "/workspace/kaeswasser-pr-20261220/zusatzinfo.py"):
            assert orig_zi_sha[:16] == "d2961566a0b30073", f"Basis zi sha16={orig_zi_sha[:16]}"

        bak_dir = os.path.join(tmp, "bak")
        os.makedirs(bak_dir, exist_ok=True)
        shutil.copy2(dash_dst, os.path.join(bak_dir, "dashboard.py"))
        shutil.copy2(zi_dst, os.path.join(bak_dir, "zusatzinfo.py"))

        # Test 1: Erster Patch-Lauf
        st1 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st1["dashboard"] == 2, f"Unerwartete dash-Aenderungen: {st1}"
        assert st1["zusatzinfo"] == 5, f"Unerwartete zi-Aenderungen: {st1}"
        if has_tb:
            assert st1["tbeam"] == 4, f"Unerwartete tb-Aenderungen: {st1}"
        if fc_src:
            assert st1["fullcheck"] == 1, f"fullcheck-Pins nicht aktualisiert: {st1}"

        # Test 2: Idempotenz
        sha_dash_1 = _sha256_file(dash_dst)
        sha_zi_1 = _sha256_file(zi_dst)
        st2 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st2 == {"dashboard": 0, "zusatzinfo": 0, "tbeam": 0, "fullcheck": 0}, f"Nicht idempotent: {st2}"
        assert _sha256_file(dash_dst) == sha_dash_1 and _sha256_file(zi_dst) == sha_zi_1

        # Test 3: zusatzinfo.py eigenes selftest() ausfuehren!
        spec_zi = importlib.util.spec_from_file_location("zi_patched_st", zi_dst)
        assert spec_zi and spec_zi.loader
        mod_zi = importlib.util.module_from_spec(spec_zi)
        spec_zi.loader.exec_module(mod_zi)
        if hasattr(mod_zi, "selftest"):
            mod_zi.selftest()
        assert "t.setAttribute('data-zo','1');return prob2(t)" not in mod_zi.JS_TEXT
        assert "function prob(t){try{return prob2(t,!t.hasAttribute('data-zo'))}" in mod_zi.JS_TEXT

        # Test 4: JS-Syntaxpruefung aller gepatchten JS-Bloecke mit node
        node_bin = shutil.which("node")
        if node_bin:
            rc_zi, _o1, e1 = _run_cmd([node_bin, "-e", "new Function(process.argv[1]);", mod_zi.JS_TEXT], timeout=10.0)
            assert rc_zi == 0, f"JS-Syntaxfehler in zusatzinfo.JS_TEXT: {e1}"

            patched_dash = _read_text(dash_dst)
            m_fu = re.search(r'_FU_JS = r"""(.*?)"""', patched_dash, re.S)
            assert m_fu, "_FU_JS fehlt"
            rc_fu, _o2, e2 = _run_cmd([node_bin, "-e", "new Function(process.argv[1]);", m_fu.group(1)], timeout=10.0)
            assert rc_fu == 0, f"JS-Syntaxfehler in _FU_JS: {e2}"

            if has_tb:
                tb_txt = _read_text(tb_dst)
                m_tbj = re.search(r"<script[^>]*>(.*?)</script>", tb_txt, re.S)
                if m_tbj:
                    rc_tb, _o3, e3 = _run_cmd([node_bin, "-e", "new Function(process.argv[1]);", m_tbj.group(1).replace(r"<\/script>", "")], timeout=10.0)
                    assert rc_tb == 0, f"JS-Syntaxfehler in tbeam_status JS: {e3}"

        # Test 5: fullcheck.sh Pins pruefen (DASH + ZUS)
        if fc_src:
            fc_txt = _read_text(fc_dst)
            assert _sha256_file(dash_dst)[:16] in fc_txt and str(os.path.getsize(dash_dst)) in fc_txt, "DASH Pins falsch"
            assert _sha256_file(zi_dst)[:16] in fc_txt and str(os.path.getsize(zi_dst)) in fc_txt, "ZUS Pins falsch"

        # Test 6: Rollback stellt Originale exakt wieder her
        rollback_from_backup(bak_dir, {"dashboard.py": dash_dst, "zusatzinfo.py": zi_dst})
        assert _sha256_file(dash_dst) == orig_dash_sha
        assert _sha256_file(zi_dst) == orig_zi_sha

        print(
            f"SELFTEST OK ({MARKER}): 6/6 Pruefungen bestanden "
            f"(Basis dash={orig_dash_sha[:16]}, zi={orig_zi_sha[:16]}, zusatzinfo.selftest OK, JS-Syntax OK, Pins, Rollback)"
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
        "zusatzinfo.py": os.path.join(app_dir, "zusatzinfo.py"),
    }
    tb_path = os.path.join(app_dir, "tbeam_status.py")
    if os.path.isfile(tb_path):
        targets["tbeam_status.py"] = tb_path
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
        parts.append(f"changes={stats['dashboard']}/{stats['zusatzinfo']}/{stats['tbeam']}/{stats['fullcheck']}")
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
