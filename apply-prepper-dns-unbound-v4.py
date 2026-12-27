#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-prepper-dns-unbound-v4.py  (Marker prepper-dns-unbound-v4)

Kachel "DNS & UNBOUND" auf /pi von BND-Prepper im Klartext-Layout:
- dns_unbound.py v4: reicht Antwortzeit, Notfall-Puffer (num.expired),
  Manipulationsschutz, RAM und Log-Schutz durch; Trend-Pfeile im Speicher,
  Verlauf nur bei neuem Raspy2-Zeitstempel.
- lage_pages.py: DNS-Kachel rein marker-basiert ersetzt (zwischen
  <div class="card" id="dnsUnboundCard"> und dem Endmarker v1/v2/v3),
  neuer Endmarker prepper-dns-unbound-v4. Kein Gesamt-Hash der Datei.
- zusatzinfo.py: neue Regel pi.dns (ganze DNS-Kachel klappbar, Standard zu,
  Zustand persistent, bei Gelb/Rot automatisch offen, Kopf + Status-Pills
  bleiben sichtbar).
dashboard.py bleibt unberuehrt. Backup, py_compile, Neustart
prepper-dashboard, Healthcheck /, /pi, /api/dns-unbound bis 90 s.
Bei Fehler Rollback aller geaenderten Dateien. Idempotent.

