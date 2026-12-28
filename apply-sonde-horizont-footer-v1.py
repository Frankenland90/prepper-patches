#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''apply-sonde-horizont-footer-v1.py
sonde-horizont-footer-v1: praezisiert nur die SVG-Fusszeile des Horizont-Panoramas auf /sonde (BND-Prepper).
- sonde_page.py: in render_horizont_svg wird der Fusszeilen-Text ersetzt:
    alt: Flachster Empfangswinkel ab Kaeswasser (180 Tage) - niedrig = freier Horizont
    neu: Flachster Winkel ab Kaeswasser - Wert unten = tiefste Hoehe (180 Tage)
  (die untere km-Zeile zeigt die tiefste empfangene Hoehe, nicht die Distanz).
- Keine andere Zeile, keine andere Datei wird geaendert (VERSION bleibt unveraendert).
- Ausgangsstand sonde_page.py sha16 7f8930c702f20c5c, Zielstand sha16 f1d52473ace230a8.
- Fremdstand wird abgelehnt (rc 2), Backup, py_compile, Neustart prepper-dashboard,
  90-s-Healthcheck (/, /sonde, /api/sonde/full, neue Fusszeile, tb=0), automatischer Rollback, idempotent.
Aufruf: sudo python3 apply-sonde-horizont-footer-v1.py
'''

import datetime
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.dont_write_bytecode = True

PATCH_ID = "sonde-horizont-footer-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

TARGET_FILE = "sonde_page.py"
BASE_SHA = "7f8930c702f20c5c2ca6e6cdc072e30ce971b8c560f474332511f5160839882c"
NEW_SHA = "f1d52473ace230a8c4e010b27ec68146a9d0d37b936f45ae2b651bc5b366a24b"

OLD_FOOTER = "Flachster Empfangswinkel ab K\u00e4swasser (180 Tage) \u00b7 niedrig = freier Horizont"
NEW_FOOTER = "Flachster Winkel ab K\u00e4swasser \u00b7 Wert unten = tiefste H\u00f6he (180 Tage)"

ENDPOINTS = ["/", "/sonde", "/api/sonde/full"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def build_new(cur):
    """Erzeugt den Zielstand aus dem Basisstand. Wirft ValueError bei Abweichung."""
    txt = cur.decode("utf-8")
    if txt.count(OLD_FOOTER) != 1 or NEW_FOOTER in txt:
        raise ValueError("Fusszeilen-Anker nicht eindeutig (alt=%d, neu=%d)" % (txt.count(OLD_FOOTER), txt.count(NEW_FOOTER)))
    new = txt.replace(OLD_FOOTER, NEW_FOOTER).encode("utf-8")
    if _sha(new) != NEW_SHA:
        raise ValueError("Ziel-Hash weicht ab: %s" % _sha(new)[:16])
    return new


def plan(app_dir):
    """Prueft vor jeder Aenderung. Rueckgabe: neuer Inhalt oder None (bereits aktuell)."""
    path = os.path.join(app_dir, TARGET_FILE)
    if not os.path.isfile(path):
        raise ValueError("Datei fehlt: %s" % TARGET_FILE)
    cur = _read(path)
    cur_sha = _sha(cur)
    if cur_sha == NEW_SHA:
        if NEW_FOOTER not in cur.decode("utf-8", errors="replace"):
            raise ValueError("%s Ziel-Hash ohne neue Fusszeile" % TARGET_FILE)
        return None
    if cur_sha != BASE_SHA:
        raise ValueError("%s entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
            TARGET_FILE, cur_sha[:16], BASE_SHA[:16], NEW_SHA[:16]))
    return build_new(cur)


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _read_port(app_dir):
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            for line in open(cfg, "r", encoding="utf-8", errors="replace"):
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535 and p not in (8000, 8080):
                        return p
    except Exception:
        pass
    return 5000


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _journal_lines(service, since_ts):
    try:
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "200"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "").splitlines()
    except Exception:
        return []


def _journal_tracebacks(since_ts):
    try:
        return sum(1 for ln in _journal_lines(SERVICE_NAME, since_ts) if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def _journal_tail(since_ts, lines=10):
    try:
        raw = ["[%s] %s" % (SERVICE_NAME, ln) for ln in _journal_lines(SERVICE_NAME, since_ts)]
        cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
        return chr(10).join(cleaned[-lines:])
    except Exception:
        return ""


def _svc_state(service):
    try:
        r = subprocess.run(["systemctl", "is-active", service], capture_output=True, text=True, timeout=5)
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _restart(service):
    rr = subprocess.run(["systemctl", "restart", service], capture_output=True, text=True, timeout=60)
    if rr.returncode != 0:
        raise RuntimeError("systemctl restart %s: %s" % (service, (rr.stderr or rr.stdout).strip()))


HEALTH_WAIT_S = 90.0
HEALTH_POLL_S = 2.0


def _is_boot_hint(body):
    try:
        if 'id="sbLoading"' in body and 'id="spRadarMode"' not in body:
            return True
        if "Dashboard startet" in body and 'id="spRadarMode"' not in body:
            return True
    except Exception:
        pass
    return False


def _check_round(base):
    """Eine Healthcheck-Runde. Rueckgabe: (fertig_ok, grund, results, weiter_pollen)."""
    results = {}
    bodies = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=10)
        except Exception as exc:
            return False, "noch nicht erreichbar auf %s (%s)" % (ep, type(exc).__name__), results, True
        results[ep] = code
        bodies[ep] = body
        if code != 200:
            return False, "HTTP %d auf %s" % (code, ep), results, True
    sbody = bodies.get("/sonde", "")
    if "Traceback (most recent call last)" in sbody:
        return False, "/sonde enthaelt Traceback", results, False
    if _is_boot_hint(sbody):
        return False, "/sonde zeigt noch den sysBoot-Ladehinweis", results, True
    if 'id="spRadarMode"' not in sbody or 'id="spRadHor"' not in sbody or 'id="spRadDist"' not in sbody:
        return False, "/sonde ohne Umschalter Distanz/Horizont", results, True
    if 'sp-horizont-pano' not in sbody or 'id="spHorizontInit"' not in sbody:
        return False, "/sonde ohne Horizont-Panorama", results, True
    if "H" + chr(246) + "he (Min / Max)" not in sbody or 'id="spLogWrap"' not in sbody:
        return False, "/sonde ohne Sonden-Logbuch", results, True
    try:
        j = json.loads(bodies.get("/api/sonde/full", ""))
    except Exception:
        return False, "/api/sonde/full kein JSON", results, True
    if not isinstance(j, dict) or not j.get("ok"):
        return False, "/api/sonde/full ohne ok", results, True
    hz = j.get("horizont")
    if not isinstance(hz, dict) or not isinstance(hz.get("sektoren"), list) or len(hz.get("sektoren")) != 8:
        return False, "/api/sonde/full ohne horizont (8 Sektoren)", results, True
    lb = j.get("logbook")
    if not isinstance(lb, list):
        return False, "/api/sonde/full ohne logbook", results, True
    for e in lb:
        if not isinstance(e, dict) or "min_alt_m" not in e:
            return False, "/api/sonde/full Logbuch ohne min_alt_m", results, True
    if "horizont-v2" not in str(j.get("version") or ""):
        return False, "/api/sonde/full ohne horizont-v2", results, True
    svg = str(hz.get("svg") or "")
    if NEW_FOOTER not in svg or OLD_FOOTER in svg:
        return False, "/api/sonde/full ohne neue Horizont-Fusszeile", results, True
    if NEW_FOOTER not in sbody:
        return False, "/sonde ohne neue Horizont-Fusszeile", results, True
    return True, "OK", results, False


def _wait_and_verify(port, since_ts):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + HEALTH_WAIT_S
    last_msg = "keine Antwort"
    last_results = {}
    while True:
        if _svc_state(SERVICE_NAME) == "failed":
            last_msg = "Dienst %s failed" % SERVICE_NAME
        else:
            try:
                ok, msg, results, retry = _check_round(base)
            except Exception as exc:
                ok, msg, results, retry = False, "Healthcheck-Fehler: %s" % type(exc).__name__, {}, True
            last_msg, last_results = msg, results
            tb = _journal_tracebacks(since_ts)
            if ok and tb == 0:
                return True, "OK", results
            if ok and tb > 0:
                last_msg = "Traceback im Journal"
            elif not retry and not ok:
                return False, msg, results
        if time.time() >= deadline:
            return False, last_msg, last_results
        time.sleep(HEALTH_POLL_S)


def _rollback(backup_dir, app_dir):
    try:
        bpath = os.path.join(backup_dir, TARGET_FILE)
        path = os.path.join(app_dir, TARGET_FILE)
        if os.path.isfile(bpath):
            st = os.stat(bpath)
            shutil.copy2(bpath, path)
            os.chmod(path, st.st_mode & 0o777)
            print("Rollback: %s aus %s wiederhergestellt (sha16=%s)" % (TARGET_FILE, backup_dir, _sha(_read(path))[:16]), file=sys.stderr)
        else:
            print("Rollback-Warnung: Backup fehlt: %s" % bpath, file=sys.stderr)
    except Exception as exc:
        print("Rollback-Warnung %s: %s" % (TARGET_FILE, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=60, check=False)
        except Exception:
            pass


def _compile_ok(data):
    try:
        with tempfile.TemporaryDirectory(prefix="sp-chk-") as td:
            tp = os.path.join(td, TARGET_FILE)
            with open(tp, "wb") as fh:
                fh.write(data)
            r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True,
                               env=dict(os.environ, PYTHONPYCACHEPREFIX=os.path.join(td, "pyc")))
            if r.returncode != 0:
                return False, r.stderr.strip()
            r2 = subprocess.run([sys.executable, "-c", "import ast,sys; ast.parse(open(sys.argv[1], encoding='utf-8').read())", tp],
                                capture_output=True, text=True)
            if r2.returncode != 0:
                return False, r2.stderr.strip()
        return True, "OK"
    except Exception as exc:
        return False, "%s: %s" % (type(exc).__name__, exc)


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        try:
            new = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdstand): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        if new is None:
            print("OK %s: port=%d, changes=sonde_page:0 (bereits aktuell, sha16=%s)" % (PATCH_ID, port, NEW_SHA[:16]))
            return 0

        ok_c, msg_c = _compile_ok(new)
        if not ok_c:
            print("ABBRUCH (Syntax-Check %s): %s" % (TARGET_FILE, msg_c), file=sys.stderr)
            return 1

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        path = os.path.join(app_dir, TARGET_FILE)
        shutil.copy2(path, os.path.join(backup_dir, TARGET_FILE))
        if _sha(_read(os.path.join(backup_dir, TARGET_FILE))) != BASE_SHA:
            print("ABBRUCH: Backup nicht bitgleich, nichts geaendert", file=sys.stderr)
            return 1

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            mode = os.stat(path).st_mode & 0o777
            _atomic_write(path, new, mode=mode, uid=uid, gid=gid)
            if _sha(_read(path)) != NEW_SHA:
                raise RuntimeError("geschriebene Datei hat nicht den Ziel-Hash")
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, app_dir)
            return 1

        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=sonde_page:1, sha16=%s, backup=%s" % (
                PATCH_ID, port, NEW_SHA[:16], backup_dir))
            return 0

        try:
            _restart(SERVICE_NAME)
        except Exception as exc:
            print("FEHLER Neustart: %s - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, app_dir)
            return 1

        ok, msg, results = _wait_and_verify(port, since_ts)
        tb = _journal_tracebacks(since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, app_dir)
            return 1

        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, fusszeile=neu, changes=sonde_page:1, sha16=%s, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, _svc_state(SERVICE_NAME),
            http_txt, tb, NEW_SHA[:16], backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
