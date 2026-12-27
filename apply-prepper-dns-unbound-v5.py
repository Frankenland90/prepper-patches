#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-prepper-dns-unbound-v5.py  (Marker prepper-dns-unbound-v5)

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

PATCH_ID = "prepper-dns-unbound-v5"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
ENDPOINTS = ("/", "/pi", "/api/dns-unbound")

MODULE_BLOB = (
    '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'
)

TILE_BLOB = (
    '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'
    'l+gve1zDeu71mLju+Rf/BtjuH54='
)
DNS_BASE_SHA16 = ("e003d41580ea5b19", "0338f9e0a0b4fa32")
ZI_BASE_SHA16 = ("52b3c988f3dd2fc5", "f892ac7d18082a54")
ZI_ANCHOR = '        _r("pi.usbw", [".usbw-more"], keep=[], q=["#usbwBox.usbw-alert"], id="usbwBox"),\n'
ZI_RULE = '        _r("pi.dns", [_C + ":not(.title)"], keep=[], qc=["#duAmp"], qy=["#duAmp"], id="dnsUnboundCard"),  # prepper-dns-unbound-v4: DNS-Kachel ganz klappbar, Standard zu, Kopf + Status-Pills bleiben\n'
TILE_START = '<div class="card" id="dnsUnboundCard">'
TILE_ENDS = ("<!-- prepper-dns-unbound-v1 -->", "<!-- prepper-dns-unbound-v2 -->",
             "<!-- prepper-dns-unbound-v3 -->", "<!-- prepper-dns-unbound-v4 -->",
             "<!-- prepper-dns-unbound-v5 -->")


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
    if new_l.count(TILE_START) != 1 or new_l.count("<!-- prepper-dns-unbound-v5 -->") != 1:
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
        if _sha(cur)[:16] not in DNS_BASE_SHA16 and b"prepper-dns-unbound-v3" not in cur and b"prepper-dns-unbound-v4" not in cur:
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
    if "<!-- prepper-dns-unbound-v5 -->" in ltxt:
        if ltxt.count(TILE_START) != 1 or 'id="duInfo1"' not in ltxt or 'id="duAmp"' not in ltxt:
            raise ValueError("lage_pages.py: Marker v5 unvollstaendig")
        a0 = ltxt.rfind("\n", 0, ltxt.find(TILE_START)) + 1
        b0 = ltxt.find("<!-- prepper-dns-unbound-v5 -->") + len("<!-- prepper-dns-unbound-v5 -->")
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
    if "prepper-dns-unbound-v5" not in pi or 'id="duPrefetch"' not in pi or 'id="duAmp"' not in pi:
        return False, "/pi ohne DNS-Kachel v5", results, True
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
    if "recursion_time_trend" not in j or "prefetch" not in j:
        return False, "/api/dns-unbound ohne Trend-Felder (v5)", results, True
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
