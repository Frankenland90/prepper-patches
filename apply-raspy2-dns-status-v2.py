#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-dns-status-v2.py  (Marker raspy2-dns-status-v2)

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

Aufruf: sudo python3 apply-raspy2-dns-status-v2.py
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

PATCH_ID = "raspy2-dns-status-v2"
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

REQUIRED = ("ok", "host", "ts", "unbound", "pihole", "gravity", "system", "sparkline",
            "total_cache_hit_pct", "pihole_cache_hit_pct", "pihole_cached_1h", "answered_1h",
            "forwarded_1h", "unbound_prefetch", "unbound_cache_mem_mb", "unbound_cache_entries")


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
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-dns-status-v2-%s" % ts_str)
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
