#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonde-wlan-cleanup-v1.py
Entfernt das leere WLAN-Signal-Verlaufsdiagramm aus der T-Beam-Kachel auf /sonde (sonde-wlan-cleanup-v1):
- sonde_page.py: Container spRssiSvg entfernt, Ueberschrift "Verlauf Akku / WLAN" wird "Verlauf Akku",
  JS-Aktualisierung des entfernten Diagramms bereinigt, Akku-Diagramm auf voller Breite.
- WLAN-RSSI-Anzeige oben, Akku-Diagramm mit 24 h / 7 d und alle APIs bleiben unveraendert.
- wetter_mos.py und dashboard.py bleiben unangetastet.
- Fremdanker-Pruefung (rc 2), Backup, py_compile, Dienstneustart, Healthcheck (Port aus config.py),
  Journal-Check (tb=0), automatischer Rollback, 100 % idempotent, 0 literale HTML-Entities.
"""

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

PATCH_ID = "sonde-wlan-cleanup-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

BASE_SP_SHA = "791766c572d90b61812c7b9b0e40e97c1e5a9e25693c85432ddf8b5abf31d5e5"
NEW_SP_SHA = "9dd32ef2c7b73465cef82c043ef0f9a16ea2ce175ec70f6ec7228208a7544df6"

SP_REPLACES = (('            \'<span style="font-size:.86rem">Verlauf Akku / WLAN</span>\'\n', '            \'<span style="font-size:.86rem">Verlauf Akku</span>\'\n'), ('            \'<div id="spBattSvg">%s</div>\'\n            \'<div id="spRssiSvg">%s</div>\'\n', '            \'<div id="spBattSvg">%s</div>\'\n'), ('                tb["batt_svg_24h"], tb["rssi_svg_24h"], tb_open,\n', '                tb["batt_svg_24h"], tb_open,\n'), ('        var eb=document.getElementById("spBattSvg"),er=document.getElementById("spRssiSvg");\n        if(eb&&d.batt_svg)eb.innerHTML=d.batt_svg;\n        if(er&&d.rssi_svg)er.innerHTML=d.rssi_svg;\n', '        var eb=document.getElementById("spBattSvg");\n        if(eb&&d.batt_svg)eb.innerHTML=d.batt_svg;\n'), ('          var eb=document.getElementById("spBattSvg"),ew=document.getElementById("spRssiSvg");\n          if(eb&&d.tbeam.batt_svg_24h)eb.innerHTML=d.tbeam.batt_svg_24h;\n          if(ew&&d.tbeam.rssi_svg_24h)ew.innerHTML=d.tbeam.rssi_svg_24h;\n', '          var eb=document.getElementById("spBattSvg");\n          if(eb&&d.tbeam.batt_svg_24h)eb.innerHTML=d.tbeam.batt_svg_24h;\n'), ('@media(min-width:960px){.sp-svg-stack{grid-template-columns:1fr 1fr}}\n', ''))

ENDPOINTS = ["/", "/sonde", "/wetter", "/api/sonde/full", "/api/sonde/tbeam_history"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _patch_sp(cur_bytes):
    text = cur_bytes.decode("utf-8")
    for idx, (old, new) in enumerate(SP_REPLACES, 1):
        cnt = text.count(old)
        if cnt != 1:
            raise ValueError("sonde_page.py Anker %d nicht eindeutig (count=%d)" % (idx, cnt))
        text = text.replace(old, new, 1)
    out = text.encode("utf-8")
    if _sha(out) != NEW_SP_SHA:
        raise ValueError("sonde_page.py Ziel-Hash weicht ab: %s" % _sha(out)[:16])
    return out


def plan_sp(sp_cur):
    """Prueft sonde_page.py vor jeder Aenderung. Gibt neue Bytes oder None (bereits aktuell) zurueck, sonst ValueError (rc 2)."""
    sp_sha = _sha(sp_cur)
    if sp_sha == NEW_SP_SHA:
        return None
    if sp_sha == BASE_SP_SHA:
        return _patch_sp(sp_cur)
    raise ValueError("sonde_page.py entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
        sp_sha[:16], BASE_SP_SHA[:16], NEW_SP_SHA[:16]))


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


def _journal_tracebacks(service, since_ts):
    return sum(1 for ln in _journal_lines(service, since_ts) if "Traceback (most recent call last)" in ln)


def _journal_tail(service, since_ts, lines=10):
    raw = _journal_lines(service, since_ts)
    cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
    return chr(10).join(cleaned[-lines:])


def _wait_and_verify(port):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            if (st_r.stdout or "").strip() in ("failed",):
                return False, "Dienst %s failed" % SERVICE_NAME, {}
        except Exception:
            pass
        try:
            code, body = _http_get(base + "/sonde", timeout=5)
            if code == 200 and 'id="sbLoading"' not in body:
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
            code, body = _http_get(base + ep, timeout=15)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/sonde":
                if 'id="spBattSvg"' not in body or "Verlauf Akku" not in body:
                    return False, "/sonde ohne Akku-Verlauf", results
                if "spRssiSvg" in body or "Verlauf Akku / WLAN" in body:
                    return False, "/sonde zeigt noch das WLAN-Diagramm", results
            if ep == "/api/sonde/full":
                try:
                    j = json.loads(body)
                except Exception:
                    return False, "/api/sonde/full kein JSON", results
                if not isinstance(j, dict) or not j.get("ok") or "active_sondes" not in j:
                    return False, "/api/sonde/full ohne active_sondes", results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    return True, "OK", results


def _rollback(backup_dir, targets):
    for name, path in targets:
        try:
            bpath = os.path.join(backup_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=False)
        except Exception:
            pass




def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        sp_path = os.path.join(app_dir, "sonde_page.py")
        if not os.path.isfile(sp_path):
            print("FEHLER: Datei fehlt: %s" % sp_path, file=sys.stderr)
            return 2

        try:
            sp_cur = open(sp_path, "rb").read()
            sp_new = plan_sp(sp_cur)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        if sp_new is None:
            print("OK %s: port=%d, changes=sonde_page:0 (bereits aktuell)" % (PATCH_ID, port))
            return 0

        try:
            with tempfile.TemporaryDirectory(prefix="swc-chk-") as td:
                tp = os.path.join(td, "sonde_page.py")
                open(tp, "wb").write(sp_new)
                r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True)
                if r.returncode != 0:
                    print("ABBRUCH (py_compile sonde_page.py): %s" % r.stderr.strip(), file=sys.stderr)
                    return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        shutil.copy2(sp_path, os.path.join(backup_dir, "sonde_page.py"))
        targets = [("sonde_page.py", sp_path)]

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            _atomic_write(sp_path, sp_new, mode=0o644, uid=uid, gid=gid)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1

        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=sonde_page:1, backup=%s" % (PATCH_ID, port, backup_dir))
            return 0

        try:
            rr = subprocess.run(["systemctl", "restart", SERVICE_NAME], capture_output=True, text=True, timeout=45)
            if rr.returncode != 0:
                print("FEHLER systemctl restart: %s" % (rr.stderr or rr.stdout).strip(), file=sys.stderr)
                tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                if tail:
                    print(tail, file=sys.stderr)
                _rollback(backup_dir, targets)
                return 1
        except Exception as exc:
            print("FEHLER systemctl restart: %s" % exc, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1

        ok, msg, results = _wait_and_verify(port)
        tb = _journal_tracebacks(SERVICE_NAME, since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1

        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            svc_st = (st_r.stdout or "").strip() or "unknown"
        except Exception:
            svc_st = "unknown"
        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=sonde_page:1, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, svc_st, http_txt, tb, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
