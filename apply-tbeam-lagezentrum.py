#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-tbeam-lagezentrum.py (tbeam-qrg-100)

Stellt den T-Beam (rdz_ttgo_sonde) vom BND-Prepper aus auf das 7-Tage-verifizierte
Kalchreuth-Lagezentrum-Setup um. Nur Python-Stdlib.
- Backup von qrg.txt + config.txt nach /home/fmg/prepper-patch-backups/
- config.txt: nur norx_timeout=12, dispsaver=602, spectrum=-1 (Rest 1:1)
- qrg.txt: 10 aktive + 6 zuschaltbare Kanaele
- Upload per POST /file (multipart, Feld data, wie scripts/ttgoconfig), nur bei Aenderung
- Verifikation per GET, bei Fehler Rollback beider Dateien

  python3 /tmp/apply-tbeam-lagezentrum.py --selftest
  python3 /tmp/apply-tbeam-lagezentrum.py [--host 192.168.178.102]
"""
import argparse
import os
import py_compile
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
import uuid

MARKER = "tbeam-qrg-100"
DEFAULT_HOST = "192.168.178.102"
BACKUP_DIR = "/home/fmg/prepper-patch-backups"
TIMEOUT_S = 10
CFG_SET = (("norx_timeout", "12"), ("dispsaver", "602"), ("spectrum", "-1"))
CFG_REQ = ("cm.active=1", "cm.host=192.168.178.99")

QRG_TXT = """# Kalchreuth Lagezentrum (49.5578 N, 11.1550 E) - Stand 19.12.2026 (SondeHub v2)
# Typ: 4=RS41, D=DFM, M=M10/M20 | + aktiv, - bereit zum Zuschalten
402.700 4 + Kuemmersbruck_Idar
402.300 4 + Meiningen_Muenchen
404.500 4 + Stuttgart
402.500 4 + Altenstadt
402.900 4 + Hohenpeissenberg
404.200 4 + Prag_00_12Z
401.100 4 + Prag_06Z
404.100 4 + Innsbruck
403.400 4 + Linz
403.500 4 + Payerne_Wien_RS41
405.300 4 - Essen
405.100 4 - Lindenberg
405.700 4 - Bergen_Hohne
402.100 4 - Prostejov
403.500 M - Wien_12Z_M20
401.000 M - Frankreich_M10
# end
"""
AKTIV = ("Kuemmersbruck_Idar", "Meiningen_Muenchen", "Stuttgart", "Altenstadt", "Hohenpeissenberg",
         "Prag_00_12Z", "Prag_06Z", "Innsbruck", "Linz", "Payerne_Wien_RS41")
BEREIT = ("Essen", "Lindenberg", "Bergen_Hohne", "Prostejov", "Wien_12Z_M20", "Frankreich_M10")


def get_file(base, name):
    with urllib.request.urlopen("%s/file/%s" % (base, name), timeout=TIMEOUT_S) as r:
        if r.status != 200:
            raise RuntimeError("GET %s HTTP %d" % (name, r.status))
        data = r.read(200000)
    if not data:
        raise RuntimeError("GET %s leer" % name)
    return data.decode("utf-8", errors="replace")


def put_file(base, name, content):
    bnd = "----tbeam" + uuid.uuid4().hex
    body = ("--%s\r\nContent-Disposition: form-data; name=\"data\"; filename=\"%s\"\r\n"
            "Content-Type: text/plain\r\n\r\n" % (bnd, name)).encode("utf-8")
    body += content.encode("utf-8") + ("\r\n--%s--\r\n" % bnd).encode("utf-8")
    req = urllib.request.Request("%s/file" % base, data=body, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=%s" % bnd)
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        r.read(4096)
        if r.status not in (200, 201, 204, 302):
            raise RuntimeError("POST %s HTTP %d" % (name, r.status))


def new_config(cfg):
    lines = cfg.splitlines()
    seen = set()
    out = []
    for ln in lines:
        m = re.match(r"^\s*([A-Za-z0-9_.]+)\s*=", ln)
        key = m.group(1) if m else None
        hit = [v for k, v in CFG_SET if k == key]
        if hit and key not in seen:
            out.append("%s=%s" % (key, hit[0]))
            seen.add(key)
        else:
            out.append(ln)
    for k, v in CFG_SET:
        if k not in seen:
            out.append("%s=%s" % (k, v))
    return "\n".join(out) + ("\n" if cfg.endswith("\n") or not cfg else "\n")


def norm(t):
    return "\n".join(l.rstrip() for l in t.replace("\r\n", "\n").strip().split("\n"))


def cfg_val(cfg, key):
    for ln in cfg.splitlines():
        m = re.match(r"^\s*%s\s*=\s*([^#\s]*)" % re.escape(key), ln)
        if m:
            return m.group(1)
    return None


def chown_fmg(path):
    try:
        if os.geteuid() == 0:
            import pwd
            pw = pwd.getpwnam("fmg")
            os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def run(host, backup_dir=BACKUP_DIR, base=None, log=print):
    base = base or "http://%s" % host
    saved = {}
    uploaded = []
    try:
        old_qrg = get_file(base, "qrg.txt")
        old_cfg = get_file(base, "config.txt")
        saved = {"qrg.txt": old_qrg, "config.txt": old_cfg}
        os.makedirs(backup_dir, exist_ok=True)
        chown_fmg(backup_dir)
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = []
        for n, c in saved.items():
            p = os.path.join(backup_dir, "tbeam-%s.%s.%s.bak" % (n, MARKER, ts))
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(c)
            chown_fmg(p)
            bak.append(p)
        for req in CFG_REQ:
            if req not in [l.strip() for l in old_cfg.splitlines()]:
                raise RuntimeError("config.txt unplausibel: %s fehlt - nichts geaendert" % req)
        want = {"qrg.txt": QRG_TXT, "config.txt": new_config(old_cfg)}
        for n in ("qrg.txt", "config.txt"):
            if norm(saved[n]) != norm(want[n]):
                put_file(base, n, want[n])
                uploaded.append(n)
        q = get_file(base, "qrg.txt")
        c = get_file(base, "config.txt")
        fehler = []
        if norm(q) != norm(QRG_TXT):
            fehler.append("qrg.txt weicht ab")
        for name in AKTIV:
            if not re.search(r"^\S+ \S \+ %s$" % re.escape(name), q, re.M):
                fehler.append("aktiv fehlt %s" % name)
        for name in BEREIT:
            if not re.search(r"^\S+ \S - %s$" % re.escape(name), q, re.M):
                fehler.append("bereit fehlt %s" % name)
        for k, v in CFG_SET:
            if cfg_val(c, k) != v:
                fehler.append("%s != %s" % (k, v))
        for k in ("cm.active", "cm.host", "rxlat", "rxlon", "wifi"):
            if cfg_val(c, k) != cfg_val(old_cfg, k):
                fehler.append("%s veraendert" % k)
        if fehler:
            raise RuntimeError("Verifikation: " + "; ".join(fehler))
        if not uploaded:
            log("OK %s: bereits aktuell (keine Aenderung), Backup %s" % (MARKER, ", ".join(bak)))
        else:
            log("OK %s: hochgeladen [%s], 10 aktive + 6 zuschaltbare Kanaele, norx_timeout=12, dispsaver=602, spectrum=-1, "
                "cm.*/WLAN/Koordinaten unveraendert. Backup: %s. Bitte T-Beam kurz neu starten (Web-UI Control -> Reboot "
                "oder Strom kurz aus/an), damit norx_timeout/dispsaver aktiv werden." % (MARKER, ", ".join(uploaded), ", ".join(bak)))
        return 0
    except Exception as e:
        log("FEHLER %s: %s: %s" % (MARKER, type(e).__name__, e))
        if uploaded and saved:
            ok = True
            for n in ("qrg.txt", "config.txt"):
                try:
                    put_file(base, n, saved[n])
                    if norm(get_file(base, n)) != norm(saved[n]):
                        ok = False
                except Exception:
                    ok = False
            log("Rollback %s" % ("OK (beide Dateien zurueckgestellt)" if ok else "UNVOLLSTAENDIG - Backups in %s pruefen" % backup_dir))
        return 1


# ------------------------------------------------------------------ Selbsttest mit Mock-T-Beam
FRANK_CFG = """# rdz_ttgo_sonde config
wifi=3
rxlat=49.557802
rxlon=11.155023
rxalt=432
maxsonde=20
dispsaver=0
norx_timeout=20
spectrum=10
cm.active=1
cm.host=192.168.178.99
cm.port=5001
"""
NORD_QRG = """402.300 4 + Greifswald
402.700 4 + HH-Sasel
404.100 4 + Norderney
405.700 4 + Bergen
# end
"""


def _mock(state):
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            n = self.path[len("/file/"):] if self.path.startswith("/file/") else None
            if n not in state["files"]:
                self.send_response(404)
                self.end_headers()
                return
            d = state["files"][n].encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(d)))
            self.end_headers()
            self.wfile.write(d)

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(ln)
            m = re.search(r"boundary=(\S+)", self.headers.get("Content-Type", ""))
            ok = False
            if self.path == "/file" and m:
                bnd = ("--" + m.group(1)).encode()
                for part in raw.split(bnd):
                    if b'name="data"' in part and b"\r\n\r\n" in part:
                        hdr, body = part.split(b"\r\n\r\n", 1)
                        fn = re.search(rb'filename="([^"]+)"', hdr).group(1).decode()
                        body = body[:-2] if body.endswith(b"\r\n") else body
                        txt = body.decode("utf-8")
                        state["posts"].append(fn)
                        if state.get("corrupt", 0) > 0:
                            state["corrupt"] -= 1
                            txt = txt.replace("Prag_06Z", "Prag_XX")
                        state["files"][fn] = txt
                        ok = True
            self.send_response(200 if ok else 400)
            self.end_headers()
            self.wfile.write(b"OK")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def selftest():
    ok, err = [], []

    def ck(c, m):
        (ok if c else err).append(m)

    tmp = tempfile.mkdtemp(prefix="tbeam-qrg-test_")
    srv = None
    try:
        state = {"files": {"qrg.txt": NORD_QRG, "config.txt": FRANK_CFG}, "posts": []}
        srv = _mock(state)
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        logs = []
        rc = run("mock", tmp, base, logs.append)
        ck(rc == 0 and logs and logs[-1].startswith("OK %s" % MARKER), "Lauf 1 OK: %s" % (logs[-1:] or ""))
        baks = os.listdir(tmp)
        ck(len(baks) == 2 and any("qrg" in b for b in baks) and any("config" in b for b in baks), "(a) 2 Backups")
        ck(any(open(os.path.join(tmp, b)).read() == FRANK_CFG for b in baks), "(a) Backup = alte config.txt")
        q, c = state["files"]["qrg.txt"], state["files"]["config.txt"]
        ck(sum(1 for l in q.splitlines() if re.match(r"^\d{3}\.\d{3} \S \+ ", l)) == 10, "(b) 10 aktive")
        ck(sum(1 for l in q.splitlines() if re.match(r"^\d{3}\.\d{3} \S - ", l)) == 6, "(b) 6 zuschaltbar")
        ck(cfg_val(c, "norx_timeout") == "12" and cfg_val(c, "dispsaver") == "602" and cfg_val(c, "spectrum") == "-1", "(b) config-Werte")
        ck(cfg_val(c, "cm.active") == "1" and cfg_val(c, "cm.host") == "192.168.178.99" and cfg_val(c, "rxlat") == "49.557802"
           and cfg_val(c, "rxlon") == "11.155023" and cfg_val(c, "wifi") == "3" and cfg_val(c, "cm.port") == "5001", "(b) cm/rx/wifi unveraendert")
        ck(len(c.splitlines()) == len(FRANK_CFG.splitlines()), "(b) Zeilenzahl config gleich")
        n_posts = len(state["posts"])
        logs = []
        rc = run("mock", tmp, base, logs.append)
        ck(rc == 0 and "bereits aktuell" in logs[-1] and len(state["posts"]) == n_posts, "(c) Idempotent, 0 Uploads")
        # Rollback
        state2 = {"files": {"qrg.txt": NORD_QRG, "config.txt": FRANK_CFG}, "posts": [], "corrupt": 1}
        srv2 = _mock(state2)
        base2 = "http://127.0.0.1:%d" % srv2.server_address[1]
        logs = []
        rc = run("mock", tmp, base2, logs.append)
        srv2.shutdown()
        ck(rc == 1 and any("Verifikation" in l for l in logs) and any("Rollback OK" in l for l in logs), "(d) Rollback ausgeloest: %s" % logs)
        ck(state2["files"]["qrg.txt"] == NORD_QRG and state2["files"]["config.txt"] == FRANK_CFG, "(d) beide Dateien zurueck")
        # unplausibel
        state3 = {"files": {"qrg.txt": NORD_QRG, "config.txt": FRANK_CFG.replace("cm.active=1", "cm.active=0")}, "posts": []}
        srv3 = _mock(state3)
        logs = []
        rc = run("mock", tmp, "http://127.0.0.1:%d" % srv3.server_address[1], logs.append)
        srv3.shutdown()
        ck(rc == 1 and not state3["posts"], "Unplausible config -> nichts hochgeladen")
        py_compile.compile(os.path.abspath(__file__), doraise=True)
        ck(True, "(e) py_compile")
    except Exception as e:
        import traceback
        err.append("Ausnahme %s: %s" % (type(e).__name__, traceback.format_exc()[-400:]))
    finally:
        if srv:
            srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    for e in err:
        print("  FEHLER:", e)
    print("SELFTEST %s: %d ok, %d Fehler" % ("OK" if not err else "FEHLER", len(ok), len(err)))
    return 1 if err else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--host", default=DEFAULT_HOST)
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    return run(a.host)


if __name__ == "__main__":
    sys.exit(main())
