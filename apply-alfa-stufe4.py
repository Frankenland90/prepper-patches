#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-stufe4.py (Marker: alfa-stufe4)

Eigenstaendiges, idempotentes Apply-Skript fuer Stufe 4 des ALFA-Drohnen- & WLAN-Detektors
auf BND-Prepper (/home/fmg/prepper-dashboard, User fmg).

Umfang:
  1. alfa_wlan.py     - 4-Toepfe-WLAN-Engine (reine Stdlib, MemoryMax=40M):
                        Topf 1 (home_bnd/home_iot, Evil-Twin, Blackout-vs.-Jammer),
                        Topf 2 (bos_behoerden), Topf 3 (Verkehr/Stau/Top-50 gehashte Pendler),
                        Topf 4 (adaptiver Deauth-Detektor, RAM-only PNL 15-Min.-TTL, 5-GHz DFS-Radar)
                        + 3 SQLite-WAL-Tabellen (alfa_baseline, alfa_traffic_stats, alfa_events)
                        mit versetztem Write-Sync zu Minute :17 + SIGTERM-Flush
  2. alfa_scanner.py  - Bindet WlanEngine ein, VERSION="alfa-stufe4", Security/CSA/Kanal-Parsing,
                        wlan-Snapshot in /run/prepper-alfa/status.json, SIGTERM-Flush
  3. drohnen_page.py  - 4 einklappbare 4-Toepfe-Kacheln + [Export Chronik CSV/JSON] auf /drohnen
                        (1 Rahmen pro Kachel, keine Kachel-in-Kachel)
  4. zusatzinfo.py    - Registriert drohnen.wlan_home/bos/verkehr/sicherheit (inkl. !-Einklappbarkeit)
  5. dashboard.py     - GET /api/drohnen/wlan & GET /api/drohnen/wlan/export?fmt=csv|json
                        (eingefuegt vor Top-Level 'if __name__ == "__main__":', / Lage unberuehrt)
  6. fullcheck.sh     - Aktualisierte DASH_SHA16/DASH_BYTES Pins (gesucht in Elternordner, /home/fmg, app_dir)
  7. Backup, Healthcheck (10 Endpunkte, Port aus config.py, <= 120 s Boot, >= 25 s Timeout, 2 MB Limit,
     prepper-alfa.service active, status.json version=alfa-stufe4, 0 Tracebacks) & Rollback bei Fehler

Aufruf:
  python3 -W error apply-alfa-stufe4.py --selftest
  sudo python3 apply-alfa-stufe4.py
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
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

MARKER = "alfa-stufe4"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
ALFA_SERVICE = "prepper-alfa.service"
DASH_SERVICE = "prepper-dashboard.service"
ALFA_STATUS_PATH = "/run/prepper-alfa/status.json"
BERLIN_TZ = ZoneInfo("Europe/Berlin")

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
)

