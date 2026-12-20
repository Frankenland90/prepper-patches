#!/usr/bin/env python3
"""
apply-drohnen-offline-kacheln.py - Offline-Kacheln auf /drohnen reparieren
Marker: drohnen-offline-kacheln

Behebt:
  1. drohnen_page.py:
     - Knopf "Offline-Kacheln laden" (POST /api/drohnen/tiles/fetch) sendet jetzt
       X-Drohnen-Action: 1, Content-Type: application/json und body "{}"
       (zuvor X-Drohnen-Action: fetch ohne JSON -> HTTP 403 same_origin_required).
     - Knopf "Vorfall loeschen" (POST /api/drohnen/vorfall/<nr>/delete) hatte
       denselben Fehler (X-Drohnen-Action: delete ohne JSON -> 403) und wird
       mitkorrigiert.
     - Lokaler Offline-Karten-Fallback aus /karte (/karte/res/tiles/{z}/{x}/{y}.png,
       BKG TopPlusOpen mit maxNativeZoom = hoechste vorhandene Zoomstufe und
       BKG-Quellenangabe) unter der Online-OSM-Ebene.
  2. drohnen_tiles_fetch.py:
     - Erkennt OpenStreetMap-Sperrbilder ueber den Header x-blocked UND ueber
       den bekannten Inhalt (SHA-256 des 6725-Byte-PNG "418 Access blocked").
     - Speichert keine Sperrbilder, bricht bei Sperre sofort ab (kein Spammen
       von OSM) und zaehlt bereits gespeicherte Sperrbilder nicht als vorhanden.
     - Ermittelt hoechste vorhandene lokale BKG-Zoomstufe & Quellenangabe.
  3. dashboard.py:
     - Behaelt _dr3_same_origin / require_same_origin unveraendert bei.
     - Unterstuetzt optionales {"dry_run": true} auf POST /api/drohnen/tiles/fetch
       fuer gefahrlose Live-Pruefung ohne Massendownload.
     - Verweigert in _dr3_serve_tile eventuell vorhandene Sperrbilder (404).
  4. fullcheck.sh:
     - Aktualisiert DASH_SHA16 und DASH_BYTES aus der aktuellen dashboard.py.

Idempotent, Backup unter /home/fmg/prepper-patch-backups/, automatischer Rollback,
Rechte/Eigentuemer fmg:fmg, keine Firewall-Aenderung.

Aufruf:
  sudo python3 /home/fmg/apply-drohnen-offline-kacheln.py
  python3 apply-drohnen-offline-kacheln.py --selftest
"""

from __future__ import annotations

import argparse
import ast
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

MARKER = "drohnen-offline-kacheln"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"

OSM_TILE_HOST = "https://tile.openstreetmap.org"
BLOCKED_OSM_SHA256 = "109722facb0459991ce2c9983b3ae40232e84be7273aaa454071b50049e3d88b"

REQUIRED_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(self), payment=()"),
    ("Content-Security-Policy", "default-src 'self'"),
)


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
        st = os.stat(path)
        mode = st.st_mode & 0o7777
        st_uid, st_gid = st.st_uid, st.st_gid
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
            return int(resp.status), resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), exc.read(), hdrs
    except Exception:
        return 0, b"", {}


# =============================================================================
# 1. drohnen_page.py patchen
# =============================================================================
OLD_TILES_BTN = """  var tBtn = document.getElementById("drTilesBtn");
  if(tBtn){
    tBtn.addEventListener("click", function(){
      tBtn.disabled = true;
      fetch("/api/drohnen/tiles/fetch", {
        method: "POST",
        headers: {"X-Drohnen-Action": "fetch"}
      })
        .then(function(r){ return r.json(); })
        .then(function(d){ renderTilesStatus(d); })
        .catch(function(){ fetchTilesStatus(); });
    });
  }"""

NEW_TILES_BTN = """  var tBtn = document.getElementById("drTilesBtn");
  if(tBtn){
    tBtn.addEventListener("click", function(){
      tBtn.disabled = true;
      fetch("/api/drohnen/tiles/fetch", {
        method: "POST",
        headers: {"X-Drohnen-Action": "1", "Content-Type": "application/json"},
        body: "{}"
      })
        .then(function(r){
          return r.json().then(function(d){ return {status: r.status, data: d}; }).catch(function(){ return {status: r.status, data: null}; });
        })
        .then(function(res){
          if(res && res.data && res.data.ok){
            renderTilesStatus(res.data);
          }else{
            tBtn.disabled = false;
            var el = document.getElementById("drTilesText");
            var errMsg = (res && res.data && (res.data.message || res.data.error)) || ("HTTP " + ((res && res.status) || "?"));
            if(el && el.textContent.indexOf("Hinweis:") === -1) el.textContent += " · Hinweis: " + errMsg;
            fetchTilesStatus();
          }
        })
        .catch(function(){ tBtn.disabled = false; fetchTilesStatus(); });
    });
  }"""

