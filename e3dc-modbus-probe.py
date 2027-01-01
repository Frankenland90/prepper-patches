#!/usr/bin/env python3
"""E3DC Modbus-TCP-Prüfskript: ausschließlich lesen (Funktionscode 0x03)."""
import json
import os
import socket
import struct
import sys
import time

HOST = "192.168.178.52"
PORT = 502
UNIT = 1
TIMEOUT = 1.5
PAUSE = 10
MAGIC = 0xE3DC
CHUNKS = ((0, 60), (60, 60), (120, 20))
SERIAL_START = 35
SERIAL_END = 51

EXCEPTIONS = {
    1: "Funktion nicht erlaubt",
    2: "Datenadresse nicht vorhanden oder nicht erlaubt",
    3: "Datenwert nicht erlaubt",
    4: "Gerätefehler",
    5: "Anfrage angenommen, noch in Bearbeitung",
    6: "Gerät beschäftigt",
    8: "Speicher-Paritätsfehler",
    10: "Gateway-Pfad nicht verfügbar",
    11: "Gateway-Ziel antwortet nicht",
}
EMERGENCY = {
    0: "Notstrom nicht unterstützt",
    1: "Notstrom aktiv (Stromnetz ausgefallen)",
    2: "Notstrom nicht aktiv",
    3: "Notstrom nicht verfügbar",
    4: "Motorschalter in falscher Position",
}
EMS_BITS = [
    "Laden gesperrt",
    "Entladen gesperrt",
    "Notstrom möglich",
    "Wetterbasiertes Laden",
    "Abregelung",
    "Ladesperrzeit aktiv",
    "Entladesperrzeit aktiv",
]
METERS = {
    1: "Wurzelleistungsmesser",
    2: "Externe Produktion",
    3: "Zweirichtungszähler",
    4: "Externer Verbrauch",
    5: "Farm",
    6: "Wird nicht verwendet",
    7: "Wallbox",
    8: "Externer Leistungsmesser Farm",
    9: "Datenanzeige",
    10: "Regelungsbypass",
}
SG_READY = {
    1: "Sperrbetrieb",
    2: "Normalbetrieb",
    3: "PV-Überschussbetrieb",
    4: "Betrieb für Abregelung",
}
POWER = {
    40068: ("pv", "PV"),
    40070: ("batterie", "Batterie (+ laden / - entladen)"),
    40072: ("haus", "Hausverbrauch"),
    40074: ("netz", "Netz (+ Bezug / - Einspeisung)"),
    40076: ("zusatz", "Zusätzliche Einspeiser"),
    40078: ("wallbox", "Wallbox (nur Rohwert)"),
    40080: ("wallbox_solar", "Wallbox-Solar (nur Rohwert)"),
}
STRINGS = {
    40004: "Hersteller",
    40020: "Modell",
    40036: "Seriennummer",
    40052: "Firmware",
}


class ModbusError(Exception):
    def __init__(self, code):
        try:
            self.code = code
            super().__init__("Modbus-Ausnahme %d: %s" % (code, EXCEPTIONS.get(code, "unbekannter Ausnahmecode")))
        except Exception:
            raise


class ProbeError(Exception):
    pass


class Report:
    def __init__(self):
        try:
            self.pending = []
            self.saved = []
            self.secrets = set()
        except Exception:
            raise ProbeError("Ausgabe konnte nicht vorbereitet werden") from None

    def add(self, text=""):
        try:
            self.pending.append(str(text))
        except Exception:
            raise ProbeError("Ausgabe konnte nicht gespeichert werden") from None

    def add_secrets(self, data):
        try:
            raw = b"".join(struct.pack(">H", data[a]) for a in range(SERIAL_START, SERIAL_END) if a in data)
            text = decode_text(raw)
            if len(text) >= 4:
                self.secrets.add(text)
                swapped = bytearray(raw)
                swapped[0::2], swapped[1::2] = raw[1::2], raw[0::2]
                other = decode_text(bytes(swapped))
                if len(other) >= 4:
                    self.secrets.add(other)
                clean = text.encode("ascii", "ignore")
                if clean:
                    self.secrets.add(clean.hex().upper())
                    self.secrets.add(clean.hex().lower())
        except Exception:
            raise ProbeError("Seriennummer konnte nicht ausgeblendet werden") from None

    def clean(self, text):
        try:
            for secret in sorted(self.secrets, key=len, reverse=True):
                text = text.replace(secret, "***")
            return text
        except Exception:
            raise ProbeError("Ausgabe konnte nicht bereinigt werden") from None

    def flush(self):
        try:
            text = self.clean("\n".join(self.pending))
            self.pending = []
            if text:
                self.saved.append(text)
                print(text, flush=True)
        except Exception:
            raise ProbeError("Schreibfehler bei der Ausgabe") from None

    def save(self, path):
        try:
            text = self.clean("\n".join(self.saved) + "\n")
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(text)
        except Exception:
            raise ProbeError("Ausgabedatei konnte nicht gespeichert werden") from None


