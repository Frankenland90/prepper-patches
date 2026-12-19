#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-usb-hardening.py (Marker: usb-hardening-v1)

Eigenstaendiges, idempotentes Apply-Skript fuer 100 % neustart- und stromsichere
USB-Sticks/Geraete auf BND-Prepper (Raspberry Pi 4B, /home/fmg/prepper-dashboard, User fmg).
Die ASMedia System-SSD (174c:55aa, Port 2-2, uas) wird absolut geschuetzt und niemals angetastet.

Umfang:
  1. /etc/udev/rules.d/99-prepper-usb-stable.rules (root:root, 0644)
     + sofortige Live-Anwendung von power/control=on auf vorhandene Whitelist-Geraete
  2. /usr/local/sbin/prepper-usb-guard (root:root, 0755)
     + /etc/systemd/system/prepper-usb-guard.service & .timer (RAM-only /run/prepper-usb-guard/)
  3. Nicht-destruktive Systemd-Drop-ins (90-usb-resilience.conf) fuer:
     prepper-alfa.service, prepper-sdr.service, prepper-icecast.service, nut-driver@eaton.service
  4. Read-Only-Check fuer RTL-SDR-Bindung (Index vs. Seriennummer, datenschutzkonform)
  5. Volles Backup in /home/fmg/prepper-patch-backups/usb-hardening-<ts>/ + automatischer Rollback

Aufruf:
  python3 -W error apply-usb-hardening.py --selftest
  sudo python3 apply-usb-hardening.py
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

MARKER = "usb-hardening-v1"
DEFAULT_APP = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_DIR = "/home/fmg/prepper-patch-backups"
BERLIN_TZ = ZoneInfo("Europe/Berlin")
BIN_SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

TARGET_SERVICES = (
    "prepper-alfa.service",
    "prepper-sdr.service",
    "prepper-icecast.service",
    "nut-driver@eaton.service",
)

ALLOWED_POWER_VIDPIDS = frozenset({
    ("0e8d", "7612"),  # ALFA AWUS036ACM (MT7612U)
    ("0bda", "2838"),  # 3x RTL-SDR
    ("1d50", "60a1"),  # OpenMoko Airspy
    ("0463", "ffff"),  # Eaton MGE USV
    ("2109", "3431"),  # VIA Labs USB-2.0-Hub
    ("05e3", "0610"),  # Genesys USB-2.0-Hub
    ("05e3", "0612"),  # Genesys USB-3.0-Hub
})

FORBIDDEN_VENDORS = frozenset({"174c"})
FORBIDDEN_DRIVERS = frozenset({"uas", "usb-storage"})
FORBIDDEN_PORTS = frozenset({"2-2"})

# =============================================================================
# 1. Eingebettete Konfigurations- und Skriptdateien
# =============================================================================

UDEV_RULES_CONTENT = '# /etc/udev/rules.d/99-prepper-usb-stable.rules\n# Marker: usb-hardening-v1\n# Zweck: USB-Autosuspend dauerhaft deaktivieren fuer alle 6 Funk-/USV-Geraete\n#        und die 3 USB-Hubs auf BND-Prepper (Neustart- und Stromsicherheit).\n# WICHTIG: Die ASMedia System-SSD (Port 2-2, Mass Storage / uas) ist strikt\n#          ausgeschlossen und wird durch diese Regeln niemals beruehrt!\n\nACTION!="add|change", GOTO="prepper_usb_stable_end"\nSUBSYSTEM!="usb", GOTO="prepper_usb_stable_end"\nENV{DEVTYPE}!="usb_device", GOTO="prepper_usb_stable_end"\n\n# Harter Ausschluss: System-SSD-Port 2-2 sowie saemtliche Mass-Storage-/UAS-Geraete\nKERNEL=="2-2|2-2:*|2-2.*", GOTO="prepper_usb_stable_end"\nATTR{bDeviceClass}=="08", GOTO="prepper_usb_stable_end"\nENV{ID_USB_INTERFACES}=="*:08*", GOTO="prepper_usb_stable_end"\nDRIVER=="uas|usb-storage", GOTO="prepper_usb_stable_end"\n\n# Strikte Positivliste (exakt die 7 verifizierten VID:PIDs auf BND-Prepper):\n# 1. ALFA AWUS036ACM (MT7612U, alfa_mon)\nATTR{idVendor}=="0e8d", ATTR{idProduct}=="7612", GOTO="prepper_usb_power_on"\n# 2. RTL-SDR (3x, Bus 001)\nATTR{idVendor}=="0bda", ATTR{idProduct}=="2838", GOTO="prepper_usb_power_on"\n# 3. OpenMoko Airspy (prepper-icecast)\nATTR{idVendor}=="1d50", ATTR{idProduct}=="60a1", GOTO="prepper_usb_power_on"\n# 4. Eaton MGE USV (nut-driver@eaton)\nATTR{idVendor}=="0463", ATTR{idProduct}=="ffff", GOTO="prepper_usb_power_on"\n# 5. VIA Labs USB-2.0-Hub (1-1)\nATTR{idVendor}=="2109", ATTR{idProduct}=="3431", GOTO="prepper_usb_power_on"\n# 6. Genesys Logic USB-2.0-Hub (1-1.1, 1-1.1.4)\nATTR{idVendor}=="05e3", ATTR{idProduct}=="0610", GOTO="prepper_usb_power_on"\n# 7. Genesys Logic USB-3.0-Hub (2-1)\nATTR{idVendor}=="05e3", ATTR{idProduct}=="0612", GOTO="prepper_usb_power_on"\nGOTO="prepper_usb_stable_end"\n\nLABEL="prepper_usb_power_on"\nTEST=="power/control", ATTR{power/control}="on"\nTEST=="power/autosuspend", ATTR{power/autosuspend}="-1"\n\nLABEL="prepper_usb_stable_end"\n'

