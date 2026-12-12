#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-audit-haertung: 5 verifizierte Befunde der Pruefdurchlaeufe vom 12.12.2026 beheben (Frank).

dashboard.py (gezielte Anker-Ersetzungen, kein Volltext; exakter Vorher-/Nachher-SHA256):
  1. Tankerkoenig-Schluessel im Journal: print("Kraftstoff-Fehler:", e) -> _kraft_safe_err(e)
     (secret_util.safe_err, dazu eigene Maskierung von apikey=/key=/token= und des Schluesselwerts; Rueckfall ohne secret_util).
  2. /pegel: kein synchrones fetch_pegel() (2 x 25 s) mehr im Request. Die Seite rendert sofort aus data_store;
     ist der Seiten-Cache aelter als 120 s, holt ein Daemon-Thread (ein Lauf gleichzeitig, mind. 30 s Abstand) neu.
  3. /news: bei leerem Cache kein synchrones fetch_news() (4 x 10 s) mehr; gleicher Hintergrund-Mechanismus.
  4. /news: Feed-Links nur noch http:// oder https:// (case-insensitive, nach strip); javascript:/data:/vbscript: -> "".
lage_pages.py:
  5. {{ wetter.value.temp or '-' }} -> {{ wetter.value.temp if wetter.value.temp is defined and wetter.value.temp is not none else '-' }}
     (0,0 Grad wurde bisher als "-" angezeigt). Nur bei bekanntem Stand (Pi 310ea77a4ee396a4 / Box 53575268...) und eindeutigem
     Anker; sonst sauber uebersprungen (dashboard.py wird trotzdem gepatcht).
Alle anderen Dateien bleiben unveraendert (nur vorher/nachher verglichen). Backups <datei>.bak-audit-haertung-<zeit>
(Besitzer + Rechte wie Original, auch unter sudo), atomares Schreiben, Auto-Rollback ALLER geaenderten Dateien bei jedem Fehler
der Endpruefung. Neustart NUR prepper-dashboard.
Optionen: --selftest  --dry-run  --kein-neustart  --basis DIR  (--apply = Standardlauf)
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

sys.dont_write_bytecode = True   # nie __pycache__ (auch nicht als root) im Dashboard-Ordner anlegen

KENNUNG = "audit-haertung"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("HAERTUNG_URL") or "http://127.0.0.1:5000"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("HAERTUNG_BOOT_MAX") or 240)
MOD = "dashboard.py"
LP = "lage_pages.py"
START = ("f99d858f063056771da8c8e0e218513cc2e5f253451ac5ea74a543f31123f337", 1586408)   # nach Mondphasen-Patch
ENDE = ('47aaca98295d91964ecb237162e49af7fe2f7c7dd5167a643467313a90df6ce1', 1590363)
ERS = [
    ('kraftstoff-helfer',
     'def fetch_kraftstoff():\n    result = {"diesel": None}\n',
     'def _kraft_safe_err(e):  # auditHaertung: Tankerkoenig-URL (apikey=...) darf nie ungekuerzt ins Journal\n    try:\n        try:\n            from secret_util import safe_err as _se\n            s = str(_se(e))\n        except Exception:\n            s = str(e)\n        s = re.sub(r"(?i)((?:api[_-]?key|apikey|key|token|secret)=)[^&\\s\'\\"<>)]+", r"\\1***", s)\n        try:\n            k = str(TANKERKOENIG_API_KEY or "")\n            if len(k) >= 6:\n                s = s.replace(k, "***")\n        except Exception:\n            pass\n        return s[:300]\n    except Exception:\n        return "Fehler (Details unterdrueckt)"\n\n\ndef fetch_kraftstoff():\n    result = {"diesel": None}\n'),
    ('kraftstoff-log',
     '        print("Kraftstoff-Fehler:", e)\n',
     '        print("Kraftstoff-Fehler:", _kraft_safe_err(e))  # auditHaertung: Schluessel maskiert\n'),
    ('news-seite',
     '@app.route("/news")\ndef page_news():\n    raw = (data_store.get("news") or {}).get("value") or fetch_news()\n',
     '_AUDIT_BG = {}\n_AUDIT_BG_LOCK = threading.Lock()\n\n\ndef _audit_bg_anstossen(name, ziel, sperre_s=30):\n    """auditHaertung: ruft ziel() in einem Daemon-Thread auf, ohne die Anfrage zu blockieren.\n    Nie zwei Laeufe je name gleichzeitig, mindestens sperre_s Sekunden zwischen zwei Starts.\n    Rueckgabe: (Event, gestartet) oder (None, False)."""\n    try:\n        with _AUDIT_BG_LOCK:\n            st = _AUDIT_BG.setdefault(name, {"laeuft": False, "start": 0.0, "fertig": None})\n            jetzt = time.time()\n            if st["laeuft"] or (jetzt - st["start"]) < sperre_s:\n                return st["fertig"], False\n            ev = threading.Event()\n            st["laeuft"] = True\n            st["start"] = jetzt\n            st["fertig"] = ev\n\n        def _lauf():\n            try:\n                ziel()\n            except Exception as _e:\n                print("auditHaertung Hintergrund", name, ":", _e)\n            finally:\n                try:\n                    with _AUDIT_BG_LOCK:\n                        st["laeuft"] = False\n                finally:\n                    ev.set()\n\n        try:\n            threading.Thread(target=_lauf, name="audit-bg-" + str(name), daemon=True).start()\n        except Exception as _e:\n            with _AUDIT_BG_LOCK:\n                st["laeuft"] = False\n            ev.set()\n            print("auditHaertung Thread-Start", name, ":", _e)\n            return ev, False\n        return ev, True\n    except Exception as _e:\n        print("auditHaertung anstossen", name, ":", _e)\n        return None, False\n\n\ndef _news_seite_holen():\n    raw = fetch_news()\n    ok = isinstance(raw, dict) and any(isinstance(f, dict) and f.get("items") for f in (raw.get("feeds") or []))\n    if ok and not ((data_store.get("news") or {}).get("value")):\n        data_store["news"] = {"value": raw, "updated": raw.get("updated") or now_str()}\n\n\n@app.route("/news")\ndef page_news():\n    # auditHaertung: nie synchron fetch_news() im Request (bis 40 s bei Netzstoerung); leerer Cache -> Hintergrund-Abruf\n    raw = None\n    try:\n        raw = (data_store.get("news") or {}).get("value")\n    except Exception:\n        raw = None\n    if not raw:\n        try:\n            _audit_bg_anstossen("news", _news_seite_holen)\n        except Exception as _ne:\n            print("page_news:", _ne)\n        raw = {}\n    if not isinstance(raw, dict):\n        raw = {}\n'),
    ('pegel-seite',
     '@app.route("/pegel")\ndef page_pegel():\n    # pageStability pegelPageGuard\n    try:\n        _pv = fetch_pegel()\n    except Exception as _pe:\n        print("page_pegel:", _pe)\n        _pv = []\n    if isinstance(_pv, dict):\n        _pv = [_pv]\n    if not isinstance(_pv, list):\n        _pv = []\n    _pv = [x for x in _pv if isinstance(x, dict)]\n    # staleTs pegelPage — letzter guter Pegel, kein frischer Stempel bei Fehlfetch\n    stale_ts_put_pegel(_pv)\n',
     '_PEGEL_SEITE = {"ok_ts": 0.0}\n_PEGEL_SEITE_TTL = 120\n\n\ndef _pegel_seite_holen():\n    # auditHaertung: laeuft im Hintergrund-Thread, gleiche Auswertung wie frueher im Request\n    _pv = fetch_pegel()\n    if isinstance(_pv, dict):\n        _pv = [_pv]\n    if not isinstance(_pv, list):\n        _pv = []\n    _pv = [x for x in _pv if isinstance(x, dict)]\n    # staleTs pegelPage — letzter guter Pegel, kein frischer Stempel bei Fehlfetch\n    stale_ts_put_pegel(_pv)\n    if any(x.get("cm") is not None for x in _pv):\n        _PEGEL_SEITE["ok_ts"] = time.time()\n\n\ndef _pegel_seite_auffrischen():\n    if time.time() - _PEGEL_SEITE["ok_ts"] <= _PEGEL_SEITE_TTL:\n        return\n    ev, gestartet = _audit_bg_anstossen("pegel", _pegel_seite_holen)\n    if gestartet and ev is not None and _PEGEL_SEITE["ok_ts"] == 0.0:\n        ev.wait(0.5)  # nur beim allerersten Aufruf kurz auf einen schnellen Abruf warten\n\n\n@app.route("/pegel")\ndef page_pegel():\n    # pageStability pegelPageGuard; auditHaertung: nie synchron fetch_pegel() im Request (bis 50 s bei Netzstoerung)\n    try:\n        _pegel_seite_auffrischen()\n    except Exception as _pe:\n        print("page_pegel:", _pe)\n'),
    ('news-link',
     '                if title:\n                    items.append({"title": title[:180], "link": link or ""})\n',
     '                try:\n                    link = (link or "").strip()\n                    if not link.lower().startswith(("http://", "https://")):\n                        link = ""  # auditHaertung: nur http(s)-Links, kein javascript:/data:/vbscript:\n                except Exception:\n                    link = ""\n                if title:\n                    items.append({"title": title[:180], "link": link})\n'),
]
LP_PI = ("310ea77a4ee396a47db609e401ceb02c75c4713aea30a0df0115f94906ae9785", 232441)   # Pi-Stand 12.12.2026
LP_BOX = ("53575268841eb8ab6a77b93e7f652245c564c52151a63f4579dd14d5c2b05acb", 232243)  # Box-Stand (Tests)
LP_BEKANNT = {LP_PI, LP_BOX}
LP_ANKER = "{{ wetter.value.temp or '\u2013' }}"
LP_RE = re.compile(r"\{\{\s*wetter\.value\.temp\s+or\s+'\u2013'\s*\}\}")
LP_REST = re.compile(r"wetter\.value\.temp\s+or\b")
LP_NEU = "{{ wetter.value.temp if wetter.value.temp is defined and wetter.value.temp is not none else '\u2013' }}"
FEST = {
    "acars_wetter.py": ("fabb909f952f05ab11995e1e93c6f222d1f15aae3983ca8a99c55283930163fc", 124656),
    "adsb_erweitert.py": ("5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6", 126728),
    "database.py": ("8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3", 86070),
    "luft.py": ("a43362f0732324eba550891cfe3a1fd375663aa5fac69645b0c4c179a501ca1f", 14071),
    "flugfunk.py": ("909b77330ba94e5e71eb3d0552e8f17e35d7773450207b7d16a13ef33764aab4", 223757),
    "adsb_sonder_offline.json": ("ebbc3cbe5a508040604da745fdefa581023cfb4b255fbae143c138b31ef07d41", 7223),
    "zusatzinfo.py": ("9a61d80e62f479fd4728d26b80f43e82ce782972bad474f69935d0f871189d08", 48774),
    "mesh_bridge.py": ("3482f6e386cf26ce71ecbb4ddf2e60b431e6ae88f0e7ea350022a09173fa4e55", 24613),
    "mesh_bridge_bayern.py": ("c1176b457346ae49375a08428f0e47e80c5d4a39be043f1eeabbad6cffdd0107", 40976),
    "mesh_bridge_core.py": ("9e60c2306631d9c816e214c05e73b7e45ebd6c3d21b72fd0318ff40456417ffc", 24831),
}
FEST_INFO = ("prepper_sdr.py", "fullcheck.sh", "eddn_atis.py", "acars_kachel.py", "acars_klar.py", "secret_util.py")
SEITEN = ["/", "/adsb", "/funk", "/umwelt", "/luft", "/dabhist", "/pi", "/pegel", "/news", "/system"]
APIS = ["/api/acars?interessant=0", "/api/lage_grund", "/api/adsb/pro"]
MUSS_200 = ("/pegel", "/news", "/umwelt", "/system", "/api/lage_grund")