OLD_DELETE_BTN = """  fetch("/api/drohnen/vorfall/" + encodeURIComponent(nr) + "/delete", {
    method: "POST",
    headers: {"X-Drohnen-Action": "delete"}
  })"""

NEW_DELETE_BTN = """  fetch("/api/drohnen/vorfall/" + encodeURIComponent(nr) + "/delete", {
    method: "POST",
    headers: {"X-Drohnen-Action": "1", "Content-Type": "application/json"},
    body: "{}"
  })"""

OLD_MAP_LAYERS = """  // Online-OSM-Fallback (sofort echte Strassenkarte wenn online; bei Offline stumm auf Raster)
  var blankPng = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    minZoom: 13,
    maxZoom: 18,
    maxNativeZoom: 18,
    errorTileUrl: blankPng,
    attribution: "© OpenStreetMap",
    zIndex: 2
  }).addTo(map);
  // Lokale Offline-OSM-Kacheln (Vorrang mit zIndex 3 sobald heruntergeladen)
  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {
    minZoom: 13,
    maxZoom: 18,
    maxNativeZoom: 18,
    errorTileUrl: blankPng,
    attribution: "Offline-Kacheln (OSM lokal)",
    zIndex: 3
  }).addTo(map);"""

NEW_MAP_LAYERS = """  // Lokaler Offline-Fallback aus /karte (BKG TopPlusOpen, vergroessert ab hoechster vorhandener Zoomstufe)
  var blankPng = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  var bkgMaxZ = Number((INIT.tiles && INIT.tiles.bkg_max_zoom) || 0);
  var bkgAttr = (INIT.tiles && INIT.tiles.bkg_attribution) || "© Bundesamt für Kartographie und Geodäsie (BKG), TopPlusOpen";
  if(bkgMaxZ > 0){
    L.tileLayer("/karte/res/tiles/{z}/{x}/{y}.png", {
      minZoom: 13,
      maxZoom: 18,
      maxNativeZoom: bkgMaxZ,
      errorTileUrl: blankPng,
      attribution: bkgAttr,
      zIndex: 2
    }).addTo(map);
  }
  // Online-OSM-Fallback (sofort echte Strassenkarte wenn online; bei Offline stumm auf BKG/Raster)
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    minZoom: 13,
    maxZoom: 18,
    maxNativeZoom: 18,
    errorTileUrl: blankPng,
    attribution: "© OpenStreetMap",
    zIndex: 3
  }).addTo(map);
  // Lokale Offline-OSM-Kacheln (Vorrang mit zIndex 4 sobald heruntergeladen)
  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {
    minZoom: 13,
    maxZoom: 18,
    maxNativeZoom: 18,
    errorTileUrl: blankPng,
    attribution: "Offline-Kacheln (OSM lokal)",
    zIndex: 4
  }).addTo(map);"""


