#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonde-startplaetze-v1.py
Offline-Startplatz-Datenbank fuer /sonde (sonde-startplaetze-v1):
- Tabelle sonde_launch_sites in lagezentrum.db + eingebettete Stammdaten (16 Startplaetze der T-Beam-Scanliste), 100 % offline
- Startfenster: naechstes tatsaechliches regulaeres Fenster (00/03/06/12/18 UTC) mit Stationen als Chips (Name, km, Richtung)
- Aufklappbare Uebersicht "Alle Startplaetze (Offline-DB)" im selben Rahmen, Standard zu, Zustand persistent (sonde_ui_state)
- Automatische Startplatz-Zuordnung empfangener Sonden (Live + Logbuch), /api/sonde/full erweitert (rueckwaertskompatibel)
- Aendert NUR sonde_page.py; dashboard.py, zusatzinfo.py und fullcheck.sh bleiben unberuehrt
- Idempotent, Fremdanker-Abbruch (rc 2 vor jeder Aenderung), Backup + Rollback, py_compile, Health-Check
"""

import base64
import datetime
import gzip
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
import urllib.request

PATCH_ID = "sonde-startplaetze-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
MARK = "sonde-startplaetze-v1"

BASE_SHA = "744c30ea9fb8de0b5eab0d8e20d90d8fdf87288e08080976eccb647fbe5acb00"
NEW_SHA = "4ad8c4eb8b65b03f9f5d6cee248c28e6b7b2881bf4e39b7911ed0e1a9aae1e04"

NEW_B64 = """
H4sIAAAAAAAC/+29XXPbSLIg+q5fgUGHp4k2SZEU9UVbmpVlddvTsuxrye2ZcSgYIFEk0QIBDgBKojyOOE83NuLe3fuwJ3Yjdh9O
bMS87Nt5OvsycR+mz/0j8wv2J2xmVhVQBRRISm3PzG7cjhmZqO/KysrMysrK/OoXm/Mk3hz44SYLr63ZIp1E4dbGV1bjm4Y1jDw/
HPeseTpq7GHKhm3bSRR6rD9zx6w5W1g1+mzgZ+O67Wyc+GMWMuuc+SmzNinTmvqp9SaORn7j/IfvGt/F7si/YqE1mrPYes/SlMVU
LrTmoWddNJ4xd2rVYu+OUp3eRsP63h1OWGC1e9apf80a59TsY+s8deN0xMIEmmgcR/Mw9aKb0Kq1WpvtjvXu4tjJ63Z61ouITVg4
w5EEOBSrdsGmMxa76Tyui9wbP/Tq1tk8CMax641jFt6xuvUyvIZB+lFYt165t433UEhpeqtn7TXO2VUaQfHGUZiyMIQfb5k/nNwg
IOC367mxVXsTBW6MXTs4epp04zQaD+bDiVU7/z9OoWzdau+1rAuAp9JDtyfhAlNO50ndevbqpLPXavwQxQMWQx/zcAxNdrqTzV3P
+oHFgTsfJVfz+BrAWju6uppbP9St96dHZ4235+cvLe/ZtG7tim6OgoAllh9aabxosNshm6V164r5sI5vAje9m7gBALhutawABhi7
AbNeXLw6bZyEqZ/6DEYT+sw68cNRME8SC3q2NpuIKhsb/nQWxanluSlL/SmT35N0GlhuYvXxh0z8EdZb/p666UT+jhL5K/k9DmBL
fqaTmLmIoVkCdrEBs+htWPDfKI6m1l0UwkxGkSXK/A6+X8I3leg/O3l7+vKsf/E76yDLqdkn8ziasc1nAEY/tJ0NDhPrhP4BLOiV
K59B5Y2NH07enr98fQbftrYvHieIqbPAZekdftsbL16/OumfHl1A0e5+c3t7d6/T2dsSydRCu91sb2+32lsy+ej0ov8Ky2+1m7sb
G6evv+u/Pbk4ObuAHvvnWAMQ5xtrb6fbam1cPDs5elXI381yj44vXv5w0n//8uz56/eU18GqO62N85Pji9dvMaVmn9l1yz57jX/p
zzn/S3/e41/6c/YeIHR69O7s+EX//OIIe8Pq9vc//Wk6hV0ziOfDK+vP/916BesAiwUIiR8//SkE1Kbf5+k8TccAIEAYmPzx91A9
W9vmaTS8qjkb/eNvv4P0j7Y3AOKTTuwewRwGMHAT1vf8WKR82tjY8NgIiFc48sfzmNVEjQNeXhanT4cvJeDq96K4zwBJnj9rvBm5
HhGkZ27iJ7D973A7h35i1e6a1rMmJ18XLEkTp2m99+NRitugiWiPTWZYiP/d+OnEoqnlafifP7LE4CxoOIxSmoFehlANJv8hm/kl
wCFJYzkvp9iknOE6bWbAk43KBN6qGfPxv5mbJALSfVmnJsBpmu7Agw6wz+aYpbW8X94PjtrLC8cMSHIISRvKV5Q0cbpNqBW6U1aT
3+4gwX9r/T7QddbvO44cV8ySKLiGfjigNEQQQ81XoNR7CcSmac20WckVyiY1K7U6M03px8gPawoYAasDoBx3LEzj+bTpDexsTtAF
YHbIhqlpOpCF68jpZFMWrAIE9IMkM5qnB9vNllPGW2igyW7ZcJ6ymv3m7dF3r46sHyMYuRv0p5HHDt4fndrO0uKDebLoZ720Wq0V
5ZMF0IU4CqN5cnD2+u2rrIMVqKhAFZoV0ALRAAhAP3UHwOFqkJ6DKes4a8Y+fntydHFiXRw9Oz2xXn5rnb2+sE5+8/L84tziQk8Q
jYEs5hUSFvtuYF2c/ObCevP25aujt7+1vj/5LUB1MaPUOvAg9vv+dHJnQdundYv4ALIhnqu0NfLjJO2niSgYuOrX1L3tAxPuT5Vv
z4cSV6WUAXNjIJsiWemAWgR2rnYQALoon2oXlHDNgv51MWFS0faEE+x8piCoiHmGQp7SJoCiFkzA0FyWqw7IlzJYfwR7w3p5dnHy
3clbNT295XB1eFNOaanlCgPbO/lNYYV977afrXIfJ2QBG1bWXayIYzs/B4W49Mk0NPI9ORsVi6yjdxevX55Bi6+AhwNAFWTDZs/e
nQJUBIooKUrDOfjUGiDz9ocCqJO5BO8MaER/MnPLq1FYJ/pE7sI/dRTJsEsg1s9cCgGtPsw9X40MhBwidYumaVqX+3UCoCz38TMW
PIWtOO1PYFNG8UJbcOjJsOAomqRpBswkGvZnwzRH9OHEjce4wbIUpckoDFBez7Ju/JHfj5PEF60NpjBBWHnlE1dc+ZSokC2ZYDgs
Gdau3UBQTkFiSXBvQpY7AzDbyOqgDAocyIwsFiSM+CdWrFu/n0cpO7iI5yxrdTRN++F8igXqlseGB+2cISstldin/Zd/+EeDgDUC
rjcKIjelHjcUYQgFIDxNNP1kBPInLN7I0YWhUstSLmBD6+DAahlL1+xHnm09AuqT1mI4eXrQrOMUR1uDYk0bDmYkS7AhHvvske1A
xZHTjBmcCIYAvybK0fWVfE4bqBS96IzS91LE1AyCytHEKAOKluSxrJn9wCMT/gDqPZ3VOEShYaAadwd5o87GQxrJ1j69A/o6YEHN
S8WQtbVE4Q6W00ub6R0Jeo4VxZatrQ0vA6eM45PzC9u8nq9Ozn9XVam6jlJFJFI1HEGWuXqJqKiC6nyZAAp1kiL7CCu+IbI1A6Jw
T6T3UhQ+NQzI8oJBgJkqqFVQZIMwg+FRYj1KEL2hXhNwd4TLiSjffDRtWo9e9B69sgEpoJMSylfWLVW6F6JPXOLyIZMCDvDjtE2M
pk2Mp0O/O/mB7jkQXje8Q70GSEl4knvD/AD1JJDyHQgjVq3VbG7ttBzzmS0G+O1s7babrVzQbEMaEROo7rthIpAbh6Js/lmnslhH
KebNlhSzGpaxbS+oqIRzzysBVJRKrqwDAKxBt5tWB8R965tvrA4QJMoZRklt1oY05bOTfVK9QK2Xy/CoPGi2ZEkXYN6p8Uq/j9Oa
69St/AsEOwB6q24BVGGwrkoyUXqFtmJoaZglLrSRB8XxZeVuZbnCPLDajACTf1bOEj89BaMH8Rj1IJTnsXHM4AyhTHJRt24dpOiA
QwiWR/xHEYs5d8DZ1a0OQIN/Q9sAhTU3AldccBUT7QaxB/ppBKLREOQLYC5j5UTLxvelJSAOwVyRm9UERmGLck44y06nue1Ym5tW
d5vPdq/YtNAdfYC2Lh/AymAygoUrokAmUgABvibibRvBs1QkKBGpEbZdlAq41JI1ttaqiLG7cCBe3GViY20G5/mMHwN1ecZiNpyE
LEX1sT91gwkqm8t65gGcqcPQnbBc40yUS9RC0dty4VRF2vRgNg+vUhZm5AtO2Kghy4XCIarE7Z7VqutnKxKYpQJNyQI2UpGVH+DK
edkBDLI+2iNEb/j1rQvQlNq5aa6tS6OZ+umxIHX7QyWf3eKQ7e9R/2x/qpdPhdQNnEfyOtqgoU0/7gP2Sn2g0gSdffjiFMBCp5pi
zifDPuESJS9pZJ6wCjknAKZ+AJJ8nDKvphX+MLNGgNIzZEa8MZLbsj0w4wolPjOgMooYd1nXWrpii4PAnQ4817rtCYy//SBqXjp5
4ZJYPFtjBvD7g8Aj1BAGDAioKmdQfo44WEaIw3waafKhdamMRtK8vG6Gj6a6jXaxclY75cD9IEur5bIkftiFNEcBdwWsRdkCsHMd
ruhPg9jSzuXBmVJL3clztK0yQSJcqwaatasPNWvkUoewivRyDdPyIqo7QBa7oWJZua8KBMuqwcZP4Wz+fB4PJ2MXZCsPf1nAMqzj
vH2ckY8ziqEIq2UDALbcLhzGXJDmUhSzsMAH/1LPBCEv7WSZwJTal0XlN1Y+wAGUNd40TYWS5QiHvbacUoVBzNyrYgc16OGQZugC
NYbhPKXu6JCCeU/VvEOeVx4LjrRj/QKm0i5n8ssrF0UrFJcATCADgvRVgyr021hj2fQAVNTgN1bNxTbctmOcMbLA3r1bXwI8BXee
GZhb7anV2W61rGndOgqT1AfBhUC2raJPEN3QRndh9fk+xl90YSm2iIuLgA01WzlCDOAA2gfmJG/nFNAjBkKrDnbW0ec7nMd9omf1
7CdyVSj9oXVZ2qdyIJjd7l2a1xlQImvKDNyKTrH1eywR8VLcHbDAWTPGkiQjYmEBbMRW+MjHYe5A3tRIwCqymWguy/vQuaxuo7A6
NWX6bp03pTErtUPzhdYAQYV1cc/I4hsl/M1FlUtNUsq18EJ6waN5vZydCTNCiHcR8w3lpJDDi6VVxXLhRxwShsjiTO0JoegxHK7/
/M/HVu2R95d/+A+PPGvq0Ek7U6eJFhS11AAOWep3iocuvYtP6i5VRE1NYVASFqY3dOa6JSZRL4ghtx/al04Z/pkIVwF+LtXxgU5h
R11WwEMKfFnJ1mUViDNZMCvbobJ0AsAPFanyI0ARQve7gUIJip8M8MIbsFEazQyvgIHPruAomITuTNxI6/fTYXRTuJp+xwYsDv3p
NLVAKLaOJ4CFU3c2Y3Hj3fM3jTcuNIpEKL+swDNDQZHNrUus90enq6+rhXzow3EZdShDxofs+cPUrDslYT/LSHxPXCZDNS6ycFW9
zZkkTr2QDD0qvWEB0R1fEdsWOkAHNUr+rFaSZaHPNUaGFxQHqkAlxwcZtqNynLCiHJAOVbESVLQHGWo5ZDluqtJL7EH5rLmDBFU9
DvCKNmvscIqMaVEo09YBPfLCQOsIP59aDeKN8vvQ2mm1WiUZSWsxl7MT8xRxgjR0nh4iO6XFuCnvKFILkx5QAQqU7OeH9OX1k3w4
i5lALgWPIHE1EtGmwhHnU6BqFYiFN7fazJX+5K3uQzrN6+Z9ZdfCpZnJnJ+1R8RdrKlxSF+/6aOr1L82tM/vAI1YQlnqVPkNcmXZ
iVpW3igbS4tMtby42jSjK+QVtqQormIbbruaSIdd026LXSOScOOUxPmsV03KxOs087jn08I4sGhpEJjIjxLQPX4cWu3Wdqlz3o3W
M93rGbvGHLXv7GZXivJ8cb6xtpo7yHnpuMPTiuPDgYHMzTO58I1noFyFpul1oZO6UKeWFfnSFK5uSes3UuiTPl85fHLrm7L5i4OG
hEOVGxOvLll+6KSOjhTGK91MdDg/OT05vrCkYYZihaEZYJRtL8j+I7f1UIxA7HIv3759/Urh3O9fnLw9kXf9B9av7LJMUwNeVy/I
Ok5zxNLhBABfU0Am8AsmW5bFM3sTXHsUoERJ+rWE/mbyXEDmGRqiYXWQ+xBjVUV4JjFy+AmxUTRA1/eOsXlxI6C336luH081wiim
iK4yHc47smXz8USuJV5A8jqVxTg+w997HNGU5uU4VrSvz37r0jFNG+cKOGfuk3NMrN29LNykFoUogbHmdhQmhY1tL2mMeGfpBkJX
bxS4Kza5U5idGY4K5hrwMkcy+LvxgOXVl1bL/kpVvMMx059aR/MRV1vUIo/F1g0LQwDlcEL206K4dR3FExeNvQummknfTYYsxNHU
OA9VbzsoARC2ASf0ko1nVrcMHzJUmq0ibyqJQ+LGbYUUaiRPDkWKZL1++/zkrfXstxaI+c9Pzo+t05evXl5YbQOpqiJXJZJVwrVJ
NEf64OFJwjx4MU0BMbPOKiYZGtEhv07FWkiluPJn20BHRNUaoFihWktUM9Uybsx8HhWKn1VLRMv08uz85O0FGve8rrKBypZQGniR
bVdu1lXPmH1uwSWMtxRua2BQ2SB+ODp9d3Ju1X5Vt5b9z6lAgwwV5FANA1UHKcS78hjNzZtVokPaW5pJmED549fvzi5q3zjrYLxd
F0isomxRG6gsOvZKR6xqDdha605gfw7jvTipHiYZD6rWZcs2OhReZ4cfnT23alD2kdVxIKGlbfmjbMcvXet8vREcDau73XKqSxeE
llkf2EGyroRWwPsyot+PrHFKCNO8n+zlBkGBkIkLo4+5uor0VPKiCb9Rw5Xf52BKJ0vhTxpi4PmfSNcc050QQaZwLYLKitIVtHrB
Q4hJulY35EeBXBNK4tTHT2XdniyaKe1kyY21MdlAuQo21AVbaiE6S4FZE6IzOVxY4t5HIDd0KO2hc1No1QpaNYBWbZ/F74w6JeI9
lqGD/LJEt3dWvkRXumlzwaTZ0LJjrUmMV5Bq06hfnwFtPPv29OXxhWAujvX8tfXuzXO0cz0/uTBVgkU7YLfDYO4xr6mtYJ5cXtM8
L1/lqoVKk7x0ef3zPAUlDE0pWKJXqUQdQ7F1kKowWA3Nink64hVyq+eS42ehSglnDfkFPC6UyLDbtE8J4bWlow2QY3uep+6AitWQ
m0KHc9VWMZSqBpC+q/KqS3ebqRhuQgMrMB+SSMKRO8BMvxTUzRGuLg8e9Qppl4s/QnQSayyWskiNjC1Icq7c4aJt3g1PJXOC/FPY
nZhbatMBJLwW+ky6MhOqn1Y9z6BLK6445MY8hjNAgZMWbmLTaIQKYq4obliFF4+VbMggM+WqFfmw5imX63gn9YIJxorWdBlincaG
0XTqp7WSIRreM65nbSa08nSpFLNhFHt9/sCATDY4MiJi8TcE4i6JvwogQ+PsQYHIkq8JDvLbruzNgHwpKd4MKJ8opSufILkr9fV7
rFk8h675sPO7rPMZPqPEN5aIEqF41tyQL5b5yRpv9vXHE/ypsvWWpXDkBfCsvsNK+74waFRtitAMXTHw1JXWHHSK2nxmaEFA0XEc
3TZHppuvE3NzWVS21mgHZe85+M5xtLTlrdD1FDUi3n3wJnJdaaxNLFtYZeq6Zk0utVJgViqAi68UmJQKADo4X0Zfu5aU+fqt9fbk
zenR8QkXOHUcMnCIWr5hsu2R7wy5fZTHNPmeyLdDthOM4tRKQc10hqoB8kKzOKgZjgdHAqOAA/sAxjfAzidLSSe+PMXtx9UYsBMe
4XEUyNTWtsEWqZLa6QAsUjtst2GVHpp/efLXRy8PiTudZZa2nHnCkeeg023l1sNkrchNcfGOQpQpP8mlIhtcx8lm2ZWkWh0t1axN
kSEaokTF8vYDP5bNE0b330xOuGD+Jmo7JuNrTml86xsaiX5NhKXoWj6kLvR1xJSm60Fd77ZkeNFEYwFol0+G7LMds7kCTE/yFbHs
tUk0jxGuBjsFlMp1U4VTl3mp9FWhEXVmoX40YOkdkHCLGgU62Gy2d/YcsmkuUHxY8GDgDq9EOu1S4OIVjzUmcSKuFdqAC35Yg2a5
1Qv1JIl+NZrxBjrdDXEzbaD8fMLijrrPn+tUX3OLHhM/HDIuwwC6YC/foEk9J9VCQXBZ5TDg8112ra1L+awUsfK+q4KwHGp6GEio
VMIAUNdWw2S6E4RDmfrBIsj98dGsJSeTcMIGVACTTTsCKFfgCEDl+hsJMKG/MYvR4s0mlelyrY8AKiVtY5IELqXsyBS6x8WUXZmC
l8qYsGfo61OJNxiNv/kFx7cxA4wPSEazsj2ILl3Qqg495HissCUbF/jCLCir4DWM1k1D18DIZZgppB4Fl+Rg7o1My5FqJXKVkGxg
xrK1se0hWCfePShYVzZhW4Z9nSL2Sc8qOfYpKQL7lBSOfcv7/GQwNq6kxhrEpG3d+uZ3moCAeINSwQb+95V18Dn/g/a4n5+Cf5+e
9Xo0QvA2zkVGetd47gLnG7jhlXCa1QfmGA4n/cRPGT6xVb1Z1a3fzeGIF87DMfQBOdMpvtYMrRHsQjw6jdkAPWcBceaGfY3zmc/G
LCBjZM11iHDlFAfMt85gfHfzceyPRs3PDouN8zf9kgOkkuOjV0cXxy/6r45+0//+FfdZ1GxtvD357t3p0dv+i9fvuO+hVt3aqlto
hNJBh1gOrlwNAdVH/cqZOwXUe//qdd16xtKY+QOEWK4iidl4Dl3GDL2JRIAsCZAz9AfWuGDxlBjYUXjHfDhR2gR1EEXQW5jiyOjl
xcl5//zk5Hl2/1izr+Ys92iET7Y1F0eY0G7t7rbxx/P3z+Gf7n6z29mDibTbzf1WG6aDE2vjK0AbxPE//3eLuymTipaaPZU+krCR
V+pHu7Xd3cub3m41t3faIOy0W80t6HSNpueMPC5Ry8L7UuM1QA6AA7jx0z9NmD/lPe3tKD1195qdbneHJrG93dle3VOS+XNCT1Hy
o3E+nIRuHMMeYPFYQGtrX+tor7MHM9lvdlqt1up+0C0Z2qx51NGR9tVu7W938cczYGcsuWGTGLvYbe5tdTsEtb2dnV3oA5t/xjw3
Hm2+Z/FV6o7zDiYR+otjfpLkg34h0n76J3Ui+zsdZSLQS6u1TxBrATRFL+TvLd58fYeXLrKLWexSE2/g38apP5j/f/+VWmxvd1r4
41//7xevfvrPfMFbrV1oq91twnLsc/Ds6BBq7ZjgNIsjoCk/Rte8I/j41/8ivtrt3e6u1g/iLK1ye7fZ3ururl4GPwzzHfBS/Wi3
23wW37HofAYSBePQ6ey0+KbY6m7hRLbq1PqW3i7QzzusfCr+bbcBmLTS8ySNI+s4AhIXBQJFt7a3CDbtPUQhdVk53PN2b3y+Cd7D
vw1cTus9oCcTXWxtlwaMG2APIb3T3Nre6a6GyMxdsDikFt/kP1s7O3z8r1gKzd8AWmHrO829NpKGneZ+d53dBWDxctQ71b5g+Ptb
CpHowE7a2+ZwAUqr4AxR1TLe4N+9wvICEGll4V9OL1KgS7y3nfaeRu129juAMLvNrc7O1uqZjGP3hoAN/1pnP/0pzuZBywO7cRP9
q0mk3O9uc6xpbe1udfVF1hoFHnoT8Q2PbePnT//CPwn8fuCnP/0x5u3uEqlBAr1NNEdvM/NZkTDmcU4tnZxpZ34U/0j1HxJruplG
IKTOVJ5E59C6hT6KgEWX2ExPs5d8qLGk4cyvS5m24KEgrtFwbRwvfPBh2zBu+KDR2xF5xozwDhpmslG4e0KxM3NQQP7K6P1v5n4A
k2jKkJjOURCjwzh/vjVBEPCDeaFhZNTePMAhAaSgDc7KcRCDKApqxkri8g7KcNjZAlhYCZ/Z2/yNPH6W3s1DAaW5T5k6p4mPdmvK
o5akBwLIh6wvMpfUv4vagDYD2gZFCMSXToXGRZzdVVlQcVSGKhU2Tq2ywIi3/vTMg8t9KcydqYIhyIqK2FjzPZDjI9Se5xqUh3pB
U0ehuUPjuGXwh0YuVAqeqwDLhHcwiWllp2jSoZRSTXqWUpIIKfrzdCgakEhUbk/3maa7SpvPEFSedLpW6bnqHpCa+328kWNW7coA
lGgElClzBJVPZ9lAuGZK0TNxVaeXFEgRbjADzRKFJW0A5JT04NLslW9jlTWHhguZgK5RQb64JVqIC5avVV2xE5f36zkgiqr1tY3R
ivU06wY+2qJ5A45ducKWM8mTtGnlyflE7RKxVO/XORCUFA0ieboBSMqtewY220gL85JFsOY5BjjnmXlaQWeiIY1C3+gn8g/+K+Me
/BMZhviFjy8LagK7bnMXmPg+ReURUJ4zEVSAYMeSPfC2MuJLX5LqX5JuuuT4wKBzkqolSbjUC2MFse2S9qdCpYgW9Gg/L7T0sNN6
97qkVjeTsE8TIxNWiGRAljnSImW9xjgMHkHxzlU5g5OqHTXxUkHx/JlVC93hxDoJ0xGIquggyR1Y37twaHITdLyHnBC94jpPcoWg
ymgUPpOxFiQ9eD2okqAvrOWuYqSrL6OIsN7DTtSEGyWbUDKRSGuhg4/88SYJQWF+woc5G1VpK2/GqKSUUhFdZvNB4A9r8oIJtUHk
zvmRh46whG+u/HJD3UeO2GZcXrrkd9zLpZzcn5AYz8cNk7CpEQ0pdSrEQ4ieOQ1R5U+dnmwUxNCcvAghNKMyQgRFIgrJAUyiplEU
VdzUqUveR0EAhWIyRfWtosigVZBdDcqCX51citWJWy7OKkulQWWME8J/pBsbiR4gjAAKJX2gX30EA/HAhLOfymMNEWIspxG6hBv5
SGA49MxGXrg5VEe8dyNw48mqgP1kYKBjrJ7/wR5O/Bm9FUevcnCCFMir4M3sA5/vZfWlZ4XgHbLbVG5ltCSLbmry6bV+1ZkT0jOX
DScJUmcAZIIfdFGS5ArHRNPiCmIbqqrHsER9W63N1tZma2ez3dnkh+9cROe84GAJqdc8VOt+FIvva+/3PJdf0Wbeiz5OCthgRIKc
c5cWn146Ypam7P1UeslNVQqPHMVQPpBC4VJxgEhS/8FKH5QECnJimRXAPxgboAktKLIvYLEiS8s94LmLPtqi+SFXajhF7xMJkVgx
nseW1gt5eahBE8mBaMfJfX8CSgC7OWihf1/gPx7+mvrDOJKf5bvMSZwdnw22HPhuCYaTdYDlDiax8XXKsJmDyLEOOcZUPFRBwMgt
pQAsvKX3fCC7UYmSHwi1B9X8Yyqu61uqbwpoTBtRg49INdma0GNVqL65md+jk8k6tljDHPJZ1yJXdTt5fpKIio/UVOhRONDEO3ro
3k0kYtQUf6fVPlX5BoKaymPrfiAeLlbSW+yJ6KTm9BRHaCOZE9LwTJK53CWUaJysKgsxF4pyQUHxQ+Quu1MsQLqoUQE4uXT30Kd7
ZjYt5A9lrBV0SvKo1fF62R8i0BO03IUzR1LS1eCsBT+W4yBAFIpBCe64NOug1SLlIbQu6xSqCD+oea3MD2m+yCZ/pLmP1LxcCSBy
JYWqLKnIpsVBxsyXSVEsrSfLVa5Zq15cFEzRlgHlsGpgly9ndRhnIXPsehmU1LQGhALurQDHh0sVEpz9Tl2QmlWWVsv1A7qhEe0Z
8Rttp+B0q14iltjzmAUMgxDFVn75at3NY+tNBE2R16kB7GDeFAq8MFK+mVcalQauZvOIqk/FZ4iepx49yP+H7v7D4P3D4Pxjue+P
olsrJEq1xr54mx+QV6x96Y2sQVetlBHhX/pcr13B703vee8poEjPT0WfBeSyySumVomfxPth5w6MKvLARTQyqR1KhjBe9SNl4L4p
8Ga2YXJ+5Wmur2CNeGq5lWxenjELxauioyu16XJnIuVQsUQEJF69imYCkx/QsF3jGY1nCHG7Su+umsnxETplz01Ajqasbzoo8T4K
ZyVMFFFVRIazjqsmVdmfZN6HKMm5Nz1WXLz2wyie9skfeWLyWi59tyQFJyzNILphcU13hggYOiBhsmb/9EckrS5DVgRf/4Jfkfz6
E37N5dc/ERFO+Be/JxYf//rv8GMoyv03/IBKRT8lqDnO5EIcQtl5t5A8hlzYH5K8nnLD9KafuAH6GHPWdd9ta2qJwaIvH8PU8lcx
3PiF1yWfSwqYRSFHNeclb0jdahfAVSQjKTae3ctohC5E55EhLmES8ldpCSqpsFtI05KSsEKbs2FGIBmDR2V5aKSzqCOtMfC65co8
4Glk1mOx6WyEdsV4tKSr7p41ZlMWeCyVLBCdNtRGbhAksCmu3DBMNeYoeaAImjZnE0anV8XZgeSS3H4346RN6/UEtiK0Mk/8QYDv
OWI2GkFdYrEYkAypE2eua7oaEzCpdjb2ZbnTVYghBA8MSEsDK3plkhisDog3UemrUJJihfpSDSP5FTmZmiwBkW6IGfkY8qe72Wtm
dajCxdqG5j7D4BNTVEZRYRgtGb7RqlM2urbLCSnsrf0eHa8CX55n12Q8DeqraeZH8DYWxTK1o2fnmpM1zKA0xcla0WS0rr95r/Zy
wd8v38fRxWr7x6q1ovSCO0buAb8gU1NBenXOf6HhKKcxBbQVDU/LY5h+kEhHijju8bdPVKEMb4HbuVcV87AU/JTvY3ErlZLJUso8
4PJgCwPlpKo/E6TK3lg6ziJtuZdoABQ1wntencTgbCg6poGQa5voAVSKx3nT0KK0L3kZ0/XKxnoYuE4nyG8Z8lsxW6MHXJW6Gym7
ii1GPsl55BAPh5Xom00K5f6sLiHDNNOkINoYHtRV1+9j8FDeiEJCQ2Cmi1Isx6V0c6lFPN1LBVFi8oXz2cykl6/VuuvEmglLAe3d
eUD7NIc0D1GhqdtFT7BR+u9e9r8/+S2PLJo9yh1EEVkK8gRuyg+CS56k2g9nQRAxNGhmXGG69BSRED79PVw5ItSv6laEgDfdMF5J
SxCFE8q5aTfPxq11RZYeArbVnruvEIHpAityHuzL9ibG/ZDB/YotxNBXkzgcKVvIi3HzeI0OTf82V8T3cWiiGPlk4FAtVwqmKiud
blwVDVKoTcXOpNjFGkYbJKHQevFHw4Rv8sG+evuz9D3+Z3/ISQxPowW1wIf2D9qtquMPf2CItm7yKSEPo01XbYqHmcxSgYcW158O
anecfx/v7n6m+5vlvk5MHnHu4/5mmfeRSo8467u/Wem7oxjkc7UbzUyIl+4eFEd1Rp+aqIwi3HM+17vCShvcgssjxS/UYiZed3Ed
EiRlzoKzZ1rZsY8/LRQlzR1InMmfGApw5A8M1XBA9MLQ3JKCTPnDwyJSVb5ALOrlika4WKvi4V1+PsDG97M5cEsPgFUrS8qn0W5f
LmuN+ySmgp2sNnc+TIlbWaL0MUzJ3cqZcTfKVGg7XzstZhJkLQWu5gOsnYE33yY8oxK6+oaR1ipQY58MXXRnNoRMrculrllU10ui
khrJkKNPIZZh5dvTh0gbHDeIt1YZtu01ztkVFGJh4y26Fblh6OIeleIy5N9ReOdOAqfIHVAxhQ5FFEML7AZlxgSjS+UWNmIdCO0p
cl0eVOtTrmwUkc8+/R0xlKXkv+gax0BQuRJGDTRd1L6UGlUK2OuTUE/ows1UNGE8okfJbt/sbhNK0y25myaVTmzT5AOUu8zDWj0+
sNpVvhxFLDy0jlCrCpxYEuPEVLoQ4Mpz1ggBWNwgH0TDlyXsu9TNQlO8h5HeAJcKU4CJP85ZOE7QlpPEpYZ0a5vwBpT9I1o0a3P/
Vj66pfT06ug36OLHpFT87u3rd29QIhB6xUxCkHU0V7YbaynwhPLa6F9bC934AWhl0UHjh8J1JI+aEZfjDN3XfcMD3cCukKr++n4z
S40sc88gRCiFVRY8bRKnl24SKl0ySDipThkUxrxdcs5JPhlygWLX5H9ho9JZAC6tlntpvFHCJxX0jr3SyeeaIUSr8PBLPIyn26PG
+Q/fAW/GB5h4KQTQnUVh4l8z69pnN8+i27rVsgLg2rELuPXi4tVp4yRMfSA9MLHP/kCd645wMHlk+etx5kOIIJP48v6N43iBZHYa
38/ja3o4is4weDM4y551AciGRspzmOjxwg0dkkB4OYrcWXvG4pBeT0IWxvThmWZSmjt1hREVlHMyWQvSYY5BijKeSmne160XGNi4
iy/sO4r5HFDPKZCCKToiRLuK7W7d6nSg0F7d6iohkJEmv8d4ugH+ifMMNMx7gWno7Xc6yL3E5h7Zc+sY1bdsFuOy4NYfg2hdSTvB
9jY3FOSBepkfUCzhzItim8LZoIembf4Lg/puO+uE7cy62dK7nmams6LEN9RLOQKlMbznvaNS6uu1djBQuq9bM5Tlsriht0g/DaFC
bx46RyX45ZeaZUUczHvNU4sHU/KJk2JUOnydzE1cU5pIXwk+6BSKAz6K4oCdq4uT2Sm23NihwwVhN8wRBNys6010VoBRt/m/pQ5F
Z528Adoe2Viq6peDK2CXddmmGFFH3ZEII8x9ekBle6ax0KQeA8mAejkJuOlfk7hQq3Iq7ShuSIuE4CafZbs4TaIC1Hrd2hMkoCvm
S/8qgWiA+i+QXNSKBlNDaYxMbeNC4/6XyDwtBmiVl4cpzHOG4XJqPJz5EPqmmoVOb8mJTi0dVnTL4U79wqfsFopX9BtgvzfYb22I
8UCnyFAwOijCSXyXhoDArt1crZr5jTICKL1yBDhnrKP0x4KS9Pb1U+Cz1jCAs8yBncwa8GVLCeDAboEM8MiD/9kgk3pwSrGB0D56
ZIN4FLAD259CYTj/uQ0ySD2wX/z0LxnrVbkusVvKI8w6/BqNf5HhFQTPr58CSJLDrwuJ+CDDjb+LXc/HmBy+h0PF5r/1g8C2btsw
Utta8H9uOzBK+OrgV6mpBNAAtewJSyEfZoIJjWEURPGB/dXW3sAb7YnEaOYO/XQBxZqtLXtzeVMIlzUba+8ZGtvU51jO54ApgiuG
o5x1y6dPf8Uy4YpNmD+epPx3DGVgKLAssEpftQbtTqeFI4ujK1jHr9qss781wGEZFuZSDUL5Ior9uyhMQShMhAQVu2h3oFjZM8G2
t4kscRYNhGlrW7y+b2n3nhgTSDpgxDsPXv6x1a7Lpgo7Y7GAtjm5yHh/kfzymaGxwVdbW9329rZNF11TikAsnsfJWRcC20jVMEc7
Qi6EIGLXo2Z7xBGMUjoyRcIRrdr574bcLhKmKMUtFnW5QfkHL+s4lSNAR824vNSd7A0TGyBtThDLoFy2rPtdd2uAqwzr00j8O4Zo
2dwWCSN36gfQSLIAsE4bc7+euGHSQFl6ZB/SE8Snm9i2HDAQrF0cJwx4qwlCHiyEFnH6Bxan/hUhQr7VOTJYtXmYqkF10r7w34lc
gsdqVkiidUgcQqKHKmlecyuVjHUCqmyK1pCR8F85P5rgQRgqER+EDh4DuyqEcb5FjiUJ/3Up7s8di9FcHI28IZcCvbUr1qd0elRR
hpZqIZDnNkOVhUCeapSBlEdJkUDgf7Aot7f8HMD/JSZXRxQf7HVGO7aIPkQzkCi+22ltkd+ZdrNjKIAusb6WA/DcZOLCCgKSbNW3
7K/LxW1nyS2kEXH5pPmcNcSd+p4XMIm7CIYHou2f//lYxVsFNEhEdhA++1vD7ZFngo/YMloY3munyFwBoR4fSFxTdgD63GHWbxpH
wwm09p5OklfTzUllfPWij98bRG8SooBh+yggFQmZwFYuI1x/PoB/NdreZ61BAerrk4rNiQHoDWtPheQNh+SKQONugC8+4it8yA6k
5JmrhjdeMzKKyes9f/UqEkV46PLRJfeJT4GhnWoroUUf+b3kPBhIW9QpaAsX/UGU6uVE74WC5KYbRbxtFPF4tQbvpnqdJcPXOIKJ
6VOGXOu93fZum39qksiuxp6w5zoxp8FkCVO6N1vM+i/yxgrCUx5TzjUJOvrYgkEgwpXbOVZlj+nLIQ8KRGxAJxghNzes9u6enr0Q
q0REpSuGgAV31lilbDeq69Te7eYL1d7h0lk3W63udsttuSvB12ruSUgNYPsNFs59qIOGHmzoDl2NFOxn9PdGjHOntSZ1SFTCMEAW
vIOjQ2LcRjGiz5JhTaxZgTyciXvZcczCu9zSiOLMmoJkaEqk8ZKtG2b7MRx/TsTeabnbI7eE2M2uCbW3610NtUMVr0MDUtO84QyG
ceX/DZ7DpojTyqPcsfMwQrG/swz/WqPOfrezcpYK/tE0dur6Nglxj+w595VuxSAGI28wYl8EJ2m06GcvG257GxGTRrzT3HYUHEUQ
ayiaS7pXqG3GF+Xk0ZVZ3wb4yFEzBsdnMaRcooCGBaVMfxYFC3pXLJ72EADqHArIU4WI6tQF6rpCXedWqq3cmLl9rhZUWrPsnJpi
O1jvQ+uSQiY6MAExksdQx9KHUKjTaItKlSuKDY0j6bdfiHW0oPM4qH2VH9odgTpyxMubpI1ZbjOEja6gaX7eVtG0o2xGbAdBfWDT
BtLSh+5MJvOhcbCoWjltReEgWThYqKMe+vEQTiLDjOYOMwQHUWyLMJkjuhi12Ely0cUStS8d46rpJ3J5jUEYWcS/mwr8u1mNf1zo
NOHfDeLfzWdaNymJFtet87B1u6lat5vPum5i1Nm6cWCV1+2mat1eubf+1A2wXuMVyL+KCmV5kD/1nYUaI6ok2xZCRpXyb0pa9aly
2pjefLD5LYFeJNe+YAl5v/BAiHbLEM0RQ1dT5dw15zt47FgYOCfCzwYAgxhIZxVkn/iLEJuMpfC5ZDbDutVCoq+mi3mRjr5FOth2
oZ8BdtLe2jEIk7CZcoFygH+6gtsEnDlOb3nGptXBG7HlAidAvGF1Og+VNtVTgUnYbLutrZW7sSRswv9vHi5wemxn768vcN4UduAp
OiPwmEW6qtxbwEJcl+5trCckegUR0VuDJ22rkmCAC7wlpMF2VyY4zsY6UlOu/xsOvG3WfpgiRb0iB3nTKQtM+ziuijHdDyhVBH9b
kyfbnb0SaDp/E9jkNxdCvVMGDnrj1qCTPdvsrS3+ektUuzvd3e7eg7Q1ZDZmGSRgPHYEC7E9RDzR4v4g25DfzdG4AebOJjF61RJh
C6xvXVg8srko3ebT/TvWwY8ym1l2Tsmvmjo7eznl2upwyrWjHFPaux31mCwU/ZvaHNHXUAdPIlvdXC8o03bucThZoU4z6d47ay0Q
uThPKZBL+NMfyYtZWDT2MyweTaIwJWAXjnbdJ6djP91MrseHdqVbARasaa20+r5wp9uy0Lm8emNoH/J1FklQROFJWNZ4P7V5mK3C
VoffcO1sP2QZDrV7yRBwOLWuWTz66U/jgRsL4HIQfb2hGSPFrufGZIrErVsTo4nzETKQULN1ht9Y1aq9iQI3RjOkunVm4dP7s/cV
kbKEAdDWTsEAaAgMdwgb9a0MygGyyPYe/aPdlcAI+1N3RqbSufvBnpXk9qhyFoqVh2K8JK2WchHzGpWzB9YHfutcEz2QVJno5gHC
kFZaCDgGG9is0dxoANunUVBH/NmTbtVwLawaILnwJo230mmpFcqWE7FiodAqWChQ25sUv4GMknSjhPUuyy34h5DkZ96cL0GhPUsi
2rKL87/6TXDXuopCCmbDg7g89xGN7tAanFXdf7TrVvEKJMaAmG8r7z/oIjlXecWFuxLnoQcPVR7Vz6NLLnHlTozjun6x7OOxslu4
V36weGxg9vsPvcYd3vJDxBDFJoA1CsXlq9w9i66wMO6Uz9BI6BkIBRNoMZ2j/5LclBBO1n0tNh6ZsUSpwTOj790K9/L0rnk+RfGS
1QQ5KGCBS7pO2ppoAQEzwnCJaCm0TQY8+6Ub/tsOWl7j7BB5+KaOkppbVPAuqNxCLQcUr1zOLM7mt7i5Kji/x9WVwWLZVyHPLXDt
RUeFP506buV0am9xkfY4TaqeFx1TaF7lCisnWIF/Rs7qRXCedQHz8BaLghbbQ9z1brBUuG5/luNccMuFVMSjIsjwxgf5BkXN1B+v
xO5QnMPbSPKvgVog5SBWQyTkUFqBqNyDMPxWRStqaNkqzBYqdqnFjWsg908ml+kqtxnMdlbUZyATxPEWGaDcebItURtmi/bSY0e3
oLwWsy62sp729qutrre1v1++Qeyo9wSy0PqKPL41Mg2kBI9TfoukTw5JCs7d4APhHsq8vdL0Vqqeshsc41KRSIcINLulQyGQrmXI
Q8URgWaLQnEj8nzhTbzD2O5g93MpZTx1F6e3+HxaNQ0oWQb8jkfFQ+/259y7/cYDtIlFrfrqBd3WybN+gq8UPn+W5YXpjNJeC6pn
0XAiDt/ibb0/tU6jsfWXf/hHC04zQZBaCYiPcJhMI0AkFMx0YaBOmq1211lmbfzZZ7euouWVe9u0TrjXtMTj8iSFPPjpjzLkQf5A
tHJif+PzL5zfVp1/ocia51/TmVQL0as9k5kyEMaHBxSP1BahSyg+tDEidPYMKAsHza80R3OAswgUfXR1NbdqP8CxDn2jvz89Omuc
++PQDaya92y6/CC7Q+G7dreXvGTBAjt1q0P/f8BLFsWhuupO/R7BoHNLw1YWCzpz4InnFTVStYgQrdrP+wkFuMUbVw59PAnwBVAd
u7EAnxDKQLHCEI0q8jNDHuJVcSQVRDG3YBXcqVRLkrmsDhlG0GtFwM1nUBDtiQ0Vk9lb6IsycwD4aUAWs7jmjfOZG1LEEVh8QwMl
TMjbWZDN/IKfu2tbKH91m1tOqY1aY58Mnxpb26psv+in/vAqyeqS6Wl3WSt0qm/s8sb424hGd1s7y4OYSFBRHsakifYqhpbovg9i
oI01XsNQ04WHMMU3ANGolla9QRD2/4Cb2QOEdd8f0KMLQmSECsfutOWUnl5A99cV3S+yJxAL5QHC9bovL2gcC/kOYsGNfheFdxBf
/F0CSLK5QkOovAnfHfMDBNOLA5SGyy8NWvwo2F750qDwOoBrGfSHAZ2ddV4ZrNFQq7PGCwP5pADBIuhGnRMd8c/fRMXEeyoo39u7
WWusw/ZGrYLw9NkMg6pQQ1N8vSIb9FekOzy6SucsCAD9hxNkNVPrBXM9RXjluk2/4IBa6lWv5Tu0a6Q4VFA/yV7T7rumnXc9nMfi
VEt603quQq3zg3CjfVl2HEfE0uC+IXVTTu35DB4l1g8Y4QBnx0O68Ptz/cocxwC8Wr0t50MsJOF4OyUFWMLWGgfwk3VH0iqPpFUe
SWv9ex5EtS/zwMJ8A8dv3wAGhfPQbxtv9Wc1iCgLsvsSHNL4KAYI+SL9nBaOK5RahmctZXMMbo4G+IUrmC3NIiWbijJHp6Godo6L
1Pmyb2QetoANtDPIn8dIM4PCQpI09d6NQ27UimVb1g8bq7bo4kauJ1b4KxhjN43m2N2CzeqNutQ3xSO8n7r0EqLWtciiKax8CNEt
ekD38YFqC7WZmZQi9fxbFW8iUGby9RyP3rKLIBleWspPOTZ6aTnciAwLx2V9PPV3hEJfL+01H02bBRNyQDQSudEBWH4f0JL4TPgn
U7eEBC2OzT/nRYein3u4fYCO1rfiIL2HarZhnQBW0CSiKR1xKpNV4TCKYh6mqSaE2roUL7lonVbzulX2iNASbwN/cZ+d2FnZBNZk
/srLckO87NaczF+rjF9FDW70qlR5qPHro0QavdZwkHV5WHM+gw1l+c7qweaTpISVEuCDzfrUd10rdXA7mQ5OB7ny2b4sDykz7BTY
WLbsHN62UKnXkuSCCgpjTImXMql9+deerBicaWJraeTWM0wxUYb2mjKLom+UKiIKJvq/lDlKa7U5Suve6rjP75TnOQK2cTQGMWFM
MZqsX1pHb1423rgLdBuWfBmfO31y2Mw1iknozpJJlNaMboKnM4xVIUqSW0X0HAZVi0sCSaj2yJtLY388Rsc+EUCTnMyuubgfs/CY
NMo76d545o4BizfJ+5VtGizawERJE/2bcXzq0ws8z49r6HLxbp646R16D2/+mOBrQpW9yXp+wn31FF9soh+1CLC4NsPAXza6xh9G
6IoSyHw6auzZ5FFtNDFc1sGosL8mrmdtNHGWOPn2Kp184+SRwXpcBUWfdtGSR8/UnBF5hhMYXkFhUaqFv4rtUa7WjNFHe8GcKF3q
UV660Erv6WYvw4rB3A+8/mgeBP0Z3yQ1PTyZovWuWzmOF9Tg30fTWYDxkmO+B7mxIynBN92Zz9FsE7shNxZAGvGNIci6Pi4E96AF
y5+pwn+mLlq4W5ZBB1b5YNYCB0jrrgOzi06tLBrD9bn/MvxFTszoF7m3WuapUGumIsKCGHDFOHlR1LebI72SqnNJzb6My/BBi1J7
K8RDlA1XR2wQOh13mKLTMyWaArlWJbgTIGgiGDscpQ2xOPoWoBhyWR3EnvxTiZmB2mLKranXDHnRD1kx1EPDAeTo+OLlDyf99y/P
nr9+31d8smdjzivzySB640Eqw/XClswztM1s5gKcrg7QiyyK1Jghon5BQonkFLO1DqS//4G8LMlLYwKLF0vay0qYmhxMGT2Z0nyY
iUGL6qKEtMfCb3QmuLwGllBrTObT5RXQgaFSXrjZpFjrbrioXWtbH9GUjkE1Obp6Nq667E/KTnjTB2dRsSm1279afsVXQO+M+sE/
op1yFPDoyu6Rg3glRrV8Yt+zfjh5e/7y9ZmSlwcphUa1dIMfYtrElW6IbY7DUIf/0KJkS6SmWNnyQyuB+5py8UcpRwSA72nkQikl
KBoUKEbdk36/M+qo50v3frKEGxZD3F2TS2qDJ8OMyGa+DGUL0p2h7FMNhqeGO0djUNOQieajR2T+a9mIyubM5r5k/I+epHjqYiMC
lscRofEgy4KxZ7tXpJfitiJzCYeL/pSGnhVXkss1ABWiqz495dfrKBn8jb8h5OoNG/ThIK7VlGm80iRNZ73NzfZ+p9ne2Wu2d+H/
rU6xHXGH25PULCdSkFqKThsN+7NhWiwtk4vFpxEhvVaW0vgA5yEFHbMNtbKQsKW6Ioe38C4UYeaKbcTzEKUQCVytFS2vGr7ZFXav
ik7mRcphfEnOwby+N5hWN5GVKLWgOOSvqJuVMCAj0gkKldOztDpKjmPy6G8PIjf2irV4Iq9wcfHda2FOUaw78uPpjRuXOiWZ1vcq
epzPcDWKdURq5fKIyL/CYb9WVc1yqqoRSzBXo1hg5mpuUNkbZhWrjWdJf+TfSiqi1ZN5jqkSHOgkbypVojz+MKFYFThtZ69VImaU
l3FwHI3K0ct+hHNvxhk731jmwDhj9eVSwPcFwRBSgF7mk4kYAT3vd7qTnMyXLYS4DLHaQkhn7Jwy4I57QBe0z1d2ISakn+n0xuXh
rizrlI55JmXAhA5EQNALGv5Dq7vHRclOd8URlDchiv3M8x23nq8U5aCrFbLc+qIctQjJE1UoyKIkoOYUbW2VLIlNy5Z5VmloRkM3
LnKGQ2s3rCGPueFPX0QNR46uzylaBT/5WzVuJ3fqLqI592f8yPLfoM/5Btpasli+h/zeha+g4YcN/usLuMnun7/pH59jpDbbtp8m
6SJg3BsmjvSNO2bHSWIfbnzzcRDdorLXD8e9QRQDwBuQ8mljkk6D+iDyFh+nbjz2w17rycz1UHsFvzAo05iuAnriceUT0kz3hNHF
E0Vj3MsVxg13NgsAFpRQP2fjiFnvXtbfRoMojRR18pNMA91rd2e3T1AsbHCta6/d7D6J8EVeEN00bnsT3/NY+GmjmcwaN7E7g9He
cg16r93ea0FlOXyydM3msDe7hfWBPx349URUgPXiLU28+KPnJ7PAXfRGAbt9gn+o/R7+efLjPEn90aKB8cVZmPaSmTtkjQFLbxgL
n7iBPw4bgBfTpCeNqJ+Moe5OPhyYltWiEWQ9WpN2DmsFAs32dsymTxSrld5uqyUBPtobuaPhE66WauBAcHrNVptNecuwT9yPeXPN
3T1sTdTmd9y84Dj2vWzW+PEE/zSQR6GojVZE82mY9NqjmGaDg9cg92+mzPPd2hTQmifv70AR52PWeGV7Fvz/ExZDcYYX47m9trVp
Ndqf+AiHICp9VHGvDWvc2X3C8bbXBpgmEZrviQdXIgNf3fnzhA9YIkC7o43+ST7qVoZfGnaRpc9nwgo0qGdxhhPK6uzvLVvr9mh7
tJ9jdMvak/gzcL1xPjqfTlINGmRFv9sKLAAU2FIBXPv7+/rYdneKY9uBsZWAn8awkWcgq4bpk5sJdExYyXpAjwFKYriN6EpbydZO
l20N5ET5AwM5HpHY2t7f2dmX9UEYDrUWuHuKDFTkN6LQgre/u9vakS0AyAoNoDO1rAHydFZsYNjZ6eQNBPoUhh2vu5ftLHIkWajf
2d7ZYgNZfzrXkZnsZ/SdWajP0ZrXv5r5yTrbNWYzBvJHpw4YTl6i67DZHEciH9EgiVL43TJs5O1OtpGp26U9dQs9fcrG+1EiHFE/
dctlRazmVTapQRANrzQE7JRI1xO60CSUG0XxtDefzVg8BKJbpohbkiJSN9fV3exvm/Bcp7cFEsGHkSWyIPBniZ9U4v8k/ij2jdxA
jTSaqRRMYINYGGJVAkoklXlwuG/E0c0XIUiiH69x7QYfVVY+9xvTKIyonfr5t6/gd+MtG88DN66/YmEQ1bNsjYN1lnEwbpleXq+u
XK9kPljBwASYCIZE1wGkHA6DmLlXDfwWbV2PCwuv8AAhYpCgoMgRmViQvd5WpIytspAhKXL8mbcnTW8vp9vZ9zIMMuxmwGa5m3GQ
D9nMUO++O1WpuGTv7e0t2XtCuKxe3RRIsrKeFJSqEZA43hv5t0ylx4E7S1hP/nhSQjAF5tmWgPYtOGRlP72MogE7tbr5UoBAm0ZT
w37m9he483oBG6VPrtEz9tANRBr0lku3NEU3XNzAyYHxWdOETdOGYX3Ut0QRhsXVUap6HzUA8xyPpR91vMvSrWQ+hazFxyGcuaAe
2RwB+QjgjNago0YPjY6eaLTJQG6W0ycVtNrw97pLcETw3XmCtIQFbJjSWEpj7/Wg8uDKTzHR9YOkMSXPahlqVtRyRzDyj3LE9l/+
4/9ra2NT8J7b0zwh5kTh63sZn7JAqE+y1j+glcBlsY+cqcV0bYrv2Tw2dsRGSsNkKfGXwmUZ7lkDS8QP/k57Xcl6RxEmu5JolXZU
acU07MlG1YwKA/O6zNsr8N+CXERezTMKDzgI9e9zltkrEdnlx5m8k+Vnmk8bLhYHafzqo46gRAg8Noxi0nHyDVOAkFK7N0Gy8LFY
a44aEpT1xdzZsBEMgo+rQf9AGaqbEUYuwwlJYQLSzlrIWGBk5vNX3mjxQMPZhc6aM8TbggHtV5xiqvG4vANWnnh0bnR/cs1NElKv
rnxMPha7/bTxdJNo6SGai5A+59eZOmcY+7NU1+f8GtU5tdE8HCJm1BzU+NlABtGs0B+m9hP4lrlW4l6z3/ki+jsQH+ej1IZKRSGF
9avZil3L3LfruRpxytJJ5PXsN6/PL+z6MGYgBae+GyQ9O3GnrBHFPqy0crUwodcuSe+jfcyJZ+NiMWN2z0alELBAHNcmGVnV7d80
6NFy402UpFCibSvKbNRJ9X59/voMTa1h3YGB1D5e9XAqUQ/n8qs2oJC0mPrkNKFpmIkCmE/OE64W5DnMIQMB/P81SCdAj5MDLxrO
pzDG5u/nLF6cEx+J4qMgqNmCXXzAm4MGmYZd2tQg7J0aNuAftJ74T7GZZsDCcTp54j9+LACcD8NzJCy9JiDwyTX0duqjRy8Wo4v5
8Thgdl0ZtVgystc6SmHqAwwiaefDsJ2616TFfJLN0KnhOD74l5Qgpzj03jJUK8NAVaTAtyLHXk0MDAuyIIcEdHsSMPz5bPHSq9nJ
7NizRT/+qPYLFjhc1/wkqx7epgczN07YyzCtscA08pBIT2I7f/iD3bLr7ZbSIlTXmoS0V3lsLbTAasKZquZsUki3Qyj+uPPLX+bp
DTnPw04LS3zM5p2XeRKzUcySySld3sH3p41s+LAJD6hDLv9C+40l/Tv5vCcHSjloZROfAjv1qZqM6Y8ofXMH8pID/N5p8UayJZl1
asBxhA7/9mm79SuA0uPbng1/nnCzFoAr0m+xqQ6gxsR5DJvmMfyaZr+SDAHkKuN3wtKXyHvhnFfj6XWay5MNiSnz+IW4S9FQBaH4
ArC1NokTgS9ZUUjKQTHodJeh0ItOF9B2sOstLbSrIhq06HyEP00y5T0DWkPmvCA42I9xOAcHMNhf2RbeQtpQD4smGuLRc0+8VEuY
Z9fzKmk8R3o0QrtT2xHgxR53YbPCnyU9tnf21C6h7OouqY6xzzLt1e5AfsXvOuzHeNvxsZr0DvFuoWfDGR2rMTsjis10wsKcFMUZ
hsVk5Yq7oKJoTrX4FvX+8IdfANG50vZpRj0Gy1YV35yfX49h+Vm8rBw+P6dyT9Se2eCXv/Sa8hbKYYOmHwLlxDuZgzxdrxJjFXm/
5LBYqyLTn6xkHJKKflbUFoiNyFrmBkPgj1caM8j2H9QR1F4gKuLevVoANORNqPu7QBU/VqAlquvtvxMUpH+4DYYRG3GReXYBS9fk
cRKLgl/+8rRJ1qgpkD6gvkk1V6ufk4hSyyvILS57D5buEQ7/00FQGEQwwEHM0yG32HGCgcYD7DPhHTSxzvGh2QhNldEjiv1YqfXY
xgezQMJOm+IZHCUDI0abEOAcjq1DarjGWI/xKFAY7ZBGK4w5kj5qCUoJQlRyVOuKYWFWynAsq1gfpK8TV92uwDdp0PmYAU2BZ4th
45DdEEY6LJB1PHfYkKp2fdvE1D/84baJ3sUAQlBgIJ6owIwDrzbMhS49XLTKblfTleIGRInzf4ndZ9xyqiBdRph3M7T2LO6vNEEq
zc1EHRChNQw4J4N7+7EsUNjJs2Xd4d28gY/MsDthfqn8bBKLmGksQskqdLycgaHW2NAzZ0eYmf1omhiTzNBqS1qGVfmvnCZtqN4D
YAew9Qkc368AiCFbKq3/4uBAkLZS905RojZsCuxEiosoe9GSo4hTGvzaMsTNPWUIRYqgnpuqfVRRniiXKDZ0kzekWkE57MbQkFqi
DJ7lFEIV2XMiUd9qcbkdTnzw9+km1xBw1YEWMt0dswe9feGvV1LL85l1Jd/BmGxgQve6wfzwjsFWiRvXW1QaKDXyKbMTKPFqYMkj
HYN1Ux9tgJTR5j/zx1J3+FS88CIsewyWU2h1LFk1fD9Quys8Cr/zm3OiWjVqdC4bLT4YUR5oVlqKaQ+WxFMN7BeA8UGavOevnrlx
e5avGL6rZcRbGVmGTN/zfKRfWa40bL/Ug9Vj8ofceD3PJTKU1eYW5krX2VMk0bewCs9LpIMsk5uFa45SSEyZBS5L7wCFXo9GpO57
/iwHJOnJ+m4QiGZUm1thxO9wB0xKeFkSDejxC5Eo1aiUiw2lOuiMn1crvA9GuaaPRlGkguNvBb9+ijKE8qaUZAd6J48Z9OqVfD3c
8q4pm3oUCShNZKHm8hdJYgTLnvlq4ymNI5kPTMMwgYF3f3r07uz4Rf/84uji5euzcz04gYS8PoIkjm4Kvnyl9wY+CXO1rGplaFTh
1yc+fJp6h0/xUXQ45pPhP59uYjr8n/wR6D83odrXxhbRIYyyFArkSdqtawsVAJWszkUf1t480EqU/W8WogwTNFLu4cQQDZauKpUV
xJJSO2yLMNbn+HEBhwGYMmpTD58aZwuNTSzSHB/YXE3e7TyyD+UWS+8ASpPDUqHODhQ6hYlj5ArrsfAk7lDhdTrZyjpJrNq7i+Pq
mrhImMmngPpcQNHH2a4i7EB3C1iScuFfBE+hsWXbQwX31089/7q4Ob7nrjE5TH76I5KdCV1DBWycNp9uQhWlO94c6lbJ6wT+IDcd
wA/EIw18kpAoRMx2ZBxclcxxa0+r3bNOgbxzJTeCWjmkNY6leYe6B4EfFCbYJ4sv0+bnGcLIyj78y3/6f9D3FIAATntlmgAt5wRh
LsiBLTxr2kWfxCR1C6cZ3VHdwr/kAgOaEVwJnwZc1i0lIQrpmSKGcs56y4qWneIVylAMV6WMBCxuO92ji49PIuXwMIaTVXuU/Pmf
LXSnoTmEynrAUARUDeMRoI8hxR9UuRCwLRR5sSR6jsohx+MnSDruiAUzdFE2+i5Pg56eKNN49eJOc4aUtZy/USEHWlqved46XV6z
QO1xupmYe6QFwcLXHFp6n2ruOr1i3Cy11yV9irBk5J6r3KcpaFlFnwFsuz7SlAoyrFMKtHWzjSSsVA5osroNr2Q0nU3rYjETe04r
cY0MOt+PRYpzr64oZkllJ5+jh/OU+ePG5rkfXqFr/i/al4gOAaB7A2eIeTj+or29ibhtxhft5FvYjnMW3n3hNcoZvKkbIUUg50FJ
4nN1ewrsDjWNb9wrlj58ghUZjyyzgFjgXfwxblliy0qki1lGoOtLWuQ0SVYXhFF+Sg4jvwU/XNagpOalASknFz4wlRHHwE/SZdMR
z//pLbVabIUUulRkWkuimM657GS5KFKw2Po2mMsN+nXRSwk/pZbl/+VU2IR5JLNxTLPEs1Th2LxnGY4IyPgdlHfyPaH5h7SmXBhC
GYGnY2UzBi7DwmyZ+UwrkXH9yjmennM1xT3qllBKG5UJq5a3nTFjtR2UZ1R2/NA2NLHrPrMsSFv3gs+am6a8ccopZhelKmYbcVjx
k/WejKu41oxxeZuF2dEjd+7txl67tFFgjzJ+U6BoH6CkJR7RqNT+GF8Yl5z86oOj1y2CuB/+j3/69/9WPaHIjSSOKGK7m7fM14+S
Yk+TWOloEq8aimbfbix8WIQsN3vL5pzdmh1WXYTJTe/wKRgnUhwWmcPLPo4921JV4uRdrQokazVPF2faDPhdWmWjq8HKLZWUUpAi
hk0WQwemg+ujpOxYmhumHh4FQeHMrKrqCKIeIIcovRIvNsUAy+ASuF3IMFFhwbXq+c4rb+eS7iu7AhVkoNXabHesdxfHJmJQqq1e
li6nI/iEWK0prkjML8yNfWV7YXlHuTawnJfrLur0kDfTywHlzdQk9QoxwTFoLzo9EUicq5BzNUV4rcSihi/hHqYYjHq9kNXheMnh
UFQOgdCRa0ztbGjIXHU0nLqrOysyPrUvJW9VVwAX0Rf8EjyfO8ugN+ciaURuNqWqg5RVymhv5Gj15/daBOtSAGsl/HcpiLUW/Lvs
BHtp+HDDHPPas0yoLLGvShET6XZZT8UvJoRsdVkaH2YXxC8a2CpZlm6UB4uSBOto/LfzYP77hl+zPIAF/4d/a2mxSGsywquznP9S
q3nneO25tKgKmriC3RaOfCIe/eShagdzq2diw3Lv15+v3ZeSElk1DN8dW536NoY1/Hw9CHggHXtYo+bESi44k0xPbApY4ktxQuSU
TJ4XORGVX4L0yE9ORpzlxH6rZy2JN/pYRh8+jcaD+XCiOX/mV4CFEJ7RTXZrZbg4irk/PkNFrfLDr44G8WGRIOD7eHWBKovkZ8me
qreDnr6uGgheTFlT5ZaKHzjvd221/IATP/DQGRfPm/eoVDpoxj//jBn/vONl/MCTZfyQQ2X8Bc6TgPX3ux689y0gv6DD/VpxAYje
joGUNYQ6ec17v05XVBN624rGsRS6/X/orWC2+X/mzWAO51Xncy1uHlI3a8ySGSNHLmn5nI4Nr7ohlGYR+eWgKmVsrS1lSOmCqPBD
ZIv/uoSqG7V5q+QoGWtvFe9UB75UNPl8p1sJ9CUHW52LWbWAaxofec6XPc6SGU3GwCUG8XOaGLZTlyi7nFF3ezIQH93dsnDMkD8/
e3XS2cNgGZ3uZHPXk87ZVUadDj5I14uXhVAbg3vdMr+mRjTRvUzLajbXE1jTRIZuwQEozhzFXTH3Da67eTQcPOy1d/6as4GfYjpc
tYHD/d2cMMJwfZ6P0uhYUlmpwbV6xtQD3MhWMteQ8kK3mLHydJlXyRxHli7YlzWqg0yM+TGStBpGUXvkqIsmu1COYzexOkvv2dQ4
T8W7Y3aWNuStmi3dvwwMB+HMNkGEgiphoXT5+EHzaJhH+dNyyH6hvgSTNZgoPgsLmKy5MzShcpUWRqxsrdiQ2X6iVGotC4q8t8GU
kWPozGEx+j0sqmdgOJAjlVTS/WHBfzv5JeTC/he+bBdk7oJNZ83q2/Y///PxZ7nxnI9SL54Pr6p7mrxxP8u9MQN2tOS6HTbkZ7k5
ZmESxRW9kO3Qz7i+1eX0DGmEH0whpFsVpTJPmCvKSV+YnJysf+mpYKhRHJRnSI5fvfyCMQShKcX44jCeSRAlCYY6KUiEwHBWCYTc
ahkFl7JIKDwOK3txLR/EmkjZvbdIeYEjeoBI+Y//lyp//PRHkj9qsXdHE11HZ7WcFKyFyBhB7cFqnZXb3vUYN5L7Yl1QrNy35+cv
v1gPP8fc5euHSeo/+0KQY5o8TwoXEsLDzs7s1jYfVURx1TcLulWwD4UIzANWb1Kk6oojT0E9moYGrBzMYRyhlS5m0Bn/sPVK+CxY
bC58E2qpb4EP+APgw07Xmjzd5NUf0EXW/q5XbJ+/LD7ctbzK9te+As28nthLjnbyTc4a+mn5LOee96brHvxy4rrk6JdTq8Zz3nDl
ke9zUaln6PIbMO/b91+QVs1Hd6Rt+UIdfI9PRL4cHWSDxrsqIvjUVaqjbxzbmsRsxIOqpUAdMPxxfxC4mBMzioCH7JcBoSkwS+sv
/+d/errpHj5AOf8Z7q7lgVRINQNNOy95fskvf4WOkSrx05dmnjZw6pmUUzcM4YPuGPyyTmmaJ29K45oJc7f8JCQUdbf5E5D8XMud
3NczSSZzZ89PSLfO6rnJqiXv9U7lqAzW09kAysbT5ayK82cl9Ll45qxxmR661/1Z4A7ZJAo8FpP4+YtGA9Pfhf5oYTUah4rTZplM
PpulWyB1I+GjuzmWsLXytkBp1WGQzPs1b4q/E/y6GFCtKDT+4vnr44vfvjmxEI8On5LMDDtsfGB7KARyrS3ek1jDCXp8SWWMs9IG
oUIhvbbG6HsYKw64mXzhy+PseezaH4pIiHU/9PFxcyMZusDQDeHTST44VMypQkRHLo0+3eS5ep3HlnSP/bi4fflMuPq5UKe4aMW6
U9dXpWr0B7WKP0y8GKHXrhw9ZK1QxNLllGCo8kk1v9a2UH/ODVf5uzt+VXEpNOhrk2h0cWaTMp7boj0Wd+KPhdb6sThqPK4klggZ
4xL82rACQrFPiFa8kC8+p8QAepDW+98LfSXSCmwsyYNoXyjE2wd6Yld8rWcOsY2idAE1CSGfzg6/ZZMAdsCA4e0InItCfiU6O6xc
vkxhClJsDZbMafb7CMZ+3xEvlCmeVxDU3NlMfXY89tHPFz495i9368ZYe1W+ciyU9D2yU3aTq8bRbGZ+gzyKo6k1wjIyfuVblsyi
MIH+0CUCEMy6RVb8SUrRLOPfa6GOhciJz6v7iBc2MQ60k4YeMaEvX3MX7KEpaCWvjMVqhhCIpQfKBWSXI62pb7yBr02BT/JDA2ql
aUWeZPgtIlCW2l25w5YNwOZ4gciAXLe81nWLn6APtlut0gCBtvphMV42gA8QFPlqP54H+fvtehnkdRWQdeGhLjn4YH93coE6am29
AF9EaW6uc5/lwrpY636LJWJ6or86w1N3wwtSqtUUfvM+2Md40dNAXxhxFNiXqFbKPHssW534Z66xMu6PPHgIRWaFBWBxHGGcsfI6
f6qaDV/+/jCikImABeuP3IAKRV8opWWt54u1PkJoBOT+mIEV74UZPGYMUJQmHF6ErToPyAITQi9Sa+LTslg46Kft/8ewn4NhOlbU
qxGmnqPB+jg39++PaHP/XmjmjwjH+IgwBDr33dmrtHURFQR6cLzUPHM61i+glfaSJhRQr1hh2x2MWcAmYWp/At7VbW1VNvqj2C0Y
OprcFSV+gNIXxY1cNhsCcB439EcZJRROkj+KEIQwJ7EMtRZeOWCeWiUrVqe4Y85nmfo8HM9ZkPpjMfVWZaPRFRpP38QYyjbzPiIG
dYWDUuaBQe6rwWEeGsVSg04w9nVCIZhUNycODq/WabUo+jUMhc7EMF5n3X1NYacqmv57pU5rraGJQNVL1GcpgUH/ugWSUJcbvUhI
6mLzqgRlFvuhvFhCh8D8iR6+danjS5delfxcrxSetRykUI+smgz1asHpTfymW/N5MlE24EoIlwYrpH/r25MXpydvezBDk/QIn3pn
/xPKquif+1ABAA==
"""


def _decode_new():
    data = gzip.decompress(base64.b64decode("".join(NEW_B64.split())))
    if hashlib.sha256(data).hexdigest() != NEW_SHA:
        raise RuntimeError("sonde_page.py Payload-Pruefsumme stimmt nicht")
    return data


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def plan(cur_bytes, new_bytes):
    """-> 0 (bereits aktuell) oder 1 (anwenden). Fremdanker -> ValueError."""
    h = _sha(cur_bytes)
    if h == NEW_SHA or cur_bytes == new_bytes:
        txt = cur_bytes.decode("utf-8", errors="replace")
        for need in ("def match_launch_site(", "def next_launch_window(", "sonde_launch_sites", "spSitesTbl", "/api/sonde/ui"):
            if need not in txt:
                raise ValueError("sonde_page.py: Zielstand unvollstaendig (%s fehlt)" % need)
        return 0
    if h == BASE_SHA:
        return 1
    txt = cur_bytes.decode("utf-8", errors="replace")
    if MARK in txt:
        raise ValueError("sonde_page.py: anderer Stand mit Markierung %s (SHA %s)" % (MARK, h[:16]))
    raise ValueError("sonde_page.py: unbekannter Ausgangsstand (SHA %s, erwartet %s)" % (h[:16], BASE_SHA[:16]))


def _read_port(app_dir):
    try:
        cfg = open(os.path.join(app_dir, "config.py"), encoding="utf-8").read()
        m = re.search(r"^PORT\s*=\s*(\d+)", cfg, re.M)
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return 5000


def _fmg_ids():
    try:
        p = pwd.getpwnam("fmg")
        return p.pw_uid, p.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data_bytes, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".sonde-startplaetze-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _clean_journal(txt):
    out = []
    for ln in (txt or "").splitlines():
        ln = re.sub(r"(?i)(password|passwort|token|secret|api[_-]?key)\s*[=:]\s*\S+", r"\1=[entfernt]", ln)
        out.append(ln[:300])
    return "\n".join(out[-10:])


def _journal_tail(service, since_ts, lines=10):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(["journalctl", "-u", service, "--since", since_str, "-n", str(lines), "--no-pager"],
                           capture_output=True, text=True, timeout=10)
        return _clean_journal(r.stdout)
    except Exception:
        return ""


def _journal_tracebacks(service, since_ts):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(["journalctl", "-u", service, "--since", since_str, "--no-pager"],
                           capture_output=True, text=True, timeout=10)
        return sum(1 for ln in (r.stdout or "").splitlines() if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


ENDPOINTS = ["/", "/sonde", "/funk", "/api/sonde/full", "/api/sonde/tbeam_history"]


def _wait_and_verify(port):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            if (st_r.stdout or "").strip() in ("failed",):
                return False, "Dienst %s failed" % SERVICE_NAME, {}
        except Exception:
            pass
        try:
            code, body = _http_get(base + "/sonde", timeout=5)
            if code == 200 and 'id="sbLoading"' not in body:
                boot_ok = True
                break
        except Exception:
            pass
        time.sleep(1.5)
    if not boot_ok:
        return False, "Dashboard-Boot-Timeout auf Port %d" % port, {}
    results = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=15)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/sonde":
                if "spSitesTbl" not in body or "Alle Startpl" not in body or 'id="spLaunchChips"' not in body:
                    return False, "/sonde ohne Startplatz-Datenbank", results
            if ep == "/api/sonde/full":
                try:
                    j = json.loads(body)
                except Exception:
                    return False, "/api/sonde/full kein JSON", results
                if not isinstance(j, dict) or not j.get("ok") or "launch_sites" not in j:
                    return False, "/api/sonde/full ohne launch_sites", results
                if "stations" not in (j.get("launch") or {}) or "stations_list" not in (j.get("launch") or {}):
                    return False, "/api/sonde/full ohne launch.stations/stations_list", results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    return True, "OK", results


def _rollback(backup_dir, target):
    try:
        bpath = os.path.join(backup_dir, "sonde_page.py")
        if os.path.isfile(bpath):
            st = os.stat(bpath)
            shutil.copy2(bpath, target)
            os.chmod(target, st.st_mode & 0o777)
    except Exception as exc:
        print("Rollback-Warnung sonde_page.py: %s" % exc, file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=False)
        except Exception:
            pass


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        target = os.path.join(app_dir, "sonde_page.py")
        if not os.path.isfile(target):
            print("FEHLER: Datei fehlt: %s (erst sonde-page-v1 einspielen)" % target, file=sys.stderr)
            return 2
        try:
            new_bytes = _decode_new()
            cur = open(target, "rb").read()
            ch = plan(cur, new_bytes)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2
        port = _read_port(app_dir)
        if ch == 0:
            print("OK %s: port=%d, changes=sonde_page:0 (bereits aktuell)" % (PATCH_ID, port))
            return 0
        try:
            with tempfile.TemporaryDirectory(prefix="sp-chk-") as td:
                p = os.path.join(td, "sonde_page.py")
                open(p, "wb").write(new_bytes)
                r = subprocess.run([sys.executable, "-m", "py_compile", p], capture_output=True, text=True)
                if r.returncode != 0:
                    print("ABBRUCH (py_compile sonde_page.py): %s" % r.stderr.strip(), file=sys.stderr)
                    return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1
        ts_lbl = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_lbl))
        try:
            os.makedirs(backup_dir, exist_ok=True)
            st = os.stat(target)
            mode = st.st_mode & 0o777
            shutil.copy2(target, os.path.join(backup_dir, "sonde_page.py"))
        except Exception as exc:
            print("ABBRUCH (Backup): %s" % exc, file=sys.stderr)
            return 1
        since_ts = time.time() - 1
        try:
            fu, fg = _fmg_ids()
            uid = st.st_uid if st.st_uid != 0 or fu is None else fu
            gid = st.st_gid if st.st_gid != 0 or fg is None else fg
            _atomic_write(target, new_bytes, mode=mode, uid=uid, gid=gid)
            if _sha(open(target, "rb").read()) != NEW_SHA:
                raise RuntimeError("geschriebene Datei weicht vom Zielstand ab")
            if not SKIP_SYSTEMD:
                subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=True)
                ok, reason, http_res = _wait_and_verify(port)
                tb = _journal_tracebacks(SERVICE_NAME, since_ts)
                if ok and tb > 0:
                    ok, reason = False, "tb=%d im Journal" % tb
                if not ok:
                    tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                    print("ROLLBACK (%s) aus %s ..." % (reason, backup_dir), file=sys.stderr)
                    if tail:
                        print(tail, file=sys.stderr)
                    _rollback(backup_dir, target)
                    return 1
                try:
                    st_active = (subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5).stdout or "").strip()
                except Exception:
                    st_active = "?"
                http_s = "/".join("%s:%d" % (k, v) for k, v in http_res.items())
                print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=%d, changes=sonde_page:1, backup=%s" % (
                    PATCH_ID, port, SERVICE_NAME, st_active, http_s, tb, backup_dir))
            else:
                print("OK %s: port=%d, systemd=skipped, changes=sonde_page:1, backup=%s" % (PATCH_ID, port, backup_dir))
            return 0
        except Exception as exc:
            tail = _journal_tail(SERVICE_NAME, since_ts, lines=10) if not SKIP_SYSTEMD else ""
            print("ROLLBACK (%s: %s) aus %s ..." % (type(exc).__name__, exc, backup_dir), file=sys.stderr)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, target)
            return 1
    except Exception as exc:
        print("FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
