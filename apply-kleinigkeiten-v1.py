#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-kleinigkeiten-v1.py  (Marker kleinigkeiten-v1)

Sammel-Patch fuer kleine Fixes auf BND-Prepper
(exakte Live-Basis s1 -> s2 -> s3 -> mesh1-mmsc-qnh-v1 -> wetter-p0-v1 -> wetter-s4-v1 -> wetter-s5-v1):
  1. tbeam_status.py (/funk, T-Beam-Kachel, Zeile "Spannung ... Ladestand"):
     bv_s enthaelt bereits " V" (bv_s = "%s V" % ...), soc_s haengte nochmals " V" an
     -> "4,18 V V (ca. 97 %)". Fix: das zweite " V" entfaellt -> "4,18 V (ca. 97 %)".
     Fehlt tbeam_status.py oder ist der Anker weder im alten noch im neuen Zustand eindeutig,
     bricht der Patch VOR jeder Aenderung ab (nichts wird geraten).
  2. dashboard.py _fq_lernen() (Forst (QNH)):
     Ist EDDN ATIS/METAR nicht frisch (qc != OK / fehlt / Standby), wird als klar markierte
     Ersatz-Referenz der frische Open-Meteo-Luftdruck pressure_msl aus dem bereits vorhandenen
     Abruf fetch_wetter() (data_store["wetter"]) genutzt. KEIN neuer HTTP-Aufruf: der bestehende
     Open-Meteo-Abruf fragt zusaetzlich current=...,pressure_msl ab.
     Frisch = Abruf ok, nicht kept/stale/_keepLastTs, Hoechstalter 2 h, Kachel 1 nicht offline.
     Ist auch Open-Meteo nicht frisch -> nichts lernen.
     Alle Regeln bleiben: qnh_isa_reset_v1=1, reines ICAO-ISA-QNH (_fwf_qnh), |delta| <= 15 hPa,
     Drucksturz-Filter (|dP/3h| >= 3,0 hPa), MAD-Filter, Kaltstart < 10, Shrinkage, 30-Tage-Halbwertszeit.
     Neue Spalte forst_qnh_mos.ref_quelle ("eddn"/"open_meteo") per ALTER TABLE in try-except,
     bestehende Zeilen bleiben erhalten (NULL = Altbestand vor diesem Patch).
     Zusaetzlich meta fq_ref_letzte / fq_ref_letzte_t.

Aufruf:
  sudo python3 apply-kleinigkeiten-v1.py
  python3 apply-kleinigkeiten-v1.py --selftest
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

MARKER = "kleinigkeiten-v1"
BASE_MARKER = "wetter-s5-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard.service"
DASH_PORT_DEFAULT = 5000

TB_OLD = '        soc_s = ("%s V (ca. %d %%)" % (bv_s, soc)) if (bv is not None and soc is not None) else bv_s\n'
TB_NEW = ('        soc_s = ("%s (ca. %d %%)" % (bv_s, soc)) if (bv is not None and soc is not None) else bv_s'
          '  # kleinigkeiten-v1: bv_s enthaelt bereits " V"\n')
TB_BV = 'bv_s = ("%s V" % _fmt_de_comma(bv, 2))'


def _rd(p: str) -> str:
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _fmg_ids():
    try:
        import pwd
        import grp
        return pwd.getpwnam("fmg").pw_uid, grp.getgrnam("fmg").gr_gid
    except Exception:
        return None


def _chown_fmg(p: str) -> None:
    try:
        ids = _fmg_ids()
        if ids and hasattr(os, "geteuid") and os.geteuid() == 0 and os.path.exists(p):
            os.chown(p, ids[0], ids[1])
    except Exception:
        pass


def _wr_atomic(p: str, txt: str) -> None:
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp.kleinigkeiten"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
    if st is not None:
        try:
            shutil.copymode(p, tmp)
        except Exception:
            pass
        try:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(tmp, st.st_uid, st.st_gid)
        except Exception:
            pass
    os.replace(tmp, p)
    _chown_fmg(p)


def _sha(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(65536), b""):
            h.update(ch)
    return h.hexdigest()


def _replace_once(txt: str, old: str, new: str, label: str) -> str:
    cnt = txt.count(old)
    if cnt != 1:
        raise RuntimeError("%s: Anker nicht eindeutig (count=%d)" % (label, cnt))
    return txt.replace(old, new, 1)


def _detect_dash_port(app_dir: str) -> int:
    try:
        cp = os.path.join(app_dir, "config.py")
        if os.path.isfile(cp):
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", _rd(cp), re.M)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return DASH_PORT_DEFAULT


# =============================================================================
# 1. tbeam_status.py: doppeltes " V"
# =============================================================================
def patch_tbeam_status(txt: str) -> tuple[str, int]:
    try:
        if MARKER in txt and TB_NEW in txt:
            if TB_OLD in txt:
                raise RuntimeError("tbeam_status.py: alter und neuer Zustand gleichzeitig vorhanden")
            return txt, 0
        if TB_BV not in txt:
            raise RuntimeError("tbeam_status.py: bv_s-Definition nicht gefunden (Aufbau anders als lokal bekannt)")
        if txt.count(TB_OLD) != 1:
            raise RuntimeError("tbeam_status.py: soc_s-Anker nicht eindeutig (count=%d)" % txt.count(TB_OLD))
        return txt.replace(TB_OLD, TB_NEW, 1), 1
    except RuntimeError:
        raise
    except Exception as ex:
        raise RuntimeError("tbeam_status.py: %s: %s" % (type(ex).__name__, ex))