Aufruf: sudo python3 apply-prepper-dns-unbound-v4.py
"""
import base64
import datetime
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

PATCH_ID = "prepper-dns-unbound-v4"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
ENDPOINTS = ("/", "/pi", "/api/dns-unbound")

MODULE_BLOB = (
    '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'
    'veR1zPdRX5dIxzb+Bx4I1L8='
)

TILE_BLOB = (
    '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'
)
DNS_BASE_SHA16 = ("e003d41580ea5b19",)
ZI_BASE_SHA16 = ("52b3c988f3dd2fc5",)
ZI_ANCHOR = '        _r("pi.usbw", [".usbw-more"], keep=[], q=["#usbwBox.usbw-alert"], id="usbwBox"),\n'
ZI_RULE = '        _r("pi.dns", [_C + ":not(.title)"], keep=[], qc=["#duAmp"], qy=["#duAmp"], id="dnsUnboundCard"),  # prepper-dns-unbound-v4: DNS-Kachel ganz klappbar, Standard zu, Kopf + Status-Pills bleiben\n'
TILE_START = '<div class="card" id="dnsUnboundCard">'
TILE_ENDS = ("<!-- prepper-dns-unbound-v1 -->", "<!-- prepper-dns-unbound-v2 -->",
             "<!-- prepper-dns-unbound-v3 -->", "<!-- prepper-dns-unbound-v4 -->")


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _blob(b):
    return zlib.decompress(base64.b64decode("".join(b.split())))


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _patch_lage(ltxt, tile):
    if ltxt.count(TILE_START) != 1:
        raise ValueError("lage_pages.py: dnsUnboundCard %d mal gefunden (erwartet 1)" % ltxt.count(TILE_START))
    ends = [e for e in TILE_ENDS if e in ltxt]
    if len(ends) != 1 or ltxt.count(ends[0]) != 1:
        raise ValueError("lage_pages.py: Endmarker der DNS-Kachel nicht eindeutig (%s)" % ",".join(ends))
    a0 = ltxt.find(TILE_START)
    b0 = ltxt.find(ends[0], a0)
    if b0 < 0:
        raise ValueError("lage_pages.py: Endmarker liegt vor der DNS-Kachel")
    b0 += len(ends[0])
    if ltxt[b0:b0 + 1] == "\n":
        b0 += 1
    line_start = ltxt.rfind("\n", 0, a0) + 1
    new_l = ltxt[:line_start] + tile + ltxt[b0:]
    if new_l.count(TILE_START) != 1 or new_l.count("<!-- prepper-dns-unbound-v4 -->") != 1:
        raise ValueError("lage_pages.py: Ersetzung fehlgeschlagen")
    return new_l


def plan(app_dir):
    todo = {}
    notes = []
    module = _blob(MODULE_BLOB)
    tile = _blob(TILE_BLOB).decode("utf-8")
    compile(module, "dns_unbound.py", "exec")

    mp = os.path.join(app_dir, "dns_unbound.py")
    if not os.path.isfile(mp):
        raise ValueError("Datei fehlt: dns_unbound.py")
    cur = _read(mp)
    if cur != module:
        if _sha(cur)[:16] not in DNS_BASE_SHA16 and b"prepper-dns-unbound-v3" not in cur:
            raise ValueError("dns_unbound.py Fremdstand sha16=%s" % _sha(cur)[:16])
        todo["dns_unbound.py"] = module

    dp = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dp):
        raise ValueError("Datei fehlt: dashboard.py")
    dtxt = _read(dp).decode("utf-8")
    if "prepper-dns-unbound-v2" not in dtxt or "_dns_unbound_mod.register(app)" not in dtxt:
        raise ValueError("dashboard.py: Route /api/dns-unbound (prepper-dns-unbound-v2) fehlt")

    lp = os.path.join(app_dir, "lage_pages.py")
    if not os.path.isfile(lp):
        raise ValueError("Datei fehlt: lage_pages.py")
    ltxt = _read(lp).decode("utf-8")
    if "<!-- prepper-dns-unbound-v4 -->" in ltxt:
        if ltxt.count(TILE_START) != 1 or 'id="duInfo1"' not in ltxt or 'id="duAmp"' not in ltxt:
            raise ValueError("lage_pages.py: Marker v4 unvollstaendig")
        a0 = ltxt.rfind("\n", 0, ltxt.find(TILE_START)) + 1
        b0 = ltxt.find("<!-- prepper-dns-unbound-v4 -->") + len("<!-- prepper-dns-unbound-v4 -->")
        if ltxt[b0:b0 + 1] == "\n":
            b0 += 1
        if ltxt[a0:b0] != tile:
            new_l = ltxt[:a0] + tile + ltxt[b0:]
            todo["lage_pages.py"] = new_l.encode("utf-8")
    else:
        new_l = _patch_lage(ltxt, tile)
        todo["lage_pages.py"] = new_l.encode("utf-8")

    zp = os.path.join(app_dir, "zusatzinfo.py")
    if not os.path.isfile(zp):
        raise ValueError("Datei fehlt: zusatzinfo.py")
    zcur = _read(zp)
    ztxt = zcur.decode("utf-8")
    if '"pi.dns"' in ztxt:
        if 'id="dnsUnboundCard"' not in ztxt:
            raise ValueError("zusatzinfo.py: pi.dns unvollstaendig")
    else:
        if _sha(zcur)[:16] not in ZI_BASE_SHA16:
            raise ValueError("zusatzinfo.py Fremdstand sha16=%s, erwartet %s" % (_sha(zcur)[:16], " oder ".join(ZI_BASE_SHA16)))
        if ztxt.count(ZI_ANCHOR) != 1:
            raise ValueError("zusatzinfo.py: Anker pi.usbw nicht eindeutig")
        znew = ztxt.replace(ZI_ANCHOR, ZI_ANCHOR + ZI_RULE, 1)
        compile(znew, "zusatzinfo.py", "exec")
        todo["zusatzinfo.py"] = znew.encode("utf-8")
    return todo, notes


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _read_port(app_dir):
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            for line in open(cfg, "r", encoding="utf-8", errors="replace"):
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535 and p not in (8000, 8080):
                        return p
    except Exception:
        pass
    return 5000


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/2"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read().decode("utf-8", errors="replace")
        except Exception:
            return exc.code, ""


def _journal_lines(since_ts):
    try:
        r = subprocess.run(
            ["journalctl", "-u", SERVICE_NAME, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "300"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "").splitlines()
    except Exception:
        return []


def _journal_tracebacks(since_ts):
    try:
        return sum(1 for ln in _journal_lines(since_ts) if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def _journal_tail(since_ts, lines=10):
    try:
        raw = _journal_lines(since_ts)
        cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
        return chr(10).join(cleaned[-lines:])
    except Exception:
        return ""


def _svc_state():
    try:
        r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _restart():
    rr = subprocess.run(["systemctl", "restart", SERVICE_NAME], capture_output=True, text=True, timeout=60)
    if rr.returncode != 0:
        raise RuntimeError("systemctl restart %s: %s" % (SERVICE_NAME, (rr.stderr or rr.stdout).strip()))


HEALTH_WAIT_S = 90.0
HEALTH_POLL_S = 2.0


def _is_boot_hint(body):
    try:
        if 'id="sbLoading"' in body:
            return True
        if "Dashboard startet" in body:
            return True
    except Exception:
        pass
    return False


def _check_round(base):
    results = {}
    bodies = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=10)
        except Exception as exc:
            return False, "noch nicht erreichbar auf %s (%s)" % (ep, type(exc).__name__), results, True
        results[ep] = code
        bodies[ep] = body
        if code != 200:
            return False, "HTTP %d auf %s" % (code, ep), results, True
    for ep in ("/", "/pi"):
        b = bodies.get(ep, "")
        if "Traceback (most recent call last)" in b:
            return False, "%s enthaelt Traceback" % ep, results, False
    # sysBoot: /pi wird nur waehrend des Starts durch die Ladeseite ersetzt, wenn es
    # noch nicht darstellbar ist. Dann weiter warten (bis 90 s). Der Ladehinweis auf /
    # blockiert nicht, solange / HTTP 200 liefert.
    if _is_boot_hint(bodies.get("/pi", "")) and 'id="dnsUnboundCard"' not in bodies.get("/pi", ""):
        return False, "/pi zeigt noch den sysBoot-Ladehinweis", results, True
    pi = bodies.get("/pi", "")
    marker_title = "DNS " + chr(38) + " UNBOUND"
    marker_title_esc = "DNS " + chr(38) + "amp; UNBOUND"
    if 'id="dnsUnboundCard"' not in pi or (marker_title not in pi and marker_title_esc not in pi):
        return False, "/pi ohne Kachel DNS und Unbound", results, True
    if 'id="dnsUnboundInit"' not in pi or "/api/dns-unbound" not in pi:
        return False, "/pi ohne DNS-Unbound-Skript", results, True
    if "prepper-dns-unbound-v4" not in pi or 'id="duInfo1"' not in pi or 'id="duAmp"' not in pi:
        return False, "/pi ohne DNS-Kachel v4", results, True
    if 'data-zi="pi.dns"' not in pi:
        return False, "/pi ohne Klapp-Regel pi.dns", results, True
    if 'id="dnsUnboundCard"' in bodies.get("/", ""):
        return False, "Kachel unerwartet auf /", results, False
    try:
        j = json.loads(bodies.get("/api/dns-unbound", ""))
    except Exception:
        return False, "/api/dns-unbound kein JSON", results, True
    if not isinstance(j, dict) or "ok" not in j or "reachable" not in j:
        return False, "/api/dns-unbound ohne ok/reachable", results, True
    if "cache_entries_trend" not in j or "recursion_time_trend" not in j:
        return False, "/api/dns-unbound ohne Trend-Felder (v4)", results, True
    return True, "OK", results, False


def _wait_and_verify(port, since_ts):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + HEALTH_WAIT_S
    last_msg = "keine Antwort"
    last_results = {}
    while True:
        if _svc_state() == "failed":
            last_msg = "Dienst %s failed" % SERVICE_NAME
        else:
            try:
                ok, msg, results, retry = _check_round(base)
            except Exception as exc:
                ok, msg, results, retry = False, "Healthcheck-Fehler: %s" % type(exc).__name__, {}, True
            last_msg, last_results = msg, results
            tb = _journal_tracebacks(since_ts)
            if ok and tb == 0:
                return True, "OK", results
            if ok and tb > 0:
                last_msg = "Traceback im Journal"
            elif not retry and not ok:
                return False, msg, results
        if time.time() >= deadline:
            return False, last_msg, last_results
        time.sleep(HEALTH_POLL_S)


def _rollback(backup_dir, names, app_dir, created_names=()):
    created_set = set(created_names or ())
    for name in names:
        try:
            bpath = os.path.join(backup_dir, name)
            path = os.path.join(app_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
            elif name in created_set and os.path.exists(path):
                os.unlink(path)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=60, check=False)
        except Exception:
            pass



NAMES = ("dns_unbound.py", "lage_pages.py", "zusatzinfo.py")


def main():
    try:
        if os.geteuid() != 0 and not os.environ.get("PREPPER_ALLOW_NONROOT"):
            print("FEHLER: bitte mit sudo starten", file=sys.stderr)
            return 2
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        try:
            todo, _notes = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdstand): %s (nichts geaendert)" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2
        port = _read_port(app_dir)
        if not todo:
            print("OK %s: port=%d, changes=%s (bereits aktuell)" % (
                PATCH_ID, port, ",".join("%s:0" % n.split(".")[0] for n in NAMES)))
            return 0
        try:
            with tempfile.TemporaryDirectory(prefix="dns-chk-") as td:
                for name, data in todo.items():
                    tp = os.path.join(td, name)
                    with open(tp, "wb") as fh:
                        fh.write(data)
                    r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True)
                    if r.returncode != 0:
                        print("ABBRUCH (py_compile %s): %s" % (name, r.stderr.strip()), file=sys.stderr)
                        return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1
        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        changed = [n for n in NAMES if n in todo]
        for name in changed:
            src_p = os.path.join(app_dir, name)
            if os.path.isfile(src_p):
                shutil.copy2(src_p, os.path.join(backup_dir, name))
        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            for name in changed:
                path = os.path.join(app_dir, name)
                mode = (os.stat(path).st_mode & 0o777) if os.path.isfile(path) else 0o644
                _atomic_write(path, todo[name], mode=mode, uid=uid, gid=gid)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1
        changes = ",".join("%s:%d" % (n.split(".")[0], 1 if n in todo else 0) for n in NAMES)
        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=%s, backup=%s" % (PATCH_ID, port, changes, backup_dir))
            return 0
        try:
            _restart()
        except Exception as exc:
            print("FEHLER Neustart: %s - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1
        ok, msg, results = _wait_and_verify(port, since_ts)
        tb = _journal_tracebacks(since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir)
            return 1
        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, _svc_state(), http_txt, tb, changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
