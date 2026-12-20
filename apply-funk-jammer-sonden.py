#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-funk-jammer-sonden.py (Marker: funk-js-20261220)

Patch fuer BND-Prepper (/home/fmg/prepper-dashboard). Neustart mit sudo:

  1. /drohnen-Chronik: Jammer- und Stromausfall-Alarme als ein Zeitraum
     (Anfang, Ende, Dauer) plus ausgefallene Access Points.
  2. /funk T-Beam-Kachel: rollierender Drei-Zeiler der aktiven Sonde und
     Liste der letzten 10 Sonden.
  3. /funk Empfaenger: Schaltergruppen AN/AUTO/AUS nur ausblenden.
  4. /funk Kachel Steuerung nur ausblenden.

Aufruf:
  python3 apply-funk-jammer-sonden.py --selftest
  python3 apply-funk-jammer-sonden.py
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

MARKER = "funk-js-20261220"
BERLIN = ZoneInfo("Europe/Berlin")
DEFAULT_APP = "/home/fmg/prepper-dashboard"
DEFAULT_FULLCHECK = "/home/fmg/fullcheck.sh"
BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard.service"
ALFA_SERVICE = "prepper-alfa.service"

FILES = (
    "alfa_wlan.py",
    "drohnen_page.py",
    "wetter_mos.py",
    "tbeam_status.py",
    "dashboard.py",
)

# Anker, die im Ausgangsstand genau so vorkommen muessen.
ANCHORS = {
    "alfa_wlan.py": (
        'self.blackout_jammer_label = "Unauffaellig"',
        "def evaluate_blackout_jammer(",
        '"details_json": json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")),',
        '"SELECT id, ts_berlin, bucket, severity, event_type, summary "',
        '"privacy_note": "Nur aggregierte Zaehler, gesalzene Kurz-Hashes und eigene Heim-Tags; keine fremden Klartext-MACs/SSIDs.",',
    ),
    "drohnen_page.py": (
        'var evBody = document.getElementById("drWsEvents");',
        "dr-ev-msg",
    ),
    "wetter_mos.py": (
        "CREATE TABLE IF NOT EXISTS sonden_log (serial TEXT PRIMARY KEY, typ TEXT, freq_mhz REAL, startort TEXT, tag TEXT, max_alt_m REAL, status TEXT, ",
        "def _sonde_parse_packet(raw, now=None):",
        "def sonde_ingest_udp(raw, now=None, ehs_wind=None, base=None, db_path=None, push_opener=None):",
        '"vel_v": vel_v if vel_v is not None else 0.0,',
    ),
    "tbeam_status.py": (
        "def render_card_html(snap=None, now_ts=None):",
        "'<div class=\"tb-detail\">'",
        "def api_payload():",
        "def inject_into_funk_html(html_text, snap=None, now_ts=None):",
    ),
    "dashboard.py": (
        "#sdrUiCard .sl-sw{display:grid!important;grid-template-columns:repeat(3,minmax(0,1fr));width:100%!important;max-width:100%!important;margin-top:8px!important;border-radius:8px!important}",
        "function steuer(){var c=card('fuSteuer');place(c);",
    ),
}


def _sha256(path):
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


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path, text):
    tmp = path + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def restart_locked(now=None):
    now = now or datetime.now(BERLIN)
    m = now.minute
    return m >= 50 or m <= 4


def _need_anchors(name, text):
    missing = [a for a in ANCHORS[name] if a not in text]
    if missing:
        raise RuntimeError("%s: unerwarteter Ausgangszustand, Anker fehlt: %s" % (name, missing[0][:80]))


def _already(text):
    return MARKER in text


# ---------------------------------------------------------------------------
# alfa_wlan.py
# ---------------------------------------------------------------------------
ALFA_HELPERS = r'''
# ===== funk-js-20261220: Jammer-/Stromausfall-Zeitraum =====
def _bj_fmt_dauer(seconds):
    try:
        s = max(0, int(round(float(seconds))))
    except Exception:
        return "–"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return "%d h %d min" % (h, m)
    if m:
        return "%d min %d s" % (m, sec)
    return "%d s" % sec


def _bj_ap_label(engine, bssid):
    info = {}
    try:
        info = engine.baseline.get(bssid) or {}
    except Exception:
        info = {}
    ssid = str(info.get("ssid_tag") or "").strip() or "(versteckt)"
    bucket = str(info.get("bucket") or "neighbor")
    return {"ssid": ssid[:48], "bssid": str(bssid or ""), "bucket": bucket}


def export_details_redact(details_json, salt=""):
    """Export: fremde SSID/BSSID nicht im Klartext. Wirft nie."""
    try:
        d = json.loads(details_json or "{}")
    except Exception:
        return details_json
    if not isinstance(d, dict):
        return details_json
    aps = d.get("aps_down")
    if not isinstance(aps, list):
        return details_json
    out = []
    for ap in aps:
        if not isinstance(ap, dict):
            continue
        bucket = str(ap.get("bucket") or "")
        if bucket in ("home_bnd", "home_iot"):
            out.append({"ssid": ap.get("ssid") or "", "bssid": ap.get("bssid") or "", "bucket": bucket})
            continue
        raw = ("%s|%s|%s" % (salt, ap.get("bssid") or "", ap.get("ssid") or "")).encode("utf-8", "replace")
        tag = hashlib.sha256(raw).hexdigest()[:8]
        out.append({"ssid": "Nachbar", "bssid": "hash:" + tag, "bucket": bucket or "neighbor"})
    d = dict(d)
    d["aps_down"] = out
    try:
        return json.dumps(d, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return details_json
# ===== /funk-js-20261220 =====

'''