# =============================================================================
# 1. Eingebettete Quelldatei: alfa_wlan.py
# =============================================================================
ALFA_WLAN_SRC = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""alfa_wlan.py (alfa-stufe4)\n\n4-Toepfe-WLAN-Auswertung fuer den ALFA-Monitor-Scanner (prepper-alfa.service,\nMemoryMax=40M). Reine Python-Standardbibliothek, streng datensparsam:\n  - Topf 1 (home_bnd & home_iot): Heim-Baseline, Evil-Twin-Detektor,\n    Blackout-vs.-Jammer-Kreuzcheck\n  - Topf 2 (bos_behoerden): BOS-/Behoerden-/Industrie-Router-OUIs\n  - Topf 3 (verkehr): Aggregierte Zaehler, Auto-/Dashcam-OUIs, Stau-Erkennung,\n    Top-50 gesalzene gehashte wiederkehrende Passanten (nie Klartext-MACs)\n  - Topf 4 (sicherheit): Adaptiver Deauth-Detektor (EMA), Directed-Probe-PNL\n    strikt RAM-only mit 15-Min.-TTL, 5-GHz-DFS-Radar-/CSA-Erkennung\n\nPersistenz:\n  - 3 SQLite-WAL-Tabellen in lagezentrum.db:\n      alfa_baseline, alfa_traffic_stats, alfa_events\n  - Versetzter Write-Sync zu Minute :17 jeder Stunde (plus Sofort-Flush bei\n    SIGTERM / flush()), um SD-Karten-Schreibvorgaenge zu minimieren.\n"""\nfrom __future__ import annotations\n\nimport collections\nimport csv\nimport datetime\nimport hashlib\nimport io\nimport json\nimport os\nimport secrets\nimport sqlite3\nimport threading\nimport time\nfrom zoneinfo import ZoneInfo\n\nVERSION = "alfa-stufe4"\nBERLIN_TZ = ZoneInfo("Europe/Berlin")\n\nDEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"\nDEFAULT_STATUS_PATH = "/run/prepper-alfa/status.json"\n\n# Speicher- und Zeitgrenzen (MemoryMax=40M sicher einhalten)\nSYNC_MINUTE = 17\nMAX_BASELINE_RAM = 256\nMAX_SEEN_CLIENTS = 512\nMAX_COMMUTERS = 50\nMAX_PNL_ENTRIES = 128\nPNL_TTL_S = 900.0\nMAX_PENDING_EVENTS = 120\nMAX_BOS_ACTIVE = 32\nDEAUTH_WINDOW_S = 30.0\nTRAFFIC_WINDOW_S = 300.0\nSTAU_DWELL_S = 180.0\nDFS_CHANNELS = frozenset({\n    52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144,\n})\n\nFALLBACK_BOS_OUIS = {\n    "00:1e:42": "Teltonika Industrial",\n    "00:14:3e": "Sierra Wireless",\n    "00:30:44": "Cradlepoint",\n    "00:1a:dd": "Peplink / Pepwave",\n    "00:a0:57": "LANCOM Systems",\n    "00:0d:b9": "PC Engines / Behoerden",\n    "4c:5e:0c": "MikroTik",\n    "00:1c:57": "Cisco Mobile Router",\n    "00:01:e8": "Funkwerk / Bintec",\n}\n\nFALLBACK_AUTO_OUIS = {\n    "00:0a:30": "Harman / Becker",\n    "00:1d:43": "Harman Automotive",\n    "9c:28:bf": "Continental Automotive",\n    "00:26:75": "Alpine Electronics",\n    "d4:36:39": "Bosch Car Multimedia",\n    "2c:56:dc": "Visteon Automotive",\n    "00:09:93": "Visteon / Ford Sync",\n    "a4:08:ea": "BMW / Harman",\n    "00:1e:ae": "Mercedes / Daimler",\n    "3c:ce:15": "VW / Audi MIB",\n}\n\nFALLBACK_DASHCAM_OUIS = {\n    "00:1f:c6": "BlackVue / Pittasoft",\n    "c4:e9:84": "Nextbase / Dashcam",\n    "70:b3:d5": "Viofo / Dashcam",\n    "ec:3d:fd": "Garmin Dashcam",\n    "54:ef:44": "70mai / Xiaomi Dashcam",\n}\n\n\ndef freq_to_channel(freq_mhz) -> int | None:\n    """Rechnet Mittenfrequenz (MHz) in 802.11-Kanalnummer um."""\n    try:\n        f = int(freq_mhz)\n    except Exception:\n        return None\n    if 2412 <= f <= 2472:\n        return (f - 2407) // 5\n    if f == 2484:\n        return 14\n    if 5180 <= f <= 5885:\n        return (f - 5000) // 5\n    return None\n\n\ndef _norm_mac(mac: str | None) -> str:\n    if not mac:\n        return ""\n    return str(mac).strip().lower()\n\n\ndef _oui_prefix(mac: str) -> str:\n    m = _norm_mac(mac)\n    return m[:8] if len(m) >= 8 else ""\n\n\ndef _is_locally_administered(mac: str) -> bool:\n    try:\n        first_octet = int(_norm_mac(mac).split(":")[0], 16)\n        return bool(first_octet & 0x02)\n    except Exception:\n        return False\n\n\ndef _now_berlin_dt(ts_unix: float | None = None) -> datetime.datetime:\n    if ts_unix is None:\n        return datetime.datetime.now(BERLIN_TZ)\n    return datetime.datetime.fromtimestamp(float(ts_unix), tz=BERLIN_TZ)\n\n\ndef ensure_wlan_tables(db_path: str) -> bool:\n    """Legt die 3 SQLite-WAL-Tabellen idempotent an."""\n    try:\n        parent = os.path.dirname(db_path)\n        if parent:\n            os.makedirs(parent, exist_ok=True)\n        con = sqlite3.connect(db_path, timeout=5.0)\n        try:\n            con.execute("PRAGMA journal_mode=WAL;")\n            con.execute("PRAGMA synchronous=NORMAL;")\n            con.execute("PRAGMA busy_timeout=5000;")\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_baseline (\n                    bssid_key TEXT PRIMARY KEY,\n                    bucket TEXT NOT NULL,\n                    ssid_tag TEXT NOT NULL DEFAULT \'\',\n                    channel INTEGER,\n                    security TEXT NOT NULL DEFAULT \'\',\n                    rssi_ema REAL,\n                    first_ts TEXT NOT NULL,\n                    last_ts TEXT NOT NULL,\n                    seen_count INTEGER NOT NULL DEFAULT 1\n                )\n                """\n            )\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_traffic_stats (\n                    bucket_ts TEXT PRIMARY KEY,\n                    unique_hashed INTEGER NOT NULL DEFAULT 0,\n                    passers_by INTEGER NOT NULL DEFAULT 0,\n                    commuters_repeat INTEGER NOT NULL DEFAULT 0,\n                    vehicles_oui INTEGER NOT NULL DEFAULT 0,\n                    dashcams_oui INTEGER NOT NULL DEFAULT 0,\n                    jam_flag INTEGER NOT NULL DEFAULT 0,\n                    deauth_count INTEGER NOT NULL DEFAULT 0,\n                    dfs_events INTEGER NOT NULL DEFAULT 0\n                )\n                """\n            )\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_events (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    ts_berlin TEXT NOT NULL,\n                    bucket TEXT NOT NULL,\n                    severity TEXT NOT NULL,\n                    event_type TEXT NOT NULL,\n                    summary TEXT NOT NULL,\n                    details_json TEXT NOT NULL DEFAULT \'{}\'\n                )\n                """\n            )\n            con.execute(\n                "CREATE INDEX IF NOT EXISTS idx_alfa_events_ts ON alfa_events(ts_berlin DESC)"\n            )\n            con.commit()\n        finally:\n            con.close()\n        return True\n    except Exception:\n        return False\n\n\ndef _default_power_status(app_dir: str, db_path: str) -> dict:\n    """Liest lokalen Netzstrom-/USV-Status defensiv (fuer Blackout-vs.-Jammer)."""\n    result = {"grid_ok": True, "source": "default", "detail": "Netzstrom angenommen"}\n    try:\n        for cand in (\n            "/run/prepper-usv.json",\n            os.path.join(app_dir, "usv_state.json"),\n            os.path.join(app_dir, "uplink_state.json"),\n        ):\n            if os.path.isfile(cand):\n                with open(cand, "r", encoding="utf-8") as fh:\n                    data = json.load(fh)\n                if isinstance(data, dict):\n                    st = str(data.get("usv_status") or data.get("status") or "").upper()\n                    if "OB" in st or "BATT" in st or data.get("on_battery") is True or data.get("grid_ok") is False:\n                        return {"grid_ok": False, "source": os.path.basename(cand), "detail": "USV Batteriebetrieb"}\n                    if "OL" in st or data.get("grid_ok") is True:\n                        return {"grid_ok": True, "source": os.path.basename(cand), "detail": "USV Netzbetrieb"}\n    except Exception:\n        pass\n\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)\n            try:\n                cur = con.execute(\n                    "SELECT name FROM sqlite_master WHERE type=\'table\' AND name IN (\'usv_log\',\'strom_log\',\'blackout_events\')"\n                )\n                tables = {row[0] for row in cur.fetchall()}\n                if "usv_log" in tables:\n                    row = con.execute("SELECT status FROM usv_log ORDER BY id DESC LIMIT 1").fetchone()\n                    if row and row[0]:\n                        st = str(row[0]).upper()\n                        if "OB" in st or "BATT" in st:\n                            return {"grid_ok": False, "source": "usv_log", "detail": f"USV {st}"}\n                        return {"grid_ok": True, "source": "usv_log", "detail": f"USV {st}"}\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    return result\n\n\nclass WlanEngine:\n    """4-Toepfe-WLAN-Engine fuer alfa_scanner.py (alfa-stufe4)."""\n\n    def __init__(\n        self,\n        app_dir: str = DEFAULT_APP_DIR,\n        db_path: str | None = None,\n        oui_db_path: str | None = None,\n        config_path: str | None = None,\n        power_status_fn=None,\n        salt_secret: str | None = None,\n    ):\n        self.app_dir = app_dir\n        self.db_path = db_path or os.path.join(app_dir, "lagezentrum.db")\n        self.oui_db_path = oui_db_path or os.path.join(app_dir, "alfa_oui_db.json")\n        self.config_path = config_path or os.path.join(app_dir, "alfa_wlan_config.json")\n        self.power_status_fn = power_status_fn\n        self._lock = threading.Lock()\n\n        # Rotierendes Tages-Salz fuer gehashte Passanten/Nachbarn (nie Klartext-MACs)\n        self._salt_base = salt_secret or secrets.token_hex(16)\n        self._salt_day = _now_berlin_dt().strftime("%Y-%m-%d")\n\n        self.bos_ouis = dict(FALLBACK_BOS_OUIS)\n        self.auto_ouis = dict(FALLBACK_AUTO_OUIS)\n        self.dashcam_ouis = dict(FALLBACK_DASHCAM_OUIS)\n        self._load_oui_db()\n\n        self.home_ssids = set()\n        self.home_iot_ssids = set()\n        self.home_bssids = set()\n        self.iot_bssids = set()\n        self.home_rssi_threshold = -55\n        self._load_config()\n\n        # Topf 1: Baseline & Evil-Twin & Blackout/Jammer\n        self.baseline = collections.OrderedDict()  # bssid_key -> dict\n        self._home_ssid_to_bssids = collections.defaultdict(set)\n        self._ap_last_mono = {}  # bssid_key -> (mono_ts, band)\n        self.blackout_jammer_state = "normal"\n        self.blackout_jammer_label = "Unauffaellig"\n        self.evil_twin_alerts = 0\n\n        # Topf 2: BOS / Behoerden\n        self.bos_active = collections.OrderedDict()  # key -> dict\n        self.bos_hits_total = 0\n\n        # Topf 3: Verkehr / Stau / Pendler\n        self._clients_window = collections.OrderedDict()  # h_id -> dict(first_m, last_m, oui_type)\n        self.commuters = collections.OrderedDict()  # h_id -> dict(days_set_list, last_day, hits)\n        self._traffic_hour_unique = set()\n        self._traffic_hour_passers = set()\n        self._traffic_hour_vehicles = set()\n        self._traffic_hour_dashcams = set()\n        self.congestion_level = "ruhig"\n\n        # Topf 4: Sicherheit & Spektrum\n        self._deauth_ts = collections.deque()  # mono timestamps in 30-s window\n        self.deauth_ema = 1.0\n        self._last_deauth_window_m = time.monotonic()\n        self._deauth_in_cur_bin = 0\n        self.deauth_hour_count = 0\n        self.deauth_alerts = 0\n        self.dfs_hour_events = 0\n        self._dfs_ap_channel = {}  # bssid_key -> (last_ch, last_m)\n        # Directed-Probe-PNL strikt RAM-only mit 15-Min.-TTL (NIEMALS SQLite!)\n        self._pnl_ram = collections.OrderedDict()  # p_hash -> dict(hits, last_m, ch)\n\n        # Event-Cooldowns & Pending-Sync-Queue (Minute :17)\n        self._cooldowns = {}\n        self._pending_events = collections.deque(maxlen=MAX_PENDING_EVENTS)\n        self._recent_events_ram = collections.deque(maxlen=30)\n        self._dirty_baseline = set()\n        self._last_sync_hour_key = None\n        self._last_sync_ts = None\n        self.sync_count = 0\n        self.frames_processed = 0\n\n        ensure_wlan_tables(self.db_path)\n        self._load_baseline_from_db()\n\n    def _load_oui_db(self) -> None:\n        try:\n            if os.path.isfile(self.oui_db_path):\n                with open(self.oui_db_path, "r", encoding="utf-8") as fh:\n                    db = json.load(fh)\n                if isinstance(db, dict):\n                    for k, v in (db.get("bos_router_ouis") or {}).items():\n                        self.bos_ouis[_norm_mac(k)[:8]] = str(v)\n                    for k, v in (db.get("auto_infotainment_ouis") or {}).items():\n                        self.auto_ouis[_norm_mac(k)[:8]] = str(v)\n                    for k, v in (db.get("dashcam_ouis") or {}).items():\n                        self.dashcam_ouis[_norm_mac(k)[:8]] = str(v)\n        except Exception:\n            pass\n\n    def _load_config(self) -> None:\n        try:\n            if os.path.isfile(self.config_path):\n                with open(self.config_path, "r", encoding="utf-8") as fh:\n                    cfg = json.load(fh)\n                if isinstance(cfg, dict):\n                    self.home_ssids = {str(s) for s in cfg.get("home_ssids", []) if s}\n                    self.home_iot_ssids = {str(s) for s in cfg.get("home_iot_ssids", []) if s}\n                    self.home_bssids = {_norm_mac(b) for b in cfg.get("home_bssids", []) if b}\n                    self.iot_bssids = {_norm_mac(b) for b in cfg.get("iot_bssids", []) if b}\n                    if "home_rssi_threshold_dbm" in cfg:\n                        self.home_rssi_threshold = int(cfg["home_rssi_threshold_dbm"])\n        except Exception:\n            pass\n\n    def _load_baseline_from_db(self) -> None:\n        try:\n            if not os.path.isfile(self.db_path):\n                return\n            con = sqlite3.connect(self.db_path, timeout=3.0)\n            try:\n                rows = con.execute(\n                    "SELECT bssid_key, bucket, ssid_tag, channel, security, rssi_ema, first_ts, last_ts, seen_count "\n                    "FROM alfa_baseline ORDER BY last_ts DESC LIMIT ?",\n                    (MAX_BASELINE_RAM,),\n                ).fetchall()\n                for r in rows:\n                    entry = {\n                        "bssid_key": r[0],\n                        "bucket": r[1],\n                        "ssid_tag": r[2] or "",\n                        "channel": r[3],\n                        "security": r[4] or "",\n                        "rssi_ema": r[5],\n                        "first_ts": r[6],\n                        "last_ts": r[7],\n                        "seen_count": int(r[8] or 1),\n                    }\n                    self.baseline[r[0]] = entry\n                    if entry["bucket"] in ("home_bnd", "home_iot") and entry["ssid_tag"]:\n                        self._home_ssid_to_bssids[entry["ssid_tag"]].add(r[0])\n            finally:\n                con.close()\n        except Exception:\n            pass\n\n    def _salted_hash(self, raw: str, day_str: str, prefix: str = "h:") -> str:\n        digest = hashlib.sha256(f"{self._salt_base}:{day_str}:{raw}".encode("utf-8", errors="ignore")).hexdigest()\n        return f"{prefix}{digest[:10]}"\n\n    def _allow_cooldown(self, key: str, now_mono: float, cooldown_s: float) -> bool:\n        prev = self._cooldowns.get(key)\n        if prev is not None and (now_mono - prev) < cooldown_s:\n            return False\n        self._cooldowns[key] = now_mono\n        if len(self._cooldowns) > 256:\n            oldest = sorted(self._cooldowns.items(), key=lambda kv: kv[1])[:64]\n            for k, _ in oldest:\n                self._cooldowns.pop(k, None)\n        return True\n\n    def _record_event(\n        self,\n        bucket: str,\n        severity: str,\n        event_type: str,\n        summary: str,\n        details: dict,\n        now_dt: datetime.datetime,\n    ) -> None:\n        ev = {\n            "ts_berlin": now_dt.isoformat(timespec="seconds"),\n            "bucket": str(bucket),\n            "severity": str(severity),\n            "event_type": str(event_type),\n            "summary": str(summary)[:240],\n            "details_json": json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")),\n        }\n        self._pending_events.append(ev)\n        self._recent_events_ram.appendleft(ev)\n\n    def _classify_ap(self, bssid: str, ssid: str, rssi_dbm) -> str:\n        if bssid in self.home_bssids or (ssid and ssid in self.home_ssids):\n            return "home_bnd"\n        if bssid in self.iot_bssids or (ssid and ssid in self.home_iot_ssids):\n            return "home_iot"\n        if rssi_dbm is not None:\n            try:\n                if int(rssi_dbm) >= self.home_rssi_threshold and bssid in self.baseline:\n                    return self.baseline[bssid]["bucket"]\n            except Exception:\n                pass\n        return "neighbor"\n\n    def process_frame(\n        self,\n        frame: dict,\n        now_mono: float | None = None,\n        now_dt: datetime.datetime | None = None,\n    ) -> None:\n        """Verarbeitet einen geparsten Management-Frame aus alfa_scanner.py."""\n        if not isinstance(frame, dict):\n            return\n        try:\n            if now_mono is None:\n                now_mono = time.monotonic()\n            if now_dt is None:\n                now_dt = _now_berlin_dt()\n            day_str = now_dt.strftime("%Y-%m-%d")\n            iso_now = now_dt.isoformat(timespec="seconds")\n\n            subtype = str(frame.get("subtype") or "other")\n            sa = _norm_mac(frame.get("sa"))\n            bssid = _norm_mac(frame.get("bssid"))\n            ssid = frame.get("ssid")\n            ssid_str = str(ssid).strip() if isinstance(ssid, str) else ""\n            rssi = frame.get("rssi_dbm")\n            ch = frame.get("channel")\n            if ch is None:\n                ch = freq_to_channel(frame.get("freq_mhz"))\n            security = str(frame.get("security") or "")\n            csa_new_ch = frame.get("csa_new_channel")\n\n            with self._lock:\n                self.frames_processed += 1\n                if day_str != self._salt_day:\n                    self._salt_day = day_str\n\n                # --- Topf 2: BOS / Behoerden-Router-OUIs ---\n                for mac_cand in (bssid, sa):\n                    if mac_cand and mac_cand != "ff:ff:ff:ff:ff:ff":\n                        oui = _oui_prefix(mac_cand)\n                        vendor = self.bos_ouis.get(oui)\n                        if vendor:\n                            bos_key = f"{vendor}|{ch or 0}"\n                            is_new = bos_key not in self.bos_active\n                            self.bos_active[bos_key] = {\n                                "vendor": vendor,\n                                "channel": ch,\n                                "rssi_dbm": rssi,\n                                "last_ts": iso_now,\n                                "last_mono": now_mono,\n                            }\n                            self.bos_active.move_to_end(bos_key)\n                            while len(self.bos_active) > MAX_BOS_ACTIVE:\n                                self.bos_active.popitem(last=False)\n                            self.bos_hits_total += 1\n                            if is_new and self._allow_cooldown(f"bos:{bos_key}", now_mono, 600.0):\n                                self._record_event(\n                                    bucket="bos_behoerden",\n                                    severity="info",\n                                    event_type="bos_router",\n                                    summary=f"BOS-/Industrie-Router erkannt: {vendor} (Kanal {ch or \'?\'})",\n                                    details={"vendor": vendor, "channel": ch, "rssi_dbm": rssi},\n                                    now_dt=now_dt,\n                                )\n                            break\n\n                # --- Topf 1: Heim-Baseline, Evil-Twin & DFS-CSA ---\n                if subtype in ("beacon", "probe_resp") and bssid and bssid != "ff:ff:ff:ff:ff:ff":\n                    self._handle_ap_frame(bssid, ssid_str, rssi, ch, security, csa_new_ch, now_mono, now_dt, day_str, iso_now)\n\n                # --- Topf 4: CSA auch in Action-Frames ---\n                if csa_new_ch is not None and ch in DFS_CHANNELS:\n                    self._handle_dfs_event(bssid, ch, csa_new_ch, "csa_ie", now_mono, now_dt, day_str)\n\n                # --- Topf 3 & 4: Probe-Requests (Verkehr, Stau, Pendler, RAM-only PNL) ---\n                if subtype == "probe_req" and sa and sa != "ff:ff:ff:ff:ff:ff":\n                    self._handle_probe_req(sa, ssid_str, ch, now_mono, day_str)\n\n                # --- Topf 4: Adaptiver Deauth-/Disassoc-Detektor ---\n                if subtype in ("deauth", "disassoc"):\n                    self._handle_deauth(ch, now_mono, now_dt)\n        except Exception:\n            pass\n\n    def _handle_ap_frame(\n        self,\n        bssid: str,\n        ssid_str: str,\n        rssi,\n        ch: int | None,\n        security: str,\n        csa_new_ch,\n        now_mono: float,\n        now_dt: datetime.datetime,\n        day_str: str,\n        iso_now: str,\n    ) -> None:\n        bucket = self._classify_ap(bssid, ssid_str, rssi)\n\n        # Auto-Learn starker Nahbereichs-APs als home_bnd (nur wenn nicht anders konfiguriert)\n        if bucket == "neighbor" and rssi is not None:\n            try:\n                if int(rssi) >= self.home_rssi_threshold and not self.home_ssids and not self.home_bssids:\n                    bucket = "home_bnd"\n            except Exception:\n                pass\n\n        is_home = bucket in ("home_bnd", "home_iot")\n        bssid_key = bssid if is_home else self._salted_hash(bssid, day_str, prefix="ap:")\n        ssid_tag = ssid_str[:48] if is_home else ""\n\n        # Evil-Twin-Pruefung fuer bekannte Heim-SSIDs\n        if is_home and ssid_tag:\n            known_bssids = self._home_ssid_to_bssids.get(ssid_tag)\n            if known_bssids and bssid_key not in known_bssids:\n                if self._allow_cooldown(f"eviltwin:{ssid_tag}:{bssid_key}", now_mono, 300.0):\n                    self.evil_twin_alerts += 1\n                    self._record_event(\n                        bucket=bucket,\n                        severity="alarm",\n                        event_type="evil_twin",\n                        summary=f"Evil-Twin-Verdacht: Heim-SSID \'{ssid_tag}\' auf unbekannter BSSID (Kanal {ch or \'?\'})",\n                        details={"ssid_tag": ssid_tag, "channel": ch, "rssi_dbm": rssi, "reason": "new_bssid"},\n                        now_dt=now_dt,\n                    )\n\n        prev = self.baseline.get(bssid_key)\n        if prev is not None:\n            # Sicherheits-Downgrade oder unerwarteter Kanalwechsel am Heim-AP\n            if is_home and prev.get("security") and security and prev["security"] != security:\n                if security == "open" and prev["security"] != "open":\n                    if self._allow_cooldown(f"et_sec:{bssid_key}", now_mono, 300.0):\n                        self.evil_twin_alerts += 1\n                        self._record_event(\n                            bucket=bucket,\n                            severity="alarm",\n                            event_type="evil_twin",\n                            summary=f"Sicherheits-Downgrade bei Heim-AP \'{ssid_tag or bssid_key}\': {prev[\'security\']} -> {security}",\n                            details={"ssid_tag": ssid_tag, "old_sec": prev["security"], "new_sec": security, "channel": ch},\n                            now_dt=now_dt,\n                        )\n            # 5-GHz DFS-Kanalabwanderung erkennen\n            prev_ch = prev.get("channel")\n            if prev_ch in DFS_CHANNELS and ch is not None and ch != prev_ch:\n                self._handle_dfs_event(bssid_key, prev_ch, ch, "channel_migration", now_mono, now_dt, day_str)\n\n            old_ema = prev.get("rssi_ema")\n            if rssi is not None:\n                try:\n                    rv = float(rssi)\n                    prev["rssi_ema"] = round(rv if old_ema is None else (0.75 * float(old_ema) + 0.25 * rv), 1)\n                except Exception:\n                    pass\n            if ch is not None:\n                prev["channel"] = ch\n            if security:\n                prev["security"] = security\n            if is_home and ssid_tag:\n                prev["ssid_tag"] = ssid_tag\n            prev["last_ts"] = iso_now\n            prev["seen_count"] = int(prev.get("seen_count", 0)) + 1\n            self.baseline.move_to_end(bssid_key)\n        else:\n            self.baseline[bssid_key] = {\n                "bssid_key": bssid_key,\n                "bucket": bucket,\n                "ssid_tag": ssid_tag,\n                "channel": ch,\n                "security": security,\n                "rssi_ema": float(rssi) if rssi is not None else None,\n                "first_ts": iso_now,\n                "last_ts": iso_now,\n                "seen_count": 1,\n            }\n            if is_home and ssid_tag and not self._home_ssid_to_bssids.get(ssid_tag):\n                self._home_ssid_to_bssids[ssid_tag].add(bssid_key)\n            while len(self.baseline) > MAX_BASELINE_RAM:\n                self.baseline.popitem(last=False)\n\n        if is_home and ssid_tag and bssid_key in self.home_bssids | self.iot_bssids:\n            self._home_ssid_to_bssids[ssid_tag].add(bssid_key)\n\n        self._dirty_baseline.add(bssid_key)\n        band = "2g" if (ch is not None and ch <= 14) else ("5g" if ch is not None else "unk")\n        self._ap_last_mono[bssid_key] = (now_mono, band)\n\n        if csa_new_ch is not None and ch in DFS_CHANNELS:\n            self._handle_dfs_event(bssid_key, ch, csa_new_ch, "csa_ie", now_mono, now_dt, day_str)\n\n    def _handle_probe_req(self, sa: str, ssid_str: str, ch: int | None, now_mono: float, day_str: str) -> None:\n        h_id = self._salted_hash(sa, day_str, prefix="c:")\n        oui = _oui_prefix(sa)\n        oui_type = ""\n        if oui in self.auto_ouis:\n            oui_type = "vehicle"\n            self._traffic_hour_vehicles.add(h_id)\n        elif oui in self.dashcam_ouis:\n            oui_type = "dashcam"\n            self._traffic_hour_dashcams.add(h_id)\n\n        self._traffic_hour_unique.add(h_id)\n        cur = self._clients_window.get(h_id)\n        if cur is None:\n            self._clients_window[h_id] = {\n                "first_m": now_mono,\n                "last_m": now_mono,\n                "oui_type": oui_type,\n                "hits": 1,\n            }\n            self._traffic_hour_passers.add(h_id)\n        else:\n            cur["last_m"] = now_mono\n            cur["hits"] += 1\n            if oui_type:\n                cur["oui_type"] = oui_type\n            self._clients_window.move_to_end(h_id)\n\n        while len(self._clients_window) > MAX_SEEN_CLIENTS:\n            self._clients_window.popitem(last=False)\n\n        # Wiederkehrende Passanten (Top-50 gehasht, nur nicht-randomisierte oder stabile Tages-Hashes)\n        if not _is_locally_administered(sa):\n            # Monats-Salz fuer echte Tages-Wiedererkennung ohne Klartext-MAC\n            month_str = day_str[:7]\n            comm_id = self._salted_hash(sa, month_str, prefix="p:")\n            rec = self.commuters.get(comm_id)\n            if rec is None:\n                self.commuters[comm_id] = {"days": [day_str], "last_day": day_str, "hits": 1}\n            else:\n                if day_str not in rec["days"]:\n                    rec["days"].append(day_str)\n                    if len(rec["days"]) > 31:\n                        rec["days"] = rec["days"][-31:]\n                rec["last_day"] = day_str\n                rec["hits"] += 1\n                self.commuters.move_to_end(comm_id)\n            while len(self.commuters) > MAX_COMMUTERS:\n                # Eintraege mit geringster Tagesanzahl zuerst verdraengen\n                victim = min(self.commuters.items(), key=lambda kv: (len(kv[1]["days"]), kv[1]["hits"]))[0]\n                self.commuters.pop(victim, None)\n\n        # Directed-Probe-PNL strikt RAM-only mit 15-Min.-TTL (NIEMALS Klartext-SSID persistieren!)\n        if ssid_str:\n            p_hash = self._salted_hash(ssid_str, day_str, prefix="pnl:")\n            ent = self._pnl_ram.get(p_hash)\n            if ent is None:\n                self._pnl_ram[p_hash] = {"hits": 1, "last_m": now_mono, "ch": ch}\n            else:\n                ent["hits"] += 1\n                ent["last_m"] = now_mono\n                ent["ch"] = ch\n                self._pnl_ram.move_to_end(p_hash)\n            while len(self._pnl_ram) > MAX_PNL_ENTRIES:\n                self._pnl_ram.popitem(last=False)\n\n    def _handle_deauth(self, ch: int | None, now_mono: float, now_dt: datetime.datetime) -> None:\n        self._deauth_ts.append(now_mono)\n        self._deauth_in_cur_bin += 1\n        self.deauth_hour_count += 1\n        cutoff = now_mono - DEAUTH_WINDOW_S\n        while self._deauth_ts and self._deauth_ts[0] < cutoff:\n            self._deauth_ts.popleft()\n\n        cur_count = len(self._deauth_ts)\n        threshold = max(12.0, 4.0 * self.deauth_ema)\n        if cur_count >= threshold and self._allow_cooldown("deauth_flood", now_mono, 120.0):\n            self.deauth_alerts += 1\n            self._record_event(\n                bucket="sicherheit",\n                severity="alarm",\n                event_type="deauth_flood",\n                summary=f"Deauth-/Disassoc-Ausreisser: {cur_count} Frames/30 s (Normalwert {self.deauth_ema:.1f}, Kanal {ch or \'?\'})",\n                details={"count_30s": cur_count, "ema": round(self.deauth_ema, 2), "channel": ch},\n                now_dt=now_dt,\n            )\n\n    def _handle_dfs_event(\n        self,\n        ap_ref: str,\n        old_ch: int | None,\n        new_ch,\n        reason: str,\n        now_mono: float,\n        now_dt: datetime.datetime,\n        day_str: str,\n    ) -> None:\n        key = f"dfs:{old_ch}->{new_ch}"\n        if not self._allow_cooldown(key, now_mono, 180.0):\n            return\n        self.dfs_hour_events += 1\n        self._record_event(\n            bucket="sicherheit",\n            severity="warn",\n            event_type="dfs_radar",\n            summary=f"5-GHz-DFS-Kanalwechsel (Radar/CSA): Kanal {old_ch} -> {new_ch}",\n            details={"old_channel": old_ch, "new_channel": new_ch, "reason": reason},\n            now_dt=now_dt,\n        )\n\n    def evaluate_blackout_jammer(\n        self,\n        now_mono: float | None = None,\n        now_dt: datetime.datetime | None = None,\n        active_window_s: float = 90.0,\n        baseline_window_s: float = 600.0,\n    ) -> dict:\n        """Blackout-vs.-Jammer-Kreuzcheck bei >= 60 % Einbruch der Baseline-APs."""\n        if now_mono is None:\n            now_mono = time.monotonic()\n        if now_dt is None:\n            now_dt = _now_berlin_dt()\n\n        with self._lock:\n            ref_2g = [k for k, (ts, b) in self._ap_last_mono.items() if b == "2g" and (now_mono - ts) <= baseline_window_s]\n            act_2g = [k for k in ref_2g if (now_mono - self._ap_last_mono[k][0]) <= active_window_s]\n            ref_all = [k for k, (ts, _) in self._ap_last_mono.items() if (now_mono - ts) <= baseline_window_s]\n            act_all = [k for k in ref_all if (now_mono - self._ap_last_mono[k][0]) <= active_window_s]\n\n            drop_2g = (1.0 - (len(act_2g) / len(ref_2g))) if len(ref_2g) >= 3 else 0.0\n            drop_all = (1.0 - (len(act_all) / len(ref_all))) if len(ref_all) >= 3 else 0.0\n\n            triggered = drop_2g >= 0.60 or drop_all >= 0.60\n            band_label = "MULTIBAND" if drop_all >= 0.60 and len(ref_all) > len(ref_2g) else "2,4 GHz"\n\n        if not triggered:\n            with self._lock:\n                self.blackout_jammer_state = "normal"\n                self.blackout_jammer_label = "Unauffaellig"\n            return {"state": "normal", "label": "Unauffaellig", "drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2)}\n\n        if callable(self.power_status_fn):\n            try:\n                pwr = self.power_status_fn() or {}\n            except Exception:\n                pwr = {"grid_ok": True, "source": "fallback"}\n        else:\n            pwr = _default_power_status(self.app_dir, self.db_path)\n\n        grid_ok = bool(pwr.get("grid_ok", True))\n        with self._lock:\n            if not grid_ok:\n                self.blackout_jammer_state = "blackout"\n                self.blackout_jammer_label = "[STROMAUSFALL-PLAUSIBEL]"\n                if self._allow_cooldown("bj:blackout", now_mono, 300.0):\n                    self._record_event(\n                        bucket="home_bnd",\n                        severity="warn",\n                        event_type="power_outage_plausible",\n                        summary=f"[STROMAUSFALL-PLAUSIBEL] AP-Einbruch {int(max(drop_2g, drop_all)*100)} % bei fehlendem Netzstrom",\n                        details={"drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2), "power": pwr},\n                        now_dt=now_dt,\n                    )\n            else:\n                self.blackout_jammer_state = "jammer"\n                self.blackout_jammer_label = f"[JAMMER-VERDACHT {band_label}]"\n                if self._allow_cooldown("bj:jammer", now_mono, 300.0):\n                    self._record_event(\n                        bucket="home_bnd",\n                        severity="alarm",\n                        event_type="jammer_suspect",\n                        summary=f"[JAMMER-VERDACHT {band_label}] AP-Einbruch {int(max(drop_2g, drop_all)*100)} % trotz Netzstrom",\n                        details={"drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2), "band": band_label},\n                        now_dt=now_dt,\n                    )\n            return {\n                "state": self.blackout_jammer_state,\n                "label": self.blackout_jammer_label,\n                "drop_2g": round(drop_2g, 2),\n                "drop_all": round(drop_all, 2),\n                "grid_ok": grid_ok,\n            }\n\n    def tick(self, now_mono: float | None = None, now_dt: datetime.datetime | None = None) -> None:\n        """Periodische Wartung (TTL-Bereinigung, Deauth-EMA, Stau, Sync zu Minute :17)."""\n        try:\n            if now_mono is None:\n                now_mono = time.monotonic()\n            if now_dt is None:\n                now_dt = _now_berlin_dt()\n\n            with self._lock:\n                # 1. PNL-RAM-TTL (15 Min.) strikt durchsetzen\n                pnl_cut = now_mono - PNL_TTL_S\n                expired_pnl = [k for k, v in self._pnl_ram.items() if v["last_m"] < pnl_cut]\n                for k in expired_pnl:\n                    self._pnl_ram.pop(k, None)\n\n                # 2. Verkehr-Fenster & Stau-Bewertung\n                tr_cut = now_mono - TRAFFIC_WINDOW_S\n                expired_c = [k for k, v in self._clients_window.items() if v["last_m"] < tr_cut]\n                for k in expired_c:\n                    self._clients_window.pop(k, None)\n                active_n = len(self._clients_window)\n                long_dwell = sum(\n                    1 for v in self._clients_window.values() if (v["last_m"] - v["first_m"]) >= STAU_DWELL_S\n                )\n                if active_n >= 15 or long_dwell >= 6:\n                    self.congestion_level = "stau"\n                elif active_n >= 6 or long_dwell >= 3:\n                    self.congestion_level = "maessig"\n                else:\n                    self.congestion_level = "ruhig"\n\n                # 3. BOS-Veraltung (30 Min.)\n                bos_cut = now_mono - 1800.0\n                for k in [k for k, v in self.bos_active.items() if v["last_mono"] < bos_cut]:\n                    self.bos_active.pop(k, None)\n\n                # 4. Adaptiver Deauth-EMA alle 30 s\n                if (now_mono - self._last_deauth_window_m) >= DEAUTH_WINDOW_S:\n                    # Nur normale Bins in Baseline-EMA einrechnen (Ausreisser kappen)\n                    sample = min(float(self._deauth_in_cur_bin), max(5.0, 2.0 * self.deauth_ema))\n                    self.deauth_ema = round(0.85 * self.deauth_ema + 0.15 * sample, 2)\n                    self._deauth_in_cur_bin = 0\n                    self._last_deauth_window_m = now_mono\n\n                cutoff_d = now_mono - DEAUTH_WINDOW_S\n                while self._deauth_ts and self._deauth_ts[0] < cutoff_d:\n                    self._deauth_ts.popleft()\n\n            self.evaluate_blackout_jammer(now_mono=now_mono, now_dt=now_dt)\n            self.maybe_sync(now_dt=now_dt, force=False)\n        except Exception:\n            pass\n\n    def maybe_sync(self, now_dt: datetime.datetime | None = None, force: bool = False) -> bool:\n        """Schreibt gebuendelt zu Minute :17 (oder bei force=True / SIGTERM) nach SQLite."""\n        try:\n            if now_dt is None:\n                now_dt = _now_berlin_dt()\n            hour_key = now_dt.strftime("%Y-%m-%dT%H")\n            if not force:\n                if now_dt.minute != SYNC_MINUTE:\n                    return False\n                if self._last_sync_hour_key == hour_key:\n                    return False\n\n            with self._lock:\n                baseline_batch = [\n                    dict(self.baseline[k]) for k in self._dirty_baseline if k in self.baseline\n                ]\n                self._dirty_baseline.clear()\n\n                events_batch = list(self._pending_events)\n                self._pending_events.clear()\n\n                commuters_repeat = sum(1 for v in self.commuters.values() if len(v["days"]) >= 2)\n                stats_row = (\n                    f"{hour_key}:00",\n                    len(self._traffic_hour_unique),\n                    len(self._traffic_hour_passers),\n                    commuters_repeat,\n                    len(self._traffic_hour_vehicles),\n                    len(self._traffic_hour_dashcams),\n                    1 if self.blackout_jammer_state == "jammer" else 0,\n                    int(self.deauth_hour_count),\n                    int(self.dfs_hour_events),\n                )\n                if not force:\n                    self._traffic_hour_unique.clear()\n                    self._traffic_hour_passers.clear()\n                    self._traffic_hour_vehicles.clear()\n                    self._traffic_hour_dashcams.clear()\n                    self.deauth_hour_count = 0\n                    self.dfs_hour_events = 0\n\n            ensure_wlan_tables(self.db_path)\n            con = sqlite3.connect(self.db_path, timeout=5.0)\n            try:\n                con.execute("PRAGMA busy_timeout=5000;")\n                for b in baseline_batch:\n                    con.execute(\n                        """\n                        INSERT INTO alfa_baseline\n                            (bssid_key, bucket, ssid_tag, channel, security, rssi_ema, first_ts, last_ts, seen_count)\n                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)\n                        ON CONFLICT(bssid_key) DO UPDATE SET\n                            bucket=excluded.bucket,\n                            ssid_tag=excluded.ssid_tag,\n                            channel=excluded.channel,\n                            security=excluded.security,\n                            rssi_ema=excluded.rssi_ema,\n                            last_ts=excluded.last_ts,\n                            seen_count=excluded.seen_count\n                        """,\n                        (\n                            b["bssid_key"],\n                            b["bucket"],\n                            b["ssid_tag"],\n                            b["channel"],\n                            b["security"],\n                            b["rssi_ema"],\n                            b["first_ts"],\n                            b["last_ts"],\n                            b["seen_count"],\n                        ),\n                    )\n\n                con.execute(\n                    """\n                    INSERT INTO alfa_traffic_stats\n                        (bucket_ts, unique_hashed, passers_by, commuters_repeat, vehicles_oui,\n                         dashcams_oui, jam_flag, deauth_count, dfs_events)\n                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)\n                    ON CONFLICT(bucket_ts) DO UPDATE SET\n                        unique_hashed=MAX(alfa_traffic_stats.unique_hashed, excluded.unique_hashed),\n                        passers_by=MAX(alfa_traffic_stats.passers_by, excluded.passers_by),\n                        commuters_repeat=MAX(alfa_traffic_stats.commuters_repeat, excluded.commuters_repeat),\n                        vehicles_oui=MAX(alfa_traffic_stats.vehicles_oui, excluded.vehicles_oui),\n                        dashcams_oui=MAX(alfa_traffic_stats.dashcams_oui, excluded.dashcams_oui),\n                        jam_flag=MAX(alfa_traffic_stats.jam_flag, excluded.jam_flag),\n                        deauth_count=MAX(alfa_traffic_stats.deauth_count, excluded.deauth_count),\n                        dfs_events=MAX(alfa_traffic_stats.dfs_events, excluded.dfs_events)\n                    """,\n                    stats_row,\n                )\n\n                for ev in events_batch:\n                    con.execute(\n                        """\n                        INSERT INTO alfa_events\n                            (ts_berlin, bucket, severity, event_type, summary, details_json)\n                        VALUES (?, ?, ?, ?, ?, ?)\n                        """,\n                        (\n                            ev["ts_berlin"],\n                            ev["bucket"],\n                            ev["severity"],\n                            ev["event_type"],\n                            ev["summary"],\n                            ev["details_json"],\n                        ),\n                    )\n                con.commit()\n            finally:\n                con.close()\n\n            with self._lock:\n                self._last_sync_hour_key = hour_key\n                self._last_sync_ts = now_dt.isoformat(timespec="seconds")\n                self.sync_count += 1\n            return True\n        except Exception:\n            return False\n\n    def flush(self, now_dt: datetime.datetime | None = None) -> bool:\n        """Sofortiger Write-Flush (fuer SIGTERM-Shutdown und Tests)."""\n        return self.maybe_sync(now_dt=now_dt, force=True)\n\n    def status_snapshot(self, now_mono: float | None = None) -> dict:\n        """Kompakter JSON-Snapshot fuer /run/prepper-alfa/status.json (streng klein)."""\n        if now_mono is None:\n            now_mono = time.monotonic()\n        with self._lock:\n            pnl_cut = now_mono - PNL_TTL_S\n            pnl_active = sum(1 for v in self._pnl_ram.values() if v["last_m"] >= pnl_cut)\n            home_bnd_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "home_bnd")\n            home_iot_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "home_iot")\n            neighbor_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "neighbor")\n            commuters_repeat = sum(1 for v in self.commuters.values() if len(v["days"]) >= 2)\n            top_commuters = [\n                {"id": k, "days": len(v["days"]), "last_day": v["last_day"], "hits": v["hits"]}\n                for k, v in sorted(\n                    self.commuters.items(),\n                    key=lambda kv: (len(kv[1]["days"]), kv[1]["hits"]),\n                    reverse=True,\n                )[:10]\n            ]\n            bos_list = [\n                {\n                    "vendor": v["vendor"],\n                    "channel": v["channel"],\n                    "rssi_dbm": v["rssi_dbm"],\n                    "last_ts": v["last_ts"],\n                }\n                for v in list(self.bos_active.values())[-8:]\n            ]\n            return {\n                "engine_version": VERSION,\n                "frames_processed": self.frames_processed,\n                "sync_minute": SYNC_MINUTE,\n                "last_sync_ts": self._last_sync_ts,\n                "sync_count": self.sync_count,\n                "home": {\n                    "home_bnd_count": home_bnd_cnt,\n                    "home_iot_count": home_iot_cnt,\n                    "neighbor_baseline_count": neighbor_cnt,\n                    "evil_twin_alerts": self.evil_twin_alerts,\n                    "blackout_jammer_state": self.blackout_jammer_state,\n                    "blackout_jammer_label": self.blackout_jammer_label,\n                },\n                "bos": {\n                    "active_count": len(self.bos_active),\n                    "hits_total": self.bos_hits_total,\n                    "recent": bos_list,\n                },\n                "verkehr": {\n                    "active_clients_5m": len(self._clients_window),\n                    "unique_hashed_hour": len(self._traffic_hour_unique),\n                    "passers_hour": len(self._traffic_hour_passers),\n                    "vehicles_oui_hour": len(self._traffic_hour_vehicles),\n                    "dashcams_oui_hour": len(self._traffic_hour_dashcams),\n                    "commuters_tracked": len(self.commuters),\n                    "commuters_repeat": commuters_repeat,\n                    "congestion_level": self.congestion_level,\n                    "top_commuters": top_commuters,\n                },\n                "sicherheit": {\n                    "deauth_30s": len(self._deauth_ts),\n                    "deauth_ema": round(self.deauth_ema, 2),\n                    "deauth_alerts": self.deauth_alerts,\n                    "pnl_ram_active": pnl_active,\n                    "pnl_ttl_min": int(PNL_TTL_S // 60),\n                    "dfs_events_hour": self.dfs_hour_events,\n                },\n                "recent_events": list(self._recent_events_ram)[:12],\n            }\n\n\ndef load_wlan_live(app_dir: str = DEFAULT_APP_DIR, status_path: str = DEFAULT_STATUS_PATH) -> dict:\n    """Liest /run/prepper-alfa/status.json + juengste SQLite-Eintraege fuer GET /api/drohnen/wlan."""\n    out = {\n        "ok": True,\n        "version": VERSION,\n        "scanner_state": "offline",\n        "ts": _now_berlin_dt().isoformat(timespec="seconds"),\n        "wlan": {\n            "engine_version": VERSION,\n            "sync_minute": SYNC_MINUTE,\n            "last_sync_ts": None,\n            "home": {\n                "home_bnd_count": 0,\n                "home_iot_count": 0,\n                "neighbor_baseline_count": 0,\n                "evil_twin_alerts": 0,\n                "blackout_jammer_state": "normal",\n                "blackout_jammer_label": "Unauffaellig",\n            },\n            "bos": {"active_count": 0, "hits_total": 0, "recent": []},\n            "verkehr": {\n                "active_clients_5m": 0,\n                "unique_hashed_hour": 0,\n                "passers_hour": 0,\n                "vehicles_oui_hour": 0,\n                "dashcams_oui_hour": 0,\n                "commuters_tracked": 0,\n                "commuters_repeat": 0,\n                "congestion_level": "ruhig",\n                "top_commuters": [],\n            },\n            "sicherheit": {\n                "deauth_30s": 0,\n                "deauth_ema": 1.0,\n                "deauth_alerts": 0,\n                "pnl_ram_active": 0,\n                "pnl_ttl_min": 15,\n                "dfs_events_hour": 0,\n            },\n            "recent_events": [],\n        },\n        "db_events": [],\n        "db_stats": [],\n        "db_baseline_count": 0,\n    }\n    try:\n        if os.path.isfile(status_path):\n            with open(status_path, "r", encoding="utf-8") as fh:\n                st = json.load(fh)\n            if isinstance(st, dict):\n                out["scanner_state"] = str(st.get("state") or "unknown")\n                if st.get("ts"):\n                    out["ts"] = str(st["ts"])\n                if isinstance(st.get("wlan"), dict):\n                    out["wlan"] = st["wlan"]\n    except Exception:\n        pass\n\n    db_path = os.path.join(app_dir, "lagezentrum.db")\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                tables = {\n                    r[0]\n                    for r in con.execute(\n                        "SELECT name FROM sqlite_master WHERE type=\'table\' "\n                        "AND name IN (\'alfa_baseline\',\'alfa_traffic_stats\',\'alfa_events\')"\n                    ).fetchall()\n                }\n                if "alfa_baseline" in tables:\n                    row = con.execute("SELECT COUNT(*) FROM alfa_baseline").fetchone()\n                    out["db_baseline_count"] = int(row[0]) if row else 0\n                if "alfa_events" in tables:\n                    rows = con.execute(\n                        "SELECT id, ts_berlin, bucket, severity, event_type, summary "\n                        "FROM alfa_events ORDER BY id DESC LIMIT 30"\n                    ).fetchall()\n                    out["db_events"] = [\n                        {\n                            "id": r[0],\n                            "ts_berlin": r[1],\n                            "bucket": r[2],\n                            "severity": r[3],\n                            "event_type": r[4],\n                            "summary": r[5],\n                        }\n                        for r in rows\n                    ]\n                if "alfa_traffic_stats" in tables:\n                    rows = con.execute(\n                        "SELECT bucket_ts, unique_hashed, passers_by, commuters_repeat, "\n                        "vehicles_oui, dashcams_oui, jam_flag, deauth_count, dfs_events "\n                        "FROM alfa_traffic_stats ORDER BY bucket_ts DESC LIMIT 24"\n                    ).fetchall()\n                    out["db_stats"] = [\n                        {\n                            "bucket_ts": r[0],\n                            "unique_hashed": r[1],\n                            "passers_by": r[2],\n                            "commuters_repeat": r[3],\n                            "vehicles_oui": r[4],\n                            "dashcams_oui": r[5],\n                            "jam_flag": r[6],\n                            "deauth_count": r[7],\n                            "dfs_events": r[8],\n                        }\n                        for r in rows\n                    ]\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    return out\n\n\ndef export_wlan_chronik(db_path: str, fmt: str = "json", limit: int = 500) -> tuple[str, str, str]:\n    """Exportiert datensparsame Chronik (alfa_events + alfa_traffic_stats) als CSV oder JSON.\n    Rueckgabe: (content_str, mime_type, filename).\n    """\n    fmt_l = str(fmt or "json").strip().lower()\n    if fmt_l not in ("csv", "json"):\n        fmt_l = "json"\n    lim = max(1, min(5000, int(limit or 500)))\n    events = []\n    stats = []\n\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                tables = {\n                    r[0]\n                    for r in con.execute(\n                        "SELECT name FROM sqlite_master WHERE type=\'table\' "\n                        "AND name IN (\'alfa_traffic_stats\',\'alfa_events\')"\n                    ).fetchall()\n                }\n                if "alfa_events" in tables:\n                    for r in con.execute(\n                        "SELECT id, ts_berlin, bucket, severity, event_type, summary, details_json "\n                        "FROM alfa_events ORDER BY id DESC LIMIT ?",\n                        (lim,),\n                    ).fetchall():\n                        events.append({\n                            "id": r[0],\n                            "ts_berlin": r[1],\n                            "bucket": r[2],\n                            "severity": r[3],\n                            "event_type": r[4],\n                            "summary": r[5],\n                            "details_json": r[6],\n                        })\n                if "alfa_traffic_stats" in tables:\n                    for r in con.execute(\n                        "SELECT bucket_ts, unique_hashed, passers_by, commuters_repeat, "\n                        "vehicles_oui, dashcams_oui, jam_flag, deauth_count, dfs_events "\n                        "FROM alfa_traffic_stats ORDER BY bucket_ts DESC LIMIT ?",\n                        (lim,),\n                    ).fetchall():\n                        stats.append({\n                            "bucket_ts": r[0],\n                            "unique_hashed": r[1],\n                            "passers_by": r[2],\n                            "commuters_repeat": r[3],\n                            "vehicles_oui": r[4],\n                            "dashcams_oui": r[5],\n                            "jam_flag": r[6],\n                            "deauth_count": r[7],\n                            "dfs_events": r[8],\n                        })\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    stamp = _now_berlin_dt().strftime("%Y%m%d-%H%M")\n    if fmt_l == "csv":\n        buf = io.StringIO()\n        w = csv.writer(buf, delimiter=";", lineterminator="\\n")\n        w.writerow(["typ", "zeit_berlin", "topf", "stufe", "ereignis", "zusammenfassung", "details"])\n        for ev in events:\n            w.writerow([\n                "event",\n                ev["ts_berlin"],\n                ev["bucket"],\n                ev["severity"],\n                ev["event_type"],\n                ev["summary"],\n                ev["details_json"],\n            ])\n        for st in stats:\n            w.writerow([\n                "stats",\n                st["bucket_ts"],\n                "verkehr",\n                "warn" if st["jam_flag"] else "info",\n                "stundensumme",\n                f"unique={st[\'unique_hashed\']},passanten={st[\'passers_by\']},pendler={st[\'commuters_repeat\']},"\n                f"kfz={st[\'vehicles_oui\']},dashcam={st[\'dashcams_oui\']},deauth={st[\'deauth_count\']},dfs={st[\'dfs_events\']}",\n                json.dumps(st, ensure_ascii=False, separators=(",", ":")),\n            ])\n        return buf.getvalue(), "text/csv; charset=utf-8", f"alfa-wlan-chronik-{stamp}.csv"\n\n    payload = {\n        "version": VERSION,\n        "exported_berlin": _now_berlin_dt().isoformat(timespec="seconds"),\n        "privacy_note": "Nur aggregierte Zaehler, gesalzene Kurz-Hashes und eigene Heim-Tags; keine fremden Klartext-MACs/SSIDs.",\n        "events": events,\n        "traffic_stats": stats,\n    }\n    raw = json.dumps(payload, ensure_ascii=False, indent=2)\n    return raw, "application/json; charset=utf-8", f"alfa-wlan-chronik-{stamp}.json"\n'

