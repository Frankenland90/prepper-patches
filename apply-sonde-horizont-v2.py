#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''apply-sonde-horizont-v2.py
sonde-horizont-v2: Horizont-Modus auf /sonde (BND-Prepper) als 360-Grad-Panorama-Balkenprofil:
- sonde_page.py: sonde_log.min_alt_m (idempotente Spalte + rueckwirkender Backfill aus
  sonde_profile bzw. first/last/max_alt_m), laufende Aktualisierung bei jedem Paket
  (plausibel 100..50000 m), min_alt_m je Logbuch-Eintrag in /api/sonde/full.
- horizont: je Sektor N..NW flachster wahrer Hoehenwinkel (Erdkruemmung) aus
  sonde_profile der letzten 180 Tage, tiefste Hoehe, Distanz/Hoehe des flachsten Punkts.
- UI: Modus Horizont = Panorama-Balken N..NW (0 Grad unten, Hilfslinien 5/10/20/30 Grad,
  Farbcode gruen/hellblau/amber, Winkel ueber dem Balken, tiefste Hoehe in km unter
  dem Richtungs-Label). Modus Distanz (Polarplot) und Logbuch unveraendert.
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

PATCH_ID = "sonde-horizont-v2"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

FILES = [('wetter_mos.py', 'da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90', 'da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90'), ('sonde_page.py', '4f956e3237761b15bc774118cae5baf7e656ad002da021c00e4da61c8050c9e4', '7f8930c702f20c5c2ca6e6cdc072e30ce971b8c560f474332511f5160839882c')]

BLOBS = {
    'wetter_mos.py': (
        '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'
        '75dxk5hl8anIGsS9C/DJyv8AhwRoOg=='
    ),
    'sonde_page.py': (
        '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'
        'X715+WGXzdBHgbKfJrD/A9MYCuo='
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
