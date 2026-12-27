#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-prepper-dns-unbound-v6.py  (Marker prepper-dns-unbound-v6)

Kachel "DNS & UNBOUND" auf /pi von BND-Prepper im Klartext-Layout:
- dns_unbound.py v4: reicht Antwortzeit, Notfall-Puffer (num.expired),
  Manipulationsschutz, RAM und Log-Schutz durch; Trend-Pfeile im Speicher,
  Verlauf nur bei neuem Raspy2-Zeitstempel.
- lage_pages.py: DNS-Kachel rein marker-basiert ersetzt (zwischen
  <div class="card" id="dnsUnboundCard"> und dem Endmarker v1/v2/v3),
  neuer Endmarker prepper-dns-unbound-v4. Kein Gesamt-Hash der Datei.
- zusatzinfo.py: neue Regel pi.dns (ganze DNS-Kachel klappbar, Standard zu,
  Zustand persistent, bei Gelb/Rot automatisch offen, Kopf + Status-Pills
  bleiben sichtbar).
dashboard.py bleibt unberuehrt. Backup, py_compile, Neustart
prepper-dashboard, Healthcheck /, /pi, /api/dns-unbound bis 90 s.
Bei Fehler Rollback aller geaenderten Dateien. Idempotent.

Aufruf: sudo python3 apply-prepper-dns-unbound-v4.py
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

PATCH_ID = "prepper-dns-unbound-v6"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
ENDPOINTS = ("/", "/pi", "/api/dns-unbound")

