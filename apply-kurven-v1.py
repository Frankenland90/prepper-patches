#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotenter Installer kurven-v1: Pegel-Preload/Persist/API, Energie-Kaltstart, ADS-B-Offline, Freq/Ping-Persist/Gap/Reload, Platzhalter, SyntaxWarning-Fix."""
import datetime
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

PATCH_ID = "kurven-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "150"))
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"

DASH_BASE = "6aebbaf3e6a5f4ce"
DASH_TARGET = "e68c85fd97eb15a9"
LAGE_BASE = "7974c0e1fd3ddaa0"
LAGE_TARGET = "9799c376b53b01fe"
FC_BASE = "58b7f067e21747d9"
FC_TARGET = "88fdb795ce36ca0c"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sha16(data):
    return sha(data)[:16]


def run_cmd(cmd, timeout=90):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        if p.returncode != 0:
            raise RuntimeError("%s -> %s %s" % (" ".join(cmd), p.returncode, (p.stdout or "")[-300:]))
        return (p.stdout or "").strip()
    except Exception:
        raise


def atomic_write(path, data, mode=0o644, uid=None, gid=None):
    path = Path(path)
    tmp = path.with_name(path.name + ".kurvenv1.tmp")
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, mode)
        if uid is not None and gid is not None:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def compile_python_strict(path):
    """Kompiliert mit python -W error::SyntaxWarning -m py_compile."""
    try:
        p = subprocess.run(
            [sys.executable, "-W", "error::SyntaxWarning", "-m", "py_compile", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )
        if p.returncode != 0:
            raise RuntimeError("Compile/SyntaxWarning %s: %s" % (Path(path).name, (p.stdout or "").strip()[-300:]))
    except Exception:
        raise


def detect_port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", txt, re.M)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 65535 and val not in (8000, 8080):
                    return val
    except Exception:
        pass
    return 5000


def fetch_url(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.getcode(), raw.decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return exc.code, raw.decode("utf-8", errors="replace"), str(exc)
    except Exception as exc:
        return 0, "", "%s: %s" % (type(exc).__name__, exc)


def rep_once(src, old, new, label):
    n = src.count(old)
    if n != 1:
        raise RuntimeError(f"{label}: expected 1 match, got {n}")
    return src.replace(old, new, 1)


def patch_dashboard(src):
    # 1) freq_loop: append ts + throttled save
    src = rep_once(
        src,
        'freq_history.append({"t": now().strftime("%H:%M"), "v": f["value"]})',
        'freq_history.append({"t": now().strftime("%H:%M"), "v": f["value"], "ts": int(time.time())})  # kurvenV1',
        "freq_loop freq_history ts",
    )
    src = rep_once(
        src,
        'ping_history.append({"t": now().strftime("%H:%M"), "v": p})',
        'ping_history.append({"t": now().strftime("%H:%M"), "v": p, "ts": int(time.time())})  # kurvenV1',
        "freq_loop ping_history ts",
    )
    src = rep_once(
        src,
        '                _PERF_PING_T[0] = time.monotonic()  # perfKeep: Zeitstempel der Messung',
        '                _PERF_PING_T[0] = time.monotonic()  # perfKeep: Zeitstempel der Messung\n                try:\n                    _kurven_freq_ping_save_throttled()\n                except Exception:\n                    pass',
        "freq_loop throttled save",
    )

    # 2) update_all: preload full pegel series in separate store (leave data_store["pegel"] untouched!)
    src = rep_once(
        src,
        '        "last_full_update": now(),\n        "next_update": now() + timedelta(seconds=UPDATE_INTERVAL)\n    }',
        '        "last_full_update": now(),\n        "next_update": now() + timedelta(seconds=UPDATE_INTERVAL)\n    }\n    try:\n        _kurven_pegel_refresh_sync(source="update_all")  # kurvenV1: Voll-Serien vorladen, data_store[pegel] unveraendert\n    except Exception as _kpe:\n        print("kurvenV1 pegel preload:", _kpe)',
        "update_all pegel preload",
    )

    # 3) fetch_adsb: keep last state & load adsb_history.json even when feeder is offline/timeout
    src = rep_once(
        src,
        '''        out["hist_t"] = [p.get("t") for p in hist]
        out["hist_fresh"] = [p.get("fresh") for p in hist]
        out["hist_pos"] = [p.get("pos") for p in hist]
        out["hist_mil"] = [p.get("mil") or 0 for p in hist]
    except Exception as e:
        print("ADSB-Fehler:", e)
        out["feeder"] = "offline"
        out["verdict"] = "Feeder nicht erreichbar"
        out["verdict_color"] = "#ef4444"
    return out''',
        '''        out["hist_t"] = [p.get("t") for p in hist]
        out["hist_fresh"] = [p.get("fresh") for p in hist]
        out["hist_pos"] = [p.get("pos") for p in hist]
        out["hist_mil"] = [p.get("mil") or 0 for p in hist]
        try:
            _KURVEN_ADSB_LAST["data"] = dict(out)  # kurvenV1
        except Exception:
            pass
    except Exception as e:
        print("ADSB-Fehler:", e)
        out["feeder"] = "offline"
        out["verdict"] = "Feeder nicht erreichbar"
        out["verdict_color"] = "#ef4444"
        try:
            _kurven_adsb_fill_offline(hist_path, out)  # kurvenV1: 14d-Verlauf trotz Feeder-Ausfall zeigen
        except Exception as _ae2:
            print("ADSB-Offline-Hist:", _ae2)
    return out''',
        "fetch_adsb offline fallback",
    )

    # 4) _page_stability_defaults: populate histories from deques + gaps + strom boot cache + safe energy defaults
    src = rep_once(
        src,
        '''    for k in ("freq_history", "ping_history", "diesel_history", "oil_history", "outage_history"):
        if k not in out or out[k] is None:
            out[k] = []''',
        '''    # kurvenV1: geladene Verlaeufe sofort nach Kaltstart liefern statt leerer Listen
    try:
        _fh = out.get("freq_history") if out.get("freq_history") else list(freq_history)
        out["freq_history"] = _kurven_with_gaps(_fh)
    except Exception:
        out.setdefault("freq_history", [])
    try:
        _ph = out.get("ping_history") if out.get("ping_history") else list(ping_history)
        out["ping_history"] = _kurven_with_gaps(_ph)
    except Exception:
        out.setdefault("ping_history", [])
    for _k, _dq in (("diesel_history", diesel_history), ("oil_history", oil_history), ("outage_history", outage_history)):
        try:
            if not out.get(_k):
                out[_k] = list(_dq)
        except Exception:
            out.setdefault(_k, [])
    try:
        _st_slot = out.get("strom")
        _st_has = isinstance(_st_slot, dict) and isinstance(_st_slot.get("value"), dict) and bool(_st_slot["value"].get("series"))
        if not _st_has and _KURVEN_STROM_CACHE.get("slot"):
            out["strom"] = _KURVEN_STROM_CACHE["slot"]
    except Exception:
        pass
    for _ek, _edef in (
        ("rohoel", {"value": {"brent": None, "wti": None}, "updated": "", "color": "#94a3b8"}),
        ("kraftstoff", {"value": {"diesel": None, "e5": None, "e10": None}, "updated": "", "color": "#94a3b8"}),
        ("stromausfall", {"value": {"count": None, "list": []}, "updated": "", "color": "#94a3b8"}),
        ("strom", {"value": {"current": None, "series": []}, "updated": "", "color": "#94a3b8"}),
        ("metalle", {"value": {}, "updated": "", "color": "#94a3b8"}),
        ("gas", {"value": {}, "updated": "", "color": "#94a3b8"}),
        ("lng", {"value": {}, "updated": "", "color": "#94a3b8"}),
        ("lng_term", {"value": {}, "updated": "", "color": "#94a3b8"}),
        ("mix", {"value": {}, "updated": "", "color": "#94a3b8"}),
        ("load", {"value": {}, "updated": "", "color": "#94a3b8"}),
    ):
        if _ek not in out or not isinstance(out.get(_ek), dict):
            out[_ek] = dict(_edef)''',
        "_page_stability_defaults cold start histories",
    )

    # 5) Main kurvenV1 block right before if __name__ == "__main__":
    kurven_block = r'''

# ===== kurvenV1 : Pegel-Preload/Persist/API, Strom-Bootload, ADS-B-Offline-Hist, Freq/Ping-Persist/Gap/API =====
import atexit as _kv_atexit

_KV_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PEGEL_SERIES_CACHE_FILE = os.path.join(_KV_BASE_DIR, "pegel_series_cache.json")
LIVE_HIST_FILE = os.path.join(_KV_BASE_DIR, "freq_ping_history.json")
_KV_GAP_SECS = 900  # 15 Min -> sichtbare Luecke (null-Punkt) statt verbundener Linie
_KV_LIVE_SAVE_INTERVAL = 300.0  # hoechstens alle 5 Min auf Disk schreiben

_KURVEN_PEGEL_LOCK = threading.Lock()
_KURVEN_PEGEL = {
    "items": [],
    "updated": "",
    "ts": 0.0,
    "source": "",
    "loading": False,
    "last_err": "",
    "fail_mono": 0.0,
}
_KURVEN_STROM_CACHE = {"slot": None}
_KURVEN_ADSB_LAST = {"data": None}
_KURVEN_LIVE_LOCK = threading.Lock()
_KURVEN_LIVE_LAST_SAVE = [0.0]


def _kurven_atomic_write_json(path, payload, mode=0o600):
    tmp = str(path) + ".kv.tmp"
    fd = None
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        try:
            os.chmod(tmp, mode)
        except Exception:
            pass
        os.replace(tmp, path)
        return True
    except Exception as e:
        print("kurvenV1 write", path, e)
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass
        return False


def _kurven_pegel_canonical_stations():
    try:
        sts = PEGEL_STATIONS
        if isinstance(sts, list) and sts:
            return [dict(x) for x in sts if isinstance(x, dict)]
    except Exception:
        pass
    return [
        {
            "id": "24228009", "name": "Schnaittach", "slug": "schnaittach-markt-24228009",
            "y_min": 100, "y_max": 300,
            "lines": [{"cm": 260, "color": "#eab308", "label": "HQh"}, {"cm": 290, "color": "#ef4444", "label": "HQ100"}],
        },
        {
            "id": "24224008", "name": "Lauf / Pegnitz", "slug": "lauf-24224008",
            "y_min": 120, "y_max": 620,
            "lines": [
                {"cm": 420, "color": "#eab308", "label": "MS1"},
                {"cm": 480, "color": "#f97316", "label": "MS2"},
                {"cm": 520, "color": "#ef4444", "label": "MS3"},
                {"cm": 580, "color": "#991b1b", "label": "MS4"},
            ],
        },
    ]


def _kurven_pegel_empty_items():
    out = []
    for st in _kurven_pegel_canonical_stations():
        d = dict(st)
        d.update({"cm": None, "unit": "cm", "when": "", "series": [], "median": None})
        out.append(d)
    return out


def _kurven_pegel_item_valid(it):
    return (
        isinstance(it, dict)
        and bool(it.get("id"))
        and isinstance(it.get("series"), list)
        and len(it.get("series")) > 0
        and it.get("cm") is not None
    )


def _kurven_pegel_valid(items):
    return isinstance(items, list) and any(_kurven_pegel_item_valid(x) for x in items)


def _kurven_pegel_normalize(items, prev_items=None):
    """Bringt Stationen in kanonische Reihenfolge (Schnaittach 24228009, Lauf 24224008) und behaelt je Station letzten guten Stand."""
    by_id = {}
    if isinstance(prev_items, list):
        for p in prev_items:
            if _kurven_pegel_item_valid(p):
                by_id[str(p.get("id"))] = dict(p)
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and it.get("id") is not None:
                sid = str(it.get("id"))
                if _kurven_pegel_item_valid(it):
                    by_id[sid] = dict(it)
                elif sid not in by_id:
                    by_id[sid] = dict(it)
    out = []
    for st in _kurven_pegel_canonical_stations():
        sid = str(st.get("id"))
        base = dict(st)
        cur = by_id.get(sid)
        if isinstance(cur, dict):
            merged = dict(base)
            merged.update(cur)
            merged["id"] = sid
            merged["name"] = base.get("name") or merged.get("name") or sid
            merged["y_min"] = base.get("y_min", 100)
            merged["y_max"] = base.get("y_max", 300)
            merged["lines"] = base.get("lines", [])
            if not isinstance(merged.get("series"), list):
                merged["series"] = []
            out.append(merged)
        else:
            base.update({"cm": None, "unit": "cm", "when": "", "series": [], "median": None})
            out.append(base)
    return out


def _kurven_pegel_load():
    try:
        if not os.path.exists(PEGEL_SERIES_CACHE_FILE):
            return False
        with open(PEGEL_SERIES_CACHE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return False
        items = raw.get("items")
        if not _kurven_pegel_valid(items):
            return False
        norm = _kurven_pegel_normalize(items)
        upd = str(raw.get("updated") or "")
        ts = float(raw.get("ts") or 0.0)
        with _KURVEN_PEGEL_LOCK:
            _KURVEN_PEGEL["items"] = norm
            _KURVEN_PEGEL["updated"] = upd
            _KURVEN_PEGEL["ts"] = ts
            _KURVEN_PEGEL["source"] = "disk"
        try:
            _PC["pg_items"], _PC["pg_upd"] = norm, upd
        except Exception:
            pass
        return True
    except Exception as e:
        print("kurvenV1 pegel load:", e)
        return False


def _kurven_pegel_store_and_save(items, upd, source):
    try:
        if not _kurven_pegel_valid(items):
            return False
        now_ts = time.time()
        with _KURVEN_PEGEL_LOCK:
            merged = _kurven_pegel_normalize(items, _KURVEN_PEGEL.get("items"))
            _KURVEN_PEGEL["items"] = merged
            _KURVEN_PEGEL["updated"] = upd
            _KURVEN_PEGEL["ts"] = now_ts
            _KURVEN_PEGEL["source"] = source
            _KURVEN_PEGEL["last_err"] = ""
            _KURVEN_PEGEL["fail_mono"] = 0.0
        try:
            _PC["pg_items"], _PC["pg_upd"] = merged, upd
        except Exception:
            pass
        _kurven_atomic_write_json(
            PEGEL_SERIES_CACHE_FILE,
            {"items": merged, "updated": upd, "ts": now_ts, "source": source},
            mode=0o600,
        )
        return True
    except Exception as e:
        print("kurvenV1 pegel save:", e)
        return False


def _kurven_pegel_refresh_sync(source="bg"):
    try:
        with _KURVEN_PEGEL_LOCK:
            if _KURVEN_PEGEL["loading"]:
                return False
            _KURVEN_PEGEL["loading"] = True
        ok = False
        try:
            items = fetch_pegel()
            if isinstance(items, dict):
                items = [items]
            kept = isinstance(items, list) and any(isinstance(x, dict) and "_keepLastTs" in x for x in items)
            if _kurven_pegel_valid(items) and not kept:
                ok = _kurven_pegel_store_and_save(items, now_str(), source)
            else:
                with _KURVEN_PEGEL_LOCK:
                    _KURVEN_PEGEL["last_err"] = "GKD ohne Messwert"
                    _KURVEN_PEGEL["fail_mono"] = time.monotonic()
        except Exception as e:
            with _KURVEN_PEGEL_LOCK:
                _KURVEN_PEGEL["last_err"] = "%s: %s" % (type(e).__name__, str(e)[:100])
                _KURVEN_PEGEL["fail_mono"] = time.monotonic()
            print("kurvenV1 pegel fetch:", e)
        finally:
            with _KURVEN_PEGEL_LOCK:
                _KURVEN_PEGEL["loading"] = False
        return ok
    except Exception as e:
        print("kurvenV1 pegel sync:", e)
        return False


def _kurven_pegel_kick(force=False):
    try:
        with _KURVEN_PEGEL_LOCK:
            if _KURVEN_PEGEL["loading"]:
                return False
            fm = _KURVEN_PEGEL.get("fail_mono") or 0.0
            if not force and fm and (time.monotonic() - fm) < 30.0:
                return False
        threading.Thread(
            target=_kurven_pegel_refresh_sync,
            args=("bg",),
            name="kurvenPegelBg",
            daemon=True,
        ).start()
        return True
    except Exception as e:
        print("kurvenV1 pegel kick:", e)
        return False


def _kurven_pegel_snapshot():
    with _KURVEN_PEGEL_LOCK:
        items = list(_KURVEN_PEGEL.get("items") or [])
        upd = _KURVEN_PEGEL.get("updated") or ""
        ts = float(_KURVEN_PEGEL.get("ts") or 0.0)
        loading = bool(_KURVEN_PEGEL.get("loading"))
        err = _KURVEN_PEGEL.get("last_err") or ""
    age_s = int(max(0, time.time() - ts)) if ts > 0 else None
    has_data = _kurven_pegel_valid(items)
    if not items:
        items = _kurven_pegel_empty_items()
    stale = bool(age_s is not None and age_s > 600)
    return {
        "ok": has_data,
        "loading": loading,
        "updated": upd,
        "ts": ts,
        "age_s": age_s,
        "stale": stale,
        "items": items,
        "error": err,
    }


def _kurven_age_hint(age_s):
    try:
        if age_s is None or age_s < 1800:
            return ""
        mins = int(age_s // 60)
        if mins < 120:
            return "Stand vor %d Min." % mins
        hrs = int(round(age_s / 3600.0))
        return "Stand vor %d Std." % hrs
    except Exception:
        return ""


def _kurven_page_pegel():
    """/pegel: liefert sofort Persistenz-/RAM-Serien (nie Kurzdaten) und laesst data_store['pegel'] fuer /umwelt unangetastet."""
    try:
        snap = _kurven_pegel_snapshot()
        if (not snap["ok"]) or snap["stale"]:
            _kurven_pegel_kick()
        col = "#94a3b8"
        try:
            c2 = stale_ts_color("pegel", snap["updated"])
            if c2:
                col = c2
        except Exception:
            pass
        ctx = _page_stability_defaults(data_store)
        ctx["pegel"] = {"value": snap["items"], "updated": snap["updated"], "color": col}
        ctx["pegel_age_s"] = snap["age_s"]
        ctx["pegel_age_hint"] = _kurven_age_hint(snap["age_s"])
        ctx["pegel_loading"] = snap["loading"] or (not snap["ok"])
        try:
            ctx["pegel_mesh_status"] = last_pegel_mesh_status
        except Exception:
            ctx["pegel_mesh_status"] = {"auto": None, "manual": None}
        return render_template_string(PAGE_PEGEL, **ctx)
    except Exception as e:
        print("kurvenV1 page_pegel:", e)
        return render_template_string(PAGE_PEGEL, **_page_stability_defaults(data_store))


@app.route("/api/pegel/series")
def api_pegel_series():
    try:
        snap = _kurven_pegel_snapshot()
        if (not snap["ok"]) or snap["stale"]:
            _kurven_pegel_kick()
            snap = _kurven_pegel_snapshot()
        snap["age_hint"] = _kurven_age_hint(snap["age_s"])
        return jsonify(snap)
    except Exception as e:
        return jsonify({"ok": False, "loading": False, "items": _kurven_pegel_empty_items(), "error": str(e)[:120]})


def _kurven_with_gaps(hist, gap_s=_KV_GAP_SECS):
    """Fuegt bei Zeitluecken > gap_s einen null-Punkt ein, damit Chart.js (spanGaps:false) sichtbar unterbricht."""
    try:
        if not isinstance(hist, list) or not hist:
            return []
        out = []
        prev_ts = None
        for pt in hist:
            if not isinstance(pt, dict):
                continue
            ts = pt.get("ts")
            try:
                ts_num = float(ts) if ts is not None else None
            except Exception:
                ts_num = None
            if prev_ts is not None and ts_num is not None and (ts_num - prev_ts) > gap_s:
                out.append({"t": "", "v": None, "gap": True})
            item = {"t": pt.get("t", ""), "v": pt.get("v")}
            if ts_num is not None:
                item["ts"] = int(ts_num)
            out.append(item)
            if ts_num is not None and pt.get("v") is not None:
                prev_ts = ts_num
        return out
    except Exception:
        return list(hist) if isinstance(hist, list) else []


def load_freq_ping_history():
    try:
        if not os.path.exists(LIVE_HIST_FILE):
            return False
        with open(LIVE_HIST_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return False
        loaded = False
        for key, dq in (("freq", freq_history), ("ping", ping_history)):
            arr = raw.get(key)
            if not isinstance(arr, list):
                continue
            dq.clear()
            for it in arr[-80:]:
                if not isinstance(it, dict) or it.get("v") is None:
                    continue
                try:
                    item = {"t": str(it.get("t") or ""), "v": float(it["v"])}
                    if it.get("ts") is not None:
                        item["ts"] = int(it["ts"])
                    dq.append(item)
                    loaded = True
                except Exception:
                    continue
        if len(ping_history) > 0 and data_store.get("ping") is None:
            data_store["ping"] = ping_history[-1]["v"]
        return loaded
    except Exception as e:
        print("kurvenV1 freq/ping load:", e)
        return False


def save_freq_ping_history(force=False):
    try:
        now_m = time.monotonic()
        with _KURVEN_LIVE_LOCK:
            if not force and (now_m - _KURVEN_LIVE_LAST_SAVE[0]) < _KV_LIVE_SAVE_INTERVAL:
                return False
            f_list = list(freq_history)[-80:]
            p_list = list(ping_history)[-80:]
            if not f_list and not p_list:
                return False
            _KURVEN_LIVE_LAST_SAVE[0] = now_m
        return _kurven_atomic_write_json(
            LIVE_HIST_FILE,
            {"freq": f_list, "ping": p_list, "saved_ts": int(time.time())},
            mode=0o600,
        )
    except Exception as e:
        print("kurvenV1 freq/ping save:", e)
        return False


def _kurven_freq_ping_save_throttled():
    return save_freq_ping_history(force=False)


_kv_atexit.register(save_freq_ping_history, True)


@app.route("/api/ping/history")
def api_ping_history():
    try:
        raw = list(ping_history)
        hist = _kurven_with_gaps(raw)
        last = raw[-1] if raw else {}
        val = data_store.get("ping")
        if val is None and last:
            val = last.get("v")
        return jsonify({
            "value": val,
            "t": last.get("t") or now().strftime("%H:%M"),
            "n": len(raw),
            "history": hist,
            "updated": now_str(),
        })
    except Exception as e:
        return jsonify({"value": None, "t": "", "n": 0, "history": [], "error": str(e)[:120]})


def load_strom_history():
    """Laedt strom_history.json direkt beim Start, damit /energie sofort Daten hat."""
    try:
        path = os.path.join(_KV_BASE_DIR, "strom_history.json")
        if not os.path.exists(path):
            return False
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        items = raw.get("strom") if isinstance(raw, dict) else raw
        if not isinstance(items, list) or not items:
            return False
        now_ts = int(time.time())
        lo = now_ts - 14 * 86400
        hi = now_ts + 36 * 3600
        out = []
        for it in items:
            if not isinstance(it, dict):
                continue
            try:
                ts = int(it["ts"])
                v = round(float(it["v"]), 2)
                if not (lo <= ts <= hi):
                    continue
                t = it.get("t") or datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")
                out.append({"t": str(t), "ts": ts, "v": v})
            except Exception:
                continue
        if not out:
            return False
        out.sort(key=lambda x: x["ts"])
        cur = None
        for pt in reversed(out):
            if pt["ts"] <= now_ts:
                cur = pt["v"]
                break
        if cur is None:
            cur = out[-1]["v"]
        slot = {
            "value": {"current": cur, "series": out, "count": len(out)},
            "updated": out[-1]["t"],
            "color": "#94a3b8",
        }
        _KURVEN_STROM_CACHE["slot"] = slot
        if "strom" not in data_store:
            data_store["strom"] = slot
        return True
    except Exception as e:
        print("kurvenV1 strom load:", e)
        return False


def _kurven_adsb_fill_offline(hist_path, out):
    """Laedt adsb_history.json (oder letzten RAM-Stand) auch wenn der tar1090-Feeder offline ist."""
    hist = []
    try:
        if os.path.exists(hist_path):
            with open(hist_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                hist = [p for p in raw if isinstance(p, dict)]
    except Exception as e:
        print("kurvenV1 adsb hist read:", e)
    if hist:
        out["hist_t"] = [p.get("t") for p in hist]
        out["hist_fresh"] = [p.get("fresh") for p in hist]
        out["hist_pos"] = [p.get("pos") for p in hist]
        out["hist_mil"] = [p.get("mil") or 0 for p in hist]
        try:
            mils = sorted([int(p.get("mil") or 0) for p in hist if p.get("mil") is not None])
            if len(mils) >= 8:
                out["mil_median"] = mils[len(mils) // 2]
        except Exception:
            pass
    prev = _KURVEN_ADSB_LAST.get("data")
    if isinstance(prev, dict):
        if not out.get("hist_t") and prev.get("hist_t"):
            for k in ("hist_t", "hist_fresh", "hist_pos", "hist_mil", "mil_median"):
                out[k] = prev.get(k)
        if prev.get("emerg_hist") and not out.get("emerg_hist"):
            out["emerg_hist"] = prev.get("emerg_hist")


def _kurven_install_routes():
    try:
        app.view_functions["page_pegel"] = _kurven_page_pegel
    except Exception as e:
        print("kurvenV1 route install:", e)


_kurven_install_routes()


def kurven_v1_boot():
    try:
        load_strom_history()
    except Exception as e:
        print("kurvenV1 boot strom:", e)
    try:
        load_freq_ping_history()
    except Exception as e:
        print("kurvenV1 boot freq/ping:", e)
    try:
        had = _kurven_pegel_load()
        snap = _kurven_pegel_snapshot()
        if (not had) or (not snap["ok"]) or snap["stale"]:
            _kurven_pegel_kick()
    except Exception as e:
        print("kurvenV1 boot pegel:", e)
# ===== /kurvenV1 =====

'''
    src = rep_once(
        src,
        '# ===== /auditFixesV1 =====\n\n\nif __name__ == "__main__":',
        '# ===== /auditFixesV1 =====' + kurven_block + 'if __name__ == "__main__":',
        "insert kurvenV1 block before __main__",
    )

    # 6) Call kurven_v1_boot() right before _sb_start_updates() in __main__
    src = rep_once(
        src,
        '    load_dwd_mesh_status()\n    _sb_start_updates()',
        '    load_dwd_mesh_status()\n    kurven_v1_boot()  # kurvenV1: Strom/Freq+Ping/Pegel-Cache vor erstem Voll-Update laden\n    _sb_start_updates()',
        "call kurven_v1_boot in __main__",
    )
    return src


def patch_lage_pages(src):
    # 1) Fix SyntaxWarning on line 1702 (byte-identical delivered JS!)
    src = rep_once(
        src,
        r'var m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);',
        r'var m = String(iso).match(/^(\\d{4})-(\\d{2})-(\\d{2})[T ](\\d{2}):(\\d{2})/);',
        "SyntaxWarning lage_pages:1702",
    )

    # 2) /adsb: calm one-line placeholder when adsbChart has no data yet
    src = rep_once(
        src,
        '<div style="height:160px"><canvas id="adsbChart"></canvas></div>',
        '<div style="height:160px;position:relative"><canvas id="adsbChart"></canvas><div id="adsbChartPh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.78rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "adsb placeholder html",
    )
    src = rep_once(
        src,
        '  const el = document.getElementById("adsbChart");\n  if (!el || !labels.length) return;',
        '  const el = document.getElementById("adsbChart");\n  const ph = document.getElementById("adsbChartPh");\n  if (!el || !labels.length) return;\n  if (ph) ph.style.display = "none";',
        "adsb placeholder hide",
    )

    # 3) / (Lage): placeholders for pingChart & freqChart, spanGaps:false, updatePing polling
    src = rep_once(
        src,
        '    <div class="chart-box"><canvas id="pingChart"></canvas></div>',
        '    <div class="chart-box" style="position:relative"><canvas id="pingChart"></canvas><div id="pingPh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.76rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "pingChart placeholder html",
    )
    src = rep_once(
        src,
        '    <div class="chart-box"><canvas id="freqChart"></canvas></div>',
        '    <div class="chart-box" style="position:relative"><canvas id="freqChart"></canvas><div id="freqPh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.76rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "freqChart placeholder html",
    )
    src = rep_once(
        src,
        '      borderWidth: 2, pointRadius: (values&&values.filter(v=>v!=null).length<4)?2:0, fill: true, tension: 0.3 /* pingChartFix */ }] },',
        '      borderWidth: 2, spanGaps: false, pointRadius: (values&&values.filter(v=>v!=null).length<4)?2:0, fill: true, tension: 0.3 /* pingChartFix kurvenV1 */ }] },',
        "makeChart spanGaps false",
    )
    src = rep_once(
        src,
        '''let freqChart = makeChart('freqChart', freqHist.map(x=>x.t), freqHist.map(x=>x.v), '#22c55e', 49.85, 50.15, ' Hz');
let pingChart = makeChart('pingChart', pingHist.map(x=>x.t), pingHist.map(x=>x.v), '#3b82f6', 0, null, ' ms');
async function updateFreq() {
  try {
    const r = await fetch('/api/frequenz');
    const d = await r.json();
    document.getElementById('freq-value').textContent = (d.value ?? '–') + ' Hz';
    document.getElementById('freq-value').style.color = d.color;
    document.getElementById('freq-status').textContent = d.status;
    document.getElementById('freq-status').style.color = d.color;
    if (!d.kept) document.getElementById('freq-updated').textContent = d.updated; /* staleTs freqKeep */
    if (d.value != null && !d.kept && freqChart) {
      freqChart.data.labels.push(d.updated);
      freqChart.data.datasets[0].data.push(d.value);
      if (freqChart.data.labels.length > 30) {
        freqChart.data.labels.shift();
        freqChart.data.datasets[0].data.shift();
      }
      freqChart.update();
    }
  } catch(e) {}
}
updateFreq();
setInterval(updateFreq, 20000); /* asyncMini */''',
        '''let freqChart = makeChart('freqChart', freqHist.map(x=>x.t), freqHist.map(x=>x.v), '#22c55e', 49.85, 50.15, ' Hz');
let pingChart = makeChart('pingChart', pingHist.map(x=>x.t), pingHist.map(x=>x.v), '#3b82f6', 0, null, ' ms');
function _kvTogglePh(id, hasData){ try{ var el=document.getElementById(id); if(el) el.style.display=hasData?'none':'flex'; }catch(e){} }
_kvTogglePh('freqPh', freqHist.some(x=>x && x.v!=null));
_kvTogglePh('pingPh', pingHist.some(x=>x && x.v!=null));
async function updateFreq() {
  try {
    const r = await fetch('/api/frequenz');
    const d = await r.json();
    document.getElementById('freq-value').textContent = (d.value ?? '–') + ' Hz';
    document.getElementById('freq-value').style.color = d.color;
    document.getElementById('freq-status').textContent = d.status;
    document.getElementById('freq-status').style.color = d.color;
    if (!d.kept) document.getElementById('freq-updated').textContent = d.updated; /* staleTs freqKeep */
    if (d.value != null && !d.kept && freqChart) {
      freqChart.data.labels.push(d.updated);
      freqChart.data.datasets[0].data.push(d.value);
      if (freqChart.data.labels.length > 85) {
        freqChart.data.labels.shift();
        freqChart.data.datasets[0].data.shift();
      }
      const fvals = freqChart.data.datasets[0].data.filter(v=>v!=null);
      if (fvals.length) {
        let fMin = Math.min(...fvals), fMax = Math.max(...fvals);
        if (fMin === fMax) { fMin -= 0.05; fMax += 0.05; }
        freqChart.options.scales.y.min = fMin;
        freqChart.options.scales.y.max = fMax;
      }
      _kvTogglePh('freqPh', fvals.length > 0);
      freqChart.update();
    }
  } catch(e) {}
}
async function updatePing() {
  try {
    const r = await fetch('/api/ping/history', {cache:'no-store'});
    const d = await r.json();
    if (d && d.value != null) {
      const pv = document.getElementById('ping-value');
      if (pv) pv.textContent = d.value;
    }
    const h = (d && Array.isArray(d.history)) ? d.history : [];
    const pvals = h.map(x=>x.v).filter(v=>v!=null);
    _kvTogglePh('pingPh', pvals.length > 0);
    if (pingChart && h.length) {
      pingChart.data.labels = h.map(x=>x.t);
      pingChart.data.datasets[0].data = h.map(x=>x.v);
      pingChart.data.datasets[0].pointRadius = pvals.length < 4 ? 2 : 0;
      if (pvals.length) {
        let pMin = Math.min(...pvals), pMax = Math.max(...pvals);
        if (pMin === pMax) { pMin = Math.max(0, pMin - 1); pMax += 1; }
        pingChart.options.scales.y.min = pMin;
        pingChart.options.scales.y.max = pMax;
      }
      pingChart.update();
    }
  } catch(e) {}
}
updateFreq();
updatePing();
setInterval(updatePing, 20000); /* kurvenV1 */
setInterval(updateFreq, 20000); /* asyncMini */''',
        "lage freq/ping JS reload + placeholders",
    )

    # 4) /energie: placeholders for stromLineChart, oilChart, dieselChart
    src = rep_once(
        src,
        '    <div class="chart-box"><canvas id="stromLineChart"></canvas></div>',
        '    <div class="chart-box" style="position:relative"><canvas id="stromLineChart"></canvas><div id="stromPh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.78rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "stromLineChart placeholder html",
    )
    src = rep_once(
        src,
        '    <div class="chart-box"><canvas id="oilChart"></canvas></div>',
        '    <div class="chart-box" style="position:relative"><canvas id="oilChart"></canvas><div id="oilPh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.78rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "oilChart placeholder html",
    )
    src = rep_once(
        src,
        '    <div class="chart-box"><canvas id="dieselChart"></canvas></div>',
        '    <div class="chart-box" style="position:relative"><canvas id="dieselChart"></canvas><div id="dieselPh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.78rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "dieselChart placeholder html",
    )
    src = rep_once(
        src,
        "  const canvas = document.getElementById('stromLineChart');\n  if (!canvas || !vals.length) return;",
        "  const canvas = document.getElementById('stromLineChart');\n  const ph = document.getElementById('stromPh');\n  if (!canvas || !vals.length) return;\n  if (ph) ph.style.display = 'none';",
        "stromLineChart placeholder hide",
    )
    src = rep_once(
        src,
        '  const vals = oilHist.map(x=>x.v).filter(v=>v!=null);',
        "  const vals = oilHist.map(x=>x.v).filter(v=>v!=null);\n  try { const _oph = document.getElementById('oilPh'); if (_oph && vals.length) _oph.style.display = 'none'; } catch(e) {}",
        "oilChart placeholder hide",
    )
    src = rep_once(
        src,
        '  const vals = dieselHist.map(x=>x.v).filter(v=>v!=null);',
        "  const vals = dieselHist.map(x=>x.v).filter(v=>v!=null);\n  try { const _dph = document.getElementById('dieselPh'); if (_dph && vals.length) _dph.style.display = 'none'; } catch(e) {}",
        "dieselChart placeholder hide",
    )

    # 5) /lokale-energie: placeholder for outageChart
    src = rep_once(
        src,
        '    <div class="chart-box"><canvas id="outageChart"></canvas></div>',
        '    <div class="chart-box" style="position:relative"><canvas id="outageChart"></canvas><div id="outagePh" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:.78rem;pointer-events:none;text-align:center">Diagramm wird geladen…</div></div>',
        "outageChart placeholder html",
    )
    src = rep_once(
        src,
        "  const canvas = document.getElementById('outageChart');\n  if (canvas == null) return;",
        "  const canvas = document.getElementById('outageChart');\n  const _oph = document.getElementById('outagePh');\n  if (canvas == null || !vals.length) return;\n  if (_oph) _oph.style.display = 'none';",
        "outageChart placeholder hide",
    )

    # 6) /pegel: placeholder + age hint + browser polling via /api/pegel/series up to ~60s
    src = rep_once(
        src,
        '''.chartbox{height:120px;max-height:120px;position:relative}
</style>''',
        '''.chartbox{height:120px;max-height:120px;position:relative}
.chart-ph{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:0.78rem;text-align:center;padding:4px;pointer-events:none}
</style>''',
        "pegel chart-ph css",
    )
    src = rep_once(
        src,
        '''{% for g in glist %}
<div class="card">
  <div class="title">{{ g.name }} · {{ g.id }}</div>
  <div class="big">{% if g.cm is not none %}{{ g.cm }} cm{% else %}–{% endif %}</div>
  <div class="small">{{ g.when or "" }} · GKD{% if g.median is not none %} · Median {{ g.median }} cm{% endif %}</div>
  <div class="chartbox"><canvas id="pg{{ loop.index0 }}"></canvas></div>
  <div class="small">{% if g.id == "24228009" %}HQh 260 · HQ100 290{% else %}MS1 420 · MS2 480 · MS3 520 · MS4 580{% endif %}</div>
</div>
{% endfor %}''',
        '''{% for g in glist %}
<div class="card" data-pg-id="{{ g.id }}">
  <div class="title">{{ g.name }} · {{ g.id }}</div>
  <div class="big" id="pgVal{{ loop.index0 }}">{% if g.cm is not none %}{{ g.cm }} cm{% else %}–{% endif %}</div>
  <div class="small" id="pgMeta{{ loop.index0 }}">{{ g.when or "" }} · GKD{% if g.median is not none %} · Median {{ g.median }} cm{% endif %}{% if pegel_age_hint is defined and pegel_age_hint %} · {{ pegel_age_hint }}{% endif %}</div>
  <div class="chartbox"><canvas id="pg{{ loop.index0 }}"></canvas><div class="chart-ph" id="pgPh{{ loop.index0 }}">Diagramm wird geladen…</div></div>
  <div class="small">{% if g.id == "24228009" %}HQh 260 · HQ100 290{% else %}MS1 420 · MS2 480 · MS3 520 · MS4 580{% endif %}</div>
</div>
{% endfor %}''',
        "pegel card html + placeholder + age hint",
    )
    src = rep_once(
        src,
        '''<script>
const glist = {{ glist | default([]) | tojson }};
(glist||[]).forEach(function(g,i){
  var el=document.getElementById("pg"+i), s=g.series||[];
  if(!el||!s.length||!window.Chart) return;
  var ds=[{data:s.map(x=>x.v),borderColor:"#3b82f6",pointRadius:0,tension:0.15,fill:false,borderWidth:2}];
  if(g.median!=null) ds.push({data:s.map(_=>g.median),borderColor:"#94a3b8",pointRadius:0,borderDash:[4,4],borderWidth:1,fill:false});
  (g.lines||[]).forEach(function(ln){
    ds.push({data:s.map(_=>ln.cm),borderColor:ln.color||"#eab308",pointRadius:0,borderDash:[6,4],borderWidth:1,fill:false});
  });
  new Chart(el.getContext("2d"),{type:"line",
    data:{labels:s.map(x=>(x.t||"").slice(0,6)),datasets:ds},
    options:{responsive:true,maintainAspectRatio:false,animation:false,plugins:{legend:{display:false}},
      scales:{x:{ticks:{maxTicksLimit:8,color:"#64748b"}},
              y:{min:g.y_min||100,max:g.y_max||300,ticks:{color:"#64748b"}}}}});
});''',
        '''<script>
const glist = {{ glist | default([]) | tojson }};
const _pgCharts = {};
function _pgRender(items, ageHint){
  var allOk = Array.isArray(items) && items.length > 0;
  (items||[]).forEach(function(g,i){
    var el=document.getElementById("pg"+i), ph=document.getElementById("pgPh"+i);
    var valEl=document.getElementById("pgVal"+i), metaEl=document.getElementById("pgMeta"+i);
    var s=(g && Array.isArray(g.series)) ? g.series : [];
    if(valEl && g) valEl.textContent = (g.cm != null) ? (g.cm + " cm") : "–";
    if(metaEl && g){
      var parts = [(g.when || "") + " · GKD"];
      if(g.median != null) parts.push("Median " + g.median + " cm");
      if(ageHint) parts.push(ageHint);
      metaEl.textContent = parts.join(" · ");
    }
    if(!el || !s.length || !window.Chart){
      allOk = false;
      if(ph) ph.style.display = "flex";
      return;
    }
    if(ph) ph.style.display = "none";
    var ds=[{data:s.map(function(x){return x.v;}),borderColor:"#3b82f6",pointRadius:0,tension:0.15,fill:false,borderWidth:2}];
    if(g.median!=null) ds.push({data:s.map(function(){return g.median;}),borderColor:"#94a3b8",pointRadius:0,borderDash:[4,4],borderWidth:1,fill:false});
    (g.lines||[]).forEach(function(ln){
      ds.push({data:s.map(function(){return ln.cm;}),borderColor:ln.color||"#eab308",pointRadius:0,borderDash:[6,4],borderWidth:1,fill:false});
    });
    if(_pgCharts[i]){ try{ _pgCharts[i].destroy(); }catch(e){} }
    _pgCharts[i] = new Chart(el.getContext("2d"),{type:"line",
      data:{labels:s.map(function(x){return (x.t||"").slice(0,6);}),datasets:ds},
      options:{responsive:true,maintainAspectRatio:false,animation:false,plugins:{legend:{display:false}},
        scales:{x:{ticks:{maxTicksLimit:8,color:"#64748b"}},
                y:{min:g.y_min||100,max:g.y_max||300,ticks:{color:"#64748b"}}}}});
  });
  return allOk;
}
var _pgReady = _pgRender(glist, {{ (pegel_age_hint if pegel_age_hint is defined else "") | tojson }});
if(!_pgReady){
  var _pgTries = 0;
  var _pgTimer = setInterval(async function(){
    _pgTries++;
    try{
      var r = await fetch("/api/pegel/series", {cache:"no-store"});
      var d = await r.json();
      if(d && Array.isArray(d.items) && d.items.length){
        if(_pgRender(d.items, d.age_hint || "")){
          clearInterval(_pgTimer);
          return;
        }
      }
    }catch(e){}
    if(_pgTries >= 20){
      clearInterval(_pgTimer);
      (glist||[]).forEach(function(_,i){
        var ph=document.getElementById("pgPh"+i);
        if(ph && ph.style.display !== "none") ph.textContent = "Noch keine Verlaufsdaten";
      });
    }
  }, 3000);
}''',
        "pegel JS render + polling",
    )
    return src


def patch_fullcheck(src):
    out = src
    if 'DASH_SHA16="' + DASH_BASE + '"' in out:
        out = out.replace('DASH_SHA16="' + DASH_BASE + '"', 'DASH_SHA16="' + DASH_TARGET + '"', 1)
    old_lage = 'LAGE_SHA16="' + chr(36) + '{FC_LAGE_SHA16:-' + LAGE_BASE + '}"'
    new_lage = 'LAGE_SHA16="' + chr(36) + '{FC_LAGE_SHA16:-' + LAGE_TARGET + '}"'
    if old_lage in out:
        out = out.replace(old_lage, new_lage, 1)
    return out


def health_check():
    if os.environ.get("PREPPER_SKIP_HEALTH") == "1":
        return
    port = detect_port()
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + WAIT_S
    last_err = ""
    # Warten bis sysBoot/Server bereit ist (bis 150 s)
    while time.time() < deadline:
        code, body, err = fetch_url(base + "/api/ping/history", timeout=10)
        if code == 200 and '"history"' in body:
            break
        last_err = err or ("HTTP %s" % code)
        time.sleep(2.0)
    else:
        raise RuntimeError("Server/sysBoot nicht bereit nach %ds (%s)" % (int(WAIT_S), last_err))

    # Alle betroffenen Seiten + neue APIs pruefen
    for route in ("/", "/pegel", "/energie", "/lokale-energie", "/adsb", "/umwelt"):
        code, body, err = fetch_url(base + route, timeout=25)
        if code != 200 or len(body) < 200:
            raise RuntimeError("Healthcheck %s fehlgeschlagen: code=%s len=%d err=%s" % (route, code, len(body), err))
    for api_route in ("/api/pegel/series", "/api/ping/history"):
        code, body, err = fetch_url(base + api_route, timeout=15)
        if code != 200:
            raise RuntimeError("Healthcheck %s fehlgeschlagen: code=%s err=%s" % (api_route, code, err))
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("kein JSON-Objekt")
        except Exception as exc:
            raise RuntimeError("Healthcheck %s ungueltiges JSON: %s" % (api_route, exc))


def rollback(backup, originals, meta):
    errs = []
    for path, data in originals.items():
        try:
            m = meta[path]
            atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
            if Path(path).read_bytes() != data:
                errs.append("Verify-Rollback %s" % path)
        except Exception as exc:
            errs.append("%s: %s" % (path, exc))
    if not SKIP_SYSTEMD:
        try:
            run_cmd(["systemctl", "restart", DASH], timeout=90)
        except Exception as exc:
            errs.append("systemctl restart: %s" % exc)
    if errs:
        print("ROLLBACK-WARNUNG: " + "; ".join(errs), file=sys.stderr)
    else:
        print("Rollback erfolgreich aus %s" % backup, file=sys.stderr)


def main():
    lockfile = None
    try:
        BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
        lockpath = BACKUP_ROOT / (".%s.lock" % PATCH_ID)
        lockfile = open(lockpath, "w")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        dash_p = APP_DIR / "dashboard.py"
        lage_p = APP_DIR / "lage_pages.py"
        if not dash_p.is_file() or not lage_p.is_file():
            raise RuntimeError("dashboard.py oder lage_pages.py fehlt in %s" % APP_DIR)

        dash_orig = dash_p.read_bytes()
        lage_orig = lage_p.read_bytes()
        dash_h = sha16(dash_orig)
        lage_h = sha16(lage_orig)

        fc_orig = FULLCHECK.read_bytes() if FULLCHECK.is_file() else None
        fc_h = sha16(fc_orig) if fc_orig is not None else None

        # Idempotenz-Pruefung
        if dash_h == DASH_TARGET and lage_h == LAGE_TARGET:
            if fc_orig is None or fc_h == FC_TARGET:
                print("OK %s bereits installiert (dashboard=%s lage=%s)" % (PATCH_ID, dash_h, lage_h))
                return 0

        if dash_h != DASH_BASE:
            raise RuntimeError("Basis-Hash dashboard.py unerwartet: %s (erwartet %s)" % (dash_h, DASH_BASE))
        if lage_h != LAGE_BASE:
            raise RuntimeError("Basis-Hash lage_pages.py unerwartet: %s (erwartet %s)" % (lage_h, LAGE_BASE))

        dash_new = patch_dashboard(dash_orig.decode("utf-8")).encode("utf-8")
        lage_new = patch_lage_pages(lage_orig.decode("utf-8")).encode("utf-8")

        if sha16(dash_new) != DASH_TARGET:
            raise RuntimeError("Ziel-Hash dashboard.py weicht ab: %s != %s" % (sha16(dash_new), DASH_TARGET))
        if sha16(lage_new) != LAGE_TARGET:
            raise RuntimeError("Ziel-Hash lage_pages.py weicht ab: %s != %s" % (sha16(lage_new), LAGE_TARGET))

        originals = {str(dash_p): dash_orig, str(lage_p): lage_orig}
        planned = {str(dash_p): dash_new, str(lage_p): lage_new}

        if fc_orig is not None:
            fc_new = patch_fullcheck(fc_orig.decode("utf-8")).encode("utf-8")
            if fc_new != fc_orig:
                originals[str(FULLCHECK)] = fc_orig
                planned[str(FULLCHECK)] = fc_new

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUP_ROOT / ("%s-%s" % (PATCH_ID, stamp))
        backup.mkdir(parents=True, exist_ok=True)
        meta = {}
        for path, data in originals.items():
            st = os.stat(path)
            meta[path] = {"mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid}
            (backup / Path(path).name).write_bytes(data)

        try:
            for path, data in planned.items():
                m = meta[path]
                atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % path)
            compile_python_strict(dash_p)
            compile_python_strict(lage_p)
            if os.environ.get("PREPPER_FORCE_ROLLBACK_TEST") == "1":
                raise RuntimeError("simulierter Fehler fuer Rollback-Test")
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
            health_check()
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            print("dashboard.py sha16=%s" % sha16(dash_p.read_bytes()))
            print("lage_pages.py sha16=%s" % sha16(lage_p.read_bytes()))
            if FULLCHECK.is_file():
                print("fullcheck.sh sha16=%s" % sha16(FULLCHECK.read_bytes()))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(backup, originals, meta)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    finally:
        try:
            if lockfile is not None:
                lockfile.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
