#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-acars-sigmet-notam: SIGMET, NOTAM und Sperrungen im DE-Kern (Dreieck EDDN / EDMM / EDGG / EDDF / EDDM / EDDP) auf der Datalink-Kachel /adsb (Frank 13.12.2026).
acarswetter-4 -> acarswetter-5.

Aendert NUR acars_wetter.py (124.656 B, sha fabb909f...). acars_kachel.py (68ccd668...) wird NICHT angefasst (die Kachel wird zur Laufzeit von acars_wetter.karte_patch erweitert, wie die
bestehende Wetter-Zeile), dashboard.py (7978b1d5...) und die Lage-Ampel (/) ebenfalls nicht: beide Dateien sind per Hash-Guard festgenagelt (nur lesen), weitere Dateien werden nur
vorher/nachher verglichen. Abweichung -> STOP, nichts geschrieben.

Quellen: ausschliesslich schon lokal empfangene ACARS/VDL2-Funkspruech (131,725 / 136,975 MHz), kein Netz, kein Mesh, kein Rohtext in der Anzeige (§ 5 TTDSG).
Streng, nichts geraten:
- SIGMET nur mit SIGMET + EDMM/EDGG (Herausgeber eindeutig) + mindestens einem normierten Phaenomen (EMBD TS / EMBED TS, SEV TURB, SEV ICE, SQL, GR).
- Sperrungen/NOTAM nur mit einer der 6 Kennungen (EDDN, EDMM, EDGG, EDDF, EDDM, EDDP) im selben Funkspruch + normiertem Muster (RWY/RUNWAY .. CLSD/CLOSED, AD/AERODROME/AIRPORT CLSD/CLOSED,
  AIRSPACE RESTRICTED/PROHIBITED; TWY CLSD und ILS/VOR/DME U/S nur zusammen mit NOTAM). Pisten nur die echten Pisten des jeweiligen Flughafens; fremde Orte im selben Text -> verworfen.
- VALID DDHHMM/DDHHMM (UTC) wird nach Europe/Berlin umgerechnet (Sommer-/Winterzeit via zoneinfo); abgelaufene Warnungen verschwinden (TTL bzw. Gueltigkeitsende).
Anzeige: eigener ruhiger Abschnitt Flugwetter & Sperrungen mit feiner Trennlinie in der bestehenden Datalink-Kachel (bei Ruhe eine gruene Zeile, sonst hoechstens 3 Eintraege).
Klartext aus Tabelle luftfahrt_kuerzel (lagezentrum.db, CREATE TABLE IF NOT EXISTS, idempotent beim Start des Dienstes gefuellt, Rueckfall: identische Konstanten).
Backup acars_wetter.py.bak-acars-sigmet-notam-<zeit> (Besitzer + Rechte wie Original, auch unter sudo), atomar, Auto-Rollback. Neustart NUR prepper-dashboard.
Optionen: --selftest  --dry-run  --kein-neustart  --basis DIR  (--apply = Standardlauf)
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
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

KENNUNG = "acars-sigmet-notam"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SF_BOOT_MAX") or 240)
MOD = "acars_wetter.py"
DATEIEN = (MOD,)
V_ALT, V_NEU = "acarswetter-4", "acarswetter-5"
N_KZ_ALT = 80
N_KZ = 124
START = {MOD: ("fabb909f952f05ab11995e1e93c6f222d1f15aae3983ca8a99c55283930163fc", 124656)}
ENDE = {MOD: ("36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724", 151135)}
FEST = {'dashboard.py': ('7978b1d5ef3c8035460d862acb9d6107a2a6c0c80c50ee70620a81873f9e26ce', 1593668),
        'acars_kachel.py': ('68ccd668aef9d31246d514609c7274682a513e7ef21c9957fa5b36957bb63f56', 63142)}   # Hash-Guard: muessen genau so da sein (nur lesen)
FEST_INFO = ("lage_pages.py", "eddn_atis.py", "acars_klar.py", "database.py", "adsb_erweitert.py", "flugfunk.py", "zusatzinfo.py", "prepper_sdr.py", "fullcheck.sh")   # nur vorher/nachher gleich
API_AC = "/api/acars?interessant=0"
SEITEN = ["/", "/adsb"]
APIS = [API_AC, "/api/lage_grund"]
RUHE = "Keine aktiven Funk-Warnungen (Bayern/Franken)"
HOLE = None
RUN = None
SCHLAF = None
UHR = None