def decode_text(raw):
    try:
        raw = raw.split(b"\x00", 1)[0]
        return "".join(chr(c) if 32 <= c <= 126 else "?" for c in raw).strip()
    except Exception:
        raise ProbeError("Text konnte nicht dekodiert werden") from None


def int32(low, high):
    try:
        return struct.unpack("<i", struct.pack("<HH", low, high))[0]
    except Exception:
        raise ProbeError("32-Bit-Wert konnte nicht dekodiert werden") from None


def ranges(addresses):
    try:
        result = []
        for a in sorted(addresses):
            if result and a == result[-1][1] + 1:
                result[-1][1] = a
            else:
                result.append([a, a])
        return ", ".join(str(40001 + a) if a == b else "%d-%d" % (40001 + a, 40001 + b) for a, b in result)
    except Exception:
        raise ProbeError("Bereichsangabe fehlgeschlagen") from None


class Client:
    def __init__(self):
        try:
            self.sock = None
            self.tid = 0
        except Exception:
            raise ProbeError("Verbindung konnte nicht vorbereitet werden") from None

    def close(self):
        try:
            if self.sock is not None:
                sock = self.sock
                self.sock = None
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
                    raise ProbeError("Verbindung vom E3DC geschlossen")
                data.extend(part)
            return bytes(data)
        except (TimeoutError, socket.timeout):
            raise ProbeError("Zeitüberschreitung (1,5 s)") from None
        except ProbeError:
            raise
        except Exception:
            raise ProbeError("Fehler beim Empfangen der Antwort") from None

    def read(self, start, count):
        try:
            if not (0 <= start <= 65535 and 1 <= count <= 60 and start + count <= 65536):
                raise ProbeError("Ungültiger Lesebereich")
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

            header = self.recv_exact(7, deadline)
            tid, protocol, length, unit = struct.unpack(">HHHB", header)
            if tid != self.tid:
                raise ProbeError("Falsche Transaktionskennung")
            if protocol != 0:
                raise ProbeError("Falsche Protokollkennung")
            if unit != UNIT:
                raise ProbeError("Falsche Gerätekennung")
            if length not in (3, 3 + 2 * count):
                raise ProbeError("Falsche Antwortlänge")
            pdu = self.recv_exact(length - 1, deadline)
            function = pdu[0]
            if function == 0x83:
                if length != 3 or len(pdu) != 2:
                    raise ProbeError("Ungültige Länge einer Ausnahmeantwort")
                raise ModbusError(pdu[1])
            if function != 3:
                raise ProbeError("Unerwarteter Funktionscode in der Antwort")
            if length != 3 + 2 * count or len(pdu) != 2 + 2 * count:
                raise ProbeError("Antwortlänge passt nicht zur Anzahl der Register")
            if pdu[1] != 2 * count:
                raise ProbeError("Falsche Byteanzahl in der Antwort")
            return list(struct.unpack(">%dH" % count, pdu[2:]))
        except ModbusError:
            raise
        except (TimeoutError, socket.timeout):
            self.close()
            raise ProbeError("Zeitüberschreitung (1,5 s)") from None
        except ProbeError:
            self.close()
            raise
        except ConnectionRefusedError:
            self.close()
            raise ProbeError("Verbindung abgelehnt") from None
        except OSError:
            self.close()
            raise ProbeError("Keine Verbindung zum E3DC oder Netzwerkfehler") from None
        except Exception:
            self.close()
            raise ProbeError("Unerwarteter Fehler beim Lesen") from None


