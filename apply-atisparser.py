#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-atisparser: robusterer ATIS-Parser fuer typische Whisper-Ausgaben (Frank, 05.12.2026).

Nur eddn_atis.py. QNH (Q N H / Q and H / hectopascal / altimeter, 950-1060), Sicht
(10 kilometers or more, Zahlwoerter, CAVOK/cav ok/ceiling and visibility ok), Wolken
(few/scattered/broken/overcast + Fuss, NSC/NCD, 0-30000 ft), Temp/Taupunkt (minus, dewpoint,
Taupunkt <= Temp+1). Nur sichere Werte, gleiche Kennung mergen. atiskmh-Windformat bleibt.

Beim Lauf (nur lokal, kein Rohtext): Parser auf ATIS-Transkripte der letzten 24 h in
flugfunk.db, je Datensatz nur Feld vorher/nachher plus Grobursache ohne Inhalt.
Leere atis-Felder nachziehen, vorher Backup der DB-Datei.

Neustart: prepper-sdr (ablegen importiert eddn_atis) und prepper-dashboard.
Lage, Mesh, flugfunk.py, atis_kachel.py, dashboard.py unveraendert.
Guards: Pi-Stand nach atiskmh. Optionen: --selftest --dry-run --kein-neustart --basis.
Keine Zeitsperre, keine Seriennummern, nur lokal, § 5 TTDSG (kein Rohtext in der Ausgabe).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "atisparser"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
D_SDR = "prepper-sdr"
DIENSTE = (D_SDR, D_DASH)
URL = os.environ.get("ATISPARSER_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
BOOT_MAX_S = int(os.environ.get("ATISPARSER_BOOT_MAX") or 240)
SEITE_PAUSE_S = 5
END_TIMEOUT = 30
END_VERSUCHE = 3
STATUS_API = "/api/sysboot/status"
DB_NAME = "flugfunk.db"

EA = "eddn_atis.py"
DATEIEN = (EA,)

START = {
    EA: ("5cdd02ae2e8644ca68353d1f63823ebfed5ede329f2aebafbe3579d19768bb93", 63753),
}
ENDE = {
    EA: ("a705ef28b2556f92a65457c88688e24108bbeba30b8561a08281c95c6e140edc", 85732),
}

SEITEN = ["/", "/adsb", "/funk", "/energie", "/umwelt", "/system", "/karte", "/mesh"]
APIS = ["/api/atis", "/api/flugfunk", "/api/lage_grund", "/api/zusatzinfo/status"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]

EA_B64 = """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"""


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        return datetime.now(ZoneInfo("Europe/Berlin"))
    return datetime.now()


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


class Stop(Exception):
    pass


def daten_ea():
    d = zlib.decompress(base64.b64decode("".join(EA_B64.split())))
    if stand(d) != ENDE[EA]:
        raise Stop("STOP eingebettetes %s beschaedigt" % EA)
    return d


def sichern(pfad, st):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, st)
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(p for p in os.listdir(ordner) if p.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten, modus=None, vorbild=None):
    ref = pfad if os.path.exists(pfad) else vorbild
    st = os.stat(ref) if ref and os.path.exists(ref) else None
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as handle:
        handle.write(daten)
        handle.flush()
        os.fsync(handle.fileno())
    if st is not None:
        shutil.copymode(ref, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    elif modus is not None:
        os.chmod(tmp, modus)
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chown(pfad, st.st_uid, st.st_gid)
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError as exc:
            print("Hinweis: Besitzer/Modus %s nicht gesetzt (%s)" % (pfad, exc))


def _show(dienst, props, timeout=8):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)],
                           capture_output=True, text=True, timeout=timeout)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def _unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def _restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"]:
        if before.get("ts") and after.get("ts") and before["ts"] == after["ts"]:
            return False
    if after.get("active") in ("active", "activating", "reloading"):
        return True
    return not after.get("active") and not before.get("active")


NEUSTART = None


def restart_dienst(dienst):
    before = _unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            rc = 127
        if _restart_ok(rc, before, _unit_snap(dienst)):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def echte_seriennummern(root):
    sns = set()

    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                ks = str(k)
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn", ks) and isinstance(v, (str, int)):
                    sns.add(str(v).strip())
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                walk(json.load(handle))
        except (OSError, ValueError):
            pass
    return {s for s in sns if len(s) >= 4}