NEU_B64 = {MOD: (
    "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"
    "55XOg/BpfclaqxZvygrBl789oRterfm0OlGlJ3Ymq63c0Xu9oxt39Z5UxSdUes9rIRl+Yneq3qrlz1QNT7rqrIiC7yUKPqVSVGuF"
    "7kJhJ40lzlpNIihoQRp++TMakPeyN6VW8/0x7Uqng04uaKi+asWzfc7+RTbz2dV4bC5c6MN93hs3s10yOVWldU4U7rwjfb9SK9ny"
    "MrB9UKckK2OMmVZlPW5pjb/wpjGPKQdHHhOFH9baeJ/50wleetL17n6jXmvVWQvvwdjRIQOGk9V/Pmq2mmm3y/JLq/5zi4qevT05"
    "ybOxvOWMvxBXnfHHeLEZf5aLO//knHG4cCYjMpqKl75oHJ3WGr+w4/ovMKroklUM0AZ+U0317QXN9Aiv/FoMMOd8ydS0yajh8wFj"
    "AvtoQDZ7Vzt5W28y62WeRf/biXnkzs/Y/vnZ4QkwimkjZQfn7O3FAS5Cs96SXe65t93Jouf2isYYosfJEUXvDMAlxvP+Tb1RT0JA"
    "dsSOmgTn+ADYeSOlEq1kvAY+5PCn2/qpMxe5xkXsLrydFxdXaKwEB3fH6ZLGEE2lKKmgMGFqRw9kAvRcDpD44ki3AxBNSxsA8TO6"
    "///8QFXaJ+f7x2jaBZKJgzl+iiez7tiy6V3tuHX0jhqdjaEKxl1/WKM3jfe/oPdkznpZLV2WC7tX95flytWvvfuNy1Jh+8q+PNlv"
    "XL3MrbUbdSr+mgIqFLuz6Xw0cS2s+IffXdYKH0qF3fUruwHtWGhPKNt+Dm3b99bODnzs7tr2OhZAvaht/dqDbtbX4cUlr2xB11v0"
    "Rb5SX2zrpdYLgp+Ph9+5LxnTlc2LRPX16jDCNpoWLG0ARgzl7htvz97XfrF/Db5PTBBKwON1+JeY+kuo8BzeHzXhr/0SvmF/99w0"
    "wU4fVe1gpUHVDu5r9cb5QeP8tH4PYtbFeaP1Fb21VoQBlLtv1X4+kkDAd4Aon0v5ysNXdPu2ubzDo5Pm/bvzxv3BaV20/vg62LL7"
    "aCBv15v3hjmEnY0Jjw0JfsCoGH2BofEvMD5mrza0rx3Y/v5ja7NS/99fVvNXL+Ev9U/tihowJiDiB0d4sU/fD+q8/B6VtzgpiLBc"
    "PDB/Yau/o52MiIGzgaYuY7N5VfsnTEVYJkB33Dbh/lWND/Y5gfteTAX+3CP0c1m+9DAYfjsMpVrn8IH30/fmI7zyFY/u6TU9ODs6"
    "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"
)}
T_FLUG_B64 = (
    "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"
    "Pcs0vBAPphS64Jp98Dj4NIuOc/AlThU1YJ87Y6zTjdR1Z3JUt+So2GKWdlzVI+mRcbBf0H//SFxXXKUumgn9s2a/dtm7eHunLWYi"
    "UMTnINTuoULZR1etG1EiICDSKLEgUR1vFh4WWQ8FAatQJxwDiyEY6cubokfsgM4fgS95DDnnywVMmCAvdiAHljsrXDqY2YHvMXRC"
    "PpyhhHLtxs0lqDrueMy5M8I3ARC/PZlz2vGg5SWnHF6VsQBRFV7MwU8DeVOb6uXtTKEfdKMRP07xcp72CR8jwf3uu4fU4vTyptF5"
    "12jiuxYPuJMkl/2CqvfRcg36Eo8OzHjPCwQneyer7oJw6XD9wUiggd4ioM6sU1Dei4dQOEKKzHsqnGbAzyk2cVP780kq0kX9eiOO"
    "+5ItvwckMvWGqyUumP/ucOqEEIvRefZIeZZER5lgIuxdvOEjNnVSJiqmoDjhga4npDszxF1Q+i4uG6fgJl+uSDxPkXqDIvGkBB7I"
    "bMUcKZNALL4qvBv6RE/d4OMUYmEuH6hQM2gdTWAFoS+2xmi7hDpFGyQEqkSZWwOwR4M4XUeMesMeceYO7/bhqhkjhyu2NBLDdZzM"
    "fomMIKGgMzlHZL6RNFfZnaMpuaFzlMbD3ZK8V6dtpyaezSmQuiZu/8v7/iKZUf6hX/Juv/gt/4jP4iq/uHgv/9AveXFf/IY/xLby"
    "K/bGnoOS+ooSNes2URzbnBWCo81LvIGNOE41+eBHFhhhr8RbCEqJ1AMKm5UvaQhbV29VR7rij2XyineJriqXqIUai+3bLuiuOwTL"
    "BHFPnvmBJ8jDr+CRPHupq4K9uCDDjBqE6SFAszXChx3mdNyE+2joUgFnMMfnr9Q7YMX5bISf9aXHx/bDMcQc6HUK2ND7KLUcLzuz"
    "fj0OyP8JZ5o9hEk8XYyiUnrUa+G6fBjoy8RrMYlXf+RjZMW4GbUaDZaJZ8boTSAgUy7OH8HmeuG8OBpoMq1tgW8brYICGFE1PasV"
    "Bpzc8OW7Pliofq92IurRtWOjmMBEjzluriZ63Vzn2R2+U0YpfXnMstPwkLtQrsB/mtSyPBvK6lWPEiXiJamCudFsnPbY6dVNu6d/"
    "Z7CzzlVr3Z9rRnHMg+EUpqxOhyzk43BLe+FNIQJRgQB4K3HmEPOnOHQWPteNZMqhANrHx8Ake/t1oaMB9KYrqZpygAo0RBNRJdOj"
    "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"
    "mICFU6Cb6h+JwBrB2LKR+x9RfRzQ"
)