HOLE = None
RUN = None
SCHLAF = None
FIX_DAUER = 1.0       # Sekunden, die der simulierte langsame Netzabruf in den Funktionspruefungen dauert
PRUEF_FEHLER = None   # nur Selbsttest: erzwingt Fehler in fix_pruefen


class Stop(Exception):
    pass


def schlaf(s):
    (SCHLAF or time.sleep)(s)


def ausgabe(*t):
    print(" ".join(str(x) for x in t), flush=True)


def stand(raw):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def stempel():
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(time.time(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    if not p or not os.path.isfile(p):
        return None
    with open(p, "rb") as h:
        return h.read()


# ---------------------------------------------------------------- Umbau
def dashboard_umbau(txt):
    """START-Text -> neuer Text (jede Ersetzung genau 1x)."""
    neu = txt
    for name, alt, ers in ERS:
        if txt.count(alt) != 1 or ers in txt:
            raise Stop("STOP Anker '%s' %dx gefunden (erwartet genau 1x). Nichts geschrieben." % (name, txt.count(alt)))
        neu = neu.replace(alt, ers)
    return neu


def plane_dashboard(raw):
    """-> (alt_bytes, neu_bytes, schon)"""
    if raw is None:
        raise Stop("STOP Hash-Guard: %s fehlt. Nichts geschrieben." % MOD)
    got = stand(raw)
    txt = raw.decode("utf-8")
    if got == ENDE:
        fehlt = [n for n, _a, e in ERS if e not in txt]
        if fehlt:
            raise Stop("STOP %s hat den neuen Hash, aber Bloecke fehlen: %s. Nichts geschrieben." % (MOD, ", ".join(fehlt)))
        return raw, raw, True
    if got != START:
        raise Stop("STOP Hash-Guard: %s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d). Nichts geschrieben." % (
            MOD, got[0][:16], got[1], START[0][:16], START[1], ENDE[0][:16], ENDE[1]))
    neu = dashboard_umbau(txt).encode("utf-8")
    if stand(neu) != ENDE:
        raise Stop("STOP Ergebnis-Hash %s/%d statt %s/%d. Nichts geschrieben." % (stand(neu) + ENDE))
    compile(neu.decode("utf-8"), MOD, "exec")
    return raw, neu, False


def plane_lage(raw):
    """-> (status, neu_bytes|None, meldung); status: patch | schon | skip"""
    if raw is None:
        return "skip", None, "%s fehlt - uebersprungen" % LP
    h = stand(raw)
    txt = raw.decode("utf-8")
    if h not in LP_BEKANNT:
        if LP_NEU in txt and not LP_RE.search(txt):
            return "schon", None, "%s enthaelt schon den Fix (Stand %s/%d)" % (LP, h[0][:16], h[1])
        return "skip", None, ("%s uebersprungen: Stand %s/%d ist nicht der erwartete Pi-Stand %s/%d - Datei NICHT angefasst "
                              "(dashboard.py wird trotzdem gepatcht)" % (LP, h[0][:16], h[1], LP_PI[0][:16], LP_PI[1]))
    n_alt = len(LP_RE.findall(txt))
    n_rest = len(LP_REST.findall(txt))
    if n_alt == 0:
        if LP_NEU in txt:
            return "schon", None, "%s enthaelt schon den Fix" % LP
        return "skip", None, "%s uebersprungen: Anker %s nicht gefunden" % (LP, LP_ANKER)
    if n_rest != n_alt or n_alt > 3:
        return "skip", None, "%s uebersprungen: Anker nicht eindeutig (%d exakt, %d insgesamt 'wetter.value.temp or')" % (LP, n_alt, n_rest)
    neu = LP_RE.sub(lambda m: LP_NEU, txt)
    if LP_RE.search(neu) or neu.count(LP_NEU) != n_alt or LP_RE.sub("@@", txt) != neu.replace(LP_NEU, "@@"):
        return "skip", None, "%s uebersprungen: Ergebnis nicht wie erwartet" % LP
    try:
        compile(neu, LP, "exec")
    except SyntaxError as exc:
        return "skip", None, "%s uebersprungen: Syntaxpruefung fehlgeschlagen (%s)" % (LP, exc)
    return "patch", neu.encode("utf-8"), "%s: %dx Anker ersetzt" % (LP, n_alt)


def _jinja(root=None):
    try:
        import jinja2
        return jinja2
    except Exception:
        pass
    import glob
    for wurzel in [w for w in (root, BASIS, os.path.dirname(os.path.abspath(__file__))) if w]:
        for sp in sorted(glob.glob(os.path.join(wurzel, "venv", "lib", "python3*", "site-packages"))):
            try:
                sys.path.append(sp)
                import jinja2
                return jinja2
            except Exception:
                try:
                    sys.path.remove(sp)
                except ValueError:
                    pass
    return None


def lage_render_pruefen():
    """Jinja-Pruefung des neuen Ausdrucks. -> Liste Fehler (leer = ok), Liste Infozeilen"""
    fehler, info = [], []
    jinja2 = _jinja()
    if jinja2 is None:
        return [], ["jinja2 nicht verfuegbar (weder System noch venv) - Render-Check uebersprungen"]
    env = jinja2.Environment(autoescape=True)
    alt_t = env.from_string("{{ wetter.value.temp or '\u2013' }} \u00b0C")
    neu_t = env.from_string(LP_NEU + " \u00b0C")
    for temp, soll in ((0.0, "0.0 \u00b0C"), (None, "\u2013 \u00b0C"), (-1.2, "-1.2 \u00b0C"), (0.4, "0.4 \u00b0C"), (0, "0 \u00b0C"), (21.5, "21.5 \u00b0C")):
        got = neu_t.render(wetter={"value": {"temp": temp}})
        info.append("%r -> %s (alt: %s)" % (temp, got, alt_t.render(wetter={"value": {"temp": temp}})))
        if got != soll:
            fehler.append("Render %r: %r statt %r" % (temp, got, soll))
    got = neu_t.render(wetter={"value": {}})
    if got != "\u2013 \u00b0C":
        fehler.append("Render ohne temp: %r" % got)
    return fehler, info


# ---------------------------------------------------------------- Funktionspruefung der neuen dashboard.py
_FUNK = {"_kraft_safe_err", "fetch_kraftstoff", "_audit_bg_anstossen", "_news_seite_holen", "page_news",
         "_pegel_seite_holen", "_pegel_seite_auffrischen", "page_pegel", "fetch_news"}
_ASS = {"_AUDIT_BG", "_AUDIT_BG_LOCK", "_PEGEL_SEITE", "_PEGEL_SEITE_TTL"}


_KNOTEN_CACHE = {}


def _knoten(raw):
    k = stand(raw)
    if k in _KNOTEN_CACHE:
        return _KNOTEN_CACHE[k]
    if len(_KNOTEN_CACHE) > 6:
        _KNOTEN_CACHE.clear()
    mod = _knoten_neu(raw)
    _KNOTEN_CACHE[k] = mod
    return mod


def _knoten_neu(raw):
    tree = ast.parse(raw.decode("utf-8"))
    body, zaehl = [], {}
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in _FUNK:
            n.decorator_list = []
            body.append(n)
            zaehl[n.name] = zaehl.get(n.name, 0) + 1
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in _ASS for t in n.targets):
            body.append(n)
            for t in n.targets:
                if isinstance(t, ast.Name):
                    zaehl[t.id] = zaehl.get(t.id, 0) + 1
    fehlt = [k for k in (_FUNK | _ASS) if zaehl.get(k) != 1]
    if fehlt:
        raise Stop("Funktionen/Variablen nicht genau 1x in dashboard.py: %s" % ", ".join(sorted(fehlt)))
    return ast.Module(body=body, type_ignores=[])


def _ns(raw, **extra):
    import datetime as _dt
    ns = {"threading": threading, "time": time, "re": re, "json": json, "datetime": _dt,
          "data_store": {}, "last_pegel_mesh_status": {"auto": None, "manual": None},
          "PAGE_PEGEL": "P", "PAGE_NEWS": "N", "now_str": lambda: "01.01. 00:00",
          "render_template_string": lambda tpl, **kw: ("RENDER", dict(kw)),
          "update_fail_counter": lambda *a, **k: None, "now": lambda: _dt.datetime.now(),
          "diesel_history": [], "save_fuel_history": lambda: None, "ELO_STATION_ID": "ABC"}
    ns.update(extra)
    exec(compile(_knoten(raw), "dashboard-teile", "exec"), ns)
    ns.update(extra)   # Stubs haben Vorrang vor den ausgeschnittenen Originalfunktionen (z. B. fetch_news)
    return ns


def _still(f, *a, **k):
    buf = io.StringIO()
    t0 = time.perf_counter()
    with contextlib.redirect_stdout(buf):
        r = f(*a, **k)
    return r, time.perf_counter() - t0, buf.getvalue()


def _warte(bed, s=10.0):
    t0 = time.time()
    while time.time() - t0 < s:
        if bed():
            return True
        time.sleep(0.02)
    return False


_ATOM = '<feed xmlns="http://www.w3.org/2005/Atom">%s</feed>'
_RSS = '<rss><channel>%s</channel></rss>'


def _feed_xml(links, atom=False):
    teile = []
    for i, l in enumerate(links):
        if atom:
            teile.append('<entry><title>T%d</title><link href="%s"/></entry>' % (i, l))
        else:
            teile.append('<item><title>T%d</title><link>%s</link></item>' % (i, l))
    return (_ATOM if atom else _RSS) % "".join(teile)


def fix_pruefen(raw, quelle=None):
    """Prueft die 4 dashboard.py-Fixes funktional (AST-Auszug, Stubs, kein Netz). -> (Liste Fehler, Liste Info)."""
    fehler, info = [], []
    import xml.etree.ElementTree as ET
    dauer = FIX_DAUER
    try:
        if PRUEF_FEHLER:
            raise Stop(PRUEF_FEHLER)
        KEY = "TESTKEY1234567890"
        # ---- 1 Tankerkoenig-Schluessel
        for variante in ("ohne_secret_util", "mit_secret_util", "fremder_key"):
            saved = sys.modules.get("secret_util", "FEHLT")
            pfad_alt = list(sys.path)
            try:
                if variante == "ohne_secret_util":
                    sys.modules["secret_util"] = None
                elif variante == "mit_secret_util":
                    sys.modules.pop("secret_util", None)
                    if quelle and os.path.isfile(os.path.join(quelle, "secret_util.py")):
                        sys.path.insert(0, quelle)
                    else:
                        continue
                else:
                    sys.modules["secret_util"] = None

                key_im_fehler = KEY if variante != "fremder_key" else "ANDERERWERT99887766"

                class _Req:
                    @staticmethod
                    def get(url, timeout=8):
                        raise OSError("HTTPSConnectionPool(host='creativecommons.tankerkoenig.de', port=443): Max retries exceeded with url: "
                                      "/json/detail.php?id=ABC&apikey=%s (Caused by NameResolutionError)" % key_im_fehler)
                ns = _ns(raw, requests=_Req, TANKERKOENIG_API_KEY=KEY)
                res, _t, out = _still(ns["fetch_kraftstoff"])
                if key_im_fehler in out or KEY in out:
                    fehler.append("Kraftstoff (%s): Schluessel im Log: %r" % (variante, out[:200]))
                if "Kraftstoff-Fehler" not in out or "apikey=***" not in out or res != {"diesel": None}:
                    fehler.append("Kraftstoff (%s): Fehlerzeile/Ergebnis unerwartet: %r %r" % (variante, out[:200], res))
                _m = re.search(r"apikey=\S*", out)
                info.append("Kraftstoff-Log (%s): ...%s..." % (variante, _m.group(0) if _m else out.strip()[:60]))
            finally:
                sys.path[:] = pfad_alt
                if saved == "FEHLT":
                    sys.modules.pop("secret_util", None)
                else:
                    sys.modules["secret_util"] = saved

        class _Resp:
            @staticmethod
            def json():
                return {"station": {"diesel": 1.599}}

        class _ReqOk:
            @staticmethod
            def get(url, timeout=8):
                return _Resp()
        ns = _ns(raw, requests=_ReqOk, TANKERKOENIG_API_KEY=KEY)
        res, _t, out = _still(ns["fetch_kraftstoff"])
        if res != {"diesel": 1.599} or ns["diesel_history"][-1:] and ns["diesel_history"][-1]["v"] != 1.599 or out.strip():
            fehler.append("Kraftstoff Normalfall veraendert: %r %r" % (res, out[:100]))

        # ---- 4 Feed-Links
        def news_ns(xml_fn):
            class _LX:
                @staticmethod
                def fetch_root(url, tag, timeout=10, headers=None):
                    return ET.fromstring(xml_fn(url))
            saved_lx = sys.modules.get("lage_xml", "FEHLT")
            sys.modules["lage_xml"] = _LX
            try:
                n = _ns(raw)
                r, _t, _o = _still(n["fetch_news"])
            finally:
                if saved_lx == "FEHLT":
                    sys.modules.pop("lage_xml", None)
                else:
                    sys.modules["lage_xml"] = saved_lx
            return r
        r = news_ns(lambda u: _feed_xml(["javascript:alert(1)", "JAVASCRIPT:alert(1)", "  javascript:alert(1)", "data:text/html,x"]))
        links = [i["link"] for i in r["feeds"][0]["items"]]
        if links != ["", "", "", ""] or len(r["feeds"][0]["items"]) != 4:
            fehler.append("Link-Filter js/data: %r" % links)
        r = news_ns(lambda u: _feed_xml(["vbscript:x", "https://example.org/a", "HTTP://Example.org/b", "  https://example.org/c  "]))
        links = [i["link"] for i in r["feeds"][0]["items"]]
        if links != ["", "https://example.org/a", "HTTP://Example.org/b", "https://example.org/c"]:
            fehler.append("Link-Filter vbscript/https: %r" % links)
        r = news_ns(lambda u: _feed_xml(["javascript:x", "https://ok.example/atom", "/relativ", ""], atom=True))
        links = [i["link"] for i in r["feeds"][0]["items"]]
        titel = [i["title"] for i in r["feeds"][0]["items"]]
        if links != ["", "https://ok.example/atom", "", ""] or titel != ["T0", "T1", "T2", "T3"]:
            fehler.append("Link-Filter Atom: %r %r" % (links, titel))
        info.append("Link-Filter: javascript:/JAVASCRIPT:/data:/vbscript:/relativ -> leer; https://, HTTP:// bleiben")

        # ---- 2 /pegel
        aufrufe = []

        def mk_pegel(dauer_s, werfen=False):
            ns_ref = {}

            def fetch_pegel():
                aufrufe.append(threading.current_thread().name)
                if dauer_s:
                    time.sleep(dauer_s)
                if werfen:
                    raise OSError("Netz weg")
                return [{"id": "24228009", "name": "Schnaittach", "cm": 100, "series": [], "median": 99}]

            def stale_ts_put_pegel(fresh):
                ns_ref["n"]["data_store"]["pegel"] = {"value": fresh, "updated": "x", "color": "#94a3b8"}
            ns = _ns(raw, fetch_pegel=fetch_pegel, stale_ts_put_pegel=stale_ts_put_pegel)
            ns_ref["n"] = ns
            return ns
        ns = mk_pegel(dauer)
        res, t1, _o = _still(ns["page_pegel"])
        if t1 > 0.9 or res[0] != "RENDER":
            fehler.append("/pegel erster Aufruf %.2f s (Hintergrund %.1f s) oder kein Render" % (t1, dauer))
        info.append("page_pegel erster Aufruf bei langsamem Abruf (%.1f s): %.2f s" % (dauer, t1))
        if not _warte(lambda: ns["_PEGEL_SEITE"]["ok_ts"] > 0, dauer + 5):
            fehler.append("/pegel Hintergrundabruf liefert nichts")
        res, t2, _o = _still(ns["page_pegel"])
        pv = (res[1].get("pegel") or {}).get("value") if isinstance(res[1].get("pegel"), dict) else None
        if not pv or pv[0]["cm"] != 100 or t2 > 0.3 or len(aufrufe) != 1:
            fehler.append("/pegel zweiter Aufruf: %.2f s, Aufrufe %d, Daten %r" % (t2, len(aufrufe), pv))
        if any(n == threading.current_thread().name or not n.startswith("audit-bg-") for n in aufrufe):
            fehler.append("fetch_pegel lief nicht im Hintergrund-Thread: %r" % aufrufe)
        # TTL abgelaufen -> neuer Hintergrundabruf, Seite sofort
        _warte(lambda: not ns["_AUDIT_BG"]["pegel"]["laeuft"], 5)
        ns["_PEGEL_SEITE"]["ok_ts"] = time.time() - 500
        ns["_AUDIT_BG"]["pegel"]["start"] = 0.0
        res, t3, _o = _still(ns["page_pegel"])
        if t3 > 0.3:
            fehler.append("/pegel bei abgelaufenem Cache %.2f s" % t3)
        _warte(lambda: len(aufrufe) >= 2, 5)
        if len(aufrufe) != 2:
            fehler.append("/pegel TTL: Aufrufe %d statt 2" % len(aufrufe))
        # Parallelsturm
        del aufrufe[:]
        ns = mk_pegel(dauer)
        zeiten = []

        def sturm():
            r_, t_, _o_ = _still(ns["page_pegel"])
            zeiten.append(t_)
        ths = [threading.Thread(target=sturm) for _i in range(12)]
        [t.start() for t in ths]
        [t.join(15) for t in ths]
        if len(zeiten) != 12 or max(zeiten) > 0.9 or len(aufrufe) != 1:
            fehler.append("/pegel Parallelsturm: %d Antworten, max %.2f s, %d Abrufe" % (len(zeiten), max(zeiten or [99]), len(aufrufe)))
        info.append("page_pegel Sturm 12 Anfragen: max %.2f s, %d Abruf(e)" % (max(zeiten or [0]), len(aufrufe)))
        _warte(lambda: not ns["_AUDIT_BG"]["pegel"]["laeuft"], dauer + 5)
        # Fehlschlag (Netz weg): Sperre verhindert Dauerfeuer
        del aufrufe[:]
        ns = mk_pegel(0, werfen=True)
        for _i in range(6):
            res, t_, _o = _still(ns["page_pegel"])
            if res[0] != "RENDER" or t_ > 0.9:
                fehler.append("/pegel bei Netzfehler %.2f s" % t_)
        _warte(lambda: len(aufrufe) >= 1, 3)
        time.sleep(0.1)
        if len(aufrufe) != 1:
            fehler.append("/pegel Netzfehler: %d Abrufe statt 1 (Sperre)" % len(aufrufe))
        if "pegel" in ns["data_store"]:
            fehler.append("/pegel Netzfehler hat data_store['pegel'] ueberschrieben")

        # ---- 3 /news
        naufr = []

        def mk_news(dauer_s, items=True, cache=None):
            def fetch_news():
                naufr.append(threading.current_thread().name)
                if dauer_s:
                    time.sleep(dauer_s)
                return {"feeds": [{"name": "F", "items": ([{"title": "T", "link": "https://x"}] if items else [])}], "updated": "u"}
            ns = _ns(raw, fetch_news=fetch_news)
            if cache is not None:
                ns["data_store"]["news"] = cache
            return ns
        ns = mk_news(dauer)
        res, t1, _o = _still(ns["page_news"])
        if t1 > 0.5 or res[0] != "RENDER" or res[1].get("feeds") != [] or res[1].get("updated") != "":
            fehler.append("/news leerer Cache: %.2f s, %r" % (t1, res))
        info.append("page_news leerer Cache, langsamer Abruf (%.1f s): %.2f s" % (dauer, t1))
        if not _warte(lambda: (ns["data_store"].get("news") or {}).get("value"), dauer + 5):
            fehler.append("/news Hintergrundabruf fuellt Cache nicht")
        res, t2, _o = _still(ns["page_news"])
        if t2 > 0.3 or not res[1].get("feeds") or len(naufr) != 1 or not naufr[0].startswith("audit-bg-"):
            fehler.append("/news nach Fuellung: %.2f s, Aufrufe %r, feeds %r" % (t2, naufr, res[1].get("feeds")))
        del naufr[:]
        ns = mk_news(5, cache={"value": {"feeds": [{"name": "C", "items": [1]}], "updated": "c"}, "updated": "c"})
        res, t3, _o = _still(ns["page_news"])
        if naufr or t3 > 0.3 or res[1].get("updated") != "c":
            fehler.append("/news mit Cache ruft fetch_news auf: %r %.2f s" % (naufr, t3))
        del naufr[:]
        ns = mk_news(dauer)
        zeiten = []

        def sturm2():
            r_, t_, _o_ = _still(ns["page_news"])
            zeiten.append(t_)
        ths = [threading.Thread(target=sturm2) for _i in range(12)]
        [t.start() for t in ths]
        [t.join(15) for t in ths]
        if len(zeiten) != 12 or max(zeiten) > 0.5 or len(naufr) != 1:
            fehler.append("/news Parallelsturm: %d Antworten, max %.2f s, %d Abrufe" % (len(zeiten), max(zeiten or [99]), len(naufr)))
        info.append("page_news Sturm 12 Anfragen: max %.2f s, %d Abruf(e)" % (max(zeiten or [0]), len(naufr)))
        _warte(lambda: not ns["_AUDIT_BG"]["news"]["laeuft"], dauer + 5)
        del naufr[:]
        ns = mk_news(0, items=False)
        res, t4, _o = _still(ns["page_news"])
        _warte(lambda: len(naufr) >= 1, 3)
        time.sleep(0.1)
        res, t5, _o = _still(ns["page_news"])
        if "news" in ns["data_store"] or t4 > 0.5 or t5 > 0.5 or len(naufr) != 1:
            fehler.append("/news Netzfehler (keine Items): Cache %r, %.2f/%.2f s, %d Abrufe" % (ns["data_store"].get("news"), t4, t5, len(naufr)))
    except Stop as exc:
        fehler.append(str(exc))
    except Exception as exc:
        fehler.append("fix_pruefen Ausnahme %s: %s" % (type(exc).__name__, exc))
    return fehler, info


# ---------------------------------------------------------------- Dateien, Dienst, HTTP
def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
    k = 1
    while os.path.exists(ziel):
        ziel = "%s.bak-%s-%s-%d" % (p, KENNUNG, stempel(), k)
        k += 1
    shutil.copy2(p, ziel)
    try:
        st = os.stat(p)
        os.chown(ziel, st.st_uid, st.st_gid)
    except OSError:
        pass
    d, name = os.path.dirname(p) or ".", os.path.basename(p) + ".bak-" + KENNUNG + "-"
    for x in sorted(f for f in os.listdir(d) if f.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return ziel


def schreibe(p, daten):
    st = os.stat(p) if os.path.exists(p) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = p + ".%s-tmp" % KENNUNG
    try:
        with open(tmp, "wb") as h:
            h.write(raw)
            h.flush()
            os.fsync(h.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode) if st is not None else 0o644)
        if st is not None:
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name == "journalctl" or (name == "systemctl" and len(cmd) >= 3 and cmd[1] in ("show", "restart") and cmd[2] == D_DASH)
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] == D_DASH:
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def unit_snap():
    d = {}
    rc, out = lauf(["systemctl", "show", D_DASH] + [a for p in ("MainPID", "ActiveEnterTimestamp", "ActiveState", "SubState", "NRestarts") for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def restart_ok(rc, before, after):
    if rc != 0 or after.get("ActiveState") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("MainPID") not in (None, "", "0") and after.get("MainPID") == before.get("MainPID") \
            and before.get("ActiveEnterTimestamp") == after.get("ActiveEnterTimestamp"):
        return False
    return after.get("ActiveState") in ("active", "activating", "reloading")


def restart_dash():
    before = unit_snap()
    for cmd in (["systemctl", "restart", D_DASH], ["sudo", "systemctl", "restart", D_DASH]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap()):
            ausgabe("restart %s rc %s%s" % (D_DASH, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % D_DASH)
    return 1


def hole(p, timeout=8):
    if HOLE is not None:
        return HOLE(p, timeout)
    try:
        req = urllib.request.Request(URL + p, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            return str(e.code), e.read()
        except Exception:
            return str(e.code), b""
    except Exception:
        return "000", b""


def json_von(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "{}"))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def lage_stand():
    code, body = hole("/api/lage_grund", 30)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dash(seit):
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    return None if rc != 0 else out.splitlines()


def warten_loading(dauer):
    t0 = time.time()
    loading = None
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if time.time() - t0 >= dauer:
            break
        schlaf(5)
    return time.time() - t0, loading is False


JS_LINK = re.compile(rb"href\s*=\s*[\"']\s*(?:javascript|data|vbscript):", re.I)
KEY_LOG = re.compile(r"apikey=(?!\*\*\*)[^\s&\"']{3,}", re.I)


def endpruefung(vorher, root):
    fehler, info = [], []
    for p in SEITEN + APIS:
        codes, ok, saw5, t_ok = [], False, False, 0.0
        for _i in range(3):
            t0 = time.time()
            code, body = hole(p, 30)
            dt = time.time() - t0
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok, t_ok = True, dt
                if p == "/news" and JS_LINK.search(body or b""):
                    fehler.append("/news enthaelt noch javascript:/data:-Links")
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s%s" % (p, " ".join(codes), (" (%.2f s)" % t_ok) if ok and p in ("/pegel", "/news") else ""))
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif not ok and (p in MUSS_200 or vorher.get(p) in ("200", None)):
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    ff, fi = fix_pruefen(lesen(os.path.join(root, MOD)) or b"", quelle=root)
    if ff:
        fehler.extend("Funktionspruefung: " + f for f in ff)
    else:
        info.append("  Funktionspruefung dashboard.py (Schluessel-Maske, Link-Filter, /pegel, /news): ok")
    return fehler, info


def fest_stand(root):
    out = {}
    for n in list(FEST) + list(FEST_INFO):
        raw = lesen(os.path.join(root, n))
        out[n] = stand(raw) if raw is not None else None
    return out


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = time.time()
    pd, pl = os.path.join(root, MOD), os.path.join(root, LP)
    alt_d, neu_d, schon_d = plane_dashboard(lesen(pd))
    lraw = lesen(pl)
    l_status, l_neu, l_msg = plane_lage(lraw)
    fest0 = fest_stand(root)
    for n in list(FEST) + list(FEST_INFO):
        f = fest0.get(n)
        soll = FEST.get(n)
        if f is None and n in FEST_INFO:
            continue
        ausgabe("%-24s %s" % (n, "FEHLT" if f is None else (
            "unveraendert (Soll %s...)" % soll[0][:8] if soll and f == soll else
            ("ABWEICHUNG (Soll %s/%d, live %s/%d) - nur Hinweis, Datei wird nicht angefasst" % (soll[0][:8], soll[1], f[0][:8], f[1]) if soll else
             "unveraendert (sha %s, nur Info)" % f[0][:16]))))
    ausgabe("%-24s %s/%d -> %s/%d%s" % (MOD, stand(alt_d)[0][:16], stand(alt_d)[1], ENDE[0][:16], ENDE[1], " (schon)" if schon_d else ""))
    ausgabe("%-24s %s" % (LP, {"patch": "wird geaendert: ", "schon": "bereits angewandt: ", "skip": "HINWEIS: "}[l_status] + l_msg))
    ff, fi = fix_pruefen(neu_d, quelle=root)
    for z in fi:
        ausgabe("  Pruefung " + z)
    if ff:
        raise Stop("STOP Funktionspruefung der neuen dashboard.py fehlgeschlagen: %s. Nichts geschrieben." % "; ".join(ff[:4]))
    ausgabe("  Funktionspruefung neue dashboard.py: ok")
    if l_status == "patch":
        lf, li = lage_render_pruefen()
        for z in li:
            ausgabe("  Render " + z)
        if lf:
            raise Stop("STOP Jinja-Pruefung lage_pages.py fehlgeschlagen: %s. Nichts geschrieben." % "; ".join(lf))
    aend = []
    if not schon_d:
        aend.append((MOD, pd, alt_d, neu_d))
    if l_status == "patch":
        aend.append((LP, pl, lraw, l_neu))
    if not aend:
        ausgabe("bereits angewandt: nichts zu tun - nichts geschrieben, kein Neustart.")
        return 0
    ausgabe("  START: %s (uid %s)" % (", ".join(a[0] for a in aend), os.geteuid() if hasattr(os, "geteuid") else "?"))
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (", ".join(a[0] for a in aend), D_DASH))
        return 0

    def zurueck_dateien():
        for name, p, alt, _neu in reversed(aend):
            try:
                if lesen(p) != alt:
                    schreibe(p, alt)
                    ausgabe("Rollback %s sha16 %s" % (name, stand(alt)[0][:16]))
            except Exception as exc:
                ausgabe("Rollback %s fehlgeschlagen: %s" % (name, type(exc).__name__))

    try:
        for name, p, alt, neu in aend:
            ausgabe("Backup %s" % sichern(p))
            schreibe(p, neu)
            if stand(lesen(p)) != stand(neu):
                raise OSError("Stand nach Schreiben von %s falsch" % name)
            ausgabe("geschrieben %s sha256 %s bytes %d" % (name, stand(neu)[0], stand(neu)[1]))
    except Exception as exc:
        zurueck_dateien()
        raise Stop("STOP Schreiben fehlgeschlagen (%s: %s) - alle Dateien zurueckgesetzt" % (type(exc).__name__, exc))
    if not live and not kein:
        kein = True
        ausgabe("--basis ist nicht das Live-Verzeichnis: kein Neustart (nur Dateien)")
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart %s" % D_DASH)
        return 0
    vorher, lage0 = {}, ("000", "{}")
    ausgabe("Vorher:")
    for q in SEITEN + APIS:
        c, _b = hole(q, 15)
        vorher[q] = c
        ausgabe("  Vorher %-24s %s" % (q, c))
    s = unit_snap()
    ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, s.get("ActiveState"), s.get("NRestarts")))
    lage0 = lage_stand()

    def zurueck(grund):
        zurueck_dateien()
        restart_dash()
        raise Stop("STOP %s - Rollback" % grund)

    seit = time.time() - 2
    if restart_dash() != 0:
        zurueck("Neustart %s fehlgeschlagen" % D_DASH)
    ausgabe("Warte auf loading=false (max %d s) ..." % boot_max)
    dt, ok_load = warten_loading(boot_max)
    ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
    fehler, info = endpruefung(vorher, root)
    for z in info:
        ausgabe(z)
    lage1 = lage_stand()
    if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
        fehler.append("Lage veraendert")
    ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lage1[0], lage0[0], "veraendert" if "Lage veraendert" in fehler else "unveraendert"))
    zj = journal_dash(seit)
    if zj is None:
        ausgabe("  Journal %s nicht lesbar" % D_DASH)
    else:
        tb = [z for z in zj if "Traceback" in z]
        kl = [z for z in zj if KEY_LOG.search(z)]
        ausgabe("  Journal %s seit Neustart (%d Zeilen): %s, %s" % (D_DASH, len(zj), "Traceback (%d)" % len(tb) if tb else "kein Traceback",
                                                                  "API-Schluessel im Log (%d)" % len(kl) if kl else "kein API-Schluessel im Log"))
        if tb:
            fehler.append("Traceback im Journal %s" % D_DASH)
        if kl:
            fehler.append("API-Schluessel (apikey=) im Journal %s" % D_DASH)
    s = unit_snap()
    if s.get("ActiveState") and s.get("ActiveState") != "active":
        fehler.append("%s nicht active (%s)" % (D_DASH, s.get("ActiveState")))
    if fest_stand(root) != fest0:
        ausgabe("  HINWEIS: eine der festen Dateien hat sich waehrenddessen geaendert (nicht durch dieses Skript)")
    if fehler:
        for f in fehler:
            ausgabe("  STOP " + f)
        zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, int(time.time() - t0)))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(c, m):
    _R.n += 1
    if not c:
        _R.fehler.append(m)
        print("  FEHLER:", m, flush=True)


