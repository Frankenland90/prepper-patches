#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-tbeam-healthcheck.py (tbeam-health-1)

Folge-Patch nach wetter-radar-1 + sonde-udp-1. Aendert NUR wetter_mos.py und wetter_page.py.
- wetter_mos.py: T-Beam-Erreichbarkeit per TCP-Connect (TBEAM_HOST/TBEAM_PORT aus config.py,
  Standard 192.168.178.102:80, leer = aus), alle 60 s im Daemon-Thread, erster Check sofort,
  rtt_ms, Anti-Flatter (offline erst ab 2 Fehlversuchen in Folge, offline_since HH:MM).
  Reine Technik-Info in Kachel 2, kein Einfluss auf / Lage.
- wetter_page.py: gleicher Status als Pill im Abschnitt Wettersonden (T-Beam UDP).

  python3 /tmp/apply-tbeam-healthcheck.py --selftest
  sudo python3 /tmp/apply-tbeam-healthcheck.py
"""
import argparse
import http.client
import os
import py_compile
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

MARKER = "tbeam-health-1"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
SERVICE = "prepper-dashboard"
CHECK_PATHS = ("/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk")

# ---------------------------------------------------------------- wetter_mos.py
MOS_A_STATUS = "def sonde_udp_status(now=None, db_path=None):"
MOS_N_STATUS = '''# ------------------------------------------------------------------ tbeam-health-1: T-Beam-Erreichbarkeit (TCP-Connect, Anti-Flatter)
TBEAM_HOST_DEFAULT = "192.168.178.102"
TBEAM_PORT_DEFAULT = 80
TBEAM_TAKT_S = 60
TBEAM_TIMEOUT_S = 2.0
TBEAM_FAIL_N = 2
_TBEAM = {"host": None, "port": TBEAM_PORT_DEFAULT, "state": "unbekannt", "fail_streak": 0, "rtt_ms": None,
          "last_ok_ts": None, "last_check_ts": None, "offline_since": None, "thread": None}
_TBEAM_LOCK = threading.Lock()


def _tbeam_cfg(base=None):
    """-> (host, port) aus config.py. TBEAM_HOST = "" -> (\"\", port) = Check aus. Wirft nie."""
    host, port = TBEAM_HOST_DEFAULT, TBEAM_PORT_DEFAULT
    try:
        import re
        cfg = os.path.join(base or BASIS, "config.py")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\\s*TBEAM_HOST\\s*=\\s*[\\"']([^\\"']*)[\\"']", line)
                    if m:
                        host = m.group(1).strip()
                        continue
                    m = re.match(r"^\\s*TBEAM_PORT\\s*=\\s*(\\d+)\\b", line)
                    if m and 1 <= int(m.group(1)) <= 65535:
                        port = int(m.group(1))
    except Exception:
        pass
    return host, port


def tbeam_check_once(host=None, port=None, now=None):
    """Ein TCP-Connect-Check (Timeout 2 s). Online sofort, offline erst ab 2 Fehlversuchen in Folge. -> Status-dict. Wirft nie."""
    now = time.time() if now is None else float(now)
    try:
        h = _TBEAM["host"] if host is None else host
        p = int(_TBEAM["port"] if port is None else port)
        if not h:
            with _TBEAM_LOCK:
                _TBEAM.update(host="", state="aus")
            return tbeam_status()
        import socket
        ok, rtt = False, None
        t0 = time.time()
        try:
            c = socket.create_connection((h, p), timeout=TBEAM_TIMEOUT_S)
            rtt = int(round((time.time() - t0) * 1000.0))
            ok = True
            try:
                c.close()
            except Exception:
                pass
        except Exception:
            ok = False
        with _TBEAM_LOCK:
            _TBEAM["host"], _TBEAM["port"], _TBEAM["last_check_ts"] = h, p, now
            if ok:
                _TBEAM.update(state="online", fail_streak=0, rtt_ms=rtt, last_ok_ts=now, offline_since=None)
            else:
                _TBEAM["fail_streak"] = int(_TBEAM.get("fail_streak") or 0) + 1
                if _TBEAM["fail_streak"] >= TBEAM_FAIL_N and _TBEAM.get("state") != "offline":
                    _TBEAM["state"] = "offline"
                    _TBEAM["offline_since"] = zeit_txt(now)[-5:]
    except Exception:
        _S["fehler"] += 1
    return tbeam_status()


def tbeam_status():
    """Kopie des T-Beam-Status (ohne Thread-Objekt). state: unbekannt | online | offline | aus."""
    try:
        with _TBEAM_LOCK:
            d = {k: v for k, v in _TBEAM.items() if k != "thread"}
        d["zeit"] = zeit_txt(d["last_check_ts"])[-5:] if d.get("last_check_ts") else ""
        return d
    except Exception:
        return {"state": "unbekannt"}


def _tbeam_loop():
    while True:
        try:
            tbeam_check_once()
        except Exception:
            pass
        time.sleep(TBEAM_TAKT_S)


def tbeam_start(base=None):
    """Startet den Check-Thread genau einmal (erster Check sofort). TBEAM_HOST leer -> aus. -> host oder ''. Wirft nie."""
    try:
        with _TBEAM_LOCK:
            th = _TBEAM.get("thread")
            if th is not None and th.is_alive():
                return _TBEAM.get("host") or ""
            host, port = _tbeam_cfg(base)
            _TBEAM["host"], _TBEAM["port"] = host, port
            if not host:
                _TBEAM["state"] = "aus"
                return ""
            th = threading.Thread(target=_tbeam_loop, name="tbeam-health", daemon=True)
            _TBEAM["thread"] = th
        th.start()
        return host
    except Exception:
        return ""


def _tbeam_text(n_aktiv, port):
    """-> (qc, text) fuer Quellenzeile und Sonden-Abschnitt, oder None wenn kein echter Wert (Standby wie bisher)."""
    try:
        t = tbeam_status()
        if t.get("state") == "online":
            if n_aktiv:
                return "OK", "T-Beam online · %d Sonde%s aktiv" % (n_aktiv, "" if n_aktiv == 1 else "n")
            return "OK", "T-Beam online%s · UDP %d bereit" % ((" (%d ms)" % t["rtt_ms"]) if t.get("rtt_ms") is not None else "", port)
        if t.get("state") == "offline":
            return "Offline", "T-Beam nicht erreichbar (seit %s)" % (t.get("offline_since") or "–")
    except Exception:
        pass
    return None


def sonde_udp_status(now=None, db_path=None):'''

MOS_A_STTXT = '''        st_txt = ("%d aktive Sonde%s (UDP %d)" % (len(aktive), "" if len(aktive) == 1 else "n", port)) if aktive else ("Standby · UDP %d bereit" % port if port else "UDP deaktiviert")
        return {
            "port": port, "aktiv": bool(_SONDE_UDP.get("running")),'''
MOS_N_STTXT = '''        st_txt = ("%d aktive Sonde%s (UDP %d)" % (len(aktive), "" if len(aktive) == 1 else "n", port)) if aktive else ("Standby · UDP %d bereit" % port if port else "UDP deaktiviert")
        tb = _tbeam_text(len(aktive), port)
        if tb:
            st_txt = tb[1]
        return {
            "port": port, "aktiv": bool(_SONDE_UDP.get("running")), "tbeam": tbeam_status(), "tbeam_qc": tb[0] if tb else "Standby",'''

MOS_A_ELSE = '''    else:
        mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km", None, None, now, "Standby", STANDBY_TEXT))'''
MOS_N_ELSE = '''    else:
        _tb = _tbeam_text(0, int(su.get("port") or 0))
        if _tb:
            _tbs = su.get("tbeam") or {}
            mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km", {"sonden": [], "status": _tb[1], "tbeam": _tbs},
                              _tbs.get("last_check_ts"), now, _tb[0], _tb[1] if _tb[0] == "OK" else ""))
        else:
            mitte_q.append(_q("t_beam", "T-Beam Wettersonde (rdz_ttgo_sonde)", "500 m – 7 km", None, None, now, "Standby", STANDBY_TEXT))'''

MOS_A_OKTXT = '''now, "OK" if fr else "Standby", su["status"] if fr else "keine Sonde im Aufstieg"))'''
MOS_N_OKTXT = '''now, "OK" if fr else "Standby", su["status"] if fr else "keine Sonde im Aufstieg"))
        try:
            mitte_q[-1]["wert"]["tbeam"] = su.get("tbeam")
        except Exception:
            pass'''

MOS_A_INST = '''                udp_info = ("UDP %d" % port) if port else "aus"'''
MOS_N_INST = '''                udp_info = ("UDP %d" % port) if port else "aus"
                try:
                    _th = tbeam_start(b)
                    udp_info += (", Check %s" % _th) if _th else ", Check aus"
                except Exception:
                    pass'''

# ---------------------------------------------------------------- wetter_page.py
PAGE_A = '''sb='<div class="small">'+esc(su.status||'Standby')+'</div>';'''
PAGE_N = '''sb=(function(){/* tbeam-health-1 */var tq=su.tbeam_qc,tz=(su.tbeam&&su.tbeam.zeit)?' <span class="grau">'+esc(su.tbeam.zeit)+'</span>':'';
if(tq==='OK')return '<div class="small">'+bd('OK','ok')+' '+esc(su.status||'')+tz+'</div>';
if(tq==='Offline')return '<div class="small">'+bd('Offline','sb')+' '+esc(su.status||'')+'</div>';
return '<div class="small">'+esc(su.status||'Standby')+'</div>';})();'''


def _rep(src, a, n, lab):
    c = src.count(a)
    if c != 1:
        raise RuntimeError("Anker %s: %d Treffer" % (lab, c))
    return src.replace(a, n, 1)


def patch_mos(src):
    if MARKER in src:
        return src, False
    if "sonde-udp-1" not in src or "wetter-radar-1" not in src:
        raise RuntimeError("Voraussetzung Schritt 1+2 fehlt in wetter_mos.py")
    o = _rep(src, MOS_A_STATUS, MOS_N_STATUS, "mos:status")
    o = _rep(o, MOS_A_STTXT, MOS_N_STTXT, "mos:st_txt")
    o = _rep(o, MOS_A_ELSE, MOS_N_ELSE, "mos:else")
    o = _rep(o, MOS_A_OKTXT, MOS_N_OKTXT, "mos:oktxt")
    o = _rep(o, MOS_A_INST, MOS_N_INST, "mos:install")
    return o, True


def patch_page(src):
    if MARKER in src:
        return src, False
    if "sonde-udp-1" not in src:
        raise RuntimeError("Voraussetzung Schritt 2 fehlt in wetter_page.py")
    return _rep(src, PAGE_A, PAGE_N, "page:sb"), True


TARGETS = (("wetter_mos.py", patch_mos), ("wetter_page.py", patch_page))


def atomic_write(path, content):
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".patch_", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_port(app):
    try:
        with open(os.path.join(app, "config.py"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"^\s*PORT\s*=\s*(\d+)\b", line)
                if m and 1024 <= int(m.group(1)) <= 65535 and int(m.group(1)) not in (8000, 8080):
                    return int(m.group(1))
    except Exception:
        pass
    return 5000


def http_status(port, path, timeout=5.0):
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            c.request("GET", path)
            r = c.getresponse()
            r.read(256)
            return r.status
        finally:
            c.close()
    except Exception:
        return 0


def verify(port, since):
    t0, boot = time.time(), None
    while time.time() - t0 <= 120:
        if http_status(port, "/", 3.0) == 200:
            boot = int(round(time.time() - t0))
            break
        time.sleep(3)
    codes = {p: http_status(port, p) for p in CHECK_PATHS}
    tbs = 0
    try:
        out = subprocess.run(["journalctl", "-u", SERVICE, "--since", since, "--no-pager", "-o", "cat"], capture_output=True, text=True, timeout=15).stdout
        tbs = out.count("Traceback (most recent call last)")
    except Exception:
        pass
    return boot is not None and all(v == 200 for v in codes.values()) and tbs == 0, boot, codes, tbs


def restore(baks):
    for orig, bak in baks:
        try:
            atomic_write(orig, open(bak, encoding="utf-8").read())
        except Exception:
            pass


def selftest(app):
    ok, err = [], []

    def ck(c, m):
        (ok if c else err).append(m)

    src = app if os.path.isfile(os.path.join(app, "wetter_mos.py")) else "/workspace/sta-audit"
    tmp = tempfile.mkdtemp(prefix="test-tbeam-hc_")
    try:
        for f in ("wetter_mos.py", "wetter_page.py", "acars_wetter.py", "database.py", "pushover_push.py"):
            if os.path.isfile(os.path.join(src, f)):
                shutil.copy2(os.path.join(src, f), os.path.join(tmp, f))
        origs = {}
        for f, fn in TARGETS:
            p = os.path.join(tmp, f)
            s0 = open(p, encoding="utf-8").read()
            origs[f] = s0
            o, ch = fn(s0)
            ck(ch != (MARKER in s0), "%s Patch" % f)
            os.chmod(p, 0o644)
            atomic_write(p, o)
            ck((os.stat(p).st_mode & 0o777) == 0o644, "%s Rechte" % f)
            o2, ch2 = fn(o)
            ck(not ch2 and o2 == o, "%s idempotent" % f)
            py_compile.compile(p, doraise=True)
            ck(True, "%s py_compile" % f)
        os.environ["SONDE_UDP_NO_THREAD"] = "1"
        sys.path.insert(0, tmp)
        for m in ("wetter_mos", "wetter_page", "acars_wetter", "pushover_push"):
            sys.modules.pop(m, None)
        import wetter_mos as wm
        import wetter_page as wp
        n, fe = wm.selftest()
        ck(n >= 70 and not fe, "wetter_mos.selftest %d %s" % (n, fe))
        ck("selftest wetterPage ok" in str(wp.selftest()), "wetter_page.selftest")
        # config
        with open(os.path.join(tmp, "config.py"), "w") as fh:
            fh.write('TBEAM_HOST = ""\nTBEAM_PORT = 80\n')
        ck(wm._tbeam_cfg(tmp) == ("", 80), "TBEAM_HOST leer gelesen")
        ck(wm.tbeam_start(tmp) == "" and wm.tbeam_status()["state"] == "aus", "Check aus")
        T0 = 1797700000.0
        g = wm.berechnen({}, T0)
        tq = [q for q in g["kachel2"]["mitte"]["quellen"] if q["key"] == "t_beam"][0]
        ck(tq["qc"] == "Standby" and "Standby" in g["kachel2"]["sonden_udp"]["status"], "Standby-Fallback")
        os.unlink(os.path.join(tmp, "config.py"))
        ck(wm._tbeam_cfg(tmp) == ("192.168.178.102", 80), "Standard-Host")
        # lokaler Listener
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        port = srv.getsockname()[1]
        wm._TBEAM.update(state="unbekannt", fail_streak=0, host="127.0.0.1", port=port)
        st = wm.tbeam_check_once("127.0.0.1", port, T0)
        ck(st["state"] == "online" and isinstance(st["rtt_ms"], int) and st["fail_streak"] == 0, "online + rtt_ms")
        g = wm.berechnen({}, T0)
        tq = [q for q in g["kachel2"]["mitte"]["quellen"] if q["key"] == "t_beam"][0]
        su = g["kachel2"]["sonden_udp"]
        ck(tq["qc"] == "OK" and "T-Beam online (" in su["status"] and "UDP" in su["status"] and su["tbeam_qc"] == "OK", "Zeile+Abschnitt online 0 Sonden: %s" % su["status"])
        h1 = wp.render_page("", g)
        srv.close()
        st = wm.tbeam_check_once("127.0.0.1", port, T0 + 60)
        ck(st["state"] == "online" and st["fail_streak"] == 1, "1. Fehlschlag bleibt online")
        st = wm.tbeam_check_once("127.0.0.1", port, T0 + 120)
        ck(st["state"] == "offline" and st["offline_since"] and len(st["offline_since"]) == 5, "2. Fehlschlag offline seit %s" % st.get("offline_since"))
        g = wm.berechnen({}, T0 + 120)
        tq = [q for q in g["kachel2"]["mitte"]["quellen"] if q["key"] == "t_beam"][0]
        su = g["kachel2"]["sonden_udp"]
        ck(tq["qc"] == "Offline" and "nicht erreichbar (seit" in su["status"] and su["tbeam_qc"] == "Offline", "Offline-Anzeige")
        ck("rot" not in str(tq.get("qc")).lower(), "kein roter Alarm")
        h3 = wp.render_page("", g)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(5)
        st = wm.tbeam_check_once("127.0.0.1", port, T0 + 180)
        ck(st["state"] == "online" and st["fail_streak"] == 0 and st["offline_since"] is None, "wieder online sofort")
        # mit Sonde
        wm._SONDEN_RAM.clear()
        wm.sonde_ingest_udp({"callsign": "V7", "model": "RS41-SG", "freq": 403.5, "latitude": 49.43, "longitude": 11.9, "altitude": 2000.0, "vel_v": 5.0}, T0 + 180)
        g = wm.berechnen({}, T0 + 185)
        su = g["kachel2"]["sonden_udp"]
        tq = [q for q in g["kachel2"]["mitte"]["quellen"] if q["key"] == "t_beam"][0]
        ck("T-Beam online · 1 Sonde aktiv" == su["status"] and tq["qc"] == "OK" and tq["wert"].get("tbeam", {}).get("state") == "online", "online mit Sonde: %s" % su["status"])
        h2 = wp.render_page("", g)
        srv.close()
        ck(all("tbeam-health-1" in h for h in (h1, h2, h3)), "Rendering 3 Zustaende")
        if shutil.which("node"):
            for i, h in enumerate((h1, h2, h3)):
                js = [m.group(2) for m in re.finditer(r"<script([^>]*)>(.*?)<\/script>", h, re.S) if "application/json" not in m.group(1)]
                jp = os.path.join(tmp, "c%d.js" % i)
                open(jp, "w", encoding="utf-8").write("\n;\n".join(js))
                r = subprocess.run(["node", "--check", jp], capture_output=True, text=True)
                ck(r.returncode == 0, "node --check %d" % i)
        # Rollback
        for f, s0 in origs.items():
            bp = os.path.join(tmp, f + ".bak")
            open(bp, "w", encoding="utf-8").write(s0)
            restore([(os.path.join(tmp, f), bp)])
        ck(all(open(os.path.join(tmp, f), encoding="utf-8").read() == s0 for f, s0 in origs.items()), "Rollback")
    except Exception as e:
        import traceback
        err.append("Ausnahme %s: %s" % (type(e).__name__, traceback.format_exc()[-400:]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return len(ok), err, src


def apply(app):
    if os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1
    baks = []
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        staged = []
        for f, fn in TARGETS:
            p = os.path.join(app, f)
            o, ch = fn(open(p, encoding="utf-8").read())
            staged.append((f, p, o, ch))
        port = read_port(app)
        if not any(x[3] for x in staged):
            print("BEREITS AKTIV %s (keine Aenderung, Port %d)" % (MARKER, port))
            return 0
        d = tempfile.mkdtemp()
        try:
            for f, p, o, ch in staged:
                if ch:
                    open(os.path.join(d, f), "w", encoding="utf-8").write(o)
                    py_compile.compile(os.path.join(d, f), doraise=True)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        for f, p, o, ch in staged:
            if ch:
                b = os.path.join(BACKUP_DIR, "%s.%s.%s.bak" % (f, MARKER, ts))
                shutil.copy2(p, b)
                baks.append((p, b))
                atomic_write(p, o)
        since = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=60)
        good, boot, codes, tbs = verify(port, since)
        hs = " ".join("%s=%d" % kv for kv in codes.items())
        if good:
            print("OK %s: wetter_mos.py + wetter_page.py, Backups %s, Port %d, Boot %s s, HTTP %s, Tracebacks %d" % (MARKER, BACKUP_DIR, port, boot, hs, tbs))
            return 0
        print("FEHLER nach Neustart (Port %d, HTTP %s, Tracebacks %d) - stelle zurueck" % (port, hs, tbs))
        restore(baks)
        since = time.strftime("%Y-%m-%d %H:%M:%S")
        subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        _g, _b, c2, t2 = verify(port, since)
        print("Zurueckgestellt: HTTP %s, Tracebacks %d" % (" ".join("%s=%d" % kv for kv in c2.items()), t2))
        return 1
    except Exception as e:
        print("FEHLER %s: %s: %s" % (MARKER, type(e).__name__, e), file=sys.stderr)
        if baks:
            restore(baks)
            subprocess.run(["systemctl", "restart", SERVICE], check=False, timeout=60)
        return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--app", default=DEFAULT_APP)
    a = ap.parse_args()
    if a.selftest:
        n, e, s = selftest(a.app)
        for x in e:
            print("  FEHLER:", x)
        print("SELFTEST %s: %d ok, %d Fehler (Quelle %s)" % ("OK" if not e else "FEHLER", n, len(e), s))
        return 1 if e else 0
    return apply(a.app)


if __name__ == "__main__":
    sys.exit(main())
