#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-fullcheck-hashes: Soll-Hashes in fullcheck.sh an den Pi-Live-Stand vom 12.12.2026 anpassen (Frank).

Nur fullcheck.sh (reines Pruefwerkzeug, KEIN Dienst-Neustart). Hash-Guard auf die Basis (sha16 9e7bfd9c03e19fee, 99209 Bytes),
dann eindeutige Anker-Ersetzungen (je genau 1 Treffer), sonst nichts:
  DASH_SHA16  d33bd6279cd84971 -> 47aaca98295d9196   (dashboard.py, Pi-Live nach apply-audit-haertung)
  DASH_BYTES  1584680          -> 1590363
  LAGE_SHA16  310ea77a4ee396a4 -> ff97d41943ccbdec   (lage_pages.py, Pi-Live nach apply-audit-haertung)
  LAGE_BYTES  232441           -> 232509
  REFS        database.py:e7a7ef192c522480 -> database.py:8c516b05343dca65
              luft.py:0ccae0834ab27f6d -> luft.py:a43362f0732324eb
              mesh_bridge_core.py:ddc134f29a6a8949 -> mesh_bridge_core.py:9e60c2306631d9c8
  dazu 1 Kommentarzeile ueber DASH_SHA16 (Herkunft der neuen Soll-Werte).
Backup fullcheck.sh.bak-fullcheck-hashes-<zeit> (Besitzer + Rechte wie Original, auch unter sudo), atomares Schreiben,
bash -n auf die neue Datei, Endpruefung per SHA256; bei jedem Fehler Rollback auf das Backup.
Optionen: --selftest  --dry-run  --apply (Standardlauf)  --basis DIR
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True

KENNUNG = "fullcheck-hashes"
BASIS = "/home/fmg/prepper-dashboard"
DATEI = "fullcheck.sh"
ALT_SHA16 = "9e7bfd9c03e19fee"
ALT_BYTES = 99209
NEU_SHA256 = "542f44bbec9299ff5d0f4238f7138cf056a50215aaa1831b1574c8b5d4163fe9"
NEU_BYTES = 99411

KOMMENTAR = ("# 12.12.2026 (apply-fullcheck-hashes): Soll fuer dashboard.py und lage_pages.py = Pi-Live-Stand nach apply-audit-haertung "
             "(dashboard.py 47aaca98295d9196/1590363, lage_pages.py ff97d41943ccbdec/232509).\n")
DASH_ALT = 'DASH_SHA16="${FC_DASH_SHA16:-d33bd6279cd84971}"\n'
ERSETZUNGEN = [
    (DASH_ALT, KOMMENTAR + 'DASH_SHA16="${FC_DASH_SHA16:-47aaca98295d9196}"\n'),
    ('DASH_BYTES="${FC_DASH_BYTES:-1584680}"\n', 'DASH_BYTES="${FC_DASH_BYTES:-1590363}"\n'),
    ('LAGE_SHA16="${FC_LAGE_SHA16:-310ea77a4ee396a4}"\n', 'LAGE_SHA16="${FC_LAGE_SHA16:-ff97d41943ccbdec}"\n'),
    ('LAGE_BYTES="${FC_LAGE_BYTES:-232441}"\n', 'LAGE_BYTES="${FC_LAGE_BYTES:-232509}"\n'),
    ("REFS=(database.py:e7a7ef192c522480 ", "REFS=(database.py:8c516b05343dca65 "),
    (" luft.py:0ccae0834ab27f6d ", " luft.py:a43362f0732324eb "),
    (" mesh_bridge_core.py:ddc134f29a6a8949 ", " mesh_bridge_core.py:9e60c2306631d9c8 "),
]


class Stop(Exception):
    pass


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def stempel():
    return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    try:
        with open(p, "rb") as h:
            return h.read()
    except OSError as exc:
        raise Stop("STOP %s nicht lesbar: %s" % (p, exc))


