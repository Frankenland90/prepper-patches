#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""alfa-auffaellig-carplay-v1: CarPlay-Fahrzeuge, wiederholte Vorbeifahrten und Filter fuer aktuelle Auffaelligkeiten."""
import base64
import datetime
import fcntl
import hashlib
import json
import lzma
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

PATCH_ID = "alfa-auffaellig-carplay-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
STATUS_PATH = Path(os.environ.get("PREPPER_ALFA_STATUS", "/run/prepper-alfa/status.json"))
ALFA = "prepper-alfa.service"
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "120"))

FILES = {'dashboard.py': ['0ddc50373028e9907efb0957aac8e4cfe5cfc83656fb31a2a58aaab32e97c09f', '8a8275750c5afdeb8bd2d92e9630d8dda53605e62f10a1fee72c203dc6f6294d'], 'alfa_wlan.py': ['ab203e339004477f2e364b33c7dd76d60f796d09c0948b3cda8d3faacf36de11', '4a394eb3cc790bf95136a9235e7a036309ad124a9c83d52ac5651267d8716f25'], 'drohnen_page.py': ['be8c9d2da41b2f8b6ee583b9a440e6180e5af7089624279a81a5cb9e1276148f', 'db86eea1bd21ef674d6b2cb1eec51a56cb9a437c6b0413e60cf8967b1e9e7c24'], 'drohnen_tiles_fetch.py': ['f52c57b3b7c0093311cf04330b1cdce71ab56ceef1331084e4eb86fb338a8a83', '32b07fae0facebd3be33f85d9efb16e327c4b121f87030e89e500d1f9beef10b']}
VARIANTS = {'dashboard.py': [['0ddc50373028e9907efb0957aac8e4cfe5cfc83656fb31a2a58aaab32e97c09f', '8a8275750c5afdeb8bd2d92e9630d8dda53605e62f10a1fee72c203dc6f6294d', 'dashboard.py']], 'alfa_wlan.py': [['ab203e339004477f2e364b33c7dd76d60f796d09c0948b3cda8d3faacf36de11', '4a394eb3cc790bf95136a9235e7a036309ad124a9c83d52ac5651267d8716f25', 'alfa_wlan.py']], 'drohnen_page.py': [['be8c9d2da41b2f8b6ee583b9a440e6180e5af7089624279a81a5cb9e1276148f', 'db86eea1bd21ef674d6b2cb1eec51a56cb9a437c6b0413e60cf8967b1e9e7c24', 'drohnen_page.py']], 'drohnen_tiles_fetch.py': [['f52c57b3b7c0093311cf04330b1cdce71ab56ceef1331084e4eb86fb338a8a83', '32b07fae0facebd3be33f85d9efb16e327c4b121f87030e89e500d1f9beef10b', 'drohnen_tiles_fetch.py'], ['a9c7cfe7cafd6adfa7ae7950d8b9c9756ec496f7a830ed08680c56abd37778c6', '72804d0f0f40494c3f14ecac9aae3ddafa2d5aacad73f4fe70edfdfbe7a557fc', 'drohnen_tiles_fetch.py.bkg']]}
BLOBS = {
 "alfa_wlan.py": [
  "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"
 ],
 "drohnen_page.py": [
  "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",
  "AQCr7rF3scRn+wIAAAAABFla"
 ]
}
FILES = {'alfa_wlan.py': ['4a394eb3cc790bf95136a9235e7a036309ad124a9c83d52ac5651267d8716f25', '4038eb0f9f86061968a98b9debe049485ebfe1e763836209a2fbdf6cb69e776a'], 'drohnen_page.py': ['db86eea1bd21ef674d6b2cb1eec51a56cb9a437c6b0413e60cf8967b1e9e7c24', '3b6b779618b03fb00d1f52b5f6486ccbc35a920385a4fb279a1cc8a7ced7754c']}
VARIANTS = {'alfa_wlan.py': [['4a394eb3cc790bf95136a9235e7a036309ad124a9c83d52ac5651267d8716f25', '4038eb0f9f86061968a98b9debe049485ebfe1e763836209a2fbdf6cb69e776a', 'alfa_wlan.py']], 'drohnen_page.py': [['db86eea1bd21ef674d6b2cb1eec51a56cb9a437c6b0413e60cf8967b1e9e7c24', '3b6b779618b03fb00d1f52b5f6486ccbc35a920385a4fb279a1cc8a7ced7754c', 'drohnen_page.py']]}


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


def delta(key, current):
    try:
        ops = json.loads(lzma.decompress(base64.b64decode("".join(BLOBS[key]))).decode("utf-8"))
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
        return b"".join(out)
    except Exception:
        raise


