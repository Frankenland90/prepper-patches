#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""perf-tiles-kfz-favicon-v1: Kachel-Cache, Fahrzeug-/Pendlerstatistik, Favicon und Datentraeger-Quittierung."""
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

PATCH_ID = "perf-tiles-kfz-favicon-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
STATUS_PATH = Path(os.environ.get("PREPPER_ALFA_STATUS", "/run/prepper-alfa/status.json"))
ALFA = "prepper-alfa.service"
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "120"))

FILES = {'dashboard.py': ['0ddc50373028e9907efb0957aac8e4cfe5cfc83656fb31a2a58aaab32e97c09f', '8a8275750c5afdeb8bd2d92e9630d8dda53605e62f10a1fee72c203dc6f6294d'], 'alfa_wlan.py': ['ab203e339004477f2e364b33c7dd76d60f796d09c0948b3cda8d3faacf36de11', '4a394eb3cc790bf95136a9235e7a036309ad124a9c83d52ac5651267d8716f25'], 'drohnen_page.py': ['be8c9d2da41b2f8b6ee583b9a440e6180e5af7089624279a81a5cb9e1276148f', 'db86eea1bd21ef674d6b2cb1eec51a56cb9a437c6b0413e60cf8967b1e9e7c24'], 'drohnen_tiles_fetch.py': ['f52c57b3b7c0093311cf04330b1cdce71ab56ceef1331084e4eb86fb338a8a83', '32b07fae0facebd3be33f85d9efb16e327c4b121f87030e89e500d1f9beef10b']}
VARIANTS = {'dashboard.py': [['0ddc50373028e9907efb0957aac8e4cfe5cfc83656fb31a2a58aaab32e97c09f', '8a8275750c5afdeb8bd2d92e9630d8dda53605e62f10a1fee72c203dc6f6294d', 'dashboard.py']], 'alfa_wlan.py': [['ab203e339004477f2e364b33c7dd76d60f796d09c0948b3cda8d3faacf36de11', '4a394eb3cc790bf95136a9235e7a036309ad124a9c83d52ac5651267d8716f25', 'alfa_wlan.py']], 'drohnen_page.py': [['be8c9d2da41b2f8b6ee583b9a440e6180e5af7089624279a81a5cb9e1276148f', 'db86eea1bd21ef674d6b2cb1eec51a56cb9a437c6b0413e60cf8967b1e9e7c24', 'drohnen_page.py']], 'drohnen_tiles_fetch.py': [['f52c57b3b7c0093311cf04330b1cdce71ab56ceef1331084e4eb86fb338a8a83', '32b07fae0facebd3be33f85d9efb16e327c4b121f87030e89e500d1f9beef10b', 'drohnen_tiles_fetch.py'], ['a9c7cfe7cafd6adfa7ae7950d8b9c9756ec496f7a830ed08680c56abd37778c6', '72804d0f0f40494c3f14ecac9aae3ddafa2d5aacad73f4fe70edfdfbe7a557fc', 'drohnen_tiles_fetch.py.bkg']]}
BLOBS = {
 "dashboard.py": [
  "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",
  "WVo="
 ],
 "alfa_wlan.py": [
  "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"
 ],
 "drohnen_page.py": [
  "/Td6WFoAAATm1rRGAgAhARwAAAAQz1jM4AuFA7ZdAC3gvFkAI0GiCAlXAaGPr/6WRRbrxjyE9qx5CI2joXtrxlwoBDf73+SYEVey55zxFMhe8UkpgtJCYMeL",
  "lDbCm6ChOTYGfwmw6uhhjb3+hpSkax0D4fR7QLeNc7xrNRWsbCO+9+KGrDjKSmlxztG8hICi1ZSbq0nWzwqdt0nKH/0pNhAdl9hBh1i3xPdPJi7mdcgvD/Ox",
  "Mrb2RpM1I/gcK3h2t4Bo24nT6DzqAhyWxPg+Ts+uYHPoNKdMVJOGmBHCo/CPUiQRm4H5M6pOMLSc/mU4l7TV/0NPS/71RCJ2PWpOto5nX2Yy0zPjw9rvZn+Y",
  "BVBnQw0PjSZP0g5xngIQzuO2dYD3pFLjvovAdv8xi4EC9V9CqE9UxeYcRYNHQRbzEvyT3kbBkCN9SSOmoDq44TQ0lm8L+uQ2awYStSh5s5lFhzuS1lKakyIm",
  "auV5bUTKCa20pnbyE0MhgCxmcZWVKlAZV80O5AqLQkHIRq7sEu829X2yhhzA9vnEP3LfAOxoa8jnpS7Nj6BETtRB74FULyd5snzjmjQLnLekdLqpNld7XCZn",
  "Nq73BLD63IOYyM/qfaaBUOl5VG58elluj23gLaKHa11DUnV5Jfmq8ifmlwtnJD9kYt6cm8JuVaXuTcyhyR/chfYhNMeeMlU/3HMDuI65YrfOlYCM9Jnm7VW3",
  "Q1wxq9wg+C0aFoHJQlFmdtBWuOwC34LwiwwROGV+smSby4iAqQasPJOCyakxHpytBXwb6mdh1aeZi+yIuiEl9zD18iG5UkiwhE3p60fnJgRNoXnxDbYTwwyj",
  "VUt6u5YLX5YBiIbet44pfOLNwlmKgtGJywsTJVjOKkzp7nt1VsxU3qfmlCdKfnlldp4W1i2JmsWoFUJcibkTOAh1CyKA9/FaSxZnKkm+NrWmuYHRKCMnoRPk",
  "DhnJ70mb01l05xrOM5DVRJ983USGUgJNBsyqpV51MERXUTw7+/xZ3VMUlG5Qsbah6f2j5sEJDdJ5SMJfQenlzJRvLP+QNK+LHGpUGG+r2fQz9FK7SLPlayw4",
  "dMqmY5QdC/Rv3teK/8mJ8IB/20+hL7UUtg+kvbQznSS3HEoNky1iWR1mbuLkGSDlzgHhkE5/gTthwGb9cOtL4qMvx/cVJwZCcXnKxnQAzYBugxPRn4I/mY7w",
  "lw86XtQVpObVN/VQK62U9PtDr52aa2D27D8/1figE60EQNXk+iNzL3XqHfG6llBZH2gyQyvUnWs3O+gf8afvnFYYrYAykMYEl+AKLonwlXQAAAAA6e+l7mRF",
  "3MkAAdIHhhcAAPvp2P+xxGf7AgAAAAAEWVo="
 ],
 "drohnen_tiles_fetch.py": [
  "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"
 ],
 "drohnen_tiles_fetch.py.bkg": [
  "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"
 ]
}
DASH_SIZES = [1808686, 1812569]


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


