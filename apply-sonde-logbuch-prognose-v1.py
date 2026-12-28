#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''apply-sonde-logbuch-prognose-v1.py
sonde-logbuch-prognose-v1 (BND-Prepper), gemeinsamer Patch:
- sonde_page.py: Horizont-Fusszeile (Option B) "Flachster Winkel ab Kaeswasser - Wert unten = tiefste Hoehe (180 Tage)",
  Sonden-Logbuch auf die letzten 5 begrenzt (Ueberschrift "Sonden-Logbuch (letzte 5)"), genau eine Prognose-Zeile
  je Logbuch-Eintrag (aus sonden_log derselben lagezentrum.db, Fallback RAM von wetter_mos).
- wetter_mos.py: sonden_log bekommt idempotent wetter_punkte und wetter_bereiche; prognose() speichert je genutzter
  Sonde Punktzahl (nur steigend) und Bereiche (Schnee, Inversion, Wind; gemergt).
- 180-Tage-Daten (sonde_log, sonde_profile) bleiben unberuehrt. dashboard.py, lage_pages.py, zusatzinfo.py unveraendert.
- Ausgangsstaende: sonde_page.py 7f8930c702f20c5c oder f1d52473ace230a8, wetter_mos.py da3f875fd199c764.
- Fremdstand wird abgelehnt (rc 2), Backup, py_compile, Neustart prepper-dashboard,
  90-s-Healthcheck (/, /sonde, /api/sonde/full, /wetter, tb=0), automatischer Rollback, idempotent.
Aufruf: sudo python3 apply-sonde-logbuch-prognose-v1.py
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

sys.dont_write_bytecode = True

PATCH_ID = "sonde-logbuch-prognose-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

# name -> (akzeptierte Basis-Hashes, Ziel-Hash)
FILES = {
    "sonde_page.py": ((
        "7f8930c702f20c5c2ca6e6cdc072e30ce971b8c560f474332511f5160839882c",
        "f1d52473ace230a8c4e010b27ec68146a9d0d37b936f45ae2b651bc5b366a24b",
    ), "beffbad14cca73ec95dbafb6110b9e6f04bad080b4fe5c6e637dc5377353cb28"),
    "wetter_mos.py": ((
        "da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90",
    ), "62881e1e5c446b3b9145ec07db4f43ae75d900d07a5f7c4fdcaabeb49346a289"),
}
ORDER = ["sonde_page.py", "wetter_mos.py"]

NEW_FOOTER = "Flachster Winkel ab K\u00e4swasser \u00b7 Wert unten = tiefste H\u00f6he (180 Tage)"

ENDPOINTS = ["/", "/sonde", "/api/sonde/full", "/wetter"]

BLOBS = {
    "sonde_page.py": (
        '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'
    ),
    "wetter_mos.py": (
        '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'
        'mGXxqUAN4toF+WTpfwBem6WM'
    ),
}


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _target_bytes(name):
    data = zlib.decompress(base64.b64decode("".join(BLOBS[name])))
    if _sha(data) != FILES[name][1]:
        raise ValueError("%s eingebetteter Zielstand beschaedigt (sha16=%s)" % (name, _sha(data)[:16]))
    return data


