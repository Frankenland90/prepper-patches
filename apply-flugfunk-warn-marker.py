#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-flugfunk-warn-marker: verifizierte ACARS/VDL2-Warnungen (SIGMET/NOTAM aus acars_wetter, acarswetter-5) rein grafisch auf der Mini-Karte der Kachel Flugfunk · EDDN (/adsb) (Frank 13.12.2026).
flugfunk.py + Block ffWarn (ffwarn-1).

Aendert NUR flugfunk.py (223.757 B, sha 909b7733...). acars_wetter.py (36efa5bb..., acarswetter-5) und dashboard.py (7978b1d5...) sind per Hash-Guard festgenagelt (nur lesen),
weitere Dateien werden nur vorher/nachher verglichen. Abweichung -> STOP, nichts geschrieben. Sprachfunk/Whisper/Transkript-Logik und Lage-Ampel (/) bleiben unberuehrt.

Anzeige (schlicht, keine Kachel in Kachel):
- Ruhe (keine aktive Warnung): Mini-Karte byte-gleich wie bisher (weisser EDDN-Punkt, grauer Langen-Punkt), keine Extra-Zeile.
- Aktive Warnung: EDDN-Punkt <- EDDN + EDMM (Bayern/Franken), Langen-Punkt <- EDGG + EDDF; Farbe der hoechsten Stufe (rot > orange > gelb) mit feinem Ring.
  Darunter eine schlichte Textzeile (feine Trennlinie): hoechstens 2 Warnungen im deutschen Klartext von acars_wetter (lokal zuerst, dann Stufe), sonst + N weitere.
  EDDM/EDDP erscheinen nur in dieser Zeile, ohne einen Kartenpunkt einzufaerben.
