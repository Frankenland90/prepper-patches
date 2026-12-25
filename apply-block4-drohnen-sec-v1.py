#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-block4-drohnen-sec-v1.py  (Marker block4-drohnen-sec-v1)

Patcht alfa_drohnen.py, drohnen_page.py, dashboard.py, lage_pages.py.
prepper-clone-ssd-to-sd und fullcheck.sh bleiben unveraendert.

  sudo python3 apply-block4-drohnen-sec-v1.py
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
import urllib.error
import urllib.request

MARKER = "block4-drohnen-sec-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard"
ALFA_SVC = "prepper-alfa"
DASH_PORT_DEFAULT = 5000
FILES = ("alfa_drohnen.py", "drohnen_page.py", "dashboard.py", "lage_pages.py")
CHECK_EPS = ("/", "/drohnen", "/system", "/api/drohnen/live")
GET405_EPS = ("/api/mesh_freq", "/api/mesh_pegel", "/api/mesh_luft")

# ---------------------------------------------------------------- alfa_drohnen.py
AD_OLD = '''            last_al = self._alert_dedup.get(drone_id, -1e9)
            if (now - last_al) < ALERT_DEDUP_S:
                return
            self._alert_dedup[drone_id] = now
'''
AD_NEW = '''            last_al = self._alert_dedup.get(drone_id, -1e9)
            if (now - last_al) < ALERT_DEDUP_S:
                return
            # block4-drohnen-sec-v1: Entdopplung erst nach erfolgreichem Versand festschreiben
            try:
                for _b4_k in [k for k, v in list(self._alert_dedup.items()) if (now - v) >= ALERT_DEDUP_S]:
                    self._alert_dedup.pop(_b4_k, None)
            except Exception:
                pass
'''

AD_SEND_OLD = '''            if self._alert_callback is not None:
                self._alert_callback(payload)
                return
            if not self.enable_network:
                return
            url = f"http://127.0.0.1:{self.dashboard_port}/api/alfa/alert"
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=True).encode("utf-8"),
                method="POST",
            )
            req.add_header("Content-Type", "application/json")
            urllib.request.urlopen(req, timeout=2.5).read(256)
'''
AD_SEND_NEW = '''            _b4_ok = False
            if self._alert_callback is not None:
                self._alert_callback(payload)
                _b4_ok = True
            elif self.enable_network:
                url = f"http://127.0.0.1:{self.dashboard_port}/api/alfa/alert"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload, ensure_ascii=True).encode("utf-8"),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                with urllib.request.urlopen(req, timeout=2.5) as _b4_resp:
                    _b4_raw = _b4_resp.read(4096)
                try:
                    _b4_obj = json.loads(_b4_raw.decode("utf-8", "replace"))
                except Exception:
                    _b4_obj = None
                if isinstance(_b4_obj, dict):
                    # block4-drohnen-sec-v1: Erfolg nur bei bestaetigtem Versand oder Dashboard-Entdopplung
                    _b4_ok = bool(_b4_obj.get("pushover")) or bool(_b4_obj.get("mesh_fallback")) or _b4_obj.get("dedup") is True
            if _b4_ok:
                self._alert_dedup[drone_id] = now
'''

