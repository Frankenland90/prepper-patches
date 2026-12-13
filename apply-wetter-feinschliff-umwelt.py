#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-wetter-feinschliff-umwelt.py (Frank 13.12.2026): Schritt 3 - Feinschliff /wetter + /umwelt ohne Gewitter-Kachel.
Geaendert: wetter_page.py (wetterpage-1 -> wetterpage-2: Uhrzeit neben dem QC-Badge immer HH:MM statt abgeschnittenem '2. 16'
[Ursache: zeit 'DD.MM. HH:MM' wurde mit slice(-8,-3) fuer ein Format mit Sekunden geschnitten], '1 Flug/N Flüge', '1 Prüfung/N Prüfungen',
433 MHz 'Ausgefiltert'/'Veraltet' statt 'Standby' wenn Sensoren empfangen aber keiner einfliesst, Kopfzeile Standort + Höhe + Stand bei jedem
60-s-Refresh aus /api/wetter, Live-GPS mit Rueckfall auf den festen Standort),
dashboard.py (7 Anker: wetterPage -> wetterpage-2 + _wpg_standort() rein lesend aus acars_wetter.home(); neuer Block umweltOhneGewitter:
Kachel 'Gewitter-Hinweis' samt Ereignis-Zuordnung und CSS aus dem /umwelt-Anzeigeskript entfernt; /api/sdr/noise, Lage / und andere Seiten unveraendert),
/home/fmg/fullcheck.sh (nur DASH_SHA16/DASH_BYTES, damit es bei 100/100 bleibt; prueft nirgends auf Gewitter).
Unveraendert und per Hash-Guard geprueft: wetter_mos.py, acars_wetter.py, flugfunk.py, adsb_erweitert.py, database.py.
Aufruf: sudo python3 apply-wetter-feinschliff-umwelt.py --selftest && sudo python3 apply-wetter-feinschliff-umwelt.py
Optionen: --basis DIR, --fullcheck DATEI, --kein-neustart. Neustart nur prepper-dashboard; bei jedem Fehler Komplett-Rollback aller 3 Dateien + Neustart."""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True


KENNUNG = "wetter-feinschliff-umwelt"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SF_BOOT_MAX") or 240)
V_PAGE = "wetterpage-2"

DASH_ALT = ("306088c8ee08b4a9130b907e372f59f82d6e906404230337b73d7fbddaa4482b", 1604474)
DASH_NEU = ("b6b17b4c4877c81934fb45ad5db4c5cbc94c32215fd8f3fcd05be4a4ad4edcef", 1609226)
WP_ALT = ("33c81faaffb8e8ece37934a306d4b22967f58d7b3fd7943a082ea17da520a406", 22493)
WP_NEU = ("883f7a1f6851ed8b038ad657f3bd8e7413d51f2162dc2aa482fd75a752c2de93", 29714)
FC_ALT = ("97dd8e9dfbc944e40e0e3fb291afdc854ffe7b778357f8a4435de885600149a2", 99411)
FC_NEU = ("344cbfa577c63c49ad1886c3f343de928191b8861bbde7723927bb850aff0197", 99411)
FEST = {"wetter_mos.py": ("9e33bd7f3ddbef57181b14ff7d98fca3ff3c97395c0c04a3b40024b46888f574", 69954),
        "acars_wetter.py": ("36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724", None),
        "flugfunk.py": ("be2bb336a1f077886b8469c27bc262bbefd178878808cde80b21f6f57fa6cc63", None),
        "adsb_erweitert.py": ("5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6", None),
        "database.py": ("8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3", None)}
FC_ERSATZ = ((b'DASH_SHA16="${FC_DASH_SHA16:-306088c8ee08b4a9}"', b'DASH_SHA16="${FC_DASH_SHA16:-b6b17b4c4877c819}"'),
             (b'DASH_BYTES="${FC_DASH_BYTES:-1604474}"', b'DASH_BYTES="${FC_DASH_BYTES:-1609226}"'))
WPG_START, WPG_ENDE = b"# ===== wetterPage: /wetter", b"# ===== /wetterPage =====\n"
UOG_START, UOG_ENDE = b"# ===== umweltOhneGewitter:", b"# ===== /umweltOhneGewitter =====\n"
SEITEN = ["/", "/umwelt", "/adsb", "/wetter", "/api/wetter", "/api/lage_grund"]
VORHER = ["/", "/umwelt", "/adsb", "/wetter", "/api/wetter", "/api/lage_grund"]
START_ZEILE = "wetterMos aktiv"
GEWITTER_MARKEN = ("g.id='sdrnThunder'", "⚡ Gewitter")

WP_B64 = (
    "eNq1fVtz20jW2Lt+RQ8mFoARCF4lS6QoxePL2mNbnrG8O1vWsFgg0SRh4kIBoCiJUtU+JlV5SNVWJY+bVG3lq8rT5OVLHrbyMP4n",
    "8wvyE3JOX4AGCFn2zH5TuzLQl9OnT59ro/vw66/qyySuj7ywTsMLsrhKZ1HY3vqa1L6pkXHkeuG0S5bppLaPJVuapq1omtJ4uHCm",
    "lBj8BZ9rLbNLTqmXUlLnpcR4FjvhnDTbdrNltxqtvR5R23fJH2fxNfQgz593X78mIR3RkPzw2CLP/OW0/sz/+I8ptUiTfB9//Mdk",
    "GU4t0mm3yevn1+TRMpnSiecDrLT+Jxo78JSSJHXSlJymTuiOrizyMlpMALxPeVEUp8T3LqhJauT5u9ev6o9PT+vfnRIXMO2Ql854",
    "Rv2Q7OAYNRijdkrDJIp9L4EZGW8WqReFpNklr6nrOSFxfJ/GW5PYS6BfiAgl0J51oaGF7zH1oCyuvwjDvIY4yzQKnBS7wTPMYuTT",
    "0KWpaZMnTgoN5lEQsHaJINYwiBJ7RGM6ngEgwyRLoFNM6s7CE4S2t06WMfmeLV2NzdWJ3ZE38r0ondG5xZBNiBeSNL6q08sxXaQW",
    "WXnxJCWhR0nocGQASZu8pNDuhKbXFpnj49toltLLlFzA9J8tw3lAfRfWAlA0fvkXskvevXty+gfT3spo3Dmwd3cf7jdav/xMTmD5",
    "mnZzd7fRasPrU/LL/wb6Nq19EpCP/7DJCTR4jzwTkqfLOFrQ+rcUSB7awGdA3Cggw+FkmS5jOhwSL1ggfCcMI1hoWI5ka0uUfUii",
    "UD4DdWfyGTkCFtAbJ7Ik9QK6tfWnp29PX7w5IX2iqRypbT17++L08fPhKdR0dsk3ZK+x9eiPp2+fvjg9ffp2+PrFyfAxVLXtBsn+",
    "+5q89mAFYahRgjQg18tAcAlQfgT8FRAkJOcnWItE4Q4yBSYuDPHoyfAlG2J368XJydOT4aunz99CBY67r46LI4+oRw5JW8CmYZck",
    "EbANiBRnEhw749E3IVCW1n4EmQFYFzQOlqnvwdIrHLr1+tGfh6dPT07fvH2K5Gl1tk7fPTp58ubtu+G7P79Dgn3Z+mp5/2dPTxGA",
    "kQFQOqNoN+19c+vd++HJo9dPcaACR2hbW1sunZBhuAyMC7O7hQQAduYP+J83IRfES8hJFFIChPYSL8QFGVPjwiKjKPLNvDH+F1Ng",
    "rJC1z8onMPDEj5wUxtgqNZzgEMhdtpdMvBC41piYhPoJzWFw4SJP2T/Aot2tqtHEVBJELOx3GlXTEe2TNDYusrkB5/P5sVE1zTzr",
    "hoPPG1iTFJSqaAiKzkjgD+AQrfoI1iI+ncWgcsbsVaAFsjhM3BjbD10ndUAF1Y6I8YppxskS2IwrTwILmmll0DcIm9fnigzUnKpA",
    "c+aUHEwCYN6FD9oI9Bc0eEeDBeh3mEKPIaOIjnHzDlQ5B3dDjmBpLo02+eVnMCBta5dckqbV2W/twQMIlclkMZcUk4yuV/aGAIHE",
    "CKH4tAAxXIxqGTKBgzyK2hS063iWovTb5Eepbpluw+5AdeA2VEg2/gGywjJjoWRitshQwFozQ2SRaD6Mo1UCHc8GFvy/gnFENRAX",
    "pCBGtW+wdUahWN+a9pSmhsZRTTQTS88GbGxFYmKLuN44NQcZ2Dmqtr4ckcmKBI8jFkULzEs6htZMWmM+YqqZsAiFkmxt6fAx1BZA",
    "UOi+1kInoFoXRUX0CSKX+hoAarcY6hpfOc0imucWWsIrNGu24I8GyDt+oXY8AzvCIe2xyZfLq8TNKmDI/mOTGI4BdhwtQ9dIxzAm",
    "AwgE2ADBhUyLZ9DeC1NDpcZsGXiul14BIVj/uyoLUHFRGsDBd7U97JNmo6FoqaopoPcE0glKlmOFgtRgWgHkKzVJvQ52kM/pzikB",
    "j4/odQR+AQB5BkYOC6cxkATeNe22MKyEJFU1JxW+dTfQo2cCzABtArokVFEKWpFnfCFBgDYoBGnM7wP68e9IAGaZwei/RvejCmxK",
    "jFqngSQFfOHvbsO8D/IyFKoMOKoEMqmYK8qY7SwW4BEaBhAwRjEqyQXTA7IRzetWqHRRQOdnrQGTzTnKJoLMRTagKMO5V2QHTHsa",
    "rDNbYQ6maNRYT6e65xl4PcYlEBzeTTbsJQ7LwAw+CXEK6vYaMUZ2KztZ4EGXfaJvSNNm+vwbYiA2MFTDbijU8TONI62YWdBVkqCS",
    "LN0yT4InbmCFSY7AAWOyhbODHmJ6RwLp+5adG6mPf0Mj9WDHbk7QKil+oamRBySH+2lo+YsdU2An0M6ajfrO0sxNNs3ncCim4I83",
    "NAYbGcqPSNHFvG9e1fbuczgb4CgaAoG9i5d0o5mwbpK9Y2VxGdvDaKkxp1d93wlGrkMuu8TAmV0WwVtYkGu1AS5uuaSsx5oN8s03",
    "5EDhJ/BlAE80g6r5LBlK7kAxW8nhrG9VAGeZocU5i+mVXTM2t7Ou6noPmCv1eZ5ddfd1NnIXjPatdP5ElDZML1PDd8BO+xGGKX46",
    "DHJ3D9w7/cvcfF1xcIjxdknH8wl4eGQCcRFIgQwOzcz5KbgsvoN4IBqZBDupdBYAQfnI0VQ9ft9R7YgfqW8ou76DUnvQyN4jfG/u",
    "NypDATXUyeoxWNIe2HsTmPmDxCLZIxNiMQiI44kmEALl0RAew6lmyWGhxVPeIlJb/KgV5gMUKAtrbbeBFh5qDmEijRLmKdkB9HBB",
    "NLJDDEC0OUHEHN/cVBfQQlMis9Ls089jtwKRSlzFhSUtRQ/O2ImTodirmEXM1cUIosR/FtH/8P2pfqMj0+isCcLjIYQLfJVt6Njk",
    "j7lhrU/ozE+xdYnZqnzucsSYpFxHgtZMUq73i/TdZM0kPWsMJEfCS1N9aQ2KOvkceyVY0waZ3DelmRGDdQQXIObahjlyNniBM3ih",
    "iDMg6PNCnI0oAr807N28UbTRqCkbbSrsjBelNHH/p8SLFQ4Q/seIVRyqNdhoKfhprQEfZP4z0nsPhQX4Ii+MRCHjk6zY8dHXhuLz",
    "JYVoEh1NYCAmZED3vnhTKAxNQe9Bu5IalEts3t4jAgsn4dq7hHuZ9hn+ZXorcyjTpzCPIrqqyElNPpzNgsBIk6q9A7ZzBqE6xbhS",
    "7pvJ91yxqV2ybtew3l44iWS39/D+At6r9KUEaWNPfAC6BguDb6AAalbW2xD7OqZpJykIJca72gPXfhDY5MHz7oPXihq8m/yqssJh",
    "7wBl8Vo/GgOtsTpDSFj3+zdLfv3LX7Mdp2zDJDRCQW3Z7IErdg6ENQBVpjH+C5H/moL3wCUxc02ZLhO29TJvWSTfMJZbMLnWlHvd",
    "0QwEEPcc0JSgepNbFRAETRzcie0Wd77J3HfiwhY53+vI9skN2XDkU28kFKwzmtIEol9sQclzJ3ZXTkzJyuMM8672LXWC+pMfn9Rw",
    "F9jssZ1L4izHMwtc/DBkGvqHx7Xn4I1EMe4qR+AmvnlJcMOYSuSngINL+c6y2BBFbmP7JaCwH+FeOOA7b4HaIm/gCeQc5oVica86",
    "/7L9FPwvYQHTZR62GNk+feWuyOXGrogIDMsuL+ePQvRxzjdiYNkL+zCjyEX2KJRxNRBmezMbgQoOqaB1Lh1QHIaDAB8Zun+F27Xt",
    "9jCYXWtKJUZkWoXqHkdh6oUltxwNQXhlXPKuipetRHsJ/VxowF4lksMaMDscyyF4vME3dzRUF06cJisvnRkiUNfMoi1Z0WklzEtO",
    "J9xqTAflOUGnTZTPz7TzMYYP7GGI3z2ygC4TJlAvqkpAaw7ATO5cOWpD5pChawZq4kIIH6oJ7AIvJjeyabaZ+xlx1J0YSuGuwA6H",
    "4thdZBpgc8vDLPofTsBoypckD5zMMpFV6dhobOF2krlBeyeonBifCd++ge6GE5j8C0xFW/xsyJpzM8h7m59jvbkedhbe0AnTFcaT",
    "NJ7SUegluToWm+H5trj0F0oq+o4PdDtE/Xa4Q155F7SWfR8DR/W70zcnXOuqX/Hu02+ujEYlwkJp5Fu0LdnCFVqA7cu3MvWitJSB",
    "Kf8OwEiJ6JYVYK4qi4ZrEwAjV97ePctGR9jzVkEZsq0piV9TYzu0+NjOHztlDeXaCU1h7ZylnxpzqzAfGA2/4LGhxLe9HPOIb1wV",
    "IhQRjqoAsib4kZhBSqLK+lTIXBKdMf9sUPYe3M9zMtZaNFc2S9kEuhJ9KCgMWHQCMyo1oWJ9m7228LW4MCz6VwhcaN9hr+hSPj7F",
    "b54xMt5hkl75INxuXzD494DZ4yTRjrbAWl2tAyeeemG30ZuAhq9NnMDzr7rJFfB6UFt6Vs1ZLHxa4wVW4oRJLaGxN+mNnPF8yjz3",
    "7teNSfNhy+mNIz+Ku1/TFt2fNHoLx2XnDZqtxWUvcC5rK89NZ91mo/HgdsteLWqr2FmsXS+B2O+qO409t4d/argFD344rQG4ZRAm",
    "XdAefA+7OYnN3tRZdBsEgd5u/Xu2bUkMaCGgQxizuDTXGfhqiBBKU3AhW1YBtHnL8ZpDYLpm1Ei8a9q1H+7HNJCTO+g47dF+T1AN",
    "sCD4/2YD0ZGdib06X0cLZ+ylV9B9F2ogZnaheq1SrUlbB+1RbxTF4CXVwJPylgmnVka6DiMdDlUbRWkaBbyed+k2YeQk8j2XfN1u",
    "d5q7u72cEA1odIkTQDhiCChhSBLwqFKfZrSf+PSy5/jeNKx5QKukO6YhMAojtb0Lc8cGjJ5d/NPLadNEyrDXFfWms7S712iU2KCI",
    "/v6igAKxR67gwJpPJ2kXD1RAAyiVyHn8M90I/P95ThiY+X5GCEm7g4MDKFNXrlWFH4M34+9Ne7e3msGsawmsF+2C1sMZbhA4jYHz",
    "F+BChylDz47mazHP/T3QYmNVHuLpyDHaHat58NA66Fh2s2VKTHmfcoP2rsmhurGEOhm77Y67AbXV2bWau/tWs3kXWLVFR4CdKGCd",
    "XWd3E2z7wNrbx//dBTVvIIEmo3VRJspAmx3AYq9tNfeRBo0qsIUmbQF45GeA2+PdySYRdg+sZrthtTp7d6GrtuDERZYbeVNFrpv2",
    "QZk7Hm5wR1N0TQLH91WlsKkTZEs6XguE0mhRJaOc3VllIxd2VpCLRzLbVEF3CFpBJUlB62SQrv2ioKNUo+yoAs8EnPnmqvjss1Gl",
    "zLVhJmXytHezQYgdrhFMt1nQQhF4qRCwr7j6gNhjNQPfSul1vd4Q2OK8KsSTjdMgDSLUBcKKo7TI5LeseEr9UVGmRHm8pGFRhGWF",
    "s1xXLCxEvY7nJ/a199uXd6+onvbV2Y5H7i5tlsc6SpYBQLxaj5cxeAHdReQx1Vwk0aaGS2AMtPtAsZCyBRFr1kb7cZ/iB1ijuZfW",
    "UmdRm0E3H7sK+Spqwkpku10JQNTVoHRO44wPEak7O48o+JR0jQEnjNHVfv0v/0frVVoD4VDYTRqUoZ1FCxoOPgHz/2q8S+qMwBLm",
    "romiTHxnAUGbfOiVhF90dy32z2ytigmabQzmaoy2XbRsvcwGczOe801rr93pHPRATlJv7PiiD7CLGGG2/uRiS93mxGuxxHsbhrGN",
    "JYrnIVhVymZ35rkuDaVT00FBJ61MgQDoIy9bO056qQEYxVTIo/3WZE92TMM1qM3uMgRfv9ofqV7YO2QI1RZhPlFxevuVLlHn4e7u",
    "3kHJG6nwWtV13a1Us0XRU4Sp08iJlIZdZ5xCsFHh491uHdaZOB7hkdutre8U73wcexBXFN3z78A7NybLcIyRhmGuty6cmDzph0vf",
    "t96/7Ou85XtPt96/6K9ve1sQWa7hESNRG2QzoQbbLj1NoxjAYfj4AuTbeP/SvLnR17c6/APdbsdOOp4Z1FxzMLdbckxCk7GRmGv5",
    "kSiNgfxG0mcoHOt6N8m/R9XPtg+PNH1Qn1oZyuOs61rf1rv6thMserqlH+Kzn+LjET5O2aOGj+fLCF80XYOXr9sHPf32bDzo3Zoq",
    "WqFxYbnm2psYF32OzM0NPgGt6QT4x+Wvun5z4yUnzomxc2GaAhP917/8Ve/Jg3vLAGJ848K00+iZd0ldA7o28knpNuBl6YXBR66R",
    "WvnM9ENQgyEZ+06S9LWRS/Sd8Y6uHek7SLzU3NFh0aHFka4COR+PjHNzjQs67q/1Ny9h7tEchnoCQVUKL24ML8/i6JqG8DbBN7HB",
    "C6/JCF7V7SvZQW4Y8ffbs/MBLDS0lvMF3M+hREKCaahIzQLjmuMU9MVaX+drfW3aAWOUuvGTu25arVuzi0/wr3Hc7fKn45+Sb/5d",
    "3ezB0nwVZCTPxjeCs+bA9mk4TWeHrWO9AYjq5g6W7sAjPLQGKkYL37i0qBVk1L7c0YHAxmW/3zym3aCAvn9h+FlDH9cfnAH9mP3t",
    "GqwA3QAoYf/gyGr3a8+YWxCOUN/ywpDGnBJR//2Ls/ngWCdoSrBTL1t4YWfk2l97Gn48cWrzvsZXfw6rD4/Rjn50KGyQ5Asch/NG",
    "Vs5GxSIBt8gxsK5GwHg+yHg+UHleoTY2OmxmBWJ/Hk/iy7pWI6u9iGIgaQCExR3DfHq8PDSC+h4ExoAryL9rF3ACJxdkQVArJ4t3",
    "IUkCDbSjQsGsKBlQVZg5vhYWxTfSSxA3P7GuLTClsVM90LVfHCdELoFewOy6ycUR4OQjGtfHxf4SrescLcaaBhtUgKlAcN6EVWac",
    "MgN9Y416W8j685ubr+YQHJrrUR9kTmfn75nUgZCCPALjsf1haAvNJhM0erLtG/5ae4ybObjRDNji4s/tbBMW1TeqMdNCMRfAZHdm",
    "QWEYUCfI37OdfmGmLODWjv7f3/7Tf87PvrKbHQVFxiId7ejJj09InbylE4pnpGqv2BksqdB2RjlJcNrz7W0+6fKYEHFJ+s5tD9wv",
    "QU/GX3MbN2Y4h/3y82MOsMAzHBXZn39IkRCAPoyuRFbjJrIkzw68J+B2zGCWXwlFxnpEwHBkRpcpFSjIVhyNGV97Zb0ZgcvTEoid",
    "4Dcx9vFrSpMF9WDZYqSnoC5Dz85BIa+4qz6nlrtymRG2vLTvrmzmft/cnA2sBLiJ85KXCoVprpM+yANjJkrwo92PThyyaxuw3CyS",
    "YSvOcAVH18CRvH6j5x1mMHrezg5n11XfS8+8gTXur6DugvpH/bbUlVlJS9WVyQ4Oj1Re2VAdAplX9ow6Lk4TSC6wQbILAEBt4zRd",
    "TpDKomhHNxk0a2wBlNA9NvSRl0C9MDis0LQT3wPzC3pnzzS5omacjApHL808MXuMpqtRn5F0NfJ6sumPju+OIFJxay9ATV4S48dv",
    "X5i6tRodIyElaqGxGmE3qyE4ivMSFCb8TgpnNiwA/b4MjouNWJnZlU2gj095ExBYPlkO/6jfySgsCtoKgc0uIsUPw7JrQ2xVnSXU",
    "8Bm6ieQa5yoxGZukkk3cJOMSKDtk8czRYRrD/2dH75zpYR3+xefs4bVzmT97YfbMhIO/1aG/3pOs9AFY6cNhNlDvg2Sly76bnH0Y",
    "9FKUDzakK6T10l5ROgd0c4HnxXjIIFOq0FztoigIpS6EmsC5FGv0c7nGCytqoAIEW0h+yN9yCecqQozBp3rLplDn1MvkPq0Ue75Q",
    "f4piEPcE780p0p9LO3AiOBb6vAmLuVt7hzeS8i66lZrS3s5Uq7LCIyznUlDPbfy4y3yqlVnpdiKbSA15botviEBDjmN214FzleqS",
    "4gBzGGBOr7gKRy9JfF3W5VggHzY/EZ9paX1Hls2jOB6OOY23t0uFfdkRNQEW2lzc1FYZTFNY3JUdz1RtzXvEM77AD4Ruxhp562SZ",
    "MAUTZh9J0VlhjwzPvBzdRnBldaYps/lS1w2HeAY6m3E24Yx3Mgo0JAUksudhAdsfTp4LjKGCt55972StU2e5WIbzNAPNOr0TpZI6",
    "WaPN4eY0RM3H++EpHKmIZA3Xl9nk8G7FMBnSGcyO8VPSPxsgLwFdYHzgHHcYcFzMxF4sk5mhn4gKgU7ejqMT6CYHkODHUYpnQvkR",
    "6g1Ap6UGAuBmvxJgL7wACQFJQI7KXqSGk9BfyAqyw+FmLc8aA9tNc24VYNm5jCEeiKHpNZBKLkIG8VtsQH79j/9BILrZQYUpb3PZ",
    "HyIvNDivmpnU4ekeiipArkQ6HFEnkKsQgWwkEVilkCnyGFelaLSTSDXaMUeRReQRGG7bcxETbjxDUQYKcghGR1JzRxSXF5ozT2GV",
    "yw0lCGaY5ExjMdPDEShLmCnnO/4VmWlsZbaC7z5AMKrqkVUynAdCLuZBfSaEl1W5rPiXn7nQQ+wHrAdBsL+cYizMbg6rnM1PoF64",
    "fkvQNO0jFOkZHCvPMJj0TnbUNqo+6Mp1y1yLzBtYMQVMh3szBMSuPhh7ZGZy/Xl9DUvJjrCypSzZy+trsYrb2x8OW8xoMiMDJCyo",
    "cH0H4tfra7Cjtn/hm/kWAi8rbCTI43JA7jzoU3cX4miF5kNUoltxOMrMA16/YtBGR2whd4S12TG4odneRhMCyhu3JfgLsyfHm0gX",
    "XPOsoYIq834gLpoFUI2uuWmxrQ9oahai73lLiaMq45W//nciQyM8rPapqOX10k89cdc7C1a46xTTqRfQIdLgGMKlQoGlj3zdLLr+",
    "SjjHlEFGVGCFCqcglLGAcOGKbv+r/tmZ0DHssH0LBMwSgAfWmf5H3FmkZBvvS8Ks4REUKLttCM3xlG5AwGkhD0FysB+2otjvO5om",
    "aQzKBds9ZG2aLdEIBHAw6G0VVcurjXDgHHzLV6ACzpqD7W3xIEKt0MwjkiJvnxd8QYgPOOOhM2hKH5zBagzQTedESGgf4i3lNEPR",
    "kU3oJxxZuaTCVX2JNwCzN7xAZmdvjzBYLnm9RX82gDkEh9l4vSD3ZxN6FlT7s1x40Et1QYtWOGFfZ26sW5KDCleXXWHMotWyu1vy",
    "uYqObbYZIFS6UiK3croVcKFnftzvuOxFQgipHeHBzY9/Yzdcc/TvdDcvbXa2T5nr7/Cp3y957ggWTRdzNuQnY+1N77oFBqLYHFMZ",
    "6DvZ4mLYaaVVIkvYjnxfUz42dBaXoEMqbzQ/Wn7822ZKCHYpDFSn+4lcEBLraod/3r5P/f3LfyN/oAHQJQEOJN/H0TSMElqt/t6c",
    "gopEP6ik/MAmLxOu9tgjqAdA14nnx7iPxHagy+qPGTgRdnIbx7QBC0akZTN/k0osqaRrVSXNsq2Ga3RLwGqgccRHtI0iHJ5P+teg",
    "Wba38a89j8KJBwtwnauS+QR1CNsykZVdsObzib1gG+sphhPIJmznaAKOzHKClhFYBYmAHZ/xhSc/cE2I3bGlUIxAlOxZoH8sYMlS",
    "7jBZBMN77mCgQeRhPQOVLEBxu0KI+a5ETJfggLAcJsq4Yd5aOmcSkNjKltLQhopsxmBNBJA7BOCouH/GDqipKukTXItXMiXf+oJJ",
    "+DVNvqk1lZ8RfK4kuI+IrAMFGC3HcSqZ50x/ReMw5RuXjL/qz+IoTOse6MEkNaZm3vJ7vCWER8oN1gTXC/iXdxK7qTdMhfAtuCoQ",
    "TwEtOom5ohB+hck3Zwe9jYFkhSqxnWzmaV8QwrpTeP8nSuzEq710fG8UA0hc4CrZfcvckRqIcL7L6ho+Xk+yfHYvqdI34V7M73JO",
    "4mkf4XgTihEA+zJ4x4YnZ5V4aotdhpxPCpu+TqwdHXpSv/Jv6/rOa8y1wU/b8UeQj2ajYQE4IZX4BQ4gPoDede8om6zc03sX08mE",
    "xvihkOoWSsxzL629ddheLjDwzEuHMbxloXte9A0OlO0iCA5Hn+lbXBLena2O0pe9W22z0J5FJ3M7HNILtN8NS5fpjPT8ESMIS892",
    "7+K4L9eJeTyjqz6ISBS7m5FfHG/4Z3E/jkH/MeEZXZ3FQsEMzLX61l+jf9KV79yr9btng9seDMQjSFkJGkPtavuiOvPTNrwvrkcy",
    "n4qzavaK4suUR1YCYpXQVHW9Mp3vwDydQ8RJTNSRE532ASuoOHMGOVlG0Hx0OAUcRfNR7qtB6dlogLvTirNmjDCuQzadcpetyvtS",
    "XP8NJ8mZp95FtX/EqoAFwJNaeAn67jt6HV+vPdzfznymO+rR4FyqFsjcdNEiRrlsj0gpOWoc6zvcnQyV4nxbotJVA9a9yzu73UoK",
    "/pkUM1zOxcwBF+ODNH/k438lfNHzXfcpcjXfxQmZzsisUAdEAVpj/q1tsBTpNUZrr5zlhAst/5TUFXbHkIYjNyHCr8w/dQmjyTuD",
    "qSDhMmaZZcSHFp5q6xDFeBrb3GVDd/jmprNrCp/Y4jevmNkgxhEzq6wxvA/HQ1iV4ezmpm3vZgStz0y9MDbnakxwYJNf/peEIBYC",
    "N2DGNzctBYBFOMM4I4EZex06o5ubXaaLngousdQdZKQ6by6ZaAgTaUGPEiEEXYEgPtC2m9lxQfEhlpZpaPb4Z8HRMk3BlKVXC1DQ",
    "/EXL1HcKz+w8yuIthalpRwXbdb0ELTeeQ8U1GhLe+ajKpKlAXidT1OrFbYyCSzGLornBRdtN+m40XgYgJqik4qtT6tNxGsWPfJj5",
    "16vFj7GjHvYC16KoRvNPFUyNugk6kI7rPsWPVyzTUUhjQ0+j6dQHllZO2vBt8XTmJXho5lEKXgzMkBo6/74PI7FTAbwFHgw4bnYb",
    "PTx+Uzhwk2QHbix2Jidh3pA3uTLev8Dtj+zgze2t1LqjfM4w8lOf4uO3Vy9cQxc05B7UyBxVTGXse+O5bsXYzix+qU8Nz7UmeGwG",
    "h6F3DgNhKzMyVPhKbFbUZp/oMcNef2K4GeqXZqGqyll4BJrBm1KRNSn4+K9TTDWRuR4KjjG7J2jwgz1fyfMMvSd9t4fo6yv8iDJv",
    "Wq4trkmYshzCv3krK29l5eAIz9tZeTsrB9U072TlHaHKkk+Rnn+8Z6RJzIR5Po/5McK+Lh1owy17z+grFDKeiYgq+tRQb8DfNK0E",
    "2tiF6ytMvcL40fa2UpNepmZUwKdYybYoo/N7BvyBTy06N6PzArAkEg7CsW6w/WTxihuweLH/mP3tiuv94utuj0txIVRwXLxGtZ5Q",
    "5BtduSKlW+sxrkNXD6MaXjOl+q1ppxBt52ff8uMlsY1pARF2uQ3nGxeJI/kj4yhszTlWEfLimTImMwbnvTEGT3EAcaOq8lZePGdp",
    "Ugq675g8QtMIdg5tEg2zTAW1l1Ec0zkmwgrZjVfU0TWp7OV2AfT7+K9gqFJbl9EJZ5HgXkUAypSvWmAGRYZkmEk0ya9/+R/oeW0Q",
    "vs6mDOQPaDqL3K7+/ZvTd7pVXgwLP/HTOOmudTFA7R0YDFhnvBPkjdkX8jquCtjJP4tt2RpXVV29qd9aeMGoi+cN/1nrulYWltGq",
    "9QXEaplBq0AuDpsRYxjNzWNdEG6KJdc4iaLu0iu5ieHR/gI82mbQLi7b5jDAoKh+mcb2PwX7RegJw0B9yfbKMVDqqyOBfkK3Ui+a",
    "oC20VrgBDSGNwcTV2mtgOghmDp6YQoJ7W7cm/AUjzo6siqOs/FI9LuGQbS8CD+DKVaQxwDR22M52l8EiMVy8O+relYGMhgnmkXOS",
    "sef12Z26+66DIngNZ6epd/qTPG3KYR2vIx7+9FNdU5KpHH5Vq4lyfJI3+4d4j2uI90nxwEJYNZ+UXUSMDd6imI5PvevHrmuq1/02",
    "UlGmOTrbiAs7LVtAkpX6aaHwiBVOsfA3p3rhDMOy/xqhc9HXACabTulq7MsoWPi4tuWcwO4ynGM22tfRyPNp7ZkXJ2ntCU28aYjJ",
    "Bkh9Gayozy/+1x03GaGvm21mnjgX3pSpEfPe+7LyA71++BWIA3quZJYG/tEh/gUrE077mkvByUStdXQIqs0h4xkKQdrXWMpj7Ujf",
    "uHys84YYCfa1C4+uMEuGRsRFAbF50XfphTem/E6LhblCPcevJeDv0X7TAs/fC5aBfK8ehW0IHYkvV+AbvPz492TlYOJLCMBYnU52",
    "CF7b3IHWdT4HVJ9HP4XIogSrZZ5baEJqNajBQlw3cbue7GyODN0V10xcUBTHVVeLvlaCqyk4cpeeO/HgKWgMxbJgcHyZX1+MAVbn",
    "Wt73h8z5LwNmRlNuRebRqnATKyhZnA1eB5LjYFSg3dcHL2KSlewzb8qTu8zA9LVm8TTpnWcm7zys6H/8u5ui5RUtPmceJZxaJZxa",
    "d+BU/V303xKzdgmz9h2YVX+y+LfErFPCrHMXZlX7sb8fMVYBoiZuc/C4uuwlST5Fky2EqWw3VZHiVhabfSe0AtMHoBxQ7enVSp84",
    "CaEbSvNenckho555kKBqEb4cV/bcO8G7Qh//MR05mAUxMUvY4OeU7K47DgSehT1kO2zDoTSqH5IhiyHQIzFy4/IMUyeE4BvDyLB6",
    "4Lh6Afke3RNAwB8lKe7hZ0ZBTOm7UzsB8qbcDjZN/Godi5KMeLymMchyJfsT9j1AjM1TzDQfHjxsPnwILo/Nk1Ow9ID9Ysq9tUhV",
    "2yXaCb1cJrV3z7Mktc0mPMlMs/BqkVIu3C5p2ViapXLtkv19bAUPPEHGXuPWqsy9hf99cuxWYexW5dh7hbGarc8c7JXzOI7ARNXe",
    "/bnZaWZDPqwao2nvFgZpf+YYIIx+NF3SDHq7MJ92xVhN+6A01GeO9chPs2EO7l2yXbtRGKbT+NxxXjqLZZoP1akAfnBQgt5sYBqH",
    "S21wK9JDWyJhZXV+bwtWtSE0gBeW8uX4nsiQqSbR5GktmMeRspQ1UGliWiueVnQNzT3MC5pBgfpbrF9rTbb2zRb+bWuAp++pwFg+",
    "IdEb07Q91BjEyzzRqZr0J/9urmaf8T3zPrAHHKzW2dWwRw6+AIXnxyt17ZQxYqVqNt9PYoLUKib/VAjne6BfiqQWK8jzp7fKa3iX",
    "WmEpWHO5rhayItPs3mIuEMYObckOAmeMqQCFDdwEzrxCpcYdyWBZe5xGIfVpljjc99pslu3PneWj3zxDFpAUlsVr3zE9vl7t8oI1",
    "1d4FbLMEQaydcbaZcJUzVqGTNpdyjh0BFYUuDtBDTUokksNgltxispe8vJz2hacSYwldmMgpGXmkhORpcrI8ORkBHCVjTzm5D5sl",
    "NsoE5ixLKMOArW+LxR1ZzIZf4OVVJXDUDiEEOTo5rOM/GpLuEpc6s8LCKzqC8AhI0TRz83xbmM/CHkfLMMXN7IKLpzN8OwwlOU2Q",
    "1AXXB4XB1fLK4TWZRWyxVcpehLEALAG63+yfNv+ng//c/QEEa+WmocbyROZfAfB9Y9cNC4t7ZWpmJEEJhtLCInOVPJr4XQao4k/5",
    "XNiMF8Ih0jfuEuvInYK4mry8qDGqNsRPjzwRNxopxO8EZBL8Kwu/RIkxQbicJTM1b51ZQMMCXut1CRNt/aBEZ9mU3+6p7Vu1tlnu",
    "lJ8UVZeRn/5VS+744l7stOTnffGcbzUqeh7X6nnPwq+j5PCKyaRyWBXJqMTvoRzIHMtN/C0UMNboBWACU7PA8ph0SqQJHeQ5Tpmq",
    "kemouAXjQBsNNX1zk72K9M0tq5HnArZksis5TAFFpkkV6IVJs7GLM9ptoVZutvFvu5HNo4Q5y3Fa0R2UwV2D3Y1iBRXFLxPIsXne",
    "VQaS/dYMg3XeYH47pkvs5rkSUY5R9LsSxjn+wIMm7kJrrIDn3uvKnyQoXpzBJixFXZenEuVqkOVnU/R0lugRDAabxHnDHNzytk5r",
    "wyDkun7eYgq+JQzdXRxUZCBMRey0CkqeYzI4yxDB47cqjUW6QbZchRyIbNmKOQihSTP7kaONtjhyKcPaXYysdZnAZFn+LHK+JXJH",
    "IlHAOfj0j01U/JyDVfyRi4foO/9+MAeNW0Gt9icW6/4Fv2UJsFuKvT5nANtfuFhtZbWyfJB8pdrlpWrleWQ/nRWSr157M/9dv5SR",
    "7rzNkAm8y89ZpDu8xxKFm/+UddrL1qnze9cJZlfhVnXuX6jPEhVUzM08VSgfY/f34nw2qEB59/NQFthKzcdBPPzNGAGXjPvam5ca",
    "PjBy9LU8pqqWBYnxwy/C+E9FIu7/M1BGm9Bf57/4Ayr29tM4738RzjAI/4oxUo0Svwv2ZTZJJnjGq1t4kpNvyLHTRMIWOXtfThGW",
    "R5LdJKmkVTr6pJDsFWjBwXwuxwkPrPL7wpe6OuwXq9RgBH+joWUW8nrLfT+Se8UkmuM2Zje7ayBO/e8oB/vV33q0qn+k0uI/dom/",
    "cYluaj3/bcvCj1Ra+U9SWoQ5/ez42luMIyYYKliZA47lahDBflxGJkHd2vImRO6qMsIOh4HjhcOhxmOIRYy/+JTvc5pb/x+aoLPZ",)
WP_ALT_B64 = (
    "eNq1fFtv40h28Lt+RQ0bY5IjitbNbluy5PT0JdPT3e5J28ksxmsIpFiS2OJFTZYsW7KBPH4f8D18QIDkcRNgkQB5mrwkeVjkYfqf",
    "7C/IT8g5deFNcnfvbrYxI5N1OXXq3E+xqh59tb9Mk33Xj/ZpdE0Wt2wWR53aI9L4pkHGsedH0x5ZsknjCEtqmqatKGM0GS2cKSWG",
    "eMHnRsvskXPqM0r2RSkxXiRONCetjt1q2+1m+9AkDfLdxZvX+0/Pz/e/PyceNOqSV854RoOI1Em302m8+W7dOKdRGieBnwIw4+2C",
    "+XFEWj3yhnq+ExEnCGhSmyR+Cv0i8mSZptCed6GRhe8J9aEs2X8ZRXkNcZYsDh2G3eA5nVI3oJFHmWmTZw6DBvM4DHm7lMhJhnFq",
    "uzSh4xkAMkyypPBG9p2FL+do186WCfmBU61xzpzIcxLP9d3Aj9mMzi2ObEr8iLDkdp/ejOmCWWTlJxNGIp+SyBHIAJI2eUWh3Rll",
    "a4vM8fFdPGP0hpFrmP6LZTQPaeAtoymgaPzyL+SAXFw8O/9L067xceOEke6xfXDw+KjZ/uVncmaRVstuHRw02x14fU5++Q+gb8s6",
    "IiH5+DubnEGDn5BdEXm+TOIF3f+WAskjG1gMxI1DMhpNlmyZ0NGI+OEC4TtRFDMH2ZHWarLsfRpH6hmoO1PPKTZMmT9OVQnzQ1qr",
    "/c3zd+cv356RAdGKwqPVXrx7ef70u9E51HQPyDfksFl78tfn756/PD9//m705uXZ6ClUdewmyf49Im984CAM5aZIA7JehlJKgPIu",
    "yFdIkJBCnoAXaUE6yNQPWGmIJ89Gr/gQB7WXZ2fPz0avn3/3Dipw3KPiuDiyS31yQjoSNo16JI1BbHwmhQTHzmT0bQSUpY0fKZBh",
    "QK5pEi5Z4APrCxJae/PkV6Pz52fnb989R/K0u7Xziydnz96+uxhd/OoCCfaH8Ver1WoenZBRtAyNa7NXQ8RBDMUD/vMn5Jr4KTmL",
    "I0qAQH7qR0jIMTWuLeLGcWDmjfFfQkEgIt4+K58AZpMgdhiMUas0nOAQKBW2n078CKTNmJiEBinNYQilIM/5HxCtXm3XaHIqKSIW",
    "DbrNXdOR7VOWGNfZ3EBixfz4qJpmXvaiqy8bWFMUVCZkBAbKSOEHcIhXAwRrkYDOEjAVY/4q0QIdGqVegu1HnsMcMB2NITFec4s2",
    "WYJ4CKNH2haZ0gkIIkgG2AmELepzAwTmqWj4cqFSkkdCELpFAFYE7A40uKDhgiYOTKHPkSmIvHF3ASZYgLsjQ2DNjdEhv/z81CId",
    "64DckJbVPWofwgMog8l1KJdwk7jrlb0l+CDpUpg/LfgcF2O37JsgQT5FKwhWcTxjqLU2+VGZSW6TsDtQHaQNDYmNP0BWYDMWKiHm",
    "TIYC3po7EIvE81ESr1LoeHllwf87BEdWA3FBCxI01wbnMyrF5t60p5QZmkA11UwsvbziYxc0JrGI54+ZeZWBnaNJGqgRua4o8Dhi",
    "WbXALbAxtObamogRmWYCE0olGW/p6CnUlkBQ6L7RIiekWg9VRfYJY48GGgDqtDnqmuCcZhHN90ot4RWatdrwowHyTlCqHc/A/gtI",
    "h3zy1fJd6maVMOT/+CRGY4CdxMvIM9gYxuQAgQBbIISSackM2vsRM4rUmC1D3/PZLRCC93+osgQVmdIECX6o7cmAtJrNgpXaNQUn",
    "4NrpRxIrVKQmtwqgX8wk+/vgv8ScHpwSyLhL1zH4cwDyApwTFk4TIAm8a9p9aVgFSZlqQSp8622hRy8lmCt0GhhK0IJR0MoyE0gN",
    "ArTBICgn/DmgH3+LBOAeFZz1GwwbdoFlxGh0m0hSwBd+D5rm5yAvI2nKQKIqINMdc0Uds53FAiI5wwACJqhGFb3gdkA1onndCo0u",
    "Kuj8sn3FdXOOuokgc5UNKepwHs3YIbeeBu/MOSzAlJ0a7+ns7nkJ0YpxAwSHd5MPe4PDcjBXn4Q4BXO7RoxR3KrBEUS+1VjmG9Ky",
    "uT3/hhiIDQzVtJsF6gSZxVFezCzZKkVQRZZeVSYhgjawwiRDCJy4buHsoIec3lAi/Tm2Cyf18TfopL6u260JeqVCPGdq5GuSw/00",
    "tPzFTiiIE1hnzUZ7Z2nmtpjmcziRUwjGWxaDjwzlQ1IODT83r93+7kskG+AULAQCu0iWdKuZ9G5KvJMCc7nYw2jMmNPbQeCErueQ",
    "mx4xcGY3ZfAWFuRW7QqZWy2p2rFWk3zzDTkuyBPEMoAnusGi+6w4ShFAcV8p4GzuiwAuM0eLc5bTq4ZmfG6XvWLIfMVDqS+L7HZ3",
    "32Qj98Bp38vgD5K9kROxFdKRJpA1Rn5qZSGhDAJVOJjHfw9kkHVSTG4hKPz+HJIhHvIV08odsU8pYvEUmRVGktR57NFWLTzh4uY8",
    "4GyL6KXcUlFcBLic7IiekWXOIt7JB7/MoGHbebtkM7gNVeO1NB5K4GMnf+xqFTfg2SllQGxnGYCwWiX8YDRMEflQMnks1qUy+R2x",
    "G8bbFJOmKt+9LxOPjRbPCz6ZD99Tg2ezaEHZ5j57beNrmZJcjAoEKLXv8leUsqfnmPQmyOiTlN0GlPjeQArQDzD20zTVhjU39m43",
    "oZNM/ajX7E/iiDUmTugHt730FmQpbCx9qwFWIKANUWClTpQ2IOz3J33XGc+nPNzqPWpOWo/bTn8cB3HSe0Tb9GjS7C8cj6/1tNqL",
    "mz64l8bK99isB5HQ1/c1e7VorBJnsfH8FMzpbW+a+F4ffxoYywUOow0AtwyjtAe2QgRDrUli9qfOotckCPS+9hfc/4En8iMJ/bjZ",
    "XNyYmwz8bohgwilkl22rBNq8F3jN48Vkw6mR+uBm7MdHCQ3V5I67Tsc96kuqARYE/281ER177CQeQNgUadOi7eOO23fjxKNJI3E8",
    "f5kKmmQE6nICIcCGGzMWh6JedOm1AH4aB75HHnU6XUjP+/l0m9DoBtFEOHIIKOHzIJDQsIBmFJ4E9KbvBP40akDWHKa9MY1AHDhB",
    "7QOYITbgVOvhTz+nQAvnz19X1J/OWO+w2awwu4z+0aKEArFdT8pZI6AT1sN1M2gApQo5X2R1bhCP5zlhYOZHGSEU7Y6Pj6GsyJ/2",
    "Lvw4vJl4b9kH/dUMZt1IF+C6e2BbcYZbBGYJyPfCAWVjHD07nm/kPI8OwZaMi1KfTF3H6HSt1vFj67hr2ZDkKExFn2qDzoEpoHqJ",
    "gjoZe52utwW13T2wWgdHVqv1ENhii64EOymAdQ6cg22wnWPr8Aj/ewhq3kABTd1NWfKrQFtdwOKwY7WOkAbNXWBLTToSsBtkgDvj",
    "g8k2EQ6OrVanabW7hw+hW2whiIsi5/rTgva27OOqdDzeko6W7JqGThAUVX9b81VLOt5IhFi82KWjQtx5ZTNXdl6Qq0c62zY0Dyha",
    "yfAoRetmkNZBWdFRq1F3igrPFRy8W8KK6nPER1U614GZVMnTOcgGIXa0QTC9VskKxRCUToJ4JcyHE92uZhChFHqtN1sKW57XtnrK",
    "3knMymJ9z4unNHDLWiTLIaKNykqrKpzlZgcrPcocP0jttf/HM/SwbJCOivMbu94BbVXHGqbLECDebsbLBLx7bxH73BiXibJt01IY",
    "A/050CiinAWSSx30GJ8z9QDLnfuswZxFYwbdAuwqNaps+3Yi2+spALKuAaVzmmSSh0g92NmlEMtRYAGgErGe9vu//0+tv9P+y0DB",
    "btGwCu0yhpzk6hMw/0sTXZjjgu/LQ46C+QicBWRH6qFfUXfZ3bP4n9mmqBjoqPH7SYPTtoe+rJ95XeG4c7lpH3a63eM+aAak6k4g",
    "+4C4yBFmm08yW1kzJ9lIFh9uucIOlhRiDSmqSht7M9/zaKSClS6qNmlnJgNAD/2Md4L0Suc5xYqQ3aP25FB1ZNEGDGVvCbkn2x2B",
    "7GbsAzqEhorwKKg8vaOdQVD38cHB4XEl/tgRjRb5erDTsJZVr6BM3WZOJBb1nDHzr+mOqO6+drLP1XGInzFrte8LUfc48SEjKIfd",
    "30PUbUyW0RhzBMPc1K6dhDwbRMsgsH56NdBFy5983frp5WBz369BhraBR8zobNDNlBpARyc4Z3EC4DANewn6bfz0yry70zf3OvyB",
    "bvdjh41nBjU3Asx9TY1JaDo2UnMjs5JzlgD5jXTAUTjV9V5qZusb+5d7J0NNv9qfWhnK46zrRt/Te/qeEy76uqWf4HPA8HGIj1P+",
    "qOHjh2WML5quwcujznFfv78cX/XvzSJakXFteebGnxjXA4HM3R0+Aa3pBOTHE6+6fnfnp2fOmVG/Nk2Jif77v/07va++7CxDyI2N",
    "a9Nm8Qv/hnoGdG3mk9JtwMvSS4O7nsGsfGb6CZjBiIwDJ00HmusRvT6u69pQryPxmFnXgenQYqgXgXwYu8YHc4MMHQ82+ttXMPd4",
    "DkM9g2SJwYuXwMuLJF7TCN4m+Ma/srq38Jq6QJUPV8BEeFJzAbw+QIlqBSgWBwyujSDDOUDigKfUT/lvz+AF6COhhP/p6eVJr33I",
    "iiE6p4HlRxFNBOrx4KeXl/OrU52gncVO/Ywq0ggrwqx9jeCHqMZ8oAnSzIE08BjX9eGJNNCKaDiOIFxWzkfFIgm3TE4HsvaQC0SY",
    "CURYFIiM+3ofG520soIpBfNBCXVhArKu3cxqr+MEGBrWdb7EnE9PlEdGuH8I2SDgCsrh2SWcIOYDQZHUysniXyuSQANtWCqYlcUG",
    "qkozx9cSUwKD3YAsBqm1tsDPJM7ugdZBeRyorhvQC6RFN4WsApx8RGN9Wu6v0FrnaKGA1A0+qASzA8F5C7jMJWUGymi5/RoQ+Kv5",
    "3d1Xc8iVzI07AKHV+a4DLrYg5CDQIHh8VQ7aQrPJBD2CavtWvDae4goGfnEGbJH5cztbKETbhjpuWqhEEpjqzt0LDAO6hvI9qw9K",
    "M+X5pzb879/8v/+ffznkW0lKWs4Df2347MdnZJ+8oxOKK8yN13wFW2l73c1JgtOe7+2JSVfHhARE0Xdu+xCbSHpy+ZrbuBohJOyX",
    "n58KgCWZEaio/h+WNAioggD04XQlqnpNfabIU4f3FHzyDGb5lbTovEcMAkdmdMmoREG1EmjMBO8L/OYErk5LInYWj2diM8mUpgvq",
    "A9sSpKekLkfPzkGhrHirgaCWt/K4h7J8NvBWNo9N7+4ur6wUpEnIks/sgEZTNjM36QD0gQsTJcCZxo9OEvHNKsBuHuZzjnNcIQo0",
    "cCR/0Oz7JxmMvl+vC3FdDXx26V9Z48EK6q5pMBx0lK3MStpFW5nWcXik8sqG6gjIvLJn1PFwmkByiQ2SXQIAahvnbDlBKsuium5y",
    "aNbYAiiRd2rorp9CvfS8vNC008AH3wR259A0haHmkowGR6/MPDX7nKYrd8BJunL9vmr6oxN4LoTxXuMlmMkbYvz47UtTt1buKRJS",
    "oRYZKxe7WU0pUUKWoDAVO3GEsGEB2PdleFpuxMvMnmoCfQIqmoDCiskK+MNBN6OwLOgUCGz2ECnxKZFvluJcdZZQI2bopUpqnNvU",
    "5GLClJh4aSYlUHbCg/3hCUvg/9nwwpme7MNffM4e3jg3+bMfZc9cOcTbPvTX+0qU3oMovT/JBuq/V6J0M/DSy/dXfYb6wYf0pLbe",
    "2CtK54BurvCiGGhGM6MKzYtdCgaiUBdBTejcSB79XK3xox01UAGKLTU/Em+5hgsTIccQU73nU9gX1Mv0nu1Ue8Gov4kTUPcUN+oV",
    "tD/XdpBECCz0eQuYedC4wH1YeRfdYqbyt7OiV1mBs1LB02rwwcaPlei5v1qZO2MyFBNlIT/YH8YjzMmAhgLHbKeIkKpivIYDzGGA",
    "Ob0VJhyjJNxRE87WuhoL9MMW+wkyK63XVdk8TpLRWNB4b69SOFAd0RJgoS3Urdgqg2lKj7uyk1nRWoseyUww+Gtpm7FG7dlZptzA",
    "RCP1ZQCDFf7I8czLB4MWxvQ6t5TZfKnnRSP8gpzNOJtwJjsZBZqKAgrZD1EJ2786+05iDBWi9ewHJ2vNnOViGc1ZBpp3upClijpZ",
    "o+3h5jRCyyf6vYwmsTJEqkbYy2xyuDNllI7oDGbH5SkdXF6hLAFdYHyQHG8UClzM1F4s05mhn8kKiU7eTqATAnwOIMUvbnTiYDV+",
    "gN4CdF5pIAFu96sA9iNI2FPQBJSo7EVZOAX9paogdQE3a3nZvLI9lkurBOsCLUAYxjOHsjWQSjEhg/gtNiC//7//RyK63aEIU+2F",
    "s99DwmwIWTUzrcP9WBRNgOIEG7nUCRUXYtCNNAavFHFDniBXyk47jYtOOxEo8nQ1Bsdt+x5iIpxnJMvAQI7A6Shq1mVxldFCeEpc",
    "rjZUILhjUjNN5ExPXDCWMFMhd+gklyLSLsxWyt17ykp2ZJWO5qHUi3m4P5PKy6s8XvzLz0LpQe6gzYtgORVKnOluUbqdsZOko2sv",
    "aEu6sgFCUtHBaeEZgKkIpV5sU7QJPcW7LLzIIoIVN8J0dDhDQHzziHFIZqawoes1sBNCz0Cws+Iz12vJyb299ydt7ji5owEylsy4",
    "Xoccdr0GX2oH14GZ59iirJRpS5oyIHme+BXT7yReoQuRlRhanLiZi8ANbByaO+TMrEuPUzeEs9nbQzcCBhzzdvHCfcrpNtKl8Dxr",
    "WECVR0CQG33gsTkCw78IGz3wqXiVEV/jyGp00IJZfPkAoJmlJH3eLqRbO9Oav/snojIo3M/9qeTmzTJgvtwIn+U0IsJK6NQP6QjJ",
    "dApZVanA0t1AN8sZQiHr4zYjoztIy47YIVIpg4z0ytnB68HlpTRFfMNxG/TQkoCvrEv9r3F1jpI93JQKs4ZHsLN8Syc0P2g2SUiA",
    "suQxKBj2w1YU+31PWcoSsEHY7jFv02rLRqCnV1f9WtkCvd7KGj5ACPoaLMVl62pvTz7IjCwy88SlLP4fSiEjpBFCNjFmNFWozmE1",
    "rzCaF0RI6QDSssKX/nK8m9JPxLuKpTKifYXbLLM33KVnZ29PMKeuBMflsDeEOYQn2Xj9MA97U3oZ7g57hX5hMOuBsd0Rqz3Kol2v",
    "oio7ImK+TzRLaqtRcSU0K8e/2ZqBtPyFErXi09sBF3rmO5dOq8EmZJraEHcTf/wN30aco/9gVHpj8w1bhbn+CaH3T8sEbYZIussH",
    "WggQY+Kg6ba3g/A2BOHl5njOQ69nzMXs1GK7VJbwVe2BVliw7y5uwIbs3Db+ZPnxN9vnZfjOO7Cu3icOyiisd+cF887nzN+//CP5",
    "SxoCXVKQQPJDEk+jOKW7zd/bczCRGC5VjB+47mUqzB5/BPMA6DrJ/BSXm/gqbtX8cR8os1PhBrk14DmLcn7mH2USKyZpXTRJs2xF",
    "Yo3RCzMt9J/4iO5TZs3zyWANlmVvD3/teRxNfGDAOjcl8wnaEL6yoip74PDnE3vBF6cZZh0oJnyBaQLxznKCzhNEBYmAHV8IxpO/",
    "EpYQu2NLaRiBKNmzRP9UwlKlIq6yCK4CiBgEfabI/jmodAGG25NKLBYvErqEGIUf8CqMG+WtVQynAMkVb6UNHajIZgzeRAJ5QAGG",
    "5WU2viWsaJI+IbW471XJbSCFROyFFWtf04Fc/AmEkRChJIoOFGBSnSRMCc+l/pomERPrm1y+9l8kccT2fbCDKTOmZt7yB9zjjMeB",
    "DN4E+QXyKzrJRdc7bkLESt0uEM8BLTpJhKGQcYUp1nCv+lsDqYqixnazmbOBJIT1oPL+K2rsxG+8cgLfTQAkMniX7r7j4UgDVDhf",
    "jPWMgKELhd/W1e7YREQxf1JwkkwHCMefUEwU+Ne1B9ZFhagkU1suRuRyUlobdhJteOIr+yq+T+v1N3igSexEE4+gH61m0wJwUivx",
    "KxZA/Bp67/vDbLJq6e8ioZMJTfBjG9Ut1JjvfNZ45/AlXxDgmc9GCbxlGX5e9A0OlC02SAnHmOlbZInozrlT6MvfLQxdC+15y2hE",
    "r9F7c4A/JB9/N1FLttnCXpIMFG94lOPeDkAt4sTbTgqTZCsmSwZJAjaPK4x7e5lIo3Jlbopvgw3GJD31LiLZoHd5dd+HgURyqSrB",
    "ShS72oGszmKzrYhL2I4sjhLimb2iynKDkZWAKqWUFcOtzM47ME/nBHGSE3XURKcDwAoqLp2rnCwuNHdPpoCjbO7m8RmUXrpXuHBd",
    "CNAMF9M9FM2pCNN2RVyFcH8rMHLmzL/eHRPxKmA7RE8LP8V4va7v4+vax6XvLE56oB6dzE3R65jbYVnMKZctHxVKhs1TvS5CyKhQ",
    "nK9Y7AzPQFwfisjua2kpJlOqhexczBwIK94rl0c+/gMRTM8X5Kco1WKBJ+J2IvM8XRB+aI0HkvfAO7A1ZmivneVEKKr4ytSTvsZQ",
    "ziJ3GzKWzL+CSUcpOoN7INEy4Uf25DcYcfb4BBVymtgiTMMQ+O6ue2DKONgi8QxMHncVxBhyV8obw/toPAKujGZ3dx37ICPo/szU",
    "S2MLqcaTIzb55d8UBMkIXJsZ3921CwAsIgTGcSVm/HXkuHd3B9xcPJdSYhUXl5HqorkSohFMpA09KoSQdAWCBEDbXua7JcVHWFql",
    "odkXXwzdJWPgvtjtAoyyeNEyk83gme/jWLyjMDVtWPJX6yUYufEcKtboPETn4S43VgTyJp2iJS+vbpTCiFkczw2h2l468OLxMgQ1",
    "QSOV3J7TgI5ZnDwJYOaPVosfE6e4SQrCibIZzb9icDPqpRg0Op73HL9r8SOkEU0MncXTaQAiXdihIlbM2cxPcbPJEwaRC8yQGrr4",
    "9A8j8Q0DogXuGTht9Zp93LZS2qiSZhtVLL6XJeURkD+5NX56iUse2YaV+3tldd18zjDy84Di47e3Lz1DlzQUUZNrujumMg788Vy3",
    "Emxnlj/iM8P3rAluN8Fh6IPDQKrKnQyV8RGfFbX513u8cmAwMbwM9RuzVLUrQHgClsGfUnkcNfz471M8w5OFGwUcE8yNEkNsiPlK",
    "bXXoPxt4fURfX+H3lXnL8mx5bMBU5ZDyzdtZeTsrh+B33snKO1k5mKZ5NyvvSlOWfor04rs+J01qpjzaeSq23w10FTQbXjVixvig",
    "dCkA2Fcu4KXI2fHwRMtmQpGkeuH0im5txohiT4/iRgpCRfV702aQfObbqfJNGYmNVwgg7GobQVJvby8nXUZsbC2YWZD/8jYlLk6G",
    "YMsYc4kkhDSqaA1WfjLnR7NKZuGUPEGvAS4AzTWVmyPihDVexUlC53j4NiJg5Ln5aig7qLJn6Pfx38GGM1tXwbpgVPhZHQE7I3gV",
    "mmGZVxwzhSb5/d/+MwYlW4Tf51MG8oeUzWKvp//w9vxCt6rMsPDDOE3S3kaXAzQuwJaCD8bjI/6Yf1feR66AC/mVXKVsCC3u6S39",
    "3sKzKD3cwva/xddNgbGcVu0/gFhtM2yXyCVgc2KM4rl5qkvCTbFkjZMoq7W+U5o4Hp0/AI+OGXbKbNseBgQULRM3ZsGnYL+MfGkz",
    "aaDEvrCzkAbFkUB1MeLSy9a5hoYc12Mhxje4ulqHTfgnLOUzU2pwv3Zvwi/4N74LUu6OFPctIAtHfLUNZAA5t+PaBTw6j+1sbxku",
    "UsPD437eQ6eeaZTi2XUnHfv+gB+wMj9zJgvBazg7cQwu+7CVnew82ceTZSe//vW+ZhZKv2o0ZDk+mXJGgpL89hojcq4HGrTBD/5R",
    "5fjeqzhcBDjp6p023jKa45Uub2LXD2jjhZ+krPGMpv4ULIAPDZfhigaM24d9x0tdjI+yRa8z59qfcv0yP3vGT33v1U++AjnBaIfM",
    "WBgMT/AXzG80HWge5OYnqM7DE9B5h4xnKB1soPEreyDP3TovqouGmD0MtGufrvBuFgifpMiKJHfg0Wt/TMWJAQsv7vCdoJFCjEAH",
    "LQuiRT9chup99yh84WAov3CAP3n18bfpysFbKCBo53U6qRM8+laH1vtiDmhXhr+OkHcEq9VlMdCENBpQg4XIN36PgWaS+vbI0L3g",
    "zuUJMbn7cbUYaBW4WgFHrCrduYLjQrkID0VAyJ2BWnHKExQZGewgRBkZPCuhYksMBLXP9cFTamSl+sxbah8nN5wDrVXeW/jgDroH",
    "t64FH3/rMfQossWXzKOCU7uCU/sBnHZ//vpzYtapYNZ5ALPdK9N/Tsy6Fcy6D2G2a9ntT0eMV4CmyI3vIpWqen8lp+iKNK6uW/4A",
    "LacpNFh6D2z2vVRqrs6g22i19N12njgpoVs277MmT0BGM/F1ipZBxijCVguvi8cqPv5u6jp4o0BqVrDBVfPsQC8OBB7THvFFldFI",
    "OYv36YgvM6GnNXLf8AJPa0cQ88HIwD0IyPyQ/IBuFxAI3JThUm1m0+WUvj+3UyAvM7Shhved4MfJRJZkxBM1zavs3qFgwpd95dji",
    "+pvW4+PHrcePwZXbTV7Mj9oPysfXN/Lalx7RzujNMm1cfJdd+NJqwZO6tQVeLVK5V6ZH2jaWZtei9MjREbaCB3FXyGHzfse1KPLf",
    "J8dul8Zu7xz7sDRWq/2Fg712niYxeJjGxa9a3VY25ONdY7Tsg9IgnS8cA5QxiKdLmkHvlObT2TFWyz6uDPWFYz0JWDbM8WdZdmA3",
    "S8N0m186zitnsWT5UN0dwI+PK9BbTTzJfqNd3curlix5+cPuu7Is4GpTWgA/wjtXbvKbTwJf3jZRvJBC3MDCAwbGr+iASpMM1C0j",
    "G2ju4x0bGRSov8f6jdbivG+18bejAZ6BXwTmRLeG6g3ttccah3iTXxrCT12mK5/NjMLFJJpZRNn8HNhjAVbrHmjYIwdfgiKuTKl0",
    "7VYx4qXFm3E+iQlSq3yRRoFwgQ/2pUxqyUFxF1m7ysOHzAq/ziTX691KVhaag3u8DoGLQ0eJg8QZcwVAYQs3ibOoKFLjgYtVeHuc",
    "RukakewSrsDv8Fl2vnSWT/7oGfJ8osQWv/PA9AS/OlWGtYq9S9hml47wdsbl9uUlQrBKnbS50nPsCKgU6OIAPYoXncgbMPDGmfJ9",
    "F3l59eYLvgVI3GnBVU4MU9KQ/CaP7CqPjABO4VKR6oUkfJbYKFOYy+xODQ5sc18u7qpiPvwCz/kV8j7tBDKI4dnJPv7RkHQ3yOrM",
    "C8uoaAjZDZCiZebu+b40n4U9jpcRw/XLUoinc3y7HCU1TdDUhbAHpcGL5TuH17hmYKta5YIVzAWABRh+8z8d8aeLfx5e88ZatRiG",
    "z8WFX3zfWk3CwvIaUPHyFkkJjtLCIvMieTR5xyFUiad8LnzGCxkQ6VvHLnWUTklcTR1l0zhVm/L6zWfyfBuF9JuATkJ8ZeHHBzkm",
    "KJez5K7mnTMLaVTCa7OpYKJtvq7QWd0AqSIwkuNH4jkGlL1sc4/cZlMv7KQp3jxr5VfcWoQTkH/9eYc8mSDZrWwyWF5kCL/0St15",
    "U6uBk1QRKjeBo1Ho+NFopAl+LBK8iS6PGc3a/wBZ0T5F",)
EDITS_B64 = (
    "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",)
PROBE_B64 = (
    "eNq1XN1y20aWfhXY3hGACIRISv4jA6vsyJYysWWv6cRJZJUKJJokTBCggeaPLGlr32Av5mK2Zi+2tioPMFezN3M1fpN5gn2E/c7p",
    "BgiQlJTZnclMKHSj+/Tp0+e/D3Jx96xz8Pb47Leduy3j7tdZLw0n0ggD78PdLEjj2sfsw90nH2KrP417Mkxiy76Y+alx0Jbp+cWB",
    "99vO62N34qeZsIKkNx2LWLoDIZ9Hgh6fnX8bWCbBOfClb9quFAv5TRJLvLPbVz1f9oaWsC9SIadp3L76EBPsb16/9C4G6VTELfNe",
    "s9m7f1+YzkBEXTSF392tPzKdNJHU6u/hH7xM/SmaD/Ye7j3qmo5MRRyg3X/8cLfxwLxqf4hz9A0RWdLpOQu1DeEVWPdS4UuhEbeA",
    "Xti3erZwe5GfZcf+WHg96lrc8bxpHIh+GItga4ua8TSKMLC0N2/RVlsyBG2qWDxoWot8t8bi60Z936yb24uWiZ/2VTFsOMb6jF/g",
    "xWJugHjCkl816vW6nQMGqIAofZRM08yy7W2zZW7nna/CeCoFdVeX/xvg8jsC65bAYndDy95uULdhbjOelRXivjVzRsUWrZmnyHN5",
    "SU8F3ex986//+juzZY22tmZPQAXC3rS3OzIN44H1ypdDN00w3JoBO3sH/7qpmER+T1hAyMH/7JxbOj8ceuZQyklrZ2c+n7vzXTdJ",
    "BztNbGonmw3M9s5XxnQ8F5F8gflD46udAttp/ziZW0ts5flEJH3jwI2TOdA14+m4K1LT3ueeFqPVj5IktYg61GcRbkS9MhGm/acD",
    "kVM683ja2F9YdUcvWJMFubMn3qMHe/X6fgl4tsNdILIRgEYYsvtgdQT10ICh2SrgN5zKkAd1Oj5jHMbmKn4d6UdCS/KxR7sLM3F5",
    "eXFFHH7sptN4a0sTg1tuRhOIJN0kiYQPiBr/0ut8S3eOXXl5aeV7Rct+8v2LsxdfWQduOLu8fLxOr+PEAtNg7RHEyczi1NzaKrDc",
    "gKbzvXeRjcJJSyFLXbY7H55j2QN32ldtGnCVI2WOBBjP+G6azoQB3gP3Yq7cNyMhP0thvBJZNo0HxixJ8UqdIGHeMuMETKNm60Em",
    "kdXKZ0Rffpn2pRGHvaEE0O953X2zBTDqmTnbtM32VY4Lg/w8NeYiDgcMdS5SINH/8meopAJPc4VK38b9xHqZCzAUmRkI6YdRBnGY",
    "9mshjjlw/ckEyu+bYRgFFg3JpuOxn55jCP7/19/9u/E8HQHllPdht1+6/SR9DrlYKngw7jqYIJxhfjb2owj6lfTKUmPkkkiH7O2W",
    "lW1v6KfS6iYLZyIzZyTOnV4SOV0/g85Hb0VlmmabgLz3dpt158h7XG8r8dmsoI87FgQfGEHC7XbmZkI+ldAeXeg9y5yFYv4sWQDj",
    "ulHHQbzHgZnbRzxQnkfCnYeBHHomZPc3ZtE5FOFgCEQe1ycLs632NPOAudsPIynSJYkmhc7QUjI5weZOSzqD6AN+nrmRiAdy+HVT",
    "bfhGsio5EOe2ndM2p+yi7s1O6qcuiLho4DEHW2tw33nmzaABJpsQVJhpdDS2dABl/XaeuZNpNrT4YJjsUaLVVhgTztG5RVocC9nO",
    "MCw02sorWmEY1qLk64Z9MQy3vbp7vx0lNf5bZuUficc0fnvb1vvaI/srS9YW0PQlZbZoUE/JLP5knRfTjmqNZs06qjWbmHqONe0d",
    "tTarluu3ysLTvYWpIogguKq7wlWLhunsbehums772oYX5xj/kyLqhpfNG15mMk1GcHoKl+a6IbXAzyBjqU8CvmfssiyUmaxb2MmA",
    "JWxd3CdOCIHf9qxw33wJM/wK2upHawK+gruWvAgXIrDI4EOAfrIUN5VfEGcR+Il/C1EnOFmgN/FXNhKYTrChGyIHkYCq5KNYe51T",
    "CPrk2rc1lnIAaa6RZeLbEPCTkyhxwEOnzskwdBr109N18nxSLCNv2R1pMqwiV3lDs8ZqP47r00njdP2F3vby3NcGQF3WsvAzccfj",
    "De8JkZof94ZJihHYMI8pK1r4aJ+gTFZJIvkoFa/I+q/cbn19v3sburFdkHnDi/Xt1m/bb72yGbi0pCRWtoKeVW2bVX0OmQwGcC56",
    "fho4va4647mXq2S7Pdc2AbZzEMaeuTdZGHVloRI0A7N9ckKsazb34IOBgcw5Go09450/EOYmRkpy3UOLYG8yiUn1U4zVlTE8hwSH",
    "AlWVxPsm1mCH2EmYSbouaTMvn4V2EveisDfySlEZ0CII7ZNibbcHs2LN3R4RACGRU4xGELIoBTZLLIgFupveEEbtXtdKYtAR1FnV",
    "MXabSFnpnhceQglL3ZPAtNF5wDf/lI7fiwHccsV6h6/fPD/mmKHsSAwSwLXYRVQDdNR1oVp9P8oER6SqPQ/jIJm7UQIKdGSS4kwo",
    "fvlWirEKRw8n2WtANG2yDQ2zFIpe5V4aQ6rwDEWV8AI2+aNHaA3DTLIPTa+HSVZSGZsi4iOMMNlm3qHB2qFu0/OqX8R0OsCJ1g7f",
    "dJaUwpqDSVYs2fnJO3Sz82VHJiJwKqZhlGJdCEWJx6knTeZZqYuaK5z/YMn5g0/e+lGSLFQi7P7CGhdvxwhe9s3dA8QxY9C6uW82",
    "8czeuAETshKZBKk//2dN4FHdow14egtRYu6bbzH10HQ6da/z08moflpsFU6aZ8H3H9AhnDEJ7HyAfTL4ZNl4PDllapNDp9ynrS0s",
    "ggUOTbsCoDTL5mlVP5YDFCefum/ee7zbu99HqGbe6+116QkYut0zDKtubwDyWmHgxGPlB8PPGDlyIR0ZTtSml8ejVQNmQDUoQoQB",
    "NAMeWTWo4wtUHJBNfFImQUIRCIPFSP6rxwaBPtWu3xsNOLT2gEK7qiMDGOJ1H1UDj8cmELdvGCGh/bEbHiJDiYAR+wJnLDapK9pS",
    "GKxpK2bAdYUFx+9cqaWXOB83FeNkRnYexGDlsyi99IMgf6P5qV2EgYvcG+r6gWcdutGMOYySS+blZdFOExLN0slldHIjdUZvmPnA",
    "T+z3PvcOl42hILCjnDEgrcSwL18fP+10GCDpLzehAayyCjE5+eb1S5eyWA73O0sYhdhzgGmINBV46PopThriHsY9wVwRSjhosIa6",
    "z+aoM/eC0RmnJTcYM/7y34hAOfjFvJjQInallMOz2tFnB52H7jQTwba5Q4+ZEDFednxpWHodEFyeSQ5tabEWbX4bcS9lduxT7Ybf",
    "oe1eu818Cu+F4/dyuP202yfNXQL25vLyDSUbJPv0ahSlYmIcHt5SRuYs3trSYyiX0BUcWuM4b0VCgcMORRSFgLmjIG9bbxiiP55E",
    "IgPlrI9MNR5OdCregT5v0qQrIOgim9AxYWlFnNOc73rT1FMLKrIrnLOsoDwdDMHkrSiKA4WCHdRrqNhDd5wEonzEwyCZrJ3x0cHr",
    "N/kB0wDmC/pXMWOJmpFIY5BpnUoynQoHeG8zQB6WI5mK/nLTO8a/6C0J6Z8NVXaq2Lj0CIT1vEgsPXeDdAPCDKKmXjoNRRZTI8yG",
    "NZSFhNn7EOOtrUMIf0aHnUtai7st7uekFWRGdv04CAcs5bp7RTABeWurjN+5Mj956Ci3Pcaw0xvOwSLCqDGuPA547uTNVAQabQVX",
    "I0t4gsX1H0I3TlIE/kvAJGd41c7nvMUcRooxrgxDG8Dzo8KgfQvndcIKDMooPzu7pZ6mpEuZ2eXyQMIJFN8kC5T0kd8B8VO5LVI6",
    "PrkfMRSJ0QkHMSbLL7+kI2F8hIycZ/CkDBgR4+jLn4YiJtoaVqMO0d+t/+WPjrFLjw/48Qn9sSESA/DIwxr5x7XDFHNhnkLRZr+G",
    "BMYfX6uJLKWKLi8p5bmjFB/0kWqThLjGIXarLB4sk+FpNmVlYj1jHUC5Or9r7D7I+fXLn3GsRqNpDG3XeCbCIN+YMDIc8ZdfSH4B",
    "qsQ9jhFP4XhBG3vGy0YNw3CA6pVr5uo9S3vKUPRWjTm5yAb9gOV6bhh4uS8K1/qa1BDbUfz9n//8jz8WLiBZdHWI0czpyk12JZrh",
    "cEETBAtSPXHW8/9jTYhxBIAbS7V+zSq3qPMyoKrJZYD0xPDwwOAU/xnQVOmIOEV++VMqzY1Q2JBrvOhR4YWnCqDidK8BQvKSQ+Fn",
    "vb0vf44ZjhbcfHKVDAAj/DQO48H+kiKKHZdsD2Fpop+CRzIQmyiniFbw7vLCoxsOVhkLXZTd/f2/AUAXgTza2t+Dk5ekHumGaFZS",
    "DCv8hvE5R/kNj50dUq+O39SNt3lsUJ7F7mwRYDjs7jh+A0Eo/Tb4t3nKzu3Ns+HbO6SNMbvJs5s8u7mcXUWXYOX4BkJekwoXsixi",
    "P5rcc2N6/AeRRv60T0q2miWnmRSBejoOxdoMLAiezxCjkdspYoSGpkormE7J0VURaQ6Bg9RN4Wm2KTx1ePI+ItSWWTftSphKSCAg",
    "04kMwHfY27XXtomwZekJa8RvSkObfPnQMsahhO5JxYr+t1gt2yB8BmGEIA0jbF6rzsxhAU3J94kktGSZ5R9ycgTK9mcRwnzCwISE",
    "hzEXvWFGw8FAO9oou0rH3YrsJvbAJFvF0eXenq0TDodijp1BteeBtBx6x64c0u1kWkSUg5uU96DgrHdqmoqPZeTJIWkRiK/SB+pa",
    "5K1nyehOrp7gYXBDBRm81pE3cAaZynpAE2GGsiCDDdc84yQlHToIVnEAhw9ULL9kaoxHg4Zn10VtNESS9vjDfy1JQ9QfVNM5g4z2",
    "XelBuDjwBkH7irXg4BYTVl6gdhTGcxFmpr1Ua82btJqVFwQstXA6HdIAVRhQ6PixGKbGt+PJlLQ6uJbMPGLPoS4ZyG2KMiYhjwtn",
    "DtoiHFC2VNcSKPs4FllGxvHqRJJbJSPK1TfXVKss+1zFAWJgKZHGZG6apVsYsEq3ezYZl31MzCnlfgqHD15RPpo8ILrSXT3RbtPe",
    "eA7UP7hZhj7cPSSPKDX0oTCBtPlBJPQ5YQPk6K7vMYaOcA4jh273w111hrcscsOu981nSxdLFIe3cdvbZTjVux0KzfRhL+fS/Yqa",
    "yo4kuuCeaT9XhWbbFoSzlASQS3ekiAUwrRoM7FcjgXw5HQnkTR0JTNKEb+HVRbBBFkahQjsmoMN+ow6Q3703GnXj1dFnuoV5z2Pp",
    "9HUkP9R+gck1GYUHCO3eLCXwKqm0dzA/Reqq6VhHrmJ4oRNcUqfFHJNpbDoFMxc5LYfTrO0r1kYytzYDtjXvVjmLVlGm5h2bmupb",
    "fYF98uHu8ZSvuXN+ayk2E3BHP4sphQmjKZ7Kjrcwvov93ghcYXX6AuYls5mOr0ibRLUdmKzPfBQOfHxwsj8FE7wnn/7zl1+mFKf/",
    "DLUR+HHkE3yKXHB4fiRjvv6HOUIIkNIsaRyEqRhJvyv9jIMG6/h55+Ct0Xn1NJXG7L7Ns1XqIfWHEou/rz1VwVJby8jzWAJLEo+s",
    "ZiBMT3+dIJ3aG+zW4IjFK08+s8GY9t95yxKUdqlG4E0SRSpPXiSfh2EQiDjPL69OFeRQmDv+JNyB0t3hlPa+gCPcMJ2LHjgYIELo",
    "0ZaJCE3UkjQcgJWdHvw2QcUR0GpkkK5sWFBRKhNLi0xC6n7MyBNqr43Ji7Bm3sIVZDXZAAYiElIY3NU+4FIqvXXsSrtO0/7zWWSX",
    "G5aY8QrKQyr5X1dMPnKvcEbpzI8sRSWnQSVCdfBrTqh1d24WZmE3xNGdUzw8qDp2FAatEHlra0naGij9xNOL5AdDucorm4Xj6x1V",
    "a/fkrmPcPXv+w0tdgrdea/fGI0+ROly6RI1xDkU11M6HDzv/tOOY2pM4UD4EPb772TOfT1M4nTvP4NeSydBFGsfe/fWiqL9z6Z3/",
    "8FG37/8DS+9+XcHdZJLXYSUeHDtyvqnwDawQuXRU78KxeEHRnCQvq3bwHEwv0fdzEovWu5+dc4RyLVL6pHNMZ0wFcC2zWYNKCuE0",
    "Bf55qTVMpmmpOeYivFJHJnoJEacyodFsccgO1u0zIu+SN9DYmbVaoGdvuLq3L5KTCV8OnnoTF7w9FcxhRZhwTa0fiEGoW1R9WK72",
    "czNYT2HVmrbeKo9YLf4rD2MC8fsXYLyf0LJsRYgl8LxEsQxd0WY5ZlmxWBqlCbYc1eGO6qiroq4qqRx9P1gePbNBziGJi71zXWPi",
    "8i71M22F07KJSxvggsrEVZjqhkKouszw2mX+BiikWw/8c8t3uvlFEID5oC/97RZAF4Q7XIZz+ru1tVAb4A5+oi7aB/fQQ/V6bZpa",
    "mX1RKUks1Vpm+lJp6K2XGjrjSudvqJMqDHPEhvsgI/ldfFjj0vlsm2O6/Nsf4yF/n/0GU8tDMrOV0e9aNenCCdbqMxeV2sxFUYwS",
    "lEtM9xutYL1otMV1p5VFusHA+uTAANsXn7xPRfyXjLxPbnYe9wonEM3SwltbdzCnvbzS1+EUjFatS7f5o30Tx00XTXSPj1bH3AaI",
    "lolpIkZwSEagqy/KPrmxv2+ZCIxly+gN0yQ+7xk0PvbtVt7fkakvp2Puz5Rz+FbAzxDxZyLsJ0rHw3Xbzz3H1/0+zJ5yTvE26fcp",
    "Y8oqwNnl0tCMhiFg7w2//EJ+UGq8EMOI4j89R6Tpxjm8HFFn36RfQtjMg6aiw6ZB8LH29cWBWuG9IDeKyyz5LWBm+pZSn3O3eusO",
    "Y0q3pRPSisub0rQULRLN6aJU34muXolSWeTG28+0mjZQ0+XqacoFFyClVAe4QQMvAzq+zMi4hNm0q07ciql7B8t1DL/QouRFnn+c",
    "rMyZqCLL1SKddHm3imClbARz+lWFXszeJvOML69fOjx1Y+3l9dWJRIOhqaeqgoWXl5d3XupL9JsKG2lqNu1yHVeRB34Ot34Qhxk5",
    "8wgNKY3EMT1nnZ8JuJfQVGCUp9P+Z8pOk3Nsm2s1kd+/Ur7OhgpW4YQLPpiQVAV5PFtbObpUinxsX2D2dZmV71/dkCXUCRXH5DyD",
    "BTnIAdcYMEWV9nr10fevdAwlEUR9/+ryEgMUs868nH2EC89X+hXlxpIDRU0Cp98/8Zb18hBS3bu8KGOwYdz3hIvfJL9VU638PRW4",
    "c1H75eVNVe2K0qA/gGm1hZO3sCjlT+SZ/KRLrSHyugxQXUYIN4nti4l3AiusB9sObKtD2nY5m9Wuo9SDKqPOrx5gqYBILZ+7XeyC",
    "4sFla4QIYDuYbWNvp0U6nr3LGCiD/JeXGkS7isw2G4JtKze8ut9BoLQPk44/LRod22W0AY+3vHEDB/6UFSehLuK/BXM6WjiYAxHk",
    "h1V08KcWxjsKUHUegA5IiuWpUqu4YQZ3rSbK+V5QrNwLOhOnOIUwS1RWQW8QbUBXlxFFD+tnFb2sF9GlThI7XYkDx48bhJnfjUTg",
    "0b1xJb4c9T/vJHOo1YuxkMMEnvCb1513iCWvjTLpplykWevC1Jqq9g6yAkpQ4XGoYqIdii4hkD/WEAXiVcO8crpJcN7iT5OUOg77",
    "59YF3ZdHrZTvzSMnDFr6a5PUDQNY6LiVxFf2lf0hXo9SC+/rukj2owoHP9KtmA8DinCC84lc2vCRzGgCQ/rRlQu6ZFVGlvRElPiB",
    "tTlurdBSFbitkB/0zFX7teX0CPZdjDuTCRxGdm6u19bLu8Y//N747sXPtY6IM+hEeF7v3rzq2EsrTnkqNIYCTi3t8J1bXMaSC8Cq",
    "wthRbzINJB+Qw8R8JhEDOHDBGGc8pshsvVSoF3Vbv8bgKGNzvDQ2lW2I8aTvM25WKqOzvd1dIxzDIeHrB7rvMJ6+eduxXZ2V3mBZ",
    "UuV8KF0CS7zUDmh8ctJcS2qdYG5rdtum92BdylFSJz3nCcjTdrlgPXUnZ12/XKxjT1R1/jIXrMc45DkblJ8uF/cDOPZ59s0tENQg",
    "Vk9//GYFQJpl4XXT33Y63+YwaJw2PHRoehjJk/4qbmtLN5ZuOQP59oBJAxnMm0JlzKRh7dbVNZHCKSXGyBFYccxYlyg5M209On7S",
    "qKA7D6FboEkzAXnlReNtc1FUk6Rzj3Qkr7JfZDxay/TnBGfKOlLDv2FrG+t7ORyQeNJLMLb5bgU5zXRHoXrhYoxCcue53H9DzVyh",
    "b+8wNKfLlW3rxbir8pHOdW33bYLzQ0LZ7G8PMkOfgmMEfkwJIqp7eEWcHBnbdH8n27n0WqRegA3rRhvjYQaHfl/yNZ80gsAdj91z",
    "/GMcHbVevWp1OkYlLeUYncZOp2l4RXwT+VOpgyDH0AKF19XoIhfSZaqHAz2lhw/ybCeVOBEn76hkl2lfnJwURRfqdNTdtfpduqZc",
    "0l2+4NOxAH1OwD/loRuqvf28BOS6GmD/pH66bf5o2peXNw1R/nYv38/K1ytrE6haXJXKdeFj0oe5eKeHgFd7l5c9rtvTXcwF6OfB",
    "gS99xIvuDB3aNLKLaCuadqF3V2IusBOzahh4tHT7Ko81nIMT/6R5eur4J7tcv17ArkJeLUPAiV5VykPU4YGqIyhr/fXO+Ma66lc+",
    "f+9IGI/LVBtdP4u2AibWs0aXl6M1wo2p8xYCjeyLUYlA+qp4xNe0+RLtq9xoj+jVdWQZV8gyIrKUWV15DReruXsskgxuytr/n5L0",
    "yrX5uLXFzs3FgfexrUWNDuu6fPuv/zqcSBPc+HW4Kv5ckeNy7t+7BtkKrssnDhLyVvligPucJoc+5X6it7OrbguudPqes/b85fw3",
    "Hf3pPKUYnsB9LMoFLpb5hhZ40Kpxr3Ov0Wg8aj6kKDGFamk1JgsjS6IwMO41+s3Huw/1i1rqB+E0azWak0V74gcBOEQ1VG1+q1Gn",
    "2vyr8pKGyg5cFJ/NtNyHzVSM2xHfNdVgPnsExq0/QidfYbfuPd7zd7uP2vzpEHRwnFEmujUFC6Y98KdeDuIOozZuPZgsVpbkK97K",
    "kvfTVejFFNjbC/i1oPV5qx+JRXvgT1qPsCk/gkKthVRF0qJ7W/oKr10C+ohg5mRo0s7bvWkKz641SUI6qnxB0RSP+vXygoYbJPKC",
    "PwdjorXVp57quUrs+/XftHP0wphwqHWjpDdqE64t+pyUJ2mSyGTS2i3Rg9eKxxfF4F33AbDmXczVmg/q9avSYLlQgxtGw4DdS/JN",
    "9LrBfdEoA4YnHZU56l5DgFm6K/iXT6cbDkqn0nDrfCxlZB7W6zkzMUWNynQZb1qvguAGHt7d3Wvcv7+C1qMSC9NK1C4zDPNL9TQ1",
    "iVNGdK+KF7yjKmrBngge5aj1+/0rvmBjiVSCqf6TFtN+rZep/6LFPaiSw5QQzr/GuRigWQOM6RiytVNrtMdYX3ENsdP6DKMk65qM",
    "BYdUBHaDpG86PDX2RqVxGx4tMu81/oLioiq3N26BpHI+hPCxhhAtVeLYTmYi7UfJvMU3oZGoCCnxbY2TCLdAVuJXEhl1mjdPgRRV",
    "EZqn/mQdIVZaRS9c5smtkCFyv2ar65CLMTXCpeXH5/Mh/PXygq72iy70wdJu12RjbcLfj/o5uDWS36+S3FWZ7X8gIagM06k0Kb9a",
    "RunBCko044lOta7PzN9cbFb62oatGqE1ZtD+/JNNCNVvHV0gUbZLZWNX2J4K/plsXlSNSgnRMAbtEFCtGokVGINUYO/XbvbRymZp",
    "SgIdkOPF1/UlrXj36n8BAPmW5Q==",)

RUN = None      # Testhaken: subprocess
HOLE = None     # Testhaken: HTTP
SCHLAF = None   # Testhaken: sleep
SCHREIB_FEHLER = None   # Testhaken: Dateiname, bei dem das Schreiben scheitert
OUT = []
STILL = False   # Selbsttest: Ausgaben der Probelaeufe nur sammeln
_BLK = {}


def ausgabe(t):
    OUT.append(t)
    if not STILL:
        print(t, flush=True)


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def lesen(p):
    with open(p, "rb") as f:
        return f.read()


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def fc_pfad(basis, fc=None):
    if fc:
        return fc
    return os.path.join(os.path.dirname(os.path.abspath(basis)), "fullcheck.sh")


def schreiben_atomar(p, daten, m):
    """Temp-Datei im selben Verzeichnis, fsync, Besitzer/Rechte setzen, os.replace."""
    d = os.path.dirname(os.path.abspath(p))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(p) + ".tmp-" + KENNUNG + "-", dir=d)
    try:
        if SCHREIB_FEHLER and os.path.basename(p) == SCHREIB_FEHLER:
            raise OSError("Testfehler beim Schreiben von %s" % p)
        with os.fdopen(fd, "wb") as f:
            fd = None
            f.write(daten)
            f.flush()
            os.fsync(f.fileno())
        if os.geteuid() == 0:
            os.chown(tmp, m[0], m[1])
        os.chmod(tmp, m[2])
        os.replace(tmp, p)
        tmp = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    if lesen(p) != daten or (os.geteuid() == 0 and meta(p) != m) or meta(p)[2] != m[2]:
        raise RuntimeError("Nachpruefung %s fehlgeschlagen" % p)


def _z(lst):
    return zlib.decompress(base64.b64decode("".join(lst)))


def wp_inhalt():
    return _z(WP_B64)


def wp_alt_inhalt():
    return _z(WP_ALT_B64)


def _edits():
    return [(base64.b64decode(a), base64.b64decode(b)) for a, b in json.loads(_z(EDITS_B64).decode("utf-8"))]


def probe():
    """Echtes /umwelt-Anzeigeskript (_SDRN_JS/_EVL_JS/_SDRN_CSS) des Live-Stands zur Laufzeit - fuer den Test des Gewitter-Schnitts."""
    return json.loads(_z(PROBE_B64).decode("utf-8"))


def dash_neu(alt):
    for a, b in _edits():
        if alt.count(a) != 1:
            raise RuntimeError("Anker nicht genau 1x in dashboard.py: %r" % a[:60])
        alt = alt.replace(a, b, 1)
    return alt


def dash_alt(neu):
    for a, b in reversed(_edits()):
        if neu.count(b) != 1:
            raise RuntimeError("Neuer Abschnitt nicht genau 1x in dashboard.py")
        neu = neu.replace(b, a, 1)
    return neu


def block_aus(dn, start, ende):
    i = dn.index(start)
    return dn[i:dn.index(ende, i) + len(ende)]


def block_inhalt():
    return _BLK["wpg"].encode("utf-8")


def fc_neu(alt):
    for a, b in FC_ERSATZ:
        if alt.count(a) != 1:
            raise RuntimeError("fullcheck.sh: Zeile %s nicht genau 1x" % a[:20].decode())
        alt = alt.replace(a, b, 1)
    return alt


def plan(basis, fc=None):
    """-> dict(status: 'neu'|'fertig'|'stop', grund, ...). Liest nur."""
    dp, wp, fp = os.path.join(basis, "dashboard.py"), os.path.join(basis, "wetter_page.py"), fc_pfad(basis, fc)
    try:
        for n, (h, b) in FEST.items():
            p = os.path.join(basis, n)
            if not os.path.isfile(p):
                return {"status": "stop", "grund": "%s fehlt" % n}
            x = lesen(p)
            if sha256(x) != h or (b is not None and len(x) != b):
                return {"status": "stop", "grund": "%s weicht ab (%s/%d, Soll %s...)" % (n, sha256(x)[:16], len(x), h[:8])}
        for p, n in ((dp, "dashboard.py"), (wp, "wetter_page.py")):
            if not os.path.isfile(p):
                return {"status": "stop", "grund": "%s fehlt" % n}
        if not os.path.isfile(fp):
            return {"status": "stop", "grund": "fullcheck.sh fehlt (%s)" % fp}
        d, f, w = lesen(dp), lesen(fp), lesen(wp)
        hd, hf, hw = (sha256(d), len(d)), (sha256(f), len(f)), (sha256(w), len(w))
        if hd == DASH_NEU and hf == FC_NEU and hw == WP_NEU:
            return {"status": "fertig", "grund": "schon angewendet"}
        if hd != DASH_ALT:
            return {"status": "stop", "grund": "dashboard.py weicht ab (%s/%d, Soll %s.../%d)" % (hd[0][:16], hd[1], DASH_ALT[0][:8], DASH_ALT[1])}
        if hw != WP_ALT:
            return {"status": "stop", "grund": "wetter_page.py weicht ab (%s/%d, Soll %s.../%d)" % (hw[0][:16], hw[1], WP_ALT[0][:8], WP_ALT[1])}
        if hf != FC_ALT:
            return {"status": "stop", "grund": "fullcheck.sh weicht ab (%s/%d, Soll %s.../%d)" % (hf[0][:16], hf[1], FC_ALT[0][:8], FC_ALT[1])}
        dn, fn, wn = dash_neu(d), fc_neu(f), wp_inhalt()
        if (sha256(dn), len(dn)) != DASH_NEU or (sha256(fn), len(fn)) != FC_NEU or (sha256(wn), len(wn)) != WP_NEU:
            return {"status": "stop", "grund": "Neubau ergibt nicht den geprueften Stand"}
        compile(dn, dp, "exec")
        compile(wn, wp, "exec")
        return {"status": "neu", "grund": "", "dp": dp, "wp": wp, "fp": fp, "dn": dn, "fn": fn, "wn": wn, "d": d, "f": f, "w": w,
                "md": meta(dp), "mf": meta(fp), "mw": meta(wp)}
    except Exception as e:
        return {"status": "stop", "grund": "%s: %s" % (type(e).__name__, e)}


def _dateien(pl):
    return ((pl["wp"], pl["w"], pl["wn"], pl["mw"]), (pl["dp"], pl["d"], pl["dn"], pl["md"]), (pl["fp"], pl["f"], pl["fn"], pl["mf"]))


def anwenden(pl, stempel=None):
    """Backups + atomisches Schreiben aller 3 Dateien. Fehler -> Rollback, dann Exception. -> Backup-Pfade."""
    stempel = stempel or time.strftime("%Y%m%d-%H%M%S")
    baks = []
    for p, alt, neu, m in _dateien(pl):
        b = p + ".bak-%s-%s" % (KENNUNG, stempel)
        shutil.copy2(p, b)
        if os.geteuid() == 0:
            os.chown(b, m[0], m[1])
        baks.append(b)
    try:
        for p, alt, neu, m in _dateien(pl):
            schreiben_atomar(p, neu, m)
    except Exception:
        rueckbau(pl)
        raise
    return baks


def rueckbau(pl):
    """Alle 3 Dateien auf den Stand vorher (byte-gleich, Besitzer/Rechte gleich). -> Liste Fehler."""
    fehler = []
    for p, alt, neu, m in _dateien(pl):
        try:
            if not os.path.exists(p) or lesen(p) != alt or meta(p) != m:
                schreiben_atomar(p, alt, m)
        except Exception as e:
            fehler.append("%s: %s" % (os.path.basename(p), e))
    return fehler


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name == "journalctl" or (name == "systemctl" and len(cmd) >= 3 and cmd[1] in ("show", "restart") and cmd[2] == D_DASH)
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def schlaf(s):
    (SCHLAF or time.sleep)(s)


def hole(p, timeout=8):
    if HOLE is not None:
        return HOLE(p, timeout)
    try:
        req = urllib.request.Request(URL + p, headers={"User-Agent": "apply-" + KENNUNG, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return str(r.status), r.read()
    except urllib.error.HTTPError as e:
        try:
            return str(e.code), e.read()
        except Exception:
            return str(e.code), b""
    except Exception:
        return "000", b""


def json_von(b):
    try:
        x = json.loads(b.decode("utf-8", "replace") if isinstance(b, bytes) else b)
        return x if isinstance(x, dict) else {}
    except Exception:
        return {}


def unit_snap():
    rc, out = lauf(["systemctl", "show", D_DASH, "-p", "MainPID", "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestamp"], timeout=10)
    d = {}
    for z in (out or "").splitlines():
        if "=" in z:
            k, v = z.split("=", 1)
            d[k] = v.strip()
    return d


def neustart():
    vor = unit_snap()
    rc, _ = lauf(["systemctl", "restart", D_DASH], timeout=120)
    nach = unit_snap()
    ausgabe("restart %s rc %d" % (D_DASH, rc))
    if rc != 0 or nach.get("ActiveState") not in ("active", "activating", "reloading"):
        return False
    if vor.get("MainPID") not in (None, "", "0") and vor.get("MainPID") == nach.get("MainPID") and vor.get("ActiveEnterTimestamp") == nach.get("ActiveEnterTimestamp"):
        return False
    return True


def warten_loading(dauer):
    t0 = time.time()
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200" and json_von(body).get("loading") is False:
            return time.time() - t0, True
        if time.time() - t0 >= dauer:
            return time.time() - t0, False
        schlaf(5)


def lage_kern(b):
    d = json_von(b)
    l = d.get("lage") if isinstance(d.get("lage"), dict) else {}
    return (l.get("text"), l.get("color"))


def _txt(b):
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)


def pruefen_nachher(seit, lage_vor):
    fehler = []
    codes = {}
    for p in SEITEN:
        c, b = hole(p, 10)
        codes[p] = (c, b)
        ausgabe("  Nachher %-26s %s" % (p, c))
        if c != "200":
            fehler.append("%s HTTP %s" % (p, c))
    c, b = codes["/wetter"]
    s = _txt(b)
    n_k = s.count('class="card wp"')
    if c == "200":
        if n_k != 4 or V_PAGE not in s or 'href="/wetter"' not in s:
            fehler.append("/wetter: %d von 4 Kacheln, %s %s" % (n_k, V_PAGE, "da" if V_PAGE in s else "fehlt"))
        elif "Fluge" in s or "slice(-8,-3)" in s or "hm(q.zeit)" not in s or "'Prüfung','Prüfungen'" not in s or 'id="wpOrt"' not in s:
            fehler.append("/wetter: Feinschliff fehlt (Fluge/HH:MM/Prüfung/Kopfzeile)")
        else:
            ausgabe("  /wetter: 4 Kacheln, %s, kein 'Fluge', Uhrzeit HH:MM, 1 Prüfung, Kopfzeile Standort live" % V_PAGE)
    c, b = codes["/umwelt"]
    s = _txt(b)
    if c == "200":
        rest = [m for m in GEWITTER_MARKEN if m in s]
        if rest:
            fehler.append("/umwelt: Gewitter-Kachel noch da (%s)" % ", ".join(rest))
        else:
            ausgabe("  /umwelt: keine Gewitter-Kachel mehr (%d Bytes)" % len(s))
    c, b = codes["/api/wetter"]
    d = json_von(b)
    if c == "200":
        if not all(k in d for k in ("kachel1", "kachel2", "kachel3", "kachel4")) or d.get("page") != V_PAGE or not d.get("standort_txt"):
            fehler.append("/api/wetter: kein gueltiges JSON mit kachel1..kachel4 + %s + standort_txt" % V_PAGE)
        else:
            so = d.get("standort_live") or {}
            q433 = next((q for q in ((d.get("kachel2") or {}).get("boden") or {}).get("quellen") or [] if isinstance(q, dict) and q.get("key") == "433_mhz"), {})
            ausgabe("  /api/wetter: JSON ok (%s), Kopfzeile %s (%s), Stand %s, 433 MHz %s (%s), %d 433-MHz-Sensoren" % (
                V_PAGE, d.get("standort_txt"), so.get("quelle", "–"), d.get("stand", "–"), q433.get("qc", "–"), q433.get("qc_text", "–"),
                len((d.get("kachel2") or {}).get("sensoren_433") or [])))
    c, b = codes["/api/lage_grund"]
    lk = lage_kern(b)
    ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lk[0], lage_vor[0], "unveraendert" if lk == lage_vor else "anders (Lage lebt, Lage-Dateien nicht geaendert)"))
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    zeilen = (out or "").splitlines()
    tb = sum(1 for z in zeilen if "Traceback" in z)
    st = [z for z in zeilen if START_ZEILE in z]
    wp = [z for z in zeilen if "wetterPage aktiv" in z and V_PAGE in z]
    ug = [z for z in zeilen if "umweltOhneGewitter aktiv" in z]
    ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zeilen), "kein Traceback" if not tb else "%d Traceback" % tb))
    if tb:
        fehler.append("Journal: %d Traceback" % tb)
    if not st or not wp or not ug:
        fehler.append("Journal: Startzeile wetterMos/wetterPage %s/umweltOhneGewitter fehlt" % V_PAGE)
    elif "Kachel Gewitter entfernt" not in ug[-1] and "Kachel Gewitter schon ohne Gewitter" not in ug[-1]:
        fehler.append("Journal: Gewitter-Schnitt nicht erfolgt (%s)" % ug[-1][:160])
    else:
        ausgabe("  " + st[-1][:200])
        ausgabe("  " + wp[-1][:200])
        ausgabe("  " + ug[-1][:200])
    return fehler


def live(basis, fc=None, kein_neustart=False):
    """Hauptlauf. -> Exit-Code."""
    t0 = time.time()
    for n, (h, b) in FEST.items():
        try:
            ausgabe("%-24s unveraendert (Soll %s... %s)" % (n, h[:8], "ok" if sha256(lesen(os.path.join(basis, n))) == h else "ABWEICHUNG"))
        except Exception:
            pass
    pl = plan(basis, fc)
    if pl["status"] == "fertig":
        ausgabe("ok: schon angewendet (dashboard.py %s, wetter_page.py %s, fullcheck.sh %s) - nichts zu tun" % (DASH_NEU[0][:16], WP_NEU[0][:16], FC_NEU[0][:16]))
        return 0
    if pl["status"] != "neu":
        ausgabe("STOP: %s - nichts geschrieben" % pl["grund"])
        return 2
    lage_vor = (None, None)
    if not kein_neustart:
        ausgabe("Vorher:")
        for p in VORHER:
            c, b = hole(p, 10)
            ausgabe("  Vorher  %-26s %s" % (p, c))
            if c != "200":
                ausgabe("STOP: %s vorher HTTP %s - nichts geschrieben" % (p, c))
                return 3
            if p == "/api/lage_grund":
                lage_vor = lage_kern(b)
            if p == "/umwelt":
                ausgabe("  Vorher  /umwelt Gewitter-Kachel: %s" % ("da" if any(m in _txt(b) for m in GEWITTER_MARKEN) else "nicht im HTML"))
    try:
        baks = anwenden(pl)
    except Exception as e:
        ausgabe("FEHLER beim Schreiben (%s) - Rollback: alle 3 Dateien wie vorher" % e)
        return 4
    for p, alt, neu, m in _dateien(pl):
        ausgabe("%-24s %s/%d -> %s/%d" % (os.path.basename(p), sha256(alt)[:16], len(alt), sha256(neu)[:16], len(neu)))
    for b in baks:
        ausgabe("Backup %s" % b)
    for p, alt, neu, m in _dateien(pl):
        ausgabe("geschrieben %s sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o" % ((os.path.basename(p), sha256(neu), len(neu)) + meta(p)))
    ausgabe("fullcheck.sh: DASH_SHA16 %s / DASH_BYTES %d" % (DASH_NEU[0][:16], DASH_NEU[1]))
    if kein_neustart:
        ausgabe("--kein-neustart: neuer Stand wirkt erst nach: sudo systemctl restart %s" % D_DASH)
        return 0
    seit = time.time() - 1
    fehler = []
    if not neustart():
        fehler.append("Neustart fehlgeschlagen")
    else:
        ausgabe("Warte auf loading=false (max %d s) ..." % BOOT_MAX_S)
        dt, ok = warten_loading(BOOT_MAX_S)
        if not ok:
            fehler.append("loading=false nicht erreicht (%d s)" % dt)
        else:
            ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt)
            fehler = pruefen_nachher(seit, lage_vor)
    if fehler:
        ausgabe("FEHLER: %s -> Komplett-Rollback aller 3 Dateien + Neustart" % "; ".join(fehler))
        rf = rueckbau(pl)
        ausgabe("Rollback: %s" % ("ok, dashboard.py/wetter_page.py/fullcheck.sh byte-gleich wie vorher" if not rf else "FEHLER " + "; ".join(rf)))
        if neustart():
            dt, ok3 = warten_loading(BOOT_MAX_S)
            ausgabe("  alter Stand laeuft wieder (loading=false: %s)" % ("ja" if ok3 else "nein"))
        else:
            ausgabe("  Neustart nach Rollback fehlgeschlagen - bitte: sudo systemctl restart %s" % D_DASH)
        return 5
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, time.time() - t0))
    return 0


class _Ck:
    def __init__(self):
        self.n, self.f = 0, []

    def __call__(self, bed, txt):
        self.n += 1
        if not bed:
            self.f.append(txt)
            sys.__stdout__.write("  FEHLER: %s\n" % txt)
            sys.__stdout__.flush()
        return bed


def _snap(basis, fc):
    out = {}
    for n in sorted(os.listdir(basis)):
        p = os.path.join(basis, n)
        if os.path.isfile(p) and (n.endswith(".py") or n.endswith(".sh")):
            out[n] = (sha256(lesen(p)), meta(p))
    if os.path.isfile(fc):
        out["../fullcheck.sh"] = (sha256(lesen(fc)), meta(fc))
    return out


def _root_db(basis, vorher):
    return sorted(n for n in os.listdir(basis) if n not in vorher and (n.endswith(".db") or n.endswith("-wal") or n.endswith("-shm")) and os.stat(os.path.join(basis, n)).st_uid == 0)


def _fake_flask():
    import types
    m = types.ModuleType("flask")

    class Response:
        def __init__(self, data, mimetype=None, status=200):
            self.data, self.mimetype, self.status_code = data, mimetype, status

    class _Rq:
        headers, mimetype, host_url = {}, "", "http://127.0.0.1:5000/"

    def jsonify(d):
        return Response(json.dumps(d), "application/json")
    m.Response, m.jsonify, m.request = Response, jsonify, _Rq()
    return m


def _block_ns(basis, kv=True):
    """Fuehrt den Block wetterPage in einem Ersatz-Namensraum aus (ohne Server, ohne Netz, ohne Takt-Faden-Wirkung)."""
    class App:
        def __init__(self):
            self.view_functions, self.after_request_funcs, self.regeln = {}, {None: []}, []

        def add_url_rule(self, rule, ep, fn, methods=None):
            self.view_functions[ep] = fn
            self.regeln.append((rule, tuple(methods or ())))

    def _kv_nav_after(resp):
        return resp

    def require_same_origin(rq, header=None, need_json=False):
        o = rq.headers.get("Origin")
        if o is None or o.rstrip("/") != rq.host_url.rstrip("/"):
            return False
        if header is not None and rq.headers.get(header) != "1":
            return False
        return not need_json or rq.mimetype == "application/json"
    ns = {"__name__": "dashboard_test", "__file__": os.path.join(basis, "dashboard.py"), "app": App(), "_kv_re": re,
          "KV_NAV_RE": re.compile(r'<div class="nav-unify" id="navUnify">((?:<div class="nr">(?:(?!</div>).)*</div>)+)</div>', re.S),
          "KV_NAV_A": re.compile(r"<a\b[^>]*>.*?</a>", re.S), "KV_NAV_OLD": re.compile(r'<div class="nav">(?:(?!</div>).)*</div>', re.S),
          "RS_ITEMS": [("uplinkDetect uplink_state.json", lambda: "x")], "require_same_origin": require_same_origin, "data_store": {},
          "NAV_UNIFY": '<div class="nav-unify" id="navUnify"><div class="nr"><a href="/">Lage</a><a href="/umwelt">Umwelt</a><a href="/adsb">ADSB</a></div></div>'}
    if kv:
        ns["app"].after_request_funcs[None] = [_kv_nav_after]
    code = block_inhalt().decode("utf-8").replace("WPG_START_S = 15\n", "WPG_START_S = 10 ** 6\n", 1)
    exec(compile(code, "wetterPage-Block", "exec"), ns)
    return ns


def _wal_schreiber(db, stop):
    import sqlite3
    try:
        con = sqlite3.connect(db, timeout=5)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS _sim_dienst (t REAL)")
        while not stop.is_set():
            with con:
                con.execute("INSERT INTO _sim_dienst VALUES (?)", (time.time(),))
            time.sleep(0.02)
        con.close()
    except Exception:
        pass


def _daten(r):
    if isinstance(r, tuple):
        r = r[0]
    x = getattr(r, "data", None)
    if isinstance(x, (bytes, str)):
        return x
    return r.get_data()

def _eigene(basis):
    return sorted(n for n in os.listdir(basis) if KENNUNG in n or n == "__pycache__")


def _js_kern(s):
    s = s.strip()
    if s.startswith("<script"):
        s = s.split(">", 1)[1]
    e = "</" + "script>"
    return s.rsplit(e, 1)[0] if s.endswith(e) else s


def _node_ok(js, tmp, name):
    node = shutil.which("node")
    if not node:
        return None
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(js)
    r = subprocess.run([node, "--check", p], capture_output=True, text=True)
    return r.returncode == 0


def selftest(basis, fc=None):
    global RUN, HOLE, SCHLAF, SCHREIB_FEHLER, STILL
    t_start = time.time()
    ck = _Ck()
    fcp = fc_pfad(basis, fc)
    print("selftest uid %d, Basis %s, fullcheck %s, wetter_page.py %s -> %s (%d B, sha %s)" % (os.geteuid(), basis, fcp, "wetterpage-1", V_PAGE, WP_NEU[1], WP_NEU[0][:16]), flush=True)
    vorher = _snap(basis, fcp)
    eigene0, dateien0 = _eigene(basis), set(os.listdir(basis))
    pl0 = plan(basis, fc)
    ck(pl0["status"] in ("neu", "fertig"), "Basis: %s" % pl0.get("grund"))
    tmp = tempfile.mkdtemp(prefix="selftest-" + KENNUNG + "-")
    STILL = True
    alte_mods = {k: sys.modules.get(k) for k in ("wetter_mos", "wetter_page", "flask", "acars_wetter")}
    try:
        quelle_d = lesen(os.path.join(basis, "dashboard.py"))
        if sha256(quelle_d) == DASH_NEU[0]:
            quelle_d = dash_alt(quelle_d)
        ck(sha256(quelle_d) == DASH_ALT[0], "Ausgangs-dashboard.py rekonstruierbar")
        quelle_f = lesen(fcp)
        if sha256(quelle_f) == FC_NEU[0]:
            for a, b in FC_ERSATZ:
                quelle_f = quelle_f.replace(b, a, 1)
        ck(sha256(quelle_f) == FC_ALT[0], "Ausgangs-fullcheck.sh rekonstruierbar")
        quelle_w = lesen(os.path.join(basis, "wetter_page.py"))
        if sha256(quelle_w) == WP_NEU[0]:
            quelle_w = wp_alt_inhalt()
        ck(sha256(quelle_w) == WP_ALT[0] and sha256(wp_alt_inhalt()) == WP_ALT[0], "Ausgangs-wetter_page.py (wetterpage-1) rekonstruierbar")

        def frisch(name, owner=None):
            b = os.path.join(tmp, name, "prepper-dashboard")
            if os.path.exists(os.path.dirname(b)):
                shutil.rmtree(os.path.dirname(b))
            os.makedirs(b)
            for n in FEST:
                shutil.copy2(os.path.join(basis, n), os.path.join(b, n))
            for n, x in (("dashboard.py", quelle_d), ("wetter_page.py", quelle_w)):
                with open(os.path.join(b, n), "wb") as f:
                    f.write(x)
                os.chmod(os.path.join(b, n), 0o664)
            fp = os.path.join(os.path.dirname(b), "fullcheck.sh")
            with open(fp, "wb") as f:
                f.write(quelle_f)
            os.chmod(fp, 0o755)
            if owner is not None and os.geteuid() == 0:
                for p in [os.path.join(b, n) for n in os.listdir(b)] + [fp]:
                    os.chown(p, owner, owner)
            return b

        # 1) Diff / Inhalt
        dn = dash_neu(quelle_d)
        _BLK["wpg"] = block_aus(dn, WPG_START, WPG_ENDE).decode("utf-8")
        _BLK["uog"] = block_aus(dn, UOG_START, UOG_ENDE).decode("utf-8")
        ed = _edits()
        ck(len(ed) == 7 and all(quelle_d.count(a) == 1 and dn.count(b) == 1 for a, b in ed), "Diff: 7 Anker je genau 1x (alt) / 1x (neu)")
        ck(dash_alt(dn) == quelle_d, "Diff umkehrbar (nur diese 7 Stellen geaendert)")
        ck("def _wpg_standort():" in _BLK["wpg"] and dn.count(UOG_START) == 1 and quelle_d.count(UOG_START) == 0,
           "Diff: wetterPage +_wpg_standort, neuer Block umweltOhneGewitter vor dem Programmende")
        fn = fc_neu(quelle_f)
        wn = wp_inhalt()
        ck((sha256(dn), len(dn)) == DASH_NEU and (sha256(wn), len(wn)) == WP_NEU and (sha256(fn), len(fn)) == FC_NEU, "Soll-Hashes")
        bl, ub = _BLK["wpg"], _BLK["uog"]
        ck("wetterpage-1" not in bl and bl.count("wetterpage-2") == 4 and "_wpg_standort()" in bl and "_wpg_aw2.home()" in bl, "wetterPage: wetterpage-2, Live-Standort aus acars_wetter.home()")
        ck(all(k not in bl + ub for k in ("requests.", "urlopen", "fetch_wetter()", "socket.")), "kein Netz in den Bloecken")
        ck(ub.count("try:") >= 4 and "TODO" not in ub + bl and "XXX" not in ub + bl, "umweltOhneGewitter: try/except, keine Platzhalter")
        ck(b"q.zeit.slice(-8,-3)" in quelle_w and b"q.zeit.slice(-8,-3)" not in wn and b"hm(q.zeit)" in wn, "Ursache 2. 16: zeit 'DD.MM. HH:MM'.slice(-8,-3) -> ersetzt durch hm()")
        ck(b"' Flug'+(w.n==1?'':'e')" in quelle_w and b"pl(w.n,'Flug','Fl\xc3\xbcge')" in wn and b"' Pr\xc3\xbcfungen'" in quelle_w and b"pl(k.n_eval||0,'Pr\xc3\xbcfung','Pr\xc3\xbcfungen')" in wn,
           "Flug/Flüge und Prüfung/Prüfungen")
        ck(fn.count(('DASH_BYTES="' + chr(36) + '{FC_DASH_BYTES:-%d}"' % DASH_NEU[1]).encode()) == 1 and fn.count(DASH_NEU[0][:16].encode()) == 1, "fullcheck: DASH_SHA16/DASH_BYTES neu")
        ck(sum(1 for a, b in zip(quelle_f.splitlines(), fn.splitlines()) if a != b) == 2 and len(quelle_f.splitlines()) == len(fn.splitlines()), "fullcheck: genau 2 Zeilen anders")
        ck(b"ewitter" not in quelle_f and b"sdrnThunder" not in quelle_f, "fullcheck prueft nirgends auf Gewitter")
        fcd = os.path.join(tmp, "fc.sh")
        with open(fcd, "wb") as f:
            f.write(fn)
        r = subprocess.run(["bash", "-n", fcd], capture_output=True, text=True)
        ck(r.returncode == 0, "fullcheck.sh bash -n")
        print("  Diff: 7 Anker in dashboard.py (wetterPage wetterpage-2 + _wpg_standort, Block umweltOhneGewitter %d Zeilen), wetter_page.py wetterpage-2, fullcheck.sh nur DASH_SHA16/DASH_BYTES (bash -n ok)" % ub.count("\n"), flush=True)

        # 2) Gewitter-Schnitt am echten Live-Skript + Module
        P = probe()
        nsu = {"__name__": "uog_test", "_kv_re": re, "_SDRN_JS": P["_SDRN_JS"], "_EVL_JS": P["_EVL_JS"], "_SDRN_CSS": P["_SDRN_CSS"]}
        so_alt, se_alt = sys.stdout, sys.stderr
        sys.stdout = io.StringIO()
        try:
            exec(compile(ub, "umweltOhneGewitter-Block", "exec"), nsu)
            z1 = sys.stdout.getvalue()
            exec(compile(ub, "umweltOhneGewitter-Block", "exec"), nsu)
            z2 = sys.stdout.getvalue()[len(z1):]
        finally:
            sys.stdout = so_alt
        js0, js1 = P["_SDRN_JS"], nsu["_SDRN_JS"]
        ck("Kachel Gewitter entfernt, Ereignis-Zuordnung entfernt, CSS entfernt" in z1 and "Kachel Gewitter schon ohne Gewitter" in z2, "Block: Start-Zeile + idempotent (%s)" % z1.strip()[:120])
        ck("sdrnThunder" not in js1 + nsu["_EVL_JS"] + nsu["_SDRN_CSS"] and "Gewitter" not in js1 and "⚡" not in js1, "/umwelt-Skript: Gewitter-Kachel, Ereignis-Zuordnung und CSS weg")
        ck(all(k in js1 for k in ("c.id='sdrnGps'", "function render()", "setInterval(ufPoll,120000)")) and "evl-gps" in nsu["_EVL_JS"], "andere /umwelt-Kacheln (Dach-GPS, Ereignisse) unveraendert da")
        ck(len(js0) - len(js1) == len(js0[js0.index("/* Gewitter */\n"):js0.index("host.appendChild(gH);") + len("host.appendChild(gH);")]), "genau der Gewitter-Abschnitt entfernt")
        n0, n1 = _node_ok(_js_kern(js0), tmp, "sdrn0.js"), _node_ok(_js_kern(js1), tmp, "sdrn1.js")
        n2 = _node_ok(nsu["_EVL_JS"], tmp, "evl1.js")
        if n0 is not None:
            ck(n0 and n1 and n2, "node --check /umwelt-Skript vorher/nachher + Ereignis-Skript")
        b1 = frisch("mod")
        with open(os.path.join(b1, "wetter_page.py"), "wb") as f:
            f.write(wn)
        for k in ("wetter_mos", "wetter_page", "acars_wetter"):
            sys.modules.pop(k, None)
        sys.path.insert(0, b1)
        notiz, ctx0 = [], None
        sys.stdout = sys.stderr = io.StringIO()
        try:
            import wetter_page as wpm
            import wetter_mos as wmm
            ck(wpm.VERSION == V_PAGE and wmm.VERSION == "wettermos-1", "Module geladen")
            ck(wpm.selftest().startswith("selftest wetterPage ok"), "wetter_page.selftest (HH:MM, Flüge, Prüfung, Ausgefiltert/Veraltet, Standort)")
            nj = _node_ok(wpm.js_quelltext(), tmp, "wp.js")
            if nj is not None:
                ck(nj, "node --check JS wetter_page.py")
            notiz.append("  node --check: %s" % ("ok (wetter_page.py, /umwelt-Skript vorher/nachher, Ereignis-Skript)" if nj and n1 and n2 else ("FEHLER" if nj is not None else "node fehlt")))
            try:
                import flask  # noqa: F401
                echt = not os.environ.get("WP_FAKE_FLASK")
            except Exception:
                echt = False
            if not echt:
                sys.modules["flask"] = _fake_flask()
            fl = sys.modules["flask"]
            if echt:
                ctx0 = fl.Flask("wp_test").test_request_context("/")
                ctx0.push()
            ns = _block_ns(b1)
            ck(sorted(ns["app"].regeln) == [("/api/wetter", ("GET",)), ("/api/wetter/reset", ("POST",)), ("/wetter", ("GET",))], "Routen /wetter /api/wetter /api/wetter/reset")
            ns["data_store"].update({"wetter": {"value": {"temp": 2.0, "icon": "C", "sunshine": 1.2, "days": []}, "updated": "x"}})
            jetzt = time.time()
            ns["_sdr_433_data"] = lambda: {"ok": True, "sensors": [{"model": "Nexus-TH", "id": 11, "channel": 1, "temperature_C": 2.3, "humidity": 90, "t": jetzt - 60},
                                                                   {"model": "Nexus-TH", "id": 12, "channel": 2, "temperature_C": 2.0, "t": jetzt - 90},
                                                                   {"model": "Prologue", "id": 5, "channel": 3, "temperature_C": 2.6, "t": jetzt - 30},
                                                                   {"model": "LaCrosse", "id": 7, "temperature_C": 21.4, "t": jetzt - 20}]}
            d = ns["_wpg_rechnen"]() or {}
            q = ((d.get("kachel2") or {}).get("boden") or {}).get("quellen") or [{}]
            ck(d.get("page") == V_PAGE and q[0].get("qc") == "OK" and (q[0].get("wert") or {}).get("n_sensoren") == 3, "433 MHz frisch: OK, Median aus 3 Sensoren")
            ck(d.get("standort_txt") == wpm.STANDORT_TXT and (d.get("standort_live") or {}).get("quelle") == "fest", "Kopfzeile ohne GPS-Fix: fester Standort")
            ns["_sdr_433_data"] = lambda: {"ok": True, "sensors": [{"model": "Nexus-TH", "id": 11, "temperature_C": 2.3, "t": jetzt - 4000},
                                                                   {"model": "Nexus-TH", "id": 12, "temperature_C": 2.0, "t": jetzt - 5000}]}
            sys.modules["acars_wetter"].home = lambda: (49.5581, 11.1549, 433.2, "GPS")
            d = ns["_wpg_rechnen"]() or {}
            q = ((d.get("kachel2") or {}).get("boden") or {}).get("quellen") or [{}]
            mitte = [x.get("qc") for x in ((d.get("kachel2") or {}).get("mitte") or {}).get("quellen") or [] if x.get("key") == "t_beam"]
            ck(q[0].get("qc") == "Veraltet" and q[0].get("qc_text") == "2 Sensoren veraltet (älter als 45 Min.)" and re.search(r"\d\d:\d\d$", q[0].get("zeit") or ""), "433 MHz veraltet: Veraltet statt Standby %s" % q[0])
            ck(mitte == ["Standby"], "T-Beam bleibt Standby")
            ck(d.get("standort_txt") == "49.558100° N, 11.154900° E · 433,2 m ü. NN" and d["standort_live"]["quelle"] == "GPS", "Kopfzeile mit Live-GPS %s" % d.get("standort_txt"))
            sys.modules["acars_wetter"].home = lambda: 1 / 0
            d = ns["_wpg_rechnen"]() or {}
            ck(d.get("standort_txt") == wpm.STANDORT_TXT, "GPS-Fehler: Rueckfall fester Standort")
            for _ in range(100):
                if not ns["_WPG"]["lauf"]:
                    break
                time.sleep(0.05)
            html = _daten(ns["_wpg_page"]())
            html = html.decode("utf-8") if isinstance(html, bytes) else html
            ck(html.count('class="card wp"') == 4 and V_PAGE in html and "Fluge" not in html and "hm(q.zeit)" in html and 'id="wpOrt"' in html, "/wetter: 4 Kacheln, kein 'Fluge', HH:MM, Kopfzeile")
            t1 = time.time()
            ck(json_von(_daten(ns["_wpg_api"]())).get("page") == V_PAGE and time.time() - t1 < 0.5, "/api/wetter sofort aus Cache")
            ck(ns["_wpg_relstop"]().startswith("wetterMos gesichert"), "relStop: wetter_mos.rel_stop")
            notiz.append("  Module: wetter_page/wetter_mos/Block geprueft (433 OK/Veraltet, T-Beam Standby, Standort GPS/fest/Fehler, Render, API; Flask %s)" % ("echt" if echt else "Ersatz"))
        finally:
            if ctx0 is not None:
                try:
                    ctx0.pop()
                except Exception:
                    pass
            sys.stdout, sys.stderr = so_alt, se_alt
            for z in notiz:
                print(z, flush=True)
            sys.path.remove(b1)
            for k, v in alte_mods.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        print("  /umwelt-Gewitter-Schnitt am echten Live-Skript geprueft (Kachel, Ereignis-Zuordnung, CSS; Dach-GPS/Ereignisse bleiben; idempotent)", flush=True)

        # 3) Anwenden / Idempotenz / Hash-Guards / Rechte
        fremd = 1234 if os.geteuid() == 0 else None
        b2 = frisch("anw", fremd)
        fp2 = fc_pfad(b2)
        stop = threading.Event()
        th = threading.Thread(target=_wal_schreiber, args=(os.path.join(b2, "lagezentrum.db"), stop), daemon=True)
        th.start()
        time.sleep(0.2)
        md0, mw0, mf0 = meta(os.path.join(b2, "dashboard.py")), meta(os.path.join(b2, "wetter_page.py")), meta(fp2)
        rc = live(b2, None, kein_neustart=True)
        stop.set()
        th.join(3)
        ck(rc == 0 and sha256(lesen(os.path.join(b2, "dashboard.py"))) == DASH_NEU[0] and sha256(lesen(os.path.join(b2, "wetter_page.py"))) == WP_NEU[0] and sha256(lesen(fp2)) == FC_NEU[0], "Anwenden: 3 Dateien neu (mit WAL-Schreiber)")
        ck(meta(os.path.join(b2, "dashboard.py")) == md0 and meta(os.path.join(b2, "wetter_page.py")) == mw0 and meta(fp2) == mf0, "Besitzer/Rechte aller 3 Dateien gleich")
        ck(md0[2] == 0o664 and mf0[2] == 0o755 and (fremd is None or (md0[0] == fremd and mw0[0] == fremd and mf0[0] == fremd)), "0664/0755, fremder Besitzer unter root erhalten")
        ck(len([n for n in os.listdir(b2) if ".bak-" + KENNUNG in n]) == 2 and len([n for n in os.listdir(os.path.dirname(b2)) if ".bak-" + KENNUNG in n]) == 1, "je 1 Backup (3 Dateien)")
        ck(not [n for n in os.listdir(b2) + os.listdir(os.path.dirname(b2)) if ".tmp-" + KENNUNG in n], "keine Temp-Reste")
        ck(plan(b2)["status"] == "fertig" and live(b2, None, kein_neustart=True) == 0 and len([n for n in os.listdir(b2) if ".bak-" + KENNUNG in n]) == 2, "Idempotenz: zweiter Lauf aendert nichts")

        def anh(p):
            with open(p, "ab") as f:
                f.write(b"# x\n")
        for name, fn_mod, erwart in (("dashboard.py", lambda b: anh(os.path.join(b, "dashboard.py")), "dashboard.py weicht ab"),
                                     ("wetter_page.py", lambda b: anh(os.path.join(b, "wetter_page.py")), "wetter_page.py weicht ab"),
                                     ("wetter_page.py fehlt", lambda b: os.unlink(os.path.join(b, "wetter_page.py")), "wetter_page.py fehlt"),
                                     ("wetter_mos.py", lambda b: anh(os.path.join(b, "wetter_mos.py")), "wetter_mos.py weicht ab"),
                                     ("acars_wetter.py", lambda b: anh(os.path.join(b, "acars_wetter.py")), "acars_wetter.py weicht ab"),
                                     ("fullcheck.sh", lambda b: anh(fc_pfad(b)), "fullcheck.sh weicht ab"),
                                     ("fullcheck fehlt", lambda b: os.unlink(fc_pfad(b)), "fullcheck.sh fehlt")):
            b3 = frisch("guard")
            fn_mod(b3)
            s0 = _snap(b3, fc_pfad(b3))
            rc = live(b3, None, kein_neustart=True)
            ck(rc == 2 and _snap(b3, fc_pfad(b3)) == s0 and any(erwart in z for z in OUT[-2:]), "Hash-Guard %s: STOP, nichts geschrieben" % name)
        print("  Anwenden/Idempotenz/Hash-Guards (7)/Rechte geprueft (fremder Besitzer unter root: %s, paralleler WAL-Schreiber)" % ("ja" if fremd else "nein, uid %d" % os.geteuid()), flush=True)

        # 4) simulierter Live-Lauf + Fehlerfaelle
        def sim(fall):
            global RUN, HOLE, SCHLAF, SCHREIB_FEHLER, BOOT_MAX_S
            b4 = frisch("live", fremd)
            s0 = _snap(b4, fc_pfad(b4))
            zs = {"pid": 100, "restart": 0}

            def ist_neu():
                return sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0]

            def run(cmd, timeout):
                if cmd[0] == "systemctl" and cmd[1] == "show":
                    return 0, "MainPID=%d\nActiveState=active\nNRestarts=0\nActiveEnterTimestamp=t%d\n" % (zs["pid"], zs["pid"])
                if cmd[0] == "systemctl" and cmd[1] == "restart":
                    zs["restart"] += 1
                    if fall == "restart" and zs["restart"] == 1:
                        return 1, ""
                    zs["pid"] += 1
                    return 0, ""
                if cmd[0] == "journalctl":
                    z = ["start", "wetterMos aktiv: wettermos-1, 0 Lern-Episoden geladen"]
                    if ist_neu():
                        z += ["wetterPage aktiv: selftest wetterPage ok (%s)" % V_PAGE,
                              "umweltOhneGewitter aktiv: selftest umweltOhneGewitter ok; Kachel Gewitter %s, Ereignis-Zuordnung entfernt, CSS entfernt" % ("Marken nicht eindeutig - unveraendert" if fall == "schnitt" else "entfernt")]
                    if fall == "traceback":
                        z.append("Traceback (most recent call last):")
                    return 0, "\n".join(z)
                return 1, ""

            def http(p, timeout):
                neu = ist_neu() and zs["restart"] >= 1
                if p == STATUS_API:
                    return ("200", b'{"loading": true}') if fall == "loading" else ("200", b'{"loading": false}')
                if fall == "vorher500" and p == "/umwelt":
                    return "500", b""
                if p == "/api/lage_grund":
                    return "200", b'{"lage": {"text": "NORMAL", "color": "#22c55e"}}'
                if p == "/umwelt":
                    gw = (not neu) or fall in ("umweltgewitter", "schnitt")
                    return "200", ("<html><div id=umwGrid></div><script>var g;g.id='sdrnThunder';t='⚡ Gewitter';</script></html>" if gw else "<html><div id=umwGrid></div><script>c.id='sdrnGps';</script></html>").encode()
                if p == "/wetter":
                    if fall == "wetter404" and neu:
                        return "404", b""
                    if not neu or fall == "fluge":
                        return "200", ('<a href="/wetter">Wetter</a><!-- wetterpage-1 -->' + '<div class="card wp"></div>' * 4 + "' Flug'+(w.n==1?'':'e') Fluge q.zeit.slice(-8,-3)").encode()
                    return "200", ('<a href="/wetter">Wetter</a><!-- %s --><span id="wpOrt"></span>' % V_PAGE + '<div class="card wp"></div>' * 4 + "hm(q.zeit) pl(k.n_eval||0,'Prüfung','Prüfungen') Flüge").encode()
                if p == "/api/wetter":
                    if fall == "apijson" and neu:
                        return "200", b"<html>"
                    return "200", json.dumps({"page": V_PAGE if neu else "wetterpage-1", "standort_txt": "49.557802° N, 11.155023° E · 431,8 m ü. NN", "kachel1": {}, "kachel2": {}, "kachel3": {}, "kachel4": {}}).encode()
                return "200", b"<html></html>"
            alt_boot = BOOT_MAX_S
            RUN, HOLE, SCHLAF, BOOT_MAX_S = run, http, (lambda s: None), 0
            SCHREIB_FEHLER = "fullcheck.sh" if fall == "schreibfehler" else None
            try:
                rc = live(b4)
            finally:
                RUN = HOLE = SCHLAF = SCHREIB_FEHLER = None
                BOOT_MAX_S = alt_boot
            return rc, b4, s0, zs

        rc, b4, s0, z = sim("ok")
        ck(rc == 0 and sha256(lesen(os.path.join(b4, "dashboard.py"))) == DASH_NEU[0] and sha256(lesen(os.path.join(b4, "wetter_page.py"))) == WP_NEU[0] and z["restart"] == 1, "simulierter Live-Lauf ok (1 Neustart)")
        faelle = (("vorher500", 3, 0), ("wetter404", 5, 2), ("fluge", 5, 2), ("umweltgewitter", 5, 2), ("schnitt", 5, 2), ("apijson", 5, 2), ("traceback", 5, 2),
                  ("restart", 5, 2), ("loading", 5, 2), ("schreibfehler", 4, 0))
        for fall, rc_soll, restarts in faelle:
            rc, b4, s0, z = sim(fall)
            ck(rc == rc_soll and _snap(b4, fc_pfad(b4)) == s0 and z["restart"] == restarts and not [n for n in os.listdir(b4) if ".tmp-" + KENNUNG in n],
               "Fehlerfall %s: rc %s, Komplett-Rollback (3 Dateien), Neustarts %d" % (fall, rc, z["restart"]))
        print("  simulierter Live-Lauf ok + %d Fehlerfaelle (vorher 500, /wetter 404, Fluge, /umwelt mit Gewitter, Schnitt nicht erfolgt, API kein JSON, Traceback, Neustart, loading, Schreibfehler) mit Komplett-Rollback" % len(faelle), flush=True)
    except Exception as e:
        import traceback
        ck(False, "Selbsttest-Ausnahme %s: %s %s" % (type(e).__name__, e, traceback.format_exc()[-600:]))
    finally:
        STILL = False
        shutil.rmtree(tmp, ignore_errors=True)
    n_f = len(ck.f)
    ck(_snap(basis, fcp) == vorher, "Basis: Code-Dateien byte-gleich, Besitzer/Rechte gleich")
    ck(_eigene(basis) == eigene0, "Basis: keine eigenen Backups/Temp-Dateien/__pycache__")
    ck(not _root_db(basis, dateien0), "Basis: keine neuen root-eigenen Datenbank-Dateien")
    print("  Basis unveraendert (Code-Dateien byte-gleich, Besitzer/Rechte gleich, keine eigenen Backups/Temp-Dateien, kein __pycache__, keine neuen root-eigenen Datenbank-Dateien; laufende Dienst-Aenderungen an *.db/-wal/-shm ignoriert): %s" % ("ja" if len(ck.f) == n_f else "NEIN"), flush=True)
    print("selftest: %d Pruefungen, %d Fehler (%.1f s)" % (ck.n, len(ck.f), time.time() - t_start), flush=True)
    return 0 if not ck.f else 1


def main(argv):
    basis, fc, kn, st = BASIS, None, False, False
    i = 0
    try:
        while i < len(argv):
            a = argv[i]
            if a == "--basis":
                basis, i = argv[i + 1], i + 1
            elif a == "--fullcheck":
                fc, i = argv[i + 1], i + 1
            elif a == "--kein-neustart":
                kn = True
            elif a == "--selftest":
                st = True
            else:
                print("unbekannte Option %s" % a)
                return 64
            i += 1
    except IndexError:
        print("Option ohne Wert")
        return 64
    basis = os.path.abspath(basis)
    if st:
        return selftest(basis, fc)
    if os.geteuid() != 0 and not kn:
        print("bitte mit sudo starten (Neustart prepper-dashboard)")
        return 1
    return live(basis, fc, kn)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
