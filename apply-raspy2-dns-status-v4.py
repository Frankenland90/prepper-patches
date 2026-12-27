#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-dns-status-v4.py  (Marker raspy2-dns-status-v4)

Aktualisiert auf BND-Raspy2 (192.168.178.3) NUR den read-only JSON-Dienst
bnd-dns-status (/usr/local/bin/bnd-dns-status.py) fuer die Kachel
"DNS & UNBOUND" auf /pi von BND-Prepper.
v4 liefert Antwortzeit (recursion.time.avg), Vorab-Aktualisiert (prefetch),
Notfall-Puffer (num.expired), RAM und Log-Schutz (/var/log). Diese Werte
liefert Unbound auch ohne extended-statistics.

KEIN Eingriff in Unbound: /etc/unbound/unbound.conf.d/pi-hole.conf wird nicht
gelesen oder geaendert, kein unbound-checkconf, kein Neustart von unbound.
Akzeptierte Ausgangsstaende: df9e5a7c777fe23a (v2) oder v3. Idempotent auf v4.
Backup unter /var/backups/bnd-dns-status-v4-<zeit>, py_compile, Neustart nur
von bnd-dns-status.service, Healthcheck 127.0.0.1:8765, Rollback bei Fehler.

Aufruf: sudo python3 apply-raspy2-dns-status-v4.py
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

PATCH_ID = "raspy2-dns-status-v4"
SCRIPT_PATH = os.environ.get("BND_DNS_SCRIPT", "/usr/local/bin/bnd-dns-status.py")
BACKUP_ROOT = os.environ.get("BND_DNS_BACKUP_ROOT", "/var/backups")
SERVICE = "bnd-dns-status"
SKIP_SYSTEMD = os.environ.get("BND_DNS_SKIP_SYSTEMD", "0") == "1"
try:
    PORT = int(os.environ.get("BND_DNS_PORT", "8765"))
except Exception:
    PORT = 8765

BASE_SHA16 = ("df9e5a7c777fe23a", "5135ed09c7310ae4")

SCRIPT_BLOB = (
    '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'
    '6fBPYN0Prc4/AU4/V3I='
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
    return ("recursion_time_ms=%s, prefetch=%s, expired=%s, ram_pct=%s, log2ram_pct=%s" % (
        info.get("recursion_time_ms"), info.get("prefetch"), info.get("expired"),
        info.get("ram_pct"), info.get("log2ram_pct")))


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
            if cur16 not in BASE_SHA16 and b"raspy2-dns-status-v3" not in cur:
                print("ABBRUCH (Fremdstand): bnd-dns-status.py sha16=%s, erwartet %s oder v3 (nichts geaendert)" % (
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
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-dns-status-v4-%s" % ts_str)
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
