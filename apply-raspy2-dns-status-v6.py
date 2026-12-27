#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-dns-status-v6.py  (Marker raspy2-dns-status-v6)

Aktualisiert auf BND-Raspy2 (192.168.178.3) NUR den read-only JSON-Dienst
bnd-dns-status (/usr/local/bin/bnd-dns-status.py) fuer die Kachel
"DNS & UNBOUND" auf /pi von BND-Prepper.
v4 liefert Antwortzeit (recursion.time.avg), Vorab-Aktualisiert (prefetch),
Notfall-Puffer (num.expired), RAM und Log-Schutz (/var/log). Diese Werte
liefert Unbound auch ohne extended-statistics.

KEIN Eingriff in Unbound: /etc/unbound/unbound.conf.d/pi-hole.conf wird nicht
gelesen oder geaendert, kein unbound-checkconf, kein Neustart von unbound.
Akzeptierte Ausgangsstaende: 0841f00f772d8528 (v5), 98009a098499db06 (v4) oder df9e5a7c777fe23a. Idempotent auf v6.
v6 korrigiert pihole.uptime_sec: systemctl show ohne --value, key=value-Auswertung,
ActiveEnterTimestampMonotonic gegen time.monotonic(), Plausibilitaet gegen /proc/uptime,
Fallback /proc/MainPID/stat. Unplausible Werte werden nicht ausgegeben.
Backup unter /var/backups/bnd-dns-status-v6-<zeit>, py_compile, Neustart nur
von bnd-dns-status.service, Healthcheck 127.0.0.1:8765, Rollback bei Fehler.

Aufruf: sudo python3 apply-raspy2-dns-status-v6.py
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

PATCH_ID = "raspy2-dns-status-v6"
SCRIPT_PATH = os.environ.get("BND_DNS_SCRIPT", "/usr/local/bin/bnd-dns-status.py")
BACKUP_ROOT = os.environ.get("BND_DNS_BACKUP_ROOT", "/var/backups")
SERVICE = "bnd-dns-status"
SKIP_SYSTEMD = os.environ.get("BND_DNS_SKIP_SYSTEMD", "0") == "1"
try:
    PORT = int(os.environ.get("BND_DNS_PORT", "8765"))
except Exception:
    PORT = 8765

BASE_SHA16 = ("0841f00f772d8528", "98009a098499db06", "df9e5a7c777fe23a")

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
            if cur16 not in BASE_SHA16:
                print("ABBRUCH (Fremdstand): bnd-dns-status.py sha16=%s, erwartet v5 %s, v4 oder Basis (nichts geaendert)" % (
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
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-dns-status-v6-%s" % ts_str)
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