def split_read(client, start, count, data, report, split=True):
    try:
        try:
            values = client.read(start, count)
        except ModbusError as exc:
            report.add("Hinweis %s: %s" % (ranges(range(start, start + count)), exc))
            if split and count > 1 and exc.code != 1:
                half = count // 2
                split_read(client, start, half, data, report, split)
                split_read(client, start + half, count - half, data, report, split)
            return
        for offset, value in enumerate(values):
            data[start + offset] = value
    except ProbeError:
        raise
    except Exception:
        raise ProbeError("Registerbereich konnte nicht gelesen werden") from None


def scan(report, number):
    client = Client()
    data = {}
    extra = {}
    started = time.time()
    errors = []
    try:
        try:
            for start, count in CHUNKS:
                split_read(client, start, count, data, report)
        except ProbeError as exc:
            errors.append(str(exc))
            report.add("Fehler: " + str(exc))
        try:
            if data.get(0) == MAGIC and not errors:
                try:
                    values = client.read(205, 4)
                    extra = {40001 + 205 + i: v for i, v in enumerate(values)}
                except ModbusError as exc:
                    report.add("Zusatzprüfung 40206-40209: " + str(exc))
                except ProbeError as exc:
                    report.add("Zusatzprüfung 40206-40209: " + str(exc))
        except Exception:
            report.add("Zusatzprüfung 40206-40209 fehlgeschlagen")
        return {"number": number, "started": started, "data": data, "extra": extra, "errors": errors}
    except Exception:
        raise ProbeError("Messung fehlgeschlagen") from None
    finally:
        client.close()


