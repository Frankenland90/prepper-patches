#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-usbwache: USB-Wache-Kachel auf der System-Seite (/pi) kuerzer und zuklappbar (Frank, 05.12.2026).

Frank: 'USB-Wache ist viel zu lange, veraltete Eintraege und laesst sich nicht zuklappen, bitte besser loesen.'
Die Kachel ist serverseitig gerendert. Auf /pi (Navigation: System) haengt der Zusatzinfo-Pfeil, versteckt aber nur
die graue Hinweiszeile; das lange Protokoll bleibt sichtbar, das rote '!' leuchtet schon bei 'AN, 0 Eingriffe'.

Nur Anzeige, Logik und Eingriffe unveraendert, Lage unveraendert:
- Sichtbar bleiben Status (AN/AUS, Eingriffe x/4) und die Stick-Zeilen.
- Die doppelte graue Eingriffe-Zeile entfaellt.
- Protokoll in einem einklappbaren Bereich (ein Rahmen, Default zu): nur die letzten 5 Eintraege der letzten 7 Tage;
  aeltere bleiben in usbwache.json, nur unsichtbar.
- Sicherheitshinweis 'Nur Haupt-Hub 1-1 Port 1, nie USV, Airspy oder Hub 2.' gekuerzt im Einklappbereich.
- Rotes '!' im Kopf nur, wenn aktuell ein Stick fehlt oder in der letzten Stunde ein Eingriff lief.
- Der Kopf-Pfeil klappt die Zusatzinfos (Protokoll + Hinweis) zu; Zustand serverseitig in zusatzinfo.json (pi.usbw).