def plan(app_dir):
    """Prueft alle Dateien vor jeder Aenderung. Rueckgabe: dict name -> neuer Inhalt (nur zu aendernde)."""
    todo = {}
    for name in ORDER:
        bases, new_sha = FILES[name]
        path = os.path.join(app_dir, name)
        if not os.path.isfile(path):
            raise ValueError("Datei fehlt: %s" % name)
        cur_sha = _sha(_read(path))
        if cur_sha == new_sha:
            continue
        if cur_sha not in bases:
            raise ValueError("%s entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
                name, cur_sha[:16], " oder ".join(b[:16] for b in bases), new_sha[:16]))
        todo[name] = _target_bytes(name)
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
    if "Traceback (most recent call last)" in sbody or "Traceback (most recent call last)" in bodies.get("/wetter", ""):
        return False, "Seite enthaelt Traceback", results, False
    if _is_boot_hint(sbody):
        return False, "/sonde zeigt noch den sysBoot-Ladehinweis", results, True
    if 'id="spRadarMode"' not in sbody or 'id="spRadHor"' not in sbody or 'id="spRadDist"' not in sbody:
        return False, "/sonde ohne Umschalter Distanz/Horizont", results, True
    if 'sp-horizont-pano' not in sbody or 'id="spHorizontInit"' not in sbody:
        return False, "/sonde ohne Horizont-Panorama", results, True
    if "H" + chr(246) + "he (Min / Max)" not in sbody or 'id="spLogWrap"' not in sbody:
        return False, "/sonde ohne Sonden-Logbuch", results, True
    if "Sonden-Logbuch (letzte 5)" not in sbody:
        return False, "/sonde ohne Sonden-Logbuch (letzte 5)", results, True
    if NEW_FOOTER not in sbody:
        return False, "/sonde ohne neue Horizont-Fusszeile", results, True
    try:
        j = json.loads(bodies.get("/api/sonde/full", ""))
    except Exception:
        return False, "/api/sonde/full kein JSON", results, True
    if not isinstance(j, dict) or not j.get("ok"):
        return False, "/api/sonde/full ohne ok", results, True
    hz = j.get("horizont")
    if not isinstance(hz, dict) or not isinstance(hz.get("sektoren"), list) or len(hz.get("sektoren")) != 8:
        return False, "/api/sonde/full ohne horizont (8 Sektoren)", results, True
    if NEW_FOOTER not in str(hz.get("svg") or ""):
        return False, "/api/sonde/full ohne neue Horizont-Fusszeile", results, True
    lb = j.get("logbook")
    if not isinstance(lb, list):
        return False, "/api/sonde/full ohne logbook", results, True
    if len(lb) > 5:
        return False, "/api/sonde/full logbook mit mehr als 5 Eintraegen", results, True
    for e in lb:
        if not isinstance(e, dict) or "min_alt_m" not in e:
            return False, "/api/sonde/full Logbuch ohne min_alt_m", results, True
        if "wetter_prognose_txt" not in e or "wetter_genutzt" not in e:
            return False, "/api/sonde/full Logbuch ohne Prognose-Zeile", results, True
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



def _rollback(backup_dir, names, app_dir):
    for name in names:
        try:
            bpath = os.path.join(backup_dir, name)
            path = os.path.join(app_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
                print("Rollback: %s aus %s wiederhergestellt (sha16=%s)" % (name, backup_dir, _sha(_read(path))[:16]), file=sys.stderr)
            else:
                print("Rollback-Warnung: Backup fehlt: %s" % bpath, file=sys.stderr)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=60, check=False)
        except Exception:
            pass


def _compile_ok(name, data):
    try:
        with tempfile.TemporaryDirectory(prefix="sp-chk-") as td:
            tp = os.path.join(td, name)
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
            todo = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdstand): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        if not todo:
            print("OK %s: port=%d, changes=sonde_page:0,wetter_mos:0 (bereits aktuell, sha16=%s/%s)" % (
                PATCH_ID, port, FILES["sonde_page.py"][1][:16], FILES["wetter_mos.py"][1][:16]))
            return 0

        for name, data in todo.items():
            ok_c, msg_c = _compile_ok(name, data)
            if not ok_c:
                print("ABBRUCH (Syntax-Check %s): %s" % (name, msg_c), file=sys.stderr)
                return 1

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        changed = [n for n in ORDER if n in todo]
        for name in changed:
            src_p = os.path.join(app_dir, name)
            shutil.copy2(src_p, os.path.join(backup_dir, name))
            if _sha(_read(os.path.join(backup_dir, name))) != _sha(_read(src_p)):
                print("ABBRUCH: Backup %s nicht bitgleich, nichts geaendert" % name, file=sys.stderr)
                return 1

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            for name in changed:
                path = os.path.join(app_dir, name)
                mode = os.stat(path).st_mode & 0o777
                _atomic_write(path, todo[name], mode=mode, uid=uid, gid=gid)
                if _sha(_read(path)) != FILES[name][1]:
                    raise RuntimeError("%s hat nach dem Schreiben nicht den Ziel-Hash" % name)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1

        changes = ",".join("%s:%d" % (n.split(".")[0], 1 if n in todo else 0) for n in ORDER)
        sha_txt = "sha16=%s/%s" % (FILES["sonde_page.py"][1][:16], FILES["wetter_mos.py"][1][:16])
        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=%s, %s, backup=%s" % (PATCH_ID, port, changes, sha_txt, backup_dir))
            return 0

        try:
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
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=%s, %s, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, _svc_state(SERVICE_NAME),
            http_txt, tb, changes, sha_txt, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
