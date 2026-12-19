#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sysupdate-v1.py (Marker: sysupdate-v1)

Eigenstaendiger, idempotenter, KRITIS-gehaerteter Patch fuer BND-Prepper
(/home/fmg/prepper-dashboard, kompatibel mit pi-cleanup-v1):

  1. /usr/local/sbin/prepper-sysupdate.sh   (root:root, 0750)
     - 7 gehaertete Update-Schritte mit flock-Sperre, Speicherpruefung,
       dpkg --configure -a, force-confdef/force-confold, Firmware/EEPROM-Pruefung,
       venv-pip als fmg, Dienst-Restart + 9-Dienste-Check, Reboot-Erkennung,
       atomares Status-JSON (/run/prepper-sysupdate/status.json +
       /var/lib/prepper-sysupdate/last.json) per Python json.dumps.
  2. /etc/systemd/system/prepper-sysupdate.service (root:root, 0644)
     - Entkoppelter oneshot-Dienst (TimeoutStartSec=1800, Nice=10, IO best-effort).
  3. /etc/sudoers.d/prepper-sysupdate       (root:root, 0440)
     - Minimalste visudo-gepruefte NOPASSWD-Regel ausschliesslich fuer
       systemctl start --no-block prepper-sysupdate.service.
  4. /home/fmg/prepper-dashboard/dashboard.py (fmg:fmg)
     - GET /api/system/sysupdate/status & POST /api/system/sysupdate/start
     - iPhone-gerechter Button + Live-Status + aufklappbares Protokoll direkt
       in der System-HealthCheck-Kachel (/pi) unter "apt Updates".
  5. fullcheck.sh Pins (DASH_SHA16/DASH_BYTES), Backup, Healthcheck (11+1 Endpunkte,
     Boot-Wait <= 120 s, prepper-alfa active, 0 Tracebacks) & Auto-Rollback.
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import json
import os
import pwd
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

MARKER = "sysupdate-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
ALFA_STATUS_PATH = "/run/prepper-alfa/status.json"
DASH_SERVICE = "prepper-dashboard.service"
ALFA_SERVICE = "prepper-alfa.service"
SYSUPD_SERVICE = "prepper-sysupdate.service"
TARGET_USER = "fmg"

SYSUPD_SCRIPT_PATH = "/usr/local/sbin/prepper-sysupdate.sh"
SYSUPD_UNIT_PATH = "/etc/systemd/system/prepper-sysupdate.service"
SYSUPD_SUDOERS_PATH = "/etc/sudoers.d/prepper-sysupdate"
SYSUPD_RUN_DIR = "/run/prepper-sysupdate"
SYSUPD_STATE_DIR = "/var/lib/prepper-sysupdate"

HEALTH_ENDPOINTS = (
    "/",
    "/wetter",
    "/pi",
    "/energie",
    "/umwelt",
    "/adsb",
    "/funk",
    "/drohnen",
    "/api/drohnen/live",
    "/api/drohnen/wlan",
    "/api/drohnen/wlan/passanten",
    "/api/system/sysupdate/status",
)

