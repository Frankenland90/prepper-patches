#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-fullcheck-update-v1.py (Marker: fullcheck-update-v1)

Aktualisiert /home/fmg/fullcheck.sh auf BND-Prepper idempotent und KRITIS-sicher:
  1. Ergaenzt per Marker (# === BEGIN fullcheck-update-v1 === / # === END fullcheck-update-v1 ===)
     4 neue, strikt lesende Pruef-Sektionen:
       - ALFA-Scanner & /drohnen (prepper-alfa.service, /run/prepper-alfa/status.json,
         alfa_wlan_config.json, alfa_oui_db.json, SQLite-Tabellen, 4 HTTP-Endpunkte)
       - USB-Hardening & USB-Guard (99-prepper-usb-stable.rules inkl. 174c/SSD-Schutz,
         prepper-usb-guard.timer, /usr/local/sbin/prepper-usb-guard, 4 Drop-ins)
       - System-Update-Button & Service (/usr/local/sbin/prepper-sysupdate.sh,
         prepper-sysupdate.service, /etc/sudoers.d/prepper-sysupdate, /api/system/sysupdate/status)
       - T-Beam / Wettersonden (tbeam_status.py Syntax/Import, Chasemapper UDP 55673, sonden_log)
  2. Aktualisiert automatisch alle Live-Datei-Pins (DASH_SHA16/DASH_BYTES, ZUS_SHA16/ZUS_BYTES,
     LAGE_SHA16/LAGE_BYTES, PUSH_SHA16/PUSH_BYTES, BOR6_SHA16/BOR6_BYTES).
  3. Alle bestehenden Pruefungen in fullcheck.sh bleiben zu 100 % unveraendert erhalten.
  4. Backup + automatischer Rollback bei Patch-/Syntaxfehler + Live-Testlauf nach Apply.

Aufruf:
  python3 -W error /tmp/apply-fullcheck-update-v1.py --selftest
  sudo python3 /tmp/apply-fullcheck-update-v1.py
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

MARKER = "fullcheck-update-v1"
BEGIN_MARKER = f"# === BEGIN {MARKER} ==="
END_MARKER = f"# === END {MARKER} ==="
BERLIN_TZ = ZoneInfo("Europe/Berlin")

DEFAULT_APP = "/home/fmg/prepper-dashboard"
DEFAULT_FULLCHECK = "/home/fmg/fullcheck.sh"
DEFAULT_BACKUP_DIR = "/home/fmg/prepper-patch-backups"
BIN_SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

TARGET_FC_VERSION = "2.13"

# Zu aktualisierende Datei-Pins: (dateiname_in_app, sha_var, bytes_var)
PIN_SPECS = (
    ("dashboard.py", "DASH_SHA16", "DASH_BYTES"),
    ("zusatzinfo.py", "ZUS_SHA16", "ZUS_BYTES"),
    ("lage_pages.py", "LAGE_SHA16", "LAGE_BYTES"),
    ("pushover_push.py", "PUSH_SHA16", "PUSH_BYTES"),
    ("blackout_radar.py", "BOR6_SHA16", "BOR6_BYTES"),
)


def _find_bin(name: str) -> str | None:
    try:
        found = shutil.which(name, path=BIN_SEARCH_PATH)
        if found:
            return found
        for d in ("/usr/sbin", "/sbin", "/usr/bin", "/bin", "/usr/local/sbin", "/usr/local/bin"):
            cand = os.path.join(d, name)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    except Exception:
        pass
    return None


def _find_fullcheck(explicit: str | None = None) -> str:
    if explicit:
        return os.path.abspath(explicit)
    candidates = [
        DEFAULT_FULLCHECK,
        "/home/fmg/prepper-dashboard/fullcheck.sh",
        os.path.join(os.path.expanduser("~"), "fullcheck.sh"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return DEFAULT_FULLCHECK


def _sha16_and_bytes(path: str) -> tuple[str, int] | None:
    try:
        if not os.path.isfile(path):
            return None
        h = hashlib.sha256()
        total = 0
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
                total += len(chunk)
        return h.hexdigest()[:16], total
    except Exception:
        return None


def _collect_live_pins(app_dir: str) -> dict[str, tuple[str, int]]:
    pins: dict[str, tuple[str, int]] = {}
    for fname, _sv, _bv in PIN_SPECS:
        info = _sha16_and_bytes(os.path.join(app_dir, fname))
        if info is not None:
            pins[fname] = info
    return pins


def _replace_shell_var(text: str, var_name: str, new_value: str) -> tuple[str, int]:
    """Aktualisiert beide gaengigen Shell-Formate fuer eine Pin-Variable:
       1) VAR="${FC_VAR:-alt}"  -> VAR="${FC_VAR:-neu}"
       2) VAR="alt" / VAR=alt   -> VAR="neu"
    """
    count = 0

    pat_fc = re.compile(
        rf'^([ \t]*{re.escape(var_name)}=\"\$\{{FC_{re.escape(var_name)}:-)([^}}"]*)(\}}\"[ \t]*(?:#.*)?)$',
        re.M,
    )

    def _sub_fc(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{m.group(1)}{new_value}{m.group(3)}"

    text = pat_fc.sub(_sub_fc, text)

    pat_plain = re.compile(
        rf'^([ \t]*{re.escape(var_name)}=)(?:"[^"\n$]*"|\'[^\'\n]*\'|[^\s#"$]+)((?:[ \t]+#.*)?)$',
        re.M,
    )

    def _sub_plain(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f'{m.group(1)}"{new_value}"{m.group(2)}'

    text = pat_plain.sub(_sub_plain, text)
    return text, count


def _build_new_section_block(zus_sha16: str, zus_bytes: str) -> str:
    """Erzeugt den idempotenten Bash-Block mit allen 4 neuen Check-Sektionen.
    Strikt nur lesend, set -u sicher, keine ungequoteten Variablen, keine Temp-Dateien.
    """
    lines = [
        BEGIN_MARKER,
        f'# Ergaenzt durch apply-fullcheck-update-v1.py ({MARKER})',
        '# Strikt nur lesend: keine Schreibzugriffe, keine Neustarts, keine POSTs, keine Temp-Dateien.',
        f'ZUS_SHA16="${{FC_ZUS_SHA16:-{zus_sha16}}}"',
        f'ZUS_BYTES="${{FC_ZUS_BYTES:-{zus_bytes}}}"',
        'ALFA_STATUS_FILE="${FC_ALFA_STATUS:-/run/prepper-alfa/status.json}"',
        'USB_UDEV_RULES="${FC_USB_UDEV_RULES:-/etc/udev/rules.d/99-prepper-usb-stable.rules}"',
        'USB_GUARD_BIN="${FC_USB_GUARD_BIN:-/usr/local/sbin/prepper-usb-guard}"',
        'SYSUPD_SCRIPT="${FC_SYSUPD_SCRIPT:-/usr/local/sbin/prepper-sysupdate.sh}"',
        'SYSUPD_UNIT="${FC_SYSUPD_UNIT:-/etc/systemd/system/prepper-sysupdate.service}"',
        'SYSUPD_SUDOERS="${FC_SYSUPD_SUDOERS:-/etc/sudoers.d/prepper-sysupdate}"',
        'SYSTEMD_ETC="${FC_SYSTEMD_ETC:-/etc/systemd/system}"',
        '',
        '# Zusatzinfo-Pin (zusatzinfo.py) pruefen, falls Datei installiert ist',
        'if [[ -f "$APP/zusatzinfo.py" && -n "$ZUS_SHA16" && "$ZUS_SHA16" != "none" ]]; then',
        '  if declare -F sha_soll >/dev/null 2>&1; then',
        '    sha_soll zusatzinfo.py "zusatzinfo.py sha16" "$ZUS_SHA16" "$ZUS_BYTES" warn',
        '  fi',
        'fi',
        '',
        '# ================================================================ 13) ALFA-Scanner & /drohnen',
        'section "ALFA-Scanner & /drohnen (alfa-stufe4d)"',
        'if have systemctl; then',
        '  _alfa_act="$(systemctl is-active prepper-alfa.service 2>/dev/null || true)"',
        '  if [[ "$_alfa_act" == "active" ]]; then',
        '    ok "prepper-alfa.service" "active"',
        '  else',
        '    fail "prepper-alfa.service" "Status: ${_alfa_act:-unbekannt}" "sudo systemctl status prepper-alfa.service pruefen."',
        '  fi',
        'else',
        '  skip "prepper-alfa.service" "systemctl fehlt"',
        'fi',
        '',
        'if [[ -r "$ALFA_STATUS_FILE" ]]; then',
        '  if have "$PYBIN"; then',
        '    _alfa_chk="$(timeout 10 "$PYBIN" - "$ALFA_STATUS_FILE" 2>/dev/null <<\'PYALFA\'',
        'import datetime, json, os, sys, time',
        'p = sys.argv[1]',
        'try:',
        '    st_stat = os.stat(p)',
        '    with open(p, "r", encoding="utf-8") as fh:',
        '        d = json.load(fh)',
        '    if not isinstance(d, dict):',
        '        print("ERR|status.json ist kein JSON-Objekt")',
        '        sys.exit(0)',
        '    now = time.time()',
        '    age_mtime = max(0.0, now - st_stat.st_mtime)',
        '    age_ts = age_mtime',
        '    ts_raw = d.get("ts")',
        '    if isinstance(ts_raw, str) and ts_raw:',
        '        try:',
        '            dt = datetime.datetime.fromisoformat(ts_raw)',
        '            age_ts = max(0.0, now - dt.timestamp())',
        '        except Exception:',
        '            pass',
        '    age = int(round(max(age_mtime, age_ts)))',
        '    bpf = bool(d.get("bpf_active") is True)',
        '    lerr = d.get("last_error")',
        '    lerr_s = "" if lerr is None else str(lerr).replace("|", "/").replace("\\n", " ").strip()[:160]',
        '    ver = str(d.get("version") or "?").replace("|", "/")[:40]',
        '    print(f"OK|{age}|{1 if bpf else 0}|{ver}|{lerr_s}")',
        'except Exception as exc:',
        '    print(f"ERR|{type(exc).__name__}: {str(exc)[:140]}")',
        'PYALFA',
        ')"',
        '    if [[ "$_alfa_chk" == OK\\|* ]]; then',
        '      IFS="|" read -r _a_tag _a_age _a_bpf _a_ver _a_err <<<"$_alfa_chk"',
        '      if [[ "$_a_age" =~ ^[0-9]+$ ]] && (( _a_age < 90 )); then',
        '        ok "ALFA status.json" "gueltiges JSON, frisch (${_a_age} s alt, version=${_a_ver})"',
        '      elif [[ "$_a_age" =~ ^[0-9]+$ ]] && (( _a_age <= 300 )); then',
        '        warn "ALFA status.json" "JSON gueltig, aber ${_a_age} s alt (> 90 s)" "Scanner-Takt pruefen (prepper-alfa.service)."',
        '      else',
        '        fail "ALFA status.json" "veraltet (${_a_age:-?} s alt)" "prepper-alfa.service aktualisiert status.json nicht."',
        '      fi',
        '      if [[ "$_a_bpf" == "1" ]]; then',
        '        ok "ALFA BPF-Filter" "bpf_active=true"',
        '      else',
        '        fail "ALFA BPF-Filter" "bpf_active=false" "Monitor-Interface/Kernel-Filter pruefen."',
        '      fi',
        '      if [[ -z "$_a_err" ]]; then',
        '        ok "ALFA last_error" "leer (kein Fehler)"',
        '      else',
        '        warn "ALFA last_error" "Fehler gemeldet: $(mask "$_a_err")" "Journal von prepper-alfa.service ansehen."',
        '      fi',
        '    else',
        '      fail "ALFA status.json" "${_alfa_chk#ERR|}" "Datei $ALFA_STATUS_FILE pruefen."',
        '    fi',
        '  else',
        '    skip "ALFA status.json" "$PYBIN fehlt"',
        '  fi',
        'else',
        '  fail "ALFA status.json" "$ALFA_STATUS_FILE fehlt oder nicht lesbar" "prepper-alfa.service pruefen."',
        'fi',
        '',
        'for _af in alfa_wlan_config.json alfa_oui_db.json; do',
        '  _afp="$APP/$_af"',
        '  if [[ ! -r "$_afp" ]]; then',
        '    fail "$_af" "fehlt oder nicht lesbar ($_afp)" "ALFA-Installation pruefen."',
        '  elif have "$PYBIN"; then',
        '    if timeout 10 "$PYBIN" -c "import json,sys; json.load(open(sys.argv[1], encoding=\'utf-8\'))" "$_afp" >/dev/null 2>&1; then',
        '      ok "$_af" "vorhanden, gueltiges JSON ($(stat -c %s -- "$_afp" 2>/dev/null || echo "?") Bytes)"',
        '    else',
        '      fail "$_af" "ungueltiges JSON ($_afp)" "JSON-Syntax in $_afp pruefen."',
        '    fi',
        '  else',
        '    info "$_af" "vorhanden ($PYBIN fehlt fuer JSON-Check)"',
        '  fi',
        'done',
        '',
        '_alfa_db="$APP/lagezentrum.db"',
        'if [[ -r "$_alfa_db" ]] && have "$PYBIN"; then',
        '  _alfa_tbl="$(timeout 10 "$PYBIN" - "$_alfa_db" 2>/dev/null <<\'PYATBL\'',
        'import sqlite3, sys',
        'req = ("alfa_passanten", "alfa_baseline", "alfa_events", "alfa_traffic_stats")',
        'try:',
        '    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=5.0)',
        '    try:',
        '        found = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type=\'table\'")}',
        '    finally:',
        '        con.close()',
        '    miss = [t for t in req if t not in found]',
        '    if not miss:',
        '        print("OK|" + ",".join(req))',
        '    else:',
        '        print("MISS|" + ",".join(miss))',
        'except Exception as exc:',
        '    print(f"ERR|{type(exc).__name__}: {str(exc)[:140]}")',
        'PYATBL',
        ')"',
        '  if [[ "$_alfa_tbl" == OK\\|* ]]; then',
        '    ok "SQLite ALFA-Tabellen" "alle 4 Tabellen vorhanden (${_alfa_tbl#OK|})"',
        '  elif [[ "$_alfa_tbl" == MISS\\|* ]]; then',
        '    fail "SQLite ALFA-Tabellen" "fehlende Tabellen: ${_alfa_tbl#MISS|}" "ALFA-Schema in lagezentrum.db pruefen."',
        '  else',
        '    warn "SQLite ALFA-Tabellen" "Lesefehler: ${_alfa_tbl#ERR|}" "lagezentrum.db pruefen."',
        '  fi',
        'else',
        '  warn "SQLite ALFA-Tabellen" "lagezentrum.db oder $PYBIN nicht verfuegbar" "Datenbankpfad pruefen."',
        'fi',
        '',
        'if have curl; then',
        '  for _aep in /drohnen /api/drohnen/live /api/drohnen/wlan /api/drohnen/wlan/passanten; do',
        '    http_get "$BASEURL$_aep" 8',
        '    if [[ "$HTTP_CODE" == "200" ]]; then',
        '      if [[ "$_aep" == /api/* ]] && have "$PYBIN"; then',
        '        if pf "$HTTP_BODY" | timeout 8 "$PYBIN" -c "import json,sys; json.load(sys.stdin)" >/dev/null 2>&1; then',
        '          ok "GET $_aep" "HTTP 200, JSON, ${HTTP_MS} ms"',
        '        else',
        '          fail "GET $_aep" "HTTP 200, aber ungueltiges JSON (${HTTP_MS} ms)" "Dashboard-Route $_aep pruefen."',
        '        fi',
        '      else',
        '        ok "GET $_aep" "HTTP 200 in ${HTTP_MS} ms"',
        '      fi',
        '    else',
        '      fail "GET $_aep" "HTTP $HTTP_CODE (curl rc $HTTP_RC, ${HTTP_MS} ms)" "Dashboard / ALFA-Route pruefen."',
        '    fi',
        '  done',
        'else',
        '  skip "ALFA HTTP-Endpunkte" "curl fehlt"',
        'fi',
        '',
        '# ================================================================ 14) USB-Hardening & USB-Guard',
        'section "USB-Hardening & USB-Guard (usb-hardening-v1)"',
        'if [[ -r "$USB_UDEV_RULES" ]]; then',
        '  _udev_174c="$(grep -E -v "^[[:space:]]*(#|$)" "$USB_UDEV_RULES" 2>/dev/null | grep -i -c "174c" || true)"',
        '  [[ "$_udev_174c" =~ ^[0-9]+$ ]] || _udev_174c=0',
        '  _udev_ssd=0',
        '  if grep -E -v "^[[:space:]]*(#|$)" "$USB_UDEV_RULES" 2>/dev/null | grep -q "2-2" && grep -E -v "^[[:space:]]*(#|$)" "$USB_UDEV_RULES" 2>/dev/null | grep -qE "bDeviceClass.*08|uas\\|usb-storage"; then',
        '    _udev_ssd=1',
        '  fi',
        '  if (( _udev_174c > 0 )); then',
        '    fail "udev 99-prepper-usb-stable" "VERBOTENE 174c-Regel gefunden (${_udev_174c}x)!" "ASMedia System-SSD (174c) darf niemals per udev-Regel angefasst werden."',
        '  elif (( _udev_ssd == 1 )); then',
        '    ok "udev 99-prepper-usb-stable" "vorhanden, keine 174c-Regel, System-SSD (Port 2-2/Mass-Storage) geschuetzt"',
        '  else',
        '    warn "udev 99-prepper-usb-stable" "vorhanden (keine 174c-Regel), aber SSD-Ausschluss (2-2/08) nicht erkannt" "Regeldatei pruefen."',
        '  fi',
        'else',
        '  fail "udev 99-prepper-usb-stable" "$USB_UDEV_RULES fehlt oder nicht lesbar" "apply-usb-hardening.py pruefen."',
        'fi',
        '',
        'if have systemctl; then',
        '  _ug_act="$(systemctl is-active prepper-usb-guard.timer 2>/dev/null || true)"',
        '  _ug_ena="$(systemctl is-enabled prepper-usb-guard.timer 2>/dev/null || true)"',
        '  if [[ "$_ug_act" == "active" && "$_ug_ena" == "enabled" ]]; then',
        '    ok "prepper-usb-guard.timer" "active & enabled"',
        '  elif [[ "$_ug_act" == "active" ]]; then',
        '    warn "prepper-usb-guard.timer" "active, aber enabled=${_ug_ena:-unbekannt}" "systemctl enable prepper-usb-guard.timer pruefen."',
        '  else',
        '    fail "prepper-usb-guard.timer" "active=${_ug_act:-unbekannt}, enabled=${_ug_ena:-unbekannt}" "USB-Guard-Timer pruefen."',
        '  fi',
        'else',
        '  skip "prepper-usb-guard.timer" "systemctl fehlt"',
        'fi',
        '',
        'if [[ -f "$USB_GUARD_BIN" && -x "$USB_GUARD_BIN" ]]; then',
        '  ok "prepper-usb-guard" "vorhanden & ausfuehrbar ($USB_GUARD_BIN)"',
        'else',
        '  fail "prepper-usb-guard" "$USB_GUARD_BIN fehlt oder nicht ausfuehrbar" "apply-usb-hardening.py pruefen."',
        'fi',
        '',
        '_drop_miss=""',
        '_drop_ok=0',
        'for _dsvc in prepper-alfa.service prepper-sdr.service prepper-icecast.service nut-driver@eaton.service; do',
        '  _dp="$SYSTEMD_ETC/${_dsvc}.d/90-usb-resilience.conf"',
        '  if [[ -s "$_dp" ]]; then',
        '    _drop_ok=$((_drop_ok + 1))',
        '  else',
        '    _drop_miss+=" $_dsvc"',
        '  fi',
        'done',
        'if (( _drop_ok == 4 )); then',
        '  ok "USB-Resilience Drop-ins" "alle 4/4 vorhanden (90-usb-resilience.conf)"',
        'else',
        '  fail "USB-Resilience Drop-ins" "${_drop_ok}/4 vorhanden; fehlend:${_drop_miss}" "apply-usb-hardening.py pruefen."',
        'fi',
        '',
        '# ================================================================ 15) System-Update-Button & Service',
        'section "System-Update-Button & Service (sysupdate-v1)"',
        'if [[ -f "$SYSUPD_SCRIPT" ]]; then',
        '  _su_meta="$(stat -c "%a %U:%G" -- "$SYSUPD_SCRIPT" 2>/dev/null || echo "? ?")"',
        '  _su_mode="${_su_meta%% *}"',
        '  _su_own="${_su_meta#* }"',
        '  if [[ "$_su_own" == "root:root" ]] && [[ "$_su_mode" =~ ^[57][0-7][0145]$ ]]; then',
        '    ok "prepper-sysupdate.sh" "vorhanden, ausfuehrbar ($_su_mode $_su_own)"',
        '  else',
        '    warn "prepper-sysupdate.sh" "Rechte/Besitzer unerwartet: $_su_mode $_su_own (Soll: 750 root:root)" "Rechte auf $SYSUPD_SCRIPT pruefen."',
        '  fi',
        'else',
        '  fail "prepper-sysupdate.sh" "$SYSUPD_SCRIPT fehlt" "apply-sysupdate-v1.py pruefen."',
        'fi',
        '',
        'if [[ -r "$SYSUPD_UNIT" ]]; then',
        '  ok "prepper-sysupdate.service" "Unit vorhanden ($SYSUPD_UNIT)"',
        'else',
        '  fail "prepper-sysupdate.service" "$SYSUPD_UNIT fehlt oder nicht lesbar" "apply-sysupdate-v1.py pruefen."',
        'fi',
        '',
        'if [[ -e "$SYSUPD_SUDOERS" ]]; then',
        '  _sd_meta="$(stat -c "%a %U:%G" -- "$SYSUPD_SUDOERS" 2>/dev/null || echo "? ?")"',
        '  _sd_mode="${_sd_meta%% *}"',
        '  _sd_own="${_sd_meta#* }"',
        '  if [[ -r "$SYSUPD_SUDOERS" ]]; then',
        '    _visudo_bin="$(command -v visudo 2>/dev/null || echo /usr/sbin/visudo)"',
        '    if [[ -x "$_visudo_bin" ]]; then',
        '      if timeout 10 "$_visudo_bin" -cf "$SYSUPD_SUDOERS" >/dev/null 2>&1; then',
        '        if [[ "$_sd_mode" == "440" && "$_sd_own" == "root:root" ]]; then',
        '          ok "sudoers prepper-sysupdate" "visudo -cf OK ($_sd_mode $_sd_own)"',
        '        else',
        '          warn "sudoers prepper-sysupdate" "visudo OK, aber Rechte $_sd_mode $_sd_own (Soll: 440 root:root)" "chmod 0440 / chown root:root pruefen."',
        '        fi',
        '      else',
        '        fail "sudoers prepper-sysupdate" "visudo -cf FEHLGESCHLAGEN fuer $SYSUPD_SUDOERS" "Syntax sofort pruefen!"',
        '      fi',
        '    else',
        '      ok "sudoers prepper-sysupdate" "vorhanden ($_sd_mode $_sd_own; visudo nicht im PATH)"',
        '    fi',
        '  else',
        '    if [[ "$_sd_mode" == "440" && "$_sd_own" == "root:root" ]]; then',
        '      ok "sudoers prepper-sysupdate" "vorhanden ($_sd_mode $_sd_own; visudo-Syntaxcheck nur als root/--sudo)"',
        '    else',
        '      warn "sudoers prepper-sysupdate" "vorhanden, Rechte $_sd_mode $_sd_own (Soll: 440 root:root)" "Mit sudo pruefen."',
        '    fi',
        '  fi',
        'else',
        '  fail "sudoers prepper-sysupdate" "$SYSUPD_SUDOERS fehlt" "apply-sysupdate-v1.py pruefen."',
        'fi',
        '',
        'if have curl; then',
        '  http_get "$BASEURL/api/system/sysupdate/status" 8',
        '  if [[ "$HTTP_CODE" == "200" ]]; then',
        '    if have "$PYBIN"; then',
        '      _su_st="$(pf "$HTTP_BODY" | timeout 8 "$PYBIN" -c "import json,sys; d=json.load(sys.stdin); print(d[\'state\']) if isinstance(d,dict) and \'state\' in d else sys.exit(2)" 2>/dev/null || true)"',
        '      if [[ -n "$_su_st" ]]; then',
        '        ok "GET /api/system/sysupdate/status" "HTTP 200, JSON, state=${_su_st}, ${HTTP_MS} ms"',
        '      else',
        '        fail "GET /api/system/sysupdate/status" "HTTP 200, aber JSON ohne Feld state" "sysupdate-Route pruefen."',
        '      fi',
        '    else',
        '      ok "GET /api/system/sysupdate/status" "HTTP 200 in ${HTTP_MS} ms"',
        '    fi',
        '  else',
        '    fail "GET /api/system/sysupdate/status" "HTTP $HTTP_CODE (curl rc $HTTP_RC, ${HTTP_MS} ms)" "Dashboard / sysupdate-Route pruefen."',
        '  fi',
        'else',
        '  skip "GET /api/system/sysupdate/status" "curl fehlt"',
        'fi',
        '',
        '# ================================================================ 16) T-Beam / Wettersonden',
        'section "T-Beam / Wettersonden (Chasemapper UDP 55673)"',
        '_tb_file="$APP/tbeam_status.py"',
        'if [[ -r "$_tb_file" ]]; then',
        '  if have "$PYBIN"; then',
        '    _tb_chk="$(SONDE_UDP_NO_THREAD=1 PYTHONDONTWRITEBYTECODE=1 timeout 10 "$PYBIN" - "$APP" "$_tb_file" 2>/dev/null <<\'PYTBEAM\'',
        'import ast, importlib.util, sys',
        'app_dir, tb_path = sys.argv[1], sys.argv[2]',
        'try:',
        '    with open(tb_path, "r", encoding="utf-8") as fh:',
        '        src = fh.read()',
        '    ast.parse(src, filename=tb_path)',
        '    if app_dir not in sys.path:',
        '        sys.path.insert(0, app_dir)',
        '    spec = importlib.util.spec_from_file_location("tbeam_status_fc_chk", tb_path)',
        '    if spec is None or spec.loader is None:',
        '        print("ERR|ModuleSpec konnte nicht geladen werden")',
        '    else:',
        '        mod = importlib.util.module_from_spec(spec)',
        '        spec.loader.exec_module(mod)',
        '        marker = getattr(mod, "MARKER", "?")',
        '        print(f"OK|marker={marker}")',
        'except Exception as exc:',
        '    print(f"ERR|{type(exc).__name__}: {str(exc)[:140]}")',
        'PYTBEAM',
        ')"',
        '    if [[ "$_tb_chk" == OK\\|* ]]; then',
        '      ok "tbeam_status.py" "vorhanden, Syntax & Import OK (${_tb_chk#OK|})"',
        '    else',
        '      fail "tbeam_status.py" "Syntax-/Importfehler: ${_tb_chk#ERR|}" "tbeam_status.py pruefen."',
        '    fi',
        '  else',
        '    ok "tbeam_status.py" "vorhanden ($PYBIN fehlt fuer Import-Check)"',
        '  fi',
        'else',
        '  warn "tbeam_status.py" "$_tb_file fehlt" "Nur Technik-Hinweis; falls T-Beam-Kachel installiert sein soll, pruefen."',
        'fi',
        '',
        '_sonde_port="55673"',
        'if [[ -r "$APP/config.py" ]]; then',
        '  _sp_line="$(grep -E "^[[:space:]]*SONDE_UDP_PORT[[:space:]]*=[[:space:]]*[0-9]+" "$APP/config.py" 2>/dev/null | head -n 1 || true)"',
        '  if [[ "$_sp_line" =~ SONDE_UDP_PORT[[:space:]]*=[[:space:]]*([0-9]+) ]]; then',
        '    _sonde_port="${BASH_REMATCH[1]}"',
        '  fi',
        'fi',
        'if [[ "$_sonde_port" == "0" ]]; then',
        '  info "Chasemapper UDP-Listener" "per config.py deaktiviert (SONDE_UDP_PORT=0)"',
        'elif have ss; then',
        '  if ss -uln 2>/dev/null | grep -qE "[:.]${_sonde_port}[[:space:]]"; then',
        '    ok "Chasemapper UDP $_sonde_port" "UDP-Listener aktiv (bereit fuer Sonden-Pakete)"',
        '  else',
        '    warn "Chasemapper UDP $_sonde_port" "UDP-Port $_sonde_port lauscht derzeit nicht (kein FEHLER ohne aktive Sonde)" "Dashboard-Journal nach sonde_udp pruefen."',
        '  fi',
        'else',
        '  info "Chasemapper UDP $_sonde_port" "ss fehlt (Port-Check uebersprungen)"',
        'fi',
        '',
        'if [[ -r "$APP/lagezentrum.db" ]] && have "$PYBIN"; then',
        '  _tb_db="$(timeout 10 "$PYBIN" - "$APP/lagezentrum.db" 2>/dev/null <<\'PYTBDB\'',
        'import sqlite3, sys',
        'try:',
        '    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=5.0)',
        '    try:',
        '        row = con.execute("SELECT name FROM sqlite_master WHERE type=\'table\' AND name=\'sonden_log\'").fetchone()',
        '        if row:',
        '            cnt = con.execute("SELECT COUNT(*) FROM sonden_log").fetchone()[0]',
        '            print(f"OK|{cnt}")',
        '        else:',
        '            print("NONE")',
        '    finally:',
        '        con.close()',
        'except Exception as exc:',
        '    print(f"ERR|{type(exc).__name__}: {str(exc)[:120]}")',
        'PYTBDB',
        ')"',
        '  if [[ "$_tb_db" == OK\\|* ]]; then',
        '    ok "SQLite sonden_log" "Tabelle vorhanden (${_tb_db#OK|} Eintraege)"',
        '  elif [[ "$_tb_db" == "NONE" ]]; then',
        '    info "SQLite sonden_log" "Tabelle noch nicht angelegt (erscheint beim ersten Sonden-Empfang)"',
        '  else',
        '    warn "SQLite sonden_log" "Lesefehler: ${_tb_db#ERR|}" "lagezentrum.db pruefen."',
        '  fi',
        'fi',
        END_MARKER,
    ]
    return "\n".join(lines) + "\n"


def patch_fullcheck_text(orig_text: str, app_dir: str) -> tuple[str, dict[str, object]]:
    """Wendet Marker-Block und Live-Pin-Aktualisierung rein im Speicher an."""
    pins = _collect_live_pins(app_dir)
    zus_info = pins.get("zusatzinfo.py")
    zus_sha16 = zus_info[0] if zus_info else "none"
    zus_bytes = str(zus_info[1]) if zus_info else "0"

    new_block = _build_new_section_block(zus_sha16, zus_bytes)
    text = orig_text

    # 1. Marker-Block idempotent einfuegen oder ersetzen
    if BEGIN_MARKER in text and END_MARKER in text:
        pat_block = re.compile(
            re.escape(BEGIN_MARKER) + r".*?" + re.escape(END_MARKER) + r"\n?",
            re.S,
        )
        matches = list(pat_block.finditer(text))
        if len(matches) != 1:
            raise RuntimeError(f"Unerwartete Anzahl Marker-Bloecke in fullcheck.sh: {len(matches)}")
        text = pat_block.sub(lambda _m: new_block, text, count=1)
    elif BEGIN_MARKER in text or END_MARKER in text:
        raise RuntimeError("Unvollstaendiger Marker-Block in fullcheck.sh gefunden (nur BEGIN oder END).")
    else:
        anchor_summary = "# ================================================================ Zusammenfassung"
        anchor_elapsed = "ELAPSED=$((SECONDS - T0))"
        if anchor_summary in text:
            idx = text.index(anchor_summary)
            prefix = text[:idx]
            if not prefix.endswith("\n\n"):
                prefix = prefix.rstrip("\n") + "\n\n"
            text = prefix + new_block + "\n" + text[idx:]
        elif anchor_elapsed in text:
            idx = text.index(anchor_elapsed)
            prefix = text[:idx]
            if not prefix.endswith("\n\n"):
                prefix = prefix.rstrip("\n") + "\n\n"
            text = prefix + new_block + "\n" + text[idx:]
        else:
            raise RuntimeError("Konnte Einfuege-Anker ('Zusammenfassung' / 'ELAPSED=') in fullcheck.sh nicht finden.")

    # 2. Live-Pins in der gesamten Datei aktualisieren (beide Shell-Formate)
    updated_pins: dict[str, str] = {}
    for fname, sha_var, bytes_var in PIN_SPECS:
        if fname not in pins:
            continue
        sha16, nbytes = pins[fname]
        text, c1 = _replace_shell_var(text, sha_var, sha16)
        text, c2 = _replace_shell_var(text, bytes_var, str(nbytes))
        if c1 > 0 or c2 > 0:
            updated_pins[fname] = f"{sha16}/{nbytes}"

    # 3. FC_VERSION idempotent aktualisieren
    text, _ = _replace_shell_var(text, "FC_VERSION", TARGET_FC_VERSION)

    meta: dict[str, object] = {
        "pins": updated_pins,
        "dash_pin": updated_pins.get("dashboard.py", "n/a"),
        "zus_pin": updated_pins.get("zusatzinfo.py", "n/a"),
    }
    return text, meta


def _write_atomic(path: str, content: str, mode: int = 0o755, preserve_owner_of: str | None = None) -> None:
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".fc_patch_", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.chmod(tmp_path, mode)
        if os.geteuid() == 0:
            uid, gid = -1, -1
            if preserve_owner_of and os.path.exists(preserve_owner_of):
                st = os.stat(preserve_owner_of)
                uid, gid = st.st_uid, st.st_gid
            else:
                try:
                    pw = pwd.getpwnam("fmg")
                    uid, gid = pw.pw_uid, pw.pw_gid
                except KeyError:
                    pass
            if uid != -1 and gid != -1:
                os.chown(tmp_path, uid, gid)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except Exception:
            pass
        raise


def _check_bash_syntax(path: str) -> None:
    bash_bin = _find_bin("bash") or "/bin/bash"
    res = subprocess.run(
        [bash_bin, "-n", path],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        raise RuntimeError(f"bash -n fehlgeschlagen (rc={res.returncode}): {(res.stderr or res.stdout).strip()[:300]}")


def _check_fc_selftest(path: str) -> None:
    bash_bin = _find_bin("bash") or "/bin/bash"
    res = subprocess.run(
        [bash_bin, path, "--selftest"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if res.returncode != 0:
        raise RuntimeError(f"fullcheck --selftest fehlgeschlagen (rc={res.returncode}): {(res.stderr or res.stdout).strip()[:300]}")


def _parse_fullcheck_output(stdout: str) -> tuple[int, int, int, list[str]]:
    n_ok = n_warn = n_fail = -1
    m = re.search(r"Ergebnis:\s*(\d+)\s*OK,\s*(\d+)\s*HINWEIS,\s*(\d+)\s*FEHLER", stdout)
    if m:
        n_ok, n_warn, n_fail = int(m.group(1)), int(m.group(2)), int(m.group(3))
    issues: list[str] = []
    for line in stdout.splitlines():
        if line.startswith("[FEHLER") or line.startswith("[HINWEIS"):
            issues.append(line.strip())
    return n_ok, n_warn, n_fail, issues


def apply_patch(
    fullcheck_path: str,
    app_dir: str,
    backup_root: str,
    run_live: bool = True,
) -> dict[str, object]:
    if not os.path.isfile(fullcheck_path):
        raise FileNotFoundError(f"fullcheck.sh nicht gefunden: {fullcheck_path}")

    ts = datetime.datetime.now(BERLIN_TZ).strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(backup_root, f"{MARKER}-{ts}")
    suffix = 0
    while True:
        cand = backup_dir if suffix == 0 else f"{backup_dir}-{suffix}"
        try:
            os.makedirs(cand, exist_ok=False)
            backup_dir = cand
            break
        except FileExistsError:
            suffix += 1
    backup_file = os.path.join(backup_dir, "fullcheck.sh")

    with open(fullcheck_path, "rb") as orig_fh:
        orig_bytes = orig_fh.read()
    with open(backup_file, "wb") as bf:
        bf.write(orig_bytes)

    orig_stat = os.stat(fullcheck_path)
    orig_mode = stat.S_IMODE(orig_stat.st_mode) or 0o755
    target_mode = orig_mode | 0o755 if (orig_mode & 0o111) == 0 else orig_mode

    try:
        orig_text = orig_bytes.decode("utf-8")
        patched_text, meta = patch_fullcheck_text(orig_text, app_dir)
        _write_atomic(fullcheck_path, patched_text, mode=target_mode, preserve_owner_of=fullcheck_path)
        _check_bash_syntax(fullcheck_path)
        _check_fc_selftest(fullcheck_path)
    except Exception as exc:
        # Automatischer Byte-fuer-Byte Rollback
        try:
            d = os.path.dirname(os.path.abspath(fullcheck_path)) or "."
            fd, tmp_rb = tempfile.mkstemp(prefix=".fc_rb_", dir=d)
            with os.fdopen(fd, "wb") as fh:
                fh.write(orig_bytes)
            os.chmod(tmp_rb, orig_mode)
            if os.geteuid() == 0:
                os.chown(tmp_rb, orig_stat.st_uid, orig_stat.st_gid)
            os.replace(tmp_rb, fullcheck_path)
        except Exception as rb_exc:
            raise RuntimeError(f"Patch fehlgeschlagen ({exc}) UND Rollback fehlgeschlagen ({rb_exc})") from exc
        raise RuntimeError(f"Patch fehlgeschlagen (Rollback erfolgreich ausgefuehrt): {exc}") from exc

    result: dict[str, object] = {
        "backup_dir": backup_dir,
        "backup_file": backup_file,
        "dash_pin": meta["dash_pin"],
        "zus_pin": meta["zus_pin"],
        "pins": meta["pins"],
        "bash_n": "ok",
    }

    if run_live:
        bash_bin = _find_bin("bash") or "/bin/bash"
        res = subprocess.run(
            [bash_bin, fullcheck_path, "--no-color"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        n_ok, n_warn, n_fail, issues = _parse_fullcheck_output(res.stdout)
        result.update(
            {
                "fullcheck_rc": res.returncode,
                "pass": n_ok,
                "warn": n_warn,
                "fail": n_fail,
                "issues": issues,
            }
        )

    return result


def run_selftest() -> int:
    """Vollstaendiger Selbsttest gegen echte Kopien im Temp-Verzeichnis."""
    checks_passed = 0

    def _assert(cond: bool, msg: str) -> None:
        nonlocal checks_passed
        if not cond:
            raise AssertionError(f"SELFTEST FAIL: {msg}")
        checks_passed += 1

    fc_candidates = [
        "/workspace/kaeswasser-sync/tree/fullcheck.sh",
        DEFAULT_FULLCHECK,
    ]
    dash_candidates = [
        "/workspace/kaeswasser-sync/tree/dashboard.py",
        os.path.join(DEFAULT_APP, "dashboard.py"),
    ]
    zus_candidates = [
        "/workspace/kaeswasser-sync/tree/zusatzinfo.py",
        os.path.join(DEFAULT_APP, "zusatzinfo.py"),
    ]
    tb_candidates = [
        "/workspace/kaeswasser-sync/tree/tbeam_status.py",
        os.path.join(DEFAULT_APP, "tbeam_status.py"),
    ]

    src_fc = next((p for p in fc_candidates if os.path.isfile(p)), None)
    src_dash = next((p for p in dash_candidates if os.path.isfile(p)), None)
    src_zus = next((p for p in zus_candidates if os.path.isfile(p)), None)
    src_tb = next((p for p in tb_candidates if os.path.isfile(p)), None)

    _assert(src_fc is not None, "Keine echte fullcheck.sh fuer Selftest gefunden")
    _assert(src_dash is not None, "Keine echte dashboard.py fuer Selftest gefunden")
    _assert(src_zus is not None, "Keine echte zusatzinfo.py fuer Selftest gefunden")

    with tempfile.TemporaryDirectory(prefix="fc_selftest_") as tmp:
        app_dir = os.path.join(tmp, "app")
        bak_dir = os.path.join(tmp, "backups")
        os.makedirs(app_dir, exist_ok=True)
        os.makedirs(bak_dir, exist_ok=True)

        fc_copy = os.path.join(tmp, "fullcheck.sh")
        shutil.copy2(src_fc, fc_copy)
        os.chmod(fc_copy, 0o755)
        shutil.copy2(src_dash, os.path.join(app_dir, "dashboard.py"))
        shutil.copy2(src_zus, os.path.join(app_dir, "zusatzinfo.py"))
        if src_tb:
            shutil.copy2(src_tb, os.path.join(app_dir, "tbeam_status.py"))

        with open(fc_copy, "rb") as fh:
            orig_bytes = fh.read()
        dash_info = _sha16_and_bytes(os.path.join(app_dir, "dashboard.py"))
        zus_info = _sha16_and_bytes(os.path.join(app_dir, "zusatzinfo.py"))
        _assert(dash_info is not None and zus_info is not None, "SHA16/Bytes berechenbar")
        exp_dash_sha, exp_dash_sz = dash_info  # type: ignore[misc]
        exp_zus_sha, exp_zus_sz = zus_info  # type: ignore[misc]

        # 1. Erster Apply
        r1 = apply_patch(fc_copy, app_dir, bak_dir, run_live=False)
        with open(fc_copy, "rb") as fh:
            patched1 = fh.read()
        patched1_txt = patched1.decode("utf-8")

        _assert(r1["bash_n"] == "ok", "1. Apply: bash -n muss OK sein")
        _assert(patched1 != orig_bytes, "1. Apply muss fullcheck.sh veraendern")
        _assert(patched1_txt.count(BEGIN_MARKER) == 1, "Genau 1 BEGIN-Marker")
        _assert(patched1_txt.count(END_MARKER) == 1, "Genau 1 END-Marker")

        # 2. Pins pruefen
        _assert(f'DASH_SHA16="${{FC_DASH_SHA16:-{exp_dash_sha}}}"' in patched1_txt, "DASH_SHA16 korrekt aktualisiert")
        _assert(f'DASH_BYTES="${{FC_DASH_BYTES:-{exp_dash_sz}}}"' in patched1_txt, "DASH_BYTES korrekt aktualisiert")
        _assert(f'ZUS_SHA16="${{FC_ZUS_SHA16:-{exp_zus_sha}}}"' in patched1_txt, "ZUS_SHA16 korrekt aktualisiert")
        _assert(f'ZUS_BYTES="${{FC_ZUS_BYTES:-{exp_zus_sz}}}"' in patched1_txt, "ZUS_BYTES korrekt aktualisiert")
        _assert(f'FC_VERSION="{TARGET_FC_VERSION}"' in patched1_txt, "FC_VERSION aktualisiert")

        # 3. Beide Shell-Formate fuer Pin-Update testen
        plain_sample = 'DASH_SHA16="0000000000000000"\nDASH_BYTES=123\nZUS_SHA16=abcdef\nZUS_BYTES="99"\n'
        p_out, c_a = _replace_shell_var(plain_sample, "DASH_SHA16", exp_dash_sha)
        p_out, c_b = _replace_shell_var(p_out, "DASH_BYTES", str(exp_dash_sz))
        p_out, c_c = _replace_shell_var(p_out, "ZUS_SHA16", exp_zus_sha)
        p_out, c_d = _replace_shell_var(p_out, "ZUS_BYTES", str(exp_zus_sz))
        _assert(c_a == 1 and c_b == 1 and c_c == 1 and c_d == 1, "Beide Shell-Formate (Plain + Quoted) aktualisierbar")
        _assert(f'DASH_SHA16="{exp_dash_sha}"' in p_out and f'DASH_BYTES="{exp_dash_sz}"' in p_out, "Plain-Format DASH korrekt")
        _assert(f'ZUS_SHA16="{exp_zus_sha}"' in p_out and f'ZUS_BYTES="{exp_zus_sz}"' in p_out, "Plain-Format ZUS korrekt")

        # 4. Alle 4 neuen Sektionen vorhanden & eindeutig
        for sec in (
            'section "ALFA-Scanner & /drohnen (alfa-stufe4d)"',
            'section "USB-Hardening & USB-Guard (usb-hardening-v1)"',
            'section "System-Update-Button & Service (sysupdate-v1)"',
            'section "T-Beam / Wettersonden (Chasemapper UDP 55673)"',
        ):
            _assert(patched1_txt.count(sec) == 1, f"Sektion genau 1x vorhanden: {sec}")

        # 5. Bestehende Sektionen unveraendert erhalten
        for old_sec in (
            'section "System"',
            'section "Dienste (systemd)"',
            'section "Patch-Stand (Soll: Apply-Basis 14.11.2026, Blackout Schritt 6/7)"',
            'section "Sicherheit (nur Rechte und Vorhandensein, nie Inhalte)"',
            'section "Aufraeumen (nur Information)"',
        ):
            _assert(patched1_txt.count(old_sec) == 1, f"Bestehende Sektion erhalten: {old_sec}")

        # 6. Keine falschen Ports (8000/8080 fuer Dashboard) & wichtige Pfade enthalten
        block_only = patched1_txt[patched1_txt.index(BEGIN_MARKER):patched1_txt.index(END_MARKER)]
        _assert(":8000" not in block_only and ":8080" not in block_only, "Keine falschen Dashboard-Ports 8000/8080")
        for needle in (
            "prepper-alfa.service",
            "/run/prepper-alfa/status.json",
            "alfa_wlan_config.json",
            "alfa_oui_db.json",
            "alfa_passanten",
            "alfa_baseline",
            "alfa_events",
            "/api/drohnen/wlan/passanten",
            "99-prepper-usb-stable.rules",
            "174c",
            "prepper-usb-guard.timer",
            "/usr/local/sbin/prepper-usb-guard",
            "90-usb-resilience.conf",
            "nut-driver@eaton.service",
            "/usr/local/sbin/prepper-sysupdate.sh",
            "/etc/systemd/system/prepper-sysupdate.service",
            "/etc/sudoers.d/prepper-sysupdate",
            "/api/system/sysupdate/status",
            "tbeam_status.py",
            "55673",
            "sonden_log",
        ):
            _assert(needle in block_only, f"Pflicht-Element im Patch-Block enthalten: {needle}")

        # 7. Zweiter Apply -> Byte-fuer-Byte Idempotenz!
        r2 = apply_patch(fc_copy, app_dir, bak_dir, run_live=False)
        with open(fc_copy, "rb") as fh:
            patched2 = fh.read()
        _assert(r2["bash_n"] == "ok", "2. Apply: bash -n OK")
        _assert(patched2 == patched1, "2x Apply muss Byte-fuer-Byte identisch sein (Idempotenz)")

        # 8. Rollback-Test: simuliere absichtlich korrupten Bash-Code und verifiziere Byte-fuer-Byte Rollback
        orig_builder = globals()["_build_new_section_block"]
        try:
            globals()["_build_new_section_block"] = lambda _a, _b: f"{BEGIN_MARKER}\nif [[ true; then\n{END_MARKER}\n"
            rb_raised = False
            try:
                apply_patch(fc_copy, app_dir, bak_dir, run_live=False)
            except RuntimeError as exc:
                rb_raised = "Rollback erfolgreich" in str(exc)
            _assert(rb_raised, "Syntaxfehler muss Rollback ausloesen")
            with open(fc_copy, "rb") as fh:
                after_rb = fh.read()
            _assert(after_rb == patched2, "Nach Rollback muss Datei Byte-fuer-Byte dem Stand davor entsprechen")
        finally:
            globals()["_build_new_section_block"] = orig_builder

        # 9. Vollstaendiger Rollback auf Ursprungs-fullcheck.sh aus Backup
        shutil.copy2(str(r1["backup_file"]), fc_copy)
        with open(fc_copy, "rb") as fh:
            restored_orig = fh.read()
        _assert(restored_orig == orig_bytes, "Backup enthaelt exakte Byte-fuer-Byte Ursprungsdatei")

        # 10. Nochmals sauber anwenden und bash-Lauf gegen gemockte Umgebung testen (keine set -u Fehler!)
        apply_patch(fc_copy, app_dir, bak_dir, run_live=False)
        mock_dir = os.path.join(tmp, "mock")
        os.makedirs(mock_dir, exist_ok=True)
        with open(os.path.join(app_dir, "alfa_wlan_config.json"), "w", encoding="utf-8") as fh:
            json.dump({"home_ssids": ["Kaeswasser-Ost"]}, fh)
        with open(os.path.join(app_dir, "alfa_oui_db.json"), "w", encoding="utf-8") as fh:
            json.dump({"001122": {"vendor": "Test"}}, fh)
        alfa_st_path = os.path.join(mock_dir, "alfa_status.json")
        with open(alfa_st_path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "ts": datetime.datetime.now(BERLIN_TZ).isoformat(timespec="seconds"),
                    "bpf_active": True,
                    "last_error": None,
                    "version": "alfa-stufe4d",
                },
                fh,
            )
        db_path = os.path.join(app_dir, "lagezentrum.db")
        con = sqlite3.connect(db_path)
        for t in ("alfa_passanten", "alfa_baseline", "alfa_events", "alfa_traffic_stats", "sonden_log"):
            con.execute(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY)")
        con.commit()
        con.close()

        udev_p = os.path.join(mock_dir, "99-prepper-usb-stable.rules")
        with open(udev_p, "w", encoding="utf-8") as fh:
            fh.write('# Schutz fuer System-SSD\nKERNEL=="2-2|2-2:*", GOTO="end"\nATTR{bDeviceClass}=="08", GOTO="end"\n')
        guard_p = os.path.join(mock_dir, "prepper-usb-guard")
        with open(guard_p, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(guard_p, 0o755)
        etc_sd = os.path.join(mock_dir, "systemd")
        for svc in ("prepper-alfa.service", "prepper-sdr.service", "prepper-icecast.service", "nut-driver@eaton.service"):
            d = os.path.join(etc_sd, f"{svc}.d")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "90-usb-resilience.conf"), "w", encoding="utf-8") as fh:
                fh.write("[Service]\nRestart=always\n")
        su_sh = os.path.join(mock_dir, "prepper-sysupdate.sh")
        with open(su_sh, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(su_sh, 0o750)
        su_unit = os.path.join(mock_dir, "prepper-sysupdate.service")
        with open(su_unit, "w", encoding="utf-8") as fh:
            fh.write("[Unit]\nDescription=Test\n")
        su_sudo = os.path.join(mock_dir, "prepper-sysupdate.sudoers")
        with open(su_sudo, "w", encoding="utf-8") as fh:
            fh.write("fmg ALL=(root) NOPASSWD: /usr/bin/systemctl start --no-block prepper-sysupdate.service\n")
        os.chmod(su_sudo, 0o440)

        env = os.environ.copy()
        env.update(
            {
                "FC_APP": app_dir,
                "FC_ALFA_STATUS": alfa_st_path,
                "FC_USB_UDEV_RULES": udev_p,
                "FC_USB_GUARD_BIN": guard_p,
                "FC_SYSTEMD_ETC": etc_sd,
                "FC_SYSUPD_SCRIPT": su_sh,
                "FC_SYSUPD_UNIT": su_unit,
                "FC_SYSUPD_SUDOERS": su_sudo,
                "FC_BUDGET_S": "5",
            }
        )
        bash_bin = _find_bin("bash") or "/bin/bash"
        run_res = subprocess.run(
            [bash_bin, fc_copy, "--kurz", "--no-color"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        _assert("unbound variable" not in run_res.stderr, f"Kein set -u Fehler: {run_res.stderr[:200]}")
        _assert("syntax error" not in run_res.stderr.lower(), f"Kein Bash-Syntaxfehler: {run_res.stderr[:200]}")
        _assert("ALFA-Scanner & /drohnen (alfa-stufe4d)" in run_res.stdout, "ALFA-Sektion im Lauf ausgegeben")
        _assert("USB-Hardening & USB-Guard (usb-hardening-v1)" in run_res.stdout, "USB-Sektion im Lauf ausgegeben")
        _assert("System-Update-Button & Service (sysupdate-v1)" in run_res.stdout, "Sysupdate-Sektion im Lauf ausgegeben")
        _assert("T-Beam / Wettersonden (Chasemapper UDP 55673)" in run_res.stdout, "T-Beam-Sektion im Lauf ausgegeben")
        _assert("[OK     ] ALFA status.json" in run_res.stdout, "ALFA status.json OK im Mock-Lauf")
        _assert("[OK     ] ALFA BPF-Filter" in run_res.stdout, "ALFA BPF-Filter OK im Mock-Lauf")
        _assert("[OK     ] ALFA last_error" in run_res.stdout, "ALFA last_error OK im Mock-Lauf")
        _assert("[OK     ] SQLite ALFA-Tabellen" in run_res.stdout, "SQLite ALFA-Tabellen OK im Mock-Lauf")
        _assert("[OK     ] udev 99-prepper-usb-stable" in run_res.stdout, "udev SSD-Schutz OK im Mock-Lauf")
        _assert("[OK     ] USB-Resilience Drop-ins" in run_res.stdout, "4/4 Drop-ins OK im Mock-Lauf")
        _assert("[OK     ] SQLite sonden_log" in run_res.stdout, "SQLite sonden_log OK im Mock-Lauf")
        if src_tb:
            _assert("[OK     ] tbeam_status.py" in run_res.stdout, "tbeam_status.py Syntax & Import OK im Mock-Lauf")

        # 11. Negativ-Test: 174c in udev-Regel MUSS als FEHLER erkannt werden!
        with open(udev_p, "a", encoding="utf-8") as fh:
            fh.write('ATTR{idVendor}=="174c", ATTR{power/control}="on"\n')
        neg_res = subprocess.run(
            [bash_bin, fc_copy, "--kurz", "--no-color"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        _assert("[FEHLER ] udev 99-prepper-usb-stable" in neg_res.stdout, "174c-Regel muss als FEHLER erkannt werden")

    print(f"SELFTEST OK ({MARKER}): {checks_passed}/{checks_passed} Pruefungen bestanden.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Patch {MARKER} fuer /home/fmg/fullcheck.sh")
    parser.add_argument("--selftest", action="store_true", help="Fuehrt vollstaendigen Selbsttest im Temp-Verzeichnis aus")
    parser.add_argument("--fullcheck", default=None, help="Pfad zu fullcheck.sh (Default: /home/fmg/fullcheck.sh)")
    parser.add_argument("--app", default=DEFAULT_APP, help="Pfad zum Prepper-Dashboard (Default: /home/fmg/prepper-dashboard)")
    parser.add_argument("--backup-dir", default=DEFAULT_BACKUP_DIR, help="Backup-Basisverzeichnis")
    parser.add_argument("--no-live-run", action="store_true", help="Keinen Live-Lauf von fullcheck.sh nach dem Patch starten")
    args = parser.parse_args(argv)

    if args.selftest:
        return run_selftest()

    fc_path = _find_fullcheck(args.fullcheck)
    res = apply_patch(
        fullcheck_path=fc_path,
        app_dir=args.app,
        backup_root=args.backup_dir,
        run_live=not args.no_live_run,
    )

    if args.no_live_run:
        print(
            f"OK {MARKER}: bash_n={res['bash_n']}, fullcheck_rc=skipped, "
            f"pass=n/a, warn=n/a, fail=n/a, dash_pin={res['dash_pin']}, zus_pin={res['zus_pin']}"
        )
        return 0

    print(
        f"OK {MARKER}: bash_n={res['bash_n']}, fullcheck_rc={res['fullcheck_rc']}, "
        f"pass={res['pass']}, warn={res['warn']}, fail={res['fail']}, "
        f"dash_pin={res['dash_pin']}, zus_pin={res['zus_pin']}"
    )
    issues = res.get("issues") or []
    if issues:
        for line in issues[:10]:
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FEHLER {MARKER}: {exc}", file=sys.stderr)
        sys.exit(1)