class Stop(Exception):
    pass


def schlaf(s):
    (SCHLAF or time.sleep)(s)


def uhr():
    return (UHR or time.monotonic)()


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
    raw = zlib.decompress(base64.b64decode("".join(NEU_B64[n])))
    if stand(raw) != ENDE[n]:
        raise Stop("STOP eingebettete Datei %s beschaedigt" % n)
    return raw


def fest_pfad(root, n):
    return os.path.join(os.path.dirname(os.path.abspath(root)), n) if n == "fullcheck.sh" else os.path.join(root, n)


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


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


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


def berechne(root):
    """-> Plan {name: (pfad, alt_raw, neu_raw, schon)}. Hash-Guard fuer die festen Dateien (nur lesen) und fuer acars_wetter.py."""
    plan = {}
    for n, soll in FEST.items():
        raw = lesen(os.path.join(root, n))
        if raw is None or stand(raw) != soll:
            raise Stop("STOP Hash-Guard: %s fehlt oder ist nicht der erwartete Stand (%s...). Nichts geschrieben." % (n, soll[0][:16]))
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
    return plan


def api_pruefen(j):
    """/api/acars: wetter mit Tabelle luftfahrt_kuerzel (aus der Datenbank), Abschnitt flug und EDDN-Pistenfeldern? -> Liste Fehler."""
    w = j.get("wetter")
    if not isinstance(w, dict) or not isinstance(w.get("zeilen"), list) or "kopf" not in w:
        return ["/api/acars wetter fehlt oder ist kaputt"]
    f = []
    kz, fl, ep = w.get("kuerzel"), w.get("flug"), w.get("eddn_piste")
    if not isinstance(kz, dict):
        f.append("/api/acars wetter.kuerzel fehlt")
    elif kz.get("quelle") != "datenbank" or kz.get("n") != N_KZ or kz.get("soll") != N_KZ or kz.get("tabelle") != "luftfahrt_kuerzel":
        f.append("Tabelle luftfahrt_kuerzel nicht vollstaendig aus der Datenbank gelesen: %s" % str(kz)[:120])
    if not isinstance(fl, dict) or not isinstance(fl.get("zeilen"), list) or fl.get("ruhe") != RUHE or not isinstance(fl.get("n"), int) or fl.get("aktiv") is not True:
        f.append("/api/acars wetter.flug fehlt oder ist unerwartet: %s" % str(fl)[:120])
    else:
        if len(fl["zeilen"]) > 3 or (fl["n"] == 0) != (len(fl["zeilen"]) == 0):
            f.append("wetter.flug: Zeilenzahl passt nicht (n=%s, Zeilen=%d)" % (fl["n"], len(fl["zeilen"])))
        for z in fl["zeilen"]:
            ok = (isinstance(z, dict) and z.get("lvl") in ("rot", "orange", "gelb") and isinstance(z.get("t"), str) and z["t"].strip() and isinstance(z.get("d"), str)
                  and not re.search(r"\b(?:CLSD|SIGMET|EMBD|NOTAM|AIRSPACE|RWY)\b", z["t"]))
            if not ok:
                f.append("wetter.flug Zeile unerwartet: %s" % str(z)[:120])
                break
    if not isinstance(ep, list):
        f.append("/api/acars wetter.eddn_piste fehlt")
    else:
        for e in ep:
            ok = (isinstance(e, dict) and e.get("quelle") in ("ATIS", "METAR", "SNOWTAM") and e.get("lvl") in ("", "gelb") and isinstance(e.get("text"), str)
                  and e["text"].startswith("Flughafen N\u00fcrnberg \u00b7 ") and isinstance(e.get("ts"), (int, float)))
            if not ok:
                f.append("eddn_piste Eintrag unerwartet: %s" % str(e)[:120])
                break
    return f


