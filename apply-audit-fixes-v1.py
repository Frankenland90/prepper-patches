#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotenter Installer audit-fixes-v1: NINA-Kachel, SQLite-Timeout, /funk-Cache."""
import datetime
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

PATCH_ID = "audit-fixes-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "150"))
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"

DASH_BASE = "39d424b65262c11d"
DASH_TARGET = "6aebbaf3e6a5f4ce"
LAGE_BASE = "f01e3de56f415e5d"
LAGE_TARGET = "7974c0e1fd3ddaa0"
EDDN_REPO = "a705ef28b2556f92"
ACARS_REPO = "45c770522cc8591c"
FC_BASE = "f57fe54bf8999258"

MARKER = "auditFixesV1"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sha16(data):
    return sha(data)[:16]


def run_cmd(cmd, timeout=90):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        if p.returncode != 0:
            raise RuntimeError("%s -> %s %s" % (" ".join(cmd), p.returncode, (p.stdout or "")[-300:]))
        return (p.stdout or "").strip()
    except Exception:
        raise


def atomic_write(path, data, mode=0o644, uid=None, gid=None):
    path = Path(path)
    tmp = path.with_name(path.name + ".auditfixes.tmp")
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, mode)
        if uid is not None and gid is not None:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def compile_python(path):
    try:
        src = Path(path).read_text(encoding="utf-8")
        compile(src, str(path), "exec")
    except Exception as exc:
        raise RuntimeError("Syntaxfehler %s: %s" % (Path(path).name, exc))


def detect_port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", txt, re.M)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 65535 and val not in (8000, 8080):
                    return val
    except Exception:
        pass
    return 5000


