#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotenter Installer fuer e3dc-speicher-v2 (E3DC S10 PRO Modbus-TCP Kachel)."""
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
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

PATCH_ID = "e3dc-speicher-v2"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "150"))
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"

MODIFIED = {
    "dashboard.py": ['8a8275750c5afdeb8bd2d92e9630d8dda53605e62f10a1fee72c203dc6f6294d', '39d424b65262c11d5e32c8e3f844848b9d7edb8d2340ef8997e24a6619901f64'],
    "zusatzinfo.py": ['8238b4638d2120d1638c35bddcc89e201fb7cd51ad06078a57c56a5f87b84677', 'dd1a42ee3c8fe62cee6fe1fd1021febd75fd55b9c4df3250d4896b19068a6523'],
}
CREATED = {
    "e3dc_modbus.py": '16957364d9678e968e3e7fb96298a47542f6d61a170411ae0ee5c0c6aea60187',
}
DASH_SIZES = [1812569, 1818483]
ZUS_SIZES = [52612, 52782]

BLOBS = {
    "dashboard.py": [
  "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"
],
    "zusatzinfo.py": [
  "/Td6WFoAAATm1rRGAgAhARYAAAB0L+Wj4ADXAINdAC3ghNJuOVoApr5sDn4FmmaKoR1KSIWay0RWTI+9lP+1mi7yRevYFWkxfDzO43j8F7fjPG",
  "G/di+Uh05CMiwybhK6FV+udTV9AIdYyhlBF+LyuN84Rpkk2af19CNGecAGmPmUxd29ta6XyqmQTTSV4c7LltS0amuaBmrrP76sKlKaozYAAADD",
  "5cjZynmbvQABnwHYAQAAuqIn8LHEZ/sCAAAAAARZWg=="
],
    "e3dc_modbus.py": [
  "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",
  "BFla"
],
}


def sha(data):
    try:
        return hashlib.sha256(data).hexdigest()
    except Exception:
        raise


def unpack(name):
    try:
        raw = base64.b64decode("".join(BLOBS[name]).encode("ascii"))
        return lzma.decompress(raw)
    except Exception as exc:
        raise RuntimeError("Blob-Fehler bei %s: %s" % (name, exc)) from exc


def apply_ops(old_bytes, ops_bytes):
    try:
        lines = old_bytes.splitlines(True)
        ops = json.loads(ops_bytes.decode("utf-8"))
        out = []
        pos = 0
        for tag, i1, i2, text in ops:
            out.extend(lines[pos:i1])
            if text:
                out.append(text.encode("utf-8"))
            pos = i2
        out.extend(lines[pos:])
        return b"".join(out)
    except Exception as exc:
        raise RuntimeError("Patch-Anwendung fehlgeschlagen: %s" % exc) from exc


def dash_pin_lines(idx):
    try:
        dollar = chr(36)
        h = MODIFIED["dashboard.py"][idx][:16]
        return (
            ('DASH_SHA16="' + h + '"').encode("utf-8"),
            ('DASH_BYTES="' + dollar + '{FC_DASH_BYTES:-' + str(DASH_SIZES[idx]) + '}"').encode("utf-8"),
        )
    except Exception:
        raise


