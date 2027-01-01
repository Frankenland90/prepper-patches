#!/usr/bin/env python3
"""E3DC Differenzscan. Ausschließlich lesend mit Modbus-Funktionscode 0x03."""
import json
import os
import socket
import struct
import sys
import tempfile
import time

HOST = "192.168.178.52"
PORT = 502
UNIT = 1
TIMEOUT = 1.5
TOTAL = 1300
CHUNK = 100
REQUEST_PAUSE = 0.05
SCAN_PAUSE = 5.0
FOLDER = "/home/fmg/prepper-patch-probes"
SERIAL_START = 35
SERIAL_END = 51

EXCEPTIONS = {
    1: "Funktion nicht erlaubt",
    2: "Datenadresse nicht vorhanden oder nicht erlaubt",
    3: "Datenwert nicht erlaubt",
    4: "Gerätefehler",
    5: "Anfrage angenommen, noch in Bearbeitung",
    6: "Gerät beschäftigt",
    7: "Negative Quittung",
    8: "Speicher-Paritätsfehler",
    10: "Gateway-Pfad nicht verfügbar",
    11: "Gateway-Ziel antwortet nicht",
}
EMERGENCY = {
    0: "Notstrom nicht unterstützt",
    1: "Notstrom aktiv",
    2: "Notstrom nicht aktiv",
    3: "Notstrom nicht verfügbar",
    4: "Motorschalter in falscher Position",
}
KNOWN_NUMERIC = set(range(0, 3)) | set(range(67, 137))


class ScanError(Exception):
    pass


class ModbusError(Exception):
    def __init__(self, code):
        try:
            self.code = code
            super().__init__("Modbus-Ausnahme %d: %s" % (code, EXCEPTIONS.get(code, "unbekannter Ausnahmecode")))
        except Exception:
            raise


def paths():
    try:
        return (os.path.join(FOLDER, "e3dc-diffscan-vorher.json"),
                os.path.join(FOLDER, "e3dc-diffscan-nachher.txt"))
    except Exception:
        raise ScanError("Dateipfade konnten nicht ermittelt werden") from None


def ranges(addresses):
    try:
        groups = []
        for a in sorted(set(addresses)):
            if groups and a == groups[-1][1] + 1:
                groups[-1][1] = a
            else:
                groups.append([a, a])
        if not groups:
            return "keine"
        return ", ".join(str(40001 + a) if a == b else "%d-%d" % (40001 + a, 40001 + b)
                         for a, b in groups)
    except Exception:
        raise ScanError("Bereichsangabe fehlgeschlagen") from None


