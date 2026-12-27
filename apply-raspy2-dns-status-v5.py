#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-dns-status-v5.py  (Marker raspy2-dns-status-v5)

Aktualisiert auf BND-Raspy2 (192.168.178.3) NUR den read-only JSON-Dienst
bnd-dns-status (/usr/local/bin/bnd-dns-status.py) fuer die Kachel
"DNS & UNBOUND" auf /pi von BND-Prepper.
v4 liefert Antwortzeit (recursion.time.avg), Vorab-Aktualisiert (prefetch),
Notfall-Puffer (num.expired), RAM und Log-Schutz (/var/log). Diese Werte
liefert Unbound auch ohne extended-statistics.

KEIN Eingriff in Unbound: /etc/unbound/unbound.conf.d/pi-hole.conf wird nicht
gelesen oder geaendert, kein unbound-checkconf, kein Neustart von unbound.
Akzeptierte Ausgangsstaende: 98009a098499db06 (v4) oder df9e5a7c777fe23a. Idempotent auf v5.
v5 ergaenzt pihole.uptime_sec (Laufzeit von pihole-FTL, read-only).
Backup unter /var/backups/bnd-dns-status-v5-<zeit>, py_compile, Neustart nur
von bnd-dns-status.service, Healthcheck 127.0.0.1:8765, Rollback bei Fehler.

Aufruf: sudo python3 apply-raspy2-dns-status-v5.py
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

PATCH_ID = "raspy2-dns-status-v5"
SCRIPT_PATH = os.environ.get("BND_DNS_SCRIPT", "/usr/local/bin/bnd-dns-status.py")
BACKUP_ROOT = os.environ.get("BND_DNS_BACKUP_ROOT", "/var/backups")
SERVICE = "bnd-dns-status"
SKIP_SYSTEMD = os.environ.get("BND_DNS_SKIP_SYSTEMD", "0") == "1"
try:
    PORT = int(os.environ.get("BND_DNS_PORT", "8765"))
except Exception:
    PORT = 8765

BASE_SHA16 = ("df9e5a7c777fe23a", "98009a098499db06", "5135ed09c7310ae4")

SCRIPT_BLOB = (
    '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'
)

REQUIRED = ("ok", "host", "ts", "unbound", "pihole", "gravity", "system", "sparkline",
            "total_cache_hit_pct", "unbound_prefetch")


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
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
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
                ub = data.get("unbound") or {}
                sy = data.get("system") or {}
                if missing:
                    last = "Pflichtfelder fehlen: %s" % ",".join(missing)
                elif data.get("version") != PATCH_ID:
                    last = "Version %s statt %s" % (data.get("version"), PATCH_ID)
                elif "recursion_time_ms" not in ub or "expired" not in ub or "ram_pct" not in sy or "log2ram_pct" not in sy:
                    last = "neue Felder fehlen"
                elif "uptime_sec" not in (data.get("pihole") or {}) and "pihole_uptime_sec" not in data:
                    last = "pihole.uptime_sec fehlt"
                else:
                    hcode, _hb = _http_get("http://127.0.0.1:%d/health" % PORT)
                    if hcode != 200:
                        last = "HTTP %s auf /health" % hcode
                    else:
                        pf = ub.get("prefetch")
                        if pf is None:
                            pf = data.get("unbound_prefetch")
                        info = {
                            "unbound": ub.get("state"),
                            "pihole": (data.get("pihole") or {}).get("state"),
                            "recursion_time_ms": ub.get("recursion_time_ms"),
                            "prefetch": pf,
                            "expired": ub.get("expired"),
                            "ram_pct": sy.get("ram_pct"),
                            "log2ram_pct": sy.get("log2ram_pct"),
                            "pihole_uptime_sec": (data.get("pihole") or {}).get("uptime_sec", data.get("pihole_uptime_sec")),
                        }
                        return True, "OK", info
        except Exception as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
        if time.time() >= deadline:
            return False, last, info
        time.sleep(2.0)