# =============================================================================
# 1. Root-Update-Skript (/usr/local/sbin/prepper-sysupdate.sh)
# =============================================================================
SYSUPD_SCRIPT_CONTENT = r'''#!/usr/bin/env bash
# prepper-sysupdate.sh (sysupdate-v1) - Gehaertetes System-Update fuer BND-Prepper
set -uo pipefail

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export DEBIAN_FRONTEND=noninteractive
export TZ="Europe/Berlin"
export LC_ALL="${LC_ALL:-C.UTF-8}"

RUN_DIR="/run/prepper-sysupdate"
STATE_DIR="/var/lib/prepper-sysupdate"
LOCK_FILE="/run/prepper-sysupdate.lock"
STATUS_FILE="${RUN_DIR}/status.json"
LAST_FILE="${STATE_DIR}/last.json"
LOG_FILE="${RUN_DIR}/latest.log"
VENV_PIP="/home/fmg/prepper-dashboard/venv/bin/pip"
TARGET_USER="fmg"

mkdir -p "$RUN_DIR" "$STATE_DIR"
chmod 0755 "$RUN_DIR" "$STATE_DIR"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "prepper-sysupdate: laeuft bereits (Lock aktiv)." >&2
    exit 0
fi

: > "$LOG_FILE"
chmod 0644 "$LOG_FILE"

START_EPOCH="$(date +%s)"
STARTED_AT="$(date --iso-8601=seconds)"
STARTED_HM="$(date +%H:%M)"
FINISHED_AT=""
FINISHED_HM=""
STATE="running"
STEP=1
TOTAL_STEPS=7
STEP_LABEL="Vorab-Pruefung & Paketlisten"
EXIT_CODE=0
REBOOT_REQUIRED=0
DISK_ROOT=""
SERVICES_RAW=""
PIP_OUTDATED_COUNT=-1
EEPROM_STATUS=""
ERROR_MSG=""
FINALIZED=0

log_line() {
    local ts
    ts="$(date '+%H:%M:%S')"
    printf '[%s] %s\n' "$ts" "$*" >> "$LOG_FILE"
}

write_status() {
    local save_last="${1:-0}"
    local now_epoch duration_s
    now_epoch="$(date +%s)"
    duration_s=$(( now_epoch - START_EPOCH ))
    if [ "$duration_s" -lt 0 ]; then
        duration_s=0
    fi
    STATUS_FILE="$STATUS_FILE" \
    LAST_FILE="$LAST_FILE" \
    LOG_FILE="$LOG_FILE" \
    SAVE_LAST="$save_last" \
    ST_STATE="$STATE" \
    ST_STEP="$STEP" \
    ST_TOTAL="$TOTAL_STEPS" \
    ST_LABEL="$STEP_LABEL" \
    ST_STARTED_AT="$STARTED_AT" \
    ST_STARTED_HM="$STARTED_HM" \
    ST_FINISHED_AT="$FINISHED_AT" \
    ST_FINISHED_HM="$FINISHED_HM" \
    ST_DURATION="$duration_s" \
    ST_EXIT="$EXIT_CODE" \
    ST_REBOOT="$REBOOT_REQUIRED" \
    ST_DISK="$DISK_ROOT" \
    ST_SERVICES="$SERVICES_RAW" \
    ST_PIP_OUTDATED="$PIP_OUTDATED_COUNT" \
    ST_EEPROM="$EEPROM_STATUS" \
    ST_ERROR="$ERROR_MSG" \
    python3 - <<'PYJSON'
import json
import os

def _read_tail(path, max_lines=40):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        return [ln[:240] for ln in lines[-max_lines:]]
    except Exception:
        return []

svcs = {}
for item in (os.environ.get("ST_SERVICES") or "").split(";"):
    if "=" in item:
        k, v = item.split("=", 1)
        if k.strip():
            svcs[k.strip()] = v.strip()

payload = {
    "version": "sysupdate-v1",
    "state": os.environ.get("ST_STATE", "error"),
    "step": int(os.environ.get("ST_STEP", "0") or 0),
    "total_steps": int(os.environ.get("ST_TOTAL", "7") or 7),
    "step_label": os.environ.get("ST_LABEL", ""),
    "started_at": os.environ.get("ST_STARTED_AT", ""),
    "started_hm": os.environ.get("ST_STARTED_HM", ""),
    "finished_at": os.environ.get("ST_FINISHED_AT", ""),
    "finished_hm": os.environ.get("ST_FINISHED_HM", ""),
    "duration_s": int(os.environ.get("ST_DURATION", "0") or 0),
    "exit_code": int(os.environ.get("ST_EXIT", "0") or 0),
    "reboot_required": os.environ.get("ST_REBOOT", "0") == "1",
    "disk_root": os.environ.get("ST_DISK", ""),
    "services": svcs,
    "pip_outdated_count": int(os.environ.get("ST_PIP_OUTDATED", "-1") or -1),
    "eeprom_status": os.environ.get("ST_EEPROM", ""),
    "error_msg": os.environ.get("ST_ERROR", ""),
    "log_tail": _read_tail(os.environ.get("LOG_FILE", ""), 40),
}

def _atomic_write(target, text):
    tmp = f"{target}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)

raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
_atomic_write(os.environ["STATUS_FILE"], raw)
if os.environ.get("SAVE_LAST") == "1":
    _atomic_write(os.environ["LAST_FILE"], raw)
PYJSON
}

on_exit_guard() {
    local rc=$?
    if [ "$FINALIZED" -eq 0 ]; then
        STATE="error"
        EXIT_CODE="${rc:-1}"
        if [ -z "$ERROR_MSG" ]; then
            ERROR_MSG="Update unerwartet abgebrochen (Exit ${EXIT_CODE})"
        fi
        FINISHED_AT="$(date --iso-8601=seconds)"
        FINISHED_HM="$(date +%H:%M)"
        log_line "ABBRUCH: ${ERROR_MSG}"
        write_status 1 || true
    fi
}
trap on_exit_guard EXIT

run_logged() {
    "$@" >> "$LOG_FILE" 2>&1
    return $?
}

fail_step() {
    local msg="$1"
    local code="${2:-1}"
    STATE="error"
    EXIT_CODE="$code"
    ERROR_MSG="$msg"
    FINISHED_AT="$(date --iso-8601=seconds)"
    FINISHED_HM="$(date +%H:%M)"
    log_line "FEHLER (Schritt ${STEP}/${TOTAL_STEPS}): ${msg}"
    FINALIZED=1
    write_status 1
    exit "$code"
}

check_unit_state() {
    local unit="$1"
    local load_state active_state
    load_state="$(systemctl show -p LoadState --value "$unit" 2>/dev/null || true)"
    if [ "$load_state" = "not-found" ] || [ -z "$load_state" ]; then
        echo "not-found"
        return 0
    fi
    active_state="$(systemctl is-active "$unit" 2>/dev/null || true)"
    if [ -z "$active_state" ]; then
        active_state="unknown"
    fi
    echo "$active_state"
}

# -----------------------------------------------------------------------------
# Schritt 1/7: Vorab-Pruefung & Paketlisten
# -----------------------------------------------------------------------------
STEP=1
STEP_LABEL="Vorab-Pruefung & Paketlisten"
log_line "=== Schritt 1/7: ${STEP_LABEL} ==="
write_status 0

ROOT_AVAIL_MB="$(df -Pm / | awk 'NR==2 {print $4}')"
if ! [[ "$ROOT_AVAIL_MB" =~ ^[0-9]+$ ]]; then
    fail_step "Freier Speicher auf / konnte nicht ermittelt werden." 1
fi
log_line "Freier Speicher /: ${ROOT_AVAIL_MB} MB"
if [ "$ROOT_AVAIL_MB" -lt 1024 ]; then
    fail_step "Zu wenig freier Speicher auf /: ${ROOT_AVAIL_MB} MB (mind. 1024 MB erforderlich)." 1
fi

if command -v mountpoint >/dev/null 2>&1 && mountpoint -q /boot/firmware 2>/dev/null; then
    BOOT_AVAIL_MB="$(df -Pm /boot/firmware | awk 'NR==2 {print $4}')"
    log_line "Freier Speicher /boot/firmware: ${BOOT_AVAIL_MB} MB"
    if [[ "$BOOT_AVAIL_MB" =~ ^[0-9]+$ ]] && [ "$BOOT_AVAIL_MB" -lt 100 ]; then
        fail_step "Zu wenig freier Speicher auf /boot/firmware: ${BOOT_AVAIL_MB} MB (mind. 100 MB erforderlich)." 1
    fi
fi

log_line "Pruefe halbfertige Pakete (dpkg --configure -a)..."
if ! run_logged dpkg --configure -a; then
    fail_step "dpkg --configure -a fehlgeschlagen." 1
fi

log_line "Aktualisiere Paketlisten (apt-get update)..."
if ! run_logged apt-get update; then
    fail_step "apt-get update fehlgeschlagen (Netzwerk oder Paketquellen pruefen)." 1
fi

# -----------------------------------------------------------------------------
# Schritt 2/7: System-Upgrade (full-upgrade)
# -----------------------------------------------------------------------------
STEP=2
STEP_LABEL="System-Upgrade (full-upgrade)"
log_line "=== Schritt 2/7: ${STEP_LABEL} ==="
write_status 0

if ! run_logged apt-get -y \
    -o Dpkg::Options::=--force-confdef \
    -o Dpkg::Options::=--force-confold \
    full-upgrade; then
    fail_step "apt-get full-upgrade fehlgeschlagen." 1
fi

# -----------------------------------------------------------------------------
# Schritt 3/7: Paket-Cache aufraeumen
# -----------------------------------------------------------------------------
STEP=3
STEP_LABEL="Paket-Cache aufraeumen"
log_line "=== Schritt 3/7: ${STEP_LABEL} ==="
write_status 0

if ! run_logged apt-get -y autoremove --purge; then
    fail_step "apt-get autoremove --purge fehlgeschlagen." 1
fi
run_logged apt-get -y autoclean || log_line "Hinweis: apt-get autoclean lieferte Warnung."
run_logged apt-get clean || log_line "Hinweis: apt-get clean lieferte Warnung."

# -----------------------------------------------------------------------------
# Schritt 4/7: Raspberry-Pi-Firmware & EEPROM-Pruefung
# -----------------------------------------------------------------------------
STEP=4
STEP_LABEL="Raspberry-Pi-Firmware & EEPROM-Pruefung"
log_line "=== Schritt 4/7: ${STEP_LABEL} ==="
write_status 0

run_logged apt-get -y \
    -o Dpkg::Options::=--force-confdef \
    -o Dpkg::Options::=--force-confold \
    install --only-upgrade raspberrypi-kernel raspberrypi-bootloader raspi-firmware || true

if command -v rpi-eeprom-update >/dev/null 2>&1; then
    log_line "=== EEPROM ==="
    EEPROM_OUT="$(rpi-eeprom-update 2>&1 || true)"
    printf '%s\n' "$EEPROM_OUT" >> "$LOG_FILE"
    EEPROM_LINE="$(printf '%s\n' "$EEPROM_OUT" | grep -E 'BOOTLOADER:|UPDATE AVAILABLE|up to date' | head -n 1 || true)"
    if [ -n "$EEPROM_LINE" ]; then
        EEPROM_STATUS="$EEPROM_LINE"
    else
        EEPROM_STATUS="geprueft"
    fi
else
    EEPROM_STATUS="nicht vorhanden"
    log_line "rpi-eeprom-update nicht installiert (uebersprungen)."
fi

# -----------------------------------------------------------------------------
# Schritt 5/7: Dashboard Python-venv (pip)
# -----------------------------------------------------------------------------
STEP=5
STEP_LABEL="Dashboard Python-venv (pip)"
log_line "=== Schritt 5/7: ${STEP_LABEL} ==="
write_status 0

if [ -x "$VENV_PIP" ]; then
    RUN_AS_FMG=()
    if command -v runuser >/dev/null 2>&1; then
        RUN_AS_FMG=(runuser -u "$TARGET_USER" --)
    else
        RUN_AS_FMG=(sudo -u "$TARGET_USER")
    fi
    log_line "Aktualisiere pip in venv als ${TARGET_USER}..."
    if ! run_logged "${RUN_AS_FMG[@]}" "$VENV_PIP" install -U pip; then
        log_line "Hinweis: pip install -U pip fehlgeschlagen (offline oder PyPI nicht erreichbar)."
    fi
    PIP_JSON="$("${RUN_AS_FMG[@]}" "$VENV_PIP" list --outdated --format=json 2>/dev/null || true)"
    if [ -n "$PIP_JSON" ]; then
        PIP_OUTDATED_COUNT="$(PIP_JSON="$PIP_JSON" python3 - <<'PYPIP'
import json, os
try:
    arr = json.loads(os.environ.get("PIP_JSON", "[]"))
    print(len(arr) if isinstance(arr, list) else -1)
except Exception:
    print(-1)
PYPIP
)"
        log_line "venv pip outdated Pakete: ${PIP_OUTDATED_COUNT}"
    else
        PIP_TXT="$("${RUN_AS_FMG[@]}" "$VENV_PIP" list --outdated 2>/dev/null || true)"
        if [ -n "$PIP_TXT" ]; then
            printf '%s\n' "$PIP_TXT" >> "$LOG_FILE"
            PIP_OUTDATED_COUNT="$(printf '%s\n' "$PIP_TXT" | awk 'NR>2 && NF>0 {c++} END {print c+0}')"
        else
            PIP_OUTDATED_COUNT=0
        fi
        log_line "venv pip outdated Pakete: ${PIP_OUTDATED_COUNT}"
    fi
else
    log_line "Dashboard-venv pip nicht gefunden (${VENV_PIP}), uebersprungen."
fi

# -----------------------------------------------------------------------------
# Schritt 6/7: Dienste neu laden & pruefen
# -----------------------------------------------------------------------------
STEP=6
STEP_LABEL="Dienste neu laden & pruefen"
log_line "=== Schritt 6/7: ${STEP_LABEL} ==="
write_status 0

run_logged systemctl daemon-reload || log_line "Warnung: systemctl daemon-reload fehlgeschlagen."
log_line "Starte Dienste neu (prepper-dashboard, kiwix, chrony, mesh-ping-reply)..."
run_logged systemctl restart prepper-dashboard kiwix chrony mesh-ping-reply || true
sleep 8

CHECK_UNITS=(
    "prepper-dashboard"
    "kiwix"
    "chrony"
    "mesh-ping-reply"
    "prepper-alfa"
    "prepper-sdr"
    "prepper-icecast"
    "nut-driver@eaton"
    "prepper-usb-guard.timer"
)
SERVICES_RAW=""
DASH_STATE="unknown"
for u in "${CHECK_UNITS[@]}"; do
    st="$(check_unit_state "$u")"
    log_line "Dienst ${u}: ${st}"
    if [ -n "$SERVICES_RAW" ]; then
        SERVICES_RAW="${SERVICES_RAW};${u}=${st}"
    else
        SERVICES_RAW="${u}=${st}"
    fi
    if [ "$u" = "prepper-dashboard" ]; then
        DASH_STATE="$st"
    fi
done

DISK_ROOT="$(df -h / | tail -n 1 | tr -s ' ')"
log_line "Speicher /: ${DISK_ROOT}"

# -----------------------------------------------------------------------------
# Schritt 7/7: Abschluss & Reboot-Erkennung
# -----------------------------------------------------------------------------
STEP=7
STEP_LABEL="Abschluss & Reboot-Erkennung"
log_line "=== Schritt 7/7: ${STEP_LABEL} ==="

if [ -f /var/run/reboot-required ] || [ -f /run/reboot-required ]; then
    REBOOT_REQUIRED=1
    log_line "Hinweis: Neustart empfohlen (/var/run/reboot-required vorhanden)."
else
    REBOOT_REQUIRED=0
fi

FINISHED_AT="$(date --iso-8601=seconds)"
FINISHED_HM="$(date +%H:%M)"

if [ "$DASH_STATE" != "active" ]; then
    STATE="error"
    EXIT_CODE=1
    ERROR_MSG="prepper-dashboard ist nach Update nicht aktiv (${DASH_STATE})."
    log_line "FEHLER: ${ERROR_MSG}"
elif [ "$REBOOT_REQUIRED" -eq 1 ]; then
    STATE="reboot_required"
    EXIT_CODE=0
    log_line "Update erfolgreich abgeschlossen (Neustart empfohlen)."
else
    STATE="ok"
    EXIT_CODE=0
    log_line "Update erfolgreich abgeschlossen."
fi

FINALIZED=1
write_status 1
exit "$EXIT_CODE"
'''

