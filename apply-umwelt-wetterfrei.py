#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-umwelt-wetterfrei.py - /umwelt komplett wetterfrei + Mesh-Wetter-Knopf & DWD-Mesh-Zeile nach /wetter (wetterpage-3) + fullcheck.sh.

Aenderungen:
  1) /umwelt (Block umweltWetterfrei in dashboard.py, STRIKT nur bei Pfad /umwelt; /system unveraendert):
     Entfernt die doppelten Wetter-Kacheln (DWD Warnungen, Wetter Kalchreuth 90562, ADS-B Wetter Prognose,
     DWD WBI Waldbrand). Dach-GPS, Strahlung (ODL), Sonnenaktivitaet (Kp), /system, Lage / und alle
     Server-Datenpfade (dwd_warn, fetch_wetter, /api/mesh_weather, Auto-Mesh-Versand) bleiben 100 % unveraendert.
  2) /wetter (wetter_page.py wetterpage-2 -> wetterpage-3 + Datenuebergabe in dashboard.py wetterPage):
     Uebernimmt die kleine DWD-Mesh-Statuszeile in Kachel 1 (DWD-Warnungen) sowie den Knopf
     "Wetter an Mesh (Kalchreuth + Schnaittach)" (POST /api/mesh_weather, Same-Origin) samt
     Auto-/Manuell-Sendung-Statuszeile flach mit Trennlinie in Kachel 1.
  3) /home/fmg/fullcheck.sh: nur DASH_SHA16 und DASH_BYTES auf die neue dashboard.py nachgezogen (100/100).

Kein Netz, atomisches Schreiben mit Backups, Besitzer/Rechte unveraendert, Neustart nur prepper-dashboard,
Vorher-/Nachher-Pruefung inkl. /system und Komplett-Rollback aller 3 Dateien im Fehlerfall.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib

KENNUNG = "umwelt-wetterfrei"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SF_BOOT_MAX") or 240)
V_PAGE = "wetterpage-3"
V_UWF = "umweltwetterfrei-1"

DASH_ALT = ("9e83450a696346ddf20111ea4f1a88ee00609aa10fc2543e9598a15c663348d8", 1625822)
DASH_NEU = ("a851067e61fc25764517eb4aa93d51549ac256f96bbbcd3ded89eaf3507d4e74", 1634623)
WP_ALT = ("883f7a1f6851ed8b038ad657f3bd8e7413d51f2162dc2aa482fd75a752c2de93", 29714)
WP_NEU = ("0e461fa6665475c925c6fe67511ff43a53f14192ceed7ad36b60352366676324", 33902)
FC_ALT = ("ecf473d1a7fabade638d54790b1851abcab77b60e7fa237c9bfc5e76dad16dc6", 99411)
FC_NEU = ("9c4830108061a851632f923b3edcfd5326816aa7ed4830eb60ba78d6140e6ba5", 99411)
FEST = {
    "wetter_mos.py": ("9e33bd7f3ddbef57181b14ff7d98fca3ff3c97395c0c04a3b40024b46888f574", 69954),
    "acars_wetter.py": ("36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724", None),
    "flugfunk.py": ("be2bb336a1f077886b8469c27bc262bbefd178878808cde80b21f6f57fa6cc63", None),
    "adsb_erweitert.py": ("5329f8e24565ebbf8125c55e21153ffbd842362940efa4d9c4a3a40a4cd2c7b6", None),
    "database.py": ("8c516b05343dca65a26e6a2e4ecd996a1e807460c8c56f1308110fb27b6da0a3", None),
}
FC_ERSATZ = (
    (b'DASH_SHA16="${FC_DASH_SHA16:-9e83450a696346dd}"', b'DASH_SHA16="${FC_DASH_SHA16:-a851067e61fc2576}"'),
    (b'DASH_BYTES="${FC_DASH_BYTES:-1625822}"', b'DASH_BYTES="${FC_DASH_BYTES:-1634623}"'),
)
WPG_START, WPG_ENDE = b"# ===== wetterPage: /wetter", b"# ===== /wetterPage =====\n"
UWF_START, UWF_ENDE = b"# ===== umweltWetterfrei:", b"# ===== /umweltWetterfrei =====\n"
SEITEN = ["/", "/umwelt", "/system", "/adsb", "/wetter", "/api/wetter", "/api/lage_grund"]
VORHER = ["/", "/umwelt", "/system", "/adsb", "/wetter", "/api/wetter", "/api/lage_grund"]
START_ZEILE = "wetterMos aktiv"
UMWELT_WEG_MARKEN = (
    '<div class="title">⚠️ DWD Warnungen</div>',
    '<div class="title">🌤 Wetter Kalchreuth (90562)</div>',
    '<div class="title">🔥 DWD WBI · Waldbrand</div>',
    '<div class="title">✈️ ADS-B Wetter · Prognose (3–12 h)</div>',
    'id="meshWeatherBtn"',
)
UMWELT_DA_MARKEN = ('id="umwGrid"', "☢️ Strahlung (ODL)", "☀ Sonnenaktivität")
SYSTEM_DA_MARKEN = ("⚠️ DWD Warnungen", "🌤 Wetter Kalchreuth (90562)", "🔥 DWD WBI · Waldbrand", "☢️ Strahlung (ODL)", "☀ Sonnenaktivität")