def pin_lines(version):
    try:
        h = FILES["dashboard.py"][version][:16]
        dollar = chr(36)
        return (
            ('DASH_SHA16="' + h + '"').encode(),
            ('DASH_BYTES="' + dollar + '{FC_DASH_BYTES:-' + str(DASH_SIZES[version]) + '}"').encode(),
        )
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

        if FULLCHECK.is_symlink() or not FULLCHECK.is_file():
            raise ValueError("fullcheck.sh fehlt oder ist keine reguläre Datei: %s" % FULLCHECK)
        cur = FULLCHECK.read_bytes()
        old = pin_lines(0)
        new = pin_lines(1)
        if all(cur.count(line) == 1 for line in new):
            pass
        elif all(cur.count(line) == 1 for line in old):
            updated = cur
            for a, b in zip(old, new):
                try:
                    updated = updated.replace(a, b)
                except Exception:
                    raise
            originals[str(FULLCHECK)] = cur
            changes[str(FULLCHECK)] = updated
        else:
            raise ValueError("fullcheck.sh hat einen unbekannten Dashboard-Sollwert; keine Aenderung.")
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


HEALTH_TIMES = {}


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
                headers = {}
                timings = []
                endpoints = ["/drohnen", "/api/drohnen/tiles/status", "/api/drohnen/tiles/status", "/api/drohnen/tiles/status", "/favicon.ico", "/api/drohnen/wlan"]
                for ep in endpoints:
                    try:
                        req = urllib.request.Request(base + ep, headers={"User-Agent": "prepper-patch/3"})
                        t0 = time.perf_counter()
                        with urllib.request.urlopen(req, timeout=30) as resp:
                            data = resp.read()
                            timings_ms = (time.perf_counter() - t0) * 1000.0
                            results[ep] = resp.status
                            bodies[ep] = data
                            headers[ep] = dict(resp.headers.items())
                        if results[ep] != 200:
                            raise RuntimeError("%s: HTTP %s" % (ep, results[ep]))
                        if ep == "/api/drohnen/tiles/status":
                            timings.append(timings_ms)
                            tiles = json.loads(data.decode("utf-8"))
                            if not isinstance(tiles, dict) or tiles.get("ok") is not True or "bytes" not in tiles or int(tiles.get("total") or 0) <= 0:
                                raise RuntimeError("/api/drohnen/tiles/status liefert keinen neuen Kachelstatus")
                    except Exception:
                        raise
                icon = bodies["/favicon.ico"]
                ctype = next((v for k, v in headers["/favicon.ico"].items() if k.lower() == "content-type"), "")
                if not icon.startswith(b"\x89PNG\r\n\x1a\n") or not ctype.lower().startswith("image/png"):
                    raise RuntimeError("/favicon.ico liefert kein PNG")
                page = bodies["/drohnen"].decode("utf-8", errors="replace")
                if "function scheduleTilesPoll()" not in page:
                    raise RuntimeError("/drohnen zeigt das neue Kachel-Polling nicht")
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
                HEALTH_TIMES["first"] = timings[0]
                HEALTH_TIMES["cached"] = timings[1:]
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
        return "fullcheck.sh" if p == FULLCHECK and p.parent != APP_DIR else p.name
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
            print("/api/drohnen/tiles/status=200, erster Abruf=%.2f ms, Cache=%s ms" % (
                HEALTH_TIMES["first"], ", ".join("%.2f" % t for t in HEALTH_TIMES["cached"])))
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
                for p, data in changes.items():
                    if Path(p) == FULLCHECK:
                        tmp = Path(td) / "fullcheck.sh"
                        tmp.write_bytes(data)
                        run(["bash", "-n", str(tmp)])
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
            print("/api/drohnen/tiles/status=200, erster Abruf=%.2f ms, Cache=%s ms" % (
                HEALTH_TIMES["first"], ", ".join("%.2f" % t for t in HEALTH_TIMES["cached"])))
            print("/favicon.ico=200")
            if min(HEALTH_TIMES["cached"]) >= 50:
                print("HINWEIS: gecachter HTTP-Abruf weiterhin auffällig langsam.")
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