# ---------------------------------------------------------------- drohnen_page.py
DP_OLD = '''def start_tiles_fetch(app_dir: str) -> dict:
    """Startet drohnen_tiles_fetch.py gedrosselt im Hintergrund, falls nicht bereits aktiv."""
    try:
        st = get_tiles_status(app_dir)
        if st.get("running"):
            st["started"] = False
            st["message"] = "Kachel-Download laeuft bereits im Hintergrund."
            return st
        script = os.path.join(app_dir, "drohnen_tiles_fetch.py")
        if not os.path.isfile(script):
            st["started"] = False
            st["message"] = "drohnen_tiles_fetch.py nicht gefunden."
            return st
        py = sys.executable or "python3"
        subprocess.Popen(
            [py, script, "--app-dir", app_dir],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
'''
DP_NEW = '''import threading as _b4_threading

_B4_TILES_LOCK = _b4_threading.Lock()
_B4_TILES_PROC = {"p": None}


def _b4_tiles_child_running() -> bool:
    """True, wenn der von uns gestartete Kachel-Download noch laeuft. poll() raeumt beendete Kinder ab."""
    try:
        p = _B4_TILES_PROC.get("p")
        if p is None:
            return False
        if p.poll() is None:
            return True
        _B4_TILES_PROC["p"] = None
        return False
    except Exception:
        return False


def _b4_tiles_reap(p) -> None:
    """Wartet im Hintergrund auf das Kind, damit kein Zombie liegen bleibt."""
    try:
        p.wait()
    except Exception:
        pass


def start_tiles_fetch(app_dir: str) -> dict:
    """Startet drohnen_tiles_fetch.py gedrosselt im Hintergrund, falls nicht bereits aktiv."""
    try:
        with _B4_TILES_LOCK:  # block4-drohnen-sec-v1: kein Doppelstart, Kind wird gereapt
            if _b4_tiles_child_running():
                st = get_tiles_status(app_dir)
                st["started"] = False
                st["running"] = True
                st["message"] = "Kachel-Download laeuft bereits im Hintergrund."
                return st
            st = get_tiles_status(app_dir)
            if st.get("running"):
                st["started"] = False
                st["message"] = "Kachel-Download laeuft bereits im Hintergrund."
                return st
            script = os.path.join(app_dir, "drohnen_tiles_fetch.py")
            if not os.path.isfile(script):
                st["started"] = False
                st["message"] = "drohnen_tiles_fetch.py nicht gefunden."
                return st
            py = sys.executable or "python3"
            _b4_p = subprocess.Popen(
                [py, script, "--app-dir", app_dir],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            _B4_TILES_PROC["p"] = _b4_p
            try:
                _b4_threading.Thread(target=_b4_tiles_reap, args=(_b4_p,), name="b4-tiles-reap", daemon=True).start()
            except Exception:
                pass
'''

# ---------------------------------------------------------------- dashboard.py
D_ALERT_OLD = '''            drone_id = str(payload.get("drone_id") or payload.get("serial") or "unknown").strip()[:64]
            t = _ad_time.monotonic() if now is None else float(now)
            with _AD_DEDUP_LOCK:
                last_t = _AD_DEDUP.get(drone_id, -1e9)
                if (t - last_t) < _AD_DEDUP_S:
                    return {"ok": True, "dedup": True, "pushover": False, "mesh_fallback": False}, 200
                _AD_DEDUP[drone_id] = t
                if len(_AD_DEDUP) > 256:
                    oldest = min(_AD_DEDUP, key=_AD_DEDUP.get)
                    _AD_DEDUP.pop(oldest, None)
'''
D_ALERT_NEW = '''            drone_id = str(payload.get("drone_id") or payload.get("serial") or "unknown").strip()[:64]
            t = _ad_time.monotonic() if now is None else float(now)
            with _AD_DEDUP_LOCK:
                try:
                    # block4-drohnen-sec-v1: abgelaufene Entdopplungen aufraeumen
                    for _b4_k in [k for k, v in list(_AD_DEDUP.items()) if (t - v) >= _AD_DEDUP_S]:
                        _AD_DEDUP.pop(_b4_k, None)
                except Exception:
                    pass
                last_t = _AD_DEDUP.get(drone_id, -1e9)
                if (t - last_t) < _AD_DEDUP_S:
                    return {"ok": True, "dedup": True, "pushover": False, "mesh_fallback": False}, 200
                _AD_DEDUP[drone_id] = t  # Reservierung gegen Doppelversand; wird bei Fehlschlag zurueckgenommen
                if len(_AD_DEDUP) > 256:
                    oldest = min(_AD_DEDUP, key=_AD_DEDUP.get)
                    _AD_DEDUP.pop(oldest, None)
'''

