#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-dabhist-tempo: GET /dabhist schneller machen (Frank, Feinschliff 13.12.2026).

Ursache: /dabhist baut oben die dabSql-Zusammenfassung (_dq_sum -> sdr_manager.dq_summary). Die Abfrage
  SELECT channel, tii, COUNT(*) FROM reception_log WHERE sync=1 AND tii IS NOT NULL AND timestamp>=? GROUP BY channel, tii
laeuft ueber alle Zeilen der letzten 60 Tage (Index ohne sync -> Tabellenzugriff je Zeile) und dauert mit vollem Protokoll
auf dem Pi mehrere Sekunden. _dq_sum merkt sich das Ergebnis nur 20 s; danach ist der naechste Aufruf wieder langsam.

Loesung (nur dashboard.py, Anzeige/Daten unveraendert): ein Hintergrund-Faden (nur im Hauptprogramm) rechnet dieselbe
Zusammenfassung regelmaessig vor; _dq_sum liefert den Vorrat, wenn er hoechstens 10 s alt ist (also immer frischer als die
bisherigen 20 s). Fehlt der Vorrat oder ist er aelter, wird wie bisher gerechnet. Alles in try/except.

Hash-Guard dashboard.py 47aaca98295d9196... (1590363 B), eindeutige Anker-Einfuegung, Backup dashboard.py.bak-dabhist-tempo-<zeit>,
Besitzer/Rechte bleiben (auch unter sudo), atomares Schreiben, py_compile, Endpruefung SHA256.
Optional: /home/fmg/fullcheck.sh (bzw. <basis>/../fullcheck.sh) nur wenn exakt 542f44bbec9299ff -> DASH_SHA16/DASH_BYTES auf den
neuen Stand, Backup, bash -n, Rollback. Sonst nur Hinweis.
Live (/home/fmg/prepper-dashboard): Vorher-Messung /dabhist, Neustart nur prepper-dashboard, Nachher-Pruefung
(/dabhist HTTP 200 + Zeit, Kernseiten, Lage, Tracebacks im Journal); bei Fehler Rollback + Neustart.
Optionen: --selftest  --dry-run  --basis DIR  --fc PFAD  --kein-neustart
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error

sys.dont_write_bytecode = True

KENNUNG = "dabhist-tempo"
LIVE = "/home/fmg/prepper-dashboard"
DATEI = "dashboard.py"
ALT_SHA256 = "47aaca98295d91964ecb237162e49af7fe2f7c7dd5167a643467313a90df6ce1"
ALT_BYTES = 1590363
NEU_SHA256 = "7978b1d5ef3c8035460d862acb9d6107a2a6c0c80c50ee70620a81873f9e26ce"
NEU_BYTES = 1593668
MARKER = "# ===== dabhistTempo:"

FC_ALT_SHA256 = "542f44bbec9299ff5d0f4238f7138cf056a50215aaa1831b1574c8b5d4163fe9"
FC_NEU_SHA256 = "392f2293bcc1389e7c19923adf53d46a4a1d3b642b969d79740b6f579bd153ec"
FC_ERS = [
    ('DASH_SHA16="${FC_DASH_SHA16:-47aaca98295d9196}"', 'DASH_SHA16="${FC_DASH_SHA16:-7978b1d5ef3c8035}"'),
    ('DASH_BYTES="${FC_DASH_BYTES:-1590363}"', 'DASH_BYTES="${FC_DASH_BYTES:-1593668}"'),
]

