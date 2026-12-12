#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-adsb-pro: /adsb - ADS-B Pro (1090 MHz, ohne neue Hardware, ohne Internet). Frank 12.12.2026, Option A.

Neu   adsb_erweitert.py         Modul (stdlib): Mode-S-EHS-Hoehenprofil 4 Schichten (Boden/EDDN-ATIS, 1-3, 3-7, 7-12 km), Wind-Dreieck,
                                Nullgradgrenze, Inversion, Jetstream/Scherwind, QNH-Abgleich; Sonderfluege nach Rufzeichen/Typ/Kennzeichen/
                                ICAO-Block + 24-h-Zaehler (RAM); Luftraum-Leerung gegen Stunden-Median (adsb_history.json); Kreisflug/Holding.
Neu   adsb_sonder_offline.json  Offline-Regeltabelle (~4 KB).
dashboard.py   Block adsbPro vor __main__: eigener Abruf aircraft.json alle 10 s (LAN), /api/adsb/pro, Kachel "Hoehenprofil & Luftraum
               (1090 MHz)" unter der Datalink-Kachel, Abschnitt unter Trennlinie in "Sonder-Squawks (DE)"; alle 10 min je Schicht ein
               EHS-Wert (src ehs) in den acarsWetter-Ring -> Kurzprognose. acars_wetter.py, lage_pages.py, zusatzinfo.py UNVERAENDERT.
fullcheck.sh   nur DASH_SHA16/DASH_BYTES auf den neuen dashboard.py-Stand (100/100 bleibt).
Lage, Alarme, Mesh: unveraendert (reine Anzeige).
Guard: dashboard.py + /home/fmg/fullcheck.sh START oder ENDE (START auch in *.bak-*), neue Dateien fehlen oder sind schon ENDE.
Backups *.bak-adsb-pro-<zeit>, atomar, Auto-Rollback. Neustart NUR prepper-dashboard (prepper-sdr bleibt).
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
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