def _rollback(backup_dir, existed, was_active):
    try:
        b = os.path.join(backup_dir, "bnd-dns-status.py")
        if existed and os.path.isfile(b):
            shutil.copy2(b, SCRIPT_PATH)
        elif not existed and os.path.exists(SCRIPT_PATH):
            os.unlink(SCRIPT_PATH)
        if not SKIP_SYSTEMD:
            if existed and was_active:
                _run(["systemctl", "restart", SERVICE], timeout=60)
            elif not existed:
                _run(["systemctl", "stop", SERVICE], timeout=30)
        print("Rollback ausgefuehrt (Backup %s)" % backup_dir, file=sys.stderr)
    except Exception as exc:
        print("Rollback-Warnung: %s" % exc, file=sys.stderr)


def _summary(info):
    return ("recursion_time_ms=%s, prefetch=%s, expired=%s, ram_pct=%s, log2ram_pct=%s, pihole_uptime_sec=%s" % (
        info.get("recursion_time_ms"), info.get("prefetch"), info.get("expired"),
        info.get("ram_pct"), info.get("log2ram_pct"), info.get("pihole_uptime_sec")))


def main():
    try:
        if os.geteuid() != 0 and not os.environ.get("BND_DNS_ALLOW_NONROOT"):
            print("FEHLER: bitte mit sudo starten", file=sys.stderr)
            return 2
        script = _script_bytes()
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
        cur = _read(SCRIPT_PATH)
        if cur is not None and cur != script:
            cur16 = _sha(cur)[:16]
            if cur16 not in BASE_SHA16 and b"raspy2-dns-status-v3" not in cur and b"raspy2-dns-status-v4" not in cur:
                print("ABBRUCH (Fremdstand): bnd-dns-status.py sha16=%s, erwartet v4 %s, Basis oder v3 (nichts geaendert)" % (
                    cur16, BASE_SHA16[0]), file=sys.stderr)
                return 1
        was_active = _svc_state() == "active" if not SKIP_SYSTEMD else False
        if cur == script:
            if SKIP_SYSTEMD:
                print("OK %s: changes=script:0 (bereits aktuell)" % PATCH_ID)
                return 0
            ok, msg, info = _verify(timeout_s=6.0)
            if ok and was_active:
                print("OK %s: changes=script:0 (bereits aktuell), dienst=%s, %s, unbound_eingriff=nein" % (
                    PATCH_ID, _svc_state(), _summary(info)))
                return 0
        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-dns-status-v5-%s" % ts_str)
        os.makedirs(backup_dir, exist_ok=True)
        if cur is not None:
            shutil.copy2(SCRIPT_PATH, os.path.join(backup_dir, "bnd-dns-status.py"))
        since_ts = time.time() - 1.0
        try:
            mode = (os.stat(SCRIPT_PATH).st_mode & 0o777) if os.path.exists(SCRIPT_PATH) else 0o755
            _atomic_write(SCRIPT_PATH, script, mode | 0o111)
            r = _run([sys.executable, "-m", "py_compile", SCRIPT_PATH])
            if r is None or r.returncode != 0:
                raise RuntimeError("py_compile der installierten Datei fehlgeschlagen")
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, cur is not None, was_active)
            return 1
        if SKIP_SYSTEMD:
            print("OK %s: skip_systemd=1, changes=script:1, backup=%s" % (PATCH_ID, backup_dir))
            return 0
        try:
            r = _run(["systemctl", "restart", SERVICE], timeout=60)
            if r is None or r.returncode != 0:
                raise RuntimeError("systemctl restart %s fehlgeschlagen" % SERVICE)
        except Exception as exc:
            print("FEHLER Start (%s) - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, cur is not None, was_active)
            return 1
        ok, msg, info = _verify()
        st = _svc_state()
        if not ok or st != "active":
            print("FEHLER Healthcheck (%s, dienst=%s) - starte Rollback" % (msg, st), file=sys.stderr)
            tail = _journal_tail(since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, cur is not None, was_active)
            return 1
        print("OK %s: port=%d, dienst=%s:%s, http=/status.json:200,/health:200, unbound=%s, pihole=%s, %s, "
              "unbound_eingriff=nein, changes=script:1, ziel=%s, backup=%s" % (
                  PATCH_ID, PORT, SERVICE, st, info.get("unbound"), info.get("pihole"), _summary(info),
                  _sha(script)[:16], backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