ALFA_EVAL_NEW = r'''    def evaluate_blackout_jammer(
        self,
        now_mono: float | None = None,
        now_dt: datetime.datetime | None = None,
        active_window_s: float = 90.0,
        baseline_window_s: float = 600.0,
    ) -> dict:
        """Blackout-vs.-Jammer-Kreuzcheck bei >= 60 % Einbruch der Baseline-APs."""
        if now_mono is None:
            now_mono = time.monotonic()
        if now_dt is None:
            now_dt = _now_berlin_dt()

        with self._lock:
            ref_2g = [k for k, (ts, b) in self._ap_last_mono.items() if b == "2g" and (now_mono - ts) <= baseline_window_s]
            act_2g = [k for k in ref_2g if (now_mono - self._ap_last_mono[k][0]) <= active_window_s]
            ref_all = [k for k, (ts, _) in self._ap_last_mono.items() if (now_mono - ts) <= baseline_window_s]
            act_all = [k for k in ref_all if (now_mono - self._ap_last_mono[k][0]) <= active_window_s]

            drop_2g = (1.0 - (len(act_2g) / len(ref_2g))) if len(ref_2g) >= 3 else 0.0
            drop_all = (1.0 - (len(act_all) / len(ref_all))) if len(ref_all) >= 3 else 0.0

            triggered = drop_2g >= 0.60 or drop_all >= 0.60
            band_label = "MULTIBAND" if drop_all >= 0.60 and len(ref_all) > len(ref_2g) else "2,4 GHz"
            if drop_2g >= drop_all:
                ref_use, act_use = ref_2g, set(act_2g)
            else:
                ref_use, act_use = ref_all, set(act_all)
            missing_keys = [k for k in ref_use if k not in act_use]

        if not triggered:
            self._bj_close_episode(now_dt)
            with self._lock:
                self.blackout_jammer_state = "normal"
                self.blackout_jammer_label = "Unauffaellig"
            return {"state": "normal", "label": "Unauffaellig", "drop_2g": round(drop_2g, 2), "drop_all": round(drop_all, 2)}

        if callable(self.power_status_fn):
            try:
                pwr = self.power_status_fn() or {}
            except Exception:
                pwr = {"grid_ok": True, "source": "fallback"}
        else:
            pwr = _default_power_status(self.app_dir, self.db_path)

        grid_ok = bool(pwr.get("grid_ok", True))
        kind = "blackout" if not grid_ok else "jammer"
        drop_pct = int(max(drop_2g, drop_all) * 100)
        with self._lock:
            if kind == "blackout":
                self.blackout_jammer_state = "blackout"
                self.blackout_jammer_label = "[STROMAUSFALL-PLAUSIBEL]"
            else:
                self.blackout_jammer_state = "jammer"
                self.blackout_jammer_label = f"[JAMMER-VERDACHT {band_label}]"
        self._bj_touch_episode(
            kind=kind,
            band_label=band_label,
            drop_pct=drop_pct,
            drop_2g=drop_2g,
            drop_all=drop_all,
            pwr=pwr,
            missing_keys=missing_keys,
            now_dt=now_dt,
        )
        return {
            "state": self.blackout_jammer_state,
            "label": self.blackout_jammer_label,
            "drop_2g": round(drop_2g, 2),
            "drop_all": round(drop_all, 2),
            "grid_ok": grid_ok,
        }

    def _bj_episode_summary(self, ep: dict) -> str:
        start = str(ep.get("start_ts") or "")
        end = str(ep.get("end_ts") or "")
        start_h = start[11:19] if len(start) >= 19 else start
        if ep.get("open"):
            span = "seit %s · laeuft · %s" % (start_h or "–", _bj_fmt_dauer(ep.get("dauer_s") or 0))
        else:
            end_h = end[11:19] if len(end) >= 19 else end
            span = "%s–%s · %s" % (start_h or "–", end_h or "–", _bj_fmt_dauer(ep.get("dauer_s") or 0))
        if ep.get("kind") == "blackout":
            head = "[STROMAUSFALL-PLAUSIBEL] AP-Einbruch %d %% bei fehlendem Netzstrom" % int(ep.get("drop_pct") or 0)
        else:
            head = "[JAMMER-VERDACHT %s] AP-Einbruch %d %% trotz Netzstrom" % (
                ep.get("band") or "2,4 GHz",
                int(ep.get("drop_pct") or 0),
            )
        aps = ep.get("aps_down") or []
        if aps:
            names = []
            for ap in aps[:12]:
                names.append("%s %s" % (ap.get("ssid") or "(versteckt)", ap.get("bssid") or ""))
            extra = "" if len(aps) <= 12 else " +" + str(len(aps) - 12)
            ap_txt = " · ausgefallen: " + ", ".join(names) + extra
        else:
            ap_txt = " · ausgefallene Access Points: keine Liste"
        return (head + " · " + span + ap_txt)[:240]

    def _bj_details(self, ep: dict) -> dict:
        return {
            "episode_id": ep.get("episode_id"),
            "kind": ep.get("kind"),
            "band": ep.get("band"),
            "drop_2g": ep.get("drop_2g"),
            "drop_all": ep.get("drop_all"),
            "drop_pct": ep.get("drop_pct"),
            "start_ts": ep.get("start_ts"),
            "end_ts": ep.get("end_ts"),
            "dauer_s": ep.get("dauer_s"),
            "open": bool(ep.get("open")),
            "aps_down": list(ep.get("aps_down") or []),
            "aps_known": True,
            "power": ep.get("power") or {},
        }

    def _bj_publish(self, ep: dict, now_dt: datetime.datetime, persist: bool = False) -> None:
        summary = self._bj_episode_summary(ep)
        details = self._bj_details(ep)
        ev = {
            "ts_berlin": ep.get("start_ts") or now_dt.isoformat(timespec="seconds"),
            "bucket": "home_bnd",
            "severity": "warn" if ep.get("kind") == "blackout" else "alarm",
            "event_type": "power_outage_plausible" if ep.get("kind") == "blackout" else "jammer_suspect",
            "summary": summary[:240],
            "details_json": json.dumps(details, ensure_ascii=False, separators=(",", ":")),
            "episode_id": ep.get("episode_id"),
        }
        replaced = False
        new_ram = collections.deque(maxlen=getattr(self._recent_events_ram, "maxlen", 30))
        for old in self._recent_events_ram:
            if old.get("episode_id") and old.get("episode_id") == ep.get("episode_id"):
                if not replaced:
                    new_ram.append(ev)
                    replaced = True
                continue
            new_ram.append(old)
        if not replaced:
            new_ram.appendleft(ev)
        self._recent_events_ram = new_ram
        if persist and self._bj_upsert_db(ev):
            ep["db_written"] = True
            ep["last_db_mono"] = time.monotonic()

    def _bj_upsert_db(self, ev: dict) -> bool:
        try:
            if not self.db_path:
                return False
            con = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                con.execute("PRAGMA busy_timeout=5000")
                row = None
                eid = ev.get("episode_id")
                if eid:
                    like = '%"episode_id":"' + str(eid).replace("%", "") + '"%'
                    row = con.execute(
                        "SELECT id FROM alfa_events WHERE details_json LIKE ? ORDER BY id DESC LIMIT 1",
                        (like,),
                    ).fetchone()
                with con:
                    if row:
                        con.execute(
                            "UPDATE alfa_events SET ts_berlin=?, bucket=?, severity=?, event_type=?, summary=?, details_json=? WHERE id=?",
                            (ev["ts_berlin"], ev["bucket"], ev["severity"], ev["event_type"], ev["summary"], ev["details_json"], row[0]),
                        )
                    else:
                        con.execute(
                            "INSERT INTO alfa_events (ts_berlin, bucket, severity, event_type, summary, details_json) VALUES (?,?,?,?,?,?)",
                            (ev["ts_berlin"], ev["bucket"], ev["severity"], ev["event_type"], ev["summary"], ev["details_json"]),
                        )
                return True
            finally:
                con.close()
        except Exception:
            return False

    def _bj_touch_episode(
        self,
        kind: str,
        band_label: str,
        drop_pct: int,
        drop_2g: float,
        drop_all: float,
        pwr: dict,
        missing_keys: list,
        now_dt: datetime.datetime,
    ) -> None:
        now_iso = now_dt.isoformat(timespec="seconds")
        ep = getattr(self, "_bj_episode", None)
        if ep and ep.get("open") and ep.get("kind") != kind:
            self._bj_close_episode(now_dt)
            ep = None
        if not ep or not ep.get("open"):
            ep = {
                "episode_id": "bj-%s-%s" % (kind, now_dt.strftime("%Y%m%dT%H%M%S")),
                "kind": kind,
                "band": band_label,
                "start_ts": now_iso,
                "end_ts": "",
                "start_mono": time.monotonic(),
                "dauer_s": 0,
                "open": True,
                "drop_pct": drop_pct,
                "drop_2g": round(drop_2g, 2),
                "drop_all": round(drop_all, 2),
                "power": pwr if kind == "blackout" else {},
                "aps_down": [],
                "aps_seen": set(),
            }
            self._bj_episode = ep
        try:
            start_dt = datetime.fromisoformat(str(ep.get("start_ts")))
            ep["dauer_s"] = max(0, int((now_dt - start_dt).total_seconds()))
        except Exception:
            ep["dauer_s"] = int(time.monotonic() - float(ep.get("start_mono") or time.monotonic()))
        ep["drop_pct"] = max(int(ep.get("drop_pct") or 0), int(drop_pct))
        ep["band"] = band_label or ep.get("band")
        seen = ep.setdefault("aps_seen", set())
        aps = ep.setdefault("aps_down", [])
        for key in missing_keys or []:
            if key in seen:
                continue
            seen.add(key)
            aps.append(_bj_ap_label(self, key))
        first = not ep.get("db_written")
        due = first or (time.monotonic() - float(ep.get("last_db_mono") or 0.0)) >= 60.0
        self._bj_publish(ep, now_dt, persist=due)

    def _bj_close_episode(self, now_dt: datetime.datetime) -> None:
        ep = getattr(self, "_bj_episode", None)
        if not ep or not ep.get("open"):
            return
        ep["open"] = False
        ep["end_ts"] = now_dt.isoformat(timespec="seconds")
        try:
            start_dt = datetime.fromisoformat(str(ep.get("start_ts")))
            ep["dauer_s"] = max(0, int((now_dt - start_dt).total_seconds()))
        except Exception:
            pass
        self._bj_publish(ep, now_dt, persist=True)
        self._bj_episode = None

'''


