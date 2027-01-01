#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import base64
import getpass
import hashlib
import json
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import warnings

SOURCE = "/home/fmg/prepper-dashboard/lage_pages.py"
EXPECTED_SHA16 = "f01e3de56f415e5d"
EXPECTED_SIZE = 259793
API = "https://api.github.com"
REPO = "/repos/Frankenland90/kaeswasser-lage-monitor"
BRANCH = "lage-pages-20270101"
TIMEOUT = 20

SENSITIVE = re.compile(
    r"api[_-]?key|apikey|access[_-]?key|private[_-]?key|token|passw(?:or)?d|passwort|passwd|pwd|secret|credential",
    re.IGNORECASE,
)
PUSHOVER = re.compile(r"push|token|user|key", re.IGNORECASE)

ASSIGNMENT = re.compile(
    r"""(?P<name>[A-Za-z_][A-Za-z0-9_-]*)"""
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


def read_checked():
    try:
        with open(SOURCE, "rb") as fh:
            data = fh.read()
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != EXPECTED_SIZE or digest[:16] != EXPECTED_SHA16:
            raise Abort(
                "Abbruch: Die Datei entspricht nicht dem erwarteten Stand "
                "(Hash " + digest[:16] + ", " + str(len(data)) + " Bytes; erwartet "
                + EXPECTED_SHA16 + ", " + str(EXPECTED_SIZE) + " Bytes). Nichts hochgeladen."
            )
        print("OK: Datei geprüft (sha16 " + digest[:16] + ", " + str(len(data)) + " Bytes).")
        hits = scan(data)
        if hits:
            print("Abbruch: Mögliche Zugangsdaten in lage_pages.py gefunden:")
            for line, kind in hits:
                print("  Zeile " + str(line) + ": " + kind)
            raise Abort("Nichts hochgeladen. Es wurde keine Netzwerkverbindung aufgebaut.")
        print("OK: Keine Zugangsdaten gefunden.")
        return data
    except Abort:
        raise
    except OSError:
        raise Abort("Abbruch: " + SOURCE + " konnte nicht gelesen werden.")
    except Exception:
        raise Abort("Abbruch: Die lokale Datei konnte nicht geprüft werden.")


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
        raise Abort("Abbruch: Die Git-Prüfsumme konnte nicht berechnet werden.")


def upload(data):
    token = None
    headers = None
    state = {"created": False}
    try:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass("GitHub-Token eingeben (Eingabe bleibt unsichtbar): ")
        except getpass.GetPassWarning:
            raise Abort("Abbruch: Verdeckte Eingabe nicht möglich. Bitte in einem Terminal starten.")
        token = token.strip()
        if not token:
            raise Abort("Abbruch: Kein Token eingegeben.")
        if any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
            raise Abort("Abbruch: Das Token enthält ungültige Zeichen oder Leerzeichen.")

        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "prepper-upload-lage-pages",
        }
        opener = make_opener()

        def request(method, path, payload=None, allow404=False):
            req = None
            try:
                body = None
                if payload is not None:
                    body = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(API + REPO + path, data=body, headers=headers, method=method)
                if payload is not None:
                    req.add_header("Content-Type", "application/json")
                with opener.open(req, timeout=TIMEOUT) as response:
                    raw = response.read()
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                try:
                    if exc.code == 404 and allow404:
                        return None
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
            except GitHubError:
                raise
            except Exception:
                raise Abort("Abbruch: Zeitüberschreitung, Netzwerkfehler oder ungültige Antwort von GitHub.") from None
            finally:
                req = None

        try:
            repo = request("GET", "")
            if not isinstance(repo, dict) or repo.get("private") is not True:
                raise Abort("Abbruch: Das Ziel-Repository ist nicht als privat erkennbar. Nichts hochgeladen.")

            encoded_branch = urllib.parse.quote(BRANCH, safe="")
            exists = "Abbruch: Der Branch " + BRANCH + " existiert bereits. Nichts geändert."

            main_ref = request("GET", "/git/ref/heads/main")
            main_sha = main_ref["object"]["sha"]
            if not isinstance(main_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", main_sha):
                raise Abort("Abbruch: GitHub hat keinen gültigen Commit für main geliefert.")

            if request("GET", "/git/ref/heads/" + encoded_branch, allow404=True) is not None:
                raise Abort(exists)

            try:
                created = request("POST", "/git/refs", {"ref": "refs/heads/" + BRANCH, "sha": main_sha})
            except GitHubError as exc:
                if exc.status == 422 and "already exists" in exc.github_message.lower():
                    print(str(exc))
                    raise Abort(exists) from None
                raise
            state["created"] = True
            if created.get("ref") != "refs/heads/" + BRANCH:
                raise Abort("Abbruch: GitHub hat den neuen Branch nicht wie erwartet bestätigt.")

            existing = request("GET", "/contents/lage_pages.py?ref=" + encoded_branch, allow404=True)
            payload = {
                "message": "lage_pages.py vom Live-Pi (sha16 f01e3de56f415e5d)",
                "content": base64.b64encode(data).decode("ascii"),
                "branch": BRANCH,
            }
            if existing is not None:
                if not isinstance(existing, dict) or existing.get("type") != "file" or not existing.get("sha"):
                    raise Abort("Abbruch: lage_pages.py ist auf dem Branch keine normale Datei.")
                payload["sha"] = existing["sha"]

            result = request("PUT", "/contents/lage_pages.py", payload)
            commit = result["commit"]["sha"]
            content = result.get("content") or {}
            if content.get("sha") != git_blob(data):
                raise Abort(
                    "GitHub hat den Upload nicht mit der erwarteten Datei-Prüfsumme bestätigt. Commit: "
                    + redact(commit, token)
                )
            print("OK: lage_pages.py wurde hochgeladen.")
            print("Branch: " + BRANCH)
            print("Commit: " + redact(commit, token))
            print("main wurde nicht geändert. Es wurde kein Pull Request erstellt.")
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
        print("Hinweis: Der neue Branch " + BRANCH + " wurde bereits angelegt. Bitte auf GitHub prüfen.")
    return code


def main():
    try:
        data = read_checked()
        return upload(data)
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
        exit_code = main()
    except BaseException:
        print("Abbruch: Unerwarteter Fehler.")
        exit_code = 1
    sys.exit(exit_code)