# =============================================================================
# 2. Systemd-Unit (/etc/systemd/system/prepper-sysupdate.service)
# =============================================================================
SYSUPD_UNIT_CONTENT = """[Unit]
Description=Prepper System Update (entkoppelt)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/prepper-sysupdate.sh
TimeoutStartSec=1800
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=6
StandardOutput=journal
StandardError=journal
"""

# =============================================================================
# 3. Minimalste sudoers.d-Regel (/etc/sudoers.d/prepper-sysupdate)
# =============================================================================
SYSUPD_SUDOERS_CONTENT = (
    "# sysupdate-v1: erlaubt fmg ausschliesslich den passwortlosen Start von prepper-sysupdate.service\n"
    "fmg ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block prepper-sysupdate.service, "
    "/bin/systemctl start --no-block prepper-sysupdate.service\n"
)

# =============================================================================
# 4. Dashboard-Injektionsblock (Backend-APIs + UI unter "apt Updates" auf /pi)
# =============================================================================
DASH_SYSUPD_BEGIN = "# ===== sysupdate-v1 ====="
DASH_SYSUPD_END = "# ===== /sysupdate-v1 ====="

DASH_SYSUPD_BLOCK = r'''
# ===== sysupdate-v1 =====
try:
    import json as _su_json
    import os as _su_os
    import re as _su_re
    import subprocess as _su_sp

    _SU_STATUS_PATH = "/run/prepper-sysupdate/status.json"
    _SU_LAST_PATH = "/var/lib/prepper-sysupdate/last.json"
    _SU_SERVICE = "prepper-sysupdate.service"

    def _su_service_active():
        """Prueft kurz, ob prepper-sysupdate.service gerade laeuft (activating/active)."""
        try:
            cp = _su_sp.run(
                ["systemctl", "is-active", _SU_SERVICE],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            st = (cp.stdout or "").strip().lower()
            return st in ("activating", "active", "reloading"), st or "inactive"
        except Exception:
            return False, "unknown"

    def _su_read_json(path):
        try:
            if _su_os.path.isfile(path):
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    obj = _su_json.load(fh)
                if isinstance(obj, dict):
                    return obj
        except Exception:
            pass
        return None

    def _su_build_status(status_path=None, last_path=None, svc_check=None):
        """Liest Status-JSON (Fallback last.json) und gleicht ehrlich mit systemd ab."""
        sp = status_path or _SU_STATUS_PATH
        lp = last_path or _SU_LAST_PATH
        raw = _su_read_json(sp) or _su_read_json(lp) or {}
        if svc_check is None:
            svc_running, svc_state = _su_service_active()
        else:
            svc_running, svc_state = svc_check()

        state = str(raw.get("state") or "idle").strip().lower()
        if state not in ("idle", "running", "ok", "reboot_required", "error"):
            state = "idle"
        error_msg = str(raw.get("error_msg") or "")
        step = int(raw.get("step") or 0)
        total_steps = int(raw.get("total_steps") or 7)
        step_label = str(raw.get("step_label") or "")

        if svc_running:
            state = "running"
            if step <= 0:
                step = 1
            if not step_label:
                step_label = "Update wird gestartet …"
        elif state == "running":
            state = "error"
            if not error_msg:
                error_msg = "Update-Dienst wurde unerwartet beendet (%s)." % svc_state

        svcs = raw.get("services")
        if not isinstance(svcs, dict):
            svcs = {}
        log_tail = raw.get("log_tail")
        if not isinstance(log_tail, list):
            log_tail = []

        return {
            "ok": True,
            "version": "sysupdate-v1",
            "running": bool(svc_running),
            "service_state": svc_state,
            "state": state,
            "step": step,
            "total_steps": total_steps,
            "step_label": step_label,
            "started_at": str(raw.get("started_at") or ""),
            "started_hm": str(raw.get("started_hm") or ""),
            "finished_at": str(raw.get("finished_at") or ""),
            "finished_hm": str(raw.get("finished_hm") or ""),
            "duration_s": int(raw.get("duration_s") or 0),
            "exit_code": int(raw.get("exit_code") or 0),
            "reboot_required": bool(raw.get("reboot_required", False)),
            "disk_root": str(raw.get("disk_root") or ""),
            "services": svcs,
            "pip_outdated_count": int(raw.get("pip_outdated_count") if raw.get("pip_outdated_count") is not None else -1),
            "eeprom_status": str(raw.get("eeprom_status") or ""),
            "error_msg": error_msg,
            "log_tail": [str(x)[:240] for x in log_tail[-40:]],
        }

    def _su_start_update(svc_check=None, runner=None):
        """Startet prepper-sysupdate.service entkoppelt via sudo -n systemctl."""
        try:
            if svc_check is None:
                running, _ = _su_service_active()
            else:
                running, _ = svc_check()
            if running:
                return {"ok": False, "state": "running", "error": "System-Update läuft bereits."}, 409

            sc_bin = "/usr/bin/systemctl" if _su_os.path.exists("/usr/bin/systemctl") else (
                "/bin/systemctl" if _su_os.path.exists("/bin/systemctl") else "systemctl"
            )
            cmd = ["sudo", "-n", sc_bin, "start", "--no-block", _SU_SERVICE]
            if runner is None:
                cp = _su_sp.run(cmd, capture_output=True, text=True, timeout=10, check=False)
                rc, err = cp.returncode, (cp.stderr or cp.stdout or "").strip()
            else:
                rc, err = runner(cmd)

            if rc == 0:
                return {"ok": True, "state": "starting"}, 200
            low_err = (err or "").lower()
            if "password is required" in low_err or "not allowed" in low_err or "passwort" in low_err:
                return {
                    "ok": False,
                    "state": "error",
                    "error": "Passwortloser Start abgelehnt (sudoers-Regel /etc/sudoers.d/prepper-sysupdate prüfen).",
                }, 500
            return {
                "ok": False,
                "state": "error",
                "error": ("Start fehlgeschlagen: " + (err[:180] if err else f"Exit {rc}")),
            }, 500
        except Exception as exc:
            return {"ok": False, "state": "error", "error": f"Start-Fehler: {exc}"}, 500

    _SU_WIDGET_HTML = (
        '<div id="sysupdBox" style="margin-top:10px;padding-top:10px;border-top:1px solid #334155;'
        'box-sizing:border-box;max-width:100%;overflow-wrap:anywhere;word-break:break-word;">'
        '<style>'
        '#sysupdBox .su-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;max-width:100%;}'
        '#sysupdBox .su-btn{background:#2563eb;color:#f8fafc;border:none;border-radius:8px;'
        'padding:7px 12px;font-size:12px;font-weight:600;cursor:pointer;line-height:1.25;'
        '-webkit-tap-highlight-color:transparent;}'
        '#sysupdBox .su-btn:active{background:#1d4ed8;}'
        '#sysupdBox .su-btn:disabled{background:#334155;color:#94a3b8;cursor:not-allowed;}'
        '#sysupdBox .su-badge{font-size:11.5px;font-weight:600;line-height:1.3;padding:3px 8px;'
        'border-radius:999px;display:inline-block;max-width:100%;overflow-wrap:anywhere;}'
        '#sysupdBox .su-idle{background:#0f172a;color:#94a3b8;}'
        '#sysupdBox .su-run{background:rgba(234,179,8,0.18);color:#fde047;}'
        '#sysupdBox .su-ok{background:rgba(34,197,94,0.18);color:#4ade80;}'
        '#sysupdBox .su-warn{background:rgba(234,179,8,0.22);color:#facc15;}'
        '#sysupdBox .su-err{background:rgba(239,68,68,0.20);color:#f87171;}'
        '#sysupdBox .su-meta{margin-top:6px;font-size:11.5px;color:#94a3b8;line-height:1.4;'
        'overflow-wrap:anywhere;word-break:break-word;}'
        '#sysupdBox details{margin-top:6px;max-width:100%;}'
        '#sysupdBox summary{cursor:pointer;font-size:11.5px;color:#93c5fd;user-select:none;'
        'list-style:none;outline:none;}'
        '#sysupdBox summary::-webkit-details-marker{display:none;}'
        '#sysupdBox .su-pre{margin:6px 0 0;padding:8px;background:#0f172a;border:1px solid #334155;'
        'border-radius:8px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px;'
        'line-height:1.35;color:#cbd5e1;white-space:pre-wrap;word-break:break-word;'
        'overflow-wrap:anywhere;max-height:240px;overflow-y:auto;box-sizing:border-box;max-width:100%;}'
        '</style>'
        '<div class="su-row">'
        '<button type="button" id="sysupdBtn" class="su-btn">System-Update starten</button>'
        '<span id="sysupdBadge" class="su-badge su-idle">Status wird geladen …</span>'
        '</div>'
        '<div id="sysupdMeta" class="su-meta"></div>'
        '<details id="sysupdLogWrap">'
        '<summary id="sysupdLogSum">▸ Update-Protokoll anzeigen</summary>'
        '<pre id="sysupdLogPre" class="su-pre">Noch kein Protokoll vorhanden.</pre>'
        '</details>'
        '<script id="sysupdJs">'
        '(function(){try{'
        'var btn=document.getElementById("sysupdBtn");'
        'var badge=document.getElementById("sysupdBadge");'
        'var meta=document.getElementById("sysupdMeta");'
        'var pre=document.getElementById("sysupdLogPre");'
        'var wrap=document.getElementById("sysupdLogWrap");'
        'var sum=document.getElementById("sysupdLogSum");'
        'if(!btn||!badge)return;'
        'var pollTimer=null,activeRun=false,failCount=0;'
        'if(wrap&&sum){wrap.addEventListener("toggle",function(){'
        'sum.textContent=(wrap.open?"▾ ":"▸ ")+"Update-Protokoll anzeigen";});}'
        'function setBadge(cls,txt){badge.className="su-badge "+cls;badge.textContent=txt;}'
        'function svcSummary(svcs){'
        'if(!svcs||typeof svcs!=="object")return "";'
        'var ks=Object.keys(svcs),act=0,tot=0;'
        'for(var i=0;i<ks.length;i++){var v=svcs[ks[i]];if(v==="not-found")continue;tot++;if(v==="active")act++;}'
        'return tot?("Dienste: "+act+"/"+tot+" aktiv"):"";}'
        'function render(d){'
        'if(!d||typeof d!=="object")return;'
        'var st=d.state||"idle";'
        'var hm=d.finished_hm||d.started_hm||"";'
        'var hmTxt=hm?(" ("+hm+")"):"";'
        'var isRun=(st==="running"||d.running===true);'
        'activeRun=isRun;'
        'btn.disabled=isRun;'
        'if(isRun){'
        'var sc=(d.step&&d.total_steps)?("Schritt "+d.step+"/"+d.total_steps):"läuft";'
        'setBadge("su-run","Update läuft … ("+sc+")");'
        'meta.textContent=d.step_label?("Aktuell: "+d.step_label):"System-Update wird im Hintergrund ausgeführt …";'
        '}else if(st==="ok"){'
        'setBadge("su-ok","Update erfolgreich"+hmTxt);'
        'var parts=[];var ss=svcSummary(d.services);if(ss)parts.push(ss);'
        'if(d.disk_root)parts.push("Speicher /: "+d.disk_root);'
        'if(typeof d.pip_outdated_count==="number"&&d.pip_outdated_count>0)parts.push("venv pip veraltet: "+d.pip_outdated_count);'
        'if(d.eeprom_status&&d.eeprom_status!=="nicht vorhanden")parts.push("EEPROM: "+d.eeprom_status);'
        'meta.textContent=parts.join(" · ");'
        '}else if(st==="reboot_required"){'
        'setBadge("su-warn","Update erfolgreich · Neustart empfohlen"+hmTxt);'
        'var parts2=["Kernel-/System-Neustart empfohlen"];var ss2=svcSummary(d.services);if(ss2)parts2.push(ss2);'
        'if(d.disk_root)parts2.push("Speicher /: "+d.disk_root);'
        'meta.textContent=parts2.join(" · ");'
        '}else if(st==="error"){'
        'setBadge("su-err","Update fehlgeschlagen"+hmTxt);'
        'meta.textContent=d.error_msg||"Details siehe Update-Protokoll.";'
        '}else{'
        'setBadge("su-idle","Bereit · kein Dashboard-Update gespeichert");'
        'meta.textContent="Führt apt full-upgrade, Firmware-/EEPROM-Check, venv-pip & Dienst-Check entkoppelt aus.";'
        '}'
        'if(pre&&Array.isArray(d.log_tail)&&d.log_tail.length){pre.textContent=d.log_tail.join("\\n");}'
        '}'
        'function schedulePoll(ms){'
        'if(pollTimer){clearTimeout(pollTimer);pollTimer=null;}'
        'pollTimer=setTimeout(fetchStatus,ms);'
        '}'
        'function fetchStatus(){'
        'fetch("/api/system/sysupdate/status",{cache:"no-store"}).then(function(r){'
        'if(!r.ok)throw new Error("HTTP "+r.status);return r.json();'
        '}).then(function(d){'
        'failCount=0;render(d);'
        'if(d&&(d.state==="running"||d.running===true)){schedulePoll(3000);}'
        '}).catch(function(){'
        'failCount++;'
        'if(activeRun){'
        'setBadge("su-run","Dashboard startet kurz neu …");'
        'meta.textContent="Verbindung wird automatisch wiederhergestellt (Versuch "+failCount+").";'
        'btn.disabled=true;schedulePoll(3000);'
        '}else if(failCount<=2){schedulePoll(4000);}'
        '});'
        '}'
        'btn.addEventListener("click",function(){'
        'if(btn.disabled)return;'
        'if(!window.confirm("System-Update jetzt auf dem Pi starten?\\n(apt full-upgrade, Firmware-Check & kurzer Dienst-Neustart)"))return;'
        'btn.disabled=true;activeRun=true;failCount=0;'
        'setBadge("su-run","Update wird gestartet …");'
        'meta.textContent="Starte entkoppelten Dienst prepper-sysupdate.service …";'
        'fetch("/api/system/sysupdate/start",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"})'
        '.then(function(r){return r.json().then(function(j){return {code:r.status,j:j};});})'
        '.then(function(res){'
        'if(res.code===200&&res.j&&res.j.ok){schedulePoll(1500);}'
        'else if(res.code===409){schedulePoll(1000);}'
        'else{activeRun=false;btn.disabled=false;setBadge("su-err","Start fehlgeschlagen");'
        'meta.textContent=(res.j&&res.j.error)?res.j.error:"Unbekannter Fehler beim Start.";}'
        '}).catch(function(){'
        'schedulePoll(2500);'
        '});'
        '});'
        'document.addEventListener("visibilitychange",function(){if(!document.hidden&&activeRun)fetchStatus();});'
        'fetchStatus();'
        '}catch(e){}})();'
        '<' + '/script>'
        '</div>'
    )

    _SU_HC_TITLE_RX = _su_re.compile(r'<div\s+class="title"[^>]*>[^<]*Health\s*Check', _su_re.IGNORECASE)
    _SU_APT_ROW_RX = _su_re.compile(
        r'<div\b[^>]*>\s*<span\b[^>]*>\s*apt\s*</span>\s*<b\b[^>]*>[^<]*</b>\s*</div>',
        _su_re.IGNORECASE | _su_re.DOTALL,
    )

    def _su_inject_pi_html(html):
        """Fuegt sysupdBox direkt unter der apt-Zeile in der Health-Check-Kachel auf /pi ein."""
        try:
            if not isinstance(html, str) or 'id="sysupdBox"' in html:
                return html
            m_hc = _SU_HC_TITLE_RX.search(html)
            if not m_hc:
                return html
            hc_start = m_hc.start()
            next_card = html.find('<div class="card"', hc_start + 20)
            hc_end = next_card if next_card > hc_start else len(html)
            seg = html[hc_start:hc_end]

            m_apt = _SU_APT_ROW_RX.search(seg)
            if m_apt:
                pos = hc_start + m_apt.end()
                return html[:pos] + _SU_WIDGET_HTML + html[pos:]

            # Fallback: vor dem letzten </div> der Health-Check-Kachel einfuegen
            last_div = seg.rfind("</div>")
            if last_div > 0:
                pos = hc_start + last_div
                return html[:pos] + _SU_WIDGET_HTML + html[pos:]
            return html
        except Exception:
            return html

    def _su_api_status():
        try:
            return jsonify(_su_build_status()), 200
        except Exception as exc:
            return jsonify({"ok": False, "state": "error", "error_msg": str(exc)}), 200

    def _su_api_start():
        try:
            data, code = _su_start_update()
            return jsonify(data), code
        except Exception as exc:
            return jsonify({"ok": False, "state": "error", "error": str(exc)}), 500

    def _su_after(resp):
        try:
            if request.path != "/pi" or getattr(resp, "status_code", 0) != 200 or getattr(resp, "direct_passthrough", False):
                return resp
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype:
                return resp
            body = resp.get_data(as_text=True)
            if not body or 'id="sysupdBox"' in body:
                return resp
            new_body = _su_inject_pi_html(body)
            if new_body != body:
                resp.set_data(new_body)
        except Exception:
            pass
        return resp

    if "app" in globals() and hasattr(app, "add_url_rule"):
        if "su_api_status" not in app.view_functions:
            app.add_url_rule("/api/system/sysupdate/status", endpoint="su_api_status", view_func=_su_api_status, methods=["GET"])
        if "su_api_start" not in app.view_functions:
            app.add_url_rule("/api/system/sysupdate/start", endpoint="su_api_start", view_func=_su_api_start, methods=["POST"])
        _su_ar = app.after_request_funcs.setdefault(None, [])
        if not any(getattr(f, "__name__", "") == "_su_after" for f in _su_ar):
            app.after_request(_su_after)
        print("sysupdate-v1 aktiv: /api/system/sysupdate/{status,start} + /pi HealthCheck-Button", flush=True)
except Exception as _su_init_ex:
    print("sysupdate-v1 FEHLER:", type(_su_init_ex).__name__, _su_init_ex, flush=True)
# ===== /sysupdate-v1 =====
'''