def endpruefung(vorher, root, vorher_kachel=False):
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
        info.append("  Nachher %-26s %s" % (p, " ".join(codes)))
        if ok:
            bodies[p] = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif not ok and (vorher.get(p) == "200" or p in ("/adsb", API_AC) or vorher.get(p) is None):
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    if bodies.get(API_AC) is not None:
        j = json_von(bodies[API_AC].encode("utf-8"))
        fehler.extend(api_pruefen(j))
        w = j.get("wetter") if isinstance(j.get("wetter"), dict) else {}
        kz = w.get("kuerzel") if isinstance(w.get("kuerzel"), dict) else {}
        fl = w.get("flug") if isinstance(w.get("flug"), dict) else {}
        info.append("  /api/acars: Kuerzel-Tabelle %s (%s/%s), Flug-Warnungen aktiv %s, Kachel-Zeilen %d, EDDN-Pistenzeilen %d" % (
            kz.get("quelle"), kz.get("n"), kz.get("soll"), fl.get("n"), len(w.get("zeilen") or []), len(w.get("eddn_piste") or [])))
        for z in (fl.get("zeilen") or [])[:3]:
            if isinstance(z, dict):
                info.append("    %s %s" % (z.get("punkt", ""), str(z.get("t"))[:150]))
        if not fl.get("zeilen"):
            info.append("    \U0001f7e2 %s" % fl.get("ruhe"))
    if bodies.get("/adsb") is not None:
        da = 'id="acWetter"' in bodies["/adsb"]
        ab = "Flugwetter &amp; Sperrungen" in bodies["/adsb"]
        info.append("  /adsb Datalink-Kachel (acWetter): %s, Abschnitt Flugwetter & Sperrungen: %s" % ("da" if da else "nicht da", "da" if ab else "nicht da"))
        if vorher_kachel and not da:
            fehler.append("/adsb Kachel-Zeile fehlt (vorher da)")
        if not ab:
            fehler.append("/adsb: Abschnitt Flugwetter & Sperrungen fehlt")
    return fehler, info


def fest_stand(root):
    out = {}
    for n in list(FEST) + list(FEST_INFO):
        raw = lesen(fest_pfad(root, n))
        out[n] = stand(raw) if raw is not None else None
    return out


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = time.time()
    plan = berechne(root)
    fest0 = fest_stand(root)
    for n in list(FEST) + list(FEST_INFO):
        f = fest0.get(n)
        ausgabe("%-24s unveraendert (%s)" % (n, "fehlt" if f is None else ("Soll %s... ok" % FEST[n][0][:8] if FEST.get(n) == f else "sha %s, nur Info" % f[0][:16])))
    for n in DATEIEN:
        p, alt, neu, schon = plan[n]
        ausgabe("%-24s %s/%d -> %s/%d%s" % (n, stand(alt)[0][:16], stand(alt)[1], stand(neu)[0][:16], stand(neu)[1], " (schon)" if schon else ""))
    if all(plan[n][3] for n in DATEIEN):
        ausgabe("bereits angewandt: %s hat schon den neuen Stand (%s) - nichts geschrieben, kein Neustart." % (MOD, V_NEU))
        if live and not dry:
            fehler, info = endpruefung({}, root, False)
            for z in info:
                ausgabe(z)
            if fehler:
                for f in fehler:
                    ausgabe("  Hinweis: " + f)
                ausgabe("  Dateien sind neu, aber die Pruefung ist auffaellig - falls der Dienst noch alten Code laeuft: sudo systemctl restart %s" % D_DASH)
                return 2
        return 0
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (", ".join(n for n in DATEIEN if not plan[n][3]), D_DASH))
        return 0
    rueck = {}
    meta0 = {}
    for n in DATEIEN:
        meta0[n] = meta(plan[n][0])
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
            if meta(p) != meta0[n]:
                raise OSError("Besitzer/Rechte veraendert: %s" % n)
            ausgabe("geschrieben %s sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o" % ((n, ENDE[n][0], ENDE[n][1]) + meta(p)))
    except Exception as exc:
        zurueck_dateien()
        raise Stop("STOP Schreiben fehlgeschlagen (%s: %s) - zurueckgesetzt" % (type(exc).__name__, exc))
    if not live and not kein:
        kein = True
        ausgabe("--basis ist nicht das Live-Verzeichnis: kein Neustart (nur Dateien)")
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart %s" % D_DASH)
        return 0
    vorher, lage0, vorher_kachel = {}, ("000", "{}"), False
    if live:
        ausgabe("Vorher:")
        for p in SEITEN + APIS:
            c, b = hole(p, 15)
            vorher[p] = c
            if p == "/adsb" and c == "200":
                vorher_kachel = b'id="acWetter"' in (b if isinstance(b, (bytes, bytearray)) else str(b).encode("utf-8"))
            ausgabe("  Vorher  %-26s %s" % (p, c))
        s = unit_snap()
        ausgabe("  Vorher  %s %s NRestarts %s" % (D_DASH, s.get("ActiveState"), s.get("NRestarts")))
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
        fehler, info = endpruefung(vorher, root, vorher_kachel)
        for z in info:
            ausgabe(z)
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
        ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lage1[0], lage0[0], "veraendert" if "Lage veraendert" in fehler else "unveraendert"))
        zj = journal_dash(seit)
        if zj is None:
            ausgabe("  Journal %s nicht lesbar" % D_DASH)
            fehler.append("Journal nicht lesbar (acarsWetter-Start nicht pruefbar)")
        else:
            tb = [z for z in zj if "Traceback" in z]
            af = [z for z in zj if "acarsWetter FEHLER" in z]
            ak = [z for z in zj if z.startswith("acarsWetter aktiv:")]
            ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zj), "Traceback (%d)" % len(tb) if tb else "kein Traceback"))
            for z in (af or ak)[-1:]:
                ausgabe("  " + z[:300])
            if tb:
                fehler.append("Traceback im Journal %s" % D_DASH)
            if af:
                fehler.append("acarsWetter-Fehler im Journal")
            elif not ak:
                fehler.append("acarsWetter aktiv fehlt im Journal")
            else:
                z = ak[-1]
                if V_NEU not in z:
                    fehler.append("Journal nennt nicht %s" % V_NEU)
                if ("EDDN-Piste: Kuerzel %d/%d (datenbank)" % (N_KZ, N_KZ)) not in z or ", aktiv" not in z:
                    fehler.append("Kuerzel-Tabelle/EDDN-Piste beim Start nicht aktiv: %s" % z[-160:])
                if not re.search(r"Flugwetter: SIGMET/NOTAM [A-Z/]+, \d+ aktiv, aktiv", z):
                    fehler.append("SIGMET/NOTAM beim Start nicht aktiv: %s" % z[-160:])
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