def patch_drohnen_page_py(text: str) -> tuple[str, int]:
    """Patched drohnen_page.py idempotent (POST-Header + lokaler BKG-Fallback)."""
    out = text
    changes = 0
    for label, old, new in (
        ("tiles-fetch-btn", OLD_TILES_BTN, NEW_TILES_BTN),
        ("delete-vorfall-btn", OLD_DELETE_BTN, NEW_DELETE_BTN),
        ("bkg-fallback-layer", OLD_MAP_LAYERS, NEW_MAP_LAYERS),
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
# 2. drohnen_tiles_fetch.py patchen
# =============================================================================
OLD_DTF_IMPORTS = """import argparse
import datetime
import json"""

NEW_DTF_IMPORTS = """import argparse
import datetime
import hashlib
import json"""

OLD_DTF_PNG_MAGIC = 'PNG_MAGIC = b"\\x89PNG\\r\\n\\x1a\\n"'

NEW_DTF_PNG_MAGIC = '''PNG_MAGIC = b"\\x89PNG\\r\\n\\x1a\\n"
# drohnen-offline-kacheln: OSM-Sperrbild-Erkennung ("418 Access blocked", 6725 Bytes)
BLOCKED_TILE_SHA256S = frozenset({
    "109722facb0459991ce2c9983b3ae40232e84be7273aaa454071b50049e3d88b",
})
BLOCKED_TILE_SIZES = frozenset({6725})


def is_blocked_tile_bytes(data: bytes) -> bool:
    """Erkennt bekannte OpenStreetMap-Sperrbilder anhand ihres SHA-256-Inhalts."""
    try:
        if not data:
            return False
        return hashlib.sha256(data).hexdigest() in BLOCKED_TILE_SHA256S
    except Exception:
        return False


def is_blocked_tile_file(path: str) -> bool:
    """Prueft, ob eine lokal gespeicherte Kachel ein bekanntes OSM-Sperrbild ist."""
    try:
        if not os.path.isfile(path):
            return False
        if os.path.getsize(path) not in BLOCKED_TILE_SIZES:
            return False
        with open(path, "rb") as fh:
            return is_blocked_tile_bytes(fh.read(65536))
    except Exception:
        return False


def detect_bkg_local_tiles(app_dir: str) -> tuple:
    """Ermittelt hoechste lokal vorhandene Zoomstufe und Quellenangabe unter static/tiles (/karte)."""
    try:
        st_tiles = os.path.join(app_dir or "", "static", "tiles")
        if not os.path.isdir(st_tiles):
            return 0, ""
        max_z = 0
        for name in os.listdir(st_tiles):
            if not name.isdigit():
                continue
            zi = int(name)
            zdir = os.path.join(st_tiles, name)
            if not os.path.isdir(zdir):
                continue
            has_png = False
            for _dp, _dn, fns in os.walk(zdir):
                if any(fn.endswith(".png") for fn in fns):
                    has_png = True
                    break
            if has_png and zi > max_z:
                max_z = zi
        attr = ""
        qpath = os.path.join(st_tiles, "quelle.json")
        if os.path.isfile(qpath):
            try:
                with open(qpath, "r", encoding="utf-8") as fh:
                    q = json.load(fh)
                if isinstance(q, dict):
                    attr = str(q.get("attribution") or "").strip()
            except Exception:
                attr = ""
        if max_z > 0 and not attr:
            attr = "© Bundesamt für Kartographie und Geodäsie (BKG), TopPlusOpen"
        return max_z, attr
    except Exception:
        return 0, ""'''

OLD_DTF_VALID_PNG = """def is_valid_png(path: str) -> bool:
    try:
        if not os.path.isfile(path):
            return False
        if os.path.getsize(path) < 64:
            return False
        with open(path, "rb") as fh:
            return fh.read(8) == PNG_MAGIC
    except Exception:
        return False"""

NEW_DTF_VALID_PNG = """def is_valid_png(path: str) -> bool:
    try:
        if not os.path.isfile(path):
            return False
        if os.path.getsize(path) < 64:
            return False
        with open(path, "rb") as fh:
            if fh.read(8) != PNG_MAGIC:
                return False
        if is_blocked_tile_file(path):
            return False
        return True
    except Exception:
        return False"""

OLD_DTF_INV_LOOP = """            p = os.path.join(root, zk, str(x), f"{y}.png")
            if os.path.isfile(p) and os.path.getsize(p) >= 64:
                present += 1
                by_zoom[zk]["present"] += 1"""

NEW_DTF_INV_LOOP = """            p = os.path.join(root, zk, str(x), f"{y}.png")
            if os.path.isfile(p) and os.path.getsize(p) >= 64 and not is_blocked_tile_file(p):
                present += 1
                by_zoom[zk]["present"] += 1"""

OLD_DTF_INV_RET = """    leaflet_local = os.path.isfile(os.path.join(app_dir, "static", "leaflet", "leaflet.js"))
    pct = round((present / total) * 100.0, 1) if total > 0 else 0.0
    return {
        "ok": True,
        "version": VERSION,
        "total": total,
        "present": present,
        "missing": max(0, total - present),
        "pct": pct,
        "running": running,
        "pid": int(st.get("pid") or 0) if running else 0,
        "downloaded": int(st.get("downloaded") or 0),
        "failed": int(st.get("failed") or 0),
        "finished": bool(present >= total and total > 0),
        "leaflet_local": leaflet_local,
        "zooms": [int(z_min), int(z_max)],
        "radius_km": RADIUS_KM,
        "center": [HOME_LAT, HOME_LON],
        "by_zoom": by_zoom,
        "updated_at": st.get("updated_at", ""),
        "last_error": st.get("last_error", ""),
    }"""

NEW_DTF_INV_RET = """    leaflet_local = os.path.isfile(os.path.join(app_dir, "static", "leaflet", "leaflet.js"))
    bkg_max_z, bkg_attr = detect_bkg_local_tiles(app_dir)
    pct = round((present / total) * 100.0, 1) if total > 0 else 0.0
    return {
        "ok": True,
        "version": VERSION,
        "total": total,
        "present": present,
        "missing": max(0, total - present),
        "pct": pct,
        "running": running,
        "pid": int(st.get("pid") or 0) if running else 0,
        "downloaded": int(st.get("downloaded") or 0),
        "failed": int(st.get("failed") or 0),
        "finished": bool(present >= total and total > 0),
        "leaflet_local": leaflet_local,
        "bkg_max_zoom": bkg_max_z,
        "bkg_attribution": bkg_attr,
        "zooms": [int(z_min), int(z_max)],
        "radius_km": RADIUS_KM,
        "center": [HOME_LAT, HOME_LON],
        "by_zoom": by_zoom,
        "updated_at": st.get("updated_at", ""),
        "last_error": st.get("last_error", ""),
    }"""

OLD_DTF_DOWNLOAD = """        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if int(resp.status) != 200:
                return False, f"HTTP {resp.status}", 0.0
            data = resp.read(512 * 1024)
        if not data.startswith(PNG_MAGIC) or len(data) < 64:
            return False, "ungueltige PNG-Daten", 0.0"""

NEW_DTF_DOWNLOAD = """        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            return False, "ungueltige PNG-Daten", 0.0"""

OLD_DTF_LOOP_ERR = """            else:
                failed += 1
                last_error = f"{z}/{x}/{y}: {err}"
                if retry_s > 0 and not _STOP_REQUESTED:
                    time.sleep(retry_s)"""

NEW_DTF_LOOP_ERR = """            else:
                failed += 1
                if "OSM-Sperre" in err or "OSM-Sperrbild" in err:
                    last_error = "OpenStreetMap blockiert Kachel-Download (418 Access blocked) – keine Sperrbilder gespeichert"
                    break
                last_error = f"{z}/{x}/{y}: {err}"
                if retry_s > 0 and not _STOP_REQUESTED:
                    time.sleep(retry_s)"""


def patch_drohnen_tiles_fetch_py(text: str) -> tuple[str, int]:
    """Patched drohnen_tiles_fetch.py idempotent (Sperrbild-Erkennung + BKG-Scan)."""
    out = text
    changes = 0
    if "import hashlib" not in out:
        if OLD_DTF_IMPORTS not in out:
            raise RuntimeError("drohnen_tiles_fetch.py Import-Anker nicht gefunden")
        out = out.replace(OLD_DTF_IMPORTS, NEW_DTF_IMPORTS, 1)
        changes += 1

    if "BLOCKED_TILE_SHA256S" not in out:
        if OLD_DTF_PNG_MAGIC not in out:
            raise RuntimeError("drohnen_tiles_fetch.py PNG_MAGIC-Anker nicht gefunden")
        out = out.replace(OLD_DTF_PNG_MAGIC, NEW_DTF_PNG_MAGIC, 1)
        changes += 1

    for label, old, new in (
        ("is_valid_png", OLD_DTF_VALID_PNG, NEW_DTF_VALID_PNG),
        ("tile_inventory_loop", OLD_DTF_INV_LOOP, NEW_DTF_INV_LOOP),
        ("tile_inventory_ret", OLD_DTF_INV_RET, NEW_DTF_INV_RET),
        ("download_one_blocked", OLD_DTF_DOWNLOAD, NEW_DTF_DOWNLOAD),
        ("run_fetch_abort_blocked", OLD_DTF_LOOP_ERR, NEW_DTF_LOOP_ERR),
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
# 3. dashboard.py patchen (nur dry_run-Support & Sperrbild-Schutz im Serve-Handler)
# =============================================================================
OLD_DASH_FETCH = """    def _dr3_api_tiles_fetch():
        from flask import jsonify, request
        try:
            if not _dr3_same_origin(request, "X-Drohnen-Action"):
                return jsonify({"ok": False, "error": "same_origin_required"}), 403
            import drohnen_page as _dp
            return jsonify(_dp.start_tiles_fetch(_DR3_APP_DIR))
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500"""

NEW_DASH_FETCH = """    def _dr3_api_tiles_fetch():
        from flask import jsonify, request
        try:
            if not _dr3_same_origin(request, "X-Drohnen-Action"):
                return jsonify({"ok": False, "error": "same_origin_required"}), 403
            import drohnen_page as _dp
            payload = request.get_json(silent=True)
            if isinstance(payload, dict) and payload.get("dry_run") is True:
                st = _dp.get_tiles_status(_DR3_APP_DIR)
                st["dry_run"] = True
                st["started"] = False
                return jsonify(st)
            return jsonify(_dp.start_tiles_fetch(_DR3_APP_DIR))
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500"""

OLD_DASH_SERVE = """            full = _dr3_os.path.join(_DR3_TILES_DIR, str(zi), str(xi), f"{yi}.png")
            if not _dr3_os.path.isfile(full):
                abort(404)"""

NEW_DASH_SERVE = """            full = _dr3_os.path.join(_DR3_TILES_DIR, str(zi), str(xi), f"{yi}.png")
            if not _dr3_os.path.isfile(full):
                abort(404)
            try:
                import drohnen_tiles_fetch as _dtf
                if _dtf.is_blocked_tile_file(full):
                    abort(404)
            except Exception:
                pass"""


def patch_dashboard_py(text: str) -> tuple[str, int]:
    """Patched dashboard.py idempotent ohne Sicherheitspruefung abzuschwaechen."""
    out = text
    changes = 0
    for label, old, new in (
        ("_dr3_api_tiles_fetch", OLD_DASH_FETCH, NEW_DASH_FETCH),
        ("_dr3_serve_tile", OLD_DASH_SERVE, NEW_DASH_SERVE),
    ):
        if new in out:
            pass
        elif old in out:
            out = out.replace(old, new, 1)
            changes += 1
        else:
            raise RuntimeError(f"dashboard.py Anker nicht gefunden: {label}")
    ast.parse(out)
    return out, changes


# =============================================================================
# 4. fullcheck.sh Pins aktualisieren (aus aktueller dashboard.py)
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
# 5. Dateien anwenden & Rollback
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

    stats = {"dashboard": 0, "drohnen_page": 0, "drohnen_tiles_fetch": 0, "fullcheck": 0}

    p_new, p_n = patch_drohnen_page_py(_read_text(page_path))
    if p_n:
        _atomic_write_text(page_path, p_new)
        py_compile.compile(page_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + "-page.pyc"))
        stats["drohnen_page"] = p_n

    f_new, f_n = patch_drohnen_tiles_fetch_py(_read_text(fetch_path))
    if f_n:
        _atomic_write_text(fetch_path, f_new)
        py_compile.compile(fetch_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + "-fetch.pyc"))
        stats["drohnen_tiles_fetch"] = f_n

    d_new, d_n = patch_dashboard_py(_read_text(dash_path))
    if d_n:
        _atomic_write_text(dash_path, d_new)
        py_compile.compile(dash_path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), MARKER + "-dash.pyc"))
        stats["dashboard"] = d_n

    if fc_path and os.path.isfile(fc_path):
        fc_old = _read_text(fc_path)
        fc_new = update_fullcheck_pins(fc_old, dash_path)
        if fc_new != fc_old:
            _atomic_write_text(fc_path, fc_new)
            stats["fullcheck"] = 1

    return stats


