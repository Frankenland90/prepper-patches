#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-nav-einzeiler-v3.py  (Marker nav-einzeiler-v3)

Baut die Navigation oben zu einem Einzeiler mit Pi-seitig gespeicherten Favoriten
und gruppiertem Mehr-Menue um. Patcht nur dashboard.py. fullcheck.sh bleibt unveraendert.

  sudo python3 apply-nav-einzeiler-v3.py
"""
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

MARKER = "nav-einzeiler-v3"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard"
DASH_PORT_DEFAULT = 5000
FILES = ("dashboard.py",)
CHECK_EPS = ("/", "/wetter", "/mesh", "/mesh2", "/funk", "/drohnen", "/adsb", "/pi", "/api/nav/favorites")
HTML_EPS = ("/", "/wetter", "/mesh", "/mesh2", "/funk", "/drohnen", "/adsb", "/pi")

ANCHORS = (
    'NAV_UNIFY = """<!-- navUnify -->',
    '<div class="nav-unify" id="navUnify"><div class="nr"><a href="/">Lage</a><a href="/energie">Energie</a>',
    '<script id="navUnifyJs">',
    "# ===== block4-drohnen-sec-v1:",
    "def require_same_origin(rq, header=None, need_json=False):",
)

INJECT = r'''
# ===== nav-einzeiler-v3: einzeilige Navigation mit Pi-Favoriten und Mehr-Menue =====
# Lage fest links, bis zu 6 Favoriten alle in Zeile 1 (iPhone und PC), Schrift nach Anzahl gestuft, Rest im gruppierten Mehr-Menue mit Stern-Pin.
# Favoriten liegen in nav_favorites.json neben dashboard.py (atomar, mit Sperre). Der Haken laeuft als letzter after_request (insert(0)).
try:
    import os as _nez_os
    import re as _nez_re
    import json as _nez_json
    import threading as _nez_thr
    import html as _nez_html

    _NEZ_FILE = _nez_os.path.join(_nez_os.path.dirname(_nez_os.path.abspath(__file__)), "nav_favorites.json")
    _NEZ_LOCK = _nez_thr.Lock()
    _NEZ_MAX = 6
    _NEZ_DEFAULTS = ("/wetter", "/mesh", "/mesh2")
    _NEZ_PAGES = (
        ("/", "Lage"), ("/energie", "Energie"), ("/lokale-energie", "Lokale Energie"), ("/speicher", "Speicher"),
        ("/umwelt", "Umwelt"), ("/wetter", "Wetter"), ("/luft", "Luft"), ("/pegel", "Pegel"), ("/adsb", "ADSB"),
        ("/zuhause", "Zuhause"), ("/mesh", "Mesh 1"), ("/mesh2", "Mesh 2"), ("/news", "News"), ("/funk", "Funk"),
        ("/drohnen", "Drohnen"), ("/karte", "Karte"), ("/pi", "System"), ("/medizin", "Medizin"),
    )
    _NEZ_LABEL = dict(_NEZ_PAGES)
    _NEZ_SHORT = {"/lokale-energie": "Lokal"}
    _NEZ_GROUPS = (
        ("Lage und Karte", ("/", "/karte")),
        ("Funk und Luftraum", ("/funk", "/drohnen", "/adsb", "/mesh", "/mesh2")),
        ("Wetter und Umwelt", ("/wetter", "/umwelt", "/luft", "/pegel")),
        ("Energie und Technik", ("/energie", "/lokale-energie", "/speicher", "/zuhause", "/pi", "/news", "/medizin")),
    )
    _NEZ_ALIAS = {"/lokal": "/lokale-energie"}
    _NEZ_SUB = {"/dabhist": "Funk", "/aprs": "Funk", "/meteor": "Funk", "/rundfunk": "Funk"}
    _NEZ_STAR_ON = chr(0x2605)
    _NEZ_STAR_OFF = chr(0x2606)
    _NEZ_TRI = chr(0x25BE)
    _NEZ_BLOCK_RE = _nez_re.compile(
        r'<!-- navUnify -->\s*<style id="navUnifyCss">.*?</style>\s*<div class="nav-unify" id="navUnify">.*?</div>\s*<script id="navUnifyJs">.*?</script>',
        _nez_re.S)
    _NEZ_A_RE = _nez_re.compile(r'<a\b[^>]*\bhref="(/[^"#?]*)"[^>]*>(.*?)</a>', _nez_re.S)
    _NEZ_CSS = (
        '<style id="navEzCss">'
        '.nav-unify.nav-ez{display:block!important;position:sticky;top:0;z-index:400;width:100%!important;max-width:100%!important;box-sizing:border-box!important;'
        'margin:0 0 6px!important;padding:3px 4px!important;background:#0f172a;border-bottom:1px solid #334155;font-family:system-ui,-apple-system,sans-serif;font-size:13px!important;line-height:1.2!important;overflow:visible!important}'
        '.nav-ez .nav-ez-bar{display:flex!important;flex-wrap:nowrap!important;align-items:stretch;gap:2px;width:100%;max-width:100%;min-width:0;overflow:hidden;box-sizing:border-box}'
        '.nav-ez .nav-ez-bar a,.nav-ez .nav-ez-more{flex:1 1 0!important;min-width:0!important;display:flex!important;align-items:center;justify-content:center;box-sizing:border-box;'
        'margin:0!important;padding:7px 2px!important;border:0;border-radius:6px;background:transparent;color:#94a3b8!important;text-decoration:none!important;font-family:inherit;'
        'font-size:12px!important;font-weight:500;line-height:1.2!important;white-space:nowrap!important;overflow:hidden;text-overflow:ellipsis;cursor:pointer;-webkit-tap-highlight-color:transparent}'
        '.nav-ez .nav-ez-more{color:#cbd5e1!important;background:#1e293b}'
        '.nav-ez .nav-ez-bar a.on,.nav-ez .nav-ez-more.on{color:#93c5fd!important;background:#1e293b!important;font-weight:600}'
        '.nav-ez .nav-ez-more.on{box-shadow:inset 0 0 0 1px #3b82f6}'
        '.nav-ez .nav-ez-lbl{display:block;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
        '.nav-ez[data-cnt="0"] .nav-ez-bar a,.nav-ez[data-cnt="1"] .nav-ez-bar a,.nav-ez[data-cnt="2"] .nav-ez-bar a,.nav-ez[data-cnt="3"] .nav-ez-bar a,'
        '.nav-ez[data-cnt="0"] .nav-ez-more,.nav-ez[data-cnt="1"] .nav-ez-more,.nav-ez[data-cnt="2"] .nav-ez-more,.nav-ez[data-cnt="3"] .nav-ez-more{font-size:12px!important;padding:4px 4px!important}'
        '.nav-ez[data-cnt="4"] .nav-ez-bar{gap:2px}'
        '.nav-ez[data-cnt="4"] .nav-ez-bar a,.nav-ez[data-cnt="4"] .nav-ez-more{font-size:11px!important;padding:4px 2px!important}'
        '.nav-ez[data-cnt="5"] .nav-ez-bar,.nav-ez[data-cnt="6"] .nav-ez-bar{gap:2px}'
        '.nav-ez[data-cnt="5"] .nav-ez-bar a,.nav-ez[data-cnt="6"] .nav-ez-bar a,.nav-ez[data-cnt="5"] .nav-ez-more,.nav-ez[data-cnt="6"] .nav-ez-more{font-size:10px!important;padding:2px 1px!important}'
        '@media (max-width:359px){.nav-ez[data-cnt="5"] .nav-ez-bar a,.nav-ez[data-cnt="6"] .nav-ez-bar a,.nav-ez[data-cnt="5"] .nav-ez-more,.nav-ez[data-cnt="6"] .nav-ez-more{font-size:9.5px!important;padding:2px 1px!important}}'
        '.nav-ez .nav-ez-menu{position:absolute;top:100%;right:4px;left:auto;width:min(360px,calc(100% - 8px));max-width:calc(100% - 8px);max-height:78vh;overflow-y:auto;overflow-x:hidden;'
        'box-sizing:border-box;margin-top:2px;padding:4px 6px 6px;background:#0f172a;border:1px solid #334155;border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.45);z-index:401;text-align:left}'
        '.nav-ez .nav-ez-menu[hidden]{display:none!important}'
        '.nav-ez .nav-ez-grp{margin:6px 2px 2px;padding:4px 2px 2px;border-top:1px solid #334155;color:#64748b;font-size:11px!important;font-weight:600;letter-spacing:.04em;text-transform:uppercase;line-height:1.2}'
        '.nav-ez .nav-ez-grp:first-child{border-top:0;margin-top:0}'
        '.nav-ez .nav-ez-row{display:flex!important;flex-wrap:nowrap;align-items:center;min-width:0;border-radius:6px}'
        '.nav-ez .nav-ez-row a{flex:1 1 auto!important;min-width:0;display:block!important;padding:10px 8px!important;color:#cbd5e1!important;text-decoration:none!important;font-size:15px!important;'
        'line-height:1.2!important;text-align:left;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-radius:6px;background:transparent}'
        '.nav-ez .nav-ez-row a.on{color:#93c5fd!important;background:#1e293b!important;font-weight:600}'
        '.nav-ez .nav-ez-star{flex:0 0 44px;width:44px;height:40px;margin:0;padding:0;border:0;border-radius:6px;background:transparent;color:#64748b;font-size:20px;line-height:40px;text-align:center;cursor:pointer;-webkit-tap-highlight-color:transparent}'
        '.nav-ez .nav-ez-star[aria-pressed="true"]{color:#fbbf24}'
        '.nav-ez .nav-ez-fix{flex:0 0 44px;width:44px;color:#475569;font-size:11px;text-align:center}'
        '.nav-ez .nav-ez-foot{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:6px;padding:6px 4px 0;border-top:1px solid #334155;min-height:28px}'
        '.nav-ez .nav-ez-std{border:0;background:transparent;color:#64748b;font-size:12px;padding:6px 4px;cursor:pointer;text-decoration:underline}'
        '.nav-ez .nav-ez-hint{color:#fbbf24;font-size:12px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
        '</style>'
    )
    _NEZ_JS = r"""<script id="navUnifyJs">(function(){
try{
var root=document.getElementById("navUnify");
if(!root||(" "+root.className+" ").indexOf(" nav-ez ")<0)return;
function norm(s){s=s||"/";while(s.length>1&&s.charAt(s.length-1)==="/")s=s.slice(0,-1);return s;}
var p=norm(location.pathname);
if(p==="/lokal")p="/lokale-energie";
var more=document.getElementById("navEzMore");
var menu=document.getElementById("navEzMenu");
var hint=document.getElementById("navEzHint");
var lbl=more?more.getElementsByClassName("nav-ez-lbl")[0]:null;
var TRI=String.fromCharCode(0x25BE);
var STAR_ON=String.fromCharCode(0x2605);
var STAR_OFF=String.fromCharCode(0x2606);
var SUB={"/dabhist":"Funk","/aprs":"Funk","/meteor":"Funk","/rundfunk":"Funk"};
var favs=(root.getAttribute("data-fav")||"").split(",").filter(function(x){return !!x;});
var busy=false;
function shortOf(h, nm){if(h==="/lokale-energie")return "Lokal";return nm;}
function setCnt(){var n=favs.length;if(n>6)n=6;root.setAttribute("data-cnt",String(n));}
function nameOf(h){
var as=menu?menu.getElementsByTagName("a"):[];
for(var i=0;i<as.length;i++){if(norm(as[i].getAttribute("href"))===h)return as[i].textContent;}
return SUB[h]||"";
}
function mark(){
var as=root.getElementsByTagName("a");
for(var i=0;i<as.length;i++){
var h=norm(as[i].getAttribute("href"));
var cn=(" "+as[i].className+" ").replace(/ on /g," ");
if(h===p)cn=cn+"on ";
as[i].className=cn.replace(/^\s+|\s+$/g,"").replace(/\s+/g," ");
}
}
function moreLabel(){
if(!more||!lbl)return;
var vis=favs.slice(0,6);
var shown=(p==="/")||vis.indexOf(p)>=0;
var nm=shown?"":nameOf(p);
var cn=(" "+more.className+" ").replace(/ on /g," ");
if(nm){lbl.textContent=nm+" "+TRI;more.className=(cn+"on ").replace(/^\s+|\s+$/g,"").replace(/\s+/g," ");}
else{lbl.textContent="Mehr "+TRI;more.className=cn.replace(/^\s+|\s+$/g,"").replace(/\s+/g," ");}
}
function stars(){
if(!menu)return;
var bs=menu.getElementsByClassName("nav-ez-star");
for(var i=0;i<bs.length;i++){
var on=favs.indexOf(bs[i].getAttribute("data-href"))>=0;
bs[i].setAttribute("aria-pressed",on?"true":"false");
bs[i].textContent=on?STAR_ON:STAR_OFF;
bs[i].title=on?"Aus der oberen Zeile loesen":"Oben anheften";
}
}
function renderBar(){
var bar=root.getElementsByClassName("nav-ez-bar")[0];
if(!bar||!more)return;
var old=bar.getElementsByTagName("a");
var keep=[];
for(var i=0;i<old.length;i++){if(norm(old[i].getAttribute("href"))!=="/")keep.push(old[i]);}
for(var k=0;k<keep.length;k++){bar.removeChild(keep[k]);}
for(var j=0;j<favs.length&&j<6;j++){
var a=document.createElement("a");
a.className="nav-ez-link";
a.setAttribute("href",favs[j]);
a.textContent=shortOf(favs[j], nameOf(favs[j])||favs[j]);
bar.insertBefore(a,more);
}
setCnt();mark();moreLabel();stars();
}
function say(t){if(hint){hint.textContent=t||"";if(t)setTimeout(function(){if(hint.textContent===t)hint.textContent="";},2500);}}
function save(list,reset){
if(busy)return;
busy=true;
var body=reset?{reset:true}:{favorites:list};
fetch("/api/nav/favorites",{method:"POST",credentials:"same-origin",cache:"no-store",headers:{"Content-Type":"application/json","X-Nav-Fav":"1"},body:JSON.stringify(body)})
.then(function(r){return r.json();})
.then(function(j){busy=false;if(j&&j.ok&&j.favorites){favs=j.favorites.slice(0,6);root.setAttribute("data-fav",favs.join(","));renderBar();}else{say("Nicht gespeichert");}})
.catch(function(){busy=false;say("Nicht gespeichert");});
}
function openMenu(o){if(!menu||!more)return;if(o)menu.removeAttribute("hidden");else menu.setAttribute("hidden","");more.setAttribute("aria-expanded",o?"true":"false");}
if(more)more.addEventListener("click",function(e){e.preventDefault();e.stopPropagation();openMenu(menu&&menu.hasAttribute("hidden"));});
if(menu)menu.addEventListener("click",function(e){
var t=e.target;
while(t&&t!==menu&&!(t.classList&&(t.classList.contains("nav-ez-star")||t.classList.contains("nav-ez-std"))))t=t.parentNode;
if(!t||t===menu)return;
e.preventDefault();e.stopPropagation();
if(t.classList.contains("nav-ez-std")){save(null,true);return;}
var h=t.getAttribute("data-href");
var ix=favs.indexOf(h);
var nf=favs.slice(0);
if(ix>=0){nf.splice(ix,1);save(nf,false);return;}
if(nf.length>=6){nf=nf.slice(0,5);say("Platz 6 ersetzt");}
nf.push(h);
save(nf,false);
});
document.addEventListener("click",function(e){if(menu&&!menu.hasAttribute("hidden")&&!root.contains(e.target))openMenu(false);});
document.addEventListener("keydown",function(e){if((e.key==="Escape"||e.keyCode===27)&&menu&&!menu.hasAttribute("hidden")){openMenu(false);if(more)more.focus();}});
window.addEventListener("resize",moreLabel);
setCnt();mark();moreLabel();stars();
}catch(e){}
})();</script>"""

    def _nez_norm(pth):
        s = pth or "/"
        while len(s) > 1 and s.endswith("/"):
            s = s[:-1]
        return _NEZ_ALIAS.get(s, s)

    def _nez_clean(lst):
        out = []
        if not isinstance(lst, list):
            return out
        for x in lst:
            if isinstance(x, str):
                x = _nez_norm(x.strip())
                if x in _NEZ_LABEL and x != "/" and x not in out:
                    out.append(x)
        return out[:_NEZ_MAX]

    def _nez_load():
        try:
            with _NEZ_LOCK:
                if not _nez_os.path.isfile(_NEZ_FILE):
                    return list(_NEZ_DEFAULTS)
                with open(_NEZ_FILE, "r", encoding="utf-8") as f:
                    d = _nez_json.load(f)
            fav = d.get("favorites") if isinstance(d, dict) else d
            if not isinstance(fav, list):
                return list(_NEZ_DEFAULTS)
            return _nez_clean(fav)
        except Exception:
            return list(_NEZ_DEFAULTS)

    def _nez_save(fav):
        tmp = _NEZ_FILE + ".tmp"
        with _NEZ_LOCK:
            with open(tmp, "w", encoding="utf-8") as f:
                _nez_json.dump({"favorites": list(fav)}, f, ensure_ascii=False)
                f.flush()
                try:
                    _nez_os.fsync(f.fileno())
                except Exception:
                    pass
            _nez_os.replace(tmp, _NEZ_FILE)

    def _nez_esc(s):
        return _nez_html.escape(str(s), quote=True)

    def _nez_links_in(block):
        found = []
        try:
            for href, txt in _NEZ_A_RE.findall(block):
                h = _nez_norm(href)
                lab = _nez_re.sub(r"<[^>]+>", " ", txt)
                lab = _nez_re.sub(r"\s+", " ", lab).strip()
                if h not in [x[0] for x in found]:
                    found.append((h, lab))
        except Exception:
            pass
        return found

    def _nez_render(path, fav, found):
        cur = _nez_norm(path)
        labels = dict(_NEZ_LABEL)
        present = set(labels)
        extra = []
        for h, lab in found:
            if h not in labels:
                labels[h] = lab or h
                extra.append(h)
            present.add(h)
        fav = [f for f in fav if f in labels and f != "/"][:_NEZ_MAX]
        bar = ['<a class="nav-ez-link%s" href="/">Lage</a>' % (" on" if cur == "/" else "")]
        for i, f in enumerate(fav):
            cls = "nav-ez-link" + (" on" if f == cur else "")
            bar.append('<a class="%s" href="%s">%s</a>' % (cls, _nez_esc(f), _nez_esc(_NEZ_SHORT.get(f, labels.get(f, f)))))
        bar.append('<button type="button" class="nav-ez-more" id="navEzMore" aria-expanded="false" aria-controls="navEzMenu" aria-haspopup="true"><span class="nav-ez-lbl">Mehr %s</span></button>' % _NEZ_TRI)
        groups = []
        placed = set()
        for title, hrefs in _NEZ_GROUPS:
            rows = []
            for h in hrefs:
                if h not in present and h not in labels:
                    continue
                rows.append(h)
            if rows:
                groups.append((title, rows))
                placed.update(rows)
        rest = [h for h, _l in found if h not in placed] + [h for h in extra if h not in placed]
        rest_u = []
        for h in rest:
            if h not in rest_u and h not in placed:
                rest_u.append(h)
        # Seiten aus dem Katalog, die im gerenderten Menue fehlten, trotzdem anbieten (Katalog ist die Soll-Liste)
        for h, _l in _NEZ_PAGES:
            if h not in placed and h not in rest_u:
                rest_u.append(h)
        if rest_u:
            groups.append(("Weitere", rest_u))
        menu = []
        for title, hrefs in groups:
            menu.append('<div class="nav-ez-grp">%s</div>' % _nez_esc(title))
            for h in hrefs:
                on = " on" if h == cur else ""
                row = '<div class="nav-ez-row"><a class="%s" href="%s">%s</a>' % (on.strip(), _nez_esc(h), _nez_esc(labels.get(h, h)))
                if h == "/":
                    row += '<span class="nav-ez-fix" title="Lage bleibt fest">fest</span>'
                else:
                    pinned = h in fav
                    row += ('<button type="button" class="nav-ez-star" data-href="%s" aria-pressed="%s" aria-label="%s oben anheften">%s</button>'
                            % (_nez_esc(h), "true" if pinned else "false", _nez_esc(labels.get(h, h)), _NEZ_STAR_ON if pinned else _NEZ_STAR_OFF))
                menu.append(row + "</div>")
        menu.append('<div class="nav-ez-foot"><span class="nav-ez-hint" id="navEzHint" aria-live="polite"></span><button type="button" class="nav-ez-std" id="navEzStd">Standard</button></div>')
        return ('<!-- navUnify --><!-- nav-einzeiler-v1 -->' + _NEZ_CSS
                + '<nav class="nav-unify nav-ez" id="navUnify" data-fav="%s" data-cnt="%d" aria-label="Seiten"><div class="nav-ez-bar">%s</div>'
                % (_nez_esc(",".join(fav)), len(fav), "".join(bar))
                + '<div class="nav-ez-menu" id="navEzMenu" hidden>%s</div></nav>' % "".join(menu)
                + _NEZ_JS)

    def _nez_transform(body, path):
        try:
            if not isinstance(body, str) or 'id="navUnify"' not in body or "nav-einzeiler-v1" in body:
                return body
            m = _NEZ_BLOCK_RE.search(body)
            if not m:
                return body
            found = _nez_links_in(m.group(0))
            new = _nez_render(path, _nez_load(), found)
            return body[:m.start()] + new + body[m.end():]
        except Exception as e:
            print("navEinzeiler Umbau:", type(e).__name__, e, flush=True)
            return body

    def _nez_after(resp):
        try:
            from flask import request as _nez_rq
            if resp.status_code != 200 or resp.direct_passthrough or (resp.mimetype or "") != "text/html" or resp.headers.get("Content-Encoding"):
                return resp
            body = resp.get_data(as_text=True)
            b2 = _nez_transform(body, _nez_rq.path or "/")
            if b2 != body:
                resp.set_data(b2)
        except Exception as e:
            print("navEinzeiler:", type(e).__name__, e, flush=True)
        return resp

    def _nez_api_get():
        from flask import jsonify
        try:
            return jsonify({"ok": True, "favorites": _nez_load(), "defaults": list(_NEZ_DEFAULTS)})
        except Exception as e:
            return jsonify({"ok": False, "error": type(e).__name__}), 500

    def _nez_api_post():
        from flask import jsonify, request as _nez_rq
        try:
            if not require_same_origin(_nez_rq, "X-Nav-Fav", True):
                return jsonify({"ok": False, "error": "nur von der eigenen Seite"}), 403
            j = _nez_rq.get_json(silent=True)
            if not isinstance(j, dict):
                return jsonify({"ok": False, "error": "ungueltig"}), 400
            if j.get("reset") is True:
                fav = list(_NEZ_DEFAULTS)
            else:
                fav = j.get("favorites")
                if not isinstance(fav, list) or len(fav) > _NEZ_MAX:
                    return jsonify({"ok": False, "error": "favorites muss eine Liste mit hoechstens 6 Eintraegen sein"}), 400
                clean = []
                for x in fav:
                    if not isinstance(x, str):
                        return jsonify({"ok": False, "error": "ungueltige Seite"}), 400
                    n = _nez_norm(x.strip())
                    if n == "/" or n not in _NEZ_LABEL:
                        return jsonify({"ok": False, "error": "unbekannte Seite"}), 400
                    if n not in clean:
                        clean.append(n)
                fav = clean
            try:
                _nez_save(fav)
            except Exception as e:
                return jsonify({"ok": False, "error": "speichern fehlgeschlagen: %s" % type(e).__name__}), 500
            return jsonify({"ok": True, "favorites": _nez_load(), "defaults": list(_NEZ_DEFAULTS)})
        except Exception as e:
            return jsonify({"ok": False, "error": type(e).__name__}), 500

    if "app" in globals():
        if "api_nav_favorites_get" not in app.view_functions:
            app.add_url_rule("/api/nav/favorites", "api_nav_favorites_get", _nez_api_get, methods=["GET"])
        if "api_nav_favorites_post" not in app.view_functions:
            app.add_url_rule("/api/nav/favorites", "api_nav_favorites_post", _nez_api_post, methods=["POST"])
        _nez_l = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(f, "__name__", "") == "_nez_after" for f in _nez_l):
            _nez_l.insert(0, _nez_after)
        print("navEinzeiler aktiv: Einzeiler + Mehr-Menue, Favoriten %s" % _NEZ_FILE, flush=True)
except Exception as _nez_e:
    print("navEinzeiler FEHLER:", _nez_e, flush=True)
# ===== /nav-einzeiler-v3 =====
'''


