#!/usr/bin/env python3
"""
apply-cosmetic-v1.py - Einheitliche Kosmetik & iPhone-Ueberlauf-Schutz fuer BND-Prepper
Marker: cosmetic-v1

OBERSTE REGEL: NULL Logikaenderung!
- Einheitliches globales Kosmetik-CSS (<style id="cosmeticV1Css">) per after_request-Hook
- iPhone-Ueberlauf-Schutz fuer Tabellen, Flex-Button-Reihen, lange Texte & Zusatzinfo
- /drohnen (.card, h2, Buttons, Badges, dr-tbl) optisch an die uebrigen 17 Seiten angeglichen
- 3 verschachtelte Rahmen-Boxen in dashboard.py auf flaches border-top-Layout umgestellt
  (orange Sicherheits-Warnbox bakRestorePanel bleibt unveraendert!)
- Echte sichtbare UI-Umlaute (ae/oe/ue -> ä/ö/ü) in drohnen_page.py & dashboard.py
- Pushover-Hinweistext behutsam gekuerzt (Sicherheitshinweis "Kein Mesh" bleibt!)
- fullcheck.sh-Pins (DASH_SHA16/DASH_BYTES & ZUS_SHA16/ZUS_BYTES) aktualisiert
- Atomares Schreiben, Backup, automatischer Rollback, fmg:fmg-Rechte, Live-Healthcheck

Aufruf:
  sudo python3 /tmp/apply-cosmetic-v1.py
  python3 -W error /workspace/apply-cosmetic-v1.py --selftest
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
from typing import Any

MARKER = "cosmetic-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

DASH_BLOCK_START = "# ===== cosmetic-v1: Globales Kosmetik-CSS (after_request, nicht-brechend) ====="
DASH_BLOCK_END = "# ===== /cosmetic-v1 ====="

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(self), payment=()"),
    ("Content-Security-Policy", "default-src 'self'"),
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

COSMETIC_CSS_PAYLOAD = (
    '<style id="cosmeticV1Css">'
    ".card{min-width:0;max-width:100%;box-sizing:border-box;overflow-wrap:break-word;border-radius:12px!important}"
    ".card>*{min-width:0}"
    ".card h2,.card h3,.card .title{font-size:1rem;line-height:1.3;overflow-wrap:break-word}"
    ".card table{table-layout:fixed;width:100%;border-collapse:collapse;font-size:11.5px}"
    ".card table th,.card table td{overflow-wrap:anywhere;word-break:break-word;padding:4px 5px}"
    ".card .dr-tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}"
    ".card table.dr-tbl{table-layout:auto;min-width:640px}"
    ".card button,.card input,.card select,.card textarea{border-radius:8px;max-width:100%;box-sizing:border-box}"
    ".badge,.pill,.dr-badge{border-radius:999px}"
    ".btn-row,.actions,.dr-bar,.dr-inc-act,.dr-row,.zi-bar{flex-wrap:wrap}"
    "</style>"
)

DASH_COSMETIC_BLOCK = f'''{DASH_BLOCK_START}
try:
    _COSMETIC_V1_CSS_HTML = {COSMETIC_CSS_PAYLOAD!r}
    _COSMETIC_V1_CSS_BYTES = _COSMETIC_V1_CSS_HTML.encode("utf-8")

    def _cosmetic_v1_css_inject(resp):
        try:
            if getattr(resp, "status_code", 0) != 200:
                return resp
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype:
                return resp
            data = resp.get_data()
            if not data or b"cosmeticV1Css" in data:
                return resp
            low = data.lower()
            idx = low.find(b"</head>")
            if idx >= 0:
                resp.set_data(data[:idx] + _COSMETIC_V1_CSS_BYTES + data[idx:])
                return resp
            idx2 = low.find(b"</body>")
            if idx2 >= 0:
                resp.set_data(data[:idx2] + _COSMETIC_V1_CSS_BYTES + data[idx2:])
        except Exception as _ce:
            print("cosmetic-v1 css:", type(_ce).__name__, flush=True)
        return resp

    if "app" in globals() and hasattr(app, "after_request_funcs"):
        _cv1_funcs = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(_f, "__name__", "") == "_cosmetic_v1_css_inject" for _f in _cv1_funcs):
            _cv1_funcs.insert(0, _cosmetic_v1_css_inject)
        print("cosmetic-v1 aktiv: globales Kosmetik-CSS (<style id=cosmeticV1Css>)", flush=True)
except Exception as _cv1_e:
    print("cosmetic-v1 FEHLER:", type(_cv1_e).__name__, _cv1_e, flush=True)
{DASH_BLOCK_END}
'''


# =============================================================================
# Hilfsfunktionen
# =============================================================================
def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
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
    if os.geteuid() == 0 and uid is not None and gid is not None:
        try:
            os.chown(path, uid, gid)
        except OSError:
            pass


def _atomic_write_text(
    path: str, content: str, mode: int | None = None, owner: str | None = None
) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    orig_mode: int | None = None
    if mode is None and os.path.exists(path):
        try:
            orig_mode = os.stat(path).st_mode & 0o777
        except OSError:
            orig_mode = 0o644
    target_mode = mode if mode is not None else (orig_mode if orig_mode is not None else 0o644)
    fd, tmp_path = tempfile.mkstemp(prefix=".cosmetic_v1_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, target_mode)
        if owner:
            uid, gid = _get_target_uid_gid(owner)
            _chown_if_root(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        cp = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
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
# 1. dashboard.py patchen (CSS-Hook, 3 Kachel-in-Kachel-Boxen, Umlaute)
# =============================================================================
DASH_NESTED_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    # 1. usbwBox (Basis-Kachel)
    (
        '\'<div class="card" id="usbwBox" style="margin-top:16px;border:1px solid #334155;border-radius:12px;padding:12px">\'',
        '\'<div class="card" id="usbwBox" style="margin-top:12px;border:none;border-top:1px solid #334155;border-radius:0;padding:12px 0 0 0">\'',
    ),
    # 2. usbwBox (erweiterte Kachel)
    (
        '\'<div class="%s" id="usbwBox"%s style="margin-top:16px;border:1px solid #334155;border-radius:12px;padding:12px">\'',
        '\'<div class="%s" id="usbwBox"%s style="margin-top:12px;border:none;border-top:1px solid #334155;border-radius:0;padding:12px 0 0 0">\'',
    ),
    # 3. dr3FunkLink (verschachtelte Drohnen-Link-Box in /funk-Kachel)
    (
        (
            '\'<div id="dr3FunkLink" style="margin:6px 0 8px;padding:6px 10px;border:1px solid #334155;\'\n'
            '        \'border-radius:8px;background:#0f172a;font-size:.86rem;display:flex;align-items:center;\''
        ),
        (
            '\'<div id="dr3FunkLink" style="margin:8px 0 6px;padding:8px 0 0 0;border:none;border-top:1px solid #334155;\'\n'
            '        \'border-radius:0;background:transparent;font-size:.86rem;display:flex;align-items:center;\''
        ),
    ),
)

DASH_UMLAUT_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    # Pushover-Hinweistext: Umlaute + behutsame Kuerzung (Sicherheitshinweis "Kein Mesh" bleibt!)
    (
        "Standard aus. Abstand gegen Wiederholung. Kein Mesh. Leeres Feld behaelt den Schluessel. USV: Spitzboden und UG-DSL.",
        "Standard aus · Kein Mesh · Leeres Feld behält den Schlüssel · USV: Spitzboden &amp; UG-DSL.",
    ),
    # Sichtbare Fehlermeldungen
    (
        'why = "Pruefsumme stimmt nicht"',
        'why = "Prüfsumme stimmt nicht"',
    ),
    (
        '"Pruefsumme der Datei %s stimmt nicht (nicht die gepinnte Zwischenstelle)"',
        '"Prüfsumme der Datei %s stimmt nicht (nicht die gepinnte Zwischenstelle)"',
    ),
)


def patch_dashboard_py(text: str) -> tuple[str, dict[str, int]]:
    """Patched dashboard.py idempotent: CSS-Hook, 3 verschachtelte Boxen, sichtbare Umlaute."""
    out = text
    nested_applied = 0
    umlaut_applied = 0

    for old, new in DASH_NESTED_REPLACEMENTS:
        if old in out:
            out = out.replace(old, new, 1)
            nested_applied += 1
        elif new in out:
            nested_applied += 1

    for old, new in DASH_UMLAUT_REPLACEMENTS:
        if old in out:
            out = out.replace(old, new, 1)
            umlaut_applied += 1
        elif new in out:
            umlaut_applied += 1

    # CSS-Hook idempotent einfuegen/ersetzen vor dem letzten if __name__ == "__main__":
    block_re = re.compile(
        re.escape(DASH_BLOCK_START) + r".*?" + re.escape(DASH_BLOCK_END) + r"\n?",
        re.S,
    )
    if block_re.search(out):
        out = block_re.sub(lambda _m: DASH_COSMETIC_BLOCK, out, count=1)
    else:
        matches = list(re.finditer(r'(?m)^if __name__\s*==\s*["\']__main__["\']\s*:', out))
        if matches:
            pos = matches[-1].start()
            out = out[:pos] + DASH_COSMETIC_BLOCK + out[pos:]
        else:
            sep = "" if out.endswith("\n") else "\n"
            out = out + sep + DASH_COSMETIC_BLOCK

    ast.parse(out)
    return out, {"nested_boxes": nested_applied, "dash_umlauts": umlaut_applied}


# =============================================================================
# 2. drohnen_page.py patchen (Card-Optik, Tabelle, sichtbare Umlaute)
# =============================================================================
DROHNEN_CSS_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (
        ".card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px 14px;margin-bottom:12px;box-sizing:border-box}",
        ".card{background:var(--card,#111827);border:1px solid #1e293b;border-radius:12px;padding:12px;margin-bottom:12px;box-sizing:border-box;min-width:0;overflow-wrap:break-word}",
    ),
    (
        ".card h2{margin:0 0 8px;font-size:1.05rem;font-weight:650;color:#f8fafc;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}",
        ".card h2{margin:0 0 8px;font-size:1rem;font-weight:650;color:#f8fafc;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;min-width:0}",
    ),
    (
        ".dr-badge{display:inline-block;padding:2px 7px;border-radius:6px;font-size:.78rem;font-weight:650;border:1px solid #475569;background:#0f172a;color:#cbd5e1}",
        ".dr-badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:.78rem;font-weight:650;border:1px solid #475569;background:#0f172a;color:#cbd5e1}",
    ),
    (
        ".dr-btn{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:7px;padding:5px 10px;font-size:.82rem;font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:5px}",
        ".dr-btn{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:8px;padding:5px 10px;font-size:.82rem;font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:5px}",
    ),
    (
        ".dr-tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}",
        ".dr-tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;max-width:100%}",
    ),
    (
        "table.dr-tbl th,table.dr-tbl td{text-align:left;padding:6px 7px;border-bottom:1px solid #334155;vertical-align:top}",
        "table.dr-tbl th,table.dr-tbl td{text-align:left;padding:6px 7px;border-bottom:1px solid #334155;vertical-align:top;overflow-wrap:break-word;min-width:0}",
    ),
)

DROHNEN_UMLAUT_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("| Max. Hoehe: ", "| Max. Höhe: "),
    ("| Hoehe: ", "| Höhe: "),
    ("resume-faehig", "resume-fähig"),
    ('· Hoehe: " + fmtNum(item.height_agl', '· Höhe: " + fmtNum(item.height_agl'),
    ("'<span>Max. Hoehe: '", "'<span>Max. Höhe: '"),
    (">Pruefsumme: ", ">Prüfsumme: "),
    ('· Hoehe: " + fmtNum(p.alt', '· Höhe: " + fmtNum(p.alt'),
    ("<th>Hoehe</th>", "<th>Höhe</th>"),
)


def patch_drohnen_page_py(text: str) -> tuple[str, dict[str, int]]:
    """Patched drohnen_page.py idempotent: Optik angleichen + sichtbare Umlaute."""
    out = text
    css_applied = 0
    umlaut_applied = 0

    for old, new in DROHNEN_CSS_REPLACEMENTS:
        if old in out:
            out = out.replace(old, new, 1)
            css_applied += 1
        elif new in out:
            css_applied += 1

    for old, new in DROHNEN_UMLAUT_REPLACEMENTS:
        if old in out:
            out = out.replace(old, new, 1)
            umlaut_applied += 1
        elif new in out:
            umlaut_applied += 1

    ast.parse(out)
    return out, {"drohnen_css": css_applied, "drohnen_umlauts": umlaut_applied}


# =============================================================================
# 3. zusatzinfo.py patchen (flex-wrap + overflow-wrap fuer iPhone)
# =============================================================================
ZUSATZINFO_CSS_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (
        '".zi-h{display:flex!important;align-items:center;gap:.4em;cursor:pointer}"',
        '".zi-h{display:flex!important;align-items:center;gap:.4em;cursor:pointer;flex-wrap:wrap;min-width:0;overflow-wrap:break-word}"',
    ),
    (
        '".zi-bar{display:flex;gap:6px;align-items:center;justify-content:flex-end;font-size:.78rem;color:#94a3b8;margin:0 0 4px}"',
        '".zi-bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;justify-content:flex-end;font-size:.78rem;color:#94a3b8;margin:0 0 4px}.zi{min-width:0;overflow-wrap:break-word}"',
    ),
)


def patch_zusatzinfo_py(text: str) -> tuple[str, int]:
    """Patched zusatzinfo.py idempotent: flex-wrap & overflow-wrap."""
    out = text
    applied = 0
    for old, new in ZUSATZINFO_CSS_REPLACEMENTS:
        if old in out:
            out = out.replace(old, new, 1)
            applied += 1
        elif new in out:
            applied += 1
    ast.parse(out)
    return out, applied


# =============================================================================
# 4. fullcheck.sh Pins aktualisieren (DASH_SHA16/BYTES & ZUS_SHA16/BYTES)
# =============================================================================
def _update_pin_pair(fc_text: str, prefix: str, file_path: str) -> str:
    sha16 = _sha256_file(file_path)[:16]
    size = os.path.getsize(file_path)
    sh_sha_repl = f'{prefix}_SHA16="$' + "{FC_" + prefix + "_SHA16:-" + sha16 + '}"'
    sh_bytes_repl = f'{prefix}_BYTES="$' + "{FC_" + prefix + "_BYTES:-" + str(size) + '}"'
    out = re.sub(
        rf'(?m)^{prefix}_SHA16="\$\{{FC_{prefix}_SHA16:-[^}}]*\}}"',
        lambda _m: sh_sha_repl,
        fc_text,
    )
    out = re.sub(
        rf'(?m)^{prefix}_SHA16="[0-9a-fA-F]+"',
        lambda _m: f'{prefix}_SHA16="{sha16}"',
        out,
    )
    out = re.sub(
        rf'(?m)^{prefix}_BYTES="\$\{{FC_{prefix}_BYTES:-[^}}]*\}}"',
        lambda _m: sh_bytes_repl,
        out,
    )
    out = re.sub(
        rf"(?m)^{prefix}_BYTES=[0-9]+",
        lambda _m: f"{prefix}_BYTES={size}",
        out,
    )
    return out


def update_fullcheck_pins(fc_text: str, dash_path: str, zus_path: str | None) -> str:
    out = _update_pin_pair(fc_text, "DASH", dash_path)
    if zus_path and os.path.isfile(zus_path):
        out = _update_pin_pair(out, "ZUS", zus_path)
    return out


# =============================================================================
# 5. Live-Verifikation Dashboard + CSS + Security-Header + ALFA + Tracebacks
# =============================================================================
def verify_live_dashboard(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    rc_r, _, err_r = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
    if rc_r != 0:
        raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err_r.strip()[:250]}")

    t0 = time.monotonic()
    boot_ok = False
    root_body = b""
    root_headers: dict[str, str] = {}
    while (time.monotonic() - t0) < 120.0:
        code, body, hdrs = _http_get(base + "/", timeout=25.0)
        if code == 200 and len(body) > 200:
            boot_ok = True
            root_body = body
            root_headers = hdrs
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    css_root = b"cosmeticV1Css" in root_body
    if not css_root:
        raise RuntimeError("cosmeticV1Css fehlt auf /")

    headers_ok = 0
    missing_hdrs: list[str] = []
    for hname, expected in REQUIRED_SECURITY_HEADERS:
        actual = root_headers.get(hname.lower(), "")
        if actual and (expected in actual or actual == expected):
            headers_ok += 1
        else:
            missing_hdrs.append(f"{hname} (got={actual!r})")
    if missing_hdrs:
        raise RuntimeError(f"Fehlende Security-Header auf /: {', '.join(missing_hdrs)}")

    ok_eps = 0
    css_drohnen = False
    for ep in HEALTH_ENDPOINTS:
        code, body, _hdrs = _http_get(base + ep, timeout=25.0)
        if code != 200:
            raise RuntimeError(f"Endpunkt {ep} lieferte HTTP {code}")
        if ep == "/drohnen":
            css_drohnen = b"cosmeticV1Css" in body
            if not css_drohnen:
                raise RuntimeError("cosmeticV1Css fehlt auf /drohnen")
        if ep.startswith("/api/"):
            data = json.loads(body.decode("utf-8", errors="replace"))
            if not isinstance(data, dict) or not data.get("ok"):
                raise RuntimeError(f"API {ep} ohne ok=true")
        ok_eps += 1

    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa_state = (out_a.strip() or "unknown") if rc_a == 0 else (out_a.strip() or "inactive")
    alfa_detail = alfa_state
    if alfa_state == "active":
        st_path = os.path.join(app_dir, "alfa_status.json")
        if not os.path.isfile(st_path):
            st_path = "/run/prepper-alfa/status.json"
        if os.path.isfile(st_path):
            try:
                st = json.loads(_read_text(st_path))
                ver = st.get("version") or "ok"
                rss = st.get("rss_mb")
                if rss is not None:
                    alfa_detail = f"active(version={ver}, rss={rss}MB)"
                else:
                    alfa_detail = f"active(version={ver})"
            except Exception:
                alfa_detail = "active"

    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "--since", f"@{since_epoch}", "--no-pager", "-q"],
        timeout=15.0,
    )
    tracebacks = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tracebacks > 0:
        raise RuntimeError(f"{tracebacks} Traceback(s) im Journal nach Neustart")

    return {
        "port": port,
        "boot_s": boot_s,
        "endpoints_ok": ok_eps,
        "endpoints_total": len(HEALTH_ENDPOINTS),
        "css_injected": bool(css_root and css_drohnen),
        "headers_ok": headers_ok,
        "headers_total": len(REQUIRED_SECURITY_HEADERS),
        "alfa": alfa_detail,
        "tracebacks": tracebacks,
    }


def rollback_from_backup(backup_dir: str, targets: dict[str, str]) -> None:
    uid, gid = _get_target_uid_gid(OWNER_USER)
    for name, dest in targets.items():
        src = os.path.join(backup_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dest)
            _chown_if_root(dest, uid, gid)


# =============================================================================
# 6. Selftest (offline, gegen echte Kopien des Live-Stands)
# =============================================================================
class _MockResponse:
    def __init__(self, body: bytes, status_code: int = 200, ctype: str = "text/html; charset=utf-8"):
        self.status_code = status_code
        self.headers = {"Content-Type": ctype}
        self._data = body

    def get_data(self) -> bytes:
        return self._data

    def set_data(self, data: bytes) -> None:
        self._data = data


class _MockFlaskApp:
    def __init__(self) -> None:
        self.after_request_funcs: dict[Any, list[Any]] = {}


def _find_selftest_sources() -> dict[str, str]:
    roots = [
        "/workspace/kaeswasser-pr-20261219",
        "/home/fmg/prepper-dashboard",
        "/workspace/kaeswasser-sync/tree",
    ]
    found: dict[str, str] = {}
    for fn in ("dashboard.py", "drohnen_page.py", "zusatzinfo.py", "fullcheck.sh"):
        for r in roots:
            p = os.path.join(r, fn)
            if os.path.isfile(p):
                found[fn] = p
                break
        if fn == "drohnen_page.py" and fn not in found:
            alt = "/workspace/alfa_s3_build/drohnen_page.py"
            if os.path.isfile(alt):
                found[fn] = alt
    return found


def run_selftest() -> int:
    passed = 0

    def chk(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"SELFTEST FAIL: {msg}")
        passed += 1

    srcs = _find_selftest_sources()
    for req in ("dashboard.py", "drohnen_page.py", "zusatzinfo.py", "fullcheck.sh"):
        chk(req in srcs, f"Quelldatei {req} fuer Selftest gefunden")

    with tempfile.TemporaryDirectory(prefix="cosmetic_v1_st_") as td:
        app_dir = os.path.join(td, "prepper-dashboard")
        bak_dir = os.path.join(td, "backup")
        os.makedirs(app_dir)
        os.makedirs(bak_dir)

        dst_dash = os.path.join(app_dir, "dashboard.py")
        dst_dr = os.path.join(app_dir, "drohnen_page.py")
        dst_zus = os.path.join(app_dir, "zusatzinfo.py")
        dst_fc = os.path.join(td, "fullcheck.sh")

        shutil.copy2(srcs["dashboard.py"], dst_dash)
        shutil.copy2(srcs["drohnen_page.py"], dst_dr)
        shutil.copy2(srcs["zusatzinfo.py"], dst_zus)
        shutil.copy2(srcs["fullcheck.sh"], dst_fc)

        orig_bytes = {
            "dashboard.py": _read_bytes(dst_dash),
            "drohnen_page.py": _read_bytes(dst_dr),
            "zusatzinfo.py": _read_bytes(dst_zus),
            "fullcheck.sh": _read_bytes(dst_fc),
        }
        for name, dst in (
            ("dashboard.py", dst_dash),
            ("drohnen_page.py", dst_dr),
            ("zusatzinfo.py", dst_zus),
            ("fullcheck.sh", dst_fc),
        ):
            shutil.copy2(dst, os.path.join(bak_dir, name))

        # --- Lauf 1: Apply ---
        d1, d_stat = patch_dashboard_py(_read_text(dst_dash))
        _atomic_write_text(dst_dash, d1)
        dr1, dr_stat = patch_drohnen_page_py(_read_text(dst_dr))
        _atomic_write_text(dst_dr, dr1)
        z1, z_cnt = patch_zusatzinfo_py(_read_text(dst_zus))
        _atomic_write_text(dst_zus, z1)
        fc1 = update_fullcheck_pins(_read_text(dst_fc), dst_dash, dst_zus)
        _atomic_write_text(dst_fc, fc1)

        # Syntax & py_compile
        for name, p in (("dashboard.py", dst_dash), ("drohnen_page.py", dst_dr), ("zusatzinfo.py", dst_zus)):
            ast.parse(_read_text(p))
            py_compile.compile(p, doraise=True)
            chk(True, f"ast + py_compile {name}")

        # Zaehler & Inhalte pruefen
        chk(d_stat["nested_boxes"] == 3, f"nested_boxes == 3 (got {d_stat['nested_boxes']})")
        chk(d_stat["dash_umlauts"] == 3, f"dash_umlauts == 3 (got {d_stat['dash_umlauts']})")
        chk(dr_stat["drohnen_css"] == 6, f"drohnen_css == 6 (got {dr_stat['drohnen_css']})")
        chk(dr_stat["drohnen_umlauts"] == 8, f"drohnen_umlauts == 8 (got {dr_stat['drohnen_umlauts']})")
        chk(z_cnt == 2, f"zusatzinfo_css == 2 (got {z_cnt})")

        # Keine sichtbaren ae/oe/ue-Reste in Zielstellen
        chk("behaelt den Schluessel" not in d1, "dashboard: kein 'behaelt den Schluessel'")
        chk("behält den Schlüssel" in d1, "dashboard: 'behält den Schlüssel' vorhanden")
        chk("Kein Mesh" in d1, "dashboard: Sicherheitshinweis 'Kein Mesh' erhalten")
        chk('"Pruefsumme stimmt nicht"' not in d1, "dashboard: kein 'Pruefsumme stimmt nicht'")
        chk('"Prüfsumme stimmt nicht"' in d1, "dashboard: 'Prüfsumme stimmt nicht' vorhanden")
        chk("Pruefsumme der Datei %s stimmt nicht" not in d1, "dashboard: kein 'Pruefsumme der Datei'")
        chk("Prüfsumme der Datei %s stimmt nicht" in d1, "dashboard: 'Prüfsumme der Datei' vorhanden")

        # Sicherheits-Warnbox bakRestorePanel unveraendert
        chk('id="bakRestorePanel" style="display:none;margin-top:10px;padding:10px;border-radius:8px;border:1px solid #ea580c;background:#431407"' in d1, "bakRestorePanel unveraendert")

        # 3 verschachtelte Boxen flach
        chk('id="usbwBox" style="margin-top:16px;border:1px solid #334155;border-radius:12px;padding:12px"' not in d1, "usbwBox1 flach")
        chk('id="usbwBox"%s style="margin-top:16px;border:1px solid #334155;border-radius:12px;padding:12px"' not in d1, "usbwBox2 flach")
        chk('id="dr3FunkLink" style="margin:6px 0 8px;padding:6px 10px;border:1px solid #334155;' not in d1, "dr3FunkLink flach")
        chk('id="dr3FunkLink" style="margin:8px 0 6px;padding:8px 0 0 0;border:none;border-top:1px solid #334155;' in d1, "dr3FunkLink border-top aktiv")

        # drohnen_page.py Checks
        chk("Hoehe" not in dr1, "drohnen_page: 0 'Hoehe' im UI")
        chk("Pruefsumme" not in dr1, "drohnen_page: 0 'Pruefsumme' im UI")
        chk("resume-faehig" not in dr1, "drohnen_page: 0 'resume-faehig' im UI")
        chk("<th>Höhe</th>" in dr1, "drohnen_page: <th>Höhe</th> vorhanden")
        chk(">Prüfsumme: " in dr1, "drohnen_page: >Prüfsumme: vorhanden")
        chk("background:var(--card,#111827);border:1px solid #1e293b;border-radius:12px" in dr1, "drohnen_page: .card angeglichen")
        chk("border-radius:999px" in dr1, "drohnen_page: .dr-badge 999px")

        # zusatzinfo.py Checks
        chk("flex-wrap:wrap;min-width:0;overflow-wrap:break-word" in z1, "zusatzinfo: .zi-h gehaertet")
        chk(".zi{min-width:0;overflow-wrap:break-word}" in z1, "zusatzinfo: .zi gehaertet")

        # hardening-v1 weiter vorhanden (falls in Quelldatei)
        if "hardening-v1" in orig_bytes["dashboard.py"].decode("utf-8", errors="ignore"):
            chk("hardening-v1" in d1, "hardening-v1 Block erhalten")

        # Hook-Ausfuehrung im Mock-Flask testen
        m_blk = re.search(
            re.escape(DASH_BLOCK_START) + r".*?" + re.escape(DASH_BLOCK_END),
            d1,
            re.S,
        )
        chk(m_blk is not None, "cosmetic-v1 Block in dashboard.py vorhanden")
        mock_app = _MockFlaskApp()
        ns: dict[str, Any] = {"app": mock_app}
        exec(compile(m_blk.group(0), "<cosmetic-v1>", "exec"), ns)
        funcs = mock_app.after_request_funcs.get(None, [])
        chk(len(funcs) == 1, "after_request Hook genau 1x registriert")
        hook = funcs[0]

        # HTML-Antwort bekommt <style id="cosmeticV1Css"> vor </head>
        r_html = _MockResponse(b"<!doctype html><html><head><title>T</title></head><body><div class='card'></div></body></html>")
        hook(r_html)
        chk(b'<style id="cosmeticV1Css">' in r_html.get_data(), "Hook injiziert cosmeticV1Css")
        chk(r_html.get_data().index(b"cosmeticV1Css") < r_html.get_data().index(b"</head>"), "CSS vor </head>")

        # Idempotenz auf derselben Response
        before_2 = r_html.get_data()
        hook(r_html)
        chk(r_html.get_data() == before_2, "Hook injiziert nicht doppelt")

        # JSON-Antwort bleibt unberuehrt
        r_json = _MockResponse(b'{"ok":true}', 200, "application/json")
        hook(r_json)
        chk(r_json.get_data() == b'{"ok":true}', "JSON unberuehrt")

        # 500-Antwort bleibt unberuehrt
        r_err = _MockResponse(b"<html><head></head><body>err</body></html>", 500, "text/html")
        hook(r_err)
        chk(b"cosmeticV1Css" not in r_err.get_data(), "HTTP 500 unberuehrt")

        # fullcheck.sh Pins pruefen
        d_sha16 = _sha256_file(dst_dash)[:16]
        d_sz = str(os.path.getsize(dst_dash))
        z_sha16 = _sha256_file(dst_zus)[:16]
        z_sz = str(os.path.getsize(dst_zus))
        chk(d_sha16 in fc1 and d_sz in fc1, "fullcheck.sh DASH_SHA16/DASH_BYTES aktualisiert")
        chk(z_sha16 in fc1 and z_sz in fc1, "fullcheck.sh ZUS_SHA16/ZUS_BYTES aktualisiert")

        rc_bn, _, err_bn = _run_cmd(["bash", "-n", dst_fc], timeout=10.0)
        chk(rc_bn == 0, f"fullcheck.sh bash -n OK ({err_bn.strip()})")

        # --- Lauf 2: 2x Apply Idempotenz (Byte-fuer-Byte) ---
        snap1 = {
            "dashboard.py": _read_bytes(dst_dash),
            "drohnen_page.py": _read_bytes(dst_dr),
            "zusatzinfo.py": _read_bytes(dst_zus),
            "fullcheck.sh": _read_bytes(dst_fc),
        }
        d2, d_stat2 = patch_dashboard_py(_read_text(dst_dash))
        _atomic_write_text(dst_dash, d2)
        dr2, dr_stat2 = patch_drohnen_page_py(_read_text(dst_dr))
        _atomic_write_text(dst_dr, dr2)
        z2, z_cnt2 = patch_zusatzinfo_py(_read_text(dst_zus))
        _atomic_write_text(dst_zus, z2)
        fc2 = update_fullcheck_pins(_read_text(dst_fc), dst_dash, dst_zus)
        _atomic_write_text(dst_fc, fc2)

        chk(_read_bytes(dst_dash) == snap1["dashboard.py"], "2x Apply Idempotenz dashboard.py")
        chk(_read_bytes(dst_dr) == snap1["drohnen_page.py"], "2x Apply Idempotenz drohnen_page.py")
        chk(_read_bytes(dst_zus) == snap1["zusatzinfo.py"], "2x Apply Idempotenz zusatzinfo.py")
        chk(_read_bytes(dst_fc) == snap1["fullcheck.sh"], "2x Apply Idempotenz fullcheck.sh")
        chk(d_stat2 == d_stat and dr_stat2 == dr_stat and z_cnt2 == z_cnt, "2x Apply Zaehler stabil")

        # --- Rollback (Byte-fuer-Byte) ---
        rollback_from_backup(
            bak_dir,
            {
                "dashboard.py": dst_dash,
                "drohnen_page.py": dst_dr,
                "zusatzinfo.py": dst_zus,
                "fullcheck.sh": dst_fc,
            },
        )
        chk(_read_bytes(dst_dash) == orig_bytes["dashboard.py"], "Rollback dashboard.py Byte-fuer-Byte")
        chk(_read_bytes(dst_dr) == orig_bytes["drohnen_page.py"], "Rollback drohnen_page.py Byte-fuer-Byte")
        chk(_read_bytes(dst_zus) == orig_bytes["zusatzinfo.py"], "Rollback zusatzinfo.py Byte-fuer-Byte")
        chk(_read_bytes(dst_fc) == orig_bytes["fullcheck.sh"], "Rollback fullcheck.sh Byte-fuer-Byte")

    total_umlauts = d_stat["dash_umlauts"] + dr_stat["drohnen_umlauts"]
    print(
        f"SELFTEST OK cosmetic-v1: checks={passed}/{passed}, "
        f"umlaut_fixes={total_umlauts}, nested_boxes={d_stat['nested_boxes']}"
    )
    return 0


# =============================================================================
# 7. Hauptprogramm (Live-Apply auf BND-Prepper)
# =============================================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="Kosmetik-Patch cosmetic-v1 fuer BND-Prepper")
    ap.add_argument("--selftest", action="store_true", help="Offline-Selbsttest ausfuehren")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR, help="Projektverzeichnis")
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT, help="Backup-Wurzelverzeichnis")
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    dash_path = os.path.join(app_dir, "dashboard.py")
    dr_path = os.path.join(app_dir, "drohnen_page.py")
    zus_path = os.path.join(app_dir, "zusatzinfo.py")
    fc_path = _find_fullcheck(app_dir)

    if not os.path.isfile(dash_path):
        print(f"FEHLER: {dash_path} nicht gefunden", file=sys.stderr)
        return 2

    ts = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(args.backup_root, f"{MARKER}-{ts}")
    os.makedirs(backup_dir, exist_ok=True)
    uid, gid = _get_target_uid_gid(OWNER_USER)
    _chown_if_root(backup_dir, uid, gid)

    targets: dict[str, str] = {"dashboard.py": dash_path}
    if os.path.isfile(dr_path):
        targets["drohnen_page.py"] = dr_path
    if os.path.isfile(zus_path):
        targets["zusatzinfo.py"] = zus_path
    if fc_path and os.path.isfile(fc_path):
        targets["fullcheck.sh"] = fc_path

    for name, src in targets.items():
        shutil.copy2(src, os.path.join(backup_dir, name))

    since_epoch = int(time.time())
    try:
        dash_new, d_stat = patch_dashboard_py(_read_text(dash_path))
        _atomic_write_text(dash_path, dash_new, owner=OWNER_USER)
        py_compile.compile(dash_path, doraise=True)

        dr_umlauts = 0
        if os.path.isfile(dr_path):
            dr_new, dr_stat = patch_drohnen_page_py(_read_text(dr_path))
            _atomic_write_text(dr_path, dr_new, owner=OWNER_USER)
            py_compile.compile(dr_path, doraise=True)
            dr_umlauts = dr_stat["drohnen_umlauts"]

        if os.path.isfile(zus_path):
            zus_new, _ = patch_zusatzinfo_py(_read_text(zus_path))
            _atomic_write_text(zus_path, zus_new, owner=OWNER_USER)
            py_compile.compile(zus_path, doraise=True)

        if fc_path and os.path.isfile(fc_path):
            fc_new = update_fullcheck_pins(
                _read_text(fc_path),
                dash_path,
                zus_path if os.path.isfile(zus_path) else None,
            )
            _atomic_write_text(fc_path, fc_new, owner=OWNER_USER)

        info = verify_live_dashboard(app_dir, since_epoch)
        total_umlauts = d_stat["dash_umlauts"] + dr_umlauts
        print(
            f"OK {MARKER}: port={info['port']}, boot={info['boot_s']}s, "
            f"endpoints={info['endpoints_ok']}/{info['endpoints_total']}(200), "
            f"css_injected={info['css_injected']}, umlaut_fixes={total_umlauts}, "
            f"nested_boxes={d_stat['nested_boxes']}, "
            f"headers={info['headers_ok']}/{info['headers_total']}, "
            f"alfa={info['alfa']}, tracebacks={info['tracebacks']}"
        )
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> starte Rollback aus {backup_dir}", file=sys.stderr)
        try:
            rollback_from_backup(backup_dir, targets)
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        except Exception as rb_exc:
            print(f"ROLLBACK-FEHLER: {rb_exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
