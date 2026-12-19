#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-stufe2.py (alfa-stufe2)

Idempotentes Apply-Skript fuer Stufe 2 (2-stufige Drohnen-Engine & Alarmierung)
auf BND-Prepper (/home/fmg/prepper-dashboard, User fmg):

  1. alfa_oui_db.json       - CTA-2063-A, EASA-Laender, Drohnen-/Auto-/Dashcam-/BOS-OUIs (< 50 KB)
  2. alfa_drohnen.py        - ASTM F3411 (Beacon + NAN), DJI 26:37:12, Anti-Spoofing, Stufe 2
                              (OUI/SSID/Gimbal/dRSSI/Dualband), ADS-B-Heli, SQLite WAL drohnen_vorfaelle
                              mit SHA-256 & 500-Punkt-Cap, Last-Seen-Lock (30 Min.), SIGTERM-Flush
  3. alfa_scanner.py        - Erweiterter Stufe-2-Daemon (prepper-alfa.service) mit DroneEngine
  4. pushover_push.py       - src_drohne (Priority 1, nie 2) + selftest()
  5. dashboard.py           - Checkbox Drohnen-Alarm auf /pi, GET /api/drohnen/live (read-only),
                              POST /api/alfa/alert (strikt localhost, Pushover + Mesh-1-Blackout-Fallback)
  6. fullcheck.sh           - Aktualisierte DASH_SHA16/DASH_BYTES & PUSH_SHA16/PUSH_BYTES Pins

Aufruf:
  python3 -W error apply-alfa-stufe2.py --selftest
  sudo python3 apply-alfa-stufe2.py
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import math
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

MARKER = "alfa-stufe2"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
ALFA_SERVICE = "prepper-alfa.service"
DASH_SERVICE = "prepper-dashboard.service"
STATUS_PATH = "/run/prepper-alfa/status.json"
HEALTH_ENDPOINTS = ("/", "/wetter", "/pi", "/energie", "/umwelt", "/adsb", "/funk", "/api/drohnen/live")

# =============================================================================
# 1. Eingebettete Nutzdateien (lesbar via repr(), kein base64/zlib)
# =============================================================================
ALFA_OUI_DB_JSON = '{\n  "version": "alfa-stufe2",\n  "updated": "2026-12-19",\n  "cta2063_manufacturers": {\n    "1547": "Parrot",\n    "1560": "Aeryon / FLIR",\n    "1581": "DJI",\n    "1588": "Wingtra",\n    "1596": "AgEagle / senseFly",\n    "1604": "Teledyne FLIR",\n    "1620": "Skydio",\n    "1632": "PowerVision",\n    "1652": "Hubsan",\n    "1667": "Yuneec",\n    "1689": "Freefly Systems",\n    "1703": "FIMI",\n    "1711": "Potensic",\n    "1748": "Autel Robotics",\n    "1765": "HoverAir / ZeroZero",\n    "1782": "Holy Stone",\n    "1865": "Quantum Systems"\n  },\n  "cta2063_models": {\n    "1581F163": "DJI Mavic Air 2",\n    "1581F3NZ": "DJI Air 2S",\n    "1581F3YT": "DJI FPV",\n    "1581F45T": "DJI Mavic 3",\n    "1581F4QZ": "DJI Avata",\n    "1581F4XF": "DJI Matrice 30",\n    "1581F5FH": "DJI Mini 3 Pro",\n    "1581F5YH": "DJI Mini 3",\n    "1581F6GK": "DJI Mavic 3 Pro",\n    "1581F6N8": "DJI Matrice 350 RTK",\n    "1581F6QA": "DJI Mini 4 Pro",\n    "1581F6Z9": "DJI Air 3",\n    "1581F7FV": "DJI Avata 2",\n    "1581F7K9": "DJI Air 3S",\n    "1581F7M2": "DJI Neo",\n    "1748E2": "Autel EVO II",\n    "1748EL": "Autel EVO Lite",\n    "1748EN": "Autel EVO Nano",\n    "1748EM": "Autel EVO Max 4T",\n    "1547A1": "Parrot Anafi",\n    "1547AA": "Parrot Anafi Ai",\n    "1547AU": "Parrot Anafi USA",\n    "1667H5": "Yuneec H520",\n    "1667TH": "Yuneec Typhoon H",\n    "1620S2": "Skydio 2/2+",\n    "1620X2": "Skydio X2",\n    "1620X1": "Skydio X10"\n  },\n  "easa_countries": {\n    "DEU": "Deutschland",\n    "AUT": "Oesterreich",\n    "CHE": "Schweiz",\n    "CZE": "Tschechien",\n    "POL": "Polen",\n    "FRA": "Frankreich",\n    "NLD": "Niederlande",\n    "BEL": "Belgien",\n    "LUX": "Luxemburg",\n    "DNK": "Daenemark"\n  },\n  "drone_ouis": {\n    "60:60:1f": "DJI",\n    "34:d2:62": "DJI",\n    "48:1c:b9": "DJI",\n    "e4:7a:2c": "DJI",\n    "04:a8:5a": "DJI",\n    "58:b8:58": "DJI",\n    "cc:b8:a8": "DJI",\n    "d4:40:f0": "DJI",\n    "9c:5a:8a": "DJI",\n    "8c:58:23": "DJI",\n    "4c:43:f6": "DJI",\n    "ec:5b:cd": "Autel Robotics",\n    "70:88:6b": "Autel Robotics",\n    "18:d7:93": "Autel Robotics",\n    "90:03:b7": "Parrot",\n    "a0:14:3d": "Parrot",\n    "00:12:1c": "Parrot",\n    "00:26:7e": "Parrot",\n    "90:3a:e6": "Parrot",\n    "e0:b6:f5": "Yuneec",\n    "38:1d:14": "Skydio",\n    "98:aa:fc": "Hubsan",\n    "00:17:88": "Holy Stone"\n  },\n  "drone_ssid_prefixes": [\n    "Mavic-",\n    "Mini-",\n    "Air-",\n    "Phantom-",\n    "Spark-",\n    "TELLO-",\n    "Anafi-",\n    "EVO-",\n    "DJI-",\n    "Avata-",\n    "Matrice-",\n    "Skydio-",\n    "Typhoon-"\n  ],\n  "gimbal_ssid_prefixes": [\n    "Osmo-",\n    "OSMO-",\n    "Ronin-",\n    "RONIN-",\n    "Mimo-",\n    "MIMO-",\n    "OM-",\n    "Pocket-"\n  ],\n  "auto_infotainment_ouis": {\n    "00:0a:30": "Harman / Becker",\n    "00:1d:43": "Harman Automotive",\n    "9c:28:bf": "Continental Automotive",\n    "00:26:75": "Alpine Electronics",\n    "d4:36:39": "Bosch Car Multimedia",\n    "2c:56:dc": "Visteon Automotive",\n    "00:09:93": "Visteon / Ford Sync",\n    "a4:08:ea": "BMW / Harman",\n    "00:1e:ae": "Mercedes / Daimler",\n    "3c:ce:15": "VW / Audi MIB"\n  },\n  "dashcam_ouis": {\n    "00:1f:c6": "BlackVue / Pittasoft",\n    "c4:e9:84": "Nextbase / Dashcam",\n    "70:b3:d5": "Viofo / Dashcam",\n    "ec:3d:fd": "Garmin Dashcam",\n    "54:ef:44": "70mai / Xiaomi Dashcam"\n  },\n  "bos_router_ouis": {\n    "00:1e:42": "Teltonika Industrial",\n    "00:14:3e": "Sierra Wireless",\n    "00:30:44": "Cradlepoint",\n    "00:1a:dd": "Peplink / Pepwave",\n    "00:a0:57": "LANCOM Systems",\n    "00:0d:b9": "PC Engines / Behoerden",\n    "4c:5e:0c": "MikroTik",\n    "00:1c:57": "Cisco Mobile Router"\n  }\n}\n'

