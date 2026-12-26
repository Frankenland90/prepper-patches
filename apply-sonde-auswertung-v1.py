#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonde-auswertung-v1.py
Repariert und erweitert die Wettersonden-Auswertung auf BND-Prepper (sonde-auswertung-v1):
- wetter_mos.py:
  * Chasemapper speed (Knoten) -> vel_h (m/s) / Wind (km/h)
  * freq als String ("402.700 MHz") per Regex -> freq_mhz (float)
  * fehlende Steigrate vel_v je Sonde aus dAlt/dt (2..180 s, -60..+25 m/s, EMA)
  * zuverlaessige Phasen (Aufstieg > 1,5 m/s, Burst, Abstieg < -1,0 m/s, Gelandet)
  * Aufstiegspunkte mit Temp + Wind wieder in _SONDEN_RAM / sonde_profil_cache -> /wetter & ADS-B
  * Abstiegspunkte fuer Burst/Landeprognose/Pushover, nicht im Aufstiegsprofil
- sonde_page.py:
  * refreshAll() (30 s) aktualisiert Live-Kachel, alle aktiven Sonden, Profil-Badge/Pills/Kennzahlen, Logbuch & Radar ohne Reload
  * Multi-Sonden-Ansicht (alle gleichzeitig aktiven Sonden im selben Rahmen, keine Kachel-in-Kachel, iPhone-sicher)
  * Aufstieg/Abstieg sauber per phase-Spalte getrennt, Abstiegsprofile ehrlich gekennzeichnet, Kurve auch bei nur Wind oder nur Temp
  * Profil-Auswahl-Pills bei mehreren Sonden (?serial=...)
  * Startplatz-Zuordnung nur bei Erstempfang < 8000 m und <= 45 km (sonst ehrlich unbekannt / Erstempfangshoehe)
- Prueft Ausgangs-Hashes, Backup unter /home/fmg/prepper-patch-backups/sonde-auswertung-v1-<TS>,
  atomares Schreiben, py_compile, Dienstneustart, HTTP- & Journal-Check (tb=0), bitgenauer Rollback,
  100 % idempotent, Fremdanker-Abbruch rc 2 ohne Backup, 0 literale HTML-Entities.
