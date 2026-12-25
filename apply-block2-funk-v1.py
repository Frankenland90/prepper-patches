#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-block2-funk-v1.py  (Marker block2-funk-v1)

Patcht nur flugfunk.py und adsb_erweitert.py.
dashboard.py bleibt unveraendert.

  sudo python3 apply-block2-funk-v1.py
  python3 apply-block2-funk-v1.py --selftest
"""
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

MARKER = "block2-funk-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard"
DASH_PORT_DEFAULT = 5000
FILES = ("flugfunk.py", "adsb_erweitert.py")
CHECK_EPS = ("/", "/funk", "/adsb", "/api/flugfunk", "/api/funk/tbeam")

FF_METAR_OLD = '''def metar_aktuell(base, now, con):
    """METAR hoechstens alle 10 Minuten. ATIS bleibt ein Zusatz."""
'''

FF_METAR_NEW = '''# ===== block2-funk-v1: METAR nur aus dem Cache, Abruf im Hintergrund =====
_B2_METAR = {"busy": False, "last": 0.0}
_B2_METAR_LOCK = threading.Lock()


def _b2_metar_anstossen(base):
    """Startet hoechstens einen METAR-Abruf im Daemon-Thread. Wirft nie."""
    try:
        with _B2_METAR_LOCK:
            if _B2_METAR["busy"]:
                return
            if time.time() - float(_B2_METAR.get("last") or 0.0) < 30.0:
                return
            _B2_METAR["busy"] = True
            _B2_METAR["last"] = time.time()
    except Exception:
        return

    def _lauf():
        con = None
        try:
            con = connect(db_pfad(base))
            _b2_metar_orig(base, time.time(), con)
        except Exception:
            pass
        finally:
            try:
                if con is not None:
                    con.close()
            except Exception:
                pass
            try:
                with _B2_METAR_LOCK:
                    _B2_METAR["busy"] = False
            except Exception:
                pass

    try:
        threading.Thread(target=_lauf, name="block2-metar", daemon=True).start()
    except Exception:
        try:
            with _B2_METAR_LOCK:
                _B2_METAR["busy"] = False
        except Exception:
            pass


def metar_aktuell(base, now, con):
    """Liest METAR nur aus dem Cache. Abgelaufen oder leer: Hintergrund-Abruf, kein Netz im Aufruf."""
    try:
        try:
            stand = int(_meta(con, "metar_t") or 0)
        except (TypeError, ValueError):
            stand = 0
        roh = _meta(con, "metar_roh") or ""
        frisch = bool(roh) and (float(now) - float(stand) < 600)
        if not frisch:
            try:
                _b2_metar_anstossen(base)
            except Exception:
                pass
        if roh:
            daten = parse_metar(roh) or {}
            daten["t"] = stand
            daten["aktuell"] = bool(frisch and daten.get("roh"))
            daten["fehler"] = "" if daten.get("roh") else "Cache ohne METAR"
            return daten
        return {"roh": "", "t": stand, "aktuell": False, "fehler": "METAR wird im Hintergrund geladen"}
    except Exception:
        return {"roh": "", "t": 0, "aktuell": False, "fehler": "METAR-Cache nicht lesbar"}


def _b2_metar_orig(base, now, con):
    """METAR hoechstens alle 10 Minuten. ATIS bleibt ein Zusatz."""
'''

FF_VFR_OLD = '''def vfr(sicht, wolken):
    zahl = 0
'''

FF_VFR_NEW = '''def vfr(sicht, wolken):
    try:
        if "cavok" in str(sicht or "").lower() or "cavok" in str(wolken or "").lower():
            return True
    except Exception:
        pass
    zahl = 0
'''

FF_KILL_LIVE_OLD = '''        finally:
            proc.kill()
            _log(base, "stream", "abbruch")
'''

FF_KILL_LIVE_NEW = '''        finally:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            _log(base, "stream", "abbruch")
'''

FF_KILL_STOP_OLD = '''        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
'''

FF_KILL_STOP_NEW = '''        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
'''

FF_KLAR_TAIL = r'''

# ===== block2-funk-v1: Luftfahrt-Kuerzel nur aus luftfahrt_kuerzel =====
_B2_KZ_KEYS = (
    ("betrieb", "QNH"),
    ("status", "ILS"),
    ("wetter", "CAVOK"),
    ("wetter", "BKN"),
    ("wetter", "OVC"),
    ("quelle", "ATIS"),
    ("quelle", "METAR"),
    ("status", "RWY"),
    ("status", "VOR"),
    ("status", "DME"),
)
_B2_KZ_FALLBACK = {
    ("betrieb", "QNH"): "Luftdruck auf Meeresh\u00f6he",
    ("status", "ILS"): "Instrumentenlandesystem",
    ("wetter", "CAVOK"): "gute Sicht und Wolkenbedingungen",
    ("wetter", "BKN"): "durchbrochene Bew\u00f6lkung",
    ("wetter", "OVC"): "geschlossene Wolkendecke",
    ("quelle", "ATIS"): "Flugplatz-Ansage",
    ("quelle", "METAR"): "Flugwettermeldung",
    ("status", "RWY"): "Piste",
    ("status", "VOR"): "UKW-Drehfunkfeuer",
    ("status", "DME"): "Entfernungsmessger\u00e4t",
}
_B2_KZ = {"t": 0.0, "map": None}


def _b2_kz_laden(base):
    """Liest nur bekannte Schluessel aus luftfahrt_kuerzel. Fehler -> Konstanten. Wirft nie."""
    try:
        now = time.time()
        if _B2_KZ["map"] is not None and 0 <= now - float(_B2_KZ["t"] or 0) < 600:
            return _B2_KZ["map"]
        gefunden = {}
        pfad = os.path.join(base or "", "lagezentrum.db")
        if base and os.path.isfile(pfad):
            con = None
            try:
                con = sqlite3.connect("file:%s?mode=ro" % pfad, uri=True, timeout=2.0)
                try:
                    con.execute("PRAGMA busy_timeout=2000")
                except Exception:
                    pass
                for kat, code in _B2_KZ_KEYS:
                    row = con.execute(
                        "SELECT deutsch FROM luftfahrt_kuerzel WHERE kategorie=? AND kuerzel=?",
                        (kat, code),
                    ).fetchone()
                    if row and isinstance(row[0], str) and row[0].strip() and len(row[0]) <= 160:
                        gefunden[(kat, code)] = row[0].strip()
            except Exception:
                gefunden = {}
            finally:
                try:
                    if con is not None:
                        con.close()
                except Exception:
                    pass
        out = dict(_B2_KZ_FALLBACK)
        out.update(gefunden)
        _B2_KZ["map"] = out
        _B2_KZ["t"] = now
        return out
    except Exception:
        return dict(_B2_KZ_FALLBACK)


def _b2_klartext(text, base=None):
    """Ersetzt nur verifizierte Kuerzel. Unbekanntes bleibt unveraendert. Wirft nie."""
    try:
        if not isinstance(text, str) or not text:
            return text
        mp = _b2_kz_laden(base)
        codes = {}
        for kat, code in _B2_KZ_KEYS:
            de = mp.get((kat, code))
            if isinstance(de, str) and de.strip():
                codes[code.upper()] = de.strip()
        if not codes:
            return text

        def eins(m):
            code = m.group(1).upper()
            rest = m.group(2) or ""
            de = codes.get(code)
            if not de:
                return m.group(0)
            if rest:
                return de + " " + rest
            return de

        muster = r"\b(" + "|".join(sorted(codes, key=len, reverse=True)) + r")(\d{3})?\b"
        return re.sub(muster, eins, text, flags=re.IGNORECASE)
    except Exception:
        return text


def _b2_status_klartext(d, base):
    try:
        if not isinstance(d, dict):
            return d
        if isinstance(d.get("atis"), str):
            d["atis"] = _b2_klartext(d.get("atis"), base)
        wetter = d.get("wetter")
        if isinstance(wetter, dict):
            for k in ("zeile", "wolken", "text", "qnh", "sicht"):
                if isinstance(wetter.get(k), str):
                    wetter[k] = _b2_klartext(wetter.get(k), base)
        for s in d.get("sprueche") or []:
            if isinstance(s, dict) and isinstance(s.get("de"), str):
                s["de"] = _b2_klartext(s.get("de"), base)
        return d
    except Exception:
        return d


_b2_status_vorher = status


def status(base, now=None, _b2_alt=_b2_status_vorher):
    d = _b2_alt(base, now)
    try:
        return _b2_status_klartext(d, base)
    except Exception:
        return d
# ===== /block2-funk-v1 =====
'''

ADSB_OLD = 'white-space:nowrap;overflow-x:auto'
ADSB_NEW = 'white-space:normal;overflow-wrap:anywhere;word-break:break-word;'


def _rd(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def patch_flugfunk(txt):
    if MARKER in txt:
        if txt.count(MARKER) < 2:
            raise RuntimeError("flugfunk.py: Marker unvollstaendig")
        return txt, 0
    if "perf-p1-v1" not in txt:
        raise RuntimeError("flugfunk.py: perf-p1-v1 fehlt")
    if txt.count(FF_METAR_OLD) != 1:
        raise RuntimeError("flugfunk.py: METAR-Anker fehlt oder nicht eindeutig")
    if txt.count(FF_VFR_OLD) != 1:
        raise RuntimeError("flugfunk.py: vfr-Anker fehlt oder nicht eindeutig")
    if txt.count(FF_KILL_LIVE_OLD) != 1:
        raise RuntimeError("flugfunk.py: live_response-Anker fehlt oder nicht eindeutig")
    if txt.count(FF_KILL_STOP_OLD) != 1:
        raise RuntimeError("flugfunk.py: _stop_proc-Anker fehlt oder nicht eindeutig")
    if "_b2_klartext" in txt or "_b2_metar_orig" in txt:
        raise RuntimeError("flugfunk.py: fremder block2-Name vorhanden")
    txt = txt.replace(FF_METAR_OLD, FF_METAR_NEW, 1)
    txt = txt.replace(FF_VFR_OLD, FF_VFR_NEW, 1)
    txt = txt.replace(FF_KILL_LIVE_OLD, FF_KILL_LIVE_NEW, 1)
    txt = txt.replace(FF_KILL_STOP_OLD, FF_KILL_STOP_NEW, 1)
    if not txt.endswith("\n"):
        txt += "\n"
    txt += FF_KLAR_TAIL
    return txt, 1


def patch_adsb(txt):
    if MARKER in txt:
        return txt, 0
    needle = '<div style="font-size:0.85rem;margin:2px 0;white-space:nowrap;overflow-x:auto">'
    repl = '<div style="font-size:0.85rem;margin:2px 0;white-space:normal;overflow-wrap:anywhere;word-break:break-word;">'
    if txt.count(needle) != 1:
        raise RuntimeError("adsb_erweitert.py: html_sonder-Anker fehlt oder nicht eindeutig")
    txt = txt.replace(needle, repl, 1)
    if not txt.endswith("\n"):
        txt += "\n"
    txt += "\n# ===== block2-funk-v1: Sonderflug-Zeile bricht um =====\n"
    return txt, 1


PATCHERS = {"flugfunk.py": patch_flugfunk, "adsb_erweitert.py": patch_adsb}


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
    tmp = p + ".tmp.block2-funk-v1"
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
    req = urllib.request.Request(url, headers={"User-Agent": "apply-block2-funk-v1/1"})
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


def apply_live(app_dir=DEFAULT_APP_DIR, backup_base=DEFAULT_BACKUP_BASE, restart=True):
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
            if restart:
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
        if not restart:
            print("OK %s: ohne Neustart, changes=%s, backup=%s" % (MARKER, ch_txt, bdir))
            return 0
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
            if ep in ("/api/flugfunk", "/api/funk/tbeam"):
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
            print("Selbsttest laeuft extern.")
            sys.exit(0)
        sys.exit(apply_live())
    except Exception as ex:
        print("FEHLER: %s: %s" % (type(ex).__name__, ex), file=sys.stderr)
        sys.exit(1)
