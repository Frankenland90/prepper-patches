#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-fullcheck-hashes-v4.py  (Marker fullcheck-hashes-v4)

Traegt in /home/fmg/fullcheck.sh die Soll-Hashes fuer wetter_mos.py und
sonde_page.py auf den Live-Stand von BND-Prepper nach sonde-telemetrie-v2
(26.12.2026 16:10 MEZ) ein:
  wetter_mos.py  -> da3f875fd199c764 / 242616
  sonde_page.py  -> 791766c572d90b61 / 126245

Ausgangsstand: fullcheck.sh = exaktes Ergebnis von apply-fullcheck-hashes-v3.py
(sha16 847d48b3b827cdd5, 115714 Bytes). Dieser Stand enthaelt noch keine
Soll-Zeilen fuer wetter_mos.py oder sonde_page.py; v4 ergaenzt deshalb einen
kleinen, nur lesenden Pruefblock (wie der zusatzinfo.py-Pin) direkt nach dem
zusatzinfo.py-Pin.

Ablauf:
  1. Vor dem Schreiben werden wetter_mos.py und sonde_page.py in
     /home/fmg/prepper-dashboard per SHA256 und Groesse gegen den Live-Stand
     geprueft. Abweichung: Abbruch rc 2, fullcheck.sh unveraendert, kein Backup.
  2. fullcheck.sh muss bitgenau dem v3-Stand oder bereits dem v4-Zielstand
     entsprechen. Sonst: Abbruch rc 2, nichts geaendert, kein Backup.
  3. Backup nach /home/fmg/prepper-patch-backups/fullcheck-hashes-v4-<zeit>/fullcheck.sh,
     atomares Schreiben, bash -n, Nachpruefung. Bei Fehler bitgenaues Zurueckspielen.
  4. Idempotent: zweiter Lauf meldet fullcheck_changes=0 und legt kein Backup an.
  Kein Neustart, nur fullcheck.sh wird geaendert.