MODULE_BLOB = (
    'eNqdGmtznLb2O79Cl07vQLvgR+K0d6fujJsmN7lxHmM77Z3rehgWxC5dFqgk1nYy+e/3HAmBAO3a'
    'qT/YRjo6Ou8XfPOPg4azg0VeHtByS+p7sarKJ843JPguIEmV5uVyThqRBT/iiuO6blryqCkXVVOm'
    'YX1PiPc2ZmvKSM1oXVMWwH7Q7gfbZ77jbJ/NCaN5shIkzSn5kAerqqDBedxkn2guiFfnuBA2tcg3'
    'NOI0IYtPtyFRy5GxvK1KZwFo8QouYtFwsj3xSVxwC3DasGQVkndVSWfklpYlKSUNlG1yIWixiFkI'
    'xJ3MSdkw8jtlAuCQwI+KeFKtSkronaBlSlN5X85FnnBS5DQD8JCcleK2YgK5CK4YwDkeo0nDeF6V'
    'kSRE4KpPFgXNF2JGfqtYvAjO1qKJi5zngIR4rawikF9GRbLyZ867SmRxUQQfmgwuIh69q3NGU39G'
    'Ls7eEqTtvFoGl8mqEZ+ANZbSUrG7pErQyNjTTuoGmTMyxl02m7DH/zYu87opgNWq5FxeMHMsl4Im'
    'yFgTTxQNEnQBhCQgP0GkXIIPGc0L6nhJnKxoREvBcsqVdGbEKrOQ/EZZATYi1bOgOSlpQzfORczr'
    '++Pgf8AMF3RT02ImIfINuayRXyrV+mRgc+eUlUAmEPKSFimwbaP/WNHveKIScREpUle5iOoE5NYa'
    '2J7VNDpazchYnTNHr6ijG7qJNosebiAR4PpcGRdRfJKyAoluj8CCc5Y6FspIDLRrfxzuNBTUUFab'
    'DZiH9xKUvoiTtQ/SeVUVIBdYZTROg6os7sllKwSQS+ug5PvOE1ALv7z7NVA0Od5KiHp+cHD0r+Pw'
    '6NmP4dEPP4ZP5j/+8OzkQMky/JNXpU+yBiSN4n+DZBXE/fXdJfmnxupKtAd1HjoBQcVXjSDH4Qnh'
    'M/IUfpPXZfCWbip2HzzH8wTcllytJMnnVbLGY7+AWbxDLVMmtb3AUJSLOeFxgybIyX8u37+TJ6v1'
    'KYiAUzQ3QBeDS6oFxPOG5iV5kZdZ0XAu6ZJWEy9pcAn4KHEP3JBcABRFSZVpzNJFvijySqwoUAJh'
    '0clYtYGIWRQ0kd4DFlmD14Gc/2qo0z6gYPT/QvICAbZbACHo/xtWFPkiZHiYC1DZ+8srckrcgcxd'
    '5+PFOa4+SiGuc/X67Yv3H6+iSzgDknaenz1/9UI+PT0JD52XZ6/Po9GaE52/f/4GnjpqQxS+5zsK'
    'EnY+u4K7c3IYHs6Im8YihgeMul+cV68vr6K3Z/8FoKNjJ8JHCc9ZEskzKji7TAh4kILyNvFdQctT'
    'fdT/4jhOSjMSQaDytv7cIfAj2L36B3/yjGxJziUyUkEk4Ll09oR62xlZVFXh98D4w6hoWCnhu/UM'
    'CMuKKhZwh4k5I/+ADUSbEbART8G4YCouhMv2KZCPj7ilXcvkAr1LaC3IC/kHLGbu2I623MugGIGg'
    'PIiVM0y22whSiGgvBQM0ojwklc2SrumKwT5ZF2i3TKZJCN8lZD9gdtlA+FqyinI+2vueHJMNBxCI'
    '/2DMkE3QvCdi3+KZU3J9RzKQzp2UTkcWCuz6xkcJ3qFuykpIdm6ug5P5jSngBGN3rzwERMxWWboZ'
    'ZCa324m3S6QS7QJO+OSg1QfYj1rxxxf9hGfsqJdVlbpj+J/lHSCQ8NB+ahEbh6ZUPqjiFrZVMhQb'
    'LE5EtD3xIBj2qn0D1cunGJRRymiPCaxNg63SwS4pbqck+FmK0u90hkEQfW6UZDeG+7Xpv1/QuUuv'
    'mKy7LN5gdumhi2p5PFmc1GNdUJgYUrMAAoHfcEnBl9pU5krbMVx5CoDVWiJ8QiGIk89fOnz83sTH'
    '77FM2I1O7+/CxtBZZPBpFurEVJJDQ4MTrUGPbKbD1F2+FxVo7toCcQNY8lJ4DKXggYf7/aXazRQX'
    'g9BD78Z8aLUPqad3dur78x31FgSSZr2uKaV3fo95D4l1NrliXE2NiK0zO7E9Js2sDYEkttvQ1NaZ'
    '36PeR+3KNDNl77vNTO/vMrOm1hTXq5b13nWGTAOolekexejWyI5KsT+B0HJoar+/rZMD1D649PMp'
    'ObTIBDPBWmaCLkyMAsQoSW41yfxeUrw26Bvn9uHJwWnN8Pg4srgeOsxW+ct2j3Z3R+065twxwjfg'
    '17E7ruviXqVpjvQYdWYfyHVLgxHczNcgNwHZFmrYBdbqg46HTDseX/ZYsrMinAKKcm+KHueVbh/F'
    '1tRQslGVL42gh7EKE7knq7ZrWaLdDMOcZm+oF6jtTL+AMm+okgGBw0OoJPhP6gdXxnaHD4ZvAUhb'
    '3lkscb8eh/dODvb367IEH6EQbIXR1q83U4RTyqcw+DNChGUMS5wdUFL2IRgYRfsFRVnTgj85/qAW'
    'ZbnGsIi7sWpWSh2rKTjno88fj8Jsd94oAgH2eh4c3TxU+4GJTPiQ7iPFYRS8Ozluy2DmD4mWxvCo'
    'Imxii/tpGpWf+81rHCoAtQ4VVZYVUJF70LRCC4HJh6ZRrOu9Fv5zh82t1lA8qea1X+z4teytKo6l'
    'GPaMxipcVzFY5oLh1f71/OjZ4Y0B0JMCUOiMBm0GmC7A5lBVQlTJtz0JxMV+E58Riq7jspQZYDCX'
    '0JWggbLNjl+BEVpFOUI6WvU156KAzjRiAL7jmiWLt7m4l/ckwIMNpq0HJUjdRBhwo8QsdmPk/Fo9'
    '9r/BGLuMbcNax2yNSsezpswtE51J1e3aZk/7oVJDMBPNRTvre9c2q3oIqp1dTcF2thyGTQ5bD4OZ'
    'nSSOWo1+w9KHTIQz6Ud2k6v8ft56vYLrhhGSNq/z2L8gOgwnNuGF+ut9vDifkRWNIeXz08/uR+i2'
    'g7MllbbndjPzmK8WVczkQPLgCA38LMGwgkBYWeSJHMkeyDnOFxXBb3OxGt8Kj1WNAZv+NdNDtdNu'
    '7OOTmGPNUs+H4Z7XYTsEhRx3fDjudeMcAuoFuAvge4FBxHNfXV19IN9yl3xrHjcKiPgWRCK3cGzk'
    'nRwdk+/I0eHxUwWDYyIAQHZCdCnuwYkwpUmVUih98X2DLlWBwlHix8NtHW001JLK3+Ki0TTq3hjH'
    'EWsc8OEsMHi/+JOuRVuUtLEWEXZjpopt4iL/pK+ZxGccU57K2yWE7xiJQ4dkzBZXrKH9ngzJuIxB'
    'uV82Qq4uU40LezhIAbiP1Y68VRVXsDqT97SikuU3SCYrhCzC+2Z5Br0G9B5dH9I965DYLbTxTz77'
    'AzsZaaGvuSe60GTL0ltJCkhSNPJ60J13cVHtJgWNy74gGTZTvJ4RY+alOa6RV15fB08O56OSzFps'
    'DpHWuiPDWqdWVA0Drf9wOSfJ1hVaOw+VvWRfBGMVeehbcqGaWdlv9r/4X1nRdmWHNJtevKgJSeXj'
    '5y9AsNGg7mh3h0BiO6j9Lblt0EKIXXNbYR/cZkip7uh34e2Yt11/0415s8W4V88WYP+gtXas6/u2'
    'pgOB9vUcxs28aliiJN9lzKx9C2NUkYBm/rXEi63/mFuZ7BxdW3tuLSlmliIC1uKS31LWPQKWW0hV'
    '7bPFH6Z1xmxHZTHbVUtYxgR9vLFOCAadomd5B6Cny8OtgcL9qT9ZI4gmafLC4PF+qlFYDUjGza3p'
    'KXsGYp0LIeMGc9PJ14hbi9VNsN8YDtcjslI2sZydlOkJlwH6MGkT9EiaBdNXTnD6tgwQRaqM8cDC'
    'k/btYD+70S9m8b2pt6R4paClr9+c4qgFE0lIfs9ZJkiZQyeK7wvPGl7Gqw21j2jKCgslrKxC/OX1'
    'spXlnXz7NpSG4hVbZPkC7lq9crsZwMRLCgCIO+jAcM4w9pwWl23QImVg8QdRAGb9krBDocfZugBq'
    'w6P5RtGWh5HOnxCn3UHUuwtZQKhr/F1g1206AIRRPyKHp10nuvHdg87elqpGYair/xlKeH+CxoIb'
    '1qZYNxzfXYn7mnqw74dRVMbQdESPD0AgbKie8U0eBQvEnv4umcm5APYIqiu1c5/CgRzViJOAFo2a'
    'oMj/xnNRpM+KJ89aVHYCezbx9/cEexn4o478zZDZua9NQ3qu4vbfKnTf/OjPAyD1AQ0tQb5rUaHG'
    'Nhjoql5gVH4b5j6aOw9dE20YOwwbRDv9AyqcHZbfNxl77f3Q2WPgD5rlxMpaBL1MwZ8ow9fIL/FN'
    'YyvHqf1qsRoRzX/kxEwPvsx5l23ONZxv9XOtMYmu7tYZXULXQJkHKu3j+YVcZfIjrH+/uCIHcZ0f'
    'GB+vQSSUc/qXRczXwVldQ4pK6aauIOoL3x7NwSOgXc8j4xs5F+st7aJAABC8zeltlDWl+k5EtVpW'
    'UcgW0undFgLmELnnP6LfkR+mZMgFMb5CybN7xxJI67Yrh23PyIi+bwUO28HGtSs/0QmeV1C/VYWq'
    'Pssq4KJi1HV2h9/6K9ubndFwyuQFYAfx0n0JQMN4chCRNpuaeztNfmTVEP438B+6wOl0RvN3a0L9'
    'XcDnP8AN/sD2UNn8H70jdKtfgKLjw0OwHxcFD2YZXAE19plRb0ewF8ZpGjWsiFhTAKNj05dF/8iM'
    'Z2PbA/apWFUpP712wX/M9wqm+T7qMwjp2M7/ASDkhOw='
)

