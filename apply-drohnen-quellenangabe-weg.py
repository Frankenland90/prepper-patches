#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-drohnen-quellenangabe-weg.py

Entfernt jede Quellenangabe (Leaflet-Attribution) von der Karte auf /drohnen.
Auf ausdruecklichen Wunsch von Frank (20.12.2026), trotz Hinweis auf dl-de/by-2-0.

Aenderungen (nur drohnen_page.py):
  - L.map("drMap", ...): attributionControl true -> false
  - attribution-Optionen der Online-OSM- und der lokalen BKG-Ebene entfernt,
    ebenso die Variable localBkgAttr
  - CSS-Sicherung: #drMap .leaflet-control-attribution{display:none!important}
Unveraendert: Online-OSM-Ebene, lokale Kacheln, Download, CSP, 5/5 Header,
Kosmetik, /karte, tiles/status-API. fullcheck.sh: Pins aus dashboard.py
abgleichen (drohnen_page.py ist nicht gepinnt).

Aufruf:
  sudo python3 /home/fmg/apply-drohnen-quellenangabe-weg.py
  python3 apply-drohnen-quellenangabe-weg.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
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

MARKER = "drohnen-quellenangabe-weg"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"
OSM_TILE_HOST = "https://tile.openstreetmap.org"

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("content-security-policy", "default-src 'self'"),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "SAMEORIGIN"),
    ("referrer-policy", "same-origin"),
    ("permissions-policy", "camera=()"),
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
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    mode = None
    try:
        mode = os.stat(path).st_mode & 0o7777
    except OSError:
        mode = None
    fd, tmp_path = tempfile.mkstemp(prefix=".patch_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        if owner:
            uid, gid = _get_target_uid_gid(owner)
            _chown_if_root(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    seen: set[str] = set()
    for path in candidates:
        ap = os.path.abspath(path)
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
            text = _read_text(cfg)
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)\b", text)
            if m:
                port = int(m.group(1))
                if 1 <= port <= 65535 and port not in (8000, 8080):
                    return port
    except Exception:
        pass
    return 5000


def _http_req(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 25.0,
) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp.read(), hdrs
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), body, hdrs
    except Exception:
        return 0, b"", {}



def update_fullcheck_pins(fc_text: str, dash_path: str) -> str:
    sha16 = _sha256_file(dash_path)[:16]
    size = os.path.getsize(dash_path)
    out = re.sub(
        r'(?m)^DASH_SHA16="\$\{FC_DASH_SHA16:-[^}]*\}"',
        lambda _m: 'DASH_SHA16="$' + "{FC_DASH_SHA16:-" + sha16 + '}"',
        fc_text,
    )
    out = re.sub(r'(?m)^DASH_SHA16="[0-9a-fA-F]+"', lambda _m: f'DASH_SHA16="{sha16}"', out)
    out = re.sub(
        r'(?m)^DASH_BYTES="\$\{FC_DASH_BYTES:-[^}]*\}"',
        lambda _m: 'DASH_BYTES="$' + "{FC_DASH_BYTES:-" + str(size) + '}"',
        out,
    )
    out = re.sub(r"(?m)^DASH_BYTES=[0-9]+", lambda _m: f"DASH_BYTES={size}", out)
    return out


# =============================================================================
# 4. Anwenden & Rollback
# =============================================================================
def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        src = os.path.join(backup_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dest)
            _chown_if_root(dest, uid, gid)



# =============================================================================
# drohnen_page.py: Quellenangabe entfernen
# =============================================================================
CSS_ANCHOR = "@media (max-width:600px){#drMap{height:340px}}"
CSS_RULE = "#drMap .leaflet-control-attribution{display:none!important}"
ATTR_LINE_RES = (
    re.compile(r'(?m)^[ \t]*var localBkgAttr = [^\n]*;[ \t]*\n'),
    re.compile(r'(?m)^[ \t]*attribution:\s*localBkgAttr,[ \t]*\n'),
    re.compile(r'(?m)^[ \t]*attribution:\s*"© OpenStreetMap",[ \t]*\n'),
    re.compile(r'(?m)^[ \t]*attribution:\s*"Offline-Kacheln \(OSM lokal\)",[ \t]*\n'),
)


def _map_block_span(text: str) -> tuple[int, int]:
    i = text.find('L.map("drMap"')
    if i < 0:
        raise RuntimeError('drohnen_page.py Anker nicht gefunden: L.map("drMap"')
    j = text.find("});", i)
    if j < 0 or j - i > 1500:
        raise RuntimeError("drohnen_page.py: Ende des L.map-Blocks nicht gefunden")
    return i, j


