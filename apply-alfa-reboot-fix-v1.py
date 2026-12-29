#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-reboot-fix-v1.py

ALFA AWUS036ACM (0e8d:7612, MT7612U) fuer BND-Prepper:
  - mt76_usb disable_usb_sg=1
  - systemd-Hook entlaedt den ALFA-Treiber vor Reboot/Shutdown

Die Installation entlaedt keine Kernelmodule, startet keinen Dienst neu,
startet den Pi nicht neu und greift nicht auf USB-Hubs oder Laufwerke zu.
"""
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PATCH = "alfa-reboot-fix-v1"
ROOT = Path("/")
UNIT = "prepper-alfa-shutdown.service"
BACKUP_ROOT = "/home/fmg/prepper-patch-backups"
CONF_PATH = "/etc/modprobe.d/mt76_usb.conf"
SCRIPT_PATH = "/usr/local/sbin/prepper-alfa-shutdown"
UNIT_PATH = "/etc/systemd/system/prepper-alfa-shutdown.service"

CONF = """# ALFA AWUS036ACM (0e8d:7612, MT7612U) am Pi 4B: USB Scatter-Gather abschalten
# gegen Warmstart-Haenger auf USB 3.0 (prepper-alfa-reboot-fix-v1)
options mt76_usb disable_usb_sg=1
"""

SCRIPT = r"""#!/bin/bash
# prepper-alfa-reboot-fix-v1
# Beendet vor Reboot/Shutdown nur den ALFA-Scanner und den Treiber mt76x2u.
set +e
set +u
export PATH="/usr/sbin:/usr/bin:/sbin:/bin"
export LC_ALL=C

SECONDS=0

log() {
    timeout -k 0.2 0.5 logger -t prepper-alfa-shutdown "$1" >/dev/null 2>&1 || true
    return 0
}

finish() {
    exit 0
}
trap finish TERM INT HUP

run_step() {
    local limit="$1"
    shift
    local remaining=$((11 - SECONDS))
    local rc
    if [ "$remaining" -le 0 ]; then
        log "Zeitbudget erschoepft, uebersprungen: $*"
        return 1
    fi
    if [ "$limit" -gt "$remaining" ]; then
        limit="$remaining"
    fi
    timeout -k 0.5 "$limit" "$@" >/dev/null 2>&1
    rc=$?
    if [ "$rc" -ne 0 ]; then
        log "Schritt ohne Erfolg (rc=$rc): $*"
    fi
    return "$rc"
}

iface_driver() {
    local base="/sys/class/net/$1"
    local target=""
    if [ -L "$base/device/driver" ]; then
        target=$(readlink "$base/device/driver" 2>/dev/null) || target=""
    elif [ -L "$base/phy80211/device/driver" ]; then
        target=$(readlink "$base/phy80211/device/driver" 2>/dev/null) || target=""
    fi
    basename -- "$target"
    return 0
}

log "ALFA-Vorbereitung fuer Reboot/Shutdown gestartet"

run_step 5 systemctl stop prepper-alfa.service || true

if timeout -k 0.5 1 ip link show alfa_mon >/dev/null 2>&1; then
    driver=$(iface_driver alfa_mon) || driver=""
    if [ "$driver" = "mt76x2u" ]; then
        run_step 1 ip link set alfa_mon down || true
        run_step 1 iw dev alfa_mon del || true
    else
        log "alfa_mon uebersprungen: nicht an mt76x2u gebunden"
    fi
fi