# =============================================================================
# 6. Live-Verifikation auf BND-Prepper
# =============================================================================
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
        raise RuntimeError("Angepasster Button-Header fehlt auf /drohnen")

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

    # Negativ-Pruefung: altes kaputtes Format MUSS weiterhin 403 ergeben (Schutz nicht geschwaecht)
    c_bad, b_bad, _ = _http_req(
        base + "/api/drohnen/tiles/fetch",
        method="POST",
        headers={
            "Origin": base,
            "Referer": base + "/drohnen",
            "X-Drohnen-Action": "fetch",
        },
        data=b"",
        timeout=25.0,
    )
    if c_bad != 403 or b"same_origin_required" not in b_bad:
        raise RuntimeError(f"Same-Origin-Schutz unerwartet: altes Format lieferte HTTP {c_bad}")

    # Positiv-Pruefung: neues Button-Format mit dry_run=true -> 200 ohne OSM-Download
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
        raise RuntimeError(f"POST /api/drohnen/tiles/fetch (Button-Format) lieferte HTTP {c_ok}")
    try:
        j_ok = json.loads(b_ok.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Antwort von /api/drohnen/tiles/fetch kein JSON: {exc}")
    if not (j_ok.get("ok") is True and j_ok.get("dry_run") is True and j_ok.get("started") is False):
        raise RuntimeError(f"Unerwartete dry_run-Antwort: {j_ok}")
    bkg_max_z = int(j_ok.get("bkg_max_zoom") or 0)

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
        "bkg_max_zoom": bkg_max_z,
        "alfa": alfa,
        "tracebacks": tracebacks,
    }


