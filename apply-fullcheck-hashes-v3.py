#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-fullcheck-hashes-v3.py  (Marker fullcheck-hashes-v3)

Aktualisiert die Soll-Hashes in /home/fmg/fullcheck.sh auf den Live-Stand von
BND-Prepper nach mesh-settings-v1 (26.12.2026):
  dashboard.py      -> ba781791cb3cb0e4 / 1806096
  lage_pages.py     -> 7faa22bf8c58f6b5 / 232592 (Pi-Live, sha16 + Groesse)
  pushover_push.py  -> 513b76ba2af5cfb1 / 16486
  zusatzinfo.py     -> 52b3c988f3dd2fc5 / 52311

Ablauf:
  1. Vor dem Schreiben werden dashboard.py, lage_pages.py, pushover_push.py und
     zusatzinfo.py in /home/fmg/prepper-dashboard per SHA256 und Groesse gegen den verifizierten Live-Stand geprueft
     (lage_pages.py: sha16-Praefix 7faa22bf8c58f6b5 und 232592 Bytes, wie vom Pi gemeldet). Abweichung: Abbruch rc 2,
     fullcheck.sh unveraendert, kein Backup.
  2. Die Soll-Zeilen in fullcheck.sh muessen genau einem bekannten Stand
     entsprechen (Repo main c144b79, Stand vor fullcheck-bak-cleanup-v1,
     Stand nach fullcheck-bak-cleanup-v1, Pi-Stand BND-Prepper 26.12.2026)
     oder bereits dem neuen Soll.
     Fremder oder gemischter Stand: Abbruch rc 2, nichts geaendert, kein Backup.
  3. Backup nach /home/fmg/prepper-patch-backups/fullcheck-hashes-v3-<zeit>/fullcheck.sh,
     atomares Schreiben, bash -n, Nachpruefung. Bei Fehler bitgenaues Zurueckspielen.
  4. Idempotent: zweiter Lauf meldet fullcheck_changes=0 und legt kein Backup an.
  Kein Neustart, nur fullcheck.sh wird geaendert.

Aufruf: sudo python3 apply-fullcheck-hashes-v3.py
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

MARKER = "fullcheck-hashes-v3"
FC_PATH = os.environ.get("FCH_FULLCHECK", "/home/fmg/fullcheck.sh")
APP_DIR = os.environ.get("FCH_APP", "/home/fmg/prepper-dashboard")
BACKUP_BASE = os.environ.get("FCH_BACKUP_BASE", "/home/fmg/prepper-patch-backups")

# Verifizierter Live-Stand 26.12.2026 (volle SHA256, Groesse)
LIVE = {
    "dashboard.py": ("ba781791cb3cb0e4dba3ac9f3a1f732a3668c930caa2748993119e19fc1d5d09", 1806096),
    "lage_pages.py": ("7faa22bf8c58f6b5", 232592),  # Pi-Live 26.12.2026: sha16 + Groesse
    "pushover_push.py": ("513b76ba2af5cfb1c72c63c57cc3d596adf44d5cd62d3f9bc118ffd4071447e3", 16486),
    "zusatzinfo.py": ("52b3c988f3dd2fc5c7dea67e129853c80c285db368ea0f99a2d30a937e9e5326", 52311),
    "mesh_settings.py": ("bcd0e37024af98a7f4ef5751f814457f2a639886946c15260ce9ea6d090c9dfc", 59620),
}

