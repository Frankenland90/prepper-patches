#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-diagnose-verbesserungen.py

Behebt die drei freigegebenen Punkte aus dem 6h-Diagnosebericht (20.12.2026) fuer Frank:
  A. /api/zeit HTTP 404 (12x):
     Ursache: In dashboard.py (selftest_lageuhr) stand 'assert lk.acquire(False)'
     hinter 'if _IMPORT_ASSERTS:'. Da _IMPORT_ASSERTS im Betrieb standardmaessig False
     ist, lief lk.acquire(False) nie, und 'finally: lk.release()' warf beim Start
     'RuntimeError: release unlocked lock'. Dadurch uebersprang lageUhr das Registrieren
     der Route /api/zeit und des Hooks _lu_after, waehrend piZeit weiterhin /api/zeit
     abfragte.
     Fix: Lock vor 'if _IMPORT_ASSERTS:' erwerben und im finally nur bei Erfolg freigeben.
     /api/time bleibt vollstaendig unveraendert.

  B. Fehlende Kartenkacheln /karte/res/tiles/8/138/86..89.png (HTTP 404):
     Ursache: prepper-tiles-teil4.sh speichert BKG TopPlusOpen im Umkreis 200 km um
     Kalchreuth (Zoom 8: x=133..137, y=85..89). x=138 liegt bei ~210 km oestlich knapp
     ausserhalb der Abdeckung. Der Wide-Layer auf /karte hatte keine bounds, und
     _t4_res() lieferte fuer fehlende Kacheln HTTP 404 (Diagnose-Rauschen).
     Fix:
       1) _t4_res() liefert fuer gueltige, lokal nicht vorhandene Kacheln unter tiles/
          eine 1x1 transparente PNG mit HTTP 200 (X-Tile-Fallback: 1) statt 404.
          Ungueltige Pfade und fehlende Leaflet-Dateien liefern weiterhin 404.
       2) Wide-TileLayer in _T4_MAP_JS und _KV_JS erhaelt bounds fuer r_wide_km (200 km),
          damit Leaflet ausserhalb der Offline-Abdeckung keine unnoetigen Abrufe startet.
     Drohnen-Kacheln (/static/drohnen-tiles/...) bleiben unveraendert.

  C. Irrefuehrender Neustart-Eintrag ("35 x prepper-dashboard neustart NRestarts 0"):
     Ursache: prepper_log.sammeln() protokollierte 'NRestarts 0' alle 10 Minuten als
     Art 'neustart', obwohl kein Neustart stattfand.
     Fix:
       1) prepper_log.sammeln() schreibt 'neustart' nur noch, wenn NRestarts > 0 ist.
          Echte Neustarts (NRestarts >= 1) werden weiterhin protokolliert.
       2) prepper_log.bericht() blendet historische 'neustart / NRestarts 0'-Eintraege
          in Uebersicht und Zeitleiste aus, sodass auch der laufende 6h-Bericht sofort
          sauber ist.

  - fullcheck.sh Pins (DASH_SHA16, DASH_BYTES) werden automatisch aktualisiert.
  - Automatische Sicherung, Eigentuemer fmg:fmg, Healthchecks, automatischer Rollback.

Aufruf:
  sudo python3 /home/fmg/apply-diagnose-verbesserungen.py
  python3 apply-diagnose-verbesserungen.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import importlib.util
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

MARKER = "diagnose-verbesserungen-v2"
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


# =============================================================================
# 1. dashboard.py patchen (A: /api/zeit Lock-Fix, B: /karte Kachel-Fallback + bounds)
# =============================================================================
_OLD_LU_LOCK = """    if _IMPORT_ASSERTS:
        assert lk.acquire(False)
    try:
        uhr["t"] = 500.0
        v3 = _lu_status(runner, lambda: uhr["t"], cache, lk)
        if _IMPORT_ASSERTS:
            assert n["n"] == 2 and v3["sync"] == "gruen", "gesperrt: Cache statt Abfrage"
    finally:
        lk.release()"""

_NEW_LU_LOCK = """    _lu_acq = lk.acquire(False)  # diagnose-verbesserungen: Lock auch bei _IMPORT_ASSERTS=False sauber erwerben
    if _IMPORT_ASSERTS:
        assert _lu_acq
    try:
        uhr["t"] = 500.0
        v3 = _lu_status(runner, lambda: uhr["t"], cache, lk)
        if _IMPORT_ASSERTS:
            assert n["n"] == 2 and v3["sync"] == "gruen", "gesperrt: Cache statt Abfrage"
    finally:
        if _lu_acq:
            lk.release()"""

