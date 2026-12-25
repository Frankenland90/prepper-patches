#!/usr/bin/env python3
# inventur-system-treiber-v1 - System-, Treiber- und Paket-Inventur fuer BND-Prepper
# STRIKT NUR LESEND: nichts wird installiert, geaendert, gesendet oder neu gestartet.
# Kein apt update, kein Oeffnen der SDR-Sticks, keine Dateien werden geschrieben.
# Keine Seriennummern, MAC-Adressen, API-Keys oder Passwoerter in der Ausgabe.
import os
import re
import sys
import json
import time
import shutil
import sqlite3
import subprocess
import urllib.request
from datetime import datetime

sys.dont_write_bytecode = True

T0 = time.monotonic()
APP = "/home/fmg/prepper-dashboard"
DB = APP + "/lagezentrum.db"
PORT = 5000

MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b")
SECRET_RE = re.compile(
    r"(?i)\b(token|api[_-]?key|apikey|passw(?:or)?d|passwd|secret|authorization|bearer|user[_-]?key|app[_-]?key)"
    r"(\s*[=:]\s*|\s+)([^\s,;&]+)"
)
SERIAL_RE = re.compile(r"(?i)\b(serial(?:number)?|seriennummer|iSerial)\b(\s*[=:]\s*|\s+)([^\s,;&]+)")
LONGHEX_RE = re.compile(r"\b[0-9A-Fa-f]{24,}\b")


def clean(s, limit=140):
    try:
        s = str(s).replace("\r", " ").replace("\t", " ")
        s = MAC_RE.sub("MAC-ausgeblendet", s)
        s = SECRET_RE.sub(lambda m: m.group(1) + m.group(2) + "***", s)
        s = SERIAL_RE.sub(lambda m: m.group(1) + m.group(2) + "***", s)
        s = LONGHEX_RE.sub("HEX-ausgeblendet", s)
        lead = len(s) - len(s.lstrip(" "))
        s = " " * min(lead, 4) + " ".join(s.split())
        if len(s) > limit:
            s = s[: limit - 3] + "..."
        return s
    except Exception:
        return "?"


def out(s=""):
    try:
        print(clean(s, 220))
    except Exception:
        pass


def run(args, timeout=8):
    try:
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        env["SYSTEMD_PAGER"] = ""
        env["SYSTEMD_COLORS"] = "0"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        p = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            env=env,
            stdin=subprocess.DEVNULL,
            text=True,
            errors="replace",
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "Zeitlimit %ss" % timeout
    except FileNotFoundError:
        return 127, "", "nicht vorhanden"
    except PermissionError:
        return 126, "", "keine Berechtigung"
    except Exception as e:
        return 1, "", type(e).__name__


def have(name):
    try:
        return shutil.which(name) is not None
    except Exception:
        return False


def read_text(path, limit=65536):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read(limit)
    except Exception:
        return None