Dateien: dashboard.py (Kachel) und zusatzinfo.py (Regel pi.usbw). Neustart nur prepper-dashboard, dann
/api/sysboot/status loading=false (max 240 s). Live-Pruefung: /pi und /system 200, USB-Wache-Kachel vorhanden,
auf /pi mit einklappbarem Protokoll. Keine Zeitsperre. Keine USB-Resets. Keine Seriennummern in Ausgaben.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "usbwui"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("USBWUI_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("USBWUI_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5
HOLE = None
UHR = None
SCHLAF = None
RUN = None
GEHEIM = set()

DASH = "dashboard.py"
ZI = "zusatzinfo.py"
DATEIEN = (DASH, ZI)

START = {
    DASH: ("fd691d26157081a87135239c7a27e333b45539f81ff01b8e7da17fd646b36e2e", 1507089),
    ZI: ("539d781965475644de74bab95880f858cc1a9e9251802a90e6b7fb6fea642e93", 47203),
}
ENDE = {
    DASH: ("3c98297a9bc0a7d05d64b7ddaf4aad46eff8e804c8e6b02a0e3e0756dd8b4340", 1514621),
    ZI: ("7ab12c38d2361bf6b5db82e9088cb7d1a237c793f8846b1f7af36c22fdf1bead", 47079),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/pi", "/karte", "/mesh"]
APIS = ["/api/sdr/status", "/api/sdr/ui", "/api/lage_grund", "/api/zusatzinfo/status", "/api/sdr/noise", "/api/sdr/evlog"]
HINWEIS_404 = ["/api/funk433", "/api/sources"]


class Stop(Exception):
    pass


def jetzt():
    return UHR() if UHR is not None else time.time()


def schlaf(s):
    if SCHLAF is not None:
        SCHLAF(s)
    else:
        time.sleep(s)


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        try:
            return datetime.fromtimestamp(jetzt(), ZoneInfo("Europe/Berlin"))
        except Exception:
            pass
    return datetime.fromtimestamp(jetzt())


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


def lokal_text(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def merke_geheim(*werte):
    for w in werte:
        if isinstance(w, (str, int)) and not isinstance(w, bool):
            s = str(w).strip()
            if len(s) >= 4:
                GEHEIM.add(s)
                GEHEIM.add(s.upper())
                GEHEIM.add(s.lower())


def sn_paare():
    out = []
    for raw, neu in _SN_PAAR:
        alt = base64.b64decode(raw).decode("ascii")
        merke_geheim(alt, neu)
        out.append((alt, neu))
    return out


def maske(text):
    t = str(text)
    for s in sorted((x for x in GEHEIM if x), key=len, reverse=True):
        t = t.replace(s, "<SN>")
    return t


def maske_streng(text):
    t = maske(text)
    t = re.sub(r"\d{6,}", "***", t)
    return re.sub(r"\b[0-9A-Fa-f]{8,}\b", "***", t)


def ausgabe(*teile):
    print(maske(" ".join(str(x) for x in teile)), flush=True)


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name in ("journalctl", "pgrep", "which") or (name == "systemctl" and len(cmd) >= 3 and (
        cmd[1] == "show" or (cmd[1] == "restart" and cmd[2] in (D_SDR, D_DASH))))
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] in (D_SDR, D_DASH):
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:3]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


# ---------------------------------------------------------------- Patch

OLD_MARK = "\n# ===== /qrmWeg =====\n\nif __name__ == \"__main__\":\n"

USBWUI_BLOCK = '# ===== usbwUi: /pi USB-Wache kurz (Status + Sticks sichtbar, Protokoll 5/7 Tage einklappbar, Default zu); nur Anzeige, Logik und Lage unveraendert =====\nUSBW_SHOW_N = 5\nUSBW_SHOW_S = 7 * 86400\n_USBWUI_HINT = "Nur Haupt-Hub 1-1 Port 1, nie USV, Airspy oder Hub 2."\n\n_usbwui_orig_card = _usbw_card\n_USBWUI_CSS_ADD = (\n    "#usbwBox .usbw-st{display:flex;align-items:center;gap:8px;font-size:0.86rem;flex-wrap:wrap}"\n    "#usbwBox .usbw-more{margin-top:8px}"\n    "#usbwBox .usbw-log{margin:0}"\n    "#usbwBox .usbw-log>summary{cursor:pointer;color:#94a3b8;font-size:.75rem}"\n    "#usbwBox .usbw-s{color:#94a3b8;font-size:.75rem;margin-top:6px}"\n)\n\n\ndef _usbw_events_sichtbar(evs, now=None, n=None, fenster=None):\n    """Neueste Eintraege der letzten 7 Tage, hoechstens 5. Aeltere bleiben in der Datei. Wirft nicht."""\n    try:\n        now = _usbw_time.time() if now is None else now\n        n = USBW_SHOW_N if n is None else n\n        fenster = USBW_SHOW_S if fenster is None else fenster\n        out = []\n        for x in evs or []:\n            if not isinstance(x, dict):\n                continue\n            t = x.get("t")\n            if not isinstance(t, (int, float)) or isinstance(t, bool):\n                continue\n            if now - t > fenster or t - now > 60:\n                continue\n            out.append(x)\n            if len(out) >= n:\n                break\n        return out\n    except Exception as ex:\n        print("usbwUi Ereignisse:", ex, flush=True)\n        return []\n\n\ndef _usbw_card(v=None):\n    """Sichtbarer Status (AN/AUS, Eingriffe x/4) und Stick-Zeilen; Protokoll und Hinweis einklappbar. Wirft nicht."""\n    try:\n        if v is None:\n            v = _usbw_load_view()\n    except Exception:\n        v = None\n    if not isinstance(v, dict):\n        v = {"on": True, "rot": False, "events": [], "rows": [], "n_h": 0, "max_h": 4}\n    try:\n        e = _usbw_html.escape\n        rot = bool(v.get("rot"))\n        on = v.get("on") is not False\n        fehl = any(isinstance(r, dict) and not r.get("ok", True) for r in (v.get("rows") or []))\n        n_h = int(v.get("n_h") or 0)\n        max_h = int(v.get("max_h") or 4)\n        alert = bool(fehl or n_h > 0)\n        col = "#ef4444" if (rot or fehl) else ("#22c55e" if on else "#94a3b8")\n        lab = "ROT" if rot else ("AN" if on else "AUS")\n        cap = "Eingriffe in der letzten Stunde: %s / %s" % (n_h, max_h)\n        rows = "".join(\'<div class="usbw-r">%s</div>\' % e(str(r.get("txt") or "")[:160])\n                       for r in (v.get("rows") or [])[:8] if isinstance(r, dict))\n        sicht = _usbw_events_sichtbar(v.get("events") or [])\n        elist = "".join(\'<div class="usbw-e %s"><span class="usbw-t">%s</span> %s</div>\' % (\n            e(str(x.get("lvl") or "info")), e(str(x.get("hm") or "")), e(str(x.get("txt") or "")[:200])) for x in sicht)\n        if not elist:\n            elist = \'<div class="usbw-s">Keine Einträge der letzten 7 Tage.</div>\'\n        hint = v.get("hint") or ""\n        hint_html = (\'<div class="usbw-h" style="color:#ef4444;font-weight:600;margin:6px 0">%s</div>\' % e(str(hint)[:200])) if (rot and hint) else ""\n        more = (\n            \'<div class="usbw-more">\'\n            \'<details class="usbw-log"><summary>Protokoll (letzte 5, 7 Tage)</summary>\'\n            \'%s<div class="usbw-s">%s</div></details></div>\'\n            % (elist, e(_USBWUI_HINT))\n        )\n        cls = "card usbw-alert" if alert else "card"\n        attr = \' data-usbw-p="1"\' if alert else ""\n        return (\n            \'<div class="%s" id="usbwBox"%s style="margin-top:16px;border:1px solid #334155;border-radius:12px;padding:12px">\'\n            \'<div class="title">USB-Wache</div>\'\n            \'<div class="usbw-st"><span style="color:%s">●</span><b style="color:%s">%s</b> <span>%s</span></div>\'\n            "%s%s%s</div>"\n            % (cls, attr, col, col, e(lab), e(cap), hint_html, rows, more)\n        )\n    except Exception as ex:\n        print("usbwUi Kachel:", ex, flush=True)\n        try:\n            return _usbwui_orig_card(v)\n        except Exception:\n            return \'<div class="card" id="usbwBox"><div class="title">USB-Wache</div></div>\'\n\n\nif isinstance(globals().get("_USBW_CSS"), str) and "usbw-log" not in _USBW_CSS:\n    _USBW_CSS = _USBW_CSS.replace("</style>", _USBWUI_CSS_ADD + "</style>", 1) if "</style>" in _USBW_CSS else (_USBW_CSS + "<style id=\\"usbwui-css\\">" + _USBWUI_CSS_ADD + "</style>")\n\n\ndef selftest_usbwui():\n    now = _usbw_time.time()\n    ev_neu = [{"t": now - 3600, "hm": "12:00:00", "txt": "heute Hinweis", "lvl": "gelb"}]\n    ev_alt = [{"t": now - 8 * 86400, "hm": "20.11. 10:00", "txt": "alt vom 20.11.", "lvl": "gelb"}]\n    ev_viele = [{"t": now - i * 3600, "hm": "h%d" % i, "txt": "E%d" % i, "lvl": "ok"} for i in range(12)]\n    v0 = {"on": True, "rot": False, "events": ev_neu + ev_alt, "rows": [\n        {"name": "Stick 1", "ok": True, "txt": "Stick 1 da"},\n        {"name": "Stick 2", "ok": True, "txt": "Stick 2 da"},\n        {"name": "Stick 3", "ok": True, "txt": "Stick 3 da"},\n    ], "n_h": 0, "max_h": 4}\n    h0 = _usbw_card(v0)\n    assert h0.count(\'class="card"\') + h0.count("class=\\"card ") == 1 or h0.count(\'id="usbwBox"\') == 1\n    assert h0.count(\'id="usbwBox"\') == 1 and h0.count(\'class="card\') == 1\n    assert "USB-Wache" in h0 and "Stick 1 da" in h0 and "Stick 2 da" in h0 and "Stick 3 da" in h0\n    assert "AN" in h0 and "Eingriffe in der letzten Stunde: 0 / 4" in h0\n    assert "usbw-alert" not in h0 and \'data-usbw-p=\' not in h0\n    assert "heute Hinweis" in h0 and "alt vom 20.11." not in h0\n    assert h0.count("Eingriffe in der letzten Stunde") == 1\n    assert "Lage bleibt unberührt" not in h0 and "nie USV, Airspy oder Hub 2" in h0\n    assert "<details" in h0 and "usbw-more" in h0 and "usbw-log" in h0\n    assert \'open\' not in h0.split("<details")[1].split(">")[0]\n    vis = h0[:h0.find("<details")]\n    assert "Stick 1 da" in vis and "heute Hinweis" not in vis and "Haupt-Hub" not in vis\n    s = _usbw_events_sichtbar(ev_viele, now)\n    assert [x["txt"] for x in s] == ["E%d" % i for i in range(5)]\n    assert _usbw_events_sichtbar(None) == [] and _usbw_events_sichtbar([{"t": "x"}, {"hm": "1"}]) == []\n    v1 = dict(v0, n_h=1, events=[])\n    h1 = _usbw_card(v1)\n    assert "usbw-alert" in h1 and "Eingriffe in der letzten Stunde: 1 / 4" in h1\n    assert "Keine Einträge der letzten 7 Tage." in h1\n    v2 = dict(v0, rows=[{"name": "Stick 2", "ok": False, "txt": "Stick 2 fehlt seit 09:32:05"}])\n    h2 = _usbw_card(v2)\n    assert "usbw-alert" in h2 and "Stick 2 fehlt seit 09:32:05" in h2\n    v3 = {"on": True, "rot": True, "hint": "USB-Wache: Stundenlimit (4) erreicht", "n_h": 4, "max_h": 4,\n          "rows": [{"name": "Stick 2", "ok": False, "txt": "Stick 2 fehlt seit 22:46"}],\n          "events": [{"t": now - 10, "hm": "22:46:10", "act": "cycle", "txt": "uhubctl nur -l 1-1 -p 1", "lvl": "gelb"}]}\n    h3 = _usbw_card(v3)\n    assert "ROT" in h3 and "22:46:10" in h3 and "Stundenlimit" in h3 and "90000012" not in h3\n    assert "usbw-alert" in h3 and h3.count(\'class="card\') == 1\n    return "usbwui ok (Status und Sticks sichtbar, Protokoll 5/7 Tage einklappbar und zu, Hinweis im Einklappbereich, ! nur bei fehlendem Stick oder Eingriff in der letzten Stunde)"\n\n\ntry:\n    _USBWUI = {"selftest": selftest_usbwui()}\n    print("usbwUi aktiv: %s" % _USBWUI["selftest"], flush=True)\nexcept Exception as _usbwui_e:\n    _USBWUI = {"selftest": "FEHLER %s" % _usbwui_e}\n    print("usbwUi FEHLER (alte Kachel bleibt):", _usbwui_e, flush=True)\n# ===== /usbwUi =====\n'

OLD_ZI = '        _r("pi.usbw", [_C + ".small"], keep=[], qc=[_C + "div:nth-of-type(2)", _C + ".small"],\n           qt=[[_C + "div:nth-of-type(2)", "^(?!\\\\s*\\u25cf\\\\s*USB-Wache aktiv, keine Eingriffe)\\\\S"]], id="usbwBox"),'
NEW_ZI = '        _r("pi.usbw", [".usbw-more"], keep=[], q=["#usbwBox.usbw-alert"], id="usbwBox"),'


def _eingefuegt(text):
    return "# ===== usbwUi:" in text and "def selftest_usbwui(" in text and "# ===== /usbwUi =====" in text


def patch_dashboard(text):
    if _eingefuegt(text) and text.count("def selftest_usbwui(") == 1:
        return text, ["dashboard.py bereits auf usbwui"]
    if text.count(OLD_MARK) != 1:
        raise Stop("STOP %s: Einfuegemarke /qrmWeg + __main__ nicht eindeutig (%d) - nichts geaendert" % (DASH, text.count(OLD_MARK)))
    neu = text.replace(OLD_MARK, "\n# ===== /qrmWeg =====\n\n" + USBWUI_BLOCK + "\n\nif __name__ == \"__main__\":\n", 1)
    if not _eingefuegt(neu) or neu.count("# ===== usbwUi:") != 1:
        raise Stop("STOP %s: usbwUi-Block nicht eindeutig eingefuegt - nichts geaendert" % DASH)
    return neu, ["USB-Wache: Status und Sticks sichtbar, Protokoll (5 Eintraege, 7 Tage) einklappbar und zu"]


def patch_zusatzinfo(text):
    if NEW_ZI in text and text.count(NEW_ZI) == 1 and OLD_ZI not in text:
        return text, ["zusatzinfo.py bereits auf usbwui (Regel pi.usbw)"]
    if text.count(OLD_ZI) != 1:
        raise Stop("STOP %s: Regel pi.usbw nicht eindeutig (%d) - nichts geaendert" % (ZI, text.count(OLD_ZI)))
    if NEW_ZI in text:
        raise Stop("STOP %s: neue Regel schon vorhanden, alte noch da - nichts geaendert" % ZI)
    neu = text.replace(OLD_ZI, NEW_ZI, 1)
    if neu.count(NEW_ZI) != 1 or OLD_ZI in neu:
        raise Stop("STOP %s: Regel pi.usbw nicht eindeutig ersetzt - nichts geaendert" % ZI)
    return neu, ["Zusatzinfo-Regel pi.usbw: Protokoll zuklappbar, ! nur bei fehlendem Stick oder Eingriff"]


def patch_text(name, text):
    if name == DASH:
        return patch_dashboard(text)
    if name == ZI:
        return patch_zusatzinfo(text)
    raise Stop("STOP unbekannte Datei %s" % name)


def sichern(pfad):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, stempel())
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for pth in sorted(x for x in os.listdir(ordner) if x.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, pth))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten):
    st = os.stat(pfad) if os.path.exists(pfad) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as h:
        h.write(raw)
        h.flush()
        os.fsync(h.fileno())
    if st is not None:
        shutil.copymode(pfad, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError:
            pass


def lese(pfad):
    with open(pfad, "r", encoding="utf-8") as h:
        return h.read()


def lese_json(pfad):
    try:
        with open(pfad, "r", encoding="utf-8") as h:
            raw = h.read()
        return raw, json.loads(raw)
    except OSError:
        return None, None
    except ValueError as exc:
        raise Stop("STOP %s ist kein gueltiges JSON (%s)" % (os.path.basename(pfad), exc))


def _show(dienst, props):
    d = {}
    rc, out = lauf(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def unit_props(dienst):
    return _show(dienst, ["ActiveState", "SubState", "NRestarts", "MainPID"])


def restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"] and before.get("ts") == after.get("ts"):
        return False
    return after.get("active") in ("active", "activating", "reloading") or (not after.get("active") and not before.get("active"))


def restart_dienst(dienst):
    if dienst not in (D_SDR, D_DASH):
        raise RuntimeError("Dienst %s darf nicht neu gestartet werden" % dienst)
    before = unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap(dienst)):
            ausgabe("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def hole(pfad, timeout=8):
    if HOLE is not None:
        return HOLE(pfad, timeout)
    try:
        req = urllib.request.Request(URL + pfad, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return str(e.code), body
    except Exception:
        return "000", b""


def json_von(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def messen(pfade, timeout=15):
    return dict((p, hole(p, timeout)[0]) for p in pfade)


def warte_loading(maxs):
    t0 = jetzt()
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            if json_von(body).get("loading") is False:
                return True
        elif code == "404":
            return True
        if jetzt() - t0 > maxs:
            return False
        schlaf(3)


def lage_stand():
    code, body = hole("/api/lage_grund", END_TIMEOUT)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dienst(dienst, seit_epoch):
    rc, out = lauf(["journalctl", "-u", dienst, "--since", lokal_text(seit_epoch), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    if rc != 0:
        return None
    return out.splitlines()


def prozess_laeuft(name):
    rc, _o = lauf(["pgrep", "-x", name], timeout=6)
    return rc == 0


def endpruefung(pfade, vorher):
    fehler, info = [], []
    for p in pfade:
        codes, ok, saw5 = [], False, False
        for _i in range(END_VERSUCHE):
            code, _b = hole(p, END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif vorher.get(p) == "200" and not ok:
            fehler.append("%s nach Neustart dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
    return fehler, info


def start_kopien(root, name):
    """START-Stand von name: Datei selbst, dann name.bak-* (jede Kennung, neueste zuerst), dann (nur Tests) USBWUI_START_DIR."""
    kand = [os.path.join(root, name)]
    try:
        pref = name + ".bak-"
        kand += [os.path.join(root, f) for f in sorted((x for x in os.listdir(root) if x.startswith(pref)), reverse=True)]
    except Exception:
        pass
    extra = os.environ.get("USBWUI_START_DIR")   # nur fuer Tests: Ordner mit dem START-Stand
    if extra:
        kand.append(os.path.join(extra, name))
    treffer = []
    for cand in kand:
        try:
            if os.path.isfile(cand):
                raw = open(cand, "rb").read()
                if (sha256(raw), len(raw)) == START[name]:
                    treffer.append(cand)
        except Exception:
            pass
    return treffer


def basis_pruefen(root):
    fehl = []
    for name, (h, n) in START.items():
        pf = os.path.join(root, name)
        if not os.path.isfile(pf):
            fehl.append("%s fehlt" % name)
            continue
        raw = open(pf, "rb").read()
        got = sha256(raw)
        if (got, len(raw)) == ENDE[name]:
            continue
        if (got, len(raw)) != (h, n):
            fehl.append("%s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d)" % (name, got[:16], len(raw), h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
    if fehl:
        raise Stop("STOP Hash-Guard: " + "; ".join(fehl))


def berechne(root):
    neu, info, raws, stands = {}, [], {}, {}
    schon = True
    for name in DATEIEN:
        pf = os.path.join(root, name)
        raw = open(pf, "rb").read()
        raws[name] = raw
        stands[name] = (sha256(raw), len(raw))
        text = raw.decode("utf-8")
        if stands[name] == ENDE[name]:
            neu[name] = text
            info.append("%s schon neuer Stand %s/%d" % (name, ENDE[name][0][:16], ENDE[name][1]))
            continue
        schon = False
        t2, inf = patch_text(name, text)
        neu[name] = t2
        info.extend("%s: %s" % (name, x) for x in inf)
        b = t2.encode("utf-8")
        h, n = sha256(b), len(b)
        if (h, n) != ENDE[name]:
            raise Stop("STOP %s nach Patch %s/%d, erwartet %s/%d" % (name, h[:16], n, ENDE[name][0][:16], ENDE[name][1]))
        compile(t2, name, "exec")
    return neu, info, raws, stands, schon


def rollback_quellen(root):
    """Fuer den schon-angewandt-Pfad: START-Bytes aus name.bak-* (Inhalt = START-Hash)."""
    raws, backups = {}, {}
    try:
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            # start_kopien nennt auch die Datei selbst; fuer Rollback nur .bak-
            bak = [p for p in treffer if os.path.basename(p).startswith(name + ".bak-")]
            if not bak:
                continue
            p = bak[0]
            raws[name] = open(p, "rb").read()
            backups[name] = p
        if len(backups) != len(DATEIEN):
            return {}, {}
        return raws, backups
    except Exception as exc:
        ausgabe("Hinweis: Backup-Suche fehlgeschlagen: %s" % type(exc).__name__)
        return {}, {}


def _rueckbau(root, alt):
    for name, raw in alt.items():
        try:
            schreibe(os.path.join(root, name), raw)
            ausgabe("Rollback %s sha16 %s" % (name, sha256(raw)[:16]))
        except Exception as exc:
            ausgabe("Rollback %s fehlgeschlagen: %s" % (name, type(exc).__name__))


def boot_messung(pfade, dauer):
    t0 = jetzt()
    counts = dict((p, {"000": 0, "200": 0, "anderes": 0}) for p in pfade)
    while True:
        for p in pfade:
            code, _b = hole(p, 8)
            d = counts[p]
            if code == "000":
                d["000"] += 1
            elif code == "200":
                d["200"] += 1
            else:
                d["anderes"] += 1
        code, body = hole(STATUS_API, 8)
        loading = None
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if jetzt() - t0 >= dauer:
            break
        schlaf(SEITE_PAUSE_S)
    dt = jetzt() - t0
    zeilen = []
    for p in pfade:
        d = counts[p]
        teile = []
        if d["000"]:
            teile.append("000:%d" % d["000"])
        if d["200"]:
            teile.append("200:%d" % d["200"])
        if d["anderes"]:
            teile.append("anderes:%d" % d["anderes"])
        zeilen.append("  Boot %-24s %s" % (p, " ".join(teile) or "–"))
    return dt, loading is False, zeilen


def usbw_pruefen(ok_load):
    """Nach dem Neustart: /pi und /system zeigen die USB-Wache-Kachel, /pi mit einklappbarem Protokoll. -> (fehler|None, texte)."""
    soll = (
        ("/pi", ("id=\"usbwBox\"", "USB-Wache", "usbw-log"), "USB-Wache-Kachel mit einklappbarem Protokoll"),
        ("/system", ("id=\"usbwBox\"", "USB-Wache"), "USB-Wache-Kachel"),
    )
    meld, fehl = [], []
    for pfad, marken, name in soll:
        letzt = "keine Antwort"
        ok = False
        for i in range(8):
            code, body = hole(pfad, END_TIMEOUT)
            txt = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
            if code == "200":
                if all(m in txt for m in marken):
                    meld.append("  %s: %s vorhanden" % (pfad, name))
                    ok = True
                    break
                letzt = "%s unvollstaendig (fehlen: %s)" % (name, ", ".join(m for m in marken if m not in txt))
            else:
                letzt = "Antwort %s" % code
            if i < 7:
                schlaf(SEITE_PAUSE_S)
        if not ok:
            if not ok_load:
                meld.append("  Hinweis %s Inhalt nicht pruefbar (loading nicht false): %s" % (pfad, letzt))
            else:
                fehl.append("%s Inhalt falsch: %s" % (pfad, letzt))
    if fehl:
        return "; ".join(fehl), "\n".join(meld)
    return None, "\n".join(meld) if meld else "  Hinweis: Seiteninhalt nicht geprueft"


def journal_pruefen(zeilen, dienst):
    if zeilen is None:
        return "Journal %s nicht lesbar" % dienst, 0
    treffer = [z for z in zeilen if "Traceback" in z or "TRACEBACK" in z]
    if treffer:
        return "Journal %s seit Neustart: Traceback (%d, Auszug maskiert)" % (dienst, len(treffer)), len(treffer)
    return "Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)), 0


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = jetzt()
    basis_pruefen(root)
    neu, info, raws, stands, schon = berechne(root)
    for name in DATEIEN:
        h0, n0 = stands[name]
        h1, n1 = sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, h0[:16], h1[:16], h1, n0, n1))
    for z in info:
        ausgabe(z)
    if dry:
        was = (", ".join(DATEIEN) if not schon else "nichts (schon angewandt)")
        ausgabe("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar) und nur prepper-dashboard neu starten (Lage bleibt; /pi USB-Wache kuerzer und zuklappbar)." % was)
        return 0
    if schon and kein:
        ausgabe("Code schon angewandt; --kein-neustart: Dienste laufen weiter")
        return 0
    backups = {}
    if schon:
        raws, backups = rollback_quellen(root)
        if backups:
            for name, p in backups.items():
                ausgabe("Rollback-Quelle %s" % os.path.basename(p))
        else:
            raws = {}
            ausgabe("Hinweis: kein passendes Backup fuer Rollback gefunden")
    else:
        for name in DATEIEN:
            if stands[name] == ENDE[name]:
                continue
            pf = os.path.join(root, name)
            bak = sichern(pf)
            backups[name] = bak
            ausgabe("Backup %s" % bak)
            schreibe(pf, neu[name])
            ausgabe("geschrieben %s sha256 %s bytes %d" % (name, sha256(neu[name].encode("utf-8")), len(neu[name].encode("utf-8"))))
    if kein:
        ausgabe("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart prepper-dashboard (oder dieses Skript ohne Option)")
        return 0
    pfade = list(SEITEN) + list(APIS)
    vorher = {}
    if live:
        ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
        vorher = messen(pfade, 15)
        for p in pfade:
            zus = " (nur Hinweis)" if p in HINWEIS_404 and vorher.get(p) != "200" else ""
            ausgabe("  Vorher %-24s %s%s" % (p, vorher.get(p), zus))
        stc, stb = hole(STATUS_API, 8)
        ausgabe("  Vorher %s -> %s loading=%s" % (STATUS_API, stc, json_von(stb).get("loading")))
        pr = unit_props(D_DASH)
        ausgabe("  Vorher %s %s NRestarts %s" % (D_DASH, pr.get("ActiveState"), pr.get("NRestarts")))
        lage0 = lage_stand()
    else:
        lage0 = ("000", "{}")
    seit = jetzt()
    rc1 = restart_dienst(D_DASH)
    if rc1 != 0:
        if backups:
            _rueckbau(root, raws)
            restart_dienst(D_DASH)
        raise Stop("STOP Neustart fehlgeschlagen - Rollback")
    if live:
        ausgabe("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        dt, ok_load, zeilen = boot_messung(SEITEN + APIS, boot_max)
        for z in zeilen:
            ausgabe(z)
        if ok_load:
            ausgabe("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % dt)
        else:
            ausgabe("  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, einfo = endpruefung(pfade, vorher)
        for z in einfo:
            ausgabe(z)
        for p in HINWEIS_404:
            if vorher.get(p) != "200":
                ausgabe("  Hinweis %s %s (vorher %s, kein Kriterium)" % (p, messen([p], 8).get(p), vorher.get(p)))
        ufehl, utxt = usbw_pruefen(ok_load)
        if ufehl:
            fehler.append(ufehl)
            ausgabe("  STOP " + ufehl)
        if utxt:
            for z in (utxt.splitlines() or [utxt]):
                ausgabe(z)
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
            ausgabe("  STOP Lage veraendert (vorher %s nachher %s)" % (lage0[1], lage1[1]))
        else:
            ausgabe("  Hinweis Lage /api/lage_grund jetzt %s (vorher %s; Lage unveraendert)" % (lage1[0], lage0[0]))
        msg, ntb = journal_pruefen(journal_dienst(D_DASH, seit), D_DASH)
        ausgabe("  " + msg)
        if ntb:
            fehler.append(msg)
        if fehler:
            if backups:
                _rueckbau(root, raws)
                restart_dienst(D_DASH)
            raise Stop("STOP nach Neustart: %s - Rollback" % "; ".join(fehler[:6]))
    ausgabe("ok, neu gestartet: prepper-dashboard; sonst nichts. Laufzeit %d s" % int(jetzt() - t0))
    return 0


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)


def _exec_usbwui_tests(text):
    import html as _usbw_html
    import io
    import contextlib
    i = text.find("USBW_SHOW_N = 5")
    k = text.find("\ntry:\n    _USBWUI")
    _ck(i > 0 and k > i, "Marker usbwui-Block")
    if not (i > 0 and k > i):
        return {}
    loc = {
        "_usbw_card": lambda v=None: '<div class="card" id="usbwBox">old</div>',
        "_USBW_CSS": '<style id="usbw-css">#usbwBox{}</style>',
        "_usbw_html": _usbw_html,
        "_usbw_time": time,
        "_usbw_load_view": lambda: {"on": True, "rot": False, "events": [], "rows": [], "n_h": 0, "max_h": 4},
    }
    with contextlib.redirect_stdout(io.StringIO()):
        exec(text[i:k], loc)
        msg = loc["selftest_usbwui"]()
    _ck("usbwui ok" in msg, "selftest_usbwui: %s" % msg)
    _ck("usbw-log" in loc.get("_USBW_CSS", ""), "CSS um Protokoll-Regeln ergaenzt")
    return loc


def _exec_zi_tests(text):
    import io
    import contextlib
    _ck(NEW_ZI in text and OLD_ZI not in text, "zusatzinfo Regel ersetzt")
    d = tempfile.mkdtemp(prefix="usbwui-zi-")
    try:
        p = os.path.join(d, "zusatzinfo.py")
        open(p, "w", encoding="utf-8").write(text)
        import importlib.util
        spec = importlib.util.spec_from_file_location("zusatzinfo_usbwui_st", p)
        m = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(io.StringIO()):
            spec.loader.exec_module(m)
            msg = m.selbsttest()
        _ck("zusatzinfo selbsttest ok" in msg, "zusatzinfo selbsttest: %s" % msg)
        _ck(m.regeln_ok(m.RULES), "Regeln weiterhin gueltig")
        r = [x for x in m.RULES.get("/pi", []) if x.get("k") == "pi.usbw"]
        _ck(len(r) == 1 and ".usbw-more" in (r[0].get("z") or []) and "#usbwBox.usbw-alert" in (r[0].get("q") or []), "pi.usbw versteckt nur usbw-more, ! nur usbw-alert")
    except Exception as ex:
        _ck(False, "zusatzinfo Test: %s: %s" % (type(ex).__name__, ex))
    finally:
        shutil.rmtree(d, ignore_errors=True)


NEU_SEITE = (
    b'<html><body><div class="card" id="usbwBox"><div class="title">USB-Wache</div>'
    b'<div class="usbw-st">AN 0 / 4</div><div class="usbw-more"><details class="usbw-log">'
    b"<summary>Protokoll</summary></details></div></div></body></html>"
)
ALT_SEITE = (
    b'<html><body><div class="card" id="usbwBox"><div class="title">USB-Wache</div>'
    b'<div class="small">Eingriffe in der letzten Stunde: 0 / 4 - Lage bleibt unberuehrt</div></div></body></html>'
)


def _fake_live(tmp, pages="200"):
    """Live-Pfad mit Fake-RUN/HOLE, ganz stumm. pages: '200', '500' (Startseiten 5xx) oder 'alt' (/pi ohne neues Protokoll)."""
    global RUN, HOLE, SCHLAF
    calls = []
    state = {"pid": "100", "ts": "T100", "fail": pages == "500", "alt": pages == "alt", "n_restart": 0}

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        name = os.path.basename(cmd[0]) if cmd else ""
        args = list(cmd)
        if name == "sudo":
            args = cmd[1:]
            name = os.path.basename(args[0]) if args else ""
        if name == "systemctl":
            if len(args) >= 2 and args[1] == "show":
                out = "MainPID=%s\nActiveEnterTimestamp=%s\nActiveState=active\nSubState=running\nNRestarts=0\n" % (state["pid"], state["ts"])
                return 0, out
            if len(args) >= 3 and args[1] == "restart":
                if args[2] != D_DASH:
                    return 1, "forbidden"
                state["n_restart"] += 1
                state["pid"] = str(int(state["pid"]) + 1)
                state["ts"] = "T" + state["pid"]
                return 0, ""
        if name == "journalctl":
            return 0, "started\nok\n"
        if name == "pgrep":
            return 0, "1\n"
        return 127, ""

    def fake_hole(pfad, timeout=8):
        if state["fail"] and state["n_restart"] >= 1 and pfad in ("/", "/funk"):
            return "500", b"err"
        if pfad == STATUS_API:
            return "200", b'{"loading": false}'
        if pfad == "/api/lage_grund":
            return "200", b'{"lage": "ruhig", "jetzt": {"text": "ok"}}'
        if pfad in ("/pi", "/system"):
            return "200", (ALT_SEITE if (state["n_restart"] < 1 or state["alt"]) else NEU_SEITE)
        return "200", b"ok"

    prev = (RUN, HOLE, SCHLAF)
    try:
        RUN = fake_run
        HOLE = fake_hole
        SCHLAF = lambda s: None
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            rc = anwenden(tmp, False, False, True, boot_max=1)
        return rc, calls, state, None
    except Stop as exc:
        return 2, calls, state, exc
    finally:
        RUN, HOLE, SCHLAF = prev


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    GEHEIM.clear()
    tmp = tempfile.mkdtemp(prefix="apply-usbwui-")
    try:
        quellen = {}
        for name in DATEIEN:
            treffer = start_kopien(root, name)
            _ck(bool(treffer), "keine START-Kopie von %s gefunden" % name)
            if treffer:
                quellen[name] = treffer[0]
        if len(quellen) == len(DATEIEN):
            for name in DATEIEN:
                shutil.copy2(quellen[name], os.path.join(tmp, name))
            neu, info, raws, stands, schon = berechne(tmp)
            _ck(not schon, "nicht schon angewandt auf START")
            for name in DATEIEN:
                b = neu[name].encode("utf-8")
                _ck((sha256(b), len(b)) == ENDE[name], "%s ENDE %s/%d" % (name, sha256(b)[:16], len(b)))
                compile(neu[name], name, "exec")
            roh = neu[DASH].replace(USBWUI_BLOCK + "\n\n", "", 1)
            _ck((sha256(roh.encode("utf-8")), len(roh.encode("utf-8"))) == START[DASH], "ohne usbwUi-Block genau START")
            zur = neu[ZI].replace(NEW_ZI, OLD_ZI, 1)
            _ck((sha256(zur.encode("utf-8")), len(zur.encode("utf-8"))) == START[ZI], "zusatzinfo ohne neue Regel genau START")
            _exec_usbwui_tests(neu[DASH])
            _exec_zi_tests(neu[ZI])
            neu2, _inf2 = patch_dashboard(neu[DASH])
            _ck(neu2 == neu[DASH], "dashboard idempotent")
            neu3, _inf3 = patch_zusatzinfo(neu[ZI])
            _ck(neu3 == neu[ZI], "zusatzinfo idempotent")
            try:
                basis_pruefen(tmp)
                _ck(True, "Guard START ok")
            except Stop:
                _ck(False, "Guard START unerwartet")
            open(os.path.join(tmp, DASH), "a").write("#x\n")
            try:
                basis_pruefen(tmp)
                _ck(False, "Guard sollte fremden Stand ablehnen")
            except Stop as e:
                _ck("Hash-Guard" in str(e), "Guard-Text")
            for name in DATEIEN:
                shutil.copy2(quellen[name], os.path.join(tmp, name))

            rc, calls, st, err = _fake_live(tmp, pages="200")
            _ck(rc == 0 and err is None, "Live erster Lauf rc=%s err=%s" % (rc, err))
            for name in DATEIEN:
                got = open(os.path.join(tmp, name), "rb").read()
                _ck((sha256(got), len(got)) == ENDE[name], "Live geschrieben ENDE %s" % name)
            _ck(any("restart" in c and D_DASH in c for c in calls), "Live Neustart Dashboard")
            _ck(not any(D_SDR in c and "restart" in c for c in calls), "Live kein Neustart prepper-sdr")
            _ck(any(os.path.basename(x).startswith(DASH + ".bak-usbwui-") for x in os.listdir(tmp)), "Live Backup Dashboard")
            _ck(any(os.path.basename(x).startswith(ZI + ".bak-usbwui-") for x in os.listdir(tmp)), "Live Backup zusatzinfo")

            rc2, calls2, st2, err2 = _fake_live(tmp, pages="200")
            _ck(rc2 == 0 and err2 is None, "Live Wiederholung rc=%s err=%s" % (rc2, err2))
            for name in DATEIEN:
                _ck((sha256(open(os.path.join(tmp, name), "rb").read()), os.path.getsize(os.path.join(tmp, name))) == ENDE[name], "Wiederholung bleibt ENDE %s" % name)
            raws_b, baks = rollback_quellen(tmp)
            _ck(DASH in baks and ZI in baks and (sha256(raws_b[DASH]), len(raws_b[DASH])) == START[DASH] and (sha256(raws_b[ZI]), len(raws_b[ZI])) == START[ZI], "schon-angewandt Rollback-Quelle ist START")

            rc3, calls3, st3, err3 = _fake_live(tmp, pages="500")
            _ck(rc3 == 2 and err3 is not None and "Rollback" in str(err3), "Live 5xx loest Rollback aus: %s" % err3)
            for name in DATEIEN:
                got3 = open(os.path.join(tmp, name), "rb").read()
                _ck((sha256(got3), len(got3)) == START[name], "Rollback stellt START wieder her (%s)" % name)
            _ck(st3.get("n_restart", 0) >= 2, "Rollback startet Dashboard erneut (%s)" % st3.get("n_restart"))

            for name in DATEIEN:
                shutil.copy2(quellen[name], os.path.join(tmp, name))
            rc4, calls4, st4, err4 = _fake_live(tmp, pages="alt")
            _ck(rc4 == 2 and err4 is not None and "Rollback" in str(err4) and ("/pi" in str(err4) or "usb" in str(err4).lower() or "system" in str(err4).lower()), "Live /pi ohne neues Protokoll loest Rollback aus: %s" % err4)
            for name in DATEIEN:
                got4 = open(os.path.join(tmp, name), "rb").read()
                _ck((sha256(got4), len(got4)) == START[name], "Rollback nach /pi-Fehler stellt START wieder her (%s)" % name)
        f = os.path.join(tmp, "t.txt")
        open(f, "w").write("a")
        b1 = sichern(f)
        _ck(os.path.isfile(b1) and "bak-usbwui-" in b1, "Backup")
        schreibe(f, "b")
        _ck(open(f).read() == "b", "atomar schreiben")
        bak_root = tempfile.mkdtemp(prefix="usbwui-bakroot-")
        try:
            _ck(DASH in quellen, "START-Kopie fuer bak-Test")
            open(os.path.join(bak_root, DASH), "w").write("ende-stand")
            if DASH in quellen:
                open(os.path.join(bak_root, DASH + ".bak-irgendwas-20261205-000000"), "wb").write(open(quellen[DASH], "rb").read())
            tre = start_kopien(bak_root, DASH)
            _ck(DASH not in quellen or any(x.endswith(".bak-irgendwas-20261205-000000") for x in tre), "START aus beliebigem bak-Name")
        finally:
            shutil.rmtree(bak_root, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        GEHEIM.clear()
    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)), flush=True)
    if _R.fehler:
        for f in _R.fehler[:20]:
            print("  FEHLER:", f)
        return 1
    print("selftest: ok", flush=True)
    return 0


def venv_umschalten():
    if os.environ.get("USBWUI_NOVENV") or os.environ.get("USBWUI_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["USBWUI_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError as exc:
        print("Hinweis: venv-Umschaltung nicht moeglich (%s) - weiter mit %s" % (exc, sys.executable))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=BASIS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-usbwache.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
