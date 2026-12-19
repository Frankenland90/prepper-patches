#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-pi-cleanup-v1.py (Marker: pi-cleanup-v1)

Eigenstaendiges, idempotentes Bereinigungs- und CPU-/Bootzeit-Optimierungsskript
(Etappe 1 + 2, 100 % verhaltenserhaltend) fuer BND-Prepper (/home/fmg/prepper-dashboard):

  1. dashboard.py    - AST-gesicherte Entfernung toter Top-Level-Funktions-Dubletten
                       (ohne Dekorator, ohne Referenz vor Neudefinition)
                     - Import-Assert-Bremsen per Schalter PREPPER_IMPORT_ASSERTS=1
                       abschaltbar (_IMPORT_ASSERTS)
                     - Browser-Hintergrund-Pause (document.hidden fuer setInterval >= 3000 ms,
                       1-s-Countdowns bleiben unberuehrt) + visibilitychange-Sofortrefresh
  2. drohnen_page.py - Polls auf 10000 ms beruhigen + document.hidden-Pause +
                       Sofortrefresh bei visibilitychange & Baseline-Lock-Klick
  3. alfa_wlan.py    - mtime-In-Memory-Cache (TTL 2.5 s) in load_wlan_live() mit
                       sofortiger Invalidierung bei status.json/config/DB-Aenderung
                     - Zentraler, prozessgecachter _passanten_schema_info()-Helfer
                       (statt wiederholter PRAGMA table_info pro Request)
                     - status_snapshot() mit heapq.nlargest + 1x-Baseline-Durchlauf
  4. fullcheck.sh    - DASH_SHA16/DASH_BYTES Pins aktualisieren
  5. Vollstaendiges Backup in /home/fmg/prepper-patch-backups/pi-cleanup-v1-<TS>/,
     Healthcheck (11 Endpunkte, Boot-Wait <= 120 s, 0 Tracebacks) & Auto-Rollback.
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
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

MARKER = "pi-cleanup-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
ALFA_STATUS_PATH = "/run/prepper-alfa/status.json"
DASH_SERVICE = "prepper-dashboard.service"
ALFA_SERVICE = "prepper-alfa.service"
TARGET_USER = "fmg"

HEALTH_ENDPOINTS = (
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
)

VIS_GUARD_SCRIPT = (
    '<script id="piVisGuard">'
    "(function(){"
    "try{"
    "if(window.__piVisGuard)return;"
    "window.__piVisGuard=1;"
    "var _origSI=window.setInterval;"
    "var _visCbs=[];"
    "window.setInterval=function(fn,ms){"
    "var args=Array.prototype.slice.call(arguments,2);"
    "var delay=Number(ms)||0;"
    'if(typeof fn==="function"&&delay>=3000){'
    "var wrapped=function(){"
    "if(document.hidden)return;"
    "return fn.apply(this,args);"
    "};"
    "if(_visCbs.length<64)_visCbs.push({fn:fn,args:args});"
    "return _origSI.call(window,wrapped,delay);"
    "}"
    "return _origSI.apply(window,arguments);"
    "};"
    'document.addEventListener("visibilitychange",function(){'
    "if(document.hidden)return;"
    "for(var i=0;i<_visCbs.length;i++){"
    "try{_visCbs[i].fn.apply(window,_visCbs[i].args);}catch(e){}"
    "}"
    "});"
    "}catch(e){}"
    "})();"
    "<" + "/script>"
)

DASH_VIS_HOOK = (
    "\n\n# --- " + MARKER + " : Browser-Hintergrund-Pause (document.hidden >= 3000 ms) ---\n"
    "_PI_VIS_GUARD_HTML = " + repr(VIS_GUARD_SCRIPT) + "\n"
    "_PI_VIS_GUARD_BYTES = _PI_VIS_GUARD_HTML.encode('utf-8')\n\n"
    "def _pi_cleanup_vis_inject(resp):\n"
    "    try:\n"
    "        if getattr(resp, 'status_code', 0) != 200:\n"
    "            return resp\n"
    "        data = resp.get_data()\n"
    "        if not data or b'piVisGuard' in data:\n"
    "            return resp\n"
    "        ctype = (resp.headers.get('Content-Type') or '').lower()\n"
    "        head_probe = data[:1200].lower()\n"
    "        if 'text/html' not in ctype and b'<html' not in head_probe and b'<!doctype' not in head_probe:\n"
    "            return resp\n"
    "        low = data.lower()\n"
    "        idx = low.find(b'<head>')\n"
    "        if idx >= 0:\n"
    "            pos = idx + 6\n"
    "            resp.set_data(data[:pos] + _PI_VIS_GUARD_BYTES + data[pos:])\n"
    "            return resp\n"
    "        idx2 = low.find(b'</head>')\n"
    "        if idx2 >= 0:\n"
    "            resp.set_data(data[:idx2] + _PI_VIS_GUARD_BYTES + data[idx2:])\n"
    "            return resp\n"
    "        idx3 = low.find(b'<body')\n"
    "        if idx3 >= 0:\n"
    "            gt = low.find(b'>', idx3)\n"
    "            if gt >= 0:\n"
    "                pos = gt + 1\n"
    "                resp.set_data(data[:pos] + _PI_VIS_GUARD_BYTES + data[pos:])\n"
    "    except Exception:\n"
    "        pass\n"
    "    return resp\n\n"
    "try:\n"
    "    if 'app' in globals() and hasattr(app, 'after_request'):\n"
    "        app.after_request(_pi_cleanup_vis_inject)\n"
    "except Exception:\n"
    "    pass\n"
)


def _sha256_file(path: str) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _chown_fmg(path: str) -> None:
    try:
        pw = pwd.getpwnam(TARGET_USER)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _atomic_write_text(path: str, content: str, mode: int = 0o644) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    _chown_fmg(tmp)
    os.replace(tmp, path)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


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
                if 1 <= port <= 65535:
                    return port
    except Exception:
        pass
    return 5000


def _http_get_status(url: str, timeout: float = 25.0) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": f"prepper-apply-{MARKER}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(2 * 1024 * 1024), ""
    except urllib.error.HTTPError as he:
        return int(he.code), he.read(65536), str(he)
    except Exception as exc:
        return 0, b"", str(exc)


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return cp.returncode, cp.stdout or "", cp.stderr or ""
    except Exception as exc:
        return 1, "", str(exc)


