#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-drohnen-ble-rid-v1.py
Ergaenzt Bluetooth Remote-ID (0xFFFA, ASTM F3411 / OpenDroneID) auf BND-Prepper:
- ble_rid.py (neu): Reiner Python-Stdlib-BLE-Scanner (AF_BLUETOOTH / BTPROTO_HCI),
  passives Scannen fuer BT4 Legacy (Subevent 0x02) und BT5 Extended / Long Range
  (Subevent 0x0D), koexistiert mit bluetoothd (Status 0x0C akzeptiert), fail-safe.
- alfa_scanner.py: Startet BleRidScanner im Daemon-Thread, leitet 0xFFFA-Frames an
  DroneEngine weiter und meldet ble-Status in status.json (und drohnen.ble).
- alfa_drohnen.py: Verarbeitet BLE-Remote-ID-Frames inkl. BT4-Split-Packet-Korrelation
  (BasicID + Location ueber MAC), kanal="BLE", quelle="BLE", stats.ble_rid_frames.
  WiFi-Remote-ID (FA:0B:BC, 50:6F:9A, 26:37:12) bleibt unveraendert.
- drohnen_page.py: Zeigt BLE-Remote-ID-Status kompakt in der Sensor-Statuszeile und
  BLE/WLAN-Quelle bei Live-Kontakten (iPhone-sicher ab 375 px, nie Lage-relevant).
- Fremdanker je Datei (rc 2), Backup, py_compile, Neustart prepper-alfa + prepper-dashboard,
  90-s-Healthcheck (inkl. sysBoot-Ladehinweis), tb=0, automatischer Rollback inkl.
  Entfernen neu angelegter Dateien, idempotent.
