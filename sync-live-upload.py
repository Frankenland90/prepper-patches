#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-Stand von /home/fmg/prepper-dashboard nach Frankenland90/kaeswasser-lage-monitor.

Standard ist der Trockenlauf: listet Dateien und Groessen, ohne Token und ohne Netzwerk.
Upload nur mit --upload, auf den neuen Branch sync-live-20270101.
"""
import base64
import getpass
import hashlib
import json
import os
import re
import ssl
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
import warnings

SOURCE = "/home/fmg/prepper-dashboard"
API = "https://api.github.com"
OWNER = "Frankenland90"
REPO_NAME = "kaeswasser-lage-monitor"
REPO = "/repos/Frankenland90/kaeswasser-lage-monitor"
BRANCH = "sync-live-20270101"
TIMEOUT = 30
MAX_FILE = 2 * 1024 * 1024
MAX_DEPTH = 3

CODE_EXT = {".py", ".sh"}
REFERENCE_JSON = {
    "static/bor-kontur.json",
    "alfa_oui_db.json",
    "blackout_radar_targets.json",
    "geo_relevanz.json",
}
CREDENTIAL_DETAILS = {}
JSON_EXT = {".json"}

SKIP_DIR_NAMES = {
    "__pycache__", "secrets", "secret", "backup", "backups", "logs", "log",
    ".git", "drohnen-tiles", "tiles", "tile", "map-tiles", "kacheln",
    "venv", "env", ".env", "virtualenv", "site-packages", "dist-packages",
    "node_modules", "data", "daten", "live", "live-data", "archive", "archives",
    "archiv", "cache", ".cache", "state", "tmp", "temp", "mesh_inbox",
    "mesh_inbox_bayern", "uploads", "snapshots", "recordings",
}
SKIP_FILE_NAMES = {
    "config.py", "e3dc_settings.json", "pushover.cfg", "zusatzinfo.json",
}
SKIP_SUFFIXES = (".pyc", ".pyo", ".db", ".bak", ".cfg", ".log", ".sqlite", ".sqlite3")
DATA_NAME = re.compile(
    r"(^|[._-])(state|states|status|cache|history|hist|live|data|log|logs|backup|bak)([._-]|$)",
    re.IGNORECASE,
)

SENSITIVE = re.compile(
    r"api[_-]?key|apikey|access[_-]?key|private[_-]?key|token|passw(?:or)?d|passwort|passwd|pwd|secret|credential",
    re.IGNORECASE,
)
PUSHOVER = re.compile(r"push|token|user|key", re.IGNORECASE)

ASSIGNMENT = re.compile(
    r"""(?<![A-Za-z0-9_-])[0-9-]*(?P<name>[A-Za-z_][A-Za-z0-9_-]*)"""
    r"""(?:\\?[\"'])?\s*(?:\]\s*)?"""
    r"""(?P<op>===|!==|==|!=|=>|=|:)(?!=)\s*"""
)
ANNOTATED = re.compile(
    r"""\b(?P<name>[A-Za-z_]\w*)\s*:\s*[A-Za-z_][\w.\[\]|, ]{0,80}?(?<![=!<>])=(?!=)\s*"""
)
ENV_CALL = re.compile(
    r"""(?:os\s*\.\s*)?(?:environ\s*\.\s*get|getenv|environ\s*\.\s*setdefault)\s*\("""
)
REFERENCE = re.compile(r"""[A-Za-z_][\w.]*(?:\[[^\]\n]{1,120}\])?\s+or\s+""")


class Abort(Exception):
    pass


class GitHubError(Abort):
    def __init__(self, status, message):
        super().__init__("GitHub-Fehler: HTTP " + str(status) + ": " + message)
        self.status = status
        self.github_message = message


def redact(value, token):
    try:
        text = str(value)
        if token:
            text = text.replace(token, "[entfernt]")
        return "".join(ch if ch.isprintable() else " " for ch in text)[:500]
    except Exception:
        return "Meldung nicht verfügbar"


BACKTICK = chr(96)


def literal_at(text, pos):
    try:
        prefix = re.match(r"""(?i)(?:fr|rf|br|rb|r|u|b|f)(?=[\"'\\])""", text[pos:pos + 3])
        if prefix:
            pos += len(prefix.group(0))
        quote = None
        for candidate in ('"""', "'''", '\\"', "\\'", '"', "'", BACKTICK):
            if text.startswith(candidate, pos):
                quote = candidate
                break
        if quote is None:
            return None
        start = pos + len(quote)
        i = start
        limit = min(len(text), start + 10000)
        while i < limit:
            if text.startswith(quote, i):
                return text[start:i], i + len(quote)
            if text[i] == chr(92) and quote[0] != chr(92):
                i += 2
                continue
            if text[i] in "\r\n" and len(quote) == 1:
                return None
            i += 1
        return None
    except Exception:
        raise Abort("Die Prüfung auf Zugangsdaten ist fehlgeschlagen. Abbruch.")


def scan(data):
    try:
        text = data.decode("utf-8", errors="replace")
        hits = set()

        def add(pos, kind):
            try:
                hits.add((text.count("\n", 0, pos) + 1, kind))
            except Exception:
                raise Abort("Die Prüfung auf Zugangsdaten ist fehlgeschlagen. Abbruch.")

        direct = (
            ("GitHub-Token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,})")),
            ("Privater Schlüssel", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
            ("Bearer-Zugangsdaten", re.compile(r"""(?i)\bBearer[ \t]+[A-Za-z0-9._~+/=\-]{8,}""")),
        )
        for kind, pattern in direct:
            for match in pattern.finditer(text):
                add(match.start(), kind)

        def check(name, pos, line_pos):
            try:
                sensitive = bool(SENSITIVE.search(name))
                push = bool(PUSHOVER.search(name))
                if not (sensitive or push):
                    return
                values = []
                lit = literal_at(text, pos)
                if lit is not None:
                    value = lit[0]
                    cursor = lit[1]
                    for _ in range(20):
                        nxt = re.match(r"[ \t]*(?:\+[ \t]*)?", text[cursor:cursor + 200])
                        candidate = cursor + len(nxt.group(0))
                        if candidate == cursor:
                            break
                        part = literal_at(text, candidate)
                        if part is None:
                            break
                        value += part[0]
                        cursor = part[1]
                    values.append(value)
                    after = re.match(r"\s*or\s+", text[cursor:cursor + 20])
                    if after:
                        extra = literal_at(text, cursor + after.end())
                        if extra:
                            values.append(extra[0])
                else:
                    env = ENV_CALL.match(text, pos)
                    if env:
                        key = literal_at(text, env.end())
                        if key:
                            rest = re.match(r"\s*,\s*(?:default\s*=\s*)?", text[key[1]:key[1] + 100])
                            cursor = key[1]
                            if rest:
                                cursor += rest.end()
                                default = literal_at(text, cursor)
                                if default:
                                    values.append(default[0])
                            tail = text[cursor:cursor + 300]
                            close = tail.find(")")
                            if close >= 0:
                                fallback = re.match(r"\s*or\s+", tail[close + 1:close + 21])
                                if fallback:
                                    extra = literal_at(text, cursor + close + 1 + fallback.end())
                                    if extra:
                                        values.append(extra[0])
                    else:
                        ref = REFERENCE.match(text, pos)
                        if ref:
                            extra = literal_at(text, ref.end())
                            if extra:
                                values.append(extra[0])
                for value in values:
                    if push and re.fullmatch(r"[A-Za-z0-9]{30}", value):
                        add(line_pos, "Pushover-Schlüssel (30 Zeichen)")
                    if sensitive and len(value) >= 12:
                        add(line_pos, "API-Schlüssel, Token, Passwort oder Secret als Klartext")
            except Exception:
                raise Abort("Die Prüfung auf Zugangsdaten ist fehlgeschlagen. Abbruch.")

        for pattern in (ASSIGNMENT, ANNOTATED):
            for match in pattern.finditer(text):
                name = match.group("name")
                if SENSITIVE.search(name) or PUSHOVER.search(name):
                    check(name, match.end(), match.start("name"))

        for match in ENV_CALL.finditer(text):
            key = literal_at(text, match.end())
            if key and (SENSITIVE.search(key[0]) or PUSHOVER.search(key[0])):
                rest = re.match(r"\s*,\s*(?:default\s*=\s*)?", text[key[1]:key[1] + 100])
                if rest:
                    check(key[0], key[1] + rest.end(), match.start())

        return sorted(hits)
    except Abort:
        raise
    except Exception:
        raise Abort("Die Prüfung auf Zugangsdaten ist fehlgeschlagen. Abbruch.")




class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            return None
        except Exception:
            return None


def make_opener():
    try:
        context = ssl.create_default_context()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        return urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context), NoRedirect()
        )
    except Exception:
        raise Abort("Abbruch: Die sichere TLS-Verbindung konnte nicht vorbereitet werden.")


