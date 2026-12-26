#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-prepper-dns-unbound-v2.py  (Marker prepper-dns-unbound-v2)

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

Aufruf: sudo python3 apply-prepper-dns-unbound-v2.py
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

PATCH_ID = "prepper-dns-unbound-v2"
MARKER = "prepper-dns-unbound-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
ENDPOINTS = ("/", "/pi", "/api/dns-unbound")

MODULE_BLOB = (
    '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'
    '7KbzbOnA92nTa06X2N7/ACmxXwI='
)

TILE_BLOB = (
    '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'
    'TrZsm+ivjnZl9+w5HEvt4aP/Ai+gVSI='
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
            if MARKER.encode() not in cur:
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
    new_d, _note = _patch_dashboard(dtxt)
    if new_d is not None:
        todo["dashboard.py"] = new_d.encode("utf-8")

    # lage_pages.py
    lp = os.path.join(app_dir, "lage_pages.py")
    if not os.path.isfile(lp):
        raise ValueError("Datei fehlt: lage_pages.py")
    ltxt = _read(lp).decode("utf-8")
    if MARKER in ltxt or V1_MARKER in ltxt:
        if 'id="dnsUnboundCard"' not in ltxt or 'id="dnsUnboundInit"' not in ltxt:
            raise ValueError("lage_pages.py: Marker unvollstaendig")
    else:
        if 'id="dnsUnboundCard"' in ltxt:
            raise ValueError("lage_pages.py: dnsUnboundCard existiert bereits ohne Marker")
        n = ltxt.count(LP_ANCHOR)
        if n != 1:
            raise ValueError("lage_pages.py: Anker 'Dienste/Kiwix' %d mal gefunden (erwartet 1)" % n)
        start = ltxt.find("def page_pi(")
        end = ltxt.find("\ndef ", start + 1) if start >= 0 else -1
        pos = ltxt.find(LP_ANCHOR)
        if start < 0 or not (start < pos and (end < 0 or pos < end)):
            raise ValueError("lage_pages.py: Anker liegt nicht in page_pi")
        ins = pos + len(LP_ANCHOR)
        todo["lage_pages.py"] = (ltxt[:ins] + tile + ltxt[ins:]).encode("utf-8")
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


NAMES = ("dns_unbound.py", "dashboard.py", "lage_pages.py")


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