def _kz_vor(root, ziel):
    """Tabelle luftfahrt_kuerzel der Live-Datenbank NUR LESEND (mode=ro + immutable=1: legt nie *.db-wal/*.db-shm an und liest sie nicht) in eine kleine Temp-Datenbank uebernehmen. -> Zeilenzahl oder None."""
    try:
        p = os.path.join(root, "lagezentrum.db")
        if not os.path.isfile(p):
            return None
        src = sqlite3.connect("file:%s?mode=ro&immutable=1" % p, uri=True, timeout=5)
        try:
            sql = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='luftfahrt_kuerzel'").fetchone()
            if not sql:
                return None
            rows = src.execute("SELECT kuerzel, kategorie, deutsch, norm, aktualisiert FROM luftfahrt_kuerzel").fetchall()
        finally:
            src.close()
        dst = sqlite3.connect(ziel)
        try:
            with dst:
                dst.execute(sql[0])
                dst.executemany("INSERT INTO luftfahrt_kuerzel (kuerzel, kategorie, deutsch, norm, aktualisiert) VALUES (?, ?, ?, ?, ?)", rows)
        finally:
            dst.close()
        return len(rows)
    except Exception:
        return None


def _modultests(tmp, q, root):
    """Neues Modul gegen den Live-Stand in eigenem flachem Temp-Verzeichnis (ohne Datenbank-Dateien): FLTEST (SIGMET/NOTAM/Regionen/Negativfaelle/VALID/Ruhezeile/EDDN-Regression/Tabelle)."""
    md = os.path.join(tmp, "mod")
    os.makedirs(os.path.join(md, "alt"))
    with open(os.path.join(md, MOD), "wb") as h:
        h.write(neu_daten(MOD))
    shutil.copy2(q[MOD][0], os.path.join(md, "alt", MOD))
    for n in ("database.py", "acars_kachel.py", "acars_klar.py", "eddn_atis.py"):
        if os.path.isfile(os.path.join(root, n)):
            shutil.copy2(os.path.join(root, n), os.path.join(md, n))
    if not os.path.isfile(os.path.join(md, "database.py")):
        raise Stop("STOP database.py fehlt in %s (Selbsttest braucht sie, nur lesend)" % root)
    shutil.copy2(os.path.join(md, "database.py"), os.path.join(md, "alt", "database.py"))
    nvor = _kz_vor(root, os.path.join(md, "kz_vor.db"))
    ausgabe("  Live-Tabelle luftfahrt_kuerzel (nur lesend, ohne -wal/-shm, kopiert): %s" % ("%d Eintraege" % nvor if nvor is not None else "nicht lesbar - nur synthetische 80er-Tabelle getestet"))
    with open(os.path.join(md, "t_flug.py"), "wb") as h:
        h.write(zlib.decompress(base64.b64decode("".join(T_FLUG_B64))))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    laeufe = [(["-W", "error", os.path.join("alt", MOD)], "acarsWetter ok (%s:" % V_ALT, "%s alt" % MOD, None),
              (["-W", "error", MOD], "acarsWetter ok (%s:" % V_NEU, "%s neu" % MOD, None),
              (["-W", "error", "t_flug.py"], "FLTEST:", "SIGMET/NOTAM/Regionen/Negativfaelle/VALID/Ruhezeile/EDDN-Regression/Tabelle", "FLTEST:")]
    for args, merk, label, zaehl in laeufe:
        try:
            r = subprocess.run([sys.executable] + args, cwd=md, capture_output=True, text=True, timeout=600, env=env)
            out, rc = (r.stdout or "") + (r.stderr or ""), r.returncode
        except subprocess.TimeoutExpired:
            out, rc = "Zeitueberschreitung", 1
        m = re.search(r"FLTEST: (\d+) Pruefungen, (\d+) Fehler", out) if zaehl else None
        _ck(rc == 0 and merk in out and (m is None or m.group(2) == "0"), "%s: %s" % (label, out[-900:]))
        if m:
            _R.n += int(m.group(1))
        z = [x for x in out.splitlines() if x.startswith(("FLTEST:", "  FEHLER", "  Live-Tabelle", "geaenderte")) or merk in x] or out.strip().splitlines()[-1:] or ["-"]
        for x in z[-6:]:
            ausgabe("  %s: %s" % (label, x[:300]))