# =============================================================================
# 2. Idempotente Patch-Funktionen
# =============================================================================
DASHBOARD_ALFA_S4_BLOCK = r'''
# ===== alfaWlanUi (alfa-stufe4): GET /api/drohnen/wlan & GET /api/drohnen/wlan/export =====
try:
    import os as _aw4_os

    _AW4_APP_DIR = _aw4_os.path.dirname(_aw4_os.path.abspath(__file__))
    _AW4_DB_PATH = _aw4_os.path.join(_AW4_APP_DIR, "lagezentrum.db")
    _AW4_STATUS_PATH = "/run/prepper-alfa/status.json"

    def _aw4_api_wlan_live():
        from flask import jsonify
        try:
            import alfa_wlan as _aw
            return jsonify(_aw.load_wlan_live(_AW4_APP_DIR, _AW4_STATUS_PATH))
        except Exception as exc:
            return jsonify({"ok": False, "version": "alfa-stufe4", "error": type(exc).__name__}), 500

    def _aw4_api_wlan_export():
        from flask import Response, request
        try:
            import alfa_wlan as _aw
            fmt = (request.args.get("fmt") or "json").strip().lower()
            if fmt not in ("csv", "json"):
                fmt = "json"
            lim_raw = request.args.get("limit", "500")
            try:
                lim = max(1, min(5000, int(lim_raw)))
            except Exception:
                lim = 500
            body, mime, fname = _aw.export_wlan_chronik(_AW4_DB_PATH, fmt=fmt, limit=lim)
            resp = Response(body.encode("utf-8"), mimetype=mime)
            resp.headers["Content-Disposition"] = f'attachment; filename="{fname}"'
            resp.headers["Cache-Control"] = "no-store"
            return resp
        except Exception as exc:
            return Response(f"Export-Fehler: {type(exc).__name__}", status=500, mimetype="text/plain")

    if "app" in globals() and hasattr(app, "add_url_rule"):
        _aw4_existing = {r.rule for r in app.url_map.iter_rules()}
        if "/api/drohnen/wlan" not in _aw4_existing:
            app.add_url_rule("/api/drohnen/wlan", endpoint="aw4_api_wlan_live", view_func=_aw4_api_wlan_live, methods=["GET"])
        if "/api/drohnen/wlan/export" not in _aw4_existing:
            app.add_url_rule("/api/drohnen/wlan/export", endpoint="aw4_api_wlan_export", view_func=_aw4_api_wlan_export, methods=["GET"])
except Exception as _aw4_exc:
    try:
        print("alfaWlanUi init warn:", type(_aw4_exc).__name__, _aw4_exc)
    except Exception:
        pass
# ===== /alfaWlanUi (alfa-stufe4) =====
'''