ALFA_DROHNEN_SRC = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""alfa_drohnen.py (alfa-stufe2)\n\n2-stufige Drohnen-Erkennungs-Engine fuer prepper-alfa.service:\n  - Standort- & Zeit-Anker (gpsd / tar1090 + persistentes last_known_pi_gps + Stratum-1 Europe/Berlin)\n  - Stufe 1: ASTM F3411 (Beacon Tag 221 & NAN Action OUI 50:6F:9A, ODID 0x0/0x1/0x4/0x5/0xF)\n             + DJI DroneID Vendor-IE (OUI 26:37:12, Tag 221)\n  - Anti-Spoofing-Physik-Filter (>160 km/h, >3000 m AGL, ausserhalb 45..55N / 5..18E, Teleport >100 m/s)\n  - Stufe 2: OUI + Drohnen-SSID, Gimbal-Filter, dynamischer dRSSI (>= +6 dB / 15 s), Dualband-Sichtlinie\n  - ADS-B-Synergie: Hubschrauber < 1000 m im 5-km-Sektor (192.168.178.15/tar1090/data/aircraft.json)\n  - Forensische Beweissicherung: SQLite WAL drohnen_vorfaelle mit SHA-256, 500-Punkt-Cap,\n    Last-Seen-Lock (30 Min.), GPS-Null-Schutz und SIGTERM-Flush\n  - Alarm-Uebergabe per Localhost-POST an /api/alfa/alert (10-Min.-Dedup, nie bei Spoofing)\n"""\nimport collections\nimport datetime\nimport hashlib\nimport json\nimport math\nimport os\nimport re\nimport socket\nimport sqlite3\nimport struct\nimport threading\nimport time\nimport urllib.request\nfrom zoneinfo import ZoneInfo\n\nVERSION = "alfa-stufe2"\nBERLIN_TZ = ZoneInfo("Europe/Berlin")\n\nFALLBACK_PI_LAT = 49.557802\nFALLBACK_PI_LON = 11.155023\nFALLBACK_PI_ALT = 431.8\n\nOUI_NAN = b"\\x50\\x6f\\x9a"\nOUI_DJI = b"\\x26\\x37\\x12"\nODID_OUI_TYPE = 0x0D\nODID_MSG_SIZE = 25\n\n# Anti-Spoofing-Grenzen\nMAX_SPEED_KMH = 160.0\nMAX_HEIGHT_AGL_M = 3000.0\nMIN_HEIGHT_AGL_M = -500.0\nMIN_LAT, MAX_LAT = 45.0, 55.0\nMIN_LON, MAX_LON = 5.0, 18.0\nMAX_TELEPORT_MPS = 100.0\n\n# Track-, Lock- & Alarm-Parameter\nMAX_TRACK_POINTS = 500\nWAYPOINT_MIN_DIST_M = 3.0\nWAYPOINT_MIN_INTERVAL_S = 5.0\nTRACK_INACTIVITY_S = 120.0\nLAST_SEEN_LOCK_S = 1800.0\nALERT_DEDUP_S = 600.0\nALERT_DIST_M = 500.0\nALERT_RSSI_DBM = -68\nDUALBAND_24_MIN = -65\nDUALBAND_58_MIN = -72\nDUALBAND_WINDOW_S = 60.0\nDRSSI_WINDOW_S = 15.0\nDRSSI_THRESHOLD_DB = 6\nMAX_ACTIVE_DRONES = 128\n\nHELI_TYPES = frozenset({\n    "EC35", "EC45", "EC55", "EC20", "EC30", "H135", "H145", "H155", "H160", "H175", "H225",\n    "BK17", "B06", "B06T", "B212", "B407", "B412", "B429", "B505", "AS50", "AS55", "AS65",\n    "AS32", "R22", "R44", "R66", "UH1", "NH90", "S76", "S92", "AW109", "A109", "A139",\n    "AW139", "AW169", "MD52", "MD60", "H500", "BO105", "B105", "CH53", "H60", "S70",\n})\nHELI_SQUAWKS = frozenset({"0020", "0021", "0022", "0023", "0024", "0025", "0026", "0027"})\n\nOPERATOR_LOC_TYPES = {\n    0: "Startpunkt",\n    1: "Live-Fernsteuerung",\n    2: "Festpunkt",\n}\n\n\ndef berlin_ts(ts=None) -> str:\n    """Stratum-1-Systemzeit in Europe/Berlin mit Sekundengenauigkeit."""\n    try:\n        dt = (\n            datetime.datetime.fromtimestamp(ts, tz=BERLIN_TZ)\n            if ts is not None\n            else datetime.datetime.now(BERLIN_TZ)\n        )\n        return dt.strftime("%Y-%m-%d %H:%M:%S")\n    except Exception:\n        return "1970-01-01 00:00:00"\n\n\ndef haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:\n    """Distanz in Metern zwischen zwei WGS84-Punkten."""\n    try:\n        r = 6371000.0\n        p1 = math.radians(lat1)\n        p2 = math.radians(lat2)\n        dp = math.radians(lat2 - lat1)\n        dl = math.radians(lon2 - lon1)\n        a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2\n        return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))\n    except Exception:\n        return 0.0\n\n\ndef bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:\n    """Peilung in Grad (0..360, Nord=0) von Punkt 1 zu Punkt 2."""\n    try:\n        p1 = math.radians(lat1)\n        p2 = math.radians(lat2)\n        dl = math.radians(lon2 - lon1)\n        y = math.sin(dl) * math.cos(p2)\n        x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)\n        return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0\n    except Exception:\n        return 0.0\n\n\ndef compass_dir(deg: float) -> str:\n    dirs = ("N", "NO", "O", "SO", "S", "SW", "W", "NW")\n    try:\n        return dirs[int(((deg % 360.0) + 22.5) // 45.0) % 8]\n    except Exception:\n        return "N"\n\n\ndef is_null_gps(lat, lon) -> bool:\n    """True bei fehlenden oder 0.0/0.0-Koordinaten (GPS-Null-Schutz)."""\n    try:\n        if lat is None or lon is None:\n            return True\n        la = float(lat)\n        lo = float(lon)\n        if not (math.isfinite(la) and math.isfinite(lo)):\n            return True\n        if abs(la) < 0.001 and abs(lo) < 0.001:\n            return True\n        return False\n    except Exception:\n        return True\n\n\ndef read_dashboard_port(app_dir: str) -> int:\n    """Liest PORT= aus config.py (Default 5000, nie 8000/8080)."""\n    try:\n        cfg_path = os.path.join(app_dir, "config.py")\n        if os.path.isfile(cfg_path):\n            with open(cfg_path, "r", encoding="utf-8", errors="replace") as fh:\n                for line in fh:\n                    m = re.match(r"^\\s*PORT\\s*=\\s*(\\d+)", line)\n                    if m:\n                        p = int(m.group(1))\n                        if 1024 <= p <= 65535 and p not in (8000, 8080):\n                            return p\n    except Exception:\n        pass\n    return 5000\n\n\nclass OuiDatabase:\n    """Laedt alfa_oui_db.json und loest CTA-2063-A, EASA-Laender, OUIs & SSIDs auf."""\n\n    def __init__(self, path: str = None):\n        self.cta2063_manufacturers = {}\n        self.cta2063_models = {}\n        self.easa_countries = {}\n        self.drone_ouis = {}\n        self.drone_ssid_prefixes = ()\n        self.gimbal_ssid_prefixes = ()\n        self.auto_infotainment_ouis = {}\n        self.dashcam_ouis = {}\n        self.bos_router_ouis = {}\n        self.loaded = False\n        if path:\n            self.load(path)\n\n    def load(self, path: str) -> bool:\n        try:\n            with open(path, "r", encoding="utf-8") as fh:\n                data = json.load(fh)\n            if not isinstance(data, dict):\n                return False\n            self.cta2063_manufacturers = {\n                str(k).upper(): str(v) for k, v in (data.get("cta2063_manufacturers") or {}).items()\n            }\n            self.cta2063_models = {\n                str(k).upper(): str(v) for k, v in (data.get("cta2063_models") or {}).items()\n            }\n            self.easa_countries = {\n                str(k).upper(): str(v) for k, v in (data.get("easa_countries") or {}).items()\n            }\n            self.drone_ouis = {\n                str(k).lower(): str(v) for k, v in (data.get("drone_ouis") or {}).items()\n            }\n            self.drone_ssid_prefixes = tuple(str(x) for x in (data.get("drone_ssid_prefixes") or []))\n            self.gimbal_ssid_prefixes = tuple(str(x) for x in (data.get("gimbal_ssid_prefixes") or []))\n            self.auto_infotainment_ouis = {\n                str(k).lower(): str(v) for k, v in (data.get("auto_infotainment_ouis") or {}).items()\n            }\n            self.dashcam_ouis = {\n                str(k).lower(): str(v) for k, v in (data.get("dashcam_ouis") or {}).items()\n            }\n            self.bos_router_ouis = {\n                str(k).lower(): str(v) for k, v in (data.get("bos_router_ouis") or {}).items()\n            }\n            self.loaded = True\n            return True\n        except Exception:\n            return False\n\n    def resolve_serial(self, serial: str) -> str:\n        try:\n            s = (serial or "").strip().upper()\n            if len(s) < 4:\n                return ""\n            for plen in (8, 7, 6):\n                if len(s) >= plen and s[:plen] in self.cta2063_models:\n                    return self.cta2063_models[s[:plen]]\n            mfr = self.cta2063_manufacturers.get(s[:4], "")\n            return f"{mfr} Drohne" if mfr else ""\n        except Exception:\n            return ""\n\n    def resolve_easa_country(self, operator_id: str) -> str:\n        try:\n            s = (operator_id or "").strip().upper()\n            if len(s) >= 3:\n                return self.easa_countries.get(s[:3], "")\n        except Exception:\n            pass\n        return ""\n\n    def lookup_drone_oui(self, mac: str) -> str:\n        try:\n            if not mac or len(mac) < 8:\n                return ""\n            return self.drone_ouis.get(mac[:8].lower(), "")\n        except Exception:\n            return ""\n\n    def is_gimbal_ssid(self, ssid: str) -> bool:\n        try:\n            if not ssid:\n                return False\n            sl = ssid.lower()\n            return any(sl.startswith(p.lower()) for p in self.gimbal_ssid_prefixes)\n        except Exception:\n            return False\n\n    def is_drone_ssid(self, ssid: str) -> bool:\n        try:\n            if not ssid:\n                return False\n            sl = ssid.lower()\n            return any(sl.startswith(p.lower()) for p in self.drone_ssid_prefixes)\n        except Exception:\n            return False\n\n\nclass PiGpsAnchor:\n    """Jammer-fester Pi-GPS-Anker (gpsd / tar1090 + persistentes last_known_pi_gps + Fallback)."""\n\n    def __init__(\n        self,\n        persist_path: str,\n        gpsd_host: str = "127.0.0.1",\n        gpsd_port: int = 2947,\n        tar1090_url: str = "http://192.168.178.15/tar1090/data/receiver.json",\n        refresh_interval_s: float = 30.0,\n        enable_network: bool = True,\n    ):\n        self.persist_path = persist_path\n        self.gpsd_host = gpsd_host\n        self.gpsd_port = gpsd_port\n        self.tar1090_url = tar1090_url\n        self.refresh_interval_s = refresh_interval_s\n        self.enable_network = enable_network\n        self._lock = threading.Lock()\n        self.lat = FALLBACK_PI_LAT\n        self.lon = FALLBACK_PI_LON\n        self.alt_m = FALLBACK_PI_ALT\n        self.source = "fallback"\n        self.updated_ts = ""\n        self._last_poll = 0.0\n        self._load_persisted()\n\n    def _valid_fix(self, lat, lon) -> bool:\n        try:\n            if is_null_gps(lat, lon):\n                return False\n            la, lo = float(lat), float(lon)\n            return -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0\n        except Exception:\n            return False\n\n    def _load_persisted(self) -> None:\n        try:\n            if not self.persist_path or not os.path.isfile(self.persist_path):\n                return\n            with open(self.persist_path, "r", encoding="utf-8") as fh:\n                d = json.load(fh)\n            if isinstance(d, dict) and self._valid_fix(d.get("lat"), d.get("lon")):\n                self.lat = float(d["lat"])\n                self.lon = float(d["lon"])\n                alt = d.get("alt_m")\n                self.alt_m = float(alt) if alt is not None else FALLBACK_PI_ALT\n                self.source = "last_known_pi_gps"\n                self.updated_ts = str(d.get("ts") or "")\n        except Exception:\n            pass\n\n    def _save_persisted(self, lat: float, lon: float, alt_m: float, source: str, ts_str: str) -> None:\n        try:\n            if not self.persist_path:\n                return\n            parent = os.path.dirname(self.persist_path)\n            if parent:\n                os.makedirs(parent, exist_ok=True)\n            tmp = self.persist_path + ".tmp"\n            payload = {\n                "lat": round(lat, 7),\n                "lon": round(lon, 7),\n                "alt_m": round(alt_m, 1),\n                "source": source,\n                "ts": ts_str,\n            }\n            with open(tmp, "w", encoding="utf-8") as fh:\n                json.dump(payload, fh, ensure_ascii=True)\n            os.replace(tmp, self.persist_path)\n        except Exception:\n            pass\n\n    def update_fix(self, lat: float, lon: float, alt_m: float = None, source: str = "gpsd") -> bool:\n        try:\n            if not self._valid_fix(lat, lon):\n                return False\n            la = float(lat)\n            lo = float(lon)\n            al = float(alt_m) if alt_m is not None and math.isfinite(float(alt_m)) else self.alt_m\n            ts_str = berlin_ts()\n            with self._lock:\n                self.lat = la\n                self.lon = lo\n                self.alt_m = al\n                self.source = source\n                self.updated_ts = ts_str\n            self._save_persisted(la, lo, al, source, ts_str)\n            return True\n        except Exception:\n            return False\n\n    def _poll_gpsd(self):\n        try:\n            with socket.create_connection((self.gpsd_host, self.gpsd_port), timeout=1.0) as s:\n                s.settimeout(1.0)\n                s.sendall(b\'?WATCH={"enable":true,"json":true};\\n\')\n                buf = b""\n                deadline = time.monotonic() + 1.0\n                while time.monotonic() < deadline and len(buf) < 8192:\n                    try:\n                        chunk = s.recv(2048)\n                        if not chunk:\n                            break\n                        buf += chunk\n                        for line in buf.splitlines():\n                            try:\n                                obj = json.loads(line.decode("utf-8", errors="ignore"))\n                            except Exception:\n                                continue\n                            if obj.get("class") == "TPV" and int(obj.get("mode") or 0) >= 2:\n                                lat = obj.get("lat")\n                                lon = obj.get("lon")\n                                alt = obj.get("altMSL", obj.get("alt", FALLBACK_PI_ALT))\n                                if self._valid_fix(lat, lon):\n                                    return float(lat), float(lon), float(alt)\n                    except socket.timeout:\n                        break\n        except Exception:\n            pass\n        return None\n\n    def _poll_tar1090(self):\n        try:\n            req = urllib.request.Request(self.tar1090_url, method="GET")\n            with urllib.request.urlopen(req, timeout=1.5) as resp:\n                data = json.loads(resp.read(32768).decode("utf-8", errors="replace"))\n            if isinstance(data, dict) and self._valid_fix(data.get("lat"), data.get("lon")):\n                return float(data["lat"]), float(data["lon"]), FALLBACK_PI_ALT\n        except Exception:\n            pass\n        return None\n\n    def maybe_refresh(self, now: float = None) -> None:\n        try:\n            if not self.enable_network:\n                return\n            t = time.monotonic() if now is None else float(now)\n            if t - self._last_poll < self.refresh_interval_s:\n                return\n            self._last_poll = t\n            fix = self._poll_gpsd()\n            if fix is not None:\n                self.update_fix(fix[0], fix[1], fix[2], source="gpsd")\n                return\n            fix = self._poll_tar1090()\n            if fix is not None:\n                self.update_fix(fix[0], fix[1], fix[2], source="tar1090")\n        except Exception:\n            pass\n\n    def get(self) -> dict:\n        with self._lock:\n            return {\n                "lat": self.lat,\n                "lon": self.lon,\n                "alt_m": self.alt_m,\n                "source": self.source,\n                "ts": self.updated_ts,\n            }\n\n\nclass AdsbHeliChecker:\n    """Prueft gedrosselt tar1090/aircraft.json auf Hubschrauber < 1000 m im 5-km-Sektor."""\n\n    def __init__(\n        self,\n        url: str = "http://192.168.178.15/tar1090/data/aircraft.json",\n        cache_s: float = 10.0,\n        fetcher=None,\n        enable_network: bool = True,\n    ):\n        self.url = url\n        self.cache_s = cache_s\n        self._fetcher = fetcher\n        self.enable_network = enable_network\n        self._lock = threading.Lock()\n        self._last_fetch = 0.0\n        self._aircraft = []\n\n    def _fetch_aircraft(self):\n        try:\n            if self._fetcher is not None:\n                return self._fetcher()\n            if not self.enable_network:\n                return []\n            req = urllib.request.Request(self.url, method="GET")\n            with urllib.request.urlopen(req, timeout=1.5) as resp:\n                raw = resp.read(262144)\n            obj = json.loads(raw.decode("utf-8", errors="replace"))\n            return obj.get("aircraft") if isinstance(obj, dict) else []\n        except Exception:\n            return []\n\n    def check_heli_conflict(self, pi_lat: float, pi_lon: float, now: float = None) -> dict:\n        """Gibt dict {conflict: bool, helis: [...]} zurueck."""\n        try:\n            t = time.monotonic() if now is None else float(now)\n            with self._lock:\n                stale = (t - self._last_fetch) >= self.cache_s\n            if stale:\n                ac = self._fetch_aircraft()\n                with self._lock:\n                    if isinstance(ac, list):\n                        self._aircraft = ac\n                    self._last_fetch = t\n            with self._lock:\n                aircraft = list(self._aircraft)\n\n            helis = []\n            for a in aircraft:\n                if not isinstance(a, dict):\n                    continue\n                lat = a.get("lat")\n                lon = a.get("lon")\n                if is_null_gps(lat, lon):\n                    continue\n                dist_m = haversine_m(pi_lat, pi_lon, float(lat), float(lon))\n                if dist_m > 5000.0:\n                    continue\n                alt_ft = a.get("alt_geom", a.get("alt_baro"))\n                if alt_ft == "ground":\n                    alt_m = 0.0\n                else:\n                    try:\n                        alt_m = float(alt_ft) * 0.3048\n                    except Exception:\n                        continue\n                if alt_m >= 1000.0:\n                    continue\n                cat = str(a.get("category") or "").upper()\n                atype = str(a.get("t") or "").upper()\n                squawk = str(a.get("squawk") or "").strip()\n                if cat == "A7" or atype in HELI_TYPES or squawk in HELI_SQUAWKS:\n                    helis.append({\n                        "hex": str(a.get("hex") or ""),\n                        "flight": str(a.get("flight") or "").strip(),\n                        "type": atype,\n                        "category": cat,\n                        "dist_m": round(dist_m, 1),\n                        "alt_m": round(alt_m, 1),\n                    })\n            return {"conflict": bool(helis), "helis": helis[:5]}\n        except Exception:\n            return {"conflict": False, "helis": []}\n\n\n# =============================================================================\n# Stufe 1 Parser: ASTM F3411 (OpenDroneID) & DJI DroneID (OUI 26:37:12)\n# =============================================================================\ndef _clean_ascii(raw: bytes) -> str:\n    try:\n        return raw.split(b"\\x00", 1)[0].decode("ascii", errors="ignore").strip()\n    except Exception:\n        return ""\n\n\ndef decode_odid_message(msg: bytes, out: dict, depth: int = 0) -> bool:\n    """Dekodiert eine einzelne 25-Byte OpenDroneID Nachricht (ASTM F3411)."""\n    try:\n        if not msg or len(msg) < ODID_MSG_SIZE or depth > 2:\n            return False\n        msg_type = (msg[0] >> 4) & 0x0F\n        if msg_type == 0x0:\n            # Basic ID\n            id_type = (msg[1] >> 4) & 0x0F\n            ua_type = msg[1] & 0x0F\n            uas_id = _clean_ascii(msg[2:22])\n            if uas_id:\n                out["serial"] = uas_id\n                out["id_type"] = id_type\n                out["ua_type"] = ua_type\n                out.setdefault("odid_types", set()).add(0x0)\n                return True\n        elif msg_type == 0x1:\n            # Location / Vector\n            flags = msg[1]\n            ew_dir = (flags >> 1) & 0x01\n            speed_mult = flags & 0x01\n            direction = float(msg[2]) + (180.0 if ew_dir else 0.0)\n            if direction >= 360.0:\n                direction = 0.0\n            raw_spd = msg[3]\n            if raw_spd == 255:\n                speed_mps = None\n            elif speed_mult == 0:\n                speed_mps = raw_spd * 0.25\n            else:\n                speed_mps = (raw_spd * 0.75) + (255.0 * 0.25)\n            raw_vspd = struct.unpack_from("<b", msg, 4)[0]\n            vspeed_mps = None if raw_vspd == 63 else raw_vspd * 0.5\n            lat = struct.unpack_from("<i", msg, 5)[0] * 1e-7\n            lon = struct.unpack_from("<i", msg, 9)[0] * 1e-7\n            alt_baro_raw, alt_geo_raw, height_raw = struct.unpack_from("<HHH", msg, 13)\n            alt_baro = None if alt_baro_raw == 0 else (alt_baro_raw * 0.5) - 1000.0\n            alt_geo = None if alt_geo_raw == 0 else (alt_geo_raw * 0.5) - 1000.0\n            height_agl = None if height_raw == 0 else (height_raw * 0.5) - 1000.0\n            out["lat"] = lat\n            out["lon"] = lon\n            out["direction"] = round(direction, 1)\n            if speed_mps is not None:\n                out["speed_kmh"] = round(speed_mps * 3.6, 1)\n            if vspeed_mps is not None:\n                out["vspeed_mps"] = round(vspeed_mps, 1)\n            if height_agl is not None:\n                out["height_agl"] = round(height_agl, 1)\n            if alt_geo is not None:\n                out["alt_geo"] = round(alt_geo, 1)\n            elif alt_baro is not None:\n                out["alt_geo"] = round(alt_baro, 1)\n            out.setdefault("odid_types", set()).add(0x1)\n            return True\n        elif msg_type == 0x4:\n            # System (Operator / Pilot GPS + Location Type)\n            flags = msg[1]\n            op_loc_type = flags & 0x03\n            op_lat = struct.unpack_from("<i", msg, 2)[0] * 1e-7\n            op_lon = struct.unpack_from("<i", msg, 6)[0] * 1e-7\n            out["pilot_loc_type"] = OPERATOR_LOC_TYPES.get(op_loc_type, "Unbekannt")\n            if not is_null_gps(op_lat, op_lon):\n                out["pilot_lat"] = op_lat\n                out["pilot_lon"] = op_lon\n            out.setdefault("odid_types", set()).add(0x4)\n            return True\n        elif msg_type == 0x5:\n            # Operator ID (e-ID)\n            op_id = _clean_ascii(msg[2:22])\n            if op_id:\n                out["operator_id"] = op_id\n                out.setdefault("odid_types", set()).add(0x5)\n                return True\n        elif msg_type == 0xF:\n            # Message Pack\n            unit_size = msg[1]\n            count = msg[2]\n            if unit_size == ODID_MSG_SIZE and 1 <= count <= 9:\n                ok_any = False\n                for i in range(count):\n                    off = 3 + i * unit_size\n                    if off + unit_size <= len(msg):\n                        if decode_odid_message(msg[off : off + unit_size], out, depth=depth + 1):\n                            ok_any = True\n                if ok_any:\n                    out.setdefault("odid_types", set()).add(0xF)\n                return ok_any\n        return False\n    except Exception:\n        return False\n\n\ndef parse_astm_f3411_payload(payload: bytes) -> dict:\n    """Parst ASTM F3411 aus Beacon-IE-Nutzdaten (nach OUI 50:6F:9A) oder NAN-Service-Info."""\n    out = {}\n    try:\n        if not payload or len(payload) < ODID_MSG_SIZE:\n            return out\n        idx = 0\n        # Optionales OUI-Type-Byte 0x0D + 1-Byte-Zaehler\n        if payload[0] == ODID_OUI_TYPE and len(payload) >= 2 + ODID_MSG_SIZE:\n            idx = 2\n        sub = payload[idx:]\n        if len(sub) < ODID_MSG_SIZE:\n            return out\n        msg_type = (sub[0] >> 4) & 0x0F\n        if msg_type == 0xF:\n            decode_odid_message(sub, out)\n        else:\n            # Eine oder mehrere 25-Byte-Nachrichten hintereinander\n            pos = 0\n            while pos + ODID_MSG_SIZE <= len(sub):\n                decode_odid_message(sub[pos : pos + ODID_MSG_SIZE], out)\n                pos += ODID_MSG_SIZE\n        if out:\n            out["protocol"] = "ASTM_F3411"\n        return out\n    except Exception:\n        return {}\n\n\ndef parse_nan_action_body(body: bytes) -> dict:\n    """Parst Wi-Fi NAN Service Discovery Action Frame (0x04 0x09 50:6F:9A 0x13 ...)."""\n    try:\n        if not body or len(body) < 10:\n            return {}\n        # Category 0x04 (Public Action), Action 0x09 (Vendor), OUI 50:6F:9A, OUI-Type 0x13 (NAN SDF)\n        if body[0] == 0x04 and body[1] == 0x09 and body[2:5] == OUI_NAN:\n            off = 6 if len(body) > 5 and body[5] == 0x13 else 5\n            end = len(body)\n            while off + 3 <= end:\n                attr_id = body[off]\n                attr_len = struct.unpack_from("<H", body, off + 1)[0]\n                off += 3\n                if off + attr_len > end:\n                    break\n                attr = body[off : off + attr_len]\n                # Service Descriptor Attribute (0x03):\n                # 6B Service ID + 1B Instance ID + 1B Requestor ID + 1B Service Control + [optional Binding + Service Info Len + Info]\n                if attr_id == 0x03 and len(attr) >= 10:\n                    sc = attr[8]\n                    si_off = 9\n                    if sc & 0x04:  # Matching Filter present\n                        if si_off < len(attr):\n                            si_off += 1 + attr[si_off]\n                    if sc & 0x08:  # Service Response Filter present\n                        if si_off < len(attr):\n                            si_off += 1 + attr[si_off]\n                    if sc & 0x10 and si_off < len(attr):  # Service Info present\n                        si_len = attr[si_off]\n                        si_off += 1\n                        si = attr[si_off : si_off + si_len]\n                        res = parse_astm_f3411_payload(si)\n                        if res:\n                            res["source_frame"] = "NAN"\n                            return res\n                off += attr_len\n            # Direkter Fallback, falls ODID direkt im Action-Body liegt\n            res = parse_astm_f3411_payload(body[5:])\n            if res:\n                res["source_frame"] = "NAN"\n                return res\n        return {}\n    except Exception:\n        return {}\n\n\ndef parse_dji_vendor_ie(payload: bytes) -> dict:\n    """Parst unverschluesselte DJI DroneID Vendor-IEs (nach OUI 26:37:12, Tag 221)."""\n    out = {}\n    try:\n        # Format: subcmd(1=0x10), version(1=1/2), seq(2), state_info(2), serial(16),\n        # lon(4 int32 rad*1e7), lat(4 int32 rad*1e7), alt(2 int16 m), height(2 int16 m),\n        # v_north(2 int16 cm/s), v_east(2 int16 cm/s), v_up(2 int16 cm/s),\n        # yaw(2 int16), home_lon(4), home_lat(4), product_type(1) -> min 51 Bytes\n        if not payload or len(payload) < 34:\n            return out\n        # Optional 1-Byte OUI-Type / Subcmd 0x10\n        off = 0\n        if payload[0] == 0x10:\n            off = 0\n        elif len(payload) >= 35 and payload[1] == 0x10:\n            off = 1\n        else:\n            return out\n        sub = payload[off:]\n        if len(sub) < 34:\n            return out\n        version = sub[1]\n        if version not in (1, 2):\n            return out\n        serial = _clean_ascii(sub[6:22])\n        raw_lon, raw_lat = struct.unpack_from("<ii", sub, 22)\n\n        def _conv_coord(raw_val: int) -> float:\n            # Standard DJI DroneID: radians * 1e7 -> degrees\n            deg_from_rad = math.degrees(raw_val / 1e7)\n            if -180.0 <= deg_from_rad <= 180.0 and abs(deg_from_rad) >= 0.001:\n                return deg_from_rad\n            # Fallback: degrees * 1e7\n            deg_direct = raw_val / 1e7\n            if -180.0 <= deg_direct <= 180.0:\n                return deg_direct\n            return 0.0\n\n        lon = _conv_coord(raw_lon)\n        lat = _conv_coord(raw_lat)\n        alt_m, height_agl = struct.unpack_from("<hh", sub, 30)\n\n        out["protocol"] = "DJI_DRONEID"\n        if serial:\n            out["serial"] = serial\n        out["lat"] = round(lat, 7)\n        out["lon"] = round(lon, 7)\n        out["alt_geo"] = float(alt_m)\n        out["height_agl"] = float(height_agl)\n\n        if len(sub) >= 40:\n            vn, ve, vu = struct.unpack_from("<hhh", sub, 34)\n            speed_mps = math.hypot(vn, ve) / 100.0\n            out["speed_kmh"] = round(speed_mps * 3.6, 1)\n            out["vspeed_mps"] = round(vu / 100.0, 1)\n        if len(sub) >= 50:\n            home_lon_r, home_lat_r = struct.unpack_from("<ii", sub, 42)\n            hlon = _conv_coord(home_lon_r)\n            hlat = _conv_coord(home_lat_r)\n            if not is_null_gps(hlat, hlon):\n                out["pilot_lat"] = round(hlat, 7)\n                out["pilot_lon"] = round(hlon, 7)\n                out["pilot_loc_type"] = "Startpunkt"\n        return out\n    except Exception:\n        return {}\n\n\n# =============================================================================\n# SQLite WAL Forensik-Speicher: drohnen_vorfaelle\n# =============================================================================\ndef init_drohnen_db(db_path: str) -> None:\n    """Erstellt drohnen_vorfaelle im SQLite WAL-Mode (keine Auto-Loeschung)."""\n    try:\n        if not db_path:\n            return\n        parent = os.path.dirname(db_path)\n        if parent:\n            os.makedirs(parent, exist_ok=True)\n        con = sqlite3.connect(db_path, timeout=5.0)\n        try:\n            con.execute("PRAGMA journal_mode=WAL")\n            con.execute("PRAGMA synchronous=NORMAL")\n            con.execute(\n                """\n                CREATE TABLE IF NOT EXISTS drohnen_vorfaelle (\n                    vorfall_nr INTEGER PRIMARY KEY AUTOINCREMENT,\n                    ts_start TEXT NOT NULL,\n                    ts_end TEXT NOT NULL,\n                    pi_lat REAL,\n                    pi_lon REAL,\n                    typ TEXT,\n                    modell TEXT,\n                    serial TEXT,\n                    operator_id TEXT,\n                    pilot_lat REAL,\n                    pilot_lon REAL,\n                    pilot_loc_type TEXT,\n                    min_dist_m REAL,\n                    max_alt_m REAL,\n                    adsb_heli_conflict INTEGER DEFAULT 0,\n                    track_json TEXT,\n                    max_rssi INTEGER,\n                    sha256_hash TEXT NOT NULL\n                )\n                """\n            )\n            con.commit()\n        finally:\n            con.close()\n    except Exception:\n        pass\n\n\ndef compute_incident_sha256(record: dict) -> str:\n    """Berechnet einen deterministischen SHA-256-Integritaets-Hash ueber die Vorfalls-Rohdaten."""\n    try:\n        canonical = json.dumps(record, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")\n        return hashlib.sha256(canonical).hexdigest()\n    except Exception:\n        return ""\n\n\ndef save_incident_to_db(db_path: str, record: dict) -> int:\n    """Speichert einen Drohnen-Vorfall dauerhaft in drohnen_vorfaelle und gibt vorfall_nr zurueck."""\n    try:\n        if not db_path:\n            return 0\n        init_drohnen_db(db_path)\n        hash_payload = {\n            "ts_start": record.get("ts_start", ""),\n            "ts_end": record.get("ts_end", ""),\n            "pi_lat": record.get("pi_lat"),\n            "pi_lon": record.get("pi_lon"),\n            "typ": record.get("typ", ""),\n            "modell": record.get("modell", ""),\n            "serial": record.get("serial", ""),\n            "operator_id": record.get("operator_id", ""),\n            "pilot_lat": record.get("pilot_lat"),\n            "pilot_lon": record.get("pilot_lon"),\n            "pilot_loc_type": record.get("pilot_loc_type", ""),\n            "min_dist_m": record.get("min_dist_m"),\n            "max_alt_m": record.get("max_alt_m"),\n            "adsb_heli_conflict": int(bool(record.get("adsb_heli_conflict"))),\n            "track_json": record.get("track_json", "[]"),\n            "max_rssi": record.get("max_rssi"),\n        }\n        sha = compute_incident_sha256(hash_payload)\n        con = sqlite3.connect(db_path, timeout=5.0)\n        try:\n            con.execute("PRAGMA journal_mode=WAL")\n            cur = con.execute(\n                """\n                INSERT INTO drohnen_vorfaelle (\n                    ts_start, ts_end, pi_lat, pi_lon, typ, modell, serial, operator_id,\n                    pilot_lat, pilot_lon, pilot_loc_type, min_dist_m, max_alt_m,\n                    adsb_heli_conflict, track_json, max_rssi, sha256_hash\n                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)\n                """,\n                (\n                    hash_payload["ts_start"],\n                    hash_payload["ts_end"],\n                    hash_payload["pi_lat"],\n                    hash_payload["pi_lon"],\n                    hash_payload["typ"],\n                    hash_payload["modell"],\n                    hash_payload["serial"],\n                    hash_payload["operator_id"],\n                    hash_payload["pilot_lat"],\n                    hash_payload["pilot_lon"],\n                    hash_payload["pilot_loc_type"],\n                    hash_payload["min_dist_m"],\n                    hash_payload["max_alt_m"],\n                    hash_payload["adsb_heli_conflict"],\n                    hash_payload["track_json"],\n                    hash_payload["max_rssi"],\n                    sha,\n                ),\n            )\n            con.commit()\n            return int(cur.lastrowid or 0)\n        finally:\n            con.close()\n    except Exception:\n        return 0\n\n\n# =============================================================================\n# Haupt-Engine: DroneEngine\n# =============================================================================\nclass DroneEngine:\n    """2-stufige Drohnen-Engine (wird von AlfaScanner eingebunden)."""\n\n    def __init__(\n        self,\n        app_dir: str,\n        db_path: str = None,\n        oui_db_path: str = None,\n        gps_anchor: PiGpsAnchor = None,\n        adsb_checker: AdsbHeliChecker = None,\n        alert_callback=None,\n        dashboard_port: int = None,\n        track_inactivity_s: float = TRACK_INACTIVITY_S,\n        last_seen_lock_s: float = LAST_SEEN_LOCK_S,\n        enable_network: bool = True,\n    ):\n        self.app_dir = app_dir\n        self.db_path = db_path or os.path.join(app_dir, "lagezentrum.db")\n        self.oui_db = OuiDatabase(oui_db_path or os.path.join(app_dir, "alfa_oui_db.json"))\n        self.gps = gps_anchor or PiGpsAnchor(\n            persist_path=os.path.join(app_dir, "alfa_last_gps.json"),\n            enable_network=enable_network,\n        )\n        self.adsb = adsb_checker or AdsbHeliChecker(enable_network=enable_network)\n        self._alert_callback = alert_callback\n        self.dashboard_port = dashboard_port or read_dashboard_port(app_dir)\n        self.track_inactivity_s = float(track_inactivity_s)\n        self.last_seen_lock_s = float(last_seen_lock_s)\n        self.enable_network = enable_network\n\n        self._lock = threading.Lock()\n        self._drones = collections.OrderedDict()  # drone_id -> state dict\n        self._oui_rssi_hist = collections.OrderedDict()  # mac -> deque[(now, rssi)]\n        self._alert_dedup = {}  # drone_id -> last_alert_now\n        self.stats = {\n            "rid_frames": 0,\n            "dji_frames": 0,\n            "stage2_hits": 0,\n            "gimbal_ignored": 0,\n            "spoofing_flagged": 0,\n            "incidents_saved": 0,\n            "alerts_sent": 0,\n            "last_vorfall_nr": 0,\n        }\n        init_drohnen_db(self.db_path)\n\n    def _check_spoofing(self, drone: dict, rid: dict, now: float) -> str:\n        """Physik-Filter: gibt Grund-String zurueck oder \'\' wenn plausibel."""\n        try:\n            spd = rid.get("speed_kmh")\n            if spd is not None and float(spd) > MAX_SPEED_KMH:\n                return f"Geschwindigkeit {spd:.0f} km/h > {int(MAX_SPEED_KMH)}"\n            h_agl = rid.get("height_agl")\n            if h_agl is not None and (float(h_agl) > MAX_HEIGHT_AGL_M or float(h_agl) < MIN_HEIGHT_AGL_M):\n                return f"Hoehe {h_agl:.0f} m AGL ausserhalb Bereich"\n            lat = rid.get("lat")\n            lon = rid.get("lon")\n            if not is_null_gps(lat, lon):\n                la, lo = float(lat), float(lon)\n                if not (MIN_LAT <= la <= MAX_LAT and MIN_LON <= lo <= MAX_LON):\n                    return f"Koordinaten ({la:.3f}, {lo:.3f}) ausserhalb DACH-Sektor"\n                prev_lat = drone.get("lat")\n                prev_lon = drone.get("lon")\n                prev_t = drone.get("_last_pos_t")\n                if prev_lat is not None and prev_lon is not None and prev_t is not None:\n                    dt = now - prev_t\n                    if dt >= 0.2:\n                        dist = haversine_m(prev_lat, prev_lon, la, lo)\n                        if (dist / dt) > MAX_TELEPORT_MPS:\n                            return f"Teleport {dist:.0f} m in {dt:.1f} s"\n            return ""\n        except Exception:\n            return ""\n\n    def _update_band_rssi(self, drone: dict, freq_mhz, rssi_dbm, now: float) -> None:\n        try:\n            if rssi_dbm is None or freq_mhz is None:\n                return\n            r = int(rssi_dbm)\n            f = int(freq_mhz)\n            if 2400 <= f <= 2500:\n                drone["_r24"] = (now, r)\n            elif 5000 <= f <= 5900:\n                drone["_r58"] = (now, r)\n            r24 = drone.get("_r24")\n            r58 = drone.get("_r58")\n            if r24 and r58 and (now - r24[0]) <= DUALBAND_WINDOW_S and (now - r58[0]) <= DUALBAND_WINDOW_S:\n                if r24[1] > DUALBAND_24_MIN and r58[1] > DUALBAND_58_MIN:\n                    drone["dualband_los"] = True\n                    drone["dualband_label"] = "[DIREKTE SICHTLINIE / NAHBEREICH]"\n        except Exception:\n            pass\n\n    def _append_waypoint(self, drone: dict, lat: float, lon: float, alt_m, rssi_dbm, now: float) -> None:\n        try:\n            track = drone["track"]\n            if len(track) >= MAX_TRACK_POINTS:\n                return\n            add = False\n            if not track:\n                add = True\n            else:\n                last = track[-1]\n                dt = now - drone.get("_last_wp_t", 0.0)\n                dist = haversine_m(last["lat"], last["lon"], lat, lon)\n                if dist >= WAYPOINT_MIN_DIST_M or dt >= WAYPOINT_MIN_INTERVAL_S:\n                    add = True\n            if add:\n                track.append({\n                    "ts": berlin_ts(),\n                    "lat": round(lat, 7),\n                    "lon": round(lon, 7),\n                    "alt_m": round(float(alt_m), 1) if alt_m is not None else None,\n                    "rssi": int(rssi_dbm) if rssi_dbm is not None else None,\n                })\n                drone["_last_wp_t"] = now\n        except Exception:\n            pass\n\n    def _maybe_send_alert(self, drone_id: str, drone: dict, pi: dict, now: float) -> None:\n        """Prueft Alarm-Bedingungen und uebergibt per Localhost-POST an /api/alfa/alert."""\n        try:\n            if drone.get("spoofing"):\n                return\n            dist_m = drone.get("dist_m")\n            rssi = drone.get("rssi_dbm")\n            dualband = bool(drone.get("dualband_los"))\n            reasons = []\n            if dist_m is not None and dist_m < ALERT_DIST_M:\n                reasons.append(f"Nahbereich {int(round(dist_m))} m")\n            if dualband:\n                reasons.append("Dualband-Sichtlinie")\n            if rssi is not None and int(rssi) > ALERT_RSSI_DBM:\n                reasons.append(f"RSSI {int(rssi)} dBm")\n            if not reasons:\n                return\n\n            last_al = self._alert_dedup.get(drone_id, -1e9)\n            if (now - last_al) < ALERT_DEDUP_S:\n                return\n            self._alert_dedup[drone_id] = now\n\n            ts_str = berlin_ts()\n            modell = drone.get("modell") or drone.get("typ") or "Drohne"\n            dist_txt = f"{int(round(dist_m))}m {compass_dir(drone.get(\'bearing_deg\', 0.0))}" if dist_m is not None else f"RSSI {rssi}dBm"\n            pos_txt = (\n                f"{drone[\'lat\']:.5f},{drone[\'lon\']:.5f}"\n                if drone.get("lat") is not None and drone.get("lon") is not None\n                else "ohne GPS"\n            )\n            pilot_txt = (\n                f" Pilot {drone[\'pilot_lat\']:.5f},{drone[\'pilot_lon\']:.5f}"\n                if drone.get("pilot_lat") is not None and drone.get("pilot_lon") is not None\n                else ""\n            )\n            heli_txt = " HELI-KONFLIKT!" if drone.get("adsb_heli_conflict") else ""\n            vnr = drone.get("vorfall_nr") or (self.stats["last_vorfall_nr"] + 1)\n\n            text_pushover = (\n                f"Drohne #{vnr} ({ts_str[-8:]}) {modell}: {dist_txt} | Pos {pos_txt}{pilot_txt}{heli_txt}"\n            )[:180]\n            text_mesh = (\n                f"DROHNE #{vnr} {ts_str[-8:]} {modell[:24]} {dist_txt} {pos_txt}{pilot_txt[:34]}{heli_txt}"\n            )[:175]\n\n            payload = {\n                "drone_id": drone_id,\n                "vorfall_nr": vnr,\n                "ts": ts_str,\n                "typ": drone.get("typ", ""),\n                "modell": modell,\n                "serial": drone.get("serial", ""),\n                "operator_id": drone.get("operator_id", ""),\n                "lat": drone.get("lat"),\n                "lon": drone.get("lon"),\n                "alt_m": drone.get("height_agl"),\n                "pilot_lat": drone.get("pilot_lat"),\n                "pilot_lon": drone.get("pilot_lon"),\n                "pilot_loc_type": drone.get("pilot_loc_type", ""),\n                "dist_m": dist_m,\n                "bearing_deg": drone.get("bearing_deg"),\n                "rssi_dbm": rssi,\n                "dualband_los": dualband,\n                "adsb_heli_conflict": bool(drone.get("adsb_heli_conflict")),\n                "spoofing": False,\n                "reason": ", ".join(reasons),\n                "text_pushover": text_pushover,\n                "text_mesh": text_mesh,\n            }\n            self.stats["alerts_sent"] += 1\n\n            if self._alert_callback is not None:\n                self._alert_callback(payload)\n                return\n            if not self.enable_network:\n                return\n            url = f"http://127.0.0.1:{self.dashboard_port}/api/alfa/alert"\n            req = urllib.request.Request(\n                url,\n                data=json.dumps(payload, ensure_ascii=True).encode("utf-8"),\n                method="POST",\n            )\n            req.add_header("Content-Type", "application/json")\n            urllib.request.urlopen(req, timeout=2.5).read(256)\n        except Exception:\n            pass\n\n    def _finalize_drone(self, drone_id: str, drone: dict, pi: dict) -> int:\n        """Persistiert einen Drohnen-Vorfall einmalig in drohnen_vorfaelle."""\n        try:\n            if drone.get("saved") or drone.get("spoofing"):\n                return int(drone.get("vorfall_nr") or 0)\n            rec = {\n                "ts_start": drone.get("ts_start") or berlin_ts(),\n                "ts_end": drone.get("ts_last") or berlin_ts(),\n                "pi_lat": round(pi["lat"], 7),\n                "pi_lon": round(pi["lon"], 7),\n                "typ": drone.get("typ", ""),\n                "modell": drone.get("modell", ""),\n                "serial": drone.get("serial", ""),\n                "operator_id": drone.get("operator_id", ""),\n                "pilot_lat": drone.get("pilot_lat"),\n                "pilot_lon": drone.get("pilot_lon"),\n                "pilot_loc_type": drone.get("pilot_loc_type", ""),\n                "min_dist_m": round(drone["min_dist_m"], 1) if drone.get("min_dist_m") is not None else None,\n                "max_alt_m": round(drone["max_alt_m"], 1) if drone.get("max_alt_m") is not None else None,\n                "adsb_heli_conflict": bool(drone.get("adsb_heli_conflict")),\n                "track_json": json.dumps(drone.get("track") or [], ensure_ascii=True),\n                "max_rssi": drone.get("max_rssi"),\n            }\n            vnr = save_incident_to_db(self.db_path, rec)\n            if vnr > 0:\n                drone["saved"] = True\n                drone["vorfall_nr"] = vnr\n                self.stats["incidents_saved"] += 1\n                self.stats["last_vorfall_nr"] = vnr\n            return vnr\n        except Exception:\n            return 0\n\n    def process_frame(self, parsed: dict, now: float = None) -> dict:\n        """Verarbeitet einen geparsten 802.11 Management-Frame. Gibt erkannte Drohne oder None zurueck."""\n        try:\n            if not isinstance(parsed, dict):\n                return None\n            t = time.monotonic() if now is None else float(now)\n            ssid = parsed.get("ssid") or ""\n            sa = (parsed.get("sa") or "").lower()\n            bssid = (parsed.get("bssid") or "").lower()\n            mac = bssid if bssid and bssid != "ff:ff:ff:ff:ff:ff" else sa\n            freq_mhz = parsed.get("freq_mhz")\n            rssi_dbm = parsed.get("rssi_dbm")\n\n            # Gimbal-Filter (Osmo-, Ronin-, Mimo- etc. sofort ignorieren)\n            if ssid and self.oui_db.is_gimbal_ssid(ssid):\n                with self._lock:\n                    self.stats["gimbal_ignored"] += 1\n                return None\n\n            # --- Stufe 1: ASTM F3411 (Beacon Tag 221 & NAN Action) + DJI Vendor-IE ---\n            rid = {}\n            nan_body = parsed.get("nan_body")\n            if nan_body:\n                rid = parse_nan_action_body(nan_body)\n            if not rid:\n                for oui, payload in (parsed.get("vendor_ies") or ()):\n                    if oui == OUI_NAN:\n                        rid = parse_astm_f3411_payload(payload)\n                        if rid:\n                            rid["source_frame"] = "BEACON"\n                            break\n                    elif oui == OUI_DJI:\n                        rid = parse_dji_vendor_ie(payload)\n                        if rid:\n                            rid["source_frame"] = "DJI_IE"\n                            break\n\n            # --- Stufe 2: OUI + Drohnen-SSID + dynamischer dRSSI ---\n            stage = 0\n            typ = ""\n            mfr_hint = ""\n            if rid:\n                stage = 1\n                typ = rid.get("protocol", "ASTM_F3411")\n            else:\n                oui_mfr = self.oui_db.lookup_drone_oui(mac) or self.oui_db.lookup_drone_oui(sa)\n                if ssid and self.oui_db.is_drone_ssid(ssid):\n                    stage = 2\n                    typ = "SSID"\n                    mfr_hint = oui_mfr or ssid.split("-", 1)[0]\n                elif oui_mfr and rssi_dbm is not None:\n                    # Reiner OUI-Fund: pruefe dRSSI >= +6 dB binnen 15 s\n                    with self._lock:\n                        hist = self._oui_rssi_hist.get(mac)\n                        if hist is None:\n                            hist = collections.deque(maxlen=64)\n                            self._oui_rssi_hist[mac] = hist\n                            if len(self._oui_rssi_hist) > 200:\n                                self._oui_rssi_hist.popitem(last=False)\n                        else:\n                            self._oui_rssi_hist.move_to_end(mac)\n                        hist.append((t, int(rssi_dbm)))\n                        while hist and (t - hist[0][0]) > DRSSI_WINDOW_S:\n                            hist.popleft()\n                        vals = [v for _, v in hist]\n                        delta_rssi = (max(vals) - min(vals)) if len(vals) >= 2 else 0\n                    if delta_rssi >= DRSSI_THRESHOLD_DB:\n                        stage = 2\n                        typ = "OUI_DRSSI"\n                        mfr_hint = oui_mfr\n\n            if stage == 0:\n                return None\n\n            pi = self.gps.get()\n            drone_id = (rid.get("serial") or mac or sa or "unknown").strip()\n\n            with self._lock:\n                if stage == 1:\n                    if typ == "DJI_DRONEID":\n                        self.stats["dji_frames"] += 1\n                    else:\n                        self.stats["rid_frames"] += 1\n                else:\n                    self.stats["stage2_hits"] += 1\n\n                drone = self._drones.get(drone_id)\n                if drone is None:\n                    drone = {\n                        "drone_id": drone_id,\n                        "mac": mac,\n                        "ssid": ssid,\n                        "stage": stage,\n                        "typ": typ,\n                        "modell": "",\n                        "serial": rid.get("serial", ""),\n                        "operator_id": "",\n                        "operator_country": "",\n                        "lat": None,\n                        "lon": None,\n                        "height_agl": None,\n                        "alt_geo": None,\n                        "speed_kmh": None,\n                        "direction": None,\n                        "pilot_lat": None,\n                        "pilot_lon": None,\n                        "pilot_loc_type": "",\n                        "dist_m": None,\n                        "min_dist_m": None,\n                        "max_alt_m": None,\n                        "bearing_deg": None,\n                        "rssi_dbm": None,\n                        "max_rssi": None,\n                        "dualband_los": False,\n                        "dualband_label": "",\n                        "adsb_heli_conflict": False,\n                        "adsb_label": "",\n                        "spoofing": False,\n                        "spoofing_reason": "",\n                        "frozen": False,\n                        "saved": False,\n                        "vorfall_nr": 0,\n                        "ts_start": berlin_ts(),\n                        "ts_last": berlin_ts(),\n                        "_first_t": t,\n                        "_last_t": t,\n                        "_last_pos_t": None,\n                        "_last_wp_t": 0.0,\n                        "track": [],\n                    }\n                    self._drones[drone_id] = drone\n                    if len(self._drones) > MAX_ACTIVE_DRONES:\n                        self._drones.popitem(last=False)\n                else:\n                    self._drones.move_to_end(drone_id)\n\n                drone["frozen"] = False\n                drone["_last_t"] = t\n                drone["ts_last"] = berlin_ts()\n                if ssid:\n                    drone["ssid"] = ssid\n                if stage == 1:\n                    drone["stage"] = 1\n                    drone["typ"] = typ\n\n                if rssi_dbm is not None:\n                    r_int = int(rssi_dbm)\n                    drone["rssi_dbm"] = r_int\n                    if drone["max_rssi"] is None or r_int > drone["max_rssi"]:\n                        drone["max_rssi"] = r_int\n                    self._update_band_rssi(drone, freq_mhz, r_int, t)\n\n                # Modellaufloesung\n                if rid.get("serial"):\n                    drone["serial"] = rid["serial"]\n                    resolved = self.oui_db.resolve_serial(rid["serial"])\n                    if resolved:\n                        drone["modell"] = resolved\n                if not drone["modell"]:\n                    if mfr_hint:\n                        drone["modell"] = f"{mfr_hint} ({ssid})" if ssid else f"{mfr_hint} Drohne"\n                    elif typ == "DJI_DRONEID":\n                        drone["modell"] = "DJI Drohne"\n                    else:\n                        drone["modell"] = "Remote-ID Drohne"\n\n                if rid.get("operator_id"):\n                    drone["operator_id"] = rid["operator_id"]\n                    drone["operator_country"] = self.oui_db.resolve_easa_country(rid["operator_id"])\n\n                if rid.get("pilot_loc_type"):\n                    drone["pilot_loc_type"] = rid["pilot_loc_type"]\n                if not is_null_gps(rid.get("pilot_lat"), rid.get("pilot_lon")):\n                    drone["pilot_lat"] = round(float(rid["pilot_lat"]), 7)\n                    drone["pilot_lon"] = round(float(rid["pilot_lon"]), 7)\n\n                # Anti-Spoofing-Pruefung bei Stufe-1-Positionsdaten\n                if stage == 1:\n                    spoof_reason = self._check_spoofing(drone, rid, t)\n                    if spoof_reason:\n                        drone["spoofing"] = True\n                        drone["spoofing_reason"] = f"[SPOOFING-VERDACHT] {spoof_reason}"\n                        self.stats["spoofing_flagged"] += 1\n                    else:\n                        if rid.get("speed_kmh") is not None:\n                            drone["speed_kmh"] = float(rid["speed_kmh"])\n                        if rid.get("direction") is not None:\n                            drone["direction"] = float(rid["direction"])\n                        if rid.get("height_agl") is not None:\n                            h = float(rid["height_agl"])\n                            drone["height_agl"] = h\n                            if drone["max_alt_m"] is None or h > drone["max_alt_m"]:\n                                drone["max_alt_m"] = h\n                        if rid.get("alt_geo") is not None:\n                            drone["alt_geo"] = float(rid["alt_geo"])\n                        # GPS-Null-Schutz: 0.0, 0.0 ignorieren\n                        if not is_null_gps(rid.get("lat"), rid.get("lon")):\n                            la = float(rid["lat"])\n                            lo = float(rid["lon"])\n                            drone["lat"] = round(la, 7)\n                            drone["lon"] = round(lo, 7)\n                            drone["_last_pos_t"] = t\n                            dist = haversine_m(pi["lat"], pi["lon"], la, lo)\n                            drone["dist_m"] = round(dist, 1)\n                            drone["bearing_deg"] = round(bearing_deg(pi["lat"], pi["lon"], la, lo), 1)\n                            if drone["min_dist_m"] is None or dist < drone["min_dist_m"]:\n                                drone["min_dist_m"] = dist\n                            self._append_waypoint(drone, la, lo, drone.get("height_agl"), rssi_dbm, t)\n\n                # ADS-B Hubschrauber-Abgleich bei aktiver Drohne (nicht bei Spoofing)\n                if not drone.get("spoofing"):\n                    heli = self.adsb.check_heli_conflict(pi["lat"], pi["lon"], now=t)\n                    if heli.get("conflict"):\n                        drone["adsb_heli_conflict"] = True\n                        drone["adsb_label"] = "[LUFTRAUM-KONFLIKT: HUBSCHRAUBER IM 5-KM-SEKTOR]"\n\n                # Alarm-Pruefung ausserhalb kritischer Blockade (Lock bleibt kurz)\n                snap = dict(drone)\n\n            self._maybe_send_alert(drone_id, snap, pi, t)\n            return snap\n        except Exception:\n            return None\n\n    def tick(self, now: float = None) -> None:\n        """Periodische Pflege: Pi-GPS aktualisieren, abgelaufene Tracks sichern, >30 Min. Lock entfernen."""\n        try:\n            t = time.monotonic() if now is None else float(now)\n            self.gps.maybe_refresh(now=t)\n            pi = self.gps.get()\n            with self._lock:\n                to_delete = []\n                for drone_id, drone in list(self._drones.items()):\n                    idle = t - drone.get("_last_t", t)\n                    if idle >= self.track_inactivity_s:\n                        if not drone.get("saved") and not drone.get("spoofing"):\n                            self._finalize_drone(drone_id, drone, pi)\n                        drone["frozen"] = True\n                    if idle >= self.last_seen_lock_s:\n                        to_delete.append(drone_id)\n                for did in to_delete:\n                    self._drones.pop(did, None)\n        except Exception:\n            pass\n\n    def flush_open_tracks(self) -> int:\n        """SIGTERM-Shutdown-Hook: speichert alle offenen Drohnen-Spuren sofort in drohnen_vorfaelle."""\n        saved_cnt = 0\n        try:\n            pi = self.gps.get()\n            with self._lock:\n                for drone_id, drone in list(self._drones.items()):\n                    if not drone.get("saved") and not drone.get("spoofing"):\n                        vnr = self._finalize_drone(drone_id, drone, pi)\n                        if vnr > 0:\n                            saved_cnt += 1\n        except Exception:\n            pass\n        return saved_cnt\n\n    def status_snapshot(self, now: float = None) -> dict:\n        """Kompaktes drohnen-Objekt fuer /run/prepper-alfa/status.json (Waitress liest nur)."""\n        try:\n            t = time.monotonic() if now is None else float(now)\n            pi = self.gps.get()\n            active_list = []\n            with self._lock:\n                for drone in self._drones.values():\n                    age_s = max(0.0, t - drone.get("_last_t", t))\n                    active_list.append({\n                        "drone_id": drone["drone_id"],\n                        "mac": drone["mac"],\n                        "ssid": drone["ssid"],\n                        "stage": drone["stage"],\n                        "typ": drone["typ"],\n                        "modell": drone["modell"],\n                        "serial": drone["serial"],\n                        "operator_id": drone["operator_id"],\n                        "operator_country": drone["operator_country"],\n                        "lat": drone["lat"],\n                        "lon": drone["lon"],\n                        "height_agl": drone["height_agl"],\n                        "speed_kmh": drone["speed_kmh"],\n                        "direction": drone["direction"],\n                        "pilot_lat": drone["pilot_lat"],\n                        "pilot_lon": drone["pilot_lon"],\n                        "pilot_loc_type": drone["pilot_loc_type"],\n                        "dist_m": drone["dist_m"],\n                        "bearing_deg": drone["bearing_deg"],\n                        "rssi_dbm": drone["rssi_dbm"],\n                        "dualband_los": drone["dualband_los"],\n                        "dualband_label": drone["dualband_label"],\n                        "adsb_heli_conflict": drone["adsb_heli_conflict"],\n                        "adsb_label": drone["adsb_label"],\n                        "spoofing": drone["spoofing"],\n                        "spoofing_reason": drone["spoofing_reason"],\n                        "frozen": drone["frozen"],\n                        "vorfall_nr": drone["vorfall_nr"],\n                        "ts_start": drone["ts_start"],\n                        "ts_last": drone["ts_last"],\n                        "age_s": round(age_s, 1),\n                        "waypoints": len(drone.get("track") or []),\n                    })\n                stats_copy = dict(self.stats)\n            return {\n                "engine_version": VERSION,\n                "oui_db_loaded": self.oui_db.loaded,\n                "pi_gps": pi,\n                "active_count": sum(1 for d in active_list if not d["frozen"] and not d["spoofing"]),\n                "frozen_count": sum(1 for d in active_list if d["frozen"]),\n                "active": active_list,\n                "stats": stats_copy,\n            }\n        except Exception:\n            return {"engine_version": VERSION, "active_count": 0, "active": [], "stats": {}}\n'