def _rd(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def patch_dashboard(txt):
    if MARKER in txt:
        need = ("def _nez_after(resp):", "def _nez_api_post():", '"/api/nav/favorites"', "# ===== /nav-einzeiler-v3 =====", '_NEZ_DEFAULTS = ("/wetter", "/mesh", "/mesh2")')
        if not all(x in txt for x in need):
            raise RuntimeError("dashboard.py: Marker unvollstaendig")
        if "# ===== nav-einzeiler-v2:" in txt or "# ===== /nav-einzeiler-v2 =====" in txt:
            raise RuntimeError("dashboard.py: v2-Block neben v3")
        return txt, 0
    start_m = "# ===== nav-einzeiler-v2:"
    end_m = "# ===== /nav-einzeiler-v2 ====="
    if txt.count(start_m) != 1 or txt.count(end_m) != 1:
        raise RuntimeError("dashboard.py: fremder Anker, v2-Block fehlt oder nicht eindeutig")
    i = txt.find(start_m)
    j = txt.find(end_m)
    if j < i:
        raise RuntimeError("dashboard.py: fremder Anker, v2-Block verdreht")
    j2 = j + len(end_m)
    if j2 < len(txt) and txt[j2] == "\n":
        j2 += 1
    block = INJECT
    if block.startswith("\n"):
        block = block[1:]
    if not block.endswith("\n"):
        block += "\n"
    # Block muss vor dem blockierenden Serverstart liegen.
    main = txt.find('if __name__ == "__main__":\n    # sourceWatch final\n')
    serve = txt.find("    _perf_serve()")
    if main < 0 or serve < 0 or not (i < main < serve):
        raise RuntimeError("dashboard.py: v2-Block steht nicht vor dem Serverstart")
    return txt[:i] + block + txt[j2:], 1


PATCHERS = {"dashboard.py": patch_dashboard}


def _fmg_ids():
    try:
        import pwd
        import grp
        return pwd.getpwnam("fmg").pw_uid, grp.getgrnam("fmg").gr_gid
    except Exception:
        return None


def _chown_fmg(p):
    try:
        ids = _fmg_ids()
        if ids and hasattr(os, "geteuid") and os.geteuid() == 0 and os.path.exists(p):
            os.chown(p, ids[0], ids[1])
    except Exception:
        pass


def _wr_atomic(p, txt):
    """Atomar schreiben und Original-Mode sowie Owner/Gruppe erhalten (Dienst laeuft als fmg)."""
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp." + MARKER
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    if st is not None:
        try:
            os.chmod(tmp, st.st_mode & 0o7777)
        except Exception:
            pass
        try:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(tmp, st.st_uid, st.st_gid)
        except Exception:
            pass
    os.replace(tmp, p)
    if st is not None:
        try:
            os.chmod(p, st.st_mode & 0o7777)
        except Exception:
            pass
        try:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(p, st.st_uid, st.st_gid)
        except Exception:
            pass


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(65536), b""):
            h.update(ch)
    return h.hexdigest()


