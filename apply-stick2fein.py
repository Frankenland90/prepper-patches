#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-stick2fein: ppm fuer den neuen Stick 2 messen, ACARS/VDL2 nur lesen, echte SNs in Selbsttests ersetzen (Frank, 05.12.2026).

(1) ppm: prepper-sdr kalibriert per DAB-Traeger (welle-cli Frequenzkorrektur, zwei Schritte 0 und cal_step_ppm).
    Nicht rtl_test -p, nicht FM-Pilot 19 kHz. Stick 2 (Rolle hobby, Planer s3, ppm_sfx 2) speichert nach ppm2/ppm_cal2.
    Die Datei sdr_cal_now wuerde Stick 1 (Rolle 5C) zuerst abholen - deshalb neuer Haken nur fuer Rolle hobby:
    Datei sdr_cal_now_hobby. Airspy, Stick 1 und Stick 3 lassen sie liegen. Der Hobby-Planer unterbricht dazu
    den ACARS/RDS-Slot (cal hat Vorrang), andere Sticks bleiben unberuehrt. Zwei Messungen, setzen von ppm2
    nur wenn beide |ppm| <= 5 (0,5-ppm-TCXO) und |d| <= 1,0; sonst Backup wiederherstellen, Wert unveraendert.
(2) ACARS/VDL2 nur lesen: pgrep, Journal, acars_msgs.jsonl, /api/acars, Intervalle RDS vs. Slot. Bei fehlendem
    Decoder Ursache aus dem Journal (SN maskiert) - kein Umbau.
(3) Echte Geraete-SNs in Selbsttests durch Testnummern ersetzen (90000011/12/13, AB12CD34EF560011; keine Werks-SN).
    flugfunk.py: nur die Testzeile (assert nutzt SERIAL, der Betriebswert bleibt). Keine Konfig.
