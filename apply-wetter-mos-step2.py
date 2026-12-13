#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-mos-step2.py (Frank 13.12.2026): Schritt 2 der Seite /wetter.
Neu: wetter_page.py (wetterpage-1, HTML/CSS/JS der 4 Kacheln + 433-MHz-Sensorliste, Option 1: Median + Ausreisser-Schutz).
Geaendert: dashboard.py (nur Block wetterPage vor dem Programmende eingefuegt: Menue-Eintrag Wetter nach Umwelt, wetter_mos.install,
GET /wetter, GET /api/wetter (Hintergrund-Takt 60 s, sofortige Antwort, Offline-Cache), POST /api/wetter/reset (nur eigene Seite), relStop),
/home/fmg/fullcheck.sh (nur DASH_SHA16/DASH_BYTES auf den neuen dashboard.py-Stand, damit es bei 100/100 bleibt).
Unveraendert und per Hash-Guard geprueft: wetter_mos.py, acars_wetter.py, flugfunk.py, adsb_erweitert.py, database.py; Lage-Ampel / unberuehrt.
Aufruf: sudo python3 apply-wetter-mos-step2.py --selftest && sudo python3 apply-wetter-mos-step2.py
Optionen: --basis DIR, --fullcheck DATEI, --kein-neustart. Neustart nur prepper-dashboard; bei jedem Fehler Komplett-Rollback aller 3 Dateien + Neustart."""
import base64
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
import zlib

sys.dont_write_bytecode = True

KENNUNG = "wetter-mos-step2"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SF_BOOT_MAX") or 240)
V_PAGE = "wetterpage-1"

DASH_ALT = ("7978b1d5ef3c8035460d862acb9d6107a2a6c0c80c50ee70620a81873f9e26ce", 1593668)
DASH_NEU = ("306088c8ee08b4a9130b907e372f59f82d6e906404230337b73d7fbddaa4482b", 1604474)
WP_NEU = ("33c81faaffb8e8ece37934a306d4b22967f58d7b3fd7943a082ea17da520a406", 22493)
FC_ALT = ("392f2293bcc1389e7c19923adf53d46a4a1d3b642b969d79740b6f579bd153ec", 99411)
FC_NEU = ("97dd8e9dfbc944e40e0e3fb291afdc854ffe7b778357f8a4435de885600149a2", 99411)
FEST = {"wetter_mos.py": ("9e33bd7f3ddbef57181b14ff7d98fca3ff3c97395c0c04a3b40024b46888f574", 69954),
        "acars_wetter.py": ("36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724", None),
        "flugfunk.py": ("be2bb336a1f077886b8469c27bc262bbefd178878808cde80b21f6f57fa6cc63", None),
        "adsb_erweitert.py": ("5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6", None),
        "database.py": ("8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3", None)}
ANKER = b'\nif __name__ == "__main__":\n    # sourceWatch final\n'
FC_ERSATZ = ((b'DASH_SHA16="${FC_DASH_SHA16:-7978b1d5ef3c8035}"', b'DASH_SHA16="${FC_DASH_SHA16:-306088c8ee08b4a9}"'),
             (b'DASH_BYTES="${FC_DASH_BYTES:-1593668}"', b'DASH_BYTES="${FC_DASH_BYTES:-1604474}"'))
SEITEN = ["/", "/umwelt", "/adsb", "/wetter", "/api/wetter", "/api/lage_grund"]
VORHER = ["/", "/umwelt", "/adsb", "/api/lage_grund"]
START_ZEILE = "wetterMos aktiv"

WP_B64 = (
    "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",)
BLOCK_B64 = (
    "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",
    "3c7MNBE+Nz8NHVgg9Q8p9/4LdXq7uw==",)

RUN = None      # Testhaken: subprocess
HOLE = None     # Testhaken: HTTP
SCHLAF = None   # Testhaken: sleep
SCHREIB_FEHLER = None   # Testhaken: Dateiname, bei dem das Schreiben scheitert
OUT = []
STILL = False   # Selbsttest: Ausgaben der Probelaeufe nur sammeln


def ausgabe(t):
    OUT.append(t)
    if not STILL:
        print(t, flush=True)


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def lesen(p):
    with open(p, "rb") as f:
        return f.read()


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def wp_inhalt():
    return zlib.decompress(base64.b64decode("".join(WP_B64)))


def block_inhalt():
    return zlib.decompress(base64.b64decode("".join(BLOCK_B64)))


def dash_neu(alt):
    if alt.count(ANKER) != 1:
        raise RuntimeError("Anker fuer den Block wetterPage nicht genau 1x in dashboard.py")
    return alt.replace(ANKER, b"\n" + block_inhalt() + ANKER.lstrip(b"\n"), 1)


def fc_neu(alt):
    for a, b in FC_ERSATZ:
        if alt.count(a) != 1:
            raise RuntimeError("fullcheck.sh: Zeile %s nicht genau 1x" % a[:20].decode())
        alt = alt.replace(a, b, 1)
    return alt


def fc_pfad(basis, fc=None):
    if fc:
        return fc
    return os.path.join(os.path.dirname(os.path.abspath(basis)), "fullcheck.sh")


def schreiben_atomar(p, daten, m):
    """Temp-Datei im selben Verzeichnis, fsync, Besitzer/Rechte setzen, os.replace."""
    d = os.path.dirname(os.path.abspath(p))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(p) + ".tmp-" + KENNUNG + "-", dir=d)
    try:
        if SCHREIB_FEHLER and os.path.basename(p) == SCHREIB_FEHLER:
            raise OSError("Testfehler beim Schreiben von %s" % p)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(daten)
            f.flush()
            os.fsync(f.fileno())
        if os.geteuid() == 0:
            os.chown(tmp, m[0], m[1])
        os.chmod(tmp, m[2])
        os.replace(tmp, p)
        tmp = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    if lesen(p) != daten or (os.geteuid() == 0 and meta(p) != m) or meta(p)[2] != m[2]:
        raise RuntimeError("Nachpruefung %s fehlgeschlagen" % p)


def plan(basis, fc=None):
    """-> dict(status: 'neu'|'fertig'|'stop', grund, ...). Liest nur."""
    dp, wp, fp = os.path.join(basis, "dashboard.py"), os.path.join(basis, "wetter_page.py"), fc_pfad(basis, fc)
    try:
        for n, (h, b) in FEST.items():
            p = os.path.join(basis, n)
            if not os.path.isfile(p):
                return {"status": "stop", "grund": "%s fehlt" % n}
            x = lesen(p)
            if sha256(x) != h or (b is not None and len(x) != b):
                return {"status": "stop", "grund": "%s weicht ab (%s/%d, Soll %s...)" % (n, sha256(x)[:16], len(x), h[:8])}
        if not os.path.isfile(dp):
            return {"status": "stop", "grund": "dashboard.py fehlt"}
        if not os.path.isfile(fp):
            return {"status": "stop", "grund": "fullcheck.sh fehlt (%s)" % fp}
        d, f = lesen(dp), lesen(fp)
        hd, hf = (sha256(d), len(d)), (sha256(f), len(f))
        w = lesen(wp) if os.path.exists(wp) else None
        hw = (sha256(w), len(w)) if w is not None else None
        if hd == DASH_NEU and hf == FC_NEU and hw == WP_NEU:
            return {"status": "fertig", "grund": "schon angewendet"}
        if hd != DASH_ALT:
            return {"status": "stop", "grund": "dashboard.py weicht ab (%s/%d, Soll %s.../%d)" % (hd[0][:16], hd[1], DASH_ALT[0][:8], DASH_ALT[1])}
        if hf != FC_ALT:
            return {"status": "stop", "grund": "fullcheck.sh weicht ab (%s/%d, Soll %s.../%d)" % (hf[0][:16], hf[1], FC_ALT[0][:8], FC_ALT[1])}
        if w is not None:
            return {"status": "stop", "grund": "wetter_page.py existiert schon mit anderem Inhalt (%s)" % hw[0][:16]}
        dn, fn, wn = dash_neu(d), fc_neu(f), wp_inhalt()
        if (sha256(dn), len(dn)) != DASH_NEU or (sha256(fn), len(fn)) != FC_NEU or (sha256(wn), len(wn)) != WP_NEU:
            return {"status": "stop", "grund": "Neubau ergibt nicht den geprueften Stand"}
        compile(dn, dp, "exec")
        compile(wn, wp, "exec")
        return {"status": "neu", "grund": "", "dp": dp, "wp": wp, "fp": fp, "dn": dn, "fn": fn, "wn": wn, "d": d, "f": f,
                "md": meta(dp), "mf": meta(fp)}
    except Exception as e:
        return {"status": "stop", "grund": "%s: %s" % (type(e).__name__, e)}


def anwenden(pl, stempel=None):
    """Backups + atomisches Schreiben aller 3 Dateien. Fehler -> Rollback, dann Exception. -> Backup-Pfade."""
    stempel = stempel or time.strftime("%Y%m%d-%H%M%S")
    bd, bf = pl["dp"] + ".bak-%s-%s" % (KENNUNG, stempel), pl["fp"] + ".bak-%s-%s" % (KENNUNG, stempel)
    shutil.copy2(pl["dp"], bd)
    shutil.copy2(pl["fp"], bf)
    for b, m in ((bd, pl["md"]), (bf, pl["mf"])):
        if os.geteuid() == 0:
            os.chown(b, m[0], m[1])
    try:
        schreiben_atomar(pl["wp"], pl["wn"], pl["md"])
        schreiben_atomar(pl["dp"], pl["dn"], pl["md"])
        schreiben_atomar(pl["fp"], pl["fn"], pl["mf"])
    except Exception:
        rueckbau(pl)
        raise
    return bd, bf


def rueckbau(pl):
    """Alle 3 Dateien auf den Stand vorher (byte-gleich, Besitzer/Rechte gleich). -> Liste Fehler."""
    fehler = []
    for p, alt, m in ((pl["dp"], pl["d"], pl["md"]), (pl["fp"], pl["f"], pl["mf"])):
        try:
            if not os.path.exists(p) or lesen(p) != alt or meta(p) != m:
                schreiben_atomar(p, alt, m)
        except Exception as e:
            fehler.append("%s: %s" % (os.path.basename(p), e))
    try:
        if os.path.exists(pl["wp"]):
            os.unlink(pl["wp"])
    except Exception as e:
        fehler.append("wetter_page.py: %s" % e)
    return fehler


# ------------------------------------------------------------------ Dienst / HTTP
def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name == "journalctl" or (name == "systemctl" and len(cmd) >= 3 and cmd[1] in ("show", "restart") and cmd[2] == D_DASH)
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def schlaf(s):
    (SCHLAF or time.sleep)(s)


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


def json_von(b):
    try:
        x = json.loads(b.decode("utf-8", "replace") if isinstance(b, bytes) else b)
        return x if isinstance(x, dict) else {}
    except Exception:
        return {}


def unit_snap():
    rc, out = lauf(["systemctl", "show", D_DASH, "-p", "MainPID", "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestamp"], timeout=10)
    d = {}
    for z in (out or "").splitlines():
        if "=" in z:
            k, v = z.split("=", 1)
            d[k] = v.strip()
    return d


def neustart():
    vor = unit_snap()
    rc, _ = lauf(["systemctl", "restart", D_DASH], timeout=120)
    nach = unit_snap()
    ausgabe("restart %s rc %d" % (D_DASH, rc))
    if rc != 0 or nach.get("ActiveState") not in ("active", "activating", "reloading"):
        return False
    if vor.get("MainPID") not in (None, "", "0") and vor.get("MainPID") == nach.get("MainPID") and vor.get("ActiveEnterTimestamp") == nach.get("ActiveEnterTimestamp"):
        return False
    return True


def warten_loading(dauer):
    t0 = time.time()
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200" and json_von(body).get("loading") is False:
            return time.time() - t0, True
        if time.time() - t0 >= dauer:
            return time.time() - t0, False
        schlaf(5)


def lage_kern(b):
    d = json_von(b)
    l = d.get("lage") if isinstance(d.get("lage"), dict) else {}
    return (l.get("text"), l.get("color"))


def pruefen_nachher(seit, lage_vor):
    fehler = []
    codes = {}
    for p in SEITEN:
        c, b = hole(p, 10)
        codes[p] = (c, b)
        ausgabe("  Nachher %-26s %s" % (p, c))
        if c != "200":
            fehler.append("%s HTTP %s" % (p, c))
    c, b = codes["/wetter"]
    s = b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)
    n_k = s.count('class="card wp"')
    if c == "200":
        if n_k != 4 or V_PAGE not in s or 'href="/wetter"' not in s:
            fehler.append("/wetter: %d von 4 Kacheln, %s %s" % (n_k, V_PAGE, "da" if V_PAGE in s else "fehlt"))
        else:
            ausgabe("  /wetter: 4 Kacheln, %s, Menue-Eintrag Wetter da" % V_PAGE)
    c, b = codes["/api/wetter"]
    d = json_von(b)
    if c == "200":
        if not all(k in d for k in ("kachel1", "kachel2", "kachel3", "kachel4")) or "Standby" not in (b.decode("utf-8", "replace") if isinstance(b, bytes) else b):
            fehler.append("/api/wetter: kein gueltiges JSON mit kachel1..kachel4 + Standby")
        else:
            k1 = d.get("kachel1") or {}
            ausgabe("  /api/wetter: JSON ok (kachel1..4, Standby), Kachel 1 %s, Modus %s, %d 433-MHz-Sensoren" % (
                "online" if (k1.get("ok") and not k1.get("offline")) else ("Offline-Cache" if k1.get("ok") else "noch kein Stand"),
                (d.get("kachel3") or {}).get("modus", "–"), len((d.get("kachel2") or {}).get("sensoren_433") or [])))
    c, b = codes["/api/lage_grund"]
    lk = lage_kern(b)
    ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lk[0], lage_vor[0], "unveraendert" if lk == lage_vor else "anders (Lage lebt, Lage-Dateien nicht geaendert)"))
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    zeilen = (out or "").splitlines()
    tb = sum(1 for z in zeilen if "Traceback" in z)
    st = [z for z in zeilen if START_ZEILE in z]
    wp = [z for z in zeilen if "wetterPage aktiv" in z]
    ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zeilen), "kein Traceback" if not tb else "%d Traceback" % tb))
    if tb:
        fehler.append("Journal: %d Traceback" % tb)
    if not st or not wp:
        fehler.append("Journal: Startzeile wetterMos/wetterPage fehlt")
    else:
        ausgabe("  " + st[-1][:200])
        ausgabe("  " + wp[-1][:200])
    return fehler


def live(basis, fc=None, kein_neustart=False):
    """Hauptlauf. -> Exit-Code."""
    t0 = time.time()
    for n, (h, b) in FEST.items():
        try:
            ausgabe("%-24s unveraendert (Soll %s... %s)" % (n, h[:8], "ok" if sha256(lesen(os.path.join(basis, n))) == h else "ABWEICHUNG"))
        except Exception:
            pass
    pl = plan(basis, fc)
    if pl["status"] == "fertig":
        ausgabe("ok: schon angewendet (dashboard.py %s, wetter_page.py %s, fullcheck.sh %s) - nichts zu tun" % (DASH_NEU[0][:16], WP_NEU[0][:16], FC_NEU[0][:16]))
        return 0
    if pl["status"] != "neu":
        ausgabe("STOP: %s - nichts geschrieben" % pl["grund"])
        return 2
    lage_vor = (None, None)
    if not kein_neustart:
        ausgabe("Vorher:")
        for p in VORHER:
            c, b = hole(p, 10)
            ausgabe("  Vorher  %-26s %s" % (p, c))
            if c != "200":
                ausgabe("STOP: %s vorher HTTP %s - nichts geschrieben" % (p, c))
                return 3
            if p == "/api/lage_grund":
                lage_vor = lage_kern(b)
    try:
        bd, bf = anwenden(pl)
    except Exception as e:
        ausgabe("FEHLER beim Schreiben (%s) - Rollback: alle 3 Dateien wie vorher" % e)
        return 4
    for n, alt, neu in (("wetter_page.py", None, pl["wn"]), ("dashboard.py", pl["d"], pl["dn"]), ("fullcheck.sh", pl["f"], pl["fn"])):
        ausgabe("%-24s %s -> %s/%d" % (n, ("%s/%d" % (sha256(alt)[:16], len(alt))) if alt is not None else "neu", sha256(neu)[:16], len(neu)))
    ausgabe("Backup %s" % bd)
    ausgabe("Backup %s" % bf)
    ausgabe("geschrieben dashboard.py sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o" % ((sha256(pl["dn"]), len(pl["dn"])) + meta(pl["dp"])))
    ausgabe("geschrieben wetter_page.py sha256 %s bytes %d, Besitzer/Rechte %d:%d %04o (wie dashboard.py)" % ((sha256(pl["wn"]), len(pl["wn"])) + meta(pl["wp"])))
    ausgabe("geschrieben fullcheck.sh sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o, DASH_SHA16 %s / DASH_BYTES %d" % ((sha256(pl["fn"]), len(pl["fn"])) + meta(pl["fp"]) + (DASH_NEU[0][:16], DASH_NEU[1])))
    if kein_neustart:
        ausgabe("--kein-neustart: neuer Stand wirkt erst nach: sudo systemctl restart %s" % D_DASH)
        return 0
    seit = time.time() - 1
    fehler = []
    if not neustart():
        fehler.append("Neustart fehlgeschlagen")
    else:
        ausgabe("Warte auf loading=false (max %d s) ..." % BOOT_MAX_S)
        dt, ok = warten_loading(BOOT_MAX_S)
        if not ok:
            fehler.append("loading=false nicht erreicht (%d s)" % dt)
        else:
            ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt)
            fehler = pruefen_nachher(seit, lage_vor)
    if fehler:
        ausgabe("FEHLER: %s -> Komplett-Rollback aller 3 Dateien + Neustart" % "; ".join(fehler))
        rf = rueckbau(pl)
        ausgabe("Rollback: %s" % ("ok, dashboard.py/fullcheck.sh byte-gleich wie vorher, wetter_page.py entfernt" if not rf else "FEHLER " + "; ".join(rf)))
        if neustart():
            dt, ok3 = warten_loading(BOOT_MAX_S)
            ausgabe("  alter Stand laeuft wieder (loading=false: %s)" % ("ja" if ok3 else "nein"))
        else:
            ausgabe("  Neustart nach Rollback fehlgeschlagen - bitte: sudo systemctl restart %s" % D_DASH)
        return 5
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, time.time() - t0))
    return 0


# ------------------------------------------------------------------ Selbsttest
class _Ck:
    def __init__(self):
        self.n, self.f = 0, []

    def __call__(self, bed, txt):
        self.n += 1
        if not bed:
            self.f.append(txt)
            print("  FEHLER: %s" % txt, flush=True)
        return bed


def _snap(basis, fc):
    out = {}
    for n in sorted(os.listdir(basis)):
        p = os.path.join(basis, n)
        if os.path.isfile(p) and (n.endswith(".py") or n.endswith(".sh")):
            out[n] = (sha256(lesen(p)), meta(p))
    if os.path.isfile(fc):
        out["../fullcheck.sh"] = (sha256(lesen(fc)), meta(fc))
    return out


def _eigene(basis):
    return sorted(n for n in os.listdir(basis) if KENNUNG in n or n.startswith("wetter_page") or n == "__pycache__")


def _root_db(basis, vorher):
    return sorted(n for n in os.listdir(basis) if n not in vorher and (n.endswith(".db") or n.endswith("-wal") or n.endswith("-shm")) and os.stat(os.path.join(basis, n)).st_uid == 0)


def _fake_flask():
    import types
    m = types.ModuleType("flask")

    class Response:
        def __init__(self, data, mimetype=None, status=200):
            self.data, self.mimetype, self.status_code = data, mimetype, status

    class _Rq:
        headers, mimetype, host_url = {}, "", "http://127.0.0.1:5000/"

    def jsonify(d):
        return Response(json.dumps(d), "application/json")
    m.Response, m.jsonify, m.request = Response, jsonify, _Rq()
    return m


def _block_ns(basis, kv=True):
    """Fuehrt den Block wetterPage in einem Ersatz-Namensraum aus (ohne Server, ohne Netz, ohne Takt-Faden-Wirkung)."""
    class App:
        def __init__(self):
            self.view_functions, self.after_request_funcs, self.regeln = {}, {None: []}, []

        def add_url_rule(self, rule, ep, fn, methods=None):
            self.view_functions[ep] = fn
            self.regeln.append((rule, tuple(methods or ())))

    def _kv_nav_after(resp):
        return resp

    def require_same_origin(rq, header=None, need_json=False):
        o = rq.headers.get("Origin")
        if o is None or o.rstrip("/") != rq.host_url.rstrip("/"):
            return False
        if header is not None and rq.headers.get(header) != "1":
            return False
        return not need_json or rq.mimetype == "application/json"
    ns = {"__name__": "dashboard_test", "__file__": os.path.join(basis, "dashboard.py"), "app": App(), "_kv_re": re,
          "KV_NAV_RE": re.compile(r'<div class="nav-unify" id="navUnify">((?:<div class="nr">(?:(?!</div>).)*</div>)+)</div>', re.S),
          "KV_NAV_A": re.compile(r"<a\b[^>]*>.*?</a>", re.S), "KV_NAV_OLD": re.compile(r'<div class="nav">(?:(?!</div>).)*</div>', re.S),
          "RS_ITEMS": [("uplinkDetect uplink_state.json", lambda: "x")], "require_same_origin": require_same_origin, "data_store": {},
          "NAV_UNIFY": '<div class="nav-unify" id="navUnify"><div class="nr"><a href="/">Lage</a><a href="/umwelt">Umwelt</a><a href="/adsb">ADSB</a></div></div>'}
    if kv:
        ns["app"].after_request_funcs[None] = [_kv_nav_after]
    code = block_inhalt().decode("utf-8").replace("WPG_START_S = 15\n", "WPG_START_S = 10 ** 6\n", 1)
    exec(compile(code, "wetterPage-Block", "exec"), ns)
    return ns


def _wal_schreiber(db, stop):
    import sqlite3
    try:
        con = sqlite3.connect(db, timeout=5)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS _sim_dienst (t REAL)")
        while not stop.is_set():
            with con:
                con.execute("INSERT INTO _sim_dienst VALUES (?)", (time.time(),))
            time.sleep(0.02)
        con.close()
    except Exception:
        pass


def _daten(r):
    if isinstance(r, tuple):
        r = r[0]
    x = getattr(r, "data", None)
    if isinstance(x, (bytes, str)):
        return x
    return r.get_data()


def selftest(basis, fc=None):
    global RUN, HOLE, SCHLAF, SCHREIB_FEHLER, STILL
    t_start = time.time()
    ck = _Ck()
    fcp = fc_pfad(basis, fc)
    print("selftest uid %d, Basis %s, fullcheck %s, neu wetter_page.py (%s, %d B, sha %s)" % (os.geteuid(), basis, fcp, V_PAGE, WP_NEU[1], WP_NEU[0][:16]), flush=True)
    vorher = _snap(basis, fcp)
    eigene0, dateien0 = _eigene(basis), set(os.listdir(basis))
    pl0 = plan(basis, fc)
    ck(pl0["status"] in ("neu", "fertig"), "Basis: %s" % pl0.get("grund"))
    tmp = tempfile.mkdtemp(prefix="selftest-" + KENNUNG + "-")
    STILL = True
    alte_mods = {k: sys.modules.get(k) for k in ("wetter_mos", "wetter_page", "flask")}
    try:
        quelle_d = lesen(os.path.join(basis, "dashboard.py"))
        if sha256(quelle_d) == DASH_NEU[0]:
            quelle_d = quelle_d.replace(block_inhalt(), b"", 1)
        ck(sha256(quelle_d) == DASH_ALT[0], "Ausgangs-dashboard.py rekonstruierbar")
        quelle_f = lesen(fcp)
        if sha256(quelle_f) == FC_NEU[0]:
            for a, b in FC_ERSATZ:
                quelle_f = quelle_f.replace(b, a, 1)
        ck(sha256(quelle_f) == FC_ALT[0], "Ausgangs-fullcheck.sh rekonstruierbar")

        def frisch(name, owner=None):
            b = os.path.join(tmp, name, "prepper-dashboard")
            if os.path.exists(os.path.dirname(b)):
                shutil.rmtree(os.path.dirname(b))
            os.makedirs(b)
            for n in FEST:
                shutil.copy2(os.path.join(basis, n), os.path.join(b, n))
            with open(os.path.join(b, "dashboard.py"), "wb") as f:
                f.write(quelle_d)
            os.chmod(os.path.join(b, "dashboard.py"), 0o664)
            fp = os.path.join(os.path.dirname(b), "fullcheck.sh")
            with open(fp, "wb") as f:
                f.write(quelle_f)
            os.chmod(fp, 0o755)
            if owner is not None and os.geteuid() == 0:
                for p in [os.path.join(b, n) for n in os.listdir(b)] + [fp]:
                    os.chown(p, owner, owner)
            return b

        # 1) Diff / Inhalt
        dn = dash_neu(quelle_d)
        i = quelle_d.find(ANKER)
        ck(dn[:i + 1] == quelle_d[:i + 1] and dn.endswith(quelle_d[i + 1:]) and len(dn) - len(quelle_d) == len(block_inhalt()), "Diff: nur Block wetterPage vor dem Programmende")
        fn = fc_neu(quelle_f)
        ck((sha256(dn), len(dn)) == DASH_NEU and (sha256(wp_inhalt()), len(wp_inhalt())) == WP_NEU and (sha256(fn), len(fn)) == FC_NEU, "Soll-Hashes")
        bl = block_inhalt().decode("utf-8")
        for k in ('"/wetter"', '"/api/wetter"', '"/api/wetter/reset"', '["POST"]', "_wpg_wm.install(", "rel_stop()", "RS_ITEMS.append",
                  'require_same_origin(request, "X-Wetter-Reset", True)', "_kv_nav_after", "Stale-While-Revalidate"):
            ck(k in bl, "Block enthaelt %s" % k)
        ck("fetch_wetter()" not in bl and "requests." not in bl and "urlopen" not in bl, "Block ruft kein Netz (nur data_store / lokale Module)")
        ck(bl.count("try:") >= 12 and "TODO" not in bl and "XXX" not in bl, "Block: try/except, keine Platzhalter")
        ck(fn.count(b'DASH_SHA16="${FC_DASH_SHA16:-' + DASH_NEU[0][:16].encode() + b'}"') == 1 and fn.count(('DASH_BYTES="${FC_DASH_BYTES:-%d}"' % DASH_NEU[1]).encode()) == 1, "fullcheck: DASH_SHA16/DASH_BYTES neu")
        ck(sum(1 for a, b in zip(quelle_f.splitlines(), fn.splitlines()) if a != b) == 2 and len(quelle_f.splitlines()) == len(fn.splitlines()), "fullcheck: genau 2 Zeilen anders")
        fcd = os.path.join(tmp, "fc.sh")
        with open(fcd, "wb") as f:
            f.write(fn)
        r = subprocess.run(["bash", "-n", fcd], capture_output=True, text=True)
        ck(r.returncode == 0, "fullcheck.sh bash -n")
        ck(b"/wetter" not in re.search(rb"PAGES=\([^)]*\)", fn).group(0), "fullcheck: Seitenliste unveraendert (neue Seite ohne Einfluss auf die Punkte)")
        print("  Diff: nur Block wetterPage (%d Zeilen) vor dem Programmende, fullcheck.sh nur DASH_SHA16/DASH_BYTES (bash -n ok)" % bl.count("\n"), flush=True)

        # 2) Module: wetter_page + wetter_mos + Block im Ersatz-Namensraum
        b1 = frisch("mod")
        with open(os.path.join(b1, "wetter_page.py"), "wb") as f:
            f.write(wp_inhalt())
        for k in ("wetter_mos", "wetter_page"):
            sys.modules.pop(k, None)
        sys.path.insert(0, b1)
        notiz, so_alt, se_alt, ctx0 = [], sys.stdout, sys.stderr, None
        sys.stdout = sys.stderr = io.StringIO()
        try:
            import wetter_page as wpm
            import wetter_mos as wmm
            ck(wpm.VERSION == V_PAGE and wmm.VERSION == "wettermos-1", "Module geladen")
            ck(wpm.selftest().startswith("selftest wetterPage ok"), "wetter_page.selftest")
            jsd = os.path.join(tmp, "wp.js")
            with open(jsd, "w", encoding="utf-8") as f:
                f.write(wpm.js_quelltext())
            node = shutil.which("node")
            if node:
                r = subprocess.run([node, "--check", jsd], capture_output=True, text=True)
                ck(r.returncode == 0, "node --check JS wetter_page.py: %s" % r.stderr[:200])
                notiz.append("  node --check JS wetter_page.py: %s" % ("ok" if r.returncode == 0 else "FEHLER"))
            else:
                notiz.append("  node fehlt: JS-Syntax nicht geprueft (nur Python)")
            try:
                import flask  # noqa: F401
                echt = not os.environ.get("WP_FAKE_FLASK")
            except Exception:
                echt = False
            if not echt:
                sys.modules["flask"] = _fake_flask()
            fl = sys.modules["flask"]
            if echt:
                ctx0 = fl.Flask("wp_test").test_request_context("/")
                ctx0.push()
            ns = _block_ns(b1)
            app = ns["app"]
            ck(sorted(app.regeln) == [("/api/wetter", ("GET",)), ("/api/wetter/reset", ("POST",)), ("/wetter", ("GET",))], "Routen /wetter /api/wetter /api/wetter/reset")
            ck([getattr(f, "__name__", "") for f in app.after_request_funcs[None]] == ["_wpg_nav_after", "_kv_nav_after"], "Menue-Haken direkt nach kartevec")
            ck(any(n == "wetterMos Lern-Episoden" for n, f in ns["RS_ITEMS"]), "relStop-Eintrag")
            ck(ns["_WPG"]["install"].startswith("wetterMos aktiv: wettermos-1") and os.path.exists(os.path.join(b1, "lagezentrum.db")), "wetter_mos.install(BASE_DIR) mit Datenbank")
            ns["data_store"].update({"wetter": {"value": {"temp": 2.0, "icon": "C", "sunshine": 1.2, "days": [{"weekday": "So", "date": "13.12", "max": 3, "min": -1, "sun": 1.2, "icon": "C"}]}, "updated": "x"},
                                     "dwd_warn": {"items": [{"level": 2, "event": "GLÄTTE", "headline": "Amtliche WARNUNG vor GLÄTTE", "end": "2026-12-14T10:00"}], "max_level": 2, "count": 1},
                                     "dwd_wbi": {"value": {"wbi": 1, "date_fmt": "13.12.", "station_name": "Nürnberg"}}})
            ns["_sdr_433_data"] = lambda: {"ok": True, "sensors": [{"model": "Nexus-TH", "id": 11, "channel": 1, "temperature_C": 2.3, "humidity": 90, "t": time.time() - 60},
                                                                   {"model": "Nexus-TH", "id": 12, "channel": 2, "temperature_C": 2.0, "t": time.time() - 90},
                                                                   {"model": "Prologue", "id": 5, "channel": 3, "temperature_C": 2.6, "t": time.time() - 30},
                                                                   {"model": "LaCrosse", "id": 7, "temperature_C": 21.4, "t": time.time() - 20}]}
            t0 = time.time()
            d = ns["_wpg_rechnen"]()
            ck(isinstance(d, dict) and all(k in d for k in ("kachel1", "kachel2", "kachel3", "kachel4")) and d.get("page") == V_PAGE, "Rechnen: kachel1..4 + %s" % V_PAGE)
            d = d or {}
            k1, k2 = d.get("kachel1") or {}, d.get("kachel2") or {}
            ck(k1.get("ok") and not k1.get("offline") and k1.get("temp") == 2.0 and (k1.get("dwd") or {}).get("count") == 1, "Kachel 1 online mit DWD-Warnung")
            se = k2.get("sensoren_433") or []
            ck(len(se) == 4 and sum(1 for x in se if x["einbezogen"]) == 3 and any(x["id"] == "7" and not x["einbezogen"] for x in se), "433 MHz: 3 Außensensoren, Innensensor als Ausreißer ausgeblendet")
            w433 = ((k2.get("boden") or {}).get("quellen") or [{}])[0].get("wert") or {}
            ck(w433.get("n_sensoren") == 3 and w433.get("temp_c") == 2.3, "433 MHz Median 2,3 °C aus 3 Sensoren")
            ck(json.dumps(d, ensure_ascii=False).count("Standby · Noch nicht aktiv") >= 2, "T-Beam und DWD-Funk Standby · Noch nicht aktiv")
            ck(time.time() - t0 < 5, "Rechnen schnell (%.2f s)" % (time.time() - t0))
            t1 = time.time()
            r = ns["_wpg_api"]()
            ck(time.time() - t1 < 0.5 and json_von(_daten(r)).get("page") == V_PAGE, "/api/wetter sofort aus Cache")
            ns["_WPG"]["t"] = 0.0
            t1 = time.time()
            r = ns["_wpg_api"]()
            ck(time.time() - t1 < 0.5 and json_von(_daten(r)).get("page") == V_PAGE, "/api/wetter veraltet: sofortige Antwort, Neuberechnung im Hintergrund")
            for _ in range(100):
                if not ns["_WPG"]["lauf"]:
                    break
                time.sleep(0.05)
            p = ns["_wpg_page"]()
            html = _daten(p)
            html = html.decode("utf-8") if isinstance(html, bytes) else html
            ck(html.count('class="card wp"') == 4 and V_PAGE in html and 'id="navUnify"' in html and "GLÄTTE" in html, "/wetter: 4 Kacheln, Navigation, Startdaten eingebettet")

            class R:
                status_code, direct_passthrough, mimetype, headers = 200, False, "text/html", {}

                def __init__(self, b):
                    self.b = b

                def get_data(self, as_text=False):
                    return self.b

                def set_data(self, b):
                    self.b = b
            rr = ns["_wpg_nav_after"](R(html))
            ck(rr.b.count('href="/wetter"') == 1 and rr.b.index('href="/umwelt"') < rr.b.index('href="/wetter"'), "Menue: Wetter direkt nach Umwelt")
            ns["data_store"]["wetter"] = {"value": {"temp": 2.0, "kept": True, "_keepLastTs": "x"}}
            d2 = ns["_wpg_rechnen"]() or {}
            k1b = d2.get("kachel1") or {}
            ck(k1b.get("ok") and k1b.get("offline") and k1b.get("temp") == 2.0 and (d2.get("kachel3") or {}).get("autark"), "Offline: Kachel 1 Offline-Cache, Kachel 3 100 % Autark-Funk")
            wmm.laden(wmm.db_pfad(b1))
            k1c = wmm.online(None, None, None, time.time())
            ck(k1c.get("ok") and k1c.get("offline"), "Offline-Cache auch nach Neustart aus lagezentrum.db")
            ns["data_store"].clear()
            d3 = ns["_wpg_rechnen"]()
            ck(isinstance(d3, dict) and "kachel1" in d3, "ohne data_store: kein Fehler")
            rq = fl.request
            if echt:
                ctx1 = fl.Flask("wp_test").test_request_context("/api/wetter/reset", method="POST", data="{}", content_type="application/json")
                ctx2 = fl.Flask("wp_test").test_request_context("/api/wetter/reset", method="POST", data="{}", content_type="application/json",
                                                                 headers={"Origin": "http://localhost", "X-Wetter-Reset": "1"})
            try:
                if echt:
                    with ctx1:
                        r = ns["_wpg_api_reset"]()
                else:
                    rq.headers, rq.mimetype, rq.host_url = {}, "", "http://127.0.0.1:5000/"
                    r = ns["_wpg_api_reset"]()
                ck(isinstance(r, tuple) and r[1] == 403, "Reset ohne eigene Herkunft: 403")
                wmm._S["ep"][("433_mhz", "tag_normal")].append({"t": time.time(), "s": 1.0, "l": 1.5, "d": 0.5})
                if echt:
                    with ctx2:
                        r = ns["_wpg_api_reset"]()
                else:
                    rq.headers, rq.mimetype = {"Origin": "http://127.0.0.1:5000", "X-Wetter-Reset": "1"}, "application/json"
                    r = ns["_wpg_api_reset"]()
                ck(json_von(_daten(r)).get("reset_ok") is True and len(wmm._S["ep"][("433_mhz", "tag_normal")]) == 0, "Reset: Kalibrierung geloescht, frischer Zustand zurueck")
            except Exception as e:
                ck(False, "Reset: %s: %s" % (type(e).__name__, e))
            ck(ns["_wpg_relstop"]().startswith("wetterMos gesichert"), "relStop: wetter_mos.rel_stop")
            ns2 = _block_ns(b1, kv=False)
            ck([getattr(f, "__name__", "") for f in ns2["app"].after_request_funcs[None]] == ["_wpg_nav_after"], "ohne kartevec: Menue-Haken trotzdem da")
            notiz.append("  Module: wetter_page/wetter_mos/Block geprueft (Render, API, Cache, Offline, Reset, relStop, Menue; Flask %s)" % ("echt" if echt else "Ersatz"))
        finally:
            if ctx0 is not None:
                try:
                    ctx0.pop()
                except Exception:
                    pass
            sys.stdout, sys.stderr = so_alt, se_alt
            for z in notiz:
                print(z, flush=True)
            sys.path.remove(b1)
            for k, v in alte_mods.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

        # 3) Anwenden / Idempotenz / Hash-Guards / Rechte
        fremd = 1234 if os.geteuid() == 0 else None
        b2 = frisch("anw", fremd)
        fp2 = fc_pfad(b2)
        stop = threading.Event()
        th = threading.Thread(target=_wal_schreiber, args=(os.path.join(b2, "lagezentrum.db"), stop), daemon=True)
        th.start()
        time.sleep(0.2)
        md0, mf0 = meta(os.path.join(b2, "dashboard.py")), meta(fp2)
        rc = live(b2, None, kein_neustart=True)
        stop.set()
        th.join(3)
        ck(rc == 0 and sha256(lesen(os.path.join(b2, "dashboard.py"))) == DASH_NEU[0] and sha256(lesen(os.path.join(b2, "wetter_page.py"))) == WP_NEU[0] and sha256(lesen(fp2)) == FC_NEU[0], "Anwenden: 3 Dateien neu (mit WAL-Schreiber)")
        ck(meta(os.path.join(b2, "dashboard.py")) == md0 and meta(fp2) == mf0 and meta(os.path.join(b2, "wetter_page.py")) == md0, "Besitzer/Rechte gleich (wetter_page.py wie dashboard.py)")
        ck(mf0[2] == 0o755 and (fremd is None or (md0[0] == fremd and mf0[0] == fremd)), "fullcheck 0755, fremder Besitzer unter root erhalten")
        ck(len([n for n in os.listdir(b2) if ".bak-" + KENNUNG in n]) == 1 and len([n for n in os.listdir(os.path.dirname(b2)) if ".bak-" + KENNUNG in n]) == 1, "je 1 Backup")
        ck(not [n for n in os.listdir(b2) + os.listdir(os.path.dirname(b2)) if ".tmp-" + KENNUNG in n], "keine Temp-Reste")
        ck(plan(b2)["status"] == "fertig" and live(b2, None, kein_neustart=True) == 0 and len([n for n in os.listdir(b2) if ".bak-" + KENNUNG in n]) == 1, "Idempotenz: zweiter Lauf aendert nichts")

        def anh(p):
            with open(p, "ab") as f:
                f.write(b"# x\n")

        def fremdwp(p):
            with open(p, "wb") as f:
                f.write(b"# fremd\n")
        for name, fn_mod, erwart in (("dashboard.py", lambda b: anh(os.path.join(b, "dashboard.py")), "dashboard.py weicht ab"),
                                     ("wetter_mos.py", lambda b: anh(os.path.join(b, "wetter_mos.py")), "wetter_mos.py weicht ab"),
                                     ("acars_wetter.py", lambda b: anh(os.path.join(b, "acars_wetter.py")), "acars_wetter.py weicht ab"),
                                     ("fullcheck.sh", lambda b: anh(fc_pfad(b)), "fullcheck.sh weicht ab"),
                                     ("fullcheck fehlt", lambda b: os.unlink(fc_pfad(b)), "fullcheck.sh fehlt"),
                                     ("wetter_page.py fremd", lambda b: fremdwp(os.path.join(b, "wetter_page.py")), "wetter_page.py existiert")):
            b3 = frisch("guard")
            fn_mod(b3)
            s0 = _snap(b3, fc_pfad(b3))
            rc = live(b3, None, kein_neustart=True)
            ck(rc == 2 and _snap(b3, fc_pfad(b3)) == s0 and any(erwart in z for z in OUT[-2:]), "Hash-Guard %s: STOP, nichts geschrieben" % name)
        print("  Anwenden/Idempotenz/Hash-Guards/Rechte geprueft (fremder Besitzer unter root: %s, paralleler WAL-Schreiber)" % ("ja" if fremd else "nein, uid %d" % os.geteuid()), flush=True)

        # 4) simulierter Live-Lauf + Fehlerfaelle
        def sim(fall):
            global RUN, HOLE, SCHLAF, SCHREIB_FEHLER, BOOT_MAX_S
            b4 = frisch("live", fremd)
            s0 = _snap(b4, fc_pfad(b4))
            zs = {"pid": 100, "restart": 0}

            def run(cmd, timeout):
                if cmd[0] == "systemctl" and cmd[1] == "show":
                    return 0, "MainPID=%d\nActiveState=active\nNRestarts=0\nActiveEnterTimestamp=t%d\n" % (zs["pid"], zs["pid"])
                if cmd[0] == "systemctl" and cmd[1] == "restart":
                    zs["restart"] += 1
                    if fall == "restart" and zs["restart"] == 1:
                        return 1, ""
                    zs["pid"] += 1
                    return 0, ""
                if cmd[0] == "journalctl":
                    neu = sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0]
                    z = ["start", "wetterMos aktiv: wettermos-1, 0 Lern-Episoden geladen", "wetterPage aktiv: selftest ok"] if neu else ["start"]
                    if fall == "traceback":
                        z.append("Traceback (most recent call last):")
                    return 0, "\n".join(z)
                return 1, ""

            def http(p, timeout):
                neu = sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0] and zs["restart"] >= 1
                if p == STATUS_API:
                    return ("200", b'{"loading": true}') if fall == "loading" else ("200", b'{"loading": false}')
                if fall == "vorher500" and p == "/umwelt":
                    return "500", b""
                if p == "/api/lage_grund":
                    return "200", b'{"lage": {"text": "NORMAL", "color": "#22c55e"}}'
                if p == "/wetter":
                    if not neu or fall == "wetter404":
                        return "404", b""
                    return "200", ('<div class="nav-unify" id="navUnify"><a href="/wetter">Wetter</a></div><!-- %s -->' % V_PAGE + '<div class="card wp"></div>' * 4).encode()
                if p == "/api/wetter":
                    if not neu:
                        return "404", b""
                    if fall == "apijson":
                        return "200", b"<html>"
                    return "200", json.dumps({"kachel1": {"ok": True, "offline": True}, "kachel2": {"x": "Standby"}, "kachel3": {"modus": "100 % Autark-Funk"}, "kachel4": {}}).encode()
                return "200", b"<html></html>"
            alt_boot = BOOT_MAX_S
            RUN, HOLE, SCHLAF, BOOT_MAX_S = run, http, (lambda s: None), 0
            SCHREIB_FEHLER = "fullcheck.sh" if fall == "schreibfehler" else None
            try:
                rc = live(b4)
            finally:
                RUN = HOLE = SCHLAF = SCHREIB_FEHLER = None
                BOOT_MAX_S = alt_boot
            return rc, b4, s0, zs

        rc, b4, s0, z = sim("ok")
        ck(rc == 0 and sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0] and z["restart"] == 1, "simulierter Live-Lauf ok (1 Neustart)")
        for fall, rc_soll, restarts in (("vorher500", 3, 0), ("wetter404", 5, 2), ("apijson", 5, 2), ("traceback", 5, 2), ("restart", 5, 2), ("loading", 5, 2), ("schreibfehler", 4, 0)):
            rc, b4, s0, z = sim(fall)
            ck(rc == rc_soll and _snap(b4, fc_pfad(b4)) == s0 and not os.path.exists(os.path.join(b4, "wetter_page.py")) and z["restart"] == restarts
               and not [n for n in os.listdir(b4) if ".tmp-" + KENNUNG in n],
               "Fehlerfall %s: rc %s, Komplett-Rollback (3 Dateien), Neustarts %d" % (fall, rc, z["restart"]))
        print("  simulierter Live-Lauf ok + 7 Fehlerfaelle (vorher 500, /wetter 404, API kein JSON, Traceback, Neustart, loading, Schreibfehler) mit Komplett-Rollback", flush=True)
    except Exception as e:
        import traceback
        ck(False, "Selbsttest-Ausnahme %s: %s %s" % (type(e).__name__, e, traceback.format_exc()[-600:]))
    finally:
        STILL = False
        shutil.rmtree(tmp, ignore_errors=True)
    n_f = len(ck.f)
    ck(_snap(basis, fcp) == vorher, "Basis: Code-Dateien byte-gleich, Besitzer/Rechte gleich")
    ck(_eigene(basis) == eigene0, "Basis: keine eigenen Backups/Temp-Dateien/__pycache__/wetter_page.py")
    ck(not _root_db(basis, dateien0), "Basis: keine neuen root-eigenen Datenbank-Dateien")
    print("  Basis unveraendert (Code-Dateien byte-gleich, Besitzer/Rechte gleich, keine eigenen Backups/Temp-Dateien, kein __pycache__, keine neuen root-eigenen Datenbank-Dateien; laufende Dienst-Aenderungen an *.db/-wal/-shm ignoriert): %s" % ("ja" if len(ck.f) == n_f else "NEIN"), flush=True)
    print("selftest: %d Pruefungen, %d Fehler (%.1f s)" % (ck.n, len(ck.f), time.time() - t_start), flush=True)
    return 0 if not ck.f else 1


def main(argv):
    basis, fc, kn, st = BASIS, None, False, False
    i = 0
    try:
        while i < len(argv):
            a = argv[i]
            if a == "--basis":
                basis, i = argv[i + 1], i + 1
            elif a == "--fullcheck":
                fc, i = argv[i + 1], i + 1
            elif a == "--kein-neustart":
                kn = True
            elif a == "--selftest":
                st = True
            else:
                print("unbekannte Option %s" % a)
                return 64
            i += 1
    except IndexError:
        print("Option ohne Wert")
        return 64
    basis = os.path.abspath(basis)
    if st:
        return selftest(basis, fc)
    if os.geteuid() != 0 and not kn:
        print("bitte mit sudo starten (Neustart prepper-dashboard)")
        return 1
    return live(basis, fc, kn)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