def plane(raw):
    """Gibt (neue_bytes, anzahl) zurueck. Stop bei Guard- oder Ankerfehler. Idempotent: 'bereits' wenn schon angewandt."""
    try:
        if sha256(raw) == NEU_SHA256 and len(raw) == NEU_BYTES:
            return raw, 0
        if sha256(raw)[:16] != ALT_SHA16 or len(raw) != ALT_BYTES:
            raise Stop("STOP Hash-Guard: %s sha16 %s / %d Bytes statt %s / %d (Datei veraendert, nichts geschrieben)"
                       % (DATEI, sha256(raw)[:16], len(raw), ALT_SHA16, ALT_BYTES))
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise Stop("STOP %s ist kein UTF-8" % DATEI)
        for alt, neu in ERSETZUNGEN:
            n = txt.count(alt)
            if n != 1:
                raise Stop("STOP Anker %d-mal statt 1-mal gefunden: %r" % (n, alt[:60]))
            if neu in txt:
                raise Stop("STOP neuer Text schon vorhanden (kein Treffer fuer Anker, aber Ziel da): %r" % neu[:60])
        for alt, neu in ERSETZUNGEN:
            txt = txt.replace(alt, neu, 1)
        out = txt.encode("utf-8")
        if sha256(out) != NEU_SHA256 or len(out) != NEU_BYTES:
            raise Stop("STOP berechneter Endstand %s / %d Bytes statt %s / %d" % (sha256(out)[:16], len(out), NEU_SHA256[:16], NEU_BYTES))
        return out, len(ERSETZUNGEN)
    except Stop:
        raise
    except Exception as exc:
        raise Stop("STOP Planung %s: %s" % (type(exc).__name__, exc))


