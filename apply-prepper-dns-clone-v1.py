#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-prepper-dns-clone-v1.py  (Marker prepper-dns-unbound-v7 / prepper-dns-clone-v1)

Schritt 3 Notfall-Klon USB-SD fuer BND-Raspy2, Anzeige auf BND-Prepper /pi:
- dns_unbound.py v7: bestehende /api/dns-unbound-Logik unveraendert; neu
  GET /api/dns-clone/status und POST /api/dns-clone/start (registriert ueber
  das vorhandene dns_unbound.register(app), dashboard.py bleibt unberuehrt).
- lage_pages.py: DNS-Kachel rein marker-basiert ersetzt (zwischen
  <div class="card" id="dnsUnboundCard"> und dem Endmarker v1..v7), neuer
  Endmarker prepper-dns-unbound-v7. Neue klappbare Sektion
  "Notfall-Klon und Boot-Sicherung (USB-SD)" unter "Zusatzinfos".
- zusatzinfo.py bleibt unberuehrt (Regel pi.dns existiert bereits).
- Clone-Token: /etc/prepper-dashboard/raspy2_clone.token (0600, Besitzer wie
  dashboard.py). Wird nie ausgegeben, nie geloggt.
Kein Pushover. Backup, py_compile, Neustart prepper-dashboard, Healthcheck
/, /pi, /api/dns-unbound, /api/dns-clone/status bis 90 s. Bei Fehler Rollback
der geaenderten Dateien. Idempotent.

