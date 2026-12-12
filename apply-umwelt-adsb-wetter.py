#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-umwelt-adsb-wetter: neue Kachel 'ADS-B Wetter · Prognose (3–12 h)' auf /umwelt (Frank 12.12.2026, Prognose im Vordergrund).

adsb_erweitert.py  adsbpro-3: haengt sich zur Laufzeit an /umwelt (after_request, direkt vor zusatzinfo) und setzt die Kachel genau 1x
                   direkt unter 'Wetter Kalchreuth (90562)' (vor 'DWD WBI'). Grosser Prognose-Status + Prognosetext (aus /api/acars),
                   darunter klappbar 4 Zeilen Nullgrad / Luftdruck / Hoehenwind / Warnlage (aus /api/adsb/pro) + Fusszeile.
                   Zusatzinfo-Regel umwelt.adsbwetter nur im Speicher (▾, 'Details: alle ein / alle aus', Zustand gespeichert).
dashboard.py, acars_wetter.py, lage_pages.py, zusatzinfo.py, /home/fmg/fullcheck.sh: UNVERAENDERT (100/100 bleibt).
Lage, Alarme, Mesh: unveraendert (reine Anzeige). Guard: adsb_erweitert.py START (adsbpro-2) oder ENDE (START auch in *.bak-*).
Backup *.bak-umwelt-adsb-wetter-<zeit> (Besitzer + Rechte wie Original), atomar, Auto-Rollback. Neustart NUR prepper-dashboard.
Optionen: --selftest  --dry-run  --kein-neustart  --basis DIR
"""
from __future__ import annotations

import argparse
import base64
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
import time
import urllib.error
import urllib.request
import zlib

KENNUNG = "umwelt-adsb-wetter"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("UAW_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("UAW_BOOT_MAX") or 240)
MOD, AW, DASH = "adsb_erweitert.py", "acars_wetter.py", "dashboard.py"
DATEIEN = (MOD,)
START = {MOD: ('1ceca1064ad9b4f7a40ca9ddf7be3896e81ee6890d5e8a41d5dd85fa14882c7a', 46674)}
ENDE = {MOD: ('68efec6b8109154fc84c931e321104ade55f6fd326b7aff338001968c4cf5e92', 60952)}
DASH_SOLL = ('d33bd6279cd84971847368ffa800006c050faff8740612b408cadf1c58e2fceb', 1584680)
DASH_MARKER = ("# ===== adsbPro:", "import zusatzinfo as _zi")
FEST = {'dashboard.py': ('d33bd6279cd84971847368ffa800006c050faff8740612b408cadf1c58e2fceb', 1584680), 'acars_wetter.py': ('66b0916837f00f9c333fa3727fecec9e68262960f5083117ab80258fb181d5f8', 93137), 'lage_pages.py': ('310ea77a4ee396a47db609e401ceb02c75c4713aea30a0df0115f94906ae9785', 232441), 'zusatzinfo.py': ('9a61d80e62f479fd4728d26b80f43e82ce782972bad474f69935d0f871189d08', 48774)}   # nur lesen: muessen vorher und nachher gleich sein (Soll-Hash = Info)
NEU_B64 = {MOD: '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'}
INTEG = '# Integration /umwelt (Temp-Verzeichnis): Flask-App + echtes zusatzinfo.py + neues adsb_erweitert.py, keine Netzwerkzugriffe\nimport os, sys, re, json, tempfile\nsys.path.insert(0, os.getcwd())\ntry:\n    import flask\nexcept Exception:\n    print("INTEG OK (ohne Flask: nur Modul-Selbsttest)")\n    sys.exit(0)\nimport adsb_erweitert as m\nzi = None\nif os.path.isfile("zusatzinfo.py"):\n    import zusatzinfo as zi\n    zi.init(tempfile.mkdtemp(prefix="zi-integ-"))\napp = flask.Flask("integ")\nSEITE = (\'<html><head><title>x</title></head><body><div class="grid" id="umwGrid">\\n  <div class="card full">\\n    <div class="title">⚠️ DWD Warnungen</div>\\n    <div class="big">Stufe 0</div>\\n  </div>\\n\'\n         \'  <div class="card full">\\n    <div class="title">🌤 Wetter Kalchreuth (90562)</div>\\n    <div class="big">☁️ 2.5 °C</div>\\n    <div class="small">Sonne heute 1 h</div>\\n\'\n         \'    <div style="display:grid"><div>Sa</div></div>\\n    <div class="umw-ft">Open-Meteo</div>\\n    <div class="umw-sub"><button type="button">x</button><div class="umw-ml">A</div></div>\\n  </div>\\n\'\n         \'  <div class="card umw-wide full">\\n    <div class="title">🔥 DWD WBI · Waldbrand</div>\\n    <div class="small">Keine WBI-Daten</div>\\n  </div>\\n</div></body></html>\')\n\n\n@app.route("/umwelt")\ndef umwelt():\n    return SEITE\n\n\n@app.route("/adsb")\ndef adsb():\n    return "<html><body><div class=\'card\'><div class=\'title\'>A</div></div></body></html>"\n\n\nif zi is not None:\n    def _zi_after(resp):\n        return zi.nach_antwort(resp, flask.request.path)\n    app.after_request(_zi_after)\n    app.after_request_funcs[None].remove(_zi_after)\n    app.after_request_funcs[None].insert(0, _zi_after)\n_zi = zi\n\n\ndef boden():\n    return None\n\n\nr1 = m.install("http://127.0.0.1:9/aircraft.json", tempfile.mkdtemp(), boden, None, start_faden=False)\nr2 = m.install("http://127.0.0.1:9/aircraft.json", tempfile.mkdtemp(), boden, None, start_faden=False)\nassert "/umwelt ja (Zusatzinfo %s)" % ("ja" if zi else "nein") in r1 and r1 == r2, (r1, r2)\nassert sum(1 for f in app.after_request_funcs[None] if f.__name__ == "_apx_umw_after") == 1, "Haken genau 1x"\nc = app.test_client()\nh = c.get("/umwelt").get_data(as_text=True)\nh2 = c.get("/umwelt").get_data(as_text=True)\nassert h == h2, "jede Seite gleich"\nassert h.count(\'id="adsbUmWetter"\') == 1 and h.count("<!-- adsbUmweltWetter -->") == 1 and h.count(\'id="adsbUmJs"\') == 1, "Kachel genau 1x"\ni_w, i_k, i_b = h.index("Wetter Kalchreuth"), h.index(\'id="adsbUmWetter"\'), h.index("DWD WBI")\nassert i_w < i_k < i_b, "Position"\nzw = h[h.index("umw-ml", i_w):h.rfind("<div", 0, i_k)]\nassert zw.count(\'class="card\') == 0, "nichts zwischen Wetter und neuer Kachel"\nk = h[i_k:h.rfind(\'<div\', 0, h.rfind(\'class="card\', 0, i_b))]\nassert k.count(\'class="card\') == 0 and k.count(\'class="title"\') == 1, "kein Kachel-in-Kachel"\nif zi is not None:\n    assert h.count(\'<div data-zi="umwelt.adsbwetter" class="card full" id="adsbUmWetter">\') == 1 and \'data-zi="umwelt.wetter"\' in h and \'data-zi="umwelt.wbi"\' in h, "Zusatzinfo markiert"\n    css = h[h.index(\'<style id="zi-css">\'):h.index("</style>", h.index(\'<style id="zi-css">\'))]\n    assert \'[data-zi="umwelt.adsbwetter"]:not([data-zo]) :is(#adsbUmBasis,#adsbUmGrid,.umw-ft)\' in css, "Zusatzinfo-CSS klappt Raster + Fuss"\n    assert "adsbUmHero" not in css.split("umwelt.adsbwetter")[1].split("}")[0] and "adsbUmText" not in css, "Prognose bleibt sichtbar"\n    d = json.loads(re.search(r\'id="zi-data">(.*?)<\', h).group(1))\n    assert d["q"]["umwelt.adsbwetter"]["s"] == [\'#adsbUmHero[data-g="1"]\'], d["q"].get("umwelt.adsbwetter")\n    assert zi._S.setzen("/umwelt", "umwelt.adsbwetter", True)[0] == 200 and zi._S.lesen("/umwelt")[0].get("umwelt.adsbwetter") == 1, "Zustand speicherbar"\n    assert zi._S.setzen("/umwelt", None, False)[0] == 200 and zi._S.lesen("/umwelt")[0].get("umwelt.adsbwetter") == 0, "alle aus"\n    assert zi.regeln_ok(zi.RULES) and [r["k"] for r in zi.RULES["/umwelt"]].count("umwelt.adsbwetter") == 1\n    assert zi.selbsttest(), "zusatzinfo-Selbsttest weiter ok"\na = c.get("/adsb").get_data(as_text=True)\nassert "adsbUm" not in a, "/adsb unberuehrt"\nprint("INTEG OK | Kachel 1x zwischen Wetter Kalchreuth und DWD WBI | Zusatzinfo %s | %s" % ("markiert, Raster+Fuss klappbar" if zi else "nicht vorhanden", r1))\n'
SEITEN = ["/", "/umwelt", "/adsb", "/funk", "/pi"]
APIS = ["/api/adsb/pro", "/api/acars", "/api/zusatzinfo/status", "/api/lage_grund"]

HOLE = None
RUN = None
SCHLAF = None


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
        from datetime import datetime
        return datetime.fromtimestamp(time.time(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    if not p or not os.path.isfile(p):
        return None
    with open(p, "rb") as h:
        return h.read()


def neu_daten(n):
    raw = zlib.decompress(base64.b64decode(NEU_B64[n]))
    if stand(raw) != ENDE[n]:
        raise Stop("STOP eingebettete Datei %s beschaedigt" % n)
    return raw


def start_kopien(datei, n):
    """START-Stand: Datei selbst, dann <datei>.bak-* (neueste zuerst)."""
    kand = [datei]
    try:
        d, b = os.path.dirname(datei) or ".", os.path.basename(datei) + ".bak-"
        kand += [os.path.join(d, f) for f in sorted((x for x in os.listdir(d) if x.startswith(b)), reverse=True)]
    except Exception:
        pass
    out = []
    for c in kand:
        try:
            raw = lesen(c)
            if raw is not None and stand(raw) == START[n]:
                out.append(c)
        except Exception:
            pass
    return out


def berechne(root):
    """-> Plan {name: (pfad, alt_raw, neu_raw, schon)}. Prueft dashboard.py nur lesend (Bloecke adsbPro + acarsWetter noetig)."""
    d = lesen(os.path.join(root, DASH))
    if d is None:
        raise Stop("STOP %s fehlt in %s. Nichts geschrieben." % (DASH, root))
    for m in DASH_MARKER:
        if m.encode() not in d:
            raise Stop("STOP %s ohne Block %r (apply-adsb-pro bzw. zusatzinfo fehlt). Nichts geschrieben." % (DASH, m.strip("# =:")))
    plan = {}
    for n in DATEIEN:
        p = os.path.join(root, n)
        raw = lesen(p)
        if raw is None:
            raise Stop("STOP Hash-Guard: %s fehlt. Nichts geschrieben." % p)
        got = stand(raw)
        neu = neu_daten(n)
        if got == ENDE[n]:
            plan[n] = (p, raw, neu, True)
            continue
        if got != START[n]:
            raise Stop("STOP Hash-Guard: %s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d). Nichts geschrieben." % (
                n, got[0][:16], got[1], START[n][0][:16], START[n][1], ENDE[n][0][:16], ENDE[n][1]))
        compile(neu.decode("utf-8"), n, "exec")
        plan[n] = (p, raw, neu, False)
    return plan, stand(d) == DASH_SOLL


def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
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


def endpruefung(vorher):
    fehler, info, bodies = [], [], {}
    for p in SEITEN + APIS:
        codes, ok, saw5, body = [], False, False, b""
        for _i in range(3):
            code, body = hole(p, 30)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if ok:
            bodies[p] = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif not ok and (vorher.get(p) == "200" or p in ("/adsb", "/umwelt", "/api/adsb/pro") or vorher.get(p) is None):
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    h = bodies.get("/adsb") or ""
    if h:
        box = h.count('id="adsbProBox"')
        if box != 1:
            fehler.append("/adsb: Kachel Hoehenprofil %dx statt 1x" % box)
        info.append("  /adsb: Kachel Hoehenprofil & Luftraum %s" % ("vorhanden" if box == 1 else "FEHLT"))
    if bodies.get("/umwelt"):
        f2, i2 = umwelt_pruefen(bodies["/umwelt"])
        fehler += f2
        info += i2
    if bodies.get("/api/acars") is not None:
        ja = json_von(bodies["/api/acars"].encode("utf-8"))
        pg = ((ja.get("wetter") or {}).get("prognose") or {}) if isinstance(ja.get("wetter"), dict) else {}
        info.append("  /api/acars: Prognose %s" % ((pg.get("regel") or "-") + " · " + (pg.get("t") or "noch keine")[:110]))
    if bodies.get("/api/adsb/pro") is not None:
        j = json_von(bodies["/api/adsb/pro"].encode("utf-8"))
        if not j.get("ok"):
            fehler.append("/api/adsb/pro ok fehlt")
        elif j.get("v") != "adsbpro-3":
            fehler.append("/api/adsb/pro Version %s statt adsbpro-3 (alter Code?)" % j.get("v"))
        info.append("  /api/adsb/pro: ok %s, %s, Feeder %s, %s EHS-Werte, Nullgradgrenze %s" % (
            j.get("ok"), j.get("v"), "online" if j.get("online") else "noch nicht/offline", j.get("n_obs"), (j.get("nullgrad") or {}).get("text", "-")))
    return fehler, info


def fest_stand(root):
    out = {}
    for n in FEST:
        raw = lesen(os.path.join(root, n))
        out[n] = stand(raw) if raw is not None else None
    return out


def umwelt_pruefen(h):
    """-> (fehler, info) fuer die /umwelt-Seite nach dem Neustart."""
    fehler, info = [], []
    n = h.count('id="adsbUmWetter"')
    if n != 1:
        fehler.append("/umwelt: Kachel ADS-B Wetter %dx statt 1x" % n)
        return fehler, ["  /umwelt: Kachel ADS-B Wetter FEHLT" if n == 0 else "  /umwelt: Kachel %dx" % n]
    k = h.index('id="adsbUmWetter"')
    mw = re.search(r'class="title[^"]*"[^>]*>[^<]*Wetter Kalchreuth', h)
    mb = re.search(r'class="title[^"]*"[^>]*>[^<]*DWD WBI', h)
    w = mw.start() if mw else -1
    b = mb.start() if mb else -1
    if w < 0 or not (w < k) or (0 <= b < k):
        fehler.append("/umwelt: Kachel nicht direkt unter Wetter Kalchreuth")
    zw = h[w:h.rfind("<div", 0, k)] if w >= 0 else ""
    if w >= 0 and len(re.findall(r'class="(?:card|sdrn-card|pp-card)\b', zw)) > 0:
        fehler.append("/umwelt: zwischen Wetter Kalchreuth und neuer Kachel liegt eine andere Kachel")
    zi_an = 'id="zi-css"' in h
    tag = '<div data-zi="umwelt.adsbwetter"' in h
    if zi_an and not tag:
        fehler.append("/umwelt: Zusatzinfo aktiv, aber Kachel nicht markiert")
    info.append("  /umwelt: Kachel ADS-B Wetter 1x, %s, Zusatzinfo %s" % (
        "direkt unter Wetter Kalchreuth" + (" vor DWD WBI" if b > k else "") if not fehler else "Position FALSCH",
        "markiert (▾, alle ein/aus)" if tag else ("aus" if not zi_an else "FEHLT")))
    return fehler, info


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = time.time()
    plan, dash_ok = berechne(root)
    fest0 = fest_stand(root)
    for n in FEST:
        f = fest0.get(n)
        ausgabe("%-20s unveraendert (%s)" % (n, "fehlt" if f is None else ("Soll %s..." % FEST[n][0][:8] if f == FEST[n] else "sha %s, nur Info" % f[0][:16])))
    for n in DATEIEN:
        p, alt, neu, schon = plan[n]
        ausgabe("%-20s %s/%d -> %s/%d%s" % (n, stand(alt)[0][:16], stand(alt)[1], stand(neu)[0][:16], stand(neu)[1], " (schon)" if schon else ""))
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (
            ", ".join(n for n in DATEIEN if not plan[n][3]) or "nichts (schon angewandt)", D_DASH))
        return 0
    rueck = {}
    for n in DATEIEN:
        if plan[n][3]:
            b = [x for x in start_kopien(plan[n][0], n) if ".bak-" in os.path.basename(x)]
            rueck[n] = lesen(b[0]) if b else None
        else:
            rueck[n] = plan[n][1]

    def zurueck_dateien():
        for n in DATEIEN:
            if rueck.get(n) is not None and stand(rueck[n]) == START[n] and stand(lesen(plan[n][0]) or b"") != START[n]:
                try:
                    schreibe(plan[n][0], rueck[n])
                    ausgabe("Rollback %s sha16 %s" % (n, START[n][0][:16]))
                except Exception as exc:
                    ausgabe("Rollback %s fehlgeschlagen: %s" % (n, type(exc).__name__))

    try:
        for n in DATEIEN:
            p, alt, neu, schon = plan[n]
            if schon:
                continue
            ausgabe("Backup %s" % sichern(p))
            schreibe(p, neu)
            if stand(lesen(p)) != ENDE[n]:
                raise OSError("Stand nach Schreiben falsch: %s" % n)
            ausgabe("geschrieben %s sha256 %s bytes %d" % (n, ENDE[n][0], ENDE[n][1]))
    except Exception as exc:
        zurueck_dateien()
        raise Stop("STOP Schreiben fehlgeschlagen (%s: %s) - zurueckgesetzt" % (type(exc).__name__, exc))
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart %s" % D_DASH)
        return 0
    vorher, lage0 = {}, ("000", "{}")
    if live:
        ausgabe("Vorher:")
        for p in SEITEN + APIS:
            vorher[p] = hole(p, 15)[0]
            ausgabe("  Vorher %-24s %s" % (p, vorher[p]))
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
    if live:
        ausgabe("Warte auf loading=false (max %d s) ..." % boot_max)
        dt, ok_load = warten_loading(boot_max)
        ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, info = endpruefung(vorher)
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
            ax = [z for z in zj if z.startswith("adsbPro aktiv")]
            fe = [z for z in zj if z.startswith(("adsbPro FEHLER", "adsbUmwelt html"))]
            ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zj), "Traceback (%d)" % len(tb) if tb else "kein Traceback"))
            ausgabe("  %s" % (ax[-1][:200] if ax else "adsbPro-Zeile fehlt"))
            for z in fe[-2:]:
                ausgabe("  " + z[:160])
            if tb:
                fehler.append("Traceback im Journal %s" % D_DASH)
            if fe or not ax:
                fehler.append("adsbPro nicht aktiv / Fehler")
            elif "/umwelt ok" not in ax[-1] or "/umwelt ja" not in ax[-1]:
                fehler.append("Selbsttest adsbPro bzw. /umwelt-Anbindung nicht ok")
        s = unit_snap()
        if s.get("ActiveState") and s.get("ActiveState") != "active":
            fehler.append("%s nicht active (%s)" % (D_DASH, s.get("ActiveState")))
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    if fest_stand(root) != fest0:
        ausgabe("  HINWEIS: eine der festen Dateien hat sich waehrenddessen geaendert (nicht durch dieses Skript)")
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


def _fake_live(tmp, mode="200", dry=False, kein=False):
    global RUN, HOLE, SCHLAF
    calls = []
    st = {"n": 0, "pid": 20}

    def neu():
        return st["n"] >= 1 and all(stand(lesen(os.path.join(tmp, n)) or b"") == ENDE[n] for n in DATEIEN)

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        a = list(cmd[1:]) if os.path.basename(cmd[0]) == "sudo" else list(cmd)
        if a[0] == "systemctl" and a[1] == "show":
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=active\nSubState=running\nNRestarts=0\n" % (st["pid"], st["pid"])
        if a[0] == "systemctl" and a[1] == "restart":
            st["n"] += 1
            st["pid"] += 1
            return 0, ""
        if a[0] == "journalctl":
            ok = "acarsWetter aktiv: acarsWetter ok (acarswetter-3: x)\nadsbPro aktiv: adsbPro selbsttest ok (44 Regeln, /umwelt ok); Regeln 44, Feed acars_wetter ja, Abruf alle 10 s, /umwelt ja (Zusatzinfo ja)\n"
            if st["n"] == 1 and mode == "tb":
                return 0, "Traceback (most recent call last):\n" + ok
            if st["n"] == 1 and mode == "fehler":
                return 0, "adsbPro FEHLER: AssertionError: x\n"
            return 0, ok if neu() else "alt\n"
        return 127, ""

    def fake_hole(p, timeout=8):
        n = neu()
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/api/lage_grund":
            return "200", json.dumps({"lage": "gelb" if (mode == "lage" and n) else "ruhig", "jetzt": {"text": "ok"}}).encode()
        if mode == "500" and n and p == "/adsb":
            return "500", b"err"
        if p == "/api/adsb/pro":
            if mode == "apifalse" and n:
                return "200", b'{"ok": false}'
            return "200", json.dumps({"ok": True, "v": "adsbpro-3" if n else "adsbpro-2", "online": True, "n_obs": 40, "nullgrad": {"text": "ca. 1.650 m"}}).encode()
        if p == "/adsb":
            return "200", b'<div class="card" id="adsbProBox"></div>'
        if p == "/umwelt":
            w = '<div data-zi="umwelt.wetter" class="card full"><div class="title">Wetter Kalchreuth (90562)</div></div>'
            k = '<div data-zi="umwelt.adsbwetter" class="card full" id="adsbUmWetter"><div class="title">ADS-B</div></div>'
            b = '<div data-zi="umwelt.wbi" class="card full"><div class="title">DWD WBI</div></div>'
            if not n or mode == "umwelt0":
                k = ""
            if n and mode == "umweltpos":
                return "200", ('<style id="zi-css"></style>' + w + b + k).encode()
            return "200", ('<style id="zi-css"></style>' + w + k + b).encode()
        if p == "/api/acars":
            return "200", b'{"ok": true, "wetter": {"prognose": {"regel": "ruhig", "t": "Ruhig."}}}'
        return "200", b"{}"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN, HOLE, SCHLAF = fake_run, fake_hole, (lambda s: None)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, dry, kein, True, boot_max=1)
            return rc, calls, None, buf.getvalue()
        except Stop as exc:
            return 2, calls, exc, buf.getvalue()
    finally:
        RUN, HOLE, SCHLAF = prev


def _eigene(root):
    """Nur was dieses Skript anfassen koennte: adsb_erweitert.py, eigene Backups/Tmp-Dateien, feste Dateien (Hash).
    Fremde Live-Dateien (lagezentrum.db-wal, adsb_history.json, zusatzinfo.json ...) zaehlen bewusst nicht."""
    out = {}
    try:
        namen = os.listdir(root)
    except OSError:
        return out
    for p in namen:
        eigen = p == MOD or p in FEST or p.startswith(MOD + ".bak-" + KENNUNG + "-") or p.endswith(".%s-tmp" % KENNUNG) \
            or (p.startswith(MOD) and (p.endswith(".tmp") or "-tmp" in p))
        f = os.path.join(root, p)
        if eigen and os.path.isfile(f):
            try:
                st = os.stat(f)
                out[p] = (st.st_mtime_ns, st.st_size, stand(lesen(f) or b"")[0] if (p == MOD or p in FEST) else "")
            except OSError:
                out[p] = None
    return out


def _restarts(calls):
    return [c[-1] for c in calls if "restart" in c]


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    tmp = tempfile.mkdtemp(prefix="apply-uaw-")
    ziel = os.path.join(tmp, "basis")
    try:
        q = {n: start_kopien(os.path.join(root, n), n) for n in DATEIEN}
        for n in DATEIEN:
            _ck(bool(q[n]), "keine START-Kopie %s (Datei oder *.bak-*) in %s" % (n, root))
        dash = os.path.join(root, DASH)
        _ck(os.path.isfile(dash), "%s fehlt" % dash)
        if not all(q.values()) or not os.path.isfile(dash):
            raise Stop("kein START")
        ausgabe("  START: %s (uid %s)" % (os.path.basename(q[MOD][0]), os.geteuid() if hasattr(os, "geteuid") else "?"))
        vor = _eigene(root)

        def frisch():
            shutil.rmtree(ziel, ignore_errors=True)
            os.makedirs(ziel)
            for n in DATEIEN:
                shutil.copy2(q[n][0], os.path.join(ziel, n))
            with open(os.path.join(ziel, DASH), "w") as h:
                h.write("# ===== adsbPro: x\n    import zusatzinfo as _zi\n")
            for n in FEST:
                if n != DASH and os.path.isfile(os.path.join(root, n)):
                    shutil.copy2(os.path.join(root, n), os.path.join(ziel, n))

        def ist(n, s):
            raw = lesen(os.path.join(ziel, n))
            return raw is not None and stand(raw) == s

        frisch()
        plan, _d = berechne(ziel)
        _ck(all(stand(plan[n][2]) == ENDE[n] and not plan[n][3] for n in DATEIEN), "Plan START -> ENDE")
        # Modul-Selbsttests + Integration (eigener Prozess, Temp-Verzeichnis, kein Bytecode, nichts in der Basis)
        md = os.path.join(tmp, "mod")
        os.makedirs(md)
        for n in DATEIEN:
            with open(os.path.join(md, n), "wb") as h:
                h.write(plan[n][2])
        for n in ("adsb_sonder_offline.json", "zusatzinfo.py"):
            if os.path.isfile(os.path.join(root, n)):
                shutil.copy2(os.path.join(root, n), os.path.join(md, n))
        with open(os.path.join(md, "integ_test.py"), "w", encoding="utf-8") as h:
            h.write(INTEG)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for datei, merk, label in ((MOD, "adsbPro selbsttest ok (", "adsb_erweitert.selftest"), ("integ_test.py", "INTEG OK", "Integration /umwelt")):
            r = subprocess.run([sys.executable, "-W", "error", datei], cwd=md, capture_output=True, text=True, timeout=300, env=env)
            out = (r.stdout or "") + (r.stderr or "")
            _ck(r.returncode == 0 and merk in out, "%s: %s" % (label, out[-600:]))
            z = [x for x in out.strip().splitlines() if merk in x] or out.strip().splitlines()[-1:] or ["-"]
            ausgabe("  %s: %s" % (label, z[-1][:600]))
        # Guards
        frisch()
        with open(os.path.join(ziel, MOD), "ab") as h:
            h.write(b"#x\n")
        try:
            berechne(ziel)
            _ck(False, "Guard adsb_erweitert.py")
        except Stop as e:
            _ck("Hash-Guard" in str(e), "Guard-Text adsb_erweitert")
        frisch()
        os.remove(os.path.join(ziel, MOD))
        try:
            berechne(ziel)
            _ck(False, "fehlendes Modul muss stoppen")
        except Stop as e:
            _ck("fehlt" in str(e), "Guard fehlt")
        frisch()
        with open(os.path.join(ziel, DASH), "w") as h:
            h.write("import zusatzinfo as _zi\n")
        try:
            berechne(ziel)
            _ck(False, "dashboard ohne adsbPro muss stoppen")
        except Stop as e:
            _ck("adsbPro" in str(e), "Guard dashboard-Block")
        frisch()
        shutil.copy2(q[MOD][0], os.path.join(ziel, MOD + ".bak-test-1"))
        with open(os.path.join(ziel, MOD), "w") as h:
            h.write("# fremd\n")
        k = start_kopien(os.path.join(ziel, MOD), MOD)
        _ck(bool(k) and ".bak-" in k[0], "START in *.bak-* gefunden")
        # Ablauf
        frisch()
        dash0 = lesen(os.path.join(ziel, DASH))
        rc, calls, err, o = _fake_live(ziel, dry=True)
        _ck(rc == 0 and ist(MOD, START[MOD]) and not _restarts(calls), "dry-run aendert nichts")
        rc, calls, err, o = _fake_live(ziel, kein=True)
        _ck(rc == 0 and all(ist(n, ENDE[n]) for n in DATEIEN) and not _restarts(calls), "kein-neustart: %s" % err)
        _ck(all(any(x.startswith(n + ".bak-" + KENNUNG + "-") for x in os.listdir(ziel)) for n in DATEIEN), "Backup .bak-umwelt-adsb-wetter-*")
        rc, calls, err, o = _fake_live(ziel)
        _ck(rc == 0 and err is None and all(ist(n, ENDE[n]) for n in DATEIEN) and _restarts(calls) == [D_DASH], "Wiederholung (schon angewandt): %s" % err)
        frisch()
        os.chmod(os.path.join(ziel, MOD), 0o640)
        root_lauf = hasattr(os, "geteuid") and os.geteuid() == 0
        if root_lauf:
            os.chown(os.path.join(ziel, MOD), 4242, 4243)
        fest_vor = fest_stand(ziel)
        rc, calls, err, o = _fake_live(ziel)
        _ck(rc == 0 and all(ist(n, ENDE[n]) for n in DATEIEN) and _restarts(calls) == [D_DASH], "Live erster Lauf: %s %s" % (err, o[-300:]))
        _ck(stat.S_IMODE(os.stat(os.path.join(ziel, MOD)).st_mode) == 0o640, "Dateirechte bleiben")
        bk = [x for x in os.listdir(ziel) if x.startswith(MOD + ".bak-" + KENNUNG + "-")]
        _ck(len(bk) == 1 and stat.S_IMODE(os.stat(os.path.join(ziel, bk[0])).st_mode) == 0o640, "Backup-Rechte wie Original")
        if root_lauf:
            st1, st2 = os.stat(os.path.join(ziel, MOD)), os.stat(os.path.join(ziel, bk[0]))
            _ck((st1.st_uid, st1.st_gid) == (4242, 4243) and (st2.st_uid, st2.st_gid) == (4242, 4243), "Besitzer bleibt unter sudo (Datei + Backup)")
        _ck(fest_stand(ziel) == fest_vor, "dashboard/acars_wetter/lage_pages/zusatzinfo unveraendert")
        _ck("kein Traceback" in o and "/umwelt: Kachel ADS-B Wetter 1x" in o and "unveraendert" in o and "adsbpro-3" in o, "Live-Ausgabe: %s" % o[-500:])
        _ck(lesen(os.path.join(ziel, DASH)) == dash0, "dashboard.py unveraendert")
        _ck(not [x for x in os.listdir(ziel) if x.endswith("-tmp")], "keine tmp-Reste")
        for mode, merk in (("500", "5xx"), ("tb", "Traceback"), ("lage", "Lage veraendert"), ("fehler", "nicht aktiv"), ("apifalse", "ok fehlt"),
                           ("umwelt0", "Kachel ADS-B Wetter 0x"), ("umweltpos", "nicht direkt unter")):
            frisch()
            rc, calls, err, o = _fake_live(ziel, mode)
            _ck(rc == 2 and "Rollback" in str(err) and merk in str(err), "%s -> Rollback: %s" % (mode, err))
            _ck(ist(MOD, START[MOD]), "%s: START wiederhergestellt" % mode)
            _ck(_restarts(calls) == [D_DASH, D_DASH], "%s: Rollback-Neustart nur Dashboard" % mode)
        # Rollback auch nach Wiederholungslauf (START nur noch in *.bak-*)
        frisch()
        _fake_live(ziel, kein=True)
        rc, calls, err, o = _fake_live(ziel, "tb")
        _ck(rc == 2 and ist(MOD, START[MOD]), "Rollback aus *.bak-* nach Wiederholung: %s" % err)
        _ck(not any("prepper-sdr" in " ".join(c) for c in calls), "prepper-sdr nie beruehrt")
        for bad in (["systemctl", "restart", "prepper-sdr"], ["sudo", "systemctl", "restart", "mesh-bridge"], ["reboot"]):
            try:
                lauf(bad)
                _ck(False, "Befehl %s darf nicht erlaubt sein" % " ".join(bad))
            except RuntimeError:
                _ck(True, "gesperrt")
        t = os.path.join(tmp, "t.txt")
        with open(t, "w") as h:
            h.write("a")
        schreibe(t, "b")
        _ck(lesen(t) == b"b" and not os.path.exists(t + ".%s-tmp" % KENNUNG), "atomar schreiben")
        nach = _eigene(root)
        _ck(nach == vor, "Selbsttest hat in %s %s angelegt/geaendert" % (root, ", ".join(sorted(set(nach) ^ set(vor)) or [p for p in vor if nach.get(p) != vor[p]])))
    except Stop as exc:
        if str(exc) != "kein START":
            _R.fehler.append(str(exc))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    for f in _R.fehler[:20]:
        print("  FEHLER:", f)
    if _R.fehler:
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("UAW_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            os.environ["UAW_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError:
        pass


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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-umwelt-adsb-wetter.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