WP_B64 = (
    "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",
    "Mr5ho8wEnGZ39DFgq9ticUcWl4bP7pOsuOzyNGMBV5kCQYvgGYDKOyxPOT8qINyNyR2ABAPLoICHHNTApxBY/ZPZeKpebymxZSPd",
    "T7zsRmdGp/UOd1z42X/MZxJYNNsvLGYUcgXIkGuL0BtfQaTrkGlMx31NrGDIfHe/7sjw3iJOYXYI3R5FizDFDZdC8qEzueuwOUlx",
    "BR/C8GHOSll01e6s4cuxpXp1zyqrUtHSSrs+VfBVopbqyy8bFirV93srx84j7EJHhVSayIU0RqIWh4sv3NDs3td8PP5qcm3XqrXN",
    "QnVh0PxNjxK6dxyRK7UqXAhdrMpuYq4at5ykrSBM6yokYCuIt2yauqz76aeslq8r3uoF51O4jlV853VPfjuqid94bTFPiN9lMc1T",
    "+b2Ts+xjLfdAazawq/zbKMARd7f21z/gVAmL+dzS6OyDK9wbFtpKd3jvKOcN5hHxqvNufs+5Rfj95pmOn+NnIjVx94vGCgbSY8pS",
    "Yblbawau0nZlF7SDN2fonjfMM27QVg98kvGOyMgqfg6ydXsm/NuD7OSUYIi3Cj6NY3t2miGLr7eo3Dlv8bvEGSOK8owM4dXZDePo",
    "FbKPKa81xrFLd/5WyJkFQDfELfCI8YPUqvhEZIlSzzDV+e1g9hq3gjbt3yoCODfFq50zgO0vZE1bYU1uTxhb2mW2tPIvQtx/vzvn",
    "VHv99uV+6T7k8zaPO73LxzDpcSLd/KfwaSfjU+e38glmVxF8dB5m1KPUAlemm/ml/3yM7d9sXqripe3HoSywlRaPg3j2qzECKRn1",
    "tQ/vUKk5OfpangJX64LE+NkXYfyHIhF3/xkoo4for/KvCINFvb0f590vwhkG4ZtOQ9VF8Terf5WHYi9C43sRfP2Unc2VXmvnyynC",
    "7h1n72VW0iod3qskOwVacDCPlTgOQq/cDhIfud9rNNSvXzbZo/j6Zctq5J9SZF/BVuJ03HB0WmbhCz1ymZbkFw2SaIarzt3szT3x",
    "Dt2W8ppcXTFlVuFbOnUpjxZ586Z7dGQR/sp3XQaLVnZ2g6AntPg3HsRO2Ba7wOiIfW+tIz71FlqEbeqzQ+If8czAGAN1i7wUF61h",
    "uRrCsw/Zyqv5Nza8MZGL44zgg0HgeOFgoPGF6XmMX5fOl6vNjf8PeEPtvQ==",)