GUARD_SCRIPT_CONTENT = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""prepper-usb-guard (Marker: usb-hardening-v1)\n\nSelbstheilender Boot- und Passiv-Guard fuer alle 6 USB-Funk-/USV-Geraete\nauf BND-Prepper. Schreibt ausschliesslich ins RAM (/run/prepper-usb-guard/).\nSystem-SSD (174c:55aa, Port 2-2, Mass Storage / uas) ist absolut geschuetzt.\n"""\nfrom __future__ import annotations\n\nimport argparse\nimport datetime\nimport json\nimport os\nimport shutil\nimport subprocess\nimport sys\nimport time\nfrom zoneinfo import ZoneInfo\n\nMARKER = "usb-hardening-v1"\nBERLIN_TZ = ZoneInfo("Europe/Berlin")\nBIN_SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"\n\nDEFAULT_SYSFS_USB = "/sys/bus/usb/devices"\nDEFAULT_NET_DIR = "/sys/class/net"\nDEFAULT_RUN_DIR = "/run/prepper-usb-guard"\n\nCOOLDOWN_SECONDS = 900  # 15 Minuten Schutz gegen Reset-/Restart-Schleifen\n\nFORBIDDEN_VENDORS = frozenset({"174c"})  # ASMedia SATA-Bridge (System-SSD)\nFORBIDDEN_DRIVERS = frozenset({"uas", "usb-storage"})\nFORBIDDEN_PORTS = frozenset({"2-2"})\n\n# Strikte Positivliste der 7 verifizierten VID:PIDs auf BND-Prepper\nALLOWED_POWER_VIDPIDS = frozenset({\n    ("0e8d", "7612"),  # ALFA AWUS036ACM (MT7612U)\n    ("0bda", "2838"),  # 3x RTL-SDR\n    ("1d50", "60a1"),  # OpenMoko Airspy\n    ("0463", "ffff"),  # Eaton MGE USV\n    ("2109", "3431"),  # VIA Labs USB-2.0-Hub\n    ("05e3", "0610"),  # Genesys USB-2.0-Hub\n    ("05e3", "0612"),  # Genesys USB-3.0-Hub\n})\n\nEXPECTED_DEVICES = {\n    "alfa": {"vid": "0e8d", "pid": "7612", "min_count": 1, "label": "ALFA AWUS036ACM"},\n    "rtl_sdr": {"vid": "0bda", "pid": "2838", "min_count": 3, "label": "RTL-SDR (3x)"},\n    "airspy": {"vid": "1d50", "pid": "60a1", "min_count": 1, "label": "OpenMoko Airspy"},\n    "eaton_usv": {"vid": "0463", "pid": "ffff", "min_count": 1, "label": "Eaton MGE USV"},\n}\n\nSERVICE_DEVICE_MAP = {\n    "prepper-alfa.service": "alfa",\n    "prepper-sdr.service": "rtl_sdr",\n    "prepper-icecast.service": "airspy",\n    "nut-driver@eaton.service": "eaton_usv",\n}\n\nALFA_PORT = "2-1.1"\nALFA_HUB_PORT = "2-1"\nALFA_IFACE = "alfa_mon"\n\n\ndef _read_attr(path: str) -> str:\n    try:\n        with open(path, "r", encoding="utf-8", errors="ignore") as fh:\n            return fh.read().strip().lower()\n    except Exception:\n        return ""\n\n\ndef _driver_name(dev_dir: str) -> str:\n    try:\n        drv_link = os.path.join(dev_dir, "driver")\n        if os.path.islink(drv_link) or os.path.exists(drv_link):\n            return os.path.basename(os.path.realpath(drv_link)).strip().lower()\n    except Exception:\n        pass\n    return ""\n\n\ndef _check_single_usb_node(dev_dir: str) -> tuple[bool, str]:\n    """Prueft einen einzelnen sysfs-USB-Knoten (inkl. seiner Interfaces) auf SSD-/Storage-Tabus."""\n    try:\n        if not dev_dir or not os.path.isdir(dev_dir):\n            return False, "missing_dir"\n        norm = os.path.normpath(dev_dir)\n        base = os.path.basename(norm)\n        if not base or base.startswith("usb") or ":" in base:\n            return False, f"not_usb_device:{base}"\n        # 1. Absolutes Port-Verbot (System-SSD haengt an 2-2)\n        for fp in FORBIDDEN_PORTS:\n            if base == fp or base.startswith(fp + ".") or base.startswith(fp + ":"):\n                return False, f"forbidden_port:{base}"\n        # 2. Absolutes Vendor-Verbot (ASMedia 174c)\n        vid = _read_attr(os.path.join(norm, "idVendor"))\n        if vid in FORBIDDEN_VENDORS:\n            return False, f"forbidden_vendor:{vid}"\n        # 3. Device-Klasse Mass Storage (08)\n        dev_cls = _read_attr(os.path.join(norm, "bDeviceClass"))\n        if dev_cls == "08":\n            return False, "mass_storage_device_class"\n        # 4. Eigener Treiber uas / usb-storage\n        drv = _driver_name(norm)\n        if drv in FORBIDDEN_DRIVERS:\n            return False, f"forbidden_driver:{drv}"\n        # 5. Alle Kind-Interfaces pruefen (sowohl als Unterordner als auch im Eltern-sysfs)\n        iface_dirs: list[str] = []\n        try:\n            for entry in os.listdir(norm):\n                if entry.startswith(base + ":"):\n                    full = os.path.join(norm, entry)\n                    if os.path.isdir(full):\n                        iface_dirs.append(full)\n        except Exception:\n            pass\n        parent = os.path.dirname(norm)\n        if parent and os.path.isdir(parent):\n            try:\n                for entry in os.listdir(parent):\n                    if entry.startswith(base + ":"):\n                        full = os.path.join(parent, entry)\n                        if os.path.isdir(full) and full not in iface_dirs:\n                            iface_dirs.append(full)\n            except Exception:\n                pass\n        for idir in iface_dirs:\n            icls = _read_attr(os.path.join(idir, "bInterfaceClass"))\n            if icls == "08":\n                return False, f"mass_storage_interface:{os.path.basename(idir)}"\n            idrv = _driver_name(idir)\n            if idrv in FORBIDDEN_DRIVERS:\n                return False, f"forbidden_interface_driver:{idrv}"\n        return True, "safe"\n    except Exception:\n        return False, "exception_fail_closed"\n\n\ndef explain_usb_safety(dev_dir: str) -> tuple[bool, str]:\n    """Prueft dev_dir UND alle darunter haengenden USB-Kindgeraete (z.B. bei Hubs)."""\n    ok, reason = _check_single_usb_node(dev_dir)\n    if not ok:\n        return False, reason\n    try:\n        norm = os.path.normpath(dev_dir)\n        base = os.path.basename(norm)\n        parent = os.path.dirname(norm)\n        if parent and os.path.isdir(parent):\n            prefix = base + "."\n            for entry in os.listdir(parent):\n                if entry.startswith(prefix) and ":" not in entry:\n                    child_dir = os.path.join(parent, entry)\n                    if os.path.isdir(child_dir):\n                        c_ok, c_reason = _check_single_usb_node(child_dir)\n                        if not c_ok:\n                            return False, f"unsafe_child:{entry}:{c_reason}"\n        return True, "safe"\n    except Exception:\n        return False, "exception_children_fail_closed"\n\n\ndef is_safe_usb_path(dev_dir: str) -> bool:\n    """Harte SSD-Schutzfunktion: gibt nur True zurueck, wenn Pfad und alle Kinder 100% sicher sind."""\n    ok, _ = explain_usb_safety(dev_dir)\n    return ok\n\n\ndef _find_bin(name: str) -> str:\n    return shutil.which(name, path=BIN_SEARCH_PATH) or name\n\n\ndef _run_cmd(args: list[str], timeout: int = 20) -> tuple[int, str, str]:\n    try:\n        proc = subprocess.run(\n            args,\n            capture_output=True,\n            text=True,\n            timeout=timeout,\n            check=False,\n        )\n        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()\n    except Exception as exc:\n        return -1, "", str(exc)\n\n\ndef _atomic_write_json(path: str, data: dict) -> bool:\n    try:\n        os.makedirs(os.path.dirname(path), exist_ok=True)\n        tmp = f"{path}.tmp.{os.getpid()}"\n        with open(tmp, "w", encoding="utf-8") as fh:\n            json.dump(data, fh, ensure_ascii=False, indent=2)\n            fh.write("\\n")\n        os.replace(tmp, path)\n        return True\n    except Exception:\n        return False\n\n\ndef _load_cooldowns(cooldown_path: str) -> dict[str, float]:\n    try:\n        if os.path.isfile(cooldown_path):\n            with open(cooldown_path, "r", encoding="utf-8") as fh:\n                raw = json.load(fh)\n            if isinstance(raw, dict):\n                return {str(k): float(v) for k, v in raw.items()}\n    except Exception:\n        pass\n    return {}\n\n\ndef _save_cooldowns(cooldown_path: str, data: dict[str, float]) -> None:\n    _atomic_write_json(cooldown_path, data)\n\n\ndef cooldown_remaining(cooldowns: dict[str, float], key: str, now_ts: float) -> int:\n    last = cooldowns.get(key, 0.0)\n    rem = int(round(COOLDOWN_SECONDS - (now_ts - last)))\n    return rem if rem > 0 else 0\n\n\ndef scan_usb_devices(sysfs_usb: str) -> dict:\n    """Liest alle USB-Geraete ohne jemals Seriennummern anzufassen."""\n    counts = {k: 0 for k in EXPECTED_DEVICES}\n    ports_by_key: dict[str, list[str]] = {k: [] for k in EXPECTED_DEVICES}\n    power_enforced: list[str] = []\n    ssd_seen = False\n\n    if not os.path.isdir(sysfs_usb):\n        return {\n            "counts": counts,\n            "ports": ports_by_key,\n            "power_enforced": power_enforced,\n            "ssd_protected_seen": ssd_seen,\n        }\n\n    try:\n        entries = sorted(os.listdir(sysfs_usb))\n    except Exception:\n        entries = []\n\n    for entry in entries:\n        if not entry or entry.startswith("usb") or ":" in entry:\n            continue\n        dev_dir = os.path.join(sysfs_usb, entry)\n        if not os.path.isdir(dev_dir):\n            continue\n        vid = _read_attr(os.path.join(dev_dir, "idVendor"))\n        pid = _read_attr(os.path.join(dev_dir, "idProduct"))\n        if not vid or not pid:\n            continue\n        if vid in FORBIDDEN_VENDORS or entry == "2-2":\n            ssd_seen = True\n            continue\n\n        # Erwartete Geraete zaehlen (ohne Seriennummern!)\n        for key, spec in EXPECTED_DEVICES.items():\n            if vid == spec["vid"] and pid == spec["pid"]:\n                counts[key] += 1\n                ports_by_key[key].append(entry)\n\n        # power/control=on nur fuer strikte Positivliste und nur wenn is_safe_usb_path True ist\n        if (vid, pid) in ALLOWED_POWER_VIDPIDS and is_safe_usb_path(dev_dir):\n            ctrl_path = os.path.join(dev_dir, "power", "control")\n            try:\n                if os.path.isfile(ctrl_path) and _read_attr(ctrl_path) != "on":\n                    with open(ctrl_path, "w", encoding="utf-8") as fh:\n                        fh.write("on\\n")\n                    power_enforced.append(entry)\n            except Exception:\n                pass\n\n    return {\n        "counts": counts,\n        "ports": ports_by_key,\n        "power_enforced": power_enforced,\n        "ssd_protected_seen": ssd_seen,\n    }\n\n\ndef _rebind_usb_authorized(dev_dir: str, do_sleep: bool = True) -> tuple[bool, str]:\n    """Fuehrt sicheren sysfs-Rebind (authorized 0 -> 1) NUR aus, wenn is_safe_usb_path True ist."""\n    safe, reason = explain_usb_safety(dev_dir)\n    if not safe:\n        return False, f"blocked:{reason}"\n    auth_path = os.path.join(dev_dir, "authorized")\n    if not os.path.isfile(auth_path):\n        return False, "no_authorized_attr"\n    try:\n        with open(auth_path, "w", encoding="utf-8") as fh:\n            fh.write("0\\n")\n        if do_sleep:\n            time.sleep(1.0)\n        with open(auth_path, "w", encoding="utf-8") as fh:\n            fh.write("1\\n")\n        if do_sleep:\n            time.sleep(2.0)\n        return True, "rebind_ok"\n    except Exception as exc:\n        return False, f"rebind_error:{exc}"\n\n\ndef _service_active_state(svc: str, use_systemd: bool = True) -> str:\n    if not use_systemd:\n        return "unknown"\n    sc = _find_bin("systemctl")\n    rc, out, _ = _run_cmd([sc, "show", "-p", "ActiveState", "--value", svc], timeout=10)\n    if rc == 0 and out:\n        return out.strip().lower()\n    return "unknown"\n\n\ndef _restart_service(svc: str, use_systemd: bool = True) -> bool:\n    if not use_systemd:\n        return False\n    sc = _find_bin("systemctl")\n    rc, _, _ = _run_cmd([sc, "restart", svc], timeout=30)\n    return rc == 0\n\n\ndef run_guard(\n    sysfs_usb: str = DEFAULT_SYSFS_USB,\n    net_dir: str = DEFAULT_NET_DIR,\n    run_dir: str = DEFAULT_RUN_DIR,\n    use_systemd: bool = True,\n    do_sleep: bool = True,\n    now_ts: float | None = None,\n    service_state_fn=None,\n    service_restart_fn=None,\n) -> dict:\n    """Fuehrt einen vollstaendigen Guard-Durchlauf aus und schreibt RAM-Status."""\n    ts_unix = float(time.time() if now_ts is None else now_ts)\n    ts_berlin = datetime.datetime.fromtimestamp(ts_unix, tz=BERLIN_TZ).isoformat(timespec="seconds")\n    cooldown_path = os.path.join(run_dir, "cooldown.json")\n    status_path = os.path.join(run_dir, "status.json")\n\n    get_state = service_state_fn or (lambda s: _service_active_state(s, use_systemd=use_systemd))\n    do_restart = service_restart_fn or (lambda s: _restart_service(s, use_systemd=use_systemd))\n\n    cooldowns = _load_cooldowns(cooldown_path)\n    actions: list[str] = []\n\n    scan = scan_usb_devices(sysfs_usb)\n    if scan["power_enforced"]:\n        actions.append(f"power_control_on:{\',\'.join(scan[\'power_enforced\'])}")\n\n    alfa_usb_ok = scan["counts"]["alfa"] >= 1\n    alfa_mon_ok = os.path.exists(os.path.join(net_dir, ALFA_IFACE))\n    alfa_was_missing = not (alfa_usb_ok and alfa_mon_ok)\n\n    # 1. ALFA-Selbstheilung bei Warm-Reboot-Haenger\n    if alfa_was_missing:\n        rem = cooldown_remaining(cooldowns, "alfa_usb_rebind", ts_unix)\n        if rem > 0:\n            actions.append(f"alfa_rebind_skipped_cooldown:{rem}s")\n        else:\n            cooldowns["alfa_usb_rebind"] = ts_unix\n            _save_cooldowns(cooldown_path, cooldowns)\n\n            rebound = False\n            alfa_dev_dir = os.path.join(sysfs_usb, ALFA_PORT)\n            if os.path.isdir(alfa_dev_dir):\n                ok_rb, rb_msg = _rebind_usb_authorized(alfa_dev_dir, do_sleep=do_sleep)\n                actions.append(f"alfa_port_{ALFA_PORT}:{rb_msg}")\n                rebound = ok_rb\n\n            # Re-Scan nach Port-Rebind; falls noch weg, sicheren Hub-Port-Reset auf 2-1 pruefen\n            scan = scan_usb_devices(sysfs_usb)\n            alfa_usb_ok = scan["counts"]["alfa"] >= 1\n            alfa_mon_ok = os.path.exists(os.path.join(net_dir, ALFA_IFACE))\n\n            if not (alfa_usb_ok and alfa_mon_ok):\n                hub_dir = os.path.join(sysfs_usb, ALFA_HUB_PORT)\n                if os.path.isdir(hub_dir):\n                    ok_hub, hub_msg = _rebind_usb_authorized(hub_dir, do_sleep=do_sleep)\n                    actions.append(f"alfa_hub_{ALFA_HUB_PORT}:{hub_msg}")\n                    rebound = rebound or ok_hub\n\n            if rebound and use_systemd:\n                udevadm = _find_bin("udevadm")\n                _run_cmd([udevadm, "trigger", "--subsystem-match=usb", "--subsystem-match=net"], timeout=15)\n                _run_cmd([udevadm, "settle", "--timeout=5"], timeout=10)\n                actions.append("udevadm_trigger_usb_net")\n\n            # Erneut pruefen\n            scan = scan_usb_devices(sysfs_usb)\n            alfa_usb_ok = scan["counts"]["alfa"] >= 1\n            alfa_mon_ok = os.path.exists(os.path.join(net_dir, ALFA_IFACE))\n\n            if alfa_mon_ok:\n                alfa_state = get_state("prepper-alfa.service")\n                if alfa_state != "active" or alfa_was_missing:\n                    svc_key = "svc:prepper-alfa.service"\n                    s_rem = cooldown_remaining(cooldowns, svc_key, ts_unix)\n                    if s_rem == 0:\n                        cooldowns[svc_key] = ts_unix\n                        _save_cooldowns(cooldown_path, cooldowns)\n                        if do_restart("prepper-alfa.service"):\n                            actions.append("restarted:prepper-alfa.service")\n                        else:\n                            actions.append("restart_failed:prepper-alfa.service")\n\n    # 2. Failed-Dienste sanft neu starten, wenn zugehoeriges USB-Geraet da ist\n    service_states: dict[str, str] = {}\n    for svc, dev_key in SERVICE_DEVICE_MAP.items():\n        st = get_state(svc)\n        service_states[svc] = st\n        dev_ready = scan["counts"].get(dev_key, 0) >= 1\n        if dev_key == "alfa":\n            dev_ready = dev_ready and alfa_mon_ok\n        if st == "failed" and dev_ready:\n            svc_key = f"svc:{svc}"\n            s_rem = cooldown_remaining(cooldowns, svc_key, ts_unix)\n            if s_rem > 0:\n                actions.append(f"svc_restart_skipped_cooldown:{svc}:{s_rem}s")\n            else:\n                cooldowns[svc_key] = ts_unix\n                _save_cooldowns(cooldown_path, cooldowns)\n                if do_restart(svc):\n                    actions.append(f"restarted_failed:{svc}")\n                    service_states[svc] = get_state(svc)\n                else:\n                    actions.append(f"restart_failed:{svc}")\n\n    # Status zusammenbauen (strikt ohne Seriennummern!)\n    devices_summary = {}\n    all_devs_ok = True\n    for key, spec in EXPECTED_DEVICES.items():\n        cnt = scan["counts"][key]\n        ok = cnt >= spec["min_count"]\n        if not ok:\n            all_devs_ok = False\n        devices_summary[key] = {\n            "label": spec["label"],\n            "vid_pid": f"{spec[\'vid\']}:{spec[\'pid\']}",\n            "expected_min": spec["min_count"],\n            "found": cnt,\n            "ok": ok,\n            "ports": scan["ports"][key],\n        }\n\n    overall_ok = all_devs_ok and alfa_mon_ok and all(\n        st != "failed" for st in service_states.values()\n    )\n\n    active_cooldowns = {}\n    for ck in list(cooldowns.keys()):\n        rem = cooldown_remaining(cooldowns, ck, ts_unix)\n        if rem > 0:\n            active_cooldowns[ck] = rem\n\n    status = {\n        "version": MARKER,\n        "ts_berlin": ts_berlin,\n        "ts_unix": int(ts_unix),\n        "overall_ok": overall_ok,\n        "alfa_mon_present": alfa_mon_ok,\n        "ssd_protected": True,\n        "ssd_detected_untouched": scan["ssd_protected_seen"],\n        "devices": devices_summary,\n        "services": service_states,\n        "actions_taken": actions,\n        "cooldowns_remaining_s": active_cooldowns,\n    }\n\n    _atomic_write_json(status_path, status)\n    return status\n\n\ndef main(argv: list[str] | None = None) -> int:\n    parser = argparse.ArgumentParser(description="BND-Prepper USB Guard (usb-hardening-v1)")\n    parser.add_argument("--sysfs-usb", default=DEFAULT_SYSFS_USB)\n    parser.add_argument("--net-dir", default=DEFAULT_NET_DIR)\n    parser.add_argument("--run-dir", default=DEFAULT_RUN_DIR)\n    parser.add_argument("--no-systemd", action="store_true")\n    parser.add_argument("--no-sleep", action="store_true")\n    args = parser.parse_args(argv)\n\n    try:\n        status = run_guard(\n            sysfs_usb=args.sysfs_usb,\n            net_dir=args.net_dir,\n            run_dir=args.run_dir,\n            use_systemd=not args.no_systemd,\n            do_sleep=not args.no_sleep,\n        )\n        if status.get("actions_taken"):\n            print(f"[prepper-usb-guard] actions={\',\'.join(status[\'actions_taken\'])}")\n        return 0\n    except Exception as exc:\n        print(f"[prepper-usb-guard] error: {exc}", file=sys.stderr)\n        return 1\n\n\nif __name__ == "__main__":\n    sys.exit(main())\n'

GUARD_SERVICE_CONTENT = '# /etc/systemd/system/prepper-usb-guard.service\n# Marker: usb-hardening-v1\n[Unit]\nDescription=BND-Prepper USB Stability and Self-Healing Guard\nAfter=systemd-udevd.service systemd-udev-settle.service local-fs.target multi-user.target\nWants=systemd-udevd.service\n\n[Service]\nType=oneshot\nExecStart=/usr/local/sbin/prepper-usb-guard\nRuntimeDirectory=prepper-usb-guard\nRuntimeDirectoryMode=0755\nRuntimeDirectoryPreserve=yes\nStandardOutput=journal\nStandardError=journal\nTimeoutStartSec=90\n\n[Install]\nWantedBy=multi-user.target\n'

GUARD_TIMER_CONTENT = '# /etc/systemd/system/prepper-usb-guard.timer\n# Marker: usb-hardening-v1\n[Unit]\nDescription=BND-Prepper USB Guard Periodic Check (5 min, RAM-only)\n\n[Timer]\nOnBootSec=45s\nOnUnitActiveSec=5min\nAccuracySec=15s\nUnit=prepper-usb-guard.service\n\n[Install]\nWantedBy=timers.target\n'

DROPIN_CONF_CONTENT = '# 90-usb-resilience.conf\n# Marker: usb-hardening-v1\n# Nicht-destruktives Systemd-Drop-in fuer USB-Neustartsicherheit auf BND-Prepper\n[Unit]\nStartLimitIntervalSec=0\n\n[Service]\nRestart=always\nRestartSec=5\n'

# =============================================================================
# 2. Hilfsfunktionen & Harte SSD-Schutzfunktion
# =============================================================================


def _find_bin(name: str) -> str:
    return shutil.which(name, path=BIN_SEARCH_PATH) or name


def _run(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return -1, "", str(exc)


def _join_root(root: str, abs_path: str) -> str:
    clean = abs_path.lstrip("/")
    return os.path.join(root, clean) if root != "/" else "/" + clean


def _read_attr(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read().strip().lower()
    except Exception:
        return ""


def _driver_name(dev_dir: str) -> str:
    try:
        drv_link = os.path.join(dev_dir, "driver")
        if os.path.islink(drv_link) or os.path.exists(drv_link):
            return os.path.basename(os.path.realpath(drv_link)).strip().lower()
    except Exception:
        pass
    return ""


def _check_single_usb_node(dev_dir: str) -> tuple[bool, str]:
    try:
        if not dev_dir or not os.path.isdir(dev_dir):
            return False, "missing_dir"
        norm = os.path.normpath(dev_dir)
        base = os.path.basename(norm)
        if not base or base.startswith("usb") or ":" in base:
            return False, f"not_usb_device:{base}"
        for fp in FORBIDDEN_PORTS:
            if base == fp or base.startswith(fp + ".") or base.startswith(fp + ":"):
                return False, f"forbidden_port:{base}"
        vid = _read_attr(os.path.join(norm, "idVendor"))
        if vid in FORBIDDEN_VENDORS:
            return False, f"forbidden_vendor:{vid}"
        dev_cls = _read_attr(os.path.join(norm, "bDeviceClass"))
        if dev_cls == "08":
            return False, "mass_storage_device_class"
        drv = _driver_name(norm)
        if drv in FORBIDDEN_DRIVERS:
            return False, f"forbidden_driver:{drv}"
        iface_dirs: list[str] = []
        try:
            for entry in os.listdir(norm):
                if entry.startswith(base + ":"):
                    full = os.path.join(norm, entry)
                    if os.path.isdir(full):
                        iface_dirs.append(full)
        except Exception:
            pass
        parent = os.path.dirname(norm)
        if parent and os.path.isdir(parent):
            try:
                for entry in os.listdir(parent):
                    if entry.startswith(base + ":"):
                        full = os.path.join(parent, entry)
                        if os.path.isdir(full) and full not in iface_dirs:
                            iface_dirs.append(full)
            except Exception:
                pass
        for idir in iface_dirs:
            icls = _read_attr(os.path.join(idir, "bInterfaceClass"))
            if icls == "08":
                return False, f"mass_storage_interface:{os.path.basename(idir)}"
            idrv = _driver_name(idir)
            if idrv in FORBIDDEN_DRIVERS:
                return False, f"forbidden_interface_driver:{idrv}"
        return True, "safe"
    except Exception:
        return False, "exception_fail_closed"


def is_safe_usb_path(dev_dir: str) -> bool:
    """Harte SSD-Schutzfunktion: blockiert 174c, Port 2-2, Mass Storage (08) und uas/usb-storage."""
    ok, _ = _check_single_usb_node(dev_dir)
    if not ok:
        return False
    try:
        norm = os.path.normpath(dev_dir)
        base = os.path.basename(norm)
        parent = os.path.dirname(norm)
        if parent and os.path.isdir(parent):
            prefix = base + "."
            for entry in os.listdir(parent):
                if entry.startswith(prefix) and ":" not in entry:
                    child = os.path.join(parent, entry)
                    if os.path.isdir(child):
                        c_ok, _ = _check_single_usb_node(child)
                        if not c_ok:
                            return False
        return True
    except Exception:
        return False


def apply_live_power_control(sysfs_usb: str) -> tuple[list[str], list[str]]:
    """Setzt power/control=on und power/autosuspend=-1 sofort fuer vorhandene Whitelist-Geraete."""
    updated: list[str] = []
    skipped_protected: list[str] = []
    if not os.path.isdir(sysfs_usb):
        return updated, skipped_protected
    try:
        entries = sorted(os.listdir(sysfs_usb))
    except Exception:
        return updated, skipped_protected

    for entry in entries:
        if not entry or entry.startswith("usb") or ":" in entry:
            continue
        dev_dir = os.path.join(sysfs_usb, entry)
        if not os.path.isdir(dev_dir):
            continue
        vid = _read_attr(os.path.join(dev_dir, "idVendor"))
        pid = _read_attr(os.path.join(dev_dir, "idProduct"))
        if not vid or not pid:
            continue
        if not is_safe_usb_path(dev_dir):
            skipped_protected.append(entry)
            continue
        if (vid, pid) not in ALLOWED_POWER_VIDPIDS:
            continue
        changed = False
        ctrl_path = os.path.join(dev_dir, "power", "control")
        try:
            if os.path.isfile(ctrl_path) and _read_attr(ctrl_path) != "on":
                with open(ctrl_path, "w", encoding="utf-8") as fh:
                    fh.write("on\n")
                changed = True
        except Exception:
            pass
        as_path = os.path.join(dev_dir, "power", "autosuspend")
        try:
            if os.path.isfile(as_path) and _read_attr(as_path) != "-1":
                with open(as_path, "w", encoding="utf-8") as fh:
                    fh.write("-1\n")
                changed = True
        except Exception:
            pass
        if changed:
            updated.append(f"{entry}({vid}:{pid})")
    return updated, skipped_protected


def _write_atomic(path: str, content: str, mode: int = 0o644) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.chmod(tmp, mode)
    try:
        if os.geteuid() == 0:
            os.chown(tmp, 0, 0)
    except Exception:
        pass
    os.replace(tmp, path)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def service_exists(root: str, svc: str, live: bool = False) -> bool:
    """Prueft, ob ein Systemd-Service (inkl. Template-Instanz wie foo@bar.service) existiert."""
    candidates = [svc]
    if "@" in svc and not svc.endswith("@.service"):
        prefix = svc.split("@", 1)[0]
        candidates.append(f"{prefix}@.service")
    search_dirs = (
        _join_root(root, "/etc/systemd/system"),
        _join_root(root, "/lib/systemd/system"),
        _join_root(root, "/usr/lib/systemd/system"),
        _join_root(root, "/run/systemd/system"),
    )
    for d in search_dirs:
        for name in candidates:
            if os.path.exists(os.path.join(d, name)):
                return True
    if live and root == "/":
        sc = _find_bin("systemctl")
        rc, out, _ = _run([sc, "list-unit-files", svc, "--no-legend"], timeout=10)
        if rc == 0 and svc in out:
            return True
        rc2, _, _ = _run([sc, "cat", svc], timeout=10)
        if rc2 == 0:
            return True
    return False


# =============================================================================
# 3. Backup & Rollback
# =============================================================================


def create_backup_manifest(target_paths: list[str], backup_base_dir: str) -> str:
    stamp = datetime.datetime.now(BERLIN_TZ).strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(backup_base_dir, f"usb-hardening-{stamp}")
    suffix = 1
    while os.path.exists(backup_dir):
        backup_dir = os.path.join(backup_base_dir, f"usb-hardening-{stamp}-{suffix}")
        suffix += 1
    os.makedirs(backup_dir, exist_ok=True)
    files_dir = os.path.join(backup_dir, "files")
    os.makedirs(files_dir, exist_ok=True)

    records = []
    for idx, path in enumerate(target_paths):
        parent = os.path.dirname(path)
        rec = {
            "path": path,
            "existed": os.path.exists(path),
            "parent_existed": os.path.isdir(parent),
            "backup_file": None,
            "mode": None,
            "uid": None,
            "gid": None,
        }
        if rec["existed"] and os.path.isfile(path):
            st = os.stat(path)
            bfile = os.path.join(files_dir, f"{idx:02d}_{os.path.basename(path)}")
            shutil.copy2(path, bfile)
            rec["backup_file"] = bfile
            rec["mode"] = st.st_mode & 0o7777
            rec["uid"] = st.st_uid
            rec["gid"] = st.st_gid
        records.append(rec)

    manifest = {
        "marker": MARKER,
        "created_berlin": datetime.datetime.now(BERLIN_TZ).isoformat(timespec="seconds"),
        "backup_dir": backup_dir,
        "records": records,
    }
    manifest_path = os.path.join(backup_dir, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return manifest_path


def rollback_from_manifest(manifest_path: str) -> None:
    with open(manifest_path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    # In umgekehrter Reihenfolge zurueckrollen
    for rec in reversed(manifest.get("records", [])):
        path = rec["path"]
        try:
            if rec.get("existed") and rec.get("backup_file") and os.path.isfile(rec["backup_file"]):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                shutil.copy2(rec["backup_file"], path)
                if rec.get("mode") is not None:
                    os.chmod(path, int(rec["mode"]))
                try:
                    if os.geteuid() == 0 and rec.get("uid") is not None and rec.get("gid") is not None:
                        os.chown(path, int(rec["uid"]), int(rec["gid"]))
                except Exception:
                    pass
            else:
                if os.path.lexists(path):
                    os.unlink(path)
                parent = os.path.dirname(path)
                if not rec.get("parent_existed") and os.path.isdir(parent):
                    try:
                        if not os.listdir(parent):
                            os.rmdir(parent)
                    except Exception:
                        pass
        except Exception as exc:
            print(f"[WARN] Rollback-Hinweis fuer {path}: {exc}", file=sys.stderr)


# =============================================================================
# 4. Read-Only-Check fuer RTL-SDR-Bindung (ohne Seriennummern-Ausgabe!)
# =============================================================================

_INDEX_PATTERNS = (
    re.compile(r"(?:^|\s)(?:-d|--device|--device-index)\s+(?:=\s*)?([0-9])(?:\s|$|[\x22\x27;&|])"),
    re.compile(r"\b(?:device_index|sdr_index|rtl_index)\s*=\s*[0-9]\b", re.IGNORECASE),
    re.compile(r"\brtlsdr_open\(\s*[0-9]\s*\)"),
)

_SERIAL_PATTERNS = (
    re.compile(r"(?:^|\s)(?:-d|--device)\s+(?:=\s*)?[A-Za-z0-9_:-]{4,}(?:\s|$|[\x22\x27;&|])"),
    re.compile(r"\b(?:serial|sdr_serial|rtl_serial|device_serial|index_by_serial|get_device_index_by_serial)\b", re.IGNORECASE),
)

_EXECSTART_RE = re.compile(r"^\s*ExecStart\s*=\s*(.+)$", re.MULTILINE)


def _extract_exec_scripts(unit_text: str, root: str) -> list[str]:
    scripts: list[str] = []
    for m in _EXECSTART_RE.finditer(unit_text):
        cmd = m.group(1).strip().lstrip("-+@!:")
        for token in cmd.split():
            clean = token.strip(chr(34) + chr(39))
            if clean.startswith("/") and (clean.endswith(".py") or clean.endswith(".sh")):
                mapped = _join_root(root, clean)
                if os.path.isfile(mapped) and mapped not in scripts:
                    scripts.append(mapped)
    return scripts


def check_rtlsdr_binding(root: str = "/", app_dir: str = DEFAULT_APP) -> str:
    """Scannt prepper-sdr/prepper-icecast & deren Skripte read-only (gibt NIE echte Seriennummern aus)."""
    scan_files: list[tuple[str, str]] = []
    seen: set[str] = set()
    unit_dirs = (
        _join_root(root, "/etc/systemd/system"),
        _join_root(root, "/lib/systemd/system"),
        _join_root(root, "/usr/lib/systemd/system"),
    )
    for svc in ("prepper-sdr.service", "prepper-icecast.service"):
        for udir in unit_dirs:
            upath = os.path.join(udir, svc)
            if os.path.isfile(upath) and upath not in seen:
                seen.add(upath)
                scan_files.append((svc, upath))
                try:
                    with open(upath, "r", encoding="utf-8", errors="ignore") as fh:
                        txt = fh.read()
                    for sp in _extract_exec_scripts(txt, root):
                        if sp not in seen:
                            seen.add(sp)
                            scan_files.append((os.path.basename(sp), sp))
                except Exception:
                    pass
            ddir = os.path.join(udir, svc + ".d")
            if os.path.isdir(ddir):
                try:
                    for fn in sorted(os.listdir(ddir)):
                        if fn.endswith(".conf") and fn != "90-usb-resilience.conf":
                            fpath = os.path.join(ddir, fn)
                            if os.path.isfile(fpath) and fpath not in seen:
                                seen.add(fpath)
                                scan_files.append((f"{svc}.d/{fn}", fpath))
                except Exception:
                    pass

    # Optional: Skripte im app_dir pruefen, falls sie rtl_ enthalten
    mapped_app = _join_root(root, app_dir) if root != "/" and not app_dir.startswith(root) else app_dir
    if os.path.isdir(mapped_app):
        try:
            for fn in sorted(os.listdir(mapped_app)):
                if (fn.endswith(".py") or fn.endswith(".sh")) and ("sdr" in fn.lower() or "rtl" in fn.lower() or "icecast" in fn.lower()):
                    fpath = os.path.join(mapped_app, fn)
                    if os.path.isfile(fpath) and fpath not in seen:
                        seen.add(fpath)
                        scan_files.append((fn, fpath))
        except Exception:
            pass

    if not scan_files:
        return "RTL-SDR-Bindung: 0 relevante Unit-/Skriptdateien gefunden (manuell pruefen)"

    index_hits: list[str] = []
    serial_hits: list[str] = []

    for label, path in scan_files:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read()
        except Exception:
            continue
        # Kommentare ignorieren fuer sauberere Treffer
        active_lines = "\n".join(
            ln for ln in content.splitlines() if not ln.lstrip().startswith("#")
        )
        has_idx = any(p.search(active_lines) for p in _INDEX_PATTERNS)
        has_ser = any(p.search(active_lines) for p in _SERIAL_PATTERNS)
        if has_idx and label not in index_hits:
            index_hits.append(label)
        if has_ser and label not in serial_hits:
            serial_hits.append(label)

    total = len(scan_files)
    if index_hits and serial_hits:
        return (
            f"RTL-SDR-Bindung: {total} Datei(en) geprueft — GEMISCHT: Seriennummer in "
            f"{','.join(serial_hits)}, aber Index-Bindung (-d 0/1/2) in {','.join(index_hits)} erkannt"
        )
    if index_hits:
        return (
            f"RTL-SDR-Bindung: {total} Datei(en) geprueft — WARNUNG: Index-Bindung (-d 0/1/2) "
            f"in {','.join(index_hits)} erkannt (Umstellung auf Seriennummer empfohlen)"
        )
    if serial_hits:
        return (
            f"RTL-SDR-Bindung: {total} Datei(en) geprueft — OK: Seriennummer-Bindung in "
            f"{','.join(serial_hits)} erkannt (keine Index-Bindung -d 0/1/2)"
        )
    return (
        f"RTL-SDR-Bindung: {total} Datei(en) geprueft — Keine feste -d 0/1/2 Index-Bindung "
        f"gefunden (Konfiguration ggf. ueber externe Config/Airspy)"
    )


# =============================================================================
# 5. Haupt-Apply-Logik (idempotent, Backup + Auto-Rollback)
# =============================================================================


def apply_all(
    root: str = "/",
    backup_dir: str = DEFAULT_BACKUP_DIR,
    app_dir: str = DEFAULT_APP,
    sysfs_usb: str | None = None,
    live: bool | None = None,
) -> dict:
    is_live = (root == "/") if live is None else live
    sysfs_path = sysfs_usb if sysfs_usb is not None else _join_root(root, "/sys/bus/usb/devices")

    udev_path = _join_root(root, "/etc/udev/rules.d/99-prepper-usb-stable.rules")
    guard_path = _join_root(root, "/usr/local/sbin/prepper-usb-guard")
    svc_path = _join_root(root, "/etc/systemd/system/prepper-usb-guard.service")
    timer_path = _join_root(root, "/etc/systemd/system/prepper-usb-guard.timer")

    existing_services = [s for s in TARGET_SERVICES if service_exists(root, s, live=is_live)]
    dropin_paths = [
        _join_root(root, f"/etc/systemd/system/{svc}.d/90-usb-resilience.conf")
        for svc in existing_services
    ]

    all_targets = [udev_path, guard_path, svc_path, timer_path] + dropin_paths
    manifest_path = create_backup_manifest(all_targets, backup_dir)

    try:
        _write_atomic(udev_path, UDEV_RULES_CONTENT, mode=0o644)
        _write_atomic(guard_path, GUARD_SCRIPT_CONTENT, mode=0o755)
        _write_atomic(svc_path, GUARD_SERVICE_CONTENT, mode=0o644)
        _write_atomic(timer_path, GUARD_TIMER_CONTENT, mode=0o644)
        for dp in dropin_paths:
            _write_atomic(dp, DROPIN_CONF_CONTENT, mode=0o644)

        # Syntax-Pruefung des installierten Guard-Skripts
        py_compile.compile(guard_path, doraise=True)

        # Sofortige Live-Anwendung von power/control=on auf angeschlossene Whitelist-Geraete
        power_updated, power_protected = apply_live_power_control(sysfs_path)

        systemd_steps: list[str] = []
        if is_live:
            sc = _find_bin("systemctl")
            udevadm = _find_bin("udevadm")
            for cmd, label in (
                ([sc, "daemon-reload"], "systemctl daemon-reload"),
                ([udevadm, "control", "--reload-rules"], "udevadm reload-rules"),
                ([udevadm, "trigger", "--subsystem-match=usb", "--action=change"], "udevadm trigger usb"),
                ([sc, "enable", "prepper-usb-guard.service"], "enable prepper-usb-guard.service"),
                ([sc, "enable", "--now", "prepper-usb-guard.timer"], "enable --now prepper-usb-guard.timer"),
                ([sc, "start", "prepper-usb-guard.service"], "start prepper-usb-guard.service"),
            ):
                rc, _, err = _run(cmd, timeout=30)
                if rc != 0:
                    raise RuntimeError(f"{label} fehlgeschlagen (rc={rc}): {err}")
                systemd_steps.append(label)

        rtl_summary = check_rtlsdr_binding(root=root, app_dir=app_dir)

        return {
            "marker": MARKER,
            "manifest_path": manifest_path,
            "written": all_targets,
            "services_hardened": existing_services,
            "power_updated": power_updated,
            "power_protected": power_protected,
            "systemd_steps": systemd_steps,
            "rtlsdr_summary": rtl_summary,
        }
    except Exception:
        rollback_from_manifest(manifest_path)
        raise


# =============================================================================
# 6. Selftest (--selftest) auf isoliertem Temp-Root & Mock-Sysfs
# =============================================================================


def _mk_usb_dev(
    sysfs_usb: str,
    port: str,
    vid: str,
    pid: str,
    dev_class: str = "00",
    driver: str | None = None,
    iface_class: str = "ff",
    iface_driver: str | None = None,
    power_control: str = "auto",
    autosuspend: str = "2",
    authorized: str = "1",
    serial: str | None = None,
) -> str:
    dev_dir = os.path.join(sysfs_usb, port)
    os.makedirs(os.path.join(dev_dir, "power"), exist_ok=True)
    with open(os.path.join(dev_dir, "idVendor"), "w", encoding="utf-8") as fh:
        fh.write(vid + "\n")
    with open(os.path.join(dev_dir, "idProduct"), "w", encoding="utf-8") as fh:
        fh.write(pid + "\n")
    with open(os.path.join(dev_dir, "bDeviceClass"), "w", encoding="utf-8") as fh:
        fh.write(dev_class + "\n")
    with open(os.path.join(dev_dir, "power", "control"), "w", encoding="utf-8") as fh:
        fh.write(power_control + "\n")
    with open(os.path.join(dev_dir, "power", "autosuspend"), "w", encoding="utf-8") as fh:
        fh.write(autosuspend + "\n")
    with open(os.path.join(dev_dir, "authorized"), "w", encoding="utf-8") as fh:
        fh.write(authorized + "\n")
    if serial is not None:
        with open(os.path.join(dev_dir, "serial"), "w", encoding="utf-8") as fh:
            fh.write(serial + "\n")
    if driver:
        drv_target = os.path.join(sysfs_usb, "_drivers", driver)
        os.makedirs(drv_target, exist_ok=True)
        os.symlink(drv_target, os.path.join(dev_dir, "driver"))
    iface_dir = os.path.join(dev_dir, f"{port}:1.0")
    os.makedirs(iface_dir, exist_ok=True)
    with open(os.path.join(iface_dir, "bInterfaceClass"), "w", encoding="utf-8") as fh:
        fh.write(iface_class + "\n")
    if iface_driver:
        idrv_target = os.path.join(sysfs_usb, "_drivers", iface_driver)
        os.makedirs(idrv_target, exist_ok=True)
        os.symlink(idrv_target, os.path.join(iface_dir, "driver"))
    return dev_dir


def run_selftest() -> int:
    passed = 0
    failed = 0

    def _ok(cond: bool, name: str) -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  [OK]   {name}")
        else:
            failed += 1
            print(f"  [FAIL] {name}", file=sys.stderr)

    print(f"=== Selftest {MARKER} ===")

    with tempfile.TemporaryDirectory(prefix="usb_hardening_test_") as tmp:
        root = os.path.join(tmp, "root")
        backups = os.path.join(tmp, "backups")
        sysfs_usb = os.path.join(root, "sys", "bus", "usb", "devices")
        net_dir = os.path.join(root, "sys", "class", "net")
        run_dir = os.path.join(root, "run", "prepper-usb-guard")
        etc_systemd = os.path.join(root, "etc", "systemd", "system")
        app_dir = os.path.join(root, "home", "fmg", "prepper-dashboard")

        for d in (sysfs_usb, net_dir, run_dir, etc_systemd, app_dir):
            os.makedirs(d, exist_ok=True)

        # Mock der 4 Services (inkl. Template nut-driver@.service)
        for svc in ("prepper-alfa.service", "prepper-sdr.service", "prepper-icecast.service", "nut-driver@.service"):
            with open(os.path.join(etc_systemd, svc), "w", encoding="utf-8") as fh:
                fh.write("[Unit]\nDescription=Mock\n[Service]\nExecStart=/bin/true\n")

        # Mock USB-Topologie exakt wie BND-Prepper
        ssd_dir = _mk_usb_dev(
            sysfs_usb, "2-2", "174c", "55aa",
            dev_class="00", iface_class="08", iface_driver="uas",
            power_control="auto", autosuspend="2", serial="SSD_SECRET_SERIAL_001",
        )
        hub_21 = _mk_usb_dev(sysfs_usb, "2-1", "05e3", "0612", dev_class="09", iface_class="09", iface_driver="hub")
        alfa_dir = _mk_usb_dev(
            sysfs_usb, "2-1.1", "0e8d", "7612",
            dev_class="00", iface_class="ff", iface_driver="mt76x2u",
            power_control="auto", autosuspend="2", serial="ALFA_SECRET_SERIAL_999",
        )
        _mk_usb_dev(sysfs_usb, "1-1", "2109", "3431", dev_class="09", iface_class="09", iface_driver="hub")
        _mk_usb_dev(sysfs_usb, "1-1.1", "05e3", "0610", dev_class="09", iface_class="09", iface_driver="hub")
        _mk_usb_dev(sysfs_usb, "1-1.1.3", "0bda", "2838", iface_class="ff", serial="RTL_SECRET_1")
        _mk_usb_dev(sysfs_usb, "1-1.1.4", "05e3", "0610", dev_class="09", iface_class="09", iface_driver="hub")
        _mk_usb_dev(sysfs_usb, "1-1.1.4.2", "0bda", "2838", iface_class="ff", serial="RTL_SECRET_2")
        _mk_usb_dev(sysfs_usb, "1-1.1.4.4", "0bda", "2838", iface_class="ff", serial="RTL_SECRET_3")
        _mk_usb_dev(sysfs_usb, "1-1.3", "0463", "ffff", iface_class="03", serial="USV_SECRET_1")
        _mk_usb_dev(sysfs_usb, "1-1.4", "1d50", "60a1", iface_class="ff", serial="AIRSPY_SECRET_1")

        # Vorherige udev-Datei simulieren fuer spaeteren Rollback-Test
        udev_path = _join_root(root, "/etc/udev/rules.d/99-prepper-usb-stable.rules")
        os.makedirs(os.path.dirname(udev_path), exist_ok=True)
        old_udev_content = "# pre-existing custom rule\n"
        with open(udev_path, "w", encoding="utf-8") as fh:
            fh.write(old_udev_content)

        # --- TEST 1: Idempotenz (2x Apply) ---
        res1 = apply_all(root=root, backup_dir=backups, app_dir=app_dir, sysfs_usb=sysfs_usb, live=False)
        hashes1 = {p: _sha256_file(p) for p in res1["written"]}
        res2 = apply_all(root=root, backup_dir=backups, app_dir=app_dir, sysfs_usb=sysfs_usb, live=False)
        hashes2 = {p: _sha256_file(p) for p in res2["written"]}
        _ok(hashes1 == hashes2 and len(hashes1) == 8, "1. Idempotenz: 2x Apply erzeugt byte-identische Dateien (8 Dateien)")

        # --- TEST 2: udev-Regel enthaelt alle 7 VID:PIDs und NICHT 174c ---
        with open(udev_path, "r", encoding="utf-8") as fh:
            udev_txt = fh.read()
        all_7_present = all(
            f'ATTR{{idVendor}}=="{v}", ATTR{{idProduct}}=="{p}"' in udev_txt
            for v, p in ALLOWED_POWER_VIDPIDS
        )
        _ok(all_7_present, "2a. udev-Regel enthaelt alle 7 verifizierten VID:PIDs")
        _ok("174c" not in udev_txt.lower(), "2b. udev-Regel enthaelt NICHT 174c")
        _ok('ATTR{power/control}="on"' in udev_txt and MARKER in udev_txt, "2c. udev-Regel setzt power/control=on + Marker")

        # --- TEST 3: is_safe_usb_path() & Live-power/control Schutz ---
        guard_path = _join_root(root, "/usr/local/sbin/prepper-usb-guard")
        loader = importlib.machinery.SourceFileLoader("prepper_usb_guard_mod", guard_path)
        spec = importlib.util.spec_from_loader("prepper_usb_guard_mod", loader)
        assert spec is not None
        guard_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(guard_mod)

        _ok(not is_safe_usb_path(ssd_dir) and not guard_mod.is_safe_usb_path(ssd_dir), "3a. is_safe_usb_path blockiert 174c:55aa (2-2, uas, bInterfaceClass=08)")
        _ok(is_safe_usb_path(alfa_dir) and guard_mod.is_safe_usb_path(alfa_dir), "3b. is_safe_usb_path erlaubt 0e8d:7612 (2-1.1, mt76x2u)")
        _ok(is_safe_usb_path(hub_21) and guard_mod.is_safe_usb_path(hub_21), "3c. is_safe_usb_path erlaubt sicheren Hub 2-1 (05e3:0612)")

        # Zusaetzliche Negativtests: 174c auf anderem Port, usb-storage, Hub mit SSD-Kind
        alt_ssd = _mk_usb_dev(sysfs_usb, "2-3", "174c", "55aa", iface_class="ff")
        usb_stor = _mk_usb_dev(sysfs_usb, "1-1.2", "1234", "5678", iface_class="08", iface_driver="usb-storage")
        _ok(not guard_mod.is_safe_usb_path(alt_ssd), "3d. is_safe_usb_path blockiert 174c auch auf anderem Port (2-3)")
        _ok(not guard_mod.is_safe_usb_path(usb_stor), "3e. is_safe_usb_path blockiert usb-storage / bInterfaceClass=08")

        # Live power/control durfte 2-1.1 auf 'on' setzen, aber 2-2 NIEMALS anfassen!
        _ok(_read_attr(os.path.join(alfa_dir, "power", "control")) == "on", "3f. Live power/control=on auf ALFA (2-1.1) gesetzt")
        _ok(_read_attr(os.path.join(ssd_dir, "power", "control")) == "auto", "3g. Live power/control liess SSD (2-2) komplett unberuehrt")

        # Hub mit unsicherem Kind muss blockiert werden
        bad_child = _mk_usb_dev(sysfs_usb, "2-1.2", "174c", "55aa", iface_class="08", iface_driver="uas")
        _ok(not guard_mod.is_safe_usb_path(hub_21), "3h. is_safe_usb_path blockiert Hub 2-1, sobald ein SSD-Kind darunter haengt")
        shutil.rmtree(bad_child)
        shutil.rmtree(alt_ssd)
        shutil.rmtree(usb_stor)

        # --- TEST 4: Cooldown verhindert Reset-Schleifen & Datenschutz ---
        # Szenario: alfa_mon fehlt -> 1. Guard-Lauf macht Rebind, 2. Lauf wird per Cooldown geblockt
        restarted_svcs: list[str] = []
        mock_states = {
            "prepper-alfa.service": "active",
            "prepper-sdr.service": "failed",
            "prepper-icecast.service": "active",
            "nut-driver@eaton.service": "active",
        }
        def _mock_state(s: str) -> str:
            return mock_states.get(s, "active")
        def _mock_restart(s: str) -> bool:
            restarted_svcs.append(s)
            mock_states[s] = "active"
            return True

        st1 = guard_mod.run_guard(
            sysfs_usb=sysfs_usb, net_dir=net_dir, run_dir=run_dir,
            use_systemd=False, do_sleep=False, now_ts=1797700000.0,
            service_state_fn=_mock_state, service_restart_fn=_mock_restart,
        )
        _ok(any("alfa_port_2-1.1:rebind_ok" in a for a in st1["actions_taken"]), "4a. 1. Guard-Lauf fuehrt sicheren Rebind auf 2-1.1 aus")
        _ok("restarted_failed:prepper-sdr.service" in st1["actions_taken"], "4b. Failed-Service prepper-sdr.service wird bei vorhandenem RTL-SDR neu gestartet")

        # 2. Lauf 60 s spaeter (innerhalb 15-Min.-Cooldown) -> kein weiterer Rebind, kein Service-Loop!
        mock_states["prepper-sdr.service"] = "failed"
        st2 = guard_mod.run_guard(
            sysfs_usb=sysfs_usb, net_dir=net_dir, run_dir=run_dir,
            use_systemd=False, do_sleep=False, now_ts=1797700060.0,
            service_state_fn=_mock_state, service_restart_fn=_mock_restart,
        )
        _ok(any(a.startswith("alfa_rebind_skipped_cooldown:") for a in st2["actions_taken"]), "4c. 2. Guard-Lauf blockiert ALFA-Rebind per 15-Min.-Cooldown")
        _ok(any(a.startswith("svc_restart_skipped_cooldown:prepper-sdr.service:") for a in st2["actions_taken"]), "4d. 2. Guard-Lauf blockiert Service-Restart-Schleife per Cooldown")

        # Datenschutz-Check: Keine Seriennummer in status.json oder cooldown.json!
        with open(os.path.join(run_dir, "status.json"), "r", encoding="utf-8") as fh:
            status_raw = fh.read()
        _ok(
            all(sec not in status_raw for sec in ("SSD_SECRET_SERIAL_001", "ALFA_SECRET_SERIAL_999", "RTL_SECRET_1", "USV_SECRET_1", "AIRSPY_SECRET_1")),
            "4e. Datenschutz: status.json im RAM enthaelt keinerlei Seriennummern",
        )

        # --- TEST 5: Drop-ins fuer alle 4 Services korrekt erzeugt ---
        dropins_ok = True
        for svc in TARGET_SERVICES:
            dp = _join_root(root, f"/etc/systemd/system/{svc}.d/90-usb-resilience.conf")
            if not os.path.isfile(dp):
                dropins_ok = False
                break
            with open(dp, "r", encoding="utf-8") as fh:
                txt = fh.read()
            if not ("StartLimitIntervalSec=0" in txt and "Restart=always" in txt and "RestartSec=5" in txt):
                dropins_ok = False
                break
        _ok(dropins_ok, "5a. Systemd-Drop-ins fuer alle 4 Services korrekt erzeugt")
        _ok(not service_exists(root, "nicht-existent.service", live=False), "5b. Nicht existierender Service bekommt kein Drop-in")

        # --- TEST 6: Rollback stellt Originalzustand komplett wieder her ---
        rollback_from_manifest(res1["manifest_path"])
        with open(udev_path, "r", encoding="utf-8") as fh:
            restored_udev = fh.read()
        _ok(restored_udev == old_udev_content, "6a. Rollback stellt bestehende udev-Datei exakt wieder her")
        guard_gone = not os.path.exists(guard_path)
        units_gone = not os.path.exists(_join_root(root, "/etc/systemd/system/prepper-usb-guard.service")) and not os.path.exists(_join_root(root, "/etc/systemd/system/prepper-usb-guard.timer"))
        dropins_gone = all(
            not os.path.exists(_join_root(root, f"/etc/systemd/system/{svc}.d"))
            for svc in TARGET_SERVICES
        )
        _ok(guard_gone and units_gone and dropins_gone, "6b. Rollback entfernt alle neu angelegten Skripte, Units und Drop-in-Ordner")

        # --- TEST 7: Read-Only RTL-SDR-Bindungs-Check (inkl. Datenschutz) ---
        with open(os.path.join(etc_systemd, "prepper-sdr.service"), "w", encoding="utf-8") as fh:
            fh.write("[Service]\nExecStart=/usr/bin/rtl_fm -d 0 -f 144800000\n")
        s_idx = check_rtlsdr_binding(root=root, app_dir=app_dir)
        _ok("WARNUNG: Index-Bindung" in s_idx, "7a. RTL-SDR-Check erkennt Index-Bindung (-d 0)")

        with open(os.path.join(etc_systemd, "prepper-sdr.service"), "w", encoding="utf-8") as fh:
            fh.write("[Service]\nExecStart=/usr/bin/rtl_fm -d 00000101 -f 144800000\n")
        s_ser = check_rtlsdr_binding(root=root, app_dir=app_dir)
        _ok("OK: Seriennummer-Bindung" in s_ser and "00000101" not in s_ser, "7b. RTL-SDR-Check erkennt Seriennummer-Bindung ohne Seriennummer auszugeben")

    print(f"=== Ergebnis: {passed} bestanden, {failed} fehlgeschlagen ===")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BND-Prepper USB-Haertung (usb-hardening-v1)")
    parser.add_argument("--selftest", action="store_true", help="Isolierten Selftest auf Temp-Root ausfuehren")
    parser.add_argument("--root", default="/", help="Ziel-Root-Verzeichnis (Standard: /)")
    parser.add_argument("--backup-dir", default=DEFAULT_BACKUP_DIR, help="Backup-Basisverzeichnis")
    parser.add_argument("--app-dir", default=DEFAULT_APP, help="Prepper-Dashboard-Verzeichnis")
    args = parser.parse_args(argv)

    if args.selftest:
        return run_selftest()

    if args.root == "/" and hasattr(os, "geteuid") and os.geteuid() != 0:
        print("FEHLER: Live-Ausfuehrung benoetigt root-Rechte (sudo python3 apply-usb-hardening.py).", file=sys.stderr)
        return 1

    try:
        res = apply_all(root=args.root, backup_dir=args.backup_dir, app_dir=args.app_dir)
        print(f"[OK] {MARKER} erfolgreich angewendet.")
        print(f"  Backup:           {res['manifest_path']}")
        print(f"  Geschrieben:      {len(res['written'])} Dateien")
        print(f"  Services gehaertet: {', '.join(res['services_hardened']) or 'keine'}")
        print(f"  Live power=on:    {', '.join(res['power_updated']) or 'bereits alle on / keine Aenderung'}")
        print(f"  SSD geschuetzt:   {', '.join(res['power_protected']) or 'aktiv (174c/2-2/uas tabu)'}")
        print(f"  {res['rtlsdr_summary']}")
        return 0
    except Exception as exc:
        print(f"[FEHLER] Anwendung abgebrochen und vollstaendig zurueckgerollt: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