DLR = "$"
NEW = {
    "DASH_SHA": 'DASH_SHA16="ba781791cb3cb0e4"',
    "DASH_BYTES": 'DASH_BYTES="' + DLR + '{FC_DASH_BYTES:-1806096}"',
    "LAGE_SHA": 'LAGE_SHA16="' + DLR + '{FC_LAGE_SHA16:-7faa22bf8c58f6b5}"',
    "LAGE_BYTES": 'LAGE_BYTES="' + DLR + '{FC_LAGE_BYTES:-232592}"',
    "PUSH_SHA": 'PUSH_SHA16="' + DLR + '{FC_PUSH_SHA16:-513b76ba2af5cfb1}"',
    "PUSH_BYTES": 'PUSH_BYTES="' + DLR + '{FC_PUSH_BYTES:-16486}"',
    "ZUS_SHA": 'ZUS_SHA16="' + DLR + '{FC_ZUS_SHA16:-52b3c988f3dd2fc5}"',
    "ZUS_BYTES": 'ZUS_BYTES="' + DLR + '{FC_ZUS_BYTES:-52311}"',
}
OLD_COMMON = {
    "LAGE_SHA": 'LAGE_SHA16="' + DLR + '{FC_LAGE_SHA16:-ff97d41943ccbdec}"',
    "LAGE_BYTES": 'LAGE_BYTES="' + DLR + '{FC_LAGE_BYTES:-232509}"',
    "PUSH_SHA": 'PUSH_SHA16="' + DLR + '{FC_PUSH_SHA16:-4722cfe083bf7e55}"',
    "PUSH_BYTES": 'PUSH_BYTES="' + DLR + '{FC_PUSH_BYTES:-12399}"',
    "ZUS_SHA": 'ZUS_SHA16="' + DLR + '{FC_ZUS_SHA16:-d2961566a0b30073}"',
    "ZUS_BYTES": 'ZUS_BYTES="' + DLR + '{FC_ZUS_BYTES:-51989}"',
}
KNOWN_BASES = {
    "repo-main-c144b79": dict(OLD_COMMON, DASH_SHA='DASH_SHA16="72e7d47f09dcb5f5"',
                              DASH_BYTES='DASH_BYTES="' + DLR + '{FC_DASH_BYTES:-1711906}"'),
    "vor-fullcheck-bak-cleanup-v1": dict(OLD_COMMON, DASH_SHA='DASH_SHA16="fa65e750c47c7776"',
                                         DASH_BYTES='DASH_BYTES="' + DLR + '{FC_DASH_BYTES:-1760973}"'),
    "nach-fullcheck-bak-cleanup-v1": dict(OLD_COMMON, DASH_SHA='DASH_SHA16="0dbb75f4cf7eed61"',
                                          DASH_BYTES='DASH_BYTES="' + DLR + '{FC_DASH_BYTES:-1770303}"'),
    "pi-bnd-prepper-20261226": {
        "DASH_SHA": 'DASH_SHA16="0dbb75f4cf7eed61"',
        "DASH_BYTES": 'DASH_BYTES="' + DLR + '{FC_DASH_BYTES:-1770303}"',
        "LAGE_SHA": 'LAGE_SHA16="' + DLR + '{FC_LAGE_SHA16:-ff97d41943ccbdec}"',
        "LAGE_BYTES": 'LAGE_BYTES="' + DLR + '{FC_LAGE_BYTES:-232509}"',
        "PUSH_SHA": 'PUSH_SHA16="' + DLR + '{FC_PUSH_SHA16:-4722cfe083bf7e55}"',
        "PUSH_BYTES": 'PUSH_BYTES="' + DLR + '{FC_PUSH_BYTES:-12399}"',
        "ZUS_SHA": 'ZUS_SHA16="' + DLR + '{FC_ZUS_SHA16:-809d444c6a023e6f}"',
        "ZUS_BYTES": 'ZUS_BYTES="' + DLR + '{FC_ZUS_BYTES:-52185}"',
    },
}
NOTE = "# 26.12.2026 (fullcheck-hashes-v3): Soll = Live-Stand BND-Prepper nach mesh-settings-v1 (dashboard.py ba781791cb3cb0e4/1806096, lage_pages.py 7faa22bf8c58f6b5/232592, pushover_push.py 513b76ba2af5cfb1/16486, zusatzinfo.py 52b3c988f3dd2fc5/52311)."
KEYS = ("DASH_SHA", "DASH_BYTES", "LAGE_SHA", "LAGE_BYTES", "PUSH_SHA", "PUSH_BYTES", "ZUS_SHA", "ZUS_BYTES")
PREFIX = {
    "DASH_SHA": "DASH_SHA16=",
    "DASH_BYTES": "DASH_BYTES=",
    "LAGE_SHA": "LAGE_SHA16=",
    "LAGE_BYTES": "LAGE_BYTES=",
    "PUSH_SHA": "PUSH_SHA16=",
    "PUSH_BYTES": "PUSH_BYTES=",
    "ZUS_SHA": "ZUS_SHA16=",
    "ZUS_BYTES": "ZUS_BYTES=",
}


class Abort(Exception):
    def __init__(self, msg, rc=2):
        super().__init__(msg)
        self.rc = rc


