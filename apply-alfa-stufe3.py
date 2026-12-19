#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-stufe3.py (Marker: alfa-stufe3)

Eigenstaendiges, idempotentes Apply-Skript fuer Stufe 3 des ALFA-Drohnen- & WLAN-Detektors
auf BND-Prepper (/home/fmg/prepper-dashboard, User fmg).

Umfang:
  1. drohnen_tiles_fetch.py - Resume-faehiger Offline-Kachel-Downloader (Zoom 13-18, 5 km, <= 2 Req/s)
  2. drohnen_page.py        - Seite /drohnen (Offline-5-km-Karte mit lokalem Leaflet, Live-Marker/Pilot/
                              50-150-500-m-Ringe/30-Min.-Last-Seen, Vorfall-#X-Archiv, Replay, KML/JSON-Export
                              inkl. SHA-256-Pruefung, gezieltes Einzelloeschen)
  3. zusatzinfo.py          - Einklappbare Kacheln fuer /drohnen (drohnen.status, drohnen.live, drohnen.archiv)
  4. dashboard.py           - Nav-Link Drohnen (/drohnen), dezenter Kurzlink auf /funk, Routen /drohnen &
                              /api/drohnen/* & /static/drohnen-tiles/<z>/<x>/<y>.png (Lage / unberuehrt)
  5. fullcheck.sh           - Aktualisierte DASH_SHA16/DASH_BYTES Pins (gesucht in Elternordner, /home/fmg, app_dir)
  6. Backup, Healthcheck (9 Endpunkte, Port aus config.py, <= 120 s Boot, >= 25 s Timeout, 2 MB Read-Limit,
     prepper-alfa.service active, 0 Tracebacks) & automatischer Rollback bei Fehler

Aufruf:
  python3 -W error apply-alfa-stufe3.py --selftest
  sudo python3 apply-alfa-stufe3.py
"""
from __future__ import annotations

import argparse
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

MARKER = "alfa-stufe3"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
ALFA_SERVICE = "prepper-alfa.service"
DASH_SERVICE = "prepper-dashboard.service"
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
)

# =============================================================================
# 1. Eingebettete Nutzmodule (lesbar via repr(), kein base64/zlib)
# =============================================================================
DROHNEN_TILES_FETCH_SRC = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""drohnen_tiles_fetch.py (alfa-stufe3)\n\nResume-faehiger, gedrosselter Offline-Kachel-Downloader fuer die 5-km-Drohnenkarte\nrund um Kalchreuth (49.557802 N, 11.155023 E), Zoom 13 bis 18.\n\nEigenschaften:\n  - Strikte Drosselung: hoechstens 2 Requests/Sekunde (Standard 0,55 s Abstand)\n  - Sauberer User-Agent gemaess OSM Tile Usage Policy\n  - Resume-faehig: bereits gueltige lokale PNG-Dateien werden uebersprungen\n  - Atomares Schreiben (.tmp + os.replace) und Status-JSON fuer /api/drohnen/tiles/status\n  - Speichert ausschliesslich lokal unter <app_dir>/static/drohnen-tiles/{z}/{x}/{y}.png\n  - Wirft nie unkontrolliert; saubere SIGTERM/SIGINT-Behandlung\n"""\nfrom __future__ import annotations\n\nimport argparse\nimport datetime\nimport json\nimport math\nimport os\nimport signal\nimport sys\nimport time\nimport urllib.error\nimport urllib.request\n\nVERSION = "alfa-stufe3"\nHOME_LAT = 49.557802\nHOME_LON = 11.155023\nRADIUS_KM = 5.0\nZOOM_MIN = 13\nZOOM_MAX = 18\nMIN_INTERVAL_S = 0.55  # <= 1.82 req/s (streng <= 2 req/s)\nTILE_URL_TEMPLATE = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"\nUSER_AGENT = "PrepperDashboard-DrohnenKarte/1.0 (local offline cache; Kalchreuth 5km)"\nPNG_MAGIC = b"\\x89PNG\\r\\n\\x1a\\n"\n\n_STOP_REQUESTED = False\n\n\ndef _handle_stop(signum, frame):\n    global _STOP_REQUESTED\n    _STOP_REQUESTED = True\n\n\ndef _utc_iso() -> str:\n    try:\n        return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")\n    except Exception:\n        return ""\n\n\ndef latlon_to_tile(lat: float, lon: float, zoom: int) -> tuple:\n    """Konvertiert WGS84-Koordinaten in OSM-Slippy-Map-Kachelkoordinaten (x, y)."""\n    lat_c = max(-85.0511, min(85.0511, float(lat)))\n    lon_c = max(-180.0, min(180.0, float(lon)))\n    n = 1 << int(zoom)\n    x = int((lon_c + 180.0) / 360.0 * n)\n    lat_rad = math.radians(lat_c)\n    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)\n    x = max(0, min(n - 1, x))\n    y = max(0, min(n - 1, y))\n    return x, y\n\n\ndef compute_tile_plan(\n    lat: float = HOME_LAT,\n    lon: float = HOME_LON,\n    radius_km: float = RADIUS_KM,\n    z_min: int = ZOOM_MIN,\n    z_max: int = ZOOM_MAX,\n) -> list:\n    """Berechnet deterministisch alle (z, x, y)-Kacheln fuer den gewuenschten Radius."""\n    plan = []\n    try:\n        dlat = float(radius_km) / 111.32\n        cos_lat = max(0.1, math.cos(math.radians(float(lat))))\n        dlon = float(radius_km) / (111.32 * cos_lat)\n        lat_n = float(lat) + dlat\n        lat_s = float(lat) - dlat\n        lon_w = float(lon) - dlon\n        lon_e = float(lon) + dlon\n        for z in range(int(z_min), int(z_max) + 1):\n            x0, y0 = latlon_to_tile(lat_n, lon_w, z)\n            x1, y1 = latlon_to_tile(lat_s, lon_e, z)\n            xmin, xmax = min(x0, x1), max(x0, x1)\n            ymin, ymax = min(y0, y1), max(y0, y1)\n            for x in range(xmin, xmax + 1):\n                for y in range(ymin, ymax + 1):\n                    plan.append((z, x, y))\n    except Exception:\n        return []\n    return plan\n\n\ndef tiles_root_dir(app_dir: str) -> str:\n    return os.path.join(app_dir, "static", "drohnen-tiles")\n\n\ndef status_json_path(app_dir: str) -> str:\n    return os.path.join(tiles_root_dir(app_dir), "status.json")\n\n\ndef is_valid_png(path: str) -> bool:\n    try:\n        if not os.path.isfile(path):\n            return False\n        if os.path.getsize(path) < 64:\n            return False\n        with open(path, "rb") as fh:\n            return fh.read(8) == PNG_MAGIC\n    except Exception:\n        return False\n\n\ndef _pid_alive(pid: int) -> bool:\n    try:\n        if not pid or pid <= 0:\n            return False\n        os.kill(int(pid), 0)\n        return True\n    except ProcessLookupError:\n        return False\n    except PermissionError:\n        return True\n    except Exception:\n        return False\n\n\ndef _atomic_write_json(path: str, payload: dict) -> None:\n    try:\n        os.makedirs(os.path.dirname(path), exist_ok=True)\n        tmp = path + ".tmp." + str(os.getpid())\n        with open(tmp, "w", encoding="utf-8") as fh:\n            json.dump(payload, fh, ensure_ascii=False, indent=2)\n        os.replace(tmp, path)\n    except Exception:\n        pass\n\n\ndef tile_inventory(\n    app_dir: str,\n    z_min: int = ZOOM_MIN,\n    z_max: int = ZOOM_MAX,\n) -> dict:\n    """Schnelle, rein lesende Bestandsaufnahme der lokalen Offline-Kacheln."""\n    root = tiles_root_dir(app_dir)\n    plan = compute_tile_plan(HOME_LAT, HOME_LON, RADIUS_KM, z_min, z_max)\n    total = len(plan)\n    present = 0\n    by_zoom = {}\n    try:\n        for z in range(int(z_min), int(z_max) + 1):\n            by_zoom[str(z)] = {"total": 0, "present": 0}\n        for z, x, y in plan:\n            zk = str(z)\n            by_zoom[zk]["total"] += 1\n            p = os.path.join(root, zk, str(x), f"{y}.png")\n            if os.path.isfile(p) and os.path.getsize(p) >= 64:\n                present += 1\n                by_zoom[zk]["present"] += 1\n    except Exception:\n        pass\n\n    st = {}\n    sp = status_json_path(app_dir)\n    try:\n        if os.path.isfile(sp):\n            with open(sp, "r", encoding="utf-8") as fh:\n                raw = json.load(fh)\n            if isinstance(raw, dict):\n                st = raw\n    except Exception:\n        st = {}\n\n    running = bool(st.get("running")) and _pid_alive(int(st.get("pid") or 0))\n    leaflet_local = os.path.isfile(os.path.join(app_dir, "static", "leaflet", "leaflet.js"))\n    pct = round((present / total) * 100.0, 1) if total > 0 else 0.0\n    return {\n        "ok": True,\n        "version": VERSION,\n        "total": total,\n        "present": present,\n        "missing": max(0, total - present),\n        "pct": pct,\n        "running": running,\n        "pid": int(st.get("pid") or 0) if running else 0,\n        "downloaded": int(st.get("downloaded") or 0),\n        "failed": int(st.get("failed") or 0),\n        "finished": bool(present >= total and total > 0),\n        "leaflet_local": leaflet_local,\n        "zooms": [int(z_min), int(z_max)],\n        "radius_km": RADIUS_KM,\n        "center": [HOME_LAT, HOME_LON],\n        "by_zoom": by_zoom,\n        "updated_at": st.get("updated_at", ""),\n        "last_error": st.get("last_error", ""),\n    }\n\n\ndef _download_one(url: str, dst: str, timeout: float = 15.0) -> tuple:\n    """Laedt eine einzelne Kachel atomar herunter. Rueckgabe: (ok, err_str, retry_after_s)."""\n    try:\n        req = urllib.request.Request(\n            url,\n            headers={\n                "User-Agent": USER_AGENT,\n                "Accept": "image/png,image/*;q=0.8",\n            },\n            method="GET",\n        )\n        with urllib.request.urlopen(req, timeout=timeout) as resp:\n            if int(resp.status) != 200:\n                return False, f"HTTP {resp.status}", 0.0\n            data = resp.read(512 * 1024)\n        if not data.startswith(PNG_MAGIC) or len(data) < 64:\n            return False, "ungueltige PNG-Daten", 0.0\n        os.makedirs(os.path.dirname(dst), exist_ok=True)\n        tmp = dst + ".tmp." + str(os.getpid())\n        with open(tmp, "wb") as fh:\n            fh.write(data)\n        os.replace(tmp, dst)\n        return True, "", 0.0\n    except urllib.error.HTTPError as exc:\n        ra = 0.0\n        try:\n            if exc.code in (429, 503):\n                ra = max(2.0, min(30.0, float(exc.headers.get("Retry-After", "5"))))\n        except Exception:\n            ra = 5.0\n        return False, f"HTTP {exc.code}", ra\n    except Exception as exc:\n        return False, type(exc).__name__, 0.0\n\n\ndef run_fetch(\n    app_dir: str,\n    z_min: int = ZOOM_MIN,\n    z_max: int = ZOOM_MAX,\n    min_interval_s: float = MIN_INTERVAL_S,\n    max_tiles: int = 0,\n    dry_run: bool = False,\n) -> dict:\n    """Fuehrt den resume-faehigen Download mit <= 2 req/s aus."""\n    global _STOP_REQUESTED\n    _STOP_REQUESTED = False\n    try:\n        signal.signal(signal.SIGTERM, _handle_stop)\n        signal.signal(signal.SIGINT, _handle_stop)\n    except Exception:\n        pass\n\n    root = tiles_root_dir(app_dir)\n    sp = status_json_path(app_dir)\n    os.makedirs(root, exist_ok=True)\n\n    # Doppelstart vermeiden\n    inv0 = tile_inventory(app_dir, z_min, z_max)\n    if inv0["running"] and inv0["pid"] != os.getpid():\n        return inv0\n\n    plan = compute_tile_plan(HOME_LAT, HOME_LON, RADIUS_KM, z_min, z_max)\n    total = len(plan)\n    started_at = _utc_iso()\n    present = 0\n    downloaded = 0\n    skipped = 0\n    failed = 0\n    last_error = ""\n    interval = max(0.50, float(min_interval_s))  # harte Untergrenze <= 2 req/s\n\n    def _save_state(running_flag: bool):\n        pct = round((present / total) * 100.0, 1) if total > 0 else 0.0\n        _atomic_write_json(\n            sp,\n            {\n                "version": VERSION,\n                "running": running_flag,\n                "pid": os.getpid() if running_flag else 0,\n                "total": total,\n                "present": present,\n                "downloaded": downloaded,\n                "skipped": skipped,\n                "failed": failed,\n                "pct": pct,\n                "zooms": [int(z_min), int(z_max)],\n                "radius_km": RADIUS_KM,\n                "center": [HOME_LAT, HOME_LON],\n                "started_at": started_at,\n                "updated_at": _utc_iso(),\n                "finished": bool(present >= total and total > 0),\n                "last_error": last_error,\n            },\n        )\n\n    if dry_run:\n        return {\n            "ok": True,\n            "dry_run": True,\n            "total": total,\n            "present": inv0["present"],\n            "missing": inv0["missing"],\n            "zooms": [int(z_min), int(z_max)],\n            "interval_s": interval,\n        }\n\n    _save_state(True)\n    last_req_t = 0.0\n    fetched_this_run = 0\n    try:\n        for idx, (z, x, y) in enumerate(plan):\n            if _STOP_REQUESTED:\n                break\n            dst = os.path.join(root, str(z), str(x), f"{y}.png")\n            if is_valid_png(dst):\n                present += 1\n                skipped += 1\n                if idx % 200 == 0:\n                    _save_state(True)\n                continue\n\n            if max_tiles > 0 and fetched_this_run >= max_tiles:\n                break\n\n            now_m = time.monotonic()\n            wait_s = interval - (now_m - last_req_t)\n            if wait_s > 0:\n                time.sleep(wait_s)\n            last_req_t = time.monotonic()\n\n            url = TILE_URL_TEMPLATE.format(z=z, x=x, y=y)\n            ok, err, retry_s = _download_one(url, dst)\n            fetched_this_run += 1\n            if ok:\n                present += 1\n                downloaded += 1\n            else:\n                failed += 1\n                last_error = f"{z}/{x}/{y}: {err}"\n                if retry_s > 0 and not _STOP_REQUESTED:\n                    time.sleep(retry_s)\n\n            if fetched_this_run % 10 == 0:\n                _save_state(True)\n    finally:\n        _save_state(False)\n\n    return tile_inventory(app_dir, z_min, z_max)\n\n\ndef selftest() -> str:\n    """Offline-Selbsttest ohne Netzwerkanfragen."""\n    import tempfile\n    import shutil\n\n    x, y = latlon_to_tile(HOME_LAT, HOME_LON, 15)\n    assert 17000 <= x <= 18000 and 10000 <= y <= 12000, (x, y)\n    plan = compute_tile_plan(HOME_LAT, HOME_LON, RADIUS_KM, ZOOM_MIN, ZOOM_MAX)\n    assert len(plan) > 5000, len(plan)\n    assert all(ZOOM_MIN <= z <= ZOOM_MAX for z, _, _ in plan)\n\n    td = tempfile.mkdtemp(prefix="dr_tiles_test_")\n    try:\n        inv0 = tile_inventory(td, 13, 14)\n        assert inv0["total"] > 0 and inv0["present"] == 0 and inv0["running"] is False\n        z0, x0, y0 = compute_tile_plan(HOME_LAT, HOME_LON, RADIUS_KM, 13, 13)[0]\n        p0 = os.path.join(tiles_root_dir(td), str(z0), str(x0), f"{y0}.png")\n        os.makedirs(os.path.dirname(p0), exist_ok=True)\n        with open(p0, "wb") as fh:\n            fh.write(PNG_MAGIC + b"\\x00" * 128)\n        assert is_valid_png(p0) is True\n        inv1 = tile_inventory(td, 13, 14)\n        assert inv1["present"] == 1\n        dry = run_fetch(td, 13, 14, dry_run=True)\n        assert dry["dry_run"] is True and dry["present"] == 1\n    finally:\n        shutil.rmtree(td, ignore_errors=True)\n    return f"drohnen_tiles_fetch selftest ok ({VERSION}, plan_13_18={len(plan)})"\n\n\ndef main(argv=None) -> int:\n    ap = argparse.ArgumentParser(description="Offline-Kachel-Downloader fuer /drohnen (Zoom 13-18, 5 km)")\n    ap.add_argument("--app-dir", default=os.path.dirname(os.path.abspath(__file__)))\n    ap.add_argument("--z-min", type=int, default=ZOOM_MIN)\n    ap.add_argument("--z-max", type=int, default=ZOOM_MAX)\n    ap.add_argument("--interval", type=float, default=MIN_INTERVAL_S)\n    ap.add_argument("--max-tiles", type=int, default=0)\n    ap.add_argument("--status", action="store_true")\n    ap.add_argument("--dry-run", action="store_true")\n    ap.add_argument("--selftest", action="store_true")\n    args = ap.parse_args(argv)\n\n    if args.selftest:\n        print(selftest())\n        return 0\n    if args.status:\n        print(json.dumps(tile_inventory(args.app_dir, args.z_min, args.z_max), ensure_ascii=False))\n        return 0\n    res = run_fetch(\n        app_dir=args.app_dir,\n        z_min=args.z_min,\n        z_max=args.z_max,\n        min_interval_s=args.interval,\n        max_tiles=args.max_tiles,\n        dry_run=args.dry_run,\n    )\n    print(json.dumps(res, ensure_ascii=False))\n    return 0\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'

DROHNEN_PAGE_SRC = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""drohnen_page.py (alfa-stufe3)\n\nEigenstaendiges Rendering- und API-Hilfsmodul fuer die Seite /drohnen des\nPrepper-Dashboards (BND-Prepper, Kalchreuth).\n\nUmfang:\n  - Status-Kopfzeile (alfa_mon, Kanal, BPF, RAM, Pi-GPS-Anker, aktive Drohnen)\n  - Offline-5-km-Karte (Zoom 13-18) mit lokalem Leaflet (/karte/res/leaflet/*),\n    lokalen Kacheln (/static/drohnen-tiles/{z}/{x}/{y}.png), Offline-Radar-Raster,\n    50/150/500-m-Ringen, bis zu 10 Live-Drohnen, Pilot-Markern (Live vs. Startpunkt),\n    30-Min.-Last-Seen, GPS-Null-Schutz (0.0, 0.0), Spoofing- und ADS-B-Heli-Hinweis\n  - Einklappbare Live-Tabelle (zusatzinfo.py)\n  - Einklappbares Vorfall-#X-Archiv aus drohnen_vorfaelle (lagezentrum.db) mit\n    Karten-Replay (Play/Pause/Slider), Export KML & JSON (inkl. SHA-256-Pruefung)\n    sowie gezieltem Einzelloeschen nach Bestaetigung\n\nNur Python-Standardbibliothek, alles in try/except, wirft nie nach aussen.\nKeine externen CDNs, keine Geheimnisse, Lage-Seite (/) bleibt unberuehrt.\n"""\nfrom __future__ import annotations\n\nimport datetime\nimport hashlib\nimport hmac\nimport html as _html\nimport json\nimport math\nimport os\nimport sqlite3\nimport subprocess\nimport sys\nimport time\nfrom xml.sax.saxutils import escape as _xml_escape\nfrom zoneinfo import ZoneInfo\n\nVERSION = "alfa-stufe3"\nHOME_LAT = 49.557802\nHOME_LON = 11.155023\nHOME_ALT_M = 431.8\nZOOM_MIN = 13\nZOOM_MAX = 18\nMAX_LIVE_DRONES = 10\nLAST_SEEN_MAX_S = 1800\nBERLIN_TZ = ZoneInfo("Europe/Berlin")\n\n\ndef _safe_float(v):\n    try:\n        if v is None or isinstance(v, bool):\n            return None\n        f = float(v)\n        return f if math.isfinite(f) else None\n    except Exception:\n        return None\n\n\ndef _safe_int(v):\n    try:\n        if v is None or isinstance(v, bool):\n            return None\n        return int(v)\n    except Exception:\n        return None\n\n\ndef _valid_coord(lat, lon) -> bool:\n    """GPS-Null-Schutz: (0.0, 0.0) und ungueltige Werte strikt verwerfen."""\n    la = _safe_float(lat)\n    lo = _safe_float(lon)\n    if la is None or lo is None:\n        return False\n    if abs(la) < 1e-6 and abs(lo) < 1e-6:\n        return False\n    if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):\n        return False\n    return True\n\n\ndef format_berlin_ts(ts_str: str) -> str:\n    """Formatiert ISO-UTC- oder lokale Zeitstempel sauber nach Europe/Berlin."""\n    try:\n        s = (ts_str or "").strip()\n        if not s:\n            return "–"\n        if s.endswith("Z"):\n            dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00")\n        else:\n            dt = datetime.datetime.fromisoformat(s)\n            if dt.tzinfo is None:\n                dt = dt.replace(tzinfo=datetime.timezone.utc)\n        loc = dt.astimezone(BERLIN_TZ)\n        tz_lbl = loc.tzname() or "MEZ"\n        return loc.strftime("%d.%m.%Y %H:%M:%S ") + tz_lbl\n    except Exception:\n        return str(ts_str or "–")[:32]\n\n\ndef compute_incident_sha256(row: dict) -> str:\n    """Exakt gleiche kanonische SHA-256-Berechnung wie in alfa_drohnen.save_incident_to_db."""\n    try:\n        payload = {\n            "ts_start": row.get("ts_start") or "",\n            "ts_end": row.get("ts_end") or "",\n            "pi_lat": row.get("pi_lat"),\n            "pi_lon": row.get("pi_lon"),\n            "typ": row.get("typ") or "",\n            "modell": row.get("modell") or "",\n            "serial": row.get("serial") or "",\n            "operator_id": row.get("operator_id") or "",\n            "pilot_lat": row.get("pilot_lat"),\n            "pilot_lon": row.get("pilot_lon"),\n            "pilot_loc_type": row.get("pilot_loc_type") or "",\n            "min_dist_m": row.get("min_dist_m"),\n            "max_alt_m": row.get("max_alt_m"),\n            "adsb_heli_conflict": int(bool(row.get("adsb_heli_conflict"))),\n            "track_json": row.get("track_json") if row.get("track_json") is not None else "[]",\n            "max_rssi": row.get("max_rssi"),\n        }\n        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")\n        return hashlib.sha256(canonical).hexdigest()\n    except Exception:\n        return ""\n\n\ndef verify_incident_hash(row: dict) -> bool:\n    """Prueft, ob sha256_hash eines DB-Datensatzes exakt zu den Rohdaten passt."""\n    try:\n        stored = str(row.get("sha256_hash") or "").strip().lower()\n        if len(stored) != 64:\n            return False\n        calc = compute_incident_sha256(row).lower()\n        return bool(calc) and hmac.compare_digest(stored, calc)\n    except Exception:\n        return False\n\n\ndef _parse_track(track_json: str) -> list:\n    """Parst track_json sicher und filtert ungueltige/Null-GPS-Punkte fuer die Karte."""\n    out = []\n    try:\n        raw = json.loads(track_json or "[]")\n        if not isinstance(raw, list):\n            return []\n        for idx, pt in enumerate(raw[:2000]):\n            if not isinstance(pt, dict):\n                continue\n            la = _safe_float(pt.get("lat"))\n            lo = _safe_float(pt.get("lon"))\n            has_gps = _valid_coord(la, lo)\n            out.append({\n                "idx": idx,\n                "ts": str(pt.get("ts") or ""),\n                "ts_berlin": format_berlin_ts(str(pt.get("ts") or "")),\n                "lat": la if has_gps else None,\n                "lon": lo if has_gps else None,\n                "alt": _safe_float(pt.get("alt") if pt.get("alt") is not None else pt.get("height_agl")),\n                "dist_m": _safe_float(pt.get("dist_m")),\n                "rssi": _safe_int(pt.get("rssi") if pt.get("rssi") is not None else pt.get("rssi_dbm")),\n                "speed_kmh": _safe_float(pt.get("speed_kmh")),\n            })\n    except Exception:\n        return []\n    return out\n\n\ndef _enrich_incident(row: dict, include_track: bool = False) -> dict:\n    """Bereitet einen DB-Vorfall konsistent fuer UI, API und Export auf."""\n    try:\n        d = dict(row)\n        d["vorfall_nr"] = int(d.get("vorfall_nr") or 0)\n        d["adsb_heli_conflict"] = int(bool(d.get("adsb_heli_conflict")))\n        d["ts_start_berlin"] = format_berlin_ts(d.get("ts_start", ""))\n        d["ts_end_berlin"] = format_berlin_ts(d.get("ts_end", ""))\n        sha = str(d.get("sha256_hash") or "")\n        d["sha256_short"] = (sha[:12] + "…" + sha[-6:]) if len(sha) >= 20 else sha\n        d["hash_valid"] = verify_incident_hash(d)\n        # Pilot-Koordinaten GPS-Null-Schutz\n        if not _valid_coord(d.get("pilot_lat"), d.get("pilot_lon")):\n            d["pilot_lat"] = None\n            d["pilot_lon"] = None\n        if not _valid_coord(d.get("pi_lat"), d.get("pi_lon")):\n            d["pi_lat"] = HOME_LAT\n            d["pi_lon"] = HOME_LON\n        track = _parse_track(d.get("track_json") or "[]")\n        d["waypoints_count"] = len(track)\n        d["gps_points_count"] = sum(1 for p in track if p["lat"] is not None and p["lon"] is not None)\n        if include_track:\n            d["track"] = track\n        else:\n            d.pop("track_json", None)\n        return d\n    except Exception:\n        return {"vorfall_nr": 0, "hash_valid": False}\n\n\ndef list_incidents(db_path: str, limit: int = 100) -> list:\n    """Listet gespeicherte Drohnen-Vorfaelle aus lagezentrum.db (neueste zuerst)."""\n    try:\n        if not db_path or not os.path.isfile(db_path):\n            return []\n        lim = max(1, min(500, int(limit)))\n        con = sqlite3.connect("file:" + db_path + "?mode=ro", uri=True, timeout=4.0)\n        try:\n            con.row_factory = sqlite3.Row\n            cur = con.execute(\n                "SELECT vorfall_nr, ts_start, ts_end, pi_lat, pi_lon, typ, modell, serial, "\n                "operator_id, pilot_lat, pilot_lon, pilot_loc_type, min_dist_m, max_alt_m, "\n                "adsb_heli_conflict, track_json, max_rssi, sha256_hash "\n                "FROM drohnen_vorfaelle ORDER BY vorfall_nr DESC LIMIT ?",\n                (lim,),\n            )\n            return [_enrich_incident(dict(r), include_track=False) for r in cur.fetchall()]\n        finally:\n            con.close()\n    except Exception:\n        return []\n\n\ndef get_incident(db_path: str, vorfall_nr: int) -> dict | None:\n    """Laedt einen einzelnen Vorfall inkl. kompletter Flugspur fuer Replay/Export."""\n    try:\n        if not db_path or not os.path.isfile(db_path):\n            return None\n        nr = int(vorfall_nr)\n        if nr <= 0:\n            return None\n        con = sqlite3.connect("file:" + db_path + "?mode=ro", uri=True, timeout=4.0)\n        try:\n            con.row_factory = sqlite3.Row\n            cur = con.execute(\n                "SELECT vorfall_nr, ts_start, ts_end, pi_lat, pi_lon, typ, modell, serial, "\n                "operator_id, pilot_lat, pilot_lon, pilot_loc_type, min_dist_m, max_alt_m, "\n                "adsb_heli_conflict, track_json, max_rssi, sha256_hash "\n                "FROM drohnen_vorfaelle WHERE vorfall_nr = ?",\n                (nr,),\n            )\n            row = cur.fetchone()\n            if not row:\n                return None\n            return _enrich_incident(dict(row), include_track=True)\n        finally:\n            con.close()\n    except Exception:\n        return None\n\n\ndef delete_incident(db_path: str, vorfall_nr: int) -> tuple:\n    """Loescht gezielt genau EINEN Vorfall nach ausdruecklicher Benutzer-Bestaetigung."""\n    try:\n        if not db_path or not os.path.isfile(db_path):\n            return False, "Datenbank nicht gefunden"\n        nr = int(vorfall_nr)\n        if nr <= 0:\n            return False, "Ungueltige Vorfall-Nummer"\n        con = sqlite3.connect(db_path, timeout=5.0)\n        try:\n            con.execute("PRAGMA journal_mode=WAL")\n            cur = con.execute("DELETE FROM drohnen_vorfaelle WHERE vorfall_nr = ?", (nr,))\n            con.commit()\n            if cur.rowcount == 1:\n                return True, f"Vorfall #{nr} geloescht"\n            return False, f"Vorfall #{nr} nicht gefunden"\n        finally:\n            con.close()\n    except Exception as exc:\n        return False, f"Fehler beim Loeschen: {type(exc).__name__}"\n\n\ndef export_incident_kml(incident: dict) -> str:\n    """Erzeugt eine valide Google-Earth-KML-2.2-Datei inkl. Flugspur, Pilot & SHA-256."""\n    try:\n        nr = int(incident.get("vorfall_nr") or 0)\n        modell = str(incident.get("modell") or incident.get("typ") or "Drohne")\n        title = f"Vorfall #{nr} - {modell}"\n        sha = str(incident.get("sha256_hash") or "")\n        hash_ok = "GUELTIG" if incident.get("hash_valid") else "ABWEICHUNG"\n        desc_lines = [\n            f"Vorfall #{nr} ({modell})",\n            f"Zeitraum (Europe/Berlin): {incident.get(\'ts_start_berlin\', \'–\')} bis {incident.get(\'ts_end_berlin\', \'–\')}",\n            f"Typ: {incident.get(\'typ\') or \'–\'} | Operator-ID: {incident.get(\'operator_id\') or \'–\'}",\n            f"Min. Distanz: {incident.get(\'min_dist_m\') if incident.get(\'min_dist_m\') is not None else \'–\'} m | Max. Hoehe: {incident.get(\'max_alt_m\') if incident.get(\'max_alt_m\') is not None else \'–\'} m",\n            f"Max. RSSI: {incident.get(\'max_rssi\') if incident.get(\'max_rssi\') is not None else \'–\'} dBm | ADS-B Heli-Konflikt: {\'JA\' if incident.get(\'adsb_heli_conflict\') else \'nein\'}",\n            f"SHA-256: {sha} ({hash_ok})",\n        ]\n        desc_xml = _xml_escape("\\n".join(desc_lines))\n\n        pi_lat = _safe_float(incident.get("pi_lat")) or HOME_LAT\n        pi_lon = _safe_float(incident.get("pi_lon")) or HOME_LON\n\n        parts = [\n            \'<?xml version="1.0" encoding="UTF-8"?>\',\n            \'<kml xmlns="http://www.opengis.net/kml/2.2">\',\n            "  <Document>",\n            f"    <name>{_xml_escape(title)}</name>",\n            f"    <description>{desc_xml}</description>",\n            \'    <Style id="trackStyle"><LineStyle><color>ff2288ff</color><width>3</width></LineStyle></Style>\',\n            \'    <Style id="pilotStyle"><IconStyle><color>ff00d4ff</color><scale>1.1</scale></IconStyle></Style>\',\n            \'    <Style id="piStyle"><IconStyle><color>ff22c55e</color><scale>1.0</scale></IconStyle></Style>\',\n            "    <Placemark>",\n            "      <name>Pi-Anker (Kalchreuth)</name>",\n            "      <styleUrl>#piStyle</styleUrl>",\n            f"      <Point><coordinates>{pi_lon:.6f},{pi_lat:.6f},{HOME_ALT_M:.1f}</coordinates></Point>",\n            "    </Placemark>",\n        ]\n\n        if _valid_coord(incident.get("pilot_lat"), incident.get("pilot_lon")):\n            p_lat = float(incident["pilot_lat"])\n            p_lon = float(incident["pilot_lon"])\n            p_lbl = str(incident.get("pilot_loc_type") or "Pilot")\n            parts.extend([\n                "    <Placemark>",\n                f"      <name>{_xml_escape(\'Pilot (\' + p_lbl + \')\')}</name>",\n                "      <styleUrl>#pilotStyle</styleUrl>",\n                f"      <Point><coordinates>{p_lon:.6f},{p_lat:.6f},0</coordinates></Point>",\n                "    </Placemark>",\n            ])\n\n        track = incident.get("track") or []\n        gps_pts = [p for p in track if _valid_coord(p.get("lat"), p.get("lon"))]\n        if gps_pts:\n            coord_lines = []\n            for p in gps_pts:\n                alt = _safe_float(p.get("alt"))\n                alt_val = alt if alt is not None else 0.0\n                coord_lines.append(f"{float(p[\'lon\']):.6f},{float(p[\'lat\']):.6f},{alt_val:.1f}")\n            parts.extend([\n                "    <Placemark>",\n                f"      <name>{_xml_escape(f\'Flugspur Vorfall #{nr}\')}</name>",\n                "      <styleUrl>#trackStyle</styleUrl>",\n                "      <LineString>",\n                "        <tessellate>1</tessellate>",\n                "        <altitudeMode>relativeToGround</altitudeMode>",\n                f"        <coordinates>{\' \'.join(coord_lines)}</coordinates>",\n                "      </LineString>",\n                "    </Placemark>",\n            ])\n            parts.append("    <Folder><name>Wegpunkte</name>")\n            for i, p in enumerate(gps_pts, 1):\n                alt = _safe_float(p.get("alt"))\n                alt_val = alt if alt is not None else 0.0\n                ts_when = str(p.get("ts") or "")\n                pt_desc = f"Zeit: {p.get(\'ts_berlin\', \'–\')} | Distanz: {p.get(\'dist_m\', \'–\')} m | Hoehe: {p.get(\'alt\', \'–\')} m | RSSI: {p.get(\'rssi\', \'–\')} dBm"\n                parts.append("      <Placemark>")\n                parts.append(f"        <name>Punkt {i}</name>")\n                parts.append(f"        <description>{_xml_escape(pt_desc)}</description>")\n                if ts_when:\n                    parts.append(f"        <TimeStamp><when>{_xml_escape(ts_when)}</when></TimeStamp>")\n                parts.append(f"        <Point><coordinates>{float(p[\'lon\']):.6f},{float(p[\'lat\']):.6f},{alt_val:.1f}</coordinates></Point>")\n                parts.append("      </Placemark>")\n            parts.append("    </Folder>")\n\n        parts.extend(["  </Document>", "</kml>"])\n        return "\\n".join(parts) + "\\n"\n    except Exception:\n        return \'<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>Export-Fehler</name></Document></kml>\\n\'\n\n\ndef export_incident_json(incident: dict) -> str:\n    """Erzeugt den vollstaendigen JSON-Export inkl. sha256_hash und hash_valid."""\n    try:\n        now_berlin = datetime.datetime.now(BERLIN_TZ).strftime("%d.%m.%Y %H:%M:%S %Z")\n        out = dict(incident)\n        out.pop("track_json", None)\n        out["exported_at_berlin"] = now_berlin\n        out["export_version"] = VERSION\n        return json.dumps(out, ensure_ascii=False, indent=2) + "\\n"\n    except Exception:\n        return json.dumps({"ok": False, "error": "export_failed"}) + "\\n"\n\n\ndef get_tiles_status(app_dir: str) -> dict:\n    """Liefert den aktuellen Offline-Kachel-Status ohne Netzwerkzugriff."""\n    try:\n        import drohnen_tiles_fetch as _dtf\n        return _dtf.tile_inventory(app_dir)\n    except Exception:\n        leaflet_local = os.path.isfile(os.path.join(app_dir or "", "static", "leaflet", "leaflet.js"))\n        return {\n            "ok": True,\n            "version": VERSION,\n            "total": 0,\n            "present": 0,\n            "missing": 0,\n            "pct": 0.0,\n            "running": False,\n            "pid": 0,\n            "leaflet_local": leaflet_local,\n            "zooms": [ZOOM_MIN, ZOOM_MAX],\n            "radius_km": 5.0,\n            "center": [HOME_LAT, HOME_LON],\n            "last_error": "",\n        }\n\n\ndef start_tiles_fetch(app_dir: str) -> dict:\n    """Startet drohnen_tiles_fetch.py gedrosselt im Hintergrund, falls nicht bereits aktiv."""\n    try:\n        st = get_tiles_status(app_dir)\n        if st.get("running"):\n            st["started"] = False\n            st["message"] = "Kachel-Download laeuft bereits im Hintergrund."\n            return st\n        script = os.path.join(app_dir, "drohnen_tiles_fetch.py")\n        if not os.path.isfile(script):\n            st["started"] = False\n            st["message"] = "drohnen_tiles_fetch.py nicht gefunden."\n            return st\n        py = sys.executable or "python3"\n        subprocess.Popen(\n            [py, script, "--app-dir", app_dir],\n            stdout=subprocess.DEVNULL,\n            stderr=subprocess.DEVNULL,\n            stdin=subprocess.DEVNULL,\n            start_new_session=True,\n            close_fds=True,\n        )\n        time.sleep(0.25)\n        st2 = get_tiles_status(app_dir)\n        st2["started"] = True\n        st2["message"] = "Offline-Kachel-Download gestartet (<= 2 Req/s, resume-faehig)."\n        return st2\n    except Exception as exc:\n        return {"ok": False, "started": False, "message": f"Start fehlgeschlagen: {type(exc).__name__}"}\n\n\n_PAGE_CSS = """\nbody{margin:0;background:#0f172a;color:#e2e8f0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.4}\n.dr-wrap{max-width:1180px;margin:0 auto;padding:8px 10px 28px;box-sizing:border-box}\n.card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:12px 14px;margin-bottom:12px;box-sizing:border-box}\n.card h2{margin:0 0 8px;font-size:1.05rem;font-weight:650;color:#f8fafc;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}\n.dr-sep{border:0;border-top:1px solid #334155;margin:9px 0}\n.dr-row{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;font-size:.9rem}\n.dr-kv{display:inline-flex;align-items:center;gap:5px}\n.dr-k{color:#94a3b8;font-size:.82rem}\n.dr-v{color:#f1f5f9;font-weight:600}\n.dr-badge{display:inline-block;padding:2px 7px;border-radius:6px;font-size:.78rem;font-weight:650;border:1px solid #475569;background:#0f172a;color:#cbd5e1}\n.dr-ok{border-color:#22c55e;color:#86efac}\n.dr-warn{border-color:#eab308;color:#fde047}\n.dr-err{border-color:#ef4444;color:#fca5a5}\n.dr-spoof{border-color:#a855f7;color:#e9d5ff}\n.dr-heli{border-color:#38bdf8;color:#7dd3fc}\n.dr-muted{color:#94a3b8;font-size:.82rem}\n#drMap{width:100%;height:430px;border-radius:8px;border:1px solid #334155;background:#0b1220;overflow:hidden;position:relative}\n@media (max-width:600px){#drMap{height:340px}}\n.leaflet-container{background:#0b1220!important;font-family:inherit}\n.leaflet-popup-content-wrapper{background:#0f172a;color:#e2e8f0;border:1px solid #334155}\n.leaflet-popup-tip{background:#0f172a}\n.dr-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-top:8px;font-size:.84rem}\n.dr-btn{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:7px;padding:5px 10px;font-size:.82rem;font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;gap:5px}\n.dr-btn:hover{border-color:#60a5fa;color:#93c5fd}\n.dr-btn.pri{background:#0369a1;border-color:#0284c7;color:#fff}\n.dr-btn.pri:hover{background:#0284c7}\n.dr-btn.dan{border-color:#b91c1c;color:#fca5a5}\n.dr-btn.dan:hover{background:#7f1d1d;color:#fff}\n.dr-btn:disabled{opacity:.5;cursor:not-allowed}\n.dr-replay{display:none;margin-top:8px;padding:8px 10px;border-radius:8px;border:1px solid #0284c7;background:#0c1e35}\n.dr-replay.on{display:block}\n.dr-replay-ctrl{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:6px}\n.dr-replay input[type=range]{flex:1 1 180px;min-width:140px;accent-color:#38bdf8}\n.dr-tbl-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}\ntable.dr-tbl{width:100%;border-collapse:collapse;font-size:.84rem;min-width:660px}\ntable.dr-tbl th,table.dr-tbl td{text-align:left;padding:6px 7px;border-bottom:1px solid #334155;vertical-align:top}\ntable.dr-tbl th{color:#94a3b8;font-weight:600;font-size:.78rem;white-space:nowrap}\n.dr-inc-item{padding:9px 0;border-bottom:1px solid #334155}\n.dr-inc-item:last-child{border-bottom:0;padding-bottom:2px}\n.dr-inc-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:6px 10px}\n.dr-inc-meta{display:flex;flex-wrap:wrap;gap:6px 12px;font-size:.82rem;color:#cbd5e1;margin:4px 0 6px}\n.dr-inc-act{display:flex;flex-wrap:wrap;gap:6px;align-items:center}\n.dr-sha{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.76rem;color:#94a3b8;word-break:break-all}\n.dr-leg{display:flex;flex-wrap:wrap;gap:8px 14px;font-size:.78rem;color:#94a3b8;margin-top:6px}\n.dr-dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px;vertical-align:middle}\n"""\n\n_PAGE_JS = r"""\n(function(){\n"use strict";\nvar INIT = window.__DR_INIT__ || {};\nvar HOME = [49.557802, 11.155023];\nvar map = null, ringsLayer = null, piMarker = null, liveLayer = null, replayLayer = null;\nvar replayState = { active: false, inc: null, pts: [], idx: 0, playing: false, timer: null, marker: null };\nvar liveTimer = null;\n\nfunction esc(s){\n  return String(s == null ? "" : s)\n    .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")\n    .replace(/"/g,"&quot;").replace(/\'/g,"&#39;");\n}\n\nfunction validCoord(lat, lon){\n  if(lat == null || lon == null) return false;\n  var la = Number(lat), lo = Number(lon);\n  if(!isFinite(la) || !isFinite(lo)) return false;\n  if(Math.abs(la) < 1e-6 && Math.abs(lo) < 1e-6) return false;\n  return la >= -90 && la <= 90 && lo >= -180 && lo <= 180;\n}\n\nfunction fmtNum(v, unit, dec){\n  if(v == null || !isFinite(Number(v))) return "–";\n  var n = Number(v);\n  var s = (typeof dec === "number") ? n.toFixed(dec) : String(Math.round(n));\n  return unit ? (s + " " + unit) : s;\n}\n\nfunction fmtBerlinNow(iso){\n  if(!iso) return "–";\n  try{\n    var d = new Date(iso);\n    if(isNaN(d.getTime())) return String(iso).slice(0,19);\n    return d.toLocaleTimeString("de-DE", {timeZone:"Europe/Berlin", hour:"2-digit", minute:"2-digit", second:"2-digit"}) + " MEZ/MESZ";\n  }catch(e){ return String(iso).slice(0,19); }\n}\n\nfunction stageBadge(stage){\n  var s = String(stage || "OUI").toUpperCase();\n  if(s.indexOf("RID") >= 0 || s.indexOf("REMOTE") >= 0) return \'<span class="dr-badge dr-err">\' + esc(s) + \'</span>\';\n  if(s.indexOf("DJI") >= 0) return \'<span class="dr-badge dr-warn">\' + esc(s) + \'</span>\';\n  return \'<span class="dr-badge">\' + esc(s) + \'</span>\';\n}\n\nfunction droneColor(d){\n  if(d.spoofing) return "#a855f7";\n  if(d.frozen) return "#94a3b8";\n  var s = String(d.stage || "").toUpperCase();\n  if(s.indexOf("RID") >= 0) return "#ef4444";\n  if(s.indexOf("DJI") >= 0) return "#f59e0b";\n  return "#38bdf8";\n}\n\nfunction initOfflineFallbackCanvas(container){\n  container.innerHTML = \'<div style="padding:18px;color:#cbd5e1;font-size:.88rem">Lokales Leaflet nicht gefunden (/static/leaflet/leaflet.js). Radar-Fallback aktiv – Live-Tabelle &amp; Vorfall-Archiv bleiben voll nutzbar.</div>\';\n}\n\nfunction initMap(){\n  var el = document.getElementById("drMap");\n  if(!el) return;\n  if(typeof L === "undefined"){\n    initOfflineFallbackCanvas(el);\n    return;\n  }\n  map = L.map("drMap", {\n    center: HOME,\n    zoom: 15,\n    minZoom: 13,\n    maxZoom: 18,\n    zoomControl: true,\n    attributionControl: true\n  });\n\n  // Lokales Offline-Radar-Raster als Hintergrund-Layer (funktioniert 100 % ohne Kacheln)\n  var GridBg = L.GridLayer.extend({\n    createTile: function(coords){\n      var c = document.createElement("canvas");\n      var sz = this.getTileSize();\n      c.width = sz.x; c.height = sz.y;\n      var ctx = c.getContext("2d");\n      ctx.fillStyle = "#0b1220";\n      ctx.fillRect(0, 0, sz.x, sz.y);\n      ctx.strokeStyle = "rgba(51,65,85,0.45)";\n      ctx.lineWidth = 1;\n      ctx.strokeRect(0.5, 0.5, sz.x - 1, sz.y - 1);\n      ctx.strokeStyle = "rgba(51,65,85,0.22)";\n      ctx.beginPath();\n      ctx.moveTo(sz.x/2, 0); ctx.lineTo(sz.x/2, sz.y);\n      ctx.moveTo(0, sz.y/2); ctx.lineTo(sz.x, sz.y/2);\n      ctx.stroke();\n      ctx.fillStyle = "rgba(148,163,184,0.35)";\n      ctx.font = "10px monospace";\n      ctx.fillText("Z" + coords.z + " " + coords.x + "/" + coords.y, 6, 14);\n      return c;\n    }\n  });\n  new GridBg({zIndex: 1}).addTo(map);\n\n  // Lokale Offline-OSM-Kacheln (transparente Fehler-Kachel, damit Raster sichtbar bleibt)\n  var blankPng = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";\n  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {\n    minZoom: 13,\n    maxZoom: 18,\n    maxNativeZoom: 18,\n    errorTileUrl: blankPng,\n    attribution: "Offline-Kacheln (OSM lokal)",\n    zIndex: 2\n  }).addTo(map);\n\n  ringsLayer = L.layerGroup().addTo(map);\n  liveLayer = L.layerGroup().addTo(map);\n  replayLayer = L.layerGroup().addTo(map);\n\n  drawPiAnchor(HOME[0], HOME[1], "fest");\n}\n\nfunction drawPiAnchor(lat, lon, src){\n  if(!map || !ringsLayer) return;\n  if(!validCoord(lat, lon)){ lat = HOME[0]; lon = HOME[1]; }\n  ringsLayer.clearLayers();\n  var rings = [\n    {r: 50, color: "#ef4444", label: "50 m"},\n    {r: 150, color: "#f59e0b", label: "150 m"},\n    {r: 500, color: "#38bdf8", label: "500 m"}\n  ];\n  for(var i=0;i<rings.length;i++){\n    L.circle([lat, lon], {\n      radius: rings[i].r,\n      color: rings[i].color,\n      weight: 1.5,\n      dashArray: "5 5",\n      fill: false,\n      interactive: false\n    }).addTo(ringsLayer);\n  }\n  piMarker = L.circleMarker([lat, lon], {\n    radius: 6, color: "#22c55e", fillColor: "#22c55e", fillOpacity: 0.9, weight: 2\n  }).bindPopup("<b>Pi-Anker (Kalchreuth)</b><br>Quelle: " + esc(src || "fest") + "<br>" + Number(lat).toFixed(5) + ", " + Number(lon).toFixed(5)).addTo(ringsLayer);\n}\n\nfunction renderStatus(live){\n  var sc = (live && live.scanner) || {};\n  var dr = (live && live.drohnen) || {};\n  var st = String(sc.state || "offline");\n  var stEl = document.getElementById("drStateBadge");\n  if(stEl){\n    var cls = "dr-badge " + (st === "running" || st === "active" ? "dr-ok" : (st === "recovering" ? "dr-warn" : "dr-err"));\n    stEl.className = cls;\n    stEl.textContent = (st === "running" || st === "active") ? "Sensor aktiv" : ("Sensor: " + st);\n  }\n  var setTxt = function(id, val){ var e = document.getElementById(id); if(e) e.textContent = val; };\n  setTxt("drIface", sc.iface || "alfa_mon");\n  setTxt("drChan", sc.current_channel != null ? ("K" + sc.current_channel) : "–");\n  setTxt("drBpf", sc.bpf_active ? "aktiv" : "aus");\n  setTxt("drRam", sc.rss_mb != null ? (Number(sc.rss_mb).toFixed(1) + " MB") : "–");\n  var pi = dr.pi_gps || {};\n  var piSrc = pi.source || "fest";\n  setTxt("drPiGps", piSrc + " (" + (validCoord(pi.lat, pi.lon) ? Number(pi.lat).toFixed(4) + ", " + Number(pi.lon).toFixed(4) : "49.5578, 11.1550") + ")");\n  setTxt("drActiveCnt", String(dr.active_count != null ? dr.active_count : 0));\n  setTxt("drFrozenCnt", String(dr.frozen_count != null ? dr.frozen_count : 0));\n  setTxt("drUpdated", fmtBerlinNow(sc.ts));\n\n  var faultBox = document.getElementById("drFaultBox");\n  if(faultBox){\n    if(st !== "running" && st !== "active"){\n      faultBox.style.display = "block";\n      faultBox.textContent = "Technikhinweis: ALFA-Monitor (" + (sc.iface || "alfa_mon") + ") meldet Status \\"" + st + "\\". Hinweis erscheint nur auf /drohnen und /funk, nicht auf der Lage-Seite.";\n    }else{\n      faultBox.style.display = "none";\n    }\n  }\n  if(validCoord(pi.lat, pi.lon)){\n    drawPiAnchor(pi.lat, pi.lon, piSrc);\n  }\n}\n\nfunction renderLiveDrones(live){\n  var dr = (live && live.drohnen) || {};\n  var list = Array.isArray(dr.active) ? dr.active.slice(0, 10) : [];\n  var tbody = document.getElementById("drLiveBody");\n  if(tbody){\n    if(list.length === 0){\n      tbody.innerHTML = \'<tr><td colspan="7" class="dr-muted">Aktuell keine Drohnen im Empfangsbereich.</td></tr>\';\n    }else{\n      var rows = [];\n      for(var i=0;i<list.length;i++){\n        var d = list[i];\n        var flags = [];\n        if(d.spoofing) flags.push(\'<span class="dr-badge dr-spoof">[SPOOFING-VERDACHT]</span>\');\n        if(d.adsb_heli_conflict) flags.push(\'<span class="dr-badge dr-heli">ADS-B Heli</span>\');\n        if(d.frozen){\n          var rem = Math.max(0, Math.round((1800 - Number(d.age_s || 0)) / 60));\n          flags.push(\'<span class="dr-badge">Last-Seen (noch \' + rem + \' Min.)</span>\');\n        }\n        if(!flags.length) flags.push(\'<span class="dr-badge dr-ok">Live</span>\');\n\n        var pInfo = "–";\n        if(validCoord(d.pilot_lat, d.pilot_lon)){\n          var pType = String(d.pilot_loc_type || "").toLowerCase();\n          var pLbl = (pType.indexOf("takeoff") >= 0 || pType.indexOf("start") >= 0) ? "Startpunkt" : "Live-Fernst.";\n          pInfo = pLbl + "<br><span class=\\"dr-muted\\">" + Number(d.pilot_lat).toFixed(4) + ", " + Number(d.pilot_lon).toFixed(4) + "</span>";\n        }\n        var rssiBand = fmtNum(d.rssi_dbm, "dBm") + (d.dualband_label ? (\'<br><span class="dr-muted">\' + esc(d.dualband_label) + \'</span>\') : "");\n        var title = esc(d.modell || d.typ || d.drone_id || "Drohne");\n        var sub = d.operator_id ? (\'<div class="dr-muted">Op: \' + esc(d.operator_id) + \'</div>\') : (d.mac ? (\'<div class="dr-muted">\' + esc(d.mac) + \'</div>\') : "");\n        rows.push(\n          "<tr>" +\n          "<td><b>" + title + "</b>" + sub + "</td>" +\n          "<td>" + stageBadge(d.stage) + "</td>" +\n          "<td>" + fmtNum(d.dist_m, "m") + "</td>" +\n          "<td>" + fmtNum(d.height_agl, "m") + "</td>" +\n          "<td>" + rssiBand + "</td>" +\n          "<td>" + pInfo + "</td>" +\n          "<td>" + flags.join(" ") + "</td>" +\n          "</tr>"\n        );\n      }\n      tbody.innerHTML = rows.join("");\n    }\n  }\n\n  if(!map || !liveLayer || replayState.active) return;\n  liveLayer.clearLayers();\n  for(var j=0;j<list.length;j++){\n    var item = list[j];\n    if(validCoord(item.lat, item.lon)){\n      var col = droneColor(item);\n      var isOld = Boolean(item.frozen) || Number(item.age_s || 0) > 60;\n      var remMin = Math.max(0, Math.round((1800 - Number(item.age_s || 0)) / 60));\n      var pop = "<b>" + esc(item.modell || item.typ || "Drohne") + "</b>" +\n        (item.spoofing ? "<br><b style=\'color:#e9d5ff\'>[SPOOFING-VERDACHT]</b> " + esc(item.spoofing_reason || "") : "") +\n        (item.adsb_heli_conflict ? "<br><b style=\'color:#7dd3fc\'>ADS-B Hubschrauber-Konflikt</b>" : "") +\n        "<br>Stufe: " + esc(item.stage || "–") +\n        "<br>Distanz: " + fmtNum(item.dist_m, "m") + " · Hoehe: " + fmtNum(item.height_agl, "m") +\n        "<br>RSSI: " + fmtNum(item.rssi_dbm, "dBm") +\n        (isOld ? ("<br>Last-Seen (noch ca. " + remMin + " Min.)") : "");\n      L.circleMarker([Number(item.lat), Number(item.lon)], {\n        radius: isOld ? 7 : 9,\n        color: col,\n        fillColor: col,\n        fillOpacity: isOld ? 0.35 : 0.85,\n        weight: 2,\n        dashArray: isOld ? "4 4" : null\n      }).bindPopup(pop).addTo(liveLayer);\n    }\n    if(validCoord(item.pilot_lat, item.pilot_lon)){\n      var ptType = String(item.pilot_loc_type || "").toLowerCase();\n      var isStart = (ptType.indexOf("takeoff") >= 0 || ptType.indexOf("start") >= 0);\n      var pCol = isStart ? "#94a3b8" : "#06b6d4";\n      var pName = isStart ? "Startpunkt" : "Live-Fernsteuerung";\n      L.circleMarker([Number(item.pilot_lat), Number(item.pilot_lon)], {\n        radius: 6, color: pCol, fillColor: pCol, fillOpacity: 0.75, weight: 2\n      }).bindPopup("<b>Pilot (" + pName + ")</b><br>Zu: " + esc(item.modell || item.drone_id || "Drohne")).addTo(liveLayer);\n      if(validCoord(item.lat, item.lon)){\n        L.polyline([[Number(item.pilot_lat), Number(item.pilot_lon)], [Number(item.lat), Number(item.lon)]], {\n          color: pCol, weight: 1.5, dashArray: "4 6", opacity: 0.75\n        }).addTo(liveLayer);\n      }\n    }\n  }\n}\n\nfunction renderTilesStatus(st){\n  var el = document.getElementById("drTilesText");\n  var btn = document.getElementById("drTilesBtn");\n  if(!st || !el) return;\n  var txt = "Offline-Kacheln (5 km, Zoom 13–18): " + (st.present || 0) + " / " + (st.total || 0) + " lokal (" + (st.pct || 0) + " %)";\n  if(st.running) txt += " · Download aktiv (<= 2 Req/s)…";\n  else if(st.finished) txt += " · Vollstaendig offline";\n  if(st.last_error) txt += " · Hinweis: " + st.last_error;\n  el.textContent = txt;\n  if(btn){\n    btn.disabled = Boolean(st.running || st.finished);\n    btn.textContent = st.running ? "Laedt im Hintergrund…" : (st.finished ? "Kacheln vollstaendig" : "Offline-Kacheln laden");\n  }\n}\n\nfunction renderIncidents(list){\n  var box = document.getElementById("drArchivList");\n  var cnt = document.getElementById("drArchivCnt");\n  if(cnt) cnt.textContent = String((list && list.length) || 0);\n  if(!box) return;\n  if(!list || !list.length){\n    box.innerHTML = \'<div class="dr-muted">Noch keine gespeicherten Vorfaelle in lagezentrum.db.</div>\';\n    return;\n  }\n  var html = [];\n  for(var i=0;i<list.length;i++){\n    var inc = list[i];\n    var nr = Number(inc.vorfall_nr || 0);\n    var hashBadge = inc.hash_valid\n      ? \'<span class="dr-badge dr-ok" title="SHA-256 verifiziert">SHA-256 ✓</span>\'\n      : \'<span class="dr-badge dr-err" title="SHA-256 weicht ab">SHA-256 ✗</span>\';\n    var heli = inc.adsb_heli_conflict ? \' <span class="dr-badge dr-heli">ADS-B Heli-Konflikt</span>\' : \'\';\n    html.push(\n      \'<div class="dr-inc-item" data-vorfall="\' + nr + \'">\' +\n        \'<div class="dr-inc-head">\' +\n          \'<div><b>Vorfall #\' + nr + \'</b> · \' + esc(inc.modell || inc.typ || "Drohne") + heli + \'</div>\' +\n          \'<div>\' + hashBadge + \'</div>\' +\n        \'</div>\' +\n        \'<div class="dr-inc-meta">\' +\n          \'<span>Zeit: <b>\' + esc(inc.ts_start_berlin || "–") + \'</b> bis <b>\' + esc(inc.ts_end_berlin || "–") + \'</b></span>\' +\n          \'<span>Typ: \' + esc(inc.typ || "–") + \'</span>\' +\n          \'<span>Operator: \' + esc(inc.operator_id || "–") + \'</span>\' +\n          \'<span>Min. Distanz: \' + fmtNum(inc.min_dist_m, "m") + \'</span>\' +\n          \'<span>Max. Hoehe: \' + fmtNum(inc.max_alt_m, "m") + \'</span>\' +\n          \'<span>Punkte: \' + (inc.waypoints_count || 0) + \'</span>\' +\n        \'</div>\' +\n        \'<details style="margin:2px 0 6px"><summary class="dr-muted" style="cursor:pointer">Pruefsumme: \' + esc(inc.sha256_short || "–") + \'</summary>\' +\n          \'<div class="dr-sha">\' + esc(inc.sha256_hash || "") + \'</div>\' +\n        \'</details>\' +\n        \'<div class="dr-inc-act">\' +\n          \'<button type="button" class="dr-btn pri" data-act="replay" data-nr="\' + nr + \'">▶ Replay</button>\' +\n          \'<a class="dr-btn" href="/api/drohnen/vorfall/\' + nr + \'/export?fmt=kml">Export KML</a>\' +\n          \'<a class="dr-btn" href="/api/drohnen/vorfall/\' + nr + \'/export?fmt=json">Export JSON</a>\' +\n          \'<button type="button" class="dr-btn dan" data-act="delete" data-nr="\' + nr + \'">Vorfall loeschen</button>\' +\n        \'</div>\' +\n      \'</div>\'\n    );\n  }\n  box.innerHTML = html.join("");\n}\n\nfunction stopReplayTimer(){\n  if(replayState.timer){ clearInterval(replayState.timer); replayState.timer = null; }\n  replayState.playing = false;\n  var pBtn = document.getElementById("drRpPlay");\n  if(pBtn) pBtn.textContent = "▶ Play";\n}\n\nfunction updateReplayPoint(idx){\n  var pts = replayState.pts;\n  if(!pts.length) return;\n  idx = Math.max(0, Math.min(pts.length - 1, idx));\n  replayState.idx = idx;\n  var p = pts[idx];\n  var sl = document.getElementById("drRpSlider");\n  if(sl) sl.value = String(idx);\n  var info = document.getElementById("drRpInfo");\n  if(info){\n    info.textContent = "Punkt " + (idx + 1) + "/" + pts.length + " · " + (p.ts_berlin || "–") +\n      " · Distanz: " + fmtNum(p.dist_m, "m") + " · Hoehe: " + fmtNum(p.alt, "m") + " · RSSI: " + fmtNum(p.rssi, "dBm");\n  }\n  if(map && replayState.marker && validCoord(p.lat, p.lon)){\n    replayState.marker.setLatLng([Number(p.lat), Number(p.lon)]);\n  }\n}\n\nfunction exitReplay(){\n  stopReplayTimer();\n  replayState.active = false;\n  replayState.inc = null;\n  replayState.pts = [];\n  replayState.marker = null;\n  if(replayLayer) replayLayer.clearLayers();\n  var bar = document.getElementById("drReplayBar");\n  if(bar) bar.className = "dr-replay";\n  fetchLive();\n}\n\nfunction startReplay(nr){\n  fetch("/api/drohnen/vorfall/" + encodeURIComponent(nr))\n    .then(function(r){ return r.json(); })\n    .then(function(res){\n      if(!res || !res.ok || !res.vorfall) return;\n      var inc = res.vorfall;\n      var pts = (inc.track || []).filter(function(p){ return validCoord(p.lat, p.lon); });\n      stopReplayTimer();\n      replayState.active = true;\n      replayState.inc = inc;\n      replayState.pts = pts;\n      replayState.idx = 0;\n\n      if(liveLayer) liveLayer.clearLayers();\n      if(replayLayer) replayLayer.clearLayers();\n\n      var titleEl = document.getElementById("drRpTitle");\n      if(titleEl) titleEl.textContent = "Replay: Vorfall #" + inc.vorfall_nr + " · " + (inc.modell || inc.typ || "Drohne");\n      var bar = document.getElementById("drReplayBar");\n      if(bar) bar.className = "dr-replay on";\n\n      var sl = document.getElementById("drRpSlider");\n      if(sl){\n        sl.min = "0";\n        sl.max = String(Math.max(0, pts.length - 1));\n        sl.value = "0";\n        sl.disabled = pts.length <= 1;\n      }\n\n      if(map && replayLayer){\n        var coords = [];\n        for(var i=0;i<pts.length;i++) coords.push([Number(pts[i].lat), Number(pts[i].lon)]);\n        if(coords.length >= 2){\n          L.polyline(coords, {color: "#38bdf8", weight: 3, opacity: 0.9}).addTo(replayLayer);\n        }\n        if(coords.length >= 1){\n          replayState.marker = L.circleMarker(coords[0], {\n            radius: 9, color: "#ef4444", fillColor: "#f97316", fillOpacity: 0.95, weight: 2\n          }).addTo(replayLayer);\n          map.fitBounds(L.latLngBounds(coords).pad(0.2), {maxZoom: 17});\n        }\n        if(validCoord(inc.pilot_lat, inc.pilot_lon)){\n          L.circleMarker([Number(inc.pilot_lat), Number(inc.pilot_lon)], {\n            radius: 6, color: "#06b6d4", fillColor: "#06b6d4", fillOpacity: 0.85, weight: 2\n          }).bindPopup("<b>Pilot (" + esc(inc.pilot_loc_type || "Pilot") + ")</b>").addTo(replayLayer);\n        }\n      }\n      if(pts.length){\n        updateReplayPoint(0);\n      }else{\n        var info = document.getElementById("drRpInfo");\n        if(info) info.textContent = "Keine GPS-Wegpunkte in diesem Vorfall gespeichert (nur Funk-/RSSI-Nachweis).";\n      }\n      var mc = document.getElementById("drMapCard");\n      if(mc && mc.scrollIntoView) mc.scrollIntoView({behavior:"smooth", block:"start"});\n    })\n    .catch(function(){});\n}\n\nfunction deleteVorfall(nr){\n  if(!window.confirm("Vorfall #" + nr + " wirklich unwiderruflich loeschen?")) return;\n  fetch("/api/drohnen/vorfall/" + encodeURIComponent(nr) + "/delete", {\n    method: "POST",\n    headers: {"X-Drohnen-Action": "delete"}\n  })\n    .then(function(r){ return r.json(); })\n    .then(function(res){\n      if(res && res.ok){\n        if(replayState.active && replayState.inc && Number(replayState.inc.vorfall_nr) === Number(nr)){\n          exitReplay();\n        }\n        fetchIncidents();\n      }\n    })\n    .catch(function(){});\n}\n\nfunction fetchLive(){\n  fetch("/api/drohnen/live")\n    .then(function(r){ return r.json(); })\n    .then(function(d){\n      if(d && d.ok){\n        renderStatus(d);\n        renderLiveDrones(d);\n      }\n    })\n    .catch(function(){});\n}\n\nfunction fetchIncidents(){\n  fetch("/api/drohnen/vorfaelle")\n    .then(function(r){ return r.json(); })\n    .then(function(d){\n      if(d && d.ok) renderIncidents(d.vorfaelle || []);\n    })\n    .catch(function(){});\n}\n\nfunction fetchTilesStatus(){\n  fetch("/api/drohnen/tiles/status")\n    .then(function(r){ return r.json(); })\n    .then(function(d){\n      if(d && d.ok) renderTilesStatus(d);\n    })\n    .catch(function(){});\n}\n\ndocument.addEventListener("DOMContentLoaded", function(){\n  initMap();\n  if(INIT.live){ renderStatus(INIT.live); renderLiveDrones(INIT.live); }\n  if(INIT.incidents){ renderIncidents(INIT.incidents); }\n  if(INIT.tiles){ renderTilesStatus(INIT.tiles); }\n\n  var tBtn = document.getElementById("drTilesBtn");\n  if(tBtn){\n    tBtn.addEventListener("click", function(){\n      tBtn.disabled = true;\n      fetch("/api/drohnen/tiles/fetch", {\n        method: "POST",\n        headers: {"X-Drohnen-Action": "fetch"}\n      })\n        .then(function(r){ return r.json(); })\n        .then(function(d){ renderTilesStatus(d); })\n        .catch(function(){ fetchTilesStatus(); });\n    });\n  }\n\n  var aBox = document.getElementById("drArchivList");\n  if(aBox){\n    aBox.addEventListener("click", function(ev){\n      var btn = ev.target && ev.target.closest ? ev.target.closest("button[data-act]") : null;\n      if(!btn) return;\n      var act = btn.getAttribute("data-act");\n      var nr = btn.getAttribute("data-nr");\n      if(act === "replay") startReplay(nr);\n      else if(act === "delete") deleteVorfall(nr);\n    });\n  }\n\n  var rpPlay = document.getElementById("drRpPlay");\n  if(rpPlay){\n    rpPlay.addEventListener("click", function(){\n      if(!replayState.pts.length) return;\n      if(replayState.playing){\n        stopReplayTimer();\n      }else{\n        replayState.playing = true;\n        rpPlay.textContent = "⏸ Pause";\n        replayState.timer = setInterval(function(){\n          if(replayState.idx >= replayState.pts.length - 1){\n            stopReplayTimer();\n          }else{\n            updateReplayPoint(replayState.idx + 1);\n          }\n        }, 700);\n      }\n    });\n  }\n  var rpSl = document.getElementById("drRpSlider");\n  if(rpSl){\n    rpSl.addEventListener("input", function(){\n      stopReplayTimer();\n      updateReplayPoint(Number(rpSl.value || 0));\n    });\n  }\n  var rpLive = document.getElementById("drRpLive");\n  if(rpLive){ rpLive.addEventListener("click", exitReplay); }\n\n  liveTimer = setInterval(function(){\n    fetchLive();\n    fetchTilesStatus();\n  }, 5000);\n});\n})();\n"""\n\n\ndef render_page(\n    nav_html: str = "",\n    initial_live: dict | None = None,\n    initial_incidents: list | None = None,\n    initial_tiles: dict | None = None,\n) -> str:\n    """Rendert die vollstaendige HTML-Seite /drohnen (ohne externe CDNs)."""\n    try:\n        init_payload = {\n            "live": initial_live or {},\n            "incidents": initial_incidents or [],\n            "tiles": initial_tiles or {},\n        }\n        init_json = json.dumps(init_payload, ensure_ascii=False).replace("</", "<\\\\/")\n        return (\n            \'<!doctype html><html lang="de"><head>\'\n            \'<meta charset="utf-8">\'\n            \'<meta name="viewport" content="width=device-width,initial-scale=1">\'\n            \'<title>Drohnen · Prepper-Dashboard</title>\'\n            \'<link rel="stylesheet" href="/karte/res/leaflet/leaflet.css">\'\n            f\'<style id="drCss">{_PAGE_CSS}</style>\'\n            \'</head><body>\'\n            f\'<!-- {VERSION} -->\'\n            f\'{nav_html or ""}\'\n            \'<div class="dr-wrap">\'\n\n            # Kachel 1: Sensor-Status-Kopfzeile\n            \'<div class="card" id="drStatusCard">\'\n            \'<h2><span>🛸 Drohnen- &amp; WLAN-Detektor</span><span id="drStateBadge" class="dr-badge">Lade…</span></h2>\'\n            \'<div class="dr-row">\'\n            \'<span class="dr-kv"><span class="dr-k">Aktive Drohnen:</span><span class="dr-v" id="drActiveCnt">0</span></span>\'\n            \'<span class="dr-kv"><span class="dr-k">Last-Seen (30 Min.):</span><span class="dr-v" id="drFrozenCnt">0</span></span>\'\n            \'<span class="dr-kv"><span class="dr-k">Kanal:</span><span class="dr-v" id="drChan">–</span></span>\'\n            \'<span class="dr-kv"><span class="dr-k">Stand:</span><span class="dr-v" id="drUpdated">–</span></span>\'\n            \'</div>\'\n            \'<div id="drFaultBox" class="dr-muted" style="display:none;margin-top:6px;color:#fde047"></div>\'\n            \'<div class="dr-extra">\'\n            \'<hr class="dr-sep">\'\n            \'<div class="dr-row">\'\n            \'<span class="dr-kv"><span class="dr-k">Interface:</span><span class="dr-v" id="drIface">alfa_mon</span></span>\'\n            \'<span class="dr-kv"><span class="dr-k">BPF:</span><span class="dr-v" id="drBpf">–</span></span>\'\n            \'<span class="dr-kv"><span class="dr-k">RAM:</span><span class="dr-v" id="drRam">–</span></span>\'\n            \'<span class="dr-kv"><span class="dr-k">Pi-Anker:</span><span class="dr-v" id="drPiGps">49.5578, 11.1550</span></span>\'\n            \'</div>\'\n            \'</div>\'\n            \'</div>\'\n\n            # Kachel 2: Offline-5-km-Karte\n            \'<div class="card" id="drMapCard">\'\n            \'<h2><span>🗺️ Offline-5-km-Karte (Kalchreuth · Zoom 13–18)</span><span class="dr-muted">50 m / 150 m / 500 m</span></h2>\'\n            \'<div id="drMap"></div>\'\n            \'<div id="drReplayBar" class="dr-replay">\'\n            \'<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">\'\n            \'<b id="drRpTitle">Replay</b>\'\n            \'<button type="button" class="dr-btn" id="drRpLive">↩ Zurueck zu Live</button>\'\n            \'</div>\'\n            \'<div class="dr-replay-ctrl">\'\n            \'<button type="button" class="dr-btn pri" id="drRpPlay">▶ Play</button>\'\n            \'<input type="range" id="drRpSlider" min="0" max="0" value="0">\'\n            \'</div>\'\n            \'<div id="drRpInfo" class="dr-muted" style="margin-top:4px"></div>\'\n            \'</div>\'\n            \'<div class="dr-leg">\'\n            \'<span><i class="dr-dot" style="background:#22c55e"></i>Pi-Anker</span>\'\n            \'<span><i class="dr-dot" style="background:#ef4444"></i>Remote-ID</span>\'\n            \'<span><i class="dr-dot" style="background:#f59e0b"></i>DJI</span>\'\n            \'<span><i class="dr-dot" style="background:#38bdf8"></i>OUI</span>\'\n            \'<span><i class="dr-dot" style="background:#06b6d4"></i>Pilot (Live)</span>\'\n            \'<span><i class="dr-dot" style="background:#a855f7"></i>Spoofing-Verdacht</span>\'\n            \'</div>\'\n            \'<hr class="dr-sep">\'\n            \'<div class="dr-bar">\'\n            \'<span id="drTilesText" class="dr-muted">Offline-Kacheln (5 km, Zoom 13–18): lade Status…</span>\'\n            \'<button type="button" class="dr-btn" id="drTilesBtn">Offline-Kacheln laden</button>\'\n            \'</div>\'\n            \'</div>\'\n\n            # Kachel 3: Einklappbare Live-Tabelle\n            \'<div class="card" id="drLiveCard">\'\n            \'<h2><span>📡 Live-Kontakte (max. 10)</span><span class="dr-muted">Auto-Refresh 5 s</span></h2>\'\n            \'<div class="dr-tbl-wrap">\'\n            \'<table class="dr-tbl">\'\n            \'<thead><tr>\'\n            \'<th>ID / Modell</th><th>Stufe</th><th>Distanz</th><th>Hoehe</th><th>RSSI / Band</th><th>Pilot</th><th>Status / Flags</th>\'\n            \'</tr></thead>\'\n            \'<tbody id="drLiveBody"><tr><td colspan="7" class="dr-muted">Lade Live-Daten…</td></tr></tbody>\'\n            \'</table>\'\n            \'</div>\'\n            \'</div>\'\n\n            # Kachel 4: Einklappbares Vorfall-#X-Archiv\n            \'<div class="card" id="drArchivCard">\'\n            \'<h2><span>📁 Vorfall-Archiv</span><span class="dr-badge" id="drArchivCnt">0</span></h2>\'\n            \'<div id="drArchivList"><div class="dr-muted">Lade Archiv…</div></div>\'\n            \'</div>\'\n\n            \'</div>\'\n            \'<script src="/karte/res/leaflet/leaflet.js"></script>\'\n            f\'<script>window.__DR_INIT__={init_json};</script>\'\n            f\'<script id="drJs">{_PAGE_JS}</script>\'\n            \'</body></html>\'\n        )\n    except Exception as exc:\n        return f\'<!doctype html><html lang="de"><body><!-- {VERSION} -->Drohnen-Seite Fehler: {_html.escape(type(exc).__name__)}</body></html>\'\n\n\ndef selftest() -> str:\n    """Umfangreicher Offline-Selbsttest fuer drohnen_page.py."""\n    import tempfile\n    import shutil\n\n    td = tempfile.mkdtemp(prefix="dr_page_test_")\n    try:\n        db = os.path.join(td, "lagezentrum.db")\n        con = sqlite3.connect(db)\n        con.execute(\n            """CREATE TABLE drohnen_vorfaelle (\n                vorfall_nr INTEGER PRIMARY KEY AUTOINCREMENT,\n                ts_start TEXT NOT NULL, ts_end TEXT NOT NULL,\n                pi_lat REAL, pi_lon REAL, typ TEXT, modell TEXT,\n                serial TEXT, operator_id TEXT,\n                pilot_lat REAL, pilot_lon REAL, pilot_loc_type TEXT,\n                min_dist_m REAL, max_alt_m REAL,\n                adsb_heli_conflict INTEGER DEFAULT 0,\n                track_json TEXT, max_rssi INTEGER, sha256_hash TEXT NOT NULL\n            )"""\n        )\n        track = [\n            {"ts": "2026-12-19T18:00:00Z", "lat": 0.0, "lon": 0.0, "alt": 0, "dist_m": 0, "rssi": -70},\n            {"ts": "2026-12-19T18:00:05Z", "lat": 49.5582, "lon": 11.1558, "alt": 35.0, "dist_m": 72.0, "rssi": -58},\n            {"ts": "2026-12-19T18:00:10Z", "lat": 49.5585, "lon": 11.1562, "alt": 42.0, "dist_m": 110.0, "rssi": -61},\n        ]\n        rec = {\n            "ts_start": "2026-12-19T18:00:00Z",\n            "ts_end": "2026-12-19T18:00:10Z",\n            "pi_lat": HOME_LAT,\n            "pi_lon": HOME_LON,\n            "typ": "RemoteID",\n            "modell": "DJI Mini 4 Pro",\n            "serial": "1581F6QA00001",\n            "operator_id": "DEU1234567890",\n            "pilot_lat": 49.5579,\n            "pilot_lon": 11.1555,\n            "pilot_loc_type": "Live-Fernsteuerung",\n            "min_dist_m": 72.0,\n            "max_alt_m": 42.0,\n            "adsb_heli_conflict": 1,\n            "track_json": json.dumps(track, separators=(",", ":")),\n            "max_rssi": -58,\n        }\n        sha = compute_incident_sha256(rec)\n        con.execute(\n            "INSERT INTO drohnen_vorfaelle (ts_start,ts_end,pi_lat,pi_lon,typ,modell,serial,operator_id,"\n            "pilot_lat,pilot_lon,pilot_loc_type,min_dist_m,max_alt_m,adsb_heli_conflict,track_json,max_rssi,sha256_hash) "\n            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",\n            (\n                rec["ts_start"], rec["ts_end"], rec["pi_lat"], rec["pi_lon"], rec["typ"], rec["modell"],\n                rec["serial"], rec["operator_id"], rec["pilot_lat"], rec["pilot_lon"], rec["pilot_loc_type"],\n                rec["min_dist_m"], rec["max_alt_m"], rec["adsb_heli_conflict"], rec["track_json"], rec["max_rssi"], sha,\n            ),\n        )\n        con.commit()\n        con.close()\n\n        lst = list_incidents(db)\n        assert len(lst) == 1 and lst[0]["hash_valid"] is True and lst[0]["gps_points_count"] == 2, lst\n        inc = get_incident(db, 1)\n        assert inc is not None and inc["hash_valid"] is True and len(inc["track"]) == 3\n        assert inc["track"][0]["lat"] is None  # GPS-Null-Schutz (0.0, 0.0)\n\n        # Manipulation erkennen\n        tampered = dict(inc, min_dist_m=999.0)\n        assert verify_incident_hash(tampered) is False\n\n        kml = export_incident_kml(inc)\n        assert "<kml " in kml and "<LineString>" in kml and sha in kml and "Vorfall #1" in kml\n        assert "0.000000,0.000000" not in kml\n\n        js_out = json.loads(export_incident_json(inc))\n        assert js_out["sha256_hash"] == sha and js_out["hash_valid"] is True\n\n        html_out = render_page(\'<div class="nav-unify" id="navUnify"></div>\', {}, lst, get_tiles_status(td))\n        assert "alfa-stufe3" in html_out and "/karte/res/leaflet/leaflet.js" in html_out\n        assert "/static/drohnen-tiles/{z}/{x}/{y}.png" in html_out\n        assert "https://unpkg.com" not in html_out and "https://cdn" not in html_out\n\n        ok_del, _ = delete_incident(db, 1)\n        assert ok_del is True and list_incidents(db) == []\n        ok_del2, _ = delete_incident(db, 1)\n        assert ok_del2 is False\n    finally:\n        shutil.rmtree(td, ignore_errors=True)\n    return f"drohnen_page selftest ok ({VERSION})"\n\n\nif __name__ == "__main__":\n    print(selftest())\n'

# =============================================================================
# 2. Idempotente Patch-Funktionen
# =============================================================================
DASHBOARD_ALFA_S3_BLOCK = r'''
# ===== alfaDrohnenUi (alfa-stufe3): Seite /drohnen, Offline-5-km-Karte, Replay/Export/Loeschen, Nav-Link & Kurzlink auf /funk =====
try:
    import os as _dr3_os
    import re as _dr3_re
    import time as _dr3_time

    _DR3_APP_DIR = _dr3_os.path.dirname(_dr3_os.path.abspath(__file__))
    _DR3_DB_PATH = _dr3_os.path.join(_DR3_APP_DIR, "lagezentrum.db")
    _DR3_TILES_DIR = _dr3_os.path.join(_DR3_APP_DIR, "static", "drohnen-tiles")
    _DR3_NAV_LINK = '<a href="/drohnen">Drohnen</a>'
    _DR3_FUNK_SNIP = (
        '<div id="dr3FunkLink" style="margin:6px 0 8px;padding:6px 10px;border:1px solid #334155;'
        'border-radius:8px;background:#0f172a;font-size:.86rem;display:flex;align-items:center;'
        'justify-content:space-between;gap:8px;flex-wrap:wrap">'
        '<span>🛸 <b>Drohnen- &amp; WLAN-Detektor</b> (ALFA 2,4/5,8 GHz, Offline-Karte &amp; Vorfall-Archiv)</span>'
        '<a href="/drohnen" style="color:#93c5fd;font-weight:600;text-decoration:none">→ /drohnen</a>'
        '</div>'
    )

    def _dr3_same_origin(rq, hdr="X-Drohnen-Action"):
        try:
            fn = globals().get("require_same_origin")
            if callable(fn):
                return bool(fn(rq, hdr, True))
        except Exception:
            pass
        try:
            return bool(rq.headers.get(hdr))
        except Exception:
            return False

    def _dr3_page():
        from flask import Response
        try:
            import drohnen_page as _dp
            live_fn = globals().get("_ad_read_live")
            live = live_fn() if callable(live_fn) else {"ok": True, "scanner": {"state": "offline"}, "drohnen": {"active": []}}
            incs = _dp.list_incidents(_DR3_DB_PATH, limit=100)
            tiles = _dp.get_tiles_status(_DR3_APP_DIR)
            html = _dp.render_page(globals().get("NAV_UNIFY") or "", live, incs, tiles)
            return Response(html, mimetype="text/html")
        except Exception as exc:
            return Response(
                '<!doctype html><html lang="de"><body><!-- alfa-stufe3 -->Drohnen-Seite nicht verfuegbar (%s)</body></html>'
                % type(exc).__name__,
                mimetype="text/html",
            )

    def _dr3_api_vorfaelle():
        from flask import jsonify, request
        try:
            import drohnen_page as _dp
            lim = request.args.get("limit", "100")
            try:
                lim_i = max(1, min(500, int(lim)))
            except Exception:
                lim_i = 100
            return jsonify({"ok": True, "version": "alfa-stufe3", "vorfaelle": _dp.list_incidents(_DR3_DB_PATH, limit=lim_i)})
        except Exception as exc:
            return jsonify({"ok": False, "vorfaelle": [], "error": type(exc).__name__}), 500

    def _dr3_api_vorfall(nr):
        from flask import jsonify
        try:
            import drohnen_page as _dp
            inc = _dp.get_incident(_DR3_DB_PATH, int(nr))
            if not inc:
                return jsonify({"ok": False, "error": "not_found"}), 404
            return jsonify({"ok": True, "version": "alfa-stufe3", "vorfall": inc})
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500

    def _dr3_api_export(nr):
        from flask import Response, jsonify, request
        try:
            import drohnen_page as _dp
            inc = _dp.get_incident(_DR3_DB_PATH, int(nr))
            if not inc:
                return jsonify({"ok": False, "error": "not_found"}), 404
            fmt = (request.args.get("fmt") or "json").strip().lower()
            if fmt == "kml":
                data = _dp.export_incident_kml(inc)
                resp = Response(data, mimetype="application/vnd.google-earth.kml+xml; charset=utf-8")
                resp.headers["Content-Disposition"] = f'attachment; filename="vorfall-{int(nr)}.kml"'
                return resp
            data = _dp.export_incident_json(inc)
            resp = Response(data, mimetype="application/json; charset=utf-8")
            resp.headers["Content-Disposition"] = f'attachment; filename="vorfall-{int(nr)}.json"'
            return resp
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500

    def _dr3_api_delete(nr):
        from flask import jsonify, request
        try:
            if not _dr3_same_origin(request, "X-Drohnen-Action"):
                return jsonify({"ok": False, "error": "same_origin_required"}), 403
            import drohnen_page as _dp
            ok, msg = _dp.delete_incident(_DR3_DB_PATH, int(nr))
            return jsonify({"ok": ok, "message": msg}), (200 if ok else 404)
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500

    def _dr3_api_tiles_status():
        from flask import jsonify
        try:
            import drohnen_page as _dp
            return jsonify(_dp.get_tiles_status(_DR3_APP_DIR))
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500

    def _dr3_api_tiles_fetch():
        from flask import jsonify, request
        try:
            if not _dr3_same_origin(request, "X-Drohnen-Action"):
                return jsonify({"ok": False, "error": "same_origin_required"}), 403
            import drohnen_page as _dp
            return jsonify(_dp.start_tiles_fetch(_DR3_APP_DIR))
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500

    def _dr3_serve_tile(z, x, y):
        from flask import abort, send_from_directory
        try:
            zi, xi, yi = int(z), int(x), int(y)
            if not (13 <= zi <= 18):
                abort(404)
            lim = 1 << zi
            if not (0 <= xi < lim and 0 <= yi < lim):
                abort(404)
            rel = f"{zi}/{xi}/{yi}.png"
            full = _dr3_os.path.join(_DR3_TILES_DIR, str(zi), str(xi), f"{yi}.png")
            if not _dr3_os.path.isfile(full):
                abort(404)
            try:
                return send_from_directory(_DR3_TILES_DIR, rel, max_age=86400)
            except TypeError:
                return send_from_directory(_DR3_TILES_DIR, rel)
        except Exception:
            abort(404)

    def _dr3_nav_inject(body):
        """Fuegt Drohnen-Link direkt nach /funk in navUnify ein (idempotent)."""
        try:
            if 'href="/drohnen"' in body:
                return body
            m = _dr3_re.search(r'<div class="nav-unify" id="navUnify">(.*?)</div>\s*(?=<script)', body, _dr3_re.S)
            if not m:
                return body
            links = _dr3_re.findall(r'<a\b[^>]*>.*?</a>', m.group(1), _dr3_re.S)
            if not links:
                return body
            i = next((k for k, a in enumerate(links) if 'href="/funk"' in a), None)
            if i is None:
                links.append(_DR3_NAV_LINK)
            else:
                links.insert(i + 1, _DR3_NAV_LINK)
            cols = 6 if len(links) > 15 else 5
            rows = "".join('<div class="nr">%s</div>' % "".join(links[k:k + cols]) for k in range(0, len(links), cols))
            out = body[:m.start()] + '<div class="nav-unify" id="navUnify">' + rows + '</div>' + body[m.end():]
            if cols == 6:
                out = _dr3_re.sub(
                    r'(\.nav-unify \.nr\{display:grid!important;grid-template-columns:repeat\()[45](,minmax\(0,1fr\)\);)',
                    r'\g<1>6\g<2>',
                    out,
                )
            return out
        except Exception:
            return body

    def _dr3_funk_inject(body):
        """Fuegt einen dezenten Kurzlink zu /drohnen auf /funk ein (nie grosse Kachel, nie auf /)."""
        try:
            if 'id="dr3FunkLink"' in body:
                return body
            idx = body.find('id="sdrUiCard"')
            if idx > 0:
                div_start = body.rfind("<div", 0, idx)
                if div_start >= 0:
                    return body[:div_start] + _DR3_FUNK_SNIP + body[div_start:]
            idx2 = body.find('class="grid"')
            if idx2 > 0:
                gt = body.find(">", idx2)
                if gt > 0:
                    return body[:gt + 1] + _DR3_FUNK_SNIP + body[gt + 1:]
            idx3 = body.rfind("</body>")
            if idx3 > 0:
                return body[:idx3] + _DR3_FUNK_SNIP + body[idx3:]
            return body
        except Exception:
            return body

    def _dr3_after_request(resp):
        from flask import request as _rq
        try:
            if resp.status_code != 200 or resp.direct_passthrough or (resp.mimetype or "") != "text/html" or resp.headers.get("Content-Encoding"):
                return resp
            pth = _rq.path or ""
            body = resp.get_data(as_text=True)
            changed = False
            if 'id="navUnify"' in body and 'href="/drohnen"' not in body:
                b2 = _dr3_nav_inject(body)
                if b2 != body:
                    body = b2
                    changed = True
            if pth == "/funk" and 'id="dr3FunkLink"' not in body:
                b3 = _dr3_funk_inject(body)
                if b3 != body:
                    body = b3
                    changed = True
            if changed:
                resp.set_data(body)
        except Exception as exc:
            print("alfaDrohnenUi after_request:", type(exc).__name__, exc, flush=True)
        return resp

    if "app" in globals():
        _dr3_routes = (
            ("/drohnen", "alfa_drohnen_page", _dr3_page, ["GET"]),
            ("/api/drohnen/vorfaelle", "alfa_drohnen_vorfaelle", _dr3_api_vorfaelle, ["GET"]),
            ("/api/drohnen/vorfall/<int:nr>", "alfa_drohnen_vorfall", _dr3_api_vorfall, ["GET"]),
            ("/api/drohnen/vorfall/<int:nr>/export", "alfa_drohnen_export", _dr3_api_export, ["GET"]),
            ("/api/drohnen/vorfall/<int:nr>/delete", "alfa_drohnen_delete", _dr3_api_delete, ["POST"]),
            ("/api/drohnen/tiles/status", "alfa_drohnen_tiles_status", _dr3_api_tiles_status, ["GET"]),
            ("/api/drohnen/tiles/fetch", "alfa_drohnen_tiles_fetch", _dr3_api_tiles_fetch, ["POST"]),
            ("/static/drohnen-tiles/<int:z>/<int:x>/<int:y>.png", "alfa_drohnen_tile_png", _dr3_serve_tile, ["GET"]),
        )
        for _r_rule, _r_ep, _r_fn, _r_m in _dr3_routes:
            if _r_ep not in app.view_functions:
                app.add_url_rule(_r_rule, endpoint=_r_ep, view_func=_r_fn, methods=_r_m)
        _dr3_af = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(f, "__name__", "") == "_dr3_after_request" for f in _dr3_af):
            _dr3_af.insert(0, _dr3_after_request)
        print("alfaDrohnenUi aktiv (alfa-stufe3): /drohnen, Replay/Export/Loeschen, Offline-Kacheln, Nav & /funk-Link", flush=True)
except Exception as _dr3_e:
    print("alfaDrohnenUi FEHLER:", type(_dr3_e).__name__, _dr3_e, flush=True)
# ===== /alfaDrohnenUi =====
'''


def patch_zusatzinfo_py(text: str) -> str:
    """Erweitert zusatzinfo.py idempotent um /drohnen (SLUG, SOLL_SEITEN, RULES)."""
    out = text
    if '"/drohnen": "drohnen"' not in out:
        anchor = '"/funk": "funk",'
        if anchor not in out:
            raise ValueError("zusatzinfo.py: Anker SLUG /funk fehlt")
        out = out.replace(anchor, anchor + ' "/drohnen": "drohnen",', 1)

    if '"/drohnen"' not in out.split("SOLL_SEITEN")[1].split("\n")[0]:
        m = re.search(r'(SOLL_SEITEN\s*=\s*\([^)]*?)(\))', out)
        if not m:
            raise ValueError("zusatzinfo.py: SOLL_SEITEN nicht gefunden")
        out = out[:m.start(2)] + ', "/drohnen"' + out[m.start(2):]

    if '"/drohnen": [' not in out:
        anchor_r = '        _r("funk.tbeam", [".tb-detail"], keep=[], q=[".tb-alert-y", ".tb-alert-r"], id="tbeamFunkCard"),  # funk-tbeam-1\n    ],'
        if anchor_r not in out:
            # Fallback: Ende des /funk-Blocks in RULES
            m_r = re.search(r'("/funk":\s*\[.*?^\s*\],)', out, re.S | re.M)
            if not m_r:
                raise ValueError("zusatzinfo.py: RULES['/funk'] nicht gefunden")
            ins = (
                '\n    "/drohnen": [  # alfa-stufe3\n'
                '        _r("drohnen.status", [".dr-extra"], keep=[], q=["#drFaultBox"], kopf=_C + "h2", id="drStatusCard"),\n'
                '        _r("drohnen.live", [".dr-tbl-wrap"], keep=[], kopf=_C + "h2", id="drLiveCard"),\n'
                '        _r("drohnen.archiv", ["#drArchivList"], keep=[], kopf=_C + "h2", id="drArchivCard"),\n'
                '    ],'
            )
            out = out[:m_r.end(1)] + ins + out[m_r.end(1):]
        else:
            ins = (
                anchor_r
                + '\n    "/drohnen": [  # alfa-stufe3\n'
                + '        _r("drohnen.status", [".dr-extra"], keep=[], q=["#drFaultBox"], kopf=_C + "h2", id="drStatusCard"),\n'
                + '        _r("drohnen.live", [".dr-tbl-wrap"], keep=[], kopf=_C + "h2", id="drLiveCard"),\n'
                + '        _r("drohnen.archiv", ["#drArchivList"], keep=[], kopf=_C + "h2", id="drArchivCard"),\n'
                + '    ],'
            )
            out = out.replace(anchor_r, ins, 1)

    return out


def patch_dashboard_py(text: str) -> str:
    """Fuegt den alfaDrohnenUi-Block (alfa-stufe3) idempotent VOR if __name__ == '__main__' in dashboard.py ein."""
    if "# ===== alfaDrohnenUi (alfa-stufe3)" in text:
        return text
    anchor = '\nif __name__ == "__main__":'
    idx = text.rfind(anchor)
    if idx != -1:
        return text[:idx + 1] + DASHBOARD_ALFA_S3_BLOCK.lstrip("\n") + text[idx + 1:]
    if not text.endswith("\n"):
        text += "\n"
    return text + DASHBOARD_ALFA_S3_BLOCK


def patch_fullcheck_sh(text: str, dash_sha16: str, dash_bytes: int, zusatz_sha16: str = "", zusatz_bytes: int = 0) -> str:
    """Aktualisiert DASH_SHA16/DASH_BYTES (und optional ZUSATZ_SHA16 falls gepinnt) in fullcheck.sh."""
    out = re.sub(
        r'(DASH_SHA16="\$\{FC_DASH_SHA16:-)([0-9a-f]{16})(\}")',
        rf'\g<1>{dash_sha16}\g<3>',
        text,
        count=1,
    )
    out = re.sub(
        r'(DASH_BYTES="\$\{FC_DASH_BYTES:-)([0-9]+)(\}")',
        rf'\g<1>{dash_bytes}\g<3>',
        out,
        count=1,
    )
    if zusatz_sha16 and "ZUSATZ_SHA16=" in out:
        out = re.sub(
            r'(ZUSATZ_SHA16="\$\{FC_ZUSATZ_SHA16:-)([0-9a-f]{16})(\}")',
            rf'\g<1>{zusatz_sha16}\g<3>',
            out,
            count=1,
        )
    if zusatz_bytes and "ZUSATZ_BYTES=" in out:
        out = re.sub(
            r'(ZUSATZ_BYTES="\$\{FC_ZUSATZ_BYTES:-)([0-9]+)(\}")',
            rf'\g<1>{zusatz_bytes}\g<3>',
            out,
            count=1,
        )
    return out


# =============================================================================
# 3. Hilfsfunktionen (Port, fullcheck, Backup, Rollback, Healthcheck)
# =============================================================================
def _sha256_file(path: str) -> tuple:
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def _atomic_write_text(path: str, content: str, mode: int = 0o644) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _chown_fmg(path: str) -> None:
    try:
        if os.geteuid() != 0:
            return
        pw = pwd.getpwnam("fmg")
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _read_port(app_dir: str) -> int:
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\s*PORT\s*=\s*([0-9]+)", line)
                    if m:
                        p = int(m.group(1))
                        if 1024 <= p <= 65535 and p not in (8000, 8080):
                            return p
    except Exception:
        pass
    return 5000


def _find_fullcheck(app_dir: str) -> str:
    """Sucht fullcheck.sh zuerst im Elternverzeichnis von app_dir (/home/fmg/fullcheck.sh), dann in /home/fmg und app_dir."""
    cands = [
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        "/home/fmg/fullcheck.sh",
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    for p in cands:
        if os.path.isfile(p):
            return p
    return ""


def _backup_files(app_dir: str, rel_names: list, extra_paths: list = None) -> dict:
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(BACKUP_DIR, f"{ts}-{MARKER}")
    os.makedirs(bdir, exist_ok=True)
    manifest = {"dir": bdir, "files": {}}
    for rel in rel_names:
        full = os.path.join(app_dir, rel)
        if os.path.exists(full):
            dst = os.path.join(bdir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(full, dst)
            manifest["files"][full] = dst
        else:
            manifest["files"][full] = None
    for full in (extra_paths or []):
        if full and os.path.exists(full):
            dst = os.path.join(bdir, "ext_" + os.path.basename(full))
            shutil.copy2(full, dst)
            manifest["files"][full] = dst
    return manifest


def _rollback(manifest: dict) -> None:
    try:
        for full, bak in (manifest.get("files") or {}).items():
            try:
                if bak and os.path.exists(bak):
                    shutil.copy2(bak, full)
                    _chown_fmg(full)
                elif bak is None and os.path.exists(full):
                    os.remove(full)
            except Exception:
                pass
        try:
            subprocess.run(["systemctl", "restart", DASH_SERVICE], timeout=30, check=False)
        except Exception:
            pass
    except Exception:
        pass


def _run_cmd(args, timeout: float = 30.0):
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _http_get_status(url: str, timeout: float = 28.0) -> tuple:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2 * 1024 * 1024)
            return int(resp.status), body
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""
    except Exception as exc:
        return 0, str(exc).encode("utf-8", errors="ignore")


def _healthcheck(app_dir: str, since_ts: str) -> tuple:
    port = _read_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    # 1. Bis 120 s auf HTTP 200 auf / warten
    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, _ = _http_get_status(base + "/", timeout=25.0)
        if code == 200:
            boot_ok = True
            break
        time.sleep(2.0)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        return False, f"Dashboard auf Port {port} nicht innerhalb 120 s bereit"

    # 2. Alle 9 Endpunkte mit >= 25 s Timeout pruefen
    for ep in HEALTH_ENDPOINTS:
        code, body = _http_get_status(base + ep, timeout=28.0)
        if code != 200:
            return False, f"Endpunkt {ep} lieferte HTTP {code}"
        if ep == "/drohnen":
            if b"alfa-stufe3" not in body or b"/karte/res/leaflet/leaflet.js" not in body:
                return False, "/drohnen enthaelt Marker oder lokales Leaflet nicht"
            if b'href="/drohnen"' not in body:
                return False, "/drohnen enthaelt Nav-Link nicht"
        elif ep == "/funk":
            if b'id="dr3FunkLink"' not in body:
                return False, "/funk enthaelt Kurzlink dr3FunkLink nicht"
        elif ep == "/api/drohnen/live":
            try:
                obj = json.loads(body.decode("utf-8", errors="replace"))
                if not obj.get("ok"):
                    return False, "/api/drohnen/live ok!=True"
            except Exception as exc:
                return False, f"/api/drohnen/live JSON-Fehler: {exc}"

    # 3. prepper-alfa.service active
    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    if rc_a != 0 or out_a.strip() != "active":
        return False, f"{ALFA_SERVICE} ist nicht active ({out_a.strip()})"

    # 4. 0 Tracebacks in beiden Diensten
    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "-u", ALFA_SERVICE, "--since", since_ts, "--no-pager"],
        timeout=15.0,
    )
    tb_cnt = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tb_cnt > 0:
        return False, f"{tb_cnt} Traceback(s) im Journal gefunden"

    tiles_dir = os.path.join(app_dir, "static", "drohnen-tiles")
    leaflet_ok = os.path.isfile(os.path.join(app_dir, "static", "leaflet", "leaflet.js"))
    return (
        True,
        f"OK {MARKER}: port={port}, boot={boot_s}s, endpoints={len(HEALTH_ENDPOINTS)}/{len(HEALTH_ENDPOINTS)}(200), "
        f"alfa=active, leaflet={leaflet_ok}, tiles_dir={os.path.isdir(tiles_dir)}, tracebacks=0",
    )


def apply_to_dir(app_dir: str, fullcheck_path: str = "") -> dict:
    """Wendet alle Stufe-3-Dateien und Patches idempotent auf app_dir an (ohne systemctl)."""
    dash_p = os.path.join(app_dir, "dashboard.py")
    zus_p = os.path.join(app_dir, "zusatzinfo.py")
    if not os.path.isfile(dash_p):
        raise FileNotFoundError(f"dashboard.py fehlt in {app_dir}")
    if not os.path.isfile(zus_p):
        raise FileNotFoundError(f"zusatzinfo.py fehlt in {app_dir}")

    fc_p = fullcheck_path or _find_fullcheck(app_dir)
    if not fc_p or not os.path.isfile(fc_p):
        raise FileNotFoundError(f"fullcheck.sh fehlt (gesucht neben und in {app_dir})")

    # 1. Nutzmodule schreiben
    tiles_p = os.path.join(app_dir, "drohnen_tiles_fetch.py")
    page_p = os.path.join(app_dir, "drohnen_page.py")
    _atomic_write_text(tiles_p, DROHNEN_TILES_FETCH_SRC, mode=0o755)
    _atomic_write_text(page_p, DROHNEN_PAGE_SRC, mode=0o644)
    _chown_fmg(tiles_p)
    _chown_fmg(page_p)

    tiles_dir = os.path.join(app_dir, "static", "drohnen-tiles")
    os.makedirs(tiles_dir, exist_ok=True)
    _chown_fmg(os.path.join(app_dir, "static"))
    _chown_fmg(tiles_dir)

    # 2. zusatzinfo.py patchen
    with open(zus_p, "r", encoding="utf-8") as fh:
        zus_old = fh.read()
    zus_new = patch_zusatzinfo_py(zus_old)
    if zus_new != zus_old:
        _atomic_write_text(zus_p, zus_new, mode=0o644)
        _chown_fmg(zus_p)

    # 3. dashboard.py patchen
    with open(dash_p, "r", encoding="utf-8") as fh:
        dash_old = fh.read()
    dash_new = patch_dashboard_py(dash_old)
    if dash_new != dash_old:
        _atomic_write_text(dash_p, dash_new, mode=0o644)
        _chown_fmg(dash_p)

    # 4. Syntaxpruefung aller betroffenen Python-Dateien
    for py_f in (tiles_p, page_p, zus_p, dash_p):
        py_compile.compile(py_f, doraise=True)

    # 5. fullcheck.sh Pins aktualisieren
    dash_sha, dash_bytes = _sha256_file(dash_p)
    zus_sha, zus_bytes = _sha256_file(zus_p)
    with open(fc_p, "r", encoding="utf-8") as fh:
        fc_old = fh.read()
    fc_new = patch_fullcheck_sh(fc_old, dash_sha[:16], dash_bytes, zus_sha[:16], zus_bytes)
    if fc_new != fc_old:
        _atomic_write_text(fc_p, fc_new, mode=0o755)
        _chown_fmg(fc_p)

    return {
        "dash_sha16": dash_sha[:16],
        "dash_bytes": dash_bytes,
        "zus_sha16": zus_sha[:16],
        "fullcheck_path": fc_p,
    }


# =============================================================================
# 4. Umfassender Offline-Selbsttest (--selftest)
# =============================================================================
def _load_mod(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_selftest() -> int:
    passed = 0

    def chk(cond: bool, label: str):
        nonlocal passed
        if not cond:
            raise AssertionError(f"Selftest fehlgeschlagen: {label}")
        passed += 1

    src_tree = "/workspace/kaeswasser-sync/tree"
    s2_script = "/workspace/apply-alfa-stufe2.py"
    td = tempfile.mkdtemp(prefix="alfa_s3_selftest_")
    try:
        # Realistisches Pi-Layout: fullcheck.sh im Elternverzeichnis von app_dir!
        app_dir = os.path.join(td, "prepper-dashboard")
        os.makedirs(app_dir, exist_ok=True)
        for fname in ("dashboard.py", "zusatzinfo.py", "pushover_push.py", "wetter_page.py"):
            sp = os.path.join(src_tree, fname)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(app_dir, fname))
        fc_parent = os.path.join(td, "fullcheck.sh")
        shutil.copy2(os.path.join(src_tree, "fullcheck.sh"), fc_parent)
        chk(_find_fullcheck(app_dir) == fc_parent, "_find_fullcheck findet fullcheck.sh im Elternverzeichnis")

        # config.py mit PORT=5000 testen
        _atomic_write_text(os.path.join(app_dir, "config.py"), "PORT = 5000\n")
        chk(_read_port(app_dir) == 5000, "_read_port liest 5000")

        # ZUERST Stufe-2-Patches auf die Temp-Kopie anwenden (echter Live-Stand BND-Prepper!)
        if os.path.isfile(s2_script):
            s2_mod = _load_mod("_s2_ref", s2_script)
            with open(os.path.join(app_dir, "dashboard.py"), "r", encoding="utf-8") as fh:
                d_s2 = s2_mod.patch_dashboard_py(fh.read())
            _atomic_write_text(os.path.join(app_dir, "dashboard.py"), d_s2)
            chk("# ===== alfaDrohnen (alfa-stufe2)" in d_s2, "Stufe-2-Baseline in dashboard.py angewandt")

        # 1. Lauf Stufe 3
        r1 = apply_to_dir(app_dir)
        chk(r1["fullcheck_path"] == fc_parent, "apply_to_dir nutzt Eltern-fullcheck.sh")
        chk(os.path.isfile(os.path.join(app_dir, "drohnen_page.py")), "drohnen_page.py angelegt")
        chk(os.path.isfile(os.path.join(app_dir, "drohnen_tiles_fetch.py")), "drohnen_tiles_fetch.py angelegt")
        chk(os.path.isdir(os.path.join(app_dir, "static", "drohnen-tiles")), "static/drohnen-tiles angelegt")

        snap1 = {}
        for p in (
            os.path.join(app_dir, "dashboard.py"),
            os.path.join(app_dir, "zusatzinfo.py"),
            os.path.join(app_dir, "drohnen_page.py"),
            os.path.join(app_dir, "drohnen_tiles_fetch.py"),
            fc_parent,
        ):
            snap1[p] = _sha256_file(p)

        # 2. Lauf Stufe 3 (Idempotenz!)
        r2 = apply_to_dir(app_dir)
        chk(r1["dash_sha16"] == r2["dash_sha16"] and r1["dash_bytes"] == r2["dash_bytes"], "Idempotenz Rueckgabewerte")
        for p, h1 in snap1.items():
            chk(_sha256_file(p) == h1, f"Idempotenz byte-identisch: {os.path.basename(p)}")

        # fullcheck.sh enthaelt neuen DASH_SHA16 / DASH_BYTES
        with open(fc_parent, "r", encoding="utf-8") as fh:
            fc_txt = fh.read()
        chk(r1["dash_sha16"] in fc_txt and str(r1["dash_bytes"]) in fc_txt, "fullcheck.sh DASH-Pins aktualisiert")

        # Modultests aus dem gepatchten app_dir
        sys.path.insert(0, app_dir)
        try:
            dtf_mod = _load_mod("drohnen_tiles_fetch", os.path.join(app_dir, "drohnen_tiles_fetch.py"))
            chk("selftest ok" in dtf_mod.selftest(), "drohnen_tiles_fetch.selftest()")

            dp_mod = _load_mod("drohnen_page", os.path.join(app_dir, "drohnen_page.py"))
            chk("selftest ok" in dp_mod.selftest(), "drohnen_page.selftest()")

            zus_mod = _load_mod("zusatzinfo", os.path.join(app_dir, "zusatzinfo.py"))
            chk("/drohnen" in zus_mod.SLUG and "/drohnen" in zus_mod.RULES, "zusatzinfo /drohnen registriert")
            chk("selbsttest ok" in zus_mod.selbsttest(), "zusatzinfo.selbsttest() bleibt gruen")

            # Pruefe, dass zusatzinfo die gerenderte /drohnen-Seite sauber markiert
            html_dr = dp_mod.render_page('<div class="nav-unify" id="navUnify"><div class="nr"><a href="/">Lage</a><a href="/funk">Funk</a></div></div>')
            marked_res = zus_mod._voll(html_dr, "/drohnen", {}, "")
            marked = marked_res[0] if isinstance(marked_res, tuple) else str(marked_res)
            chk('data-zi="drohnen.status"' in marked, "zusatzinfo markiert drohnen.status")
            chk('data-zi="drohnen.live"' in marked, "zusatzinfo markiert drohnen.live")
            chk('data-zi="drohnen.archiv"' in marked, "zusatzinfo markiert drohnen.archiv")

            # Hook- & Logik-Tests direkt auf DASHBOARD_ALFA_S3_BLOCK (ohne externe Flask-Abhaengigkeit)
            NAV_UNIFY = '<style>.nav-unify .nr{display:grid!important;grid-template-columns:repeat(5,minmax(0,1fr));}</style><div class="nav-unify" id="navUnify"><div class="nr"><a href="/">Lage</a><a href="/funk">Funk</a><a href="/pi">System</a></div></div><script></script>'
            ns = {"NAV_UNIFY": NAV_UNIFY, "__file__": os.path.join(app_dir, "dashboard.py")}
            exec(compile(DASHBOARD_ALFA_S3_BLOCK, "alfa_s3_block", "exec"), ns)

            # Nav-Injektion + Idempotenz
            nav_out = ns["_dr3_nav_inject"](NAV_UNIFY)
            chk('href="/drohnen"' in nav_out and nav_out.index('href="/funk"') < nav_out.index('href="/drohnen"'), "Nav-Link Drohnen nach Funk")
            chk(ns["_dr3_nav_inject"](nav_out) == nav_out, "Nav-Injektion idempotent")

            # /funk-Kurzlink-Injektion + Idempotenz
            funk_html = '<html><body>' + NAV_UNIFY + '<div class="grid"><div id="sdrUiCard">SDR</div></div></body></html>'
            funk_out = ns["_dr3_funk_inject"](funk_html)
            chk('id="dr3FunkLink"' in funk_out and 'href="/drohnen"' in funk_out, "/funk Kurzlink injiziert")
            chk(ns["_dr3_funk_inject"](funk_out) == funk_out, "/funk Kurzlink idempotent")

            # Same-Origin-Header-Pruefung
            class _FakeReq:
                def __init__(self, hdrs):
                    self.headers = hdrs
            chk(ns["_dr3_same_origin"](_FakeReq({}), "X-Drohnen-Action") is False, "Same-Origin ohne Header abgelehnt")
            chk(ns["_dr3_same_origin"](_FakeReq({"X-Drohnen-Action": "delete"}), "X-Drohnen-Action") is True, "Same-Origin mit Header akzeptiert")

            # Test-DB mit 2 Vorfaellen anlegen & gesamten Lebenszyklus pruefen
            db_p = os.path.join(app_dir, "lagezentrum.db")
            con = sqlite3.connect(db_p)
            con.execute(
                """CREATE TABLE drohnen_vorfaelle (
                    vorfall_nr INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_start TEXT NOT NULL, ts_end TEXT NOT NULL,
                    pi_lat REAL, pi_lon REAL, typ TEXT, modell TEXT,
                    serial TEXT, operator_id TEXT,
                    pilot_lat REAL, pilot_lon REAL, pilot_loc_type TEXT,
                    min_dist_m REAL, max_alt_m REAL,
                    adsb_heli_conflict INTEGER DEFAULT 0,
                    track_json TEXT, max_rssi INTEGER, sha256_hash TEXT NOT NULL
                )"""
            )
            for idx_i in (1, 2):
                tr = json.dumps([
                    {"ts": "2026-12-19T18:00:00Z", "lat": 0.0, "lon": 0.0, "alt": 0, "dist_m": 0, "rssi": -72},
                    {"ts": "2026-12-19T18:00:05Z", "lat": 49.5582, "lon": 11.1558, "alt": 30.0, "dist_m": 80.0, "rssi": -60},
                ], separators=(",", ":"))
                rec = {
                    "ts_start": "2026-12-19T18:00:00Z", "ts_end": "2026-12-19T18:00:05Z",
                    "pi_lat": 49.557802, "pi_lon": 11.155023,
                    "typ": "RemoteID", "modell": f"DJI Mini {idx_i}",
                    "serial": f"1581F6QA0000{idx_i}", "operator_id": "DEU999888777",
                    "pilot_lat": 49.5579, "pilot_lon": 11.1555, "pilot_loc_type": "Live-Fernsteuerung",
                    "min_dist_m": 80.0, "max_alt_m": 30.0, "adsb_heli_conflict": idx_i - 1,
                    "track_json": tr, "max_rssi": -60,
                }
                sha = dp_mod.compute_incident_sha256(rec)
                con.execute(
                    "INSERT INTO drohnen_vorfaelle (ts_start,ts_end,pi_lat,pi_lon,typ,modell,serial,operator_id,"
                    "pilot_lat,pilot_lon,pilot_loc_type,min_dist_m,max_alt_m,adsb_heli_conflict,track_json,max_rssi,sha256_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rec["ts_start"], rec["ts_end"], rec["pi_lat"], rec["pi_lon"], rec["typ"], rec["modell"],
                     rec["serial"], rec["operator_id"], rec["pilot_lat"], rec["pilot_lon"], rec["pilot_loc_type"],
                     rec["min_dist_m"], rec["max_alt_m"], rec["adsb_heli_conflict"], rec["track_json"], rec["max_rssi"], sha),
                )
            con.commit()
            con.close()

            incs = dp_mod.list_incidents(db_p)
            chk(len(incs) == 2 and incs[0]["vorfall_nr"] == 2 and incs[0]["hash_valid"] is True, "Vorfaelle absteigend + SHA-256 ok")
            inc1 = dp_mod.get_incident(db_p, 1)
            chk(inc1 is not None and len(inc1["track"]) == 2 and inc1["track"][0]["lat"] is None, "get_incident + GPS-Null-Schutz")
            chk(dp_mod.get_incident(db_p, 999) is None, "unbekannter Vorfall -> None")

            kml1 = dp_mod.export_incident_kml(inc1)
            chk("<LineString>" in kml1 and inc1["sha256_hash"] in kml1 and "0.000000,0.000000" not in kml1, "KML-Export + SHA-256 + Null-Schutz")
            js1 = json.loads(dp_mod.export_incident_json(inc1))
            chk(js1["hash_valid"] is True and js1["sha256_hash"] == inc1["sha256_hash"], "JSON-Export + hash_valid")

            ok_d, _ = dp_mod.delete_incident(db_p, 1)
            incs_after = dp_mod.list_incidents(db_p)
            chk(ok_d is True and len(incs_after) == 1 and incs_after[0]["vorfall_nr"] == 2, "Gezieltes Einzelloeschen #1 (#2 intakt)")

            # Test-Kachel anlegen & Inventar pruefen
            z_t, x_t, y_t = dtf_mod.compute_tile_plan(z_min=15, z_max=15)[0]
            t_png = os.path.join(app_dir, "static", "drohnen-tiles", str(z_t), str(x_t), f"{y_t}.png")
            os.makedirs(os.path.dirname(t_png), exist_ok=True)
            with open(t_png, "wb") as fh:
                fh.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
            tst = dp_mod.get_tiles_status(app_dir)
            chk(tst["ok"] is True and tst["present"] == 1 and tst["zooms"] == [13, 18], "Offline-Kachel-Inventar present=1")

            # Optionaler voller Flask-Testclient, falls Flask installiert ist
            try:
                from flask import Flask, Response
                _fapp = Flask(__name__)

                @_fapp.route("/")
                def _t_lage():
                    return Response("<html><body>" + NAV_UNIFY + "<div>Lage</div></body></html>", mimetype="text/html")

                @_fapp.route("/funk")
                def _t_funk():
                    return Response(funk_html, mimetype="text/html")

                _fns = {"app": _fapp, "NAV_UNIFY": NAV_UNIFY, "__file__": os.path.join(app_dir, "dashboard.py")}
                exec(compile(DASHBOARD_ALFA_S3_BLOCK, "alfa_s3_flask", "exec"), _fns)
                _cl = _fapp.test_client()
                chk(_cl.get("/drohnen").status_code == 200, "Flask GET /drohnen -> 200")
                chk('id="dr3FunkLink"' in _cl.get("/funk").get_data(as_text=True), "Flask GET /funk -> dr3FunkLink")
                chk('id="dr3FunkLink"' not in _cl.get("/").get_data(as_text=True), "Flask GET / -> unberuehrt")
                chk(_cl.get(f"/static/drohnen-tiles/{z_t}/{x_t}/{y_t}.png").status_code == 200, "Flask Tile 200")
                chk(_cl.get("/static/drohnen-tiles/12/100/100.png").status_code == 404, "Flask Tile Zoom<13 -> 404")
            except ImportError:
                pass

        finally:
            if app_dir in sys.path:
                sys.path.remove(app_dir)

        print(f"SELFTEST OK ({MARKER}): {passed}/{passed} Pruefungen bestanden (inkl. Stufe-2-Baseline + 2x Idempotenz)")
        return 0
    finally:
        shutil.rmtree(td, ignore_errors=True)


# =============================================================================
# 5. Live-Apply auf BND-Prepper
# =============================================================================
def run_apply(app_dir: str) -> int:
    fc_p = _find_fullcheck(app_dir)
    if not fc_p:
        print(f"FEHLER {MARKER}: fullcheck.sh fehlt (gesucht neben und in {app_dir})")
        return 1

    since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    manifest = _backup_files(
        app_dir,
        ["dashboard.py", "zusatzinfo.py", "drohnen_page.py", "drohnen_tiles_fetch.py"],
        extra_paths=[fc_p],
    )
    try:
        apply_to_dir(app_dir, fullcheck_path=fc_p)
        rc, _, err = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=35.0)
        if rc != 0:
            raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen: {err.strip()}")
        ok, msg = _healthcheck(app_dir, since_ts)
        if not ok:
            print(f"FEHLER {MARKER}: Healthcheck fehlgeschlagen: {msg} -> starte Rollback")
            _rollback(manifest)
            return 1
        print(msg)
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> starte Rollback")
        _rollback(manifest)
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=f"Apply-Skript {MARKER} fuer Prepper-Dashboard")
    ap.add_argument("--app-dir", default=DEFAULT_APP)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest:
        return run_selftest()
    return run_apply(args.app_dir)


if __name__ == "__main__":
    raise SystemExit(main())