def patch_alfa(text):
    if _already(text):
        return text, False
    _need_anchors("alfa_wlan.py", text)
    if "import hashlib" not in text:
        text = text.replace("import collections\n", "import collections\nimport hashlib\n", 1)
    needle = '        self.blackout_jammer_label = "Unauffaellig"\n'
    if needle not in text:
        raise RuntimeError("alfa_wlan.py: Init-Anker fehlt")
    text = text.replace(
        needle,
        needle + "        self._bj_episode = None  # funk-js-20261220\n",
        1,
    )
    # zweite Init-Stelle falls vorhanden (gleiche Zuweisung nur einmal erwartet im Konstruktor)
    start = text.find("    def evaluate_blackout_jammer(")
    end = text.find("    def tick(", start)
    if start < 0 or end < 0:
        raise RuntimeError("alfa_wlan.py: evaluate_blackout_jammer nicht sauber begrenzt")
    text = text[:start] + ALFA_EVAL_NEW + text[end:]
    mark = "def _match_passant_filter("
    if mark not in text:
        raise RuntimeError("alfa_wlan.py: Einfuegestelle fuer Helfer fehlt")
    text = text.replace(mark, ALFA_HELPERS + mark, 1)
    old_sel = '"SELECT id, ts_berlin, bucket, severity, event_type, summary "'
    new_sel = '"SELECT id, ts_berlin, bucket, severity, event_type, summary, details_json "'
    if text.count(old_sel) < 1:
        raise RuntimeError("alfa_wlan.py: db_events SELECT unerwartet")
    text = text.replace(old_sel, new_sel, 1)
    old_ev = '''                            "event_type": r[4],
                            "summary": r[5],
                        }
                        for r in rows
                    ]'''
    new_ev = '''                            "event_type": r[4],
                            "summary": r[5],
                            "details_json": r[6] if len(r) > 6 else "{}",
                        }
                        for r in rows
                    ]'''
    if old_ev not in text:
        raise RuntimeError("alfa_wlan.py: db_events Aufbau unerwartet")
    text = text.replace(old_ev, new_ev, 1)
    text = text.replace(
        "FROM alfa_events ORDER BY id DESC LIMIT 30",
        "FROM alfa_events ORDER BY id DESC LIMIT 80",
        1,
    )
    # RAM-Ereignisse vor DB legen, damit ein laufender Zeitraum sofort sichtbar ist
    merge_anchor = '                if "alfa_traffic_stats" in tables:'
    merge = '''                ram_ev = []
                try:
                    ram_ev = list(((out.get("wlan") or {}).get("recent_events") or []))
                except Exception:
                    ram_ev = []
                if ram_ev:
                    seen_ep = set()
                    merged = []
                    for ev in ram_ev:
                        eid = None
                        try:
                            eid = (json.loads(ev.get("details_json") or "{}") or {}).get("episode_id")
                        except Exception:
                            eid = ev.get("episode_id")
                        if eid:
                            seen_ep.add(eid)
                        merged.append(ev)
                    for ev in out.get("db_events") or []:
                        eid = None
                        try:
                            eid = (json.loads(ev.get("details_json") or "{}") or {}).get("episode_id")
                        except Exception:
                            eid = None
                        if eid and eid in seen_ep:
                            continue
                        merged.append(ev)
                    out["db_events"] = merged[:80]
                if "alfa_traffic_stats" in tables:'''
    if merge_anchor not in text:
        raise RuntimeError("alfa_wlan.py: Merge-Anker fehlt")
    text = text.replace(merge_anchor, merge, 1)
    # Gebuendelter Schreibvorgang: Klartext in die DB, vorhandene Episode aktualisieren statt doppelt einfuegen
    old_flush = '''                for ev in events_batch:
                    con.execute(
                        """
                        INSERT INTO alfa_events
                            (ts_berlin, bucket, severity, event_type, summary, details_json)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ev["ts_berlin"],
                            ev["bucket"],
                            ev["severity"],
                            ev["event_type"],
                            ev["summary"],
                            ev["details_json"],
                        ),
                    )'''
    new_flush = '''                for ev in events_batch:
                    eid = None
                    try:
                        eid = (json.loads(ev.get("details_json") or "{}") or {}).get("episode_id")
                    except Exception:
                        eid = None
                    row = None
                    if eid:
                        row = con.execute(
                            "SELECT id FROM alfa_events WHERE details_json LIKE ? ORDER BY id DESC LIMIT 1",
                            ('%"episode_id":"' + str(eid).replace("%", "") + '"%',),
                        ).fetchone()
                    if row:
                        con.execute(
                            "UPDATE alfa_events SET ts_berlin=?, bucket=?, severity=?, event_type=?, summary=?, details_json=? WHERE id=?",
                            (ev["ts_berlin"], ev["bucket"], ev["severity"], ev["event_type"], ev["summary"], ev["details_json"], row[0]),
                        )
                    else:
                        con.execute(
                            """
                            INSERT INTO alfa_events
                                (ts_berlin, bucket, severity, event_type, summary, details_json)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ev["ts_berlin"],
                                ev["bucket"],
                                ev["severity"],
                                ev["event_type"],
                                ev["summary"],
                                ev["details_json"],
                            ),
                        )'''
    if old_flush not in text:
        raise RuntimeError("alfa_wlan.py: gebuendelter Schreibvorgang unerwartet")
    text = text.replace(old_flush, new_flush, 1)
    # Export redigieren, nur in der CSV-Ausgabe
    old_exp = '''                ev["summary"],
                ev["details_json"],
            ])'''
    new_exp = '''                ev["summary"],
                export_details_redact(ev["details_json"], salt=stamp),
            ])'''
    if old_exp not in text:
        raise RuntimeError("alfa_wlan.py: CSV-Export-Anker fehlt")
    text = text.replace(old_exp, new_exp, 1)
    old_json_ev = '"events": events,'
    # JSON-Export ebenfalls redigieren
    if "events = []" not in text:
        raise RuntimeError("alfa_wlan.py: events-Liste fehlt")
    text = text.replace(
        '        "events": events,\n',
        '        "events": [dict(ev, details_json=export_details_redact(ev.get("details_json"), salt=stamp)) for ev in events],\n',
        1,
    )
    text = text.replace(
        '"""alfa_wlan.py (alfa-stufe4)',
        '"""alfa_wlan.py (alfa-stufe4, funk-js-20261220)',
        1,
    )
    if MARKER not in text:
        text = "# " + MARKER + "\n" + text
    ast.parse(text)
    return text, True


# ---------------------------------------------------------------------------
# drohnen_page.py
# ---------------------------------------------------------------------------
CHRONIK_OLD = '''          var er = [];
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
          }'''