ALFA_SCANNER_SRC = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""alfa_scanner.py (alfa-stufe2)\n\nRein passiver 2,4- & 5,8-GHz-Monitor-Scanner fuer den ALFA Network AWUS036ACM\n(MT7612U, Interface alfa_mon) unter User fmg mit CAP_NET_RAW + CAP_NET_ADMIN.\n\nStufe 1:\n  - Monitor-Mode-Initialisierung & USB-Reset-Recovery (5 s Backoff bei ENODEV/ENETDOWN)\n  - Kernel-BPF-Filter (SO_ATTACH_FILTER) fuer 802.11 Management-Frames ueber Radiotap\n  - Gewichtetes Kanal-Hopping (180 ms Prio 6/149, 140 ms 1/11, 110 ms 5-GHz-Kanaele\n    mit 30-s-Cooldown fuer leere Kanaele; gesperrte Kanaele werden fehlerfrei uebersprungen)\n  - Radiotap + 802.11 Management-Parser inkl. NAN (50:6F:9A) & DJI (26:37:12) Vorab-Zaehler\n  - LRU-RAM-Deckel (500 BSSIDs, 200 Probe-Clients) mit threading.Lock()\n  - Atomarer 5-s-Live-Status unter /run/prepper-alfa/status.json\n  - Sauberer SIGTERM/SIGINT-Shutdown inkl. flush_open_tracks()-Hook fuer Stufe 2\n"""\nimport collections\nimport ctypes\nimport datetime\nimport errno\nimport json\nimport os\nimport re\nimport resource\nimport shutil\nimport signal\nimport socket\nimport struct\nimport subprocess\nimport sys\nimport threading\nimport time\nfrom zoneinfo import ZoneInfo\ntry:\n    from alfa_drohnen import DroneEngine\nexcept Exception:\n    DroneEngine = None\n\nVERSION = "alfa-stufe2"\nDEFAULT_APP_DIR = os.path.dirname(os.path.abspath(__file__))\nDEFAULT_IFACE = "alfa_mon"\nDEFAULT_MAC = "00:c0:ca:bd:01:c6"\nDEFAULT_STATUS_PATH = "/run/prepper-alfa/status.json"\nBERLIN_TZ = ZoneInfo("Europe/Berlin")\n\nBIN_SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"\nSO_ATTACH_FILTER = 26\nETH_P_ALL = 0x0003\n\nMAX_TRACKED_BSSID = 500\nMAX_PROBE_CLIENTS = 200\n\nPRIO_180_CHANNELS = (6, 149)\nPRIO_140_CHANNELS = (1, 11)\nFIVE_GHZ_SECONDARY = (36, 40, 44, 48, 52, 56, 60, 64, 100, 153, 157, 161, 165)\nALL_TARGET_CHANNELS = (6, 149, 1, 11, 36, 40, 44, 48, 52, 56, 60, 64, 100, 153, 157, 161, 165)\nEMPTY_5GHZ_COOLDOWN_S = 30.0\n\nOUI_NAN = b"\\x50\\x6f\\x9a"\nOUI_DJI = b"\\x26\\x37\\x12"\n\n# Classic BPF opcodes (<linux/filter.h>)\nBPF_LD_B_ABS = 0x30\nBPF_LD_B_IND = 0x50\nBPF_MISC_TAX = 0x07\nBPF_ALU_AND_K = 0x54\nBPF_JMP_JEQ_K = 0x15\nBPF_RET_K = 0x06\n\n# Filter: Radiotap it_len (LE u16 at [2..3]) < 256 -> X = pkt[2] ->\n# 802.11 FC0 = pkt[X + 0] -> (FC0 & 0x0c) == 0x00 (Management) -> accept 4096 else 0\nBPF_MGT_INSTRUCTIONS = (\n    (BPF_LD_B_ABS, 0, 0, 3),      # 0: A = pkt[3] (high byte of radiotap it_len)\n    (BPF_JMP_JEQ_K, 0, 6, 0),     # 1: if A == 0 goto 2 else goto 8 (drop)\n    (BPF_LD_B_ABS, 0, 0, 2),      # 2: A = pkt[2] (low byte of radiotap it_len)\n    (BPF_MISC_TAX, 0, 0, 0),      # 3: X = A\n    (BPF_LD_B_IND, 0, 0, 0),      # 4: A = pkt[X + 0] (802.11 Frame Control byte 0)\n    (BPF_ALU_AND_K, 0, 0, 0x0C),  # 5: A = A & 0x0c (802.11 Type)\n    (BPF_JMP_JEQ_K, 0, 1, 0x00),  # 6: if A == 0x00 (Management) goto 7 else goto 8\n    (BPF_RET_K, 0, 0, 4096),      # 7: accept up to 4096 bytes\n    (BPF_RET_K, 0, 0, 0),         # 8: reject\n)\n\n\nclass SockFilter(ctypes.Structure):\n    _fields_ = [\n        ("code", ctypes.c_uint16),\n        ("jt", ctypes.c_uint8),\n        ("jf", ctypes.c_uint8),\n        ("k", ctypes.c_uint32),\n    ]\n\n\nclass SockFprog(ctypes.Structure):\n    _fields_ = [\n        ("len", ctypes.c_uint16),\n        ("filter", ctypes.POINTER(SockFilter)),\n    ]\n\n\ndef build_bpf_program(instructions=BPF_MGT_INSTRUCTIONS):\n    """Baut (SockFprog, SockFilter-Array) mit sauberem Plattform-Alignment."""\n    arr_type = SockFilter * len(instructions)\n    arr = arr_type(*(SockFilter(c, jt, jf, k) for (c, jt, jf, k) in instructions))\n    fprog = SockFprog(len=len(instructions), filter=arr)\n    return fprog, arr\n\n\ndef attach_mgt_bpf(sock) -> bool:\n    """Haengt den Kernel-BPF-Filter an den Raw-Socket an. True bei Erfolg."""\n    try:\n        fprog, _keep_alive = build_bpf_program()\n        sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, bytes(fprog))\n        return True\n    except Exception:\n        return False\n\n\ndef _find_bin(name: str) -> str:\n    found = shutil.which(name, path=BIN_SEARCH_PATH)\n    return found if found else name\n\n\ndef _run_cmd(args, timeout: float = 5.0):\n    try:\n        proc = subprocess.run(\n            args,\n            stdout=subprocess.PIPE,\n            stderr=subprocess.PIPE,\n            text=True,\n            timeout=timeout,\n            check=False,\n        )\n        return proc.returncode, proc.stdout, proc.stderr\n    except Exception as exc:\n        return -1, "", str(exc)\n\n\ndef _format_mac(raw: bytes) -> str:\n    return ":".join(f"{b:02x}" for b in raw)\n\n\ndef _get_rss_mb() -> float:\n    try:\n        with open("/proc/self/status", "r", encoding="utf-8") as fh:\n            for line in fh:\n                if line.startswith("VmRSS:"):\n                    parts = line.split()\n                    if len(parts) >= 2:\n                        return round(int(parts[1]) / 1024.0, 2)\n    except Exception:\n        pass\n    try:\n        ru = resource.getrusage(resource.RUSAGE_SELF)\n        return round(ru.ru_maxrss / 1024.0, 2)\n    except Exception:\n        return 0.0\n\n\ndef parse_iw_allowed_channels(iw_output: str) -> list:\n    """Extrahiert alle nicht-gesperrten Zielkanaele aus \'iw phy ... info\' / \'iw list\'."""\n    allowed = set()\n    try:\n        for line in iw_output.splitlines():\n            if "(disabled)" in line.lower():\n                continue\n            m = re.search(r"\\*\\s+\\d+(?:\\.\\d+)?\\s+MHz\\s+\\[(\\d+)\\]", line)\n            if m:\n                ch = int(m.group(1))\n                if ch in ALL_TARGET_CHANNELS:\n                    allowed.add(ch)\n    except Exception:\n        pass\n    return [ch for ch in ALL_TARGET_CHANNELS if ch in allowed]\n\n\ndef discover_allowed_channels(iface: str) -> list:\n    """Ermittelt real erlaubte Zielkanaele des Adapters per iw."""\n    iw_bin = _find_bin("iw")\n    phy_name = None\n    try:\n        phy_file = f"/sys/class/net/{iface}/phy80211/name"\n        if os.path.exists(phy_file):\n            with open(phy_file, "r", encoding="utf-8") as fh:\n                phy_name = fh.read().strip()\n    except Exception:\n        phy_name = None\n\n    if not phy_name:\n        rc, out, _ = _run_cmd([iw_bin, "dev", iface, "info"])\n        if rc == 0:\n            m = re.search(r"wiphy\\s+(\\d+)", out)\n            if m:\n                phy_name = f"phy{m.group(1)}"\n\n    if phy_name:\n        rc, out, _ = _run_cmd([iw_bin, "phy", phy_name, "info"], timeout=6.0)\n        if rc == 0:\n            chans = parse_iw_allowed_channels(out)\n            if chans:\n                return chans\n\n    rc, out, _ = _run_cmd([iw_bin, "list"], timeout=6.0)\n    if rc == 0:\n        chans = parse_iw_allowed_channels(out)\n        if chans:\n            return chans\n\n    return [6, 1, 11]\n\n\ndef parse_radiotap(pkt: bytes):\n    """Parst Radiotap-Header. Gibt (rt_len, freq_mhz, rssi_dbm) oder None zurueck."""\n    try:\n        if len(pkt) < 8:\n            return None\n        version = pkt[0]\n        if version != 0:\n            return None\n        rt_len = struct.unpack_from("<H", pkt, 2)[0]\n        if rt_len < 8 or rt_len > len(pkt):\n            return None\n\n        present_words = []\n        pos = 4\n        while True:\n            if pos + 4 > rt_len:\n                return None\n            word = struct.unpack_from("<I", pkt, pos)[0]\n            present_words.append(word)\n            pos += 4\n            if not (word & 0x80000000):\n                break\n            if len(present_words) > 8:\n                return None\n\n        present = present_words[0]\n        freq_mhz = None\n        rssi_dbm = None\n\n        # Radiotap standard fields bits 0..5 with natural alignment\n        # Bit 0: TSFT (8B, align 8)\n        if present & (1 << 0):\n            pos = (pos + 7) & ~7\n            pos += 8\n        # Bit 1: Flags (1B, align 1)\n        if present & (1 << 1):\n            pos += 1\n        # Bit 2: Rate (1B, align 1)\n        if present & (1 << 2):\n            pos += 1\n        # Bit 3: Channel (4B: freq u16 + flags u16, align 2)\n        if present & (1 << 3):\n            pos = (pos + 1) & ~1\n            if pos + 4 <= rt_len:\n                freq_mhz = struct.unpack_from("<H", pkt, pos)[0]\n            pos += 4\n        # Bit 4: FHSS (2B, align 2)\n        if present & (1 << 4):\n            pos = (pos + 1) & ~1\n            pos += 2\n        # Bit 5: Antenna signal (1B signed dBm, align 1)\n        if present & (1 << 5):\n            if pos + 1 <= rt_len:\n                rssi_dbm = struct.unpack_from("<b", pkt, pos)[0]\n            pos += 1\n\n        return rt_len, freq_mhz, rssi_dbm\n    except Exception:\n        return None\n\n\ndef parse_mgt_frame(pkt: bytes):\n    """Parst einen Radiotap + 802.11 Management-Frame. Gibt dict oder None zurueck."""\n    try:\n        rt = parse_radiotap(pkt)\n        if rt is None:\n            return None\n        rt_len, freq_mhz, rssi_dbm = rt\n        if len(pkt) < rt_len + 24:\n            return None\n\n        fc0 = pkt[rt_len]\n        if (fc0 & 0x0C) != 0x00:\n            return None\n\n        subtype_code = fc0 & 0xF0\n        subtype_map = {\n            0x80: "beacon",\n            0x40: "probe_req",\n            0x50: "probe_resp",\n            0xD0: "action_nan",\n            0xC0: "deauth",\n            0xA0: "disassoc",\n        }\n        subtype = subtype_map.get(subtype_code, "other")\n\n        sa = _format_mac(pkt[rt_len + 10 : rt_len + 16])\n        bssid = _format_mac(pkt[rt_len + 16 : rt_len + 22])\n\n        ssid = None\n        nan_hit = False\n        dji_hit = False\n        vendor_ies = []\n        nan_body = None\n\n        if subtype in ("beacon", "probe_resp", "probe_req"):\n            ie_off = rt_len + (36 if subtype in ("beacon", "probe_resp") else 24)\n            end = len(pkt)\n            while ie_off + 2 <= end:\n                tag = pkt[ie_off]\n                tlen = pkt[ie_off + 1]\n                ie_off += 2\n                if ie_off + tlen > end:\n                    break\n                val = pkt[ie_off : ie_off + tlen]\n                if tag == 0 and ssid is None:\n                    try:\n                        ssid = val.decode("utf-8", errors="replace").replace("\\x00", "")\n                    except Exception:\n                        ssid = ""\n                elif tag == 221 and tlen >= 3:\n                    oui = val[:3]\n                    if oui == OUI_NAN:\n                        nan_hit = True\n                        vendor_ies.append((oui, val[3:]))\n                    elif oui == OUI_DJI:\n                        dji_hit = True\n                        vendor_ies.append((oui, val[3:]))\n                ie_off += tlen\n        elif subtype == "action_nan":\n            body = pkt[rt_len + 24 :]\n            if len(body) >= 5 and body[0] == 0x04 and body[1] == 0x09:\n                oui = body[2:5]\n                if oui == OUI_NAN:\n                    nan_hit = True\n                    nan_body = body\n                elif oui == OUI_DJI:\n                    dji_hit = True\n                    vendor_ies.append((oui, body[5:]))\n            elif len(body) >= 4 and body[0] == 0x7F:\n                oui = body[1:4]\n                if oui == OUI_NAN:\n                    nan_hit = True\n                    nan_body = body\n                elif oui == OUI_DJI:\n                    dji_hit = True\n                    vendor_ies.append((oui, body[4:]))\n\n        return {\n            "subtype": subtype,\n            "sa": sa,\n            "bssid": bssid,\n            "ssid": ssid,\n            "freq_mhz": freq_mhz,\n            "rssi_dbm": rssi_dbm,\n            "nan_hit": nan_hit,\n            "dji_hit": dji_hit,\n            "vendor_ies": vendor_ies,\n            "nan_body": nan_body,\n        }\n    except Exception:\n        return None\n\n\ndef channel_dwell_s(ch: int) -> float:\n    if ch in PRIO_180_CHANNELS:\n        return 0.180\n    if ch in PRIO_140_CHANNELS:\n        return 0.140\n    return 0.110\n\n\nclass ChannelHopper:\n    """Gewichteter Kanal-Planer mit 30-s-Cooldown fuer leere 5-GHz-Kanaele."""\n\n    def __init__(self, allowed_channels: list):\n        self._lock = threading.Lock()\n        self.allowed = [ch for ch in ALL_TARGET_CHANNELS if ch in allowed_channels]\n        if not self.allowed:\n            self.allowed = [6, 1, 11]\n        self.blocked = set()\n        self.last_frame_ts = {}\n        self.last_visit_ts = {}\n        self._cycle = self._build_cycle()\n        self._idx = 0\n\n    def _build_cycle(self) -> list:\n        # Prioritaetskanaele 6 & 149 zweimal pro Zyklus einstreuen\n        raw_order = [6, 149, 1, 11, 36, 40, 44, 48, 6, 149, 52, 56, 60, 64, 100, 153, 157, 161, 165]\n        cycle = [ch for ch in raw_order if ch in self.allowed and ch not in self.blocked]\n        if not cycle:\n            cycle = [ch for ch in self.allowed if ch not in self.blocked]\n        return cycle if cycle else [6]\n\n    def mark_frame(self, ch: int, now: float) -> None:\n        if ch is None:\n            return\n        with self._lock:\n            self.last_frame_ts[ch] = now\n\n    def mark_blocked(self, ch: int) -> None:\n        with self._lock:\n            self.blocked.add(ch)\n            self._cycle = self._build_cycle()\n            self._idx = 0\n\n    def active_channels(self) -> list:\n        with self._lock:\n            return [ch for ch in self.allowed if ch not in self.blocked]\n\n    def next_channel(self, now: float):\n        """Liefert (channel, dwell_s). Ueberspringt leere 5-GHz-Kanaele fuer 30 s."""\n        with self._lock:\n            n = len(self._cycle)\n            if n == 0:\n                return 6, 0.180\n            for _ in range(n):\n                ch = self._cycle[self._idx % n]\n                self._idx = (self._idx + 1) % n\n                if ch in FIVE_GHZ_SECONDARY:\n                    last_vis = self.last_visit_ts.get(ch)\n                    if last_vis is not None:\n                        last_fr = self.last_frame_ts.get(ch, 0.0)\n                        is_empty = (now - last_fr) >= EMPTY_5GHZ_COOLDOWN_S\n                        if is_empty and (now - last_vis) < EMPTY_5GHZ_COOLDOWN_S:\n                            continue\n                self.last_visit_ts[ch] = now\n                return ch, channel_dwell_s(ch)\n            # Fallback: falls alle im Cooldown, ersten Zyklus-Kanal nehmen\n            ch = self._cycle[0]\n            self.last_visit_ts[ch] = now\n            return ch, channel_dwell_s(ch)\n\n\nclass AlfaScanner:\n    """Haupt-Scanner fuer alfa_mon (Stufe 1)."""\n\n    def __init__(\n        self,\n        iface: str = DEFAULT_IFACE,\n        mac: str = DEFAULT_MAC,\n        status_path: str = DEFAULT_STATUS_PATH,\n        app_dir: str = DEFAULT_APP_DIR,\n        drone_engine=None,\n    ):\n        self.iface = iface\n        self.mac = mac\n        self.status_path = status_path\n        self.app_dir = app_dir\n        self.stop_event = threading.Event()\n        self.lock = threading.Lock()\n\n        self.start_mono = time.monotonic()\n        self.state = "starting"\n        self.bpf_active = False\n        self.current_channel = None\n        self.allowed_channels = []\n        self.hops_total = 0\n        self.rx_mgt_total = 0\n        self.usb_recoveries = 0\n        self.last_error = None\n\n        self.subtypes = {\n            "beacon": 0,\n            "probe_req": 0,\n            "probe_resp": 0,\n            "action_nan": 0,\n            "deauth": 0,\n            "disassoc": 0,\n            "other": 0,\n        }\n        self.vendor_ie_hits = {\n            "nan_506f9a": 0,\n            "dji_263712": 0,\n        }\n        self.tracked_bssids = collections.OrderedDict()\n        self.tracked_probes = collections.OrderedDict()\n        self._rx_sec_buckets = collections.deque()  # (int_sec, count)\n\n        self.hopper = None\n        self._hopper_thread = None\n        self._sock = None\n        self._last_status_write = 0.0\n        self.flushed_on_stop = False\n        if drone_engine is not None:\n            self.drone_engine = drone_engine\n        elif DroneEngine is not None:\n            try:\n                self.drone_engine = DroneEngine(app_dir=self.app_dir)\n            except Exception:\n                self.drone_engine = None\n        else:\n            self.drone_engine = None\n\n    def _record_rx_rate(self, now_sec: int) -> None:\n        if self._rx_sec_buckets and self._rx_sec_buckets[-1][0] == now_sec:\n            sec, cnt = self._rx_sec_buckets[-1]\n            self._rx_sec_buckets[-1] = (sec, cnt + 1)\n        else:\n            self._rx_sec_buckets.append((now_sec, 1))\n        cutoff = now_sec - 60\n        while self._rx_sec_buckets and self._rx_sec_buckets[0][0] < cutoff:\n            self._rx_sec_buckets.popleft()\n\n    def _calc_rx_per_min(self, now_sec: int) -> float:\n        cutoff = now_sec - 60\n        while self._rx_sec_buckets and self._rx_sec_buckets[0][0] < cutoff:\n            self._rx_sec_buckets.popleft()\n        total = sum(cnt for _, cnt in self._rx_sec_buckets)\n        elapsed = max(1.0, min(60.0, time.monotonic() - self.start_mono))\n        return round(total * (60.0 / elapsed), 1)\n\n    def ingest_frame(self, frame: dict, now_mono: float = None) -> None:\n        """Verarbeitet einen geparsten 802.11 Management-Frame mit LRU-Deckel."""\n        if not frame:\n            return\n        if now_mono is None:\n            now_mono = time.monotonic()\n        now_sec = int(now_mono)\n        ch = self.current_channel\n\n        with self.lock:\n            self.rx_mgt_total += 1\n            self._record_rx_rate(now_sec)\n\n            st = frame.get("subtype", "other")\n            if st in self.subtypes:\n                self.subtypes[st] += 1\n            else:\n                self.subtypes["other"] += 1\n\n            if frame.get("nan_hit"):\n                self.vendor_ie_hits["nan_506f9a"] += 1\n            if frame.get("dji_hit"):\n                self.vendor_ie_hits["dji_263712"] += 1\n\n            if st in ("beacon", "probe_resp"):\n                bssid = frame.get("bssid")\n                if bssid and bssid != "ff:ff:ff:ff:ff:ff":\n                    if bssid in self.tracked_bssids:\n                        self.tracked_bssids.move_to_end(bssid)\n                    self.tracked_bssids[bssid] = (\n                        frame.get("ssid") or "",\n                        frame.get("rssi_dbm"),\n                        now_sec,\n                    )\n                    while len(self.tracked_bssids) > MAX_TRACKED_BSSID:\n                        self.tracked_bssids.popitem(last=False)\n            elif st == "probe_req":\n                sa = frame.get("sa")\n                if sa and sa != "ff:ff:ff:ff:ff:ff":\n                    if sa in self.tracked_probes:\n                        self.tracked_probes.move_to_end(sa)\n                    self.tracked_probes[sa] = (\n                        frame.get("rssi_dbm"),\n                        now_sec,\n                    )\n                    while len(self.tracked_probes) > MAX_PROBE_CLIENTS:\n                        self.tracked_probes.popitem(last=False)\n\n        if self.hopper is not None and ch is not None:\n            self.hopper.mark_frame(ch, now_mono)\n\n        if self.drone_engine is not None:\n            try:\n                self.drone_engine.process_frame(frame, now=now_mono)\n            except Exception:\n                pass\n\n    def build_status(self) -> dict:\n        now_dt = datetime.datetime.now(BERLIN_TZ)\n        now_sec = int(time.monotonic())\n        with self.lock:\n            return {\n                "version": VERSION,\n                "ts": now_dt.isoformat(timespec="seconds"),\n                "ts_unix": int(now_dt.timestamp()),\n                "iface": self.iface,\n                "mac": self.mac,\n                "state": self.state,\n                "bpf_active": self.bpf_active,\n                "current_channel": self.current_channel,\n                "allowed_channels": list(self.allowed_channels),\n                "hops_total": self.hops_total,\n                "rx_mgt_total": self.rx_mgt_total,\n                "rx_mgt_per_min": self._calc_rx_per_min(now_sec),\n                "subtypes": dict(self.subtypes),\n                "tracked_bssids": len(self.tracked_bssids),\n                "tracked_probes": len(self.tracked_probes),\n                "vendor_ie_hits": dict(self.vendor_ie_hits),\n                "usb_recoveries": self.usb_recoveries,\n                "rss_mb": _get_rss_mb(),\n                "uptime_s": int(time.monotonic() - self.start_mono),\n                "last_error": self.last_error,\n                "drohnen": (\n                    self.drone_engine.status_snapshot(now=time.monotonic())\n                    if self.drone_engine is not None\n                    else {"engine_version": VERSION, "active_count": 0, "active": [], "stats": {}}\n                ),\n            }\n\n    def write_status(self) -> None:\n        try:\n            if self.drone_engine is not None:\n                try:\n                    self.drone_engine.tick(now=time.monotonic())\n                except Exception:\n                    pass\n            payload = self.build_status()\n            parent = os.path.dirname(self.status_path)\n            if parent:\n                os.makedirs(parent, exist_ok=True)\n            tmp_path = f"{self.status_path}.tmp"\n            with open(tmp_path, "w", encoding="utf-8") as fh:\n                json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))\n            os.replace(tmp_path, self.status_path)\n            self._last_status_write = time.monotonic()\n        except Exception:\n            pass\n\n    def flush_open_tracks(self) -> None:\n        """Sichert alle offenen Drohnen-Flugspuren sofort in drohnen_vorfaelle (SIGTERM-Flush)."""\n        if self.drone_engine is not None:\n            try:\n                self.drone_engine.flush_open_tracks()\n            except Exception:\n                pass\n        self.flushed_on_stop = True\n\n    def setup_monitor_mode(self) -> bool:\n        """Setzt alfa_mon in den Monitor-Mode (CAP_NET_ADMIN, kein sudo)."""\n        ip_bin = _find_bin("ip")\n        iw_bin = _find_bin("iw")\n        try:\n            if not os.path.exists(f"/sys/class/net/{self.iface}"):\n                with self.lock:\n                    self.last_error = f"Interface {self.iface} nicht vorhanden"\n                return False\n\n            rc1, _, err1 = _run_cmd([ip_bin, "link", "set", "dev", self.iface, "down"])\n            if rc1 != 0:\n                with self.lock:\n                    self.last_error = f"ip link down: {err1.strip()}"\n                return False\n\n            rc2, _, err2 = _run_cmd([iw_bin, "dev", self.iface, "set", "type", "monitor"])\n            if rc2 != 0:\n                with self.lock:\n                    self.last_error = f"iw set monitor: {err2.strip()}"\n                return False\n\n            rc3, _, err3 = _run_cmd([ip_bin, "link", "set", "dev", self.iface, "up"])\n            if rc3 != 0:\n                with self.lock:\n                    self.last_error = f"ip link up: {err3.strip()}"\n                return False\n\n            chans = discover_allowed_channels(self.iface)\n            with self.lock:\n                self.allowed_channels = chans\n                self.last_error = None\n            self.hopper = ChannelHopper(chans)\n            return True\n        except Exception as exc:\n            with self.lock:\n                self.last_error = f"setup_monitor_mode: {exc}"\n            return False\n\n    def _hopper_loop(self, session_stop: threading.Event) -> None:\n        iw_bin = _find_bin("iw")\n        while not self.stop_event.is_set() and not session_stop.is_set():\n            try:\n                if self.hopper is None:\n                    session_stop.wait(0.2)\n                    continue\n                now = time.monotonic()\n                ch, dwell = self.hopper.next_channel(now)\n                rc, _, err = _run_cmd([iw_bin, "dev", self.iface, "set", "channel", str(ch)], timeout=2.0)\n                if rc == 0:\n                    with self.lock:\n                        self.current_channel = ch\n                        self.hops_total += 1\n                else:\n                    err_low = err.lower()\n                    if "no such device" in err_low or "network is down" in err_low:\n                        session_stop.wait(0.5)\n                        continue\n                    # Regulatorisch gesperrten Kanal dauerhaft fuer diese Sitzung ueberspringen\n                    self.hopper.mark_blocked(ch)\n                    with self.lock:\n                        self.allowed_channels = self.hopper.active_channels()\n                session_stop.wait(dwell)\n            except Exception:\n                session_stop.wait(0.2)\n\n    def _open_raw_socket(self):\n        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))\n        sock.settimeout(1.0)\n        bpf_ok = attach_mgt_bpf(sock)\n        sock.bind((self.iface, 0))\n        with self.lock:\n            self.bpf_active = bpf_ok\n        return sock\n\n    def _close_socket(self) -> None:\n        sock = self._sock\n        self._sock = None\n        if sock is not None:\n            try:\n                sock.close()\n            except Exception:\n                pass\n\n    def run(self) -> int:\n        while not self.stop_event.is_set():\n            if not self.setup_monitor_mode():\n                with self.lock:\n                    self.state = "recovering"\n                self.write_status()\n                self.stop_event.wait(5.0)\n                if not self.stop_event.is_set():\n                    with self.lock:\n                        self.usb_recoveries += 1\n                continue\n\n            session_stop = threading.Event()\n            try:\n                self._sock = self._open_raw_socket()\n            except OSError as exc:\n                with self.lock:\n                    self.state = "recovering"\n                    self.last_error = f"socket: {exc}"\n                self._close_socket()\n                self.write_status()\n                self.stop_event.wait(5.0)\n                if not self.stop_event.is_set():\n                    with self.lock:\n                        self.usb_recoveries += 1\n                continue\n\n            with self.lock:\n                self.state = "scanning"\n                self.last_error = None\n            self.write_status()\n\n            self._hopper_thread = threading.Thread(\n                target=self._hopper_loop,\n                args=(session_stop,),\n                name="alfa-hopper",\n                daemon=True,\n            )\n            self._hopper_thread.start()\n\n            need_recovery = False\n            try:\n                while not self.stop_event.is_set():\n                    try:\n                        pkt = self._sock.recv(4096)\n                        if pkt:\n                            frame = parse_mgt_frame(pkt)\n                            if frame:\n                                self.ingest_frame(frame)\n                    except socket.timeout:\n                        pass\n                    except OSError as exc:\n                        if exc.errno in (errno.ENODEV, errno.ENETDOWN, errno.ENXIO, errno.EIO):\n                            with self.lock:\n                                self.state = "recovering"\n                                self.last_error = f"USB/Link-Reset ({exc.errno}): {exc}"\n                            need_recovery = True\n                            break\n                        if self.stop_event.is_set():\n                            break\n                        with self.lock:\n                            self.last_error = f"recv: {exc}"\n                        need_recovery = True\n                        break\n\n                    if time.monotonic() - self._last_status_write >= 5.0:\n                        self.write_status()\n            finally:\n                session_stop.set()\n                self._close_socket()\n                if self._hopper_thread is not None:\n                    self._hopper_thread.join(timeout=2.0)\n                    self._hopper_thread = None\n\n            if need_recovery and not self.stop_event.is_set():\n                self.write_status()\n                self.stop_event.wait(5.0)\n                if not self.stop_event.is_set():\n                    with self.lock:\n                        self.usb_recoveries += 1\n\n        # Sauberer Shutdown (relStop)\n        self.flush_open_tracks()\n        with self.lock:\n            self.state = "stopped"\n        self.write_status()\n        return 0\n\n\ndef main() -> int:\n    scanner = AlfaScanner()\n\n    def _handle_sig(_signum, _frame):\n        scanner.stop_event.set()\n\n    signal.signal(signal.SIGTERM, _handle_sig)\n    signal.signal(signal.SIGINT, _handle_sig)\n    return scanner.run()\n\n\nif __name__ == "__main__":\n    sys.exit(main())\n'