for netpath in /sys/class/net/*; do
    [ -e "$netpath" ] || continue
    iface=$(basename -- "$netpath") || continue
    [ "$iface" = "alfa_mon" ] && continue
    driver=$(iface_driver "$iface") || driver=""
    if [ "$driver" = "mt76x2u" ]; then
        run_step 1 ip link set "$iface" down || true
    fi
done

sleep 0.5 || true

if [ -d /sys/module/mt76x2u ]; then
    run_step 3 modprobe -r mt76x2u || true
    sleep 0.5 || true

    remaining_deps=""
    for mod in mt76x2_common mt76x02_usb mt76x02_lib mt76_usb; do
        if [ -d "/sys/module/$mod" ]; then
            remaining_deps="$remaining_deps $mod"
        fi
    done
    if [ -n "$remaining_deps" ] && [ "$SECONDS" -lt 11 ]; then
        remaining=$((11 - SECONDS))
        [ "$remaining" -le 2 ] || remaining=2
        # Nur Namen aus der festen Liste oben.
        if ! timeout -k 0.5 "$remaining" modprobe -r $remaining_deps >/dev/null 2>&1; then
            log "Optionale ALFA-Abhaengigkeiten teilweise noch geladen"
        fi
    fi

    if [ -d /sys/module/mt76x2u ]; then
        log "mt76x2u konnte nicht entladen werden; Shutdown wird fortgesetzt"
    else
        log "mt76x2u entladen"
    fi
else
    log "mt76x2u ist nicht geladen"
fi

log "ALFA-Vorbereitung beendet"
exit 0
"""

SERVICE = """[Unit]
Description=Prepper ALFA (MT7612U) vor Reboot/Shutdown sauber entladen
DefaultDependencies=yes
After=network.target prepper-alfa.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=/usr/local/sbin/prepper-alfa-shutdown
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
"""

FILES = [
    ("modprobe", CONF_PATH, CONF, 0o644),
    ("script", SCRIPT_PATH, SCRIPT, 0o755),
    ("unit", UNIT_PATH, SERVICE, 0o644),
]


def p(path):
    try:
        return ROOT / path.lstrip("/")
    except Exception as exc:
        raise RuntimeError(f"Pfadfehler: {path}: {exc}") from exc


def run(args, check=True, timeout=20):
    try:
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        if ROOT == Path("/"):
            env["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
        cp = subprocess.run(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, timeout=timeout, env=env,
        )
        if check and cp.returncode != 0:
            detail = (cp.stderr or cp.stdout or "").strip()
            raise RuntimeError(f"{' '.join(args)} fehlgeschlagen (rc={cp.returncode}): {detail}")
        return cp
    except Exception as exc:
        raise RuntimeError(f"Befehlsfehler: {exc}") from exc


def sha(data):
    try:
        return hashlib.sha256(data).hexdigest()
    except Exception as exc:
        raise RuntimeError(f"Hashfehler: {exc}") from exc


def sync_dir(directory):
    try:
        fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except Exception as exc:
        raise RuntimeError(f"Verzeichnis konnte nicht synchronisiert werden: {directory}: {exc}") from exc


def atomic_write(path, data, mode, uid=0, gid=0):
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
        tmp = Path(name)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
            os.fchown(fh.fileno(), uid, gid)
            os.fchmod(fh.fileno(), mode)
        os.replace(tmp, path)
        tmp = None
        sync_dir(path.parent)
    except Exception as exc:
        raise RuntimeError(f"Schreiben fehlgeschlagen: {path}: {exc}") from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception as exc:
                print(f"HINWEIS: temporaere Datei {tmp} nicht entfernt: {exc}", file=sys.stderr)


def matches(path, data, mode):
    try:
        st = path.lstat()
        return (
            stat.S_ISREG(st.st_mode)
            and stat.S_IMODE(st.st_mode) == mode
            and st.st_uid == 0
            and st.st_gid == 0
            and path.read_bytes() == data
        )
    except FileNotFoundError:
        return False
    except Exception as exc:
        raise RuntimeError(f"Pruefung fehlgeschlagen: {path}: {exc}") from exc


def unit_state(action, unit=UNIT):
    try:
        cp = run(["systemctl", action, unit], check=False)
        return (cp.stdout or "").strip() or "unknown"
    except Exception as exc:
        raise RuntimeError(f"Statusabfrage fehlgeschlagen: {unit}: {exc}") from exc


def snapshot():
    try:
        original = {}
        for _, target, _, _ in FILES:
            path = p(target)
            if path.is_symlink():
                raise RuntimeError(f"{target} ist ein symbolischer Link; keine Aenderung vorgenommen")
            if path.exists():
                st = path.lstat()
                if not stat.S_ISREG(st.st_mode):
                    raise RuntimeError(f"{target} ist keine regulaere Datei; keine Aenderung vorgenommen")
                original[target] = {
                    "data": path.read_bytes(),
                    "mode": stat.S_IMODE(st.st_mode),
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                }
            else:
                original[target] = None
        return original
    except Exception as exc:
        raise RuntimeError(f"Ausgangsdateien konnten nicht gelesen werden: {exc}") from exc


def create_backup(original, previous_enabled, previous_active):
    try:
        base = p(BACKUP_ROOT)
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        counter = 0
        while True:
            suffix = "" if counter == 0 else f"-{counter}"
            backup = base / f"{PATCH}-{stamp}{suffix}"
            try:
                backup.mkdir(mode=0o700)
                break
            except FileExistsError:
                counter += 1
        manifest = {
            "patch": PATCH,
            "previous_enabled": previous_enabled,
            "previous_active": previous_active,
            "files": {},
        }
        for target, info in original.items():
            if info is None:
                manifest["files"][target] = {"existed": False}
                continue
            dest = backup / target.lstrip("/")
            atomic_write(dest, info["data"], info["mode"], info["uid"], info["gid"])
            if dest.read_bytes() != info["data"]:
                raise RuntimeError(f"Backup-Pruefung fehlgeschlagen: {target}")
            manifest["files"][target] = {
                "existed": True,
                "mode": f"{info['mode']:04o}",
                "uid": info["uid"],
                "gid": info["gid"],
                "sha256": sha(info["data"]),
            }
        atomic_write(
            backup / "manifest.json",
            (json.dumps(manifest, indent=2, sort_keys=True) + chr(10)).encode("utf-8"),
            0o600,
        )
        return backup
    except Exception as exc:
        raise RuntimeError(f"Backup fehlgeschlagen: {exc}") from exc


def rollback(original, previous_enabled):
    errors = []
    try:
        # Niemals stop/restart: ExecStop wuerde den ALFA-Treiber entladen.
        if previous_enabled != "enabled" and p(UNIT_PATH).exists():
            try:
                run(["systemctl", "disable", UNIT])
            except Exception as exc:
                errors.append(str(exc))
        for target, info in reversed(list(original.items())):
            try:
                path = p(target)
                if info is None:
                    if path.exists() or path.is_symlink():
                        path.unlink()
                        sync_dir(path.parent)
                else:
                    atomic_write(path, info["data"], info["mode"], info["uid"], info["gid"])
            except Exception as exc:
                errors.append(str(exc))
        try:
            run(["systemctl", "daemon-reload"])
            if previous_enabled == "enabled":
                run(["systemctl", "enable", UNIT])
        except Exception as exc:
            errors.append(str(exc))
    except Exception as exc:
        errors.append(str(exc))
    return errors


def inspect_initramfs(warnings):
    try:
        images = []
        for directory in ("/boot", "/boot/firmware"):
            base = p(directory)
            if not base.is_dir():
                continue
            for item in sorted(base.iterdir()):
                if item.name.startswith(("initrd", "initramfs")) and item.is_file():
                    images.append(item)

        manual = p("/etc/initramfs-tools/modules")
        if manual.is_file():
            for line in manual.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.split("#", 1)[0].strip()
                if line and line.split()[0].replace("-", "_") in ("mt76_usb", "mt76x2u"):
                    warnings.append(
                        "ALFA-Treiber ist in /etc/initramfs-tools/modules eingetragen; "
                        "vorhandene Initramfs kann noch alte Moduloptionen enthalten"
                    )

        if not images:
            return "keine"

        lister = shutil.which(
            "lsinitramfs",
            path="/usr/sbin:/usr/bin:/sbin:/bin" if ROOT == Path("/") else os.environ.get("PATH"),
        )
        if not lister:
            return f"vorhanden({len(images)},ungeprueft)"

        contained = False
        unknown = False
        seen = set()
        for item in images:
            try:
                real = item.resolve()
                if real in seen:
                    continue
                seen.add(real)
                cp = run([lister, str(item)], check=False, timeout=15)
                if cp.returncode != 0:
                    unknown = True
                elif re.search(r"/mt76[-_](?:usb|x2u)[^/]*\.ko", cp.stdout) or re.search(
                    r"/mt76x2u[^/]*\.ko", cp.stdout
                ):
                    contained = True
            except Exception as exc:
                unknown = True
                warnings.append(f"Initramfs {item} konnte nicht gelesen werden: {exc}")
        if contained:
            warnings.append(
                "Eine Initramfs enthaelt den ALFA-Treiber. Falls diese Initramfs den Treiber "
                "frueh laedt, gilt die neue Option dort erst nach einer Aktualisierung der Initramfs."
            )
            return f"vorhanden({len(images)},mit-mt76)"
        if unknown:
            return f"vorhanden({len(images)},ungeprueft)"
        return f"vorhanden({len(images)},ohne-mt76)"
    except Exception as exc:
        warnings.append(f"Initramfs-Pruefung nicht vollstaendig: {exc}")
        return "unbekannt"


def check_other_options(warnings):
    try:
        effective = {}
        for directory in ("/usr/lib/modprobe.d", "/lib/modprobe.d", "/run/modprobe.d", "/etc/modprobe.d"):
            base = p(directory)
            if base.is_dir():
                for item in base.glob("*.conf"):
                    effective[item.name] = item
        for name in sorted(effective):
            item = effective[name]
            if item == p(CONF_PATH) or not item.is_file():
                continue
            for line in item.read_text(encoding="utf-8", errors="replace").splitlines():
                fields = line.split("#", 1)[0].split()
                if len(fields) >= 3 and fields[0] == "options" and fields[1].replace("-", "_") == "mt76_usb":
                    for field in fields[2:]:
                        if field.startswith("disable_usb_sg=") and field.split("=", 1)[1].lower() not in (
                            "1", "y", "yes", "true", "on"
                        ):
                            warnings.append(f"Widerspruechliche Option in {item}: {field}")
        cmdline = p("/proc/cmdline")
        if cmdline.is_file():
            for field in cmdline.read_text(encoding="utf-8", errors="replace").split():
                if field.replace("mt76-usb.", "mt76_usb.").startswith("mt76_usb.disable_usb_sg="):
                    warnings.append(f"Kernel-Kommandozeile setzt {field}")
    except Exception as exc:
        warnings.append(f"Pruefung weiterer Moduloptionen nicht vollstaendig: {exc}")


def live_status():
    try:
        param = p("/sys/module/mt76_usb/parameters/disable_usb_sg")
        driver = "geladen" if p("/sys/module/mt76x2u").is_dir() else "nicht-geladen"
        if param.exists():
            live = param.read_text(encoding="ascii", errors="replace").strip()
            if live in ("Y", "1"):
                effective = "aktiv"
            else:
                effective = "nach-neuladen-von-mt76_usb-oder-reboot"
        elif p("/sys/module/mt76_usb").is_dir():
            live = "unbekannt"
            effective = "unbekannt"
        else:
            live = "nicht-geladen"
            effective = "beim-naechsten-laden"
        return live, effective, driver
    except Exception as exc:
        raise RuntimeError(f"Live-Status konnte nicht gelesen werden: {exc}") from exc


def install():
    try:
        if os.geteuid() != 0:
            raise RuntimeError("Bitte mit sudo bzw. als root ausfuehren")
        for tool in ("bash", "systemctl"):
            search = "/usr/sbin:/usr/bin:/sbin:/bin" if ROOT == Path("/") else os.environ.get("PATH")
            if not shutil.which(tool, path=search):
                raise RuntimeError(f"Benoetigtes Programm fehlt: {tool}")

        warnings = []
        original = snapshot()
        previous_enabled = unit_state("is-enabled")
        previous_active = unit_state("is-active")
        dashboard_before = unit_state("is-active", "prepper-dashboard.service")
        if dashboard_before != "active":
            raise RuntimeError(
                f"prepper-dashboard.service ist {dashboard_before}, erwartet active; keine Aenderung vorgenommen"
            )

        with tempfile.TemporaryDirectory(prefix="alfa-reboot-fix-") as td:
            staged = Path(td) / "prepper-alfa-shutdown"
            staged.write_text(SCRIPT, encoding="utf-8")
            run(["/bin/bash", "-n", str(staged)])

        initramfs = inspect_initramfs(warnings)
        check_other_options(warnings)

        pending = [
            entry for entry in FILES
            if not matches(p(entry[1]), entry[2].encode("utf-8"), entry[3])
        ]
        backup = None
        if pending:
            backup = create_backup(original, previous_enabled, previous_active)

        changes = {key: 0 for key, _, _, _ in FILES}
        try:
            for key, target, content, mode in pending:
                atomic_write(p(target), content.encode("utf-8"), mode)
                changes[key] = 1

            run(["/bin/bash", "-n", str(p(SCRIPT_PATH))])
            run(["systemctl", "daemon-reload"])
            # Startet nur den harmlosen ExecStart, falls der Hook noch nicht aktiv ist.
            run(["systemctl", "enable", "--now", UNIT])

            hashes = []
            for _, target, content, mode in FILES:
                data = content.encode("utf-8")
                if not matches(p(target), data, mode):
                    raise RuntimeError(f"Verifikation von Inhalt, Rechten oder Eigentuemer fehlgeschlagen: {target}")
                hashes.append(sha(p(target).read_bytes())[:16])

            enabled = unit_state("is-enabled")
            active = unit_state("is-active")
            dashboard = unit_state("is-active", "prepper-dashboard.service")
            if enabled != "enabled":
                raise RuntimeError(f"{UNIT}: is-enabled={enabled}")
            if active != "active":
                raise RuntimeError(f"{UNIT}: is-active={active}")
            if dashboard != "active":
                raise RuntimeError(f"prepper-dashboard.service: is-active={dashboard}")
            live, effective, driver = live_status()
        except Exception as exc:
            if backup is not None:
                errors = rollback(original, previous_enabled)
                state = "vorherige Dateien wiederhergestellt"
                if errors:
                    state = "Rollback unvollstaendig: " + " | ".join(errors)
                raise RuntimeError(f"{exc}; {state}; backup=/{backup.relative_to(ROOT)}") from exc
            raise

        for warning in warnings:
            print(f"HINWEIS: {warning}", file=sys.stderr)
        change_text = ",".join(f"{key}:{value}" for key, value in changes.items())
        backup_text = "unveraendert" if backup is None else "/" + str(backup.relative_to(ROOT))
        print(
            f"OK {PATCH}: modprobe=0644/root:root, disable_usb_sg={live}, "
            f"option={effective}, mt76x2u={driver}, initramfs={initramfs}, "
            f"hook={enabled}/{active}, dashboard={dashboard}, changes={change_text}, "
            f"sha16={'/'.join(hashes)}, backup={backup_text}"
        )
        return 0
    except Exception as exc:
        print(f"FEHLER {PATCH}: {exc}", file=sys.stderr)
        return 1


def main():
    lock_fd = None
    try:
        if len(sys.argv) != 1:
            raise RuntimeError(f"Aufruf: sudo python3 {Path(sys.argv[0]).name}")
        if os.geteuid() != 0:
            raise RuntimeError("Bitte mit sudo bzw. als root ausfuehren")
        lock_fd = os.open(__file__, os.O_RDONLY)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return install()
    except BlockingIOError:
        print(f"FEHLER {PATCH}: Eine weitere Installation ist aktiv", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"FEHLER {PATCH}: {exc}", file=sys.stderr)
        return 1
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except Exception as exc:
                print(f"HINWEIS: Sperre konnte nicht geschlossen werden: {exc}", file=sys.stderr)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FEHLER {PATCH}: {exc}", file=sys.stderr)
        sys.exit(1)