_OLD_T4_RES = """def _t4_res(p):
    \"\"\"Karte: Leaflet + Offline-Kacheln aus <Dashboard>/static (nur diese Muster, unabhaengig vom Flask-static-Ordner).\"\"\"
    from flask import send_from_directory, abort
    if not _T4_RES_RE.match(p or ""):
        abort(404)
    try:
        return send_from_directory(_t4_static(), p, max_age=86400)
    except TypeError:
        return send_from_directory(_t4_static(), p)"""

_NEW_T4_RES = """_T4_EMPTY_PNG = (
    b"\\x89PNG\\r\\n\\x1a\\n\\x00\\x00\\x00\\rIHDR\\x00\\x00\\x00\\x01\\x00\\x00\\x00\\x01"
    b"\\x08\\x06\\x00\\x00\\x00\\x1f\\x15\\xc4\\x89\\x00\\x00\\x00\\x0bIDATx\\x9cc\\x60"
    b"\\x00\\x02\\x00\\x00\\x05\\x00\\x01z^\\xab?\\x00\\x00\\x00\\x00IEND\\xaeB\\x60\\x82"
)
_T4_TILE_RE = _t4_re.compile(r"^tiles/[0-9]{1,2}/[0-9]{1,5}/[0-9]{1,5}\\.png$")


def _t4_tile_fallback():
    from flask import Response
    resp = Response(_T4_EMPTY_PNG, status=200, mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    resp.headers["X-Tile-Fallback"] = "1"
    return resp


def _t4_404():
    from flask import Response
    return Response("not found", status=404, mimetype="text/plain")


def _t4_res(p):
    \"\"\"Karte: Leaflet + Offline-Kacheln aus <Dashboard>/static (nur diese Muster). Fehlende echte Kachel -> transparente PNG, sonst 404.\"\"\"
    from flask import send_from_directory
    p = p or ""
    if not _T4_RES_RE.match(p):
        return _t4_404()
    is_tile = bool(_T4_TILE_RE.match(p))
    try:
        root = _t4_static()
        if not os.path.isfile(os.path.join(root, p)):
            return _t4_tile_fallback() if is_tile else _t4_404()
        try:
            return send_from_directory(root, p, max_age=86400)
        except TypeError:
            return send_from_directory(root, p)
    except Exception:
        return _t4_tile_fallback() if is_tile else _t4_404()"""

_OLD_WIDE_LAYER = (
    "L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',"
    "{maxNativeZoom:T.z_wide||10,maxZoom:13,minZoom:0,attribution:att,errorTileUrl:blank}).addTo(map);"
)

_NEW_WIDE_LAYER = (
    "var dw=(T.r_wide_km||200)/111.32,dwe=(T.r_wide_km||200)/(111.32*Math.cos(h.lat*Math.PI/180));\n"
    "L.tileLayer('/karte/res/tiles/{z}/{x}/{y}.png',"
    "{maxNativeZoom:T.z_wide||10,maxZoom:13,minZoom:0,"
    "bounds:[[h.lat-dw,h.lon-dwe],[h.lat+dw,h.lon+dwe]],attribution:att,errorTileUrl:blank}).addTo(map);"
)