# =============================================================================
# Hilfsfunktionen (Datei, Ownership, Port, fullcheck, visudo, HTTP)
# =============================================================================
def _sha256_file(path: str) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _chown_user(path: str, username: str) -> None:
    try:
        pw = pwd.getpwnam(username)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _chown_root(path: str) -> None:
    try:
        os.chown(path, 0, 0)
    except Exception:
        pass


def _atomic_write_text(path: str, content: str, mode: int = 0o644, owner: str = TARGET_USER) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    if owner == "root":
        _chown_root(tmp)
    elif owner:
        _chown_user(tmp, owner)
    os.replace(tmp, path)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _find_fullcheck(app_dir: str) -> str | None:
    candidates = [
        "/home/fmg/fullcheck.sh",
        os.path.join(os.path.dirname(os.path.abspath(app_dir)), "fullcheck.sh"),
        os.path.join(app_dir, "fullcheck.sh"),
    ]
    seen: set[str] = set()
    for p in candidates:
        ap = os.path.abspath(p)
        if ap in seen:
            continue
        seen.add(ap)
        if os.path.isfile(ap):
            return ap
    return None


def _read_dashboard_port(app_dir: str) -> int:
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            m = re.search(r"(?m)^\s*PORT\s*=\s*(\d+)", _read_text(cfg))
            if m:
                port = int(m.group(1))
                if 1 <= port <= 65535:
                    return port
    except Exception:
        pass
    return 5000


