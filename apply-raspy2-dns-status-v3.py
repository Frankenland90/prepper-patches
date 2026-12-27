#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-raspy2-dns-status-v3.py  (Marker raspy2-dns-status-v3)

Aktualisiert auf BND-Raspy2 (192.168.178.3) den read-only JSON-Dienst
bnd-dns-status fuer die Kachel "DNS & UNBOUND" auf /pi von BND-Prepper:
  /usr/local/bin/bnd-dns-status.py  (v2 -> v3: Antwortzeit, Notfall-Puffer
  num.expired, Manipulationsschutz num.answer.secure, RAM, Log-Schutz /var/log)
und aktiviert in /etc/unbound/unbound.conf.d/pi-hole.conf
  extended-statistics: yes   (im server:-Block)
damit rrset.cache.count, msg.cache.count und num.answer.secure geliefert werden.
Unbound wird nur bei echter Aenderung und nur nach erfolgreichem
unbound-checkconf neu gestartet. Backups unter /var/backups/bnd-dns-status-v3-<zeit>.
Bei Fehler Rollback aller geaenderten Dateien. Idempotent.
Reine Python-3-Standardbibliothek.

Aufruf: sudo python3 apply-raspy2-dns-status-v3.py
"""
import base64
import datetime
import hashlib
import json
import os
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

PATCH_ID = "raspy2-dns-status-v3"
SCRIPT_PATH = os.environ.get("BND_DNS_SCRIPT", "/usr/local/bin/bnd-dns-status.py")
UNIT_PATH = os.environ.get("BND_DNS_UNIT", "/etc/systemd/system/bnd-dns-status.service")
CONF_PATH = os.environ.get("BND_DNS_UNBOUND_CONF", "/etc/unbound/unbound.conf.d/pi-hole.conf")
BACKUP_ROOT = os.environ.get("BND_DNS_BACKUP_ROOT", "/var/backups")
SERVICE = "bnd-dns-status"
UNBOUND_SERVICE = "unbound"
SKIP_SYSTEMD = os.environ.get("BND_DNS_SKIP_SYSTEMD", "0") == "1"
UNBOUND_CHECKCONF = os.environ.get("BND_DNS_CHECKCONF", "unbound-checkconf")
try:
    PORT = int(os.environ.get("BND_DNS_PORT", "8765"))
except Exception:
    PORT = 8765

BASE_SHA16 = ("df9e5a7c777fe23a",)

SCRIPT_BLOB = (
    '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'
)

REQUIRED = ("ok", "host", "ts", "unbound", "pihole", "gravity", "system", "sparkline",
            "total_cache_hit_pct", "pihole_cache_hit_pct", "pihole_cached_1h", "answered_1h",
            "forwarded_1h", "unbound_prefetch", "unbound_cache_mem_mb", "unbound_cache_entries")


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _script_bytes():
    return zlib.decompress(base64.b64decode("".join(SCRIPT_BLOB.split())))


def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except Exception:
        return None


def _atomic_write(path, data, mode, keep_owner_from=None):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        try:
            if keep_owner_from and os.path.exists(keep_owner_from):
                st = os.stat(keep_owner_from)
                os.chown(tmp, st.st_uid, st.st_gid)
            else:
                os.chown(tmp, 0, 0)
        except Exception:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None


def _journal_tail(unit, since_ts, lines=10):
    try:
        r = _run(["journalctl", "-u", unit, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "60"], timeout=10)
        raw = (r.stdout or "").splitlines() if r is not None else []
        cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
        return chr(10).join(cleaned[-lines:])
    except Exception:
        return ""


def _svc_state(name=SERVICE):
    r = _run(["systemctl", "is-active", name], timeout=5)
    try:
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _http_get(url, timeout=5):
    req = urllib.request.Request(url, headers={"User-Agent": "bnd-dns-apply/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _verify(timeout_s=40.0):
    deadline = time.time() + timeout_s
    last = "keine Antwort"
    info = {}
    while True:
        try:
            code, body = _http_get("http://127.0.0.1:%d/status.json" % PORT)
            if code != 200:
                last = "HTTP %s auf /status.json" % code
            else:
                data = json.loads(body.decode("utf-8"))
                missing = [k for k in REQUIRED if k not in data]
                ub = data.get("unbound") or {}
                sy = data.get("system") or {}
                if missing:
                    last = "Pflichtfelder fehlen: %s" % ",".join(missing)
                elif data.get("version") != PATCH_ID:
                    last = "Version %s statt %s" % (data.get("version"), PATCH_ID)
                elif "recursion_time_ms" not in ub or "answer_secure" not in ub or "ram_pct" not in sy:
                    last = "neue v3-Felder fehlen"
                elif not isinstance(data.get("sparkline"), list):
                    last = "sparkline ist keine Liste"
                else:
                    hcode, _hb = _http_get("http://127.0.0.1:%d/health" % PORT)
                    if hcode != 200:
                        last = "HTTP %s auf /health" % hcode
                    else:
                        info = {
                            "unbound": ub.get("state"),
                            "pihole": (data.get("pihole") or {}).get("state"),
                            "cache_entries": ub.get("cache_entries"),
                            "recursion_time_ms": ub.get("recursion_time_ms"),
                            "expired": ub.get("expired"),
                            "answer_secure": ub.get("answer_secure"),
                            "ram_pct": sy.get("ram_pct"),
                            "log2ram_pct": sy.get("log2ram_pct"),
                        }
                        return True, "OK", info
        except Exception as exc:
            last = "%s: %s" % (type(exc).__name__, exc)
        if time.time() >= deadline:
            return False, last, info
        time.sleep(2.0)


_EXT_RE = re.compile(r"^(\s*)(#\s*)?extended-statistics\s*:\s*(\"[^\"]*\"|'[^']*'|\S+)?\s*(#.*)?$")
_CLAUSE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9-]*)\s*:\s*(#.*)?$")


def patch_unbound_conf(text):
    """Setzt extended-statistics: yes im server:-Block. -> (neuer_text, hinweis)."""
    lines = text.split("\n")
    # vorhandene Zeilen suchen
    active_yes = []
    others = []
    for i, ln in enumerate(lines):
        m = _EXT_RE.match(ln)
        if not m:
            continue
        commented = bool(m.group(2))
        val = (m.group(3) or "").strip("\"'").lower()
        if not commented and val == "yes":
            active_yes.append(i)
        else:
            others.append(i)
    if active_yes and not others:
        return text, "bereits yes"
    if active_yes and others:
        # aktive yes-Zeile vorhanden; zusaetzliche auskommentierte/abweichende Zeilen egal
        return text, "bereits yes"
    if others:
        i = others[0]
        m = _EXT_RE.match(lines[i])
        indent = m.group(1) or "    "
        lines[i] = indent + "extended-statistics: yes"
        for j in reversed(others[1:]):
            if lines[j].lstrip().startswith("#"):
                del lines[j]
        return "\n".join(lines), "gesetzt (vorhandene Zeile ersetzt)"
    # keine Zeile vorhanden: in server:-Block einfuegen
    srv = None
    for i, ln in enumerate(lines):
        if re.match(r"^server\s*:\s*(#.*)?$", ln):
            srv = i
            break
    if srv is None:
        prefix = "server:\n    extended-statistics: yes\n"
        return prefix + text, "gesetzt (server:-Block angelegt)"
    indent = "    "
    for j in range(srv + 1, len(lines)):
        ln = lines[j]
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        if _CLAUSE_RE.match(ln) and not ln[:1].isspace():
            break
        mi = re.match(r"^(\s+)\S", ln)
        if mi:
            indent = mi.group(1)
            break
    lines.insert(srv + 1, indent + "extended-statistics: yes")
    return "\n".join(lines), "gesetzt (eingefuegt)"


def _checkconf():
    r = _run([UNBOUND_CHECKCONF, CONF_PATH] if os.environ.get("BND_DNS_CHECKCONF_WITH_FILE") else [UNBOUND_CHECKCONF], timeout=30)
    if r is None:
        return False, "unbound-checkconf nicht ausfuehrbar"
    if r.returncode != 0:
        return False, ((r.stdout or "") + (r.stderr or "")).strip()[:400]
    return True, "ok"


def _rollback(backup_dir, state):
    try:
        if state.get("script_changed"):
            b = os.path.join(backup_dir, "bnd-dns-status.py")
            if state.get("script_existed") and os.path.isfile(b):
                shutil.copy2(b, SCRIPT_PATH)
            elif not state.get("script_existed") and os.path.exists(SCRIPT_PATH):
                os.unlink(SCRIPT_PATH)
        if state.get("conf_changed"):
            b = os.path.join(backup_dir, "pi-hole.conf")
            if os.path.isfile(b):
                shutil.copy2(b, CONF_PATH)
                if not SKIP_SYSTEMD and state.get("unbound_restarted"):
                    _run(["systemctl", "restart", UNBOUND_SERVICE], timeout=60)
        if not SKIP_SYSTEMD and state.get("script_changed"):
            if state.get("was_active"):
                _run(["systemctl", "restart", SERVICE], timeout=60)
            else:
                _run(["systemctl", "stop", SERVICE], timeout=30)
        print("Rollback ausgefuehrt (Backup %s)" % backup_dir, file=sys.stderr)
    except Exception as exc:
        print("Rollback-Warnung: %s" % exc, file=sys.stderr)


def main():
    try:
        if os.geteuid() != 0 and not os.environ.get("BND_DNS_ALLOW_NONROOT"):
            print("FEHLER: bitte mit sudo starten", file=sys.stderr)
            return 2
        script = _script_bytes()
        try:
            with tempfile.TemporaryDirectory(prefix="bnd-dns-") as td:
                tp = os.path.join(td, "bnd-dns-status.py")
                with open(tp, "wb") as fh:
                    fh.write(script)
                r = _run([sys.executable, "-m", "py_compile", tp])
                if r is None or r.returncode != 0:
                    print("ABBRUCH (py_compile): %s" % (r.stderr.strip() if r else "?"), file=sys.stderr)
                    return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1
        target_sha = _sha(script)
        cur_script = _read(SCRIPT_PATH)
        if cur_script is not None and cur_script != script:
            cur16 = _sha(cur_script)[:16]
            if cur16 not in BASE_SHA16 and b"raspy2-dns-status-v3" not in cur_script:
                print("ABBRUCH (Fremdstand): bnd-dns-status.py sha16=%s, erwartet %s (nichts geaendert)" % (
                    cur16, " oder ".join(BASE_SHA16)), file=sys.stderr)
                return 1
        ch_script = cur_script != script

        cur_conf = _read(CONF_PATH)
        new_conf = None
        conf_note = "unveraendert"
        if cur_conf is None:
            print("ABBRUCH: %s nicht gefunden (nichts geaendert)" % CONF_PATH, file=sys.stderr)
            return 1
        try:
            ctxt = cur_conf.decode("utf-8")
            ntxt, conf_note = patch_unbound_conf(ctxt)
            new_conf = ntxt.encode("utf-8")
        except Exception as exc:
            print("ABBRUCH: Unbound-Konfiguration nicht lesbar (%s)" % type(exc).__name__, file=sys.stderr)
            return 1
        ch_conf = new_conf != cur_conf

        was_active = _svc_state() == "active" if not SKIP_SYSTEMD else False
        if not ch_script and not ch_conf:
            if SKIP_SYSTEMD:
                print("OK %s: changes=script:0,unbound_conf:0 (bereits aktuell), extended-statistics=%s" % (PATCH_ID, conf_note))
                return 0
            ok, msg, info = _verify(timeout_s=6.0)
            if ok and was_active:
                print("OK %s: changes=script:0,unbound_conf:0 (bereits aktuell), dienst=%s, extended-statistics=%s, "
                      "cache_entries=%s, recursion_time_ms=%s, expired=%s, answer_secure=%s, ram_pct=%s, log2ram_pct=%s" % (
                          PATCH_ID, _svc_state(), conf_note, info.get("cache_entries"), info.get("recursion_time_ms"),
                          info.get("expired"), info.get("answer_secure"), info.get("ram_pct"), info.get("log2ram_pct")))
                return 0

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "bnd-dns-status-v3-%s" % ts_str)
        os.makedirs(backup_dir, exist_ok=True)
        if cur_script is not None:
            shutil.copy2(SCRIPT_PATH, os.path.join(backup_dir, "bnd-dns-status.py"))
        shutil.copy2(CONF_PATH, os.path.join(backup_dir, "pi-hole.conf"))
        state = {"script_changed": False, "script_existed": cur_script is not None, "conf_changed": False,
                 "unbound_restarted": False, "was_active": was_active}
        since_ts = time.time() - 1.0

        if ch_conf:
            try:
                mode = os.stat(CONF_PATH).st_mode & 0o777
                _atomic_write(CONF_PATH, new_conf, mode, keep_owner_from=os.path.join(backup_dir, "pi-hole.conf"))
                state["conf_changed"] = True
            except Exception as exc:
                print("FEHLER beim Schreiben der Unbound-Konfiguration (%s) - starte Rollback" % exc, file=sys.stderr)
                _rollback(backup_dir, state)
                return 1
            okc, msgc = _checkconf()
            if not okc:
                print("FEHLER unbound-checkconf (%s) - starte Rollback" % msgc, file=sys.stderr)
                _rollback(backup_dir, state)
                return 1
            if not SKIP_SYSTEMD:
                state["unbound_restarted"] = True
                r = _run(["systemctl", "restart", UNBOUND_SERVICE], timeout=60)
                time.sleep(2.0)
                if r is None or r.returncode != 0 or _svc_state(UNBOUND_SERVICE) != "active":
                    print("FEHLER Neustart unbound - starte Rollback", file=sys.stderr)
                    tail = _journal_tail(UNBOUND_SERVICE, since_ts)
                    if tail:
                        print(tail, file=sys.stderr)
                    _rollback(backup_dir, state)
                    return 1

        if ch_script:
            try:
                mode = (os.stat(SCRIPT_PATH).st_mode & 0o777) if os.path.exists(SCRIPT_PATH) else 0o755
                _atomic_write(SCRIPT_PATH, script, mode | 0o111)
                state["script_changed"] = True
                r = _run([sys.executable, "-m", "py_compile", SCRIPT_PATH])
                if r is None or r.returncode != 0:
                    raise RuntimeError("py_compile der installierten Datei fehlgeschlagen")
            except Exception as exc:
                print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
                _rollback(backup_dir, state)
                return 1

        changes = "script:%d,unbound_conf:%d" % (1 if ch_script else 0, 1 if ch_conf else 0)
        if SKIP_SYSTEMD:
            print("OK %s: skip_systemd=1, changes=%s, extended-statistics=%s, backup=%s" % (PATCH_ID, changes, conf_note, backup_dir))
            return 0
        try:
            r = _run(["systemctl", "restart", SERVICE], timeout=60)
            if r is None or r.returncode != 0:
                raise RuntimeError("systemctl restart %s fehlgeschlagen" % SERVICE)
        except Exception as exc:
            print("FEHLER Start (%s) - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(SERVICE, since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, state)
            return 1
        ok, msg, info = _verify()
        st = _svc_state()
        if not ok or st != "active":
            print("FEHLER Healthcheck (%s, dienst=%s) - starte Rollback" % (msg, st), file=sys.stderr)
            tail = _journal_tail(SERVICE, since_ts)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, state)
            return 1
        print("OK %s: port=%d, dienst=%s:%s, http=/status.json:200,/health:200, unbound=%s, pihole=%s, "
              "cache_entries=%s, recursion_time_ms=%s, expired=%s, answer_secure=%s, ram_pct=%s, log2ram_pct=%s, "
              "extended-statistics=%s, changes=%s, ziel=%s, backup=%s" % (
                  PATCH_ID, PORT, SERVICE, st, info.get("unbound"), info.get("pihole"),
                  info.get("cache_entries"), info.get("recursion_time_ms"), info.get("expired"),
                  info.get("answer_secure"), info.get("ram_pct"), info.get("log2ram_pct"),
                  conf_note, changes, target_sha[:16], backup_dir))
        if info.get("cache_entries") is None or info.get("answer_secure") is None:
            print("HINWEIS: cache_entries/answer_secure noch leer - Unbound liefert diese Werte erst mit extended-statistics: yes (nach Neustart von unbound)")
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