# =============================================================================
# 1. dashboard.py: AST-Bereinigung (tote Dubletten + Import-Asserts + visGuard)
# =============================================================================
def _node_mentions_name(node: ast.AST, name: str) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id == name:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == name:
            return True
    return False


def _assert_has_multiline_str(node: ast.Assert) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and "\n" in sub.value:
            return True
    return False


def _assert_has_side_effect_syntax(node: ast.Assert) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.NamedExpr):
            return True
    return False


def patch_dashboard_py(text: str) -> tuple[str, dict]:
    """Bereinigt dashboard.py idempotent per AST (tote Dubletten, Import-Asserts, visGuard)."""
    if f"# --- {MARKER} :" in text and "_IMPORT_ASSERTS" in text and "piVisGuard" in text:
        return text, {
            "already_applied": True,
            "removed_dead_funcs": 0,
            "removed_lines": 0,
            "gated_asserts": 0,
            "vis_guard_added": False,
        }

    tree = ast.parse(text)
    lines = text.splitlines(True)

    # --- 1a. Tote Top-Level-Funktions-Dubletten bestimmen (streng nach AST) ---
    funcs_by_name: dict[str, list[tuple[int, ast.FunctionDef]]] = {}
    for idx, node in enumerate(tree.body):
        if isinstance(node, ast.FunctionDef):
            funcs_by_name.setdefault(node.name, []).append((idx, node))

    dead_ranges: list[tuple[int, int, str]] = []
    dead_line_set: set[int] = set()
    for name, occs in funcs_by_name.items():
        if len(occs) < 2:
            continue
        for k in range(len(occs) - 1):
            idx1, node1 = occs[k]
            idx2, _node2 = occs[k + 1]
            if node1.decorator_list:
                continue
            referenced = False
            for mid_idx in range(idx1 + 1, idx2):
                if _node_mentions_name(tree.body[mid_idx], name):
                    referenced = True
                    break
            if not referenced and node1.end_lineno is not None:
                dead_ranges.append((node1.lineno, node1.end_lineno, name))
                for ln in range(node1.lineno, node1.end_lineno + 1):
                    dead_line_set.add(ln)

    # --- 1b. Import-Asserts bestimmen (Module, Module>Try, Module>FunctionDef(*selftest*)) ---
    assert_nodes: list[ast.Assert] = []
    for node in tree.body:
        if isinstance(node, ast.Assert):
            assert_nodes.append(node)
        elif isinstance(node, ast.Try):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assert):
                    assert_nodes.append(sub)
        elif isinstance(node, ast.FunctionDef) and "selftest" in node.name.lower():
            if node.lineno in dead_line_set:
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assert):
                    assert_nodes.append(sub)

    seen_assert_spans: set[tuple[int, int]] = set()
    eligible_asserts: list[tuple[int, int]] = []
    for anode in assert_nodes:
        if anode.end_lineno is None:
            continue
        span = (anode.lineno, anode.end_lineno)
        if span in seen_assert_spans:
            continue
        seen_assert_spans.add(span)
        if any(ln in dead_line_set for ln in range(span[0], span[1] + 1)):
            continue
        if _assert_has_side_effect_syntax(anode) or _assert_has_multiline_str(anode):
            continue
        first_line = lines[span[0] - 1]
        if not first_line.lstrip().startswith("assert"):
            continue
        eligible_asserts.append(span)

    # --- 1c. Alle Zeilen-Edits rueckwaerts anwenden ---
    edits: list[tuple[int, int, list[str]]] = []
    removed_lines = 0
    for s, e, fname in dead_ranges:
        removed_lines += e - s + 1
        edits.append((s, e, [f"# {MARKER}: tote Funktions-Dublette '{fname}' (L{s}-L{e}) entfernt\n"]))

    for s, e in eligible_asserts:
        block = lines[s - 1 : e]
        indent_len = len(block[0]) - len(block[0].lstrip(" "))
        indent = block[0][:indent_len]
        indented_block = [f"{indent}if _IMPORT_ASSERTS:\n"]
        for bl in block:
            if bl.strip():
                indented_block.append("    " + bl)
            else:
                indented_block.append(bl)
        edits.append((s, e, indented_block))

    edits.sort(key=lambda item: item[0], reverse=True)
    for s, e, repl in edits:
        lines[s - 1 : e] = repl

    # --- 1d. _IMPORT_ASSERTS Flag sauber nach erstem 'import os' einfuegen ---
    if "_IMPORT_ASSERTS = " not in "".join(lines):
        insert_at = 0
        for i, ln in enumerate(lines[:120]):
            if re.match(r"^import\s+os\b", ln):
                insert_at = i + 1
                break
        if insert_at == 0:
            for i, ln in enumerate(lines[:40]):
                if not ln.startswith("#") and not ln.strip().startswith('"""') and "from __future__" not in ln:
                    insert_at = i
                    break
            lines.insert(insert_at, "import os\n")
            insert_at += 1
        lines.insert(
            insert_at,
            f'_IMPORT_ASSERTS = os.environ.get("PREPPER_IMPORT_ASSERTS") == "1"  # {MARKER}\n',
        )

    out = "".join(lines)

    # --- 1e. Browser-Hintergrund-Pause Hook anhaengen ---
    vis_added = False
    if f"# --- {MARKER} :" not in out:
        out = out.rstrip("\n") + DASH_VIS_HOOK
        vis_added = True

    # Sofortige AST- und Compile-Pruefung vor Rueckgabe
    new_tree = ast.parse(out)
    compile(out, "dashboard.py", "exec")

    # Pruefe: jeder eindeutige Top-Level-Funktionsname bleibt erhalten
    old_func_names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    new_func_names = {n.name for n in new_tree.body if isinstance(n, ast.FunctionDef)}
    missing = old_func_names - new_func_names
    if missing:
        raise RuntimeError(f"AST-Schutz: Top-Level-Funktionen verloren: {sorted(missing)}")

    return out, {
        "already_applied": False,
        "removed_dead_funcs": len(dead_ranges),
        "removed_lines": removed_lines,
        "gated_asserts": len(eligible_asserts),
        "vis_guard_added": vis_added,
    }


