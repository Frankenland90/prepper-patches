#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-clone-v1.py  (Marker raspy2-clone-v1)

Schritt 2 des Notfall-Klon-Systems auf BND-Raspy2 (192.168.178.3):
- EEPROM BOOT_ORDER=0xf41 pruefen und falls noetig setzen (alle anderen Zeilen bleiben,
  KEIN Reboot).
- /usr/local/bin/bnd-clone-job.sh: rsync-Klon interne SD (mmcblk0) -> USB-SD (/dev/sda),
  log2ram write vorher, eigene PARTUUIDs, Sperre bei Notfall-Boot von USB-SD,
  Live-Status nur im RAM (/run/bnd_clone_status.json).
- bnd-clone-weekly.service + bnd-clone-weekly.timer (Sonntag 03:30).
- bnd-dns-status.py v7: GET /clone/status, POST /clone/start (IP-Whitelist + Token),
  kompaktes Objekt "clone" in /status.json. Token /etc/bnd-dns-status/clone.token (0600),
  wird nie ausgegeben.
Akzeptierte Ausgangsstaende von bnd-dns-status.py: v6 35ea2feaa2557a9b, v5 0841f00f772d8528,
v4 98009a098499db06, Basis df9e5a7c777fe23a. Idempotent auf v7.
KEIN Eingriff in Unbound oder Pi-hole. Nur bnd-dns-status.service wird neu gestartet.
Backup unter /var/backups/bnd-clone-v1-<zeit>, Rollback bei Fehler.

Aufruf: sudo python3 apply-raspy2-clone-v1.py
"""
import base64
import datetime
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

PATCH_ID = "raspy2-clone-v1"
VERSION_NEW = "raspy2-dns-status-v7"
SCRIPT_PATH = os.environ.get("BND_DNS_SCRIPT", "/usr/local/bin/bnd-dns-status.py")
JOB_PATH = os.environ.get("BND_CLONE_JOB", "/usr/local/bin/bnd-clone-job.sh")
UNIT_DIR = os.environ.get("BND_CLONE_UNIT_DIR", "/etc/systemd/system")
TOKEN_PATH = os.environ.get("BND_CLONE_TOKEN_FILE", "/etc/bnd-dns-status/clone.token")
BACKUP_ROOT = os.environ.get("BND_DNS_BACKUP_ROOT", "/var/backups")
EEPROM_CMD = os.environ.get("BND_CLONE_EEPROM_CMD", "rpi-eeprom-config")
SKIP_EEPROM = os.environ.get("BND_CLONE_SKIP_EEPROM", "0") == "1"
SERVICE = "bnd-dns-status"
TIMER = "bnd-clone-weekly.timer"
SKIP_SYSTEMD = os.environ.get("BND_DNS_SKIP_SYSTEMD", "0") == "1"
try:
    PORT = int(os.environ.get("BND_DNS_PORT", "8765"))
except Exception:
    PORT = 8765

BASE_SHA16 = ("35ea2feaa2557a9b", "0841f00f772d8528", "98009a098499db06", "df9e5a7c777fe23a")
REQUIRED = ("ok", "host", "ts", "unbound", "pihole", "gravity", "system", "sparkline",
            "total_cache_hit_pct", "unbound_prefetch")

WEEKLY_SERVICE = """[Unit]
Description=BND Notfall-Klon interne SD auf USB-SD (woechentlich)
After=local-fs.target
ConditionPathExists=/usr/local/bin/bnd-clone-job.sh

[Service]
Type=oneshot
ExecStart=/usr/local/bin/bnd-clone-job.sh --foreground --trigger=weekly
TimeoutStartSec=6h
"""

WEEKLY_TIMER = """[Unit]
Description=BND Notfall-Klon interne SD auf USB-SD, woechentlich Sonntag 03:30

[Timer]
OnCalendar=Sun *-*-* 03:30:00
Persistent=true
RandomizedDelaySec=120
Unit=bnd-clone-weekly.service

