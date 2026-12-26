#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-prepper-dns-unbound-v3.py  (Marker prepper-dns-unbound-v3)

v3 (Lernfortschritt): ersetzt dns_unbound.py und die Kachel in lage_pages.py; dashboard.py und pwa_lage.py bleiben unberuehrt.
v2: Der /api/dns-unbound-Block wird in dashboard.py VOR dem Hauptblock
if __name__ == "__main__": eingefuegt (v1 hatte ihn ans Dateiende nach dem
blockierenden waitress-Start gehaengt, daher HTTP 404 beim Direktstart).
Ein eventuell vorhandener v1-Block am Dateiende wird erkannt und entfernt.
Healthcheck: /api/dns-unbound muss sofort 200 liefern; /pi wird bis 90 s auf
dnsUnboundCard geprueft (sysBoot-Ladehinweis auf / oder /pi = weiter warten).

Kachel "DNS & Unbound" auf der System-Seite /pi von BND-Prepper mit Daten von
BND-Raspy2 (192.168.178.3:8765, read-only JSON-Dienst bnd-dns-status).
- dns_unbound.py (neu): Abruf mit timeout 2.5 s, 45 s In-Memory-Cache + Lock,
  bei Ausfall sauberes JSON ok=False/reachable=False.
- dashboard.py: registriert GET /api/dns-unbound (nur angehaengt, sonst unveraendert).
- lage_pages.py: Kachel nach "Dienste" auf /pi, Polling alle 60 s nur bei
  sichtbarem Tab, einklappbare Zusatzinfos mit localStorage.
Ausfall von BND-Raspy2 beeinflusst die Lage auf / nicht.
Backup: /home/fmg/prepper-patch-backups/prepper-dns-unbound-v2-<zeit>
Neustart prepper-dashboard, Healthcheck bis 90 s (sysBoot-Ladehinweis),
/, /pi, /api/dns-unbound HTTP 200, tb=0, Kachel-Marker in /pi.
Bei Fehler letzte 10 Journal-Zeilen und Rollback. Idempotent.

Aufruf: sudo python3 apply-prepper-dns-unbound-v3.py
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

PATCH_ID = "prepper-dns-unbound-v3"
MARKER = "prepper-dns-unbound-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
ENDPOINTS = ("/", "/pi", "/api/dns-unbound")

MODULE_BLOB = (
    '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'
    'rb8BeOd/Og=='
)

TILE_BLOB = (
    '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'
    '+/TW/wCywNfC'
)

DASH_MARKER = "prepper-dns-unbound-v2"
V1_MARKER = "prepper-dns-unbound-v1"

DASH_BLOCK = (
    "\n# ===== prepper-dns-unbound-v2: /api/dns-unbound (BND-Raspy2 Pi-hole + Unbound, nur Anzeige auf /pi) =====\n"
    "try:\n"
    "    import dns_unbound as _dns_unbound_mod\n"
    "    _dns_unbound_mod.register(app)\n"
    "except Exception as _dns_unbound_exc:\n"
    "    try:\n"
    "        print(\"dns_unbound:\", type(_dns_unbound_exc).__name__, flush=True)\n"
    "    except Exception:\n"
    "        pass\n"
    "# ===== /prepper-dns-unbound-v2 =====\n\n"
)

MAIN_LINE = '\nif __name__ == "__main__":\n'


def _strip_block(txt, marker):
    """Entfernt einen vorhandenen Block '# ===== <marker>: ...' bis '# ===== /<marker> ====='."""
    start_tag = "# ===== " + marker + ":"
    end_tag = "# ===== /" + marker + " ====="
    n = 0
    while start_tag in txt:
        a = txt.find(start_tag)
        b = txt.find(end_tag, a)
        if b < 0:
            raise ValueError("dashboard.py: Block %s ohne Ende" % marker)
        b_end = b + len(end_tag)
        if txt[b_end:b_end + 1] == "\n":
            b_end += 1
        # vorangehende Leerzeilen des Blocks mit entfernen
        while a > 0 and txt[a - 1] == "\n" and a >= 2 and txt[a - 2] == "\n":
            a -= 1
        txt = txt[:a] + txt[b_end:]
        n += 1
        if n > 5:
            raise ValueError("dashboard.py: Block %s zu oft vorhanden" % marker)
    return txt, n