def git_blob(data):
    try:
        header = ("blob " + str(len(data)) + "\0").encode("ascii")
        return hashlib.sha1(header + data).hexdigest()
    except Exception:
        raise Abort("Abbruch: Die Git-Pruefsumme konnte nicht berechnet werden.")


def rel_parts(rel):
    return [p for p in rel.replace("\\", "/").split("/") if p]


def out(message):
    try:
        print(message, flush=True)
    except Exception:
        pass


def allowed_file(rel):
    try:
        path = rel.replace(os.sep, "/")
        parts = path.split("/")
        if not parts or any(part in ("", ".", "..") for part in parts):
            return False
        if path in REFERENCE_JSON:
            return True
        ext = os.path.splitext(parts[-1])[1]
        if ext in (".py", ".sh"):
            return True
        if len(parts) >= 2 and parts[0] == "static" and ext in (".js", ".css"):
            return True
        return False
    except Exception:
        return False


def excluded_reason(rel, is_dir):
    try:
        parts = rel_parts(rel)
        lower_parts = [p.lower() for p in parts]
        if "static" in lower_parts and "drohnen-tiles" in lower_parts:
            return "static/drohnen-tiles"
        dirs = lower_parts if is_dir else lower_parts[:-1]
        for part in dirs:
            if (
                part in SKIP_DIR_NAMES
                or part in ("flugfunk-audio", "attic", "apply-archiv", "bak-archiv")
                or part.startswith("archiv-")
                or part.startswith("archive-")
                or part.startswith("backup")
                or part.endswith(".bak")
                or part.endswith("-tiles")
                or part.endswith("_tiles")
                or part.endswith("venv")
            ):
                return "ausgeschlossener Ordner"
            if part.startswith("."):
                return "versteckter Ordner"
        if is_dir:
            return None
        name = parts[-1] if parts else ""
        low = name.lower()
        if low in SKIP_FILE_NAMES:
            return "ausgeschlossene Datei"
        if low.endswith(SKIP_SUFFIXES):
            return "ausgeschlossene Endung"
        if low.startswith("backup") or ".bak-" in low or ".bak." in low:
            return "Backup"
        if name.startswith("."):
            return "versteckte Datei"
        if ".local." in low:
            return "lokale Daten"
        if not allowed_file(rel.replace(os.sep, "/")):
            if low.endswith(".json"):
                return "JSON nicht in Positivliste"
            return "kein Code"
        return None
    except Exception:
        return "nicht pruefbar"