D_RET_OLD = '''            return {"ok": True, "dedup": False, "pushover": po_ok, "mesh_fallback": mesh_ok}, 200
        except Exception as exc:
            return {"ok": False, "error": type(exc).__name__}, 500
'''
D_RET_NEW = '''            if not po_ok and not mesh_ok:
                _b4_release_alert(drone_id, t)
            return {"ok": True, "dedup": False, "pushover": po_ok, "mesh_fallback": mesh_ok}, 200
        except Exception as exc:
            try:
                _b4_release_alert(drone_id, t)
            except Exception:
                pass
            return {"ok": False, "error": type(exc).__name__}, 500
'''

D_EARLY1_OLD = '''            if psh_mod is None or psh_hub is None:
                return {"ok": False, "error": "pushover_unavailable"}, 503
'''
D_EARLY1_NEW = '''            if psh_mod is None or psh_hub is None:
                _b4_release_alert(drone_id, t)
                return {"ok": False, "error": "pushover_unavailable"}, 503
'''
D_EARLY2_OLD = '''            if cfg.get("enabled") != "1" or cfg.get("src_drohne") != "1":
                return {"ok": True, "skipped": "disabled", "pushover": False, "mesh_fallback": False}, 200
'''
D_EARLY2_NEW = '''            if cfg.get("enabled") != "1" or cfg.get("src_drohne") != "1":
                _b4_release_alert(drone_id, t)
                return {"ok": True, "skipped": "disabled", "pushover": False, "mesh_fallback": False}, 200
'''

D_HELPER_OLD = '''    def _ad_handle_alert(payload, now=None):
'''
D_HELPER_NEW = '''    def _b4_release_alert(drone_id, t):
        """block4-drohnen-sec-v1: Reservierung zuruecknehmen, wenn nichts zugestellt wurde. Wirft nie."""
        try:
            with _AD_DEDUP_LOCK:
                if _AD_DEDUP.get(drone_id) == t:
                    _AD_DEDUP.pop(drone_id, None)
        except Exception:
            pass

    def _ad_handle_alert(payload, now=None):
'''

D_LIVE_OLD = '''                "rss_mb": status_obj.get("rss_mb"),
                "ts": status_obj.get("ts", ""),
            },
'''
D_LIVE_NEW = '''                "rss_mb": status_obj.get("rss_mb"),
                "ts": status_obj.get("ts", ""),
            },
'''
# live block replaced fully below
D_SCAN_OLD = '''            "scanner": {
                "state": status_obj.get("state", "offline"),
                "iface": status_obj.get("iface", "alfa_mon"),
                "bpf_active": bool(status_obj.get("bpf_active", False)),
                "current_channel": status_obj.get("current_channel"),
                "hops_total": int(status_obj.get("hops_total") or 0),
                "rx_mgt_total": int(status_obj.get("rx_mgt_total") or 0),
                "rss_mb": status_obj.get("rss_mb"),
                "ts": status_obj.get("ts", ""),
            },
'''
D_SCAN_NEW = '''            "scanner": _b4_scanner_view(status_obj, sp),
'''

D_VIEW_OLD = '''    def _ad_read_live(status_path=None, db_path=None):
'''
D_VIEW_NEW = '''    def _b4_scanner_view(status_obj, sp):
        """block4-drohnen-sec-v1: last_error durchreichen, veralteten Status als Technik-Hinweis markieren (nur /drohnen)."""
        view = {
            "state": "offline",
            "iface": "alfa_mon",
            "bpf_active": False,
            "current_channel": None,
            "hops_total": 0,
            "rx_mgt_total": 0,
            "rss_mb": None,
            "ts": "",
            "last_error": "",
            "usb_recoveries": 0,
            "stale": False,
            "age_s": None,
        }
        try:
            if not isinstance(status_obj, dict):
                status_obj = {}
            view["state"] = status_obj.get("state", "offline")
            view["iface"] = status_obj.get("iface", "alfa_mon")
            view["bpf_active"] = bool(status_obj.get("bpf_active", False))
            view["current_channel"] = status_obj.get("current_channel")
            view["hops_total"] = int(status_obj.get("hops_total") or 0)
            view["rx_mgt_total"] = int(status_obj.get("rx_mgt_total") or 0)
            view["rss_mb"] = status_obj.get("rss_mb")
            view["ts"] = status_obj.get("ts", "")
            le = status_obj.get("last_error")
            view["last_error"] = "" if le is None else str(le).strip()[:200]
            view["usb_recoveries"] = int(status_obj.get("usb_recoveries") or 0)
        except Exception:
            pass
        try:
            age = None
            ts_raw = view.get("ts")
            if isinstance(ts_raw, str) and ts_raw:
                try:
                    dt = datetime.fromisoformat(ts_raw)
                    age = time.time() - dt.timestamp()
                except Exception:
                    age = None
            try:
                if sp and _ad_os.path.isfile(sp):
                    m_age = time.time() - _ad_os.path.getmtime(sp)
                    age = m_age if age is None else max(age, m_age)
            except Exception:
                pass
            if age is not None:
                view["age_s"] = int(max(0, age))
                if age > 90 and status_obj:
                    view["stale"] = True
                    note = "Status veraltet (%d s alt)" % int(age)
                    view["last_error"] = (view["last_error"] + "; " + note) if view["last_error"] else note
                    if str(view.get("state") or "").lower() in ("scanning", "active", "running", "ok"):
                        view["state"] = "veraltet"
        except Exception:
            pass
        return view

    def _ad_read_live(status_path=None, db_path=None):
'''

