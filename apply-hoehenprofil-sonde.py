#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-hoehenprofil-sonde.py  (Marker hoehenprofil-sonde)

Frank 21./23.12.2026: frische Wettersonden-Aufstiegsdaten (<= 3 h) fliessen in das Hoehenprofil
"Hoehenprofil & Luftraum (1090 MHz)" auf /adsb und in die darauf aufbauende Kurzprognose (3-12 h) ein.
Zusaetzlich: Profil-Abdeckung in % mit/ohne Sonde.

  - wetter_mos.py: neue Hilfsfunktion sonde_hoehenprofil_schichten(now) (nur lesen, wirft nie)
  - adsb_erweitert.py: Sonden-Einbindung in status()/feed()/ng_merken()/html_karte()
  - dashboard.py und fullcheck.sh bleiben unveraendert (adsb_erweitert/wetter_mos sind dort nicht gepinnt).
  - Keine Neustart-Sperre. Backup, automatischer Rollback, fmg:fmg, idempotent.

Aufruf:
  sudo python3 /tmp/apply-hoehenprofil-sonde.py
  python3 apply-hoehenprofil-sonde.py --selftest
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

MARKER = "hoehenprofil-sonde"
BLOCK = "# ===== hoehenprofilSonde:"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
DASH_SERVICE = "prepper-dashboard"
ALFA_SERVICE = "prepper-alfa"
OWNER_USER = "fmg"
BASE_ADSB_SHA16 = "5329f8e24565ebbf"
BASE_MOS_SHA16 = "1fd38463a8196698"

REQUIRED_SECURITY_HEADERS = (
    ("content-security-policy", "default-src 'self'"),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "SAMEORIGIN"),
    ("referrer-policy", "same-origin"),
    ("permissions-policy", "camera=()"),
)

MOS_BLOCK = '\n# ===== hoehenprofilSonde: frische Wettersonden-Aufstiegsprofile (T-Beam/UDP) je Hoehenschicht fuer das Hoehenprofil auf /adsb (adsb_erweitert); nur lesen, wirft nie =====\nHP_SONDE_MAX_S = 3 * 3600          # frische Sonde: letzter Aufstiegspunkt hoechstens 3 h alt (= SONDE_MAX_S)\nHP_SCHICHTEN = (("tief", 1000.0, 3000.0), ("mittel", 3000.0, 7000.0), ("jet", 7000.0, 12000.0))\n\n\ndef _hp_temp(p):\n    for k in ("temp", "temp_c", "tc"):\n        v = _num(p.get(k))\n        if v is not None and -95.0 <= v <= 60.0:\n            return v\n    return None\n\n\ndef _hp_wind(p):\n    """Sonde treibt mit dem Wind: vel_h (m/s) + heading (wohin) -> Wind woher (Grad), km/h."""\n    vh, hd = _num(p.get("vel_h")), _num(p.get("heading"))\n    if vh is None or hd is None or not (0.0 <= vh <= 120.0):\n        return None\n    return ((hd + 180.0) % 360.0, vh * 3.6)\n\n\ndef _hp_nullgrad(tpts):\n    """Erster Nulldurchgang (+ -> -) im nach Hoehe sortierten Temperaturprofil; Abstand <= 1.500 m. -> m oder None."""\n    if not tpts:\n        return None\n    if tpts[0][1] <= 0.0 and tpts[0][0] <= HOME_ALT_M + 50.0:\n        return float(tpts[0][0])\n    for (a0, t0), (a1, t1) in zip(tpts, tpts[1:]):\n        if t0 > 0.0 >= t1 and a1 - a0 <= 1500.0:\n            return a0 + (a1 - a0) * t0 / (t0 - t1)\n    return None\n\n\ndef sonde_hoehenprofil_schichten(now=None):\n    """Neueste frische Wettersonde mit Aufstiegspunkten (<= HP_SONDE_MAX_S alt, nur Aufstieg > +2 m/s, mit Temperatur und/oder Wind).\n    -> {"sid", "t", "alter_s", "nullgrad_m", "n_punkte", "schichten": {key: {"a","oat","n_t","wd","ws","n_w","n_pkt"}}} oder None. Wirft nie."""\n    now = time.time() if now is None else float(now)\n    try:\n        kand = {}\n        with _SONDE_LOCK:\n            for sid, sd in list(_SONDEN_RAM.items()):\n                if isinstance(sd, dict):\n                    kand[str(sid)] = list(sd.get("punkte") or [])\n        try:\n            with _LOCK:\n                for sid, sd in list((_S.get("sonden") or {}).items()):\n                    if isinstance(sd, dict) and str(sid) not in kand:\n                        kand[str(sid)] = list(sd.get("punkte") or [])\n        except Exception:\n            pass\n        best = None\n        for sid, pts in kand.items():\n            gut = []\n            for p in pts:\n                if not isinstance(p, dict):\n                    continue\n                a, t = _num(p.get("alt")), _num(p.get("t"))\n                if a is None or t is None or not (-500.0 <= a <= 45000.0):\n                    continue\n                if t > 1e11:\n                    t = t / 1000.0\n                if _hp_temp(p) is None and _hp_wind(p) is None:\n                    continue\n                gut.append((a, t, p))\n            if not gut:\n                continue\n            t_last = max(x[1] for x in gut)\n            if now - t_last > HP_SONDE_MAX_S or t_last - now > 600.0:\n                continue\n            if best is None or t_last > best[0]:\n                best = (t_last, sid, gut)\n        if best is None:\n            return None\n        t_last, sid, gut = best\n        gut.sort(key=lambda x: x[0])\n        tpts = sorted((a, _hp_temp(p)) for a, _t, p in gut if _hp_temp(p) is not None)\n        out = {"sid": sid, "t": t_last, "alter_s": max(0.0, now - t_last), "nullgrad_m": _hp_nullgrad(tpts),\n               "n_punkte": len(gut), "schichten": {}}\n        for key, lo, hi in HP_SCHICHTEN:\n            innen = [(a, p) for a, _t, p in gut if lo <= a < hi]\n            temps = [_hp_temp(p) for _a, p in innen if _hp_temp(p) is not None]\n            winds = [w for w in (_hp_wind(p) for _a, p in innen) if w is not None]\n            wd = ws = None\n            if winds:\n                sx = sum(s * math.sin(math.radians(d)) for d, s in winds) / len(winds)\n                sy = sum(s * math.cos(math.radians(d)) for d, s in winds) / len(winds)\n                ws = math.hypot(sx, sy)\n                wd = (math.degrees(math.atan2(sx, sy)) + 360.0) % 360.0\n            out["schichten"][key] = {\n                "a": _median([a for a, _p in innen]) if innen else None,\n                "oat": _median(temps) if temps else None, "n_t": len(temps),\n                "wd": wd, "ws": ws, "n_w": len(winds), "n_pkt": len(innen)}\n        return out\n    except Exception:\n        try:\n            _S["fehler"] += 1\n        except Exception:\n            pass\n        return None\n# ===== /hoehenprofilSonde =====\n'