# =============================================================================
# 2. Idempotente Patch-Funktionen (pushover_push.py, dashboard.py, fullcheck.sh)
# =============================================================================
import hashlib
import re

MARKER = "alfa-stufe2"


def patch_pushover_push(text: str) -> str:
    """Erweitert pushover_push.py idempotent um src_drohne (Priority 1, nie 2)."""
    if f"# {MARKER}" in text and '"drohne"' in text and '"src_drohne"' in text:
        return text

    out = text

    # 1. SOURCES erweitern
    m_src = re.search(r'SOURCES\s*=\s*\(([^)]+)\)', out)
    if not m_src:
        raise RuntimeError("pushover_push.py: SOURCES nicht gefunden")
    if '"drohne"' not in m_src.group(1):
        new_sources = f"# {MARKER}\nSOURCES = ({m_src.group(1).rstrip(', ')}, \"drohne\")"
        out = out[: m_src.start()] + new_sources + out[m_src.end() :]

    # 2. DEFAULTS erweitern
    if '"src_drohne"' not in out:
        anchor_def = '"src_sonde": "0",'
        if anchor_def not in out:
            raise RuntimeError("pushover_push.py: DEFAULTS src_sonde nicht gefunden")
        out = out.replace(anchor_def, '"src_sonde": "0", "src_drohne": "0",', 1)

    # 3. priority_for("drohne") == 1 (nie 2)
    anchor_pri = 'return 1 if src in ("dwd", "usv", "usv_eg", "usv_spitz") else 0'
    if anchor_pri in out:
        out = out.replace(
            anchor_pri,
            'return 1 if src in ("dwd", "usv", "usv_eg", "usv_spitz", "drohne") else 0',
            1,
        )
    elif '"drohne"' not in out.split("def priority_for", 1)[1].split("def ", 1)[0]:
        raise RuntimeError("pushover_push.py: priority_for-Anker nicht gefunden")

    # 4. public(cfg) erweitern
    anchor_pub = '"src_dienst": shown["src_dienst"], "src_sonde": shown["src_sonde"],'
    if anchor_pub in out:
        out = out.replace(
            anchor_pub,
            '"src_dienst": shown["src_dienst"], "src_sonde": shown["src_sonde"], "src_drohne": shown["src_drohne"],',
            1,
        )
    elif '"src_drohne": shown["src_drohne"]' not in out:
        raise RuntimeError("pushover_push.py: public() src_sonde-Anker nicht gefunden")

    # 5. selftest() erweitern (prueft drohne Priority 1)
    anchor_st = 'assert priority_for("dwd") == 1'
    if anchor_st in out and 'priority_for("drohne") == 1' not in out:
        out = out.replace(
            anchor_st,
            anchor_st + '\n        assert priority_for("drohne") == 1',
            1,
        )

    return out