D_RESTORE_OLD = '''    r = subprocess.run(
        ["/home/fmg/prepper-dashboard/tools/restore.sh", bid],
        timeout=300,
        capture_output=True,
        text=True,
    )
    ok = r.returncode == 0
'''
D_RESTORE_NEW = '''    try:
        r = subprocess.run(
            ["/home/fmg/prepper-dashboard/tools/restore.sh", bid],
            timeout=300,
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired:
        # block4-drohnen-sec-v1: Zeitueberschreitung als JSON statt HTTP 500
        return jsonify({"ok": False, "error": "restore_timeout", "msg": "Wiederherstellung: Zeitueberschreitung (300 s)"}), 504
    except OSError as _b4_re:
        return jsonify({"ok": False, "error": type(_b4_re).__name__, "msg": "Wiederherstellung nicht gestartet: " + type(_b4_re).__name__}), 500
    ok = r.returncode == 0
'''

ROUTE_OLD = {
    "freq": '@app.route("/api/mesh_freq")\n',
    "pegel": '@app.route("/api/mesh_pegel")\n',
    "luft": '@app.route("/api/mesh_luft")\n',
}
ROUTE_NEW = {
    "freq": '@app.route("/api/mesh_freq", methods=["POST"])  # block4-drohnen-sec-v1\n',
    "pegel": '@app.route("/api/mesh_pegel", methods=["POST"])  # block4-drohnen-sec-v1\n',
    "luft": '@app.route("/api/mesh_luft", methods=["POST"])  # block4-drohnen-sec-v1\n',
}

# meshPost ergaenzt POST nur, wenn POST fehlt. Wenn die Route nur POST kann, ist GET 405.
# lageMesh1 ersetzt die View von /api/mesh_freq; Methode bleibt die der Regel.

LP_OLD = 'fetch("/api/mesh_freq")'
LP_NEW = 'fetch("/api/mesh_freq",{method:"POST"})'