def fetch_url(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.getcode(), raw.decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return exc.code, raw.decode("utf-8", errors="replace"), str(exc)
    except Exception as exc:
        return 0, "", "%s: %s" % (type(exc).__name__, exc)


CACHE_BLOCK = r'''
# ===== auditFixesV1: Endantwort-Cache fuer GET /funk und GET /api/sdr/ui (10 s) =====
try:
    import threading as _afx_threading
    import time as _afx_time

    class _AfxCacheIter:
        def __init__(self, chunks):
            self._chunks = chunks

        def __iter__(self):
            return iter(self._chunks)

        def close(self):
            return None

    class _AfxFinalCache:
        """WSGI-Huelle ausserhalb aller after_request-Haken. Fehler fallen auf normales Rendern zurueck."""

        TTL = 10.0
        MAX = 32
        PATHS = ("/funk", "/api/sdr/ui")

        def __init__(self, inner):
            self.inner = inner
            self.lock = _afx_threading.Lock()
            self.store = {}

        def _key(self, environ):
            return (environ.get("PATH_INFO") or "") + "?" + (environ.get("QUERY_STRING") or "")

        def __call__(self, environ, start_response):
            try:
                method = (environ.get("REQUEST_METHOD") or "GET").upper()
                path = environ.get("PATH_INFO") or ""
                cacheable = method == "GET" and path in self.PATHS
            except Exception:
                cacheable = False
            if not cacheable:
                return self.inner(environ, start_response)
            try:
                key = self._key(environ)
                now = _afx_time.monotonic()
                hit = None
                with self.lock:
                    item = self.store.get(key)
                    if item is not None and (now - item[0]) < self.TTL:
                        hit = item
                    elif item is not None:
                        self.store.pop(key, None)
                if hit is not None:
                    start_response(hit[1], list(hit[2]))
                    return _AfxCacheIter([hit[3]])
            except Exception:
                return self.inner(environ, start_response)

            captured = {"status": None, "headers": None, "exc": None}

            def _sr(status, headers, exc_info=None):
                captured["status"] = status
                captured["headers"] = list(headers)
                captured["exc"] = exc_info
                return lambda _data: None

            result = self.inner(environ, _sr)
            try:
                chunks = []
                try:
                    for chunk in result:
                        chunks.append(chunk)
                finally:
                    closer = getattr(result, "close", None)
                    if callable(closer):
                        closer()
                body = b"".join(chunks)
                status = captured["status"] or "500 Internal Server Error"
                headers = captured["headers"] or []
                ctype = ""
                for hk, hv in headers:
                    if str(hk).lower() == "content-type":
                        ctype = str(hv).lower()
                        break
                if str(status).startswith("200") and ("text/html" in ctype or "json" in ctype):
                    with self.lock:
                        if len(self.store) >= self.MAX and key not in self.store:
                            oldest = min(self.store.items(), key=lambda kv: kv[1][0])[0]
                            self.store.pop(oldest, None)
                        self.store[key] = (_afx_time.monotonic(), status, list(headers), body)
                if captured["exc"] is not None:
                    start_response(status, headers, captured["exc"])
                else:
                    start_response(status, headers)
                return _AfxCacheIter([body])
            except Exception:
                try:
                    status = captured["status"]
                    headers = captured["headers"]
                    if status is not None and headers is not None:
                        if captured["exc"] is not None:
                            start_response(status, headers, captured["exc"])
                        else:
                            start_response(status, headers)
                        return result
                except Exception:
                    pass
                raise

    if "app" in globals() and hasattr(app, "wsgi_app"):
        if not isinstance(app.wsgi_app, _AfxFinalCache):
            app.wsgi_app = _AfxFinalCache(app.wsgi_app)
            print("auditFixesV1: Endantwort-Cache /funk und /api/sdr/ui aktiv (10 s)", flush=True)
except Exception as _afx_exc:
    try:
        print("auditFixesV1 Cache nicht aktiv:", type(_afx_exc).__name__, _afx_exc, flush=True)
    except Exception:
        pass
# ===== /auditFixesV1 =====

'''


def patch_dashboard(text):
    try:
        if MARKER in text:
            return text
        marker = '\nif __name__ == "__main__":\n    # sourceWatch final\n'
        if text.count(marker) != 1:
            raise RuntimeError("dashboard.py: Hauptblock nicht genau einmal gefunden")
        idx = text.rfind(marker)
        return text[:idx] + "\n" + CACHE_BLOCK + text[idx:]
    except Exception:
        raise


def patch_lage(text):
    try:
        old_wrap = '  <div class="card full">\n    \n  <div class="card full">\n    <div class="title">NINA Warnungen</div>'
        new_wrap = '  <div class="card full">\n    <div class="title">NINA Warnungen</div>'
        old_div = '      <div style="color:#94a3b8">{% if nina_mesh_status is defined and nina_mesh_status.cleared %}\n'
        new_div = '      {% if nina_mesh_status is defined and nina_mesh_status.cleared %}\n'
        old_close = '    </div>\n\n  </div>\n</div>\n\n  <div class="card full" style="padding:10px;text-align:center">\n'
        new_close = '    </div>\n\n  </div>\n\n  <div class="card full" style="padding:10px;text-align:center">\n'
        if old_wrap not in text and new_wrap in text and old_div not in text:
            return text
        if text.count(old_wrap) != 1:
            raise RuntimeError("lage_pages.py: NINA-Umschlag nicht genau einmal gefunden")
        if text.count(old_div) != 1:
            raise RuntimeError("lage_pages.py: offenes div nicht genau einmal gefunden")
        text = text.replace(old_wrap, new_wrap, 1)
        text = text.replace(old_div, new_div, 1)
        if text.count(old_close) != 1:
            raise RuntimeError("lage_pages.py: aeusseres Ende der NINA-Kachel nicht genau einmal gefunden")
        return text.replace(old_close, new_close, 1)
    except Exception:
        raise


def patch_eddn(text):
    try:
        old = "        con = sqlite3.connect(pfad)\n"
        new = (
            "        con = sqlite3.connect(pfad, timeout=10)\n"
            "        try:\n"
            "            con.execute(\"PRAGMA busy_timeout=10000\")\n"
            "        except sqlite3.Error:\n"
            "            pass\n"
        )
        if "sqlite3.connect(pfad, timeout=10)" in text and "busy_timeout=10000" in text:
            return text
        if text.count(old) != 1:
            raise RuntimeError("eddn_atis.py: Anker sqlite3.connect(pfad) nicht genau einmal gefunden")
        return text.replace(old, new, 1)
    except Exception:
        raise


def patch_acars(text):
    try:
        old = "                return sqlite3.connect(p)\n"
        new = (
            "                con = sqlite3.connect(p, timeout=10)\n"
            "                try:\n"
            "                    con.execute(\"PRAGMA busy_timeout=10000\")\n"
            "                except sqlite3.Error:\n"
            "                    pass\n"
            "                return con\n"
        )
        if "con = sqlite3.connect(p, timeout=10)" in text and "busy_timeout=10000" in text:
            return text
        if text.count(old) != 1:
            raise RuntimeError("acars_wetter.py: Anker sqlite3.connect(p) nicht genau einmal gefunden")
        return text.replace(old, new, 1)
    except Exception:
        raise


def patch_fullcheck(data, dash_sha, dash_bytes, lage_sha, lage_bytes):
    try:
        text = data.decode("utf-8")
        dollar = chr(36)
        old_d = 'DASH_SHA16="' + DASH_BASE + '"'
        new_d = 'DASH_SHA16="' + dash_sha + '"'
        old_db = 'DASH_BYTES="' + dollar + '{FC_DASH_BYTES:-1818483}"'
        new_db = 'DASH_BYTES="' + dollar + '{FC_DASH_BYTES:-' + str(dash_bytes) + '}"'
        old_l = 'LAGE_SHA16="' + dollar + '{FC_LAGE_SHA16:-' + LAGE_BASE + '}"'
        new_l = 'LAGE_SHA16="' + dollar + '{FC_LAGE_SHA16:-' + lage_sha + '}"'
        old_lb = 'LAGE_BYTES="' + dollar + '{FC_LAGE_BYTES:-259793}"'
        new_lb = 'LAGE_BYTES="' + dollar + '{FC_LAGE_BYTES:-' + str(lage_bytes) + '}"'
        if text.count(new_d) == 1 and text.count(new_l) == 1:
            return data
        if text.count(old_d) != 1 or text.count(old_db) != 1:
            raise RuntimeError("fullcheck.sh: Dashboard-Sollwert unbekannt")
        if text.count(old_l) != 1 or text.count(old_lb) != 1:
            raise RuntimeError("fullcheck.sh: lage_pages-Sollwert unbekannt")
        text = text.replace(old_d, new_d, 1).replace(old_db, new_db, 1)
        text = text.replace(old_l, new_l, 1).replace(old_lb, new_lb, 1)
        return text.encode("utf-8")
    except Exception:
        raise


def wait_sysboot(port):
    try:
        deadline = time.monotonic() + WAIT_S
        last = "unbekannt"
        while time.monotonic() < deadline:
            if not SKIP_SYSTEMD:
                try:
                    st = run_cmd(["systemctl", "is-active", DASH], timeout=10)
                except Exception as exc:
                    st = str(exc)
                if st != "active":
                    last = "Dienst=%s" % st
                    time.sleep(1.5)
                    continue
            code, body, err = fetch_url("http://127.0.0.1:%d/api/sysboot/status" % port, timeout=8)
            if code == 200:
                try:
                    data = json.loads(body)
                except Exception:
                    last = "sysboot kein JSON"
                    time.sleep(1.5)
                    continue
                if data.get("loading") is False:
                    return "loading=False"
                last = "loading=%s" % data.get("loading")
            else:
                last = "sysboot status=%s err=%s" % (code, err)
            time.sleep(1.5)
        print("Hinweis: sysBoot nach %.0f s nicht fertig (%s), Seitenpruefung folgt" % (WAIT_S, last))
        return last
    except Exception as exc:
        return "sysboot Fehler %s" % type(exc).__name__


def nina_ok(body):
    try:
        idx = body.find("NINA Warnungen")
        if idx < 0:
            return False, "NINA Warnungen fehlt"
        before = body[max(0, idx - 250):idx]
        if 'class="card full"' in before and before.count('class="card full"') > 1:
            return False, "NINA weiterhin in doppelter Kachel"
        if "display:contents" in before and "card full" in before:
            return False, "NINA-Umschlag noch vorhanden"
        if before.count('<div class="card full">') != 1:
            return False, "NINA-Kachel nicht eindeutig"
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def health_check():
    try:
        p = detect_port()
        boot = wait_sysboot(p)
        last_err = "unbekannt"
        for n in range(8):
            try:
                if not SKIP_SYSTEMD:
                    st = run_cmd(["systemctl", "is-active", DASH], timeout=10)
                    if st != "active":
                        raise RuntimeError("Dienst=%s" % st)
                res = {}
                for ep in ("/", "/funk", "/api/sdr/ui", "/lokale-energie"):
                    code, body, err = fetch_url("http://127.0.0.1:%d%s" % (p, ep), timeout=30)
                    if code != 200:
                        raise RuntimeError("%s -> HTTP %s err=%s len=%d sysboot=%s" % (ep, code, err, len(body), boot))
                    res[ep] = code
                    if ep == "/":
                        ok, why = nina_ok(body)
                        if not ok:
                            raise RuntimeError("NINA-Pruefung: %s" % why)
                t0 = time.perf_counter()
                code, body, err = fetch_url("http://127.0.0.1:%d/funk" % p, timeout=30)
                ms = (time.perf_counter() - t0) * 1000
                if code != 200:
                    raise RuntimeError("/funk zweite Anfrage HTTP %s" % code)
                print("/funk zweite Anfrage %.0f ms" % ms)
                res["funk_ms"] = ms
                return res
            except Exception as exc:
                last_err = str(exc)
                if n + 1 < 8:
                    time.sleep(2)
        raise RuntimeError("Health-Check fehlgeschlagen: %s" % last_err)
    except Exception:
        raise


def rollback(backup, originals, meta):
    errors = []
    try:
        for path, data in originals.items():
            name = Path(path).name
            try:
                m = meta.get(path) or {}
                atomic_write(path, data, mode=m.get("mode", 0o644), uid=m.get("uid"), gid=m.get("gid"))
                got = sha16(Path(path).read_bytes())
                exp = sha16(data)
                print("Rollback %s sha16=%s erwartet=%s %s" % (name, got, exp, "OK" if got == exp else "ABWEICHUNG"))
                if got != exp:
                    errors.append(name)
            except Exception as exc:
                errors.append("%s: %s" % (name, exc))
                print("Rollback FEHLER %s: %s" % (name, exc))
        if not SKIP_SYSTEMD:
            try:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
                print("Rollback Dienst neu gestartet")
            except Exception as exc:
                errors.append("Neustart: %s" % exc)
                print("Rollback FEHLER Neustart: %s" % exc)
        print("Rollback OK" if not errors else "Rollback FEHLER: %s" % "; ".join(errors))
    except Exception as exc:
        print("Rollback FEHLER: %s" % exc)


def main():
    lockfile = None
    try:
        BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
        lockfile = open(str(BACKUP_ROOT / ".apply-audit-fixes.lock"), "w", encoding="utf-8")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        files = {
            "dashboard.py": APP_DIR / "dashboard.py",
            "lage_pages.py": APP_DIR / "lage_pages.py",
            "eddn_atis.py": APP_DIR / "eddn_atis.py",
            "acars_wetter.py": APP_DIR / "acars_wetter.py",
        }
        originals = {}
        planned = {}
        for name, path in files.items():
            if not path.is_file():
                raise RuntimeError("%s fehlt" % name)
            data = path.read_bytes()
            originals[str(path)] = data
            print("Basis %s sha16=%s bytes=%d" % (name, sha16(data), len(data)))

        dash = originals[str(files["dashboard.py"])]
        lage = originals[str(files["lage_pages.py"])]
        d16, l16 = sha16(dash), sha16(lage)
        if d16 not in (DASH_BASE, DASH_TARGET):
            raise RuntimeError("dashboard.py fremder Hash %s, Abbruch" % d16)
        if l16 not in (LAGE_BASE, LAGE_TARGET):
            raise RuntimeError("lage_pages.py fremder Hash %s, Abbruch" % l16)

        new_dash = patch_dashboard(dash.decode("utf-8")).encode("utf-8")
        new_lage = patch_lage(lage.decode("utf-8")).encode("utf-8")
        if d16 == DASH_BASE and sha16(new_dash) != DASH_TARGET:
            raise RuntimeError("dashboard.py Zielhash %s statt %s" % (sha16(new_dash), DASH_TARGET))
        if l16 == LAGE_BASE and sha16(new_lage) != LAGE_TARGET:
            raise RuntimeError("lage_pages.py Zielhash %s statt %s" % (sha16(new_lage), LAGE_TARGET))
        if d16 == DASH_TARGET and new_dash != dash:
            raise RuntimeError("dashboard.py Zielstand wuerde sich erneut aendern")
        if l16 == LAGE_TARGET and new_lage != lage:
            raise RuntimeError("lage_pages.py Zielstand wuerde sich erneut aendern")

        eddn = originals[str(files["eddn_atis.py"])]
        acars = originals[str(files["acars_wetter.py"])]
        print("Hinweis eddn_atis.py Repo-Stand sha16=%s, live erfasst=%s" % (EDDN_REPO, sha16(eddn)))
        print("Hinweis acars_wetter.py Repo-Stand sha16=%s, live erfasst=%s" % (ACARS_REPO, sha16(acars)))
        new_eddn = patch_eddn(eddn.decode("utf-8")).encode("utf-8")
        new_acars = patch_acars(acars.decode("utf-8")).encode("utf-8")
        print("Ziel eddn_atis.py sha16=%s" % sha16(new_eddn))
        print("Ziel acars_wetter.py sha16=%s" % sha16(new_acars))
        print("Ziel dashboard.py sha16=%s" % sha16(new_dash))
        print("Ziel lage_pages.py sha16=%s" % sha16(new_lage))

        if new_dash != dash:
            planned[str(files["dashboard.py"])] = new_dash
        if new_lage != lage:
            planned[str(files["lage_pages.py"])] = new_lage
        if new_eddn != eddn:
            planned[str(files["eddn_atis.py"])] = new_eddn
        if new_acars != acars:
            planned[str(files["acars_wetter.py"])] = new_acars

        fc_orig = None
        if FULLCHECK.is_file():
            fc_orig = FULLCHECK.read_bytes()
            originals[str(FULLCHECK)] = fc_orig
            print("Basis fullcheck.sh sha16=%s" % sha16(fc_orig))
            fc_new = patch_fullcheck(fc_orig, sha16(new_dash), len(new_dash), sha16(new_lage), len(new_lage))
            print("Ziel fullcheck.sh sha16=%s" % sha16(fc_new))
            if fc_new != fc_orig:
                planned[str(FULLCHECK)] = fc_new
        else:
            print("Hinweis: fullcheck.sh nicht gefunden, Sollwerte nicht geaendert")

        if not planned:
            print("OK %s: bereits installiert (idempotent), keine Aenderung." % PATCH_ID)
            return 0

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUP_ROOT / ("%s-%s" % (PATCH_ID, stamp))
        backup.mkdir(parents=True, exist_ok=True)
        meta = {}
        for path, data in originals.items():
            st = os.stat(path)
            meta[path] = {"mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid}
            (backup / Path(path).name).write_bytes(data)

        try:
            for path, data in planned.items():
                m = meta[path]
                atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % path)
            for name in ("dashboard.py", "lage_pages.py", "eddn_atis.py", "acars_wetter.py"):
                compile_python(APP_DIR / name)
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
            health_check()
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            for name in ("dashboard.py", "lage_pages.py", "eddn_atis.py", "acars_wetter.py"):
                print("%s sha16=%s" % (name, sha16((APP_DIR / name).read_bytes())))
            if FULLCHECK.is_file():
                print("fullcheck.sh sha16=%s" % sha16(FULLCHECK.read_bytes()))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(backup, originals, meta)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    finally:
        try:
            if lockfile is not None:
                lockfile.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