_SKIP = ("*.db", "*.db-*", "*.bak-*", "*.jsonl", "*.gz", "*.log", "*.wav", "*.tmp", "*-tmp", "*.pyc")


def _kopie(tmp, quelle):
    """Flache Kopie der Quelldateien (kein copytree: keine Unterordner, keine Datenbanken, kein -wal/-shm/venv/Backups)."""
    import fnmatch
    d = os.path.join(tmp, "prepper-dashboard")
    os.makedirs(d, exist_ok=True)
    for n in sorted(os.listdir(quelle)):
        p = os.path.join(quelle, n)
        if any(fnmatch.fnmatch(n, pat) for pat in _SKIP):
            continue
        try:
            if os.path.isfile(p) and not os.path.islink(p) and os.path.getsize(p) < 6 * 1024 * 1024:
                shutil.copy2(p, os.path.join(d, n))
        except (OSError, shutil.Error):
            pass   # fluechtige Datei verschwunden: kein Grund abzubrechen
    return d


class _Fake:
    """Simuliert systemctl/journalctl/HTTP fuer Rollback-Tests."""

    def __init__(self, root, mode="ok"):
        self.root, self.mode, self.calls = root, mode, []
        self.n, self.pid = 0, 20

    def neu(self):
        return self.n >= 1 and stand(lesen(os.path.join(self.root, MOD)) or b"") == ENDE

    def run(self, cmd, timeout=15):
        self.calls.append(list(cmd))
        a = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        if a[0] == "systemctl" and a[1] == "show":
            zustand = "failed" if (self.mode == "inaktiv" and self.neu()) else "active"
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=%s\nSubState=running\nNRestarts=0\n" % (self.pid, self.pid, zustand)
        if a[0] == "systemctl" and a[1] == "restart":
            self.n += 1
            if self.mode == "restartfail" and self.n <= 2:
                return 1, ""
            self.pid += 1
            return 0, ""
        if a[0] == "journalctl":
            if self.mode == "traceback" and self.neu():
                return 0, "Start\nTraceback (most recent call last):\n  Fehler\n"
            if self.mode == "keyleak" and self.neu():
                return 0, "Start\nKraftstoff-Fehler: ... url: /json/detail.php?id=ABC&apikey=GEHEIM123456 (Caused by x)\n"
            return 0, "Start\nKraftstoff-Fehler: ... apikey=*** (Caused by x)\n"
        return 127, ""

    def hole(self, p, timeout=8):
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if self.neu():
            if self.mode == "5xx" and p == "/pegel":
                return "500", b""
            if self.mode == "nicht200" and p == "/news":
                return "404", b""
            if self.mode == "system404" and p == "/system":
                return "404", b""
            if self.mode == "jslink" and p == "/news":
                return "200", b'<a href="javascript:alert(1)">x</a>'
        if p == "/api/lage_grund":
            lage = "gelb" if (self.mode == "lage" and self.neu()) else "gruen"
            return "200", json.dumps({"lage": lage, "jetzt": {"text": "ok"}}).encode()
        return "200", b"ok"

    def restarts(self):
        return [c for c in self.calls if "restart" in c]