def _rd(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _once(txt, old, name):
    n = txt.count(old)
    if n != 1:
        raise RuntimeError("%s: Anker fehlt oder nicht eindeutig (%d)" % (name, n))


def _marker_tail(txt, note):
    if not txt.endswith("\n"):
        txt += "\n"
    return txt + "\n# ===== %s: %s =====\n" % (MARKER, note)


def patch_alfa_drohnen(txt):
    if MARKER in txt:
        if "_b4_ok" not in txt:
            raise RuntimeError("alfa_drohnen.py: Marker unvollstaendig")
        return txt, 0
    _once(txt, AD_OLD, "alfa_drohnen.py dedup")
    _once(txt, AD_SEND_OLD, "alfa_drohnen.py versand")
    txt = txt.replace(AD_OLD, AD_NEW, 1).replace(AD_SEND_OLD, AD_SEND_NEW, 1)
    return _marker_tail(txt, "Alarm-Entdopplung erst nach Erfolg"), 1


def patch_drohnen_page(txt):
    if MARKER in txt:
        if "_B4_TILES_LOCK" not in txt:
            raise RuntimeError("drohnen_page.py: Marker unvollstaendig")
        return txt, 0
    _once(txt, DP_OLD, "drohnen_page.py start_tiles_fetch")
    txt = txt.replace(DP_OLD, DP_NEW, 1)
    return _marker_tail(txt, "Kachel-Download ohne Doppelstart und Zombie"), 1


def patch_dashboard(txt):
    if MARKER in txt:
        need = ("_b4_release_alert", "_b4_scanner_view", 'methods=["POST"])  # block4-drohnen-sec-v1', "restore_timeout")
        if not all(x in txt for x in need):
            raise RuntimeError("dashboard.py: Marker unvollstaendig")
        return txt, 0
    for old, name in (
        (D_HELPER_OLD, "dashboard.py alert-def"),
        (D_ALERT_OLD, "dashboard.py dedup"),
        (D_EARLY1_OLD, "dashboard.py pushover fehlt"),
        (D_EARLY2_OLD, "dashboard.py disabled"),
        (D_RET_OLD, "dashboard.py alert-return"),
        (D_VIEW_OLD, "dashboard.py read-live"),
        (D_SCAN_OLD, "dashboard.py scanner"),
        (D_RESTORE_OLD, "dashboard.py restore"),
    ):
        _once(txt, old, name)
    for k, old in ROUTE_OLD.items():
        _once(txt, old, "dashboard.py route " + k)
    txt = txt.replace(D_HELPER_OLD, D_HELPER_NEW, 1)
    txt = txt.replace(D_ALERT_OLD, D_ALERT_NEW, 1)
    txt = txt.replace(D_EARLY1_OLD, D_EARLY1_NEW, 1)
    txt = txt.replace(D_EARLY2_OLD, D_EARLY2_NEW, 1)
    txt = txt.replace(D_RET_OLD, D_RET_NEW, 1)
    txt = txt.replace(D_VIEW_OLD, D_VIEW_NEW, 1)
    txt = txt.replace(D_SCAN_OLD, D_SCAN_NEW, 1)
    txt = txt.replace(D_RESTORE_OLD, D_RESTORE_NEW, 1)
    for k in ROUTE_OLD:
        txt = txt.replace(ROUTE_OLD[k], ROUTE_NEW[k], 1)
    return _marker_tail(txt, "Drohnen-Alarm, Mesh nur POST, /drohnen-Status, Restore-Timeout"), 1


def patch_lage_pages(txt):
    if MARKER in txt:
        if LP_NEW not in txt:
            raise RuntimeError("lage_pages.py: Marker unvollstaendig")
        return txt, 0
    if LP_NEW in txt and LP_OLD not in txt:
        return _marker_tail(txt, "Netzfrequenz-Aufruf per POST"), 1
    _once(txt, LP_OLD, "lage_pages.py mesh_freq-Aufruf")
    txt = txt.replace(LP_OLD, LP_NEW, 1)
    return _marker_tail(txt, "Netzfrequenz-Aufruf per POST"), 1


PATCHERS = {
    "alfa_drohnen.py": patch_alfa_drohnen,
    "drohnen_page.py": patch_drohnen_page,
    "dashboard.py": patch_dashboard,
    "lage_pages.py": patch_lage_pages,
}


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
    tmp = p + ".tmp." + MARKER
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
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
    req = urllib.request.Request(url, headers={"User-Agent": "apply-block4-drohnen-sec-v1/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return e.code, body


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


def _svc_state(svc):
    try:
        r = _run(["systemctl", "is-active", svc], check=False)
        return (r.stdout or "").strip()
    except Exception:
        return "unknown"


def _svc_exists(svc):
    try:
        r = _run(["systemctl", "show", svc, "-p", "LoadState"], check=False)
        return "LoadState=loaded" in (r.stdout or "")
    except Exception:
        return False


def _count_tracebacks(service, since_ts):
    try:
        since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
        r = _run(["journalctl", "-u", service, "--since", since_str, "--no-pager"], check=False)
        return r.stdout.count("Traceback (most recent call last)")
    except Exception:
        return 0


def _compile(path):
    py_compile.compile(path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), "b4chk-%d.pyc" % os.getpid()))


def _restart_all(alfa_was_active):
    _run(["systemctl", "restart", DASH_SVC], check=False)
    if alfa_was_active:
        _run(["systemctl", "restart", ALFA_SVC], check=False)


def apply_live(app_dir=DEFAULT_APP_DIR, backup_base=DEFAULT_BACKUP_BASE, restart=True):
    paths = {fn: os.path.join(app_dir, fn) for fn in FILES}
    new_txt = {}
    changes = {}
    bdir = None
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

    alfa_was_active = False
    try:
        alfa_was_active = _svc_exists(ALFA_SVC) and _svc_state(ALFA_SVC) == "active"
    except Exception:
        alfa_was_active = False

    def rollback(reason):
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        try:
            for fn in FILES:
                bp = os.path.join(bdir, fn)
                if os.path.isfile(bp):
                    shutil.copy2(bp, paths[fn])
                    _chown_fmg(paths[fn])
            if restart:
                _restart_all(alfa_was_active)
                _wait_boot(_detect_dash_port(app_dir), max_s=120)
        except Exception as ex:
            print("ROLLBACK-Fehler: %s" % ex, file=sys.stderr)
        return 1

    try:
        for fn in FILES:
            _wr_atomic(paths[fn], new_txt[fn])
        if os.environ.get("BLOCK4_TEST_BREAK_COMPILE") == "1":
            with open(paths["drohnen_page.py"], "a", encoding="utf-8") as f:
                f.write("\ndef _b4_broken(:\n")
        for fn in FILES:
            _compile(paths[fn])
        if not restart:
            print("OK %s: ohne Neustart, changes=%s, backup=%s" % (MARKER, ch_txt, bdir))
            return 0
        t_restart = time.time()
        _restart_all(alfa_was_active)
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)
        if not _svc_state(DASH_SVC) == "active":
            time.sleep(5)
            if _svc_state(DASH_SVC) != "active":
                return rollback("Dienst nicht active: %s" % DASH_SVC)
        alfa_state = "nicht vorhanden"
        if alfa_was_active:
            alfa_state = _svc_state(ALFA_SVC)
            if alfa_state != "active":
                time.sleep(5)
                alfa_state = _svc_state(ALFA_SVC)
            if alfa_state != "active":
                return rollback("Dienst nicht active: %s" % ALFA_SVC)
        elif _svc_exists(ALFA_SVC):
            alfa_state = _svc_state(ALFA_SVC)
        codes = {}
        for ep in CHECK_EPS:
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=30.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep.startswith("/api/"):
                json.loads(body.decode("utf-8", "replace"))
        for ep in GET405_EPS:
            c, _body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=20.0)
            codes["GET " + ep] = c
            if c != 405:
                return rollback("GET %s -> %d statt 405" % (ep, c))
        svcs = [DASH_SVC] + ([ALFA_SVC] if alfa_was_active else [])
        tbs = {svc: _count_tracebacks(svc, t_restart) for svc in svcs}
        tb = sum(tbs.values())
        if tb > 0:
            return rollback("neue Tracebacks: %s" % ",".join("%s=%d" % kv for kv in tbs.items()))
        print("OK %s: port=%d, dienste=%s/%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            MARKER, port, DASH_SVC, ALFA_SVC, alfa_state,
            "/".join("%s:%d" % (k, v) for k, v in codes.items()), tb, ch_txt, bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


if __name__ == "__main__":
    try:
        app_dir = os.environ.get("BLOCK4_APP_DIR") or DEFAULT_APP_DIR
        backup_base = os.environ.get("BLOCK4_BACKUP_BASE") or DEFAULT_BACKUP_BASE
        restart = os.environ.get("BLOCK4_NO_RESTART") != "1"
        sys.exit(apply_live(app_dir, backup_base, restart=restart))
    except Exception as ex:
        print("FEHLER: %s: %s" % (type(ex).__name__, ex), file=sys.stderr)
        sys.exit(1)
