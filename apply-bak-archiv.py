#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-bak-archiv.py - alte .bak-Dateien im Projektordner nach bak-archiv/ verschieben.

Pro Basisdatei (alles vor ".bak") bleiben die 3 neuesten .bak-Dateien im Projektordner,
alle aelteren wandern nach <ordner>/bak-archiv/. Nichts wird geloescht, nichts ueberschrieben,
kein Dienst wird neu gestartet. Nur Python-3-Standardbibliothek.

  python3 apply-bak-archiv.py --selftest
  python3 apply-bak-archiv.py --dry-run [--dir PFAD]
  python3 apply-bak-archiv.py [--dir PFAD]
"""
import argparse
import hashlib
import os
import shutil
import sys
import tempfile

STANDARD_DIR = "/home/fmg/prepper-dashboard"
ARCHIV = "bak-archiv"
BEHALTEN = 3


def base_name(name):
    """dashboard.py.bak-sammel-20261211 -> dashboard.py ; foo.bak -> foo"""
    try:
        i = name.find(".bak")
        if i <= 0:
            return None
        return name[:i]
    except Exception:
        return None


def sha256_datei(pfad):
    try:
        h = hashlib.sha256()
        with open(pfad, "rb") as f:
            while True:
                b = f.read(1024 * 1024)
                if not b:
                    break
                h.update(b)
        return h.hexdigest()
    except Exception:
        return None


def scan(basis):
    """Gruppen {basisname: [(mtime, name, size), ...]} nur oberste Ebene, nur regulaere Dateien, keine Symlinks."""
    gruppen = {}
    try:
        with os.scandir(basis) as it:
            for e in it:
                try:
                    if e.is_symlink() or not e.is_file(follow_symlinks=False):
                        continue
                    b = base_name(e.name)
                    if not b:
                        continue
                    st = e.stat(follow_symlinks=False)
                    gruppen.setdefault(b, []).append((st.st_mtime, e.name, st.st_size))
                except Exception as ex:
                    print("  Warnung: %s uebersprungen (%s)" % (getattr(e, "name", "?"), ex))
    except Exception as ex:
        print("FEHLER: Ordner %s nicht lesbar: %s" % (basis, ex))
        return None
    return gruppen


def plan(gruppen):
    """-> Liste (basis, behalten[list], verschieben[list]) sortiert nach Basisname."""
    ergebnis = []
    for b in sorted(gruppen):
        try:
            lst = sorted(gruppen[b], key=lambda t: (t[0], t[1]), reverse=True)
            ergebnis.append((b, lst[:BEHALTEN], lst[BEHALTEN:]))
        except Exception as ex:
            print("  Warnung: Gruppe %s: %s" % (b, ex))
    return ergebnis


def freies_ziel(archiv, name, quelle):
    """Zielpfad; None = identische Datei liegt schon dort (Quelle ist Duplikat). Ueberschreibt nie."""
    ziel = os.path.join(archiv, name)
    if not os.path.lexists(ziel):
        return ziel, False
    try:
        if os.path.isfile(ziel) and not os.path.islink(ziel) and sha256_datei(ziel) == sha256_datei(quelle):
            return None, True
    except Exception:
        pass
    n = 1
    while True:
        cand = os.path.join(archiv, "%s.dup%d" % (name, n))
        if not os.path.lexists(cand):
            return cand, False
        n += 1


def verschiebe(basis, name):
    """Gibt 'moved' | 'dup' | 'fehler' zurueck. Dubletten (gleicher sha256) werden NICHT geloescht, sondern mit Suffix .dupN archiviert."""
    quelle = os.path.join(basis, name)
    archiv = os.path.join(basis, ARCHIV)
    try:
        os.makedirs(archiv, exist_ok=True)
        ziel, identisch = freies_ziel(archiv, name, quelle)
        if identisch:
            # identische Datei existiert schon im Archiv: nichts loeschen, mit Suffix ablegen
            n = 1
            while os.path.lexists(os.path.join(archiv, "%s.dup%d" % (name, n))):
                n += 1
            ziel = os.path.join(archiv, "%s.dup%d" % (name, n))
        st = os.stat(quelle, follow_symlinks=False)
        try:
            os.rename(quelle, ziel)          # gleiches Dateisystem: atomar, Rechte/mtime bleiben
        except OSError:
            shutil.copy2(quelle, ziel)       # Rechte + mtime erhalten
            if sha256_datei(quelle) != sha256_datei(ziel):
                try:
                    os.unlink(ziel)
                except Exception:
                    pass
                return "fehler"
            os.unlink(quelle)
        try:
            os.utime(ziel, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.chmod(ziel, st.st_mode & 0o7777)
        except Exception:
            pass
        return "moved"
    except Exception as ex:
        print("  FEHLER beim Verschieben %s: %s" % (name, ex))
        return "fehler"


def fmt_bytes(n):
    try:
        for u in ("B", "KB", "MB", "GB"):
            if n < 1024 or u == "GB":
                return ("%d %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
            n /= 1024.0
    except Exception:
        return str(n)


def lauf(basis, dry):
    gruppen = scan(basis)
    if gruppen is None:
        return 2, {}
    pl = plan(gruppen)
    gesamt_beh = gesamt_verb = gesamt_bytes = 0
    fehler = 0
    modus = "TROCKENLAUF (nichts wird geschrieben)" if dry else "ECHTLAUF"
    print("bak-archiv: %s in %s, je Basisdatei bleiben die %d neuesten" % (modus, basis, BEHALTEN))
    for b, beh, verb in pl:
        mb = sum(t[2] for t in verb)
        gesamt_beh += len(beh)
        gesamt_verb += len(verb)
        gesamt_bytes += mb
        if verb:
            print("  %-34s behalten %d, verschieben %d (%s frei im Ordner)" % (b, len(beh), len(verb), fmt_bytes(mb)))
        if not dry:
            for (_m, name, _s) in verb:
                if verschiebe(basis, name) == "fehler":
                    fehler += 1
    print("Zusammenfassung: %d Basisdateien, %d .bak bleiben, %d %s, %s frei im Projektordner"
          % (len(pl), gesamt_beh, gesamt_verb, "wuerden verschoben" if dry else "verschoben", fmt_bytes(gesamt_bytes)))
    if dry:
        print("dry-run: nichts geschrieben, nichts geloescht, kein Dienst beruehrt.")
    else:
        print("Ziel: %s (nichts geloescht, nichts ueberschrieben, kein Neustart)" % os.path.join(basis, ARCHIV))
        if fehler:
            print("ACHTUNG: %d Datei(en) konnten nicht verschoben werden (siehe oben)" % fehler)
    return (1 if fehler else 0), {"behalten": gesamt_beh, "verschoben": gesamt_verb, "bytes": gesamt_bytes, "fehler": fehler}


# ---------------------------------------------------------------- Selftest
def _mk(basis, name, inhalt, mtime):
    p = os.path.join(basis, name)
    with open(p, "wb") as f:
        f.write(inhalt)
    os.utime(p, (mtime, mtime))
    return p


def _snapshot(basis):
    s = {}
    for root, _d, files in os.walk(basis):
        for fn in files:
            p = os.path.join(root, fn)
            try:
                s[os.path.relpath(p, basis)] = (sha256_datei(p) if not os.path.islink(p) else "LINK", os.lstat(p).st_mtime_ns)
            except Exception:
                pass
    return s


def selftest():
    fehler = []
    n = [0]

    def chk(bed, text):
        n[0] += 1
        if not bed:
            fehler.append(text)
            print("  FEHLER: " + text)

    tmp = tempfile.mkdtemp(prefix="bakarchiv-test-")
    try:
        t0 = 1_700_000_000
        # 6 dashboard.py.bak, 2 prepper_sdr.py.bak, 1 foo.bak, mtime-Gleichstand
        for i in range(6):
            _mk(tmp, "dashboard.py.bak-x-%02d" % i, b"d%d" % i, t0 + i * 100)
        _mk(tmp, "prepper_sdr.py.bak-1", b"s1", t0)
        _mk(tmp, "prepper_sdr.py.bak-2", b"s2", t0 + 5)
        for i in range(5):
            _mk(tmp, "foo.bak" if i == 0 else "foo.bak%d" % i, b"f%d" % i, t0 + i)
        _mk(tmp, "gleich.py.bak-a", b"a", t0)
        _mk(tmp, "gleich.py.bak-b", b"b", t0)
        _mk(tmp, "gleich.py.bak-c", b"c", t0)
        _mk(tmp, "gleich.py.bak-d", b"d", t0)
        _mk(tmp, "dashboard.py", b"live", t0 + 9999)          # keine .bak
        _mk(tmp, "README", b"x", t0)
        # Symlink auf .bak (muss ignoriert werden)
        try:
            os.symlink(os.path.join(tmp, "dashboard.py.bak-x-00"), os.path.join(tmp, "dashboard.py.bak-link"))
            hat_link = True
        except Exception:
            hat_link = False
        # Unterordner mit .bak darf nie angefasst werden
        os.makedirs(os.path.join(tmp, "unter"))
        _mk(os.path.join(tmp, "unter"), "dashboard.py.bak-sub", b"sub", t0)
        # Archiv mit vorhandener Datei: gleicher Name + gleicher Inhalt, und gleicher Name + anderer Inhalt
        os.makedirs(os.path.join(tmp, ARCHIV))
        _mk(os.path.join(tmp, ARCHIV), "dashboard.py.bak-x-00", b"d0", t0)           # identisch
        _mk(os.path.join(tmp, ARCHIV), "dashboard.py.bak-x-01", b"ANDERS", t0 + 1)   # anderer Inhalt
        _mk(os.path.join(tmp, ARCHIV), "alt.py.bak-1", b"alt", t0)

        # base_name
        chk(base_name("dashboard.py.bak-sammel-hfk-20261211-223740") == "dashboard.py", "base_name mit Suffix")
        chk(base_name("foo.bak") == "foo", "base_name foo.bak")
        chk(base_name("dashboard.py") is None, "base_name ohne .bak")

        # Trockenlauf schreibt nichts
        vor = _snapshot(tmp)
        rc, _ = lauf(tmp, True)
        chk(rc == 0, "dry-run rc 0")
        chk(_snapshot(tmp) == vor, "dry-run schreibt nichts")

        fremd_vor = {k: v for k, v in vor.items() if k.startswith("unter" + os.sep)}
        arch_vor = {k: v for k, v in vor.items() if k.startswith(ARCHIV + os.sep)}

        rc, stat = lauf(tmp, False)
        chk(rc == 0, "echtlauf rc 0")
        ls = set(f for f in os.listdir(tmp) if os.path.isfile(os.path.join(tmp, f)) and not os.path.islink(os.path.join(tmp, f)))
        # die 3 neuesten dashboard bleiben: 05,04,03
        for i in (5, 4, 3):
            chk("dashboard.py.bak-x-%02d" % i in ls, "dashboard neueste %d bleibt" % i)
        for i in (0, 1, 2):
            chk("dashboard.py.bak-x-%02d" % i not in ls, "dashboard aelter %d verschoben" % i)
            chk(os.path.exists(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-%02d" % i)) or
                os.path.exists(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-%02d.dup1" % i)), "dashboard %d im Archiv" % i)
        # Kollision gleicher Inhalt -> .dup1, nichts geloescht
        chk(os.path.exists(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-00.dup1")), "Kollision identisch -> .dup1")
        chk(sha256_datei(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-00")) == hashlib.sha256(b"d0").hexdigest(), "Archiv-Original unveraendert")
        # Kollision anderer Inhalt -> nie ueberschrieben
        chk(open(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-01"), "rb").read() == b"ANDERS", "Archiv-Datei mit anderem Inhalt nicht ueberschrieben")
        chk(os.path.exists(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-01.dup1")), "Kollision anders -> .dup1")
        chk(open(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-01.dup1"), "rb").read() == b"d1", "Inhalt .dup1 korrekt")
        # kleine Gruppen unberuehrt
        chk("prepper_sdr.py.bak-1" in ls and "prepper_sdr.py.bak-2" in ls, "Gruppe <=3 bleibt komplett")
        # foo: 5 Dateien -> 3 bleiben
        foo = [f for f in ls if base_name(f) == "foo"]
        chk(len(foo) == 3, "foo behaelt genau 3")
        chk("foo.bak" not in ls and "foo.bak1" not in ls, "foo aelteste verschoben")
        # Gleichstand mtime: Tiebreak nach Dateiname absteigend -> d,c,b bleiben, a weg
        chk("gleich.py.bak-a" not in ls and all(x in ls for x in ("gleich.py.bak-b", "gleich.py.bak-c", "gleich.py.bak-d")), "mtime-Gleichstand: Namenssortierung")
        # Nicht-.bak unberuehrt
        chk("dashboard.py" in ls and "README" in ls, "Nicht-.bak unberuehrt")
        # Symlink bleibt Symlink und wird nicht gezaehlt
        if hat_link:
            chk(os.path.islink(os.path.join(tmp, "dashboard.py.bak-link")), "Symlink unberuehrt")
            chk(not os.path.lexists(os.path.join(tmp, ARCHIV, "dashboard.py.bak-link")), "Symlink nicht archiviert")
        # Unterordner + bestehendes Archiv unveraendert
        nach = _snapshot(tmp)
        chk({k: v for k, v in nach.items() if k.startswith("unter" + os.sep)} == fremd_vor, "Unterordner unberuehrt")
        chk(all(nach.get(k) == v for k, v in arch_vor.items()), "vorhandene Archivdateien unveraendert")
        # mtime erhalten
        chk(os.stat(os.path.join(tmp, ARCHIV, "dashboard.py.bak-x-02")).st_mtime == t0 + 200, "mtime beim Verschieben erhalten")
        # Rechte erhalten
        p = _mk(tmp, "perm.py.bak-0", b"p0", t0)
        os.chmod(p, 0o640)
        for i in (1, 2, 3):
            _mk(tmp, "perm.py.bak-%d" % i, b"p", t0 + i)
        lauf(tmp, False)
        chk(os.stat(os.path.join(tmp, ARCHIV, "perm.py.bak-0")).st_mode & 0o777 == 0o640, "Rechte erhalten")
        # Idempotenz
        s1 = _snapshot(tmp)
        rc, stat2 = lauf(tmp, False)
        chk(stat2.get("verschoben") == 0 and _snapshot(tmp) == s1, "2. Lauf: nichts mehr zu tun (idempotent)")
        # Archiv wird bei Bedarf angelegt
        t2 = tempfile.mkdtemp(prefix="bakarchiv-test2-")
        try:
            for i in range(5):
                _mk(t2, "x.py.bak-%d" % i, b"x%d" % i, t0 + i)
            lauf(t2, False)
            chk(os.path.isdir(os.path.join(t2, ARCHIV)) and len(os.listdir(os.path.join(t2, ARCHIV))) == 2, "bak-archiv wird angelegt, 2 verschoben")
        finally:
            shutil.rmtree(t2, ignore_errors=True)
        # nicht existierender Ordner
        rc, _ = lauf(os.path.join(tmp, "gibtsnicht"), True)
        chk(rc == 2, "fehlender Ordner -> rc 2")
    except Exception as ex:
        fehler.append("Ausnahme im Selftest: %r" % (ex,))
        print("  FEHLER: Ausnahme %r" % (ex,))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest: %d Pruefungen, %d Fehler" % (n[0], len(fehler)))
    if fehler:
        print("selftest: FEHLER")
        return 1
    print("selftest: ok")
    return 0


def main():
    try:
        ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        ap.add_argument("--dir", default=STANDARD_DIR)
        ap.add_argument("--dry-run", action="store_true")
        ap.add_argument("--selftest", action="store_true")
        a = ap.parse_args()
        if a.selftest:
            return selftest()
        rc, _ = lauf(os.path.abspath(a.dir), a.dry_run)
        return rc
    except SystemExit:
        raise
    except Exception as ex:
        print("FEHLER: %r" % (ex,))
        return 2


if __name__ == "__main__":
    sys.exit(main())