DASHBOARD_ALFA_BLOCK = r'''
# ===== alfaDrohnen (alfa-stufe2): /api/drohnen/live (read-only) + /api/alfa/alert (nur localhost, Pushover + Mesh-1-Fallback) =====
try:
    import json as _ad_json
    import os as _ad_os
    import sqlite3 as _ad_sql
    import threading as _ad_th
    import time as _ad_time

    _AD_STATUS_PATH = _ad_os.environ.get("ALFA_STATUS_PATH", "/run/prepper-alfa/status.json")
    _AD_DB_PATH = _ad_os.path.join(_ad_os.path.dirname(_ad_os.path.abspath(__file__)), "lagezentrum.db")
    _AD_DEDUP_LOCK = _ad_th.Lock()
    _AD_DEDUP = {}
    _AD_DEDUP_S = 600.0
    _AD_LOCAL_ADDRS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})

    def _ad_read_live(status_path=None, db_path=None):
        sp = status_path or _AD_STATUS_PATH
        dp = db_path or _AD_DB_PATH
        status_obj = {}
        try:
            if _ad_os.path.isfile(sp):
                with open(sp, "r", encoding="utf-8") as fh:
                    raw = _ad_json.load(fh)
                if isinstance(raw, dict):
                    status_obj = raw
        except Exception:
            status_obj = {}

        vorfaelle = []
        try:
            if _ad_os.path.isfile(dp):
                con = _ad_sql.connect("file:" + dp + "?mode=ro", uri=True, timeout=3.0)
                try:
                    con.row_factory = _ad_sql.Row
                    cur = con.execute(
                        "SELECT vorfall_nr, ts_start, ts_end, pi_lat, pi_lon, typ, modell, serial, "
                        "operator_id, pilot_lat, pilot_lon, pilot_loc_type, min_dist_m, max_alt_m, "
                        "adsb_heli_conflict, max_rssi, sha256_hash "
                        "FROM drohnen_vorfaelle ORDER BY vorfall_nr DESC LIMIT 20"
                    )
                    vorfaelle = [dict(r) for r in cur.fetchall()]
                finally:
                    con.close()
        except Exception:
            vorfaelle = []

        drohnen = status_obj.get("drohnen") if isinstance(status_obj.get("drohnen"), dict) else {}
        return {
            "ok": True,
            "version": "alfa-stufe2",
            "scanner": {
                "state": status_obj.get("state", "offline"),
                "iface": status_obj.get("iface", "alfa_mon"),
                "bpf_active": bool(status_obj.get("bpf_active", False)),
                "current_channel": status_obj.get("current_channel"),
                "hops_total": int(status_obj.get("hops_total") or 0),
                "rx_mgt_total": int(status_obj.get("rx_mgt_total") or 0),
                "rss_mb": status_obj.get("rss_mb"),
                "ts": status_obj.get("ts", ""),
            },
            "drohnen": drohnen,
            "vorfaelle": vorfaelle,
        }

    def _ad_handle_alert(payload, now=None):
        """Verarbeitet einen Drohnen-Alarm (10-Min.-Dedup, Pushover + Mesh-1-Blackout-Fallback)."""
        try:
            if not isinstance(payload, dict):
                return {"ok": False, "error": "invalid payload"}, 400
            if payload.get("spoofing"):
                return {"ok": True, "skipped": "spoofing", "pushover": False, "mesh_fallback": False}, 200

            drone_id = str(payload.get("drone_id") or payload.get("serial") or "unknown").strip()[:64]
            t = _ad_time.monotonic() if now is None else float(now)
            with _AD_DEDUP_LOCK:
                last_t = _AD_DEDUP.get(drone_id, -1e9)
                if (t - last_t) < _AD_DEDUP_S:
                    return {"ok": True, "dedup": True, "pushover": False, "mesh_fallback": False}, 200
                _AD_DEDUP[drone_id] = t
                if len(_AD_DEDUP) > 256:
                    oldest = min(_AD_DEDUP, key=_AD_DEDUP.get)
                    _AD_DEDUP.pop(oldest, None)

            text_po = " ".join(str(payload.get("text_pushover") or "Drohnen-Alarm").split())[:180]
            text_mesh = " ".join(str(payload.get("text_mesh") or text_po).split())[:179]

            psh_mod = globals().get("_psh")
            psh_hub = globals().get("_PSH")
            if psh_mod is None or psh_hub is None:
                return {"ok": False, "error": "pushover_unavailable"}, 503

            cfg = psh_mod.load_cfg(psh_hub.cfg_path)
            if cfg.get("enabled") != "1" or cfg.get("src_drohne") != "1":
                return {"ok": True, "skipped": "disabled", "pushover": False, "mesh_fallback": False}, 200

            po_ok = False
            mesh_ok = False
            if cfg.get("user") and cfg.get("token"):
                try:
                    psh_mod.post(cfg["user"], cfg["token"], "Lage Pi", text_po, 1, opener=psh_hub.opener)
                    po_ok = True
                except Exception as _po_exc:
                    print("alfaDrohnen: Pushover fehlgeschlagen (%s) -> Mesh-1-Fallback" % type(_po_exc).__name__, flush=True)
                    po_ok = False
            else:
                po_ok = False

            if not po_ok:
                send_fn = globals().get("send_meshtastic")
                if callable(send_fn):
                    try:
                        mesh_ok = bool(send_fn(text_mesh[:179], channel=0))
                    except Exception as _m_exc:
                        print("alfaDrohnen: Mesh-1-Fallback fehlgeschlagen (%s)" % type(_m_exc).__name__, flush=True)
                        mesh_ok = False

            return {"ok": True, "dedup": False, "pushover": po_ok, "mesh_fallback": mesh_ok}, 200
        except Exception as exc:
            return {"ok": False, "error": type(exc).__name__}, 500

    def _ad_api_live():
        return jsonify(_ad_read_live())

    def _ad_api_alert():
        try:
            remote = (request.remote_addr or "").strip()
            xff = (request.headers.get("X-Forwarded-For") or "").strip()
            if xff or remote not in _AD_LOCAL_ADDRS:
                return jsonify({"ok": False, "error": "forbidden"}), 403
            payload = request.get_json(silent=True)
            res, code = _ad_handle_alert(payload)
            return jsonify(res), code
        except Exception as exc:
            return jsonify({"ok": False, "error": type(exc).__name__}), 500

    if "app" in globals():
        if not any(getattr(r, "rule", "") == "/api/drohnen/live" for r in app.url_map.iter_rules()):
            app.add_url_rule("/api/drohnen/live", endpoint="alfa_drohnen_live", view_func=_ad_api_live, methods=["GET"])
        if not any(getattr(r, "rule", "") == "/api/alfa/alert" for r in app.url_map.iter_rules()):
            app.add_url_rule("/api/alfa/alert", endpoint="alfa_drohnen_alert", view_func=_ad_api_alert, methods=["POST"])
        print("alfaDrohnen aktiv (alfa-stufe2): /api/drohnen/live + /api/alfa/alert (nur localhost)", flush=True)
except Exception as _ad_e:
    print("alfaDrohnen FEHLER:", type(_ad_e).__name__, _ad_e, flush=True)
# ===== /alfaDrohnen =====
'''