def _detect_dash_port(app_dir):
    try:
        cp = os.path.join(app_dir, "config.py")
        if os.path.isfile(cp):
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", _rd(cp), re.M)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return DASH_PORT_DEFAULT


def _http_get(url, timeout=10.0):
    req = urllib.request.Request(url, headers={"User-Agent": "apply-nav-einzeiler-v3/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return e.code, body


def _wait_boot(port, max_s=180, watch_service=False):
    """Wartet mindestens 60 s, insgesamt max_s, auf /api/nav/favorites. Bricht frueh ab, wenn der Dienst failed ist."""
    if max_s < 60:
        max_s = 60
    deadline = time.time() + max_s
    url = "http://127.0.0.1:%d/api/nav/favorites" % port
    failed_seen = 0
    while time.time() < deadline:
        try:
            code, body = _http_get(url, timeout=6.0)
            if code == 200:
                return True
        except Exception:
            pass
        if watch_service:
            st = _svc_state(DASH_SVC)
            if st == "failed":
                failed_seen += 1
                if failed_seen >= 2:
                    print("Dienst %s ist failed, Boot-Warten abgebrochen" % DASH_SVC, file=sys.stderr)
                    return False
            else:
                failed_seen = 0
        time.sleep(2.0)
    return False


def _journal_tail(n=10):
    try:
        r = _run(["journalctl", "-u", DASH_SVC, "-n", str(n), "--no-pager", "-o", "cat"], check=False)
        lines = (r.stdout or "").splitlines()[-n:]
        if not lines:
            print("journalctl: keine Zeilen", file=sys.stderr)
            return
        print("journalctl -u %s (letzte %d Zeilen):" % (DASH_SVC, len(lines)), file=sys.stderr)
        for ln in lines:
            low = ln.lower()
            if any(k in low for k in ("token", "password", "passwort", "secret", "api_key", "apikey")):
                ln = "[ausgeblendet]"
            print("  " + ln[:300], file=sys.stderr)
    except Exception as ex:
        print("journalctl nicht lesbar: %s" % type(ex).__name__, file=sys.stderr)


def _run(cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _svc_state(svc):
    try:
        r = _run(["systemctl", "is-active", svc], check=False)
        return (r.stdout or "").strip()
    except Exception:
        return "unknown"


def _count_tracebacks(service, since_ts):
    try:
        since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
        r = _run(["journalctl", "-u", service, "--since", since_str, "--no-pager"], check=False)
        return r.stdout.count("Traceback (most recent call last)")
    except Exception:
        return 0


def _compile(path):
    py_compile.compile(path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), "nezchk-%d.pyc" % os.getpid()))


def apply_live(app_dir=DEFAULT_APP_DIR, backup_base=DEFAULT_BACKUP_BASE, restart=True):
    paths = {fn: os.path.join(app_dir, fn) for fn in FILES}
    new_txt = {}
    changes = {}
    bdir = None
    try:
        for fn in FILES:
            if not os.path.isfile(paths[fn]):
                print("FEHLER: Datei fehlt: %s (nichts geaendert)" % paths[fn], file=sys.stderr)
                return 2
        for fn in FILES:
            try:
                new_txt[fn], changes[fn] = PATCHERS[fn](_rd(paths[fn]))
            except Exception as ex:
                print("FEHLER: %s (nichts geaendert)" % ex, file=sys.stderr)
                return 2
        with tempfile.TemporaryDirectory() as tmp:
            for fn in FILES:
                fp = os.path.join(tmp, fn)
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(new_txt[fn])
                _compile(fp)
        ch_txt = ",".join("%s:%d" % (fn[:-3], changes[fn]) for fn in FILES)
        if not any(changes.values()):
            print("OK %s: bereits installiert, 0 Aenderungen, changes=%s" % (MARKER, ch_txt))
            return 0
        ts = time.strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(backup_base, "%s-%s" % (MARKER, ts))
        os.makedirs(bdir, exist_ok=True)
        _chown_fmg(bdir)
        for fn in FILES:
            shutil.copy2(paths[fn], os.path.join(bdir, fn))
            _chown_fmg(os.path.join(bdir, fn))
    except Exception as ex:
        print("FEHLER vor Aenderung: %s: %s (nichts geaendert)" % (type(ex).__name__, ex), file=sys.stderr)
        return 2

    def rollback(reason):
        _journal_tail(10)
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        try:
            for fn in FILES:
                bp = os.path.join(bdir, fn)
                if os.path.isfile(bp):
                    shutil.copy2(bp, paths[fn])
                    _chown_fmg(paths[fn])
            if restart:
                _run(["systemctl", "restart", DASH_SVC], check=False)
                _wait_boot(_detect_dash_port(app_dir), max_s=120)
        except Exception as ex:
            print("ROLLBACK-Fehler: %s" % ex, file=sys.stderr)
        return 1

    try:
        for fn in FILES:
            _wr_atomic(paths[fn], new_txt[fn])
        if os.environ.get("NAV_EZ_TEST_BREAK_COMPILE") == "1":
            with open(paths["dashboard.py"], "a", encoding="utf-8") as f:
                f.write("\ndef _nez_broken(:\n")
        for fn in FILES:
            _compile(paths[fn])
        if not restart:
            print("OK %s: ohne Neustart, changes=%s, backup=%s" % (MARKER, ch_txt, bdir))
            return 0
        t_restart = time.time()
        _run(["systemctl", "restart", DASH_SVC], check=False)
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180, watch_service=True):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)
        if _svc_state(DASH_SVC) != "active":
            time.sleep(5)
            if _svc_state(DASH_SVC) != "active":
                return rollback("Dienst nicht active: %s" % DASH_SVC)
        codes = {}
        fav_ok = False
        for ep in CHECK_EPS:
            c, body = 0, b""
            for _try in range(30):
                c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=30.0)
                if c == 200:
                    break
                time.sleep(2.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep == "/api/nav/favorites":
                j = json.loads(body.decode("utf-8", "replace"))
                fav_ok = bool(j.get("ok")) and isinstance(j.get("favorites"), list) and isinstance(j.get("defaults"), list)
                if not fav_ok:
                    return rollback("API /api/nav/favorites ohne ok/favorites/defaults")
            elif ep in HTML_EPS:
                txt = body.decode("utf-8", "replace")
                if 'id="sbLoading"' in txt and "nav-einzeiler-v1" not in txt:
                    continue
                if "nav-einzeiler-v1" not in txt or 'id="navEzMenu"' not in txt:
                    return rollback("Seite %s ohne neuen Einzeiler" % ep)
                if txt.count('id="navUnify"') != 1:
                    return rollback("Seite %s: navUnify %d mal" % (ep, txt.count('id="navUnify"')))
        tb = _count_tracebacks(DASH_SVC, t_restart)
        if tb > 0:
            return rollback("neue Tracebacks: %s=%d" % (DASH_SVC, tb))
        print("OK %s: port=%d, dienste=%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            MARKER, port, DASH_SVC, _svc_state(DASH_SVC),
            "/".join("%s:%d" % (k, v) for k, v in codes.items()), tb, ch_txt, bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


if __name__ == "__main__":
    try:
        app_dir = os.environ.get("NAV_EZ_APP_DIR") or DEFAULT_APP_DIR
        backup_base = os.environ.get("NAV_EZ_BACKUP_BASE") or DEFAULT_BACKUP_BASE
        restart = os.environ.get("NAV_EZ_NO_RESTART") != "1"
        sys.exit(apply_live(app_dir, backup_base, restart=restart))
    except Exception as ex:
        print("FEHLER: %s: %s" % (type(ex).__name__, ex), file=sys.stderr)
        sys.exit(1)