def patch_dashboard(src: str) -> tuple[str, int]:
    out = src
    changes = 0

    # A: selftest_lageuhr Lock-Fix
    if _NEW_LU_LOCK in out:
        pass
    elif _OLD_LU_LOCK in out:
        if out.count(_OLD_LU_LOCK) != 1:
            raise RuntimeError("dashboard.py: Anker selftest_lageuhr nicht eindeutig")
        out = out.replace(_OLD_LU_LOCK, _NEW_LU_LOCK, 1)
        changes += 1
    else:
        raise RuntimeError("dashboard.py: Anker selftest_lageuhr nicht gefunden")

    # B1: _t4_res 1x1 PNG-Fallback fuer fehlende Offline-Kacheln ausserhalb Abdeckung
    if "_T4_TILE_RE = " in out and "def _t4_tile_fallback():" in out:
        pass
    elif _OLD_T4_RES in out:
        if out.count(_OLD_T4_RES) != 1:
            raise RuntimeError("dashboard.py: Anker _t4_res nicht eindeutig")
        out = out.replace(_OLD_T4_RES, _NEW_T4_RES, 1)
        changes += 1
    else:
        raise RuntimeError("dashboard.py: Anker _t4_res nicht gefunden")

    # B2: Wide-TileLayer in _T4_MAP_JS und _KV_JS mit 200-km-Bounds versehen
    if out.count(_NEW_WIDE_LAYER) >= 2 and _OLD_WIDE_LAYER not in out:
        pass
    elif _OLD_WIDE_LAYER in out:
        n_layers = out.count(_OLD_WIDE_LAYER)
        out = out.replace(_OLD_WIDE_LAYER, _NEW_WIDE_LAYER)
        changes += n_layers
    else:
        raise RuntimeError("dashboard.py: Anker Wide-TileLayer (/karte/res/tiles) nicht gefunden")

    ast.parse(out)
    return out, changes


# =============================================================================
# 2. prepper_log.py patchen (C: keine "neustart / NRestarts 0"-Meldungen)
# =============================================================================
_OLD_PL_SAMMELN = """    if shutil.which("systemctl"):
        try:
            out = subprocess.run(
                ["systemctl", "show", "-p", "NRestarts", "--value", "prepper-dashboard.service"],
                capture_output=True, text=True, timeout=3,
            )
            wert = (out.stdout or "").strip() or "0"
            notiere(base, "prepper-dashboard", "neustart", "NRestarts %s" % wert, now=now)
        except (OSError, subprocess.TimeoutExpired):
            pass"""

_NEW_PL_SAMMELN = """    if shutil.which("systemctl"):
        try:
            out = subprocess.run(
                ["systemctl", "show", "-p", "NRestarts", "--value", "prepper-dashboard.service"],
                capture_output=True, text=True, timeout=3,
            )
            wert = (out.stdout or "").strip() or "0"
            try:
                n_restarts = int(wert)
            except ValueError:
                n_restarts = 0
            if n_restarts > 0:
                notiere(base, "prepper-dashboard", "neustart", "NRestarts %d" % n_restarts, now=now)
        except (OSError, subprocess.TimeoutExpired):
            pass"""

_OLD_PL_BERICHT_ROWS = """    zeilen = ["Diagnosebericht %s seit %s" % (spec, berlin(now - dauer)), ""]
    haeufig = {}
    for _t, quelle, art, text, _d, _k in rows:"""

_NEW_PL_BERICHT_ROWS = """    rows = [
        r for r in rows
        if not (r[2] == "neustart" and str(r[3] or "").strip().lower() == "nrestarts 0")
    ]
    zeilen = ["Diagnosebericht %s seit %s" % (spec, berlin(now - dauer)), ""]
    haeufig = {}
    for _t, quelle, art, text, _d, _k in rows:"""


def patch_prepper_log(src: str) -> tuple[str, int]:
    out = src
    changes = 0

    if "if n_restarts > 0:" in out and 'notiere(base, "prepper-dashboard", "neustart", "NRestarts %d" % n_restarts, now=now)' in out:
        pass
    elif _OLD_PL_SAMMELN in out:
        if out.count(_OLD_PL_SAMMELN) != 1:
            raise RuntimeError("prepper_log.py: Anker sammeln/NRestarts nicht eindeutig")
        out = out.replace(_OLD_PL_SAMMELN, _NEW_PL_SAMMELN, 1)
        changes += 1
    else:
        raise RuntimeError("prepper_log.py: Anker sammeln/NRestarts nicht gefunden")

    if 'if not (r[2] == "neustart" and str(r[3] or "").strip().lower() == "nrestarts 0")' in out:
        pass
    elif _OLD_PL_BERICHT_ROWS in out:
        if out.count(_OLD_PL_BERICHT_ROWS) != 1:
            raise RuntimeError("prepper_log.py: Anker bericht/rows nicht eindeutig")
        out = out.replace(_OLD_PL_BERICHT_ROWS, _NEW_PL_BERICHT_ROWS, 1)
        changes += 1
    else:
        raise RuntimeError("prepper_log.py: Anker bericht/rows nicht gefunden")

    ast.parse(out)
    return out, changes