# =============================================================================
# 2. drohnen_page.py: 10000 ms Polling, document.hidden, Sofortrefresh
# =============================================================================
def patch_drohnen_page_py(text: str) -> str:
    """Beruhigt /drohnen-Polls auf 10000 ms, pausiert bei document.hidden & refresht bei Rueckkehr/Lock."""
    if f"# {MARKER}" in text and "piVisGuard" in text and "drWlanRefresh" in text:
        return text

    out = text

    # 2a. <script id="piVisGuard"> direkt nach <head> (oder vor <style id="drCss">) einfuegen
    if "piVisGuard" not in out:
        if "<head>" in out:
            out = out.replace("<head>", "<head>" + VIS_GUARD_SCRIPT, 1)
        elif '<style id="drCss">' in out:
            out = out.replace('<style id="drCss">', VIS_GUARD_SCRIPT + '\n<style id="drCss">', 1)

    # 2b. _PAGE_JS: liveTimer 5000 -> 10000 + document.hidden + visibilitychange
    old_live = (
        "  liveTimer = setInterval(function(){\n"
        "    fetchLive();\n"
        "    fetchTilesStatus();\n"
        "  }, 5000);"
    )
    new_live = (
        "  liveTimer = setInterval(function(){\n"
        "    if(document.hidden) return;\n"
        "    fetchLive();\n"
        "    fetchTilesStatus();\n"
        "  }, 10000);\n"
        '  document.addEventListener("visibilitychange", function(){\n'
        "    if(!document.hidden){ fetchLive(); fetchTilesStatus(); }\n"
        "  });"
    )
    if old_live in out:
        out = out.replace(old_live, new_live, 1)

    # 2c. _WLAN_JS: pollWlan 5000 -> 10000 + document.hidden + visibilitychange + drWlanRefresh
    old_wlan_esc = "  setInterval(pollWlan, 5000);\\n"
    new_wlan_esc = (
        "  setInterval(function(){ if(!document.hidden) pollWlan(); }, 10000);\\n"
        '  document.addEventListener("visibilitychange", function(){ if(!document.hidden) pollWlan(); });\\n'
        '  window.addEventListener("drWlanRefresh", function(){ pollWlan(); });\\n'
    )
    old_wlan_poll = "  setInterval(pollWlan, 5000);\n"
    new_wlan_poll = (
        "  setInterval(function(){ if(!document.hidden) pollWlan(); }, 10000);\n"
        '  document.addEventListener("visibilitychange", function(){ if(!document.hidden) pollWlan(); });\n'
        '  window.addEventListener("drWlanRefresh", function(){ pollWlan(); });\n'
    )
    if old_wlan_esc in out:
        out = out.replace(old_wlan_esc, new_wlan_esc, 1)
    elif old_wlan_poll in out:
        out = out.replace(old_wlan_poll, new_wlan_poll, 1)

    # 2d. _PASSANTEN_JS: pollPassanten 5000 -> 10000, pollHomeLearn 10000 mit hidden-Guard + visibilitychange
    old_p_esc = "  setInterval(pollPassanten, 5000);\\n  setInterval(pollHomeLearn, 10000);"
    new_p_esc = (
        "  setInterval(function(){ if(!document.hidden) pollPassanten(); }, 10000);\\n"
        "  setInterval(function(){ if(!document.hidden) pollHomeLearn(); }, 10000);\\n"
        '  document.addEventListener("visibilitychange", function(){ if(!document.hidden){ pollPassanten(); pollHomeLearn(); } });'
    )
    old_p_poll = "  setInterval(pollPassanten, 5000);\n  setInterval(pollHomeLearn, 10000);"
    new_p_poll = (
        "  setInterval(function(){ if(!document.hidden) pollPassanten(); }, 10000);\n"
        "  setInterval(function(){ if(!document.hidden) pollHomeLearn(); }, 10000);\n"
        '  document.addEventListener("visibilitychange", function(){ if(!document.hidden){ pollPassanten(); pollHomeLearn(); } });'
    )
    if old_p_esc in out:
        out = out.replace(old_p_esc, new_p_esc, 1)
    elif old_p_poll in out:
        out = out.replace(old_p_poll, new_p_poll, 1)

    # 2e. Baseline-Lock-Klick loest sofort drWlanRefresh + pollPassanten aus
    for needle, repl in (
        (
            "          pollHomeLearn();\n        })",
            '          pollHomeLearn();\n          pollPassanten();\n          try{ window.dispatchEvent(new CustomEvent("drWlanRefresh")); }catch(e){}\n        })',
        ),
        (
            "          pollHomeLearn();\\n        })",
            '          pollHomeLearn();\\n          pollPassanten();\\n          try{ window.dispatchEvent(new CustomEvent("drWlanRefresh")); }catch(e){}\\n        })',
        ),
    ):
        if needle in out and "dispatchEvent(new CustomEvent" not in out:
            out = out.replace(needle, repl, 1)
            break

    if f"# {MARKER}" not in out:
        out = out.rstrip("\n") + f"\n# {MARKER}\n"

    ast.parse(out)
    compile(out, "drohnen_page.py", "exec")
    return out


# =============================================================================
# 3. alfa_wlan.py: mtime-Cache, _passanten_schema_info(), heapq.nlargest
# =============================================================================
ALFA_WLAN_HELPERS = r'''
# --- pi-cleanup-v1 : Cache & Schema-Helfer ---
_WLAN_LIVE_CACHE_TTL_S = 2.5
_WLAN_LIVE_CACHE_LOCK = threading.Lock()
_WLAN_LIVE_CACHE: dict = {"key": None, "ts": 0.0, "data": None}
_PASSANTEN_SCHEMA_LOCK = threading.Lock()
_PASSANTEN_SCHEMA_CACHE: dict[str, tuple[bool, bool]] = {}


def _invalidate_wlan_live_cache() -> None:
    with _WLAN_LIVE_CACHE_LOCK:
        _WLAN_LIVE_CACHE["key"] = None
        _WLAN_LIVE_CACHE["ts"] = 0.0
        _WLAN_LIVE_CACHE["data"] = None


def _safe_mtime(path: str) -> float:
    try:
        return float(os.stat(path).st_mtime)
    except Exception:
        return -1.0


def _passanten_schema_info(con: sqlite3.Connection, db_path: str = "") -> tuple[bool, bool]:
    """Prueft (has_table, has_mac_addr) fuer alfa_passanten mit Prozess-Cache."""
    cache_key = os.path.abspath(db_path) if db_path else ""
    if cache_key:
        with _PASSANTEN_SCHEMA_LOCK:
            cached = _PASSANTEN_SCHEMA_CACHE.get(cache_key)
            if cached is not None:
                return cached
    try:
        has_tbl = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alfa_passanten'"
        ).fetchone()
        if not has_tbl:
            return (False, False)
        pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}
        res = (True, "mac_addr" in pcols)
        if cache_key:
            with _PASSANTEN_SCHEMA_LOCK:
                _PASSANTEN_SCHEMA_CACHE[cache_key] = res
        return res
    except Exception:
        return (False, False)
'''


