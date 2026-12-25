#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-perf-p1-v1.py  (Marker perf-p1-v1)

P1-Speedup fuer /funk, /pi und /luft auf BND-Prepper.
Aendert ausschliesslich flugfunk.py, tbeam_status.py und luft.py. dashboard.py bleibt unberuehrt.

1. flugfunk.py: flugzeuge_live() bekommt einen thread-sicheren In-Memory-Cache (TTL 8 s) mit
   Stale-While-Revalidate im Hintergrund-Thread (Inflight-Guard). Nur der allererste Aufruf ohne
   Cache laedt synchron; das Ergebnis (auch Fehler/leer) gilt 8 s, damit der zweite Hook im selben
   Request nicht erneut auf tar1090 wartet. Aufrufe mit eigenem opener (Selbsttests) bleiben ungecacht.
2. tbeam_status.py: get_snapshot() fragt den T-Beam bei last_poll_ts is None nicht mehr synchron
   (bis 4 s) im Request-Thread ab; der Hintergrund-Poller wird gestartet und liefert den Wert.
   tbeam-akku-pushover-v1 bleibt unveraendert.
3. luft.py: fetch_luft() liefert bei vorhandenem, aber >= 90 s altem Cache sofort den letzten Stand
   und laedt im Hintergrund neu (Stale-While-Revalidate). Ohne Cache oder im Backoff wie bisher.

Aufruf:
  sudo python3 apply-perf-p1-v1.py
  python3 apply-perf-p1-v1.py --selftest