# =============================================================================
# 2. dashboard.py: Open-Meteo pressure_msl im bestehenden Abruf + QNH-Fallback
# =============================================================================
FW_OLD_URL = "current=temperature_2m,weather_code&daily="
FW_NEW_URL = "current=temperature_2m,weather_code,pressure_msl&daily="

FW_OLD_RET = '''            "sunshine": sun_today,
            "days": days
        }
'''
FW_NEW_RET = '''            "sunshine": sun_today,
            "days": days,
            "pressure_msl": _kl_pmsl,  # kleinigkeiten-v1: Open-Meteo QNH-Ersatz fuer Forst (QNH)
            "pressure_msl_t": _kl_t
        }
'''
FW_OLD_SUN = "        sun_today = days[0][\"sun\"] if days else None\n"
FW_NEW_SUN = '''        sun_today = days[0]["sun"] if days else None
        try:  # kleinigkeiten-v1: kein neuer HTTP-Aufruf, nur Zusatzfeld des bestehenden Abrufs
            import time as _kl_time
            _kl_pmsl = current.get("pressure_msl")
            _kl_pmsl = float(_kl_pmsl) if _kl_pmsl is not None else None
            if _kl_pmsl is not None and not (900.0 <= _kl_pmsl <= 1080.0):
                _kl_pmsl = None
            _kl_t = _kl_time.time()
        except Exception:
            _kl_pmsl, _kl_t = None, None
'''

FQ_OLD_COLS = '            for col, typ in (("err_roh_hpa", "REAL"), ("err_kal_hpa", "REAL")):\n'
FQ_NEW_COLS = '            for col, typ in (("err_roh_hpa", "REAL"), ("err_kal_hpa", "REAL"), ("ref_quelle", "TEXT")):  # kleinigkeiten-v1\n'

FQ_OLD_EDDN_END = '''                    if v is not None and 900.0 <= v <= 1080.0:
                        return v
        except Exception:
            pass
        return None
'''
FQ_NEW_OM = '''
    _FQ_OM_MAX_ALTER_S = 7200.0  # kleinigkeiten-v1: Open-Meteo-Ersatz hoechstens 2 h alt

    def _fq_open_meteo(d, now):
        """kleinigkeiten-v1: Frischer Open-Meteo-Luftdruck pressure_msl (Meereshoehe ~ QNH) aus dem
        bestehenden Abruf fetch_wetter() / data_store["wetter"]. Kein neuer HTTP-Aufruf. -> hPa oder None."""
        try:
            slot = (globals().get("data_store") or {}).get("wetter")
            if not isinstance(slot, dict):
                return None
            v = slot.get("value") if "value" in slot else slot
            if not isinstance(v, dict):
                return None
            if v.get("kept") or v.get("stale") or "_keepLastTs" in v or slot.get("kept"):
                return None
            k1 = (d or {}).get("kachel1") if isinstance(d, dict) else None
            if isinstance(k1, dict) and k1.get("offline"):
                return None
            p = _fwf_num(v.get("pressure_msl"))
            t = _fwf_num(v.get("pressure_msl_t"))
            if p is None or t is None:
                return None
            alter = float(now) - float(t)
            if alter < -300.0 or alter > _FQ_OM_MAX_ALTER_S:
                return None
            if not (900.0 <= p <= 1080.0):
                return None
            return p
        except Exception:
            return None

    def _fq_ref_merken(quelle, now):
        """kleinigkeiten-v1: letzte Referenzquelle in forst_qnh_mos_meta festhalten (nur Info)."""
        try:
            con = _fq_con(rw=True)
            if con is None:
                return
            try:
                with con:
                    con.execute("CREATE TABLE IF NOT EXISTS forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('fq_ref_letzte', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(quelle),))
                    con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('fq_ref_letzte_t', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(now),))
            finally:
                con.close()
        except Exception:
            pass
'''

FQ_OLD_LERN = '''            eq = _fq_eddn(d, now)
            if eq is None:
                return False
'''
FQ_NEW_LERN = '''            eq = _fq_eddn(d, now)
            ref_quelle = "eddn"
            if eq is None:
                # kleinigkeiten-v1: EDDN fehlt/veraltet/Standby -> frischer Open-Meteo-Luftdruck als Ersatz-Referenz
                eq = _fq_open_meteo(d, now)
                ref_quelle = "open_meteo"
            if eq is None:
                return False
'''

FQ_OLD_INS = '''                        con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa, err_roh_hpa, err_kal_hpa) VALUES (?,?,?,?,?,?,?)",
                                    (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3),
                                     round(err_roh, 3) if ist_aktiv else None, round(err_kal, 3) if ist_aktiv else None))
'''
FQ_NEW_INS = '''                        _kl_cols = {x[1] for x in con.execute("PRAGMA table_info(forst_qnh_mos)").fetchall()}
                        if "ref_quelle" in _kl_cols:
                            con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa, err_roh_hpa, err_kal_hpa, ref_quelle) VALUES (?,?,?,?,?,?,?,?)",
                                        (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3),
                                         round(err_roh, 3) if ist_aktiv else None, round(err_kal, 3) if ist_aktiv else None, ref_quelle))
                        else:
                            con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa, err_roh_hpa, err_kal_hpa) VALUES (?,?,?,?,?,?,?)",
                                        (now, r, round(b["qnh_hpa"], 3), round(eq, 3), round(delta, 3),
                                         round(err_roh, 3) if ist_aktiv else None, round(err_kal, 3) if ist_aktiv else None))
'''