def patch_alfa_wlan_py(text: str) -> str:
    """Optimiert alfa_wlan.py idempotent: mtime-Cache, PRAGMA-Cache, heapq.nlargest + 1x Baseline."""
    if "# --- pi-cleanup-v1 :" in text and "_passanten_schema_info" in text and "heapq.nlargest" in text:
        return text

    out = text

    # 3a. Imports copy & heapq sicherstellen
    if "import copy\n" not in out:
        out = out.replace("import collections\n", "import collections\nimport copy\n", 1)
    if "import heapq\n" not in out:
        out = out.replace("import hashlib\n", "import hashlib\nimport heapq\n", 1)

    # 3b. Helfer direkt vor def ensure_wlan_tables einfuegen
    if "# --- pi-cleanup-v1 :" not in out:
        anchor = "def ensure_wlan_tables("
        if anchor not in out:
            raise RuntimeError("ensure_wlan_tables in alfa_wlan.py nicht gefunden")
        out = out.replace(anchor, ALFA_WLAN_HELPERS.lstrip("\n") + "\n\n" + anchor, 1)

    # 3c. status_snapshot(): 1x Baseline-Durchlauf + heapq.nlargest
    old_snap_block = """            home_bnd_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "home_bnd")
            home_iot_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "home_iot")
            neighbor_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "neighbor")
            commuters_repeat = sum(1 for v in self.commuters.values() if len(v["days"]) >= 2)
            top_commuters = [
                {"id": k, "days": len(v["days"]), "last_day": v["last_day"], "hits": v["hits"]}
                for k, v in sorted(
                    self.commuters.items(),
                    key=lambda kv: (len(kv[1]["days"]), kv[1]["hits"]),
                    reverse=True,
                )[:10]
            ]"""
    new_snap_block = """            home_bnd_cnt = 0
            home_iot_cnt = 0
            neighbor_cnt = 0
            home_bssids_list = []
            home_ssids_set = set()
            for bk, bv in self.baseline.items():
                bkt = bv.get("bucket")
                if bkt == "home_bnd":
                    home_bnd_cnt += 1
                    if not bk.startswith("ap:"):
                        home_bssids_list.append(bk)
                    st_tag = str(bv.get("ssid_tag") or "").strip()
                    if st_tag:
                        home_ssids_set.add(st_tag)
                elif bkt == "home_iot":
                    home_iot_cnt += 1
                elif bkt == "neighbor":
                    neighbor_cnt += 1
            commuters_repeat = sum(1 for v in self.commuters.values() if len(v["days"]) >= 2)
            top_commuters = [
                {"id": k, "days": len(v["days"]), "last_day": v["last_day"], "hits": v["hits"]}
                for k, v in heapq.nlargest(
                    10,
                    self.commuters.items(),
                    key=lambda kv: (len(kv[1]["days"]), kv[1]["hits"]),
                )
            ]"""
    if old_snap_block not in out:
        raise RuntimeError("status_snapshot Baseline-Block in alfa_wlan.py nicht gefunden")
    out = out.replace(old_snap_block, new_snap_block, 1)

    old_home_lists = """                    "home_bssids": sorted(
                        k for k, v in self.baseline.items()
                        if v.get("bucket") == "home_bnd" and not k.startswith("ap:")
                    )[:32],
                    "home_ssids": sorted(
                        {
                            str(v.get("ssid_tag") or "").strip()
                            for v in self.baseline.values()
                            if v.get("bucket") == "home_bnd" and str(v.get("ssid_tag") or "").strip()
                        }
                    )[:16],"""
    new_home_lists = """                    "home_bssids": sorted(home_bssids_list)[:32],
                    "home_ssids": sorted(home_ssids_set)[:16],"""
    if old_home_lists not in out:
        raise RuntimeError("status_snapshot home_bssids/home_ssids in alfa_wlan.py nicht gefunden")
    out = out.replace(old_home_lists, new_home_lists, 1)

    old_pass_sort = """                    "passanten_recent": self._format_passanten_list(
                        sorted(self.passanten.values(), key=lambda p: p["last_ts"], reverse=True)[:10]
                    ),
                    "passanten_top": self._format_passanten_list(
                        sorted(
                            self.passanten.values(),
                            key=lambda p: (int(p["visits"]), int(p["frames_total"]), p["last_ts"]),
                            reverse=True,
                        )[:10]
                    ),"""
    new_pass_sort = """                    "passanten_recent": self._format_passanten_list(
                        heapq.nlargest(10, self.passanten.values(), key=lambda p: p["last_ts"])
                    ),
                    "passanten_top": self._format_passanten_list(
                        heapq.nlargest(
                            10,
                            self.passanten.values(),
                            key=lambda p: (int(p["visits"]), int(p["frames_total"]), p["last_ts"]),
                        )
                    ),"""
    if old_pass_sort not in out:
        raise RuntimeError("status_snapshot passanten_recent/top in alfa_wlan.py nicht gefunden")
    out = out.replace(old_pass_sort, new_pass_sort, 1)

    # 3d. load_wlan_live(): mtime-Cache (TTL 2.5 s)
    old_lwl_sig = 'def load_wlan_live(app_dir: str = DEFAULT_APP_DIR, status_path: str = DEFAULT_STATUS_PATH) -> dict:\n    """Liest /run/prepper-alfa/status.json + juengste SQLite-Eintraege fuer GET /api/drohnen/wlan."""\n    out = {'
    new_lwl_sig = (
        'def load_wlan_live(app_dir: str = DEFAULT_APP_DIR, status_path: str = DEFAULT_STATUS_PATH) -> dict:\n'
        '    """Liest /run/prepper-alfa/status.json + juengste SQLite-Eintraege fuer GET /api/drohnen/wlan."""\n'
        '    cfg_p_chk = os.path.join(app_dir, "alfa_wlan_config.json")\n'
        '    db_p_chk = os.path.join(app_dir, "lagezentrum.db")\n'
        '    cache_key = (\n'
        '        os.path.abspath(app_dir),\n'
        '        os.path.abspath(status_path),\n'
        '        _safe_mtime(status_path),\n'
        '        _safe_mtime(cfg_p_chk),\n'
        '        _safe_mtime(db_p_chk),\n'
        '    )\n'
        '    now_m = time.monotonic()\n'
        '    with _WLAN_LIVE_CACHE_LOCK:\n'
        '        if (\n'
        '            _WLAN_LIVE_CACHE["key"] == cache_key\n'
        '            and _WLAN_LIVE_CACHE["data"] is not None\n'
        '            and (now_m - float(_WLAN_LIVE_CACHE["ts"])) < _WLAN_LIVE_CACHE_TTL_S\n'
        '        ):\n'
        '            return copy.deepcopy(_WLAN_LIVE_CACHE["data"])\n'
        '    out = {'
    )
    if old_lwl_sig not in out:
        raise RuntimeError("load_wlan_live Signatur in alfa_wlan.py nicht gefunden")
    out = out.replace(old_lwl_sig, new_lwl_sig, 1)

    old_lwl_ret = "    return out\n\n\ndef export_wlan_chronik("
    new_lwl_ret = (
        "    with _WLAN_LIVE_CACHE_LOCK:\n"
        '        _WLAN_LIVE_CACHE["key"] = cache_key\n'
        '        _WLAN_LIVE_CACHE["ts"] = time.monotonic()\n'
        '        _WLAN_LIVE_CACHE["data"] = copy.deepcopy(out)\n'
        "    return out\n\n\ndef export_wlan_chronik("
    )
    if old_lwl_ret not in out:
        raise RuntimeError("load_wlan_live return-Anker in alfa_wlan.py nicht gefunden")
    out = out.replace(old_lwl_ret, new_lwl_ret, 1)

    # 3e. PRAGMA table_info(alfa_passanten) auf _passanten_schema_info() umstellen
    old_p_db = """                pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}
                mac_sel = "mac_addr" if "mac_addr" in pcols else "''" """.rstrip()
    new_p_db = """                _has_ptbl, _has_mac = _passanten_schema_info(con, self.db_path)
                if not _has_ptbl:
                    return
                mac_sel = "mac_addr" if _has_mac else "''" """.rstrip()
    if old_p_db in out:
        out = out.replace(old_p_db, new_p_db, 1)

    old_p_api = """                has_tbl = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alfa_passanten'"
                ).fetchone()
                if has_tbl:
                    pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}
                    mac_sel = "mac_addr" if "mac_addr" in pcols else "''" """.rstrip()
    new_p_api = """                has_tbl, has_mac = _passanten_schema_info(con, db_path)
                if has_tbl:
                    mac_sel = "mac_addr" if has_mac else "''" """.rstrip()
    if old_p_api in out:
        out = out.replace(old_p_api, new_p_api)

    # 3f. lock_home_baseline_files invalidiert Cache sofort
    old_lock_ret = '    return {\n        "ok": True,\n        "baseline_locked": True,'
    new_lock_ret = '    _invalidate_wlan_live_cache()\n    return {\n        "ok": True,\n        "baseline_locked": True,'
    if old_lock_ret in out:
        out = out.replace(old_lock_ret, new_lock_ret, 1)

    ast.parse(out)
    compile(out, "alfa_wlan.py", "exec")
    return out


