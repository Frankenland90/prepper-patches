#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-dns-status-v1.py  (Marker raspy2-dns-status-v1)

Installiert auf BND-Raspy2 (192.168.178.3) den read-only JSON-Dienst
bnd-dns-status (Pi-hole + Unbound) fuer die Kachel "DNS & Unbound" auf /pi
von BND-Prepper:
  /usr/local/bin/bnd-dns-status.py
  /etc/systemd/system/bnd-dns-status.service
Vorhandene Dateien werden nach /var/backups/bnd-dns-status-<zeit> gesichert.
Danach Start + enable, Pruefung http://127.0.0.1:8765/status.json (HTTP 200,
gueltiges JSON, Pflichtfelder). Bei Fehler: letzte 10 Journal-Zeilen und
Rollback. Idempotent: zweiter Lauf aendert nichts.
Reine Python-3-Standardbibliothek.

Aufruf: sudo python3 apply-raspy2-dns-status-v1.py
"""
import base64
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

PATCH_ID = "raspy2-dns-status-v1"
SCRIPT_PATH = os.environ.get("BND_DNS_SCRIPT", "/usr/local/bin/bnd-dns-status.py")
UNIT_PATH = os.environ.get("BND_DNS_UNIT", "/etc/systemd/system/bnd-dns-status.service")
BACKUP_ROOT = os.environ.get("BND_DNS_BACKUP_ROOT", "/var/backups")
SERVICE = "bnd-dns-status"
SKIP_SYSTEMD = os.environ.get("BND_DNS_SKIP_SYSTEMD", "0") == "1"
try:
    PORT = int(os.environ.get("BND_DNS_PORT", "8765"))
except Exception:
    PORT = 8765

SCRIPT_BLOB = (
    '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'
)

UNIT_TEXT = '[Unit]\nDescription=BND DNS-Status (Pi-hole + Unbound, read-only JSON fuer BND-Prepper)\nAfter=network.target\nWants=network.target\n\n[Service]\nType=simple\nExecStart=/usr/bin/python3 /usr/local/bin/bnd-dns-status.py\nRestart=always\nRestartSec=5\nMemoryMax=64M\nCPUQuota=15%\nNice=10\nNoNewPrivileges=no\n\n[Install]\nWantedBy=multi-user.target\n'

REQUIRED = ("ok", "host", "ts", "unbound", "pihole", "gravity", "system", "sparkline")


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _script_bytes():
    return zlib.decompress(base64.b64decode("".join(SCRIPT_BLOB.split())))


def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except Exception:
        return None


def _atomic_write(path, data, mode):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        try:
            os.chown(tmp, 0, 0)
        except Exception:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None


def _journal_tail(since_ts, lines=10):
    try:
        r = _run(["journalctl", "-u", SERVICE, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "60"], timeout=10)
        raw = (r.stdout or "").splitlines() if r is not None else []
        cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
        return chr(10).join(cleaned[-lines:])
    except Exception:
        return ""


def _svc_state():
    r = _run(["systemctl", "is-active", SERVICE], timeout=5)
    try:
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _http_get(url, timeout=5):
    req = urllib.request.Request(url, headers={"User-Agent": "bnd-dns-apply/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _verify(timeout_s=40.0):
    deadline = time.time() + timeout_s
    last = "keine Antwort"
    info = {}
    while True:
        try:
            code, body = _http_get("http://127.0.0.1:%d/status.json" % PORT)
            if code != 200:
                last = "HTTP %s auf /status.json" % code
            else:
                data = json.loads(body.decode("utf-8"))
                missing = [k for k in REQUIRED if k not in data]
                if missing:
                    last = "Pflichtfelder fehlen: %s" % ",".join(missing)
                elif not isinstance(data.get("sparkline"), list):
                    last = "sparkline ist keine Liste"
                else:
                    hcode, _hb = _http_get("http://127.0.0.1:%d/health" % PORT)
                    if hcode != 200:
                        last = "HTTP %s auf /health" % hcode
                    else:
                        ub = data.get("unbound") or {}
                        ph = data.get("pihole") or {}
                        info = {
                            "unbound": ub.get("state"),
                            "pihole": ph.get("state"),
                            "cache_hit_pct": ub.get("cache_hit_pct"),
                            "queries_1h": ph.get("queries_1h"),
                            "gravity": (data.get("gravity") or {}).get("count"),
                            "spark": len(data.get("sparkline") or []),
                        }
                        return True, "OK", info
        except Exception as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
        if time.time() >= deadline:
            return False, last, info
        time.sleep(2.0)


def _rollback(backup_dir, existed, was_enabled, was_active):
    try:
        if not SKIP_SYSTEMD:
            _run(["systemctl", "stop", SERVICE], timeout=30)
        for path, name in ((SCRIPT_PATH, "bnd-dns-status.py"), (UNIT_PATH, "bnd-dns-status.service")):
            b = os.path.join(backup_dir, name)
            if existed.get(name) and os.path.isfile(b):
                shutil.copy2(b, path)
            elif not existed.get(name) and os.path.exists(path):
                os.unlink(path)
        if not SKIP_SYSTEMD:
            _run(["systemctl", "daemon-reload"], timeout=30)
            if existed.get("bnd-dns-status.service"):
                if was_enabled:
                    _run(["systemctl", "enable", SERVICE], timeout=30)
                if was_active:
                    _run(["systemctl", "restart", SERVICE], timeout=30)
            else:
                _run(["systemctl", "disable", SERVICE], timeout=30)
    except Exception as exc:
        print("Rollback-Warnung: %s" % exc, file=sys.stderr)


def main():
    try:
        if os.geteuid() != 0 and not os.environ.get("BND_DNS_ALLOW_NONROOT"):
            print("FEHLER: bitte mit sudo starten", file=sys.stderr)
            return 2
        script = _script_bytes()
        unit = UNIT_TEXT.encode("utf-8")
        try:
            with tempfile.TemporaryDirectory(prefix="bnd-dns-") as td:
                tp = os.path.join(td, "bnd-dns-status.py")
                with open(tp, "wb") as fh:
                    fh.write(script)
                r = _run([sys.executable, "-m", "py_compile", tp])
                if r is None or r.returncode != 0:
                    print("ABBRUCH (py_compile): %s" % (r.stderr.strip() if r else "?"), file=sys.stderr)
                    return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1
        cur_script = _read(SCRIPT_PATH)
        cur_unit = _read(UNIT_PATH)
        ch_script = cur_script != script
        ch_unit = cur_unit != unit
        enabled = False
        active = False
        if not SKIP_SYSTEMD:
            r = _run(["systemctl", "is-enabled", SERVICE], timeout=5)
            enabled = bool(r is not None and (r.stdout or "").strip() == "enabled")
            active = _svc_state() == "active"
        if not ch_script and not ch_unit and (SKIP_SYSTEMD or (enabled and active)):
            ok, msg, info = _verify(timeout_s=6.0) if not SKIP_SYSTEMD else (True, "OK", {})
            if ok:
                print("OK %s: changes=script:0,service:0 (bereits aktuell), dienst=%s, port=%d" % (
                    PATCH_ID, _svc_state() if not SKIP_SYSTEMD else "skip", PORT))
                return 0
        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-dns-status-%s" % ts_str)
        os.makedirs(backup_dir, exist_ok=True)
        existed = {"bnd-dns-status.py": cur_script is not None, "bnd-dns-status.service": cur_unit is not None}
        if cur_script is not None:
            shutil.copy2(SCRIPT_PATH, os.path.join(backup_dir, "bnd-dns-status.py"))
        if cur_unit is not None:
            shutil.copy2(UNIT_PATH, os.path.join(backup_dir, "bnd-dns-status.service"))
        since_ts = time.time() - 1.0
        try:
            if ch_script:
                _atomic_write(SCRIPT_PATH, script, 0o755)
            if ch_unit:
                _atomic_write(UNIT_PATH, unit, 0o644)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, existed, enabled, active)
            return 1
        changes = "script:%d,service:%d" % (1 if ch_script else 0, 1 if ch_unit else 0)
        if SKIP_SYSTEMD:
            print("OK %s: skip_systemd=1, changes=%s, backup=%s" % (PATCH_ID, changes, backup_dir))
            return 0
        try:
            _run(["systemctl", "daemon-reload"], timeout=30)
            r = _run(["systemctl", "enable", SERVICE], timeout=30)
            r = _run(["systemctl", "restart", SERVICE], timeout=60)
            if r is None or r.returncode != 0:
                raise RuntimeError("systemctl restart %s fehlgeschlagen" % SERVICE)
        except Exception as exc:
            print("FEHLER Start (%s) - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, existed, enabled, active)
            return 1
        ok, msg, info = _verify()
        state = _svc_state()
        if not ok or state != "active":
            print("FEHLER Healthcheck (%s, dienst=%s) - starte Rollback" % (msg, state), file=sys.stderr)
            tail = _journal_tail(since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, existed, enabled, active)
            return 1
        print("OK %s: port=%d, dienst=%s:%s, http=/status.json:200,/health:200, unbound=%s, pihole=%s, cache_hit_pct=%s, queries_1h=%s, gravity=%s, spark=%s, changes=%s, backup=%s" % (
            PATCH_ID, PORT, SERVICE, state, info.get("unbound"), info.get("pihole"), info.get("cache_hit_pct"),
            info.get("queries_1h"), info.get("gravity"), info.get("spark"), changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
