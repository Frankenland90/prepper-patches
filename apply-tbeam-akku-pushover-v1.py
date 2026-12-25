#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-tbeam-akku-pushover-v1.py  (Marker tbeam-akku-pushover-v1)

Optionale Pushover-Warnung bei niedrigem T-Beam-Akku auf BND-Prepper.
Live-Basis: s1 -> s2 -> s3 -> mesh1-mmsc-qnh-v1 -> wetter-p0-v1 -> wetter-s4-v1 -> wetter-s5-v1 -> kleinigkeiten-v1.

Nur tbeam_status.py wird geaendert:
  - Neuer Block tbeam-akku-pushover-v1 vor def poll_once(.
  - Ein Aufruf _tba_pruefen(batt_v, now) nach dem Speichern eines frischen Messpunkts in poll_once().
  - Versand ueber das bestehende Modul pushover_push (load_cfg + post), Titel "T-Beam Akku niedrig",
    Prioritaet 0. pushover_push.consider() wird bewusst nicht genutzt: es laesst nur bekannte Quellen
    (src_dwd, src_usv, ..., src_sonde, src_drohne) zu, und src_sonde wuerde die Deduplizierung der
    Sondenmeldungen in pushover_sent stoeren. Stattdessen eigene Zustandstabelle tbeam_akku_push
    in derselben DB (lagezentrum.db).
  - Kein Mesh, keine Aenderung an dashboard.py, Haupt-Lage / bleibt unberuehrt.

Regeln:
  - Nur frische Messung (Alter <= 15 Min.) und plausible Spannung 2,50 V .. 4,50 V.
  - Ausloesung: <= 20 % (Prozent aus der bestehenden 18650-Kennlinie) oder <= 3,55 V,
    erst nach mindestens 2 aufeinanderfolgenden niedrigen Messungen.
  - Hysterese-Reset: >= 30 % und >= 3,70 V, oder Ladebetrieb erkannt (Modus charging).
  - Nach einer Warnung bleibt die Warnung gesperrt, bis der Reset erfolgt ist.
  - Zusaetzlich mindestens 6 h zwischen zwei Warnungen.
  - Schalter: Tabelle tbeam_akku_push, Schluessel aktiv. Fehlt er, ist die Warnung aktiv.
    Abschalten:  sqlite3 /home/fmg/prepper-dashboard/lagezentrum.db "INSERT OR REPLACE INTO tbeam_akku_push (k, v) VALUES ('aktiv', '0')"
    Einschalten: gleicher Befehl mit '1'.
  - Zusaetzlich muss Pushover insgesamt aktiv sein (pushover.cfg enabled=1) und Schluessel gesetzt.

Aufruf:
  sudo python3 apply-tbeam-akku-pushover-v1.py
  python3 apply-tbeam-akku-pushover-v1.py --selftest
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

MARKER = "tbeam-akku-pushover-v1"
BASE_MARKER = "kleinigkeiten-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard.service"
DASH_PORT_DEFAULT = 5000

HOOK_OLD = ("    if record_online is True:\n"
            "        record_batt_point(now, batt_v, True, prune=prune)\n")
HOOK_NEW = ("    if record_online is True:\n"
            "        record_batt_point(now, batt_v, True, prune=prune)\n"
            "        try:\n"
            "            _tba_pruefen(batt_v, now)  # tbeam-akku-pushover-v1\n"
            "        except Exception:\n"
            "            pass\n")
POLL_DEF = "\ndef poll_once(now_ts=None):\n"

BLOCK = r"""# ===== tbeam-akku-pushover-v1: optionale Pushover-Warnung bei niedrigem T-Beam-Akku =====
# Nur Pushover, kein Mesh, keine Auswirkung auf die Haupt-Lage /.
_TBA_TITEL = "T-Beam Akku niedrig"
_TBA_FRISCH_S = 900.0
_TBA_V_MIN = 2.50
_TBA_V_MAX = 4.50
_TBA_LOW_PCT = 20.0
_TBA_LOW_V = 3.55
_TBA_RESET_PCT = 30.0
_TBA_RESET_V = 3.70
_TBA_FOLGE = 2
_TBA_COOLDOWN_S = 6 * 3600.0
_TBA_LOCK = threading.Lock()


def _tba_state_lesen(con):
    con.execute("CREATE TABLE IF NOT EXISTS tbeam_akku_push (k TEXT PRIMARY KEY, v TEXT)")
    return {str(k): v for k, v in con.execute("SELECT k, v FROM tbeam_akku_push").fetchall()}


def _tba_state_schreiben(con, werte):
    for k, v in werte.items():
        con.execute("INSERT INTO tbeam_akku_push (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (str(k), str(v)))


def _tba_float(v, standard=0.0):
    try:
        return float(v)
    except Exception:
        return standard


def _tba_laden_erkannt(batt_v, now):
    # Ladebetrieb ueber die bestehende Akku-Analyse (Modus charging). Wirft nie.
    try:
        pts = load_batt_history(now_ts=now)
        return (analyze_battery(batt_v, pts, now_ts=now) or {}).get("mode") == "charging"
    except Exception:
        return False


def _tba_senden(text, opener=None):
    # Sendet ueber das bestehende Pushover-Modul (load_cfg + post). Wirft nie. -> True wenn gesendet.
    try:
        import pushover_push as _pp
        db_path = _resolve_db_path()
        base = os.path.dirname(os.path.abspath(db_path))
        cfg = _pp.load_cfg(os.path.join(base, _pp.CFG_NAME))
        if cfg.get("enabled") != "1" or not cfg.get("user") or not cfg.get("token"):
            return False
        _pp.post(cfg["user"], cfg["token"], _TBA_TITEL, text, 0, timeout=3, opener=opener)
        return True
    except Exception:
        return False


def _tba_pruefen(batt_v, mess_ts, now=None, sender=None):
    # Prueft eine T-Beam-Messung und sendet ggf. genau eine Pushover-Warnung. Wirft nie. -> True wenn gesendet.
    try:
        now = time.time() if now is None else float(now)
        sender = _tba_senden if sender is None else sender
        with _TBA_LOCK:
            con = _db_connect()
            try:
                st = _tba_state_lesen(con)
                if str(st.get("aktiv", "1")).strip() == "0":
                    return False
                try:
                    v = None if batt_v is None else float(batt_v)
                except Exception:
                    v = None
                try:
                    alter = now - float(mess_ts)
                except Exception:
                    alter = 1e9
                frisch = -60.0 <= alter <= _TBA_FRISCH_S
                plausibel = v is not None and _TBA_V_MIN <= v <= _TBA_V_MAX
                if not frisch or not plausibel:
                    # ungueltige oder veraltete Messung: keine Warnung, Zaehlung beginnt neu
                    _tba_state_schreiben(con, {"folge": 0})
                    con.commit()
                    return False
                soc = batt_v_to_soc(v)
                niedrig = (soc is not None and soc <= _TBA_LOW_PCT) or v <= _TBA_LOW_V
                folge = int(_tba_float(st.get("folge"), 0))
                gesperrt = str(st.get("gesperrt", "0")) == "1"
                letzte = _tba_float(st.get("letzte_warnung"), 0.0)
                neu = {}
                if not niedrig:
                    folge = 0
                    erholt = ((soc is not None and soc >= _TBA_RESET_PCT and v >= _TBA_RESET_V)
                              or _tba_laden_erkannt(v, now))
                    if erholt and gesperrt:
                        neu["gesperrt"] = 0
                else:
                    folge += 1
                neu["folge"] = folge
                senden = (niedrig and folge >= _TBA_FOLGE and not gesperrt
                          and (letzte <= 0.0 or now - letzte >= _TBA_COOLDOWN_S))
                if not senden:
                    _tba_state_schreiben(con, neu)
                    con.commit()
                    return False
                pct = "" if soc is None else " (ca. %d %%)" % int(round(soc))
                text = "T-Beam Akku niedrig: %s V%s. Bitte laden." % (_fmt_de_comma(v, 2), pct)
                try:
                    ok = bool(sender(text))
                except Exception:
                    ok = False
                if ok:
                    neu["gesperrt"] = 1
                    neu["letzte_warnung"] = repr(float(now))
                    neu["folge"] = 0
                _tba_state_schreiben(con, neu)
                con.commit()
                return ok
            finally:
                con.close()
    except Exception:
        return False
# ===== /tbeam-akku-pushover-v1 =====


"""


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
    tmp = p + ".tmp.tba"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
    if st is not None:
        try:
            shutil.copymode(p, tmp)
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


def patch_tbeam_status(txt: str) -> tuple[str, int]:
    try:
        if MARKER in txt:
            if txt.count(HOOK_NEW) == 1 and txt.count(BLOCK) == 1:
                return txt, 0
            raise RuntimeError("tbeam_status.py: Marker vorhanden, aber Block unvollstaendig")
        if txt.count('MARKER = "funk-tbeam-1"') != 1:
            raise RuntimeError("tbeam_status.py: Marker funk-tbeam-1 fehlt oder nicht eindeutig")
        for name in ("def _resolve_db_path(", "def _db_connect(", "def load_batt_history(",
                     "def analyze_battery(", "def batt_v_to_soc(", "def _fmt_de_comma("):
            if txt.count(name) != 1:
                raise RuntimeError("tbeam_status.py: %s nicht eindeutig" % name)
        if txt.count(HOOK_OLD) != 1:
            raise RuntimeError("tbeam_status.py: Einhak-Anker in poll_once nicht eindeutig (count=%d)" % txt.count(HOOK_OLD))
        if txt.count(POLL_DEF) != 1:
            raise RuntimeError("tbeam_status.py: def poll_once nicht eindeutig (count=%d)" % txt.count(POLL_DEF))
        out = txt.replace(HOOK_OLD, HOOK_NEW, 1)
        out = out.replace(POLL_DEF, "\n" + BLOCK + POLL_DEF[1:], 1)
        return out, 1
    except RuntimeError:
        raise
    except Exception as ex:
        raise RuntimeError("tbeam_status.py: %s: %s" % (type(ex).__name__, ex))


def _http_get(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "apply-tbeam-akku-pushover-v1/1"})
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
    fn = "tbeam_status.py"
    path = os.path.join(app_dir, fn)
    try:
        if not os.path.isfile(path):
            print("FEHLER: Datei fehlt: %s (nichts geaendert)" % path, file=sys.stderr)
            return 2
        dash = os.path.join(app_dir, "dashboard.py")
        if not os.path.isfile(dash) or BASE_MARKER not in _rd(dash):
            print("FEHLER: Basis %s fehlt in dashboard.py (nichts geaendert)" % BASE_MARKER, file=sys.stderr)
            return 2
        if not os.path.isfile(os.path.join(app_dir, "pushover_push.py")):
            print("FEHLER: pushover_push.py fehlt (nichts geaendert)", file=sys.stderr)
            return 2
        try:
            new_txt, change = patch_tbeam_status(_rd(path))
        except Exception as ex:
            print("FEHLER: %s (nichts geaendert)" % ex, file=sys.stderr)
            return 2
        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, fn)
            with open(fp, "w", encoding="utf-8") as f:
                f.write(new_txt)
            py_compile.compile(fp, doraise=True)
        if not change:
            print("OK %s: bereits installiert, 0 Aenderungen" % MARKER)
            return 0
        ts = time.strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(backup_base, "%s-%s" % (MARKER, ts))
        os.makedirs(bdir, exist_ok=True)
        _chown_fmg(bdir)
        shutil.copy2(path, os.path.join(bdir, fn))
        _chown_fmg(os.path.join(bdir, fn))
    except Exception as ex:
        print("FEHLER vor Aenderung: %s: %s (nichts geaendert)" % (type(ex).__name__, ex), file=sys.stderr)
        return 2

    def rollback(reason: str) -> int:
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        try:
            bp = os.path.join(bdir, fn)
            if os.path.isfile(bp):
                shutil.copy2(bp, path)
                _chown_fmg(path)
            _run(["systemctl", "restart", DASH_SVC], check=False)
            _wait_boot(_detect_dash_port(app_dir), max_s=120)
        except Exception as ex:
            print("ROLLBACK-Fehler: %s" % ex, file=sys.stderr)
        return 1

    try:
        _wr_atomic(path, new_txt)
        t_restart = time.time()
        _run(["systemctl", "restart", DASH_SVC])
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)
        codes = {}
        for ep in ("/", "/wetter", "/funk", "/adsb", "/umwelt", "/api/wetter", "/api/funk/tbeam"):
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=15.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            html = body.decode("utf-8", "replace")
            if ep == "/funk" and 'id="tbeamFunkCard"' not in html:
                return rollback("T-Beam-Kachel fehlt auf /funk")
            if ep == "/wetter" and "safeUrl(" not in html:
                return rollback("F-17 Regression: safeUrl fehlt auf /wetter")
            if ep == "/api/wetter":
                j = json.loads(html)
                m1 = j.get("mesh1_nodes") or {}
                if not (m1.get("nur_anzeige_temp_rh") is True and m1.get("median_temp_c") is None and m1.get("median_rh") is None):
                    return rollback("mesh1-mmsc-qnh-v1 Regression in /api/wetter")
        tb = _count_tracebacks(DASH_SVC, t_restart)
        if tb > 0:
            return rollback("%d neue Tracebacks in %s" % (tb, DASH_SVC))
        print("OK %s: port=%d, http=%s, tb=%d, changes=tbeam_status:%d, backup=%s" % (
            MARKER, port, "/".join("%s:%d" % (k, v) for k, v in codes.items()), tb, change, bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


def _load_mod(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _build_baseline(dst: str) -> None:
    kl = _load_mod("/workspace/apply-kleinigkeiten-v1.py", "tba_kl")
    kl._build_baseline(dst)
    tp = os.path.join(dst, "tbeam_status.py")
    t1, _c = kl.patch_tbeam_status(_rd(tp))
    with open(tp, "w", encoding="utf-8") as f:
        f.write(t1)
    dp = os.path.join(dst, "dashboard.py")
    d1, _c2 = kl.patch_dashboard(_rd(dp))
    with open(dp, "w", encoding="utf-8") as f:
        f.write(d1)
    shutil.copy2("/workspace/kaeswasser-pr-20261219/pushover_push.py", os.path.join(dst, "pushover_push.py"))


def _state(db):
    con = sqlite3.connect(db)
    try:
        try:
            return {k: v for k, v in con.execute("SELECT k, v FROM tbeam_akku_push").fetchall()}
        except Exception:
            return {}
    finally:
        con.close()


def selftest() -> int:
    passed = 0

    def ck(cond, msg):
        nonlocal passed
        if not cond:
            raise AssertionError("FEHLER: %s" % msg)
        passed += 1

    with tempfile.TemporaryDirectory(prefix="tba-st-") as tmp:
        base = os.path.join(tmp, "app")
        _build_baseline(base)
        tb_p = os.path.join(base, "tbeam_status.py")
        dash_p = os.path.join(base, "dashboard.py")
        pp_p = os.path.join(base, "pushover_push.py")
        dsha = _sha(dash_p)
        ck(dsha[:16] == "0dbb75f4cf7eed61" and os.path.getsize(dash_p) == 1770303,
           "dashboard.py Basis = Live 25.12. 11:24 (%s, %d)" % (dsha[:16], os.path.getsize(dash_p)))
        ck(_sha(pp_p)[:16] == "4722cfe083bf7e55" and os.path.getsize(pp_p) == 12399, "pushover_push.py = Live-Soll")
        ck(BASE_MARKER in _rd(tb_p) and 'MARKER = "funk-tbeam-1"' in _rd(tb_p), "tbeam Basis kleinigkeiten-v1 + funk-tbeam-1")
        print("00 Basis: dashboard.py %s/%d B = Live, pushover_push.py 4722cfe083bf7e55/12399 B = Live" % (dsha[:16], os.path.getsize(dash_p)))

        orig = _rd(tb_p)
        orig_sha = _sha(tb_p)
        tb1, c1 = patch_tbeam_status(orig)
        ck(c1 == 1 and MARKER in tb1, "Erstlauf aendert tbeam_status.py")
        tb2, c2 = patch_tbeam_status(tb1)
        ck(c2 == 0 and tb2 == tb1, "Idempotenz 2. Lauf = 0")
        alt = "/workspace/kaeswasser-sync/tree/tbeam_status.py"
        if os.path.isfile(alt):
            a1, ca1 = patch_tbeam_status(_rd(alt))
            a2, ca2 = patch_tbeam_status(a1)
            ck(ca1 == 1 and ca2 == 0, "zweite lokale tbeam-Kopie patchbar + idempotent")
        try:
            patch_tbeam_status(orig.replace(HOOK_OLD, HOOK_OLD + HOOK_OLD))
            ck(False, "doppelter Anker muss abbrechen")
        except RuntimeError:
            ck(True, "doppelter Anker bricht ab")
        try:
            patch_tbeam_status(orig.replace("record_batt_point(now, batt_v, True, prune=prune)", "pass"))
            ck(False, "fehlender Anker muss abbrechen")
        except RuntimeError:
            ck(True, "fehlender Anker bricht ab")
        with open(tb_p, "w", encoding="utf-8") as f:
            f.write(tb1)
        for p in (tb_p, os.path.abspath(__file__)):
            r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", p], capture_output=True, text=True)
            ck(r.returncode == 0, "-W error py_compile %s: %s" % (p, r.stderr))
        self_txt = _rd(os.path.abspath(__file__))
        for ent in (chr(38) + "amp;", chr(38) + "lt;", chr(38) + "gt;", chr(38) + "quot;", chr(38) + "#39;"):
            ck(ent not in self_txt, "HTML-Entity im Patch: %s" % ent)
        ck(_sha(dash_p) == dsha, "dashboard.py unveraendert")
        neu_teil = tb1.replace(orig[:0], "")
        added = BLOCK + HOOK_NEW
        for bad in ("mesh", "Mesh-Send", "/send", "send_mesh"):
            ck(bad not in added, "kein Mesh im neuen Code: %s" % bad)
        print("01 Patch + Idempotenz + Anker-Abbruch + py_compile (-W error) ok")

        # Logik
        db = os.path.join(base, "lagezentrum.db")
        env_bak = os.environ.get("TBEAM_URL")
        tb = _load_mod(tb_p, "tb_tba_test")
        tb.configure(db_path=db)
        sent = []

        def sender(text):
            sent.append(text)
            return True

        T = 1798100000.0

        def m(v, t, mess=None):
            return tb._tba_pruefen(v, t if mess is None else mess, now=t, sender=sender)

        ck(m(3.50, T) is False and len(sent) == 0, "1. niedrige Messung -> noch kein Alarm")
        ck(m(3.50, T + 60) is True and len(sent) == 1, "2. niedrige Messung -> 1 Pushover")
        ck(sent[0] == "T-Beam Akku niedrig: 3,50 V (ca. 12 %). Bitte laden.", "Meldungstext: %r" % sent[0])
        ck(m(3.50, T + 120) is False and len(sent) == 1, "3. Messung -> gesperrt/Cooldown")
        ck(m(3.50, T + 7 * 3600) is False and len(sent) == 1, "nach 7 h weiter niedrig ohne Reset -> keine neue Warnung")
        print("02 frisch 3,50 V: 1. Messung kein Alarm, 2. Messung 1 Pushover, weitere Messungen blockiert ok")

        # Spike
        db2 = os.path.join(tmp, "spike.db")
        tb.configure(db_path=db2)
        sent.clear()
        ck(m(3.50, T) is False, "Spike 1")
        ck(m(3.66, T + 60) is False, "Spike erholt sich teilweise")
        ck(m(3.50, T + 120) is False and len(sent) == 0, "einmaliger Spike -> kein Alarm")
        # veraltet
        ck(m(3.50, T + 180, mess=T + 180 - 16 * 60) is False, "veraltet 1")
        ck(m(3.50, T + 240, mess=T + 240 - 16 * 60) is False and len(sent) == 0, "veraltete Messung -> kein Alarm")
        # 0.0 V
        ck(m(0.0, T + 300) is False and m(0.0, T + 360) is False and len(sent) == 0, "0.0 V -> kein Alarm")
        ck(m(4.9, T + 420) is False and m(4.9, T + 480) is False and len(sent) == 0, "Ausreisser 4,9 V -> kein Alarm")
        # danach echte 2 Folgen
        ck(m(3.50, T + 540) is False and m(3.50, T + 600) is True and len(sent) == 1, "nach Stoerwerten regulaer 2 Folgen -> Alarm")
        # Erholung 3.85
        ck(m(3.85, T + 660) is False and _state(db2).get("gesperrt") == "0", "Erholung 3,85 V -> Reset")
        t2 = T + 660 + 6 * 3600 + 60
        ck(m(3.50, t2) is False and m(3.50, t2 + 60) is True and len(sent) == 2, "nach Reset erneut 3,50 V 2x -> wieder erlaubt")
        print("03 Spike / veraltet / 0,0 V / Erholung 3,85 V + Reset ok")

        # Cooldown nach Reset innerhalb 6 h
        ck(m(3.85, t2 + 120) is False and _state(db2).get("gesperrt") == "0", "erneuter Reset")
        ck(m(3.50, t2 + 180) is False and m(3.50, t2 + 240) is False and len(sent) == 2, "Reset innerhalb 6 h -> Cooldown blockt")
        # Hysterese-Band: 3,66 V (32 %) ist weder niedrig noch Reset
        print("04 Cooldown 6 h nach Reset ok")

        # Schalter
        db3 = os.path.join(tmp, "aus.db")
        tb.configure(db_path=db3)
        con = sqlite3.connect(db3)
        con.execute("CREATE TABLE IF NOT EXISTS tbeam_akku_push (k TEXT PRIMARY KEY, v TEXT)")
        con.execute("INSERT OR REPLACE INTO tbeam_akku_push (k, v) VALUES ('aktiv', '0')")
        con.commit()
        con.close()
        sent.clear()
        ck(m(3.50, T) is False and m(3.50, T + 60) is False and len(sent) == 0, "Schalter aktiv=0 -> kein Alarm")
        print("05 Schalter aktiv=0 deaktiviert die Warnung ok")

        # Echter Versandpfad ueber pushover_push mit Fake-Opener (kein Netz)
        db4 = os.path.join(base, "pp.db")
        tb.configure(db_path=db4)
        sys.path.insert(0, base)
        import pushover_push as pp
        reqs = []

        class _R:
            def read(self, n=-1):
                return b"{}"

        def opener(req, timeout=3):
            reqs.append(req)
            return _R()

        cfgp = os.path.join(base, pp.CFG_NAME)
        pp.save(cfgp, {"enabled": "1", "user": "u" * 30, "token": "t" * 30})
        os.chmod(cfgp, 0o600)
        snd = lambda text: tb._tba_senden(text, opener=opener)
        ck(tb._tba_pruefen(3.50, T, now=T, sender=snd) is False, "pp 1")
        ck(tb._tba_pruefen(3.50, T + 60, now=T + 60, sender=snd) is True and len(reqs) == 1, "pp 2 sendet ueber pushover_push.post")
        import urllib.parse as up
        q = up.parse_qs(reqs[0].data.decode("ascii"))
        ck(reqs[0].full_url == pp.URL and q["title"] == ["T-Beam Akku niedrig"] and q["priority"] == ["0"]
           and "3,50 V" in q["message"][0] and "Bitte laden" in q["message"][0], "Pushover-Inhalt: %s" % q.get("title"))
        # Pushover global aus -> kein Versand, keine Sperre
        db5 = os.path.join(base, "ppaus.db")
        tb.configure(db_path=db5)
        pp.save(cfgp, {"enabled": "0"})
        reqs.clear()
        tb._tba_pruefen(3.50, T, now=T, sender=snd)
        tb._tba_pruefen(3.50, T + 60, now=T + 60, sender=snd)
        ck(len(reqs) == 0 and _state(db5).get("gesperrt", "0") != "1", "Pushover global aus -> kein Versand")
        print("06 Versand ueber bestehendes pushover_push.post (Titel, Prioritaet 0), global aus -> nichts ok")

        # Regression
        env_st = dict(os.environ, SONDE_UDP_NO_THREAD="1")
        r_wm = subprocess.run([sys.executable, os.path.join(base, "wetter_mos.py"), "selftest"], capture_output=True, text=True, env=env_st, cwd=base)
        ck(r_wm.returncode == 0 and "selftest wetterMos ok" in r_wm.stdout, "wetter_mos selftest")
        r_wp = subprocess.run([sys.executable, os.path.join(base, "wetter_page.py")], capture_output=True, text=True, env=env_st, cwd=base)
        ck(r_wp.returncode == 0 and "selftest wetterPage ok" in r_wp.stdout, "wetter_page selftest")
        r_tb = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import tbeam_status as t; print(t.MARKER)" % base],
                              capture_output=True, text=True, env=env_st, cwd=base)
        ck(r_tb.returncode == 0 and "funk-tbeam-1" in r_tb.stdout, "tbeam_status Import: %s" % r_tb.stderr[-300:])
        print("07 Regression wetter_mos/wetter_page + Import tbeam_status ok")

        # Live-Simulation
        import io
        import contextlib
        app2 = os.path.join(tmp, "live")
        shutil.copytree(base, app2)
        lp = os.path.join(app2, "tbeam_status.py")
        with open(lp, "w", encoding="utf-8") as f:
            f.write(orig)
        bbase = os.path.join(tmp, "backups")
        g = globals()
        sv = {k: g.get(k) for k in ("_run", "_wait_boot", "_http_get", "_count_tracebacks")}
        g["_run"] = lambda cmd, check=True: subprocess.CompletedProcess(cmd, 0, "", "")
        g["_wait_boot"] = lambda port, max_s=180: True
        g["_count_tracebacks"] = lambda s, t: 0

        def fake_http(url, timeout=10.0):
            if url.endswith("/api/wetter"):
                return 200, json.dumps({"mesh1_nodes": {"nur_anzeige_temp_rh": True, "median_temp_c": None, "median_rh": None}}).encode()
            if url.endswith("/wetter"):
                return 200, b"safeUrl("
            return 200, b'<div class="card full" id="tbeamFunkCard">'
        g["_http_get"] = fake_http
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc1 = apply_live(app2, bbase)
            ck(rc1 == 0 and "changes=tbeam_status:1" in buf.getvalue() and _sha(lp) == _sha(tb_p), "Live Erstlauf: %s" % buf.getvalue())
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc2 = apply_live(app2, bbase)
            ck(rc2 == 0 and "0 Aenderungen" in buf.getvalue() and len(os.listdir(bbase)) == 1, "Live 2. Lauf = 0")
            bd = os.path.join(bbase, sorted(os.listdir(bbase))[0])
            shutil.copy2(os.path.join(bd, "tbeam_status.py"), lp)
            ck(_sha(lp) == orig_sha, "Rollback bitgenau (SHA256)")
            g["_http_get"] = lambda url, timeout=10.0: (500, b"") if url.endswith("/funk") else fake_http(url, timeout)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc3 = apply_live(app2, bbase)
            ck(rc3 == 1 and _sha(lp) == orig_sha, "automatischer Rollback bitgenau: rc=%s" % rc3)
            # fehlende Basis
            with open(os.path.join(app2, "dashboard.py"), "w", encoding="utf-8") as f:
                f.write(_rd(dash_p).replace(BASE_MARKER, "x"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc4 = apply_live(app2, bbase)
            ck(rc4 == 2 and _sha(lp) == orig_sha, "fehlende Basis -> Abbruch ohne Aenderung")
        finally:
            for k, v in sv.items():
                g[k] = v
        print("08 Live-Simulation + Idempotenz + Rollback bitgenau (SHA256) ok")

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