FQ_OLD_RET_TRUE = '''            ep[r].append((now, round(delta, 3)))
            if len(ep[r]) > _FQ_MAX_N:
                del ep[r][0:len(ep[r]) - _FQ_MAX_N]
            return True
'''
FQ_NEW_RET_TRUE = '''            ep[r].append((now, round(delta, 3)))
            if len(ep[r]) > _FQ_MAX_N:
                del ep[r][0:len(ep[r]) - _FQ_MAX_N]
            _fq_ref_merken(ref_quelle, now)
            return True
'''


def patch_dashboard(txt: str) -> tuple[str, int]:
    try:
        if MARKER in txt:
            return txt, 0
        if BASE_MARKER not in txt:
            raise RuntimeError("dashboard.py: Basis %s fehlt" % BASE_MARKER)
        if "def _fq_lernen(d, now):" not in txt or "def fetch_wetter():" not in txt:
            raise RuntimeError("dashboard.py: _fq_lernen/fetch_wetter fehlt")
        out = txt
        out = _replace_once(out, FW_OLD_URL, FW_NEW_URL, "dashboard:fetch_wetter_url")
        out = _replace_once(out, FW_OLD_SUN, FW_NEW_SUN, "dashboard:fetch_wetter_sun")
        out = _replace_once(out, FW_OLD_RET, FW_NEW_RET, "dashboard:fetch_wetter_return")
        out = _replace_once(out, FQ_OLD_COLS, FQ_NEW_COLS, "dashboard:_fq_ensure_cols")
        out = _replace_once(out, FQ_OLD_EDDN_END, FQ_OLD_EDDN_END + FQ_NEW_OM, "dashboard:_fq_eddn_ende")
        out = _replace_once(out, FQ_OLD_LERN, FQ_NEW_LERN, "dashboard:_fq_lernen_ref")
        out = _replace_once(out, FQ_OLD_INS, FQ_NEW_INS, "dashboard:_fq_lernen_insert")
        out = _replace_once(out, FQ_OLD_RET_TRUE, FQ_NEW_RET_TRUE, "dashboard:_fq_lernen_ende")
        return out, 1
    except RuntimeError:
        raise
    except Exception as ex:
        raise RuntimeError("dashboard.py: %s: %s" % (type(ex).__name__, ex))