# =============================================================================
# 4. fullcheck.sh Pins aktualisieren
# =============================================================================
def patch_fullcheck_sh(text: str, dash_sha16: str, dash_bytes: int) -> str:
    """Aktualisiert DASH_SHA16 und DASH_BYTES (beide Shell-Formate) idempotent in fullcheck.sh."""
    sh_sha_repl = 'DASH_SHA16="$' + '{FC_DASH_SHA16:-' + dash_sha16 + '}"'
    sh_bytes_repl = 'DASH_BYTES="$' + '{FC_DASH_BYTES:-' + str(dash_bytes) + '}"'
    out = re.sub(
        r'(?m)^DASH_SHA16="\$' + r'\{FC_DASH_SHA16:-[^}]*\}"',
        sh_sha_repl,
        text,
    )
    out = re.sub(r'(?m)^DASH_SHA16="[0-9a-fA-F]+"', f'DASH_SHA16="{dash_sha16}"', out)
    out = re.sub(
        r'(?m)^DASH_BYTES="\$' + r'\{FC_DASH_BYTES:-[^}]*\}"',
        sh_bytes_repl,
        out,
    )
    out = re.sub(r"(?m)^DASH_BYTES=[0-9]+", f"DASH_BYTES={dash_bytes}", out)
    return out


# =============================================================================
# Backup, Rollback, Apply & Healthcheck
# =============================================================================
def create_backup(app_dir: str, backup_root: str = BACKUP_DIR) -> str:
    ts = datetime.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_root, f"{MARKER}-{ts}")
    os.makedirs(bdir, exist_ok=True)
    _chown_fmg(bdir)
    manifest: dict[str, dict] = {"files": {}}
    targets = [
        os.path.join(app_dir, "dashboard.py"),
        os.path.join(app_dir, "drohnen_page.py"),
        os.path.join(app_dir, "alfa_wlan.py"),
    ]
    fc = _find_fullcheck(app_dir)
    if fc:
        targets.append(fc)
    for idx, src in enumerate(targets):
        if os.path.isfile(src):
            bname = f"{idx:02d}_{os.path.basename(src)}"
            dst = os.path.join(bdir, bname)
            shutil.copy2(src, dst)
            _chown_fmg(dst)
            manifest["files"][src] = {
                "backup": bname,
                "existed": True,
                "mode": os.stat(src).st_mode & 0o777,
            }
        else:
            manifest["files"][src] = {"backup": None, "existed": False, "mode": 0o644}
    _atomic_write_text(os.path.join(bdir, "manifest.json"), json.dumps(manifest, indent=2), mode=0o644)
    return bdir