KENNUNG = "adsb-pro"
BASIS = "/home/fmg/prepper-dashboard"
FC_PFAD = os.environ.get("ADSBPRO_FC") or "/home/fmg/fullcheck.sh"
D_DASH = "prepper-dashboard"
URL = os.environ.get("ADSBPRO_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("ADSBPRO_BOOT_MAX") or 240)
DASH, FCN, MOD, REG = "dashboard.py", "fullcheck.sh", "adsb_erweitert.py", "adsb_sonder_offline.json"
START = {DASH: ('4f19884209d417ba24730a602538572ab132818058b4150ede9d86e7bdb86755', 1581384), FCN: ('6391bbf81c21914a37bf6560fbbe2b364c8647a4c0004333136af8e885d790f8', 99209)}
ENDE = {DASH: ('d33bd6279cd84971847368ffa800006c050faff8740612b408cadf1c58e2fceb', 1584680), FCN: ('9e7bfd9c03e19feebadf41aba818bdbf5750df37920f2cfcbbf2303e01faeed1', 99209), MOD: ('8fa4944386fb9669ff14997ca9d102d010e8721ba0be395dab72040cd9fa68fa', 42781), REG: ('704b7c59ee8a89062c4de839180f637a4e6357ac2e2e07a7e73c193e8886f7a1', 3767)}
ANKER = '\nif __name__ == "__main__":\n'
FC_L = [('DASH_SHA16="${FC_DASH_SHA16:-4f19884209d417ba}"\n', 'DASH_SHA16="${FC_DASH_SHA16:-d33bd6279cd84971}"\n'), ('DASH_BYTES="${FC_DASH_BYTES:-1581384}"\n', 'DASH_BYTES="${FC_DASH_BYTES:-1584680}"\n')]
BLOCK = '# ===== adsbPro: Hoehenprofil & Luftraum (1090 MHz) auf /adsb, EHS-Wetter an acarsWetter (src ehs), Sonderfluege in \'Sonder-Squawks (DE)\'; nur lokal, sendet nichts, Lage unveraendert =====\ntry:\n    import adsb_erweitert as _apx\n\n    def _apx_boden():\n        """EDDN-ATIS/METAR aus dem acarsWetter-Ring (<= 3 h), sonst Open-Meteo-Temperatur auf 432 m. Nur lesen."""\n        try:\n            aw = globals().get("_aw")\n            if aw is not None and hasattr(aw, "boden_beob"):\n                b = aw.boden_beob(aw.ring_liste()) or {}\n                if b.get("qnh") is not None or b.get("tc") is not None:\n                    return {"tc": b.get("tc"), "qnh": b.get("qnh"), "wd": b.get("wd"), "ws": b.get("ws"), "a": 319.0, "quelle": "EDDN-ATIS"}\n        except Exception:\n            pass\n        try:\n            w = (globals().get("data_store") or {}).get("wetter") or {}\n            v = w.get("value") if isinstance(w, dict) else None\n            if isinstance(v, dict) and v.get("temp") is not None:\n                return {"tc": float(v.get("temp")), "a": 432.0, "quelle": "Open-Meteo 432 m"}\n        except Exception:\n            pass\n        return None\n\n    _apx_url = "http://192.168.178.15/tar1090/data/aircraft.json"\n    try:\n        from config import ADSB_URL as _apx_url\n    except Exception:\n        pass\n    _apx_aw = globals().get("_aw")\n    _apx_feed = _apx_aw.ring_add if _apx_aw is not None and hasattr(_apx_aw, "ring_add") else None\n    _apx_st = _apx.selftest()\n    _apx_in = _apx.install(_apx_url, globals().get("_SDR_BASE") or os.path.dirname(os.path.abspath(__file__)), _apx_boden, _apx_feed)\n\n    def _apx_api():\n        try:\n            st = _apx.status()\n            if request.args.get("html"):\n                st["html"] = {"karte": _apx.html_karte(st), "sonder": _apx.html_sonder(st)}\n            return jsonify(st)\n        except Exception as e:\n            return jsonify({"ok": False, "fehler": type(e).__name__})\n\n    if not any(getattr(r, "rule", "") == "/api/adsb/pro" for r in app.url_map.iter_rules()):\n        app.add_url_rule("/api/adsb/pro", endpoint="adsb_pro_status", view_func=_apx_api, methods=["GET"])\n\n    def _apx_after(resp):\n        try:\n            if request.path != "/adsb" or resp.status_code != 200 or resp.direct_passthrough or resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":\n                return resp\n            body = resp.get_data(as_text=True)\n            neu = _apx.seite_patch(body, _apx.status())\n            if neu != body:\n                resp.set_data(neu)\n        except Exception as e:\n            print("adsbPro html:", type(e).__name__, flush=True)\n        return resp\n\n    _apx_l = app.after_request_funcs.setdefault(None, [])\n    if not any(getattr(f, "__name__", "") == "_apx_after" for f in _apx_l):\n        _apx_l.insert(0, _apx_after)   # Position 0 = laeuft als letzter Haken (nach Datalink-/Zusatzinfo-Einfuegungen)\n    if isinstance(globals().get("RS_ITEMS"), list) and not any(n == "adsbPro Abruf" for n, f in RS_ITEMS):\n        RS_ITEMS.append(("adsbPro Abruf", _apx.beenden))\n    print("adsbPro aktiv: %s; %s" % (_apx_st, _apx_in), flush=True)\nexcept Exception as _apx_e:\n    print("adsbPro FEHLER: %s: %s" % (type(_apx_e).__name__, _apx_e), flush=True)\n# ===== /adsbPro =====\n'
NEU_B64 = {MOD: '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', REG: 'eNqdl81u2zgQx+99CkInB2sl/kxTAznIshS78YcqKWjQxR5om7IIy7JBSXXSwOeei97aQ1Ggl+5pH2D31DfZJ+gjLGnJNhVLWjaADZjD+f885MxQ1IP0VmpVy1IQQn8qtaRapXYuV2v0I5UlF/trhANqHjmOh30km2iGPB8oHUtuA4MsT4FGghCBFQwC5E8R2DqAGVpj3w9PASQhmEDPuzQj5x3CExf5skGQg+9A6R12HERaYAp9OHHBm+3wpAzC+9VlT1VGsn2/AqUF9lrAjwhY4BBMx7oHZwEYYA+HcOtN0OzyGvl+ml4GLrqLKW1E2NQpXc8chlLrQSIoDCN/xn76cIHo8szYcmYpJnXDk6VPjT+/fPogbcrSaulhSufcjcTCu35krnANJwHnqLxWVIt3+/iVudG9niPC+dmxYe/47+d/trjImXt0mSlfhRl/fCO8/88vn/9iAroZGJH02trrM3Nv5hTvv9Pvn9KGylyP+avd29pzOqW6BAfhcuWC2nMw/PE38ceIzBI8zb7U+v0h3sr9TtJQCRuzVNPBglG6t/SXB8fISzFLSkdRzzqmfkKn4xKQWiGJ0Kb8TAhr9iw7iyyJAeIU79R0BNoRLdxgjVzypIj6PV3rc8g+dhDrFSIYkKldKZyc5go+KQ6lZ5qaxZEUTGg7BpMICUYy0Do9lQMM0BRP8mNZ7bvgiKR1tP5rjpQ0DGjDe0R8UNKmyGMnS3AiiQGNnjnqZwANTJaeIKNtpBBx2g/+v77K9s2wo1lGLlNwaaN+783x0gTV3ZvBQMvamW60WCDRrbEMzWxnQKwVIuN0JRetpDvShr2sLLlL5OM7HhOflBmQoWKPOAQbgt0xmpOiNIseUrvOvJWHmShQYlMn+fHQR9Cukuu2zjE0ua4k4QiJ1UfiY224O/qP23HAiwembYP4OQFKdKrg+HyEPMRzXW/yh19C21qF5Gq13szQb81CgMZ5hpwaxf49U60KypV6vZaznckUvWmIbyXVVPJxlV/HVfNx1Twcdz/IqB99ZNoa/2R5JTfAlbccQw904Xpe0FCF3O5ooPFlZMgXwFgGCE/pzeKJzJfKdSpUVY5LTRx22EszXaUJS1RtXOQtTZSgXaR6/gK8tGzFtIT1N3yd3sg1YeGrRlG2U3eAw33wKBVXCn/s9CMnXEOaBFCiE4V3tsdMrrobFb662XAA9mRJkEKPGZ7C0loR1Sr15gtOq3vRbMzeC8Jg4kInpE3WzGuyY+zhCVOt/FZEZdOipEYxqSFOahaTmuKk82LS+f+Q6CtYQjq6IrHbNohfz7zlZA7qOq2JilzX27rOyu/t9iUlttLhePsSmsxu/tg8+w/XLXqW'}
SEITEN = ["/", "/adsb", "/funk", "/pi", "/umwelt"]
APIS = ["/api/adsb/pro", "/api/zusatzinfo/status", "/api/lage_grund"]

HOLE = None
RUN = None
SCHLAF = None
UHR = None


class Stop(Exception):
    pass


def jetzt():
    return UHR() if UHR is not None else time.time()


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
        return datetime.fromtimestamp(jetzt(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S", time.localtime(jetzt()))


def lokal_text(e):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e))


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


def pfade(root, fc=None):
    return {DASH: os.path.join(root, DASH), FCN: fc if fc is not None else FC_PFAD, MOD: os.path.join(root, MOD), REG: os.path.join(root, REG)}


def start_kopien(datei):
    """START-Stand: Datei selbst, dann <datei>.bak-* (neueste zuerst)."""
    n = DASH if datei.endswith(DASH) else FCN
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


def patch_dash(text):
    if text.count(ANKER) != 1:
        raise Stop("STOP Anker __main__ in dashboard.py %d mal (erwartet 1). Nichts geschrieben." % text.count(ANKER))
    if "# ===== adsbPro:" in text:
        raise Stop("STOP Block adsbPro schon vorhanden. Nichts geschrieben.")
    return text.replace(ANKER, "\n" + BLOCK + "\n" + ANKER[1:], 1)


def patch_fc(text):
    for a, b in FC_L:
        if text.count(a) != 1:
            raise Stop("STOP Anker fullcheck.sh %r %d mal (erwartet 1). Nichts geschrieben." % (a[:30], text.count(a)))
        text = text.replace(a, b, 1)
    return text


def berechne(root, fc=None):
    """-> Plan {name: (pfad, alt_raw|None, neu_raw, schon)}; fehlt fullcheck.sh, wird es ausgelassen (Hinweis)."""
    P = pfade(root, fc)
    plan = {}
    for n, fn in ((DASH, patch_dash), (FCN, patch_fc)):
        raw = lesen(P[n])
        if raw is None:
            if n == FCN:
                ausgabe("Hinweis: %s fehlt - Soll-Hash nicht angepasst" % P[n])
                continue
            raise Stop("STOP Hash-Guard: %s fehlt" % P[n])
        got = stand(raw)
        if got == ENDE[n]:
            plan[n] = (P[n], raw, raw, True)
            continue
        if got != START[n]:
            raise Stop("STOP Hash-Guard: %s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d). Nichts geschrieben." % (
                n, got[0][:16], got[1], START[n][0][:16], START[n][1], ENDE[n][0][:16], ENDE[n][1]))
        neu = fn(raw.decode("utf-8")).encode("utf-8")
        if stand(neu) != ENDE[n]:
            h, ln = stand(neu)
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (n, h[:16], ln, ENDE[n][0][:16], ENDE[n][1]))
        plan[n] = (P[n], raw, neu, False)
    compile(plan[DASH][2].decode("utf-8"), DASH, "exec")
    for n in (MOD, REG):
        raw = lesen(P[n])
        neu = neu_daten(n)
        if raw is not None and stand(raw) != ENDE[n]:
            raise Stop("STOP %s liegt schon mit fremdem Stand %s/%d da. Nichts geschrieben." % (n, stand(raw)[0][:16], stand(raw)[1]))
        plan[n] = (P[n], raw, neu, raw is not None)
    compile(plan[MOD][2].decode("utf-8"), MOD, "exec")
    json.loads(plan[REG][2].decode("utf-8"))
    return plan


