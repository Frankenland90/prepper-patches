#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-mesh1-forst-telemetry.py  (mesh1-forst-telemetry-v1)

Schritt 1: Mesh 1 (mesh_bridge.py, Port 5001, mesh-bridge.service) schreibt TELEMETRY_APP-Pakete
(environmentMetrics / deviceMetrics, z. B. FMG Forst !8f582892, RAK BME680, 406 m) in lagezentrum.db
(Tabelle mesh1_telemetry_log) und liefert sie unter GET http://127.0.0.1:5001/telemetry aus.
dashboard.py bleibt unveraendert. Aufruf: sudo python3 apply-mesh1-forst-telemetry.py [--selftest]
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

MARKER = "mesh1-forst-telemetry-v1"
BEGIN = "# ===== mesh1ForstTelemetry:"
END = "# ===== /mesh1ForstTelemetry ====="
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
SERVICE = "mesh-bridge"
PORT = 5001
OWNER_USER = "fmg"
MAIN_GUARD = 'if __name__ == "__main__":'

HOOK = "\n# ===== mesh1ForstTelemetry: TELEMETRY_APP (BME680, z. B. FMG Forst !8f582892) mitschreiben + GET /telemetry (mesh1-forst-telemetry-v1) =====\n# Nur mithoeren und speichern: sendet nichts, aendert keinen Empfang. Jeder Schritt in try/except.\ntry:\n    import os as _m1ft_os\n    import json as _m1ft_json\n    import time as _m1ft_time\n    import sqlite3 as _m1ft_sqlite\n    import threading as _m1ft_threading\n    from datetime import datetime as _m1ft_dt\n\n    _M1FT_MARK = \"mesh1-forst-telemetry-v1\"\n    _M1FT_FORST = \"!8f582892\"\n    _M1FT_FORST_ALT_M = 406.0\n    _M1FT_META = {\"node_id\": _M1FT_FORST, \"name\": \"FMG Forst\", \"lat\": 49.547156, \"lon\": 11.127762,\n                  \"alt_m\": _M1FT_FORST_ALT_M, \"sensor\": \"RAK BME680\"}\n    _M1FT_KEEP_DAYS = 30\n    _M1FT_DB = _m1ft_os.environ.get(\"MESH1_TELEMETRY_DB\") or _m1ft_os.path.join(\n        _m1ft_os.path.dirname(_m1ft_os.path.abspath(__file__)), \"lagezentrum.db\")\n    _M1FT_COLS = (\"ts\", \"node_id\", \"node_name\", \"kind\", \"temp_c\", \"humidity_pct\", \"pressure_hpa\", \"qnh_hpa\",\n                  \"gas_res\", \"iaq\", \"batt_pct\", \"voltage_v\", \"ch_util\", \"air_tx\", \"rssi\", \"snr\", \"hops\", \"raw_json\")\n    _m1ft_lock = _m1ft_threading.Lock()\n    _m1ft_state = {\"ready\": False, \"last_prune\": 0.0, \"written\": 0, \"errors\": 0, \"last_error\": \"\", \"last_ts\": 0.0}\n\n    def _m1ft_num(v):\n        try:\n            if v is None or isinstance(v, bool):\n                return None\n            f = float(v)\n            if f != f or f in (float(\"inf\"), float(\"-inf\")):\n                return None\n            return f\n        except Exception:\n            return None\n\n    def _m1ft_pick(d, *keys):\n        try:\n            if not isinstance(d, dict):\n                return None\n            for k in keys:\n                if k in d and d.get(k) is not None:\n                    return d.get(k)\n        except Exception:\n            pass\n        return None\n\n    def _m1ft_norm_id(v):\n        try:\n            if v is None or isinstance(v, bool):\n                return \"\"\n            if isinstance(v, int):\n                return \"!%08x\" % (v & 0xFFFFFFFF)\n            s = str(v).strip().lower()\n            if not s:\n                return \"\"\n            if s.isdigit():\n                return \"!%08x\" % (int(s) & 0xFFFFFFFF)\n            if s.startswith(\"0x\"):\n                return \"!%08x\" % (int(s, 16) & 0xFFFFFFFF)\n            return s if s.startswith(\"!\") else \"!\" + s\n        except Exception:\n            return \"\"\n\n    def _m1ft_pkt_id(packet):\n        try:\n            fid = packet.get(\"fromId\")\n            nid = _m1ft_norm_id(fid) if fid not in (None, \"\") else \"\"\n            if not nid or nid == \"!00000000\":\n                nid = _m1ft_norm_id(packet.get(\"from\")) or nid\n            return nid\n        except Exception:\n            return \"\"\n\n    def _m1ft_name(nid, iface=None):\n        try:\n            nodes = getattr(iface if iface is not None else globals().get(\"_iface\"), \"nodes\", None) or {}\n            for key, info in nodes.items():\n                user = info.get(\"user\") if isinstance(info, dict) else None\n                if not isinstance(user, dict):\n                    continue\n                uid = _m1ft_norm_id(user.get(\"id\") or key)\n                if uid == nid:\n                    nm = user.get(\"longName\") or user.get(\"shortName\")\n                    if nm:\n                        return str(nm)\n        except Exception:\n            pass\n        try:\n            nm = node_name(nid)\n            if nm and nm != \"?\" and _m1ft_norm_id(nm) != nid:\n                return str(nm)\n        except Exception:\n            pass\n        if nid == _M1FT_FORST:\n            return \"FMG Forst\"\n        return nid or \"?\"\n\n    def _m1ft_hops(packet):\n        try:\n            hs, hl = packet.get(\"hopStart\"), packet.get(\"hopLimit\")\n            if hs is not None and hl is not None:\n                return max(0, int(hs) - int(hl))\n        except Exception:\n            pass\n        try:\n            return int(_hops(packet))\n        except Exception:\n            return None\n\n    def _m1ft_qnh(p, t_c, h=_M1FT_FORST_ALT_M):\n        # Stationsdruck p (hPa) auf Meereshoehe: p0 = p * (1 - 0.0065*h / (T + 273.15 + 0.0065*h))^-5.255\n        try:\n            p = _m1ft_num(p)\n            if p is None or not (700.0 <= p <= 1100.0):\n                return None\n            t = _m1ft_num(t_c)\n            if t is None or not (-40.0 <= t <= 60.0):\n                t = 15.0\n            return round(p * (1.0 - (0.0065 * h) / (t + 273.15 + 0.0065 * h)) ** (-5.255), 2)\n        except Exception:\n            return None\n\n    def _m1ft_conn():\n        con = _m1ft_sqlite.connect(_M1FT_DB, timeout=5.0)\n        try:\n            con.execute(\"PRAGMA busy_timeout=5000\")\n            if not _m1ft_state[\"ready\"]:\n                try:\n                    con.execute(\"PRAGMA journal_mode=WAL\")\n                except Exception:\n                    pass\n                con.execute(\n                    \"CREATE TABLE IF NOT EXISTS mesh1_telemetry_log (\"\n                    \"id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, node_id TEXT, node_name TEXT, kind TEXT, \"\n                    \"temp_c REAL, humidity_pct REAL, pressure_hpa REAL, qnh_hpa REAL, gas_res REAL, iaq REAL, \"\n                    \"batt_pct REAL, voltage_v REAL, ch_util REAL, air_tx REAL, rssi REAL, snr REAL, hops INTEGER, \"\n                    \"raw_json TEXT)\")\n                con.execute(\"CREATE INDEX IF NOT EXISTS idx_mesh1_telemetry_node_ts ON mesh1_telemetry_log (node_id, ts DESC)\")\n                con.commit()\n                _m1ft_state[\"ready\"] = True\n        except Exception:\n            con.close()\n            raise\n        return con\n\n    def _m1ft_is_telemetry(dec):\n        try:\n            pn = dec.get(\"portnum\")\n            if pn is None:\n                return isinstance(dec.get(\"telemetry\"), dict)\n            if isinstance(pn, int):\n                return pn == 67\n            s = str(getattr(pn, \"name\", pn)).upper()\n            return \"TELEMETRY\" in s or s == \"67\"\n        except Exception:\n            return False\n\n    def _m1ft_decode(packet, iface=None, ts=None):\n        dec = packet.get(\"decoded\") or {}\n        if not isinstance(dec, dict) or not _m1ft_is_telemetry(dec):\n            return None\n        tel = dec.get(\"telemetry\")\n        if not isinstance(tel, dict):\n            tel = {}\n        env = _m1ft_pick(tel, \"environmentMetrics\", \"environment_metrics\")\n        dev = _m1ft_pick(tel, \"deviceMetrics\", \"device_metrics\")\n        env = env if isinstance(env, dict) else None\n        dev = dev if isinstance(dev, dict) else None\n        nid = _m1ft_pkt_id(packet)\n        kinds = []\n        if env is not None:\n            kinds.append(\"env\")\n        if dev is not None:\n            kinds.append(\"dev\")\n        for k in (\"powerMetrics\", \"power_metrics\", \"airQualityMetrics\", \"air_quality_metrics\",\n                  \"localStats\", \"local_stats\", \"healthMetrics\", \"health_metrics\"):\n            if isinstance(tel.get(k), dict):\n                kinds.append(k.split(\"_\")[0].replace(\"Metrics\", \"\").replace(\"Stats\", \"stats\").lower())\n        temp = _m1ft_num(_m1ft_pick(env, \"temperature\")) if env else None\n        press = _m1ft_num(_m1ft_pick(env, \"barometricPressure\", \"barometric_pressure\")) if env else None\n        qnh = _m1ft_qnh(press, temp) if (nid == _M1FT_FORST and press is not None) else None\n        volt = _m1ft_num(_m1ft_pick(dev, \"voltage\")) if dev else None\n        if volt is None and env:\n            volt = _m1ft_num(_m1ft_pick(env, \"voltage\"))\n        try:\n            raw = _m1ft_json.dumps(tel, ensure_ascii=False, default=str)[:4000]\n        except Exception:\n            raw = \"\"\n        return {\n            \"ts\": float(ts if ts is not None else _m1ft_time.time()),\n            \"node_id\": nid,\n            \"node_name\": _m1ft_name(nid, iface),\n            \"kind\": \"+\".join(kinds) if kinds else \"other\",\n            \"temp_c\": temp,\n            \"humidity_pct\": _m1ft_num(_m1ft_pick(env, \"relativeHumidity\", \"relative_humidity\")) if env else None,\n            \"pressure_hpa\": press,\n            \"qnh_hpa\": qnh,\n            \"gas_res\": _m1ft_num(_m1ft_pick(env, \"gasResistance\", \"gas_resistance\")) if env else None,\n            \"iaq\": _m1ft_num(_m1ft_pick(env, \"iaq\")) if env else None,\n            \"batt_pct\": _m1ft_num(_m1ft_pick(dev, \"batteryLevel\", \"battery_level\")) if dev else None,\n            \"voltage_v\": volt,\n            \"ch_util\": _m1ft_num(_m1ft_pick(dev, \"channelUtilization\", \"channel_utilization\")) if dev else None,\n            \"air_tx\": _m1ft_num(_m1ft_pick(dev, \"airUtilTx\", \"air_util_tx\")) if dev else None,\n            \"rssi\": _m1ft_num(packet.get(\"rxRssi\")),\n            \"snr\": _m1ft_num(packet.get(\"rxSnr\")),\n            \"hops\": _m1ft_hops(packet),\n            \"raw_json\": raw,\n        }\n\n    def _m1ft_store(row):\n        con = None\n        try:\n            with _m1ft_lock:\n                con = _m1ft_conn()\n                con.execute(\"INSERT INTO mesh1_telemetry_log (%s) VALUES (%s)\" % (\n                    \", \".join(_M1FT_COLS), \", \".join(\"?\" for _ in _M1FT_COLS)), tuple(row.get(c) for c in _M1FT_COLS))\n                now = _m1ft_time.time()\n                if now - _m1ft_state[\"last_prune\"] > 3600.0:\n                    _m1ft_state[\"last_prune\"] = now\n                    con.execute(\"DELETE FROM mesh1_telemetry_log WHERE ts < ?\", (now - _M1FT_KEEP_DAYS * 86400.0,))\n                con.commit()\n                _m1ft_state[\"written\"] += 1\n                _m1ft_state[\"last_ts\"] = row.get(\"ts\") or now\n        finally:\n            if con is not None:\n                con.close()\n\n    def _m1ft_on_packet(packet, interface=None):\n        try:\n            if not isinstance(packet, dict):\n                return\n            row = _m1ft_decode(packet, interface)\n            if row is None:\n                return\n            _m1ft_store(row)\n        except Exception as e:\n            try:\n                _m1ft_state[\"errors\"] += 1\n                _m1ft_state[\"last_error\"] = str(e)[:200]\n            except Exception:\n                pass\n\n    def _m1ft_berlin(ts):\n        try:\n            try:\n                from zoneinfo import ZoneInfo\n                d = _m1ft_dt.fromtimestamp(float(ts), ZoneInfo(\"Europe/Berlin\"))\n            except Exception:\n                d = _m1ft_dt.fromtimestamp(float(ts))\n            return d.strftime(\"%d.%m.%Y %H:%M:%S \") + (d.tzname() or \"\")\n        except Exception:\n            return \"\"\n\n    def _m1ft_rowdict(r):\n        d = dict(zip((\"id\",) + _M1FT_COLS, r))\n        d[\"ts_berlin\"] = _m1ft_berlin(d.get(\"ts\"))\n        try:\n            d[\"raw\"] = _m1ft_json.loads(d.get(\"raw_json\") or \"{}\")\n        except Exception:\n            d[\"raw\"] = None\n        d.pop(\"raw_json\", None)\n        return d\n\n    def _m1ft_node_cache():\n        out = []\n        try:\n            iface = globals().get(\"_iface\")\n            nodes = getattr(iface, \"nodes\", None) or {}\n            for key, info in nodes.items():\n                if not isinstance(info, dict):\n                    continue\n                dev = _m1ft_pick(info, \"deviceMetrics\", \"device_metrics\")\n                env = _m1ft_pick(info, \"environmentMetrics\", \"environment_metrics\")\n                if not isinstance(dev, dict) and not isinstance(env, dict):\n                    continue\n                user = info.get(\"user\") if isinstance(info.get(\"user\"), dict) else {}\n                nid = _m1ft_norm_id(user.get(\"id\") or key)\n                item = {\"node_id\": nid, \"node_name\": user.get(\"longName\") or user.get(\"shortName\") or nid,\n                        \"deviceMetrics\": dev if isinstance(dev, dict) else None,\n                        \"environmentMetrics\": env if isinstance(env, dict) else None}\n                if nid == _M1FT_FORST and isinstance(env, dict):\n                    item[\"qnh_hpa\"] = _m1ft_qnh(_m1ft_pick(env, \"barometricPressure\", \"barometric_pressure\"),\n                                                _m1ft_pick(env, \"temperature\"))\n                    pos = info.get(\"position\") if isinstance(info.get(\"position\"), dict) else None\n                    if pos:\n                        item[\"position_cache\"] = {k: pos.get(k) for k in (\"latitude\", \"longitude\", \"altitude\") if k in pos}\n                out.append(item)\n            out.sort(key=lambda x: (x[\"node_id\"] != _M1FT_FORST, x[\"node_id\"]))\n        except Exception:\n            pass\n        return out\n\n    def _m1ft_payload(query=\"\"):\n        from urllib.parse import parse_qs\n        qs = parse_qs(query or \"\")\n        node = _m1ft_norm_id(qs.get(\"node\", [\"\"])[0]) if qs.get(\"node\", [\"\"])[0] else \"\"\n        try:\n            limit = int(qs.get(\"limit\", [\"20\"])[0])\n        except Exception:\n            limit = 20\n        limit = max(1, min(200, limit))\n        sel = \"SELECT id, %s FROM mesh1_telemetry_log\" % \", \".join(_M1FT_COLS)\n        res = {\"ok\": True, \"marker\": _M1FT_MARK, \"forst_meta\": dict(_M1FT_META),\n               \"forst_latest_env\": None, \"forst_latest_dev\": None,\n               \"forst_counts\": {\"env\": 0, \"dev\": 0, \"total\": 0}, \"recent\": [], \"nodes_env_summary\": [],\n               \"node_cache\": [], \"filter\": {\"node\": node or None, \"limit\": limit}}\n        con = None\n        try:\n            with _m1ft_lock:\n                con = _m1ft_conn()\n                r = con.execute(sel + \" WHERE node_id = ? AND kind LIKE '%env%' ORDER BY ts DESC LIMIT 1\",\n                                (_M1FT_FORST,)).fetchone()\n                res[\"forst_latest_env\"] = _m1ft_rowdict(r) if r else None\n                r = con.execute(sel + \" WHERE node_id = ? AND kind LIKE '%dev%' ORDER BY ts DESC LIMIT 1\",\n                                (_M1FT_FORST,)).fetchone()\n                res[\"forst_latest_dev\"] = _m1ft_rowdict(r) if r else None\n                c = con.execute(\"SELECT COUNT(*), SUM(kind LIKE '%env%'), SUM(kind LIKE '%dev%') FROM mesh1_telemetry_log \"\n                                \"WHERE node_id = ?\", (_M1FT_FORST,)).fetchone()\n                res[\"forst_counts\"] = {\"env\": int(c[1] or 0), \"dev\": int(c[2] or 0), \"total\": int(c[0] or 0)}\n                if node:\n                    rows = con.execute(sel + \" WHERE node_id = ? ORDER BY ts DESC LIMIT ?\", (node, limit)).fetchall()\n                else:\n                    rows = con.execute(sel + \" ORDER BY ts DESC LIMIT ?\", (limit,)).fetchall()\n                res[\"recent\"] = [_m1ft_rowdict(r) for r in rows]\n                summ = []\n                for nid, nm, n, ne, nd, last in con.execute(\n                        \"SELECT node_id, node_name, COUNT(*), SUM(kind LIKE '%env%'), SUM(kind LIKE '%dev%'), MAX(ts) \"\n                        \"FROM mesh1_telemetry_log GROUP BY node_id ORDER BY MAX(ts) DESC\").fetchall():\n                    lp = con.execute(\"SELECT pressure_hpa, qnh_hpa, temp_c, humidity_pct FROM mesh1_telemetry_log \"\n                                     \"WHERE node_id = ? AND kind LIKE '%env%' ORDER BY ts DESC LIMIT 1\", (nid,)).fetchone()\n                    summ.append({\"node_id\": nid, \"node_name\": nm, \"total\": int(n or 0), \"env\": int(ne or 0),\n                                 \"dev\": int(nd or 0), \"last_ts\": last, \"last_berlin\": _m1ft_berlin(last),\n                                 \"last_pressure_hpa\": lp[0] if lp else None, \"last_qnh_hpa\": lp[1] if lp else None,\n                                 \"last_temp_c\": lp[2] if lp else None, \"last_humidity_pct\": lp[3] if lp else None})\n                res[\"nodes_env_summary\"] = summ\n        except Exception as e:\n            res[\"ok\"] = False\n            res[\"error\"] = str(e)[:200]\n        finally:\n            if con is not None:\n                try:\n                    con.close()\n                except Exception:\n                    pass\n        res[\"node_cache\"] = _m1ft_node_cache()\n        res[\"stats\"] = {\"written_since_start\": _m1ft_state[\"written\"], \"errors\": _m1ft_state[\"errors\"],\n                        \"last_error\": _m1ft_state[\"last_error\"], \"db\": _M1FT_DB, \"keep_days\": _M1FT_KEEP_DAYS}\n        return res\n\n    _m1ft_prev_on_receive = on_receive\n\n    def on_receive(packet, interface=None):  # mesh1ForstTelemetry: erst Basis, dann Telemetrie mitschreiben\n        try:\n            return _m1ft_prev_on_receive(packet, interface)\n        finally:\n            try:\n                _m1ft_on_packet(packet, interface)\n            except Exception:\n                pass\n\n    _m1ft_prev_do_GET = Handler.do_GET\n\n    def _m1ft_do_GET(self):  # mesh1ForstTelemetry: GET /telemetry\n        try:\n            p = str(self.path or \"\")\n            if p.split(\"?\", 1)[0].rstrip(\"/\") == \"/telemetry\":\n                q = p.split(\"?\", 1)[1] if \"?\" in p else \"\"\n                try:\n                    self._json(200, _m1ft_payload(q))\n                except Exception as e:\n                    self._json(500, {\"ok\": False, \"marker\": _M1FT_MARK, \"error\": str(e)[:200]})\n                return\n        except Exception:\n            pass\n        return _m1ft_prev_do_GET(self)\n\n    Handler.do_GET = _m1ft_do_GET\n    try:\n        _m1ft_c = _m1ft_conn()\n        _m1ft_c.close()\n    except Exception as _m1ft_e:\n        _m1ft_state[\"last_error\"] = str(_m1ft_e)[:200]\n    log(\"mesh1ForstTelemetry aktiv: TELEMETRY_APP -> mesh1_telemetry_log (lagezentrum.db), GET /telemetry\")\nexcept Exception as _m1ft_err:\n    try:\n        log(\"mesh1ForstTelemetry:\", _m1ft_err)\n    except Exception:\n        pass\n# ===== /mesh1ForstTelemetry =====\n"