def maske(text, sns):
    t = str(text)
    for s in sorted(sns, key=len, reverse=True):
        if s:
            t = t.replace(s, "<SN>")
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", t)


HOLE = None


def _get(pfad, timeout=8):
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


def messen(pfade, timeout=15):
    return dict((p, _get(p, timeout=timeout)[0]) for p in pfade)


def status_api(timeout=8):
    code, body = _get(STATUS_API, timeout=timeout)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    erg = dict((p, []) for p in pfade)
    t0 = time.time()
    last = dict((p, -1e9) for p in pfade)
    last_st = -1e9
    x5 = []
    ende_t = None
    while time.time() - t0 < dauer:
        now = time.time()
        if now - last_st >= 2.0:
            _code, d = status_api(timeout=8)
            last_st = now
            if isinstance(d, dict) and d.get("loading") is False:
                ende_t = now - t0
                break
        due = [p for p in pfade if now - last[p] >= SEITE_PAUSE_S]
        if not due:
            time.sleep(0.25)
            continue
        p = due[0]
        ts = time.time()
        code, _body = _get(p, timeout=10)
        erg[p].append((round(ts - t0, 1), code))
        last[p] = ts
        if code.startswith("5"):
            x5.append((p, round(ts - t0, 1), code))
    return erg, ende_t, x5


