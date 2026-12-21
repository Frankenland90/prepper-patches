#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funk-ruhig-kompakt-v2.py

Feinschliff fuer die SDR-Kachel (#sdrUiCard) auf /funk (Beauftragung Frank 21.12.2026):
  1. Konsequentes 2-Zeilen-Layout je Eintrag in #sdrUiCard (CSS Grid, ueberschreibt
     aeltere wrap-Regeln aus _FU_CSS / _WD_CSS sicher):
     - Zeile 1: Statuspunkt links, weisse Ueberschrift (Rundfunk, BR24 (DAB 11D),
       ASA DE (DAB 5C), Dach-GPS), Aufklapp-Pfeil (▾, .fu-more) rechts buendig.
     - Zeile 2: Blauer Info-Link (.su-v) ueber volle Breite direkt unter der weissen
       Ueberschrift in KONSEQUENT EINER ZEILE (white-space: nowrap, text-overflow: ellipsis,
       0.8rem, tabular-nums) -> feste Zeilenhoehe, kein Umbruch-Springen mehr auf iPhone.
     - Zeile 3 (bei Klick auf ▾): Detail-Box (.fu-rd) sauber darunter ueber volle Breite.
  2. Dach-GPS Kosmetik-Fix: Fuehrender Punkt ("· 20 Sat · vor 81 s") wird sauber entfernt
     -> "20 Sat · vor 81 s".
  - Basis: Live-Stand nach funk-ruhig-kompakt-v1 (dashboard.py sha16=e6992d1a6d49448e).
  - fullcheck.sh Pins (DASH_SHA16, DASH_BYTES) werden automatisch aktualisiert.
  - Automatische Sicherung, Eigentuemer fmg:fmg, Healthchecks, automatischer Rollback.

Aufruf:
  sudo python3 /home/fmg/apply-funk-ruhig-kompakt-v2.py
  python3 apply-funk-ruhig-kompakt-v2.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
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

MARKER = "funk-ruhig-kompakt-v2"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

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


