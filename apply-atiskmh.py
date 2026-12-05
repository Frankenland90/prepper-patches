#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-atiskmh: ATIS-Wind mit km/h, 16-teiliger Himmelsrichtung, Boeen, umlaufend/still (Frank, 05.12.2026 14:26).

eddn_atis.py  Windtext: '130° SO 4 kt (7 km/h)', Boeen 'Böen 25 kt (46 km/h)', VRB 'umlaufend', 00000KT 'still'.
              km/h = round(kt * 1.852). Gilt fuer die ATIS-Kachel (#atisBox) und die Flugfunk-Wetterzeile (#ffWetter),
              weil beide rec['wind'] / zeile() aus eddn_atis nutzen.
atis_kachel.py  erwartete Testzeile angepasst; Anzeige bleibt 'Wind ' + rec['wind'].
Lage, Mesh, lage_pages.py, flugfunk.py, dashboard.py, zusatzinfo.py unveraendert.
Nur prepper-dashboard neu starten (Anzeige wird beim Status neu abgeleitet). Backups *.bak-atiskmh-<zeit>, atomar.
Guards: Pi-Stand nach atis2 v3. Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis.
Keine Zeitsperre, keine Seriennummern, nur lokal."""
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

KENNUNG = "atiskmh"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("ATISKMH_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
BOOT_MAX_S = int(os.environ.get("ATISKMH_BOOT_MAX") or 240)
SEITE_PAUSE_S = 5
END_TIMEOUT = 30
END_VERSUCHE = 3
STATUS_API = "/api/sysboot/status"

EA = "eddn_atis.py"
AK = "atis_kachel.py"
DATEIEN = (EA, AK)

START = {
    EA: ("bd6926b3ed4349ce56ecc647b8bf24999d1c5cb08fc3b18d5196c1a3dfa4d22b", 54402),
    AK: ("8b01229dea31b845accc4c05bc2deac9d5ed70f0431847e0b208acecd0ec0722", 11381),
}
ENDE = {
    EA: ("5cdd02ae2e8644ca68353d1f63823ebfed5ede329f2aebafbe3579d19768bb93", 63753),
    AK: ("fca3010bf951d5d2950ddff5a6f2f7b3fcff6d605aabbbcffa8fa197894f15c3", 11393),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/karte", "/mesh"]
APIS = ["/api/atis", "/api/flugfunk", "/api/lage_grund", "/api/zusatzinfo/status"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]
HIMMEL_16 = ("N", "NNO", "NO", "ONO", "O", "OSO", "SO", "SSO",
             "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")

EA_B64 = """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
74FdJ3jfLr8W1dj4P+Xdq1Y="""
AK_B64 = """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"""


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        return datetime.now(ZoneInfo("Europe/Berlin"))
    return datetime.now()


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


class Stop(Exception):
    pass


def daten_ea():
    d = zlib.decompress(base64.b64decode("".join(EA_B64.split())))
    if stand(d) != ENDE[EA]:
        raise Stop("STOP eingebettetes %s beschaedigt" % EA)
    return d


def daten_ak():
    d = zlib.decompress(base64.b64decode("".join(AK_B64.split())))
    if stand(d) != ENDE[AK]:
        raise Stop("STOP eingebettetes %s beschaedigt" % AK)
    return d


def sichern(pfad, st):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, st)
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(p for p in os.listdir(ordner) if p.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten, modus=None, vorbild=None):
    ref = pfad if os.path.exists(pfad) else vorbild
    st = os.stat(ref) if ref and os.path.exists(ref) else None
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as handle:
        handle.write(daten)
        handle.flush()
        os.fsync(handle.fileno())
    if st is not None:
        shutil.copymode(ref, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    elif modus is not None:
        os.chmod(tmp, modus)
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chown(pfad, st.st_uid, st.st_gid)
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError as exc:
            print("Hinweis: Besitzer/Modus %s nicht gesetzt (%s)" % (pfad, exc))


def _show(dienst, props, timeout=8):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)],
                           capture_output=True, text=True, timeout=timeout)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def _unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def _restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"]:
        if before.get("ts") and after.get("ts") and before["ts"] == after["ts"]:
            return False
    if after.get("active") in ("active", "activating", "reloading"):
        return True
    return not after.get("active") and not before.get("active")


NEUSTART = None


def restart_dienst(dienst):
    before = _unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            rc = 127
        if _restart_ok(rc, before, _unit_snap(dienst)):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def echte_seriennummern(root):
    sns = set()

    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                ks = str(k)
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn", ks) and isinstance(v, (str, int)):
                    sns.add(str(v).strip())
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                walk(json.load(handle))
        except (OSError, ValueError):
            pass
    return {s for s in sns if len(s) >= 4}


def maske(text, sns):
    t = str(text)
    for s in sorted(sns, key=len, reverse=True):
        if s:
            t = t.replace(s, "<SN>")
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", t)


HOLE = None


def _get(pfad, timeout=8):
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


def messen(pfade, timeout=15):
    return dict((p, _get(p, timeout=timeout)[0]) for p in pfade)


def status_api(timeout=8):
    code, body = _get(STATUS_API, timeout=timeout)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    erg = dict((p, []) for p in pfade)
    t0 = time.time()
    last = dict((p, -1e9) for p in pfade)
    last_st = -1e9
    x5 = []
    ende_t = None
    while time.time() - t0 < dauer:
        now = time.time()
        if now - last_st >= 2.0:
            _code, d = status_api(timeout=8)
            last_st = now
            if isinstance(d, dict) and d.get("loading") is False:
                ende_t = now - t0
                break
        due = [p for p in pfade if now - last[p] >= SEITE_PAUSE_S]
        if not due:
            time.sleep(0.25)
            continue
        p = due[0]
        ts = time.time()
        code, _body = _get(p, timeout=10)
        erg[p].append((round(ts - t0, 1), code))
        last[p] = ts
        if code.startswith("5"):
            x5.append((p, round(ts - t0, 1), code))
    return erg, ende_t, x5


def _json(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def _element_mit_id(html, eid):
    html = str(html or "")
    m = re.search(r'<([a-zA-Z0-9]+)(?=[^>]*\sid=["\']%s["\'])[^>]*>' % re.escape(eid), html, re.I)
    if not m:
        return ""
    tag = m.group(1)
    start = m.start()
    if m.group(0).rstrip().endswith("/>") or tag.lower() in ("img", "input", "br", "hr", "meta", "link"):
        return html[start:m.end()]
    tok = re.compile(r"<(/?)%s(\s|/>|>)" % re.escape(tag), re.I)
    pos, depth = m.end(), 1
    while depth and pos < len(html):
        n = tok.search(html, pos)
        if not n:
            return html[start:]
        if n.group(1) == "/":
            depth -= 1
            if depth == 0:
                return html[start:n.end()]
        elif not n.group(0).rstrip().endswith("/>"):
            depth += 1
        pos = n.end()
    return html[start:pos]


def _wind_anzeige_ok(text, wo):
    """Wenn eine Windangabe mit kt da ist, muss km/h (und bei Grad eine Himmelsrichtung) stehen. still/umlaufend ohne kt ist ok."""
    t = str(text or "")
    fehler = []
    if re.search(r"\b\d+\s*kt\b", t) and "km/h" not in t:
        fehler.append("%s: Wind in kt ohne km/h" % wo)
    if re.search(r"\b\d+°\b", t) and not any(re.search(r"\b%s\b" % h, t) for h in HIMMEL_16):
        fehler.append("%s: Gradangabe ohne 16-teilige Himmelsrichtung" % wo)
    return fehler


def atis_api_pruefen():
    codes, j = [], {}
    for _i in range(END_VERSUCHE):
        code, body = _get("/api/atis", timeout=END_TIMEOUT)
        codes.append(code)
        if code == "200":
            j = _json(body)
            break
        time.sleep(1)
    if not codes or codes[-1] != "200":
        return ["/api/atis nicht 200 (%s)" % ",".join(codes)], []
    fehler, info = [], []
    zeile = str(j.get("zeile") or "")
    kopf = str(j.get("kopf") or "")
    info.append("  /api/atis 200: da=%s Kopf=%r Zeile=%r" % (j.get("da"), kopf[:90], zeile[:120]))
    if j.get("da") and ("Wind" in zeile or "still" in zeile or "umlaufend" in zeile or "kt" in zeile):
        fehler.extend(_wind_anzeige_ok(zeile, "/api/atis zeile"))
    return fehler, info


def seite_pruefen(p, body):
    t = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
    fehler, info = [], []
    if p == "/adsb":
        if t.count('id="atisBox"') != 1:
            fehler.append("/adsb: %d ATIS-Kacheln statt 1" % t.count('id="atisBox"'))
        ausschnitt = _element_mit_id(t, "atisBox") + "\n" + _element_mit_id(t, "ffWetter")
        # JS fuellt #atisBox/#ffWetter nach; bei vorhandener Zeile im HTML trotzdem pruefen
        if " kt" in ausschnitt or "°" in ausschnitt:
            fehler.extend(_wind_anzeige_ok(ausschnitt, "/adsb #atisBox/#ffWetter"))
    elif p == "/" and "atisBox" in t:
        fehler.append("Lage-Seite enthaelt ATIS-Kachel")
    return fehler, info


def endpruefung(pfade, vorher_s):
    fehler, info = [], []
    for p in pfade:
        codes, body, ok, saw5 = [], b"", False, False
        for _i in range(END_VERSUCHE):
            code, body = _get(p, timeout=END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            time.sleep(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Boot 5xx (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) == "200" and not ok:
            fehler.append("%s nach Boot dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
        if ok and p in ("/adsb", "/"):
            f, i = seite_pruefen(p, body)
            fehler.extend(f)
            info.extend(i)
    return fehler, info


def journal(dienst, seit):
    try:
        r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "--no-pager", "-o", "cat", "-n", "20000"],
                           capture_output=True, text=True, timeout=40)
        return (r.stdout or "").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None


JOURNAL = None


def journal_pruefen(zeilen, dienst, sns):
    if zeilen is None:
        return ["Journal %s nicht lesbar" % dienst], []
    fehler, info = [], []
    tb = [z for z in zeilen if "Traceback" in z]
    if tb:
        fehler.append("Journal %s seit Neustart: %s" % (dienst, maske(tb[0][:150], sns)))
    schlecht = [z for z in zeilen if z.startswith("atisKachel FEHLER") or "eddnAtis import" in z]
    if schlecht:
        fehler.append("Journal %s: %s" % (dienst, maske(schlecht[0][:140], sns)))
    if not any(z.startswith("atisKachel aktiv:") for z in zeilen):
        # nach Dashboard-Neustart muss der bestehende Haken wieder laden
        info.append("    Hinweis: 'atisKachel aktiv:' im Journal nicht gesehen")
    if not fehler:
        info.append("  Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)))
    return fehler, info


def basis_pruefen(root):
    raw = {}
    for n in DATEIEN:
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        with open(p, "rb") as fh:
            raw[n] = fh.read()
        st = stand(raw[n])
        if st != START[n] and st != ENDE[n]:
            raise Stop("STOP %s: Ist-Hash %s/%d ist weder der erwartete Pi-Stand (%s.../%d) noch der Endstand (%s.../%d). "
                       "Nichts veraendert." % (n, st[0], st[1], START[n][0][:8], START[n][1], ENDE[n][0][:8], ENDE[n][1]))
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    neu = {EA: daten_ea() if stand(raw[EA]) != ENDE[EA] else raw[EA],
           AK: daten_ak() if stand(raw[AK]) != ENDE[AK] else raw[AK]}
    return raw, neu


def _schreibe_dateien(root, namen, raw, neu, st):
    geschrieben = []
    try:
        for n in namen:
            pfad = os.path.join(root, n)
            bak = sichern(pfad, st)
            print("Backup", bak)
            compile(neu[n].decode("utf-8"), n, "exec")
            schreibe(pfad, neu[n])
            with open(pfad, "rb") as fh:
                nach = fh.read()
            if stand(nach) != ENDE[n]:
                raise Stop("STOP: %s nach Schreiben %s/%d" % (n, stand(nach)[0][:16], len(nach)))
            print("geschrieben %s sha256 %s bytes %d" % (n, stand(nach)[0], len(nach)))
            geschrieben.append((n, raw[n]))
        return geschrieben
    except (Stop, OSError, SyntaxError):
        _rueckbau(root, dict((n, a) for n, a in reversed(geschrieben)))
        raise


def _letztes_backup(root, name):
    prefix = name + ".bak-" + KENNUNG + "-"
    kandidaten = sorted(p for p in os.listdir(root) if p.startswith(prefix))
    if not kandidaten:
        return None
    try:
        with open(os.path.join(root, kandidaten[-1]), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _rueckbau(root, alt):
    for n, daten in alt.items():
        if daten is None:
            continue
        try:
            schreibe(os.path.join(root, n), daten)
            print("Rollback: %s wiederhergestellt (%s.../%d)" % (n, stand(daten)[0][:8], len(daten)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (n, exc))


def anwenden(root, dry, kein, live=True, boot_max=None):
    t_start = time.time()
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    raw, neu = berechne(root)
    offen = [n for n in DATEIEN if raw[n] != neu[n]]
    for n in DATEIEN:
        print("%s %s -> %s sha256 %s bytes %d -> %d" % (
            n, stand(raw[n])[0][:16], stand(neu[n])[0][:16], stand(neu[n])[0], len(raw[n]), len(neu[n])))
    if not offen:
        print("schon angewandt, nichts zu tun")
        return 0
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur %s neu starten (Lage bleibt, prepper-sdr bleibt)." % (
            " + ".join(offen), D_DASH))
        return 0
    st = stempel()
    if kein:
        _schreibe_dateien(root, offen, raw, neu, st)
        print("--kein-neustart: %s laeuft mit dem alten Code weiter bis: sudo systemctl restart %s (oder dieses Skript ohne Option)" % (D_DASH, D_DASH))
        return 0
    sns = echte_seriennummern(root) if live else set()
    vorher_s = {}
    if live:
        print("Vorher (sequentiell, Timeout 15 s je Seite):")
        alle = SEITEN + APIS + HINWEIS_APIS
        vorher_s = messen(alle)
        for p in alle:
            print("  Vorher %-24s %s%s" % (p, vorher_s[p], " (nur Hinweis)" if p in HINWEIS_APIS else ""))
        c, d = status_api()
        print("  Vorher %s -> %s loading=%s" % (STATUS_API, c, d.get("loading") if isinstance(d, dict) else None))
        p0 = _show(D_DASH, ["ActiveState", "NRestarts"])
        print("  Vorher %s %s NRestarts %s" % (D_DASH, p0.get("ActiveState"), p0.get("NRestarts")))
    gestartet = False
    alt = {}
    try:
        _schreibe_dateien(root, offen, raw, neu, st)
        alt = dict((n, raw[n]) for n in offen)
        if not live:
            print("Neustart uebersprungen (Testordner)")
            return 0
        seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(1.1)
        if (NEUSTART or restart_dienst)(D_DASH) != 0:
            raise Stop("STOP Neustart %s" % D_DASH)
        gestartet = True
        print("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        fehler = []
        erg, ende_t, x5 = boot_messung(SEITEN + APIS, boot_max)
        for p in SEITEN + APIS:
            codes = {}
            for _t, c in erg[p]:
                codes[c] = codes.get(c, 0) + 1
            print("  Boot %-24s %s" % (p, " ".join("%s:%d" % kv for kv in sorted(codes.items())) or "kein Abruf"))
        if x5:
            fehler.append("5xx in der Boot-Phase: %s @ %.1f s -> %s" % x5[0])
        if ende_t is None:
            fehler.append("%s: loading nach %d s nicht false" % (STATUS_API, boot_max))
        else:
            print("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % ende_t)
            fe, ei = endpruefung(SEITEN + APIS, vorher_s)
            fehler.extend(fe)
            for z in ei:
                print(z)
            f, i = atis_api_pruefen()
            fehler.extend(f)
            for z in i:
                print(z)
            code, body = _get("/api/flugfunk", timeout=END_TIMEOUT)
            if code == "200":
                w = _json(body).get("wetter") if isinstance(_json(body), dict) else {}
                wz = str((w or {}).get("zeile") or "")
                print("  /api/flugfunk 200, Wetterzeile=%r" % wz[:120])
                if " kt" in wz or "°" in wz:
                    fehler.extend(_wind_anzeige_ok(wz, "/api/flugfunk wetter.zeile"))
            elif vorher_s.get("/api/flugfunk") == "200":
                fehler.append("/api/flugfunk nicht 200 (%s)" % code)
            for p in HINWEIS_APIS:
                print("  Hinweis %-24s %s (vorher %s, kein Kriterium)" % (p, _get(p, timeout=END_TIMEOUT)[0], vorher_s.get(p)))
            if vorher_s.get("/api/lage_grund") == "200":
                print("  Hinweis Lage /api/lage_grund jetzt %s (vorher 200; Lage unveraendert)" % _get("/api/lage_grund", 10)[0])
        jf, ji = journal_pruefen((JOURNAL or journal)(D_DASH, seit), D_DASH, sns)
        fehler.extend(jf)
        for z in ji:
            print(z)
        pr = _show(D_DASH, ["ActiveState"])
        if pr.get("ActiveState") != "active":
            fehler.append("%s am Ende %s" % (D_DASH, pr.get("ActiveState")))
        if fehler:
            raise Stop("STOP: " + "; ".join(fehler[:4]))
        print("ok, neu gestartet: %s; sonst nichts. Laufzeit %.0f s" % (D_DASH, time.time() - t_start))
        return 0
    except (Stop, OSError, SyntaxError) as exc:
        print(maske(exc, sns) if isinstance(exc, Stop) else "STOP: %s: %s" % (type(exc).__name__, str(exc)[:120]))
        print("STOP atiskmh fehlgeschlagen - Rollback")
        if alt:
            _rueckbau(root, alt)
        if live and gestartet:
            print("Rollback: Neustart %s mit altem Stand" % D_DASH)
            (NEUSTART or restart_dienst)(D_DASH)
        print("Laufzeit %.0f s" % (time.time() - t_start))
        return 2 if isinstance(exc, Stop) else 1


def _flask_ok():
    try:
        import flask
        return bool(flask)
    except ImportError:
        return False


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for p in (os.environ.get("ATISKMH_PYTHON") or os.environ.get("BEFUNDE_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and os.path.abspath(p) != here and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("FEHLER: %s" % msg)


def _wirft(fn, teil):
    try:
        fn()
    except Stop as exc:
        return teil in str(exc)
    except Exception:
        return False
    return False


def _quellen(root):
    orte = [root, "/workspace/ana/atiskmh/base", "/home/fmg/prepper-dashboard", "/workspace/ana/atis2w/new"]
    gef = {}
    for n in DATEIEN:
        for o in orte:
            p = os.path.join(o, n)
            try:
                if not os.path.isfile(p):
                    continue
                with open(p, "rb") as fh:
                    b = fh.read()
                if stand(b) in (START[n], ENDE[n]):
                    gef[n] = b
                    break
            except OSError:
                continue
    return gef


def _modul_tests():
    tmp = tempfile.mkdtemp(prefix="apply-atiskmh-mod-")
    ok = True
    try:
        with open(os.path.join(tmp, EA), "wb") as f:
            f.write(daten_ea())
        with open(os.path.join(tmp, AK), "wb") as f:
            f.write(daten_ak())
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        for argv, ok_text in (([EA], "eddn_atis ok"), ([AK], "atis_kachel ok")):
            try:
                r = subprocess.run([sys.executable] + argv, cwd=tmp, env=env, capture_output=True, text=True,
                                   timeout=120, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print("STOP Modul-Test %s nicht ausfuehrbar (%s)" % (argv[0], exc))
                ok = False
                continue
            out = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0 and ok_text in out:
                print("Modul-Test %s: %s" % (argv[0], [ln for ln in out.splitlines() if ok_text in ln][-1][:120]))
            else:
                print("STOP Modul-Test %s fehlgeschlagen:\n%s" % (argv[0], out[-1500:]))
                ok = False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("ATISKMH_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: wechsle auf venv-Python %s" % py)
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    _R.n, _R.fehler = 0, []
    gef = _quellen(root)
    fehlt = [n for n in DATEIEN if n not in gef]
    if fehlt:
        print("STOP selftest: keine Basisdatei(en) gefunden: %s" % ", ".join(fehlt))
        return 1
    for n in DATEIEN:
        raw = gef[n]
        if stand(raw) == START[n]:
            start_b = raw
        else:
            # Endstand liegt vor: Selftest braucht den Startstand aus den Suchpfaden
            start_b = None
            for o in (root, "/workspace/ana/atiskmh/base", "/home/fmg/prepper-dashboard"):
                p = os.path.join(o, n)
                try:
                    b = open(p, "rb").read()
                except OSError:
                    continue
                if stand(b) == START[n]:
                    start_b = b
                    break
            if start_b is None:
                print("STOP selftest: Startstand %s nicht gefunden" % n)
                return 1
        _ck(stand(start_b) == START[n], "Startstand Hash %s" % n)
        # berechne auf einer Kopie
    td = tempfile.mkdtemp(prefix="atiskmh-hash-")
    try:
        for n in DATEIEN:
            with open(os.path.join(td, n), "wb") as f:
                # lieber Startstand
                b = gef[n]
                if stand(b) != START[n]:
                    for o in ("/workspace/ana/atiskmh/base", root):
                        p = os.path.join(o, n)
                        if os.path.isfile(p) and stand(open(p, "rb").read()) == START[n]:
                            b = open(p, "rb").read()
                            break
                f.write(b if stand(b) == START[n] else gef[n])
        raw, neu = berechne(td)
        for n in DATEIEN:
            _ck(stand(raw[n]) == START[n], "Basis %s ist Startstand" % n)
            _ck(stand(neu[n]) == ENDE[n], "eingebettetes %s hat Endhash %s/%d (ist %s/%d)" % (
                n, ENDE[n][0][:12], ENDE[n][1], stand(neu[n])[0][:12], stand(neu[n])[1]))
        # schon Endstand -> idempotent
        for n in DATEIEN:
            with open(os.path.join(td, n), "wb") as f:
                f.write(neu[n])
        raw2, neu2 = berechne(td)
        _ck(all(raw2[n] == neu2[n] for n in DATEIEN), "Endstand bleibt unveraendert")
    finally:
        shutil.rmtree(td, ignore_errors=True)

    ea = daten_ea().decode("utf-8")
    _ck("_kt_kmh(" in ea and "HIMMEL_16" in ea and "umlaufend" in ea and '"still"' in ea and "Böen" in ea,
        "eddn_atis enthaelt km/h, Himmel, umlaufend, still, Boeen")
    _ck("lage_pages" not in ea and "mesh" not in ea.lower(), "kein Lage/Mesh in eddn_atis")

    # Einheiten und Format (ohne das ganze Modul zu importieren: kompakter Stub ueber exec der Hilfsfunktionen waere fragil)
    # Stattdessen Modul-Test + direkte Pruefung der eingebetteten Datei nach Laden
    tmpm = tempfile.mkdtemp(prefix="atiskmh-imp-")
    try:
        with open(os.path.join(tmpm, EA), "wb") as f:
            f.write(daten_ea())
        sys.path.insert(0, tmpm)
        sys.modules.pop("eddn_atis", None)
        import eddn_atis as _e
        _ck(_e._kt_kmh(4) == 7 and _e._kt_kmh(25) == 46 and _e._kt_kmh(12) == 22, "round(kt*1.852)")
        _ck(_e._himmel(130) == "SO" and _e._himmel(270) == "W" and _e._himmel(0) == "N", "Himmelsrichtung 16-teilig")
        _ck(_e._wind_text(130, 4) == "130° SO 4 kt (7 km/h)", "Format 130° SO")
        _ck(_e._wind_text(None, 4, vrb=True) == "umlaufend 4 kt (7 km/h)", "VRB umlaufend")
        _ck(_e._wind_text(None, 0, calm=True) == "still", "00000KT still")
        _ck("Böen 25 kt (46 km/h)" in _e._wind_text(130, 4, gust=25), "Boeen mit km/h")
        rec = _e.parse_atis("information delta wind 130 degrees 4 knots runway 10 qnh 1013")
        _ck(rec and "Wind 130° SO 4 kt (7 km/h)" in _e.zeile(rec), "zeile #ffWetter-Format: %s" % (rec and _e.zeile(rec)))
        sys.path.pop(0)
        sys.modules.pop("eddn_atis", None)
    finally:
        shutil.rmtree(tmpm, ignore_errors=True)

    if not _modul_tests():
        _ck(False, "Modul-Tests")

    # Endpruefung: ACARS-Rohtext zaehlt nicht, Windformat in #atisBox zaehlt
    html_ok = (
        '<html><body><!--acars--><div id="acarsBox"><summary>Rohtext</summary></div><!--/acars-->'
        '<div class="card full" id="atisBox"><div id="atKopf">Info D</div>'
        '<div id="atZeile">Piste 10 · Wind 130° SO 4 kt (7 km/h) · Temp 2 °C</div></div>'
        '<div id="ffWetter">Info D · Piste 10 · Wind 130° SO 4 kt (7 km/h)</div></body></html>'
    )
    fe, _i = seite_pruefen("/adsb", html_ok)
    _ck(fe == [], "Endpruefung akzeptiert neues Format: %s" % fe)
    html_alt = html_ok.replace("130° SO 4 kt (7 km/h)", "130° 4 kt")
    fe2, _i2 = seite_pruefen("/adsb", html_alt)
    _ck(any("km/h" in x or "Himmelsrichtung" in x for x in fe2), "Altes Format ohne km/h/Himmel wird erkannt: %s" % fe2)
    _ck(_wind_anzeige_ok("Wind still", "x") == [], "Wind still ohne km/h ist ok")
    _ck(_wind_anzeige_ok("Wind umlaufend 4 kt (7 km/h)", "x") == [], "umlaufend mit km/h ist ok")

    # falscher Hash
    bad = tempfile.mkdtemp(prefix="atiskmh-bad-")
    try:
        for n in DATEIEN:
            with open(os.path.join(bad, n), "wb") as f:
                f.write(b"# nicht der Stand\n")
        _ck(_wirft(lambda: basis_pruefen(bad), "Ist-Hash"), "falscher Hash -> Stopp")
    finally:
        shutil.rmtree(bad, ignore_errors=True)

    box = tempfile.mkdtemp(prefix="apply-atiskmh-box-")
    try:
        for n in DATEIEN:
            # Startstand
            src = None
            for o in ("/workspace/ana/atiskmh/base", root):
                p = os.path.join(o, n)
                if os.path.isfile(p) and stand(open(p, "rb").read()) == START[n]:
                    src = open(p, "rb").read()
                    break
            if src is None:
                src = gef[n]
            with open(os.path.join(box, n), "wb") as f:
                f.write(src)
        vorher = dict((n, stand(open(os.path.join(box, n), "rb").read())) for n in DATEIEN)
        r = anwenden(box, dry=True, kein=False, live=False)
        _ck(r == 0 and all(stand(open(os.path.join(box, n), "rb").read()) == vorher[n] for n in DATEIEN), "dry-run aendert nichts")
        r = anwenden(box, dry=False, kein=True, live=False)
        _ck(r == 0, "--kein-neustart laeuft")
        for n in DATEIEN:
            _ck(stand(open(os.path.join(box, n), "rb").read()) == ENDE[n], "Endstand %s" % n)
        _ck(len([p for p in os.listdir(box) if ".bak-" + KENNUNG + "-" in p]) == 2, "2 Backups")
        r2 = anwenden(box, dry=False, kein=True, live=False)
        _ck(r2 == 0, "schon angewandt ist idempotent")
        _rueckbau(box, dict((n, _letztes_backup(box, n)) for n in DATEIEN))
        for n in DATEIEN:
            _ck(stand(open(os.path.join(box, n), "rb").read()) == vorher[n], "Rollback %s" % n)
    finally:
        shutil.rmtree(box, ignore_errors=True)

    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
    if _R.fehler:
        for f in _R.fehler:
            print("  - " + f)
        return 1
    print("selftest: ok")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