def _lauf_sim(root, mode="ok", dry=False, kein=False):
    global RUN, HOLE, SCHLAF
    f = _Fake(root, mode)
    alt = RUN, HOLE, SCHLAF
    RUN, HOLE, SCHLAF = f.run, f.hole, (lambda s: None)
    buf = io.StringIO()
    rc, err = None, None
    try:
        with contextlib.redirect_stdout(buf):
            rc = anwenden(root, dry, kein, True, boot_max=1)
    except Stop as exc:
        err = str(exc)
    finally:
        RUN, HOLE, SCHLAF = alt
    return rc, err, buf.getvalue(), f


def _alt_ns(raw, namen, **extra):
    tree = ast.parse(raw.decode("utf-8"))
    body = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in namen:
            n.decorator_list = []
            body.append(n)
    import datetime as _dt
    ns = {"threading": threading, "time": time, "re": re, "json": json, "data_store": {}, "last_pegel_mesh_status": {"auto": None, "manual": None},
          "PAGE_PEGEL": "P", "PAGE_NEWS": "N", "now_str": lambda: "x", "render_template_string": lambda tpl, **kw: ("RENDER", dict(kw)),
          "update_fail_counter": lambda *a, **k: None, "now": lambda: _dt.datetime.now(), "diesel_history": [],
          "save_fuel_history": lambda: None, "ELO_STATION_ID": "ABC"}
    ns.update(extra)
    exec(compile(ast.Module(body=body, type_ignores=[]), "alt", "exec"), ns)
    return ns