# =============================================================================
# 7. Offline-Selbsttest (--selftest) inkl. Rollback & Sperrbild-Erkennung
# =============================================================================
def _load_module_from_path(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Modul nicht ladbar: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_selftest() -> int:
    results: list[bool] = []

    def chk(cond: bool, msg: str) -> None:
        results.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + msg)

    try:
        own = _read_text(os.path.abspath(__file__))
        body = own.split("def run_selftest")[0].lower()
        chk(not any(w in body for w in ("iptables", "nft ", "ufw ")), "Keine Firewall-Befehle")

        here = os.path.dirname(os.path.abspath(__file__))
        src_dir = None
        for cand in (
            os.path.join(here, "kaeswasser-pr-20261219"),
            DEFAULT_APP_DIR,
        ):
            if all(
                os.path.isfile(os.path.join(cand, fn))
                for fn in ("dashboard.py", "drohnen_page.py", "drohnen_tiles_fetch.py")
            ):
                src_dir = cand
                break

        with tempfile.TemporaryDirectory(prefix="dr_off_test_") as td:
            app = os.path.join(td, "app")
            os.makedirs(app)
            dash = os.path.join(app, "dashboard.py")
            page = os.path.join(app, "drohnen_page.py")
            fetch = os.path.join(app, "drohnen_tiles_fetch.py")
            fc = os.path.join(td, "fullcheck.sh")

            if src_dir:
                shutil.copy2(os.path.join(src_dir, "dashboard.py"), dash)
                shutil.copy2(os.path.join(src_dir, "drohnen_page.py"), page)
                shutil.copy2(os.path.join(src_dir, "drohnen_tiles_fetch.py"), fetch)
                src_fc = os.path.join(src_dir, "fullcheck.sh")
                if os.path.isfile(src_fc):
                    shutil.copy2(src_fc, fc)
                else:
                    with open(fc, "w", encoding="utf-8") as f:
                        f.write('DASH_SHA16="0000000000000000"\nDASH_BYTES="$' + '{FC_DASH_BYTES:-1}"\n')
            else:
                raise RuntimeError("Quellverzeichnis fuer Selftest nicht gefunden")

            # Port-Pruefung
            with open(os.path.join(app, "config.py"), "w", encoding="utf-8") as f:
                f.write("PORT = 5000\n")
            chk(_read_dashboard_port(app) == 5000, "PORT aus config.py = 5000")
            with open(os.path.join(app, "config.py"), "w", encoding="utf-8") as f:
                f.write("PORT = 8000\n")
            chk(_read_dashboard_port(app) == 5000, "Nie 8000 -> Standard 5000")
            with open(os.path.join(app, "config.py"), "w", encoding="utf-8") as f:
                f.write("PORT = 8080\n")
            chk(_read_dashboard_port(app) == 5000, "Nie 8080 -> Standard 5000")

            # Originale sichern
            orig = {
                "dashboard.py": _read_text(dash),
                "drohnen_page.py": _read_text(page),
                "drohnen_tiles_fetch.py": _read_text(fetch),
                "fullcheck.sh": _read_text(fc),
            }

            # 1. Lauf: Apply
            st1 = apply_files(app, fc)
            chk(st1["drohnen_page"] == 3, f"drohnen_page.py: 3 Stellen gepatcht ({st1['drohnen_page']})")
            chk(st1["drohnen_tiles_fetch"] >= 6, f"drohnen_tiles_fetch.py: alle Stellen gepatcht ({st1['drohnen_tiles_fetch']})")
            chk(st1["dashboard"] == 2, f"dashboard.py: 2 Stellen gepatcht ({st1['dashboard']})")
            chk(st1["fullcheck"] == 1, "fullcheck.sh Pins aktualisiert")

            p1 = _read_text(page)
            f1 = _read_text(fetch)
            d1 = _read_text(dash)
            fc1 = _read_text(fc)

            # drohnen_page.py Pruefungen
            chk('"X-Drohnen-Action": "fetch"' not in p1, "Altes X-Drohnen-Action: fetch entfernt")
            chk('"X-Drohnen-Action": "delete"' not in p1, "Altes X-Drohnen-Action: delete entfernt")
            chk(p1.count('"X-Drohnen-Action": "1", "Content-Type": "application/json"') == 2, "Beide POST-Buttons senden X-Drohnen-Action: 1 + JSON")
            chk('"/karte/res/tiles/{z}/{x}/{y}.png"' in p1 and "maxNativeZoom: bkgMaxZ" in p1, "Lokaler BKG-Fallback mit maxNativeZoom vorhanden")
            chk("Bundesamt für Kartographie und Geodäsie (BKG)" in p1, "BKG-Quellenangabe beibehalten")

            # dashboard.py Pruefungen
            chk('def require_same_origin(rq, header=None, need_json=False):' in d1, "require_same_origin unveraendert")
            chk('if not _dr3_same_origin(request, "X-Drohnen-Action"):' in d1, "_dr3_same_origin-Pruefung unveraendert")
            chk('payload.get("dry_run") is True' in d1, "dry_run-Unterstuetzung in _dr3_api_tiles_fetch")

            # fullcheck.sh Pruefungen
            dash_sha16 = _sha256_file(dash)[:16]
            chk(dash_sha16 in fc1 and str(os.path.getsize(dash)) in fc1, "fullcheck.sh traegt aktuelle DASH_SHA16 + Groesse")

            # 2. Lauf: Idempotenz
            st2 = apply_files(app, fc)
            chk(sum(st2.values()) == 0, f"Idempotent: 2. Lauf ohne Aenderung ({st2})")
            chk(_read_text(page) == p1 and _read_text(fetch) == f1 and _read_text(dash) == d1, "Dateien nach 2. Lauf unveraendert")

            # Modul-Tests fuer drohnen_tiles_fetch.py (Sperrbild-Erkennung, BKG-Scan, Abbruch)
            mod = _load_module_from_path("dtf_patched_test", fetch)
            chk(BLOCKED_OSM_SHA256 in mod.BLOCKED_TILE_SHA256S, "Bekannter OSM-418-SHA256 in Blockliste")
            chk("selftest ok" in mod.selftest(), "Eingebauter drohnen_tiles_fetch.selftest() besteht")

            # Mock 1: x-blocked Header mit gueltigem PNG -> abgelehnt, nicht gespeichert
            good_png = mod.PNG_MAGIC + b"\x00" * 200
            class _FakeResp:
                def __init__(self, status, headers, payload):
                    self.status = status
                    self.headers = headers
                    self._payload = payload
                def read(self, n=-1):
                    return self._payload if n < 0 else self._payload[:n]
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False

            orig_urlopen = mod.urllib.request.urlopen
            try:
                dst_hdr = os.path.join(td, "t_hdr.png")
                mod.urllib.request.urlopen = lambda req, timeout=15.0: _FakeResp(
                    200,
                    {"x-blocked": "Access denied. See https://operations.osmfoundation.org/policies/tiles/"},
                    good_png,
                )
                ok_h, err_h, _ = mod._download_one("https://tile.openstreetmap.org/13/4350/2795.png", dst_hdr)
                chk((not ok_h) and "x-blocked" in err_h and (not os.path.exists(dst_hdr)), "x-blocked Header blockiert & nicht gespeichert")

                # Mock 2: Kein x-blocked Header, aber bekanntes Sperrbild (6725 Bytes, registrierter SHA256)
                fake_block_png = mod.PNG_MAGIC + b"B" * (6725 - len(mod.PNG_MAGIC))
                fake_block_sha = hashlib.sha256(fake_block_png).hexdigest()
                mod.BLOCKED_TILE_SHA256S = mod.BLOCKED_TILE_SHA256S | {fake_block_sha}
                dst_cnt = os.path.join(td, "t_cnt.png")
                mod.urllib.request.urlopen = lambda req, timeout=15.0: _FakeResp(200, {}, fake_block_png)
                ok_c, err_c, _ = mod._download_one("https://tile.openstreetmap.org/13/4350/2795.png", dst_cnt)
                chk((not ok_c) and "OSM-Sperrbild" in err_c and (not os.path.exists(dst_cnt)), "Sperrbild nach Inhalt erkannt & nicht gespeichert")

                # Bereits gespeichertes Sperrbild zaehlt NICHT als vorhanden
                sim_app = os.path.join(td, "sim_app")
                z0, x0, y0 = mod.compute_tile_plan(mod.HOME_LAT, mod.HOME_LON, mod.RADIUS_KM, 13, 13)[0]
                p_blk = os.path.join(mod.tiles_root_dir(sim_app), str(z0), str(x0), f"{y0}.png")
                os.makedirs(os.path.dirname(p_blk), exist_ok=True)
                with open(p_blk, "wb") as fh:
                    fh.write(fake_block_png)
                chk(mod.is_blocked_tile_file(p_blk) is True, "Gespeichertes Sperrbild erkannt")
                chk(mod.is_valid_png(p_blk) is False, "is_valid_png lehnt gespeichertes Sperrbild ab")
                inv_blk = mod.tile_inventory(sim_app, 13, 13)
                chk(inv_blk["present"] == 0, "tile_inventory zaehlt gespeichertes Sperrbild nicht (present=0)")

                # Echte gueltige Kachel zaehlt als vorhanden
                z1, x1, y1 = mod.compute_tile_plan(mod.HOME_LAT, mod.HOME_LON, mod.RADIUS_KM, 13, 13)[1]
                p_ok = os.path.join(mod.tiles_root_dir(sim_app), str(z1), str(x1), f"{y1}.png")
                with open(p_ok, "wb") as fh:
                    fh.write(good_png)
                chk(mod.is_valid_png(p_ok) is True, "Gueltiges PNG wird akzeptiert")
                inv_ok = mod.tile_inventory(sim_app, 13, 13)
                chk(inv_ok["present"] == 1, "tile_inventory zaehlt nur gueltige Kachel (present=1)")

                # run_fetch bricht bei Sperre nach 1 Versuch ab (kein Massenspam)
                calls = {"n": 0}
                def _count_blocked(req, timeout=15.0):
                    calls["n"] += 1
                    return _FakeResp(200, {"x-blocked": "Access denied"}, good_png)
                mod.urllib.request.urlopen = _count_blocked
                res_run = mod.run_fetch(sim_app, 13, 13, min_interval_s=0.5, max_tiles=10)
                chk(calls["n"] == 1, f"run_fetch bricht bei OSM-Sperre nach 1 Anfrage ab (calls={calls['n']})")
                chk(res_run["running"] is False and "blockiert" in res_run["last_error"], "run_fetch setzt klaren Sperr-Hinweis")
            finally:
                mod.urllib.request.urlopen = orig_urlopen

            # BKG-Scan unter static/tiles/
            bkg_dir = os.path.join(sim_app, "static", "tiles", "8", "136")
            os.makedirs(bkg_dir, exist_ok=True)
            with open(os.path.join(bkg_dir, "87.png"), "wb") as fh:
                fh.write(good_png)
            with open(os.path.join(sim_app, "static", "tiles", "quelle.json"), "w", encoding="utf-8") as fh:
                json.dump({"attribution": "© GeoBasis-DE / BKG 2026 (dl-de/by-2-0)"}, fh)
            inv_bkg = mod.tile_inventory(sim_app, 13, 13)
            chk(inv_bkg["bkg_max_zoom"] == 8, f"BKG-Scan erkennt maxZoom=8 ({inv_bkg['bkg_max_zoom']})")
            chk("BKG" in inv_bkg["bkg_attribution"], "BKG-Quellenangabe aus quelle.json uebernommen")

            # Rollback-Test
            bk = os.path.join(td, "bk")
            os.makedirs(bk)
            for fn, content in orig.items():
                with open(os.path.join(bk, fn), "w", encoding="utf-8") as f:
                    f.write(content)
            targets = {
                "dashboard.py": dash,
                "drohnen_page.py": page,
                "drohnen_tiles_fetch.py": fetch,
                "fullcheck.sh": fc,
            }
            rollback_from_backup(bk, targets)
            chk(
                all(_read_text(p) == orig[fn] for fn, p in targets.items()),
                "Rollback stellt alle 4 Dateien Byte-fuer-Byte her",
            )
    except Exception as exc:
        chk(False, f"Ausnahme: {type(exc).__name__}: {exc}")

    ok = sum(results)
    print(f"SELFTEST {MARKER}: {ok}/{len(results)} bestanden")
    return 0 if ok == len(results) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline-Kacheln auf /drohnen reparieren")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    app_dir = os.path.abspath(args.app_dir)
    dash_path = os.path.join(app_dir, "dashboard.py")
    page_path = os.path.join(app_dir, "drohnen_page.py")
    fetch_path = os.path.join(app_dir, "drohnen_tiles_fetch.py")
    for p in (dash_path, page_path, fetch_path):
        if not os.path.isfile(p):
            print(f"FEHLER {MARKER}: {p} nicht gefunden", file=sys.stderr)
            return 2

    fc_path = _find_fullcheck(app_dir)
    targets: dict[str, str] = {
        "dashboard.py": dash_path,
        "drohnen_page.py": page_path,
        "drohnen_tiles_fetch.py": fetch_path,
    }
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
            dst_bk = os.path.join(backup_dir, name)
            shutil.copy2(src, dst_bk)
            _chown_if_root(dst_bk, uid, gid)
    except Exception as exc:
        print(f"FEHLER {MARKER}: Backup fehlgeschlagen: {exc}", file=sys.stderr)
        return 3

    since_epoch = int(time.time())
    try:
        apply_files(app_dir, fc_path)
        info = verify_live_dashboard(app_dir, since_epoch)
        print(
            f"OK {MARKER}: port={info['port']}, boot={info['boot_s']}s, "
            f"drohnen=200, fetch_403_guard=True, fetch_btn_200=True, "
            f"csp_tile_host=True, cosmetic=True, "
            f"headers={info['headers_ok']}/{info['headers_total']}, "
            f"bkg_max_zoom={info['bkg_max_zoom']}, "
            f"alfa={info['alfa']}, tracebacks={info['tracebacks']}, backup={backup_dir}"
        )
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
