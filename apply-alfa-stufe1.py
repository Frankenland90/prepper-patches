#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-alfa-stufe1.py (alfa-stufe1)

Richtet auf BND-Prepper (User fmg, /home/fmg/prepper-dashboard) Stufe 1
(System-Fundament) fuer den ALFA Network AWUS036ACM (MT7612U, 0e8d:7612,
MAC 00:c0:ca:bd:01:c6) ein — komplett ohne Eingriff in dashboard.py oder
fullcheck.sh:

  1. /etc/udev/rules.d/80-alfa-mon.rules
     - Bindet MAC 00:c0:ca:bd:01:c6 fest auf Interface-Namen alfa_mon.
     - Erzwingt ATTR{power/control}="on" gegen USB-Autosuspend.
  2. /etc/NetworkManager/conf.d/99-alfa-mon-unmanaged.conf
     - Schliesst alfa_mon / 00:c0:ca:bd:01:c6 in NetworkManager aus.
  3. /home/fmg/prepper-dashboard/alfa_scanner.py
     - Unprivilegierter Monitor-Scanner (User fmg, CAP_NET_RAW + CAP_NET_ADMIN).
     - Echter Kernel-BPF-Filter (SO_ATTACH_FILTER) auf 802.11 Management-Frames.
     - Gewichtetes Kanal-Hopping (180 ms auf 6/149, 140 ms auf 1/11, 110 ms auf
       5-GHz-Kanaelen mit 30-s-Cooldown fuer leere Kanaele).
     - Radiotap + 802.11 Management-Parser inkl. NAN (50:6F:9A) & DJI (26:37:12)
       Vorab-Zaehler, LRU-RAM-Deckel (500 BSSIDs / 200 Probes), USB-Reset-Recovery,
       SIGTERM-Flush-Hook und atomarer 5-s-Status in /run/prepper-alfa/status.json.
  4. /etc/systemd/system/prepper-alfa.service
     - Isolierter Dienst als fmg:fmg (Nice=15, MemoryMax=40M, CPUQuota=10%,
       RuntimeDirectory=prepper-alfa, NoNewPrivileges=yes, ProtectSystem=strict).

Aufruf:
  python3 -W error apply-alfa-stufe1.py --selftest
  sudo python3 apply-alfa-stufe1.py
"""
import argparse
import ctypes
import datetime
import hashlib
import importlib.util
import json
import os
import pwd
import py_compile
import shutil
import struct
import subprocess
import sys
import tempfile
import time

MARKER = "alfa-stufe1"
ALFA_MAC = "00:c0:ca:bd:01:c6"
ALFA_VID = "0e8d"
ALFA_PID = "7612"
IFACE_NAME = "alfa_mon"
FORBIDDEN_IFACES = frozenset({"eth0", "wlan0", "lo"})
FORBIDDEN_MACS = frozenset({"d8:3a:dd:fb:b5:f6", "d8:3a:dd:fb:b5:f7"})

DEFAULT_APP = "/home/fmg/prepper-dashboard"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
SERVICE_NAME = "prepper-alfa.service"
STATUS_PATH = "/run/prepper-alfa/status.json"

UDEV_PATH = "/etc/udev/rules.d/80-alfa-mon.rules"
NM_PATH = "/etc/NetworkManager/conf.d/99-alfa-mon-unmanaged.conf"
SERVICE_PATH = "/etc/systemd/system/prepper-alfa.service"
RFKILL_HELPER_PATH = "/usr/local/sbin/alfa-rfkill-unblock"

BIN_SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# =============================================================================
# 1. Konfigurationsdateien (udev, NetworkManager, systemd)
# =============================================================================
UDEV_RULE_CONTENT = f"""# Managed by apply-alfa-stufe1.py ({MARKER})
# ALFA Network AWUS036ACM (MT7612U): fester Name alfa_mon + kein USB-Autosuspend
SUBSYSTEM=="net", ACTION=="add", ATTR{{address}}=="{ALFA_MAC}", NAME="{IFACE_NAME}"
ACTION=="add", SUBSYSTEM=="usb", ATTR{{idVendor}}=="{ALFA_VID}", ATTR{{idProduct}}=="{ALFA_PID}", TEST=="power/control", ATTR{{power/control}}="on"
"""

NM_CONF_CONTENT = f"""# Managed by apply-alfa-stufe1.py ({MARKER})
[keyfile]
unmanaged-devices=interface-name:{IFACE_NAME};mac:{ALFA_MAC}
"""


# =============================================================================
# 1b. Root-Helfer: RF-kill-Freigabe NUR fuer alfa_mon + iw reg set DE
#     (root-owned unter /usr/local/sbin, damit fmg ihn nicht veraendern kann)
# =============================================================================
RFKILL_HELPER_SRC = r'''#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""alfa-rfkill-unblock (alfa-stufe1): hebt RF-kill ausschliesslich fuer alfa_mon auf.
Niemals globale Freigabe aller WLAN-Geraete - wlan0 bleibt unberuehrt."""
import glob
import os
import shutil
import subprocess
import sys

BIN_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def _default_run(args):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=5, check=False)
        return p.returncode
    except Exception:
        return -1


def _write(path, val):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(val)
        return True
    except Exception:
        return False


def unblock(iface="alfa_mon", sysroot="/sys", run=_default_run, rfkill_bin=None, iw_bin=None):
    """Gibt Liste der freigegebenen rfkill-Indizes zurueck. Wirft nie."""
    done = []
    if iface in ("wlan0", "eth0", "lo") or "/" in iface or not iface:
        return done
    rfkill_bin = rfkill_bin or shutil.which("rfkill", path=BIN_PATH) or "/usr/sbin/rfkill"
    iw_bin = iw_bin or shutil.which("iw", path=BIN_PATH) or "iw"
    base = os.path.join(sysroot, "class", "net", iface, "phy80211")
    for rdir in sorted(glob.glob(os.path.join(base, "rfkill*"))):
        idx = None
        try:
            with open(os.path.join(rdir, "index"), "r", encoding="utf-8") as fh:
                idx = fh.read().strip()
        except Exception:
            idx = None
        if idx and idx.isdigit():
            run([rfkill_bin, "unblock", idx])
            done.append(int(idx))
        if os.path.exists(os.path.join(rdir, "soft")):
            _write(os.path.join(rdir, "soft"), "0")
        if os.path.exists(os.path.join(rdir, "state")):
            _write(os.path.join(rdir, "state"), "1")
    run([iw_bin, "reg", "set", "DE"])
    return done


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "alfa_mon"
    try:
        res = unblock(name)
        print("alfa-rfkill-unblock: %s idx=%s reg=DE" % (name, res))
    except Exception as exc:
        print("alfa-rfkill-unblock: Fehler ignoriert: %s" % exc)
    sys.exit(0)
