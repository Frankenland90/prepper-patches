#!/usr/bin/env python3
# atis-v1: EDDN-ATIS Wiederholung nach fehlgeschlagener Auswertung, Versuchszeile, Wolkenhoehen, METAR-Vergleich.
import base64, fcntl, hashlib, json, os, re, subprocess, sys, time
import urllib.error, urllib.request, zlib
from pathlib import Path

PATCH_ID = "atis-v1"
APP = Path(os.environ.get("PREPPER_APP", "/home/fmg/prepper-dashboard"))
BACKUPS = Path(os.environ.get("PREPPER_BACKUPS", "/home/fmg/prepper-backups"))
FULLCHECK = Path(os.environ.get("PREPPER_FULLCHECK", "/home/fmg/fullcheck.sh"))
DASH_SVC = "prepper-dashboard"
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD") == "1"
SKIP_HTTP = os.environ.get("PREPPER_SKIP_HTTP") == "1"
TOUCHED = ("eddn_atis.py", "flugfunk.py", "atis_kachel.py")
BASE_SHA16 = {'atis_kachel.py': 'fca3010bf951d5d2', 'dashboard.py': '70c6a7b0ffd261dc', 'eddn_atis.py': '457bb71d938cb503', 'flugfunk.py': '253a24e1828d1abc', 'fullcheck.sh': 'df425329687fdf78'}
TARGET_SHA16 = {'atis_kachel.py': '03d2036ae3cef98b', 'dashboard.py': '70c6a7b0ffd261dc', 'eddn_atis.py': '73ba0b4d2ce8c2ad', 'flugfunk.py': '578130f457c74fb0', 'fullcheck.sh': 'df425329687fdf78'}
OPS = {'eddn_atis.py': [(490, 490, 'def _wolken_zahl_atisv1(woerter):\n    """atis-v1: Wolkenhoehe aus Ziffern-Tokens. Rueckgabe (wert, rest, unsicher).\n\n    Erkennt gruppierte Tausender (\'1 000\', aus \'1,000\'/\'1.000\'), \'1 thousand [5 hundred]\'\n    und einzeln gesprochene Ziffern (\'1 0 0 0\'). Unsichere Folgen -> unsicher=True.\n    """\n    try:\n        if not woerter or not woerter[0].isdigit():\n            n, rest = _token_zahl(woerter)\n            return n, rest, False\n        i = 0\n        teile = []\n        while i < len(woerter) and (woerter[i].isdigit() or woerter[i] in ("thousand", "tausend", "hundred", "hundert")):\n            teile.append(woerter[i])\n            i += 1\n        rest = woerter[i:]\n        if len(teile) == 1:\n            return int(teile[0]), rest, False\n        if all(x.isdigit() and len(x) == 1 for x in teile) and len(teile) in (3, 4):\n            return int("".join(teile)), rest, False\n        if all(x.isdigit() for x in teile) and 1 <= len(teile[0]) <= 2 and all(len(x) == 3 for x in teile[1:]):\n            return int("".join(teile)), rest, False\n        if teile[0].isdigit() and len(teile) >= 2 and teile[1] in ("thousand", "tausend"):\n            basis = int(teile[0]) * 1000\n            schwanz = teile[2:]\n            if not schwanz:\n                return basis, rest, False\n            if len(schwanz) == 2 and schwanz[0].isdigit() and len(schwanz[0]) <= 2 and schwanz[1] in ("hundred", "hundert"):\n                return basis + int(schwanz[0]) * 100, rest, False\n            if len(schwanz) == 1 and schwanz[0].isdigit() and len(schwanz[0]) == 3:\n                return basis + int(schwanz[0]), rest, False\n            return None, rest, True\n        if teile[0].isdigit() and len(teile) == 2 and teile[1] in ("hundred", "hundert") and len(teile[0]) <= 2:\n            return int(teile[0]) * 100, rest, False\n        return None, rest, True\n    except Exception:\n        return None, woerter, True\n\n\n'), (507, 507, '        if hoehe is not None and hoehe < 100:\n            return "", None   # atis-v1: unplausible Hoehe weglassen\n'), (529, 530, '        n, restw, unsicher = _wolken_zahl_atisv1(woerter)\n        if unsicher:\n            # atis-v1: Zahl vorhanden, aber nicht eindeutig -> Wolken weglassen statt raten\n            return "", None\n'), (544, 544, '    if hoehe is not None and hoehe < 100:\n        # atis-v1: Hoehen unter 100 ft sind unplausibel -> Wolken weglassen\n        return "", None\n')], 'flugfunk.py': [(2472, 2473, '                    if hz == ATIS_HZ and now - self._atis_t < ATIS_ABSTAND_S and not getattr(self, "_atisv1_retry", False):\n'), (2476, 2476, '                        if hz == ATIS_HZ:\n                            try:\n                                self._atisv1_kurz = True\n                            except Exception:\n                                pass\n'), (2479, 2479, '                        if hz == ATIS_HZ:\n                            try:\n                                self._atisv1_voll = True\n                            except Exception:\n                                pass\n'), (4238, 4239, '    faellig = jetzt >= float(getattr(self, "_atis2_next", 0.0) or 0.0)\n    if getattr(self, "_atisv1_retry", False):\n        return faellig   # atis-v1: Wiederholung nach fehlgeschlagener Auswertung, 30-min-Sperre gilt nicht\n    return faellig and jetzt - float(getattr(self, "_atis_t", 0.0) or 0.0) >= ATIS_ABSTAND_S\n'), (5980, 5980, '\n\n# ===== atis-v1: Wiederholung nach fehlgeschlagener Auswertung, Versuchsgrund fuer die Kachel =====\n# 30-min-Takt bleibt. Gilt eine ATIS-Aufnahme als nicht auswertbar (zu kurz, Warteschlange voll, Whisper-Fehler\n# oder Zeitueberschreitung, Vertrauenswert < 0,40, neue Kennung unvollstaendig, keine auswertbare Meldung),\n# wird nach ATISV1_RETRY_S (7 min) erneut gehoert, hoechstens ATISV1_MAX_RETRY (2) Wiederholungen je Zyklus,\n# danach wieder der normale 30-min-Takt. Ohne jede Aufnahme bleibt der bisherige 5-min-Versuch.\n# Zustand in meta: atis_versuch_t, atis_versuch_grund, atis_v1_retry, atis_v1_wdh, atis_v1_offen.\n# Whisper bleibt eine Instanz (bestehende Warteschlange), DAB-Aufschub unveraendert. Nur Empfang, alles lokal.\nATISV1_RETRY_S = 7 * 60\nATISV1_MAX_RETRY = 2\nATISV1_OFFEN_MAX_S = 20 * 60\n\n\ndef _atisv1_meta_lesen(base, keys):\n    out = {}\n    try:\n        if not os.path.isfile(db_pfad(base)):\n            return out\n        con = connect(db_pfad(base))\n        try:\n            marks = ",".join("?" * len(keys))\n            for k, v in con.execute("SELECT key, wert FROM meta WHERE key IN (%s)" % marks, tuple(keys)):\n                out[k] = v\n        finally:\n            con.close()\n    except Exception:\n        pass\n    return out\n\n\ndef _atisv1_meta_schreiben(base, **felder):\n    try:\n        _atis2_meta(base, **felder)\n    except Exception:\n        pass\n\n\ndef _atisv1_versuch(base, t, grund):\n    try:\n        _atisv1_meta_schreiben(base, atis_versuch_t=int(t), atis_versuch_grund=str(grund)[:80])\n    except Exception:\n        pass\n\n\ndef _atisv1_int(v, default=0):\n    try:\n        return int(float(v))\n    except (TypeError, ValueError):\n        return default\n\n\ndef _atisv1_laden(self, base):\n    """Nach Neustart: laufende Wiederholung aus meta uebernehmen (kein Wiederholungs-Sturm)."""\n    if getattr(self, "_atisv1_geladen", False):\n        return\n    self._atisv1_geladen = True\n    try:\n        m = _atisv1_meta_lesen(base, ("atis_v1_retry", "atis_v1_wdh", "atis_naechste", "atis_v1_offen"))\n        self._atisv1_wdh = _atisv1_int(m.get("atis_v1_wdh"), 0)\n        if str(m.get("atis_v1_retry") or "0") == "1":\n            self._atisv1_retry = True\n            n = _atisv1_int(m.get("atis_naechste"), 0)\n            if n > 0:\n                self._atis2_next = float(n)\n        offen = _atisv1_int(m.get("atis_v1_offen"), 0)\n        if offen > 0:\n            self._atisv1_offen = offen\n    except Exception as exc:\n        print("flugfunk: atis-v1 laden %s" % type(exc).__name__, flush=True)\n\n\ndef _atisv1_fehlschlag(self, base, now, grund, versuch_t=None):\n    """Auswertung fehlgeschlagen: Wiederholung planen oder Zyklus beenden."""\n    try:\n        wdh = int(getattr(self, "_atisv1_wdh", 0) or 0)\n        if wdh < ATISV1_MAX_RETRY:\n            wdh += 1\n            self._atisv1_wdh = wdh\n            self._atisv1_retry = True\n            self._atis2_next = float(now) + ATISV1_RETRY_S\n            text = "%s, Wiederholung %d/%d" % (grund, wdh, ATISV1_MAX_RETRY)\n        else:\n            self._atisv1_wdh = 0\n            self._atisv1_retry = False\n            self._atis2_next = float(now) + ATIS_ABSTAND_S\n            text = "%s, wieder im 30-min-Takt" % grund\n        self._atisv1_offen = 0\n        _atisv1_meta_schreiben(base, atis_v1_retry=1 if self._atisv1_retry else 0, atis_v1_wdh=self._atisv1_wdh,\n                               atis_v1_offen=0, atis_naechste=int(self._atis2_next))\n        _atisv1_versuch(base, versuch_t if versuch_t else now, text)\n        try:\n            self.journal("atis-v1: %s" % text)\n        except Exception:\n            pass\n    except Exception as exc:\n        print("flugfunk: atis-v1 fehlschlag %s" % type(exc).__name__, flush=True)\n\n\ndef _atisv1_erfolg(self, base, now, versuch_t=None):\n    try:\n        self._atisv1_wdh = 0\n        self._atisv1_retry = False\n        self._atisv1_offen = 0\n        _atisv1_meta_schreiben(base, atis_v1_retry=0, atis_v1_wdh=0, atis_v1_offen=0)\n        _atisv1_versuch(base, versuch_t if versuch_t else now, "ausgewertet")\n    except Exception as exc:\n        print("flugfunk: atis-v1 erfolg %s" % type(exc).__name__, flush=True)\n\n\ndef _atisv1_bewerten(text, vorher_kennung):\n    """(brauchbar, grund). Ohne Rohtext."""\n    try:\n        import eddn_atis as ea\n        if text is None:\n            return False, "Spracherkennung fehlgeschlagen"\n        if text == "":\n            return False, "Erkennung unsicher"\n        rec = ea.parse_atis(text)\n        if not rec:\n            return False, "keine auswertbare Meldung"\n        k = (rec.get("kennung") or "").upper()\n        alt = (vorher_kennung or "").upper()\n        if k and alt and k != alt and not ea.vollstaendig(rec):\n            return False, "neue Info %s unvollständig" % k\n        if not k and not ea.vollstaendig(rec):\n            return False, "Meldung unvollständig"\n        return True, "ausgewertet"\n    except Exception:\n        return True, "ausgewertet"\n\n\n_atisv1_orig_transkribieren = transkribieren\n\n\ndef transkribieren(base, pfad, freq, now, argv_fn=None, lesen_fn=None, namen=()):\n    ist_atis = False\n    vorher = ""\n    try:\n        ist_atis = int(freq or 0) == ATIS_HZ\n        if ist_atis:\n            vorher = _atisv1_meta_lesen(base, ("atis_kennung",)).get("atis_kennung") or ""\n    except Exception:\n        ist_atis = False\n    text = _atisv1_orig_transkribieren(base, pfad, freq, now, argv_fn=argv_fn, lesen_fn=lesen_fn, namen=namen)\n    if ist_atis:\n        try:\n            import eddn_atis as ea\n            versuch_t = ea._aufnahme_t(now, pfad)\n            ok, grund = _atisv1_bewerten(text, vorher)\n            sess = _ATISV1.get("session")\n            if sess is None:\n                sess = _Atisv1Stand()\n            if ok:\n                _atisv1_erfolg(sess, base, now, versuch_t)\n            else:\n                _atisv1_fehlschlag(sess, base, now, grund, versuch_t)\n        except Exception as exc:\n            print("flugfunk: atis-v1 bewertung %s" % type(exc).__name__, flush=True)\n    return text\n\n\nclass _Atisv1Stand:\n    """Ersatz, falls die Sitzung noch nicht bekannt ist. Zustand liegt in meta."""\n    _atisv1_wdh = 0\n    _atisv1_retry = False\n\n    def journal(self, text, now=None):\n        print("flugfunk: %s" % text, flush=True)\n\n\n_ATISV1 = {"session": None}\n\n\n_atisv1_orig_durchgang = Session.einen_durchgang\n\n\ndef _atisv1_durchgang(self, base, dwell=None, spawn=None):\n    try:\n        _ATISV1["session"] = self\n        _atisv1_laden(self, base)\n        self._atisv1_kurz = False\n        self._atisv1_voll = False\n        self._atisv1_war_atis = False\n    except Exception:\n        pass\n    vorher_t = float(getattr(self, "_atis_t", 0.0) or 0.0)\n    r = _atisv1_orig_durchgang(self, base, dwell=dwell, spawn=spawn)\n    try:\n        jetzt = _atis2_now()\n        mark_atis = getattr(self, "_atisv1_war_atis", False)\n        # _atis2_mark wird im Wrapper zurueckgesetzt; Erkennung ueber Journal nicht moeglich.\n        # Stattdessen: ATIS-Durchgang, wenn Modus vor dem Aufruf gesetzt war -> siehe Vorab-Merker.\n        if not mark_atis:\n            offen = float(getattr(self, "_atisv1_offen", 0) or 0)\n            if offen and jetzt - offen > ATISV1_OFFEN_MAX_S:\n                _atisv1_fehlschlag(self, base, jetzt, "Auswertung ausgeblieben", offen)\n            return r\n        self._atisv1_war_atis = False\n        aufgenommen = float(getattr(self, "_atis_t", 0.0) or 0.0) != vorher_t\n        if aufgenommen:\n            self._atisv1_offen = int(jetzt)\n            _atisv1_meta_schreiben(base, atis_v1_offen=int(jetzt))\n            _atisv1_versuch(base, jetzt, "Auswertung läuft")\n            if getattr(self, "_atisv1_retry", False):\n                # Wiederholung aufgenommen: 30-min-Sperre ab jetzt, Auswertung entscheidet ueber Wiederholung\n                self._atisv1_retry = False\n                _atisv1_meta_schreiben(base, atis_v1_retry=0)\n            return r\n        grund = None\n        if getattr(self, "_atisv1_kurz", False):\n            grund = "Aufnahme zu kurz"\n        elif getattr(self, "_atisv1_voll", False):\n            grund = "Warteschlange voll"\n        if grund:\n            _atisv1_fehlschlag(self, base, jetzt, grund)\n        elif getattr(self, "_atisv1_retry", False):\n            _atisv1_fehlschlag(self, base, jetzt, "keine Aufnahme")\n        else:\n            _atisv1_versuch(base, jetzt, "keine Aufnahme")\n    except Exception as exc:\n        print("flugfunk: atis-v1 durchgang %s" % type(exc).__name__, flush=True)\n    return r\n\n\nSession.einen_durchgang = _atisv1_durchgang\n\n\n_atisv1_orig_gruppen = _atis2_gruppen\n\n\ndef _atis2_gruppen(self, base, liste, _alt=_atisv1_orig_gruppen):\n    out = _alt(self, base, liste)\n    try:\n        self._atisv1_war_atis = bool(getattr(self, "_atis2_mark", None))\n    except Exception:\n        pass\n    return out\n')], 'atis_kachel.py': [(26, 27, 'def _meta(base, keys=("metar_roh", "metar_t", "atis_naechste", "atis_fehl", "atis_versuch_t", "atis_versuch_grund")):\n'), (53, 55, 'def metar_abweichungen(rec, roh):\n    """atis-v1: (Ergebnis, Abweichungen). Ergebnis True/False/None wie bisher.\n    Windrichtung wird nicht verglichen, wenn ein Wind <= 5 kt ist oder umlaufend (VRB)."""\n'), (58, 59, '            return None, []\n'), (60, 60, '        vrb = re.search(r"\\bVRB(\\d{2,3})(?:G\\d{2,3})?KT\\b", text)\n'), (62, 63, '        abw = []\n        m_kt = int(wind.group(2)) if wind else (int(vrb.group(1)) if vrb else None)\n        a_kt = rec.get("wind_kt")\n        if (wind or vrb) and a_kt is not None and m_kt is not None:\n'), (64, 66, '            schwach = a_kt <= 5 or m_kt <= 5 or bool(rec.get("wind_vrb")) or bool(vrb)\n            if (not schwach and wind and rec.get("wind_dir") is not None\n                    and _winkel(rec["wind_dir"], int(wind.group(1))) > 40):\n                abw.append("Windrichtung %03d° statt %03d°" % (int(rec["wind_dir"]) % 360, int(wind.group(1)) % 360))\n            if abs(a_kt - m_kt) > 8:\n                abw.append("Wind %d kt statt %d kt" % (int(a_kt), m_kt))\n'), (68, 71, '            if abs(int(rec["qnh_hpa"]) - int(qnh.group(1))) > 2:\n                abw.append("QNH %d statt %d" % (int(rec["qnh_hpa"]), int(qnh.group(1))))\n        if not verglichen:\n            return None, []\n        return (False if abw else True), abw\n'), (72, 73, '        return None, []\n\n\ndef metar_vergleich(rec, roh):\n    """True = passt, False = widerspricht (Wind >40 Grad/>8 kt, QNH >2 hPa), None = nicht vergleichbar."""\n    return metar_abweichungen(rec, roh)[0]\n\n\ndef _versuch_zeile(meta):\n    """atis-v1: \'Letzter Versuch HH:MM · Grund\' aus meta, ohne Rohtext."""\n    try:\n        t = float((meta or {}).get("atis_versuch_t") or 0)\n        grund = " ".join(str((meta or {}).get("atis_versuch_grund") or "").split())[:80]\n        if t <= 0 or not grund:\n            return ""\n        uhr = _ea.uhr_text(t)\n        if not uhr:\n            return ""\n        return "Letzter Versuch %s · %s" % (uhr, grund)\n    except Exception:\n        return ""\n'), (120, 120, '            versuch = _versuch_zeile(meta)\n            if versuch:\n                leer["mehr"] = list(leer["mehr"]) + [versuch]\n'), (149, 150, '        v, abw = metar_abweichungen(rec, roh_m) if frisch else (None, [])\n'), (152, 153, '            mehr.append("METAR widerspricht: " + ", ".join(abw) if abw else "METAR widerspricht")\n'), (155, 155, '        versuch = _versuch_zeile(meta)\n        if versuch:\n            mehr.append(versuch)\n'), (256, 257, '        assert d2["lvl"] == "gelb" and any(x.startswith("METAR widerspricht") for x in d2["mehr"]), d2\n')]}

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
            for _n in TOUCHED:
                compile_python_strict(paths[_n])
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