TILE_BLOB = (
    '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'
)
DNS_BASE_SHA16 = ("e003d41580ea5b19", "0338f9e0a0b4fa32", "492dfb87a4e2cf13")
ZI_BASE_SHA16 = ("52b3c988f3dd2fc5", "f892ac7d18082a54")
ZI_ANCHOR = '        _r("pi.usbw", [".usbw-more"], keep=[], q=["#usbwBox.usbw-alert"], id="usbwBox"),\n'
ZI_RULE = '        _r("pi.dns", [_C + ":not(.title)"], keep=[], qc=["#duAmp"], qy=["#duAmp"], id="dnsUnboundCard"),  # prepper-dns-unbound-v4: DNS-Kachel ganz klappbar, Standard zu, Kopf + Status-Pills bleiben\n'
TILE_START = '<div class="card" id="dnsUnboundCard">'
TILE_ENDS = ("<!-- prepper-dns-unbound-v1 -->", "<!-- prepper-dns-unbound-v2 -->",
             "<!-- prepper-dns-unbound-v3 -->", "<!-- prepper-dns-unbound-v4 -->",
             "<!-- prepper-dns-unbound-v5 -->", "<!-- prepper-dns-unbound-v6 -->")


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
    if new_l.count(TILE_START) != 1 or new_l.count("<!-- prepper-dns-unbound-v6 -->") != 1:
        raise ValueError("lage_pages.py: Ersetzung fehlgeschlagen")
    return new_l