def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
    shutil.copy2(p, ziel)
    d, name = os.path.dirname(p) or ".", os.path.basename(p) + ".bak-" + KENNUNG + "-"
    for x in sorted(f for f in os.listdir(d) if f.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return ziel


def schreibe(p, daten, vorbild=None):
    st = os.stat(p) if os.path.exists(p) else (os.stat(vorbild) if vorbild and os.path.exists(vorbild) else None)
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = p + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as h:
        h.write(raw)
        h.flush()
        os.fsync(h.fileno())
    if st is not None:
        try:
            os.chmod(tmp, stat.S_IMODE(st.st_mode) if os.path.exists(p) else 0o644)
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(tmp, p)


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
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", lokal_text(seit), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    return None if rc != 0 else out.splitlines()


def warten_loading(dauer):
    t0 = jetzt()
    loading = None
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if jetzt() - t0 >= dauer:
            break
        schlaf(5)
    return jetzt() - t0, loading is False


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
        elif not ok and (vorher.get(p) == "200" or p in ("/adsb", "/api/adsb/pro") or vorher.get(p) is None):
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    h = bodies.get("/adsb") or ""
    if h:
        box, sek = h.count('id="adsbProBox"'), h.count('id="adsbProSonder"')
        if box != 1 or sek != 1:
            fehler.append("/adsb: Kachel Hoehenprofil (%d) oder Sonder-Abschnitt (%d) nicht genau 1x" % (box, sek))
        if "Verlauf 14 Tage" not in h or 'id="adsbChart"' not in h:
            fehler.append("/adsb: Verlauf 14 Tage fehlt")
        info.append("  /adsb: Kachel Hoehenprofil & Luftraum %s, Sonderfluege in Sonder-Squawks %s, Verlauf 14 Tage %s" % (
            "vorhanden" if box == 1 else "FEHLT", "vorhanden" if sek == 1 else "FEHLT", "vorhanden" if 'id="adsbChart"' in h else "FEHLT"))
    j = json_von((bodies.get("/api/adsb/pro") or "").encode("utf-8"))
    if bodies.get("/api/adsb/pro") is not None:
        if not j.get("ok"):
            fehler.append("/api/adsb/pro ok fehlt")
        info.append("  /api/adsb/pro: ok %s, Feeder %s, %s EHS-Werte, Luftraum: %s" % (
            j.get("ok"), "online" if j.get("online") else "noch nicht/offline", j.get("n_obs"), (j.get("luftraum") or {}).get("text", "-")))
    return fehler, info


def anwenden(root, dry, kein, live, boot_max=None, fc=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    plan = berechne(root, fc)
    for n in (DASH, FCN, MOD, REG):
        if n not in plan:
            continue
        p, alt, neu, schon = plan[n]
        a = "%s/%d" % (stand(alt)[0][:16], stand(alt)[1]) if alt is not None else "neu"
        ausgabe("%-25s %s -> %s/%d%s" % (n, a, stand(neu)[0][:16], stand(neu)[1], " (schon)" if schon else ""))
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (
            ", ".join(n for n in plan if not plan[n][3]) or "nichts (schon angewandt)", D_DASH))
        return 0
    rueck = {}
    for n in (DASH, FCN):
        if n in plan:
            if plan[n][3]:
                b = [x for x in start_kopien(plan[n][0]) if ".bak-" in os.path.basename(x)]
                rueck[n] = lesen(b[0]) if b else None
            else:
                rueck[n] = plan[n][1]
    erstellt = []

    def zurueck_dateien():
        for n in (DASH, FCN):
            if n in rueck and rueck[n] is not None and stand(rueck[n]) == START[n]:
                try:
                    schreibe(plan[n][0], rueck[n])
                    ausgabe("Rollback %s sha16 %s" % (n, START[n][0][:16]))
                except Exception as exc:
                    ausgabe("Rollback %s fehlgeschlagen: %s" % (n, type(exc).__name__))
        for n in (MOD, REG):
            p = plan[n][0]
            if p in erstellt and os.path.exists(p):
                try:
                    os.replace(p, p + ".bak-%s-%s" % (KENNUNG, stempel()))
                    ausgabe("Rollback %s beiseitegelegt" % n)
                except OSError:
                    pass

    try:
        for n in (MOD, REG, FCN, DASH):
            if n not in plan or plan[n][3]:
                continue
            p, alt, neu, schon = plan[n]
            if alt is not None:
                ausgabe("Backup %s" % sichern(p))
            schreibe(p, neu, vorbild=plan[DASH][0])
            if alt is None:
                erstellt.append(p)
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

    seit = jetzt()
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
            akt = [z for z in zj if z.startswith("adsbPro aktiv")]
            fe = [z for z in zj if z.startswith("adsbPro FEHLER")]
            ausgabe("  Journal %s seit Neustart (%d Zeilen): %s; %s" % (D_DASH, len(zj), "Traceback (%d)" % len(tb) if tb else "kein Traceback",
                                                                       (akt[-1][:110] if akt else (fe[-1][:110] if fe else "adsbPro-Zeile fehlt"))))
            if tb:
                fehler.append("Traceback im Journal %s" % D_DASH)
            if fe or not akt:
                fehler.append("adsbPro nicht aktiv")
        s = unit_snap()
        if s.get("ActiveState") and s.get("ActiveState") != "active":
            fehler.append("%s nicht active (%s)" % (D_DASH, s.get("ActiveState")))
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, int(jetzt() - t0)))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(c, m):
    _R.n += 1
    if not c:
        _R.fehler.append(m)