def say(msg):
    print(msg, flush=True)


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
        if got[:len(want)] != want or gsz != size:
            bad.append("%s live %s/%d statt %s/%d" % (name, got[:16], gsz, want[:16], size))
    if bad:
        raise Abort("ABBRUCH (Live-Stand weicht ab): " + "; ".join(bad) + " (nichts geaendert)")
    say("Live-Stand geprueft: " + ", ".join("%s=%s" % (n, v[0][:16]) for n, v in LIVE.items()))


def split_lines(text):
    return text.splitlines(keepends=True)


def body_of(line):
    return line.rstrip("\r\n")


def find_key_lines(lines, key):
    pre = PREFIX[key]
    return [i for i, ln in enumerate(lines) if body_of(ln).startswith(pre)]


def analyse(text):
    lines = split_lines(text)
    current = {}
    for key in KEYS:
        idx = find_key_lines(lines, key)
        if len(idx) != 1:
            raise Abort("ABBRUCH (Fremdanker): %s kommt %d mal vor (nichts geaendert)" % (PREFIX[key], len(idx)))
        current[key] = body_of(lines[idx[0]])
    if all(current[k] == NEW[k] for k in KEYS):
        return "neu", lines
    matches = [name for name, base in KNOWN_BASES.items() if all(current[k] == base[k] for k in KEYS)]
    if len(matches) != 1:
        detail = ", ".join("%s ist %s" % (PREFIX[k].rstrip("="), current[k]) for k in KEYS)
        raise Abort("ABBRUCH (Fremdanker): Soll-Zeilen entsprechen keinem bekannten Stand: " + detail + " (nichts geaendert)")
    return matches[0], lines


def build_new(lines, state):
    base = KNOWN_BASES[state]
    out = []
    for ln in lines:
        b = body_of(ln)
        nl = ln[len(b):]
        replaced = False
        for key in KEYS:
            if b == base[key]:
                if key == "DASH_SHA" and NOTE not in "".join(lines):
                    out.append(NOTE + (nl or "\n"))
                out.append(NEW[key] + nl)
                replaced = True
                break
        if not replaced:
            out.append(ln)
    new_text = "".join(out)
    st, _ = analyse(new_text)
    if st != "neu":
        raise Abort("ABBRUCH: Ergebnis nicht im neuen Soll-Stand (nichts geaendert)")
    return new_text


def bash_n(path):
    r = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
    return r.returncode == 0, (r.stderr or "").strip()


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
        state, lines = analyse(text)
        if state == "neu":
            ok, err = bash_n(FC_PATH)
            if not ok:
                raise Abort("FEHLER: bash -n fullcheck.sh: " + err, 1)
            say("OK %s: fullcheck_changes=0, zustand=bereits-aktuell, backup=keins" % MARKER)
            return 0
        new_text = build_new(lines, state)
        ok, err = bash_n_text(new_text)
        if not ok:
            raise Abort("ABBRUCH: bash -n der neuen fullcheck.sh fehlgeschlagen: " + err + " (nichts geaendert)")
        st = os.stat(FC_PATH)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(BACKUP_BASE, "%s-%s" % (MARKER, ts))
        os.makedirs(bdir, exist_ok=True)
        bpath = os.path.join(bdir, "fullcheck.sh")
        shutil.copy2(FC_PATH, bpath)
        if sha256_file(bpath) != hashlib.sha256(orig).hexdigest():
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
            st2, _ = analyse(new_text)
            if st2 != "neu":
                raise RuntimeError("Nachpruefung: Soll-Stand nicht neu")
        except Exception as exc:
            shutil.copyfile(bpath, FC_PATH)
            os.chmod(FC_PATH, stat.S_IMODE(st.st_mode))
            with open(FC_PATH, "rb") as f:
                same = f.read() == orig
            say("FEHLER: %s; Rollback %s" % (exc, "bitgenau" if same else "FEHLGESCHLAGEN"))
            return 1
        changed = sum(1 for k in KEYS if KNOWN_BASES[state][k] != NEW[k])
        say("OK %s: fullcheck_changes=%d, basis=%s, bash_n=ok, backup=%s" % (MARKER, changed, state, bdir))
        return 0
    except Abort as exc:
        say(str(exc))
        return exc.rc
    except Exception as exc:
        say("FEHLER: %s: %s" % (type(exc).__name__, exc))
        return 1


def bash_n_text(text):
    fd, tmp = tempfile.mkstemp(prefix="fch-syntax-", suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return bash_n(tmp)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


if __name__ == "__main__":
    sys.exit(main())
