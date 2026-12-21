#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-autorecovery.py

Installiert das SSD- und SDR-sichere ALFA-Auto-Recovery (MT7612U, 0e8d:7612)
fuer BND-Prepper ohne Neustart-Sperren und ohne Aenderungen an dashboard.py:
  1. /etc/modprobe.d/mt76_usb.conf               (disable_usb_sg=1)
  2. /etc/udev/rules.d/90-prepper-alfa-power.rules (power/control=on fuer ALFA & Genesys-Hubs)
  3. /usr/local/bin/prepper-alfa-reset.py        (--mode shutdown | --mode watchdog)
  4. /etc/systemd/system/prepper-alfa-shutdown.service
  5. /etc/systemd/system/prepper-alfa-watchdog.service
  6. /etc/systemd/system/prepper-alfa-watchdog.timer

Idempotent, mit Backup unter /home/fmg/prepper-patch-backups/ und automatischem Rollback.
"""
import argparse
import datetime
import importlib.util
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time

PATCH_NAME = "alfa-autorecovery"
PATCH_VERSION = "1.0.0"
DEFAULT_BACKUP_ROOT = "/home/fmg/prepper-patch-backups"

MODPROBE_CONF = """# prepper-alfa-autorecovery: verhindert USB-3.0-Scatter-Gather-Haenger am Pi 4 (VL805 xHCI)
options mt76_usb disable_usb_sg=1
"""

UDEV_RULES = """# prepper-alfa-autorecovery: USB-Autosuspend gezielt fuer ALFA (MT7612U) und Genesys-Logic-Hubs deaktivieren
ACTION=="add|change", SUBSYSTEM=="usb", ATTR{idVendor}=="0e8d", ATTR{idProduct}=="7612", TEST=="power/control", ATTR{power/control}="on"
ACTION=="add|change", SUBSYSTEM=="usb", ATTR{idVendor}=="05e3", ATTR{idProduct}=="0612", TEST=="power/control", ATTR{power/control}="on"
ACTION=="add|change", SUBSYSTEM=="usb", ATTR{idVendor}=="05e3", ATTR{idProduct}=="0610", TEST=="power/control", ATTR{power/control}="on"
"""

SHUTDOWN_SERVICE = """[Unit]
Description=Prepper ALFA (MT7612U) sauber vor Reboot/Shutdown zuruecksetzen
After=prepper-alfa.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=/usr/bin/python3 /usr/local/bin/prepper-alfa-reset.py --mode shutdown
TimeoutStopSec=25

[Install]
WantedBy=multi-user.target
"""

WATCHDOG_SERVICE = """[Unit]
Description=Prepper ALFA (MT7612U) Auto-Recovery Watchdog
After=prepper-alfa.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/bin/prepper-alfa-reset.py --mode watchdog
TimeoutStartSec=45
"""

WATCHDOG_TIMER = """[Unit]
Description=Prepper ALFA Auto-Recovery Watchdog Timer (alle 2 Minuten)

[Timer]
OnBootSec=90s
OnUnitActiveSec=2min
Unit=prepper-alfa-watchdog.service

[Install]
WantedBy=timers.target
"""

RESET_SCRIPT = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prepper-alfa-reset.py -- SSD- und SDR-sicheres Shutdown- & Watchdog-Recovery fuer ALFA MT7612U (0e8d:7612).

NIEMALS uhubctl, NIEMALS authorized auf Hubs oder Bus 2 (schuetzt SSD 174c:55aa, USV und SDRs).
"""
import argparse
import datetime
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ALFA_VID = "0e8d"
ALFA_PID = "7612"
ALFA_IFACE = "alfa_mon"
ALFA_SERVICE = "prepper-alfa.service"

# Harter Schutz: diese Geraete sowie USB-Hubs (bDeviceClass 09) duerfen NIEMALS angefasst werden.
FORBIDDEN_USB_IDS = frozenset({
    ("174c", "55aa"),  # 52Pi Mini Tower SATA-USB-SSD
    ("0bda", "2838"),  # RTL-SDR Sticks
    ("1d50", "60a1"),  # Airspy SDR
    ("0463", "ffff"),  # EATON Ellipse PRO USV
    ("05e3", "0612"),  # Genesys Logic USB 3.0 Hub
    ("05e3", "0610"),  # Genesys Logic USB 2.0 Hub
})

USBDEVFS_RESET = 0x5514
OK_STATES = frozenset({"scanning", "active", "running", "ok"})
STATUS_FILE_DEFAULT = "/run/prepper-alfa/status.json"
STATE_FILE_DEFAULT = "/run/prepper-alfa-watchdog.json"
PUSHOVER_CFG_DEFAULT = "/home/fmg/prepper-dashboard/pushover.cfg"
PUSHOVER_ENV_DEFAULT = "/home/fmg/prepper-dashboard/.env"
PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
STATUS_MAX_AGE_S = 120.0
MAX_VISIBLE_ATTEMPTS = 3
MIN_BACKOFF_S = 90.0
_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")