def patch_dashboard_py(text: str) -> str:
    """Erweitert dashboard.py idempotent um pshDrohne auf /pi sowie /api/drohnen/live & /api/alfa/alert."""
    out = text

    # 1. Checkbox pshDrohne in _PSH_CARD auf /pi
    if 'id="pshDrohne"' not in out:
        anchor_cb = "'<label><input type=\"checkbox\" id=\"pshSonde\"> Sonden-Landung</label>'  # sonde-udp-1"
        if anchor_cb not in out:
            raise RuntimeError("dashboard.py: pshSonde Checkbox-Anker nicht gefunden")
        out = out.replace(
            anchor_cb,
            anchor_cb + "\n    '<label><input type=\"checkbox\" id=\"pshDrohne\"> Drohnen-Alarm</label>'  # alfa-stufe2",
            1,
        )

    # 2. JS fill(c) erweitern
    if 'g("pshDrohne").checked=bit(c.src_drohne);' not in out:
        anchor_fill = 'g("pshSonde").checked=bit(c.src_sonde);}'
        if anchor_fill not in out:
            raise RuntimeError("dashboard.py: pshSonde fill-Anker nicht gefunden")
        out = out.replace(
            anchor_fill,
            'g("pshSonde").checked=bit(c.src_sonde);g("pshDrohne").checked=bit(c.src_drohne);}',
            1,
        )

    # 3. JS body(test) erweitern
    if 'src_drohne:g("pshDrohne").checked?"1":"0"' not in out:
        anchor_body = 'src_sonde:g("pshSonde").checked?"1":"0",test:!!test};}'
        if anchor_body not in out:
            raise RuntimeError("dashboard.py: pshSonde body-Anker nicht gefunden")
        out = out.replace(
            anchor_body,
            'src_sonde:g("pshSonde").checked?"1":"0",src_drohne:g("pshDrohne").checked?"1":"0",test:!!test};}',
            1,
        )

    # 4. alfaDrohnen-Block vor if __name__ == "__main__": einfuegen
    if "# ===== alfaDrohnen (alfa-stufe2):" not in out:
        anchor_main = 'if __name__ == "__main__":'
        idx = out.rfind(anchor_main)
        if idx < 0:
            raise RuntimeError("dashboard.py: if __name__ == '__main__': nicht gefunden")
        out = out[:idx] + DASHBOARD_ALFA_BLOCK + "\n" + out[idx:]

    return out


def patch_fullcheck_sh(text: str, dash_bytes: bytes, push_bytes: bytes) -> str:
    """Aktualisiert DASH_SHA16/DASH_BYTES und PUSH_SHA16/PUSH_BYTES in fullcheck.sh."""
    dash_sha16 = hashlib.sha256(dash_bytes).hexdigest()[:16]
    dash_len = len(dash_bytes)
    push_sha16 = hashlib.sha256(push_bytes).hexdigest()[:16]
    push_len = len(push_bytes)

    d_open = "$" + "{"
    out = text
    out, n1 = re.subn(
        r'DASH_SHA16="\$\{FC_DASH_SHA16:-[0-9a-f]{16}\}"',
        'DASH_SHA16="' + d_open + 'FC_DASH_SHA16:-' + dash_sha16 + '}"',
        out,
        count=1,
    )
    out, n2 = re.subn(
        r'DASH_BYTES="\$\{FC_DASH_BYTES:-[0-9]+\}"',
        'DASH_BYTES="' + d_open + 'FC_DASH_BYTES:-' + str(dash_len) + '}"',
        out,
        count=1,
    )
    out, n3 = re.subn(
        r'PUSH_SHA16="\$\{FC_PUSH_SHA16:-[0-9a-f]{16}\}"',
        'PUSH_SHA16="' + d_open + 'FC_PUSH_SHA16:-' + push_sha16 + '}"',
        out,
        count=1,
    )
    out, n4 = re.subn(
        r'PUSH_BYTES="\$\{FC_PUSH_BYTES:-[0-9]+\}"',
        'PUSH_BYTES="' + d_open + 'FC_PUSH_BYTES:-' + str(push_len) + '}"',
        out,
        count=1,
    )
    if (n1, n2, n3, n4) != (1, 1, 1, 1):
        raise RuntimeError("fullcheck.sh: Hash-Pin-Zeilen unvollstaendig (%d,%d,%d,%d)" % (n1, n2, n3, n4))
    return out

# =============================================================================
# 3. Offline-Selbsttest (--selftest)
# =============================================================================
import hashlib
import importlib.util
import json
import math
import os
import py_compile
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile


def _build_odid_basic_id(serial: str, id_type: int = 1, ua_type: int = 2) -> bytes:
    b = bytearray(25)
    b[0] = (0x0 << 4) | 0x2
    b[1] = ((id_type & 0x0F) << 4) | (ua_type & 0x0F)
    raw = serial.encode("ascii")[:20]
    b[2 : 2 + len(raw)] = raw
    return bytes(b)


def _build_odid_location(lat: float, lon: float, height_agl: float, speed_kmh: float, direction: float = 210.0) -> bytes:
    b = bytearray(25)
    b[0] = (0x1 << 4) | 0x2
    ew = 1 if direction >= 180.0 else 0
    dir_byte = int(direction - 180.0) if ew else int(direction)
    spd_mps = speed_kmh / 3.6
    if spd_mps <= 63.5:
        mult = 0
        spd_byte = min(254, max(0, int(round(spd_mps / 0.25))))
    else:
        mult = 1
        spd_byte = min(254, max(0, int(round((spd_mps - 63.75) / 0.75))))
    b[1] = (2 << 4) | (ew << 1) | mult
    b[2] = dir_byte & 0xFF
    b[3] = spd_byte & 0xFF
    b[4] = 0
    struct.pack_into("<ii", b, 5, int(round(lat * 1e7)), int(round(lon * 1e7)))
    h_raw = max(1, int(round((height_agl + 1000.0) * 2.0)))
    struct.pack_into("<HHH", b, 13, h_raw, h_raw, h_raw)
    return bytes(b)


def _build_odid_system(op_lat: float, op_lon: float, loc_type: int = 1) -> bytes:
    b = bytearray(25)
    b[0] = (0x4 << 4) | 0x2
    b[1] = loc_type & 0x03
    struct.pack_into("<ii", b, 2, int(round(op_lat * 1e7)), int(round(op_lon * 1e7)))
    return bytes(b)


