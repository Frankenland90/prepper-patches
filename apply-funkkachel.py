#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funkkachel: ACARS-Kachel kompakt, ATIS vor ACARS, bessere ACARS-Klartexte, Flugfunk-Wache (Frank, 10.12.2026).

acars_kachel.py  /adsb Datalink-Kachel: letzte 5 Fluege der letzten 6 h (Notfall/Hinweis-Fluege immer), je Flug eine
                 aufklappbare Kopfzeile mit Uhrzeit (Berlin, ueber PZ bzw. Serverzeit), jede Meldung mit Zeitstempel,
                 gleiche Meldungen zusammengefasst (Nx), aeltere hinter '+N weitere', Rohtext eingeklappt, ein Rahmen.
                 Aufklapp-Zustand je Flug ueber /api/zusatzinfo (Schluessel adsb.acf_<flug>). Speicherung bleibt 2 Tage.
acars_klar.py    Positionsmeldungen: weitere Form 'POS N4926 E01100', FL/Mach/Treibstoff aus dem Text, UTC = Berliner Zeit;
                 Label-Tabelle nach ARINC 620 erweitert; H1-Zahlenkolonnen, Oel-, DMS- und Leistungsberichte als
                 'Bordsystem-Daten: ...'.
flugfunk.py      Flugfunk-Wache: laeuft rtl_airband, kommt aber >10 min weder eine live-Datei noch 'Writing to', steht in
                 flugfunk_wache.json ein Hinweis. Hoechstens 1 Einzelstick-Reset je 6 h, nur ueber den vorhandenen Haken
                 (usb-reset <SN>), nur wenn die Seriennummer in sysfs genau den RTL-Stick an Port 1-1.1.3 ergibt; nie USV,
                 Airspy, Hub oder SSD. Ein Pruefsatz in selftest_atis2 akzeptiert die Wache dahinter.
dashboard.py     Block funkKachel: ATIS-Block vor <!--acars-->, Hinweis 'Flugfunk-Stick liefert keine Daten seit ...' auf
                 /funk, /pi und /adsb, ATIS-Kachel nennt den Grund, /api/flugfunk/wache (nur lesen), Zusatzinfo-Regel
                 adsb.acf_. Lage, /api/lage_grund und Blinken bleiben unveraendert, kein AUFFAELLIG.
atis_kachel.py, eddn_atis.py, zusatzinfo.py, prepper_sdr.py, lage_pages.py bleiben unveraendert.