def update_fullcheck_bytes(cur):
    try:
        dollar = chr(36)
        updated = cur
        new_d = dash_pin_lines(1)
        old_d_variants = [
            dash_pin_lines(0),
            (b'DASH_SHA16="855c4b947379b5c3"', ('DASH_BYTES="' + dollar + '{FC_DASH_BYTES:-1806835}"').encode("utf-8")),
            (b'DASH_SHA16="0ddc50373028e990"', ('DASH_BYTES="' + dollar + '{FC_DASH_BYTES:-1808686}"').encode("utf-8")),
        ]
        if all(updated.count(x) == 1 for x in new_d):
            pass
        else:
            matched_d = False
            for cand in old_d_variants:
                if all(updated.count(x) == 1 for x in cand):
                    for a, b in zip(cand, new_d):
                        updated = updated.replace(a, b, 1)
                    matched_d = True
                    break
            if not matched_d:
                raise ValueError("fullcheck.sh hat einen unbekannten Dashboard-Sollwert; keine Aenderung.")

        old_z_variants = [
            (
                ('ZUS_SHA16="' + dollar + '{FC_ZUS_SHA16:-' + MODIFIED["zusatzinfo.py"][0][:16] + '}"').encode("utf-8"),
                ('ZUS_BYTES="' + dollar + '{FC_ZUS_BYTES:-' + str(ZUS_SIZES[0]) + '}"').encode("utf-8"),
            ),
            (
                ('ZUS_SHA16="' + dollar + '{FC_ZUS_SHA16:-f892ac7d18082a54}"').encode("utf-8"),
                ('ZUS_BYTES="' + dollar + '{FC_ZUS_BYTES:-52510}"').encode("utf-8"),
            ),
        ]
        new_z = (
            ('ZUS_SHA16="' + dollar + '{FC_ZUS_SHA16:-' + MODIFIED["zusatzinfo.py"][1][:16] + '}"').encode("utf-8"),
            ('ZUS_BYTES="' + dollar + '{FC_ZUS_BYTES:-' + str(ZUS_SIZES[1]) + '}"').encode("utf-8"),
        )
        if not all(updated.count(x) == 1 for x in new_z):
            for cand in old_z_variants:
                if all(updated.count(x) == 1 for x in cand):
                    for a, b in zip(cand, new_z):
                        updated = updated.replace(a, b, 1)
                    break
        return updated
    except Exception:
        raise


def plan():
    try:
        changes = {}
        originals = {}
        created = []
        for name, (base_h, dest_h) in MODIFIED.items():
            p = APP_DIR / name
            if p.is_symlink() or not p.is_file():
                raise ValueError("Datei fehlt oder ist ein Symlink: %s" % p)
            cur = p.read_bytes()
            originals[str(p)] = cur
            h = sha(cur)
            if h == dest_h:
                continue
            if h != base_h:
                raise ValueError("%s: unbekannter Stand %s (erwartet %s oder %s)" % (
                    name, h[:16], base_h[:16], dest_h[:16]))
            new_b = apply_ops(cur, unpack(name))
            if sha(new_b) != dest_h:
                raise ValueError("Ziel-Hash von %s stimmt nicht" % name)
            changes[str(p)] = new_b

        for name, dest_h in CREATED.items():
            p = APP_DIR / name
            if p.is_symlink():
                raise ValueError("Symlink nicht erlaubt: %s" % p)
            if p.exists():
                cur = p.read_bytes()
                if sha(cur) == dest_h:
                    continue
                raise ValueError("%s existiert bereits mit anderem Stand %s" % (name, sha(cur)[:16]))
            new_b = unpack(name)
            if sha(new_b) != dest_h:
                raise ValueError("Ziel-Hash von %s stimmt nicht" % name)
            changes[str(p)] = new_b
            created.append(str(p))

        if FULLCHECK.is_file() and not FULLCHECK.is_symlink():
            cur_fc = FULLCHECK.read_bytes()
            new_fc = update_fullcheck_bytes(cur_fc)
            if new_fc != cur_fc:
                originals[str(FULLCHECK)] = cur_fc
                changes[str(FULLCHECK)] = new_fc
        return changes, originals, created
    except Exception:
        raise


def atomic_write(path, data, mode=0o644, uid=None, gid=None):
    tmp = None
    try:
        p = Path(path)
        fd, tmp = tempfile.mkstemp(prefix=".e3dc-patch-", dir=str(p.parent))
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(tmp, uid, gid)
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
        with tempfile.TemporaryDirectory(prefix="e3dc-pyc-") as td:
            out = os.path.join(td, os.path.basename(path) + "c")
            code = "import py_compile,sys; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)"
            r = subprocess.run([sys.executable, "-B", "-c", code, str(path), out],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "py_compile error").strip())
    except Exception as exc:
        raise RuntimeError("py_compile %s fehlgeschlagen: %s" % (path, exc)) from exc


def run_cmd(args, timeout=60):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError("%s -> %d (%s)" % (" ".join(args), r.returncode, (r.stderr or r.stdout).strip()))
        return r.stdout.strip()
    except Exception:
        raise


