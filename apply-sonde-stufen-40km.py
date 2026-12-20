#!/usr/bin/env python3
"""
apply-sonde-stufen-40km.py - Sonden-Landemeldungen: Stufen 40 / 30 / 20 / 10 / 5 km (Frank 20.12.2026)
Marker: sonde-stufen-40km

- wetter_mos.py: SONDE_RINGS_KM (25, 15, 10, 5) -> (40, 30, 20, 10, 5) + Docstring/Kommentar
- Logik unveraendert: jeder Ring pro Sonde einmal, bei Sprung nur innerster neuer Ring,
  nur Pushover (src_sonde), kein Mesh. "Sonden-Endposition" bleibt unveraendert (ohne Umkreisgrenze).
- Idempotent, Backup unter /home/fmg/prepper-patch-backups/, automatischer Rollback, fmg:fmg
- fullcheck.sh-Pins fuer wetter_mos.py werden nur aktualisiert, falls vorhanden
- Healthcheck: PORT aus config.py (Standard 5000), 120 s auf / , 25 s je Endpunkt, ALFA, 0 Tracebacks

Aufruf:
  sudo python3 /home/fmg/apply-sonde-stufen-40km.py
  python3 apply-sonde-stufen-40km.py --selftest
"""
from __future__ import annotations

import argparse
import ast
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
from typing import Any, Callable

MARKER = "sonde-stufen-40km"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"
NEW_RINGS = (40, 30, 20, 10, 5)

REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("SONDE_RINGS_KM = (25, 15, 10, 5)", "SONDE_RINGS_KM = (40, 30, 20, 10, 5)"),
    ("4-Stufen-Landeprognose (25/15/10/5 km)", "5-Stufen-Landeprognose (40/30/20/10/5 km)"),
    ("# 4-Stufen-Ringe (25 / 15 / 10 / 5 km): bei Sprung nur innerster neuer Ring",
     "# 5-Stufen-Ringe (40 / 30 / 20 / 10 / 5 km): bei Sprung nur innerster neuer Ring"),
)
REQUIRED_NEW = REPLACEMENTS[0][1]

HEALTH_ENDPOINTS: tuple[str, ...] = (
    "/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk", "/drohnen",
)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _owner_ids() -> tuple[int | None, int | None]:
    try:
        pw = pwd.getpwnam(OWNER_USER)
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _chown(path: str) -> None:
    try:
        uid, gid = _owner_ids()
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(path, uid, gid)
    except Exception:
        pass


def _atomic_write(path: str, content: str) -> None:
    mode = None
    try:
        mode = os.stat(path).st_mode & 0o7777
    except Exception:
        mode = None
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-" + MARKER + "-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        _chown(tmp)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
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
        return 127, "", type(exc).__name__ + ": " + str(exc)


def _find_fullcheck(app_dir: str) -> str | None:
    try:
        cands = [
            os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
            "/home/fmg/fullcheck.sh",
            os.path.join(app_dir, "fullcheck.sh"),
        ]
        seen: set[str] = set()
        for p in cands:
            ap = os.path.abspath(p)
            if ap in seen:
                continue
            seen.add(ap)
            if os.path.isfile(ap):
                return ap
    except Exception:
        pass
    return None


def _read_port(app_dir: str) -> int:
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)", _read_text(cfg))
            if m:
                p = int(m.group(1))
                if 1 <= p <= 65535 and p not in (8000, 8080):
                    return p
    except Exception:
        pass
    return 5000


def _http_get(url: str, timeout: float = 25.0) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as r:
            return int(r.status), r.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""
    except Exception:
        return 0, b""


def rings_of(text: str) -> tuple[int, ...] | None:
    try:
        for node in ast.parse(text).body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "SONDE_RINGS_KM" for t in node.targets):
                return tuple(ast.literal_eval(node.value))
    except Exception:
        return None
    return None


def patch_wetter_mos(text: str) -> tuple[str, int]:
    """Gibt (neuer Text, Anzahl Ersetzungen) zurueck. Idempotent."""
    out = text
    n = 0
    for old, new in REPLACEMENTS:
        if old in out:
            out = out.replace(old, new)
            n += 1
    if REQUIRED_NEW not in out:
        raise RuntimeError("SONDE_RINGS_KM weder alt (25, 15, 10, 5) noch neu gefunden - unbekannter Stand, nichts geaendert")
    if rings_of(out) != NEW_RINGS:
        raise RuntimeError("SONDE_RINGS_KM nach Patch nicht (40, 30, 20, 10, 5)")
    return out, n