ADSB_BLOCK = '\n\n# ===== hoehenprofilSonde: frische Wettersonden-Aufstiegsdaten (<= 3 h) ergaenzen das Hoehenprofil (Schichten Tief/Mittel/Jet, Nullgradgrenze),\n# gehen ueber den Ring an die Kurzprognose (3-12 h) und liefern die Profil-Abdeckung mit/ohne Sonde. Ohne frische Sonde oder bei Fehler: exakt wie bisher. =====\nHP_MARKER = "hoehenprofil-sonde"\nHP_DUENN = 3            # weniger als 3 Flugzeuge mit Wert in der Schicht = "duenn" -> Sonde hat Vorrang\nHP_SONDE_GEWICHT = 3.0  # bei >= 3 Flugzeugen: gewichtetes Mittel, Sonde zaehlt wie 3 Flugzeuge\nHP_PUNKTE = 7           # Abdeckung: 3 Schichten x (Temperatur + Wind) + Nullgradgrenze = 7 Messpunkte\n_HP_CACHE = {"t": None, "v": None}\n_hp_status_orig = status\n_hp_feed_orig = feed\n_hp_ng_merken_orig = ng_merken\n_hp_html_orig = html_karte\n_hp_ring_orig = ring_eintraege\n\n\ndef _hp_sonde(now):\n    """Frische Sonde aus wetter_mos.sonde_hoehenprofil_schichten (5 s Cache). -> dict oder None. Wirft nie."""\n    try:\n        c = _HP_CACHE\n        if c["t"] is not None and 0 <= now - c["t"] <= 5.0:\n            return c["v"]\n        import sys as _s\n        wm = _s.modules.get("wetter_mos")\n        if wm is None:\n            import wetter_mos as wm  # noqa: F811\n        fn = getattr(wm, "sonde_hoehenprofil_schichten", None)\n        v = fn(now) if callable(fn) else None\n        if not (isinstance(v, dict) and isinstance(v.get("schichten"), dict)):\n            v = None\n        c["t"], c["v"] = now, v\n        return v\n    except Exception:\n        return None\n\n\ndef _hp_blend_wind(wd1, ws1, w1, wd2, ws2, w2):\n    e = (w1 * ws1 * math.sin(math.radians(wd1)) + w2 * ws2 * math.sin(math.radians(wd2))) / (w1 + w2)\n    n = (w1 * ws1 * math.cos(math.radians(wd1)) + w2 * ws2 * math.cos(math.radians(wd2))) / (w1 + w2)\n    return (math.degrees(math.atan2(e, n)) + 360.0) % 360.0, math.hypot(e, n)\n\n\ndef _hp_misch(sch, so):\n    """EHS-Schichten + Sondenprofil -> (neue Schichtliste, Anzahl Schichten mit Sonde). Wirft nie nach aussen (Aufrufer faengt).\n    Temperatur: EHS fehlt oder < 3 Flugzeuge mit Temperatur -> Sonde; sonst gewichtetes Mittel (Sonde = 3 Flugzeuge).\n    Wind: EHS fehlt oder < 3 Flugzeuge mit Wind -> Sonde; sonst gewichtetes Vektormittel. n bleibt die Flugzeugzahl."""\n    neu = [dict(s) for s in sch]\n    genutzt = 0\n    ss = (so or {}).get("schichten") or {}\n    for s in neu:\n        q = ss.get(s.get("key"))\n        if s.get("key") == "boden" or not isinstance(q, dict):\n            continue\n        te = we = False\n        st, sa = _num(q.get("oat")), _num(q.get("a"))\n        if st is not None:\n            et, nt = _num(s.get("oat")), int(_num(s.get("n_t")) or 0)\n            if et is None:\n                s["oat"], s["quelle_t"] = st, "Sonde"\n                s["n_t"] = max(nt, 1)\n                if _num(s.get("a")) is None and sa is not None:\n                    s["a"] = sa\n                te = True\n            elif nt < HP_DUENN:\n                s["oat"], s["ehs_oat"], s["quelle_t"] = st, et, "EHS+Sonde"\n                te = True\n            else:\n                s["oat"], s["ehs_oat"], s["quelle_t"] = (nt * et + HP_SONDE_GEWICHT * st) / (nt + HP_SONDE_GEWICHT), et, "EHS+Sonde"\n                te = True\n        swd, sws = _num(q.get("wd")), _num(q.get("ws"))\n        if swd is not None and sws is not None:\n            ewd, ews, nw = _num(s.get("wd")), _num(s.get("ws")), int(_num(s.get("n_w")) or 0)\n            if ewd is None or ews is None:\n                s["wd"], s["ws"], s["quelle_w"] = swd, sws, "Sonde"\n                if _num(s.get("a")) is None and sa is not None:\n                    s["a"] = sa\n                we = True\n            elif nw < HP_DUENN:\n                s["wd"], s["ws"], s["ehs_wd"], s["ehs_ws"], s["quelle_w"] = swd, sws, ewd, ews, "EHS+Sonde"\n                we = True\n            else:\n                bwd, bws = _hp_blend_wind(ewd, ews, float(nw), swd, sws, HP_SONDE_GEWICHT)\n                s["wd"], s["ws"], s["ehs_wd"], s["ehs_ws"], s["quelle_w"] = bwd, bws, ewd, ews, "EHS+Sonde"\n                we = True\n        if te or we:\n            s["sonde"] = True\n            s["sonde_pkt"] = int(_num(q.get("n_pkt")) or 0)\n            genutzt += 1\n    return neu, genutzt\n\n\ndef _hp_ng_text(z):\n    return "%s m" % _zahl(round(z / 10.0) * 10)\n\n\ndef _hp_abdeckung(sch, ng_m):\n    """Belegte Messpunkte von 7: Temperatur und Wind je Schicht Tief/Mittel/Jet + Nullgradgrenze."""\n    k = 0\n    for s in sch or []:\n        if s.get("key") in ("tief", "mittel", "jet"):\n            k += 1 if _num(s.get("oat")) is not None else 0\n            k += 1 if (_num(s.get("wd")) is not None and _num(s.get("ws")) is not None) else 0\n    k += 1 if _num(ng_m) is not None else 0\n    return k\n\n\ndef _hp_pct(k):\n    return int(round(100.0 * k / HP_PUNKTE))\n\n\ndef _hp_rechnen(obs, now, b, so):\n    """-> (sch_ehs, ng_ehs, sch_neu, ng_neu(m,text,quelle), genutzt, abdeckung)"""\n    sch0 = schichten(obs, now, b)\n    ng0 = nullgrad(sch0)\n    k0 = _hp_abdeckung(sch0, ng0[0])\n    if so is None:\n        abd = {"punkte": HP_PUNKTE, "ohne_sonde": k0, "mit_sonde": k0, "abdeckung_ohne_sonde_pct": _hp_pct(k0),\n               "abdeckung_mit_sonde_pct": _hp_pct(k0), "delta_pct": 0, "sonde_aktiv": False,\n               "text": "Profil-Abdeckung %d %% (nur EHS)" % _hp_pct(k0)}\n        return sch0, ng0, sch0, (ng0[0], ng0[1], "EHS"), 0, abd\n    sch1, genutzt = _hp_misch(sch0, so)\n    ng1 = nullgrad(sch1)\n    sng = _num(so.get("nullgrad_m"))\n    if sng is not None and 0.0 <= sng <= 20000.0:\n        q = "EHS+Sonde" if ng0[0] is not None else "Sonde"\n        ngn = (sng, _hp_ng_text(sng) + " · " + q, q)\n    else:\n        ngn = (ng1[0], ng1[1], "EHS")\n    k1 = _hp_abdeckung(sch1, ngn[0])\n    p0, p1 = _hp_pct(k0), _hp_pct(k1)\n    if p1 > p0:\n        txt = "Profil-Abdeckung %d %% (ohne Sonde %d %%, +%d %%)" % (p1, p0, p1 - p0)\n    else:\n        txt = "Profil-Abdeckung %d %% (EHS + Sonde)" % p1\n    abd = {"punkte": HP_PUNKTE, "ohne_sonde": k0, "mit_sonde": k1, "abdeckung_ohne_sonde_pct": p0,\n           "abdeckung_mit_sonde_pct": p1, "delta_pct": p1 - p0, "sonde_aktiv": True, "text": txt}\n    return sch0, ng0, sch1, ngn, genutzt, abd\n\n\ndef status(now=None):\n    st = _hp_status_orig(now)\n    try:\n        if not isinstance(st, dict) or not st.get("ok") or not isinstance(st.get("schichten"), list):\n            return st\n        n = time.time() if now is None else now\n        so = _hp_sonde(n)\n        with _LOCK:\n            obs = list(_OBS)\n        b = _boden()\n        sch0, ng0, sch1, ngn, genutzt, abd = _hp_rechnen(obs, n, b, so)\n        st["abdeckung"] = abd\n        if so is None:\n            return st\n        st["schichten"] = sch1\n        alt_tr = (st.get("nullgrad") or {}).get("trend")\n        if ngn[2] != "EHS":\n            st["nullgrad"] = {"m": ngn[0], "text": ngn[1], "trend": _ng_trend_status(ngn[0], n), "quelle": ngn[2],\n                              "ehs_m": ng0[0], "ehs_text": ng0[1]}\n        else:\n            st["nullgrad"] = dict(st.get("nullgrad") or {}, quelle="EHS")\n        if ngn[0] != ng0[0]:\n            st["schneefallgrenze"] = _sf_status(ngn[0], n, _sf_boden_c(sch1))\n        st["inversion"] = inversionen(sch1)\n        st["wind"] = wind_lage(sch1)\n        st["sonde"] = {"aktiv": True, "sid": so.get("sid"), "alter_min": int(round(float(so.get("alter_s") or 0) / 60.0)),\n                       "nullgrad_m": so.get("nullgrad_m"), "schichten": genutzt, "marker": HP_MARKER}\n        return st\n    except Exception:\n        return st\n\n\ndef _hp_ring(sch1, ngn, now, obs, atis_qnh, so):\n    es = _hp_ring_orig(sch1, now, obs, atis_qnh)\n    if so is None:\n        return es\n    out = []\n    vorhand = set()\n    for e in es:\n        if e.get("k") == "hoehe":\n            vorhand.add(int(e.get("a", -1)))\n        if e.get("k") == "frz" and ngn[2] != "EHS":\n            continue\n        out.append(e)\n    for s in sch1:\n        # Schicht mit Sonde, aber < 2 Flugzeuge: trotzdem an die Kurzprognose (bisher nur ab 2 Flugzeugen)\n        if s.get("key") == "boden" or not s.get("sonde") or s.get("n", 0) >= 2 or _num(s.get("a")) is None:\n            continue\n        if s.get("oat") is None and s.get("wd") is None:\n            continue\n        e = {"t": now, "k": "hoehe", "a": int(round(s["a"])), "f": "Sonde", "src": "ehs", "n": s.get("n", 0)}\n        if s.get("wd") is not None and s.get("ws") is not None:\n            e.update(wd=round(float(s["wd"]), 1), ws=round(float(s["ws"]), 1))\n        if s.get("oat") is not None:\n            e["tc"] = round(float(s["oat"]), 1)\n        if s.get("la") is not None and s.get("lo") is not None:\n            e.update(la=round(s["la"], 4), lo=round(s["lo"], 4))\n        out.append(e)\n    if ngn[2] != "EHS" and ngn[0] is not None and ngn[0] >= 0:\n        out.append({"t": now, "k": "frz", "z": int(round(ngn[0])), "src": "ehs", "f": "Sonde"})\n    return out\n\n\ndef feed(now=None, force=False):\n    now = time.time() if now is None else now\n    f = _ST.get("feed")\n    if not callable(f) or (not force and now - float(_ST.get("feed_t") or 0) < FEED_S):\n        return 0\n    so = _hp_sonde(now)\n    if so is None:\n        return _hp_feed_orig(now, force)\n    try:\n        b = _boden()\n        with _LOCK:\n            obs = list(_OBS)\n        _s0, _n0, sch1, ngn, _g, _a = _hp_rechnen(obs, now, b, so)\n        es = _hp_ring(sch1, ngn, now, obs, b.get("qnh") if b else None, so)\n        _ST["feed_t"] = now\n        if es:\n            f(es, now)\n            _ST["feed_n"] = int(_ST.get("feed_n") or 0) + len(es)\n        return len(es)\n    except Exception:\n        _ST["fehler"] += 1\n        return 0\n\n\ndef ng_merken(now=None):\n    try:\n        now = time.time() if now is None else now\n        so = _hp_sonde(now)\n        if so is None:\n            return _hp_ng_merken_orig(now)\n        with _LOCK:\n            obs = list(_OBS)\n        z = _hp_rechnen(obs, now, _boden(), so)[3][0]\n        if z is None:\n            return False\n        with _LOCK:\n            while _NG and _NG[-1][0] > now:\n                _NG.pop()\n            if _NG and now - _NG[-1][0] < NG_TAKT_S:\n                return False\n            _NG.append((now, float(z)))\n            while _NG and now - _NG[0][0] > NG_HALT_S:\n                _NG.popleft()\n        return True\n    except Exception:\n        return _hp_ng_merken_orig(now)\n\n\ndef html_karte(st):\n    h0 = _hp_html_orig(st)\n    try:\n        if not isinstance(st, dict) or not st.get("ok") or not isinstance(st.get("abdeckung"), dict):\n            return h0\n        h = h0\n        sonde_da = bool((st.get("sonde") or {}).get("aktiv"))\n        if sonde_da:\n            h = h.replace("Höhenprofil über Kalchreuth (EHS, 15 min)", "Höhenprofil über Kalchreuth (EHS 15 min + Sonde)", 1)\n            rows = h.split("<tr ")\n            lay = [s for s in reversed(st.get("schichten") or [])]\n            # rows[0] = Tabellenanfang, danach je Schicht eine Zeile in Reihenfolge lay\n            for i, s in enumerate(lay):\n                if i + 1 >= len(rows) or not s.get("sonde"):\n                    continue\n                alt = (\'<td style="padding:2px 0;white-space:nowrap;color:#64748b;text-align:right">%d Fl.</td>\' % s["n"])\n                lab = ("%d Fl.<br>+ Sonde" % s["n"]) if s.get("n") else "Sonde"\n                neu = \'<td style="padding:2px 0;color:#7dd3fc;text-align:right;white-space:nowrap">%s</td>\' % lab\n                if alt in rows[i + 1]:\n                    rows[i + 1] = rows[i + 1].replace(alt, neu, 1)\n            h = "<tr ".join(rows)\n        abd = st["abdeckung"]\n        anker = \'<div class="small">Stand \'\n        if anker in h:\n            h = h.replace(anker, \'<div class="small" style="overflow-wrap:anywhere">%s</div>\' % _e(abd.get("text") or "") + anker, 1)\n        return h\n    except Exception:\n        return h0\n# ===== /hoehenprofilSonde =====\n'


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _uid_gid():
    try:
        pw = pwd.getpwnam(OWNER_USER)
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _atomic_write(path: str, text: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    mode, uid, gid = 0o644, None, None
    if os.path.exists(path):
        st = os.stat(path)
        mode, uid, gid = st.st_mode & 0o777, st.st_uid, st.st_gid
    else:
        uid, gid = _uid_gid()
    fd, tmp = tempfile.mkstemp(prefix=".tmp-" + MARKER + "-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        if os.geteuid() == 0 and uid is not None:
            os.chown(tmp, uid, gid)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _run(cmd, timeout=30.0):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _http(url, timeout=25.0):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as r:
            return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, b"", ({k.lower(): v for k, v in exc.headers.items()} if exc.headers else {})
    except Exception:
        return 0, b"", {}


def _port(app_dir: str) -> int:
    try:
        m = re.search(r"(?m)^\s*DASHBOARD_PORT\s*=\s*(\d+)", _read(os.path.join(app_dir, "config.py")))
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def insert_block(text: str, block: str, fname: str) -> tuple[str, int]:
    if BLOCK in text:
        if text.count(BLOCK) != 1:
            raise RuntimeError(f"{fname}: Marker {text.count(BLOCK)}x vorhanden")
        return text, 0
    lines = text.splitlines(keepends=True)
    idx = [i for i, l in enumerate(lines) if l.startswith('if __name__ == "__main__":')]
    if len(idx) != 1:
        raise RuntimeError(f"{fname}: Einfuegestelle (if __name__) nicht eindeutig ({len(idx)}x)")
    i = idx[0]
    pre = "".join(lines[:i]).rstrip("\n") + "\n\n"
    new = pre + block.strip("\n") + "\n\n\n" + "".join(lines[i:])
    ast.parse(new)
    return new, 1


def patch_mos(text):
    return insert_block(text, MOS_BLOCK, "wetter_mos.py")


def patch_adsb(text):
    for need in ("def schichten(", "def nullgrad(", "def status(", "def feed(", "def ng_merken(", "def html_karte(", "def ring_eintraege("):
        if need not in text:
            raise RuntimeError("adsb_erweitert.py: %s fehlt (unerwarteter Stand)" % need)
    return insert_block(text, ADSB_BLOCK, "adsb_erweitert.py")


def apply_files(app_dir: str) -> dict:
    res = {}
    for fn, pf in (("wetter_mos.py", patch_mos), ("adsb_erweitert.py", patch_adsb)):
        p = os.path.join(app_dir, fn)
        old = _read(p)
        new, n = pf(old)
        if n:
            _atomic_write(p, new)
        res[fn] = n
    return res


def rollback(backup_dir: str, targets: dict) -> None:
    uid, gid = _uid_gid()
    for name, dst in targets.items():
        src = os.path.join(backup_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, dst)
            if os.geteuid() == 0 and uid is not None:
                os.chown(dst, uid, gid)


def verify_live(port: int, since_ts: str) -> dict:
    base = f"http://127.0.0.1:{port}"
    t0 = time.monotonic()
    st_root, hdrs = 0, {}
    while time.monotonic() < t0 + 120.0:
        st, _b, h = _http(f"{base}/", timeout=25.0)
        if st == 200:
            st_root, hdrs = st, h
            break
        time.sleep(2.0)
    boot_s = round(time.monotonic() - t0, 1)
    if st_root != 200:
        raise RuntimeError(f"GET / nicht erreichbar innerhalb 120 s (status={st_root})")
    ok, miss = 0, []
    for hn, exp in REQUIRED_SECURITY_HEADERS:
        v = hdrs.get(hn, "")
        if exp.lower() in v.lower():
            ok += 1
        else:
            miss.append(f"{hn}={v!r}")
    if ok != 5:
        raise RuntimeError(f"Sicherheits-Header unvollstaendig ({ok}/5): {miss}")
    codes = {}
    for ep in ("/adsb", "/wetter", "/umwelt", "/api/adsb/pro"):
        st, _b, _h = _http(base + ep, timeout=30.0)
        codes[ep] = st
        if st != 200:
            raise RuntimeError(f"GET {ep} status={st}")
    st, body, _h = _http(base + "/api/adsb/pro?html=1", timeout=30.0)
    import json
    try:
        j = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        j = {}
    if st != 200 or not j.get("ok") or not isinstance(j.get("abdeckung"), dict):
        raise RuntimeError(f"/api/adsb/pro ohne Abdeckung (status={st}, ok={j.get('ok')})")
    karte = ((j.get("html") or {}).get("karte") or "")
    if "Profil-Abdeckung" not in karte:
        raise RuntimeError("/adsb Hoehenprofil-Karte ohne Profil-Abdeckung")
    rc, out, _ = _run(["systemctl", "is-active", ALFA_SERVICE], timeout=10.0)
    alfa = (out or "").strip()
    if alfa != "active":
        raise RuntimeError(f"{ALFA_SERVICE} nicht active: {alfa or rc}")
    rc, out, _ = _run(["journalctl", "-u", DASH_SERVICE, "--since", since_ts, "--no-pager"], timeout=15.0)
    tb = out.count("Traceback (most recent call last):") if rc == 0 else -1
    if tb > 0:
        raise RuntimeError(f"Tracebacks im Journal von {DASH_SERVICE}: {tb}")
    a = j["abdeckung"]
    return {"boot_s": boot_s, "headers": f"{ok}/5", "adsb": codes["/adsb"], "wetter": codes["/wetter"],
            "alfa": alfa, "tracebacks": tb, "abdeckung": a.get("text"), "sonde": "aktiv" if a.get("sonde_aktiv") else "keine"}


def main() -> int:
    p = argparse.ArgumentParser(description=f"{MARKER} Patch-Skript")
    p.add_argument("--app-dir", default=DEFAULT_APP_DIR)
    p.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT)
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--no-restart", action="store_true")
    a = p.parse_args()
    if a.selftest:
        return run_selftest()
    app_dir = os.path.abspath(a.app_dir)
    for fn in ("wetter_mos.py", "adsb_erweitert.py", "dashboard.py"):
        if not os.path.isfile(os.path.join(app_dir, fn)):
            print(f"FEHLER {MARKER}: {fn} fehlt in {app_dir}", file=sys.stderr)
            return 1
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(a.backup_root, f"{MARKER}-{ts}")
    targets = {fn: os.path.join(app_dir, fn) for fn in ("wetter_mos.py", "adsb_erweitert.py")}
    os.makedirs(backup_dir, exist_ok=True)
    uid, gid = _uid_gid()
    if os.geteuid() == 0 and uid is not None:
        os.chown(backup_dir, uid, gid)
    for name, src in targets.items():
        shutil.copy2(src, os.path.join(backup_dir, name))
        if os.geteuid() == 0 and uid is not None:
            os.chown(os.path.join(backup_dir, name), uid, gid)
    changed = False
    try:
        stats = apply_files(app_dir)
        changed = any(stats.values())
        since = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if changed and not a.no_restart:
            rc, _o, err = _run(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
            if rc != 0:
                raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen (rc={rc}): {err.strip()}")
        info = verify_live(_port(app_dir), since) if not a.no_restart else {"no_restart": True}
        parts = [f"{k}={v}" for k, v in info.items()]
        parts.append("changes=mos:%d/adsb:%d" % (stats["wetter_mos.py"], stats["adsb_erweitert.py"]))
        parts.append(f"backup={backup_dir}" if changed else "bereits_installiert")
        print(f"OK {MARKER}: " + ", ".join(parts))
        return 0
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> automatischer Rollback aus {backup_dir}", file=sys.stderr)
        rollback(backup_dir, targets)
        if changed and not a.no_restart:
            _run(["systemctl", "restart", DASH_SERVICE], timeout=45.0)
        return 1


def run_selftest() -> int:
    import importlib
    import json
    n_ok = 0
    tmp = tempfile.mkdtemp(prefix=MARKER + "-st-")
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        src_dir = None
        for c in ("/workspace/hoehenprofil-sonde", here):
            if os.path.isfile(os.path.join(c, "adsb_erweitert.py")) and os.path.isfile(os.path.join(c, "wetter_mos.py")):
                src_dir = c
                break
        app = os.path.join(tmp, "app")
        os.makedirs(app)
        for fn in ("adsb_erweitert.py", "wetter_mos.py", "adsb_sonder_offline.json", "dashboard.py", "fullcheck.sh"):
            shutil.copy2(os.path.join(src_dir, fn), os.path.join(app, fn))
        adsb, mos = os.path.join(app, "adsb_erweitert.py"), os.path.join(app, "wetter_mos.py")
        assert _sha256_file(adsb)[:16] == BASE_ADSB_SHA16, "Basis adsb_erweitert abweichend"
        assert _sha256_file(mos)[:16] == BASE_MOS_SHA16, "Basis wetter_mos abweichend"
        dash0, fc0 = _sha256_file(os.path.join(app, "dashboard.py")), _sha256_file(os.path.join(app, "fullcheck.sh"))
        orig = {f: _sha256_file(os.path.join(app, f)) for f in ("adsb_erweitert.py", "wetter_mos.py")}

        # Referenz ohne Patch (Verhalten "bisher")
        sys.path.insert(0, app)
        ax0 = importlib.import_module("adsb_erweitert")
        now = 1798000000.0

        def ob(i, alt, oat=None, wd=None, ws=None, t=None):
            return {"t": now - 60 if t is None else t, "hex": "h%d" % i, "a": alt, "oat": oat, "wd": wd, "ws": ws,
                    "q": "ehs", "qnh": None, "la": 49.5, "lo": 11.1}
        # Szenario wie Screenshot: Tief 2 Fl. ohne Temperatur, Mittel 3 Fl., Jet 25 Fl.
        OBS = [ob(1, 2000, None, 315, 39), ob(2, 2500, None, 315, 39)]
        OBS += [ob(10 + k, 5000, -34.5, 315, 35) for k in range(3)]
        OBS += [ob(100 + k, 10000, -53.0, 0, 68) for k in range(4)]
        BODEN = {"tc": 3.0, "qnh": 1016, "wd": 270, "ws": 7, "quelle": "EDDN-ATIS"}
        ref_sch = ax0.schichten(OBS, now, BODEN)
        ref_ng = ax0.nullgrad(ref_sch)
        ref_html = ax0.html_karte({"ok": True, "schichten": ref_sch, "nullgrad": {"m": ref_ng[0], "text": ref_ng[1]}, "stand": "00:27", "n_obs": 9, "feed": {"n": 17}})
        ref_ring = ax0.ring_eintraege(ref_sch, now, OBS, 1016)
        sys.modules.pop("adsb_erweitert", None)

        # 1 Patch + Syntax
        st1 = apply_files(app)
        assert st1 == {"wetter_mos.py": 1, "adsb_erweitert.py": 1}, st1
        for p in (adsb, mos):
            rc, _o, e = _run([sys.executable, "-W", "error", "-m", "py_compile", p])
            assert rc == 0, e
        n_ok += 1
        print("1 Patch + Syntax ok")

        # 2 Idempotenz
        h = {f: _sha256_file(os.path.join(app, f)) for f in orig}
        assert apply_files(app) == {"wetter_mos.py": 0, "adsb_erweitert.py": 0}
        assert h == {f: _sha256_file(os.path.join(app, f)) for f in orig}
        n_ok += 1
        print("2 Idempotenz ok")

        # 3 dashboard.py / fullcheck.sh unveraendert, keine Neustart-Sperre
        assert _sha256_file(os.path.join(app, "dashboard.py")) == dash0
        assert _sha256_file(os.path.join(app, "fullcheck.sh")) == fc0
        me = _read(os.path.abspath(__file__))
        assert not re.search(r"(?i)sperr(e|en)?[-_ ]?minute|neustart[-_ ]?sperre\s*[:=]|minute\s*(in|not in)\s*\(", me.split("def run_selftest")[0].replace("Keine Neustart-Sperre", ""))
        n_ok += 1
        print("3 dashboard/fullcheck unveraendert, keine Neustart-Sperre ok")

        ax = importlib.import_module("adsb_erweitert")
        wm = importlib.import_module("wetter_mos")
        ax._ST["boden"] = lambda: BODEN

        def set_obs(obs):
            with ax._LOCK:
                ax._OBS.clear()
                ax._OBS.extend(obs)

        def set_sonde(punkte, sid="S1", t_off=0.0):
            with wm._SONDE_LOCK:
                wm._SONDEN_RAM.clear()
                if punkte is not None:
                    wm._SONDEN_RAM[sid] = {"serial": sid, "punkte": [(dict(p, t=p["t"] + t_off) if isinstance(p, dict) and "t" in p else p) for p in punkte], "nullgrad_m": None}
            ax._HP_CACHE["t"] = None

        def profil(t0, mit_tief_temp=True, bis=11000):
            pts = []
            alt = 450.0
            k = 0
            while alt <= bis:
                tc = 3.0 - 6.5 * (alt - 432.0) / 1000.0
                p = {"t": t0 + k * 10, "alt": alt, "lat": 49.6, "lon": 11.2, "temp": (tc if (mit_tief_temp or not (1000 <= alt < 3000)) else None),
                     "hum": 60.0, "pres": 900.0, "vel_h": 10.0, "heading": 90.0}   # zieht nach Osten -> Wind aus West (270)
                pts.append(p)
                alt += 150.0
                k += 1
            return pts

        set_obs(OBS)
        # 4 ohne Sonde: identisch zu bisher
        set_sonde(None)
        s = ax.status(now)
        assert s["ok"] and s["schichten"] == ref_sch and s["nullgrad"]["m"] == ref_ng[0] and s["nullgrad"]["text"] == ref_ng[1], s["nullgrad"]
        assert not any(x.get("sonde") for x in s["schichten"]) and "sonde" not in s
        htm = ax.html_karte(s)
        assert htm.replace('<div class="small" style="overflow-wrap:anywhere">%s</div>' % s["abdeckung"]["text"], "", 1) == ax._hp_html_orig(s)
        assert "Profil-Abdeckung" not in ref_html
        assert ax._hp_ring_orig(ref_sch, now, OBS, 1016) == ref_ring
        n_ok += 1
        print("4 ohne Sonde identisch ok:", s["abdeckung"]["text"])

        # 5 Abdeckung ohne Sonde < 100 % (Tief-Temperatur fehlt, Nullgrad aus EHS vorhanden?)
        a0 = s["abdeckung"]
        assert a0["sonde_aktiv"] is False and a0["text"] == "Profil-Abdeckung %d %% (nur EHS)" % a0["abdeckung_ohne_sonde_pct"]
        tief0 = [x for x in ref_sch if x["key"] == "tief"][0]
        assert tief0["oat"] is None
        n_ok += 1
        print("5", a0)

        # 6 frische Sonde: Tief-Luecke gefuellt
        pts = profil(now - 1800)
        set_sonde(pts)
        so = wm.sonde_hoehenprofil_schichten(now)
        assert so and so["sid"] == "S1" and so["schichten"]["tief"]["oat"] is not None, so
        s = ax.status(now)
        tief = [x for x in s["schichten"] if x["key"] == "tief"][0]
        assert tief["oat"] is not None and tief["quelle_t"] == "Sonde" and tief["n"] == 2 and tief["n_t"] >= 1, tief
        assert abs(tief["wd"] - 270.0) < 1.0 and tief["quelle_w"] == "EHS+Sonde", tief   # 2 Fl. -> duenn -> Sonde
        n_ok += 1
        print("6 Tief gefuellt ok:", round(tief["oat"], 2), tief["quelle_t"])

        # 7 Mittel (3 Fl.) gewichtet, Jet gewichtet; Sonde markiert
        mittel = [x for x in s["schichten"] if x["key"] == "mittel"][0]
        jet = [x for x in s["schichten"] if x["key"] == "jet"][0]
        sm = so["schichten"]["mittel"]["oat"]
        assert mittel["quelle_t"] == "EHS+Sonde" and abs(mittel["oat"] - (3 * -34.5 + 3 * sm) / 6.0) < 1e-6, mittel
        assert jet.get("sonde") and jet["n"] == 4
        n_ok += 1
        print("7 gewichtete Schichten ok")

        # 8 Nullgradgrenze aus Sonde (3 - 6,5 K/km -> 0 C bei 432+461.5 = ~893.5 m)
        ng = s["nullgrad"]
        assert ng["quelle"] in ("Sonde", "EHS+Sonde") and "Sonde" in ng["text"] and abs(ng["m"] - (432.0 + 3.0 / 6.5 * 1000.0)) < 30, ng
        n_ok += 1
        print("8 Nullgrad ok:", ng["text"], "EHS:", ng.get("ehs_text"))

        # 9 Abdeckung mit Sonde: 100 %, positives Delta, Text
        a1 = s["abdeckung"]
        assert a1["sonde_aktiv"] and a1["abdeckung_mit_sonde_pct"] == 100 and a1["abdeckung_ohne_sonde_pct"] < 100 and a1["delta_pct"] > 0, a1
        assert a1["text"] == "Profil-Abdeckung 100 %% (ohne Sonde %d %%, +%d %%)" % (a1["abdeckung_ohne_sonde_pct"], a1["delta_pct"]), a1
        htm = ax.html_karte(s)
        assert a1["text"] in htm and "overflow-wrap:anywhere" in htm and "+ Sonde" in htm and "EHS 15 min + Sonde" in htm, htm[:600]
        assert "an Kurzprognose" in htm
        json.dumps(s)
        n_ok += 1
        print("9", a1["text"])

        # 10 Sonde ohne Verbesserung -> "(EHS + Sonde)"
        voll = [ob(1, 2000, -7.0, 315, 39), ob(2, 2500, -8.0, 315, 39), ob(3, 2200, -7.5, 315, 39)] + OBS[2:]
        set_obs(voll)
        s = ax.status(now)
        a2 = s["abdeckung"]
        assert a2["abdeckung_ohne_sonde_pct"] == 100 and a2["text"] == "Profil-Abdeckung 100 % (EHS + Sonde)", a2
        tief = [x for x in s["schichten"] if x["key"] == "tief"][0]
        assert tief["quelle_t"] == "EHS+Sonde" and tief["oat"] != tief["ehs_oat"]
        n_ok += 1
        print("10", a2["text"])

        # 11 veraltete Sonde (> 3 h) -> wie ohne Sonde
        set_obs(OBS)
        set_sonde(pts, t_off=-(3 * 3600 + 120))
        assert wm.sonde_hoehenprofil_schichten(now) is None
        s = ax.status(now)
        assert s["schichten"] == ref_sch and s["abdeckung"]["sonde_aktiv"] is False and "sonde" not in s
        n_ok += 1
        print("11 veraltete Sonde ignoriert ok")

        # 12 Sonde nur mit Abstieg/ohne Messwerte -> ignoriert; kaputte Punkte -> kein Fehler
        set_sonde([{"t": now - 60, "alt": 2000, "temp": None, "vel_h": None, "heading": None}, "kaputt", {"alt": "x"}])
        assert wm.sonde_hoehenprofil_schichten(now) is None
        s = ax.status(now)
        assert s["ok"] and s["schichten"] == ref_sch
        n_ok += 1
        print("12 Sonde ohne Messwerte ok")

        # 13 wetter_mos nicht importierbar / Fehler -> fail-safe
        set_sonde(pts)
        saved = wm.sonde_hoehenprofil_schichten
        def boom(*a, **k):
            raise RuntimeError("x")
        wm.sonde_hoehenprofil_schichten = boom
        ax._HP_CACHE["t"] = None
        s = ax.status(now)
        assert s["ok"] and s["schichten"] == ref_sch and s["abdeckung"]["sonde_aktiv"] is False
        wm.sonde_hoehenprofil_schichten = saved
        ax._HP_CACHE["t"] = None
        n_ok += 1
        print("13 Fehler in Sonde -> fail-safe ok")

        # 14 Feed an Kurzprognose: Sonde liefert Tief-Schicht auch ... Tief hat 2 Fl., also schon bisher dabei; Schicht mit 1 Fl. testen
        eins = [ob(1, 2000, None, 315, 39)] + OBS[2:]
        set_obs(eins)
        got = []
        ax._ST["feed"] = lambda es, t: got.append(es)
        ax._ST["feed_t"] = 0.0
        set_sonde(None)
        ax.feed(now, force=True)
        ohne = [e for e in got[-1] if e.get("k") == "hoehe" and e["a"] < 3000]
        assert ohne == [], ohne
        got.clear()
        ax._ST["feed_t"] = 0.0
        set_sonde(pts)
        ax.feed(now, force=True)
        mit = [e for e in got[-1] if e.get("k") == "hoehe" and e["a"] < 3000]
        assert len(mit) == 1 and mit[0]["src"] == "ehs" and "tc" in mit[0] and "wd" in mit[0], got
        frz = [e for e in got[-1] if e.get("k") == "frz"]
        assert len(frz) == 1 and frz[0].get("f") == "Sonde" and abs(frz[0]["z"] - 893) < 30, frz
        ax._ST["feed"] = None
        n_ok += 1
        print("14 Ring/Kurzprognose ok:", mit[0], frz[0])

        # 15 ng_merken nutzt Sonden-Nullgrad
        with ax._LOCK:
            ax._NG.clear()
        assert ax.ng_merken(now)
        assert abs(ax._NG[-1][1] - 893) < 30, ax._NG
        n_ok += 1
        print("15 ng_merken ok")

        # 16 bestehende Selbsttests beider Module weiterhin ok
        set_sonde(None)
        set_obs([])
        r = ax.selftest()
        assert "ok" in str(r), r
        rc, o, e = _run([sys.executable, mos, "selftest"], timeout=120)
        assert rc == 0 and "ok" in o, (o[-300:], e[-300:])
        n_ok += 1
        print("16 Modul-Selbsttests ok")

        # 17 Rollback
        bak = os.path.join(tmp, "bak")
        os.makedirs(bak)
        # Backup aus Originalen: neu aus Quelle
        for f in orig:
            shutil.copy2(os.path.join(src_dir, f), os.path.join(bak, f))
        rollback(bak, {f: os.path.join(app, f) for f in orig})
        assert {f: _sha256_file(os.path.join(app, f)) for f in orig} == orig
        n_ok += 1
        print("17 Rollback ok")

        ziel = {f: (h[f][:16], os.path.getsize(os.path.join(bak, f))) for f in h}
        print(f"SELFTEST OK ({MARKER}): {n_ok}/17 Pruefungen bestanden; Ziel {ziel}")
        return 0
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print(f"SELFTEST FEHLER ({MARKER}) nach {n_ok} Pruefungen: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