def plan(app_dir):
    todo = {}
    notes = []
    module = _blob(MODULE_BLOB)
    tile = _blob(TILE_BLOB).decode("utf-8")
    compile(module, "dns_unbound.py", "exec")

    mp = os.path.join(app_dir, "dns_unbound.py")
    if not os.path.isfile(mp):
        raise ValueError("Datei fehlt: dns_unbound.py")
    cur = _read(mp)
    if cur != module:
        if _sha(cur)[:16] not in DNS_BASE_SHA16 and b"prepper-dns-unbound-v3" not in cur and b"prepper-dns-unbound-v4" not in cur and b"prepper-dns-unbound-v5" not in cur:
            raise ValueError("dns_unbound.py Fremdstand sha16=%s" % _sha(cur)[:16])
        todo["dns_unbound.py"] = module

    dp = os.path.join(app_dir, "dashboard.py")
    if not os.path.isfile(dp):
        raise ValueError("Datei fehlt: dashboard.py")
    dtxt = _read(dp).decode("utf-8")
    if "prepper-dns-unbound-v2" not in dtxt or "_dns_unbound_mod.register(app)" not in dtxt:
        raise ValueError("dashboard.py: Route /api/dns-unbound (prepper-dns-unbound-v2) fehlt")

    lp = os.path.join(app_dir, "lage_pages.py")
    if not os.path.isfile(lp):
        raise ValueError("Datei fehlt: lage_pages.py")
    ltxt = _read(lp).decode("utf-8")
    if "<!-- prepper-dns-unbound-v6 -->" in ltxt:
        if ltxt.count(TILE_START) != 1 or 'id="duInfo1"' not in ltxt or 'id="duAmp"' not in ltxt:
            raise ValueError("lage_pages.py: Marker v6 unvollstaendig")
        a0 = ltxt.rfind("\n", 0, ltxt.find(TILE_START)) + 1
        b0 = ltxt.find("<!-- prepper-dns-unbound-v6 -->") + len("<!-- prepper-dns-unbound-v6 -->")
        if ltxt[b0:b0 + 1] == "\n":
            b0 += 1
        if ltxt[a0:b0] != tile:
            new_l = ltxt[:a0] + tile + ltxt[b0:]
            todo["lage_pages.py"] = new_l.encode("utf-8")
    else:
        new_l = _patch_lage(ltxt, tile)
        todo["lage_pages.py"] = new_l.encode("utf-8")

    zp = os.path.join(app_dir, "zusatzinfo.py")
    if not os.path.isfile(zp):
        raise ValueError("Datei fehlt: zusatzinfo.py")
    zcur = _read(zp)
    ztxt = zcur.decode("utf-8")
    if '"pi.dns"' in ztxt:
        if 'id="dnsUnboundCard"' not in ztxt:
            raise ValueError("zusatzinfo.py: pi.dns unvollstaendig")
    else:
        if _sha(zcur)[:16] not in ZI_BASE_SHA16:
            raise ValueError("zusatzinfo.py Fremdstand sha16=%s, erwartet %s" % (_sha(zcur)[:16], " oder ".join(ZI_BASE_SHA16)))
        if ztxt.count(ZI_ANCHOR) != 1:
            raise ValueError("zusatzinfo.py: Anker pi.usbw nicht eindeutig")
        znew = ztxt.replace(ZI_ANCHOR, ZI_ANCHOR + ZI_RULE, 1)
        compile(znew, "zusatzinfo.py", "exec")
        todo["zusatzinfo.py"] = znew.encode("utf-8")
    return todo, notes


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
    marker_title = "DNS " + chr(38) + " UNBOUND"
    marker_title_esc = "DNS " + chr(38) + "amp; UNBOUND"
    if 'id="dnsUnboundCard"' not in pi or (marker_title not in pi and marker_title_esc not in pi):
        return False, "/pi ohne Kachel DNS und Unbound", results, True
    if 'id="dnsUnboundInit"' not in pi or "/api/dns-unbound" not in pi:
        return False, "/pi ohne DNS-Unbound-Skript", results, True
    if "prepper-dns-unbound-v6" not in pi or 'id="duPrefetch"' not in pi or 'id="duAmp"' not in pi:
        return False, "/pi ohne DNS-Kachel v6", results, True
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
        return False, "/api/dns-unbound ohne Trend-Felder oder pihole_uptime_sec (v6)", results, True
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



NAMES = ("dns_unbound.py", "lage_pages.py", "zusatzinfo.py")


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
            todo, _notes = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdstand): %s (nichts geaendert)" % exc, file=sys.stderr)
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
            _rollback(backup_dir, changed, app_dir)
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
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            PATCH_ID, port, SERVICE_NAME, _svc_state(), http_txt, tb, changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