Daten: acars_wetter.flug_eintraege im selben Dashboard-Prozess (kein Netz, kein Rohtext § 5 TTDSG, nichts geraten). Fehlt acars_wetter oder ist flug kaputt -> Karte wie bisher.
Backup flugfunk.py.bak-flugfunk-warn-marker-<zeit> (Besitzer + Rechte wie Original, auch unter sudo), atomar, Auto-Rollback. Neustart NUR prepper-dashboard. Keine Datenbank-Aenderung.
Optionen: --selftest  --dry-run  --kein-neustart  --basis DIR  (--apply = Standardlauf)
"""
from __future__ import annotations

import argparse
import base64
import contextlib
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
import time
import urllib.error
import urllib.request
import zlib

sys.dont_write_bytecode = True

KENNUNG = "flugfunk-warn-marker"
BASIS = "/home/fmg/prepper-dashboard"
D_DASH = "prepper-dashboard"
URL = os.environ.get("SF_URL") or "http://127.0.0.1:5000"
VENV_PY = "/home/fmg/prepper-dashboard/venv/bin/python"
STATUS_API = "/api/sysboot/status"
BOOT_MAX_S = int(os.environ.get("SF_BOOT_MAX") or 240)
MOD = "flugfunk.py"
DATEIEN = (MOD,)
V_NEU = "ffwarn-1"
START = {MOD: ("909b77330ba94e5e71eb3d0552e8f17e35d7773450207b7d16a13ef33764aab4", 223757)}
ENDE = {MOD: ("be2bb336a1f077886b8469c27bc262bbefd178878808cde80b21f6f57fa6cc63", 236229)}
FEST = {'dashboard.py': ('7978b1d5ef3c8035460d862acb9d6107a2a6c0c80c50ee70620a81873f9e26ce', 1593668),
        'acars_wetter.py': ('36efa5bb120b2e70ccc207c7ad076150cd0f1eda4bd941bc1b0ed91562d8e724', 151135)}   # Hash-Guard: muessen genau so da sein (nur lesen)
FEST_INFO = ("acars_kachel.py", "lage_pages.py", "eddn_atis.py", "acars_klar.py", "database.py", "adsb_erweitert.py", "zusatzinfo.py", "prepper_sdr.py", "fullcheck.sh")   # nur vorher/nachher gleich
API_FF = "/api/flugfunk"
API_AC = "/api/acars?interessant=0"
SEITEN = ["/", "/adsb"]
APIS = [API_FF, "/api/lage_grund", API_AC]
START_ZEILE = "flugfunk: ffWarn aktiv: %s, Anzeige ja" % V_NEU
STUFEN = ("", "rot", "orange", "gelb")
HOLE = None
RUN = None
SCHLAF = None
UHR = None

NEU_B64 = {MOD: (
    "eNrUvdl220iyKPqur0CjlktAm6RIDR5o016yLZfVlmW3JJe7S6XDBZKgiCIIsABQsmTr9b7ffzjfcPbLedr9J/dLbgyZiUwMJO2q"
    "3vuc2rstIofIKTIyMjKGH/6ytUiTrUEQbfnRlTW/ySZxtLPxg9X8a9MaxqMguuxai2zcfIQpG7Ztvw4Xl+NFNLW8xdg6zYLh1Npp"
    "WfvvrIU/8BPr5Ozo9NVJcz9IBl40alhn/ufMCuOpF1qzILOuJ0E695PWcD5vbWwcLxIrmFlH+8fWJPahRgKQFqMgtrZ3rYmo/NA6"
    "8y79hjX1g8jaT4aT4Io/fOuTH2R+cukN/NbGW8x+56eTlvVhkU7iKz9png4n4cJPUz+0rv1k5EfWJIA+Xvsj+PfSD/0UkqJ4OIGP"
    "dDhJAhhC1MJRbgSzeZxk1m9pHMnfMy+byN9xKn8lvvyVThZZEKqv30Po3I76zJLFMFNfi8E8iYfQNZmSTRLfw+lWCcFMQb72rvyN"
    "jdODk8P9I6tn2dsPOu3t3faOvfHT/uExpOy2N07eHx0dYOZYLFA/icPQb+EI7I3Ts/2zj6f94/13Zpk087JFKgq9elEq0BoN7I39"
    "j68O3/ffn7w6PjjRM5serpW98e79q4OjI1X38nIWNgde6rdgMgGzVIG/q9x05oUhZDd/3+t3jDJvjw5oRGY5UeTwuH968BZyO629"
    "jb9/PPh40H+3/w/43qG8D/Cr3YK5OH5/9vrkAAoc/4KFtzt7bfxvY//s8LT/htN22o8o7fTD/vExwKHk7VZ7483+0Qvx2YFPHvwp"
    "Zu5af7V2HkCds4N/nFHSQ0jJk/dfnb6g5E4bkh6I9vZfwOQfv6KMHc6wLOsHy8uCdLtrYRkLRulj5gxw2LmKkwngZ2cPP10Cst3/"
    "9Obw9MPBSf/s8N3B+4/c+m7bgCT2VnMYBtZ4ARBGgc/gnUGQwpDbVsrby21YsOBpxmkbrz7hzNMQafhnB/SBQ/rpZP8jzere3sab"
    "97S+zu5j+HrUsDqdVmdnz934cPL+3YczzNmA7lg27H0rS7zxOBgCCYkywMOWdbx/9h6GOZ/AZs34hzVIvKvYGk68JISejvww8yx/"
    "OImtcfwZamXWZRyOgTJksH9thh1Eo8CzfltAhSyzpkEYW2Ew82Cmpj7s5Ct/hkQoTodeYs29uWf9jmRpaCXxzI+tFHZ/4lmZF13G"
    "1iIKxnEyk5CvgmEWJzSJU//G+px4N9aNF01937pdhAsYwSIh6JfWwatXx1YWXyMRSeJFNLK8OWxnD+hI4o2gZZp01WNsBZYojqy/"
    "H7+xkkV0DaCvYSTWVZAGgwDoxI019OFvdAlkY+FdT2Ey0qEPJWAtZ4OWveECSYbFagHGWthgZ3uPfqcI5iC49GE1gYIuIvhFBdLM"
    "n8BPb5AGw0kWwj9WhL8swDCkfkcBlGhtvD44BVw6O2Da8YW6rPZL17KP42yc+DCJ0a3108JLsOVOA7Lthigr9hGUpVFDQgNSZHbn"
    "0Y4EdUYTBimNHa1655HM/4mnEuE/ygt0Hu8+3BPw5SRDYgNSFYxHj7ZFkROafkhpQJLM3+ns7baN/B0Ywq5qYmdX9UHm7+pd2Nl7"
    "uF3I32tAEuTfbbzdP94/oMlj7HfU7DWWzZ7bkKXF/DXE/CFuabliaA3rOI58lSxHVEwWAykmi/6rZJcp1ccTOkwmWTbvbm11Hm+3"
    "Og8etToP4X97W5mXdNqP21sjL/O2vCAZwobOxDlBtT+83n+VD9veAtzbwiMsHRSKN7QCo8VsjmCbY2+dUrNF5vH+qCl95SWrG5aF"
    "ljUOU3J4cnR4fHCar6QdLsbZxItSzwJychnbsEY/HbxUq2MPkgAo78QCYLClU8x/sf8pz4d0a5x40dDHrP3XJ3mWAo05r47e5DkJ"
    "EB2oiOkn/9Rq+IskBqJxSc0cfPopz8kWyRS6gelnb/6p1fDSm9/8jMr/oqUDTR7F1MDL1waYYBzeEJSPh9ogFsC6BF5EQ/i4n2dc"
    "LXykWJj+85EG5zq4vRUD+PTLL1p3ZkHiZT71/+P+QZ4BhDjzR5x8lCfTeUDTo6d6Mz8JhqI7ekYApDmg8ocvNOC/A/5SX/5+pk1m"
    "eh2k1JHTTydmz0vdnoYzTHt79M6mrfPL/psjRSrtWz+JbSAMbSwDuwt/d/B3dk3p2/QbeDvK2cGvcbxI8GOXPoIrypHEyk6Dz/j9"
    "ADNT/8qP8OshfvnB5STDr0f4FQXc2GP5kYgvoEl01qou0lmLmftYlM5c/HqBX+Lsxe+X+M1zDl+vqEU4i/HjQHZOnMuY9hoL4PmM"
    "Hz/hB53T+PUGv+igxq9D/BIHNn7/TQLjNJFk2XiW48db/MAzHT+O8APPdvx4R0MVZzwmHEtQdN5jynssguc+fnzADz7/8fPv+El8"
    "AH6d0AQTP4CfpxIU8QaYcoYFBI+A3x/xm5kE/PwZPwWzgN+f8BuZBvz4h4TGDAQm/RPzkZHAj19omU7fHiLH+sWe+N4Vbbx0Afyb"
    "fbdxdHByfHCsUSKNibDFSaFtCXEuUo78nW9rPHZpV9OPnM7gUUZUhn6odOZoiNbxL31DArYm1NNX8jftif7fkGwmeG9y4GIwxH46"
    "LuIf0F5rEH/ujeLhYuZHWevSzw5CH3++uDkcOZvyLvEi/rzpPoEawdj5C9Rw4WIFhC3CJAnSAqbISd0vnAOXzwToj5P2etEiDJ9v"
    "bnZTt5X489Ab+s7W+Y9Pn11sXTZUf4aq4rDX2/xx8/nmj95s/mSz6+D3U/wOM/jc/PES/rhP7uD/9cav4SbmXLtfcEhZD7ty3crc"
    "JwLmdesy8RbPN5+mcy8C7usm9HtAacM46f7weNfbGTyyn23ez+5vPt3CEs82u5kJ/tYH9izyI2fk8sYd9UZfv365e0IfMCMtAtoa"
    "xHCRTV4i5N6o5YVeMnu++YM/3oX/oPM/7Ozsdvb2Nrka9nW6ZPLHb+P5mOedZn7qWtNWBrful8C3QzFoYQolvn7dpNv3wWw+hv2h"
    "AZ8sA/4miK79INXgT8TYROUA4E+4UD5Uy5qIoY7gPhN6N71JQH16vjkI4+EUBhkBpd0slh54wykjL1YYe8nAh37DRSSCCU+gW1oN"
    "fYgCOpQVBe7U6K6BZvnJsiF+ohLaCLmKMcxrGCUn64PEsi1Y9NBXhcWsZLNQoBdnP1HZVMcLsQEqdr+3af3nf1ib97k45xSKAwGE"
    "y2VefhmCOhKSqHR/05XomkPd2pIXzhjw1TqJJ80znORpEszV9WI/gr5f+qoSj78VRHBQvTl7d9TD7kiYd5Yfpr5lTkOGY++dXxSG"
    "M/WjCG451o8/yv2v0txW6EeX2aTX63Vcrt+aL9KJs/l0IAc8hkVvpsGt393enn/GLckDliBwfw6ebRYncRQkfyEqg+1et/DyVmhB"
    "n1WBt90gAgbJbxLWPiFERCrehRMU+CCYa4J7f3PkX7r2s//v//l/xVyr9aRmtK7QLFF/Sh2orkBl6QJYUZjTi6Wv4xDmogo2Z5TQ"
    "K5qYM4F3XIVGkFmsMMeLp1nlAyapSlygoh3r61cx9/yrPLAq6rt5H2pfjRMgktvbw709H4nk+NHDzsPOJiw3ooAs8PPrE8g8hH/d"
    "nE5rHSkhMTfNWPecP36Lg8jhXel28YRg0sJ0gm53XZY4sjgTDvK8hbsC+Zl6SeYvpd5YQCff+G3Qnkuk4JgKpGcOx2zmd88vGreB"
    "H3a/fO4+3G7cdPceNSLgqrub2LnNu8bYn4Q+zNumIlUIKL26hEMS/rWuAv8aTuue3bbaVqdN/7OteeKnfnLl76dzf5idIKvSsz+/"
    "C0b/hP9ZMx84Pbku18Eom3Sh1r0nE2Jq+ffM+9zUsnJy3v2h428/3hk8kfuKNpSd0yToFVC2pwk0bBGEnk19YujiYxyEYc8WoLAv"
    "STyFzvzwYPfh7qOBvVUCN4QrYuhbQxjpw23bGt707L1HtpX0gKmX0Pxt/9G4DZWf4jpbUPQBNIUld4tlLEV6esD6P8PJfrqFtZY1"
    "3NnlhreLDQuKrTW8S+1uL213p7VnPzvyUEhUbBvXeJ72LluMJV+/5pQXObJ5KtDclb2U7T6idh/nMzweDMbUDWO8sMsuW4xaz3Gf"
    "yw+3u8my/P1Xp80XzV8AM33efmb/oANAPA+Atc05zLl2ckIn5y1vmgVXSKIvW4jiqq9Ihq3PnZ69eX/e+gyb3roRHzf48XkbP7iO"
    "yNZTqIzCl/GjsTceyoSmwLd264GOQlVrqdrGBVVtJ/hbdv355g4QoE7rAVEmMaF69g9jbzjs7BGf92gwGj/igrJzZtHxWLJKWEjr"
    "3Z1bwLgt+JtnE73QqBxkFhkjONyzZYTpF8jX6BIWN8hSEl+nQJkwvYhpmKVwDQsYzNomQg59PCK64hHodJ78638PJ75kPUI/u4Wy"
    "wB4A7cjZRDo8CV4+Mmpr5s1zlLotMGMDD0+9nnPb4l/YW9esMtCqWOLWYgHLscgyYOuzmzksDH/YFkrTmsEIV0pwL4NWMKI1zHBc"
    "mIG7Y9CiT+RJxQIT5ZzHaYBtdr1BGoeLzH8S+uMMjrgBYta9J0w+H8w/P8nieRcYnCeDGBqe8U+NoDLyPOG7RLf9ZO6N6KmvbT8D"
    "/oc6qyPznSvONf00xOkJfWCPeWbw/rWcuwTsvG3depPwuRg7f8EA1RpuSmqgErSTOG9aTfIItntxbhI/hNPnyleHyyMY/MxLLoOo"
    "idOyU5wLujCJuWjCtThYpFgIO8xDu2/yFTWrgHOcs5edDnyKCRAkQzCbty08bnlpcf7UAJ9uwXD0XVqY9Hz7ecv23n5mXLk81/IK"
    "Vzpk3/PrDgKMlgE8jvW9HLlfoiI8uoQ64kdfsDwo/PbCENggaCkqXOnUzdW80vEQ1Z144sHsO8GoYcWRQT/8sLbDsJ10cuKHyCyq"
    "wt4QUUOUh4sCHhK5oIHpRAvwbjj1R72//CWO9Knn7sCM4APzZsMaEdf5l14PxpnKe5oq9BbOKj+kYlP6WSiI45gtm/d36aW+kH+Z"
    "mV2daYQM5j6dJwsfmqmgUGnhOuqkLRRmaEXxU6KblW9yYgpwuVKgUs9hd69J1FJB1J79+MPjB3u7T3Ka0t1U+F21ibVtuos7UM/T"
    "9tZefnVLWyMYR8pXZUEveSPV1NX2ZU6YGBKSdw0AnNEwdvUlMMHclYYIZxLDueWIyR77GfAqm1vePNiSQq7NxpchogKiezPN4sTf"
    "BHjZBGqpxUqUmCqhxwkHJVFcRoqI3NbQy3RGyFjfdeQ9lbKeKhnPnRol0R18PF5Ke7AAzwwdD7DX9iPGekxDKRacNAdXUIUeIAF/"
    "nc1hGAAJyAV1/pUYD4IAvPKvWhnghU8N7meAYoBN/o8/Vqc7mwIf9a0TjL5+/Qv13txDxQ5aPMRWmgx75tJtUcbW5v1gpBdEDHF4"
    "joxRL5ukI8hXsk4s7FKVNWZGzAuOqH4wGdCBnMJc+kiEfWOMLNoCEpf02k9MiouF8XDMUQoakzCKpFLBzpsUMjCE7VrA+XrJWTDz"
    "40UmE2Uxnj4g+kkSJyRaKeakGQIfVeb5s3kWVOZVrBxwx743ew4Ifv+VB5xtFF87Jonb7hVXU14ptn/8cb7N28215C99490Zh7N2"
    "ciEHa8wiN4EvlTenKAB61tsuTmg++zpQc6pkmScbVZPF7Zp5crL0PLH8qZ/J9eHchoXPza4JAKcFyHpPG/bKZbbuVuynJatCa1Kx"
    "JLggsB5qOeRqiBnRtqGcble0X95aPtwNRtVbi/eRuTbfPYydmnHswEB21Eh26hCL/1VolQ4nQBHyQ4ZnagmtIU7FXfcxgDkWUbzq"
    "ANuCDpCUGU6ymZ9N4lF388P707PNxgTw2k/S7pdNcZw0z4BJgPPem8+BitHT1RaeZ5t3jUE8uun+7fT9cSslfiEY3zhfkJXq8vIy"
    "+/V8swPV25sN5p660x9/nBbz7tw7V+yd9Y9RVWbkfsH1HrlipWlh3LnG/zGHJ47LqZHBvUKgdUsnjoN0zQWismuvD/QonbsAvOrY"
    "mKCIBzhPiS6qBpz56XTtGoKfwZ9AKA5hWZMrL3QouSHoxJ2LBfDlb+SPrT4+CfR5ahwU8btd3j5Wjx4gWuMgGjn20780m0qJsPnM"
    "5jUclAttlUsFY4D2rGe1LS8aQZ1nltctXgwRynnXu7Du888B/MChVMDsXlR0EO57yDci85ErOw7TFFjF6q7CvsDXj2d2w4L7Vt5F"
    "Ejo0O39Cx1ULssdajY0NmnxW6ESVWJr6hgWMHAxgC1VjbLEQsFCMRVa0SEiFl7JR7RZ+kl7vdZCMUFPOAgwZ+wlgIq4uXW0AKgy8"
    "vMhyfNig9ZeeJdqsHB7PH976UPmoiAkw3rf7J2cH8Le8WFT1Nzn1iZx7JCcSO0RDDk/kbziR3JaY0N+6F7Q+v2nrQ8MS5WAquX35"
    "9r4EFTj/B+0F+0tBhq39nMG1hj/bT4ANxssIClyE1AFSnqDG8jiMr7ukFRj6dxUNWH/9Ul3ZbDivSgx/4weWCuBfvFTiX7id4x9+"
    "l8BfKFj7IvvQvE68edeLbq4nfuI/gevhqDmAg27apX+bmKA3ghLDL4Z43hi7OSsePRE0EzwTup2tDs2NENa0i1BRRPml5sXAaFCr"
    "SLeQdbuj1ePJ+KJ1Z7u168/u5OxoGQ8gWVSErYkYIvGBrp3D0EvTnj1Elb8x8Ki2gT+wkHbFjbezPS8u5Gq0sY129evutehpu20/"
    "U0r7//kfFr880JW2XFNO2jj0Pz+5BBzo7JrSs11TysVyMgEn9AZ++OxpEM0XmZAR0ImJ3eQJoOPOtsQ5+ow09Z9ucb1vgMIkTIPD"
    "CSRSkuDKQ+S6QinBLo4YBVDFgUqxKPy2HpA0VZcRPsglCe1x5+G296Q073WdgN1X3QEpMfSH3vAb4DHm2hXiDpR20iu03Ditnb3i"
    "MIsIbz9b8lxZ1wXcIXa1HOeJuXHsZ98qxK9rkyjEGo129tokTaoDAzRyvbnb3ZMrNByM9vyO/UyXmdTBR9r7rfDF611tn5GO/3kw"
    "yzP4gCasUt7HHUAphv0M/7Um//pfCb4oSiGfAEwXHzkFZCmCr8RhjEwJIrstrQPS4lZYdYLUnYGF3rPMpn642rRtF6WCT4qiSOSX"
    "2I4JaGhupIRfmpmS2RbLIZlzMzmI35CBAKYDNefu0xnC7N3mhiu4uYGfwDr2U9oAzm+4H3qkv81c1TiJZyh59dFOyBJ2QvI7L3EL"
    "NVB5UJb4Bb4P4ZtZKQQKnI6sRpdXWcKxDxZJPPe3XlBHbJf5JqoSpKRKzuwTJbW8FCFgc0sg6CwaV4ML4BgrOva9f96b3Rv1772x"
    "5Qz4vKv6dOOMnNAfZA3rMkQhqA83FZqYPn/DJ5CUBgNtWFSjJyxZcs73J66bwHERwTqitYEAJ+hM10qysO+x7Zqwl4j8BbSFhCZS"
    "jHCW3JR420Ech9RHYu8lXI9MMbSeUgrPYtMCVsvLHOy6az0VX9R3MVX+56EPmOPgVfoApT8N62cvXPBvt9SF1yjiE5N3mSzmc5i1"
    "KQzVB2QXdgr6NYAyGmQldLtIvRlcNZH8IkHbbr57c9t8jVYlPhrSpCmM3noV4ETFwCIKowaoQK/4+czEC5j+IWyVnnV+0YD/MSrG"
    "iTW5bVj48IVNiE7lA0DhFaQDZ3+L+Y5mwNWwhNWWq731UxM4k46oCQ1A0nn7Av6/HgIWc6CJZl7Ytbasjv8AbmO5IZg2s2JMLQ8n"
    "c+RANdfIk0Pd0BJkYUcO2VUXJMjNYVfBFSsJWWIdZwGcxA6vpuiXvONwohjzfbHi582OHBYaszGQxA8mPuzI8FKCivohqVkpdMC1"
    "/YmyyE6T7FQsQAJrGs9mGVqijXyUFgCtjq14DLQm8SK4K+L+HxGew0VBoUEUZ/0A7cbU8gcN0UFCsWgx89EYoLI38rIc3eBa9XqW"
    "bs4nUalPuGrMi/xPNh4YqXRx4bs+9RWXLeCuIaQEBSAO3rXNLhHVC/BSS2Av5ErClwBU2obnWkk4zqIcQVRrxZpYTOIC1XYrswID"
    "STBHXv1hQ9K7K8xYAUvse60d4G7uEeITrru5lrTdQmXuhu3ifRuX2xYAUzSmCPvx1Ln2k8wESZQOFhsvNjOSfSX2r6Mvj+5spMoJ"
    "1cCdZgPFl7QcTvpxcMld5AluiDYAL7wgarCEtZ/EsWxNTHLeE/6lkz0vgPPnZBHhCUI00bG5kJAGIGREhAga9dCWUsCl9Kdw/4de"
    "0u9n1l57OVwsJqAOfZSEAVxjb/LcUgF6i6RlVyDtkX8VDP0U5QrCOICSv2gfmxYxWigWgWMoHSX2k00jl8eG+fdSyIM1FVOYw1Nj"
    "vjd6gotOc6tnA52fh34fNx/Zu+4+sY18HhziEwIB1CEwnGoWnHhRBAyANqIL9QwFiXHamnvZhF9L88Ul4w7gHF3jYOjLk4EnM18K"
    "nkqJ/9DsF9utz7SsYsc1pK+ptklv6fFoEbKNJsyuN4PZXdpMigrSw0kfLXvSSRyOoFpzZ/uJvVatNEqMmp32iopwHMBlmKd6acH6"
    "2dnkRIlgY8hbMkhRehSgTmWc3Og4V7uwuPdxqwEJct0VkLF9XHOgCICPjIw2qjAMJ6vm3qJrQxAt4gXOCL9rLp+WO9tgHvhU0Y9P"
    "8wCpgNDQZ/bbZ/fbZpjehFfXrZxD2lzLm66aRXrBtVfWuls+z+7SdbhriNxSjqpXyIHmnlSlq/KkhAqj/jWyGR+5IB1nkFZm1kWF"
    "yzAeAN44Lr6yOHZ/OF/00UoETrDQmw1GnoVXDTiUulbmOlhJsi/GQUXW91D3FKp2rU5j23p3upVC4+Nx1seLpbW994Ak7WSPnw4n"
    "My+UfFbE9hPIm+rM/gH9QfWynAUA/ls/gLE/4lz1kpmDrhbkadpjJxF8qPbQO4Q4L2NUdJz6gG+pqOB/BgYHztXeGaw9T+coHpJB"
    "GnmOQEM1eV9la0Q6Wbvq3OYzsZsfr2heGHgp4CNWptsI1pvfXAFHQCZ7lMav2vRWUDgmuGPkyUKs72wOZagorGgLPnlNr4NsYsV4"
    "v4EkNMSDDvoR+yvp2eSvBHgaL4WbYDTSLxr4FNhCQ2AHxtoQ2egNIcn6U/8m1SaDlbkwvwXTkE6cPBk6PU5voqEj8xHpYkcQPciV"
    "/BX1DrtvMG7QtGTMcaL75IeEBi8Wy0DZfKy1c7Xm4PMlpmlASYwYgbsCA0XH8dJfGAixx2mACggRDJhmdRQMYW+QcIBqiOt8dOld"
    "+iN9nNyZ0iSUmE0sh7c9+MsblhHURTKe46hZRGGii+IK5CR5aRU/GgHhdXA+RWeGdPgLty0tvUCDnLHAIdzrtLlzwC8gtYVCLf+z"
    "P0S1I/vDyf5P7/at32LoNjCsWKT3CS2UW/SSjpIRxYBSfSlFAR4Ij05Mw5sbrAtw0I5LD2nXuOPyyyW0Nwzj1NdwsYpZvVYccFUP"
    "B4v0pi9HhM+4S8oilk+SOIJTonf8/uQdjqdUOGcLX54c7J8dWGf7L44OrMPXeHOzDv5xeHp2avHhDgxMXjoYWYfHZwc/HZxYH04O"
    "3+2f/NN6e/BPmG2VjPWPPx4BPaMbDhzcIge5DTRRs9AVS4PJOv3UwJOOoygwxfvHCP0wQA8BXLIYkzYdUGEuEAy9WAK7mYtfXliG"
    "igofw6mEO0IaOp0JqCzxxByXa3znXKGC7nfPlLSQK84MuxwpDYeEXKIAmXipijM5DWh7xb/INkv8nvmZl8jC3rg8/QEqhPCqF3tZ"
    "Oz1LMYhX3CmggjkjdJHgTqGDpyRSU+R+L+Zeo/APzu4QRQRrLQsdWNiJZQic5T/hfEwXKC5UXf1D2DNKB0Y3J/5n7k017kDfQnwr"
    "qEd/YIoygeIhUEn6peMQ+6zholexxKAIfbUs3QzLRoHoZTnoiqfcdZIwMGS3UsAopJ2GPImM3Ezhnd6Vw2Ngnc6s9yfW4U9A6Q5w"
    "dt4LnJMoxw0ozHKtn/ePPh6cWs7zxvNG2wUmpCjzI4odz2ZB5hjHGqSLk2g06CO66MeiFAKWj3vhoUueYjkrqlev56x0R15uiS3E"
    "eg2rHT9EVzEV3KHBlUBF4GbjkV7L4CLen9JhVM/FYkUxDljP6a2/uHR4erWxiHWjg16TzWtn4thP6QpAfuzCeOiF5M1OL6xjgZyV"
    "IEWmzcHaLjEOkOEN0SMbpTXw+x/9928LskXRdyyyIVRgUbhPnAO5f2tdT4Ci0kBycZMoVOKnZMYGm11Fo2DkZdVLZ6MHNIFaG9Vj"
    "kQCK45HpVWMSHZFFNorMnhBCA2sShiU8xV0nd5wjfbw1LN2Tm/oitNWQoRZHbWosNcZaPV7iqyuXh1CreijCSVrfSy6vHJhTL7lp"
    "iPE10M8eHuIpehTk9qMecPVChw1qoExPVrKb6BhGVrWbY1sAsJsheU8hVx1N8r+zrQnZiGQ2m/Mkns0xk3/0kURQi3iNasa/UeUY"
    "gYoOKdGzgWg28OnB0Le1iZAdlVkIaIj/7tj4ToDZ1aBqASkwNKTOnglHTDJ9i0lGzqsP/XZQF19AvI7pFphLw1P/Ms2/CvcIqCcu"
    "Enl/RAXMYx6fbOrp4RQdo9DzTp4JpVF5MuV0TQIPGYixCM08IOJM7wLkl3qgyU1y3wZZPMV3kR5CFP2iFKNh0QbnmACxT5COfarK"
    "ru4dlKzsXW0v1RaJJ9hVuHAACNFd4BG5s3ZBBCTahjotegNN8TLq2Odcupj89Gt1+nnf/tZeCjkNQ4IFdty6OcGS3wgcZQpq8PPq"
    "Ic/l9awatgkiiQfCT1kFMOPYLMKgC6DeHF+b+Sl4Xga27otwVTulTLEjpVjti43emFjYZaM3G/iay8sz9Q3Plbn11EKvkOhoCQvc"
    "uYZ/igrUxqXE/QYol+8QHeVa6TxEBqn7PT2UYibsDHbyzuCzBABBl9Qt0BHpkjThB5Ki63OAc0HdvsY+S5plEqdrhTkNXinXeBYk"
    "aCtlJ+liRi9l9HLE642vj5wkGbx+GF+KcxG2E9/mqmREQrtjnvhzPNygVn7S5mkt6F3gJ748aYX3Xut1LuWjVog4YEvn3c6D9oW7"
    "jnhSMLPeAppK9aO5qp/kz9aQb2FKi4RczE/ayYBlWMTiFg55FnWzXQWsxDjxxGuyuV+QcHlZxQaWB5YEEBGE1MlXAuu560plq7RB"
    "JKsC0FEOzBMC4HfQE2OrvZRRFiDa6vk+RD9w6STz8cEF2GOURaP2RW8755I9ZJEHZSAqf5ASfnmu1SSV8oHrWs8EoDJjSslwyLPq"
    "+lWMxzY+iDv5O/kApewd19Wf+Iee+bwPve24hdc8enjPD8Wp0PzIX+sR1m8Aa2DCGpiwqG6MKgmoZ0DKFTQHUI1IaKf8liHJyEw+"
    "FJz/BpPRQWamgxfX5Pw3/bfM41ZcE7lktxEW/W5wG6h/YTCtXLA80/Wznc84QdSJBvYLGhB4gTIr5LL6LGVxNOqQM1v4UB9EIy8M"
    "ncQ+95q37ebji/t2vsslERZiR+48caLIJyAnN3Kkc0yULt30xBPJ3MNXD0QF/IWiywa0hrIMX7s1VmhYSOKrraa8SjTQ6ThdKKgH"
    "5nRlAn0wS54ZxR0vYJ8H3UDYTlAt9wLFqfSzTA8qGYV0OLn2oltTu0d2FRlc7Xw4N9vqXlRycLIS+v37Ro5Fq43+J6trix5LLMeC"
    "51jrooKNCDWI6C5yLYhYcClEXtwkI8F8h9gF/IQLmxfCPnbctZqhKvhCprDRbCit4clyDR9t2gTs2kOA0O0+bAC+g4riBg9hS6UY"
    "FPZCZn86c0Iv65AwrEPCsW36Lckx64ejB+2dhx1B7OdQcL6NBAOPBSwBVxcCA7ummLYtnuPmFeW3kX5jNS4SlopAP7AIdM1Vpk1U"
    "AhgYB0BuWduu9de/WtswbEofxnBgdyBN+9xWn1QrzGvpM7MNhcRgRWkPiyNNhHGLcaW/JxkcO4qnmcT+xGdNIC/UlH1Q2kiae8Ao"
    "NZAilU4loVyGqwq0CyurtxKUDwnPleVqL2CNqx6Dx4s0FepBfOwjyO/SvMx7RjCfoU4HeowulXt9dG9EeilUbmsLy5nIdm9kjTMs"
    "giXElN0u4mQUEX1B1lc8cstnK3qKqjwLdK4Uy9UzpQNU7tPvCZTQB64hw13csx4/VtScT/EgEv3Q5pPFyL18N8Ey8clLDDPn52y/"
    "2OOSlLvFyziXX3H7zruos0lclU8TA64s/lQSKJVgDtlsVU4PXrh5RPxi1DPhV02c+GW8aWIRsbQRe0nh/aCz9ziNFtrDwQGeLgZ4"
    "eP8POL0tOrshp/4AJ10+W0FR9X9NVdXMxDnYqDcj7wZ+oAyC4Fno8Ab/x2mF3rLE36HRGzJr7BNhpLzZ8eWdNrb98GGb/CQ/fCD+"
    "kid0AP3hzcn+qeHw9jKGq4h0RDtaJMOJ0MHW3Fij2bk/sgISFtqHR6fN14kfoKisXCiLgWgytCNUvhzXlqQrqzf14/GYHERjs+XS"
    "AtUR5UjYR1eo8F//czjxDcfckYW+gdilcTRNrVGCbvkLRRLaFnjp8YeTrFyI1MTSCRyL5IMYpVzA2rHXRFaOz8uKZcOCH+An/C/P"
    "41XGrHf8S3PtS+EG2CdyNDWnOZgNKCNDj556tzhgCc+SDxe/6SJJDTfjmTfkcS3GmuNhCoBAHcQRaE65CakIHP/KnXhH5Nz478dv"
    "zEkRrX+SD3R+MPbNEuSluYA4Mw8ovkfidLs4ffAZZIsRSTvf/Ot/6atpuFmOUOugysnyIpkt87HsbnCwheP++5Oz3Ed37vq/S/E1"
    "dh8/pvga7QcPBTCCvKKICpCgFdvb40AdbVmI3f9Z3CMoswf3zEc7DetR68GjHVmoFLigstG7jf7pyzcHhy8odoQtW30I3NDeI7dR"
    "bquz27C2H7l3sOVP9w/OftHCJgB5GqCl0cTnmBe/Es4FM+sU0c6Yba0o422WFwbkLZUleM7zLmCL+xwpgb55LefX0X2XACQSxcku"
    "WtvR1q8dA6DYLeuBpO20CmKpi3W9Wt2TmsaLDfLmtBxxI7QuvnQau+2753A4A6k+/3XUulBgEqrPYLYNMLM4CjBqylpgyEysBpBG"
    "zGEwIkgKDAhHg7AvnksoOp0XNLA0mQbN1+Hhbw2k+1wANc6E5VC184HRrvqEwCqK/luCVBqLwwcCR9GS1LPYaH48VIIQ58VyGKxi"
    "qpYoXw/MmGbF4uIxX2+GyXGxYC3KL8Fz1CTRi6Kz4EIRdfLz7Fae/VguPxS54NJjUVaACeTS1UcGoTQdjVyqcExitjhfOV87Yd2N"
    "o4PDd0QHgTBhJsWi4JM4izk8BP075iAQdC54GReicyogPgaQjA4t+vcmXtBHkE3sO6VHlyXA6KPuks4w2ra9vxgD70u2JWTrAz+s"
    "TyIo1KcAg57BHHCIICg380LgRHmilOEO60z1SrylLm259D0EnSBziXIerjjBS0GehcyvFAf4KGncyTlqHQDbrOmylRAdEflFiREL"
    "yuEW2kD5XLMoCYz8BXDkwuqsbWRxzwJg8HNIlfIZFOLgjVZ04GlPH4CUZfhSskSFLvDiKZJVYtcEdFEtrYAet2CCpcCjANetrAMF"
    "ehrkyjKVq7OeAAW7pMlgoEvL+mEKWCXiAIyiCEb1qNxqLrJRVxFxdeRpl4IXf5GlpoATEPbUy25h14ceILQID/iOXuNb1iuu4Fu/"
    "0F0VLT1HXmq9B1IKGyRU6M6PofqOUh2o2QHilkp3bnydFJcudTmeLdBkEu7oAVBFFPYRn5OPnCvylUwv27DkRZJKGPNgiBxHSvSp"
    "pIL0NBxZSIBMPWO4pUIf5aO8hwYr8pqJ10fAad2kGKdUvAgBK/UJLbtG8WVXPQ/RNLJhfoIG+wu0u2Uj2ZNXp5TLX2hR2mm/bPLk"
    "o0IYw93O5927LhMZKa2QvbDlwKB0SXIBaaw1E8/HJHGoUCKgEZZeyUUNymS5BKZIqYQuMsH0Uj2bEI2Hz6VTwEPIoHwhm8Lfrv4G"
    "7tjaI5saoCu0pNW8/+d/qNnuWvdSFAMhqA31nHXdCsWV2nhhVwBL84Sd2xCbWxcGaC2+iQeDm+75/3h68VeUKkCFBraEwpNFlPU6"
    "Bk4hjVDWg0Ug2tj0oSiLbrQYJJ8d/UHoZZl469P8RCEKxmFojf/1vxOLHEOMgW4A92uhm9PmKTo3allHvp8ACp6xjgCsxvtkhCqv"
    "Cr2kK6JehSsiyNssOmPZlJhGroAQD5RviXIGO7oop0sfHFpO5WuPTfqZZPsh/JiU+5zrs1f0tQRcAqZNOvGySrgkgdmSGLg1D+gP"
    "+4ZiU+rychoj/IDuZjH+oUqukIMiN2G94GCq4wzWxC5J0k/fY7DJg8MzFvjYW3lHGla5h+ig7DIgbmiLPJMDNhGI/Q+HpwxA91DH"
    "wKpc1qmcdJRsXY+Mz0VAOHr08fXZJ76Yi7B2ubBCyUE0WYkm4hDXAwo5xdKKXJwhpAMiHJcmRlDyAU2Uwuw6B9Ri+QVqg3NILSMI"
    "FKpzS6B4zxH1NdlVJCNWkjraaMS8KCwEQdUkHeIaRz+FjEj5oZhhKJjCySuZyo8RENtIUH2PQ75ELYvZZmsAzPUgK5y1teerOEhN"
    "YTCeBqJHdBAACCwuhVwircYRgs6WkCKRxsNqj1U++l7YKcFQvJMwRRcPWSPgIPDs1flbFwX+DwoPgyabuQQoHd0S8daAkQ8OTwSg"
    "54B4bIM9oGvtl527X0d4Db/jS1Y8WQZD75hQkkHnGH04tXNbcuPVBK0nLbbzxMVof9eDidJLaMPkA6Cn/GCiP5modug2iK39VTPk"
    "JRl6Qz7JkeeIBsXdhULbihujsWjmxSW9cENOT84yQqsJsKrfDGRzFY8DeldEq3WSfwQpC8MlgwJ8Ck90t2INSjqhXTHJwKgWN1Hk"
    "8uu5ejQn9gV1dx61DVeBIk6vYG4YFjUrMu6LBwfKkX4ASP+dzMXl6xMQjh6/0eEgdAay7s1Cahys/Wqhoxs01480TbnSM6GuMYcP"
    "eN+Ejjp0wX0zU80a3CW8dXh8hE/UYZefR7RHein2ZW8j3EBRiY5T5TMhl8TZLBWkxGfWbrvirDWkq0Wq4ly7uRqbJqDWDzQ+sdxV"
    "zcPe3KtoPhdIr2hbP/H0w5MOVLcCsinHrnyKZ7yM+miHIRRQtGvMa9pmWLt5hs7gQp/Yop/jBEUKLesntt/wrWPaL4DuOJF4bXkt"
    "pN7q1Lr1KEwNCnbuFFlB2XhubEKNlzSJK81NiorDdKMQTQAhz2Bo3iLMyIweG3Eb0KxrVDhHwBekfjof0/2F9WbarlIgghPfH0RB"
    "Kh8stSDPbmEM1AV8yhV9AP56ljqmIxbyqQBlNDArBsYmG9bM++xQLwXUCu0h0hzqXLjn7VzJRnb/HBu+EPo+siN8g6W5kQe6cPlD"
    "pfg6dS8VlycxN/UVjbuNbFjg2NU4ccg8TlrGiWnBoCXKt41Bq0QOrh5puxJfZMoPzgv6lNUUqmEdRiP/c5FaGS3D9WgCVxFxj9bb"
    "4ovxjFALKiATNZ3ZwrcT1eFgOJhJGghSI3FElo0MUBgDmlTa2OksjcAa2mYfYCQiFnRe+cnQS4mVHUxF0rBqw5e4Eeg70MY9qTDC"
    "HhvJnmAqvVYJT1+X+DjVIwCany8KtY0C4f1Fes1mng3LEPk2rDf/+p+LMdpJxig1hqsPUAn9AkmQS139wprLGOWXI3mTj6TycxmK"
    "eDECJZYUwTntO5MtqXSEFQj+iwUTnuq+XW3oorqTYzhVP7cxwb7gUzWfBbNf48Hj7Z3hd/RLvr3+kU6ZEnijXxyd6Hv65fm0pn+o"
    "YxIxCmvoDXba39OnFDFLXLGl3zctm+VpNtHvZ9Y2MLDWg/Yf6D03V1hmCsh2t1GJx0ZZ9chAN+0+x4Jz8CqN5nmohY7BxaTxdb7j"
    "jhcJHZ8n/iX60FnMrLdeOJwk/iKbkGAQz2J0Mo2O5MLA57cJCvZGbqYpjESDZLR4Z6dcvj6iKPJFEI5yJ9TxzO+HaM3Gv8hqHx+6"
    "d8RDNzsh8rI2aeaxll6bdfWw5KPW7h5GOWg9gCyoBlmd7dbDtnjauMaDMDNdduH4caXVPGj+RIrGHdQz7hSzpFjpHC7omX0hzQVk"
    "GtzjNQH7igPhrX9TZeRROnvJkL1HfWUMwwRDukmlooj0e3Ge6KUD2CP+w1pROGeUACPhPx0dv7k6avZSaz3GC7Nnci6VOzw5Naw6"
    "1TDruiVN3iWgzRUWWtgqATYYHGh7pFf5WWpqQvJ9Ti5D0vGDIMmEAiTW9oRkHRJKErATTTGXmPUo767RTYm7BLez3cgT7lOCAoh9"
    "aYpFKALUe6u2gAlQdFEAxP38+UZNv4ZAnwHEIyjqMAgEjUYKjtY+6oE+2lU10E/RY9QvdXgYODyuks9BoYoU2NMt/jMq8TfExw1+"
    "sHYsERpz15XQJc36HOAR/YQJ5Cqx3c43YPSqrQSdxfHqc5dbf1CPc8Okz0A+P+OLLfxF41DadV3RdZv6jZ9yDIKpv4Uqt6KNgnqN"
    "Qa1zW3tuFw2v6AcGlQcqCt/chVvZh1vsBHK/6LCHHScgBaAb1Z3myI2jcBLtJ1ExLwSz0aXAnELceGcKB1DrVHtXGgTpRFlWAUj+"
    "5qAH/FNIyB17EQ18OMMi4BHLXCEXbmjcYVbxMF18f8P7Z341Ozo4OT44NpBESteyykOW7wtKTGd0hZrUumz4W517SQpTkQVpUYuz"
    "TtCpXlEaLBoRbLvw3tEzRHua6PfX9D6pckg9DlPLV1Rfoui7IHWKAW42UbiFitNzp4N3E6mTK7wskWRM7wgmYQ9+HX3ZuXPh18i/"
    "THw/fS4SOw1IznvFtxITBIU3IGNJrnMfwTjTIATSlflJ+vzrdPZV/pwZg6Q7SQHcrwNn7F9/TYcePr/4o698A/kqrx9fh95VPP2a"
    "Tm84UBEAdJ53ZdPu8xw6eTwxgWMSWh8tEh9rNJ9jnbwGqrOYFSBFTk9jV58J9pxiFmZZjCi/fXceJsOL58XZ60sfZ7nyOybnK5zf"
    "A/mWJwqIVd02HwqnUl5mz3JmwGwnvzzrcJBqi5a0tYjKvaN0zXuVUYy+FEQD2fTqqu/dgo5BDuu+FDWaFWqopsB0IHMK/xu6p5qI"
    "FBxh6Fti6JikjVz73HbZJyxtDp5KuwCrPwoS4RfNgFOoRxLMQs1pVq64vaIiLROSebWMOlSaM8jVJk/LRgTHoeNf1U+6SLy0qVXa"
    "FOVh4htXF/E/rwSFcT9Ulu1P5p4YmF7HrFQYFu0YPOjwbwln6LCiPWU0eGeQY3JR5CTetSTHAll18TmqIhRUPDZqzcuL1LSCQgJ5"
    "YeJImxrJIZCbn+Tv52/PmKAp84wyDfl18HesC+SjULSKmkJzL/d/fv/2a2UNIcQpWAESBXx98Onr6cuzry/eHn99//NLlzr96+Ar"
    "QTOAlLdTEk+EHfZ5d3u3ffHfi//fiV9y29idtqUTTvbZbpA+epR/DP/ZDKlAGfOqAhfdqg2oqfSQMNFE2GtU1Q3JvFc6xwvGY/Eu"
    "heMiw138gYa796ydB219cfDaghUamAEF8berQCtHXA4yKMJ1l+lmmVyOxcybUfbyd0csztdLteBu6fWA4CwrZTJmYgYA8nle/kL0"
    "Vk9y6UWkkn8zHljNPk6zNbpYLNQtvAPq3YOyFzDVevcwCXv36Bs6J9F3aecqC9V0TpbVOqeSSMi0vHMVwQQQbn+Byh+RP5mhFXmI"
    "7jLpTG2gSpCJS6hqJFAJ1YVYx0qcwGtIf6HOuSpPdrt6e1LGrfWMDLKACwxHeF9AJw9hMC24EefcOsM9aVl8bmPgCuIruILWkfxm"
    "OvVv0G2PPw4+0z3GEboYtPPRkIUoi/oUFEB905mrvnLbFosT+NyT5jGWITC/Zr1O7htNLPSlJNshh1pZhe20vK6Kvt+ncuq4kxOn"
    "e8vVKtnvDs72TxQ1oTEWzMj+8z8kjWNDaOm/wIvQf3swN5ckmC+nMVxGYhJ5l54ri7JlVefi1kXF6Uy379koa5CvTChdmht8cbc7"
    "hv+6OnoSmGB+/rCrVeJ7a2f7YasN/9fBZep2O/YyTQ92eRFgLKnEr3IZ4VE6GXHKQq1g3hc/cRT6g1EuE1xBoRlqC+3xya95z9rl"
    "t2fRHIzEaC/yM7gbT2F0j7dbnQePWp2Hj1rtre3dZaPTvbTKFmFHhnE8p5CscpuO0rKbO/GuU+MGTOpv9Sk+IWbbdY7PBCB3iVhW"
    "+htDDyOieIXTXIrO67gll0N1njo0yOb+o0Thhe0bXZZxjKHqOfGCZJh444wimtZOB0EorxklKxomdQL3X52+6H94vf/KdJb4Z7ha"
    "o0VHl/cAoEqRiAIUcWAIuUuoNx9PjtDzyyIJ9R7BZ2UHcKNDnvuNPrRlS1IzVYr2++hA3UE88ZOCcvSrwE/9cOBbQDc67cftLcSW"
    "dND8Ow2RYqHgGwgpqYqwmuo9kYcH/QyDQYueCtNsQ0ln2fcxjkJfNQxkYNZonfBfLNqwRMjd3hf7Y+onzf1LPyJ+Vnj8aY68dDKI"
    "vWSkImxudVptW9MnINc7hSbgk3YJqwcIL8E75IsHtve8cg2UO+nUwTK8jbZZocttjXy0CHbEJiMzV5J8YUCoMlagAzfUv+QlQOpP"
    "s+M6Bjqt6bAarUFsEmAKJUU/SfAldCA1ZlSojtxvnNxkfP+t9knHjD4myKhHpuzaG+b28ewEbpmnOU/5zKaq4mHQE6yo9BGtMsjV"
    "XaV3srKGSZEO4sEwlP7x/KiC6RSKVEYhVnBsr+E55Vv8k6ktSQu2GItTWzZd9BZQJMpa+KQvpnNFIXtHkMK3toQ58T+XABY8M6Kt"
    "MtUtpON6dM3VQavuONJTcWlYt1ZLReYVEC7Wr4V3OfFelOULFEVLkI41iDWu32qCvRo5MA4c2lDJHSB8suf+6/UVFofhkvUtNWg4"
    "j6DGSsipeYsobQA9r34P1PrRyTFsiUuKKmeDOqJV4JYGrRK9alGqAr2Kw1cYVhy7QjItAxPcO9Nj6qL6mUNHMJ1USvW6KgzoFiIv"
    "sPHGWoEHBE2vjjrwfxYJXoHC9UQH175bS2wKxESgXU4jTDwslM5u5lpRUUp+okZlTb3VZKiWshVKVFA5s4QwdpDPiOr4EI4cTO+W"
    "+iTJEkWAV0aTyCrWDBK9jOuzE5fL3dXE1iOOIp1zUMjIGcbSiRv8jWIpNBbe2VitD5OtJhPi09UecQAFgpF05FbAiloqVERTArIC"
    "LyudxNP8CL/m5M0cB+wAuAaGt5EucgC7SKm7ob2486qQM3f24266Oi/8n2vZZpvvj62X749fHx2+PMPmXOvVe+vjh1fo6v304MzK"
    "enCIhIuRP2qpfuRJWr+0ctBJu4Tdeb7sf54iB6Ol5CPLE8VI7RL25UXUJORJhHQmIjq0TA2FJY01j5pSOdzt1WRD6cAXiX55exVL"
    "uI2Ks6V0qJitFeCovSy6Vsy/ki6YqzJpwmSu1lBFTIBXB0cHgCivT96/41AGn94cnBxYqIeOj7UO78dGlYN9bVvH47EvtnS+lfPA"
    "fPk5kcSkuWp04RS68PLs23ZIRYeBaaYelwhHw3XrQtx9qTkooJvnbTyi+TDAz86F4gLwcxs/mZbj586FYh7wc/eijmJj7t5FQ5Jc"
    "/Hxw0VCEFb8fXtQRU+68NBVDYXN/EqNdFF/fGlZ+qTXdpJIxGBda5/pefHgz2QKA1rAGN5mvy4C4CTT8qr+AGvEI9CfDeOIag/Km"
    "GdnBsSAGFhOtY6NcNsCy0Uns4+syegNHjUa0R3oHZBodLFCcL6nTiBbEvyzQ0rY6pLC0SULEoR4xItvcF0FDvtHwSsJsa8Z4Zdj4"
    "slewhMaiFA4ZNkrTkpZQD3RTLeTlcVsVpxABCbMJVezcxmcTYX9dzBLTTAU48hOmy5hPE1vTEhQ1hP7SBYngyLKqUEO8yb1Ek1i2"
    "uqW1souoRfWWCGukrEbD2f9DhTW7y4U1uYRmty2dD5L7jLG0dJGmVYpGQjMk+NZCymTZPO1ubXlXAWklXftw+cQnifiKjGqRL98i"
    "RHgejNIeqp39yCpMvcS71rUDJKTscpzNW9F12opizyNABCQewHxdUSMpQ9wC1OFP0io++8eZgLdMAMzm73UUqni7VRQIZxLSCl7N"
    "5URhvEcHst1Wn0wM+/2KNg3X68jSQSrtJ/k0Rmha04Jtb9S7OK2AryqKH7iTQ99P7ML7XOkuZJjRGori/NhPeuKkZcJOFdRWzT2w"
    "K1VCrW1WIWQJqX337yUYpiuZMn3gn/X7viocELHNRCXp0Y/eyxQrvKlo5mbDAi5YZ3vpXc5ke7FyzkLiFzIH9NqJc3yhszTf04/s"
    "D/RCxm5FNsVt1AUvor7yasjCebq+FOp9iHIMGl146ZVOjYKIg5TzacRi3oY0tMPjNp3DeZAfuD8DMR1OAn/A7kZekegqYCO+T3rA"
    "rpb1Arjj28XMYq9IiQj79nE2gP1PeuziVE6hKtsm5OHstfBI1IHKwEjk66XwYiNK2/dGzXtp69q7IrWy/HIgLfz4JHdLbznUTOog"
    "aJ1XXNVS895oZWMUBwgozzwYKX82WsxKOffU9JIIZDpmGiHShGRIxczK8gBnxWskxsxSEB32g1PsbI6WhShiVXG1EIT0VeoxM4YO"
    "SSPTS2n1gATXj5e4+hEwm2+GhHt/8urgxHrxT6hqHR2+OzyzOiLimR76UTw0kT8TgeXBKI89WX0BMhvii0Uw6qlrBYJYchUCVOgz"
    "5+HMh7MGxUMoBHOXvnrziRjYJ4evX2sLA8RhMcwA5YZTx356aKOSkXB4DlD169zA/rT/88F4lln11d+8OYT/4Xv8A/Ll1eElpq5p"
    "P62/oq8vdPf1wGgAmYKlfavoFo6dF0SpJARXfh9mR+Bq6k8pEFfvEc9Rr/MAeSNDXYGE8EIZYbm0vXhZuUxi8cBfGRZCWRyKYk+t"
    "RxWuozWdQ1MCq0JlFKWuwmGRiFFLHF9n24xNgMa5mhqEWPkCMyIApL4/ddqmaLwytk0hoIeMsav6mSbDav9jIrAH5BfCelBQIfhV"
    "7bUsr6ICedS4N5twUANUlotyVANMk+vvVtdE8CkQzDh10BCoDUcSXIUYXk0VQDnRL5x40S9RY6Mqog9NmLjAHbx/XRfQp4gN1R7d"
    "1FCN7QT/I9NkOdjaVRaDlAhZM1Qeoo5ehm8V3IOrcFlG6akiUzIEDtqaJRMvHODlG9U2tN2GoQ+1bQWdCPEHl6w8nFWRUlRmLthj"
    "mCifhW99c1D6fQSU+nNXmcB4GTpdR1vHYOBLTQ1W0FoZj/H0bP/s46kI6fhvjnct1ePkdvSjdJH4fS8dBgHxMv8lUbCNWfsDca/1"
    "mfuW6NfLHqJWSp++GCa0BGvF89QXZSpF6rdSU5G4WraeAuYi8cdjhSxKE1EpnYl848Ym0nQDzyXqfqL0OZc0w9MYkEj0vAQQmTJJ"
    "YFj4QiMJk3g4IZNEFd7BgM1iaL1prLCkMcyu76p6HTaUF8wicVSnL1t7dpHXBC3Ox5v37w5I7ko/UOLK+hFqFkzD3jyZbHsrgsEZ"
    "GpX3Wu0x6Z7fg3+rj4V1A71Rx1ecCuUyMpi1ZhPxmSQ+rNiqrXedjN/INqX8uGafy0/q7CIRm12OaVhCbExjJEtHoUUIwd1Vo8oq"
    "zNc3NAcnNSULnkNW6Ls22C2RhqzmywwsckP21iCFuVxZ1zlDiWuPxHot/IeNXjCxIlaguouHntBzKJLYjZITy4MZEGXpoo/smBdj"
    "8VbFN/Yqr5mJUy7mnnelrymOA6RKhOiRIRPuD7SKfLOyDfk0adH1tFKcVHoWFV3JlwaZGqx1ruBekD8px+Elgp9ixXPMUKYaHCMn"
    "Iz1U0YgXesnMEChRSsHWDUm6jzdCRayvyQMk+4AW3hXYKSS5P+jC0gGFpJnHxwAhDsu1YOt9MnB4YPZkZ3hmYKWNhrDrVfoUpArx"
    "RZr/kjGs8PjDEza5RQWSgScsU84v7uoiaF/oHIwRqnpjLU3RIXlCgH8jf5gVNIlKBDghfK99ytYv6cr4ADXvG5bhpodj11PYehGx"
    "vqHbwIiHOlxx/eL+6uD0pXl7V2+U+i2+FBn1ukyLBTZptglfKu8Imlmiet4TtojqfU9aKakXPmVPJB75qiELuz7x8ift9dRTn7St"
    "E499JRh3DX5+4ce/wjlGkdmFa6mqZ1MloeSZxuK2mEO0PyveIoCp7HvowJmclsJPJDPCZyf5/EEAa1w75a7N4eTqjAhCsiG4kwdB"
    "Kh/R8JUWiGfV4Vulal9szRQ6l2hFsWE97mlpUhP1QlHz3FjEPq5Ezls1WyEpiKVmqmyIqgKtsiFjoVN6M99s7VVvSlXVcG56WzL3"
    "apRNrMr9V6R31U5zeKuJzauOgSrdIlWb7Rkrp6GmhtjGTJ3UJtYgcJJsVtvWeiuctrxvvLMrTcUkbLnbHd7u3zT0qzEOHV2hlTvf"
    "qOps3YxM4U5/GScBnWk/vz6hx9pvgSv6ewhVa5qgWmjjjaSrakO42hu6MWdZ1ULebZQCHFaSe4HCZExMZNu0J7a37D+CrwJdV6On"
    "tJpFD3PKXpbCFnCi5ry2why2Cnv10ZSOojLm8oG0BrLyMVRCT4Gd62GjPA+50ZWrx49L63IX+ASQ6fJ/cmzCvlxIDwhviHA9bLCP"
    "Xu0uj5pC8jpSpqU2HYiCDdG1hHJOJKsYuq5A9BCd6zzYbbcbhTHrJ2xBzd5L/HIY09/8/pjVFr7cleKbAo+KTjHJvzLNXGXADHYN"
    "LcriKnxjVFN2odbTPA5LWNsVJF44lTQ80uZtN2SficGRvx9cEHWTn48uKk5eNUfKUZXw30seYMv9EBOnu+sUFc4vXAlDtGjWVkF1"
    "q5yXmsFnM5TQ4qKxc0U/XwmceB+3JfMtgBI7D9ptc22FS7rq2LUsfbpM0JECgpXjKbn+zH2F9Sv7I0Gs7g/dS8nRnfAKShUKgKqE"
    "JZ8zQzbhK/qSV1a9M30BVUxHtYpdrmqHXvTYu14N9RG++rpiLDWl2AMfB0bOO4eS5bbyGi5GbD0rlKoBqfwalqA+E0adhWQU9j/T"
    "W6oBrDmYhFM5D7pIDpJo9nG2jRhMKquur8I3JDo8IA/2bDJLt3Cqx/yGLLYE3J25kuSQE69V0Q0gwjaF3jl+f/b65ODvHw+Of6Fp"
    "KCNicfsUHj3U5bvSySgx3uxilP41K7MzshLTjOKJvpJmFDJJ/oBrVHGjEOA4H8N8w9Wthl6ZbRBdYWtwRUk1KHxWt9nPs+bAqhKq"
    "IVhZAe6+peQrWocquKaaI0TGkumJEhTa/NuHKsD8KeMsw1pjkJp/zFz/yjQoLV3dOL5tyZ+kTqjZ5mspw6IzLVJbWXmgrFZItvaP"
    "X5FzvMNT3D7W8cejoxp2q0pxuVyy5tRXgyvZTjneSHG0upmUsEMZseBD2JyMYCnu3CruY8nsLVOhq5SjlT2c6miHPc0jdLplcOc2"
    "K82QipNhp1pcdtEr1qfNZG3h1K8iUpgoUK/Fpkv8ymc9Mq+p748qYx8owsrneE9xAri9JrcuW039m9gB7POKA1kTX0Z6n2hAJXlm"
    "NQz0cV06NWvK5vLQL/V2egFejPzz9sUSWz40BBNP6Khq8Pgh6xow19O0nHxeXPSdufPArbs1sywvyELf8PtbO967Cr7oYuXJWsnx"
    "nzcfdS/+LWx/pfSOvVX5CZ8HmkG5bOchU4zzi4rb9BryOhN+BVqP6E0c5Zoi2Fw+QN2tegGHQ3zqFC+2+suZrLyrXUYeXzT019H8"
    "vuI2NCTPr0BSAS5f92IeP7GVxyKfJlZsMMZlAZOkzzQiYt3ypy1tlC5d9xPigcVk1okksAhOqU07yo9WIqHqc+Kjrp1OO8cYsy+8"
    "KZnAtYZhrApKB5hIMIUgjGlyQX1yrUO68pAQtYvvLd9yCnzjCbCU+q9l+F0pXWdtj6IPF82/G8mq8fTFvw1Ll113dfk2hWNBObj0"
    "wWdxLL0uHZ8ydFWXXkJ0z2tiqVGbXPykAOlXvhTelR8QdZdqOCjygCvGZvPgsFk5St3AgDl7yFWOX2wWvyEW0w8CwWhNf3knCPNq"
    "3V2iIZ2XndUUQCQ4VgEh4Rul8FhYPmkMhQEWnPB+K0Ax/fnzouignwpbl4Lb3tLjCuOLeNehP7kePs6ywBmKJKFq0ypIX75USVkf"
    "5q8eZmmXPemJ9zVerErYYkHXhi7Km/ClXRe0LPG/MAO67lH1djKePN2KcBACF3lL5YiI33cb5RdQE15Z6enPeVsrEcwisdTnpP65"
    "rThIrlXcbRKt+uPQu3TIMsHQMKbestsssiGBmcG/Z/yXJ67jFnEzhYuYUqfDhkXMKW5T15L4tgkmH9eA0bUPU8sFxGuZYxhIz0YZ"
    "FbLg77DTKEuGYU7VkJgKtO2SZNiMTEFr/l8yfG7rv2QCxLBWT0HJcGDlXpF+pgyaUURXNKqLI6ijURTybwWbIp1Kk0JvQN7JkbsN"
    "xjBxum2hoD/CV15/GAZ+hM5o9Vh1GFtrt73j5tH/2AwQlmISc+jQD+9Pz7Rop4N4dEPyFS4IVLOPrTsp6mpmrOdZMLoSBF8qMtkG"
    "nSd4NMu83fGbabEg8BpLJIiLAlQg6vWgFDUvGa8uIQ86SevxnyrtsSIkTZlFZhHxpQ8t/dyOp6Zpk+b7ChZTVhC0UC5fndszAy10"
    "NDAMNXnREn8WAxeKrvrW01PN3bgsRkFs4ibqyoxWIWgKl4Y+nn/fjZnfcJTKyrvud5DzssqQPClp7Fb5wU23nknZeqao37OSJCib"
    "yWtpEJK/0uKXprMuliCOMx5DQxR1a0xJRG7t9EhqJFfIkZpDswCowM3c79nU5BZagZHWyChAJPFCoeQ98z73vUu/11a4SrYw5I5J"
    "p15xMorokmRoX5eHw3y70C7EMLQAqViLYYmyLTQArlMfkxDKrJbMqcawUZCIVpbY4VCYTKHfBlXDIM0q61Up7Msh0KPgn+0pkVZg"
    "vSPkRJRqyL36h84QeqvCiy45T2hhcxP/s9M/PTs8Ojrov/uwY6iNfmEz+ubLOMqSGFlAuHQ00yxOiKXbHyJFap6grVrKmRFl/KOJ"
    "WWHzxQJ1YsXrUBQLzUYx3SU85BkYz+Y+hsNIJwvobOt6Egwnjs3JtltnoMX5BtsnyamwxOejhvpaEy5MTrXDs1TeYtSF3LSfgr7X"
    "7VvW9YW77pR8GgS9AqLcBH44EuuRI2ISD3HoiwH+Qj+tH8ggwujtOY8VprkZxpehf+VT/C8f5WD4oznG45UiSEfxgFaAk0mno/NA"
    "hXXJObMmR6UmIzgq6w3pm35jWG4aggIym+9QzqDr4d+dbYp63bQLkkfYbeieQB/N4YcD1JeA6Uv09FcHP+OzRNFNTKXwEBACMBhp"
    "W1noNwjj4RQNagBui5uXvil3H1U+KiDuUK1qCaJpf2+uHVVbLrOifkyDkopGHxZO+nhF7RFvRhG6BwM8t0wvJRpSEjK5a6KlTmlg"
    "vXQig/Hb/AWFTD2C7CbbUpNPmxkpn1tJFva9IBkgfzTx/Ogys9ATagon3d/gv3fvzs76p6dIVj+evbQ8zX76Ow6R76Pt8ngouvdZ"
    "h95ji1DMcAjNHWIxHebBeStyWojubrV74dUnxtqnhjko5blbNxhl+aEsstLKDp8k8uIcjFUzSKW1VkwBHjZ9bzF2JnEKpwx+SkEJ"
    "H0QpYLvPx07Ku4xTWvxHYDh+oKaM8E3itFu7FVwclZIsn2gR+TNqVbsGFL1P1/llLvnDLu1GblGwdBsbP1gHgCPvPhz81GkeeTd+"
    "stN8nVAoqJ1tazoIsq20Ye3uNjrW9M0t7Lg4ihsyZqj1xvPDDAh8ZB0OfQw51DylKaCYuYtoOvcWKfogRI9UrQ3tbMXHyfF4POi0"
    "h+iKZWeI/nI73i47zmX/uTu7j/hzd3e429kd7e7t7Gz7O52d9k577//A/+yN/uHLg/7JwdH+P9GNL1MYgTNx2khv0gZu+ge7DUaU"
    "BlASWPZfI6YY9vy6J43+/OgqSOLofPP10cefXn88ftv/8Kn/+vDoYPOioUz+Nsnkb7Pou1vB4yO1ZzI4m/icr6/Efcve1Or0BC4P"
    "AShcvQRqAhvtOJvK+ftmA5fGbezlFbN42uPRtQYPdqmPPlRJ40Uy9Lub9+fXbkukusoxstZuC/l6FOQ5m6fvP568PLC2pDsgC6YV"
    "XQL9+mvy668RcmDA2zXRPKxr5XSfcwW4/UU2iZPglrzldK0XXhoMrXsplwFcbX5YDMJg2LUEUP538x6MQuum0Tu1kbVBe1HWG2xu"
    "qm8+kQebBlB564fCSmEJfrtP8SjuqrpkfdVD09HhlbO99yBvJQ/IE4RdPojzPIB0v4c5KgkDz23CFtIbFgq5smebDYoIoDUOyNli"
    "bqR1nQRwmdyUs4+R/PwmwMDnryb5km4CdITiPqF6/mcAvV0zWySuLEwQsSx52wM/wbeGfqPf4x3R4j/OuehVELWYe7tonNP/AzKY"
    "08MgNJjMk/SKAKT3p8f69JrcT3GCrRw1qYBWkeQrWkmk7Fpx3n96QwWqnc/eDpVCekw05N3B0StWT5WW4EP0FRSO0Aw6j7HHQXUN"
    "Ozl5QMp4uwocMf2szQtb2CU/ZsVjgz5VjXMsfUHKEQCL7ysJnk12jhq3iwFeaoDRYRMGboDMpYUltRjALF5E6DvGKUfOPSV7PfaY"
    "aL3FR5xTYgSbr+LrCF/Ci77ktfO3dJbmh3EFATOiVzAFk2E4q07s7VKWQAP7p4MzjTy9OTv7QPQp+TV6Ayd411LtYBJdtLp8z+y1"
    "m1TspepV16KzGBPxf9rL6q14XR9oajyCwNhQUO5uLiYJC32x84GyjamYHCYxu+1KzSwiMhuruX9u9n6PKlQzFwWeZGAD2bBVlzF+"
    "1sX6vIy2EUjeWGs8L5US6uznFfY2A+ZZWvNgZLvLYmJwcLT8bhqMUG/yHPfCZzdXfch4WDsXFxtFv+KctXMhPUSwTgHpsIoHZCj8"
    "g5WOkrdAM7rsrU+7kkw8dvb0IRjJSwrsnl3rNbk2yKef1aGERTa12eywTYTR6g63CihanGwcm7rkIriN9T2fG+60icwoljoY9UN/"
    "AGytksAWn6aI6YVcjFDbqRRKmPZmsLJ0nZT1Glb7D3LLGoZhf4FW5b0FCqTWBmfeh1MQY36H3k1zK/OCsLnFsojmhyS+JdchwPoC"
    "Z5zkS9ayjnEFD1/REBu0nn5w6UeU2LAOUCgPzDJVYihCscyhkWK47j0XJs4b63V/YjXnanea80A608SxGE+BkIP9QLER/sZnSs05"
    "lvKUZX5dJnPHdddYntyFhb2Fd/+te6MtfHzCQ2IeVHhPb1gktkl7uYvSOlcWCKfofqXK1p7K0fMrrhBZFgvZ2fIwYFp142I8vwGm"
    "MirWrhzpbBQGka8GW+uoqEQii/w+0cuyo5lv2pClMGMlfMfHb9z5Uvaa4wSmljwmVu+RWu23kuCqvHc7e2uGHMLAGYJJOnr/8i2S"
    "1gnOC2BS6yhGqZAYlyDu/ZRcnBeEPnjlPUJvAZch2gCgqktw2bIO04y27C+Kq0nxccQaJahrQw7JuIB0sGadedMsZ0/E7MjOtbzh"
    "74sg8ZlvRFyniXcr2S5jkvpm7+lRRfdlULrU520mwDp7ae51bQko4aPnuibkkqiovLK25tf2sleu+bVrjkByrPYHWDW8PfBpiCo/"
    "me1WTYKcQSWCKXNsdU0gY4gFLHFTgZWKtEBthYbkuWwKBU3vv1xGaqtVC+FreiNE9zTSBh0YLDGx3RJnINrjc3fmJ9OGPMWLvI7Y"
    "wXDk0Fkq/QTTvqVuGsdsim9p+Wu5qsX2yskUn8zzETq6q40m9wB4SJwQjXWvxlyTgpRnz5w5IsW6u1qP+dLlgn5FwZuv6V8Syt9v"
    "S3n8Hxa3W0Tn+5F/3U8hHfhyfjOsEMNTaNJV3RX48X0vE/JRIWAT0bnfbZffKWgGhvH8plSPanQqniCCqIfTKJ4DGn/OqwQ6fMmB"
    "Fu4ceUbpUsAKosisjkURAyX6dG6Ox33mYAiSSMK/FeoNCmC538sgA1fVNtdWCY8Xs0t/wBHpv9gf9s/e2F0rl83xKxolw6RvLdJk"
    "axBEXfyHgtSUTvIukNo7Eeju8psuKFCe494M7CpFANzcq3Gy3+frc7/v2OlNCtcb1hvwBqTaSwiVCzArsUf6Ry0jTglBRCXEI+i9"
    "mQ4T2JNzu+7OK514ALWomDAel0N6jUuIqZKM6uv7X6u9P67vmk7zLMfCNo48L/+/1R7j/f6e5dDSMt4XUVdd0jTKbcaGKzFQGvP0"
    "cv/0DGXU5fO1wD5919N8jbDm/843eu35etWjtRBAGR66SszvKimVXJ6GteOWKppy6Krs7xJRHQ5vmu/8zIN7qocy8TUlVKwzR0Rz"
    "ULA1U4IqWUuKq6i8lFbhBwmrOo+3u5Ue4wyRVae9vVv7dl0tuKp/uqaOFOVXugAJC0i5eT4OQ2IodOSyRapkPO0Lo44MvkvnJAEm"
    "yUtxumCbZQpEpywm6lRXQ8k3S9XE7HJnSLRWd8ks+XGCprs1D/uJrptXhYOdAhKuo5KgiyAfP/j36iLUKwxWTEil4gKaLWO/l7rz"
    "qbXrqpSHrnPRNWj2n6EEQUqRZL8iFEjJDzfL68nYm5RC+2lvp2391XogL1oDMhHXfeRb90meJIp/t+N+5Y3qD7juh9qNP9gBnIA/"
    "0AOsft7tPGhfLIvKJKYdPQ8LJkKbd07X1fqlsz1phkbOJvHVR0qiXWjyUR7QmyFUY6gepbq6B5WmAnx2o2JxfCW0+ZGRmaeTVcGG"
    "iy9EEoa49puPQ7WCqsligBQ4nbTeLAZVXBhmvXz9k3SDW1Pi1QsuIPzyIvUByC3sU95HW5uMHi2JP7r0haxG9sZwAaxPaqwifaM9"
    "1xhuwrjavu6/rLzC32VxI1R71tASZv+bShnI1MFeL/AXx8j67she+SDHQFL7DE34iHKr6Ce7UpXeYU+5deKHmREWTgEd3SeUEvpq"
    "ejIrhkdba7UrItMp4na7MGBBIpeNmIxWSxrNdeN9592MvJsKO1vzpKtyiawTjNeS3TvmXrDnEeGYt2CJvuQsKPE3dWYDhmsPshQg"
    "U4iLGp+Bq0gg//k22xQxOqX1P048fzFTjeQB8IS/9KICXo0ydt1WXLn5KrmBFUiJlznqF0xKBXKyOr/us8KtNE4XzsmKV2Dyg09Z"
    "5PBR37cfXx2+759+ow27aAmYVJI55vr+OKkNkccCyQoF/06dzXwtCyUeDNAU5ErBqCy5Dj+1dGjG4oizXywFsgC0ED1cgYJBhTBE"
    "KHjMqo1sUiA9T0sE9ezgH2dEUNeDVxUppQqsWO8quIZd2NqG5yo+rCk9Fu0gptAhyncXdv0g8tQz0yhIEEUaFvqUTIU3AKG1eu2F"
    "U8Iq1zy+pGIrlV2tjaqaKKujViKdRg2kbigrn8KU8oirUStHUtPZ7zqoKUQzrCqjIhMiGyqpV52xj2kRK1Yf9Vtp9ZHxLVv5aFqy"
    "0iOm4Veb8Vn0J0u8KJ0mwSDwk9zuTEUJEiTcSy6v+uNImKqS7+38kxaqpyQ9A8CtBCWW0PcpOiFwUC8sxViAwxCF3jllnsUjP0Qh"
    "AP+ocMIsGlYDoNcMuj9yK8Iqgusv0aL2FumlN/D1GBRwwRVesaENPDu4KRF8RlRw9U7Q7Imx9DHR4V40RPty4kRdMTN1Y1kS06+P"
    "fgW2+7KpZBE5WDmPhOig157t/qc3h6cfDk76Z4fvDt5/PONNaYaZwocgLNx/8wv3v7PddpcEvdekvmfc2MHneZD4NbY/aoLRWrAv"
    "9qecbBwz/9S1zLGkNO2XJXE9KD2Ps8IoVn3tEdEuZCGnyh6ymglX3VwxnGqLDCU4VmC+QSSsdbw6TMf6L/9VPc59wND7KD3ZYXNu"
    "5aXzmsPdIb0lxkXU/h5LxTELt14fnAICnh0cHR3Q20khDlzBHX6/nuQR/eeTlL1UMdETPktzG0ctlJpb6cl8EKQTmpC8SSGq0/qg"
    "PMYWOtiwLn10Y4lDc3CIDT7tXHZ1AkMWbhsIEky2iAxCbC+3rJkMo8eVOBoHwADfOsZck/tMwc/D+sz4qiCdB0rPjzjO8r7WnAQa"
    "lvAlJnEKZ9u7w+P+B/XeLZrs1lrrwJ0e8Gjso4jTDEhQCu5XNtLVOiNm8Xtt8Xl+HeWwNiLbBQHUDLrXWWmLL6AUZT8IU4+ArrXQ"
    "69R5rdUD+YkYDPWW+eRSDJ3EEaIwg8gyn43CnRHK3S7IwCYSuFQV9LsqeoxxRGKTxaAwEr5yV4eF7kx9VGBKZg0t7Mga0X2KWn6V"
    "R88aAWqUJQXSz77v9WPgF9Mb9Qk/S3UwHfg/1KagCkzqIQUX0dHTvEFKwbH6ZFvc77uVgmkJT4jbRbMEoZop1Eu0giiFjY2KfAKO"
    "WzdIfzSK6IznwcmvivHJrBa+416ad3ktF7VpIm8y8/t0HRBBqVzSOiVeomv9gkofqN20L4paDuktEtvcYG0ayj8THCGJ/qrYXCOG"
    "MAy1gt9lMSH2b59GyZ3v2g2OLAyV8sjC1TJDRRspFDCH08WRFLZNLoHICmG/KUiF9DZeudpUYuEP0FkxRoFzyAM2NFhzh1WuzfVg"
    "y6E3G4w8jLXcVeGlq++veACEwRT7qQXtcChCNYN2667qy/1klogmz1MjjyXC+LJmRBEaHb5Ij43oIlXUVbVuBj8t/Z9r13sB1KK5"
    "UkxduWQX3O3z7l4bvQBQHrlvlx/stV1lsbP2Jd4LRZBfjB8iK6HXdvmbnbXLsDP4sMeBJMWisUZ1jXfCP2vh6l8zNGSuczvzp7qf"
    "UatTWJOVE1A7aPNYF0eg5openSuMq+x+XjFNDStZjG/Zo7N0WE8+6WnPigNLc19PwpziLK1C0zKiLgk1rPdXIqkKSphKJq8iHGFx"
    "CqcNOonxuUmc0eS2xtVj4GESFTKrVtagWHcNdf2nx3NRTHkaKwewk7HPzAbUxOKc0plSpSRWKWIyTL9pudfjJKXkFwqtFhVvbAxD"
    "L02tU9YtMjSAKQiYj3q+LesMGPbUQu+LKBAH9POuI2uBMkyYB4yUTd7lfvITz2eFX6Ub0u8HUYBaVakfjvWoXvDZSrN4bugoH1yR"
    "zotZirNLsd0wS/hBKGfg7PXJ34jmwIhzRPDSqCqP6ATW0m0/KAsop/8ZM/Kh/RbDRHshjUx/JNNesvh28h3B2gix/RvxuKw/b9pd"
    "qTSRmwip+/o1aafm42eH2EgQhVXbTnsN6wQdwjnURis3PRJS6RWTn6FWvsgufd0k+wJNpYicyou51bSrWOA0Kzyz0DNvjirF+5uW"
    "10JX7uzUc92ZQCyFHeN7SS1m5hh8Rr8c6D5MfU/OZDwnGWDa4x3tonqaPxPKfJVA2bSi2CDqEq/ZKBb9toZz4KXGK9dINVG9SkAG"
    "9lH80Nmz4CayiLwBeYgILq2reEb2781XGD/g0oMRWK/Z+yncAay/8b5ShgO55gxpmqslgZVM/ay4jtWXowpzh5WsOaTVsuZLbDyR"
    "QYeq6zDo+ViuvYDVhfLZrZ9ZaV+BQQnkix6RpnIBGT2s/WfNJFUCYu9H/ZFcvYr5rCR81cD6eEPXHiQrprxSc6BGNeqaHIybE1Cj"
    "fUStU4FlUKsnFBu6bz1ot9fqRb5O1V2pfJld0RNj7eu7w6PEFetn+s20rqG1dwIBlmegcEVcuwdq1j7H/W0N9YvolW8CIF/XwDaK"
    "hxNiQ4rHbQlrUS4xHu/16X2+5kRZ+cyKGulAW70MjjaGYPfZ/NBmVrF6tVCAV//SKvdS6s1mfihX5NJQWiYN8EEQ6go3y5ZrhZ7c"
    "emp5haVptWkSX7/eY4Z3iEqEHMMvZ2CQwfjO3tFw09D35067tfe9bdUOp2b1/8yplKJb8uhir6lfaUAaxUNUJUxiFIdrwXkLPjhT"
    "PwkoNBaWF76OKYlvIHBDPNzPDTouvSAyymICl/xp//A4txbAuztiOGF05CxR1pBFxRObrKFvUSpiyM4oRgbaeXnIEOy0MfoB3AiB"
    "C4DbHcqE4OpjdbY7jT3LEYxA8xleTdHKG4F9z4zOQ/JpzkELxnF46TuhCazOQQTf3EQki4GfhCpkglZAGJnl15Ai06mTCyqBxkew"
    "vDZGYkGhVxfYeEdhts7L+hx/WSItNtXQnLM3SqQILdLQphzIBQ2KFUyIVpafSyu2+KtPB0dH/dMq1e1+OgSeMBioo6kcM0D6Ylfe"
    "rpXbciHRk9GXu5ZTS0RpbaT/S/WB15yqkBoyBHRXeAhD/9Ei1CFPgFnlroLvKhPelV1bmzJLekALmNMDFVCFISKGnmu3y3us9Q+p"
    "ruYkQStwv2d1Crc0XPmG/E042lD3XBW9BSakYclcTtccpdZrfkmVEpQv9aVeCdcvmSzPvKmPSiqmOiprPUkF6cktBjSx2vHDdrsB"
    "exmlTfG0wBivgCUcsK2CIh5shygAu2SRCXe8IWhog6hjg8aviWLGlzX2vsrOF0FqIur8URvq/iEzJ1Myn0e2wr47NPvFWNx5ZB3x"
    "CqEFt9LfcUsKJZrfPrt4HKogGFIClquKsNxHJ3TsnkN3A8iKzBvfRERyAiIaFzRLJyX8wyAmPPwqEpGTBy1Sk04kdLOwvOpdRUCO"
    "CropmV4uUL3zC9OAAgo5eWVqrJlSahaUaL5auDTJguf22S/kdNo+WCSAfFsv6JSyy31dy1MoWUBKXRxhLksWj4DSFcS33sCxwjhW"
    "Gs0uN2OsNH6seQ829VRKI8Vp5r1YDB95LYK3iNOO7LD1I5KxmZL0hVtyjEqITHHH407/muVW4kQRFIcSmSOCMvyWCDsCNwTwF4G1"
    "j6HFgszzM+sKFpKlrlGRF0qsTwgH5dgGnhL0pcc7t188OSC7j5NWIPg1h6MYir5xSu7F46ku+c0byLnD4m1NLppcwNXiXXTOItit"
    "8noUTJZIf4IP9WoGrC0YsGrbJV0EH/kLwmHcGjr1dJe1X3UXJVevZFzdszSPMhX2aF4A2CgUmRyb/NkUrQsvA6HPSd5nAI6EXtJA"
    "p6LKo82l6dKG/NY09O58X3+E55L5pYMtVPotyTWzPjCBOIrj6WIu0vZhqYLBIqvU2Kq84NGAYW/AjcLLijKm1Tc648ZQaoCA0w6S"
    "ioM7615F6jtb4eZ3zX7qAhK5O/WLl9yjbDXAzClxRd21ub3v1+BfySPWu/2tYBLrzB5XOP9dS49dV5JO8Z105JSdANcA/TZ/vst1"
    "KVlrWnSmwsfwd6jorzQVEI9f2hBgx6fBbZVW9p9mOKBNAWNlPYyrOBE6h8ZbHUkv6ntYftw7x8IXJNKghNpq0C/R5l9UYVwT+RNd"
    "Bbbr+7ty3BTndk1gqyZwcqtrI7MqYv7iJ94un3KB/RenZ/vHr+rsV9ZpbuQtMKCK0u5HDcjTg7f1AOv0H+3pIrm13e/uSJWW68v3"
    "H4/PnL+6FTYetq7Nihqrz3rW3z8efDzov9v/x3f0vgC8FkC13fXKLQnEnGVUrHjFWtF0y0MyXnUD/n3hL3zb/ffuVgPZVsiw83dz"
    "/Zm4fne25vFc2AmYsvOVdjU5d1nxoqGfhblp27dblFZwct93LrKStnyySXCBv9GGSOs8AFvaxd+R49ItT/qAKxgxcwE3DRItX2+s"
    "cSCV+rN63LUoPvaTLLhkvP69yJRWjr9uDirGy7ZQRsjW9S0V//jYVPMJObVgU1u2ZfyO6NzLYnKLEkZY7koL43IEbrJfgv5d1PFT"
    "FUZiuaT/CvZRf73A5aVZueUHh2QxtnlWbnFWsCY2redefD9WCCHfejZYbGalmRR9/74mbyUY5jSt8XiBQDvrv1BFwguprn+bkzYZ"
    "BdQVauH3K0DL2xW6fV9l+bK8k6sRdy2Ny1L3l6ld/mkql6R6FLmV0eirMaqodreSG8gHVmAFaondNxxqpApRf4wJt+D0PNhFL7cY"
    "bMW3/s6+3a4D39pCCA1Wxztlmevt4jIJxmT9TbEoXvv+yE8M7RoRwHiNvU6WDLTBCxLciY/BzW+LSpf6RichOpKyvCCTBxbOFiXC"
    "WjH8oGAwcaQlxuxJDtUvVSLpYhZAoUJnl8W/7GlBfl0ROPqJQW34dy4MzskWzc9F8fTkuai0sCWjk4I1ZqE25q7lhKiSaqh18IJk"
    "mHjjTLwZ19rWrmERVy1A++/gm2j60jmpKyeCL+YRFxRWvmFrsZ7PEhaRTUsWSRgGg1Yx8iKCQLk5MHFQojTm32GQZs3WCf/F4rm3"
    "oS/2x9RPmvuXfoRIa88Tf46GvSMvnQxiLxkpd7LojswuPFvSU1OhGfgkeT6dc1JKtUsPTuicrtaXMmbKcA9tTZtC6jfpNho8cNgl"
    "kyybp92tLe8qoNAh1z5gBapBx1db3jzYQnvJLar5PBilPYyF/iNsopmX9fLYfrTi3nilJzgo00/iiXAFCRO/XvNQbUXj0tgqD6Yt"
    "mmqwJ70qvSDVF/FLhmhR7rlzv9zFQZR8FQlY0kmLUpHd3tWckKyQLpbnD0bEa6fbsZHyujdeJST/77sb1Tn8UKY3bHTzezQRHDKa"
    "Q9U4ounYlWasYozYHnv3rVQIxHaEtrXwFGKsj71VcfGnzvQqFCLo2EGIaMUmXhzxk9QbhPM6/CYTv22O3s7ZJNi8RITILWsbS+BP"
    "Mx18Zzn4zreAhynvT+aeAI9zssPQ5RTtqClaC+jdxpoGXTirworK/Q7uVLCNtDbIOxKg3nMyyMI/WlO954ankmqOksKeC0sP2LbK"
    "0oP3K4GVr8tVFk8qrOt3c6Srz7iNH2Ch4T9+XHQ6rvHAqL0oNqw0ZjcozAwmIjyC/gAZoKm2s+2iT+7htLnTPAHGIuOof2cLoMNN"
    "fpWMnpBG1wGrKjVItSu1wniK6mn4H/QKu6LrBlwvkpEv7cpJF0w+xTrbbSt1rYGPTo4yMi2ZBaY3+Uh2Fk0aL322EMieWL8BO2ud"
    "wkk6nMBQB4Do+JL+DAGKBm/RBc9wmrWgS/jf30jv6zpIRhQpQp8sGiZVZYNO0aF84oAbRCb6rQeL0nxPkv+IuhnClLKnOdFNx3NJ"
    "k1UZjIrQJAJCiJ3wI9ElDxegn1rOHky8P10QoEuUOiaBP4DfPBKH/K1s/cRyNLgCwDEvVCsyY6ZxafBlmQyf/Zl1is6J0QiR4mc4"
    "A3NdlnZJdcf+lARZAHObxVar1bItR0BFbGpYPLpLn02CUAVtMRb6AJBKvt8zjNTSst4P/EQ4x5HsTh+jD8PwO4wH3kDG+KBlfsKL"
    "lQa+6BvA9NkO8xJHDog3XvgJ34jk/HdIzZCuQr71s9oEiBzOKxRtw03Oh4St0yzm5JGXcOyQkzgjBkMiAQUoQNmCiyiEm+OFQFQ0"
    "KDCmUoS/ROTVd4vl2K89OFdHOHm4n1JvNgf8T2DStobADaILQODhtkhDE29KqjTaTwVeGNySlpuX3kRDiyxAuAjQLZ4TtLaAjKEf"
    "oNBP5qKaGqE7rvurAPUtaa1pd1tkvUvf+Aji4TLD74MAliZMaf9/wAuNI/jUfjpKutbJAdDV/pv379+iZsLmIh00E6IRT0+Pn226"
    "1u0iQeebXdGvSSz2bwoEkonJb2p1cKPv4Pcp61s6CiEIJDk1Ietq33qzGPCP/QDo9w3//nj6M+AThgN6E8dTXFjJSAv82ULTNZfe"
    "TwP0BUQrmuIynmAnpds2egscJf3/n7p3XW/bWNJG/+sqsJDHn4GEpHiQbJmOnEeO5dgrPo2krMxE0eYDiiDFiKcAoGTL47ma7xr2"
    "/rN/7bmxXYc+o8GD7az1zZpJIgKNPlZXV1VXvcX+YtRsVxMn+2EeDtHRrxbYXeSnj4NfMV6xRM+dZqPRoUxa6o3a6u1Go7UPFPX8"
    "eav37Pj50S+vzghegFvT3pRUVYiYxE0kAP4cfu+T1AldEEU/UU3vjn45PQaOekjRAPiE1wtB1imvZHmCQ6MYXfKUPn599O+9F/C0"
    "Q8+OT07wCfxGZGJ6dPbLGxDJDleROVKv/dKg+/LL1RvBwfv37Iqq/bBjkK/wcaPcUu4miZCFDlAllCxm4GyNF6BL4u0zUPj8OmKv"
    "whi3RJRd6phxNLb0Bkm804N5ovW9HI561+kH7R4LD4wf5PDOP1WCO/QsAnVVuomgUwxWZ7nIm9hVlxxleMlCiOnfbFQIzZq45Vjp"
    "YAwSvEGPPriaWYWDpLN9QtOVkT9BX8BoOHMjHOER3v7D6x4db71ZLn/jzbR1EYKjPlczeIECLlZCh5jW51QpjEfHMflj/Wi0Rlmf"
    "Uyf2zevOOXQgLZYWLtHwygb20H1benuEpqZrUHsI3C2KJA8w/E4FE0KGHoltX3N3c+hzW0BsriUHgs7Yf9wjeJ5fc5An0P0NapCM"
    "TIcunyDt3ygoUYWnQ3mjmrw/oST+AaIGHVBLztuR8vadzd2LSjXUGkiLteBqLIbMbM4ck3zSaeI/TRq5ZH9mOf2sTT5H2wT2vFcJ"
    "4fQcGRsA5iWu9Ol4jz4D76vvRtljStvbvorVXnfY6WbVoqL6hhmecbLhyI2uxrXgveli4+ypWmBsiYD2F5NsdBmvgzd24LgvTXYz"
    "AeGsB4KbsMGhL5SRPo7lxBuQuSwxFo54LX0N2PL9ODjDy5f+hKTeaATyaZphzAOe4coRE3O1IjMGbQFBWeALafEeGrFcwi2Qm7dC"
    "udABuHzBY2M0zZeFAe5vs0m0JgwbaEuZzSPLux02ak/mvIqGAwmMZXnc93AwGWocUaftUEKfuSkZ7/DzMk68xIjfJFMljuE7GISV"
    "OO2p6N7Lt4IsPdbjFd56ig4Kup/DbCJr7GV4o/a+cOAB5DriGeEGZ4hXhDWCV2LwdXxeN6STrmWvN3QXBgd7X3g8ZtmDl5Bw1Ilr"
    "wem+L0yKJr7j9cATIReCMWkylwoTqWVB/+62YanelhpWVsBQoUJtZsrqp1ft/MFItyaz3DK78M3gbREKaAC8WiSIgEPZbrcyX+Qq"
    "J8K1roDbuwCWeLe8ZC577W2UJa/k+bIGNVWEV2zkoef1qtnOadAfdm2KUNsDqHq75fjaIT2MsgpPO7OI8q3TMpo7X5LyDKnOoCwk"
    "tki07kbNaWc8QwKsvMXQJOlJ3Yi9xflKK5PhrsxkZKtO8YZi4KBSDEwuC8qLK9LPslcEbfpoIC4voQTbF8/Z1GpeUbDLR403cxxf"
    "OO8HQqxkif/8Ys1JLTtzYc4ePixNXi9PbmTUPRaQeRE9NO2dN5716cKEjoWfzKT0AhQIo1UdPGVOs0IJij7ylHU52bA5pfj84rze"
    "anYvPsGcGcswvLKSFYgzeYgKZITvxIEtciLgMUvnFHeQN4YxRSR2u0fAbGDl0lQKIxs/BqBKSij6OplhcjIXnS7QqhVELW0eqZm2"
    "kZjEGaT44DadzfAkEOYURIFNh8v0CpRVshOqy30OZ7O1PTPFAjw8F8rExYrEqKjgQj1ac5Z10IsqIUl/LwNtnVNVEmGh183dtNhI"
    "E1mH5CgF/ug8aOr8HlQLsg5ZBIVdotTg+8AxbDgChkIvYPvVKEW44KzoOqa7e3lcE6dyJqYc2FRwbxDkAYrWjcBYs5gyMhAV1Mpd"
    "ildk9RA3N9z1J4eBY375gr5DT6nbOYsYmRIxpNWNBmHSmjkI1alVnVeB6VFFCHu8MlpduofT2542p6wgKjslbCW/AoZzTstwwQFY"
    "dwlG5tECDkCSOloOM7ReJ4g5jxZznDhy9h15ssWVwDB8S5H0R2kf9IordNIRu5oNycJU3094YdZBZaweMhmZtI0Jk7cYdqidjbA8"
    "ynU8elTzQtjoTqAln2MVQzYid8ok1w3KfC+7DO7l+H9EW2ZMNBIZ9iRU/RgkIUW28S+RAx7VfzVvdJOOMn/3gbhUzS5lQZEer7w0"
    "XUr5IQbApUw/L2lVsQpIf4lLtDU1Td5f4Kgt3m/rtKYiixnq6a4A6e6oP5H3b+bdk7g6EFdOXXRqR7Mj8nlzgpWEr2UypVpTBwzN"
    "a7XWpPP56qqKuUyJ7vsW3hLMgHZCNNLpTImNU05xbRJGtwShcCmOXcrSQjRAjpxWMhaKnSAXhveF8rBVeF6qu8AqO+W6ws77YH5F"
    "12+MkS7mNWRzL9sbljPgU7Addycp9AcB7sRNZyd4DgftFVTP+RaeI36EByW9Koe47iFLCKZsYNIQh4v2xl4tkl7CdpTZxipPc28U"
    "paVC1ywFt2bJ85RmmdTAmoQaIRyTCvphjBPHVMIflCQBWY9uTj4RDZFOpSxaFbAWBeunhXBTShmYo2gCEdIUsYxy11QIJhwSzvSJ"
    "O6c3SglEinDW1VLpi3H7uS9LnwSYWwGXJVa+WYIXcaSebUGKRNjwfjd4h3NXUyp/bpnKmLxnwveTGQYx3irdqfk5oCoFaf4r8U78"
    "kbZELXawrcfY42FkkmfMC+3RZK2p4xnlrrdSEcutMQM3WDdNNcInGFek4jaTkS8fw8lE/AF9bYUfAxY9SfOixM+TPu9uq/UVRKH0"
    "ZmBouJZln3N008q04C5uBMgPpzom2m/2k3uWpDLYO8IM9IS7sGENqru8jb/jbrHZ/sKbOsbYc1XwStCpc+jQhUQugWqNe83q6CJ1"
    "1PO0ICol83KS06VnSaSdD0AwrvYRICFFw61Ch+KaYdaA4cbxZpOkoPYMm6HXWkiTJ+8yfImgKqtfOas2mytth5XzZxgn1VTWKryL"
    "CqFGYJl4/fTVLGKJyynTHGzERrPaDNRcbd8r14b6GND7Pt+ItPDko1OlLuCT4lW8XQolNqdRzGnuNWOzXNUkDqNgL+GDbApaE6YR"
    "vVtOg2PswyhlBr9jNVySGaolBsP4kIlrbbSgpAjcRQgSM5dVNYKf8CqlKZkdZuzAYAboC9VYCL8h1I/YAC1kfXKWgYrvEBw/GiDn"
    "5A+oBQLw+hHhKpRBomiWeZ+Trt2Rn5SEVCUbbabplBNN2/CFw5YcE5B9nbqei9lap6ZtcXyK0QnyE6OA5iI9JWjjwHwvOzsClNk+"
    "GeX0yd92KeIesgj9sN+zgnpo2K7s90TT8j39sN/LxZBF5G9fKbuMIGCcdZjZAt9IAUqmQr9aFuMJ5UQQeVTFC4ScR7OcYUmUjxrT"
    "6wH+jQ5Kw/H7Q1zHutD/rtN0IV0a8EZTP+357VnLK1JjWk34XwMTfBEzIXzs56fAOrpWNIAFbF0j3dsFN1FkJtrD/+xYlQhJ0sHG"
    "Lhu0zW+IgQnMaV+LMAwMev5OCtUFh415+Sv2qALZk4wJXFe8pmdijhDQY+UcAWvsJX0B3okwQf0w9E0Xl8Nlpj/KBaQ6cyss0OOF"
    "x+EbGvAAUOQCbIu/p254MXkHvNfQNDyYS4RDbDjM+qQC24uC0u6KZSTP4MgcnCs9i1V7cmhOgeFQbTcn4bTkIRCX4NjsUfad7t4t"
    "fZ1F9X1IFxLGJNS28aYYfp1s3ivbgcFxIzy4z8kkWDYfsscDOVKh4Cm1Fl4VjaSWkO4KPGhjQBWFwncetdoHB+39JoLW0ba9cDD2"
    "aOaNQq1Oax+Dc5rx1mB7eIFaCY03IEdd7wVsqJoPVdqB3vvGdNEx3bngW8HvjYW+TCYTcaVkkRobJWdu7DWWlgl+85mXw6C34xzz"
    "T2vYcVkpSkgR4UspvssqnPiTzpzDtjtzucw4QPxcV+BwAIk7xTrVsKzu0q4kfhe5n5LNAj2urko5hUn28TynK9i16GH2LaNuguQF"
    "l/ddJTkbUiTw6N3Sd1vNrxvADbwLANxuUHgZT4Gp6SMUmRFkAG/FDomqnDbwi2FU+BPy0k0OV1GRMXSRymySYdIPY8HT+uH7ChAO"
    "IOilykeK+UDgyPHnWBvqUX0T/ExOi8sssRI2AaNAnca2tqEN2HC72uwiuewZuelNp3vb6XjGdYNHj9BeX/aE6wYwSR7nwS4f22XH"
    "wS477jl3pZd+c6MxPZdKg8Op6TSbnD7N0GPx+b58qiwWysVQvBB3kOo5aIf/jMkdXgmiCj9eJ4tlYcZ0b0UAOrvtRn2MDfJrxcL+"
    "oJXtLihes2RJ6hUpUYaupk+eGrMB4oWlbmd0XUHT23rUeIR7bUA7rt1qtGhf6x60Y1PRR2W0+K7T6TpBE/j8MmnAYubCCrazirNZ"
    "3bPYBhluO514VZ87D3SP95qNfavHerKZ6RhD6cQBxXbUzck04k0ovqQmrXjC/EN2VRVBIhypNhhIK221y6NotYzZbrXbVte3rsyz"
    "dlH4TpjgBwZerBb7zSgAEyuium35bdDeL3cBvnkCL7BdmjSeLXE1N52no8mYchOZnalcodx7C8BrtxcjZAGHY8D7fxlztXmlwxK/"
    "zgLKcVZO25ZcZMWO2I9t50cjKsuM3woQo8u4nZTxXLM5uiviPdpz9JrRNZMY5YhApJ4WpQMfDvvWAU8Dmv9ui0ZBPh0wNy2PiN5Q"
    "2k3fDDnbfb/LAimKo7+b8QVc4WoOhJdeJCAuSkvU7jT2jSV6iAtkzJi9RN8ED2KVrGZqs8icMpXWn2iTGPMUdN1EktL4rYY35Hik"
    "xWnDiFNtuPIafEQaxW+TWvDtt9fdIOppN+IojjGp0Pw2OlnOUD4SCJ5oh3Gd8zcmbz/btqg8s2fOG8fqHQxOijHhD2Pr/rsrXHC0"
    "z5QW2kaTeR82bRSfh9q4Qxod2V4cLiRssraEi5o3jZ5uTZP+Ycev0lMZoijeBcK4oVhp0mcbBxoYyuxDtdKvDpiiFRykN+PLNPim"
    "1QjYA6Xeavw+a4nnUR4HvgAptGD25xmSsLVTpNTGuhooa+yCc1EpJ0RU1F5IUzAyXbUSctCfRe4LEppanoPqQdO8V5Tz4QvbIl22"
    "ajTYJnWTGwJOKZxu+HgPPS0/bHqbPjl7dfrsRM95NygFllGOxKQ/2agv7c2broyMq6CCvcb65jv/4uY5dtFyLPMtRsfs0zfY6hTY"
    "KG926Wy0C5wCvWPoGg+UNXhEhxIzhtdLhNfr8tW3feltjPFHU8/DvTmHT4bz+TYT+U2AniLKqUS4jPRTOAo6DeUzYnuMeDiOp3cm"
    "Oor36ZqebfHRXo05gDEqES0bMBB/TcwrxdnA0IQlULgWzAfemfbTGF4D6NY90gPbgSuZoLU4mucu1gxxZoyNL9kwslPdu8loz5la"
    "svpvCR/q4grMrd5cQHMFv9EyayadcT1Tgna8f5lAK1V8nzy7yUG0foPMvoYiTDTlhHFz+HZXhG2rMO4NDnzLw2RL/veZY/+Ge387"
    "zoagdYo0hmLXHAHzAgm7Jv1Pi2xe3A3SqSV79Ocp2rVdYynHEdrCm2kDq54EqvAvnIXyUf/EPOphc6TZGKF8ptMUY0lhq1FMH/AU"
    "MT27r+Yj4jNu9SyZyFTyRmbgUpv+NLcUH71coD4U4aXfJtOlLgd1LflVI5sWWSoCAMYj4CZpjw6P3LCrC6EQ/Zv5ghOxWAIkZdNZ"
    "gjFJtOsQ+ycqS0XNtbiA/kVaWH1X6CN1x07DzudU7XeWNaPmpm6WXKoW2Ekl5CX3Y9uJF96WPXi5tV0TumH3qqawRsyzuMZjo/3A"
    "ezcGCpI4Nbs4OQwSY2DXdLoKcjpmzQkUPeSnxKhTqIT4dTJN6y8IT21G2WWKQMCh7HbawGU3gKUx3eaim4eNZqMVaxiVEC+Ww7o4"
    "4amN2QBY0TRBXWUENebYsS7qXClpIVQU1L/6Ke0Ykt0PoCvBi7sgev2u0zs5OsMAoul8Noc1fnoCrfazHpDVVYzTCF3q00etB0EE"
    "HcOK6eYUKX++LBbLonG5WMQNoIYcAXqC1++Of6q3QW19lXyAeXr58mUt2H/4IOAO5Chv0UQBTT9sB9O8gagGbEpEQoDTD+nLmjdx"
    "Jrb3HwTX/XGxizEVCOGBK/tfLfUworJPPxTpLrA/kH6QtGcFo/BIpBv84D2cpGRUqEngcIQbhS4jmiYBrSSU4VGs0JIkzv9q7wEp"
    "01JnAtMH9WiE63iTLruMGWSSACM2kKWCamPXmSDSK7ELewpVzN2n44ImWc5NDSYPtxqoFqB46gAAWJ9a8O+w2XZfzobzOs8jEvvL"
    "Zx0GTEEzBHw4Q+QVChcAHQH06xkoBiRaEliNdAyCVfspRXWB3XA4ECCiM2G0TCfFGFPHUiNwzIkVAXGXLyXqstORWgGo783S44oD"
    "LBVDnWfkcIMLR6v9fI4idCM4AtkbxFaaKZyf2+QmFo6kMLYbTNyNJQqJCCOpBdP04pga28Cl8C5GfwwCB0CEk07vKW6C3s9PXyLI"
    "SesBPcO4lqf/cXZ8So+Cb4GFAQHwfxAvA79CzIwIAQDaGOkM/xwAqT+oBQ9Aij2A34/g71YLA//b8Kb1AC9OH8HPdhsKtLEkkHcs"
    "a2uL2qgovN/buOK9Papd1HSKYCcfgQlEe3utJn1Nd7a0lWCrt+FNu93cb2IbfJv7gN80EaELBriPFdMb/DL+RMcl7mtQYPE/bfGf"
    "xr72/er0GEgy6msfr72Ad0Id92RO8CO5Iv6aOMTz3h9pb8hUT//pMdIhu3XRnaZLksRZ6sBZxE7TPlwiTqmP8VV76FzSR6nibyAV"
    "v3/+nGI7++eti+B/we/jZswvjpslFy8loN2QyxF/9OQJmvD/l9BrJsTdjHct/a6fjflNm97s4ZvWPjuV26/a+qMFBS2qN1Rda0f7"
    "ppIBgRIQUst/E7+wLTSkNQlegmAxsAkr7sAdVZ4xSAvSyjlUfXEO37BxEjcydkNRuG68w3fLklrj8778SCwk7pTWfrv8CbB/MWfE"
    "1KB6INlysYcwG99yD3CfAS/f3cW+fodzo5aX6/g+OKgen3TUyxSN1cR3Jr0KVoAkl6NtOtGES/c0OK1GfHtOHH6G5yszXo5Yg+9q"
    "mlQVIUrdkurlvivtmvJXFMl5t0M3kP0QuHfITpokoxr0iB+18E4qoprOHzDtPnwOBP590G4F/xnwi4fWi9aeenFgvXionj9Sz7l7"
    "NBvYxQZ3kudF9fk6LSibWL1FzIC8QdHN/25J8XoBwkHM5iBKz6QglBsBC2MYwR5a7gwHxCu+wFV8g3o17lJRjpriJzRHtH21w5Hp"
    "TuD3LB/bCSm9vrce+kBrrLYPUJwSdkgQj4magxuQJ4UW7j1mN5nR3zwSeGIxntJQoUAXPxPD5UHEvlHQjP+2HKJaJ2OaBB7DmyVo"
    "asBMZWwFSwSRpk88h7PgZ+ooCHKYb0H5lM9RQkqW8epZup4vEJXEXJ4DC7+iH6JEQtAVVBaZUojyiXpkD0qSEtI2TgCOjsSZXaxH"
    "CDXRq6PXx/WzZBSTUMl6Kjoyre4sUzFMmmRJu8LTMDdc6QRpWwTidMpkI1wnYq7wd08QuNRwftMcJZmZeSoQU0PKJGX5A+fme1QS"
    "n+w60kpAuiNxHFFAfl0nV67d76/unuzyZdrj4FSoAEB62pPZvJdJFoY/VdLP8b8OioKRmwIbRCdiZSIZjDPv72QRx3SAHv3y7OXb"
    "3tuTZ2+OT7y3EZZb/y1I3enE6FFV/d721pmpuHa/oeoLkbI0VFVYXkzhCBZX4GkxtVjzIObmL0W1qnb+NlfGPREdEgahTR2CUvGt"
    "C1mdnQX5MatKCcvy7G5fktQtOY1Tbonm5DAbIOoLGBP27JNBRZ795ZVs8IJpVQIxTTjCeyvrlykBeR0G/l0xkJGlDojTUh5eZSFC"
    "HfH+5I3o3oydfKLFgzJKxwAEICol2Zcqy3Fg0qwhdaYnqKK8ftoNXszRVHB5hQDV7iQNLNmIa48c9YflrgZIXsEBxlxpHzSl7rk4"
    "WBGZBAg4ShgKMECAJgcvS8UM5XSE0F+C4qwUXh4AFHuKyxxrUJ0c0xrw5pBgpT5HElNjkWHUsdr4XbQIMWJMV+yHJTuGODagyJio"
    "bnAQXL+4M0wtsc9GFBIcZ34lDHil0ITOpqEJOs8tv1x8ftxCB+MWVLoCIvYIxXTK4XQImgeoD4egFIKYjr+GmPPjsPl+f9/OD6Is"
    "QxHK/UBdykIk5oTscj+e/GglAGFlSmodnG2cWjc8d6r1GUvteNheo18YxEBKaHSO4luNlESUnLHfIEWDGvifCIaCkjb+iZfR2E34"
    "vUevcv7Rph+o2FFJrOdHRAT4TtZOM3WBWk8kOlmHGsp74Rt0/JoNUAJUZKSsLhgq2BQyNw6y0UbsD2INMrkfqFvCMiZtq8L6AuL+"
    "3n5gXH4NGDSOj1NeadjQLu4bNFh2JwLZIvLwRIwagj6hRt5K6w/UVTxDwFPPjHHCtkAPw+k4R0NbIJgOW3TfJQM8wK0j2enrNRPh"
    "IpZQjgtGcDzAsAjEDkdLCf6BFhZ6giYW+uPAehMTiWw4xhsc44MmfAKs86EaqjEs12aXTIOjGVqB5Z0L2d4eox0PhV5gjujuRMY6"
    "y6ynGSDUhcOHJU2yLPmg1yq2ypy3Ot3WQ7pvYZl8sxExfWIFSK3uGuoWBp1AKLC/v2/iP03PP/uIbNEP8VcIc7S/WRew7hVNf0Mq"
    "5xXuGrQcj8lsnNosN+DXUFInJOK7/hkHGiQI4PwaNyHM+N0tEh1KNYiSAn/OxqATzBQkjTCF6t7TQS1HBv+04J82jhWfqvUgFJDN"
    "hpzgYKPWXmMPKmBSkuOuBd7iNA+reivpazo2vWodZZJ0VOBxHcROL6mWFonqbEs+RqF5//PnJabR3phn3OE8tBp7ezh6mIcD3+jv"
    "SvezpB+C5MILuiuN/MjyLKuBdhJyqV7TKNo9rXQlvtLhuiJ6U8qCRp/pOGwFe3uNFnJ0tOWqm4w7EPBA7ioIsIguEs6SPmbSmsVd"
    "NrKdKgWXrLzBizudJ6clOINxfj1/iv9+hLH0MEQ+g2C0+/s4WjLHfYsdEIciV6nOorULBi0Su8RlQzZIPRTVEHKju3eF4NoNOE0B"
    "UOLyGo5duoAcT4OnaYG5BYJohQIsIoC+RT0hXgPhSPejpqJqhRNZvqo6fMmBbVyFlCjDkdrN9oNWu7nXa7ecwCRT5bjVASMD7wTb"
    "2W3Lx6dahLKwiitAh/0u2/v17LPikC6FgMCiJ4gCQgQwNxOFG6R0xRmxrYilC6A9RxnQl2+HgXH7tm7YtNFaSHoPrAxPK+ag46Wj"
    "dTc/W8w/citM34eukSJQnEQHEfPhzioBPpPm7XnD6Pi4bFgMzQP4t6PoVdgwGG3wizxtKr1ttMGiS2N1HG7WLIGcF30mRTxhVsG1"
    "RpqvMMANYmPW7KN1TkEVnTTPHN/lpiNeG+ZFCvg23Ds0Ew0vqh2qKz7QXtWLzfyp34fxxstcwT9WO0tXdxSHbnq80SWzTunBR0HX"
    "dD1B+0NkGY6CIQtyIna2HAcihuBnzpgkoZ7mdWqa+TLpHvKqgzv269E/hIvhRrfObnK+2+TGsHIuKk+K9w0oGTqbBD9u0E65XQgG"
    "hWTvJFW+RXjuGTC72SyFqW7F5bdo9r4dD4qrqO15S6c18u3owGK7XIB2lCUJSWmotZZL3y6QctpeHv1TCnL5Ipv32SOFbySEywza"
    "jkTuoWg4nC7SEXAk8gBXFKISLk3GfVi7CXsjkBJMZgNyWkHqMQR/jX+BxHYYhEx10u8htNI25MBMruA9Im1gD9xo1HThFSfCVFHT"
    "+sBwMlBgVsPlLDqX7UAd9cl8NElvUoSjCslzi55+oH+TdXeS3AzH9JP+nczm4zzNs8vDweF+9/JwMZ5dd7PDAxEWXU+oAv3zEv/T"
    "qkggpl2w6hj5cdlNqEU1z1TFn/z0IfLmxQW65y5AUkt77PxzyEedzO74oBn74mmzBltVKAhFRWQ4af3SRUVaAYJUk5Rmest5GNpe"
    "44DiBAjTeb/RgcPJn0ZeUgavxS45TGH4IDDwe432MCAoSOfbUr5SXNIzHvrx+8U4SwdxRVy/3w/wCzz4OuTBt8L4KPbIrhDRfEYi"
    "VwYkq+SuMLPUAm2v2AUFv+ZXuEvefHgs1k8/zC5rjrBYB0lq0k8ur2uB9vhjwY3EONz3GFF+Y/Hfxwb/QNwngm/CxbNc9jpll729"
    "bvDr1RiRZ+vPsjlQxwQ41Jt5MaT0pLO7IJ8PKasqUOLdEnUQ9sgTdxicRy2F30aSKJKFjzORARLdtV6ib9gNfLeBb98phl0li8Xk"
    "g0ql2pHpwgj4aFlgvGIwTa8y5a82k6N4DFMDLzDVxK0Y1+VkrLziRc65wEiHxVrxs6OnQDn4b4xsHJPAJqoUH4eUOuwEpnliJLkS"
    "jfQGPHk186YRGLDuH14ItNqtGuhSwWt0K3zz9uz5yfG//XL85rc4uCanADglyctWTznat9ihgoEFRAYjTnw2EyYb6NT4KsXeHflW"
    "5m4J5x1i4ptrdPzyzbFaeWutSkODEwzHhAmvHmAyrAfo8qSGiRHjefyYLlpwSahp1VlyP8TBFcHR2ctTvE3PaOVBTkTAPZQXUnRi"
    "LVL2cAQ5ArQ1a7xv8FSqA00majJBoMY3fF6ZyeOLbvAS+oDh1hOCNgOtBzNnsls/mgigR+QvSwjBaEuO8FSkuFg+c7nSNBvOJyM8"
    "fNXkxDXqL9lP2DAmEphYgtBkTCsTtffqV3XEJgbioS4ryS1u4DQQdjEsJa3NBCdKDMozXBCe1Q4KMJlgPsfh5BgfJlQLyrU4Tt2x"
    "AXn9ckypvjox+W2zxyYQuI6WNnf7zRxaGOfkryniKbqwaeDdgDadcbkjKL4bvAGJQfyArrzmJhADDZ4A4/vZbCBsrFYIjpb5bXIF"
    "G0xSRSbIfURp1vasNGuJkWJNECk8AIL8hC5+e5yqy0jGRXJCjnEUBN1FiqnGUyh6lOFwpgvDsLAs/EVDEn/PYDTiT8623hM1Grm+"
    "9jy5vva+JNfX3opcX3tfN9fXPz1zls9nwGGroS/tFWJUzMJ/WtYrr8TqJp8Kq7lniIkV1FqdK4r1padak5pqZVqqbVNSmemovN0r"
    "Tbp8Y6SmQqddBGLkw0Elp/qsRFN7PaRRzBlvZ6qwMk2/Ozn66fUR+SBg6R6mkbGyR5+3rcwYrqMMq/EIDYSVe/yU9gQ7iMRwta/H"
    "C32KGpyRhJ7rGQIiMeekdPccW8HZHorbRMc/EZOVF7gGpOyeAavI2fL2zjVruii78ZVKCNDVHU+ubyOvS+mz7yknQ7fiMy6ODJGw"
    "avknc0XjAbFGAza25BCgzox7A+vQgJ/OqQFPzHOpIuvBEa+NgVhqEavR65rd55rVY7zL4kW23QrWzq85LYfOrBxaTXCYOp1LvdPj"
    "V4S9r5Ols8mV0FYx9RK7DOTohshJ02/NUz00ifSWDukZ7hbCYxVkahIwo9La27mcu1317LsgFEm1RX8Of7DytctU7TVLhK3FpdTt"
    "nLLdpVQxHZZboUSrmt9WwnfDu3zjHgcgaULfAqPjPx6dHmOhN8aozvBnMzh+Ba9awfGbZ6BbDtxxkdzae/GbHB+IYDbiMx4+2Duv"
    "c43rh4sFEdu8Tf66omrvl6Ik310W47zdZQk6Iu2rw5lKQPRM+qRsjkcgu00DsSFqRnys3CMs17rBsRWsx8stSHgihEObpLqeTSfK"
    "usxIF5DbpOSAbI9fSzKEZ8t0LmexKTKCaOG4DwrPqOh6NANkKs9MqZ0F9R0Pr+A+kXfWHl8eyQzmaKBSf4ttqH4bJ5YlKwjMQftk"
    "0whdMiWAIeKRv3AisLXIr486hyLKBZ9VruiHZodDJwshipS0TjN3ibQnl4eBbIbGK+nGlFYrCUfJyUA8gXXK6Jk3yviIxuNbtlfC"
    "+5Xqgx/vt8zbzXmw15nXyOCzi0lS3JkCOJzdZS2u69PetKaGNDjgu1tNsujOdTX2KrPB7ZJ1wugK9SH69t+WoDX5lTf4YxyXM0ft"
    "lTNHmfRk4tEnM/3AsTsO+j08pUTErldOgDljFj1LgTrtDzw40f9ncnScRIsfrmV/1t3oGLgTRRTMluISAcdZhlPKVh0BptN+6QAQ"
    "7ItNRQ4Tk2lPYQzlGsXIdJqMyubIDUhp3iBkZ0MKmtVskOwlwnxk3zmabLqEPFxisl6DL5KERKE1uXCq9pkBuKQfmttVP7VQ1gW6"
    "ko9Lu7v8fygblAlzFMf5bF64ZgoNeHNrXZzpR1vz0Qx0oVHapRDjjO4G2RNE2QbhYF5OyeD5y1UmoOgHjem08QH+F7x40X39unt6"
    "WguOl9l8ke4+TbMJSD8NZIYgDWkz6x1Dtx4vEPMMuOwbyjOKjRLb5Ds06FH4fYpFntTRR+a80Whc0H0jx/ov8O6SwrY0Y89r7CRF"
    "dI/1yRYfBwLSjHxuAhwoXrRmwP5jtHIO0cEZyGqZj/toOGYuT9UUNdMg+yC4Yn/GGIOStXn0TBwIC8YjE60Vj4MhuZv10zH0tBuE"
    "2HOYQZjRZDYrQkzlgC2RxZLnH+YLrzKWGJwvJx5hfXgpsPZeke/yfxE2ZpDcLaHDoL/+tsxhXwxRncjiht5lqmykskoSNlavx9e9"
    "vV4UoqUUNwYo5/JP3nx3TsG7OdpehnMo+Bv8idcqUWgtuG01GxSNYTanzKQwrOkiEmDpmC6vuCPTz5B2ZHhv0Lg3bdz7j+Dei+69"
    "1917p6F1tMuTulcg3iytoxXYQdSUUvLO2BPDaHGRQuCWMDyudHsjkY0TXO5sY6IpTBQUq50ZQwOU4pHQ7MWUSKnBDNPSFIpnaWOa"
    "wIkXZeH/Ff0++Pio1mp9iuu/D74L3Ty2mPXLueCV5p7GKJsvF1GrnPFDjxhjiFOGC0QZFnkg/cQQcbQzVGcCSbc0HBXcMLfyBA5/"
    "ry0HKVXBMuMegn0nJbnxgFCvcWz5eThGHZmOcooMlGUdS2YuY5YomRmb/uBLKzvShRnDg438cwUrA5kTR0NSiWVCM+wPku7Z2iCY"
    "MwtgoPG/fKOS9oU14csa/oAuD6g4wMgQqhz/42gZqKWhDIBHWbb+qJc9teZ9Rf4PVMawDZp9Wj29Dq7tNpcnk7HZs/PWRY0EMc4+"
    "6ImclXSde5C3z0PBMumoLvLqEpi5/kJ2wOKZ22QgMSUh5uOUwBn/kPEvzN2ZyEF2NXNLDGT7xve6pIeKKpITE0akSAQqlsj1BClv"
    "uMG5LnyxoWTllXTokFPizpaizQCmSQ2ROvlH3sNr/cMgvP/97mB88+T+d3BUf/hO/nocWmXRLfQwiNzCwff5IkGUmQ+T9PD3cAiS"
    "dB0Dx7qt1uL948v5ZJ51v3m0l3T6B7+HT+6HPpN++F2aXwIBK+r4z/+8b5/o92PsFrb0RPVO63N/P21czpcwYca4OHKEVuzno5Oz"
    "46oShgz8d8TxwMpkzmSjcM2cB025VDV8xU2s/8638CwzCmO/b92FBONZev60avW9MWl7MibNdXyIyn4PjrPDZk4O7u34Y5Zvd6Vs"
    "+0dqyMDxulC2PSeUTQR3i1+otwG5TMb97TPxuD55ayPc9ioy8wgHeJF+Z1+m3/El6dj7vCQdK09AC4EtQ18ISlwmRBqHlXr808mr"
    "yBZ/Vnplvw9FZFwJE0Afri/fnB6fnMHRefbWtt5H1bb+OPjH0atfjk+D6Ica/l8TacMoXyP5S2T0qQVxuflLEOrHhT8XBNbj5JDB"
    "G6pZRRZMOrlXSw7SNlO+ojAvDELTzOKkFqGcjJG+tjDBJbe7tdYGz+ocikYAPyVWyaMqXzrt7uz40dm5Y8tX5ottHdBtJ3ToPvua"
    "27lSELC0tE7WijyDFQE27Lks2oBIqhJo8OroLLF2VNCem1Nhr5RTgSv4WH2t31X37ivuzbuw1z5t0APhECL9ObRHyIPmp/VdMtvD"
    "pByPtmiy7IPyoLltm8BVPn3mNH8OGukXJNPYeOFtyqE8GWZ6gO46l5+agGAR57NK6L0haTFYamxFIvLpYKRoChPH01yUkJmboETf"
    "LWFeAtmXORJPXRh3VTskhEl2S7DdvixRRiy22PFrJrQdW/Z/5Z+J2hv5HPyxJChKsqwhdp17UYZeCDsVF3cuFn9p5i69M2dZ2sPZ"
    "JmXanz3BRkU0xajSGeAYovVakO2st09/vVbd8VS3SelO0MJGVznu1RFh+rBDZK28dPUnhgsFWS5BUL3F0ADzmnOr8Vlxmha5Xliu"
    "6OL09Hj7C5oosw3D8O8AzO7FxtgwSpdBDbuOhF2DsQFryuj2jIKUZ8Z3eiZ88OTN1goyHqxlAOln0KdFEYNt6FBUYTfw5SuTuiuj"
    "56dlYAuURz90Rr+yf+Q5x7Z3tTg+xPh2eUmMJkebNGlPsftJiYNSHhW6QLtKigpvZeme7If/XkFDV14aEnd78H782RxO1ZGtGhpm"
    "NCHQfTTYpBM8KhlUuGvskdtxdl1sJ5RAHZ+8FNNZNRt/bEoxpTzypaGtJFKjyettiNRHj6s4xOTrjcd/jj+MN/KKtuIke7elSEnl"
    "zLF5rKTxiY6WvKwFo88MmCxP3tSZPFLwl4iVN543TosMlKSXbx2NlQRabdkAXWwwzkDx7+XFYL4sIvg+9kePVWwq95CzErc6zFp0"
    "mF6F+nqVYPqgYbR93uBlTRRvE+tpTzQv4KodfRAbzqWmR+kqx09HZNvU/REjnWqY7MOX7QRUGb03Vi3c9ou2mgP63EYfWl6jHddp"
    "tG2FGpQXrFa1gP/McdldQB4fksM5u+eBkDNNjCPzm+BRbDkY2QEeGK+BF5Jlr6M+WtnIich1ExIA1hgxIjSrOOjf3TaCAZ7cEXoQ"
    "xBtnx7VTyTpprm+E8SpPrw/bG+TAtZyzK7PfeuKBDSudJyJ4fVTw+sjgjaKD10UIE3DItzgdNqBCrgL9bFAFtivQ6GuBhFhgLz9n"
    "NkscxD5sCE9Pqt50zbWV5lypHXq9L0sZqcca3UbFI3kvgN2z4897LDkH94Kxs/5AWxWZk824OjMFsiP+brK1LYbgzb5rOMmwueXc"
    "Vm45TXQt8KVhH0DNga1NwgMp3PvOLvoCji9JJUAUmnTkh+U88aJIuf+iWkufMLpzoSulhV7p21jUFM4iaZ6OV5rR3Hpd5c+mu1oK"
    "R4ISNZn+TV2DO0pkglJqlo3kMDqUFx6pirzCQvdctTy1TJCEtSKXqE8LXP3PlLa23gUffLvgr5HGvmxvCFKp2BtfXTbTK8JEYBot"
    "m7F2YFtxj2c4kM6ngXR1knds6jdeyRnZZKmw9HyShaX7ExX+bcd1wIHvI4RQwvQDNUwFhhlq92sowxV3WM9h77eS51Tc0I5Ssd+q"
    "qz0T2LAbNvcarXYDm4Imus39bvNhKCG8rOJBPdhHxx483A4eIC7KdwHnDTAQKvM5eay6Y4BetyibQ5P+/yuNgBsTw2g1mg95GM2D"
    "brMJ/x96Pzd8Q1IYAcKAhbvvd/9E18Hde4O6OprkocTzlJqUJUC7hH+W6Zf4ZU3WHz50Wt20Ptpm3E98EKz/3zcCI468FNt7ARqT"
    "R13HE3H74ZTQv9oCvFj17eusChXbR+xNa9TfkDeocL3sBsuZ8srcpNkD4bi2KUnoL9bVzmYzXiUHJ88qh02HZRuGcDqPcuXHFdv+"
    "51EE+0vOnOew9Y+CYED1d9Q9xAGtBUZ/41VXkuYNOC99JLqo7r7JVoW4KLBla8Et8L5UOmA6V+Hi/+hCnEeK3nTNWmCKi4ggFhb4"
    "r/OLkGYi3ll58ZnjaX/+ET3GukHrUy0Qf7b1nx3956NH9DcdQnhhR67W8ObTxU6161NeznOYLzB2yfYNW8VtoXxrffkH3Q6Cz+SL"
    "kh6tP5S52KDGNtuN/S87q17uXdgSU+6RmAwns21sUdZnhnhUC2bky9aF6VeOZF1j5S7QBDhfYFx+eB1+KiGFW/5uLb9sfc418ORe"
    "89Rbjmsbr9pfNMZPTn4ImPs7z9wz+RnT7uuFLGR1IP9MMXSdAOmNnP88qXKTBfVKfGsmgWezgi40CZCGpFdEy6GGY6JHGDUUmC76"
    "hqHvpgka8lUJxqETyXTsCWPnhYrPNhKZ3W4xL1jFfGBa0MHQ5SzwmH0I6YUbxmC/9btpKu5klJTWjafz97oSt3emW6TRJcNxUjtW"
    "lt5X+zB7Elnu+RNZfgm01R5BW20D1bSp96KN1KMulnfNe+USoJURl+jGJGokq10ZjKyBhOxklvKqo1Zh/X5cpYt5woUC1hxqdnQQ"
    "wgApEX3Xlml3bepzEl7uldGz9rucrHNWf5FcY5ymMqohilRKDjexQrY6w5QT4+s6fcJT9TrNcwIIa4hbe4T1TfJxzkiIuLf7Y7yJ"
    "o3glmPSbOTochY1GA+UcYkT04xMi9ry9kkiRNQVPy9VS2Iq+XE9zxCLiJNAwSVDg13F2DR1pUFJSvmmnkD8KQfuuTeHmXaZPMrsE"
    "0bP08jqdECjWrxJyC1vh0REoOyFrmUjjo1QAcNWQAkX6Qoy0ypNln6w7+LMQaZqWeZ8zH+9yYlLKYYrtIVDUq2QkWhFYmRqCiRPh"
    "MZ+tn3JWUJn7iT+czEfja+j6zvPn+71nR2fHLwnkrrx4IZc4/vHn41e9U4LvJTheBHLYLwEMGQhA+x4EoP0yApAduMG7nOOYLqO4"
    "ChVoo6w1Xhih/d5gfulEMZ/Mr+ChmUeQSYbiy3aXs0ma95Nsl+b0bf+P9BoTYr4jhEgx9XjB8DwzAU2sYa10T1MLsGnuoUEl1pB0"
    "868KXbDDO9ZOoB1CtN8jp3HRa9oVZngFDBy5tUo5c5fgXR/sozyd0pYSACa/LWGXDZlHG+zY3GX+SRTxG8YCuhgUA68brx3tiz2R"
    "aD8iigPZS2xVhoX+dkj/wSRl3HkRXReOZ8OQUFLoV51+xhu0bOBMiK2h42OtMDmumV6UevW9CImV/Xoifn4XmLt0g964ObfWEgN/"
    "blAD8OHIm5DnhqTTLIoG2MuPn2KeZuTbsQjKk6hU59295oW7jDdYKEsbw+VkIoP1fh98PPgE/P7GP9PhD6Hb35vNhoVfGoOiQ9oM"
    "99XUzVyd9sAPcKbMbL5use+ZYMAG046J30+TSXCfeGsXZJL7AXBhgsbEZWhQQ0/Rui+yJsqTxP1wmd9vGFIDI34xEPIrZOuIiQIn"
    "apHkCMJdke1tJklR7+p1fJW+0WR0m2SUnn0+ibCxApac5y3kehFFTFzVySidZLYimg2zEKE2Z9eFT0NhbXHvdegL15lBfo8v8fv5"
    "BMHTZKBFK47iav94bLMBMv180cPPHTazQYiaQ8owRd31iiC3ynMGE2Dlf1vfbqntynbKHJQ3aKmg92u618f78UNMoo7GODRjlzkp"
    "maUIM0IxOg++27YYbUbrzfLw3RAntcWCCFFH7+U1/lijZBksjN95gK82n//KCavuWVjd3mZtltbdZenjoU1/pU46dGcfEFsQu2cn"
    "V4yaIh18w96wNecsor6TGk5CsoGJAW9a/NDk7vTAwnIYYboszeN/rhS6EcmAHU5Q1mO+PBpPKgS+cUliWichbJV9zhy0ZzgGMIWe"
    "B7n3xaR4ogL3ZVSgrdAJWbisGYg8bPyeNQuhQ9UCVo0ClueEMkPzqMGJqZW1sX/7TuyfP9rPjgjcLPZvbazffkWs374V69eSsX4q"
    "713O+lYEXNZY9cqwOy3/e/QF6dazaUCVDqQa4OmnAqmwX3SiGT26RKex4F00B5WmBEm6GGNvKXVdu22rH7ibeuPZGDErcKXiihNt"
    "kvYL33FGfYFTuepjQ/sg5w1VF0nHzVJdt8lY7gIJL+9Jkex2yw8CJNouN1KkGVAy2q82GHK5bqzielw95uqvRY/eRcZK5ovkdtYb"
    "ggY5f29Upl5xFB0wg8XCnQb4ooEInbNBZJXyB0wSxbhdoSZ2vLGt+58X26rvBS2WqeBs7ew8a3Ro/2ZRYV3egK6/vNnzi89pV3KS"
    "j9LoVWiTV0Ww3MY1slGNbwz/qtoxiJBwpv+qBpi0/vIGHPUafra+vE34SpyS0yXw4bslGx1ztjcoM2O4Xd++qF8Wq65s7oGxosNh"
    "ivEWWR2Pa91g0r/8nCZFExTqQNmFsbFtJvRoWczrR320qnbZ1CPtJSI3IRp0tRE4XNXy/qOt+//FfOK+nOyXsyGesB+qlvP+v4KL"
    "qd69Sd58zY65k19JgvD+QbOxMfkZvo657aVtnIYow138RW7wKCBi2+gImM567KsPSoQEhbmlHJg1PlEPrVPdyAi4RKGgwrdPhXTg"
    "TTyJ5nxtTwPDkdWCCFRr+FnDilaFGGjNFK2d2Kq42zWn2HqFarN8QtWX/Dxw7NJI40ut6QGD8gVwK+WDb1tljjUJJ8VPexPQL/gT"
    "YXFk/9TQIAST0h60DEr7H73uc+GrgZ6hWAddzm6/8KCcW4v5FfZn1RlESmhubz1UaaWSqtVbBy1j8aFSfbfrlkKu0Ig9wi224VWe"
    "1X2/6Vqin56HThdJ2IWerTK05Hnby4DU24awfjoi91/nnWxyZ2X1ho4Is3fpbHO2ddva15RvQj1tkHbnjwc0iVcQgUUFxvuyDcPs"
    "IQIX5B9ml1ANKNbDBHiHQJ8ra1/rGsRqOyvXp/NPX5/sUjCRDk8Ah+j2xsqTvNVuEc4Q+/2hG3mnudKVHGt0rafGina8K9r54hX1"
    "+9L4dxH+3DFTbi5nk/HserXU8jliPoxsr0oi2LP5kjFFe9sz9D32wXV59J7jQeNzb9kn9xZtY9tlh4ZdLb/uCgXCMb4ZUrDrpEJ2"
    "TmcQAea95FOAbmVlhjDXd6FmeCuQ24HyVfC04d5/OXa/WvD3OQw4mcCk7MKDOKz2HNpvXE7SJDMWiR5+tjuR4dCyLx1adk6PT0/t"
    "QD7LEulYIS1DojxR/+3NCzpA3528ff3ujEWkN8ssnfbTbFR6k/+5TG6vS4/hDLpNPhiPqQnM7YJGEzbWSHqV+TVha0aj83oL/TOD"
    "OuwtkRhgN2ilD/DK+PTd0Zs3x73XL34j38YR1k5VlurBXJ1Xd1DJFLPER6PYqOXF0aunnjroJ/oy92b4bGTXOfuA9TmQIZtUMJwk"
    "dNtzDp+vLn9hNthqN/l/0iOO68G5bbX3Pa8Ycm9CNyAUfzfDtGdpZMwPFO8hbvgM4yrG0t98ZDuZc3m+5KwaszlIMU3kmEbgq26g"
    "IHIKrpRqHaNHAvXkwl007L3w0aMCMQKMGA/Hsa6bGxSuN4hxTJhyQ+DCFDVCDZJJ5fT45OXRq1rw09FLVPZ2YTs56dVDa6W5PDZB"
    "1RIxjxKK77s3eIx3bliTfG9tHMxO9165MOrP++Mktx7LJFbW13AONvYxutT6FuiggclNy7UCGZTemBWOL5N5D1hST7jsh5PlsLhK"
    "ZnkCs7hEn7DFVRL0s+Rmzn6Q4bNXL/aOnoYrK5kmH/opMNACFRIOed6xFSFMa8mLEN6mwVVykwZJAJ8Nkg8BZjZGziiC8rHn9hdW"
    "9dUVI0on/jMFEeTSWx2zpShsUcJ7+dp69fAhvuJGCnKnWSRZnvbwh84+pFlfgPFM2ZSQ1XjeAkxIGMB2BKF+BLw6h70ZXEM7eXAz"
    "zsf98WRcfABtAk3m82kKg8qNMwb0uluElWwSG8bdBy0FB1DX7QLkgyLYC/6cXcHnrU7A7DRoH/DnNm+C/p6HwgFUOLM/5VOaX0Et"
    "4jHWZb5Z4DYR72TdRq09ygU9SzFAVES34GM926VC0LBZpvz+SL6ntmBOyPmCJ55+ReHxs2dvgnYL2dxvQQe63P75jEywwfPjX5ud"
    "ZtA82G3uBf9Gg7Fm4nYMTEFQKjZS4wZ0f8sFqluGf+mWRWNWa/RR72pODI5duZfZpMrzXuTQjTBLHciCaYiBOeFVUSy6u7vp+2S6"
    "mKROUNDtHJqhQDsKqMF9CCoq5RW5REfXMSmn5/BoDquPiuu5Ii54iA7OoLAi/v0lCCyowi4ov+EjDpBRBWjT6ddt6+157+ysd6Hf"
    "wrfUyMWni0+lI/L2PBxlyTJkuMlbnAExCEEPUIbWobqcWSWw/t4cN/GjdqP14KDRenjQaMvtrF62HzaARzZazvNut2XwBVUaFP8H"
    "e41Ww/fSV142TQ07HEmVOmjQ//m+b7Q2bowjx9xy7z/c2Q0PxugPede7nkYv3r4+plOO/mjJP4wnlJ9c3HGlwyFR092SfJJnK48E"
    "UM0+GqxqMh5dET2IQwLjsz4gRYRH7eYbSrs4KRhniJF2Evy196jxEH8QobZgDmtKYOwGzJuZmj5dWEOUfSUseP77PMSzSPAq0Qn7"
    "PfaHX1OXzPo2HrEx0KdHv7baHXOgHSCBTxf2HnXNUFaUAh/U78azWcqyczm64dUYzser//6/Kb+HFd2gah6+W+ZXbqU/g8gH2tMk"
    "yabuq+EQK3Vqy/FOBj1GyfyY0mXe91fFdPLk+/588OHJ94snp8X48jroBP/f/xOoLn+/u3jy/S6X2KXiOCG7ySDv20RJVQo57f54"
    "cGhNyH0jDsMcD3dKPOUR6efOJPyMylz5K/TzLz/9NS0KEb9TrqsxysaDj77FSPJFelnUCTy129ptuTM7v0mzIchu9dssWXSBmd1e"
    "gRBasW7uyuoOGmtA/9YzitNU6nB5OpXg76kIn4mlGaR4B4IeH+myyFF6A8GluEqDy8l46qwf56kPx9PgFFT0ETYXikHTN2q6BmKS"
    "uQ7WHSpaoyJBMQ94UwWT9AaU/IOmt+UcmyUcimHwHAc7+e//jREjUHzjBo3dbO5seQKWutJqlvoiY4ToczN+KJ1Zr0zBWRB2Pp5d"
    "ewbQEjL9gBd1lqA2eI3U3KP8NGlkntrE5JjNYmJGzUf3901G2mqLY9j+6vnRifnVAdmw+SP42/vJ0c9n+ov9JrFo+cVDedbXVLlX"
    "qNPNgpNkkDgSOmlwiksjYgD1hk74BU4AjBwkThpyaLP7KSb/Ad48n18HaLODlU4C0EjRExmEsc7+fjC4mwf5JYr8uAjlk1hWodi7"
    "XHNzwe3PrhPQRMh3kkOPYaFiC+vVLJxyontpYtZ4PvLfLUaAbWMl8ghf8ZG46TW+slXJy/QyyQsQDXM4pi7Trtp/vZc/HvdOjl8d"
    "/YegunQCPKvB/wl9JdqCAPVzS8ZCQ96HIs0pB89V+j7qnZ69fPXquPf6XYeNfi2QtqkmcpmCrvVgpRZ8yYJWnF4PbUiI2F++cUWr"
    "tq3o3sfCBPGPag+qehixM8Ej6/5nVoli5cISEJBaqc/wmCyoIYd4HqABCJ69xzy5h8Gj9ibkWa6educmn3Jc/Kw3QQ1oFp1fxBYs"
    "D1VmBtn9tMRcA612q7YvsS2MdcKrg+fHp2ewQsewQg26TcvRLxkrwhLGW9GPbIRxDAoSEn6CXi7SJQBLxT09DRV6MmbRXjrbC785"
    "x381yMARhXUMnPwuaAm90epmeTREJ1djCqEhFQYvc5nuR/ierZnnrHBYNqFbkAiEwm/IJi/m/f6HbnDy7JTsyndLSiVMv58mHzBJ"
    "VyfGchjA8zSd9zF5FkZGwqNW88f6u+y//9+h+I0+1VxzW9UcovIjI9DFQgSvX9xhgfLYPrENxOjec3UfufbjlWNtl8da1WOzD1t8"
    "xs2D3LFKLFwp++FX9sf40pFCxAAxCgaOw8vrXh/2PAyTK6pRD4QlSUhHbkGqrEbNeExOoiKkstO3r171To9fnh2/YYa1myzGytqn"
    "ixy9e3lKVdyNU0St4At2iqdaju7S5QizkN+kEbKiNDs0lfuPYTLOLrNkWLDq7VOM1Jn9wDqyUfdJ05mAALAmh/rBiMD4F+ETVKg7"
    "eAxwf1mcwLi9fKshbGyfKB2y3Bivku6CXAcWugM0orgSOUrpk5SMTbZMPkqRMxYUaWVzSgs+zpY6asHmL8+W2ZS7FNucWbSs4dt5"
    "qqkWFAFq8DQUgThcUgD4igMGI6tBP6w1D2w+HbY6zVpTHLnlQXWEWb8mmsJunaunFvu7GWZorwiuiT8P01vDYkDv2uJVP0P7j73d"
    "Qgy/TjHmelZmwEC2wIlIWzfg8/UHKg8CZ2lHu88nwbS9jHoBksOi6CEky7kk1ovYQGIVzzxHYw8vHWYewS208Gl4zhfQEN6C0Hqq"
    "ZFjVru/SzO8L0QXFORqUrlzT2SgZpQN4o4U48ci6ux3Q5KCRWlcxoIt1l0GARCVduWoVdhTHitLrJxmK5h1YmNrOSnynClZjm1nI"
    "zm2CjlSE8eKYZN/NBBMVLvuwWoNJutJtn4uUJhn5Naf9GcRr8gINzFtx/AzkFqTRTKS5lv0VTlPrxhPXnGw/c3QLQ1RUrJt+cL12"
    "KUMOdC4R7s7lRItUg3ckwmJFJjjRfD5xYyYMHFYM3QoJiMpwrjZRVakC/epPypXqVojDzeYufjktM3/gJj86QSDTtjVQPH2g3nQ8"
    "4ytEngz5uUIwZ+nN6ZXHFU7gQvL3sQVvL7zksEGj+VthpfINrO0bGX+xwcicIcnvzOQdzWarNCjE3kjXQrw7g6KP0PZq+okVToZs"
    "mXrpx7e/vDmLvo19uZdk3sbvn/yAcFlcb/OiJvNdA2eMYjMmQfuvFJScwTflvk5QUM8XdMBG55K127AiHhSxL0AQi0ObNUZMkxqo"
    "nw5oOiiEbVqCiRHJ6Y/XAIu5kDA0y8thlqRLvM8a8GYAbejol2cv35JP/X68gXuoTfgbMD+uybd4pXyfobM6JOiJnA6hf6nWrQ6v"
    "in85CMqNp99OB8OzzvhyGj4Ada81vBDL+Hb7H+QW5NnrDlPPG0vCy+Dykb1C7orFX3mxnYX+w0p25K3t7Pjfz9zKvogibJ5SQRSW"
    "D90Ij88BRVcaLmPsOYRAAFGPPcSYDjAa2nH1k2Ln2dufj994vBV+AfIquyq4zUtvVyzgdXa1XDl9y4U4WMO0RxcjqZzjmhjFIf+n"
    "NIdq9ALZhn7AHDXIhUzIsFKxJ0Uek6EI8FoSr8gXRn9YcroTqEmwgGgoyq+EOcp6fs0XIPrj2TLrYWHUjkTBHsEdE/Hgm0PGJSjx"
    "G/Ghaks6DrJQq97KFktOsmoo3QubIj5renHVZY2mz7U7Iu5OxZgE7NmA8+EKVYTvvy688U/e+WK9RjRkh26DiLGOLylpIVRAzC6b"
    "WoGFDw1UQ+ETf4MSXvZG/l7x+jAQ6asvwZoH7F+rRByJ09yxqlvPav6Y99fKQFjG51br5anylpchu/oUIGaLC9B1qJGutI0BYMft"
    "cx/tkr3hTBo4YDVqnJHuPLxNrrLwouag6wMZ6vJoz9nMn8LjV6FUVsOzwnaswCtm/fLgU21VdXzjZJY238orau2jsaqussvHvvMB"
    "um9UCEFriCGb31aIsmix4iPCk31ciBKHP5gZRYNnx6c/Bq9evn55FrRCy3RjiZibUBP0Sxxrlr0slHNBHolQpmVws8sphqZgZoeW"
    "zOyw1zSAftGEto4pYJlGlty6wgo+t3czNGccVMAm8LjFYj2Ef+fyeXq9JF4KugiaRg4PfJoofWyeTsAoXj5/HroRYR6mWUpiMn+v"
    "+ShOmHCAFEe10uhzCsnZWR8KgkLDEPrXWxfCLeL2PSgwlTH7m4Tdu8Bfvu83D7WvDKbfOKB+k/6sCqlf9b0RVO+NbXHd/AclH3+9"
    "Usq/vxRiBf8eJxN931fSzqWhrYEuuGG85tKu5BvPOBfS332wFjxTtRdgbzWKYzoYzI7Ik5Oc4ZW5Tzi7z3OC0kiT3jyH4X9QP+FP"
    "zg4Pf8NhjcFbVMg+vs1nST/H/6prSo0MJeuQt7VcPX1lBAMYTxtwXMMsIw6R+DY2O41jIo9U7qz8pSEUTDRY3OSs54kIQ8zafsh/"
    "xg4CnS6gP46rQ78kaIvqQUNWgHYVtsiJIBKnKl+aeHjmRdpRK8iVd+FIoNzwUL4qMbynkwN/anqYXZhUKze9ao9nW7Unyla1qSIv"
    "HIrTpIgz1FZwoaDVTD7U+VnU3Jc403E3UFYKCbyGMPHkKkshLBjmTW4xacDuUeRdQhdeAYGnzhBEM2rFAcKxjqdTThfYqTUf7tO9"
    "YzRKpymm1IKqz0DzHJFHBb3fVwisAgjWudR4DE3CRiVw1WdP628JxnRXZgo3QY8JOTRqx8FP0BhJnynI4xxuy7egqDJj3RGcxPAQ"
    "K4EX7Vr7EV2P1mRpihi62YsbwckyvbxGNUvMEcLfwn7CVFeYZJ3uJbLgNUZ3zNS1aoR933u4j2ZeahYTRAr4W+pjhxNH1mlkVNmQ"
    "8xS/g5mZgNJwS5bVHC2WeB97laX51XyCG6be3g8GT5+fEmkWwembEwQkpfJdwrh7lixhAGKORZg+HJ658JrCC6oltNCfE64efB/8"
    "1z46ZzZp+oh8dYxS19OHCJuHszSZ3SEo5XiEHgzNmGOdROl8lhlfzMZpcLckbWCGCHucckdPgMxXa41e9uZpCqc2LDCSFAye16FO"
    "RYPLpBHUH+7WDwLuEw9NOD/x1FORvTbPGbRNS4V4m/Sm9RBeBBJDmDI5QOdwZk4JyptWa0+k+ZyRoyasS4dgmAJOx3n09PTs6M2z"
    "3ilDEgbPVBwYAiZQzswgGg5b9X+k2SSh7Mk4lFE6oGAzRDIcJNRyq1mHautYlgGxBjb0cf0nEl9wcKP0at7n7uH/NExvN8ArviXS"
    "ErSXo9xLde8TEGjwDJ4bE4/pgHFUSBljVElk71O6yhQQowY91K287kHEhHWbYNANlBwg7aGply4eaPLcHKm/ss+H3A6cWvpmDt+m"
    "02CfJkAuB8zaHsyO+KJ+xhISwxxTnZgXJnfQmHlbaBRm6GaOL+RUyfZFYid04wPhZAqzl07ns/rZFcW/RoLbWbnxagxy/ZJwYIFZ"
    "vJpfXsc8p8fsYZWjQ1IQjWfXkwbTX2ykzaNra9mPnyZ0XOWEesZjEsFLuDR4DS8m93qezoBZ0Uq8wupV5B8tpBwPdU1cXIgeishD"
    "WAhsOt2FqYD/yGRaQWQ64/BiPRB8SU8f3jxANzEMhKF5BU3oNEX1VxRExgidJ/Mrspk1dF52vH62E8YjtiaMb06Lk0xAIuApUbAE"
    "FK4BVBxEBWeqs98IBIWKtxRp15teERuGA+5RqYRkUoP+ELYm8BQYvNrKL1+/7r34DeX+dgdOJ9TC6N0/jk9Oj85+43eUVli8eH30"
    "74TjDDudH5wcn538Bz3qiDJtmc6e7mVhYPpmW4xFP+DuX93RrXgbDia+FRd9hqfQ3087PaqW4aKHI3hKYGpWW6gTTueDZS6gpDGX"
    "toEsjff1y/yDzM0nkUHVy9t5dk39Er8xT19vQdgD8glXVtCOASG7gfshij+VBF66UiTRh0SPHv02CwDjeo9A6qoEPyiJT13MerDI"
    "ktE06YJwB1r4jfD9MGvGDHhSQbHqky948np/f/sUF8n8tEGY84wkbFVpgqJq1GdR0enZ23d4/68m4vgGxAvQMsT758cnZy9/Wl8C"
    "k0FqbG1u3sX8pvJl1G8hcV5GVQjfVqVAMiaI4qUE47PpZ0vc7dDZ5eGm+NvLSvxtG3Z7KWC3u6V0kNe14HrGCS5pd5kQJ5KXkEeO"
    "2m6lEvKFLykjOi4uac6vBbZwGV/08vwaTdRIJNGNtnNj1H+RRTcKoVmGXFJvQzLgDrEkeTwOhyE7wFD6VuCn9N+5mx3Fi446VTDc"
    "S4HW4ueKIV9OqmU+1xzngmOTPeiysBBTVMunIvC31Wii0DfFf7Xae419v7ng0qqc87Rlc5AToylelpWa2hbEdjOY3j9Xz4x5GpQn"
    "R/LdC/+s/Imz8ifNSv0Bzcmf+K969YSoCq35+PNrzcTmuKeXDqNB28LVnQ+AXKqzyCJ+PnpzdPzqmBGBoDhSOOli5DMKDzaDCbc/"
    "sToyBOFnIqBkRG8U1LvBE82h8Psncpld9GzxFRqla5hXkyGVG8JBnj+ur/i2V/oOmrJlf3sIElbARMPh0HOFjMui/EwE4KP0h0qH"
    "vNowtIgGS2RC9AdhvRbcgkAYiGl6LHQ7grWgksdj0KYn3AUT1pzFNFNfVli7fKqcC3HhwjxAGdOYhzVNsmvznUUkcKboFVIHjDY1"
    "iSZQWsEG4L8uuDc8Oif2feE1+dBUuZ4s5yMXzEBURuH+IyMsRqA44APhnBGXkPKx0g3aFqWr6dX5Gqs1P6aBygPHGSwtAaUOEe/t"
    "+2mmgkM38am5h808rXjmKVcUs5CcAmMOUGSw+wJa2RX58rqbgrshfSpwVzgAQGKGNkFu4EaqYWtpoSltqmtJ6Zr0rtFX0DmIdV5W"
    "7EwFWu0q/5yzcadyyjedyfJ2or92bJxwa099VKI6/RelAGY83W340ie7iT8YEiaiuuqkDHYN88Q9UH4QyZ2UsXsDNBAwlrvogubR"
    "jnIU1xzuF+zuBg+acQnZ9pwn72JnI/vrCi60jhNVw7HbczAUGdPegT6/pCnAAZdNu5+Vo8DiFba8bSCC8JTgBRteZqAZDQG99WUe"
    "UtekODQ+0YfGG4R9gMWyjDCPpQWHdoNpv+ka1tiaY6OsOaZGdQRp65CGYmdcE7LRr+u+wFMQO8pUV3hZPVrF1V1u4NIYmC4G8Ugh"
    "lOoVdxqWNC+2Lm0FsSVlOajfy5Yt7x9xfJnqFZxUqjolEaoPpGDLZ5kl6KqOHhp8nFUy18zA9mjDuKAvvSZFD2k8Cjmrc4pi7L1G"
    "Z/j495mc4glb4Q6D38Nk+nso3nitxp2289a20GJwHRSg7S+nz1UG4Gj+ij26N7DaM+aE2uVsGDSzhghuqYaEYMOxsDRZlB66hSuG"
    "Zz8mvBnPBhgNmoWGuR8orVl/1Lj47nHIPgIxf7cm4wJfmtjWTzaIoWUQ+QDIHK+XuNTxilQUa3hcFXWKHUgjztLFJAF1mMZc41Wx"
    "MlaKwjAB+bK/YvD2C1pIZv+SspkApLMdzfRhq8TkVUfXMviNJlUIrFWc2T+1ZldsZWLYUsKo4KzymWlVkbePsT/1RJmLOR4EsKDJ"
    "+54468eziGhXfEAvxIlJtsI4tn59mdpmQRk66JvEqOklrGFTDN9CgZRfrtD6aG5WVlxxm146jzeZSR7xkhDty0mQWpwtw5u+qGwv"
    "WjAwnsdmZLXUWMwXtjTtr9z+QMmCduENxAVr+RC7RxDnt98OQYxVorCtXHm9oYhiV9yVC9PYDUE0UN2NcZFO88gzHZVO2NTD6/QD"
    "qp1ZYTpdBz/Ewds3wY9v3zx/9fLHMywUB8/eBr+8QxzJ4PT4jD45hDmZLAfpoIG/0LnquiaMYo7Rw+v47oW7dN2v1mwfx9BxeQUa"
    "h0XTKE+KSZlfB4db2QL+JotjJUzaVsF4tQkDaHZ+3fVKuTNm5DIjnWNx8H2B8q3K6GQrdOsqFrcWq6pFrua3rWABHG5M8dim5d0g"
    "cLbECgvHIVbm9ikWhbC6Q7cD8U6FUI/GDEevoQRV0k0UyZ/VGzretASn1kuwIrK9DkFwnuNFdchLw3Ibp2aXF40hSyel/gd1ntNY"
    "KkSOact1gzJJkP2h+GqFXaKEB43JtJ0KBMlubKOpYuncNv3bwlyt4OyiDT8p4MsSg16nu60Ri1Cghq82SP22bo+vzEPm9QhaIbiI"
    "VrYTWSyCqPKaKrlLDUwpxXBsckUVX5ZSSjvPhK7Sc3uD4OxzxTm8B6Sk0a49RwhyEWfIeUitjOZ2N3KzGzl3YyyQpeWVWsl4BK15"
    "j6j1h+DaDHJIBmTsqYV8exX+gO62qDJAq7H/3CeuxFPwkbDbcejEWCrjzKyYM+mYPFjpkAx8HYu8fIN2GTLFUGdrgQ75/g6nJi5n"
    "GKzMUF/lrGxMthyc/2MnW31wnq9adyQPtca1oN6CE0Go4bKZiy9SFkSu+621BOWSZ29AcnjlzJaL0XjgJOCVnifvsvkdcGBhChQ5"
    "SWvk1oRuS8JXRJjod4N3L5/RxVgQ5YPsZ2hB5ww1kmzaGTO5f949vToBZzO2ccR9pg7NuYUXOVS5GGWLKF4preOMVOf2pLe6tvEg"
    "YmTz8aAkDktQh1oAM3kJM/lqPr9eLsSzIxjcuA8byHe5JVpZbekz+mqlLqWHT8QFAP2QpqMpMFHRc+i479IX3iJxLEYRfggK9r5z"
    "eJTM5TLnakO7Ym81E/F2KSGhIXIfl47jrXjVyn9J+sl/xvQ+2nh2acv+iyZ2w1ncRh2RTljZchahI5aOBGi1m5oVGVBJ0q2rFgiP"
    "uN3TYr5YqFzJyJJGaZ5MizSwOFcjeDGHiaX84KYnWxCxJ5vBpOj2Bnrjz2FOISnwiWMxNfxRoAoqUOIe4jPXaagkCeqsd/AHQ7TM"
    "7WR+IoGE6pDLKayV5Y+xrkZy+edynKVqeTH5bkvmHxcPUY1px6WE6FDLRmZCsVjd4BT+neGJMUlHRS0gBOIcPxql4Vr3cVcENryN"
    "Gui3kBaR/77R+lBMU77sL3hjNN6RB48djjbOC6K+GFVzzKJxaHzw7Pgfb3559YpewXgqXgFNghJ028tZV+EQR09kl1xhcje7EClA"
    "yusv3c1kCTxYVuzar3MYbXL4NJF8Dc8qfVGYzu5Skc25hYiHNkkZCZCuQNomPyJn+S7VWOcWjxMEkF1WH/Tmjeml3+xmUw7aLyJj"
    "HKC7FuzZwAOp1K0ckSne2TRIyOwFMdhmo22Zb/TKaF+Xmkm5gt8dv1/ABh7Em8qMYjsGr9ArfDvD8roxu2MtyeGO0ZOInuQ1/Kvr"
    "vRtQG8NlACX241VyiMllwHGSksAv5/lkOcNF39ixyDqwxDGj+GdbH1LPxnjZVefjaFe4dXaVy7USnH8l31JxfyL9o9GjuZ+OC5jS"
    "dOZPA21SEPtK+tapPN+xh42S92fldvIbF/SXjcWyQCMeknHZXLxlgvniyjlIhe+tfdt1VZK/SHPvJYSv5iydyohsHHKEqerwpDJb"
    "Jqfgi1LaXJ+j6saE+/lTXsUqfUsCUyeX5LOX43PVUil7fYYNiDNxGZf82nXlLJW7qSv3zO04Rff7uyUGrRr7xNwaZnqfFctavWxV"
    "i73JUpaWcdUSrl2+DQVuaV+d5css7fH2cZ2e6b5KbYg9KVt7z3Pus3s6olJv759uySfM2MU05Wz3ipxpkxnBzPGn00XxAXQl+sBe"
    "Ab+0R93LJ2m6gK3d3I99Hlj/zP5UwaN4+ykKMjXa6yRWr2ushB5KlfhbfdtoDbLc4z4oItfrGRFDTzj0qqip2djfluVgArvxzEkI"
    "CJ0W+BX+zno/WnVWiQVzE36Z0fPSPg57D33B6GJo3i/nN5xwukCj+Ne1pksp7bMcAFbaQNccbZsccRsNboN2VrWxYm4E8/+M08Vh"
    "id2dNSrByj1jGilXyixbyStVpk9qQhsKODIvAj0T2ju0mAVe9k3TQ7oObNcFIYUYV4kxfa5IL1ZJdPiCGjEaZTiLiovlTeUBXjA4"
    "u6GqbVWO7QWx0iVjrzDjH61rMNrmtidI+QstjZiBjV28AIVyIxEvGrwYowMR5XmtO5GSFA1IzzgYV+gAfrn+c+lx1Z2mxZ8cLYxP"
    "wpWW8tIqWEfaau5aYsiO4hD5FySusS7kAk+tPku+AtNxh+4Xprby4f0MLaJiJ1mRvBtzQLUEhh+tEZ6gH7L4KFzCdAnxgN56Pabs"
    "ovKpVd5NC3pY4QZgN1LejPaH9ju+/+c7sUP7VllxeisE0iuzW0UaWToaE7yWrfDHO2uIo2IBKe2BQE+4l5ve5gpugfw1bH9kKMEh"
    "/dJ4MJ6a7AYDtLUBO7YdO7Z1XEe/D3b3cIK/VIyGcALhyLzKCDGbCL3YH2L2uqsmrCwAyc9Wn/gytyqXdjKsMrbNupyrzuxg8MxB"
    "s0mHdylA2oiQVgXavV9fvDx9d3zSg2LHb39BOMknHAdtQ0WqPTnOPZuSfQWYqnUB8YCwoSq2GN49+TdZTace5zOgN7zVb0NQczDG"
    "BJeBQflA4cb/BlfoSg/TNwalfJBcEQXu+JJqe/at7rrnpaFVucr0ekRxFnSEsLW8whid81YPlqrX5H8aAvtRhV3p+xRxb8yJrXeE"
    "aJ/myMeQhTx/3lLFd0Ry4NaaCqwD75ugXq/bTr2lhNI6SmwQy4gsHSSvqcmzEwVEpK+QGWt6qKPnLUQwpDIEBXdO/xVQ5J6w5mow"
    "cje22QNGbgY4U28+VoQi68j8qlBeggho7JdKWCGt3aDeaTb2Phmt2oF6ZfR5SmxeCVQge2UjFajc6QZSQaf5qRZcrh4tNyJjn6tH"
    "+ujRumHubzVEEWpoQ5JeVhKRfG2E7xIWT3l8Ri88WyG3/PoxvfCoHM63IhWPEWZ2O55t+7EZDmggUxuV5vPJXNS6piSlmr/0S1Vw"
    "TsFmS5aTIu/1TBxaNwy0CnZgA6fAbH7Vux3PnITLNCnQZZHIAsEcOwegCZYIIBRxD3CINZoHzccCl5HrlBnFqyJlyoWtWArGHXGK"
    "ITmIiBGWiMxQ3BWDLkeCFp895upeCnhkc1Ie7le+ovmSIMrOa8oeLb6sBXpkoNsg4BEea418MRkXVhyRCRkJdSAB9snRrI8VyW9B"
    "ROtbYMgyWXV8YVIZ1NDZvAYaqlODghysiKWi4VFHNyIVLFmjf2/WQntffddZ0YJaAyxH9XfKcMWZClG1axS2xDlpDoRB4bZJudDM"
    "JiRXYww2kv8OiDkycJvQ+jHhZP1omVtxthJqVyYv9CVf+51a/D18bKYzLGS2L+oNppFVT9TS1USGLAkgR1BJ2AuKYwy34D41Fdd3"
    "aJxpYvIP620Dt7Rof71tqHdM215umypUIbmB3O0am6iyX8ZrS8HQRccZLx8VnzPgTmNPMZfOCsazEe0XQPlFZysGWtZDIjqJfWNB"
    "ShRH3YpCuCs0BINAtRunwUYc3jrWvnrfHGlEhD7rA9+P4C1jLJTAH3ybYIzSdde2hM0oJBmjAQTmhTdbzXowBg3jwDXqaiYtLWIo"
    "YA0B72mXlBkKW1jvOW3HC0PPMqbcjMtlv3QjOMFfrob1ko7IeA9BRMZdc8rs6BrWjzAexgRybm85GLfr8rKu1GvrjQRfWDXPk7bI"
    "U44Y0W2VuVH0I6gHcGJN2qXVnEzkaj7hYFvZxt/8bVTOD+io7rueMW/14EHTB+C/blirJhcPCgkuKDAcMQVcMBEwniq+Z3XHKgKx"
    "bOXW2wGDMLfSAQ2dogLtOm9vumOhZM8AtSjB8n+NSW9bs+7dg5JcNbTH3RKhO/z9JAdFYnHxuvlulyacD6pqVuCedCv0VHc1Nu2D"
    "YJMrJqJai2QOT9ZpZcM6D7V2a2TqKN08VHygaaRflYfR9BGLwvcuBtmGxL7FuL3Xt9X9l7PiHG8InvqMgFUJj5ZwVGeVK8vB2V00"
    "UH6KtzyhVWw55kxR4d/a2LmlMFJVnY4UXzuKB00PZVZUazDXEsHlHT+L6TR0DDZGQhlmh64+7h5wJmnBVewXn8ro/OvDyz2oLrof"
    "Thpj3dqjR492VoLnb7M2vlj7DtG6EPrbMGZuWlyuyrHFdn4jUaEJhyTEWHt2GWZPzGHp9aaUuqLfQlys7veqLrv9qcn4WAOBBvGP"
    "hTaGyM4Ut+/sVUSQRsBq9QECYT+HDtTp1pmgkoNI3BFpmN8ANIn5ZFQEu2xPMax+lMkBa3hX8q7lZA5tOBCDdhvo4+HONskcqnya"
    "N8q8UIIp3C71gzftw7psDVabuMPzckotnXOhN79elSADP5cpschITmWrkivEO66LUVmIAqm40SRCuAXqCAm6Gp0eYcXT8VUR+rau"
    "XNfKHB89zIT6V42juhOr0yBtKpXRNOXFfNETERvygAauSJTRdeGwrBxLnvq9xTdOw0GTuY0FkWb3vN66WGXB2PeW9Sn/qkhN/+lL"
    "LmJrFQaBWVjMpC4ZpRnRQKqjG4hka5IRIcyBNLH4UhIpAA0OAMbiMhEealTxRpmF8Kvz0IJR4MMcjXx4lewdu5C/jY8JrYFFXzQT"
    "4JsvpRPDui30466Q/WRcLBsHxRlxRDaRZdk+qGx68lisoKoqQ2slqVSarw06C0v4mWJI0/Qqk8DnJ/OCLnI0i5KzfmiTnATC+LxZ"
    "nV+vvrEobZPt94a+56/aHfrIIQVhTNcZ6N8VHZSksi9jLxuRgCM+CD8JsS4S0q+f0ZINTAxVXkZrNfYqOfbeNix7b2uevbcF0yYd"
    "x6/3CY1rO91PfeRp+Eu0QDWubbmGm+lpQx3QHAfPkUMaMnBfJpnQKSOWs6RPPh3jUXAzdzJObMHwLSb/DJj82bEncbFxq4WTi7X0"
    "asHVXU+Ale++3/1zt1VXkj5lcTS0J8Isp0Lt+r0BvQ3u6eTCCnu0jI7kxXKy+hZhb8zUujXKaLO8vErd1LpNSq2re49wc2vyFQOr"
    "QTWihu4je6b7CP628OuhZtulxDD9YhAo1ZJwiijxPYeHhheydvTLMu499LOSA2LZNdOozrTxtVg6BXk0GaSMKWumibTTxlKqruFw"
    "r4epOSYyt/dH9CpT/hMJk1jJ2GBmDix5TGfnbcvgRsKK1WOry7UgqyaESiJ1cUhCw0tgE4Qu29qwzSRYRkCdUUQqjqN0kM2h4knx"
    "zyBv3medFfusFnQ2nY/PmXmR3HzF1P9lo96rZkG1YG/TQdPq42XuXTRwlSdG6856Cjyn56LnSFFZZvbycVNDYr7w7iBq51AD5tRs"
    "8G3v+eJyKMG6KtlEzeEwJS61sw58hw+pjdIWiTt1OrsqUu/8ladW5Qcymff6knhkh5+R3T4ViHPiUKALIS2Q0mGUuDlR0V/v3sDY"
    "wlFqnJJ2XlSuwc1z/N7o6iDB6IXDity8Isfte3Rb04l61YtbIxkvUfwtnfkWbYRvllk67acZXqIMUV0i19Dr8WQegHZ0m3zAb9Ae"
    "2D5AS+MgKG7nIG3dQLfu0mwO5DDK0jQPkIfiq2s4PfLgZpzDITUZFx8CHABWBzoesIHAtquE6HsBB1yxzAjEiMTm22Axx2xPmDM4"
    "+HN2RXVTY9QI6Fy4D9n/IMbsvfpsZYxaO5kyJrwWE624qLGqNTdx8gKeYNJkTO2EW62UKJkWpZzCWeZ3x8Gy84AJ7rx2Y7DTdEU+"
    "4UITcnXS4Mo0wV6mzdsnKgxWDTt5MlGp7W/nZP4mYG2Xc9P/Aff2RkRH1uwabDw8SQYJOu0c1OARUq1KHM2LTYmfOcGzmbj5/ELC"
    "+X3GJpbLI1KHIgXTn+IiEUYY8YNaYES8+HOOJvoymk4TfNIwUoy70qPygBLu5Cx1wkZFPZFdjMKf+f4/yovzMEsvwwsuVDDyt/ym"
    "QP9w7C7TWDa/UsppXuDKaZbRtrIdu10SKHp5z8DBIzQ1Og0HbQelrxacX8QXW5Bx0iMrtzcp9krsOVvwMEjZdIpbscDUsJgSHKR0"
    "LEC0OowAaEH9WKZG+HUly4Y5o0amZzkht2nBLhgfPwlrluac/u/QqksRKkl+OR6LiCogZjNJHYaUMJxcOdWwKKIq7/2drSSlFz8f"
    "nZwd7/jVTydmpcvp+0TiQcrUl4kEofrSpBYcZ6O0PwOivx1ngyDpjwg86F9yyHuO7s2Fgc0O+V5/VDrnHznHPBVZd85DqdVHPb63"
    "z/oTBH5sW8nIt5zdr6xcG0Oo0dR8DsulA5Ln7J8tuEzH1+n/QMFl1isogsZgdQyxNvDm7LOsc/SlLfPsWNdTSA5wSEFBgd2qKUPG"
    "3AsJiLFflcDDP9FHdnZYgtDDLgujc8s2xHLHPVGeRQ8Rdiysi+A70MM9YB1mke/Fh9KtbD0KWQnzoRVvAki1+aWreC7mf920biVY"
    "0hbkOad/x3oxDTOkvd5CCZTL7N6+C3yXVXlq8pz3a9kgbbzf1CxtfrKNcXoluJlVqSfCfGBJ9V/nu0HhUCtisPi0fij4fdBGxDUr"
    "XB1WNBvKkAsdgs6MGjjavUZrGDDO7qDwmrXFXqKrekzmHVoB7/KQz2Vq3FHKXzjX19KPTmxZ59bRwmYRwW1wHojSNU+puHypzeRz"
    "frFjv7LcIZ6OPF4CjlNEq1Uqss4zYtVG3dhDwuslsb2nRKW3xCYeExrtzP2Kbyz6oxWuBeZKSA+DDVwMOC2gSKoUx5VYenoNo9ju"
    "3ze2AIk+MzpBtCTR2RwkfhJN0qFN6UVrxYZ3L/06Ph59ybQnN/n6SyA5m+XBSiMeVUkJnuYIJR9SImn8Q2b/CPGCssCrAyrr220O"
    "32gBh9gnDuHI25RQzuQOo/S2eg+rzZbQiWg5xZoOUjBx/oCo9wXNaoEq/khdbuJs1NSf65iHUGNUtm952SWC4bvBvQHyNPHJCq9N"
    "RsTaaxp8x8vhxL0+fDkerWVtO+sh2weua838lonI7zlB+nrtC6wwJNgQ069Sjn98+8ubs+jbeIXRuaQNr0JWl5TMA6ObHPpTTFL4"
    "OjQfttgWQrIHP/JVpkZwGDRr8tfGN6cekUXIT67yKkA2BaSdcN+zANDzZNlPs/WIqLA5i7mOdzCRjs/D3f54tksSIm7oThNlMg/i"
    "8mohQHMMaMgMgCCRoIOh0RG9BC5k+AnCsSd6ZqIXS8RZCzaGi26AVCgArcn8xh/FmBClLBk7MMYOyouAQO1WfFeS9CS7w8SBIU2n"
    "RKsHCbcvEmHKJaVzQOYW4E66q29BeArwA97/kZKflmk2SDGAIudDZWgaZCuk3lUKlaUv9XDXudpAtVazNW3tobpvwD2RiLwKaGpC"
    "VhkvlJT42kKMqpIfjUgYSzlq22TJls3VZFm54SoRWjfcTnI8FnRouzQuubmUTii/0+heMO0SEvMK5lQK2wgwB+8PBQlGA4wQLn1c"
    "2oB58RkbMC/+z9mAci5KG9AwHXs2zvqcahUr3vqsBKZlsJBtkvS4OCEKVUTzAMKgaWTTIkspP814NJtnaS/FCc/LyToY5iRAB6Gd"
    "b+Dcg/8Fu/yMfuzs0I0znWMS/IZEUf7TgcUxIFaP0dG4nywx5usnQsqnT8mH/Rm7HAQRvEM7/JBPQBxNcJKOr9IZOp+ndBNrYZ5p"
    "/Hz7elhRjDcVU2kAVUvv82rR04JxIAxYE2kMm7gbPBcxIsDQx5fXoG2kKMYJV8xndL9Zf0IJZEHwA3EyD6JXychOEw7b6Gou8pLn"
    "oLuyg2SOFdZPkFqDP9LgQXAlFuWb4BVbuLNi0kvGWZ8uWLTAjUL9rpDp8f4PRAmOwiMvSxhX8PzX3unZy1eveqfBdTINbgnxVvV4"
    "jGZ1ZBR1EYYe6Uj2Q7Tu4KGUoQMJdGUCoj2Mooa4FuRxgVXxXJwm08UkzeWcxLw58X4g/DUbF8i1inlI93JXZOpX8Ta3OLsEBgPd"
    "TbIptdqAzuX4z1V/jpgbd+kYjs5BksGSQUdIL1KTjArHLtZVC3YXY4pU2k0GeZ8vYeo/0/IF8MWMPRl/Qnk8bgS4NrXg6WQ8A7GY"
    "Pjv65fnzo+NXr17+xF4z9BimdAmTWTSgYVqhLi0xpR+g+jDpdoIcA/42l/NFgvVGJ8enx2e9F2/f/lyDPZAu8GTNB1lwf5n368Sg"
    "gu9P3zy5D8uH9VI+etwkp2k2RnF9OmW/zPxDPsxBo5olSzUFJ2evBDFGTbS7tQ86B7vwr7bwdHix7OMVT/AObwCBEt69PTkLQCOB"
    "9XxMIdW/nP6jFhyNs3zxoYalgzmt6ekzSm8hyRSqwsAzoEyog8dzWoNO/AaUtoCJL/h6BSYCJmSKvhjZElPtgBQB0g7QQyM4WaaX"
    "1/klUWrWDRwcIE0ONCGHhKAQRBjOADwP1upnolh3SggXAVapsQP9wjyJLynwqExa4Y6xDQ7J90GPBB8E3wYd8fToFT97xD9pytC5"
    "u95qtBodqukfxydP354dv6H8vfiiE9ZiqvHsFT6LQlwNFJdwQcgrz3zSRrNT7/mvdKnAPJ7Nh58k+OTwlpMaGllVn/9qOfpZWUwx"
    "adEQihGwminL6OqAejCjtKxSWn3zRjq7GWegeVHlp89Oeqf/cfr8tPfL6VO+tg134dPd/jLfBXrdHaQ348s0D42aswGePmjglSjD"
    "lfBPVKhswIEnfGiFIh1vGf5J9Hd4JWw9ICVm44UaIXQDL7kjmUgbh+qkn6ItEN01gqeNQKxljDfz7k7KKXAKNmCOG8EgOGR7IM3T"
    "QjWCN8uMrd7qoMI2MVMw/gdtPeakl48sMojzTRxarQbjLNIZv6ukJ9c0CEf/ENitDkZCcwil+6bqLUzQsEtGE7T0k5g5O++2LkBO"
    "HIxH49KFQQkaeeBeGnJ29dkKS/wNXlAv8F95yj6dklbC8eAfcI7MszBuTOa3iHlYs1+D0DdYXhYV73mVw5JY5pU2S0MZD6lDf+NI"
    "D66LE3jIHqssa7yj19TnBcvWne0/oy3zI5qPhZ9E81G4ARr1qkE5WZeICqSldGbxBvESbSWYRgjFWn4iACSIZRBBqZ3EdzcyOyLa"
    "Ip2t9PclaLIENfkUr9PZIRwOCxDqhBzQrRAupsiXYj5k7mvB4D4VZOnCDDVooDx1vEBRgj6hradAbw3YgznX79AoD+Dol2cv3/be"
    "njx7c3xSEzg8ng1JWwd2Da67sSm55ngDlYnEZfgSHVZszsd1CPbnzRqYF/BZLx/fpcGToOk3pxciGw75yGBxnsyt1C6LyKoKK+Ky"
    "AaR1825CX8Qx54zSt25CXzslzdmHxco8KW56bmKkBnHitrpGOBhBnYYSkhE9UlIa0jwM4QMo6hQdpbvBH4JwdfQreYHOAsKYEVQK"
    "IhvKYTS7Qox6OUO5Jd6YHMVRsIYYV5wK5zPNyt0TgrIRaMZ9sdWJYR8Q59295kXXuIP37aL1nH711jnv7jfNVlZuoi/aSFtspk03"
    "1CabamvubRWuIHWgdBIvTDq3ZqxCymIyk+JwvCGyJh7v5PIFO3sQmaCaMtVnVT5cOj8+flqTqU/U8tEUcIVimco+D8Qo8VbDv3nU"
    "qHg2pmhppNLfBWEDfoaO+AmPNoUXNWBFEVQUZb2s6F2nH3LHSgkSKIEFm64reWOYf5hdRvgOkdjm0uoGb4REy33BzppCOfqkRwVw"
    "T0p07ZyyT9MMVFPYj6hlBdfL7K4b3G8+6rYf3a8F9/F6HHlVu91t7eGD5oNGqw2i7aNu88F9PzL8MJtPyTMD6Vz6hcrfK7Y3fnYH"
    "fUPvJPnZb/D7Jfy2z8U7WBH5JgqPlxmswy4PJNzUikaVWMYwJAfZzQb2Bv8AQoTVEhlkciD04k63MFv3hdKwKEsIpW6XNx5E0Zx5"
    "3K60QFsOaHdAKJSONKgHA/FnDP/9oCWyqym2jzrKkBSx8N6L7r3XYWlXQTlM7kD1wunBTUehXNsQCNsuIuQ1q+pB4960EYQxFY43"
    "24ihpcCRkdRMR4J+uDwDihpfrDVaGaYBMmSYNodGwEHK5EAcUYO9gsJJ8I/3RVyZyoC8pCTsCvFC1lTpU9jZtDvd+43zUNXMWCTc"
    "SXT/FCaIKlAEacdek3SU4umIamQSI+ndLBpm3bmp83dSYTTeUeIjpri6ePy9MXelpdJ9UpRa97ZJ9lXdMtcqbB4ratWzJSu4ED6k"
    "TAFU6Go+x0Sj2pQlO0QvKlKbmI2QloWbJ5tPJql5tGFvP34Sqyo1O3x4enzy8uiVmUOV3yK8htDaujsr1twyFi1no2U6KcYjmDx2"
    "Wyb6qe4xMblDx7CglpPelobt6wQZ5/jOL0WkzSX2YZQOl6Tp+DtjQl1EIVmxuoG/JmUXtGqKVxIRdR7UX2ncwlhaGg8pvNK2tXJY"
    "tLfv5SLQ6p7TPF5GYY012US8ydCkmXKLauNNyNpL0HYmRI80khcMw3CH8ZeFY9rEUBK6iBpT3DxdWow8cngpo4d/+JzXlpdW9KOf"
    "ZHS1VZqBcraOFZNgX5Jc1oIe+cqItHeHtHst0l6bkgQrUZ8jiriTkkSELZU6ueMnpEhw5vl1KHKy6nNQvIJnnLwhu8QjLgKez/Qi"
    "ujFI6FPxi78UG2CaTgZLyhUSOlc3fDmFdo6u5zCTZEhNc+OC8HD4YW2Dpr0Ljee56JPI/zGZjwS9qQPNKqCS0DKAhDZ2IqtGiDjj"
    "0E5FqINfmqREiH+kSMO2eeW3JUM4RiTPN4JTcd/jvaFBildwI0H/7rZBdQavQZ0ptC78hzga10lZfIwZ2zIXPNc4H2RSBQkIk4ui"
    "A1G0bK2KzTNjUKiLdXlcii/MnEUD2VvLuiDrGRQ2M5QVSL6CSqR9Iqsm+CwmhxlVnVyosldeOQViycgCc5MshzKIzIMbIosEQsrg"
    "fW1lgHfL6TTk/HtNo1r6SUvijzNwsXhJhgJxfz6fRFgRRx1JWQZnj2urBfz2iSG5yEnjShQc60S0R49DRxDAC1C1OFx1rIQwQXr0"
    "CltbzZs3uPKl61bmEkqn072QgrThV2JsemoF1399O4KxpBOZUF5NiDsZIl6MxvpErI8qo+XDulc+3GYWBOMzu7ftAD1VmOMz17Wx"
    "mC8inlWTEOHFckFa2MfwBrNnIDICTUSX60CbL1JvV685EQPSurJ+Y/SOKMHr9SkuU56zLyjVq+hKWRhcp1ntaGuVtXh/OywvKCyY"
    "Lfl7lvMJXmuacZZaEzGr1E9/t3hH+cP3FZ++tzhn2YnGL0xtd60hzj3ldgJ1XvFtv6jRd8Q9x2sIvDk/mqG/AGjSyoEg7gYf7yez"
    "+11iQrXgPoZnwS9Qo+EH2lb4x6dG8I80IwVR+kfAEZksc3W0JYTwL4A4ZPIWGQWGhI6V0d+fyiKYPBdNn7ENT8ZVp6OpIpUpBx9b"
    "SqfNsQ2FkVQCuv72ZgVMlrnBJsbkHVRIvW1sah04Bx6py8fVNCExkDV9+h1eoXMbKDNptkoYDoKh8kUeFLEEL+rvZmq5mLassI6j"
    "/7+5a91uG0fS//MUXGYnElvUXb5EjtzH6dhJOrbbazudc0bR6NAWaaklSx5KsnwZP8s+xv6ZXzsvtnUBQIAXSXE6Z3bOmY5MgkAB"
    "KBSqCh+qwix7XBFZgJ5Z//s/rJOjnkja5JdBOCRotbBmLooEKfEw3ublEHqq7w+hKQZ0F6kR4kUwFt9il6yF/9Ap6ADf4T9rul9x"
    "AhHmtWCQlJ5MLyMHmOYlim4h6AFm+ToCS1C+kaCtSXnqa7aW8j3917jSEOle+MoM1I7vk/I26bbU1eSoxfAb89Cmn/Vh3Fxzl1yV"
    "avfZWdSlDQBzsSQZoj5DLxK58CJEm0iXs8tJAzVDCAXdUtgasztoayWriv4+qKEfOfqEmaTBbEQ2QA1nA0/qFNBY2u9LE+8Fi9Ss"
    "exS+YNrPTL7HxwKZyd6Chcz0Nr2f9laUhCKy9ND3b7poL7v80x/fil8EyDGcY+4qXI2bDueRuee2Xm9SmiyVeM4jr4Mf4TwMptQu"
    "JkQ06GHppmDl5kUdEiUwHTPmAW/xkAlCc2AcaogetGPUY8U4dhqY8suKlHY03OiTt7lflbpt4tQxMhiMBq4U1wSOwCAjcsJv2ZiY"
    "KHlqZRwTIVnidPBFDM187Q393iCkQBL+3QD4azJMS3sNYwJTfCtCyimgClFFOK4InMJYEXwm3JZEMD0wQB+yC07Kja9srNSQU+Nl"
    "JsITh1F8/f4Wj8C+6kq4GFEFW8NkJjomDWgdp5fmspubFNVko7pZ5bLmPbnPZ78TTupqxIfs1ie+WdREEe2H8OADhnnDICwhgWIH"
    "fjpp1NiGLxqtVqgxlzAyjmwMcYlL6qjht9XeBn5rb1a8VIIZ4xivRmeMFE6So9eslijfWwbjCNS68hWPGeYjh552LfkSA3I2Nja3"
    "tm0nERk3gxno6PD0t8PD/SUsER1gPtrkY0cdVG4AdgSaavLwXnkDVDMamFMQj3tjUb9jao+485y4kiowH7H8I+QemFxNUy7R4lqX"
    "26a4hEqqzXiyyLqGSlstVqckF1hg+FX2BU8zsChqN0a4MFB1/QguoqFCGAWisCGInhZmNO+QES5EU3U9vkWenLEY7qhaq3IGLNtJ"
    "ZT+qKJPFMlhDfGRzzJButXR9U+ecmhfpbKIkBgbnsn5CkKtBzpyskrXayOM+VRFJvaLfTkrWhMivBiPDwDNVPmHdKKXNtfgAfzK0"
    "U24DGW44vUIRoKgtbKAoKaURWyiKM7y5+R00aG2oRKq6CypBmNrKMXLRuGPQBGqNvM9B42XMTOhfT279FMmgUBEagdxIu9kx49Sn"
    "e/204WBypfKhrZmqI0LtuNZGTHFsMtafI+vhcPwpoxmlEcUX5MCh4dSD2yhvIHc3ZW719CGalE6jJ9m61v2aY1Wr2O8md9GVBjBK"
    "kAv/ajAGoarOafAoSwj/NJp+PL+9zuQ39YF2NtYyY8hpDNln6qTrhUjLCAzWb6PhyvXDbzJcO0ZuyHVdqcKBaYsjLxhUVZ9r9bVJ"
    "qTsi7pPBjMSHD+IFTwfMjh/2vdEFXqzJjMJdjydH0UREpZJpWi6bscRiz+BUNWsgi0oV0OU0o0mPfP68dlEbSmn7pdVwOJVIU1u8"
    "rnbeuMP37aiM9NRWOdPXGd7hDsKBnmIqi5c50MCzFnw8DVsGMzLvpcn2P2f5bziCQU08sxAG6FdxRcQbPLG59sNh2kaz9UxhZKgz"
    "2Pw66oYGc45rGvjqWxUN/oZqLYXe4pt0jOpqHSOl+rzMpJMIZ/PnbSuGBhHfWVimZoQmfGltOiaCXQAFUGkkXklhgI2KkaRPKc8x"
    "Szn6oPGnbF96U+auvuUIDkZT7sIHpQPjVagMftQP9Fc25Xanq8MrOPwHbG3GlMWmY9thP9TC5xBFF1ZZeGJ7E7AbRpjgiK/E0a28"
    "srpuEMp4DGgbRrIvghJWLM7lKOSnk6auLbEd9RBDplHeKDVWmOWmwx915zRQDo9FGooLFPNKBsqF5kI/l0kVmt80ifogUbq6iogi"
    "qwFYaCXFj5Nc9N4b8/lt3osU+ztuWq81VzghTtoQG2O67oBCM2w2Ty7+wIAtK4Y6bZQFKmD1QCcbNXqf7SE0M2qsw27PGou1e7we"
    "X2nr/rVjXi1NvUn6La7SbpqvtLvcWbrMcWPHrrraazpxzH6obJnsrvk3zdiKPSh5fNxKx96qiLaZ01qtOPIYt0l5n5NHsjvCdIhf"
    "Cj4HU0HbnbTEq+naI6vbfOu3AKpeTJnEfKboQ7ItW4gM8kYhFk0LkmvMQfJdmtKa3ATHUtmgNt0YhDW672yneVjoXDEy/lzdECzQ"
    "uYsj08U39ZTw6luM1k4Tlqg+69gJhKxx7qTqix0vYjkOrRE/XozD0qNzqsnQygtbI/WMCvpnGfEStJMo10qeX+HplDh2Sg8JkS0a"
    "1NFP1olHdAyknyvLY6LkUaV5vsK4FvOMRQe4JPFbq89nZNtp+x/xYFawkFhZ3h7TCkcxRKI5E3FE5JvLm/nZDeJYQYyO7otSoBXh"
    "OUZqxusqtUpt02lizIMBpqf85eRzGbrAF0q1iBeuPGdgFy0+uggpXJuMkqGHxwj9S+AYYow9jPhe5EupVn4b1kIZVi6JjYODc4pf"
    "cchh/oKAr4y5saRGnCVi72LmTWch8OAOIUziZGDYStRyoNLi28EYh8CaUqtd/AjUTVl/yXo7mPYpnDUu6prbsI7OylNYorKEtVGt"
    "UT70cQ+RK1BTY3N7y92wPjxgl6D6knXsz3mQQKRqaeHGCH+qJSqsbWwSRf6dNxRX20cY2yJer5WXwwx/FGkNPcCqOhrMEJsn352C"
    "7L3sTwm0LEOOoHMF/oG5K9JChbGaXBP+gd7QuJRF7lEvvIAxw2gaktYmWLUXMIOwUxbfYs7Ky75FkqtaKtVrQpydnh9i6ASE6NLA"
    "hqI7eQzBbx1BJ36yan+r1WCsqd4PD5TJrrK5Wa+93nSt3wf+KEA2ndKsNjCe/0aFMaxbG0ANxrHBaKdFGcskyT/l6qY1/PDgUrLV"
    "B68/Glw5JTChptZ78QClNLRMex3IbhzlfJW74AjXygECU4qndAEAR+FYBP1oRslJisRfMkUJz62IZiIGkQNVFqq1ulvZ2uApwgyS"
    "bu216BNGyGZrjV/KgCaS4xyXobsHof/3OZh5QIkWmAYsT+wpDZWWpTJfK9eJpuP7v8+B6YvvQ7QQ0UGGxXcwiM/4ip/pS3KjQe+h"
    "TdydOYgJOlP8kONDAl1Hc+wXDsgHfz6DXZ96CPWWZZYF/FWHZ1CXT5ht2g8kE5XgZcOFJV6o1jfcrVrFyheKjU1ul6E4sKsaWXVp"
    "4UMVahFivJELWp5IxxmskukMJnI+e2iqCH5T5E69b2g7n8/HflhkBIgbhQz1OZiEWpPo8wTmGYA1iluWcKmp5vOYb5s2teLh5Gow"
    "NHcwij9jqLpoTJnKZTNSf0HKYna4UMZSoV0U5Aa5ZAURYCUjIFzmv9Ru3kNrIIy7Zyd7p93TvfN9zJeF4Tf5yEa9QiHaIvmCj1CH"
    "osJ/3f94uE86kyEFoWSpsfN1bEcVYC5uqroRq/nsZP/0dN8MztKFtwy+m0+7ME8UVx11cnJLaHg8PaYK/hlc4VVO44HAWKkLqThc"
    "8ZAr0NzzY65ghd44dk39LGGlyGmKJD5oUSBUBJoIVd1xxm3Ocfot2aTBsSRatn7VOhivh9LEcWmrQcWoyvKBMindZGi3tLNZ+B4v"
    "gQRj4wZ2dzx1tUvcBlgv1jbqq/AjFa5IcHONtDRzDVte64L0PPOC9C068JhNEpMqLcXY5em5cXnaGBEPJxWtgPxt5K4kbG6Yv1VR"
    "b2RUFL5BQLgHWuX4YxIgUJ9im8E/eGmX/p3ono0VM0j5db1xAj44Xg9mSB3SVgGORJ7P+WU+esrE06VwBmptfCKWnYeU/WBKSEvg"
    "/quroJSl1JSsX3EH+zwejrywD0pF+Q8SqNHaod1Gl6Kwg8n9L4owR51nGWImOTTWS/+BEA3oJu4/cKYZTEbRpXAK3LFOHI6L30xC"
    "lXEQz7K0J5gz9uPRUfQmlY9xJBI3YoV0kcu/NwgR9aT+9i6m+C9hJbSxduIQpIwmImlovRFA2kgYSuGrYnysTTU+M44ERTQplAEI"
    "XuJIz2KCOcQzzh+GeMYv2XpNbjSEUq/GitnaxsM49upqOq9RU8IVGPolMBB7mBsvtPM/Xzt/sywjWXe+XSm+7hS+lujfx/qTs/Of"
    "NqNZtFgBUHaaURu/XbcmEbqH6Uvvb0SeHRXAj4gKeoR/AZc58U8FJbZZqLD2iGGCQT4/CaHCnrgLxcTSccpPVtXf1ORPwF+0458E"
    "qigtr4ACBSL5xsLC0Aw+fNLFZYhhnPjvqLI+aoqEYHAcPn+q8HIVy2w9jsV7SbCO8gHeURLd1OmiP3etmCqzuuqxP6codVKQtay/"
    "9FApsv5iGXpVgedIBpBI8r2b1K+SNQnlDZPMxsR/JPCMHUiQDFSukPbZYjPec20vwIOoGSrLBiYbfdYgSUE1aklfU1Qy2iF+p0u4"
    "oSHQYbmi1nyC/kjCH+qqeKSJqx0ENoUU1Tsz/EAk9rijzrrgcKIf9P0puk3y2MFnA8DNlIDRJSQcPw67BE3wIQpJUDtGoooRd03c"
    "e00XvQ+q3fPPx/unxOkimn4nHsZMfJukjede7gSUiTjaMgpWQovPqCCLedJh9sKfFJtivJKqZpevTO8yNj02x4RPj8KhuUkqJUDd"
    "cdaNASEDzwLnJhgaLQHFH0m2lmOmHnDYgThyXzrRBG6fIj/HVSHoLTmDhBOIHaaU5BStT0LsQxE050Vqbt2tw0ENIxs020ThKNNq"
    "EBL2YRlFt2sIMTcuHnGIq+wM0aH/aTcxqF3h9cwcluSlC/4sunex9I4BlH3WJYOlFwegUhwueXMgLRhYLy0SGAx793LGSRUCzCYg"
    "dw3OIyUXPhfDpd+Fvnjz0Wza7ap7iDi7l6BpeBcjXxQt6QUVvEG942HCjdTWGtYiFCq60qszri50X1cq3Qr/X95eEMbFsgsChhyV"
    "IKYYga0YgRokZkqbn0hkr8fJRxZpyfBUEvRFUTPoo5hduzwktwwZptGQxyx4DO6sIOq8vs2hR2Mpm4CK9mwO2zQoVnG7waF4GuYu"
    "LtwsIstJXCgvLdzMygNjKt6a8gF2FOgMcU2ckoumq9Lq5MiulRoKH4Ox580NLnFkoaeEjLR8+T1XmeEwSrQgj8xogmGG8wpe7Try"
    "9hw8q1e25TPhG8pHSVy1gvXqRiP+cb2xLU/S6htbNMpOdAqLLWvnlQm3omF0SumqeSDGXUoyldcS3QAvHU9mgfDHWu/n6AwSXlBC"
    "RKlshjYJ9/13745tLaMpbe7IuyIbTh7mmb3FFLICWqS7KegGJadAO6NCLMVOHP7IWbVM6Nf3rxPJG8t4gLkkyT1Asui6VumKBf3S"
    "Iu914PnkGOat0RhND/ZzDKzBSRuRdRTeHbhI/KSNhRnLeFujnzJZKvBTRb0WhxrqdVyrjI1eO+8J8Q71XIifnW8Y0vxSmUFoGegk"
    "ZpWlDs/02xJSH1gFduhlQh3WdLGlgh+UJ63JLq0Y/mENljEH0lhu642jPGM3NNYEyO5HjYoCU9qPQ+9mPpsl8THLJve5veej/HiX"
    "DUMx405Cao8NhtKOVUh719V589pOIoPjdN28jYkbk1KRSde9EzpN7D7USdxtDmI9jMuTZCiE7DZwo5WQo5jd0LRi8KMqmXW8fyXT"
    "FX4Xb2vwUO6QfeCBrgl7PyaYnYlVZRFnBWR9o5pgvayULA5wVazVSqlZzOLWvmsBY5zkHcdE4epI9WrnW7eDP6X/EdIpaRAWYinY"
    "fuCKe/Ft5vGas2YvYUhtUlJnMGbjv7EkItsGfaaI+kyR4i0TFEAktrKX51BbsSLUAnWdLAySZkAPpmkWNAsZYRcOrtGRBSbxL5Me"
    "HfWyaXuu++Ow0dA33LTZSzoqs4558Kz5Tx04o12m+MWfoTdlpMeJWWwmlDbh+9FB5cs599uPDlflSYqwSmukQFJ5jaT7gFBmxuES"
    "2kPsTRGad1mgD8oCe7CTwBlQ5hjUn+MQix1LwCMaEh4hlakd04clnJLRd9rpr2JYB2O2oktSN4i73WsPlPQuQyq7XXZWdLug8d1P"
    "baeEeZvb1SYdlLbRM1GUY2B3dNeK6RERo+YNQEqf3YMFcb1/N5jlKzrsSw5hDPQVBAgBSWC+FvCweO2FQ8RHVOsa9gvMpEEweBig"
    "L9fa+2Xv9Kz8+7vDWhGrmYMlhXVdeuG0u/BnOBRnH98f7Z+XYWHtHYH+7I965KlyYJLpHM4LBqBbUFIg9P4dDcaD4icEmcDo34Te"
    "ZR/pKcv0e7qZlgIbVPgyNI2KJ5Tq5k2R/gJ22X93dGTl33r3fjguH4Qe5hFysBYkWy/9/j2VfnewozA21tkM970rH2ysMcbEhQW5"
    "C/s85VXaheejC6eE3xyV4T8nBG/EuyUC/vjgo0toTtc1sJvUQ0SIfBrhr7uZVW1WKViRMXh5xuJP+uLaNYrsKaHt8VyJUQcz8xOK"
    "dI/4Nhxli3VQZExq0UDMHHD00LOPvx3zAQdNetWmF2fnnw/2CbyBXRNxuri78EcNAyBOEMJRf6LiJ5+PP53vcy4dv9dDczVvk32K"
    "ealh3EGnxEeUh0q+ff+e3747sDH9L9Zz+NunPUrJY35M/0JxLoSuSTpRQbprL7r0bP/w3efj90Qx3pSvRKHLg0UXgzQi2BeXZTP9"
    "4ECrpG2Paf+sxzbDRJFEAvpkIBdeXqbbk+ZS93Ku4b0WcbUIt4xQAiMt0COPuYhoJcZY/EWch3+1cSejoYF/Md1YYpS8hZYmzmAq"
    "ZExEHmk5P2SoLpXwj3kVEeC42X8kwdYkZu97WItI3IPk+/LG5xiDqVJAiqyI0sLLez8lF2/ASXqi40wKpcMPS7jljPypOPXWyE/G"
    "170WxyhT2ljVlUXliJW+WwxGh5OJQOgZCJkrXzpuHS0Ty1ooCz1XABD89zl6MfIykIJreYtYeLQ9PEHwrUiuxqVDyaQsQoMeDGgT"
    "wrWO4Nd33szDpGkisxqLqeMihbGlml1O8qdPeA9HndObXQlwvk/B7bmNEaYPJD7AjbQMAn7vtHiCLtoxSzqgFcYRAXjA6Z4f4jaL"
    "xTW5PAMB8gBMRVFND/FbdGCFAWqmfjo3wGglo7Hhw5RYbPBYU0oXklE8Ed3Ui33kLXRpEL1NPR/WbdShfsjnLdDPf3DY3ft0/vH3"
    "BCxc4Co0aBF8LsFFEzo0Yu7F2xmSO1FErKIinODVb28RYwlzEJKtw2echN1Z1QBZ5ndkU97RFWxo0ARJ3Yl+dNYLTKyLZfu/aDGs"
    "EYrLJMzgDcz9QPkvZ/k7HkRUWZ2IZF/PNTuNK6bkD4IBxMk7/O2XT7EUUaBS4SeUsJ5LleiZbovpsYjoZcwz5FozrOO2bQeoSsO/"
    "s6lt2tAMsLP/Ia+uAEvdaV0YOvHDhUDE85uNGQ3C2ybykngDu754A3PvXdMrbAVrwxETAQexT8Goi2DZ2YUX5olYivPirJH6ikkP"
    "x8yDWBH+lQ8S5GJTVFA0i7/btc6aTVBC3Gn6yoymtS2mnw6dtMHDebtBMRNbH0hLu+NksDPtC/pzvXKEPYZOJ62X3vgeyoIEFCc4"
    "HE1a9FejCihad4SVg+nRZnQs4f5ohptyetGZN6O9X+pPo9sRFYWGq6gBzBCGi3MrgxXSq0rn6VsP0fXdjG755tW4RpuYKY+KJOZR"
    "3j+iwoLxg3n/YSWl/QjEAuM9AZ1jl1KiPpWsz+PbyWgEww9dxyih+2rDW2Aq7jFaJItJCHpJCYM6xvYPzPzd0vSmpOCgTAlt81iG"
    "UiNF/YnxhnoOaixKBCAZTwulTgDM1ExjCb0GwV1rzjwNC8yrSx4LXwBcYGIxxpUmAdRfzJ5xIuALlSlPqfhiJWrEUUPI2CnvZuab"
    "mUS4rtmRyVDycD7qk7qpB7XdjDBHlhOTqlHZLlE/GSYTWlFeUyo1lR1ko6SZnsBtzHeboTSucDUebWirgxGt5QMaUOCiNjXQwaza"
    "6cHdojK4UdyOtE1rgJetJO6No5cgbG8ydOiSyX1LuJYHTStfQfImw/agA+tV9oTNIuIusMOKEbVcsNIBugbGxfWp348WltgXobEY"
    "n3M4FaQvwbFcc41IENWtOcmidMnr9fKyFpMXmapInLGMkn0RsZ3lp09aMAoYYjK8GPbI1cReC3sHywip0jRtxo5ZniyhjkgtBqaR"
    "VjGG3DY+TSgiUMMz1B2+G7m2tqMJLwGHAWVzLiMrRxYE67ejWYvfCzbtKc13NIs+cVKN4JSEYbEIjm2S6OgooDGLZL9p0zjOM4bl"
    "jMheY1zSMniuJD2LfG1b+IaM8TLNGsbnRR759UxIG8R8ov+CN0Dh+7+9KrRyby4H4SVouZd3ra/2Vu2rbV3ew6+NbfgVwg98EgxG"
    "I/j50q/520Hlq13efUPOIfxkE/626ItGSklYzuNZEZ3F8BQK7OL+/6aMX+/m6A7PcoKqDUlQLY2g1w2vfrFtEtQQ9NRW0lMvbQBF"
    "7GfTaXLig3e8/zk+eLce6LKLk1Yu0Qtgg8fYI8sq/yT9WD+V+dNWvleSs/7qFfLVJLCiR61WK8cRH3LOz9Hj5uOTe/DloPUIVmoz"
    "99IPGvC/nMseMHgQvN6qVzdzLnrH8L13Ua9s5552EgQJ+nFjaAXz8SUyFWiX9y5uauG87zuPVKSVF6TBc6QJN9bxVe7Vq9+IOIwT"
    "MZtgkVLfm/62GJ9grrZwdl9Cp0UeSMUKHedn+EV7WBMGTJAi5cjP5pTnCneFnJz1XOGe/gjFxIr5HINkgb/wfujQp2IBFeMHxcWg"
    "N+vD40ppO3o4ufEuB7N7erxJLLNWq7WS1q5op7ybE31orkl7Ta8Dh1dUs5MyNchWYmryWzV3Y9sNFiVSTHOCj3NOIfenrEDRckE2"
    "V224NWpOaMA5scLMBr9/hekdfrr0Zpf9fLDYdx5Tx+LfKaLkAP0/kErGmKVJThgrU3qRdiAkvy3jjKKDnyLZfTg/OmzBh/CNqtL8"
    "MkXsrfhelUwRgihOFsNWb3I5v/bH5FHaH/n48+39x14+xz5pOg/IOfEOD4L8YpjCHySjHtaXpa9eRY9LrE+lPCrB/69mfUPwjuej"
    "UXKtAl3/ETw4j4shmBz3I7/UG4Cx4N23ciiicjvwPBosEH1PiRpQe072i3v25eRbBb375Vx+EviX3qWnf9K78LYa6pOg529ue2l7"
    "g5irh1a7swPqeJ7+GrQqO4vBm+DBHCN4VijwXvHQUi/bi0FHinkYogc1KQ/GXMiHpWdtLl9OXPrS0SqaGdXA3+riS/nr12mhfOXm"
    "cmAQLx5KN5h99cFJmRHR/X4LSk1HA/i24tac0rV3k1c7JUy52L5yb3qD29030xsP7TZgAVjCl5PRJGzmCl9O2kRhB6X97quXrze3"
    "Xu+8KWPZXSvjk3P9k1zBn17moRsof/m7N2VsDzjJYes0l1wsqgvXrRsvnPofx7M8TA2aFG614vzjH5W0L3CJ9V+9WlzvVmCA+qiJ"
    "QUsxApVs2y1YucLiupATwTN9SVdWzbRGorWw6O8k18wFQgWga7Qmnr+knpZKS7HfLIaw36CYYrlUW1cwkSSqYW9qWfTVYgRGLcJ3"
    "T0+RjMYSQj7zYA96LTsIqClbjLx97YVXg3FxNrlpNm7udq7hd98fXPVnzepG5ebOlhyhVSkEt9lGwWhDdUm1I7rRxF7sqA2pWa1B"
    "o5hBWLVaauzEaLoBmxpWnPo7l/RE5C4mYc8PqUj15s6aTkaDnvWyXm9UNzZ2BHPxfrgzufXDYDRZFBehd9P0xveLPjDYzgJqKF6E"
    "vjds0n+L+EB1Xwzp3jHsXe/5iHgyVPGuois0ZNv9gR5Z2OiiJ7SxwcNPe6fn+zJrSF4UFgj2pEllBEBKK6q24HhJ3kiX12vCqZZ9"
    "uX4zkh10AL7BDcITF33txOxiHjvRWyldk11wraQR5STKK8Kj4kr3cMx25Qxp/fqhrZul5biJknKZaTT+euYy90TD42rEvjDO6wWb"
    "tpFHjbuT5n2HrIN7mZpKHODvjYcI89FQKhqiwl7jjhRSmXVHKr1Jyqqa3p66QkW1rnmFKgj0U/5Tjq2ENgmQiOAdEb0rSsT11zms"
    "fjyCprN8Ml981zoJB5NwMPPwgPevpIogOH4wKp55AbwWnSjSgCln/L4WuA+9uezub4IE4UMLdgezN5DeqYRKmE2JzjzQcVuwRAYl"
    "Gd9OeaHwHKel+3U4l4N6z3eulpWwJWrbLJXRHDve6q7qAR+7PMUfqF7Zo8GIwmLKFGR3ywojxEYrCzP21EkjrGe44tr7EXpG1ICx"
    "vPswMWPr+F//DMcXfnjVtOi83qpWyrVt9NkSKhSvk+h97bUZWkKANKqNxqvXligTfqGeigdV+XfkjW1Z7cd4v/D3+qThsVAvs7+M"
    "EhIIJfj1ecxQhgXjJywT9kVpZEE/964Ix/beXwwYKbKs+6Ly9BFYRhsDnbJpO/WvUEAQbcEcL4B88fFQ3jqbIQTPOp+HF3MYx4cU"
    "+gwqYhRqtC+l791BKq8oetSELGUUgxKdVdYm4yiVjKN//XN8iccPgorK9mG5tnmqkeJa/P0Jfkh4NaOCQ39w8zC4Kn/Aq1RN6+Ph"
    "meXN//XfIM3e+jOM+rV82tdj+Vqc5duVTttOC6pv9gqp761YxbJLnupqnNsvokHQ1/2leswsKCvqRcUPzIr8Z0qAGOeJxxvyb3nK"
    "0rLq9Kj9QGNDh1APFDgtGjgJfuV+ddbmmOvY6MjO3qV0KT5J1Ie7NI4VtfQydoCls5R4jqHvpYiMVyhOTyQOjAahgwet2tFGSjkB"
    "4OEbMHz7pfuJ9jBNnZSIpEhbF8G09EQ/MewQ33PJyPTDWOPfvdHcp4slFI2UlXxEu+OJYwIu+SIdRIl5yTMvFZsdFh3DWyktdWaf"
    "RMOnNMFUGYO0N58uHSFhzzx/iARWKbkqPXkLNL2TQJjZQ3nBI6nPIruSKiwsj1zc5syZ5odA+JLd8esZWy+/nqm4MsI5zcpPLdG2"
    "ecgl7RdRj2ncGC+Ehvt2ckcvWHcX30TlI4MwAf8XmjGi//8ybRKIsExg7uKuhih0CbmN8OsDghRqsG68s5HAa7sxuDapsa6Kv8Ba"
    "LSibwu+i6bccWUHDT7uJg+IXL7L0exkZYqq0ZNTx85qKT/1j8pOQcKzP1aDxybC5JmH2H5z1PoV7OBHr8f7HYzuR2vH7Li4EmIxx"
    "+cUFskPWubgghk3cW/hewlbTtZys72yfwiqvIoEKLaXie2dnY/XsbPzIYQiCxmoKGj90COqrCaj/2CGorqag+kwK0qrDqv4PexYh"
    "2Q=="
)}
T_FFW_B64 = (
    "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"
    "LkvaSFDl33HwG1Q9NXLebeW8kWz/D19jX64="
)


class Stop(Exception):
    pass


def schlaf(s):
    (SCHLAF or time.sleep)(s)


def uhr():
    return (UHR or time.monotonic)()


def ausgabe(*t):
    print(" ".join(str(x) for x in t), flush=True)


def stand(raw):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def stempel():
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        return datetime.fromtimestamp(time.time(), ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")
    except Exception:
        return time.strftime("%Y%m%d-%H%M%S")


def lesen(p):
    if not p or not os.path.isfile(p):
        return None
    with open(p, "rb") as h:
        return h.read()


def neu_daten(n):
    raw = zlib.decompress(base64.b64decode("".join(NEU_B64[n])))
    if stand(raw) != ENDE[n]:
        raise Stop("STOP eingebettete Datei %s beschaedigt" % n)
    return raw


def fest_pfad(root, n):
    return os.path.join(os.path.dirname(os.path.abspath(root)), n) if n == "fullcheck.sh" else os.path.join(root, n)


def start_kopien(datei, n):
    """START-Stand: Datei selbst, dann <datei>.bak-* (neueste zuerst)."""
    kand = [datei]
    try:
        d, b = os.path.dirname(datei) or ".", os.path.basename(datei) + ".bak-"
        kand += [os.path.join(d, f) for f in sorted((x for x in os.listdir(d) if x.startswith(b)), reverse=True)]
    except Exception:
        pass
    out = []
    for c in kand:
        try:
            raw = lesen(c)
            if raw is not None and stand(raw) == START[n]:
                out.append(c)
        except Exception:
            pass
    return out


def sichern(p):
    ziel = "%s.bak-%s-%s" % (p, KENNUNG, stempel())
    k = 1
    while os.path.exists(ziel):
        ziel = "%s.bak-%s-%s-%d" % (p, KENNUNG, stempel(), k)
        k += 1
    shutil.copy2(p, ziel)
    try:
        st = os.stat(p)
        os.chown(ziel, st.st_uid, st.st_gid)
    except OSError:
        pass
    d, name = os.path.dirname(p) or ".", os.path.basename(p) + ".bak-" + KENNUNG + "-"
    for x in sorted(f for f in os.listdir(d) if f.startswith(name))[:-3]:
        try:
            os.remove(os.path.join(d, x))
        except OSError:
            pass
    return ziel


def schreibe(p, daten):
    st = os.stat(p) if os.path.exists(p) else None
    raw = daten if isinstance(daten, bytes) else daten.encode("utf-8")
    tmp = p + ".%s-tmp" % KENNUNG
    try:
        with open(tmp, "wb") as h:
            h.write(raw)
            h.flush()
            os.fsync(h.fileno())
        os.chmod(tmp, stat.S_IMODE(st.st_mode) if st is not None else 0o644)
        if st is not None:
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def meta(p):
    st = os.stat(p)
    return (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))


def lauf(cmd, timeout=15):
    name = os.path.basename(cmd[0]) if cmd else ""
    ok = name == "journalctl" or (name == "systemctl" and len(cmd) >= 3 and cmd[1] in ("show", "restart") and cmd[2] == D_DASH)
    if name == "sudo" and len(cmd) >= 4 and cmd[1] == "systemctl" and cmd[2] == "restart" and cmd[3] == D_DASH:
        ok = True
    if not ok:
        raise RuntimeError("Befehl nicht erlaubt: %s" % " ".join(cmd[:4]))
    if RUN is not None:
        return RUN(cmd, timeout)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def unit_snap():
    d = {}
    rc, out = lauf(["systemctl", "show", D_DASH] + [a for p in ("MainPID", "ActiveEnterTimestamp", "ActiveState", "SubState", "NRestarts") for a in ("-p", p)], timeout=10)
    for ln in (out or "").splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            d[k] = v.strip()
    return d


def restart_ok(rc, before, after):
    if rc != 0 or after.get("ActiveState") in ("failed", "inactive", "deactivating"):
        return False
    if before.get("MainPID") not in (None, "", "0") and after.get("MainPID") == before.get("MainPID") \
            and before.get("ActiveEnterTimestamp") == after.get("ActiveEnterTimestamp"):
        return False
    return after.get("ActiveState") in ("active", "activating", "reloading")


def restart_dash():
    before = unit_snap()
    for cmd in (["systemctl", "restart", D_DASH], ["sudo", "systemctl", "restart", D_DASH]):
        rc, _o = lauf(cmd, timeout=180)
        if restart_ok(rc, before, unit_snap()):
            ausgabe("restart %s rc %s%s" % (D_DASH, rc, " (sudo)" if cmd[0] == "sudo" else ""))
            return 0
    ausgabe("STOP Neustart fehlgeschlagen - bitte sudo systemctl restart %s" % D_DASH)
    return 1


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


def json_von(body):
    try:
        j = json.loads(body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "{}"))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def lage_stand():
    code, body = hole("/api/lage_grund", 30)
    j = json_von(body)
    jt = j.get("jetzt") if isinstance(j.get("jetzt"), dict) else {}
    return code, json.dumps({"lage": j.get("lage"), "jetzt": jt.get("text")}, sort_keys=True, default=str)


def journal_dash(seit):
    rc, out = lauf(["journalctl", "-u", D_DASH, "--since", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seit)), "--no-pager", "-o", "cat", "-n", "30000"], timeout=40)
    return None if rc != 0 else out.splitlines()


def warten_loading(dauer):
    t0 = time.time()
    loading = None
    while True:
        code, body = hole(STATUS_API, 8)
        if code == "200":
            loading = json_von(body).get("loading")
            if loading is False:
                break
        if time.time() - t0 >= dauer:
            break
        schlaf(5)
    return time.time() - t0, loading is False


def berechne(root):
    """-> Plan {name: (pfad, alt_raw, neu_raw, schon)}. Hash-Guard fuer die festen Dateien (nur lesen) und fuer acars_wetter.py."""
    plan = {}
    for n, soll in FEST.items():
        raw = lesen(os.path.join(root, n))
        if raw is None or stand(raw) != soll:
            raise Stop("STOP Hash-Guard: %s fehlt oder ist nicht der erwartete Stand (%s...). Nichts geschrieben." % (n, soll[0][:16]))
    for n in DATEIEN:
        p = os.path.join(root, n)
        raw = lesen(p)
        if raw is None:
            raise Stop("STOP Hash-Guard: %s fehlt. Nichts geschrieben." % p)
        got = stand(raw)
        neu = neu_daten(n)
        if got == ENDE[n]:
            plan[n] = (p, raw, neu, True)
            continue
        if got != START[n]:
            raise Stop("STOP Hash-Guard: %s Stand %s/%d, erwartet %s/%d (oder bereits %s/%d). Nichts geschrieben." % (
                n, got[0][:16], got[1], START[n][0][:16], START[n][1], ENDE[n][0][:16], ENDE[n][1]))
        compile(neu.decode("utf-8"), n, "exec")
        plan[n] = (p, raw, neu, False)
    return plan


def api_pruefen(j):
    """/api/flugfunk: bisherige Felder + flugwarn {eddn, langen, zeilen, n, mehr}? -> Liste Fehler."""
    if not isinstance(j, dict) or "kopf" not in j:
        return ["/api/flugfunk kein JSON oder kopf fehlt"]
    fw = j.get("flugwarn")
    if not isinstance(fw, dict):
        return ["/api/flugfunk flugwarn fehlt: %s" % str(fw)[:120]]
    f = []
    if fw.get("eddn") not in STUFEN or fw.get("langen") not in STUFEN:
        f.append("flugwarn Punkte unerwartet: %s" % str(fw)[:120])
    z = fw.get("zeilen")
    if not isinstance(z, list) or len(z) > 2 or not isinstance(fw.get("n"), int) or not isinstance(fw.get("mehr"), int) or fw["n"] < len(z) \
            or fw["mehr"] != max(0, fw["n"] - 2) or (fw["n"] == 0) != (len(z) == 0):
        f.append("flugwarn Zeilen unerwartet: %s" % str(fw)[:160])
    else:
        for x in z:
            if not (isinstance(x, dict) and x.get("lvl") in ("rot", "orange", "gelb") and isinstance(x.get("t"), str) and x["t"].strip()
                    and not re.search(r"\b(?:CLSD|SIGMET|EMBD|NOTAM|AIRSPACE|RWY)\b", x["t"])):
                f.append("flugwarn Zeile unerwartet: %s" % str(x)[:120])
                break
        if fw["n"] == 0 and (fw.get("eddn") or fw.get("langen")):
            f.append("flugwarn: Punkt farbig ohne Warnung")
    return f


def endpruefung(vorher, root, vorher_kachel=False):
    fehler, info, bodies = [], [], {}
    for p in SEITEN + APIS:
        codes, ok, saw5, body = [], False, False, b""
        for _i in range(3):
            code, body = hole(p, 30)
            codes.append(code)
            saw5 = saw5 or code.startswith("5")
            if code == "200":
                ok = True
                break
            schlaf(1)
        info.append("  Nachher %-26s %s" % (p, " ".join(codes)))
        if ok:
            bodies[p] = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
        if saw5:
            fehler.append("%s nach Neustart 5xx (%s)" % (p, ",".join(codes)))
        elif not ok and (vorher.get(p) == "200" or p in ("/adsb", API_FF) or vorher.get(p) is None):
            fehler.append("%s nach Neustart nicht 200 (%s)" % (p, ",".join(codes)))
    if bodies.get(API_FF) is not None:
        j = json_von(bodies[API_FF].encode("utf-8"))
        fehler.extend(api_pruefen(j))
        fw = j.get("flugwarn") if isinstance(j.get("flugwarn"), dict) else {}
        info.append("  /api/flugfunk: flugwarn EDDN-Punkt %s, Langen-Punkt %s, Warnungen %s" % (fw.get("eddn") or "ruhig", fw.get("langen") or "ruhig", fw.get("n")))
        for z in (fw.get("zeilen") or [])[:2]:
            if isinstance(z, dict):
                info.append("    %s %s" % (z.get("lvl"), str(z.get("t"))[:150]))
        if fw.get("mehr"):
            info.append("    + %s weitere" % fw.get("mehr"))
        if not fw.get("zeilen"):
            info.append("    Ruhe: Mini-Karte wie bisher, keine Zusatzzeile")
    if bodies.get("/adsb") is not None:
        b = bodies["/adsb"]
        da = 'id="flugfunkBox"' in b
        wk = b.count('id="ffWarnKarte"') == 1 and V_NEU in b
        info.append("  /adsb Flugfunk-Kachel: %s, Warn-Einblendung (%s): %s" % ("da" if da else "nicht da", V_NEU, "da" if wk else "nicht da"))
        if (vorher_kachel or not vorher) and not da:
            fehler.append("/adsb Flugfunk-Kachel fehlt")
        if not wk:
            fehler.append("/adsb: Warn-Einblendung ffWarnKarte fehlt")
    return fehler, info


def fest_stand(root):
    out = {}
    for n in list(FEST) + list(FEST_INFO):
        raw = lesen(fest_pfad(root, n))
        out[n] = stand(raw) if raw is not None else None
    return out


def anwenden(root, dry, kein, live, boot_max=None):
    boot_max = BOOT_MAX_S if boot_max is None else boot_max
    t0 = time.time()
    plan = berechne(root)
    fest0 = fest_stand(root)
    for n in list(FEST) + list(FEST_INFO):
        f = fest0.get(n)
        ausgabe("%-24s unveraendert (%s)" % (n, "fehlt" if f is None else ("Soll %s... ok" % FEST[n][0][:8] if FEST.get(n) == f else "sha %s, nur Info" % f[0][:16])))
    for n in DATEIEN:
        p, alt, neu, schon = plan[n]
        ausgabe("%-24s %s/%d -> %s/%d%s" % (n, stand(alt)[0][:16], stand(alt)[1], stand(neu)[0][:16], stand(neu)[1], " (schon)" if schon else ""))
    if all(plan[n][3] for n in DATEIEN):
        ausgabe("bereits angewandt: %s hat schon den neuen Stand (%s) - nichts geschrieben, kein Neustart." % (MOD, V_NEU))
        if live and not dry:
            fehler, info = endpruefung({}, root, False)
            for z in info:
                ausgabe(z)
            if fehler:
                for f in fehler:
                    ausgabe("  Hinweis: " + f)
                ausgabe("  Dateien sind neu, aber die Pruefung ist auffaellig - falls der Dienst noch alten Code laeuft: sudo systemctl restart %s" % D_DASH)
                return 2
        return 0
    if dry:
        ausgabe("dry-run: nichts geschrieben. Wuerde %s schreiben (Backup, atomar) und nur %s neu starten." % (", ".join(n for n in DATEIEN if not plan[n][3]), D_DASH))
        return 0
    rueck = {}
    meta0 = {}
    for n in DATEIEN:
        meta0[n] = meta(plan[n][0])
        if plan[n][3]:
            b = [x for x in start_kopien(plan[n][0], n) if ".bak-" in os.path.basename(x)]
            rueck[n] = lesen(b[0]) if b else None
        else:
            rueck[n] = plan[n][1]

    def zurueck_dateien():
        for n in DATEIEN:
            if rueck.get(n) is not None and stand(rueck[n]) == START[n] and stand(lesen(plan[n][0]) or b"") != START[n]:
                try:
                    schreibe(plan[n][0], rueck[n])
                    ausgabe("Rollback %s sha16 %s" % (n, START[n][0][:16]))
                except Exception as exc:
                    ausgabe("Rollback %s fehlgeschlagen: %s" % (n, type(exc).__name__))

    try:
        for n in DATEIEN:
            p, alt, neu, schon = plan[n]
            if schon:
                continue
            ausgabe("Backup %s" % sichern(p))
            schreibe(p, neu)
            if stand(lesen(p)) != ENDE[n]:
                raise OSError("Stand nach Schreiben falsch: %s" % n)
            if meta(p) != meta0[n]:
                raise OSError("Besitzer/Rechte veraendert: %s" % n)
            ausgabe("geschrieben %s sha256 %s bytes %d, Besitzer/Rechte unveraendert %d:%d %04o" % ((n, ENDE[n][0], ENDE[n][1]) + meta(p)))
    except Exception as exc:
        zurueck_dateien()
        raise Stop("STOP Schreiben fehlgeschlagen (%s: %s) - zurueckgesetzt" % (type(exc).__name__, exc))
    if not live and not kein:
        kein = True
        ausgabe("--basis ist nicht das Live-Verzeichnis: kein Neustart (nur Dateien)")
    if kein:
        ausgabe("--kein-neustart: alter Code laeuft weiter bis: sudo systemctl restart %s" % D_DASH)
        return 0
    vorher, lage0, vorher_kachel = {}, ("000", "{}"), False
    if live:
        ausgabe("Vorher:")
        for p in SEITEN + APIS:
            c, b = hole(p, 15)
            vorher[p] = c
            if p == "/adsb" and c == "200":
                vorher_kachel = b'id="flugfunkBox"' in (b if isinstance(b, (bytes, bytearray)) else str(b).encode("utf-8"))
            ausgabe("  Vorher  %-26s %s" % (p, c))
        s = unit_snap()
        ausgabe("  Vorher  %s %s NRestarts %s" % (D_DASH, s.get("ActiveState"), s.get("NRestarts")))
        lage0 = lage_stand()

    def zurueck(grund):
        zurueck_dateien()
        restart_dash()
        raise Stop("STOP %s - Rollback" % grund)

    seit = time.time() - 2
    if restart_dash() != 0:
        zurueck("Neustart %s fehlgeschlagen" % D_DASH)
    if live:
        ausgabe("Warte auf loading=false (max %d s) ..." % boot_max)
        dt, ok_load = warten_loading(boot_max)
        ausgabe("  Boot-Ende (loading=false) nach %.1f s" % dt if ok_load else "  Hinweis: loading nicht false nach %.1f s - Endpruefung trotzdem" % dt)
        fehler, info = endpruefung(vorher, root, vorher_kachel)
        for z in info:
            ausgabe(z)
        lage1 = lage_stand()
        if lage0[0] == "200" and lage1[0] == "200" and lage0[1] != lage1[1]:
            fehler.append("Lage veraendert")
        ausgabe("  Lage /api/lage_grund %s (vorher %s): %s" % (lage1[0], lage0[0], "veraendert" if "Lage veraendert" in fehler else "unveraendert"))
        zj = journal_dash(seit)
        if zj is None:
            ausgabe("  Journal %s nicht lesbar" % D_DASH)
            fehler.append("Journal nicht lesbar (ffWarn-Start nicht pruefbar)")
        else:
            tb = [z for z in zj if "Traceback" in z]
            ff = [z for z in zj if "ffWarn Fehler" in z or "ffWarn Anzeige Fehler" in z]
            st = [z for z in zj if z.startswith("flugfunk: ffWarn aktiv:")]
            ausgabe("  Journal %s seit Neustart (%d Zeilen): %s" % (D_DASH, len(zj), "Traceback (%d)" % len(tb) if tb else "kein Traceback"))
            for z in (ff or st)[-1:]:
                ausgabe("  " + z[:300])
            if tb:
                fehler.append("Traceback im Journal %s" % D_DASH)
            if ff:
                fehler.append("ffWarn-Fehler im Journal")
            elif not any(z.startswith(START_ZEILE) for z in st):
                fehler.append("ffWarn aktiv (%s, Anzeige ja) fehlt im Journal" % V_NEU)
        s = unit_snap()
        if s.get("ActiveState") and s.get("ActiveState") != "active":
            fehler.append("%s nicht active (%s)" % (D_DASH, s.get("ActiveState")))
        if fehler:
            for f in fehler:
                ausgabe("  STOP " + f)
            zurueck("nach Neustart: " + "; ".join(fehler[:6]))
    if fest_stand(root) != fest0:
        ausgabe("  HINWEIS: eine der festen Dateien hat sich waehrenddessen geaendert (nicht durch dieses Skript)")
    ausgabe("ok, neu gestartet: nur %s. Laufzeit %d s" % (D_DASH, int(time.time() - t0)))
    return 0


# ---------------------------------------------------------------- Selbsttest
class _R:
    n = 0
    fehler = []


def _ck(c, m):
    _R.n += 1
    if not c:
        _R.fehler.append(m)


def _ist_db(name):
    return name.endswith((".db", ".db-wal", ".db-shm"))


def _basis_stand(root):
    """Momentaufnahme der Basis NUR fuer die Pruefung am Ende von --selftest.
    Code: alle *.py/*.sh (Name -> sha256, Groesse, Besitzer, Rechte) muessen byte-gleich bleiben.
    Eigene Spuren des Patches: <datei>.bak-flugfunk-warn-marker-*, *.flugfunk-warn-marker-tmp.
    Datenbanken: nur Name + Besitzer (Inhalt/Zeit aendert der laufende Dienst selbst, das ist kein Fehler).
    Sonstige Runtime-Dateien des Dienstes werden nicht verglichen."""
    out = {"code": {}, "eigen": set(), "db": {}, "liste": set()}
    try:
        namen = os.listdir(root)
    except OSError:
        return out
    for f in namen:
        p = os.path.join(root, f)
        out["liste"].add(f)
        try:
            if (f.endswith(".py") or f.endswith(".sh")) and os.path.isfile(p) and ".bak-" not in f:
                out["code"][f] = stand(lesen(p)) + meta(p)
            if (".bak-" + KENNUNG) in f or f.endswith(".%s-tmp" % KENNUNG):
                out["eigen"].add(f)
            if _ist_db(f):
                out["db"][f] = os.stat(p).st_uid
        except OSError:
            pass
    return out


def _basis_fehler(vor, nach):
    """-> Liste Fehler (leer = Selbsttest hat an der Basis nichts veraendert; laufende Aenderungen des Dienstes zaehlen nicht)."""
    f = []
    for n in sorted(vor["code"]):
        if n not in nach["code"]:
            f.append("Code-Datei %s fehlt nach dem Selbsttest" % n)
        elif nach["code"][n] != vor["code"][n]:
            f.append("Code-Datei %s in der Basis veraendert (SHA256/Besitzer/Rechte)" % n)
    for n in sorted(set(nach["code"]) - set(vor["code"])):
        f.append("neue Code-Datei %s in der Basis" % n)
    neu_eigen = sorted(nach["eigen"] - vor["eigen"])
    if neu_eigen:
        f.append("Selbsttest hat eigene Dateien hinterlassen: %s" % ", ".join(neu_eigen[:5]))
    for n in sorted(nach["db"]):
        if nach["db"][n] == 0 and vor["db"].get(n) != 0:
            f.append("root-eigene Datenbank-Datei %s in der Basis %s" % (n, "entstanden" if n not in vor["db"] else "jetzt root-eigen"))
    return f


def _modultests(tmp, q, root):
    """Neues Modul in eigenem flachem Temp-Verzeichnis (alle *.py der Basis kopiert, KEINE Datenbank): ffw-selftest, Gesamt-Selbsttest flugfunk, FFWTEST (echtes acars_wetter + JS mit node)."""
    md = os.path.join(tmp, "mod")
    os.makedirs(os.path.join(md, "alt"))
    for f in os.listdir(root):
        if f.endswith(".py") and os.path.isfile(os.path.join(root, f)):
            shutil.copy2(os.path.join(root, f), os.path.join(md, f))
    with open(os.path.join(md, MOD), "wb") as h:
        h.write(neu_daten(MOD))
    shutil.copy2(q[MOD][0], os.path.join(md, "alt", MOD))
    with open(os.path.join(md, "t_ffw.py"), "wb") as h:
        h.write(zlib.decompress(base64.b64decode("".join(T_FFW_B64))))
    pfad = os.environ.get("PATH") or ""
    for extra in ("/usr/local/bin", "/usr/bin", "/bin"):
        if extra not in pfad.split(":"):
            pfad = (pfad + ":" + extra) if pfad else extra
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PATH=pfad)
    laeufe = [(["-W", "error", MOD, "ffw-selftest"], "selftest ffWarn ok (%s" % V_NEU, "ffWarn", None),
              (["-W", "error", MOD], "flugfunk ok", "flugfunk Gesamt-Selbsttest (neu)", None),
              (["-W", "error", "t_ffw.py"], "FFWTEST:", "Punkte/Prioritaet/Fail-Safe/JS", "FFWTEST:")]
    for args, merk, label, zaehl in laeufe:
        try:
            r = subprocess.run([sys.executable] + args, cwd=md, capture_output=True, text=True, timeout=900, env=env)
            out, rc = (r.stdout or "") + (r.stderr or ""), r.returncode
        except subprocess.TimeoutExpired:
            out, rc = "Zeitueberschreitung", 1
        m = re.search(r"FFWTEST: (\d+) Pruefungen, (\d+) Fehler", out) if zaehl else None
        _ck(rc == 0 and merk in out and (m is None or m.group(2) == "0"), "%s: rc %s %s" % (label, rc, out[-900:]))
        if m:
            _R.n += int(m.group(1))
        z = [x for x in out.splitlines() if x.startswith(("FFWTEST:", "  FEHLER", "  node")) or merk in x] or out.strip().splitlines()[-1:] or ["-"]
        for x in z[-6:]:
            ausgabe("  %s: %s" % (label, x[:300]))


def _eigene(root):
    return [f for f in os.listdir(root) if f.startswith(MOD + ".bak-" + KENNUNG)] if os.path.isdir(root) else []


def _live_sim(tmp, q, root, mode):
    """Eine komplette Live-Anwendung mit simuliertem Dienst. -> (rc, ausgabe, Aufrufe, Datei-sha)"""
    global HOLE, RUN, SCHLAF, UHR
    ziel = os.path.join(tmp, "live_" + mode)
    shutil.rmtree(ziel, ignore_errors=True)
    os.makedirs(ziel)
    shutil.copy2(q[MOD][0], os.path.join(ziel, MOD))
    for n in FEST:
        shutil.copy2(os.path.join(root, n), os.path.join(ziel, n))
    st = {"pid": 100, "calls": [], "restarts": 0, "t": 0.0}
    modp = os.path.join(ziel, MOD)

    def neu():
        return stand(lesen(modp)) == ENDE[MOD]

    def fake_run(cmd, timeout=15):
        st["calls"].append(list(cmd))
        name = os.path.basename(cmd[0])
        if name == "systemctl" and cmd[1] == "show":
            return 0, "MainPID=%d\nActiveEnterTimestamp=T%d\nActiveState=active\nSubState=running\nNRestarts=0\n" % (st["pid"], st["pid"])
        if name in ("systemctl", "sudo") and "restart" in cmd:
            st["restarts"] += 1
            if mode == "norestart" and st["restarts"] <= 2:
                return 1, ""
            st["pid"] += 1
            return 0, ""
        if name == "journalctl":
            z = ["flugfunk: cpuSpar aktiv: x", "acarsWetter aktiv: acarsWetter ok (acarswetter-5: ...)"]
            if neu():
                if mode != "keinestartzeile":
                    z.append("flugfunk: ffWarn aktiv: %s, Anzeige %s (Mini-Karte EDDN/Langen aus acars_wetter flug, Sprachfunk unveraendert)" % (V_NEU, "NEIN" if mode == "anzeigenein" else "ja"))
                if mode == "traceback":
                    z.append("Traceback (most recent call last):")
                if mode == "journalfehler":
                    z.append("flugfunk: ffWarn Fehler Status ValueError")
            return 0, "\n".join(z)
        raise RuntimeError("unerwartet")

    def fake_hole(p, timeout=8):
        nw = neu() and st["restarts"] > 0
        if p == STATUS_API:
            return "200", b'{"loading": false}'
        if p == "/adsb":
            if mode == "adsb500" and nw:
                return "500", b"x"
            b = b'<div class="card full" id="flugfunkBox"><div id="ffKarte"></div>'
            if nw and mode != "keinemarker":
                b += ('<div id="ffWarnKarte" style="display:none"></div><script>/*%s*/</script>' % V_NEU).encode("utf-8")
            return "200", b + b"</div>"
        if p == API_FF:
            j = {"kopf": "128,825 MHz", "karte": {"punkte": []}, "sprueche": []}
            if nw and mode != "keinflugwarn":
                j["flugwarn"] = {"eddn": "", "langen": "", "zeilen": [], "n": 0, "mehr": 0}
                if mode == "warnung":
                    j["flugwarn"] = {"eddn": "orange", "langen": "", "zeilen": [{"lvl": "orange", "t": "Unwetterwarnung Bayern/Franken: Eingelagerte Gewitter"}], "n": 1, "mehr": 0}
                if mode == "rohtext":
                    j["flugwarn"] = {"eddn": "rot", "langen": "", "zeilen": [{"lvl": "rot", "t": "EDDN RWY 28 CLSD"}], "n": 1, "mehr": 0}
            return "200", json.dumps(j).encode("utf-8")
        if p.startswith("/api/acars"):
            return "200", b'{"wetter": {"kopf": "x"}}'
        if p == "/api/lage_grund":
            lg = "gelb" if (mode == "lage" and nw) else "gruen"
            return "200", json.dumps({"lage": lg, "jetzt": {"text": "x"}}).encode("utf-8")
        return "200", b"ok"

    def fake_uhr():
        st["t"] += 1.0
        return st["t"]
    alt = (HOLE, RUN, SCHLAF, UHR)
    HOLE, RUN, SCHLAF, UHR = fake_hole, fake_run, (lambda s: None), fake_uhr
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            try:
                rc = anwenden(ziel, False, False, True, boot_max=5)
            except Stop as exc:
                print(str(exc))
                rc = 2
    finally:
        HOLE, RUN, SCHLAF, UHR = alt
    return rc, buf.getvalue(), st, stand(lesen(modp))[0], ziel