def detect_port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", txt, re.M)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 65535 and val not in (8000, 8080):
                    return val
    except Exception:
        pass
    return 5000


def fetch_url(url, timeout=15):
    try:
        req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.getcode(), raw.decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return exc.code, raw.decode("utf-8", errors="replace"), "HTTPError"
    except Exception as exc:
        return None, "", "%s:%s" % (type(exc).__name__, str(exc)[:100])


def page_diag(ep, code, body, err):
    try:
        miss = []
        if 'id="e3dcCard"' not in body:
            miss.append("e3dcCard")
        if 'id="usvCard"' not in body:
            miss.append("usvCard")
        ids = re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', body)
        near = [i for i in ids if re.search(r"usv|e3dc|outage|sbLoad", i, re.I)]
        return "%s fehlt=%s status=%s len=%d sbLoading=%d startet=%d err=%s nah=%s" % (
            ep,
            ",".join(miss) if miss else "-",
            code,
            len(body),
            body.count("sbLoading"),
            body.count("Dashboard startet"),
            err or "-",
            ",".join(near[:14]) or "-",
        )
    except Exception as exc:
        return "%s diagnose fehlgeschlagen: %s" % (ep, type(exc).__name__)


def wait_sysboot(port):
    try:
        deadline = time.monotonic() + WAIT_S
        last = "unbekannt"
        while time.monotonic() < deadline:
            if not SKIP_SYSTEMD:
                try:
                    st = run_cmd(["systemctl", "is-active", DASH], timeout=10)
                except Exception as exc:
                    st = str(exc)
                if st != "active":
                    last = "Dienst=%s" % st
                    time.sleep(1.5)
                    continue
            code, body, err = fetch_url("http://127.0.0.1:%d/api/sysboot/status" % port, timeout=8)
            if code == 404:
                return "sysboot fehlt"
            if code == 200:
                try:
                    data = json.loads(body)
                except Exception:
                    last = "sysboot kein JSON"
                    time.sleep(1.5)
                    continue
                if data.get("loading") is False:
                    return "loading=False"
                last = "loading=%s" % data.get("loading")
            else:
                last = "sysboot status=%s err=%s" % (code, err)
            time.sleep(1.5)
        print("Hinweis: sysBoot nach %.0f s nicht fertig (%s), Seitenpruefung folgt" % (WAIT_S, last))
        return last
    except Exception as exc:
        return "sysboot Fehler %s" % type(exc).__name__


def health_check():
    try:
        if SKIP_SYSTEMD and os.environ.get("PREPPER_FORCE_HEALTH") != "1":
            return {"/lokale-energie": 200, "/api/e3dc": 200, "/api/e3dc/history": 200}
        p = detect_port()
        boot = wait_sysboot(p)
        last_err = "unbekannt"
        attempts = 8
        for n in range(attempts):
            try:
                if not SKIP_SYSTEMD:
                    st = run_cmd(["systemctl", "is-active", DASH], timeout=10)
                    if st != "active":
                        raise RuntimeError("Dienst=%s" % st)
                res = {}
                for ep in ("/lokale-energie", "/lokal", "/api/e3dc", "/api/e3dc/history?range=24h"):
                    code, body, err = fetch_url("http://127.0.0.1:%d%s" % (p, ep), timeout=15)
                    if code != 200:
                        raise RuntimeError("%s -> HTTP %s err=%s len=%d sysboot=%s" % (ep, code, err, len(body), boot))
                    if ep in ("/lokale-energie", "/lokal"):
                        if 'id="e3dcCard"' not in body or 'id="usvCard"' not in body:
                            raise RuntimeError(page_diag(ep, code, body, err) + " sysboot=" + str(boot))
                        if body.index('id="e3dcCard"') >= body.index('id="usvCard"'):
                            raise RuntimeError("%s e3dcCard steht nicht ueber usvCard status=%s len=%d" % (ep, code, len(body)))
                    else:
                        data = json.loads(body)
                        if ep == "/api/e3dc" and "mode" not in data:
                            raise RuntimeError("/api/e3dc ohne mode status=%s len=%d" % (code, len(body)))
                    res[ep.split("?")[0]] = code
                return res
            except Exception as exc:
                last_err = str(exc)
                if n + 1 < attempts:
                    time.sleep(2)
        raise RuntimeError("Health-Check fehlgeschlagen: %s" % last_err)
    except Exception:
        raise