# =============================================================================
# 3. fullcheck.sh Pins aktualisieren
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
# 4. Anwenden & Rollback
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
    stats = {"dashboard": 0, "prepper_log": 0, "fullcheck": 0}
    dash_path = os.path.join(app_dir, "dashboard.py")
    pl_path = os.path.join(app_dir, "prepper_log.py")

    if not os.path.isfile(dash_path):
        raise FileNotFoundError(f"dashboard.py fehlt: {dash_path}")
    if not os.path.isfile(pl_path):
        raise FileNotFoundError(f"prepper_log.py fehlt: {pl_path}")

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

    pl_old = _read_text(pl_path)
    pl_new, pl_n = patch_prepper_log(pl_old)
    if pl_new != pl_old:
        _atomic_write_text(pl_path, pl_new)
        py_compile.compile(
            pl_path,
            doraise=True,
            cfile=os.path.join(tempfile.gettempdir(), MARKER + "-pl.pyc"),
        )
        stats["prepper_log"] = pl_n

    if fc_path and os.path.isfile(fc_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1

    return stats


# =============================================================================
# 5. Live-Verifikation auf BND-Prepper
# =============================================================================
def probe_invalid_baseline(port: int) -> int:
    try:
        st, _b, _h = _http_req(f"http://127.0.0.1:{port}/karte/res/tiles/ungueltig.txt", timeout=25.0)
        return st
    except Exception:
        return 0


def verify_live(port: int, since_ts: str, fc_path: str | None, invalid_baseline: int = 404) -> dict[str, Any]:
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

    # 5/5 Sicherheits-Header pruefen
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

    # A: /api/time und /api/zeit muessen beide 200 liefern
    st_time, _b_time, _ = _http_req(f"{base}/api/time", timeout=25.0)
    if st_time != 200:
        raise RuntimeError(f"GET /api/time status={st_time}")

    st_zeit, b_zeit, _ = _http_req(f"{base}/api/zeit", timeout=25.0)
    if st_zeit != 200:
        raise RuntimeError(f"GET /api/zeit status={st_zeit}")
    try:
        j_zeit = json.loads(b_zeit.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"/api/zeit kein gueltiges JSON: {exc}")
    if not isinstance(j_zeit, dict) or not j_zeit.get("ok") or not isinstance(j_zeit.get("ms"), int):
        raise RuntimeError(f"/api/zeit unerwartete Antwort: {j_zeit!r}")

    # B: /karte + fehlende Kachel 8/138/86.png -> 200 PNG, ungueltiger Pfad -> 404
    st_karte, _b_karte, _ = _http_req(f"{base}/karte", timeout=25.0)
    if st_karte != 200:
        raise RuntimeError(f"GET /karte status={st_karte}")

    st_tile, b_tile, h_tile = _http_req(f"{base}/karte/res/tiles/8/138/86.png", timeout=25.0)
    if st_tile != 200:
        raise RuntimeError(f"GET /karte/res/tiles/8/138/86.png status={st_tile}")
    if not b_tile.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("GET /karte/res/tiles/8/138/86.png lieferte keine PNG-Daten")

    st_bad, b_bad, h_bad = _http_req(f"{base}/karte/res/tiles/ungueltig.txt", timeout=25.0)
    if h_bad.get("x-tile-fallback") == "1" or b_bad.startswith(b"\x89PNG"):
        raise RuntimeError(f"Ungueltiger /karte/res-Pfad bekam Kachel-Fallback (HTTP {st_bad})")
    if st_bad != 404 and invalid_baseline == 404:
        raise RuntimeError(f"Ungueltiger /karte/res-Pfad lieferte {st_bad} statt 404")

    # C: /api/logbericht?zeitraum=6h darf kein 'prepper-dashboard neustart NRestarts 0' enthalten
    st_lb, b_lb, _ = _http_req(f"{base}/api/logbericht?zeitraum=6h", timeout=25.0)
    if st_lb != 200:
        raise RuntimeError(f"GET /api/logbericht status={st_lb}")
    try:
        j_lb = json.loads(b_lb.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"/api/logbericht kein gueltiges JSON: {exc}")
    lb_txt = str(j_lb.get("text") or "")
    if "prepper-dashboard neustart NRestarts 0" in lb_txt:
        raise RuntimeError("Diagnosebericht enthaelt weiterhin 'prepper-dashboard neustart NRestarts 0'")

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
    if "lageUhr FEHLER:" in out_j:
        raise RuntimeError("lageUhr FEHLER im Journal von prepper-dashboard gefunden")

    # fullcheck.sh ausfuehren (nur melden, nicht allein wegen Start-Verzoegerung abbrechen)
    fc_rc: int | str = "none"
    if fc_path and os.path.isfile(fc_path):
        rc_fc, _o_fc, _e_fc = _run_cmd(["bash", fc_path], timeout=150.0)
        fc_rc = rc_fc

    return {
        "port": port,
        "boot_s": boot_s,
        "headers": f"{hdr_ok}/{len(REQUIRED_SECURITY_HEADERS)}",
        "api_time": st_time,
        "api_zeit": st_zeit,
        "karte": st_karte,
        "tile_8_138_86": st_tile,
        "tile_fallback": h_tile.get("x-tile-fallback", "0"),
        "invalid_path": st_bad,
        "invalid_vorher": invalid_baseline,
        "logbericht": st_lb,
        "alfa": alfa_state,
        "tracebacks": tb_count,
        "fullcheck_rc": fc_rc,
    }


# =============================================================================
# 6. Selbsttest (--selftest)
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
            "/workspace/bkg-kacheln/sim2/dashboard.py",
            "/home/fmg/prepper-dashboard/dashboard.py",
        ])
        pl_src = _find_sample_file([
            "/workspace/ana/ffwarn/live/prepper-dashboard/prepper_log.py",
            "/home/fmg/prepper-dashboard/prepper_log.py",
        ])
        fc_src = _find_sample_file([
            "/workspace/bkg-kacheln/sim2/fullcheck.sh",
            "/home/fmg/fullcheck.sh",
        ])

        if not dash_src or not pl_src:
            raise RuntimeError(f"Testdateien nicht gefunden (dash={dash_src}, pl={pl_src})")

        app_dir = os.path.join(tmp, "app")
        os.makedirs(app_dir, exist_ok=True)
        dash_dst = os.path.join(app_dir, "dashboard.py")
        pl_dst = os.path.join(app_dir, "prepper_log.py")
        fc_dst = os.path.join(tmp, "fullcheck.sh")
        shutil.copy2(dash_src, dash_dst)
        shutil.copy2(pl_src, pl_dst)
        if fc_src:
            shutil.copy2(fc_src, fc_dst)

        orig_dash_sha = _sha256_file(dash_dst)
        orig_pl_sha = _sha256_file(pl_dst)

        # Backup anlegen fuer Rollback-Test am Ende
        bak_dir = os.path.join(tmp, "bak")
        os.makedirs(bak_dir, exist_ok=True)
        shutil.copy2(dash_dst, os.path.join(bak_dir, "dashboard.py"))
        shutil.copy2(pl_dst, os.path.join(bak_dir, "prepper_log.py"))

        # Test 1: Erster Patch-Lauf
        st1 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st1["dashboard"] >= 3, f"Unerwartete dashboard-Aenderungen: {st1}"
        assert st1["prepper_log"] == 2, f"Unerwartete prepper_log-Aenderungen: {st1}"
        if fc_src:
            assert st1["fullcheck"] == 1, f"fullcheck-Pins nicht aktualisiert: {st1}"

        # Test 2: Idempotenz
        sha_dash_1 = _sha256_file(dash_dst)
        sha_pl_1 = _sha256_file(pl_dst)
        st2 = apply_files(app_dir, fc_dst if fc_src else None)
        assert st2 == {"dashboard": 0, "prepper_log": 0, "fullcheck": 0}, f"Nicht idempotent: {st2}"
        assert _sha256_file(dash_dst) == sha_dash_1 and _sha256_file(pl_dst) == sha_pl_1

        # Test 3: Item A - lageUhr registriert /api/zeit bei _IMPORT_ASSERTS=False UND True
        patched_dash = _read_text(dash_dst)
        i_lu = patched_dash.index("# ===== lageUhr:")
        j_lu = patched_dash.index("# ===== /lageUhr =====") + len("# ===== /lageUhr =====")
        lu_block = patched_dash[i_lu:j_lu]

        class _FakeApp:
            def __init__(self) -> None:
                self.view_functions: dict[str, Any] = {}
                self.after_request_funcs: dict[Any, list[Any]] = {}
                self.rules: list[tuple[str, str, Any]] = []

            def add_url_rule(self, rule: str, endpoint: str | None = None, view_func: Any = None, methods: Any = None) -> None:
                self.rules.append((rule, endpoint or "", methods))
                if endpoint:
                    self.view_functions[endpoint] = view_func

            def after_request(self, f: Any) -> None:
                self.after_request_funcs.setdefault(None, []).append(f)

        for ia in (False, True):
            fa = _FakeApp()
            ns: dict[str, Any] = {"app": fa, "_IMPORT_ASSERTS": ia}
            exec(compile(lu_block, "lageUhr", "exec"), ns)
            assert ns["LU_STATE"] == {"route": 1, "hook": 1}, f"lageUhr fehlgeschlagen bei _IMPORT_ASSERTS={ia}: {ns['LU_STATE']}"
            assert any(r[0] == "/api/zeit" for r in fa.rules), f"/api/zeit nicht registriert bei _IMPORT_ASSERTS={ia}"

        # Test 4: Item B - _t4_res PNG-Fallback + 404 bei ungueltigem Pfad + Wide-Bounds in JS
        assert patched_dash.count(_NEW_WIDE_LAYER) >= 2, "Wide-TileLayer bounds fehlen"
        assert _OLD_WIDE_LAYER not in patched_dash, "Alter Wide-TileLayer noch vorhanden"

        static_dir = os.path.join(tmp, "static")
        os.makedirs(os.path.join(static_dir, "tiles", "8", "135"), exist_ok=True)
        real_tile = b"\x89PNG\r\n\x1a\nREAL_TILE_BYTES"
        with open(os.path.join(static_dir, "tiles", "8", "135", "87.png"), "wb") as fh:
            fh.write(real_tile)

        i_res = patched_dash.index("_T4_RES_RE = ")
        j_res = patched_dash.index("\n\ndef _t4_api_map():", i_res)
        res_block = patched_dash[i_res:j_res]

        class _FakeAbort(Exception):
            def __init__(self, code: int) -> None:
                self.code = code

        class _FakeResponse:
            def __init__(self, data: bytes, status: int = 200, mimetype: str = "") -> None:
                self.data = data
                self.status_code = status
                self.mimetype = mimetype
                self.headers: dict[str, str] = {}

        def _fake_abort(code: int) -> None:
            raise _FakeAbort(code)

        def _fake_send(directory: str, filename: str, max_age: int | None = None) -> _FakeResponse:
            fp = os.path.join(directory, filename)
            if not os.path.isfile(fp):
                raise _FakeAbort(404)
            return _FakeResponse(open(fp, "rb").read(), status=200, mimetype="image/png")

        fake_flask = type("flask", (), {
            "Response": _FakeResponse,
            "send_from_directory": staticmethod(_fake_send),
            "abort": staticmethod(_fake_abort),
        })
        orig_flask = sys.modules.get("flask")
        sys.modules["flask"] = fake_flask  # type: ignore[assignment]
        try:
            res_ns: dict[str, Any] = {"os": os, "_t4_re": re, "_t4_static": lambda: static_dir}
            exec(compile(res_block, "_t4_res", "exec"), res_ns)
            fn_res = res_ns["_t4_res"]

            # Vorhandene Kachel -> echte Bytes
            r_ok = fn_res("tiles/8/135/87.png")
            assert r_ok.status_code == 200 and r_ok.data == real_tile

            # Fehlende Kachel ausserhalb Abdeckung -> 200 transparente 1x1 PNG
            r_fb = fn_res("tiles/8/138/86.png")
            assert r_fb.status_code == 200 and r_fb.mimetype == "image/png"
            assert r_fb.data.startswith(b"\x89PNG\r\n\x1a\n") and len(r_fb.data) == 68
            assert r_fb.headers.get("X-Tile-Fallback") == "1"

            # Ungueltiger Pfad -> 404
            for bad_p in ("tiles/ungueltig.txt", "tiles/bad.png", "../etc/passwd", "tiles/8/138/x.png", "leaflet/leaflet.js", ""):
                rb = fn_res(bad_p)
                assert rb.status_code == 404 and "X-Tile-Fallback" not in rb.headers, f"Erwartete 404 fuer {bad_p!r}"
            # Ausnahmezweig: _t4_static wirft -> gueltige Kachel 200 Fallback, ungueltig 404
            def _boom():
                raise OSError("static weg")
            res_ns["_t4_static"] = _boom
            assert fn_res("tiles/8/138/87.png").status_code == 200
            assert fn_res("tiles/ungueltig.txt").status_code == 404
            assert fn_res("leaflet/leaflet.js").status_code == 404
            res_ns["_t4_static"] = lambda: static_dir
        finally:
            if orig_flask is not None:
                sys.modules["flask"] = orig_flask
            else:
                sys.modules.pop("flask", None)

        # Test 5: Item C - prepper_log.py selftest + NRestarts=0 vs NRestarts=2
        spec = importlib.util.spec_from_file_location("prepper_log_st", pl_dst)
        assert spec and spec.loader
        pl_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pl_mod)
        assert pl_mod.selftest() == "logbericht ok"

        lb_dir = os.path.join(tmp, "lb")
        os.makedirs(lb_dir, exist_ok=True)
        orig_which = pl_mod.shutil.which
        orig_run = pl_mod.subprocess.run
        fake_nr = {"val": "0"}

        def _mock_which(name: str) -> str | None:
            return "/usr/bin/systemctl" if name == "systemctl" else None

        def _mock_run(cmd: list[str], **kwargs: Any) -> Any:
            return type("R", (), {"stdout": fake_nr["val"] + "\n", "returncode": 0})()

        pl_mod.shutil.which = _mock_which
        pl_mod.subprocess.run = _mock_run
        try:
            # Bei NRestarts=0 darf kein neustart-Eintrag entstehen
            fake_nr["val"] = "0"
            pl_mod.sammeln(lb_dir, now=10000)
            rep0 = pl_mod.bericht(lb_dir, "6h", now=10060)
            assert "neustart" not in rep0, f"NRestarts 0 wurde dennoch protokolliert:\n{rep0}"

            # Historische NRestarts-0-Zeile in DB wird in bericht() ausgeblendet
            pl_mod.notiere(lb_dir, "prepper-dashboard", "neustart", "NRestarts 0", now=10010)
            rep_hist = pl_mod.bericht(lb_dir, "6h", now=10060)
            assert "NRestarts 0" not in rep_hist, f"Historische NRestarts-0-Zeile sichtbar:\n{rep_hist}"

            # Echter Neustart (NRestarts=2) wird weiterhin protokolliert und angezeigt
            fake_nr["val"] = "2"
            pl_mod.sammeln(lb_dir, now=10100)
            rep2 = pl_mod.bericht(lb_dir, "6h", now=10160)
            assert "prepper-dashboard neustart NRestarts 2" in rep2, f"Echter Neustart fehlt:\n{rep2}"
        finally:
            pl_mod.shutil.which = orig_which
            pl_mod.subprocess.run = orig_run

        # Test 6: fullcheck.sh Pins pruefen
        if fc_src:
            fc_txt = _read_text(fc_dst)
            new_sha16 = _sha256_file(dash_dst)[:16]
            new_sz = os.path.getsize(dash_dst)
            assert new_sha16 in fc_txt and str(new_sz) in fc_txt, "fullcheck.sh Pins stimmen nicht"

        # Test 7: Rollback stellt Original exakt wieder her
        rollback_from_backup(bak_dir, {"dashboard.py": dash_dst, "prepper_log.py": pl_dst})
        assert _sha256_file(dash_dst) == orig_dash_sha
        assert _sha256_file(pl_dst) == orig_pl_sha

        print(f"SELFTEST OK ({MARKER}): 7/7 Pruefungen bestanden (A: /api/zeit Lock-Fix, B: Kachel-Fallback nur echte Kachelnamen + 404 sonst + Bounds, C: NRestarts>0+Filter, Idempotenz, Pins, Rollback)")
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
        "prepper_log.py": os.path.join(app_dir, "prepper_log.py"),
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

    invalid_baseline = probe_invalid_baseline(port) if not args.no_restart else 404
    try:
        stats = apply_files(app_dir, fc_path)
        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not args.no_restart:
            rc, _out, err = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
            if rc != 0:
                raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen (rc={rc}): {err.strip()}")
            info = verify_live(port, since_ts, fc_path, invalid_baseline)
        else:
            info = {"port": port, "boot_s": 0.0, "no_restart": True}

        parts = [f"{k}={v}" for k, v in info.items()]
        parts.append(f"changes={stats['dashboard']}/{stats['prepper_log']}/{stats['fullcheck']}")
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