CHRONIK_NEW = r'''          var er = [];
          function detOf(e){
            if(e && e.details && typeof e.details === "object") return e.details;
            try{ return JSON.parse((e && e.details_json) || "{}") || {}; }catch(_x){ return {}; }
          }
          function tsSec(ts){
            var s = String(ts || "");
            if(s.length < 19) return null;
            var d = Date.parse(s);
            return isNaN(d) ? null : Math.round(d/1000);
          }
          function dauerTxt(sec){
            if(sec == null || isNaN(sec)) return "–";
            sec = Math.max(0, Math.round(sec));
            var h = Math.floor(sec/3600), m = Math.floor((sec%3600)/60), s = sec%60;
            if(h) return h + " h " + m + " min";
            if(m) return m + " min " + s + " s";
            return s + " s";
          }
          function isBj(e){
            var t = String((e && e.event_type) || "");
            return t === "jammer_suspect" || t === "power_outage_plausible";
          }
          var grouped = [];
          for(var k=0;k<evList.length;k++){
            var e = evList[k];
            var d0 = detOf(e);
            if(isBj(e) && grouped.length){
              var prev = grouped[grouped.length-1];
              var pd = detOf(prev);
              var same = isBj(prev) && String(prev.event_type||"") === String(e.event_type||"");
              var gap = null;
              var a = tsSec(prev.ts_berlin), b = tsSec(e.ts_berlin);
              if(a != null && b != null) gap = Math.abs(a-b);
              var legacy = !d0.episode_id && !pd.episode_id;
              if(same && legacy && gap != null && gap <= 420){
                prev._grp = prev._grp || [prev];
                prev._grp.push(e);
                continue;
              }
            }
            grouped.push(e);
          }
          for(var g=0; g<Math.min(15, grouped.length); g++){
            var e = grouped[g];
            var sv = sevInfo(e.severity);
            var d = detOf(e);
            var msg = e.summary || "";
            var extra = "";
            if(isBj(e)){
              var start = d.start_ts || e.ts_berlin || "";
              var end = d.end_ts || "";
              var open = !!d.open;
              var dauer = d.dauer_s;
              if(e._grp && e._grp.length){
                var oldest = e._grp[e._grp.length-1];
                var newest = e._grp[0];
                start = oldest.ts_berlin || start;
                end = newest.ts_berlin || end;
                var sa = tsSec(start), sb = tsSec(end);
                dauer = (sa != null && sb != null) ? Math.abs(sb-sa) : dauer;
                open = false;
                extra += '<div class="dr-ev-msg">Aufgezeichnet vom ersten bis zum letzten Eintrag '
                  + esc4c(String(start).slice(11,19) || "–")
                  + " bis " + esc4c(String(end).slice(11,19) || "–")
                  + " · Spanne " + esc4c(dauerTxt(dauer))
                  + " · tatsächliches Ende damals nicht gespeichert"
                  + " · " + e._grp.length + " Einträge wegen der 5-Minuten-Sperre zusammengefasst</div>";
                extra += '<div class="dr-ev-msg">Ausgefallene Access Points: damals nicht gespeichert.</div>';
              }else if(d.episode_id){
                extra += '<div class="dr-ev-msg">Anfang ' + esc4c(String(start).slice(11,19) || "–")
                  + (open ? " · läuft" : (" · Ende " + esc4c(String(end).slice(11,19) || "–")))
                  + " · Dauer " + esc4c(dauerTxt(dauer)) + "</div>";
                var aps = Array.isArray(d.aps_down) ? d.aps_down : [];
                if(d.aps_known && aps.length){
                  var bits = [];
                  for(var ai=0; ai<aps.length && ai<16; ai++){
                    bits.push(esc4c((aps[ai].ssid || "(versteckt)") + " · " + (aps[ai].bssid || "")));
                  }
                  extra += '<div class="dr-ev-msg">Ausgefallen: ' + bits.join("; ") + "</div>";
                }else if(d.aps_known){
                  extra += '<div class="dr-ev-msg">Ausgefallene Access Points: keine gemeldet.</div>';
                }else{
                  extra += '<div class="dr-ev-msg">Ausgefallene Access Points: damals nicht gespeichert.</div>';
                }
              }else{
                extra += '<div class="dr-ev-msg">Anfang ' + esc4c(String(e.ts_berlin || "").slice(11,19) || "–")
                  + " · Ende und Dauer damals nicht gespeichert.</div>";
                extra += '<div class="dr-ev-msg">Ausgefallene Access Points: damals nicht gespeichert.</div>';
              }
            }
            er.push(
              '<div class="dr-ev-row">'
              + '<div class="dr-ev-top">'
              + '<span>' + esc4c(String(e.ts_berlin || "").slice(11, 19) || "–") + '</span>'
              + '<span>·</span>'
              + '<span>' + esc4c(bucketLabel(e.bucket)) + '</span>'
              + '<span class="' + sv.cls + '">' + esc4c(sv.txt) + '</span>'
              + '</div>'
              + '<div class="dr-ev-msg">' + esc4c(msg) + '</div>'
              + extra
              + '</div>'
            );
          }'''


def patch_drohnen(text):
    if _already(text):
        return text, False
    _need_anchors("drohnen_page.py", text)
    # Der JS-Block liegt als Python-String mit \n. Wir ersetzen die escaped Fassung.
    old = CHRONIK_OLD.replace("\n", "\\n")
    new = CHRONIK_NEW.replace("\\", "\\\\").replace("\n", "\\n").replace("'", "\\'")
    # CHRONIK_OLD im File ist bereits escaped. Suche die escaped Variante direkt.
    old_esc = (
        "          var er = [];\\n"
        "          for(var k=0;k<Math.min(15, evList.length);k++){\\n"
        "            var e = evList[k];\\n"
        "            var sv = sevInfo(e.severity);\\n"
        "            er.push(\\n"
        "              \\'<div class=\"dr-ev-row\">\\'\\n"
        "              + \\'<div class=\"dr-ev-top\">\\'\\n"
        "              + \\'<span>\\' + esc4c(String(e.ts_berlin || \"\").slice(11, 19) || \"–\") + \\'</span>\\'\\n"
        "              + \\'<span>·</span>\\'\\n"
        "              + \\'<span>\\' + esc4c(bucketLabel(e.bucket)) + \\'</span>\\'\\n"
        "              + \\'<span class=\"\\' + sv.cls + \\'\">\\' + esc4c(sv.txt) + \\'</span>\\'\\n"
        "              + \\'</div>\\'\\n"
        "              + \\'<div class=\"dr-ev-msg\">\\' + esc4c(e.summary || \"\") + \\'</div>\\'\\n"
        "              + \\'</div>\\'\\n"
        "            );\\n"
        "          }"
    )
    if old_esc not in text:
        raise RuntimeError("drohnen_page.py: Chronik-Block unerwartet")
    # Neue JS in dieselbe Escaping-Form bringen: Backslash, Quote, Newline
    js = CHRONIK_NEW
    js_esc = js.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
    text = text.replace(old_esc, js_esc, 1)
    if MARKER not in text:
        text = "# " + MARKER + "\n" + text
    ast.parse(text)
    return text, True