DROHNEN_WLAN_CARDS_HTML = r"""
            # ===== alfa-stufe4: 4-Toepfe-WLAN-Kacheln (1 Rahmen pro Kachel, keine Kachel-in-Kachel) =====
            '<div class="card" id="drWlanHomeCard">'
            '<h2><span>🏠 Topf 1 · Heim-WLAN &amp; Jammer-Check</span><span class="dr-badge dr-ok" id="drWlanHomeBadge">Unauffaellig</span></h2>'
            '<div id="drWlanHomeAlert" class="dr-fault" style="display:none"></div>'
            '<div class="dr-wlan-body">'
            '<div class="dr-grid">'
            '<div><span class="dr-muted">Heim (BND)</span><br><b id="drWhBnd">0</b></div>'
            '<div><span class="dr-muted">Heim-IoT</span><br><b id="drWhIot">0</b></div>'
            '<div><span class="dr-muted">Nachbar-Baseline</span><br><b id="drWhNb">0</b></div>'
            '<div><span class="dr-muted">Evil-Twin-Alarme</span><br><b id="drWhEt">0</b></div>'
            '<div><span class="dr-muted">Blackout/Jammer</span><br><b id="drWhBj">Unauffaellig</b></div>'
            '<div><span class="dr-muted">DB-Sync (:17)</span><br><b id="drWhSync">–</b></div>'
            '</div>'
            '</div></div>'

            '<div class="card" id="drWlanBosCard">'
            '<h2><span>🚒 Topf 2 · BOS &amp; Behoerden-Router</span><span class="dr-badge" id="drWlanBosBadge">0 aktiv</span></h2>'
            '<div class="dr-wlan-body">'
            '<div class="dr-muted" style="margin-bottom:6px">Erkannte Fahrzeug-/Industrie-Router (nur Hersteller, Kanal, Pegel; gesamt: <b id="drWbTotal">0</b>)</div>'
            '<table class="dr-tbl"><thead><tr><th>Hersteller</th><th>Kanal</th><th>Pegel</th><th>Zuletzt</th></tr></thead>'
            '<tbody id="drWbBody"><tr><td colspan="4" class="dr-muted">Aktuell keine BOS-Router erkannt.</td></tr></tbody></table>'
            '</div></div>'

            '<div class="card" id="drWlanVerkehrCard">'
            '<h2><span>🚗 Topf 3 · Verkehr, Stau &amp; Pendler</span><span class="dr-badge" id="drWlanVerkehrBadge">ruhig</span></h2>'
            '<div class="dr-wlan-body">'
            '<div class="dr-grid">'
            '<div><span class="dr-muted">Aktiv (5 Min.)</span><br><b id="drWvAct">0</b></div>'
            '<div><span class="dr-muted">Passanten (Std.)</span><br><b id="drWvPass">0</b></div>'
            '<div><span class="dr-muted">Kfz-Infotainment</span><br><b id="drWvVeh">0</b></div>'
            '<div><span class="dr-muted">Dashcams</span><br><b id="drWvDash">0</b></div>'
            '<div><span class="dr-muted">Wiederkehrer (Top-50)</span><br><b id="drWvComm">0</b></div>'
            '<div><span class="dr-muted">Verkehrslage</span><br><b id="drWvCong">ruhig</b></div>'
            '</div>'
            '<hr style="border:0;border-top:1px solid #334155;margin:10px 0">'
            '<div class="dr-muted" style="margin-bottom:4px">Gehashte Wiederkehrer (nur Kurz-Hash &amp; Tage, nie Klartext-MAC)</div>'
            '<div id="drWvTop" class="dr-muted">Keine wiederkehrenden Passanten im Fenster.</div>'
            '</div></div>'

            '<div class="card" id="drWlanSicherheitCard">'
            '<h2><span>🛡️ Topf 4 · Sicherheit, Spektrum &amp; Chronik</span><span class="dr-badge dr-ok" id="drWlanSichBadge">OK</span></h2>'
            '<div id="drWlanSichAlert" class="dr-fault" style="display:none"></div>'
            '<div class="dr-wlan-body">'
            '<div class="dr-grid">'
            '<div><span class="dr-muted">Deauth (30 s)</span><br><b id="drWsDeauth">0</b></div>'
            '<div><span class="dr-muted">Deauth-EMA</span><br><b id="drWsEma">1.0</b></div>'
            '<div><span class="dr-muted">Deauth-Alarme</span><br><b id="drWsDAl">0</b></div>'
            '<div><span class="dr-muted">Probe-PNL (RAM 15m)</span><br><b id="drWsPnl">0</b></div>'
            '<div><span class="dr-muted">5-GHz DFS-Radar</span><br><b id="drWsDfs">0</b></div>'
            '</div>'
            '<hr style="border:0;border-top:1px solid #334155;margin:10px 0">'
            '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px">'
            '<a class="dr-btn" id="drBtnExportCsv" href="/api/drohnen/wlan/export?fmt=csv" download>Export Chronik CSV</a>'
            '<a class="dr-btn" id="drBtnExportJson" href="/api/drohnen/wlan/export?fmt=json" download>Export Chronik JSON</a>'
            '</div>'
            '<table class="dr-tbl"><thead><tr><th>Zeit</th><th>Topf</th><th>Stufe</th><th>Ereignis</th></tr></thead>'
            '<tbody id="drWsEvents"><tr><td colspan="4" class="dr-muted">Noch keine Chronik-Eintraege.</td></tr></tbody></table>'
            '</div></div>'
            # ===== /alfa-stufe4 =====
"""

