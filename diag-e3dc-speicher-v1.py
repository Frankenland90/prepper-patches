#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only Diagnose nach Rollback von e3dc-speicher-v1.
Aendert keine Datei, startet keinen Dienst, sendet nichts nach aussen.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

APP = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH = "prepper-dashboard.service"


def sha16(path):
    try:
        p = Path(path)
        if not p.is_file():
            return "fehlt"
        h = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        return "%s/%d" % (h, p.stat().st_size)
    except Exception as exc:
        return "fehler:%s" % type(exc).__name__


def port():
    try:
        cfg = APP / "config.py"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", txt, re.M)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 65535 and val not in (8000, 8080):
                    return val, "config.py"
    except Exception:
        pass
    return 5000, "default"


def run(args, timeout=20):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return 99, type(exc).__name__


def fetch(url):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return {
                "status": resp.getcode(),
                "final": resp.geturl(),
                "ctype": resp.headers.get("Content-Type"),
                "cenc": resp.headers.get("Content-Encoding"),
                "raw": raw,
                "err": None,
            }
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return {
            "status": exc.code,
            "final": url,
            "ctype": exc.headers.get("Content-Type") if exc.headers else None,
            "cenc": exc.headers.get("Content-Encoding") if exc.headers else None,
            "raw": raw,
            "err": "HTTPError",
        }
    except Exception as exc:
        return {"status": None, "final": url, "ctype": None, "cenc": None, "raw": b"", "err": "%s:%s" % (type(exc).__name__, str(exc)[:120])}


def snippet_ids(text):
    ids = re.findall(r"\bid\s*=\s*[\"']([^\"']+)[\"']", text)
    interesting = [i for i in ids if re.search(r"usv|e3dc|outage|sbLoad|card", i, re.I)]
    return ids, interesting


def main():
    try:
        print("DIAG e3dc-speicher-v1 read-only")
        for name in ("dashboard.py", "zusatzinfo.py", "lage_pages.py", "e3dc_modbus.py"):
            print("file %s %s" % (name, sha16(APP / name)))
        print("file fullcheck.sh %s" % sha16(FULLCHECK))
        print("expect base dashboard 8a8275750c5afdeb patched df3c233fb25b6918")
        print("expect base zusatzinfo 8238b4638d2120d1 patched dd1a42ee3c8fe62c")
        print("expect live lage_pages f01e3de56f415e5d/259793")

        lage = APP / "lage_pages.py"
        if lage.is_file():
            src = lage.read_text(encoding="utf-8", errors="replace")
            print("lage_pages usvCard=%d id_dq=%d id_sq=%d" % (
                src.count("usvCard"),
                src.count('id="usvCard"'),
                src.count("id='usvCard'"),
            ))
            m = re.search(r"<div\b[^>]*usvCard[^>]*>", src)
            print("lage_pages usv div: %s" % (m.group(0)[:180] if m else "kein div mit usvCard"))
        dash = APP / "dashboard.py"
        if dash.is_file():
            ds = dash.read_text(encoding="utf-8", errors="replace")
            print("dashboard e3dcSpeicher=%d import_e3dc=%d" % (ds.count("e3dcSpeicher"), ds.count("import e3dc_modbus")))

        p, srcp = port()
        print("port %d quelle %s" % (p, srcp))
        code, out = run(["systemctl", "is-active", DASH])
        print("service %s" % out.strip().replace("\n", " "))

        if BACKUP.is_dir():
            names = sorted([x.name for x in BACKUP.iterdir() if x.name.startswith("e3dc-speicher")])
            print("backups %s" % (",".join(names[-6:]) if names else "keine"))
            if names:
                last = BACKUP / names[-1]
                if last.is_dir():
                    for f in sorted(last.iterdir()):
                        print("backupfile %s %s" % (f.name, sha16(f)))
        else:
            print("backups ordner fehlt")

        base = "http://127.0.0.1:%d" % p
        for ep in ("/lokale-energie", "/lokal", "/api/e3dc", "/api/sysboot/status"):
            info = fetch(base + ep)
            raw = info["raw"] or b""
            text = raw.decode("utf-8", errors="replace")
            print("GET %s status=%s err=%s len=%d ctype=%s cenc=%s final=%s" % (
                ep, info["status"], info["err"], len(raw), info["ctype"], info["cenc"], info["final"]))
            if ep in ("/lokale-energie", "/lokal"):
                print("  marker e3dcCard=%d usvCard=%d id_usv_dq=%d id_usv_sq=%d sbLoading=%d startet=%d" % (
                    text.count("e3dcCard"),
                    text.count("usvCard"),
                    text.count('id="usvCard"'),
                    text.count("id='usvCard'"),
                    text.count("sbLoading"),
                    text.count("Dashboard startet"),
                ))
                ids, interesting = snippet_ids(text)
                print("  ids=%d nah=%s" % (len(ids), ",".join(interesting[:30])))
                i = text.find("usv")
                if i < 0:
                    i = text.find("outageChart")
                if i >= 0:
                    frag = re.sub(r"\s+", " ", text[max(0, i - 80): i + 120])
                    print("  snippet %s" % frag[:220])
                else:
                    frag = re.sub(r"\s+", " ", text[:180])
                    print("  anfang %s" % frag[:180])
            elif ep == "/api/e3dc":
                print("  body %s" % re.sub(r"\s+", " ", text[:160]))
            elif ep == "/api/sysboot/status":
                try:
                    j = json.loads(text)
                    print("  loading=%s up_s=%s first_update_s=%s" % (j.get("loading"), j.get("up_s"), j.get("first_update_s")))
                except Exception:
                    print("  body %s" % re.sub(r"\s+", " ", text[:160]))

        code, out = run(["journalctl", "-u", DASH, "-n", "80", "--no-pager", "-o", "cat"], timeout=25)
        lines = [ln for ln in out.splitlines() if re.search(r"e3dc|Error|Traceback|sysBoot|Rollback", ln, re.I)]
        print("journal treffer %d rc=%d" % (len(lines), code))
        for ln in lines[-20:]:
            safe = re.sub(r"(token|password|secret|serial)\S*", "[x]", ln, flags=re.I)
            print("  j %s" % safe[:200])
        print("DIAG ende")
        return 0
    except Exception as exc:
        print("DIAG FEHLER %s: %s" % (type(exc).__name__, exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
