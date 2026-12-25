#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-fullcheck-bak-cleanup-v1.py  (Marker fullcheck-bak-cleanup-v1)

Teil A: /home/fmg/fullcheck.sh
  Soll fuer dashboard.py anker-geprueft aktualisieren:
    DASH_SHA16="fa65e750c47c7776"              -> DASH_SHA16="0dbb75f4cf7eed61"
    DASH_BYTES="${FC_DASH_BYTES:-1760973}"      -> DASH_BYTES="${FC_DASH_BYTES:-1770303}"
  Neuer Soll belegt durch fullcheck.sh live am 25.12.2026 und durch
  Frankenland90/kaeswasser-lage-monitor main nach Merge von sync-live-wetter-20261225.
  Bereits neuer Soll: idempotent, 0 Aenderungen.
  Weder alter noch neuer Soll eindeutig: Abbruch vor jeder Aenderung.
  Backup: /home/fmg/prepper-patch-backups/fullcheck-bak-cleanup-v1-<zeit>/fullcheck.sh
  Danach bash -n; bei Fehler Rueckspielen aus dem Backup.

Teil B: alte .bak-Dateien in /home/fmg/prepper-dashboard
  Gleiche Muster wie fullcheck.sh (Zaehlung NBAK):
    "$APP"/*.bak   "$APP"/*.bak-*   "$APP"/tools/*.bak-*
  Nur regulaere Dateien, keine Symlinks, keine Verzeichnisse.
  Je logischer Basisdatei bleiben die 3 neuesten (mtime, bei Gleichstand Name).
  Aeltere ueberzaehlige werden geloescht.

Kein Neustart von prepper-dashboard oder anderen Diensten.

Aufruf:
  sudo python3 apply-fullcheck-bak-cleanup-v1.py
  sudo python3 apply-fullcheck-bak-cleanup-v1.py --dry-run
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import time

MARKER = "fullcheck-bak-cleanup-v1"
DEFAULT_FC = "/home/fmg/fullcheck.sh"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"

OLD_SHA_LINE = 'DASH_SHA16="fa65e750c47c7776"'
NEW_SHA_LINE = 'DASH_SHA16="0dbb75f4cf7eed61"'
OLD_BYTES_LINE = 'DASH_BYTES="' + "$" + '{FC_DASH_BYTES:-1760973}"'
NEW_BYTES_LINE = 'DASH_BYTES="' + "$" + '{FC_DASH_BYTES:-1770303}"'
NOTE_LINE = "# 25.12.2026 (fullcheck-bak-cleanup-v1): Soll fuer dashboard.py = Merge-Stand sync-live-wetter-20261225 / 25.12.2026 (0dbb75f4cf7eed61/1770303)."

KEEP = 3
PROTECTED_DIR_NAMES = {".git", "venv", "secrets", "certs"}
PROTECTED_REL_PREFIXES = ("static/drohnen-tiles",)


class Abort(Exception):
    pass


def _say(msg: str) -> None:
    try:
        print(msg)
    except Exception:
        pass


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return fh.read()


def _count_line(text: str, line: str) -> int:
    n = 0
    for raw in text.splitlines():
        if raw == line:
            n += 1
    return n


def _plan_fullcheck(text: str):
    """Return (new_text, changes, state). state is 'old', 'new' or raises Abort."""
    old_sha = _count_line(text, OLD_SHA_LINE)
    new_sha = _count_line(text, NEW_SHA_LINE)
    old_by = _count_line(text, OLD_BYTES_LINE)
    new_by = _count_line(text, NEW_BYTES_LINE)
    loose_old = text.count("fa65e750c47c7776")
    loose_new = text.count("0dbb75f4cf7eed61")

    if old_sha == 1 and old_by == 1 and new_sha == 0 and new_by == 0:
        lines = text.splitlines(keepends=True)
        out = []
        inserted_note = False
        for raw in lines:
            body = raw[:-1] if raw.endswith("\n") else raw
            nl = "\n" if raw.endswith("\n") else ""
            if body == OLD_SHA_LINE:
                if not inserted_note and NOTE_LINE not in text:
                    out.append(NOTE_LINE + nl)
                    inserted_note = True
                out.append(NEW_SHA_LINE + nl)
            elif body == OLD_BYTES_LINE:
                out.append(NEW_BYTES_LINE + nl)
            else:
                out.append(raw)
        new_text = "".join(out)
        if _count_line(new_text, NEW_SHA_LINE) != 1 or _count_line(new_text, NEW_BYTES_LINE) != 1:
            raise Abort("ABBRUCH: Ersetzung der Soll-Zeilen nicht eindeutig, nichts geaendert.")
        if _count_line(new_text, OLD_SHA_LINE) != 0 or _count_line(new_text, OLD_BYTES_LINE) != 0:
            raise Abort("ABBRUCH: alter Soll nach Ersetzung noch vorhanden, nichts geaendert.")
        return new_text, 1, "old"

    if new_sha == 1 and new_by == 1 and old_sha == 0 and old_by == 0:
        return text, 0, "new"

    raise Abort(
        "ABBRUCH: Soll-Anker in fullcheck.sh nicht eindeutig. "
        "alt_sha_zeile=%d alt_bytes_zeile=%d neu_sha_zeile=%d neu_bytes_zeile=%d "
        "alt_hash_vorkommen=%d neu_hash_vorkommen=%d. Nichts geaendert."
        % (old_sha, old_by, new_sha, new_by, loose_old, loose_new)
    )


def _bash_n(path: str):
    try:
        proc = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
        return proc.returncode, (proc.stderr or proc.stdout or "").strip()
    except Exception as exc:
        return 1, str(exc)


def _copy_meta(src_stat, dst: str) -> None:
    try:
        os.chmod(dst, stat.S_IMODE(src_stat.st_mode))
    except Exception:
        pass
    try:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            os.chown(dst, src_stat.st_uid, src_stat.st_gid)
    except Exception:
        pass


def _atomic_write(path: str, text: str, src_stat) -> None:
    tmp = path + ".tmp-" + MARKER
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _copy_meta(src_stat, tmp)
        os.replace(tmp, path)
        _copy_meta(src_stat, path)
    finally:
        try:
            if os.path.lexists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _backup_fullcheck(fc_path: str, backup_base: str, src_stat) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_base, MARKER + "-" + stamp)
    n = 0
    while os.path.exists(bdir):
        n += 1
        bdir = os.path.join(backup_base, MARKER + "-" + stamp + "-" + str(n))
    os.makedirs(bdir, mode=0o755, exist_ok=False)
    dst = os.path.join(bdir, "fullcheck.sh")
    shutil.copy2(fc_path, dst)
    _copy_meta(src_stat, dst)
    if not os.path.isfile(dst):
        raise Abort("ABBRUCH: Backup von fullcheck.sh fehlt, nichts geaendert.")
    with open(fc_path, "rb") as a, open(dst, "rb") as b:
        if a.read() != b.read():
            raise Abort("ABBRUCH: Backup von fullcheck.sh nicht bitgleich, nichts geaendert.")
    return dst


def _restore(backup_path: str, fc_path: str, src_stat) -> None:
    shutil.copy2(backup_path, fc_path)
    _copy_meta(src_stat, fc_path)


def apply_fullcheck(fc_path: str, backup_base: str, dry_run: bool):
    if not os.path.isfile(fc_path) or os.path.islink(fc_path):
        raise Abort("ABBRUCH: fullcheck.sh fehlt oder ist kein regulaeres File: " + fc_path)
    src_stat = os.stat(fc_path)
    text = _read_text(fc_path)
    new_text, changes, state = _plan_fullcheck(text)
    if dry_run:
        _say("DRY fullcheck: zustand=%s geplante_aenderungen=%d" % (state, changes))
        return changes, "(dry-run)", state
    if changes == 0:
        rc, err = _bash_n(fc_path)
        if rc != 0:
            raise Abort("ABBRUCH: bash -n fullcheck.sh fehlgeschlagen, Datei unveraendert: " + err)
        return 0, "(unveraendert)", state
    backup_path = _backup_fullcheck(fc_path, backup_base, src_stat)
    try:
        _atomic_write(fc_path, new_text, src_stat)
        rc, err = _bash_n(fc_path)
        if rc != 0:
            _restore(backup_path, fc_path, src_stat)
            raise Abort("ABBRUCH: bash -n nach Schreiben fehlgeschlagen, Backup zurueckgespielt: " + err)
        written = _read_text(fc_path)
        if _count_line(written, NEW_SHA_LINE) != 1 or _count_line(written, NEW_BYTES_LINE) != 1:
            _restore(backup_path, fc_path, src_stat)
            raise Abort("ABBRUCH: Soll nach Schreiben nicht wie erwartet, Backup zurueckgespielt.")
        st2 = os.stat(fc_path)
        if stat.S_IMODE(st2.st_mode) != stat.S_IMODE(src_stat.st_mode):
            _copy_meta(src_stat, fc_path)
        return changes, os.path.dirname(backup_path), state
    except Abort:
        raise
    except Exception as exc:
        try:
            if os.path.isfile(backup_path):
                _restore(backup_path, fc_path, src_stat)
        except Exception as exc2:
            raise Abort("ABBRUCH: Schreiben fehlgeschlagen und Rueckspielen fehlgeschlagen: %s / %s" % (exc, exc2))
        raise Abort("ABBRUCH: Schreiben fehlgeschlagen, Backup zurueckgespielt: " + str(exc))


def _is_protected(app: str, path: str) -> bool:
    try:
        rel = os.path.relpath(path, app)
    except Exception:
        return True
    if rel.startswith(".."):
        return True
    parts = rel.split(os.sep)
    if any(p in PROTECTED_DIR_NAMES for p in parts):
        return True
    rel_posix = rel.replace(os.sep, "/")
    for pref in PROTECTED_REL_PREFIXES:
        if rel_posix == pref or rel_posix.startswith(pref + "/"):
            return True
    base = os.path.basename(path)
    if base == "config.py" or base.startswith("config.py."):
        return True
    if ".db" in base:
        return True
    return False


def _logical_base(name: str) -> str:
    m = re.match(r"^(?P<stem>.+)\.bak(?:$|[-.].*)", name)
    if not m:
        return name
    stem = m.group("stem")
    m2 = re.match(r"^(?P<core>.+)\.(?P<day>\d{8})(?:[-_.T]?\d{4,6})?$", stem)
    if m2:
        return m2.group("core")
    return stem


def _glob_bak(app: str):
    """Same globs as fullcheck.sh: APP/*.bak, APP/*.bak-*, APP/tools/*.bak-*."""
    import glob as globmod
    found = []
    patterns = [
        os.path.join(app, "*.bak"),
        os.path.join(app, "*.bak-*"),
        os.path.join(app, "tools", "*.bak-*"),
    ]
    seen = set()
    for pat in patterns:
        try:
            hits = globmod.glob(pat)
        except Exception:
            hits = []
        for hit in hits:
            if hit in seen:
                continue
            seen.add(hit)
            found.append(hit)
    return found


def _inside_app(app_real: str, path: str) -> bool:
    try:
        parent = os.path.realpath(os.path.dirname(path))
        return parent == app_real or parent.startswith(app_real + os.sep)
    except Exception:
        return False


def plan_bak(app: str):
    if not os.path.isdir(app) or os.path.islink(app):
        raise Abort("ABBRUCH: Projektordner fehlt oder ist Symlink: " + app)
    app_real = os.path.realpath(app)
    candidates = []
    skipped = []
    for path in _glob_bak(app):
        try:
            st = os.lstat(path)
        except Exception:
            skipped.append(path)
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            skipped.append(path)
            continue
        if not _inside_app(app_real, path):
            skipped.append(path)
            continue
        if _is_protected(app_real, path):
            skipped.append(path)
            continue
        # tools must be a real directory, not a symlink out of the project
        parent = os.path.dirname(path)
        if os.path.islink(parent):
            skipped.append(path)
            continue
        candidates.append((path, st))

    groups = {}
    for path, st in candidates:
        key = (os.path.dirname(path), _logical_base(os.path.basename(path)))
        groups.setdefault(key, []).append((path, st))

    delete = []
    kept = 0
    overview = []
    for key in sorted(groups):
        items = groups[key]
        items.sort(key=lambda it: (it[1].st_mtime, os.path.basename(it[0])), reverse=True)
        keep_items = items[:KEEP]
        drop_items = items[KEEP:]
        kept += len(keep_items)
        if drop_items:
            overview.append((key[0], key[1], len(items), len(keep_items), len(drop_items), [os.path.basename(p) for p, _s in drop_items]))
            delete.extend(drop_items)
    return {
        "before": len(candidates),
        "kept": kept,
        "delete": delete,
        "overview": overview,
        "skipped": skipped,
    }


def apply_bak(app: str, dry_run: bool):
    plan = plan_bak(app)
    deleted = 0
    freed = 0
    if not dry_run:
        for path, st in plan["delete"]:
            try:
                st2 = os.lstat(path)
                if stat.S_ISLNK(st2.st_mode) or not stat.S_ISREG(st2.st_mode):
                    continue
                os.unlink(path)
                deleted += 1
                freed += st2.st_size
            except FileNotFoundError:
                continue
            except Exception as exc:
                raise Abort("ABBRUCH beim Loeschen von %s: %s (bereits geloescht: %d)" % (path, exc, deleted))
    else:
        deleted = len(plan["delete"])
        for _path, st in plan["delete"]:
            freed += st.st_size
    plan["deleted"] = deleted
    plan["freed"] = freed
    return plan


def _print_overview(plan, dry_run: bool) -> None:
    tag = "DRY" if dry_run else "LOESCHEN"
    for directory, base, total, keep_n, drop_n, names in plan["overview"]:
        _say("%s %s/%s: %d bak, behalten %d, entfernen %d" % (tag, directory, base, total, keep_n, drop_n))


def main(argv) -> int:
    dry_run = False
    try:
        args = list(argv[1:])
        if "--help" in args or "-h" in args:
            _say("Aufruf: sudo python3 apply-fullcheck-bak-cleanup-v1.py [--dry-run]")
            return 0
        unknown = [a for a in args if a != "--dry-run"]
        if unknown:
            _say("ABBRUCH: unbekannte Option: " + " ".join(unknown))
            return 2
        dry_run = "--dry-run" in args

        fc_path = os.environ.get("FC_BAK_FULLCHECK", DEFAULT_FC)
        app = os.environ.get("FC_BAK_APP", DEFAULT_APP)
        backup_base = os.environ.get("FC_BAK_BACKUP_BASE", DEFAULT_BACKUP_BASE)

        # Teil A zuerst planen. Bei fremdem Anker wird auch Teil B nicht ausgefuehrt.
        if not os.path.isfile(fc_path) or os.path.islink(fc_path):
            raise Abort("ABBRUCH: fullcheck.sh fehlt oder ist kein regulaeres File: " + fc_path)
        _plan_fullcheck(_read_text(fc_path))
        plan_bak(app)

        changes, backup, _state = apply_fullcheck(fc_path, backup_base, dry_run)
        try:
            bak = apply_bak(app, dry_run)
        except Abort:
            raise
        except Exception as exc:
            raise Abort("ABBRUCH in Teil B: " + str(exc))

        _print_overview(bak, dry_run)
        freed_mb = bak["freed"] / (1024.0 * 1024.0)
        prefix = "DRY" if dry_run else "OK"
        _say(
            "%s fullcheck-bak-cleanup-v1: fullcheck_changes=%d, bak_before=%d, bak_kept=%d, bak_deleted=%d, freed_mb=%.2f, backup=%s"
            % (prefix, changes, bak["before"], bak["kept"], bak["deleted"], freed_mb, backup)
        )
        return 0
    except Abort as exc:
        _say(str(exc))
        return 1
    except Exception as exc:
        _say("ABBRUCH: unerwarteter Fehler: " + str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