def _http_get_status(url: str, timeout: float = 25.0) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": f"prepper-apply-{MARKER}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(2 * 1024 * 1024), ""
    except urllib.error.HTTPError as he:
        return int(he.code), he.read(65536), str(he)
    except Exception as exc:
        return 0, b"", str(exc)


def _run_cmd(cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return cp.returncode, cp.stdout or "", cp.stderr or ""
    except Exception as exc:
        return 1, "", str(exc)


def _find_visudo() -> str | None:
    for cand in ("/usr/sbin/visudo", "/sbin/visudo", shutil.which("visudo") or ""):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def validate_sudoers_content(content: str, require_visudo: bool = True) -> tuple[bool, str]:
    """Prueft sudoers-Regel syntaktisch per visudo -cf sowie streng auf Minimal-Umfang."""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if len(lines) != 1:
        return False, f"Erwartet genau 1 sudoers-Regelzeile, gefunden: {len(lines)}"
    rule = lines[0]
    if "*" in rule or "NOPASSWD: ALL" in rule or "NOPASSWD:ALL" in rule:
        return False, "Unsichere Wildcard/ALL-Regel abgelehnt"
    if not rule.startswith("fmg ALL=(root) NOPASSWD:"):
        return False, "Regel muss mit 'fmg ALL=(root) NOPASSWD:' beginnen"
    if "prepper-sysupdate.service" not in rule:
        return False, "Regel muss auf prepper-sysupdate.service begrenzt sein"

    visudo_bin = _find_visudo()
    if not visudo_bin:
        if require_visudo:
            return False, "visudo nicht gefunden – sudoers-Pruefung fehlgeschlagen"
        return True, "regex-ok (visudo auf Build-Box nicht vorhanden)"

    fd, tmp_path = tempfile.mkstemp(prefix="prepper-sudoers-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.chmod(tmp_path, 0o440)
        rc, out, err = _run_cmd([visudo_bin, "-cf", tmp_path], timeout=10.0)
        if rc != 0:
            return False, f"visudo -cf fehlgeschlagen: {(err or out).strip()}"
        return True, f"visudo-ok ({visudo_bin})"
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass


# =============================================================================
# 5. Patcher fuer dashboard.py & fullcheck.sh
# =============================================================================
def patch_dashboard_py(text: str) -> str:
    """Fuegt den sysupdate-v1 Block idempotent vor if __name__ == '__main__': ein."""
    block = DASH_SYSUPD_BLOCK.strip("\n") + "\n"
    if DASH_SYSUPD_BEGIN in text and DASH_SYSUPD_END in text:
        pattern = re.compile(
            re.escape(DASH_SYSUPD_BEGIN) + r".*?" + re.escape(DASH_SYSUPD_END) + r"\n?",
            re.DOTALL,
        )
        out = pattern.sub(lambda _m: block, text, count=1)
    else:
        anchor = re.search(r'(?m)^if\s+__name__\s*==\s*["\']__main__["\']\s*:', text)
        if not anchor:
            raise RuntimeError("Anker 'if __name__ == \"__main__\":' in dashboard.py nicht gefunden")
        pos = anchor.start()
        prefix = text[:pos]
        if prefix and not prefix.endswith("\n"):
            prefix += "\n"
        out = prefix + block + text[pos:]

    ast.parse(out)
    compile(out, "dashboard.py", "exec")
    return out


def patch_fullcheck_sh(text: str, dash_sha16: str, dash_bytes: int) -> str:
    """Aktualisiert DASH_SHA16 und DASH_BYTES (beide Shell-Formate) idempotent in fullcheck.sh."""
    sh_sha_repl = 'DASH_SHA16="$' + '{FC_DASH_SHA16:-' + dash_sha16 + '}"'
    sh_bytes_repl = 'DASH_BYTES="$' + '{FC_DASH_BYTES:-' + str(dash_bytes) + '}"'
    out = re.sub(
        r'(?m)^DASH_SHA16="\$' + r'\{FC_DASH_SHA16:-[^}]*\}"',
        sh_sha_repl,
        text,
    )
    out = re.sub(r'(?m)^DASH_SHA16="[0-9a-fA-F]+"', f'DASH_SHA16="{dash_sha16}"', out)
    out = re.sub(
        r'(?m)^DASH_BYTES="\$' + r'\{FC_DASH_BYTES:-[^}]*\}"',
        sh_bytes_repl,
        out,
    )
    out = re.sub(r"(?m)^DASH_BYTES=[0-9]+", f"DASH_BYTES={dash_bytes}", out)
    return out


# =============================================================================
# 6. Backup, Rollback, Apply & Healthcheck
# =============================================================================
def create_backup(
    app_dir: str,
    backup_root: str = BACKUP_DIR,
    system_paths: tuple[str, ...] = (SYSUPD_SCRIPT_PATH, SYSUPD_UNIT_PATH, SYSUPD_SUDOERS_PATH),
) -> str:
    ts = datetime.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_root, f"{MARKER}-{ts}")
    os.makedirs(bdir, exist_ok=True)
    _chown_user(bdir, TARGET_USER)
    manifest: dict[str, dict] = {"files": {}}

    targets: list[tuple[str, str]] = [
        (os.path.join(app_dir, "dashboard.py"), TARGET_USER),
    ]
    fc = _find_fullcheck(app_dir)
    if fc:
        targets.append((fc, TARGET_USER))
    for sp in system_paths:
        targets.append((sp, "root"))

    for idx, (src, owner) in enumerate(targets):
        if os.path.isfile(src):
            bname = f"{idx:02d}_{os.path.basename(src)}"
            dst = os.path.join(bdir, bname)
            shutil.copy2(src, dst)
            _chown_user(dst, TARGET_USER)
            st = os.stat(src)
            manifest["files"][src] = {
                "backup": bname,
                "existed": True,
                "mode": st.st_mode & 0o777,
                "uid": st.st_uid,
                "gid": st.st_gid,
                "owner": owner,
            }
        else:
            manifest["files"][src] = {
                "backup": None,
                "existed": False,
                "mode": 0o644,
                "owner": owner,
            }
    _atomic_write_text(os.path.join(bdir, "manifest.json"), json.dumps(manifest, indent=2), mode=0o644, owner=TARGET_USER)
    return bdir


def rollback_from_backup(bdir: str, run_systemd: bool = True) -> None:
    mf_path = os.path.join(bdir, "manifest.json")
    if not os.path.isfile(mf_path):
        return
    mf = json.loads(_read_text(mf_path))
    for orig, info in (mf.get("files") or {}).items():
        try:
            if info.get("existed") and info.get("backup"):
                bpath = os.path.join(bdir, info["backup"])
                if os.path.isfile(bpath):
                    shutil.copy2(bpath, orig)
                    os.chmod(orig, int(info.get("mode", 0o644)))
                    if "uid" in info and "gid" in info:
                        try:
                            os.chown(orig, int(info["uid"]), int(info["gid"]))
                        except Exception:
                            pass
                    elif info.get("owner") == "root":
                        _chown_root(orig)
                    else:
                        _chown_user(orig, TARGET_USER)
            elif not info.get("existed") and os.path.isfile(orig):
                os.remove(orig)
        except Exception:
            pass
    if run_systemd:
        _run_cmd(["systemctl", "daemon-reload"], timeout=20.0)


def apply_files(
    app_dir: str,
    script_path: str = SYSUPD_SCRIPT_PATH,
    unit_path: str = SYSUPD_UNIT_PATH,
    sudoers_path: str = SYSUPD_SUDOERS_PATH,
    run_dir: str = SYSUPD_RUN_DIR,
    state_dir: str = SYSUPD_STATE_DIR,
    require_visudo: bool = True,
    root_owner: str = "root",
) -> dict:
    dash_path = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dash_path):
        raise RuntimeError(f"Voraussetzung fehlt: {dash_path}")

    # 1. sudoers-Regel VOR Schreiben streng per visudo pruefen
    ok_su, msg_su = validate_sudoers_content(SYSUPD_SUDOERS_CONTENT, require_visudo=require_visudo)
    if not ok_su:
        raise RuntimeError(f"sudoers-Validierung fehlgeschlagen: {msg_su}")

    # 2. Verzeichnisse fuer Status-JSON & Log
    for dpath in (run_dir, state_dir):
        os.makedirs(dpath, exist_ok=True)
        os.chmod(dpath, 0o755)
        if root_owner == "root":
            _chown_root(dpath)

    # 3. Root-Update-Skript schreiben + bash -n pruefen
    _atomic_write_text(script_path, SYSUPD_SCRIPT_CONTENT, mode=0o750, owner=root_owner)
    rc_bn, _, err_bn = _run_cmd(["bash", "-n", script_path], timeout=10.0)
    if rc_bn != 0:
        raise RuntimeError(f"bash -n fehlgeschlagen fuer {script_path}: {err_bn.strip()}")

    # 4. Systemd-Unit & sudoers.d schreiben
    _atomic_write_text(unit_path, SYSUPD_UNIT_CONTENT, mode=0o644, owner=root_owner)
    _atomic_write_text(sudoers_path, SYSUPD_SUDOERS_CONTENT, mode=0o440, owner=root_owner)

    # 5. dashboard.py patchen + py_compile
    dash_old = _read_text(dash_path)
    dash_new = patch_dashboard_py(dash_old)
    if dash_new != dash_old:
        mode = os.stat(dash_path).st_mode & 0o777
        _atomic_write_text(dash_path, dash_new, mode=mode or 0o644, owner=TARGET_USER)
        py_compile.compile(dash_path, doraise=True)

    # 6. fullcheck.sh Pins aktualisieren
    dash_sha, dash_bytes = _sha256_file(dash_path)
    fc_path = _find_fullcheck(app_dir)
    if fc_path:
        fc_old = _read_text(fc_path)
        fc_new = patch_fullcheck_sh(fc_old, dash_sha[:16], dash_bytes)
        if fc_new != fc_old:
            fc_mode = os.stat(fc_path).st_mode & 0o777
            _atomic_write_text(fc_path, fc_new, mode=fc_mode or 0o755, owner=TARGET_USER)

    return {
        "dash_sha16": dash_sha[:16],
        "dash_bytes": dash_bytes,
        "fullcheck": fc_path,
        "visudo": msg_su,
    }