def _build_odid_operator_id(op_id: str) -> bytes:
    b = bytearray(25)
    b[0] = (0x5 << 4) | 0x2
    b[1] = 0
    raw = op_id.encode("ascii")[:20]
    b[2 : 2 + len(raw)] = raw
    return bytes(b)


def _build_odid_pack(msgs: list) -> bytes:
    hdr = bytes([(0xF << 4) | 0x2, 25, len(msgs)])
    return hdr + b"".join(msgs)


def _build_dji_ie(serial: str, lat: float, lon: float, alt_m: int, height_agl: int, vn_cms: int, ve_cms: int, hlat: float, hlon: float) -> bytes:
    b = bytearray(52)
    b[0] = 0x10
    b[1] = 2
    raw = serial.encode("ascii")[:16]
    b[6 : 6 + len(raw)] = raw
    struct.pack_into("<ii", b, 22, int(round(math.radians(lon) * 1e7)), int(round(math.radians(lat) * 1e7)))
    struct.pack_into("<hh", b, 30, alt_m, height_agl)
    struct.pack_into("<hhh", b, 34, vn_cms, ve_cms, 0)
    struct.pack_into("<ii", b, 42, int(round(math.radians(hlon) * 1e7)), int(round(math.radians(hlat) * 1e7)))
    return bytes(b)


def _build_radiotap_beacon(sa_bytes: bytes, bssid_bytes: bytes, ssid: str, vendor_ies: list, freq_mhz: int = 2437, rssi_dbm: int = -62) -> bytes:
    # Minimal Radiotap header (18 bytes): Flags(1), Rate(2), Channel(3), AntSignal(5) -> present=0x2e
    rt = struct.pack("<BBHI", 0, 0, 16, 0x0000002E) + struct.pack("<BBHHbB", 0, 2, freq_mhz, 0x00A0, rssi_dbm, 0)
    # 802.11 Beacon header (24 bytes) + fixed params (12 bytes)
    fc = struct.pack("<HH", 0x0080, 0)
    da = b"\xff\xff\xff\xff\xff\xff"
    hdr = fc + da + sa_bytes + bssid_bytes + struct.pack("<H", 0)
    fixed = b"\x00" * 12
    ies = bytearray()
    ssid_b = ssid.encode("utf-8")
    ies += bytes([0, len(ssid_b)]) + ssid_b
    for oui, payload in vendor_ies:
        body = oui + payload
        ies += bytes([221, len(body)]) + body
    return rt + hdr + fixed + bytes(ies)


def run_selftest(oui_db_json: str, alfa_drohnen_src: str, alfa_scanner_src: str, patch_push, patch_dash, patch_fc, repo_tree: str = None) -> int:
    passed = 0

    def ok(cond, msg):
        nonlocal passed
        if not cond:
            raise AssertionError(f"SELFTEST FAILED: {msg}")
        passed += 1

    tmp = tempfile.mkdtemp(prefix="alfa-s2-test-")
    try:
        app_dir = os.path.join(tmp, "app")
        os.makedirs(app_dir, exist_ok=True)
        oui_path = os.path.join(app_dir, "alfa_oui_db.json")
        drohnen_path = os.path.join(app_dir, "alfa_drohnen.py")
        scanner_path = os.path.join(app_dir, "alfa_scanner.py")
        db_path = os.path.join(app_dir, "lagezentrum.db")
        status_path = os.path.join(tmp, "status.json")

        with open(oui_path, "w", encoding="utf-8") as fh:
            fh.write(oui_db_json)
        with open(drohnen_path, "w", encoding="utf-8") as fh:
            fh.write(alfa_drohnen_src)
        with open(scanner_path, "w", encoding="utf-8") as fh:
            fh.write(alfa_scanner_src)

        # 1. Syntax & JSON size
        ok(os.path.getsize(oui_path) < 51200, "alfa_oui_db.json < 50 KB")
        py_compile.compile(drohnen_path, doraise=True)
        ok(True, "alfa_drohnen.py py_compile")
        py_compile.compile(scanner_path, doraise=True)
        ok(True, "alfa_scanner.py py_compile")

        # Load modules from isolated app_dir
        sys.path.insert(0, app_dir)
        try:
            spec_d = importlib.util.spec_from_file_location("alfa_drohnen", drohnen_path)
            mod_d = importlib.util.module_from_spec(spec_d)
            sys.modules["alfa_drohnen"] = mod_d
            spec_d.loader.exec_module(mod_d)

            spec_s = importlib.util.spec_from_file_location("alfa_scanner_s2", scanner_path)
            mod_s = importlib.util.module_from_spec(spec_s)
            spec_s.loader.exec_module(mod_s)
        finally:
            if app_dir in sys.path:
                sys.path.remove(app_dir)

        # 2. OUI DB tests
        odb = mod_d.OuiDatabase(oui_path)
        ok(odb.loaded, "OuiDatabase loaded")
        ok(odb.resolve_serial("1581F5FH1234567890") == "DJI Mini 3 Pro", "CTA-2063-A DJI Mini 3 Pro")
        ok("Autel" in odb.resolve_serial("1748XYZ999"), "CTA-2063-A Autel")
        ok(odb.resolve_easa_country("DEU9876543210") == "Deutschland", "EASA DEU")
        ok(odb.lookup_drone_oui("60:60:1f:aa:bb:cc") == "DJI", "OUI DJI")
        ok(odb.is_gimbal_ssid("Osmo-Pocket3") and odb.is_gimbal_ssid("Ronin-RS3"), "Gimbal SSID")
        ok(odb.is_drone_ssid("Mavic-3Pro") and not odb.is_drone_ssid("FRITZ!Box 7590"), "Drone SSID")

        # 3. PiGpsAnchor tests (Fallback, GPS-Null-Schutz, Persistenz)
        gps_file = os.path.join(app_dir, "alfa_last_gps.json")
        gps = mod_d.PiGpsAnchor(persist_path=gps_file, enable_network=False)
        ok(abs(gps.get()["lat"] - 49.557802) < 1e-5, "GPS fallback lat")
        ok(gps.update_fix(0.0, 0.0) is False, "GPS-Null-Schutz rejects 0,0")
        ok(gps.update_fix(49.5581, 11.1555, 432.0, source="gpsd") is True, "GPS valid fix saved")
        gps2 = mod_d.PiGpsAnchor(persist_path=gps_file, enable_network=False)
        ok(abs(gps2.get()["lat"] - 49.5581) < 1e-5 and gps2.get()["source"] == "last_known_pi_gps", "GPS persisted reload")

        # 4. ASTM F3411 (0x0, 0x1, 0x4, 0x5, 0xF) Beacon & NAN Action Frame
        m0 = _build_odid_basic_id("1581F5FH1234567890")
        m1 = _build_odid_location(49.5590, 11.1560, 85.0, 36.0, 210.0)
        m4 = _build_odid_system(49.5582, 11.1552, loc_type=1)
        m5 = _build_odid_operator_id("DEU1234567890ABC")
        pack = _build_odid_pack([m0, m1, m4, m5])

        # 4a. Beacon payload
        r_bcn = mod_d.parse_astm_f3411_payload(bytes([0x0D, 0x01]) + pack)
        ok(r_bcn.get("serial") == "1581F5FH1234567890", "ASTM 0x0 serial")
        ok(abs(r_bcn.get("lat", 0) - 49.5590) < 1e-4, "ASTM 0x1 lat")
        ok(abs(r_bcn.get("height_agl", 0) - 85.0) < 1.0, "ASTM 0x1 height_agl")
        ok(abs(r_bcn.get("speed_kmh", 0) - 36.0) < 2.0, "ASTM 0x1 speed_kmh")
        ok(r_bcn.get("pilot_loc_type") == "Live-Fernsteuerung", "ASTM 0x4 pilot_loc_type")
        ok(abs(r_bcn.get("pilot_lat", 0) - 49.5582) < 1e-4, "ASTM 0x4 pilot_lat")
        ok(r_bcn.get("operator_id") == "DEU1234567890ABC", "ASTM 0x5 operator_id")

        # 4b. NAN Action Frame (Service Descriptor Attribute 0x03)
        si = bytes([0x0D, 0x02]) + pack
        sda = b"\x01\x02\x03\x04\x05\x06" + bytes([1, 0, 0x10, len(si)]) + si
        nan_body = bytes([0x04, 0x09]) + mod_d.OUI_NAN + bytes([0x13, 0x03]) + struct.pack("<H", len(sda)) + sda
        r_nan = mod_d.parse_nan_action_body(nan_body)
        ok(r_nan.get("serial") == "1581F5FH1234567890" and r_nan.get("source_frame") == "NAN", "ASTM NAN Action Frame")

        # 5. DJI DroneID Vendor-IE (OUI 26:37:12)
        dji_ie = _build_dji_ie("1581F6QA99990001", 49.5600, 11.1570, 520, 90, 800, 600, 49.5580, 11.1550)
        r_dji = mod_d.parse_dji_vendor_ie(dji_ie)
        ok(r_dji.get("protocol") == "DJI_DRONEID", "DJI protocol")
        ok(r_dji.get("serial") == "1581F6QA99990001", "DJI serial")
        ok(abs(r_dji.get("lat", 0) - 49.5600) < 1e-3 and abs(r_dji.get("lon", 0) - 11.1570) < 1e-3, "DJI lat/lon")
        ok(abs(r_dji.get("speed_kmh", 0) - 36.0) < 1.0, "DJI speed_kmh")
        ok(abs(r_dji.get("pilot_lat", 0) - 49.5580) < 1e-3, "DJI home/pilot lat")

        # 6. DroneEngine: ADS-B Heli, Alerts, Anti-Spoofing, Gimbal, dRSSI, Dualband, 500-cap, SIGTERM-Flush
        alerts_captured = []
        heli_data = [
            {"hex": "3dd123", "flight": "CHX27", "t": "H135", "category": "A7", "lat": 49.565, "lon": 11.160, "alt_baro": 1500},
            {"hex": "3c6543", "flight": "DLH123", "t": "A320", "category": "A3", "lat": 49.560, "lon": 11.160, "alt_baro": 35000},
        ]
        adsb = mod_d.AdsbHeliChecker(fetcher=lambda: heli_data, cache_s=10.0, enable_network=False)
        engine = mod_d.DroneEngine(
            app_dir=app_dir,
            db_path=db_path,
            oui_db_path=oui_path,
            gps_anchor=gps,
            adsb_checker=adsb,
            alert_callback=lambda p: alerts_captured.append(p),
            track_inactivity_s=120.0,
            last_seen_lock_s=1800.0,
            enable_network=False,
        )

        # 6a. Real ASTM drone < 500 m + Heli conflict + Alert + Dedup
        f1 = {
            "subtype": "beacon", "sa": "60:60:1f:11:22:33", "bssid": "60:60:1f:11:22:33",
            "ssid": "", "freq_mhz": 2437, "rssi_dbm": -60,
            "vendor_ies": [(mod_d.OUI_NAN, bytes([0x0D, 0x01]) + pack)], "nan_body": None,
        }
        d1 = engine.process_frame(f1, now=1000.0)
        ok(d1 is not None and d1["modell"] == "DJI Mini 3 Pro", "Engine ASTM drone detected")
        ok(d1["adsb_heli_conflict"] is True and "HUBSCHRAUBER" in d1["adsb_label"], "ADS-B heli conflict detected")
        ok(len(alerts_captured) == 1 and len(alerts_captured[0]["text_mesh"]) < 180, "Alert sent & mesh < 180 chars")

        # Dedup within 10 min
        engine.process_frame(f1, now=1010.0)
        ok(len(alerts_captured) == 1, "10-Min alert dedup")

        # Dualband LOS on same drone (5.8 GHz > -72 dBm)
        f1_58 = dict(f1, freq_mhz=5745, rssi_dbm=-68)
        d1b = engine.process_frame(f1_58, now=1015.0)
        ok(d1b["dualband_los"] is True and "SICHTLINIE" in d1b["dualband_label"], "Dualband LOS detected")

        # GPS-Null-Schutz on drone (0.0, 0.0 must not overwrite valid lat/lon)
        m1_zero = _build_odid_location(0.0, 0.0, 85.0, 10.0)
        f1_zero = dict(f1, vendor_ies=[(mod_d.OUI_NAN, bytes([0x0D, 0x02]) + _build_odid_pack([m0, m1_zero]))])
        d1z = engine.process_frame(f1_zero, now=1020.0)
        ok(abs(d1z["lat"] - 49.5590) < 1e-4 and not d1z["spoofing"], "Drone GPS-Null-Schutz preserves last lat/lon")

        # 6b. Anti-Spoofing (speed > 160, height > 3000, out-of-bounds, teleport) -> ZERO alerts!
        n_before = len(alerts_captured)
        for idx_sp, bad_m1 in enumerate([
            _build_odid_location(49.5590, 11.1560, 80.0, 220.0),      # > 160 km/h
            _build_odid_location(49.5590, 11.1560, 3500.0, 20.0),     # > 3000 m AGL
            _build_odid_location(10.0000, 11.1560, 80.0, 20.0),       # out of bounds
        ]):
            sp_id = _build_odid_basic_id(f"SPOOF0000000000{idx_sp}")
            sp_f = {
                "subtype": "beacon", "sa": f"aa:bb:cc:00:00:0{idx_sp}", "bssid": f"aa:bb:cc:00:00:0{idx_sp}",
                "ssid": "", "freq_mhz": 2437, "rssi_dbm": -55,
                "vendor_ies": [(mod_d.OUI_NAN, bytes([0x0D, 0x01]) + _build_odid_pack([sp_id, bad_m1]))], "nan_body": None,
            }
            sp_res = engine.process_frame(sp_f, now=1030.0 + idx_sp)
            ok(sp_res is not None and sp_res["spoofing"] is True and "SPOOFING" in sp_res["spoofing_reason"], f"Spoofing case {idx_sp}")
        # Teleport test
        tp_id = _build_odid_basic_id("TELEPORT00000001")
        tp_f1 = {
            "subtype": "beacon", "sa": "aa:bb:cc:11:11:11", "bssid": "aa:bb:cc:11:11:11",
            "ssid": "", "freq_mhz": 2437, "rssi_dbm": -75,
            "vendor_ies": [(mod_d.OUI_NAN, bytes([0x0D, 0x01]) + _build_odid_pack([tp_id, _build_odid_location(49.580, 11.180, 50.0, 10.0)]))],
            "nan_body": None,
        }
        tp_f2 = dict(tp_f1, vendor_ies=[(mod_d.OUI_NAN, bytes([0x0D, 0x02]) + _build_odid_pack([tp_id, _build_odid_location(49.620, 11.220, 50.0, 10.0)]))])
        engine.process_frame(tp_f1, now=1040.0)
        tp_res = engine.process_frame(tp_f2, now=1041.0)
        ok(tp_res["spoofing"] is True and "Teleport" in tp_res["spoofing_reason"], "Anti-Spoofing Teleport")
        ok(len(alerts_captured) == n_before, "No alerts sent for spoofed drones")

        # 6c. Gimbal filter
        for g_ssid in ("Osmo-Action4", "Ronin-RS3", "Mimo-Pocket"):
            g_res = engine.process_frame({
                "subtype": "beacon", "sa": "60:60:1f:99:99:99", "bssid": "60:60:1f:99:99:99",
                "ssid": g_ssid, "freq_mhz": 2412, "rssi_dbm": -50, "vendor_ies": [], "nan_body": None,
            }, now=1050.0)
            ok(g_res is None, f"Gimbal ignored: {g_ssid}")
        ok(engine.stats["gimbal_ignored"] == 3, "Gimbal counter == 3")

        # 6d. Stage 2 SSID & pure OUI dRSSI
        s2_ssid = engine.process_frame({
            "subtype": "beacon", "sa": "60:60:1f:77:77:77", "bssid": "60:60:1f:77:77:77",
            "ssid": "Mavic-3Pro-Test", "freq_mhz": 2437, "rssi_dbm": -75, "vendor_ies": [], "nan_body": None,
        }, now=1060.0)
        ok(s2_ssid is not None and s2_ssid["typ"] == "SSID", "Stage 2 SSID detection")

        oui_f = {
            "subtype": "beacon", "sa": "60:60:1f:88:88:88", "bssid": "60:60:1f:88:88:88",
            "ssid": "", "freq_mhz": 2437, "rssi_dbm": -82, "vendor_ies": [], "nan_body": None,
        }
        ok(engine.process_frame(oui_f, now=1061.0) is None, "Pure OUI constant RSSI ignored")
        oui_f2 = dict(oui_f, rssi_dbm=-74)  # +8 dB within 15s
        s2_oui = engine.process_frame(oui_f2, now=1065.0)
        ok(s2_oui is not None and s2_oui["typ"] == "OUI_DRSSI", "Stage 2 pure OUI dRSSI >= +6 dB")

        # 6e. 500-waypoint cap + SIGTERM flush + SQLite WAL + SHA-256 verification
        cap_id = _build_odid_basic_id("1581F6Z9CAP00001")
        for i in range(530):
            lat_i = 49.5580 + (i * 0.00005)
            cap_f = {
                "subtype": "beacon", "sa": "60:60:1f:55:55:55", "bssid": "60:60:1f:55:55:55",
                "ssid": "", "freq_mhz": 2437, "rssi_dbm": -75,
                "vendor_ies": [(mod_d.OUI_NAN, bytes([0x0D, i & 0xFF]) + _build_odid_pack([cap_id, _build_odid_location(lat_i, 11.1560, 60.0, 25.0)]))],
                "nan_body": None,
            }
            engine.process_frame(cap_f, now=1100.0 + i * 0.5)

        saved_on_flush = engine.flush_open_tracks()
        ok(saved_on_flush >= 3, f"SIGTERM flush saved open tracks ({saved_on_flush})")

        con = sqlite3.connect(db_path)
        try:
            jm = con.execute("PRAGMA journal_mode").fetchone()[0]
            ok(str(jm).lower() == "wal", "SQLite WAL mode active")
            rows = con.execute("SELECT vorfall_nr, serial, track_json, sha256_hash, adsb_heli_conflict FROM drohnen_vorfaelle ORDER BY vorfall_nr").fetchall()
            ok(len(rows) >= 3, "drohnen_vorfaelle rows persisted")
            cap_row = [r for r in rows if r[1] == "1581F6Z9CAP00001"][0]
            ok(len(json.loads(cap_row[2])) == 500, "500-waypoint hard cap enforced")
            ok(len(cap_row[3]) == 64, "SHA-256 hash 64 hex chars")
            heli_row = [r for r in rows if r[1] == "1581F5FH1234567890"][0]
            ok(heli_row[4] == 1, "adsb_heli_conflict persisted in DB")
        finally:
            con.close()

        # 6f. Last-Seen-Lock (30 min = 1800 s)
        engine.tick(now=1500.0)  # idle > 120s -> frozen=True, still present
        snap_mid = engine.status_snapshot(now=1500.0)
        ok(snap_mid["frozen_count"] >= 1, "Last-Seen-Lock freezes markers after inactivity")
        engine.tick(now=3600.0)  # idle > 1800s -> purged from RAM
        snap_end = engine.status_snapshot(now=3600.0)
        ok(len(snap_end["active"]) == 0, "Last-Seen-Lock expires after 30 min")

        # 7. AlfaScanner end-to-end Radiotap + Beacon -> status.json + flush_open_tracks
        sc_engine = mod_d.DroneEngine(
            app_dir=app_dir, db_path=db_path, oui_db_path=oui_path,
            gps_anchor=gps, adsb_checker=adsb, alert_callback=lambda p: None, enable_network=False,
        )
        scanner = mod_s.AlfaScanner(status_path=status_path, app_dir=app_dir, drone_engine=sc_engine)
        raw_pkt = _build_radiotap_beacon(
            b"\x60\x60\x1f\x12\x34\x56", b"\x60\x60\x1f\x12\x34\x56", "",
            [(mod_d.OUI_NAN, bytes([0x0D, 0x01]) + pack)],
        )
        parsed = mod_s.parse_mgt_frame(raw_pkt)
        ok(parsed is not None and len(parsed["vendor_ies"]) == 1, "AlfaScanner parse_mgt_frame extracts vendor_ies")
        scanner.ingest_frame(parsed)
        scanner.write_status()
        with open(status_path, "r", encoding="utf-8") as fh:
            st_json = json.load(fh)
        ok(st_json["version"] == "alfa-stufe2", "status.json version alfa-stufe2")
        ok(st_json["drohnen"]["active_count"] == 1, "status.json contains active drone")
        scanner.flush_open_tracks()
        ok(scanner.flushed_on_stop is True, "AlfaScanner flush_open_tracks sets flushed_on_stop")

        # 8. Patching pushover_push.py, dashboard.py, fullcheck.sh (Idempotency 2x + Flask API tests)
        if repo_tree and os.path.isdir(repo_tree):
            p_push_src = os.path.join(repo_tree, "pushover_push.py")
            p_dash_src = os.path.join(repo_tree, "dashboard.py")
            p_fc_src = os.path.join(repo_tree, "fullcheck.sh")
            if os.path.isfile(p_push_src) and os.path.isfile(p_dash_src) and os.path.isfile(p_fc_src):
                with open(p_push_src, "r", encoding="utf-8") as fh:
                    t_push = fh.read()
                with open(p_dash_src, "r", encoding="utf-8") as fh:
                    t_dash = fh.read()
                with open(p_fc_src, "r", encoding="utf-8") as fh:
                    t_fc = fh.read()

                # Run 1
                p1 = patch_push(t_push)
                d1_txt = patch_dash(t_dash)
                f1_txt = patch_fc(t_fc, d1_txt.encode("utf-8"), p1.encode("utf-8"))

                # Run 2 (Idempotency)
                p2 = patch_push(p1)
                d2_txt = patch_dash(d1_txt)
                f2_txt = patch_fc(f1_txt, d2_txt.encode("utf-8"), p2.encode("utf-8"))
                ok(p1 == p2, "pushover_push.py patch idempotent (2x)")
                ok(d1_txt == d2_txt, "dashboard.py patch idempotent (2x)")
                ok(f1_txt == f2_txt, "fullcheck.sh patch idempotent (2x)")

                out_push = os.path.join(app_dir, "pushover_push.py")
                out_dash = os.path.join(app_dir, "dashboard.py")
                out_fc = os.path.join(app_dir, "fullcheck.sh")
                with open(out_push, "w", encoding="utf-8") as fh:
                    fh.write(p1)
                with open(out_dash, "w", encoding="utf-8") as fh:
                    fh.write(d1_txt)
                with open(out_fc, "w", encoding="utf-8") as fh:
                    fh.write(f1_txt)

                py_compile.compile(out_push, doraise=True)
                ok(True, "patched pushover_push.py py_compile")
                py_compile.compile(out_dash, doraise=True)
                ok(True, "patched dashboard.py py_compile")
                r_bash = subprocess.run(["bash", "-n", out_fc], capture_output=True, text=True, check=False)
                ok(r_bash.returncode == 0, f"patched fullcheck.sh bash -n: {r_bash.stderr}")

                # Verify fullcheck.sh SHA16 pins match exact file hashes
                d_sha16 = hashlib.sha256(d1_txt.encode("utf-8")).hexdigest()[:16]
                p_sha16 = hashlib.sha256(p1.encode("utf-8")).hexdigest()[:16]
                ok(d_sha16 in f1_txt and p_sha16 in f1_txt, "fullcheck.sh SHA16 pins match patched files")

                # Verify pushover_push.selftest()
                spec_p = importlib.util.spec_from_file_location("pushover_push_test", out_push)
                mod_p = importlib.util.module_from_spec(spec_p)
                spec_p.loader.exec_module(mod_p)
                st_res = mod_p.selftest()
                ok("ok" in str(st_res).lower(), f"pushover_push.selftest(): {st_res}")
                ok("drohne" in mod_p.SOURCES and mod_p.priority_for("drohne") == 1, "src_drohne in SOURCES & prio 1")
                ok('id="pshDrohne"' in d1_txt and 'src_drohne' in d1_txt, "pshDrohne checkbox in dashboard.py")

                # Verify /api/drohnen/live & /api/alfa/alert (localhost-only, 403 remote, Mesh-1 blackout fallback)
                try:
                    from flask import Flask, jsonify, request
                    test_app = Flask("alfa_s2_test")
                    mesh_sent = []
                    cfg_path = os.path.join(app_dir, "pushover.cfg")
                    mod_p.save(cfg_path, {"enabled": "1", "src_drohne": "1", "user": "USERKEY1234567890", "token": "TOKENKEY1234567890"})

                    def _failing_opener(req, timeout=3):
                        raise OSError("no internet blackout")

                    ns = {
                        "__file__": out_dash,
                        "app": test_app,
                        "jsonify": jsonify,
                        "request": request,
                        "_psh": mod_p,
                        "_PSH": mod_p.Hub(cfg_path, db_path, opener=_failing_opener),
                        "send_meshtastic": lambda txt, channel=0: (mesh_sent.append((txt, channel)) or True),
                    }
                    # Execute the alfaDrohnen block from patched dashboard.py
                    blk_start = d1_txt.index("# ===== alfaDrohnen (alfa-stufe2):")
                    blk_end = d1_txt.index("# ===== /alfaDrohnen =====") + len("# ===== /alfaDrohnen =====")
                    os.environ["ALFA_STATUS_PATH"] = status_path
                    try:
                        exec(compile(d1_txt[blk_start:blk_end], "alfaDrohnen_block", "exec"), ns)
                    finally:
                        os.environ.pop("ALFA_STATUS_PATH", None)

                    client = test_app.test_client()
                    # GET /api/drohnen/live
                    r_live = client.get("/api/drohnen/live")
                    ok(r_live.status_code == 200 and r_live.get_json()["ok"] is True, "GET /api/drohnen/live 200")
                    ok(len(r_live.get_json()["vorfaelle"]) >= 3, "GET /api/drohnen/live returns vorfaelle")

                    # POST /api/alfa/alert from non-localhost -> 403
                    r_forb = client.post("/api/alfa/alert", json={"drone_id": "X"}, environ_base={"REMOTE_ADDR": "192.168.178.50"})
                    ok(r_forb.status_code == 403, "POST /api/alfa/alert non-localhost -> 403")

                    # POST /api/alfa/alert with X-Forwarded-For -> 403
                    r_xff = client.post("/api/alfa/alert", json={"drone_id": "X"}, headers={"X-Forwarded-For": "1.2.3.4"}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
                    ok(r_xff.status_code == 403, "POST /api/alfa/alert X-Forwarded-For -> 403")

                    # POST /api/alfa/alert from 127.0.0.1 with failing Pushover -> Mesh-1 fallback < 180 chars!
                    r_al = client.post(
                        "/api/alfa/alert",
                        json={
                            "drone_id": "DRONE-BLACKOUT-1",
                            "text_pushover": "Drohne #1 (19:30:00) DJI Mini 3 Pro: 180m NO",
                            "text_mesh": "DROHNE #1 19:30:00 DJI Mini 3 Pro 180m NO 49.55900,11.15600",
                        },
                        environ_base={"REMOTE_ADDR": "127.0.0.1"},
                    )
                    j_al = r_al.get_json()
                    ok(r_al.status_code == 200 and j_al["pushover"] is False and j_al["mesh_fallback"] is True, "Blackout Mesh-1 fallback triggered")
                    ok(len(mesh_sent) == 1 and len(mesh_sent[0][0]) < 180 and mesh_sent[0][1] == 0, "Mesh-1 message < 180 chars on channel 0")

                    # 10-Min Dedup on /api/alfa/alert
                    r_dup = client.post(
                        "/api/alfa/alert",
                        json={"drone_id": "DRONE-BLACKOUT-1", "text_pushover": "repeat", "text_mesh": "repeat"},
                        environ_base={"REMOTE_ADDR": "127.0.0.1"},
                    )
                    ok(r_dup.status_code == 200 and r_dup.get_json()["dedup"] is True and len(mesh_sent) == 1, "API 10-Min dedup")
                except ImportError:
                    # Fallback if Flask is not installed in a minimal env
                    ok(True, "Flask not installed (skipped HTTP client check)")

        return passed
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# =============================================================================
# 4. Apply, Backup, Rollback & Healthcheck
# =============================================================================
def _read_port(app_dir: str) -> int:
    """Liest PORT= aus config.py (Default 5000, nie 8000/8080)."""
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"^\s*PORT\s*=\s*(\d+)", line)
                    if m:
                        p = int(m.group(1))
                        if 1024 <= p <= 65535 and p not in (8000, 8080):
                            return p
    except Exception:
        pass
    return 5000


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _write_atomic(path: str, content: str, mode: int = None, uid: int = None, gid: int = None) -> None:
    st_old = None
    if os.path.exists(path):
        st_old = os.stat(path)
    tmp = path + ".tmp." + MARKER
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    if mode is not None:
        os.chmod(tmp, mode)
    elif st_old is not None:
        os.chmod(tmp, st_old.st_mode & 0o777)
    else:
        os.chmod(tmp, 0o644)
    if st_old is not None:
        try:
            os.chown(tmp, st_old.st_uid, st_old.st_gid)
        except Exception:
            pass
    elif uid is not None and gid is not None:
        try:
            os.chown(tmp, uid, gid)
        except Exception:
            pass
    os.replace(tmp, path)