Aufruf: sudo python3 apply-fullcheck-hashes-v4.py
"""
from __future__ import annotations

import datetime
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile

MARKER = "fullcheck-hashes-v4"
FC_PATH = os.environ.get("FCH_FULLCHECK", "/home/fmg/fullcheck.sh")
APP_DIR = os.environ.get("FCH_APP", "/home/fmg/prepper-dashboard")
BACKUP_BASE = os.environ.get("FCH_BACKUP_BASE", "/home/fmg/prepper-patch-backups")

# Verifizierter Live-Stand 26.12.2026 16:10 MEZ (volle SHA256, Groesse)
LIVE = {
    "wetter_mos.py": ("da3f875fd199c764726c856e0d51710e561794e8ce175f12ed19e30183a92d90", 242616),
    "sonde_page.py": ("791766c572d90b61812c7b9b0e40e97c1e5a9e25693c85432ddf8b5abf31d5e5", 126245),
}

BASE_SHA = "847d48b3b827cdd53458ebede3f49a149e344d6ecad6f54bd5805ca878eceece"
BASE_SIZE = 115714

DLR = "$"
ANCHOR = '    sha_soll zusatzinfo.py "zusatzinfo.py sha16" "' + DLR + 'ZUS_SHA16" "' + DLR + 'ZUS_BYTES" warn\n  fi\nfi\n'
BEGIN = "# === BEGIN fullcheck-hashes-v4 ===\n"
BLOCK = (
    BEGIN
    + "# Ergaenzt durch apply-fullcheck-hashes-v4.py: Soll = Live-Stand BND-Prepper nach sonde-telemetrie-v2\n"
    + "# (26.12.2026: wetter_mos.py da3f875fd199c764/242616, sonde_page.py 791766c572d90b61/126245). Strikt nur lesend.\n"
    + 'WMOS_SHA16="' + DLR + '{FC_WMOS_SHA16:-da3f875fd199c764}"\n'
    + 'WMOS_BYTES="' + DLR + '{FC_WMOS_BYTES:-242616}"\n'
    + 'SPAGE_SHA16="' + DLR + '{FC_SPAGE_SHA16:-791766c572d90b61}"\n'
    + 'SPAGE_BYTES="' + DLR + '{FC_SPAGE_BYTES:-126245}"\n'
    + "if declare -F sha_soll >/dev/null 2>&1; then\n"
    + '  sha_soll wetter_mos.py "wetter_mos.py sha16" "' + DLR + 'WMOS_SHA16" "' + DLR + 'WMOS_BYTES" warn\n'
    + '  sha_soll sonde_page.py "sonde_page.py sha16" "' + DLR + 'SPAGE_SHA16" "' + DLR + 'SPAGE_BYTES" warn\n'
    + "fi\n"
    + "# === END fullcheck-hashes-v4 ===\n"
)
CHANGES = 2  # zwei neue Soll-Pruefungen (wetter_mos.py, sonde_page.py)


class Abort(Exception):
    def __init__(self, msg, rc=2):
        super().__init__(msg)
        self.rc = rc


def say(msg):
    print(msg, flush=True)


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_live():
    bad = []
    for name, (want, size) in LIVE.items():
        p = os.path.join(APP_DIR, name)
        if not os.path.isfile(p) or os.path.islink(p):
            bad.append(name + " fehlt")
            continue
        got = sha256_file(p)
        gsz = os.path.getsize(p)
        if got != want or gsz != size:
            bad.append("%s live %s/%d statt %s/%d" % (name, got[:16], gsz, want[:16], size))
    if bad:
        raise Abort("ABBRUCH (Live-Stand weicht ab): " + "; ".join(bad) + " (nichts geaendert)")
    say("Live-Stand geprueft: " + ", ".join("%s=%s" % (n, v[0][:16]) for n, v in LIVE.items()))


def build_target(base_text):
    if base_text.count(ANCHOR) != 1:
        raise Abort("ABBRUCH (Fremdanker): Einfuegestelle nach zusatzinfo.py-Pin %d mal gefunden (nichts geaendert)" % base_text.count(ANCHOR))
    if "fullcheck-hashes-v4" in base_text or "wetter_mos.py" in base_text or "sonde_page.py" in base_text:
        raise Abort("ABBRUCH (Fremdanker): v3-Stand enthaelt bereits v4-/Sonden-Bezeichner (nichts geaendert)")
    return base_text.replace(ANCHOR, ANCHOR + "\n" + BLOCK, 1)


def classify(text):
    h = sha256_bytes(text.encode("utf-8"))
    if h == BASE_SHA and len(text.encode("utf-8")) == BASE_SIZE:
        return "v3"
    if BEGIN in text:
        # Zielstand: Block wieder entfernen und pruefen, ob exakt der v3-Stand entsteht
        stripped = text.replace("\n" + BLOCK, "", 1)
        if text.count(BLOCK) == 1 and sha256_bytes(stripped.encode("utf-8")) == BASE_SHA:
            return "v4"
    return "fremd"


def bash_n(path):
    r = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
    return r.returncode == 0, (r.stderr or "").strip()


def bash_n_text(text):
    fd, tmp = tempfile.mkstemp(prefix="fch-syntax-", suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return bash_n(tmp)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write(path, data, st):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".fullcheck-hashes-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except (PermissionError, AttributeError):
            pass
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def main():
    try:
        if not os.path.isfile(FC_PATH) or os.path.islink(FC_PATH):
            raise Abort("ABBRUCH: fullcheck.sh fehlt oder ist kein regulaeres File: " + FC_PATH)
        check_live()
        with open(FC_PATH, "rb") as f:
            orig = f.read()
        text = orig.decode("utf-8")
        state = classify(text)
        if state == "fremd":
            raise Abort("ABBRUCH (Fremdanker): fullcheck.sh entspricht keinem bekannten Stand (sha16=%s, %d Bytes, erwartet v3 %s oder v4-Zielstand) (nichts geaendert)"
                        % (sha256_bytes(orig)[:16], len(orig), BASE_SHA[:16]))
        if state == "v4":
            ok, err = bash_n(FC_PATH)
            if not ok:
                raise Abort("FEHLER: bash -n fullcheck.sh: " + err, 1)
            say("OK %s: fullcheck_changes=0, zustand=bereits-aktuell, bash_n=ok, backup=keins" % MARKER)
            return 0
        new_text = build_target(text)
        if classify(new_text) != "v4":
            raise Abort("ABBRUCH: Ergebnis nicht im v4-Zielstand (nichts geaendert)")
        ok, err = bash_n_text(new_text)
        if not ok:
            raise Abort("ABBRUCH: bash -n der neuen fullcheck.sh fehlgeschlagen: " + err + " (nichts geaendert)")
        st = os.stat(FC_PATH)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(BACKUP_BASE, "%s-%s" % (MARKER, ts))
        os.makedirs(bdir, exist_ok=True)
        bpath = os.path.join(bdir, "fullcheck.sh")
        shutil.copy2(FC_PATH, bpath)
        if sha256_file(bpath) != sha256_bytes(orig):
            raise Abort("ABBRUCH: Backup nicht bitgleich (nichts geaendert)", 1)
        try:
            atomic_write(FC_PATH, new_text.encode("utf-8"), st)
            if os.environ.get("FCH_TEST_BREAK") == "1":
                with open(FC_PATH, "ab") as f:
                    f.write(b"\nif then\n")
            ok, err = bash_n(FC_PATH)
            if not ok:
                raise RuntimeError("bash -n: " + err)
            with open(FC_PATH, "rb") as f:
                if f.read() != new_text.encode("utf-8"):
                    raise RuntimeError("Nachpruefung: Inhalt weicht ab")
        except Exception as exc:
            shutil.copyfile(bpath, FC_PATH)
            os.chmod(FC_PATH, stat.S_IMODE(st.st_mode))
            with open(FC_PATH, "rb") as f:
                same = f.read() == orig
            say("FEHLER: %s; Rollback %s" % (exc, "bitgenau" if same else "FEHLGESCHLAGEN"))
            return 1
        say("OK %s: fullcheck_changes=%d, basis=v3-%s, ziel=%s, bash_n=ok, backup=%s"
            % (MARKER, CHANGES, BASE_SHA[:16], sha256_bytes(new_text.encode("utf-8"))[:16], bdir))
        return 0
    except Abort as exc:
        say(str(exc))
        return exc.rc
    except Exception as exc:
        say("FEHLER: %s: %s" % (type(exc).__name__, exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