class Client:
    def __init__(self):
        try:
            self.sock = None
            self.tid = 0
            self.requests = 0
        except Exception:
            raise ScanError("Verbindung konnte nicht vorbereitet werden") from None

    def close(self):
        try:
            if self.sock is not None:
                sock, self.sock = self.sock, None
                sock.close()
        except Exception:
            self.sock = None

    def recv_exact(self, size, deadline):
        try:
            data = bytearray()
            while len(data) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self.sock.settimeout(remaining)
                part = self.sock.recv(size - len(data))
                if not part:
                    raise ScanError("Verbindung vom E3DC geschlossen")
                data.extend(part)
            return bytes(data)
        except (TimeoutError, socket.timeout):
            raise ScanError("Zeitüberschreitung (1,5 s)") from None
        except ScanError:
            raise
        except Exception:
            raise ScanError("Fehler beim Empfangen der Antwort") from None

    def once(self, start, count):
        try:
            if not (0 <= start < TOTAL and 1 <= count <= CHUNK and start + count <= TOTAL):
                raise ScanError("Ungültiger Lesebereich")
            if self.requests:
                time.sleep(REQUEST_PAUSE)
            self.requests += 1
            deadline = time.monotonic() + TIMEOUT
            if self.sock is None:
                self.sock = socket.create_connection((HOST, PORT), timeout=TIMEOUT)
            self.tid = (self.tid % 65535) + 1
            request = struct.pack(">HHHBBHH", self.tid, 0, 6, UNIT, 3, start, count)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            self.sock.settimeout(remaining)
            self.sock.sendall(request)

            tid, protocol, length, unit = struct.unpack(">HHHB", self.recv_exact(7, deadline))
            if tid != self.tid:
                raise ScanError("Falsche Transaktionskennung")
            if protocol != 0:
                raise ScanError("Falsche Protokollkennung")
            if unit != UNIT:
                raise ScanError("Falsche Gerätekennung")
            if length not in (3, 3 + 2 * count):
                raise ScanError("Falsche Antwortlänge")
            pdu = self.recv_exact(length - 1, deadline)
            if pdu[0] == 0x83:
                if length != 3 or len(pdu) != 2:
                    raise ScanError("Ungültige Länge einer Ausnahmeantwort")
                raise ModbusError(pdu[1])
            if pdu[0] != 3:
                raise ScanError("Unerwarteter Funktionscode in der Antwort")
            if length != 3 + 2 * count or len(pdu) != 2 + 2 * count:
                raise ScanError("Antwortlänge passt nicht zur Anzahl der Register")
            if pdu[1] != 2 * count:
                raise ScanError("Falsche Byteanzahl in der Antwort")
            return list(struct.unpack(">%dH" % count, pdu[2:]))
        except ModbusError:
            raise
        except (TimeoutError, socket.timeout):
            self.close()
            raise ScanError("Zeitüberschreitung (1,5 s)") from None
        except ScanError:
            self.close()
            raise
        except ConnectionRefusedError:
            self.close()
            raise ScanError("Verbindung abgelehnt") from None
        except OSError:
            self.close()
            raise ScanError("Keine Verbindung zum E3DC oder Netzwerkfehler") from None
        except Exception:
            self.close()
            raise ScanError("Unerwarteter Fehler beim Lesen") from None

    def read(self, start, count):
        try:
            return self.once(start, count)
        except ModbusError as exc:
            if exc.code in (5, 6):
                try:
                    time.sleep(0.2)
                    return self.once(start, count)
                except (ModbusError, ScanError):
                    raise
                except Exception:
                    raise ScanError("Wiederholung fehlgeschlagen") from None
            raise
        except ScanError as exc:
            # Eine einzelne Zeitüberschreitung oder abgebrochene Verbindung einmal wiederholen.
            if str(exc) in ("Zeitüberschreitung (1,5 s)", "Verbindung vom E3DC geschlossen"):
                try:
                    return self.once(start, count)
                except (ModbusError, ScanError):
                    raise
                except Exception:
                    raise ScanError("Wiederholung fehlgeschlagen") from None
            raise
        except Exception:
            raise ScanError("Lesefehler") from None


def read_split(client, start, count, data, plan):
    try:
        try:
            values = client.read(start, count)
        except ModbusError as exc:
            if exc.code == 1:
                raise ScanError(str(exc)) from None
            if count > 1:
                half = count // 2
                read_split(client, start, half, data, plan)
                read_split(client, start + half, count - half, data, plan)
            else:
                plan.append((start, 1, False))
            return
        # Die Seriennummer wird nur während der Auswertung im Speicher benötigt,
        # um Kopien in anderen Registern zu erkennen.
        for offset, value in enumerate(values):
            data[start + offset] = value
        plan.append((start, count, True))
    except (ScanError, ModbusError):
        raise
    except Exception:
        raise ScanError("Registerbereich konnte nicht gelesen werden") from None


def merge_plan(plan):
    try:
        merged = []
        for start, count, ok in sorted(plan):
            if (merged and ok and merged[-1][2]
                    and merged[-1][0] + merged[-1][1] == start
                    and merged[-1][1] + count <= CHUNK):
                old = merged[-1]
                merged[-1] = (old[0], old[1] + count, True)
            else:
                merged.append((start, count, ok))
        return merged
    except Exception:
        raise ScanError("Leseplan konnte nicht erstellt werden") from None


