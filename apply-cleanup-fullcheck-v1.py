#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-cleanup-fullcheck-v1.py fuer BND-Prepper.

Aktualisiert /home/fmg/fullcheck.sh auf 2.14 und verschiebt alte apply-*.py
direkt aus /home/fmg in das Backup. Keine Projektdateien, keine .bak-Dateien,
kein Neustart von Diensten. Idempotent.
Aufruf: sudo python3 apply-cleanup-fullcheck-v1.py
"""
from __future__ import annotations

import datetime
import fcntl
import os
import pwd
import grp
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import hashlib

sys.dont_write_bytecode = True

PATCH = "cleanup-fullcheck-v1"
HOME = "/home/fmg"
BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
BASE_SHA = "0ecb14778f2989bd497d58bd40298ea509f7cb32eaee5cd05d774545d9c4f76f"
TARGET_SHA = "01abfd164f26e75adfb131a0d2d1448357bb928221cac94a5f28e1e821aaed81"
EDITS = [('FC_VERSION="2.13"\n', 'FC_VERSION="2.14"\n'), ('LAGE_SHA16="${FC_LAGE_SHA16:-dd90f2399f662578}"\nLAGE_BYTES="${FC_LAGE_BYTES:-245084}"', 'LAGE_SHA16="${FC_LAGE_SHA16:-f01e3de56f415e5d}"\nLAGE_BYTES="${FC_LAGE_BYTES:-259793}"'), ('ZUS_SHA16="${FC_ZUS_SHA16:-52b3c988f3dd2fc5}"\nZUS_BYTES="${FC_ZUS_BYTES:-52311}"', 'ZUS_SHA16="${FC_ZUS_SHA16:-f892ac7d18082a54}"\nZUS_BYTES="${FC_ZUS_BYTES:-52510}"'), ('WMOS_SHA16="${FC_WMOS_SHA16:-da3f875fd199c764}"\nWMOS_BYTES="${FC_WMOS_BYTES:-242616}"\nSPAGE_SHA16="${FC_SPAGE_SHA16:-7f8930c702f20c5c}"\nSPAGE_BYTES="${FC_SPAGE_BYTES:-142238}"', 'WMOS_SHA16="${FC_WMOS_SHA16:-62881e1e5c446b3b}"\nWMOS_BYTES="${FC_WMOS_BYTES:-247749}"\nSPAGE_SHA16="${FC_SPAGE_SHA16:-81ce0afe58b8cb78}"\nSPAGE_BYTES="${FC_SPAGE_BYTES:-169583}"'), ('# ================================================================ 15) System-Update-Button & Service', '# === BEGIN cleanup-fullcheck-v1 ===\n# fullcheck 2.14: QRG-Autosync und ALFA-Reboot-Fix. Strikt nur lesend.\ncheck_214() {\n  local a e f h\n  if have systemctl; then\n    a="$(timeout 10 systemctl is-active qrg-autosync.service 2>/dev/null || true)"\n    if [[ "$a" == "active" ]]; then ok "qrg-autosync.service" "active"\n    else warn "qrg-autosync.service" "Status: ${a:-unbekannt}" "systemctl status qrg-autosync.service pruefen."; fi\n\n    a="$(timeout 10 systemctl is-active prepper-alfa-shutdown.service 2>/dev/null || true)"\n    e="$(timeout 10 systemctl is-enabled prepper-alfa-shutdown.service 2>/dev/null || true)"\n    if [[ "$a" == "active" && "$e" == "enabled" ]]; then ok "prepper-alfa-shutdown.service" "active & enabled"\n    else warn "prepper-alfa-shutdown.service" "active=${a:-unbekannt}, enabled=${e:-unbekannt}" "systemctl status prepper-alfa-shutdown.service pruefen."; fi\n  else\n    skip "qrg-autosync.service" "systemctl fehlt"\n    skip "prepper-alfa-shutdown.service" "systemctl fehlt"\n  fi\n\n  f="$APP/tbeam_qrg_sync.py"\n  if [[ -f "$f" && -r "$f" ]]; then\n    h="$(sha16_of "$f" || true)"\n    ok "tbeam_qrg_sync.py" "vorhanden"\n    info "tbeam_qrg_sync.py sha16" "${h:-nicht ermittelbar} (Referenz 29.12.2026: c8af5b57710a3b43)"\n  else\n    warn "tbeam_qrg_sync.py" "fehlt oder nicht lesbar ($f)" "QRG-Autosync-Installation pruefen."\n  fi\n\n  f="${FC_MT76_CONF:-/etc/modprobe.d/mt76_usb.conf}"\n  if [[ -f "$f" && -r "$f" ]]; then\n    h="$(awk \'\n      {\n        sub(/#.*/, "")\n        name = $2\n        gsub(/-/, "_", name)\n        if ($1 == "options" && name == "mt76_usb")\n          for (i = 3; i <= NF; i++)\n            if ($i ~ /^disable_usb_sg=/) v = substr($i, 16)\n      }\n      END { if (v == "1") print "yes"; else print "no" }\n    \' "$f" 2>/dev/null || true)"\n    if [[ "$h" == "yes" ]]; then ok "mt76_usb.conf" "options mt76_usb disable_usb_sg=1"\n    else warn "mt76_usb.conf" "disable_usb_sg=1 nicht gesetzt ($f)" "Inhalt von $f pruefen."; fi\n  else\n    warn "mt76_usb.conf" "fehlt oder nicht lesbar ($f)" "ALFA-Reboot-Fix pruefen."\n  fi\n  return 0\n}\ncheck_214\n# === END cleanup-fullcheck-v1 ===\n\n# ================================================================ 15) System-Update-Button & Service')]

LIVE = {
    "lage_pages.py": ("f01e3de56f415e5d", 259793),
    "zusatzinfo.py": ("f892ac7d18082a54", 52510),
    "wetter_mos.py": ("62881e1e5c446b3b", 247749),
    "sonde_page.py": ("81ce0afe58b8cb78", 169583),
}


class Abort(Exception):
    pass


def digest(data):
    try:
        return hashlib.sha256(data).hexdigest()
    except Exception as exc:
        raise Abort("Pruefsumme nicht berechenbar: %s" % exc)


def read_regular(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Abort("Keine regulaere Datei: %s" % path)
            return f.read()
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Datei nicht lesbar: %s: %s" % (path, exc))


def ids():
    try:
        return pwd.getpwnam("fmg").pw_uid, grp.getgrnam("fmg").gr_gid
    except Exception as exc:
        raise Abort("Benutzer/Gruppe fmg nicht gefunden: %s" % exc)


def syntax(data):
    try:
        r = subprocess.run(["bash", "-n"], input=data, capture_output=True, timeout=30)
        if r.returncode != 0:
            raise Abort("bash -n fehlgeschlagen: " + r.stderr.decode("utf-8", "replace").strip())
    except Abort:
        raise
    except Exception as exc:
        raise Abort("bash -n nicht ausfuehrbar: %s" % exc)


def check_installed(path):
    try:
        r = subprocess.run(["bash", "-n", path], capture_output=True, timeout=30)
        if r.returncode != 0:
            raise Abort("bash -n %s fehlgeschlagen: %s" % (path, r.stderr.decode("utf-8", "replace").strip()))
        if digest(read_regular(path)) != TARGET_SHA:
            raise Abort("Installierte fullcheck.sh weicht vom Ziel ab")
        st = os.lstat(path)
        uid, gid = ids()
        if stat.S_IMODE(st.st_mode) != 0o755 or (st.st_uid, st.st_gid) != (uid, gid):
            raise Abort("Rechte oder Besitzer von fullcheck.sh stimmen nicht")
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Nachpruefung fehlgeschlagen: %s" % exc)


def atomic_write(path, data, mode, uid, gid):
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".cleanup-fullcheck-", dir=os.path.dirname(path))
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchown(f.fileno(), uid, gid)
            os.fchmod(f.fileno(), mode)
        os.replace(tmp, path)
        tmp = None
    except Exception as exc:
        raise Abort("Schreiben fehlgeschlagen: %s: %s" % (path, exc))
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def dashboard_active():
    try:
        r = subprocess.run(["systemctl", "is-active", "prepper-dashboard.service"],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() or "unbekannt"
    except Exception as exc:
        return "unbekannt (%s)" % exc


def ensure_dir(path, uid, gid):
    try:
        if not os.path.lexists(path):
            os.mkdir(path, 0o755)
            os.chown(path, uid, gid)
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode):
            raise Abort("Kein sicheres Verzeichnis: %s" % path)
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Verzeichnis nicht nutzbar: %s: %s" % (path, exc))


def save_copy(dest, data, st):
    try:
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchown(f.fileno(), st.st_uid, st.st_gid)
            os.fchmod(f.fileno(), stat.S_IMODE(st.st_mode))
        os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
        if digest(read_regular(dest)) != digest(data):
            raise Abort("Backup nicht bitgleich: %s" % dest)
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Backup fehlgeschlagen: %s: %s" % (dest, exc))


def usage_text():
    """Sammelt Verweise aus Autostart, Cron und laufenden Prozessen."""
    try:
        chunks = []
        roots = [
            "/etc/systemd/system", "/etc/cron.d", "/etc/cron.hourly",
            "/etc/cron.daily", "/etc/cron.weekly", "/etc/cron.monthly",
            "/etc/crontab", "/etc/rc.local", "/var/spool/cron",
            os.path.join(HOME, ".config/systemd/user"),
            os.path.join(HOME, ".bashrc"), os.path.join(HOME, ".profile"),
        ]
        for root in roots:
            try:
                if os.path.isdir(root):
                    for d, dirs, files in os.walk(root):
                        for name in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
                            p = os.path.join(d, name)
                            try:
                                if os.path.islink(p):
                                    chunks.append(os.readlink(p))
                                if os.path.isfile(p) and os.path.getsize(p) <= 2_000_000:
                                    with open(p, "rb") as f:
                                        chunks.append(f.read().decode("utf-8", "replace"))
                            except FileNotFoundError:
                                continue
                elif os.path.isfile(root):
                    with open(root, "rb") as f:
                        chunks.append(f.read().decode("utf-8", "replace"))
            except Exception as exc:
                raise Abort("Pruefung auf noch verwendete Apply-Skripte fehlgeschlagen: %s: %s" % (root, exc))

        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == os.getpid():
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    raw = f.read()
                if not raw:
                    continue
                cmd = raw.replace(b"\0", b" ").replace(bytes([0]), b" ").decode("utf-8", "replace")
                chunks.append(cmd)
                try:
                    cwd = os.readlink("/proc/%s/cwd" % pid)
                except OSError:
                    cwd = ""
                if cwd == HOME:
                    chunks.append(cmd)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError as exc:
                raise Abort("Prozesse nicht pruefbar: %s" % exc)
        return "\n".join(chunks).replace("\\n", "\n")
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Pruefung auf verwendete Apply-Skripte fehlgeschlagen: %s" % exc)


def candidates(self_path):
    try:
        used = usage_text()
        result, skipped = [], []
        for name in sorted(os.listdir(HOME)):
            if not re.fullmatch(r"apply-.+\.py", name):
                continue
            path = os.path.join(HOME, name)
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                skipped.append(name)
                continue
            if path == self_path or name == "apply-cleanup-fullcheck-v1.py":
                continue
            if re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_.-])", used):
                skipped.append(name)
                continue
            result.append(name)
        return result, skipped
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Apply-Skripte nicht ermittelbar: %s" % exc)


def new_backup_dir(uid, gid):
    try:
        ensure_dir(BACKUP_ROOT, uid, gid)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        base = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH, ts))
        n = 0
        while True:
            path = base if n == 0 else "%s-%d" % (base, n)
            try:
                os.mkdir(path, 0o755)
                os.chown(path, uid, gid)
                return path
            except FileExistsError:
                n += 1
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Backup-Verzeichnis nicht anlegbar: %s" % exc)


def previous_backup():
    try:
        if not os.path.isdir(BACKUP_ROOT) or os.path.islink(BACKUP_ROOT):
            return "keins"
        found = []
        for name in sorted(os.listdir(BACKUP_ROOT)):
            if name.startswith(PATCH + "-"):
                d = os.path.join(BACKUP_ROOT, name)
                p = os.path.join(d, "fullcheck.sh")
                if not os.path.islink(d) and os.path.isfile(p) and not os.path.islink(p):
                    if digest(read_regular(p)) in (BASE_SHA,):
                        found.append(d)
        return found[-1] if found else "keins"
    except Exception as exc:
        raise Abort("Vorhandene Backups nicht pruefbar: %s" % exc)


def archive(name, bdir, uid, gid):
    home_fd = None
    try:
        home_fd = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=home_fd)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise Abort("Keine regulaere Datei: %s" % name)
            data = f.read()
        adir = os.path.join(bdir, "apply-scripts")
        ensure_dir(adir, uid, gid)
        dest = os.path.join(adir, name)
        save_copy(dest, data, st)
        now = os.stat(name, dir_fd=home_fd, follow_symlinks=False)
        if (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns, now.st_ctime_ns) != (
                st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns):
            raise Abort("Datei hat sich waehrend des Aufraeumens geaendert: %s" % name)
        os.unlink(name, dir_fd=home_fd)
    except Abort:
        raise
    except Exception as exc:
        raise Abort("Aufraeumen fehlgeschlagen: %s: %s" % (name, exc))
    finally:
        if home_fd is not None:
            try:
                os.close(home_fd)
            except OSError:
                pass


def run():
    path = os.path.join(HOME, "fullcheck.sh")
    bdir = None
    moved = []
    try:
        if os.geteuid() != 0:
            raise Abort("Bitte mit sudo ausfuehren")
        if socket.gethostname().split(".")[0].lower() != "bnd-prepper":
            raise Abort("Dieses Skript ist nur fuer BND-Prepper")
        if os.path.islink(HOME) or not os.path.isdir(HOME):
            raise Abort("Home-Verzeichnis ungueltig: %s" % HOME)
        uid, gid = ids()

        orig = read_regular(path)
        original_stat = os.lstat(path)
        current = digest(orig)
        if current == BASE_SHA:
            text = orig.decode("utf-8")
            for old, new in EDITS:
                if text.count(old) != 1:
                    raise Abort("Patchstelle nicht eindeutig")
                text = text.replace(old, new, 1)
            target = text.encode("utf-8")
        elif current == TARGET_SHA:
            target = orig
        else:
            raise Abort("Fremdstand von fullcheck.sh: sha16=%s, erwartet %s oder %s"
                        % (current[:16], BASE_SHA[:16], TARGET_SHA[:16]))
        if digest(target) != TARGET_SHA:
            raise Abort("Erzeugte fullcheck.sh entspricht nicht dem Ziel")
        syntax(target)

        if current == BASE_SHA:
            for name, (want, size) in LIVE.items():
                data = read_regular(os.path.join(HOME, "prepper-dashboard", name))
                if digest(data)[:16] != want or len(data) != size:
                    raise Abort("Live-Stand von %s weicht ab: %s/%d, erwartet %s/%d"
                                % (name, digest(data)[:16], len(data), want, size))

        before = dashboard_active()
        if before != "active":
            raise Abort("prepper-dashboard.service ist nicht active (%s)" % before)

        self_path = os.path.abspath(__file__)
        todo, skipped = candidates(self_path)

        needs_meta = (stat.S_IMODE(original_stat.st_mode) != 0o755 or
                      (original_stat.st_uid, original_stat.st_gid) != (uid, gid))
        self_in_home = (os.path.dirname(self_path) == HOME and
                        os.path.basename(self_path) == "apply-cleanup-fullcheck-v1.py" and
                        not os.path.islink(self_path) and os.path.isfile(self_path))

        if current != TARGET_SHA or needs_meta or todo or self_in_home:
            bdir = new_backup_dir(uid, gid)
            save_copy(os.path.join(bdir, "fullcheck.sh"), orig, original_stat)

        if current != TARGET_SHA or needs_meta:
            try:
                if digest(read_regular(path)) != current:
                    raise Abort("fullcheck.sh wurde zwischenzeitlich geaendert")
                atomic_write(path, target, 0o755, uid, gid)
                check_installed(path)
                after = dashboard_active()
                if after != "active":
                    raise Abort("prepper-dashboard.service ist nicht mehr active (%s)" % after)
            except Exception as exc:
                try:
                    if os.path.exists(path) and not os.path.islink(path):
                        now = digest(read_regular(path))
                        if now not in (current, TARGET_SHA):
                            raise Abort("fullcheck.sh extern geaendert; Rollback nicht automatisch ausgefuehrt")
                    atomic_write(path, orig, stat.S_IMODE(original_stat.st_mode),
                                 original_stat.st_uid, original_stat.st_gid)
                    rollback = "bitgenau" if read_regular(path) == orig else "FEHLGESCHLAGEN"
                except Exception as rb:
                    rollback = "FEHLGESCHLAGEN (%s)" % rb
                raise Abort("%s; Rollback %s; Backup=%s" % (exc, rollback, bdir or "keins"))

        check_installed(path)
        after = dashboard_active()
        if after != "active":
            raise Abort("prepper-dashboard.service ist nicht active (%s); keine Apply-Skripte aufgeraeumt" % after)

        for name in todo:
            archive(name, bdir, uid, gid)
            moved.append(name)

        if self_in_home:
            name = os.path.basename(self_path)
            archive(name, bdir, uid, gid)
            moved.append(name)

        check_installed(path)
        after = dashboard_active()
        if after != "active":
            raise Abort("prepper-dashboard.service ist nicht active (%s)" % after)

        if skipped:
            print("HINWEIS: noch verwendet oder keine regulaere Datei, behalten: " + ", ".join(skipped),
                  file=sys.stderr)
        backup_text = bdir or previous_backup()
        print("OK %s: fullcheck=%s (2.14), aufgeraeumt=%d apply-*.py, backup=%s, "
              "bash_n=ok, prepper-dashboard=%s" %
              (PATCH, TARGET_SHA[:16], len(moved), backup_text, after))
        return 0
    except Exception as exc:
        print("FEHLER %s: %s; aufgeraeumt=%d; backup=%s" %
              (PATCH, exc, len(moved), bdir or "keins"), file=sys.stderr)
        return 1


def main():
    lock_fd = None
    try:
        # Sperre auf dem Home-Verzeichnis, ohne zusaetzliche Sperrdatei.
        lock_fd = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Abort("Ein weiterer cleanup-fullcheck-v1-Lauf ist aktiv")
        return run()
    except Exception as exc:
        print("FEHLER %s: %s" % (PATCH, exc), file=sys.stderr)
        return 1
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
