#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-mos-step1: Schritt 1 fuer /wetter (Frank 13.12.2026) - legt NUR das neue Backend-Modul wetter_mos.py (wettermos-1) an.
MOS (Model Output Statistics) + Sensor-QC: Online-Cache, Funk-Layer mit QC OK/Drift/Frozen/Standby, T-Beam- und DWD-Funk-Standby-Slots,
dynamische Konfidenz, Regime-MOS je Quelle x Regime, Lehrer-Sperre, MAD, N=250, Brier/Hit-Rate, reset_kalibrierung.
dashboard.py, acars_wetter.py, flugfunk.py, adsb_erweitert.py, database.py: Hash-Guard (nur lesen); Abweichung -> STOP, nichts geschrieben.
fullcheck.sh nur vorher/nachher verglichen. KEIN Dienst-Neustart (dashboard.py bindet wetter_mos.py erst in Schritt 2 ein).
Keine Datenbank-Aenderung durch dieses Skript (keine root-eigenen -wal/-shm), kein __pycache__, keine Netzabfrage ausser lokal 127.0.0.1 (Seitenpruefung).
Besitzer/Rechte von wetter_mos.py wie flugfunk.py; existiert wetter_mos.py schon mit anderem Inhalt: Backup, atomar, Auto-Rollback.
Optionen: --selftest  --dry-run  --basis DIR  (--apply = Standardlauf)
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zlib

sys.dont_write_bytecode = True

KENNUNG = "wetter-mos-step1"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
MOD = "wetter_mos.py"
V_NEU = "wettermos-1"
REF = "flugfunk.py"
ENDE = ("9e33bd7f3ddbef57181b14ff7d98fca3ff3c97395c0c04a3b40024b46888f574", 69954)
FEST = {"dashboard.py": ("7978b1d5ef3c8035460d862acb9d6107a2a6c0c80c50ee70620a81873f9e26ce", 1593668),
        "acars_wetter.py": ("36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724", 151135),
        "flugfunk.py": ("be2bb336a1f077886b8469c27bc262bbefd178878808cde80b21f6f57fa6cc63", 236229),
        "adsb_erweitert.py": ("5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6", 126728),
        "database.py": ("8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3", None)}
FC_SOLL = "392f2293bcc1389e7c19923adf53d46a4a1d3b642b969d79740b6f579bd153ec"
FEST_INFO = ("eddn_atis.py", "lage_pages.py", "acars_kachel.py", "prepper_sdr.py", "zusatzinfo.py", "fullcheck.sh")
SEITEN = ["/", "/umwelt", "/adsb"]
HOLE = None
RUN = None

NEU_B64 = (
    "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",
)


class Stop(Exception):
    pass


def ausgabe(*t):
    print(" ".join(str(x) for x in t), flush=True)


