#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-atis2: ATIS EDDN sauber aufnehmen, decodieren und als eigene Kachel auf /adsb zeigen (Frank, 05.12.2026 13:15, ergaenzt 13:21).

Was passiert (alles lokal, § 5 TTDSG; Lage, Mesh, lage_pages.py unveraendert):
  flugfunk.py   ATIS alle 30 min (bisher 15), Abstimmung 123,075 MHz (Traeger gemessen 123,0755; Anzeige bleibt 'ATIS 123,080'),
                gemeinsames Fenster 121,5 + ATIS (centerfreq 122,290; Rueckfall per sdr_config.json: ATIS allein mit versetzter
                Mittenfrequenz 123,475, 121,5 hat Vorrang), fuer den ATIS-Kanal feste Pegelschwelle squelch_threshold -25 dBFS statt
                SNR-Schwelle (der Dauertraeger zaehlt sonst in den Rauschboden), je Durchgang hoechstens 120 s, danach 30 min Pause
                (ohne Aufnahme nach 5 min neuer Versuch), ATIS bei Whisper unabhaengig vom 5-min-Abstand, Whisper-Timeout 400 s,
                Aufnahmezeit statt Transkriptionszeit, ATIS-Transkript nicht in der Funkspruch-Liste, 'Rohtext' in der Flugfunk-Zeile weg.
  eddn_atis.py  Parser um Taupunkt, Uebergangshoehe/-flaeche und Hinweise erweitert (nur sicher Geparstes), kein Rohtext, Zeit dd.mm.yyyy HH:MM:SS.
  atis_kachel.py (neu) + dashboard.py-Block: eigene Kachel #atisBox direkt nach <!--/acars-->, /api/atis, ein Rahmen, kurze Texte.
  zusatzinfo.py Regel adsb.atis (Default zu, Auto-Auf bei gelb/rot); der Haken laeuft vor _zi_after.
Betroffene Dienste: prepper-sdr und prepper-dashboard (beide importieren flugfunk.py/eddn_atis.py).
Schalter (sdr_config.json, wirken ohne Neustart beim naechsten Durchgang): flugfunk_atis_neu, flugfunk_atis_fenster,
  flugfunk_atis_mitte_mhz, flugfunk_atis_squelch_dbfs; Hilfsoption: --fenster an|aus [--mitte MHZ] [--squelch DBFS].
Guards: flugfunk.py, dashboard.py, zusatzinfo.py, eddn_atis.py auf den erwarteten Stand (sonst Stopp mit Ist-Hash, nichts veraendert);
  acars_kachel.py wird nur gelesen (Marker <!--/acars-->, id="acarsBox"), sein Hash wird gemeldet.
Backups *.bak-atis2-<zeit>, atomar, sequentielle Vorher/Nachher-Messung aller Seiten, Warten auf /api/sysboot/status loading=false,
Journal-Pruefung, automatischer Rollback + Neustart. Keine Zeitsperre. Keine Seriennummern.
Optionen: --selftest (venv-Umschaltung) --dry-run --kein-neustart --basis DIR --fenster an|aus"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