# ---------------------------------------------------------------------------
# wetter_mos.py
# ---------------------------------------------------------------------------
SONDE_FUNK_FN = r'''

def _sonde_ensure_cols(con):
    """Spalten hat_temp und last_pkts nachziehen. Wirft nie nach aussen ueber init_db."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(sonden_log)").fetchall()}
    if "hat_temp" not in cols:
        con.execute("ALTER TABLE sonden_log ADD COLUMN hat_temp INTEGER")
    if "last_pkts" not in cols:
        con.execute("ALTER TABLE sonden_log ADD COLUMN last_pkts TEXT")


def _fmt_sonde_zeit(ts, mit_datum=False):
    try:
        dt = datetime.datetime.fromtimestamp(float(ts), tz=_TZ_BERLIN)
    except Exception:
        try:
            dt = datetime.datetime.fromtimestamp(float(ts))
        except Exception:
            return "–"
    if mit_datum:
        return dt.strftime("%d.%m.%Y %H:%M:%S")
    return dt.strftime("%H:%M:%S")


def sonde_funk_sicht(db_path=None, now=None):
    """Drei letzte Pakete der aktiven Sonde plus letzte 10 Sonden. Wirft nie."""
    now = time.time() if now is None else float(now)
    aktiv = None
    pkts = []
    try:
        with _SONDE_LOCK:
            cands = [sd for sd in _SONDEN_RAM.values() if sd.get("last_ts") and (now - float(sd.get("last_ts") or 0)) <= SONDE_TIMEOUT_S]
            if cands:
                sd = sorted(cands, key=lambda x: float(x.get("last_ts") or 0), reverse=True)[0]
                aktiv = {
                    "serial": sd.get("serial") or "",
                    "typ": sd.get("typ") or "",
                    "last_ts": sd.get("last_ts"),
                }
                pkts = list(sd.get("rx_pkts") or [])[-3:]
    except Exception:
        aktiv = None
        pkts = []
    if aktiv is None:
        # nach Neustart: letzte gespeicherte Pakete, nur wenn juenger als Timeout
        try:
            path = db_path or _S.get("db")
            if path and os.path.isfile(path):
                con = _con(path)
                try:
                    _sonde_ensure_cols(con)
                    row = con.execute(
                        "SELECT serial, typ, last_ts, last_pkts FROM sonden_log ORDER BY last_ts DESC LIMIT 1"
                    ).fetchone()
                finally:
                    con.close()
                if row and row[2] is not None and (now - float(row[2])) <= SONDE_TIMEOUT_S:
                    aktiv = {"serial": row[0] or "", "typ": row[1] or "", "last_ts": row[2]}
                    try:
                        pkts = json.loads(row[3] or "[]")
                    except Exception:
                        pkts = []
        except Exception:
            pass
    lines = []
    for p in reversed(pkts[-3:]):
        def _v(val, fmt):
            if val is None or val == "":
                return "–"
            try:
                return fmt % val
            except Exception:
                return "–"
        vel = p.get("vel_v")
        if not p.get("vel_known", vel is not None):
            vel_s = "–"
        else:
            try:
                vel_s = ("%+.1f m/s" % float(vel)).replace(".", ",")
            except Exception:
                vel_s = "–"
        lines.append({
            "zeit": _fmt_sonde_zeit(p.get("t")),
            "serial": p.get("serial") or (aktiv or {}).get("serial") or "–",
            "typ": p.get("typ") or (aktiv or {}).get("typ") or "–",
            "alt": _v(p.get("alt"), "%.0f m"),
            "vel": vel_s,
            "temp": _v(p.get("temp"), "%.1f °C").replace(".", ",") if p.get("temp") is not None else "–",
            "hum": _v(p.get("hum"), "%.0f %%") if p.get("hum") is not None else "–",
            "pres": _v(p.get("pres"), "%.1f hPa").replace(".", ",") if p.get("pres") is not None else "–",
        })
    liste = []
    try:
        path = db_path or _S.get("db")
        rows = []
        if path and os.path.isfile(path):
            con = _con(path)
            try:
                _sonde_ensure_cols(con)
                rows = con.execute(
                    "SELECT serial, typ, startort, first_ts, last_ts, max_alt_m, hat_temp "
                    "FROM sonden_log ORDER BY last_ts DESC LIMIT 10"
                ).fetchall()
            finally:
                con.close()
        for r in rows:
            ht = r[6]
            if ht is None:
                temp_txt = "Temperatur unbekannt"
            elif int(ht) == 1:
                temp_txt = "Temperatur ja"
            else:
                temp_txt = "Temperatur nein"
            liste.append({
                "serial": r[0] or "",
                "typ": r[1] or "",
                "startort": r[2] or "Unbekannt",
                "von": _fmt_sonde_zeit(r[3], mit_datum=True) if r[3] else "–",
                "bis": _fmt_sonde_zeit(r[4], mit_datum=True) if r[4] else "–",
                "von_ts": r[3],
                "bis_ts": r[4],
                "max_alt_m": int(round(r[5])) if r[5] is not None else None,
                "temp_txt": temp_txt,
            })
    except Exception:
        liste = []
    return {
        "aktiv": bool(aktiv),
        "status": ("aktiv " + str((aktiv or {}).get("serial") or "")).strip() if aktiv else "Keine Sonde aktiv",
        "zeilen": lines,
        "liste": liste,
    }

'''


def patch_wetter(text):
    if _already(text):
        return text, False
    _need_anchors("wetter_mos.py", text)
    old_sql = (
        '"land_dist_km REAL, land_bearing REAL, land_eta_s REAL, sent_rings TEXT, end_sent INTEGER DEFAULT 0, first_ts REAL, last_ts REAL, updated_ts REAL)",'
    )
    new_sql = (
        '"land_dist_km REAL, land_bearing REAL, land_eta_s REAL, sent_rings TEXT, end_sent INTEGER DEFAULT 0, first_ts REAL, last_ts REAL, updated_ts REAL, hat_temp INTEGER, last_pkts TEXT)",'
    )
    if old_sql not in text:
        raise RuntimeError("wetter_mos.py: sonden_log Schema unerwartet")
    text = text.replace(old_sql, new_sql, 1)
    old_init = '''                for s in _SQL:
                    con.execute(s)
        finally:
            con.close()
        return True
    except Exception:
        _S["fehler"] += 1
        return False
'''
    new_init = '''                for s in _SQL:
                    con.execute(s)
                try:
                    _sonde_ensure_cols(con)
                except Exception:
                    pass
        finally:
            con.close()
        return True
    except Exception:
        _S["fehler"] += 1
        return False
'''
    if old_init not in text:
        raise RuntimeError("wetter_mos.py: init_db unerwartet")
    text = text.replace(old_init, new_init, 1)
    old_vel = '"vel_v": vel_v if vel_v is not None else 0.0,'
    new_vel = '"vel_v": vel_v if vel_v is not None else 0.0, "vel_known": vel_v is not None,'
    if old_vel not in text:
        raise RuntimeError("wetter_mos.py: vel_v Parser unerwartet")
    text = text.replace(old_vel, new_vel, 1)
    ingest_anchor = '        sd["last_ts"], sd["letzte_t"] = pkt["t"], pkt["t"]\n'
    ingest_add = '''        sd["last_ts"], sd["letzte_t"] = pkt["t"], pkt["t"]
        snap_pkt = {
            "t": pkt["t"], "serial": sid, "typ": sd.get("typ") or pkt.get("typ") or "",
            "alt": pkt.get("alt"), "vel_v": pkt.get("vel_v") if pkt.get("vel_known") else None,
            "vel_known": bool(pkt.get("vel_known")),
            "temp": pkt.get("temp"), "hum": pkt.get("hum"), "pres": pkt.get("pres"),
        }
        rx = list(sd.get("rx_pkts") or [])
        rx.append(snap_pkt)
        sd["rx_pkts"] = rx[-3:]
        if pkt.get("temp") is not None:
            sd["hat_temp"] = 1
        elif sd.get("hat_temp") is None:
            sd["hat_temp"] = 0
'''
    if ingest_anchor not in text:
        raise RuntimeError("wetter_mos.py: ingest Anker fehlt")
    text = text.replace(ingest_anchor, ingest_add, 1)
    # Speichern erweitern
    old_ins = '''                    "INSERT INTO sonden_log (serial, typ, freq_mhz, startort, tag, max_alt_m, status, "
                    "last_lat, last_lon, last_alt_m, last_vel_v, dist_km, bearing_deg, burst_ts, "
                    "land_lat, land_lon, land_dist_km, land_bearing, land_eta_s, sent_rings, end_sent, "
                    "first_ts, last_ts, updated_ts) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(serial) DO UPDATE SET typ=excluded.typ, freq_mhz=excluded.freq_mhz, "
                    "startort=excluded.startort, tag=excluded.tag, max_alt_m=excluded.max_alt_m, status=excluded.status, "
                    "last_lat=excluded.last_lat, last_lon=excluded.last_lon, last_alt_m=excluded.last_alt_m, "
                    "last_vel_v=excluded.last_vel_v, dist_km=excluded.dist_km, bearing_deg=excluded.bearing_deg, "
                    "burst_ts=excluded.burst_ts, land_lat=excluded.land_lat, land_lon=excluded.land_lon, "
                    "land_dist_km=excluded.land_dist_km, land_bearing=excluded.land_bearing, land_eta_s=excluded.land_eta_s, "
                    "sent_rings=excluded.sent_rings, end_sent=excluded.end_sent, last_ts=excluded.last_ts, updated_ts=excluded.updated_ts",'''
    new_ins = '''                    "INSERT INTO sonden_log (serial, typ, freq_mhz, startort, tag, max_alt_m, status, "
                    "last_lat, last_lon, last_alt_m, last_vel_v, dist_km, bearing_deg, burst_ts, "
                    "land_lat, land_lon, land_dist_km, land_bearing, land_eta_s, sent_rings, end_sent, "
                    "first_ts, last_ts, updated_ts, hat_temp, last_pkts) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(serial) DO UPDATE SET typ=excluded.typ, freq_mhz=excluded.freq_mhz, "
                    "startort=excluded.startort, tag=excluded.tag, max_alt_m=excluded.max_alt_m, status=excluded.status, "
                    "last_lat=excluded.last_lat, last_lon=excluded.last_lon, last_alt_m=excluded.last_alt_m, "
                    "last_vel_v=excluded.last_vel_v, dist_km=excluded.dist_km, bearing_deg=excluded.bearing_deg, "
                    "burst_ts=excluded.burst_ts, land_lat=excluded.land_lat, land_lon=excluded.land_lon, "
                    "land_dist_km=excluded.land_dist_km, land_bearing=excluded.land_bearing, land_eta_s=excluded.land_eta_s, "
                    "sent_rings=excluded.sent_rings, end_sent=excluded.end_sent, last_ts=excluded.last_ts, updated_ts=excluded.updated_ts, "
                    "hat_temp=CASE WHEN excluded.hat_temp=1 THEN 1 WHEN sonden_log.hat_temp=1 THEN 1 ELSE excluded.hat_temp END, "
                    "last_pkts=excluded.last_pkts",'''
    if old_ins not in text:
        raise RuntimeError("wetter_mos.py: INSERT unerwartet")
    text = text.replace(old_ins, new_ins, 1)
    old_vals = '''                        sd.get("first_ts") or now, sd.get("last_ts") or now, now,
                    ),'''
    new_vals = '''                        sd.get("first_ts") or now, sd.get("last_ts") or now, now,
                        sd.get("hat_temp"), json.dumps(sd.get("rx_pkts") or [], ensure_ascii=False),
                    ),'''
    if old_vals not in text:
        raise RuntimeError("wetter_mos.py: INSERT-Werte unerwartet")
    text = text.replace(old_vals, new_vals, 1)
    # vor Speichern Spalten sicherstellen
    text = text.replace(
        "        con = _con(path)\n        try:\n            with con:\n                con.execute(\n                    \"INSERT INTO sonden_log",
        "        con = _con(path)\n        try:\n            _sonde_ensure_cols(con)\n            with con:\n                con.execute(\n                    \"INSERT INTO sonden_log",
        1,
    )
    # Helfer vor sonde_ingest_udp
    mark = "def sonde_ingest_udp("
    if mark not in text:
        raise RuntimeError("wetter_mos.py: sonde_ingest_udp fehlt")
    # datetime Import?
    if not re.search(r"(?m)^import datetime\b", text) and "datetime.datetime" in SONDE_FUNK_FN:
        text = text.replace("import time\n", "import datetime\nimport time\n", 1)
    # _TZ_BERLIN
    if "_TZ_BERLIN" not in text:
        text = text.replace(
            "import time\n",
            "import time\ntry:\n    from zoneinfo import ZoneInfo\n    _TZ_BERLIN = ZoneInfo(\"Europe/Berlin\")\nexcept Exception:\n    _TZ_BERLIN = None\n",
            1,
        )
    text = text.replace(mark, SONDE_FUNK_FN + "\ndef sonde_ingest_udp(", 1)
    if MARKER not in text:
        text = "# " + MARKER + "\n" + text
    ast.parse(text)
    return text, True