Aufruf: sudo python3 apply-prepper-dns-clone-v1.py
"""
import base64
import datetime
import getpass
import hashlib
import json
import os
import pwd
import re
import shutil
import stat as statmod
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

PATCH_ID = "prepper-dns-clone-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
TOKEN_FILE = os.environ.get("PREPPER_CLONE_TOKEN_FILE", "/etc/prepper-dashboard/raspy2_clone.token")
SKIP_TOKEN_PROMPT = os.environ.get("PREPPER_SKIP_TOKEN_PROMPT", "0") == "1"
ENDPOINTS = ("/", "/pi", "/api/dns-unbound", "/api/dns-clone/status")

MODULE_BLOB = (
    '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'
    '1ZK3PvXq2Mr5L01Pxd8='
)
TILE_BLOB = (
    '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'
    '9kspt3o9VoVKdSFs7/Iu6/Ue/Oz/ACwEYsQ='
)

DNS_V6_SHA16 = "f3205d013122be4c"
DNS_V5_SHA16 = "492dfb87a4e2cf13"
TILE_START = '<div class="card" id="dnsUnboundCard">'
TILE_END_NEW = "<!-- prepper-dns-unbound-v7 -->"
TILE_ENDS = ("<!-- prepper-dns-unbound-v1 -->", "<!-- prepper-dns-unbound-v2 -->",
             "<!-- prepper-dns-unbound-v3 -->", "<!-- prepper-dns-unbound-v4 -->",
             "<!-- prepper-dns-unbound-v5 -->", "<!-- prepper-dns-unbound-v6 -->",
             "<!-- prepper-dns-unbound-v7 -->")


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
    if new_l.count(TILE_START) != 1 or new_l.count(TILE_END_NEW) != 1:
        raise ValueError("lage_pages.py: Ersetzung fehlgeschlagen")
    return new_l


def plan(app_dir):
    todo = {}
    module = _blob(MODULE_BLOB)
    tile = _blob(TILE_BLOB).decode("utf-8")
    compile(module, "dns_unbound.py", "exec")

    mp = os.path.join(app_dir, "dns_unbound.py")
    if not os.path.isfile(mp):
        raise ValueError("Datei fehlt: dns_unbound.py")
    cur = _read(mp)
    if cur != module:
        s16 = _sha(cur)[:16]
        if s16 not in (DNS_V6_SHA16, DNS_V5_SHA16):
            raise ValueError("dns_unbound.py Fremdstand sha16=%s (erwartet v6 %s oder v5 %s)" % (s16, DNS_V6_SHA16, DNS_V5_SHA16))
        todo["dns_unbound.py"] = module

    dp = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dp):
        raise ValueError("Datei fehlt: dashboard.py")
    dtxt = _read(dp).decode("utf-8")
    if "_dns_unbound_mod.register(app)" not in dtxt:
        raise ValueError("dashboard.py: dns_unbound.register(app) fehlt")

    lp = os.path.join(app_dir, "lage_pages.py")
    if not os.path.isfile(lp):
        raise ValueError("Datei fehlt: lage_pages.py")
    ltxt = _read(lp).decode("utf-8")
    if TILE_END_NEW in ltxt:
        if ltxt.count(TILE_START) != 1 or ltxt.count(TILE_END_NEW) != 1 or 'id="duCloneSec"' not in ltxt:
            raise ValueError("lage_pages.py: Marker v7 unvollstaendig")
        a0 = ltxt.rfind("\n", 0, ltxt.find(TILE_START)) + 1
        b0 = ltxt.find(TILE_END_NEW) + len(TILE_END_NEW)
        if ltxt[b0:b0 + 1] == "\n":
            b0 += 1
        if ltxt[a0:b0] != tile:
            todo["lage_pages.py"] = (ltxt[:a0] + tile + ltxt[b0:]).encode("utf-8")
    else:
        todo["lage_pages.py"] = _patch_lage(ltxt, tile).encode("utf-8")

    zp = os.path.join(app_dir, "zusatzinfo.py")
    if not os.path.isfile(zp):
        raise ValueError("Datei fehlt: zusatzinfo.py")
    if '"pi.dns"' not in _read(zp).decode("utf-8"):
        raise ValueError("zusatzinfo.py: Regel pi.dns fehlt (erst prepper-dns-unbound-v6 einspielen)")
    return todo


def _owner_ids(app_dir):
    """Besitzer wie dashboard.py (Dienst-User), Fallback fmg."""
    try:
        st = os.stat(os.path.join(app_dir, "dashboard.py"))
        if st.st_uid != 0:
            return st.st_uid, st.st_gid
    except Exception:
        pass
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _token_state():
    try:
        if not os.path.isfile(TOKEN_FILE):
            return "fehlt(noch_hinterlegen)"
        mode = statmod.S_IMODE(os.stat(TOKEN_FILE).st_mode)
        with open(TOKEN_FILE, "r", encoding="utf-8") as fh:
            ok = len(fh.read().strip()) >= 16
        if not ok:
            return "ungueltig(zu_kurz)"
        return "vorhanden(%04o)" % mode
    except Exception:
        return "unlesbar"


def _store_token(tok, app_dir):
    d = os.path.dirname(TOKEN_FILE)
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o755, exist_ok=True)
    uid, gid = _owner_ids(app_dir)
    _atomic_write(TOKEN_FILE, (tok + "\n").encode("utf-8"), mode=0o600, uid=uid, gid=gid)
    os.chmod(TOKEN_FILE, 0o600)
    if uid is not None and gid is not None and os.geteuid() == 0:
        os.chown(TOKEN_FILE, uid, gid)


def handle_token(app_dir):
    """Legt das Token nur an, wenn es fehlt und interaktiv eingegeben wird. Gibt nie das Token aus."""
    try:
        if os.path.exists(TOKEN_FILE):
            try:
                if statmod.S_IMODE(os.stat(TOKEN_FILE).st_mode) != 0o600 and os.geteuid() == 0:
                    os.chmod(TOKEN_FILE, 0o600)
            except Exception:
                pass
            return _token_state()
        if SKIP_TOKEN_PROMPT:
            return "fehlt(noch_hinterlegen)"
        try:
            interactive = sys.stdin.isatty()
        except Exception:
            interactive = False
        if not interactive:
            return "fehlt(noch_hinterlegen)"
        try:
            tok = getpass.getpass("Raspy2 Clone-Token einfuegen (Enter zum Ueberspringen): ")
        except Exception:
            return "fehlt(noch_hinterlegen)"
        tok = (tok or "").strip()
        if not tok:
            return "fehlt(noch_hinterlegen)"
        if len(tok) < 16 or any(c.isspace() for c in tok):
            print("Hinweis: Eingabe zu kurz oder mit Leerzeichen - Token nicht gespeichert.", file=sys.stderr)
            return "fehlt(noch_hinterlegen)"
        _store_token(tok, app_dir)
        tok = ""
        return "gespeichert(0600)"
    except Exception as exc:
        print("Hinweis: Token-Ablage nicht moeglich (%s)" % type(exc).__name__, file=sys.stderr)
        return _token_state()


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
    if _is_boot_hint(bodies.get("/pi", "")) and 'id="dnsUnboundCard"' not in bodies.get("/pi", ""):
        return False, "/pi zeigt noch den sysBoot-Ladehinweis", results, True
    pi = bodies.get("/pi", "")
    marker_title = "DNS " + chr(38) + " UNBOUND"
    marker_title_esc = "DNS " + chr(38) + "amp; UNBOUND"
    if 'id="dnsUnboundCard"' not in pi or (marker_title not in pi and marker_title_esc not in pi):
        return False, "/pi ohne Kachel DNS und Unbound", results, True
    if 'id="dnsUnboundInit"' not in pi or "/api/dns-unbound" not in pi:
        return False, "/pi ohne DNS-Unbound-Skript", results, True
    if "prepper-dns-unbound-v7" not in pi or 'id="duCloneSec"' not in pi or 'id="dnsCloneInit"' not in pi:
        return False, "/pi ohne Klon-Sektion v7", results, True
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
    if "recursion_time_trend" not in j or "prefetch" not in j or "pihole_uptime_sec" not in j:
        return False, "/api/dns-unbound ohne Trend-Felder oder pihole_uptime_sec", results, True
    try:
        c = json.loads(bodies.get("/api/dns-clone/status", ""))
    except Exception:
        return False, "/api/dns-clone/status kein JSON", results, True
    if not isinstance(c, dict) or "reachable" not in c or "token_configured" not in c:
        return False, "/api/dns-clone/status ohne reachable/token_configured", results, True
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




NAMES = ("dns_unbound.py", "lage_pages.py")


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
            todo = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdstand): %s (nichts geaendert)" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2
        port = _read_port(app_dir)
        token_txt = handle_token(app_dir)
        if not todo:
            print("OK %s: port=%d, token=%s, changes=%s (bereits aktuell)" % (
                PATCH_ID, port, token_txt, ",".join("%s:0" % n.split(".")[0] for n in NAMES)))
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
        uid, gid = _owner_ids(app_dir)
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
            print("OK %s: port=%d, skip_systemd=1, token=%s, changes=%s, backup=%s" % (PATCH_ID, port, token_txt, changes, backup_dir))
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
        clone_txt = ""
        try:
            _c, body = _http_get("http://127.0.0.1:%d/api/dns-clone/status" % port, timeout=10)
            cj = json.loads(body)
            clone_txt = ", raspy2=%s, boot_source=%s, usb_present=%s, clone_state=%s" % (
                "erreichbar" if cj.get("reachable") else "ohne_klon_api", cj.get("boot_source"),
                cj.get("usb_present"), cj.get("state"))
        except Exception:
            clone_txt = ""
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, token=%s%s, changes=%s, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, _svc_state(), http_txt, tb, token_txt, clone_txt, changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
