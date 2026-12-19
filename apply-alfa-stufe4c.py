#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-stufe4c.py (Marker: alfa-stufe4c)

Eigenstaendiges, idempotentes Apply-Skript fuer Stufe 4c (iPhone-Listenlayout,
MAC-Speicherung, Nachbar-WLANs-Liste, OSM-Karten-Fallback & Alt-Alarm-Bereinigung):
  1. alfa_wlan.py     - mac_addr in alfa_passanten (ALTER TABLE), Nachbar-WLANs in
                        wlan.home.neighbors, MAC im API & CSV-Export (VERSION=alfa-stufe4c)
  2. alfa_scanner.py  - VERSION = 'alfa-stufe4c'
  3. drohnen_page.py  - 2-Zeilen-<div>-Listen (kein <table>) fuer Passanten, Nachbar-WLANs,
                        Chronik & BOS; MAC in Liste & Detailbox; Online-OSM + Offline-Vorrang;
                        einheitliche Kachel-Koepfe & Schriftgroessen; deutsche Umlaute
  4. dashboard.py     - Fehler-Version auf alfa-stufe4c aktualisiert
  5. lagezentrum.db   - Alte Evil-Twin-Fehlalarme (home_bnd/BND/Kaeswasser-Ost) bereinigt
  6. fullcheck.sh     - Aktualisierte DASH_SHA16/DASH_BYTES Pins (/home/fmg/fullcheck.sh zuerst)
  7. Backup, Healthcheck (11 Endpunkte, 2 MB Limit, 0 Tracebacks) & automatischer Rollback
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
from zoneinfo import ZoneInfo

MARKER = "alfa-stufe4c"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-dashboard-backups"
ALFA_STATUS_PATH = "/run/prepper-alfa/status.json"
DASH_SERVICE = "prepper-dashboard.service"
ALFA_SERVICE = "prepper-alfa.service"
TARGET_USER = "fmg"

HEALTH_ENDPOINTS = (
    "/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk",
    "/drohnen", "/api/drohnen/live", "/api/drohnen/wlan", "/api/drohnen/wlan/passanten",
)