DROHNEN_WLAN_JS = r"""
(function(){
  "use strict";
  function esc4(s){
    return String(s == null ? "" : s)
      .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
      .replace(/"/g,"&quot;").replace(/'/g,"&#39;");
  }
  function setT(id, val){
    var el = document.getElementById(id);
    if(el) el.textContent = String(val == null ? "–" : val);
  }
  function renderWlan(d){
    try{
      var w = (d && d.wlan) || {};
      var h = w.home || {};
      var b = w.bos || {};
      var v = w.verkehr || {};
      var s = w.sicherheit || {};

      setT("drWhBnd", h.home_bnd_count != null ? h.home_bnd_count : 0);
      setT("drWhIot", h.home_iot_count != null ? h.home_iot_count : 0);
      setT("drWhNb", h.neighbor_baseline_count != null ? h.neighbor_baseline_count : 0);
      setT("drWhEt", h.evil_twin_alerts != null ? h.evil_twin_alerts : 0);
      setT("drWhBj", h.blackout_jammer_label || "Unauffaellig");
      setT("drWhSync", w.last_sync_ts ? String(w.last_sync_ts).slice(11, 19) : "Minute :17");

      var hBadge = document.getElementById("drWlanHomeBadge");
      var hAlert = document.getElementById("drWlanHomeAlert");
      var bjState = String(h.blackout_jammer_state || "normal");
      var etCnt = Number(h.evil_twin_alerts || 0);
      if(hBadge){
        if(bjState === "jammer" || etCnt > 0){
          hBadge.className = "dr-badge dr-err";
          hBadge.textContent = bjState === "jammer" ? h.blackout_jammer_label : ("! Evil-Twin (" + etCnt + ")");
        }else if(bjState === "blackout"){
          hBadge.className = "dr-badge dr-warn";
          hBadge.textContent = h.blackout_jammer_label || "[STROMAUSFALL-PLAUSIBEL]";
        }else{
          hBadge.className = "dr-badge dr-ok";
          hBadge.textContent = "Unauffaellig";
        }
      }
      if(hAlert){
        if(bjState !== "normal" || etCnt > 0){
          hAlert.style.display = "block";
          hAlert.textContent = "! Hinweis Topf 1: " + (h.blackout_jammer_label || "") + (etCnt > 0 ? (" · Evil-Twin-Alarme: " + etCnt) : "");
        }else{
          hAlert.style.display = "none";
        }
      }

      setT("drWbTotal", b.hits_total != null ? b.hits_total : 0);
      setT("drWlanBosBadge", String(b.active_count != null ? b.active_count : 0) + " aktiv");
      var wbBody = document.getElementById("drWbBody");
      var bosList = Array.isArray(b.recent) ? b.recent : [];
      if(wbBody){
        if(!bosList.length){
          wbBody.innerHTML = '<tr><td colspan="4" class="dr-muted">Aktuell keine BOS-Router erkannt.</td></tr>';
        }else{
          var rws = [];
          for(var i=0;i<bosList.length;i++){
            var it = bosList[i];
            rws.push("<tr><td>" + esc4(it.vendor) + "</td><td>K" + esc4(it.channel != null ? it.channel : "?") + "</td><td>" +
              (it.rssi_dbm != null ? (esc4(it.rssi_dbm) + " dBm") : "–") + "</td><td>" + esc4(String(it.last_ts || "").slice(11, 19)) + "</td></tr>");
          }
          wbBody.innerHTML = rws.join("");
        }
      }

      setT("drWvAct", v.active_clients_5m != null ? v.active_clients_5m : 0);
      setT("drWvPass", v.passers_hour != null ? v.passers_hour : 0);
      setT("drWvVeh", v.vehicles_oui_hour != null ? v.vehicles_oui_hour : 0);
      setT("drWvDash", v.dashcams_oui_hour != null ? v.dashcams_oui_hour : 0);
      setT("drWvComm", String(v.commuters_repeat != null ? v.commuters_repeat : 0) + " / " + String(v.commuters_tracked != null ? v.commuters_tracked : 0));
      var cong = String(v.congestion_level || "ruhig");
      setT("drWvCong", cong);
      var vBadge = document.getElementById("drWlanVerkehrBadge");
      if(vBadge){
        vBadge.className = "dr-badge " + (cong === "stau" ? "dr-warn" : (cong === "maessig" ? "" : "dr-ok"));
        vBadge.textContent = cong;
      }
      var topEl = document.getElementById("drWvTop");
      var topC = Array.isArray(v.top_commuters) ? v.top_commuters : [];
      if(topEl){
        if(!topC.length){
          topEl.textContent = "Keine wiederkehrenden Passanten im Fenster.";
        }else{
          var chips = [];
          for(var j=0;j<topC.length;j++){
            chips.push(esc4(topC[j].id) + " (" + esc4(topC[j].days) + "T)");
          }
          topEl.innerHTML = chips.join(" · ");
        }
      }

      setT("drWsDeauth", s.deauth_30s != null ? s.deauth_30s : 0);
      setT("drWsEma", s.deauth_ema != null ? Number(s.deauth_ema).toFixed(1) : "1.0");
      setT("drWsDAl", s.deauth_alerts != null ? s.deauth_alerts : 0);
      setT("drWsPnl", s.pnl_ram_active != null ? s.pnl_ram_active : 0);
      setT("drWsDfs", s.dfs_events_hour != null ? s.dfs_events_hour : 0);

      var sBadge = document.getElementById("drWlanSichBadge");
      var sAlert = document.getElementById("drWlanSichAlert");
      var dAl = Number(s.deauth_alerts || 0);
      var dfsN = Number(s.dfs_events_hour || 0);
      if(sBadge){
        if(dAl > 0){
          sBadge.className = "dr-badge dr-err";
          sBadge.textContent = "! Deauth (" + dAl + ")";
        }else if(dfsN > 0){
          sBadge.className = "dr-badge dr-warn";
          sBadge.textContent = "DFS (" + dfsN + ")";
        }else{
          sBadge.className = "dr-badge dr-ok";
          sBadge.textContent = "OK";
        }
      }
      if(sAlert){
        if(dAl > 0 || dfsN > 0){
          sAlert.style.display = "block";
          sAlert.textContent = "! Spektrum-Hinweis: Deauth-Alarme=" + dAl + ", 5-GHz-DFS=" + dfsN;
        }else{
          sAlert.style.display = "none";
        }
      }

      var evBody = document.getElementById("drWsEvents");
      var evList = (Array.isArray(d && d.db_events) && d.db_events.length) ? d.db_events : (Array.isArray(w.recent_events) ? w.recent_events : []);
      if(evBody){
        if(!evList.length){
          evBody.innerHTML = '<tr><td colspan="4" class="dr-muted">Noch keine Chronik-Eintraege.</td></tr>';
        }else{
          var er = [];
          for(var k=0;k<Math.min(15, evList.length);k++){
            var e = evList[k];
            er.push("<tr><td>" + esc4(String(e.ts_berlin || "").slice(11, 19)) + "</td><td>" + esc4(e.bucket) +
              "</td><td>" + esc4(e.severity) + "</td><td>" + esc4(e.summary) + "</td></tr>");
          }
          evBody.innerHTML = er.join("");
        }
      }
    }catch(_e){}
  }
  function pollWlan(){
    fetch("/api/drohnen/wlan", {cache: "no-store"})
      .then(function(r){ return r.ok ? r.json() : null; })
      .then(function(d){ if(d) renderWlan(d); })
      .catch(function(){});
  }
  pollWlan();
  setInterval(pollWlan, 5000);
})();
"""


