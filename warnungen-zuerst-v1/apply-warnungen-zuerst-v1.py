#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotenter Installer warnungen-zuerst-v1: NINA/DWD sofort beim Start, alte aktive Warnungen gekennzeichnet ungeprueft, freq/ping bei SIGTERM."""
import datetime
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

PATCH_ID = "warnungen-zuerst-v1"
APP_DIR = Path(os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard"))
BACKUP_ROOT = Path(os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH = "prepper-dashboard.service"
WAIT_S = float(os.environ.get("PREPPER_HEALTH_WAIT", "150"))
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"

DASH_BASE = "e68c85fd97eb15a9"
DASH_TARGET = "dc3747770a596027"
LAGE_BASE = "9799c376b53b01fe"
LAGE_TARGET = "9799c376b53b01fe"
FC_BASE = "88fdb795ce36ca0c"
FC_TARGET = "1693f5b2884e3793"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sha16(data):
    return sha(data)[:16]


def run_cmd(cmd, timeout=90):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        if p.returncode != 0:
            raise RuntimeError("%s -> %s %s" % (" ".join(cmd), p.returncode, (p.stdout or "")[-300:]))
        return (p.stdout or "").strip()
    except Exception:
        raise


def atomic_write(path, data, mode=0o644, uid=None, gid=None):
    path = Path(path)
    tmp = path.with_name(path.name + ".warnungenzuerstv1.tmp")
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, mode)
        if uid is not None and gid is not None:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def compile_python_strict(path):
    """Kompiliert mit python -W error::SyntaxWarning -m py_compile."""
    try:
        p = subprocess.run(
            [sys.executable, "-W", "error::SyntaxWarning", "-m", "py_compile", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )
        if p.returncode != 0:
            raise RuntimeError("Compile/SyntaxWarning %s: %s" % (Path(path).name, (p.stdout or "").strip()[-300:]))
    except Exception:
        raise


def detect_port():
    try:
        cfg = APP_DIR / "config.py"
        if cfg.is_file():
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*PORT\s*=\s*(\d+)", txt, re.M)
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
            raw = resp.read()
            return resp.getcode(), raw.decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return exc.code, raw.decode("utf-8", errors="replace"), str(exc)
    except Exception as exc:
        return 0, "", "%s: %s" % (type(exc).__name__, exc)


def rep_once(src, old, new, label):
    n = src.count(old)
    if n != 1:
        raise RuntimeError(f"{label}: expected 1 match, got {n}")
    return src.replace(old, new, 1)


WZ_BLOCK = r'''

# ===== warnungenZuerstV1: NINA/DWD sofort beim Start abrufen; alte aktive Warnungen nur gekennzeichnet "ungeprueft"; freq/ping bei SIGTERM sichern =====
import html as _wz_html
import re as _wz_re
import threading as _wz_th
import time as _wz_time
from datetime import datetime as _wz_dt

_WZ = {"started": False, "res": {"nina": None, "dwd": None}, "t": {}}
_WZ_LOCK = _wz_th.Lock()


def _wz_fresh(which):
    """True, sobald in diesem Lauf ein erfolgreicher Abruf der Quelle im Zwischenspeicher steht."""
    try:
        with _AL_LOCK:
            return _AL["ok_at"].get(which) is not None
    except Exception:
        return False


def _wz_fetch(which):
    """Ein frueher Abruf ueber dieselbe Funktion wie bisher. Nur Erfolg kommt in den Zwischenspeicher; kein Mesh, kein Pushover."""
    try:
        with _AL_RUN_LOCK:
            with _AL_LOCK:
                slot, t = _AL["slot"][which], _AL["t"][which]
                age = None if t is None else _al_time.monotonic() - t
                cached = slot is not None and age is not None and 0 <= age <= ALARM_FRESH_S
            if cached:
                return "schon vorhanden"
            fn = fetch_nina if which == "nina" else fetch_dwd_warnungen
            t0 = _al_time.monotonic()
            try:
                raw = fn()
            except Exception as e:
                raw = None
                print("warnungenZuerst %s:" % which, e, flush=True)
            ok = bool(_alarm_ok(which, raw)) and not (which == "dwd" and not isinstance(raw, dict))
            if which == "dwd" and isinstance(raw, dict) and not raw:
                ok = False
            if not ok:
                return "fehler"
            built = _alarm_build(which, raw, globals().get("data_store"))
            _alarm_store(which, built, dur=_al_time.monotonic() - t0, ok=True)
            try:
                ds = globals().get("data_store")
                if isinstance(ds, dict) and ds.get("last_full_update"):
                    ds[_AL_KEYS[which]] = _al_copy.deepcopy(built)
            except Exception as e:
                print("warnungenZuerst Uebernahme %s:" % which, e, flush=True)
            return "ok %.1f s" % (_al_time.monotonic() - t0)
    except Exception as e:
        print("warnungenZuerst %s:" % which, e, flush=True)
        return "fehler"


def _wz_run():
    for which in ("nina", "dwd"):
        try:
            r = _wz_fetch(which)
        except Exception as e:
            r = "fehler %s" % e
        with _WZ_LOCK:
            _WZ["res"][which] = r
            _WZ["t"][which] = _wz_time.time()
        print("warnungenZuerst %s: %s" % (which, r), flush=True)


def warnungen_zuerst_start():
    try:
        if _WZ["started"]:
            return
        _WZ["started"] = True
        _wz_th.Thread(target=_wz_run, name="warnungenZuerst", daemon=True).start()
    except Exception as e:
        print("warnungenZuerst Start:", e, flush=True)


def _wz_stand(updated):
    try:
        s = str(updated or "").strip()
        if len(s) >= 16 and s[13] == ":":
            return s[11:16]
        return ""
    except Exception:
        return ""


def _wz_keep(key):
    try:
        rec = (_KEEP_MEM or {}).get(key) or {}
        return rec.get("payload"), rec.get("updated") or ""
    except Exception:
        return None, ""


def _wz_visible(v):
    try:
        f = globals().get('nina_visible')
        if not callable(f):
            import nina_calm as _wz_nc
            f = _wz_nc.nina_visible
        return f(v)
    except Exception:
        return v if isinstance(v, list) else []


def _wz_nina_old_active():
    try:
        payload, upd = _wz_keep("nina")
        if not isinstance(payload, list) or not payload:
            return [], upd
        vis = _wz_visible(payload)
        out = []
        for w in vis if isinstance(vis, list) else []:
            if isinstance(w, dict):
                if w.get("cancel"):
                    continue
                t = str(w.get("title") or "").strip()
                if t.lower().startswith("aufhebung"):
                    continue
                out.append(w)
        return out, upd
    except Exception as e:
        print("warnungenZuerst keep nina:", e, flush=True)
        return [], ""


def _wz_dwd_end_ok(it):
    try:
        e = str((it or {}).get("end") or "").strip()
        if not e:
            return True
        return _wz_dt.strptime(e, "%d.%m.%Y %H:%M") > _wz_dt.now()
    except Exception:
        return True


def _wz_dwd_old_active():
    try:
        payload, upd = _wz_keep("dwd_warn")
        items = payload.get("items") if isinstance(payload, dict) else None
        out = []
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            try:
                lvl = int(it.get("level") or 0)
            except Exception:
                lvl = 0
            if lvl > 0 and _wz_dwd_end_ok(it):
                out.append(it)
        return out, upd
    except Exception as e:
        print("warnungenZuerst keep dwd:", e, flush=True)
        return [], ""


def _wz_cached_fresh(which):
    try:
        with _AL_LOCK:
            slot = _AL["slot"][which]
            ok = _AL["ok_at"].get(which) is not None
        if ok and isinstance(slot, dict):
            return slot.get("value")
        return None
    except Exception:
        return None


def _wz_esc(x):
    try:
        return _wz_html.escape(str(x if x is not None else ""))
    except Exception:
        return ""


def _wz_mark(updated):
    st = _wz_stand(updated)
    return "ungeprüft · Stand %s" % st if st else "ungeprüft"


_WZ_BOX = ('<div id="wzWarn" style="max-width:520px;margin:14px auto 0;background:#111827;border:1px solid #334155;'
           'border-radius:14px;padding:12px 14px;font-size:13px;line-height:1.45;overflow-wrap:anywhere;word-break:break-word">%s</div>')


def _wz_nina_lines(items, color):
    rows = []
    for w in items[:8]:
        rows.append('<div style="color:%s;padding:3px 0">%s: %s</div>' % (color, _wz_esc(w.get("city")), _wz_esc(w.get("title"))))
    return "".join(rows)


def _wz_dwd_lines(items):
    rows = []
    for it in items[:8]:
        try:
            lvl = int(it.get("level") or 0)
        except Exception:
            lvl = 0
        col = "#ef4444" if lvl >= 4 else ("#f97316" if lvl >= 3 else ("#eab308" if lvl >= 2 else "#84cc16"))
        rows.append('<div style="padding:3px 0"><b>%s</b><span style="color:%s"> · St. %d</span> %s</div>' % (
            _wz_esc(it.get("name")), col, lvl, _wz_esc(it.get("event") or it.get("headline") or "")))
    return "".join(rows)


def _wz_loader_block():
    """Block fuer die Ladeanzeige: frische Warnungen, sonst alte aktive gekennzeichnet; alte Entwarnung nie als aktuell."""
    parts = []
    try:
        if _wz_fresh("nina"):
            v = _wz_cached_fresh("nina")
            vis = _wz_visible(v) if isinstance(v, list) else []
            act = [w for w in vis if isinstance(w, dict) and not w.get("cancel")]
            if act:
                parts.append('<div style="font-weight:600">NINA Warnungen</div>' + _wz_nina_lines(act, "#f97316"))
        else:
            act, upd = _wz_nina_old_active()
            if act:
                parts.append('<div style="font-weight:600;color:#fbbf24">NINA · %s</div>' % _wz_esc(_wz_mark(upd)) + _wz_nina_lines(act, "#f97316"))
    except Exception as e:
        print("warnungenZuerst Ladeanzeige NINA:", e, flush=True)
    try:
        if _wz_fresh("dwd"):
            v = _wz_cached_fresh("dwd")
            items = [it for it in ((v or {}).get("items") or []) if isinstance(it, dict) and int(it.get("level") or 0) > 0] if isinstance(v, dict) else []
            if items:
                parts.append('<div style="font-weight:600;margin-top:6px">DWD Warnungen</div>' + _wz_dwd_lines(items))
        else:
            act, upd = _wz_dwd_old_active()
            if act:
                parts.append('<div style="font-weight:600;margin-top:6px;color:#fbbf24">DWD · %s</div>' % _wz_esc(_wz_mark(upd)) + _wz_dwd_lines(act))
    except Exception as e:
        print("warnungenZuerst Ladeanzeige DWD:", e, flush=True)
    if not parts:
        return ""
    return _WZ_BOX % "".join(parts)


def _wz_tile_note(updated, body):
    return ('<div data-wz="1" style="font-size:12px;color:#fbbf24;margin:4px 0;overflow-wrap:anywhere">%s</div>' % _wz_esc(_wz_mark(updated))) + body


def _wz_fix_nina_tile(body):
    try:
        if _wz_fresh("nina") or 'data-wz="1"' in body:
            return body
        anchor = '<div class="title">NINA Warnungen</div>'
        i = body.find(anchor)
        if i < 0:
            return body
        act, upd = _wz_nina_old_active()
        ins = ""
        if act:
            seg_end = body.find('<div class="card', i + len(anchor))
            seg = body[i:seg_end if seg_end > 0 else i + 6000]
            shown = 'ninaCalm' in seg and 'Keine aktiven Warnungen' not in seg
            ins = _wz_tile_note(upd, "" if shown else _wz_nina_lines(act, "#f97316"))
            j = body.find('<div class="online">Keine aktiven Warnungen</div>', i)
            k = body.find('<div class="small">Alle NINA-Meldungen sind aktuell unauffällig.</div>', i)
            if 0 <= j < i + 6000:
                body = body[:j] + body[j:].replace('<div class="online">Keine aktiven Warnungen</div>', "", 1)
            if 0 <= k < i + 6000:
                body = body[:k] + body[k:].replace('<div class="small">Alle NINA-Meldungen sind aktuell unauffällig.</div>', "", 1)
        else:
            ins = _wz_tile_note(upd, "")
            j = body.find('<div class="online">Keine aktiven Warnungen</div>', i)
            if 0 <= j < i + 6000:
                body = body[:j] + body[j:].replace('<div class="online">Keine aktiven Warnungen</div>', '<div class="online" style="color:#94a3b8">Warnlage ungeprüft</div>', 1)
            k = body.find('<div class="small">Alle NINA-Meldungen sind aktuell unauffällig.</div>', i)
            if 0 <= k < i + 6000:
                body = body[:k] + body[k:].replace('<div class="small">Alle NINA-Meldungen sind aktuell unauffällig.</div>', "", 1)
        return body[:i + len(anchor)] + ins + body[i + len(anchor):]
    except Exception as e:
        print("warnungenZuerst NINA-Kachel:", e, flush=True)
        return body


def _wz_fix_dwd_tile(body):
    try:
        if _wz_fresh("dwd") or 'data-wzd="1"' in body:
            return body
        anchor = '<div class="title">⚠️ DWD Warnungen</div>'
        i = body.find(anchor)
        if i < 0:
            return body
        act, upd = _wz_dwd_old_active()
        note = '<div data-wzd="1" style="font-size:12px;color:#fbbf24;margin:4px 0;overflow-wrap:anywhere">%s</div>' % _wz_esc(_wz_mark(upd))
        seg_end = body.find('<div class="card', i + len(anchor))
        seg = body[i:seg_end if seg_end > 0 else i + 8000]
        shown = bool(act) and 'Keine lokalen DWD-Warnungen' not in seg and 'St. ' in seg
        ins = note + (_wz_dwd_lines(act) if act and not shown else "")
        if act:
            j = body.find('<div class="small">Keine lokalen DWD-Warnungen</div>', i)
            if 0 <= j < i + 8000:
                body = body[:j] + body[j:].replace('<div class="small">Keine lokalen DWD-Warnungen</div>', "", 1)
        else:
            j = body.find('<div class="small">Keine lokalen DWD-Warnungen</div>', i)
            if 0 <= j < i + 8000:
                body = body[:j] + body[j:].replace('<div class="small">Keine lokalen DWD-Warnungen</div>', '<div class="small" style="color:#94a3b8">Warnlage ungeprüft</div>', 1)
            m = _wz_re.search(r'(<div class="big"[^>]*>)Stufe 0(</div>)', body[i:i + 1500])
            if m:
                a0 = i + m.start()
                body = body[:a0] + m.group(1) + 'Stufe –' + m.group(2) + body[i + m.end():]
        return body[:i + len(anchor)] + ins + body[i + len(anchor):]
    except Exception as e:
        print("warnungenZuerst DWD-Kachel:", e, flush=True)
        return body


def _wz_after(resp):
    try:
        from flask import request as _wz_req
        if _wz_req.method != "GET" or resp.status_code != 200 or resp.direct_passthrough:
            return resp
        if resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":
            return resp
        path = _wz_req.path or ""
        body = None
        if _SB.get("loading"):
            body = resp.get_data(as_text=True)
            if "Dashboard startet" in body and 'id="wzWarn"' not in body and "</body>" in body:
                blk = _wz_loader_block()
                if blk:
                    body = body.replace("</body>", blk + "</body>", 1)
                    resp.set_data(body)
                return resp
        if path == "/" and not _wz_fresh("nina"):
            body = resp.get_data(as_text=True) if body is None else body
            nb = _wz_fix_nina_tile(body)
            if nb != body:
                resp.set_data(nb)
                body = nb
        if path in ("/umwelt", "/system") and not _wz_fresh("dwd"):
            body = resp.get_data(as_text=True) if body is None else body
            nb = _wz_fix_dwd_tile(body)
            if nb != body:
                resp.set_data(nb)
    except Exception as e:
        print("warnungenZuerst Anzeige:", e, flush=True)
    return resp


try:
    if not any(getattr(f, "__name__", "") == "_wz_after" for f in app.after_request_funcs.get(None, [])):
        app.after_request(_wz_after)
except Exception as _wz_e:
    print("warnungenZuerst Anzeige-Haken:", _wz_e, flush=True)


def _wz_rs_freq_ping():
    try:
        ok = save_freq_ping_history(force=True)
        return "gespeichert" if ok else "nichts zu speichern"
    except Exception as e:
        return "FEHLER %s" % str(e)[:120]


try:
    if isinstance(globals().get("RS_ITEMS"), list) and not any(n == "kurvenV1 freq_ping_history.json" for n, _f in RS_ITEMS):
        RS_ITEMS.append(("kurvenV1 freq_ping_history.json", _wz_rs_freq_ping))
except Exception as _wz_e2:
    print("warnungenZuerst relStop:", _wz_e2, flush=True)
# ===== /warnungenZuerstV1 =====
'''


def patch_dashboard(src):
    if "warnungenZuerstV1" in src:
        return src
    anchor = chr(10) + 'if __name__ == "__main__":' + chr(10) + '    # sourceWatch final'
    if src.count(anchor) != 1:
        raise RuntimeError('Einfuegestelle vor __main__ nicht eindeutig')
    src = src.replace(anchor, WZ_BLOCK + anchor, 1)
    old = '    kurven_v1_boot()  # kurvenV1: Strom/Freq+Ping/Pegel-Cache vor erstem Voll-Update laden' + chr(10) + '    _sb_start_updates()'
    if src.count(old) != 1:
        raise RuntimeError('Boot-Stelle kurven_v1_boot nicht eindeutig')
    return src.replace(old, '    kurven_v1_boot()  # kurvenV1: Strom/Freq+Ping/Pegel-Cache vor erstem Voll-Update laden' + chr(10) + '    warnungen_zuerst_start()  # warnungenZuerstV1: NINA/DWD sofort, parallel zum ersten Voll-Update' + chr(10) + '    _sb_start_updates()', 1)


def patch_lage_pages(src):
    return src


def patch_fullcheck(src):
    out = src
    if 'DASH_SHA16="' + DASH_BASE + '"' in out:
        out = out.replace('DASH_SHA16="' + DASH_BASE + '"', 'DASH_SHA16="' + DASH_TARGET + '"', 1)
    old_lage = 'LAGE_SHA16="' + chr(36) + '{FC_LAGE_SHA16:-' + LAGE_BASE + '}"'
    new_lage = 'LAGE_SHA16="' + chr(36) + '{FC_LAGE_SHA16:-' + LAGE_TARGET + '}"'
    if old_lage in out:
        out = out.replace(old_lage, new_lage, 1)
    return out


def health_check():
    if os.environ.get("PREPPER_SKIP_HEALTH") == "1":
        return
    port = detect_port()
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + WAIT_S
    last_err = ""
    # Warten bis sysBoot/Server bereit ist (bis 150 s)
    while time.time() < deadline:
        code, body, err = fetch_url(base + "/api/ping/history", timeout=10)
        if code == 200 and '"history"' in body:
            break
        last_err = err or ("HTTP %s" % code)
        time.sleep(2.0)
    else:
        raise RuntimeError("Server/sysBoot nicht bereit nach %ds (%s)" % (int(WAIT_S), last_err))

    # Alle betroffenen Seiten + neue APIs pruefen
    for route in ("/", "/pegel", "/energie", "/lokale-energie", "/adsb", "/umwelt"):
        code, body, err = fetch_url(base + route, timeout=25)
        if code != 200 or len(body) < 200:
            raise RuntimeError("Healthcheck %s fehlgeschlagen: code=%s len=%d err=%s" % (route, code, len(body), err))
    for api_route in ("/api/pegel/series", "/api/ping/history"):
        code, body, err = fetch_url(base + api_route, timeout=15)
        if code != 200:
            raise RuntimeError("Healthcheck %s fehlgeschlagen: code=%s err=%s" % (api_route, code, err))
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("kein JSON-Objekt")
        except Exception as exc:
            raise RuntimeError("Healthcheck %s ungueltiges JSON: %s" % (api_route, exc))


def rollback(backup, originals, meta):
    errs = []
    for path, data in originals.items():
        try:
            m = meta[path]
            atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
            if Path(path).read_bytes() != data:
                errs.append("Verify-Rollback %s" % path)
        except Exception as exc:
            errs.append("%s: %s" % (path, exc))
    if not SKIP_SYSTEMD:
        try:
            run_cmd(["systemctl", "restart", DASH], timeout=90)
        except Exception as exc:
            errs.append("systemctl restart: %s" % exc)
    if errs:
        print("ROLLBACK-WARNUNG: " + "; ".join(errs), file=sys.stderr)
    else:
        print("Rollback erfolgreich aus %s" % backup, file=sys.stderr)


def main():
    lockfile = None
    try:
        BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
        lockpath = BACKUP_ROOT / (".%s.lock" % PATCH_ID)
        lockfile = open(lockpath, "w")
        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        dash_p = APP_DIR / "dashboard.py"
        lage_p = APP_DIR / "lage_pages.py"
        if not dash_p.is_file() or not lage_p.is_file():
            raise RuntimeError("dashboard.py oder lage_pages.py fehlt in %s" % APP_DIR)

        dash_orig = dash_p.read_bytes()
        lage_orig = lage_p.read_bytes()
        dash_h = sha16(dash_orig)
        lage_h = sha16(lage_orig)

        fc_orig = FULLCHECK.read_bytes() if FULLCHECK.is_file() else None
        fc_h = sha16(fc_orig) if fc_orig is not None else None

        # Idempotenz-Pruefung
        if dash_h == DASH_TARGET and lage_h == LAGE_TARGET:
            if fc_orig is None or fc_h == FC_TARGET:
                print("OK %s bereits installiert (dashboard=%s lage=%s)" % (PATCH_ID, dash_h, lage_h))
                return 0

        if dash_h != DASH_BASE:
            raise RuntimeError("Basis-Hash dashboard.py unerwartet: %s (erwartet %s)" % (dash_h, DASH_BASE))
        if lage_h != LAGE_BASE:
            raise RuntimeError("Basis-Hash lage_pages.py unerwartet: %s (erwartet %s)" % (lage_h, LAGE_BASE))

        dash_new = patch_dashboard(dash_orig.decode("utf-8")).encode("utf-8")
        lage_new = patch_lage_pages(lage_orig.decode("utf-8")).encode("utf-8")

        if sha16(dash_new) != DASH_TARGET:
            raise RuntimeError("Ziel-Hash dashboard.py weicht ab: %s != %s" % (sha16(dash_new), DASH_TARGET))
        if sha16(lage_new) != LAGE_TARGET:
            raise RuntimeError("Ziel-Hash lage_pages.py weicht ab: %s != %s" % (sha16(lage_new), LAGE_TARGET))

        originals = {str(dash_p): dash_orig, str(lage_p): lage_orig}
        planned = {str(dash_p): dash_new, str(lage_p): lage_new}

        if fc_orig is not None:
            fc_new = patch_fullcheck(fc_orig.decode("utf-8")).encode("utf-8")
            if fc_new != fc_orig:
                originals[str(FULLCHECK)] = fc_orig
                planned[str(FULLCHECK)] = fc_new

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUP_ROOT / ("%s-%s" % (PATCH_ID, stamp))
        backup.mkdir(parents=True, exist_ok=True)
        meta = {}
        for path, data in originals.items():
            st = os.stat(path)
            meta[path] = {"mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid}
            (backup / Path(path).name).write_bytes(data)

        try:
            for path, data in planned.items():
                m = meta[path]
                atomic_write(path, data, mode=m["mode"], uid=m["uid"], gid=m["gid"])
                if Path(path).read_bytes() != data:
                    raise RuntimeError("Schreibpruefung fehlgeschlagen: %s" % path)
            compile_python_strict(dash_p)
            compile_python_strict(lage_p)
            if os.environ.get("PREPPER_FORCE_ROLLBACK_TEST") == "1":
                raise RuntimeError("simulierter Fehler fuer Rollback-Test")
            if not SKIP_SYSTEMD:
                run_cmd(["systemctl", "restart", DASH], timeout=90)
            health_check()
            print("OK %s installiert" % PATCH_ID)
            print("backup=%s" % backup)
            print("dashboard.py sha16=%s" % sha16(dash_p.read_bytes()))
            print("lage_pages.py sha16=%s" % sha16(lage_p.read_bytes()))
            if FULLCHECK.is_file():
                print("fullcheck.sh sha16=%s" % sha16(FULLCHECK.read_bytes()))
            return 0
        except BaseException as exc:
            print("FEHLER: %s: %s - Rollback" % (type(exc).__name__, exc), file=sys.stderr)
            rollback(backup, originals, meta)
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
