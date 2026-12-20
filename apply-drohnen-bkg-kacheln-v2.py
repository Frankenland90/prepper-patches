#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-drohnen-bkg-kacheln.py

Stellt den Offline-Kachel-Downloader fuer /drohnen (5 km um Kalchreuth, Zoom 13-18)
von OpenStreetMap (blockiert automatische Downloads mit "418 Access blocked") auf
BKG TopPlusOpen WMTS (Datenlizenz Deutschland - Namensnennung 2.0, dl-de/by-2-0) um.

Aenderungen:
  1. drohnen_tiles_fetch.py:
     - WMTS-Quelle: https://sgx.geodatenzentrum.de/wmts_topplus_open/tile/1.0.0/web/default/WEBMERCATOR/{z}/{y}/{x}.png
       (Achtung WMTS-Reihenfolge: {z}/{y}/{x}; lokale Ablage bleibt static/drohnen-tiles/{z}/{x}/{y}.png)
     - Gedrosselt (<= 2 Req/s, 0,55 s Abstand) und resume-faehig wie bisher
     - Pruefung auf HTTP 200, gueltigen image/*-Content-Type, nicht-leere PNG-Daten,
       x-blocked-Header und bekannte OSM-Sperrbilder (418 Access blocked)
     - Bereits gespeicherte OSM-Sperrbilder werden nicht gezaehlt und beim naechsten Lauf ersetzt
     - Schreibt static/drohnen-tiles/quelle.json mit BKG-Quellenangabe und Lizenz
     - Meldet tile_source und tile_attribution in tile_inventory()
  2. drohnen_page.py:
     - Zeigt die BKG-Quellenangabe ("Kartendarstellung: © BKG (<Jahr>) dl-de/by-2-0")
       fuer die lokalen Offline-Kacheln auf der Drohnen-Karte an
     - Behaelt die funktionierende Online-OSM-Ebene sowie den /karte-Fallback unveraendert bei
     - Statusanzeige "Offline-Kacheln (5 km, Zoom 13–18)" mit sauberem Fortschritt & Umlauten
  3. fullcheck.sh:
     - Pruefsummen-Pins aus aktueller dashboard.py abgleichen (falls abweichend)

Sicherheits- und Betriebsregeln:
  - Alles in try/except, keine Platzhalter, bestehende Logik (Kosmetik, CSP, 5/5 Header,
    Same-Origin-Pruefung, Sonden-Stufen, ALFA) bleibt vollstaendig erhalten
  - CSP bleibt unveraendert (lokale Kacheln ueber 'self', Online-OSM weiter erlaubt)
  - Kein automatischer Massendownload beim Einspielen (Start nur per Knopf)
  - Idempotent, Backup unter /home/fmg/prepper-patch-backups/, automatischer Rollback
  - Rechte & Eigentuemer fmg:fmg bleiben erhalten

Aufruf:
  sudo python3 /home/fmg/apply-drohnen-bkg-kacheln.py
  python3 /workspace/apply-drohnen-bkg-kacheln.py --selftest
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

MARKER = "drohnen-bkg-kacheln"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

OSM_TILE_HOST = "https://tile.openstreetmap.org"
BKG_WMTS_TEMPLATE = (
    "https://sgx.geodatenzentrum.de/wmts_topplus_open/tile/1.0.0/web/default/WEBMERCATOR/{z}/{y}/{x}.png"
)
BKG_PROBE_URL = (
    "https://sgx.geodatenzentrum.de/wmts_topplus_open/tile/1.0.0/web/default/WEBMERCATOR/13/2793/4349.png"
)
BKG_PROBE_UA = "BND-Prepper-DrohnenTiles/1.0 (Einzeltest-Kachel; BKG TopPlusOpen dl-de/by-2-0)"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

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
# 1. drohnen_tiles_fetch.py patchen (BKG TopPlusOpen WMTS z/y/x)
# =============================================================================
OLD_DTF_SOURCE_BLOCK = '''TILE_URL_TEMPLATE = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "PrepperDashboard-DrohnenKarte/1.0 (local offline cache; Kalchreuth 5km)"'''

NEW_DTF_SOURCE_BLOCK = '''TILE_SOURCE = "BKG TopPlusOpen"
TILE_LICENSE = "dl-de/by-2-0"
TILE_LICENSE_URL = "https://www.govdata.de/dl-de/by-2-0"
# BKG TopPlusOpen WMTS (WEBMERCATOR): Reihenfolge zwingend {z}/{y}/{x}.png; lokale Ablage bleibt {z}/{x}/{y}.png
TILE_URL_TEMPLATE = "https://sgx.geodatenzentrum.de/wmts_topplus_open/tile/1.0.0/web/default/WEBMERCATOR/{z}/{y}/{x}.png"
USER_AGENT = "BND-Prepper-DrohnenTiles/1.0 (privates Offline-Dashboard Kalchreuth; BKG TopPlusOpen dl-de/by-2-0; <= 2 Req/s)"


def bkg_attribution(year: int | None = None) -> str:
    """Liefert die verpflichtende BKG-Quellenangabe fuer TopPlusOpen (dl-de/by-2-0)."""
    try:
        y = int(year) if year else datetime.date.today().year
    except Exception:
        y = 2026
    return f"Kartendarstellung: © BKG ({y}) dl-de/by-2-0"


def build_tile_url(z: int, x: int, y: int) -> str:
    """Erzeugt die BKG-WMTS-Kachel-URL in der Reihenfolge {z}/{y}/{x}.png."""
    return TILE_URL_TEMPLATE.format(z=int(z), y=int(y), x=int(x))


def _write_quelle_json(app_dir: str) -> None:
    """Schreibt static/drohnen-tiles/quelle.json mit Lizenz- und Quellenhinweis."""
    try:
        qpath = os.path.join(tiles_root_dir(app_dir), "quelle.json")
        _atomic_write_json(
            qpath,
            {
                "source": TILE_SOURCE,
                "attribution": bkg_attribution(),
                "license": TILE_LICENSE,
                "license_url": TILE_LICENSE_URL,
                "wmts_template": TILE_URL_TEMPLATE,
                "updated_at": _utc_iso(),
            },
        )
    except Exception:
        pass'''

OLD_DTF_INV_FIELDS = '''        "bkg_max_zoom": bkg_max_z,
        "bkg_attribution": bkg_attr,
        "zooms": [int(z_min), int(z_max)],'''

NEW_DTF_INV_FIELDS = '''        "bkg_max_zoom": bkg_max_z,
        "bkg_attribution": bkg_attr,
        "tile_source": TILE_SOURCE,
        "tile_attribution": bkg_attribution(),
        "tile_license": TILE_LICENSE,
        "zooms": [int(z_min), int(z_max)],'''

OLD_DTF_DOWNLOAD_BLOCK = '''        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if int(resp.status) != 200:
                return False, f"HTTP {resp.status}", 0.0
            x_blocked = ""
            try:
                x_blocked = str(resp.headers.get("x-blocked") or "").strip()
            except Exception:
                x_blocked = ""
            if x_blocked:
                return False, f"OSM-Sperre (x-blocked): {x_blocked[:120]}", 0.0
            data = resp.read(512 * 1024)
        if is_blocked_tile_bytes(data):
            return False, "OSM-Sperrbild (418 Access blocked) verworfen", 0.0
        if not data.startswith(PNG_MAGIC) or len(data) < 64:
            return False, "ungueltige PNG-Daten", 0.0
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".tmp." + str(os.getpid())
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dst)
        return True, "", 0.0
    except urllib.error.HTTPError as exc:
        ra = 0.0
        try:
            if exc.code in (429, 503):
                ra = max(2.0, min(30.0, float(exc.headers.get("Retry-After", "5"))))
        except Exception:
            ra = 5.0
        return False, f"HTTP {exc.code}", ra'''

NEW_DTF_DOWNLOAD_BLOCK = '''        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if int(resp.status) != 200:
                return False, f"HTTP {resp.status}", 0.0
            x_blocked = ""
            ctype = ""
            try:
                x_blocked = str(resp.headers.get("x-blocked") or "").strip()
                ctype = str(resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            except Exception:
                x_blocked = ""
                ctype = ""
            if x_blocked:
                return False, f"Quelle gesperrt (x-blocked): {x_blocked[:120]}", 0.0
            if ctype and not ctype.startswith("image/"):
                return False, f"ungueltiger Content-Type: {ctype[:60]}", 0.0
            data = resp.read(1024 * 1024)
        if not data:
            return False, "leere Antwort", 0.0
        if is_blocked_tile_bytes(data):
            return False, "Sperrbild (418 Access blocked) verworfen", 0.0
        if not data.startswith(PNG_MAGIC) or len(data) < 64:
            return False, "ungueltige PNG-Daten", 0.0
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".tmp." + str(os.getpid())
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dst)
        return True, "", 0.0
    except urllib.error.HTTPError as exc:
        ra = 0.0
        try:
            if exc.code in (429, 503):
                ra = max(2.0, min(30.0, float(exc.headers.get("Retry-After", "5"))))
        except Exception:
            ra = 5.0
        if exc.code in (403, 418):
            return False, f"Quelle gesperrt (HTTP {exc.code})", 0.0
        return False, f"HTTP {exc.code}", ra'''

OLD_DTF_RUN_START = '''    _save_state(True)
    last_req_t = 0.0
    fetched_this_run = 0'''

NEW_DTF_RUN_START = '''    _write_quelle_json(app_dir)
    _save_state(True)
    last_req_t = 0.0
    fetched_this_run = 0
    consecutive_fatal = 0'''

OLD_DTF_URL_AND_ERR = '''            url = TILE_URL_TEMPLATE.format(z=z, x=x, y=y)
            ok, err, retry_s = _download_one(url, dst)
            fetched_this_run += 1
            if ok:
                present += 1
                downloaded += 1
            else:
                failed += 1
                if "OSM-Sperre" in err or "OSM-Sperrbild" in err:
                    last_error = "OpenStreetMap blockiert Kachel-Download (418 Access blocked) – keine Sperrbilder gespeichert"
                    break
                last_error = f"{z}/{x}/{y}: {err}"
                if retry_s > 0 and not _STOP_REQUESTED:
                    time.sleep(retry_s)'''

NEW_DTF_URL_AND_ERR = '''            url = build_tile_url(z, x, y)
            ok, err, retry_s = _download_one(url, dst)
            fetched_this_run += 1
            if ok:
                present += 1
                downloaded += 1
                consecutive_fatal = 0
            else:
                failed += 1
                if "x-blocked" in err or "Sperrbild" in err:
                    last_error = f"Kachel-Download abgebrochen ({err}) – keine Sperrbilder gespeichert"
                    break
                if "Quelle gesperrt" in err:
                    consecutive_fatal += 1
                    last_error = f"{z}/{x}/{y}: {err}"
                    if consecutive_fatal >= 5:
                        last_error = f"Kachel-Download abgebrochen ({err})"
                        break
                else:
                    consecutive_fatal = 0
                    last_error = f"{z}/{x}/{y}: {err}"
                if retry_s > 0 and not _STOP_REQUESTED:
                    time.sleep(retry_s)'''


def patch_drohnen_tiles_fetch_py(text: str) -> tuple[str, int]:
    """Patched drohnen_tiles_fetch.py idempotent auf BKG TopPlusOpen WMTS (z/y/x)."""
    out = text
    changes = 0
    for label, old, new in (
        ("source-url-helpers", OLD_DTF_SOURCE_BLOCK, NEW_DTF_SOURCE_BLOCK),
        ("inventory-bkg-fields", OLD_DTF_INV_FIELDS, NEW_DTF_INV_FIELDS),
        ("download-one-validation", OLD_DTF_DOWNLOAD_BLOCK, NEW_DTF_DOWNLOAD_BLOCK),
        ("run-fetch-init", OLD_DTF_RUN_START, NEW_DTF_RUN_START),
        ("run-fetch-url-err", OLD_DTF_URL_AND_ERR, NEW_DTF_URL_AND_ERR),
    ):
        if new in out:
            pass
        elif old in out:
            out = out.replace(old, new, 1)
            changes += 1
        else:
            raise RuntimeError(f"drohnen_tiles_fetch.py Anker nicht gefunden: {label}")
    ast.parse(out)
    return out, changes


# =============================================================================
# 2. drohnen_page.py patchen (BKG-Quellenangabe & saubere Statusanzeige)
# =============================================================================
OLD_PAGE_LOCAL_LAYER = '''  // Lokale Offline-OSM-Kacheln (Vorrang mit zIndex 4 sobald heruntergeladen)
  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {
    minZoom: 13,
    maxZoom: 18,
    maxNativeZoom: 18,
    errorTileUrl: blankPng,
    attribution: "Offline-Kacheln (OSM lokal)",
    zIndex: 4
  }).addTo(map);'''

NEW_PAGE_LOCAL_LAYER = '''  // Lokale Offline-Kacheln (BKG TopPlusOpen, Vorrang mit zIndex 4 sobald heruntergeladen)
  var localBkgAttr = (INIT.tiles && INIT.tiles.tile_attribution) || "Kartendarstellung: © BKG (2026) dl-de/by-2-0";
  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {
    minZoom: 13,
    maxZoom: 18,
    maxNativeZoom: 18,
    errorTileUrl: blankPng,
    attribution: localBkgAttr,
    zIndex: 4
  }).addTo(map);'''

OLD_PAGE_RENDER_STATUS = '''function renderTilesStatus(st){
  var el = document.getElementById("drTilesText");
  var btn = document.getElementById("drTilesBtn");
  if(!st || !el) return;
  var txt = "Offline-Kacheln (5 km, Zoom 13–18): " + (st.present || 0) + " / " + (st.total || 0) + " lokal (" + (st.pct || 0) + " %)";
  if(st.running) txt += " · Download aktiv (<= 2 Req/s)…";
  else if(st.finished) txt += " · Vollstaendig offline";
  if(st.last_error) txt += " · Hinweis: " + st.last_error;
  el.textContent = txt;
  if(btn){
    btn.disabled = Boolean(st.running || st.finished);
    btn.textContent = st.running ? "Laedt im Hintergrund…" : (st.finished ? "Kacheln vollstaendig" : "Offline-Kacheln laden");
  }
}'''

NEW_PAGE_RENDER_STATUS = '''function renderTilesStatus(st){
  var el = document.getElementById("drTilesText");
  var btn = document.getElementById("drTilesBtn");
  if(!st || !el) return;
  var txt = "Offline-Kacheln (5 km, Zoom 13–18): " + (st.present || 0) + " / " + (st.total || 0) + " lokal (" + (st.pct || 0) + " %)";
  if(st.running) txt += " · BKG-Download aktiv (<= 2 Req/s)…";
  else if(st.finished) txt += " · Vollständig offline (BKG)";
  if(st.last_error) txt += " · Hinweis: " + st.last_error;
  el.textContent = txt;
  if(btn){
    btn.disabled = Boolean(st.running || st.finished);
    btn.textContent = st.running ? "Lädt im Hintergrund…" : (st.finished ? "Kacheln vollständig" : "Offline-Kacheln laden");
  }
}'''


def patch_drohnen_page_py(text: str) -> tuple[str, int]:
    """Patched drohnen_page.py idempotent (BKG-Quellenangabe fuer lokale Kacheln + Statusanzeige)."""
    out = text
    changes = 0
    for label, old, new in (
        ("local-bkg-layer-attr", OLD_PAGE_LOCAL_LAYER, NEW_PAGE_LOCAL_LAYER),
        ("render-tiles-status", OLD_PAGE_RENDER_STATUS, NEW_PAGE_RENDER_STATUS),
    ):
        if new in out:
            pass
        elif old in out:
            out = out.replace(old, new, 1)
            changes += 1
        else:
            raise RuntimeError(f"drohnen_page.py Anker nicht gefunden: {label}")
    ast.parse(out)
    return out, changes


# =============================================================================
# 3. fullcheck.sh Pins aus aktueller dashboard.py aktualisieren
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
        src = os.path.join(backup_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dest)
            _chown_if_root(dest, uid, gid)


def apply_files(app_dir: str, fc_path: str | None) -> dict[str, int]:
    dash_path = os.path.join(app_dir, "dashboard.py")
    page_path = os.path.join(app_dir, "drohnen_page.py")
    fetch_path = os.path.join(app_dir, "drohnen_tiles_fetch.py")

    stats = {"drohnen_tiles_fetch": 0, "drohnen_page": 0, "fullcheck": 0}

    f_new, f_n = patch_drohnen_tiles_fetch_py(_read_text(fetch_path))
    if f_n:
        _atomic_write_text(fetch_path, f_new)
        py_compile.compile(
            fetch_path,
            doraise=True,
            cfile=os.path.join(tempfile.gettempdir(), MARKER + "-fetch.pyc"),
        )
        stats["drohnen_tiles_fetch"] = f_n

    p_new, p_n = patch_drohnen_page_py(_read_text(page_path))
    if p_n:
        _atomic_write_text(page_path, p_new)
        py_compile.compile(
            page_path,
            doraise=True,
            cfile=os.path.join(tempfile.gettempdir(), MARKER + "-page.pyc"),
        )
        stats["drohnen_page"] = p_n

    if fc_path and os.path.isfile(fc_path) and os.path.isfile(dash_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1

    return stats


# =============================================================================
# 5. Live-Verifikation auf BND-Prepper (ohne Massendownload!)
# =============================================================================
def _probe_single_bkg_tile() -> str:
    """Einzelne read-only Testkachel bei Kaeswasser (z13, ohne Dateisystem-Schreibzugriff)."""
    try:
        code, body, hdrs = _http_req(
            BKG_PROBE_URL,
            method="GET",
            headers={"User-Agent": BKG_PROBE_UA, "Accept": "image/png"},
            timeout=25.0,
        )
        if code == 200 and body.startswith(PNG_MAGIC) and len(body) >= 64:
            ct = hdrs.get("content-type", "")
            if not ct or ct.lower().startswith("image/"):
                return f"ok({len(body)}B)"
        if code == 0:
            return "offline"
        return f"http_{code}"
    except Exception as exc:
        return f"err({type(exc).__name__})"


def verify_live_dashboard(app_dir: str, since_epoch: int) -> dict[str, Any]:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    rc_r, _, err_r = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
    if rc_r != 0:
        raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err_r.strip()[:250]}")

    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, body, _h = _http_req(base + "/", method="GET", timeout=25.0)
        if code == 200 and len(body) > 200:
            boot_ok = True
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    code, body, hdrs = _http_req(base + "/drohnen", method="GET", timeout=30.0)
    if code != 200:
        raise RuntimeError(f"/drohnen lieferte HTTP {code}")
    if b"cosmeticV1Css" not in body:
        raise RuntimeError("cosmeticV1Css fehlt auf /drohnen (Kosmetik-Stand verloren?)")
    if b'"X-Drohnen-Action": "1"' not in body or b'"Content-Type": "application/json"' not in body:
        raise RuntimeError("Button-Header fuer /api/drohnen/tiles/fetch fehlt auf /drohnen")
    if b"https://tile.openstreetmap.org/{z}/{x}/{y}.png" not in body:
        raise RuntimeError("Online-OSM-Ebene fehlt auf /drohnen")
    if b"dl-de/by-2-0" not in body or b"localBkgAttr" not in body:
        raise RuntimeError("BKG-Quellenangabe fehlt auf /drohnen")

    csp = hdrs.get("content-security-policy", "")
    m = re.search(r"img-src([^;]*)", csp)
    img_tokens = m.group(1).split() if m else []
    if OSM_TILE_HOST not in img_tokens:
        raise RuntimeError("CSP img-src auf /drohnen ohne " + OSM_TILE_HOST)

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

    c_st, b_st, _ = _http_req(base + "/api/drohnen/tiles/status", method="GET", timeout=25.0)
    if c_st != 200:
        raise RuntimeError(f"GET /api/drohnen/tiles/status lieferte HTTP {c_st}")
    try:
        j_st = json.loads(b_st.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Antwort von /api/drohnen/tiles/status kein JSON: {exc}")
    if j_st.get("tile_source") != "BKG TopPlusOpen":
        raise RuntimeError(f"Unerwartete tile_source: {j_st.get('tile_source')!r}")
    if "dl-de/by-2-0" not in str(j_st.get("tile_attribution") or ""):
        raise RuntimeError(f"BKG-Quellenangabe fehlt in tiles/status: {j_st.get('tile_attribution')!r}")

    # dry_run-Check: startet keinen Massendownload, bestaetigt POST-Route
    c_ok, b_ok, _ = _http_req(
        base + "/api/drohnen/tiles/fetch",
        method="POST",
        headers={
            "Origin": base,
            "Referer": base + "/drohnen",
            "X-Drohnen-Action": "1",
            "Content-Type": "application/json",
        },
        data=b'{"dry_run": true}',
        timeout=25.0,
    )
    if c_ok != 200:
        raise RuntimeError(f"POST /api/drohnen/tiles/fetch (dry_run) lieferte HTTP {c_ok}")
    try:
        j_ok = json.loads(b_ok.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Antwort von /api/drohnen/tiles/fetch kein JSON: {exc}")
    if not (j_ok.get("ok") is True and j_ok.get("dry_run") is True and j_ok.get("started") is False):
        raise RuntimeError(f"Unerwartete dry_run-Antwort: {j_ok}")

    bkg_probe = _probe_single_bkg_tile()

    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa = out_a.strip() or "unknown"
    if alfa != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht aktiv ({alfa})")

    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "--since", f"@{since_epoch}", "--no-pager", "-q"],
        timeout=15.0,
    )
    tracebacks = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tracebacks:
        raise RuntimeError(f"{tracebacks} Traceback(s) im Journal nach Neustart")

    return {
        "port": port,
        "boot_s": boot_s,
        "headers_ok": headers_ok,
        "headers_total": len(REQUIRED_SECURITY_HEADERS),
        "tile_source": j_st.get("tile_source", ""),
        "bkg_probe": bkg_probe,
        "alfa": alfa,
        "tracebacks": tracebacks,
    }


# =============================================================================
# 6. Offline-Selbsttest (--selftest) inkl. z/y/x, Sperrbild-Ersatz, Rollback, Idempotenz
# =============================================================================
def _load_module_from_path(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Modul nicht ladbar: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def run_selftest() -> int:
    passed = 0

    def chk(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError("SELFTEST FEHLGESCHLAGEN: " + msg)
        passed += 1

    base_src = "/workspace/kaeswasser-pr-20261219"
    prev_patch_path = "/workspace/apply-drohnen-offline-kacheln.py"
    cos_patch_path = "/workspace/apply-cosmetic-v1.py"
    for req in (
        os.path.join(base_src, "dashboard.py"),
        os.path.join(base_src, "drohnen_page.py"),
        os.path.join(base_src, "drohnen_tiles_fetch.py"),
        os.path.join(base_src, "fullcheck.sh"),
        prev_patch_path,
    ):
        chk(os.path.isfile(req), f"Quelldatei vorhanden: {req}")

    td = tempfile.mkdtemp(prefix=MARKER + "-selftest-")
    try:
        app_dir = os.path.join(td, "prepper-dashboard")
        os.makedirs(app_dir, exist_ok=True)
        for fn in ("dashboard.py", "drohnen_page.py", "drohnen_tiles_fetch.py"):
            shutil.copy2(os.path.join(base_src, fn), os.path.join(app_dir, fn))
        fc_path = os.path.join(td, "fullcheck.sh")
        shutil.copy2(os.path.join(base_src, "fullcheck.sh"), fc_path)

        # Vorherigen Live-Stand (Kosmetik + drohnen-offline-kacheln) in Temp-Kopie herstellen
        if os.path.isfile(cos_patch_path):
            cos_mod = _load_module_from_path("_st_cos_v1", cos_patch_path)
            dp_c, _ = cos_mod.patch_drohnen_page_py(_read_text(os.path.join(app_dir, "drohnen_page.py")))
            _atomic_write_text(os.path.join(app_dir, "drohnen_page.py"), dp_c, owner=None)
        prev_mod = _load_module_from_path("_st_prev_offline", prev_patch_path)
        prev_mod.apply_files(app_dir, fc_path)

        targets = {
            "drohnen_tiles_fetch.py": os.path.join(app_dir, "drohnen_tiles_fetch.py"),
            "drohnen_page.py": os.path.join(app_dir, "drohnen_page.py"),
            "fullcheck.sh": fc_path,
        }
        orig_hashes = {k: _sha256_file(v) for k, v in targets.items()}
        bak_dir = os.path.join(td, "backup")
        os.makedirs(bak_dir, exist_ok=True)
        for name, src in targets.items():
            shutil.copy2(src, os.path.join(bak_dir, name))

        # 1. Erster Durchlauf
        stats1 = apply_files(app_dir, fc_path)
        chk(stats1["drohnen_tiles_fetch"] == 5, f"drohnen_tiles_fetch 5 Stellen gepatched ({stats1})")
        chk(stats1["drohnen_page"] == 2, f"drohnen_page 2 Stellen gepatched ({stats1})")

        after_hashes = {k: _sha256_file(v) for k, v in targets.items()}
        chk(after_hashes["drohnen_tiles_fetch.py"] != orig_hashes["drohnen_tiles_fetch.py"], "drohnen_tiles_fetch geaendert")
        chk(after_hashes["drohnen_page.py"] != orig_hashes["drohnen_page.py"], "drohnen_page geaendert")

        # 2. Idempotenz
        stats2 = apply_files(app_dir, fc_path)
        chk(all(v == 0 for v in stats2.values()), f"Idempotenz: 2. Lauf 0 Aenderungen ({stats2})")
        chk(
            {k: _sha256_file(v) for k, v in targets.items()} == after_hashes,
            "Idempotenz: SHA256 unveraendert",
        )

        # 3. Gepatchedes drohnen_tiles_fetch.py pruefen
        dtf = _load_module_from_path("drohnen_tiles_fetch", targets["drohnen_tiles_fetch.py"])
        chk(dtf.TILE_URL_TEMPLATE == BKG_WMTS_TEMPLATE, "TILE_URL_TEMPLATE ist BKG TopPlusOpen WMTS")
        chk("dl-de/by-2-0" in dtf.bkg_attribution() and "© BKG" in dtf.bkg_attribution(), "BKG-Quellenangabe korrekt")

        # WMTS URL-Reihenfolge zwingend {z}/{y}/{x}.png fuer verifizierte Kaeswasser-Kacheln
        u13 = dtf.build_tile_url(13, 4349, 2793)
        u16 = dtf.build_tile_url(16, 34798, 22350)
        u18 = dtf.build_tile_url(18, 139194, 89403)
        chk(u13.endswith("/WEBMERCATOR/13/2793/4349.png"), f"z13 URL-Reihenfolge z/y/x: {u13}")
        chk(u16.endswith("/WEBMERCATOR/16/22350/34798.png"), f"z16 URL-Reihenfolge z/y/x: {u16}")
        chk(u18.endswith("/WEBMERCATOR/18/89403/139194.png"), f"z18 URL-Reihenfolge z/y/x: {u18}")

        # Eingebauter Modul-Selbsttest
        st_out = dtf.selftest()
        chk("selftest ok" in st_out, f"drohnen_tiles_fetch.selftest ok: {st_out}")

        # Plan-Umfang und Inventar-Felder
        inv0 = dtf.tile_inventory(app_dir)
        chk(inv0["total"] == 13915, f"Plan Zoom 13-18 = 13915 Kacheln (ist {inv0['total']})")
        chk(inv0["tile_source"] == "BKG TopPlusOpen", "tile_source in tile_inventory")
        chk("dl-de/by-2-0" in inv0["tile_attribution"], "tile_attribution in tile_inventory")

        # 4. Gespeichertes OSM-Sperrbild wird NICHT gezaehlt und beim Download ersetzt
        fake_blocked = PNG_MAGIC + (b"B" * (6725 - len(PNG_MAGIC)))
        fake_blocked_hash = hashlib.sha256(fake_blocked).hexdigest()
        dtf.BLOCKED_TILE_SHA256S = frozenset(set(dtf.BLOCKED_TILE_SHA256S) | {fake_blocked_hash})
        z0, x0, y0 = dtf.compute_tile_plan(dtf.HOME_LAT, dtf.HOME_LON, dtf.RADIUS_KM, 13, 13)[0]
        dst0 = os.path.join(dtf.tiles_root_dir(app_dir), str(z0), str(x0), f"{y0}.png")
        os.makedirs(os.path.dirname(dst0), exist_ok=True)
        with open(dst0, "wb") as fh:
            fh.write(fake_blocked)

        chk(dtf.is_blocked_tile_file(dst0) is True, "Gespeichertes Sperrbild erkannt")
        chk(dtf.is_valid_png(dst0) is False, "is_valid_png lehnt Sperrbild ab")
        inv_blk = dtf.tile_inventory(app_dir, 13, 13)
        chk(inv_blk["present"] == 0, f"Sperrbild nicht als vorhanden gezaehlt (present={inv_blk['present']})")

        # Mocked HTTP-Antworten testen (ungueltig, leer, XML, Sperrbild, gueltiges BKG-PNG)
        class _FakeResp:
            def __init__(self, status: int, body: bytes, hdrs: dict[str, str]):
                self.status = status
                self._body = body
                self.headers = hdrs
            def read(self, n: int = -1) -> bytes:
                return self._body if n < 0 else self._body[:n]
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        orig_urlopen = dtf.urllib.request.urlopen
        seen_urls: list[str] = []
        valid_bkg_png = PNG_MAGIC + (b"\x01\x02\x03\x04" * 64)
        try:
            # a) Leere Antwort verworfen
            dtf.urllib.request.urlopen = lambda req, timeout=15.0: _FakeResp(200, b"", {"Content-Type": "image/png"})
            ok_e, err_e, _ = dtf._download_one(u13, dst0 + ".empty")
            chk(not ok_e and "leere" in err_e and not os.path.exists(dst0 + ".empty"), "Leere Antwort verworfen")

            # b) XML-Fehlerseite trotz HTTP 200 verworfen
            dtf.urllib.request.urlopen = lambda req, timeout=15.0: _FakeResp(
                200, b"<ExceptionReport>err</ExceptionReport>", {"Content-Type": "application/xml"}
            )
            ok_x, err_x, _ = dtf._download_one(u13, dst0 + ".xml")
            chk(not ok_x and "Content-Type" in err_x and not os.path.exists(dst0 + ".xml"), "XML-Antwort verworfen")

            # c) x-blocked Header verworfen
            dtf.urllib.request.urlopen = lambda req, timeout=15.0: _FakeResp(
                200, valid_bkg_png, {"Content-Type": "image/png", "x-blocked": "Access denied"}
            )
            ok_b, err_b, _ = dtf._download_one(u13, dst0 + ".blk")
            chk(not ok_b and "x-blocked" in err_b and not os.path.exists(dst0 + ".blk"), "x-blocked verworfen")

            # d) Sperrbild-Bytes verworfen
            dtf.urllib.request.urlopen = lambda req, timeout=15.0: _FakeResp(
                200, fake_blocked, {"Content-Type": "image/png"}
            )
            ok_sb, err_sb, _ = dtf._download_one(u13, dst0 + ".sblk")
            chk(not ok_sb and "Sperrbild" in err_sb and not os.path.exists(dst0 + ".sblk"), "Sperrbild-Bytes verworfen")

            # e) run_fetch ersetzt gespeichertes Sperrbild mit echter BKG-Kachel & richtiger z/y/x-URL
            def _mock_ok(req, timeout=15.0):
                seen_urls.append(req.full_url)
                return _FakeResp(200, valid_bkg_png, {"Content-Type": "image/png"})

            dtf.urllib.request.urlopen = _mock_ok
            inv_after = dtf.run_fetch(app_dir, z_min=13, z_max=13, min_interval_s=0.50, max_tiles=1)
            chk(len(seen_urls) == 1, f"Genau 1 Kachel abgerufen ({seen_urls})")
            chk(seen_urls[0].endswith(f"/WEBMERCATOR/{z0}/{y0}/{x0}.png"), f"Abruf-URL z/y/x korrekt: {seen_urls[0]}")
            chk(dtf.is_valid_png(dst0) is True, "Sperrbild durch gueltige BKG-Kachel ersetzt")
            chk(inv_after["present"] == 1, f"Ersetzte Kachel gezaehlt (present={inv_after['present']})")
            qpath = os.path.join(dtf.tiles_root_dir(app_dir), "quelle.json")
            chk(os.path.isfile(qpath), "quelle.json geschrieben")
            qdata = json.loads(_read_text(qpath))
            chk(qdata.get("source") == "BKG TopPlusOpen" and "dl-de/by-2-0" in qdata.get("attribution", ""), "quelle.json Inhalt ok")
        finally:
            dtf.urllib.request.urlopen = orig_urlopen

        # 5. drohnen_page.py pruefen
        dp_text = _read_text(targets["drohnen_page.py"])
        chk("localBkgAttr" in dp_text and "dl-de/by-2-0" in dp_text, "BKG-Quellenangabe in drohnen_page.py")
        chk('https://tile.openstreetmap.org/{z}/{x}/{y}.png' in dp_text, "Online-OSM-Ebene unveraendert erhalten")
        chk('"X-Drohnen-Action": "1"' in dp_text, "POST-Header aus Vorpatch erhalten")
        chk("Offline-Kacheln (5 km, Zoom 13–18)" in dp_text, "Statusanzeige erhalten")

        # 6. fullcheck.sh Pins & _find_fullcheck
        chk(_find_fullcheck(app_dir) in ("/home/fmg/fullcheck.sh", fc_path), "_find_fullcheck findet fullcheck.sh")
        dash_sha16 = _sha256_file(os.path.join(app_dir, "dashboard.py"))[:16]
        chk(dash_sha16 in _read_text(fc_path), "fullcheck.sh enthaelt aktuelle dashboard.py SHA16")

        # 7. Rollback
        rollback_from_backup(bak_dir, targets)
        chk(
            {k: _sha256_file(v) for k, v in targets.items()} == orig_hashes,
            "Rollback stellt exakte Ausgangs-SHA256 wieder her",
        )

        print(f"OK selftest {MARKER}: {passed}/{passed} Pruefungen bestanden (z/y/x, Sperrbild-Ersatz, Rollback, Idempotenz)")
        return 0
    finally:
        shutil.rmtree(td, ignore_errors=True)


# =============================================================================
# 7. Hauptprogramm
# =============================================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="Patch: Drohnen-Offline-Kacheln von BKG TopPlusOpen laden")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    fc_path = _find_fullcheck(app_dir)
    targets: dict[str, str] = {
        "drohnen_tiles_fetch.py": os.path.join(app_dir, "drohnen_tiles_fetch.py"),
        "drohnen_page.py": os.path.join(app_dir, "drohnen_page.py"),
    }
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

    print(
        f"OK {MARKER}: port={info['port']}, boot={info['boot_s']}s, drohnen=200, "
        f"tile_source=BKG_TopPlusOpen, bkg_attr=True, bkg_probe={info['bkg_probe']}, "
        f"fetch_dry_run=200, csp_tile_host=True, cosmetic=True, "
        f"headers={info['headers_ok']}/{info['headers_total']}, "
        f"alfa={info['alfa']}, tracebacks={info['tracebacks']}, backup={backup_dir}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FEHLER {MARKER}: unerwarteter Fehler: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