KENNUNG = "atis2"
BASIS = "/home/fmg/prepper-dashboard"
D_SDR = "prepper-sdr"
D_DASH = "prepper-dashboard"
URL = os.environ.get("ATIS2_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
WARTE_SDR_S = int(os.environ.get("ATIS2_SDR_S") or 90)
WARTE_FF_S = int(os.environ.get("ATIS2_FF_S") or 90)
BOOT_MAX_S = int(os.environ.get("ATIS2_BOOT_MAX") or 240)
ATIS_BEOB_S = int(os.environ.get("ATIS2_BEOBACHTEN_S") or 200)
SEITE_PAUSE_S = 5
END_TIMEOUT = 30
END_VERSUCHE = 3
STATUS_API = "/api/sysboot/status"

FF = "flugfunk.py"
EA = "eddn_atis.py"
AK = "atis_kachel.py"
DASH = "dashboard.py"
ZI = "zusatzinfo.py"
AC = "acars_kachel.py"
AC_SOLL = "278b5bc287f5187674e0c79a9b3821475fd35c1f29f1084571a6457d71bb6fc2"

START = {
    FF: ("4e0200d0facbca5d1965bb3490b23f1a93c4c4dbd048fb52ddf842af6d5c20e4", 160279),
    DASH: ("7986149689af3a84e3190364262cd2725ac714024dc4858337dd32074c3e05d1", 1483826),
    ZI: ("27087f9c6e25a37c226daaed28747b08fde55c2c8987f370d3185fbe8b360ac3", 47086),
    EA: ("0420d632a8718860b3be2091383663fcbe95c77cef853f9bddc12e5dfcbaa84f", 46475),
}
ENDE = {
    FF: ("ce1e785768c888c60fc2f892a2be063a4d300f88b7231528676c8e1020b7dd2a", 196396),
    DASH: ("f8acf06eacce0ba02bd208cbb4249f2ff1bcf8b31b2ff40c7a2a3ee216b744aa", 1486054),
    ZI: ("539d781965475644de74bab95880f858cc1a9e9251802a90e6b7fb6fea642e93", 47203),
    EA: ("bd6926b3ed4349ce56ecc647b8bf24999d1c5cb08fc3b18d5196c1a3dfa4d22b", 54402),
    AK: ("8b01229dea31b845accc4c05bc2deac9d5ed70f0431847e0b208acecd0ec0722", 11381),
}
DATEIEN = (EA, AK, FF, ZI, DASH)      # Reihenfolge beim Schreiben: Module zuerst, dashboard.py zuletzt
BESTAND = (EA, FF, ZI, DASH)          # muessen auf dem Pi existieren

SEITEN = ["/", "/energie", "/speicher", "/luft", "/pegel", "/lokale-energie", "/umwelt", "/adsb", "/zuhause", "/mesh", "/pi", "/funk",
          "/karte", "/mesh2", "/news", "/system", "/aprs", "/rundfunk"]
APIS = ["/api/sdr/status", "/api/t4/status", "/api/flugfunk", "/api/lage_grund", "/api/acars", "/api/zusatzinfo", "/api/zusatzinfo/status"]
HINWEIS_APIS = ["/api/funk433", "/api/sources"]

EA_B64 = """eNrVfcty20iy6F5fUYO+DhNtiCIpyZY1rVbIttz28WvG0rTPtFpHAZJFEkMQZAOgKKvpiLM4f3C3N+JuOu7dzmruplfjPzlfcjOz
HqgCCiTl6Yk4xzMtAoV6ZmVl5auyvvrdzjxLd7pRssOTazb7mI+mye7WV2z7623Wm/ajZHjI5vlg+wBTtjzPO3327O32yfnLs0PG
o4SzmGfdMOWsz+d51htx9gOPYs6iBFJS9jyeDwfzZLz9KoRvMZsnfdaPOMMKVFo4H7CdsJ91WSPMo6zjN7e23s5TFk/HYRywMTXz
lue3YXeQhkOuks54GvEkmU8mPE0C9vf/y/bZ+fmzs++aW0/49TS9nQ9zNkgj7FXGnlGnobGMhb0wza4m2TBr/iWbJtAG/M1y9mEU
ZTPo9PU0Ye3ObtA6aDW3PkQcBjKaxvNkyGlQGY+78PQK206GbMHTPrzezrMQegKZBp9/HaX572GsWQRNA2ye8xjKbfEkH4RxDJmz
PMxzNuRpmFNRWUmTPYPm309HOb/J2SJK+yyJUmi2n2HHh3zIsWUNJpiOrUE6nbCrq8E8n6f86opFk9k0zVmYJFNoJIKBbW3JNBys
ep5m6inl6in7KY5yvqte82jCRfV96Ca+qcrV+9ZWnn483GLwj/LdThOYmcFU5fsB3l/C+xa/6fFZzk7pB/p0yNhXbAaTOQkPWTIF
TLsG+GA9qgg7Ym/hcWsLZ+3qxQ/wDlMCMwL/tp6/f3n29MXVGSQ+brGv2UNIOn17dn76ntIOIGn3IeR79uTq7cmbU0jyBhIRm/2u
t3Xy9OT92dWzk/PTl/itjA8e4N/J+Tv49DP1yQvj2Sj0Dpl34gX4Niheuml4PcW3J/jWG4VpHHF8f4rvfR7nlPeZF4iqeG9E2U/x
82B6k6fTHN+f4/twGg/w5Tt8GU1zHuPbC3yLkn5ENb1UNf1lDi1R2X/BDOK1eB9HMTX0Cl/iaEKFX+PLJBpTD9+omhKA/qTLU0x8
izmmGUAE397h2yycUeE/4MtPc0DBHr7+EV9h1jk1815VlkU8TSn/GWbIw2RIGc7xbZ5Eg2k6wfc/4ft11Mun1NL3qvwCFuGYf8S0
D5jlJg3p5V/pZdt8+xgmY05D+TO+3s7jOb78AFV92gIahkQE8BEpUzQEwhSO4sXnv6U5T5vQsam3401HHksgF1CrH6LBAOjIYBrj
Mk+ANLGz3ij+/GsG610WS5pbP5y8eF0gxi1PcXCtAIE4H45y9TKPY/kITeCDyA8YDW9tSIZ+ZfIxX2AdHRzBgkfyMR+lNLRdfC4e
+ynl2JX1DaZzhN4egZKrx0F0jfn36XGgH+c8Gehn+ajm7AbeHsKHDPAz08/XPIHnRwHNale/8EiM9AAXQ6SfejJRIlVEY30ciMdU
PfN5Ih9zqrCNQLrlI/ksV0ks224TrKy324VYJW0BsSkv3vIFj2no8CYqykcRTJwovBsIgKl3AaqBet2nYd6o14cKNti2StSjl+8H
cnTq/bHoRJIjknZaZicwZbdFXRAvey3ZPr7st2Tr+PKwpaBPr480VLBlTDloqXbx7TG+jWBnTXmfgKjeeZrLd9WPKWxSiczUotU5
z3iRgMvmw7vXr07fFig+4AtcVPG0N8at7MM0HsNYsYM92MO4aNODPXzIRZ68yCRq6KbTMYFH5IINGdo0a0Li3wszol1DDtt1PLWz
yJno5fVNQTPj+jbk6rvurWtiTDkWlAhZsN4kozTBc2TREEhYNA4T3Ljtwr04rRTuxTyspmbjj8z1RdYDO8qYtpCT79+9EsRsq88H
7CoB2tlA3sAXm24O05TlKSWxaco8z9fpeTPlszjs8Yb3I8GHeb6RlMokV/6gkv335dwpb2bzbiP1Ln68+PGy4f/86VJkCVjurFNQ
bkXPjapvmPWh2sKP2YOi6iYMN5o1RLaUA8+TsFyBZxzDHJnwkRkMuDXjKbBaUF4WuRVUvwFkBAm8LAd81euIA0dIc/4ctwRiCo0d
BFiY+0C4GS1ThvvAfbb9LevAYoUPSLyZWm70YRfWVxP5Naw/GgDTAwyeaFS0afSXGB98XxCKH7GLS1EMHlviw4h4bPYNsN/lztN3
yClTL6JLnQztLnCva3hIBWg/7ntGMdHIA2C1rKTeNMmjZM7teo6OaBNFvFMvsI9ZBan/zXA2AxrT6Phf1g5CCvdn2Hjt2rspD8db
zrYw88XismjRaE0BH/PXg/4rdgasSz9M+4fsFPcv4KgBG0KkqqxB4svZLIXdEplKP0D2PIMvkgzvqLlvqibD5GPjmmBP9BnJrc9g
K2CUSJ0xJuIWEE1PNq0IEKqsBLtoaQoH8AlmBBqxPxg1NegXKmn7wC1DTisjj406HJVQ/x44amnVtVeuP+M1XYNar8uzIpqj73Jy
7sM80apj+EDrjZZZu4XbPH2F1SmSOoFYqsgWGSt1v6XnJo4bLfYNNIx/HtdPS4bSgtf8yxTIDNLd68oUFhOmBKPSUKIkb2RFNikY
fR/Gc36aptPUWcjASsFdiLHQKLYq+FKHGjSl3x4BXwLY2IfnewAunGP1/k0VY9REF1NSnTo7jzFlisgugOO5Qo66kYOoDXvvnCNT
DYsmwWxHDyWIJ5Lsw8YIeYHydxvHh/cy/8euB301C8o9Ri7lSWUZS4KZIg2Hbehi0kSq4B9eqv2jmc1A1rX3Ecx9cSj6dKm33DCf
Xk1h0V9158Aa52GXN3A8ssuakqd5pROS2AtanOayaa/pFbuQSZRR5KzSI0gEQqYyErX3aV3SnC2aUUbCacOvFF0050AMU3uM0Ce1
WQr1RUONBNYUiu7phJQGDMXH+2xHJLIxPaLaQT6SLuXVfce0Fd0Q82dUusTnJdbiw6beuAi3by8hB/Z/iWL0UkjPSxSalyAnL4V4
vAR+f4nC8BJl4KWQc4+X0MEliLVLkGaXUoBdoty6BHF1SVLqEoXTJcmjSxRDl0L6XJLQuRRyJjT8cUlyJFQ894+X1CtEuaBYy+JR
T5eBb2MYuxNHJs1hOp3PGm3fNxfg2Lm+xzXoj6DSkKI+GZhfxfqizdVTjwh+1eURLsfJPAMmIWDDFIscgYA1iZLrI6Q48BjeiEfn
AlVF1y1GTb3S6QgqUL0ULUqGz6SWCWRCMgnZxVdJJBvnH2eCSAYGwTS5HsHxiE4OQPBHwg4sKkIPeUhdoWqlwv6ZUwW0OqO+rybJ
OBMAMcyMw8d0WpoJkFP8UA8OLAkAdpT8lj6sAKR4T0pcrJPGuqZTU94DCb0CcuuItS+JhVSXkELXYIthq+3zIezG2f2d+2MYVnaf
ff4VlmY2SyNSoCZRb5TDlpsBgzWdAVudkqIYcqBEhVVRC935oGB8B8Rj4o5W5pgXuO0tFD01SKzFQ8ZAJvvREAl+hVPChhDqmglA
3rE55HnjJmDbwNcQSwAduCkqoQ7dYIegtF9lZL5CwNnyQiAhBm2NPv+CkKiyP2WWobwgTNaDONybSx+HcKP4Y9qc4dXqHjBOi9iv
VFxRya5s2lXD5pi/av2Ua9xsRWxao14pmwzq7gOqSCxfNgpnNZWuEyYL8Q3krkAIXELD6JMUFtfISfOBkotIYBP1KIlN4EwZFC5R
DOo5rMBRk1BEtTIYakjoqkm7+xysqulu01BXU2UmvmLPP/8ax0gqWUPSu4ARucOdNOz/57//H9+me2hjioEJ4dCZ3khasJA+sH4I
Xcwds2z1wZPNCKsCPpLBANoiZT82rR7Ur9ZM6TqQqZtwoEaZshDQG71MyDSgP+oPk3IlA85zYbwQTQ3o72gW0g8H3moWAh8Wi9dx
8aqrKVHMCq4Vgn0Z6+oxbvMN++5YVlfD5tjlqsHCKjOD3NRngBXcZM/TebIIPyJqzGHFdg6IEQecQiMtkx9larrQj1SNThe5UBom
ZfImDLwoAw/AiUYJ/IHWgU+WDcO7yLCENpfUGDwhf+8ZFTV+7P/c+bSE0S2h7SXJ60vUxS9RkF1m0c2SFGlL6tUSVdtLlNTpKV2a
VaHhZImGkiXaQpZo9liSaWOJRo0lGTCWwlyxRJPEEi0OSzTILHOQKEa+1S8aVeOf26/1XfKPK536uhHzQb5Mqd0eWiBS+kn5Ml7C
I5RZKaOUWHGnaI0zli7EpPliivzGRZz2LkXlirN3V1mVdGmFkjneYPPbRR0Zj0idqYWjji+11pa8Ym7RorrSMv8GpF8oh0tt9+G6
DqmUe61O/16GioQGEmPsiqg2DFg30H0ruh2wopvF866GcOhiKlW/Qym5WMqSgsu+CC+BLWtcdC+JxAnKAeBtiG7gaxd3aNFNsUVf
XFpg6MpcxA8grpA5lixzaHcgjFFPKW0WRJFFWlnpq0bftdW3Zn/dNPhiUWHOaQe7vANlNpTidVNr50QpmzRxqhx131bTUZKlZzFL
viYuKAN5IUzzbBHlI4ChJwHd8N47Pqfqs/fUs+VqG7OwCW1eyNHyRfJ21cKgJChUHJiSAohEE3aSDIBZIMnoNS7PgL1HXVY35lE3
B6ELOAvyMmEN8hIZT5NsPgGSk/vayGBJUF9qOlgnWa0WrKoslq2zL+lFF7DOdNOwPtqHLtOFm/fdnPUtc753N0tY/AkuW2uoxlau
h2NZo0z+xRjwodY5LqKkfxXOsyv5rTxNX7EpiWwhTKRgRDXmCGH6PcrY6JtksaBUNhtHM23cJUyMiN+7npKREN14iEKEMf1eh2kU
AtbRc6o2nE8GJqlVT+pIOZaWC29whrB1Fz1UBdWM9wOlu3UtIQkE8tEwh3vIJJO8g3yxBlIALHaSsFfEEt8qBYPoPbWCXSflb22/
C6ZoNR8OKRJElj42EwZNaEENcBywK0zolIaIaRZ1AUiMTbwwGMI3p+cn73eeSWe8zqPWTrvz6jxgH16+fSZfA/wVqfTwXfvg1Xm9
rh0bAH7IP0ZmYPcTcHFf7yArAm/tAN4FZwI839cq5VgkjfMl/iUI27yDrajE0cgd0lCQBlZCx9aYkk6mj392HwpDBaWM8c9By7mh
NDAnFO3jUsdnWuh9INDw4ge16lY5auKE5HCH6vl4nP93HJbFzMvp1ZP7AAYo0fl4iSi8hDdf5jAmHP6SgHm8FDO8HOfIsm6kIP/v
BJpuo/ngGMZ8RIvhOsqibhRH+ccl+nHmy5+S0TLnkxl6bc6BDy+eAW4LgNNsCqNa5uHcEgykeCREowFfLLXjzFJ4xiyV/8uSPD+W
vXg67y+FW8gyT8Mki8h6wm9mIF37P3aX/8PfnPO3tqPCs6BeVd7afkza8rIFQ87kit1J9aCv2D3cmcdV3s/dJdn1xurp99dVszFG
SKJKc9sw7Hk2TaApkSu/yo/S/opWVFKfnKdzbtLm7TOs+5A9hn8gfaPvqti0PgAIhflDcH+4bwtfIhMSdkcKdAQE+LFL3a70q0zT
cOXmctWqhb33yd9MuHMTyD3aFqBigcr5sjtGDO5J5E2y3jIb9+qR3NX45NCpn3XZ0LSkANOKcK3V4pXm5nkI81+uZR9nBNAqISX/
48cH1drGCIUEZg+dG5qtutYa3r0+NgT4hT0fT0gxj4WPdIKQHu412wOZExJrOya7RV2sH+O9jFFNiVlPBYcdxAxm4eLfmpc/t4K9
1ifKAdtACBMGSJKPwmQ5maZcPePUkUU1XRJQ/QremTKhNh55FQrqrM2TNqq2NFC1931D0Zp/nKEDv5jHDWRKxwq408hojTwgFC+0
pbDxqeclTNqxjcBuJF6HyGoIZe0hEDm3lGzisyj9LbrnSLQSXwEfxlWE2GRVrNYBVtGHmIfpQHGLqyG2VIkiYbKxeX0VAHmUjEDI
N3Q2HQu68rslxI+9qpwq4bgZIZEFCrivpC+wioVOY/USrpkyS/FR/ghbDFeC5WqauAk9NPq636LDGYtwlOLBmSiJI7RXTNh0BEh6
KoEO62aBak0e5+w///1/6rMum3VeQb1K3FaRW0FQ7zBZLoB+xQ6wFp73mo7KC2q9YsJKhH7VtFnEvm5JOon4ZhS1SjsN0/6Wi8wc
bq1DfdUtE+GPKpTGDeHVSF3BB+0fhqzPZjwYspT2V+1MvSJHr7Jjbcjomd2W7thOK47l32246xEfyJ6ffmjttgCrz56etzr78PDk
1VsQx+vk0DJrVc9MKVnO4KlGUz7i6vgUKbjT3NKWGvRVfHKo6lUlJTHNcBW1Vds124feQlbLPeZY5UGDpeXmvzS9+pemA79tadIG
FJKhsmP4KAUp2qgqGRF6wX7ZMJVvYAUSBiCyBZVrvbMlCEVqPAFTqUl5ES/lOY2ldC9eytMdvmPkuDOvK6fefQdIlMSPZt4l2niX
A/j/PMvgz+f/bcv9xu5d7OB3EihW4oVPvIfSWMA8+ZuzXrWYbRbTiO12LKlZBM68UJ3IrndQWPBH5PZPis94Opt9RKUjnjA91vtl
wBZ8GIeIyvCUCGahZe21zubM7olfWplGN3B3FRSbEtZ1uoOtpvL1W3x1yR3lplf53EiyfoXnLhowHYEo5QeODhk7g1Vl7Syi0c7i
/CoWulVWuvLkhhWMMoDocu+SBB0I0Sydwjwm5NB2H7AZZvy+EOrlW6t1/xhxQQkyX5P/P+HFOA7TrQ1mdesfmjPnXFW9uOuNkxXr
o1lrvQul1dmyoLMSvhuDoFxrYxVk/A1AsyHqWnxLJdehsetiurJxl5y+8QsZtPCEXSCOt8ljbIE4q2Ydsgv0QTrzxJwxKMDKNEzG
20840JiIx3iAljookG2Qe8Spj5NwNgvYi89/g6ETySlx7gq6biZIVglMMFZ4r7SWk3CC8Px51anBfM15QcvZaINDhhuc/LOq3OA4
4ppjglZ16w4vfiJfUkIPCTzDhKp8gABsFbSQsKMT5+bAdYLsOdmfjIY9m8v94rmUubA/D5inhrPlrnZ9lRUvdFSfl61ZrHWw09rD
BfOm1dl509qr45Anx8JdZUc/la0z2qdilS7sp2QkCqrNo+WbWl7LX71t7SvwzdIsTMqaBRTgtqUbO5r9/BW0t+LxLhvZ3ivUk/tu
MS2pt+bV2CrwkfQ3IDnOM6HA2T4mi48DjPW6mJLVpgCTAw5hN2skXzY0tyC8YmxKJm5JmRiPVkuZeF+Zjmnox7XaUnftCDQBs4r6
s+PsJGUud2ev6M6ezTB33HK6AZHtpLNGqF/nVAgIr9dcFWngq+a29+6CCyXF5uP9YnLbrTti7k8OI8U/q3U3cgEY1Kw93lfzhjWV
lSvlcxgYdIbjblrn83OfUEIfTdzGo4l79LgXFGca5UnG38uwNDh/2qsn4UPos6Xsd3tgiE1EoaBH3hxQOMwxOISJu1ShNl2t9stI
pNtCyWshjrJcD9bWO9Va/rYsvKb80BPiNTU8QXydzZNxjrOC69A8iwQAOZefcah//+vTprS6PZ+mE7WRECPeB0acbLNM0Dyf7d1v
UnSQWQwCctSNYbcmnqIhTqcIFReWPS9WfzEFJsf4RXtT3RbTsR0gre2jZtMRELOPS63QzEgCZ9qr4Vkbrgmc0F2hAjDIICpSIrlZ
NL/211nw7mZevjh8eFk9WFC3mCroRQ6DaDk295S9GkuxKo1jczpv44fNT16R7WgYGucoAUs+/y+ZmI2Iy24Mcp8OShUfBvHnXzBY
VuP5a9+JioFr8echnmaNV+Nf4TEA0xXGeZTP+1xNqXMO7flbbDxrB4ZTKBKGsrvWGmNX27S+tsk6LibhHqky8GCyjVU0/GSTYWPA
mLg85uPDQYwKPP0dcHoAf7/+LwKP3QIaHQMW+y5IxBoSKghGCN2PK2gphFPxUQUNofhshWcorIXw0Ao0oMMoVDBZ8/V5qEGVx+tL
K3R//hqqoPKx7UPL/v7/mDzdRnWgB20lgNOHaZoLtwnY2qDeW0gSno++Wi7SQbYfZhR0jcWcp82tFy/ffjh9eYaBwIRuulG4Q32d
jZTtwEO/DDR6pfNk6PlBkbUbpahNlurIsAebKIgPpI30vp+CbBaOKenzL7lVDkR+yG+4bmQPUGHE+0BSsb4lZLmeicZfTxfb3+uc
29/zdBCOUhQXjQrRSY8DzQ4FDy98i6ge+Uh2WYnxkFNU/Qc6A5KEWVauLIvn2WgZ9T4u0cs1hO0xzHnfN4tdIzhSmIZoaA+um4Zj
cQIEAQLrjgo9SfkEtqd0jP6nQz7B0Hd2uVxoobMc9ulMOAt633HY0dBj3cyYJQA++nzWGyWcWx8H06H49hZwPbY+9dPo9jbm8nPE
Mx6nfFiCZDZCdYxqHxoI56Xm0zCSY3pfKZ1MYdgyGFAvTJCmQA3JkNNcJFP4JIqKg14L6EOSoyWVs8//gaNH6PB0AXt5CTqLaTpW
J20AV4aAKBlV2gMCJ8f0JJyHaRc93JOdV5BswVk7n4+iZMGjrDhDNJ3n9plafYIb4wcBE6XWyWF9GAtLXCpOgBO1ompkuBZoq6pv
g0RFHCgaTzkMBtTMq0EwLP9rSTCgJuIa1FkpsXlydKDtFRvxh6hP7s+ff+2NCPgZqtuzPBV8BWuIOIy3c0aBGAsWzxo2DblHahxP
8UhXPXQMLhHwIhfwEHU5Lsw6LoHhEGmixGVZVilnPypbH40M9JkckYAZRiJbKe5vNhZh5/XsVvSWQs2Udxij0qsBoqHRTHw1gPVp
HeV3nDqeAXWyo3H05OzOwjTjVxgLwYztBFOlAmU2VOBOYveFQ7SPsyribiZN9icVijNTOwRtDOwd2llUIM/J578NEUs0Fgjm3Ige
ZXnnTUf1bCL5ewOzbqp8v1IhSKcDWiHfpdMs0wEjEpA3cynAfCf3OFTXvsKYVkauqXBlldE7sHtFIA91UFAE52Dtx53WD/eFLQm3
TivAx31zLLKKVUJDORSF2AmlpuC2bJerSgRFh2uiVJBbaT9Cixg+jXPla6oGRg4PASM7PX5TjpvSnxX1joH8BRQUoQykX4Eaqyir
FIPis3kcgXSXR8rSL7mlyYz4OKGtpLSfEsILoUuhFHHI8qg4tCnZdSmfHlVFWZUjELycJUgIM76k3vjRoOTmtGFMqYYEbKABaC7l
QEFNwacs9gQ4mED03/dXyT09+9SIbNY7VDNbqMY91RP4qGe19HWcq4/jvPQNPggfYyIsFbTwjezCB+ZQDFKYWczKhMb6UE2s+zuS
q8MCb4zvpEw8ZA2TpNLUOeVHSTT9UgVXaEvAByMd9UuHFLgP9c9YG2KUrMDOdzWi2Ks4SUU6zRak0q/V3g2OBTUGh2jyujS+qaCC
3ek0boh1APBoKJzXSO9bAyh2iEONzdZ3AT1AYyOR6D0kxkaiwmBIV4/mUSJld7P3ces8FGED+qAXXkIb+pkraq79t/7+VxRkxiTI
iCqLaE8j3hAHQkMzxlNottStbUlr0Sz+QdqqB/E0RFNzIJ+6dwtuI5tArAkpAhQ+dS1rIs4iLbvi9EU0wEOAqH4P2Tbr+sL/vfwd
2P4GPgbkKb9NyRUjFeUl2bTcJi7mitmoaBI1/OUitARWl2mXy4j1uLpQp1xosLZvHWldVh+xWFcixIRj9O1GGAMJTfi8YD0EZ+GI
Bq7CgFMQcIzorXhQ2MIPhUyq+c9yPEhoodrXOLdIflyNM9aPenkDeyfszmMyO8e54L4UnXaetE4oLxTdIC/CVO6d4gfefncEL0V/
hHxhd0emXxBx4sQ7krZYNyrSqcnGhZXq+ZdCLWylaXeECoJCM1ulbgAYih2z2PlDu9MXeuTYvWQs+ahz7Bmj6YwTyQzc0DZPI0Bh
pjwC5SVBQQVzq9sixpCdJmUlqsBUotwUkSxLRXwtu1F8n98CjJagc0P9vKnpWaV3N/6WY4LpSYPdbvewihVUxmPLQgEExX25hVWr
kbBsYBeLORBDh1xQJ4pVgNflj5ZtV7QuJlwW2hLHnGDZD2CZCp3dmH8M0HVHyMjwZpogaLldA3W/hlpUa5DHD3R38c06tX9t7SQU
YtPzXBYqy4nJKhU6S+GAoDUcUPd6TX1yn6Ou0/D8FXXhUvjL51+TIYhPIF3NQSJAPnWFOdso7orKIyHpVA9cyI+XwmNVYLuejYKz
DMRO5zszjEUInNzTi1Gjgq7ANyFqf8aC1S3exEG7FtuEYOVRVdleStbA9QJ3dw1LyumqZgxcXbJAo0FbX9M4r1Yk0goQOqL2fMVe
TZNBHIF4Q2L3PLmexnGWf/4l6UdDkl31RlfGgJoxrwBkTZ4vBo4b+YqMl2JFX2hwXNZ5O+pc3mXhZW3F0a1BPmskbgx0OwNUWzU4
5NIwgtIo/DXLtq7OKhyrPXZZH7+8n+WVrYQhaZ83Nh58vZSR0FUCZRX6Lt1RlexbCi6jCSmvSfcSz9rb4L2sXtNftGrNYAkcCsCa
VgsxVATTqtA0Qwqzu2blkRUMY1xyjgwklZUzgCxWYWe0qGZxNMhyjGyWo5LR9jtTPARkK3neRoniH0YGjHV1CGd4Efpd1TbsCcKj
QZ17UeJ9oORho3nakM0tWDC0xqZd2rBL31VYj+vDtUHxiJ283nQrdtWAI8P9XIxC8InXyFp366v1PDqjVVJvb9yUgOGKpr5i9+mA
z312nbH7xomf+2gOytPPvwwrDUL9Xrvl4SxBpVi3eu1euwmYGkz5gF1DpKiqcG6KhO61XL8l0LpDin/FhukUazfEsEomEQ950shq
zgFUzpT+2Ecr249NPPd4jIbjrHR5QtOrOSYgRRWhATCMx8Jlkcbl3GWkDgF7GV4D9cUHgITrVENY2Vy6lRRDAv6W7bpHbaFbNXyo
E9x3xP5qVmu71ITRL+2R0o1WIBkapAuj04X6eqnKGCm/02qu8g6lchxVXViNDNiXqkQiVGtl2UKkXpZ9qyTJ0GMRS9HBf8svlQVS
oy+DIkqLJfiwkCMfZtjDdFSBnuIGtYlGC/4V3ULhaDYK8yul5iYloi4tya+vs+EuTkumt5bvsfOU+R5do9C4280SFyAO+/VKG7yy
hJgc6aFW0TxgwrD9gDXQ4C/Y1z++fYFMDT4W+ejzA/ym3Z41FMR5AzVa3B1FP/16raAsTwXoEIQoUV/AmgQxubfoHfGPzqqycipP
EI9uXPNgqGTq09qQy62y/bOy1doeHwKwuiKRu9CJWLNdXwuBXVciuEfFXJZr+SK8WtuwwajqPihGtUggRrU6uMqSthuhoCDF8OQy
N81Y1tpRtK7gUMjls6S2PywTmPre1PXIJDJ+Td+ljaCYi7INzcouPlYBJFjYmkLaHO6ecxdnXQfpsiVcseqVDq0gJXV1A02gOUSh
YyOStN7fCZc3mlmvxBofkIo5wNh+JGYfERkoVNCvppMZZAfiz27nE9aNshFPIwyxru86LGoLYMvndM8dHjrjE/ZMXNdZVkGLRutN
KD2lWRUZ61a22Jn//le9M1tgEnlkph2v7nvFgiIzaZIgL/GAKgLWLp36U/d8FDHbiROqpjs8LupXuz4vKAJYdX134bKwa5epWxCr
gSbyrIr1g4c4HhA3quAkl9Equ7yRDzmNe5laMqVjL+RocWRsP2oQCj21B5CtyMZwioTt4nyPElmIKFn+i5C32OJy6beYFeje7zcn
k+ZH+MdevDh88+bw7AxhdDpPpzO+84SncZS4/XfyW+i4ule04VklPOK89aWjFXHdddZf3X7axGCJ+ADM1mTWEDw9dDmAFimA4AA/
Ihlq3ps07/2Z3XtxeO/N4b0zb50vTPms1HyUlgDyX2uAOK47D+oqnA+ScDThV+QUEc770dSIjopRRpAbO5G5DtnpDCOnRxP2NpyI
m3jZH+d8zrefQX8j9g3H799ufzO6/ba5ALmxMfr8N/Sb4UnGHrIRRdnKtadoXoMscokbzixyoU3CnNbZv+H5lMdBu/3J34anh0G7
8wkW3TRrAjkeNbthxvE8H93SQIOS1rSVy5CvD3mVg7z2UN5si3ZLOj6b18Yp4Xf0t1KrL4xzLrEtmS5gqp0ol6n4zNMFdEtjxheZ
tI04vuwb09M500Fr5be9/WphvES5D8jcNQ4nYt7HrWpexIA2WrutnAhQd15gIDAzuglkbGeHPWxJIScgpKA0LB3gd7Kst3yRT/P7
xV1NE2jqoK5PoyI6R3026M6IDlXatdfWafR/suWqzBwgjskvlqbkG6Q1LiCizJPSAZw3fJTi8V5hFKJrTSgjhQwStvOAxTy/RTdi
QxYrfO6GHHbJxDCFK/9u9FNFEe5n7d8Em84naeHO5zy2TkGghjAq/Fh5Mp/Q3drSlmhCCDmYskehg3ler/kTEKGpVdGURZKLpRC8
g/hu3shIBviqxFYXFp2M8GL0zuhnBWjQfbIc38gRJUPktw3g49VDlw4GouTm/dZOA/hDrgNhqUNy6rXlW7TgbzDAqjKqyKdcOEQC
oZHh0ECJRdFVXZC4IbOsujnShfFq2+lHXH1Hh0+5DjQSI35G6Px6jZ4lfXlJVmKr1msUPKUOKQBtXO0qxYGjXvkqq7rYbmtv7H63
gbugLD4bhKgNUvsjyTz4OWDyevbCSiuzRNkAuUwsWN0tMLXmdCtSLZR7ZPWwN9ld0B0z5xO/rXDkNTc9WApI9X8CoYPvNuEt4SAJ
UTfNfU9lKN3nuLLqLEp6vNhTfdhU9Y32tmOIIsVEIQPlze/01U95NKKM0NUmv+G9OVDEagSDs9PXp0/PWS7op+TE2PP3794woTBn
H16cvj9lg5T/dDW6PTpmJ2+fsfxbeHj3/tnpe/bkzyx3hEagW1KvXvwQiNH5dg6/OeDAUOGRqso5gBoIWmMyBo4YXuo9ITvmPHR5
H7iuHjW8Wuw9Qf0TYFd5nNyr/xvOhd73xLBQmHR685oevKyqp/doHunmRjGL9rxFfdfE0XwF/7wJgxGlYXUO0+mibuK+FCDohr/4
J6FAKYPbIlJ2nLbmpuJEXfZRtnJL52ilb67Nt9Ir2q5xtYe0lVd6Q5Pf86p8wrkZFfarclkuzKvbxUZr+0QOz66yn1ymMVNBYyif
KsmGDsb45jZ3Sd2Uka9GLVU2061VUckravFWghpt1QrNlTuylbuAodky5Nwf+3jAVXfHLyKkrK+yrABbp0SvmSxTq4qw0Yotcvnw
14FFZRXOIHqEurzjTkSgS4Yi2i/JDbVykW/RMU4yCNblODvXW3UnHjbCqx5EvMxmWyYOO5mbzPzvjkoWnUMXpBu85CdJ7pOF5lEl
10IZe11hTLmvLFIVflWonsoiyioCKrl4eAkYr3j+alY3SmB7sjm2Zi+eZryhRVsgOFd9Ev0qRrQI9j3oJ+x9oiFUdK8yiUqdqMeM
ezkV1MZKFhLeK/LqGqRX6FcXh+TCGId4dBUeCFmU3XIuXWjL7tfe6bNnbzVhmq/oGNRbqMvFJIqmygKaWty6CWTZPHf1phkTG6AR
nZxg96kU/h54/p2smbiewh5I4xWWfYzXy6EiMrGPrFKEMWz65OnJ+7OrZyfnpy8DW7jwoBj6iRk5TL15vTyCdfvaQq+FEQpeRJ9E
dBIVrGsjqcUei6IthcygI5yjqrMbh0OOJ/USVGcJ9edsZp3U01WtECzqxQSEII0fDUGOqipsK8YZYVPoM3VZ3h/Gk94U7/478ub5
YPsACU/GHJc9YWsxHn+G1gZu4kGfj+jHwkUHlcLhY776LdB5jWrt0KpE5i8gojfjadjPGtiQuyeS4y0Uml/YHzkiJz36bQeXZ/r0
UUHTM0XUVw1yrQbX2VSrbrzwVXjtos4YXr4tZNwvHbegwIaR7CYvWWCJ1pYd/BwT4RYKNu7FGsnBIT1kYntcVISpd2enaw7BG11e
H1xpBdMiiPAi5CP8eD2NQOpjhIwmKfY8T55c7nIMyjMntS6FjoTXEUwpF/eAD9LINClra0IJsx2ysQiqY9gSqszH1pfgpqy53WJf
f80eb+mDgyQPyxM50D96p8Ngz9+/PHv64upMuPdYjIvMpIINEbQom5WLkn3HUVoJVglKre4vqmk46sHW6KnE6VWrl5PntTu7Qeug
5VlD3agz1nU62konjz8V+7NpAsAZA14FTYVkCZSb50IfYKANU8yoxnQx4iOXtk6gDU3OkZM3UF4IIOOjYharqcferTqNfnmh3DoN
21jsdu3qMo5EUxUgjt4a514JvyCtbFUr4zf21zz5S6NDOZoeAte56zqrgZEZMQpyVvhvIwu8irrME7xm7UUH1YFdiRh5mOMMJeKM
R6pQhDiK3wZTFPtHDifiBXry8ycZDyAPyc2wgqHWDIpcctHSixiWmCznMpXnVRY8FyHMiualewoXkWrMzggGguq/IJheGnUAt43F
Gw5ckSXE66UDcWQG8XrpQhGZQ75fOnFF5tFioJFJnNN3+NRVj+WXnXzw3k0xwFKqhYRKHVX2SKs/r1/j/FY5Qb+J31WlqNI8lV0a
KxmlwqvspFPNRjoo10R+MtD4QqEN6iHEo/kRqZY8xGLWs1XBTCk3dWMMSdQArkDpQ0sLDjbhs94oxVgnO2jGCmOQbnlqGaCQ9m//
QE6gkeE11u+yhjglYsRGIfnbiIH4Jes54fM64+uKE9Ca4urDnYWZxEhXB0mNcC3mEVKdSZwvuTAKXVbNMSkNr1ZVr9T0EUhEv42q
3lDTG7p59uz07Cl7/fLNy3PWLgpITTzApbGR4YkGU1wHEufmK4WVXBi+dvTZVlh7ES3/6eKidRnI/QFe2peBtSFBUudSLhAjGsXi
YvfSpeLVZAVy7BXlNL2A5P0iuaAOkP7QXaFaspDjUVFSEgtIPCgSNRmA5MeV2j5t2acVFarY3CVhct9GaSNzxYNH5K8KGSJd4bao
wbuszWba6kWagw+gWnTOquGfZllq1UQlwXorhV1poGeQ0oXe15hASpXuzesMEKIGeQoj0DMpoYneiXoiKY0UuGtsC5RRuqBLrFWw
LdDTmC+HEcF3Ae4Cl8OlMC1dtC636g62ehUP19Jnt8dnOVPJsaFwhTWg7q+wOWxia7g4bK80Muim1hkXSr5yZRvCiooNI4QRjL3u
XJQJa9s+UKBHrX1AZbHsAkY5ZyuGj66VppzRN7iK0HLQNVDb3+hCm9g4bbrCW7AGQdWGXoodbcUTCceBDAmyNnxIsGnYEDv4RhFB
5Mjh/6O7aJ2YIgsIMQdWHQ3DVULOXznag4juwr5mD1sbtaT5BJPCFje9y1KGBzaSz77hY6TCxFj2BzcH8ac/oGJa7Phnp+csPzrW
jAQ+IknCX1wb+Et0lBKISIoskxn+AtLiD1G6o2Np5o+gVGl7rLobKBAGcihr5EldkZm7ULnB1FfiTtmgcsgJ1pcaycBZiS0aMLtL
Lk7dVYsWHMpV1AgFlUVWcpEo34Vlm7QKJncTPyvIVsU0M7EeuV6+PTt9f85evj1/xwSj/WVMKsIkDzHAZzgItO/+vDfyy+zr9yev
/3R6xhrHgfN//h1Q0V6Bgcne16KXFemhmFGdvAaxiuIlrDKC16xCKZ3NwiedaiOT/q+1BnmigXtZrtCkrnYuMtECJ1ZEt1ngRXJM
TeB9OjMk27ofsGPf5VT07i17+u7t89cvn56L8/PP3jFJ0ZCYYZVHIJTE8z70Ht/qqYg512WPozu4GZXd2UXlSlfF40HOM80IdLOZ
DgVN43k7T/kEAzAyI0QmwytshbtN51GL9fkw5Txj7Q7DC7UzVoR1ZvKKYYaXCtMROn0RrgE9T10IxozA+uyAqQD8bI/cZtqt9i4T
0ZxZ58Az7satOC/DOGTQryxD2d629dPxQLywUpnHzVySL6Y80Io7k8nxHREQdBBbg2c7ApC4yxs81hGNy52t4GqO2EEli4oiYJ6W
LDI5dLey3C2NjU69vMIDSOJsaucAnz/ISf37X2k6c0yrnIKkjNYNWphygAek8AFPAOKYAHa3W9KW+0M4ihciJLmasY49ZZvjXL6Y
Mrp2ku4E0eiHyhX8JHDQwC4DHdVFIiYemjhH91gKHy2Vk6rF2y8V6mEblM/EwGLWOlVEU8jRcWNXp1pDLX513AjmqKKCYkYVVbzq
qImSxx/VJO3WTtLnX9OEJumlMUmvcJIUDrHv0rCPaPQKZgRmq4RHr9QUmHNVXCsC+KQQSWOoG+K79RDfdUN8t1pDLcR361brrsbt
BY+skx6C6xVt2PD7InoqD5B1S1VVKqjSSJMS28RXUVxZ98Tg1UEstSBsGUkmQtCbuKjpxCw1qQPppA41J465sqoU1GziWze9bEbG
MC6TKq6mrRIDPRXFBp9/ieMc46FTxt46sNO8tQ+KeTuwpm1RUietrMY9/QGzCfiiCn3zM4VwrmhbFnXB1IDRUSB5y+eFZhsPROS3
uWT/oVpcvoai1LXdVhTZNQgfR5NQjvhhMeKHknZLRG4bm72o/qZOpJQjvykD5rWgBDdVnGsH7KZUtISvD1uYRULmT3YQt6kRHt2s
xRz5JPzY5Swm9mc6Jg5onFVj2G1QpMTmCk82TiY4s7RRwuwT5Sw1aq1pzKBXhXRoKC6MEsaYUlPocMdO3r9/CdwxM6Oqs/cf/gxL
EPC43Xl1zh7DP3UnrLh46o/EGVgd7NfQ776DIPRLBd00pu/YJcsl3USoX9kc+y6Wq19EoaFStpCkCg2dUENonUCXWha09r/r7APA
6LIfcQc6a7d3Wo8JYPs2wIZlgJ0IgA2N2DiQekBho+QHGx77ARuqGafQFYLUUfivOio1icZcrNnW42LN7sk1KyJnm7xUR67jTkut
43bLHgeUKY/kjegwfLFCCFF0e8HW9jRfC0lWdTIIB84P5CINstgT5KSpRMFWdFQi7Ay9YpnL6xAks9LAW0rYG2jAh6GnfUEE2ZDO
UIp7CB4BOcSrCKyrqRlemYetcQwp8Wqa0Cl+0QY2H86xy6Mw7uKlfNt4hV5x37XY7cP+Rvv9ASBuvSRWJqASUlB5zZqj6G5hv2Qr
DjBNwegkVky8rM1w4cCbqwK6v4oicVfPINcVebwnS5ROItflf9Qy8u+vyw8FHu61rBZGVn5vJGKqFcU6LT2UliaOr10ndmEuYVOi
876JyQaqW6h6WclB/uIfE69NG/s/wgPW1VPsza2DyjoHEgxwsEOaUjXoSksXeLdx3wToXZbZ9KwG5cpOOJm4IyUjgMsFZzYXwF4j
7irZ0hDu/LYgdqkbgnVVroSbqtGkhYENOCfMOjUcjfxm7o9Yo0gv7eXC+1D7KOaWs5mLi6Nvyuq6L6PAK+8z94b2Jds/1aiaOZDN
DPlirQ/bwX7LApTKfqT99sSuxxcODqIhPcfws9GPK8HUKpemKCt90/3cx3sAGtod8gHu5D5CO+QxXTYaZwz2R6BIajwdNaBOzYiu
iJl1j6oj5lY6L+ruQ50GsTrAG1jtrvqaaI1lOCSAUBH2SPHxqCUyQiv9bNi0vSdeYcj2OvutnXbHdEPwREQs0wPBg7kWYmVQ5zCs
DNjAnTwtfBA8qS/SJmqcq0+BMMn5Jcp+WxUAnyiTshD89gvBT5L1W/H5QATxsdK0ukolE2i15gqh0zlk6krVgP1JXUgTsBfqxg72
BxFvEMlsyCETRmmRa4kO299B0RXGs1GoyAQeOMlIqi2ucWR0SaOpAlulFjOUK7aGzNgXkJcxlAN4AdoUeCBUEgjVVz6azjOE1oDz
3KExMxop7pQdTOdpnS4tgb4Wl8QxcUUco9sEHUoeBGINzys+VVY5JldrELF+KZuUFGQ6BQm+LCTimuLWhWNHQNuNKkypwaq6uIMM
OrdHCFhtoHJZIs68qMEI/0v4utHFea7idcOyLjDDoJqu2ykftcxe5+EK5rSbAtNu4qu6a5UNousKLpXR+uG+hV/6XujCGiCSNHYR
K2+hSx4WU3pEO5iYbEovUABa0qnG7G13iuTShG/vocWv3FQ9/MTdoPuFjtwJ2of7nq4WeSsdu7SgOozaMC5dDtj5ieSNYOL78Pra
FCq2vyWxX0kSnRWzBUsvjSNuAX23APYj50Tu7Xba1anb13xTRdzolICp9BHkbGN9lkD0rE/W8jS/yNnUCxeTJSCNO69hfAPsiAJn
ncrmi/kZB21Y38ZrbGOf2oCtFITq1oFq4+zpeWsP0nZ33rTa2AiiuAMf23KsQil2qDckDEZNF5Oi8VpvWAKLEj6aYLIR+FldSCAA
M2lvpPJ0Ms4VAx5TFjxB26W6ufMFuuwKukH7g6nSh00MFfakHUATFgpOJnYcdYztWia5+spUQWixSHXDoFTnPoBfDFIAXRC6s8mu
3bOV466D32N1BlaNZ7dmQeHevetYTaV0KvPNkUiTxA96vKtMGqjDwJNLKsjcreJn6CCbioMHUnLnYUDqtX342QUhBn7aGAYPR3ZU
G3rPbxbR8+w4fOTR1iqp/YuohzSa1n6z3Wli29DmYatz2G4LcmGGAxR8M35GrtmqJLAyWnA1o5e0Hz1+uPdI6AG8nZudnzCm3g6l
PnwMq3UbuPIWKuxaGFXPoxaLr/94rduPHv1GFT9q7a/oLpUh+NVVR+7zdv4v6EWLBrWyF4rpPqMzNCBcPXsCf/7l7N3b18LzYzLD
U8CIsQMK3pqN5nkkeRK6j1J9ak7GfbqacpbyQXRz5PF+P9nGVbctKcYGEYyso9A5ugCpyEybeLI9fX+Kfh/nJ09en6qAQY2oj24m
p9+dvmd/eP/yzcn7P7NXp3+GFYPJgQolJF7oEOf56b/CY8mrCLhdlHjFtwWARD1j0FGg68ktg8ZfB0A+B7fyTl+RAfjtqXzMP87c
taMoLD7gvtAbq8r7eCR3PJFVi3hC+MX3tqqeKRvChbQK66CigsDIfteChfYl2XPijRSAyFdBlZ6oYeMmI57EyQNnneTopcqGA1Wl
sXlCF9dCwB401om65Y9Umz3kBTEqBFX/jh5toj/o0ybRSMCq8GEiPdMx+i6V3c50RKovtFAHd8KAu3X64fpO/ya2cHvzrR9TbzqZ
oO904R5sHjqq9mUjdyh0Tz9orWmoevpGHbixLru1PRXFStDHaLzKIRmp5xCDEGYMPL5MMbOZOAUFn8g9E3YJMnqMIhgE3lTPdTlo
DHMU9uNXBXykPtM4BSWCWl20LPu16Ig8tkh6dbnChAW6iAlXOuBIlBmPeXVaBgRlqyKzcII3T5A5vAjQ0EGZynV42gFFnEUw63Eo
kUpH3lxH18odLI4plvR9dn/64iBc6Xwpjf9ndY7uEB5V/KcEAwOTDYvUop8APQkHMDTUp3qY9Ytzd0eu4faLQ3vFh0pWZQY1AZlO
R/pMh1GLAKL5kaqC7qqrzPthOgCBF7nofoa4MQSsw1ggQC/7yrpkqb3J0SiTR/3EqXyhCd+qxvCobvRmjBRUcW4Y3WPQXKTAQjQo
YkZ/PplljerhIQwycQjCX0tHuoH5EAFj1MR9sZRYVbx6g5i81aDWZ69ftE+e6EA7hyJADaPwOXbBTz7wXd6PibEH0Yx07rTsOiW0
NrXzYs29LhZMp7xiOjXLUJpzS4Uctt2aaqsr0YyG5AyXJNjMZjoBfoiLgUfDZJryK44et9kRHpewLzJAfpOkPDYdY8wAvF3yCkPk
XF0RLK6uJmGUXF3JGypmKTp6F/64/tb/B4w/O7w="""
AK_B64 = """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"""

FF_BLOCK = r'''# ===== atis2 =====
# apply-atis2 (05.12.2026): ATIS EDDN sauber aufnehmen und als eigene Kachel auf /adsb zeigen.
# (1) Abstimmung 123,075 MHz (gemessener Traeger 123,0755; Anzeige bleibt "ATIS 123,080"; Kanalname/DB-Ordner/freq_hz unveraendert).
# (2) Gemeinsames Fenster 121,5 + ATIS (centerfreq 122,290 MHz, Fenstertest v4). Rueckfall: ATIS allein mit versetzter Mittenfrequenz (123,475), 121,5 hat Vorrang.
# (3) ATIS-Kanal mit fester Pegelschwelle squelch_threshold = -25 dBFS statt SNR-Schwelle: der Dauertraeger zaehlt sonst in den Rauschboden (SNR ~5 < 10).
#     rtl_airband: squelch_threshold (dBFS, ganzzahlig <= 0) und squelch_snr_threshold nie zusammen -> beim ATIS-Kanal nur die Pegelschwelle.
#     Begruendung -25: ATIS-Pegel ca. -7/-8 dBFS, Rauschen auf 121,5 ca. -42 dBFS -> Mitte, je ca. 17 dB Abstand nach beiden Seiten.
# (4) ATIS nur alle 30 min (ATIS_ABSTAND_S), ein Durchgang bis 120 s (ff1-Verlaengerung gedeckelt), danach 10-min-ff1-Pause der Notfrequenz-Gruppe aufgehoben.
#     Ohne Datei: erneuter Versuch nach 5 min. Der ATIS-Kanal ist nur in diesen Durchgaengen in der rtl_airband-Konfiguration (sonst waere er dauernd offen).
# (5) ATIS hat bei Whisper Vorrang auch vor dem 5-min-Abstand (ff4), Whisper-Timeout fuer ATIS 400 s, Aufnahmezeit statt Transkriptionszeit.
#     Whisper laeuft in einem Daemon-Thread (eigene Warteschlange, eine Instanz, Lock). Der Empfangsloop (inkl. 121,5) blockiert nicht.
#     Gleiches gilt fuer andere Kanaele (sonst koennte der Loop waehrend ATIS-Whisper eine zweite Instanz starten). nice/ionice bleiben (whisper_argv).
# (6) ATIS-Transkript erscheint nicht in der Funkspruch-Liste (kein Rohtext). Schalter in sdr_config.json (alle optional):
#     flugfunk_atis_neu (true), flugfunk_atis_fenster (true), flugfunk_atis_mitte_mhz (122.29), flugfunk_atis_squelch_dbfs (-25).
ATIS_ABSTIMM_HZ = 123075000
ATIS_VERSATZ_HZ = 400000
ATIS_MAX_S = 120
ATIS_RETRY_S = 300
ATIS2_DEFAULT = {"neu": True, "fenster": True, "mitte_hz": 122290000, "squelch": -25}
_ATIS2 = {"cfg": dict(ATIS2_DEFAULT), "modus": None, "clock": None, "busy": False, "proc": None, "worker": None, "last_pid": None, "lock": threading.Lock()}
try:
    import queue as _atis2_queue
    import atexit as _atis2_atexit
except Exception:  # pragma: no cover
    _atis2_queue = None
    _atis2_atexit = None
_ATIS2_JOBS = _atis2_queue.Queue() if _atis2_queue is not None else None
_ATIS2_STOP = threading.Event()
_ATIS2_FERTIG = threading.Event()
_ATIS2_FERTIG.set()


def _atis2_now():
    c = _ATIS2.get("clock")
    return c() if c else time.time()


def _atis2_cfg(base):
    c = dict(ATIS2_DEFAULT)
    try:
        with open(os.path.join(base, "sdr_config.json"), encoding="utf-8") as fh:
            u = json.load(fh)
        if isinstance(u, dict):
            for k, kn in (("neu", "flugfunk_atis_neu"), ("fenster", "flugfunk_atis_fenster")):
                v = u.get(kn, True)
                c[k] = not (v is False or str(v).strip().lower() in ("0", "false", "off", "aus", "nein", "no"))
            try:
                m = float(u.get("flugfunk_atis_mitte_mhz", ATIS2_DEFAULT["mitte_hz"] / 1e6))
                if m == m and 121.0 <= m <= 124.5:
                    c["mitte_hz"] = int(round(m * 1e6))
            except (TypeError, ValueError):
                pass
            try:
                q = float(u.get("flugfunk_atis_squelch_dbfs", ATIS2_DEFAULT["squelch"]))
                if q == q and -60 <= q <= -5:
                    c["squelch"] = int(round(q))
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    return c


def _atis2_name(hz):
    try:
        return dict(KANAELE).get(hz) or freq_text(hz)
    except Exception:
        return freq_text(hz)


def _atis2_faellig(self):
    jetzt = _atis2_now()
    return jetzt >= float(getattr(self, "_atis2_next", 0.0) or 0.0) and jetzt - float(getattr(self, "_atis_t", 0.0) or 0.0) >= ATIS_ABSTAND_S


def _atis2_gruppen(self, base, liste):
    """Gruppenliste fuer den naechsten Durchgang. ATIS-Gruppe nur, wenn faellig; sonst ohne ATIS-Einzelgruppe. Fehler -> Liste unveraendert."""
    _ATIS2["modus"] = None
    self._atis2_mark = None
    try:
        cfg = _atis2_cfg(base)
        _ATIS2["cfg"] = cfg
        if not cfg["neu"]:
            return liste
        rest = [g for g in liste if not (len(g) == 1 and g[0][0] == ATIS_HZ)]
        if not rest:
            return liste
        if not _atis2_faellig(self):
            return rest
        if cfg["fenster"]:
            modus = "fenster"
            gruppe = [(NOTFREQUENZ, _atis2_name(NOTFREQUENZ)), (ATIS_HZ, _atis2_name(ATIS_HZ))]
        else:
            vorher = getattr(self, "_gruppe", None) or []
            if not any(hz == NOTFREQUENZ for hz, _n in vorher):
                return rest   # 121,5 hat Vorrang: ATIS-Einzeldurchgang erst nach einem Notfrequenz-Durchgang
            modus = "allein"
            gruppe = [(ATIS_HZ, _atis2_name(ATIS_HZ))]
        _ATIS2["modus"] = modus
        self._atis2_mark = {"modus": modus, "atis_t": float(getattr(self, "_atis_t", 0.0) or 0.0)}
        self.journal("atis-start: Durchgang %s (%s, alle %d min)" % (modus, freq_text(ATIS_ABSTIMM_HZ), ATIS_ABSTAND_S // 60))
        return [gruppe]
    except Exception as exc:
        _ATIS2["modus"] = None
        self._atis2_mark = None
        try:
            self.journal("atis-fehler: Planung %s" % type(exc).__name__)
        except Exception:
            pass
        return liste


def _atis2_config_text(gruppe, serial, gain, audio_root, _alt=config_text):
    """Normale Konfiguration; nur in ATIS-Durchgaengen: Abstimmung, Mittenfrequenz, Pegelschwelle fuer den ATIS-Kanal."""
    text = _alt(gruppe, serial, gain, audio_root)
    modus = _ATIS2.get("modus")
    try:
        hzs = [hz for hz, _n in gruppe]
        if modus not in ("fenster", "allein") or ATIS_HZ not in hzs:
            return text
        cfg = _ATIS2.get("cfg") or ATIS2_DEFAULT
        mitte_hz = cfg["mitte_hz"] if modus == "fenster" else ATIS_ABSTIMM_HZ + ATIS_VERSATZ_HZ
        alt_k = ("    freq = %.3f;\n    modulation = \"am\";\n    squelch_threshold = -32;\n    squelch_snr_threshold = 10;\n" % (ATIS_HZ / 1e6))
        neu_k = ("    freq = %.3f;\n    modulation = \"am\";\n    squelch_threshold = %d;\n" % (ATIS_ABSTIMM_HZ / 1e6, int(cfg["squelch"])))
        if text.count(alt_k) != 1 or len(re.findall(r"centerfreq = [0-9.]+;", text)) != 1:
            print("flugfunk: atis2 Konfiguration nicht angepasst (Muster)", flush=True)
            _ATIS2["modus"] = None
            return text
        text = text.replace(alt_k, neu_k, 1)
        text = re.sub(r"centerfreq = [0-9.]+;", "centerfreq = %.3f;" % (mitte_hz / 1e6), text, count=1)
        return text
    except Exception as exc:
        print("flugfunk: atis2 Konfiguration Fehler %s" % type(exc).__name__, flush=True)
        return text


def _atis2_ff1_cfg(base, _alt=_ff1_cfg):
    c = _alt(base)
    try:
        if _ATIS2.get("modus"):
            c["max_s"] = min(int(c.get("max_s", ATIS_MAX_S)), ATIS_MAX_S)
    except Exception:
        pass
    return c


def _atis2_ff1_warten_i(self, base, gruppe, warte, t0, _alt=Session._ff1_warten_i):
    try:
        return _alt(self, base, gruppe, warte, t0)
    finally:
        try:
            if _ATIS2.get("modus"):
                pause = getattr(self, "_ff1_pause", None)
                if isinstance(pause, dict):
                    pause.pop(NOTFREQUENZ, None)
                    pause.pop(ATIS_HZ, None)
        except Exception:
            pass


def _atis2_meta(base, **felder):
    try:
        con = connect(db_pfad(base))
        try:
            for k, v in felder.items():
                con.execute("INSERT INTO meta(key, wert) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET wert=excluded.wert", (k, str(v)))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _atis2_nachher(self, base, mark):
    ok = float(getattr(self, "_atis_t", 0.0) or 0.0) != float(mark.get("atis_t", 0.0))
    jetzt = _atis2_now()
    if ok:
        self._atis2_next = jetzt + ATIS_ABSTAND_S
        self._atis2_fehl = 0
    else:
        self._atis2_next = jetzt + ATIS_RETRY_S
        self._atis2_fehl = int(getattr(self, "_atis2_fehl", 0)) + 1
    _atis2_meta(base, atis_naechste=int(self._atis2_next), atis_fehl=self._atis2_fehl)
    self.journal("atis-ende: Durchgang %s %s, naechster in %d min" % (
        mark.get("modus"), "aufgenommen" if ok else "ohne Aufnahme", int((self._atis2_next - jetzt) // 60)))


def _atis2_einen_durchgang(self, base, dwell=None, spawn=None, _alt=Session.einen_durchgang):
    self._atis2_mark = None
    try:
        return _alt(self, base, dwell=dwell, spawn=spawn)
    finally:
        mark = getattr(self, "_atis2_mark", None)
        self._atis2_mark = None
        _ATIS2["modus"] = None
        if mark:
            try:
                _atis2_nachher(self, base, mark)
            except Exception as exc:
                print("flugfunk: atis2 nachher Fehler %s" % type(exc).__name__, flush=True)


def _atis2_status(base, now=None, _alt=status):
    d = _alt(base, now)
    try:
        if isinstance(d, dict) and d.get("sprueche") and os.path.isfile(db_pfad(base)):
            ids = [int(s["id"]) for s in d["sprueche"] if isinstance(s, dict) and s.get("id") is not None]
            if ids:
                con = connect(db_pfad(base))
                try:
                    marks = ",".join("?" * len(ids))
                    atis_ids = {r[0] for r in con.execute(
                        "SELECT id FROM spruch WHERE freq_hz=? AND id IN (%s)" % marks, [ATIS_HZ] + ids)}
                finally:
                    con.close()
                if atis_ids:
                    d["sprueche"] = [s for s in d["sprueche"] if int(s.get("id", -1)) not in atis_ids]
    except Exception as exc:
        print("flugfunk: atis2 Status Fehler %s" % type(exc).__name__, flush=True)
    return d



def _atis2_kill(proc, pgid=None):
    """Whisper-Prozessgruppe beenden, nie die eigene Gruppe / PID <= 1 (sdrKill)."""
    if proc is None:
        return
    try:
        if getattr(proc, "poll", lambda: 0)() is not None:
            return
        me = os.getpgrp()
        try:
            if pgid is None:
                pgid = os.getpgid(proc.pid)
        except (OSError, ProcessLookupError, AttributeError):
            pgid = None
        try:
            if pgid is not None and pgid > 1 and pgid not in (me, os.getpid()):
                os.killpg(pgid, 15)
            else:
                proc.terminate()
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=1)
            return
        except Exception:
            pass
        try:
            if pgid is not None and pgid > 1 and pgid not in (me, os.getpid()):
                os.killpg(pgid, 9)
            else:
                proc.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=1)
        except Exception:
            pass
    except Exception:
        pass


def _atis2_whisper_run(argv, timeout=120):
    """whisper-cli starten, Timeout/Stopp beenden die gesamte Prozessgruppe. Hoelstens eine Instanz (Lock)."""
    if not argv:
        return None
    lock = _ATIS2.get("lock")
    if lock is None:
        lock = threading.Lock()
        _ATIS2["lock"] = lock
    got = False
    proc = None
    pgid = None
    try:
        got = lock.acquire(timeout=max(1, float(timeout) + 2))
        if not got:
            print("flugfunk: atis2 whisper: Sperre belegt, ueberspringe", flush=True)
            return None
        if _ATIS2_STOP.is_set():
            return None
        proc = subprocess.Popen(
            list(argv), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        _ATIS2["proc"] = proc
        _ATIS2["last_pid"] = proc.pid
        try:
            pgid = os.getpgid(proc.pid)
        except (OSError, ProcessLookupError):
            pgid = None
        t0 = time.time()
        grenze = max(1.0, float(timeout))
        while True:
            rc = proc.poll()
            if rc is not None:
                return rc
            if _ATIS2_STOP.is_set() or (time.time() - t0) >= grenze:
                _atis2_kill(proc, pgid)
                return None
            _ATIS2_STOP.wait(0.2)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("flugfunk: atis2 whisper Lauf %s" % type(exc).__name__, flush=True)
        _atis2_kill(proc, pgid)
        return None
    finally:
        if _ATIS2.get("proc") is proc:
            _ATIS2["proc"] = None
        if got:
            try:
                lock.release()
            except (RuntimeError, ValueError):
                pass


def _atis2_beenden(timeout=2):
    """Dienst-Stopp / atexit: Whisper beenden, Worker nicht blockierend beitreten."""
    try:
        _ATIS2_STOP.set()
        _atis2_kill(_ATIS2.get("proc"))
        if _ATIS2_JOBS is not None:
            try:
                _ATIS2_JOBS.put_nowait(None)
            except Exception:
                pass
        th = _ATIS2.get("worker")
        if th is not None and th.is_alive():
            th.join(timeout=max(0.2, float(timeout)))
        _ATIS2["busy"] = False
        _ATIS2_FERTIG.set()
        _ATIS2["proc"] = None
        if _ATIS2_JOBS is not None:
            try:
                while True:
                    _ATIS2_JOBS.get_nowait()
            except Exception:
                pass
    except Exception as exc:
        print("flugfunk: atis2 beenden %s" % type(exc).__name__, flush=True)


def _atis2_reset():
    """Nach einem Test-Stopp: Worker wieder zulassen."""
    _ATIS2_STOP.clear()
    _ATIS2["busy"] = False
    _ATIS2["proc"] = None
    _ATIS2_FERTIG.set()
    if _ATIS2_JOBS is not None:
        try:
            while True:
                _ATIS2_JOBS.get_nowait()
        except Exception:
            pass
    _atis2_ensure_worker()


def _atis2_warte(timeout=40):
    t0 = time.time()
    while time.time() - t0 <= float(timeout):
        if not _ATIS2.get("busy") and (_ATIS2_JOBS is None or _ATIS2_JOBS.empty()) and _ATIS2_FERTIG.is_set():
            time.sleep(0.05)
            if not _ATIS2.get("busy") and (_ATIS2_JOBS is None or _ATIS2_JOBS.empty()) and _ATIS2_FERTIG.is_set():
                return True
        time.sleep(0.05)
    return False


def _atis2_worker():
    while not _ATIS2_STOP.is_set():
        try:
            if _ATIS2_JOBS is None:
                break
            try:
                job = _ATIS2_JOBS.get(timeout=0.5)
            except Exception:
                continue
            if job is None:
                continue
            try:
                _ATIS2_FERTIG.clear()
                sess, base, now, alt = job
                alt(sess, base, now)
            except Exception as exc:
                print("flugfunk: atis2 whisper Fehler %s" % type(exc).__name__, flush=True)
            finally:
                _ATIS2["busy"] = False
                _ATIS2_FERTIG.set()
        except Exception as exc:
            _ATIS2["busy"] = False
            _ATIS2_FERTIG.set()
            print("flugfunk: atis2 Worker %s" % type(exc).__name__, flush=True)


def _atis2_ensure_worker():
    if _ATIS2_STOP.is_set() or _ATIS2_JOBS is None:
        return
    th = _ATIS2.get("worker")
    if th is not None and th.is_alive():
        return
    try:
        th = threading.Thread(target=_atis2_worker, name="atis2-whisper", daemon=True)
        _ATIS2["worker"] = th
        th.start()
    except Exception as exc:
        print("flugfunk: atis2 Worker-Start %s" % type(exc).__name__, flush=True)
        _ATIS2["busy"] = False
        _ATIS2_FERTIG.set()


def _atis2_eine_transkription(self, base, now, _alt=Session._eine_transkription):
    """Empfangsloop: Auftrag in die Hintergrund-Warteschlange, kein Warten auf Whisper."""
    try:
        if _ATIS2_STOP.is_set() or _ATIS2_JOBS is None:
            return _alt(self, base, now)
        if _ATIS2.get("busy"):
            return
        _ATIS2["busy"] = True
        _ATIS2_FERTIG.clear()
        try:
            _ATIS2_JOBS.put((self, base, now, _alt), block=False)
        except Exception:
            _ATIS2["busy"] = False
            _ATIS2_FERTIG.set()
            return
        _atis2_ensure_worker()
    except Exception as exc:
        _ATIS2["busy"] = False
        _ATIS2_FERTIG.set()
        print("flugfunk: atis2 Transkription %s" % type(exc).__name__, flush=True)


try:
    config_text = _atis2_config_text
    _ff1_cfg = _atis2_ff1_cfg
    Session._ff1_warten_i = _atis2_ff1_warten_i
    Session.einen_durchgang = _atis2_einen_durchgang
    Session._eine_transkription = _atis2_eine_transkription
    status = _atis2_status
    if _atis2_atexit is not None:
        _atis2_atexit.register(_atis2_beenden)
    _atis2_ensure_worker()
    print("flugfunk: atis2 aktiv: ATIS %s alle %d min, Fenster %s, Pegelschwelle %d dBFS, Whisper im Hintergrund (eine Instanz)" % (
        freq_text(ATIS_ABSTIMM_HZ), ATIS_ABSTAND_S // 60, "an" if ATIS2_DEFAULT["fenster"] else "aus", ATIS2_DEFAULT["squelch"]), flush=True)
except Exception as _atis2_e:
    print("flugfunk: atis2 Fehler %s" % type(_atis2_e).__name__, flush=True)


def selftest_atis2():
    import shutil
    import tempfile
    assert ATIS_ABSTAND_S == 1800 and ATIS_ABSTIMM_HZ == 123075000 and ATIS2_WHISPER_TIMEOUT_S >= 300
    assert config_text is _atis2_config_text and status is _atis2_status and Session.einen_durchgang is _atis2_einen_durchgang
    assert Session._eine_transkription is _atis2_eine_transkription and _ATIS2_JOBS is not None
    d = tempfile.mkdtemp(prefix="atis2-")
    uhr = [1_800_000_000.0]
    _ATIS2["clock"] = lambda: uhr[0]
    altes_ff1 = _FF1["clock"]
    _FF1["clock"] = lambda: uhr[0]
    try:
        # --- Konfiguration
        assert _atis2_cfg(d) == ATIS2_DEFAULT and ATIS2_DEFAULT["fenster"] is True and ATIS2_DEFAULT["mitte_hz"] == 122290000
        def conf(doc):
            with open(os.path.join(d, "sdr_config.json"), "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
        conf({"flugfunk_atis_fenster": False, "flugfunk_atis_mitte_mhz": 122.5, "flugfunk_atis_squelch_dbfs": -30.4})
        c = _atis2_cfg(d)
        assert c == {"neu": True, "fenster": False, "mitte_hz": 122500000, "squelch": -30}, c
        conf({"flugfunk_atis_neu": "off", "flugfunk_atis_mitte_mhz": 99, "flugfunk_atis_squelch_dbfs": 5})
        c = _atis2_cfg(d)
        assert c["neu"] is False and c["mitte_hz"] == 122290000 and c["squelch"] == -25, c
        conf({})
        # --- Konfigurationstext
        not_g = [(NOTFREQUENZ, "Notfrequenz Guard 121,500")]
        win_g = [(NOTFREQUENZ, "Notfrequenz Guard 121,500"), (ATIS_HZ, "ATIS EDDN")]
        solo_g = [(ATIS_HZ, "ATIS EDDN")]
        orig_ct = _atis2_config_text.__defaults__[0]
        _ATIS2["cfg"] = dict(ATIS2_DEFAULT)
        _ATIS2["modus"] = None
        roh_win = config_text(win_g, "00000001", 38, d)
        assert "freq = 123.080;" in roh_win and "squelch_snr_threshold = 10;" in roh_win and "centerfreq = 122.290;" in roh_win   # nicht aktiv: unveraendert
        _ATIS2["modus"] = "fenster"
        t = config_text(win_g, "00000001", 38, d)
        assert "centerfreq = 122.290;" in t and "freq = 123.075;" in t and "freq = 123.080;" not in t and "freq = 121.500;" in t, t
        bloecke = t.split("    freq = ")
        b121 = [b for b in bloecke if b.startswith("121.500")][0]
        b123 = [b for b in bloecke if b.startswith("123.075")][0]
        assert "squelch_threshold = -32;" in b121 and "squelch_snr_threshold = 10;" in b121, b121
        assert "squelch_threshold = -25;" in b123 and "squelch_snr_threshold" not in b123, b123
        assert str(ATIS_HZ) in b123 and "continuous = false;" in b123 and "live" not in b123      # Ordner 123080000 bleibt, kein Live-Ausgang
        assert t.count("filename_template = \"live\";") == 1 and t.index("live") < t.index("123.075"), "121,5 bleibt der Live-Kanal"
        _ATIS2["cfg"] = dict(ATIS2_DEFAULT, mitte_hz=122500000, squelch=-20)
        t2 = config_text(win_g, "00000001", 38, d)
        assert "centerfreq = 122.500;" in t2 and "squelch_threshold = -20;" in t2.split("freq = 123.075;")[1]
        _ATIS2["cfg"] = dict(ATIS2_DEFAULT)
        _ATIS2["modus"] = "allein"
        t3 = config_text(solo_g, "00000001", 38, d)
        assert "centerfreq = 123.475;" in t3 and "freq = 123.075;" in t3 and "squelch_snr_threshold" not in t3, t3
        _ATIS2["modus"] = "fenster"
        assert config_text(not_g, "00000001", 38, d) == orig_ct(not_g, "00000001", 38, d)   # ohne ATIS-Kanal nie veraendert
        _ATIS2["modus"] = None
        assert config_text(not_g, "00000001", 38, d) == orig_ct(not_g, "00000001", 38, d)
        # --- Planung
        s = Session()
        s.journal = lambda *a, **k: True
        normal = gruppen()
        assert any(len(g) == 1 and g[0][0] == ATIS_HZ for g in normal)
        l1 = _atis2_gruppen(s, d, normal)
        assert l1 == [win_g] and _ATIS2["modus"] == "fenster" and s._atis2_mark["modus"] == "fenster", l1   # faellig (Start)
        s._atis2_next = uhr[0] + 100
        l2 = _atis2_gruppen(s, d, normal)
        assert _ATIS2["modus"] is None and s._atis2_mark is None and not any(g[0][0] == ATIS_HZ for g in l2) and len(l2) == len(normal) - 1, l2
        assert all(len(g) > 1 or g[0][0] != ATIS_HZ for g in l2)
        s._atis2_next = 0.0
        s._atis_t = uhr[0] - 60
        assert not any(g[0][0] == ATIS_HZ for g in _atis2_gruppen(s, d, normal)), "Abstand 30 min seit letzter Aufnahme"
        s._atis_t = uhr[0] - ATIS_ABSTAND_S
        assert _atis2_gruppen(s, d, normal) == [win_g]
        conf({"flugfunk_atis_fenster": False})
        s2 = Session()
        s2.journal = lambda *a, **k: True
        s2._gruppe = [(128825000, None)]
        assert not any(g[0][0] == ATIS_HZ for g in _atis2_gruppen(s2, d, normal)) and _ATIS2["modus"] is None   # 121,5 zuerst
        s2._gruppe = list(not_g)
        assert _atis2_gruppen(s2, d, normal) == [solo_g] and _ATIS2["modus"] == "allein"
        conf({"flugfunk_atis_neu": False})
        assert _atis2_gruppen(s2, d, normal) == normal and _ATIS2["modus"] is None
        conf({})
        orig_cfg = globals()["_atis2_cfg"]
        try:
            globals()["_atis2_cfg"] = lambda b: (_ for _ in ()).throw(RuntimeError("x"))
            assert _atis2_gruppen(s, d, normal) == normal and _ATIS2["modus"] is None
        finally:
            globals()["_atis2_cfg"] = orig_cfg
        # --- ff1-Deckel und Pausen
        conf({"flugfunk_max_s": 300})
        _ATIS2["modus"] = None
        assert _ff1_cfg(d)["max_s"] == 300
        _ATIS2["modus"] = "fenster"
        assert _ff1_cfg(d)["max_s"] == ATIS_MAX_S
        conf({"flugfunk_max_s": 60})
        assert _ff1_cfg(d)["max_s"] == 60
        conf({})
        s3 = Session()
        s3._ff1_pause = {NOTFREQUENZ: uhr[0] + 600, 128825000: uhr[0] + 600}
        def fake_alt(self, base, gruppe, warte, t0):
            self._ff1_pause[NOTFREQUENZ] = uhr[0] + 999
            return 0
        _ATIS2["modus"] = "fenster"
        assert _atis2_ff1_warten_i(s3, d, win_g, 20, uhr[0], _alt=fake_alt) == 0
        assert NOTFREQUENZ not in s3._ff1_pause and 128825000 in s3._ff1_pause
        _ATIS2["modus"] = None
        _atis2_ff1_warten_i(s3, d, not_g, 20, uhr[0], _alt=fake_alt)
        assert NOTFREQUENZ in s3._ff1_pause, "ohne ATIS-Durchgang bleibt die Pause"
        # --- ganzer Durchgang mit Fake-Empfaenger (Fenster, Aufnahme erfolgt / nicht)
        class FakeProc:
            pid = 2 ** 22 + 7
            def poll(self):
                return None
            def terminate(self):
                pass
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass
        confs = []
        def fake_spawn_ok(cfg, gruppe):
            confs.append(open(cfg, encoding="utf-8").read())
            sess._atis_t = uhr[0] + 1.0   # wie "Datei eingereiht"
            return FakeProc()
        def fake_spawn_leer(cfg, gruppe):
            confs.append(open(cfg, encoding="utf-8").read())
            return FakeProc()
        sess = Session()
        sess.journal = lambda *a, **k: True
        sess._stop_proc = lambda base=None: None
        sess.einsammeln = lambda *a, **k: None
        sess.einen_durchgang(d, dwell=0, spawn=fake_spawn_leer)
        assert "centerfreq = 122.290;" in confs[-1] and "squelch_threshold = -25;" in confs[-1] and "freq = 123.075;" in confs[-1], confs[-1]
        assert sess._atis2_next == uhr[0] + ATIS_RETRY_S and sess._atis2_fehl == 1 and _ATIS2["modus"] is None
        con = connect(db_pfad(d))
        meta = dict(con.execute("SELECT key, wert FROM meta").fetchall())
        con.close()
        assert meta["atis_naechste"] == str(int(uhr[0] + ATIS_RETRY_S)) and meta["atis_fehl"] == "1", meta
        sess.einen_durchgang(d, dwell=0, spawn=fake_spawn_leer)   # nicht faellig: normale Gruppe, keine ATIS-Aenderung
        assert "123.075" not in confs[-1] and "squelch_snr_threshold = 10;" in confs[-1]
        assert "freq = 123.080;" not in confs[-1], "ATIS-Einzelgruppe nicht mehr in der Rotation"
        uhr[0] += ATIS_RETRY_S + 1
        sess.einen_durchgang(d, dwell=0, spawn=fake_spawn_ok)
        assert "freq = 123.075;" in confs[-1]
        assert sess._atis2_next == uhr[0] + ATIS_ABSTAND_S and sess._atis2_fehl == 0
        for _i in range(8):
            sess.einen_durchgang(d, dwell=0, spawn=fake_spawn_leer)
            assert "123.075" not in confs[-1]
        # --- Fehler in der Planung bricht den Durchgang nicht
        sess4 = Session()
        sess4.journal = lambda *a, **k: True
        sess4._stop_proc = lambda base=None: None
        sess4.einsammeln = lambda *a, **k: None
        orig_g = globals()["_atis2_gruppen"]
        try:
            globals()["_atis2_gruppen"] = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
            assert sess4.einen_durchgang(d, dwell=0, spawn=fake_spawn_leer) == "ok"
        finally:
            globals()["_atis2_gruppen"] = orig_g
        # --- Whisper-Vorrang fuer ATIS unabhaengig vom 5-min-Abstand
        con = connect(db_pfad(d))
        con.execute("DELETE FROM warteschlange")
        for pfad_, hz_ in (("/x/q/1-128825000.wav", 128825000), ("/x/q/2-%d.wav" % ATIS_HZ, ATIS_HZ)):
            con.execute("INSERT INTO warteschlange(pfad, freq_hz, t, versuche) VALUES (?,?,?,0)", (pfad_, hz_, 1))
        con.commit()
        uhr_alt, _FF4["clock"] = _FF4.get("clock"), (lambda: uhr[0])
        last_alt, aus_alt = _FF4["last"], _FF4["aus"]
        _FF4["aus"] = False
        try:
            _FF4["last"] = uhr[0] - 10   # gerade erst transkribiert
            r = _ff4_waehlen(con, {"an": True, "abstand": 300})
            assert r is not None and r[2] == ATIS_HZ and _FF4["last"] == uhr[0] - 10, r
            con.execute("DELETE FROM warteschlange WHERE freq_hz=?", (ATIS_HZ,))
            con.commit()
            assert _ff4_waehlen(con, {"an": True, "abstand": 300}) is None   # Funkspruch bleibt gedrosselt
            con.execute("INSERT INTO warteschlange(pfad, freq_hz, t, versuche) VALUES (?,?,?,0)", ("/x/q/3-%d.wav" % ATIS_HZ, ATIS_HZ, 3))
            con.commit()
            con.execute("DELETE FROM warteschlange WHERE freq_hz<>?", (ATIS_HZ,))
            con.execute("INSERT INTO warteschlange(pfad, freq_hz, t, versuche) VALUES (?,?,?,0)", ("/x/q/4-128825000.wav", 128825000, 4))
            con.commit()
            _ff4_platz(d)
            rest = [r_[0] for r_ in con.execute("SELECT freq_hz FROM warteschlange").fetchall()]
            assert rest == [ATIS_HZ], rest
        finally:
            _FF4["clock"] = uhr_alt
            _FF4["last"], _FF4["aus"] = last_alt, aus_alt
            con.close()
        # --- Aufnahmezeit statt Transkriptionszeit, kein ATIS in der Funkspruch-Liste
        con = connect(db_pfad(d))
        con.execute("DELETE FROM warteschlange")
        con.execute("DELETE FROM spruch")
        con.execute("DELETE FROM atis")
        con.commit()
        con.close()
        e = int(uhr[0]) - 600
        pfad_a = os.path.join(d, "%d-%d.wav" % (e, ATIS_HZ))
        open(pfad_a, "wb").write(b"x")
        daten = {"transcription": [{"text": "x", "tokens": [{"text": w, "p": 0.9} for w in (
            "Nuremberg information kilo runway in use 28 wind two seven zero degrees one two knots visibility ten kilometers "
            "temperature eight dew point four qnh one zero one three").split()]}]}
        txt = transkribieren(d, pfad_a, ATIS_HZ, int(uhr[0]), argv_fn=lambda p, a: ["true"], lesen_fn=lambda: daten)
        assert txt and "kilo" in txt
        con = connect(db_pfad(d))
        t_atis = con.execute("SELECT t FROM atis ORDER BY id DESC LIMIT 1").fetchone()
        con.execute("INSERT INTO spruch(t, freq_hz, stelle, text, worte, audio) VALUES (?,?,?,?,?,?)",
                    (int(uhr[0]), 128825000, "Radar 128,825", "lufthansa four alpha bravo descend", "[]", None))
        con.commit()
        con.close()
        assert t_atis and t_atis[0] == e, (t_atis, e)
        import eddn_atis as _ea2
        st = _ea2.sammeln(d, uhr[0])
        assert st and st.get("kennung") == "K" and (st["rec"].get("t") or st.get("t")) == e and "roh" not in st, st
        d2 = status(d, uhr[0])
        ids = [s_.get("id") for s_ in d2.get("sprueche", [])]
        con = connect(db_pfad(d))
        a_id = con.execute("SELECT id FROM spruch WHERE freq_hz=?", (ATIS_HZ,)).fetchone()[0]
        con.close()
        assert a_id not in ids and len(ids) >= 1, (a_id, ids)
        assert "roh" not in json.dumps(d2.get("wetter", {})) and "Nuremberg" not in json.dumps(d2, ensure_ascii=False), "kein Rohtext im Status"
        assert "Rohtext" not in _JS and "Rohtext" not in KARTE

        # --- Whisper im Hintergrund: Loop laeuft weiter, 121,5-Durchgang, Ergebnis wird abgelegt
        con = connect(db_pfad(d))
        con.execute("DELETE FROM warteschlange")
        con.execute("DELETE FROM atis")
        con.execute("DELETE FROM spruch")
        con.commit()
        con.close()
        e_bg = int(uhr[0]) - 90
        pfad_bg = os.path.join(d, "%d-%d.wav" % (e_bg, ATIS_HZ))
        open(pfad_bg, "wb").write(b"R" * 2000)
        con = connect(db_pfad(d))
        con.execute("INSERT INTO warteschlange(pfad, freq_hz, t, versuche) VALUES (?,?,?,0)", (pfad_bg, ATIS_HZ, e_bg))
        con.commit()
        con.close()
        daten_bg = {"transcription": [{"text": "x", "tokens": [{"text": w, "p": 0.9} for w in (
            "Nuremberg information mike runway in use 28 wind two seven zero degrees one two knots visibility ten kilometers "
            "temperature eight dew point four qnh one zero one three").split()]}]}
        n_tr = [0]
        started = threading.Event()
        orig_tr = transkribieren

        def langsam_tr(base, pfad, freq, now, argv_fn=None, lesen_fn=None, namen=()):
            n_tr[0] += 1
            started.set()
            t_end = time.time() + 30
            while time.time() < t_end and not _ATIS2_STOP.is_set():
                time.sleep(0.1)
            if _ATIS2_STOP.is_set():
                return None
            return orig_tr(base, pfad, freq, now, argv_fn=lambda p, a: ["true"], lesen_fn=lambda: daten_bg, namen=namen)

        globals()["transkribieren"] = langsam_tr
        _atis2_reset()
        try:
            sess_bg = Session()
            sess_bg.journal = lambda *a, **k: True
            sess_bg._stop_proc = lambda base=None: None
            t0 = time.time()
            sess_bg._eine_transkription(d, int(uhr[0]))
            sess_bg._eine_transkription(d, int(uhr[0]))
            dt = time.time() - t0
            assert dt < 2.0, "Empfangsloop darf nicht auf Whisper warten (%.1f s)" % dt
            assert started.wait(5), "Hintergrund-Whisper ist nicht gestartet"
            assert n_tr[0] == 1 and _ATIS2.get("busy") is True, (n_tr[0], _ATIS2.get("busy"))
            confs_bg = []

            class FakeProcBg:
                pid = 2 ** 22 + 11
                def poll(self):
                    return None
                def terminate(self):
                    pass
                def wait(self, timeout=None):
                    return 0
                def kill(self):
                    pass

            def spawn_bg(cfg, gruppe):
                confs_bg.append((open(cfg, encoding="utf-8").read(), list(gruppe)))
                return FakeProcBg()

            # 121,5-Durchgaenge waehrend Whisper noch schlaeft
            t1 = time.time()
            for _i in range(3):
                rc_bg = sess_bg.einen_durchgang(d, dwell=0, spawn=spawn_bg)
                assert rc_bg in ("ok", "halte", "pause", "fehlt"), rc_bg
            assert time.time() - t1 < 5.0, "121,5-Durchgang hat auf Whisper gewartet"
            assert confs_bg and any(g[0][0] == NOTFREQUENZ or "freq = 121.500;" in txt for txt, g in confs_bg), confs_bg
            assert n_tr[0] == 1, "keine zweite Whisper-Instanz: %d" % n_tr[0]
            assert _atis2_warte(40) is True, "Hintergrund-Whisper nicht fertig"
            assert n_tr[0] == 1
            con = connect(db_pfad(d))
            row_bg = con.execute("SELECT kennung, t FROM atis ORDER BY id DESC LIMIT 1").fetchone()
            wartend = con.execute("SELECT COUNT(*) FROM warteschlange").fetchone()[0]
            con.close()
            assert row_bg and row_bg[0] == "M" and row_bg[1] == e_bg, row_bg
            assert wartend == 0, wartend
        finally:
            globals()["transkribieren"] = orig_tr

        # --- Timeout beendet die Prozessgruppe sauber
        t0 = time.time()
        rc_to = _atis2_whisper_run(["/bin/sleep", "30"], timeout=1)
        dt = time.time() - t0
        assert rc_to is None and dt < 3.5, (rc_to, dt)
        pid_to = _ATIS2.get("last_pid")
        if pid_to:
            try:
                os.kill(int(pid_to), 0)
                tot = False
            except OSError:
                tot = True
            assert tot, "sleep-Prozess lebt nach Timeout noch (%s)" % pid_to

        # --- Dienst-Stopp haengt nicht (Whisper wuerde 30 s schlafen)
        _atis2_reset()
        started = threading.Event()

        def _lang():
            started.set()
            _atis2_whisper_run(["/bin/sleep", "30"], timeout=400)

        th_stop = threading.Thread(target=_lang, daemon=True)
        th_stop.start()
        assert started.wait(2)
        time.sleep(0.2)
        pid_st = _ATIS2.get("last_pid")
        t0 = time.time()
        _atis2_beenden(timeout=2)
        dt = time.time() - t0
        th_stop.join(timeout=2)
        assert dt < 3.5 and not th_stop.is_alive(), "beenden hing (%.1f s, alive=%s)" % (dt, th_stop.is_alive())
        if pid_st:
            try:
                os.kill(int(pid_st), 0)
                tot = False
            except OSError:
                tot = True
            assert tot, "sleep-Prozess lebt nach beenden noch (%s)" % pid_st
        _atis2_reset()
    finally:
        try:
            _atis2_beenden(timeout=1)
        except Exception:
            pass
        _ATIS2["clock"] = None
        _ATIS2["modus"] = None
        _FF1["clock"] = altes_ff1
        shutil.rmtree(d, ignore_errors=True)
    return "atis2 ok"

# ===== /atis2 ====='''

DASH_BLOCK = r'''# ===== atisKachel: ATIS-Kachel EDDN auf /adsb direkt unter Datalink, nur lokal =====
try:
    import atis_kachel as _atk

    def _atis_api():
        from flask import jsonify
        base = globals().get("_SDR_BASE") or "/home/fmg/prepper-dashboard"
        return jsonify(_atk.status(base))

    def _atis_after(resp):
        try:
            from flask import request as _at_rq
            if _at_rq.path != "/adsb" or resp.status_code != 200 or getattr(resp, "direct_passthrough", False):
                return resp
            if resp.headers.get("Content-Encoding") or (resp.mimetype or "") != "text/html":
                return resp
            body = resp.get_data(as_text=True)
            neu = _atk.seite(body)
            if neu != body:
                resp.set_data(neu)
        except Exception as e:
            print("atisKachel after:", type(e).__name__, flush=True)
        return resp

    _atk_st = _atk.selftest()
    if "app" in globals() and not any(getattr(r, "rule", "") == "/api/atis" for r in app.url_map.iter_rules()):
        app.add_url_rule("/api/atis", endpoint="atis_status", view_func=_atis_api, methods=["GET"])
    if "app" in globals():
        funcs = app.after_request_funcs.setdefault(None, [])
        funcs[:] = [f for f in funcs if getattr(f, "__name__", "") != "_atis_after"]
        # Reihenfolge: after_request laeuft rueckwaerts. Der Haken sitzt direkt vor _acars_after (laeuft danach, braucht <!--/acars-->)
        # und hinter _zi_after (Zusatzinfo markiert die Kachel zuletzt).
        _at_pos = next((i for i, f in enumerate(funcs) if getattr(f, "__name__", "") == "_acars_after"), 0)
        funcs.insert(_at_pos, _atis_after)
        # Zusatzinfo muss zuletzt laufen (Index 0), damit auch die erste Seite nach dem Start die Kacheln markiert
        _at_zi = next((f for f in funcs if getattr(f, "__name__", "") == "_zi_after"), None)
        if _at_zi is not None and funcs[0] is not _at_zi:
            funcs.remove(_at_zi)
            funcs.insert(0, _at_zi)
    print("atisKachel aktiv: %s; /adsb ATIS-Kachel unter Datalink, nur lokal" % _atk_st, flush=True)
except Exception as _atk_e:
    print("atisKachel FEHLER:", _atk_e, flush=True)
# ===== /atisKachel =====
'''

FF_ROHTEXT_ALT = r'''        if(w.roh) html+=' <details style="display:inline"><summary style="cursor:pointer;color:#94a3b8">Rohtext</summary><div style="white-space:pre-wrap;font-size:12px;margin-top:2px;color:#cbd5e1">'+esc(w.roh)+'</div></details>';
'''

FF_PATCHES = [
    ("ATIS-Abstand 30 min, Whisper-Timeout",
     "ATIS_ABSTAND_S = 15 * 60\n",
     "ATIS_ABSTAND_S = 30 * 60   # atis2: ATIS alle 30 min (vorher 15 min)\n"
     "ATIS2_WHISPER_TIMEOUT_S = 400   # atis2: whisper-cli fuer die ATIS (bis 120 s Audio), sonst 120 s\n"),
    ("Rohtext in der Flugfunk-Zeile entfernt",
     FF_ROHTEXT_ALT,
     "        // atis2: ohne Roh-Transkript in der Anzeige\n"),
    ("Whisper-Timeout ATIS",
     "subprocess.run(argv, check=False, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
     "_atis2_whisper_run(argv, timeout=(ATIS2_WHISPER_TIMEOUT_S if int(freq or 0) == ATIS_HZ else 120))"),
    ("ATIS-Zeit = Aufnahmezeit",
     "_eddn_atis.ablegen(con, text, now)",
     "_eddn_atis.ablegen(con, text, _eddn_atis._aufnahme_t(now, pfad))   # atis2: Zeit der Aufnahme (Dateiname), nicht der Transkription"),
    ("Planung ATIS-Durchgang",
     "\n        liste = gruppen()\n        plan = reihenfolge(liste)\n",
     "\n        liste = gruppen()\n        try:\n            liste = _atis2_gruppen(self, base, liste)   # atis2: ATIS nur alle 30 min, im Fenster mit 121,5 (Fehler -> alte Liste)\n"
     "        except Exception:\n            pass\n        plan = reihenfolge(liste)\n"),
    ("ff4: ATIS unabhaengig vom Whisper-Abstand",
     "        jetzt = _ff4_now()\n        if jetzt - _FF4[\"last\"] >= cfg[\"abstand\"]:\n",
     "        if rows[0][2] == ATIS_HZ:\n            return rows[0]   # atis2: ATIS (alle 30 min) unabhaengig vom Abstand, setzt den Abstand nicht zurueck\n"
     "        jetzt = _ff4_now()\n        if jetzt - _FF4[\"last\"] >= cfg[\"abstand\"]:\n"),
    ("ff4: ATIS bleibt in der Warteschlange",
     "        for i, r in enumerate(rows):\n            if i == 0 and frei:\n                continue   # dieser Eintrag darf als naechster nach Whisper\n            fertig(con, r[0])\n",
     "        for i, r in enumerate(rows):\n            if r[2] == ATIS_HZ:\n                continue   # atis2: ATIS bleibt immer liegen\n"
     "            if frei:\n                frei = False\n                continue   # dieser Eintrag darf als naechster nach Whisper\n            fertig(con, r[0])\n"),
    ("Block atis2",
     "\n_ff4_orig_selftest = selftest\n",
     "\n" + FF_BLOCK + "\n\n_ff4_orig_selftest = selftest\n"),
    ("atis2-selftest",
     "if __name__ == \"__main__\" and __import__(\"sys\").argv[1:] == [\"ff5-selftest\"]:\n",
     "if __name__ == \"__main__\" and __import__(\"sys\").argv[1:] == [\"atis2-selftest\"]:\n    print(selftest_atis2())\n    raise SystemExit(0)\n\n"
     "if __name__ == \"__main__\" and __import__(\"sys\").argv[1:] == [\"ff5-selftest\"]:\n"),
]
FF_MARKER = ("# ===== atis2 =====", "# ===== /atis2 =====", "def selftest_atis2(", 'argv[1:] == ["atis2-selftest"]',
             "ATIS2_WHISPER_TIMEOUT_S = 400", "_atis2_gruppen(self, base, liste)",
             "def _atis2_whisper_run(", "Session._eine_transkription = _atis2_eine_transkription")

DASH_PATCHES = [
    ("Block atisKachel",
     "# ===== /acarsKlar =====\n",
     "# ===== /acarsKlar =====\n" + DASH_BLOCK),
]
DASH_MARKER = ("# ===== atisKachel:", "# ===== /atisKachel =====", "import atis_kachel as _atk")

ZI_PATCHES = [
    ("Regel adsb.atis",
     "           kopf=_C + \"div:first-child\", id=\"acarsBox\"),\n",
     "           kopf=_C + \"div:first-child\", id=\"acarsBox\"),\n"
     "        _r(\"adsb.atis\", [\"#atMehr\", \"#atFuss\"], keep=[], qc=[\"#atKopf\"], kopf=_C + \"div:first-child\", id=\"atisBox\"),\n"),
]
ZI_MARKER = ('_r("adsb.atis"', 'id="atisBox"')

PATCHES = {FF: (FF_PATCHES, FF_MARKER), DASH: (DASH_PATCHES, DASH_MARKER), ZI: (ZI_PATCHES, ZI_MARKER)}


# ---------------------------------------------------------------- Helfer

def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stand(data):
    return sha256(data), len(data)


def berlin_jetzt():
    if ZoneInfo is not None:
        return datetime.now(ZoneInfo("Europe/Berlin"))
    return datetime.now()


def stempel():
    return berlin_jetzt().strftime("%Y%m%d-%H%M%S")


class Stop(Exception):
    pass


def daten_ea():
    d = zlib.decompress(base64.b64decode("".join(EA_B64.split())))
    if stand(d) != ENDE[EA]:
        raise Stop("STOP eingebettetes %s beschaedigt" % EA)
    return d


def daten_ak():
    d = zlib.decompress(base64.b64decode("".join(AK_B64.split())))
    if stand(d) != ENDE[AK]:
        raise Stop("STOP eingebettetes %s beschaedigt" % AK)
    return d


def ersetze(text, alt, neu, name, n=1):
    c = text.count(alt)
    if c != n:
        raise Stop("STOP %s: Anker %d mal gefunden, erwartet %d. Nichts veraendert." % (name, c, n))
    return text.replace(alt, neu, n)


def _patch(text, patches, marker, name):
    if all(m in text for m in marker):
        return text
    if any(m in text for m in marker):
        raise Stop("STOP %s: teilweise gepatcht (Marker uneinheitlich). Nichts veraendert." % name)
    for titel, alt, neu in patches:
        text = ersetze(text, alt, neu, "%s %s" % (name, titel))
    return text


def patch_text(name, text):
    patches, marker = PATCHES[name]
    return _patch(text, patches, marker, name)


def sichern(pfad, st):
    ziel = "%s.bak-%s-%s" % (pfad, KENNUNG, st)
    shutil.copy2(pfad, ziel)
    ordner = os.path.dirname(pfad) or "."
    name = os.path.basename(pfad) + ".bak-" + KENNUNG + "-"
    for p in sorted(p for p in os.listdir(ordner) if p.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(ordner, p))
        except OSError:
            pass
    return ziel


def schreibe(pfad, daten, modus=None, vorbild=None):
    """Atomar (tmp + fsync + replace); Besitzer/Modus der alten Datei (oder des Vorbilds) bleiben."""
    ref = pfad if os.path.exists(pfad) else vorbild
    st = os.stat(ref) if ref and os.path.exists(ref) else None
    tmp = pfad + ".%s-tmp" % KENNUNG
    with open(tmp, "wb") as handle:
        handle.write(daten)
        handle.flush()
        os.fsync(handle.fileno())
    if st is not None:
        shutil.copymode(ref, tmp)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
    elif modus is not None:
        os.chmod(tmp, modus)
    os.replace(tmp, pfad)
    if st is not None:
        try:
            os.chown(pfad, st.st_uid, st.st_gid)
            os.chmod(pfad, stat.S_IMODE(st.st_mode))
        except OSError as exc:
            print("Hinweis: Besitzer/Modus %s nicht gesetzt (%s)" % (pfad, exc))


def _show(dienst, props, timeout=8):
    d = {}
    try:
        r = subprocess.run(["systemctl", "show", dienst] + [a for p in props for a in ("-p", p)],
                           capture_output=True, text=True, timeout=timeout)
        for ln in (r.stdout or "").splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                d[k] = v.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def _unit_snap(dienst):
    d = _show(dienst, ["MainPID", "ActiveEnterTimestamp", "ActiveState"])
    return {"pid": d.get("MainPID", ""), "ts": d.get("ActiveEnterTimestamp", ""), "active": d.get("ActiveState", "")}


def _unit_props(dienst):
    return _show(dienst, ["ActiveState", "SubState", "NRestarts", "MainPID"])


def _restart_ok(rc, before, after):
    if rc != 0:
        return False
    if after.get("active") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("pid") and after.get("pid") and before["pid"] != "0" and after["pid"] == before["pid"]:
        if before.get("ts") and after.get("ts") and before["ts"] == after["ts"]:
            return False
    if after.get("active") in ("active", "activating", "reloading"):
        return True
    return not after.get("active") and not before.get("active")


NEUSTART = None   # Testhaken


def restart_dienst(dienst):
    before = _unit_snap(dienst)
    for cmd in (["systemctl", "restart", dienst], ["sudo", "systemctl", "restart", dienst]):
        try:
            rc = subprocess.call(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            rc = 127
        if _restart_ok(rc, before, _unit_snap(dienst)):
            print("restart %s rc %s%s" % (dienst, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    print("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % dienst)
    return 1


def echte_seriennummern(root):
    sns = set()

    def walk(o, d=0):
        if d > 9:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                ks = str(k)
                if re.fullmatch(r"(?i)serial|usb_serial|sn[0-9]?|stick[0-9]?_?sn", ks) and isinstance(v, (str, int)):
                    sns.add(str(v).strip())
                elif ks in ("others", "serials") and isinstance(v, list):
                    sns.update(str(x).strip() for x in v if isinstance(x, (str, int)))
                elif isinstance(v, (dict, list)):
                    walk(v, d + 1)
        elif isinstance(o, list):
            for x in o:
                walk(x, d + 1)

    for name in ("sdr_config.json", "sdr_status.json", "sdr_serials.local.json", "sdr_wd.json", "flugfunk_rolle.json"):
        try:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                walk(json.load(handle))
        except (OSError, ValueError):
            pass
    return {s for s in sns if len(s) >= 4}


def maske(text, sns):
    t = str(text)
    for s in sorted(sns, key=len, reverse=True):
        if s:
            t = t.replace(s, "<SN>")
    return re.sub(r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{8,}\b", "<SN>", t)


HOLE = None   # Testhaken


def _get(pfad, timeout=8):
    if HOLE is not None:
        return HOLE(pfad, timeout)
    try:
        req = urllib.request.Request(URL + pfad, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return str(e.code), body
    except Exception:
        return "000", b""


def messen(pfade, timeout=15):
    return dict((p, _get(p, timeout=timeout)[0]) for p in pfade)


def status_api(timeout=8):
    code, body = _get(STATUS_API, timeout=timeout)
    try:
        return code, json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        return code, {}


def boot_messung(pfade, dauer):
    """Sequentiell, je Seite hoechstens alle SEITE_PAUSE_S s, bis loading=false oder dauer s. 000 waehrend des Boots ist kein Fehler."""
    erg = dict((p, []) for p in pfade)
    t0 = time.time()
    last = dict((p, -1e9) for p in pfade)
    last_st = -1e9
    x5 = []
    ende_t = None
    while time.time() - t0 < dauer:
        now = time.time()
        if now - last_st >= 2.0:
            _code, d = status_api(timeout=8)
            last_st = now
            if isinstance(d, dict) and d.get("loading") is False:
                ende_t = now - t0
                break
        due = [p for p in pfade if now - last[p] >= SEITE_PAUSE_S]
        if not due:
            time.sleep(0.25)
            continue
        p = due[0]
        ts = time.time()
        code, _body = _get(p, timeout=10)
        erg[p].append((round(ts - t0, 1), code))
        last[p] = ts
        if code.startswith("5"):
            x5.append((p, round(ts - t0, 1), code))
    return erg, ende_t, x5


def _json(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") or "{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def _element_mit_id(html, eid):
    """Element mit id=eid inkl. Inhalt (verschachtelte gleiche Tags zaehlen mit). Sonst leer."""
    html = str(html or "")
    m = re.search(r'<([a-zA-Z0-9]+)(?=[^>]*\sid=["\']%s["\'])[^>]*>' % re.escape(eid), html, re.I)
    if not m:
        return ""
    tag = m.group(1)
    start = m.start()
    if m.group(0).rstrip().endswith("/>") or tag.lower() in ("img", "input", "br", "hr", "meta", "link"):
        return html[start:m.end()]
    tok = re.compile(r"<(/?)%s(\s|/>|>)" % re.escape(tag), re.I)
    pos, depth = m.end(), 1
    while depth and pos < len(html):
        n = tok.search(html, pos)
        if not n:
            return html[start:]
        if n.group(1) == "/":
            depth -= 1
            if depth == 0:
                return html[start:n.end()]
        elif not n.group(0).rstrip().endswith("/>"):
            depth += 1
        pos = n.end()
    return html[start:pos]


def _scripts_mit(html, *woerter):
    out = []
    for m in re.finditer(r"<script\b[^>]*>.*?</script>", str(html or ""), re.I | re.S):
        blk = m.group(0)
        if any(w in blk for w in woerter):
            out.append(blk)
    return "\n".join(out)


def _atis_ausschnitt(html):
    """Nur ATIS-Kachel #atisBox, Wetterzeile #ffWetter und die zugehoerigen Scripts. Nicht ACARS, nicht die ganze Seite."""
    t = str(html or "")
    teile = [_element_mit_id(t, "atisBox"), _element_mit_id(t, "ffWetter"),
             _scripts_mit(t, "atisBox", "atis-js", "atKopf", "atZeile", "atMehr", "ffWetter")]
    i, j = t.find("<!--atis-->"), t.find("<!--/atis-->")
    if i >= 0 and j > i:
        teile.append(t[i:j + len("<!--/atis-->")])
    return "\n".join(teile)


def seite_pruefen(p, body):
    """/adsb: genau eine ATIS-Kachel, nach dem Datalink-Block; kein ATIS-Rohtext in #atisBox/#ffWetter. ACARS bleibt unveraendert. -> (fehler, info)"""
    t = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
    fehler, info = [], []
    if p == "/adsb":
        n = t.count('id="atisBox"')
        if n != 1:
            fehler.append("/adsb: %d ATIS-Kacheln statt 1" % n)
        else:
            i_ac = t.find("<!--/acars-->")
            i_at = t.find('id="atisBox"')
            if i_ac < 0:
                info.append("    Hinweis: /adsb ohne Marker <!--/acars--> (Kachel steht vor </body>)")
            elif i_at < i_ac:
                fehler.append("/adsb: ATIS-Kachel steht vor dem Datalink-Block")
            if 'data-zi="adsb.atis"' not in t:
                info.append("    Hinweis: ATIS-Kachel noch ohne Zusatzinfo-Markierung (data-zi)")
        if "Rohtext" in _atis_ausschnitt(t):
            fehler.append("/adsb ATIS-Anzeige (#atisBox/#ffWetter) enthaelt 'Rohtext'")
    elif p == "/" and ("atisBox" in t or "data-zi=" in t):
        fehler.append("Lage-Seite veraendert (ATIS/Zusatzinfo)")
    return fehler, info


def endpruefung(pfade, vorher_s):
    fehler, info = [], []
    for p in pfade:
        codes, body, ok, saw5 = [], b"", False, False
        for _i in range(END_VERSUCHE):
            code, body = _get(p, timeout=END_TIMEOUT)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            time.sleep(1)
        info.append("  Endpruefung %-24s %s" % (p, " ".join(codes)))
        if saw5:
            fehler.append("%s nach Boot 5xx (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) == "200" and not ok:
            fehler.append("%s nach Boot dauerhaft nicht 200 (%s)" % (p, ",".join(codes)))
        elif vorher_s.get(p) not in ("200", None) and not ok:
            info.append("    Hinweis: %s war schon vorher %s, jetzt %s" % (p, vorher_s.get(p), ",".join(codes)))
        if ok and p in ("/adsb", "/"):
            f, i = seite_pruefen(p, body)
            fehler.extend(f)
            info.extend(i)
    return fehler, info


def atis_api_pruefen():
    """/api/atis: 200, JSON, Felder da/kopf/zeile/mehr, kein Rohtext, Zeitformat. -> (fehler, info)"""
    codes, j = [], {}
    for _i in range(END_VERSUCHE):
        code, body = _get("/api/atis", timeout=END_TIMEOUT)
        codes.append(code)
        if code == "200":
            j = _json(body)
            break
        time.sleep(1)
    if not codes or codes[-1] != "200" or not j:
        return ["/api/atis nicht 200 (%s)" % ",".join(codes)], []
    fehler, info = [], []
    for k in ("da", "kopf", "zeile", "mehr", "lvl"):
        if k not in j:
            fehler.append("/api/atis ohne Feld %s" % k)
    if any(k in j for k in ("roh", "text", "texte")):
        fehler.append("/api/atis enthaelt Rohtextfeld")
    if j.get("da") and not re.search(r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}", str(j.get("kopf"))):
        fehler.append("/api/atis: Zeitformat im Kopf fehlt")
    info.append("  /api/atis 200: da=%s lvl=%r Kopf=%r" % (j.get("da"), j.get("lvl"), str(j.get("kopf"))[:90]))
    return fehler, info


def flugfunk_api_pruefen():
    code, body = _get("/api/flugfunk", timeout=END_TIMEOUT)
    if code != "200":
        return ["/api/flugfunk nicht 200 (%s)" % code], []
    j = _json(body)
    w = j.get("wetter") if isinstance(j.get("wetter"), dict) else {}
    if "roh" in w:
        return ["/api/flugfunk: wetter enthaelt noch 'roh'"], []
    return [], ["  /api/flugfunk 200, wetter ohne Rohtext"]


def zi_status():
    code, body = _get("/api/zusatzinfo/status", timeout=END_TIMEOUT)
    j = _json(body)
    reg = j.get("regeln") if isinstance(j.get("regeln"), dict) else {}
    return code, j, reg


def journal(dienst, seit):
    try:
        r = subprocess.run(["journalctl", "-u", dienst, "--since", seit, "--no-pager", "-o", "cat", "-n", "30000"],
                           capture_output=True, text=True, timeout=40)
        return (r.stdout or "").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None


JOURNAL = None   # Testhaken


def journal_pruefen(zeilen, dienst, sns):
    """-> (fehler, info). Kein Traceback, keine atis2/atisKachel-Fehler, die Aktiv-Zeilen vorhanden."""
    if zeilen is None:
        return ["Journal %s nicht lesbar" % dienst], []
    fehler, info = [], []
    tb = [z for z in zeilen if "Traceback" in z]
    if tb:
        fehler.append("Journal %s seit Neustart: %s" % (dienst, maske(tb[0][:150], sns)))
    schlecht = [z for z in zeilen if "atis2 Fehler" in z or "atis2 Konfiguration" in z or z.startswith("atisKachel FEHLER")
                or z.startswith("atisKachel after") or "eddnAtis import" in z or "atis2 Status Fehler" in z or "atis-fehler" in z]
    if schlecht:
        fehler.append("Journal %s: %s" % (dienst, maske(schlecht[0][:140], sns)))
    if not any("flugfunk: atis2 aktiv:" in z for z in zeilen):
        fehler.append("Journal %s: 'flugfunk: atis2 aktiv:' fehlt" % dienst)
    if dienst == D_DASH and not any(z.startswith("atisKachel aktiv:") for z in zeilen):
        fehler.append("Journal %s: 'atisKachel aktiv:' fehlt" % dienst)
    if not fehler:
        info.append("  Journal %s seit Neustart (%d Zeilen): atis2/atisKachel aktiv, kein Traceback" % (dienst, len(zeilen)))
    return fehler, info


def rtl_airband_laeuft():
    try:
        r = subprocess.run(["pgrep", "-x", "rtl_airband"], capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode == 0


def sdr_pruefen(seit, frist=None):
    """prepper-sdr aktiv, Journal ohne Traceback, 'atis2 aktiv:' sichtbar. -> (ok, NRestarts)"""
    frist = WARTE_SDR_S if frist is None else frist
    t0 = time.time()
    while True:
        zeilen = (JOURNAL or journal)(D_SDR, seit)
        props = _unit_props(D_SDR)
        if zeilen is not None and any("Traceback" in z for z in zeilen):
            print("STOP %s: Traceback im Journal seit Neustart" % D_SDR)
            return False, props.get("NRestarts")
        if props.get("ActiveState") in ("failed", "inactive"):
            print("STOP %s: %s" % (D_SDR, props.get("ActiveState")))
            return False, props.get("NRestarts")
        if zeilen is not None and any("flugfunk: atis2 aktiv:" in z for z in zeilen) and props.get("ActiveState") == "active":
            print("%s aktiv nach %.0f s, NRestarts %s, 'atis2 aktiv:' im Journal" % (D_SDR, time.time() - t0, props.get("NRestarts")))
            return True, props.get("NRestarts")
        if time.time() - t0 > frist:
            print("STOP %s: nach %d s nicht aktiv bzw. ohne 'atis2 aktiv:' (%s)" % (D_SDR, frist, props.get("ActiveState")))
            return False, props.get("NRestarts")
        time.sleep(3)


def flugfunk_wieder(seit, frist=None):
    frist = WARTE_FF_S if frist is None else frist
    t0 = time.time()
    while time.time() - t0 <= frist:
        if rtl_airband_laeuft():
            print("Flugfunk: rtl_airband-Prozess gesehen nach %.0f s" % (time.time() - t0))
            return True
        ff = [z for z in ((JOURNAL or journal)(D_SDR, seit) or []) if "flugfunk:" in z]
        if ff:
            print("Flugfunk: Journalzeile nach %.0f s (%s)" % (time.time() - t0, ff[-1][:120]))
            return True
        time.sleep(3)
    print("STOP Flugfunk nach %d s nicht wieder sichtbar" % frist)
    return False


def atis_beobachten(seit, frist=None):
    """Nur Information: erster ATIS-Durchgang im Journal (Fenster, aufgenommen/ohne Aufnahme). Kein Abbruchkriterium."""
    frist = ATIS_BEOB_S if frist is None else frist
    t0 = time.time()
    gesehen = None
    while time.time() - t0 <= frist:
        zeilen = (JOURNAL or journal)(D_SDR, seit) or []
        durch = [z for z in zeilen if "flugfunk: atis-start:" in z]
        fertig = [z for z in zeilen if "flugfunk: atis-ende:" in z]
        if durch and gesehen is None:
            gesehen = durch[0]
            print("  ATIS-Durchgang gestartet nach %.0f s: %s" % (time.time() - t0, gesehen[:140]))
        if fertig:
            print("  ATIS-Durchgang beendet nach %.0f s: %s" % (time.time() - t0, fertig[-1][:140]))
            return True
        time.sleep(4)
    print("  Hinweis: kein beendeter ATIS-Durchgang innerhalb %d s im Journal (%s); kein Abbruchgrund, siehe journalctl -u %s -n 50 | grep atis-" % (
        frist, "gestartet" if gesehen else "nicht gestartet", D_SDR))
    return False


# ---------------------------------------------------------------- Dateien

def basis_pruefen(root):
    """-> raw {name: bytes|None}. Stopp mit Ist-Hash, wenn eine Datei weder erwarteter Pi-Stand noch Endstand ist."""
    raw = {}
    for n in BESTAND:
        p = os.path.join(root, n)
        if not os.path.isfile(p):
            raise Stop("STOP %s fehlt in %s" % (n, root))
        with open(p, "rb") as fh:
            raw[n] = fh.read()
        st = stand(raw[n])
        if st != START[n] and st != ENDE[n]:
            raise Stop("STOP %s: Ist-Hash %s/%d ist weder der erwartete Pi-Stand (%s.../%d) noch der Endstand (%s.../%d). "
                       "Nichts veraendert - bitte den Ist-Hash melden." % (n, st[0], st[1], START[n][0][:8], START[n][1], ENDE[n][0][:8], ENDE[n][1]))
    pa = os.path.join(root, AK)
    raw[AK] = None
    if os.path.isfile(pa):
        with open(pa, "rb") as fh:
            raw[AK] = fh.read()
        if stand(raw[AK]) != ENDE[AK]:
            st = stand(raw[AK])
            raise Stop("STOP %s existiert schon mit Ist-Hash %s/%d (erwartet: nicht vorhanden oder %s.../%d). Nichts veraendert." % (
                AK, st[0], st[1], ENDE[AK][0][:8], ENDE[AK][1]))
    pc = os.path.join(root, AC)
    if not os.path.isfile(pc):
        raise Stop("STOP %s fehlt in %s (Datalink-Kachel noetig, die ATIS-Kachel haengt sich dahinter)" % (AC, root))
    with open(pc, "rb") as fh:
        ac = fh.read().decode("utf-8", "replace")
    if "<!--/acars-->" not in ac or 'id="acarsBox"' not in ac:
        raise Stop("STOP %s: Marker <!--/acars--> / id=\"acarsBox\" fehlen (Ist-Hash %s). Nichts veraendert." % (AC, sha256(ac)))
    print("%s nur gelesen: sha256 %s%s" % (AC, sha256(ac), "" if sha256(ac) == AC_SOLL else " (weicht vom lokalen Stand %s... ab, Marker vorhanden)" % AC_SOLL[:8]))
    return raw


def berechne(root):
    raw = basis_pruefen(root)
    neu = {}
    for n in DATEIEN:
        if n == AK:
            neu[n] = daten_ak()
        elif n == EA:
            neu[n] = raw[n] if stand(raw[n]) == ENDE[EA] else daten_ea()
        elif stand(raw[n]) == ENDE[n]:
            neu[n] = raw[n]
        else:
            b = patch_text(n, raw[n].decode("utf-8")).encode("utf-8")
            if stand(b) != ENDE[n]:
                raise Stop("STOP %s: Patch ergibt %s/%d, erwartet Endstand %s/%d. Nichts veraendert." % (
                    n, stand(b)[0], stand(b)[1], ENDE[n][0], ENDE[n][1]))
            neu[n] = b
    return raw, neu


def _schreibe_dateien(root, namen, raw, neu, st):
    geschrieben = []
    try:
        for n in namen:
            pfad = os.path.join(root, n)
            bak = None
            if raw.get(n) is not None:
                bak = sichern(pfad, st)
                print("Backup", bak)
            compile(neu[n].decode("utf-8"), n, "exec")
            schreibe(pfad, neu[n], modus=0o644, vorbild=os.path.join(root, FF))
            with open(pfad, "rb") as fh:
                nach = fh.read()
            if stand(nach) != ENDE[n]:
                raise Stop("STOP: %s nach Schreiben %s/%d" % (n, stand(nach)[0][:16], len(nach)))
            print("geschrieben %s sha256 %s bytes %d%s" % (n, stand(nach)[0], len(nach), " (neu angelegt)" if bak is None else ""))
            geschrieben.append((n, raw.get(n)))
        return geschrieben
    except (Stop, OSError, SyntaxError):
        _rueckbau(root, dict((n, a) for n, a in reversed(geschrieben)))
        raise


def _letztes_backup(root, name):
    prefix = name + ".bak-" + KENNUNG + "-"
    kandidaten = sorted(p for p in os.listdir(root) if p.startswith(prefix))
    if not kandidaten:
        return None
    try:
        with open(os.path.join(root, kandidaten[-1]), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _rueckbau(root, alt):
    """alt: name -> bytes (zurueckschreiben) oder None (neu angelegte Datei entfernen)."""
    for n, daten in alt.items():
        pfad = os.path.join(root, n)
        try:
            if daten is None:
                if os.path.exists(pfad):
                    os.remove(pfad)
                print("Rollback: %s entfernt" % n)
            else:
                schreibe(pfad, daten)
                print("Rollback: %s wiederhergestellt (%s.../%d)" % (n, stand(daten)[0][:8], len(daten)))
        except OSError as exc:
            print("WARNUNG Rollback %s: %s" % (n, exc))


def _geladen():
    """Haben beide Dienste den neuen Code geladen? -> (sdr, dash) je True/False/None (unbekannt)"""
    res = []
    for dienst, marke in ((D_SDR, "flugfunk: atis2 aktiv:"), (D_DASH, "atisKachel aktiv:")):
        ts = _show(dienst, ["ActiveEnterTimestamp"]).get("ActiveEnterTimestamp", "")
        m = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", ts or "")
        if not m:
            res.append(None)
            continue
        zeilen = journal(dienst, m.group(1))
        res.append(None if zeilen is None else any(marke in z for z in zeilen))
    return tuple(res)


def anwenden(root, dry, kein, live=True, boot_max=None):
    t_start = time.time()
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    raw, neu = berechne(root)
    offen = [n for n in DATEIEN if raw.get(n) != neu[n]]
    for n in DATEIEN:
        print("%s %s -> %s sha256 %s bytes %s -> %d" % (
            n, (stand(raw[n])[0][:16] if raw.get(n) is not None else "(neu)"), stand(neu[n])[0][:16], stand(neu[n])[0],
            len(raw[n]) if raw.get(n) is not None else "-", len(neu[n])))
    if not offen:
        g = _geladen() if live else (None, None)
        if g[0] is not False and g[1] is not False:
            print("schon angewandt%s, nichts zu tun" % (" und aktiv" if live and g == (True, True) else ""))
            return 0
        print("Dateien sind schon Endstand, aber ein Dienst hat den neuen Code nicht geladen -> Neustart + Messung")
    if dry:
        print("dry-run: nichts geschrieben. Wuerde %s ersetzen (Backup, atomar), %s und %s neu starten (Lage bleibt)." % (
            " + ".join(offen) or "nichts", D_SDR, D_DASH))
        return 0
    st = stempel()
    if kein:
        if offen:
            _schreibe_dateien(root, offen, raw, neu, st)
        print("--kein-neustart: die Dienste laufen mit dem alten Code weiter bis: sudo systemctl restart %s %s (oder dieses Skript ohne Option)" % (D_SDR, D_DASH))
        return 0
    sns = echte_seriennummern(root) if live else set()
    vorher_s, reg_vor = {}, None
    if live:
        print("Vorher (sequentiell, Timeout 15 s je Seite):")
        alle = SEITEN + APIS + HINWEIS_APIS
        vorher_s = messen(alle)
        for p in alle:
            print("  Vorher %-24s %s%s" % (p, vorher_s[p], " (nur Hinweis)" if p in HINWEIS_APIS else ""))
        c, d = status_api()
        print("  Vorher %s -> %s loading=%s" % (STATUS_API, c, d.get("loading") if isinstance(d, dict) else None))
        _c, _j, reg = zi_status()
        reg_vor = reg.get("/adsb")
        for dienst in (D_SDR, D_DASH):
            p0 = _unit_props(dienst)
            print("  Vorher %s %s NRestarts %s" % (dienst, p0.get("ActiveState"), p0.get("NRestarts")))
    gestartet = []
    alt = {}
    try:
        if offen:
            _schreibe_dateien(root, offen, raw, neu, st)
            alt = dict((n, raw.get(n)) for n in offen)
        else:
            alt = {}
            for n in DATEIEN:
                b = _letztes_backup(root, n)
                alt[n] = b if b is not None else raw.get(n)
        if not live:
            print("Neustart uebersprungen (Testordner)")
            return 0
        seit_s = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(1.1)
        # 1) prepper-sdr (Flugfunk)
        if (NEUSTART or restart_dienst)(D_SDR) != 0:
            raise Stop("STOP Neustart %s" % D_SDR)
        gestartet.append(D_SDR)
        ok, nr_sdr = sdr_pruefen(seit_s)
        if not ok:
            raise Stop("STOP %s nach Neustart nicht in Ordnung" % D_SDR)
        if not flugfunk_wieder(seit_s):
            raise Stop("STOP Flugfunk nach dem Neustart nicht wieder sichtbar")
        # 2) prepper-dashboard (Kachel, API, Zusatzinfo)
        seit_d = berlin_jetzt().strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(1.1)
        if (NEUSTART or restart_dienst)(D_DASH) != 0:
            raise Stop("STOP Neustart %s" % D_DASH)
        gestartet.append(D_DASH)
        print("Messung Boot-Phase: sequentiell, je Seite hoechstens alle %d s, bis loading=false oder %d s ..." % (SEITE_PAUSE_S, boot_max))
        fehler = []
        erg, ende_t, x5 = boot_messung(SEITEN + APIS, boot_max)
        for p in SEITEN + APIS:
            codes = {}
            for _t, c in erg[p]:
                codes[c] = codes.get(c, 0) + 1
            print("  Boot %-24s %s" % (p, " ".join("%s:%d" % kv for kv in sorted(codes.items())) or "kein Abruf"))
        if x5:
            fehler.append("5xx in der Boot-Phase: %s @ %.1f s -> %s" % x5[0])
        if ende_t is None:
            fehler.append("%s: loading nach %d s nicht false" % (STATUS_API, boot_max))
        else:
            print("  Boot-Ende (loading=false) nach %.1f s; Endpruefung: bis zu %d Versuche, Timeout %d s ..." % (ende_t, END_VERSUCHE, END_TIMEOUT))
            fe, ei = endpruefung(SEITEN + APIS, vorher_s)
            fehler.extend(fe)
            for z in ei:
                print(z)
            for fn in (atis_api_pruefen, flugfunk_api_pruefen):
                f, i = fn()
                fehler.extend(f)
                for z in i:
                    print(z)
            code, j, reg = zi_status()
            if code != "200" or j.get("aktiv") is not True:
                fehler.append("/api/zusatzinfo/status %s aktiv=%s" % (code, j.get("aktiv")))
            elif reg_vor is not None and reg.get("/adsb") != reg_vor + 1:
                fehler.append("Zusatzinfo-Regeln /adsb: %s statt %s" % (reg.get("/adsb"), reg_vor + 1))
            elif j.get("fehler"):
                fehler.append("Zusatzinfo-Fehlerzaehler %s" % j.get("fehler"))
            else:
                print("  Zusatzinfo: aktiv, Regeln /adsb %s (vorher %s), Fehlerzaehler %s" % (reg.get("/adsb"), reg_vor, j.get("fehler")))
            for p in HINWEIS_APIS:
                print("  Hinweis %-24s %s (vorher %s, kein Kriterium)" % (p, _get(p, timeout=END_TIMEOUT)[0], vorher_s.get(p)))
            if vorher_s.get("/api/lage_grund") == "200":
                print("  Hinweis Lage /api/lage_grund jetzt %s (vorher 200; Lage unveraendert)" % _get("/api/lage_grund", 10)[0])
        for dienst, seit in ((D_SDR, seit_s), (D_DASH, seit_d)):
            jf, ji = journal_pruefen((JOURNAL or journal)(dienst, seit), dienst, sns)
            fehler.extend(jf)
            for z in ji:
                print(z)
            pr = _unit_props(dienst)
            if pr.get("ActiveState") != "active":
                fehler.append("%s am Ende %s" % (dienst, pr.get("ActiveState")))
        if fehler:
            raise Stop("STOP: " + "; ".join(fehler[:4]))
        print("Zwischenstand ok. Beobachte den ersten ATIS-Durchgang (nur Information, bis %d s) ..." % ATIS_BEOB_S)
        atis_beobachten(seit_s)
        print("ok, neu gestartet: %s und %s; sonst nichts. Laufzeit %.0f s" % (D_SDR, D_DASH, time.time() - t_start))
        return 0
    except (Stop, OSError, SyntaxError) as exc:
        print(maske(exc, sns) if isinstance(exc, Stop) else "STOP: %s: %s" % (type(exc).__name__, str(exc)[:120]))
        print("STOP atis2 fehlgeschlagen - Rollback")
        if offen or alt:
            _rueckbau(root, alt)
        if live:
            for dienst in (D_SDR, D_DASH):
                if dienst in gestartet:
                    print("Rollback: Neustart %s mit altem Stand" % dienst)
                    (NEUSTART or restart_dienst)(dienst)
        print("Laufzeit %.0f s" % (time.time() - t_start))
        return 2 if isinstance(exc, Stop) else 1


def fenster_setzen(root, an, mitte=None, squelch=None, dry=False):
    """Nur sdr_config.json: flugfunk_atis_fenster (+ optional Mittenfrequenz/Pegelschwelle). Wirkt beim naechsten Durchgang, kein Neustart."""
    pfad = os.path.join(root, "sdr_config.json")
    try:
        with open(pfad, encoding="utf-8") as fh:
            roh = fh.read()
        doc = json.loads(roh)
    except (OSError, ValueError) as exc:
        raise Stop("STOP sdr_config.json nicht lesbar (%s). Nichts veraendert." % type(exc).__name__)
    if not isinstance(doc, dict):
        raise Stop("STOP sdr_config.json ist kein Objekt. Nichts veraendert.")
    neu = dict(doc)
    neu["flugfunk_atis_fenster"] = bool(an)
    if mitte is not None:
        if not (121.0 <= float(mitte) <= 124.5):
            raise Stop("STOP --mitte ausserhalb 121,0 bis 124,5 MHz")
        neu["flugfunk_atis_mitte_mhz"] = float(mitte)
    if squelch is not None:
        if not (-60 <= int(squelch) <= -5):
            raise Stop("STOP --squelch ausserhalb -60 bis -5 dBFS")
        neu["flugfunk_atis_squelch_dbfs"] = int(squelch)
    live = False
    try:
        live = os.path.abspath(root) == os.path.abspath(BASIS)
    except Exception:
        live = False
    ort = "Live %s" % pfad if live else "Testordner %s (nicht die Live-Datei)" % pfad
    if neu == doc:
        print("schon so gesetzt, nichts zu tun (%s)" % ort)
        return 0
    text = json.dumps(neu, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if dry:
        print("dry-run (%s): wuerde flugfunk_atis_fenster=%s%s%s setzen" % (
            ort, an, "" if mitte is None else ", Mitte %s" % mitte, "" if squelch is None else ", Pegel %s" % squelch))
        return 0
    bak = sichern(pfad, stempel())
    schreibe(pfad, text.encode("utf-8"))
    print("Backup", bak)
    print("sdr_config.json gesetzt (%s): flugfunk_atis_fenster=%s%s%s (wirkt beim naechsten Durchgang, kein Neustart noetig)" % (
        ort, an, "" if mitte is None else ", Mitte %s MHz" % mitte, "" if squelch is None else ", Pegel %s dBFS" % squelch))
    return 0


# ---------------------------------------------------------------- Selbsttest / venv

def _flask_ok():
    try:
        import flask
        return bool(flask)
    except ImportError:
        return False


def _venv_pythons():
    here = os.path.abspath(sys.executable)
    out = []
    for p in (os.environ.get("ATIS2_PYTHON") or os.environ.get("BEFUNDE_PYTHON") or "", VENV_PY, VENV_PY + "3"):
        try:
            if p and os.path.isfile(p) and os.access(p, os.X_OK) and os.path.abspath(p) != here and p not in out:
                out.append(p)
        except OSError:
            pass
    return out


class _R:
    n = 0
    fehler = []


def _ck(cond, msg):
    _R.n += 1
    if not cond:
        _R.fehler.append(msg)
        print("FEHLER: %s" % msg)


def _wirft(fn, teil):
    try:
        fn()
    except Stop as exc:
        return teil in str(exc)
    except Exception:
        return False
    return False


def _start_text(name, raw):
    t = raw.decode("utf-8")
    if stand(raw) == START[name]:
        return t
    for _, alt, neu in reversed(PATCHES[name][0]):
        t = ersetze(t, neu, alt, "rueckwaerts " + name)
    if stand(t.encode("utf-8")) != START[name]:
        raise Stop("STOP selftest: Rueckwaerts-Patch ergibt nicht den Startstand (%s)" % name)
    return t


def _quellen(root):
    """Startstaende (oder rueckwaerts gepatchte Endstaende) der 3 gepatchten Dateien + eddn_atis.py + acars_kachel.py."""
    orte = [root, "/workspace/ana/atis2w/base", "/home/fmg/prepper-dashboard", "/workspace/ana/zusatzinfo/app"]
    gef = {}
    for n in (FF, DASH, ZI, EA, AC):
        for o in orte:
            p = os.path.join(o, n)
            try:
                if not os.path.isfile(p):
                    continue
                with open(p, "rb") as fh:
                    b = fh.read()
                if n == AC:
                    if b"<!--/acars-->" in b:
                        gef[n] = b
                        break
                    continue
                if n == EA:
                    if stand(b) == START[EA]:
                        gef[n] = b
                        break
                    continue
                if stand(b) in (START[n], ENDE[n]):
                    gef[n] = b
                    break
            except OSError:
                continue
    return gef


def _modul_tests(dateien):
    tmp = tempfile.mkdtemp(prefix="apply-atis2-mod-")
    ok = True
    try:
        for n, b in dateien.items():
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(b)
        env = dict(os.environ)
        env.pop("NOTIFY_SOCKET", None)
        env["SDR_SYSFS_USB"] = os.path.join(tmp, "kein-sysfs")
        tests = [([FF, "atis2-selftest"], "atis2 ok"), ([FF, "ff5-selftest"], "selftest ff5 ok"),
                 ([FF, "ff1-selftest"], "selftest ff1 ok"), ([FF, "ff4-selftest"], "selftest ff4 ok"),
                 ([FF], "flugfunk ok"), ([EA], "eddn_atis ok"), ([AK], "atis_kachel ok")]
        for argv, ok_text in tests:
            try:
                r = subprocess.run([sys.executable] + argv, cwd=tmp, env=env, capture_output=True, text=True, timeout=300,
                                   stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print("STOP Modul-Test %s nicht ausfuehrbar (%s)" % (" ".join(argv), exc))
                ok = False
                continue
            out = (r.stdout or "") + (r.stderr or "")
            name = " ".join(argv)
            if r.returncode == 0 and ok_text in out:
                print("Modul-Test %s: %s" % (name, [ln for ln in out.splitlines() if ok_text in ln][-1][:120]))
            else:
                print("STOP Modul-Test %s fehlgeschlagen:\n%s" % (name, out[-1800:]))
                ok = False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def _flask_tests(neu_ff_unused, dateien):
    """Hakenreihenfolge und Zusatzinfo-Markierung mit der echten zusatzinfo.py/atis_kachel.py und dem echten Dashboard-Block."""
    tmp = tempfile.mkdtemp(prefix="apply-atis2-flask-")
    alte_pfade = list(sys.path)
    try:
        for n in (ZI, EA, AK):
            with open(os.path.join(tmp, n), "wb") as f:
                f.write(dateien[n])
        base = os.path.join(tmp, "basis")
        os.makedirs(base)
        sys.path.insert(0, tmp)
        for m in ("zusatzinfo", "eddn_atis", "atis_kachel"):
            sys.modules.pop(m, None)
        from flask import Flask
        import zusatzinfo as zi
        _ck(zi.selbsttest() is not None, "zusatzinfo.selbsttest laeuft mit der neuen Regel")
        regeln = [r["k"] for r in zi.RULES["/adsb"]]
        _ck("adsb.atis" in regeln and len(regeln) == len(set(regeln)) and len(regeln) == 9, "Regel adsb.atis eindeutig, 9 Regeln auf /adsb: %s" % regeln)
        app = Flask("atis2test")

        @app.route("/adsb")
        def _adsb():
            return ('<html><head></head><body><div class="card full"><div>x</div></div>'
                    '</body></html>')

        @app.route("/")
        def _lage():
            return "<html><body><div class=\"card\">Lage</div></body></html>"

        def _flugfunk_after(resp):
            return resp

        def _acars_after(resp):
            from flask import request as rq
            if rq.path == "/adsb":
                b = resp.get_data(as_text=True)
                resp.set_data(b.replace("</body>", '<!--acars--><div class="card full" id="acarsBox"><div>Datalink</div></div><!--/acars--></body>'))
            return resp

        zi.init(base)

        def _zi_after(resp):
            from flask import request as rq
            return zi.nach_antwort(resp, rq.path)

        funcs = app.after_request_funcs.setdefault(None, [])
        funcs.insert(0, _flugfunk_after)
        funcs.insert(0, _zi_after)       # wie im Dashboard: zi nach flugfunk, dann acars davor
        funcs.insert(0, _acars_after)
        g = {"app": app, "_SDR_BASE": base, "__name__": "dashtest"}
        exec(compile(DASH_BLOCK, "atisblock", "exec"), g)
        namen = [getattr(f, "__name__", "") for f in app.after_request_funcs[None]]
        _ck(namen == ["_zi_after", "_atis_after", "_acars_after", "_flugfunk_after"], "Hakenreihenfolge (Index 0 = zuletzt): %s" % namen)
        exec(compile(DASH_BLOCK, "atisblock", "exec"), g)   # zweimal ausfuehren: kein Doppelhaken
        namen2 = [getattr(f, "__name__", "") for f in app.after_request_funcs[None]]
        _ck(namen2 == namen, "Block ist idempotent: %s" % namen2)
        c = app.test_client()
        r = c.get("/adsb")
        t = r.get_data(as_text=True)
        _ck(r.status_code == 200 and t.count('id="atisBox"') == 1, "/adsb enthaelt genau eine ATIS-Kachel")
        _ck(t.index("<!--/acars-->") < t.index('id="atisBox"') < t.index("</body>"), "ATIS-Kachel nach dem Datalink-Block")
        _ck('data-zi="adsb.atis"' in t, "ATIS-Kachel ist schon beim ersten Abruf mit Zusatzinfo markiert")
        _ck('data-zi="adsb.acars"' in t, "Datalink-Kachel markiert")
        _ck("Rohtext" not in t and "innerHTML" not in t.split('id="atis-js"')[-1], "kein Rohtext/innerHTML in der ATIS-Kachel")
        r2 = c.get("/adsb")
        _ck(r2.get_data(as_text=True).count('id="atisBox"') == 1, "zweiter Abruf: weiter genau eine Kachel")
        lage = c.get("/").get_data(as_text=True)
        _ck("atisBox" not in lage and "data-zi=" not in lage, "Lage-Seite unveraendert")
        a = c.get("/api/atis")
        j = a.get_json(silent=True) or {}
        _ck(a.status_code == 200 and j.get("da") is False and "roh" not in j, "/api/atis ohne Daten: 200, da=false")
        # mit Daten
        import sqlite3
        con = sqlite3.connect(os.path.join(base, "flugfunk.db"))
        con.execute("CREATE TABLE spruch (id INTEGER PRIMARY KEY, t INT, freq_hz INT, text TEXT, stelle TEXT, worte TEXT, konfidenz REAL, "
                    "rufzeichen TEXT, icao TEXT, typ TEXT, alt TEXT, strecke TEXT, dist_km REAL, audio TEXT)")
        con.execute("CREATE TABLE atis (id INTEGER PRIMARY KEY, t INT, kennung TEXT, text TEXT, wind TEXT, sicht TEXT, wolken TEXT, "
                    "temp TEXT, qnh TEXT, piste TEXT, metar TEXT, taf TEXT, widerspruch INT)")
        con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, wert TEXT)")
        e = int(time.time()) - 400
        con.execute("INSERT INTO spruch(t, freq_hz, text, audio) VALUES (?,?,?,?)", (
            e + 100, 123080000,
            "Nuremberg information kilo runway in use 28 wind two seven zero degrees one two knots visibility ten kilometers few three "
            "thousand feet temperature eight dew point four qnh one zero one three", "/x/q/%d-123080000.wav" % e))
        con.commit()
        con.close()
        j2 = c.get("/api/atis").get_json(silent=True) or {}
        _ck(j2.get("da") is True and j2.get("kennung") == "K" and "Taupunkt 4" in j2.get("zeile", "") and "roh" not in j2, "/api/atis mit Daten: %s" % j2)
        _ck(bool(re.search(r"Info K · \d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2} · vor \d+ min", j2.get("kopf", ""))), "Kopf mit Zeit und Alter: %s" % j2.get("kopf"))
        _ck("Nuremberg" not in json.dumps(j2, ensure_ascii=False), "kein Rohtext im API")
        # Gewollter Fehlerpfad: selftest() wirft, der Block darf keinen Haken setzen und nicht abstuerzen.
        print("selftest: gewollter Fehlerpfad (atis_kachel.selftest wirft absichtlich) – naechste Zeile 'atisKachel FEHLER:' ist erwartet")
        g2 = {"app": Flask("leer"), "_SDR_BASE": base, "__name__": "dashtest2"}
        sys.modules["atis_kachel"].selftest = lambda: (_ for _ in ()).throw(RuntimeError("selftest-gewollt"))
        exec(compile(DASH_BLOCK, "atisblock2", "exec"), g2)
        _ck(not [f for f in g2["app"].after_request_funcs.get(None, []) if getattr(f, "__name__", "") == "_atis_after"], "Fehler im Selbsttest -> kein Haken, kein Absturz")
        print("selftest: Fehlerpfad ok (kein Haken, kein Absturz)")
    finally:
        sys.path[:] = alte_pfade
        for m in ("zusatzinfo", "eddn_atis", "atis_kachel"):
            sys.modules.pop(m, None)
        shutil.rmtree(tmp, ignore_errors=True)


def _node_check(dateien):
    node = shutil.which("node")
    if not node:
        print("Hinweis: node nicht vorhanden, JS-Syntaxpruefung uebersprungen")
        return
    tmp = tempfile.mkdtemp(prefix="apply-atis2-js-")
    try:
        t = dateien[AK].decode("utf-8")
        i = t.index('<script id="atis-js">') + len('<script id="atis-js">')
        j = t.index("</script>", i)
        with open(os.path.join(tmp, "a.js"), "w", encoding="utf-8") as fh:
            fh.write(t[i:j])
        r = subprocess.run([node, "--check", os.path.join(tmp, "a.js")], capture_output=True, text=True, timeout=30)
        _ck(r.returncode == 0, "JS der ATIS-Kachel syntaktisch ok %s" % (r.stderr or "")[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _endcheck_sim(dateien):
    """Endpruefung /adsb gegen echten acars_kachel-Stand (Rohtext in der ACARS-Kachel ist gewollt) plus ATIS-Kachel."""
    tmp = tempfile.mkdtemp(prefix="apply-atis2-endcheck-")
    alte = list(sys.path)
    mods = []
    try:
        for n in (AC, AK, EA):
            if n in dateien:
                with open(os.path.join(tmp, n), "wb") as f:
                    f.write(dateien[n])
        sys.path.insert(0, tmp)
        for m in ("acars_kachel", "atis_kachel", "eddn_atis"):
            sys.modules.pop(m, None)
            mods.append(m)
        import acars_kachel as ac
        import atis_kachel as at
        _ck("Rohtext" in ac.KARTE and 'id="acarsBox"' in ac.KARTE, "acars_kachel.py (Pi-Stand) hat ACARS-Rohtext – bleibt unveraendert")
        _ck("Rohtext" not in at.KARTE and 'id="atisBox"' in at.KARTE, "ATIS-Kachel ohne Rohtext")
        html = ac.seite("<html><body><p>x</p></body></html>")
        html = at.seite(html)
        html = html.replace("</body>", '<div class="card full" id="flugfunkBox"><div id="ffWetter"></div></div></body>')
        _ck('id="atisBox"' in html and html.count("Rohtext") >= 1 and "Rohtext" not in _atis_ausschnitt(html),
            "Seite enthaelt ACARS-Rohtext, ATIS-Ausschnitt nicht")
        fe, _inf = seite_pruefen("/adsb", html)
        _ck(fe == [], "Endpruefung mit echtem acars_kachel + ATIS ist ok (ACARS-Rohtext zaehlt nicht): %s" % fe)
        fe2, _i2 = seite_pruefen("/adsb", html.replace('id="atKopf"', 'id="atKopf" data-x="x"><span>Rohtext</span><span'))
        _ck(any("Rohtext" in x for x in fe2), "Rohtext in #atisBox wird erkannt: %s" % fe2)
        fe3, _i3 = seite_pruefen("/adsb", html.replace('id="ffWetter"', 'id="ffWetter"').replace(
            '<div id="ffWetter"></div>', '<div id="ffWetter"><details><summary>Rohtext</summary></details></div>'))
        _ck(any("Rohtext" in x for x in fe3), "Rohtext in #ffWetter wird erkannt: %s" % fe3)
    finally:
        sys.path[:] = alte
        for m in mods:
            sys.modules.pop(m, None)
        shutil.rmtree(tmp, ignore_errors=True)


def selftest(root=BASIS):
    if not _flask_ok() and os.environ.get("ATIS2_SKIP_VENV") != "1":
        for py in _venv_pythons():
            print("selftest: wechsle auf venv-Python %s" % py)
            os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])
    _R.n, _R.fehler = 0, []
    gef = _quellen(root)
    fehlt = [n for n in (FF, DASH, ZI, EA, AC) if n not in gef]
    if fehlt:
        print("STOP selftest: keine Basisdatei(en) gefunden: %s" % ", ".join(fehlt))
        return 1
    start = {}
    for n in (FF, DASH, ZI):
        start[n] = _start_text(n, gef[n])
        _ck(stand(start[n].encode("utf-8")) == START[n], "Startstand Hash %s" % n)
    neu = {}
    for n in (FF, DASH, ZI):
        neu[n] = patch_text(n, start[n])
        b = neu[n].encode("utf-8")
        _ck(stand(b) == ENDE[n], "Patch %s ergibt Endstand %s/%d (ist %s/%d)" % (n, ENDE[n][0][:12], ENDE[n][1], stand(b)[0][:12], stand(b)[1]))
        _ck(patch_text(n, neu[n]) == neu[n], "Patch %s idempotent" % n)
        zurueck = neu[n]
        for _, alt, nn in reversed(PATCHES[n][0]):
            zurueck = ersetze(zurueck, nn, alt, "rueck")
        _ck(stand(zurueck.encode("utf-8")) == START[n], "Rueckwaerts %s ergibt Startstand" % n)
        for titel, alt, _x in PATCHES[n][0]:
            _ck(start[n].count(alt) == 1, "Anker eindeutig: %s %s" % (n, titel))
        _ck(all(m in neu[n] for m in PATCHES[n][1]), "alle Marker im Endstand %s" % n)
        teil = neu[n].replace(PATCHES[n][1][0], "# teil", 1)
        _ck(_wirft(lambda: patch_text(n, teil), "teilweise"), "teilweise gepatcht -> Stop (%s)" % n)
    dat = {EA: daten_ea(), AK: daten_ak(), FF: neu[FF].encode("utf-8"), DASH: neu[DASH].encode("utf-8"), ZI: neu[ZI].encode("utf-8"), AC: gef[AC]}
    _ck(stand(dat[EA]) == ENDE[EA] and stand(dat[AK]) == ENDE[AK], "eingebettete Module haben den Endhash")
    blk = neu[FF][neu[FF].find("# ===== atis2 ====="):neu[FF].find("# ===== /atis2 =====")]
    _ck("lage_pages" not in blk and "lage_grund" not in blk and "mesh" not in blk.lower() and "urlopen" not in blk and "requests" not in blk,
        "atis2-Block: keine Lage, kein Mesh, kein Netz")
    _ck("squelch_snr_threshold" in blk and "squelch_threshold = %d;" in blk, "ATIS-Kanal: nur squelch_threshold (Block)")
    _ck(all(x not in dat[AK].decode("utf-8") for x in ("serial", "SERIAL")), "atis_kachel.py ohne Seriennummern")
    # falsche Hashes -> Stopp mit Ist-Hash, nichts veraendert
    td = tempfile.mkdtemp(prefix="atis2-bad-")
    try:
        for n in BESTAND:
            with open(os.path.join(td, n), "wb") as f:
                f.write(gef[n] if n == EA else start[n].encode("utf-8") if n in start else b"")
        with open(os.path.join(td, AC), "wb") as f:
            f.write(gef[AC])
        with open(os.path.join(td, EA), "wb") as f:
            f.write(b"# nicht der Stand\n")
        r = None
        try:
            basis_pruefen(td)
        except Stop as exc:
            r = str(exc)
        _ck(r is not None and "Ist-Hash" in r and sha256(b"# nicht der Stand\n") in r, "falscher eddn_atis-Hash -> Stopp mit Ist-Hash")
        with open(os.path.join(td, EA), "wb") as f:
            f.write(gef[EA])
        with open(os.path.join(td, AC), "wb") as f:
            f.write(b"# ohne Marker\n")
        _ck(_wirft(lambda: basis_pruefen(td), "Marker"), "acars_kachel ohne Marker -> Stopp")
    finally:
        shutil.rmtree(td, ignore_errors=True)

    if not _modul_tests(dat):
        _ck(False, "Modul-Tests")
    try:
        _flask_tests(None, dat)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        _ck(False, "Flask-Test: %s: %s" % (type(exc).__name__, exc))
    try:
        _node_check(dat)
    except Exception as exc:
        _ck(False, "JS-Pruefung: %s" % exc)

    # Testordner: dry-run, kein-neustart, Idempotenz, Rollback
    box = tempfile.mkdtemp(prefix="apply-atis2-box-")
    try:
        def lege(n, b):
            with open(os.path.join(box, n), "wb") as f:
                f.write(b)
        for n in (FF, DASH, ZI):
            lege(n, start[n].encode("utf-8"))
        lege(EA, gef[EA])
        lege(AC, gef[AC])
        vorher = dict((n, stand(open(os.path.join(box, n), "rb").read())) for n in BESTAND)
        r = anwenden(box, dry=True, kein=False, live=False)
        _ck(r == 0 and not any(".bak-" in x for x in os.listdir(box)) and not os.path.exists(os.path.join(box, AK)), "dry-run aendert nichts")
        r = anwenden(box, dry=False, kein=True, live=False)
        _ck(r == 0, "--kein-neustart laeuft")
        for n in DATEIEN:
            _ck(stand(open(os.path.join(box, n), "rb").read()) == ENDE[n], "Endstand %s" % n)
        _ck(len([p for p in os.listdir(box) if ".bak-" + KENNUNG + "-" in p]) == 4, "4 Backups (kein Backup fuer die neue Datei)")
        for n in BESTAND:
            b = _letztes_backup(box, n)
            _ck(b is not None and stand(b) == vorher[n], "Backup %s = Startstand" % n)
        r2 = anwenden(box, dry=False, kein=True, live=False)
        _ck(r2 == 0 and len([p for p in os.listdir(box) if ".bak-" + KENNUNG + "-" in p]) == 4, "schon angewandt ist idempotent")
        _rueckbau(box, dict([(n, _letztes_backup(box, n)) for n in BESTAND] + [(AK, None)]))
        for n in BESTAND:
            _ck(stand(open(os.path.join(box, n), "rb").read()) == vorher[n], "Rollback %s" % n)
        _ck(not os.path.exists(os.path.join(box, AK)), "Rollback entfernt die neue Datei")
        # Teil-Stand: eine Datei halb gepatcht -> Stopp, nichts veraendert
        lege(ZI, neu[ZI].replace('_r("adsb.atis"', '_r("adsb.xxx"', 1).encode("utf-8"))
        _ck(_wirft(lambda: berechne(box), "Ist-Hash"), "unbekannter Stand -> Stopp mit Ist-Hash")
        lege(ZI, start[ZI].encode("utf-8"))
        # Rollback bei Fehler in der Mitte des Schreibens
        raw, nn = berechne(box)
        nn[DASH] = b"def kaputt(:\n"
        try:
            _schreibe_dateien(box, [EA, AK, FF, ZI, DASH], raw, nn, "t")
            _ck(False, "kaputter Code muss abbrechen")
        except (Stop, SyntaxError, OSError):
            _ck(all(stand(open(os.path.join(box, n), "rb").read()) == vorher[n] for n in BESTAND) and not os.path.exists(os.path.join(box, AK)),
                "Fehler beim Schreiben -> alles zurueck")
        # Endpruefung /adsb mit echtem acars_kachel.py (enthaelt 'Rohtext' in der ACARS-Anzeige, das bleibt so)
        _endcheck_sim(dat)
        # --fenster nur im Testordner, nie die Live-sdr_config.json
        echt = os.path.join(BASIS, "sdr_config.json")
        echt_vorher = None
        if os.path.isfile(echt):
            with open(echt, "rb") as fh:
                echt_vorher = (os.path.getmtime(echt), fh.read())
        print("selftest: --fenster nur im Testordner %s (Live-Datei %s wird nicht angefasst)" % (box, echt))
        with open(os.path.join(box, "sdr_config.json"), "w") as f:
            json.dump({"flugfunk_max_s": 100}, f)
        import io
        buf = io.StringIO()
        keep_out, sys.stdout = sys.stdout, buf
        try:
            r_dry = fenster_setzen(box, False, dry=True)
            nach_dry = json.load(open(os.path.join(box, "sdr_config.json")))
            r_set = fenster_setzen(box, False, mitte=122.5, squelch=-22)
        finally:
            sys.stdout = keep_out
        ausg = buf.getvalue()
        print(ausg, end="")
        _ck(r_dry == 0 and nach_dry == {"flugfunk_max_s": 100}, "--fenster dry-run")
        _ck(r_set == 0, "--fenster aus")
        _ck("Testordner" in ausg and box in ausg and "nicht die Live-Datei" in ausg, "Fenster-Ausgabe als Testordner gekennzeichnet: %s" % ausg[-300:])
        c = json.load(open(os.path.join(box, "sdr_config.json")))
        _ck(c == {"flugfunk_max_s": 100, "flugfunk_atis_fenster": False, "flugfunk_atis_mitte_mhz": 122.5, "flugfunk_atis_squelch_dbfs": -22}, "--fenster schreibt nur seine Schluessel: %s" % c)
        _ck(_wirft(lambda: fenster_setzen(box, True, mitte=99), "ausserhalb"), "--mitte ausserhalb -> Stopp")
        if echt_vorher is not None:
            with open(echt, "rb") as fh:
                jetzt = fh.read()
            _ck(os.path.getmtime(echt) == echt_vorher[0] and jetzt == echt_vorher[1], "Selftest laesst die echte sdr_config.json unangetastet")
        else:
            _ck(not os.path.isfile(echt), "Selftest hat keine Live-sdr_config.json angelegt")
    finally:
        shutil.rmtree(box, ignore_errors=True)

    print("selftest: %d Pruefungen, %d Fehler" % (_R.n, len(_R.fehler)))
    if _R.fehler:
        for f in _R.fehler:
            print("  - " + f)
        return 1
    print("selftest: ok")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--kein-neustart", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--basis", default=BASIS)
    parser.add_argument("--fenster", choices=("an", "aus"))
    parser.add_argument("--mitte", type=float)
    parser.add_argument("--squelch", type=int)
    a = parser.parse_args(argv)
    try:
        if a.selftest:
            return selftest(a.basis)
        if a.fenster:
            return fenster_setzen(a.basis, a.fenster == "an", a.mitte, a.squelch, a.dry_run)
        live = os.path.abspath(a.basis) == BASIS
        if not live and not a.dry_run:
            print("Testordner: kein systemctl, keine HTTP-Messung")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live=live)
    except Stop as exc:
        print(exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