def update_fullcheck(fc_text: str, wm_path: str) -> tuple[str, int]:
    """Aktualisiert nur vorhandene Pins fuer wetter_mos.py (REFS-Eintrag oder WMOS/WETTER_MOS-Variablen)."""
    h16 = _sha256_file(wm_path)[:16]
    size = str(os.path.getsize(wm_path))
    out = fc_text
    n = 0
    out, k = re.subn(r"wetter_mos\.py:[0-9a-f]{8,16}", "wetter_mos.py:" + h16, out)
    n += k
    for pre in ("WMOS", "WETTER_MOS", "WETTERMOS"):
        out, k = re.subn(r'(?m)^(\s*' + pre + r'_SHA16=)"[0-9a-f]{16}"', lambda m: m.group(1) + '"' + h16 + '"', out)
        n += k
        out, k = re.subn(r'(?m)^(\s*' + pre + r'_BYTES=)"?\d+"?', lambda m: m.group(1) + '"' + size + '"', out)
        n += k
    return out, (n if out != fc_text else 0)


def verify_live(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_port(app_dir)
    base = "http://127.0.0.1:" + str(port)
    rc, _, err = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=60.0)
    if rc != 0:
        raise RuntimeError("Neustart " + DASH_SERVICE + " fehlgeschlagen: " + err.strip()[:200])
    t0 = time.monotonic()
    ok = False
    while time.monotonic() - t0 < 120.0:
        code, body = _http_get(base + "/", timeout=25.0)
        if code == 200 and len(body) > 200:
            ok = True
            break
        time.sleep(1.5)
    boot = round(time.monotonic() - t0, 1)
    if not ok:
        raise RuntimeError("Dashboard auf Port %d nach 120 s nicht erreichbar" % port)
    eps = 0
    for ep in HEALTH_ENDPOINTS:
        code, _b = _http_get(base + ep, timeout=25.0)
        if code != 200:
            raise RuntimeError("Endpunkt %s lieferte HTTP %d" % (ep, code))
        eps += 1
    alfa = "nicht vorhanden"
    rc_l, out_l, _ = _run_cmd(["systemctl", "list-unit-files", ALFA_SERVICE + ".service", "--no-legend"], timeout=10.0)
    if rc_l == 0 and out_l.strip():
        _rc, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
        alfa = out_a.strip() or "unbekannt"
        if alfa != "active":
            raise RuntimeError(ALFA_SERVICE + " nicht aktiv (" + alfa + ")")
    rc_j, out_j, _ = _run_cmd(["journalctl", "-u", DASH_SERVICE, "--since", "@" + str(since_epoch), "--no-pager", "-q"], timeout=20.0)
    tb = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tb:
        raise RuntimeError("%d Traceback(s) im Journal nach Neustart" % tb)
    return {"port": port, "boot_s": boot, "eps_ok": eps, "eps_total": len(HEALTH_ENDPOINTS), "alfa": alfa, "tracebacks": tb}


def apply(app_dir: str, backup_root: str, fc_path: str | None,
          verify: Callable[[str, int], dict[str, Any]], restart_on_rollback: bool = True) -> tuple[int, dict[str, Any]]:
    since = int(time.time()) - 1
    wm = os.path.join(app_dir, "wetter_mos.py")
    if not os.path.isfile(wm):
        raise FileNotFoundError(wm + " nicht gefunden")
    targets = {"wetter_mos.py": wm}
    if fc_path and os.path.isfile(fc_path):
        targets["fullcheck.sh"] = fc_path
    bdir = os.path.join(backup_root, MARKER + "-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(bdir, exist_ok=True)
    _chown(backup_root)
    _chown(bdir)
    for name, p in targets.items():
        shutil.copy2(p, os.path.join(bdir, name))
        _chown(os.path.join(bdir, name))
    try:
        old = _read_text(wm)
        new, n = patch_wetter_mos(old)
        if new != old:
            _atomic_write(wm, new)
        py_compile.compile(wm, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + ".pyc"))
        fc_n = 0
        if "fullcheck.sh" in targets:
            fc_old = _read_text(fc_path)
            fc_new, fc_n = update_fullcheck(fc_old, wm)
            if fc_new != fc_old:
                _atomic_write(fc_path, fc_new)
        info = verify(app_dir, since)
        info.update({"replacements": n, "fc_pins": fc_n, "backup": bdir,
                     "rings": "/".join(str(r) for r in (rings_of(_read_text(wm)) or ()))})
        return 0, info
    except Exception as exc:
        print("FEHLER %s: %s -> Rollback aus %s" % (MARKER, exc, bdir), file=sys.stderr)
        try:
            for name, p in targets.items():
                src = os.path.join(bdir, name)
                if os.path.isfile(src):
                    shutil.copy2(src, p)
                    _chown(p)
            if restart_on_rollback:
                _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=60.0)
        except Exception as rb:
            print("ROLLBACK-FEHLER: " + str(rb), file=sys.stderr)
        return 1, {"error": str(exc)}


