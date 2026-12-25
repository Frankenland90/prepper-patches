#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-block3-mesh-alarm-v1.py  (Marker block3-mesh-alarm-v1)

Patcht pushover_push.py, mesh_bridge.py, mesh_bridge_bayern.py, dashboard.py, blackout_radar.py.
fullcheck.sh bleibt unveraendert.

  sudo python3 apply-block3-mesh-alarm-v1.py
"""
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

MARKER = "block3-mesh-alarm-v1"
DEFAULT_APP_DIR = "/home/fmg/prepper-dashboard"
DEFAULT_BACKUP_BASE = "/home/fmg/prepper-patch-backups"
DASH_SVC = "prepper-dashboard"
SERVICES = ("prepper-dashboard", "mesh-bridge", "mesh-bridge-bayern")
DASH_PORT_DEFAULT = 5000
FILES = ("pushover_push.py", "mesh_bridge.py", "mesh_bridge_bayern.py", "dashboard.py", "blackout_radar.py")
CHECK_EPS = ("/", "/mesh", "/mesh2", "/api/usv", "/api/blackout/radar", "/api/uplink", "/api/funk/tbeam")

# ---------------------------------------------------------------- pushover_push.py
PSH_CONSIDER_OLD = '''        con.execute(
            "INSERT INTO pushover_sent (src, ts, sig) VALUES (?,?,?) "
            "ON CONFLICT(src) DO UPDATE SET ts=excluded.ts, sig=excluded.sig",
            (src, int(now), sig))
        con.commit()
    finally:
        con.close()
    return True
'''

PSH_CONSIDER_NEW = '''        con.execute(
            "INSERT INTO pushover_sent (src, ts, sig) VALUES (?,?,?) "
            "ON CONFLICT(src) DO UPDATE SET ts=excluded.ts, sig=excluded.sig",
            (src, int(now), sig))
        con.commit()
        try:
            # block3-mesh-alarm-v1: vorherigen Stand merken, bis der Versand bestaetigt ist
            with _B3_LK:
                _b3_key = (os.path.abspath(str(db_path)), str(src))
                _B3_PREV.setdefault(_b3_key, []).append(
                    (row is not None, ts, prev, int(now), sig, time.time()))
                if sum(len(v) for v in _B3_PREV.values()) > 200:
                    for _b3_k in list(_B3_PREV):
                        _B3_PREV[_b3_k] = _B3_PREV[_b3_k][-20:]
                        if not _B3_PREV[_b3_k]:
                            _B3_PREV.pop(_b3_k, None)
        except Exception:
            pass
    finally:
        con.close()
    return True


# ===== block3-mesh-alarm-v1: Entdopplung erst nach erfolgreichem Versand festschreiben =====
_B3_LK = threading.Lock()
_B3_PREV = {}


def _b3_nimm(db_path, src, sig=None):
    """Nimmt den gemerkten Vorzustand zu src (optional nur passende Signatur). Wirft nie."""
    try:
        key = (os.path.abspath(str(db_path)), str(src))
        with _B3_LK:
            lst = _B3_PREV.get(key) or []
            if not lst:
                return None
            idx = len(lst) - 1
            if sig is not None:
                idx = None
                for i in range(len(lst) - 1, -1, -1):
                    if lst[i][4] == sig:
                        idx = i
                        break
                if idx is None:
                    return None
            prev = lst.pop(idx)
            if not lst:
                _B3_PREV.pop(key, None)
            return prev
    except Exception:
        return None


def _b3_erfolg(db_path, src, sig=None):
    """Versand erfolgreich: gemerkten Vorzustand verwerfen. Wirft nie."""
    try:
        _b3_nimm(db_path, src, sig)
    except Exception:
        pass


def _b3_fehlschlag(db_path, src, sig=None):
    """Versand gescheitert: Vorzustand wiederherstellen, damit der naechste Versuch senden darf. Wirft nie."""
    try:
        prev = _b3_nimm(db_path, src, sig)
        if not prev:
            return
        had, old_ts, old_sig, new_ts, new_sig, _t = prev
        con = _db(db_path)
        try:
            row = con.execute("SELECT ts, sig FROM pushover_sent WHERE src=?", (src,)).fetchone()
            if row is None or int(row[0] or 0) != int(new_ts) or (row[1] or "") != new_sig:
                return  # inzwischen neuer Stand geschrieben: nicht anfassen
            if had:
                con.execute("UPDATE pushover_sent SET ts=?, sig=? WHERE src=?", (int(old_ts), old_sig, src))
            else:
                con.execute("DELETE FROM pushover_sent WHERE src=?", (src,))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _b3_post_ausgang(message, ok):
    """Direkter post()-Aufruf (Sonde): offenen consider-Stand gleicher Signatur bestaetigen oder zuruecksetzen. Wirft nie."""
    try:
        sig = " ".join(str(message or "").split())[:180]
        with _B3_LK:
            treffer = [(k[0], k[1]) for k, lst in _B3_PREV.items() if any(e[4] == sig for e in lst)]
        for db_path, src in treffer:
            if ok:
                _b3_erfolg(db_path, src, sig)
            else:
                _b3_fehlschlag(db_path, src, sig)
    except Exception:
        pass
'''

PSH_FLUSH_OLD = '''        for src, text in batch:
            try:
                post(cfg["user"], cfg["token"], "Lage Pi", text, priority_for(src), opener=self.opener)
            except Exception:
                self.errors += 1
'''

PSH_FLUSH_NEW = '''        for src, text in batch:
            try:
                _b3_res = post(cfg["user"], cfg["token"], "Lage Pi", text, priority_for(src), opener=self.opener)
                if _b3_res is False:
                    raise RuntimeError("post False")
            except Exception:
                self.errors += 1
                _b3_fehlschlag(self.db_path, src, " ".join(str(text or "").split())[:180])  # block3-mesh-alarm-v1
            else:
                _b3_erfolg(self.db_path, src, " ".join(str(text or "").split())[:180])  # block3-mesh-alarm-v1
'''

# ---------------------------------------------------------------- mesh bridges
MB_IMPORT_OLD = '''    _collect_my_ids, _hops, _from_id, _fh2_clean,
'''
MB_IMPORT_NEW = '''    packet_channel, _collect_my_ids, _hops, _from_id, _fh2_clean,  # block3-mesh-alarm-v1
'''

MB_OS_OLD = '''import json
import queue
import sys
'''
MB_OS_NEW = '''import json
import os  # block3-mesh-alarm-v1
import queue
import sys
'''

MB_RECV_OLD = '''            item = add_inbox(
                text, fid,
                snr=packet.get("rxSnr"),
                rssi=packet.get("rxRssi"),
                hops=_hops(packet),
                self_pkt=self_pkt,
            )
'''
MB_RECV_NEW = '''            try:
                _b3_ch = int(packet_channel(packet) or 0)  # block3-mesh-alarm-v1: Kanal wie Mesh 2
            except Exception:
                _b3_ch = 0
            item = add_inbox(
                text, fid,
                snr=packet.get("rxSnr"),
                rssi=packet.get("rxRssi"),
                hops=_hops(packet),
                self_pkt=self_pkt,
                channel=_b3_ch,
            )
'''

MB_SAVE_OLD = '''def save_inbox():
    try:
        INBOX_FILE.write_text(json.dumps(list(_inbox), ensure_ascii=False))
    except Exception as e:
        log("Inbox speichern:", e)
'''
MB_SAVE_OLD2 = '''def save_inbox():
    try:
        INBOX_FILE.write_text(json.dumps(list(_inbox), ensure_ascii=False))
    except Exception as e:
        log("Inbox speichern:", e)

'''

MB_SAVE_NEW = '''_B3_INBOX_LOCK = threading.RLock()  # block3-mesh-alarm-v1: Inbox atomar und serialisiert schreiben


def _b3_atomic_text(path, text):
    """Schreibt text nach path ueber tmp im selben Verzeichnis + flush + fsync + os.replace. Wirft bei Fehler."""
    path = str(path)
    tmp = "%s.tmp-%d-%d" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def save_inbox():
    try:
        with _B3_INBOX_LOCK:
            _b3_atomic_text(INBOX_FILE, json.dumps(list(_inbox), ensure_ascii=False))
    except Exception as e:
        log("Inbox speichern:", e)
'''

MB_CHSAVE_OLD = '''def save_channel_inbox(ch, items):
    try:
        _ch_file(ch).write_text(json.dumps(items[-INBOX_MAX:], ensure_ascii=False))
    except Exception as e:
        log("inbox save ch", ch, e)
'''
MB_CHSAVE_NEW = '''def save_channel_inbox(ch, items):
    try:
        with _B3_INBOX_LOCK:  # block3-mesh-alarm-v1
            _b3_atomic_text(_ch_file(ch), json.dumps(items[-INBOX_MAX:], ensure_ascii=False))
    except Exception as e:
        log("inbox save ch", ch, e)
'''

MB_ADD_OLD = '''    _inbox.append(item)
    save_inbox()
    items = load_channel_inbox(item["channel"])
    items.append(item)
    save_channel_inbox(item["channel"], items)
    return item
'''
MB_ADD_NEW = '''    with _B3_INBOX_LOCK:  # block3-mesh-alarm-v1: Lesen-Aendern-Schreiben je Kanal serialisiert
        _inbox.append(item)
        save_inbox()
        items = load_channel_inbox(item["channel"])
        items.append(item)
        save_channel_inbox(item["channel"], items)
    return item
'''

# ---------------------------------------------------------------- dashboard.py
DASH_NINA_OLD = '''    update_fail_counter("nina", True)
    return warnings[:8]
'''
DASH_NINA_NEW = '''    update_fail_counter("nina", True)
    try:
        # block3-mesh-alarm-v1: eigene ERH-Meldungen vor dem 8er-Limit nach vorne (Reihenfolge sonst unveraendert)
        _b3_eigen = ("LK Erlangen-H" + chr(246) + "chstadt",)
        if isinstance(warnings, list) and len(warnings) > 8:
            _b3_erh = [w for w in warnings if isinstance(w, dict)
                       and str(w.get("city") or w.get("area") or "").strip() in _b3_eigen]
            if _b3_erh:
                warnings = _b3_erh + [w for w in warnings if not any(w is e for e in _b3_erh)]
    except Exception:
        pass
    return warnings[:8]
'''

# ---------------------------------------------------------------- blackout_radar.py
BR_LOOP_OLD = '''        tot_n = 0
        targets, summary = [], []
        for level, name in LEVELS:
'''
BR_LOOP_NEW = '''        tot_n = 0
        targets, summary = [], []
        self._state_lock.acquire()  # block3-mesh-alarm-v1: _ziel_farbe/_reaktiv_bis/trend nur unter _state_lock (RLock)
        try:
          for level, name in LEVELS:
'''
BR_TREND_OLD = '''        schlecht = sum(s["gelb"] + s["rot"] for s in summary)
        if not self.trend or self.trend[-1][1] != schlecht:
            self.trend.append((now, schlecht))
        self.trend = [x for x in self.trend if now - x[0] <= 3600][-30:]
        alt = [x for x in self.trend if now - x[0] >= 900]
'''
BR_TREND_NEW = '''          schlecht = sum(s["gelb"] + s["rot"] for s in summary)
          if not self.trend or self.trend[-1][1] != schlecht:
              self.trend.append((now, schlecht))
          self.trend = [x for x in self.trend if now - x[0] <= 3600][-30:]
        finally:
            self._state_lock.release()
        alt = [x for x in self.trend if now - x[0] >= 900]
'''


def _rd(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _once(txt, old, name):
    n = txt.count(old)
    if n != 1:
        raise RuntimeError("%s: Anker fehlt oder nicht eindeutig (%d)" % (name, n))


def _marker_tail(txt, note):
    if not txt.endswith("\n"):
        txt += "\n"
    return txt + "\n# ===== %s: %s =====\n" % (MARKER, note)


PSH_EARLY_OLD = '''        cfg = load_cfg(self.cfg_path)
        if cfg.get("enabled") != "1" or not cfg.get("user") or not cfg.get("token"):
            return
'''

PSH_EARLY_NEW = '''        cfg = load_cfg(self.cfg_path)
        if cfg.get("enabled") != "1" or not cfg.get("user") or not cfg.get("token"):
            try:
                for _b3_src, _b3_text in batch:
                    _b3_fehlschlag(self.db_path, _b3_src, " ".join(str(_b3_text or "").split())[:180])
            except Exception:
                pass
            return
'''

PSH_POST_OLD = '''    opener(req, timeout=timeout).read(128)
'''

PSH_POST_NEW = '''    try:
        opener(req, timeout=timeout).read(128)
    except Exception:
        _b3_post_ausgang(message, False)  # block3-mesh-alarm-v1: direkter Aufrufer (z. B. Sonde)
        raise
    _b3_post_ausgang(message, True)
'''

def patch_pushover(txt):
    if MARKER in txt:
        if "_b3_fehlschlag" not in txt or "_b3_erfolg" not in txt:
            raise RuntimeError("pushover_push.py: Marker unvollstaendig")
        return txt, 0
    _once(txt, PSH_CONSIDER_OLD, "pushover_push.py consider")
    _once(txt, PSH_FLUSH_OLD, "pushover_push.py flush")
    _once(txt, PSH_EARLY_OLD, "pushover_push.py flush-Abbruch")
    _once(txt, PSH_POST_OLD, "pushover_push.py post")
    if "_B3_PREV" in txt or "_b3_fehlschlag" in txt:
        raise RuntimeError("pushover_push.py: fremder block3-Name vorhanden")
    txt = txt.replace(PSH_CONSIDER_OLD, PSH_CONSIDER_NEW, 1)
    txt = txt.replace(PSH_FLUSH_OLD, PSH_FLUSH_NEW, 1)
    txt = txt.replace(PSH_EARLY_OLD, PSH_EARLY_NEW, 1)
    txt = txt.replace(PSH_POST_OLD, PSH_POST_NEW, 1)
    return _marker_tail(txt, "Versand-Fehler gibt Entdopplung frei"), 1


def _patch_bridge(txt, name, mesh1):
    if MARKER in txt:
        if "_b3_atomic_text" not in txt or "_B3_INBOX_LOCK" not in txt:
            raise RuntimeError("%s: Marker unvollstaendig" % name)
        return txt, 0
    if "_B3_INBOX_LOCK" in txt or "_b3_atomic_text" in txt:
        raise RuntimeError("%s: fremder block3-Name vorhanden" % name)
    save_old = MB_SAVE_OLD if txt.count(MB_SAVE_OLD2) != 1 else MB_SAVE_OLD2
    _once(txt, save_old, name + " save_inbox")
    _once(txt, MB_CHSAVE_OLD, name + " save_channel_inbox")
    _once(txt, MB_ADD_OLD, name + " add_inbox")
    if mesh1:
        _once(txt, MB_IMPORT_OLD, name + " core-Import")
        _once(txt, MB_OS_OLD, name + " import os")
        _once(txt, MB_RECV_OLD, name + " on_receive")
        if "packet_channel" in txt:
            raise RuntimeError("%s: packet_channel bereits vorhanden" % name)
        txt = txt.replace(MB_IMPORT_OLD, MB_IMPORT_NEW, 1)
        txt = txt.replace(MB_OS_OLD, MB_OS_NEW, 1)
        txt = txt.replace(MB_RECV_OLD, MB_RECV_NEW, 1)
    elif "\nimport os\n" not in txt:
        raise RuntimeError("%s: import os fehlt" % name)
    txt = txt.replace(save_old, MB_SAVE_NEW + ("\n" if save_old.endswith("\n\n") else ""), 1)
    txt = txt.replace(MB_CHSAVE_OLD, MB_CHSAVE_NEW, 1)
    txt = txt.replace(MB_ADD_OLD, MB_ADD_NEW, 1)
    return _marker_tail(txt, "Inbox atomar" + (" + Empfangskanal" if mesh1 else "")), 1


def patch_mesh1(txt):
    return _patch_bridge(txt, "mesh_bridge.py", True)


def patch_mesh2(txt):
    return _patch_bridge(txt, "mesh_bridge_bayern.py", False)


def patch_dashboard(txt):
    if MARKER in txt:
        return txt, 0
    _once(txt, DASH_NINA_OLD, "dashboard.py fetch_nina")
    txt = txt.replace(DASH_NINA_OLD, DASH_NINA_NEW, 1)
    return txt, 1


def patch_blackout(txt):
    if MARKER in txt:
        return txt, 0
    if "self._state_lock = threading.RLock()" not in txt:
        raise RuntimeError("blackout_radar.py: _state_lock ist kein RLock")
    _once(txt, BR_LOOP_OLD, "blackout_radar.py snapshot-Schleife")
    _once(txt, BR_TREND_OLD, "blackout_radar.py snapshot-Trend")
    txt = txt.replace(BR_LOOP_OLD, BR_LOOP_NEW, 1)
    # Schleifenkoerper und Trendberechnung um 2 Leerzeichen einruecken
    start = txt.index(BR_LOOP_NEW) + len(BR_LOOP_NEW)
    end = txt.index(BR_TREND_OLD, start) + len(BR_TREND_OLD)
    block = txt[start:end]
    lines = block.split("\n")
    ind = []
    for ln in lines:
        ind.append(("  " + ln) if ln.strip() else ln)
    txt = txt[:start] + "\n".join(ind) + txt[end:]
    ind_old = ("\n" + BR_TREND_OLD).replace("\n        ", "\n          ")[1:]
    _once(txt, ind_old, "blackout_radar.py Trend eingerueckt")
    txt = txt.replace(ind_old, BR_TREND_NEW, 1)
    return _marker_tail(txt, "snapshot-Zustand unter _state_lock"), 1


PATCHERS = {
    "pushover_push.py": patch_pushover,
    "mesh_bridge.py": patch_mesh1,
    "mesh_bridge_bayern.py": patch_mesh2,
    "dashboard.py": patch_dashboard,
    "blackout_radar.py": patch_blackout,
}


def _fmg_ids():
    try:
        import pwd
        import grp
        return pwd.getpwnam("fmg").pw_uid, grp.getgrnam("fmg").gr_gid
    except Exception:
        return None


def _chown_fmg(p):
    try:
        ids = _fmg_ids()
        if ids and hasattr(os, "geteuid") and os.geteuid() == 0 and os.path.exists(p):
            os.chown(p, ids[0], ids[1])
    except Exception:
        pass


def _wr_atomic(p, txt):
    st = os.stat(p) if os.path.exists(p) else None
    tmp = p + ".tmp." + MARKER
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    if st is not None:
        try:
            shutil.copymode(p, tmp)
        except Exception:
            pass
    os.replace(tmp, p)
    _chown_fmg(p)


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(65536), b""):
            h.update(ch)
    return h.hexdigest()


def _detect_dash_port(app_dir):
    try:
        cp = os.path.join(app_dir, "config.py")
        if os.path.isfile(cp):
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", _rd(cp), re.M)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return DASH_PORT_DEFAULT


def _http_get(url, timeout=10.0):
    req = urllib.request.Request(url, headers={"User-Agent": "apply-block3-mesh-alarm-v1/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def _wait_boot(port, max_s=180):
    deadline = time.time() + max_s
    url = "http://127.0.0.1:%d/" % port
    while time.time() < deadline:
        try:
            code, body = _http_get(url, timeout=6.0)
            if code == 200 and b'id="sbLoading"' not in body:
                return True
        except Exception:
            pass
        time.sleep(2.0)
    return False


def _run(cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _svc_active(svc):
    try:
        r = _run(["systemctl", "is-active", svc], check=False)
        return (r.stdout or "").strip() == "active"
    except Exception:
        return False


def _count_tracebacks(service, since_ts):
    try:
        since_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since_ts))
        r = _run(["journalctl", "-u", service, "--since", since_str, "--no-pager"], check=False)
        return r.stdout.count("Traceback (most recent call last)")
    except Exception:
        return 0


def _compile(path):
    py_compile.compile(path, doraise=True, cfile=os.path.join(tempfile.gettempdir(), "b3chk-%d.pyc" % os.getpid()))


def _restart_all():
    for svc in SERVICES:
        _run(["systemctl", "restart", svc], check=False)


def apply_live(app_dir=DEFAULT_APP_DIR, backup_base=DEFAULT_BACKUP_BASE, restart=True):
    paths = {fn: os.path.join(app_dir, fn) for fn in FILES}
    new_txt = {}
    changes = {}
    try:
        for fn in FILES:
            if not os.path.isfile(paths[fn]):
                print("FEHLER: Datei fehlt: %s (nichts geaendert)" % paths[fn], file=sys.stderr)
                return 2
        for fn in FILES:
            try:
                new_txt[fn], changes[fn] = PATCHERS[fn](_rd(paths[fn]))
            except Exception as ex:
                print("FEHLER: %s (nichts geaendert)" % ex, file=sys.stderr)
                return 2
        with tempfile.TemporaryDirectory() as tmp:
            for fn in FILES:
                fp = os.path.join(tmp, fn)
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(new_txt[fn])
                _compile(fp)
        ch_txt = ",".join("%s:%d" % (fn[:-3], changes[fn]) for fn in FILES)
        if not any(changes.values()):
            print("OK %s: bereits installiert, 0 Aenderungen, changes=%s" % (MARKER, ch_txt))
            return 0
        if not all(changes.values()):
            print("FEHLER: Teilinstallation erkannt (%s), nichts geaendert" % ch_txt, file=sys.stderr)
            return 2
        ts = time.strftime("%Y%m%d-%H%M%S")
        bdir = os.path.join(backup_base, "%s-%s" % (MARKER, ts))
        os.makedirs(bdir, exist_ok=True)
        _chown_fmg(bdir)
        for fn in FILES:
            shutil.copy2(paths[fn], os.path.join(bdir, fn))
            _chown_fmg(os.path.join(bdir, fn))
    except Exception as ex:
        print("FEHLER vor Aenderung: %s: %s (nichts geaendert)" % (type(ex).__name__, ex), file=sys.stderr)
        return 2

    def rollback(reason):
        print("ROLLBACK (%s) aus %s ..." % (reason, bdir), file=sys.stderr)
        try:
            for fn in FILES:
                bp = os.path.join(bdir, fn)
                if os.path.isfile(bp):
                    shutil.copy2(bp, paths[fn])
                    _chown_fmg(paths[fn])
            if restart:
                _restart_all()
                _wait_boot(_detect_dash_port(app_dir), max_s=120)
        except Exception as ex:
            print("ROLLBACK-Fehler: %s" % ex, file=sys.stderr)
        return 1

    try:
        for fn in FILES:
            _wr_atomic(paths[fn], new_txt[fn])
        if os.environ.get("BLOCK3_TEST_BREAK_COMPILE") == "1":
            with open(paths["blackout_radar.py"], "a", encoding="utf-8") as f:
                f.write("\ndef _b3_broken(:\n")
        for fn in FILES:
            _compile(paths[fn])
        if not restart:
            print("OK %s: ohne Neustart, changes=%s, backup=%s" % (MARKER, ch_txt, bdir))
            return 0
        t_restart = time.time()
        _restart_all()
        port = _detect_dash_port(app_dir)
        if not _wait_boot(port, max_s=180):
            return rollback("Dashboard-Boot-Timeout auf Port %d" % port)
        bad = [svc for svc in SERVICES if not _svc_active(svc)]
        if bad:
            time.sleep(5)
            bad = [svc for svc in SERVICES if not _svc_active(svc)]
        if bad:
            return rollback("Dienst nicht active: %s" % ",".join(bad))
        codes = {}
        for ep in CHECK_EPS:
            c, body = _http_get("http://127.0.0.1:%d%s" % (port, ep), timeout=30.0)
            codes[ep] = c
            if c != 200:
                return rollback("HTTP %s -> %d" % (ep, c))
            if ep.startswith("/api/"):
                json.loads(body.decode("utf-8", "replace"))
        tbs = {svc: _count_tracebacks(svc, t_restart) for svc in SERVICES}
        tb = sum(tbs.values())
        if tb > 0:
            return rollback("neue Tracebacks: %s" % ",".join("%s=%d" % kv for kv in tbs.items()))
        print("OK %s: port=%d, dienste=%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            MARKER, port, "/".join("%s:active" % s for s in SERVICES),
            "/".join("%s:%d" % (k, v) for k, v in codes.items()), tb, ch_txt, bdir))
        return 0
    except Exception as ex:
        return rollback("%s: %s" % (type(ex).__name__, ex))


if __name__ == "__main__":
    try:
        app_dir = os.environ.get("BLOCK3_APP_DIR") or DEFAULT_APP_DIR
        backup_base = os.environ.get("BLOCK3_BACKUP_BASE") or DEFAULT_BACKUP_BASE
        restart = os.environ.get("BLOCK3_NO_RESTART") != "1"
        sys.exit(apply_live(app_dir, backup_base, restart=restart))
    except Exception as ex:
        print("FEHLER: %s: %s" % (type(ex).__name__, ex), file=sys.stderr)
        sys.exit(1)