# ---------------------------------------------------------------------------
# tbeam_status.py
# ---------------------------------------------------------------------------
TB_JS = r'''<script id="tbeam-sonde-js">(function(){
function esc(s){return String(s==null?"–":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");}
function line(z){return esc(z.zeit)+" · "+esc(z.serial)+" · "+esc(z.typ)+" · "+esc(z.alt)+" · "+esc(z.vel)+" · "+esc(z.temp)+" · "+esc(z.hum)+" · "+esc(z.pres);}
function paint(d){
  var live=document.getElementById("tbSondeLive");
  var list=document.getElementById("tbSondeList");
  if(!live||!d) return;
  if(!d.aktiv){ live.innerHTML='<div class="tb-sonde-off">Keine Sonde aktiv</div>'; }
  else{
    var rows=(d.zeilen||[]).map(function(z){return '<div class="tb-sonde-ln">'+line(z)+'</div>';}).join("");
    live.innerHTML=rows||'<div class="tb-sonde-off">Keine Sonde aktiv</div>';
  }
  if(list){
    var L=d.liste||[];
    if(!L.length){ list.innerHTML='<div class="tb-sonde-off">Noch keine Sonde in der Liste.</div>'; return; }
    list.innerHTML=L.map(function(s){
      var alt=(s.max_alt_m==null)?"–":(String(s.max_alt_m)+" m");
      return '<div class="tb-sonde-li">'+esc(s.serial)+" · "+esc(s.typ)+" · "+esc(s.startort)+" · "+esc(s.von)+"–"+esc(s.bis)+" · max "+esc(alt)+" · "+esc(s.temp_txt)+"</div>";
    }).join("");
  }
}
function load(){
  fetch("/api/funk/tbeam",{cache:"no-store",credentials:"same-origin"}).then(function(r){return r.ok?r.json():null;}).then(function(j){
    if(j&&j.sonde_sicht) paint(j.sonde_sicht);
  }).catch(function(){});
}
load();
setInterval(function(){ if(!document.hidden) load(); }, 5000);
})();</script>'''

TB_CSS_ADD = (
    "#tbeamFunkCard .tb-sonde-live{margin-top:8px;font-size:.84rem;line-height:1.35}"
    "#tbeamFunkCard .tb-sonde-ln,#tbeamFunkCard .tb-sonde-li{overflow-wrap:anywhere;margin:2px 0}"
    "#tbeamFunkCard .tb-sonde-off{color:#94a3b8}"
    "#tbeamFunkCard .tb-sonde-list{margin-top:6px;font-size:.8rem;color:#cbd5e1}"
)


def _sonde_block_html():
    return (
        '<div class="tb-sonde-live" id="tbSondeLive"><div class="tb-sonde-off">Keine Sonde aktiv</div></div>'
        '<div class="tb-sonde-list" id="tbSondeList"></div>'
    )


def patch_tbeam(text):
    if _already(text):
        return text, False
    _need_anchors("tbeam_status.py", text)
    if TB_CSS_ADD not in text:
        text = text.replace("</style>\"\"\"", TB_CSS_ADD + "\n</style>\"\"\"", 1)
    old = "'<div class=\"tb-detail\">'"
    # nur die erfolgreiche Karte, nicht den Fehlerzweig mit leerem Detail
    count = text.count("'<div class=\"tb-detail\">'")
    if count < 1:
        raise RuntimeError("tbeam_status.py: tb-detail fehlt")
    insert = "'" + _sonde_block_html() + "'\n            '<div class=\"tb-detail\">'"
    text = text.replace("'<div class=\"tb-detail\">'", insert, 1)
    # API um Sonden-Sicht erweitern
    old_api = '''    snap = get_snapshot(trigger_poll=True)
    out = dict(snap)
    out.pop("points_3h", None)
    return out
'''
    new_api = '''    snap = get_snapshot(trigger_poll=True)
    out = dict(snap)
    out.pop("points_3h", None)
    try:
        import wetter_mos as _wm
        out["sonde_sicht"] = _wm.sonde_funk_sicht()
    except Exception:
        out["sonde_sicht"] = {"aktiv": False, "status": "Keine Sonde aktiv", "zeilen": [], "liste": []}
    return out
'''
    if old_api not in text:
        raise RuntimeError("tbeam_status.py: api_payload unerwartet")
    text = text.replace(old_api, new_api, 1)
    old_inj = '''        if 'id="tbeam-funk-css"' not in out:
            h = out.find("</head>")
            if h >= 0:
                out = out[:h] + TB_CSS + out[h:]
            else:
                b = out.rfind("</body>")
                if b >= 0:
                    out = out[:b] + TB_CSS + out[b:]
        return out
'''
    new_inj = '''        if 'id="tbeam-funk-css"' not in out:
            h = out.find("</head>")
            if h >= 0:
                out = out[:h] + TB_CSS + out[h:]
            else:
                b = out.rfind("</body>")
                if b >= 0:
                    out = out[:b] + TB_CSS + out[b:]
        if 'id="tbeam-sonde-js"' not in out:
            b = out.rfind("</body>")
            js = TB_SONDE_JS
            if b >= 0:
                out = out[:b] + js + out[b:]
            else:
                out = out + js
        return out
'''
    if old_inj not in text:
        raise RuntimeError("tbeam_status.py: inject unerwartet")
    text = text.replace(old_inj, new_inj, 1)
    text = text.replace(
        "TB_CSS = ",
        "TB_SONDE_JS = " + repr(TB_JS) + "\nTB_CSS = ",
        1,
    )
    if MARKER not in text:
        text = "# " + MARKER + "\n" + text
    ast.parse(text)
    return text, True