WP_ALT_B64 = (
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
EDITS_B64 = (
    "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",)

RUN = None
HOLE = None
SCHLAF = None
SCHREIB_FEHLER = None
OUT = []
STILL = False
_BLK = {}


def ausgabe(t):
    OUT.append(t)
    if not STILL:
        print(t, flush=True)


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def lesen(p):
    with open(p, "rb") as f:
        return f.read()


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
        elif not all(m in s for m in ("sendMeshWeather", "/api/mesh_weather", "meshWeatherBtn", "dwdMeshLine", "meshAutoLine", "meshManualLine", 'id="wpOrt"')):
            fehler.append("/wetter: Mesh-Wetter-Knopf/DWD-Mesh-Zeile fehlt")
        else:
            ausgabe("  /wetter: 4 Kacheln, %s, Mesh-Wetter-Knopf + DWD-Mesh-Zeile + Kopfzeile Standort live" % V_PAGE)
    c, b = codes["/umwelt"]
    s = _txt(b)
    if c == "200":
        rest = [m for m in UMWELT_WEG_MARKEN if m in s]
        fehlt = [m for m in UMWELT_DA_MARKEN if m not in s]
        hat_gps = ('id="sdrnHost"' in s) or ('id="umwSdrnSlot"' in s)
        if rest:
            fehler.append("/umwelt: Wetter-Kacheln noch da (%s)" % ", ".join(rest[:3]))
        elif fehlt or not hat_gps:
            fehler.append("/umwelt: Pflicht-Kacheln fehlen (%s%s)" % (", ".join(fehlt), "" if hat_gps else ", Dach-GPS"))
        else:
            ausgabe("  /umwelt: komplett wetterfrei, Dach-GPS + ODL + Sonnenaktivitaet da (%d Bytes)" % len(s))
    c, b = codes["/system"]
    s = _txt(b)
    if c == "200":
        sfehlt = [m for m in SYSTEM_DA_MARKEN if m not in s]
        if sfehlt:
            fehler.append("/system: Kacheln fehlen (%s)" % ", ".join(sfehlt[:3]))
        else:
            ausgabe("  /system: unveraendert komplett (%d Bytes)" % len(s))
    c, b = codes["/api/wetter"]
    d = json_von(b)
    if c == "200":
        k1 = d.get("kachel1") if isinstance(d, dict) else None
        if not all(k in d for k in ("kachel1", "kachel2", "kachel3", "kachel4")) or d.get("page") != V_PAGE or not d.get("standort_txt") or not isinstance(k1, dict) or "mesh_weather_status" not in k1:
            fehler.append("/api/wetter: kein gueltiges JSON mit kachel1..kachel4 + %s + mesh_weather_status" % V_PAGE)
        else:
            mw = k1.get("mesh_weather_status") or {}
            dm = k1.get("dwd_mesh_status") or {}
            ausgabe("  /api/wetter: JSON ok (%s), Stand %s, Mesh-Wetter A=%s M=%s, DWD-Mesh=%s" % (
                V_PAGE, d.get("stand", "–"), mw.get("auto") or "–", mw.get("manual") or "–", dm.get("cleared") or dm.get("at") or "–"))
    c, b = codes["/api/lage_grund"]
    lk = lage_kern(b)
    ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lk[0], lage_vor[0], "unveraendert" if lk == lage_vor else "anders (Lage lebt, Lage-Dateien nicht geaendert)"))
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    zeilen = (out or "").splitlines()
    tb = sum(1 for z in zeilen if "Traceback" in z)
    st = [z for z in zeilen if START_ZEILE in z]
    wp = [z for z in zeilen if "wetterPage aktiv" in z and V_PAGE in z]
    uwf = [z for z in zeilen if "umweltWetterfrei aktiv" in z and V_UWF in z]
    ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zeilen), "kein Traceback" if not tb else "%d Traceback" % tb))
    if tb:
        fehler.append("Journal: %d Traceback" % tb)
    if not st or not wp or not uwf:
        fehler.append("Journal: Startzeile wetterMos/wetterPage %s/umweltWetterfrei %s fehlt" % (V_PAGE, V_UWF))
    else:
        ausgabe("  " + st[-1][:200])
        ausgabe("  " + wp[-1][:200])
        ausgabe("  " + uwf[-1][:200])
    return fehler