def _json(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def endpruefung(pfade, vorher_s):
    fehler, info = [], []
    for p in pfade:
        codes, ok, saw5 = [], False, False
        for _i in range(END_VERSUCHE):
            code, body = _get(p, timeout=END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                if p == "/adsb":
                    t = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
                    if t.count('id="atisBox"') != 1:
                        fehler.append("/adsb: %d ATIS-Kacheln statt 1" % t.count('id="atisBox"'))
                    if "Rohtext" in t and 'id="atisBox"' in t:
                        # ACARS darf Rohtext haben; ATIS-Kachel nicht
                        i = t.find('id="atisBox"')
                        stueck = t[i:i + 4000]
                        if "Rohtext" in stueck:
                            fehler.append("/adsb #atisBox enthaelt Rohtext")
                if p == "/api/atis":
                    j = _json(body)
                    info.append("  /api/atis 200: da=%s Kopf=%r Zeile=%r" % (
                        j.get("da"), str(j.get("kopf") or "")[:90], str(j.get("zeile") or "")[:160]))
                    blob = json.dumps(j, ensure_ascii=False).lower()
                    for verboten in ("nuremberg information", "one zero two three", "hectopascal"):
                        if verboten in blob:
                            fehler.append("/api/atis scheint Rohtext zu enthalten")
                            break
                break
            time.sleep(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Boot 5xx (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) == "200" and not ok:
            fehler.append("%s nach Boot dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
    return fehler, info


def journal(dienst, seit):
    try:
        r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "--no-pager", "-o", "cat", "-n", "20000"],
                           capture_output=True, text=True, timeout=40)
        return (r.stdout or "").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None


JOURNAL = None


def journal_pruefen(zeilen, dienst, sns):
    if zeilen is None:
        return ["Journal %s nicht lesbar" % dienst], []
    fehler, info = [], []
    if any("Traceback" in z for z in zeilen):
        # Inhalt nicht ausgeben (kann Transkript enthalten)
        fehler.append("Journal %s seit Neustart: Traceback vorhanden (Details nicht ausgegeben)" % dienst)
    if not fehler:
        info.append("  Journal %s seit Neustart (%d Zeilen): kein Traceback" % (dienst, len(zeilen)))
    return fehler, info


def basis_pruefen(root):
    raw = {}
    for n in DATEIEN:
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        with open(p, "rb") as fh:
            raw[n] = fh.read()
        st = stand(raw[n])
        if st != START[n] and st != ENDE[n]:
            raise Stop("STOP %s: Ist-Hash %s/%d ist weder der erwartete Pi-Stand (%s.../%d) noch der Endstand (%s.../%d). "
                       "Nichts veraendert." % (n, st[0], st[1], START[n][0][:8], START[n][1], ENDE[n][0][:8], ENDE[n][1]))
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    neu = {EA: daten_ea() if stand(raw[EA]) != ENDE[EA] else raw[EA]}
    return raw, neu


def _schreibe_dateien(root, namen, raw, neu, st):
    geschrieben = []
    try:
        for n in namen:
            pfad = os.path.join(root, n)
            bak = sichern(pfad, st)
            print("Backup", bak)
            compile(neu[n].decode("utf-8"), n, "exec")
            schreibe(pfad, neu[n])
            with open(pfad, "rb") as fh:
                nach = fh.read()
            if stand(nach) != ENDE[n]:
                raise Stop("STOP: %s nach Schreiben %s/%d" % (n, stand(nach)[0][:16], len(nach)))
            print("geschrieben %s sha256 %s bytes %d" % (n, stand(nach)[0], len(nach)))
            geschrieben.append((n, raw[n], bak))
        return geschrieben
    except (Stop, OSError, SyntaxError):
        _rueckbau(root, dict((n, a) for n, a, _b in reversed(geschrieben)))
        raise


def _letztes_backup(root, name):
    prefix = name + ".bak-" + KENNUNG + "-"
    kandidaten = sorted(p for p in os.listdir(root) if p.startswith(prefix))
    if not kandidaten:
        return None
    try:
        with open(os.path.join(root, kandidaten[-1]), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _rueckbau(root, alt, db_bak=None):
    for n, daten in alt.items():
        if daten is None:
            continue
        try:
            schreibe(os.path.join(root, n), daten)
            print("Rollback: %s wiederhergestellt (%s.../%d)" % (n, stand(daten)[0][:8], len(daten)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (n, exc))
    if db_bak and os.path.isfile(db_bak):
        ziel = os.path.join(root, DB_NAME)
        try:
            tmp = ziel + ".%s-rb-tmp" % KENNUNG
            shutil.copy2(db_bak, tmp)
            os.replace(tmp, ziel)
            print("Rollback: %s wiederhergestellt aus %s" % (DB_NAME, os.path.basename(db_bak)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (DB_NAME, exc))


def _modul_von_datei(name, pfad):
    """Laedt auch *.bak-Dateien (endung nicht .py) als Quelltext."""
    name = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not os.path.isfile(pfad):
        raise Stop("Moduldatei fehlt")
    loader = importlib.machinery.SourceFileLoader(name, pfad)
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None or spec.loader is None:
        raise Stop("Modul nicht ladbar")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:
        raise Stop("Modul nicht ladbar (%s)" % type(exc).__name__)
    return mod


def _db_pruefung_und_nachzug(root, alt_py, neu_py, dry, now=None):
    """Liest flugfunk.db, gibt nur Feld-Diagnosen aus (kein Rohtext), fuellt leere Felder."""
    db = os.path.join(root, DB_NAME)
    if not os.path.isfile(db):
        print("Hinweis: %s nicht gefunden, keine 24h-Pruefung" % DB_NAME)
        return None, 0
    bak = None
    st = stempel()
    if not dry:
        bak = sichern(db, st)
        print("Backup", bak)
    try:
        alt_mod = _modul_von_datei("eddn_atis_alt_%s" % st, alt_py)
        neu_mod = _modul_von_datei("eddn_atis_neu_%s" % st, neu_py)
    except Exception as exc:
        print("STOP Parser-Module nicht ladbar (%s)" % (getattr(exc, "args", [type(exc).__name__]) or [type(exc).__name__])[0])
        return bak, 0
    con = None
    try:
        con = sqlite3.connect(db)
        zeilen = neu_mod.pruefung_24h(con, parse_alt=alt_mod.parse_atis, now=now, seit_s=24 * 3600)
        print("ATIS-Prüfung letzte 24 h (nur Felder, kein Rohtext):")
        if not zeilen:
            print("  keine Datensätze")
        for z in zeilen:
            # Sicherheitsnetz: offensichtlich transkriptartige Reste nicht ausgeben
            zl = str(z)
            if re.search(r"\b(?:nuremberg|information [a-z]{3,}|hectopascal|one zero two)\b", zl, re.I):
                print("  (eine Diagnosezeile unterdrückt, kein Rohtext)")
                continue
            print("  " + zl)
        n = 0
        if dry:
            print("dry-run: atis-Felder nicht nachgezogen")
        else:
            n, berichte = neu_mod.nachziehen_db(con, now=now, seit_s=24 * 3600, nur_leer=True)
            con.commit()
            print("atis-Nachzug: %d Zeile(n) mit bisher leeren Feldern ergänzt" % n)
            for z in berichte:
                zl = str(z)
                if re.search(r"\b(?:nuremberg|information [a-z]{3,}|hectopascal|one zero two)\b", zl, re.I):
                    print("  (eine Nachzugzeile unterdrückt, kein Rohtext)")
                    continue
                print("  " + zl)
        return bak, n
    except Exception as exc:
        print("STOP DB-Pruefung: %s" % type(exc).__name__)
        if not dry and bak:
            try:
                if con:
                    con.rollback()
            except sqlite3.Error:
                pass
        return bak, 0
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


def anwenden(root, dry, kein, live=True, boot_max=None):
    t_start = time.time()
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    raw, neu = berechne(root)
    offen = [n for n in DATEIEN if raw[n] != neu[n]]
    for n in DATEIEN:
        print("%s %s -> %s sha256 %s bytes %d -> %d" % (
            n, stand(raw[n])[0][:16], stand(neu[n])[0][:16], stand(neu[n])[0], len(raw[n]), len(neu[n])))
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar), flugfunk.db sichern, "
              "leere atis-Felder nachziehen und %s neu starten (Lage bleibt)." % (
                  " + ".join(offen) or EA, " + ".join(DIENSTE)))
        alt_py = os.path.join(root, EA)
        tmp = None
        try:
            tmp = tempfile.NamedTemporaryFile(prefix="atisparser-new-", suffix=".py", delete=False)
            tmp.write(neu[EA])
            tmp.close()
            _db_pruefung_und_nachzug(root, alt_py, tmp.name, dry=True)
        finally:
            if tmp is not None:
                try:
                    os.remove(tmp.name)
                except OSError:
                    pass
        return 0
    if not offen:
        print("Code schon angewandt; 24h-Pruefung / Nachzug leerer Felder laeuft trotzdem (kein Dienst-Neustart, wenn nichts nachzuziehen ist).")
    st = stempel()
    sns = echte_seriennummern(root) if live else set()
    vorher_s = {}
    if live and offen and not kein:
        print("Vorher (sequentiell, Timeout 15 s je Seite):")
        alle = SEITEN + APIS + HINWEIS_APIS
        vorher_s = messen(alle)
        for p in alle:
            print("  Vorher %-24s %s%s" % (p, vorher_s[p], " (nur Hinweis)" if p in HINWEIS_APIS else ""))
        c, d = status_api()
        print("  Vorher %s -> %s loading=%s" % (STATUS_API, c, d.get("loading") if isinstance(d, dict) else None))
        for dienst in DIENSTE:
            p0 = _show(dienst, ["ActiveState", "NRestarts"])
            print("  Vorher %s %s NRestarts %s" % (dienst, p0.get("ActiveState"), p0.get("NRestarts")))
    gestartet = []
    alt = {}
    db_bak = None
    try:
        geschrieben = []
        if offen:
            geschrieben = _schreibe_dateien(root, offen, raw, neu, st)
            alt = dict((n, a) for n, a, _b in geschrieben)
        alt_py = (geschrieben[0][2] if geschrieben else os.path.join(root, EA))
        neu_py = os.path.join(root, EA)
        db_bak, n_nz = _db_pruefung_und_nachzug(root, alt_py, neu_py, dry=False)
        if kein:
            print("--kein-neustart: Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart %s && sudo systemctl restart %s (oder dieses Skript ohne Option)" % (D_SDR, D_DASH))
            return 0
        if not offen and n_nz == 0:
            print("nichts zu tun")
            return 0
        if not live:
            print("Neustart uebersprungen (Testordner)")
            return 0
        seit = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(1.1)
        for dienst in DIENSTE:
            if (NEUSTART or restart_dienst)(dienst) != 0:
                raise Stop("STOP Neustart %s" % dienst)
            gestartet.append(dienst)
        print("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        fehler = []
        erg, ende_t, x5 = boot_messung(SEITEN + APIS, boot_max)
        for p in SEITEN + APIS:
            codes = {}
            for _t, c in erg[p]:
                codes[c] = codes.get(c, 0) + 1
            print("  Boot %-24s %s" % (p, " ".join("%s:%d" % kv for kv in sorted(codes.items())) or "kein Abruf"))
        if x5:
            fehler.append("5xx in der Boot-Phase: %s @ %.1f s -> %s" % x5[0])
        if ende_t is None:
            fehler.append("%s: loading nach %d s nicht false" % (STATUS_API, boot_max))
        else:
            print("  Boot-Ende (loading=false) nach %.1f s; Endpruefung ..." % ende_t)
            fe, ei = endpruefung(SEITEN + APIS, vorher_s)
            fehler.extend(fe)
            for z in ei:
                print(z)
            for p in HINWEIS_APIS:
                print("  Hinweis %-24s %s (vorher %s, kein Kriterium)" % (p, _get(p, timeout=END_TIMEOUT)[0], vorher_s.get(p)))
            if vorher_s.get("/api/lage_grund") == "200":
                print("  Hinweis Lage /api/lage_grund jetzt %s (vorher 200; Lage unveraendert)" % _get("/api/lage_grund", 10)[0])
        for dienst in DIENSTE:
            jf, ji = journal_pruefen((JOURNAL or journal)(dienst, seit), dienst, sns)
            fehler.extend(jf)
            for z in ji:
                print(z)
            pr = _show(dienst, ["ActiveState"])
            if pr.get("ActiveState") and pr.get("ActiveState") != "active":
                fehler.append("%s am Ende %s" % (dienst, pr.get("ActiveState")))
        if fehler:
            raise Stop("STOP: " + "; ".join(fehler[:4]))
        print("ok, neu gestartet: %s; sonst nichts. Laufzeit %.0f s" % (" + ".join(DIENSTE if offen or n_nz else []), time.time() - t_start))
        return 0
    except (Stop, OSError, SyntaxError) as exc:
        print(maske(exc, sns) if isinstance(exc, Stop) else "STOP: %s" % type(exc).__name__)
        print("STOP atisparser fehlgeschlagen - Rollback")
        if alt or db_bak:
            _rueckbau(root, alt, db_bak)
        if live and gestartet:
            for dienst in gestartet:
                print("Rollback: Neustart %s mit altem Stand" % dienst)
                (NEUSTART or restart_dienst)(dienst)
        print("Laufzeit %.0f s" % (time.time() - t_start))
        return 2 if isinstance(exc, Stop) else 1


def _flask_ok():
    try:
        import flask
        return bool(flask)
    except ImportError:
        return False


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for p in (os.environ.get("ATISPARSER_PYTHON") or os.environ.get("BEFUNDE_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and os.path.abspath(p) != here and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("FEHLER: %s" % msg)


def _wirft(fn, teil):
    try:
        fn()
    except Stop as exc:
        return teil in str(exc)
    except Exception:
        return False
    return False


def _quellen(root):
    orte = [root, "/workspace/ana/atisparser/base", "/workspace/ana/atiskmh/new", "/home/fmg/prepper-dashboard"]
    gef = {}
    for n in DATEIEN:
        for o in orte:
            p = os.path.join(o, n)
            try:
                if not os.path.isfile(p):
                    continue
                with open(p, "rb") as fh:
                    b = fh.read()
                if stand(b) in (START[n], ENDE[n]):
                    gef[n] = b
                    break
            except OSError:
                continue
    return gef


def _startstand(n, gef, root):
    if n in gef and stand(gef[n]) == START[n]:
        return gef[n]
    for o in ("/workspace/ana/atisparser/base", "/workspace/ana/atiskmh/new", root):
        p = os.path.join(o, n)
        try:
            b = open(p, "rb").read()
        except OSError:
            continue
        if stand(b) == START[n]:
            return b
    return None


def _modul_tests():
    tmp = tempfile.mkdtemp(prefix="apply-atisparser-mod-")
    ok = True
    try:
        with open(os.path.join(tmp, EA), "wb") as f:
            f.write(daten_ea())
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        try:
            r = subprocess.run([sys.executable, EA], cwd=tmp, env=env, capture_output=True, text=True,
                               timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("STOP Modul-Test %s nicht ausfuehrbar (%s)" % (EA, exc))
            return False
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 0 and "eddn_atis ok" in out:
            print("Modul-Test %s: eddn_atis ok" % EA)
        else:
            print("STOP Modul-Test %s fehlgeschlagen:\n%s" % (EA, out[-1500:]))
            ok = False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("ATISPARSER_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: wechsle auf venv-Python %s" % py)
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    _R.n, _R.fehler = 0, []
    gef = _quellen(root)
    if EA not in gef:
        print("STOP selftest: keine Basisdatei gefunden: %s" % EA)
        return 1
    start_b = _startstand(EA, gef, root)
    if start_b is None:
        print("STOP selftest: Startstand %s nicht gefunden" % EA)
        return 1
    _ck(stand(start_b) == START[EA], "Startstand Hash")
    td = tempfile.mkdtemp(prefix="atisparser-hash-")
    try:
        with open(os.path.join(td, EA), "wb") as f:
            f.write(start_b)
        raw, neu = berechne(td)
        _ck(stand(raw[EA]) == START[EA], "Basis ist Startstand")
        _ck(stand(neu[EA]) == ENDE[EA], "eingebettetes %s hat Endhash" % EA)
        with open(os.path.join(td, EA), "wb") as f:
            f.write(neu[EA])
        raw2, neu2 = berechne(td)
        _ck(raw2[EA] == neu2[EA], "Endstand bleibt unveraendert")
    finally:
        shutil.rmtree(td, ignore_errors=True)

    ea = daten_ea().decode("utf-8")
    _ck("def _sprech_norm(" in ea and "def pruefung_24h(" in ea and "def nachziehen_db(" in ea, "Parser-Erweiterungen vorhanden")
    _ck("950" in ea and "1060" in ea and "30000" in ea, "Plausibilitaetsgrenzen")
    _ck("lage_pages" not in ea, "kein Lage in eddn_atis")

    if not _modul_tests():
        _ck(False, "Modul-Tests")

    tmpm = tempfile.mkdtemp(prefix="atisparser-imp-")
    try:
        with open(os.path.join(tmpm, EA), "wb") as f:
            f.write(daten_ea())
        sys.path.insert(0, tmpm)
        sys.modules.pop("eddn_atis", None)
        import eddn_atis as _e
        r = _e.parse_atis(
            "information delta q and h one zero two three visibility 10 kilometers or more "
            "scattered one thousand five hundred feet temperature 2 dew point minus 1 runway 10"
        )
        _ck(r and r.get("qnh_hpa") == 1023, "Q and H + Zahlwoerter")
        _ck(r and r.get("sicht") == "über 10 km", "10 km or more")
        _ck(r and r.get("wolken_ft") == 1500, "one thousand five hundred feet")
        _ck(r and r.get("temp_c") == 2 and r.get("taupunkt_c") == -1, "dew point minus 1")
        r2 = _e.parse_atis("information delta cav ok q n h 1013 runway 10")
        _ck(r2 and r2.get("cavok") and r2.get("qnh_hpa") == 1013, "cav ok / Q N H")
        r3 = _e.parse_atis("information delta qnh 1060 runway 10")
        r4 = _e.parse_atis("information delta qnh 1061 runway 10")
        _ck(r3 and r3.get("qnh_hpa") == 1060 and r4 and not r4.get("qnh_hpa"), "QNH 950-1060")
        txt = "information delta q and h one zero two three runway 10"
        info = _e.vergleich_felder({"kennung": "D", "qnh": ""}, _e.parse_atis(txt), txt)
        blob = " ".join(info["aenderungen"] + info["fehlend"])
        _ck("QNH vorher leer -> jetzt 1023" in blob, "Diagnose QNH")
        _ck("one zero two three" not in blob.lower() and "information delta" not in blob.lower(), "Diagnose ohne Rohtext")
        sys.path.pop(0)
        sys.modules.pop("eddn_atis", None)
    finally:
        shutil.rmtree(tmpm, ignore_errors=True)

    bad = tempfile.mkdtemp(prefix="atisparser-bad-")
    try:
        with open(os.path.join(bad, EA), "wb") as f:
            f.write(b"# nicht der Stand\n")
        _ck(_wirft(lambda: basis_pruefen(bad), "Ist-Hash"), "falscher Hash -> Stopp")
    finally:
        shutil.rmtree(bad, ignore_errors=True)

    box = tempfile.mkdtemp(prefix="apply-atisparser-box-")
    try:
        with open(os.path.join(box, EA), "wb") as f:
            f.write(start_b)
        # Mini-DB
        con = sqlite3.connect(os.path.join(box, DB_NAME))
        con.execute("CREATE TABLE spruch (id INTEGER PRIMARY KEY, t INT, freq_hz INT, text TEXT, audio TEXT)")
        con.execute(
            "CREATE TABLE atis (id INTEGER PRIMARY KEY, t INT, kennung TEXT, text TEXT, wind TEXT, sicht TEXT, "
            "wolken TEXT, temp TEXT, qnh TEXT, piste TEXT, metar TEXT, taf TEXT, widerspruch INT)"
        )
        now = 2000000000
        txt = (
            "Nuremberg information delta runway in use 10 wind 130 degrees 4 knots "
            "temperature 2 dew point minus 1 q and h one zero two three "
            "visibility 10 kilometers or more scattered one thousand five hundred feet"
        )
        ATIS_HZ = 123080000
        con.execute("INSERT INTO spruch(t, freq_hz, text) VALUES (?,?,?)", (now - 60, ATIS_HZ, txt))
        con.execute(
            "INSERT INTO atis(t, kennung, text, wind, sicht, wolken, temp, qnh, piste, metar, taf, widerspruch) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (now - 60, "D", txt, "130° SO 4 kt (7 km/h)", "", "", "2 °C", "", "10", "", "", 0),
        )
        con.commit()
        con.close()
        with open(os.path.join(box, DB_NAME), "rb") as f:
            db0 = f.read()
        vorher = stand(open(os.path.join(box, EA), "rb").read())
        r = anwenden(box, dry=True, kein=False, live=False)
        _ck(r == 0 and stand(open(os.path.join(box, EA), "rb").read()) == vorher, "dry-run aendert nichts am Code")
        # DB unveraendert nach dry-run
        con = sqlite3.connect(os.path.join(box, DB_NAME))
        q = con.execute("SELECT qnh, sicht FROM atis").fetchone()
        _ck(q == ("", ""), "dry-run aendert die DB nicht: %s" % (q,))
        con.close()
        r = anwenden(box, dry=False, kein=True, live=False)
        _ck(r == 0, "--kein-neustart laeuft")
        _ck(stand(open(os.path.join(box, EA), "rb").read()) == ENDE[EA], "Endstand Datei")
        con = sqlite3.connect(os.path.join(box, DB_NAME))
        q = con.execute("SELECT qnh, sicht, wolken, temp, wind FROM atis").fetchone()
        con.close()
        _ck(q and q[0] == "1023" and "10" in (q[1] or "") and "1500" in (q[2] or "") and q[3] == "2 °C" and "130°" in q[4],
            "Nachzug fuellt nur Leerfelder: %s" % (q,))
        _ck(any(p.startswith(DB_NAME + ".bak-" + KENNUNG + "-") for p in os.listdir(box)), "DB-Backup")
        r2 = anwenden(box, dry=False, kein=True, live=False)
        _ck(r2 == 0, "zweiter Lauf ist idempotent")
        con = sqlite3.connect(os.path.join(box, DB_NAME))
        q2 = con.execute("SELECT qnh FROM atis").fetchone()
        con.close()
        _ck(q2 and q2[0] == "1023", "zweiter Lauf laesst QNH 1023: %s" % (q2,))
        schreibe(os.path.join(box, EA), start_b)
        with open(os.path.join(box, DB_NAME), "wb") as f:
            f.write(db0)
        _ck(stand(open(os.path.join(box, EA), "rb").read()) == vorher, "Rollback Datei")
        con = sqlite3.connect(os.path.join(box, DB_NAME))
        q = con.execute("SELECT qnh, sicht FROM atis").fetchone()
        con.close()
        _ck(q == ("", ""), "Rollback DB: %s" % (q,))
    finally:
        shutil.rmtree(box, ignore_errors=True)

    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
    if _R.fehler:
        for f in _R.fehler:
            print("  - " + f)
        return 1
    print("selftest: ok")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
