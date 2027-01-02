#!/usr/bin/env python3
# vdl2-v1: kompakte D-ATIS-Temperatur, ATIS-Anfragen ausfiltern, Funk-TAF, 24-h-Datalink-Zaehlung.
import base64, fcntl, hashlib, json, os, re, subprocess, sys, time
import urllib.error, urllib.request, zlib
from pathlib import Path

PATCH_ID = "vdl2-v1"
APP = Path(os.environ.get("PREPPER_APP", "/home/fmg/prepper-dashboard"))
BACKUPS = Path(os.environ.get("PREPPER_BACKUPS", "/home/fmg/prepper-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH_SVC = "prepper-dashboard"
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"
SKIP_HTTP = os.environ.get("PREPPER_SKIP_HTTP") == "1"
TOUCHED = ("eddn_atis.py", "acars_kachel.py", "acars_wetter.py", "dashboard.py", "fullcheck.sh")
NEWFILE = "vdl2_zaehler.py"
ATIS_V1_BASE_EDDN = "457bb71d938cb503"
BASE_SHA16 = {'acars_kachel.py': '68ccd668aef9d312', 'acars_klar.py': 'f368592f3d31f2d8', 'acars_wetter.py': '96cd5cc3711b4e47', 'atis_kachel.py': '03d2036ae3cef98b', 'dashboard.py': '70c6a7b0ffd261dc', 'eddn_atis.py': '73ba0b4d2ce8c2ad', 'flugfunk.py': '578130f457c74fb0', 'fullcheck.sh': 'df425329687fdf78', 'prepper_sdr.py': 'f7e621e2545926c5'}
TARGET_SHA16 = {'acars_kachel.py': 'e66ff9112ec1c472', 'acars_klar.py': 'f368592f3d31f2d8', 'acars_wetter.py': '4877386512d05737', 'atis_kachel.py': '03d2036ae3cef98b', 'dashboard.py': '871e3e586f948779', 'eddn_atis.py': '1a152c33d23cb1d9', 'flugfunk.py': '578130f457c74fb0', 'fullcheck.sh': 'f746469ce029da8b', 'prepper_sdr.py': 'f7e621e2545926c5', 'vdl2_zaehler.py': '2470ad349dcae1d8'}
OPS = {'eddn_atis.py': [(750, 750, 'def _vdl2_kompakt_tw(t):\n    """vdl2-v1: kompakte D-ATIS-Temperatur/Taupunkt \'T04 DP02\', \'TM02 DPM05\', \'T04/02\', \'T M02 DP M05\'.\n    Rueckgabe (temp, taupunkt) oder (None, None). Wirft nie."""\n    try:\n        m = re.search(r"(?:^|\\s)t\\s*(m)?\\s*(\\d{1,2})\\s*(?:dp\\s*(m)?\\s*(\\d{1,2})|/\\s*(m)?\\s*(\\d{1,2}))(?=\\s|$)", t)\n        if not m:\n            return None, None\n        temp = int(m.group(2)) * (-1 if m.group(1) else 1)\n        if m.group(4) is not None:\n            dp = int(m.group(4)) * (-1 if m.group(3) else 1)\n        else:\n            dp = int(m.group(6)) * (-1 if m.group(5) else 1)\n        if not (-40 <= temp <= 50) or not (-40 <= dp <= 40):\n            return None, None\n        return temp, dp\n    except Exception:\n        return None, None\n\n\ndef _vdl2_datis_brauchbar(text):\n    """vdl2-v1: D-ATIS nur mit echtem Inhalt: Kennbuchstabe und (Wind oder QNH). Reine ATIS-Anfragen fallen weg. Wirft nie."""\n    try:\n        rec = parse_atis(text)\n        if not rec or not rec.get("kennung"):\n            return False\n        hat_wind = bool(rec.get("wind")) or rec.get("wind_dir") is not None or rec.get("wind_kt") is not None\n        hat_qnh = bool(rec.get("qnh") or rec.get("qnh_hpa"))\n        return bool(hat_wind or hat_qnh)\n    except Exception:\n        return False\n\n\n'), (773, 773, '    if temp is None and taupunkt is None:\n        try:\n            kt_, dp_ = _vdl2_kompakt_tw(t)\n            if kt_ is not None:\n                temp = kt_\n                if dp_ is not None and dp_ <= kt_ + 1:\n                    taupunkt = dp_\n        except Exception:\n            pass\n'), (1384, 1384, '                    if not _vdl2_datis_brauchbar(rec.get("text") or rec.get("klar") or ""):\n                        continue   # vdl2-v1: reine ATIS-Anfrage oder ohne Kennung + Wind/QNH\n')], 'acars_kachel.py': [(858, 858, '    try:  # vdl2-v1: Zaehlung je Quelle/Frequenz/Stunde/Art, gesammelt geschrieben\n        import vdl2_zaehler as _vz\n        _vz.erfassen(base, rec)\n    except Exception:\n        pass\n'), (1519, 1519, '\n\n# ===== vdl2-v1: gesammelte Zaehler beim Beenden sichern =====\ntry:\n    import atexit as _vz_atexit\n\n    def _vz_beim_ende():\n        try:\n            import vdl2_zaehler as _vz\n            _vz.flush()\n        except Exception:\n            pass\n\n    _vz_atexit.register(_vz_beim_ende)\nexcept Exception:\n    pass\n')], 'acars_wetter.py': [(2692, 2692, '\ndef _vdl2_taf(base, now=None):\n    """vdl2-v1: letzte Funk-TAF je Flughafen, deutscher Klartext. Wirft nie."""\n    try:\n        import vdl2_zaehler as vz\n        vz.flush(base)\n        b = vz.bericht(base, now)\n        return [x["klar"] + " · empfangen " + x["zeit"] for x in b.get("taf") or [] if x.get("klar")]\n    except Exception:\n        return []\n\n\ndef _vdl2_kurz(base, now=None):\n    """vdl2-v1: Kurzzeilen der 24-h-Zaehlung. Wirft nie."""\n    try:\n        import vdl2_zaehler as vz\n        return vz.kurzzeilen(base, now)\n    except Exception:\n        return {"zeilen": [], "taf": [], "gesamt": 0}\n\n\n'), (2733, 2734, '                "eddn_piste": [{"quelle": e["quelle"], "ts": e["ts"], "zeit": e["zeit"], "lvl": e["lvl"], "text": e["text"]} for e in pz_api], "kuerzel": kz_api, "flug": fl,\n                "taf": _vdl2_taf(base, now), "vdl2": _vdl2_kurz(base, now)}\n'), (2859, 2860, '_K_NEU_DA = \'rows.forEach(function(g,i){da[ZK+(g.fk||("acf_"+i))]=1;});da[ZK+"acf__wetter"]=1;da[ZK+"acf__vdl2"]=1;\'\n'), (2870, 2871, '             \'  var sig=(w.n||0)+"|"+(w.rot?1:0)+"|"+(w.gelb?1:0)+"|"+(w.fuss||"")+"|"+JSON.stringify(w.flug||"")+"|"+(window.PZ&&PZ.tagKey?PZ.tagKey(PZ.now()):"")+"|"+JSON.stringify(w.taf||"")+"|"+JSON.stringify(w.vdl2||"");\\n\'\n'), (2884, 2885, '             \'  var tf=\\\'\\\';\\n\'\n\'  if(w.taf&&w.taf.length){tf=\\\'<div style="margin-top:6px;padding-top:6px;border-top:1px solid #334155;overflow-wrap:anywhere"><div style="font-size:13px;font-weight:600;color:#94a3b8">Funk-TAF aus Datalink</div>\\\'+w.taf.map(function(x){return \\\'<div style="margin-top:3px;font-size:13px;overflow-wrap:anywhere">\\\'+esc(x)+\\\'</div>\\\';}).join("")+\\\'</div>\\\';}\\n\'\n\'  var vz=\\\'\\\';\\n\'\n\'  if(w.vdl2&&((w.vdl2.zeilen&&w.vdl2.zeilen.length)||(w.vdl2.taf&&w.vdl2.taf.length))){\\n\'\n\'    var vk="acf__vdl2"; var vauf=istAuf(vk,false); REND[vk]=vauf;\\n\'\n\'    vz="<details class=\\\'acW\\\' data-fk=\\\'"+vk+"\\\'"+(vauf?" open":"")+" style=\\\'padding:6px 0;border-top:1px solid #334155;overflow-wrap:anywhere\\\'><summary style=\\\'cursor:pointer;font-weight:600;color:#e2e8f0\\\'>Datalink-Zählung 24 h</summary>"+(w.vdl2.zeilen||[]).map(function(x){return "<div style=\\\'margin-top:3px;font-size:13px;overflow-wrap:anywhere\\\'>"+esc(x)+"</div>";}).join("")+"</details>";\\n\'\n\'  }\\n\'\n\'  el.innerHTML="<details class=\\\'acW\\\' data-fk=\\\'"+esc(k)+"\\\'"+(auf?" open":"")+" style=\\\'padding:6px 0;border-top:1px solid #334155\\\'><summary style=\\\'cursor:pointer;font-weight:600;color:"+kc+"\\\'>"+titel+" <span style=\\\'font-weight:400;color:#94a3b8;font-size:13px\\\'>\\\\u00b7 "+esc(zt(w.ts,w.stand)||"\\\\u2013")+"</span></summary>"+wl+fl+tf+f+"</details>"+vz;\\n\'\n')], 'dashboard.py': [(37012, 37012, '\n\n# ===== vdl2-v1: JSON-Endpunkt fuer die 24-h-Datalink-Zaehlung (nur lesen, nur lokal) =====\ntry:\n    def _vdl2_zaehler_api():\n        from flask import jsonify\n        try:\n            import vdl2_zaehler as _vz\n            base = globals().get("_SDR_BASE") or "/home/fmg/prepper-dashboard"\n            return jsonify(_vz.bericht(base))\n        except Exception as _vz_e:\n            return jsonify({"ok": False, "fehler": type(_vz_e).__name__})\n\n    if "app" in globals() and not any(getattr(r, "rule", "") == "/api/vdl2/zaehler" for r in app.url_map.iter_rules()):\n        app.add_url_rule("/api/vdl2/zaehler", endpoint="vdl2_zaehler", view_func=_vdl2_zaehler_api, methods=["GET"])\n    print("vdl2-v1 aktiv: /api/vdl2/zaehler", flush=True)\nexcept Exception as _vz_err:\n    print("vdl2-v1 FEHLER:", type(_vz_err).__name__, flush=True)\n# ===== /vdl2-v1 =====\n')], 'fullcheck.sh': [(42, 44, 'DASH_SHA16="871e3e586f948779"\nDASH_BYTES="${FC_DASH_BYTES:-1872415}"\n')]}
NEW_B64 = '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'
NEW_SHA256 = '2470ad349dcae1d8913ab52350c9421692aaefc962d8d01b01d46663b080a76a'

def sha16(b):
    return hashlib.sha256(b).hexdigest()[:16]

def unpack(b64_data, want_sha256, label):
    raw = zlib.decompress(base64.b64decode(b64_data.encode("ascii")))
    got = hashlib.sha256(raw).hexdigest()
    if got != want_sha256:
        raise RuntimeError("%s: Nutzlast-Pruefsumme stimmt nicht" % label)
    return raw

def atomic_write(path, data, mode=0o644, uid=-1, gid=-1):
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp.%d" % os.getpid())
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        view = memoryview(data)
        while len(view):
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("Schreiben fehlgeschlagen")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(str(tmp), mode)
    if uid >= 0 or gid >= 0:
        try:
            os.chown(str(tmp), uid, gid)
        except PermissionError:
            pass
    os.replace(str(tmp), str(p))
    os.chmod(str(p), mode)

def compile_python_strict(path):
    r = subprocess.run(
        [sys.executable, "-W", "error::SyntaxWarning", "-m", "py_compile", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    if r.returncode != 0:
        raise RuntimeError("py_compile %s: %s" % (path, (r.stderr or r.stdout).strip()[:300]))

def run_cmd(cmd, timeout=90):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd), r.returncode, (r.stderr or r.stdout).strip()[:300]))
    return r.stdout

def detect_port():
    env_p = os.environ.get("PREPPER_PORT")
    if env_p and env_p.isdigit():
        return int(env_p)
    cfg = APP / "config.py"
    try:
        if cfg.is_file():
            m = re.search(r"^[ \t]*PORT[ \t]*=[ \t]*([0-9]+)", cfg.read_text(encoding="utf-8", errors="ignore"), re.M)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 65535 and val not in (8000, 8080):
                    return val
    except Exception:
        pass
    return 5000

def fetch_url(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.getcode(), resp.read().decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        return exc.code, "", str(exc)
    except Exception as exc:
        return 0, "", str(exc)

def health_check():
    if SKIP_HTTP:
        return
    port = detect_port()
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 150.0
    last = ""
    while time.time() < deadline:
        try:
            c1, b1, e1 = fetch_url(base + "/api/sysboot/status", timeout=10)
            c2, b2, e2 = fetch_url(base + "/api/blackout/radar", timeout=10)
            c3, b3, e3 = fetch_url(base + "/pi", timeout=20)
            if c1 == 200 and c2 == 200 and c3 == 200 and len(b3) >= 200:
                j = json.loads(b2)
                if isinstance(j, dict) and isinstance(j.get("level_summary"), list) and j.get("level_summary"):
                    return
            last = "sysboot=%s radar=%s pi=%s" % (c1, c2, c3)
        except Exception as exc:
            last = type(exc).__name__
        time.sleep(2.0)
    raise RuntimeError("Dashboard nach 150 s nicht bereit (%s)" % last)



def apply_ops(original, ops):
    lines = original.decode("utf-8").splitlines(True)
    for i1, i2, replacement in reversed(ops):
        lines[i1:i2] = [replacement]
    return "".join(lines).encode("utf-8")



def main():
    lockfile = None
    try:
        lockfile = open("/tmp/prepper-patch.lock", "w")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        paths = {name: (FULLCHECK if name == "fullcheck.sh" else APP / name) for name in BASE_SHA16}
        eddn = APP / "eddn_atis.py"
        if eddn.is_file() and sha16(eddn.read_bytes()) == ATIS_V1_BASE_EDDN:
            print("erst apply-atis-v1 ausführen")
            return 1
        mismatches, current, originals = [], {}, {}
        for name, p in paths.items():
            if not p.is_file():
                mismatches.append("Datei fehlt: %s" % name)
                continue
            b = p.read_bytes()
            got = sha16(b)
            current[name] = got
            originals[name] = b
            if got not in (BASE_SHA16[name], TARGET_SHA16[name]):
                mismatches.append("%s Basis-Hash abweichend: live=%s erwartet=%s" % (name, got, BASE_SHA16[name]))
        newp = APP / NEWFILE
        new_orig = newp.read_bytes() if newp.is_file() else None
        if new_orig is not None and sha16(new_orig) != TARGET_SHA16[NEWFILE]:
            mismatches.append("%s vorhanden mit fremdem Inhalt: %s" % (NEWFILE, sha16(new_orig)))
        if mismatches:
            raise RuntimeError("Basis-Pruefung fehlgeschlagen, nichts geschrieben: " + " | ".join(mismatches))

        done = all(current[n] == TARGET_SHA16[n] for n in TOUCHED) and new_orig is not None
        if done:
            print("OK %s bereits installiert" % PATCH_ID)
            for n in TOUCHED + (NEWFILE,):
                print("%s sha16=%s" % (n, TARGET_SHA16[n]))
            return 0
        if not all(current[n] == BASE_SHA16[n] for n in TOUCHED) or new_orig is not None:
            raise RuntimeError("Teilinstallation erkannt, nichts geschrieben: " + ", ".join("%s=%s" % (n, current[n]) for n in TOUCHED))

        planned, meta = {}, {}
        for n in TOUCHED:
            planned[n] = apply_ops(originals[n], OPS[n])
            if sha16(planned[n]) != TARGET_SHA16[n]:
                raise RuntimeError("%s Ziel-Hash abweichend, nichts geschrieben" % n)
            st = paths[n].stat()
            meta[n] = (st.st_mode & 0o777, st.st_uid, st.st_gid)
        new_data = unpack(NEW_B64, NEW_SHA256, NEWFILE)
        if sha16(new_data) != TARGET_SHA16[NEWFILE]:
            raise RuntimeError("vdl2_zaehler.py Ziel-Hash abweichend, nichts geschrieben")
        ref = (APP / "acars_kachel.py").stat()
        meta[NEWFILE] = (0o644, ref.st_uid, ref.st_gid)

        backup = BACKUPS / ("%s-%s" % (PATCH_ID, time.strftime("%Y%m%d-%H%M%S")))
        backup.mkdir(parents=True, exist_ok=True)
        for n in TOUCHED:
            atomic_write(backup / n, originals[n], mode=meta[n][0])

        try:
            for n in TOUCHED:
                mode, uid, gid = meta[n]
                atomic_write(paths[n], planned[n], mode=mode, uid=uid, gid=gid)
                if paths[n].read_bytes() != planned[n]:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % n)
            mode, uid, gid = meta[NEWFILE]
            atomic_write(newp, new_data, mode=mode, uid=uid, gid=gid)
            for n in TOUCHED:
                if n.endswith(".py"):
                    compile_python_strict(paths[n])
            compile_python_strict(newp)
            run_cmd(["bash", "-n", str(FULLCHECK)], timeout=15)
            for n, p in paths.items():
                if sha16(p.read_bytes()) != TARGET_SHA16[n]:
                    raise RuntimeError("%s Ziel-Hash abweichend" % n)
            if sha16(newp.read_bytes()) != TARGET_SHA16[NEWFILE]:
                raise RuntimeError("vdl2_zaehler.py Ziel-Hash abweichend")
            if os.environ.get("PREPPER_FORCE_ROLLBACK_TEST") == "1":
                raise RuntimeError("simulierter Fehler fuer Rollback-Test")
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", "prepper-sdr"], timeout=90)
                run_cmd(["systemctl", "restart", DASH_SVC], timeout=90)
            health_check()
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            for n, p in paths.items():
                print("%s sha16=%s" % (n, sha16(p.read_bytes())))
            print("%s sha16=%s" % (NEWFILE, sha16(newp.read_bytes())))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            for n in TOUCHED:
                try:
                    mode, uid, gid = meta[n]
                    atomic_write(paths[n], originals[n], mode=mode, uid=uid, gid=gid)
                except Exception as rb:
                    print("Rollback-Fehler %s: %s" % (n, rb), file=sys.stderr)
            try:
                if newp.exists():
                    newp.unlink()
            except Exception as rb:
                print("Rollback-Fehler %s: %s" % (NEWFILE, rb), file=sys.stderr)
            if not SKIP_SYSTEMD:
                for svc in ("prepper-sdr", DASH_SVC):
                    try:
                        run_cmd(["systemctl", "restart", svc], timeout=90)
                    except Exception as rb:
                        print("Rollback-Neustart-Fehler %s: %s" % (svc, rb), file=sys.stderr)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    finally:
        try:
            if lockfile is not None:
                lockfile.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