def log(msg: str) -> None:
    print(f"prepper-alfa-reset: {msg}", flush=True)


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def find_alfa_usb_devices(sysfs_usb_root: str = "/sys/bus/usb/devices") -> list:
    """Findet ausschliesslich echte 0e8d:7612 USB-Geraete (niemals Hubs, SSD, USV oder SDRs)."""
    found = []
    if not os.path.isdir(sysfs_usb_root):
        return found
    for entry in sorted(os.listdir(sysfs_usb_root)):
        if ":" in entry or entry.startswith("usb"):
            continue
        dev_dir = os.path.join(sysfs_usb_root, entry)
        if not os.path.isdir(dev_dir):
            continue
        vid = _read_text(os.path.join(dev_dir, "idVendor")).lower()
        pid = _read_text(os.path.join(dev_dir, "idProduct")).lower()
        if not vid or not pid:
            continue
        if (vid, pid) in FORBIDDEN_USB_IDS:
            continue
        if vid != ALFA_VID or pid != ALFA_PID:
            continue
        dev_class = _read_text(os.path.join(dev_dir, "bDeviceClass")).lower()
        if dev_class == "09":
            continue
        bus_s = _read_text(os.path.join(dev_dir, "busnum"))
        dev_s = _read_text(os.path.join(dev_dir, "devnum"))
        if not (bus_s.isdigit() and dev_s.isdigit()):
            continue
        bus_n = int(bus_s)
        dev_n = int(dev_s)
        if bus_n <= 0 or dev_n <= 0:
            continue
        devnode = f"/dev/bus/usb/{bus_n:03d}/{dev_n:03d}"
        found.append({
            "sysname": entry,
            "vid": vid,
            "pid": pid,
            "busnum": bus_n,
            "devnum": dev_n,
            "devnode": devnode,
        })
    return found