def alt_reproduktion(basis_raw):
    """Zeigt, dass die 4 Befunde im ALTEN dashboard.py wirklich bestehen (Gegenprobe zu den Fixes)."""
    import xml.etree.ElementTree as ET
    out = {}
    KEY = "TESTKEY1234567890"

    class _Req:
        @staticmethod
        def get(url, timeout=8):
            raise OSError("Max retries exceeded with url: /json/detail.php?id=ABC&apikey=%s (Caused by x)" % KEY)
    ns = _alt_ns(basis_raw, {"fetch_kraftstoff"}, requests=_Req, TANKERKOENIG_API_KEY=KEY)
    _r, _t, o = _still(ns["fetch_kraftstoff"])
    out["key_im_log"] = KEY in o

    class _LX:
        @staticmethod
        def fetch_root(url, tag, timeout=10, headers=None):
            return ET.fromstring(_feed_xml(["javascript:alert(1)", "https://ok.example/", "x", "y"]))
    saved = sys.modules.get("lage_xml", "FEHLT")
    sys.modules["lage_xml"] = _LX
    try:
        ns = _alt_ns(basis_raw, {"fetch_news"})
        r, _t, _o = _still(ns["fetch_news"])
    finally:
        if saved == "FEHLT":
            sys.modules.pop("lage_xml", None)
        else:
            sys.modules["lage_xml"] = saved
    out["js_link"] = r["feeds"][0]["items"][0]["link"] == "javascript:alert(1)"

    def fetch_pegel():
        time.sleep(1.0)
        return [{"id": "1", "cm": 5}]
    ns = _alt_ns(basis_raw, {"page_pegel"}, fetch_pegel=fetch_pegel, stale_ts_put_pegel=lambda f: None)
    _r, t, _o = _still(ns["page_pegel"])
    out["pegel_blockiert_s"] = t

    def fetch_news():
        time.sleep(1.0)
        return {"feeds": [], "updated": "u"}
    ns = _alt_ns(basis_raw, {"page_news"}, fetch_news=fetch_news)
    _r, t, _o = _still(ns["page_news"])
    out["news_blockiert_s"] = t
    return out