PRIVATE_LOCATION = re.compile(
    r"home|zuhause|zu_hause|wohnort|wohnung|adresse|address|privat|private|"
    r"kaeswasser|käswasser|gps|mein_standort|my_location",
    re.IGNORECASE,
)

RADAR_TOP_FIELDS = {
    "filters", "generated", "marker", "source", "targets", "uplink",
    "uplink_anchor_id", "hinweise",
}
RADAR_TARGET_FIELDS = {
    "asn", "id", "ip", "lat", "lon", "level", "reserve", "role", "zone",
    "sub_zone", "near_plant", "ort", "is_active",
}


def home_coordinates():
    """Liest Standortkoordinaten nur lokal aus der App, zum Vergleich."""
    try:
        import ast
        pairs = set()
        for filename in ("dashboard.py", "acars_wetter.py", "adsb_erweitert.py", "alfa_drohnen.py"):
            path = os.path.join(SOURCE, filename)
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read(MAX_FILE + 1)
            for match in re.finditer(
                r"\bhome\)?\s*\|\|\s*\{\s*lat\s*:\s*(-?\d+(?:\.\d+)?)\s*,\s*lon\s*:\s*(-?\d+(?:\.\d+)?)",
                text,
            ):
                pairs.add((float(match.group(1)), float(match.group(2))))
            for match in re.finditer(
                r"(?m)^[ \t]*(?:HOME|HOME_FIX|_KALCH)[ \t]*=[ \t]*(\([^\n)]*\))",
                text,
            ):
                try:
                    value = ast.literal_eval(match.group(1))
                    if isinstance(value, tuple) and len(value) == 2:
                        pairs.add((float(value[0]), float(value[1])))
                except Exception:
                    continue
            lat = re.search(r"(?m)^FALLBACK_PI_LAT[ \t]*=[ \t]*(-?\d+(?:\.\d+)?)", text)
            lon = re.search(r"(?m)^FALLBACK_PI_LON[ \t]*=[ \t]*(-?\d+(?:\.\d+)?)", text)
            if lat and lon:
                pairs.add((float(lat.group(1)), float(lon.group(1))))
        return sorted(pairs)
    except Exception:
        return []