def usb_reset_device(devnode: str, ioctl_fn=None) -> bool:
    """Fuehrt gezielten USBDEVFS_RESET auf genau einem 0e8d:7612-Device-Node aus."""
    if not devnode.startswith("/dev/bus/usb/"):
        log(f"USB-Reset verweigert (ungueltiger Pfad): {devnode}")
        return False
    if ioctl_fn is not None:
        return bool(ioctl_fn(devnode, USBDEVFS_RESET))
    if not os.path.exists(devnode):
        log(f"USB-Device-Node fehlt: {devnode}")
        return False
    fd = -1
    try:
        fd = os.open(devnode, os.O_WRONLY)
        fcntl.ioctl(fd, USBDEVFS_RESET, 0)
        log(f"USBDEVFS_RESET OK fuer {devnode}")
        return True
    except OSError as exc:
        log(f"USBDEVFS_RESET fehlgeschlagen fuer {devnode}: {exc}")
        return False
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def default_run_cmd(args: list, timeout: float = 15.0) -> tuple:
    try:
        cp = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return cp.returncode, (cp.stdout or "").strip(), (cp.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", f"Befehl nicht gefunden: {args[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Timeout nach {timeout}s"
    except Exception as exc:
        return 1, "", str(exc)


def iface_exists(iface: str = ALFA_IFACE, net_root: str = "/sys/class/net") -> bool:
    return os.path.isdir(os.path.join(net_root, iface))


def _clean_key(val) -> str:
    txt = "".join(str(val or "").split())
    if not txt or len(txt) > 64 or any(ch not in _KEY_CHARS for ch in txt):
        return ""
    return txt


def load_pushover_creds(
    cfg_path: str = PUSHOVER_CFG_DEFAULT,
    env_path: str = PUSHOVER_ENV_DEFAULT,
    environ=None,
) -> tuple:
    """Liest Pushover-Zugangsdaten primaer aus pushover.cfg (wie dashboard.py), sonst .env / Env."""
    env = os.environ if environ is None else environ
    # 1. Primaer: /home/fmg/prepper-dashboard/pushover.cfg (JSON, Rechte 600)
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                enabled = str(raw.get("enabled", "1")).strip().lower()
                user = _clean_key(raw.get("user"))
                token = _clean_key(raw.get("token"))
                if enabled in ("0", "false", "no", "off"):
                    return "", "", "disabled_in_cfg"
                if user and token:
                    return token, user, "pushover.cfg"
        except Exception:
            pass
    # 2. Fallback: .env
    if os.path.isfile(env_path):
        env_vals = {}
        try:
            with open(env_path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    env_vals[k.strip()] = v.strip().strip('"').strip("'")
            token = _clean_key(env_vals.get("PUSHOVER_TOKEN"))
            user = _clean_key(env_vals.get("PUSHOVER_USER"))
            if token and user:
                return token, user, ".env"
        except OSError:
            pass
    # 3. Fallback: Umgebungsvariablen
    token = _clean_key(env.get("PUSHOVER_TOKEN"))
    user = _clean_key(env.get("PUSHOVER_USER"))
    if token and user:
        return token, user, "env"
    return "", "", "missing"


def send_pushover(
    title: str,
    message: str,
    cfg_path: str = PUSHOVER_CFG_DEFAULT,
    env_path: str = PUSHOVER_ENV_DEFAULT,
    environ=None,
    http_post_fn=None,
) -> bool:
    token, user, source = load_pushover_creds(cfg_path=cfg_path, env_path=env_path, environ=environ)
    if not token or not user:
        log(f"Pushover uebersprungen ({source}): {title}")
        return False
    payload = {
        "token": token,
        "user": user,
        "title": title[:120],
        "message": message[:512],
        "priority": "0",
    }
    if http_post_fn is not None:
        ok = bool(http_post_fn(PUSHOVER_URL, payload))
        log(f"Pushover ({source}) {'gesendet' if ok else 'fehlgeschlagen'}: {title}")
        return ok
    try:
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(PUSHOVER_URL, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            ok = 200 <= getattr(resp, "status", 0) < 300
        log(f"Pushover ({source}) {'gesendet' if ok else 'fehlgeschlagen'}: {title}")
        return ok
    except Exception as exc:
        log(f"Pushover-Versand fehlgeschlagen ({type(exc).__name__}): {title}")
        return False


def read_alfa_status(status_path: str = STATUS_FILE_DEFAULT, now: float = None) -> dict:
    """Prueft /run/prepper-alfa/status.json analog zu drohnen_page.py und fullcheck.sh."""
    now_ts = time.time() if now is None else float(now)
    if not os.path.isfile(status_path):
        return {"healthy": False, "state": "missing", "age_s": None, "reason": "status.json fehlt"}
    try:
        st = os.stat(status_path)
        with open(status_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return {"healthy": False, "state": "invalid", "age_s": None, "reason": "kein JSON-Objekt"}
        age_mtime = max(0.0, now_ts - st.st_mtime)
        age_ts = age_mtime
        ts_raw = data.get("ts")
        if isinstance(ts_raw, str) and ts_raw.strip():
            try:
                dt = datetime.datetime.fromisoformat(ts_raw.strip())
                age_ts = max(0.0, now_ts - dt.timestamp())
            except Exception:
                pass
        age = max(age_mtime, age_ts)
        state_raw = str(data.get("state") or "unknown").strip()
        state = state_raw.lower()
        bpf_ok = bool(data.get("bpf_active") is True)
        last_err = str(data.get("last_error") or "").strip()
        healthy = (state in OK_STATES) and bpf_ok and (not last_err) and (age < STATUS_MAX_AGE_S)
        reason = "ok"
        if not healthy:
            if age >= STATUS_MAX_AGE_S:
                reason = f"status.json veraltet ({int(age)}s)"
            elif state not in OK_STATES:
                reason = f"state={state_raw}"
            elif not bpf_ok:
                reason = "bpf_active=false"
            elif last_err:
                reason = f"last_error={last_err[:80]}"
        return {"healthy": healthy, "state": state, "age_s": round(age, 1), "reason": reason}
    except Exception as exc:
        return {"healthy": False, "state": "error", "age_s": None, "reason": type(exc).__name__}


def load_watchdog_state(state_path: str = STATE_FILE_DEFAULT) -> dict:
    default = {"attempts": 0, "last_attempt_ts": 0.0, "pushover_sent": False, "outage_mode": ""}
    if not os.path.isfile(state_path):
        return default
    try:
        with open(state_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return default
        return {
            "attempts": int(raw.get("attempts") or 0),
            "last_attempt_ts": float(raw.get("last_attempt_ts") or 0.0),
            "pushover_sent": bool(raw.get("pushover_sent") is True),
            "outage_mode": str(raw.get("outage_mode") or ""),
        }
    except Exception:
        return default


def save_watchdog_state(state: dict, state_path: str = STATE_FILE_DEFAULT) -> None:
    parent = os.path.dirname(state_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, sort_keys=True)
    os.replace(tmp, state_path)


def clear_watchdog_state(state_path: str = STATE_FILE_DEFAULT) -> None:
    try:
        if os.path.exists(state_path):
            os.remove(state_path)
    except OSError:
        pass


def run_shutdown(
    run_cmd=default_run_cmd,
    sysfs_usb_root: str = "/sys/bus/usb/devices",
    net_root: str = "/sys/class/net",
    ioctl_fn=None,
) -> int:
    log("Shutdown-Hook gestartet (ALFA MT7612U sauber herunterfahren)")
    rc, _, err = run_cmd(["systemctl", "stop", ALFA_SERVICE], timeout=12.0)
    log(f"systemctl stop {ALFA_SERVICE}: rc={rc}" + (f" ({err})" if err else ""))

    if iface_exists(ALFA_IFACE, net_root=net_root):
        rc, _, err = run_cmd(["ip", "link", "set", ALFA_IFACE, "down"], timeout=5.0)
        log(f"ip link set {ALFA_IFACE} down: rc={rc}" + (f" ({err})" if err else ""))
    else:
        log(f"Interface {ALFA_IFACE} nicht vorhanden, ueberspringe link down")

    rc, _, err = run_cmd(["modprobe", "-r", "mt76x2u"], timeout=8.0)
    log(f"modprobe -r mt76x2u: rc={rc}" + (f" ({err})" if err else ""))

    devices = find_alfa_usb_devices(sysfs_usb_root=sysfs_usb_root)
    if not devices:
        log("Kein 0e8d:7612 am USB-Bus gefunden, kein USBDEVFS_RESET noetig")
    else:
        for dev in devices:
            log(f"Setze gezielten USBDEVFS_RESET fuer {dev['sysname']} ({dev['devnode']})")
            usb_reset_device(dev["devnode"], ioctl_fn=ioctl_fn)
    log("Shutdown-Hook beendet")
    return 0


def run_watchdog(
    run_cmd=default_run_cmd,
    sysfs_usb_root: str = "/sys/bus/usb/devices",
    net_root: str = "/sys/class/net",
    status_path: str = STATUS_FILE_DEFAULT,
    state_path: str = STATE_FILE_DEFAULT,
    cfg_path: str = PUSHOVER_CFG_DEFAULT,
    env_path: str = PUSHOVER_ENV_DEFAULT,
    environ=None,
    ioctl_fn=None,
    http_post_fn=None,
    sleep_fn=time.sleep,
    now_fn=time.time,
) -> int:
    # 1. Respektiere absichtlich gestoppten / deaktivierten Dienst
    rc_en, out_en, _ = run_cmd(["systemctl", "is-enabled", ALFA_SERVICE], timeout=5.0)
    if out_en.strip() in ("disabled", "masked"):
        log(f"{ALFA_SERVICE} ist {out_en.strip()} – Watchdog inaktiv")
        return 0
    rc_act, out_act, _ = run_cmd(["systemctl", "is-active", ALFA_SERVICE], timeout=5.0)
    act = out_act.strip()
    if act not in ("active", "activating", "failed"):
        log(f"{ALFA_SERVICE} Status '{act or 'inactive'}' (absichtlich gestoppt) – kein Eingriff")
        return 0

    now_ts = float(now_fn())
    status = read_alfa_status(status_path=status_path, now=now_ts)
    if status["healthy"]:
        if os.path.exists(state_path):
            log("ALFA-Sensor wieder gesund – Watchdog-Status zurueckgesetzt")
            clear_watchdog_state(state_path)
        return 0

    wstate = load_watchdog_state(state_path)
    devices = find_alfa_usb_devices(sysfs_usb_root=sysfs_usb_root)

    # Fall 2: Stick fehlt komplett am USB-Bus -> KEIN Hub-Reset, einmalig Pushover
    if not devices:
        log(f"ALFA ungesund ({status['reason']}) und 0e8d:7612 fehlt am USB-Bus (kein Hub-Reset wegen SSD/SDR-Schutz)")
        wstate["outage_mode"] = "missing"
        if not wstate["pushover_sent"]:
            send_pushover(
                "BND-Prepper: ALFA-Stick fehlt",
                "ALFA-Monitor (0e8d:7612) fehlt am USB-Bus (Status recovering). Bitte Stick kurz ab- und wieder anstecken.",
                cfg_path=cfg_path,
                env_path=env_path,
                environ=environ,
                http_post_fn=http_post_fn,
            )
            wstate["pushover_sent"] = True
        save_watchdog_state(wstate, state_path)
        return 0

    # Fall 1: Stick ist am USB-Bus sichtbar
    wstate["outage_mode"] = "visible"
    attempts = wstate["attempts"]
    if attempts >= MAX_VISIBLE_ATTEMPTS:
        log(f"ALFA bleibt nach {attempts} Versuchen ungesund ({status['reason']}) – keine weitere Schleife")
        if not wstate["pushover_sent"]:
            send_pushover(
                "BND-Prepper: ALFA-Recovery erschoepft",
                "ALFA-Monitor (0e8d:7612) ist am USB-Bus sichtbar, bleibt aber nach 3 Recovery-Versuchen ungesund. Bitte Stick pruefen.",
                cfg_path=cfg_path,
                env_path=env_path,
                environ=environ,
                http_post_fn=http_post_fn,
            )
            wstate["pushover_sent"] = True
            save_watchdog_state(wstate, state_path)
        return 0

    if attempts > 0 and (now_ts - wstate["last_attempt_ts"]) < MIN_BACKOFF_S:
        rem = int(MIN_BACKOFF_S - (now_ts - wstate["last_attempt_ts"]))
        log(f"Backoff aktiv ({rem}s verbleibend) – ueberspringe Versuch {attempts + 1}")
        return 0

    next_attempt = attempts + 1
    if next_attempt == 1:
        log(f"Recovery-Versuch 1/{MAX_VISIBLE_ATTEMPTS} ({status['reason']}): rfkill + Interface + Service-Restart")
        run_cmd(["rfkill", "unblock", "wifi"], timeout=5.0)
        if iface_exists(ALFA_IFACE, net_root=net_root):
            run_cmd(["ip", "link", "set", ALFA_IFACE, "up"], timeout=5.0)
        run_cmd(["systemctl", "restart", ALFA_SERVICE], timeout=15.0)
    else:
        log(f"Recovery-Versuch {next_attempt}/{MAX_VISIBLE_ATTEMPTS} ({status['reason']}): Treiber-Reload + gezielter USBDEVFS_RESET")
        run_cmd(["systemctl", "stop", ALFA_SERVICE], timeout=12.0)
        if iface_exists(ALFA_IFACE, net_root=net_root):
            run_cmd(["ip", "link", "set", ALFA_IFACE, "down"], timeout=5.0)
        run_cmd(["modprobe", "-r", "mt76x2u"], timeout=8.0)
        for dev in devices:
            usb_reset_device(dev["devnode"], ioctl_fn=ioctl_fn)
        sleep_fn(2.0)
        run_cmd(["modprobe", "mt76x2u"], timeout=8.0)
        sleep_fn(2.0)
        run_cmd(["systemctl", "start", ALFA_SERVICE], timeout=15.0)

    wstate["attempts"] = next_attempt
    wstate["last_attempt_ts"] = now_ts
    save_watchdog_state(wstate, state_path)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prepper ALFA (MT7612U) Shutdown- & Watchdog-Helper")
    parser.add_argument("--mode", choices=("shutdown", "watchdog"), required=True)
    args = parser.parse_args(argv)
    if args.mode == "shutdown":
        return run_shutdown()
    return run_watchdog()


if __name__ == "__main__":
    sys.exit(main())
'''


TARGET_SPECS = [
    ("etc/modprobe.d/mt76_usb.conf", MODPROBE_CONF, 0o644),
    ("etc/udev/rules.d/90-prepper-alfa-power.rules", UDEV_RULES, 0o644),
    ("usr/local/bin/prepper-alfa-reset.py", RESET_SCRIPT, 0o755),
    ("etc/systemd/system/prepper-alfa-shutdown.service", SHUTDOWN_SERVICE, 0o644),
    ("etc/systemd/system/prepper-alfa-watchdog.service", WATCHDOG_SERVICE, 0o644),
    ("etc/systemd/system/prepper-alfa-watchdog.timer", WATCHDOG_TIMER, 0o644),
]

POWER_ON_TARGETS = frozenset({
    ("0e8d", "7612"),
    ("05e3", "0612"),
    ("05e3", "0610"),
})


def _run(args, timeout=20):
    cp = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )
    return cp.returncode, (cp.stdout or "").strip(), (cp.stderr or "").strip()


def _target_path(root: str, rel: str) -> str:
    return os.path.join(root, rel)


def _needs_write(path: str, content: str, mode: int) -> bool:
    if not os.path.isfile(path):
        return True
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() != content:
                return True
        if (os.stat(path).st_mode & 0o777) != mode:
            return True
        return False
    except OSError:
        return True


def _apply_sysfs_power_on(sysfs_usb_root: str = "/sys/bus/usb/devices") -> int:
    """Setzt power/control=on direkt fuer bereits vorhandene Ziel-Geraete (kein udevadm trigger!)."""
    updated = 0
    if not os.path.isdir(sysfs_usb_root):
        return updated
    for entry in sorted(os.listdir(sysfs_usb_root)):
        if ":" in entry or entry.startswith("usb"):
            continue
        dev_dir = os.path.join(sysfs_usb_root, entry)
        try:
            with open(os.path.join(dev_dir, "idVendor"), "r", encoding="utf-8") as fh:
                vid = fh.read().strip().lower()
            with open(os.path.join(dev_dir, "idProduct"), "r", encoding="utf-8") as fh:
                pid = fh.read().strip().lower()
        except OSError:
            continue
        if (vid, pid) not in POWER_ON_TARGETS:
            continue
        pwr = os.path.join(dev_dir, "power", "control")
        if os.path.isfile(pwr):
            try:
                with open(pwr, "w", encoding="utf-8") as fh:
                    fh.write("on\n")
                updated += 1
            except OSError:
                pass
    return updated


def _alfa_present(sysfs_usb_root: str = "/sys/bus/usb/devices") -> bool:
    if not os.path.isdir(sysfs_usb_root):
        return False
    for entry in os.listdir(sysfs_usb_root):
        if ":" in entry or entry.startswith("usb"):
            continue
        dev_dir = os.path.join(sysfs_usb_root, entry)
        try:
            with open(os.path.join(dev_dir, "idVendor"), "r", encoding="utf-8") as fh:
                vid = fh.read().strip().lower()
            with open(os.path.join(dev_dir, "idProduct"), "r", encoding="utf-8") as fh:
                pid = fh.read().strip().lower()
            if vid == "0e8d" and pid == "7612":
                return True
        except OSError:
            continue
    return False


def install_patch(
    root: str = "/",
    backup_root: str = DEFAULT_BACKUP_ROOT,
    apply_system: bool = True,
    fail_after_write: bool = False,
) -> dict:
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(backup_root, f"{PATCH_NAME}-{ts}")
    pending = [(rel, content, mode) for (rel, content, mode) in TARGET_SPECS if _needs_write(_target_path(root, rel), content, mode)]

    if not pending:
        # Bereits idempotent auf Zielstand
        sys_info = {}
        if apply_system:
            _run(["udevadm", "control", "--reload-rules"])
            _apply_sysfs_power_on()
            _run(["systemctl", "daemon-reload"])
            _run(["systemctl", "enable", "--now", "prepper-alfa-shutdown.service", "prepper-alfa-watchdog.timer"])
            sys_info = _collect_system_status()
        return {"changed": 0, "backup_dir": None, "system": sys_info}

    os.makedirs(backup_dir, exist_ok=True)
    manifest = {"patch": PATCH_NAME, "version": PATCH_VERSION, "ts": ts, "existing": [], "created": []}
    written_existing = []
    written_created = []

    try:
        # 1. Backup erstellen
        for rel, _, _ in pending:
            dst = _target_path(root, rel)
            if os.path.exists(dst):
                bak = os.path.join(backup_dir, "files", rel)
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                shutil.copy2(dst, bak)
                manifest["existing"].append(rel)
            else:
                manifest["created"].append(rel)
        with open(os.path.join(backup_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2, sort_keys=True)

        # 2. Dateien atomar schreiben
        for rel, content, mode in pending:
            dst = _target_path(root, rel)
            existed = os.path.exists(dst)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".tmp.patch"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.chmod(tmp, mode)
            os.replace(tmp, dst)
            os.chmod(dst, mode)
            if apply_system and os.geteuid() == 0:
                os.chown(dst, 0, 0)
            if existed:
                written_existing.append(rel)
            else:
                written_created.append(rel)

        # Syntax-Pruefung des installierten Helper-Skripts
        helper_path = _target_path(root, "usr/local/bin/prepper-alfa-reset.py")
        py_compile.compile(helper_path, doraise=True)

        if fail_after_write:
            raise RuntimeError("simulierter Rollback-Testfehler")

        sys_info = {}
        if apply_system:
            rc_u, _, err_u = _run(["udevadm", "control", "--reload-rules"])
            if rc_u != 0:
                raise RuntimeError(f"udevadm reload fehlgeschlagen: {err_u}")
            pwr_cnt = _apply_sysfs_power_on()
            rc_d, _, err_d = _run(["systemctl", "daemon-reload"])
            if rc_d != 0:
                raise RuntimeError(f"systemctl daemon-reload fehlgeschlagen: {err_d}")
            rc_e, _, err_e = _run([
                "systemctl", "enable", "--now",
                "prepper-alfa-shutdown.service",
                "prepper-alfa-watchdog.timer",
            ])
            if rc_e != 0:
                raise RuntimeError(f"systemctl enable --now fehlgeschlagen: {err_e}")
            sys_info = _collect_system_status()
            sys_info["power_on_applied"] = pwr_cnt

        return {"changed": len(pending), "backup_dir": backup_dir, "system": sys_info}
    except Exception as exc:
        # Automatischer Rollback
        for rel in written_created:
            p = _target_path(root, rel)
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        for rel in written_existing:
            bak = os.path.join(backup_dir, "files", rel)
            dst = _target_path(root, rel)
            if os.path.exists(bak):
                try:
                    shutil.copy2(bak, dst)
                except OSError:
                    pass
        if apply_system:
            _run(["systemctl", "daemon-reload"])
        raise RuntimeError(f"Installation fehlgeschlagen (Rollback ausgefuehrt): {exc}") from exc


def _collect_system_status() -> dict:
    _, sd_act, _ = _run(["systemctl", "is-active", "prepper-alfa-shutdown.service"])
    _, sd_en, _ = _run(["systemctl", "is-enabled", "prepper-alfa-shutdown.service"])
    _, wd_act, _ = _run(["systemctl", "is-active", "prepper-alfa-watchdog.timer"])
    _, wd_en, _ = _run(["systemctl", "is-enabled", "prepper-alfa-watchdog.timer"])
    return {
        "shutdown": f"{sd_en}/{sd_act}",
        "watchdog_timer": f"{wd_en}/{wd_act}",
        "alfa_usb": "vorhanden" if _alfa_present() else "fehlt",
    }


def _make_mock_usb_dev(sysfs_root, name, vid, pid, busnum, devnum, dev_class="00"):
    d = os.path.join(sysfs_root, name)
    os.makedirs(os.path.join(d, "power"), exist_ok=True)
    for k, v in (
        ("idVendor", vid),
        ("idProduct", pid),
        ("busnum", str(busnum)),
        ("devnum", str(devnum)),
        ("bDeviceClass", dev_class),
    ):
        with open(os.path.join(d, k), "w", encoding="utf-8") as fh:
            fh.write(v + "\n")
    with open(os.path.join(d, "power", "control"), "w", encoding="utf-8") as fh:
        fh.write("auto\n")
    return d


def run_selftest() -> int:
    print("SELFTEST: starte Pruefungen fuer apply-alfa-autorecovery.py ...", flush=True)
    # 1. Syntax-Check auf Patch selbst
    py_compile.compile(os.path.abspath(__file__), doraise=True)
    print("  [OK] py_compile Patch-Skript")

    with tempfile.TemporaryDirectory(prefix="alfa-autorecovery-test-") as td:
        root = os.path.join(td, "root")
        bak_root = os.path.join(td, "backups")
        os.makedirs(root, exist_ok=True)

        # 2. Erstinstallation + Idempotenz
        r1 = install_patch(root=root, backup_root=bak_root, apply_system=False)
        assert r1["changed"] == len(TARGET_SPECS), f"erwartet {len(TARGET_SPECS)}, bekam {r1['changed']}"
        assert r1["backup_dir"] and os.path.isfile(os.path.join(r1["backup_dir"], "manifest.json"))
        for rel, content, mode in TARGET_SPECS:
            p = _target_path(root, rel)
            assert os.path.isfile(p), f"Datei fehlt: {p}"
            assert (os.stat(p).st_mode & 0o777) == mode, f"Mode falsch fuer {rel}"
            with open(p, "r", encoding="utf-8") as fh:
                assert fh.read() == content
        r2 = install_patch(root=root, backup_root=bak_root, apply_system=False)
        assert r2["changed"] == 0, f"Idempotenz verletzt: {r2['changed']}"
        print("  [OK] Erstinstallation, Dateirechte, Manifest & Idempotenz (2. Lauf: 0 Aenderungen)")

        # 3. Rollback-Test
        rb_root = os.path.join(td, "rb-root")
        existing_file = _target_path(rb_root, "etc/modprobe.d/mt76_usb.conf")
        os.makedirs(os.path.dirname(existing_file), exist_ok=True)
        with open(existing_file, "w", encoding="utf-8") as fh:
            fh.write("# alt\n")
        failed = False
        try:
            install_patch(root=rb_root, backup_root=bak_root, apply_system=False, fail_after_write=True)
        except RuntimeError:
            failed = True
        assert failed, "Rollback-Fehler wurde nicht ausgeloest"
        with open(existing_file, "r", encoding="utf-8") as fh:
            assert fh.read() == "# alt\n", "Bestehende Datei nicht wiederhergestellt"
        assert not os.path.exists(_target_path(rb_root, "usr/local/bin/prepper-alfa-reset.py")), "Neu angelegte Datei nicht entfernt"
        print("  [OK] Automatischer Rollback (Altdatei wiederhergestellt, Neudateien entfernt)")

        # 4. Generiertes Helper-Skript laden & Unit-Tests ausfuehren
        helper_path = _target_path(root, "usr/local/bin/prepper-alfa-reset.py")
        py_compile.compile(helper_path, doraise=True)
        spec = importlib.util.spec_from_file_location("prepper_alfa_reset", helper_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        print("  [OK] py_compile & Import prepper-alfa-reset.py")

        # 5. Mock-Sysfs Guard-Test (SSD, Hubs, RTL-SDR, Airspy, USV duerfen NIE matchen)
        sysfs = os.path.join(td, "sysfs-usb")
        os.makedirs(sysfs, exist_ok=True)
        _make_mock_usb_dev(sysfs, "2-1", "05e3", "0612", 2, 2, "09")
        _make_mock_usb_dev(sysfs, "1-1.1", "05e3", "0610", 1, 3, "09")
        _make_mock_usb_dev(sysfs, "2-2", "174c", "55aa", 2, 3, "00")
        _make_mock_usb_dev(sysfs, "1-1.1.2", "0bda", "2838", 1, 5, "00")
        _make_mock_usb_dev(sysfs, "1-1.4", "1d50", "60a1", 1, 6, "00")
        _make_mock_usb_dev(sysfs, "1-1.3", "0463", "ffff", 1, 7, "00")
        _make_mock_usb_dev(sysfs, "2-1.4", "0e8d", "7612", 2, 9, "00")
        _make_mock_usb_dev(sysfs, "2-1.4:1.0", "0e8d", "7612", 2, 9, "00")  # Interface, kein Device
        devs = mod.find_alfa_usb_devices(sysfs)
        assert len(devs) == 1 and devs[0]["sysname"] == "2-1.4" and devs[0]["devnode"] == "/dev/bus/usb/002/009", f"Unerwartete Treffer: {devs}"
        # Test _apply_sysfs_power_on: nur 0e8d:7612, 05e3:0612, 05e3:0610 -> on; SSD bleibt auto!
        cnt = _apply_sysfs_power_on(sysfs)
        assert cnt == 3, f"power_on count={cnt}"
        assert open(os.path.join(sysfs, "2-2/power/control")).read().strip() == "auto", "SSD power/control wurde angefasst!"
        assert open(os.path.join(sysfs, "2-1.4/power/control")).read().strip() == "on"
        print("  [OK] Sysfs-Guards: nur 0e8d:7612 fuer Reset, SSD/Hubs/SDRs/USV strikt geschuetzt")

        # 6. Shutdown-Hook Ablauf
        cmds = []
        resets = []
        net_root = os.path.join(td, "net")
        os.makedirs(os.path.join(net_root, "alfa_mon"), exist_ok=True)
        def fake_cmd(args, timeout=15.0):
            cmds.append(args)
            if args[:2] == ["systemctl", "is-enabled"]:
                return 0, "enabled", ""
            if args[:2] == ["systemctl", "is-active"]:
                return 0, "active", ""
            return 0, "", ""
        def fake_ioctl(devnode, req):
            resets.append((devnode, req))
            return True
        rc = mod.run_shutdown(run_cmd=fake_cmd, sysfs_usb_root=sysfs, net_root=net_root, ioctl_fn=fake_ioctl)
        assert rc == 0
        assert cmds == [
            ["systemctl", "stop", "prepper-alfa.service"],
            ["ip", "link", "set", "alfa_mon", "down"],
            ["modprobe", "-r", "mt76x2u"],
        ], f"Shutdown-Befehle: {cmds}"
        assert resets == [("/dev/bus/usb/002/009", 0x5514)]
        print("  [OK] Shutdown-Hook Reihenfolge (stop -> link down -> modprobe -r -> USBDEVFS_RESET)")

        # 7. Watchdog-Zustandsautomat
        status_file = os.path.join(td, "status.json")
        state_file = os.path.join(td, "wd-state.json")
        cfg_file = os.path.join(td, "pushover.cfg")
        with open(cfg_file, "w", encoding="utf-8") as fh:
            json.dump({"enabled": "1", "user": "TestUserKey123", "token": "TestAppToken456"}, fh)
        pushes = []
        def fake_post(url, payload):
            pushes.append((url, payload["title"], payload["message"]))
            return True

        now_box = [1000000.0]
        def write_status(state, bpf=True, age_offset=5.0, err=None):
            t_val = now_box[0] - age_offset
            ts_iso = datetime.datetime.fromtimestamp(t_val).isoformat()
            with open(status_file, "w", encoding="utf-8") as fh:
                json.dump({"state": state, "bpf_active": bpf, "ts": ts_iso, "last_error": err}, fh)
            os.utime(status_file, (t_val, t_val))

        # 7a) Gesund -> keine Aktion
        cmds.clear()
        write_status("scanning", bpf=True)
        mod.run_watchdog(
            run_cmd=fake_cmd, sysfs_usb_root=sysfs, net_root=net_root,
            status_path=status_file, state_path=state_file, cfg_path=cfg_file,
            ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
        )
        assert not os.path.exists(state_file) and len(pushes) == 0

        # 7b) Recovering + Stick da -> Versuch 1, 2, 3, dann Stop + 1x Pushover
        write_status("recovering", bpf=False)
        for expected_attempt in (1, 2, 3):
            cmds.clear()
            resets.clear()
            mod.run_watchdog(
                run_cmd=fake_cmd, sysfs_usb_root=sysfs, net_root=net_root,
                status_path=status_file, state_path=state_file, cfg_path=cfg_file,
                ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
            )
            st = mod.load_watchdog_state(state_file)
            assert st["attempts"] == expected_attempt
            if expected_attempt == 1:
                assert ["rfkill", "unblock", "wifi"] in cmds and ["systemctl", "restart", "prepper-alfa.service"] in cmds
            else:
                assert ["modprobe", "-r", "mt76x2u"] in cmds and ["modprobe", "mt76x2u"] in cmds
                assert resets == [("/dev/bus/usb/002/009", 0x5514)]
            now_box[0] += 120.0
            write_status("recovering", bpf=False)

        # 4. Lauf -> keine weitere Schleife, genau 1 Pushover
        cmds.clear()
        resets.clear()
        mod.run_watchdog(
            run_cmd=fake_cmd, sysfs_usb_root=sysfs, net_root=net_root,
            status_path=status_file, state_path=state_file, cfg_path=cfg_file,
            ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
        )
        assert len(pushes) == 1 and len(resets) == 0
        # 5. Lauf -> KEIN zweites Pushover
        mod.run_watchdog(
            run_cmd=fake_cmd, sysfs_usb_root=sysfs, net_root=net_root,
            status_path=status_file, state_path=state_file, cfg_path=cfg_file,
            ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
        )
        assert len(pushes) == 1

        # Wieder gesund -> State zurueckgesetzt
        write_status("scanning", bpf=True)
        mod.run_watchdog(
            run_cmd=fake_cmd, sysfs_usb_root=sysfs, net_root=net_root,
            status_path=status_file, state_path=state_file, cfg_path=cfg_file,
            ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
        )
        assert not os.path.exists(state_file)
        print("  [OK] Watchdog Fall 1 (Stick sichtbar): Versuch 1->2->3, Backoff, Stop + 1x Pushover, Reset bei gesund")

        # 7c) Recovering + Stick fehlt komplett -> 0 Hub-Resets + genau 1x Pushover
        sysfs_missing = os.path.join(td, "sysfs-missing")
        os.makedirs(sysfs_missing, exist_ok=True)
        _make_mock_usb_dev(sysfs_missing, "2-1", "05e3", "0612", 2, 2, "09")
        _make_mock_usb_dev(sysfs_missing, "2-2", "174c", "55aa", 2, 3, "00")
        pushes.clear()
        cmds.clear()
        resets.clear()
        write_status("recovering", bpf=False)
        for _ in range(2):
            mod.run_watchdog(
                run_cmd=fake_cmd, sysfs_usb_root=sysfs_missing, net_root=net_root,
                status_path=status_file, state_path=state_file, cfg_path=cfg_file,
                ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
            )
        assert len(pushes) == 1 and pushes[0][1] == "BND-Prepper: ALFA-Stick fehlt"
        assert len(resets) == 0
        assert not any("uhubctl" in " ".join(c) or "authorized" in " ".join(c) for c in cmds)
        print("  [OK] Watchdog Fall 2 (Stick fehlt): 0 Hub-Resets, genau 1x Pushover (keine Duplikate)")

        # 7d) Absichtlich gestoppter Dienst -> kein Eingriff
        cmds.clear()
        def stopped_cmd(args, timeout=15.0):
            cmds.append(args)
            if args[:2] == ["systemctl", "is-enabled"]:
                return 0, "enabled", ""
            if args[:2] == ["systemctl", "is-active"]:
                return 3, "inactive", ""
            return 0, "", ""
        mod.run_watchdog(
            run_cmd=stopped_cmd, sysfs_usb_root=sysfs, net_root=net_root,
            status_path=status_file, state_path=state_file, cfg_path=cfg_file,
            ioctl_fn=fake_ioctl, http_post_fn=fake_post, sleep_fn=lambda _: None, now_fn=lambda: now_box[0],
        )
        assert len(cmds) == 2  # nur is-enabled + is-active
        print("  [OK] Watchdog respektiert manuell gestoppten Dienst")

    print("SELFTEST: ALLE PRUEFUNGEN BESTANDEN", flush=True)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Installiert ALFA Auto-Recovery (MT7612U) auf BND-Prepper")
    parser.add_argument("--selftest", action="store_true", help="Fuehrt vollstaendige Selbsttests ohne Systemaenderung aus")
    parser.add_argument("--root", default="/", help="Ziel-Wurzelverzeichnis (Standard: /)")
    parser.add_argument("--backup-root", default=DEFAULT_BACKUP_ROOT, help="Backup-Basisverzeichnis")
    args = parser.parse_args(argv)

    if args.selftest:
        return run_selftest()

    apply_system = (os.path.abspath(args.root) == "/")
    if apply_system and os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren (sudo python3 /tmp/apply-alfa-autorecovery.py)", file=sys.stderr)
        return 1

    res = install_patch(root=args.root, backup_root=args.backup_root, apply_system=apply_system)
    sys_info = res.get("system") or {}
    print(
        "OK alfa-autorecovery: "
        f"changed={res['changed']} "
        f"modprobe=mt76_usb(disable_usb_sg=1) "
        f"udev=90-prepper-alfa-power.rules "
        f"shutdown={sys_info.get('shutdown', 'n/a')} "
        f"watchdog_timer={sys_info.get('watchdog_timer', 'n/a')} "
        f"alfa_usb={sys_info.get('alfa_usb', 'n/a')} "
        f"backup={res['backup_dir'] or 'unveraendert'}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