def stand(raw):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def stempel():
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        return datetime.fromtimestamp(time.time(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    if not p or not os.path.isfile(p):
        return None
    with open(p, "rb") as h:
        return h.read()


def neu_daten():
    raw = zlib.decompress(base64.b64decode("".join(NEU_B64)))
    if stand(raw) != ENDE:
        raise Stop("STOP eingebettete Datei %s beschaedigt" % MOD)
    return raw


def fest_pfad(root, n):
    return os.path.join(os.path.dirname(os.path.abspath(root)), n) if n == "fullcheck.sh" else os.path.join(root, n)


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
    k = 1
    while os.path.exists(ziel):
        ziel = "%s.bak-%s-%s-%d" % (p, KENNUNG, stempel(), k)
        k += 1
    shutil.copy2(p, ziel)
    try:
        st = os.stat(p)
        os.chown(ziel, st.st_uid, st.st_gid)
    except OSError:
        pass
    d, name = os.path.dirname(p) or ".", os.path.basename(p) + ".bak-" + KENNUNG + "-"
    for x in sorted(f for f in os.listdir(d) if f.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return ziel


def schreibe(p, daten, owner_mode):
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = p + ".%s-tmp" % KENNUNG
    try:
        with open(tmp, "wb") as h:
            h.write(raw)
            h.flush()
            os.fsync(h.fileno())
        os.chmod(tmp, owner_mode[2])
        try:
            os.chown(tmp, owner_mode[0], owner_mode[1])
        except OSError:
            pass
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    if not (name == "systemctl" and len(cmd) >= 3 and cmd[1] == "show" and cmd[2] == D_DASH):
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def unit_snap():
    d = {}
    rc, out = lauf(["systemctl", "show", D_DASH, "-p", "MainPID", "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestamp"], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def hole(p, timeout=20):
    if HOLE is not None:
        return HOLE(p, timeout)
    try:
        with urllib.request.urlopen(URL + p, timeout=timeout) as r:
            r.read(4000000)
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def fest_stand(root):
    return {n: (stand(lesen(fest_pfad(root, n))) if lesen(fest_pfad(root, n)) is not None else None) for n in FEST_INFO}


def db_stand(root):
    out = {}
    try:
        for f in os.listdir(root):
            if f.endswith((".db", ".db-wal", ".db-shm")):
                try:
                    out[f] = os.stat(os.path.join(root, f)).st_uid
                except OSError:
                    pass
    except OSError:
        pass
    return out


def root_db_neu(vor, nach):
    return sorted(n for n, u in nach.items() if u == 0 and vor.get(n) != 0)


def guard(root):
    for n, (sha, by) in FEST.items():
        raw = lesen(os.path.join(root, n))
        if raw is None:
            raise Stop("STOP Hash-Guard: %s fehlt in %s - nichts geschrieben" % (n, root))
        h, b = stand(raw)
        if h != sha or (by is not None and b != by):
            raise Stop("STOP Hash-Guard: %s ist %s/%d statt %s.../%s - nichts geschrieben" % (n, h[:16], b, sha[:8], by if by is not None else "?"))
        ausgabe("%-24s unveraendert (Soll %s... ok)" % (n, sha[:8]))


def fullcheck_info(root):
    raw = lesen(fest_pfad(root, "fullcheck.sh"))
    if raw is None:
        return "fullcheck.sh nicht gefunden (nur Info)"
    h = stand(raw)[0]
    txt = raw.decode("utf-8", "replace")
    bezug = MOD in txt or "wetter_mos" in txt
    return "fullcheck.sh sha %s%s, kennt %s: %s (prueft nur dashboard.py/lage_pages.py-Marker + feste REFS; neue Datei ohne Einfluss auf die Punkte)" % (
        h[:16], " = Soll" if h == FC_SOLL else " (weicht vom Soll 392f2293 ab, nur Info)", MOD, "ja" if bezug else "nein")


def anwenden(root, dry, live):
    neu = neu_daten()
    guard(root)
    p = os.path.join(root, MOD)
    ref = os.path.join(root, REF)
    om = meta(ref)
    vorhanden = lesen(p)
    if vorhanden is not None and stand(vorhanden) == ENDE and meta(p) == om:
        ausgabe("%s bereits angewandt (%s, sha %s), nichts zu tun" % (MOD, V_NEU, ENDE[0][:16]))
        return 0
    try:
        compile(neu.decode("utf-8"), MOD, "exec")
    except SyntaxError as e:
        raise Stop("STOP %s laesst sich nicht kompilieren: %s" % (MOD, e))
    ausgabe(fullcheck_info(root))
    if dry:
        ausgabe("dry-run: wuerde %s anlegen (%d Bytes, sha %s, Besitzer/Rechte wie %s %d:%d %04o)%s" % (
            MOD, ENDE[1], ENDE[0][:16], REF, om[0], om[1], om[2], ", vorhandene Datei wuerde gesichert" if vorhanden is not None else ""))
        return 0
    fest0, db0 = fest_stand(root), db_stand(root)
    vorher, unit0 = {}, {}
    if live:
        unit0 = unit_snap()
        ausgabe("Vorher:")
        for s in SEITEN:
            vorher[s] = hole(s)
            ausgabe("  Vorher  %-26s %s" % (s, vorher[s]))
        ausgabe("  Vorher  %s %s MainPID %s NRestarts %s" % (D_DASH, unit0.get("ActiveState", "?"), unit0.get("MainPID", "?"), unit0.get("NRestarts", "?")))
        if any(v != 200 for v in vorher.values()) or unit0.get("ActiveState") != "active":
            raise Stop("STOP Dashboard vorher nicht gesund (Seiten %s, Dienst %s) - nichts geschrieben" % (vorher, unit0.get("ActiveState")))
    bak = sichern(p) if vorhanden is not None else None
    if bak:
        ausgabe("Backup %s" % bak)

    def zurueck(grund):
        try:
            if bak:
                tmpz = p + ".%s-tmp" % KENNUNG
                shutil.copy2(bak, tmpz)
                mb = meta(bak)
                try:
                    os.chown(tmpz, mb[0], mb[1])
                except OSError:
                    pass
                os.replace(tmpz, p)
            elif os.path.exists(p):
                os.remove(p)
        except OSError:
            pass
        raise Stop("STOP %s - zurueckgesetzt (Rollback, %s)" % (grund, "Backup wiederhergestellt" if bak else "neue Datei entfernt"))

    try:
        schreibe(p, neu, om)
    except OSError as e:
        zurueck("Schreiben fehlgeschlagen: %s" % e)
    if stand(lesen(p)) != ENDE:
        zurueck("geschriebene Datei hat falschen Hash")
    if meta(p) != om and (os.geteuid() == 0 or meta(p)[2] != om[2]):
        zurueck("Besitzer/Rechte %s statt %s" % (meta(p), om))
    if fest_stand(root) != fest0:
        zurueck("feste Datei waehrend des Laufs veraendert")
    try:
        guard_q = io.StringIO()
        with contextlib.redirect_stdout(guard_q):
            guard(root)
    except Stop as e:
        zurueck(str(e))
    m = meta(p)
    ausgabe("geschrieben %s sha256 %s bytes %d, Besitzer/Rechte %d:%d %04o (wie %s)" % (MOD, ENDE[0], ENDE[1], m[0], m[1], m[2], REF))
    rdb = root_db_neu(db0, db_stand(root))
    if rdb:
        zurueck("root-eigene Datenbank-Datei(en) entstanden: %s" % ", ".join(rdb))
    if [f for f in os.listdir(root) if f == "__pycache__" and os.stat(os.path.join(root, f)).st_uid == 0 and os.path.getmtime(os.path.join(root, f)) > time.time() - 120]:
        ausgabe("  Hinweis: __pycache__ kuerzlich von root geaendert (nicht durch dieses Skript)")
    if live:
        ausgabe("Nachher (kein Neustart):")
        nach = {}
        for s in SEITEN:
            nach[s] = hole(s)
            ausgabe("  Nachher %-26s %s" % (s, nach[s]))
        unit1 = unit_snap()
        ausgabe("  Nachher %s %s MainPID %s NRestarts %s" % (D_DASH, unit1.get("ActiveState", "?"), unit1.get("MainPID", "?"), unit1.get("NRestarts", "?")))
        if any(v != 200 for v in nach.values()):
            zurueck("Seite nachher nicht 200: %s" % nach)
        if unit1.get("ActiveState") != "active" or unit1.get("MainPID") != unit0.get("MainPID"):
            zurueck("Dienst veraendert (MainPID %s -> %s)" % (unit0.get("MainPID"), unit1.get("MainPID")))
        ausgabe("  Dienst unveraendert (kein Neustart, gleiche MainPID), keine root-eigenen -wal/-shm")
    ausgabe("ok: %s angelegt, keine andere Datei geaendert, kein Neustart (Einbindung in Schritt 2)" % MOD)
    return 0


# ------------------------------------------------------------------ Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(c, m):
    _R.n += 1
    if not c:
        _R.fehler.append(m)


def _basis_stand(root):
    """Code *.py/*.sh: sha+Besitzer+Rechte; eigene Spuren; DB-Dateien nur Name+Besitzer (laufender Dienst darf schreiben)."""
    out = {"code": {}, "eigen": set(), "db": {}}
    try:
        namen = os.listdir(root)
    except OSError:
        return out
    for f in namen:
        p = os.path.join(root, f)
        try:
            if (f.endswith(".py") or f.endswith(".sh")) and os.path.isfile(p) and ".bak-" not in f:
                out["code"][f] = stand(lesen(p)) + meta(p)
            if (".bak-" + KENNUNG) in f or f.endswith(".%s-tmp" % KENNUNG):
                out["eigen"].add(f)
            if f.endswith((".db", ".db-wal", ".db-shm")):
                out["db"][f] = os.stat(p).st_uid
            if f == "__pycache__":
                out["pyc"] = sorted(x for x in os.listdir(p) if x.startswith("wetter_mos"))
        except OSError:
            pass
    fc = fest_pfad(root, "fullcheck.sh")
    if os.path.isfile(fc):
        out["code"]["../fullcheck.sh"] = stand(lesen(fc)) + meta(fc)
    return out


def _basis_fehler(vor, nach):
    f = []
    for n in sorted(vor["code"]):
        if n not in nach["code"]:
            f.append("Code-Datei %s fehlt nach dem Selbsttest" % n)
        elif nach["code"][n] != vor["code"][n]:
            f.append("Code-Datei %s in der Basis veraendert (SHA256/Besitzer/Rechte)" % n)
    for n in sorted(set(nach["code"]) - set(vor["code"])):
        f.append("neue Code-Datei %s in der Basis" % n)
    if nach["eigen"] - vor["eigen"]:
        f.append("Selbsttest hat eigene Dateien hinterlassen: %s" % ", ".join(sorted(nach["eigen"] - vor["eigen"])[:5]))
    for n in sorted(nach["db"]):
        if nach["db"][n] == 0 and vor["db"].get(n) != 0:
            f.append("root-eigene Datenbank-Datei %s in der Basis" % n)
    if nach.get("pyc", []) != vor.get("pyc", []):
        f.append("__pycache__/wetter_mos* entstanden")
    return f


def _modultest(tmp):
    md = os.path.join(tmp, "mod")
    os.makedirs(md)
    with open(os.path.join(md, MOD), "wb") as h:
        h.write(neu_daten())
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env.pop(k, None)
    try:
        r = subprocess.run([sys.executable, "-B", "-W", "error", MOD, "selftest"], cwd=md, capture_output=True, text=True, timeout=600, env=env)
        out, rc = (r.stdout or "") + (r.stderr or ""), r.returncode
    except subprocess.TimeoutExpired:
        out, rc = "Zeitueberschreitung", 1
    m = re.search(r"WMTEST: (\d+) Pruefungen, (\d+) Fehler", out)
    _ck(rc == 0 and m is not None and m.group(2) == "0" and ("selftest wetterMos ok (%s)" % V_NEU) in out, "Modul-Selbsttest: rc %s %s" % (rc, out[-1200:]))
    if m:
        _R.n += int(m.group(1))
    for x in [x for x in out.splitlines() if x.startswith(("WMTEST:", "  FEHLER", "selftest"))][-8:]:
        ausgabe("  wetter_mos: %s" % x[:300])
    _ck(not os.path.exists(os.path.join(md, "__pycache__")), "Modul-Selbsttest ohne __pycache__")
    # statische Pruefungen: nur Standardbibliothek, Schalter, keine Platzhalter
    txt = neu_daten().decode("utf-8")
    imp = set(re.findall(r"^\s*(?:import|from)\s+([a-zA-Z_][\w]*)", txt, re.M))
    erlaubt = {"__future__", "collections", "json", "math", "os", "sqlite3", "statistics", "sys", "threading", "time", "zoneinfo", "datetime", "urllib", "tempfile", "shutil", "traceback"}
    _ck(imp <= erlaubt, "nur Standardbibliothek: %s" % sorted(imp - erlaubt))
    _ck('RDZ_SONDE_URL = ""' in txt and "DWD_FUNK_AKTIV = False" in txt and 'VERSION = "%s"' % V_NEU in txt, "Schalter T-Beam/DWD-Funk deaktiviert, Version")
    _ck("HOME_LAT = 49.557802" in txt and "HOME_LON = 11.155023" in txt and "HOME_ALT_M = 431.8" in txt and 'TZ_NAME = "Europe/Berlin"' in txt, "Standort/Zeitzone")
    _ck(not re.search(r"\b(TODO|FIXME|XXX|pass\s*#\s*platzhalter)\b", txt, re.I) and "NotImplementedError" not in txt, "keine Platzhalter")
    for fn in ("init_db", "laden", "install", "rel_stop", "reset_kalibrierung", "online", "funk", "prognose", "kalibrierung", "berechnen", "parse_rdz_sonde", "sonde_abruf", "dwd_funk", "status", "lernen", "qc_status", "konfidenz"):
        _ck(re.search(r"^def %s\(" % fn, txt, re.M) is not None, "Funktion %s fehlt" % fn)
    ausgabe("  statisch: nur Standardbibliothek, Schalter aus (T-Beam/DWD-Funk Standby), Standort/Zeitzone, keine Platzhalter, oeffentliche API vollstaendig")


def _fullcheck_test(root, tmp):
    fc = fest_pfad(root, "fullcheck.sh")
    raw = lesen(fc)
    _ck(raw is not None, "fullcheck.sh fehlt neben der Basis (%s)" % fc)
    if raw is None:
        return
    txt = raw.decode("utf-8", "replace")
    _ck(MOD not in txt and "wetter_mos" not in txt, "fullcheck.sh kennt wetter_mos nicht (keine Soll-Pruefung betroffen)")
    # Was fullcheck im Projektordner ueber Dateien prueft: Marker nur in dashboard.py/lage_pages.py, Geheimnis-Suche *.env/*.pem/*.key/.netrc/id_*, .bak-Zaehler (Info)
    geheim = re.compile(r"(\.env|\.pem|\.key|\.netrc|^id_rsa|^id_ed25519)$")
    _ck(not geheim.search(MOD), "Dateiname faellt nicht unter die Geheimnis-Suche")
    m = re.search(r"for mf in \"\$DASHF\" \"\$APP/lage_pages.py\"", txt)
    _ck(m is not None, "Marker-Pruefung nur dashboard.py/lage_pages.py")
    ausgabe("  " + fullcheck_info(root))
    bash = shutil.which("bash")
    if bash:
        r = subprocess.run([bash, "-n", fc], capture_output=True, text=True, timeout=30)
        _ck(r.returncode == 0, "bash -n fullcheck.sh")


def selftest(root=BASIS):
    global schreibe, HOLE, RUN
    _R.n, _R.fehler = 0, []
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="apply-wmos-")
    uid = os.geteuid() if hasattr(os, "geteuid") else -1
    basis0 = _basis_stand(root)
    try:
        for n, (sha, by) in FEST.items():
            raw = lesen(os.path.join(root, n))
            _ck(raw is not None and stand(raw)[0] == sha and (by is None or stand(raw)[1] == by), "feste Datei %s fehlt oder ist nicht der erwartete Stand" % n)
        if _R.fehler:
            raise Stop("Basis passt nicht: " + "; ".join(_R.fehler[:3]))
        ausgabe("selftest uid %s, Basis %s, neues Modul %s (%s, %d B, sha %s)" % (uid, root, MOD, V_NEU, ENDE[1], ENDE[0][:16]))
        neu = neu_daten()
        compile(neu.decode("utf-8"), MOD, "exec")
        _modultest(tmp)
        _fullcheck_test(root, tmp)

        def frisch(name, owner=None, mit_mod=None):
            d = os.path.join(tmp, name)
            os.makedirs(d)
            for n in list(FEST) + [x for x in FEST_INFO if x != "fullcheck.sh"]:
                if os.path.isfile(os.path.join(root, n)):
                    shutil.copy2(os.path.join(root, n), os.path.join(d, n))
            os.chmod(os.path.join(d, REF), 0o664)
            if mit_mod is not None:
                with open(os.path.join(d, MOD), "wb") as h:
                    h.write(mit_mod)
                os.chmod(os.path.join(d, MOD), 0o600)
            if owner is not None and uid == 0:
                for n in os.listdir(d):
                    os.chown(os.path.join(d, n), owner[0], owner[1])
            return d

        def ruf(*a):
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    rc = main(list(a))
            except Exception as exc:
                rc = "EXC %s" % exc
            return rc, buf.getvalue()

        def eig(d):
            return sorted(f for f in os.listdir(d) if KENNUNG in f)

        d = frisch("dry")
        rc, out = ruf("--basis", d, "--dry-run")
        _ck(rc == 0 and not os.path.exists(os.path.join(d, MOD)) and not eig(d) and "wuerde" in out, "dry-run schreibt nichts: %s" % out[-300:])
        for name, owner in (("a", None), ("b", (1234, 1234))):
            d = frisch(name, owner=owner)
            p = os.path.join(d, MOD)
            m_ref = meta(os.path.join(d, REF))
            fs = {n: stand(lesen(os.path.join(d, n))) for n in os.listdir(d)}
            rc, out = ruf("--basis", d)
            _ck(rc == 0 and lesen(p) is not None and stand(lesen(p)) == ENDE, "%s: rc %s %s" % (name, rc, out[-300:]))
            _ck(lesen(p) is not None and meta(p) == m_ref and meta(p)[2] == 0o664, "%s: Besitzer/Rechte wie flugfunk.py %s / %s" % (name, meta(p) if lesen(p) else None, m_ref))
            if owner is not None and uid == 0:
                _ck(meta(p)[:2] == (1234, 1234), "%s: fremder Besitzer 1234:1234 uebernommen" % name)
            _ck(all(stand(lesen(os.path.join(d, n))) == fs[n] for n in fs), "%s: keine andere Datei geaendert" % name)
            _ck(not eig(d) and sorted(os.listdir(d)) == sorted(list(fs) + [MOD]), "%s: nur %s neu, kein Backup/Temp, kein __pycache__ %s" % (name, MOD, sorted(set(os.listdir(d)) - set(fs))))
            rc, out = ruf("--basis", d)
            _ck(rc == 0 and "bereits angewandt" in out and not eig(d), "%s: Idempotenz %s" % (name, out[-200:]))
        ausgabe("  Anwenden/Idempotenz/Rechte geprueft (fremder Besitzer unter root: %s)" % ("ja" if uid == 0 else "nein, nur eigener"))
        d = frisch("vorh", mit_mod=b"# alt\n")
        rc, out = ruf("--basis", d)
        b = eig(d)
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == ENDE and len(b) == 1 and lesen(os.path.join(d, b[0])) == b"# alt\n" and meta(os.path.join(d, MOD))[2] == 0o664,
            "vorhandene Datei: Backup + Ersatz %s %s" % (b, out[-200:]))
        for fn in FEST:
            d = frisch("g_" + fn.replace(".", "_"))
            with open(os.path.join(d, fn), "ab") as h:
                h.write(b"\n")
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "Hash-Guard" in out and fn in out and not os.path.exists(os.path.join(d, MOD)) and not eig(d), "Guard %s: %s" % (fn, out[-200:]))
            d = frisch("gf_" + fn.replace(".", "_"))
            os.remove(os.path.join(d, fn))
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "Hash-Guard" in out and not os.path.exists(os.path.join(d, MOD)), "Guard fehlende %s" % fn)
        orig = schreibe
        try:
            def wr(pp, daten, om):
                orig(pp, daten + b"# kaputt\n", om)
            schreibe = wr
            d = frisch("rb")
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "zurueckgesetzt" in out and not os.path.exists(os.path.join(d, MOD)) and not [f for f in os.listdir(d) if f.endswith("-tmp")], "Rollback neue Datei %s" % out[-200:])
            d = frisch("rb2", mit_mod=b"# alt\n")
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "zurueckgesetzt" in out and lesen(os.path.join(d, MOD)) == b"# alt\n", "Rollback mit Backup %s" % out[-200:])
        finally:
            schreibe = orig
        # simulierter Live-Lauf (Seiten/Dienst gefaelscht, Basis = Temp)
        for mode in ("ok", "vorher500", "nachher500", "neustart", "rootwal"):
            d = frisch("live_" + mode)
            st = {"n": 0, "calls": []}

            def fh(pp, to, mode=mode, st=st):
                st["n"] += 1
                if mode == "vorher500" and st["n"] <= 3:
                    return 500
                if mode == "nachher500" and st["n"] > 3:
                    return 503
                return 200

            def fr(cmd, to, mode=mode, st=st):
                st["calls"].append(cmd)
                pid = "111" if (mode != "neustart" or len(st["calls"]) == 1) else "222"
                if mode == "rootwal" and uid == 0 and len(st["calls"]) == 1:
                    with open(os.path.join(d, "lagezentrum.db-wal"), "wb") as h:
                        h.write(b"")
                return 0, "MainPID=%s\nActiveState=active\nNRestarts=0\nActiveEnterTimestamp=x\n" % pid
            HOLE, RUN = fh, fr
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    try:
                        rc = anwenden(d, False, True)
                    except Stop as e:
                        print(str(e))
                        rc = 2
                out = buf.getvalue()
            finally:
                HOLE, RUN = None, None
            da = os.path.exists(os.path.join(d, MOD))
            if mode == "ok":
                _ck(rc == 0 and da and "kein Neustart" in out and "Nachher /umwelt" in out and all(c[1] == "show" for c in st["calls"]), "Live ok: %s" % out[-400:])
            elif mode == "rootwal" and uid != 0:
                _ck(rc == 0 and da, "Live rootwal (ohne root nur ok-Fall): %s" % out[-200:])
            else:
                _ck(rc == 2 and not da and ("nichts geschrieben" in out or "Rollback" in out), "Live %s: rc %s %s" % (mode, rc, out[-300:]))
        ausgabe("  simulierter Live-Lauf ok + 4 Fehlerfaelle (vorher 500, nachher 503, Neustart, root-eigene -wal) geprueft, nie restart")
        for cmd in (["systemctl", "restart", D_DASH], ["rm", "-rf", "/"], ["sudo", "systemctl", "restart", D_DASH]):
            try:
                lauf(cmd)
                _ck(False, "Befehl haette abgelehnt werden muessen: %s" % cmd)
            except RuntimeError:
                _ck(True, "")
    except Stop as e:
        _R.fehler.append(str(e))
    except Exception as e:
        _R.fehler.append("Ausnahme %s: %s" % (type(e).__name__, e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    bf = _basis_fehler(basis0, _basis_stand(root))
    _ck(not bf, "Basis: %s" % "; ".join(bf[:4]))
    ausgabe("  Basis unveraendert (Code-Dateien byte-gleich, Besitzer/Rechte gleich, keine eigenen Backups/Temp-Dateien, kein __pycache__/wetter_mos*, keine neuen root-eigenen Datenbank-Dateien; laufende Dienst-Aenderungen an *.db/-wal/-shm ignoriert): %s"
            % ("ja" if not bf else "NEIN - " + "; ".join(bf[:4])))
    b0 = {"code": {"x.py": (("a", 1), (1000, 1000, 0o644))}, "eigen": set(), "db": {"lagezentrum.db-wal": 1000}}
    bd = {"code": dict(b0["code"]), "eigen": set(), "db": {"lagezentrum.db-wal": 1000, "lagezentrum.db-shm": 1000, "lagezentrum.db": 1000}}
    _ck(_basis_fehler(b0, bd) == [], "Dienst-Aenderungen an *.db/-wal/-shm duerfen keinen Fehler geben")
    _ck(any("root-eigene" in x for x in _basis_fehler(b0, dict(bd, db={"lagezentrum.db-wal": 0}))), "root-eigene -wal muss erkannt werden")
    _ck(any("Code-Datei" in x for x in _basis_fehler(b0, dict(bd, code={"x.py": (("b", 1), (1000, 1000, 0o644))}))), "veraenderte .py muss erkannt werden")
    _ck(any("neue Code-Datei" in x for x in _basis_fehler(b0, dict(bd, code={"x.py": (("a", 1), (1000, 1000, 0o644)), "y.sh": (("c", 1), (0, 0, 0o644))}))), "neue .sh muss erkannt werden")
    for f in _R.fehler:
        print("  FEHLER: " + f[:1500])
    print("selftest: %d Pruefungen, %d Fehler (%.1f s)" % (_R.n, len(_R.fehler), time.time() - t0), flush=True)
    return 1 if _R.fehler else 0


def venv_umschalten():
    if os.environ.get("SF_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            os.environ["SF_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--apply", action="store_true", help="Standardlauf (gleich wie ohne Option)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--basis", default=BASIS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        return anwenden(a.basis, a.dry_run, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