def patch_drohnen_page_py(text: str) -> tuple[str, int]:
    out = text
    changes = 0
    i, j = _map_block_span(out)
    block = out[i:j]
    if re.search(r"attributionControl:\s*false", block):
        pass
    elif re.search(r"attributionControl:\s*true", block):
        block = re.sub(r"attributionControl:\s*true", "attributionControl: false", block, count=1)
        out = out[:i] + block + out[j:]
        changes += 1
    elif re.search(r"zoomControl:\s*true", block):
        block = re.sub(r"zoomControl:\s*true", "zoomControl: true,\n    attributionControl: false", block, count=1)
        out = out[:i] + block + out[j:]
        changes += 1
    else:
        raise RuntimeError("drohnen_page.py: attributionControl/zoomControl im L.map-Block nicht gefunden")
    if CSS_RULE not in out:
        if CSS_ANCHOR not in out:
            raise RuntimeError("drohnen_page.py Anker nicht gefunden: #drMap-Mobil-CSS")
        out = out.replace(CSS_ANCHOR, CSS_ANCHOR + CSS_RULE, 1)
        changes += 1
    for rx in ATTR_LINE_RES:
        out, n = rx.subn("", out)
        changes += n
    if "localBkgAttr" in out:
        raise RuntimeError("drohnen_page.py: localBkgAttr noch referenziert")
    ast.parse(out)
    return out, changes


