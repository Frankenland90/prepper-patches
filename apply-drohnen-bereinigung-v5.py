#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-drohnen-bereinigung-v5.py
Bereinigt und repariert die Seite /drohnen (drohnen-bereinigung-v5):
- alfa_scanner.py + alfa_drohnen.py: Standard-EU-Remote-ID FA:0B:BC (ASTM F3411 / OpenDroneID, Vendor-Type 0x0D)
  wird im Beacon-Vendor-IE (und Vendor-Action-Frames) angenommen und vom vorhandenen ASTM-Parser dekodiert.
  50:6F:9A (NAN) und 26:37:12 (DJI) bleiben unveraendert.
- alfa_wlan.py (Live-Stand funk-js-20261220): Jammer-Verdacht inkl. Jammer-Episoden deaktiviert (keine neuen jammer_suspect-Eintraege, Zustand bleibt normal).
  Deauth-Flood, Evil-Twin und DFS bleiben aktiv.
- drohnen_page.py (Live-Stand 72fbe828, BKG + funk-js): Topf 2 (BOS) und Topf 3 (Verkehr/Passanten) entfernt, Topf 1 heisst "Heim- & Nachbar-WLAN",
  Topf 4 heisst "WLAN-Sicherheit" und zeigt Evil-Twin-Alarme, Jammer-Anzeige entfernt,
  alte jammer_suspect-Eintraege aus der Chronik gefiltert, Chronik mit Datum + Uhrzeit.
- Fremdanker-Pruefung je Datei (rc 2), Backup, py_compile, Neustart prepper-alfa + prepper-dashboard,
  Healthcheck (Port aus config.py) wartet bis zu 90 s, auch waehrend des sysBoot-Ladehinweises,
  Journal-Check (tb=0), automatischer Rollback, idempotent.
"""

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

PATCH_ID = "drohnen-bereinigung-v5"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
ALFA_SERVICE = os.environ.get("PREPPER_ALFA_SERVICE", "prepper-alfa")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

# (Datei, Basis-SHA256, Ziel-SHA256)
FILES = [('alfa_scanner.py', '9b9bd3cb729dccbd5cdeb003bdd24ff219f579d154b0dd38fd01b7860ae10391', 'f14a6b62905306d09d0d8a95c9cbd41166764d1fcdc992f47c30562206460c93'), ('alfa_drohnen.py', 'c8ed9596c0da4faa452f260a31b55b884efa987dd9f2595860af064bb7a5e1a8', '3109e7ff37b205f9fea26769892dca3b3ca05b5cf31f3ca1ec26cbede11ce1cd'), ('alfa_wlan.py', 'd8a9fcc1dd008d9fe6b2b970dda1fb542a4e5fe92df49d997ecc66b007386915', '63122993287ee00ccb6c3c8221c30451b8907824b328b915202fd239200fcf0c'), ('drohnen_page.py', '72fbe828b5df7304c12df4c7bbc79fd08acbd7ce81c59c64a8de061cbb149615', '8ea8133fde44598078a4a97fdb17caed6ed01c35ec37e8951872c874bae5b0d5')]

BLOBS = {
    'alfa_scanner.py': (
        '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'
    ),
    'alfa_drohnen.py': (
        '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'
        '/x+NIF2O'
    ),
    'alfa_wlan.py': (
        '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'
    ),
    'drohnen_page.py': (
        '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'
        '68hPhf8BZ/mXYA=='
    ),
}

ENDPOINTS = ["/", "/drohnen", "/api/drohnen/live", "/api/drohnen/wlan"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _target_bytes(name):
    data = zlib.decompress(base64.b64decode("".join(BLOBS[name])))
    return data


def plan(app_dir):
    """Prueft alle Dateien vor jeder Aenderung. Gibt dict name -> neue Bytes (nur zu aendernde) zurueck."""
    todo = {}
    for name, base_sha, new_sha in FILES:
        path = os.path.join(app_dir, name)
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
    return todo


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
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)\b", line)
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
    for svc in (ALFA_SERVICE, SERVICE_NAME):
        n += sum(1 for ln in _journal_lines(svc, since_ts) if "Traceback (most recent call last)" in ln)
    return n


def _journal_tail(since_ts, lines=10):
    raw = []
    for svc in (ALFA_SERVICE, SERVICE_NAME):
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
        if 'id="sbLoading"' in body and "Heim- " + chr(38) + "amp; Nachbar-WLAN" not in body:
            return True
        if "<title>Dashboard startet</title>" in body:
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
    dbody = bodies.get("/drohnen", "")
    if "Traceback (most recent call last)" in dbody:
        return False, "/drohnen enthaelt Traceback", results, False
    if _is_boot_hint(dbody):
        return False, "/drohnen zeigt noch den sysBoot-Ladehinweis", results, True
    if "Heim- " + chr(38) + "amp; Nachbar-WLAN" not in dbody or "WLAN-Sicherheit" not in dbody:
        return False, "/drohnen ohne neue Kacheln", results, True
    if 'id="drWlanBosCard"' in dbody or 'id="drWlanVerkehrCard"' in dbody or 'id="drWhBj"' in dbody:
        return False, "/drohnen zeigt noch entfernte Kacheln", results, False
    for ep in ("/api/drohnen/live", "/api/drohnen/wlan"):
        try:
            j = json.loads(bodies.get(ep, ""))
        except Exception:
            return False, "%s kein JSON" % ep, results, True
        if not isinstance(j, dict) or not j.get("ok"):
            return False, "%s ohne ok" % ep, results, True
    alfa_st = _svc_state(ALFA_SERVICE)
    if alfa_st != "active":
        return False, "Dienst %s ist %s" % (ALFA_SERVICE, alfa_st), results, True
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
                # echte Seitenfehler (entfernte Kacheln noch da, Traceback im Body): nicht weiter warten
                return False, msg, results
        if time.time() >= deadline:
            return False, last_msg, last_results
        time.sleep(HEALTH_POLL_S)


def _rollback(backup_dir, names, app_dir):
    for name in names:
        try:
            bpath = os.path.join(backup_dir, name)
            path = os.path.join(app_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        for svc in (ALFA_SERVICE, SERVICE_NAME):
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
            todo = plan(app_dir)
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
            shutil.copy2(os.path.join(app_dir, name), os.path.join(backup_dir, name))

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            for name in changed:
                path = os.path.join(app_dir, name)
                mode = os.stat(path).st_mode & 0o777
                _atomic_write(path, todo[name], mode=mode, uid=uid, gid=gid)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1

        changes = ",".join("%s:%d" % (n.split(".")[0], 1 if n in todo else 0) for n in names)
        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=%s, backup=%s" % (PATCH_ID, port, changes, backup_dir))
            return 0

        try:
            _restart(ALFA_SERVICE)
            time.sleep(2.0)
            alfa_st = _svc_state(ALFA_SERVICE)
            if alfa_st != "active":
                raise RuntimeError("Dienst %s ist %s" % (ALFA_SERVICE, alfa_st))
            _restart(SERVICE_NAME)
        except Exception as exc:
            print("FEHLER Neustart: %s - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1

        ok, msg, results = _wait_and_verify(port, since_ts)
        tb = _journal_tracebacks(since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1

        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, alfa=%s:%s, dienst=%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            PATCH_ID, port, ALFA_SERVICE, _svc_state(ALFA_SERVICE), SERVICE_NAME, _svc_state(SERVICE_NAME),
            http_txt, tb, changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