def plan():
    try:
        changes = {}
        originals = {}
        for name in FILES:
            try:
                p = APP_DIR / name
                if p.is_symlink() or not p.is_file():
                    raise ValueError("Datei fehlt oder ist ein symbolischer Link: %s" % p)
                cur = p.read_bytes()
                originals[str(p)] = cur
                h = sha(cur)
                matched = False
                for base, dest, key in VARIANTS[name]:
                    try:
                        if h == dest:
                            matched = True
                            break
                        if h == base:
                            data = delta(key, cur)
                            if sha(data) != dest:
                                raise ValueError("Ziel-Hash von %s stimmt nicht" % name)
                            changes[str(p)] = data
                            matched = True
                            break
                    except Exception:
                        raise
                if not matched:
                    accepted = ", ".join(v[i][:16] for v in VARIANTS[name] for i in (0, 1))
                    raise ValueError("%s: unbekannter Stand %s (erwartet %s)" % (name, h[:16], accepted))
            except Exception:
                raise

        return changes, originals
    except Exception:
        raise


def atomic_write(path, data, stat_from):
    tmp = None
    try:
        p = Path(path)
        fd, tmp = tempfile.mkstemp(prefix=".drohnen-wlan-", dir=str(p.parent))
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat_from.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(tmp, stat_from.st_uid, stat_from.st_gid)
        os.replace(tmp, path)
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
        with tempfile.TemporaryDirectory(prefix="drohnen-pyc-") as td:
            out = os.path.join(td, os.path.basename(path) + "c")
            code = "import py_compile,sys; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)"
            run([sys.executable, "-B", "-c", code, str(path), out], timeout=60)
    except Exception as exc:
        raise RuntimeError("py_compile %s fehlgeschlagen: %s" % (path, exc)) from exc


def port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)\b", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535:
                        return p
    except Exception:
        pass
    return 5000


def health(started):
    try:
        deadline = time.monotonic() + WAIT_S
        last = "noch keine Antwort"
        base = "http://127.0.0.1:%d" % port()
        while time.monotonic() < deadline:
            try:
                states = {}
                for svc in (ALFA, DASH):
                    try:
                        states[svc] = run(["systemctl", "is-active", svc], timeout=10, check=False).stdout.strip()
                    except Exception:
                        raise
                if any(v != "active" for v in states.values()):
                    raise RuntimeError("Dienste: %s" % states)
                results = {}
                bodies = {}
                for ep in ("/drohnen", "/api/drohnen/wlan"):
                    try:
                        req = urllib.request.Request(base + ep, headers={"User-Agent": "prepper-patch/3"})
                        with urllib.request.urlopen(req, timeout=30) as resp:
                            data = resp.read()
                            results[ep] = resp.status
                            bodies[ep] = data
                        if results[ep] != 200:
                            raise RuntimeError("%s: HTTP %s" % (ep, results[ep]))
                    except Exception:
                        raise
                page = bodies["/drohnen"].decode("utf-8", errors="replace")
                if "var filterStale=" not in page:
                    raise RuntimeError("/drohnen zeigt den neuen Auffaellig-Filter nicht")
                api = json.loads(bodies["/api/drohnen/wlan"].decode("utf-8"))
                if not isinstance(api, dict) or api.get("ok") is not True:
                    raise RuntimeError("/api/drohnen/wlan meldet keinen Erfolg")

                scanner = run(["systemctl", "show", ALFA, "-p", "NRestarts", "-p", "MainPID"], timeout=10, check=False).stdout
                if not STATUS_PATH.is_file():
                    raise RuntimeError("ALFA-Livestatus fehlt")
                status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
                home = ((status.get("wlan") or {}).get("home") or {}) if isinstance(status, dict) else {}
                if STATUS_PATH.stat().st_mtime < started - 2 or "evil_twin_bssids" not in home or not isinstance((status.get("wlan") or {}).get("beweis"), dict):
                    raise RuntimeError("ALFA liefert noch keinen neuen Livestatus")
                if not scanner.strip():
                    raise RuntimeError("ALFA-Prozessstatus nicht lesbar")
                return results
            except Exception as exc:
                last = "%s: %s" % (type(exc).__name__, exc)
                time.sleep(1.0 if WAIT_S > 5 else 0.2)
        raise RuntimeError("Gesundheitspruefung fehlgeschlagen: " + last)
    except Exception:
        raise


def backup_name(path):
    try:
        p = Path(path)
        return p.name
    except Exception:
        raise


