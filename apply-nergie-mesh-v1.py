#!/usr/bin/env python3
# nergie-mesh-v1: N-ERGIE Mesh-Meldung mit PLZ und voraussichtlichem Ende.
import base64, fcntl, hashlib, json, os, re, subprocess, sys, time
import urllib.error, urllib.request, zlib
from pathlib import Path

PATCH_ID = "nergie-mesh-v1"
APP = Path(os.environ.get("PREPPER_APP", "/home/fmg/prepper-dashboard"))
BACKUPS = Path(os.environ.get("PREPPER_BACKUPS", "/home/fmg/prepper-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH_SVC = "prepper-dashboard"
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"
SKIP_HTTP = os.environ.get("PREPPER_SKIP_HTTP") == "1"
TOUCHED = ("dashboard.py", "fullcheck.sh")
BASE_SHA16 = {'blackout_radar.py': '0664a82b7ca6be12', 'dashboard.py': 'e77f9846257f0bba', 'fullcheck.sh': '7a786a43176a0a9e', 'pushover_push.py': '084f0b8fac4e2363', 'pushover_v2.py': '293ed5dc2838e54a', 'tbeam_status.py': 'a8bb57499ddde407', 'zusatzinfo.py': 'c43edbe770a717a1'}
TARGET_SHA16 = {'blackout_radar.py': '0664a82b7ca6be12', 'dashboard.py': '70c6a7b0ffd261dc', 'fullcheck.sh': 'df425329687fdf78', 'pushover_push.py': '084f0b8fac4e2363', 'pushover_v2.py': '293ed5dc2838e54a', 'tbeam_status.py': 'a8bb57499ddde407', 'zusatzinfo.py': 'c43edbe770a717a1'}
OPS = {'dashboard.py': [(1315, 1315, 'NERGIE_MESH_MAX_BYTES = 200  # nergie-mesh-v1: send_meshtastic kuerzt auf 200 Zeichen\n\n\ndef _nergie_clean(v):\n    try:\n        if v is None:\n            return ""\n        return " ".join(str(v).split())\n    except Exception:\n        return ""\n\n\ndef _nergie_fits(text):\n    try:\n        return len(text.encode("utf-8")) <= NERGIE_MESH_MAX_BYTES\n    except Exception:\n        return False\n\n\ndef build_mesh_strom_c_parts(items, n):\n    """nergie-mesh-v1: PLZ, Ort, Beginn und optionales Ende; bei Ueberschreitung mehrere Nachrichten."""\n    try:\n        NL = chr(10)\n\n        def compose(part, idx=None, total=None):\n            head = "⚡ Stromausfälle Mittelfranken (%s)" % n\n            if total and total > 1:\n                head += " (%d/%d)" % (idx, total)\n            return head + NL + NL.join(part) + NL + "N-ERGIE"\n\n        lines = []\n        for it in (items or []):\n            it = it or {}\n            plz = _nergie_clean(it.get("plz"))\n            if not plz:\n                plz = _nergie_clean(it.get("postalCode"))\n            city = _nergie_clean(it.get("city")) or "–"\n            seit = _nergie_clean(it.get("seit")) or "–"\n            bis = _nergie_clean(it.get("bis"))\n            ort = (plz + " " + city) if plz else city\n            line = "📍 %s seit %s" % (ort, seit)\n            if bis and bis not in ("–", "-", "—"):\n                line += " bis ca. %s" % bis\n            lines.append(line)\n\n        full = compose(lines)\n        if _nergie_fits(full):\n            return [full]\n\n        reserve = max(2, len(lines) * 4 + sum(len(x) for x in lines) // 20 + 2)\n\n        def fits_part(part):\n            return _nergie_fits(compose(part, reserve, reserve))\n\n        pieces = []\n        for line in lines:\n            if fits_part([line]):\n                pieces.append(line)\n                continue\n            current = ""\n            for ch in line:\n                if current and not fits_part([current + ch]):\n                    pieces.append(current)\n                    current = ""\n                current += ch\n            if current:\n                pieces.append(current)\n\n        groups = []\n        cur = []\n        for piece in pieces:\n            if cur and not fits_part(cur + [piece]):\n                groups.append(cur)\n                cur = [piece]\n            else:\n                cur.append(piece)\n        if cur:\n            groups.append(cur)\n        parts = [compose(g, i + 1, len(groups)) for i, g in enumerate(groups)]\n        if any(not _nergie_fits(p) for p in parts):\n            raise ValueError("N-ERGIE Mesh-Nachricht zu lang")\n        return parts\n    except Exception as exc:\n        print("nergie-mesh-v1 Formatierung:", type(exc).__name__, flush=True)\n        return []\n\n\n'), (1316, 1324, '    try:\n        parts = build_mesh_strom_c_parts(items, n)\n        return parts[0] if parts else ""\n    except Exception:\n        return ""\n'), (1357, 1357, '    nergie_parts = []\n'), (1367, 1368, '            try:\n                nergie_parts = build_mesh_strom_c_parts(new_items, len(new_items))\n            except Exception as exc:\n                print("nergie-mesh-v1:", type(exc).__name__, flush=True)\n                nergie_parts = []\n            text = nergie_parts[0] if nergie_parts else None\n'), (1370, 1371, '    try:\n        if len(nergie_parts) > 1:\n            ok = send_chunks_local(nergie_parts)\n        else:\n            ok = send_meshtastic(text)\n    except Exception as exc:\n        print("nergie-mesh-v1 Versand:", type(exc).__name__, flush=True)\n        ok = False\n')], 'fullcheck.sh': [(42, 44, 'DASH_SHA16="70c6a7b0ffd261dc"\nDASH_BYTES="${FC_DASH_BYTES:-1871554}"\n')]}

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
        if mismatches:
            raise RuntimeError("Basis-Pruefung fehlgeschlagen, nichts geschrieben: " + " | ".join(mismatches))

        if all(current[n] == TARGET_SHA16[n] for n in TOUCHED):
            print("OK %s bereits installiert" % PATCH_ID)
            for n in TOUCHED:
                print("%s sha16=%s" % (n, current[n]))
            return 0
        if not all(current[n] == BASE_SHA16[n] for n in TOUCHED):
            raise RuntimeError("Teilinstallation erkannt, nichts geschrieben: " + ", ".join("%s=%s" % (n, current[n]) for n in TOUCHED))

        planned, meta = {}, {}
        for n in TOUCHED:
            planned[n] = apply_ops(originals[n], OPS[n])
            if sha16(planned[n]) != TARGET_SHA16[n]:
                raise RuntimeError("%s Ziel-Hash abweichend, nichts geschrieben" % n)
            st = paths[n].stat()
            meta[n] = (st.st_mode & 0o777, st.st_uid, st.st_gid)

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
            compile_python_strict(paths["dashboard.py"])
            run_cmd(["bash", "-n", str(FULLCHECK)], timeout=15)
            for n, p in paths.items():
                if sha16(p.read_bytes()) != TARGET_SHA16[n]:
                    raise RuntimeError("%s Ziel-Hash abweichend" % n)
            if os.environ.get("PREPPER_FORCE_ROLLBACK_TEST") == "1":
                raise RuntimeError("simulierter Fehler fuer Rollback-Test")
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH_SVC], timeout=90)
            health_check()
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            for n, p in paths.items():
                print("%s sha16=%s" % (n, sha16(p.read_bytes())))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            for n in TOUCHED:
                try:
                    mode, uid, gid = meta[n]
                    atomic_write(paths[n], originals[n], mode=mode, uid=uid, gid=gid)
                except Exception as rb:
                    print("Rollback-Fehler %s: %s" % (n, rb), file=sys.stderr)
            if not SKIP_SYSTEMD:
                try:
                    run_cmd(["systemctl", "restart", DASH_SVC], timeout=90)
                except Exception as rb:
                    print("Rollback-Neustart-Fehler: %s" % rb, file=sys.stderr)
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
