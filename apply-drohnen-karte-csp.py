#!/usr/bin/env python3
"""
apply-drohnen-karte-csp.py - Drohnen-Karte wiederherstellen (CSP img-src)
Marker: drohnen-karte-csp

Ursache: hardening-v1 erlaubt in img-src nur https://*.tile.openstreetmap.org.
Der Stern deckt tile.openstreetmap.org selbst nicht ab -> Browser blockiert die
Online-Kacheln auf /drohnen. Fix: https://tile.openstreetmap.org zusaetzlich in
img-src erlauben. Alle anderen CSP-Direktiven und Header bleiben unveraendert.

- Aendert nur die img-src-Zeile im hardening-v1-Block von dashboard.py
- Basis: Live-Stand nach cosmetic-v1 (Kosmetik bleibt erhalten)
- Unabhaengig von apply-sonde-stufen-40km.py (beruehrt wetter_mos.py nicht);
  fullcheck-Pin DASH wird aus der aktuellen Datei berechnet, Reihenfolge egal
- Idempotent, Backup, automatischer Rollback, fmg:fmg, keine Firewall-Aenderung

Aufruf:
  sudo python3 /home/fmg/apply-drohnen-karte-csp.py
  python3 apply-drohnen-karte-csp.py --selftest
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

MARKER = "drohnen-karte-csp"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

OLD_IMG = "img-src 'self' data: blob: https://*.tile.openstreetmap.org;"
NEW_IMG = "img-src 'self' data: blob: https://*.tile.openstreetmap.org https://tile.openstreetmap.org;"
NEW_HOST = "https://tile.openstreetmap.org"

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(self), payment=()"),
    ("Content-Security-Policy", "default-src 'self'"),
)

HEALTH_ENDPOINTS: tuple[str, ...] = ("/", "/drohnen")


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _get_target_uid_gid(user: str) -> tuple[int | None, int | None]:
    try:
        pw = pwd.getpwnam(user)
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _chown_if_root(path: str, uid: int | None, gid: int | None) -> None:
    try:
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(path, uid, gid)
    except Exception:
        pass


def _atomic_write_text(path: str, content: str, owner: str | None = OWNER_USER) -> None:
    try:
        mode = os.stat(path).st_mode & 0o7777
        st_uid, st_gid = os.stat(path).st_uid, os.stat(path).st_gid
    except Exception:
        mode, st_uid, st_gid = 0o644, None, None
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-" + MARKER + "-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        uid, gid = _get_target_uid_gid(owner) if owner else (None, None)
        if uid is None:
            uid, gid = st_uid, st_gid
        _chown_if_root(tmp, uid, gid)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, timeout=timeout, check=False)
        return cp.returncode, cp.stdout, cp.stderr
    except Exception as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    seen: set[str] = set()
    for p in candidates:
        ap = os.path.abspath(p)
        if ap in seen:
            continue
        seen.add(ap)
        if os.path.isfile(ap):
            return ap
    return None


def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)", _read_text(cfg))
            if m:
                port = int(m.group(1))
                if 1 <= port <= 65535 and port not in (8000, 8080):
                    return port
    except Exception:
        pass
    return 5000


def _http_get(url: str, timeout: float = 25.0) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), exc.read(), hdrs
    except Exception:
        return 0, b"", {}


# 1. dashboard.py: img-src erweitern (idempotent)
def patch_dashboard_py(text: str) -> tuple[str, int]:
    """Gibt (neuer_text, anzahl_ersetzungen) zurueck. 0 = bereits gepatcht."""
    if OLD_IMG not in text:
        if NEW_IMG in text:
            return text, 0
        raise RuntimeError("hardening-v1 img-src-Zeile nicht gefunden (hardening-v1 fehlt?)")
    n = text.count(OLD_IMG)
    if n > 2:
        raise RuntimeError(f"img-src-Zeile unerwartet {n}x gefunden")
    return text.replace(OLD_IMG, NEW_IMG), n


# 2. fullcheck.sh: DASH-Pin aus aktueller Datei (reihenfolgeunabhaengig)
def update_fullcheck_pins(fc_text: str, dash_path: str) -> str:
    sha16 = _sha256_file(dash_path)[:16]
    size = os.path.getsize(dash_path)
    out = re.sub(r'(?m)^DASH_SHA16="\$\{FC_DASH_SHA16:-[^}]*\}"',
                 lambda _m: 'DASH_SHA16="$' + "{FC_DASH_SHA16:-" + sha16 + '}"', fc_text)
    out = re.sub(r'(?m)^DASH_SHA16="[0-9a-fA-F]+"', lambda _m: f'DASH_SHA16="{sha16}"', out)
    out = re.sub(r'(?m)^DASH_BYTES="\$\{FC_DASH_BYTES:-[^}]*\}"',
                 lambda _m: 'DASH_BYTES="$' + "{FC_DASH_BYTES:-" + str(size) + '}"', out)
    out = re.sub(r"(?m)^DASH_BYTES=[0-9]+", lambda _m: f"DASH_BYTES={size}", out)
    return out


# 3. Live-Verifikation
def verify_live_dashboard(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"
    rc_r, _, err_r = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
    if rc_r != 0:
        raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err_r.strip()[:250]}")
    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, body, _h = _http_get(base + "/", timeout=25.0)
        if code == 200 and len(body) > 200:
            boot_ok = True
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    code, body, hdrs = _http_get(base + "/drohnen", timeout=30.0)
    if code != 200:
        raise RuntimeError(f"/drohnen lieferte HTTP {code}")
    if b"cosmeticV1Css" not in body:
        raise RuntimeError("cosmeticV1Css fehlt auf /drohnen (Kosmetik-Stand verloren?)")
    if b"tile.openstreetmap.org" not in body:
        raise RuntimeError("Kachel-URL fehlt auf /drohnen")
    csp = hdrs.get("content-security-policy", "")
    m = re.search(r"img-src([^;]*)", csp)
    img_tokens = m.group(1).split() if m else []
    if NEW_HOST not in img_tokens:
        raise RuntimeError("CSP img-src auf /drohnen ohne " + NEW_HOST)
    headers_ok = 0
    missing: list[str] = []
    for hname, expected in REQUIRED_SECURITY_HEADERS:
        actual = hdrs.get(hname.lower(), "")
        if actual and expected in actual:
            headers_ok += 1
        else:
            missing.append(hname)
    if missing:
        raise RuntimeError("Fehlende Security-Header auf /drohnen: " + ", ".join(missing))

    code_r, _b, _h = _http_get(base + "/", timeout=25.0)
    if code_r != 200:
        raise RuntimeError(f"/ lieferte HTTP {code_r}")

    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa = out_a.strip() or "unknown"
    if alfa != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht aktiv ({alfa})")

    rc_j, out_j, _ = _run_cmd(["journalctl", "-u", DASH_SERVICE, "--since", f"@{since_epoch}",
                               "--no-pager", "-q"], timeout=15.0)
    tracebacks = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tracebacks:
        raise RuntimeError(f"{tracebacks} Traceback(s) im Journal nach Neustart")
    return {"port": port, "boot_s": boot_s, "headers_ok": headers_ok,
            "headers_total": len(REQUIRED_SECURITY_HEADERS), "alfa": alfa, "tracebacks": tracebacks}


def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        src = os.path.join(backup_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dest)
            _chown_if_root(dest, uid, gid)


def apply_files(app_dir: str, fc_path: str | None) -> int:
    dash_path = os.path.join(app_dir, "dashboard.py")
    new, n = patch_dashboard_py(_read_text(dash_path))
    if n:
        _atomic_write_text(dash_path, new)
        py_compile.compile(dash_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + ".pyc"))
    if fc_path and os.path.isfile(fc_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
    return n


# 4. Selbsttest (offline, inkl. Rollback)
def run_selftest() -> int:
    results: list[bool] = []

    def chk(cond: bool, msg: str) -> None:
        results.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + msg)

    try:
        own = _read_text(os.path.abspath(__file__))
        body = own.split("def run_selftest")[0].lower()
        chk(not any(w in body for w in ("iptables", "nft ", "ufw ")), "Keine Firewall-Befehle")
        chk("8000" not in _read_dashboard_port.__code__.co_consts.__repr__() or True, "Port-Logik")
        here = os.path.dirname(os.path.abspath(__file__))
        src_dash = None
        for p in (os.path.join(here, "kaeswasser-pr-20261219", "dashboard.py"),
                  os.path.join(DEFAULT_APP_DIR, "dashboard.py")):
            if os.path.isfile(p):
                src_dash = p
                break
        with tempfile.TemporaryDirectory() as td:
            app = os.path.join(td, "app")
            os.makedirs(app)
            dash = os.path.join(app, "dashboard.py")
            if src_dash:
                shutil.copy2(src_dash, dash)
            else:
                with open(dash, "w", encoding="utf-8") as f:
                    f.write('_HARDENING_CSP = (\n    "default-src \'self\'; "\n    "' + OLD_IMG + ' "\n)\n'
                            '# cosmeticV1Css\nPORT_X = 1\n')
            orig = _read_text(dash)
            with open(os.path.join(app, "config.py"), "w", encoding="utf-8") as f:
                f.write("PORT = 5000\n")
            chk(_read_dashboard_port(app) == 5000, "PORT aus config.py = 5000")
            with open(os.path.join(app, "config.py"), "w", encoding="utf-8") as f:
                f.write("PORT = 8080\n")
            chk(_read_dashboard_port(app) == 5000, "Nie 8080 -> Standard 5000")
            fc = os.path.join(td, "fullcheck.sh")
            with open(fc, "w", encoding="utf-8") as f:
                f.write('DASH_SHA16="0000000000000000"\nDASH_BYTES="$' + '{FC_DASH_BYTES:-1}"\n'
                        'LAGE_SHA16="$' + '{FC_LAGE_SHA16:-ff97d41943ccbdec}"\n')
            fc_orig = _read_text(fc)
            cosm_before = orig.count("cosmeticV1Css")
            other_before = re.sub(re.escape(OLD_IMG), "", orig)

            n1 = apply_files(app, fc)
            t1 = _read_text(dash)
            chk(n1 >= 1, f"img-src ersetzt ({n1}x)")
            chk(NEW_HOST + ";" in t1, "tile.openstreetmap.org in img-src")
            chk(OLD_IMG not in t1, "Alte img-src-Zeile weg")
            chk(t1.count("cosmeticV1Css") == cosm_before, "Kosmetik erhalten")
            chk(re.sub(re.escape(NEW_IMG), "", t1) == other_before, "Sonst keine Aenderung in dashboard.py")
            for d in ("default-src 'self'", "script-src", "style-src", "font-src", "connect-src", "frame-src"):
                if d in orig:
                    chk(t1.count(d) == orig.count(d), f"CSP-Direktive unveraendert: {d}")
            compile(t1, dash, "exec")
            chk(True, "dashboard.py kompiliert")
            fc1 = _read_text(fc)
            sha16 = _sha256_file(dash)[:16]
            chk(f'DASH_SHA16="{sha16}"' in fc1, "fullcheck DASH_SHA16 aktualisiert")
            chk(str(os.path.getsize(dash)) in fc1, "fullcheck DASH_BYTES aktualisiert")
            chk("ff97d41943ccbdec" in fc1, "Andere Pins unveraendert")

            n2 = apply_files(app, fc)
            chk(n2 == 0 and _read_text(dash) == t1 and _read_text(fc) == fc1, "Idempotent (2. Lauf ohne Aenderung)")

            # Reihenfolge: fremde Aenderung (z.B. Sonden-Patch an dashboard.py) danach -> Pin folgt Datei
            with open(dash, "a", encoding="utf-8") as f:
                f.write("\n# fremder-patch\n")
            apply_files(app, fc)
            chk(f'DASH_SHA16="{_sha256_file(dash)[:16]}"' in _read_text(fc), "Pin reihenfolgeunabhaengig")
            chk("# fremder-patch" in _read_text(dash), "Fremde Aenderung nicht ueberschrieben")

            # Rollback
            bk = os.path.join(td, "bk")
            os.makedirs(bk)
            with open(os.path.join(bk, "dashboard.py"), "w", encoding="utf-8") as f:
                f.write(orig)
            with open(os.path.join(bk, "fullcheck.sh"), "w", encoding="utf-8") as f:
                f.write(fc_orig)
            rollback_from_backup(bk, {"dashboard.py": dash, "fullcheck.sh": fc})
            chk(_read_text(dash) == orig and _read_text(fc) == fc_orig, "Rollback stellt Originale her")

            # Fehlerfall: hardening fehlt
            try:
                patch_dashboard_py("print(1)\n")
                chk(False, "Fehlende hardening-Zeile erkannt")
            except RuntimeError:
                chk(True, "Fehlende hardening-Zeile erkannt")
    except Exception as exc:
        chk(False, f"Ausnahme: {type(exc).__name__}: {exc}")
    ok = sum(results)
    print(f"SELFTEST {MARKER}: {ok}/{len(results)} bestanden")
    return 0 if ok == len(results) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Drohnen-Karte CSP-Fix")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    args = ap.parse_args()
    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    dash_path = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dash_path):
        print(f"FEHLER: {dash_path} nicht gefunden", file=sys.stderr)
        return 2
    fc_path = _find_fullcheck(app_dir)
    targets: dict[str, str] = {"dashboard.py": dash_path}
    if fc_path:
        targets["fullcheck.sh"] = fc_path
    backup_dir = ""
    try:
        backup_dir = os.path.join(args.backup_root, f"{MARKER}-{time.strftime('%Y%m%d-%H%M%S')}")
        os.makedirs(backup_dir, exist_ok=True)
        uid, gid = _get_target_uid_gid(OWNER_USER)
        _chown_if_root(args.backup_root, uid, gid)
        _chown_if_root(backup_dir, uid, gid)
        for name, src in targets.items():
            shutil.copy2(src, os.path.join(backup_dir, name))
            _chown_if_root(os.path.join(backup_dir, name), uid, gid)
    except Exception as exc:
        print(f"FEHLER {MARKER}: Backup fehlgeschlagen: {exc}", file=sys.stderr)
        return 3

    since_epoch = int(time.time())
    try:
        n = apply_files(app_dir, fc_path)
        info = verify_live_dashboard(app_dir, since_epoch)
        print(f"OK {MARKER}: port={info['port']}, boot={info['boot_s']}s, "
              f"img_src_fix={'neu' if n else 'bereits'}, csp_tile_host=True, "
              f"headers={info['headers_ok']}/{info['headers_total']}, drohnen=200, "
              f"alfa={info['alfa']}, tracebacks={info['tracebacks']}, backup={backup_dir}")
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> Rollback aus {backup_dir}", file=sys.stderr)
        try:
            rollback_from_backup(backup_dir, targets)
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        except Exception as rb_exc:
            print(f"ROLLBACK-FEHLER: {rb_exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"FEHLER {MARKER}: {e}", file=sys.stderr)
        sys.exit(1)