def rollback(backup, changed, metadata, stopped):
    errors = []
    try:
        if stopped:
            try:
                run(["systemctl", "stop", ALFA], timeout=90)
            except Exception as exc:
                errors.append("ALFA stoppen: %s" % exc)
        for path in reversed(changed):
            try:
                data = (backup / backup_name(path)).read_bytes()
                st = metadata[path]
                atomic_write(path, data, st)
                if Path(path).read_bytes() != data:
                    raise RuntimeError("zurueckgeschriebene Datei weicht ab")
            except Exception as exc:
                errors.append("%s: %s" % (path, exc))
        if stopped:
            for svc in (ALFA, DASH):
                try:
                    run(["systemctl", "restart", svc], timeout=90)
                except Exception as exc:
                    errors.append("%s neu starten: %s" % (svc, exc))
        if errors:
            print("ROLLBACK UNVOLLSTAENDIG: " + " | ".join(errors), file=sys.stderr)
            return False
        print("ROLLBACK OK: vorherige Dateien wiederhergestellt.")
        return True
    except Exception as exc:
        print("ROLLBACK FEHLER: %s" % exc, file=sys.stderr)
        return False


def main():
    lockfile = None
    try:
        if os.geteuid() != 0 and str(APP_DIR) == "/home/fmg/prepper-dashboard":
            print("ABBRUCH: bitte mit sudo ausfuehren.", file=sys.stderr)
            return 2
        try:
            lock_path = os.path.join(tempfile.gettempdir(), PATCH_ID + "-" + sha(str(APP_DIR.resolve()).encode())[:12] + ".lock")
            lockfile = open(lock_path, "w")
            fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            changes, originals = plan()
        except Exception as exc:
            print("ABBRUCH (keine Aenderung): %s" % exc, file=sys.stderr)
            return 2

        if not changes:
            health(time.time() - 10)
            print("OK %s: bereits aktuell, changes=0, Dienste und HTTP geprüft" % PATCH_ID)
            return 0

        try:
            with tempfile.TemporaryDirectory(prefix="drohnen-precheck-") as td:
                for name in FILES:
                    data = changes.get(str(APP_DIR / name), (APP_DIR / name).read_bytes())
                    if name.endswith(".py"):
                        p = Path(td) / name
                        p.write_bytes(data)
                        compile_python(p)
                    elif name.endswith(".json"):
                        if not isinstance(json.loads(data.decode("utf-8")), dict):
                            raise ValueError("Ungueltige Herstellerdatei")
        except Exception as exc:
            print("ABBRUCH (Vorpruefung, keine Aenderung): %s" % exc, file=sys.stderr)
            return 2

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUP_ROOT / (PATCH_ID + "-" + stamp)
        metadata = {}
        try:
            BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
            backup.mkdir(mode=0o700, exist_ok=False)
        except FileExistsError:
            backup = BACKUP_ROOT / (PATCH_ID + "-" + stamp + "-" + str(time.time_ns())[-6:])
            backup.mkdir(mode=0o700, exist_ok=False)
        try:
            for path in changes:
                p = Path(path)
                metadata[path] = p.stat()
                shutil.copy2(str(p), str(backup / backup_name(path)))
                if (backup / backup_name(path)).read_bytes() != originals[path]:
                    raise RuntimeError("Sicherung weicht ab: " + path)
            (backup / "manifest.json").write_text(json.dumps(
                {path: {"backup": backup_name(path), "sha256": sha(originals[path])} for path in changes},
                indent=2), encoding="utf-8")
            for path in changes:
                if Path(path).read_bytes() != originals[path]:
                    raise RuntimeError("Datei wurde waehrend der Vorpruefung geaendert: " + path)
        except Exception as exc:
            print("ABBRUCH (Sicherung, keine Aenderung): %s" % exc, file=sys.stderr)
            return 2

        changed = []
        stopped = False
        try:
            # Vorhandene Sicherungsdatei fuer einen moeglichen Neustart als Flag verwenden.
            stopped = True
            run(["systemctl", "stop", ALFA], timeout=90)
            for path, data in changes.items():
                changed.append(path)
                atomic_write(path, data, metadata[path])
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: " + path)
            for name in FILES:
                if name.endswith(".py"):
                    compile_python(APP_DIR / name)
            started = time.time()
            run(["systemctl", "restart", ALFA], timeout=90)
            run(["systemctl", "restart", DASH], timeout=90)
            results = health(started)
            print("OK %s: prepper-alfa=active, prepper-dashboard=active, /drohnen=%s, /api/drohnen/wlan=%s" % (
                PATCH_ID, results["/drohnen"], results["/api/drohnen/wlan"]))
            print("changes=" + ",".join(Path(p).name for p in changed))
            print("backup=" + str(backup))
            for name in FILES:
                print("%s sha16=%s" % (name, sha((APP_DIR / name).read_bytes())[:16]))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(backup, changed, metadata, stopped)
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