"""

import base64
import datetime
import gzip
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

PATCH_ID = "sonde-auswertung-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

BASE_WM_SHA = '025a203cbdc340edd1b651c4f677bd7b764bc9380ba1ae5137e87b59ee04f5be'
NEW_WM_SHA = 'e45675b3a066c093f7854fab99162f5cdebcf6cffedf7c16794f434a80de2a2e'
BASE_SP_SHA = '4ad8c4eb8b65b03f9f5d6cee248c28e6b7b2881bf4e39b7911ed0e1a9aae1e04'
NEW_SP_SHA = '9e7dc63e6f6f398c5a15702ee8dfbd3bf5f95f9ad5531802e9da261e545eb575'

WM_REPLACES = (
    ('        vel_v = _num(d.get("vel_v") if d.get("vel_v") is not None else (d.get("vs") if d.get("vs") is not None else d.get("climb")))\n        vel_h = _num(d.get("vel_h") if d.get("vel_h") is not None else d.get("hs"))\n        hdg = _num(d.get("heading") if d.get("heading") is not None else d.get("dir"))\n        temp = _num(d.get("temp"))\n        hum = _num(d.get("humidity") if d.get("humidity") is not None else d.get("hum"))\n        pres = _num(d.get("pressure") if d.get("pressure") is not None else d.get("pres"))\n        freq = _num(d.get("freq"))\n        if freq is not None and freq > 10000:\n            freq = round(freq / 1e6, 3)\n        if freq is not None and not (400.0 <= freq <= 406.5):\n            return None', '        vel_v = _num(d.get("vel_v") if d.get("vel_v") is not None else (d.get("vs") if d.get("vs") is not None else d.get("climb")))\n        vel_h = _num(d.get("vel_h") if d.get("vel_h") is not None else d.get("hs"))\n        if vel_h is None and d.get("speed") is not None:\n            # sonde-auswertung-v1: rdzTTGOsonde Chasemapper sendet speed in Knoten -> m/s\n            spd_kn = _num(d.get("speed"))\n            if spd_kn is not None and 0.0 <= spd_kn <= 450.0:\n                vel_h = round(spd_kn * 0.514444, 2)\n        hdg = _num(d.get("heading") if d.get("heading") is not None else d.get("dir"))\n        temp = _num(d.get("temp"))\n        hum = _num(d.get("humidity") if d.get("humidity") is not None else d.get("hum"))\n        pres = _num(d.get("pressure") if d.get("pressure") is not None else d.get("pres"))\n        f_raw = d.get("freq")\n        freq = _num(f_raw)\n        if freq is None and isinstance(f_raw, str):\n            # sonde-auswertung-v1: z. B. "402.700 MHz"\n            import re as _re\n            mf = _re.search(r"(\\d+(?:[.,]\\d+)?)", f_raw)\n            if mf:\n                freq = _num(mf.group(1).replace(",", "."))\n        if freq is not None and freq > 10000:\n            freq = round(freq / 1e6, 3)\n        if freq is not None and not (400.0 <= freq <= 406.5):\n            return None'),
    ('        if sd is None:\n            st_name, st_tag = _sonde_startort(pkt["lat"], pkt["lon"], pkt["typ"])\n            sd = {\n                "serial": sid, "id": sid, "typ": pkt["typ"], "freq_mhz": pkt["freq_mhz"],\n                "startort": st_name, "tag": st_tag, "max_alt_m": pkt["alt"], "max_alt": pkt["alt"],\n                "status": "Aufstieg" if pkt["vel_v"] > SONDE_STEIG_MIN else "Aktiv",\n                "first_ts": pkt["t"], "last_ts": pkt["t"], "letzte_t": pkt["t"],\n                "punkte": [], "nullgrad_m": None, "burst_ts": None,\n                "sent_rings": set(), "end_sent": False,\n                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,\n                "pkt_count": 0, "temp_pkt_count": 0, "wetter_genutzt": 0,\n            }\n            _SONDEN_RAM[sid] = sd\n        else:\n            if pkt["typ"] and "SGM" in pkt["typ"].upper():\n                sd["typ"] = pkt["typ"]\n                if not sd.get("tag"):\n                    sd["tag"] = "[MILITÄR / ÜBUNGSPLATZ]"\n            if pkt["freq_mhz"] is not None:\n                sd["freq_mhz"] = pkt["freq_mhz"]\n        sd["last_lat"], sd["last_lon"], sd["last_alt_m"] = pkt["lat"], pkt["lon"], pkt["alt"]\n        sd["last_vel_v"], sd["last_vel_h"], sd["last_heading"] = pkt["vel_v"], pkt["vel_h"], pkt["heading"]', '        if sd is None:\n            st_name, st_tag = _sonde_startort(pkt["lat"], pkt["lon"], pkt["typ"])\n            sd = {\n                "serial": sid, "id": sid, "typ": pkt["typ"], "freq_mhz": pkt["freq_mhz"],\n                "startort": st_name, "tag": st_tag, "max_alt_m": pkt["alt"], "max_alt": pkt["alt"],\n                "status": "Aufstieg" if (pkt.get("vel_known") and pkt["vel_v"] > 1.5) else "Aktiv",\n                "first_ts": pkt["t"], "last_ts": pkt["t"], "letzte_t": pkt["t"],\n                "punkte": [], "nullgrad_m": None, "burst_ts": None, "burst_alt_m": None,\n                "had_ascent": False,\n                "_vv_ref_ts": pkt["t"], "_vv_ref_alt": pkt["alt"],\n                "_vv_ema": pkt["vel_v"] if pkt.get("vel_known") else None,\n                "sent_rings": set(), "end_sent": False,\n                "land_lat": None, "land_lon": None, "land_dist_km": None, "land_bearing": None, "land_eta_s": None,\n                "pkt_count": 0, "temp_pkt_count": 0, "wetter_genutzt": 0,\n            }\n            _SONDEN_RAM[sid] = sd\n        else:\n            if pkt["typ"] and "SGM" in pkt["typ"].upper():\n                sd["typ"] = pkt["typ"]\n                if not sd.get("tag"):\n                    sd["tag"] = "[MILITÄR / ÜBUNGSPLATZ]"\n            if pkt["freq_mhz"] is not None:\n                sd["freq_mhz"] = pkt["freq_mhz"]\n            # sonde-auswertung-v1: fehlende Steigrate aus dAlt/dt (2..180 s) mit EMA berechnen\n            if not pkt.get("vel_known"):\n                ref_ts = _num(sd.get("_vv_ref_ts"))\n                ref_alt = _num(sd.get("_vv_ref_alt"))\n                if ref_ts is None or ref_alt is None:\n                    sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                else:\n                    dt = pkt["t"] - ref_ts\n                    if 2.0 <= dt <= 180.0:\n                        raw_vv = max(-60.0, min(25.0, (pkt["alt"] - ref_alt) / dt))\n                        prev_ema = _num(sd.get("_vv_ema"))\n                        ema = raw_vv if prev_ema is None else (0.45 * raw_vv + 0.55 * prev_ema)\n                        sd["_vv_ema"] = ema\n                        sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                        pkt["vel_v"] = round(ema, 2)\n                        pkt["vel_known"] = True\n                    elif 0.0 <= dt < 2.0:\n                        prev_ema = _num(sd.get("_vv_ema"))\n                        if prev_ema is not None:\n                            pkt["vel_v"] = round(prev_ema, 2)\n                            pkt["vel_known"] = True\n                    else:\n                        sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                        if dt > 180.0:\n                            sd["_vv_ema"] = None\n            else:\n                sd["_vv_ref_ts"], sd["_vv_ref_alt"] = pkt["t"], pkt["alt"]\n                sd["_vv_ema"] = pkt["vel_v"]\n        sd["last_lat"], sd["last_lon"], sd["last_alt_m"] = pkt["lat"], pkt["lon"], pkt["alt"]\n        sd["last_vel_v"], sd["last_vel_h"], sd["last_heading"] = pkt["vel_v"], pkt["vel_h"], pkt["heading"]'),
    ('        # Aufstieg: Profil + Nullgradgrenze\n        if pkt["vel_v"] > SONDE_STEIG_MIN:\n            sd["status"] = "Aufstieg"\n            sd["punkte"].append({\n                "t": pkt["t"], "alt": pkt["alt"], "lat": pkt["lat"], "lon": pkt["lon"],\n                "temp": pkt["temp"], "hum": pkt["hum"], "pres": pkt["pres"],\n                "vel_h": pkt["vel_h"], "heading": pkt["heading"],\n            })\n            if len(sd["punkte"]) > SONDE_MAX_PUNKTE:\n                sd["punkte"] = sd["punkte"][-SONDE_MAX_PUNKTE:]\n            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])\n            profil_save = True\n        elif pkt["vel_v"] < 0.0:\n            # Abstieg / Burst\n            if sd.get("burst_ts") is None:\n                sd["burst_ts"] = pkt["t"]\n                profil_save = True\n                profil_force = True\n            sd["status"] = "Abstieg"', '        # Aufstieg: Profil + Nullgradgrenze (sonde-auswertung-v1: nur bei bekannter Steigrate > 1.5 m/s)\n        if pkt.get("vel_known") and pkt["vel_v"] > 1.5:\n            sd["status"] = "Aufstieg"\n            sd["had_ascent"] = True\n            sd["punkte"].append({\n                "t": pkt["t"], "alt": pkt["alt"], "lat": pkt["lat"], "lon": pkt["lon"],\n                "temp": pkt["temp"], "hum": pkt["hum"], "pres": pkt["pres"],\n                "vel_h": pkt["vel_h"], "heading": pkt["heading"],\n            })\n            if len(sd["punkte"]) > SONDE_MAX_PUNKTE:\n                sd["punkte"] = sd["punkte"][-SONDE_MAX_PUNKTE:]\n            sd["nullgrad_m"] = sonde_nullgrad(sd["punkte"])\n            profil_save = True\n        elif pkt.get("vel_known") and pkt["vel_v"] < -1.0:\n            # Abstieg / Burst (sonde-auswertung-v1: nicht ins Aufstiegsprofil mischen)\n            if sd.get("burst_ts") is None:\n                sd["burst_ts"] = pkt["t"]\n                if sd.get("had_ascent") and sd.get("max_alt_m"):\n                    sd["burst_alt_m"] = sd["max_alt_m"]\n                profil_save = True\n                profil_force = True\n            sd["status"] = "Abstieg"'),
)

NEW_SP_B64 = """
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
rJIIzqtVexUvq/YqvtJqvL5eoXckJSmL47XvwX8acvn4y+cQNcN6DkGAJ7DOTsYmwCK2sAmxyKkE+Sr24D8NJEafpnDk31MgaswC
Cv+dj5VxVwyU6q+vYYjXWvXpddM8tbCk4sTi/J1g0ZBTPWTiHXg1ugz3b7GQyj7wW643+rKqXDg94yNUJGnxOvWXX84vlJ2c0rk+
4kBVnDDAdNPa5JvYvosXt8riYpVLSgm8Xi7JgkI+6M/zPOEaA3ZVgMX52gc2JthAcW9QVwpIHkVpOpvSNnnYmHCzBubAG9SzsvKV
G38BrbZmwFtFf6y9gjJ0xgrkJ4ZHXbpsw3tUrclP2hebEXWrVZUKn6o2aOtEkk+xlTbcY+5dRN1woz4KhiyjoCcmB04XKiqT8Sl6
FZDEDOU9+M/g0SwiGrY8B7GhFjGJ0F2P+lJz5inLCI0IlrT6AYqo2lGsogkImFClufyNbFfOLxW/j9SjOfGnYY2DbBbQU6BclX7U
ThXbUt6P+PohQ0bWSF5s61QGTQmqdPQu5arFJ2l1WanwOz/nwm7d3dx65F7UzzGGqzg3uu29Io2fiyG1w0uil0jxeVFmEwOJTdZ7
McAJSfAD9Nz2BANkEOUy/12D8/bFk4muWoNZEbf67F8aqa5fSwFSPzKqQSkVe/1qdPQV3TrQQmkkqT6SVRDLiw7b1WWHRVkot/i8
k1Ydd8yaVa310wWVTE0vviNy67WUH4e4ijdV+bFQ5WqJpL79a3RNUZt0cbdI7Wey1HYkU9oyCG3YrsrilDukuaC9P7VIPPetbTnb
perRbjWA6UKFRK6fhfPUXEzmshF7TokDQsnydeJ8hq5SuBXJcXE3+pvj8vFsdaOaAE5Lx01yyZRnXhDZtnNhQVPnV4lFeWXRRwsP
b6zbxwWXRc1HH5ue5wNG0V5knC9OeFzPjKkFRuhODGOZuOtKLSnFHDe5A1shw7ClpO1ugxX6+BytLpVeDqiX/M181kNj7FKCuaUN
+hVipFmvxP5uvI+D/sJViQacbv2mif/+8stNE2N8cYlNarwYuSlWOIYwotkjfVyzyU22GpRZiC7zNNp3DbduqAnUJLXva+73XCB1
18npX/D+3avnyXQGYhOwJL00KsRd/T6YWapAW3/Ldij5wqPHe1q5Q8O+JKerYsZLvDyznK2BrEWBJ4qXR+U23EwuVDqGncxi+xd8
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
Zd8qpx365KoBAA==
"""

ENDPOINTS = ["/", "/sonde", "/wetter", "/api/sonde/full", "/api/sonde/tbeam_history"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _decode_sp():
    raw = gzip.decompress(base64.b64decode("".join(NEW_SP_B64.split())))
    if _sha(raw) != NEW_SP_SHA:
        raise RuntimeError("Eingebettete sonde_page.py Pruefsumme stimmt nicht")
    return raw


def _patch_wm(cur_bytes):
    text = cur_bytes.decode("utf-8")
    for idx, (old, new) in enumerate(WM_REPLACES, 1):
        cnt = text.count(old)
        if cnt != 1:
            raise ValueError("wetter_mos.py Anker %d nicht eindeutig (count=%d)" % (idx, cnt))
        text = text.replace(old, new, 1)
    out = text.encode("utf-8")
    if _sha(out) != NEW_WM_SHA:
        raise ValueError("wetter_mos.py Ziel-Hash weicht ab: %s" % _sha(out)[:16])
    return out


def plan_files(wm_cur, sp_cur):
    """Prueft beide Dateien vor jeder Aenderung. Gibt (wm_new_or_None, sp_new_or_None) zurueck oder wirft ValueError (rc 2)."""
    wm_sha = _sha(wm_cur)
    sp_sha = _sha(sp_cur)

    if wm_sha == NEW_WM_SHA:
        wm_plan = None
    elif wm_sha == BASE_WM_SHA:
        wm_plan = _patch_wm(wm_cur)
    else:
        raise ValueError("wetter_mos.py entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
            wm_sha[:16], BASE_WM_SHA[:16], NEW_WM_SHA[:16]))

    if sp_sha == NEW_SP_SHA:
        sp_plan = None
    elif sp_sha == BASE_SP_SHA:
        sp_plan = _decode_sp()
    else:
        raise ValueError("sonde_page.py entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
            sp_sha[:16], BASE_SP_SHA[:16], NEW_SP_SHA[:16]))

    return wm_plan, sp_plan


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _read_port(app_dir):
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            for line in open(cfg, "r", encoding="utf-8", errors="replace"):
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)\b", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535:
                        return p
    except Exception:
        pass
    return 5000


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _journal_lines(service, since_ts):
    try:
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "200"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "").splitlines()
    except Exception:
        return []


def _journal_tracebacks(service, since_ts):
    return sum(1 for ln in _journal_lines(service, since_ts) if "Traceback (most recent call last)" in ln)


def _journal_tail(service, since_ts, lines=10):
    raw = _journal_lines(service, since_ts)
    cleaned = [re.sub(r"[\x00-\x08\x0b-\x1f]", "", ln)[:220] for ln in raw if ln.strip()]
    return "\n".join(cleaned[-lines:])


def _wait_and_verify(port):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            if (st_r.stdout or "").strip() in ("failed",):
                return False, "Dienst %s failed" % SERVICE_NAME, {}
        except Exception:
            pass
        try:
            code, body = _http_get(base + "/sonde", timeout=5)
            if code == 200 and 'id="sbLoading"' not in body:
                boot_ok = True
                break
        except Exception:
            pass
        time.sleep(1.5)
    if not boot_ok:
        return False, "Dashboard-Boot-Timeout auf Port %d" % port, {}
    results = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=15)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/sonde":
                if 'id="spLiveBody"' not in body or 'id="spProfBadge"' not in body or 'id="spProfPills"' not in body:
                    return False, "/sonde ohne neue Auswertungs-Elemente", results
            if ep == "/api/sonde/full":
                try:
                    j = json.loads(body)
                except Exception:
                    return False, "/api/sonde/full kein JSON", results
                if not isinstance(j, dict) or not j.get("ok") or "active_sondes" not in j:
                    return False, "/api/sonde/full ohne active_sondes", results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    return True, "OK", results


def _rollback(backup_dir, targets):
    for name, path in targets:
        try:
            bpath = os.path.join(backup_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=False)
        except Exception:
            pass


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        wm_path = os.path.join(app_dir, "wetter_mos.py")
        sp_path = os.path.join(app_dir, "sonde_page.py")
        for p in (wm_path, sp_path):
            if not os.path.isfile(p):
                print("FEHLER: Datei fehlt: %s" % p, file=sys.stderr)
                return 2

        try:
            wm_cur = open(wm_path, "rb").read()
            sp_cur = open(sp_path, "rb").read()
            wm_new, sp_new = plan_files(wm_cur, sp_cur)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        ch_wm = 1 if wm_new is not None else 0
        ch_sp = 1 if sp_new is not None else 0
        if ch_wm == 0 and ch_sp == 0:
            print("OK %s: port=%d, changes=wetter_mos:0,sonde_page:0 (bereits aktuell)" % (PATCH_ID, port))
            return 0

        # Vorab py_compile auf Temp-Dateien
        try:
            with tempfile.TemporaryDirectory(prefix="sa-chk-") as td:
                for name, data in (("wetter_mos.py", wm_new), ("sonde_page.py", sp_new)):
                    if data is None:
                        continue
                    tp = os.path.join(td, name)
                    open(tp, "wb").write(data)
                    r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True)
                    if r.returncode != 0:
                        print("ABBRUCH (py_compile %s): %s" % (name, r.stderr.strip()), file=sys.stderr)
                        return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1

        ts_lbl = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_lbl))
        targets = []
        if wm_new is not None:
            targets.append(("wetter_mos.py", wm_path))
        if sp_new is not None:
            targets.append(("sonde_page.py", sp_path))
        meta = {}
        try:
            os.makedirs(backup_dir, exist_ok=True)
            for name, path in targets:
                st = os.stat(path)
                meta[name] = (st.st_mode & 0o777, st.st_uid, st.st_gid)
                shutil.copy2(path, os.path.join(backup_dir, name))
        except Exception as exc:
            print("ABBRUCH (Backup): %s" % exc, file=sys.stderr)
            return 1

        since_ts = time.time() - 1
        try:
            fu, fg = _fmg_ids()
            for name, path, data, want_sha in (
                ("wetter_mos.py", wm_path, wm_new, NEW_WM_SHA),
                ("sonde_page.py", sp_path, sp_new, NEW_SP_SHA),
            ):
                if data is None:
                    continue
                mode, suid, sgid = meta[name]
                uid = suid if suid != 0 or fu is None else fu
                gid = sgid if sgid != 0 or fg is None else fg
                _atomic_write(path, data, mode=mode, uid=uid, gid=gid)
                if _sha(open(path, "rb").read()) != want_sha:
                    raise RuntimeError("%s weicht nach Schreiben vom Zielstand ab" % name)

            if not SKIP_SYSTEMD:
                subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=True)
                ok, reason, http_res = _wait_and_verify(port)
                tb = _journal_tracebacks(SERVICE_NAME, since_ts)
                if ok and tb > 0:
                    ok, reason = False, "tb=%d im Journal" % tb
                if not ok:
                    tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                    print("ROLLBACK (%s) aus %s ..." % (reason, backup_dir), file=sys.stderr)
                    if tail:
                        print(tail, file=sys.stderr)
                    _rollback(backup_dir, targets)
                    return 1
                try:
                    st_active = (subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5).stdout or "").strip()
                except Exception:
                    st_active = "?"
                http_s = "/".join("%s:%d" % (k, v) for k, v in http_res.items())
                print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=wetter_mos:%d,sonde_page:%d, backup=%s" % (
                    PATCH_ID, port, SERVICE_NAME, st_active, http_s, tb, ch_wm, ch_sp, backup_dir))
            else:
                print("OK %s: port=%d, systemd=skipped, changes=wetter_mos:%d,sonde_page:%d, backup=%s" % (
                    PATCH_ID, port, ch_wm, ch_sp, backup_dir))
            return 0
        except Exception as exc:
            tail = _journal_tail(SERVICE_NAME, since_ts, lines=10) if not SKIP_SYSTEMD else ""
            print("ROLLBACK (%s: %s) aus %s ..." % (type(exc).__name__, exc, backup_dir), file=sys.stderr)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, targets)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