def syntax_ok(pfad):
    try:
        r = subprocess.run(["bash", "-n", pfad], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        return r.returncode == 0, (r.stderr or b"").decode("utf-8", "replace").strip()[:300]
    except Exception as exc:
        return False, "%s: %s" % (type(exc).__name__, exc)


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


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def anwenden(root, dry):
    p = os.path.join(root, DATEI)
    if not os.path.isfile(p):
        raise Stop("STOP %s fehlt" % p)
    raw = lesen(p)
    print("%s: sha16 %s, %d Bytes, Besitzer/Rechte %s" % (DATEI, sha256(raw)[:16], len(raw), "%d:%d %04o" % meta(p)))
    neu, n = plane(raw)
    if n == 0:
        print("bereits angewandt: %s hat schon den Endstand (%s, %d Bytes). Nichts zu tun." % (DATEI, NEU_SHA256[:16], NEU_BYTES))
        return 0
    print("Plan: %d Ersetzungen -> %s, %d Bytes" % (n, NEU_SHA256[:16], len(neu)))
    for alt, neu_t in ERSETZUNGEN:
        print("  %s -> %s" % (alt.strip()[:70], neu_t.strip().splitlines()[-1][:70]))
    if dry:
        print("dry-run: nichts geschrieben.")
        return 0
    vorher_meta = meta(p)
    bak = sichern(p)
    print("Backup %s" % bak)
    fehler = None
    try:
        schreibe(p, neu)
        nach = lesen(p)
        if sha256(nach) != NEU_SHA256 or len(nach) != NEU_BYTES:
            fehler = "Endstand falsch (%s / %d Bytes)" % (sha256(nach)[:16], len(nach))
        elif meta(p) != vorher_meta:
            fehler = "Besitzer/Rechte veraendert: %s statt %s" % (meta(p), vorher_meta)
        else:
            ok, msg = syntax_ok(p)
            if not ok:
                fehler = "bash -n schlug fehl: %s" % msg
    except Exception as exc:
        fehler = "%s: %s" % (type(exc).__name__, exc)
    if fehler:
        print("FEHLER: %s -> Rollback" % fehler)
        try:
            schreibe(p, lesen(bak))
            back = lesen(p)
            if sha256(back)[:16] == ALT_SHA16 and len(back) == ALT_BYTES and meta(p) == vorher_meta:
                print("Rollback ok: %s wieder auf %s." % (DATEI, ALT_SHA16))
            else:
                print("ROLLBACK UNVOLLSTAENDIG: manuell zurueck: cp -p %s %s" % (bak, p))
        except Exception as exc:
            print("ROLLBACK FEHLGESCHLAGEN (%s): manuell zurueck: cp -p %s %s" % (exc, bak, p))
        return 3
    print("geschrieben %s sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o, bash -n ok" % ((DATEI, sha256(nach), len(nach)) + meta(p)))
    print("ok. Kein Dienst-Neustart noetig (fullcheck.sh ist nur ein Pruefwerkzeug).")
    return 0


# ------------------------------------------------------------------ Selbsttest
class Z:
    n = 0
    fehler = 0


def ck(c, m):
    Z.n += 1
    if not c:
        Z.fehler += 1
        print("  FEHLER: " + m)


def still(f, *a, **k):
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = f(*a, **k)
    except Stop as exc:
        rc = ("STOP", str(exc))
    return rc, buf.getvalue()


def selftest(root):
    global ALT_SHA16, ALT_BYTES, NEU_SHA256, NEU_BYTES
    root = root or BASIS
    quelle = os.path.join(root, DATEI)
    uid = os.geteuid() if hasattr(os, "geteuid") else -1
    print("selftest uid %s, Quelle %s" % (uid, quelle))
    raw = lesen(quelle)
    if not (sha256(raw)[:16] == ALT_SHA16 and len(raw) == ALT_BYTES):
        raise Stop("STOP Quelle ist nicht die Basis (sha16 %s, %d Bytes statt %s, %d); --basis DIR mit dem Live-Stand angeben"
                   % (sha256(raw)[:16], len(raw), ALT_SHA16, ALT_BYTES))
    tmp = tempfile.mkdtemp(prefix="fc-hashes-selftest-")
    try:
        def frisch(name, mode=0o755, daten=None, owner=None):
            d = os.path.join(tmp, name)
            os.makedirs(d)
            p = os.path.join(d, DATEI)
            with open(p, "wb") as h:
                h.write(raw if daten is None else daten)
            os.chmod(p, mode)
            if owner is not None and uid == 0:
                os.chown(p, owner[0], owner[1])
            return d, p

        # 1) Plan + Endstand
        neu, n = plane(raw)
        ck(n == len(ERSETZUNGEN), "Anzahl Ersetzungen %d" % n)
        ck(sha256(neu) == NEU_SHA256 and len(neu) == NEU_BYTES, "Endstand-Hash")
        alt_l, neu_l = raw.decode().splitlines(), neu.decode().splitlines()
        import difflib
        diff = [l for l in difflib.unified_diff(alt_l, neu_l, lineterm="", n=0) if l[:1] in "+-" and l[:3] not in ("+++", "---")]
        geaendert = sum(1 for l in diff if l.startswith("-"))
        ck(geaendert == 6, "geaenderte Zeilen (alt) %d statt 6 (DASH_SHA16, DASH_BYTES, LAGE_SHA16, LAGE_BYTES, 2 REFS-Zeilen)" % geaendert)
        ck(sum(1 for l in diff if l.startswith("+")) == 7, "neue Zeilen %d statt 7 (6 + 1 Kommentar)" % sum(1 for l in diff if l.startswith("+")))
        print("  Endstand %s, %d Bytes, %d Zeilen geaendert + 1 Kommentarzeile" % (sha256(neu)[:16], len(neu), geaendert))
        ok, msg = syntax_ok(quelle)
        ck(ok, "bash -n Basis: " + msg)

        # 2) dry-run
        d, p = frisch("dry")
        rc, out = still(anwenden, d, True)
        ck(rc == 0 and sha256(lesen(p)) == sha256(raw) and not [f for f in os.listdir(d) if f != DATEI], "dry-run schreibt nichts")

        # 3) anwenden: Besitzer/Rechte (unter root zusaetzlich fremder Besitzer), Backup, Idempotenz
        for name, mode, owner in (("a755", 0o755, (1234, 1234)), ("a644", 0o644, (1234, 1234)), ("a750", 0o750, None)):
            d, p = frisch(name, mode, owner=owner)
            m0 = meta(p)
            rc, out = still(anwenden, d, False)
            ck(rc == 0, "%s: rc %s" % (name, rc))
            ck(sha256(lesen(p)) == NEU_SHA256, "%s: Endstand" % name)
            ck(meta(p) == m0, "%s: Besitzer/Rechte %s statt %s" % (name, meta(p), m0))
            baks = [f for f in os.listdir(d) if ".bak-" + KENNUNG + "-" in f]
            ck(len(baks) == 1 and sha256(lesen(os.path.join(d, baks[0]))) == sha256(raw) and meta(os.path.join(d, baks[0])) == m0,
               "%s: Backup mit altem Inhalt und gleichen Rechten/Besitzer" % name)
            ok, msg = syntax_ok(p)
            ck(ok, "%s: bash -n neu: %s" % (name, msg))
            ck(not [f for f in os.listdir(d) if f.endswith("-tmp")], "%s: keine Temp-Reste" % name)
            rc, out = still(anwenden, d, False)
            ck(rc == 0 and "bereits angewandt" in out, "%s: Idempotenz" % name)
            ck(len([f for f in os.listdir(d) if ".bak-" in f]) == 1, "%s: kein zweites Backup" % name)
            ck(meta(p) == m0, "%s: Rechte nach Idempotenz" % name)
        print("  Rechte/Besitzer geprueft (unter root mit fremdem Besitzer 1234:1234: %s)" % ("ja" if uid == 0 else "nein, nur eigener Besitzer"))

        # 4) Hash-Guard
        for name, daten in (("g_plus", raw + b"# x\n"), ("g_leer", b""), ("g_tausch", raw.replace(b"d33bd6279cd84971", b"d33bd6279cd84972"))):
            d, p = frisch(name, daten=daten)
            rc, out = still(anwenden, d, False)
            ck(isinstance(rc, tuple) and rc[0] == "STOP" and "Hash-Guard" in rc[1], "%s: Guard stoppt (%s)" % (name, rc))
            ck(lesen(p) == daten and len(os.listdir(d)) == 1, "%s: Datei unveraendert, kein Backup" % name)
        d = os.path.join(tmp, "fehlt")
        os.makedirs(d)
        rc, out = still(anwenden, d, False)
        ck(isinstance(rc, tuple) and "fehlt" in rc[1], "fehlende Datei: Stop")

        # 5) Anker fehlt/doppelt (Guard per Patch der Konstanten umgangen)
        s16, sb, s256, sbn = ALT_SHA16, ALT_BYTES, NEU_SHA256, NEU_BYTES
        try:
            for name, mod in (("anker_fehlt", raw.replace(b"LAGE_BYTES=", b"LAGE_BYTEX=")), ("anker_doppelt", raw + DASH_ALT.encode())):
                ALT_SHA16, ALT_BYTES = sha256(mod)[:16], len(mod)
                try:
                    plane(mod)
                    ck(False, name + ": kein Stop")
                except Stop as exc:
                    ck("Anker" in str(exc), name + ": " + str(exc)[:80])
        finally:
            ALT_SHA16, ALT_BYTES, NEU_SHA256, NEU_BYTES = s16, sb, s256, sbn

        # 6) Rollback: (a) bash -n schlaegt fehl, (b) falscher Schreibinhalt, (c) Schreibfehler nach Teilschreiben
        orig_syn, orig_wr = syntax_ok, schreibe
        try:
            globals()["syntax_ok"] = lambda pf: (False, "simulierter Syntaxfehler")
            d, p = frisch("rb_syntax", 0o755, owner=(1234, 1234))
            m0 = meta(p)
            rc, out = still(anwenden, d, False)
            ck(rc == 3 and "Rollback ok" in out, "Rollback (bash -n): rc %s" % rc)
            ck(sha256(lesen(p)) == sha256(raw) and meta(p) == m0, "Rollback (bash -n): alter Stand, Rechte/Besitzer")
            globals()["syntax_ok"] = orig_syn

            zaehler = {"n": 0}

            def wr_falsch(pp, daten):
                zaehler["n"] += 1
                orig_wr(pp, daten + b"# kaputt\n" if zaehler["n"] == 1 else daten)
            globals()["schreibe"] = wr_falsch
            d, p = frisch("rb_hash", 0o750)
            m0 = meta(p)
            rc, out = still(anwenden, d, False)
            ck(rc == 3 and "Rollback ok" in out and sha256(lesen(p)) == sha256(raw) and meta(p) == m0, "Rollback (falscher Endstand): rc %s" % rc)

            def wr_fehler(pp, daten):
                zaehler["n"] += 1
                if zaehler["n"] == 1:
                    with open(pp, "wb") as h:
                        h.write(daten[:100])
                    raise OSError("simulierter Schreibfehler")
                orig_wr(pp, daten)
            zaehler["n"] = 0
            globals()["schreibe"] = wr_fehler
            d, p = frisch("rb_io", 0o755, owner=(1234, 1234))
            m0 = meta(p)
            rc, out = still(anwenden, d, False)
            ck(rc == 3 and "Rollback ok" in out and sha256(lesen(p)) == sha256(raw), "Rollback (Schreibfehler): rc %s" % rc)
            ck(meta(p) == m0, "Rollback (Schreibfehler): Rechte/Besitzer")
        finally:
            globals()["syntax_ok"], globals()["schreibe"] = orig_syn, orig_wr

        # 7) Quelle bleibt unberuehrt
        ck(sha256(lesen(quelle)) == sha256(raw), "Quelle unveraendert")
        ck(not [f for f in os.listdir(root) if ".bak-" + KENNUNG in f or f.endswith("-tmp")], "keine Reste im Quellordner")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (Z.n, Z.fehler))
    print("selftest: ok" if Z.fehler == 0 else "selftest: FEHLER")
    return 0 if Z.fehler == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--apply", action="store_true", help="Standardlauf (gleich wie ohne Option)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--basis", default=None)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        return anwenden(a.basis or BASIS, a.dry_run)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
