#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-drohnen-bereinigung-v1.py
Bereinigt und repariert die Seite /drohnen (drohnen-bereinigung-v1):
- alfa_scanner.py + alfa_drohnen.py: Standard-EU-Remote-ID FA:0B:BC (ASTM F3411 / OpenDroneID, Vendor-Type 0x0D)
  wird im Beacon-Vendor-IE (und Vendor-Action-Frames) angenommen und vom vorhandenen ASTM-Parser dekodiert.
  50:6F:9A (NAN) und 26:37:12 (DJI) bleiben unveraendert.
- alfa_wlan.py: Jammer-Verdacht deaktiviert (keine neuen jammer_suspect-Eintraege, Zustand bleibt normal).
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

PATCH_ID = "drohnen-bereinigung-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
ALFA_SERVICE = os.environ.get("PREPPER_ALFA_SERVICE", "prepper-alfa")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

# (Datei, Basis-SHA256, Ziel-SHA256)
FILES = [('alfa_scanner.py', '9b9bd3cb729dccbd5cdeb003bdd24ff219f579d154b0dd38fd01b7860ae10391', 'f14a6b62905306d09d0d8a95c9cbd41166764d1fcdc992f47c30562206460c93'), ('alfa_drohnen.py', 'c8ed9596c0da4faa452f260a31b55b884efa987dd9f2595860af064bb7a5e1a8', '3109e7ff37b205f9fea26769892dca3b3ca05b5cf31f3ca1ec26cbede11ce1cd'), ('alfa_wlan.py', 'b7c58a1952143c936b591e44bdbab762f667da11288c59c04b33a6ec312abfcf', '2b73e64833c72e7588496b2ec99e8cc4e7a574fe075efcc43c7bdeb74484d9d2'), ('drohnen_page.py', '3ba95c14f45fe498f4962fcbe2b9794af8522445843a91fc0df6879edf9db203', '7ec42eaac6d92ac6e502f5ebbef25c243bae13f8594a09b5a7f90d31f849a7f4')]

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
        'C1b1/wMNGZYQ'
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