def _patch_dashboard(dtxt):
    """Gibt (neu_text_oder_None, hinweis) zurueck. None = bereits aktuell."""
    mains = [m.start() for m in re.finditer(r'(?m)^if __name__ == "__main__":\s*$', dtxt)]
    if len(mains) != 1:
        raise ValueError("dashboard.py: Hauptblock if __name__ == '__main__' %d mal gefunden (erwartet 1)" % len(mains))
    main_pos = mains[0]
    if DASH_MARKER in dtxt:
        pos = dtxt.find("# ===== " + DASH_MARKER + ":")
        if pos < 0 or "_dns_unbound_mod.register(app)" not in dtxt:
            raise ValueError("dashboard.py: Marker v2 unvollstaendig")
        if pos > main_pos:
            raise ValueError("dashboard.py: v2-Block steht hinter dem Hauptblock")
        if V1_MARKER + ":" in dtxt:
            cleaned, _n = _strip_block(dtxt, V1_MARKER)
            return cleaned, "v1-Rest entfernt"
        return None, "aktuell"
    work = dtxt
    note = "neu"
    if V1_MARKER in work:
        work, n = _strip_block(work, V1_MARKER)
        note = "v1-Block entfernt (%d)" % n
    if "/api/dns-unbound" in work:
        raise ValueError("dashboard.py: /api/dns-unbound existiert bereits ohne Marker")
    mains = [m.start() for m in re.finditer(r'(?m)^if __name__ == "__main__":\s*$', work)]
    if len(mains) != 1:
        raise ValueError("dashboard.py: Hauptblock nach Bereinigung nicht eindeutig")
    main_pos = mains[0]
    if not re.search(r"(?m)^app\s*=\s*Flask\(", work[:main_pos]):
        raise ValueError("dashboard.py: Flask-App nicht vor dem Hauptblock gefunden")
    new = work[:main_pos] + DASH_BLOCK + work[main_pos:]
    ins = new.find("# ===== " + DASH_MARKER + ":")
    new_main = [m.start() for m in re.finditer(r'(?m)^if __name__ == "__main__":\s*$', new)][0]
    if not ins < new_main:
        raise ValueError("dashboard.py: Einfuegeposition ungueltig")
    compile(new, "dashboard.py", "exec")
    return new, note