def _simulate(rings: tuple[int, ...], dists: list[float]) -> list[int]:
    """Bildet die unveraenderte Ring-Logik aus wetter_mos.py nach."""
    sent: set[int] = set()
    pushes: list[int] = []
    for d in dists:
        erreicht = [r for r in rings if d <= r]
        neu = [r for r in erreicht if r not in sent]
        if neu:
            pushes.append(min(neu))
            for r in erreicht:
                sent.add(r)
    return pushes


def run_selftest() -> int:
    res = {"ok": 0, "fail": 0}

    def chk(cond: bool, msg: str) -> None:
        if cond:
            res["ok"] += 1
        else:
            res["fail"] += 1
            print("FAIL: " + msg)

    try:
        here = os.path.dirname(os.path.abspath(__file__))
        src = None
        for c in (os.path.join(here, "kaeswasser-sync", "tree", "wetter_mos.py"),
                  os.path.join(here, "wetter_mos.py"), os.path.join(DEFAULT_APP_DIR, "wetter_mos.py")):
            if os.path.isfile(c):
                src = c
                break
        if src:
            orig = _read_text(src)
        else:
            orig = ('"""Test."""\nSONDE_RINGS_KM = (25, 15, 10, 5)\n'
                    'def f():\n    """4-Stufen-Landeprognose (25/15/10/5 km)."""\n'
                    '    # 4-Stufen-Ringe (25 / 15 / 10 / 5 km): bei Sprung nur innerster neuer Ring\n    return 1\n')
        print("selftest quelle: " + (src or "eingebaut"))
        chk(rings_of(orig) in ((25, 15, 10, 5), NEW_RINGS), "Ausgangsstand erkannt")
        p1, n1 = patch_wetter_mos(orig)
        chk(rings_of(p1) == NEW_RINGS, "neue Stufen 40/30/20/10/5")
        chk("(25, 15, 10, 5)" not in p1 and "25/15/10/5" not in p1 and "25 / 15" not in p1, "keine alten Ringwerte mehr")
        p2, n2 = patch_wetter_mos(p1)
        chk(p2 == p1 and n2 == 0, "idempotent")
        d_old = [l for l in orig.splitlines() if l not in p1.splitlines()]
        chk(len(d_old) == (3 if src else 3), "genau 3 geaenderte Zeilen (%d)" % len(d_old))
        chk(all(("SONDE_RINGS_KM" in l) or ("25" in l and "15" in l) for l in d_old), "nur Ringzeilen geaendert")
        if src:
            for tok in ("SONDE_END_ALT_M", "end_sent", "src_sonde", "sent_rings", "inner = min(neu)"):
                chk(orig.count(tok) == p1.count(tok), "Logik unveraendert: " + tok)
        try:
            compile(p1, "wetter_mos.py", "exec")
            chk(True, "")
        except SyntaxError as e:
            chk(False, "Syntax: " + str(e))
        chk(_simulate(NEW_RINGS, [60, 38, 33, 28, 18, 9, 4]) == [40, 30, 20, 10, 5], "Stufenfolge 40-30-20-10-5")
        chk(_simulate(NEW_RINGS, [50, 12, 3]) == [20, 5], "Sprung: nur innerster neuer Ring")
        chk(_simulate(NEW_RINGS, [45, 41]) == [], "ausserhalb 40 km keine Meldung")
        chk(_simulate(NEW_RINGS, [39, 39, 38]) == [40], "jeder Ring nur einmal")
        try:
            patch_wetter_mos("X = 1\n")
            chk(False, "unbekannter Stand muss abbrechen")
        except RuntimeError:
            chk(True, "")
        # Port-Regeln
        with tempfile.TemporaryDirectory() as td:
            chk(_read_port(td) == 5000, "Port Standard 5000")
            with open(os.path.join(td, "config.py"), "w") as fh:
                fh.write("PORT = 8080\n")
            chk(_read_port(td) == 5000, "Port nie 8080")
            with open(os.path.join(td, "config.py"), "w") as fh:
                fh.write("PORT = 5123\n")
            chk(_read_port(td) == 5123, "Port aus config.py")
        # Apply + Rollback in Sandbox
        with tempfile.TemporaryDirectory() as td:
            app = os.path.join(td, "prepper-dashboard")
            os.makedirs(app)
            wm = os.path.join(app, "wetter_mos.py")
            with open(wm, "w", encoding="utf-8") as fh:
                fh.write(orig)
            os.chmod(wm, 0o640)
            fc = os.path.join(td, "fullcheck.sh")
            fc_txt = '#!/bin/bash\nREFS=( "dashboard.py:abcdef12" "wetter_mos.py:0123456789abcdef" )\n'
            with open(fc, "w") as fh:
                fh.write(fc_txt)
            chk(_find_fullcheck(app) == fc, "_find_fullcheck: Elternverzeichnis zuerst")
            ok_v = lambda a, s: {"port": 5000, "boot_s": 0.0, "eps_ok": 8, "eps_total": 8, "alfa": "active", "tracebacks": 0}
            rc, info = apply(app, os.path.join(td, "bk"), fc, ok_v, restart_on_rollback=False)
            chk(rc == 0 and info.get("rings") == "40/30/20/10/5", "Apply ok")
            chk(oct(os.stat(wm).st_mode & 0o777) == oct(0o640), "Rechte erhalten")
            chk(("wetter_mos.py:" + _sha256_file(wm)[:16]) in _read_text(fc), "fullcheck-Pin aktualisiert")
            chk("dashboard.py:abcdef12" in _read_text(fc), "fremde Pins unberuehrt")
            s1 = (_read_text(wm), _read_text(fc))
            rc2, info2 = apply(app, os.path.join(td, "bk"), fc, ok_v, restart_on_rollback=False)
            chk(rc2 == 0 and (_read_text(wm), _read_text(fc)) == s1 and info2.get("replacements") == 0, "zweimal angewendet = gleicher Stand")
            # Rollback-Test vom Originalstand
            with open(wm, "w", encoding="utf-8") as fh:
                fh.write(orig)
            with open(fc, "w") as fh:
                fh.write(fc_txt)

            def bad_v(a: str, s: int) -> dict[str, Any]:
                raise RuntimeError("simulierter Healthcheck-Fehler")
            rc3, _ = apply(app, os.path.join(td, "bk"), fc, bad_v, restart_on_rollback=False)
            chk(rc3 == 1, "Fehler erkannt")
            chk(_read_text(wm) == orig and _read_text(fc) == fc_txt, "Rollback stellt Original her")
            chk(len(os.listdir(os.path.join(td, "bk"))) >= 1, "Backup angelegt")
    except Exception as exc:
        res["fail"] += 1
        print("FAIL: Ausnahme im Selbsttest: %s: %s" % (type(exc).__name__, exc))
    print("SELFTEST %s: %d/%d bestanden" % (MARKER, res["ok"], res["ok"] + res["fail"]))
    return 0 if res["fail"] == 0 else 1


def main() -> int:
    try:
        ap = argparse.ArgumentParser(description="Sonden-Stufen 40/30/20/10/5 km")
        ap.add_argument("--selftest", action="store_true")
        ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
        ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
        a = ap.parse_args()
        if a.selftest:
            return run_selftest()
        app = os.path.abspath(a.app_dir)
        rc, info = apply(app, a.backup_root, _find_fullcheck(app), verify_live)
        if rc != 0:
            return rc
        print("OK %s: port=%s, boot=%ss, endpoints=%d/%d(200), rings=%s km, replacements=%d, fullcheck_pins=%d, alfa=%s, tracebacks=%d" % (
            MARKER, info["port"], info["boot_s"], info["eps_ok"], info["eps_total"], info["rings"],
            info["replacements"], info["fc_pins"], info["alfa"], info["tracebacks"]))
        return 0
    except Exception as exc:
        print("FEHLER %s: %s" % (MARKER, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
