#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-mesh-settings-v1.py
Legt die neue Seite /mesh-settings ("Mesh Setting") mit den beiden Kacheln
"Mesh 1 Privat" und "Mesh 2 Kalchreuth" (18 Funktionen in identischer Sortierung) an,
nimmt /mesh-settings als 20. Seite in nav-einzeiler-v3 auf und verdrahtet die
zentrale Mesh-Steuerung samt serverseitiger 409-Bestaetigungspflicht.
- Idempotent (2. Lauf meldet ueberall :0)
- Fremdanker-Abbruch (rc 2 vor jeder Aenderung, kein Backup)
- Backup + bitgenauer Rollback (inkl. Entfernen von neu angelegtem mesh_settings.py)
- Keine Zeitsperre, fullcheck.sh unberuehrt, 0 literale HTML-Entities
"""

import base64
import datetime
import hashlib
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

PATCH_ID = "mesh-settings-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"
DASH_PORT = int(os.environ.get("PREPPER_PORT", "5000"))

MESH_SETTINGS_SHA256 = "bcd0e37024af98a7f4ef5751f814457f2a639886946c15260ce9ea6d090c9dfc"
MESH_SETTINGS_ZLIB_B64 = (
    "eNrtfdty20iW4Lu+IgsdahFVJEVSsixTlnskSy67SpYckjzVPRoFAySSIoogQAOgZFmtiX7Y2Ih93d3Yp4nd2IjaX9h96af1"
    "n/QX7CfsOSczgUxcSMqX7ppLXywCyMvJcz95Ofmbb9ZncbTe94J1Hlyz6W0yCoONld+wxrcNNghdL7jqslkybGzjmxXLsiY8"
    "HvViniTwKW5Ob1kN3zTUm8Z12175Bx4kkeNzdsa9hLN1owSrWa/hGb7Rs2Wz4YxHjN612ZvIu3YSNgtc8abDfnT8wSjis2TU"
    "XGmww/fOOGHtbfZiFowTLwx4wDz4nwtdevFgBC2dcm/Eg2HoX3H81Of4EZqBj37Aavt+OBizvS5rb9SZeNjvskc2NH5wGzgT"
    "aoUdede8ccCHzsxPGnt9HwYyC66wsQk7jOIkTpwoYc4sZoQQZ5aEzZ/jMKiL52jm81i+GPV7+A7aP+PRNY9iaMsD2DZbTxr7"
    "HBri8AiNx9Oh7w1GCXbCfuYuDGWvf8PhFfZ8HU6YhIfVvgM8AIYbPzlRgB8RgyuM7Z3tre+fdjbZb9nLfQBuyEI+HAJmsF0+"
    "KWIUB72XhBMnAlpNsSseYXuANpPOOBL2Het7rhdxwjuR9zaAhsLAix18xSZeAlAsQAjR1neu+Afkktmk6fZZTeII4XntBd7E"
    "8b3g2omBCOxlGI5jwSN9wBYH2rrIWQEi6DtBwcZ+48CLp05CDFBTeNp7e1ZnLRiZM7GRd1dWvMk0BLoNQt/nA4Q5zl5Nb9Vv"
    "10mAJhOunoezYJCEoZ8WHiUTnzkx6+EP9dIL4ik0qh5xrOp3mNaM3/kgEhvqMQE6OChl6Qut21nk+16/GfF3Mxj4ysrfH56e"
    "vTo5ZrvMysuctbL35k3v4NUpfAxBLB2QFiAVsDOvqWenjxga1Xq9oefzXs+2V1bOT199//3hae9ob//w6Awq3wEBGbPCoDcY"
    "OcEVt7rM2gd+/PgfEN/AG1Y9LQGsmxU4S2bAaTd8MIq5rwrFfpj0NkZYZg8wzjbYiNXO4KWtSnAQiNveVlZki43Mb+1O9rHd"
    "yb66juff9lrb+PH84y9XyOOstd1ttfIlep0WFqJvIBqdllbGGSY86t0AJnmEhY5BTbCf6BHEbKvFYlsbsSQFwQPStRcMI0SB"
    "LDBxgpnj98LAv6WmZhHDV9xHfNxnyH796rj3/d6b3tnh83KMt4o4bhUw+qTVahWR2Glt5l4L/G22s/ca5h53WoXXAl0bW9mX"
    "HJJaZQhplSKh3fr22yc0+N8so7rPgO09oYJKjMJviwps5cXb4+fnIBTIuxcEAdiuRoOlWn4/0xlav7X2ho3lqIagAEE/5kS6"
    "wAscSVV63cfWiOr628RLfOL/41fHe40fZ9GHCfddBP63oKoTQGesF7+aOZGLxSfOe7axPmL/9/8gt7ODGZgXQC0+y2qMOE+v"
    "7AqV1pu0oYXzaMbLvnWqvyWRd3UlWDzjNH0s4nsMBS70EiZBL7UaqNF7gC9RhTCmf+ZooHo3YKAEXC8cP5aA3dcr0D71Uv2y"
    "DNrfQPHGXpDcoLKs/eVP//0sEXYo44+//Omf7VIa/OiABQPbADjfAK0Qgyz7YDCj2Yh/PbQraZmD97TIsognnH0u4t0b9wF4"
    "P/jpQHkePCjFLqhp9tLxE7DxXoI4PgQqSV8lQA27Db5C8EmI1obzhRg81bJ1TZMui//PxfxN33sw5n23HzkBeA0uf89qP+2/"
    "Kmfxj//c59EVjJL95T/9L7bJ1uHvL6A9gRwGfb4iGSReq6mQIj61SXXTEP3V6CCM2/KkED4COPAR+uylBNhojBro7EDI02qt"
    "tzbWW1vrrSfr7c56+9F6e3u902ZvR5H9tfCvXIUq9KffTbbPvIYvQBaF18+2DPwq9SqXMg358hlR8qoJLa1QSpKkSLKvRRPD"
    "k6oijFmIPZhQSxoOQtHnEsafDROIJ6JJ/ADqHEElUEcvOIRMiTPr4+9Xp6/PGvvRx19Aq/3rtSkPJxMiGEsLHH8uuUL3IVJ0"
    "cnDUOINORv7MdMxSouxNptyXQd+v07B8HvYRX5+L8zgMAv4ArJ9h+QBiJe/aSz7+Um5b9voMHN5ZAA6rdwVe7r9G5AvEfS76"
    "h+BSPySW48mHIXnhwYcqzNNcB9tg3+k66FdJgE+I5Ahfn83zSRROnFk8dPyHKJzjxuHp968OAcGy+sdffL/cHBxznCDYE12A"
    "AQmcEWc/fvwlvnHiGL78FcnxxaPpz8W+Ezu9ftTZfADm9872Guy3DGePG4fg0Dq+E00eOnsReJydQ/RaPXNRhdBfK7Yz5qhE"
    "9qj/ADS/3AeD+vF/R2KSKNMepZhud8TEhJjAAh4XMxWmzpHk+LVgXFc+Xx77+tzefpehDjBm9R7VmYPzxNoCwLxpPjAwLu/5"
    "3nW5ed6fE/hRVeiR1okOJ9MhIKDOjiAsF6Q9w/Whqe8kH+xFUtTRpehnzs7CnAv8L1qClvSQgA43XuCGNw+gBCEqaBCqhxzF"
    "JGq89IIb7pXPu6ZBOEbg2+zt+XNEf/s9Iv2FqP810f7wyRAZaRuB3l/HgLhxvxeESaX5LifIsajROHs3c27GMas9fgQ4f7yF"
    "/zxutWxUeRDygVAM/Y9/vuIPlYxXz/dO/k0JxtCfXQ1Bv/WcxIsfQIgXsh577dy6zi2YjjdO0ID/AwX2zl+dscODg+NlsL/Y"
    "ffob2pe/+mRt33cG43CW9CLHdaIH0GNfVmycYsXStdLlyED2AWv/OhTV15SIyxVa3Ovt/6H34+EfcKF0eEGEuOyyIRuGEfzr"
    "BSxdALwXxaEsrQWqwiUlL1f2j06e/9jbX6Yw86CzC0ngS7a7izS+XHl9ePZSWzW3CPeWsV5JOOmkr/VlS+t+ZaWHMEDddAtA"
    "8/QI+qjZK71zajT7AH07Pn7YPzk575238KM34U38B18f7Z2d984Ojw8QlPuV3suTt6fQ/Pfy8eDw4O0b7VmN/ux87/wwW4EW"
    "Vjj2rgDkY/Cn5IKuMMs9nIQ0P5CRgOJI1zspM9ZwWGyhH0bpOrZ4DUD8dHL64+EpwnB6foiAE/VXeq+O4dXRkfZqZQXYlPVw"
    "70Jc6zsx77letIsN2V3qAN9BafWJAQ3DuMmDay8Kg+YVT2rWm9PDN2+gO7lLwrKxkHygNiKezKJAl3lsDgDGPxrPqj0X8EXt"
    "q/g59AKCq86s4q4Zy9Zqp1tj5lVPt84Uq9Iumnl1s202RmW3X1HJ3Iej6twrnDtJOPEGvZvIS3gPW61hC3XcIONI5CeTKW5I"
    "WY2b8Kux6sL/LLbKZEHoE/A/9dyaXdcYGt71aN2/ZtvUyo2XjFg45UENWgG4wA1kPBAb0HYt2oAGNHNiNuymo0J4mu5sMq0h"
    "OHU2rDNcEguS3Q5WjmcR7znxwPN2iY/stOKwSQOqWf8IWKK3AGbEwVsfcNE/Am8rJCDQNPhe7Aw5DUyNPbrNwMmGIIZuRUuM"
    "gTrv/wwYpNH4oePWhhmkkiuxBKghL6b58gCghDdABW+Q2IzD2EisqBZ/P+DThB3SH4iKuvm2qKQ+spTnSmULiZsTPftC4+NL"
    "KuViqTyexDBMuF0FNQRKaD4s1LVuAch+GPo1V4gusrKty6ihFQRrZmPADWfGOODxdteUS6uMfMsNFP9TJhV1MAEAaFdAHgbA"
    "7RaqSw9YXFPV+LqPrkScRLX+rX1fIDWGvMsR0kAD4V5uoiulo9svHyAI/aWiEzj8qZLwYtwkVoNqdkXP+GIQBtBqynwGQsU3"
    "ud+tOcC53EGCDdbJeIE3tPvI1ks3+Xs+mKFcPj89RMt0vrd/dMhevWDHJ+fs8Pevzs7P1GZKVhuz88Pfn7M3p69e753+gYEl"
    "r7NremdbGlbDGwDCaPzs8Ojw+TmUfXF68jpt76eXh6eHbLy7xgMHAg53zbKbQ54MRjC2ml3Kn9g2sjHSEn5ftC5tcg/asv8l"
    "KUgayQsgbtKQB9RA/HkxEQURbOoMA9M6Dgd+GOsAzwckZX4njk2JUrxUkKdl+enLsUZhrAY535zuff96j/0cAkbB+5yELt/9"
    "ae/IshdWieXu1XAW7x6fnL42Ks3HGeHrK7Ou3qzRuQUu0uHpOXt1fH6iNQpt2Ozv947eHp6xWsrGdfY7m1lm/ZNj9vzk+MXR"
    "q+fntbHNDk7Y2zcHCPXZIcjFLgzdn7ncbV5rMQD+pwasjZwJ1COjY7WsuuZlmKAPwsnES2qfreB+beKR2UzytR5qNIUH9zlW"
    "U38vLKRo05aFCnh0VyrMv2Y7qYneENzBWhquiZ3b6MMQK5XrAWk20kpzqLisudVRZKKpBO3kyN+Z/I177D2yxm2Tga0B6G0I"
    "ZgDXfECbZXPfRyEuXnQxnoOuKKRrP+k021vbzfZj+P9m25Kedqf4rWXd55pT7vqd9uE+QxB+hbG5TXBMZCSuiAn+hOYbDD3u"
    "u7Ttuy2cEUQ7if0uvbSkPE464nNWEZATjdHHKiFQZh9F1KBBEY3rFNOqWIUm4rP2VahObyDsVy/u7XzjFwT6JUZnaDIlK9kL"
    "fCn3C7lFLodAXEzw9+TQygXWsqwjPKqSgAhxaMnxeaAWEeJlTnnQoQali51+Ew8bpDTuueFgLg+v6OxQS+sY0p1TCWmhQhgg"
    "JEKwGS4ETtpm34arL7pGwLNSeTcSAiEKU2ZJNtMBHC0nN+7uRVfFmZOMNGOoqKZY0pfAXTxQjAFftVmsy4z+wGDlpTp6qWiM"
    "mBtmCBPzTYSKi0vdbGBJ1KKEP1MWroFzBB4uqDeBY2ozGkus2qILJRm2rYsYNE09KHmLL0va7yzVfucT2odvcghFC6aQ7QS3"
    "NVnILq/cKancyVfu2DpOx6SG0kVns4G0Z2LFlbJ2MxNBEu6nTY76FY0Rwy7RFvDsBTLs5cX4kphXKiAVqFF7FKulE6Aaj6mX"
    "l/e5BjvVDXYe0KCK7meJsshBGOHRpw+8h3MytzXg4jqLnJs6w3WVvjMYS4U1xKFms6MXUFAwAxQLb7gLXQmZS6duxedMlmrQ"
    "rMFzaiRZXxfpu0u7oH8QKE3zCPksqShNP/r7ECcVelUo0XtN0bSwV2yyrJ5yTaBf9E5AXjK8dLXAAnFUrE5TvmWv9WYEANkz"
    "hH/GRKLGGTwwGCKJ7ov0Bk1eI21eZp6UAUNnYZ5Js3WXTPcTUzORDT4Ib3peHGKT8rRbM/0B32p2E5A7pGkLa/UPjdVJY9Vl"
    "qy+7q6+7q2dWwUAv74KBjUkAYw5Oj0ggckVmU3dRETV0KIAH95ou51P8UVOIsfPdzqIIZGrp8iMvTsLoNrdkIeQWisfzTCH0"
    "Ne8zMLEiprLx6XDyDF9SwhCAu6xJ0WtaQQ24ssW0QFmDaHUmyPBo6+RChsY8+HmsjD2toph6GjF0MZFKsqjV6qwmkUCgTAzj"
    "NwaAFFVEG7lQfhYtbhoKVTSdgSZ9HyC0jjdF+Eq8pQUQzFjh7eKyYhmhVBJMKUAtlpEl+0Kwf5J06nP/hjQZXWlfvkxXmlQi"
    "mvXxZuI3i7T3mZjhr4vGo1b30lyDwCnxdOa2lpvaFcjqecPexItjnGfHQEEyKk3I0yrborAznRjOHCq0U5XRObG48OlNDU72"
    "ydTGyu+E9ryYHHTyPwuQLzGBUREshYNPms/IzxKEA4nx2AHhSzFeaZTK0IvYKGLFaMI2Cl/oTHj52caoBEPzqF0nGAq2DF8q"
    "C42ThD3+PuE4u1gTEyLklc2dFcm5Z0L58FvDPg/zoWtxkgT9kEJMY5KzYhIHPL+symXlTI7pxvNb05EnRtWnGaq7pqCy0Hzp"
    "2ktZl+DoL9eZik0rRlLN+toU3iCcTGcJ1hoOib/VlDY+LwpxP8MoDoSZuUiV4aWwQ6blVIVSXVpWCuc/NSebfQOV9GeAZKB7"
    "ruJ7+lzUCDT21Kze6fq6nup1VOtG5EK1JFb7M88HKZ56IHC3tI5ZumxAWrNcp9sGFYpUos/xbDJxoluxk2EJojiDBH2JQYBG"
    "HirX2iV0QnyWUaYQxygAZXs+D2oKc1kBCSK8I1QKCAB3GSgApdg2g9GBag9jhDBxfHiF7abA2fcVnkU4Lu5ez7wNmSyiyhGg"
    "4eq6N7/VwHf64NhASW2nS3FLUFbMzCShlaTkGZhpA2cJ1dxQhdNgMn6p/2DSSW8HCSHxqbsekhzo/Ihfpe5Hwb2rg0tnXzTa"
    "BYfEmU79255AXalBkKip44IDntri7q6cLq2YQCetJ+PUci6WxMcUDrjQPNZmYHkUhbRx621w9fHPPmaWiUWehBqPfGfWT7ps"
    "0gYL0LGt+xVN78oONTP10P76fOwEQZJtwe6y1Rg3f0Dz9/OnKSg2JzQpOIy5ik8deQTyIFodfvxzlIcm4DfaZKIxF42f0kkK"
    "CYec9yzzcxarMZosokl7M97Mqxkg1CWhRVMwQz8pr6fbhLKKwPmAvt4wCidqcgAnlOW40QhA07pSQ0NRk2NPP+emUYRdVTv1"
    "FPYyS90Rpls6KuaePrFiJfqX6JTUL4WVCgM7UA+p9OQ8HsBqL3mfiE1HuEFSULlm7R2L1UnfMIViZWTv7RlIlamjCGAqnY64"
    "zsxn2/SsCVNzupaIXtClwHdd8lyui5Tfn9RzcyqZzs/t4kw/Bpy7cU/irWAbSrZd4txU+lBSEokMZUjJlX8V+t+0EoI3SyqI"
    "XbSoLIvf1FZZVAP0s6wBIA7uY/Pd0sHf0MJdNu0mqGFMvQmU35dU11wcEIKSApkZSWmP6o795T/+Z8UGRRzow1GMW1dsZJf0"
    "QoKTAFGgn1rhMxXZG4wwFVmXffxvWW6vuJga5xuWnuPi6+rQEXDnDY/w5AopSDosc849P+CjCWjNGHMZ9J2oaZX2DSye8Utp"
    "Ccn6ZtqyswQE24ncBv1gf/nTf2V9D7f0Yz6vj7+g4g5wT+HES4A7PFxMu+I3oe9jEiZM3gW2NcFDUEkJXDks3q/oSrpc1eYm"
    "7qv5RG/KWKQ1nIQmeAQ8cGu5KVDhZn1KOJubiqyUwiqBqpKTz5ARK9XGaqUjU8/a9KhtIl+h6VIFNekLMdOTuczVUw5acF8Z"
    "i6tRFOvIWAStVmV8Uih9obzzHoScE0vwi04FHfPsYZwk9XsH/RnZneFXRjzGaUvoZdeiwzef60XCv9jOZziT/+Bxn9WED0nn"
    "65QjmTgR2DNas9a8VmNvAnYtlIKgl/2ZLtWC6JDC7DTUM8KzLFCUYBsTEQu9Dr/vo9mnZJIql6RVMdSCHfibWviqth5g3GHw"
    "JUWUkAzCmZgpCBbbTcxJqcwB+zCLPv55MAZyf8CjlKAD0yyDq7FNJhV7ZiI4JmwTcXdZWxoaHliLrKhIHJhZJOgJgXA9EDSZ"
    "EVNaRHoNf2dRPAXAAsooCM858yWhvsK8cmCimlbeAOnzQTrDmQy1aLZo+UiguERSZv3k1A42WZxYzmlWUKv1fKxQpl1/1WbR"
    "ErrUmmPITPH5utZLV/zzbJEwBnhAQtsCIOwB6dgy7W9MGs9TpGUrJrnDERLOB0Wt1dOuVRPh2h6l6kXk3N6KobESivuEKrbB"
    "aXuE6kL92Xnm0bZnmK1m+xG0w226i6OsNS78A4KBwfMUwhXrJFaHD3ILViM+GPcw2aU787nEfboH7Q3w4xB0XdhX+W1xogb1"
    "ktjjO2n/cdKBmHqGKXspZyZDCEBHgX4appvODHbgZA5L+KliFQAtIZQ094TkjGFha2e6myKtqfBIlNZQqXeFNXZzGUMX9yNh"
    "NDFZWi/dNCj3O+BuD5ALiMCJQqIl8SvbSCx4SD+zkUlWUrpAhVMY+CNOnMkU285q+A4tLmcH9Ag5metq11mr2bJLkJLlaM1P"
    "/LtJcxTOaL5mu2gySlGWou2GNQRMT0Xm1yXr05asHGCUJbYKNuWGbtdB4dmfASVloV0ayjjHB1cOrveWpN0lMuAcTKuwCw7r"
    "PGMtmosiINRDLQPMBsig3JJwfebJHlTXV7m55ti7yumZifO+N+VRD9G/u4HbHNzZFLc57z4mkzPxAmhFvGmnNPlMoSjz4z+B"
    "5TXYFqJdK7uErniHkKjTsLqrYsCjZQMHk/duZgj9zcgD//GdDss7OurzjJjTBOJdcxpOfdDhNWOAGIi8gxq7BpmWgN/FnbMG"
    "4ZOoBsQnpWrZF932Vkvz/aYRv8bjtzjq9NAv4d8dF9GesgiNLa2bQ7x6j8hPaywBus716W63BP2kIJnHyl+PMzOWvNDIj94d"
    "NPslWeadcn0NW6DxAaYgX8g3GQUvFnJAfhCyr6wJ7HQzz60YguCkJIUhcRgl3NWqUH+7Jh9hf51WyfqxVgxGUqNW62I7erqT"
    "AjDSu/Zwb4HnXil1hlEa0N+g/SS+Uisx8FWOFGMDb1oDCECfGUcWofiyp06wRlx9bGiIyxuB2JJtEbwIZAKqxxvkJjZSb9Mo"
    "jlmwe0nY6zu3EEpZBeMyALcRParaMKi2isLZDWowLo2p6EaAXfao1WqXAwJfOmnpfujeqkPFeEQ6rt1ZMiCGZuX6c0DBfeve"
    "btIxZYi65CFlDZsoDuY9BM1T8Td3KG2UJNPu+nq787gJiqbZ7q6664gTDOMRdtMBxxPbuwik+XrEHfB6490763kYJKApGue3"
    "U8qggbNj3oDSe6/T8fbcBOWEJ6PQ3bXenJydW2Vn0kgj5EYCj3RgG56zk4fbdEa7XDsD67Gn5E07CZ76xOSs8HOGB3YeYYKb"
    "p5ij6xOsvBPc9ijFRK/fk0537WtHegt2ThiTFHrCjCLjihhj4d4WtYRQiC7I3pSEDt/MjQ4e7l+l+97KzgrJ+0NSMoDMj2uB"
    "8q/mBXXx2Jv2QGqTHuVvMaK6WOBGbg81yPcFIhKpAXMA6OZbpQyRrFnK1Qhjvsm5HGlXN7OibQFmPY5HQMlsCT1Pxh59oJHm"
    "o5KHWsJ4pOLmsqcGb1k8nlIN/mhE00TEjMa1vaMlZ0dBvma8qvvFbjrBYHjphAfdU5e/PgGERcY1qGp0sU9m+DD6f7CScnT0"
    "ytipbS7248EhnUCAiAW0sTPVUzPS9OWSxdnlWsxeYjetupCHmps6V5wu9ImnhYLxtIfmCv3CeNoUc3fDme+nk3fzMOUMaDVC"
    "NCH0m9wQZpcREouj9MJf6VYQeJ5rVRAw9lzpK5VUqSBcUqghbJiYq5HJDK2KyhRdiD66q3FXLn0DGOia2lXLxlgNtLmZeuhC"
    "Szl0WT484tHqSjgQ76qyZoy3j0EAlQ7Ud2YBqHh8b5kn7vCmJIkAq7I9h6bjtdbipOfgRGMFssSKVWxUQqnHd73xvFpTJ6KF"
    "tQvr7OT44BA3GtTUmojC9WVlbWQkP6n2c0t7U7JsrboT7AdTl0Artj2vGxrdp/bTbA/H1JWwgdjW/N6Qbg/pgTJDqk1pWLm6"
    "dWGqcqoGt3lYIl8SNSyDD1KQxab8m7ykS3ZLdZU56Z2ZT9wz79/Ind584ngQR1zRGfWSXmghEsVX1QhA4cqlOsnApaoFu9G9"
    "ClQz4M0SneGbjY5t53FLznz1/Qp9g3cRKCUAA9N0wDIzo8YKz+pk1aVjNH2/WnGo/kq0h56Z7AH6w6iGuJRdVDaAuoGE8b2h"
    "K9DyvCfLoygRi/uH4h4eDFKnjyluNGpWCy6oBbm/rK4Yjzq/6G6KdgQo6dnHfMfVDJCaQtF8SepU1DEwmFUX59iU0IgFWNBZ"
    "tXY945T1dbbVsusS3CWFSqV3RRBSOZKoz3zBdmu71fq0/BzVDkcun+mS3scneRXOgIifufx5ZzFerC6x8wGl+sD+e3sHZ/s0"
    "d4Vw0MPzvecvDy1K34YWCAZX5R7QufNsUgNbnathtQNv1xVJR66lF+NFg8gZJuk5uPmKOcPL9UVW93JunT5EsOPloX0YFJ/Q"
    "M9LFoVPAopkKDflOuVdSNikZbiqZah6rUuG9E2TH1LlIYsyeS39BNc+jsjdwQrPjEX8vepXPWEKC8TuAYwZGMqpVc8PQN5sb"
    "+t7VSGo1bGr+SHRf8Z1mJLAmyP27hRoKGR2zJ73YOzpiIqEwUxsvNV/oXR0ArQuAFumhnBbQ9VDenn8BnZPL3fs1lc7CZFw5"
    "Hpub5C0Xcy5K1LVRjvZSOKuzss2VRpWyDf1emhGmzG0pfv3wKpb52/Awvpg1ttnRqx8P2drqhDIgr66xk9Oyz1MnAFIG9P3g"
    "8JTt/wG6YQeHZ8+hxOtX56xdHQ6UZogr87zCm/lqSQrKcCilRGSTm1ulOqaSGVgv53dZ5hipmguiqpxU5fm8Zr04evv9i7fH"
    "P6L4nr590QVH+rs0S177UirC+c50adqvL53Ra4705lM9f03x7YcRHdOIjYi0t39yWh0zUB5pPIsRybCBwCx3/Kls3vUfObGY"
    "w8avOK0SONN4BC5x1URDQIvpVLypCteq4DPmGbC08lMxdTVVyl76/FoLXRbaRzFBkufdLMfwZWGoUKVETrQa3UUmDMpK0YyT"
    "RYZr/2jv+Y8nb88bp3sHe6dmrm86MdB4ppzrOSBVz6Zooldg0nkmzcDh8tGSjtjd/PAfcNR8+Vl5MY8sU9SF0RhPGYYhxI9q"
    "ElMsyeNsbbc6SWTlfH4Qf1KWRwpoY5/zaQ1iH4APvPCjI9xWsvcmy6EN1qYvj0TTjbjmXcL6Z7xy1bh5NfexhzeDGheE6gVu"
    "ONhvkbDduExQLyMu+MtdnqgXoKvlyu7w0wvhDWjGxXH6R0DxgGuw6Fed6eXSC7XM+7iMpvQbo4o3SKUpc7y4B4p2wHu4llob"
    "BnXmRFdxnY1v8G+2HV48S9cVK+ACbpzjmvzSkcFFMq24vNa9OQtuImeKK7daCe07CFzgQHOcPDC72Yd4t/atAO7bbyV4WtWm"
    "2PCfJvEpJpmFItHVbIKHX0rH8QnrjBQv+T4ZOVqHCMdxJljFzEFBXJFVMsv5FvRwUoIm/9H4aWLRxOMTMDAt8SvlqJHBqKxZ"
    "WM1KF8mhNFkFtdyKqUOY1ZvEPaTElHJV6WtthZUSczFq4owF14APGEY46TAc52r+HR1WDkM/bmIXMZWz86ltmOofyCtoW2Iz"
    "cd8MWnUFPCb1lwdH5MaIOst9E0ud2Z7V4i4LKNeknAkAevlX0QZGA6agiAE7KCfFdiuddbW6lbVcbTgm7V6I25U0L2o4rjPh"
    "C5WttFW31KloqfPQltQOEQJNnS6l5ud7x5X7E3MFEKsZE6w8yIFVxKznCIeMs5LPfUHs1tRYH/c1RrnFQAmUKpI1EsQXUtgo"
    "aZIuCCRTlJpEJHmEAYkciJXbYLRynXy50v0v+r4X2b6dEkOJgPywUL5LJdTIZihkPRZLopN2TSyCyv0uuy2gVbnQDsdsl1VL"
    "q7nbRBFrvgTnt/8MNSaskKZw3C5kMTSWdZYUrnKeE62LHPUCbyZ6NORUOo/QxhzvMVtPFrAhlNjFRXe7dVkangBScJ8HuUli"
    "7XNZsa/UWdpqvKhtQJFbht/Sl+BxS6e5WXajNWfSLRx3THx2xOyCXcL0HZkprLBWL0CkevMUGfQ1X2kZuO8sxr3SYeP2SoVq"
    "m8cfmXbRhG2ehgIlVFAmQh2l1Vcq9EWnSl90PlVfdKr0RUcO+G+qJHYNeZinLoq7X2S88WCxmWvyKvh8rrqYx7IFVlVQL8Ou"
    "nWp2LYBVxqWdpbg0Z8pMTu1o1tJ1+nkzCK+w6pSugRLxTZUthKIVzA1fPpG7sc1y9oYvS9vDvK0o1NWpn7NN2g20ZKOk6is9"
    "71FZrWq7V0G769UEA+Em5XlnIjrt5fV82fYqTWUvaQur4SzN/4FKuci6QIKleLeM/wwGhgIaByebGgPDk1LHVTybbFawbLL5"
    "iRwLLRYYVsIheW4M0XQlq0a0PC9bKq+Q5zr8THo24Z6/2VMJ6HRmxIt9H8SGVGE5Biweyvlr8F8OwFLOA1yanCfpsIjxdL5R"
    "vCZfqckHaYwgDOkhrbygFr3L7/03QlHaj5+fF8epJC/iejtmUsHqTfa5DfbYu/X7Bp4Bb5yp/IR1GpptLztpmT9fEL1ryl3s"
    "Atx8+2JXc3uZk47xUNwHkGvxjA8aL3DhqXGW7mPTJs6bYpXLQAm2RDPhwzhLEYEIbEgE4gIAPtLOODTHQJGlTn2K+mVgnkjS"
    "VM3ro39ARcxe8AoO1Rz+VLWnPs54dy37onVZGKJsjyrQ4gb+kAMVnagqX/vMXu/1We/5GV7faFnW0zi59TnzXJEEU/HA8zi2"
    "nq18e9cP3wPCP2Dy134YAeYa8OZ+ZZRM/DqejbibOBHip7UzdVy8RQ5+YU7yqyicBW73N61h+3HH2RmEfhh1f8M7fHvY2hmG"
    "QdIYOhPPv+3Gt3HCJ42ZV2/gZCOQl17Uz/hVyNnbV/XTsB8mYT12grgR88gbiuoAFO+2N6fvd3wv4I0Rx5X/bru5uRNe82gI"
    "qGy874481+XB/UpzEjdQLwC07xs3npuMQLlstqCyAp8OLKdj2J6+Z234zDY6UEZWaLVWRUsjN7rDqXvfue0Off5+B/+h9rv4"
    "z87PMwgchreNgTgf0qUZ6EafJzecBzuO710FDZp27OIsLIK/gyc1tzJwYFisRRCkPbJRO8O1hoFm+1HEJ+LNjUDC41ZLIXy4"
    "PXSGgx26nThqICA4vGarzSei5QnYxrusuebjbWxN1n6y6Wz0t0XBPvpT2bhR+DLkCVgL6NuRLBM5rjeL8bUGeXO7g12JIt02"
    "VIlD33PZbzY2NtuPHhlc1OadJxt9k4t0sJrhOIWM1lJMHtza5FBbAiMbaT16srX1RDXpPB5uuGaTPIrmtLn5qOW0nFyb7qCz"
    "1dlKcc8HzsARbV6BTUxbw4cd/KcBTID3r3NsYDYJ4m57GBEvtPN893cT7npODayx5N8nW4Bg+y5tvLI9Bv+/F1AMnMi9M/Da"
    "bm93Hs+hgUE/g8Y5CHcyyFqpBBryh503UPt+IdkZwGcusLWdSg5opyQJJ/RGQqq/SlUYvdHGKxhMA5QyommC0V4sZMawKiAl"
    "Gc8wpXUYYatzUVPdpGhm6vl+2oAXkFqsgkVREYjItguC+uTJE1NUH2/mhw+xyaeI7qDvPuLtnZsRQEPqiIMmwdFlQ2gORld3"
    "pqi1ndZGXtSePH7cykTN5VvbUtT6SXCHHqAT4eqQUFRFSDcfP3oE4r9IyeQQ81gTgEdKyel42irD02AWxdDkNPQI91WDB8C7"
    "IxQdY/QCpWmJBgRMxvfOo60NnlduoLU7www7w6FRv6SXtrvJ3e2slIuJMMwiUrmZHfHhJvyntCPRRElf/SftQXsgCkJUYVif"
    "TpmYYTTQSICc8TCMJl3aFDgAy1k0a4/ytkuZqC0yqJupPQWIBEukFE7CKUmDycmyOio7wyBH4c2dbu1ai1RLhapMW+viNtnG"
    "YOT57p3ZVCuvyDoaEE0vbmD6MFUHz2d3N7LOh4+e8FY/bYE+a9qSnhvbWoOIB1MLLa+RSV/FuF071coLRt3wgmF4p5sObKPb"
    "Zm3yxzSocuq4uV0uaZIP28NHwyc7N4CTBm2T7dK/DXyRuYekWZ3g9mbEIy66CmaTO9nG1ubjze1+gRcl4khbo5smClw7kefA"
    "X6gPHuqgmzj9me9E+BwrpwJi4niufkecbWa0QYbcUJRJnCt99FvbZaNPTTPQf6ug1DfTNyUa2xSaEge+SmkBYE3BgJ+usbGN"
    "6ax/t9C/EpqjzL9CHhkkkf9QAzqfuXO+BVJkawFTgz9/l/Jwe6tl2vsdLf7A6trPhUHTkk6abqK2pHXX5SZlHBl/eQGwv5ek"
    "0HeH4WAW34WzBB0I3XyaxkX6tXiW19DgbS1+kDL0EDnMFED7UavMWYpB8YaxRwFuxMHZ9a75zpJej/LAcgaZusQghmLAWYwm"
    "hWPqDDF6ELH+2AML5EwbIxA22mMukUFWaergcXICVYahnVSlxjcQ309nSQa00wfyzRK+E6LZSm6BKyQbAGQqjM2qg+Eb34kC"
    "m5tZic5mhddW9B2qvZ8iImk84l3WEIMYM9bh6XadISDuTkmNZe0UhycN6g7ZGC1Y2NaGWXQ9H+VEQTqMGlypI2CAJbDcpek7"
    "7rLvmIY9Q7RE2GdydLvVf7LdXqIpNfDMGaFfGHL9vtbBgMwAPvWHoLbf9xd7Ohm3d5BPyfEhPu6SwSmLywvw/hPTelSCyPnj"
    "/mMZ8Yeu4zf6VxlHDr333N3xgpgn5uxNdNV3ap36Vr2zUW8+3rZ3jOh/CXWaizYoZvwARt8FgQN2NQFqYp4LQ4Fr35cLW5VX"
    "b4atHVLhSvFu0ryPpnlT6ITNBBdm5LjgkYG/hwoUizPCRKuO/21u2RpcbNS506ZBTG2r60IRJOo1p3f5+RNdT29qdVXUVKZH"
    "dRzG4L6U2JElLYcWM3eflAQ3Yr7GdLHMqJtqLIQSM5+a80iVhl+H2Yw/PglmchgKblNxDHlom/EI/H1jMkgv4gySB81p0Gce"
    "uGX+RZu8+6frNCv7DLMlyoUJHg9qag+k2kSFs7BN+OBMeY02scuZ6Dp7NwsTtfEsvRSctlPiZINMhSBzA6gLHPF0LtutyAyM"
    "KXJx45fKPq1S5l5qZcTOySxBtZmLc0XLFpuWyd8WIdoZXfUGPq4rWPibUmhif2nOa+uSMoCJTJqWWAoCDzDuOdmZRnruZ8+4"
    "D9Rz39fFBcCcPHVcF8uue2Fte8F1wJjKBq/2G5sXf1MWWu2dF1POZ1whmHcDkrjZYt4dSFrCaKncBUrot1W4YUnhQzuGrY7q"
    "yssfBuW3TmQrJVNxov/SSMCTRHMuPxFpNijxNBNekwRN5GI0hpcHUHWpDsOvPQ1p5QKv+Z3xXWs1hv89W42frov3z9boRAKK"
    "QhLh2V5c4KfHkissMHUiXl1h6xuaMQgzB0hHNIle5phE2QyyGE9hDSBKj3ctEbNQom/r2ff84y8oWQkILZR5tmbPyfa4uFXr"
    "mcrljAcxVJv6DR4VV4eYKXeWvPvkwWOGOM16VrzVoTh2kD/STygFRidrT13vWmsVCuJRE8xI0BAZatNHTO6GT8/WFrWAunOZ"
    "YjjfsFRzdCHGszwGQGtYz1bdphwu0gfqLmhPYNWqLF36UmjjrJH4BsgYeU6DPiBWWBliyBVkye0UpIf0BPgzltbMYDSej2qQ"
    "t3ybORwITxhwI0m+sDSoITH40vLrNKDlkFKkE8b8RSwIPaRDwf35wzZwq+5nWpVEE80tGimFwvMGuiTtV0suVQG5F/N8lqav"
    "lDotJpcX5p0U47gk9zyZQfqaXf1SlqJeZncQ/FtSgJognNnLtGdCpcxYvSx7CN1Bs6iBQo8pxGhTquCFCoJSeRDtkoR8uNXx"
    "wiKHDzeMoCHNb4ogt0OpTKX05pkA4ZgUa+ieXcYByMyUw1MXYgRfrNjHz+F3z9QEeTlJF94WFpJar6ioSktTSGq2mRMJXM5B"
    "4RKggl1LCNRVlznjBBrEg/Iuu8obUK3B/gyc8kAqNPGgq7N+EjDUBJhEHx/yQp7a0qfrorLReGGQC0aNyW6e7eOdCiP0pdMr"
    "5fBiiPaGXai+GuttjSKtqVFkLeroJw6hdWT28mhRJ+uSW7QSeX1SvIxAl2PzkJJwxFWmOuGDy9Rgl/W8T15f0I2STiEy9pyP"
    "fTufHdOW21Z+SHetDCJvmhS2rfyAu1Zq6jrHmo1HHq+diNFBUagqErw0e9jWq+NX570e++Mf2d39jiz35vD44NXx97jXcOb7"
    "6q2I1yl7JB11Q1fq0Of4c//2FXhKk/g1Flmz0xrnKEpLVKFyWr2z2WSJWlBKq/OTuPNuUSUsptV66amMmHNrYTGt1sl4iTon"
    "Y63Gc1yGXQZ7omBWU+zDmF9xn8pgHaikyM4wXBdfapRJFnjYvpP7RGvfiHZtqWt3VoTnS3s+cMJNZnWFfjHHL3DH2ppRhsT0"
    "2JkgddfS7SJr7DuI5SBo/R1bY/iAv7tQl4Zzb4J3GwxOw5u3r7R0zQI8HLZIPJGO+d2MR7dn5IGEUW1NLnZcaHpu7Tv8+90a"
    "xNCZT7P2HfzBdwIAMXJsGgb0DUlDU8bn2hsVjZu4QaAw8jVqafdrZKXctJRqqbQYOKF4Sh/ksGRw8FGBjGVFKrGKssK51IuL"
    "SLSqOPc1bEBHNoLSzGLrb74ZNGVolRbDxF8IRY430oJI8L3jNaQ1RGFraT3ozEZwmhTLUg0ZCGfQevGBnCfQembf7CIkrnq2"
    "kUC1tDZ9dtWTHA4OmPjyyIuTZhJeXfm8tiZ9xrW67EjDUxoJV6BKfNewJZ1AdfsJtgGhIG6+FzFjSRtyWU81koaXHsrLy/PX"
    "R3gwmQBLlf3v2EMC7bRaly2KpEk83Qqa2fBxTTWqgIUxA/C2GRM/x/V5er8j79stk+093wfZ1jSOkAk5ZWYK18XapL1WX5t0"
    "1i6bwzA6dAajzHxNDHzHqXRltzfvaN8XKVnyvxARE1sbJNT67W9ZRll0WXO8DqMnm49oyjw3bCluSutPn1JHLkUiNZZXmOgV"
    "Ej2y2jibh4oTHI61TGsqDEtITa0FQOcU0qU2hpP+z3jeHa+WrxWKFRE9tu90rQwq2d5h9zkg7jX5mU3d+ch+K66t1iQIq6RA"
    "Z7da29hWDuFrxLiCa/PlCdOA/va27hnCi7PBaJZ8uIJB4k1lRKa1ou3BNRaytjWcCqnThd9h8CKoA1deA+leBBKLmSd0J8p0"
    "C2W7aZ17MUrh9eQGg/00tct5gc6H+NRAf6TyklBig/SqNf0WTslc6CmV9aQuX9cMNyA/B0TKKeQ7lTWTXs9GDS26xjRleNFe"
    "nuOzlQRyTbLSJ+OiOyFCmmwHlVE6xyfnUZh8cPlEkNuDcCFgIMxTvEeORwpV92KmYN6Y15YewbLATyNvHuT7GUHLIBYkRt9z"
    "PjetpHYju0iWhXgrlXab7BXGa+zjn/vwukA7BmaDrpjlIqewuKvqRzyXEjSViemyWglXLL5CdojBYk4ya3uB78yG0WzE6+wU"
    "N+seeRMP9ABYJq+vRLepNAdhXjPujgv6BaW4zLOkRFNCvN3wlIRTsnq+mYhPwmuutySNOuBYiv5OTg+oiIgESjWPKm2K/2CI"
    "Hg7ZtCl0AtsFN2VNAQYmVn2olYA9DePkhxj08Czy63QvhIRaTodQCjPxMWViuksBdAReprCmwkV5uKPL7tb0yxnWoFz+cgbw"
    "itZy516wWHstvbQB4eiyH85OjulcSHDlDW9rBJw0B80E+CozIhEYEXVAqYld1PIlfs5K3Il81qBCm+JXnaYuuuzne7I80tqY"
    "eJJ3Qgjbouczl35NXV1YL9GX4nVt3Zl66yKHjRzsujApazpK45G6PBZa7RpNd8ElzffSVT+0C2C7bJgeUiliSPMggYfgUQ6e"
    "uAUvrgBGwreUnjgcawZdBfDqa+ZhaB6X9jKLANe+50q9JMKk4hDBSX6L+0ifO5iZTRlV/EqjXgvHmg8i9GcR4s3WEwNi4+pT"
    "DfjM6K4YBwKplj4PYk5caIlaHkRIfQrmCxA0yefwKNK1Y+f7RmR1yqjbKSFugcidHI3n0rqM5ql5AQUF+j/HACnBpLOQo3c6"
    "TtNummDkA/j58LzgIx/xS36vwgHdZIyWJMWUDZDA2xJQ8gQYYN6wjAK8gM1lYNQhPObJhxsejYcapLwcnHvj+b6Cgcsh0EaS"
    "l6+7leVgr8arImuG2FReC5hVPn01JudB8UDMzVHmp+ll2ssobZrpRlHXZTuvfB+od38dWmzRyFAL/QtQPOnF0TceB1cEdI66"
    "hJnVDNWTXV6Nxsdee7AO+oraZRnxrpbjr2nZ7/PilIbg4BcfXsMP9G45YUVMLgBiM9m+1uZZMZrg101x8XU2R5qY8zPwKtHc"
    "ZtzC5XhBjCG+mKpEDFeWoBlHm+mzOGJjBqM5g70E7G0fcwuvpfO5GXWwtEikVloYPpllxcRxIrLNxkk6V2yWWnby9WHzqQ+e"
    "rJ07t6pNypbNrrJqR1irWs9mX/XZOrFUMI9tIEwYV3INRrga3yBbpw8K8wB04Z2khlqoBL7pmgEVvEyFwjAN8KGaV4ojg6bk"
    "kout1l6WGSTYay14RGWbxiDY4snYpih+qZaqg0mtC7JU2eyYGUOKmaaSGNKRfeysMA06bNCWIe5DCIrTnyklsTPZUgETsrd7"
    "G3t+ui4WH7XdmXJvJd7QVHolntzviNPlc65VJ5ACL+lh8GjejCgLo/cezyLec+KB58lL3CCwnvrOgNesp+uYF+HpP/7jusw2"
    "gdFqcRfW2tNvGg0WONdvAwhpWaPxTEsCoF5TAgC1D1Vfn4YCjRmWsIzyWBiXpvWVWfXtB9GUwJq+XI3XyGiT9rhbdt66+MjN"
    "LZuP2s/+3//4L/9TzOrIMP7pOrydsykBT7yrLQlyllauFAgDSqvh6QbVbOIVN2w+YO61ZDPDgu0FYiFRgbYvn6LQ57vq9qtn"
    "i9rAU+CAIhyGvt9X5LlT+32LXzvm17KtEUiqOR2rTfwKfJIeBb3rOX54JTdZUcldCwVL33YFcWj/Nq15LnaiLOgvxwwdvW/Z"
    "QukUMrBIZ+FYIDY0BnOGe/8W4T+bJzXq4pxqWeWpXghnO7HQdGH7oAWtB26TMcARZsF6ttfvRxzMZVC6PWa5vTdyrtdo/2Qs"
    "9smUTPBWb8TR/zXEV6iN4s6NXWTzTF8C2+7klIxdtafqm4OT5+d/eHPIUDc+e0oa0gdvEVgVd33iNOKzp6goMI9YBFZ4V147"
    "a2ovLIAZS3eta4/f4FV9FpOb/HctOmGy6/Jrb8DF0ZM6Aushaw0cEIu22RptvnqmazLULG9AuU951Dhw4lE/pJ1MomBWFaRZ"
    "JHTR3gBOxSDQAhhlU5OQq/9DrjpVhFYQQQqbZOtkeuaaM53mEyNd+WHf8RnQB5z6o6PDgzrr/XRy+uPhKWZqPz0/PBBb8aNw"
    "wobASGN1wSF4OtMwiCFqRlKCxagrH0hsizPvj7XTHIyWEUOS/bVUTh2Ar4lk6Sm7H3cL+bvIYC9z/QGioRfOEopTMltfkgEQ"
    "SqjR1FQtzKIFzEKChK4uYXUn5a38jcZpWypZ0YX13AHpaaCLDBqVcldZQdiIwbnmVlW2oGhuGny8SRLeVeYaSgdhGSypQk1x"
    "OwDZSmiF7tlCC7X7SOQMM0YL3gnlv0q7QtKAn9abRX4vmvnQB00GNOIswVUZZespzepy/j/evbC+PzzHkxIVLIGeFnh3D+IK"
    "WWcpxoikn0ZrAwXfzv6VEVVBemeFY6srEkIBrmmqAJ7xDBFS896mq6LnEqwwg1MkmsJ9Xcfqw0gn3K8HU09UyxNQZQovyfEm"
    "lA3qM/tTkWedYXIykVGs8Sb6+Ocheh04KXgFUjLygW0DCzG72dpY5r4Vuhxd3QIOiCMrV4s9H60LneyquNcEr0mvy3yDIn+/"
    "REdpFj7aQ4aExx7l9Z+UC1SdJSuthXvMzEp4Ump+HbnasEup7bKK6Q3bFdXkkkSuu+wC7nldpvOH+U7TD6Xd2nPFHGdTS8Ra"
    "KMAeYp8ujnL5vx3Zl2tQ5Sog/WZKp64IcBF3gSagqZMHKwKq9e96QOoBgY1PUAN4v8m/i9jfVsSEANSrZaNucn2lfBl8Vnnb"
    "yspSCIDIL5CsonZRsJfYRBezuIILSAOGqA3DpF6vjrXxNsQZcJs8naxLpBks5G/1TC96EZl9VTJg2TawKh7Q6fVwpgIetTHm"
    "ms1lhk1GEbAMgN48p181MSG4q1/sJG7w2UUQgHgi5tMHvW/h/g0+CQMxrCalQVKRShYQ6X3r+Tv/P1FsyqM="
)


def decode_mesh_settings():
    raw = zlib.decompress(base64.b64decode(MESH_SETTINGS_ZLIB_B64))
    got = hashlib.sha256(raw).hexdigest()
    if got != MESH_SETTINGS_SHA256:
        raise RuntimeError("SHA256-Fehler mesh_settings.py: erwartet %s, erhalten %s" % (MESH_SETTINGS_SHA256, got))
    return raw


def transform_dashboard(src):
    if "# ===== mesh-settings-v1:" in src and '("/mesh-settings", "Mesh Setting")' in src:
        return src, 0

    out = src

    a_pages = '("/drohnen", "Drohnen"), ("/sonde", "Sonde"), ("/karte", "Karte"),'
    r_pages = '("/drohnen", "Drohnen"), ("/sonde", "Sonde"), ("/mesh-settings", "Mesh Setting"), ("/karte", "Karte"),'
    if '("/mesh-settings", "Mesh Setting")' not in out:
        if out.count(a_pages) != 1:
            raise ValueError("Fremdanker dashboard.py (_NEZ_PAGES)")
        out = out.replace(a_pages, r_pages, 1)

    a_grp = '("Funk und Luftraum", ("/funk", "/sonde", "/drohnen", "/adsb", "/mesh", "/mesh2")),'
    r_grp = '("Funk und Luftraum", ("/funk", "/sonde", "/drohnen", "/adsb", "/mesh", "/mesh2", "/mesh-settings")),'
    if '"/mesh2", "/mesh-settings"' not in out:
        if out.count(a_grp) != 1:
            raise ValueError("Fremdanker dashboard.py (_NEZ_GROUPS)")
        out = out.replace(a_grp, r_grp, 1)

    a_inst = "# ===== /sonde-page-v1 =====\n\nif __name__ == \"__main__\":"
    r_inst = (
        "# ===== /sonde-page-v1 =====\n\n"
        "# ===== mesh-settings-v1: Seite /mesh-settings und zentrale Mesh-Steuerung =====\n"
        "try:\n"
        "    import mesh_settings as _ms_mod\n"
        '    if "app" in globals():\n'
        "        _ms_mod.install(app, globals())\n"
        "except Exception as _ms_e:\n"
        '    print("meshSettings FEHLER:", type(_ms_e).__name__, _ms_e, flush=True)\n'
        "# ===== /mesh-settings-v1 =====\n\n"
        'if __name__ == "__main__":'
    )
    if "# ===== mesh-settings-v1:" not in out:
        if out.count(a_inst) != 1:
            raise ValueError("Fremdanker dashboard.py (install hook vor __main__)")
        out = out.replace(a_inst, r_inst, 1)

    return out, (1 if out != src else 0)


def _chown_fmg(path):
    try:
        if os.geteuid() == 0:
            pw = pwd.getpwnam("fmg")
            os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _write_atomic(path, raw_bytes):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".patch-", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
        os.chmod(tmp, 0o644)
        _chown_fmg(tmp)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _sanitize_journal(text):
    out = []
    for ln in (text or "").splitlines():
        s = re.sub(r"(?i)(token|password|passwd|secret|api_key|apikey)\s*[=:]\s*\S+", r"\1=[REDACTED]", ln)
        out.append(s)
    return "\n".join(out[-10:])


def _journal_tail(service, since_ts, lines=10):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", since_str, "-n", str(lines), "--no-pager"],
            capture_output=True, text=True, timeout=10,
        )
        return _sanitize_journal(r.stdout or "")
    except Exception:
        return ""


def _journal_tracebacks(service, since_ts):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", since_str, "--no-pager"],
            capture_output=True, text=True, timeout=10,
        )
        return sum(1 for ln in (r.stdout or "").splitlines() if "Traceback (most recent call last)" in ln)
    except Exception:
        return 0


def _http_get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "prepper-patch/1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _wait_and_verify(port, since_ts):
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 180.0
    boot_ok = False
    while time.time() < deadline:
        try:
            st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
            state = (st_r.stdout or "").strip()
            if state in ("failed", "inactive"):
                return False, "Dienst %s Status=%s" % (SERVICE_NAME, state), {}
        except Exception:
            pass
        try:
            code, _ = _http_get(base + "/", timeout=5)
            if code == 200:
                boot_ok = True
                break
        except Exception:
            pass
        time.sleep(1.5)
    if not boot_ok:
        return False, "Timeout beim Warten auf HTTP 200 auf Port %d" % port, {}

    checks = ["/", "/mesh-settings", "/funk", "/sonde", "/api/mesh_settings"]
    codes = {}
    for p in checks:
        try:
            c, body = _http_get(base + p, timeout=8)
            codes[p] = c
            if c != 200:
                return False, "HTTP %s fuer %s" % (c, p), codes
            if p == "/mesh-settings" and "msCard_m1" not in body:
                return False, "/mesh-settings ohne msCard_m1", codes
            if p == "/api/mesh_settings" and '"ok":true' not in body.replace(" ", ""):
                return False, "/api/mesh_settings ohne ok:true", codes
        except Exception as exc:
            codes[p] = "ERR"
            return False, "HTTP-Fehler %s: %s" % (p, exc), codes
    tb = _journal_tracebacks(SERVICE_NAME, since_ts)
    if tb > 0:
        return False, "%d Traceback(s) im Journal" % tb, codes
    return True, "ok", codes


def _rollback(backup_dir, created_files, original_files):
    for fp in created_files:
        try:
            if os.path.exists(fp):
                os.unlink(fp)
        except Exception:
            pass
    for fp in original_files:
        src = os.path.join(backup_dir, os.path.basename(fp))
        if os.path.isfile(src):
            shutil.copy2(src, fp)
            _chown_fmg(fp)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30)
        except Exception:
            pass


def main():
    dash_path = os.path.join(APP_DIR, "dashboard.py")
    ms_path = os.path.join(APP_DIR, "mesh_settings.py")

    if not os.path.isfile(dash_path):
        print("FEHLER: dashboard.py nicht gefunden unter %s" % dash_path, file=sys.stderr)
        return 2

    ms_bytes = decode_mesh_settings()
    dash_orig = open(dash_path, "r", encoding="utf-8").read()

    try:
        dash_new, dash_chg = transform_dashboard(dash_orig)
    except ValueError as exc:
        print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
        return 2

    ms_existed = os.path.isfile(ms_path)
    ms_chg = 1
    if ms_existed and open(ms_path, "rb").read() == ms_bytes:
        ms_chg = 0

    if ms_chg == 0 and dash_chg == 0:
        print("OK %s (bereits aktuell): changes=mesh_settings:0,dashboard:0" % PATCH_ID)
        return 0

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts))
    os.makedirs(backup_dir, exist_ok=True)
    shutil.copy2(dash_path, os.path.join(backup_dir, "dashboard.py"))
    if ms_existed:
        shutil.copy2(ms_path, os.path.join(backup_dir, "mesh_settings.py"))

    created_files = [] if ms_existed else [ms_path]
    original_files = [dash_path] + ([ms_path] if ms_existed else [])

    try:
        if ms_chg:
            _write_atomic(ms_path, ms_bytes)
        if dash_chg:
            _write_atomic(dash_path, dash_new.encode("utf-8"))

        for fp in (ms_path, dash_path):
            r = subprocess.run([sys.executable, "-m", "py_compile", fp], capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                raise RuntimeError("py_compile %s: %s" % (os.path.basename(fp), (r.stderr or r.stdout).strip()))

        if SKIP_SYSTEMD:
            print("OK %s (skip-systemd): changes=mesh_settings:%d,dashboard:%d, backup=%s" % (
                PATCH_ID, ms_chg, dash_chg, backup_dir
            ))
            return 0

        since_ts = time.time() - 1.0
        r = subprocess.run(["systemctl", "restart", SERVICE_NAME], capture_output=True, text=True, timeout=45)
        if r.returncode != 0:
            raise RuntimeError("systemctl restart fehlgeschlagen: %s" % (r.stderr or r.stdout).strip())

        ok, why, codes = _wait_and_verify(DASH_PORT, since_ts)
        if not ok:
            raise RuntimeError(why)

        st_r = subprocess.run(["systemctl", "is-active", SERVICE_NAME], capture_output=True, text=True, timeout=5)
        svc_state = (st_r.stdout or "").strip() or "unknown"
        http_s = "/".join("%s:%s" % (k, v) for k, v in codes.items())
        print("OK %s: port=%d, dienst=%s:%s, http=%s, tb=0, changes=mesh_settings:%d,dashboard:%d, backup=%s" % (
            PATCH_ID, DASH_PORT, SERVICE_NAME, svc_state, http_s, ms_chg, dash_chg, backup_dir
        ))
        return 0
    except Exception as exc:
        print("FEHLER %s -> Rollback: %s" % (PATCH_ID, exc), file=sys.stderr)
        _rollback(backup_dir, created_files, original_files)
        if not SKIP_SYSTEMD:
            jtail = _journal_tail(SERVICE_NAME, time.time() - 60, lines=10)
            if jtail:
                print("--- Journal (letzte 10 Zeilen) ---\n" + jtail, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