# ---------------------------------------------------------------------------
# dashboard.py
# ---------------------------------------------------------------------------
def patch_dashboard(text):
    if _already(text):
        return text, False
    _need_anchors("dashboard.py", text)
    old = "#sdrUiCard .sl-sw{display:grid!important;grid-template-columns:repeat(3,minmax(0,1fr));width:100%!important;max-width:100%!important;margin-top:8px!important;border-radius:8px!important}"
    new = "#sdrUiCard .sl-sw{display:none!important}#fuSteuer{display:none!important}/* funk-js-20261220: Schalter und Steuerung nur ausgeblendet */"
    if old not in text:
        raise RuntimeError("dashboard.py: sl-sw CSS unerwartet")
    text = text.replace(old, new, 1)
    if MARKER not in text:
        text = "# " + MARKER + "\n" + text
    ast.parse(text)
    return text, True


def patch_fullcheck(text, dash_sha16, dash_bytes):
    m = re.search(r'^DASH_SHA16="([0-9a-f]{16})"', text, re.M)
    if not m:
        raise RuntimeError("fullcheck.sh: DASH_SHA16 fehlt")
    text = re.sub(r'^DASH_SHA16="[0-9a-f]{16}"', 'DASH_SHA16="%s"' % dash_sha16, text, count=1, flags=re.M)
    text = re.sub(
        r'^DASH_BYTES="\$\{FC_DASH_BYTES:-[0-9]+\}"',
        'DASH_BYTES="${FC_DASH_BYTES:-%d}"' % int(dash_bytes),
        text,
        count=1,
        flags=re.M,
    )
    return text


PATCHERS = {
    "alfa_wlan.py": patch_alfa,
    "drohnen_page.py": patch_drohnen,
    "wetter_mos.py": patch_wetter,
    "tbeam_status.py": patch_tbeam,
    "dashboard.py": patch_dashboard,
}


def apply_tree(app_dir, fullcheck_path, do_restart, skip_lock):
    live = os.path.abspath(app_dir) == os.path.abspath(DEFAULT_APP)
    if live and not skip_lock and restart_locked():
        print("STOP Neustart-Sperre Minute 50-04 Berlin, nichts geschrieben")
        return 3
    for name in FILES:
        path = os.path.join(app_dir, name)
        if not os.path.isfile(path):
            print("ABBRUCH: fehlt", path)
            return 2
    if fullcheck_path and not os.path.isfile(fullcheck_path):
        print("ABBRUCH: fullcheck fehlt", fullcheck_path)
        return 2

    planned = {}
    changed = []
    for name in FILES:
        path = os.path.join(app_dir, name)
        src = _read(path)
        new, did = PATCHERS[name](src)
        planned[name] = new
        if did:
            changed.append(name)
        # Syntax vor jedem Schreiben
        ast.parse(new)

    dash_new = planned["dashboard.py"]
    dash_sha = hashlib.sha256(dash_new.encode("utf-8")).hexdigest()
    fc_new = None
    if fullcheck_path:
        fc_src = _read(fullcheck_path)
        fc_new = patch_fullcheck(fc_src, dash_sha[:16], len(dash_new.encode("utf-8")))
        if fc_new != fc_src:
            changed.append("fullcheck.sh")

    if not changed:
        print("OK bereits angewendet:", MARKER)
        return 0

    ts = datetime.now(BERLIN).strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(BACKUP_ROOT if live else os.path.join(app_dir, ".patch-backup"), MARKER + "-" + ts)
    os.makedirs(bdir, exist_ok=True)
    for name in FILES:
        shutil.copy2(os.path.join(app_dir, name), os.path.join(bdir, name))
    if fullcheck_path:
        shutil.copy2(fullcheck_path, os.path.join(bdir, "fullcheck.sh"))

    written = []
    try:
        for name in FILES:
            path = os.path.join(app_dir, name)
            if planned[name] != _read(path):
                _write(path, planned[name])
                py_compile.compile(path, doraise=True)
                written.append(path)
        if fullcheck_path and fc_new is not None and fc_new != _read(fullcheck_path):
            _write(fullcheck_path, fc_new)
            written.append(fullcheck_path)
    except Exception as exc:
        print("FEHLER, Rollback:", exc)
        for name in FILES:
            srcb = os.path.join(bdir, name)
            if os.path.isfile(srcb):
                shutil.copy2(srcb, os.path.join(app_dir, name))
        if fullcheck_path and os.path.isfile(os.path.join(bdir, "fullcheck.sh")):
            shutil.copy2(os.path.join(bdir, "fullcheck.sh"), fullcheck_path)
        return 1

    print("OK geschrieben:", ", ".join(changed))
    print("Backup:", bdir)
    print("dashboard.py sha16", dash_sha[:16], "bytes", len(dash_new.encode("utf-8")))

    if do_restart and live:
        failed = []
        for svc in (ALFA_SERVICE, DASH_SERVICE):
            rc = subprocess.call(["sudo", "systemctl", "restart", svc])
            if rc != 0:
                failed.append(svc)
                print("Neustart fehlgeschlagen:", svc)
            else:
                print("neu gestartet:", svc)
        if failed:
            print("Dateien sind neu. Noch neu starten: sudo systemctl restart " + " ".join(failed))
            return 4
        time.sleep(2)
    return 0