def _check_journal_tracebacks(service: str, since_iso: str) -> int:
    rc, out, _ = _run_cmd(["journalctl", "-u", service, "--since", since_iso, "--no-pager"], timeout=15.0)
    if rc != 0:
        return 0
    return out.count("Traceback (most recent call last):")


def run_healthcheck(app_dir: str, since_iso: str) -> dict:
    port = _read_dashboard_port(app_dir)
    base = f"http://127.0.0.1:{port}"

    t0 = time.monotonic()
    boot_ok = False
    while (time.monotonic() - t0) < 120.0:
        code, body, _ = _http_get_status(base + "/", timeout=25.0)
        if code == 200 and len(body) > 200:
            boot_ok = True
            break
        time.sleep(1.5)
    boot_s = round(time.monotonic() - t0, 1)
    if not boot_ok:
        raise RuntimeError(f"Dashboard auf Port {port} nach 120 s nicht erreichbar")

    ok_eps = 0
    pi_has_widget = False
    sysupd_state = ""
    for ep in HEALTH_ENDPOINTS:
        code, body, _ = _http_get_status(base + ep, timeout=25.0)
        if code != 200:
            raise RuntimeError(f"Endpunkt {ep} lieferte HTTP {code}")
        if ep == "/pi":
            txt = body.decode("utf-8", errors="replace")
            if 'id="sysupdBox"' not in txt or "System-Update starten" not in txt:
                raise RuntimeError("/pi enthaelt keinen sysupdBox-Button in der Health-Check-Kachel")
            pi_has_widget = True
        if ep.startswith("/api/"):
            data = json.loads(body.decode("utf-8", errors="replace"))
            if not isinstance(data, dict) or not data.get("ok"):
                raise RuntimeError(f"API {ep} ohne ok=true")
            if ep == "/api/system/sysupdate/status":
                sysupd_state = str(data.get("state") or "")
        ok_eps += 1

    rc_a, out_a, _ = _run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=15.0)
    if rc_a != 0 or out_a.strip() != "active":
        raise RuntimeError(f"{ALFA_SERVICE} ist nicht active ({out_a.strip()})")

    rc_u, out_u, _ = _run_cmd(["systemctl", "cat", SYSUPD_SERVICE], timeout=10.0)
    if rc_u != 0 or "prepper-sysupdate.sh" not in out_u:
        raise RuntimeError(f"{SYSUPD_SERVICE} nicht sauber bei systemd geladen")

    st_ver = ""
    rss_mb = 0.0
    t_st = time.monotonic()
    while (time.monotonic() - t_st) < 15.0:
        try:
            if os.path.isfile(ALFA_STATUS_PATH):
                st = json.loads(_read_text(ALFA_STATUS_PATH))
                if isinstance(st, dict) and st.get("version"):
                    st_ver = str(st.get("version") or "")
                    rss_mb = float(st.get("rss_mb") or 0.0)
                    break
        except Exception:
            pass
        time.sleep(1.0)

    tb_dash = _check_journal_tracebacks(DASH_SERVICE, since_iso)
    tb_alfa = _check_journal_tracebacks(ALFA_SERVICE, since_iso)
    if tb_dash + tb_alfa > 0:
        raise RuntimeError(f"Tracebacks im Journal: dash={tb_dash}, alfa={tb_alfa}")

    return {
        "port": port,
        "boot_s": boot_s,
        "endpoints_ok": ok_eps,
        "endpoints_total": len(HEALTH_ENDPOINTS),
        "pi_widget": pi_has_widget,
        "sysupd_state": sysupd_state or "idle",
        "alfa_version": st_ver or "ok",
        "alfa_rss_mb": rss_mb,
        "tracebacks": tb_dash + tb_alfa,
    }