def patch_alfa_scanner_py(text: str) -> str:
    """Bindet alfa_wlan.WlanEngine idempotent in alfa_scanner.py ein (alfa-stufe4)."""
    if "alfa-stufe4" in text and "self.wlan_engine" in text:
        return text

    out = text

    # 1. VERSION auf alfa-stufe4 setzen
    out = re.sub(r'VERSION\s*=\s*"alfa-stufe[0-9]+"', 'VERSION = "alfa-stufe4"', out, count=1)

    # 2. WlanEngine importieren
    if "from alfa_wlan import WlanEngine" not in out:
        imp_anchor = "except Exception:\n    DroneEngine = None"
        imp_add = (
            imp_anchor
            + "\n\ntry:  # alfa-stufe4\n"
            + "    from alfa_wlan import WlanEngine, freq_to_channel as _wlan_freq_to_ch\n"
            + "except Exception:\n"
            + "    WlanEngine = None\n"
            + "    _wlan_freq_to_ch = None"
        )
        if imp_anchor in out:
            out = out.replace(imp_anchor, imp_add, 1)
        else:
            out = "try:  # alfa-stufe4\n    from alfa_wlan import WlanEngine, freq_to_channel as _wlan_freq_to_ch\nexcept Exception:\n    WlanEngine = None\n    _wlan_freq_to_ch = None\n" + out

    # 3. parse_mgt_frame um security, csa_new_channel, channel erweitern
    if '"csa_new_channel":' not in out:
        anchor_vars = "        nan_body = None"
        repl_vars = (
            "        nan_body = None\n"
            "        csa_new_channel = None\n"
            "        security = ''\n"
            "        ds_channel = None\n"
            "        if subtype in ('beacon', 'probe_resp') and len(pkt) >= rt_len + 36:\n"
            "            cap = struct.unpack_from('<H', pkt, rt_len + 34)[0]\n"
            "            security = 'wep' if (cap & 0x0010) else 'open'"
        )
        if anchor_vars in out:
            out = out.replace(anchor_vars, repl_vars, 1)

        anchor_ie = "                elif tag == 221 and tlen >= 3:"
        repl_ie = (
            "                elif tag == 3 and tlen >= 1:\n"
            "                    ds_channel = val[0]\n"
            "                elif tag == 37 and tlen >= 3:\n"
            "                    csa_new_channel = val[1]\n"
            "                elif tag == 60 and tlen >= 4:\n"
            "                    csa_new_channel = val[2]\n"
            "                elif tag == 48:\n"
            "                    security = 'wpa2'\n"
            "                elif tag == 221 and tlen >= 3:\n"
            "                    if tlen >= 4 and val[:4] == b'\\x00\\x50\\xf2\\x01' and security != 'wpa2':\n"
            "                        security = 'wpa'"
        )
        if anchor_ie in out:
            out = out.replace(anchor_ie, repl_ie, 1)

        anchor_act = '        elif subtype == "action_nan":\n            body = pkt[rt_len + 24 :]'
        repl_act = (
            anchor_act
            + "\n            if len(body) >= 5 and body[0] == 0x00 and body[1] == 0x04:\n"
            + "                csa_new_channel = body[3]"
        )
        if anchor_act in out:
            out = out.replace(anchor_act, repl_act, 1)

        anchor_ret = '            "nan_body": nan_body,\n        }'
        repl_ret = (
            '            "nan_body": nan_body,\n'
            '            "channel": ds_channel if ds_channel is not None else (_wlan_freq_to_ch(freq_mhz) if _wlan_freq_to_ch else None),\n'
            '            "security": security,\n'
            '            "csa_new_channel": csa_new_channel,\n'
            '        }'
        )
        if anchor_ret in out:
            out = out.replace(anchor_ret, repl_ret, 1)

    # 4. AlfaScanner.__init__ um wlan_engine erweitern
    if "wlan_engine=None" not in out:
        out = out.replace(
            "        drone_engine=None,\n    ):",
            "        drone_engine=None,\n        wlan_engine=None,\n    ):",
            1,
        )
        anchor_de = "        else:\n            self.drone_engine = None"
        repl_de = (
            anchor_de
            + "\n        if wlan_engine is not None:\n"
            + "            self.wlan_engine = wlan_engine\n"
            + "        elif WlanEngine is not None:\n"
            + "            try:\n"
            + "                self.wlan_engine = WlanEngine(app_dir=self.app_dir)\n"
            + "            except Exception:\n"
            + "                self.wlan_engine = None\n"
            + "        else:\n"
            + "            self.wlan_engine = None"
        )
        if anchor_de in out:
            out = out.replace(anchor_de, repl_de, 1)

    # 5. ingest_frame: wlan_engine.process_frame aufrufen
    if "self.wlan_engine.process_frame" not in out:
        anchor_ing = (
            "        if self.drone_engine is not None:\n"
            "            try:\n"
            "                self.drone_engine.process_frame(frame, now=now_mono)\n"
            "            except Exception:\n"
            "                pass"
        )
        repl_ing = (
            anchor_ing
            + "\n\n        if self.wlan_engine is not None:\n"
            + "            try:\n"
            + "                self.wlan_engine.process_frame(frame, now_mono=now_mono)\n"
            + "            except Exception:\n"
            + "                pass"
        )
        if anchor_ing in out:
            out = out.replace(anchor_ing, repl_ing, 1)

    # 6. build_status: wlan-Objekt ergaenzen
    if '"wlan":' not in out:
        anchor_st = (
            '                    else {"engine_version": VERSION, "active_count": 0, "active": [], "stats": {}}\n'
            '                ),\n'
            '            }'
        )
        repl_st = (
            '                    else {"engine_version": VERSION, "active_count": 0, "active": [], "stats": {}}\n'
            '                ),\n'
            '                "wlan": (\n'
            '                    self.wlan_engine.status_snapshot(now_mono=time.monotonic())\n'
            '                    if self.wlan_engine is not None\n'
            '                    else {"engine_version": VERSION}\n'
            '                ),\n'
            '            }'
        )
        if anchor_st in out:
            out = out.replace(anchor_st, repl_st, 1)

    # 7. write_status: wlan_engine.tick() aufrufen
    if "self.wlan_engine.tick" not in out:
        anchor_ws = (
            "            if self.drone_engine is not None:\n"
            "                try:\n"
            "                    self.drone_engine.tick(now=time.monotonic())\n"
            "                except Exception:\n"
            "                    pass"
        )
        repl_ws = (
            anchor_ws
            + "\n            if self.wlan_engine is not None:\n"
            + "                try:\n"
            + "                    self.wlan_engine.tick(now_mono=time.monotonic())\n"
            + "                except Exception:\n"
            + "                    pass"
        )
        if anchor_ws in out:
            out = out.replace(anchor_ws, repl_ws, 1)

    # 8. flush_open_tracks: wlan_engine.flush() bei SIGTERM
    if "self.wlan_engine.flush" not in out:
        anchor_fl = (
            "        if self.drone_engine is not None:\n"
            "            try:\n"
            "                self.drone_engine.flush_open_tracks()\n"
            "            except Exception:\n"
            "                pass"
        )
        repl_fl = (
            anchor_fl
            + "\n        if self.wlan_engine is not None:\n"
            + "            try:\n"
            + "                self.wlan_engine.flush()\n"
            + "            except Exception:\n"
            + "                pass"
        )
        if anchor_fl in out:
            out = out.replace(anchor_fl, repl_fl, 1)

    return out


def patch_drohnen_page_py(text: str) -> str:
    """Fuegt die 4 einklappbaren 4-Toepfe-WLAN-Kacheln + Chronik-Export idempotent in drohnen_page.py ein."""
    if "drWlanHomeCard" in text and "drWlanJs" in text:
        return text

    out = text

    if "_WLAN_JS = " not in out:
        anchor_def = "def render_page("
        idx = out.find(anchor_def)
        if idx == -1:
            raise RuntimeError("Anker 'def render_page(' in drohnen_page.py nicht gefunden")
        out = out[:idx] + f"_WLAN_JS = {DROHNEN_WLAN_JS!r}\n\n\n" + out[idx:]

    anchor_arch = (
        "            '<div id=\"drArchivList\"><div class=\"dr-muted\">Lade Archiv…</div></div>'\n"
        "            '</div>'"
    )
    if anchor_arch not in out:
        raise RuntimeError("Anker drArchivCard in drohnen_page.py nicht gefunden")
    out = out.replace(anchor_arch, anchor_arch + "\n" + DROHNEN_WLAN_CARDS_HTML, 1)

    anchor_js = "            f'<script id=\"drJs\">{_PAGE_JS}</script>'"
    if anchor_js not in out:
        raise RuntimeError("Anker drJs in drohnen_page.py nicht gefunden")
    out = out.replace(
        anchor_js,
        anchor_js + "\n            f'<script id=\"drWlanJs\">{_WLAN_JS}</script>'",
        1,
    )

    return out


def patch_zusatzinfo_py(text: str) -> str:
    """Registriert drohnen.wlan_home/bos/verkehr/sicherheit idempotent in zusatzinfo.py."""
    if "drohnen.wlan_home" in text and "drohnen.wlan_sicherheit" in text:
        return text

    out = text
    # RULES["/drohnen"] um die 4 WLAN-Kacheln erweitern (inkl. Ausrufezeichen-Einklappbarkeit)
    anchor_r = '_r("drohnen.archiv", ["#drArchivList"], keep=[], kopf=_C + "h2", id="drArchivCard"),'
    if anchor_r not in out:
        raise RuntimeError("Anker drohnen.archiv in zusatzinfo.py nicht gefunden (Stufe 3 Voraussetzung)")
    ins = (
        anchor_r
        + '\n        _r("drohnen.wlan_home", [".dr-wlan-body"], keep=[], q=["#drWlanHomeAlert"], kopf=_C + "h2", id="drWlanHomeCard"),  # alfa-stufe4'
        + '\n        _r("drohnen.wlan_bos", [".dr-wlan-body"], keep=[], kopf=_C + "h2", id="drWlanBosCard"),'
        + '\n        _r("drohnen.wlan_verkehr", [".dr-wlan-body"], keep=[], kopf=_C + "h2", id="drWlanVerkehrCard"),'
        + '\n        _r("drohnen.wlan_sicherheit", [".dr-wlan-body"], keep=[], q=["#drWlanSichAlert"], kopf=_C + "h2", id="drWlanSicherheitCard"),'
    )
    out = out.replace(anchor_r, ins, 1)
    return out


def patch_dashboard_py(text: str) -> str:
    """Fuegt alfaWlanUi (alfa-stufe4) ZWINGEND vor Top-Level '\\nif __name__ == "__main__":' ein."""
    if "# ===== alfaWlanUi (alfa-stufe4)" in text:
        return text
    anchor = '\nif __name__ == "__main__":'
    pos = text.rfind(anchor)
    if pos == -1:
        raise RuntimeError('Top-Level Anker \'\\nif __name__ == "__main__":\' in dashboard.py nicht gefunden')
    return text[:pos] + "\n" + DASHBOARD_ALFA_S4_BLOCK + text[pos:]


def patch_fullcheck_sh(text: str, dash_sha16: str, dash_bytes: int, zusatz_sha16: str = "", zusatz_bytes: int = 0) -> str:
    """Aktualisiert DASH_SHA16/DASH_BYTES (und optional ZUSATZ_SHA16/ZUSATZ_BYTES) in fullcheck.sh."""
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
# 3. Hilfsfunktionen: Datei-IO, fullcheck-Suche, Port, Backup, Rollback, Health
# =============================================================================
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
        if os.geteuid() != 0:
            return
        pw = pwd.getpwnam("fmg")
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _atomic_write_text(path: str, content: str, mode: int = 0o644) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _find_fullcheck(app_dir: str) -> str:
    """Sucht fullcheck.sh zuerst im Elternverzeichnis (/home/fmg/fullcheck.sh), dann in app_dir."""
    parent = os.path.dirname(os.path.abspath(app_dir))
    candidates = [
        os.path.join(parent, "fullcheck.sh"),
        "/home/fmg/fullcheck.sh",
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    raise RuntimeError(f"fullcheck.sh nicht gefunden (geprueft: {', '.join(candidates)})")


def _read_dashboard_port(app_dir: str) -> int:
    """Liest PORT=<Zahl> aus config.py (Default 5000, nie 8000/8080)."""
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\s*PORT\s*=\s*([0-9]+)\b", line)
                    if m:
                        p = int(m.group(1))
                        if p not in (8000, 8080) and 1 <= p <= 65535:
                            return p
    except Exception:
        pass
    return 5000


def _http_get_status(url: str, timeout: float = 25.0) -> tuple[int, bytes, dict]:
    """Liest bis zu 2 MB (nie 64 KB!) und faengt HTTPError sauber ab."""
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-alfa-stufe4-hc"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200))
            body = resp.read(2 * 1024 * 1024)
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return code, body, hdrs
    except urllib.error.HTTPError as exc:
        return int(exc.code), b"", {}
    except Exception:
        return 0, b"", {}


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return p.returncode, p.stdout or "", p.stderr or ""
    except Exception as exc:
        return 1, "", str(exc)


def create_backup(app_dir: str, backup_root: str = BACKUP_DIR) -> str:
    """Sichert alle zu aendernden Dateien (inkl. fullcheck.sh am echten Pfad)."""
    stamp = datetime.datetime.now(BERLIN_TZ).strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_root, f"{MARKER}-{stamp}-{os.getpid()}")
    os.makedirs(bdir, exist_ok=True)
    fc_p = _find_fullcheck(app_dir)

    targets = [
        ("alfa_wlan.py", os.path.join(app_dir, "alfa_wlan.py")),
        ("alfa_scanner.py", os.path.join(app_dir, "alfa_scanner.py")),
        ("drohnen_page.py", os.path.join(app_dir, "drohnen_page.py")),
        ("zusatzinfo.py", os.path.join(app_dir, "zusatzinfo.py")),
        ("dashboard.py", os.path.join(app_dir, "dashboard.py")),
        ("fullcheck.sh", fc_p),
    ]
    manifest = {"marker": MARKER, "app_dir": app_dir, "files": []}
    for key, orig in targets:
        existed = os.path.isfile(orig)
        rec = {"key": key, "orig": orig, "existed": existed, "backup": None, "mode": None}
        if existed:
            dst = os.path.join(bdir, key)
            shutil.copy2(orig, dst)
            rec["backup"] = dst
            rec["mode"] = os.stat(orig).st_mode & 0o777
        manifest["files"].append(rec)

    _atomic_write_text(os.path.join(bdir, "manifest.json"), json.dumps(manifest, indent=2), mode=0o644)
    _chown_fmg(bdir)
    return bdir