def age_text(seconds):
    try:
        seconds = int(max(0, seconds))
        if seconds < 3600:
            return "%d min" % (seconds // 60)
        if seconds < 172800:
            return "%.1f h" % (seconds / 3600.0)
        return "%.1f Tage" % (seconds / 86400.0)
    except Exception:
        return "?"


def section_system():
    out("== System & Kernel ==")
    try:
        rc, so, se = run(["uname", "-a"], 5)
        out("Kernel: " + (so.strip() if rc == 0 else "nicht lesbar (%s)" % (se.strip() or rc)))
    except Exception as e:
        out("Kernel: Fehler %s" % type(e).__name__)
    try:
        txt = read_text("/etc/os-release") or ""
        vals = {}
        for line in txt.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"')
        out("OS: %s (%s)" % (vals.get("PRETTY_NAME", "?"), vals.get("VERSION_CODENAME", "?")))
    except Exception as e:
        out("OS: Fehler %s" % type(e).__name__)
    try:
        m = read_text("/proc/device-tree/model", 512)
        if m:
            out("Modell: " + m.replace("\x00", "").strip())
        else:
            out("Modell: nicht lesbar (kein Geraetebaum)")
    except Exception as e:
        out("Modell: Fehler %s" % type(e).__name__)
    try:
        if have("vcgencmd"):
            rc, so, se = run(["vcgencmd", "version"], 5)
            lines = [l.strip() for l in so.splitlines() if l.strip()]
            if rc == 0 and lines:
                out("Firmware: " + " | ".join(lines[:3]))
            else:
                out("Firmware: vcgencmd nicht lesbar (%s)" % clean(se.strip() or rc, 60))
        else:
            out("Firmware: vcgencmd nicht vorhanden")
    except Exception as e:
        out("Firmware: Fehler %s" % type(e).__name__)
    try:
        tool = shutil.which("rpi-eeprom-update")
        if not tool:
            for cand in ("/usr/bin/rpi-eeprom-update", "/usr/lib/rpi-eeprom/rpi-eeprom-update"):
                if os.path.exists(cand):
                    tool = cand
                    break
        if not tool:
            out("EEPROM: rpi-eeprom-update nicht vorhanden")
        else:
            rc, so, se = run([tool], 8)
            lines = [l.strip() for l in (so + "\n" + se).splitlines() if l.strip()]
            if rc == 0 and lines:
                for l in lines[:4]:
                    out("EEPROM: " + l)
            else:
                hint = clean(" ".join(lines)[:100], 100)
                if os.geteuid() != 0:
                    out("EEPROM: ohne root nicht lesbar%s - optional mit sudo starten" % (((" (" + hint + ")")) if hint else ""))
                else:
                    out("EEPROM: nicht lesbar (%s)" % (hint or rc))
    except Exception as e:
        out("EEPROM: Fehler %s" % type(e).__name__)
    try:
        rc, so, se = run(["uptime", "-p"], 5)
        if rc == 0 and so.strip():
            out("Uptime: " + so.strip())
    except Exception:
        pass


MOD_KEYS = ("88", "rtl", "rtw", "mt76", "ath", "iwl", "brcm", "cfg80211", "mac80211",
            "airspy", "dvb", "sdr", "cp210", "ch34", "ftdi", "cdc_acm", "usbserial", "uas", "usb_storage")
MOD_PRIO = ("8812au", "88xxau", "8814au", "8821au", "rtw88", "rtl88", "rtw_", "rtl8xxxu",
            "mt76", "ath", "brcmfmac", "brcmutil", "cfg80211", "mac80211", "dvb_usb_rtl28xxu", "rtl2832",
            "rtl2830", "cp210x", "ch341", "ftdi_sio", "cdc_acm", "usbserial", "uas", "usb_storage")


def mod_rank(name):
    low = name.lower()
    for i, p in enumerate(MOD_PRIO):
        if low.startswith(p) or p in low:
            return i
    return len(MOD_PRIO)


def section_usb():
    out("")
    out("== USB, Treiber & DKMS ==")
    try:
        if have("lsusb"):
            rc, so, se = run(["lsusb"], 6)
            if rc == 0:
                rows = [l.strip() for l in so.splitlines() if l.strip()]
                out("USB-Geraete: %d (ohne Seriennummern)" % len(rows))
                for l in rows[:30]:
                    out("  " + l)
            else:
                out("lsusb: Fehler (%s)" % clean(se.strip() or rc, 80))
        else:
            out("lsusb: nicht vorhanden")
    except Exception as e:
        out("lsusb: Fehler %s" % type(e).__name__)
    try:
        if have("lsusb"):
            rc, so, se = run(["lsusb", "-t"], 6)
            if rc == 0:
                rows = [l.rstrip() for l in so.splitlines() if l.strip()]
                out("USB-Baum (Treiber je Port):")
                for l in rows[:40]:
                    out("  " + l)
            else:
                out("lsusb -t: Fehler (%s)" % clean(se.strip() or rc, 80))
    except Exception as e:
        out("lsusb -t: Fehler %s" % type(e).__name__)
    try:
        if have("dkms"):
            rc, so, se = run(["dkms", "status"], 8)
            rows = [l.strip() for l in so.splitlines() if l.strip()]
            if rows:
                out("DKMS: %d %s" % (len(rows), "Eintrag" if len(rows) == 1 else "Eintraege"))
                for l in rows[:15]:
                    out("  " + l)
            else:
                out("DKMS: keine Eintraege%s" % ("" if rc == 0 else " (rc=%s)" % rc))
        else:
            out("DKMS: dkms nicht installiert")
    except Exception as e:
        out("DKMS: Fehler %s" % type(e).__name__)
    mods = []
    try:
        rc, so, se = run(["lsmod"], 6)
        if rc == 0:
            for l in so.splitlines()[1:]:
                parts = l.split()
                if not parts:
                    continue
                name = parts[0]
                low = name.lower()
                if any(k in low for k in MOD_KEYS):
                    size = parts[1] if len(parts) > 1 else "?"
                    used = parts[2] if len(parts) > 2 else "?"
                    mods.append((name, size, used))
            mods.sort(key=lambda m: (mod_rank(m[0]), m[0]))
            out("Kernel-Module (gefiltert): %d" % len(mods))
            for name, size, used in mods[:30]:
                out("  %s size=%s used=%s" % (name, size, used))
        else:
            out("lsmod: Fehler (%s)" % clean(se.strip() or rc, 80))
    except Exception as e:
        out("lsmod: Fehler %s" % type(e).__name__)
    try:
        if have("modinfo") and mods:
            pick = [m[0] for m in mods if mod_rank(m[0]) < len(MOD_PRIO)][:8]
            if not pick:
                pick = [m[0] for m in mods[:8]]
            out("modinfo (Datei, Version, srcversion, vermagic):")
            for name in pick:
                rc, so, se = run(["modinfo", name], 5)
                if rc != 0:
                    out("  %s: nicht lesbar" % name)
                    continue
                info = {}
                for l in so.splitlines():
                    if ":" in l:
                        k, v = l.split(":", 1)
                        k = k.strip()
                        if k in ("filename", "version", "srcversion", "vermagic") and k not in info:
                            info[k] = v.strip()
                fn = info.get("filename", "?")
                try:
                    fn = os.path.basename(fn)
                except Exception:
                    pass
                out("  %s: file=%s version=%s src=%s vermagic=%s" % (
                    name, fn, info.get("version", "-"), info.get("srcversion", "-"), info.get("vermagic", "-")))
        elif not mods:
            out("modinfo: keine passenden geladenen Module")
        else:
            out("modinfo: nicht vorhanden")
    except Exception as e:
        out("modinfo: Fehler %s" % type(e).__name__)
    try:
        if have("iw"):
            rc, so, se = run(["iw", "dev"], 6)
            if rc == 0:
                out("WLAN-Interfaces (iw dev, ohne MAC/SSID):")
                rows = []
                iface = None
                typ = "-"
                chan = "-"
                phy = "-"

                def flush():
                    if iface:
                        rows.append("  %s phy=%s typ=%s kanal=%s" % (iface, phy, typ, chan))

                for l in so.splitlines():
                    s = l.strip()
                    if s.startswith("phy#"):
                        flush()
                        iface = None
                        phy = s
                    elif s.startswith("Interface "):
                        flush()
                        iface = s.split(None, 1)[1]
                        typ = "-"
                        chan = "-"
                    elif s.startswith("type "):
                        typ = s.split(None, 1)[1]
                    elif s.startswith("channel "):
                        chan = s.split(None, 1)[1]
                flush()
                if rows:
                    for r in rows[:12]:
                        out(r)
                else:
                    out("  keine Interfaces")
            else:
                out("iw dev: Fehler (%s)" % clean(se.strip() or rc, 80))
        else:
            out("iw: nicht vorhanden")
    except Exception as e:
        out("iw dev: Fehler %s" % type(e).__name__)
    try:
        p = "/etc/udev/rules.d/99-prepper-usb-stable.rules"
        if os.path.isfile(p):
            n = 0
            with open(p, "r", errors="replace") as f:
                for _ in f:
                    n += 1
            out("udev 99-prepper-usb-stable.rules: vorhanden, %d Zeilen (Inhalt nicht ausgegeben)" % n)
        else:
            out("udev 99-prepper-usb-stable.rules: nicht vorhanden")
    except Exception as e:
        out("udev-Regel: Fehler %s" % type(e).__name__)


PRIO_UPD = ("linux-", "firmware-", "raspi-", "librtlsdr", "rtl-sdr", "airspy", "realtek", "openssl",
            "python3", "systemd", "sqlite", "curl", "openssh")
PKG_PATTERNS = ("linux-image*", "linux-headers*", "raspi-firmware", "firmware-*", "rtl-sdr", "librtlsdr*",
                "libairspy*", "airspy*", "welle*", "dump1090*", "readsb", "icecast2", "gpsd", "chrony",
                "nut*", "kiwix*", "dkms", "iw", "aircrack-ng", "tcpdump", "python3", "sqlite3", "openssl",
                "openssh-server")


def upd_rank(line):
    name = line.split("/", 1)[0].lower()
    for i, p in enumerate(PRIO_UPD):
        if name.startswith(p):
            return i
    return len(PRIO_UPD)


def section_packages():
    out("")
    out("== Debian-Pakete & Updates (nur lesend) ==")
    try:
        stamp = "/var/lib/apt/periodic/update-success-stamp"
        now = time.time()
        if os.path.exists(stamp):
            out("apt-Cache: update-success-stamp vor %s" % age_text(now - os.path.getmtime(stamp)))
        elif os.path.isdir("/var/lib/apt/lists"):
            newest = 0
            for fn in os.listdir("/var/lib/apt/lists"):
                try:
                    newest = max(newest, os.path.getmtime(os.path.join("/var/lib/apt/lists", fn)))
                except Exception:
                    pass
            if newest:
                out("apt-Cache: /var/lib/apt/lists zuletzt geaendert vor %s" % age_text(now - newest))
            else:
                out("apt-Cache: Alter unbekannt")
        else:
            out("apt-Cache: Alter unbekannt")
    except Exception as e:
        out("apt-Cache: Fehler %s" % type(e).__name__)
    try:
        rc, so, se = run(["apt", "list", "--upgradable"], 10)
        rows = []
        for l in so.splitlines():
            l = l.strip()
            if not l or l.startswith("Listing") or "[upgradable" not in l:
                continue
            rows.append(l)
        if rc == 0 or rows:
            rows.sort(key=lambda l: (upd_rank(l), l))
            prio = [l for l in rows if upd_rank(l) < len(PRIO_UPD)]
            out("Aktualisierbar: %d Pakete (davon %d priorisiert; kein apt update ausgefuehrt)" % (len(rows), len(prio)))
            shown = rows[:35]
            for l in shown:
                try:
                    name = l.split("/", 1)[0]
                    rest = l.split()
                    newv = rest[1] if len(rest) > 1 else "?"
                    old = "?"
                    m = re.search(r"upgradable from: ([^\]]+)", l)
                    if m:
                        old = m.group(1).strip()
                    out("  %s: %s -> %s" % (name, old, newv))
                except Exception:
                    out("  " + l)
            if len(rows) > len(shown):
                out("  ... %d weitere nicht priorisierte Pakete ausgeblendet" % (len(rows) - len(shown)))
        else:
            out("apt list --upgradable: Fehler (%s)" % clean(se.strip() or rc, 80))
    except Exception as e:
        out("apt list: Fehler %s" % type(e).__name__)
    try:
        fmt = "${Package} ${Version} ${db:Status-Abbrev}\\n"
        rc, so, se = run(["dpkg-query", "-W", "-f", fmt] + list(PKG_PATTERNS), 8)
        rows = []
        for l in so.splitlines():
            parts = l.split()
            if len(parts) >= 3 and parts[2].startswith("ii"):
                rows.append("%s %s" % (parts[0], parts[1]))
        rows = sorted(set(rows))
        out("Installierte Kern-Pakete: %d" % len(rows))
        for l in rows[:60]:
            out("  " + l)
        if len(rows) > 60:
            out("  ... %d weitere" % (len(rows) - 60))
    except Exception as e:
        out("dpkg-query: Fehler %s" % type(e).__name__)


def section_python():
    out("")
    out("== Python venv ==")
    py = APP + "/venv/bin/python"
    try:
        if not os.path.exists(py):
            out("venv: %s nicht vorhanden" % py)
            return
        rc, so, se = run([py, "--version"], 6)
        out("venv-Python: " + clean((so or se).strip() or ("rc=%s" % rc), 80))
        rc, so, se = run([py, "-m", "pip", "list", "--format=freeze", "--disable-pip-version-check"], 10)
        if rc != 0:
            out("pip list: Fehler (%s)" % clean(se.strip() or rc, 100))
            return
        pkgs = []
        for l in so.splitlines():
            l = l.strip()
            if l and ("==" in l or " @ " in l):
                pkgs.append(l)
        pkgs = sorted(set(pkgs), key=str.lower)
        out("pip-Pakete: %d (ohne Abfrage auf PyPI)" % len(pkgs))
        per = 3 if len(pkgs) > 24 else 2
        for i in range(0, len(pkgs), per):
            out("  " + "  ".join(pkgs[i:i + per]))
    except Exception as e:
        out("venv: Fehler %s" % type(e).__name__)


def section_services():
    out("")
    out("== Dienste, Latenzen & DB ==")
    try:
        rc, so, se = run(["systemctl", "list-units", "--type=service,timer", "--all", "--no-legend", "--plain", "--no-pager", "prepper*", "mesh*"], 8)
        rows = [l.strip() for l in so.splitlines() if l.strip()]
        if rc == 0 or rows:
            rows = [l for l in rows if not l.lower().endswith("units listed.")]
            out("Units prepper*/mesh*: %d" % len(rows))
            for l in rows[:30]:
                parts = l.split()
                if parts and parts[0] in ("\u25cf", "*"):
                    parts = parts[1:]
                if len(parts) >= 4:
                    out("  %s %s %s" % (parts[0], parts[2], parts[3]))
                else:
                    out("  " + l)
        else:
            out("systemctl: Fehler (%s)" % clean(se.strip() or rc, 80))
    except Exception as e:
        out("systemctl: Fehler %s" % type(e).__name__)
    try:
        url = "http://127.0.0.1:%d/api/sysboot/status" % PORT
        req = urllib.request.Request(url, headers={"User-Agent": "inventur-system-treiber-v1"})
        t1 = time.monotonic()
        with urllib.request.urlopen(req, timeout=4) as r:
            body = r.read(262144).decode("utf-8", "replace")
            code = r.status
        ms = int((time.monotonic() - t1) * 1000)
        data = json.loads(body)
        if isinstance(data, dict):
            out("sysboot: HTTP %s in %d ms, loading=%s, up_s=%s, first_update_s=%s, slow_n=%s" % (
                code, ms, data.get("loading"), data.get("up_s"), data.get("first_update_s"), data.get("slow_n")))
            slow = data.get("slow") or []
            if isinstance(slow, list) and slow:
                def ms_of(e):
                    try:
                        return int(e.get("ms") or 0)
                    except Exception:
                        return 0
                items = [e for e in slow if isinstance(e, dict)]
                items.sort(key=ms_of, reverse=True)
                out("Langsame Anfragen (letzte %d, nach Dauer):" % len(items))
                for e in items[:8]:
                    try:
                        ts = datetime.fromtimestamp(int(e.get("t") or 0)).strftime("%d.%m. %H:%M")
                    except Exception:
                        ts = "?"
                    extra = e.get("x") or ""
                    out("  %s %s %s ms %s %s" % (e.get("m", "?"), e.get("p", "?"), e.get("ms", "?"), ts, extra))
            else:
                out("Langsame Anfragen: keine im sysboot-Ringpuffer")
        else:
            out("sysboot: HTTP %s, unerwartetes JSON" % code)
    except Exception as e:
        out("sysboot: nicht abrufbar (%s)" % type(e).__name__)
    try:
        if not os.path.exists(DB):
            out("DB: %s nicht vorhanden" % os.path.basename(DB))
        else:
            size = os.path.getsize(DB)
            out("DB: %s %.1f MB (nur lesend geoeffnet)" % (os.path.basename(DB), size / 1048576.0))
            uri = "file:%s?mode=ro" % DB
            con = sqlite3.connect(uri, uri=True, timeout=2)
            try:
                deadline = time.monotonic() + 6
                con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
                cur = con.cursor()
                names = [r[0] for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
                counts = []
                skipped = 0
                for n in names:
                    if time.monotonic() > deadline:
                        skipped += 1
                        continue
                    try:
                        q = 'SELECT COUNT(*) FROM "%s"' % n.replace('"', '""')
                        counts.append((int(cur.execute(q).fetchone()[0]), n))
                    except Exception:
                        skipped += 1
                counts.sort(reverse=True)
                out("DB-Tabellen: %d%s" % (len(names), (", nicht gezaehlt: %d" % skipped) if skipped else ""))
                for c, n in counts[:10]:
                    out("  %s: %d" % (n, c))
            finally:
                con.close()
    except Exception as e:
        out("DB: nicht lesbar (%s)" % type(e).__name__)
    try:
        if not have("journalctl"):
            out("Journal: journalctl nicht vorhanden")
        else:
            rc, so, se = run(["journalctl", "-u", "prepper-dashboard", "-u", "prepper-sdr", "-u", "prepper-alfa",
                              "-u", "mesh-bridge", "-u", "mesh-bridge-bayern", "-p", "warning",
                              "--since", "24 hours ago", "-n", "15", "--no-pager", "-o", "short-iso"], 8)
            rows = [l for l in so.splitlines() if l.strip() and not l.startswith("-- ")]
            msg = (so + " " + se).lower()
            if rows:
                out("Journal Warnungen 24 h (max. 15):")
                for l in rows[-15:]:
                    out("  " + clean(l, 140))
            elif "permission" in msg or "not seeing" in msg or "insufficient" in msg or "no journal files" in msg:
                out("Journal: ohne Berechtigung nicht lesbar (optional sudo)")
            elif rc == 0:
                out("Journal: keine Warnungen der Dienste in 24 h")
            else:
                out("Journal: nicht lesbar (%s)" % clean(se.strip() or rc, 80))
    except Exception as e:
        out("Journal: Fehler %s" % type(e).__name__)


def main():
    try:
        now = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        out("inventur-system-treiber-v1 - %s - Benutzer %s" % (now, os.environ.get("USER") or os.environ.get("LOGNAME") or "?"))
        out("Strikt nur lesend: nichts wird installiert, geaendert, gesendet oder neu gestartet.")
        out("")
    except Exception:
        pass
    for fn in (section_system, section_usb, section_packages, section_python, section_services):
        try:
            fn()
        except Exception as e:
            out("Abschnitt %s: Fehler %s" % (fn.__name__, type(e).__name__))
    try:
        out("")
        out("OK inventur-system-treiber-v1: laufzeit=%.1fs, nur lesend abgeschlossen" % (time.monotonic() - T0))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        try:
            print("OK inventur-system-treiber-v1: laufzeit=%.1fs, nur lesend abgeschlossen (Hinweis %s)" % (time.monotonic() - T0, type(e).__name__))
        except Exception:
            pass
        sys.exit(0)