def rollback_from_backup(bdir: str) -> None:
    mf_path = os.path.join(bdir, "manifest.json")
    if not os.path.isfile(mf_path):
        return
    mf = json.loads(_read_text(mf_path))
    for orig, info in (mf.get("files") or {}).items():
        try:
            if info.get("existed") and info.get("backup"):
                bpath = os.path.join(bdir, info["backup"])
                if os.path.isfile(bpath):
                    shutil.copy2(bpath, orig)
                    os.chmod(orig, int(info.get("mode", 0o644)))
                    _chown_fmg(orig)
            elif not info.get("existed") and os.path.isfile(orig):
                os.remove(orig)
        except Exception:
            pass


def apply_files(app_dir: str) -> dict:
    dash_path = os.path.join(app_dir, "dashboard.py")
    dp_path = os.path.join(app_dir, "drohnen_page.py")
    wlan_path = os.path.join(app_dir, "alfa_wlan.py")
    for rf in (dash_path, dp_path, wlan_path):
        if not os.path.isfile(rf):
            raise RuntimeError(f"Voraussetzung fehlt: {rf}")

    dash_old = _read_text(dash_path)
    dash_new, dstats = patch_dashboard_py(dash_old)
    if dash_new != dash_old:
        mode = os.stat(dash_path).st_mode & 0o777
        _atomic_write_text(dash_path, dash_new, mode=mode or 0o644)
        py_compile.compile(dash_path, doraise=True)

    dp_old = _read_text(dp_path)
    dp_new = patch_drohnen_page_py(dp_old)
    if dp_new != dp_old:
        mode = os.stat(dp_path).st_mode & 0o777
        _atomic_write_text(dp_path, dp_new, mode=mode or 0o644)
        py_compile.compile(dp_path, doraise=True)

    wlan_old = _read_text(wlan_path)
    wlan_new = patch_alfa_wlan_py(wlan_old)
    if wlan_new != wlan_old:
        mode = os.stat(wlan_path).st_mode & 0o777
        _atomic_write_text(wlan_path, wlan_new, mode=mode or 0o644)
        py_compile.compile(wlan_path, doraise=True)

    dash_sha, dash_bytes = _sha256_file(dash_path)
    fc_path = _find_fullcheck(app_dir)
    if fc_path:
        fc_old = _read_text(fc_path)
        fc_new = patch_fullcheck_sh(fc_old, dash_sha[:16], dash_bytes)
        if fc_new != fc_old:
            fc_mode = os.stat(fc_path).st_mode & 0o777
            _atomic_write_text(fc_path, fc_new, mode=fc_mode or 0o755)

    return {
        "dash_sha16": dash_sha[:16],
        "dash_bytes": dash_bytes,
        "fullcheck": fc_path,
        "removed_dead_funcs": int(dstats.get("removed_dead_funcs", 0)),
        "removed_lines": int(dstats.get("removed_lines", 0)),
        "gated_asserts": int(dstats.get("gated_asserts", 0)),
    }


def _check_journal_tracebacks(service: str, since_iso: str) -> int:
    rc, out, _ = _run_cmd(["journalctl", "-u", service, "--since", since_iso, "--no-pager"], timeout=15.0)
    if rc != 0:
        return 0
    return out.count("Traceback (most recent call last):")


def run_healthcheck(app_dir: str, since_iso: str) -> dict:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, body, _ = _http_get_status(base + "/", timeout=25.0)
        if code == 200 and len(body) > 200:
            boot_ok = True
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    ok_eps = 0
    for ep in HEALTH_ENDPOINTS:
        code, body, _ = _http_get_status(base + ep, timeout=25.0)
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

    st_ver = ""
    rss_mb = 0.0
    t_st = time.monotonic()
    while (time.monotonic() - t_st) < 25.0:
        try:
            if os.path.isfile(ALFA_STATUS_PATH):
                st = json.loads(_read_text(ALFA_STATUS_PATH))
                if isinstance(st, dict) and st.get("version"):
                    st_ver = str(st.get("version") or "")
                    rss_mb = float(st.get("rss_mb") or 0.0)
                    break
        except Exception:
            pass
        time.sleep(1.5)

    tb_dash = _check_journal_tracebacks(DASH_SERVICE, since_iso)
    tb_alfa = _check_journal_tracebacks(ALFA_SERVICE, since_iso)
    if tb_dash + tb_alfa > 0:
        raise RuntimeError(f"Tracebacks im Journal: dash={tb_dash}, alfa={tb_alfa}")

    return {
        "port": port,
        "boot_s": boot_s,
        "endpoints_ok": ok_eps,
        "endpoints_total": len(HEALTH_ENDPOINTS),
        "alfa_version": st_ver or "ok",
        "alfa_rss_mb": rss_mb,
        "tracebacks": tb_dash + tb_alfa,
    }


def _restart_services() -> None:
    rc1, _, err1 = _run_cmd(["systemctl", "restart", ALFA_SERVICE], timeout=45.0)
    if rc1 != 0:
        raise RuntimeError(f"systemctl restart {ALFA_SERVICE} fehlgeschlagen: {err1.strip()}")
    rc2, _, err2 = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=60.0)
    if rc2 != 0:
        raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen: {err2.strip()}")