def radar_private(data):
    try:
        doc = json.loads(data.decode("utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("targets"), list):
            return True
        if set(doc) - RADAR_TOP_FIELDS:
            return True
        home_coords = home_coordinates()
        if not home_coords:
            return True

        def near_home(first, second):
            try:
                a = float(first)
                b = float(second)
                for hlat, hlon in home_coords:
                    if (
                        (abs(a - hlat) < 0.015 and abs(b - hlon) < 0.025)
                        or (abs(b - hlat) < 0.015 and abs(a - hlon) < 0.025)
                    ):
                        return True
                return False
            except Exception:
                return True

        home_strings = [("%.3f" % c) for pair in home_coords for c in pair]

        def walk(value):
            try:
                if isinstance(value, dict):
                    for key, item in value.items():
                        if PRIVATE_LOCATION.search(str(key)) or walk(item):
                            return True
                elif isinstance(value, list):
                    for item in value:
                        if walk(item):
                            return True
                elif isinstance(value, str):
                    text = value
                    # Die Filterangabe beschreibt oeffentliche RIPE-Atlas-Sonden.
                    text = re.sub(r"\bhome fuer last_mile\b", "", text)
                    if PRIVATE_LOCATION.search(text):
                        return True
                    if any(place in text for place in home_strings):
                        return True
                return False
            except Exception:
                return True

        if walk(doc):
            return True
        for target in doc["targets"]:
            if not isinstance(target, dict) or set(target) - RADAR_TARGET_FIELDS:
                return True
            lat = target.get("lat")
            lon = target.get("lon")
            if lat is not None and lon is not None and near_home(lat, lon):
                return True
        return False
    except Exception:
        return True


def collect(root):
    chosen = []
    skipped = []
    try:
        CREDENTIAL_DETAILS.clear()
        if not os.path.isdir(root):
            raise Abort("Abbruch: " + root + " ist kein Ordner.")
        out("Suche Dateien…")
        root = os.path.abspath(root)
        checked = 0
        seen = 0

        def walk_error(exc):
            try:
                path = getattr(exc, "filename", None)
                if path:
                    rel = os.path.relpath(path, root).replace(os.sep, "/")
                else:
                    rel = "."
                skipped.append((rel + "/", "Ordner nicht lesbar"))
            except Exception:
                skipped.append((".", "Ordner nicht lesbar"))

        for dirpath, dirnames, filenames in os.walk(
            root, topdown=True, onerror=walk_error, followlinks=False
        ):
            base = os.path.relpath(dirpath, root)
            depth = 0 if base == "." else len(base.split(os.sep))

            def relative(name):
                try:
                    return name if base == "." else (base + os.sep + name).replace(os.sep, "/")
                except Exception:
                    raise Abort("Abbruch: Ein Dateipfad konnte nicht bestimmt werden.")

            keep_dirs = []
            for d in sorted(dirnames):
                full = os.path.join(dirpath, d)
                rel = relative(d)
                reason = excluded_reason(rel, True)
                if reason:
                    skipped.append((rel + "/", reason))
                    continue
                if os.path.islink(full):
                    skipped.append((rel + "/", "Symlink"))
                    continue
                if depth + 1 > MAX_DEPTH:
                    skipped.append((rel + "/", "Ordner tiefer als " + str(MAX_DEPTH) + " Ebenen"))
                    continue
                if os.path.ismount(full):
                    skipped.append((rel + "/", "anderes Dateisystem"))
                    continue
                if os.path.lexists(os.path.join(full, "pyvenv.cfg")):
                    skipped.append((rel + "/", "virtuelle Python-Umgebung"))
                    continue
                keep_dirs.append(d)
            dirnames[:] = keep_dirs

            for name in sorted(filenames):
                seen += 1
                if seen % 50 == 0:
                    out("Fortschritt: " + str(seen) + " Dateien angesehen, "
                        + str(checked) + " Code-Dateien geprueft, "
                        + str(len(chosen)) + " uebernommen")
                full = os.path.join(dirpath, name)
                rel = relative(name)
                reason = excluded_reason(rel, False)
                if reason:
                    skipped.append((rel, reason))
                    continue
                if rel == "MANIFEST.txt":
                    skipped.append((rel, "reservierter Name"))
                    continue
                try:
                    st = os.lstat(full)
                except OSError:
                    skipped.append((rel, "nicht lesbar"))
                    continue
                if stat.S_ISLNK(st.st_mode):
                    skipped.append((rel, "Symlink"))
                    continue
                if not stat.S_ISREG(st.st_mode):
                    skipped.append((rel, "keine normale Datei"))
                    continue
                if st.st_size > MAX_FILE:
                    skipped.append((rel + " (" + str(st.st_size) + " Bytes)", "groesser als 2 MB"))
                    continue
                try:
                    fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, "rb") as fh:
                        actual = os.fstat(fh.fileno())
                        if not stat.S_ISREG(actual.st_mode):
                            skipped.append((rel, "keine normale Datei"))
                            continue
                        data = fh.read(MAX_FILE + 1)
                except OSError:
                    skipped.append((rel, "nicht lesbar"))
                    continue
                if len(data) > MAX_FILE:
                    skipped.append((rel + " (mindestens " + str(len(data)) + " Bytes)", "groesser als 2 MB"))
                    continue
                if b"\0" in data:
                    skipped.append((rel, "Binaerdatei"))
                    continue
                checked += 1
                if len(data) >= 512 * 1024:
                    out("Pruefe " + rel + " (" + str(len(data)) + " Bytes)…")
                try:
                    hits = scan(data)
                except Abort:
                    skipped.append((rel, "Zugangsdaten-Pruefung fehlgeschlagen"))
                    continue
                if hits:
                    skipped.append((rel, "moegliche Zugangsdaten"))
                    names = sorted({kind for _, kind in hits})
                    details = []
                    for kind in names:
                        count = sum(1 for _, k in hits if k == kind)
                        lines_hit = sorted({line for line, k in hits if k == kind})
                        details.append(
                            kind + " [" + str(count) + " Treffer, Zeile "
                            + ", ".join(str(line) for line in lines_hit[:20])
                            + (", …" if len(lines_hit) > 20 else "") + "]"
                        )
                    CREDENTIAL_DETAILS[rel] = details
                    continue
                if rel == "blackout_radar_targets.json" and radar_private(data):
                    skipped.append((rel, "moegliche private Standortdaten oder unbekanntes Format"))
                    continue
                digest = hashlib.sha256(data).hexdigest()
                chosen.append({"rel": rel, "size": len(data), "sha256": digest, "data": data})
        chosen.sort(key=lambda item: item["rel"])
        skipped.sort(key=lambda item: item[0])
        out("Suche beendet: " + str(seen) + " Dateien angesehen, "
            + str(checked) + " Code-Dateien geprueft.")
        return chosen, skipped
    except Abort:
        raise
    except Exception:
        raise Abort("Abbruch: Der Ordner konnte nicht gelesen werden.")


def manifest_bytes(chosen):
    try:
        lines = ["sha256  bytes  pfad"]
        for item in chosen:
            lines.append(item["sha256"] + "  " + str(item["size"]) + "  " + item["rel"])
        lines.append("")
        return ("\n".join(lines)).encode("utf-8")
    except Exception:
        raise Abort("Abbruch: MANIFEST konnte nicht erzeugt werden.")


def show_plan(chosen, skipped, upload_mode=False):
    try:
        out(("Vorbereitung Upload: " if upload_mode else "Trockenlauf: ") + SOURCE)
        out("Ziel: " + OWNER + "/" + REPO_NAME + " Branch " + BRANCH)
        groups = {}
        for rel, reason in skipped:
            groups.setdefault(reason, []).append(rel)
        out("=== Zusammenfassung ===")
        total = sum(item["size"] for item in chosen)
        out("Dateien: " + str(len(chosen)))
        out("Gesamtgroesse: " + str(total) + " Bytes (%.2f MB)" % (total / (1024 * 1024)))
        out("Uebersprungen: " + str(len(skipped)))
        for reason in sorted(groups):
            if reason == "moegliche Zugangsdaten":
                continue
            items = groups[reason]
            out("  " + reason + ": " + str(len(items)))
            limit = len(items)
            if reason == "kein Code":
                limit = 30
                extensions = {}
                for rel in items:
                    ext = os.path.splitext(rel)[1].lower() or "(ohne Endung)"
                    extensions[ext] = extensions.get(ext, 0) + 1
                out("    Endungen: " + ", ".join(
                    ext + "=" + str(count)
                    for ext, count in sorted(extensions.items(), key=lambda x: (-x[1], x[0]))
                ))
            for rel in items[:limit]:
                out("    " + rel)
            if len(items) > limit:
                out("    … und " + str(len(items) - limit) + " weitere Dateien")
        credentials = groups.get("moegliche Zugangsdaten", [])
        out("Moegliche Zugangsdaten (nicht hochgeladen): " + str(len(credentials)))
        for rel in credentials:
            out("    " + rel)
            for detail in CREDENTIAL_DETAILS.get(rel, []):
                out("      Muster: " + detail)
        out("MANIFEST.txt wird beim Upload mit hochgeladen.")
        out("Es wurde noch nichts hochgeladen." if upload_mode else "Es wurde nichts hochgeladen.")
    except Exception:
        raise Abort("Abbruch: Die Zusammenfassung konnte nicht ausgegeben werden.")


def upload(chosen):
    token = None
    headers = None
    state = {"created": False}
    try:
        for item in chosen:
            if excluded_reason(item["rel"], False) is not None or not allowed_file(item["rel"]):
                raise Abort("Abbruch: Eine Datei ist nicht in der Positivliste. Nichts hochgeladen.")
            if scan(item["data"]):
                raise Abort("Abbruch: Eine Datei enthaelt moegliche Zugangsdaten. Nichts hochgeladen.")
            if item["rel"] == "blackout_radar_targets.json" and radar_private(item["data"]):
                raise Abort("Abbruch: Moegliche private Standortdaten. Nichts hochgeladen.")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass("GitHub-Token eingeben (Eingabe bleibt unsichtbar): ")
        except getpass.GetPassWarning:
            raise Abort("Abbruch: Verdeckte Eingabe nicht moeglich. Bitte in einem Terminal starten.")
        token = token.strip()
        if not token:
            raise Abort("Abbruch: Kein Token eingegeben.")
        if any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
            raise Abort("Abbruch: Das Token enthaelt ungueltige Zeichen oder Leerzeichen.")

        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "prepper-sync-live",
        }
        opener = make_opener()

        def request(method, path, payload=None, allow404=False):
            req = None
            try:
                if path != "" and not path.startswith("/"):
                    raise Abort("Abbruch: Unerwartetes Ziel.")
                body = None
                if payload is not None:
                    body = json.dumps(payload).encode("utf-8")
                url = API + REPO + path
                if not url.startswith("https://api.github.com/repos/Frankenland90/kaeswasser-lage-monitor"):
                    raise Abort("Abbruch: Unerwartetes Ziel.")
                req = urllib.request.Request(url, data=body, headers=headers, method=method)
                if payload is not None:
                    req.add_header("Content-Type", "application/json")
                with opener.open(req, timeout=TIMEOUT) as response:
                    raw = response.read()
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                try:
                    if exc.code == 404 and allow404:
                        return None
                    if exc.code in (401, 403):
                        raise Abort(
                            "Hinweis: Der GitHub-Token ist abgelaufen oder hat keinen Zugriff auf Frankenland90/kaeswasser-lage-monitor. Nichts weiter hochgeladen."
                        ) from None
                    message = "keine Fehlermeldung von GitHub"
                    try:
                        error_data = json.loads(exc.read().decode("utf-8", errors="replace"))
                        if isinstance(error_data, dict) and error_data.get("message"):
                            message = redact(error_data["message"], token)
                    except Exception:
                        pass
                    raise GitHubError(exc.code, message) from None
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except urllib.error.URLError:
                raise Abort("Abbruch: Netzwerk- oder TLS-Fehler bei der Verbindung zu GitHub.") from None
            except (GitHubError, Abort):
                raise
            except Exception:
                raise Abort("Abbruch: Zeitueberschreitung, Netzwerkfehler oder ungueltige Antwort von GitHub.") from None
            finally:
                req = None

        try:
            repo = request("GET", "")
            full = ""
            if isinstance(repo, dict):
                full = str(repo.get("full_name") or "")
            if full != "Frankenland90/kaeswasser-lage-monitor":
                raise Abort("Abbruch: Das Ziel ist nicht Frankenland90/kaeswasser-lage-monitor. Nichts hochgeladen.")
            if repo.get("private") is not True:
                raise Abort("Abbruch: Das Ziel-Repository ist nicht als privat erkennbar. Nichts hochgeladen.")

            encoded_branch = urllib.parse.quote(BRANCH, safe="")
            exists = "Abbruch: Der Branch " + BRANCH + " existiert bereits. Nichts geaendert."
            main_ref = request("GET", "/git/ref/heads/main")
            main_sha = main_ref["object"]["sha"]
            if not isinstance(main_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", main_sha):
                raise Abort("Abbruch: GitHub hat keinen gueltigen Commit fuer main geliefert.")
            if request("GET", "/git/ref/heads/" + encoded_branch, allow404=True) is not None:
                raise Abort(exists)

            main_commit = request("GET", "/git/commits/" + main_sha)
            base_tree = main_commit["tree"]["sha"]
            if not isinstance(base_tree, str) or not re.fullmatch(r"[0-9a-f]{40}", base_tree):
                raise Abort("Abbruch: GitHub hat keinen gueltigen Baum fuer main geliefert.")

            files = list(chosen)
            manifest = manifest_bytes(chosen)
            files.append({"rel": "MANIFEST.txt", "size": len(manifest), "sha256": hashlib.sha256(manifest).hexdigest(), "data": manifest})

            tree_items = []
            for item in files:
                blob = request("POST", "/git/blobs", {
                    "content": base64.b64encode(item["data"]).decode("ascii"),
                    "encoding": "base64",
                })
                if blob.get("sha") != git_blob(item["data"]):
                    raise Abort("Abbruch: GitHub hat eine Datei nicht mit der erwarteten Pruefsumme bestaetigt: " + item["rel"])
                tree_items.append({
                    "path": item["rel"],
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob["sha"],
                })

            tree = request("POST", "/git/trees", {"base_tree": base_tree, "tree": tree_items})
            tree_sha = tree.get("sha")
            if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
                raise Abort("Abbruch: GitHub hat keinen gueltigen Baum geliefert.")

            commit = request("POST", "/git/commits", {
                "message": "Live-Stand prepper-dashboard " + BRANCH,
                "tree": tree_sha,
                "parents": [main_sha],
            })
            commit_sha = commit.get("sha")
            if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
                raise Abort("Abbruch: GitHub hat keinen gueltigen Commit geliefert.")

            try:
                created = request("POST", "/git/refs", {"ref": "refs/heads/" + BRANCH, "sha": commit_sha})
            except GitHubError as exc:
                if exc.status == 422 and "already exists" in exc.github_message.lower():
                    raise Abort(exists) from None
                raise
            state["created"] = True
            if created.get("ref") != "refs/heads/" + BRANCH:
                raise Abort("Abbruch: GitHub hat den neuen Branch nicht wie erwartet bestaetigt.")

            print("OK: Live-Stand wurde hochgeladen.")
            print("Repository: " + OWNER + "/" + REPO_NAME)
            print("Branch: " + BRANCH)
            print("Commit: " + redact(commit_sha, token))
            print("Dateien: " + str(len(chosen)) + " plus MANIFEST.txt")
            print("main wurde nicht geaendert. Es wurde kein Pull Request erstellt.")
            return 0
        finally:
            request = None
    except (KeyboardInterrupt, EOFError):
        print("\nAbbruch durch den Benutzer.")
        code = 1
    except Abort as exc:
        print(redact(exc, token))
        code = 1
    except Exception:
        print("Abbruch: Unerwarteter Fehler beim Hochladen.")
        code = 1
    finally:
        if headers is not None:
            headers.clear()
        del token
        del headers

    if state["created"]:
        print("Hinweis: Der neue Branch " + BRANCH + " wurde bereits angelegt. Bitte auf GitHub pruefen.")
    return code


def main(argv):
    try:
        upload_mode = False
        for arg in argv[1:]:
            if arg in ("--upload", "upload"):
                upload_mode = True
            elif arg in ("--dry-run", "dryrun"):
                upload_mode = False
            else:
                raise Abort("Abbruch: Unbekanntes Argument. Erlaubt sind --dry-run und --upload.")
        chosen, skipped = collect(SOURCE)
        out("Gefundene Dateien und Groessen:")
        for item in chosen:
            out(str(item["size"]) + "  " + item["sha256"][:16] + "  " + item["rel"])
        show_plan(chosen, skipped, upload_mode)
        if not chosen:
            raise Abort("Abbruch: Keine Code-Dateien gefunden. Nichts hochgeladen.")
        if not upload_mode:
            print("Fuer den Upload dasselbe Skript mit upload starten.", flush=True)
            return 0
        print("Upload beginnt.")
        return upload(chosen)
    except (KeyboardInterrupt, EOFError):
        print("\nAbbruch durch den Benutzer.")
        return 1
    except Abort as exc:
        print(str(exc))
        return 1
    except Exception:
        print("Abbruch: Unerwarteter Fehler.")
        return 1


if __name__ == "__main__":
    try:
        exit_code = main(sys.argv)
    except BaseException:
        print("Abbruch: Unerwarteter Fehler.")
        exit_code = 1
    sys.exit(exit_code)