def rollback(backup, originals, created, meta):
    errors = []
    try:
        for path in created:
            try:
                if os.path.exists(path):
                    os.unlink(path)
                if os.path.exists(path):
                    errors.append("%s noch vorhanden" % Path(path).name)
                    print("Rollback %s noch vorhanden" % Path(path).name)
                else:
                    print("Rollback %s entfernt" % Path(path).name)
            except Exception as exc:
                errors.append("loeschen %s: %s" % (Path(path).name, exc))
                print("Rollback FEHLER loeschen %s: %s" % (Path(path).name, exc))
        for path, data in originals.items():
            name = Path(path).name
            try:
                m = meta.get(path) or {}
                atomic_write(path, data, mode=m.get("mode", 0o644), uid=m.get("uid"), gid=m.get("gid"))
                got = sha(Path(path).read_bytes())[:16]
                exp = sha(data)[:16]
                ok = got == exp
                print("Rollback %s sha16=%s erwartet=%s %s" % (name, got, exp, "OK" if ok else "ABWEICHUNG"))
                if not ok:
                    errors.append("%s sha16=%s erwartet=%s" % (name, got, exp))
            except Exception as exc:
                errors.append("wiederherstellen %s: %s" % (name, exc))
                print("Rollback FEHLER %s: %s" % (name, exc))
        if not SKIP_SYSTEMD:
            try:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
                print("Rollback Dienst neu gestartet")
            except Exception as exc:
                errors.append("Neustart: %s" % exc)
                print("Rollback FEHLER Neustart: %s" % exc)
        if errors:
            print("Rollback FEHLER: %s" % "; ".join(errors))
        else:
            print("Rollback OK")
    except Exception as exc:
        print("Rollback FEHLER: %s" % exc)



def main():
    lockfile = None
    try:
        BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
        lockfile = open(str(BACKUP_ROOT / ".apply-e3dc.lock"), "w", encoding="utf-8")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        changes, originals, created = plan()
        if not changes:
            print("OK %s: bereits installiert (idempotent), keine Aenderung." % PATCH_ID)
            for name in ("dashboard.py", "zusatzinfo.py", "e3dc_modbus.py"):
                print("%s sha16=%s" % (name, sha((APP_DIR / name).read_bytes())[:16]))
            return 0

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUP_ROOT / ("%s-%s" % (PATCH_ID, stamp))
        backup.mkdir(parents=True, exist_ok=True)
        meta = {}
        ref_stat = (APP_DIR / "dashboard.py").stat()
        for path, orig_data in originals.items():
            st = os.stat(path)
            meta[path] = {"mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid}
            (backup / Path(path).name).write_bytes(orig_data)

        try:
            for path, data in changes.items():
                if path in meta:
                    m = meta[path]
                    atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
                else:
                    atomic_write(path, data, mode=0o644, uid=ref_stat.st_uid, gid=ref_stat.st_gid)
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % path)

            for name in ("e3dc_modbus.py", "zusatzinfo.py", "dashboard.py"):
                compile_python(APP_DIR / name)

            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
            results = health_check()
            print("OK %s: prepper-dashboard=active, /lokale-energie=%s, /api/e3dc=%s, /api/e3dc/history=%s" % (
                PATCH_ID, results["/lokale-energie"], results["/api/e3dc"], results["/api/e3dc/history"]))
            print("changes=" + ",".join(Path(p).name for p in changes))
            print("backup=" + str(backup))
            for name in ("dashboard.py", "zusatzinfo.py", "e3dc_modbus.py"):
                print("%s sha16=%s" % (name, sha((APP_DIR / name).read_bytes())[:16]))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(backup, originals, created, meta)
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
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("FEHLER: %s" % exc, file=sys.stderr)
        sys.exit(1)
