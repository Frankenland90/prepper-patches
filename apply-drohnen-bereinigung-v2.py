#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-drohnen-bereinigung-v2.py
Bereinigt und repariert die Seite /drohnen (drohnen-bereinigung-v2):
- alfa_scanner.py + alfa_drohnen.py: Standard-EU-Remote-ID FA:0B:BC (ASTM F3411 / OpenDroneID, Vendor-Type 0x0D)
  wird im Beacon-Vendor-IE (und Vendor-Action-Frames) angenommen und vom vorhandenen ASTM-Parser dekodiert.
  50:6F:9A (NAN) und 26:37:12 (DJI) bleiben unveraendert.
- alfa_wlan.py (Live-Stand funk-js-20261220): Jammer-Verdacht inkl. Jammer-Episoden deaktiviert (keine neuen jammer_suspect-Eintraege, Zustand bleibt normal).
  Deauth-Flood, Evil-Twin und DFS bleiben aktiv.
- drohnen_page.py: Topf 2 (BOS) und Topf 3 (Verkehr/Passanten) entfernt, Topf 1 heisst "Heim- & Nachbar-WLAN",
  Topf 4 heisst "WLAN-Sicherheit" und zeigt Evil-Twin-Alarme, Jammer-Anzeige entfernt,
  alte jammer_suspect-Eintraege aus der Chronik gefiltert, Chronik mit Datum + Uhrzeit.
- Fremdanker-Pruefung je Datei (rc 2), Backup, py_compile, Neustart prepper-alfa + prepper-dashboard,
  Healthcheck (Port aus config.py), Journal-Check (tb=0), automatischer Rollback, idempotent.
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

PATCH_ID = "drohnen-bereinigung-v2"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
ALFA_SERVICE = os.environ.get("PREPPER_ALFA_SERVICE", "prepper-alfa")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

# (Datei, Basis-SHA256, Ziel-SHA256)
FILES = [('alfa_scanner.py', '9b9bd3cb729dccbd5cdeb003bdd24ff219f579d154b0dd38fd01b7860ae10391', 'f14a6b62905306d09d0d8a95c9cbd41166764d1fcdc992f47c30562206460c93'), ('alfa_drohnen.py', 'c8ed9596c0da4faa452f260a31b55b884efa987dd9f2595860af064bb7a5e1a8', '3109e7ff37b205f9fea26769892dca3b3ca05b5cf31f3ca1ec26cbede11ce1cd'), ('alfa_wlan.py', 'd8a9fcc1dd008d9fe6b2b970dda1fb542a4e5fe92df49d997ecc66b007386915', '63122993287ee00ccb6c3c8221c30451b8907824b328b915202fd239200fcf0c'), ('drohnen_page.py', '3ba95c14f45fe498f4962fcbe2b9794af8522445843a91fc0df6879edf9db203', '7ec42eaac6d92ac6e502f5ebbef25c243bae13f8594a09b5a7f90d31f849a7f4')]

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
        'Z0+eRUH+i0xKnijbFZ8gvGfpZ6QfFf4CXzYsgg=='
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


def _wait_and_verify(port):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        if _svc_state(SERVICE_NAME) == "failed":
            return False, "Dienst %s failed" % SERVICE_NAME, {}
        try:
            code, body = _http_get(base + "/drohnen", timeout=5)
            if code == 200:
                boot_ok = True
                break
        except Exception:
            pass
        time.sleep(1.5)
    if not boot_ok:
        return False, "Dashboard-Boot-Timeout auf Port %d" % port, {}
    results = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=20)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/drohnen":
                if "Heim- " + chr(38) + " Nachbar-WLAN" not in body or "WLAN-Sicherheit" not in body:
                    return False, "/drohnen ohne neue Kacheln", results
                if 'id="drWlanBosCard"' in body or 'id="drWlanVerkehrCard"' in body or 'id="drWhBj"' in body:
                    return False, "/drohnen zeigt noch entfernte Kacheln", results
                if "Traceback (most recent call last)" in body:
                    return False, "/drohnen enthaelt Traceback", results
            elif ep in ("/api/drohnen/live", "/api/drohnen/wlan"):
                try:
                    j = json.loads(body)
                except Exception:
                    return False, "%s kein JSON" % ep, results
                if not isinstance(j, dict) or not j.get("ok"):
                    return False, "%s ohne ok" % ep, results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    alfa_st = _svc_state(ALFA_SERVICE)
    if alfa_st != "active":
        return False, "Dienst %s ist %s" % (ALFA_SERVICE, alfa_st), results
    return True, "OK", results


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

        ok, msg, results = _wait_and_verify(port)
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