def _eigene(root):
    p = os.path.join(root, MOD)
    return [f for f in os.listdir(root) if f.startswith(MOD + ".bak-" + KENNUNG)] if os.path.isdir(root) else []


def _live_sim(tmp, q, root, mode):
    """Eine komplette Live-Anwendung mit simuliertem Dienst. -> (rc, ausgabe, Aufrufe, Datei-sha)"""
    global HOLE, RUN, SCHLAF, UHR
    ziel = os.path.join(tmp, "live_" + mode)
    shutil.rmtree(ziel, ignore_errors=True)
    os.makedirs(ziel)
    shutil.copy2(q[MOD][0], os.path.join(ziel, MOD))
    for n in FEST:
        shutil.copy2(os.path.join(root, n), os.path.join(ziel, n))
    st = {"pid": 100, "calls": [], "restarts": 0, "t": 0.0}
    modp = os.path.join(ziel, MOD)

    def neu():
        return stand(lesen(modp)) == ENDE[MOD]

    def fake_run(cmd, timeout=15):
        st["calls"].append(list(cmd))
        name = os.path.basename(cmd[0])
        if name == "systemctl" and cmd[1] == "show":
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=active\nSubState=running\nNRestarts=0\n" % (st["pid"], st["pid"])
        if name in ("systemctl", "sudo") and "restart" in cmd:
            st["restarts"] += 1
            if mode == "norestart" and st["restarts"] <= 2:
                return 1, ""
            st["pid"] += 1
            return 0, ""
        if name == "journalctl":
            if neu():
                z = ["acarsWetter aktiv: acarsWetter ok (%s: 7700-Sperre); acarsWetter: 7700-Sperre, Standort GPS, Ring 12 Werte, Kachel-Zeile ja"
                     " \u00b7 EDDN-Piste: Kuerzel %d/%d (%s), Quellen ATIS/METAR/SNOWTAM, aktiv" % (V_NEU, N_KZ if mode != "kzteil" else N_KZ_ALT, N_KZ, "datenbank")
                     + " \u00b7 Flugwetter: SIGMET/NOTAM EDDN/EDMM/EDGG/EDDF/EDDM/EDDP, 0 aktiv, aktiv; Sicherung ok"]
                if mode == "traceback":
                    z.append("Traceback (most recent call last):")
                if mode == "journalfehler":
                    z = ["acarsWetter FEHLER: ValueError: x"]
                return 0, "\n".join(z)
            return 0, "acarsWetter aktiv: acarsWetter ok (%s: 7700-Sperre); EDDN-Piste: Kuerzel 80/80 (datenbank), aktiv" % V_ALT
        raise RuntimeError("unerwartet")

    def api(nw):
        w = {"kopf": "Wetter & Lage aus Datalink (6 h) \u00b7 0 Werte", "zeilen": [], "eddn_piste": [],
             "kuerzel": {"tabelle": "luftfahrt_kuerzel", "quelle": "datenbank", "n": N_KZ if nw else N_KZ_ALT, "soll": N_KZ if nw else N_KZ_ALT}}
        if nw and mode != "keinflug":
            w["flug"] = {"zeilen": [], "n": 0, "mehr": 0, "ruhe": RUHE, "punkt_ruhe": "\U0001f7e2", "rot": False, "auf": False, "aktiv": True}
        if nw and mode == "kzteil":
            w["kuerzel"]["n"] = N_KZ_ALT
        return json.dumps({"wetter": w}).encode("utf-8")

    def fake_hole(p, timeout=8):
        nw = neu() and st["restarts"] > 0
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/adsb":
            if mode == "adsb500" and nw:
                return "500", b"x"
            return "200", b'<div id="acWetter"></div>' + (b"Flugwetter &amp; Sperrungen" if nw and mode != "keinabschnitt" else b"")
        if p.startswith("/api/acars"):
            return "200", api(nw)
        if p == "/api/lage_grund":
            lg = "gelb" if (mode == "lage" and nw) else "gruen"
            return "200", json.dumps({"lage": lg, "jetzt": {"text": "x"}}).encode("utf-8")
        return "200", b"ok"

    def fake_uhr():
        st["t"] += 1.0
        return st["t"]
    alt = (HOLE, RUN, SCHLAF, UHR)
    HOLE, RUN, SCHLAF, UHR = fake_hole, fake_run, (lambda s: None), fake_uhr
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            try:
                rc = anwenden(ziel, False, False, True, boot_max=5)
            except Stop as exc:
                print(str(exc))
                rc = 2
    finally:
        HOLE, RUN, SCHLAF, UHR = alt
    return rc, buf.getvalue(), st, stand(lesen(modp))[0], ziel


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    t_start = time.time()
    tmp = tempfile.mkdtemp(prefix="apply-asn-")
    ziel = os.path.join(tmp, "basis")
    uid = os.geteuid() if hasattr(os, "geteuid") else -1
    try:
        q = {n: start_kopien(os.path.join(root, n), n) for n in DATEIEN}
        for n in DATEIEN:
            _ck(bool(q[n]), "keine START-Kopie %s (Datei oder *.bak-*) in %s" % (n, root))
        for n, soll in FEST.items():
            raw = lesen(os.path.join(root, n))
            _ck(raw is not None and stand(raw) == soll, "feste Datei %s fehlt oder ist nicht der erwartete Stand" % n)
        if not all(q.values()) or _R.fehler:
            raise Stop("kein START: " + "; ".join(_R.fehler[:3]))
        ausgabe("selftest uid %s, Basis %s, START %s" % (uid, root, os.path.basename(q[MOD][0])))
        neu = neu_daten(MOD)
        _ck(stand(neu) == ENDE[MOD], "eingebettete Datei Hash")
        _ck(stand(lesen(q[MOD][0])) == START[MOD], "START-Hash")
        compile(neu.decode("utf-8"), MOD, "exec")
        _modultests(tmp, q, root)

        def frisch(name="basis", daten=None, owner=None):
            d = os.path.join(tmp, name)
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d)
            for n in DATEIEN:
                with open(os.path.join(d, n), "wb") as h:
                    h.write(lesen(q[n][0]) if daten is None else daten)
                os.chmod(os.path.join(d, n), 0o644)
            for n in FEST:
                shutil.copy2(os.path.join(root, n), os.path.join(d, n))
            if owner is not None and uid == 0:
                for n in os.listdir(d):
                    os.chown(os.path.join(d, n), owner[0], owner[1])
            return d

        def ruf(*a):
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    rc = main(list(a))
            except Exception as exc:
                rc = "EXC %s" % exc
            return rc, buf.getvalue()

        # dry-run schreibt nichts
        d = frisch("dry")
        rc, out = ruf("--basis", d, "--dry-run")
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == START[MOD] and not _eigene(d), "dry-run schreibt nichts: %s" % out[-200:])
        # Anwenden, Besitzer/Rechte, Backup, Idempotenz (eigener Besitzer und - unter root - fremder Besitzer)
        for name, owner in (("a", None), ("b", (1234, 1234))):
            d = frisch(name, owner=owner)
            p = os.path.join(d, MOD)
            m0 = meta(p)
            fest0 = fest_stand(d)
            rc, out = ruf("--basis", d)
            _ck(rc == 0, "%s: rc %s %s" % (name, rc, out[-300:]))
            _ck(stand(lesen(p)) == ENDE[MOD] and meta(p) == m0, "%s: Endstand + Besitzer/Rechte %s" % (name, meta(p)))
            b = _eigene(d)
            _ck(len(b) == 1 and stand(lesen(os.path.join(d, b[0]))) == START[MOD] and meta(os.path.join(d, b[0]))[:2] == m0[:2], "%s: Backup %s" % (name, b))
            _ck(fest_stand(d) == fest0, "%s: feste Dateien unveraendert" % name)
            rc, out = ruf("--basis", d)
            _ck(rc == 0 and "bereits angewandt" in out and len(_eigene(d)) == 1, "%s: Idempotenz" % name)
            _ck(not [f for f in os.listdir(d) if f.endswith("-tmp")], "%s: keine Temp-Reste" % name)
        ausgabe("  Anwenden/Idempotenz/Rechte geprueft (fremder Besitzer unter root: %s)" % ("ja" if uid == 0 else "nein, nur eigener"))
        # Hash-Guard: acars_wetter.py, dashboard.py, acars_kachel.py jeweils veraendert -> STOP, nichts geschrieben
        d = frisch("g1", daten=lesen(q[MOD][0]) + b"\n# x\n")
        rc, out = ruf("--basis", d)
        _ck(rc == 2 and "Hash-Guard" in out and not _eigene(d) and lesen(os.path.join(d, MOD)).endswith(b"# x\n"), "Guard acars_wetter.py")
        for fn in FEST:
            d = frisch("g_" + fn)
            with open(os.path.join(d, fn), "ab") as h:
                h.write(b"\n")
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "Hash-Guard" in out and fn in out and stand(lesen(os.path.join(d, MOD))) == START[MOD] and not _eigene(d), "Guard %s" % fn)
        d = frisch("g3")
        os.remove(os.path.join(d, "acars_kachel.py"))
        rc, out = ruf("--basis", d)
        _ck(rc == 2 and "Hash-Guard" in out, "Guard fehlende acars_kachel.py")
        # Rollback beim Schreiben (kaputter Endstand)
        global schreibe
        orig = schreibe
        try:
            z = {"n": 0}

            def wr(pp, daten):
                z["n"] += 1
                orig(pp, (daten + b"# kaputt\n") if z["n"] == 1 else daten)
            schreibe = wr
            d = frisch("rb", owner=(1234, 1234))
            m0 = meta(os.path.join(d, MOD))
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "zurueckgesetzt" in out and stand(lesen(os.path.join(d, MOD))) == START[MOD] and meta(os.path.join(d, MOD)) == m0, "Rollback Schreiben rc %s %s" % (rc, out[-200:]))
        finally:
            schreibe = orig
        # simulierter Live-Lauf: ok + alle Fehlerfaelle -> Rollback + Neustart
        rc, out, st, sha, zd = _live_sim(tmp, q, root, "ok")
        neustarts = [c for c in st["calls"] if "restart" in c]
        _ck(rc == 0 and sha == ENDE[MOD][0] and len(neustarts) == 1 and all(c[-1] == D_DASH for c in neustarts), "Live ok: rc %s, Neustarts %d: %s" % (rc, len(neustarts), out[-400:]))
        _ck("Lage /api/lage_grund 200 (vorher 200): unver" in out and "kein Traceback" in out and "Flugwetter & Sperrungen: da" in out and ("%d/%d" % (N_KZ, N_KZ)) in out, "Live ok: Ausgabe %s" % out[-500:])
        for mode, grund in (("adsb500", "5xx"), ("keinflug", "wetter.flug"), ("traceback", "Traceback"), ("kzteil", "Kuerzel"), ("lage", "Lage veraendert"),
                            ("norestart", "Neustart"), ("keinabschnitt", "Abschnitt"), ("journalfehler", "acarsWetter-Fehler")):
            rc, out, st, sha, zd = _live_sim(tmp, q, root, mode)
            rest = [c for c in st["calls"] if "restart" in c]
            _ck(rc == 2 and sha == START[MOD][0] and "Rollback" in out and grund in out and len(rest) >= 2 and all(c[-1] == D_DASH for c in rest),
                "Live %s: rc %s sha %s Neustarts %d: %s" % (mode, rc, sha[:8], len(rest), out[-350:]))
        # nur erlaubte Befehle
        for cmd in (["systemctl", "restart", "prepper-sdr"], ["rm", "-rf", "/"], ["sudo", "systemctl", "restart", "mesh-bridge"]):
            try:
                lauf(cmd)
                _ck(False, "Befehl haette abgelehnt werden muessen: %s" % cmd)
            except RuntimeError:
                _ck(True, "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for f in _R.fehler:
        print("  FEHLER: " + f[:1200])
    print("selftest: %d Pruefungen, %d Fehler (%.1f s)" % (_R.n, len(_R.fehler), time.time() - t_start), flush=True)
    return 1 if _R.fehler else 0


def venv_umschalten():
    if os.environ.get("SF_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            os.environ["SF_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--apply", action="store_true", help="Standardlauf (gleich wie ohne Option)")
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-acars-sigmet-notam.py")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