"""

import base64
import datetime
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
import zlib

PATCH_ID = "drohnen-ble-rid-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
ALFA_SERVICE = os.environ.get("PREPPER_ALFA_SERVICE", "prepper-alfa")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

# (Datei, Basis-SHA256 oder None fuer Neuanlage, Ziel-SHA256)
FILES = [('ble_rid.py', None, 'a313f5e6234a555a33f6f4261e56166cc0e289773012ed48dcbd06aa3bb5bfcb'), ('alfa_scanner.py', 'f14a6b62905306d09d0d8a95c9cbd41166764d1fcdc992f47c30562206460c93', 'f7ace83200a733ed62fa4455237e43ef6551c52a1747f8b66f5ca7c384f8e7f8'), ('alfa_drohnen.py', '3109e7ff37b205f9fea26769892dca3b3ca05b5cf31f3ca1ec26cbede11ce1cd', '456b80e56fac62bbbfc92f76703cea1e5eed85262011b65bf3dc69a9e8434f1f'), ('drohnen_page.py', '8ea8133fde44598078a4a97fdb17caed6ed01c35ec37e8951872c874bae5b0d5', 'be1170608f070589cd671a8bbcd57ead34f048d3edcb9f8b3324562feb7ab104')]

BLOBS = {
    'ble_rid.py': (
        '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'
        'D6Lkj6yHz9Es0fgfzUWxNA=='
    ),
    'alfa_scanner.py': (
        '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'
    ),
    'alfa_drohnen.py': (
        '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'
    ),
    'drohnen_page.py': (
        'eNrsvdtuI8mSIPiur/CKRFWSXSRF6pIX6lIjpZSVOqnM1Eiqqp5S5RJBhlOMUjCCFRHUJXUE9L7s6zw00L3ADDA7wEED8wM9jUVj'
        'Hqb+5PzA7iesmfkl3COcF2XV6ekdzDmoFMMv5u7m5uZm5ubmT9hwGl81f86aa+21Z521tfbKky9Wp1m62g/jVR5fs8ldPkri9ZUn'
        'rPlXTTZIgjC+7LJpPmy+wJQVz/OCNBnFPO5N/Evemtyxmh8N/WaWT4d8vb6ychhe8jjLfR4H8Ctjp/CDpwCmyaZxwPZOjppvwmiY'
        'jZNgGkF/eMqCkLMzHuacrUrgLODZyknKJxOeNg/8bNRP/DTIWG3//UFTpjfYWz8ajFI+zUf11srKd+OhD51dYazJznI/n2bNt8lk'
        '+ImHERed7I2TGGvFftRg+yevG+x0712DnYTNb0/OmnvxFQL1r/LwmrMD0ZE6gdtsXo2bb/0Uelj7MUnGrLPe7Lyos3GYsyi58iM+'
        'ZsfcH0Y8Z7XVKyy4mvJsNRJpq39VbwAcJsvG0IXBiEcxlAVE5eFADbuZQ1+z1ftPD6v3t/Df3UNrEl/WG+zDcBiFMW+e+oGfwr9Z'
        'Dl0lkJvt1Q78t9luN8fNU0AzhyH2w4x9mrJOmx3DWJpyLDjSKMmb7/wURgqtYya7zlqIrjSfAGnksqPr7ea7MG41j6Gl5hnHuoii'
        '99Moap4NRtP8E6u1W+0Gg3+ge2eTJBkWU3xw1txvvuFRCDMd3/AwIyQehvFV5E8mfT/lol/nfp9HODmfppmffwrjYQIEVa+Uztj3'
        'STr0oe0nf93cSwej8Jr504wpSrzGXAEpAqL8xOM8nY5bQZ9miAZEkxc3T/kk8oFkT+Df1ROAwVfPohDoEwZxeDtJ0py9fXfMvmJ/'
        'OPvwntWwD4CdN3vNtc1nQHdTDuvnsk4Qs+QGyBZaC3mUw/xDhz9BHxKewdzGLIYpZvscF0IeXkKtlZX305Sd0PpqAsJjmMmgH/aj'
        'MMlH/AoIDwaQsTBmeXq3ym8HfJI32E2YDnMWQ0sEEHqc8bi18pYDNTB+C2SAq+XVwfuswa4o8Vs+4uE4DqFggx0DOppiadVW66wf'
        '8bCfwyT1OYxllOYtXNArwxRIutcbTvNpyns9Fo4JE34cJ0ieSZytrMi0wM9hPGOuvkewNqOwrz/H/kD/zscR8zPWwx8q8ecsidXv'
        'sZ+P1O8kU7+yXyLo7rr+nPYnaTLgWVHgTv+knlDvb8dRK/Nv8b8pLKJMjQFmw59w6gYU6YlPUeVTEnMkOVX0R/g+gu+Vle8PT8+O'
        'YP53mGfwNm/lzYd3h73jvXPI2HjZ2tx8/qK9JhOpdKfT6mxuttfWReLe8XnvHZZd77RerPz44cO73rsjKrcuv/b+Gr9erMCP3vHR'
        '94e9g9MP7w/PMLG9crx3dt47Ozx8j+V6lPii3V7ZPzw9PnrfO/8RElSXa97hNE0mfHWfp8AnPGDDKwEfsl7mD3lvGCV+Xruud4lu'
        'gbrED/xfOGTXDJjFewDEkhR+hsi74wGvXQMbSZKoXhTG/6UcaCSm8jp9CD1RbayUCg6xCZzoVpgBh4CZrQ3rjEcZL2AIWof1h3+A'
        '2rorrtbMEYXxX3I8Mk008vgeXvvAUXqDJEkDYEewhqMkrrPmLjUvasKiK7HTrsFPiYkCx5gCY4EtlP3AcePJ8jS8ytk1T294OgQm'
        'gCuXNhUf8G/ONDRal9tNOSeJRQ7gCaoZiIKi8qsyttc+zJaq5fczgF9n26zDm8+ARQQiKVFJ86sDQ2G15ksYJdvewS7Av/SFgGBL'
        'VRkJ/kuf9TkAZcI58DKJ/GGSArH1+rQMenlWy7MeIK6L2KM5wA81Ba+pcAjYZUdnH5rfnb9qsgT2ArlNsx+Bb8JGO57wiGX+FIAK'
        'JmytNT0NFh1mgHjZNmLX8+otnL9JrW6SKmIjc9Kj9+e/+VvPLJq1QIzKbsJ8VPN+9EpEHOTQnOLMLf0DuVyYJQInteyi2+x8ZF8z'
        '7+t2u9tue0VXcDl+DsS6VQd6GeQtsY1XicmGnLdS3IlhWYryO7oJ/Ac5c2uaDwr4UTIQ1UAekQVqmhEWxfJPvagfMSSgAfQk9se8'
        'VqcJeHf4o1cmJCwEszJEiDXvy6D15bj15b9jX77pfvmu++UZ8+qALQFyOS4AwMxJxzmsX3TX1z5K6hwk48k0R/Y1AJkjznvZyAfB'
        'opYmN10Qggd5hUQPb0EcZZewbYNQwa78OIGNHX8qmQSIkA9GMXALhuIISA8k6ErJCLbDa6O5POkFfTfBTvw74BABoO7emjKPxgPC'
        'k9dl0M3WJc9rRZrArdeoVAFiLVXAFHfxSdgDjmUWlyl1R8EkLheElHLB/G5itQ6f7qZBBwGRzSwrU9zFM9BjfKu4THEXByaR+nmS'
        '9kILGWbyLIyAmF5Fikqsu4uXUaMSZxUf9AAx3FVH5szAGTDWIMzy3tjCW5Fabm/s3/b8qFxeJ5aL+0HW74F2FMIWGoPWM0As4F6M'
        '22dNA3AUq9crhJD6g6seypwWPRSpdeRaMzIy4s+0QZK84l189BxDS7MsLI+M0ozOPOhfA1rCAx+ZFDbUCqbjSVaTy68BWkWa9674'
        'XbaDu1qDgSqNMrmfDcJQJmV84hMBZTs1r+E1mNeFocP+ANo68DHS1b2KICYF9ZZkObof9daI35KmnteWFHaAfwh+BrJIOLwr+Au2'
        'UWJmlsxDChQIREmfiW5QDYZqS8YO9kHRBx0NNUH45MT5QIkFyOw0GeEGEQObyrJ8xpYLGOHIwJALFwu0aEfRs96KW1ECopS9JYN2'
        'XhOQ6uyLHfZsw7k9FyKImNMId6c53L3alARENI316yQBofrUQjig9PbkpIjeNKiVJSdIdE+KowAr4z0i7VpB4IVEFMGqLWYICoNa'
        'pYuxDDeelCTSYQh6bpobkukqCbAoyZ6g7YAX1hxSt/U8JVPc9C8+Vict9W/UQkD6z4we0mTBkqtITIZMD9UbNAC3VC9bJB0FlYHg'
        'tsEAcbBJ8ng6Ri5MIC66a+12+2MJRrU11MeJsKtSDfCgPIyn3MqoCOaTXBAlMXFbeKqI6rosMiO7LBBz73KCImZJ10BVwy4KmG/5'
        'kwlsvrX7Sqc9QAjyVkBLNS/PPKIR3RFIUAvIWVwK3VCrIoTPAOOCIzY91E2GepxaW3SVJ9aO2sty5WHPgfIuRGMObQelhPI2oLJH'
        'PLwc5T3/MnKPRO+RrsbUVumqKDeUQtNVlcSuYnZRpczqI+aDyDejoWzCedC7Go9mdLLIL1d/WJIRyQUov4AYFVPicQqMRbPKYtNo'
        'wOocRNNAcqwucUigdGJpxK+wlOZXKP6GoDnQHhLjHiIthewqiTNAMgAXXOm7owbanomTSUufPx26txLcRbAZYt1F6oV3LYD34tT7'
        'CGVwcgKBKyOHyLtt1XMIK6o+7QDBPJnGBKQkb7XYEEpluQUlKb1Bi60EBljCkkBQci+BgJ1NbrTB7G3WbFDmZyPAO7VXg5SLbmeN'
        'FNI//80/ePAXk5rPuh/reiMe+XW2u8PW2oKs4dsEiq0JDkggndJIUHTjiTR/v0VuGcYkT5SsMOWtxuKvQVUOZ0FF2C6r5hdGBeyl'
        'ZWmySyRxtcTcjlR6MbsLun1lw3QVkR1QFs1CrcaliNuNKUsEDpm5smUD4Bv/bpIApWfQ+2ksOoGTSxWtksC7e5Wi2XRc69D2PRG2'
        'cewKssALTwzJZH4oQ2EGDcTIsGQIm8GU8UCp1DL9mmcjaU2SiYWARqkxyfeC5ZjlvclEuqwNa86g8K5ggQ+Sg6LQo0kdVmsf5iYf'
        '0Y6NEtE4zElpIktyuyrnHSNrzBkImBMyLaCBUZ4SCQ5Kpyl4xmIfqLBazKcglXKQzDmIinU3A5VUK3uFZIGfSdaaKEtwxFWfF4pu'
        'MBoYBqhVtU6DgZ5Z22y3G8Q7aZwmhwS2iSQjThBAkI5jDlzcw+a6yGFUh4DnfIOa/k6awKRNU6VaoSUIdqmdjZbBv62RyVZasDP0'
        'hv4AZPM7o8XT5MYuOU1JMYhb/JYPQDmoVXfhs8Pjw1fnrJh76Ibk3PQL2C9IrbSAxV88wwT9HHBBtgpUCNEIAeRSBW7YGrCyZET6'
        'J4KylX7CsNTkG0xr6U7g1e2qYagOojZKIA1L23MAen364Z3jMO/D6cHhKdv/dwZu2MHh2St2fPTu6Jx941VlGiSJRklYqTvpqyKC'
        'iA2/XhJAdqTggQwoRQYEU9oa8nwwgg7V6oaCATtKFDkoZRAlGa8tLzCJ9Q281eiatboLbNAS10IR+6NhcsU17vNACUacDifxl5KP'
        'xNHmFeiaEc9Br2Ovo+llNgGCJXFJHJSuCknpL7XIrZ0uTqVEVIzPVv1SPBNoLwb0v5jA/0xM4Ic3h6eHJgfYcS98QNn8dZ+gpUGv'
        'XjxAqLv0fdREKtBdZGakz+AloDyUuQlSWP135hnG2SOQAjcsUEswjnwK679gGeS9kCuvBvgb+1N2ePT+8L1mHMoPIYChDK4iYR/a'
        '5zGIzzxtmh4Pfym2QSwZiJHMhX0/vmJxKHo9BO2Ox97vwlNUK98VB7HKC+X9dDzmqbeA48gxFAxlcyFDUQzCOznd+/bdHvs5gZ74'
        'UY/Y1A97x159AWfxDoCRnB+yRy0msXjqVSpMxiBfVZcJLiIgbpLR2Q5ImDMXjGCoQ0/RzpP7OH2AeRJeMrk3B+/lSrOm+LPWEPqD'
        'QJrbcIptv+ajCMi6z0H2PJYuPV12j8yxBhXrrV4PDxd7vQdlC+e0Uxba59U4qqmPWYd76Sc+vRRbNCMpn7Nvk+Qy4s1DYPyj5tt3'
        'x8211hrZxUO5Y6ttWjpzsa/UUaB7tekVoPqy0FwhNhSp3tu1zMMxO6c4YhNahEGoeZgD5e1UJrTJ7gW8B89hV7DBzzUvkJKUoH7q'
        'ffvd4fH50beeVPMMCIYmJd1PvL39Hw6PXr357v23RQcCmOpeROcRO+zCoqly/2uq+/XSdjT00HEg9adjVrNcBepAQVavnpbMOU8b'
        '7Omf/+Zvn9YfyIOvWrgw2hRFK62f302qDd1NnhLiqNIDiIofpFDQPDqolDYEBrNWpSV0EWQHIZrHP1WAFCLE03plPkq5Zful7OUY'
        '+vnOv22xN7/+44hXW1CCibMBM3MW/OqIsLXTs7MjZ2Mox8xqS+XNaCrYx8GQZyQjz8i3JC1dAW+4f/qHvadVoFXB6qmk3Kfot+aY'
        'DskIACKsFyRQuTIsCv1o0/rtGJe64RtX836KvdbPCejZxWKAzaHwFCAptHRaYS82ZZki2qkYnIT4uhAAWbIKAB/eG12AJVNdoE+3'
        'v8HRXPM0Axa/43VabY/RqWgYX+54352/br7wvtl92ijVAk6N7oNxtuON8nzSXV29ublpwRqIL8OsFfN8FUqsAh/2ynU9xrYPksF0'
        'DB3frUwH/ruNu8TuvYlf4of1h+1VynLXQsynIW1Vu/dqnqCKmV6q+ZQqnuV3wGzDYEeYpejT290+hkmk37vbgyRK0t3hcG3txYvh'
        'cHtVfG/fhEE+2l3fXhU/tleNKqvi79P5DZIKoRo8ApotNdhuBxtGg4AMyO20Otur4uf2qlFp2SbntLe2Ntjc5JX22o9oT0zGCfop'
        'jf30qoxyT/wRc3wSCgdyVjO80t2TrOpl2OZ3abT7RA4EuqaSnHSBnUH7KA5S2bCz3XuxWrqtZ8OHxr1Ye/KjcEPttjrDB0RGUW97'
        'VQBz9Q7yXKP+uGJKz5ZRuryADSO5M8thqJ5IxmJzBMuAXi9XIEYyowJagSsV+m7Rxun6QhJWSeYm3tNCz+s4qF1U1dj5JGPNZZU3'
        'PBUyXe0p+1r29Wv2tP50FreYRUxqIc6mp8U0ZZJUQVHtpUhoERkRKRlbijpfKMmUZImnmTCswXRIILj/xHEsYNHkxDhub7CJeaD+'
        '0SRkCbOsQwCIQhb8aK9H1bCzKv4PZI/yib5xrFx3lce+Qx2siZ62+KcsTbRbbYfvge6oOusfeveyzYunMN6nH+tyKotUPy9SZdvE'
        'I/4lyX34VBsdLdn6kQRfbHXzCV7VFFsbXkmaUwrKAYVnIOADpe/CLmV8za0FyAzzacDfgXawm3KoEF7z8+TbFNTlYHvVyp6DLoBk'
        'Lcin7KmQyozprpc4+pwxry4x6PmrtUoVkthE3ddJFHDYZ2nafuCXdJuIq2msV1ZP2BALqPDEkUupwTr1/5HLCdSsG7zAI3aJScVr'
        'pVJhkvdQLiMVFzU/kL8nWmOrKHZ/NBQmWUzqQUUZVBWUyiPLQPdLBaSWIvNJ/SgKgLpRNbFWZ81eu/X5NQzKFBIPzjCoSQ/uSZ5X'
        '35JvTY4gcVkvy7pV0DClcqaqxDKv6fNwDOvAH09A5oXKJdlcQMTmKXN7tSj+iOG5NtTP5cczNtz6crO7OnN6HUt4Va5hr15StTT/'
        'R4Vn1dB4mLeNytGuKWcpJ1GtRhIIdKXHpOVM2kuqco9R3QpFTVCvONlqCkOfpGBjbGJcP8VPZ5j38HBjWfseerBeJ1GkL8XGdL2w'
        'Kd2QhF3PPB1BH6XCYDXDsJfcSObivKkB2cYFibnXHL780SAN4apJ5xdqdFbmQp8HKHPhCWzxoOdbnkpFn13Fe3K6qai8glcmDMNl'
        'GmqW3KOl9TZEA3G+s/Y4kjMg33vJlfK3ABLnaZqgQ4bq5tAPIx54Dxp+cWJL13fRpJdPsxqsrV4QGnePLM+145AP0ZsWicO/yqdo'
        'n4/1PV9xQbgprjEztKiy9zz/dMPTq0/TyzQczvBcU7c0peVf9IcOvOgKZJAPy+PGtBaWA9q+Brwl6Z3q+aLzJ3m7GbUm2mlLZzjq'
        'k5iABClvFDBP3HvGXxKK8bP1c2Zu6co9pnS5AqeIzhfsdEVEXUVC5SsBSU5XONrlWxEpz2D4jpxxCHtrfOmqQ3cT8N6enZ5O41jU'
        'EDRUvn8ROGBZyESXVvO7VPZTkozRPfdC3SltMHWf9GO5K34QTrPeFTqiblY6OoARc6TtC2Wla2hzWxlS5IOUoteCZ15u0LeD81HK'
        'feTRRG39jZ5OWFnp7W/0zo+OD88A+Ku3KMyZ+a3jZHBVqxulTk4/vMLrSB7e5UEeo1yfqB4R9mAURkFPYrtWvW8gjp9ueIzxBFLg'
        'wTGw1gy9ntDoznMuL+I3D5KbmK4/xQmslMjn02HeYpMEXTxYCp/jnPU5BjLAOshgUubPukmFQ7NGIS0Mtif7xH1FznnBAIu3ZG/m'
        '1aKLkCrN7sMFtF9xLqw09ribBXoeYA4ntQnh3/JA+YGwDEyJvQmR0C5T3Nn86RA2rIzw2IBfGEQBr66zH5NxP+QsCjlukeKu+gwc'
        't278cPF9FbwtIjsrjlkMfriAPZ8JCnFxUox5cckhA/XB8ugaDNXYTB5X9sk9ORMxJdxDwSudzF4bXfRV7cPCv9poqsAQGR80rztd'
        'gaiDBMS2SHqHIBoxTEAAncKJyMvHtTPXS1VwznDzn7WR1R3FLzyxlIQHrk21ZinFEbGURaVmoTFo2P4lp0JeeWWKRakxamO95c06'
        'gc5sdDxigHjpVrnRy947MbYsCv4lRkcKk7ETm1sv7K9uYvacfjClzVyA/v0QMGNd2af8Sw98Qv5Xd5n0g/CBd5CkIaPZ2GBwPUzI'
        's1hFlmidoMpQdcu6mNw1JFIBe80mYLIJmARRReL0Y8Mx0gB9PQzgB4ffv//u+NhZFPbTZYuG8ZIlkdHF/KaXQTnUnqpCElkN0T2i'
        'NwwyR75NEO6NhLBolat4tChkF5v8Of2qQRdhXe3YGwggNb3MdmoEuFFvMFTJdrz+hgiK08QyHu4XfCwHhWoNDLbkoDJ7O7C2hcI9'
        'AbSlLOJ8Umu31jaNOw752lK8AsrZK8Dib5RrUX5JxNcsQEslrLa9w9bYKf9lNWsAwWegkTaHv/5pFF7WW171zvnao1xcSsqN6niR'
        'ojrbxRNlzGVD0JEv0QcGfcFnucGgdNY72fv2sPfqDGOV4GbXT4K7+zFMaxh321t90BkvyQrafdIedp6v+Vt0Ntd9wtf4i2F7a5jE'
        'eXMI8kB014XFnPNxcxo2cNVFvCkSGmf8MuF4mec06Sd50sj8OGui7+Nwi7AqbmV1O62Nh5VWkDZvUn8CXbht0rlmt9N50Z7cbqk+'
        'gSySJ1sTP6AwVy8mt6wD2WwNfm31k9tmFn7CjH6SwkptQgoAHfhpcG+M5dpPa80mpjaedAD+2vP6lqjQ7QCsLAEVnj3p8LWX632Z'
        '0RRSebezBu2o1ulDdAxayvNkLJKc/dgaQykxpPZWAjrPMEpuaLDdPiyUq+YNFJWdZaM1PQmszXBshGkAyrudlI/F543A3LPNtpqW'
        '4YuhPxxsBWGGvsBdUEdut/wovIybIUxF1hXaw9bP0ywPh3dNvAOJxpBs4g94s8/zG5CYty6hS9Qk1BYdxH/M/ouJyvjkXqKtrdCU'
        'JxMTh+vrG53NTTV5LyFD1k2Tm3url6XGZB9YZ2PiHEGBjtZLwIcAenWtYYYx0dYsBCD4zcmtrHYvsfdyw1/vvzBhv1jTwK9VqWFn'
        'uDl8ac9AWw6r7weXvNwJkgs10QCBMEGsJl29fPnSmuTW8xeuaa5S6cbzzc1nL+es1EE/2OQd0b3kSk5YU2aKE3dV9MUzPvQHchX6'
        'aVwqzP3+evuFJrWAtzeei8KwJ5bLDjfgf7rswN/0NyXVYOCxUmn/xebm8LnmLS+DzeFQlEZvmlLh9Rf9YKi78TwI1oeyz+Mp8MWF'
        'k/kkSN8Bh5Hcpd3+cktyoI31dmVeiplykLWF9D7G5tMLuzsKAxCHtiZJFtKWpo6VHlb+zZgHoc9qBYsD8pnc1u9lx2Rv1jcg8eFB'
        'JLKWNC7Qkk2TqOnneRr2pwhb01sMmtwXQq/34xxwYlbygRTT+2qXiwoWNw/jEbBoE8gkmUwnimXQUp2UAbq2iFnYq0DOw4kDmlpX'
        '6Vx28dk8TnJvZFs2l2292NBLv5/HnzNOtTQrBKVYwabcvSpEWmYuW4NpmkFbdNUOxpbz27wZ8EGSUqw3mvitz2F9MLLuCGm2tMae'
        'tf3NoR7hy/XB5jDQNVqTNLTxsf7spd/ZskG0115sDPSaHqoFLeurVk0oVKEoFfhlBtR/2Rl0Bi6mIss7oD4fdoJO4OpGFxCGakdw'
        'nwBphPldt7WpEA3qVNOPMAKEHDbFPrqzVlqZdsoyyVKcRGLJwsOgw9c3zWZbxhqnzcTMbA7yNHrs4nCQ/zNFEwIsC+PJNL9AuXEn'
        '9eNL/vEewXY7rMOkRKblgQ6yqi1/gMBtLi0g5v1ISHVa7LntkhgHJN6/CvOmTgfNLYkixGKeTAejLUMMBEb9sEJ6ogRpcvCCTiJ/'
        'kvGu+lFZ0Eavnz1DBmuBZPmoYX8H97TWCIXdiA9zPc2AL/a8mGUl/1U2CRhajlFbJAxA9UzpzxaxSh1z7WsGh6iIDjcjmPEmcT0g'
        'V2xJTEYYD4gW7tVASCpbNAy7bhcty02yTd3bFdsKPyphTZEV1h2BKjmXVOcz7RmE/EwuuKKdMc/9heIlVVtzcV9LclLC6waiiT0z'
        'm/EH+TKtOPotRaGRf2/uudOwCYpyQoNunL1+B7+bp/xyGvlp4x0HnbOhs635fmZ0WpIHklOTKEvSF3Az0WjEL5eXvCtUZbfiYh9B'
        'krsFYEHYKOZKCedlhUduwlKWMFMhkkGR0gIag2AVgRiF2qpUX/+A2muKCbXhNB7gllir369400zEYBzk3tYKKH3s6P0RRgK9CeMg'
        'uQFN+OC0h0m9HvvjH9n9gyiEpynoPqbjhTaKKKEfRZGxj9aoeIq3+NA/Jzv273iqkyahiNerEyIQ/OwigsmaaQKySMdDRLyAcc+A'
        'xKBuF03U4qB00FWN5FmXXXxsYDAYunqOFSn0syyLZpJUlR5Th8QXkwPFXqGzRNGDFYU+DMJay+p4gCeNEMIRqZbh7SEC8g3zPNZl'
        'MqKgDg64+tXqZcP7yh9Ptrx6kbpNqVFuJe5S4iUmloB4lPPLNLErPKXkJ+svIXVr5cHoLx27v7IDeGLvw2GNPFRlp2Gayf9UfNZ1'
        'yFPE2BYUJ7TghZb303GfpxSXsyEi/agUALwlAH8RZq9FfFQMrwmgjYSkXgUOVd6hfbYUkPOrr1iRrINyVqurEIg+xtdovmxjRRWO'
        'k34nlAGbs/wS8ThtPA3HOQwEI6tOoaMNBkKkwtO1iaViKHLc1/ViRBQmUaErLnBzXVeJIpgmyA4J3nAcAOQd5sVUyqsD6cStPHkd'
        '3vKghh0AMpLkRYggOagW1+vGqLG3UA/o72vmMbwTjClYM6sMUFzdeZ/c1MIsUaP7An9XBpCnd+KQGjuNMWRifsPw7hZV3ZIxUOHj'
        'vf9ehM/ABVMzcCE7jsVbWRQClbYbnZeyqoomAaM9xkNhLnyTqIYX8ObBoddg97hQMSxwtxQSuMFGyTTtemvNILwM8bgd5ANQcc2U'
        'DJQAEBp1inBxYO8Of1x9d3j2Iw3yYeDj6Rmv3y/qNHuwcJnl/iXfR5NGjX4SLtX0KoaAGUgx3ofvjmCt5sl3qBe+8vEmn6T6rIXn'
        'r7cfhjXv9OjAowAxbaxjZhy++3B+KPPqhVcR7HYxG4C8ke14ysDChMnB20Wna8Gp0Ot6exUL7z6ttnrwh6PlIaPlYx7ouQBmVzQR'
        'G6Qw3a9wK60FikCDViZDshdkKg0j3pYqMkyTTzw2CoiN2NuqTkzQKqbmMfNiABdGHG8pfHpPhpsvebvvGSjypBbg2aNHviJN6q9B'
        'LEHd55UfX/tZTdspCCn6CxqGf9+cvzuG4T3dDsJrRk7DO562xKIyY4ttplSHoou3e0wxgjMd9t8+uSoi+6snAArflnqLiTD+qr/i'
        'eJgBG7HD4tO+py8dy7j3dCwuHcoYXrru+2lrexWGUaYLxMw7f1LTC42jk04gPdyQ/RxGHH/u3x0FwEHQNOTp7YjrDU2mSAZ8LNgv'
        'jhLIiwdeXfC82fMAkEwGRkwE/hNiz3EL/qrGG9LJR4i1XRKexMkUerx0WWdTfAHn+lEkrMsE/1YmvCjKvxLGrS7wZXXAZdi5dO5Q'
        'Hlg+QC/hz+oqU1PrenSBQWnzbLYppC4UFa8QLEWTBi2SfSm8tuRLD3U5Bd+mYbB/SePGn1RZeVfKsYOAnQNrj1BOU/InuYBmdeUC'
        'hZAG5lyKSnI6a96AEO9JtMvF/AlDGo3CTOw7ET8Daq7pIoMWSdR4LPqpdbsF30KuFgl3JqRBfou3zhEOIhF6X/PWgqI1yG8NwygS'
        '97SAVqRt0CsXOMVb8hjzvEGN0r93FhiQt5MrrgGll32/ttlpPNtsvNhstFsbm3ULKM7WD3IYnSoc0V5rE6Osb4o2WZN1RLv46zFt'
        'r63Zbfc5KBonIHHULCjjBJ3/a9jWKsj+bdgWVU+N5MrAZTWBmbvVtWq1IqfS59rsqaBRdDZeNDrP1hudFxswkPUSEpHVYVE6CdMq'
        'YmXyzmnef0ThSVBn65OWpmTCLSasGgl3DfYM9J8N3T/J2gfi+0GuQkaCk1gqtftPR7hRwNJ+qLeAQcPwgWOU1mqq12rBU6cZEy+x'
        'sNr+22/ZeTI5iabZhwm+ZXKNqzfBCx0YBrAPohEfjGh5XyfpyEcODr+RpdDTD2r19iM/vjqJL8mBwc/9bjiGTXH1Mhxu9WErfLbR'
        'OG1H3344iEZ7/3Zvf+9oT/zvZHV19e7N5v7eIX0ei9T9Pfo+2j/d23uu99z+1eU7YGaFGFxDnZIcNDOUxIuvFhTt4c1j5HWkMbTr'
        'BpQ9YHUoN8+tbvBDguD99//C9pG1Z/44Z8Nf/zmlSK7JJejyo5CTY/K3PAl+/VMWCryCQmNgVu3uahS70CfBtI6pVeJ3Nc94Icf5'
        '4I3eCBys3sHsKek9HYiIDNm8yiWnRWR536XA79UkqlwDB12FOJWnaE8csZcIUBAs0OAHYZj4cPauIL8aRcnPGdAVUCBIUT4+3CLo'
        'kRwSE6q0hSEmFPGCHDIdj8k/DjC7KjYcpD0LeejonnVXCXPk6g6LnvMc+tRK0suZqFy8Z5aQqJLnYU/hZ33FgR29OktezbFjQYKQ'
        'g3ZhelBJAGUbLEv6fhSwEYeNFvdbHvmBeJHJpqZl3lD6l8HDRhUPKMCaRp3jVoS/8DoYhqC2UWaaduYWtC0+c4pC2SD1b07CvXgw'
        'Ag0BRaqL9kfh5nvRgR/ekGd52QJi1VE2ENhyUq3gf4HyG+r2xehKAuMXLjMKqI3ikq/syJYwoajubNGaKkC2BiA3p/Qzq2n2Rvn6'
        '/v89SIqbsFMKib3QNKBBFKQhZbPNxt5DQ5fuWMWlqlEU75TLU8BBXV6qISZ4Kg/FP2IPYd3XsJfhTnsr3Ka+tiIeX+ajrfDrrzU/'
        'HIQpDK52oVDzsWB60oApxnkRfmxphiQ7oTPoW2VKAz7rtDZVUuBnoz1YWnfYTbapvbZxB1e2PZlEMq1lIbSZnjHPivcZpkk1HpHg'
        'GJUa0zMDk8JhADCJ3XnlTP0gT9NAZHvZ0CNcE+usDzrkCR731rzt/qwb+P3d7X66+2/pgkWXxBNSqNMBbXiC+FFQwVKYaxjrtF1p'
        'k0o0mJkPxGzkO7FkrqiUnsETFzpquM6JEIBHFi9MbQRdloHsjr6mq2ImVqXr6WpyBU33J8OeSIcP8gQunPLZzi4DjQQ0Q9I7zvFV'
        'kPBqpN9fIx0AlQZqnIx68LdF7eHSlTZrabxKKwUldy0VzPJTiuCu7Df4oApamxG1ieD6aC5Iw3GxeskHlyqSJevGtCMIk2mWH6bY'
        'AwBnDPAbo5UiWUFneClByz+T4Qe8UL6fJMA/YqxR4E43FGYfrpRxvIa9QsVWTYBHJiWZKCpaScon2ExLrjwD+BvuR/kIPVOLhgCb'
        'om/w4ws50AIvhwsUdIJBJjStp2OlemF1HESZ8K6VFigk2FrRlW8oC7oJ2NIjTvkAzxBpMKIAGa0QodI0VpcCOzbWIhvVe3+MWIPm'
        'jBxUBV+JszYatNHqGYgpuLqFpeO//1dB5zn1Q2dSDGikC81gCC2grt5SWAilDWMYQ9hbYCshq8YcnIUBKE6AJV5nvNQ9ALDFiI5F'
        'A4jfoyFqOujy2wrxJ5GxejhSoLwo/Ar0BFF2ME1TvBM4GOFaivDdCHmoUfPe0qAqZYhc6X0gG+j+ZAgwBYkA2ghdNBOgzpTLnvpj'
        '0X6aZb1x32xW8iidV3CqjjTp7nt2FxCTkxBRmbYmIYXRtxb6JDxLkXtMwlaWTFOJG+Kedq9Owm8nmdeQFbCtGhGhIQwADBl/skVP'
        'o32jeKrIKDq7UWW7so5ZBIYhT9f02Zrg6PUyxvZoGb+K0datDJtpSyxuEXLaQGI5B7agegneazKgluEJs6oLnpXjgPfdBO9vYrR1'
        '6+ABpjHP6oVyR6o8tIRMBKDCN3FlKIcpyOtkijiH07UWsZf9iIv9SXMXqqQMfCDRYdMo86EvATF6bZKikqUlpg9GjAIyGJwn0x/w'
        'Gr5p1urT7iCRWTRT3Sl0hTQMCm0Za0BCb5gCg8oKpViXnhBDxmLQ1Z4fXPey6URcVsUFt3++Sctt/3xD9xzx4Nwd+qXtoV5cUXSi'
        'QzM/j/Zy6IleHjQK/Do9OijMMQoO2aeFrEf2NOFaqYsREq1uTmP/2g8j9PlY2CthuEYnkl//+bLvpwtbN04J3K2LS4KL2hU3rxe2'
        'JjxD7dbmQ64Qz4ImCthOUkU4LinETq/TTrYXXHdNbkXkeEtkRvdOBUHWDXPXilyeQ38a5fvJ7fwV+lqW0gtUVTPWqN53LXNxyv2M'
        'FC0pdGiUfFNJ6aLEYAgsX+jtaP/kdfM1vQIE2oLem2pP5TVl76nawPGwynta15hX3ZSolx4diHzy5vAq5Uq0YkuzXbZ3/Hqv+S6J'
        'wxxmROwvM/Zs2gfYmEcBz2lmJCIgucXk68Sg2mOATwyXH09Tsr/od6jR4rWKxv2GPOGh24uAgOJl3ZaLl80eMXr7LRywZ5KIOFCf'
        'uX/KebZUdruI3I2lWFXVSvDU6QBPEQ3N5FFqAL4tAEVJ02yFGf0ttta6uZvqI2LWaeOiufiogOR4XWQ+/WNH96GUpn+qUxA/9kPq'
        '2sSK2noNUMHS0V+e7m7nAaqjeKy64z33jANYcv/2dvfE1Xz5trJ8IgHv5x2OJ/jceEZX9gaj1vZqHuzCP6k413VsbWlyIyJJ6cm3'
        'DAVG3w07gelOgCVA6d+yMoaRf2mDrRwAU5HWZJqNarMPqqm4t3txdvLhw+uj9982vz88Pdh79eb8ozp1rpcaqAaoXLIprAOY1bEw'
        'ZzUgz6fNi/+CleF7EOTcgY9CACUZjh41fCOZNRUDhl5e8p4UBOpslT1r141m2OIOe7v6DXRWo+vhT4mLjJHHMYyAWnf0/8EcyRei'
        'ETG3S+IIdLRdpHYDtjXtE3z2uSxjlRlF0DKiveuPgmUY4M7vJtw87rfj4RXn/g4pTMM4pth6NYJVHO/n/hVPhkPDUaNUQD0lKjwA'
        'UFnUr9GTLEZn4q95GuPLf2ajCgfUsLTgmAj9Sa/jnzzTtGOgZa6uYWKsVE5Oi+eacaH97wspXSP0FzJA4fCD1pUfC1mg4ktRYGX/'
        'GP1XBBOzV3yWDt7kFLaVWjEQ8s0sPxLl4bD47ou3Cw0rojNAd6ugJYf84XjvvenRYizULAv38UmeHeUpFrTUi2R4G3l/7Am3Fpg3'
        'Eh3kwGA3D1rB1I/6ULlHVlZUap+yGT1QTjLlSpbPjDAQlVCpZDxRW0a+pikCqhc/yLumB9I5TpcKbl2akGkft62WETaZ+ku+JZXe'
        'fph0WdFjo47sLnlykDgJPfIHcyAVUKBcubY1Vtx6BMcxptTDDRDI3U6CTaxPi0XghmhdJOAw6RPKOKoJ64328ZIeQ/VFVTRlqOcm'
        'vLG3fKXiEb7lKmqSXFBOsJZFvSBGTnfsPTanbRQKinu79bK6URVNaLoEXK+sLJhHL8VxEXwZzr5a7irOY3TR6omKEkN+BjHkZ0sM'
        '+VmLIcTTctp4SQr5+aN2ZzT2Gywh5E7xy9xpyDpJT/kZ/mpYzNLPQfGIAsNwS3CUnxoMUnJmSjZ2drYLG/uWpe6M31FkrOXEhDK8'
        'sqRA21uC/kqeXB247qhWwTToU/INzSmMBaQpQFRU8hnueLRz9SWXfmrdXHzqFsn6u8zqhoLWk/qN2FwEH6g0XZXcZnZC7ApPlbQ2'
        '7YOmlPpTQJqOYC6GV26JwJ3hsUa31FPtSEjGx3IVHR3RWOdUr8wf0JAigySWi1a5gt1G+TBI7dJUudio6fOxezXpyfCNCMGtseis'
        'CNhY7mt1QzQmi1YDmpGx12U5dOC3pEZLtE5mXRRHvRL7Lx/NmTQvXNKtFFi0xlFkcXCnOvMcoL9sGG+f0LEd/GkYb3Lo47xKuj7Q'
        'U/DQAwmNoa0Xm0VJfdBXJBlHmaqqt8E2ENFo51RM1TwVhCWrzuU0/zP4qZN9GRKz+V1mZZPclpitsksIzYLZifgKKDPnC4XmfI7U'
        'bPGpV4mQDQXwbwqLHZLFk/az/rOgMG5SDXmaY1SZLYLzKbpjXHrLUFchZts0VuDUSWnFETGOxTodLhKMg+Hnm/bJcIUOxOkwRdam'
        'zZ3Gi4YhdTr847TEpEpc3SkEziKtx+yKiL9JEt3hQWnt4vHIW2YxWzhmNmpNlwHLWWCDPQNlKDGRXKg6s0f+YAgrVTsTes9k8gg8'
        'y5f2S6Zq6G9YHFX183iJOvt5XDg0ZznJTLZfMykBdLroVZyUNtkVcGV0AmKdddirOi/qgkqg7y0ZLlCKH8h7V3WeYeqlnAi9oJSZ'
        'EqoOzGpf1rVLfN6Sh8p16tPXO2Lf2H/7bRElRpwhGBFi6vh4LkJQZngAA4JAmI3wCXsTzvcUgvTXP2EIUiYP54UPn9ED06JtVn6j'
        'TK9CzDfKibZLBkyoqo6QcmXBoWvV8pa0eTavhy2O0oveb+lqNnCjBrCq41//FJSjsNGDwnTEraFhUTW11wYmiL+V554czbyZ9tIj'
        '/e4qvT2v6Li/yHwvXPjx7dWCkgc0pIWV8JBRkfIA326Df9znHtQnYa/VkrzhHkrHeMlt2VeLKgmdoqgl5y25ddyZqGij71EmEWZS'
        '81lZ+eIkyVTksGI+J1tcXKjeD0DkjISd48LhV+U2l1J+PCgbS+lqWVocE0KRlvEKmnFMSK0CHyQlVjxJ0CpC8a7Mt7NIw51QnXfU'
        'ezziYerwE14N8HZV4p//49+WzCzdBReUymBvuDiQ6JtA/942xdBwQNCXI3EK/lW7ykxLrSHzi1aw07IpnCvLxlCmE3Xf28NwxX5T'
        '4n+HTo1gEvDICE0aK8XLPNX6eOfbLiXLodVCvyFQQCRFCdiXMpUgEoy9Hb4cChshrLCmOBpDcAWVOIs6k6oDwsvl1QERckUseRiX'
        '2fnSi2GmHiVHiy+HVSsVL4dVq+jJdHSCHhOzYEl8GRBm11aPjNkgTDvZ0qDst8aeGloUTqnxXKk3XgKY8ahYGZTx2ukSkCgIvoRC'
        '9UvPneud3gXFTSNAEWGUKZOtDBiwpgIGeLvb2XQMqXcVFqyq2PFdvN2T9Nd/HmIlbs+DDDmejdBRvTwRog0X9RvtAgRv1wGSophL'
        'E8TM1SHGuXCF+IO8ukD60zyH7ZgCinjiwzy8Q/FwkoaS0wCEHU+Yx2RKnNps589/94/yxWNYDwSt0qJvg/fYKOXDHW/Vn4TqsHhV'
        'srTVAvSqiBn+DRDYztU48mTYefb23fH2qv8XaIRisqtWMMq8q5klsBf4sYk98bDsDOwpvhvJhzKdOKwQgUpY0UZR3PXLwgbtKoUp'
        '1L5QnEzEpFHcgZryTDcNoRS2oH7PyOh5hMsB9nFHiS1WSVNxDIRHupErQyPgqYZ503+yv0gnOZ2cIAkqMQwr1KlaxW8KyJGK2gOe'
        'knuYGDI9A1ELg1stfYpHkayO5pkS7+CnFgUNwS+4dZlIx/hog64grshhS8bNA9GAqA//ahzgaVyeXUCSPtbPokVYOcOXT9PCpRU0'
        'tCxqwURNTQMLdED71opzv7lA0YCvQWIFfU91mJTxLV4yEb6yAd5aE16SdHXNQIS041G5SUs/7uKwZVI5lyVzsqQZc9KCPcguVDEf'
        'TlriXW1hN9wqXEXweADkf3OmRMQOTDX9SKSPiGmSqFZqZTw/9vNjmANlbZjYpgYB4KNDXeK3YS7oVazOypItU5T0bt8xA1UY9EaS'
        'vfJqLJG61hMc4y4qaf6gb6zoD/ddk76fLiA1grDvFwQMVepYz3KV9nQwLNK2KeIxmtVqFa4G0p3EWSyurot45e5dgKxW+DAK/+70'
        '6FUyniQxXgGGmjIKSg4MuQhkkxZhG9IWvWGCcRrcRXlx4RhZSCr8KfFvK7nSP2VHTLZiK2JGIcvoSDMmREp6vA0AXnys491S4NJF'
        'NyZFj2eR7pa8NSoc0R0UViZsTWV4M9xVQPQc/nVlip5L5lqpSSyxrb01yClJWcnmncLJwssS50rpEPtwIZc9x2Ke2ZasWFcQymxR'
        '4LFbvM2GxFZSnU2euFi5slxxH7mwlCvu/MXFEryEat57f9T2IxvJIsNCC3vRmM4Svbbh74Gp/m2xP5m7qL15mg5Hxr5WhmaYxoz6'
        '28ZN9geDqCweL8jFdhgTV65LjmG2CaVohiwo6pY26fCa1ed0z8zm9zJNM33dKwlB9n13h61ZnkaGrVuUbLD76rU6ZZNet+zPL4uL'
        'aMaYZ3hcVfrRsfrh3CFKBxkCBF2VtF+eUacUL103Dq2LbMOXz9c7zxwX2RznFfZVO+cIKWQG8Md8H4+wsxre+sRtWX7KGBGtiR9g'
        'JHOYrvviauvzh1moMg8qYMWax1/FZ9llbNahjwnAOIqwAM1EqHkzUJ5SlRBqpRoIfTEboTMPgZTG6jizk8++6hMibznKeyhWpyFu'
        'F2Otiu/FwV3Jrf3xQq5umkRdp5T7lmyz356cNfXzjGiRDUKe8bFm8obtltXQHfo1lGyuovTZfO8PRngKUG9VfOYpkN1gYXyZV34a'
        'WJx2THdWxoOWCNYJKlryfchv6tWk2n2fj/zrEEjBy8ZJko/wphS6j3flYaiicSXPiEhVRhC/h/ItZ9Jq5ciVtIWyjozph0bSMB3X'
        'PGsHlLveTZheRYAoNo1vcANJp0P6VFrwN17dFIo+T4gjNUQq3/oGO89HSQDr4eTD2bm80Yt2UZAMuuze++um9FJu7tEo8bWmDjo2'
        'SlJo4jkyJmJc/XBAMX9XyWwgbzyjOxJk3z94K2yWbPjZYmQq4lAIIdJYHCW9XUpoJS0GxTJIkmyllGNIJcIXQxZDUdhkOKZO4uKJ'
        'NFHFCU/5aHNZ2jIE/FkyfESXhn4jfgMTuwFdCbMxa108DkynwLLvf/CbxmqgbK7SgidBf6lRV87ngpZuUyoYW58xNPPceubgRNiJ'
        'TF6g+4uOz+xPsOSINF+GrewQH/rDY0gMc1PzDj68k7zhOAE2QvcPjcinrIgkJhVciiIjborY5FVkbFXJy8x8MACpdyYzDa2Yv1IB'
        'uyJhXFcykWJkbxV3rPL9R3sNYBU5FfjTgbwB8NCrCsZ0BUOqN5XN2QREOZ4pI7n4/e/N8yt83yApNyWvVN5kUjRdJWX99oxYHV0o'
        'Kn41yKDcZcEDLoQq7S6siGadB1P/n9trYyuqbkcI0Pxtc9GCYZp0pspaUnpJlnORgrZu2TcoHukIU6qcpu8ytEq7BqV72pLP+wiP'
        'YZkm/D3EJWLvzfn5idDnTUAC7SJI1DdevdQ+XrGPsKjtCFJ4qyn3Eekm2ezUyz4jTkcTMSa7rSpHtpDvpIMqYblnxAWcFWLllnlj'
        '099/rLsHYMkv7mriz2X4Cb+2HA+F5xO/bolHtAjp6qNFj3pleKhfSavJg54LdajzkfxElV1U3/DOY5cpD8rjVVjAGYDckxGzeM1T'
        'wGzTDrlazCgc25YWAiyiUJBttF42gKqyyr1JV5BScb0qxTunK6XDl0cd0IgqyjBOH4/aAITV1DIcOg5hHNKvPGEybVCzzJolZuM+'
        'pzJ3Hj2S8pnTv/8nduJPM+5tOaGpM7GM5/ocrTpkx2DQIrpbOZgy7WP3pScaZwx1Bm+tqtXl1r82IjuWeESDPW+3K2Kv6YKUTs4e'
        'e4CFVTTVnEUOmqHnMJw0M3P01WEqNQibEEZF63Z5aRTHwuI9dxzHpJDoURxLCY9+zKH8QqNS0pYZDH4ewaBwqzok3jiyV4Z1SjKb'
        '+T/gZeK2nMg5gu51mIX9MArzOwzDcskdM4Brttyle6sf7j1Chq4U/2Gv6EWBlR5eARBPCjz9KTbH/1PMmPWmACbgVGFIv/f9/Syj'
        'uBbEn1UWOl3+EPnxAe7qOg9zzVD7GxRsH1OXiLcviv32kPtVODOi7v9khd3Hag/WADAaShHhR4BdKBthnB9RlCSRetUhVWLgGh8q'
        'L3CAp7aABmzK0ZXhOD9D35jzrJZnZl+MwNh5Jv1civYtu3MRej+TN987nQYmb1kTlOlDZHc/XkOHf0s3Xla6sSku4KuQrVbvXj6y'
        'dxjj/jf1juLWtGBRpns53rClDb7pWcnPdbJqhZXH9EKPqWWOCYb6vJrabrCNReN/WB4N/engCg/K+zyq9U084J053eFRMua9foza'
        '3Bsejpt0Q6hh5YZJrnKPkvMis5+gULz/4cxK6vX5KOFpgO9y2pnXPL3iI7Sbfy9+FVkZ2XdH5F/onemPokCMxvQ+Gd3R5tv3U9FT'
        'iRWbOsYXKiKK88bLR0y1SohrUc61f40W7VqGMm+BwSsjwBy/JhAhGb5LV2s0cV3JsDyRn44pUo9MuErDPMxAvTbSUjL1Kz1zEGUi'
        '7Bk01JyEwCXkbwGrgY7tUGCPvh4qLYrAaQVw/J7KaEEy6ZJH/WUaJFCqvR8knBLmZ9cm/KjaUqWStW2Ux0D0gmitxWuwTEH138X+'
        'dDj89U9RFF56JfaQF9xdFEN7W3gJfL5cryg49vF1YlFm/Ouffv1PGuxDaUcTWvd7SZFZTdFm1qD1sjexOj6IF0bR+2H0vo8ygXCp'
        'L6qix/iyda2K2I3FFd+Izlo1434laooeHr1soj5EoBSjSb9SUSEDqsmfqpKmUtHRgn2isDPy9UmVSmZyRGUVQXMsILq48PbfO6EH'
        'y88GftzythQQIakXIKnXE3EeXaTad4+19xkw8qJf4hpyUUdqpOgc6ONFZDNnNBHH10IM8lskRSH91oAdghg4uMrrdLIHea5wfaz2'
        'Vh4OUnUdrU9Ek1OXXM0WGYKi2zDojWUDM0HpImLPEXc9CV7dGMFDZQ5MZ0g8wqRJAJR39R1gGLO8g46OGAW0B72HaQKg1VEXi8Qt'
        'IMV9jXZd6wuxMrRoXmQUpfX8iLJWt38qu/VOsFAzm/atWyPmToMxmYZQPJc3RH56umXv+fYGbd8VEWm2r4PuqbgsojdJ+eZQ3Me7'
        'ImZqXwrgCi+tvqYlA8fyzjqI7Gh4M0V3EF0sSR54P0Gw66L7/4mfKu81Y2HGZfqsF4UFjYvYkrpc3a5dIclKfbOMJkmrdzBDszo3'
        'ouUUReimpIqZS88qYXVNYKFU6adqdBF/4MG06xUkq32N1CQ86X96WhoyRv6Y1RvKK8q7ChnivkQNRl2sawZqXnEplukM4k6TG9yL'
        '4776JZJJZf5JXBYQZPMNQAASaiKx/IT3aX56CgOjcSp3636TBr/judGBaCr68/WsHuXJxFGyhHVRFN90l8g3u/nnv/tvTHbxz3/3'
        'T0x0UyF4Jqc15muZtsWFGGOkBdWaXM66rzC7Cck8lkAPcSNqVtOG1d4scAWCava2MKMdce3Bnom5HRMVmuSjZyFmLs6x1zPiWVkg'
        'ilUqxbw+v6LIvBZeqwM3u7y7f3Z2dNBlSy1h98Rhdz98d7QYRtxKpmFvkvJheOsGNb+vpWs163itptRAH/03Uh72p+JKKjnOsMMw'
        'zlP/kjxmAFl0pxem/Y3GXxO14Bj4zFVrJrlYWHuLkSVWMRoN3fIy+lBl/kUs4YLf6/i9SIWCw0kZRpTryzg3WnBRveo7+oTUxAdT'
        'UJDuiJSJgM4MPdHuYVHaBFpX7Ks6YgR3wi8xXn4ZklN4cm5O5oh/klfX5qL4ECbnCh/+usqxZ7rRwqISt4ZhKlm97ugxzz8trKd3'
        'iEVz7chxIMpVtGSGcIhW9vWY2eoTWg3xJFYAwocKtbxm2xQDSwC4oUDDwv3gBgqpsI9mGXxs6aaF0qojs0+Z/SRz5F1TnjRTOPIz'
        'yi9sFbqI3sTRVEi61X6MTgujljKvVIIvV7Iw+vJWFdBRkheAwiSfBajImgHofZ/gKAWuh+8DoeOrA+CsMjMgH4oe8usw6uU3YdzD'
        '949ARjNBVjJnwDq7iwfocSuIOYMvoOgixK2dXrdNZLgY39ETkqzbee6ZchKRhbpBPU8pBpJCtViFtLfq72HPl6tPRUv1Oer3xY1v'
        'B07ErW9DghRdNlVNtCYTHHrIyFI0qWzFCd26sL3lqFBSqb9gh9Ct5jl0S7qlUnPEtU21sKRML24/uVqmecs641JDH0z0EJqXRA+V'
        'nRnu11F0NmKaZG1T4ZqwvfmYmdG0iLvrHmOhW9q2pmJxZpor+JOs7mJC/XMM+4E+qa1RmGcy4HOxKq1k93oEct5PMrEadET5/qwA'
        '9f1qfHraKkVgZns13PT3FwbX/aEvQ+taDDzJjl3BffutlOMzjXXqiPhtGqmIOESrJYr5QoJ0mJ2Y7OfS1gM7Ou/+h7PmaTLF8NSw'
        'qaAUW7UeuCiGDkhvsrJtqmxCsPtt2xEMawA5Soiipk3B1vn3q40J7+3crfbvmyp/UajuhKBCijlBmPlVrV8uAxUt0k5epOzCqPFn'
        'Vbd5jFb6CN1UyGQwoGtYtolQYAoamK0ZfpYKuv9I9XO+ALhYFf1xGqEUiv74fISnO0Z/dMwxJYSqgxd7gy73cU43nHk2WTwsWKep'
        'GbNyPpvVDO96b4DSzLXmZFGIfp69zbHB51y5bv55fQKIJHgTfG4vzXr45rUFysqYAeV7PiIg13wUDiKe9VDlrECq5s4Ad+BnAh7G'
        '1xr44xnwqrkz4L1KxuNie7huDeAbCT7rpXzC/dyCWsns2vGqHFDoOiYPZoBRueL5EnOrGCTkbGRAjIF4UQnpRfyaiyCK6XRkHCDZ'
        'w6JX+ooDKaxfauJ6SaFSnniW5Uq87lSR8a7nSVLkBykGRs9/5P60/EiSkS0PtTzlXiEfW7Is/NcuQaw06K2K+EVncslk4SnT9Xky'
        'Ke3gUO1VZfu+bkFyT89qnSbZSqps5tR8eS9H4M6NnEq7byDdhDwQ88PpqWxctD6WwVOk1/ieJU9b3sIdezAKJ3P2bHGiZPSveozE'
        'BAzTBozlL37+2BK2VU9fFTOyAv+OXmP3zuveHA4pEGAySNGY86hmAZvMDrg/pftOWSugn731tqnxWclutpEdjn0TAB/7BgD1YJSR'
        'a70Zhf7krbZr3WYHe5EJt6KNlnNmdO8kFmAmcdRL/bF6586EU8qaAehgmIn+DLMev6YNo8Rrq3mzUPYbVG3LkrEk20J7m0sXzpbU'
        'hbG+SxcO9qJCEy7Ph60GU/Fh9t4qX8JWtQbPzx6namcuVRu7uSuinSLAilKZPVbnzmbo3LioL1RraDIV60usdkw3rKYN1RcqWNHW'
        'z8yyH1X0AhnbsD5ztStvZkL1owdKW88SIz14fSbHhM0sNipkjzQquFv98HahKSFzmRKM6VdomU0Ky9sXshn2BX3RQEy+tDLsGCTQ'
        'qNggdoxJb7DN5rdvPjUByTsKx/Ox+xsME7TIrpfQ4TNyec3KxrBr8UxnrfRCj7DsBn25vOulb+2t/o2ZijKPDedGGgA0mG9YKYmk'
        'iXKfpGHB2MDV5v0LbN6/bFOv1e79i717E4Rf6CYEFLr45WPJgKz40i+FRMp/aVFn5gRnLpm2fikusPzsj8ekU6p4zAVQFY5tfozw'
        'P+y9e3d4qp85ATkvD+MpN5oUCJHSyC8OIRD7dO2yqMiaLjlMVPgcd4xXozSJw6smHXz9+idY50sbU8jvuyyXFZeu8w/4Iud9xXRB'
        '931hacgAePCBM5UMjTTxzGr/Zz4wvPZ0dsmMgcccqgyGQgPlL4VJKbXTw1trQlm+f/DUCQd7EHeGerfGLTRMninw6QHm2RkfGM6w'
        '1lMhs51iDUQU0T9Mz13tCm6DRCeVA7pVQaPLKsYcUTsEjv6+FpBXGcouXfM5hGC1Q+7ziwcX+FOe4nOVGR84phBStX81xoChRrGo'
        'HkXhP2twRqw166kGqu0Y90hVGUYJsA0otrr+DAbRYGM7B7O+pKzVZ5id0aWEwZfP2lXM65s5TIT7GpGsICxl4zD2qjXGuoYuJRyK'
        '6Svz3LPhzHVjPMz2f64ul5KTpqLpgsHV3dSlXDbFShJcrZdNswmuKKwicybIFXvJFB9r6MFONc1CfExydn+xQ5f4AD1dp5uhlF0B'
        'X7/attjV1pXbjkrP8lDBiyuXFTVo404oeYnDDCqwhliRvXKyRx2NKuV4HCmLXthVmp1yB2SlQHcB69edhTIVWx/6Q6WwS3LW8NuY'
        'sj/+0ZP3I9XmUs50tnDpT8yLIuVsPNUVLIma02HrYCX0dRY30itQ8Nad1nnwBevCsCzapsXm97Oa3+y7+xjxS3+AsssXQbvFJ2GW'
        'BBRPH5+XnARGiqtxQiEGtBZAcEqhWaND+Lm9wzbW2tXZZTS3rd5lSsEJ9W+MBoBf1ak1asjNuO4o49jAHaui8qkoywX4wbVkLmHJ'
        'sMvCNbaz2ShTNOTPXkOapF2LKLsmXii87nkLfnHy6ZixzcxYbnSoQVePuS0MOcqBFJ764oXLWWvWvUIz+VQGvSuVKqM3L4Vh9JzU'
        'x+kNMiCzONDGcmfBRDhyfvEFPcwVO8vQDkjg6Fcvc5EsF0RGPJkIaRbzke1GASdZWJS+sCq52I/0XOU3VrW2q6BCnGjDxhflOeoI'
        'hAnwdg3ImdGZrGA0BBZ3WoPBxIFrFSlkwho3F3RmsJhvCvaS9ZuZj6o2VXOAk/MnLnM7hkXE97VDBObXTaBgb3dvOsT49OFgFPOc'
        'XSdjRv5dMUXV/jQdMzqU4YU7WPU8RZypaH8heTdKoKTuLuwReM9RDdE2sxJ6aE3wHNCoquUz+jG3bu7n2a9/GowwahHP2CFoKoDY'
        'MeBOPnVrhILy5sChxk2CpQytNrAbfsmF09xmUziMxM0z0JBSDhjNUAKJLzk5ewsFw/vMmcsQSgRd4GxvMOBZxuiebNadOSqXRlM2'
        '0Bh7k2v1LtGxGN+JLXmRLUMV5E6ORwmI5OjXP02H9BiPMCfRbM2kmLnzfkBrbjbJiCfLZs0EiRRkeC/ZElqQ2guSm1iYC9SXfY5g'
        'MUlR6CrGUrDo4WMOm5TuCGGeuY7O7T3TxwN7+He7AEkNhNudZ5he3S11DJTQ9gmvAYQLP/w429W2CH+pipoXBep1Z0cfXImPonF5'
        'Hkz9FUbGLf0E4aypM4haI96NiN+23NQjIOLV7dmLzGU++B+14B1zMqtzv23Jm5L2vFVKCxxfHxfLdcGI/lXwzLmCL0+XdCmBzi3v'
        'RAKFF3mQ7C6ehiUdRXb/+39dopDp8G7cCeYt8VV/rFuKuJNw3RpEmb7uoVuA9Pw2/32dUBR1mA4w2eUiJxKitt/Ft8RhsgTiWeBa'
        'Qn+kyY7X7x8MV+g5ASGcwXbsW7A6kI5x7U28lKRD65QuxomLnacJGtyN8DstfR3IvAdPBe37aOrmGWU5Q+jIC0EGMuygETX3zbPC'
        '9Eff5nmc6QVeN33GrQzTHf2hXg49MUmiiOqo4biCnKEXOUY3G+BLW108/GhmeZJy76EIITEnal5yBYNQgcZU+CI2sy7GHsP9rm67'
        'wVs1XAHz9D3pYkyUNiOWiTNqiFnXiFCygCLnhyhZoiHRggxgWoUvDopP+TDl5JVkAq/AoUgmP8VPMZDJ2cZB783h8Unv1ZmMZrL6'
        'V8yPhj7M33TIN4IuO08mw+ZG820EQi2wg+abMBpyVhtGMNcNhvPPxANrzTCWT601WJuFJ6Mk5s3vOLJjfzqss79a/SluieenJk18'
        'VY0ISl7ZYS/oKZwN/JfGOoFRhvFlF1/HgYw1nSFfO4cNoss6kIoeVjxgT9bXNzqbm1sC5m3zJgzyURfn50tZ7baZhZ8IpAQBSYiO'
        'Uq92mbJ2UP/ksztMvrtDsMTJCp744ZXpWCilwyTOsQVI63Ram5PbIlVFMX7WFkOQAZGfvFwfbA4De7jreqDTjOO1/4gPcqMZANa/'
        'CvNm7k+aIwAbIWj59jsDZh3DdgHLIp83sm5XQZGnJU0ZL5tGLA8xdZslMBfIhj5W0CSH1B8G/SHfKmYWquQ5RqsWGLGBBbK2Hv2G'
        'poKXEoFyriI+xDDQkJElUWhPtxvz9PTfSL+EubFmoX7QDzZ5Zya1JKAPDKPkpnmT+kBn/ZT7V80b6IpYh/CjSWmlLHN09LC2ReJt'
        '8dYTTW+5ZBdZcnMwCqPArKSx56rD+jbuh53h5vClq2BoFzToTuBOkXIK0uEsslVAkzFviriBAqiJ/TWJeweWy9OxNQszBgEOIy7g'
        '+UDlMQ0FZFg8gJYL8RIn55laalBazhf+W+pykOQl8g5j6hM5F0j2SkTwQsJTnX1hU6IKbL4pSQWbFSPwp3kiWn0qOOuPR+9ff9Bx'
        'oiqcVT8KRvv/J4zuseO1Wi1vl/04xVdmAryXiNaUnDJpg2Rj9LKLiZsujDxl3Bfzg6M4zEM/oghqNdelscXBKj+FTeyr7XzpihFZ'
        'PtRH+cU4rC0Vtk/opf+CeVSMX85DYsjYcsuLSlxklYPWUnQa/5q/5Xe1K37XkJf+XbgxpZ5iRlDmKfpeCulaZAxSjpFuAfkY2AUP'
        'PppJGgLlm4WMwK8L47s2mPfXzR/D5kmS5SIq7IMBSYR8JXRndOQUDu9q97AsPCWwAYAr1OhhyEmX6bvOHXRzK4QoV+zWBy0u2mgu'
        'hU0CQeVAEHfNFL3jJOCZSWC/gBZ8d0Z7XJLuRRGIMqLaRbEmPpqS9RcCBErq9KscetGIVJXTMzVlunfHkTBA2VdADKmTV6gaECjO'
        'T1zyvCCQEm1/AVVKfS3CMowlMAspNU/usxYo8/WwvRS0j5pt8qGnkadjR1OFDgT5lv9U9QAFFyP0Bzf8eqX4jhkh6H/789/902oD'
        '3zj7b6XzTLJOLar730Tdf/JmRE2huzwwlXeOYwB64Rh5xQfiDa1JmuQJ8g184fXDTXyS4suU+R3QMtBXljdw2krHUWqUdGaRX0CB'
        'j8RvOjP6U2DdyFcdpLicRTLCrkrseXJ5GZX0ALNHzhZkFE5opm7zLT1LZncNX6N6jSj8Ivxoa3v4jxmtkWDTQhHsFh+nBv6hY7M9'
        'Lty4wQWk8mXY3iwWofiyVk167z7sHx0f9l4f/fUs1WTQZad47QC4gdQ1RGdgb0+mMMs8jPF+MZ2DKA3lbcInoLx8BZu1Vky0XoJC'
        'QwM1xzSAP5gAWhMJqcBbnxT3Ul9RgSf6Zp/1Le8oWGnFhXudLJ9/Vp/yDQ0l+VnyKPsiHOO7j768ITkGqVBmt8t5biWnXEoLtyC3'
        'CG3TLoFiE2KB/ZXo0EzVye6MWXO0VhK2UEoq98Mh1ZWL/AxyEOxezYEgrS4D7WYAMhvPb3i521IcREWylG5IhnGCfysFDBl2w1G/'
        'JA2X80uy7XplygwxV+i5bnwD1nZxhHGXwheY6oCQMjvwf5QyH0MTM1WZckG3VjO7qy3lRNwoJdK7tVYiyI35ZWQmycdK9dia2Qgk'
        'lStH/29GQCFNmnf39EkpP5v2UYRyKCXLKeN8jb8Ytrdm2yRkO8CUBXu4nqX/yIJXDQMbBbaqtTplipMA+nks6l35OT3feu/UdssI'
        's5Rpx2p4rHUEudj1Wz/f91M5jDymy6H3bmWtqodZipoc3GUaBiUImCRKw48msAVIhqmHCZqOY3wmgO661XABNIchsHgge/Qs7HTa'
        'k9sG6wxVTCrFB0ytTg+1OnzZI3KYFSPk183iI+4bH3gbFr/mDj4IU06bepeJzi/ZkcVWKn0zV/dT/xZW6KKXeoaWaVfTzHOglzVb'
        '4VUmiI42vqSXfb+2trnZYMU/7Vb7Rf1xYzBsHuZwKsliZJVkOciK5aTUbduKZQTsmmXfq5ZsyUheEr4/uLokL9auwMTmMyC+Fy8B'
        'ERsvbERYBoMNiVaJa2nSKqemgjttTCoYy5PJLKqbv01WN1sVk6S6WhwbunVJe7bNZy5z1aapzzatze8a3uV2MtZZW8hWdeOZZbky'
        'nytcKzcMu87sdrW9bcNf778oA3vxwjSTkj17zW27XN/8HYySY39g9HToj8MIujENm+MkTgg3DXb2+h18NE/55TRCbv8OxOmkwUCw'
        'h4XvZ8BxVdmK2NTWu2wFhRbChH6/PGeaI3y6UF42M27OmtUSTWjL52eTp3VgoZeTlCQ23YcYFav2s7a/OfS3nGymynDX627sirBy'
        'n7tUXwz94cBlwV83eZI4o3+MDDDXiGuJaIuXUalna6Weod/qzNG7F5dDDPydSUTJqSqo8wJrtLW45k2cJjzcoJ+5jdUvX9rnKeZu'
        '/mTj+ebms5ezFkqFDtFXeW29wTbWkAif1+2hUUhtayPWmKXnVG1aG/ib/uaMZtaeQzsvxX9tmKZSQ3hd0t2O319vv7DbCXh74/mM'
        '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'
        'vdFDoA=='
    ),
}

ENDPOINTS = ["/", "/drohnen", "/api/drohnen/live", "/api/drohnen/wlan"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _target_bytes(name):
    return zlib.decompress(base64.b64decode("".join(BLOBS[name])))


def plan(app_dir):
    """Prueft alle Dateien vor jeder Aenderung. Gibt (todo, created_names) zurueck."""
    todo = {}
    created = []
    for name, base_sha, new_sha in FILES:
        path = os.path.join(app_dir, name)
        if base_sha is None:
            if not os.path.exists(path):
                new = _target_bytes(name)
                if _sha(new) != new_sha:
                    raise ValueError("%s Ziel-Hash weicht ab: %s" % (name, _sha(new)[:16]))
                todo[name] = new
                created.append(name)
                continue
            cur = open(path, "rb").read()
            cur_sha = _sha(cur)
            if cur_sha == new_sha:
                continue
            raise ValueError("%s existiert bereits mit unbekanntem Stand (sha16=%s, erwartet neu oder Ziel %s)" % (
                name, cur_sha[:16], new_sha[:16]))
        if not os.path.isfile(path):
            raise ValueError("Datei fehlt: %s" % name)
        cur = open(path, "rb").read()
        cur_sha = _sha(cur)
        if cur_sha == new_sha:
            continue
        if cur_sha != base_sha:
            raise ValueError("%s entspricht keinem bekannten Stand (sha16=%s, erwartet Basis %s oder Ziel %s)" % (
                name, cur_sha[:16], base_sha[:16], new_sha[:16]))
        new = _target_bytes(name)
        if _sha(new) != new_sha:
            raise ValueError("%s Ziel-Hash weicht ab: %s" % (name, _sha(new)[:16]))
        todo[name] = new
    return todo, created


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _atomic_write(path, data, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None and gid is not None and os.geteuid() == 0:
            try:
                os.chown(tmp, uid, gid)
            except Exception:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _read_port(app_dir):
    try:
        cfg = os.path.join(app_dir, "config.py")
        if os.path.isfile(cfg):
            for line in open(cfg, "r", encoding="utf-8", errors="replace"):
                m = re.match(r"^\s*(?:PORT|DASH_PORT|WEB_PORT)\s*=\s*(\d+)", line)
                if m:
                    p = int(m.group(1))
                    if 1 <= p <= 65535:
                        return p
    except Exception:
        pass
    return 5000


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _journal_lines(service, since_ts):
    try:
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", "@%d" % int(since_ts), "--no-pager", "-n", "200"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "").splitlines()
    except Exception:
        return []


def _journal_tracebacks(since_ts):
    n = 0
    for svc in (ALFA_SERVICE, SERVICE_NAME):
        n += sum(1 for ln in _journal_lines(svc, since_ts) if "Traceback (most recent call last)" in ln)
    return n


def _journal_tail(since_ts, lines=10):
    raw = []
    for svc in (ALFA_SERVICE, SERVICE_NAME):
        raw += ["[%s] %s" % (svc, ln) for ln in _journal_lines(svc, since_ts)]
    cleaned = ["".join(ch for ch in ln if ord(ch) >= 32 or ch == chr(9))[:220] for ln in raw if ln.strip()]
    return chr(10).join(cleaned[-lines:])


def _svc_state(service):
    try:
        r = subprocess.run(["systemctl", "is-active", service], capture_output=True, text=True, timeout=5)
        return (r.stdout or "").strip() or "unknown"
    except Exception:
        return "unknown"


def _restart(service):
    rr = subprocess.run(["systemctl", "restart", service], capture_output=True, text=True, timeout=60)
    if rr.returncode != 0:
        raise RuntimeError("systemctl restart %s: %s" % (service, (rr.stderr or rr.stdout).strip()))


HEALTH_WAIT_S = 90.0
HEALTH_POLL_S = 2.0


def _is_boot_hint(body):
    try:
        if 'id="sbLoading"' in body and "Heim- " + chr(38) + "amp; Nachbar-WLAN" not in body:
            return True
        if "<title>Dashboard startet</title>" in body:
            return True
    except Exception:
        pass
    return False


def _check_round(base):
    """Eine Healthcheck-Runde. Rueckgabe: (fertig_ok, grund, results, weiter_pollen)."""
    results = {}
    bodies = {}
    for ep in ENDPOINTS:
        try:
            code, body = _http_get(base + ep, timeout=10)
        except Exception as exc:
            return False, "noch nicht erreichbar auf %s (%s)" % (ep, type(exc).__name__), results, True
        results[ep] = code
        bodies[ep] = body
        if code != 200:
            return False, "HTTP %d auf %s" % (code, ep), results, True
    dbody = bodies.get("/drohnen", "")
    if "Traceback (most recent call last)" in dbody:
        return False, "/drohnen enthaelt Traceback", results, False
    if _is_boot_hint(dbody):
        return False, "/drohnen zeigt noch den sysBoot-Ladehinweis", results, True
    if "Heim- " + chr(38) + "amp; Nachbar-WLAN" not in dbody or "WLAN-Sicherheit" not in dbody:
        return False, "/drohnen ohne erwartete WLAN-Kacheln", results, True
    if 'id="drBleStatus"' not in dbody:
        return False, "/drohnen ohne BLE-Statusanzeige", results, True
    if 'id="drWlanBosCard"' in dbody or 'id="drWlanVerkehrCard"' in dbody or 'id="drWhBj"' in dbody:
        return False, "/drohnen zeigt noch entfernte Kacheln", results, False
    for ep in ("/api/drohnen/live", "/api/drohnen/wlan"):
        try:
            j = json.loads(bodies.get(ep, ""))
        except Exception:
            return False, "%s kein JSON" % ep, results, True
        if not isinstance(j, dict) or not j.get("ok"):
            return False, "%s ohne ok" % ep, results, True
    alfa_st = _svc_state(ALFA_SERVICE)
    if alfa_st != "active":
        return False, "Dienst %s ist %s" % (ALFA_SERVICE, alfa_st), results, True
    return True, "OK", results, False


def _wait_and_verify(port, since_ts):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + HEALTH_WAIT_S
    last_msg = "keine Antwort"
    last_results = {}
    while True:
        if _svc_state(SERVICE_NAME) == "failed":
            last_msg = "Dienst %s failed" % SERVICE_NAME
        else:
            try:
                ok, msg, results, retry = _check_round(base)
            except Exception as exc:
                ok, msg, results, retry = False, "Healthcheck-Fehler: %s" % type(exc).__name__, {}, True
            last_msg, last_results = msg, results
            tb = _journal_tracebacks(since_ts)
            if ok and tb == 0:
                return True, "OK", results
            if ok and tb > 0:
                last_msg = "Traceback im Journal"
            elif not retry and not ok:
                return False, msg, results
        if time.time() >= deadline:
            return False, last_msg, last_results
        time.sleep(HEALTH_POLL_S)


def _rollback(backup_dir, names, app_dir, created_names=()):
    created_set = set(created_names or ())
    for name in names:
        try:
            bpath = os.path.join(backup_dir, name)
            path = os.path.join(app_dir, name)
            if os.path.isfile(bpath):
                st = os.stat(bpath)
                shutil.copy2(bpath, path)
                os.chmod(path, st.st_mode & 0o777)
            elif name in created_set and os.path.exists(path):
                os.unlink(path)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        for svc in (ALFA_SERVICE, SERVICE_NAME):
            try:
                subprocess.run(["systemctl", "restart", svc], timeout=60, check=False)
            except Exception:
                pass


def main():
    try:
        app_dir = APP_DIR
        if not os.path.isdir(app_dir):
            print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
            return 2
        try:
            todo, created_names = plan(app_dir)
        except ValueError as exc:
            print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
            return 2
        except Exception as exc:
            print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 2

        port = _read_port(app_dir)
        names = [f[0] for f in FILES]
        if not todo:
            print("OK %s: port=%d, changes=%s (bereits aktuell)" % (
                PATCH_ID, port, ",".join("%s:0" % n.split(".")[0] for n in names)))
            return 0

        try:
            with tempfile.TemporaryDirectory(prefix="db-chk-") as td:
                for name, data in todo.items():
                    tp = os.path.join(td, name)
                    open(tp, "wb").write(data)
                    r = subprocess.run([sys.executable, "-m", "py_compile", tp], capture_output=True, text=True)
                    if r.returncode != 0:
                        print("ABBRUCH (py_compile %s): %s" % (name, r.stderr.strip()), file=sys.stderr)
                        return 1
        except Exception as exc:
            print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
            return 1

        ts_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_str))
        os.makedirs(backup_dir, exist_ok=True)
        changed = [n for n in names if n in todo]
        for name in changed:
            src_p = os.path.join(app_dir, name)
            if os.path.isfile(src_p):
                shutil.copy2(src_p, os.path.join(backup_dir, name))

        uid, gid = _fmg_ids()
        since_ts = time.time() - 1.0
        try:
            for name in changed:
                path = os.path.join(app_dir, name)
                mode = (os.stat(path).st_mode & 0o777) if os.path.isfile(path) else 0o644
                _atomic_write(path, todo[name], mode=mode, uid=uid, gid=gid)
        except Exception as exc:
            print("FEHLER beim Schreiben (%s) - starte Rollback" % exc, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1

        changes = ",".join("%s:%d" % (n.split(".")[0], 1 if n in todo else 0) for n in names)
        if SKIP_SYSTEMD:
            print("OK %s: port=%d, skip_systemd=1, changes=%s, backup=%s" % (PATCH_ID, port, changes, backup_dir))
            return 0

        try:
            _restart(ALFA_SERVICE)
            time.sleep(2.0)
            alfa_st = _svc_state(ALFA_SERVICE)
            if alfa_st != "active":
                raise RuntimeError("Dienst %s ist %s" % (ALFA_SERVICE, alfa_st))
            _restart(SERVICE_NAME)
        except Exception as exc:
            print("FEHLER Neustart: %s - starte Rollback" % exc, file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1

        ok, msg, results = _wait_and_verify(port, since_ts)
        tb = _journal_tracebacks(since_ts)
        if not ok or tb > 0:
            print("FEHLER Healthcheck (%s, tb=%d) - starte Rollback" % (msg, tb), file=sys.stderr)
            tail = _journal_tail(since_ts, lines=10)
            if tail:
                print(tail, file=sys.stderr)
            _rollback(backup_dir, changed, app_dir, created_names=created_names)
            return 1

        http_txt = "/".join("%s:%d" % (ep, results.get(ep, 0)) for ep in ENDPOINTS)
        print("OK %s: port=%d, alfa=%s:%s, dienst=%s:%s, http=%s, tb=%d, changes=%s, backup=%s" % (
            PATCH_ID, port, ALFA_SERVICE, _svc_state(ALFA_SERVICE), SERVICE_NAME, _svc_state(SERVICE_NAME),
            http_txt, tb, changes, backup_dir))
        return 0
    except Exception as exc:
        print("UNERWARTETER FEHLER: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