_EIGEN = [None]


def selftest(quelle=None):
    try:
        return _selftest(quelle)
    finally:
        if _EIGEN[0]:
            shutil.rmtree(_EIGEN[0], ignore_errors=True)
            _EIGEN[0] = None


def _selftest(quelle=None):
    global FIX_DAUER, LP_BEKANNT
    _R.n, _R.fehler = 0, []
    hier = os.path.dirname(os.path.abspath(__file__))
    if quelle is None:
        lokal = os.path.join(hier, "audit_haertung", "base")
        quelle = BASIS if os.path.isfile(os.path.join(BASIS, MOD)) else (lokal if os.path.isfile(os.path.join(lokal, MOD)) else hier)
    # bereits angewandt? dann alten Stand aus den Backups holen
    raw0, lraw0 = lesen(os.path.join(quelle, MOD)), lesen(os.path.join(quelle, LP))
    brauch_d = raw0 is not None and stand(raw0) == ENDE
    brauch_l = lraw0 is not None and stand(lraw0) not in LP_BEKANNT
    if brauch_d or brauch_l:
        eigen = tempfile.mkdtemp(prefix="haertung-basis-")
        _EIGEN[0] = eigen
        for x in os.listdir(quelle):
            p = os.path.join(quelle, x)
            if os.path.isfile(p) and ".bak-" not in x and not x.endswith((".db", ".db-wal", ".db-shm")) and os.path.getsize(p) < 6 * 1024 * 1024:
                shutil.copy2(p, os.path.join(eigen, x))
        for name, sollh, nur_wenn in ((MOD, {START}, brauch_d), (LP, LP_BEKANNT, brauch_l)):
            if not nur_wenn:
                continue
            for bk in sorted((os.path.join(quelle, x) for x in os.listdir(quelle) if x.startswith(name + ".bak-" + KENNUNG)), reverse=True):
                rb = lesen(bk)
                if rb is not None and stand(rb) in sollh:
                    with open(os.path.join(eigen, name), "wb") as h:
                        h.write(rb)
                    break
        quelle = eigen
    print("selftest uid %s, Basis %s" % (os.geteuid(), quelle), flush=True)
    basis_raw = lesen(os.path.join(quelle, MOD))
    lage_raw = lesen(os.path.join(quelle, LP))
    _ck(basis_raw is not None and stand(basis_raw) == START, "Basis dashboard.py ist nicht der erwartete Stand f99d858f (nach Mondphasen-Patch)")
    if basis_raw is None or stand(basis_raw) != START:
        print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
        return 1
    lage_ok = lage_raw is not None and stand(lage_raw) in LP_BEKANNT
    if not lage_ok:
        print("  Hinweis: lage_pages.py in der Basis hat keinen bekannten Stand - Datei-Tests dazu entfallen, Logik-Tests laufen")
    FIX_DAUER = 0.3

    # 1 Umbau, Ergebnis-Hash, nichts ausserhalb der Anker
    a_txt = basis_raw.decode("utf-8")
    neu = dashboard_umbau(a_txt).encode("utf-8")
    n_txt = neu.decode("utf-8")
    _ck(stand(neu) == ENDE, "Ergebnis-Hash falsch: %s" % (stand(neu),))
    rest_a, rest_n = a_txt, n_txt
    for _n, a, e in ERS:
        _ck(a_txt.count(a) == 1, "Anker %s nicht genau 1x" % _n)
        rest_a, rest_n = rest_a.replace(a, "@@%s@@" % _n), rest_n.replace(e, "@@%s@@" % _n)
    _ck(rest_a == rest_n, "Aenderung ausserhalb der Anker")
    _ck(n_txt.count("Kraftstoff-Fehler:") == 1 and 'print("Kraftstoff-Fehler:", e)' not in n_txt, "alte Kraftstoff-Zeile noch da")
    _ck("_pv = fetch_pegel()" not in n_txt.split('def page_pegel():')[1].split("@app.route")[0], "page_pegel ruft noch fetch_pegel() direkt")
    _ck("or fetch_news()" not in n_txt.split('def page_news():')[1][:600], "page_news ruft noch fetch_news() direkt")
    _ck("else:\n        _PEGEL" not in n_txt, "unerwartet")
    # zweite print(..., e)-Stelle mit Schluessel-URL? (nur Tankerkoenig baut apikey= in die URL)
    _ck(len(re.findall(r"apikey=\{", a_txt)) == 1, "weitere apikey=-URL in dashboard.py")

    # 2 Gegenprobe: Befunde im alten Stand
    rep = alt_reproduktion(basis_raw)
    _ck(rep["key_im_log"] and rep["js_link"] and rep["pegel_blockiert_s"] >= 0.9 and rep["news_blockiert_s"] >= 0.9, "Gegenprobe alter Stand: %r" % rep)
    print("  Gegenprobe alter Stand: Schluessel im Log %s, javascript:-Link bleibt %s, /pegel blockiert %.1f s, /news blockiert %.1f s (Stub 1,0 s)" % (
        rep["key_im_log"], rep["js_link"], rep["pegel_blockiert_s"], rep["news_blockiert_s"]))

    # 3 Fixes im neuen Stand (funktional)
    FIX_DAUER = 1.0
    ff, fi = fix_pruefen(neu, quelle=quelle)
    _ck(not ff, "fix_pruefen neu: %s" % ff[:3])
    for z in fi:
        print("  " + z)
    FIX_DAUER = 0.3
    ff_alt, _fi = fix_pruefen(basis_raw, quelle=quelle)
    _ck(bool(ff_alt), "fix_pruefen erkennt alten Stand nicht")

    # 4 lage_pages-Logik (synthetisch + Jinja)
    lf, li = lage_render_pruefen()
    _ck(not lf, "Jinja-Render: %s" % lf)
    for z in li:
        print("  Render " + z)
    bek = LP_BEKANNT
    try:
        def lp_test(txt, erwartet, wort=""):
            global LP_BEKANNT
            raw = txt.encode("utf-8")
            LP_BEKANNT = set(bek) | {stand(raw)}
            st, nw, msg = plane_lage(raw)
            _ck(st == erwartet and (wort in msg), "lage %r: %s / %s" % (txt[:40], st, msg))
            return st, nw, msg
        K = "x = '''<b>{{ wetter.value.icon or '' }} %s \u00b0C</b>'''\n"
        st, nw, _m = lp_test(K % LP_ANKER, "patch", "1x")
        _ck(nw is not None and LP_NEU in nw.decode() and LP_ANKER not in nw.decode(), "lage Ersetzung")
        lp_test((K % LP_ANKER) * 2, "patch", "2x")
        lp_test(K % LP_NEU, "schon")
        lp_test("x = 1\n", "skip", "nicht gefunden")
        lp_test((K % LP_ANKER) + "y = '{{ wetter.value.temp or 5 }}'\n", "skip", "nicht eindeutig")
        lp_test((K % LP_ANKER) * 4, "skip", "nicht eindeutig")
        lp_test(K % "{{  wetter.value.temp   or  '\u2013'  }}", "patch")
        lp_test((K % LP_ANKER) + "def kaputt(:\n", "skip", "Syntax")
    finally:
        LP_BEKANNT = bek
    st, nw, msg = plane_lage(b"irgendwas anderes\n")
    _ck(st == "skip" and "NICHT angefasst" in msg, "lage unbekannter Stand: %s %s" % (st, msg))
    st, nw, msg = plane_lage(None)
    _ck(st == "skip", "lage fehlt")
    if lage_ok:
        st, nw, msg = plane_lage(lage_raw)
        _ck(st == "patch" and nw is not None and len(LP_RE.findall(lage_raw.decode())) >= 1, "lage Datei-Plan: %s %s" % (st, msg))
        print("  lage_pages.py (%s/%d): %s" % (stand(lage_raw)[0][:16], stand(lage_raw)[1], msg))
        _ck(len(LP_REST.findall(lage_raw.decode())) == len(LP_RE.findall(lage_raw.decode())), "weiteres wetter.value.temp or in lage_pages.py")

    tmpdir = tempfile.mkdtemp(prefix="haertung-test-")
    try:
        # 5 dry-run
        d = _kopie(tmpdir, quelle)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d, True, False, False)
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == START and "dry-run" in buf.getvalue(), "dry-run")
        _ck(not [x for x in os.listdir(d) if ".bak-" in x], "dry-run hat Backup angelegt")

        # 6 anwenden ohne Neustart, Rechte/Besitzer, Backups
        os.chmod(os.path.join(d, MOD), 0o640)
        st0 = os.stat(os.path.join(d, MOD))
        fest_vor = fest_stand(d)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d, False, True, False)
        st1 = os.stat(os.path.join(d, MOD))
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == ENDE, "anwenden --kein-neustart")
        _ck(stat.S_IMODE(st1.st_mode) == 0o640 and (st1.st_uid, st1.st_gid) == (st0.st_uid, st0.st_gid), "Rechte/Besitzer nicht erhalten")
        baks = [x for x in os.listdir(d) if x.startswith(MOD + ".bak-" + KENNUNG)]
        _ck(len(baks) == 1 and stand(lesen(os.path.join(d, baks[0]))) == START, "Backup dashboard.py fehlt/falsch")
        if lage_ok:
            lp_neu = lesen(os.path.join(d, LP)) or b""
            _ck(LP_NEU in lp_neu.decode() and not LP_RE.search(lp_neu.decode()), "lage_pages.py nicht geaendert")
            lb = [x for x in os.listdir(d) if x.startswith(LP + ".bak-" + KENNUNG)]
            _ck(len(lb) == 1 and stand(lesen(os.path.join(d, lb[0]))) == stand(lage_raw), "Backup lage_pages.py fehlt/falsch")
        _ck(fest_stand(d) == fest_vor, "andere Datei veraendert")
        _ck(not [x for x in os.listdir(d) if x.endswith("-tmp")], "Temp-Datei uebrig")
        _ck(not [x for x in os.listdir(d) if ".db-wal" in x or ".db-shm" in x], "wal/shm in Testkopie")

        # 7 Idempotenz
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d, False, True, False)
        _ck(rc == 0 and "bereits angewandt" in buf.getvalue() and stand(lesen(os.path.join(d, MOD))) == ENDE, "Idempotenz")
        _ck(len([x for x in os.listdir(d) if ".bak-" + KENNUNG in x]) == (2 if lage_ok else 1), "Idempotenz legt Backup an")

        # 8 Hash-Guard fremder Stand
        d2 = _kopie(tempfile.mkdtemp(prefix="g2-", dir=tmpdir), quelle)
        with open(os.path.join(d2, MOD), "ab") as h:
            h.write(b"\n# x\n")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                anwenden(d2, False, True, False)
            _ck(False, "Hash-Guard fremder Stand nicht ausgeloest")
        except Stop as exc:
            _ck("Hash-Guard" in str(exc) and not [x for x in os.listdir(d2) if ".bak-" in x], "Hash-Guard Meldung/Backup")
        # 8b lage_pages unbekannt: dashboard wird gepatcht, lage nicht angefasst
        d3 = _kopie(tempfile.mkdtemp(prefix="g3-", dir=tmpdir), quelle)
        with open(os.path.join(d3, LP), "ab") as h:
            h.write(b"\n# fremd\n")
        lp_fremd = lesen(os.path.join(d3, LP))
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d3, False, True, False)
        _ck(rc == 0 and stand(lesen(os.path.join(d3, MOD))) == ENDE and lesen(os.path.join(d3, LP)) == lp_fremd and "NICHT angefasst" in buf.getvalue(), "lage unbekannt: Verhalten")
        # 8c lage fehlt komplett
        d4 = _kopie(tempfile.mkdtemp(prefix="g4-", dir=tmpdir), quelle)
        os.remove(os.path.join(d4, LP))
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = anwenden(d4, False, True, False)
        _ck(rc == 0 and stand(lesen(os.path.join(d4, MOD))) == ENDE and not os.path.exists(os.path.join(d4, LP)), "lage fehlt: Verhalten")

        # 9 simulierter Live-Lauf ok
        d5 = _kopie(tempfile.mkdtemp(prefix="m5-", dir=tmpdir), quelle)
        rc, err, out, f = _lauf_sim(d5)
        _ck(rc == 0 and err is None and stand(lesen(os.path.join(d5, MOD))) == ENDE, "Live-Simulation ok: %s %s" % (rc, err))
        _ck(len(f.restarts()) == 1 and all(D_DASH in c for c in f.restarts()), "Live-Simulation: genau 1 Neustart prepper-dashboard")
        _ck("Funktionspruefung dashboard.py" in out and "kein API-Schluessel im Log" in out, "Live-Simulation Pruefzeilen")

        # 10 Rollback-Faelle (ALLE Dateien)
        faelle = [("5xx", "5xx"), ("traceback", "Traceback"), ("lage", "Lage veraendert"), ("restartfail", "Neustart"),
                  ("inaktiv", "Neustart"), ("nicht200", "nicht 200"), ("system404", "nicht 200"), ("keyleak", "API-Schluessel"),
                  ("jslink", "javascript")]
        rb = 0
        for mode, wort in faelle:
            dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
            rc, err, out, f = _lauf_sim(dd, mode)
            zurueck = stand(lesen(os.path.join(dd, MOD))) == START and (not lage_ok or lesen(os.path.join(dd, LP)) == lage_raw)
            ok = err is not None and "Rollback" in err and wort in err and zurueck and len(f.restarts()) >= 2
            _ck(ok, "Rollback %s: rc %s err %s zurueck %s restarts %d" % (mode, rc, err, zurueck, len(f.restarts())))
            rb += 1 if ok else 0
            _ck(not any(len(c) > 2 and c[1] == "restart" and c[2] != D_DASH for c in f.calls), "Rollback %s: fremder Dienst" % mode)
        # Funktionspruefung schlaegt nach Neustart fehl
        dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
        orig = fix_pruefen
        zustand = {"n": 0}

        def pruef_kaputt(raw, quelle=None):
            zustand["n"] += 1
            if zustand["n"] >= 2:
                return ["erzwungen"], []
            return orig(raw, quelle=quelle)
        globals()["fix_pruefen"] = pruef_kaputt
        try:
            rc, err, out, f = _lauf_sim(dd, "ok")
        finally:
            globals()["fix_pruefen"] = orig
        zurueck = stand(lesen(os.path.join(dd, MOD))) == START and (not lage_ok or lesen(os.path.join(dd, LP)) == lage_raw)
        ok = err is not None and "Funktionspruefung" in err and zurueck
        _ck(ok, "Rollback Funktionspruefung: %s" % err)
        rb += 1 if ok else 0
        # Schreibfehler an der zweiten Datei -> erste wird zurueckgesetzt
        if lage_ok:
            dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
            orig_s = schreibe
            zaehler = {"n": 0}

            def schreib_kaputt(p, daten):
                zaehler["n"] += 1
                if zaehler["n"] == 2:
                    raise OSError("Platte voll (Test)")
                orig_s(p, daten)
            globals()["schreibe"] = schreib_kaputt
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    anwenden(dd, False, True, False)
                err = None
            except Stop as exc:
                err = str(exc)
            finally:
                globals()["schreibe"] = orig_s
            ok = err is not None and stand(lesen(os.path.join(dd, MOD))) == START and lesen(os.path.join(dd, LP)) == lage_raw
            _ck(ok, "Schreibfehler 2. Datei: dashboard.py nicht zurueckgesetzt: %s" % err)
            rb += 1 if ok else 0
        # Schreibfehler erste Datei (korrupt geschrieben)
        dd = _kopie(tempfile.mkdtemp(prefix="rb-", dir=tmpdir), quelle)
        orig_s = schreibe
        kaputt = {"n": 0}

        def schreib_kaputt2(p, daten):
            kaputt["n"] += 1
            orig_s(p, b"kaputt" if kaputt["n"] == 1 else daten)
        globals()["schreibe"] = schreib_kaputt2
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                anwenden(dd, False, True, False)
            err = None
        except Stop as exc:
            err = str(exc)
        finally:
            globals()["schreibe"] = orig_s
        ok = err is not None and stand(lesen(os.path.join(dd, MOD))) == START
        _ck(ok, "Schreibfehler nicht zurueckgesetzt: %s" % err)
        rb += 1 if ok else 0
        print("  Rollback-Faelle geprueft: %d" % rb)

        # 11 CLI
        skript = os.path.abspath(__file__)
        dd = _kopie(tempfile.mkdtemp(prefix="cli-", dir=tmpdir), quelle)
        r = subprocess.run([sys.executable, skript, "--basis", dd, "--dry-run"], capture_output=True, text=True, timeout=180)
        _ck(r.returncode == 0 and stand(lesen(os.path.join(dd, MOD))) == START, "CLI dry-run: %s %s" % (r.returncode, r.stdout[-300:] + r.stderr[-300:]))
        r = subprocess.run([sys.executable, skript, "--basis", dd], capture_output=True, text=True, timeout=180)
        _ck(r.returncode == 0 and stand(lesen(os.path.join(dd, MOD))) == ENDE and "kein Neustart" in r.stdout, "CLI apply --basis: %s %s" % (r.returncode, r.stdout[-400:] + r.stderr[-300:]))
        r = subprocess.run([sys.executable, skript, "--basis", dd, "--apply"], capture_output=True, text=True, timeout=180)
        _ck(r.returncode == 0 and "bereits angewandt" in r.stdout, "CLI Wiederholung: %s %s" % (r.returncode, r.stdout[-300:]))
        r = subprocess.run([sys.executable, skript, "--basis", dd, "--quatsch"], capture_output=True, text=True, timeout=60)
        _ck(r.returncode != 0, "CLI unbekannte Option")
        # sudo-Rechte: Besitzer bleibt
        if os.geteuid() == 0:
            dd = _kopie(tempfile.mkdtemp(prefix="sudo-", dir=tmpdir), quelle)
            for n_ in (MOD, LP):
                if os.path.exists(os.path.join(dd, n_)):
                    os.chown(os.path.join(dd, n_), 65534, 65534)
            r = subprocess.run([sys.executable, skript, "--basis", dd], capture_output=True, text=True, timeout=180)
            ok_o = all((os.stat(os.path.join(dd, n_)).st_uid, os.stat(os.path.join(dd, n_)).st_gid) == (65534, 65534)
                       for n_ in os.listdir(dd) if n_.startswith((MOD, LP)))
            _ck(r.returncode == 0 and ok_o, "sudo: Besitzer nicht erhalten (inkl. Backups)")
            _ck(not [x for x in os.listdir(dd) if x == "__pycache__"], "sudo: __pycache__ angelegt")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
    if _R.fehler:
        return 1
    print("selftest: ok", flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--apply", action="store_true", help="Standardlauf (gleich wie ohne Option)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=None)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        root = a.basis or BASIS
        live = os.path.abspath(root) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-audit-haertung.py")
        return anwenden(root, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