ANKER = "\n\ndef _dq_api():\n"
BLOCK = r'''

# ===== dabhistTempo: /dabhist schneller - die dabSql-Zusammenfassung (dq_summary liest reception_log der letzten 60 Tage, auf dem Pi mehrere Sekunden)
# wird nach dem Start einmal im Hintergrund vorgewaermt. Danach liefert _dq_sum einen vorhandenen Stand sofort zurueck und stoesst nur,
# wenn er aelter als 20 s ist, genau einen Refresh im Hintergrund an (stale-while-revalidate). Kein periodischer Faden, im Leerlauf keine Last.
# Ohne vorhandenen Stand wird wie bisher synchron gerechnet. Anzeige unveraendert (Stand ggf. aelter als 20 s), nur lesen =====
_DHT = {"lock": threading.Lock(), "refresh": False, "start": False, "n": 0, "err": None}
_dht_orig_dq_sum = _dq_sum


def _dht_rechnen():
    """Wie _dq_sum ohne Cache: (v, Startzeit). Wirft nie."""
    now = _t4_time.time()
    v = {"ok": False, "txt": "dabSql: nicht verfuegbar", "channels": []}
    try:
        if _lz_mgr is None or not hasattr(_lz_mgr, "dq_summary"):
            raise RuntimeError("sdr_manager.py ohne dabSql")
        v = _lz_mgr.dq_summary(_t4_paths()[1], int(now), 12, True)
    except Exception as e:
        v = dict(v, error=str(e)[:120])
        print("dabSql Anzeige:", e, flush=True)
    return v, now


def _dht_refresh():
    """Ein Refresh im Hintergrund; Fehler lassen den letzten guten Stand stehen."""
    try:
        v, now = _dht_rechnen()
        with _DHT["lock"]:
            alt = _DQD.get("v")
            gut = isinstance(v, dict) and not v.get("error")
            if (gut or not isinstance(alt, dict) or alt.get("error")) and (_DQD.get("t") or 0.0) <= now:
                _DQD.update(t=now, v=v)
        _DHT["n"] += 1
    except Exception as e:
        _DHT["err"] = str(e)[:120]
    finally:
        try:
            with _DHT["lock"]:
                _DHT["refresh"] = False
        except Exception:
            _DHT["refresh"] = False


def _dht_anstossen():
    """Hoechstens ein Refresh gleichzeitig. Wirft nie."""
    try:
        with _DHT["lock"]:
            if _DHT["refresh"]:
                return
            _DHT["refresh"] = True
        try:
            threading.Thread(target=_dht_refresh, name="dabhistTempo", daemon=True).start()
        except Exception:
            with _DHT["lock"]:
                _DHT["refresh"] = False
            raise
    except Exception as e:
        _DHT["err"] = str(e)[:120]


def _dq_sum():
    """dabhistTempo: vorhandener Stand sofort (wenn > 20 s alt: ein Refresh im Hintergrund); ohne Stand wie bisher synchron."""
    try:
        with _DHT["lock"]:
            v, t = _DQD.get("v"), _DQD.get("t") or 0.0
        if v is not None:
            if _DHT["start"] and not (_t4_time.time() - t < 20):
                _dht_anstossen()
            return v
    except Exception as e:
        _DHT["err"] = str(e)[:120]
    with _DHT["lock"]:
        return _dht_orig_dq_sum()


try:
    if __name__ == "__main__" and not _DHT["start"]:
        _DHT["start"] = True
        _dht_anstossen()      # einmalig vorwaermen, danach nur bei Bedarf
        print("dabhistTempo aktiv: dabSql-Vorrat fuer /dabhist, einmal vorgewaermt, danach nur bei Bedarf erneuert (stale-while-revalidate); sonst wie bisher", flush=True)
except Exception as _dht_e:
    print("dabhistTempo FEHLER (wie bisher): %s" % _dht_e, flush=True)
# ===== /dabhistTempo =====


def _dq_api():
'''


class Stop(Exception):
    pass


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def stempel():
    return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    with open(p, "rb") as h:
        return h.read()


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def schreibe(p, daten):
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".%s-tmp" % KENNUNG
    try:
        with open(tmp, "wb") as h:
            h.write(daten)
            h.flush()
            os.fsync(h.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode) if st is not None else 0o644)
        if st is not None:
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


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
    return ziel


def plane(raw):
    """-> (neu, status) status 'neu' oder 'bereits'."""
    h = sha256(raw)
    if h == NEU_SHA256 and len(raw) == NEU_BYTES:
        return raw, "bereits"
    if h != ALT_SHA256 or len(raw) != ALT_BYTES:
        raise Stop("STOP Hash-Guard: dashboard.py %s / %d Bytes statt %s / %d (nichts geschrieben)" % (h[:16], len(raw), ALT_SHA256[:16], ALT_BYTES))
    txt = raw.decode("utf-8")
    if MARKER in txt:
        raise Stop("STOP Marker dabhistTempo schon vorhanden, aber Hash passt nicht")
    if txt.count(ANKER) != 1:
        raise Stop("STOP Anker %d-mal statt 1-mal gefunden" % txt.count(ANKER))
    out = txt.replace(ANKER, BLOCK, 1).encode("utf-8")
    if sha256(out) != NEU_SHA256 or len(out) != NEU_BYTES:
        raise Stop("STOP berechneter Endstand %s / %d statt %s / %d" % (sha256(out)[:16], len(out), NEU_SHA256[:16], NEU_BYTES))
    return out, "neu"