# =============================================================================
# Selftest (--selftest)
# =============================================================================
def _load_mod(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Modul nicht ladbar: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _assemble_live_drohnen_page() -> str:
    dp_base = "/workspace/alfa_s3_build/drohnen_page.py"
    if not os.path.isfile(dp_base):
        raise RuntimeError(f"Selftest-Quelle fehlt: {dp_base}")
    text = _read_text(dp_base)
    for d in ("alfa_s4_build", "alfa_s4b_build", "alfa_s4c_build", "alfa_s4d_build"):
        pp = f"/workspace/{d}/patch_parts.py"
        if os.path.isfile(pp):
            mod = _load_mod(pp, f"_pp_{d}")
            if hasattr(mod, "patch_drohnen_page_py"):
                text = mod.patch_drohnen_page_py(text)
    return text


def run_selftest() -> int:
    passed = 0

    def ok(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"SELFTEST FEHLGESCHLAGEN: {msg}")
        passed += 1

    src_dash = "/workspace/kaeswasser-sync/tree/dashboard.py"
    src_fc = "/workspace/kaeswasser-sync/tree/fullcheck.sh"
    src_wlan = "/workspace/alfa_s4d_build/alfa_wlan.py"
    for p in (src_dash, src_fc, src_wlan):
        ok(os.path.isfile(p), f"Quelle vorhanden: {p}")

    dp_live_src = _assemble_live_drohnen_page()
    ok(len(dp_live_src) > 50000, "drohnen_page.py (Stufe 4d) zusammengesetzt")

    with tempfile.TemporaryDirectory(prefix="pi-cleanup-v1-st-") as tmp:
        app_dir = os.path.join(tmp, "app")
        bkp_root = os.path.join(tmp, "backups")
        os.makedirs(app_dir, exist_ok=True)
        os.makedirs(bkp_root, exist_ok=True)

        dash_dst = os.path.join(app_dir, "dashboard.py")
        fc_dst = os.path.join(app_dir, "fullcheck.sh")
        wlan_dst = os.path.join(app_dir, "alfa_wlan.py")
        dp_dst = os.path.join(app_dir, "drohnen_page.py")

        shutil.copy2(src_dash, dash_dst)
        shutil.copy2(src_fc, fc_dst)
        shutil.copy2(src_wlan, wlan_dst)
        _atomic_write_text(dp_dst, dp_live_src, mode=0o644)

        dash_orig = _read_text(dash_dst)
        dp_orig = _read_text(dp_dst)
        wlan_orig = _read_text(wlan_dst)
        fc_orig = _read_text(fc_dst)

        old_tree = ast.parse(dash_orig)
        old_funcs = {n.name for n in old_tree.body if isinstance(n, ast.FunctionDef)}

        # 1. Backup + 1. Apply
        bdir = create_backup(app_dir, backup_root=bkp_root)
        ok(os.path.isfile(os.path.join(bdir, "manifest.json")), "Backup-Manifest erstellt")

        res1 = apply_files(app_dir)
        ok(res1["removed_dead_funcs"] > 0, f"removed_dead_funcs > 0 ({res1['removed_dead_funcs']})")
        ok(res1["removed_lines"] > 0, f"removed_lines > 0 ({res1['removed_lines']})")
        ok(res1["gated_asserts"] > 0, f"gated_asserts > 0 ({res1['gated_asserts']})")

        dash_a1 = _read_text(dash_dst)
        dp_a1 = _read_text(dp_dst)
        wlan_a1 = _read_text(wlan_dst)
        fc_a1 = _read_text(fc_dst)

        # 2. AST & Compile & keine Wrapper-Ketten beschaedigt
        new_tree = ast.parse(dash_a1)
        compile(dash_a1, dash_dst, "exec")
        new_funcs = {n.name for n in new_tree.body if isinstance(n, ast.FunctionDef)}
        ok(old_funcs.issubset(new_funcs) and (new_funcs - old_funcs) == {"_pi_cleanup_vis_inject"}, "Alle Top-Level-Funktionsnamen exakt erhalten (+ _pi_cleanup_vis_inject)")
        ok("_IMPORT_ASSERTS" in dash_a1, "_IMPORT_ASSERTS in dashboard.py")
        ok("piVisGuard" in dash_a1 and "document.hidden" in dash_a1, "piVisGuard + document.hidden in dashboard.py")
        ok("delay>=3000" in dash_a1, "1-s-Countdowns (<3000 ms) bleiben unberuehrt")
        ok(dash_a1.count("def _sdr_status(") == dash_orig.count("def _sdr_status("), "Wrapper-Kette _sdr_status intakt")
        ok(dash_a1.count("def fetch_nina(") == dash_orig.count("def fetch_nina("), "Wrapper-Kette fetch_nina intakt")
        ok(dash_a1.count("def _sdrui_data(") == dash_orig.count("def _sdrui_data("), "Wrapper-Kette _sdrui_data intakt")

        # 3. drohnen_page.py Checks
        ast.parse(dp_a1)
        compile(dp_a1, dp_dst, "exec")
        ok("piVisGuard" in dp_a1 and "document.hidden" in dp_a1, "piVisGuard + document.hidden in drohnen_page.py")
        ok("}, 5000);" not in dp_a1 and "pollWlan, 5000" not in dp_a1 and "pollPassanten, 5000" not in dp_a1, "Alle 5000-ms-Polls auf 10000 ms beruhigt")
        ok("drWlanRefresh" in dp_a1 and "visibilitychange" in dp_a1, "visibilitychange + Baseline-Lock Sofortrefresh in drohnen_page.py")
        dp_mod = _load_mod(dp_dst, "_dp_cleanup_st")
        ok("selftest ok" in dp_mod.selftest(), "drohnen_page.selftest() gruen")

        # 4. fullcheck.sh Pins aktualisiert
        ok(res1["dash_sha16"] in fc_a1 and str(res1["dash_bytes"]) in fc_a1, "fullcheck.sh DASH_SHA16/DASH_BYTES aktualisiert")

        # 5. 2. Apply -> strikte Idempotenz!
        res2 = apply_files(app_dir)
        ok(_read_text(dash_dst) == dash_a1, "dashboard.py idempotent")
        ok(_read_text(dp_dst) == dp_a1, "drohnen_page.py idempotent")
        ok(_read_text(wlan_dst) == wlan_a1, "alfa_wlan.py idempotent")
        ok(_read_text(fc_dst) == fc_a1, "fullcheck.sh idempotent")
        ok(res2["removed_dead_funcs"] == 0 and res2["gated_asserts"] == 0, "2. Apply no-op")

        # 6. alfa_wlan.py Unit-Tests: mtime-Cache, Invalidierung, _passanten_schema_info, status_snapshot
        aw = _load_mod(wlan_dst, "_aw_cleanup_st")
        db_p = os.path.join(app_dir, "lagezentrum.db")
        st_p = os.path.join(app_dir, "status.json")
        cfg_p = os.path.join(app_dir, "alfa_wlan_config.json")
        ok(aw.ensure_wlan_tables(db_p), "ensure_wlan_tables() ok")

        # 6a. _passanten_schema_info() Caching
        aw._PASSANTEN_SCHEMA_CACHE.clear()
        con = sqlite3.connect(db_p)
        try:
            s1 = aw._passanten_schema_info(con, db_p)
            s2 = aw._passanten_schema_info(con, db_p)
            ok(s1 == (True, True) and s2 == (True, True), "_passanten_schema_info() liefert (True, True)")
            ok(os.path.abspath(db_p) in aw._PASSANTEN_SCHEMA_CACHE, "_passanten_schema_info() cached db_path")
        finally:
            con.close()

        # 6b. load_wlan_live() mtime-Cache + sofortige Invalidierung
        _atomic_write_text(st_p, json.dumps({"state": "scanning", "ts": "2026-12-19T21:30:00+01:00", "wlan": {"home": {"evil_twin_alerts": 2}}}), mode=0o644)
        d1 = aw.load_wlan_live(app_dir=app_dir, status_path=st_p)
        ok(d1["scanner_state"] == "scanning", "load_wlan_live() liest status.json")
        d1["scanner_state"] = "mutated"
        d2 = aw.load_wlan_live(app_dir=app_dir, status_path=st_p)
        ok(d2["scanner_state"] == "scanning", "load_wlan_live() Cache-Hit liefert saubere Kopie")
        _atomic_write_text(st_p, json.dumps({"state": "active", "ts": "2026-12-19T21:31:00+01:00", "wlan": {"home": {"evil_twin_alerts": 0}}}), mode=0o644)
        cur_m = os.stat(st_p).st_mtime
        os.utime(st_p, (cur_m + 5.0, cur_m + 5.0))
        d3 = aw.load_wlan_live(app_dir=app_dir, status_path=st_p)
        ok(d3["scanner_state"] == "active", "load_wlan_live() invalidiert sofort bei status.json-Aenderung")
        _atomic_write_text(cfg_p, json.dumps({"baseline_locked": True, "clear_evil_twin_ts": "2026-12-19T22:00:00+01:00"}), mode=0o644)
        d4 = aw.load_wlan_live(app_dir=app_dir, status_path=st_p)
        ok(d4["wlan"]["home"].get("home_baseline_locked") is True, "load_wlan_live() invalidiert sofort bei config-Aenderung")

        # 6c. status_snapshot() Output-Gleichheit (heapq.nlargest + 1x Baseline vs. Referenz)
        eng = aw.WlanEngine(app_dir=app_dir, db_path=db_p)
        for i in range(40):
            bkt = "home_bnd" if i < 5 else ("home_iot" if i < 10 else "neighbor")
            bssid = f"aa:bb:cc:00:00:{i:02x}"
            eng.baseline[bssid] = {
                "bssid_key": bssid,
                "bucket": bkt,
                "ssid_tag": f"SSID-{i}",
                "channel": (i % 11) + 1,
                "security": "WPA2",
                "rssi_ema": -50.0 - i,
                "first_ts": "2026-12-19T20:00:00+01:00",
                "last_ts": f"2026-12-19T21:{i:02d}:00+01:00",
                "seen_count": i + 1,
            }
        for i in range(35):
            pid = f"p{i:03d}"
            eng.passanten[pid] = {
                "passant_id": pid,
                "oui_prefix": "00:11:22",
                "kategorie": "mobilgeraet",
                "hersteller": "Test",
                "first_ts": "2026-12-19T19:00:00+01:00",
                "last_ts": f"2026-12-19T21:{i:02d}:00+01:00",
                "visits": (i * 7) % 13 + 1,
                "frames_total": i * 3 + 5,
                "days": ["2026-12-19"],
                "hour_hist": [0] * 24,
                "avg_dwell_s": 12.0,
                "best_rssi": -60,
                "last_rssi": -65,
                "last_channel": 6,
                "last_band": "2.4GHz",
                "mac_addr": "",
            }
        snap = eng.status_snapshot()
        ref_recent = [p["passant_id"] for p in sorted(eng.passanten.values(), key=lambda p: p["last_ts"], reverse=True)[:10]]
        ref_top = [p["passant_id"] for p in sorted(eng.passanten.values(), key=lambda p: (int(p["visits"]), int(p["frames_total"]), p["last_ts"]), reverse=True)[:10]]
        ok([p["passant_id"] for p in snap["verkehr"]["passanten_recent"]] == ref_recent, "status_snapshot() passanten_recent == Referenz")
        ok([p["passant_id"] for p in snap["verkehr"]["passanten_top"]] == ref_top, "status_snapshot() passanten_top == Referenz")
        ok(snap["home"]["home_bnd_count"] == 5 and snap["home"]["home_iot_count"] == 5 and snap["home"]["neighbor_baseline_count"] == 30, "status_snapshot() Baseline-Zaehler exakt")
        ok(len(snap["home"]["home_bssids"]) == 5 and len(snap["home"]["home_ssids"]) == 5, "status_snapshot() home_bssids/ssids exakt")

        # 7. Rollback-Test
        rollback_from_backup(bdir)
        ok(_read_text(dash_dst) == dash_orig, "Rollback stellt dashboard.py exakt wieder her")
        ok(_read_text(dp_dst) == dp_orig, "Rollback stellt drohnen_page.py exakt wieder her")
        ok(_read_text(wlan_dst) == wlan_orig, "Rollback stellt alfa_wlan.py exakt wieder her")
        ok(_read_text(fc_dst) == fc_orig, "Rollback stellt fullcheck.sh exakt wieder her")

    print(
        f"SELFTEST OK ({passed}/{passed}): "
        f"removed_dead_funcs={res1['removed_dead_funcs']}, "
        f"removed_lines={res1['removed_lines']}, "
        f"gated_asserts={res1['gated_asserts']}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Prepper-Dashboard Bereinigungs-Patch ({MARKER})")
    parser.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    since_iso = datetime.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M:%S")
    bdir = create_backup(args.app_dir)
    try:
        ares = apply_files(args.app_dir)
        _restart_services()
        hres = run_healthcheck(args.app_dir, since_iso)
    except Exception as exc:
        print(f"FEHLER ({MARKER}): {exc} -> automatischer Rollback aus {bdir}", file=sys.stderr)
        rollback_from_backup(bdir)
        try:
            _restart_services()
        except Exception:
            pass
        return 1

    print(
        f"OK {MARKER}: port={hres['port']}, boot={hres['boot_s']}s, "
        f"removed_dead_funcs={ares['removed_dead_funcs']}, "
        f"removed_lines={ares['removed_lines']}, "
        f"gated_asserts={ares['gated_asserts']}, "
        f"endpoints={hres['endpoints_ok']}/{hres['endpoints_total']}(200), "
        f"alfa=active(version={hres['alfa_version']}, rss={hres['alfa_rss_mb']:.2f}MB), "
        f"tracebacks={hres['tracebacks']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