ALFA_WLAN_SRC = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""alfa_wlan.py (alfa-stufe4)\n\n4-Toepfe-WLAN-Auswertung fuer den ALFA-Monitor-Scanner (prepper-alfa.service,\nMemoryMax=40M). Reine Python-Standardbibliothek, streng datensparsam:\n  - Topf 1 (home_bnd & home_iot): Heim-Baseline, Evil-Twin-Detektor,\n    Blackout-vs.-Jammer-Kreuzcheck\n  - Topf 2 (bos_behoerden): BOS-/Behoerden-/Industrie-Router-OUIs\n  - Topf 3 (verkehr): Aggregierte Zaehler, Auto-/Dashcam-OUIs, Stau-Erkennung,\n    Top-50 gesalzene gehashte wiederkehrende Passanten (nie Klartext-MACs)\n  - Topf 4 (sicherheit): Adaptiver Deauth-Detektor (EMA), Directed-Probe-PNL\n    strikt RAM-only mit 15-Min.-TTL, 5-GHz-DFS-Radar-/CSA-Erkennung\n\nPersistenz:\n  - 3 SQLite-WAL-Tabellen in lagezentrum.db:\n      alfa_baseline, alfa_traffic_stats, alfa_events\n  - Versetzter Write-Sync zu Minute :17 jeder Stunde (plus Sofort-Flush bei\n    SIGTERM / flush()), um SD-Karten-Schreibvorgaenge zu minimieren.\n"""\nfrom __future__ import annotations\n\nimport collections\nimport csv\nimport datetime\nimport hashlib\nimport io\nimport json\nimport os\nimport secrets\nimport sqlite3\nimport threading\nimport time\nfrom zoneinfo import ZoneInfo\n\nVERSION = "alfa-stufe4c"\nBERLIN_TZ = ZoneInfo("Europe/Berlin")\n\nDEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"\nDEFAULT_STATUS_PATH = "/run/prepper-alfa/status.json"\n\n# Speicher- und Zeitgrenzen (MemoryMax=40M sicher einhalten)\nSYNC_MINUTE = 17\nMAX_BASELINE_RAM = 256\nMAX_SEEN_CLIENTS = 512\nMAX_COMMUTERS = 50\nMAX_PNL_ENTRIES = 128\nPNL_TTL_S = 900.0\nMAX_PENDING_EVENTS = 120\nMAX_BOS_ACTIVE = 32\nDEAUTH_WINDOW_S = 30.0\nTRAFFIC_WINDOW_S = 300.0\nSTAU_DWELL_S = 180.0\nHOME_LEARN_WINDOW_S = 900.0\nMAX_PASSANTEN_RAM = 500\nPASSANT_VISIT_GAP_S = 600.0\nDEFAULT_HOME_SSIDS = ("BND", "Kaeswasser-Ost")\nDFS_CHANNELS = frozenset({\n    52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144,\n})\n\nFALLBACK_BOS_OUIS = {\n    "00:1e:42": "Teltonika Industrial",\n    "00:14:3e": "Sierra Wireless",\n    "00:30:44": "Cradlepoint",\n    "00:1a:dd": "Peplink / Pepwave",\n    "00:a0:57": "LANCOM Systems",\n    "00:0d:b9": "PC Engines / Behoerden",\n    "4c:5e:0c": "MikroTik",\n    "00:1c:57": "Cisco Mobile Router",\n    "00:01:e8": "Funkwerk / Bintec",\n}\n\nFALLBACK_AUTO_OUIS = {\n    "00:0a:30": "Harman / Becker",\n    "00:1d:43": "Harman Automotive",\n    "9c:28:bf": "Continental Automotive",\n    "00:26:75": "Alpine Electronics",\n    "d4:36:39": "Bosch Car Multimedia",\n    "2c:56:dc": "Visteon Automotive",\n    "00:09:93": "Visteon / Ford Sync",\n    "a4:08:ea": "BMW / Harman",\n    "00:1e:ae": "Mercedes / Daimler",\n    "3c:ce:15": "VW / Audi MIB",\n}\n\nFALLBACK_DASHCAM_OUIS = {\n    "00:1f:c6": "BlackVue / Pittasoft",\n    "c4:e9:84": "Nextbase / Dashcam",\n    "70:b3:d5": "Viofo / Dashcam",\n    "ec:3d:fd": "Garmin Dashcam",\n    "54:ef:44": "70mai / Xiaomi Dashcam",\n}\n\n\ndef freq_to_channel(freq_mhz) -> int | None:\n    """Rechnet Mittenfrequenz (MHz) in 802.11-Kanalnummer um."""\n    try:\n        f = int(freq_mhz)\n    except Exception:\n        return None\n    if 2412 <= f <= 2472:\n        return (f - 2407) // 5\n    if f == 2484:\n        return 14\n    if 5180 <= f <= 5885:\n        return (f - 5000) // 5\n    return None\n\n\ndef _norm_mac(mac: str | None) -> str:\n    if not mac:\n        return ""\n    return str(mac).strip().lower()\n\n\ndef _oui_prefix(mac: str) -> str:\n    m = _norm_mac(mac)\n    return m[:8] if len(m) >= 8 else ""\n\n\ndef _is_locally_administered(mac: str) -> bool:\n    try:\n        first_octet = int(_norm_mac(mac).split(":")[0], 16)\n        return bool(first_octet & 0x02)\n    except Exception:\n        return False\n\n\ndef _now_berlin_dt(ts_unix: float | None = None) -> datetime.datetime:\n    if ts_unix is None:\n        return datetime.datetime.now(BERLIN_TZ)\n    return datetime.datetime.fromtimestamp(float(ts_unix), tz=BERLIN_TZ)\n\n\ndef channel_to_band(ch: int | None) -> str:\n    try:\n        if ch is None:\n            return ""\n        c = int(ch)\n        if 1 <= c <= 14:\n            return "2.4 GHz"\n        if c >= 32:\n            return "5 GHz"\n    except Exception:\n        pass\n    return ""\n\n\ndef format_hour_pattern(hour_hist: list[int] | None) -> str:\n    """Berechnet aus dem 24-Stunden-Histogramm ein deutsches Zeitfenster (z. B. \'meist 07-09 Uhr\')."""\n    try:\n        if not isinstance(hour_hist, list) or len(hour_hist) != 24:\n            return "noch zu wenig Daten"\n        vals = [max(0, int(x)) for x in hour_hist]\n        total = sum(vals)\n        if total <= 0:\n            return "noch zu wenig Daten"\n        # 2-Stunden-Fenster mit hoechster Summe finden\n        best_h = 0\n        best_key = (-1, -1)\n        for h in range(24):\n            key = (vals[h] + vals[(h + 1) % 24], vals[h])\n            if key > best_key:\n                best_key = key\n                best_h = h\n        best_sum = best_key[0]\n        if best_sum <= 0:\n            return "unregelmaessig"\n        end_h = (best_h + 2) % 24\n        return f"meist {best_h:02d}-{end_h:02d} Uhr"\n    except Exception:\n        return "unbekannt"\n\n\ndef load_oui_db_file(oui_db_path: str) -> dict:\n    try:\n        if oui_db_path and os.path.isfile(oui_db_path):\n            with open(oui_db_path, "r", encoding="utf-8") as fh:\n                data = json.load(fh)\n            if isinstance(data, dict):\n                return data\n    except Exception:\n        pass\n    return {}\n\n\ndef lookup_vendor_info(oui_prefix: str | None, oui_db: dict | None = None) -> dict:\n    """Liefert {hersteller, kategorie, beschreibung} rein aus lokaler alfa_oui_db.json (ohne Raten)."""\n    db = oui_db if isinstance(oui_db, dict) else {}\n    specials = db.get("special_categories") if isinstance(db.get("special_categories"), dict) else {}\n    default_laa = {\n        "hersteller": "Zufalls-MAC (Privatmodus)",\n        "kategorie": "zufalls_mac",\n        "beschreibung": "Zufalls-MAC (Privatmodus) - Moderne Smartphones/Tablets wechseln ihre WLAN-Adresse zum Datenschutz automatisch; kein Hersteller ableitbar.",\n    }\n    default_unk = {\n        "hersteller": "Unbekannter Hersteller",\n        "kategorie": "unbekannt",\n        "beschreibung": "Hersteller-Praefix ist nicht in der lokalen IEEE-OUI-Datenbank hinterlegt; kein Hersteller geraten.",\n    }\n    try:\n        raw = str(oui_prefix or "").strip()\n        if raw.upper() == "LAA":\n            sp = specials.get("zufalls_mac")\n            if isinstance(sp, dict):\n                return {\n                    "hersteller": str(sp.get("hersteller") or default_laa["hersteller"]),\n                    "kategorie": "zufalls_mac",\n                    "beschreibung": str(sp.get("beschreibung") or default_laa["beschreibung"]),\n                }\n            return dict(default_laa)\n\n        key = _norm_mac(raw)[:8]\n        if len(key) == 8:\n            vdb = db.get("vendor_db")\n            if isinstance(vdb, dict):\n                ent = vdb.get(key) or vdb.get(key.upper())\n                if isinstance(ent, dict):\n                    return {\n                        "hersteller": str(ent.get("hersteller") or "Unbekannt"),\n                        "kategorie": str(ent.get("kategorie") or "unbekannt"),\n                        "beschreibung": str(ent.get("beschreibung") or ""),\n                    }\n            # Rueckfall auf bestehende Stufe-2-Tabellen\n            for tbl_key, kat, desc in (\n                ("auto_infotainment_ouis", "kfz", "Fahrzeug-Infotainment-/Telematikmodul (lokale OUI-Datenbank)."),\n                ("dashcam_ouis", "dashcam", "Fahrzeug-Dashcam mit WLAN-Schnittstelle (lokale OUI-Datenbank)."),\n                ("bos_router_ouis", "bos", "BOS-/Fahrzeug-/Industrie-Router (lokale OUI-Datenbank)."),\n                ("drone_ouis", "drohne", "Drohne oder Fernsteuerung (lokale OUI-Datenbank)."),\n            ):\n                tbl = db.get(tbl_key)\n                if isinstance(tbl, dict):\n                    v = tbl.get(key) or tbl.get(key.upper())\n                    if v:\n                        return {"hersteller": str(v), "kategorie": kat, "beschreibung": desc}\n    except Exception:\n        pass\n    sp_u = specials.get("unbekannt")\n    if isinstance(sp_u, dict):\n        return {\n            "hersteller": str(sp_u.get("hersteller") or default_unk["hersteller"]),\n            "kategorie": "unbekannt",\n            "beschreibung": str(sp_u.get("beschreibung") or default_unk["beschreibung"]),\n        }\n    return dict(default_unk)\n\n\ndef ensure_wlan_tables(db_path: str) -> bool:\n    """Legt die 3 SQLite-WAL-Tabellen idempotent an."""\n    try:\n        parent = os.path.dirname(db_path)\n        if parent:\n            os.makedirs(parent, exist_ok=True)\n        con = sqlite3.connect(db_path, timeout=5.0)\n        try:\n            con.execute("PRAGMA journal_mode=WAL;")\n            con.execute("PRAGMA synchronous=NORMAL;")\n            con.execute("PRAGMA busy_timeout=5000;")\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_baseline (\n                    bssid_key TEXT PRIMARY KEY,\n                    bucket TEXT NOT NULL,\n                    ssid_tag TEXT NOT NULL DEFAULT \'\',\n                    channel INTEGER,\n                    security TEXT NOT NULL DEFAULT \'\',\n                    rssi_ema REAL,\n                    first_ts TEXT NOT NULL,\n                    last_ts TEXT NOT NULL,\n                    seen_count INTEGER NOT NULL DEFAULT 1\n                )\n                """\n            )\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_traffic_stats (\n                    bucket_ts TEXT PRIMARY KEY,\n                    unique_hashed INTEGER NOT NULL DEFAULT 0,\n                    passers_by INTEGER NOT NULL DEFAULT 0,\n                    commuters_repeat INTEGER NOT NULL DEFAULT 0,\n                    vehicles_oui INTEGER NOT NULL DEFAULT 0,\n                    dashcams_oui INTEGER NOT NULL DEFAULT 0,\n                    jam_flag INTEGER NOT NULL DEFAULT 0,\n                    deauth_count INTEGER NOT NULL DEFAULT 0,\n                    dfs_events INTEGER NOT NULL DEFAULT 0\n                )\n                """\n            )\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_events (\n                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n                    ts_berlin TEXT NOT NULL,\n                    bucket TEXT NOT NULL,\n                    severity TEXT NOT NULL,\n                    event_type TEXT NOT NULL,\n                    summary TEXT NOT NULL,\n                    details_json TEXT NOT NULL DEFAULT \'{}\'\n                )\n                """\n            )\n            con.execute(\n                "CREATE INDEX IF NOT EXISTS idx_alfa_events_ts ON alfa_events(ts_berlin DESC)"\n            )\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS alfa_passanten (\n                    passant_id TEXT PRIMARY KEY,\n                    mac_addr TEXT NOT NULL DEFAULT \'\',\n                    oui_prefix TEXT NOT NULL DEFAULT \'\',\n                    kategorie TEXT NOT NULL DEFAULT \'unbekannt\',\n                    hersteller TEXT NOT NULL DEFAULT \'Unbekannter Hersteller\',\n                    first_ts TEXT NOT NULL,\n                    last_ts TEXT NOT NULL,\n                    visits INTEGER NOT NULL DEFAULT 1,\n                    frames_total INTEGER NOT NULL DEFAULT 1,\n                    days_json TEXT NOT NULL DEFAULT \'[]\',\n                    hour_hist_json TEXT NOT NULL DEFAULT \'[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]\',\n                    avg_dwell_s REAL NOT NULL DEFAULT 0.0,\n                    best_rssi INTEGER,\n                    last_rssi INTEGER,\n                    last_channel INTEGER,\n                    last_band TEXT NOT NULL DEFAULT \'\'\n                )\n                """\n            )\n            con.execute(\n                "CREATE INDEX IF NOT EXISTS idx_alfa_passanten_last ON alfa_passanten(last_ts DESC)"\n            )\n            con.execute(\n                "CREATE INDEX IF NOT EXISTS idx_alfa_passanten_visits ON alfa_passanten(visits DESC, frames_total DESC)"\n            )\n            pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}\n            if "mac_addr" not in pcols:\n                con.execute("ALTER TABLE alfa_passanten ADD COLUMN mac_addr TEXT NOT NULL DEFAULT \'\'")\n            con.commit()\n        finally:\n            con.close()\n        return True\n    except Exception:\n        return False\n\n\ndef _default_power_status(app_dir: str, db_path: str) -> dict:\n    """Liest lokalen Netzstrom-/USV-Status defensiv (fuer Blackout-vs.-Jammer)."""\n    result = {"grid_ok": True, "source": "default", "detail": "Netzstrom angenommen"}\n    try:\n        for cand in (\n            "/run/prepper-usv.json",\n            os.path.join(app_dir, "usv_state.json"),\n            os.path.join(app_dir, "uplink_state.json"),\n        ):\n            if os.path.isfile(cand):\n                with open(cand, "r", encoding="utf-8") as fh:\n                    data = json.load(fh)\n                if isinstance(data, dict):\n                    st = str(data.get("usv_status") or data.get("status") or "").upper()\n                    if "OB" in st or "BATT" in st or data.get("on_battery") is True or data.get("grid_ok") is False:\n                        return {"grid_ok": False, "source": os.path.basename(cand), "detail": "USV Batteriebetrieb"}\n                    if "OL" in st or data.get("grid_ok") is True:\n                        return {"grid_ok": True, "source": os.path.basename(cand), "detail": "USV Netzbetrieb"}\n    except Exception:\n        pass\n\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)\n            try:\n                cur = con.execute(\n                    "SELECT name FROM sqlite_master WHERE type=\'table\' AND name IN (\'usv_log\',\'strom_log\',\'blackout_events\')"\n                )\n                tables = {row[0] for row in cur.fetchall()}\n                if "usv_log" in tables:\n                    row = con.execute("SELECT status FROM usv_log ORDER BY id DESC LIMIT 1").fetchone()\n                    if row and row[0]:\n                        st = str(row[0]).upper()\n                        if "OB" in st or "BATT" in st:\n                            return {"grid_ok": False, "source": "usv_log", "detail": f"USV {st}"}\n                        return {"grid_ok": True, "source": "usv_log", "detail": f"USV {st}"}\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    return result\n\n\nclass WlanEngine:\n    """4-Toepfe-WLAN-Engine fuer alfa_scanner.py (alfa-stufe4)."""\n\n    def __init__(\n        self,\n        app_dir: str = DEFAULT_APP_DIR,\n        db_path: str | None = None,\n        oui_db_path: str | None = None,\n        config_path: str | None = None,\n        power_status_fn=None,\n        salt_secret: str | None = None,\n        home_learn_window_s: float = HOME_LEARN_WINDOW_S,\n    ):\n        self.app_dir = app_dir\n        self.db_path = db_path or os.path.join(app_dir, "lagezentrum.db")\n        self.oui_db_path = oui_db_path or os.path.join(app_dir, "alfa_oui_db.json")\n        self.config_path = config_path or os.path.join(app_dir, "alfa_wlan_config.json")\n        self.power_status_fn = power_status_fn\n        self._lock = threading.Lock()\n\n        # Rotierendes Tages-Salz fuer gehashte Passanten/Nachbarn (nie Klartext-MACs)\n        self._salt_base = salt_secret or secrets.token_hex(16)\n        self._salt_day = _now_berlin_dt().strftime("%Y-%m-%d")\n\n        self._oui_db_raw = {}\n        self.bos_ouis = dict(FALLBACK_BOS_OUIS)\n        self.auto_ouis = dict(FALLBACK_AUTO_OUIS)\n        self.dashcam_ouis = dict(FALLBACK_DASHCAM_OUIS)\n        self._load_oui_db()\n\n        self.home_ssids = set(DEFAULT_HOME_SSIDS)\n        self.home_iot_ssids = set()\n        self.home_bssids = set()\n        self.iot_bssids = set()\n        self.home_rssi_threshold = -55\n        self.baseline_locked = False\n        self.home_learn_window_s = max(0.0, float(home_learn_window_s))\n        self._started_mono = time.monotonic()\n        self._config_mtime = 0.0\n        self._load_config()\n\n        # Topf 1: Baseline & Evil-Twin & Blackout/Jammer\n        self.baseline = collections.OrderedDict()  # bssid_key -> dict\n        self._home_ssid_to_bssids = collections.defaultdict(set)\n        self._ap_last_mono = {}  # bssid_key -> (mono_ts, band)\n        self.blackout_jammer_state = "normal"\n        self.blackout_jammer_label = "Unauffaellig"\n        self.evil_twin_alerts = 0\n\n        # Topf 2: BOS / Behoerden\n        self.bos_active = collections.OrderedDict()  # key -> dict\n        self.bos_hits_total = 0\n\n        # Topf 3: Verkehr / Stau / Pendler\n        self._clients_window = collections.OrderedDict()  # h_id -> dict(first_m, last_m, oui_type)\n        self.commuters = collections.OrderedDict()  # h_id -> dict(days_set_list, last_day, hits)\n        self._traffic_hour_unique = set()\n        self._traffic_hour_passers = set()\n        self._traffic_hour_vehicles = set()\n        self._traffic_hour_dashcams = set()\n        self.congestion_level = "ruhig"\n\n        # Topf 4: Sicherheit & Spektrum\n        self._deauth_ts = collections.deque()  # mono timestamps in 30-s window\n        self.deauth_ema = 1.0\n        self._last_deauth_window_m = time.monotonic()\n        self._deauth_in_cur_bin = 0\n        self.deauth_hour_count = 0\n        self.deauth_alerts = 0\n        self.dfs_hour_events = 0\n        self._dfs_ap_channel = {}  # bssid_key -> (last_ch, last_m)\n        # Directed-Probe-PNL strikt RAM-only mit 15-Min.-TTL (NIEMALS SQLite!)\n        self._pnl_ram = collections.OrderedDict()  # p_hash -> dict(hits, last_m, ch)\n\n        # Event-Cooldowns & Pending-Sync-Queue (Minute :17)\n        self._cooldowns = {}\n        self._pending_events = collections.deque(maxlen=MAX_PENDING_EVENTS)\n        self._recent_events_ram = collections.deque(maxlen=30)\n        self._dirty_baseline = set()\n        self.passanten = collections.OrderedDict()  # passant_id -> dict (RAM-first, max 500)\n        self._dirty_passanten = set()\n        self._last_sync_hour_key = None\n        self._last_sync_ts = None\n        self.sync_count = 0\n        self.frames_processed = 0\n\n        ensure_wlan_tables(self.db_path)\n        self._load_baseline_from_db()\n        self._load_passanten_from_db()\n\n    def _load_oui_db(self) -> None:\n        try:\n            if os.path.isfile(self.oui_db_path):\n                with open(self.oui_db_path, "r", encoding="utf-8") as fh:\n                    db = json.load(fh)\n                if isinstance(db, dict):\n                    self._oui_db_raw = db\n                    for k, v in (db.get("bos_router_ouis") or {}).items():\n                        self.bos_ouis[_norm_mac(k)[:8]] = str(v)\n                    for k, v in (db.get("auto_infotainment_ouis") or {}).items():\n                        self.auto_ouis[_norm_mac(k)[:8]] = str(v)\n                    for k, v in (db.get("dashcam_ouis") or {}).items():\n                        self.dashcam_ouis[_norm_mac(k)[:8]] = str(v)\n        except Exception:\n            pass\n\n    def _load_config(self) -> None:\n        try:\n            if os.path.isfile(self.config_path):\n                st = os.stat(self.config_path)\n                self._config_mtime = float(st.st_mtime)\n                with open(self.config_path, "r", encoding="utf-8") as fh:\n                    cfg = json.load(fh)\n                if isinstance(cfg, dict):\n                    cfg_home = {str(s).strip() for s in cfg.get("home_ssids", []) if str(s).strip()}\n                    self.home_ssids = set(DEFAULT_HOME_SSIDS) | cfg_home\n                    self.home_iot_ssids = {str(s).strip() for s in cfg.get("home_iot_ssids", []) if str(s).strip()}\n                    self.home_bssids = {_norm_mac(b) for b in cfg.get("home_bssids", []) if _norm_mac(b)}\n                    self.iot_bssids = {_norm_mac(b) for b in cfg.get("iot_bssids", []) if _norm_mac(b)}\n                    if "home_rssi_threshold_dbm" in cfg:\n                        self.home_rssi_threshold = int(cfg["home_rssi_threshold_dbm"])\n                    elif "home_rssi_threshold" in cfg:\n                        self.home_rssi_threshold = int(cfg["home_rssi_threshold"])\n                    self.baseline_locked = bool(cfg.get("baseline_locked", False))\n                    if self.home_bssids and self.home_ssids:\n                        for s in self.home_ssids:\n                            self._home_ssid_to_bssids[s].update(self.home_bssids)\n        except Exception:\n            pass\n\n    def _maybe_reload_config(self) -> None:\n        try:\n            if os.path.isfile(self.config_path):\n                mt = float(os.stat(self.config_path).st_mtime)\n                if mt > self._config_mtime:\n                    self._load_config()\n        except Exception:\n            pass\n\n    def is_home_learning(self, now_mono: float | None = None) -> bool:\n        if self.baseline_locked:\n            return False\n        if now_mono is None:\n            now_mono = time.monotonic()\n        return (now_mono - self._started_mono) < self.home_learn_window_s\n\n    def lock_home_baseline(self) -> dict:\n        """Sperrt aktuelle home_bnd/home_iot BSSIDs in alfa_wlan_config.json (baseline_locked=True)."""\n        with self._lock:\n            h_bssids = set(self.home_bssids)\n            i_bssids = set(self.iot_bssids)\n            h_ssids = set(self.home_ssids)\n            i_ssids = set(self.home_iot_ssids)\n            for k, v in self.baseline.items():\n                b = v.get("bucket")\n                st = str(v.get("ssid_tag") or "").strip()\n                if b == "home_bnd":\n                    if not k.startswith("ap:"):\n                        h_bssids.add(k)\n                    if st:\n                        h_ssids.add(st)\n                elif b == "home_iot":\n                    if not k.startswith("ap:"):\n                        i_bssids.add(k)\n                    if st:\n                        i_ssids.add(st)\n            cfg = {\n                "baseline_locked": True,\n                "locked_at": _now_berlin_dt().isoformat(timespec="seconds"),\n                "home_rssi_threshold_dbm": self.home_rssi_threshold,\n                "home_ssids": sorted(h_ssids),\n                "home_iot_ssids": sorted(i_ssids),\n                "home_bssids": sorted(h_bssids),\n                "iot_bssids": sorted(i_bssids),\n            }\n            self.home_bssids = h_bssids\n            self.iot_bssids = i_bssids\n            self.home_ssids = h_ssids\n            self.home_iot_ssids = i_ssids\n            self.baseline_locked = True\n            for s in h_ssids:\n                self._home_ssid_to_bssids[s].update(h_bssids)\n        try:\n            tmp = self.config_path + ".tmp"\n            with open(tmp, "w", encoding="utf-8") as fh:\n                json.dump(cfg, fh, ensure_ascii=False, indent=2)\n            os.replace(tmp, self.config_path)\n            self._config_mtime = float(os.stat(self.config_path).st_mtime)\n        except Exception:\n            pass\n        return cfg\n\n    def _load_passanten_from_db(self) -> None:\n        """Laedt bestehende Passanten beim Start aus SQLite in den RAM (max MAX_PASSANTEN_RAM)."""\n        try:\n            if not os.path.isfile(self.db_path):\n                return\n            con = sqlite3.connect(self.db_path, timeout=5.0)\n            try:\n                pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}\n                mac_sel = "mac_addr" if "mac_addr" in pcols else "\'\'"\n                rows = con.execute(\n                    f"""\n                    SELECT passant_id, oui_prefix, kategorie, hersteller, first_ts, last_ts,\n                           visits, frames_total, days_json, hour_hist_json, avg_dwell_s,\n                           best_rssi, last_rssi, last_channel, last_band, {mac_sel}\n                    FROM alfa_passanten\n                    ORDER BY last_ts DESC\n                    LIMIT ?\n                    """,\n                    (MAX_PASSANTEN_RAM,),\n                ).fetchall()\n            finally:\n                con.close()\n            for r in reversed(rows):\n                pid = str(r[0])\n                try:\n                    days = json.loads(r[8]) if r[8] else []\n                    if not isinstance(days, list):\n                        days = []\n                except Exception:\n                    days = []\n                try:\n                    hhist = json.loads(r[9]) if r[9] else [0] * 24\n                    if not isinstance(hhist, list) or len(hhist) != 24:\n                        hhist = [0] * 24\n                except Exception:\n                    hhist = [0] * 24\n                self.passanten[pid] = {\n                    "passant_id": pid,\n                    "mac_addr": str(r[15] or ""),\n                    "oui_prefix": str(r[1] or ""),\n                    "kategorie": str(r[2] or "unbekannt"),\n                    "hersteller": str(r[3] or "Unbekannter Hersteller"),\n                    "first_ts": str(r[4] or ""),\n                    "last_ts": str(r[5] or ""),\n                    "visits": max(1, int(r[6] or 1)),\n                    "frames_total": max(1, int(r[7] or 1)),\n                    "days": [str(d) for d in days[-62:]],\n                    "hour_hist": [max(0, int(x)) for x in hhist],\n                    "avg_dwell_s": float(r[10] or 0.0),\n                    "best_rssi": int(r[11]) if r[11] is not None else None,\n                    "last_rssi": int(r[12]) if r[12] is not None else None,\n                    "last_channel": int(r[13]) if r[13] is not None else None,\n                    "last_band": str(r[14] or ""),\n                    "_visit_start_m": None,\n                    "_last_seen_m": None,\n                }\n        except Exception:\n            pass\n\n    def _load_baseline_from_db(self) -> None:\n        try:\n            if not os.path.isfile(self.db_path):\n                return\n            con = sqlite3.connect(self.db_path, timeout=3.0)\n            try:\n                rows = con.execute(\n                    "SELECT bssid_key, bucket, ssid_tag, channel, security, rssi_ema, first_ts, last_ts, seen_count "\n                    "FROM alfa_baseline ORDER BY last_ts DESC LIMIT ?",\n                    (MAX_BASELINE_RAM,),\n                ).fetchall()\n                for r in rows:\n                    entry = {\n                        "bssid_key": r[0],\n                        "bucket": r[1],\n                        "ssid_tag": r[2] or "",\n                        "channel": r[3],\n                        "security": r[4] or "",\n                        "rssi_ema": r[5],\n                        "last_rssi": int(round(float(r[5]))) if r[5] is not None else None,\n                        "first_ts": r[6],\n                        "last_ts": r[7],\n                        "seen_count": int(r[8] or 1),\n                    }\n                    self.baseline[r[0]] = entry\n                    if entry["bucket"] in ("home_bnd", "home_iot") and entry["ssid_tag"]:\n                        self._home_ssid_to_bssids[entry["ssid_tag"]].add(r[0])\n            finally:\n                con.close()\n        except Exception:\n            pass\n\n    def _salted_hash(self, raw: str, day_str: str, prefix: str = "h:") -> str:\n        digest = hashlib.sha256(f"{self._salt_base}:{day_str}:{raw}".encode("utf-8", errors="ignore")).hexdigest()\n        return f"{prefix}{digest[:10]}"\n\n    def _allow_cooldown(self, key: str, now_mono: float, cooldown_s: float) -> bool:\n        prev = self._cooldowns.get(key)\n        if prev is not None and (now_mono - prev) < cooldown_s:\n            return False\n        self._cooldowns[key] = now_mono\n        if len(self._cooldowns) > 256:\n            oldest = sorted(self._cooldowns.items(), key=lambda kv: kv[1])[:64]\n            for k, _ in oldest:\n                self._cooldowns.pop(k, None)\n        return True\n\n    def _record_event(\n        self,\n        bucket: str,\n        severity: str,\n        event_type: str,\n        summary: str,\n        details: dict,\n        now_dt: datetime.datetime,\n    ) -> None:\n        ev = {\n            "ts_berlin": now_dt.isoformat(timespec="seconds"),\n            "bucket": str(bucket),\n            "severity": str(severity),\n            "event_type": str(event_type),\n            "summary": str(summary)[:240],\n            "details_json": json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")),\n        }\n        self._pending_events.append(ev)\n        self._recent_events_ram.appendleft(ev)\n\n    def _is_home_ssid(self, ssid: str) -> bool:\n        if not ssid:\n            return False\n        s_low = ssid.strip().lower()\n        return any(s_low == hs.strip().lower() for hs in self.home_ssids)\n\n    def _is_iot_ssid(self, ssid: str) -> bool:\n        if not ssid:\n            return False\n        s_low = ssid.strip().lower()\n        return any(s_low == hs.strip().lower() for hs in self.home_iot_ssids)\n\n    def _classify_ap(self, bssid: str, ssid: str, rssi_dbm) -> str:\n        if bssid in self.home_bssids or self._is_home_ssid(ssid):\n            return "home_bnd"\n        if bssid in self.iot_bssids or self._is_iot_ssid(ssid):\n            return "home_iot"\n        prev = self.baseline.get(bssid)\n        if prev and prev.get("bucket") in ("home_bnd", "home_iot"):\n            return prev["bucket"]\n        return "neighbor"\n\n    def process_frame(\n        self,\n        frame: dict,\n        now_mono: float | None = None,\n        now_dt: datetime.datetime | None = None,\n    ) -> None:\n        """Verarbeitet einen geparsten Management-Frame aus alfa_scanner.py."""\n        if not isinstance(frame, dict):\n            return\n        try:\n            if now_mono is None:\n                now_mono = time.monotonic()\n            if now_dt is None:\n                now_dt = _now_berlin_dt()\n            day_str = now_dt.strftime("%Y-%m-%d")\n            iso_now = now_dt.isoformat(timespec="seconds")\n\n            subtype = str(frame.get("subtype") or "other")\n            sa = _norm_mac(frame.get("sa"))\n            bssid = _norm_mac(frame.get("bssid"))\n            ssid = frame.get("ssid")\n            ssid_str = str(ssid).strip() if isinstance(ssid, str) else ""\n            rssi = frame.get("rssi_dbm")\n            ch = frame.get("channel")\n            if ch is None:\n                ch = freq_to_channel(frame.get("freq_mhz"))\n            security = str(frame.get("security") or "")\n            csa_new_ch = frame.get("csa_new_channel")\n\n            with self._lock:\n                self.frames_processed += 1\n                if day_str != self._salt_day:\n                    self._salt_day = day_str\n\n                # --- Topf 2: BOS / Behoerden-Router-OUIs ---\n                for mac_cand in (bssid, sa):\n                    if mac_cand and mac_cand != "ff:ff:ff:ff:ff:ff":\n                        oui = _oui_prefix(mac_cand)\n                        vendor = self.bos_ouis.get(oui)\n                        if vendor:\n                            bos_key = f"{vendor}|{ch or 0}"\n                            is_new = bos_key not in self.bos_active\n                            self.bos_active[bos_key] = {\n                                "vendor": vendor,\n                                "channel": ch,\n                                "rssi_dbm": rssi,\n                                "last_ts": iso_now,\n                                "last_mono": now_mono,\n                            }\n                            self.bos_active.move_to_end(bos_key)\n                            while len(self.bos_active) > MAX_BOS_ACTIVE:\n                                self.bos_active.popitem(last=False)\n                            self.bos_hits_total += 1\n                            if is_new and self._allow_cooldown(f"bos:{bos_key}", now_mono, 600.0):\n                                self._record_event(\n                                    bucket="bos_behoerden",\n                                    severity="info",\n                                    event_type="bos_router",\n                                    summary=f"BOS-/Industrie-Router erkannt: {vendor} (Kanal {ch or \'?\'})",\n                                    details={"vendor": vendor, "channel": ch, "rssi_dbm": rssi},\n                                    now_dt=now_dt,\n                                )\n                            break\n\n                # --- Topf 1: Heim-Baseline, Evil-Twin & DFS-CSA ---\n                if subtype in ("beacon", "probe_resp") and bssid and bssid != "ff:ff:ff:ff:ff:ff":\n                    self._handle_ap_frame(bssid, ssid_str, rssi, ch, security, csa_new_ch, now_mono, now_dt, day_str, iso_now)\n\n                # --- Topf 4: CSA auch in Action-Frames ---\n                if csa_new_ch is not None and ch in DFS_CHANNELS:\n                    self._handle_dfs_event(bssid, ch, csa_new_ch, "csa_ie", now_mono, now_dt, day_str)\n\n                # --- Topf 3 & 4: Probe-Requests (Verkehr, Stau, Pendler, RAM-only PNL) ---\n                if subtype == "probe_req" and sa and sa != "ff:ff:ff:ff:ff:ff":\n                    self._handle_probe_req(sa, ssid_str, rssi, ch, now_mono, now_dt, day_str, iso_now)\n\n                # --- Topf 4: Adaptiver Deauth-/Disassoc-Detektor ---\n                if subtype in ("deauth", "disassoc"):\n                    self._handle_deauth(ch, now_mono, now_dt)\n        except Exception:\n            pass\n\n    def _handle_ap_frame(\n        self,\n        bssid: str,\n        ssid_str: str,\n        rssi,\n        ch: int | None,\n        security: str,\n        csa_new_ch,\n        now_mono: float,\n        now_dt: datetime.datetime,\n        day_str: str,\n        iso_now: str,\n    ) -> None:\n        bucket = self._classify_ap(bssid, ssid_str, rssi)\n\n        # Auto-Learn starker Nahbereichs-APs (und deren Mesh-Geschwister auf gleicher SSID) als home_bnd\n        if bucket == "neighbor":\n            try:\n                if ssid_str and ssid_str in self._home_ssid_to_bssids:\n                    bucket = "home_bnd"\n                elif rssi is not None and int(rssi) >= self.home_rssi_threshold and not self.home_ssids and not self.home_bssids:\n                    bucket = "home_bnd"\n            except Exception:\n                pass\n\n        is_home = bucket in ("home_bnd", "home_iot")\n        bssid_key = bssid\n        ssid_tag = ssid_str[:48] if ssid_str else ""\n\n        # Evil-Twin-Pruefung fuer bekannte Heim-SSIDs (erst nach 15-Min.-Lernphase oder explizitem Lock)\n        if is_home and ssid_tag:\n            known_bssids = self._home_ssid_to_bssids.get(ssid_tag)\n            if known_bssids and bssid_key not in known_bssids:\n                if self.is_home_learning(now_mono):\n                    known_bssids.add(bssid_key)\n                elif self._allow_cooldown(f"eviltwin:{ssid_tag}:{bssid_key}", now_mono, 300.0):\n                    self.evil_twin_alerts += 1\n                    self._record_event(\n                        bucket=bucket,\n                        severity="alarm",\n                        event_type="evil_twin",\n                        summary=f"Evil-Twin-Verdacht: Heim-SSID \'{ssid_tag}\' auf unbekannter BSSID (Kanal {ch or \'?\'})",\n                        details={"ssid_tag": ssid_tag, "channel": ch, "rssi_dbm": rssi, "reason": "new_bssid"},\n                        now_dt=now_dt,\n                    )\n\n        # Fremde mobile APs/Hotspots (Kfz/Dashcam/Smartphone/BOS) auch als Passanten erfassen\n        if not is_home:\n            self._record_passant(bssid, rssi, ch, now_mono, now_dt, day_str, iso_now, is_ap=True)\n\n        prev = self.baseline.get(bssid_key)\n        if prev is not None:\n            # Sicherheits-Downgrade oder unerwarteter Kanalwechsel am Heim-AP\n            if is_home and prev.get("security") and security and prev["security"] != security:\n                if security == "open" and prev["security"] != "open":\n                    if self._allow_cooldown(f"et_sec:{bssid_key}", now_mono, 300.0):\n                        self.evil_twin_alerts += 1\n                        self._record_event(\n                            bucket=bucket,\n                            severity="alarm",\n                            event_type="evil_twin",\n                            summary=f"Sicherheits-Downgrade bei Heim-AP \'{ssid_tag or bssid_key}\': {prev[\'security\']} -> {security}",\n                            details={"ssid_tag": ssid_tag, "old_sec": prev["security"], "new_sec": security, "channel": ch},\n                            now_dt=now_dt,\n                        )\n            # 5-GHz DFS-Kanalabwanderung erkennen\n            prev_ch = prev.get("channel")\n            if prev_ch in DFS_CHANNELS and ch is not None and ch != prev_ch:\n                self._handle_dfs_event(bssid_key, prev_ch, ch, "channel_migration", now_mono, now_dt, day_str)\n\n            old_ema = prev.get("rssi_ema")\n            if rssi is not None:\n                try:\n                    rv = float(rssi)\n                    prev["rssi_ema"] = round(rv if old_ema is None else (0.75 * float(old_ema) + 0.25 * rv), 1)\n                    prev["last_rssi"] = int(round(rv))\n                except Exception:\n                    pass\n            if ch is not None:\n                prev["channel"] = ch\n            if security:\n                prev["security"] = security\n            if ssid_tag:\n                prev["ssid_tag"] = ssid_tag\n            prev["last_ts"] = iso_now\n            prev["seen_count"] = int(prev.get("seen_count", 0)) + 1\n            self.baseline.move_to_end(bssid_key)\n        else:\n            rssi_num = None\n            if rssi is not None:\n                try:\n                    rssi_num = float(rssi)\n                except Exception:\n                    rssi_num = None\n            self.baseline[bssid_key] = {\n                "bssid_key": bssid_key,\n                "bucket": bucket,\n                "ssid_tag": ssid_tag,\n                "channel": ch,\n                "security": security,\n                "rssi_ema": rssi_num,\n                "last_rssi": int(round(rssi_num)) if rssi_num is not None else None,\n                "first_ts": iso_now,\n                "last_ts": iso_now,\n                "seen_count": 1,\n            }\n            if is_home and ssid_tag and not self._home_ssid_to_bssids.get(ssid_tag):\n                self._home_ssid_to_bssids[ssid_tag].add(bssid_key)\n            while len(self.baseline) > MAX_BASELINE_RAM:\n                self.baseline.popitem(last=False)\n\n        if is_home and ssid_tag and bssid_key in self.home_bssids | self.iot_bssids:\n            self._home_ssid_to_bssids[ssid_tag].add(bssid_key)\n\n        self._dirty_baseline.add(bssid_key)\n        band = "2g" if (ch is not None and ch <= 14) else ("5g" if ch is not None else "unk")\n        self._ap_last_mono[bssid_key] = (now_mono, band)\n\n        if csa_new_ch is not None and ch in DFS_CHANNELS:\n            self._handle_dfs_event(bssid_key, ch, csa_new_ch, "csa_ie", now_mono, now_dt, day_str)\n\n    def _record_passant(\n        self,\n        mac: str,\n        rssi,\n        ch: int | None,\n        now_mono: float,\n        now_dt: datetime.datetime,\n        day_str: str,\n        iso_now: str,\n        is_ap: bool = False,\n    ) -> None:\n        """Erfasst vorbeifahrende Clients (inkl. Zufalls-MACs) und mobile Hotspots RAM-first."""\n        try:\n            if not mac or mac == "ff:ff:ff:ff:ff:ff":\n                return\n            if mac in self.home_bssids or mac in self.iot_bssids:\n                return\n            bl = self.baseline.get(mac)\n            if bl and bl.get("bucket") in ("home_bnd", "home_iot"):\n                return\n\n            is_laa = _is_locally_administered(mac)\n            oui_pref = "LAA" if is_laa else _oui_prefix(mac)\n            vinfo = lookup_vendor_info(oui_pref, self._oui_db_raw)\n            kat = vinfo["kategorie"]\n            herst = vinfo["hersteller"]\n\n            if is_ap and kat not in ("kfz", "dashcam", "smartphone", "bos"):\n                return\n\n            salt_key = day_str if is_laa else day_str[:7]\n            pid = self._salted_hash(mac, salt_key, prefix="v:")\n\n            rssi_i = None\n            if rssi is not None:\n                try:\n                    rssi_i = int(rssi)\n                except Exception:\n                    rssi_i = None\n            ch_i = int(ch) if ch is not None else None\n            band = channel_to_band(ch_i)\n            hour_idx = int(now_dt.hour) % 24\n\n            rec = self.passanten.get(pid)\n            if rec is None:\n                hhist = [0] * 24\n                hhist[hour_idx] = 1\n                self.passanten[pid] = {\n                    "passant_id": pid,\n                    "mac_addr": mac,\n                    "oui_prefix": oui_pref,\n                    "kategorie": kat,\n                    "hersteller": herst,\n                    "first_ts": iso_now,\n                    "last_ts": iso_now,\n                    "visits": 1,\n                    "frames_total": 1,\n                    "days": [day_str],\n                    "hour_hist": hhist,\n                    "avg_dwell_s": 0.0,\n                    "best_rssi": rssi_i,\n                    "last_rssi": rssi_i,\n                    "last_channel": ch_i,\n                    "last_band": band,\n                    "_visit_start_m": now_mono,\n                    "_last_seen_m": now_mono,\n                }\n            else:\n                prev_m = rec.get("_last_seen_m")\n                new_visit = False\n                if prev_m is not None:\n                    gap = now_mono - float(prev_m)\n                    if gap >= PASSANT_VISIT_GAP_S:\n                        new_visit = True\n                        vs_m = rec.get("_visit_start_m")\n                        if vs_m is not None:\n                            dwell = max(0.0, float(prev_m) - float(vs_m))\n                            old_v = max(1, int(rec["visits"]))\n                            rec["avg_dwell_s"] = round(((float(rec["avg_dwell_s"]) * (old_v - 1)) + dwell) / old_v, 1)\n                        rec["_visit_start_m"] = now_mono\n                else:\n                    try:\n                        prev_dt = datetime.datetime.fromisoformat(rec["last_ts"])\n                        if (now_dt - prev_dt).total_seconds() >= PASSANT_VISIT_GAP_S:\n                            new_visit = True\n                    except Exception:\n                        pass\n                    rec["_visit_start_m"] = now_mono\n\n                if new_visit:\n                    rec["visits"] = int(rec["visits"]) + 1\n                    rec["hour_hist"][hour_idx] = int(rec["hour_hist"][hour_idx]) + 1\n                else:\n                    vs_m = rec.get("_visit_start_m")\n                    if vs_m is not None:\n                        cur_dwell = max(0.0, now_mono - float(vs_m))\n                        if int(rec["visits"]) <= 1:\n                            rec["avg_dwell_s"] = round(cur_dwell, 1)\n\n                rec["frames_total"] = int(rec["frames_total"]) + 1\n                rec["last_ts"] = iso_now\n                if mac:\n                    rec["mac_addr"] = mac\n                rec["_last_seen_m"] = now_mono\n                if day_str not in rec["days"]:\n                    rec["days"].append(day_str)\n                    if len(rec["days"]) > 62:\n                        rec["days"] = rec["days"][-62:]\n                if rssi_i is not None:\n                    rec["last_rssi"] = rssi_i\n                    if rec["best_rssi"] is None or rssi_i > int(rec["best_rssi"]):\n                        rec["best_rssi"] = rssi_i\n                if ch_i is not None:\n                    rec["last_channel"] = ch_i\n                    rec["last_band"] = band\n                if kat != "unbekannt":\n                    rec["kategorie"] = kat\n                    rec["hersteller"] = herst\n                self.passanten.move_to_end(pid)\n\n            self._dirty_passanten.add(pid)\n            while len(self.passanten) > MAX_PASSANTEN_RAM:\n                victim = min(\n                    self.passanten.items(),\n                    key=lambda kv: (int(kv[1]["visits"]), kv[1]["last_ts"]),\n                )[0]\n                self.passanten.pop(victim, None)\n                self._dirty_passanten.discard(victim)\n        except Exception:\n            pass\n\n    def _handle_probe_req(\n        self,\n        sa: str,\n        ssid_str: str,\n        rssi,\n        ch: int | None,\n        now_mono: float,\n        now_dt: datetime.datetime,\n        day_str: str,\n        iso_now: str,\n    ) -> None:\n        self._record_passant(sa, rssi, ch, now_mono, now_dt, day_str, iso_now, is_ap=False)\n        h_id = self._salted_hash(sa, day_str, prefix="c:")\n        oui = _oui_prefix(sa)\n        oui_type = ""\n        if oui in self.auto_ouis:\n            oui_type = "vehicle"\n            self._traffic_hour_vehicles.add(h_id)\n        elif oui in self.dashcam_ouis:\n            oui_type = "dashcam"\n            self._traffic_hour_dashcams.add(h_id)\n\n        self._traffic_hour_unique.add(h_id)\n        cur = self._clients_window.get(h_id)\n        if cur is None:\n            self._clients_window[h_id] = {\n                "first_m": now_mono,\n                "last_m": now_mono,\n                "oui_type": oui_type,\n                "hits": 1,\n            }\n            self._traffic_hour_passers.add(h_id)\n        else:\n            cur["last_m"] = now_mono\n            cur["hits"] += 1\n            if oui_type:\n                cur["oui_type"] = oui_type\n            self._clients_window.move_to_end(h_id)\n\n        while len(self._clients_window) > MAX_SEEN_CLIENTS:\n            self._clients_window.popitem(last=False)\n\n        # Wiederkehrende Passanten (Top-50 gehasht, nur nicht-randomisierte oder stabile Tages-Hashes)\n        if not _is_locally_administered(sa):\n            # Monats-Salz fuer echte Tages-Wiedererkennung ohne Klartext-MAC\n            month_str = day_str[:7]\n            comm_id = self._salted_hash(sa, month_str, prefix="p:")\n            rec = self.commuters.get(comm_id)\n            if rec is None:\n                self.commuters[comm_id] = {"days": [day_str], "last_day": day_str, "hits": 1}\n            else:\n                if day_str not in rec["days"]:\n                    rec["days"].append(day_str)\n                    if len(rec["days"]) > 31:\n                        rec["days"] = rec["days"][-31:]\n                rec["last_day"] = day_str\n                rec["hits"] += 1\n                self.commuters.move_to_end(comm_id)\n            while len(self.commuters) > MAX_COMMUTERS:\n                # Eintraege mit geringster Tagesanzahl zuerst verdraengen\n                victim = min(self.commuters.items(), key=lambda kv: (len(kv[1]["days"]), kv[1]["hits"]))[0]\n                self.commuters.pop(victim, None)\n\n        # Directed-Probe-PNL strikt RAM-only mit 15-Min.-TTL (NIEMALS Klartext-SSID persistieren!)\n        if ssid_str:\n            p_hash = self._salted_hash(ssid_str, day_str, prefix="pnl:")\n            ent = self._pnl_ram.get(p_hash)\n            if ent is None:\n                self._pnl_ram[p_hash] = {"hits": 1, "last_m": now_mono, "ch": ch}\n            else:\n                ent["hits"] += 1\n                ent["last_m"] = now_mono\n                ent["ch"] = ch\n                self._pnl_ram.move_to_end(p_hash)\n            while len(self._pnl_ram) > MAX_PNL_ENTRIES:\n                self._pnl_ram.popitem(last=False)\n\n    def _handle_deauth(self, ch: int | None, now_mono: float, now_dt: datetime.datetime) -> None:\n        self._deauth_ts.append(now_mono)\n        self._deauth_in_cur_bin += 1\n        self.deauth_hour_count += 1\n        cutoff = now_mono - DEAUTH_WINDOW_S\n        while self._deauth_ts and self._deauth_ts[0] < cutoff:\n            self._deauth_ts.popleft()\n\n        cur_count = len(self._deauth_ts)\n        threshold = max(12.0, 4.0 * self.deauth_ema)\n        if cur_count >= threshold and self._allow_cooldown("deauth_flood", now_mono, 120.0):\n            self.deauth_alerts += 1\n            self._record_event(\n                bucket="sicherheit",\n                severity="alarm",\n                event_type="deauth_flood",\n                summary=f"Deauth-/Disassoc-Ausreisser: {cur_count} Frames/30 s (Normalwert {self.deauth_ema:.1f}, Kanal {ch or \'?\'})",\n                details={"count_30s": cur_count, "ema": round(self.deauth_ema, 2), "channel": ch},\n                now_dt=now_dt,\n            )\n\n    def _handle_dfs_event(\n        self,\n        ap_ref: str,\n        old_ch: int | None,\n        new_ch,\n        reason: str,\n        now_mono: float,\n        now_dt: datetime.datetime,\n        day_str: str,\n    ) -> None:\n        key = f"dfs:{old_ch}->{new_ch}"\n        if not self._allow_cooldown(key, now_mono, 180.0):\n            return\n        self.dfs_hour_events += 1\n        self._record_event(\n            bucket="sicherheit",\n            severity="warn",\n            event_type="dfs_radar",\n            summary=f"5-GHz-DFS-Kanalwechsel (Radar/CSA): Kanal {old_ch} -> {new_ch}",\n            details={"old_channel": old_ch, "new_channel": new_ch, "reason": reason},\n            now_dt=now_dt,\n        )\n\n    def evaluate_blackout_jammer(\n        self,\n        now_mono: float | None = None,\n        now_dt: datetime.datetime | None = None,\n        active_window_s: float = 90.0,\n        baseline_window_s: float = 600.0,\n    ) -> dict:\n        """Blackout-vs.-Jammer-Kreuzcheck bei >= 60 % Einbruch der Baseline-APs."""\n        if now_mono is None:\n            now_mono = time.monotonic()\n        if now_dt is None:\n            now_dt = _now_berlin_dt()\n\n        with self._lock:\n            ref_2g = [k for k, (ts, b) in self._ap_last_mono.items() if b == "2g" and (now_mono - ts) <= baseline_window_s]\n            act_2g = [k for k in ref_2g if (now_mono - self._ap_last_mono[k][0]) <= active_window_s]\n            ref_all = [k for k, (ts, _) in self._ap_last_mono.items() if (now_mono - ts) <= baseline_window_s]\n            act_all = [k for k in ref_all if (now_mono - self._ap_last_mono[k][0]) <= active_window_s]\n\n            drop_2g = (1.0 - (len(act_2g) / len(ref_2g))) if len(ref_2g) >= 3 else 0.0\n            drop_all = (1.0 - (len(act_all) / len(ref_all))) if len(ref_all) >= 3 else 0.0\n\n            triggered = drop_2g >= 0.60 or drop_all >= 0.60\n            band_label = "MULTIBAND" if drop_all >= 0.60 and len(ref_all) > len(ref_2g) else "2,4 GHz"\n\n        if not triggered:\n            with self._lock:\n                self.blackout_jammer_state = "normal"\n                self.blackout_jammer_label = "Unauffaellig"\n            return {"state": "normal", "label": "Unauffaellig", "drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2)}\n\n        if callable(self.power_status_fn):\n            try:\n                pwr = self.power_status_fn() or {}\n            except Exception:\n                pwr = {"grid_ok": True, "source": "fallback"}\n        else:\n            pwr = _default_power_status(self.app_dir, self.db_path)\n\n        grid_ok = bool(pwr.get("grid_ok", True))\n        with self._lock:\n            if not grid_ok:\n                self.blackout_jammer_state = "blackout"\n                self.blackout_jammer_label = "[STROMAUSFALL-PLAUSIBEL]"\n                if self._allow_cooldown("bj:blackout", now_mono, 300.0):\n                    self._record_event(\n                        bucket="home_bnd",\n                        severity="warn",\n                        event_type="power_outage_plausible",\n                        summary=f"[STROMAUSFALL-PLAUSIBEL] AP-Einbruch {int(max(drop_2g, drop_all)*100)} % bei fehlendem Netzstrom",\n                        details={"drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2), "power": pwr},\n                        now_dt=now_dt,\n                    )\n            else:\n                self.blackout_jammer_state = "jammer"\n                self.blackout_jammer_label = f"[JAMMER-VERDACHT {band_label}]"\n                if self._allow_cooldown("bj:jammer", now_mono, 300.0):\n                    self._record_event(\n                        bucket="home_bnd",\n                        severity="alarm",\n                        event_type="jammer_suspect",\n                        summary=f"[JAMMER-VERDACHT {band_label}] AP-Einbruch {int(max(drop_2g, drop_all)*100)} % trotz Netzstrom",\n                        details={"drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2), "band": band_label},\n                        now_dt=now_dt,\n                    )\n            return {\n                "state": self.blackout_jammer_state,\n                "label": self.blackout_jammer_label,\n                "drop_2g": round(drop_2g, 2),\n                "drop_all": round(drop_all, 2),\n                "grid_ok": grid_ok,\n            }\n\n    def tick(self, now_mono: float | None = None, now_dt: datetime.datetime | None = None) -> None:\n        """Periodische Wartung (TTL-Bereinigung, Deauth-EMA, Stau, Sync zu Minute :17)."""\n        try:\n            if now_mono is None:\n                now_mono = time.monotonic()\n            if now_dt is None:\n                now_dt = _now_berlin_dt()\n\n            self._maybe_reload_config()\n            with self._lock:\n                # 1. PNL-RAM-TTL (15 Min.) strikt durchsetzen\n                pnl_cut = now_mono - PNL_TTL_S\n                expired_pnl = [k for k, v in self._pnl_ram.items() if v["last_m"] < pnl_cut]\n                for k in expired_pnl:\n                    self._pnl_ram.pop(k, None)\n\n                # 2. Verkehr-Fenster & Stau-Bewertung\n                tr_cut = now_mono - TRAFFIC_WINDOW_S\n                expired_c = [k for k, v in self._clients_window.items() if v["last_m"] < tr_cut]\n                for k in expired_c:\n                    self._clients_window.pop(k, None)\n                active_n = len(self._clients_window)\n                long_dwell = sum(\n                    1 for v in self._clients_window.values() if (v["last_m"] - v["first_m"]) >= STAU_DWELL_S\n                )\n                if active_n >= 15 or long_dwell >= 6:\n                    self.congestion_level = "stau"\n                elif active_n >= 6 or long_dwell >= 3:\n                    self.congestion_level = "maessig"\n                else:\n                    self.congestion_level = "ruhig"\n\n                # 3. BOS-Veraltung (30 Min.)\n                bos_cut = now_mono - 1800.0\n                for k in [k for k, v in self.bos_active.items() if v["last_mono"] < bos_cut]:\n                    self.bos_active.pop(k, None)\n\n                # 4. Adaptiver Deauth-EMA alle 30 s\n                if (now_mono - self._last_deauth_window_m) >= DEAUTH_WINDOW_S:\n                    # Nur normale Bins in Baseline-EMA einrechnen (Ausreisser kappen)\n                    sample = min(float(self._deauth_in_cur_bin), max(5.0, 2.0 * self.deauth_ema))\n                    self.deauth_ema = round(0.85 * self.deauth_ema + 0.15 * sample, 2)\n                    self._deauth_in_cur_bin = 0\n                    self._last_deauth_window_m = now_mono\n\n                cutoff_d = now_mono - DEAUTH_WINDOW_S\n                while self._deauth_ts and self._deauth_ts[0] < cutoff_d:\n                    self._deauth_ts.popleft()\n\n            self.evaluate_blackout_jammer(now_mono=now_mono, now_dt=now_dt)\n            self.maybe_sync(now_dt=now_dt, force=False)\n        except Exception:\n            pass\n\n    def maybe_sync(self, now_dt: datetime.datetime | None = None, force: bool = False) -> bool:\n        """Schreibt gebuendelt zu Minute :17 (oder bei force=True / SIGTERM) nach SQLite."""\n        try:\n            if now_dt is None:\n                now_dt = _now_berlin_dt()\n            hour_key = now_dt.strftime("%Y-%m-%dT%H")\n            if not force:\n                if now_dt.minute != SYNC_MINUTE:\n                    return False\n                if self._last_sync_hour_key == hour_key:\n                    return False\n\n            with self._lock:\n                baseline_batch = [\n                    dict(self.baseline[k]) for k in self._dirty_baseline if k in self.baseline\n                ]\n                self._dirty_baseline.clear()\n\n                events_batch = list(self._pending_events)\n                self._pending_events.clear()\n\n                passanten_batch = []\n                for pk in list(self._dirty_passanten):\n                    p = self.passanten.get(pk)\n                    if p is not None:\n                        passanten_batch.append(\n                            (\n                                p["passant_id"],\n                                str(p.get("mac_addr") or ""),\n                                p["oui_prefix"],\n                                p["kategorie"],\n                                p["hersteller"],\n                                p["first_ts"],\n                                p["last_ts"],\n                                int(p["visits"]),\n                                int(p["frames_total"]),\n                                json.dumps(p["days"], ensure_ascii=False),\n                                json.dumps(p["hour_hist"], ensure_ascii=False),\n                                float(p["avg_dwell_s"]),\n                                p["best_rssi"],\n                                p["last_rssi"],\n                                p["last_channel"],\n                                p["last_band"],\n                            )\n                        )\n                self._dirty_passanten.clear()\n\n                commuters_repeat = sum(1 for v in self.commuters.values() if len(v["days"]) >= 2)\n                stats_row = (\n                    f"{hour_key}:00",\n                    len(self._traffic_hour_unique),\n                    len(self._traffic_hour_passers),\n                    commuters_repeat,\n                    len(self._traffic_hour_vehicles),\n                    len(self._traffic_hour_dashcams),\n                    1 if self.blackout_jammer_state == "jammer" else 0,\n                    int(self.deauth_hour_count),\n                    int(self.dfs_hour_events),\n                )\n                if not force:\n                    self._traffic_hour_unique.clear()\n                    self._traffic_hour_passers.clear()\n                    self._traffic_hour_vehicles.clear()\n                    self._traffic_hour_dashcams.clear()\n                    self.deauth_hour_count = 0\n                    self.dfs_hour_events = 0\n\n            ensure_wlan_tables(self.db_path)\n            con = sqlite3.connect(self.db_path, timeout=5.0)\n            try:\n                con.execute("PRAGMA busy_timeout=5000;")\n                for b in baseline_batch:\n                    con.execute(\n                        """\n                        INSERT INTO alfa_baseline\n                            (bssid_key, bucket, ssid_tag, channel, security, rssi_ema, first_ts, last_ts, seen_count)\n                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)\n                        ON CONFLICT(bssid_key) DO UPDATE SET\n                            bucket=excluded.bucket,\n                            ssid_tag=excluded.ssid_tag,\n                            channel=excluded.channel,\n                            security=excluded.security,\n                            rssi_ema=excluded.rssi_ema,\n                            last_ts=excluded.last_ts,\n                            seen_count=excluded.seen_count\n                        """,\n                        (\n                            b["bssid_key"],\n                            b["bucket"],\n                            b["ssid_tag"],\n                            b["channel"],\n                            b["security"],\n                            b["rssi_ema"],\n                            b["first_ts"],\n                            b["last_ts"],\n                            b["seen_count"],\n                        ),\n                    )\n\n                con.execute(\n                    """\n                    INSERT INTO alfa_traffic_stats\n                        (bucket_ts, unique_hashed, passers_by, commuters_repeat, vehicles_oui,\n                         dashcams_oui, jam_flag, deauth_count, dfs_events)\n                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)\n                    ON CONFLICT(bucket_ts) DO UPDATE SET\n                        unique_hashed=MAX(alfa_traffic_stats.unique_hashed, excluded.unique_hashed),\n                        passers_by=MAX(alfa_traffic_stats.passers_by, excluded.passers_by),\n                        commuters_repeat=MAX(alfa_traffic_stats.commuters_repeat, excluded.commuters_repeat),\n                        vehicles_oui=MAX(alfa_traffic_stats.vehicles_oui, excluded.vehicles_oui),\n                        dashcams_oui=MAX(alfa_traffic_stats.dashcams_oui, excluded.dashcams_oui),\n                        jam_flag=MAX(alfa_traffic_stats.jam_flag, excluded.jam_flag),\n                        deauth_count=MAX(alfa_traffic_stats.deauth_count, excluded.deauth_count),\n                        dfs_events=MAX(alfa_traffic_stats.dfs_events, excluded.dfs_events)\n                    """,\n                    stats_row,\n                )\n\n                for ev in events_batch:\n                    con.execute(\n                        """\n                        INSERT INTO alfa_events\n                            (ts_berlin, bucket, severity, event_type, summary, details_json)\n                        VALUES (?, ?, ?, ?, ?, ?)\n                        """,\n                        (\n                            ev["ts_berlin"],\n                            ev["bucket"],\n                            ev["severity"],\n                            ev["event_type"],\n                            ev["summary"],\n                            ev["details_json"],\n                        ),\n                    )\n                if passanten_batch:\n                    con.executemany(\n                        """\n                        INSERT INTO alfa_passanten\n                            (passant_id, mac_addr, oui_prefix, kategorie, hersteller, first_ts, last_ts,\n                             visits, frames_total, days_json, hour_hist_json, avg_dwell_s,\n                             best_rssi, last_rssi, last_channel, last_band)\n                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                        ON CONFLICT(passant_id) DO UPDATE SET\n                            mac_addr=CASE WHEN excluded.mac_addr != \'\' THEN excluded.mac_addr ELSE alfa_passanten.mac_addr END,\n                            oui_prefix=excluded.oui_prefix,\n                            kategorie=excluded.kategorie,\n                            hersteller=excluded.hersteller,\n                            last_ts=excluded.last_ts,\n                            visits=MAX(alfa_passanten.visits, excluded.visits),\n                            frames_total=MAX(alfa_passanten.frames_total, excluded.frames_total),\n                            days_json=excluded.days_json,\n                            hour_hist_json=excluded.hour_hist_json,\n                            avg_dwell_s=excluded.avg_dwell_s,\n                            best_rssi=CASE\n                                WHEN alfa_passanten.best_rssi IS NULL THEN excluded.best_rssi\n                                WHEN excluded.best_rssi IS NULL THEN alfa_passanten.best_rssi\n                                ELSE MAX(alfa_passanten.best_rssi, excluded.best_rssi)\n                            END,\n                            last_rssi=excluded.last_rssi,\n                            last_channel=excluded.last_channel,\n                            last_band=excluded.last_band\n                        """,\n                        passanten_batch,\n                    )\n                con.commit()\n            finally:\n                con.close()\n\n            with self._lock:\n                self._last_sync_hour_key = hour_key\n                self._last_sync_ts = now_dt.isoformat(timespec="seconds")\n                self.sync_count += 1\n            return True\n        except Exception:\n            return False\n\n    def flush(self, now_dt: datetime.datetime | None = None) -> bool:\n        """Sofortiger Write-Flush (fuer SIGTERM-Shutdown und Tests)."""\n        return self.maybe_sync(now_dt=now_dt, force=True)\n\n    def _format_passanten_list(self, items: list[dict]) -> list[dict]:\n        out = []\n        for p in items:\n            vinfo = lookup_vendor_info(p.get("oui_prefix"), self._oui_db_raw)\n            out.append(\n                {\n                    "passant_id": p["passant_id"],\n                    "mac_addr": str(p.get("mac_addr") or ""),\n                    "oui_prefix": p["oui_prefix"],\n                    "kategorie": p["kategorie"],\n                    "hersteller": p["hersteller"],\n                    "beschreibung": vinfo["beschreibung"],\n                    "first_ts": p["first_ts"],\n                    "last_ts": p["last_ts"],\n                    "visits": int(p["visits"]),\n                    "frames_total": int(p["frames_total"]),\n                    "days_count": len(p.get("days") or []),\n                    "days": list(p.get("days") or [])[-14:],\n                    "hour_hist": list(p.get("hour_hist") or [0] * 24),\n                    "zeitfenster": format_hour_pattern(p.get("hour_hist")),\n                    "avg_dwell_s": round(float(p.get("avg_dwell_s") or 0.0), 1),\n                    "best_rssi": p.get("best_rssi"),\n                    "last_rssi": p.get("last_rssi"),\n                    "last_channel": p.get("last_channel"),\n                    "last_band": p.get("last_band") or "",\n                }\n            )\n        return out\n\n    def _format_ap_list(self, buckets: tuple[str, ...], limit: int = 30) -> list[dict]:\n        cands = [v for v in self.baseline.values() if v.get("bucket") in buckets]\n        def _sort_key(v: dict):\n            lr = v.get("last_rssi")\n            if lr is None and v.get("rssi_ema") is not None:\n                try:\n                    lr = int(round(float(v["rssi_ema"])))\n                except Exception:\n                    lr = None\n            return (lr if lr is not None else -999, str(v.get("last_ts") or ""))\n        cands.sort(key=_sort_key, reverse=True)\n        out = []\n        for v in cands[:limit]:\n            bssid = str(v.get("bssid_key") or "")\n            is_mac = (len(bssid) == 17 and bssid.count(":") == 5)\n            is_laa = _is_locally_administered(bssid) if is_mac else False\n            oui_pref = ("LAA" if is_laa else _oui_prefix(bssid)) if is_mac else ""\n            vinfo = lookup_vendor_info(oui_pref, self._oui_db_raw)\n            ch = v.get("channel")\n            lr = v.get("last_rssi")\n            if lr is None and v.get("rssi_ema") is not None:\n                try:\n                    lr = int(round(float(v["rssi_ema"])))\n                except Exception:\n                    lr = None\n            ssid_raw = str(v.get("ssid_tag") or "").strip()\n            out.append(\n                {\n                    "ssid": ssid_raw if ssid_raw else "(versteckt)",\n                    "bssid": bssid,\n                    "oui_prefix": oui_pref,\n                    "kategorie": vinfo["kategorie"],\n                    "hersteller": vinfo["hersteller"],\n                    "beschreibung": vinfo["beschreibung"],\n                    "channel": ch,\n                    "band": channel_to_band(ch),\n                    "security": str(v.get("security") or ""),\n                    "last_rssi": lr,\n                    "rssi_ema": v.get("rssi_ema"),\n                    "first_ts": str(v.get("first_ts") or ""),\n                    "last_ts": str(v.get("last_ts") or ""),\n                    "seen_count": int(v.get("seen_count") or 1),\n                }\n            )\n        return out\n\n    def status_snapshot(self, now_mono: float | None = None) -> dict:\n        """Kompakter JSON-Snapshot fuer /run/prepper-alfa/status.json (streng klein)."""\n        if now_mono is None:\n            now_mono = time.monotonic()\n        with self._lock:\n            pnl_cut = now_mono - PNL_TTL_S\n            pnl_active = sum(1 for v in self._pnl_ram.values() if v["last_m"] >= pnl_cut)\n            home_bnd_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "home_bnd")\n            home_iot_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "home_iot")\n            neighbor_cnt = sum(1 for v in self.baseline.values() if v["bucket"] == "neighbor")\n            commuters_repeat = sum(1 for v in self.commuters.values() if len(v["days"]) >= 2)\n            top_commuters = [\n                {"id": k, "days": len(v["days"]), "last_day": v["last_day"], "hits": v["hits"]}\n                for k, v in sorted(\n                    self.commuters.items(),\n                    key=lambda kv: (len(kv[1]["days"]), kv[1]["hits"]),\n                    reverse=True,\n                )[:10]\n            ]\n            bos_list = [\n                {\n                    "vendor": v["vendor"],\n                    "channel": v["channel"],\n                    "rssi_dbm": v["rssi_dbm"],\n                    "last_ts": v["last_ts"],\n                }\n                for v in list(self.bos_active.values())[-8:]\n            ]\n            return {\n                "engine_version": VERSION,\n                "frames_processed": self.frames_processed,\n                "sync_minute": SYNC_MINUTE,\n                "last_sync_ts": self._last_sync_ts,\n                "sync_count": self.sync_count,\n                "home": {\n                    "home_bnd_count": home_bnd_cnt,\n                    "home_iot_count": home_iot_cnt,\n                    "neighbor_baseline_count": neighbor_cnt,\n                    "evil_twin_alerts": self.evil_twin_alerts,\n                    "blackout_jammer_state": self.blackout_jammer_state,\n                    "blackout_jammer_label": self.blackout_jammer_label,\n                    "home_learning_active": self.is_home_learning(now_mono),\n                    "home_baseline_locked": self.baseline_locked,\n                    "home_bssids": sorted(\n                        k for k, v in self.baseline.items()\n                        if v.get("bucket") == "home_bnd" and not k.startswith("ap:")\n                    )[:32],\n                    "home_ssids": sorted(\n                        {\n                            str(v.get("ssid_tag") or "").strip()\n                            for v in self.baseline.values()\n                            if v.get("bucket") == "home_bnd" and str(v.get("ssid_tag") or "").strip()\n                        }\n                    )[:16],\n                    "neighbors": self._format_ap_list(("neighbor",), limit=30),\n                    "home_aps": self._format_ap_list(("home_bnd", "home_iot"), limit=20),\n                },\n                "bos": {\n                    "active_count": len(self.bos_active),\n                    "hits_total": self.bos_hits_total,\n                    "recent": bos_list,\n                },\n                "verkehr": {\n                    "active_clients_5m": len(self._clients_window),\n                    "unique_hashed_hour": len(self._traffic_hour_unique),\n                    "passers_hour": len(self._traffic_hour_passers),\n                    "vehicles_oui_hour": len(self._traffic_hour_vehicles),\n                    "dashcams_oui_hour": len(self._traffic_hour_dashcams),\n                    "commuters_tracked": len(self.commuters),\n                    "commuters_repeat": commuters_repeat,\n                    "congestion_level": self.congestion_level,\n                    "top_commuters": top_commuters,\n                    "passanten_total": len(self.passanten),\n                    "passanten_recent": self._format_passanten_list(\n                        sorted(self.passanten.values(), key=lambda p: p["last_ts"], reverse=True)[:10]\n                    ),\n                    "passanten_top": self._format_passanten_list(\n                        sorted(\n                            self.passanten.values(),\n                            key=lambda p: (int(p["visits"]), int(p["frames_total"]), p["last_ts"]),\n                            reverse=True,\n                        )[:10]\n                    ),\n                },\n                "sicherheit": {\n                    "deauth_30s": len(self._deauth_ts),\n                    "deauth_ema": round(self.deauth_ema, 2),\n                    "deauth_alerts": self.deauth_alerts,\n                    "pnl_ram_active": pnl_active,\n                    "pnl_ttl_min": int(PNL_TTL_S // 60),\n                    "dfs_events_hour": self.dfs_hour_events,\n                },\n                "recent_events": list(self._recent_events_ram)[:12],\n            }\n\n\ndef load_wlan_live(app_dir: str = DEFAULT_APP_DIR, status_path: str = DEFAULT_STATUS_PATH) -> dict:\n    """Liest /run/prepper-alfa/status.json + juengste SQLite-Eintraege fuer GET /api/drohnen/wlan."""\n    out = {\n        "ok": True,\n        "version": VERSION,\n        "scanner_state": "offline",\n        "ts": _now_berlin_dt().isoformat(timespec="seconds"),\n        "wlan": {\n            "engine_version": VERSION,\n            "sync_minute": SYNC_MINUTE,\n            "last_sync_ts": None,\n            "home": {\n                "home_bnd_count": 0,\n                "home_iot_count": 0,\n                "neighbor_baseline_count": 0,\n                "evil_twin_alerts": 0,\n                "blackout_jammer_state": "normal",\n                "blackout_jammer_label": "Unauffaellig",\n                "neighbors": [],\n                "home_aps": [],\n            },\n            "bos": {"active_count": 0, "hits_total": 0, "recent": []},\n            "verkehr": {\n                "active_clients_5m": 0,\n                "unique_hashed_hour": 0,\n                "passers_hour": 0,\n                "vehicles_oui_hour": 0,\n                "dashcams_oui_hour": 0,\n                "commuters_tracked": 0,\n                "commuters_repeat": 0,\n                "congestion_level": "ruhig",\n                "top_commuters": [],\n            },\n            "sicherheit": {\n                "deauth_30s": 0,\n                "deauth_ema": 1.0,\n                "deauth_alerts": 0,\n                "pnl_ram_active": 0,\n                "pnl_ttl_min": 15,\n                "dfs_events_hour": 0,\n            },\n            "recent_events": [],\n        },\n        "db_events": [],\n        "db_stats": [],\n        "db_baseline_count": 0,\n    }\n    try:\n        if os.path.isfile(status_path):\n            with open(status_path, "r", encoding="utf-8") as fh:\n                st = json.load(fh)\n            if isinstance(st, dict):\n                out["scanner_state"] = str(st.get("state") or "unknown")\n                if st.get("ts"):\n                    out["ts"] = str(st["ts"])\n                if isinstance(st.get("wlan"), dict):\n                    out["wlan"] = st["wlan"]\n    except Exception:\n        pass\n\n    db_path = os.path.join(app_dir, "lagezentrum.db")\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                tables = {\n                    r[0]\n                    for r in con.execute(\n                        "SELECT name FROM sqlite_master WHERE type=\'table\' "\n                        "AND name IN (\'alfa_baseline\',\'alfa_traffic_stats\',\'alfa_events\')"\n                    ).fetchall()\n                }\n                if "alfa_baseline" in tables:\n                    row = con.execute("SELECT COUNT(*) FROM alfa_baseline").fetchone()\n                    out["db_baseline_count"] = int(row[0]) if row else 0\n                if "alfa_events" in tables:\n                    rows = con.execute(\n                        "SELECT id, ts_berlin, bucket, severity, event_type, summary "\n                        "FROM alfa_events ORDER BY id DESC LIMIT 30"\n                    ).fetchall()\n                    out["db_events"] = [\n                        {\n                            "id": r[0],\n                            "ts_berlin": r[1],\n                            "bucket": r[2],\n                            "severity": r[3],\n                            "event_type": r[4],\n                            "summary": r[5],\n                        }\n                        for r in rows\n                    ]\n                if "alfa_traffic_stats" in tables:\n                    rows = con.execute(\n                        "SELECT bucket_ts, unique_hashed, passers_by, commuters_repeat, "\n                        "vehicles_oui, dashcams_oui, jam_flag, deauth_count, dfs_events "\n                        "FROM alfa_traffic_stats ORDER BY bucket_ts DESC LIMIT 24"\n                    ).fetchall()\n                    out["db_stats"] = [\n                        {\n                            "bucket_ts": r[0],\n                            "unique_hashed": r[1],\n                            "passers_by": r[2],\n                            "commuters_repeat": r[3],\n                            "vehicles_oui": r[4],\n                            "dashcams_oui": r[5],\n                            "jam_flag": r[6],\n                            "deauth_count": r[7],\n                            "dfs_events": r[8],\n                        }\n                        for r in rows\n                    ]\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    return out\n\n\ndef export_wlan_chronik(db_path: str, fmt: str = "json", limit: int = 500) -> tuple[str, str, str]:\n    """Exportiert datensparsame Chronik (alfa_events + alfa_traffic_stats) als CSV oder JSON.\n    Rueckgabe: (content_str, mime_type, filename).\n    """\n    fmt_l = str(fmt or "json").strip().lower()\n    if fmt_l not in ("csv", "json"):\n        fmt_l = "json"\n    lim = max(1, min(5000, int(limit or 500)))\n    events = []\n    stats = []\n\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                tables = {\n                    r[0]\n                    for r in con.execute(\n                        "SELECT name FROM sqlite_master WHERE type=\'table\' "\n                        "AND name IN (\'alfa_traffic_stats\',\'alfa_events\')"\n                    ).fetchall()\n                }\n                if "alfa_events" in tables:\n                    for r in con.execute(\n                        "SELECT id, ts_berlin, bucket, severity, event_type, summary, details_json "\n                        "FROM alfa_events ORDER BY id DESC LIMIT ?",\n                        (lim,),\n                    ).fetchall():\n                        events.append({\n                            "id": r[0],\n                            "ts_berlin": r[1],\n                            "bucket": r[2],\n                            "severity": r[3],\n                            "event_type": r[4],\n                            "summary": r[5],\n                            "details_json": r[6],\n                        })\n                if "alfa_traffic_stats" in tables:\n                    for r in con.execute(\n                        "SELECT bucket_ts, unique_hashed, passers_by, commuters_repeat, "\n                        "vehicles_oui, dashcams_oui, jam_flag, deauth_count, dfs_events "\n                        "FROM alfa_traffic_stats ORDER BY bucket_ts DESC LIMIT ?",\n                        (lim,),\n                    ).fetchall():\n                        stats.append({\n                            "bucket_ts": r[0],\n                            "unique_hashed": r[1],\n                            "passers_by": r[2],\n                            "commuters_repeat": r[3],\n                            "vehicles_oui": r[4],\n                            "dashcams_oui": r[5],\n                            "jam_flag": r[6],\n                            "deauth_count": r[7],\n                            "dfs_events": r[8],\n                        })\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    stamp = _now_berlin_dt().strftime("%Y%m%d-%H%M")\n    if fmt_l == "csv":\n        buf = io.StringIO()\n        w = csv.writer(buf, delimiter=";", lineterminator="\\n")\n        w.writerow(["typ", "zeit_berlin", "topf", "stufe", "ereignis", "zusammenfassung", "details"])\n        for ev in events:\n            w.writerow([\n                "event",\n                ev["ts_berlin"],\n                ev["bucket"],\n                ev["severity"],\n                ev["event_type"],\n                ev["summary"],\n                ev["details_json"],\n            ])\n        for st in stats:\n            w.writerow([\n                "stats",\n                st["bucket_ts"],\n                "verkehr",\n                "warn" if st["jam_flag"] else "info",\n                "stundensumme",\n                f"unique={st[\'unique_hashed\']},passanten={st[\'passers_by\']},pendler={st[\'commuters_repeat\']},"\n                f"kfz={st[\'vehicles_oui\']},dashcam={st[\'dashcams_oui\']},deauth={st[\'deauth_count\']},dfs={st[\'dfs_events\']}",\n                json.dumps(st, ensure_ascii=False, separators=(",", ":")),\n            ])\n        return buf.getvalue(), "text/csv; charset=utf-8", f"alfa-wlan-chronik-{stamp}.csv"\n\n    payload = {\n        "version": VERSION,\n        "exported_berlin": _now_berlin_dt().isoformat(timespec="seconds"),\n        "privacy_note": "Nur aggregierte Zaehler, gesalzene Kurz-Hashes und eigene Heim-Tags; keine fremden Klartext-MACs/SSIDs.",\n        "events": events,\n        "traffic_stats": stats,\n    }\n    raw = json.dumps(payload, ensure_ascii=False, indent=2)\n    return raw, "application/json; charset=utf-8", f"alfa-wlan-chronik-{stamp}.json"\n\n\ndef _match_passant_filter(kategorie: str, kat_filter: str | None) -> bool:\n    if not kat_filter or kat_filter in ("alle", "all"):\n        return True\n    k = str(kategorie or "").strip().lower()\n    f = str(kat_filter).strip().lower()\n    if f in ("kfz", "kfz_dashcam", "auto"):\n        return k in ("kfz", "dashcam")\n    return k == f\n\n\ndef load_passanten_live(\n    app_dir: str = DEFAULT_APP_DIR,\n    status_path: str = DEFAULT_STATUS_PATH,\n    kat: str | None = None,\n) -> dict:\n    """Liefert letzte 10 & Top 10 Passanten (Live-RAM + SQLite kombiniert) mit Klartext-Herstellerinfos."""\n    oui_db = load_oui_db_file(os.path.join(app_dir, "alfa_oui_db.json"))\n    merged = {}\n\n    db_path = os.path.join(app_dir, "lagezentrum.db")\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                has_tbl = con.execute(\n                    "SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=\'alfa_passanten\'"\n                ).fetchone()\n                if has_tbl:\n                    pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}\n                    mac_sel = "mac_addr" if "mac_addr" in pcols else "\'\'"\n                    rows = con.execute(\n                        f"""\n                        SELECT passant_id, oui_prefix, kategorie, hersteller, first_ts, last_ts,\n                               visits, frames_total, days_json, hour_hist_json, avg_dwell_s,\n                               best_rssi, last_rssi, last_channel, last_band, {mac_sel}\n                        FROM alfa_passanten\n                        ORDER BY last_ts DESC\n                        LIMIT ?\n                        """,\n                        (MAX_PASSANTEN_RAM,),\n                    ).fetchall()\n                    for r in rows:\n                        pid = str(r[0])\n                        try:\n                            days = json.loads(r[8]) if r[8] else []\n                            if not isinstance(days, list):\n                                days = []\n                        except Exception:\n                            days = []\n                        try:\n                            hhist = json.loads(r[9]) if r[9] else [0] * 24\n                            if not isinstance(hhist, list) or len(hhist) != 24:\n                                hhist = [0] * 24\n                        except Exception:\n                            hhist = [0] * 24\n                        vinfo = lookup_vendor_info(r[1], oui_db)\n                        merged[pid] = {\n                            "passant_id": pid,\n                            "mac_addr": str(r[15] or ""),\n                            "oui_prefix": str(r[1] or ""),\n                            "kategorie": str(r[2] or vinfo["kategorie"]),\n                            "hersteller": str(r[3] or vinfo["hersteller"]),\n                            "beschreibung": vinfo["beschreibung"],\n                            "first_ts": str(r[4] or ""),\n                            "last_ts": str(r[5] or ""),\n                            "visits": max(1, int(r[6] or 1)),\n                            "frames_total": max(1, int(r[7] or 1)),\n                            "days_count": len(days),\n                            "zeitfenster": format_hour_pattern(hhist),\n                            "avg_dwell_s": round(float(r[10] or 0.0), 1),\n                            "best_rssi": int(r[11]) if r[11] is not None else None,\n                            "last_rssi": int(r[12]) if r[12] is not None else None,\n                            "last_channel": int(r[13]) if r[13] is not None else None,\n                            "last_band": str(r[14] or ""),\n                        }\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    ram_total = 0\n    try:\n        if os.path.isfile(status_path):\n            with open(status_path, "r", encoding="utf-8") as fh:\n                st = json.load(fh)\n            verk = ((st or {}).get("wlan") or {}).get("verkehr") or {}\n            ram_total = int(verk.get("passanten_total") or 0)\n            for lst_key in ("passanten_recent", "passanten_top"):\n                for item in (verk.get(lst_key) or []):\n                    if not isinstance(item, dict) or not item.get("passant_id"):\n                        continue\n                    pid = str(item["passant_id"])\n                    vinfo = lookup_vendor_info(item.get("oui_prefix"), oui_db)\n                    cand = {\n                        "passant_id": pid,\n                        "mac_addr": str(item.get("mac_addr") or ""),\n                        "oui_prefix": str(item.get("oui_prefix") or ""),\n                        "kategorie": str(item.get("kategorie") or vinfo["kategorie"]),\n                        "hersteller": str(item.get("hersteller") or vinfo["hersteller"]),\n                        "beschreibung": str(item.get("beschreibung") or vinfo["beschreibung"]),\n                        "first_ts": str(item.get("first_ts") or ""),\n                        "last_ts": str(item.get("last_ts") or ""),\n                        "visits": max(1, int(item.get("visits") or 1)),\n                        "frames_total": max(1, int(item.get("frames_total") or 1)),\n                        "days_count": int(item.get("days_count") or len(item.get("days") or []) or 1),\n                        "zeitfenster": str(item.get("zeitfenster") or format_hour_pattern(item.get("hour_hist"))),\n                        "avg_dwell_s": round(float(item.get("avg_dwell_s") or 0.0), 1),\n                        "best_rssi": item.get("best_rssi"),\n                        "last_rssi": item.get("last_rssi"),\n                        "last_channel": item.get("last_channel"),\n                        "last_band": str(item.get("last_band") or ""),\n                    }\n                    old = merged.get(pid)\n                    if old is None or cand["last_ts"] >= old["last_ts"] or cand["frames_total"] >= old["frames_total"]:\n                        if old is not None and not cand.get("mac_addr") and old.get("mac_addr"):\n                            cand["mac_addr"] = old["mac_addr"]\n                        merged[pid] = cand\n    except Exception:\n        pass\n\n    kat_norm = str(kat or "alle").strip().lower() or "alle"\n    filtered = [p for p in merged.values() if _match_passant_filter(p.get("kategorie", ""), kat_norm)]\n    recent_10 = sorted(filtered, key=lambda p: p["last_ts"], reverse=True)[:10]\n    top_10 = sorted(\n        filtered,\n        key=lambda p: (int(p["visits"]), int(p["frames_total"]), p["last_ts"]),\n        reverse=True,\n    )[:10]\n\n    return {\n        "ok": True,\n        "version": VERSION,\n        "filter": kat_norm,\n        "total": max(len(merged), ram_total) if kat_norm in ("alle", "all") else len(filtered),\n        "filtered_count": len(filtered),\n        "recent_10": recent_10,\n        "top_10": top_10,\n    }\n\n\ndef export_passanten_csv(\n    app_dir: str = DEFAULT_APP_DIR,\n    status_path: str = DEFAULT_STATUS_PATH,\n    kat: str | None = None,\n) -> tuple[str, str, str]:\n    """Exportiert die Passanten-Liste als UTF-8 CSV (nur gehashte Kurz-ID, nie Klartext-MAC)."""\n    data = load_passanten_live(app_dir=app_dir, status_path=status_path, kat=kat)\n    oui_db = load_oui_db_file(os.path.join(app_dir, "alfa_oui_db.json"))\n    by_id = {}\n    for p in data.get("recent_10", []) + data.get("top_10", []):\n        by_id[p["passant_id"]] = p\n\n    db_path = os.path.join(app_dir, "lagezentrum.db")\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                has_tbl = con.execute(\n                    "SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=\'alfa_passanten\'"\n                ).fetchone()\n                if has_tbl:\n                    pcols = {row[1] for row in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}\n                    mac_sel = "mac_addr" if "mac_addr" in pcols else "\'\'"\n                    rows = con.execute(\n                        f"""\n                        SELECT passant_id, oui_prefix, kategorie, hersteller, first_ts, last_ts,\n                               visits, frames_total, days_json, hour_hist_json, avg_dwell_s,\n                               best_rssi, last_rssi, last_channel, last_band, {mac_sel}\n                        FROM alfa_passanten\n                        ORDER BY visits DESC, last_ts DESC\n                        LIMIT 2000\n                        """\n                    ).fetchall()\n                    for r in rows:\n                        pid = str(r[0])\n                        if pid in by_id:\n                            continue\n                        if not _match_passant_filter(str(r[2] or ""), kat):\n                            continue\n                        try:\n                            days = json.loads(r[8]) if r[8] else []\n                        except Exception:\n                            days = []\n                        try:\n                            hhist = json.loads(r[9]) if r[9] else [0] * 24\n                        except Exception:\n                            hhist = [0] * 24\n                        vinfo = lookup_vendor_info(r[1], oui_db)\n                        by_id[pid] = {\n                            "passant_id": pid,\n                            "mac_addr": str(r[15] or ""),\n                            "oui_prefix": str(r[1] or ""),\n                            "kategorie": str(r[2] or vinfo["kategorie"]),\n                            "hersteller": str(r[3] or vinfo["hersteller"]),\n                            "beschreibung": vinfo["beschreibung"],\n                            "first_ts": str(r[4] or ""),\n                            "last_ts": str(r[5] or ""),\n                            "visits": max(1, int(r[6] or 1)),\n                            "frames_total": max(1, int(r[7] or 1)),\n                            "days_count": len(days) if isinstance(days, list) else 1,\n                            "zeitfenster": format_hour_pattern(hhist),\n                            "avg_dwell_s": round(float(r[10] or 0.0), 1),\n                            "best_rssi": r[11],\n                            "last_rssi": r[12],\n                            "last_channel": r[13],\n                            "last_band": str(r[14] or ""),\n                        }\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    rows_sorted = sorted(by_id.values(), key=lambda p: (int(p["visits"]), p["last_ts"]), reverse=True)\n    buf = io.StringIO()\n    w = csv.writer(buf)\n    w.writerow([\n        "passant_id", "mac_addr", "oui_prefix", "hersteller", "kategorie", "beschreibung",\n        "besuche", "frames", "tage", "zeitfenster", "verweildauer_s",\n        "bester_pegel_dbm", "letzter_pegel_dbm", "kanal", "band",\n        "erster_kontakt", "letzter_kontakt",\n    ])\n    for p in rows_sorted:\n        w.writerow([\n            p.get("passant_id", ""),\n            p.get("mac_addr", ""),\n            p.get("oui_prefix", ""),\n            p.get("hersteller", ""),\n            p.get("kategorie", ""),\n            p.get("beschreibung", ""),\n            p.get("visits", 1),\n            p.get("frames_total", 1),\n            p.get("days_count", 1),\n            p.get("zeitfenster", ""),\n            p.get("avg_dwell_s", 0.0),\n            "" if p.get("best_rssi") is None else p.get("best_rssi"),\n            "" if p.get("last_rssi") is None else p.get("last_rssi"),\n            "" if p.get("last_channel") is None else p.get("last_channel"),\n            p.get("last_band", ""),\n            p.get("first_ts", ""),\n            p.get("last_ts", ""),\n        ])\n    ts_tag = _now_berlin_dt().strftime("%Y%m%d-%H%M%S")\n    return buf.getvalue(), "text/csv; charset=utf-8", f"alfa-passanten-{ts_tag}.csv"\n\n\ndef lock_home_baseline_files(\n    app_dir: str = DEFAULT_APP_DIR,\n    status_path: str = DEFAULT_STATUS_PATH,\n) -> dict:\n    """Uebernimmt aktuelle home_bnd/home_iot-BSSIDs aus SQLite + status.json in alfa_wlan_config.json."""\n    cfg_path = os.path.join(app_dir, "alfa_wlan_config.json")\n    cfg = {}\n    try:\n        if os.path.isfile(cfg_path):\n            with open(cfg_path, "r", encoding="utf-8") as fh:\n                data = json.load(fh)\n            if isinstance(data, dict):\n                cfg = data\n    except Exception:\n        cfg = {}\n\n    home_bssids = {_norm_mac(m) for m in (cfg.get("home_bssids") or []) if _norm_mac(m)}\n    iot_bssids = {_norm_mac(m) for m in (cfg.get("iot_bssids") or []) if _norm_mac(m)}\n    home_ssids = set(DEFAULT_HOME_SSIDS) | {str(s).strip() for s in (cfg.get("home_ssids") or []) if str(s).strip()}\n    iot_ssids = {str(s).strip() for s in (cfg.get("home_iot_ssids") or []) if str(s).strip()}\n\n    db_path = os.path.join(app_dir, "lagezentrum.db")\n    try:\n        if os.path.isfile(db_path):\n            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)\n            try:\n                has_tbl = con.execute(\n                    "SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=\'alfa_baseline\'"\n                ).fetchone()\n                if has_tbl:\n                    rows = con.execute(\n                        "SELECT bssid_key, bucket, ssid_tag FROM alfa_baseline WHERE bucket IN (\'home_bnd\',\'home_iot\')"\n                    ).fetchall()\n                    for bk, bkt, stag in rows:\n                        bk_s = str(bk or "")\n                        st_s = str(stag or "").strip()\n                        if bkt == "home_bnd":\n                            if not bk_s.startswith("ap:") and _norm_mac(bk_s):\n                                home_bssids.add(_norm_mac(bk_s))\n                            if st_s:\n                                home_ssids.add(st_s)\n                        elif bkt == "home_iot":\n                            if not bk_s.startswith("ap:") and _norm_mac(bk_s):\n                                iot_bssids.add(_norm_mac(bk_s))\n                            if st_s:\n                                iot_ssids.add(st_s)\n            finally:\n                con.close()\n    except Exception:\n        pass\n\n    try:\n        if os.path.isfile(status_path):\n            with open(status_path, "r", encoding="utf-8") as fh:\n                st = json.load(fh)\n            h = ((st or {}).get("wlan") or {}).get("home") or {}\n            for m in (h.get("home_bssids") or []):\n                nm = _norm_mac(m)\n                if nm:\n                    home_bssids.add(nm)\n            for s in (h.get("home_ssids") or []):\n                ss = str(s).strip()\n                if ss:\n                    home_ssids.add(ss)\n    except Exception:\n        pass\n\n    out_cfg = {\n        "baseline_locked": True,\n        "locked_at": _now_berlin_dt().isoformat(timespec="seconds"),\n        "home_rssi_threshold_dbm": int(cfg.get("home_rssi_threshold_dbm", cfg.get("home_rssi_threshold", -55))),\n        "home_ssids": sorted(home_ssids),\n        "home_iot_ssids": sorted(iot_ssids),\n        "home_bssids": sorted(home_bssids),\n        "iot_bssids": sorted(iot_bssids),\n    }\n    tmp = cfg_path + ".tmp"\n    with open(tmp, "w", encoding="utf-8") as fh:\n        json.dump(out_cfg, fh, ensure_ascii=False, indent=2)\n    os.replace(tmp, cfg_path)\n    return {\n        "ok": True,\n        "version": VERSION,\n        "baseline_locked": True,\n        "home_bssids_count": len(home_bssids),\n        "iot_bssids_count": len(iot_bssids),\n        "home_ssids": sorted(home_ssids),\n        "locked_at": out_cfg["locked_at"],\n    }\n'

S4C_STYLE_CSS = r"""
/* alfa-stufe4c: Ruhiges iPhone-Listenlayout, einheitliche Kachel-Koepfe & 0 Ueberlauf */
.dr-wrap, .card, .dr-wlan-body,
#drWlanHomeCard, #drWlanBosCard, #drWlanVerkehrCard, #drWlanSicherheitCard, #drArchivCard, #drMapCard {
  max-width: 100% !important;
  min-width: 0 !important;
  box-sizing: border-box !important;
  overflow-x: hidden !important;
}
.card * {
  box-sizing: border-box;
  min-width: 0;
}
.card h2 {
  display: flex !important;
  align-items: center !important;
  justify-content: space-between !important;
  gap: 8px !important;
  flex-wrap: nowrap !important;
  font-size: 14px !important;
  font-weight: 600 !important;
  line-height: 1.3 !important;
  margin: 0 0 8px 0 !important;
}
.card h2 > span:first-child {
  flex: 1 1 auto !important;
  min-width: 0 !important;
  overflow-wrap: break-word !important;
  word-break: break-word !important;
}
.card h2 .dr-badge,
.card h2 .dr-muted,
.card h2 .zi-tgl,
.card h2 button {
  flex-shrink: 0 !important;
  white-space: nowrap !important;
}
.dr-subhead {
  font-size: 12.5px;
  font-weight: 600;
  color: #e2e8f0;
  margin: 8px 0 4px 0;
}
.dr-row, .dr-v {
  font-size: 12px;
}
.dr-k, .dr-muted, .dr-badge {
  font-size: 11px !important;
}
.dr-btn, .dr-kat-btn {
  font-size: 11.5px !important;
  padding: 4px 8px !important;
  max-width: 100%;
  box-sizing: border-box;
}
#drWvKatBar, .dr-btn-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.dr-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: 8px;
  width: 100%;
  max-width: 100%;
}
.dr-plist, .dr-ev-list, .dr-nb-list, .dr-bos-list {
  display: flex;
  flex-direction: column;
  width: 100%;
  max-width: 100%;
  box-sizing: border-box;
}
.dr-plist-row, .dr-ev-row, .dr-nb-row, .dr-bos-row {
  width: 100%;
  max-width: 100%;
  padding: 7px 2px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  box-sizing: border-box;
}
.dr-plist-row:last-child, .dr-ev-row:last-child, .dr-nb-row:last-child, .dr-bos-row:last-child {
  border-bottom: none;
}
.dr-plist-click {
  cursor: pointer;
}
.dr-plist-click.is-open {
  background: rgba(56, 189, 248, 0.08);
  border-radius: 4px;
  padding-left: 4px;
  padding-right: 4px;
}
.dr-plist-top {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.dr-plist-name {
  font-size: 12px;
  font-weight: 600;
  color: #f1f5f9;
  overflow-wrap: break-word;
  word-break: break-word;
  min-width: 0;
}
.dr-plist-meta {
  font-size: 11px;
  white-space: nowrap;
  flex-shrink: 0;
  color: #cbd5e1;
  opacity: 0.92;
}
.dr-plist-sub {
  font-size: 11px;
  color: #94a3b8;
  opacity: 0.88;
  margin-top: 2px;
  line-height: 1.35;
  overflow-wrap: break-word;
  word-break: break-word;
}
.dr-mac {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px;
  color: #cbd5e1;
}
.dr-plist-detail {
  width: 100%;
  max-width: 100%;
  box-sizing: border-box;
  font-size: 11px;
  line-height: 1.45;
  color: #cbd5e1;
  white-space: normal;
  overflow-wrap: break-word;
  word-break: break-word;
  padding: 6px 8px;
  margin: 5px 0 2px 0;
  border-left: 2px solid #60a5fa;
  background: rgba(255, 255, 255, 0.03);
}
.dr-plist-detail-title {
  font-size: 12px;
  font-weight: 600;
  color: #f8fafc;
  margin-bottom: 3px;
}
.dr-ev-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: #94a3b8;
  margin-bottom: 2px;
}
.dr-ev-msg {
  font-size: 12px;
  line-height: 1.35;
  color: #e2e8f0;
  white-space: normal;
  overflow-wrap: break-word;
  word-break: break-word;
}
.dr-sev-pill {
  display: inline-block;
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid #475569;
  color: #cbd5e1;
  background: rgba(15, 23, 42, 0.7);
}
.dr-sev-alarm {
  border-color: #ef4444;
  color: #fca5a5;
  background: rgba(127, 29, 29, 0.35);
}
.dr-sev-warn {
  border-color: #eab308;
  color: #fde047;
  background: rgba(113, 63, 18, 0.35);
}
.dr-sev-info {
  border-color: #38bdf8;
  color: #bae6fd;
  background: rgba(12, 74, 110, 0.3);
}
"""

S4C_WLAN_JS = r"""
(function(){
  "use strict";
  var openNbBssid = null;
  var lastWlanData = null;

  function esc4c(s){
    return String(s == null ? "" : s)
      .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
      .replace(/"/g,"&quot;").replace(/'/g,"&#39;");
  }
  function setT(id, val){
    var el = document.getElementById(id);
    if(el) el.textContent = String(val == null ? "–" : val);
  }
  function fmtShortTs(ts){
    var s = String(ts || "");
    if(s.length >= 16) return s.slice(11, 16);
    return s || "–";
  }
  function fmtFullTs(ts){
    var s = String(ts || "");
    if(s.length >= 19) return s.slice(5, 10) + " " + s.slice(11, 19);
    return s || "–";
  }
  function bucketLabel(b){
    var m = {
      home_bnd: "Heim-WLAN",
      home_iot: "Heim-IoT",
      bos: "BOS",
      bos_behoerden: "BOS",
      verkehr: "Verkehr",
      sicherheit: "Sicherheit",
      neighbor: "Nachbar-WLAN"
    };
    return m[String(b || "").toLowerCase()] || String(b || "WLAN");
  }
  function sevInfo(sev){
    var k = String(sev || "info").toLowerCase();
    if(k === "alarm" || k === "kritisch" || k === "rot") return {cls: "dr-sev-pill dr-sev-alarm", txt: "Alarm"};
    if(k === "warn" || k === "warnung" || k === "gelb") return {cls: "dr-sev-pill dr-sev-warn", txt: "Warnung"};
    return {cls: "dr-sev-pill dr-sev-info", txt: "Hinweis"};
  }
  function niceLabel(s){
    var t = String(s || "Unauffällig");
    return t.replace(/Unauffaellig/g, "Unauffällig").replace(/maessig/g, "mäßig");
  }

  function renderNeighbors(neighbors, homeAps){
    var cntEl = document.getElementById("drWhNbListCnt");
    var listEl = document.getElementById("drWhNbList");
    var homeEl = document.getElementById("drWhHomeAps");
    var nb = Array.isArray(neighbors) ? neighbors : [];
    var ha = Array.isArray(homeAps) ? homeAps : [];

    if(homeEl){
      if(!ha.length){
        homeEl.textContent = "Heim-WLANs: noch keine APs im Scan.";
      }else{
        var hp = [];
        for(var j=0;j<Math.min(8, ha.length);j++){
          var a = ha[j];
          hp.push(esc4c(a.ssid || "(versteckt)") + (a.channel != null ? (" (K" + esc4c(a.channel) + ")") : "") +
            (a.last_rssi != null ? (" " + esc4c(a.last_rssi) + " dBm") : ""));
        }
        homeEl.innerHTML = "<b>Heim-APs:</b> " + hp.join(" · ");
      }
    }

    if(cntEl) cntEl.textContent = String(nb.length);
    if(!listEl) return;
    if(!nb.length){
      listEl.innerHTML = '<div class="dr-plist-sub">Noch keine Nachbar-WLANs erfasst.</div>';
      return;
    }
    var html = [];
    for(var i=0;i<nb.length;i++){
      var n = nb[i];
      var bssid = String(n.bssid || "");
      var isOpen = (openNbBssid && openNbBssid === bssid);
      var metaParts = [];
      if(n.channel != null) metaParts.push("K" + n.channel);
      if(n.last_rssi != null) metaParts.push(n.last_rssi + " dBm");
      var subParts = [];
      if(n.hersteller) subParts.push(esc4c(n.hersteller));
      if(bssid) subParts.push('<span class="dr-mac">' + esc4c(bssid) + '</span>');
      if(n.band) subParts.push(esc4c(n.band));
      subParts.push(esc4c(fmtShortTs(n.last_ts)));

      html.push(
        '<div class="dr-plist-row dr-nb-row dr-plist-click' + (isOpen ? ' is-open' : '') + '" data-nb-bssid="' + esc4c(bssid) + '">'
        + '<div class="dr-plist-top">'
        + '<span class="dr-plist-name">' + (isOpen ? '▾ ' : '▸ ') + esc4c(n.ssid || "(versteckt)") + '</span>'
        + '<span class="dr-plist-meta">' + esc4c(metaParts.join(" · ") || "–") + '</span>'
        + '</div>'
        + '<div class="dr-plist-sub">' + subParts.join(" · ") + '</div>'
        + (isOpen ? (
            '<div class="dr-plist-detail">'
            + '<div class="dr-plist-detail-title">' + esc4c(n.ssid || "(versteckt)") + ' · <span class="dr-badge">' + esc4c(n.hersteller || "Unbekannt") + '</span></div>'
            + '<div>BSSID: <span class="dr-mac">' + esc4c(bssid || "–") + '</span> · OUI: <span class="dr-mac">' + esc4c(n.oui_prefix || "–") + '</span></div>'
            + '<div style="margin:3px 0">' + esc4c(n.beschreibung || "Kein Eintrag in der lokalen Hersteller-Datenbank.") + '</div>'
            + '<div>Kanal/Band: <b>' + esc4c((n.channel != null ? ("K" + n.channel) : "–") + (n.band ? (" (" + n.band + ")") : "")) + '</b>'
            + (n.security ? (' · Sicherheit: <b>' + esc4c(n.security) + '</b>') : '')
            + ' · Pegel: <b>' + esc4c(n.last_rssi != null ? (n.last_rssi + " dBm") : "–") + '</b></div>'
            + '<div>Erstkontakt: ' + esc4c(fmtFullTs(n.first_ts)) + ' · Letztkontakt: ' + esc4c(fmtFullTs(n.last_ts)) + '</div>'
            + '</div>'
          ) : '')
        + '</div>'
      );
    }
    listEl.innerHTML = html.join("");
  }

  function renderWlan(d){
    try{
      lastWlanData = d;
      var w = (d && d.wlan) || {};
      var h = w.home || {};
      var b = w.bos || {};
      var v = w.verkehr || {};
      var s = w.sicherheit || {};

      setT("drWhBnd", h.home_bnd_count != null ? h.home_bnd_count : 0);
      setT("drWhIot", h.home_iot_count != null ? h.home_iot_count : 0);
      setT("drWhNb", h.neighbor_baseline_count != null ? h.neighbor_baseline_count : 0);
      setT("drWhEt", h.evil_twin_alerts != null ? h.evil_twin_alerts : 0);
      setT("drWhBj", niceLabel(h.blackout_jammer_label || "Unauffällig"));
      setT("drWhSync", w.last_sync_ts ? String(w.last_sync_ts).slice(11, 19) : "Minute :17");

      var hBadge = document.getElementById("drWlanHomeBadge");
      var hAlert = document.getElementById("drWlanHomeAlert");
      var bjState = String(h.blackout_jammer_state || "normal");
      var etCnt = Number(h.evil_twin_alerts || 0);
      if(hBadge){
        if(bjState === "jammer" || etCnt > 0){
          hBadge.className = "dr-badge dr-err";
          hBadge.textContent = bjState === "jammer" ? niceLabel(h.blackout_jammer_label) : ("! Evil-Twin (" + etCnt + ")");
        }else if(bjState === "blackout"){
          hBadge.className = "dr-badge dr-warn";
          hBadge.textContent = niceLabel(h.blackout_jammer_label || "Stromausfall-plausibel");
        }else{
          hBadge.className = "dr-badge dr-ok";
          hBadge.textContent = "Unauffällig";
        }
      }
      if(hAlert){
        if(bjState !== "normal" || etCnt > 0){
          hAlert.style.display = "block";
          hAlert.textContent = "! Hinweis Topf 1: " + niceLabel(h.blackout_jammer_label || "") + (etCnt > 0 ? (" · Evil-Twin-Alarme: " + etCnt) : "");
        }else{
          hAlert.style.display = "none";
        }
      }

      renderNeighbors(h.neighbors, h.home_aps);

      setT("drWbTotal", b.hits_total != null ? b.hits_total : 0);
      setT("drWlanBosBadge", String(b.active_count != null ? b.active_count : 0) + " aktiv");
      var wbBody = document.getElementById("drWbBody");
      var bosList = Array.isArray(b.recent) ? b.recent : [];
      if(wbBody){
        if(!bosList.length){
          wbBody.innerHTML = '<div class="dr-plist-sub">Aktuell keine BOS-Router erkannt.</div>';
        }else{
          var rws = [];
          for(var i=0;i<bosList.length;i++){
            var it = bosList[i];
            var metaB = [];
            if(it.channel != null) metaB.push("K" + it.channel);
            if(it.rssi_dbm != null) metaB.push(it.rssi_dbm + " dBm");
            rws.push(
              '<div class="dr-plist-row dr-bos-row">'
              + '<div class="dr-plist-top">'
              + '<span class="dr-plist-name">' + esc4c(it.vendor || "BOS-Router") + '</span>'
              + '<span class="dr-plist-meta">' + esc4c(metaB.join(" · ") || "–") + '</span>'
              + '</div>'
              + '<div class="dr-plist-sub">Zuletzt gesehen: ' + esc4c(String(it.last_ts || "").slice(11, 19) || "–") + '</div>'
              + '</div>'
            );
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
      setT("drWvCong", niceLabel(cong));
      var vBadge = document.getElementById("drWlanVerkehrBadge");
      if(vBadge){
        vBadge.className = "dr-badge " + (cong === "stau" ? "dr-warn" : (cong === "maessig" ? "" : "dr-ok"));
        vBadge.textContent = niceLabel(cong);
      }
      var topEl = document.getElementById("drWvTop");
      var topC = Array.isArray(v.top_commuters) ? v.top_commuters : [];
      if(topEl){
        if(!topC.length){
          topEl.textContent = "Keine wiederkehrenden Passanten im Fenster.";
        }else{
          var chips = [];
          for(var j=0;j<topC.length;j++){
            chips.push(esc4c(topC[j].id) + " (" + esc4c(topC[j].days) + "T)");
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
          evBody.innerHTML = '<div class="dr-plist-sub">Noch keine Chronik-Einträge.</div>';
        }else{
          var er = [];
          for(var k=0;k<Math.min(15, evList.length);k++){
            var e = evList[k];
            var sv = sevInfo(e.severity);
            er.push(
              '<div class="dr-ev-row">'
              + '<div class="dr-ev-top">'
              + '<span>' + esc4c(String(e.ts_berlin || "").slice(11, 19) || "–") + '</span>'
              + '<span>·</span>'
              + '<span>' + esc4c(bucketLabel(e.bucket)) + '</span>'
              + '<span class="' + sv.cls + '">' + esc4c(sv.txt) + '</span>'
              + '</div>'
              + '<div class="dr-ev-msg">' + esc4c(e.summary || "") + '</div>'
              + '</div>'
            );
          }
          evBody.innerHTML = er.join("");
        }
      }
    }catch(_e){}
  }

  document.addEventListener("click", function(ev){
    var t = ev.target;
    if(!t || !t.closest) return;
    var nbRow = t.closest(".dr-nb-row");
    if(nbRow){
      var bssid = nbRow.getAttribute("data-nb-bssid");
      openNbBssid = (openNbBssid === bssid) ? null : bssid;
      if(lastWlanData) renderWlan(lastWlanData);
    }
  });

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

S4C_PASSANTEN_JS = r"""
(function(){
  "use strict";
  var curKat = "alle";
  var openRecentId = null;
  var openTopId = null;
  var lastData = null;

  function esc4c(s){
    return String(s == null ? "" : s)
      .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")
      .replace(/"/g,"&quot;").replace(/'/g,"&#39;");
  }
  function katLabel(k){
    var m = {
      kfz: "Kfz",
      dashcam: "Dashcam",
      smartphone: "Smartphone",
      bos: "BOS",
      drohne: "Drohne",
      router: "Router",
      iot: "IoT",
      zufalls_mac: "Zufalls-MAC",
      unbekannt: "Unbekannt"
    };
    return m[String(k || "").toLowerCase()] || String(k || "Unbekannt");
  }
  function fmtShortTs(ts){
    var s = String(ts || "");
    if(s.length >= 16) return s.slice(11, 16);
    return s || "–";
  }
  function fmtFullTs(ts){
    var s = String(ts || "");
    if(s.length >= 19) return s.slice(5, 10) + " " + s.slice(11, 19);
    return s || "–";
  }
  function fmtDwell(sec){
    var n = Number(sec || 0);
    if(!isFinite(n) || n <= 0) return "< 1 s";
    if(n < 60) return Math.round(n) + " s";
    return (n / 60).toFixed(1) + " Min.";
  }
  function detailHtml(p){
    var chTxt = (p.last_channel != null ? ("K" + p.last_channel) : "–") + (p.last_band ? (" (" + p.last_band + ")") : "");
    var bestR = p.best_rssi != null ? (p.best_rssi + " dBm") : "–";
    var lastR = p.last_rssi != null ? (p.last_rssi + " dBm") : "–";
    var macTxt = p.mac_addr ? String(p.mac_addr) : "–";
    return '<div class="dr-plist-detail">'
      + '<div class="dr-plist-detail-title">' + esc4c(p.hersteller) + ' · <span class="dr-badge">' + esc4c(katLabel(p.kategorie)) + '</span></div>'
      + '<div>MAC: <span class="dr-mac">' + esc4c(macTxt) + '</span> · OUI: <span class="dr-mac">' + esc4c(p.oui_prefix || "–") + '</span></div>'
      + '<div style="margin:3px 0">' + esc4c(p.beschreibung || "Keine Beschreibung in lokaler Datenbank.") + '</div>'
      + '<div>Zeitfenster: <b>' + esc4c(p.zeitfenster || "–") + '</b> · '
      + 'Aktive Tage: <b>' + esc4c(p.days_count != null ? p.days_count : 1) + '</b> · '
      + 'Besuche: <b>' + esc4c(p.visits != null ? p.visits : 1) + '</b> (' + esc4c(p.frames_total != null ? p.frames_total : 1) + ' Frames) · '
      + 'Ø Verweildauer: <b>' + esc4c(fmtDwell(p.avg_dwell_s)) + '</b></div>'
      + '<div>Pegel: stärkster <b>' + esc4c(bestR) + '</b> / letzter <b>' + esc4c(lastR) + '</b> · '
      + 'Kanal/Band: <b>' + esc4c(chTxt) + '</b></div>'
      + '<div>Erstkontakt: ' + esc4c(fmtFullTs(p.first_ts)) + ' · Letztkontakt: ' + esc4c(fmtFullTs(p.last_ts)) + '</div>'
      + '</div>';
  }
  function renderList(boxId, items, mode){
    var box = document.getElementById(boxId);
    if(!box) return;
    if(!Array.isArray(items) || !items.length){
      box.innerHTML = '<div class="dr-plist-sub">Keine passenden Vorbeifahrenden im aktuellen Filter.</div>';
      return;
    }
    var openId = (mode === "recent") ? openRecentId : openTopId;
    var rows = [];
    for(var i=0;i<items.length;i++){
      var p = items[i];
      var isOpen = (openId && openId === p.passant_id);
      var visits = (p.visits != null ? p.visits : 1) + "×";
      var metaR = (mode === "recent")
        ? (visits + (p.last_rssi != null ? (" · " + p.last_rssi + " dBm") : ""))
        : (visits + (p.zeitfenster ? (" · " + p.zeitfenster) : ""));
      var subParts = [];
      if(p.mac_addr) subParts.push('<span class="dr-mac">' + esc4c(p.mac_addr) + '</span>');
      subParts.push(esc4c(katLabel(p.kategorie)));
      if(p.last_band) subParts.push(esc4c(p.last_band));
      subParts.push(esc4c(fmtShortTs(p.last_ts)));

      rows.push(
        '<div class="dr-plist-row dr-plist-click' + (isOpen ? ' is-open' : '') + '" data-mode="' + mode + '" data-pid="' + esc4c(p.passant_id) + '">'
        + '<div class="dr-plist-top">'
        + '<span class="dr-plist-name">' + (isOpen ? '▾ ' : '▸ ') + esc4c(p.hersteller) + '</span>'
        + '<span class="dr-plist-meta">' + esc4c(metaR) + '</span>'
        + '</div>'
        + '<div class="dr-plist-sub">' + subParts.join(" · ") + '</div>'
        + (isOpen ? detailHtml(p) : '')
        + '</div>'
      );
    }
    box.innerHTML = rows.join("");
  }
  function renderPassanten(d){
    if(!d || !d.ok) return;
    lastData = d;
    var totEl = document.getElementById("drWvPassTotal");
    if(totEl) totEl.textContent = String(d.total != null ? d.total : 0);
    renderList("drWvPassRecent", d.recent_10 || [], "recent");
    renderList("drWvPassTop", d.top_10 || [], "top");
    var csvA = document.getElementById("drBtnPassCsv");
    if(csvA) csvA.href = "/api/drohnen/wlan/passanten/export?fmt=csv&kat=" + encodeURIComponent(curKat);
    var btns = document.querySelectorAll(".dr-kat-btn");
    for(var i=0;i<btns.length;i++){
      var b = btns[i];
      var active = b.getAttribute("data-kat") === curKat;
      b.style.outline = active ? "2px solid #38bdf8" : "";
      b.style.fontWeight = active ? "700" : "";
    }
  }
  function pollPassanten(){
    try{
      fetch("/api/drohnen/wlan/passanten?kat=" + encodeURIComponent(curKat), {cache:"no-store"})
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(d){ if(d) renderPassanten(d); })
        .catch(function(){});
    }catch(e){}
  }
  function pollHomeLearn(){
    try{
      fetch("/api/drohnen/wlan", {cache:"no-store"})
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(d){
          if(!d || !d.wlan || !d.wlan.home) return;
          var h = d.wlan.home;
          var el = document.getElementById("drWhLearn");
          if(!el) return;
          if(h.home_baseline_locked){
            el.className = "dr-badge dr-ok";
            el.textContent = "Heim-Baseline gesperrt";
          }else if(h.home_learning_active){
            el.className = "dr-badge dr-warn";
            el.textContent = "Heim-Lernphase aktiv (15 Min.)";
          }else{
            el.className = "dr-badge dr-ok";
            el.textContent = "Heim-Überwachung aktiv";
          }
        })
        .catch(function(){});
    }catch(e){}
  }
  document.addEventListener("click", function(ev){
    var t = ev.target;
    if(!t || !t.closest) return;
    var kbtn = t.closest(".dr-kat-btn");
    if(kbtn){
      curKat = kbtn.getAttribute("data-kat") || "alle";
      pollPassanten();
      return;
    }
    var prow = t.closest(".dr-plist-row[data-pid]");
    if(prow){
      var pid = prow.getAttribute("data-pid");
      var mode = prow.getAttribute("data-mode");
      if(mode === "recent"){
        openRecentId = (openRecentId === pid) ? null : pid;
      }else{
        openTopId = (openTopId === pid) ? null : pid;
      }
      if(lastData) renderPassanten(lastData);
      return;
    }
    var lbtn = t.closest("#drBtnBaselineLock");
    if(lbtn){
      var msg = document.getElementById("drWhLockMsg");
      if(msg) msg.textContent = "Speichere Heim-Baseline…";
      fetch("/api/drohnen/wlan/baseline_lock", {method:"POST", cache:"no-store"})
        .then(function(r){ return r.json(); })
        .then(function(res){
          if(msg){
            msg.textContent = (res && res.ok)
              ? ("Gespeichert (" + (res.home_bssids_count || 0) + " Heim-APs gesperrt)")
              : "Fehler beim Speichern";
          }
          pollHomeLearn();
        })
        .catch(function(){
          if(msg) msg.textContent = "Verbindungsfehler";
        });
    }
  });
  pollPassanten();
  pollHomeLearn();
  setInterval(pollPassanten, 5000);
  setInterval(pollHomeLearn, 10000);
})();
"""

S4C_HOME_EXTRA_HTML = (
    "            # ===== alfa-stufe4c: Heim-Baseline & Nachbar-WLANs (2-Zeilen-Liste) =====\n"
    "            '<hr style=\"border:0;border-top:1px solid #334155;margin:10px 0\">'\n"
    "            '<div class=\"dr-btn-row\" style=\"align-items:center\">'\n"
    "            '<span class=\"dr-badge\" id=\"drWhLearn\">Lernphase aktiv</span>'\n"
    "            '<button type=\"button\" class=\"dr-btn\" id=\"drBtnBaselineLock\">Heim-Baseline übernehmen</button>'\n"
    "            '<span class=\"dr-muted\" id=\"drWhLockMsg\"></span>'\n"
    "            '</div>'\n"
    "            '<div id=\"drWhHomeAps\" class=\"dr-plist-sub\" style=\"margin-top:6px\"></div>'\n"
    "            '<hr style=\"border:0;border-top:1px solid #334155;margin:10px 0\">'\n"
    "            '<div class=\"dr-subhead\">Nachbar-WLANs (<span id=\"drWhNbListCnt\">0</span>) · Zeile anklicken für Klartext</div>'\n"
    "            '<div id=\"drWhNbList\" class=\"dr-plist dr-nb-list\"><div class=\"dr-plist-sub\">Noch keine Nachbar-WLANs erfasst.</div></div>'\n"
    "            # ===== /alfa-stufe4c home =====\n"
)

S4C_PASSANTEN_HTML = (
    "            # ===== alfa-stufe4c: Vorbeifahrende (2-Zeilen-Liste, kein <table>) =====\n"
    "            '<hr style=\"border:0;border-top:1px solid #334155;margin:10px 0\">'\n"
    "            '<div style=\"display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px\">'\n"
    "            '<b style=\"font-size:12.5px\">Vorbeifahrende (dauerhaft, SSD-schonend): <span id=\"drWvPassTotal\">0</span></b>'\n"
    "            '<a class=\"dr-btn\" id=\"drBtnPassCsv\" href=\"/api/drohnen/wlan/passanten/export?fmt=csv\" download>Export Passanten CSV</a>'\n"
    "            '</div>'\n"
    "            '<div id=\"drWvKatBar\" style=\"margin-bottom:8px\">'\n"
    "            '<button type=\"button\" class=\"dr-btn dr-kat-btn\" data-kat=\"alle\">Alle</button>'\n"
    "            '<button type=\"button\" class=\"dr-btn dr-kat-btn\" data-kat=\"kfz\">Kfz/Dashcam</button>'\n"
    "            '<button type=\"button\" class=\"dr-btn dr-kat-btn\" data-kat=\"smartphone\">Smartphone</button>'\n"
    "            '<button type=\"button\" class=\"dr-btn dr-kat-btn\" data-kat=\"bos\">BOS</button>'\n"
    "            '<button type=\"button\" class=\"dr-btn dr-kat-btn\" data-kat=\"zufalls_mac\">Zufalls-MAC</button>'\n"
    "            '</div>'\n"
    "            '<div class=\"dr-subhead\">Letzte 10 Vorbeifahrende · Zeile anklicken für Klartext</div>'\n"
    "            '<div id=\"drWvPassRecent\" class=\"dr-plist\" style=\"margin-bottom:10px\"><div class=\"dr-plist-sub\">Noch keine Vorbeifahrenden erfasst.</div></div>'\n"
    "            '<div class=\"dr-subhead\">Top 10 am häufigsten · Zeile anklicken für Klartext</div>'\n"
    "            '<div id=\"drWvPassTop\" class=\"dr-plist\"><div class=\"dr-plist-sub\">Noch keine Vorbeifahrenden erfasst.</div></div>'\n"
    "            # ===== /alfa-stufe4c passanten =====\n"
)


def patch_alfa_scanner_py(text: str) -> str:
    """Aktualisiert VERSION auf alfa-stufe4c in alfa_scanner.py (idempotent)."""
    return re.sub(
        r'VERSION\s*=\s*"alfa-stufe[0-9a-z]+"',
        'VERSION = "alfa-stufe4c"',
        text,
        count=1,
    )


def patch_dashboard_py(text: str) -> str:
    """Aktualisiert Fehler-Version in dashboard.py auf alfa-stufe4c (falls vorhanden, idempotent)."""
    return text.replace('"version": "alfa-stufe4b"', '"version": "alfa-stufe4c"')


def patch_drohnen_page_py(text: str) -> str:
    """Stellt drohnen_page.py idempotent auf Stufe 4c um (2-Zeilen-Listen, Nachbar-WLANs, OSM-Fallback, Umlaute)."""
    if "alfa-stufe4c: Ruhiges iPhone-Listenlayout" in text and "drWhNbList" in text:
        return text

    out = text

    # 1. Leaflet-Karte: Online-OSM-Fallback (zIndex 2) + lokale Offline-Kacheln (zIndex 3)
    osm_marker = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    if osm_marker not in out:
        old_tile = (
            '  // Lokale Offline-OSM-Kacheln (transparente Fehler-Kachel, damit Raster sichtbar bleibt)\n'
            '  var blankPng = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";\n'
            '  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {\n'
            '    minZoom: 13,\n'
            '    maxZoom: 18,\n'
            '    maxNativeZoom: 18,\n'
            '    errorTileUrl: blankPng,\n'
            '    attribution: "Offline-Kacheln (OSM lokal)",\n'
            '    zIndex: 2\n'
            '  }).addTo(map);'
        )
        new_tile = (
            '  // Online-OSM-Fallback (sofort echte Strassenkarte wenn online; bei Offline stumm auf Raster)\n'
            '  var blankPng = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";\n'
            '  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {\n'
            '    minZoom: 13,\n'
            '    maxZoom: 18,\n'
            '    maxNativeZoom: 18,\n'
            '    errorTileUrl: blankPng,\n'
            '    attribution: "© OpenStreetMap",\n'
            '    zIndex: 2\n'
            '  }).addTo(map);\n'
            '  // Lokale Offline-OSM-Kacheln (Vorrang mit zIndex 3 sobald heruntergeladen)\n'
            '  L.tileLayer("/static/drohnen-tiles/{z}/{x}/{y}.png", {\n'
            '    minZoom: 13,\n'
            '    maxZoom: 18,\n'
            '    maxNativeZoom: 18,\n'
            '    errorTileUrl: blankPng,\n'
            '    attribution: "Offline-Kacheln (OSM lokal)",\n'
            '    zIndex: 3\n'
            '  }).addTo(map);'
        )
        if old_tile not in out:
            raise RuntimeError("Leaflet tileLayer-Anker in drohnen_page.py nicht gefunden")
        out = out.replace(old_tile, new_tile, 1)

    # 2. _WLAN_JS, _MOBILE_FIX_CSS und _PASSANTEN_JS durch Stufe-4c-Versionen ersetzen
    out_new, n_wlan = re.subn(
        r"^_WLAN_JS = .*$",
        lambda _m: f"_WLAN_JS = {S4C_WLAN_JS!r}",
        out,
        count=1,
        flags=re.MULTILINE,
    )
    if n_wlan != 1:
        raise RuntimeError("_WLAN_JS Konstante in drohnen_page.py nicht gefunden (Stufe 4 Voraussetzung)")
    out = out_new

    out_new, n_css = re.subn(
        r"^_MOBILE_FIX_CSS = .*$",
        lambda _m: f"_MOBILE_FIX_CSS = {S4C_STYLE_CSS!r}",
        out,
        count=1,
        flags=re.MULTILINE,
    )
    if n_css != 1:
        raise RuntimeError("_MOBILE_FIX_CSS Konstante in drohnen_page.py nicht gefunden (Stufe 4b Voraussetzung)")
    out = out_new

    out_new, n_pjs = re.subn(
        r"^_PASSANTEN_JS = .*$",
        lambda _m: f"_PASSANTEN_JS = {S4C_PASSANTEN_JS!r}",
        out,
        count=1,
        flags=re.MULTILINE,
    )
    if n_pjs != 1:
        raise RuntimeError("_PASSANTEN_JS Konstante in drohnen_page.py nicht gefunden (Stufe 4b Voraussetzung)")
    out = out_new

    # 3. Heim-Kachel-Block (4b -> 4c inkl. Nachbar-WLANs-Liste)
    out_new, n_home = re.subn(
        r"            # ===== alfa-stufe4b: Heim-Baseline-Lernstatus & Uebernehmen-Button =====.*?# ===== /alfa-stufe4b home =====\n",
        lambda _m: S4C_HOME_EXTRA_HTML,
        out,
        count=1,
        flags=re.DOTALL,
    )
    if n_home != 1:
        raise RuntimeError("Stufe-4b Heim-Block in drohnen_page.py nicht gefunden")
    out = out_new

    # 4. Passanten-Block (4b <table> -> 4c 2-Zeilen-<div>-Liste)
    out_new, n_pass = re.subn(
        r"            # ===== alfa-stufe4b: Vorbeifahrende \(Letzte 10 & Top 10\) mit Klick-Klartext =====.*?# ===== /alfa-stufe4b passanten =====\n",
        lambda _m: S4C_PASSANTEN_HTML,
        out,
        count=1,
        flags=re.DOTALL,
    )
    if n_pass != 1:
        raise RuntimeError("Stufe-4b Passanten-Block in drohnen_page.py nicht gefunden")
    out = out_new

    # 5. BOS-Tabelle -> 2-Zeilen-<div>-Liste
    old_bos = (
        "            '<table class=\"dr-tbl\"><thead><tr><th>Hersteller</th><th>Kanal</th><th>Pegel</th><th>Zuletzt</th></tr></thead>'\n"
        "            '<tbody id=\"drWbBody\"><tr><td colspan=\"4\" class=\"dr-muted\">Aktuell keine BOS-Router erkannt.</td></tr></tbody></table>'"
    )
    new_bos = (
        "            '<div id=\"drWbBody\" class=\"dr-plist dr-bos-list\"><div class=\"dr-plist-sub\">Aktuell keine BOS-Router erkannt.</div></div>'"
    )
    if old_bos not in out:
        raise RuntimeError("BOS-Tabellen-Anker in drohnen_page.py nicht gefunden")
    out = out.replace(old_bos, new_bos, 1)

    # 6. Ereignis-Chronik-Tabelle -> 2-Zeilen-<div>-Liste
    old_ev = (
        "            '<table class=\"dr-tbl\"><thead><tr><th>Zeit</th><th>Topf</th><th>Stufe</th><th>Ereignis</th></tr></thead>'\n"
        "            '<tbody id=\"drWsEvents\"><tr><td colspan=\"4\" class=\"dr-muted\">Noch keine Chronik-Eintraege.</td></tr></tbody></table>'"
    )
    new_ev = (
        "            '<div id=\"drWsEvents\" class=\"dr-plist dr-ev-list\"><div class=\"dr-plist-sub\">Noch keine Chronik-Einträge.</div></div>'"
    )
    if old_ev not in out:
        raise RuntimeError("Chronik-Tabellen-Anker in drohnen_page.py nicht gefunden")
    out = out.replace(old_ev, new_ev, 1)

    # 7. Saubere deutsche Umlaute in den Kachel-Titeln & Texten
    umlaut_repls = (
        ("Behoerden-Router", "Behörden-Router"),
        (">Unauffaellig<", ">Unauffällig<"),
        ("Offline-5-km-Karte", "5-km-Karte"),
    )
    for a, b in umlaut_repls:
        out = out.replace(a, b)

    return out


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
        text,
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
    _chown_fmg(path)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _find_fullcheck(app_dir: str) -> str | None:
    """Prueft /home/fmg/fullcheck.sh zuerst, danach Elternordner und app_dir."""
    cands = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    seen = set()
    for p in cands:
        ap = os.path.abspath(p)
        if ap in seen:
            continue
        seen.add(ap)
        if os.path.isfile(ap):
            return ap
    return None


def _read_dashboard_port(app_dir: str) -> int:
    cfg_p = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg_p):
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)", _read_text(cfg_p))
            if m:
                port = int(m.group(1))
                if 1 <= port <= 65535:
                    return port
    except Exception:
        pass
    return 5000


def _http_get_status(url: str, timeout: float = 25.0) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch-check/4c"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2 * 1024 * 1024)
            return int(resp.status), body, dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(2 * 1024 * 1024)
        except Exception:
            body = b""
        return int(exc.code or 0), body, {}
    except Exception:
        return 0, b"", {}


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def cleanup_stale_evil_twin(db_path: str) -> int:
    """Loescht alte Evil-Twin-Fehlalarme fuer home_bnd (BND/Kaeswasser-Ost) aus alfa_events/alfa_wlan_events."""
    deleted = 0
    if not os.path.isfile(db_path):
        return 0
    try:
        con = sqlite3.connect(db_path, timeout=5.0)
        try:
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('alfa_events','alfa_wlan_events')"
                ).fetchall()
            }
            for tbl in tables:
                cur = con.execute(
                    f"DELETE FROM {tbl} WHERE event_type='evil_twin' "
                    "AND (bucket='home_bnd' OR summary LIKE '%BND%' OR summary LIKE '%Kaeswasser-Ost%')"
                )
                if cur.rowcount and cur.rowcount > 0:
                    deleted += int(cur.rowcount)
            con.commit()
        finally:
            con.close()
    except Exception:
        pass
    return deleted


def create_backup(app_dir: str, backup_root: str = BACKUP_DIR) -> str:
    ts = datetime.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_root, f"{MARKER}-{ts}")
    os.makedirs(bdir, exist_ok=True)
    _chown_fmg(bdir)
    manifest = {"marker": MARKER, "app_dir": app_dir, "files": []}

    targets = [
        os.path.join(app_dir, "alfa_wlan.py"),
        os.path.join(app_dir, "alfa_scanner.py"),
        os.path.join(app_dir, "drohnen_page.py"),
        os.path.join(app_dir, "dashboard.py"),
    ]
    fc = _find_fullcheck(app_dir)
    if fc:
        targets.append(fc)

    for idx, src in enumerate(targets):
        rec = {"orig": src, "existed": os.path.isfile(src), "backup": None}
        if rec["existed"]:
            bname = f"{idx:02d}_{os.path.basename(src)}"
            dst = os.path.join(bdir, bname)
            shutil.copy2(src, dst)
            _chown_fmg(dst)
            rec["backup"] = dst
        manifest["files"].append(rec)

    _atomic_write_text(
        os.path.join(bdir, "manifest.json"),
        json.dumps(manifest, ensure_ascii=False, indent=2),
        mode=0o644,
    )
    return bdir


def rollback_from_backup(bdir: str) -> None:
    mpath = os.path.join(bdir, "manifest.json")
    if not os.path.isfile(mpath):
        return
    manifest = json.loads(_read_text(mpath))
    for rec in manifest.get("files", []):
        orig = rec["orig"]
        existed = rec["existed"]
        bfile = rec.get("backup")
        try:
            if existed and bfile and os.path.isfile(bfile):
                shutil.copy2(bfile, orig)
                _chown_fmg(orig)
            elif not existed and os.path.isfile(orig):
                os.remove(orig)
        except Exception:
            pass


def apply_files(app_dir: str) -> dict:
    """Wendet alle Stufe-4c-Aenderungen idempotent auf app_dir an (ohne systemd-Aufruf)."""
    req_files = [
        os.path.join(app_dir, "alfa_scanner.py"),
        os.path.join(app_dir, "alfa_wlan.py"),
        os.path.join(app_dir, "drohnen_page.py"),
        os.path.join(app_dir, "dashboard.py"),
    ]
    for rf in req_files:
        if not os.path.isfile(rf):
            raise RuntimeError(f"Voraussetzung fehlt (Stufe 2/3/4/4b nicht installiert?): {rf}")

    wlan_path = os.path.join(app_dir, "alfa_wlan.py")
    _atomic_write_text(wlan_path, ALFA_WLAN_SRC, mode=0o644)
    py_compile.compile(wlan_path, doraise=True)

    sc_path = os.path.join(app_dir, "alfa_scanner.py")
    sc_new = patch_alfa_scanner_py(_read_text(sc_path))
    _atomic_write_text(sc_path, sc_new, mode=0o755)
    py_compile.compile(sc_path, doraise=True)

    dp_path = os.path.join(app_dir, "drohnen_page.py")
    dp_new = patch_drohnen_page_py(_read_text(dp_path))
    _atomic_write_text(dp_path, dp_new, mode=0o644)
    py_compile.compile(dp_path, doraise=True)

    dash_path = os.path.join(app_dir, "dashboard.py")
    dash_old = _read_text(dash_path)
    dash_new = patch_dashboard_py(dash_old)
    if dash_new != dash_old:
        _atomic_write_text(dash_path, dash_new, mode=0o644)
        py_compile.compile(dash_path, doraise=True)

    dash_sha, dash_bytes = _sha256_file(dash_path)
    z_path = os.path.join(app_dir, "zusatzinfo.py")
    z_sha, z_bytes = _sha256_file(z_path) if os.path.isfile(z_path) else ("", 0)
    fc_path = _find_fullcheck(app_dir)
    if fc_path:
        fc_mode = os.stat(fc_path).st_mode & 0o777
        fc_new = patch_fullcheck_sh(_read_text(fc_path), dash_sha[:16], dash_bytes, z_sha[:16], z_bytes)
        _atomic_write_text(fc_path, fc_new, mode=fc_mode or 0o755)

    db_path = os.path.join(app_dir, "lagezentrum.db")
    spec = importlib.util.spec_from_file_location("_alfa_wlan_apply_chk4c", wlan_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not mod.ensure_wlan_tables(db_path):
        raise RuntimeError("SQLite-Tabellen (inkl. alfa_passanten.mac_addr) konnten nicht migriert werden")
    cleaned = cleanup_stale_evil_twin(db_path)
    _chown_fmg(db_path)

    return {
        "dash_sha16": dash_sha[:16],
        "dash_bytes": dash_bytes,
        "fullcheck": fc_path,
        "cleaned_events": cleaned,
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
    wlan_ok = False
    t_st = time.monotonic()
    while (time.monotonic() - t_st) < 25.0:
        try:
            if os.path.isfile(ALFA_STATUS_PATH):
                st = json.loads(_read_text(ALFA_STATUS_PATH))
                st_ver = str(st.get("version") or "")
                rss_mb = float(st.get("rss_mb") or 0.0)
                wlan_ok = isinstance(st.get("wlan"), dict) and st["wlan"].get("engine_version") == MARKER
                if st_ver == MARKER and wlan_ok:
                    break
        except Exception:
            pass
        time.sleep(1.0)
    if st_ver != MARKER or not wlan_ok:
        raise RuntimeError(f"status.json zeigt nicht {MARKER} (version={st_ver!r}, wlan={wlan_ok})")

    tb = _check_journal_tracebacks(DASH_SERVICE, since_iso) + _check_journal_tracebacks(ALFA_SERVICE, since_iso)
    if tb > 0:
        raise RuntimeError(f"{tb} Traceback(s) im Journal gefunden")

    return {
        "port": port,
        "boot_s": boot_s,
        "endpoints": ok_eps,
        "endpoints_total": len(HEALTH_ENDPOINTS),
        "version": st_ver,
        "rss_mb": round(rss_mb, 2),
        "tracebacks": tb,
    }


def run_live_apply(app_dir: str) -> int:
    if os.geteuid() != 0:
        print(f"FEHLER {MARKER}: Bitte mit sudo ausfuehren (Root-Rechte fuer systemd/Backup noetig).")
        return 1
    bdir = create_backup(app_dir)
    since_iso = datetime.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M:%S")
    try:
        # Scanner zuerst sauber stoppen (SIGTERM-Flush laeuft durch), DANN Dateien & Alt-Alarme bereinigen
        _run_cmd(["systemctl", "stop", ALFA_SERVICE], timeout=30.0)
        res_apply = apply_files(app_dir)
        rc1, _, err1 = _run_cmd(["systemctl", "start", ALFA_SERVICE], timeout=30.0)
        if rc1 != 0:
            raise RuntimeError(f"Start {ALFA_SERVICE} fehlgeschlagen: {err1.strip()}")
        rc2, _, err2 = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=30.0)
        if rc2 != 0:
            raise RuntimeError(f"Restart {DASH_SERVICE} fehlgeschlagen: {err2.strip()}")
        hc = run_healthcheck(app_dir, since_iso)
        print(
            f"OK {MARKER}: port={hc['port']}, boot={hc['boot_s']}s, "
            f"endpoints={hc['endpoints']}/{hc['endpoints_total']}(200), "
            f"alfa=active(version={hc['version']}, rss={hc['rss_mb']}MB), "
            f"cleaned_events={res_apply['cleaned_events']}, tracebacks={hc['tracebacks']}"
        )
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> Rollback aus {bdir}", file=sys.stderr)
        rollback_from_backup(bdir)
        _run_cmd(["systemctl", "restart", ALFA_SERVICE], timeout=30.0)
        _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=30.0)
        return 1


def _load_mod(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_selftest() -> int:
    """Isolierter Selbsttest auf kompletter Kette: Stufe 2 + 3 + 4 + 4b + 2x Stufe 4c + Rollback."""
    checks = 0

    def ok(cond: bool, msg: str) -> None:
        nonlocal checks
        if not cond:
            raise AssertionError(f"Selftest fehlgeschlagen: {msg}")
        checks += 1

    src_tree = "/workspace/kaeswasser-sync/tree"
    ok(os.path.isdir(src_tree), f"Quellbaum fehlt: {src_tree}")

    with tempfile.TemporaryDirectory(prefix="alfa_s4c_test_") as tmp:
        app_dir = os.path.join(tmp, "prepper-dashboard")
        shutil.copytree(src_tree, app_dir)
        fc_path = os.path.join(tmp, "fullcheck.sh")
        if os.path.isfile(os.path.join(app_dir, "fullcheck.sh")):
            shutil.copy2(os.path.join(app_dir, "fullcheck.sh"), fc_path)
        else:
            _atomic_write_text(
                fc_path,
                '#!/bin/bash\nDASH_SHA16="${FC_DASH_SHA16:-0000000000000000}"\nDASH_BYTES="${FC_DASH_BYTES:-1}"\n',
                mode=0o755,
            )

        s2_p = "/workspace/apply-alfa-stufe2.py"
        s3_p = "/workspace/apply-alfa-stufe3.py"
        s4_p = "/workspace/apply-alfa-stufe4.py"
        s4b_p = "/workspace/apply-alfa-stufe4b.py"
        ok(all(os.path.isfile(p) for p in (s2_p, s3_p, s4_p, s4b_p)), "Vorstufen 2/3/4/4b vorhanden")
        m2 = _load_mod("_st_s2", s2_p)
        _atomic_write_text(os.path.join(app_dir, "alfa_oui_db.json"), m2.ALFA_OUI_DB_JSON, 0o644)
        _atomic_write_text(os.path.join(app_dir, "alfa_drohnen.py"), m2.ALFA_DROHNEN_SRC, 0o644)
        _atomic_write_text(os.path.join(app_dir, "alfa_scanner.py"), m2.ALFA_SCANNER_SRC, 0o755)
        p_dash = os.path.join(app_dir, "dashboard.py")
        _atomic_write_text(p_dash, m2.patch_dashboard_py(_read_text(p_dash)), 0o644)
        m3 = _load_mod("_st_s3", s3_p)
        m3.apply_to_dir(app_dir, fc_path)
        m4 = _load_mod("_st_s4", s4_p)
        m4.apply_files(app_dir)
        m4b = _load_mod("_st_s4b", s4b_p)
        m4b.apply_files(app_dir)

        db_path = os.path.join(app_dir, "lagezentrum.db")
        con = sqlite3.connect(db_path)
        try:
            con.execute(
                "INSERT INTO alfa_events (ts_berlin, bucket, severity, event_type, summary, details_json) "
                "VALUES ('2026-12-19T20:26:12+01:00', 'home_bnd', 'alarm', 'evil_twin', "
                "'Evil-Twin-Verdacht: Heim-SSID BND auf unbekannter BSSID', '{}')"
            )
            con.execute(
                "INSERT INTO alfa_events (ts_berlin, bucket, severity, event_type, summary, details_json) "
                "VALUES ('2026-12-19T20:41:34+01:00', 'home_bnd', 'alarm', 'evil_twin', "
                "'Evil-Twin: unbekannte BSSID', '{}')"
            )
            con.execute(
                "INSERT INTO alfa_events (ts_berlin, bucket, severity, event_type, summary, details_json) "
                "VALUES ('2026-12-19T20:42:00+01:00', 'sicherheit', 'warn', 'deauth', "
                "'Deauth-Spitze erkannt', '{}')"
            )
            con.execute(
                "INSERT INTO alfa_passanten (passant_id, oui_prefix, kategorie, hersteller, first_ts, last_ts, visits, frames_total) "
                "VALUES ('v:old4b001', '00:0a:30', 'kfz', 'Harman / Becker (Kfz-Infotainment)', "
                "'2026-12-19T20:00:00+01:00', '2026-12-19T20:05:00+01:00', 2, 5)"
            )
            con.commit()
        finally:
            con.close()

        dp_before = _read_text(os.path.join(app_dir, "drohnen_page.py"))
        aw_before = _read_text(os.path.join(app_dir, "alfa_wlan.py"))
        fc_before = _read_text(fc_path)

        bdir = create_backup(app_dir, backup_root=os.path.join(tmp, "backups"))
        res1 = apply_files(app_dir)
        ok(res1["cleaned_events"] == 2, f"2 alte Evil-Twin-Eintraege bereinigt (got {res1['cleaned_events']})")

        dp_after1 = _read_text(os.path.join(app_dir, "drohnen_page.py"))
        aw_after1 = _read_text(os.path.join(app_dir, "alfa_wlan.py"))
        sc_after1 = _read_text(os.path.join(app_dir, "alfa_scanner.py"))
        dash_after1 = _read_text(os.path.join(app_dir, "dashboard.py"))

        res2 = apply_files(app_dir)
        ok(res2["cleaned_events"] == 0, "2. Lauf bereinigt 0 weitere Events")
        ok(_read_text(os.path.join(app_dir, "drohnen_page.py")) == dp_after1, "drohnen_page.py idempotent")
        ok(_read_text(os.path.join(app_dir, "alfa_wlan.py")) == aw_after1, "alfa_wlan.py idempotent")
        ok(_read_text(os.path.join(app_dir, "alfa_scanner.py")) == sc_after1, "alfa_scanner.py idempotent")
        ok(_read_text(os.path.join(app_dir, "dashboard.py")) == dash_after1, "dashboard.py idempotent")

        con = sqlite3.connect(db_path)
        try:
            pcols = {r[1] for r in con.execute("PRAGMA table_info(alfa_passanten)").fetchall()}
            ok("mac_addr" in pcols, "ALTER TABLE hat Spalte mac_addr in alfa_passanten angelegt")
            old_row = con.execute("SELECT passant_id, mac_addr FROM alfa_passanten WHERE passant_id='v:old4b001'").fetchone()
            ok(old_row is not None and old_row[1] == "", "Bestandszeile nach Migration intakt (mac_addr='')")
            rem_ev = con.execute("SELECT event_type FROM alfa_events").fetchall()
            ok(rem_ev == [("deauth",)], f"Nur legitimes deauth-Event uebrig (got {rem_ev})")
        finally:
            con.close()

        sys.path.insert(0, app_dir)
        try:
            dp_mod = _load_mod("_drohnen_page_test4c", os.path.join(app_dir, "drohnen_page.py"))
            html_out = dp_mod.render_page(nav_html="")
        finally:
            if app_dir in sys.path:
                sys.path.remove(app_dir)

        ok("dr-plist-row" in html_out, "CSS/JS .dr-plist-row vorhanden")
        ok("dr-plist-detail" in html_out, "CSS/JS .dr-plist-detail vorhanden")
        ok("dr-ev-row" in html_out, "CSS/JS .dr-ev-row vorhanden")
        ok("dr-nb-row" in html_out and 'id="drWhNbList"' in html_out, "Nachbar-WLANs-Liste drWhNbList vorhanden")
        ok('id="drWvPassRecent" class="dr-plist"' in html_out, "Passanten Letzte 10 als <div>-Liste")
        ok('id="drWvPassTop" class="dr-plist"' in html_out, "Passanten Top 10 als <div>-Liste")
        ok('id="drWsEvents" class="dr-plist dr-ev-list"' in html_out, "Chronik als <div>-Liste")
        ok('id="drWbBody" class="dr-plist dr-bos-list"' in html_out, "BOS als <div>-Liste")
        ok('<tbody id="drWvPassRecent">' not in html_out, "Kein <table> mehr fuer Passanten")
        ok('<tbody id="drWsEvents">' not in html_out, "Kein <table> mehr fuer Chronik")
        ok('<tbody id="drWbBody">' not in html_out, "Kein <table> mehr fuer BOS")
        ok("https://tile.openstreetmap.org/{z}/{x}/{y}.png" in html_out, "Online-OSM-Fallback in Leaflet-Karte")
        ok("/static/drohnen-tiles/{z}/{x}/{y}.png" in html_out, "Lokale Offline-Kacheln (Vorrang) in Leaflet-Karte")
        ok("Unauffällig" in html_out and "häufigsten" in html_out and "Behörden-Router" in html_out, "Deutsche Umlaute in UI")

        aw = _load_mod("_alfa_wlan_test4c", os.path.join(app_dir, "alfa_wlan.py"))
        ok(aw.VERSION == MARKER, f"alfa_wlan.VERSION == {MARKER}")

        t0 = 1000.0
        dt0 = datetime.datetime(2026, 12, 19, 20, 55, 0, tzinfo=ZoneInfo("Europe/Berlin"))
        eng = aw.WlanEngine(app_dir=app_dir, db_path=db_path)

        eng.process_frame(
            {"subtype": "probe_req", "sa": "00:0a:30:11:22:33", "channel": 6, "rssi_dbm": -64},
            now_mono=t0,
            now_dt=dt0,
        )
        eng.process_frame(
            {"subtype": "probe_req", "sa": "da:a1:19:44:55:66", "channel": 11, "rssi_dbm": -68},
            now_mono=t0 + 1.0,
            now_dt=dt0,
        )
        eng.process_frame(
            {
                "subtype": "beacon",
                "bssid": "c8:0e:14:aa:bb:cc",
                "ssid": "FRITZ!Box 7590 Nachbar",
                "channel": 36,
                "rssi_dbm": -71,
                "security": "wpa2",
            },
            now_mono=t0 + 2.0,
            now_dt=dt0,
        )
        eng.process_frame(
            {
                "subtype": "beacon",
                "bssid": "00:1a:2b:33:44:55",
                "ssid": "",
                "channel": 1,
                "rssi_dbm": -79,
                "security": "wpa2",
            },
            now_mono=t0 + 3.0,
            now_dt=dt0,
        )

        snap = eng.status_snapshot(now_mono=t0 + 4.0)
        ok(snap["engine_version"] == MARKER, "status_snapshot engine_version == alfa-stufe4c")

        pr_macs = {p["mac_addr"]: p for p in snap["verkehr"]["passanten_recent"] if p.get("mac_addr")}
        ok("00:0a:30:11:22:33" in pr_macs and "Harman" in pr_macs["00:0a:30:11:22:33"]["hersteller"], "Harman MAC + Hersteller im RAM")
        ok("da:a1:19:44:55:66" in pr_macs and pr_macs["da:a1:19:44:55:66"]["oui_prefix"] == "LAA", "Zufalls-MAC gespeichert + LAA markiert")

        nbs = snap["home"]["neighbors"]
        ok(len(nbs) >= 2, f"Mindestens 2 Nachbar-WLANs in wlan.home.neighbors (got {len(nbs)})")
        nb_by_bssid = {n["bssid"]: n for n in nbs}
        ok("c8:0e:14:aa:bb:cc" in nb_by_bssid, "Nachbar-BSSID in neighbors")
        nb1 = nb_by_bssid["c8:0e:14:aa:bb:cc"]
        ok(nb1["ssid"] == "FRITZ!Box 7590 Nachbar" and nb1["channel"] == 36 and nb1["band"] == "5 GHz" and nb1["last_rssi"] == -71, "Nachbar-Felder exakt")
        ok(nb_by_bssid["00:1a:2b:33:44:55"]["ssid"] == "(versteckt)", "Leere Nachbar-SSID als (versteckt)")

        ok(eng.flush(now_dt=dt0), "SQLite Flush erfolgreich")
        eng2 = aw.WlanEngine(app_dir=app_dir, db_path=db_path)
        snap2 = eng2.status_snapshot(now_mono=t0 + 10.0)
        pr_macs2 = {p["mac_addr"]: p for p in snap2["verkehr"]["passanten_recent"] if p.get("mac_addr")}
        ok("00:0a:30:11:22:33" in pr_macs2 and "da:a1:19:44:55:66" in pr_macs2, "MAC-Adressen nach Neustart-Reload wieder im RAM")
        nb2_by_bssid = {n["bssid"]: n for n in snap2["home"]["neighbors"]}
        ok("c8:0e:14:aa:bb:cc" in nb2_by_bssid and nb2_by_bssid["c8:0e:14:aa:bb:cc"]["ssid"] == "FRITZ!Box 7590 Nachbar", "Nachbar-WLAN nach Reload erhalten")

        st_path = os.path.join(tmp, "status.json")
        _atomic_write_text(st_path, json.dumps({"version": MARKER, "wlan": snap2}))
        live_p = aw.load_passanten_live(app_dir=app_dir, status_path=st_path)
        live_macs = {p.get("mac_addr") for p in live_p["recent_10"]}
        ok("00:0a:30:11:22:33" in live_macs and "da:a1:19:44:55:66" in live_macs, "API load_passanten_live liefert mac_addr")

        csv_body, csv_mime, csv_name = aw.export_passanten_csv(app_dir=app_dir, status_path=st_path)
        ok("text/csv" in csv_mime and csv_name.endswith(".csv"), "CSV Mime & Dateiname")
        ok("passant_id,mac_addr,oui_prefix,hersteller," in csv_body, "CSV-Header hat mac_addr neben oui_prefix & hersteller")
        ok("00:0a:30:11:22:33" in csv_body and "da:a1:19:44:55:66" in csv_body, "CSV enthaelt gespeicherte MAC-Adressen")

        rollback_from_backup(bdir)
        ok(_read_text(os.path.join(app_dir, "drohnen_page.py")) == dp_before, "Rollback stellt drohnen_page.py wieder her")
        ok(_read_text(os.path.join(app_dir, "alfa_wlan.py")) == aw_before, "Rollback stellt alfa_wlan.py wieder her")
        ok(_read_text(fc_path) == fc_before, "Rollback stellt fullcheck.sh wieder her")

    print(f"SELFTEST OK {MARKER}: {checks}/{checks} Pruefungen bestanden")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=f"Idempotentes Apply-Skript fuer {MARKER}")
    ap.add_argument("--selftest", action="store_true", help="Isolierten Selbsttest ausfuehren")
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR, help="Zielverzeichnis des Dashboards")
    args = ap.parse_args()
    if args.selftest:
        return run_selftest()
    return run_live_apply(args.app_dir)


if __name__ == "__main__":
    sys.exit(main())