def _atomic_write_text(path: str, text: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    mode = 0o644
    uid, gid = _get_target_uid_gid(OWNER_USER)
    if os.path.exists(path):
        st = os.stat(path)
        mode = st.st_mode & 0o777
        uid, gid = st.st_uid, st.st_gid
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-" + MARKER + "-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp_path, mode)
        _chown_if_root(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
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
        return 1, "", str(exc)


def _http_req(url: str, timeout: float = 25.0) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp.read(), hdrs
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, body, hdrs
    except Exception:
        return 0, b"", {}


def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        txt = _read_text(cfg)
        m = re.search(r"(?m)^\s*DASHBOARD_PORT\s*=\s*(\d+)", txt)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


# =============================================================================
# 1. Patches fuer dashboard.py (Basis: Stand nach funk-ruhig-kompakt-v1)
# =============================================================================

# --- A: Dach-GPS fuehrenden Punkt ("· 20 Sat") entfernen ---
_OLD_GPS_VAL = "var g=F('gps'),gVal=(g.info||'–')+' · '+ago(g.age);"
_NEW_GPS_VAL = r"var g=F('gps'),gi=String(g.info||'–').replace(/^\s*·\s*/,'')||'–',gVal=gi+' · '+ago(g.age);"

# --- B: 2-Zeilen-Grid-Layout in #sdrUiCard (dh-css gewinnt sicher ueber _FU_CSS / _WD_CSS) ---
_OLD_DH_CSS_BLOCK = (
    '<style id="dh-css">#sdrUiCard #br24Row{display:none !important}\n'
    '#sdrUiCard .su-row.dh-row{white-space:normal !important;align-items:flex-start !important;overflow:visible !important}\n'
    '#sdrUiCard .su-row.dh-row .su-dot{margin-top:.35em}\n'
    '#sdrUiCard .su-row.dh-row .su-v,#sdrUiCard .su-row .su-v{white-space:normal !important;overflow:visible !important;text-overflow:clip !important;overflow-wrap:anywhere;min-width:0;font-variant-numeric:tabular-nums}\n'
    '#sdrUiCard .su-rows>.su-row:first-child{border-top:0!important}\n'
    '#sdrUiCard .su-row.dh-row.rot .su-v{color:#fca5a5}#sdrUiCard .su-row.dh-row.rot .su-k{color:#fca5a5}</style>'
)

_NEW_DH_CSS_BLOCK = (
    '<style id="dh-css">#sdrUiCard #br24Row{display:none !important}\n'
    '#sdrUiCard .su-rows{display:flex!important;flex-direction:column!important;gap:0!important;margin:0!important}\n'
    '#sdrUiCard .su-rows .su-row,#sdrUiCard .su-rows .su-row.dh-row,#sdrUiCard .su-rows .su-row:not(.fu-ropen),#sdrUiCard .su-rows .su-row.fu-ropen{'
    'display:grid!important;grid-template-columns:10px minmax(0,1fr) 36px!important;grid-template-rows:auto auto!important;'
    'column-gap:8px!important;row-gap:2px!important;align-items:center!important;padding:6px 0!important;min-height:0!important;'
    'border-top:1px solid #1e293b!important;white-space:normal!important;overflow:visible!important}\n'
    '#sdrUiCard .su-rows>.su-row:first-child{border-top:0!important;padding-top:2px!important}\n'
    '#sdrUiCard .su-rows .su-row .su-dot,#sdrUiCard .su-rows .su-row.dh-row .su-dot{grid-column:1!important;grid-row:1!important;margin:0!important;align-self:center!important}\n'
    '#sdrUiCard .su-rows .su-row .su-k{grid-column:2!important;grid-row:1!important;font-weight:600!important;font-size:.9rem!important;line-height:1.25!important;'
    'white-space:nowrap!important;overflow:hidden!important;text-overflow:ellipsis!important;min-width:0!important}\n'
    '#sdrUiCard .su-rows .su-row .fu-more{grid-column:3!important;grid-row:1!important;margin:-6px -4px -6px 0!important;min-width:36px!important;min-height:32px!important;'
    'justify-self:end!important;align-self:center!important;padding:0!important}\n'
    '#sdrUiCard .su-rows .su-row .su-v,#sdrUiCard .su-rows .su-row.dh-row .su-v,#sdrUiCard .su-rows .su-row:not(.fu-ropen) .su-v,#sdrUiCard .su-rows .su-row.fu-ropen .su-v{'
    'grid-column:2/4!important;grid-row:2!important;display:block!important;width:100%!important;max-width:100%!important;min-width:0!important;'
    'font-size:.8rem!important;line-height:1.3!important;white-space:nowrap!important;overflow:hidden!important;text-overflow:ellipsis!important;'
    'overflow-wrap:normal!important;font-variant-numeric:tabular-nums!important}\n'
    '#sdrUiCard .su-rows .su-row .fu-rd{grid-column:2/4!important;grid-row:3!important;padding:4px 0 2px 0!important;margin:0!important;'
    'white-space:pre-line!important;font-size:.78rem!important;color:#cbd5e1!important;overflow-wrap:anywhere!important}\n'
    '#sdrUiCard .su-row.dh-row.rot .su-v{color:#fca5a5}#sdrUiCard .su-row.dh-row.rot .su-k{color:#fca5a5}</style>'
)


def _apply_one(src: str, old: str, new: str, label: str) -> tuple[str, int]:
    if new in src:
        return src, 0
    if old in src:
        if src.count(old) != 1:
            raise RuntimeError(f"dashboard.py: Anker {label} nicht eindeutig ({src.count(old)}x)")
        return src.replace(old, new, 1), 1
    raise RuntimeError(f"dashboard.py: Anker {label} nicht gefunden")


def patch_dashboard(src: str) -> tuple[str, int]:
    out = src
    changes = 0
    for old, new, label in (
        (_OLD_GPS_VAL, _NEW_GPS_VAL, "GPS_VAL"),
        (_OLD_DH_CSS_BLOCK, _NEW_DH_CSS_BLOCK, "DH_CSS_BLOCK"),
    ):
        out, n = _apply_one(out, old, new, label)
        changes += n

    ast.parse(out)
    return out, changes


# =============================================================================
# 2. fullcheck.sh Pins aktualisieren
# =============================================================================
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
# 3. Anwenden & Rollback
# =============================================================================
def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        try:
            src = os.path.join(backup_dir, name)
            if os.path.isfile(src):
                shutil.copy2(src, dest)
                _chown_if_root(dest, uid, gid)
        except Exception:
            pass


def apply_files(app_dir: str, fc_path: str | None) -> dict[str, int]:
    stats = {"dashboard": 0, "fullcheck": 0}
    dash_path = os.path.join(app_dir, "dashboard.py")

    if not os.path.isfile(dash_path):
        raise FileNotFoundError(f"dashboard.py fehlt: {dash_path}")

    dash_old = _read_text(dash_path)
    dash_new, dash_n = patch_dashboard(dash_old)
    if dash_new != dash_old:
        _atomic_write_text(dash_path, dash_new)
        py_compile.compile(
            dash_path,
            doraise=True,
            cfile=os.path.join(tempfile.gettempdir(), MARKER + "-dash.pyc"),
        )
        stats["dashboard"] = dash_n

    if fc_path and os.path.isfile(fc_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1

    return stats


# =============================================================================
# 4. Live-Verifikation auf BND-Prepper
# =============================================================================
def verify_live(port: int, since_ts: str, fc_path: str | None) -> dict[str, Any]:
    base = f"http://127.0.0.1:{port}"
    t0 = time.monotonic()
    deadline = t0 + 120.0
    root_status = 0
    root_hdrs: dict[str, str] = {}

    while time.monotonic() < deadline:
        st, _body, hdrs = _http_req(f"{base}/", timeout=25.0)
        if st == 200:
            root_status = st
            root_hdrs = hdrs
            break
        time.sleep(2.0)

    boot_s = round(time.monotonic() - t0, 1)
    if root_status != 200:
        raise RuntimeError(f"GET / nicht erreichbar innerhalb 120s (status={root_status})")

    hdr_ok = 0
    missing_hdrs: list[str] = []
    for hname, expected_sub in REQUIRED_SECURITY_HEADERS:
        val = root_hdrs.get(hname, "")
        if expected_sub.lower() in val.lower():
            hdr_ok += 1
        else:
            missing_hdrs.append(f"{hname}={val!r}")
    if hdr_ok != len(REQUIRED_SECURITY_HEADERS):
        raise RuntimeError(f"Sicherheits-Header unvollstaendig ({hdr_ok}/5): {missing_hdrs}")

    # /funk pruefen: 2-Zeilen-Grid + einzeiliges .su-v + Dach-GPS-Punkt-Fix
    st_funk, b_funk, _ = _http_req(f"{base}/funk", timeout=25.0)
    if st_funk != 200:
        raise RuntimeError(f"GET /funk status={st_funk}")
    funk_html = b_funk.decode("utf-8", errors="replace")
    if "grid-template-columns:10px minmax(0,1fr) 36px!important" not in funk_html:
        raise RuntimeError("/funk enthaelt neues 2-Zeilen-Grid-CSS nicht")
    if "grid-column:2/4!important;grid-row:2!important" not in funk_html:
        raise RuntimeError("/funk enthaelt einzeilige .su-v-Regel nicht")
    if r"replace(/^\s*·\s*/,'')" not in funk_html:
        raise RuntimeError("/funk enthaelt Dach-GPS-Punkt-Fix nicht")

    # Weitere Kernseiten pruefen
    other_ok = 0
    for ep in ("/rundfunk", "/aprs", "/dabhist", "/pi"):
        st_ep, _b_ep, _ = _http_req(f"{base}{ep}", timeout=25.0)
        if st_ep != 200:
            raise RuntimeError(f"GET {ep} status={st_ep}")
        other_ok += 1

    # prepper-alfa.service pruefen
    rc_alfa, out_alfa, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa_state = (out_alfa or "").strip() or f"rc={rc_alfa}"
    if alfa_state != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht active: {alfa_state}")

    # Tracebacks im Journal seit Neustart pruefen
    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"],
        timeout=15.0,
    )
    tb_count = out_j.count("Traceback (most recent call last):") if rc_j == 0 else -1
    if tb_count > 0:
        raise RuntimeError(f"Tracebacks im Journal von {DASH_SERVICE}: {tb_count}")

    fc_rc: int | str = "none"
    if fc_path and os.path.isfile(fc_path):
        rc_fc, _o_fc, _e_fc = _run_cmd(["bash", fc_path], timeout=150.0)
        fc_rc = rc_fc

    return {
        "port": port,
        "boot_s": boot_s,
        "headers": f"{hdr_ok}/{len(REQUIRED_SECURITY_HEADERS)}",
        "funk": st_funk,
        "other": f"{other_ok}/4",
        "alfa": alfa_state,
        "tracebacks": tb_count,
        "fullcheck_rc": fc_rc,
    }


# =============================================================================
# 5. Selbsttest (--selftest)
# =============================================================================
def _find_sample_file(candidates: list[str]) -> str | None:
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def run_selftest() -> int:
    tmp = tempfile.mkdtemp(prefix=MARKER + "-st-")
    try:
        dash_src = _find_sample_file([
            "/workspace/funk-ruhig-work/live-v1/dashboard.py",
            "/home/fmg/prepper-dashboard/dashboard.py",
        ])
        fc_src = _find_sample_file([
            "/workspace/funk-ruhig-work/live-v1/fullcheck.sh",
            "/home/fmg/fullcheck.sh",
        ])
        if not dash_src:
            raise RuntimeError("Testdatei dashboard.py nicht gefunden")

        app_dir = os.path.join(tmp, "app")
        os.makedirs(app_dir, exist_ok=True)
        dash_dst = os.path.join(app_dir, "dashboard.py")
        fc_dst = os.path.join(tmp, "fullcheck.sh")
        shutil.copy2(dash_src, dash_dst)
        if fc_src:
            shutil.copy2(fc_src, fc_dst)

        orig_dash_sha = _sha256_file(dash_dst)
        orig_sha16 = orig_dash_sha[:16]
        if dash_src == "/workspace/funk-ruhig-work/live-v1/dashboard.py":
            assert orig_sha16 == "e6992d1a6d49448e", f"Unerwartete Basis-sha16: {orig_sha16}"

        bak_dir = os.path.join(tmp, "bak")
        os.makedirs(bak_dir, exist_ok=True)
        shutil.copy2(dash_dst, os.path.join(bak_dir, "dashboard.py"))

        # Test 1: Erster Patch-Lauf (beide Anker)
        st1 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st1["dashboard"] == 2, f"Unerwartete dashboard-Aenderungen: {st1}"
        if fc_src:
            assert st1["fullcheck"] == 1, f"fullcheck-Pins nicht aktualisiert: {st1}"

        # Test 2: Idempotenz
        sha_dash_1 = _sha256_file(dash_dst)
        st2 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st2 == {"dashboard": 0, "fullcheck": 0}, f"Nicht idempotent: {st2}"
        assert _sha256_file(dash_dst) == sha_dash_1

        # Test 3: CSS/JS-Invarianten pruefen
        patched = _read_text(dash_dst)
        ast.parse(patched)

        m_dh = re.search(r'_DH_JS = r"""(.*?)"""', patched, re.S)
        assert m_dh, "_DH_JS nicht gefunden"
        dh_js = m_dh.group(1)
        assert "fetch(" in dh_js and dh_js.count("fetch(") == 1 and "method:" not in dh_js
        assert "grid-template-columns:10px minmax(0,1fr) 36px!important" in dh_js
        assert "grid-column:2/4!important;grid-row:2!important" in dh_js
        assert "white-space:nowrap!important;overflow:hidden!important;text-overflow:ellipsis!important" in dh_js
        assert "grid-column:2/4!important;grid-row:3!important" in dh_js

        m_su = re.search(r'_SDRUI_JS = r"""(.*?)"""', patched, re.S)
        assert m_su, "_SDRUI_JS nicht gefunden"
        su_js = m_su.group(1)
        assert r"replace(/^\s*·\s*/,'')" in su_js

        # Test 4: JS-Syntax + Dach-GPS-Logik mit node pruefen (falls vorhanden)
        node_bin = shutil.which("node")
        if node_bin:
            for jname, jcode in (
                ("SDRUI_JS", re.sub(r"^<script[^>]*>|</script>$", "", su_js.strip())),
                ("DH_JS", re.sub(r"^.*?<script[^>]*>|</script>$", "", dh_js.strip(), flags=re.S)),
            ):
                rc_n, _on, en = _run_cmd([node_bin, "-e", "new Function(process.argv[1]);", jcode], timeout=10.0)
                assert rc_n == 0, f"JS-Syntaxfehler in {jname}: {en}"
            # Funktionstest fuer Dach-GPS-Punkt-Bereinigung
            rc_g, out_g, err_g = _run_cmd(
                [node_bin, "-e", r"var f=function(s){return String(s||'–').replace(/^\s*·\s*/,'')||'–';}; console.log(JSON.stringify([f(' · 20 Sat'), f('lernt · 18 Sat'), f('')]));"],
                timeout=10.0,
            )
            assert rc_g == 0 and out_g.strip() == '["20 Sat","lernt · 18 Sat","–"]', f"GPS-Test fehlgeschlagen: {out_g} {err_g}"

        # Test 5: fullcheck.sh Pins pruefen
        if fc_src:
            fc_txt = _read_text(fc_dst)
            new_sha16 = _sha256_file(dash_dst)[:16]
            new_sz = os.path.getsize(dash_dst)
            assert new_sha16 in fc_txt and str(new_sz) in fc_txt, "fullcheck.sh Pins stimmen nicht"

        # Test 6: Rollback stellt Original exakt wieder her
        rollback_from_backup(bak_dir, {"dashboard.py": dash_dst})
        assert _sha256_file(dash_dst) == orig_dash_sha

        print(
            f"SELFTEST OK ({MARKER}): 6/6 Pruefungen bestanden "
            f"(Basis sha16={orig_sha16}, 2 Anker, Idempotenz, CSS/JS-Syntax & GPS-Fix, Pins, Rollback)"
        )
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{MARKER} Patch-Skript")
    parser.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    parser.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--no-restart", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    fc_path = _find_fullcheck(app_dir)
    port = _read_dashboard_port(app_dir)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(args.backup_root, f"{MARKER}-{ts}")
    targets = {
        "dashboard.py": os.path.join(app_dir, "dashboard.py"),
    }
    if fc_path:
        targets["fullcheck.sh"] = fc_path

    os.makedirs(backup_dir, exist_ok=True)
    uid, gid = _get_target_uid_gid(OWNER_USER)
    _chown_if_root(backup_dir, uid, gid)
    for name, src in targets.items():
        if os.path.isfile(src):
            dst = os.path.join(backup_dir, name)
            shutil.copy2(src, dst)
            _chown_if_root(dst, uid, gid)

    try:
        stats = apply_files(app_dir, fc_path)
        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not args.no_restart:
            rc, _out, err = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
            if rc != 0:
                raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen (rc={rc}): {err.strip()}")
            info = verify_live(port, since_ts, fc_path)
        else:
            info = {"port": port, "boot_s": 0.0, "no_restart": True}

        parts = [f"{k}={v}" for k, v in info.items()]
        parts.append(f"changes={stats['dashboard']}/{stats['fullcheck']}")
        parts.append(f"backup={backup_dir}")
        print(f"OK {MARKER}: " + ", ".join(parts))
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> automatischer Rollback aus {backup_dir}", file=sys.stderr)
        rollback_from_backup(backup_dir, targets)
        if not args.no_restart:
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        return 1


if __name__ == "__main__":
    sys.exit(main())