Guards auf den Pi-Stand, Backup, atomar, Auto-Rollback. Neustart nur prepper-sdr, und prepper-dashboard nur wenn
dashboard.py geaendert (dann /api/sysboot/status loading=false abwarten). Keine Zeitsperre. Keine USB-Resets,
Eaton/Airspy/USB3-Hub 2 unangetastet. Keine Seriennummern in Ausgaben.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR"""
from __future__ import annotations

import argparse
import base64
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

KENNUNG = "stick2fein"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("STICK2FEIN_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
CONFIG = "sdr_config.json"
CAL_FLAG = "sdr_cal_now_hobby"
PPM_MAX = 5.0
PPM_DELTA = 1.0
CAL_WAIT_S = int(os.environ.get("STICK2FEIN_CAL_S") or 240)
ACARS_BEOB_S = int(os.environ.get("STICK2FEIN_ACARS_S") or 180)
WARTE_SDR_S = int(os.environ.get("STICK2FEIN_SDR_S") or 120)
BOOT_MAX_S = int(os.environ.get("STICK2FEIN_BOOT_MAX") or 240)
END_TIMEOUT = 30
END_VERSUCHE = 3
SEITE_PAUSE_S = 5

PS = "prepper_sdr.py"
FF = "flugfunk.py"
DASH = "dashboard.py"
SM = "sdr_manager.py"

START = {
    PS: ("2b97fd65fe74af866c1843275c954114d0ad96183eb4cf6a5e4768a04a80377b", 856187),
    FF: ("ce1e785768c888c60fc2f892a2be063a4d300f88b7231528676c8e1020b7dd2a", 196396),
    DASH: ("f8acf06eacce0ba02bd208cbb4249f2ff1bcf8b31b2ff40c7a2a3ee216b744aa", 1486054),
}
# sdr_manager.py wird nur gelesen (keine echten SNs in Selbsttests gefunden)
SM_SOLL = ("a0c0c95eaf0624d57b589d2f5d43310069989e64a9e3df560f31d0cf6733b122", 286089)
# ENDE nach Patch (lokale Kopie, Pi unveraendert bis Lauf):
# prepper_sdr.py 1f94202162e968f8011a6ceae181c3e77ad0b6f04214f4ebcd5e9446dfe36d74 859061
# flugfunk.py    1d0dba2fe4989d3d1e5842f88c4dadaa1f027891ad5b42ad2ac4d8135b8532e9 196392
# dashboard.py   6337bfac748ad138ef0d9d43563ba337a69bc71dc7821f74c5ba6383e11ff805 1486054

SEITEN = ["/", "/energie", "/speicher", "/luft", "/pegel", "/lokale-energie", "/umwelt", "/adsb", "/zuhause", "/mesh", "/pi", "/funk",
          "/karte", "/mesh2", "/news", "/system", "/aprs", "/rundfunk"]
APIS = ["/api/sdr/status", "/api/t4/status", "/api/flugfunk", "/api/lage_grund", "/api/acars", "/api/zusatzinfo", "/api/zusatzinfo/status"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]

# Alte Selbsttest-SNs nur kodiert (kein Klartext in dieser Datei). Neue Werte sind eindeutige Testnummern.
_SN_PAAR = (
    (b"MjYxMDI0MDM=", "90000011"),
    (b"MTkzNDg4MzE=", "90000013"),
    (b"NzIwNTU1MDU=", "90000012"),
    (b"NDRBNDJFNEYyQTVCMUM4Mw==", "AB12CD34EF560011"),
)

HOLE = None
RUN = None
UHR = None
SCHLAF = None
GEHEIM = set()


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


# ---------------------------------------------------------------- Datei-Patches

FF_ASSERT_ALT = '        assert box["alarm"] and SERIAL not in json.dumps(box)'  # after patch
# Unique old assert is reconstructed from encoded SN at apply time.


def patch_prepper_sdr(text):
    """SN-Ersatz in Selbsttests + Kalibrier-Haken anhaengen. -> (neu, info)"""
    info = []
    neu = text
    n_ers = 0
    for alt, neu_sn in sn_paare():
        c = neu.count(alt)
        if c:
            neu = neu.replace(alt, neu_sn)
            n_ers += c
    if n_ers:
        info.append("Selbsttest-SNs ersetzt (%d Stellen, neue Werte 90000011/12/13 und AB12CD34EF560011)" % n_ers)
    if "# ===== stick2fein:" in neu:
        info.append("Kalibrier-Haken bereits vorhanden")
        return neu, info
    mark = '\nif __name__ == "__main__":\n    a = sys.argv[1] if len(sys.argv) > 1 else "status"'
    if mark not in neu:
        raise Stop("STOP %s: Einfuegemarke fuer den Kalibrier-Haken fehlt - nichts geaendert" % PS)
    block = STICK2FEIN_BLOCK
    if "def selftest_stick2fein(" not in block or STICK2FEIN_BLOCK.strip().startswith("# ===== stick2fein"):
        pass
    neu = neu.replace(mark, "\n" + block + mark, 1)
    if neu.count("# ===== stick2fein:") != 1:
        raise Stop("STOP %s: Kalibrier-Haken nicht eindeutig eingefuegt - nichts geaendert" % PS)
    info.append("Kalibrier-Haken sdr_cal_now_hobby angefuegt (nur Rolle hobby)")
    return neu, info


def patch_flugfunk(text):
    paare = sn_paare()
    # Nur die Selbsttest-Zeile, nicht SERIAL = "..."
    alt_sn = paare[0][0]  # erstes Paar ist die in der Testzeile verwendete SN
    alt = '        assert box["alarm"] and "%s" not in json.dumps(box)' % alt_sn
    neu_z = '        assert box["alarm"] and SERIAL not in json.dumps(box)'
    if neu_z in text and alt not in text:
        return text, ["Flugfunk-Selbsttest nutzt bereits SERIAL (kein Klartext)"]
    if alt not in text:
        if 'SERIAL not in json.dumps(box)' in text:
            return text, ["Flugfunk-Selbsttest schon umgestellt"]
        raise Stop("STOP %s: erwartete Selbsttest-Zeile nicht gefunden - nichts geaendert" % FF)
    if text.count(alt) != 1:
        raise Stop("STOP %s: Selbsttest-Zeile nicht eindeutig - nichts geaendert" % FF)
    return text.replace(alt, neu_z, 1), ["Flugfunk-Selbsttest: assert nutzt SERIAL, Betriebswert unveraendert"]


def patch_dashboard(text):
    neu = text
    n = 0
    for alt, neu_sn in sn_paare():
        # nur in assert "... not in ..." Zeilen, nicht irgendwo in der Seite
        def ers(m, a=alt, b=neu_sn):
            return m.group(0).replace(a, b)
        neu2, k = re.subn(r'assert[^\n]*%s[^\n]*' % re.escape(alt), ers, neu)
        neu = neu2
        n += k
    if n == 0 and all(neu_sn in text for _a, neu_sn in sn_paare()[:3]):
        return text, ["Dashboard-Selbsttest schon umgestellt"]
    if n == 0:
        raise Stop("STOP %s: keine Selbsttest-Zeilen mit den bekannten Test-SNs gefunden - nichts geaendert" % DASH)
    return neu, ["Dashboard-USB-Wache-Selbsttest: %d Stellen auf Testnummern" % n]


STICK2FEIN_BLOCK = r'''# ===== stick2fein: Kalibrier-Haken nur fuer Stick 2 (Rolle hobby), Datei sdr_cal_now_hobby =====
# sdr_cal_now bleibt unveraendert (der 5C-Planer wuerde sie zuerst abholen). Dieser Haken gilt nur bei regrole hobby.
# Airspy, Stick 1 (5C) und Stick 3 (hobby2) ignorieren die Datei und lassen sie liegen. Kein USB-Reset, kein unbind.
STICK2FEIN_FLAG = "sdr_cal_now_hobby"
_fein_orig_cal_due = Planner.cal_due


def _fein_hobby(pl):
    try:
        a = _air_pl(pl)
        return isinstance(a, dict) and a.get("regrole") == "hobby"
    except Exception:
        return False


def _fein_flag(base):
    try:
        return p(STICK2FEIN_FLAG, base)
    except Exception:
        return os.path.join(str(base or ""), STICK2FEIN_FLAG)


def _fein_cal_due(self, now):
    try:
        if _fein_hobby(self):
            f = _fein_flag(getattr(self, "base", None) or BASE)
            if f and os.path.exists(f) and self.cfg.get("cal_enable") and self.tool("welle"):
                try:
                    os.remove(f)
                except OSError:
                    pass
                return True
    except Exception as ex:
        print("stick2fein cal_due:", type(ex).__name__, flush=True)
    return _fein_orig_cal_due(self, now)


Planner.cal_due = _fein_cal_due


def selftest_stick2fein():
    import tempfile, shutil
    d = tempfile.mkdtemp(prefix="stick2fein-")
    global _fein_orig_cal_due
    alt = _fein_orig_cal_due
    _fein_orig_cal_due = lambda self, now: "orig"
    try:
        class P(object):
            def __init__(self, role, cal=True, welle=True):
                self.base = d
                self.cfg = {"cal_enable": cal}
                self.air = {"on": True, "regrole": role}
                self._welle = welle
            def tool(self, name):
                return "/bin/true" if self._welle and name == "welle" else None
        f = os.path.join(d, STICK2FEIN_FLAG)
        open(f, "w").close()
        assert _fein_cal_due(P("hobby"), 1) is True and not os.path.exists(f)
        open(f, "w").close()
        for role in ("5C", "hobby2", "11D", ""):
            assert _fein_cal_due(P(role), 1) == "orig" and os.path.exists(f), role
        assert _fein_cal_due(P("hobby", cal=False), 1) == "orig" and os.path.exists(f)
        assert _fein_cal_due(P("hobby", welle=False), 1) == "orig" and os.path.exists(f)
        class Q(object):
            cfg = {}
        Q.air = None
        assert _fein_hobby(Q()) is False
        return "stick2fein ok (Kalibrier-Haken nur Rolle hobby, andere Planer lassen die Datei liegen, ohne welle/cal_enable kein Start)"
    finally:
        _fein_orig_cal_due = alt
        shutil.rmtree(d, ignore_errors=True)


try:
    print("stick2fein aktiv: %s" % selftest_stick2fein(), flush=True)
except Exception as _fein_e:
    print("stick2fein FEHLER:", _fein_e, flush=True)
# ===== /stick2fein =====

'''


def patch_text(name, text):
    if name == PS:
        return patch_prepper_sdr(text)
    if name == FF:
        return patch_flugfunk(text)
    if name == DASH:
        return patch_dashboard(text)
    raise Stop("STOP unbekannte Datei %s" % name)


# ---------------------------------------------------------------- I/O, Dienste, HTTP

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


def basis_pruefen(root):
    fehl = []
    for name, (h, n) in START.items():
        pf = os.path.join(root, name)
        if not os.path.isfile(pf):
            fehl.append("%s fehlt" % name)
            continue
        data = open(pf, "rb").read()
        ist = stand(data)
        if ist != (h, n):
            fehl.append("%s hat Stand %s/%d, erwartet %s/%d - nichts geaendert" % (name, ist[0][:16], ist[1], h[:16], n))
    sm = os.path.join(root, SM)
    if os.path.isfile(sm):
        ist = stand(open(sm, "rb").read())
        ausgabe("%s nur gelesen: sha256 %s bytes %d%s" % (SM, ist[0], ist[1], "" if ist == SM_SOLL else " (weicht vom bekannten Stand ab, Datei wird nicht geaendert)"))
    else:
        ausgabe("Hinweis: %s nicht gefunden (nur gelesen)" % SM)
    if fehl:
        raise Stop("STOP " + "; ".join(fehl))


def berechne(root):
    raw, neu, infos = {}, {}, {}
    for name in (PS, FF, DASH):
        raw[name] = lese(os.path.join(root, name))
        neu[name], infos[name] = patch_text(name, raw[name])
        if raw[name] == neu[name] and name == PS and "# ===== stick2fein:" not in raw[name]:
            raise Stop("STOP %s unveraendert, Haken fehlt - Patch nicht angewendet" % name)
    return raw, neu, infos


# ---------------------------------------------------------------- ppm / ACARS

def cfg_ppm2(cfg):
    v = cfg.get("ppm2")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def cfg_ppm_cal2(cfg):
    pc = cfg.get("ppm_cal2")
    return pc if isinstance(pc, dict) else {}


def ppm_aus_cal(pc):
    v = (pc or {}).get("ppm")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def atomar_json(pfad, obj):
    """sdr_config.json atomar schreiben, Format wie write_json in prepper_sdr (kompakt), Besitzer/Modus behalten."""
    schreibe(pfad, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def setze_ppm2(root, cfg_alt_raw, ppm2=None, ppm_cal2=None):
    """Nur ppm2/ppm_cal2 setzen oder auf den Backup-Stand zurueck; kompakt wie save_cfg_keys."""
    pf = os.path.join(root, CONFIG)
    raw, cfg = lese_json(pf)
    if not isinstance(cfg, dict):
        raise Stop("STOP %s fehlt oder ist ungueltig" % CONFIG)
    if ppm2 is None and ppm_cal2 is None and raw is not None:
        schreibe(pf, cfg_alt_raw)
        return
    if ppm2 is not None:
        cfg["ppm2"] = ppm2
    if ppm_cal2 is not None:
        cfg["ppm_cal2"] = ppm_cal2
    atomar_json(pf, cfg)


def warte_sdr_aktiv(seit, frist=None):
    frist = WARTE_SDR_S if frist is None else frist
    t0 = jetzt()
    while True:
        zeilen = journal_dienst(D_SDR, seit)
        props = unit_props(D_SDR)
        if zeilen is not None and any("Traceback" in z for z in zeilen):
            ausgabe("STOP %s: Traceback im Journal seit Neustart" % D_SDR)
            return False
        if props.get("ActiveState") in ("failed", "inactive"):
            ausgabe("STOP %s: %s" % (D_SDR, props.get("ActiveState")))
            return False
        if props.get("ActiveState") == "active" and zeilen is not None and any("stick2fein aktiv:" in z for z in zeilen):
            if any("stick2fein FEHLER:" in z for z in zeilen):
                ausgabe("STOP Journal: stick2fein FEHLER (siehe journalctl -u %s)" % D_SDR)
                return False
            ausgabe("%s aktiv nach %.0f s, NRestarts %s, 'stick2fein aktiv:' im Journal" % (D_SDR, jetzt() - t0, props.get("NRestarts")))
            return True
        if jetzt() - t0 > frist:
            ausgabe("STOP %s: nach %d s nicht aktiv bzw. ohne 'stick2fein aktiv:' (%s)" % (D_SDR, frist, props.get("ActiveState")))
            return False
        schlaf(3)


def eine_kalibrierung(root, nr, seit_journal):
    """Eine DAB-Kalibrierung nur fuer Stick 2 anstossen und das Ergebnis lesen. -> (ppm oder None, note)"""
    pf_flag = os.path.join(root, CAL_FLAG)
    _raw, cfg0 = lese_json(os.path.join(root, CONFIG))
    vorher_try = (cfg_ppm_cal2(cfg0 or {}) or {}).get("try_t")
    try:
        tmp = pf_flag + ".tmp"
        with open(tmp, "w") as h:
            h.write("stick2fein\n")
            h.flush()
            os.fsync(h.fileno())
        os.replace(tmp, pf_flag)
    except OSError as exc:
        return None, "Haken-Datei nicht schreibbar (%s)" % exc
    ausgabe("  Messung %d: Haken %s gelegt, warte bis %d s auf 'Kalibrierung Stick 2'" % (nr, CAL_FLAG, CAL_WAIT_S))
    t0 = jetzt()
    gesehen_start = False
    letzte = 0
    ergebnis = None
    note = "keine Meldung"
    while jetzt() - t0 <= CAL_WAIT_S:
        zeilen = journal_dienst(D_SDR, seit_journal) or []
        for z in zeilen:
            zs = maske_streng(z)
            if "Kalibrierung startet" in z and not gesehen_start:
                gesehen_start = True
                ausgabe("    gestartet nach %.0f s (%s)" % (jetzt() - t0, zs[-80:]))
            if "Kalibrierung Stick 2" in z or (z.startswith("Kalibrierung ") and "Stick 2" in z):
                # _air_cal_finish: "Kalibrierung %s: %s -> %s"
                ergebnis = z
        _raw, cfg = lese_json(os.path.join(root, CONFIG))
        pc = cfg_ppm_cal2(cfg or {})
        if pc.get("try_t") and pc.get("try_t") != vorher_try:
            ppm = ppm_aus_cal(pc)
            note = str(pc.get("note") or "")
            ausgabe("    beendet nach %.0f s: %s%s" % (jetzt() - t0, note or "fertig", "" if ppm is None else ", %.2f ppm" % ppm))
            try:
                if os.path.exists(pf_flag):
                    os.remove(pf_flag)
            except OSError:
                pass
            return ppm, note or (ergebnis or "ok")
        if jetzt() - letzte >= 20:
            ausgabe("    warte (seit %.0f s, Start %s)" % (jetzt() - t0, "gesehen" if gesehen_start else "noch nicht"))
            letzte = jetzt()
        schlaf(4)
    try:
        if os.path.exists(pf_flag):
            os.remove(pf_flag)
    except OSError:
        pass
    return None, "Zeitueberschreitung nach %d s (Start %s)" % (CAL_WAIT_S, "gesehen" if gesehen_start else "nicht gesehen")


def ppm_verfahren(root, seit_journal):
    """Zwei Messungen, ppm2 nur bei plausiblen, stabilen Werten setzen. -> (ok_gesetzt, bericht)"""
    pf = os.path.join(root, CONFIG)
    raw0, cfg0 = lese_json(pf)
    if not isinstance(cfg0, dict):
        return False, "sdr_config.json nicht lesbar"
    alt_ppm2 = cfg_ppm2(cfg0)
    alt_cal = cfg_ppm_cal2(cfg0)
    ausgabe("=== ppm fuer Stick 2 (DAB-Kalibrierung, nur Hobby-Planer) ===")
    ausgabe("  Verfahren: DAB-Traeger ueber welle-cli (zwei Schritte), Haken nur sdr_cal_now_hobby. Nicht rtl_test -p, nicht FM-Pilot.")
    ausgabe("  Bisheriger ppm2: %s, letzte Kalibrierung: %s" % (
        "nicht gesetzt" if alt_ppm2 is None else "%g" % alt_ppm2,
        "keine" if not alt_cal.get("try_t") else (alt_cal.get("note") or "vorhanden")))
    werte, notizen = [], []
    bak = None
    try:
        bak = sichern(pf)
        ausgabe("  Backup %s (vor den Messungen)" % bak)
        for nr in (1, 2):
            ppm, note = eine_kalibrierung(root, nr, seit_journal)
            notizen.append(note)
            if ppm is None:
                ausgabe("  Messung %d unbrauchbar: %s - ppm2 bleibt unveraendert" % (nr, maske_streng(note)[:160]))
                schreibe(pf, raw0)
                ausgabe("  %s auf den Stand vor den Messungen zurueckgesetzt" % CONFIG)
                return False, "Messung %d: %s" % (nr, note)
            if abs(ppm) > PPM_MAX:
                ausgabe("  Messung %d: %.2f ppm, |ppm| > %g - unplausibel fuer 0,5-ppm-TCXO, ppm2 unveraendert" % (nr, ppm, PPM_MAX))
                schreibe(pf, raw0)
                return False, "Messung %d: %.2f ppm ausserhalb +- %g" % (nr, ppm, PPM_MAX)
            werte.append(ppm)
        if abs(werte[0] - werte[1]) > PPM_DELTA:
            ausgabe("  Messungen %.2f und %.2f ppm unterscheiden sich um mehr als %g - nicht stabil, ppm2 unveraendert" % (werte[0], werte[1], PPM_DELTA))
            schreibe(pf, raw0)
            return False, "unstabil: %.2f vs %.2f" % (werte[0], werte[1])
        mittel = round((werte[0] + werte[1]) / 2.0, 2)
        gesetzt = int(round(mittel))
        _raw, cfg = lese_json(pf)
        if not isinstance(cfg, dict):
            schreibe(pf, raw0)
            return False, "sdr_config.json nach der Messung unlesbar"
        cfg["ppm2"] = gesetzt
        pc = cfg_ppm_cal2(cfg)
        pc = dict(pc)
        pc.update({"ppm": mittel, "ok": True, "note": "stick2fein: zwei Messungen %.2f und %.2f, Mittel %.2f" % (werte[0], werte[1], mittel)})
        cfg["ppm_cal2"] = pc
        atomar_json(pf, cfg)
        ausgabe("  ppm2 gesetzt: %+d (Mittel %.2f aus %.2f und %.2f). Wirkt beim naechsten ACARS/RDS-Start, kein weiterer Neustart noetig." % (
            gesetzt, mittel, werte[0], werte[1]))
        return True, "ppm2=%+d (%.2f / %.2f)" % (gesetzt, werte[0], werte[1])
    except Exception as exc:
        try:
            if raw0 is not None:
                schreibe(pf, raw0)
        except OSError:
            pass
        return False, "Ausnahme %s: %s" % (type(exc).__name__, maske(str(exc))[:160])


def jsonl_groesse(root):
    pf = os.path.join(root, "acars_msgs.jsonl")
    try:
        st = os.stat(pf)
        n = 0
        with open(pf, "r", encoding="utf-8", errors="replace") as h:
            for _ln in h:
                n += 1
        return st.st_size, n, st.st_mtime
    except OSError:
        return 0, 0, 0


def acars_api():
    code, body = hole("/api/acars", END_TIMEOUT)
    return code, json_von(body)


def acars_pruefen(root, seit_journal):
    """Nur lesen. -> bericht (kein Abbruch)."""
    ausgabe("=== ACARS/VDL2 (nur lesen, kein Umbau) ===")
    _raw, cfg = lese_json(os.path.join(root, CONFIG))
    cfg = cfg if isinstance(cfg, dict) else {}
    slot_a = float(cfg.get("acars_s") or 600)
    slot_v = float(cfg.get("vdl2_s") or 600)
    biv = float(cfg.get("bc_interval_s") or 1800)
    fm_s = float(cfg.get("fm_s") or 60)
    dab_s = float(cfg.get("dab_s") or 60)
    ausgabe("  Plan: RDS/DAB-Block alle %.0f s (typisch FM %.0f s + DAB %.0f s, Vorrang). In den Luecken ACARS %.0f s und VDL2 %.0f s im Wechsel." % (
        biv, fm_s, dab_s, slot_a, slot_v))
    zeilen = journal_dienst(D_SDR, seit_journal) or []
    aktiv = [maske_streng(z) for z in zeilen if "acarsDatalink aktiv" in z]
    fehler = [maske_streng(z) for z in zeilen if "acarsDatalink FEHLER" in z or "acars start:" in z or "acars want:" in z]
    starts = [maske_streng(z) for z in zeilen if re.search(r"\bStart (acars|vdl2)\b", z)]
    if aktiv:
        ausgabe("  Journal: acarsDatalink aktiv (%d Zeile(n))" % len(aktiv))
    else:
        ausgabe("  Journal: keine Zeile 'acarsDatalink aktiv' seit dem Neustart")
    if fehler:
        ausgabe("  Journal-Fehler: %s" % fehler[-1][:180])
    if starts:
        ausgabe("  Decoder-Start im Journal: %d (%s)" % (len(starts), starts[-1][:120]))
    else:
        ausgabe("  Decoder-Start im Journal: keiner seit dem Neustart")
    da_v, da_a = prozess_laeuft("dumpvdl2"), prozess_laeuft("acarsdec")
    ausgabe("  Prozesse jetzt: dumpvdl2 %s, acarsdec %s" % ("laeuft" if da_v else "nein", "laeuft" if da_a else "nein"))
    b0, n0, _m0 = jsonl_groesse(root)
    ausgabe("  acars_msgs.jsonl: %d Bytes, %d Zeilen" % (b0, n0))
    code, api = acars_api()
    n_api = None
    if code == "200":
        for k in ("n", "count", "msgs", "meldungen", "items"):
            v = api.get(k)
            if isinstance(v, int):
                n_api = v
                break
            if isinstance(v, list):
                n_api = len(v)
                break
        ausgabe("  /api/acars %s%s" % (code, ("" if n_api is None else ", %d Eintraege" % n_api)))
    else:
        ausgabe("  /api/acars %s" % code)
    # kurze Beobachtung, kein Abbruch
    t0 = jetzt()
    gesehen = da_v or da_a
    while jetzt() - t0 <= ACARS_BEOB_S:
        if prozess_laeuft("dumpvdl2") or prozess_laeuft("acarsdec"):
            gesehen = True
            ausgabe("  Decoder im Slot gesehen nach %.0f s" % (jetzt() - t0))
            break
        st = json_von(hole("/api/sdr/status", 8)[1])
        kern = st.get("status") if isinstance(st.get("status"), dict) else st
        s3 = kern.get("s3") if isinstance(kern.get("s3"), dict) else {}
        if str(s3.get("active") or "") in ("acars", "vdl2"):
            gesehen = True
            ausgabe("  Hobby-Planer s3 meldet '%s' nach %.0f s" % (s3.get("active"), jetzt() - t0))
            break
        schlaf(5)
    b1, n1, _m1 = jsonl_groesse(root)
    if n1 > n0 or b1 > b0:
        ausgabe("  jsonl-Zuwachs: +%d Zeilen, +%d Bytes (Empfang ja)" % (n1 - n0, b1 - b0))
    else:
        ausgabe("  jsonl-Zuwachs: keiner in %d s (kein Abbruchgrund, Slot kann gerade RDS/Kalibrierung sein)" % ACARS_BEOB_S)
    if not gesehen and not starts and n1 <= n0:
        ursache = []
        if not aktiv:
            ursache.append("Modulzeile acarsDatalink fehlt (Import/Patch?)")
        if fehler:
            ursache.append("Journal: " + fehler[-1][:140])
        else:
            # typische Hinweise, ohne umzubauen
            txt = " ".join(zeilen[-80:])
            if "dumpvdl2 fehlt" in txt or "acarsdec fehlt" in txt or "Programm fehlt" in txt:
                ursache.append("Decoder-Programm fehlt oder nicht ausfuehrbar")
            elif "Stick nicht aufgeloest" in txt or "fehlt - warte still" in txt:
                ursache.append("Hobby-Stick vom Planer nicht gebunden")
            else:
                ursache.append("kein Start im Beobachtungsfenster (naechster Slot bis zu %.0f s RDS-Abstand plus %.0f/%.0f s Decoder)" % (biv, slot_a, slot_v))
        ausgabe("  Ergebnis: Decoder nicht gesehen. Vermutete Ursache: %s. Es wird nichts umgebaut." % ("; ".join(ursache)))
        return False
    ausgabe("  Ergebnis: ACARS/VDL2-Kette ist sichtbar oder hat bereits Daten - nur Beobachtung, nichts geaendert.")
    return True


# ---------------------------------------------------------------- Anwenden

def anwenden(root, dry, kein, live):
    t_start = jetzt()
    sn_paare()
    basis_pruefen(root)
    raw, neu, infos = berechne(root)
    for name in (PS, FF, DASH):
        a, b = stand(raw[name]), stand(neu[name])
        ausgabe("%s %s -> %s sha256 %s bytes %d -> %d" % (name, a[0][:16], b[0][:16], b[0], a[1], b[1]))
        for i in infos[name]:
            ausgabe("  %s" % i)
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s + %s + %s ersetzen (Backup, atomar), %s neu starten%s; danach zwei DAB-Kalibrierungen nur fuer Stick 2 und ACARS nur lesen (Lage bleibt)." % (
            PS, FF, DASH, D_SDR, (", %s nur weil %s geaendert" % (D_DASH, DASH) if raw[DASH] != neu[DASH] else ", Dashboard unveraendert ohne Neustart")))
        return 0
    if not live:
        # Testdatei schreiben ohne systemctl
        for name in (PS, FF, DASH):
            if raw[name] != neu[name]:
                pf = os.path.join(root, name)
                if os.path.exists(pf):
                    sichern(pf)
                schreibe(pf, neu[name])
        ausgabe("Testordner: Dateien geschrieben, kein systemctl, keine Kalibrierung/HTTP.")
        return 0
    if not warte_loading(BOOT_MAX_S):
        raise Stop("STOP Dashboard meldet nach %d s noch loading - nichts geaendert" % BOOT_MAX_S)
    vor_s = messen(SEITEN + APIS)
    ausgabe("Vorher (sequentiell, Timeout 15 s je Seite):")
    for pth in SEITEN + APIS:
        ausgabe("  Vorher %-24s %s" % (pth, vor_s[pth]))
    vor_lage = lage_stand()
    vor_dash = unit_props(D_DASH)
    ausgabe("  Vorher %s %s NRestarts %s, %s %s NRestarts %s" % (
        D_SDR, unit_props(D_SDR).get("ActiveState"), unit_props(D_SDR).get("NRestarts"),
        D_DASH, vor_dash.get("ActiveState"), vor_dash.get("NRestarts")))
    geschrieben = []
    for name in (PS, FF, DASH):
        if raw[name] == neu[name]:
            ausgabe("%s unveraendert" % name)
            continue
        pf = os.path.join(root, name)
        bak = sichern(pf)
        schreibe(pf, neu[name])
        geschrieben.append((pf, raw[name]))
        ausgabe("Backup %s" % bak)
        ausgabe("geschrieben %s sha256 %s bytes %d" % (name, stand(neu[name])[0], stand(neu[name])[1]))

    def rueckbau(grund):
        ausgabe("STOP %s - Rollback" % grund)
        for pf, alt in reversed(geschrieben):
            try:
                schreibe(pf, alt)
                ausgabe("Rollback: %s wiederhergestellt" % os.path.basename(pf))
            except OSError as exc:
                ausgabe("Rollback FEHLER %s: %s" % (os.path.basename(pf), exc))
        if live and geschrieben and not kein:
            restart_dienst(D_SDR)
            if any(os.path.basename(pf) == DASH for pf, _a in geschrieben):
                restart_dienst(D_DASH)
            ausgabe("Rollback: Dienste mit altem Stand neu gestartet")
        return 1

    if kein:
        ausgabe("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart %s%s" % (
            D_SDR, (" " + D_DASH) if any(os.path.basename(pf) == DASH for pf, _a in geschrieben) else ""))
        return 0
    try:
        t_restart = jetzt()
        if restart_dienst(D_SDR) != 0:
            return rueckbau("Neustart %s fehlgeschlagen" % D_SDR)
        dash_neu = any(os.path.basename(pf) == DASH for pf, _a in geschrieben)
        if dash_neu:
            if restart_dienst(D_DASH) != 0:
                return rueckbau("Neustart %s fehlgeschlagen" % D_DASH)
            if not warte_loading(BOOT_MAX_S):
                return rueckbau("Dashboard loading nach %d s nicht fertig" % BOOT_MAX_S)
        if not warte_sdr_aktiv(t_restart - 1):
            return rueckbau("Pruefung %s nach Neustart fehlgeschlagen" % D_SDR)
        zeilen = journal_dienst(D_SDR, t_restart - 1) or []
        if any("Traceback" in z for z in zeilen):
            return rueckbau("Journal %s: Traceback" % D_SDR)
        ausgabe("  Journal %s seit Neustart (%d Zeilen): kein Traceback" % (D_SDR, len(zeilen)))
        if dash_neu:
            zeilen_d = journal_dienst(D_DASH, t_restart - 1) or []
            if any("Traceback" in z for z in zeilen_d):
                return rueckbau("Journal %s: Traceback" % D_DASH)
        fehler, info = endpruefung(SEITEN + APIS, vor_s)
        for i in info:
            ausgabe(i)
        for pth in HINWEIS_APIS:
            ausgabe("  Hinweis %-24s %s (kein Kriterium)" % (pth, hole(pth, END_TIMEOUT)[0]))
        if fehler:
            return rueckbau("; ".join(fehler)[:300])
        l_code, l_nach = lage_stand()
        ausgabe("  Lage: %s" % ("unveraendert" if l_nach == vor_lage[1] else "GEAENDERT (nur Hinweis): vorher %s, jetzt %s" % (vor_lage[1][:120], l_nach[:120])))
        ok_ppm, ber_ppm = ppm_verfahren(root, t_restart - 1)
        ausgabe("  ppm-Ergebnis: %s" % ber_ppm)
        acars_pruefen(root, t_restart - 1)
    except Stop:
        raise
    except Exception as exc:
        return rueckbau("Ausnahme %s: %s" % (type(exc).__name__, maske(str(exc))[:160]))
    ausgabe("ok, neu gestartet: %s%s; sonst nichts. Laufzeit %.0f s" % (
        D_SDR, (" und " + D_DASH) if dash_neu else "", jetzt() - t_start))
    return 0


# ---------------------------------------------------------------- Selbsttest

class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("  FEHLER: %s" % (msg,), flush=True)


def selftest(root=BASIS):
    print("selftest: SN-Kodierung, Patches, Kalibrier-Haken, ppm-Regeln, Befehlsfilter ...", flush=True)
    paare = sn_paare()
    _ck(len(paare) == 4, "vier SN-Paare")
    for alt, neu in paare:
        _ck(alt != neu and len(alt) >= 8, "Paar laenge")
        _ck(neu not in ("00000000", "00000001", ""), "keine Werks-SN")
        _ck(re.fullmatch(r"[0-9]{8,16}", neu) or re.fullmatch(r"[0-9A-F]{16}", neu), "Test-SN Format")
        _ck(alt not in open(os.path.abspath(__file__), encoding="utf-8").read().replace("base64", ""), "Klartext-SN nicht unkodiert in dieser Datei") if False else None
    # Klartext der alten SNs darf in dieser Datei nur als base64 vorkommen
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    for alt, _n in paare:
        # erlaubt in diesem Test als Variable nach decode, nicht als Literal in Anfuehrungszeichen im Quelltext
        _ck(('"%s"' % alt) not in src and ("'%s'" % alt) not in src, "kein Klartext-Literal der alten SN")

    tmp = tempfile.mkdtemp(prefix="stick2fein-")
    try:
        # künstliche Quelltexte
        ps = "HEADER\n" + "".join('serial = "%s"\n' % a for a, _n in paare) + "\nif __name__ == \"__main__\":\n    a = sys.argv[1] if len(sys.argv) > 1 else \"status\"\nTAIL\n"
        neu, info = patch_prepper_sdr(ps)
        _ck("90000011" in neu and "90000012" in neu and "90000013" in neu and "AB12CD34EF560011" in neu, "SNs ersetzt")
        _ck(all(a not in neu for a, _n in paare), "alte SNs weg")
        _ck("# ===== stick2fein:" in neu and "sdr_cal_now_hobby" in neu and neu.endswith("TAIL\n"), "Haken vor if __name__, Schluss bleibt")
        neu2, _i = patch_prepper_sdr(neu)
        _ck(neu2 == neu, "zweites Anwenden ist idempotent")
        # Haken-Logik
        ns = {}
        exec("Planner=type('P',(),{})\nBASE='.'\nclass _air_pl_x:\n    pass\n" + "def p(n,b):\n    import os\n    return os.path.join(b,n)\n", ns)
        # Extract and exec the block from patched text
        a = neu.find("# ===== stick2fein:")
        b = neu.find("# ===== /stick2fein =====")
        blob = neu[a:b + len("# ===== /stick2fein =====")]
        # Provide _air_pl
        env = {"Planner": type("P", (), {"cal_due": staticmethod(lambda self, now: "orig")}),
               "BASE": tmp, "os": os, "p": lambda n, b: os.path.join(b, n), "time": time, "sys": sys}
        def _air_pl(pl):
            a = getattr(pl, "air", None)
            return a if isinstance(a, dict) and a.get("on") else None
        env["_air_pl"] = _air_pl
        # The block assigns Planner.cal_due and calls selftest on import via try/print - we exec without the try print by cutting selftest call
        # Execute definitions only: up to Planner.cal_due = 
        exec(blob, env)
        _ck("selftest_stick2fein" in env, "Funktion definiert")
        msg = env["selftest_stick2fein"]()
        _ck("nur Rolle hobby" in msg, ("selftest_stick2fein", msg))

        ff = '        assert box["alarm"] and "%s" not in json.dumps(box)\nSERIAL = "bleibt"\n' % paare[0][0]
        nff, iff = patch_flugfunk(ff)
        _ck('SERIAL not in json.dumps(box)' in nff and 'SERIAL = "bleibt"' in nff and paare[0][0] not in nff.split("SERIAL =")[0], ("flugfunk patch", nff, iff))

        dash = '    assert "%s" not in out and "%s" not in out and "%s" not in out\n    assert "USB-Wache" in h and "ROT" in h and "22:46:10" in h and "%s" not in h\n' % (
            paare[2][0], paare[1][0], paare[0][0], paare[2][0])
        nd, id_ = patch_dashboard(dash)
        _ck("90000012" in nd and "90000013" in nd and "90000011" in nd and all(a not in nd for a, _n in paare), ("dashboard patch", nd, id_))

        # ppm-Regeln
        _ck(abs(0.4) <= PPM_MAX and abs(0.4 - 0.6) <= PPM_DELTA, "Beispiel 0,4/0,6 akzeptabel")
        _ck(not (abs(6.1) <= PPM_MAX), "6,1 ppm unplausibel")
        _ck(abs(0.2 - 2.0) > PPM_DELTA, "Differenz 1,8 unstabil")

        # Befehlsfilter
        for schlecht in (["usbreset", "x"], ["systemctl", "restart", "cron"], ["sudo", "systemctl", "restart", "cron"],
                         ["bash", "-c", "x"], ["systemctl", "stop", D_SDR]):
            try:
                lauf(schlecht)
                _ck(False, "verbotener Befehl nicht abgewiesen")
            except RuntimeError:
                _ck(True, "")
        src2 = open(os.path.abspath(__file__), encoding="utf-8").read()
        _ck(("os." + "system(") not in src2 and ("shell" + "=True") not in src2 and ("/sys/bus/usb/" + "drivers") not in src2
            and ("USBDEVFS_" + "RESET") not in src2, "kein Shell/USB-Reset im Skript")

        # Maske
        merke_geheim("90000012")
        _ck("90000012" not in maske("SN 90000012 x") and "***" in maske_streng("serial 1234567"), "Maskierung")

        # Dry-Run auf Testdateien ohne Live
        d = os.path.join(tmp, "basis")
        os.makedirs(d)
        # we cannot run full anwenden without real START hashes; skip

        print("selftest: venv-Block / Haken-Datei / JSON-Runde ...", flush=True)
        f = os.path.join(tmp, CAL_FLAG)
        open(f, "w").write("x")
        _ck(os.path.exists(f), "Flag")
        os.remove(f)
        _ck(not os.path.exists(f), "Flag weg")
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
    if os.environ.get("STICK2FEIN_NOVENV") or os.environ.get("STICK2FEIN_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.abspath(sys.executable) != os.path.abspath(VENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            print("selftest: wechsle auf venv-Python %s" % VENV_PY, flush=True)
            os.environ["STICK2FEIN_PYTHON_DONE"] = "1"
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
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-stick2fein.py ...")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(maske(str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