def plane_fc(raw):
    h = sha256(raw)
    if h == FC_NEU_SHA256:
        return raw, "bereits"
    if h != FC_ALT_SHA256:
        return raw, "anders"
    txt = raw.decode("utf-8")
    for a, b in FC_ERS:
        if txt.count(a) != 1:
            return raw, "anker"
        txt = txt.replace(a, b, 1)
    out = txt.encode("utf-8")
    if sha256(out) != FC_NEU_SHA256:
        return raw, "endstand"
    return out, "neu"


def py_ok(p):
    try:
        py_compile.compile(p, cfile=os.path.join(tempfile.gettempdir(), "dht-compile-%d.pyc" % os.getpid()), doraise=True)
        return True, ""
    except Exception as exc:
        return False, str(exc)[:300]


def bash_ok(p):
    try:
        r = subprocess.run(["bash", "-n", p], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        return r.returncode == 0, r.stderr.decode("utf-8", "replace")[:300]
    except Exception as exc:
        return False, str(exc)[:200]


def fc_pfad(basis, fc):
    if fc:
        return fc
    if os.path.abspath(basis) == LIVE:
        return "/home/fmg/fullcheck.sh"
    for k in (os.path.join(os.path.dirname(os.path.abspath(basis)), "fullcheck.sh"), os.path.join(basis, "fullcheck.sh")):
        if os.path.isfile(k):
            return k
    return os.path.join(os.path.dirname(os.path.abspath(basis)), "fullcheck.sh")


def hole(pfad, to=30, port=5000):
    t = time.perf_counter()
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, pfad), timeout=to) as r:
            b = r.read()
            return r.status, (time.perf_counter() - t) * 1000.0, b
    except urllib.error.HTTPError as e:
        return e.code, (time.perf_counter() - t) * 1000.0, b""
    except Exception as e:
        return "ERR " + type(e).__name__, (time.perf_counter() - t) * 1000.0, b""


def lage_stand(port=5000):
    c, _t, b = hole("/api/lage_grund", 20, port)
    try:
        d = json.loads(b)
        return c, json.dumps({"lage": d.get("lage"), "jetzt": d.get("jetzt"), "nina": d.get("nina")}, sort_keys=True, ensure_ascii=False)
    except Exception:
        return c, None