LP_ANCHOR = "Mesh: {{ mesh_host or '\u2013' }}:4403 \u00b7 Kiwix: :8080</div>\n</div>\n"


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _blob(b):
    return zlib.decompress(base64.b64decode("".join(b.split())))


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def plan(app_dir):
    todo = {}
    created = []
    module = _blob(MODULE_BLOB)
    tile = _blob(TILE_BLOB).decode("utf-8")
    compile(module, "dns_unbound.py", "exec")

    # dns_unbound.py
    mp = os.path.join(app_dir, "dns_unbound.py")
    if os.path.exists(mp):
        cur = _read(mp)
        if cur != module:
            if MARKER.encode() not in cur and b"prepper-dns-unbound-v3" not in cur:
                raise ValueError("dns_unbound.py existiert bereits mit fremdem Inhalt (sha16=%s)" % _sha(cur)[:16])
            todo["dns_unbound.py"] = module
    else:
        todo["dns_unbound.py"] = module
        created.append("dns_unbound.py")

    # dashboard.py
    dp = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dp):
        raise ValueError("Datei fehlt: dashboard.py")
    dtxt = _read(dp).decode("utf-8")
    if "prepper-dns-unbound-v2" not in dtxt or "_dns_unbound_mod.register(app)" not in dtxt:
        raise ValueError("dashboard.py: prepper-dns-unbound-v2 (Route /api/dns-unbound) fehlt")
    dm = [m.start() for m in re.finditer(r'(?m)^if __name__ == "__main__":\s*$', dtxt)]
    if len(dm) == 1 and dtxt.find("# ===== prepper-dns-unbound-v2:") > dm[0]:
        raise ValueError("dashboard.py: v2-Block steht hinter dem Hauptblock")

    # lage_pages.py: bestehenden dnsUnboundCard-Block (v1/v2) durch v3 ersetzen
    lp = os.path.join(app_dir, "lage_pages.py")
    if not os.path.isfile(lp):
        raise ValueError("Datei fehlt: lage_pages.py")
    ltxt = _read(lp).decode("utf-8")
    if "prepper-dns-unbound-v3" in ltxt:
        if 'id="dnsUnboundCard"' not in ltxt or 'id="duLearn1"' not in ltxt:
            raise ValueError("lage_pages.py: Marker v3 unvollstaendig")
    else:
        start_tag = '<div class="card" id="dnsUnboundCard">'
        if ltxt.count(start_tag) != 1:
            raise ValueError("lage_pages.py: dnsUnboundCard %d mal gefunden (erwartet 1, Basis prepper-dns-unbound-v2)" % ltxt.count(start_tag))
        a0 = ltxt.find(start_tag)
        ends = [e for e in ("<!-- prepper-dns-unbound-v1 -->", "<!-- prepper-dns-unbound-v2 -->") if ltxt.count(e) == 1]
        if len(ends) != 1:
            raise ValueError("lage_pages.py: Endmarker der DNS-Kachel nicht eindeutig")
        b0 = ltxt.find(ends[0], a0)
        if b0 < 0:
            raise ValueError("lage_pages.py: Endmarker liegt vor der DNS-Kachel")
        b0 += len(ends[0])
        if ltxt[b0:b0 + 1] == "\n":
            b0 += 1
        line_start = ltxt.rfind("\n", 0, a0) + 1
        new_l = ltxt[:line_start] + tile + ltxt[b0:]
        if new_l.count(start_tag) != 1 or "prepper-dns-unbound-v3" not in new_l:
            raise ValueError("lage_pages.py: Ersetzung fehlgeschlagen")
        todo["lage_pages.py"] = new_l.encode("utf-8")
    return todo, created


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
    marker_title = "DNS " + chr(38) + " Unbound"
    marker_title_esc = "DNS " + chr(38) + "amp; Unbound"
    if 'id="dnsUnboundCard"' not in pi or (marker_title not in pi and marker_title_esc not in pi):
        return False, "/pi ohne Kachel DNS und Unbound", results, True
    if 'id="dnsUnboundInit"' not in pi or "/api/dns-unbound" not in pi:
        return False, "/pi ohne DNS-Unbound-Skript", results, True
    if "prepper-dns-unbound-v3" not in pi or 'id="duLearn1"' not in pi:
        return False, "/pi ohne Lernstand-Zeile (v3)", results, True
    if 'id="dnsUnboundCard"' in bodies.get("/", ""):
        return False, "Kachel unerwartet auf /", results, False
    try:
        j = json.loads(bodies.get("/api/dns-unbound", ""))
    except Exception:
        return False, "/api/dns-unbound kein JSON", results, True
    if not isinstance(j, dict) or "ok" not in j or "reachable" not in j:
        return False, "/api/dns-unbound ohne ok/reachable", results, True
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


NAMES = ("dns_unbound.py", "lage_pages.py", "dashboard.py")


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        try:
            todo, created_names = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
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
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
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
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1
        ok, msg, results = _wait_and_verify(port, since_ts)
        tb = _journal_tracebacks(since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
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