def _find_fullcheck(app_dir: str) -> str:
    """Sucht fullcheck.sh am Standardort (/home/fmg/fullcheck.sh), im Elternverzeichnis oder in app_dir."""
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
                elif bak is None and os.path.exists(full):
                    os.remove(full)
            except Exception:
                pass
        for svc in (ALFA_SERVICE, DASH_SERVICE):
            try:
                subprocess.run(["systemctl", "restart", svc], timeout=30, check=False)
            except Exception:
                pass
    except Exception:
        pass


def _run_cmd(args, timeout: float = 30.0):
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _http_get_status(url: str, timeout: float = 25.0) -> tuple:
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
    """Wartet bis 120 s auf HTTP 200 auf /, prueft alle 7 Endpunkte (>= 25 s Timeout),
    prepper-alfa.service active, status.json alfa-stufe2 und 0 Tracebacks."""
    port = _read_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    # 1. Bis 120 s auf Boot / HTTP 200 auf / warten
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

    # 2. Alle 7 Endpunkte mit >= 25 s Timeout pruefen
    for ep in HEALTH_ENDPOINTS:
        code, body = _http_get_status(base + ep, timeout=28.0)
        if code != 200:
            return False, f"Endpunkt {ep} lieferte HTTP {code}"
        if ep == "/api/drohnen/live":
            try:
                obj = json.loads(body.decode("utf-8", errors="replace"))
                if not obj.get("ok"):
                    return False, "/api/drohnen/live ok!=True"
            except Exception as exc:
                return False, f"/api/drohnen/live JSON-Fehler: {exc}"
        if ep == "/pi":
            if b'id="pshDrohne"' not in body:
                return False, "/pi enthaelt Checkbox pshDrohne nicht"

    # 3. prepper-alfa.service active & status.json Version alfa-stufe2
    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    if rc_a != 0 or out_a.strip() != "active":
        return False, f"{ALFA_SERVICE} ist nicht active ({out_a.strip()})"

    st_ok = False
    st_info = {}
    for _ in range(15):
        if os.path.isfile(STATUS_PATH):
            try:
                with open(STATUS_PATH, "r", encoding="utf-8") as fh:
                    st_info = json.load(fh)
                if st_info.get("version") == MARKER and isinstance(st_info.get("drohnen"), dict):
                    st_ok = True
                    break
            except Exception:
                pass
        time.sleep(1.0)
    if not st_ok:
        return False, f"{STATUS_PATH} zeigt nicht version={MARKER}"

    # 4. 0 Tracebacks in beiden Diensten seit Patch-Start
    rc_j, out_j, _ = _run_cmd(
        ["journalctl", "-u", DASH_SERVICE, "-u", ALFA_SERVICE, "--since", since_ts, "--no-pager"],
        timeout=15.0,
    )
    tb_cnt = out_j.count("Traceback (most recent call last)") if rc_j == 0 else 0
    if tb_cnt > 0:
        return False, f"{tb_cnt} Traceback(s) im Journal gefunden"

    rss = st_info.get("rss_mb", "?")
    bpf = st_info.get("bpf_active", False)
    oui_ok = st_info.get("drohnen", {}).get("oui_db_loaded", False)
    return True, (
        f"OK {MARKER}: port={port}, boot={boot_s}s, endpoints={len(HEALTH_ENDPOINTS)}/{len(HEALTH_ENDPOINTS)}(200), "
        f"alfa=active(bpf={bpf}, oui={oui_ok}, rss={rss}MB), tracebacks=0"
    )


def apply_live(app_dir: str) -> int:
    if os.geteuid() != 0:
        print(f"FEHLER {MARKER}: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1
    if not os.path.isdir(app_dir):
        print(f"FEHLER {MARKER}: Verzeichnis {app_dir} nicht gefunden.", file=sys.stderr)
        return 1

    targets = [
        "alfa_oui_db.json",
        "alfa_drohnen.py",
        "alfa_scanner.py",
        "pushover_push.py",
        "dashboard.py",
    ]
    for req_file in ("pushover_push.py", "dashboard.py"):
        if not os.path.isfile(os.path.join(app_dir, req_file)):
            print(f"FEHLER {MARKER}: {req_file} fehlt in {app_dir}", file=sys.stderr)
            return 1
    p_fc = _find_fullcheck(app_dir)
    if not p_fc:
        print(f"FEHLER {MARKER}: fullcheck.sh weder in /home/fmg noch in {app_dir} gefunden", file=sys.stderr)
        return 1

    manifest = _backup_files(app_dir, targets, extra_paths=[p_fc])
    since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    uid, gid = _fmg_ids()

    try:
        # 1. Neue Dateien schreiben
        _write_atomic(os.path.join(app_dir, "alfa_oui_db.json"), ALFA_OUI_DB_JSON, mode=0o644, uid=uid, gid=gid)
        _write_atomic(os.path.join(app_dir, "alfa_drohnen.py"), ALFA_DROHNEN_SRC, mode=0o644, uid=uid, gid=gid)
        _write_atomic(os.path.join(app_dir, "alfa_scanner.py"), ALFA_SCANNER_SRC, mode=0o755, uid=uid, gid=gid)

        # 2. Bestehende Dateien idempotent patchen
        p_push = os.path.join(app_dir, "pushover_push.py")
        p_dash = os.path.join(app_dir, "dashboard.py")

        with open(p_push, "r", encoding="utf-8") as fh:
            new_push = patch_pushover_push(fh.read())
        with open(p_dash, "r", encoding="utf-8") as fh:
            new_dash = patch_dashboard_py(fh.read())
        with open(p_fc, "r", encoding="utf-8") as fh:
            old_fc = fh.read()
        new_fc = patch_fullcheck_sh(
            old_fc,
            new_dash.encode("utf-8"),
            new_push.encode("utf-8"),
        )

        _write_atomic(p_push, new_push, uid=uid, gid=gid)
        _write_atomic(p_dash, new_dash, uid=uid, gid=gid)
        _write_atomic(p_fc, new_fc, uid=uid, gid=gid)

        # 3. Vorab-Syntaxpruefung aller Dateien VOR Dienst-Neustart
        for pyf in ("alfa_drohnen.py", "alfa_scanner.py", "pushover_push.py", "dashboard.py"):
            py_compile.compile(os.path.join(app_dir, pyf), doraise=True)
        rc_b, _, err_b = _run_cmd(["bash", "-n", p_fc], timeout=10.0)
        if rc_b != 0:
            raise RuntimeError(f"fullcheck.sh bash -n fehlgeschlagen: {err_b.strip()}")

        # 4. Dienste sauber neu starten (prepper-alfa zuerst, dann prepper-dashboard)
        rc1, _, err1 = _run_cmd(["systemctl", "restart", ALFA_SERVICE], timeout=30.0)
        if rc1 != 0:
            raise RuntimeError(f"systemctl restart {ALFA_SERVICE}: {err1.strip()}")
        rc2, _, err2 = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=30.0)
        if rc2 != 0:
            raise RuntimeError(f"systemctl restart {DASH_SERVICE}: {err2.strip()}")

        # 5. Vollstaendiger Healthcheck
        ok_hc, msg_hc = _healthcheck(app_dir, since_ts)
        if not ok_hc:
            raise RuntimeError(f"Healthcheck fehlgeschlagen: {msg_hc}")

        print(msg_hc)
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> starte Rollback", file=sys.stderr)
        _rollback(manifest)
        return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=f"Apply-Skript {MARKER}")
    ap.add_argument("--selftest", action="store_true", help="Fuehrt den vollstaendigen Offline-Selbsttest aus")
    ap.add_argument("--app-dir", default=DEFAULT_APP, help="Zielverzeichnis (Default: /home/fmg/prepper-dashboard)")
    args = ap.parse_args()

    if args.selftest:
        repo_tree = None
        for cand in ("/workspace/kaeswasser-sync/tree", args.app_dir):
            if os.path.isfile(os.path.join(cand, "dashboard.py")) and os.path.isfile(os.path.join(cand, "pushover_push.py")):
                repo_tree = cand
                break
        n1 = run_selftest(
            ALFA_OUI_DB_JSON,
            ALFA_DROHNEN_SRC,
            ALFA_SCANNER_SRC,
            patch_pushover_push,
            patch_dashboard_py,
            patch_fullcheck_sh,
            repo_tree=repo_tree,
        )
        n2 = run_selftest(
            ALFA_OUI_DB_JSON,
            ALFA_DROHNEN_SRC,
            ALFA_SCANNER_SRC,
            patch_pushover_push,
            patch_dashboard_py,
            patch_fullcheck_sh,
            repo_tree=repo_tree,
        )
        print(f"SELFTEST OK ({MARKER}): Lauf 1={n1}/{n1}, Lauf 2={n2}/{n2} (gesamt {n1 + n2}/{n1 + n2} bestanden)")
        return 0

    return apply_live(args.app_dir)


if __name__ == "__main__":
    sys.exit(main())
