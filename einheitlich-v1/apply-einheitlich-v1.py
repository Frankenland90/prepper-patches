#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotenter Installer einheitlich-v1: /pi Canvas-Breite, Zusatzinfos auf 9 weiteren Seiten, /energie Komma, Stand TT.MM. HH:MM, Leertexte/Technikhinweis, Drohnen-Tabelle, Titel/Badges/Flex-Wrap, Cache-Control no-store."""
import datetime
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

PATCH_ID = "einheitlich-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "150"))
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"

DASH_BASE = "dc3747770a596027"
DASH_TARGET = "58a88eb779ffed39"
LAGE_BASE = "9799c376b53b01fe"
LAGE_TARGET = "30b38e2c9c3f5e18"
ZUS_BASE = "dd1a42ee3c8fe62c"
ZUS_TARGET = "723b4e135751d16d"
DR_BASE = "3b6b779618b03fb0"
DR_TARGET = "d492d8205f63d28a"
FC_BASE = "1693f5b2884e3793"
FC_TARGET = "72d64a8c2d6c6665"

ALL_22_ROUTES = (
    "/", "/energie", "/lokale-energie", "/speicher", "/umwelt", "/system",
    "/luft", "/pegel", "/adsb", "/zuhause", "/mesh", "/mesh2", "/news",
    "/funk", "/pi", "/medizin", "/drohnen", "/sonde", "/wetter",
    "/rundfunk", "/aprs", "/meteor",
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sha16(data):
    return sha(data)[:16]


def run_cmd(cmd, timeout=90):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError("%s -> %s %s" % (" ".join(cmd), p.returncode, (p.stdout or "")[-300:]))
    return (p.stdout or "").strip()


def atomic_write(path, data, mode=0o644, uid=None, gid=None):
    path = Path(path)
    tmp = path.with_name(path.name + ".einheitlichv1.tmp")
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, mode)
        if uid is not None and gid is not None:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def compile_python_strict(path):
    p = subprocess.run(
        [sys.executable, "-W", "error::SyntaxWarning", "-m", "py_compile", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
    )
    if p.returncode != 0:
        raise RuntimeError("Compile/SyntaxWarning %s: %s" % (Path(path).name, (p.stdout or "").strip()[-300:]))


def detect_port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", txt, re.M)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 65535 and val not in (8000, 8080):
                    return val
    except Exception:
        pass
    return 5000


def fetch_url(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.getcode(), raw.decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        return exc.code, "", str(exc)
    except Exception as exc:
        return 0, "", str(exc)


def rep1(src, old, new, label):
    c = src.count(old)
    if c != 1:
        raise RuntimeError("%s: count=%d" % (label, c))
    return src.replace(old, new, 1)


EH_BLOCK = r'''
# ===== einheitlichV1: einheitliche Kacheltitel/Badges/Flex-Wrap, Stand TT.MM. HH:MM, Leertexte/Technikhinweis, Energie-Komma, Cache-Control no-store =====
import re as _eh_re
from datetime import datetime as _eh_dt

_EH_CSS = (
    '<style id="eh-css">'
    'canvas{max-width:100%}'
    '.dt2-btns,.dr-btn-row,.sp-btns{flex-wrap:wrap!important}'
    '.card > .title,.card .fu-hd > .title,.card > h2,.sp-card > .sp-title{font-size:0.75rem;font-weight:600;letter-spacing:0.06em;color:#94a3b8;text-transform:uppercase;margin:0 0 8px}'
    '.dr-badge,.sp-badge,.tb-chip,.fu-pill,.np-pill,.zuh-badge{display:inline-flex;align-items:center;border-radius:999px;font-size:0.72rem;font-weight:600;line-height:1.3;padding:2px 8px}'
    '</style>'
)

_EH_SKIP_RE = _eh_re.compile(r'(<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>|<textarea\b[^>]*>.*?</textarea>)', _eh_re.S | _eh_re.I)
_EH_STAND_FULL_RE = _eh_re.compile(r'Stand\s*[:·]?\s*(?:<b>)?(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})(?::\d{2})?(?:\s*ME[S]?Z)?(?:</b>)?')
_EH_STAND_SHORT_RE = _eh_re.compile(r'Stand\s*[:·]?\s*(?:<b>)?(\d{2})\.(\d{2})\.\s+(\d{2}):(\d{2})(?::\d{2})?(?:\s*ME[S]?Z)?(?:</b>)?')
_EH_BARE_TS_RE = _eh_re.compile(r'>(\s*)(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2}):(\d{2})(\s*)<')
_EH_AKT_FREQ_RE = _eh_re.compile(r'Aktualisiert:\s*(<span[^>]*id="freq-updated"[^>]*>)(\d{2}:\d{2})(?::\d{2})?(</span>)')
_EH_ENERGIE_DOT_RE = _eh_re.compile(r'(?<![\d.])(\d+)\.(\d+)(?!\.\d)(?=\s*(?:€|ct|%|GW|MW))')
_EH_EMPTY_NO_DATA_RE = _eh_re.compile(r'>(\s*)(?:[Kk]eine Daten|noch keine|Noch keine Verlaufsdaten|Noch kein Verlauf\.|Noch keine Bilder\.|Noch keine Meldung|noch keine Ereignisse|noch nichts empfangen)(\s*)<')
_EH_EMPTY_UNREACH_RE = _eh_re.compile(r'>(\s*)(?:Feed gerade nicht lesbar)(\s*)<')


def _eh_fmt_stand(dd, mm, yyyy, hh, mi):
    try:
        cur_y = _eh_dt.now().year
        y_part = '' if (not yyyy or int(yyyy) == cur_y) else str(yyyy)
        return 'Stand %s.%s.%s %s:%s' % (dd, mm, y_part, hh, mi)
    except Exception:
        return 'Stand %s.%s. %s:%s' % (dd, mm, hh, mi)


def _eh_transform_chunk(chunk, path):
    try:
        chunk = _EH_STAND_FULL_RE.sub(lambda m: _eh_fmt_stand(m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)), chunk)
        chunk = _EH_STAND_SHORT_RE.sub(lambda m: 'Stand %s.%s. %s:%s' % (m.group(1), m.group(2), m.group(3), m.group(4)), chunk)
        chunk = _EH_BARE_TS_RE.sub(lambda m: '>' + m.group(1) + _eh_fmt_stand(m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)) + m.group(8) + '<', chunk)
        if 'freq-updated' in chunk:
            today_dm = _eh_dt.now().strftime('%d.%m.')
            chunk = _EH_AKT_FREQ_RE.sub(lambda m: 'Stand ' + today_dm + ' ' + m.group(1) + m.group(2) + m.group(3), chunk)
        chunk = _EH_EMPTY_NO_DATA_RE.sub(lambda m: '>' + m.group(1) + 'Noch keine Daten' + m.group(2) + '<', chunk)
        chunk = _EH_EMPTY_UNREACH_RE.sub(lambda m: '>' + m.group(1) + 'Quelle nicht erreichbar' + m.group(2) + '<', chunk)
        if 'Hinweis: E3DC Speicher nicht erreichbar' in chunk:
            chunk = chunk.replace('Hinweis: E3DC Speicher nicht erreichbar (nur Hinweis, keine Lageänderung)', 'Technikhinweis: E3DC Speicher nicht erreichbar (nur Hinweis, keine Lageänderung)')
        if 'ALFA-Monitor (alfa_mon) meldet Status' in chunk:
            chunk = chunk.replace('Technikhinweis: ALFA-Monitor (alfa_mon) meldet Status "offline". Hinweis erscheint nur auf /drohnen und /funk, nicht auf der Lage-Seite.', 'Technikhinweis: ALFA-Monitor (alfa_mon) offline (nur Hinweis, keine Lageänderung)')
        if path == '/energie':
            chunk = _EH_ENERGIE_DOT_RE.sub(lambda m: m.group(1) + ',' + m.group(2), chunk)
    except Exception as e:
        print('einheitlichV1 chunk:', e, flush=True)
    return chunk


def _eh_transform_html(body, path):
    try:
        if 'id="eh-css"' not in body and '</head>' in body:
            body = body.replace('</head>', _EH_CSS + '</head>', 1)
        parts = _EH_SKIP_RE.split(body)
        for i in range(0, len(parts), 2):
            if parts[i]:
                parts[i] = _eh_transform_chunk(parts[i], path)
        return ''.join(parts)
    except Exception as e:
        print('einheitlichV1 html:', e, flush=True)
        return body


def _eh_after(resp):
    try:
        from flask import request as _eh_req
        path = _eh_req.path or ''
        mt = resp.mimetype or ''
        if not path.startswith('/static/'):
            if 'Cache-Control' not in resp.headers:
                if mt == 'text/html' or (path.startswith('/api/') and mt == 'application/json'):
                    resp.headers['Cache-Control'] = 'no-store'
        if _eh_req.method != 'GET' or resp.status_code != 200 or resp.direct_passthrough or resp.is_streamed:
            return resp
        if mt != 'text/html' or resp.headers.get('Content-Encoding'):
            return resp
        body = resp.get_data(as_text=True)
        nb = _eh_transform_html(body, path)
        if nb != body:
            resp.set_data(nb)
    except Exception as e:
        print('einheitlichV1 after:', e, flush=True)
    return resp


try:
    if not any(getattr(f, '__name__', '') == '_eh_after' for f in app.after_request_funcs.get(None, [])):
        app.after_request(_eh_after)
except Exception as _eh_e:
    print('einheitlichV1 hook:', _eh_e, flush=True)
# ===== /einheitlichV1 =====
'''


def patch_zusatzinfo(z):
    z = rep1(z, 'VERSION = "zi4-alle"', 'VERSION = "zi5-alle"', 'z version')
    z = rep1(z,
        '    "/rundfunk": "rundfunk", "/aprs": "aprs", "/meteor": "meteor", "/dabhist": "dabhist",\n}',
        '    "/rundfunk": "rundfunk", "/aprs": "aprs", "/meteor": "meteor", "/dabhist": "dabhist",\n    "/wetter": "wetter", "/sonde": "sonde", "/system": "system", "/medizin": "medizin",\n}',
        'z slug')
    z = rep1(z,
        'SOLL_SEITEN = ("/energie", "/speicher", "/luft", "/pegel", "/lokale-energie", "/umwelt", "/adsb", "/zuhause", "/mesh", "/pi", "/funk", "/drohnen")',
        'SOLL_SEITEN = ("/energie", "/speicher", "/luft", "/pegel", "/lokale-energie", "/umwelt", "/adsb", "/zuhause", "/mesh", "/pi", "/funk", "/drohnen", "/wetter", "/sonde", "/system", "/mesh2", "/news", "/rundfunk", "/aprs", "/meteor", "/medizin")',
        'z soll')
    new_rules = '''        _r("drohnen.wlan_nachbarn", [], keep=[], id="drWhNbDetailsNone"),  # drohnen-wlan-komplett-v1
    ],
    "/wetter": [
        _r("wetter.online", [_C + ":not(.title)"], keep=[], kopf=_C + ".title", id="wk1"),
        _r("wetter.prog", [_C + ":not(.title)"], keep=[], kopf=_C + ".title", id="wk3"),
        _r("wetter.ampel", [_C + ":not(.title)"], keep=[], kopf=_C + ".title", id="wk2"),
        _r("wetter.lern", [_C + ":not(.title)"], keep=[], kopf=_C + ".title", id="wk4"),
    ],
    "/sonde": [
        _r("sonde.live", [".sp-card > :not(.sp-title)"], keep=[], kopf=".sp-title", id="spLiveCard"),
        _r("sonde.profil", [".sp-card > :not(.sp-title)"], keep=[], kopf=".sp-title", id="spProfileCard"),
        _r("sonde.radar", [".sp-card > :not(.sp-title)"], keep=[], kopf=".sp-title", id="spRadarCard"),
        _r("sonde.tbeam", [".sp-card > :not(.sp-title)"], keep=[], qc=[".sp-b-bad"], kopf=".sp-title", id="spTbeamCard"),
    ],
    "/system": [
        _r("system.dwd", [_C + '.small[style*="margin-bottom:6px"]', ".umw-ft", _C + '.small[style*="margin-top:4px"]'], keep=[], qc=[_C + ".big", _C + ".small"], titel="DWD Warnungen"),
        _r("system.wetter", [_C + ".small", _C + "div[style]", ".umw-ft", "#meshWeatherStatus", ".umw-ml"], keep=[], qc=[_C + ".small"], titel="Wetter Kalchreuth"),
        _r("system.wbi", [_C + ".small", ".umw-ft"], qc=[_C + ".big", _C + ".small"], titel="DWD WBI"),
        _r("system.odl", [_C + 'div[style]:not([style*="font-size"])', ".umw-ft", "#odlMeshStatus"], keep=[], qc=[_C + ".small"], titel="Strahlung (ODL)"),
        _r("system.sonne", [".umw-gs", ".umw-ft", "#spaceStatus"], keep=[], qc=[_C + ".big", _C + ".small"], titel="Sonnenaktivit"),
        _r("system.usbw", [".usbw-more"], keep=[], q=["#usbwBox.usbw-alert"], id="usbwBox"),
        _r("system.logbericht", [_C + ":not(:first-child)"], keep=[], kopf=_C + "div:first-child", id="logberichtBox"),
    ],
    "/mesh2": [
        _r("mesh2.verlauf", [_C + "form", "#bridgeOut"], keep=[], q=[".bad"], titel="Verlauf"),
        _r("mesh2.senden", [_C + ":not(.title)"], keep=[], titel="Senden"),
    ],
    "/news": [
        _r("news.f", [_C + "ul", _C + ".small"], keep=[], serie=r"([A-Za-z0-9ÄÖÜäöüß]{2,})"),
    ],
    "/rundfunk": [
        _r("rundfunk.head", [_C + ":not(.title)"], keep=[], kopf=".title", id="sdrHead"),
    ],
    "/aprs": [
        _r("aprs.head", [_C + ":not(.title)"], keep=[], kopf=".title", id="sdrHead"),
    ],
    "/meteor": [
        _r("meteor.status", [_C + ":not(.fu-hd)"], keep=[], q=[".fu-pill.gelb", ".fu-pill.rot"], kopf=".fu-hd", titel="Meteor-M Wettersatellit"),
        _r("meteor.ueberflug", [_C + ":not(.title)"], keep=[], titel="Nächste Überflüge"),
        _r("meteor.bilder", [_C + ":not(.title)"], keep=[], titel="Bilder"),
    ],
    "/medizin": [
        _r("medizin.wikimed", [".med-body"], keep=[], kopf=".title", id="medCard"),
    ],'''
    z = rep1(z, '        _r("drohnen.wlan_nachbarn", [], keep=[], id="drWhNbDetailsNone"),  # drohnen-wlan-komplett-v1\n    ],', new_rules, 'z rules')
    z = rep1(z, 'function mk(t){if(t._zb)return;', 'function mk(t){if(t._zb&&t.contains(t._zb))return;', 'z mk')
    z = rep1(z,
        '    if \'<div data-zi="%s"\' % k in html:\n        return html, [k]\n    if regel.get("in") or regel.get("id"):\n        ziel = (regel.get("in") or regel.get("id")).lstrip("#")\n        m = re.search(r\'\\bid="%s"\' % re.escape(ziel), html)\n        if not m:\n            return html, []\n        if regel.get("id"):\n            i = html.rfind("<", 0, m.start())\n        else:\n            i = html.rfind(\'<div class="card\', 0, m.start())\n        if i < 0 or not html.startswith("<div", i):\n            return html, []\n        return html[:i + 4] + \' data-zi="%s"\' % k + html[i + 4:], [k]\n    m = re.search(r\'<div class="card([^"]*)"([^>]*)>\' + _ZW + r\'<div class="title[^"]*"[^>]*>[^<]*?\' + re.escape(regel["titel"]), html, re.S)',
        '    if \'data-zi="%s"\' % k in html:\n        return html, [k]\n    if regel.get("in") or regel.get("id"):\n        ziel = (regel.get("in") or regel.get("id")).lstrip("#")\n        m = re.search(r\'\\bid="%s"\' % re.escape(ziel), html)\n        if not m:\n            return html, []\n        if regel.get("id"):\n            i = html.rfind("<", 0, m.start())\n        else:\n            i = html.rfind(\'<div class="card\', 0, m.start())\n        if i < 0:\n            return html, []\n        if html.startswith("<div", i):\n            off = 4\n        elif html.startswith("<section", i):\n            off = 8\n        else:\n            return html, []\n        return html[:i + off] + \' data-zi="%s"\' % k + html[i + off:], [k]\n    m = re.search(r\'<div class="card([^"]*)"([^>]*)>\' + _ZW + r\'(?:<div class="fu-hd"[^>]*>\' + _ZW + r\')?<div class="title[^"]*"[^>]*>[^<]*?\' + re.escape(regel["titel"]), html, re.S)',
        'z tag')
    z = rep1(z,
        '        n1 = in_seite(h, "/news")\n        assert n1 != h and n1.count("zi-data") == 1 and n1.replace(INERT, "") == h and in_seite(n1, "/news") == n1\n        assert in_seite(h, "/") .count("zi-data") == 1 and \'data-zi=\' not in in_seite(h, "/") and \'id="zi-css"\' not in in_seite(h, "/")\n        assert in_seite(h, "/api/x") == h and in_seite("<html>x</html>", "/energie") == "<html>x</html>" and in_seite(h, "/medizin") == h',
        '        n1 = in_seite(h, "/karte")\n        assert n1 != h and n1.count("zi-data") == 1 and n1.replace(INERT, "") == h and in_seite(n1, "/karte") == n1\n        assert in_seite(h, "/") .count("zi-data") == 1 and \'data-zi=\' not in in_seite(h, "/") and \'id="zi-css"\' not in in_seite(h, "/")\n        assert in_seite(h, "/api/x") == h and in_seite("<html>x</html>", "/energie") == "<html>x</html>" and in_seite(h, "/unbekannt") == h',
        'z selbsttest')
    z = rep1(z,
        'assert "/" not in RULES and "/medizin" not in RULES and "/news" not in RULES and "/mesh2" not in RULES, "Lage-Seite darf nie Regeln haben"',
        'assert "/" not in RULES, "Lage-Seite darf nie Regeln haben"',
        'z selbsttest lage')
    return z


def patch_drohnen(dr):
    return rep1(dr,
        '.dr-tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}\ntable.dr-tbl{width:100%;border-collapse:collapse;font-size:.84rem;min-width:660px}\ntable.dr-tbl th,table.dr-tbl td{text-align:left;padding:6px 7px;border-bottom:1px solid #334155;vertical-align:top;overflow-wrap:break-word;min-width:0}\ntable.dr-tbl th{color:#94a3b8;font-weight:600;font-size:.78rem;white-space:nowrap}',
        '.dr-tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}\ntable.dr-tbl{table-layout:fixed;width:100%;border-collapse:collapse;font-size:.72rem}\ntable.dr-tbl th,table.dr-tbl td{text-align:left;padding:4px 3px;border-bottom:1px solid #334155;vertical-align:top;overflow-wrap:anywhere;word-break:break-word;min-width:0}\ntable.dr-tbl th{color:#94a3b8;font-weight:600;font-size:.68rem;white-space:normal}',
        'drohnen table css')


def patch_lage_pages(lp):
    lp = rep1(lp,
        '  .top { padding: 10px 12px; background: #1e293b; border-bottom: 1px solid #334155; flex-shrink: 0; }',
        '  .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 12px; }\n  .title { font-size: 0.75rem; letter-spacing: 0.06em; color: #94a3b8; margin-bottom: 8px; text-transform: uppercase; }\n  .small { font-size: 0.8rem; color: #94a3b8; }\n  .top { padding: 10px 12px; background: #1e293b; border-bottom: 1px solid #334155; flex-shrink: 0; }',
        'med css')
    lp = rep1(lp,
        '  <div class="top">\n    <h1>🩺 WikiMed offline · <a href="http://192.168.178.99:8080" target="_blank">Vollbild öffnen</a></h1>\n  </div>\n  <iframe src="http://192.168.178.99:8080" title="WikiMed"></iframe>',
        '  <div class="card" id="medCard" style="margin:0 12px 12px;flex:1;display:flex;flex-direction:column">\n    <div class="title">🩺 WikiMed offline</div>\n    <div class="med-body" style="flex:1;display:flex;flex-direction:column">\n      <div class="small" style="margin-bottom:6px"><a href="http://192.168.178.99:8080" target="_blank" style="color:#38bdf8">Vollbild öffnen</a></div>\n      <iframe src="http://192.168.178.99:8080" title="WikiMed"></iframe>\n    </div>\n  </div>',
        'med card')
    lp = rep1(lp, "{{ '%.2f'|format(strom.value.current) }}", "{{ ('%.2f'|format(strom.value.current)).replace('.', ',') }}", 'en strom')
    lp = rep1(lp, "{{ rohoel.value.brent or '–' }} €", "{{ (rohoel.value.brent|string).replace('.', ',') if rohoel.value.brent is not none else '–' }} €", 'en oil')
    lp = rep1(lp, "{{ kraftstoff.value.diesel or '–' }} €", "{{ (kraftstoff.value.diesel|string).replace('.', ',') if kraftstoff.value.diesel is not none else '–' }} €", 'en diesel')
    lp = rep1(lp, "{{ load.value.load_gw if load is defined and load.value else '–' }}", "{{ (load.value.load_gw|string).replace('.', ',') if load is defined and load.value and load.value.load_gw is not none else '–' }}", 'en load_gw')
    lp = rep1(lp, "{{ load.value.residual_gw if load is defined and load.value else '–' }}", "{{ (load.value.residual_gw|string).replace('.', ',') if load is defined and load.value and load.value.residual_gw is not none else '–' }}", 'en res_gw')
    lp = rep1(lp, "{{ load.value.ren_share_load if load is defined and load.value else '–' }}", "{{ (load.value.ren_share_load|string).replace('.', ',') if load is defined and load.value and load.value.ren_share_load is not none else '–' }}", 'en rsl')
    lp = rep1(lp, "{{ load.value.ren_share_gen if load is defined and load.value else '–' }}", "{{ (load.value.ren_share_gen|string).replace('.', ',') if load is defined and load.value and load.value.ren_share_gen is not none else '–' }}", 'en rsg')
    lp = rep1(lp, "{{ mix.value.renew if mix is defined and mix.value else '–' }}", "{{ (mix.value.renew|string).replace('.', ',') if mix is defined and mix.value and mix.value.renew is not none else '–' }}", 'en mix')
    lp = rep1(lp, "<b>{{ pct }}%</b>", "<b>{{ (pct|string).replace('.', ',') }}%</b>", 'en pct')
    for k in ('gold', 'silver', 'btc', 'eth'):
        lp = rep1(lp, "{{ metalle.value.%s or '–' }} €" % k, "{{ (metalle.value.%s|string).replace('.', ',') if metalle.value.%s is not none else '–' }} €" % (k, k), 'en ' + k)
        lp = rep1(lp, "{{ metalle.value.%s_trend }}" % k, "{{ (metalle.value.%s_trend|string).replace('.', ',') }}" % k, 'en ' + k + '_t')
    lp = rep1(lp,
        'function makeChart(id, labels, values, color, unit) {',
        "function _de(v, d){ var n = Number(v); return isFinite(n) ? n.toFixed(d).replace('.', ',') : '–'; }\nfunction makeChart(id, labels, values, color, unit) {",
        'en _de')
    lp = rep1(lp,
        "  if (hiEl && hiPt) hiEl.textContent = _fmtHiLoDt(hiPt.t, _dmO[hiI]) + ' · ' + Number(hiPt.v).toFixed(2) + ' €';\n  if (loEl && loPt) loEl.textContent = _fmtHiLoDt(loPt.t, _dmO[loI]) + ' · ' + Number(loPt.v).toFixed(2) + ' €';",
        "  if (hiEl && hiPt) hiEl.textContent = _fmtHiLoDt(hiPt.t, _dmO[hiI]) + ' · ' + _de(hiPt.v, 2) + ' €';\n  if (loEl && loPt) loEl.textContent = _fmtHiLoDt(loPt.t, _dmO[loI]) + ' · ' + _de(loPt.v, 2) + ' €';",
        'en oil hilo')
    lp = rep1(lp,
        "    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },\n      scales: {\n        x: { display: true, ticks: { color: '#64748b', font: { size: 8 }, maxRotation: 0, maxTicksLimit: 5 }, grid: { display: false } },\n        y: { display: true, min: dMin === dMax ? dMin-1 : dMin, max: dMin === dMax ? dMax+1 : dMax,\n          ticks: { color: '#64748b', font: { size: 8 }, maxTicksLimit: 2,\n            callback: function(v) {\n              if (Math.abs(v - dMin) < 1e-6) return dMin.toFixed(2) + ' €';\n              if (Math.abs(v - dMax) < 1e-6) return dMax.toFixed(2) + ' €';\n              return '';\n            } },",
        "    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { callbacks: { label: function(c){ return _de(c.parsed.y, 2) + ' €'; } } } },\n      scales: {\n        x: { display: true, ticks: { color: '#64748b', font: { size: 8 }, maxRotation: 0, maxTicksLimit: 5 }, grid: { display: false } },\n        y: { display: true, min: dMin === dMax ? dMin-1 : dMin, max: dMin === dMax ? dMax+1 : dMax,\n          ticks: { color: '#64748b', font: { size: 8 }, maxTicksLimit: 2,\n            callback: function(v) {\n              if (Math.abs(v - dMin) < 1e-6) return _de(dMin, 2) + ' €';\n              if (Math.abs(v - dMax) < 1e-6) return _de(dMax, 2) + ' €';\n              return '';\n            } },",
        'en oil chart')
    lp = rep1(lp,
        "  if (hiEl && hiPt) hiEl.textContent = _fmtHiLoDt(hiPt.t, _dmD[hiI]) + ' · ' + Number(hiPt.v).toFixed(3) + ' €';\n  if (loEl && loPt) loEl.textContent = _fmtHiLoDt(loPt.t, _dmD[loI]) + ' · ' + Number(loPt.v).toFixed(3) + ' €';",
        "  if (hiEl && hiPt) hiEl.textContent = _fmtHiLoDt(hiPt.t, _dmD[hiI]) + ' · ' + _de(hiPt.v, 3) + ' €';\n  if (loEl && loPt) loEl.textContent = _fmtHiLoDt(loPt.t, _dmD[loI]) + ' · ' + _de(loPt.v, 3) + ' €';",
        'en diesel hilo')
    lp = rep1(lp,
        "    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },\n      scales: {\n        x: { display: true, ticks: { color: '#64748b', font: { size: 8 }, maxRotation: 0, maxTicksLimit: 5 }, grid: { display: false } },\n        y: { display: true, min: dMin === dMax ? dMin-0.05 : dMin, max: dMin === dMax ? dMax+0.05 : dMax,\n          ticks: { color: '#64748b', font: { size: 8 }, maxTicksLimit: 2,\n            callback: function(v) {\n              if (Math.abs(v - dMin) < 1e-6) return dMin.toFixed(3) + ' €';\n              if (Math.abs(v - dMax) < 1e-6) return dMax.toFixed(3) + ' €';\n              return '';\n            } },",
        "    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { callbacks: { label: function(c){ return _de(c.parsed.y, 3) + ' €'; } } } },\n      scales: {\n        x: { display: true, ticks: { color: '#64748b', font: { size: 8 }, maxRotation: 0, maxTicksLimit: 5 }, grid: { display: false } },\n        y: { display: true, min: dMin === dMax ? dMin-0.05 : dMin, max: dMin === dMax ? dMax+0.05 : dMax,\n          ticks: { color: '#64748b', font: { size: 8 }, maxTicksLimit: 2,\n            callback: function(v) {\n              if (Math.abs(v - dMin) < 1e-6) return _de(dMin, 3) + ' €';\n              if (Math.abs(v - dMax) < 1e-6) return _de(dMax, 3) + ' €';\n              return '';\n            } },",
        'en diesel chart')
    lp = rep1(lp,
        "  if (hiEl && hiPt) hiEl.textContent = (hiPt.t || '–') + ' · ' + Number(hiPt.v).toFixed(2) + ' ct';\n  if (loEl && loPt) loEl.textContent = (loPt.t || '–') + ' · ' + Number(loPt.v).toFixed(2) + ' ct';",
        "  if (hiEl && hiPt) hiEl.textContent = (hiPt.t || '–') + ' · ' + _de(hiPt.v, 2) + ' ct';\n  if (loEl && loPt) loEl.textContent = (loPt.t || '–') + ' · ' + _de(loPt.v, 2) + ' ct';",
        'en strom hilo')
    lp = rep1(lp,
        "    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },\n      scales: {\n        x: { display: true, ticks: { color: '#64748b', font: { size: 8 }, maxRotation: 0, maxTicksLimit: 5 }, grid: { display: false } },\n        y: { display: true, min: yMin, max: yMax,\n          ticks: { color: '#64748b', font: { size: 8 }, maxTicksLimit: 2,\n            callback: function(v) {\n              if (Math.abs(v - yMin) < 1e-6) return yMin.toFixed(2) + ' ct';\n              if (Math.abs(v - yMax) < 1e-6) return yMax.toFixed(2) + ' ct';\n              return '';\n            } },",
        "    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { callbacks: { label: function(c){ return _de(c.parsed.y, 2) + ' ct'; } } } },\n      scales: {\n        x: { display: true, ticks: { color: '#64748b', font: { size: 8 }, maxRotation: 0, maxTicksLimit: 5 }, grid: { display: false } },\n        y: { display: true, min: yMin, max: yMax,\n          ticks: { color: '#64748b', font: { size: 8 }, maxTicksLimit: 2,\n            callback: function(v) {\n              if (Math.abs(v - yMin) < 1e-6) return _de(yMin, 2) + ' ct';\n              if (Math.abs(v - yMax) < 1e-6) return _de(yMax, 2) + ' ct';\n              return '';\n            } },",
        'en strom chart')
    return lp


def patch_dashboard(db):
    if 'einheitlichV1' in db:
        return db
    db = rep1(db,
        '#stBox .chart-box{height:70px;margin-top:6px;position:relative}',
        '#stBox .chart-box{height:70px;margin-top:6px;position:relative;max-width:100%;overflow:hidden}\n#stTileChart{display:block;max-width:100%!important;width:100%!important;height:100%!important}',
        'pi canvas css')
    db = rep1(db,
        '.dt2-btns{display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:nowrap;min-width:0}',
        '.dt2-btns{display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap;min-width:0}',
        'dt2-btns wrap')
    anchor = chr(10) + 'if __name__ == "__main__":' + chr(10) + '    # sourceWatch final'
    return rep1(db, anchor, chr(10) + EH_BLOCK + anchor, 'db anchor')


def patch_fullcheck(src, d_bytes, l_bytes, z_bytes):
    out = src
    out = rep1(out, 'DASH_SHA16="' + DASH_BASE + '"', 'DASH_SHA16="' + DASH_TARGET + '"', "fc dash sha")
    out = rep1(out, 'DASH_BYTES="' + chr(36) + '{FC_DASH_BYTES:-1823152}"', 'DASH_BYTES="' + chr(36) + '{FC_DASH_BYTES:-' + str(d_bytes) + '}"', "fc dash bytes")
    out = rep1(out, 'LAGE_SHA16="' + chr(36) + '{FC_LAGE_SHA16:-' + LAGE_BASE + '}"', 'LAGE_SHA16="' + chr(36) + '{FC_LAGE_SHA16:-' + LAGE_TARGET + '}"', "fc lage sha")
    out = rep1(out, 'LAGE_BYTES="' + chr(36) + '{FC_LAGE_BYTES:-259728}"', 'LAGE_BYTES="' + chr(36) + '{FC_LAGE_BYTES:-' + str(l_bytes) + '}"', "fc lage bytes")
    out = rep1(out, 'ZUS_SHA16="' + chr(36) + '{FC_ZUS_SHA16:-' + ZUS_BASE + '}"', 'ZUS_SHA16="' + chr(36) + '{FC_ZUS_SHA16:-' + ZUS_TARGET + '}"', "fc zus sha")
    out = rep1(out, 'ZUS_BYTES="' + chr(36) + '{FC_ZUS_BYTES:-52782}"', 'ZUS_BYTES="' + chr(36) + '{FC_ZUS_BYTES:-' + str(z_bytes) + '}"', "fc zus bytes")
    return out


def health_check():
    if os.environ.get("PREPPER_SKIP_HEALTH") == "1":
        return
    port = detect_port()
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + WAIT_S
    last_err = ""
    while time.time() < deadline:
        code, body, err = fetch_url(base + "/api/ping/history", timeout=10)
        if code == 200 and '"history"' in body:
            break
        last_err = err or ("HTTP %s" % code)
        time.sleep(2.0)
    else:
        raise RuntimeError("Server/sysBoot nicht bereit nach %ds (%s)" % (int(WAIT_S), last_err))
    for route in ALL_22_ROUTES:
        code, body, err = fetch_url(base + route, timeout=25)
        if code != 200 or len(body) < 150:
            raise RuntimeError("Healthcheck %s fehlgeschlagen: code=%s len=%d err=%s" % (route, code, len(body), err))


def rollback(backup, originals, meta):
    errs = []
    for path, data in originals.items():
        try:
            m = meta[path]
            atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
            if Path(path).read_bytes() != data:
                errs.append("Verify-Rollback %s" % path)
        except Exception as exc:
            errs.append("%s: %s" % (path, exc))
    if not SKIP_SYSTEMD:
        try:
            run_cmd(["systemctl", "restart", DASH], timeout=90)
        except Exception as exc:
            errs.append("systemctl restart: %s" % exc)
    if errs:
        print("ROLLBACK-WARNUNG: " + "; ".join(errs), file=sys.stderr)
    else:
        print("Rollback erfolgreich aus %s" % backup, file=sys.stderr)


def main():
    lockfile = None
    try:
        BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
        lockpath = BACKUP_ROOT / (".%s.lock" % PATCH_ID)
        lockfile = open(lockpath, "w")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        dash_p = APP_DIR / "dashboard.py"
        lage_p = APP_DIR / "lage_pages.py"
        zus_p = APP_DIR / "zusatzinfo.py"
        dr_p = APP_DIR / "drohnen_page.py"
        for p in (dash_p, lage_p, zus_p, dr_p):
            if not p.is_file():
                raise RuntimeError("%s fehlt in %s" % (p.name, APP_DIR))

        dash_orig = dash_p.read_bytes()
        lage_orig = lage_p.read_bytes()
        zus_orig = zus_p.read_bytes()
        dr_orig = dr_p.read_bytes()
        dash_h, lage_h, zus_h, dr_h = sha16(dash_orig), sha16(lage_orig), sha16(zus_orig), sha16(dr_orig)

        fc_orig = FULLCHECK.read_bytes() if FULLCHECK.is_file() else None
        fc_h = sha16(fc_orig) if fc_orig is not None else None

        if dash_h == DASH_TARGET and lage_h == LAGE_TARGET and zus_h == ZUS_TARGET and dr_h == DR_TARGET:
            if fc_orig is None or fc_h == FC_TARGET:
                print("OK %s bereits installiert (dashboard=%s lage=%s zusatzinfo=%s drohnen=%s)" % (PATCH_ID, dash_h, lage_h, zus_h, dr_h))
                return 0

        for nm, h, exp in (
            ("dashboard.py", dash_h, DASH_BASE),
            ("lage_pages.py", lage_h, LAGE_BASE),
            ("zusatzinfo.py", zus_h, ZUS_BASE),
            ("drohnen_page.py", dr_h, DR_BASE),
        ):
            if h != exp:
                raise RuntimeError("Basis-Hash %s unerwartet: %s (erwartet %s)" % (nm, h, exp))
        if fc_orig is not None and fc_h != FC_BASE:
            raise RuntimeError("Basis-Hash fullcheck.sh unerwartet: %s (erwartet %s)" % (fc_h, FC_BASE))

        dash_new = patch_dashboard(dash_orig.decode("utf-8")).encode("utf-8")
        lage_new = patch_lage_pages(lage_orig.decode("utf-8")).encode("utf-8")
        zus_new = patch_zusatzinfo(zus_orig.decode("utf-8")).encode("utf-8")
        dr_new = patch_drohnen(dr_orig.decode("utf-8")).encode("utf-8")

        for nm, data, exp in (
            ("dashboard.py", dash_new, DASH_TARGET),
            ("lage_pages.py", lage_new, LAGE_TARGET),
            ("zusatzinfo.py", zus_new, ZUS_TARGET),
            ("drohnen_page.py", dr_new, DR_TARGET),
        ):
            if sha16(data) != exp:
                raise RuntimeError("Ziel-Hash %s weicht ab: %s != %s" % (nm, sha16(data), exp))

        originals = {str(dash_p): dash_orig, str(lage_p): lage_orig, str(zus_p): zus_orig, str(dr_p): dr_orig}
        planned = {str(dash_p): dash_new, str(lage_p): lage_new, str(zus_p): zus_new, str(dr_p): dr_new}

        if fc_orig is not None:
            fc_new = patch_fullcheck(fc_orig.decode("utf-8"), len(dash_new), len(lage_new), len(zus_new)).encode("utf-8")
            if sha16(fc_new) != FC_TARGET:
                raise RuntimeError("Ziel-Hash fullcheck.sh weicht ab: %s != %s" % (sha16(fc_new), FC_TARGET))
            originals[str(FULLCHECK)] = fc_orig
            planned[str(FULLCHECK)] = fc_new

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUP_ROOT / ("%s-%s" % (PATCH_ID, stamp))
        backup.mkdir(parents=True, exist_ok=True)
        meta = {}
        for path, data in originals.items():
            st = os.stat(path)
            meta[path] = {"mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid}
            (backup / Path(path).name).write_bytes(data)

        try:
            for path, data in planned.items():
                m = meta[path]
                atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % path)
            for p in (dash_p, lage_p, zus_p, dr_p):
                compile_python_strict(p)
            if os.environ.get("PREPPER_FORCE_ROLLBACK_TEST") == "1":
                raise RuntimeError("simulierter Fehler fuer Rollback-Test")
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
            health_check()
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            print("dashboard.py sha16=%s" % sha16(dash_p.read_bytes()))
            print("lage_pages.py sha16=%s" % sha16(lage_p.read_bytes()))
            print("zusatzinfo.py sha16=%s" % sha16(zus_p.read_bytes()))
            print("drohnen_page.py sha16=%s" % sha16(dr_p.read_bytes()))
            if FULLCHECK.is_file():
                print("fullcheck.sh sha16=%s" % sha16(FULLCHECK.read_bytes()))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(backup, originals, meta)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    finally:
        try:
            if lockfile is not None:
                lockfile.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
