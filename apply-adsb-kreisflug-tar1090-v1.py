#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""adsb-kreisflug-tar1090-v1: Kreisfluege im gesamten tar1090-Empfangsbereich, nach Entfernung, mit Link."""
import base64
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zlib
from pathlib import Path

PATCH_ID = "adsb-kreisflug-tar1090-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "120"))
BASE_SHA16 = "f1d8c35845ee0f85"
TARGET_SHA16 = "f6636e72816ecc23"
PAYLOAD = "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"


def sha(data):
    try:
        return hashlib.sha256(data).hexdigest()
    except Exception:
        raise


def run(args, timeout=60, check=True):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError("%s fehlgeschlagen (%d): %s" % (" ".join(args), r.returncode, (r.stderr or r.stdout).strip()))
        return r
    except Exception:
        raise


def build(current):
    try:
        ops = json.loads(zlib.decompress(base64.b64decode(PAYLOAD)).decode("utf-8"))
        lines = current.splitlines(keepends=True)
        out = []
        for op in ops:
            try:
                if op[0] == 0:
                    out.extend(lines[op[1]:op[2]])
                elif op[0] == 1:
                    out.append(op[1].encode("utf-8"))
                else:
                    raise ValueError("Unbekannter Patch-Schritt")
            except Exception:
                raise
        data = b"".join(out)
        if sha(data)[:16] != TARGET_SHA16:
            raise ValueError("Ziel-Hash von adsb_erweitert.py stimmt nicht")
        return data
    except Exception:
        raise


def atomic_write(path, data, st):
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".adsb-kreisflug-", dir=str(path.parent))
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, st.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, str(path))
        tmp = None
    except Exception:
        raise
    finally:
        try:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def compile_python(path):
    try:
        with tempfile.TemporaryDirectory(prefix="adsb-kreisflug-pyc-") as td:
            out = os.path.join(td, path.name + "c")
            code = "import py_compile,sys; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)"
            run([sys.executable, "-B", "-c", code, str(path), out], timeout=60)
    except Exception as exc:
        raise RuntimeError("py_compile %s fehlgeschlagen: %s" % (path, exc)) from exc


def port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)\b", line)
                    if m:
                        p = int(m.group(1))
                        if 1 <= p <= 65535:
                            return p
                except Exception:
                    continue
    except Exception:
        pass
    return 5000


def health():
    try:
        deadline = time.monotonic() + WAIT_S
        last = "noch keine Antwort"
        base = "http://127.0.0.1:%d" % port()
        while time.monotonic() < deadline:
            try:
                state = run(["systemctl", "is-active", DASH], timeout=10, check=False).stdout.strip()
                if state != "active":
                    raise RuntimeError("%s: %s" % (DASH, state))
                results = {}
                bodies = {}
                for ep in ("/adsb", "/api/adsb/pro"):
                    try:
                        req = urllib.request.Request(base + ep, headers={"User-Agent": "prepper-patch/3"})
                        with urllib.request.urlopen(req, timeout=30) as resp:
                            bodies[ep] = resp.read()
                            results[ep] = resp.status
                        if results[ep] != 200:
                            raise RuntimeError("%s: HTTP %s" % (ep, results[ep]))
                    except Exception:
                        raise
                page = bodies["/adsb"].decode("utf-8", errors="replace")
                if "Kreisflug / Warteschleife" not in page:
                    raise RuntimeError("/adsb zeigt den Kreisflug-Abschnitt nicht")
                api = json.loads(bodies["/api/adsb/pro"].decode("utf-8"))
                if not isinstance(api, dict) or api.get("ok") is not True:
                    raise RuntimeError("/api/adsb/pro meldet keinen Erfolg")
                return results
            except Exception as exc:
                last = "%s: %s" % (type(exc).__name__, exc)
                time.sleep(1.0 if WAIT_S > 5 else 0.2)
        raise RuntimeError("Gesundheitspruefung fehlgeschlagen: " + last)
    except Exception:
        raise


def rollback(path, original, st, restarted):
    try:
        atomic_write(path, original, st)
        if path.read_bytes() != original:
            raise RuntimeError("zurueckgeschriebene Datei weicht ab")
        if restarted:
            run(["systemctl", "restart", DASH], timeout=90)
        print("ROLLBACK OK: vorherige Datei wiederhergestellt.")
    except Exception as exc:
        print("ROLLBACK FEHLER: %s" % exc, file=sys.stderr)


def main():
    lockfile = None
    try:
        if os.geteuid() != 0 and str(APP_DIR) == "/home/fmg/prepper-dashboard":
            print("ABBRUCH: bitte mit sudo ausfuehren.", file=sys.stderr)
            return 2
        path = APP_DIR / "adsb_erweitert.py"
        try:
            lock_path = os.path.join(tempfile.gettempdir(), PATCH_ID + "-" + sha(str(APP_DIR.resolve()).encode())[:12] + ".lock")
            lockfile = open(lock_path, "w")
            fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if path.is_symlink() or not path.is_file():
                raise ValueError("Datei fehlt oder ist ein symbolischer Link: %s" % path)
            original = path.read_bytes()
            st = path.stat()
            current = sha(original)[:16]
            if current not in (BASE_SHA16, TARGET_SHA16):
                raise ValueError("adsb_erweitert.py: unbekannter Stand %s (erwartet %s oder %s)" % (current, BASE_SHA16, TARGET_SHA16))
            if current == TARGET_SHA16:
                compile_python(path)
                results = health()
                print("OK %s: bereits aktuell, changes=0, prepper-dashboard=active, /adsb=%s, /api/adsb/pro=%s" % (
                    PATCH_ID, results["/adsb"], results["/api/adsb/pro"]))
                print("adsb_erweitert.py sha16=%s" % current)
                return 0
            data = build(original)
            with tempfile.TemporaryDirectory(prefix="adsb-kreisflug-precheck-") as td:
                pre = Path(td) / path.name
                pre.write_bytes(data)
                compile_python(pre)
        except Exception as exc:
            print("ABBRUCH (keine Aenderung): %s" % exc, file=sys.stderr)
            return 2

        try:
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
            backup = BACKUP_ROOT / (PATCH_ID + "-" + stamp)
            try:
                backup.mkdir(mode=0o700, exist_ok=False)
            except FileExistsError:
                backup = BACKUP_ROOT / (PATCH_ID + "-" + stamp + "-" + str(time.time_ns())[-6:])
                backup.mkdir(mode=0o700, exist_ok=False)
            shutil.copy2(str(path), str(backup / path.name))
            if (backup / path.name).read_bytes() != original:
                raise RuntimeError("Sicherung weicht ab")
            if path.read_bytes() != original:
                raise RuntimeError("Datei wurde waehrend der Vorpruefung geaendert")
        except Exception as exc:
            print("ABBRUCH (Sicherung, keine Aenderung): %s" % exc, file=sys.stderr)
            return 2

        restarted = False
        try:
            atomic_write(path, data, st)
            if path.read_bytes() != data:
                raise RuntimeError("Schreibpruefung fehlgeschlagen")
            compile_python(path)
            restarted = True
            run(["systemctl", "restart", DASH], timeout=90)
            results = health()
            print("OK %s: prepper-dashboard=active, /adsb=%s, /api/adsb/pro=%s" % (
                PATCH_ID, results["/adsb"], results["/api/adsb/pro"]))
            print("changes=adsb_erweitert.py")
            print("backup=" + str(backup))
            print("adsb_erweitert.py sha16=%s" % sha(path.read_bytes())[:16])
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(path, original, st, restarted)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    finally:
        try:
            if lockfile is not None:
                lockfile.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