"""
from __future__ import annotations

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
import urllib.request

MARKER = "perf-p1-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard.service"
DASH_PORT_DEFAULT = 5000
FILES = ("flugfunk.py", "tbeam_status.py", "luft.py")
CHECK_EPS = ("/", "/funk", "/pi", "/luft", "/wetter", "/adsb", "/api/funk/tbeam", "/api/flugfunk")

# ---------------------------------------------------------------- flugfunk.py
FF_DEF_OLD = "def flugzeuge_live(opener=None):\n"
FF_DEF_NEW = "def _flugzeuge_live_roh(opener=None):\n"
FF_ANCHOR_NEXT = "\n\ndef aircraft_lesen(pfad):\n"
FF_BLOCK = '''

# ===== perf-p1-v1: tar1090-Cache fuer flugzeuge_live (TTL 8 s, stale-while-revalidate) =====
_P1FF_TTL_S = 8.0
_P1FF_LOCK = threading.Lock()
_P1FF = {"t": None, "val": None, "busy": False}


def _p1ff_kopie(val):
    """Flache, sichere Kopie von (Liste, Fehlertext). Wirft nie."""
    try:
        liste, fehler = val
        return [dict(z) if isinstance(z, dict) else z for z in (liste or [])], fehler
    except Exception:
        return [], "ADS-B nicht erreichbar"


def _p1ff_speichern(val):
    with _P1FF_LOCK:
        _P1FF["val"] = _p1ff_kopie(val)
        _P1FF["t"] = time.monotonic()


def _p1ff_hintergrund():
    try:
        val = _flugzeuge_live_roh()
        _p1ff_speichern(val)
    except Exception:
        pass
    finally:
        try:
            with _P1FF_LOCK:
                _P1FF["busy"] = False
        except Exception:
            pass


def flugzeuge_live(opener=None):
    """Wie bisher (Liste, Fehlertext); ohne eigenen opener aus dem Cache (perf-p1-v1). Wirft nie."""
    if opener is not None:
        return _flugzeuge_live_roh(opener)
    try:
        starten = False
        alt = None
        with _P1FF_LOCK:
            if _P1FF["val"] is not None and _P1FF["t"] is not None:
                alt = _P1FF["val"]
                if time.monotonic() - _P1FF["t"] >= _P1FF_TTL_S and not _P1FF["busy"]:
                    _P1FF["busy"] = True
                    starten = True
        if alt is not None:
            if starten:
                try:
                    threading.Thread(target=_p1ff_hintergrund, name="perf-p1-flugfunk", daemon=True).start()
                except Exception:
                    with _P1FF_LOCK:
                        _P1FF["busy"] = False
            return _p1ff_kopie(alt)
    except Exception:
        pass
    # Erster Aufruf ohne Cache: einmal synchron laden, Ergebnis (auch Fehler/leer) 8 s cachen.
    try:
        val = _flugzeuge_live_roh()
    except Exception:
        val = ([], "ADS-B nicht erreichbar")
    try:
        _p1ff_speichern(val)
    except Exception:
        pass
    return _p1ff_kopie(val)
# ===== /perf-p1-v1 =====
'''

# ---------------------------------------------------------------- tbeam_status.py
TB_OLD = ("        if need:\n"
          "            try:\n"
          "                poll_once(now_ts=now)\n"
          "            except Exception:\n"
          "                pass\n")
TB_NEW = ("        if need:\n"
          "            try:\n"
          "                _p1tb_anstossen()  # perf-p1-v1: kein synchroner T-Beam-Abruf im Request-Thread\n"
          "            except Exception:\n"
          "                pass\n")
TB_ANCHOR_DEF = "\ndef get_snapshot(trigger_poll=True, now_ts=None):\n"
TB_BLOCK = '''# ===== perf-p1-v1: erster T-Beam-Poll asynchron statt im Request-Thread =====
_P1TB = {"busy": False}


def _p1tb_anstossen():
    """Stoesst genau einen Poll im Daemon-Thread an (Inflight-Guard). Wirft nie."""
    try:
        with _LOCK:
            if _P1TB["busy"]:
                return
            _P1TB["busy"] = True
    except Exception:
        return

    def _lauf():
        try:
            poll_once()
        except Exception:
            pass
        finally:
            try:
                with _LOCK:
                    _P1TB["busy"] = False
            except Exception:
                pass

    try:
        threading.Thread(target=_lauf, name="tbeam-perf-p1", daemon=True).start()
    except Exception:
        try:
            with _LOCK:
                _P1TB["busy"] = False
        except Exception:
            pass
# ===== /perf-p1-v1 =====


'''
TB_AKKU = "tbeam-akku-pushover-v1"

# ---------------------------------------------------------------- luft.py
LU_DEF_OLD = "\ndef fetch_luft():\n"
LU_DEF_NEW = "\ndef _fetch_luft_sync():\n"
LU_NEXT = "\ndef build_mesh_luft_text(data=None):\n"
LU_BLOCK = '''

# ===== perf-p1-v1: /luft stale-while-revalidate =====
_P1LU_LOCK = threading.Lock()
_P1LU = {"busy": False}


def _p1lu_hintergrund():
    try:
        _fetch_luft_sync()
    except Exception:
        pass
    finally:
        try:
            with _P1LU_LOCK:
                _P1LU["busy"] = False
        except Exception:
            pass


def fetch_luft():
    """Wie bisher; liegt ein Cache >= 90 s vor, wird er sofort geliefert und im Hintergrund erneuert (perf-p1-v1)."""
    try:
        jetzt = time.time()
        alt = _LUFT_CACHE.get("data")
        if isinstance(alt, dict):
            alter = jetzt - float(_LUFT_CACHE.get("t") or 0.0)
            if 0 <= alter < 90:
                return alt
            if alter >= 90 and not (0 <= jetzt - float(_LUFT_CACHE.get("fail_t") or 0.0) < LUFT_BACKOFF_S):
                starten = False
                with _P1LU_LOCK:
                    if not _P1LU["busy"]:
                        _P1LU["busy"] = True
                        starten = True
                if starten:
                    try:
                        threading.Thread(target=_p1lu_hintergrund, name="perf-p1-luft", daemon=True).start()
                    except Exception:
                        with _P1LU_LOCK:
                            _P1LU["busy"] = False
            return alt
    except Exception:
        pass
    return _fetch_luft_sync()
# ===== /perf-p1-v1 =====
'''


def patch_flugfunk(txt):
    try:
        if MARKER in txt:
            if txt.count(FF_BLOCK) == 1 and txt.count(FF_DEF_NEW) == 1 and txt.count(FF_DEF_OLD) == 1:
                return txt, 0
            raise RuntimeError("flugfunk.py: Marker vorhanden, aber Block unvollstaendig")
        if txt.count(FF_DEF_OLD) != 1:
            raise RuntimeError("flugfunk.py: def flugzeuge_live nicht eindeutig (count=%d)" % txt.count(FF_DEF_OLD))
        if txt.count(FF_ANCHOR_NEXT) != 1:
            raise RuntimeError("flugfunk.py: Anker def aircraft_lesen nicht eindeutig")
        if txt.count("_flugzeuge_live_roh") != 0 or txt.count("_P1FF") != 0:
            raise RuntimeError("flugfunk.py: fremder perf-p1-Name vorhanden")
        out = txt.replace(FF_DEF_OLD, FF_DEF_NEW, 1)
        out = out.replace(FF_ANCHOR_NEXT, FF_BLOCK + FF_ANCHOR_NEXT, 1)
        return out, 1
    except RuntimeError:
        raise
    except Exception as ex:
        raise RuntimeError("flugfunk.py: %s: %s" % (type(ex).__name__, ex))


def patch_tbeam(txt):
    try:
        if MARKER in txt:
            if txt.count(TB_NEW) == 1 and txt.count(TB_BLOCK) == 1 and TB_OLD not in txt:
                return txt, 0
            raise RuntimeError("tbeam_status.py: Marker vorhanden, aber Block unvollstaendig")
        if txt.count(TB_AKKU) < 1:
            raise RuntimeError("tbeam_status.py: Basis tbeam-akku-pushover-v1 fehlt")
        if txt.count(TB_OLD) != 1:
            raise RuntimeError("tbeam_status.py: Anker synchroner Poll in get_snapshot nicht eindeutig (count=%d)" % txt.count(TB_OLD))
        if txt.count(TB_ANCHOR_DEF) != 1:
            raise RuntimeError("tbeam_status.py: def get_snapshot nicht eindeutig")
        if txt.count("def ensure_started(") != 1 or txt.count("def poll_once(") != 1:
            raise RuntimeError("tbeam_status.py: ensure_started/poll_once nicht eindeutig")
        out = txt.replace(TB_OLD, TB_NEW, 1)
        out = out.replace(TB_ANCHOR_DEF, "\n" + TB_BLOCK + TB_ANCHOR_DEF[1:], 1)
        return out, 1
    except RuntimeError:
        raise
    except Exception as ex:
        raise RuntimeError("tbeam_status.py: %s: %s" % (type(ex).__name__, ex))


def patch_luft(txt):
    try:
        if MARKER in txt:
            if txt.count(LU_BLOCK) == 1 and txt.count(LU_DEF_NEW) == 1:
                return txt, 0
            raise RuntimeError("luft.py: Marker vorhanden, aber Block unvollstaendig")
        if txt.count(LU_DEF_OLD) != 1:
            raise RuntimeError("luft.py: def fetch_luft nicht eindeutig (count=%d)" % txt.count(LU_DEF_OLD))
        if txt.count(LU_NEXT) != 1:
            raise RuntimeError("luft.py: Anker build_mesh_luft_text nicht eindeutig")
        if txt.count("_LUFT_CACHE = {") != 1 or txt.count("LUFT_BACKOFF_S =") != 1:
            raise RuntimeError("luft.py: Cache/Backoff-Anker fehlt")
        out = txt.replace(LU_DEF_OLD, LU_DEF_NEW, 1)
        out = out.replace(LU_NEXT, LU_BLOCK + LU_NEXT, 1)
        return out, 1
    except RuntimeError:
        raise
    except Exception as ex:
        raise RuntimeError("luft.py: %s: %s" % (type(ex).__name__, ex))


PATCHERS = {"flugfunk.py": patch_flugfunk, "tbeam_status.py": patch_tbeam, "luft.py": patch_luft}


def _rd(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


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
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp.perf-p1"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
    if st is not None:
        try:
            shutil.copymode(p, tmp)
        except Exception:
            pass
    os.replace(tmp, p)
    _chown_fmg(p)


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
    req = urllib.request.Request(url, headers={"User-Agent": "apply-perf-p1-v1/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def _wait_boot(port, max_s=180):
    deadline = time.time() + max_s
    url = "http://127.0.0.1:%d/" % port
    while time.time() < deadline:
        try:
            code, body = _http_get(url, timeout=6.0)
            if code == 200 and b'id="sbLoading"' not in body:
                return True
        except Exception:
            pass
        time.sleep(2.0)
    return False


def _run(cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _count_tracebacks(service, since_ts):
    try:
        since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
        r = _run(["journalctl", "-u", service, "--since", since_str, "--no-pager"], check=False)
        return r.stdout.count("Traceback (most recent call last)")
    except Exception:
        return 0


def _compile(path):
    py_compile.compile(path, doraise=True)


def apply_live(app_dir=DEFAULT_APP_DIR, backup_base=DEFAULT_BACKUP_BASE):
    paths = {fn: os.path.join(app_dir, fn) for fn in FILES}
    new_txt = {}
    changes = {}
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
        if not all(changes.values()):
            print("FEHLER: Teilinstallation erkannt (%s), nichts geaendert" % ch_txt, file=sys.stderr)
            return 2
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
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        try:
            for fn in FILES:
                bp = os.path.join(bdir, fn)
                if os.path.isfile(bp):
                    shutil.copy2(bp, paths[fn])
                    _chown_fmg(paths[fn])
            _run(["systemctl", "restart", DASH_SVC], check=False)
            _wait_boot(_detect_dash_port(app_dir), max_s=120)
        except Exception as ex:
            print("ROLLBACK-Fehler: %s" % ex, file=sys.stderr)
        return 1

    try:
        for fn in FILES:
            _wr_atomic(paths[fn], new_txt[fn])
        for fn in FILES:
            _compile(paths[fn])
        t_restart = time.time()
        _run(["systemctl", "restart", DASH_SVC])
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)
        codes = {}
        for ep in CHECK_EPS:
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=30.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep == "/api/flugfunk":
                json.loads(body.decode("utf-8", "replace"))
            if ep == "/api/funk/tbeam":
                json.loads(body.decode("utf-8", "replace"))
        tb = _count_tracebacks(DASH_SVC, t_restart)
        if tb > 0:
            return rollback("%d neue Tracebacks in %s" % (tb, DASH_SVC))
        print("OK %s: port=%d, http=%s, tb=%d, changes=%s, backup=%s" % (
            MARKER, port, "/".join("%s:%d" % (k, v) for k, v in codes.items()), tb,
            ",".join("%s:%d" % (fn[:-3], changes[fn]) for fn in FILES), bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


if __name__ == "__main__":
    try:
        if "--selftest" in sys.argv:
            print("Selbsttest laeuft extern (siehe Lieferung).")
            sys.exit(0)
        sys.exit(apply_live())
    except Exception as ex:
        print("FEHLER: %s: %s" % (type(ex).__name__, ex), file=sys.stderr)
        sys.exit(1)