[Install]
WantedBy=timers.target
"""

SCRIPT_BLOB = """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
MQofG9il1uQYgMvcHa/1Xx71uPk="""
JOB_BLOB = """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
RGo="""


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _blob(s):
    return zlib.decompress(base64.b64decode("".join(s.split())))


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


def _run(cmd, timeout=60, stdin_text=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL if stdin_text is None else None, input=stdin_text)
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


def _svc_state(name=SERVICE):
    r = _run(["systemctl", "is-active", name], timeout=5)
    try:
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _enabled(name):
    r = _run(["systemctl", "is-enabled", name], timeout=5)
    try:
        return (r.stdout or "").strip() == "enabled"
    except Exception:
        return False


def _http_get(url, timeout=5):
    req = urllib.request.Request(url, headers={"User-Agent": "bnd-clone-apply/1"})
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
                cl = data.get("clone")
                if missing:
                    last = "Pflichtfelder fehlen: %s" % ",".join(missing)
                elif data.get("version") != VERSION_NEW:
                    last = "Version %s statt %s" % (data.get("version"), VERSION_NEW)
                elif not isinstance(cl, dict) or "boot_source" not in cl or "state" not in cl:
                    last = "clone-Objekt fehlt in /status.json"
                elif "uptime_sec" not in (data.get("pihole") or {}):
                    last = "pihole.uptime_sec fehlt"
                else:
                    hcode, _hb = _http_get("http://127.0.0.1:%d/health" % PORT)
                    ccode, cbody = _http_get("http://127.0.0.1:%d/clone/status" % PORT)
                    if hcode != 200:
                        last = "HTTP %s auf /health" % hcode
                    elif ccode != 200:
                        last = "HTTP %s auf /clone/status" % ccode
                    else:
                        cj = json.loads(cbody.decode("utf-8"))
                        ub = data.get("unbound") or {}
                        info = {
                            "unbound": ub.get("state"),
                            "pihole": (data.get("pihole") or {}).get("state"),
                            "pihole_uptime_sec": (data.get("pihole") or {}).get("uptime_sec"),
                            "boot_source": cj.get("boot_source"),
                            "usb_present": cj.get("usb_present"),
                            "usb_size_gb": cj.get("usb_size_gb"),
                            "clone_state": cj.get("state"),
                            "last_clone": cj.get("last_clone"),
                        }
                        return True, "OK", info
        except Exception as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
        if time.time() >= deadline:
            return False, last, info
        time.sleep(2.0)


# ---------------------------------------------------------------- EEPROM
def _boot_order(text):
    val = None
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip().upper() == "BOOT_ORDER":
            val = v.strip().lower()
    return val


def _eeprom_pending_order():
    cands = [os.environ["BND_CLONE_EEPROM_PENDING"]] if os.environ.get("BND_CLONE_EEPROM_PENDING") else ["/boot/firmware/pieeprom.upd", "/boot/pieeprom.upd"]
    for p in cands:
        if os.path.isfile(p):
            r = _run([EEPROM_CMD, p], timeout=30)
            if r is not None and r.returncode == 0:
                return _boot_order(r.stdout)
    return None


def eeprom_step(backup_dir, state):
    """Rueckgabe Status-Text. Wirft bei Fehler."""
    if SKIP_EEPROM:
        return "uebersprungen"
    if shutil.which(EEPROM_CMD) is None and not os.path.exists(EEPROM_CMD):
        return "nicht_verfuegbar"
    r = _run([EEPROM_CMD], timeout=30)
    if r is None or r.returncode != 0:
        raise RuntimeError("rpi-eeprom-config nicht lesbar: %s" % ((r.stderr if r else "") or "").strip()[:160])
    cur = r.stdout or ""
    with open(os.path.join(backup_dir, "eeprom-config.txt"), "w", encoding="utf-8") as fh:
        fh.write(cur)
    if _boot_order(cur) == "0xf41":
        return "0xf41(ok)"
    if _eeprom_pending_order() == "0xf41":
        return "0xf41(gesetzt,reboot_noetig)"
    lines = cur.splitlines()
    out = []
    replaced = False
    for ln in lines:
        s = ln.strip()
        if not s.startswith("#") and "=" in s and s.split("=", 1)[0].strip().upper() == "BOOT_ORDER":
            if not replaced:
                out.append("BOOT_ORDER=0xf41")
                replaced = True
            continue
        out.append(ln)
    if not replaced:
        out.append("BOOT_ORDER=0xf41")
    new = "\n".join(out) + "\n"
    fd, tmp = tempfile.mkstemp(prefix="bnd-eeprom-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new)
        r = _run([EEPROM_CMD, "--apply", tmp], timeout=120)
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass
    if r is None or r.returncode != 0:
        raise RuntimeError("rpi-eeprom-config --apply fehlgeschlagen: %s" % ((r.stderr if r else "") or "").strip()[:160])
    state["eeprom_changed"] = True
    pend = _eeprom_pending_order()
    if pend is not None and pend != "0xf41":
        raise RuntimeError("EEPROM-Update vorgemerkt, aber BOOT_ORDER=%s" % pend)
    return "0xf41(gesetzt,reboot_noetig)"


# ---------------------------------------------------------------- Rollback
def _rollback(backup_dir, manifest):
    try:
        for name, path in (("bnd-dns-status.py", SCRIPT_PATH), ("bnd-clone-job.sh", JOB_PATH),
                           ("bnd-clone-weekly.service", os.path.join(UNIT_DIR, "bnd-clone-weekly.service")),
                           ("bnd-clone-weekly.timer", os.path.join(UNIT_DIR, "bnd-clone-weekly.timer")),
                           ("clone.token", TOKEN_PATH)):
            b = os.path.join(backup_dir, name)
            if manifest.get(name):
                if os.path.isfile(b):
                    shutil.copy2(b, path)
            elif manifest.get("created_" + name) and os.path.exists(path):
                os.unlink(path)
        if not SKIP_SYSTEMD:
            if manifest.get("created_bnd-clone-weekly.timer") and not manifest.get("bnd-clone-weekly.timer"):
                _run(["systemctl", "disable", "--now", TIMER], timeout=30)
            _run(["systemctl", "daemon-reload"], timeout=30)
            _run(["systemctl", "restart", SERVICE], timeout=60)
        if manifest.get("eeprom_changed"):
            print("Hinweis: EEPROM-Update bleibt vorgemerkt (wird erst beim naechsten Neustart aktiv).", file=sys.stderr)
        print("Rollback ausgefuehrt (Backup %s)" % backup_dir, file=sys.stderr)
    except Exception as exc:
        print("Rollback-Warnung: %s" % exc, file=sys.stderr)


def _ensure_token():
    cur = _read(TOKEN_PATH)
    if cur is not None and re.fullmatch(rb"[0-9a-f]{64}\s*", cur):
        try:
            os.chmod(TOKEN_PATH, 0o600)
            os.chown(TOKEN_PATH, 0, 0)
        except Exception:
            pass
        return False
    d = os.path.dirname(TOKEN_PATH)
    os.makedirs(d, exist_ok=True)
    try:
        os.chmod(d, 0o755)
    except Exception:
        pass
    _atomic_write(TOKEN_PATH, (secrets.token_hex(32) + "\n").encode("ascii"), 0o600)
    return True


def main():
    manifest = {}
    backup_dir = None
    try:
        if os.geteuid() != 0 and not os.environ.get("BND_DNS_ALLOW_NONROOT"):
            print("FEHLER: bitte mit sudo starten", file=sys.stderr)
            return 2
        script = _blob(SCRIPT_BLOB)
        job = _blob(JOB_BLOB)
        try:
            with tempfile.TemporaryDirectory(prefix="bnd-clone-") as td:
                tp = os.path.join(td, "bnd-dns-status.py")
                with open(tp, "wb") as fh:
                    fh.write(script)
                r = _run([sys.executable, "-m", "py_compile", tp])
                if r is None or r.returncode != 0:
                    print("ABBRUCH (py_compile): %s" % (r.stderr.strip() if r else "?"), file=sys.stderr)
                    return 1
                jp = os.path.join(td, "job.py")
                with open(jp, "wb") as fh:
                    fh.write(job)
                r = _run([sys.executable, "-m", "py_compile", jp])
                if r is None or r.returncode != 0:
                    print("ABBRUCH (py_compile Klon-Skript): %s" % (r.stderr.strip() if r else "?"), file=sys.stderr)
                    return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1
        cur = _read(SCRIPT_PATH)
        if cur is None:
            print("ABBRUCH: %s fehlt (nichts geaendert)" % SCRIPT_PATH, file=sys.stderr)
            return 1
        if cur != script and _sha(cur)[:16] not in BASE_SHA16:
            print("ABBRUCH (Fremdstand): bnd-dns-status.py sha16=%s, erwartet v6 %s, v5, v4 oder Basis (nichts geaendert)" % (
                _sha(cur)[:16], BASE_SHA16[0]), file=sys.stderr)
            return 1
        svc_unit = os.path.join(UNIT_DIR, "bnd-clone-weekly.service")
        tmr_unit = os.path.join(UNIT_DIR, "bnd-clone-weekly.timer")
        want = {
            "bnd-dns-status.py": (SCRIPT_PATH, script),
            "bnd-clone-job.sh": (JOB_PATH, job),
            "bnd-clone-weekly.service": (svc_unit, WEEKLY_SERVICE.encode("utf-8")),
            "bnd-clone-weekly.timer": (tmr_unit, WEEKLY_TIMER.encode("utf-8")),
        }
        changes = [n for n, (p, b) in want.items() if _read(p) != b]
        tok = _read(TOKEN_PATH)
        token_ok = tok is not None and re.fullmatch(rb"[0-9a-f]{64}\s*", tok) is not None
        timer_enabled = _enabled(TIMER) if not SKIP_SYSTEMD else True
        was_active = _svc_state() == "active" if not SKIP_SYSTEMD else False

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-clone-v1-%s" % ts_str)
        os.makedirs(backup_dir, exist_ok=True)
        for name, path in (("bnd-dns-status.py", SCRIPT_PATH), ("bnd-clone-job.sh", JOB_PATH),
                           ("bnd-clone-weekly.service", svc_unit), ("bnd-clone-weekly.timer", tmr_unit),
                           ("clone.token", TOKEN_PATH)):
            if os.path.isfile(path):
                shutil.copy2(path, os.path.join(backup_dir, name))
                manifest[name] = True
        with open(os.path.join(backup_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh)

        eeprom_state = {}
        try:
            eeprom = eeprom_step(backup_dir, eeprom_state)
        except Exception as exc:
            print("FEHLER EEPROM (%s) - nichts weiter geaendert" % exc, file=sys.stderr)
            return 1
        manifest["eeprom_changed"] = eeprom_state.get("eeprom_changed", False)

        if not changes and token_ok and timer_enabled:
            if SKIP_SYSTEMD:
                print("OK %s: changes=0 (bereits aktuell), eeprom=%s" % (PATCH_ID, eeprom))
                return 0
            ok, msg, info = _verify(timeout_s=6.0)
            if ok and was_active:
                print("OK %s: changes=0 (bereits aktuell), dienst=%s, eeprom=%s, boot_source=%s, usb_present=%s, "
                      "clone_state=%s, unbound_eingriff=nein" % (PATCH_ID, _svc_state(), eeprom, info.get("boot_source"),
                                                                 info.get("usb_present"), info.get("clone_state")))
                return 0

        since_ts = time.time() - 1.0
        try:
            for name in changes:
                p, b = want[name]
                if not manifest.get(name):
                    manifest["created_" + name] = True
                mode = 0o755 if name in ("bnd-dns-status.py", "bnd-clone-job.sh") else 0o644
                _atomic_write(p, b, mode)
            if _ensure_token():
                if not manifest.get("clone.token"):
                    manifest["created_clone.token"] = True
                changes.append("clone.token")
            r = _run([sys.executable, "-m", "py_compile", SCRIPT_PATH])
            if r is None or r.returncode != 0:
                raise RuntimeError("py_compile der installierten Datei fehlgeschlagen")
            st = os.stat(TOKEN_PATH)
            if (st.st_mode & 0o777) != 0o600:
                raise RuntimeError("Token-Datei hat falsche Rechte")
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, manifest)
            return 1
        if SKIP_SYSTEMD:
            print("OK %s: skip_systemd=1, eeprom=%s, changes=%s, backup=%s" % (
                PATCH_ID, eeprom, ",".join(changes) or "0", backup_dir))
            return 0
        try:
            r = _run(["systemctl", "daemon-reload"], timeout=30)
            if r is None or r.returncode != 0:
                raise RuntimeError("systemctl daemon-reload fehlgeschlagen")
            r = _run(["systemctl", "enable", "--now", TIMER], timeout=30)
            if r is None or r.returncode != 0:
                raise RuntimeError("systemctl enable --now %s fehlgeschlagen" % TIMER)
            timer_state = _svc_state(TIMER)
            r = _run(["systemctl", "restart", SERVICE], timeout=60)
            if r is None or r.returncode != 0:
                raise RuntimeError("systemctl restart %s fehlgeschlagen" % SERVICE)
        except Exception as exc:
            print("FEHLER Start (%s) - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, manifest)
            return 1
        ok, msg, info = _verify()
        stt = _svc_state()
        if not ok or stt != "active":
            print("FEHLER Healthcheck (%s, dienst=%s) - starte Rollback" % (msg, stt), file=sys.stderr)
            tail = _journal_tail(since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, manifest)
            return 1
        print("OK %s: port=%d, dienst=%s:%s, http=/status.json:200,/health:200,/clone/status:200, unbound=%s, pihole=%s, "
              "pihole_uptime_sec=%s, eeprom=%s, boot_source=%s, usb_present=%s, usb_size_gb=%s, clone_state=%s, "
              "timer=%s:%s, token=vorhanden(0600), unbound_eingriff=nein, changes=%s, ziel=%s, job=%s, backup=%s" % (
                  PATCH_ID, PORT, SERVICE, stt, info.get("unbound"), info.get("pihole"), info.get("pihole_uptime_sec"),
                  eeprom, info.get("boot_source"), info.get("usb_present"), info.get("usb_size_gb"),
                  info.get("clone_state"), TIMER, timer_state, ",".join(changes) or "neustart",
                  _sha(script)[:16], _sha(job)[:16], backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        if backup_dir and manifest:
            _rollback(backup_dir, manifest)
        return 1


if __name__ == "__main__":
    sys.exit(main())