def _fake_live(tmp, fc, mode="200", dry=False, kein=False):
    global RUN, HOLE, SCHLAF
    calls = []
    st = {"n": 0, "pid": 20}

    def neu():
        return st["n"] >= 1 and stand(lesen(os.path.join(tmp, DASH)) or b"") == ENDE[DASH]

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
            if mode == "tb" and st["n"] == 1:
                return 0, "Traceback (most recent call last):\nadsbPro aktiv: x\n"
            if mode == "fehler" and st["n"] == 1:
                return 0, "adsbPro FEHLER: ImportError: x\n"
            return 0, "adsbPro aktiv: adsbPro selbsttest ok (44 Regeln)\n" if neu() else "alt\n"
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
            return ("200", b'{"ok": true, "online": true, "n_obs": 40, "luftraum": {"text": "Luftraum normal"}}') if n else ("404", b"")
        if p == "/adsb":
            ext = '<div class="card" id="adsbProBox"></div><div id="adsbProSonder"></div>' if (n and mode != "ohnekarte") else ""
            return "200", ('<div class="card"><div class="title">Verlauf 14 Tage</div><canvas id="adsbChart"></canvas></div>' + ext).encode("utf-8")
        return "200", b"{}"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN, HOLE, SCHLAF = fake_run, fake_hole, (lambda s: None)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = anwenden(tmp, dry, kein, True, boot_max=1, fc=fc)
            return rc, calls, None, buf.getvalue()
        except Stop as exc:
            return 2, calls, exc, buf.getvalue()
    finally:
        RUN, HOLE, SCHLAF = prev