def full_scan(number, total_scans, plan=None):
    client = Client()
    data = {}
    new_plan = []
    try:
        if plan is None:
            plan = [(s, min(CHUNK, TOTAL - s), True) for s in range(0, TOTAL, CHUNK)]
        next_progress = 200
        for start, count, ok in plan:
            if ok:
                read_split(client, start, count, data, new_plan)
            else:
                new_plan.append((start, count, False))
            done = start + count
            if start == 0 and data.get(0) != 0xE3DC:
                raise ScanError("E3DC-Kennung fehlt. Bitte Modbus-Protokoll E3DC und Verbindung prüfen.")
            if done >= next_progress or done == TOTAL:
                print("Messung %d/%d: %d/%d Register geprüft" % (number, total_scans, done, TOTAL), flush=True)
                while next_progress <= done:
                    next_progress += 200
        return data, merge_plan(new_plan), client.requests
    except ScanError:
        raise
    except Exception:
        raise ScanError("Messung fehlgeschlagen") from None
    finally:
        client.close()


def printable(b):
    try:
        return 32 <= b <= 126
    except Exception:
        raise ScanError("Zeichenprüfung fehlgeschlagen") from None


def filtered(scans):
    """Entfernt Identifikationsdaten und textähnliche Register aus allen Messungen."""
    try:
        hidden = set(range(3, 67))
        serials = set()
        for data in scans:
            raw = bytearray()
            for a in range(SERIAL_START, SERIAL_END):
                if a not in data:
                    break
                raw.extend(struct.pack(">H", data[a]))
            serial = bytes(raw).split(b"\x00", 1)[0].strip()
            if len(serial) >= 4:
                serials.add(serial)

            # Zusammenhängende lesbare Bereiche in beiden Bytereihenfolgen prüfen.
            segments = []
            for a in sorted(data):
                if segments and a == segments[-1][0] + len(segments[-1][1]):
                    segments[-1][1].append(data[a])
                else:
                    segments.append((a, [data[a]]))
            for base, values in segments:
                normal = b"".join(struct.pack(">H", v) for v in values)
                swapped = b"".join(struct.pack("<H", v) for v in values)
                for stream in (normal, swapped):
                    i = 0
                    while i < len(stream):
                        if printable(stream[i]):
                            j = i + 1
                            while j < len(stream) and printable(stream[j]):
                                j += 1
                            if j - i >= 3:
                                for k in range(i // 2, (j - 1) // 2 + 1):
                                    a = base + k
                                    if a not in KNOWN_NUMERIC:
                                        hidden.add(a)
                            i = j
                        else:
                            i += 1

            for a, v in data.items():
                if a in KNOWN_NUMERIC:
                    continue
                hi, lo = v >> 8, v & 255
                if printable(hi) and printable(lo):
                    hidden.add(a)

            # Text mit nur einem Zeichen pro Register (z. B. UTF-16).
            for shift in (0, 8):
                run = []
                for a in range(TOTAL + 1):
                    v = data.get(a)
                    yes = False
                    if v is not None and a not in KNOWN_NUMERIC:
                        ch = (v >> 8) if shift else (v & 255)
                        other = (v & 255) if shift else (v >> 8)
                        yes = other == 0 and printable(ch)
                    if yes:
                        run.append(a)
                    else:
                        if len(run) >= 4:
                            hidden.update(run)
                        run = []

        # Einzelne Randzeichen an Textblöcken ebenfalls ausblenden.
        edges = set()
        for data in scans:
            for a in hidden:
                for n in (a - 1, a + 1):
                    v = data.get(n)
                    if v is None or n in hidden or n in KNOWN_NUMERIC:
                        continue
                    hi, lo = v >> 8, v & 255
                    if (hi == 0 and printable(lo)) or (lo == 0 and printable(hi)):
                        edges.add(n)
        hidden.update(edges)

        # Kopien der Seriennummer, auch fragmentweise und mit anderer Bytereihenfolge.
        for data in scans:
            positions = {}
            stream = bytearray()
            for a in range(TOTAL):
                v = data.get(a, 0)
                stream.extend(struct.pack(">H", v))
            normal = bytes(stream)
            swapped = b"".join(struct.pack("<H", data.get(a, 0)) for a in range(TOTAL))
            needles = set()
            for serial in serials:
                for i in range(0, len(serial) - 3):
                    needles.add(serial[i:i + 4])
            for needle in needles:
                for data_stream in (normal, swapped):
                    pos = data_stream.find(needle)
                    while pos != -1:
                        for k in range(pos // 2, (pos + len(needle) - 1) // 2 + 1):
                            if k < TOTAL:
                                hidden.add(k)
                        pos = data_stream.find(needle, pos + 1)
        return hidden
    except ScanError:
        raise
    except Exception:
        raise ScanError("Textfilter fehlgeschlagen; es wurden keine Daten gespeichert") from None


def apply_filter(scans, hidden):
    try:
        return [{a: v for a, v in data.items() if a not in hidden} for data in scans]
    except Exception:
        raise ScanError("Daten konnten nicht gefiltert werden") from None


def variations(scans):
    try:
        noisy = set()
        first = scans[0]
        keys = set().union(*(set(s) for s in scans))
        for a in keys:
            values = [s.get(a) for s in scans]
            if any(v != values[0] for v in values[1:]):
                noisy.add(a)
        return noisy
    except Exception:
        raise ScanError("Änderungsprüfung fehlgeschlagen") from None


def signed32(high, low):
    try:
        value = (high << 16) | low
        return value - 0x100000000 if value >= 0x80000000 else value
    except Exception:
        raise ScanError("32-Bit-Wert konnte nicht dekodiert werden") from None


def collect(count, unreadable_before=None):
    try:
        scans = []
        plan = None
        if unreadable_before is not None:
            plan = []
            for a in range(TOTAL):
                ok = a not in unreadable_before
                if (plan and plan[-1][2] == ok
                        and (not ok or plan[-1][1] < CHUNK)):
                    start, length, _ = plan[-1]
                    plan[-1] = (start, length + 1, ok)
                else:
                    plan.append((a, 1, ok))
        requests = 0
        begin = time.monotonic()
        for n in range(1, count + 1):
            if n > 1:
                print("Warte %.0f Sekunden ..." % SCAN_PAUSE, flush=True)
                time.sleep(SCAN_PAUSE)
            data, plan, req = full_scan(n, count, plan)
            scans.append(data)
            requests += req
        hidden = filtered(scans)
        clean = apply_filter(scans, hidden)
        scans.clear()
        # Für die Ausgabe werden nicht lesbare Register aus dem Leseplan genommen.
        unreadable = set()
        for start, length, ok in plan:
            if not ok:
                unreadable.update(range(start, start + length))
        readable = set()
        for start, length, ok in plan:
            if ok:
                readable.update(range(start, start + length))
        print("Fertig: %d Leseanfragen in %.1f Sekunden." % (requests, time.monotonic() - begin), flush=True)
        return {
            "scans": clean,
            "hidden": hidden,
            "noisy": variations(clean) - hidden,
            "unreadable": unreadable,
            "readable": readable,
        }
    except ScanError:
        raise
    except Exception:
        raise ScanError("Messreihe fehlgeschlagen") from None


def atomic_write(path, text):
    temp = None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".e3dc-diffscan-", dir=os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
        os.replace(temp, path)
        temp = None
    except Exception:
        raise ScanError("Datei konnte nicht gespeichert werden") from None
    finally:
        try:
            if temp is not None and os.path.exists(temp):
                os.unlink(temp)
        except Exception:
            pass


def capacity_kinds(v):
    try:
        kinds = []
        if 3000 <= v <= 40000:
            kinds.append("Wh")
        if 30 <= v <= 400:
            kinds.append("0,1 kWh")
        if 300 <= v <= 4000:
            kinds.append("0,01 kWh")
        if 20 <= v <= 400:
            kinds.append("Ah")
        return kinds
    except Exception:
        raise ScanError("Kandidatenprüfung fehlgeschlagen") from None


def emit_candidates(lines, title, entries):
    try:
        lines.append("")
        lines.append("%s (%d):" % (title, len(entries)))
        if not entries:
            lines.append("keine")
            return
        for i in range(0, len(entries), 6):
            lines.append("  " + " | ".join(entries[i:i + 6]))
    except Exception:
        raise ScanError("Kandidatenausgabe fehlgeschlagen") from None


def context(lines, values, label):
    try:
        def val(reg):
            try:
                return values.get(reg - 40001)
            except Exception:
                raise ScanError("Kontextwert nicht verfügbar") from None

        soc, emergency, ems = val(40083), val(40084), val(40085)
        soc_text = "%d %%" % soc if soc is not None else "nicht verfügbar"
        em_text = "%d (%s)" % (emergency, EMERGENCY.get(emergency, "unbekannt")) if emergency is not None else "nicht verfügbar"
        if ems is None:
            ems_text = "nicht verfügbar"
        else:
            bits = [str(i) for i in range(16) if ems & (1 << i)]
            ems_text = "%d (gesetzte Bits: %s)" % (ems, ",".join(bits) if bits else "keine")
        lines.append("%s: SOC %s; 40084 Notstrom %s; 40085 EMS %s" % (label, soc_text, em_text, ems_text))
    except ScanError:
        raise
    except Exception:
        raise ScanError("Kontext konnte nicht ausgegeben werden") from None


def summary(lines, result):
    try:
        lines.append("Gelesene Register: %d von %d" % (len(result["readable"]), TOTAL))
        lines.append("Nicht lesbare Register (%d): %s" % (len(result["unreadable"]), ranges(result["unreadable"])))
        lines.append("Ausgeblendete Identifikations- und Textregister (%d): %s" % (
            len(result["hidden"]), ranges(result["hidden"])))
        lines.append("Ausgeblendete Register werden weder gespeichert noch verglichen; darunter können auch einzelne Zahlenwerte sein, die wie Textzeichen aussehen.")
        lines.append("Veränderliche Register während der Messung: %d" % len(result["noisy"]))
        if result["noisy"]:
            lines.append("Veränderlich: " + ranges(result["noisy"]))
    except ScanError:
        raise
    except Exception:
        raise ScanError("Zusammenfassung fehlgeschlagen") from None


def before():
    try:
        before_path, _ = paths()
        result = collect(3)
        data = result["scans"][-1]
        noisy, hidden = result["noisy"], result["hidden"]

        # Nur Zahlen und fest definierte Feldnamen speichern.
        snapshot = {
            "format": 1,
            "zeit": int(time.time()),
            "werte": [[a, data[a]] for a in sorted(data)],
            "rauschen": sorted(noisy),
            "ausgeblendet": sorted(hidden),
            "unlesbar": sorted(result["unreadable"]),
        }
        atomic_write(before_path, json.dumps(snapshot, separators=(",", ":")) + "\n")

        lines = [""]
        summary(lines, result)
        context(lines, data, "Aktuell")

        wh, other, percent, pairs = [], [], [], []
        for a in sorted(data):
            v = data[a]
            if a in noisy or v == 0 or a in hidden or a == 0:
                continue
            reg = 40001 + a
            if 3000 <= v <= 40000:
                wh.append("%d=%d" % (reg, v))
            small = [k for k in capacity_kinds(v) if k not in ("Wh",)]
            if v <= 400 and small:
                other.append("%d=%d" % (reg, v))
            if 1 <= v <= 100:
                percent.append("%d=%d" % (reg, v))

            b = a + 1
            if b in data and b not in noisy and b not in hidden:
                w = data[b]
                cdab = signed32(w, v)
                abcd = signed32(v, w)
                # Nur Paare, die zusätzlich zum einzelnen 16-Bit-Wert Information liefern.
                if w != 0 and 3000 <= cdab <= 40000:
                    pairs.append("%d-%d CDAB=%d" % (reg, reg + 1, cdab))
                if v != 0 and abcd != v and 3000 <= abcd <= 40000 and w != 0:
                    pairs.append("%d-%d ABCD=%d" % (reg, reg + 1, abcd))

        lines.append("")
        lines.append("NUR KANDIDATEN – keine Deutung der Register. Aufgeführt sind stabile Werte ungleich null.")
        lines.append("Die Einheiten und Skalierungen sind unbekannt; viele Werte haben andere Bedeutungen.")
        emit_candidates(lines, "Kandidaten 16 Bit, 3000-40000 (mögliche Kapazität oder Reserveenergie in Wh)", wh)
        emit_candidates(lines, "Zusätzliche Kandidaten 32 Bit, 3000-40000 Wh", pairs)
        emit_candidates(lines, "Kandidaten 16 Bit, 20-400 (möglich: 0,1 kWh, 0,01 kWh oder Ah)", other)
        emit_candidates(lines, "Kandidaten 16 Bit, 401-2999 (möglich: 0,01 kWh oder Reserveenergie in Wh)", 
                        ["%d=%d" % (40001 + a, data[a]) for a in sorted(data)
                         if a not in noisy and a not in hidden and 401 <= data[a] <= 2999])
        emit_candidates(lines, "Kandidaten 16 Bit, 1-100 (mögliche Reserveeinstellung in Prozent)", percent)
        lines.append("")
        lines.append("Gespeichert unter: " + before_path)
        lines.append("Jetzt die Notstromreserve am E3DC ändern, zum Beispiel um genau +10 %. Danach 1 Minute warten und den Befehl für nachher ausführen.")
        print("\n".join(lines), flush=True)
    except ScanError:
        raise
    except Exception:
        raise ScanError("Vorher-Messung fehlgeschlagen") from None


def load_before():
    try:
        before_path, _ = paths()
        if not os.path.isfile(before_path):
            raise ScanError("Keine Vorher-Messung gefunden. Bitte zuerst den Modus vorher ausführen.")
        with open(before_path, "r", encoding="utf-8") as handle:
            snap = json.load(handle)
        if not isinstance(snap, dict) or snap.get("format") != 1:
            raise ScanError("Vorher-Datei ist ungültig. Bitte vorher erneut ausführen.")

        def address(a):
            try:
                if type(a) is not int or not 0 <= a < TOTAL:
                    raise ValueError()
                return a
            except Exception:
                raise ScanError("Vorher-Datei enthält ungültige Adressen.") from None

        values = {}
        for pair in snap["werte"]:
            a, v = pair
            address(a)
            if type(v) is not int or not 0 <= v <= 65535:
                raise ScanError("Vorher-Datei enthält ungültige Werte.")
            values[a] = v
        noisy = set(address(a) for a in snap["rauschen"])
        hidden = set(address(a) for a in snap["ausgeblendet"]) | set(range(3, 67))
        unreadable = set(address(a) for a in snap["unlesbar"])
        stamp = snap["zeit"]
        if type(stamp) is not int or values.get(0) != 0xE3DC:
            raise ScanError("Vorher-Datei ist ungültig. Bitte vorher erneut ausführen.")
        values = {a: v for a, v in values.items() if a not in hidden}
        return {"time": stamp, "values": values, "noisy": noisy - hidden,
                "hidden": hidden, "unreadable": unreadable}
    except ScanError:
        raise
    except Exception:
        raise ScanError("Vorher-Datei konnte nicht gelesen werden.") from None


def pair_text(old, new, first, noisy, hidden):
    try:
        a, b = first, first + 1
        label = "%d-%d" % (40001 + a, 40001 + b)
        if a < 0 or b >= TOTAL or any(x not in old or x not in new or x in hidden for x in (a, b)):
            return label + ": nicht verfügbar oder ausgeblendet"
        if a in noisy or b in noisy:
            return label + ": veränderlich, nicht verglichen"
        o1, n1 = signed32(old[b], old[a]), signed32(new[b], new[a])
        o2, n2 = signed32(old[a], old[b]), signed32(new[a], new[b])
        return "%s: CDAB %d -> %d (%+d); ABCD %d -> %d (%+d)" % (
            label, o1, n1, n1 - o1, o2, n2, n2 - o2)
    except ScanError:
        raise
    except Exception:
        raise ScanError("32-Bit-Vergleich fehlgeschlagen") from None


def after():
    try:
        _, after_path = paths()
        prev = load_before()
        elapsed = int(time.time()) - prev["time"]
        result = collect(2, prev["unreadable"])
        new = result["scans"][-1]
        old = prev["values"]
        hidden = prev["hidden"] | result["hidden"]

        # Auch Werte, die erst durch Kombination als textähnlich erkennbar werden,
        # vorsorglich aus dem Vergleich nehmen.
        extra_hidden = filtered([old, new])
        hidden.update(extra_hidden)

        old = {a: v for a, v in old.items() if a not in hidden}
        new = {a: v for a, v in new.items() if a not in hidden}
        noisy = (prev["noisy"] | result["noisy"]) - hidden

        changed = []
        availability = []
        for a in range(TOTAL):
            if a in hidden:
                continue
            if (a in old) != (a in new):
                availability.append(a)
                noisy.discard(a)
                continue
            if a in old and a not in noisy and old[a] != new[a]:
                changed.append(a)

        lines = [""]
        summary(lines, result)
        lines.append("Zeit seit der Vorher-Messung: %d Minuten" % max(0, elapsed // 60))
        if elapsed < 60:
            lines.append("Hinweis: Seit der Vorher-Messung ist noch keine Minute vergangen.")
        context(lines, old, "Vorher")
        context(lines, new, "Nachher")
        lines.append("Ignorierte veränderliche Register insgesamt: %d" % len(noisy))
        if availability:
            lines.append("Lesbarkeit zwischen vorher und nachher geändert: " + ranges(availability))

        lines.append("")
        lines.append("Stabile Register mit geändertem Wert: %d" % len(changed))
        lines.append("Auch diese Änderungen sind nur Hinweise und beweisen noch nicht, wo die Notstromreserve liegt.")
        if changed:
            lines.append("Register  vorher -> nachher  Differenz (16 Bit)")
        for a in changed:
            o, n = old[a], new[a]
            lines.append("%d  %d -> %d  %+d" % (40001 + a, o, n, n - o))
            for first in (a, a - 1):
                if 0 <= first < TOTAL - 1:
                    lines.append("  int32 " + pair_text(old, new, first, noisy, hidden))

        # Geänderte ausgeblendete Register werden nicht einzeln rekonstruiert.
        lines.append("")
        lines.append("Gespeichert unter: " + after_path)
        text = "\n".join(lines) + "\n"
        atomic_write(after_path, text)
        print(text, end="", flush=True)
    except ScanError:
        raise
    except Exception:
        raise ScanError("Nachher-Messung fehlgeschlagen") from None


def main():
    try:
        if len(sys.argv) != 2 or sys.argv[1] not in ("vorher", "nachher"):
            print("Bitte nur vorher oder nachher als Argument angeben.")
            return 2
        print("E3DC %s:%d, Gerätekennung %d, nur lesend (Modbus 0x03), Modus %s." % (
            HOST, PORT, UNIT, sys.argv[1]), flush=True)
        if sys.argv[1] == "vorher":
            before()
        else:
            after()
        return 0
    except KeyboardInterrupt:
        print("Abgebrochen.")
        return 130
    except ScanError as exc:
        print("Fehler: " + str(exc))
        return 1
    except Exception:
        print("Fehler: Differenzscan unerwartet beendet.")
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        print("Fehler: Differenzscan konnte nicht ausgeführt werden.")
        sys.exit(1)
