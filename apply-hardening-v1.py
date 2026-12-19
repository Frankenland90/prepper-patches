#!/usr/bin/env python3
"""
apply-hardening-v1.py - KRITIS-Abschluss-Haertung fuer BND-Prepper (hardening-v1)

Inhalte (ohne Firewall-Aenderungen):
  1. Security- & CSP-Header in dashboard.py (after_request-Hook, nicht-brechend, idempotent)
  2. Dateirechte-Haertung im Projektverzeichnis (mit Backup-Manifest fuer exakten chmod-Rollback)
  3. logrotate.service-Fix fuer /etc/logrotate.d/icecast2 (Reload nur wenn icecast2.service aktiv)
  4. fullcheck.sh-Pin-Update (DASH_SHA16/DASH_BYTES), Live-Healthcheck (12/12 + 5/5 Header + ALFA + 0 Tracebacks)
     sowie Live-Lauf von fullcheck.sh --no-color

Nutzung:
  sudo python3 /tmp/apply-hardening-v1.py
  python3 -W error /workspace/apply-hardening-v1.py --selftest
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
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

MARKER = "hardening-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DEFAULT_ICECAST_LOGROTATE = "/etc/logrotate.d/icecast2"
DASH_SERVICE = "prepper-dashboard.service"
ALFA_SERVICE = "prepper-alfa.service"
LOGROTATE_SERVICE = "logrotate.service"
TARGET_USER = "fmg"

DASH_BLOCK_START = "# ===== hardening-v1: Security- & CSP-Header (after_request, nicht-brechend) ====="
DASH_BLOCK_END = "# ===== /hardening-v1 ====="
ICECAST_MARKER = "# hardening-v1: safe reload only when icecast2.service is active"

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://*.tile.openstreetmap.org; "
    "font-src 'self' data:; "
    "media-src 'self' http: https: blob:; "
    "connect-src 'self' http: https:; "
    "frame-src 'self' http: https:; "
    "frame-ancestors 'self'; "
    "object-src 'none'; "
    "base-uri 'self'"
)

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(self), payment=()"),
    ("Content-Security-Policy", CSP_POLICY),
)

HEALTH_ENDPOINTS: tuple[str, ...] = (
    "/",
    "/wetter",
    "/pi",
    "/energie",
    "/umwelt",
    "/adsb",
    "/funk",
    "/drohnen",
    "/api/drohnen/live",
    "/api/drohnen/wlan",
    "/api/drohnen/wlan/passanten",
    "/api/system/sysupdate/status",
)

PROTECTED_ROOT_FILES: tuple[str, ...] = (
    "/etc/sudoers.d/prepper-sysupdate",
    "/usr/local/sbin/prepper-sysupdate.sh",
    "/usr/local/sbin/prepper-usb-guard",
)

DASH_HARDENING_BLOCK = f'''{DASH_BLOCK_START}
try:
    _HARDENING_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https://*.tile.openstreetmap.org; "
        "font-src 'self' data:; "
        "media-src 'self' http: https: blob:; "
        "connect-src 'self' http: https:; "
        "frame-src 'self' http: https:; "
        "frame-ancestors 'self'; "
        "object-src 'none'; "
        "base-uri 'self'"
    )
    _HARDENING_HEADERS = (
        ("X-Content-Type-Options", "nosniff"),
        ("X-Frame-Options", "SAMEORIGIN"),
        ("Referrer-Policy", "same-origin"),
        ("Permissions-Policy", "camera=(), microphone=(), geolocation=(self), payment=()"),
        ("Content-Security-Policy", _HARDENING_CSP),
    )

    def _hardening_sec_headers(resp):
        try:
            hdrs = getattr(resp, "headers", None)
            if hdrs is not None:
                for _hk, _hv in _HARDENING_HEADERS:
                    hdrs.setdefault(_hk, _hv)
                if hdrs.get("Content-Security-Policy-Report-Only") == "default-src 'self'":
                    hdrs.pop("Content-Security-Policy-Report-Only", None)
        except Exception as _he:
            print("hardening-v1 headers:", type(_he).__name__, flush=True)
        return resp

    if "app" in globals() and hasattr(app, "after_request_funcs"):
        _hl = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(f, "__name__", "") == "_hardening_sec_headers" for f in _hl):
            _hl.insert(0, _hardening_sec_headers)
        print("hardening-v1 aktiv: 5 Security-/CSP-Header", flush=True)
except Exception as _hard_e:
    print("hardening-v1 FEHLER:", type(_hard_e).__name__, _hard_e, flush=True)
{DASH_BLOCK_END}
'''


# =============================================================================
# Hilfsfunktionen
# =============================================================================
def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _get_target_uid_gid(user: str) -> tuple[int | None, int | None]:
    try:
        pw = pwd.getpwnam(user)
        return pw.pw_uid, pw.pw_gid
    except KeyError:
        return None, None


def _chown_if_root(path: str, uid: int | None, gid: int | None) -> None:
    if os.geteuid() != 0 or uid is None or gid is None:
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


def _atomic_write_text(path: str, content: str, mode: int, owner: str | None = None) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    if owner == "root":
        _chown_if_root(tmp, 0, 0)
    elif owner:
        uid, gid = _get_target_uid_gid(owner)
        _chown_if_root(tmp, uid, gid)
    os.replace(tmp, path)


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
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        err = exc.stderr if isinstance(exc.stderr, str) else ""
        return 124, out, f"timeout after {timeout}s: {err}"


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
    if os.path.isfile(cfg):
        try:
            txt = _read_text(cfg)
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)", txt)
            if m:
                port = int(m.group(1))
                if 1 <= port <= 65535:
                    return port
        except Exception:
            pass
    return 5000


def _http_get(url: str, timeout: float = 20.0) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp.read(), hdrs
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), exc.read(), hdrs
    except Exception:
        return 0, b"", {}


# =============================================================================
# 1. dashboard.py patchen (Security- & CSP-Header)
# =============================================================================
def patch_dashboard_py(text: str) -> str:
    """Fuegt den hardening-v1 Security-/CSP-Header-Block idempotent vor if __name__ == '__main__': ein."""
    block = DASH_HARDENING_BLOCK.strip("\n") + "\n"
    existing = re.compile(
        re.escape(DASH_BLOCK_START) + r".*?" + re.escape(DASH_BLOCK_END) + r"\n?",
        re.DOTALL,
    )
    if existing.search(text):
        return existing.sub(lambda _m: block, text, count=1)

    anchor = re.search(r'(?m)^if __name__ == ["\']__main__["\']:', text)
    if not anchor:
        raise RuntimeError("Anker 'if __name__ == \"__main__\":' in dashboard.py nicht gefunden")
    pos = anchor.start()
    prefix = text[:pos]
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    return prefix + block + text[pos:]


# =============================================================================
# 2. Dateirechte-Haertung (mit Manifest fuer exakten Rollback)
# =============================================================================
def _is_within_dir(path: str, base_dir: str) -> bool:
    rp = os.path.realpath(path)
    rb = os.path.realpath(base_dir)
    return rp == rb or rp.startswith(rb + os.sep)


def collect_permission_targets(app_dir: str) -> list[tuple[str, int]]:
    """Sammelt alle zu haertenden Pfade (nur existierende, keine Symlinks, strikt innerhalb app_dir)."""
    targets: list[tuple[str, int]] = []
    seen: set[str] = set()

    def _add(p: str, mode: int, expect_dir: bool = False) -> None:
        if p in seen or not os.path.lexists(p) or os.path.islink(p):
            return
        if not _is_within_dir(p, app_dir):
            return
        if expect_dir and not os.path.isdir(p):
            return
        if not expect_dir and not os.path.isfile(p):
            return
        seen.add(p)
        targets.append((p, mode))

    _add(os.path.join(app_dir, "config.py"), 0o600, expect_dir=False)
    _add(os.path.join(app_dir, ".env"), 0o600, expect_dir=False)

    secrets_dir = os.path.join(app_dir, "secrets")
    if os.path.isdir(secrets_dir) and not os.path.islink(secrets_dir) and _is_within_dir(secrets_dir, app_dir):
        _add(secrets_dir, 0o700, expect_dir=True)
        for root, dirs, files in os.walk(secrets_dir, followlinks=False):
            dirs.sort()
            files.sort()
            for d in dirs:
                _add(os.path.join(root, d), 0o700, expect_dir=True)
            for fn in files:
                _add(os.path.join(root, fn), 0o600, expect_dir=False)

    for db_name in ("lagezentrum.db", "lagezentrum.db-wal", "lagezentrum.db-shm"):
        _add(os.path.join(app_dir, db_name), 0o640, expect_dir=False)

    for json_name in ("alfa_wlan_config.json", "zusatzinfo.json"):
        _add(os.path.join(app_dir, json_name), 0o640, expect_dir=False)

    _add(os.path.join(app_dir, "backups"), 0o700, expect_dir=True)
    return targets


def harden_permissions(
    app_dir: str,
    manifest_path: str,
    target_user: str = TARGET_USER,
) -> tuple[int, list[dict[str, Any]]]:
    """Haertet Dateirechte & Besitz (fmg:fmg) und speichert alte Werte im Manifest."""
    targets = collect_permission_targets(app_dir)
    is_root = os.geteuid() == 0
    target_uid, target_gid = _get_target_uid_gid(target_user) if is_root else (None, None)

    manifest: list[dict[str, Any]] = []
    updated = 0

    for path, new_mode in targets:
        st = os.lstat(path)
        old_mode = stat.S_IMODE(st.st_mode)
        old_uid = st.st_uid
        old_gid = st.st_gid
        entry: dict[str, Any] = {
            "path": path,
            "old_mode": old_mode,
            "new_mode": new_mode,
            "old_uid": old_uid,
            "old_gid": old_gid,
            "new_uid": target_uid if target_uid is not None else old_uid,
            "new_gid": target_gid if target_gid is not None else old_gid,
            "changed": False,
        }
        manifest.append(entry)

    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        mode=0o600,
    )

    for entry in manifest:
        path = str(entry["path"])
        old_mode = int(entry["old_mode"])
        new_mode = int(entry["new_mode"])
        old_uid = int(entry["old_uid"])
        old_gid = int(entry["old_gid"])
        new_uid = int(entry["new_uid"])
        new_gid = int(entry["new_gid"])
        changed = False

        if old_mode != new_mode:
            os.chmod(path, new_mode)
            changed = True
        if is_root and (old_uid != new_uid or old_gid != new_gid):
            os.chown(path, new_uid, new_gid)
            changed = True

        entry["changed"] = changed
        if changed:
            updated += 1

    _atomic_write_text(
        manifest_path,
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        mode=0o600,
    )
    return updated, manifest


def rollback_permissions(manifest_path: str) -> int:
    """Stellt alle im Manifest gespeicherten Dateirechte (und ggf. Besitz) exakt wieder her."""
    if not os.path.isfile(manifest_path):
        return 0
    try:
        entries = json.loads(_read_text(manifest_path))
    except Exception:
        return 0
    is_root = os.geteuid() == 0
    restored = 0
    for entry in reversed(entries):
        path = entry.get("path")
        if not path or not os.path.lexists(path) or os.path.islink(path):
            continue
        try:
            old_mode = int(entry["old_mode"])
            os.chmod(path, old_mode)
            if is_root and "old_uid" in entry and "old_gid" in entry:
                os.chown(path, int(entry["old_uid"]), int(entry["old_gid"]))
            restored += 1
        except OSError:
            pass
    return restored


# =============================================================================
# 3. logrotate.service Fix (/etc/logrotate.d/icecast2)
# =============================================================================
_POSTROTATE_RE = re.compile(
    r"(?ms)^([ \t]*)postrotate[ \t]*\n(.*?)^[ \t]*endscript[ \t]*$"
)


def patch_icecast_logrotate(text: str) -> tuple[str, bool]:
    """Patched postrotate..endscript idempotent, sodass icecast2 nur bei aktivem Dienst neu geladen wird."""
    if not _POSTROTATE_RE.search(text):
        return text, False

    def _repl(match: re.Match[str]) -> str:
        indent = match.group(1)
        inner = indent + "    "
        inner2 = indent + "        "
        return (
            f"{indent}postrotate\n"
            f"{inner}{ICECAST_MARKER}\n"
            f"{inner}if systemctl is-active -q icecast2.service 2>/dev/null; then\n"
            f"{inner2}systemctl reload icecast2.service >/dev/null 2>&1 || true\n"
            f"{inner}fi\n"
            f"{indent}endscript"
        )

    patched = _POSTROTATE_RE.sub(_repl, text)
    return patched, True


def verify_and_run_logrotate(icecast_path: str) -> str:
    """Prueft logrotate-Syntax, setzt failed-Status zurueck und startet logrotate.service."""
    if os.path.isfile(icecast_path):
        lr_bin = shutil.which("logrotate") or "/usr/sbin/logrotate"
        if os.path.exists(lr_bin):
            rc_d, _out_d, err_d = _run_cmd([lr_bin, "-d", icecast_path], timeout=30.0)
            if rc_d != 0:
                raise RuntimeError(f"logrotate -d fehlgeschlagen (rc={rc_d}): {err_d.strip()[:300]}")

    _run_cmd(["systemctl", "reset-failed", LOGROTATE_SERVICE], timeout=15.0)
    rc_s, _out_s, err_s = _run_cmd(["systemctl", "start", LOGROTATE_SERVICE], timeout=60.0)
    if rc_s != 0:
        raise RuntimeError(f"systemctl start {LOGROTATE_SERVICE} fehlgeschlagen (rc={rc_s}): {err_s.strip()[:300]}")

    rc_f, out_f, _ = _run_cmd(["systemctl", "is-failed", LOGROTATE_SERVICE], timeout=15.0)
    state_f = out_f.strip()
    if rc_f == 0 or state_f == "failed":
        raise RuntimeError(f"{LOGROTATE_SERVICE} ist weiterhin failed ({state_f})")

    _, act_out, _ = _run_cmd(
        ["systemctl", "show", "-p", "ActiveState", "--value", LOGROTATE_SERVICE],
        timeout=15.0,
    )
    if act_out.strip() == "failed":
        raise RuntimeError(f"{LOGROTATE_SERVICE} ActiveState=failed")

    return "ok"


# =============================================================================
# 4. fullcheck.sh Pins aktualisieren & Live-Auswertung
# =============================================================================
def update_fullcheck_pins(fc_text: str, dash_path: str) -> str:
    """Aktualisiert DASH_SHA16 und DASH_BYTES (beide Shell-Formate) idempotent in fullcheck.sh."""
    sha16 = _sha256_file(dash_path)[:16]
    size = os.path.getsize(dash_path)
    sh_sha_repl = 'DASH_SHA16="$' + "{FC_DASH_SHA16:-" + sha16 + '}"'
    sh_bytes_repl = 'DASH_BYTES="$' + "{FC_DASH_BYTES:-" + str(size) + '}"'
    out = re.sub(
        r'(?m)^DASH_SHA16="\$' + r'\{FC_DASH_SHA16:-[^}]*\}"',
        lambda _m: sh_sha_repl,
        fc_text,
    )
    out = re.sub(
        r'(?m)^DASH_SHA16="[0-9a-fA-F]+"',
        lambda _m: f'DASH_SHA16="{sha16}"',
        out,
    )
    out = re.sub(
        r'(?m)^DASH_BYTES="\$' + r'\{FC_DASH_BYTES:-[^}]*\}"',
        lambda _m: sh_bytes_repl,
        out,
    )
    out = re.sub(
        r"(?m)^DASH_BYTES=[0-9]+",
        lambda _m: f"DASH_BYTES={size}",
        out,
    )
    return out


def parse_fullcheck_output(stdout: str) -> tuple[int, int, int, list[str]]:
    n_ok = n_warn = n_fail = -1
    m = re.search(r"Ergebnis:\s*(\d+)\s*OK,\s*(\d+)\s*HINWEIS,\s*(\d+)\s*FEHLER", stdout)
    if m:
        n_ok, n_warn, n_fail = int(m.group(1)), int(m.group(2)), int(m.group(3))
    issues: list[str] = []
    for line in stdout.splitlines():
        s = line.strip()
        if s.startswith("[FEHLER") or s.startswith("[HINWEIS"):
            issues.append(s)
    return n_ok, n_warn, n_fail, issues


# =============================================================================
# 5. Live-Verifikation Dashboard + Header + ALFA + Tracebacks
# =============================================================================
def verify_live_dashboard(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    rc_r, _, err_r = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
    if rc_r != 0:
        raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err_r.strip()[:250]}")

    t0 = time.monotonic()
    boot_ok = False
    root_headers: dict[str, str] = {}
    while (time.monotonic() - t0) < 120.0:
        code, body, hdrs = _http_get(base + "/", timeout=25.0)
        if code == 200 and len(body) > 200:
            boot_ok = True
            root_headers = hdrs
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    headers_ok = 0
    missing_hdrs: list[str] = []
    for hname, expected in REQUIRED_SECURITY_HEADERS:
        actual = root_headers.get(hname.lower(), "")
        if actual and (expected in actual or actual == expected):
            headers_ok += 1
        else:
            missing_hdrs.append(f"{hname} (got={actual!r})")
    if missing_hdrs:
        raise RuntimeError(f"Fehlende/falsche Security-Header auf /: {', '.join(missing_hdrs)}")

    ok_eps = 0
    for ep in HEALTH_ENDPOINTS:
        code, body, _hdrs = _http_get(base + ep, timeout=25.0)
        if code != 200:
            raise RuntimeError(f"Endpunkt {ep} lieferte HTTP {code}")
        if ep.startswith("/api/"):
            data = json.loads(body.decode("utf-8", errors="replace"))
            if not isinstance(data, dict) or not data.get("ok"):
                raise RuntimeError(f"API {ep} ohne ok=true")
        ok_eps += 1

    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=15.0)
    if rc_a != 0 or out_a.strip() != "active":
        raise RuntimeError(f"{ALFA_SERVICE} ist nicht active ({out_a.strip()})")

    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "--since", f"@{since_epoch}", "--no-pager"],
        timeout=20.0,
    )
    tb_count = 0
    if rc_j == 0:
        tb_count = sum(1 for ln in out_j.splitlines() if "Traceback (most recent call last)" in ln)
    if tb_count > 0:
        raise RuntimeError(f"{tb_count} Traceback(s) in {DASH_SERVICE} seit Neustart")

    return {
        "port": port,
        "boot_s": boot_s,
        "endpoints_ok": ok_eps,
        "endpoints_total": len(HEALTH_ENDPOINTS),
        "headers_ok": headers_ok,
        "headers_total": len(REQUIRED_SECURITY_HEADERS),
        "tracebacks": tb_count,
    }


# =============================================================================
# 6. Apply + Rollback Orchestrierung
# =============================================================================
def apply_patch(
    app_dir: str = DEFAULT_APP_DIR,
    backup_root: str = DEFAULT_BACKUP_ROOT,
    icecast_logrotate: str = DEFAULT_ICECAST_LOGROTATE,
    dry_run_live: bool = False,
    target_user: str = TARGET_USER,
) -> dict[str, Any]:
    dash_path = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dash_path):
        raise RuntimeError(f"dashboard.py nicht gefunden: {dash_path}")

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(backup_root, f"{MARKER}-{ts}")
    os.makedirs(backup_dir, exist_ok=True)
    perms_manifest_path = os.path.join(backup_dir, "perms_manifest.json")

    fc_path = _find_fullcheck(app_dir)
    backups: list[tuple[str, str]] = []

    def _backup_file(src: str, name: str) -> None:
        if os.path.isfile(src):
            dst = os.path.join(backup_dir, name)
            shutil.copy2(src, dst)
            backups.append((src, dst))

    _backup_file(dash_path, "dashboard.py.bak")
    if fc_path:
        _backup_file(fc_path, "fullcheck.sh.bak")
    if os.path.isfile(icecast_logrotate):
        _backup_file(icecast_logrotate, "icecast2.logrotate.bak")

    since_epoch = int(time.time())

    try:
        # 1) dashboard.py patchen + Syntax/AST-Check
        dash_orig = _read_text(dash_path)
        dash_new = patch_dashboard_py(dash_orig)
        ast.parse(dash_new, filename=dash_path)
        dash_mode = stat.S_IMODE(os.stat(dash_path).st_mode)
        _atomic_write_text(dash_path, dash_new, mode=dash_mode, owner=target_user)
        py_compile.compile(dash_path, doraise=True)

        # 2) Dateirechte haerten (nur im Projektverzeichnis, niemals Root-Systemdateien)
        perms_updated, _manifest = harden_permissions(
            app_dir=app_dir,
            manifest_path=perms_manifest_path,
            target_user=target_user,
        )

        # 3) /etc/logrotate.d/icecast2 patchen
        logrotate_status = "skipped"
        if os.path.isfile(icecast_logrotate):
            ic_orig = _read_text(icecast_logrotate)
            ic_new, ic_patched = patch_icecast_logrotate(ic_orig)
            if ic_patched:
                ic_mode = stat.S_IMODE(os.stat(icecast_logrotate).st_mode)
                _atomic_write_text(
                    icecast_logrotate,
                    ic_new,
                    mode=ic_mode,
                    owner="root" if os.geteuid() == 0 else None,
                )
                logrotate_status = "patched"
            else:
                logrotate_status = "no-postrotate"

        # 4) fullcheck.sh Pins (DASH_SHA16/DASH_BYTES) aktualisieren
        if fc_path:
            fc_orig = _read_text(fc_path)
            fc_new = update_fullcheck_pins(fc_orig, dash_path)
            if fc_new != fc_orig:
                fc_mode = stat.S_IMODE(os.stat(fc_path).st_mode)
                _atomic_write_text(fc_path, fc_new, mode=fc_mode, owner=target_user)

        if dry_run_live:
            return {
                "backup_dir": backup_dir,
                "perms_manifest": perms_manifest_path,
                "perms_updated": perms_updated,
                "logrotate": logrotate_status,
                "fc_path": fc_path,
            }

        # 5) logrotate.service verifizieren & starten
        logrotate_status = verify_and_run_logrotate(icecast_logrotate)

        # 6) Dashboard neu starten & Live-Check (12/12 Endpunkte, 5/5 Header, ALFA, 0 Tracebacks)
        live = verify_live_dashboard(app_dir, since_epoch)

        # 7) fullcheck.sh --no-color live laufen lassen
        fc_pass = fc_warn = fc_fail = -1
        fc_issues: list[str] = []
        if fc_path:
            _rc_fc, out_fc, _err_fc = _run_cmd(["bash", fc_path, "--no-color"], timeout=180.0)
            fc_pass, fc_warn, fc_fail, fc_issues = parse_fullcheck_output(out_fc)

        return {
            "backup_dir": backup_dir,
            "perms_updated": perms_updated,
            "logrotate": logrotate_status,
            "fullcheck_pass": fc_pass,
            "fullcheck_warn": fc_warn,
            "fullcheck_fail": fc_fail,
            "fullcheck_issues": fc_issues,
            **live,
        }

    except Exception:
        # Vollstaendiger Rollback: Dateien + Dateirechte + Dashboard-Neustart
        for orig_path, bak_path in backups:
            if os.path.isfile(bak_path):
                try:
                    shutil.copy2(bak_path, orig_path)
                except OSError:
                    pass
        rollback_permissions(perms_manifest_path)
        if not dry_run_live:
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        raise


def rollback_from_backup(backup_dir: str, app_dir: str, icecast_logrotate: str) -> None:
    """Hilfsfunktion fuer expliziten Rollback (auch im Selftest geprueft)."""
    mapping = [
        ("dashboard.py.bak", os.path.join(app_dir, "dashboard.py")),
        ("fullcheck.sh.bak", _find_fullcheck(app_dir) or ""),
        ("icecast2.logrotate.bak", icecast_logrotate),
    ]
    for bak_name, target in mapping:
        bak_path = os.path.join(backup_dir, bak_name)
        if target and os.path.isfile(bak_path):
            shutil.copy2(bak_path, target)
    rollback_permissions(os.path.join(backup_dir, "perms_manifest.json"))


# =============================================================================
# 7. Umfangreicher Selftest (--selftest)
# =============================================================================
class _MockHeaders(dict):
    """Case-insensitive Header-Map analog zu Werkzeug/Flask Headers."""

    def _find_key(self, key: str) -> str | None:
        kl = key.lower()
        for k in self.keys():
            if k.lower() == kl:
                return k
        return None

    def get(self, key: str, default: Any = None) -> Any:
        k = self._find_key(key)
        return super().get(k, default) if k is not None else default

    def setdefault(self, key: str, default: Any = None) -> Any:
        k = self._find_key(key)
        if k is not None:
            return super().__getitem__(k)
        super().__setitem__(key, default)
        return default

    def pop(self, key: str, default: Any = None) -> Any:
        k = self._find_key(key)
        if k is not None:
            return super().pop(k)
        return default


class _MockResponse:
    def __init__(self, mimetype: str = "text/html", initial_headers: dict[str, str] | None = None) -> None:
        self.mimetype = mimetype
        self.headers = _MockHeaders(initial_headers or {})


class _MockFlaskApp:
    def __init__(self) -> None:
        self.after_request_funcs: dict[Any, list[Any]] = {}

    def after_request(self, func: Any) -> Any:
        self.after_request_funcs.setdefault(None, []).append(func)
        return func

    def run_after_request(self, resp: _MockResponse) -> _MockResponse:
        # Flask ruft after_request_funcs[None] in umgekehrter Reihenfolge auf
        for fn in reversed(self.after_request_funcs.get(None, [])):
            resp = fn(resp)
        return resp


def run_selftest() -> int:
    passed = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"SELFTEST FAIL: {msg}")
        passed += 1

    # Keine Firewall-Befehle irgendwo im Skript
    own_src = _read_text(os.path.abspath(__file__))
    for fw_cmd in ("ufw ", "iptables", "nftables", "nft "):
        check(fw_cmd not in own_src.lower().split("def run_selftest")[0], f"Keine Firewall-Befehle ({fw_cmd.strip()})")

    with tempfile.TemporaryDirectory(prefix="hardening-v1-test-") as tmp:
        app_dir = os.path.join(tmp, "prepper-dashboard")
        backup_root = os.path.join(tmp, "prepper-patch-backups")
        os.makedirs(app_dir, exist_ok=True)
        os.makedirs(backup_root, exist_ok=True)

        # Echte Kopie von dashboard.py (falls vorhanden, inkl. pi-cleanup-v1/sysupdate-v1 Kompatibilitaet)
        real_dash = "/workspace/kaeswasser-sync/tree/dashboard.py"
        dash_path = os.path.join(app_dir, "dashboard.py")
        if os.path.isfile(real_dash):
            shutil.copy2(real_dash, dash_path)
            dash_src = _read_text(dash_path)
            # Optional: vorher pi-cleanup-v1 + sysupdate-v1 anwenden, falls Skripte da sind, um echten Live-Stand zu simulieren
            for prev_name in ("apply-pi-cleanup-v1.py", "apply-sysupdate-v1.py"):
                prev_script = os.path.join("/workspace", prev_name)
                if os.path.isfile(prev_script):
                    ns: dict[str, Any] = {}
                    prev_code = _read_text(prev_script)
                    if "def patch_dashboard_py(" in prev_code:
                        exec(compile(prev_code, prev_script, "exec"), ns)
                        fn = ns.get("patch_dashboard_py")
                        if callable(fn):
                            res = fn(dash_src)
                            dash_src = res[0] if isinstance(res, tuple) else res
            _atomic_write_text(dash_path, dash_src, 0o644)
        else:
            dash_src = 'from flask import Flask\napp = Flask(__name__)\nif __name__ == "__main__":\n    app.run()\n'
            _atomic_write_text(dash_path, dash_src, 0o644)

        # Echte Kopie von fullcheck.sh
        real_fc = "/workspace/kaeswasser-sync/tree/fullcheck.sh"
        fc_path = os.path.join(tmp, "fullcheck.sh")
        if os.path.isfile(real_fc):
            shutil.copy2(real_fc, fc_path)
        else:
            _atomic_write_text(fc_path, '#!/usr/bin/env bash\nDASH_SHA16="0000000000000000"\nDASH_BYTES=10\n', 0o755)

        # Mock-Projektdateien mit absichtlich zu offenen Rechten
        cfg_path = os.path.join(app_dir, "config.py")
        env_path = os.path.join(app_dir, ".env")
        sec_dir = os.path.join(app_dir, "secrets")
        sec_key = os.path.join(sec_dir, "keys.env")
        db_path = os.path.join(app_dir, "lagezentrum.db")
        db_wal = os.path.join(app_dir, "lagezentrum.db-wal")
        db_shm = os.path.join(app_dir, "lagezentrum.db-shm")
        alfa_cfg = os.path.join(app_dir, "alfa_wlan_config.json")
        zus_json = os.path.join(app_dir, "zusatzinfo.json")
        bak_dir = os.path.join(app_dir, "backups")

        os.makedirs(sec_dir, exist_ok=True)
        os.makedirs(bak_dir, exist_ok=True)
        _atomic_write_text(cfg_path, "PORT = 5000\n", 0o644)
        _atomic_write_text(env_path, "SECRET=1\n", 0o644)
        _atomic_write_text(sec_key, "API_KEY=demo\n", 0o644)
        _atomic_write_text(db_path, "sqlite-mock\n", 0o666)
        _atomic_write_text(db_wal, "wal-mock\n", 0o664)
        _atomic_write_text(db_shm, "shm-mock\n", 0o664)
        _atomic_write_text(alfa_cfg, "{}\n", 0o644)
        _atomic_write_text(zus_json, "{}\n", 0o644)
        os.chmod(sec_dir, 0o755)
        os.chmod(bak_dir, 0o755)

        # Echtes Debian /etc/logrotate.d/icecast2 Beispiel
        icecast_path = os.path.join(tmp, "icecast2.logrotate")
        debian_icecast = (
            "/var/log/icecast2/*.log {\n"
            "    weekly\n"
            "    missingok\n"
            "    rotate 52\n"
            "    compress\n"
            "    delaycompress\n"
            "    notifempty\n"
            "    create 640 icecast2 icecast\n"
            "    sharedscripts\n"
            "    postrotate\n"
            "        systemctl reload icecast2.service > /dev/null\n"
            "    endscript\n"
            "}\n"
        )
        _atomic_write_text(icecast_path, debian_icecast, 0o644)

        orig_dash_bytes = _read_bytes(dash_path)
        orig_fc_bytes = _read_bytes(fc_path)
        orig_ic_bytes = _read_bytes(icecast_path)

        # --- Test 1: Apply #1 ---
        res1 = apply_patch(
            app_dir=app_dir,
            backup_root=backup_root,
            icecast_logrotate=icecast_path,
            dry_run_live=True,
        )
        check(res1["perms_updated"] == 10, f"Apply #1 muss 10 Pfade haerten (bekommen: {res1['perms_updated']})")
        check(res1["logrotate"] == "patched", "icecast2 logrotate gepatcht")

        dash_after1 = _read_text(dash_path)
        check(DASH_BLOCK_START in dash_after1 and DASH_BLOCK_END in dash_after1, "Marker in dashboard.py vorhanden")
        ast.parse(dash_after1, filename=dash_path)
        py_compile.compile(dash_path, doraise=True)
        check(True, "ast.parse + py_compile fuer dashboard.py bestanden")

        # Rechte pruefen
        check(stat.S_IMODE(os.stat(cfg_path).st_mode) == 0o600, "config.py -> 0600")
        check(stat.S_IMODE(os.stat(env_path).st_mode) == 0o600, ".env -> 0600")
        check(stat.S_IMODE(os.stat(sec_dir).st_mode) == 0o700, "secrets/ -> 0700")
        check(stat.S_IMODE(os.stat(sec_key).st_mode) == 0o600, "secrets/keys.env -> 0600")
        check(stat.S_IMODE(os.stat(db_path).st_mode) == 0o640, "lagezentrum.db -> 0640")
        check(stat.S_IMODE(os.stat(db_wal).st_mode) == 0o640, "lagezentrum.db-wal -> 0640")
        check(stat.S_IMODE(os.stat(db_shm).st_mode) == 0o640, "lagezentrum.db-shm -> 0640")
        check(stat.S_IMODE(os.stat(alfa_cfg).st_mode) == 0o640, "alfa_wlan_config.json -> 0640")
        check(stat.S_IMODE(os.stat(zus_json).st_mode) == 0o640, "zusatzinfo.json -> 0640")
        check(stat.S_IMODE(os.stat(bak_dir).st_mode) == 0o700, "backups/ -> 0700")

        # fullcheck.sh Pins pruefen
        fc_after1 = _read_text(fc_path)
        expected_sha16 = _sha256_file(dash_path)[:16]
        expected_sz = os.path.getsize(dash_path)
        check(
            (f'DASH_SHA16="{expected_sha16}"' in fc_after1) or (f":-{expected_sha16}}}" in fc_after1),
            "fullcheck.sh DASH_SHA16 aktualisiert",
        )
        check(
            (f"DASH_BYTES={expected_sz}" in fc_after1) or (f":-{expected_sz}}}" in fc_after1),
            "fullcheck.sh DASH_BYTES aktualisiert",
        )

        # icecast2 logrotate pruefen
        ic_after1 = _read_text(icecast_path)
        check(ICECAST_MARKER in ic_after1, "icecast2 Marker vorhanden")
        check("systemctl is-active -q icecast2.service" in ic_after1, "icecast2 is-active Check vorhanden")
        check("systemctl reload icecast2.service >/dev/null 2>&1 || true" in ic_after1, "icecast2 sicherer reload vorhanden")

        # --- Test 2: Apply #2 (Byte-fuer-Byte Idempotenz) ---
        dash_bytes_1 = _read_bytes(dash_path)
        ic_bytes_1 = _read_bytes(icecast_path)
        fc_bytes_1 = _read_bytes(fc_path)
        time.sleep(1.05)  # neuer Backup-Zeitstempel
        res2 = apply_patch(
            app_dir=app_dir,
            backup_root=backup_root,
            icecast_logrotate=icecast_path,
            dry_run_live=True,
        )
        check(_read_bytes(dash_path) == dash_bytes_1, "dashboard.py 2x Apply byte-identisch")
        check(_read_bytes(icecast_path) == ic_bytes_1, "icecast2 logrotate 2x Apply byte-identisch")
        check(_read_bytes(fc_path) == fc_bytes_1, "fullcheck.sh 2x Apply byte-identisch")
        check(res2["perms_updated"] == 0, "2x Apply aendert 0 Dateirechte (idempotent)")

        # --- Test 3: Rollback (inkl. Dateirechte!) ---
        rollback_from_backup(res1["backup_dir"], app_dir, icecast_path)
        check(_read_bytes(dash_path) == orig_dash_bytes, "Rollback dashboard.py byte-identisch")
        check(_read_bytes(fc_path) == orig_fc_bytes, "Rollback fullcheck.sh byte-identisch")
        check(_read_bytes(icecast_path) == orig_ic_bytes, "Rollback icecast2 logrotate byte-identisch")
        check(stat.S_IMODE(os.stat(cfg_path).st_mode) == 0o644, "Rollback config.py -> 0644")
        check(stat.S_IMODE(os.stat(env_path).st_mode) == 0o644, "Rollback .env -> 0644")
        check(stat.S_IMODE(os.stat(sec_dir).st_mode) == 0o755, "Rollback secrets/ -> 0755")
        check(stat.S_IMODE(os.stat(sec_key).st_mode) == 0o644, "Rollback secrets/keys.env -> 0644")
        check(stat.S_IMODE(os.stat(db_path).st_mode) == 0o666, "Rollback lagezentrum.db -> 0666")
        check(stat.S_IMODE(os.stat(bak_dir).st_mode) == 0o755, "Rollback backups/ -> 0755")

        # --- Test 4: Header-Hook Funktionstest (HTML, JSON, kein Ueberschreiben, Interaktion mit _sec_headers) ---
        mock_app = _MockFlaskApp()

        # Simuliere bestehendes _sec_headers aus dashboard.py
        def _existing_sec_headers(resp: _MockResponse) -> _MockResponse:
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
            resp.headers.setdefault("Referrer-Policy", "same-origin")
            resp.headers.setdefault("Content-Security-Policy-Report-Only", "default-src 'self'")
            return resp

        mock_app.after_request(_existing_sec_headers)
        exec_ns: dict[str, Any] = {"app": mock_app}
        exec(compile(DASH_HARDENING_BLOCK, "<hardening-v1>", "exec"), exec_ns)
        check(len(mock_app.after_request_funcs[None]) == 2, "Hook sauber registriert")

        # HTML-Antwort
        html_resp = mock_app.run_after_request(_MockResponse("text/html"))
        for hk, hv in REQUIRED_SECURITY_HEADERS:
            check(html_resp.headers.get(hk) == hv, f"HTML Header {hk} korrekt gesetzt")
        check(
            html_resp.headers.get("Content-Security-Policy-Report-Only") is None,
            "Veralteter Report-Only-Platzhalter entfernt",
        )

        # JSON-Antwort
        json_resp = mock_app.run_after_request(_MockResponse("application/json"))
        for hk, hv in REQUIRED_SECURITY_HEADERS:
            check(json_resp.headers.get(hk) == hv, f"JSON Header {hk} korrekt gesetzt")

        # Bestehende Route-Header duerfen NICHT ueberschrieben werden
        custom_resp = mock_app.run_after_request(
            _MockResponse(
                "text/html",
                {
                    "X-Frame-Options": "DENY",
                    "Content-Security-Policy": "default-src 'none'",
                    "Referrer-Policy": "no-referrer",
                },
            )
        )
        check(custom_resp.headers.get("X-Frame-Options") == "DENY", "Bestehendes X-Frame-Options nicht ueberschrieben")
        check(
            custom_resp.headers.get("Content-Security-Policy") == "default-src 'none'",
            "Bestehende CSP nicht ueberschrieben",
        )
        check(
            custom_resp.headers.get("Referrer-Policy") == "no-referrer",
            "Bestehende Referrer-Policy nicht ueberschrieben",
        )
        check(
            custom_resp.headers.get("Permissions-Policy") == REQUIRED_SECURITY_HEADERS[3][1],
            "Fehlende Permissions-Policy trotzdem ergaenzt",
        )

        # --- Test 5: Verschiedene Debian-icecast2-logrotate-Varianten ---
        variants = [
            ("invoke-rc.d", "/var/log/icecast2/*.log {\n    postrotate\n        invoke-rc.d icecast2 reload > /dev/null\n    endscript\n}\n"),
            ("init.d", "/var/log/icecast2/*.log {\n\tpostrotate\n\t\t/etc/init.d/icecast2 reload >/dev/null 2>&1 || true\n\tendscript\n}\n"),
            ("systemctl", "/var/log/icecast2/*.log {\n  postrotate\n    systemctl reload icecast2.service\n  endscript\n}\n"),
        ]
        for vname, vtxt in variants:
            p1, ok1 = patch_icecast_logrotate(vtxt)
            p2, ok2 = patch_icecast_logrotate(p1)
            check(ok1 and ok2, f"Variante {vname} gepatcht")
            check(p1 == p2, f"Variante {vname} 2x idempotent")
            check(ICECAST_MARKER in p1 and "invoke-rc.d" not in p1 and "/etc/init.d/" not in p1, f"Variante {vname} sauber ersetzt")

        # Variante ohne postrotate bleibt unveraendert
        no_pr = "/var/log/icecast2/*.log {\n    weekly\n    compress\n}\n"
        p_no, ok_no = patch_icecast_logrotate(no_pr)
        check((not ok_no) and p_no == no_pr, "Datei ohne postrotate unveraendert")

        # --- Test 6: parse_fullcheck_output ---
        sample_fc = (
            "[OK] Dashboard aktiv\n"
            "[HINWEIS] Test-Hinweis\n"
            "Ergebnis: 190 OK, 0 HINWEIS, 0 FEHLER\n"
        )
        p_ok, p_warn, p_fail, p_iss = parse_fullcheck_output(sample_fc)
        check((p_ok, p_warn, p_fail) == (190, 0, 0), "parse_fullcheck_output Zaehler korrekt")
        check(len(p_iss) == 1 and p_iss[0].startswith("[HINWEIS]"), "parse_fullcheck_output Issues korrekt")

    print(f"SELFTEST OK {MARKER}: {passed}/{passed} checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="KRITIS-Abschluss-Haertung fuer BND-Prepper (hardening-v1)")
    parser.add_argument("--selftest", action="store_true", help="Fuehrt den vollstaendigen Offline-Selbsttest aus")
    parser.add_argument("--app-dir", default=DEFAULT_APP_DIR, help="Pfad zum prepper-dashboard Verzeichnis")
    parser.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT, help="Backup-Stammverzeichnis")
    parser.add_argument("--icecast-logrotate", default=DEFAULT_ICECAST_LOGROTATE, help="Pfad zu /etc/logrotate.d/icecast2")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    if os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren (sudo python3 /tmp/apply-hardening-v1.py)", file=sys.stderr)
        return 1

    res = apply_patch(
        app_dir=args.app_dir,
        backup_root=args.backup_root,
        icecast_logrotate=args.icecast_logrotate,
        dry_run_live=False,
    )
    print(
        f"OK {MARKER}: port={res['port']}, boot={res['boot_s']}s, "
        f"endpoints={res['endpoints_ok']}/{res['endpoints_total']}(200), "
        f"headers={res['headers_ok']}/{res['headers_total']}, "
        f"perms_updated={res['perms_updated']}, logrotate={res['logrotate']}, "
        f"fullcheck_pass={res['fullcheck_pass']}, fullcheck_warn={res['fullcheck_warn']}, "
        f"fullcheck_fail={res['fullcheck_fail']}, tracebacks={res['tracebacks']}"
    )
    if res["fullcheck_warn"] > 0 or res["fullcheck_fail"] > 0:
        for line in res["fullcheck_issues"][:10]:
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