def rollback_from_backup(bdir: str) -> None:
    """Stellt alle gesicherten Dateien inkl. fullcheck.sh vollstaendig wieder her."""
    mpath = os.path.join(bdir, "manifest.json")
    if not os.path.isfile(mpath):
        return
    with open(mpath, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    for rec in manifest.get("files", []):
        orig = rec["orig"]
        if rec.get("existed") and rec.get("backup") and os.path.isfile(rec["backup"]):
            shutil.copy2(rec["backup"], orig)
            if rec.get("mode") is not None:
                try:
                    os.chmod(orig, int(rec["mode"]))
                except Exception:
                    pass
            _chown_fmg(orig)
        elif not rec.get("existed") and os.path.isfile(orig):
            try:
                os.remove(orig)
            except Exception:
                pass


def apply_files(app_dir: str) -> dict:
    """Wendet alle Stufe-4-Dateiaenderungen idempotent an und prueft Syntax + Pins."""
    wlan_p = os.path.join(app_dir, "alfa_wlan.py")
    scan_p = os.path.join(app_dir, "alfa_scanner.py")
    page_p = os.path.join(app_dir, "drohnen_page.py")
    zus_p = os.path.join(app_dir, "zusatzinfo.py")
    dash_p = os.path.join(app_dir, "dashboard.py")
    fc_p = _find_fullcheck(app_dir)

    for req_p in (scan_p, page_p, zus_p, dash_p):
        if not os.path.isfile(req_p):
            raise RuntimeError(f"Voraussetzung fehlt: {req_p} (Stufe 2 + Stufe 3 erforderlich)")

    # 1. alfa_wlan.py schreiben
    _atomic_write_text(wlan_p, ALFA_WLAN_SRC, mode=0o644)
    _chown_fmg(wlan_p)

    # 2. alfa_scanner.py patchen
    with open(scan_p, "r", encoding="utf-8") as fh:
        scan_old = fh.read()
    scan_new = patch_alfa_scanner_py(scan_old)
    if scan_new != scan_old:
        _atomic_write_text(scan_p, scan_new, mode=0o755)
        _chown_fmg(scan_p)

    # 3. drohnen_page.py patchen
    with open(page_p, "r", encoding="utf-8") as fh:
        page_old = fh.read()
    page_new = patch_drohnen_page_py(page_old)
    if page_new != page_old:
        _atomic_write_text(page_p, page_new, mode=0o644)
        _chown_fmg(page_p)

    # 4. zusatzinfo.py patchen
    with open(zus_p, "r", encoding="utf-8") as fh:
        zus_old = fh.read()
    zus_new = patch_zusatzinfo_py(zus_old)
    if zus_new != zus_old:
        _atomic_write_text(zus_p, zus_new, mode=0o644)
        _chown_fmg(zus_p)

    # 5. dashboard.py patchen (zwingend vor Top-Level __main__)
    with open(dash_p, "r", encoding="utf-8") as fh:
        dash_old = fh.read()
    dash_new = patch_dashboard_py(dash_old)
    if dash_new != dash_old:
        _atomic_write_text(dash_p, dash_new, mode=0o644)
        _chown_fmg(dash_p)

    # 6. Syntaxpruefung aller 5 Python-Dateien
    for py_f in (wlan_p, scan_p, page_p, zus_p, dash_p):
        py_compile.compile(py_f, doraise=True)

    # 7. SQLite-WAL-Tabellen sicher anlegen (Besitz fmg:fmg erhalten)
    db_p = os.path.join(app_dir, "lagezentrum.db")
    mod = _load_mod("_aw4_init", wlan_p)
    mod.ensure_wlan_tables(db_p)
    for db_cand in (db_p, f"{db_p}-wal", f"{db_p}-shm"):
        if os.path.exists(db_cand):
            _chown_fmg(db_cand)

    # 8. fullcheck.sh Pins aktualisieren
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


def _check_journal_tracebacks(service: str, since_iso: str) -> int:
    rc, out, _ = _run_cmd(
        ["journalctl", "-u", service, "--since", since_iso, "--no-pager", "-q"],
        timeout=15.0,
    )
    if rc != 0:
        return 0
    return out.count("Traceback (most recent call last):")


def run_healthcheck(app_dir: str, since_iso: str) -> dict:
    """Prueft Dienststart, alle 10 Endpunkte, /drohnen-Kacheln, Export, ALFA-Status & Tracebacks."""
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, _, _ = _http_get_status(f"{base}/", timeout=10.0)
        if code == 200:
            boot_ok = True
            break
        time.sleep(1.0)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    ok_cnt = 0
    for ep in HEALTH_ENDPOINTS:
        code, body, hdrs = _http_get_status(f"{base}{ep}", timeout=25.0)
        if code != 200:
            raise RuntimeError(f"Endpunkt {ep} lieferte HTTP {code}")
        ok_cnt += 1
        if ep == "/drohnen":
            html_txt = body.decode("utf-8", errors="replace")
            for req_id in (
                "drWlanHomeCard",
                "drWlanBosCard",
                "drWlanVerkehrCard",
                "drWlanSicherheitCard",
                "drBtnExportCsv",
                "drBtnExportJson",
            ):
                if req_id not in html_txt:
                    raise RuntimeError(f"/drohnen enthaelt Element {req_id} nicht")
        elif ep == "/api/drohnen/wlan":
            data = json.loads(body.decode("utf-8", errors="replace"))
            if not isinstance(data, dict) or not data.get("ok") or not isinstance(data.get("wlan"), dict):
                raise RuntimeError("/api/drohnen/wlan lieferte ungueltiges JSON")

    for fmt in ("csv", "json"):
        code, _, hdrs = _http_get_status(f"{base}/api/drohnen/wlan/export?fmt={fmt}", timeout=25.0)
        if code != 200:
            raise RuntimeError(f"/api/drohnen/wlan/export?fmt={fmt} lieferte HTTP {code}")
        cd = hdrs.get("content-disposition", "")
        if "attachment" not in cd.lower():
            raise RuntimeError(f"Export {fmt} ohne Content-Disposition: attachment")

    rc, st_out, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    if rc != 0 or st_out.strip() != "active":
        raise RuntimeError(f"{ALFA_SERVICE} ist nicht active ({st_out.strip()})")

    alfa_st = None
    t_st = time.monotonic()
    while (time.monotonic() - t_st) < 15.0:
        try:
            if os.path.isfile(ALFA_STATUS_PATH):
                with open(ALFA_STATUS_PATH, "r", encoding="utf-8") as fh:
                    cand = json.load(fh)
                if isinstance(cand, dict) and cand.get("version") == MARKER and isinstance(cand.get("wlan"), dict):
                    alfa_st = cand
                    break
        except Exception:
            pass
        time.sleep(1.0)
    if alfa_st is None:
        raise RuntimeError(f"{ALFA_STATUS_PATH} zeigt nicht version={MARKER} mit wlan-Objekt")

    tb = _check_journal_tracebacks(DASH_SERVICE, since_iso) + _check_journal_tracebacks(ALFA_SERVICE, since_iso)
    if tb > 0:
        raise RuntimeError(f"{tb} Traceback(s) im Journal nach Neustart")

    return {
        "port": port,
        "boot_s": boot_s,
        "endpoints_ok": ok_cnt,
        "endpoints_total": len(HEALTH_ENDPOINTS),
        "rss_mb": alfa_st.get("rss_mb"),
        "tracebacks": tb,
    }


def run_live_apply(app_dir: str) -> int:
    if os.geteuid() != 0:
        print(f"FEHLER {MARKER}: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1

    bdir = None
    since_iso = datetime.datetime.now(BERLIN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    try:
        bdir = create_backup(app_dir)
        apply_files(app_dir)
        rc1, _, err1 = _run_cmd(["systemctl", "restart", ALFA_SERVICE], timeout=30.0)
        if rc1 != 0:
            raise RuntimeError(f"Neustart {ALFA_SERVICE} fehlgeschlagen: {err1.strip()}")
        rc2, _, err2 = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        if rc2 != 0:
            raise RuntimeError(f"Neustart {DASH_SERVICE} fehlgeschlagen: {err2.strip()}")

        hc = run_healthcheck(app_dir, since_iso)
        rss_s = f"{float(hc['rss_mb']):.2f}MB" if hc.get("rss_mb") is not None else "?"
        print(
            f"OK {MARKER}: port={hc['port']}, boot={hc['boot_s']}s, "
            f"endpoints={hc['endpoints_ok']}/{hc['endpoints_total']}(200), "
            f"alfa=active(version={MARKER}, wlan=True, rss={rss_s}), tracebacks={hc['tracebacks']}"
        )
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> starte Rollback", file=sys.stderr)
        if bdir:
            try:
                rollback_from_backup(bdir)
                _run_cmd(["systemctl", "restart", ALFA_SERVICE], timeout=30.0)
                _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
            except Exception as rb_exc:
                print(f"FEHLER {MARKER} Rollback: {rb_exc}", file=sys.stderr)
        return 1


# =============================================================================
# 4. Umfassender Offline-Selbsttest (--selftest)
# =============================================================================
def _load_mod(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_radiotap_beacon(bssid_bytes: bytes, ssid: str, freq_mhz: int, rssi_dbm: int, csa_new_ch: int | None = None, wpa2: bool = True) -> bytes:
    """Baut einen minimalen Radiotap + 802.11 Beacon-Frame fuer Parser-Tests."""
    rt = struct.pack("<BBHIHHb", 0, 0, 13, 0x00000028, freq_mhz, 0x00A0, rssi_dbm)
    cap = 0x0411 if wpa2 else 0x0401
    hdr = struct.pack("<HH", 0x0080, 0) + b"\xff" * 6 + bssid_bytes + bssid_bytes + struct.pack("<H", 0)
    fixed = b"\x00" * 8 + struct.pack("<HH", 100, cap)
    ssid_b = ssid.encode("utf-8")
    ies = bytes([0, len(ssid_b)]) + ssid_b
    if wpa2:
        ies += bytes([48, 2, 1, 0])
    if csa_new_ch is not None:
        ies += bytes([37, 3, 1, csa_new_ch, 3])
    return rt + hdr + fixed + ies


def run_selftest() -> int:
    passed = 0

    def chk(cond: bool, msg: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"Selftest fehlgeschlagen: {msg}")
        passed += 1

    td = tempfile.mkdtemp(prefix="alfa_s4_test_")
    try:
        app_dir = os.path.join(td, "prepper-dashboard")
        os.makedirs(app_dir, exist_ok=True)
        fc_parent = os.path.join(td, "fullcheck.sh")

        sync_tree = "/workspace/kaeswasser-sync/tree"
        s2_path = "/workspace/apply-alfa-stufe2.py"
        s3_path = "/workspace/apply-alfa-stufe3.py"
        used_real_chain = False

        if os.path.isdir(sync_tree) and os.path.isfile(s2_path) and os.path.isfile(s3_path):
            for fname in os.listdir(sync_tree):
                src = os.path.join(sync_tree, fname)
                if not os.path.isfile(src):
                    continue
                if fname == "fullcheck.sh":
                    shutil.copy2(src, fc_parent)
                else:
                    shutil.copy2(src, os.path.join(app_dir, fname))
            m2 = _load_mod("_test_s2", s2_path)
            _atomic_write_text(os.path.join(app_dir, "alfa_oui_db.json"), m2.ALFA_OUI_DB_JSON, 0o644)
            _atomic_write_text(os.path.join(app_dir, "alfa_drohnen.py"), m2.ALFA_DROHNEN_SRC, 0o644)
            _atomic_write_text(os.path.join(app_dir, "alfa_scanner.py"), m2.ALFA_SCANNER_SRC, 0o755)
            p_push = os.path.join(app_dir, "pushover_push.py")
            if os.path.isfile(p_push):
                _atomic_write_text(p_push, m2.patch_pushover_push(_read_text(p_push)), 0o644)
            p_dash = os.path.join(app_dir, "dashboard.py")
            _atomic_write_text(p_dash, m2.patch_dashboard_py(_read_text(p_dash)), 0o644)
            _atomic_write_text(fc_parent, m2.patch_fullcheck_sh(_read_text(fc_parent), _read_bytes(p_dash), _read_bytes(p_push) if os.path.isfile(p_push) else b""), 0o755)
            m3 = _load_mod("_test_s3", s3_path)
            m3.apply_to_dir(app_dir, fc_parent)
            used_real_chain = True
        else:
            if os.path.isfile("/home/fmg/fullcheck.sh"):
                shutil.copy2("/home/fmg/fullcheck.sh", fc_parent)
            else:
                _atomic_write_text(
                    fc_parent,
                    'DASH_SHA16="' + "${FC_DASH_SHA16:-0000000000000000}" + '"\n'
                    'DASH_BYTES="' + "${FC_DASH_BYTES:-10}" + '"\n',
                    0o755,
                )
            for fn in ("alfa_scanner.py", "drohnen_page.py", "zusatzinfo.py", "dashboard.py", "alfa_oui_db.json"):
                src_live = os.path.join(DEFAULT_APP, fn)
                if os.path.isfile(src_live):
                    shutil.copy2(src_live, os.path.join(app_dir, fn))

        chk(os.path.isfile(fc_parent), "fullcheck.sh liegt im Elternverzeichnis")
        chk(_find_fullcheck(app_dir) == fc_parent, "_find_fullcheck findet Elternverzeichnis zuerst")

        bdir = create_backup(app_dir, backup_root=os.path.join(td, "backups"))
        dash_before = _read_text(os.path.join(app_dir, "dashboard.py"))
        fc_before = _read_text(fc_parent)

        res1 = apply_files(app_dir)
        chk(res1["fullcheck_path"] == fc_parent, "apply_files nutzt Eltern-fullcheck.sh")
        chk(os.path.isfile(os.path.join(app_dir, "alfa_wlan.py")), "alfa_wlan.py angelegt")

        dash_after1 = _read_text(os.path.join(app_dir, "dashboard.py"))
        pos_block = dash_after1.index("# ===== alfaWlanUi (alfa-stufe4)")
        pos_main = dash_after1.rfind('\nif __name__ == "__main__":')
        chk(pos_block < pos_main, "alfaWlanUi liegt VOR Top-Level if __name__ == '__main__':")
        chk("/api/drohnen/wlan" in dash_after1 and "/api/drohnen/wlan/export" in dash_after1, "API-Routen in dashboard.py")

        fc_after1 = _read_text(fc_parent)
        chk(res1["dash_sha16"] in fc_after1, "fullcheck.sh DASH_SHA16 aktualisiert")
        chk(str(res1["dash_bytes"]) in fc_after1, "fullcheck.sh DASH_BYTES aktualisiert")

        snap1 = {
            fn: _sha256_file(os.path.join(app_dir, fn))[0]
            for fn in ("alfa_wlan.py", "alfa_scanner.py", "drohnen_page.py", "zusatzinfo.py", "dashboard.py")
        }
        snap1["fullcheck.sh"] = _sha256_file(fc_parent)[0]
        apply_files(app_dir)
        snap2 = {
            fn: _sha256_file(os.path.join(app_dir, fn))[0]
            for fn in ("alfa_wlan.py", "alfa_scanner.py", "drohnen_page.py", "zusatzinfo.py", "dashboard.py")
        }
        snap2["fullcheck.sh"] = _sha256_file(fc_parent)[0]
        chk(snap1 == snap2, "2. Apply-Lauf ist byte-identisch (idempotent)")

        zus_txt = _read_text(os.path.join(app_dir, "zusatzinfo.py"))
        for k in ("drohnen.wlan_home", "drohnen.wlan_bos", "drohnen.wlan_verkehr", "drohnen.wlan_sicherheit"):
            chk(k in zus_txt, f"zusatzinfo.py registriert {k}")

        dp_mod = _load_mod("_test_dp4", os.path.join(app_dir, "drohnen_page.py"))
        html_out = dp_mod.render_page('<div id="navUnify"></div>', {}, [], dp_mod.get_tiles_status(app_dir))
        for el_id in (
            "drWlanHomeCard", "drWlanBosCard", "drWlanVerkehrCard", "drWlanSicherheitCard",
            "drBtnExportCsv", "drBtnExportJson", "drWlanJs",
        ):
            chk(el_id in html_out, f"/drohnen HTML enthaelt {el_id}")
        chk("https://unpkg.com" not in html_out and "https://cdn" not in html_out, "Kein externes CDN auf /drohnen")

        aw_mod = _load_mod("_test_aw4", os.path.join(app_dir, "alfa_wlan.py"))
        db_test = os.path.join(td, "wlan_unit.db")
        cfg_test = os.path.join(td, "alfa_wlan_config.json")
        _atomic_write_text(cfg_test, json.dumps({
            "home_ssids": ["BND-Heim"],
            "home_iot_ssids": ["BND-IoT"],
            "home_bssids": ["aa:bb:cc:11:22:33"],
        }), 0o644)

        pwr_state = {"grid_ok": True}
        eng = aw_mod.WlanEngine(
            app_dir=app_dir,
            db_path=db_test,
            config_path=cfg_test,
            power_status_fn=lambda: dict(pwr_state),
            salt_secret="selftest-salt-2026",
        )

        dt_16 = datetime.datetime(2026, 12, 19, 20, 16, 0, tzinfo=BERLIN_TZ)
        dt_17 = datetime.datetime(2026, 12, 19, 20, 17, 0, tzinfo=BERLIN_TZ)
        dt_day2 = datetime.datetime(2026, 12, 20, 8, 17, 0, tzinfo=BERLIN_TZ)

        eng.process_frame({"subtype": "beacon", "bssid": "aa:bb:cc:11:22:33", "ssid": "BND-Heim", "channel": 6, "rssi_dbm": -42, "security": "wpa2"}, now_mono=100.0, now_dt=dt_16)
        eng.process_frame({"subtype": "beacon", "bssid": "de:ad:be:ef:00:01", "ssid": "BND-Heim", "channel": 6, "rssi_dbm": -50, "security": "wpa2"}, now_mono=101.0, now_dt=dt_16)
        eng.process_frame({"subtype": "beacon", "bssid": "aa:bb:cc:11:22:33", "ssid": "BND-Heim", "channel": 6, "rssi_dbm": -43, "security": "open"}, now_mono=102.0, now_dt=dt_16)
        chk(eng.evil_twin_alerts >= 2, "Topf 1 Evil-Twin + Security-Downgrade erkannt")

        for i in range(4):
            eng.process_frame(
                {"subtype": "beacon", "bssid": f"10:20:30:40:50:0{i}", "ssid": f"NachbarGeheim{i}", "channel": 1 + i * 2, "rssi_dbm": -72, "security": "wpa2"},
                now_mono=105.0,
                now_dt=dt_16,
            )

        pwr_state["grid_ok"] = False
        bj_bo = eng.evaluate_blackout_jammer(now_mono=250.0, now_dt=dt_16)
        chk(bj_bo["state"] == "blackout" and "STROMAUSFALL-PLAUSIBEL" in bj_bo["label"], "Blackout-Kreuzcheck plausibel bei Netzstrom weg")
        pwr_state["grid_ok"] = True
        bj_jm = eng.evaluate_blackout_jammer(now_mono=251.0, now_dt=dt_16)
        chk(bj_jm["state"] == "jammer" and "JAMMER-VERDACHT" in bj_jm["label"], "Jammer-Verdacht bei Netzstrom da")

        eng.process_frame({"subtype": "beacon", "bssid": "00:1e:42:aa:bb:cc", "ssid": "EinsatzNet", "channel": 11, "rssi_dbm": -65}, now_mono=110.0, now_dt=dt_16)
        eng.process_frame({"subtype": "beacon", "bssid": "00:30:44:11:22:33", "ssid": "BOS-Mobile", "channel": 36, "rssi_dbm": -68}, now_mono=111.0, now_dt=dt_16)
        chk(eng.bos_hits_total >= 2 and len(eng.bos_active) >= 2, "Topf 2 BOS-Router erkannt")

        eng.process_frame({"subtype": "probe_req", "sa": "00:0a:30:11:22:33", "ssid": "", "channel": 6}, now_mono=120.0, now_dt=dt_16)
        eng.process_frame({"subtype": "probe_req", "sa": "00:1f:c6:44:55:66", "ssid": "", "channel": 6}, now_mono=121.0, now_dt=dt_16)
        eng.process_frame({"subtype": "probe_req", "sa": "00:11:22:33:44:55", "ssid": "FremdProbeSSID", "channel": 6}, now_mono=122.0, now_dt=dt_16)
        eng.process_frame({"subtype": "probe_req", "sa": "00:11:22:33:44:55", "ssid": "", "channel": 6}, now_mono=123.0, now_dt=dt_day2)
        for i in range(60):
            eng.process_frame({"subtype": "probe_req", "sa": f"00:aa:bb:cc:dd:{i:02x}", "ssid": "", "channel": 1}, now_mono=125.0, now_dt=dt_16)
        eng.tick(now_mono=126.0, now_dt=dt_16)
        snap_w = eng.status_snapshot(now_mono=126.0)
        chk(snap_w["verkehr"]["vehicles_oui_hour"] >= 1, "Topf 3 Auto-Infotainment-OUI gezaehlt")
        chk(snap_w["verkehr"]["dashcams_oui_hour"] >= 1, "Topf 3 Dashcam-OUI gezaehlt")
        chk(snap_w["verkehr"]["congestion_level"] == "stau", "Topf 3 Stau-Erkennung aktiv")
        chk(snap_w["verkehr"]["commuters_tracked"] <= 50, "Topf 3 Top-50 Pendler-Deckel eingehalten")
        chk(snap_w["verkehr"]["commuters_repeat"] >= 1, "Topf 3 wiederkehrender Pendler ueber 2 Tage erkannt")

        for i in range(15):
            eng.process_frame({"subtype": "deauth", "sa": "aa:bb:cc:dd:ee:ff", "channel": 6}, now_mono=130.0 + i * 0.1, now_dt=dt_16)
        chk(eng.deauth_alerts >= 1, "Topf 4 adaptiver Deauth-Ausreisser erkannt")

        chk(eng.status_snapshot(now_mono=135.0)["sicherheit"]["pnl_ram_active"] >= 1, "Topf 4 PNL im RAM aktiv")
        eng.tick(now_mono=1200.0, now_dt=dt_16)
        chk(eng.status_snapshot(now_mono=1200.0)["sicherheit"]["pnl_ram_active"] == 0, "Topf 4 PNL nach 15-Min.-TTL abgelaufen")

        eng.process_frame({"subtype": "beacon", "bssid": "44:55:66:77:88:99", "ssid": "RadarAP", "channel": 52, "csa_new_channel": 36}, now_mono=140.0, now_dt=dt_16)
        chk(eng.dfs_hour_events >= 1, "Topf 4 5-GHz-DFS-CSA erkannt")

        chk(eng.maybe_sync(now_dt=dt_16, force=False) is False, "Kein automatischer SQLite-Write um Minute :16")
        chk(eng.maybe_sync(now_dt=dt_17, force=False) is True, "Versetzter SQLite-Write um Minute :17 ausgefuehrt")
        chk(eng.maybe_sync(now_dt=dt_17, force=False) is False, "Kein Doppel-Write in gleicher Stunde :17")

        con = sqlite3.connect(db_test)
        try:
            tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            chk({"alfa_baseline", "alfa_traffic_stats", "alfa_events"}.issubset(tbls), "Alle 3 SQLite-Tabellen vorhanden")
            ev_cnt = con.execute("SELECT COUNT(*) FROM alfa_events").fetchone()[0]
            st_cnt = con.execute("SELECT COUNT(*) FROM alfa_traffic_stats").fetchone()[0]
            bl_cnt = con.execute("SELECT COUNT(*) FROM alfa_baseline").fetchone()[0]
            chk(ev_cnt >= 4 and st_cnt >= 1 and bl_cnt >= 4, f"SQLite befuellt (ev={ev_cnt}, st={st_cnt}, bl={bl_cnt})")
            dump_txt = "\n".join(con.iterdump())
            chk("NachbarGeheim0" not in dump_txt, "Datenschutz: Keine fremden Nachbar-SSIDs in SQLite")
            chk("FremdProbeSSID" not in dump_txt, "Datenschutz: Keine Directed-Probe-PNL in SQLite (strikt RAM-only)")
            chk("00:11:22:33:44:55" not in dump_txt, "Datenschutz: Keine fremden Klartext-MACs in SQLite")
            chk("00:1e:42:aa:bb:cc" not in dump_txt, "Datenschutz: Keine BOS-Klartext-MACs in SQLite")
        finally:
            con.close()

        csv_body, csv_mime, csv_fn = aw_mod.export_wlan_chronik(db_test, fmt="csv")
        chk("text/csv" in csv_mime and csv_fn.endswith(".csv") and "evil_twin" in csv_body, "Chronik CSV Export OK")
        js_body, js_mime, js_fn = aw_mod.export_wlan_chronik(db_test, fmt="json")
        js_parsed = json.loads(js_body)
        chk("application/json" in js_mime and js_fn.endswith(".json") and len(js_parsed["events"]) >= 4, "Chronik JSON Export OK")

        sys.path.insert(0, app_dir)
        try:
            sc_mod = _load_mod("_test_sc4", os.path.join(app_dir, "alfa_scanner.py"))
            chk(sc_mod.VERSION == MARKER, f"alfa_scanner.VERSION == {MARKER}")
            pkt = _make_radiotap_beacon(b"\x44\x55\x66\x77\x88\xaa", "DFS-Test", 5260, -60, csa_new_ch=36, wpa2=True)
            fr = sc_mod.parse_mgt_frame(pkt)
            chk(fr is not None and fr.get("channel") == 52 and fr.get("csa_new_channel") == 36 and fr.get("security") == "wpa2", "parse_mgt_frame extrahiert channel/csa/security")
            st_file = os.path.join(td, "status.json")
            sc = sc_mod.AlfaScanner(app_dir=app_dir, status_path=st_file)
            chk(sc.wlan_engine is not None, "AlfaScanner bindet WlanEngine ein")
            sc.ingest_frame(fr, now_mono=200.0)
            sc.write_status()
            st_json = json.loads(_read_text(st_file))
            chk(st_json.get("version") == MARKER and isinstance(st_json.get("wlan"), dict), "status.json enthaelt version=alfa-stufe4 & wlan")
            sc.flush_open_tracks()
            chk(sc.wlan_engine.sync_count >= 1, "SIGTERM-Flush flusht WlanEngine nach SQLite")
        finally:
            if app_dir in sys.path:
                sys.path.remove(app_dir)

        rollback_from_backup(bdir)
        chk(not os.path.isfile(os.path.join(app_dir, "alfa_wlan.py")), "Rollback entfernt neue alfa_wlan.py")
        chk(_read_text(os.path.join(app_dir, "dashboard.py")) == dash_before, "Rollback stellt dashboard.py wieder her")
        chk(_read_text(fc_parent) == fc_before, "Rollback stellt Eltern-fullcheck.sh wieder her")

        chain_lbl = "Stufe2+Stufe3+2xStufe4" if used_real_chain else "Standalone+2xStufe4"
        print(f"SELFTEST OK ({MARKER}): {passed}/{passed} Tests bestanden ({chain_lbl})")
        return 0
    finally:
        shutil.rmtree(td, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=f"Apply-Skript {MARKER}")
    ap.add_argument("--selftest", action="store_true", help="Fuehrt Offline-Selbsttest aus")
    ap.add_argument("--app-dir", default=DEFAULT_APP, help="Pfad zum Prepper-Dashboard")
    args = ap.parse_args()
    if args.selftest:
        return run_selftest()
    return run_live_apply(args.app_dir)


if __name__ == "__main__":
    sys.exit(main())