def selftest(root=BASIS):
    _R.n, _R.fehler = 0, []
    t_start = time.time()
    tmp = tempfile.mkdtemp(prefix="apply-ffw-")
    uid = os.geteuid() if hasattr(os, "geteuid") else -1
    basis0 = _basis_stand(root)
    try:
        q = {n: start_kopien(os.path.join(root, n), n) for n in DATEIEN}
        for n in DATEIEN:
            _ck(bool(q[n]), "keine START-Kopie %s (Datei oder *.bak-*) in %s" % (n, root))
        for n, soll in FEST.items():
            raw = lesen(os.path.join(root, n))
            _ck(raw is not None and stand(raw) == soll, "feste Datei %s fehlt oder ist nicht der erwartete Stand" % n)
        if not all(q.values()) or _R.fehler:
            raise Stop("kein START: " + "; ".join(_R.fehler[:3]))
        ausgabe("selftest uid %s, Basis %s, START %s" % (uid, root, os.path.basename(q[MOD][0])))
        neu = neu_daten(MOD)
        _ck(stand(neu) == ENDE[MOD], "eingebettete Datei Hash")
        _ck(stand(lesen(q[MOD][0])) == START[MOD], "START-Hash")
        compile(neu.decode("utf-8"), MOD, "exec")
        alt_txt = lesen(q[MOD][0]).decode("utf-8")
        neu_txt = neu.decode("utf-8")
        a = "# ===== /cpuSpar =====\n"
        i = neu_txt.find("# ===== ffWarn ")
        j = neu_txt.find("# ===== /ffWarn =====\n")
        _ck(alt_txt.count(a) == 1 and i > 0 and j > i and neu_txt[:i] == alt_txt[:alt_txt.index(a) + len(a)] + "\n"
            and neu_txt[j + len("# ===== /ffWarn =====\n"):] == alt_txt[alt_txt.index(a) + len(a):], "Diff: nur der Block ffWarn wird eingefuegt, alles andere byte-gleich")
        blk = neu_txt[i:j]
        _ck(not re.search(r"\b(?:whisper|transkribieren|parse_atis|deutsch|entrauschen)\b", blk), "ffWarn beruehrt keine Sprachfunk-/Whisper-Logik")
        ausgabe("  Diff: nur Block ffWarn (%d Zeilen) nach /cpuSpar eingefuegt, Rest byte-gleich" % blk.count("\n"))
        _modultests(tmp, q, root)

        def frisch(name="basis", daten=None, owner=None):
            d = os.path.join(tmp, name)
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d)
            for n in DATEIEN:
                with open(os.path.join(d, n), "wb") as h:
                    h.write(lesen(q[n][0]) if daten is None else daten)
                os.chmod(os.path.join(d, n), 0o644)
            for n in FEST:
                shutil.copy2(os.path.join(root, n), os.path.join(d, n))
            if owner is not None and uid == 0:
                for n in os.listdir(d):
                    os.chown(os.path.join(d, n), owner[0], owner[1])
            return d

        def ruf(*a):
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    rc = main(list(a))
            except Exception as exc:
                rc = "EXC %s" % exc
            return rc, buf.getvalue()

        d = frisch("dry")
        rc, out = ruf("--basis", d, "--dry-run")
        _ck(rc == 0 and stand(lesen(os.path.join(d, MOD))) == START[MOD] and not _eigene(d), "dry-run schreibt nichts: %s" % out[-200:])
        for name, owner in (("a", None), ("b", (1234, 1234))):
            d = frisch(name, owner=owner)
            p = os.path.join(d, MOD)
            m0 = meta(p)
            fest0 = fest_stand(d)
            rc, out = ruf("--basis", d)
            _ck(rc == 0, "%s: rc %s %s" % (name, rc, out[-300:]))
            _ck(stand(lesen(p)) == ENDE[MOD] and meta(p) == m0, "%s: Endstand + Besitzer/Rechte %s" % (name, meta(p)))
            if owner is not None and uid == 0:
                _ck(meta(p)[:2] == (1234, 1234), "%s: fremder Besitzer bleibt 1234:1234 (%s)" % (name, meta(p)))
            b = _eigene(d)
            _ck(len(b) == 1 and stand(lesen(os.path.join(d, b[0]))) == START[MOD] and meta(os.path.join(d, b[0]))[:2] == m0[:2], "%s: Backup %s" % (name, b))
            _ck(fest_stand(d) == fest0, "%s: feste Dateien unveraendert" % name)
            rc, out = ruf("--basis", d)
            _ck(rc == 0 and "bereits angewandt" in out and len(_eigene(d)) == 1 and stand(lesen(p)) == ENDE[MOD], "%s: Idempotenz" % name)
            _ck(not [f for f in os.listdir(d) if f.endswith("-tmp")], "%s: keine Temp-Reste" % name)
        ausgabe("  Anwenden/Idempotenz/Rechte geprueft (fremder Besitzer unter root: %s)" % ("ja" if uid == 0 else "nein, nur eigener"))
        d = frisch("g1", daten=lesen(q[MOD][0]) + b"\n# x\n")
        rc, out = ruf("--basis", d)
        _ck(rc == 2 and "Hash-Guard" in out and not _eigene(d) and lesen(os.path.join(d, MOD)).endswith(b"# x\n"), "Guard flugfunk.py")
        for fn in FEST:
            d = frisch("g_" + fn)
            with open(os.path.join(d, fn), "ab") as h:
                h.write(b"\n")
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "Hash-Guard" in out and fn in out and stand(lesen(os.path.join(d, MOD))) == START[MOD] and not _eigene(d), "Guard %s" % fn)
            d = frisch("gf_" + fn)
            os.remove(os.path.join(d, fn))
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "Hash-Guard" in out and stand(lesen(os.path.join(d, MOD))) == START[MOD] and not _eigene(d), "Guard fehlende %s" % fn)
        global schreibe
        orig = schreibe
        try:
            z = {"n": 0}

            def wr(pp, daten):
                z["n"] += 1
                orig(pp, (daten + b"# kaputt\n") if z["n"] == 1 else daten)
            schreibe = wr
            d = frisch("rb", owner=(1234, 1234))
            m0 = meta(os.path.join(d, MOD))
            rc, out = ruf("--basis", d)
            _ck(rc == 2 and "zurueckgesetzt" in out and stand(lesen(os.path.join(d, MOD))) == START[MOD] and meta(os.path.join(d, MOD)) == m0, "Rollback Schreiben rc %s %s" % (rc, out[-200:]))
        finally:
            schreibe = orig
        for mode in ("ok", "warnung"):
            rc, out, st, sha, zd = _live_sim(tmp, q, root, mode)
            neustarts = [c for c in st["calls"] if "restart" in c]
            _ck(rc == 0 and sha == ENDE[MOD][0] and len(neustarts) == 1 and all(c[-1] == D_DASH for c in neustarts), "Live %s: rc %s, Neustarts %d: %s" % (mode, rc, len(neustarts), out[-400:]))
            _ck("Lage /api/lage_grund 200 (vorher 200): unver" in out and "kein Traceback" in out and ("Warn-Einblendung (%s): da" % V_NEU) in out and START_ZEILE in out,
                "Live %s: Ausgabe %s" % (mode, out[-500:]))
        _ck("EDDN-Punkt orange" in out and "Unwetterwarnung Bayern/Franken" in out, "Live warnung: Anzeige der Warnung %s" % out[-400:])
        for mode, grund in (("adsb500", "5xx"), ("keinflugwarn", "flugwarn fehlt"), ("rohtext", "Zeile unerwartet"), ("traceback", "Traceback"), ("lage", "Lage veraendert"),
                            ("norestart", "Neustart"), ("keinemarker", "ffWarnKarte fehlt"), ("journalfehler", "ffWarn-Fehler"), ("keinestartzeile", "fehlt im Journal"),
                            ("anzeigenein", "fehlt im Journal")):
            rc, out, st, sha, zd = _live_sim(tmp, q, root, mode)
            rest = [c for c in st["calls"] if "restart" in c]
            _ck(rc == 2 and sha == START[MOD][0] and "Rollback" in out and grund in out and len(rest) >= 2 and all(c[-1] == D_DASH for c in rest),
                "Live %s: rc %s sha %s Neustarts %d: %s" % (mode, rc, sha[:8], len(rest), out[-350:]))
        ausgabe("  simulierter Live-Lauf ok + 10 Fehlerfaelle mit Rollback geprueft")
        for cmd in (["systemctl", "restart", "prepper-sdr"], ["rm", "-rf", "/"], ["sudo", "systemctl", "restart", "mesh-bridge"]):
            try:
                lauf(cmd)
                _ck(False, "Befehl haette abgelehnt werden muessen: %s" % cmd)
            except RuntimeError:
                _ck(True, "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    basis_f = _basis_fehler(basis0, _basis_stand(root))
    _ck(not basis_f, "Basis: %s" % "; ".join(basis_f[:4]))
    ausgabe("  Basis unveraendert (Code-Dateien byte-gleich, Besitzer/Rechte gleich, keine eigenen Backups/Temp-Dateien, keine neuen root-eigenen Datenbank-Dateien; laufende Dienst-Aenderungen an *.db/-wal/-shm ignoriert): %s"
            % ("ja" if not basis_f else "NEIN - " + "; ".join(basis_f[:4])))
    # Vergleich selbst pruefen: Dienst-Aenderungen erlaubt, echte Spuren erkannt
    b0 = {"code": {"flugfunk.py": (("a", 1), (1000, 1000, 0o644))}, "eigen": set(), "db": {"lagezentrum.db-wal": 1000}, "liste": set()}
    b_dienst = {"code": dict(b0["code"]), "eigen": set(), "db": {"lagezentrum.db-wal": 1000, "lagezentrum.db-shm": 1000, "lagezentrum.db": 1000}, "liste": {"x.json"}}
    _ck(_basis_fehler(b0, b_dienst) == [], "Dienst-Aenderungen an *.db/-wal/-shm duerfen keinen Fehler geben")
    _ck(any("root-eigene" in x for x in _basis_fehler(b0, dict(b_dienst, db={"lagezentrum.db-wal": 0}))), "root-eigene -wal muss erkannt werden")
    _ck(any("Code-Datei" in x for x in _basis_fehler(b0, dict(b_dienst, code={"flugfunk.py": (("b", 1), (1000, 1000, 0o644))}))), "veraenderte .py muss erkannt werden")
    _ck(any("eigene Dateien" in x for x in _basis_fehler(b0, dict(b_dienst, eigen={MOD + ".bak-" + KENNUNG + "-x"}))), "eigenes Backup muss erkannt werden")
    for f in _R.fehler:
        print("  FEHLER: " + f[:1200])
    print("selftest: %d Pruefungen, %d Fehler (%.1f s)" % (_R.n, len(_R.fehler), time.time() - t_start), flush=True)
    return 1 if _R.fehler else 0


def venv_umschalten():
    if os.environ.get("SF_PYTHON_DONE"):
        return
    try:
        if os.path.isfile(VENV_PY) and os.access(VENV_PY, os.X_OK) and os.path.realpath(sys.executable) != os.path.realpath(VENV_PY):
            os.environ["SF_PYTHON_DONE"] = "1"
            os.execv(VENV_PY, [VENV_PY] + sys.argv)
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--apply", action="store_true", help="Standardlauf (gleich wie ohne Option)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kein-neustart", action="store_true")
    ap.add_argument("--basis", default=BASIS)
    a = ap.parse_args(argv)
    try:
        if a.selftest:
            venv_umschalten()
            return selftest(a.basis)
        live = os.path.abspath(a.basis) == BASIS
        if live and hasattr(os, "geteuid") and os.geteuid() != 0 and not a.dry_run:
            raise Stop("STOP bitte mit sudo starten: sudo python3 apply-flugfunk-warn-marker.py")
        return anwenden(a.basis, a.dry_run, a.kein_neustart, live)
    except Stop as exc:
        print(str(exc))
        return 2
    except Exception as exc:
        print("STOP unerwarteter Fehler %s: %s" % (type(exc).__name__, exc))
        return 3


if __name__ == "__main__":
    sys.exit(main())