'''


def build_service_unit(app_dir: str, helper_path: str = RFKILL_HELPER_PATH) -> str:
    RFKILL_HELPER_PATH = helper_path  # noqa: N806
    return f"""# Managed by apply-alfa-stufe1.py ({MARKER})
[Unit]
Description=Prepper ALFA AWUS036ACM Passive Monitor Scanner ({MARKER})
After=network.target
Wants=network.target

[Service]
Type=simple
User=fmg
Group=fmg
WorkingDirectory={app_dir}
RuntimeDirectory=prepper-alfa
RuntimeDirectoryMode=0755
Environment=PATH={BIN_SEARCH_PATH}
Environment=PYTHONUNBUFFERED=1
ExecStartPre=+/usr/bin/python3 {RFKILL_HELPER_PATH} alfa_mon
ExecStart=/usr/bin/python3 {app_dir}/alfa_scanner.py
Restart=on-failure
RestartSec=5
TimeoutStopSec=10
Nice=15
MemoryMax=40M
CPUQuota=10%
AmbientCapabilities=CAP_NET_RAW CAP_NET_ADMIN
CapabilityBoundingSet=CAP_NET_RAW CAP_NET_ADMIN
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths={app_dir} /run/prepper-alfa
PrivateTmp=yes
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
"""


# =============================================================================
# 2. Isolierter Daemon: /home/fmg/prepper-dashboard/alfa_scanner.py
# =============================================================================
ALFA_SCANNER_SRC = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""alfa_scanner.py (alfa-stufe1)

Rein passiver 2,4- & 5,8-GHz-Monitor-Scanner fuer den ALFA Network AWUS036ACM
(MT7612U, Interface alfa_mon) unter User fmg mit CAP_NET_RAW + CAP_NET_ADMIN.

Stufe 1:
  - Monitor-Mode-Initialisierung & USB-Reset-Recovery (5 s Backoff bei ENODEV/ENETDOWN)
  - Kernel-BPF-Filter (SO_ATTACH_FILTER) fuer 802.11 Management-Frames ueber Radiotap
  - Gewichtetes Kanal-Hopping (180 ms Prio 6/149, 140 ms 1/11, 110 ms 5-GHz-Kanaele
    mit 30-s-Cooldown fuer leere Kanaele; gesperrte Kanaele werden fehlerfrei uebersprungen)
  - Radiotap + 802.11 Management-Parser inkl. NAN (50:6F:9A) & DJI (26:37:12) Vorab-Zaehler
  - LRU-RAM-Deckel (500 BSSIDs, 200 Probe-Clients) mit threading.Lock()
  - Atomarer 5-s-Live-Status unter /run/prepper-alfa/status.json
  - Sauberer SIGTERM/SIGINT-Shutdown inkl. flush_open_tracks()-Hook fuer Stufe 2
"""
import collections
import ctypes
import datetime
import errno
import json
import os
import re
import resource
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo

VERSION = "alfa-stufe1"
DEFAULT_IFACE = "alfa_mon"
DEFAULT_MAC = "00:c0:ca:bd:01:c6"
DEFAULT_STATUS_PATH = "/run/prepper-alfa/status.json"
BERLIN_TZ = ZoneInfo("Europe/Berlin")

BIN_SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
SO_ATTACH_FILTER = 26
ETH_P_ALL = 0x0003

MAX_TRACKED_BSSID = 500
MAX_PROBE_CLIENTS = 200

PRIO_180_CHANNELS = (6, 149)
PRIO_140_CHANNELS = (1, 11)
FIVE_GHZ_SECONDARY = (36, 40, 44, 48, 52, 56, 60, 64, 100, 153, 157, 161, 165)
ALL_TARGET_CHANNELS = (6, 149, 1, 11, 36, 40, 44, 48, 52, 56, 60, 64, 100, 153, 157, 161, 165)
EMPTY_5GHZ_COOLDOWN_S = 30.0

OUI_NAN = b"\x50\x6f\x9a"
OUI_DJI = b"\x26\x37\x12"

# Classic BPF opcodes (<linux/filter.h>)
BPF_LD_B_ABS = 0x30
BPF_LD_B_IND = 0x50
BPF_MISC_TAX = 0x07
BPF_ALU_AND_K = 0x54
BPF_JMP_JEQ_K = 0x15
BPF_RET_K = 0x06

# Filter: Radiotap it_len (LE u16 at [2..3]) < 256 -> X = pkt[2] ->
# 802.11 FC0 = pkt[X + 0] -> (FC0 & 0x0c) == 0x00 (Management) -> accept 4096 else 0
BPF_MGT_INSTRUCTIONS = (
    (BPF_LD_B_ABS, 0, 0, 3),      # 0: A = pkt[3] (high byte of radiotap it_len)
    (BPF_JMP_JEQ_K, 0, 6, 0),     # 1: if A == 0 goto 2 else goto 8 (drop)
    (BPF_LD_B_ABS, 0, 0, 2),      # 2: A = pkt[2] (low byte of radiotap it_len)
    (BPF_MISC_TAX, 0, 0, 0),      # 3: X = A
    (BPF_LD_B_IND, 0, 0, 0),      # 4: A = pkt[X + 0] (802.11 Frame Control byte 0)
    (BPF_ALU_AND_K, 0, 0, 0x0C),  # 5: A = A & 0x0c (802.11 Type)
    (BPF_JMP_JEQ_K, 0, 1, 0x00),  # 6: if A == 0x00 (Management) goto 7 else goto 8
    (BPF_RET_K, 0, 0, 4096),      # 7: accept up to 4096 bytes
    (BPF_RET_K, 0, 0, 0),         # 8: reject
)


class SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class SockFprog(ctypes.Structure):
    _fields_ = [
        ("len", ctypes.c_uint16),
        ("filter", ctypes.POINTER(SockFilter)),
    ]


def build_bpf_program(instructions=BPF_MGT_INSTRUCTIONS):
    """Baut (SockFprog, SockFilter-Array) mit sauberem Plattform-Alignment."""
    arr_type = SockFilter * len(instructions)
    arr = arr_type(*(SockFilter(c, jt, jf, k) for (c, jt, jf, k) in instructions))
    fprog = SockFprog(len=len(instructions), filter=arr)
    return fprog, arr


def attach_mgt_bpf(sock) -> bool:
    """Haengt den Kernel-BPF-Filter an den Raw-Socket an. True bei Erfolg."""
    try:
        fprog, _keep_alive = build_bpf_program()
        sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, bytes(fprog))
        return True
    except Exception:
        return False


def _find_bin(name: str) -> str:
    found = shutil.which(name, path=BIN_SEARCH_PATH)
    return found if found else name


def _run_cmd(args, timeout: float = 5.0):
    try:
        proc = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return -1, "", str(exc)


def _format_mac(raw: bytes) -> str:
    return ":".join(f"{b:02x}" for b in raw)


def _get_rss_mb() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return round(int(parts[1]) / 1024.0, 2)
    except Exception:
        pass
    try:
        ru = resource.getrusage(resource.RUSAGE_SELF)
        return round(ru.ru_maxrss / 1024.0, 2)
    except Exception:
        return 0.0


def parse_iw_allowed_channels(iw_output: str) -> list:
    """Extrahiert alle nicht-gesperrten Zielkanaele aus 'iw phy ... info' / 'iw list'."""
    allowed = set()
    try:
        for line in iw_output.splitlines():
            if "(disabled)" in line.lower():
                continue
            m = re.search(r"\*\s+\d+(?:\.\d+)?\s+MHz\s+\[(\d+)\]", line)
            if m:
                ch = int(m.group(1))
                if ch in ALL_TARGET_CHANNELS:
                    allowed.add(ch)
    except Exception:
        pass
    return [ch for ch in ALL_TARGET_CHANNELS if ch in allowed]


def discover_allowed_channels(iface: str) -> list:
    """Ermittelt real erlaubte Zielkanaele des Adapters per iw."""
    iw_bin = _find_bin("iw")
    phy_name = None
    try:
        phy_file = f"/sys/class/net/{iface}/phy80211/name"
        if os.path.exists(phy_file):
            with open(phy_file, "r", encoding="utf-8") as fh:
                phy_name = fh.read().strip()
    except Exception:
        phy_name = None

    if not phy_name:
        rc, out, _ = _run_cmd([iw_bin, "dev", iface, "info"])
        if rc == 0:
            m = re.search(r"wiphy\s+(\d+)", out)
            if m:
                phy_name = f"phy{m.group(1)}"

    if phy_name:
        rc, out, _ = _run_cmd([iw_bin, "phy", phy_name, "info"], timeout=6.0)
        if rc == 0:
            chans = parse_iw_allowed_channels(out)
            if chans:
                return chans

    rc, out, _ = _run_cmd([iw_bin, "list"], timeout=6.0)
    if rc == 0:
        chans = parse_iw_allowed_channels(out)
        if chans:
            return chans

    return [6, 1, 11]


def parse_radiotap(pkt: bytes):
    """Parst Radiotap-Header. Gibt (rt_len, freq_mhz, rssi_dbm) oder None zurueck."""
    try:
        if len(pkt) < 8:
            return None
        version = pkt[0]
        if version != 0:
            return None
        rt_len = struct.unpack_from("<H", pkt, 2)[0]
        if rt_len < 8 or rt_len > len(pkt):
            return None

        present_words = []
        pos = 4
        while True:
            if pos + 4 > rt_len:
                return None
            word = struct.unpack_from("<I", pkt, pos)[0]
            present_words.append(word)
            pos += 4
            if not (word & 0x80000000):
                break
            if len(present_words) > 8:
                return None

        present = present_words[0]
        freq_mhz = None
        rssi_dbm = None

        # Radiotap standard fields bits 0..5 with natural alignment
        # Bit 0: TSFT (8B, align 8)
        if present & (1 << 0):
            pos = (pos + 7) & ~7
            pos += 8
        # Bit 1: Flags (1B, align 1)
        if present & (1 << 1):
            pos += 1
        # Bit 2: Rate (1B, align 1)
        if present & (1 << 2):
            pos += 1
        # Bit 3: Channel (4B: freq u16 + flags u16, align 2)
        if present & (1 << 3):
            pos = (pos + 1) & ~1
            if pos + 4 <= rt_len:
                freq_mhz = struct.unpack_from("<H", pkt, pos)[0]
            pos += 4
        # Bit 4: FHSS (2B, align 2)
        if present & (1 << 4):
            pos = (pos + 1) & ~1
            pos += 2
        # Bit 5: Antenna signal (1B signed dBm, align 1)
        if present & (1 << 5):
            if pos + 1 <= rt_len:
                rssi_dbm = struct.unpack_from("<b", pkt, pos)[0]
            pos += 1

        return rt_len, freq_mhz, rssi_dbm
    except Exception:
        return None


def parse_mgt_frame(pkt: bytes):
    """Parst einen Radiotap + 802.11 Management-Frame. Gibt dict oder None zurueck."""
    try:
        rt = parse_radiotap(pkt)
        if rt is None:
            return None
        rt_len, freq_mhz, rssi_dbm = rt
        if len(pkt) < rt_len + 24:
            return None

        fc0 = pkt[rt_len]
        if (fc0 & 0x0C) != 0x00:
            return None

        subtype_code = fc0 & 0xF0
        subtype_map = {
            0x80: "beacon",
            0x40: "probe_req",
            0x50: "probe_resp",
            0xD0: "action_nan",
            0xC0: "deauth",
            0xA0: "disassoc",
        }
        subtype = subtype_map.get(subtype_code, "other")

        sa = _format_mac(pkt[rt_len + 10 : rt_len + 16])
        bssid = _format_mac(pkt[rt_len + 16 : rt_len + 22])

        ssid = None
        nan_hit = False
        dji_hit = False

        if subtype in ("beacon", "probe_resp", "probe_req"):
            ie_off = rt_len + (36 if subtype in ("beacon", "probe_resp") else 24)
            end = len(pkt)
            while ie_off + 2 <= end:
                tag = pkt[ie_off]
                tlen = pkt[ie_off + 1]
                ie_off += 2
                if ie_off + tlen > end:
                    break
                val = pkt[ie_off : ie_off + tlen]
                if tag == 0 and ssid is None:
                    try:
                        ssid = val.decode("utf-8", errors="replace").replace("\x00", "")
                    except Exception:
                        ssid = ""
                elif tag == 221 and tlen >= 3:
                    oui = val[:3]
                    if oui == OUI_NAN:
                        nan_hit = True
                    elif oui == OUI_DJI:
                        dji_hit = True
                ie_off += tlen
        elif subtype == "action_nan":
            body = pkt[rt_len + 24 :]
            if len(body) >= 5 and body[0] == 0x04 and body[1] == 0x09:
                oui = body[2:5]
                if oui == OUI_NAN:
                    nan_hit = True
                elif oui == OUI_DJI:
                    dji_hit = True
            elif len(body) >= 4 and body[0] == 0x7F:
                oui = body[1:4]
                if oui == OUI_NAN:
                    nan_hit = True
                elif oui == OUI_DJI:
                    dji_hit = True

        return {
            "subtype": subtype,
            "sa": sa,
            "bssid": bssid,
            "ssid": ssid,
            "freq_mhz": freq_mhz,
            "rssi_dbm": rssi_dbm,
            "nan_hit": nan_hit,
            "dji_hit": dji_hit,
        }
    except Exception:
        return None


def channel_dwell_s(ch: int) -> float:
    if ch in PRIO_180_CHANNELS:
        return 0.180
    if ch in PRIO_140_CHANNELS:
        return 0.140
    return 0.110


class ChannelHopper:
    """Gewichteter Kanal-Planer mit 30-s-Cooldown fuer leere 5-GHz-Kanaele."""

    def __init__(self, allowed_channels: list):
        self._lock = threading.Lock()
        self.allowed = [ch for ch in ALL_TARGET_CHANNELS if ch in allowed_channels]
        if not self.allowed:
            self.allowed = [6, 1, 11]
        self.blocked = set()
        self.last_frame_ts = {}
        self.last_visit_ts = {}
        self._cycle = self._build_cycle()
        self._idx = 0

    def _build_cycle(self) -> list:
        # Prioritaetskanaele 6 & 149 zweimal pro Zyklus einstreuen
        raw_order = [6, 149, 1, 11, 36, 40, 44, 48, 6, 149, 52, 56, 60, 64, 100, 153, 157, 161, 165]
        cycle = [ch for ch in raw_order if ch in self.allowed and ch not in self.blocked]
        if not cycle:
            cycle = [ch for ch in self.allowed if ch not in self.blocked]
        return cycle if cycle else [6]

    def mark_frame(self, ch: int, now: float) -> None:
        if ch is None:
            return
        with self._lock:
            self.last_frame_ts[ch] = now

    def mark_blocked(self, ch: int) -> None:
        with self._lock:
            self.blocked.add(ch)
            self._cycle = self._build_cycle()
            self._idx = 0

    def active_channels(self) -> list:
        with self._lock:
            return [ch for ch in self.allowed if ch not in self.blocked]

    def next_channel(self, now: float):
        """Liefert (channel, dwell_s). Ueberspringt leere 5-GHz-Kanaele fuer 30 s."""
        with self._lock:
            n = len(self._cycle)
            if n == 0:
                return 6, 0.180
            for _ in range(n):
                ch = self._cycle[self._idx % n]
                self._idx = (self._idx + 1) % n
                if ch in FIVE_GHZ_SECONDARY:
                    last_vis = self.last_visit_ts.get(ch)
                    if last_vis is not None:
                        last_fr = self.last_frame_ts.get(ch, 0.0)
                        is_empty = (now - last_fr) >= EMPTY_5GHZ_COOLDOWN_S
                        if is_empty and (now - last_vis) < EMPTY_5GHZ_COOLDOWN_S:
                            continue
                self.last_visit_ts[ch] = now
                return ch, channel_dwell_s(ch)
            # Fallback: falls alle im Cooldown, ersten Zyklus-Kanal nehmen
            ch = self._cycle[0]
            self.last_visit_ts[ch] = now
            return ch, channel_dwell_s(ch)


class AlfaScanner:
    """Haupt-Scanner fuer alfa_mon (Stufe 1)."""

    def __init__(
        self,
        iface: str = DEFAULT_IFACE,
        mac: str = DEFAULT_MAC,
        status_path: str = DEFAULT_STATUS_PATH,
    ):
        self.iface = iface
        self.mac = mac
        self.status_path = status_path
        self.stop_event = threading.Event()
        self.lock = threading.Lock()

        self.start_mono = time.monotonic()
        self.state = "starting"
        self.bpf_active = False
        self.current_channel = None
        self.allowed_channels = []
        self.hops_total = 0
        self.rx_mgt_total = 0
        self.usb_recoveries = 0
        self.last_error = None

        self.subtypes = {
            "beacon": 0,
            "probe_req": 0,
            "probe_resp": 0,
            "action_nan": 0,
            "deauth": 0,
            "disassoc": 0,
            "other": 0,
        }
        self.vendor_ie_hits = {
            "nan_506f9a": 0,
            "dji_263712": 0,
        }
        self.tracked_bssids = collections.OrderedDict()
        self.tracked_probes = collections.OrderedDict()
        self._rx_sec_buckets = collections.deque()  # (int_sec, count)

        self.hopper = None
        self._hopper_thread = None
        self._sock = None
        self._last_status_write = 0.0
        self.flushed_on_stop = False

    def _record_rx_rate(self, now_sec: int) -> None:
        if self._rx_sec_buckets and self._rx_sec_buckets[-1][0] == now_sec:
            sec, cnt = self._rx_sec_buckets[-1]
            self._rx_sec_buckets[-1] = (sec, cnt + 1)
        else:
            self._rx_sec_buckets.append((now_sec, 1))
        cutoff = now_sec - 60
        while self._rx_sec_buckets and self._rx_sec_buckets[0][0] < cutoff:
            self._rx_sec_buckets.popleft()

    def _calc_rx_per_min(self, now_sec: int) -> float:
        cutoff = now_sec - 60
        while self._rx_sec_buckets and self._rx_sec_buckets[0][0] < cutoff:
            self._rx_sec_buckets.popleft()
        total = sum(cnt for _, cnt in self._rx_sec_buckets)
        elapsed = max(1.0, min(60.0, time.monotonic() - self.start_mono))
        return round(total * (60.0 / elapsed), 1)

    def ingest_frame(self, frame: dict, now_mono: float = None) -> None:
        """Verarbeitet einen geparsten 802.11 Management-Frame mit LRU-Deckel."""
        if not frame:
            return
        if now_mono is None:
            now_mono = time.monotonic()
        now_sec = int(now_mono)
        ch = self.current_channel

        with self.lock:
            self.rx_mgt_total += 1
            self._record_rx_rate(now_sec)

            st = frame.get("subtype", "other")
            if st in self.subtypes:
                self.subtypes[st] += 1
            else:
                self.subtypes["other"] += 1

            if frame.get("nan_hit"):
                self.vendor_ie_hits["nan_506f9a"] += 1
            if frame.get("dji_hit"):
                self.vendor_ie_hits["dji_263712"] += 1

            if st in ("beacon", "probe_resp"):
                bssid = frame.get("bssid")
                if bssid and bssid != "ff:ff:ff:ff:ff:ff":
                    if bssid in self.tracked_bssids:
                        self.tracked_bssids.move_to_end(bssid)
                    self.tracked_bssids[bssid] = (
                        frame.get("ssid") or "",
                        frame.get("rssi_dbm"),
                        now_sec,
                    )
                    while len(self.tracked_bssids) > MAX_TRACKED_BSSID:
                        self.tracked_bssids.popitem(last=False)
            elif st == "probe_req":
                sa = frame.get("sa")
                if sa and sa != "ff:ff:ff:ff:ff:ff":
                    if sa in self.tracked_probes:
                        self.tracked_probes.move_to_end(sa)
                    self.tracked_probes[sa] = (
                        frame.get("rssi_dbm"),
                        now_sec,
                    )
                    while len(self.tracked_probes) > MAX_PROBE_CLIENTS:
                        self.tracked_probes.popitem(last=False)

        if self.hopper is not None and ch is not None:
            self.hopper.mark_frame(ch, now_mono)

    def build_status(self) -> dict:
        now_dt = datetime.datetime.now(BERLIN_TZ)
        now_sec = int(time.monotonic())
        with self.lock:
            return {
                "version": VERSION,
                "ts": now_dt.isoformat(timespec="seconds"),
                "ts_unix": int(now_dt.timestamp()),
                "iface": self.iface,
                "mac": self.mac,
                "state": self.state,
                "bpf_active": self.bpf_active,
                "current_channel": self.current_channel,
                "allowed_channels": list(self.allowed_channels),
                "hops_total": self.hops_total,
                "rx_mgt_total": self.rx_mgt_total,
                "rx_mgt_per_min": self._calc_rx_per_min(now_sec),
                "subtypes": dict(self.subtypes),
                "tracked_bssids": len(self.tracked_bssids),
                "tracked_probes": len(self.tracked_probes),
                "vendor_ie_hits": dict(self.vendor_ie_hits),
                "usb_recoveries": self.usb_recoveries,
                "rss_mb": _get_rss_mb(),
                "uptime_s": int(time.monotonic() - self.start_mono),
                "last_error": self.last_error,
            }

    def write_status(self) -> None:
        try:
            payload = self.build_status()
            parent = os.path.dirname(self.status_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{self.status_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp_path, self.status_path)
            self._last_status_write = time.monotonic()
        except Exception:
            pass

    def flush_open_tracks(self) -> None:
        """Hook fuer Stufe 2: sichert offene Drohnen-Flugspuren beim Shutdown."""
        self.flushed_on_stop = True

    def setup_monitor_mode(self) -> bool:
        """Setzt alfa_mon in den Monitor-Mode (CAP_NET_ADMIN, kein sudo)."""
        ip_bin = _find_bin("ip")
        iw_bin = _find_bin("iw")
        try:
            if not os.path.exists(f"/sys/class/net/{self.iface}"):
                with self.lock:
                    self.last_error = f"Interface {self.iface} nicht vorhanden"
                return False

            rc1, _, err1 = _run_cmd([ip_bin, "link", "set", "dev", self.iface, "down"])
            if rc1 != 0:
                with self.lock:
                    self.last_error = f"ip link down: {err1.strip()}"
                return False

            rc2, _, err2 = _run_cmd([iw_bin, "dev", self.iface, "set", "type", "monitor"])
            if rc2 != 0:
                with self.lock:
                    self.last_error = f"iw set monitor: {err2.strip()}"
                return False

            rc3, _, err3 = _run_cmd([ip_bin, "link", "set", "dev", self.iface, "up"])
            if rc3 != 0:
                with self.lock:
                    self.last_error = f"ip link up: {err3.strip()}"
                return False

            chans = discover_allowed_channels(self.iface)
            with self.lock:
                self.allowed_channels = chans
                self.last_error = None
            self.hopper = ChannelHopper(chans)
            return True
        except Exception as exc:
            with self.lock:
                self.last_error = f"setup_monitor_mode: {exc}"
            return False

    def _hopper_loop(self, session_stop: threading.Event) -> None:
        iw_bin = _find_bin("iw")
        while not self.stop_event.is_set() and not session_stop.is_set():
            try:
                if self.hopper is None:
                    session_stop.wait(0.2)
                    continue
                now = time.monotonic()
                ch, dwell = self.hopper.next_channel(now)
                rc, _, err = _run_cmd([iw_bin, "dev", self.iface, "set", "channel", str(ch)], timeout=2.0)
                if rc == 0:
                    with self.lock:
                        self.current_channel = ch
                        self.hops_total += 1
                else:
                    err_low = err.lower()
                    if "no such device" in err_low or "network is down" in err_low:
                        session_stop.wait(0.5)
                        continue
                    # Regulatorisch gesperrten Kanal dauerhaft fuer diese Sitzung ueberspringen
                    self.hopper.mark_blocked(ch)
                    with self.lock:
                        self.allowed_channels = self.hopper.active_channels()
                session_stop.wait(dwell)
            except Exception:
                session_stop.wait(0.2)

    def _open_raw_socket(self):
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        sock.settimeout(1.0)
        bpf_ok = attach_mgt_bpf(sock)
        sock.bind((self.iface, 0))
        with self.lock:
            self.bpf_active = bpf_ok
        return sock

    def _close_socket(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def run(self) -> int:
        while not self.stop_event.is_set():
            if not self.setup_monitor_mode():
                with self.lock:
                    self.state = "recovering"
                self.write_status()
                self.stop_event.wait(5.0)
                if not self.stop_event.is_set():
                    with self.lock:
                        self.usb_recoveries += 1
                continue

            session_stop = threading.Event()
            try:
                self._sock = self._open_raw_socket()
            except OSError as exc:
                with self.lock:
                    self.state = "recovering"
                    self.last_error = f"socket: {exc}"
                self._close_socket()
                self.write_status()
                self.stop_event.wait(5.0)
                if not self.stop_event.is_set():
                    with self.lock:
                        self.usb_recoveries += 1
                continue

            with self.lock:
                self.state = "scanning"
                self.last_error = None
            self.write_status()

            self._hopper_thread = threading.Thread(
                target=self._hopper_loop,
                args=(session_stop,),
                name="alfa-hopper",
                daemon=True,
            )
            self._hopper_thread.start()

            need_recovery = False
            try:
                while not self.stop_event.is_set():
                    try:
                        pkt = self._sock.recv(4096)
                        if pkt:
                            frame = parse_mgt_frame(pkt)
                            if frame:
                                self.ingest_frame(frame)
                    except socket.timeout:
                        pass
                    except OSError as exc:
                        if exc.errno in (errno.ENODEV, errno.ENETDOWN, errno.ENXIO, errno.EIO):
                            with self.lock:
                                self.state = "recovering"
                                self.last_error = f"USB/Link-Reset ({exc.errno}): {exc}"
                            need_recovery = True
                            break
                        if self.stop_event.is_set():
                            break
                        with self.lock:
                            self.last_error = f"recv: {exc}"
                        need_recovery = True
                        break

                    if time.monotonic() - self._last_status_write >= 5.0:
                        self.write_status()
            finally:
                session_stop.set()
                self._close_socket()
                if self._hopper_thread is not None:
                    self._hopper_thread.join(timeout=2.0)
                    self._hopper_thread = None

            if need_recovery and not self.stop_event.is_set():
                self.write_status()
                self.stop_event.wait(5.0)
                if not self.stop_event.is_set():
                    with self.lock:
                        self.usb_recoveries += 1

        # Sauberer Shutdown (relStop)
        self.flush_open_tracks()
        with self.lock:
            self.state = "stopped"
        self.write_status()
        return 0


def main() -> int:
    scanner = AlfaScanner()

    def _handle_sig(_signum, _frame):
        scanner.stop_event.set()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    return scanner.run()


if __name__ == "__main__":
    sys.exit(main())
'''