def apply_files(app_dir: str, fc_path: str | None) -> dict[str, int]:
    dash_path = os.path.join(app_dir, "dashboard.py")
    page_path = os.path.join(app_dir, "drohnen_page.py")
    stats = {"drohnen_page": 0, "fullcheck": 0}
    p_new, p_n = patch_drohnen_page_py(_read_text(page_path))
    if p_n:
        _atomic_write_text(page_path, p_new)
        py_compile.compile(page_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + "-page.pyc"))
        stats["drohnen_page"] = p_n
    if fc_path and os.path.isfile(fc_path) and os.path.isfile(dash_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1
    return stats


def _tiles_download_running(base: str) -> bool:
    try:
        c, b, _ = _http_req(base + "/api/drohnen/tiles/status", timeout=25.0)
        if c == 200:
            return bool(json.loads(b.decode("utf-8")).get("running"))
    except Exception:
        pass
    return False


def verify_live_dashboard(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"
    was_running = _tiles_download_running(base)
    rc_r, _, err_r = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
    if rc_r != 0:
        raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err_r.strip()[:250]}")
    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, b, _h = _http_req(base + "/", timeout=25.0)
        if code == 200 and len(b) > 200:
            boot_ok = True
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    code, body, hdrs = _http_req(base + "/drohnen", timeout=30.0)
    if code != 200:
        raise RuntimeError(f"/drohnen lieferte HTTP {code}")
    if b"cosmeticV1Css" not in body:
        raise RuntimeError("cosmeticV1Css fehlt auf /drohnen")
    if b'"X-Drohnen-Action": "1"' not in body:
        raise RuntimeError("Button-Header fuer Kachel-Download fehlt auf /drohnen")
    if b"https://tile.openstreetmap.org/{z}/{x}/{y}.png" not in body:
        raise RuntimeError("Online-OSM-Ebene fehlt auf /drohnen")
    if b"/static/drohnen-tiles/{z}/{x}/{y}.png" not in body:
        raise RuntimeError("Lokale Kachel-Ebene fehlt auf /drohnen")
    if b"attributionControl: false" not in body or CSS_RULE.encode() not in body:
        raise RuntimeError("Quellenangabe auf /drohnen nicht abgeschaltet")
    if b"localBkgAttr" in body or "© OpenStreetMap".encode() in body:
        raise RuntimeError("Quellenangabe-Text noch auf /drohnen")

    csp = hdrs.get("content-security-policy", "")
    m = re.search(r"img-src([^;]*)", csp)
    if OSM_TILE_HOST not in (m.group(1).split() if m else []):
        raise RuntimeError("CSP img-src auf /drohnen ohne " + OSM_TILE_HOST)
    missing = [h for h, exp in REQUIRED_SECURITY_HEADERS if exp not in hdrs.get(h, "")]
    if missing:
        raise RuntimeError("Fehlende Security-Header auf /drohnen: " + ", ".join(missing))

    c_st, b_st, _ = _http_req(base + "/api/drohnen/tiles/status", timeout=25.0)
    if c_st != 200:
        raise RuntimeError(f"GET /api/drohnen/tiles/status lieferte HTTP {c_st}")
    try:
        j_st = json.loads(b_st.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"tiles/status kein JSON: {exc}")

    c_ok, b_ok, _ = _http_req(
        base + "/api/drohnen/tiles/fetch", method="POST",
        headers={"Origin": base, "Referer": base + "/drohnen", "X-Drohnen-Action": "1",
                 "Content-Type": "application/json"},
        data=b'{"dry_run": true}', timeout=25.0)
    if c_ok != 200:
        raise RuntimeError(f"POST /api/drohnen/tiles/fetch (dry_run) lieferte HTTP {c_ok}")

    _rc, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa = out_a.strip() or "unknown"
    if alfa != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht aktiv ({alfa})")
    rc_j, out_j, _ = _run_cmd(["journalctl", "-u", DASH_SERVICE, "--since", f"@{since_epoch}", "--no-pager", "-q"], timeout=15.0)
    tracebacks = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tracebacks:
        raise RuntimeError(f"{tracebacks} Traceback(s) im Journal nach Neustart")
    fc_rc = -1
    fc = _find_fullcheck(app_dir)
    if fc:
        fc_rc, _o, _e = _run_cmd(["bash", fc], timeout=180.0)
    return {"port": port, "boot_s": boot_s, "headers_ok": len(REQUIRED_SECURITY_HEADERS),
            "alfa": alfa, "tracebacks": tracebacks, "was_running": was_running,
            "tiles": f"{j_st.get('present', '?')}/{j_st.get('total', '?')}",
            "fullcheck_rc": fc_rc}


# =============================================================================
# Selbsttest
# =============================================================================
def run_selftest() -> int:
    fails = 0

    def chk(cond: bool, msg: str) -> None:
        nonlocal fails
        print(("OK   " if cond else "FAIL ") + msg)
        if not cond:
            fails += 1

    ref = None
    for cand in ("/workspace/kaeswasser-pr-20261219/drohnen_page.py",):
        if os.path.isfile(cand):
            ref = cand
    try:
        with tempfile.TemporaryDirectory() as td:
            app = os.path.join(td, "app")
            os.makedirs(app)
            if ref:
                src = _read_text(ref)
                # Stand nach BKG-Patch simulieren
                src = src.replace('    attribution: "Offline-Kacheln (OSM lokal)",\n',
                                  '    attribution: localBkgAttr,\n', 1)
                src = src.replace('  L.tileLayer("/static/drohnen-tiles/',
                                  '  var localBkgAttr = (INIT.tiles && INIT.tiles.tile_attribution) || "Kartendarstellung: © BKG (2026) dl-de/by-2-0";\n  L.tileLayer("/static/drohnen-tiles/', 1)
            else:
                src = ('X = """\n' + CSS_ANCHOR + '\n  map = L.map("drMap", {\n    zoomControl: true,\n    attributionControl: true\n  });\n'
                       '  var localBkgAttr = (INIT.tiles && INIT.tiles.tile_attribution) || "x";\n'
                       '    attribution: "© OpenStreetMap",\n    attribution: localBkgAttr,\n"""\n')
            chk("localBkgAttr" in src and "attributionControl: true" in src, "Ausgangsstand mit Quellenangabe")
            page = os.path.join(app, "drohnen_page.py")
            with open(page, "w", encoding="utf-8") as fh:
                fh.write(src)
            with open(os.path.join(app, "dashboard.py"), "w", encoding="utf-8") as fh:
                fh.write("print(1)\n")
            fc = os.path.join(td, "fullcheck.sh")
            with open(fc, "w", encoding="utf-8") as fh:
                fh.write('DASH_SHA16="0000000000000000"\nDASH_BYTES=1\n')
            chk(_find_fullcheck(app) == fc, "_find_fullcheck findet fullcheck.sh")
            bdir = os.path.join(td, "bk")
            os.makedirs(bdir)
            targets = {"drohnen_page.py": page, "fullcheck.sh": fc}
            orig = {k: _sha256_file(v) for k, v in targets.items()}
            for k, v in targets.items():
                shutil.copy2(v, os.path.join(bdir, k))
            st = apply_files(app, fc)
            out = _read_text(page)
            chk(st["drohnen_page"] >= 4, f"drohnen_page geaendert ({st['drohnen_page']} Stellen)")
            chk("attributionControl: false" in out and "attributionControl: true" not in out, "attributionControl aus")
            chk(CSS_RULE in out, "CSS-Sicherung vorhanden")
            chk("localBkgAttr" not in out and "© OpenStreetMap" not in out and "OSM lokal" not in out, "keine Quellenangabe-Texte")
            if ref:
                chk("https://tile.openstreetmap.org/{z}/{x}/{y}.png" in out, "Online-OSM-Ebene erhalten")
                chk("/static/drohnen-tiles/{z}/{x}/{y}.png" in out, "Lokale Ebene erhalten")
                chk(out.count("L.tileLayer(") == src.count("L.tileLayer("), "Anzahl tileLayer gleich")
            ast.parse(out)
            chk(True, "drohnen_page.py syntaktisch ok")
            chk(st["fullcheck"] == 1 and _sha256_file(os.path.join(app, "dashboard.py"))[:16] in _read_text(fc), "fullcheck-Pins abgeglichen")
            after = {k: _sha256_file(v) for k, v in targets.items()}
            st2 = apply_files(app, fc)
            chk(st2 == {"drohnen_page": 0, "fullcheck": 0} and {k: _sha256_file(v) for k, v in targets.items()} == after, "Idempotenz")
            rollback_from_backup(bdir, targets)
            chk({k: _sha256_file(v) for k, v in targets.items()} == orig, "Rollback exakt")
            chk(_read_dashboard_port(app) == 5000, "Port-Default 5000")
            with open(os.path.join(app, "config.py"), "w") as fh:
                fh.write("PORT = 8080\n")
            chk(_read_dashboard_port(app) == 5000, "Port 8080 abgelehnt")
            chk(("referrer-policy", "same-origin") in REQUIRED_SECURITY_HEADERS, "Referrer-Policy same-origin erwartet")
    except Exception as exc:
        chk(False, f"Ausnahme: {type(exc).__name__}: {exc}")
    print(f"SELFTEST {'OK' if fails == 0 else 'FEHLER'} ({fails} Fehler)")
    return 0 if fails == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Patch: Quellenangabe von der Drohnen-Karte entfernen")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return run_selftest()
    app_dir = os.path.abspath(args.app_dir)
    fc_path = _find_fullcheck(app_dir)
    targets: dict[str, str] = {"drohnen_page.py": os.path.join(app_dir, "drohnen_page.py")}
    if fc_path:
        targets["fullcheck.sh"] = fc_path
    for name, path in targets.items():
        if not os.path.isfile(path):
            print(f"FEHLER {MARKER}: Zieldatei fehlt: {path}", file=sys.stderr)
            return 1
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(args.backup_root, f"{MARKER}-{ts}")
    uid, gid = _get_target_uid_gid(OWNER_USER)
    try:
        os.makedirs(backup_dir, exist_ok=True)
        _chown_if_root(args.backup_root, uid, gid)
        _chown_if_root(backup_dir, uid, gid)
        for name, src in targets.items():
            dst = os.path.join(backup_dir, name)
            shutil.copy2(src, dst)
            _chown_if_root(dst, uid, gid)
    except Exception as exc:
        print(f"FEHLER {MARKER}: Backup fehlgeschlagen: {exc}", file=sys.stderr)
        return 1
    since_epoch = int(time.time())
    try:
        apply_files(app_dir, fc_path)
        info = verify_live_dashboard(app_dir, since_epoch)
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> automatischer Rollback", file=sys.stderr)
        try:
            rollback_from_backup(backup_dir, targets)
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        except Exception as rb_exc:
            print(f"FEHLER {MARKER}: Rollback-Fehler: {rb_exc}", file=sys.stderr)
        return 1
    dl = "unterbrochen_neu_starten" if info["was_running"] else "nicht_aktiv"
    print(
        f"OK {MARKER}: port={info['port']}, boot={info['boot_s']}s, drohnen=200, quelle_weg=True, "
        f"osm_online=True, fetch_dry_run=200, cosmetic=True, headers={info['headers_ok']}/{info['headers_total'] if 'headers_total' in info else 5}, "
        f"alfa={info['alfa']}, tracebacks={info['tracebacks']}, kacheln={info['tiles']}, download={dl}, "
        f"fullcheck_rc={info['fullcheck_rc']}, backup={backup_dir}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FEHLER {MARKER}: unerwarteter Fehler: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