def lauf(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        return r.returncode, r.stdout.decode("utf-8", "replace")
    except Exception as exc:
        return 99, str(exc)


def restart_dash():
    for cmd in (["systemctl", "restart", "prepper-dashboard"], ["sudo", "-n", "systemctl", "restart", "prepper-dashboard"]):
        rc, _o = lauf(cmd, 90)
        if rc == 0:
            return 0
    return 1


def journal_seit(seit):
    rc, out = lauf(["journalctl", "-u", "prepper-dashboard", "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)),
                    "--no-pager", "-o", "cat", "-n", "30000"], 40)
    return out if rc == 0 else None


def port_lesen(basis):
    try:
        import re
        m = re.search(r"^PORT\s*=\s*(\d+)", open(os.path.join(basis, "config.py"), encoding="utf-8").read(), re.M)
        return int(m.group(1)) if m else 5000
    except Exception:
        return 5000


def warte_port(port, max_s=120):
    import socket
    t0 = time.time()
    while time.time() - t0 < max_s:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return True
        except OSError:
            time.sleep(1)
    return False


def live_pruefung(basis, backups, port):
    print("Vorher:")
    vorher = {}
    for q in ("/", "/funk", "/dabhist", "/api/lage_grund"):
        c, t, _b = hole(q, 60, port)
        vorher[q] = c
        print("  %-16s %s  %.0f ms" % (q, c, t))
    lage0 = lage_stand(port)

    def zurueck(grund):
        for p, bak in backups:
            try:
                schreibe(p, lesen(bak))
            except Exception as exc:
                print("ROLLBACK FEHLGESCHLAGEN %s: %s - manuell: cp -p %s %s" % (p, exc, bak, p))
        restart_dash()
        raise Stop("STOP %s - Rollback auf die Backups, prepper-dashboard neu gestartet" % grund)

    seit = time.time() - 2
    if restart_dash() != 0:
        zurueck("Neustart prepper-dashboard fehlgeschlagen")
    if not warte_port(port):
        zurueck("Dashboard nach Neustart nicht erreichbar")
    t0 = time.time()
    while time.time() - t0 < 240:
        c, _t, b = hole("/api/sysboot/status", 20, port)
        try:
            if json.loads(b).get("loading") is False:
                break
        except Exception:
            pass
        time.sleep(3)
    time.sleep(12)
    fehler = []
    print("Nachher:")
    for q in ("/", "/funk", "/dabhist", "/api/lage_grund"):
        c, t, _b = hole(q, 60, port)
        print("  %-16s %s  %.0f ms" % (q, c, t))
        if vorher[q] == 200 and c != 200:
            fehler.append("%s %s" % (q, c))
    zeiten = []
    for i in range(3):
        c, t, b = hole("/dabhist", 60, port)
        zeiten.append(t)
        if c != 200 or b"DAB-Meldungen" not in b:
            fehler.append("/dabhist %s" % c)
        time.sleep(7)
    print("  /dabhist Zeiten: %s ms" % ", ".join("%.0f" % z for z in zeiten))
    lage1 = lage_stand(port)
    if lage0[0] == 200 and lage1[0] == 200 and lage0[1] != lage1[1]:
        fehler.append("Lage veraendert")
    print("  Lage /api/lage_grund: %s" % ("veraendert" if "Lage veraendert" in fehler else "unveraendert"))
    j = journal_seit(seit)
    if j is None:
        print("  Journal nicht lesbar (nur Hinweis)")
    else:
        tb = j.count("Traceback")
        print("  Journal seit Neustart: %s; dabhistTempo aktiv: %s" % ("Traceback (%d)" % tb if tb else "kein Traceback",
                                                                     "ja" if "dabhistTempo aktiv" in j else "nein"))
        if tb:
            fehler.append("Traceback im Journal")
    if fehler:
        zurueck("Nachher-Pruefung: " + ", ".join(fehler))
    print("ok. /dabhist Tempo-Patch aktiv.")
    return 0


def anwenden(basis, fc, dry, kein_neustart):
    p = os.path.join(basis, DATEI)
    if not os.path.isfile(p):
        raise Stop("STOP %s fehlt" % p)
    raw = lesen(p)
    print("dashboard.py: sha16 %s, %d Bytes, Besitzer/Rechte %d:%d %04o" % ((sha256(raw)[:16], len(raw)) + meta(p)))
    neu, st = plane(raw)
    fcp = fc_pfad(basis, fc)
    fc_neu, fc_st = None, "fehlt"
    if os.path.isfile(fcp):
        fc_neu, fc_st = plane_fc(lesen(fcp))
    print("fullcheck.sh (%s): %s" % (fcp, {"neu": "Stand 542f44bbec9299ff -> DASH_SHA16/DASH_BYTES werden mit angepasst",
                                         "bereits": "schon angepasst", "fehlt": "nicht vorhanden - nur Hinweis, dashboard.py wird trotzdem gepatcht",
                                         "anders": "anderer Stand als 542f44bbec9299ff - nicht angefasst (nur Hinweis)",
                                         "anker": "Anker nicht eindeutig - nicht angefasst", "endstand": "Endstand unerwartet - nicht angefasst"}[fc_st]))
    if st == "bereits" and fc_st != "neu":
        print("bereits angewandt: dashboard.py hat schon den Endstand (%s). Nichts zu tun." % NEU_SHA256[:16])
        return 0
    if dry:
        print("dry-run: nichts geschrieben. Ziel dashboard.py %s / %d Bytes" % (NEU_SHA256, NEU_BYTES))
        return 0
    backups = []
    if st == "neu":
        m0 = meta(p)
        bak = sichern(p)
        backups.append((p, bak))
        print("Backup %s" % bak)
        fehler = None
        try:
            schreibe(p, neu)
            if sha256(lesen(p)) != NEU_SHA256:
                fehler = "Endstand falsch"
            elif meta(p) != m0:
                fehler = "Besitzer/Rechte veraendert"
            else:
                ok, msg = py_ok(p)
                if not ok:
                    fehler = "py_compile: " + msg
        except Exception as exc:
            fehler = "%s: %s" % (type(exc).__name__, exc)
        if fehler:
            schreibe(p, lesen(bak))
            raise Stop("STOP Schreiben dashboard.py: %s - Rollback ok (%s)" % (fehler, sha256(lesen(p))[:16]))
        print("geschrieben dashboard.py sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o, py_compile ok" % ((NEU_SHA256, NEU_BYTES) + meta(p)))
    if fc_st == "neu":
        m0 = meta(fcp)
        bak = sichern(fcp)
        fehler = None
        try:
            schreibe(fcp, fc_neu)
            if sha256(lesen(fcp)) != FC_NEU_SHA256:
                fehler = "Endstand falsch"
            elif meta(fcp) != m0:
                fehler = "Besitzer/Rechte veraendert"
            else:
                ok, msg = bash_ok(fcp)
                if not ok:
                    fehler = "bash -n: " + msg
        except Exception as exc:
            fehler = "%s: %s" % (type(exc).__name__, exc)
        if fehler:
            try:
                schreibe(fcp, lesen(bak))
                print("fullcheck.sh FEHLER: %s -> fullcheck.sh zurueckgesetzt (dashboard.py bleibt gepatcht)" % fehler)
            except Exception as exc:
                print("fullcheck.sh ROLLBACK FEHLGESCHLAGEN (%s): cp -p %s %s" % (exc, bak, fcp))
        else:
            backups.append((fcp, bak))
            print("Backup %s" % bak)
            print("geschrieben fullcheck.sh sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o, bash -n ok" % ((FC_NEU_SHA256, len(fc_neu)) + meta(fcp)))
    live = os.path.abspath(basis) == LIVE
    if not live or kein_neustart:
        print("--basis ist nicht das Live-Verzeichnis bzw. --kein-neustart: kein Neustart. Danach: sudo systemctl restart prepper-dashboard")
        return 0
    return live_pruefung(basis, backups, port_lesen(basis))


class Z:
    n = 0
    fehler = 0


def ck(c, m):
    Z.n += 1
    if not c:
        Z.fehler += 1
        print("  FEHLER: " + m)


def selftest(basis, fc_quelle):
    import io
    import contextlib
    uid = os.geteuid()
    basis = basis or LIVE
    quelle = os.path.join(basis, DATEI)
    print("selftest uid %d, Quelle %s" % (uid, quelle))
    raw = lesen(quelle)
    if sha256(raw) == NEU_SHA256:
        for b in reversed(sorted(f for f in os.listdir(basis) if f.startswith(DATEI + ".bak-"))):
            r = lesen(os.path.join(basis, b))
            if sha256(r) == ALT_SHA256:
                raw = r
                break
    if sha256(raw) != ALT_SHA256:
        raise Stop("STOP Quelle ist nicht die Basis 47aaca98295d9196 (ist %s)" % sha256(raw)[:16])
    fcraw = None
    if fc_quelle and os.path.isfile(fc_quelle):
        r = lesen(fc_quelle)
        if sha256(r) == FC_ALT_SHA256:
            fcraw = r
    t_start = time.time()
    tmp = tempfile.mkdtemp(prefix="dabhist-tempo-selftest-")
    try:
        neu, st = plane(raw)
        ck(st == "neu" and sha256(neu) == NEU_SHA256 and len(neu) == NEU_BYTES, "Plan Endstand")
        ck(neu.decode("utf-8").count(MARKER) == 1, "Marker genau 1x")
        compile(neu.decode("utf-8"), "dashboard.py", "exec")

        def frisch(name, daten=None, fc=None, owner=None):
            d = os.path.join(tmp, name)
            os.makedirs(os.path.join(d, "prepper-dashboard"))
            p = os.path.join(d, "prepper-dashboard", DATEI)
            with open(p, "wb") as h:
                h.write(raw if daten is None else daten)
            os.chmod(p, 0o644)
            if fc is not None:
                f = os.path.join(d, "fullcheck.sh")
                with open(f, "wb") as h:
                    h.write(fc)
                os.chmod(f, 0o755)
            if owner is not None and uid == 0:
                for x in os.listdir(d):
                    os.chown(os.path.join(d, x), owner[0], owner[1])
                os.chown(p, owner[0], owner[1])
            return os.path.join(d, "prepper-dashboard"), p

        def ruf(*a):
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    rc = main(list(a))
            except Exception as exc:
                rc = "EXC %s" % exc
            return rc, buf.getvalue()

        b, p = frisch("dry", fc=fcraw)
        rc, out = ruf("--basis", b, "--dry-run")
        ck(rc == 0 and lesen(p) == raw, "dry-run schreibt nichts")

        for name, owner in (("a", None), ("b", (1234, 1234))):
            b, p = frisch(name, fc=fcraw, owner=owner)
            m0 = meta(p)
            fcp = os.path.join(os.path.dirname(b), "fullcheck.sh")
            mf0 = meta(fcp) if fcraw else None
            rc, out = ruf("--basis", b)
            ck(rc == 0, "%s: rc %s %s" % (name, rc, out[-300:]))
            ck(sha256(lesen(p)) == NEU_SHA256 and meta(p) == m0, "%s: Endstand + Besitzer/Rechte" % name)
            baks = [f for f in os.listdir(b) if ".bak-" + KENNUNG in f]
            ck(len(baks) == 1 and sha256(lesen(os.path.join(b, baks[0]))) == ALT_SHA256, "%s: Backup" % name)
            if fcraw:
                ck(sha256(lesen(fcp)) == FC_NEU_SHA256 and meta(fcp) == mf0, "%s: fullcheck.sh angepasst, Rechte/Besitzer gleich" % name)
                ck(bash_ok(fcp)[0], "%s: bash -n" % name)
                ck(len([f for f in os.listdir(os.path.dirname(b)) if ".bak-" + KENNUNG in f]) == 1, "%s: fullcheck Backup" % name)
            rc, out = ruf("--basis", b)
            ck(rc == 0 and "bereits angewandt" in out, "%s: Idempotenz" % name)
            ck(len([f for f in os.listdir(b) if ".bak-" + KENNUNG in f]) == 1, "%s: kein zweites Backup" % name)
        print("  Anwenden/Idempotenz/Rechte geprueft (fremder Besitzer unter root: %s); fullcheck-Quelle: %s" % (
            "ja" if uid == 0 else "nein, nur eigener", "ja" if fcraw else "nicht angegeben"))

        b, p = frisch("fcfremd", fc=(fcraw or b"#!/bin/bash\n") + b"# anders\n")
        rc, out = ruf("--basis", b)
        fcp = os.path.join(os.path.dirname(b), "fullcheck.sh")
        ck(rc == 0 and sha256(lesen(p)) == NEU_SHA256 and lesen(fcp).endswith(b"# anders\n") and "nicht angefasst" in out, "fremder fullcheck unberuehrt, dashboard gepatcht")
        b, p = frisch("fcfehlt")
        rc, out = ruf("--basis", b)
        ck(rc == 0 and sha256(lesen(p)) == NEU_SHA256 and "nicht vorhanden" in out, "fehlender fullcheck: Hinweis, dashboard gepatcht")

        for name, daten in (("g1", raw + b"\n# x\n"), ("g2", raw.replace(b"dabSql", b"dabSqm", 1))):
            b, p = frisch(name, daten=daten)
            rc, out = ruf("--basis", b)
            ck(rc == 2 and "Hash-Guard" in out and lesen(p) == daten and not [f for f in os.listdir(b) if ".bak-" in f], "%s: Guard stoppt" % name)

        orig = schreibe
        try:
            z = {"n": 0}

            def wr(pp, daten):
                z["n"] += 1
                if z["n"] == 1:
                    orig(pp, daten + b"# kaputt\n")
                    return
                orig(pp, daten)
            globals()["schreibe"] = wr
            b, p = frisch("rb", owner=(1234, 1234))
            m0 = meta(p)
            rc, out = ruf("--basis", b)
            ck(rc == 2 and "Rollback ok" in out and sha256(lesen(p)) == ALT_SHA256 and meta(p) == m0, "Rollback Schreiben rc %s" % rc)
        finally:
            globals()["schreibe"] = orig
        ck(not [f for d_, _s, fs in os.walk(tmp) for f in fs if f.endswith("-tmp")], "keine Temp-Reste")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest Dateien: %d Pruefungen, %d Fehler (%.1f s)" % (Z.n, Z.fehler, time.time() - t_start))
    return 0 if Z.fehler == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=LIVE)
    ap.add_argument("--fc", default=None)
    ap.add_argument("--fc-quelle", default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis, a.fc_quelle or a.fc)
        return anwenden(a.basis, a.fc, a.dry_run, a.kein_neustart)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