def render(report, result):
    try:
        data = result["data"]
        extra = result["extra"]
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(result["started"]))
        report.add()
        report.add("=== Messung %d: %s (%d/140 Register gelesen) ===" % (result["number"], stamp, len(data)))
        summary = {"messung": result["number"], "zeit": stamp, "gelesen": len(data)}
        missing = [a for a in range(140) if a not in data]
        if missing:
            report.add("Nicht gelesen: " + ranges(missing))
        if data.get(0) != MAGIC:
            if 0 in data:
                hint = "SunSpec-Kennung erkannt" if data[0] == 0x5375 else "unerwartete Kennung"
                report.add("FEHLER: Register 40001 enthält nicht die E3DC-Kennung 0xE3DC (%s)." % hint)
            else:
                report.add("FEHLER: E3DC-Kennung in Register 40001 nicht lesbar.")
            report.add("Keine Dekodierung und keine Rohwertausgabe, damit keine Seriennummer sichtbar wird.")
            report.add("Bitte prüfen: Modbus eingeschaltet, Protokoll E3DC (nicht SunSpec), IP, Port und Gerätekennung.")
            summary["status"] = "kennung_ungueltig"
            if result["errors"]:
                summary["fehler"] = result["errors"]
            return summary

        def get(reg):
            try:
                return data.get(reg - 40001)
            except Exception:
                raise ProbeError("Registerzugriff fehlgeschlagen") from None

        def row(label_reg, raw, text):
            try:
                report.add("%-11s %-11s %s" % (label_reg, raw, text))
            except Exception:
                raise ProbeError("Tabellenzeile fehlgeschlagen") from None

        report.add("%-11s %-11s %s" % ("Register", "Rohwert Hex", "Dekodierter Wert"))
        reg = 40001
        while reg <= 40140:
            if reg in STRINGS:
                first = reg - 40001
                last = first + 16
                label = "%d-%d" % (reg, reg + 15)
                complete = all(a in data for a in range(first, last))
                if reg == 40036:
                    if complete:
                        text = decode_text(b"".join(struct.pack(">H", data[a]) for a in range(first, last)))
                        row(label, "***", "Seriennummer: *** (Länge %d)" % len(text))
                    else:
                        row(label, "***", "Seriennummer: *** (unvollständig gelesen)")
                elif complete:
                    text = decode_text(b"".join(struct.pack(">H", data[a]) for a in range(first, last)))
                    row(label, "(Text)", STRINGS[reg] + ": " + text)
                else:
                    row(label, "-", STRINGS[reg] + ": unvollständig gelesen")
                reg += 16
                continue

            if reg in POWER:
                key, name = POWER[reg]
                low, high = get(reg), get(reg + 1)
                label = "%d-%d" % (reg, reg + 1)
                raw = "%s %s" % ("%04X" % low if low is not None else "----", "%04X" % high if high is not None else "----")
                if low is None or high is None:
                    row(label, raw, name + ": nicht vollständig lesbar")
                    summary[key] = None
                elif reg in (40078, 40080):
                    row(label, raw, name)
                else:
                    value = int32(low, high)
                    row(label, raw, "%s: %d W" % (name, value))
                    summary[key] = value
                reg += 2
                continue

            v = get(reg)
            if v is None:
                row(str(reg), "----", "nicht lesbar")
                reg += 1
                continue
            text = "unbekannt"
            signed = v if v < 32768 else v - 65536
            if reg == 40001:
                text = "E3DC-Kennung: korrekt (0xE3DC)"
            elif reg == 40002:
                text = "Modbus-Firmware: %d.%d" % (v >> 8, v & 255)
            elif reg == 40003:
                text = "Anzahl unterstützter Register: %d" % v
                summary["unterstuetzte_register"] = v
            elif reg == 40082:
                text = "Autarkie: %d %%, Eigenverbrauch: %d %%" % (v >> 8, v & 255)
                summary["autarkie_prozent"] = v >> 8
                summary["eigenverbrauch_prozent"] = v & 255
            elif reg == 40083:
                text = "Batterie-Ladezustand: %d %%" % v
                summary["soc_prozent"] = v
            elif reg == 40084:
                text = "Notstromstatus: %d = %s" % (v, EMERGENCY.get(v, "unbekannt"))
                summary["notstromstatus"] = v
            elif reg == 40085:
                bits = ["Bit %d %s" % (i, EMS_BITS[i] if i < len(EMS_BITS) else "unbekannt") for i in range(16) if v & (1 << i)]
                text = "EMS-Status: " + ("; ".join(bits) if bits else "keine Bits gesetzt")
                summary["ems_status"] = v
            elif reg == 40086:
                text = "EMS Remote Control (V1.90: reserviert): %d" % signed
            elif reg == 40087:
                text = "EMS CTRL (V1.90: reserviert): %d" % v
            elif 40088 <= reg <= 40095:
                text = "WallBox_%d_CTRL (nur Rohwert)" % (reg - 40088)
            elif 40096 <= reg <= 40098:
                text = "DC-String %d Spannung: %d V" % (reg - 40095, v)
            elif 40099 <= reg <= 40101:
                text = "DC-String %d Strom: %.2f A" % (reg - 40098, v * 0.01)
            elif 40102 <= reg <= 40104:
                text = "DC-String %d Leistung: %d W" % (reg - 40101, v)
            elif 40105 <= reg <= 40136:
                meter, offset = divmod(reg - 40105, 4)
                if offset == 0:
                    kind = "kein Typ oder nicht belegt" if v == 0 else METERS.get(v, "unbekannt")
                    text = "Leistungsmesser %d Typ: %d = %s" % (meter, v, kind)
                else:
                    text = "Leistungsmesser %d L%d: %d W" % (meter, offset, signed)
            elif reg == 40137:
                text = "SG-Ready-Status: %d = %s" % (v, SG_READY.get(v, "unbekannt"))
                summary["sg_ready"] = v
            row(str(reg), "%04X" % v, text)
            reg += 1

        keys = ("pv", "netz", "batterie", "zusatz", "haus")
        if all(summary.get(k) is not None for k in keys):
            calc = summary["pv"] + summary["netz"] - summary["batterie"] + summary["zusatz"]
            diff = summary["haus"] - calc
            tolerance = max(100, int(0.10 * max(abs(summary["haus"]), abs(calc))))
            verdict = "plausibel" if abs(diff) <= tolerance else "Abweichung, bitte prüfen"
            report.add("Bilanz: PV + Netz - Batterie + Zusatzeinspeiser = %d W; Haus = %d W; Differenz = %d W -> %s (Toleranz %d W)." % (
                calc, summary["haus"], diff, verdict, tolerance))
            summary["bilanz_differenz_w"] = diff
        else:
            report.add("Bilanz: nicht möglich, Leistungswerte fehlen.")

        if len(extra) == 4:
            remaining = int32(extra[40206], extra[40207])
            full = int32(extra[40208], extra[40209])
            raw1 = "%04X %04X" % (extra[40206], extra[40207])
            raw2 = "%04X %04X" % (extra[40208], extra[40209])
            report.add("Zusatzprüfung 40206-40209 (neuere Firmware ab 2026_04 laut e3dc-ess-modbus):")
            row("40206-40207", raw1, "Gespeicherte Energie: %d Wh (%.2f kWh)" % (remaining, remaining / 1000.0))
            row("40208-40209", raw2, "Energie bei voller Ladung: %d Wh (%.2f kWh)" % (full, full / 1000.0))
            summary["gespeichert_wh"] = remaining
            summary["voll_wh"] = full
        else:
            report.add("Zusatzprüfung 40206-40209: keine Energiewerte verfügbar.")
        summary["status"] = "ok" if not missing else "teilweise"
        if result["errors"]:
            summary["fehler"] = result["errors"]
        return summary
    except ProbeError:
        raise
    except Exception:
        report.pending = []
        raise ProbeError("Messwerte konnten nicht ausgewertet werden") from None