def _reload_and_restart() -> None:
    rc0, _, err0 = _run_cmd(["systemctl", "daemon-reload"], timeout=30.0)
    if rc0 != 0:
        raise RuntimeError(f"systemctl daemon-reload fehlgeschlagen: {err0.strip()}")
    rc1, _, err1 = _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=60.0)
    if rc1 != 0:
        raise RuntimeError(f"systemctl restart {DASH_SERVICE} fehlgeschlagen: {err1.strip()}")


# =============================================================================
# 7. Selbsttest (--selftest)
# =============================================================================
def run_selftest() -> int:
    passed = 0

    def check(cond: bool, label: str) -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"SELFTEST FEHLGESCHLAGEN: {label}")
        passed += 1

    with tempfile.TemporaryDirectory(prefix="selftest-sysupdate-v1-") as tmp:
        # --- 1. bash -n + Inhaltspruefungen auf prepper-sysupdate.sh ---
        sh_path = os.path.join(tmp, "prepper-sysupdate.sh")
        _atomic_write_text(sh_path, SYSUPD_SCRIPT_CONTENT, mode=0o750, owner="")
        rc_bn, _, err_bn = _run_cmd(["bash", "-n", sh_path], timeout=10.0)
        check(rc_bn == 0, f"bash -n prepper-sysupdate.sh ({err_bn})")
        for kw in (
            "set -uo pipefail",
            "flock -n 9",
            "Dpkg::Options::=--force-confdef",
            "Dpkg::Options::=--force-confold",
            "dpkg --configure -a",
            "autoremove --purge",
            "rpi-eeprom-update",
            "runuser -u",
            "/var/run/reboot-required",
            "prepper-dashboard",
            "prepper-alfa",
            "prepper-sdr",
            "prepper-icecast",
            "nut-driver@eaton",
            "prepper-usb-guard.timer",
            "json.dumps",
        ):
            check(kw in SYSUPD_SCRIPT_CONTENT, f"script contains {kw}")

        # --- 2. systemd-Unit-Pruefungen ---
        for kw in (
            "Type=oneshot",
            "ExecStart=/usr/local/sbin/prepper-sysupdate.sh",
            "TimeoutStartSec=1800",
            "Nice=10",
            "IOSchedulingClass=best-effort",
            "IOSchedulingPriority=6",
        ):
            check(kw in SYSUPD_UNIT_CONTENT, f"unit contains {kw}")

        # --- 3. sudoers-Validierung (inkl. Negativtests) ---
        ok_su, msg_su = validate_sudoers_content(SYSUPD_SUDOERS_CONTENT, require_visudo=False)
        check(ok_su, f"sudoers valid ({msg_su})")
        ok_bad1, _ = validate_sudoers_content("fmg ALL=(root) NOPASSWD: ALL\n", require_visudo=False)
        check(not ok_bad1, "sudoers rejects NOPASSWD: ALL")
        ok_bad2, _ = validate_sudoers_content("fmg ALL=(root) NOPASSWD: /usr/bin/systemctl *\n", require_visudo=False)
        check(not ok_bad2, "sudoers rejects wildcard")

        # --- 4. Echter dashboard.py Patch-Test (auch NACH pi-cleanup-v1) + 2x Apply + Rollback ---
        app_sim = os.path.join(tmp, "app")
        bak_sim = os.path.join(tmp, "backups")
        sys_sim = os.path.join(tmp, "sys")
        os.makedirs(app_sim, exist_ok=True)
        os.makedirs(bak_sim, exist_ok=True)
        os.makedirs(sys_sim, exist_ok=True)

        real_dash = "/workspace/kaeswasser-sync/tree/dashboard.py"
        if os.path.isfile(real_dash):
            dash_src = _read_text(real_dash)
            # Simuliere pi-cleanup-v1 Stand falls apply-pi-cleanup-v1.py vorhanden ist
            cleanup_script = "/workspace/apply-pi-cleanup-v1.py"
            if os.path.isfile(cleanup_script):
                import importlib.util as _ilu
                spec = _ilu.spec_from_file_location("pi_cleanup_mod", cleanup_script)
                if spec and spec.loader:
                    mod = _ilu.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    dash_src, _ = mod.patch_dashboard_py(dash_src)
                    check("piVisGuard" in dash_src, "simulated post-pi-cleanup-v1 dashboard.py")
        else:
            dash_src = 'from flask import Flask, jsonify, request\napp = Flask(__name__)\nif __name__ == "__main__":\n    app.run()\n'

        sim_dash = os.path.join(app_sim, "dashboard.py")
        _atomic_write_text(sim_dash, dash_src, mode=0o644, owner="")

        real_fc = "/workspace/kaeswasser-sync/tree/fullcheck.sh"
        sim_fc = os.path.join(tmp, "fullcheck.sh")
        if os.path.isfile(real_fc):
            shutil.copy2(real_fc, sim_fc)
        else:
            _atomic_write_text(sim_fc, 'DASH_SHA16="0000000000000000"\nDASH_BYTES=100\n', mode=0o755, owner="")

        orig_dash_sha, _ = _sha256_file(sim_dash)
        orig_fc_sha, _ = _sha256_file(sim_fc)

        sim_script = os.path.join(sys_sim, "prepper-sysupdate.sh")
        sim_unit = os.path.join(sys_sim, "prepper-sysupdate.service")
        sim_sudoers = os.path.join(sys_sim, "prepper-sysupdate")
        sim_run = os.path.join(sys_sim, "run")
        sim_state = os.path.join(sys_sim, "state")

        bdir = create_backup(app_sim, backup_root=bak_sim, system_paths=(sim_script, sim_unit, sim_sudoers))
        check(os.path.isfile(os.path.join(bdir, "manifest.json")), "backup manifest created")

        res1 = apply_files(
            app_sim,
            script_path=sim_script,
            unit_path=sim_unit,
            sudoers_path=sim_sudoers,
            run_dir=sim_run,
            state_dir=sim_state,
            require_visudo=False,
            root_owner="",
        )
        check(os.path.isfile(sim_script) and (os.stat(sim_script).st_mode & 0o777) == 0o750, "script installed 0750")
        check(os.path.isfile(sim_unit) and (os.stat(sim_unit).st_mode & 0o777) == 0o644, "unit installed 0644")
        check(os.path.isfile(sim_sudoers) and (os.stat(sim_sudoers).st_mode & 0o777) == 0o440, "sudoers installed 0440")
        check(res1["dash_sha16"] in _read_text(sim_fc), "fullcheck DASH_SHA16 updated")
        check(str(res1["dash_bytes"]) in _read_text(sim_fc), "fullcheck DASH_BYTES updated")

        sha_after_1, _ = _sha256_file(sim_dash)
        fc_after_1, _ = _sha256_file(sim_fc)
        check(sha_after_1 != orig_dash_sha, "dashboard.py modified on 1st apply")

        # 2. Apply -> Idempotenz
        apply_files(
            app_sim,
            script_path=sim_script,
            unit_path=sim_unit,
            sudoers_path=sim_sudoers,
            run_dir=sim_run,
            state_dir=sim_state,
            require_visudo=False,
            root_owner="",
        )
        sha_after_2, _ = _sha256_file(sim_dash)
        fc_after_2, _ = _sha256_file(sim_fc)
        check(sha_after_1 == sha_after_2, "dashboard.py 2x apply idempotent")
        check(fc_after_1 == fc_after_2, "fullcheck.sh 2x apply idempotent")

        # Rollback -> Originalzustand + neue Systemdateien wieder weg
        rollback_from_backup(bdir, run_systemd=False)
        sha_rb, _ = _sha256_file(sim_dash)
        fc_rb, _ = _sha256_file(sim_fc)
        check(sha_rb == orig_dash_sha, "rollback restores exact dashboard.py")
        check(fc_rb == orig_fc_sha, "rollback restores exact fullcheck.sh")
        check(not os.path.exists(sim_script), "rollback removes new script")
        check(not os.path.exists(sim_unit), "rollback removes new unit")
        check(not os.path.exists(sim_sudoers), "rollback removes new sudoers")

        # --- 5. Isolierte Funktionstests fuer Backend-Logik & UI-Injektion ---
        ns: dict = {
            "jsonify": lambda obj: obj,
            "request": type("Req", (), {"path": "/pi"})(),
        }
        exec(compile(DASH_SYSUPD_BLOCK, "sysupdate_block", "exec"), ns)

        build_status = ns["_su_build_status"]
        start_update = ns["_su_start_update"]
        inject_pi = ns["_su_inject_pi_html"]

        st_json = os.path.join(tmp, "status.json")
        last_json = os.path.join(tmp, "last.json")

        # 5a. idle (keine Dateien)
        s_idle = build_status(st_json, last_json, svc_check=lambda: (False, "inactive"))
        check(s_idle["ok"] and s_idle["state"] == "idle" and not s_idle["running"], "status: idle")

        # 5b. running
        _atomic_write_text(
            st_json,
            json.dumps({"state": "running", "step": 2, "total_steps": 7, "step_label": "System-Upgrade", "log_tail": ["L1"]}),
            owner="",
        )
        s_run = build_status(st_json, last_json, svc_check=lambda: (True, "activating"))
        check(s_run["state"] == "running" and s_run["running"] and s_run["step"] == 2, "status: running")

        # 5c. stale running (Dienst abgestuerzt -> ehrlich error)
        s_stale = build_status(st_json, last_json, svc_check=lambda: (False, "failed"))
        check(s_stale["state"] == "error" and not s_stale["running"] and "unerwartet" in s_stale["error_msg"], "status: stale running -> error")

        # 5d. ok (Fallback auf last.json nach Reboot)
        os.remove(st_json)
        _atomic_write_text(
            last_json,
            json.dumps({
                "state": "ok",
                "step": 7,
                "total_steps": 7,
                "finished_hm": "22:14",
                "disk_root": "/dev/sda2 58G 12G 43G 22% /",
                "services": {"prepper-dashboard": "active", "prepper-alfa": "active"},
                "reboot_required": False,
                "log_tail": ["OK"],
            }),
            owner="",
        )
        s_ok = build_status(st_json, last_json, svc_check=lambda: (False, "inactive"))
        check(s_ok["state"] == "ok" and s_ok["finished_hm"] == "22:14" and not s_ok["reboot_required"], "status: ok via last.json fallback")

        # 5e. reboot_required
        _atomic_write_text(
            st_json,
            json.dumps({"state": "reboot_required", "step": 7, "total_steps": 7, "finished_hm": "22:20", "reboot_required": True}),
            owner="",
        )
        s_reb = build_status(st_json, last_json, svc_check=lambda: (False, "inactive"))
        check(s_reb["state"] == "reboot_required" and s_reb["reboot_required"], "status: reboot_required")

        # 5f. error
        _atomic_write_text(
            st_json,
            json.dumps({"state": "error", "step": 1, "total_steps": 7, "error_msg": "Zu wenig freier Speicher"}),
            owner="",
        )
        s_err = build_status(st_json, last_json, svc_check=lambda: (False, "inactive"))
        check(s_err["state"] == "error" and "Speicher" in s_err["error_msg"], "status: error")

        # 5g. POST start (409 wenn laeuft, 200 ok, 500 sudo-fehler)
        d409, c409 = start_update(svc_check=lambda: (True, "activating"))
        check(c409 == 409 and not d409["ok"], "start: 409 when already running")
        d200, c200 = start_update(svc_check=lambda: (False, "inactive"), runner=lambda _c: (0, ""))
        check(c200 == 200 and d200["ok"] and d200["state"] == "starting", "start: 200 ok")
        d500, c500 = start_update(svc_check=lambda: (False, "inactive"), runner=lambda _c: (1, "sudo: a password is required"))
        check(c500 == 500 and not d500["ok"] and "sudoers" in d500["error"], "start: 500 sudoers hint")

        # 5h. UI-Injektion direkt unter apt Updates in Health-Check-Kachel (/pi)
        sample_pi = (
            '<!DOCTYPE html><html><body>'
            '<h1>🖥 System</h1>'
            '<div class="card">'
            '<div class="title">🩺 Health Check\n</div>'
            '<div style="margin-top:10px;font-size:0.88rem">'
            '<div style="display:flex;justify-content:space-between;gap:8px;padding:2px 0;border-bottom:1px solid #1e293b">'
            '<span style="color:#94a3b8">chrony</span><b style="color:#22c55e">tracking OK</b></div>'
            '<div style="display:flex;justify-content:space-between;gap:8px;padding:2px 0;border-bottom:1px solid #1e293b">'
            '<span style="color:#94a3b8">apt</span><b style="color:#ef4444">3 Updates</b></div>'
            '</div>'
            '</div>'
            '<div class="card"><div class="title">Datenquellen</div></div>'
            '</body></html>'
        )
        out_pi = inject_pi(sample_pi)
        idx_apt = out_pi.find(">3 Updates</b></div>")
        idx_box = out_pi.find('id="sysupdBox"')
        idx_next = out_pi.find('<div class="card"><div class="title">Datenquellen')
        check(idx_apt > 0 and idx_box > idx_apt and idx_box < idx_next, "UI injected directly after apt row inside Health Check card")
        check("System-Update starten" in out_pi and "Update-Protokoll anzeigen" in out_pi, "UI has button & collapsible log")
        check(inject_pi(out_pi) == out_pi, "UI injection is idempotent")

        # 5i. UI-Injektion Fallback ohne apt-Zeile
        sample_no_apt = (
            '<html><body><div class="card"><div class="title">🩺 Health Check</div>'
            '<div>Keine Daten</div></div><div class="card"><div class="title">Datenquellen</div></div></body></html>'
        )
        out_no_apt = inject_pi(sample_no_apt)
        check('id="sysupdBox"' in out_no_apt and out_no_apt.find('id="sysupdBox"') < out_no_apt.find("Datenquellen"), "UI fallback inside Health Check card")

        # 5j. Andere Seite unveraendert
        other_html = '<html><body><div class="card"><div class="title">Wetter</div></div></body></html>'
        check(inject_pi(other_html) == other_html, "non-HealthCheck HTML untouched")

    print(f"SELFTEST OK ({MARKER}): {passed}/{passed} Pruefungen bestanden")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Apply {MARKER} fuer Prepper-Dashboard")
    parser.add_argument("--selftest", action="store_true", help="Fuehrt vollstaendigen Offline-Selbsttest aus")
    parser.add_argument("--app-dir", default=DEFAULT_APP_DIR, help="Pfad zu prepper-dashboard")
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    if os.geteuid() != 0:
        print(f"FEHLER {MARKER}: Bitte mit sudo ausfuehren.", file=sys.stderr)
        return 1

    since_iso = datetime.datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M:%S")
    bdir = create_backup(args.app_dir)
    try:
        ares = apply_files(args.app_dir)
        _reload_and_restart()
        hres = run_healthcheck(args.app_dir, since_iso)
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc} -> starte automatischen Rollback ...", file=sys.stderr)
        rollback_from_backup(bdir, run_systemd=True)
        try:
            _run_cmd(["systemctl", "restart", DASH_SERVICE], timeout=60.0)
        except Exception:
            pass
        print(f"ROLLBACK ABGESCHLOSSEN aus {bdir}", file=sys.stderr)
        return 1

    print(
        f"OK {MARKER}: port={hres['port']}, boot={hres['boot_s']}s, "
        f"endpoints={hres['endpoints_ok']}/{hres['endpoints_total']}(200), "
        f"pi_widget={hres['pi_widget']}, sysupd_state={hres['sysupd_state']}, "
        f"visudo={ares['visudo']}, "
        f"alfa=active(version={hres['alfa_version']}, rss={hres['alfa_rss_mb']:.2f}MB), "
        f"tracebacks={hres['tracebacks']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