def live(basis, fc=None, kein_neustart=False):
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
    print("selftest uid %d, Basis %s, fullcheck %s, wetter_page.py wetterpage-2 -> %s (%d B, sha %s)" % (os.geteuid(), basis, fcp, V_PAGE, WP_NEU[1], WP_NEU[0][:16]), flush=True)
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
        ck(sha256(quelle_w) == WP_ALT[0] and sha256(wp_alt_inhalt()) == WP_ALT[0], "Ausgangs-wetter_page.py (wetterpage-2) rekonstruierbar")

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
        _BLK["uwf"] = block_aus(dn, UWF_START, UWF_ENDE).decode("utf-8")
        ed = _edits()
        ck(len(ed) == 5 and all(quelle_d.count(a) == 1 and dn.count(b) == 1 for a, b in ed), "Diff: 5 Anker je genau 1x (alt) / 1x (neu)")
        ck(dash_alt(dn) == quelle_d, "Diff umkehrbar (nur diese 5 Stellen geaendert)")
        ck("def _wpg_mesh_status():" in _BLK["wpg"] and dn.count(UWF_START) == 1 and quelle_d.count(UWF_START) == 0,
           "Diff: wetterPage +_wpg_mesh_status, neuer Block umweltWetterfrei vor dem Programmende")
        fn = fc_neu(quelle_f)
        wn = wp_inhalt()
        ck((sha256(dn), len(dn)) == DASH_NEU and (sha256(wn), len(wn)) == WP_NEU and (sha256(fn), len(fn)) == FC_NEU, "Soll-Hashes")
        bl, ub = _BLK["wpg"], _BLK["uwf"]
        ck("wetterpage-2" not in bl and bl.count("wetterpage-3") == 4 and "_wpg_mesh_status()" in bl and "_wpg_mit_mesh(" in bl, "wetterPage: wetterpage-3, Mesh-Status rein lesend")
        ck(all(k not in bl + ub for k in ("requests.", "urlopen", "fetch_wetter()", "socket.")), "kein Netz in den Bloecken")
        ck(ub.count("try:") >= 3 and "TODO" not in ub + bl and "XXX" not in ub + bl, "umweltWetterfrei: try/except, keine Platzhalter")
        ck('request as _uwf_rq' in ub and '_uwf_rq.path.rstrip("/") == "/umwelt"' in ub, "umweltWetterfrei: greift strikt nur auf /umwelt")
        ck(fn.count(('DASH_BYTES="' + chr(36) + '{FC_DASH_BYTES:-%d}"' % DASH_NEU[1]).encode()) == 1 and fn.count(DASH_NEU[0][:16].encode()) == 1, "fullcheck: DASH_SHA16/DASH_BYTES neu")
        ck(sum(1 for a, b in zip(quelle_f.splitlines(), fn.splitlines()) if a != b) == 2 and len(quelle_f.splitlines()) == len(fn.splitlines()), "fullcheck: genau 2 Zeilen anders")
        fcd = os.path.join(tmp, "fc.sh")
        with open(fcd, "wb") as f:
            f.write(fn)
        r = subprocess.run(["bash", "-n", fcd], capture_output=True, text=True)
        ck(r.returncode == 0, "fullcheck.sh bash -n")
        print("  Diff: 5 Anker in dashboard.py (wetterPage %s + _wpg_mesh_status, Block umweltWetterfrei %d Zeilen), wetter_page.py %s, fullcheck.sh nur DASH_SHA16/DASH_BYTES (bash -n ok)" % (V_PAGE, ub.count("\n"), V_PAGE), flush=True)

        # 2) Block umweltWetterfrei (synthetisch + echte lage_pages.py wenn vorhanden) + Module
        class _MiniApp:
            def __init__(self):
                self.after_request_funcs = {}
        nsu = {"__name__": "uwf_test", "app": _MiniApp()}
        lp_path = os.path.join(basis, "lage_pages.py")
        if os.path.isfile(lp_path):
            try:
                lp_ns = {"__name__": "_lp_st"}
                exec(compile(lesen(lp_path), lp_path, "exec"), lp_ns)
                if callable(lp_ns.get("page3")):
                    nsu["PAGE3"] = lp_ns["page3"]("")
            except Exception:
                pass
        so_alt, se_alt = sys.stdout, sys.stderr
        sys.stdout = io.StringIO()
        try:
            exec(compile(ub, "umweltWetterfrei-Block", "exec"), nsu)
            z1 = sys.stdout.getvalue()
        finally:
            sys.stdout = so_alt
        ck("umweltWetterfrei aktiv: selftest umweltWetterfrei ok (%s)" % V_UWF in z1, "Block umweltWetterfrei Start + Selbsttest")
        ck(len(nsu["app"].after_request_funcs.get(None, [])) == 1, "after_request-Haken registriert")
        if "PAGE3" in nsu:
            p3_neu, p3_st = nsu["_uwf_cut"](nsu["PAGE3"])
            ck(p3_st == "3 Wetter-Kacheln entfernt" and all(m not in p3_neu for m in UMWELT_WEG_MARKEN) and all(m in p3_neu for m in UMWELT_DA_MARKEN) and 'id="umwSdrnSlot"' in p3_neu,
               "echte lage_pages.py PAGE3: 3 Wetter-Kacheln weg, Dach-GPS/ODL/Sonne bleiben")
            ck(nsu["_uwf_cut"](p3_neu) == (p3_neu, "schon wetterfrei"), "echte PAGE3: idempotent")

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
            ck(wpm.selftest().startswith("selftest wetterPage ok"), "wetter_page.selftest (wetterpage-3, Mesh-Wetter + DWD-Mesh)")
            nj = _node_ok(wpm.js_quelltext(), tmp, "wp.js")
            if nj is not None:
                ck(nj, "node --check JS wetter_page.py")
            notiz.append("  node --check: %s" % ("ok (wetter_page.py)" if nj else ("FEHLER" if nj is not None else "node fehlt")))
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
            ns["last_dwd_mesh_status"] = {"ok": True, "text": "DWD Warnung Frost", "at": "13.12. 17:10", "cleared": "13.12. 18:05"}
            ns["last_mesh_weather_auto"] = "13.12. 18:00"
            ns["last_mesh_weather_manual"] = "13.12. 18:20"
            ns["data_store"].update({"wetter": {"value": {"temp": 2.0, "icon": "C", "sunshine": 1.2, "days": []}, "updated": "x"}})
            d = ns["_wpg_rechnen"]() or {}
            ck(d.get("page") == V_PAGE and d["kachel1"]["dwd_mesh_status"]["cleared"] == "13.12. 18:05" and d["kachel1"]["mesh_weather_status"] == {"auto": "13.12. 18:00", "manual": "13.12. 18:20"},
               "wetterPage: dwd_mesh_status + mesh_weather_status in /api/wetter")
            ns["last_mesh_weather_manual"] = "13.12. 18:55"
            d_live = ns["_wpg_daten"]()
            ck(d_live["kachel1"]["mesh_weather_status"]["manual"] == "13.12. 18:55", "wetterPage: Live-Mesh-Status sofort ohne 60s-Warten")
            for _ in range(100):
                if not ns["_WPG"]["lauf"]:
                    break
                time.sleep(0.05)
            html = _daten(ns["_wpg_page"]())
            html = html.decode("utf-8") if isinstance(html, bytes) else html
            ck(html.count('class="card wp"') == 4 and V_PAGE in html and "sendMeshWeather" in html and "/api/mesh_weather" in html and "meshWeatherBtn" in html and "dwdMeshLine" in html, "/wetter: 4 Kacheln + Mesh-Wetter-Knopf + DWD-Mesh")
            ck(json_von(_daten(ns["_wpg_api"]())).get("page") == V_PAGE, "/api/wetter JSON ok")
            notiz.append("  Module: wetter_page (%s)/wetter_mos/umweltWetterfrei geprueft (Flask %s)" % (V_PAGE, "echt" if echt else "Ersatz"))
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
                                     ("adsb_erweitert.py", lambda b: anh(os.path.join(b, "adsb_erweitert.py")), "adsb_erweitert.py weicht ab"),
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
                        z += ["wetterPage aktiv: selftest wetterPage ok (%s)" % V_PAGE]
                        if fall != "uwf_log":
                            z += ["umweltWetterfrei aktiv: selftest umweltWetterfrei ok (%s); nur /umwelt, /system unveraendert" % V_UWF]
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
                    if (not neu) or fall == "umweltwetter":
                        return "200", ('<div class="grid" id="umwGrid"><div class="title">⚠️ DWD Warnungen</div><div class="title">🌤 Wetter Kalchreuth (90562)</div><div class="title">🔥 DWD WBI · Waldbrand</div><div id="sdrnHost"></div>☢️ Strahlung (ODL) ☀ Sonnenaktivität</div>').encode()
                    return "200", ('<div class="grid" id="umwGrid"><div id="sdrnHost"></div>☢️ Strahlung (ODL) ☀ Sonnenaktivität</div>').encode()
                if p == "/system":
                    if fall == "systemkaputt" and neu:
                        return "200", ('<div class="grid" id="umwGrid">☢️ Strahlung (ODL) ☀ Sonnenaktivität</div>').encode()
                    return "200", ('<div class="grid" id="umwGrid">⚠️ DWD Warnungen 🌤 Wetter Kalchreuth (90562) 🔥 DWD WBI · Waldbrand ☢️ Strahlung (ODL) ☀ Sonnenaktivität</div>').encode()
                if p == "/wetter":
                    if fall == "wetter404" and neu:
                        return "404", b""
                    if not neu or fall == "wettermesh":
                        return "200", ('<a href="/wetter">Wetter</a><!-- wetterpage-2 -->' + '<div class="card wp"></div>' * 4 + '<span id="wpOrt"></span>').encode()
                    return "200", ('<a href="/wetter">Wetter</a><!-- %s --><span id="wpOrt"></span>' % V_PAGE + '<div class="card wp"></div>' * 4 + 'sendMeshWeather /api/mesh_weather meshWeatherBtn dwdMeshLine meshAutoLine meshManualLine').encode()
                if p == "/api/wetter":
                    if fall == "apijson" and neu:
                        return "200", b"<html>"
                    return "200", json.dumps({"page": V_PAGE if neu else "wetterpage-2", "standort_txt": "49.557802° N, 11.155023° E · 431,8 m ü. NN", "kachel1": {"dwd_mesh_status": None, "mesh_weather_status": {"auto": None, "manual": None}}, "kachel2": {}, "kachel3": {}, "kachel4": {}}).encode()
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
        faelle = (("vorher500", 3, 0), ("wetter404", 5, 2), ("wettermesh", 5, 2), ("umweltwetter", 5, 2), ("systemkaputt", 5, 2),
                  ("apijson", 5, 2), ("uwf_log", 5, 2), ("traceback", 5, 2), ("restart", 5, 2), ("loading", 5, 2), ("schreibfehler", 4, 0))
        for fall, rc_soll, restarts in faelle:
            rc, b4, s0, z = sim(fall)
            ck(rc == rc_soll and _snap(b4, fc_pfad(b4)) == s0 and z["restart"] == restarts and not [n for n in os.listdir(b4) if ".tmp-" + KENNUNG in n],
               "Fehlerfall %s: rc %s, Komplett-Rollback (3 Dateien), Neustarts %d" % (fall, rc, z["restart"]))
        print("  simulierter Live-Lauf ok + %d Fehlerfaelle (vorher 500, /wetter 404, Mesh-Knopf fehlt, /umwelt mit Wetter, /system beschaedigt, API kein JSON, Startzeile fehlt, Traceback, Neustart, loading, Schreibfehler) mit Komplett-Rollback" % len(faelle), flush=True)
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