def _restarts(calls):
    return [c[-1] for c in calls if "restart" in c]


def selftest(root=BASIS, fc=None):
    fc = fc or FC_PFAD
    _R.n, _R.fehler = 0, []
    tmp = tempfile.mkdtemp(prefix="apply-adsbpro-")
    ziel = os.path.join(tmp, "basis")
    zfc = os.path.join(tmp, "home", FCN)
    try:
        qd, qf = start_kopien(os.path.join(root, DASH)), start_kopien(fc)
        _ck(bool(qd), "keine START-Kopie dashboard.py (Datei oder *.bak-*) in %s" % root)
        _ck(bool(qf), "keine START-Kopie %s (Datei oder *.bak-*)" % fc)
        if not qd or not qf:
            raise Stop("kein START")
        ausgabe("  START: %s, %s (uid %s)" % (os.path.basename(qd[0]), os.path.basename(qf[0]), os.geteuid() if hasattr(os, "geteuid") else "?"))

        def frisch():
            shutil.rmtree(ziel, ignore_errors=True)
            shutil.rmtree(os.path.dirname(zfc), ignore_errors=True)
            os.makedirs(ziel)
            os.makedirs(os.path.dirname(zfc))
            shutil.copy2(qd[0], os.path.join(ziel, DASH))
            shutil.copy2(qf[0], zfc)

        def ist(n, s, p=None):
            raw = lesen(p or (zfc if n == FCN else os.path.join(ziel, n)))
            return raw is not None and stand(raw) == s

        frisch()
        plan = berechne(ziel, zfc)
        _ck(all(stand(plan[n][2]) == ENDE[n] for n in ENDE) and not any(plan[n][3] for n in ENDE), "Plan START -> ENDE")
        d = plan[DASH][2].decode("utf-8")
        _ck(d.count("# ===== adsbPro:") == 1 and d.count("# ===== /adsbPro =====") == 1 and d.index("# ===== adsbPro:") < d.rindex(ANKER), "Block 1x vor __main__")
        f = plan[FCN][2].decode("utf-8")
        _ck(ENDE[DASH][0][:16] in f and str(ENDE[DASH][1]) in f and f.count("\n") == plan[FCN][1].decode("utf-8").count("\n"), "fullcheck Soll-Hash/Bytes")
        r = subprocess.run(["bash", "-n", "-c", f], capture_output=True, text=True, timeout=60)
        _ck(r.returncode == 0, "bash -n fullcheck.sh: %s" % r.stderr[-200:])
        # Modul-Selbsttest der neuen Dateien (eigener Prozess)
        md = os.path.join(tmp, "mod")
        os.makedirs(md)
        for n in (MOD, REG):
            with open(os.path.join(md, n), "wb") as h:
                h.write(plan[n][2])
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, MOD], cwd=md, capture_output=True, text=True, timeout=300, env=env)
        out = (r.stdout or "") + (r.stderr or "")
        _ck(r.returncode == 0 and "adsbPro selbsttest ok" in out, "adsb_erweitert.selftest: %s" % out[-400:])
        ausgabe("  adsb_erweitert.selftest: %s" % (out.strip().splitlines() or ["-"])[-1][:100])
        try:
            patch_dash(plan[DASH][1].decode("utf-8").replace(ANKER, ANKER + ANKER, 1))
            _ck(False, "doppelter Anker muss stoppen")
        except Stop as e:
            _ck("Anker" in str(e), "Anker-Text")
        frisch()
        with open(os.path.join(ziel, DASH), "ab") as h:
            h.write(b"#x\n")
        try:
            berechne(ziel, zfc)
            _ck(False, "Guard dashboard.py")
        except Stop as e:
            _ck("Hash-Guard" in str(e) and not os.path.exists(os.path.join(ziel, MOD)), "Guard-Text dashboard")
        frisch()
        with open(zfc, "ab") as h:
            h.write(b"#x\n")
        try:
            berechne(ziel, zfc)
            _ck(False, "Guard fullcheck")
        except Stop as e:
            _ck("Hash-Guard" in str(e), "Guard-Text fullcheck")
        frisch()
        with open(os.path.join(ziel, MOD), "w") as h:
            h.write("# fremd\n")
        try:
            berechne(ziel, zfc)
            _ck(False, "fremdes Modul muss stoppen")
        except Stop as e:
            _ck("fremdem Stand" in str(e), "fremdes Modul-Text")
        frisch()
        shutil.copy2(qd[0], os.path.join(ziel, DASH + ".bak-test-1"))
        with open(os.path.join(ziel, DASH), "w") as h:
            h.write("# fremd\n")
        _ck(start_kopien(os.path.join(ziel, DASH)) and ".bak-" in start_kopien(os.path.join(ziel, DASH))[0], "START in *.bak-* gefunden")
        # Ablauf
        frisch()
        rc, calls, err, o = _fake_live(ziel, zfc, dry=True)
        _ck(rc == 0 and ist(DASH, START[DASH]) and ist(FCN, START[FCN]) and not os.path.exists(os.path.join(ziel, MOD)) and not _restarts(calls), "dry-run aendert nichts")
        rc, calls, err, o = _fake_live(ziel, zfc, kein=True)
        _ck(rc == 0 and all(ist(n, ENDE[n]) for n in ENDE) and not _restarts(calls), "kein-neustart: geschrieben ohne Neustart %s" % err)
        _ck(any(x.startswith(DASH + ".bak-adsb-pro-") for x in os.listdir(ziel)) and any(x.startswith(FCN + ".bak-adsb-pro-") for x in os.listdir(os.path.dirname(zfc))), "Backups .bak-adsb-pro-*")
        rc, calls, err, o = _fake_live(ziel, zfc)
        _ck(rc == 0 and err is None and all(ist(n, ENDE[n]) for n in ENDE) and _restarts(calls) == [D_DASH], "Wiederholung (schon angewandt): %s" % err)
        frisch()
        rc, calls, err, o = _fake_live(ziel, zfc)
        _ck(rc == 0 and all(ist(n, ENDE[n]) for n in ENDE) and _restarts(calls) == [D_DASH], "Live erster Lauf: %s %s" % (err, o[-300:]))
        _ck("Kachel Hoehenprofil & Luftraum vorhanden" in o and "Sonderfluege in Sonder-Squawks vorhanden" in o and "kein Traceback" in o and "unveraendert" in o, "Live-Ausgabe: %s" % o[-500:])
        for mode, merk in (("500", "5xx"), ("tb", "Traceback"), ("lage", "Lage veraendert"), ("fehler", "adsbPro nicht aktiv"), ("ohnekarte", "Kachel Hoehenprofil")):
            frisch()
            rc, calls, err, o = _fake_live(ziel, zfc, mode)
            _ck(rc == 2 and "Rollback" in str(err) and merk in str(err), "%s -> Rollback: %s" % (mode, err))
            _ck(ist(DASH, START[DASH]) and ist(FCN, START[FCN]) and not os.path.exists(os.path.join(ziel, MOD)) and not os.path.exists(os.path.join(ziel, REG)), "%s: START wiederhergestellt, neue Dateien beiseite" % mode)
            _ck(_restarts(calls) == [D_DASH, D_DASH], "%s: Rollback-Neustart nur Dashboard" % mode)
        frisch()
        os.remove(zfc)
        rc, calls, err, o = _fake_live(ziel, zfc)
        _ck(rc == 0 and ist(DASH, ENDE[DASH]) and "fehlt" in o, "ohne fullcheck.sh: nur Hinweis")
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
        _ck(open(t).read() == "b" and not os.path.exists(t + ".%s-tmp" % KENNUNG), "atomar schreiben")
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
    if os.environ.get("ADSBPRO_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            os.environ["ADSBPRO_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-adsb-pro.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