def main():
    report = Report()
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "e3dc-modbus-probe.txt")
    results = []
    summaries = []
    status = 0
    try:
        if len(sys.argv) != 1:
            report.add("Dieses Prüfskript wird ohne Parameter aufgerufen.")
            status = 2
        else:
            report.add("E3DC %s:%d, Gerätekennung %d, nur lesend (Modbus 0x03)." % (HOST, PORT, UNIT))
            report.flush()
            for number in (1, 2):
                if number == 2:
                    report.add()
                    report.add("Warte %s Sekunden bis zur zweiten Messung ..." % PAUSE)
                    report.flush()
                    time.sleep(PAUSE)
                result = scan(report, number)
                results.append(result)
                for previous in results:
                    if previous["data"].get(0) == MAGIC:
                        report.add_secrets(previous["data"])
                summaries.append(render(report, result))
                report.flush()
            if len(results) == 2 and all(r["data"].get(0) == MAGIC for r in results):
                first, second = results[0], results[1]
                changed = [a for a in range(140) if first["data"].get(a) != second["data"].get(a)]
                report.add()
                report.add("Abstand der Messanfänge: %.1f s" % (second["started"] - first["started"]))
                report.add("Geänderte Register: " + (ranges(changed) if changed else "keine"))
            report.add("Die E3DC-Dokumentation V1.6 und V1.90 beschreibt weder eine Notstromreserve noch eine Akkukapazität per Modbus.")
            report.add("Unbekannt bezeichnete Register werden nicht gedeutet. Die Zusatzprüfung liest nur die beiden neueren Energieregister.")
            report.add("JSON " + json.dumps({"messungen": summaries}, ensure_ascii=False, separators=(",", ":")))
            if not summaries or any(s.get("status") == "kennung_ungueltig" for s in summaries):
                status = 1
    except KeyboardInterrupt:
        report.pending = []
        report.add("Abgebrochen.")
        status = 130
    except ProbeError as exc:
        report.pending = [line for line in report.pending if line.startswith(("Hinweis ", "Fehler:", "Zusatzprüfung "))]
        report.add("Fehler: " + str(exc))
        status = 1
    except Exception:
        report.pending = []
        report.add("Fehler: Prüfskript unerwartet beendet.")
        status = 1
    finally:
        try:
            report.flush()
        except Exception:
            status = 1
        try:
            report.save(path)
            print("Gespeichert unter: " + path)
        except Exception:
            print("Fehler: Ausgabedatei konnte nicht gespeichert werden.")
            status = 1
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        print("Fehler: Prüfskript konnte nicht ausgeführt werden.")
        sys.exit(1)