def selftest():
    src_root = os.environ.get("PATCH_SRC", "/agent/repos/kaeswasser-lage-monitor")
    td = tempfile.mkdtemp(prefix="funk-js-")
    try:
        for name in FILES:
            shutil.copy2(os.path.join(src_root, name), os.path.join(td, name))
        fc = os.path.join(td, "fullcheck.sh")
        shutil.copy2(os.path.join(src_root, "fullcheck.sh"), fc)
        rc = apply_tree(td, fc, do_restart=False, skip_lock=True)
        if rc != 0:
            raise RuntimeError("erster Lauf rc=%s" % rc)
        hashes1 = {n: _sha256(os.path.join(td, n))[0] for n in list(FILES) + ["fullcheck.sh"]}
        rc2 = apply_tree(td, fc, do_restart=False, skip_lock=True)
        if rc2 != 0:
            raise RuntimeError("zweiter Lauf rc=%s" % rc2)
        hashes2 = {n: _sha256(os.path.join(td, n))[0] for n in list(FILES) + ["fullcheck.sh"]}
        if hashes1 != hashes2:
            raise RuntimeError("zweiter Lauf hat Dateien geaendert")
        # unerwarteter Stand
        bad = tempfile.mkdtemp(prefix="funk-js-bad-")
        try:
            for name in FILES:
                shutil.copy2(os.path.join(src_root, name), os.path.join(bad, name))
            with open(os.path.join(bad, "dashboard.py"), "a", encoding="utf-8") as fh:
                fh.write("\n# kaputt\n")
            # Anker bleibt, aber wir zerstoeren den CSS-Anker
            p = os.path.join(bad, "dashboard.py")
            t = _read(p).replace("#sdrUiCard .sl-sw{display:grid!important;", "#sdrUiCard .sl-sw{display:block!important;", 1)
            _write(p, t)
            try:
                apply_tree(bad, None, do_restart=False, skip_lock=True)
                raise RuntimeError("unerwarteter Stand wurde nicht abgebrochen")
            except RuntimeError as exc:
                if "unerwarteter" not in str(exc) and "Anker" not in str(exc) and "sl-sw" not in str(exc):
                    # apply_tree faengt RuntimeError nicht, patch_dashboard wirft
                    raise
        finally:
            shutil.rmtree(bad, ignore_errors=True)

        sys.path.insert(0, td)
        import importlib
        aw = importlib.import_module("alfa_wlan")
        wm = importlib.import_module("wetter_mos")
        tb = importlib.import_module("tbeam_status")

        # Jammer-Episode
        db = os.path.join(td, "lagezentrum.db")
        eng = aw.WlanEngine(app_dir=td, db_path=db, power_status_fn=lambda: {"grid_ok": True})
        now_m = time.monotonic()
        # 5 APs in Baseline, 1 aktiv -> 80 % Einbruch
        for i, bssid in enumerate(["aa:bb:cc:dd:ee:0%d" % i for i in range(5)]):
            eng.baseline[bssid] = {"bssid_key": bssid, "bucket": "neighbor", "ssid_tag": "Nach%d" % i}
            eng._ap_last_mono[bssid] = (now_m - (10 if i == 0 else 200), "2g")
        # active window 90s: only i==0 fresh? I set i==0 to now-10, others now-200 which is outside 90 but inside 600.
        r1 = eng.evaluate_blackout_jammer(now_mono=now_m)
        if r1.get("state") != "jammer":
            raise RuntimeError("Jammer nicht erkannt: %s" % r1)
        ep = eng._bj_episode
        if not ep or not ep.get("aps_down"):
            raise RuntimeError("ausgefallene APs fehlen")
        r2 = eng.evaluate_blackout_jammer(now_mono=now_m + 5)
        if eng._bj_episode is None or eng._bj_episode.get("episode_id") != ep.get("episode_id"):
            raise RuntimeError("Wiederholung hat neue Episode erzeugt")
        import sqlite3 as _sql
        con = _sql.connect(db)
        try:
            like = '%"episode_id":"' + str(ep.get("episode_id")) + '"%'
            n1 = con.execute(
                "SELECT COUNT(*) FROM alfa_events WHERE details_json LIKE ?",
                (like,),
            ).fetchone()[0]
            raw_det = con.execute(
                "SELECT details_json FROM alfa_events WHERE details_json LIKE ? LIMIT 1",
                (like,),
            ).fetchone()
        finally:
            con.close()
        if n1 != 1:
            raise RuntimeError("Jammer-Episode nicht genau einmal gespeichert: %s" % n1)
        if not raw_det or "aa:bb:cc:dd:ee:01" not in raw_det[0]:
            raise RuntimeError("Datenbank enthaelt die AP-Liste nicht im Klartext")
        # zweiter Tick innerhalb einer Minute darf die DB nicht erneut schreiben
        if eng._bj_episode.get("last_db_mono") is None:
            raise RuntimeError("erster Datenbankschreibzeitpunkt fehlt")
        eng._pending_events.append({
            "ts_berlin": ep.get("start_ts"),
            "bucket": "home_bnd",
            "severity": "alarm",
            "event_type": "jammer_suspect",
            "summary": "doppelt",
            "details_json": '{"episode_id":"%s"}' % ep.get("episode_id"),
        })
        eng.maybe_sync(force=True)
        con = _sql.connect(db)
        try:
            n2 = con.execute(
                "SELECT COUNT(*) FROM alfa_events WHERE details_json LIKE ?",
                (like,),
            ).fetchone()[0]
        finally:
            con.close()
        if n2 != 1:
            raise RuntimeError("gebuendelter Schreibvorgang hat die Episode verdoppelt: %s" % n2)
        # zurueck auf normal: alle wieder aktiv
        for bssid in list(eng._ap_last_mono):
            eng._ap_last_mono[bssid] = (now_m + 6, "2g")
        eng.evaluate_blackout_jammer(now_mono=now_m + 6)
        if eng._bj_episode is not None:
            raise RuntimeError("Episode nicht geschlossen")

        # Export-Redaktion
        raw = json_dumps_ap()
        red = aw.export_details_redact(raw, salt="x")
        if "aa:bb:cc" in red or "Nach1" in red:
            raise RuntimeError("Export enthaelt fremde Klartext-Kennung: %s" % red)

        # Sonde
        wm.init_db(db)
        pkt = {
            "callsign": "S1234567",
            "type": "RS41",
            "lat": 49.7,
            "lon": 11.0,
            "alt": 1200.0,
            "vel_v": 5.2,
            "temp": 12.3,
            "humidity": 44.0,
            "pressure": 880.0,
            "freq": 405.1,
        }
        import json as _json
        wm._S["db"] = db
        for i in range(4):
            p = dict(pkt)
            p["alt"] = 1200 + i
            wm.sonde_ingest_udp(_json.dumps(p), db_path=db)
        sicht = wm.sonde_funk_sicht(db_path=db)
        if not sicht.get("aktiv") or len(sicht.get("zeilen") or []) != 3:
            raise RuntimeError("Drei-Zeiler fehlt: %s" % sicht)
        if sicht["zeilen"][0]["alt"] == sicht["zeilen"][-1]["alt"]:
            raise RuntimeError("Drei-Zeiler nicht rollierend")
        if not sicht.get("liste") or sicht["liste"][0].get("temp_txt") != "Temperatur ja":
            raise RuntimeError("Temperatur-Kennzeichen fehlt: %s" % sicht.get("liste"))
        # alte Zeile ohne hat_temp
        con = wm._con(db)
        try:
            with con:
                con.execute(
                    "INSERT INTO sonden_log (serial, typ, startort, first_ts, last_ts, max_alt_m, hat_temp) VALUES (?,?,?,?,?,?,NULL)",
                    ("OLD1", "RS41", "X", time.time() - 90000, time.time() - 80000, 10),
                )
        finally:
            con.close()
        sicht2 = wm.sonde_funk_sicht(db_path=db)
        old = [x for x in sicht2["liste"] if x["serial"] == "OLD1"]
        if not old or old[0]["temp_txt"] != "Temperatur unbekannt":
            raise RuntimeError("alte Sonde falsch beschriftet: %s" % old)
        if not old[0].get("von") or old[0]["von"].count(".") < 2 or " " not in old[0]["von"]:
            raise RuntimeError("Sondenliste ohne Datum: %s" % old[0])
        dro = _read(os.path.join(td, "drohnen_page.py"))
        if "tatsächliches Ende damals nicht gespeichert" not in dro and "tatsaechliches Ende damals nicht gespeichert" not in dro:
            # JS liegt escaped im Python-String
            if "tats\\u00e4chliches Ende damals nicht gespeichert" not in dro and "tatsächliches Ende damals nicht gespeichert" not in dro:
                if "erster bis zum letzten Eintrag" not in dro:
                    raise RuntimeError("alte Jammer-Spanne nicht als Aufzeichnung gekennzeichnet")

        html = tb.inject_into_funk_html('<html><head></head><body><div class="grid"><div class="card">x</div></div></body></html>')
        if "tbSondeLive" not in html or "tbeam-sonde-js" not in html:
            raise RuntimeError("T-Beam-Kachel ohne Sondenblock")
        dash = _read(os.path.join(td, "dashboard.py"))
        if "#fuSteuer{display:none!important}" not in dash or "#sdrUiCard .sl-sw{display:none!important}" not in dash:
            raise RuntimeError("Ausblend-CSS fehlt")
        if "AN/AUTO/AUS" not in dash:
            raise RuntimeError("Schalterlogik wurde entfernt")
        print("SELFTEST OK")
        return 0
    finally:
        shutil.rmtree(td, ignore_errors=True)
        if td in sys.path:
            sys.path.remove(td)


def json_dumps_ap():
    import json
    return json.dumps({
        "aps_down": [
            {"ssid": "Nach1", "bssid": "aa:bb:cc:dd:ee:01", "bucket": "neighbor"},
            {"ssid": "Heim", "bssid": "11:22:33:44:55:66", "bucket": "home_bnd"},
        ]
    })


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--app-dir", default=DEFAULT_APP)
    ap.add_argument("--fullcheck", default=DEFAULT_FULLCHECK)
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--skip-lock", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    fc = args.fullcheck if os.path.isfile(args.fullcheck) else None
    try:
        return apply_tree(args.app_dir, fc, do_restart=not args.no_restart, skip_lock=args.skip_lock)
    except Exception as exc:
        print("ABBRUCH ohne Aenderung:", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