# =============================================================================
# Live-Rollout, _wait_boot, Verifikation & automatischer Rollback
# =============================================================================
def _http_get(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "apply-kleinigkeiten-v1/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def _wait_boot(port: int, max_s: int = 180) -> bool:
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


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _count_tracebacks(service: str, since_ts: float) -> int:
    try:
        since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
        r = _run(["journalctl", "-u", service, "--since", since_str, "--no-pager"], check=False)
        return r.stdout.count("Traceback (most recent call last)")
    except Exception:
        return 0


def apply_live(app_dir: str = DEFAULT_APP_DIR, backup_base: str = DEFAULT_BACKUP_BASE) -> int:
    try:
        targets = [
            ("dashboard.py", patch_dashboard),
            ("tbeam_status.py", patch_tbeam_status),
        ]
        paths = {fn: os.path.join(app_dir, fn) for fn, _ in targets}
        for fn, p in paths.items():
            if not os.path.isfile(p):
                print("FEHLER: Datei fehlt: %s (nichts geaendert)" % p, file=sys.stderr)
                return 2
        dash_txt = _rd(paths["dashboard.py"])
        if BASE_MARKER not in dash_txt:
            print("FEHLER: Basis %s fehlt in dashboard.py (nichts geaendert)" % BASE_MARKER, file=sys.stderr)
            return 2

        # Vorab alles berechnen und pruefen, bevor irgendetwas geschrieben wird
        try:
            new_texts, changes = {}, {}
            for fn, pfn in targets:
                new_texts[fn], changes[fn] = pfn(_rd(paths[fn]))
        except Exception as ex:
            print("FEHLER: %s (nichts geaendert)" % ex, file=sys.stderr)
            return 2
        with tempfile.TemporaryDirectory() as tmp:
            for fn, txt in new_texts.items():
                fp = os.path.join(tmp, fn)
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(txt)
                py_compile.compile(fp, doraise=True)

        if not any(changes.values()):
            print("OK %s: bereits installiert, 0 Aenderungen" % MARKER)
            return 0

        ts = time.strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(backup_base, "%s-%s" % (MARKER, ts))
        os.makedirs(bdir, exist_ok=True)
        _chown_fmg(os.path.dirname(bdir))
        _chown_fmg(bdir)
        for fn, p in paths.items():
            shutil.copy2(p, os.path.join(bdir, fn))
            _chown_fmg(os.path.join(bdir, fn))
    except Exception as ex:
        print("FEHLER vor Aenderung: %s: %s (nichts geaendert)" % (type(ex).__name__, ex), file=sys.stderr)
        return 2

    def rollback(reason: str) -> int:
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        try:
            for fn, p in paths.items():
                bp = os.path.join(bdir, fn)
                if os.path.isfile(bp):
                    shutil.copy2(bp, p)
                    _chown_fmg(p)
            _run(["systemctl", "restart", DASH_SVC], check=False)
            _wait_boot(_detect_dash_port(app_dir), max_s=120)
        except Exception as ex:
            print("ROLLBACK-Fehler: %s" % ex, file=sys.stderr)
        return 1

    try:
        for fn, txt in new_texts.items():
            if changes[fn]:
                _wr_atomic(paths[fn], txt)

        t_restart = time.time()
        _run(["systemctl", "restart", DASH_SVC])
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)

        codes = {}
        for ep in ("/", "/wetter", "/funk", "/adsb", "/umwelt", "/api/wetter"):
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=15.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep == "/funk":
                html = body.decode("utf-8", "replace")
                if re.search(r"\d,\d+ V V\b", html):
                    return rollback("T-Beam zeigt weiterhin doppeltes V")
            if ep == "/wetter":
                html = body.decode("utf-8", "replace")
                if "safeUrl(" not in html:
                    return rollback("F-17 Regression: safeUrl fehlt auf /wetter")
            if ep == "/api/wetter":
                j = json.loads(body.decode("utf-8", "replace"))
                m1 = j.get("mesh1_nodes") or {}
                if not (m1.get("nur_anzeige_temp_rh") is True and m1.get("median_temp_c") is None and m1.get("median_rh") is None):
                    return rollback("mesh1-mmsc-qnh-v1 Regression in /api/wetter: %s" % m1)

        tb = _count_tracebacks(DASH_SVC, t_restart)
        if tb > 0:
            return rollback("%d neue Tracebacks in %s" % (tb, DASH_SVC))

        ch_s = "/".join("%s:%d" % (k.split(".")[0], v) for k, v in changes.items())
        print("OK %s: port=%d, http=%s, tb=%d, changes=%s, backup=%s" % (
            MARKER, port,
            "/".join("%s:%d" % (k, v) for k, v in codes.items()),
            tb, ch_s, bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


# =============================================================================
# Selbsttest (--selftest)
# =============================================================================
def _load_mod(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _build_baseline(dst: str) -> None:
    src = "/workspace/wetter-zentral-s1/live"
    if not os.path.isdir(src):
        raise RuntimeError("Baseline-Verzeichnis fehlt: %s" % src)
    shutil.copytree(src, dst, dirs_exist_ok=True)
    s1 = _load_mod("/workspace/apply-wetter-zentral-s1.py", "klst_s1")
    s2 = _load_mod("/workspace/apply-wetter-zentral-s2.py", "klst_s2")
    s3 = _load_mod("/workspace/apply-wetter-zentral-s3.py", "klst_s3")
    m1 = _load_mod("/workspace/apply-mesh1-mmsc-qnh.py", "klst_m1")
    p0 = _load_mod("/workspace/apply-wetter-p0.py", "klst_p0")
    s4 = _load_mod("/workspace/apply-wetter-s4.py", "klst_s4")
    s5 = _load_mod("/workspace/apply-wetter-s5.py", "klst_s5")

    def run_p(fn, fname, *args):
        p = os.path.join(dst, fname)
        res = fn(_rd(p), *args)
        if isinstance(res, tuple):
            res = res[0]
        with open(p, "w", encoding="utf-8") as f:
            f.write(res)

    def dash_info():
        b = open(os.path.join(dst, "dashboard.py"), "rb").read()
        return hashlib.sha256(b).hexdigest()[:16], len(b)

    for fn, fname in ((s1.patch_acars, "acars_wetter.py"), (s1.patch_adsb, "adsb_erweitert.py"),
                      (s1.patch_mos, "wetter_mos.py"), (s1.patch_wetter_page, "wetter_page.py"),
                      (s1.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)
    run_p(s1.patch_fullcheck, "fullcheck.sh", *dash_info())
    for fn, fname in ((s2.patch_mos, "wetter_mos.py"), (s2.patch_wetter_page, "wetter_page.py"),
                      (s2.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)
    run_p(s2.patch_fullcheck, "fullcheck.sh", *dash_info())
    for fn, fname in ((s3.patch_mos, "wetter_mos.py"), (s3.patch_wetter_page, "wetter_page.py")):
        run_p(fn, fname)
    for fn, fname in ((m1.patch_mos, "wetter_mos.py"), (m1.patch_page, "wetter_page.py")):
        run_p(fn, fname)
    for fn, fname in ((p0.patch_wetter_mos, "wetter_mos.py"), (p0.patch_dashboard, "dashboard.py"),
                      (p0.patch_adsb, "adsb_erweitert.py")):
        run_p(fn, fname)
    for fn, fname in ((s4.patch_wetter_mos, "wetter_mos.py"), (s4.patch_wetter_page, "wetter_page.py"),
                      (s4.patch_adsb, "adsb_erweitert.py"), (s4.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)
    for fn, fname in ((s5.patch_wetter_mos, "wetter_mos.py"), (s5.patch_wetter_page, "wetter_page.py"),
                      (s5.patch_dashboard, "dashboard.py")):
        run_p(fn, fname)
    for cand in ("/workspace/forst-wetter-work/sim/tbeam_status.py", "/workspace/kaeswasser-sync/tree/tbeam_status.py"):
        if os.path.isfile(cand):
            shutil.copy2(cand, os.path.join(dst, "tbeam_status.py"))
            break


def _extract_fq_ns(dash_txt: str, db_path: str) -> dict:
    def dedent4(s: str) -> str:
        return "\n".join(ln[4:] if ln.startswith("    ") else ln for ln in s.splitlines())
    i_start = dash_txt.index("    import os as _fwf_os")
    i_end = dash_txt.index("    _FWF_JS", i_start)
    j_start = dash_txt.index('    _FQ_QUELLE = "forst_qnh"')
    j_end = dash_txt.index("    def _fq_kachel3_offset(", j_start)
    ns = {"app": None, "__name__": "fq_kl_test", "DATABASE_PATH": db_path}
    exec(compile(dedent4(dash_txt[i_start:i_end]), "fwf_kl", "exec"), ns)
    ns["_fwf_db"] = lambda: db_path
    exec(compile(dedent4(dash_txt[j_start:j_end]), "fq_kl", "exec"), ns)
    ns["_fq_db"] = lambda: db_path
    return ns


def _extract_fetch_wetter(dash_txt: str):
    i = dash_txt.index("\ndef fetch_wetter():") + 1
    j = dash_txt.index("\ndef ", i + 5)
    return dash_txt[i:j]


def _rows(db, sql):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def selftest() -> int:
    passed = 0

    def ck(cond, msg):
        nonlocal passed
        if not cond:
            raise AssertionError("FEHLER: %s" % msg)
        passed += 1

    T0 = 1798000000.0
    with tempfile.TemporaryDirectory(prefix="kleinigkeiten-st-") as tmp:
        base = os.path.join(tmp, "app")
        _build_baseline(base)
        dash_p = os.path.join(base, "dashboard.py")
        tb_p = os.path.join(base, "tbeam_status.py")
        mos_p = os.path.join(base, "wetter_mos.py")
        page_p = os.path.join(base, "wetter_page.py")
        adsb_p = os.path.join(base, "adsb_erweitert.py")
        ck(os.path.isfile(tb_p), "tbeam_status.py Kopie fuer Selbsttest vorhanden")
        ck(BASE_MARKER in _rd(dash_p), "Basis wetter-s5-v1 in dashboard.py")
        files = [dash_p, tb_p, mos_p, page_p, adsb_p]
        orig_sha = {p: _sha(p) for p in files}
        orig_txt = {p: _rd(p) for p in files}

        # 1. Erstlauf
        dash1, cd1 = patch_dashboard(orig_txt[dash_p])
        tb1, ct1 = patch_tbeam_status(orig_txt[tb_p])
        ck(cd1 == 1 and ct1 == 1, "Erstlauf aendert dashboard.py und tbeam_status.py")
        # 2. Idempotenz
        dash2, cd2 = patch_dashboard(dash1)
        tb2, ct2 = patch_tbeam_status(tb1)
        ck(cd2 == 0 and ct2 == 0 and dash2 == dash1 and tb2 == tb1, "Idempotenz 2. Lauf = 0")
        # Basis-Schutz
        try:
            patch_dashboard(orig_txt[dash_p].replace(BASE_MARKER, "x"))
            ck(False, "fehlende Basis muss abbrechen")
        except RuntimeError:
            ck(True, "fehlende Basis bricht ab")
        # unbekannter tbeam-Aufbau -> Abbruch ohne Raten
        try:
            patch_tbeam_status(orig_txt[tb_p].replace(TB_OLD, "        soc_s = bv_s\n"))
            ck(False, "unbekannter tbeam-Anker muss abbrechen")
        except RuntimeError:
            ck(True, "unbekannter tbeam-Anker bricht ab")
        # zweite lokale Kopie
        alt = "/workspace/kaeswasser-sync/tree/tbeam_status.py"
        if os.path.isfile(alt):
            a1, ca1 = patch_tbeam_status(_rd(alt))
            a2, ca2 = patch_tbeam_status(a1)
            ck(ca1 == 1 and ca2 == 0, "zweite tbeam-Kopie patchbar + idempotent")
        print("01 Patch + Idempotenz + Abbruch bei unbekanntem Anker ok")

        for p, t in ((dash_p, dash1), (tb_p, tb1)):
            _wr_atomic(p, t)
            r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", p], capture_output=True, text=True)
            ck(r.returncode == 0, "-W error py_compile %s: %s" % (os.path.basename(p), r.stderr))
        r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", os.path.abspath(__file__)], capture_output=True, text=True)
        ck(r.returncode == 0, "-W error py_compile Patch: %s" % r.stderr)
        # keine literalen HTML-Entities im Patch
        self_txt = _rd(os.path.abspath(__file__))
        for ent in (chr(38) + "amp;", chr(38) + "lt;", chr(38) + "gt;", chr(38) + "quot;", chr(38) + "#39;"):
            ck(ent not in self_txt, "HTML-Entity im Patch: %s" % ent)

        # 3. T-Beam: kein "V V"
        tbmod = _load_mod(tb_p, "tb_kl_test")
        src_soc = [ln for ln in tb1.splitlines() if ln.strip().startswith("soc_s = ")]
        ck(len(src_soc) == 1, "genau eine soc_s-Zeile")
        ns_soc = {"bv": 4.18, "soc": 97, "bv_s": "4,18 V", "_fmt_de_comma": getattr(tbmod, "_fmt_de_comma", None)}
        exec(src_soc[0].strip(), ns_soc)
        ck("V V" not in ns_soc.get("soc_s"), "kein V V")
        print("02 T-Beam-Spannung: %r (kein 'V V') ok" % ns_soc.get("soc_s"))

        # 4. fetch_wetter: pressure_msl aus bestehendem Abruf, kein neuer HTTP-Aufruf
        fw_src = _extract_fetch_wetter(dash1)
        calls = {"n": 0, "url": ""}

        class _Resp:
            def json(self):
                return {"current": {"temperature_2m": 3.4, "weather_code": 1, "pressure_msl": 1021.3},
                        "daily": {"time": ["2026-12-24"], "weather_code": [1], "temperature_2m_max": [4.0],
                                  "temperature_2m_min": [0.0], "sunshine_duration": [3600]}}

        class _Req:
            @staticmethod
            def get(url, timeout=10):
                calls["n"] += 1
                calls["url"] = url
                return _Resp()

        g = {"requests": _Req, "WEATHER_LAT": 49.557, "WEATHER_LON": 11.133,
             "datetime": __import__("datetime").datetime, "weather_icon": lambda c: "x",
             "update_fail_counter": lambda k, s: None}
        exec(compile(fw_src, "fw_kl", "exec"), g)
        w = g["fetch_wetter"]()
        ck(calls["n"] == 1 and "pressure_msl" in calls["url"] and calls["url"].count("api.open-meteo.com") == 1,
           "genau 1 bestehender Abruf mit pressure_msl: %s" % calls)
        ck(w.get("pressure_msl") == 1021.3 and w.get("temp") == 3.4 and abs(time.time() - w.get("pressure_msl_t", 0)) < 60,
           "fetch_wetter liefert pressure_msl + Zeit, temp unveraendert: %s" % w)
        print("03 fetch_wetter: 1 Abruf, pressure_msl=%s ok" % w.get("pressure_msl"))

        # 5. Open-Meteo-QNH-Fallback in _fq_lernen
        db_fq = os.path.join(tmp, "fq_kl.db")
        # Altbestand vor Patch simulieren: Tabelle ohne ref_quelle mit einer Zeile
        con = sqlite3.connect(db_fq)
        con.execute("CREATE TABLE forst_qnh_mos (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, regime TEXT NOT NULL, "
                    "forst_qnh REAL NOT NULL, eddn_qnh REAL NOT NULL, delta_hpa REAL NOT NULL)")
        con.execute("CREATE TABLE forst_qnh_mos_meta (k TEXT PRIMARY KEY, v TEXT)")
        con.execute("INSERT INTO forst_qnh_mos_meta (k, v) VALUES ('qnh_isa_reset_v1', '1')")
        con.execute("INSERT INTO forst_qnh_mos (t, regime, forst_qnh, eddn_qnh, delta_hpa) VALUES (?, 'nacht_normal', 1020.0, 1019.0, 1.0)", (T0 - 86400,))
        con.commit()
        con.close()
        ns = _extract_fq_ns(dash1, db_fq)
        ns["_fq_laden"](force=True)
        cols = [r[1] for r in _rows(db_fq, "PRAGMA table_info(forst_qnh_mos)")]
        alt_rows = _rows(db_fq, "SELECT regime, delta_hpa, ref_quelle FROM forst_qnh_mos")
        ck("ref_quelle" in cols and alt_rows == [("nacht_normal", 1.0, None)], "ALTER TABLE ref_quelle ohne Datenverlust: %s %s" % (cols, alt_rows))
        ck(_rows(db_fq, "SELECT v FROM forst_qnh_mos_meta WHERE k='qnh_isa_reset_v1'") == [("1",)], "qnh_isa_reset_v1=1 bleibt")

        ruhig = {"d3": -0.4, "vorlaeufig": False}
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1024.5, "pressure_hpa": 976.3, "tendenz": dict(ruhig)}
        d_eddn = {"kachel1": {"ok": True, "offline": False}, "kachel2": {"regime": "tag_normal", "boden": {"quellen": [
            {"key": "eddn_atis", "qc": "OK", "wert": {"qnh": 1024.0}}]}}}
        d_standby = {"kachel1": {"ok": True, "offline": False}, "kachel2": {"regime": "tag_normal", "boden": {"quellen": [
            {"key": "eddn_atis", "qc": "Standby", "wert": {"qnh": 1024.0}}]}}}

        def om(p, t, **kw):
            v = {"temp": 3.0, "pressure_msl": p, "pressure_msl_t": t}
            v.update(kw)
            ns["data_store"] = {"wetter": {"value": v, "updated": "x"}}

        def n_rows(regime="tag_normal"):
            return _rows(db_fq, "SELECT delta_hpa, ref_quelle, eddn_qnh FROM forst_qnh_mos WHERE regime='%s' ORDER BY id" % regime)

        def lern(d, t):
            ns["_FQ"]["lern_t"] = 0.0
            return ns["_fq_lernen"](d, t)

        # a) EDDN frisch -> eddn (auch wenn OM vorhanden)
        om(1010.0, T0)
        ck(lern(d_eddn, T0) is True and n_rows() == [(0.5, "eddn", 1024.0)], "EDDN frisch -> ref eddn: %s" % n_rows())
        # b) EDDN Standby + OM frisch -> open_meteo
        om(1023.0, T0 + 3600.0 - 600.0)
        ck(lern(d_standby, T0 + 3600.0) is True and n_rows()[-1] == (1.5, "open_meteo", 1023.0), "EDDN Standby + OM frisch -> open_meteo: %s" % n_rows())
        ck(_rows(db_fq, "SELECT v FROM forst_qnh_mos_meta WHERE k='fq_ref_letzte'") == [("open_meteo",)], "meta fq_ref_letzte=open_meteo")
        # c) beide alt -> kein Eintrag
        vor = len(n_rows())
        om(1023.0, T0 + 7200.0 - 3 * 3600.0)
        ck(lern(d_standby, T0 + 7200.0) is False and len(n_rows()) == vor, "beide alt -> kein Eintrag")
        om(1023.0, T0 + 7200.0, kept=True)
        ck(lern(d_standby, T0 + 7200.0) is False and len(n_rows()) == vor, "OM kept -> kein Eintrag")
        om(1023.0, T0 + 7200.0)
        d_off = dict(d_standby, kachel1={"ok": True, "offline": True})
        ck(lern(d_off, T0 + 7200.0) is False and len(n_rows()) == vor, "Kachel 1 offline -> kein Eintrag")
        ns["data_store"] = {}
        ck(lern(d_standby, T0 + 7200.0) is False and len(n_rows()) == vor, "kein OM-Stand -> kein Eintrag")
        # d) |delta| > 15 -> blockiert (OM)
        om(1000.0, T0 + 10800.0)
        ck(lern(d_standby, T0 + 10800.0) is False and len(n_rows()) == vor, "|delta| > 15 (OM) blockiert")
        # e) Drucksturz -> blockiert (OM)
        om(1023.0, T0 + 10800.0)
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1024.5, "pressure_hpa": 976.3, "tendenz": {"d3": -3.5, "vorlaeufig": False}}
        ck(lern(d_standby, T0 + 10800.0) is False and len(n_rows()) == vor, "Drucksturz (OM) blockiert")
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1024.5, "pressure_hpa": 976.3, "tendenz": dict(ruhig)}
        # f) MAD-Filter bleibt aktiv (OM): >= 10 Episoden, dann Ausreisser +8 hPa
        t = T0 + 14400.0
        for i in range(12):
            om(1023.0 + (0.1 if i % 2 else -0.1), t)
            lern(d_standby, t)
            t += 3600.0
        ep_vor = len(ns["_FQ"]["ep"]["tag_normal"])
        ck(ep_vor >= 10, "genug Episoden fuer MAD: %d" % ep_vor)
        ns["_fwf_baro"] = lambda d=None, now=None: {"qnh_hpa": 1032.5, "pressure_hpa": 984.0, "tendenz": dict(ruhig)}
        om(1023.0, t)
        res_mad = lern(d_standby, t)
        ck(res_mad is False and len(ns["_FQ"]["ep"]["tag_normal"]) == ep_vor, "MAD-Filter (OM) blockiert Ausreisser")
        ck(ns["_FQ_SHRINK_AB"] == 10 and ns["_FQ_AKTIV_AB"] == 50 and ns["_FQ_HALBWERT_T"] == 30.0 and ns["_FQ_OFFSET_MAX"] == 15.0,
           "S5-Konstanten unveraendert")
        print("04 Open-Meteo-QNH-Fallback (eddn / open_meteo / beide alt / delta / Drucksturz / MAD) ok")

        # 6. Regression wetter_mos / wetter_page / adsb_erweitert + _sonde_db_laden-Sonderfall
        ck(_sha(mos_p) == orig_sha[mos_p] and _sha(page_p) == orig_sha[page_p] and _sha(adsb_p) == orig_sha[adsb_p],
           "wetter_mos/wetter_page/adsb_erweitert unveraendert")
        ck("def _sonde_db_laden(" in orig_txt[mos_p], "_sonde_db_laden vorhanden")
        # Live-Variante mit Zusatzspalten (hat_temp, rx_pkts, pkt_count, temp_pkt_count, wetter_genutzt): Patch fasst wetter_mos.py nicht an
        mos_var = orig_txt[mos_p].replace(
            "hat_temp, last_pkts FROM sonden_log",
            "hat_temp, rx_pkts, pkt_count, temp_pkt_count, wetter_genutzt, last_pkts FROM sonden_log")
        try:
            compile(mos_var, "wetter_mos_var", "exec")
            ck(True, "Live-Variante _sonde_db_laden kompiliert, unveraendert durch Patch")
        except Exception as ex:
            ck(False, "Live-Variante _sonde_db_laden: %s" % ex)
        env_st = dict(os.environ, SONDE_UDP_NO_THREAD="1")
        r_wm = subprocess.run([sys.executable, mos_p, "selftest"], capture_output=True, text=True, env=env_st, cwd=base)
        ck(r_wm.returncode == 0 and "selftest wetterMos ok" in r_wm.stdout, "wetter_mos selftest: %s %s" % (r_wm.stdout[-300:], r_wm.stderr[-300:]))
        r_wp = subprocess.run([sys.executable, page_p], capture_output=True, text=True, env=env_st, cwd=base)
        ck(r_wp.returncode == 0 and "selftest wetterPage ok" in r_wp.stdout, "wetter_page selftest: %s %s" % (r_wp.stdout[-300:], r_wp.stderr[-300:]))
        r_ad = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import adsb_erweitert as a; print(a.selftest())" % base],
                              capture_output=True, text=True, env=env_st, cwd=base)
        ck(r_ad.returncode == 0, "adsb_erweitert selftest: %s %s" % (r_ad.stdout[-300:], r_ad.stderr[-300:]))
        spec_wp = importlib.util.spec_from_file_location("wp_kl", page_p)
        wp = importlib.util.module_from_spec(spec_wp)
        spec_wp.loader.exec_module(wp)
        js_m = re.search(r"<script[^>]*>(.*?)<\/script>", wp.JS, re.S)
        js_f = os.path.join(tmp, "wp.js")
        with open(js_f, "w", encoding="utf-8") as f:
            f.write(js_m.group(1) if js_m else wp.JS)
        r_js = subprocess.run(["node", "--check", js_f], capture_output=True, text=True)
        ck(r_js.returncode == 0, "node --check wetter_page JS: %s" % r_js.stderr)
        print("05 Regression wetter_mos/wetter_page/adsb_erweitert + node --check ok (%s)" % r_ad.stdout.strip()[-80:])

        # 7. Live-Apply-Simulation: Backup, 2. Lauf = 0, Rollback bitgenau
        app2 = os.path.join(tmp, "live")
        shutil.copytree(base, app2)
        for p, t in ((os.path.join(app2, "dashboard.py"), orig_txt[dash_p]), (os.path.join(app2, "tbeam_status.py"), orig_txt[tb_p])):
            with open(p, "w", encoding="utf-8") as f:
                f.write(t)
        bbase = os.path.join(tmp, "backups")
        g_boot = globals()
        sv = {k: g_boot.get(k) for k in ("_run", "_wait_boot", "_http_get", "_count_tracebacks")}
        g_boot["_run"] = lambda cmd, check=True: subprocess.CompletedProcess(cmd, 0, "", "")
        g_boot["_wait_boot"] = lambda port, max_s=180: True
        g_boot["_count_tracebacks"] = lambda s, t: 0

        def fake_http(url, timeout=10.0):
            if url.endswith("/api/wetter"):
                return 200, json.dumps({"mesh1_nodes": {"nur_anzeige_temp_rh": True, "median_temp_c": None, "median_rh": None}}).encode()
            if url.endswith("/wetter"):
                return 200, b"safeUrl("
            if url.endswith("/funk"):
                return 200, "<span>4,18 V (ca. 97 %)</span>".encode()
            return 200, b"ok"
        g_boot["_http_get"] = fake_http
        try:
            import io
            import contextlib
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc1 = apply_live(app2, bbase)
            out1 = buf.getvalue()
            ck(rc1 == 0 and "changes=dashboard:1/tbeam_status:1" in out1, "Live-Simulation Erstlauf: %s" % out1)
            ck(_sha(os.path.join(app2, "dashboard.py")) == _sha(dash_p) and _sha(os.path.join(app2, "tbeam_status.py")) == _sha(tb_p), "Live-Simulation Ergebnis = Patch")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc2 = apply_live(app2, bbase)
            ck(rc2 == 0 and "0 Aenderungen" in buf.getvalue(), "Live-Simulation 2. Lauf = 0: %s" % buf.getvalue())
            bdirs = sorted(os.listdir(bbase))
            ck(len(bdirs) == 1, "2. Lauf legt kein neues Backup an: %s" % bdirs)
            bd = os.path.join(bbase, bdirs[0])
            for fn in ("dashboard.py", "tbeam_status.py"):
                shutil.copy2(os.path.join(bd, fn), os.path.join(app2, fn))
            ck(_sha(os.path.join(app2, "dashboard.py")) == orig_sha[dash_p] and _sha(os.path.join(app2, "tbeam_status.py")) == orig_sha[tb_p],
               "Rollback bitgenau (SHA256)")
            # Rollback bei fehlgeschlagener Verifikation
            g_boot["_http_get"] = lambda url, timeout=10.0: (500, b"") if url.endswith("/funk") else fake_http(url, timeout)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc3 = apply_live(app2, bbase)
            ck(rc3 == 1 and _sha(os.path.join(app2, "dashboard.py")) == orig_sha[dash_p] and _sha(os.path.join(app2, "tbeam_status.py")) == orig_sha[tb_p],
               "automatischer Rollback bitgenau: rc=%s %s" % (rc3, buf.getvalue()))
            # fehlende tbeam_status.py -> Abbruch ohne Aenderung
            os.remove(os.path.join(app2, "tbeam_status.py"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc4 = apply_live(app2, bbase)
            ck(rc4 == 2 and _sha(os.path.join(app2, "dashboard.py")) == orig_sha[dash_p], "fehlende tbeam_status.py -> Abbruch ohne Aenderung")
        finally:
            for k, v in sv.items():
                g_boot[k] = v
        print("06 Live-Simulation + Idempotenz + Rollback bitgenau (SHA256) ok")

    print("SELFTEST OK: %d Pruefungen bestanden (%s)" % (passed, MARKER))
    return 0


if __name__ == "__main__":
    try:
        if "--selftest" in sys.argv:
            sys.exit(selftest())
        sys.exit(apply_live())
    except Exception as ex:
        print("FEHLER: %s: %s" % (type(ex).__name__, ex), file=sys.stderr)
        sys.exit(1)
