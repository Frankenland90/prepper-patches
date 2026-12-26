#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''apply-sonde-horizont-v1.py
Ergaenzt auf /sonde (BND-Prepper) die minimale Empfangshoehe und den Empfangshorizont:
- sonde_page.py: sonde_log.min_alt_m (idempotente Spalte + rueckwirkender Backfill aus
  sonde_profile bzw. first/last/max_alt_m), laufende Aktualisierung bei jedem Paket
  (plausibel 100..50000 m), min_alt_m je Logbuch-Eintrag in /api/sonde/full.
- horizont: je Sektor N..NW flachster wahrer Hoehenwinkel (Erdkruemmung) aus
  sonde_profile der letzten 180 Tage, tiefste Hoehe, Distanz/Hoehe des flachsten Punkts.
- UI: Logbuch-Spalte Hoehe (Min / Max), Umschalter Distanz | Horizont am Polarplot.
- wetter_mos.py und dashboard.py bleiben unveraendert (wetter_mos.py nur Fremdanker).
- Fremdanker (rc 2), Backup, py_compile, Neustart prepper-dashboard, 90-s-Healthcheck
  inkl. sysBoot-Ladehinweis, tb=0, automatischer Rollback, idempotent.
'''

import base64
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
import zlib

PATCH_ID = "sonde-horizont-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

FILES = [('wetter_mos.py', 'da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90', 'da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90'), ('sonde_page.py', '9dd32ef2c7b73465cef82c043ef0f9a16ea2ce175ec70f6ec7228208a7544df6', '4f956e3237761b15bc774118cae5baf7e656ad002da021c00e4da61c8050c9e4')]

BLOBS = {
    'wetter_mos.py': (
        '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'
        '75dxk5hl8anIGsS9C/DJyv8AhwRoOg=='
    ),
    'sonde_page.py': (
        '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'
        'wYVEXz9/8er5uxZboY8CZT/Nwf4Pp0675A=='
    ),
}

ENDPOINTS = ["/", "/sonde", "/api/sonde/full"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _target_bytes(name):
    return zlib.decompress(base64.b64decode("".join(BLOBS[name])))


def plan(app_dir):
    """Prueft alle Dateien vor jeder Aenderung. Gibt (todo, created_names) zurueck."""
    todo = {}
    created = []
    for name, base_sha, new_sha in FILES:
        path = os.path.join(app_dir, name)
        if base_sha is None:
            if not os.path.exists(path):
                new = _target_bytes(name)
                if _sha(new) != new_sha:
                    raise ValueError("%s Ziel-Hash weicht ab: %s" % (name, _sha(new)[:16]))
                todo[name] = new
                created.append(name)
                continue
            cur = open(path, "rb").read()
            cur_sha = _sha(cur)
            if cur_sha == new_sha:
                continue
            raise ValueError("%s existiert bereits mit unbekanntem Stand (sha16=%s, erwartet neu oder Ziel %s)" % (
                name, cur_sha[:16], new_sha[:16]))
        if not os.path.isfile(path):
            raise ValueError("Datei fehlt: %s" % name)
        cur = open(path, "rb").read()
        cur_sha = _sha(cur)
        if cur_sha == new_sha:
            continue
        if cur_sha != base_sha:
            raise ValueError("%s entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
                name, cur_sha[:16], base_sha[:16], new_sha[:16]))
        new = _target_bytes(name)
        if _sha(new) != new_sha:
            raise ValueError("%s Ziel-Hash weicht ab: %s" % (name, _sha(new)[:16]))
        todo[name] = new
    return todo, created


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
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535:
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
    n = 0
    for svc in (SERVICE_NAME,):
        n += sum(1 for ln in _journal_lines(svc, since_ts) if "Traceback (most recent call last)" in ln)
    return n


def _journal_tail(since_ts, lines=10):
    raw = []
    for svc in (SERVICE_NAME,):
        raw += ["[%s] %s" % (svc, ln) for ln in _journal_lines(svc, since_ts)]
    cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
    return chr(10).join(cleaned[-lines:])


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
    if "horizont-v1" not in str(j.get("version") or ""):
        return False, "/api/sonde/full ohne horizont-v1", results, True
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


def _rollback(backup_dir, names, app_dir, created_names=()):
    created_set = set(created_names or ())
    for name in names:
        try:
            bpath = os.path.join(backup_dir, name)
            path = os.path.join(app_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
            elif name in created_set and os.path.exists(path):
                os.unlink(path)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        for svc in (SERVICE_NAME,):
            try:
                subprocess.run(["systemctl", "restart", svc], timeout=60, check=False)
            except Exception:
                pass


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        try:
            todo, created_names = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        names = [f[0] for f in FILES]
        if not todo:
            print("OK %s: port=%d, changes=%s (bereits aktuell)" % (
                PATCH_ID, port, ",".join("%s:0" % n.split(".")[0] for n in names)))
            return 0

        try:
            with tempfile.TemporaryDirectory(prefix="db-chk-") as td:
                for name, data in todo.items():
                    tp = os.path.join(td, name)
                    open(tp, "wb").write(data)
                    r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True)
                    if r.returncode != 0:
                        print("ABBRUCH (py_compile %s): %s" % (name, r.stderr.strip()), file=sys.stderr)
                        return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        changed = [n for n in names if n in todo]
        for name in changed:
            src_p = os.path.join(app_dir, name)
            if os.path.isfile(src_p):
                shutil.copy2(src_p, os.path.join(backup_dir, name))

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            for name in changed:
                path = os.path.join(app_dir, name)
                mode = (os.stat(path).st_mode & 0o777) if os.path.isfile(path) else 0o644
                _atomic_write(path, todo[name], mode=mode, uid=uid, gid=gid)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1

        changes = ",".join("%s:%d" % (n.split(".")[0], 1 if n in todo else 0) for n in names)
        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=%s, backup=%s" % (PATCH_ID, port, changes, backup_dir))
            return 0

        try:
            _restart(SERVICE_NAME)
        except Exception as exc:
            print("FEHLER Neustart: %s - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1

        ok, msg, results = _wait_and_verify(port, since_ts)
        tb = _journal_tracebacks(since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1

        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, _svc_state(SERVICE_NAME),
            http_txt, tb, changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
