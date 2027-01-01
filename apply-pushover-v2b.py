#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Installer fuer pushover-v2b (Prepper-Dashboard BND-Prepper).
- Prueft Basis-Hashes aller beruehrten Dateien
- Backup nach /home/fmg/prepper-backups/pushover-v2-<ts> (inkl. pushover.cfg 0600)
- Atomare Schreibvorgaenge, py_compile -W error::SyntaxWarning, bash -n fullcheck.sh
- systemctl restart prepper-dashboard, Sysboot-Wartezeit bis 150 s, Seiten- & /api/pushover-Pruefung
- Schluessel in pushover.cfg bleiben erhalten und werden nie ausgegeben
- Automatischer Rollback bei jedem Fehler (inkl. Entfernen der neuen pushover_v2.py)
"""
import base64
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

PATCH_ID = "pushover-v2b"
APP = Path(os.environ.get("PREPPER_APP", "/home/fmg/prepper-dashboard"))
BACKUPS = Path(os.environ.get("PREPPER_BACKUPS", "/home/fmg/prepper-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH_SVC = "prepper-dashboard"
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"
SKIP_HTTP = os.environ.get("PREPPER_SKIP_HTTP") == "1"

BASE_SHA16 = {'dashboard.py': '58a88eb779ffed39', 'zusatzinfo.py': '723b4e135751d16d', 'pushover_push.py': '513b76ba2af5cfb1', 'tbeam_status.py': '7afc6012dee523be', 'fullcheck.sh': '72d64a8c2d6c6665'}
TARGET_SHA16 = {'dashboard.py': 'e77f9846257f0bba', 'zusatzinfo.py': 'c43edbe770a717a1', 'pushover_push.py': 'a2c9217076369d74', 'pushover_v2.py': '293ed5dc2838e54a', 'tbeam_status.py': 'a8bb57499ddde407', 'fullcheck.sh': '99c2b50ce6717286'}

PUSH_B64 = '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'
PUSH_SHA256 = 'a2c9217076369d745302ca0fbfcec40c4663872f442b93b80613151a9a103312'
PV2_B64 = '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'
PV2_SHA256 = '293ed5dc2838e54a89ef4b0be77c6a42b5375d20ef374cc89eb1259371345f58'

DASH_BLOCK = '\n# ===== pushoverV2: Thematische klappbare Pushover-Kachel, Stromausfall/E3DC 5-%-Schritte, neue Kategorien =====\ntry:\n    import pushover_v2 as _pshv2\n\n    _PSHV2 = _pshv2.PushoverV2Engine(_SDR_BASE, _PSH, _psh)\n    _PSH_CARD = _pshv2.build_card_html()\n\n    def _pshv2_collect_ctx():\n        ctx = {}\n        try:\n            mgr = globals().get("_E3DC_MGR")\n            if mgr is not None:\n                ctx["e3dc"] = mgr.snapshot()\n        except Exception:\n            pass\n        try:\n            umgr = (globals().get("_USV") or {}).get("mgr")\n            if umgr is not None:\n                ctx["usv"] = umgr.snapshot()\n        except Exception:\n            pass\n        try:\n            ds = globals().get("data_store") or {}\n            ctx["dwd_warn"] = ds.get("dwd_warn") or {}\n            ctx["internet"] = ds.get("internet") or {}\n            ctx["odl"] = ds.get("odl") or {}\n            ctx["luft"] = ds.get("luft") or {}\n            ctx["mesh"] = ds.get("mesh") or {}\n            pg = ds.get("pegel")\n            ctx["pegel"] = pg.get("value") if isinstance(pg, dict) else (pg if isinstance(pg, list) else [])\n            fn_nina = globals().get("_fs4_nina_lage")\n            if callable(fn_nina):\n                ctx["nina_lage"] = fn_nina(ds.get("nina"))\n            sy = ds.get("system") or {}\n            tc = sy.get("temp")\n            if tc is None:\n                for tp in ("/sys/class/thermal/thermal_zone0/temp", "/sys/devices/virtual/thermal/thermal_zone0/temp"):\n                    if _psh_os.path.isfile(tp):\n                        tc = float(open(tp, encoding="utf-8").read().strip()) / 1000.0\n                        break\n            ctx["temp_c"] = float(tc) if tc is not None else None\n        except Exception:\n            pass\n        try:\n            import sys as _p2_sys\n            um = _p2_sys.modules.get("uplink_detect")\n            if um is not None and hasattr(um, "_state"):\n                ctx["uplink"] = dict(um._state)\n        except Exception:\n            pass\n        try:\n            sv = globals().get("sdh_view")\n            if callable(sv):\n                ctx["sd_level"] = (sv() or {}).get("level")\n        except Exception:\n            pass\n        try:\n            import lage_disk as _p2_ld\n            ctx["disk_level"] = _p2_ld.level()\n        except Exception:\n            pass\n        try:\n            ctx["dienst"] = _pshv2.collect_unit_states()\n        except Exception:\n            pass\n        return ctx\n\n    _pshv2_orig_sample = _psh_sample\n\n    def _psh_sample():\n        """USV-Einzelmeldungen bleiben zusaetzlich erhalten; DWD, Dienst und alle neuen Kategorien laufen ueber _PSHV2."""\n        out = []\n        try:\n            cfg = _psh.load_cfg(_PSH.cfg_path)\n            if cfg.get("enabled") != "1":\n                return out\n            if cfg.get("src_usv") == "1":\n                try:\n                    mgr = (_USV or {}).get("mgr")\n                    if mgr:\n                        events = None\n                        try:\n                            events = mgr.calc.s.get("events")\n                        except Exception:\n                            events = None\n                        out.extend(_psh_usv_kante(mgr.snapshot(), events))\n                except Exception:\n                    pass\n        except Exception:\n            pass\n        try:\n            _PSHV2.tick(_pshv2_collect_ctx())\n        except Exception:\n            pass\n        return out\n\n    def _e3dc_pushover(key, text):\n        """E3DC-Kanten direkt an pushover-v2 weiterleiten (keine Doppelmeldung, respektiert src_e3dc)."""\n        try:\n            return bool(_PSHV2.tick(_pshv2_collect_ctx()))\n        except Exception:\n            return False\n\n    try:\n        if globals().get("_E3DC_MGR") is not None:\n            _E3DC_MGR.pushover_cb = _e3dc_pushover\n    except Exception:\n        pass\n\n    print("pushoverV2 aktiv (5 Themengruppen, Nachtruhe 22-07, E3DC 5-%-Schritte)", flush=True)\nexcept Exception as _p2_e:\n    print("pushoverV2 FEHLER: %s" % type(_p2_e).__name__, flush=True)\n# ===== /pushoverV2 =====\n'


def sha16(b):
    return hashlib.sha256(b).hexdigest()[:16]


def unpack(b64_data, want_sha256, label):
    raw = zlib.decompress(base64.b64decode(b64_data.encode("ascii")))
    got = hashlib.sha256(raw).hexdigest()
    if got != want_sha256:
        raise RuntimeError("%s: Nutzlast-Pruefsumme stimmt nicht" % label)
    return raw


def rep1(src, old, new, label):
    c = src.count(old)
    if c != 1:
        raise RuntimeError("%s: erwartet 1 Treffer, gefunden %d" % (label, c))
    return src.replace(old, new, 1)


def atomic_write(path, data, mode=0o644, uid=-1, gid=-1):
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp.%d" % os.getpid())
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, data)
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


def patch_dashboard(raw_b):
    src = raw_b.decode("utf-8")
    anchor = '\nif __name__ == "__main__":\n'
    idx = src.rfind(anchor)
    if idx < 0:
        raise RuntimeError("dashboard.py: if __name__ == __main__ fehlt")
    out = (src[:idx] + "\n" + DASH_BLOCK + src[idx:]).encode("utf-8")
    if sha16(out) != TARGET_SHA16["dashboard.py"]:
        raise RuntimeError("dashboard.py Ziel-Hash abweichend: %s" % sha16(out))
    return out


def patch_zusatzinfo(raw_b):
    src = raw_b.decode("utf-8")
    pi_anchor = '        _r("pi.projdoc", [".pd-card > :not(.title)"], keep=[], id="projDocBox"),\n    ],'
    pi_new = (
        '        _r("pi.projdoc", [".pd-card > :not(.title)"], keep=[], id="projDocBox"),\n'
        '        _r("pi.psh_strom", [], keep=[], id="pshGrpStromNone"),  # pushover-v2\n'
        '        _r("pi.psh_wetter", [], keep=[], id="pshGrpWetterNone"),\n'
        '        _r("pi.psh_umwelt", [], keep=[], id="pshGrpUmweltNone"),\n'
        '        _r("pi.psh_technik", [], keep=[], id="pshGrpTechnikNone"),\n'
        '        _r("pi.psh_funk", [], keep=[], id="pshGrpFunkNone"),\n'
        '    ],'
    )
    src = rep1(src, pi_anchor, pi_new, "zusatzinfo /pi")
    sys_anchor = '        _r("system.logbericht", [_C + ":not(:first-child)"], keep=[], kopf=_C + "div:first-child", id="logberichtBox"),\n    ],'
    sys_new = (
        '        _r("system.logbericht", [_C + ":not(:first-child)"], keep=[], kopf=_C + "div:first-child", id="logberichtBox"),\n'
        '        _r("system.psh_strom", [], keep=[], id="pshSysGrpStromNone"),  # pushover-v2\n'
        '        _r("system.psh_wetter", [], keep=[], id="pshSysGrpWetterNone"),\n'
        '        _r("system.psh_umwelt", [], keep=[], id="pshSysGrpUmweltNone"),\n'
        '        _r("system.psh_technik", [], keep=[], id="pshSysGrpTechnikNone"),\n'
        '        _r("system.psh_funk", [], keep=[], id="pshSysGrpFunkNone"),\n'
        '    ],'
    )
    src = rep1(src, sys_anchor, sys_new, "zusatzinfo /system")
    out = src.encode("utf-8")
    if sha16(out) != TARGET_SHA16["zusatzinfo.py"]:
        raise RuntimeError("zusatzinfo.py Ziel-Hash abweichend: %s" % sha16(out))
    return out


def patch_tbeam(raw_b):
    src = raw_b.decode("utf-8")
    old = '        if cfg.get("enabled") != "1" or not cfg.get("user") or not cfg.get("token"):\n            return False'
    new = '        if cfg.get("enabled") != "1" or cfg.get("src_tbeam") != "1" or not cfg.get("user") or not cfg.get("token"):  # pushover-v2\n            return False'
    out = rep1(src, old, new, "tbeam_status.py").encode("utf-8")
    if sha16(out) != TARGET_SHA16["tbeam_status.py"]:
        raise RuntimeError("tbeam_status.py Ziel-Hash abweichend: %s" % sha16(out))
    return out


def patch_fullcheck(raw_b, dash_b, push_b, zus_b):
    src = raw_b.decode("utf-8")
    dlr = chr(36)
    src = re.sub(r'^DASH_SHA16="[^"]*"', 'DASH_SHA16="%s"' % sha16(dash_b), src, count=1, flags=re.M)
    src = re.sub(r'^DASH_BYTES="\$\{FC_DASH_BYTES:-[0-9]+\}"', 'DASH_BYTES="' + dlr + '{FC_DASH_BYTES:-%d}"' % len(dash_b), src, count=1, flags=re.M)
    src = re.sub(r'^PUSH_SHA16="\$\{FC_PUSH_SHA16:-[^}]+\}"', 'PUSH_SHA16="' + dlr + '{FC_PUSH_SHA16:-%s}"' % sha16(push_b), src, count=1, flags=re.M)
    src = re.sub(r'^PUSH_BYTES="\$\{FC_PUSH_BYTES:-[0-9]+\}"', 'PUSH_BYTES="' + dlr + '{FC_PUSH_BYTES:-%d}"' % len(push_b), src, count=1, flags=re.M)
    src = re.sub(r'^ZUS_SHA16="\$\{FC_ZUS_SHA16:-[^}]+\}"', 'ZUS_SHA16="' + dlr + '{FC_ZUS_SHA16:-%s}"' % sha16(zus_b), src, count=1, flags=re.M)
    src = re.sub(r'^ZUS_BYTES="\$\{FC_ZUS_BYTES:-[0-9]+\}"', 'ZUS_BYTES="' + dlr + '{FC_ZUS_BYTES:-%d}"' % len(zus_b), src, count=1, flags=re.M)
    out = src.encode("utf-8")
    if sha16(out) != TARGET_SHA16["fullcheck.sh"]:
        raise RuntimeError("fullcheck.sh Ziel-Hash abweichend: %s" % sha16(out))
    return out


def read_cfg_key_flags(cfg_path):
    """Liest nur ob user/token gesetzt sind, niemals die Werte selbst."""
    try:
        if not cfg_path.is_file():
            return False, False
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        return bool(str(raw.get("user") or "").strip()), bool(str(raw.get("token") or "").strip())
    except Exception:
        return False, False


def health_check(had_user, had_token):
    if SKIP_HTTP:
        return
    port = detect_port()
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 150.0
    ready = False
    while time.time() < deadline:
        code, body, _err = fetch_url(base + "/api/pushover", timeout=10)
        if code == 200 and '"ok":true' in body.replace(" ", ""):
            ready = True
            break
        time.sleep(2.0)
    if not ready:
        raise RuntimeError("Dashboard /api/pushover nach 150 s nicht bereit")
    code, body, err = fetch_url(base + "/api/pushover", timeout=15)
    if code != 200:
        raise RuntimeError("/api/pushover HTTP %d (%s)" % (code, err))
    j = json.loads(body)
    if not j.get("ok") or not isinstance(j.get("cfg"), dict):
        raise RuntimeError("/api/pushover Antwort ungueltig")
    if had_user and not j["cfg"].get("user_set"):
        raise RuntimeError("pushover.cfg User Key ging verloren")
    if had_token and not j["cfg"].get("token_set"):
        raise RuntimeError("pushover.cfg API Token ging verloren")
    for path in ("/", "/pi", "/system", "/lokale-energie", "/wetter"):
        c, b, e = fetch_url(base + path, timeout=20)
        if c != 200 or len(b) < 200:
            raise RuntimeError("Seite %s HTTP %d (%s)" % (path, c, e))
        if path == "/pi" and 'id="pushoverBox"' not in b:
            raise RuntimeError("/pi: pushoverBox fehlt")


def rollback(originals, meta, created_paths):
    for p in created_paths:
        try:
            if Path(p).exists():
                Path(p).unlink()
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (p, exc), file=sys.stderr)
    for path, data in originals.items():
        try:
            m = meta[path]
            atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
        except Exception as exc:
            print("Rollback-Fehler %s: %s" % (path, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            run_cmd(["systemctl", "restart", DASH_SVC], timeout=90)
        except Exception as exc:
            print("Rollback-Neustart-Fehler: %s" % exc, file=sys.stderr)


def main():
    lockfile = None
    try:
        lock_p = Path("/tmp/prepper-patch.lock")
        lockfile = open(str(lock_p), "w")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        dash_p = APP / "dashboard.py"
        zus_p = APP / "zusatzinfo.py"
        push_p = APP / "pushover_push.py"
        pv2_p = APP / "pushover_v2.py"
        tb_p = APP / "tbeam_status.py"
        cfg_p = APP / "pushover.cfg"

        originals = {}
        meta = {}
        mismatches = []
        for name, p in (("dashboard.py", dash_p), ("zusatzinfo.py", zus_p), ("pushover_push.py", push_p), ("tbeam_status.py", tb_p)):
            if not p.is_file():
                mismatches.append("Datei fehlt: %s" % p)
                continue
            b = p.read_bytes()
            got = sha16(b)
            if got != BASE_SHA16[name]:
                mismatches.append("%s Basis-Hash abweichend: live=%s erwartet=%s" % (name, got, BASE_SHA16[name]))
                continue
            st = p.stat()
            originals[str(p)] = b
            meta[str(p)] = {"mode": st.st_mode & 0o777, "uid": st.st_uid, "gid": st.st_gid}

        fc_present = FULLCHECK.is_file()
        if fc_present:
            fcb = FULLCHECK.read_bytes()
            got_fc = sha16(fcb)
            if got_fc != BASE_SHA16["fullcheck.sh"]:
                mismatches.append("fullcheck.sh Basis-Hash abweichend: live=%s erwartet=%s" % (got_fc, BASE_SHA16["fullcheck.sh"]))
            else:
                st_fc = FULLCHECK.stat()
                originals[str(FULLCHECK)] = fcb
                meta[str(FULLCHECK)] = {"mode": st_fc.st_mode & 0o777, "uid": st_fc.st_uid, "gid": st_fc.st_gid}

        if pv2_p.exists():
            if not pv2_p.is_file():
                mismatches.append("pushover_v2.py ist keine normale Datei")
            else:
                got_pv2 = sha16(pv2_p.read_bytes())
                if got_pv2 != TARGET_SHA16["pushover_v2.py"]:
                    mismatches.append("pushover_v2.py vorhanden und abweichend: live=%s erwartet=%s" % (got_pv2, TARGET_SHA16["pushover_v2.py"]))

        if mismatches:
            raise RuntimeError("Basis-Pruefung fehlgeschlagen, nichts geschrieben: " + " | ".join(mismatches))

        had_user, had_token = read_cfg_key_flags(cfg_p)

        new_dash = patch_dashboard(originals[str(dash_p)])
        new_zus = patch_zusatzinfo(originals[str(zus_p)])
        new_push = unpack(PUSH_B64, PUSH_SHA256, "pushover_push.py")
        new_pv2 = unpack(PV2_B64, PV2_SHA256, "pushover_v2.py")
        new_tb = patch_tbeam(originals[str(tb_p)])

        planned = {
            str(dash_p): new_dash,
            str(zus_p): new_zus,
            str(push_p): new_push,
            str(pv2_p): new_pv2,
            str(tb_p): new_tb,
        }
        created_paths = []
        if not pv2_p.exists():
            created_paths.append(str(pv2_p))
            meta[str(pv2_p)] = {"mode": 0o644, "uid": meta[str(dash_p)]["uid"], "gid": meta[str(dash_p)]["gid"]}
        else:
            st_pv2 = pv2_p.stat()
            originals[str(pv2_p)] = pv2_p.read_bytes()
            meta[str(pv2_p)] = {"mode": st_pv2.st_mode & 0o777, "uid": st_pv2.st_uid, "gid": st_pv2.st_gid}

        if fc_present:
            planned[str(FULLCHECK)] = patch_fullcheck(originals[str(FULLCHECK)], new_dash, new_push, new_zus)

        ts = time.strftime("%Y%m%d-%H%M%S")
        backup = BACKUPS / ("%s-%s" % (PATCH_ID, ts))
        backup.mkdir(parents=True, exist_ok=True)
        for path, data in originals.items():
            bp = backup / Path(path).name
            atomic_write(bp, data, mode=meta[path]["mode"])
        if cfg_p.is_file():
            atomic_write(backup / "pushover.cfg", cfg_p.read_bytes(), mode=0o600)

        try:
            for path, data in planned.items():
                m = meta[path]
                atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % path)
            for p in (dash_p, zus_p, push_p, pv2_p, tb_p):
                compile_python_strict(p)
            if fc_present:
                run_cmd(["bash", "-n", str(FULLCHECK)], timeout=15)
            if os.environ.get("PREPPER_FORCE_ROLLBACK_TEST") == "1":
                raise RuntimeError("simulierter Fehler fuer Rollback-Test")
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH_SVC], timeout=90)
            health_check(had_user, had_token)
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            for name, p in (("dashboard.py", dash_p), ("zusatzinfo.py", zus_p), ("pushover_push.py", push_p), ("pushover_v2.py", pv2_p), ("tbeam_status.py", tb_p)):
                print("%s sha16=%s" % (name, sha16(p.read_bytes())))
            if fc_present:
                print("fullcheck.sh sha16=%s" % sha16(FULLCHECK.read_bytes()))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(originals, meta, created_paths)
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