Guards START/ENDE je Datei (START auch aus *.bak-*), Backup *.bak-funkkachel-<zeit>, atomar. Neustart prepper-sdr und
prepper-dashboard, dann /api/sysboot/status loading=false (max 240 s). Auto-Rollback aller vier Dateien bei 5xx, Lage
veraendert, Traceback, Block nicht aktiv. Keine Seriennummern und keine Funkinhalte in Ausgaben. Keine Zeitsperre.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR
"""
from __future__ import annotations

import argparse
import base64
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
import zlib
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "funkkachel"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("FUNKKACHEL_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("FUNKKACHEL_BOOT_MAX") or 240)
SDR_FRIST_S = 90
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
RUN = None
GEHEIM = set()

DASH = "dashboard.py"
FF = "flugfunk.py"
AK = "acars_kachel.py"
KL = "acars_klar.py"
DATEIEN = (DASH, FF, AK, KL)
NUR_LESEN = ("eddn_atis.py", "atis_kachel.py", "zusatzinfo.py")
ATIS_KACHEL_OK = ("fca3010bf951d5d2950ddff5a6f2f7b3fcff6d605aabbbcffa8fa197894f15c3",
                  "8b01229dea31b845accc4c05bc2deac9d5ed70f0431847e0b208acecd0ec0722")

START = {
    DASH: ('9bba0feb95cb5346562e3da76276daad82d70e048f20b24de69242c69b8ea73b', 1564190),
    FF: ('1d0dba2fe4989d3d1e5842f88c4dadaa1f027891ad5b42ad2ac4d8135b8532e9', 196392),
    AK: ('278b5bc287f5187674e0c79a9b3821475fd35c1f29f1084571a6457d71bb6fc2', 39105),
    KL: ('9155c20f69fef53ce209fed5bbf3270af5af0482aeb7c5c94f0bc5fcd09f5667', 30466),
}
ENDE = {
    DASH: ('136792cba61732adebffce0f62f6d97c59db7601bf171c5f9886e5d84e14ca45', 1573137),
    FF: ('c1dc48da08634355a228d56e70a5b2f7a145b646992714a9023810d003fe6ecb', 213821),
    AK: ('85f7a86dd8f1192a8ac69bede67e649374ec3cf53ad777a78e3b6edefc3b860e', 48026),
    KL: ('f368592f3d31f2d8e855ed732ade6a15a4772be9683dd24955ed26526503cf49', 37817),
}

SEITEN = ["/", "/adsb", "/funk", "/pi", "/energie", "/umwelt", "/system", "/karte", "/mesh", "/zuhause"]
APIS = ["/api/acars", "/api/atis", "/api/flugfunk", "/api/lage_grund", "/api/zusatzinfo/status", "/api/sdr/status"]
NEU_APIS = ["/api/flugfunk/wache"]

DASH_ANKER = "# ===== /atisKachel =====\n"
FF_ANKER = '\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["atis2-selftest"]:\n'
FF_ALT_ASSERT = "    assert config_text is _atis2_config_text and status is _atis2_status and Session.einen_durchgang is _atis2_einen_durchgang\n"
FF_NEU_ASSERT = ("    assert config_text is _atis2_config_text and status is _atis2_status and Session.einen_durchgang in "
                 "(_atis2_einen_durchgang, globals().get(\"_fw_durchgang\"))   # funkkachel: Wache haengt sich dahinter\n")
FF_MAIN = '\n\n\nif __name__ == "__main__" and __import__("sys").argv[1:] == ["fw-selftest"]:\n    print(selftest_fw())\n    raise SystemExit(0)\n'

FK_BLOCK = '# ===== funkKachel: ATIS vor ACARS auf /adsb, Flugfunk-Wache als Hinweis auf /funk, /pi und /adsb (nie Lage), Aufklapp-Zustand der ACARS-Fluege ueber /api/zusatzinfo; nur Anzeige =====\nimport json as _fk_json\n\n_FK_JS = r"""(function(){\nvar D=__D__,P=__P__;\nfunction ziel(){\n  if(P===\'/adsb\'){var a=document.getElementById(\'ffNot\')||document.getElementById(\'ffKopf\');return a;}\n  if(P===\'/funk\'){return document.getElementById(\'t4Why\');}\n  if(P===\'/pi\'){var t=[].slice.call(document.querySelectorAll(\'.card > .title\'));for(var i=0;i<t.length;i++){if(/Systemstatus/.test(t[i].textContent||\'\'))return t[i];}}\n  return null;\n}\nfunction zeig(d){\n  try{\n    if(d)D=d;\n    var e=document.getElementById(\'fwHinweis\');\n    if(!e){\n      if(!(D&&D.an))return;\n      var z=ziel();if(!z||!z.parentNode)return;\n      e=document.createElement(\'div\');e.id=\'fwHinweis\';e.setAttribute(\'role\',\'status\');\n      e.style.cssText=\'margin:4px 0;font-size:13px;color:#e2e8f0;overflow-wrap:anywhere\';\n      z.parentNode.insertBefore(e,z.nextSibling);\n    }\n    if(D&&D.an){e.textContent=\'\\u24d8 \'+(D.text||\'\');e.style.display=\'\';}else{e.textContent=\'\';e.style.display=\'none\';}\n  }catch(x){}\n}\nfunction hol(){try{fetch(\'/api/flugfunk/wache\',{credentials:\'same-origin\',cache:\'no-store\'}).then(function(r){return r.ok?r.json():null;}).then(function(j){if(j)zeig(j);}).catch(function(){});}catch(x){}}\nif(document.readyState===\'loading\')document.addEventListener(\'DOMContentLoaded\',function(){zeig();});else zeig();\nsetTimeout(function(){zeig();},1500);setInterval(hol,60000);\n})();"""\nFK_STATE = {"atis_vor": 0, "js": 0, "zi_regel": 0, "atis_grund": 0, "hook": 0}\n\n\ndef _fk_base():\n    return globals().get("_SDR_BASE") or "/home/fmg/prepper-dashboard"\n\n\ndef _fk_hinweis(base):\n    try:\n        import flugfunk as _fk_ff\n        h = _fk_ff.fw_hinweis(base)\n        return h if isinstance(h, dict) else {"an": False, "text": "", "kurz": ""}\n    except Exception:\n        return {"an": False, "text": "", "kurz": ""}\n\n\ndef _fk_atis_vor(html):\n    """ATIS-Block (<!--atis-->...<!--/atis-->) direkt vor den ACARS-Block (<!--acars-->). Jeder Zweifel -> unveraendert."""\n    try:\n        if html.count("<!--atis-->") != 1 or html.count("<!--/atis-->") != 1 or html.count("<!--acars-->") != 1:\n            return html\n        a0, a1, c0 = html.find("<!--atis-->"), html.find("<!--/atis-->"), html.find("<!--acars-->")\n        if a1 < a0 or a0 < c0:\n            return html\n        e = a1 + len("<!--/atis-->")\n        blk = html[a0:e]\n        rest = html[:a0] + html[e:]\n        c0 = rest.find("<!--acars-->")\n        return rest[:c0] + blk + rest[c0:]\n    except Exception:\n        return html\n\n\ndef _fk_seite(p, html, base, hinweis=None):\n    if not isinstance(html, str) or \'id="fw-js"\' in html:\n        return html\n    if p == "/adsb":\n        neu = _fk_atis_vor(html)\n        if neu != html:\n            FK_STATE["atis_vor"] += 1\n        html = neu\n    j = html.rfind("</body>")\n    if j < 0:\n        return html\n    d = hinweis if isinstance(hinweis, dict) else _fk_hinweis(base)\n    d = {"an": bool(d.get("an")), "text": str(d.get("text") or "")}\n    js = _FK_JS.replace("__D__", _fk_json.dumps(d, ensure_ascii=True).replace("</", "<\\\\/")).replace("__P__", _fk_json.dumps(p))\n    FK_STATE["js"] += 1\n    return html[:j] + \'<script id="fw-js">\' + js + "</script>" + html[j:]\n\n\ndef _fk_after(resp):\n    try:\n        from flask import request as _fk_rq\n        p = _fk_rq.path\n        if p not in ("/adsb", "/funk", "/pi") or resp.status_code != 200 or getattr(resp, "direct_passthrough", False):\n            return resp\n        if resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":\n            return resp\n        body = resp.get_data(as_text=True)\n        neu = _fk_seite(p, body, _fk_base())\n        if neu != body:\n            resp.set_data(neu)\n    except Exception as e:\n        print("funkKachel after:", type(e).__name__, flush=True)\n    return resp\n\n\ndef _fk_wache_api():\n    from flask import jsonify\n    d = _fk_hinweis(_fk_base())\n    return jsonify({"an": bool(d.get("an")), "text": str(d.get("text") or ""), "kurz": str(d.get("kurz") or "")})\n\n\ndef _fk_atis_wrap(orig, hinweis_fn):\n    def status(base, *a, **k):\n        st = orig(base, *a, **k)\n        try:\n            h = hinweis_fn(base)\n            if isinstance(st, dict) and h.get("an"):\n                mehr = [x for x in (st.get("mehr") or []) if x != h.get("text")]\n                if not st.get("da"):\n                    st["kopf"] = "Noch keine ATIS · " + (h.get("kurz") or "Flugfunk-Stick liefert keine Daten")\n                mehr.insert(0, h.get("text") or h.get("kurz") or "")\n                st["mehr"] = mehr\n                st["grund"] = h.get("kurz") or ""\n        except Exception:\n            pass\n        return st\n    status._fk = True\n    return status\n\n\ndef _fk_zi_regel():\n    """Serien-Regel \'adsb.acf_\' in zusatzinfo: erlaubt Schluessel adsb.acf_<flug> fuer den Aufklapp-Zustand; markiert keine Kachel."""\n    zi = globals().get("_zi")\n    if zi is None:\n        return False\n    liste = zi.RULES.setdefault("/adsb", [])\n    if any(r.get("k") == "adsb.acf_" for r in liste):\n        return True\n    liste.append(zi._r("adsb.acf_", [], keep=[], serie="^(?!)(nie)$"))\n    if hasattr(zi, "regeln_ok") and not zi.regeln_ok(zi.RULES):\n        liste[:] = [r for r in liste if r.get("k") != "adsb.acf_"]\n        return False\n    return True\n\n\ndef selftest_funkkachel():\n    h = \'<html><body><p>a</p><!--flugfunk-->F<!--/flugfunk--><!--acars--><div id="acarsBox"></div><!--/acars--><!--atis--><div id="atisBox"></div><!--/atis--></body></html>\'\n    n = _fk_atis_vor(h)\n    assert n.index("<!--atis-->") < n.index("<!--acars-->") < n.index("<!--/acars-->") and n.count(\'id="atisBox"\') == 1 and len(n) == len(h), n\n    assert _fk_atis_vor(n) == n and _fk_atis_vor("<html></html>") == "<html></html>"\n    zwei = h.replace("<!--atis-->", "<!--atis--><!--atis-->", 1)\n    assert _fk_atis_vor(zwei) == zwei\n    s = _fk_seite("/adsb", h, "/nirgends", {"an": True, "text": "Flugfunk-Stick liefert keine Daten seit 06.12. 19:06"})\n    assert s.count(\'id="fw-js"\') == 1 and s.index(\'id="fw-js"\') > s.index("<!--/acars-->") and "__D__" not in s and \'"/adsb"\' in s, s[-300:]\n    assert _fk_seite("/adsb", s, "/nirgends") == s\n    x = _fk_seite("/pi", "<html><body><b>x</b></body></html>", "/x", {"an": True, "text": "a</script>b"})\n    assert "a<\\\\/script>b" in x and x.count("</script>") == 1, x\n    assert _fk_seite("/funk", "kein html", "/x", {"an": True}) == "kein html"\n    calls = []\n\n    def orig(base, now=None):\n        calls.append(base)\n        return {"da": False, "kopf": "Noch keine ATIS", "mehr": ["Nächste Abhörung ca. 10:30"], "lvl": ""}\n    w = _fk_atis_wrap(orig, lambda b: {"an": True, "text": "Flugfunk-Stick liefert keine Daten seit 06.12. 19:06", "kurz": "Flugfunk-Stick liefert keine Daten"})\n    st = w("/b")\n    assert st["kopf"] == "Noch keine ATIS · Flugfunk-Stick liefert keine Daten" and st["mehr"][0].endswith("19:06") and st["lvl"] == "" and len(st["mehr"]) == 2, st\n    w2 = _fk_atis_wrap(lambda b, now=None: {"da": True, "kopf": "Info K · 09:29", "mehr": [], "lvl": ""}, lambda b: {"an": False})\n    assert w2("/b") == {"da": True, "kopf": "Info K · 09:29", "mehr": [], "lvl": ""}\n    w3 = _fk_atis_wrap(lambda b, now=None: {"da": True, "kopf": "Info K", "mehr": [], "lvl": ""}, lambda b: 1 / 0)\n    assert w3("/b")["kopf"] == "Info K"\n    return "funkKachel ok (ATIS vor ACARS, Wache-Hinweis /funk /pi /adsb, Lage unveraendert)"\n\n\ntry:\n    _fk_st = selftest_funkkachel()\n    if "_atk" in globals() and not getattr(_atk.status, "_fk", False):\n        _atk.status = _fk_atis_wrap(_atk.status, _fk_hinweis)\n        FK_STATE["atis_grund"] = 1\n    FK_STATE["zi_regel"] = 1 if _fk_zi_regel() else 0\n    if "app" in globals():\n        if not any(getattr(r, "rule", "") == "/api/flugfunk/wache" for r in app.url_map.iter_rules()):\n            app.add_url_rule("/api/flugfunk/wache", endpoint="flugfunk_wache", view_func=_fk_wache_api, methods=["GET"])\n        _fk_funcs = app.after_request_funcs.setdefault(None, [])\n        _fk_funcs[:] = [f for f in _fk_funcs if getattr(f, "__name__", "") != "_fk_after"]\n        # after_request laeuft rueckwaerts: direkt vor _atis_after einsortiert laeuft der Haken danach (ATIS-Block ist dann da),\n        # Zusatzinfo (Index 0) bleibt zuletzt.\n        _fk_pos = next((i for i, f in enumerate(_fk_funcs) if getattr(f, "__name__", "") == "_atis_after"), None)\n        if _fk_pos is None:\n            _fk_pos = 1 if _fk_funcs and getattr(_fk_funcs[0], "__name__", "") == "_zi_after" else 0\n        _fk_funcs.insert(_fk_pos, _fk_after)\n        FK_STATE["hook"] = 1\n    print("funkKachel aktiv: %s; ATIS-Grund %s, Zusatzinfo-Regel %s" % (_fk_st, FK_STATE["atis_grund"], FK_STATE["zi_regel"]), flush=True)\nexcept Exception as _fk_e:\n    print("funkKachel FEHLER:", _fk_e, flush=True)\n# ===== /funkKachel ====='
FW_BLOCK = '# ===== funkWache (funkkachel): Flugfunk-Stick liefert keine Daten -> nur Hinweis (Lage unveraendert), hoechstens 1 Einzelstick-Reset je 6 h =====\n# Laeuft rtl_airband (Durchgang "ok"/"halte"), aber seit mehr als FW_STILL_S kam weder eine Datei im live-Ordner (continuous=true schreibt\n# laufend, solange der Stick Samples liefert) noch ein "Writing to", steht in flugfunk_wache.json alarm=true. Das Dashboard zeigt daraus\n# einen Hinweis auf /funk, /pi und /adsb (ATIS-Kachel nennt den Grund). Lage, Blinken und AUFFAELLIG bleiben unberuehrt.\n# Reset: nur ueber den vorhandenen Einzelstick-Haken (RESET_HOOK, prepper_sdr \'usb-reset <SN>\'), nur wenn die Seriennummer in sysfs genau\n# einen RTL-Stick (0bda:2838/2832, kein Hub) an Port FW_PORT ergibt; nie USV, Airspy, Hub oder SSD. Hoechstens einmal je FW_RESET_S,\n# Zeitpunkt wird vor dem Aufruf gespeichert. Rueckschalter: sdr_config.json flugfunk_reset=false (wie ff1). Keine Seriennummer in Ausgaben.\nFW_DATEI = "flugfunk_wache.json"\nFW_STILL_S = 600\nFW_RESET_S = 6 * 3600\nFW_ALT_S = 900\nFW_PORT = "1-1.1.3"\nFW_VERBOTEN = ("1-1.3",)\nFW_RTL = (("0bda", "2838"), ("0bda", "2832"))\n_FW = {"clock": None}\n\n\ndef _fw_now():\n    c = _FW.get("clock")\n    return c() if c else time.time()\n\n\ndef _fw_sysroot():\n    return os.environ.get("SDR_SYSFS_USB") or "/sys/bus/usb/devices"\n\n\ndef _fw_rd(d, name):\n    with open(os.path.join(d, name), encoding="utf-8", errors="replace") as fh:\n        return fh.read().strip()\n\n\ndef fw_port(serial, root=None):\n    """Port (z. B. 1-1.1.3) des einen RTL-Sticks mit dieser Seriennummer, sonst None. Nur lesen."""\n    root = root or _fw_sysroot()\n    try:\n        namen = os.listdir(root)\n    except OSError:\n        return None\n    treffer = []\n    for n in namen:\n        if ":" in n or not n[:1].isdigit():\n            continue\n        d = os.path.join(root, n)\n        try:\n            vid, pid, ser = _fw_rd(d, "idVendor").lower(), _fw_rd(d, "idProduct").lower(), _fw_rd(d, "serial")\n        except OSError:\n            continue\n        if ser != str(serial) or (vid, pid) not in FW_RTL:\n            continue\n        try:\n            if _fw_rd(d, "bDeviceClass") == "09":\n                continue\n        except OSError:\n            pass\n        treffer.append(n)\n    return treffer[0] if len(treffer) == 1 else None\n\n\ndef fw_daten_t(base, sess=None):\n    """Juengster Beleg fuer echte Samples: Datei im live-Ordner (mtime) oder \'Writing to\' im laufenden Durchgang. -> Epoch oder None."""\n    t = 0.0\n    ordner = os.path.join(base, AUDIO_ORDNER, "live")\n    try:\n        for name in os.listdir(ordner):\n            try:\n                st = os.stat(os.path.join(ordner, name))\n                if st.st_size > 0:\n                    t = max(t, st.st_mtime)\n            except OSError:\n                continue\n    except OSError:\n        pass\n    try:\n        t = max(t, float(getattr(sess, "_ff1_wt", 0.0) or 0.0))\n    except (TypeError, ValueError):\n        pass\n    return t or None\n\n\ndef _fw_kanal_t(base):\n    """Erster Lauf ohne gespeicherten Stand: juengste Aufnahme in den Kanal-Ordnern (nur mtime, kein Inhalt). -> Epoch oder None."""\n    t = 0.0\n    root = os.path.join(base, AUDIO_ORDNER)\n    try:\n        namen = [n for n in os.listdir(root) if n.isdigit()]\n    except OSError:\n        return None\n    for n in namen[:40]:\n        ordner = os.path.join(root, n)\n        try:\n            for name in os.listdir(ordner)[:500]:\n                try:\n                    st = os.stat(os.path.join(ordner, name))\n                    if st.st_size > 0:\n                        t = max(t, st.st_mtime)\n                except OSError:\n                    continue\n        except OSError:\n            continue\n    return t or None\n\n\ndef fw_lesen(base):\n    try:\n        with open(os.path.join(base, FW_DATEI), encoding="utf-8") as fh:\n            d = json.load(fh)\n        return d if isinstance(d, dict) else {}\n    except Exception:\n        return {}\n\n\ndef _fw_schreiben(base, d):\n    pfad = os.path.join(base, FW_DATEI)\n    tmp = pfad + ".tmp"\n    with open(tmp, "w", encoding="utf-8") as fh:\n        json.dump(d, fh, sort_keys=True)\n        fh.flush()\n        os.fsync(fh.fileno())\n    os.replace(tmp, pfad)\n\n\ndef _fw_zeit(ts, jetzt=None):\n    """Berliner Zeit kurz: \'09:29\', \'gestern 22:14\', \'06.12. 19:06\'."""\n    try:\n        from datetime import datetime\n        try:\n            from zoneinfo import ZoneInfo\n            tz = ZoneInfo("Europe/Berlin")\n        except Exception:\n            tz = None\n        d = datetime.fromtimestamp(float(ts), tz)\n        n = datetime.fromtimestamp(float(_fw_now() if jetzt is None else jetzt), tz)\n        tage = (n.date() - d.date()).days\n        hm = d.strftime("%H:%M")\n        return hm if tage == 0 else ("gestern " + hm if tage == 1 else d.strftime("%d.%m. ") + hm)\n    except Exception:\n        return ""\n\n\ndef _fw_reset(sess, base, st, jetzt):\n    """Hoechstens 1 Einzelstick-Reset je FW_RESET_S, nur Port FW_PORT. Aendert st (reset_t, reset_txt)."""\n    try:\n        if not _ff1_cfg(base).get("reset", True):\n            st["reset_txt"] = "Reset abgeschaltet"\n            return False\n    except Exception:\n        pass\n    letzt = float(st.get("reset_t") or 0)\n    if letzt and 0 <= jetzt - letzt < FW_RESET_S:\n        return False\n    if jetzt - float(st.get("reset_pruef_t") or 0) < FW_STILL_S:\n        return False\n    st["reset_pruef_t"] = int(jetzt)\n    hook = RESET_HOOK\n    if hook is None:\n        return False\n    serial = (rolle_lesen(base) or {}).get("serial") or SERIAL\n    if not serial_ok(serial):\n        st["reset_txt"] = "Seriennummer ungueltig - kein Reset"\n        return False\n    port = fw_port(serial)\n    if port is None:\n        st["reset_txt"] = "Stick nicht eindeutig gefunden - kein Reset"\n        sess.journal("wache: Stick nicht eindeutig in sysfs - kein Reset")\n        return False\n    if port != FW_PORT or port in FW_VERBOTEN:\n        st["reset_txt"] = "Port %s statt %s - kein Reset" % (port, FW_PORT)\n        sess.journal("wache: Stick an Port %s statt %s - kein Reset" % (port, FW_PORT))\n        return False\n    st["reset_t"] = int(jetzt)\n    try:\n        _fw_schreiben(base, st)   # zaehlt vor dem Aufruf, auch bei Fehlschlag\n    except OSError as exc:\n        sess.journal("wache: Sperre nicht schreibbar (%s) - kein Reset" % type(exc).__name__)\n        return False\n    try:\n        rc, _txt, wieder = hook(serial)\n    except Exception as exc:\n        rc, wieder = 99, False\n        _txt = type(exc).__name__\n    st["reset_txt"] = ("Reset ok" if rc == 0 else "Reset rc %s" % rc) + (", Stick wieder da" if wieder else "")\n    meldung = "Flugfunk-Stick ohne Daten: Einzelstick-Reset Port %s rc %s%s" % (port, rc, ", wieder da" if wieder else "")\n    sess.journal("wache: " + meldung)\n    _log(base, "reset", meldung)\n    return rc == 0\n\n\ndef fw_pruefen(sess, base, ergebnis, jetzt=None):\n    """Nach jedem Durchgang. -> Zustand (dict). Schreibt flugfunk_wache.json bei Aenderung bzw. jede Minute."""\n    jetzt = _fw_now() if jetzt is None else float(jetzt)\n    st = fw_lesen(base)\n    alt = dict(st)\n    dt = fw_daten_t(base, sess)\n    if not dt and not st.get("daten_t"):\n        dt = _fw_kanal_t(base)\n    if dt:\n        st["daten_t"] = int(max(float(st.get("daten_t") or 0), dt))\n    if ergebnis in ("ok", "halte"):\n        if not getattr(sess, "_fw_lauf", None):\n            sess._fw_lauf = jetzt\n    else:\n        sess._fw_lauf = None\n    lauf = getattr(sess, "_fw_lauf", None)\n    letzte = float(st.get("daten_t") or 0)\n    alarm = bool(lauf) and jetzt - max(letzte, lauf) > FW_STILL_S\n    if alarm and not alt.get("alarm"):\n        st["seit"] = int(letzte) if letzte else int(lauf)\n        sess.journal("wache: Flugfunk-Stick liefert keine Daten seit %s" % _fw_zeit(st["seit"], jetzt))\n        _log(base, "wache", "Flugfunk-Stick liefert keine Daten")\n    elif not alarm and alt.get("alarm") and letzte > float(alt.get("t") or 0) - FW_STILL_S:\n        sess.journal("wache: Flugfunk-Stick liefert wieder Daten")\n        _log(base, "wache", "Flugfunk-Stick liefert wieder Daten")\n    if not alarm:\n        st.pop("seit", None)\n    st.update({"v": 1, "alarm": alarm, "lauf": int(lauf) if lauf else None, "t": int(jetzt)})\n    if alarm and getattr(sess, "proc", None) is None:\n        _fw_reset(sess, base, st, jetzt)\n    if st.get("alarm") != alt.get("alarm") or jetzt - float(alt.get("t") or 0) >= 60 or st.get("reset_t") != alt.get("reset_t") \\\n            or st.get("reset_txt") != alt.get("reset_txt"):\n        try:\n            _fw_schreiben(base, st)\n        except OSError:\n            pass\n    return st\n\n\ndef fw_hinweis(base, jetzt=None):\n    """Fuer die Anzeige (Dashboard): {\'an\': bool, \'text\': str, \'kurz\': str}. Veraltete Datei -> aus."""\n    aus = {"an": False, "text": "", "kurz": ""}\n    try:\n        jetzt = time.time() if jetzt is None else float(jetzt)\n        st = fw_lesen(base)\n        if not st.get("alarm") or not 0 <= jetzt - float(st.get("t") or 0) <= FW_ALT_S:\n            return aus\n        seit = st.get("seit")\n        kurz = "Flugfunk-Stick liefert keine Daten"\n        text = kurz + ((" seit " + _fw_zeit(seit, jetzt)) if seit else "")\n        rt = float(st.get("reset_t") or 0)\n        if rt and jetzt - rt < FW_RESET_S:\n            text += " · Reset %s ohne Wirkung, Stick ab- und anstecken" % _fw_zeit(rt, jetzt)\n        return {"an": True, "text": text, "kurz": kurz, "seit": seit}\n    except Exception:\n        return aus\n\n\n_fw_orig_durchgang = Session.einen_durchgang\n\n\ndef _fw_durchgang(self, base, dwell=None, spawn=None):\n    r = _fw_orig_durchgang(self, base, dwell=dwell, spawn=spawn)\n    if dwell is None and spawn is None:\n        try:\n            fw_pruefen(self, base, r)\n        except Exception as exc:\n            try:\n                self.journal("wache Fehler %s" % type(exc).__name__)\n            except Exception:\n                pass\n    return r\n\n\nSession.einen_durchgang = _fw_durchgang\nprint("flugfunk: funkWache aktiv: >%d min ohne Daten -> Hinweis (Lage unveraendert), Reset max. 1 je %d h nur Port %s" % (FW_STILL_S // 60, FW_RESET_S // 3600, FW_PORT), flush=True)\n\n\ndef selftest_fw():\n    import shutil as _sh\n    import tempfile\n    tmp = tempfile.mkdtemp(prefix="fw-")\n    sysd = tempfile.mkdtemp(prefix="fw-sys-")\n    keep_hook, keep_env, keep_clock = RESET_HOOK, os.environ.get("SDR_SYSFS_USB"), _FW.get("clock")\n    uhr = [1796900000.0]\n    aufrufe = []\n    try:\n        globals()["RESET_HOOK"] = lambda sn: (aufrufe.append(sn) or (0, "ok", True))\n        os.environ["SDR_SYSFS_USB"] = sysd\n        _FW["clock"] = lambda: uhr[0]\n        sn = "90000003"\n\n        def geraet(name, vid, pid, ser, klasse="00"):\n            d = os.path.join(sysd, name)\n            os.makedirs(d, exist_ok=True)\n            for k, v in (("idVendor", vid), ("idProduct", pid), ("serial", ser), ("bDeviceClass", klasse)):\n                with open(os.path.join(d, k), "w") as fh:\n                    fh.write(v + "\\n")\n        geraet("1-1.1.3", "0bda", "2838", sn)\n        geraet("1-1.3", "0665", "5161", sn)            # USV mit gleicher Kennung: anderer Hersteller -> nie\n        geraet("1-1.1", "05e3", "0610", sn, "09")      # Hub -> nie\n        geraet("1-1.2", "1d50", "60a1", sn)            # Airspy -> nie\n        os.makedirs(os.path.join(sysd, "1-1.1.3:1.0"), exist_ok=True)\n        assert fw_port(sn) == "1-1.1.3" and fw_port("12345678") is None\n        with open(os.path.join(tmp, ROLLE), "w") as fh:\n            json.dump({"rolle": "flugfunk", "serial": sn, "gain": 40}, fh)\n\n        class S:\n            proc = None\n            _ff1_wt = 0.0\n            logs = []\n\n            def journal(self, text, now=None):\n                self.logs.append(str(text))\n                return True\n        s = S()\n        # 0) erster Lauf: juengste Kanal-Aufnahme als letzte Daten (nur mtime)\n        kanal = os.path.join(tmp, AUDIO_ORDNER, "121500000")\n        os.makedirs(kanal, exist_ok=True)\n        with open(os.path.join(kanal, "spruch_1.mp3"), "wb") as fh:\n            fh.write(b"x" * 900)\n        os.utime(os.path.join(kanal, "spruch_1.mp3"), (1796000000, 1796000000))\n        assert _fw_kanal_t(tmp) == 1796000000\n        st = fw_pruefen(s, tmp, "ok")\n        assert st["daten_t"] == 1796000000 and st["alarm"] is False, st\n        uhr[0] += 660\n        st = fw_pruefen(s, tmp, "ok")\n        assert st["alarm"] is True and st["seit"] == 1796000000 and aufrufe == [sn], st\n        _sh.rmtree(kanal)\n        os.remove(os.path.join(tmp, FW_DATEI))\n        aufrufe[:] = []\n        s._fw_lauf = None\n        uhr[0] = 1796900000.0\n        # 1) laeuft, 5 min ohne Daten: noch kein Alarm\n        st = fw_pruefen(s, tmp, "ok")\n        assert st["alarm"] is False and st["lauf"] == int(uhr[0]) and not aufrufe\n        uhr[0] += 300\n        assert fw_pruefen(s, tmp, "ok")["alarm"] is False\n        # 2) 11 min: Alarm, seit = Laufbeginn, ein Reset an 1-1.1.3\n        uhr[0] += 360\n        st = fw_pruefen(s, tmp, "ok")\n        assert st["alarm"] is True and st["seit"] == 1796900000 and aufrufe == [sn] and st["reset_t"] == int(uhr[0]), st\n        h = fw_hinweis(tmp, uhr[0])\n        assert h["an"] and h["text"].startswith("Flugfunk-Stick liefert keine Daten seit ") and "Reset" in h["text"], h\n        # 3) weiter ohne Daten: kein zweiter Reset innerhalb 6 h\n        for _i in range(30):\n            uhr[0] += 600\n            fw_pruefen(s, tmp, "ok")\n        assert aufrufe == [sn], aufrufe\n        uhr[0] = 1796900660.0 + FW_RESET_S + 1\n        fw_pruefen(s, tmp, "ok")\n        assert aufrufe == [sn, sn], aufrufe\n        # 4) Pause: kein Alarm, kein Reset; nach Pause wieder 10 min Schonfrist\n        st = fw_pruefen(s, tmp, "pause")\n        assert st["alarm"] is False and st["lauf"] is None and not fw_hinweis(tmp, uhr[0])["an"]\n        uhr[0] += 60\n        assert fw_pruefen(s, tmp, "ok")["alarm"] is False\n        # 5) Daten im live-Ordner: Alarm aus, daten_t gemerkt\n        uhr[0] += 700\n        assert fw_pruefen(s, tmp, "ok")["alarm"] is True\n        live = os.path.join(tmp, AUDIO_ORDNER, "live")\n        os.makedirs(live, exist_ok=True)\n        with open(os.path.join(live, "live.raw"), "wb") as fh:\n            fh.write(b"x" * 100)\n        os.utime(os.path.join(live, "live.raw"), (uhr[0], uhr[0]))\n        st = fw_pruefen(s, tmp, "ok")\n        assert st["alarm"] is False and st["daten_t"] == int(uhr[0]) and "seit" not in st, st\n        # 6) \'Writing to\' zaehlt als Daten\n        uhr[0] += 500\n        s._ff1_wt = uhr[0]\n        uhr[0] += 400\n        assert fw_pruefen(s, tmp, "ok")["alarm"] is False\n        s._ff1_wt = 0.0\n        # 7) Alarm mit bekannter letzter Datenzeit: seit = letzte Daten\n        uhr[0] += 700\n        st = fw_pruefen(s, tmp, "ok")\n        assert st["alarm"] is True and st["seit"] == st["daten_t"], st\n        # 8) Port weicht ab / Stick doppelt / kein Haken / laufender Prozess -> kein Reset\n        n0 = len(aufrufe)\n        _sh.rmtree(os.path.join(sysd, "1-1.1.3"))\n        geraet("1-1.1.4.4", "0bda", "2838", sn)\n        st = fw_lesen(tmp)\n        st["reset_t"], st["reset_pruef_t"] = 0, 0\n        _fw_schreiben(tmp, st)\n        uhr[0] += 60\n        st = fw_pruefen(s, tmp, "ok")\n        assert len(aufrufe) == n0 and "kein Reset" in st.get("reset_txt", ""), st\n        geraet("1-1.1.3", "0bda", "2838", sn)\n        assert fw_port(sn) is None\n        _sh.rmtree(os.path.join(sysd, "1-1.1.4.4"))\n        st["reset_pruef_t"] = 0\n        _fw_schreiben(tmp, st)\n        s.proc = object()\n        uhr[0] += 60\n        fw_pruefen(s, tmp, "halte")\n        assert len(aufrufe) == n0\n        s.proc = None\n        globals()["RESET_HOOK"] = None\n        st = fw_lesen(tmp)\n        st["reset_pruef_t"] = 0\n        _fw_schreiben(tmp, st)\n        uhr[0] += 60\n        fw_pruefen(s, tmp, "ok")\n        assert len(aufrufe) == n0\n        # 9) Rueckschalter flugfunk_reset=false\n        globals()["RESET_HOOK"] = lambda sn_: (aufrufe.append(sn_) or (0, "ok", True))\n        with open(os.path.join(tmp, "sdr_config.json"), "w") as fh:\n            json.dump({"flugfunk_reset": False}, fh)\n        st = fw_lesen(tmp)\n        st["reset_pruef_t"] = 0\n        _fw_schreiben(tmp, st)\n        uhr[0] += 60\n        assert fw_pruefen(s, tmp, "ok").get("reset_txt") == "Reset abgeschaltet" and len(aufrufe) == n0\n        # 10) Anzeige: veraltete Datei -> aus; keine Seriennummer in Texten\n        assert not fw_hinweis(tmp, uhr[0] + FW_ALT_S + 5)["an"]\n        alles = " ".join(s.logs) + json.dumps(fw_lesen(tmp)) + json.dumps(fw_hinweis(tmp, uhr[0]))\n        assert sn not in alles, "Seriennummer in Ausgabe"\n        assert _fw_zeit(1796900000, 1796900000 + 3600).count(":") == 1 and _fw_zeit("x") == ""\n        assert Session.einen_durchgang is _fw_durchgang and _fw_orig_durchgang is _atis2_einen_durchgang\n        return "funkWache ok (10 min ohne Daten -> Hinweis, 1 Reset je 6 h nur Port %s, Lage unveraendert)" % FW_PORT\n    finally:\n        globals()["RESET_HOOK"] = keep_hook\n        _FW["clock"] = keep_clock\n        if keep_env is None:\n            os.environ.pop("SDR_SYSFS_USB", None)\n        else:\n            os.environ["SDR_SYSFS_USB"] = keep_env\n        _sh.rmtree(tmp, ignore_errors=True)\n        _sh.rmtree(sysd, ignore_errors=True)\n\n# ===== /funkWache ====='
AK_B64 = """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"""
KL_B64 = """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"""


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
    if isinstance(data, str):
        data = data.encode("utf-8")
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


def geheim_aus_dateien(root):
    """Seriennummern aus den Konfigurationen merken (nur zum Maskieren der Ausgabe)."""
    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn|serials?", str(k)) and isinstance(v, (str, int)):
                    merke_geheim(v)
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)
    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as h:
                walk(json.load(h))
        except Exception:
            pass
    try:
        txt = open(os.path.join(root, FF), encoding="utf-8").read()
        m = re.search(r'^SERIAL = "([0-9A-Za-z]{4,})"', txt, re.M)
        if m:
            merke_geheim(m.group(1))
    except Exception:
        pass


def maske(text):
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name in ("journalctl", "pgrep") or (name == "systemctl" and len(cmd) >= 3 and (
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
def _b64(name, raw):
    d = zlib.decompress(base64.b64decode("".join(raw.split()))).decode("utf-8")
    if stand(d) != ENDE[name]:
        raise Stop("STOP eingebettetes %s beschaedigt" % name)
    return d


def patch_dashboard(text):
    if text.count("# ===== funkKachel:") == 1 and FK_BLOCK in text:
        return text, ["dashboard.py bereits auf funkkachel"]
    if text.count(DASH_ANKER) != 1 or "# ===== funkKachel:" in text:
        raise Stop("STOP %s: Marke /atisKachel nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(DASH_ANKER)))
    neu = text.replace(DASH_ANKER, DASH_ANKER + FK_BLOCK + "\n", 1)
    return neu, ["Block funkKachel: ATIS vor ACARS, Wache-Hinweis /funk /pi /adsb, /api/flugfunk/wache, Zusatzinfo-Regel adsb.acf_"]


def patch_flugfunk(text):
    if text.count("# ===== funkWache (funkkachel)") == 1 and FW_BLOCK in text:
        return text, ["flugfunk.py bereits auf funkkachel"]
    if text.count(FF_ANKER) != 1 or text.count(FF_ALT_ASSERT) != 1 or "funkWache" in text:
        raise Stop("STOP %s: Marke atis2-selftest bzw. Pruefsatz nicht eindeutig - nichts geaendert" % FF)
    neu = text.replace(FF_ALT_ASSERT, FF_NEU_ASSERT, 1)
    neu = neu.replace(FF_ANKER, "\n\n" + FW_BLOCK + FF_MAIN + FF_ANKER, 1)
    return neu, ["Flugfunk-Wache: >10 min ohne Daten -> Hinweis, Reset max. 1 je 6 h nur Port 1-1.1.3 (Lage unveraendert)"]


def patch_text(name, text):
    if name == DASH:
        return patch_dashboard(text)
    if name == FF:
        return patch_flugfunk(text)
    if name == AK:
        return _b64(AK, AK_B64), ["ACARS-Kachel kompakt: 5 Fluege/6 h, Kopfzeile mit Zeit aufklappbar, Zeitstempel, Doppelte zusammengefasst"]
    if name == KL:
        return _b64(KL, KL_B64), ["ACARS-Klartext: POS-Formen, FL/Mach/Treibstoff, UTC = Berlin, Labels, Bordsystem-Daten"]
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
        j = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "{}"))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def text_von(body):
    return body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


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


def journal_pruefen(zeilen, dienst):
    if zeilen is None:
        return "Journal %s nicht lesbar" % dienst, 0
    treffer = [z for z in zeilen if "Traceback" in z or "TRACEBACK" in z]
    if treffer:
        return "Journal %s seit Neustart: Traceback (%d)" % (dienst, len(treffer)), len(treffer)
    return "Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)), 0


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
    """START-Stand von name: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann (nur Tests) FUNKKACHEL_START_DIR."""
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    extra = os.environ.get("FUNKKACHEL_START_DIR")
    if extra:
        kand.append(os.path.join(extra, name))
    treffer = []
    for cand in kand:
        try:
            if os.path.isfile(cand):
                with open(cand, "rb") as h:
                    raw = h.read()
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
        with open(pf, "rb") as fh:
            raw = fh.read()
        got = sha256(raw)
        if (got, len(raw)) == ENDE[name]:
            continue
        if (got, len(raw)) != (h, n):
            fehl.append("%s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (name, got[:16], len(raw), h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
    if fehl:
        raise Stop("STOP Hash-Guard: " + "; ".join(fehl))
    try:
        pf = os.path.join(root, "atis_kachel.py")
        if os.path.isfile(pf):
            with open(pf, "rb") as fh:
                h = sha256(fh.read())
            if h not in ATIS_KACHEL_OK:
                ausgabe("Hinweis: atis_kachel.py hat einen anderen Stand (%s) - bleibt unveraendert, ATIS-Verschiebung arbeitet ueber die Marker" % h[:12])
    except Exception:
        pass


def berechne(root):
    neu, info, raws, stands = {}, [], {}, {}
    schon = True
    for name in DATEIEN:
        pf = os.path.join(root, name)
        with open(pf, "rb") as fh:
            raw = fh.read()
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
        h, n = stand(t2)
        if (h, n) != ENDE[name]:
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (name, h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
        compile(t2, name, "exec")
    return neu, info, raws, stands, schon


def rollback_quellen(root):
    """Fuer den schon-angewandt-Pfad: START-Bytes aus name.bak-* (Inhalt = START-Hash)."""
    raws, backups = {}, {}
    try:
        for name in DATEIEN:
            bak = [p for p in start_kopien(root, name) if os.path.basename(p).startswith(name + ".bak-")]
            if not bak:
                continue
            with open(bak[0], "rb") as fh:
                raws[name] = fh.read()
            backups[name] = bak[0]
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
    loading = None
    while True:
        for p in pfade:
            code, _b = hole(p, 8)
            d = counts[p]
            d["000" if code == "000" else ("200" if code == "200" else "anderes")] += 1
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
        teile = ["%s:%d" % (k, d[k]) for k in ("000", "200", "anderes") if d[k]]
        zeilen.append("  Boot %-24s %s" % (p, " ".join(teile) or "-"))
    return dt, loading is False, zeilen


def sdr_pruefen(seit, frist=None):
    """prepper-sdr aktiv, Journal ohne Traceback, 'funkWache aktiv:' sichtbar. -> Fehlertext oder None."""
    frist = SDR_FRIST_S if frist is None else frist
    t0 = jetzt()
    while True:
        zeilen = journal_dienst(D_SDR, seit)
        props = unit_props(D_SDR)
        if zeilen is not None and any("Traceback" in z for z in zeilen):
            return "%s: Traceback im Journal seit Neustart" % D_SDR
        if props.get("ActiveState") in ("failed", "inactive"):
            return "%s: %s" % (D_SDR, props.get("ActiveState"))
        if zeilen is not None and any("funkWache aktiv:" in z for z in zeilen) and props.get("ActiveState") == "active":
            ausgabe("  %s aktiv nach %.0f s, NRestarts %s, 'funkWache aktiv:' im Journal" % (D_SDR, jetzt() - t0, props.get("NRestarts")))
            return None
        if jetzt() - t0 > frist:
            return "%s nach %d s nicht aktiv bzw. ohne 'funkWache aktiv:' (%s)" % (D_SDR, frist, props.get("ActiveState"))
        schlaf(3)


def funktion_pruefen():
    """Nach dem Dashboard-Neustart: neue API und Kacheln da. -> (fehler, texte). Fehler -> Rollback."""
    fehler, texte = [], []
    code, body = "000", b""
    for i in range(3):
        code, body = hole("/api/flugfunk/wache", END_TIMEOUT)
        if code == "200":
            break
        schlaf(SEITE_PAUSE_S)
    j = json_von(body)
    if code != "200" or "an" not in j:
        fehler.append("/api/flugfunk/wache %s - Block funkKachel nicht aktiv" % code)
    else:
        texte.append("  /api/flugfunk/wache: Hinweis %s" % ("AN (Flugfunk-Stick liefert keine Daten)" if j.get("an") else "aus"))
    code, body = hole("/adsb", END_TIMEOUT)
    if code == "200":
        t = text_von(body)
        n = t.count('id="fw-js"')
        if n != 1:
            fehler.append("/adsb Wache-Skript %dx" % n)
        if 'id="acarsBox"' in t and "acF" not in t:
            fehler.append("/adsb ACARS-Kachel ohne neue Darstellung")
        a, c = t.find("<!--atis-->"), t.find("<!--acars-->")
        if a >= 0 and c >= 0:
            texte.append("  /adsb: ATIS %s ACARS" % ("vor" if a < c else "NACH (WARNUNG, Anzeige bleibt)"))
        else:
            texte.append("  WARNUNG /adsb: ATIS- oder ACARS-Marker fehlt (Kachel nicht geladen?)")
    for p in ("/funk", "/pi"):
        code, body = hole(p, END_TIMEOUT)
        if code == "200" and text_von(body).count('id="fw-js"') != 1:
            fehler.append("%s Wache-Skript fehlt/doppelt" % p)
    code, body = hole("/api/acars", END_TIMEOUT)
    j = json_von(body)
    if code == "200":
        if "fenster_h" not in j:
            fehler.append("/api/acars ohne neues Format (acars_kachel alt geladen?)")
        else:
            texte.append("  /api/acars: %s Fluege angezeigt, %s in 6 h" % (j.get("fluege_n"), j.get("fluege_6h")))
    code, body = hole("/api/atis", END_TIMEOUT)
    j = json_von(body)
    if code == "200":
        texte.append("  /api/atis: %s%s" % ("ATIS da" if j.get("da") else "noch keine ATIS", (" · Grund: " + str(j.get("grund"))) if j.get("grund") else ""))
    return fehler, texte


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    geheim_aus_dateien(root)
    basis_pruefen(root)
    neu, info, raws, stands, schon = berechne(root)
    for name in DATEIEN:
        h0, n0 = stands[name]
        h1, n1 = stand(neu[name])
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, h0[:16], h1[:16], h1, n0, n1))
    for z in info:
        ausgabe(z)
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und prepper-sdr + prepper-dashboard neu starten (Lage bleibt)."
                % (", ".join(n for n in DATEIEN if stands[n] != ENDE[n]) or "nichts (schon angewandt)"))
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
        geschrieben = []
        try:
            for name in DATEIEN:
                if stands[name] == ENDE[name]:
                    continue
                pf = os.path.join(root, name)
                bak = sichern(pf)
                backups[name] = bak
                ausgabe("Backup %s" % bak)
                schreibe(pf, neu[name])
                geschrieben.append(name)
                ausgabe("geschrieben %s sha256 %s bytes %d" % (name, stand(neu[name])[0], stand(neu[name])[1]))
        except Exception as exc:
            _rueckbau(root, dict((n, raws[n]) for n in geschrieben))
            raise Stop("STOP Schreiben fehlgeschlagen (%s) - zurueckgesetzt" % type(exc).__name__)
        raws = dict((n, raws[n]) for n in DATEIEN if stands[n] != ENDE[n])
    if kein:
        ausgabe("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart prepper-sdr prepper-dashboard (oder dieses Skript ohne Option)")
        return 0
    pfade = list(SEITEN) + list(APIS)
    vorher = {}
    if live:
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher = messen(pfade, 15)
        for p in pfade:
            ausgabe("  Vorher %-24s %s" % (p, vorher.get(p)))
        for d in (D_SDR, D_DASH):
            pr = unit_props(d)
            ausgabe("  Vorher %s %s NRestarts %s" % (d, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")

    def zurueck(grund):
        if raws:
            _rueckbau(root, raws)
            restart_dienst(D_SDR)
            restart_dienst(D_DASH)
        raise Stop("STOP %s - Rollback" % grund)

    seit = jetzt()
    if restart_dienst(D_SDR) != 0:
        zurueck("Neustart prepper-sdr fehlgeschlagen")
    if live:
        f = sdr_pruefen(seit)
        if f:
            ausgabe("  STOP " + f)
            zurueck(f)
    seit_d = jetzt()
    if restart_dienst(D_DASH) != 0:
        zurueck("Neustart prepper-dashboard fehlgeschlagen")
    if live:
        ausgabe("Messung Boot-Phase: bis loading=false oder %d s ..." % boot_max)
        dt, ok_load, zeilen = boot_messung(SEITEN + APIS, boot_max)
        for z in zeilen:
            ausgabe(z)
        ausgabe("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, einfo = endpruefung(pfade, vorher)
        for z in einfo:
            ausgabe(z)
        ff, ft = funktion_pruefen()
        for z in ft:
            ausgabe(z)
        fehler += ff
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
            ausgabe("  STOP Lage veraendert")
        else:
            ausgabe("  Lage /api/lage_grund %s (vorher %s): unveraendert" % (lage1[0], lage0[0]))
        zd = journal_dienst(D_DASH, seit_d)
        msg, ntb = journal_pruefen(zd, D_DASH)
        ausgabe("  " + msg)
        if ntb:
            fehler.append(msg)
        if zd is not None:
            if any("funkKachel FEHLER" in z or "acarsKlar FEHLER" in z or "acarsKachel FEHLER" in z for z in zd):
                fehler.append("Dashboard meldet funkKachel/acars FEHLER")
            elif any("funkKachel aktiv:" in z for z in zd):
                ausgabe("  'funkKachel aktiv:' im Journal")
        msg, ntb = journal_pruefen(journal_dienst(D_SDR, seit), D_SDR)
        ausgabe("  " + msg)
        if ntb:
            fehler.append(msg)
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-sdr, prepper-dashboard; sonst nichts. Laufzeit %d s" % int(jetzt() - t0))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _py(cwd, args, timeout=300):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("SDR_SYSFS_USB", None)
    try:
        r = subprocess.run([sys.executable] + args, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "Zeitueberschreitung"
    except OSError as exc:
        return 127, type(exc).__name__


_T_ACARS = r"""
import acars_kachel as a, acars_klar as k
print(k.selftest()); print(k.install(a)); a.selftest()
assert "acF" in a.KARTE and a.ANZEIGE_FLUEGE == 5 and a.ANZEIGE_S == 6 * 3600 and a.KEEP_S == 2 * 24 * 3600
print("AKOK")
"""

_T_BLOCK = r"""
import json, os, sys, tempfile, time
src = open("dashboard.py", encoding="utf-8").read()
i = src.index("# ===== funkKachel:")
k = src.index("# ===== /funkKachel =====") + len("# ===== /funkKachel =====")
blk = src[i:k]
import zusatzinfo as _zi, atis_kachel as _atk
base = tempfile.mkdtemp(prefix="fk-base-")
n0 = len(_zi.RULES.get("/adsb", []))
g = {"_zi": _zi, "_atk": _atk, "_SDR_BASE": base, "__name__": "fkblock"}
exec(compile(blk, "funkKachel", "exec"), g)
st = g["FK_STATE"]
assert st["zi_regel"] == 1 and st["atis_grund"] == 1 and st["hook"] == 0, st
assert len(_zi.RULES["/adsb"]) == n0 + 1 and _zi.regeln_ok(_zi.RULES)
assert _zi.KEY_RE.match("adsb.acf_dlh4ab") and _zi.KEY_RE.match("adsb.acf_" + "x" * 20)
d0 = _atk.status(base)
assert "grund" not in d0, d0
json.dump({"v": 1, "alarm": True, "seit": int(time.time()) - 7200, "t": int(time.time())}, open(os.path.join(base, "flugfunk_wache.json"), "w"))
d1 = _atk.status(base)
assert d1["kopf"].startswith("Noch keine ATIS") and "Flugfunk-Stick liefert keine Daten" in d1["kopf"] and d1["mehr"][0].startswith("Flugfunk-Stick liefert keine Daten seit") and d1.get("lvl") in ("", None), d1
exec(compile(blk, "funkKachel", "exec"), g)
assert len(_zi.RULES["/adsb"]) == n0 + 1, "Regel doppelt"
h = g["_fk_seite"]("/adsb", "<html><body><!--acars-->A<!--/acars--><!--atis-->T<!--/atis--></body></html>", base)
assert h.index("<!--atis-->") < h.index("<!--acars-->") and h.count('id="fw-js"') == 1
open("fw.js", "w").write(g["_FK_JS"].replace("__D__", "{}").replace("__P__", '"/adsb"'))
import acars_kachel as a
kt = a.KARTE
open("ak.js", "w").write(kt[kt.index('<script id="acars-js">') + len('<script id="acars-js">'):kt.rindex("</script>")])
print("BLOCKOK")
"""


def _modul_tests(neu, root):
    """Module in einem Temp-Ordner nur mit Pi-Dateien (neue Staende + unveraenderte Abhaengigkeiten aus dem Pi-Ordner)."""
    d = tempfile.mkdtemp(prefix="funkkachel-mod-")
    try:
        for name in DATEIEN:
            with open(os.path.join(d, name), "w", encoding="utf-8") as h:
                h.write(neu[name])
        fehlt = []
        for name in NUR_LESEN:
            q = os.path.join(root, name)
            if os.path.isfile(q):
                shutil.copy2(q, os.path.join(d, name))
            else:
                fehlt.append(name)
        _ck(not fehlt, "Pi-Dateien fehlen fuer Modultests: %s" % ", ".join(fehlt))
        ausgabe("  Modultest-Ordner: %s" % ", ".join(sorted(os.listdir(d))))
        rc, out = _py(d, ["-c", _T_ACARS], 300)
        _ck(rc == 0 and "AKOK" in out, "acars_kachel/acars_klar Selbsttest: %s" % maske(out[-400:]))
        for arg, merk in (("fw-selftest", "funkWache ok"), ("ff1-selftest", "selftest ff1 ok"), ("ff5-selftest", "selftest ff5 ok"),
                          ("atis2-selftest", "atis2 ok"), (None, "flugfunk ok")):
            rc, out = _py(d, ["flugfunk.py"] + ([arg] if arg else []), 600)
            _ck(rc == 0 and merk in out, "flugfunk %s: %s" % (arg or "selftest", maske(out[-400:])))
            ausgabe("  flugfunk %-15s %s" % (arg or "selftest", "ok" if rc == 0 and merk in out else "FEHLER"))
        if all(os.path.isfile(os.path.join(d, n)) for n in ("zusatzinfo.py", "atis_kachel.py", "eddn_atis.py")):
            rc, out = _py(d, ["-c", _T_BLOCK], 300)
            _ck(rc == 0 and "BLOCKOK" in out, "Dashboard-Block funkKachel: %s" % maske(out[-400:]))
            ausgabe("  Dashboard-Block funkKachel %s" % ("ok" if rc == 0 and "BLOCKOK" in out else "FEHLER"))
            nd = shutil.which("node")
            if nd and rc == 0:
                for js in ("fw.js", "ak.js"):
                    r = subprocess.run([nd, "--check", os.path.join(d, js)], capture_output=True, text=True, timeout=60)
                    _ck(r.returncode == 0, "JS %s: %s" % (js, (r.stderr or "")[:200]))
                ausgabe("  JS-Syntax (node --check) geprueft")
            elif not nd:
                ausgabe("  Hinweis: node fehlt - JS-Syntax nicht geprueft (kein Kriterium)")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _neue_seite(p, mode):
    if p == "/adsb":
        fw = "" if mode == "nofw" else '<script id="fw-js">x</script>'
        return ('<html><body><!--atis--><div id="atisBox"></div><!--/atis--><!--acars--><div id="acarsBox"></div>'
                '<script id="acars-js">acF</script><!--/acars-->' + fw + '</body></html>').encode("utf-8")
    if p in ("/funk", "/pi"):
        return b'<html><body>x<script id="fw-js">x</script></body></html>'
    return b"<html><body>neu</body></html>"


def _fake_live(tmp, mode="200", dry=False, kein=False):
    """Live-Pfad mit Fake-RUN/HOLE, stumm. mode: 200 | 500 | wache404 | sdrtb | lage | nofw."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"n": {D_SDR: 0, D_DASH: 0}, "pid": {D_SDR: 10, D_DASH: 20}, "out": ""}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        args = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        name = os.path.basename(args[0])
        if name == "systemctl" and args[1] == "show":
            d = args[2]
            return 0, "MainPID=%s\nActiveEnterTimestamp=T%s\nActiveState=active\nSubState=running\nNRestarts=0\n" % (state["pid"][d], state["pid"][d])
        if name == "systemctl" and args[1] == "restart":
            state["n"][args[2]] += 1
            state["pid"][args[2]] += 1
            return 0, ""
        if name == "journalctl":
            d = args[args.index("-u") + 1]
            if d == D_SDR:
                tb = "Traceback (most recent call last):\n" if mode == "sdrtb" and state["n"][D_SDR] == 1 else ""
                return 0, tb + "flugfunk: funkWache aktiv: >10 min ohne Daten\n"
            return 0, "funkKachel aktiv: ok\n"
        if name == "pgrep":
            return 0, "1\n"
        return 127, ""

    def fake_hole(p, timeout=8):
        neu = state["n"][D_DASH] >= 1
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/api/lage_grund":
            lg = "gelb" if (mode == "lage" and neu) else "ruhig"
            return "200", json.dumps({"lage": lg, "jetzt": {"text": "ok"}}).encode("utf-8")
        if p == "/api/flugfunk/wache":
            if not neu or mode == "wache404":
                return "404", b"nf"
            return "200", b'{"an": true, "text": "Flugfunk-Stick liefert keine Daten seit 06.12. 19:06", "kurz": "x"}'
        if p == "/api/acars":
            return "200", (b'{"fenster_h": 6, "fluege_n": 5, "fluege_6h": 9}' if neu else b'{"fluege_n": 9}')
        if p == "/api/atis":
            return "200", (b'{"da": false, "grund": "Flugfunk-Stick liefert keine Daten"}' if neu else b'{"da": false}')
        if p in SEITEN:
            if mode == "500" and neu and p in ("/", "/adsb"):
                return "500", b"err"
            return "200", (_neue_seite(p, mode) if neu else b"<html><body>alt</body></html>")
        return "200", b"{}"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN, HOLE, SCHLAF = fake_run, fake_hole, (lambda s: None)
        import io
        import contextlib
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, dry, kein, True, boot_max=1)
        finally:
            state["out"] = buf.getvalue()
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def _alle_stand(tmp, soll):
    for name in DATEIEN:
        with open(os.path.join(tmp, name), "rb") as h:
            raw = h.read()
        if (sha256(raw), len(raw)) != soll[name]:
            return False
    return True


def _restarts(calls):
    return [c[-1] for c in calls if "restart" in c]


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    geheim_aus_dateien(root)
    tmp = tempfile.mkdtemp(prefix="apply-funkkachel-")
    try:
        quellen = {}
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            _ck(bool(treffer), "keine START-Kopie von %s gefunden" % name)
            if treffer:
                quellen[name] = treffer[0]
                ausgabe("  START %s aus %s" % (name, os.path.basename(treffer[0])))
        if len(quellen) == len(DATEIEN):
            for name in DATEIEN:
                shutil.copy2(quellen[name], os.path.join(tmp, name))
            _ck(sorted(os.listdir(tmp)) == sorted(DATEIEN), "Temp-Ordner nur mit Pi-Dateien")
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon, "nicht schon angewandt auf START")
            for name in DATEIEN:
                h, n = stand(neu[name])
                _ck((h, n) == ENDE[name], "%s ENDE %s/%d" % (name, h[:16], n))
            # nur die Bloecke kommen dazu
            roh = neu[DASH].replace(FK_BLOCK + "\n", "", 1)
            _ck(stand(roh) == START[DASH], "dashboard ohne funkKachel-Block genau START")
            roh = neu[FF].replace("\n\n" + FW_BLOCK + FF_MAIN, "", 1).replace(FF_NEU_ASSERT, FF_ALT_ASSERT, 1)
            _ck(stand(roh) == START[FF], "flugfunk ohne Wache genau START")
            for name in (DASH, FF):
                _ck(patch_text(name, neu[name])[0] == neu[name], "%s idempotent" % name)
            _modul_tests(neu, root)
            # Guards
            try:
                basis_pruefen(tmp)
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            with open(os.path.join(tmp, AK), "a") as h:
                h.write("#x\n")
            try:
                basis_pruefen(tmp)
                _ck(False, "Guard sollte fremden Stand ablehnen")
            except Stop as e:
                _ck("Hash-Guard" in str(e), "Guard-Text")
            shutil.copy2(quellen[AK], os.path.join(tmp, AK))

            def frisch():
                for x in os.listdir(tmp):
                    os.remove(os.path.join(tmp, x))
                for nm in DATEIEN:
                    shutil.copy2(quellen[nm], os.path.join(tmp, nm))

            # dry-run: nichts geschrieben, kein Neustart
            rc, calls, st, err = _fake_live(tmp, dry=True)
            _ck(rc == 0 and _alle_stand(tmp, START) and not _restarts(calls) and len(os.listdir(tmp)) == len(DATEIEN), "dry-run aendert nichts")
            # --kein-neustart: geschrieben, kein Neustart
            rc, calls, st, err = _fake_live(tmp, kein=True)
            _ck(rc == 0 and _alle_stand(tmp, ENDE) and not _restarts(calls), "kein-neustart: geschrieben ohne Neustart")
            frisch()
            # Live 1: erster Lauf
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and err is None, "Live erster Lauf rc=%s err=%s out=%s" % (rc, err, st["out"][-300:]))
            _ck(_alle_stand(tmp, ENDE), "Live: alle vier Dateien ENDE")
            _ck(_restarts(calls) == [D_SDR, D_DASH], "Live: Neustart prepper-sdr, dann prepper-dashboard: %s" % _restarts(calls))
            _ck(all(any(x.startswith(n + ".bak-funkkachel-") for x in os.listdir(tmp)) for n in DATEIEN), "Live: Backups je Datei")
            _ck("funkWache aktiv" in st["out"] and "ATIS vor ACARS" in st["out"] and "Lage /api/lage_grund 200" in st["out"], "Live Ausgabe: %s" % st["out"][-400:])
            # Live 2: Wiederholung -> Backup als Rollback-Quelle
            rc, calls, st, err = _fake_live(tmp, "200")
            _ck(rc == 0 and _alle_stand(tmp, ENDE), "Wiederholung ok")
            rb, bk = rollback_quellen(tmp)
            _ck(len(bk) == len(DATEIEN) and all(stand(rb[n]) == START[n] for n in DATEIEN), "schon-angewandt: Rollback-Quelle START")
            # Live 3: schon ENDE, 5xx -> Rollback auf START
            rc, calls, st, err = _fake_live(tmp, "500")
            _ck(rc == 2 and "Rollback" in str(err) and _alle_stand(tmp, START), "5xx nach Wiederholung -> Rollback START: %s" % err)
            _ck(_restarts(calls) == [D_SDR, D_DASH, D_SDR, D_DASH], "Rollback startet beide Dienste neu: %s" % _restarts(calls))
            # Live 4..7: Fehlerbilder beim ersten Lauf
            for mode, merk in (("wache404", "funkKachel nicht aktiv"), ("sdrtb", "Traceback"), ("lage", "Lage veraendert"), ("nofw", "Wache-Skript")):
                frisch()
                rc, calls, st, err = _fake_live(tmp, mode)
                _ck(rc == 2 and "Rollback" in str(err) and merk in str(err), "%s -> Rollback: %s" % (mode, err))
                _ck(_alle_stand(tmp, START), "%s: START wiederhergestellt" % mode)
                if mode == "sdrtb":
                    _ck(_restarts(calls) == [D_SDR, D_SDR, D_DASH], "sdrtb: Dashboard erst beim Rollback: %s" % _restarts(calls))
            # Helfer
            f = os.path.join(tmp, "t.txt")
            with open(f, "w") as h:
                h.write("a")
            b1 = sichern(f)
            _ck(os.path.isfile(b1) and ".bak-funkkachel-" in b1, "Backup-Name")
            schreibe(f, "b")
            with open(f) as h:
                _ck(h.read() == "b", "atomar schreiben")
            bak_root = tempfile.mkdtemp(prefix="funkkachel-bak-")
            try:
                with open(os.path.join(bak_root, AK), "w") as h:
                    h.write("anderer Stand")
                shutil.copy2(quellen[AK], os.path.join(bak_root, AK + ".bak-irgendwas-20261205-000000"))
                _ck(any(x.endswith(".bak-irgendwas-20261205-000000") for x in start_kopien(bak_root, AK)), "START aus beliebigem bak-Namen")
            finally:
                shutil.rmtree(bak_root, ignore_errors=True)
            _ck(maske("x 90000003 y") == "x 90000003 y" or "90000003" in GEHEIM, "Maske")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", maske(f))
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("FUNKKACHEL_NOVENV") or os.environ.get("FUNKKACHEL_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["FUNKKACHEL_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-funkkachel.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2
    except Exception as exc:
        print(maske("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc)))
        return 3


if __name__ == "__main__":
    sys.exit(main())