# =============================================================================
# 3. Hilfsfunktionen fuer Apply, Backup, Rollback & Healthcheck
# =============================================================================
def _find_bin(name: str) -> str:
    found = shutil.which(name, path=BIN_SEARCH_PATH)
    return found if found else name


def _run(args, timeout: float = 15.0):
    proc = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _write_atomic(path: str, content: str, mode: int = 0o644, uid: int = -1, gid: int = -1) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.chmod(tmp, mode)
    if uid >= 0 or gid >= 0:
        os.chown(tmp, uid, gid)
    os.replace(tmp, path)


def _get_fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except KeyError:
        return -1, -1


def backup_files(targets: list, backup_root: str) -> dict:
    """Sichert bestehende Zieldateien und erzeugt ein Rollback-Manifest."""
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(backup_root, f"{MARKER}-{ts}")
    os.makedirs(bdir, exist_ok=True)
    manifest = {"backup_dir": bdir, "files": []}
    for path in targets:
        if os.path.exists(path):
            rel_name = path.lstrip("/").replace("/", "__")
            bpath = os.path.join(bdir, rel_name)
            shutil.copy2(path, bpath)
            manifest["files"].append({"path": path, "existed": True, "backup": bpath})
        else:
            manifest["files"].append({"path": path, "existed": False, "backup": None})
    with open(os.path.join(bdir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    uid, gid = _get_fmg_ids()
    if uid >= 0 and os.geteuid() == 0:
        try:
            os.chown(backup_root, uid, gid)
            for root, dirs, files in os.walk(bdir):
                os.chown(root, uid, gid)
                for fn in files:
                    os.chown(os.path.join(root, fn), uid, gid)
        except Exception:
            pass
    return manifest


def rollback_from_manifest(manifest: dict) -> None:
    """Stellt den Zustand vor dem Patch sauber wieder her."""
    for entry in manifest.get("files", []):
        path = entry["path"]
        try:
            if entry["existed"] and entry["backup"] and os.path.exists(entry["backup"]):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                shutil.copy2(entry["backup"], path)
            elif not entry["existed"] and os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def _find_iface_by_mac(target_mac: str) -> str:
    """Sucht im laufenden sysfs nach der ALFA-MAC (schuetzt eth0/wlan0/lo)."""
    net_dir = "/sys/class/net"
    if not os.path.isdir(net_dir):
        return ""
    target = target_mac.lower()
    for name in sorted(os.listdir(net_dir)):
        addr_file = os.path.join(net_dir, name, "address")
        try:
            with open(addr_file, "r", encoding="utf-8") as fh:
                mac = fh.read().strip().lower()
            if mac == target:
                if name in FORBIDDEN_IFACES or mac in FORBIDDEN_MACS:
                    raise RuntimeError(f"Sicherheitsabbruch: geschuetztes Interface {name} ({mac})")
                return name
        except OSError:
            continue
    return ""


def _disable_usb_autosuspend(vid: str, pid: str) -> bool:
    """Setzt power/control=on fuer das laufende USB-Geraet 0e8d:7612."""
    usb_root = "/sys/bus/usb/devices"
    if not os.path.isdir(usb_root):
        return False
    changed = False
    for dev in os.listdir(usb_root):
        dpath = os.path.join(usb_root, dev)
        vfile = os.path.join(dpath, "idVendor")
        pfile = os.path.join(dpath, "idProduct")
        cfile = os.path.join(dpath, "power", "control")
        if not (os.path.isfile(vfile) and os.path.isfile(pfile) and os.path.isfile(cfile)):
            continue
        try:
            with open(vfile, "r", encoding="utf-8") as fh:
                v = fh.read().strip().lower()
            with open(pfile, "r", encoding="utf-8") as fh:
                p = fh.read().strip().lower()
            if v == vid.lower() and p == pid.lower():
                with open(cfile, "w", encoding="utf-8") as fh:
                    fh.write("on\n")
                changed = True
        except Exception:
            continue
    return changed


def write_all_files(app_dir: str, udev_path: str, nm_path: str, service_path: str, helper_path: str = RFKILL_HELPER_PATH) -> list:
    """Schreibt alle 4 Dateien atomar und gibt die geaenderten Dateinamen zurueck."""
    scanner_path = os.path.join(app_dir, "alfa_scanner.py")
    uid, gid = _get_fmg_ids()
    use_fmg = (uid >= 0 and os.geteuid() == 0)

    _write_atomic(udev_path, UDEV_RULE_CONTENT, mode=0o644)
    _write_atomic(nm_path, NM_CONF_CONTENT, mode=0o644)
    _write_atomic(
        scanner_path,
        ALFA_SCANNER_SRC,
        mode=0o644,
        uid=uid if use_fmg else -1,
        gid=gid if use_fmg else -1,
    )
    _write_atomic(helper_path, RFKILL_HELPER_SRC, mode=0o755)
    _write_atomic(service_path, build_service_unit(app_dir, helper_path), mode=0o644)
    py_compile.compile(scanner_path, doraise=True)
    py_compile.compile(helper_path, cfile=os.path.join(os.path.dirname(scanner_path), ".alfa-helper-check.pyc"), doraise=True)
    try:
        os.remove(os.path.join(os.path.dirname(scanner_path), ".alfa-helper-check.pyc"))
    except OSError:
        pass
    return [udev_path, nm_path, scanner_path, service_path, helper_path]


def apply_live(app_dir: str) -> int:
    if os.geteuid() != 0:
        print("FEHLER: Bitte mit sudo ausfuehren (sudo python3 apply-alfa-stufe1.py).", file=sys.stderr)
        return 1
    if not os.path.isdir(app_dir):
        print(f"FEHLER: App-Verzeichnis fehlt: {app_dir}", file=sys.stderr)
        return 1

    ip_bin = _find_bin("ip")
    iw_bin = _find_bin("iw")
    systemctl_bin = _find_bin("systemctl")
    udevadm_bin = _find_bin("udevadm")
    journalctl_bin = _find_bin("journalctl")

    for req_name, req_bin in (("ip", ip_bin), ("iw", iw_bin), ("systemctl", systemctl_bin)):
        if not shutil.which(req_name, path=BIN_SEARCH_PATH):
            print(f"FEHLER: Benoetigtes Werkzeug fehlt: {req_name}", file=sys.stderr)
            return 1

    scanner_path = os.path.join(app_dir, "alfa_scanner.py")
    targets = [UDEV_PATH, NM_PATH, scanner_path, SERVICE_PATH, RFKILL_HELPER_PATH]
    manifest = backup_files(targets, BACKUP_DIR)

    def _do_rollback(reason: str) -> int:
        print(f"FEHLER {MARKER}: {reason} -> starte Rollback", file=sys.stderr)
        try:
            _run([systemctl_bin, "stop", SERVICE_NAME])
            _run([systemctl_bin, "disable", SERVICE_NAME])
        except Exception:
            pass
        rollback_from_manifest(manifest)
        try:
            _run([systemctl_bin, "daemon-reload"])
            if shutil.which("udevadm", path=BIN_SEARCH_PATH):
                _run([udevadm_bin, "control", "--reload-rules"])
        except Exception:
            pass
        return 1

    try:
        # 1. Dateien schreiben & py_compile pruefen
        write_all_files(app_dir, UDEV_PATH, NM_PATH, SERVICE_PATH)

        # 2. udev neu laden (gezielt fuer 0e8d:7612 & ALFA-MAC, ohne SDR/USV zu stoeren)
        if shutil.which("udevadm", path=BIN_SEARCH_PATH):
            _run([udevadm_bin, "control", "--reload-rules"])
            _run([
                udevadm_bin, "trigger",
                "--subsystem-match=usb",
                f"--attr-match=idVendor={ALFA_VID}",
                f"--attr-match=idProduct={ALFA_PID}",
            ])
        _disable_usb_autosuspend(ALFA_VID, ALFA_PID)

        # 3. NetworkManager sanft neu laden falls aktiv
        rc_nm, _, _ = _run([systemctl_bin, "is-active", "NetworkManager"])
        if rc_nm == 0:
            nmcli_bin = shutil.which("nmcli", path=BIN_SEARCH_PATH)
            if nmcli_bin:
                _run([nmcli_bin, "general", "reload"])
            else:
                _run([systemctl_bin, "reload", "NetworkManager"])

        # 4. Laufendes Interface anhand exakter MAC ggf. auf alfa_mon umbenennen
        cur_iface = _find_iface_by_mac(ALFA_MAC)
        if not cur_iface:
            return _do_rollback(f"ALFA-Adapter mit MAC {ALFA_MAC} nicht in /sys/class/net gefunden")
        if cur_iface != IFACE_NAME:
            _run([systemctl_bin, "stop", SERVICE_NAME])
            rc_d, _, err_d = _run([ip_bin, "link", "set", "dev", cur_iface, "down"])
            if rc_d != 0:
                return _do_rollback(f"ip link down {cur_iface}: {err_d.strip()}")
            rc_r, _, err_r = _run([ip_bin, "link", "set", "dev", cur_iface, "name", IFACE_NAME])
            if rc_r != 0:
                return _do_rollback(f"ip link rename {cur_iface}->{IFACE_NAME}: {err_r.strip()}")

        # 4b. RF-kill-Freigabe NUR fuer alfa_mon + iw reg set DE
        _run([sys.executable, RFKILL_HELPER_PATH, IFACE_NAME])

        # 5. Systemd-Dienst aktivieren & neu starten
        since_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rc_dr, _, err_dr = _run([systemctl_bin, "daemon-reload"])
        if rc_dr != 0:
            return _do_rollback(f"daemon-reload: {err_dr.strip()}")
        rc_en, _, err_en = _run([systemctl_bin, "enable", SERVICE_NAME])
        if rc_en != 0:
            return _do_rollback(f"systemctl enable: {err_en.strip()}")
        rc_rs, _, err_rs = _run([systemctl_bin, "restart", SERVICE_NAME])
        if rc_rs != 0:
            return _do_rollback(f"systemctl restart: {err_rs.strip()}")

        # 6. Healthcheck (bis 20 s)
        deadline = time.monotonic() + 20.0
        last_reason = "Timeout beim Warten auf status.json"
        status_data = None
        while time.monotonic() < deadline:
            time.sleep(1.0)
            rc_act, out_act, _ = _run([systemctl_bin, "is-active", SERVICE_NAME])
            if rc_act != 0 or out_act.strip() != "active":
                last_reason = f"Service-Status={out_act.strip() or rc_act}"
                continue
            if not os.path.exists(f"/sys/class/net/{IFACE_NAME}"):
                last_reason = f"Interface {IFACE_NAME} fehlt"
                continue
            rc_iw, out_iw, _ = _run([iw_bin, "dev", IFACE_NAME, "info"])
            if rc_iw != 0 or "type monitor" not in out_iw:
                last_reason = f"{IFACE_NAME} nicht im Monitor-Mode"
                continue
            if not os.path.isfile(STATUS_PATH):
                last_reason = f"{STATUS_PATH} fehlt noch"
                continue
            try:
                with open(STATUS_PATH, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception as exc:
                last_reason = f"status.json unlesbar: {exc}"
                continue
            age = abs(time.time() - float(data.get("ts_unix", 0)))
            if age > 15:
                last_reason = f"status.json veraltet ({age:.1f}s)"
                continue
            if data.get("state") != "scanning":
                last_reason = f"state={data.get('state')} err={data.get('last_error')}"
                continue
            if int(data.get("hops_total", 0)) <= 0:
                last_reason = "hops_total noch 0"
                continue
            if float(data.get("rss_mb", 0.0)) >= 40.0:
                last_reason = f"rss_mb={data.get('rss_mb')} >= 40"
                continue
            status_data = data
            break

        if status_data is None:
            return _do_rollback(f"Healthcheck fehlgeschlagen: {last_reason}")

        # Journal auf Tracebacks pruefen
        tb_count = 0
        if shutil.which("journalctl", path=BIN_SEARCH_PATH):
            rc_j, out_j, _ = _run([journalctl_bin, "-u", SERVICE_NAME, "--since", since_ts, "--no-pager"])
            if rc_j == 0:
                tb_count = out_j.count("Traceback")
                if tb_count > 0:
                    return _do_rollback(f"journalctl meldet {tb_count} Traceback(s)")

        chans = status_data.get("allowed_channels", [])
        print(
            f"OK {MARKER}: iface={IFACE_NAME}(monitor), service=active, "
            f"bpf={status_data.get('bpf_active')}, hops={status_data.get('hops_total')}, "
            f"rx_mgt={status_data.get('rx_mgt_total')}, bssids={status_data.get('tracked_bssids')}, "
            f"rss={status_data.get('rss_mb')}MB, ch={len(chans)} {chans}, tracebacks={tb_count}"
        )
        return 0
    except Exception as exc:
        return _do_rollback(f"Unerwarteter Fehler: {exc}")


# =============================================================================
# 4. Umfassender --selftest (ohne Root, ohne echten Adapter)
# =============================================================================
def _run_cbpf_vm(instructions, pkt: bytes) -> int:
    """Exakter Classic-BPF-VM-Simulator fuer die im Kernel genutzten Opcodes."""
    a = 0
    x = 0
    pc = 0
    n = len(instructions)
    while 0 <= pc < n:
        code, jt, jf, k = instructions[pc]
        if code == 0x30:  # BPF_LD | BPF_B | BPF_ABS
            if k >= len(pkt):
                return 0
            a = pkt[k]
            pc += 1
        elif code == 0x50:  # BPF_LD | BPF_B | BPF_IND
            idx = x + k
            if idx >= len(pkt):
                return 0
            a = pkt[idx]
            pc += 1
        elif code == 0x07:  # BPF_MISC | BPF_TAX
            x = a
            pc += 1
        elif code == 0x54:  # BPF_ALU | BPF_AND | BPF_K
            a = (a & k) & 0xFFFFFFFF
            pc += 1
        elif code == 0x15:  # BPF_JMP | BPF_JEQ | BPF_K
            pc += 1 + (jt if a == k else jf)
        elif code == 0x06:  # BPF_RET | BPF_K
            return k
        else:
            raise AssertionError(f"Unbekannter BPF-Opcode: 0x{code:02x}")
    return 0


def _make_radiotap(freq_mhz: int = 2437, rssi_dbm: int = -58, extra_pad: int = 0) -> bytes:
    """Baut einen gueltigen Radiotap-Header mit Flags(1), Rate(2), Channel(3), AntSignal(5)."""
    present = (1 << 1) | (1 << 2) | (1 << 3) | (1 << 5)
    body = struct.pack("<BBHHb", 0x00, 0x02, freq_mhz, 0x00A0, rssi_dbm) + (b"\x00" * extra_pad)
    rt_len = 8 + len(body)
    return struct.pack("<BBHI", 0, 0, rt_len, present) + body


def _make_mgt_frame(fc0: int, sa: bytes, bssid: bytes, body: bytes = b"", freq_mhz: int = 2437, rssi_dbm: int = -58, extra_pad: int = 0) -> bytes:
    rt = _make_radiotap(freq_mhz=freq_mhz, rssi_dbm=rssi_dbm, extra_pad=extra_pad)
    da = b"\xff\xff\xff\xff\xff\xff"
    hdr = struct.pack("<BBH", fc0, 0x00, 0x0000) + da + sa + bssid + struct.pack("<H", 0x0010)
    return rt + hdr + body


def run_selftest() -> int:
    checks = 0

    def _ok(cond: bool, msg: str) -> None:
        nonlocal checks
        if not cond:
            raise AssertionError(f"Selftest fehlgeschlagen: {msg}")
        checks += 1

    with tempfile.TemporaryDirectory(prefix="alfa-stufe1-test-") as tmpdir:
        app_dir = os.path.join(tmpdir, "prepper-dashboard")
        etc_udev = os.path.join(tmpdir, "etc", "udev", "rules.d", "80-alfa-mon.rules")
        etc_nm = os.path.join(tmpdir, "etc", "NetworkManager", "conf.d", "99-alfa-mon-unmanaged.conf")
        etc_svc = os.path.join(tmpdir, "etc", "systemd", "system", "prepper-alfa.service")
        backup_root = os.path.join(tmpdir, "backups")
        os.makedirs(app_dir, exist_ok=True)

        # Vorher bestehende udev-Datei simulieren (fuer Rollback-Test)
        os.makedirs(os.path.dirname(etc_udev), exist_ok=True)
        with open(etc_udev, "w", encoding="utf-8") as fh:
            fh.write("# old udev rule\n")

        manifest = backup_files([etc_udev, etc_nm, os.path.join(app_dir, "alfa_scanner.py"), etc_svc, os.path.join(tmpdir, "usr", "local", "sbin", "alfa-rfkill-unblock")], backup_root)
        helper_file = os.path.join(tmpdir, "usr", "local", "sbin", "alfa-rfkill-unblock")
        written = write_all_files(app_dir, etc_udev, etc_nm, etc_svc, helper_file)
        _ok(len(written) == 5, "5 Dateien geschrieben")

        # 1. Konfig-Inhalte & Idempotenz pruefen
        def _rtxt(p: str) -> str:
            with open(p, "r", encoding="utf-8") as _f:
                return _f.read()

        def _rbytes(p: str) -> bytes:
            with open(p, "rb") as _f:
                return _f.read()

        udev_txt = _rtxt(etc_udev)
        nm_txt = _rtxt(etc_nm)
        svc_txt = _rtxt(etc_svc)
        _ok(f'ATTR{{address}}=="{ALFA_MAC}", NAME="{IFACE_NAME}"' in udev_txt, "udev MAC->alfa_mon")
        _ok('ATTR{power/control}="on"' in udev_txt and f'ATTR{{idVendor}}=="{ALFA_VID}"' in udev_txt, "udev USB power/control=on")
        _ok(f"unmanaged-devices=interface-name:{IFACE_NAME};mac:{ALFA_MAC}" in nm_txt, "NM unmanaged-devices")
        _ok("User=fmg" in svc_txt and "Group=fmg" in svc_txt, "systemd User/Group fmg")
        _ok("AmbientCapabilities=CAP_NET_RAW CAP_NET_ADMIN" in svc_txt, "systemd AmbientCapabilities")
        _ok("MemoryMax=40M" in svc_txt and "CPUQuota=10%" in svc_txt and "Nice=15" in svc_txt, "systemd Ressourcen-Limits")
        _ok("RuntimeDirectory=prepper-alfa" in svc_txt and "ProtectSystem=strict" in svc_txt, "systemd Hardening")
        _ok(f"ReadWritePaths={app_dir} /run/prepper-alfa" in svc_txt, "systemd ReadWritePaths")
        _ok(f"ExecStartPre=+/usr/bin/python3 {helper_file} alfa_mon" in svc_txt, "systemd ExecStartPre=+ RF-kill-Helfer")
        _ok(svc_txt.index("ExecStartPre=+") < svc_txt.index("ExecStart=/usr/bin/python3"), "ExecStartPre vor ExecStart")
        for bad_dir in ("PrivateDevices=", "DevicePolicy=", "DeviceAllow=", "rfkill unblock wifi", "rfkill unblock all"):
            _ok(bad_dir not in svc_txt, f"Unit ohne {bad_dir} (kein /dev/rfkill-Block)")
        _ok("unblock wifi" not in RFKILL_HELPER_SRC and "unblock all" not in RFKILL_HELPER_SRC, "Helfer ohne globales Unblock")
        _ok(oct(os.stat(helper_file).st_mode & 0o777) == "0o755", "Helfer 0755")

        # RF-kill-Freigabe nur fuer alfa_mon (Fake-sysfs mit alfa_mon + wlan0)
        hspec = importlib.util.spec_from_loader("alfa_rfkill_test", loader=None)
        hmod = importlib.util.module_from_spec(hspec)
        exec(compile(RFKILL_HELPER_SRC, helper_file, "exec"), hmod.__dict__)
        fsys = os.path.join(tmpdir, "fakesys")
        for ifn, idx in (("alfa_mon", "3"), ("wlan0", "0")):
            rd = os.path.join(fsys, "class", "net", ifn, "phy80211", f"rfkill{idx}")
            os.makedirs(rd, exist_ok=True)
            for fn, val in (("index", idx), ("soft", "1"), ("state", "0")):
                with open(os.path.join(rd, fn), "w", encoding="utf-8") as fh:
                    fh.write(val)
        calls = []
        res_idx = hmod.unblock("alfa_mon", sysroot=fsys, run=lambda a: calls.append(list(a)) or 0, rfkill_bin="RFK", iw_bin="IW")
        _ok(res_idx == [3], f"rfkill-Index nur alfa_mon: {res_idx}")
        _ok(["RFK", "unblock", "3"] in calls and ["IW", "reg", "set", "DE"] in calls, "rfkill unblock 3 + iw reg set DE")
        _ok(not any(c[0] == "RFK" and c[-1] in ("0", "wifi", "all", "wlan") for c in calls), "wlan0-Index 0 / global nie angefasst")
        a_rd = os.path.join(fsys, "class", "net", "alfa_mon", "phy80211", "rfkill3")
        w_rd = os.path.join(fsys, "class", "net", "wlan0", "phy80211", "rfkill0")
        _ok(_rtxt(os.path.join(a_rd, "soft")) == "0" and _rtxt(os.path.join(a_rd, "state")) == "1", "alfa_mon soft=0/state=1")
        _ok(_rtxt(os.path.join(w_rd, "soft")) == "1" and _rtxt(os.path.join(w_rd, "state")) == "0", "wlan0 sysfs unveraendert")
        calls.clear()
        _ok(hmod.unblock("wlan0", sysroot=fsys, run=lambda a: calls.append(list(a)) or 0) == [] and calls == [], "Helfer verweigert wlan0")
        _ok(hmod.unblock("ghost", sysroot=fsys, run=lambda a: 0, rfkill_bin="R", iw_bin="I") == [], "Fehlendes Interface fehlerfrei")

        # Idempotenz: zweiter Schreiblauf erzeugt identische Hashes
        h1 = [hashlib.sha256(_rbytes(p)).hexdigest() for p in written]
        write_all_files(app_dir, etc_udev, etc_nm, etc_svc, helper_file)
        h2 = [hashlib.sha256(_rbytes(p)).hexdigest() for p in written]
        _ok(h1 == h2, "Idempotenz aller 4 generierten Dateien")

        # Modul dynamisch laden
        scanner_path = os.path.join(app_dir, "alfa_scanner.py")
        spec = importlib.util.spec_from_file_location("alfa_scanner_test", scanner_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 2. Classic-BPF-VM-Pruefung + ctypes Alignment
        fprog, arr = mod.build_bpf_program()
        _ok(fprog.len == len(mod.BPF_MGT_INSTRUCTIONS) and len(arr) == 9, "BPF fprog len=9")
        _ok(ctypes.sizeof(mod.SockFilter) == 8, "SockFilter == 8 Bytes")
        _ok(ctypes.sizeof(mod.SockFprog) in (8, 16), "SockFprog Plattform-Alignment")

        sa1 = bytes.fromhex("aabbccddeeff")
        bssid1 = bytes.fromhex("112233445566")
        for fc0, name, pad in (
            (0x80, "Beacon", 0),
            (0x40, "Probe-Req", 6),
            (0x50, "Probe-Resp", 12),
            (0xD0, "Action/NAN", 18),
            (0xC0, "Deauth", 0),
            (0xA0, "Disassoc", 4),
        ):
            pkt = _make_mgt_frame(fc0, sa1, bssid1, b"\x00" * 16, extra_pad=pad)
            res = _run_cbpf_vm(mod.BPF_MGT_INSTRUCTIONS, pkt)
            _ok(res == 4096, f"BPF akzeptiert {name} (0x{fc0:02x}, pad={pad})")

        for fc0, name in ((0xB4, "Control-RTS"), (0xD4, "Control-ACK"), (0x08, "Data"), (0x88, "QoS-Data")):
            pkt = _make_mgt_frame(fc0, sa1, bssid1, b"\x00" * 16)
            res = _run_cbpf_vm(mod.BPF_MGT_INSTRUCTIONS, pkt)
            _ok(res == 0, f"BPF verwirft {name} (0x{fc0:02x})")

        for bad in (b"", b"\x00", b"\x00\x00\x10", b"\x00\x00\x00\x01" + b"\x80" * 40, b"\x00\x00\x20\x00\x80"):
            _ok(_run_cbpf_vm(mod.BPF_MGT_INSTRUCTIONS, bad) == 0, f"BPF verwirft kaputtes Paket len={len(bad)}")

        # 3. Radiotap & 802.11 Parser (SSID, RSSI, NAN 50:6F:9A, DJI 26:37:12)
        ssid_ie = b"\x00\x08BND-Test"
        dji_ie = b"\xdd\x06\x26\x37\x12\x01\x02\x03"
        nan_ie = b"\xdd\x06\x50\x6f\x9a\x0d\x00\x01"
        beacon_body = (b"\x00" * 12) + ssid_ie + dji_ie + nan_ie
        beacon_pkt = _make_mgt_frame(0x80, sa1, bssid1, beacon_body, freq_mhz=2437, rssi_dbm=-61)
        parsed = mod.parse_mgt_frame(beacon_pkt)
        _ok(parsed is not None and parsed["subtype"] == "beacon", "Beacon geparst")
        _ok(parsed["ssid"] == "BND-Test" and parsed["rssi_dbm"] == -61 and parsed["freq_mhz"] == 2437, "SSID/RSSI/Freq exakt")
        _ok(parsed["dji_hit"] is True and parsed["nan_hit"] is True, "DJI & NAN Vendor-IE erkannt")

        nan_action_pkt = _make_mgt_frame(0xD0, sa1, bssid1, b"\x04\x09\x50\x6f\x9a\x0d\x01", freq_mhz=5745, rssi_dbm=-72)
        p_nan = mod.parse_mgt_frame(nan_action_pkt)
        _ok(p_nan is not None and p_nan["subtype"] == "action_nan" and p_nan["nan_hit"] is True, "NAN Public Action erkannt")

        # Kaputte Pakete duerfen Parser nie abstuerzen lassen
        for bad in (b"", b"\x00" * 5, b"\x01\x00\x08\x00\x00\x00\x00\x00", b"\x00\x00\xff\x00\x00\x00\x00\x00"):
            _ok(mod.parse_mgt_frame(bad) is None, "Parser ignoriert defektes Paket")

        # 4. LRU-RAM-Deckel (>500 BSSIDs -> 500; >200 Probes -> 200)
        status_file = os.path.join(tmpdir, "run", "status.json")
        scanner = mod.AlfaScanner(iface=IFACE_NAME, mac=ALFA_MAC, status_path=status_file)
        for i in range(650):
            mac_str = f"02:00:00:00:{(i >> 8) & 0xff:02x}:{i & 0xff:02x}"
            scanner.ingest_frame({"subtype": "beacon", "bssid": mac_str, "ssid": f"AP{i}", "rssi_dbm": -70}, now_mono=100.0 + i * 0.01)
        _ok(len(scanner.tracked_bssids) == 500, "LRU-Deckel BSSID exakt 500")
        _ok("02:00:00:00:00:00" not in scanner.tracked_bssids and "02:00:00:00:02:89" in scanner.tracked_bssids, "LRU verdraengt aelteste BSSID")

        for i in range(320):
            mac_str = f"06:00:00:00:{(i >> 8) & 0xff:02x}:{i & 0xff:02x}"
            scanner.ingest_frame({"subtype": "probe_req", "sa": mac_str, "rssi_dbm": -65}, now_mono=200.0 + i * 0.01)
        _ok(len(scanner.tracked_probes) == 200, "LRU-Deckel Probes exakt 200")
        _ok("06:00:00:00:00:00" not in scanner.tracked_probes and "06:00:00:00:01:3f" in scanner.tracked_probes, "LRU verdraengt aeltesten Probe-Client")

        # 5. Gewichtetes Kanal-Hopping, Cooldown & gesperrte Kanaele
        sample_iw = """
            * 2412.0 MHz [1] (20.0 dBm)
            * 2437.0 MHz [6] (20.0 dBm)
            * 2462.0 MHz [11] (20.0 dBm)
            * 5180.0 MHz [36] (20.0 dBm)
            * 5200.0 MHz [40] (20.0 dBm)
            * 5220.0 MHz [44] (disabled)
            * 5745.0 MHz [149] (14.0 dBm)
            * 5765.0 MHz [153] (disabled)
        """
        allowed = mod.parse_iw_allowed_channels(sample_iw)
        _ok(allowed == [6, 149, 1, 11, 36, 40], f"iw-Parser filtert disabled Kanaele: {allowed}")

        hopper = mod.ChannelHopper(allowed)
        _ok(mod.channel_dwell_s(6) == 0.180 and mod.channel_dwell_s(149) == 0.180, "180 ms Prio auf 6 & 149")
        _ok(mod.channel_dwell_s(1) == 0.140 and mod.channel_dwell_s(11) == 0.140, "140 ms auf 1 & 11")
        _ok(mod.channel_dwell_s(36) == 0.110 and mod.channel_dwell_s(40) == 0.110, "110 ms auf 5 GHz")

        # Erste Runde bei t=100: alle Kanaele besuchen; Kanal 40 sieht einen Frame, Kanal 36 bleibt leer
        seen_r1 = [hopper.next_channel(100.0)[0] for _ in range(8)]
        _ok(36 in seen_r1 and 40 in seen_r1 and 6 in seen_r1 and 149 in seen_r1, "Runde 1 besucht alle erlaubten Kanaele")
        hopper.mark_frame(40, 100.5)

        # Zweite Runde bei t=105 (< 30 s): leerer Kanal 36 muss uebersprungen werden, aktiver Kanal 40 & Prio 149 nicht
        seen_r2 = [hopper.next_channel(105.0)[0] for _ in range(8)]
        _ok(36 not in seen_r2, "Leerer 5-GHz-Kanal 36 im 30-s-Cooldown uebersprungen")
        _ok(40 in seen_r2 and 149 in seen_r2, "Aktiver Kanal 40 & Prio 149 weiter aktiv")

        # Nach 31 s (t=131): leerer Kanal 36 wird wieder geprueft
        seen_r3 = [hopper.next_channel(131.0)[0] for _ in range(8)]
        _ok(36 in seen_r3, "Leerer 5-GHz-Kanal 36 nach 30 s wieder geprueft")

        # Laufzeit-gesperrter Kanal wird sauber ausgeschlossen
        hopper.mark_blocked(40)
        _ok(40 not in hopper.active_channels(), "Gesperrter Kanal 40 ausgeschlossen")

        # 6. Atomarer Status-Write & Shutdown-Flush-Hook
        scanner.flush_open_tracks()
        scanner.state = "stopped"
        scanner.write_status()
        st_data = json.loads(_rtxt(status_file))
        _ok(st_data["version"] == MARKER and st_data["state"] == "stopped", "status.json gueltig")
        _ok(st_data["tracked_bssids"] == 500 and st_data["tracked_probes"] == 200, "status.json Zaehler exakt")
        _ok(scanner.flushed_on_stop is True, "flush_open_tracks() Hook ausgeloest")

        # 7. Rollback-Test
        rollback_from_manifest(manifest)
        _ok(_rtxt(etc_udev) == "# old udev rule\n", "Rollback stellt bestehende Datei wieder her")
        _ok(not os.path.exists(etc_nm) and not os.path.exists(etc_svc) and not os.path.exists(scanner_path) and not os.path.exists(helper_file), "Rollback entfernt neue Dateien")

    print(f"SELFTEST OK ({MARKER}): {checks}/{checks} Pruefungen bestanden")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Apply-Skript {MARKER}")
    parser.add_argument("--selftest", action="store_true", help="Fuehrt isolierten Selbsttest ohne Root aus")
    parser.add_argument("--app-dir", default=DEFAULT_APP, help=f"Zielverzeichnis (Default: {DEFAULT_APP})")
    args = parser.parse_args()
    if args.selftest:
        return run_selftest()
    return apply_live(args.app_dir)


if __name__ == "__main__":
    sys.exit(main())