def _rd(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return 99, "", str(e)


def http_json(url, timeout=8):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = r.read()
            try:
                return r.status, json.loads(body.decode("utf-8"))
            except Exception:
                return r.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def patch_text(src):
    """Gibt (neuer_text, geaendert) zurueck. Haengt den Block vor dem __main__-Guard an (nach allen Start-Hooks)."""
    if BEGIN in src:
        if END not in src:
            raise RuntimeError("mesh1ForstTelemetry-Block unvollstaendig (Ende-Marker fehlt) - bitte pruefen")
        return src, False
    if "class Handler" not in src or "def on_receive(" not in src or "def do_GET" not in src:
        raise RuntimeError("mesh_bridge.py hat nicht den erwarteten Aufbau (Handler/on_receive/do_GET)")
    idx = src.rfind("\n" + MAIN_GUARD)
    if idx < 0:
        if src.startswith(MAIN_GUARD):
            idx = 0
        else:
            new = src.rstrip("\n") + "\n\n" + HOOK.lstrip("\n")
            return new, True
    head, tail = src[:idx + 1], src[idx + 1:]
    new = head.rstrip("\n") + "\n\n" + HOOK.lstrip("\n") + "\n\n" + tail
    return new, True


def check_syntax(path):
    rc, out, err = run([sys.executable, "-W", "error", "-c",
                       "import sys; _f = open(sys.argv[1], encoding='utf-8'); _s = _f.read(); _f.close(); compile(_s, sys.argv[1], 'exec')", path], timeout=60)
    if rc != 0:
        raise RuntimeError("Syntaxcheck fehlgeschlagen: " + (err or out).strip()[:400])


def owner_ids():
    try:
        import pwd
        pw = pwd.getpwnam(OWNER_USER)
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def write_atomic(path, text):
    st = os.stat(path)
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".m1ft-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except Exception:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def verify_live(since):
    t0 = time.time()
    health_ok = tel_ok = False
    while time.time() - t0 < 60:
        if not health_ok:
            c, j = http_json("http://127.0.0.1:%d/health" % PORT)
            health_ok = c == 200
        if health_ok and not tel_ok:
            c, j = http_json("http://127.0.0.1:%d/telemetry?node=!8f582892&limit=5" % PORT)
            tel_ok = c == 200 and isinstance(j, dict) and j.get("ok") is True and j.get("marker") == MARKER
        if health_ok and tel_ok:
            break
        time.sleep(1.5)
    if not (health_ok and tel_ok):
        raise RuntimeError("mesh-bridge antwortet nicht sauber (health=%s, telemetry=%s)" % (health_ok, tel_ok))
    time.sleep(2)
    rc, out, err = run(["journalctl", "-u", SERVICE, "--since", since, "--no-pager"], timeout=30)
    tb = (out or "").count("Traceback")
    if tb:
        raise RuntimeError("Tracebacks in journalctl -u %s: %d" % (SERVICE, tb))
    rc2, act, _ = run(["systemctl", "is-active", SERVICE], timeout=10)
    if act.strip() != "active":
        raise RuntimeError("%s nicht aktiv: %s" % (SERVICE, act.strip()))
    c, j = http_json("http://127.0.0.1:%d/telemetry" % PORT)
    fc = (j or {}).get("forst_counts") if isinstance(j, dict) else None
    return {"boot_s": round(time.time() - t0, 1), "health": 200, "telemetry": 200, "tracebacks": tb,
            "service": act.strip(), "forst_total": (fc or {}).get("total")}


def apply(app_dir, backup_root, restart=True):
    target = os.path.join(app_dir, "mesh_bridge.py")
    if not os.path.isfile(target):
        print("FEHLER %s: %s fehlt" % (MARKER, target), file=sys.stderr)
        return 2
    with open(target, "r", encoding="utf-8") as f:
        src = f.read()
    try:
        new, changed = patch_text(src)
    except Exception as e:
        print("FEHLER %s: %s" % (MARKER, e), file=sys.stderr)
        return 2
    if not changed:
        c, j = http_json("http://127.0.0.1:%d/telemetry?limit=1" % PORT)
        live = "telemetry=%s" % c
        print("OK %s (bereits aktiv): mesh_bridge.py unveraendert, %s" % (MARKER, live))
        return 0
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(backup_root, "%s-%s" % (MARKER, ts))
    os.makedirs(backup_dir, exist_ok=True)
    bpath = os.path.join(backup_dir, "mesh_bridge.py")
    shutil.copy2(target, bpath)
    uid, gid = owner_ids()
    if os.geteuid() == 0 and uid is not None:
        for p in (backup_dir, bpath):
            try:
                os.chown(p, uid, gid)
            except Exception:
                pass
    since = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        write_atomic(target, new)
        check_syntax(target)
        info = {}
        if restart:
            time.sleep(1)
            rc, out, err = run(["systemctl", "restart", SERVICE], timeout=60)
            if rc != 0:
                raise RuntimeError("systemctl restart %s rc=%d %s" % (SERVICE, rc, err.strip()[:200]))
            info = verify_live(since)
        print("OK %s: %s, backup=%s" % (MARKER, ", ".join("%s=%s" % kv for kv in info.items()) or "no_restart", backup_dir))
        return 0
    except Exception as e:
        print("FEHLER %s: %s -> automatischer Rollback aus %s" % (MARKER, e, backup_dir), file=sys.stderr)
        try:
            shutil.copy2(bpath, target)
            if restart:
                run(["systemctl", "restart", SERVICE], timeout=60)
            print("Rollback erledigt: mesh_bridge.py wiederhergestellt", file=sys.stderr)
        except Exception as e2:
            print("Rollback fehlgeschlagen: %s" % e2, file=sys.stderr)
        return 1


# ---------------- Selbsttest ----------------
SAMPLE_CANDIDATES = [
    "/workspace/bridges/sim/dash/mesh_bridge.py",
    "/workspace/bridges/p3/mesh_bridge.py",
    "/workspace/ana/ffwarn/live/prepper-dashboard/mesh_bridge.py",
]
DEP_NAMES = ["mesh_bridge_core.py", "mesh_chutil.py", "mesh_node_label.py", "mesh_reply_watch.py"]


def find_sample():
    for c in SAMPLE_CANDIDATES + [os.path.join(DEFAULT_APP_DIR, "mesh_bridge.py")]:
        if os.path.isfile(c):
            return c
    return None


def find_dep(name, near):
    c = os.path.join(os.path.dirname(near), name)
    if os.path.isfile(c):
        return c
    import glob
    for c in sorted(glob.glob("/workspace/**/" + name, recursive=True)):
        if os.path.getsize(c) > 0:
            return c
    return None


def selftest():
    results = []

    def ok(name, cond, detail=""):
        results.append((name, bool(cond)))
        print("%s %s %s" % ("PASS" if cond else "FAIL", name, detail))

    sample = find_sample()
    if not sample:
        print("FAIL keine mesh_bridge.py-Vorlage gefunden")
        return 1
    tmp = tempfile.mkdtemp(prefix="m1ft-selftest-")
    try:
        app = os.path.join(tmp, "app")
        os.makedirs(app)
        shutil.copy2(sample, os.path.join(app, "mesh_bridge.py"))
        for n in DEP_NAMES:
            d = find_dep(n, sample)
            if d:
                shutil.copy2(d, os.path.join(app, n))
        print("Vorlage:", sample, sha256_file(sample)[:16])
        orig_sha = sha256_file(os.path.join(app, "mesh_bridge.py"))

        rc = apply(app, os.path.join(tmp, "bk"), restart=False)
        with open(os.path.join(app, "mesh_bridge.py"), encoding="utf-8") as f:
            patched = f.read()
        ok("apply auf Kopie", rc == 0 and BEGIN in patched and patched.count(BEGIN) == 1)
        rc2 = apply(app, os.path.join(tmp, "bk"), restart=False)
        ok("idempotent", rc2 == 0 and _rd(os.path.join(app, "mesh_bridge.py")) == patched)
        r = run([sys.executable, "-W", "error", "-c", "import sys; _f = open(sys.argv[1], encoding='utf-8'); _s = _f.read(); _f.close(); compile(_s, sys.argv[1], 'exec')", os.path.join(app, "mesh_bridge.py")])
        ok("Syntax python3 -W error", r[0] == 0, r[2].strip()[:200])
        ok("Block vor __main__", patched.rfind(BEGIN) < patched.rfind(MAIN_GUARD))
        ok("Basis unveraendert", patched.replace(HOOK.lstrip("\n"), "").count("def on_receive(") >= 1
           and orig_sha != sha256_file(os.path.join(app, "mesh_bridge.py")))

        # Modul laden und simulierte Pakete einspeisen
        code = r'''
import sys, json, time, threading, sqlite3, urllib.request
sys.path.insert(0, APP)
import mesh_bridge as mb
now = time.time()
base_calls = []
env_pkt = {"from": 2404935826, "to": 4294967295, "fromId": "!8f582892", "rxSnr": -9.5, "rxRssi": -100,
           "hopStart": 3, "hopLimit": 3, "decoded": {"portnum": "TELEMETRY_APP", "telemetry": {"time": int(now),
           "environmentMetrics": {"temperature": 2.4, "relativeHumidity": 91.0, "barometricPressure": 968.3,
           "gasResistance": 123456.0, "iaq": 42}}}}
dev_pkt = {"from": 2404935826, "fromId": "!8f582892", "rxSnr": -9.0, "rxRssi": -101, "hopStart": 3, "hopLimit": 2,
           "decoded": {"portnum": "TELEMETRY_APP", "telemetry": {"deviceMetrics": {"batteryLevel": 101,
           "voltage": 4.12, "channelUtilization": 7.3, "airUtilTx": 1.2, "uptimeSeconds": 86400}}}}
snake_pkt = {"from": 1234567, "rxSnr": 1.0, "rxRssi": -90, "decoded": {"portnum": 67, "telemetry": {
           "environment_metrics": {"temperature": 5.0, "relative_humidity": 80, "barometric_pressure": 1000.0}}}}
txt_pkt = {"fromId": "!aabbccdd", "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "ping"}}
for p in (env_pkt, dev_pkt, snake_pkt, txt_pkt, None, {"decoded": "kaputt"}):
    mb.on_receive(p, None)
mb._iface = type("I", (), {"nodes": {"!8f582892": {"user": {"id": "!8f582892", "longName": "FMG Forst \U0001f54a\ufe0f"},
     "deviceMetrics": {"batteryLevel": 100, "voltage": 4.15},
     "environmentMetrics": {"temperature": 2.0, "barometricPressure": 968.0}}}})()
from http.server import ThreadingHTTPServer
srv = ThreadingHTTPServer(("127.0.0.1", 0), mb.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
def get(p):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, p), timeout=10) as r:
        return r.status, json.loads(r.read().decode())
out = {"tel": get("/telemetry"), "filt": get("/telemetry?node=!8f582892&limit=1"), "health": get("/health")[0],
       "nf": get("/channels")[0]}
srv.shutdown()
con = sqlite3.connect(APP + "/lagezentrum.db")
out["rows"] = con.execute("SELECT node_id, node_name, kind, temp_c, pressure_hpa, qnh_hpa, gas_res, batt_pct, hops FROM mesh1_telemetry_log ORDER BY id").fetchall()
out["idx"] = [r[1] for r in con.execute("PRAGMA index_list(mesh1_telemetry_log)").fetchall()]
out["jm"] = con.execute("PRAGMA journal_mode").fetchone()[0]
con.close()
print("RESULT" + json.dumps(out, ensure_ascii=True))
'''.replace("APP", repr(app))
        r = run([sys.executable, "-W", "error::SyntaxWarning", "-c", code], timeout=60)
        line = [l for l in r[1].splitlines() if l.startswith("RESULT")]
        if r[0] != 0 or not line:
            ok("Modul-Lauf", False, (r[2] or r[1])[-600:])
        else:
            o = json.loads(line[-1][6:])
            rows = o["rows"]
            ok("nur TELEMETRY_APP gespeichert (3 Zeilen)", len(rows) == 3, str(rows))
            env = [x for x in rows if x[0] == "!8f582892" and x[2] == "env"]
            dev = [x for x in rows if x[0] == "!8f582892" and x[2] == "dev"]
            ok("env-Zeile Forst", len(env) == 1 and env[0][4] == 968.3 and env[0][6] == 123456.0 and env[0][8] == 0)
            qnh = env[0][5] if env else None
            exp = 968.3 * (1.0 - (0.0065 * 406.0) / (2.4 + 273.15 + 0.0065 * 406.0)) ** (-5.255)
            ok("QNH 406 m plausibel", qnh is not None and abs(qnh - exp) < 0.05 and 1010 < qnh < 1025,
               "p=968.3 hPa T=2.4 C -> QNH=%s (erwartet %.2f)" % (qnh, exp))
            ok("dev-Zeile Forst", len(dev) == 1 and dev[0][7] == 101 and dev[0][8] == 1)
            sn = [x for x in rows if x[0] != "!8f582892"]
            ok("snake_case + numerische from-ID", len(sn) == 1 and sn[0][0] == "!%08x" % 1234567 and sn[0][5] is None, str(sn))
            ok("Index vorhanden", "idx_mesh1_telemetry_node_ts" in o["idx"], str(o["idx"]))
            st, j = o["tel"]
            keys = ("ok", "marker", "forst_meta", "forst_latest_env", "forst_latest_dev", "forst_counts", "recent", "nodes_env_summary")
            ok("/telemetry Struktur", st == 200 and all(k in j for k in keys) and j["ok"] is True and j["marker"] == MARKER)
            ok("/telemetry Forst-Werte", j.get("forst_counts") == {"env": 1, "dev": 1, "total": 2}
               and (j.get("forst_latest_env") or {}).get("qnh_hpa") == qnh and (j.get("forst_latest_dev") or {}).get("voltage_v") == 4.12
               and j.get("forst_meta", {}).get("alt_m") == 406.0, json.dumps(j.get("forst_counts")))
            ok("/telemetry ts_berlin + Zusammenfassung", bool(j["recent"]) and "ts_berlin" in j["recent"][0]
               and len(j.get("nodes_env_summary") or []) == 2, j["recent"][0].get("ts_berlin") if j.get("recent") else "")
            ok("/telemetry node_cache", any(x.get("node_id") == "!8f582892" for x in j.get("node_cache") or []))
            st, jf = o["filt"]
            ok("Filter node+limit", st == 200 and len(jf["recent"]) == 1 and jf["recent"][0]["node_id"] == "!8f582892")
            ok("bestehende Endpunkte", o["health"] == 200 and o["nf"] == 200)
            globals()["_qnh"] = qnh
        # Rollback-Probe: alte layered Basis (t3) ebenfalls patchbar
        t3 = "/workspace/bridges/base/mesh_bridge.py"  # aeltere Layer-Basis (mesh1Fresh als Umhuellung am Dateiende)
        if os.path.isfile(t3):
            n3, ch3 = patch_text(_rd(t3))
            p3 = os.path.join(tmp, "t3_mesh_bridge.py")
            with open(p3, "w", encoding="utf-8") as f:
                f.write(n3)
            r = run([sys.executable, "-W", "error", "-c", "import sys; _f = open(sys.argv[1], encoding='utf-8'); _s = _f.read(); _f.close(); compile(_s, sys.argv[1], 'exec')", p3])
            ok("auch aeltere Layer-Basis (bridges/base) patchbar", ch3 and r[0] == 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    n_ok = sum(1 for _, c in results if c)
    print("SELFTEST %s: %d/%d%s" % (MARKER, n_ok, len(results),
          (", QNH-Beispiel=%s hPa" % globals().get("_qnh")) if globals().get("_qnh") else ""))
    return 0 if n_ok == len(results) else 1


def main():
    ap = argparse.ArgumentParser(description=MARKER)
    ap.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    ap.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--no-restart", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if os.geteuid() != 0 and os.path.abspath(a.app_dir) == DEFAULT_APP_DIR:
        print("Bitte mit sudo starten: sudo python3 %s" % os.path.basename(sys.argv[0]), file=sys.stderr)
        return 2
    return apply(os.path.abspath(a.app_dir), a.backup_root, restart=not a.no_restart)


if __name__ == "__main__":
    sys.exit(main())
