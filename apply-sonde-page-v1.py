#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply-sonde-page-v1.py
Legt die eigene Seite /sonde mit Profi-SVG-Grafiken an (sonde_page.py),
nimmt /sonde in nav-einzeiler-v3 auf und zieht Sonden-/T-Beam-Details von /funk und /wetter um.
- Idempotent (2. Lauf meldet ueberall :0)
- Fremdanker-Abbruch (rc 2 vor jeder Aenderung, kein Backup)
- Backup + bitgenauer Rollback (inkl. Entfernen von neu angelegtem sonde_page.py)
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

PATCH_ID = "sonde-page-v1"
APP_DIR = os.environ.get("PREPPER_APP_DIR", "/home/fmg/prepper-dashboard")
BACKUP_ROOT = os.environ.get("PREPPER_BACKUP_ROOT", "/home/fmg/prepper-patch-backups")
SERVICE_NAME = os.environ.get("PREPPER_SERVICE", "prepper-dashboard")
SKIP_SYSTEMD = os.environ.get("PREPPER_SKIP_SYSTEMD", "0") == "1"

SONDE_PAGE_SHA256 = "744c30ea9fb8de0b5eab0d8e20d90d8fdf87288e08080976eccb647fbe5acb00"
SONDE_PAGE_ZLIB_B64 = (
    "eNrtfV1vI0mS2Lt+RW4N+oY1TVIk9dlUS3tqjWa6d/rLknp6dxsCUWQVxVoVq7hVRUnsvgbuyTBgwH7wwX40DNwPuCffy8EP"
    "u/9kf4F/giMiPyqzKoukNN17Z8ODXTUrvzMyMjIiMiLym19tzrN0cxjGm0F8w2aLfJLEWxvfsNZ3LTZK/DC+6rN5Pm7tY8qG"
    "4zhZEvvBYOZdBe3ZgjXos4WfrZuuu3EaXgVxwM6DMA/YJmWyaZizt2kyDlvnP//Y+jH1xuF1ELPxPEjZ+yDPg5TKxWwe++yi"
    "9SzwpqyR+h8p1e1vtNhP3mgSRKzbZy/Dm6B1Ts0+Zue5l+bjIM6gidZJMo9zP7mNWaPT2ez22LuLE7eo2+uz50kwCeIZjiTC"
    "obDGRTCdBamXz9OmyL0NY7/JXs+j6Cr1/Ks0iD8GTfYivoFBhkncZK+8u9Z7KKQ1vdVn+63z4DpPoHjrOM6DOIYfZ0E4mtwi"
    "IOC353spa7xNIi/Frl0cPU269TK5Gs5HE9Y4/3cvoWyTdfc77ALgqfWw3ZdwgSnn86zJnr067e13Wj8n6TBIoY95fAVN9rYn"
    "m3s++zlII28+zq7n6Q2AtXF8fT1nPzfZ+5fHr1tn5+cvmP9s2mR7opvjKAoyFsYsTxet4G4UzPImuw5CWMe3kZd/nHgRALjJ"
    "OiyCAaZeFLDnF69etk7jPMzDAEYThwE7DeNxNM8yBj2zzTaiysZGOJ0lac58Lw/ycBrI70k+jZiXsQH+kIl/gPWWv6dePpG/"
    "k0z+yv6IA9iSn/kkDTzEUJWAXWzALPobDP4bp8mUfUximMk4YaLM7+H7BXxTicGz07OXL14PLn7PDlVOwzmdp8ks2HwGYAxj"
    "x93gMGGn9A9gQb9a+TVU3tj4+fTs/MWb1/DtGPvC2Xj+5tXp4OXxBWRtP2nv7Ozt93r7WyKZanS77e7OTqe7JZOPX14MXmH5"
    "rW57b2Pj5ZsfB2enF6evL6CHwTnWAET5ju3vbnc6GxfPTo9flfL3VO7xycWLn08H71+8/v7Ne8rrYdXdzsb56cnFmzNMaTiv"
    "nSZzXr/Bv/TnnP+lP+/xL/15/R4g8vL43euT54Pzi2PsDas7P/35X6ZT2CXDdD66Zn/6Z/YK4A6LAwiIH3/+lxhQmX6f5/M8"
    "v4KtCwgCkz/5CaqrtWy/TEbXDXdjcPLDj5D+yfGHQGzyidMnGMMAhl4WDPwwFSmfNzY2/GAMxCoeh1fzNGiIGoe8vCxOny5f"
    "OsDNn0TxMACk+P5Z6+3Y84kAPfOyMIPt/hG3bxxmrPGxzZ61Obm6CLI8c9vsfZiOc0T7NqI5NqmwDv+7DfMJo6kVafhfOGZi"
    "cAwajpOcZmCWIdSCyX9QM78EOGR5KufllpuUM1ynTQU82ahM4K3aMR3/m3lZJiA9kHUaApy26Q596AD7bF8FeaPol/eDo/aL"
    "wmkAJDiGpA3tK8naON021Iq9adCQ394ww38bgwHQ8WAwcF05rjTIkugG+uGAMhBBDLVYgUrvFRDbpjUzZiVXSE1qVml1ZpvS"
    "H5IwbmhgBKyOgFJ8DOI8nU/b/tBRc4IuALPjYJTbpgNZuI6cLrZlwTpAQD9IIpN5frjT7rhVvIUG2sFdMJrnQcN5e3b846tj"
    "9ocERu5Fg2niB4fvj1867tLiw3m2GKheOp3OivLZAuhCmsTJPDt8/ebslepgBSpqUIVmBbSAFQACMMi9IZxoDUgvwKQ6Vs04"
    "J2enxxen7OL42ctT9uIH9vrNBTv97Yvzi3PGmZwouQKyWFTIgjT0InZx+tsL9vbsxavjs9+xn05/B1BdzCi1CWdO8MfBdPKR"
    "Qdsvm4BTQObw2OG5WlvjMM3yQZ6JgpGnf029uwEcuoOp9u2HUOK6kjIMvBTIpkjWOqAW4fjWO4gAXbRPvQtKuAmiwU05YVLT"
    "9oQT7GKmwJiIecaCfzImgKwVTMDSnMrVBxRKnmswhr3BXry+OP3x9ExPz+84XF3elFtZarnCcOyd/ra0wqF/N1CrPMAJMTiG"
    "tXUXK+I67i9BIc5tBgYahb6cjY5F7PjdxZsXr6HFV3CGA0A1ZMNmX797CVARKKKlaA0X4NNrAI87GAmgTuYSvDOgEYPJzKuu"
    "Rmmd6BNPF/5poojCLoFYv3ApBLQGMPdiNRQIOUSajKZpW5f7dQKgrPbxCxY8h604HUxgUybpwlhw6Mmy4Mia5LkCZpaMBrNR"
    "XiD6aOKlV7jBVIrWZBJHyJ+rrNtwHA7SLAtFa8MpTBBWXvvEFdc+JSqoJRMHTpCNGjdeJCinILHEqLchy5sBmB086qAMMhx4"
    "GLEgygI6P7Fik/1xnuTB4UU6D1Sr42k+iOdTLNBkfjA67BYHstZS5fh0/vL3/2BhsMZw6o2jxMupxw2NGUIGCKWHdpiNgf+E"
    "xRu7JjNUaVnyBcGIHR6yjrV0w3nkO+wRUJ+8kYKk6UOzrlsebQOKtR0QxIiXCEYo5jljx4WKY7edBrPIGwH82shHN1eec8ZA"
    "JetFMsnAzxFTFQQ1UcTKA4qWpBjWVj9QRMIfQL2nswaHKDQMVOPjYdGou/GQRtTa5x+Bvg6DqOHnYsjGWiJzB8vp5+38IzF6"
    "LktS5hhrw8uAlHFyen7h2Nfz1en57+sq1dfRqohEqoYjUJmrl4iKaqjOlwmg0CQucoCw4htCrRkQhXsivZ8j82lggMqLhhFm"
    "6qDWQaEGYQfDo4w9yhC9oV4bcHeMy4ko3340bbNHz/uPXjmAFNBJBeVr61Yq3QvRJx6d8nEgGRw4j/MuHTRdOnh69LtXCHTf"
    "A+H14o+oxwAuCSW5t0EYoV4EUn4EZoQ1Ou321m7HtctsKcBvd2uv2+4UjGYX0oiYQPXQizOB3DgUbfPPerXFeloxf7akGGsx"
    "a9t+VFMJ515UAqholTxZBwDYgG43WQ/Yffbdd6wHBIlyRknWmHUhTfvsqU+qF+n1Ch4elQftjizpAcx7DV7pj2ne8NwmK76A"
    "sQOgd5oMoAqD9XSSidwrtJVCSyOVuDBGHpXHp8rdyXKleWC1GQGm+KydJX76GkYP0yvUg1CeH1ylAcgQ2iQXTXbnIkUHHEKw"
    "POI/yljMTwecXZP1ABr8G9oGKKy5EbjigquUaDeIPTDIE2CNRsBfwOFypUm0wdV9aQmwQzBXPM0aAqOwRTknnGWv195x2eYm"
    "297hs90vNy10Rx+grcsHHGUwGXGEa6yAYimAAN8Q8Xas4FnKElSI1BjbLnMFnGtRja21KmLsHgjEi4+KbWzMQJ5X5zFQl2dB"
    "GowmcZCjujicetEElctVvfIQZOo49iZBoWEmyiVqIevNPJCqSHsezebxdR7EinyBhI0asoIpHKEK3OmzTtOUrYhhlgo0LQuO"
    "kZqsQoCr5ikBDLI+OWNEb/j1gwfQlNq5aaGty5OZ/ukHUe4NRlp+cIdDdn5CfbPzuVmVCqkbkEeKOsagoc0wHQD2Sn2g1gTJ"
    "PnxxSmAhqaac89myTzhHyUtaD09YheIkgEP9EDj5NA/8hlH4w4yNAaVneBjxxohvU3tgxhVKfGZAZTQ27rJptHQdLA4jbzr0"
    "PXbXFxh/90HUvHSLwhW2eLbGDOD3B4FHqCGMAiCgOp9B+QXiYBnBDvNp5NmHzqU2GknziroKH211W91yZVU758D9IEvr5VQS"
    "F3YhzdXAXQNrUbYE7EKHK/ozILa0cyk4U2qlOylHO/ohSIRr1UBVu+ZQVSOXJoR1pJdrmFcXUd8BstgtFVPlvikRLNaAjZ+D"
    "bP79PB1NrjzgrXz8xeDIYCdF+zijEGeUQpGgoQYAx3K3JIx5wM3lyGZhgQ/hpZkJTF7eU5lwKHUvy8pvrHyIA6hqvGmaGiUr"
    "EA577biVCsM08K7LHTSghyOaoQfUGIbzlLojIQXznup5RzyvOhYcaY/9CqbSrWbyyyoPWStklwBMwAMC99WAKvTbWmPZ9ABU"
    "1OB3rOFhG17Xtc4Yj8D+vVtfAjwNd55ZDrfGU9bb6XTYtMmO4ywPgXEhkO3o6BMlt7TRPVh9vo/xF11Qii3i4SJgQ+1OgRBD"
    "EEAHcDjJ2zgN9IiB0KqLnfXM+Y7m6YDoWVP9xFMVSn/oXFb2qRwIZnf7l/Z1BpRQTdmBW9Mptn6PJaKzFHcHLLBqxlqSeEQs"
    "LICN2AofxTjsHcibGglYjTcTzam8D73L+jZKq9PQpu81eVPGYaV3aL/QGiKosC7uGVl8o4K/BatyaXBKhRZecC8omjer2YqZ"
    "EUy8h5hvKSeZHF4srytWMD9CSBjhEWdrTzBFj0G4/tM/nbDGI/8vf/9fHvls6pKkrdRpogVNLTUEIUv/zlHoMrv4rO9SjdU0"
    "FAYVZmF6SzLXHR0SzRIbcvehe+lW4a9YuBrwc66OD3QKO+qyBh6S4VMlO5d1IFa8oCrbo7IkAeCHjlSFCFCG0P1uoJCD4pIB"
    "XngDNkojmdE1HOCzaxAFs9ibiRtp8346Tm5LV9PvgmGQxuF0mjNgitnJBLBw6s1mQdp69/3b1lsPGkUiVFxWoMxQUmRzaxL2"
    "/vjl6utqwR+GIC6jDmUU8CH74Si3606J2VcZWeiLy2SoxlkWrqp3+CGJUy8lQ49ab1hAdMdXxHGEDtBFjVI4a1R4WehzjZHh"
    "BcWhzlDJ8UGG4+onTlxTDkiHrliJatqDDL0cHjlertNL7EH7bHjDDFU9LpwV3aC1yykypiWxTFsH9HgWRkZH+PmUtehslN9H"
    "bLfT6VR4JKPFgs/O7FPECdLQeXqMxyktxm11R5FamPSAGlCg5KAQ0pfXz4rhLGYCuTQ8gsTVSESbCkdcTIGq1SAW3twaM9f6"
    "k7e6D+m0qFv0pa6FKzOTOb9oj4i7WFvjkL5+08fXeXhjaZ/fAVqxhLL0qfIb5NqyE72svFG2lhaZenlxtWlHV8grbUlRXMc2"
    "3HYNkQ67ptsVu0Yk4capsPOqV4PLxOs0+7jn09I4sGhlEJjIRQnoHj+OWLezU+mcd2P0TPd61q4xR+9b3exKVp4vzndsq72L"
    "Jy+JOzytPD4cGPDcPJMz3ygDFSo0Q68LnTSFOrWqyJemcE0mrd9IoU/6fE345NY3VfMXFw0HR/ppTGd1xfLDJHUkUlivdBXr"
    "cH768vTkgknDDM0KwzDAqNpekP1HYeuhGYE41V5+OHvzSju53z8/PTuVd/2H7NdOladpwFnXLPE6bnsc5KMJAL6hgUzgF0y2"
    "yosrexNce2SgREn6tYT+Kn4uIvMMA9GwOvB9iLG6IlxxjBx+gm0UDdD1vWttXtwImO336ttHqUYYxZTRVaaDvCNbtosnci3x"
    "ApLXqS3G8Rn+3kNE05qX41jRvjn7rUvXNm2cK+CcvU9+YmLt7cvSTWqZiRIYa29HO6SwsZ0ljdHZWbmBMNUbpdMVm9wtzc4O"
    "Rw1zLXhZIBn83XjA8ppLa2R/oyveQcwMp+x4PuZqi0biBym7DeIYQDmakL20KM5uknTioXF3yVQzG3jZKIhxNA1+huq3HZQA"
    "CNsCCb1i46nqVuFDhkqzVeRNJ3FI3LitkEaNpORQpkjszdn3p2fs2e8YsPnfn56fsJcvXr24YF0LqaojVxWSVcG1STJH+uCj"
    "JGEfvJimgJhdZ5USD43oUFynYi2kUlz5s2OhI6JqA1CsVK0jqtlqWTdmMY8axc+qJaJlevH6/PTsAo173tTZQKkllAZeZNtV"
    "mHU11WFfWHAJ4y3ttLUcUGoQPx+/fHd6zhq/brJl/3Nr0EChghyqZaD6IAV7Vx2jvXm7SnREe8swCRMof/Lm3euLxnfuOhjv"
    "NAUS6yhb1gZqi469kohVrwFba90J7N/DeC9O64dJxoO6ddmyjQ6F19nhx6+/Zw0o+4j1XEjoGFv+WO34pWtdrDeCo8W2dzpu"
    "fekS0zIbwHGQrcuhlfC+iuj3I2ucEsI078d7eVFUImTiwuhToa4iPZW8aMJv1HAV9zmY0lMp3KUhhTP/M+maU7oTIsiUrkVQ"
    "WVG5gtYveAgxSdfqxVwUKDShxE59+lzV7cmiSmknS26sjckWylWyoS7ZUgvWWTLMBhOt+HBhiXsfhtzSobSHLkyhdSto3QBa"
    "t30WvxV1yoT/laWD4rLEtHfWvkRXpmlzyaTZ0rLL1iTGK0i1bdRvXgNtfP3DyxcnF+Jwcdn3b9i7t9+jnev56YWtEizaYXA3"
    "iuZ+4LeNFSySq2ta5BWrXLdQeVaUrq5/kaehhKUpDUvMKrWoYym2DlKVBmugWTnPRLxSbv1cCvwsVangrCW/hMelEgq7bfuU"
    "EN5YOtoABbYXefoOqFkNuSlMONdtFUupegCZu6qounS32YrhJrQcBXYhiTgcuQPs9EtD3QLhmlLwaNZwu5z9EayTWGOxlGVq"
    "ZG1BknPtDhdt8255KpkTFJ/C7sTeUpcEkPhG6DPpykyofjrNIoMurbjikBvzWGSA0klauonNkzEqiLmiuMVKHo+1x5CFZypU"
    "K9Kx5inn63gnzZIJxorWTB5incZGyXQa5o2KIRreM65nbSa08nSplAajJPUH3MGATDY4MiJicR8CcZfEvQLI0Fg5FIgs6U1w"
    "WNx2KZ8B6SkpfAa0T+TStU/g3LX65j3WLJ1D13zYxV3W+QzdKNHHElEiFm7MLemhzCVrvNk3nSe4azI7C3IQeQE8q++w8kEo"
    "DBp1myI0Q9cMPE2lNQedpjafWVoQUHRd17TNken268TCXBaVrQ3aQcqfg+8c10hb3gpdT1Ejwu+DN1HoSlNjYmphtambmjW5"
    "1FqBWaUALr5WYFIpAOjgfh197Vpc5pszdnb69uXxySlnOE0cspwQjWLDqO1R7Ay5fTRnmmJPFNtB7QQrO7WSUbPJUA1AXmgW"
    "BzXD8eBIYBQgsA9hfEPsfLKUdKLnKW4/rsaAnfAIxVEgU1s7FlukWmpnArBM7bDdFqs4mn998jfAqA6ZN50pS1t+eILIc9jb"
    "7hTWw2StyE1x8Y5ClKm65FKRDa7jDGbqSlKvjpZqbFNkiIYoUbO8/cDFsnkW0P13ICdcMn8TtV2b8TWnNCH7jkZiXhNhKbqW"
    "j6kLcx0xpe35UNe/qxhetNFYANrlkyH7bNdurgDTk+eKWPbGJJmnCFeLnQJy5aapwksv8HMZm8Ig6gFD/WgU5B+BhDNqFOhg"
    "u93d3XfJprlE8WHBo6E3uhbptEvhFK9x1pikmbhW6AIuhHEDmuVWL9STJPr1aMYb6G1viJtpC+XnExZ31APurlN/zS16zMJ4"
    "FHAeBtAFe/kOTeo5qRYKgsu6gAFf7rJrbV3KF6WItfddNYTlyNDDQEKtEgaAurYaRulOEA5V6geLIPfHJ7uWnEzCCRtQAUw2"
    "7QigQoEjAFXobyTAhP7GzkYLn00qs821PgKolLSDSRK4lLIrU+geF1P2ZApeKmPCvqWvz5WzwWr8zS84fkgDwPiIeDSm9iCG"
    "cEGrOoyI4welLdm6QA+zqKqCNzDaNA1dAyOXYabgejRckoO5NzItR6qVyFVBsqEdy9bGtodgnfB70LCuasK2DPt6ZeyTkVUK"
    "7NNSBPZpKRz7lvf52WJsXEuNDYhJ27r1ze8MBgHxBrkCccLFIJUO4FiKRxNSICS3jarF3WsvGE0A3TNo8WoeeQGaVGSLOIGO"
    "M9gamRFqCgNMYXQpRleAItKU/Zyq2Dzdz2TKzwfzHE1NVjndUj/ktasK4B8MftSGFrQQHF7sa4eQRGXfWwxQ+A4xelazYqWP"
    "drAox4jxPGZGL2TW2oAmskPRjls4O8PhDNv9sIMBDWD/+/hrGo7SRH5WifckVePo2dhXvKqFAaku8Mg/nKTWC7lRuwCSy474"
    "gtTczSFo5GbVQBbfkQkDMBlUomL6qvegc7xTwaF0dHNcaMwYUYuPSJdSJ2SfA9U3NwvWgbT02GIDc8hNr0PeebtFfpaJio/0"
    "VOhR+AwjWwLde5lEjYbm4l3vRs7xE2qW+WiToDm00xQVK020RGcdGKZH4aEGdLIF01L+SEZzQzPoR52e31d/yAJ6grrCKSBV"
    "Vm4ZEJT7QKuafLdiNRwUYkupinCpLmopl+YCeDbX5sLduihXmSnq6IB64TRLUbOKgp/XE4pqAQ4oVoIophgwRM/LZZBSMfMw"
    "NkEZIFR53alokoVSxg2T5LoRhSAUHnY7pmRRFib8MFBiAw+RR+KCdpuk2BQeNtAUEwzR7N8Gj/0Lr7qW32vYbr/uc9W17Kah"
    "9vZr/auulXr6ckCf1SZziseTql3NKMVqP4fkiHDP/VIyhCZj18gQwtK9uANezAQnx62oIEkZBiuWTBn/cjFClLR3IHGmECcE"
    "OAphQnf9JWnC3pKGTIWQUUaqWmlDzBad0qFM1VEda9Uw2er2jBp/ouYQkWsxwKqjkoppdLuXy1rj9sdUsKdqc0NjStxSidKe"
    "mJK3a2fGTaap0E6xdoZ/NGQtBa5x399V4C22Cc+oha65YRDKSRIBYLtPSE4wL64ImTqXS69h9GtWUUmPWsLRpxS3pFbOfIiX"
    "DMeNAQI3a9gPAy2iahFIFYMz3MnwHsfxR28SueXTQYVPVUcCdYMOSBl6kitczcQ6ENpTlIrCgZ5bYFBQVBHl4PO/oQNlKfkv"
    "X4NZCCqXmfWgci/OVcQwsgaqNKoVcNYnoT6I8PVUNAu4916ZZAztpnVQGp2ecDFrDVbz7AOUuyxc2B8fsm6d3ZaIe4FigV5V"
    "4MQSf0Zb6ZIzu++uEe6jvEE+iIYvK9h3qXNVQDHRx0xa/ixlpgAT/zAP4iuQW2XAYWnCmvEGtP0jWlwW0/Svb48vuadXx7/F"
    "6zzbveyPZ2/evUWOQJh3KQ5B1jHMVjfWskoVajOrLb0RpuUD0MqyMdaHkmEz95BLqz7F91XVPtDkcwVX9de3kas0skwVK1go"
    "7agsWdXRSS9VorXqVwknXQGrHcw7FUM80r8WDMWeTde6UasYxKU1ci9tzndkP0I6q1qDvjXDBdXh4cbGN+zwS/638Y0Wzf0M"
    "FcQp6sQAujOQDcObgN2Ewe2z5K4+Yrj7xcck7CRwMEUUyZsrdV9IkMlCaczAcbxEMnutnyhgeqscKL7PikDxrHGy8GKXOJAi"
    "ZDxrPAtSVA6GmIX+uzzTTkoLA04YUckZTyYbDnn2eEPI4+mU5n2TPccgZtvAymz1NL0RUM8pkIIpGh0NocTOdpP1elBov8m2"
    "tXBnSJPfY+ysCP+kRQZqpJ5jGlr2ToeFRWjhfVFYBuh2pCqeTcmFBx3mr6WCrLvDNWQ8KFcQRhQ3TFlMdcl1FW9jd/gvDOC1"
    "464Tokd1s2V2PVUqWVHiO+qlGm3GGsrn3hFozPVaO/APeTKtGbZmWYygO6SflrBAtw+doxbo5mvNsibmzb3mafh+Vu6/coxA"
    "kXq3Qreb00QGWqARt1Qc8FEUB+xcXZz0rdhya5eEC8JumCMwuKrrTdYl1P6O/1vpUHTWKxqg7aHGUle/6kiFXTZlm2JEPX1H"
    "Ioww9+khle3bxkKTegwkA+oVJOB2cEPsQqPOgNzVTA7LhOC2mGW3PE2iAtR6k+0LErAt5kv/ak6nQP0XSC4a09KNwUhq4alt"
    "XGjc/xKZp+VgTOJIBUL3GMned2izgAF5RtA31Sx1ekcXZo18VNMthzv1C5+yWyhe02+E/d5iv40Rxv6Z4oGCkYAQTuK7MgQE"
    "duP2etXMb7URQOmVI8A5Yx2tvyCqcG/fPoVzlo0ikGUOnWzWgi9HcgCHTgd4gEc+w+C5t6EPUooDhPbRIwfYoyg4dMIpFAb5"
    "z2uRrvnQef7n/6mOXv3UpeOW8gizjr5F7TweeCXG89unAJLs6NtSIl59eilGAQ3R/y70cajY/A9hFDnsrgsjddiC/3PXg1HC"
    "Vw+/Kk1lgAYsGY+zIId8nAqmtEZJlKSHzjdb+0N/vC8Sk5k3CvMFlGt3tpzN5W0JwKzVWnff0tqmOctqPgdNGWApCHPsjgOA"
    "/oqFwjWbBOHVJOe/UygDQ4GFgXX6pjPs9nodHFmaXMNKftMNek+2hjgsy9Jc6iFnnidp+DGJcw+fneE8VOrhxaoWwCAQB/cO"
    "ESZ+SANp2trhDFG3Y1xfogewNLcCZBflH7NuUzZV2hsLDDTKCYY6/csEmM8Mnzb5Zmtru7uzQ2GvcVToIsUDJchZl9xYpXKY"
    "Ix6hF0IQ8etRuzvmKEYpPZki4YgXT/x3S24YCVPk4xaLptyi/IOXdd3aEaBZNi4vdSd7w8QW8JsTxDIop5b1yba3NcRVhvVp"
    "ZeHHAPGyvSMSxt40jKCRbAFgnbbmYTPz4qyF3PTYOYJ9fj19uoltywEDydrDcWLU1DawebAQRny5n4M0D68JEYrNzpGBNeb4"
    "kpIW7WEgrPXwnOCR2TSiyI7ojJDoofOaNypYLD88AVU2RWt4lPBfxYk0QVEYKtFJCB08hgOrFLTtDs8sSfpvKl6+H4M0QQ5/"
    "mGEuhXXo1qxPRX7UUYaWaiGQ506hykIgTz3KQMqjrEwg8D9YlLs7Lgnwf+mYayKKD/d7411H+BrTDCSK7/U6W1uo9e62e5YC"
    "Xcj6Vg7A97KJBysISLLV3HK+rRZ33CWGrFbE5ZPmczYQdxr6fhRI3EUwPBBt//RPJzreaqBBIrKL8HmyNdoZ+zb4iC1jBN26"
    "ccvHKyDU40OJa9oOeIPvd7Hfto5HE2jtPcmS19PNSW00xbJF7y2iN7FRcGSHyCKVCZnAVs4l3Hw5gH8z3nkSdIYlqK9PKjYn"
    "FqC32L4OyVsOyRVhBb0ogx2eXuNjTkBKnnl6MLM1/SBtPi4omqhEEQyuKrwUHjAUBs6tD1u3GOCBL08eDJsn6pT0hYvBMMnN"
    "cqL3UkEyykcmbweZPF6txbupX2d54Bsngu3Qpwy51vt73b0u/zQ4kT3jeMKem3Q4DSdLDqV7H4uq//LZWEN4qmMqTk2Cjjm2"
    "aBiJ4IROgVXCBsTm4FQiYkOSYQTn3GLdvX0zeyFWiYjKthgCFtxdY5XUbtTXqbu3XSxUd5dzZ9tqtbZ3Ol7HWwm+TntfQmoI"
    "22+4cO9DHQz0CEbeyDNIwRNFf2/FOHc7a1KHTCcMQzyCd3F0SIy7yEbQIyVizUrkwYxYW1hBXWlEQHeJM9RIV0u2bqz2Y3z1"
    "JRF7t+PtjL0KYre3bai909w2UDvW8Tq2IDXNG6QwjCL5tyiJTc1XTGAuDyMUT3aX4V9n3Huy3Vs5Sw3/aBq7TXObxLhH9t37"
    "crdiEMOxPxwHXwUnabTdnjbc7g4iJo14t73jajiKIDZQtOB06YFONKekp98C9kOEhqiV0LU8eHI1dm0+mCUR0haHOfxNOQJA"
    "k0MBz1TBorpNgbqeWw2oawLXSwNvwBWDWmvMKagptpOLQN8YIAUfCxAjeQx1mDmEUh0M8E2ValcUG7pKpJeOYOtoQedp1Pim"
    "ENtdgTpyxMubpI1ZbTOGja6haSFv62ja0zYjtoOgPnRoAxnpI28mk/nQOFh0vZyxoiBIlgQLfdSjMB2BJDJSNHekEBxYsS3C"
    "ZI7oYtRiJ8lFF0vUvXStq2ZK5PIigzCyjH+3Nfh3uxr/ONNpw79bxL/bL7RukhMtr1vvYet2W7dut1903cSo1bpxYFXX7bZu"
    "3bTgva1XwP9qKpTlIT20BTY8wiu8bclBvJJviROsSRvT2w8OvycwixTaFywhbxgeCNHtKkQLxDDVVMXpWpw7KHYsLCcnws8B"
    "AAMbSLIKHp/4ywzArGZI8YiZkS6fOdgU6iW0CCnxjdhJd2vXwkzCZioYyiH+2RanTcQPx+kdz+CP9LjLGU6AeIv1eg/lNnWp"
    "wMZsdr3O1srdWGE24f+3D2c4/WB3/6/PcN6WduDL4IpcpEhXVcQTXogL0/2N9ZhEv8Qi+mucSTs6JxjhAm8JbrC7LRNcd2Md"
    "rqnQ/42G/k7QfZgiRb8kB37TrTJMT3BcNWO6H1DqCP6OwU92e/sV0PT+VWBT3F0I9U4VONt7JeiQ0RvaKfTXZn/9Jard3e29"
    "7f0HaWvIcIxZOGAUO6KF2B4ielB5f5B1yO/naN4Acw8mKTobyvflf/Bg8cjqonKfTzfwWAc/qsfMMjmluGzq7e4XlGurxynX"
    "riamdPd6upgsFP2bxhzRzQYf0ehubRd6QZm2ew/hZIU6zaZ77621QO+9NA9yctuM//yP5MoWl839LItHkyhNCY4L17jwk9Nx"
    "nm5mN1dHTvUFQMH7Beu+87f6xnB3uwN7t2PcGTpHfJ1FEhTRziQsa72f2jxSq7DV4zdcuzsPWYYj42YyBhzO2U2Qjv/8L1dD"
    "LxXA5SD6dsMwR0o930vJGInbt2ZWI+djPEBiw9oZfmNV1nibRF6KhkhN9poNMQLm+xp/Q2ECtLVbMgEawYE7go16hvzGPudF"
    "dvbpH+OuBEY4mHozMpb+IE2lL/ssKyxS5Sw0Ow89lriwWypYzBtUzh6yDzKoOu+BuMrMNBAQprTSRsC1WMGqRguzAWzfFc/I"
    "ZiIwimnXcCPsGqoB8HkrvY5eoWo7kWo2Cp2SjQK1jZZJ3CxhxzRLWO+6nME/hCS/8O58CQrtM4loy67O/+o3wdvsOonp1Xty"
    "s2XiDU+0Bw/q7j+6TVa+Akkx/M1Z7f0HXSQXKq+0dFfiPlTw0PlRUx5dcokrd2KaNs2L5RDFyu3SvfKD2WPLYf/kode4ozsu"
    "RIyQbQJYI1NcvcrdZ3SFhV7mYYBmQs+AKZhAi/kclq3gjVGyHhiRMMiQJcktbsmhD9Ci93hh+QOQq5C9DBqCHJSfEiNdp/FW"
    "KoZQ+Y4esISRP6nc8N/h22I0uzP9TVCvrOBdULmFXg5fFvXWUwQXt7iFKri4xzWVwWLZVyHPHZzai55biqIa3cnpNM5wkfY5"
    "TaqfF4kpNK9qhZUTrME/68nqJyDPeoB5eItFIcocjGWdetFS5rr7RcS56I4zqYhHZZDhjQ+eG8UbpkXAcnqPjWLLIMm/AWqB"
    "lIOOGiIhR9IKpBybfnano5V4h61+FWYLHbv04tY1kPtH8WWmym0Gs52V9Rn0suqR/ZU83HmyLVEbZosW01euaUN5I2ZdbmU9"
    "7e03W9v+1pMn1RvEnn5PIAutr8jjW0NpICV4bI8sGpNDkoJz71vC+a+vzNuvTG+l6knd4FiXilg6RKDZHQmFxVPLVuSh4ohA"
    "s0WpuBV5vvIm3g2CveHel1LK+Pouzu/QgVo3DahYBvweRzOfsp+84PwW+CtNG3oPbWJZq756QXdM8mxK8LXM5y+yvLDJKN21"
    "oPpaPlYg/cFYOGUvkyv2l7//BwbSTBTh41pQxpvnCSASMmYmM9AkzVZ3211mb/zFZ7euouWVd9dmp9PZGHA/88Wb8N6Q/fTn"
    "f8w4UmguorUT+1eWf0F+WyX/QpE15V+bTGoE5DIcZaYBMOOjQ4o+5DRZEQ3OGv9NOQKp4G/8SnM8BziLsHDH19dz1vjZ5eFy"
    "3r88ft06D69iL2IN/9l0uSALtAJE1L2dJb4sWGC3yXr0/wf4smihevRAPfcI/VZYGnZU5DcVOBDlFT0unYgHp1vQhxmFs6K3"
    "5wn69O45LYBmBRYGEToRyrBQwhCNKnKZoQjoVIj9aEbMLVjF6VSpJcmcqkOGEeSvCLj5DAqiPbGlYjY7g74oswBAmEdkMYtr"
    "3jqfeXEMzD8uvqWBCiYU7SzIan7B5e7GFvJf2+0tt9JGo/WEDJ9aWzs6b78Y5OHoOlN1yfR0e1krJNW39nhj3DuiRe/eb+h6"
    "DIKK5hqDLydrfjG0RPd1icmzdfxhqOnyS9UlL4Bk3MjrvBCEBwDgpnJBWNcDgdwuCJERKhy7845bcb6A7m9qul8oJ4iF5oJw"
    "s67vBY1jIT0hFtzod1HyhPjqngnAyRYKDaHyJnx37S4INp8D5IarvgYdLgp27+trwLUMpmNAb/cBbga2hjq9NTwMpEsBgkXQ"
    "jSYnOuKffxUVE++ppHzv7qnWgl6wP+6UmKcvZhhUhxqG4usV2aC/It3h8XU+D6IIo3xP8KiZsueB52vMK9dtlh88lXrVG+mJ"
    "doMUhwqakuwN7b4b2nk3o3kqpFrSmzYLFWqTC8Kt6hPrglhaAjjk9L6qI2fwKGM/sz/9M80OXy7+Z8bvz80rcxwDnNX6bTkf"
    "YikJx9tz13khzDIOOE/WHUmnOpJOdSSd9e95ENW+joOF/QaO374BDEry0O9aZ6ZbDSLKguy+xAlpdYoBQr7Iv6SF4wqllsWt"
    "pWqOwc3RAL9wBdXSLHKyqaie6DQU3c5xkbtf10fmYQvYQjuDwj1GmhmUFpK4qfdeGnOjVizbYT9vrNqii1u5nljhr2CM3baa"
    "Y2+XbFZv9aW+LYvwYe6RJ0Rjm5FFU1zrCLFdfpcVHwAAFvwxayguRer5t2p8IpBnCs0cn7zZRQQ8P6/k5xwb/bwaEZD7EEhe"
    "n55JFQp9s7TffjRtl0zIAdGI5cYQYMV9QEfiM+GfTN0SHLQQm3+JR4emn3u4fYCJ1ndCkN5HNduoSQAraRLRlI5OKptV4ShJ"
    "Uh6jtCGY2qZkLzlrndefdavsEaEl3gb+wjZ4Z1UTWJv5Ky/LDfHUrTmZv9YZv4oa3OhVq/JQ49dHmTR6beAgm1JYc7+ADWX1"
    "zurB5pOkhJUc4IPN+nS/rpU6uF2lgzNBrn12L6tDUoadAhurlp2juw4q9TqSXFBBYYwp8VImdS//2pMVg7NNbC2N3HqGKTbK"
    "0F2TZ9H0jVJFhEHl4v+rzFE6q81ROvdWx335sDzfI2Bbx1fAJlxRpFb2N+z47YvWW2+BgcOyrxN1ZwCUSD4igU/JZ5Mkb4iz"
    "2dDphdMZPicsSvI36r2MQdXykkASqj2K5vI0vLrC0D4JQJPeBllzcT/JeLR8lB9D6jhozLwrwOJNin/l2AaLNjBJ1sYIZxyf"
    "BuSB54dpA4MufpxnXv4xjMdJ+w8ZehPqx5usF2Y8Wk/ZYxMjqSUzfG0E4/Y6TRbEo4TeZXPm+bi171BMtfHEclkHo8L+2rie"
    "jfHE8k6wMsXxhSmO5QkEmDwesL54Jh4/nbIlj5lphCPyLRIYXkFhUaqFv8rtUa7RjPUd35I5UV47CT2IVn7PQHsKK4bzMPIH"
    "43kUDWZ8kzRqXz1psgLHS2rwnxKMPZ+j1zrtQW7sSErwTW8WcjTbxG4okAWQRvQxBF43xIXgMbRg+ZUq/BfqokXAZWhirSjM"
    "MpDfhrAAI+uuQ3uQTqMsGsMNeAQz/EVhzOgXBbhaFqvQaIZH50fVuT1WP/xfHAHeKMf4YocF6lAUU5og9UhTFI/bSyiYuIYZ"
    "RR1cpuKTY7yMo8vdfxu6Pr8o+kEVQ4UvcPrHJxcvfj4dvH/x+vs37wfnWrAvOeaiMp8M4hFKLAqpSrhfZBi7xk5uOQEbYsBW"
    "5F0xg88GEyp7u5xtdCDcQ6AxcStRlMaEIF0saU+VsDUp35cwwoWJQYvq8gUKgcny/YnlNeiFCq0GPkWztALGCtTKi4iW9IyT"
    "Fy8aN8YeQ3GB5I3GssfABIbilRoIfYfrvawk/lVkpsD0SsR3J7l2+vSAVqFSdKQve5/9fHp2/uLNay2viMQPjRrplpC/dDFQ"
    "G/HX4TgMdfgPLadAasgtPowSuJ8pF39oOYIoQFYpsL0Knq0IjJkvY+TJEl5cjrl/Q3GdLeEAFZ1SAQFlCzImoOxTm/9nbdBk"
    "qGkbMpFNDCvMfy0bUdUi2N6XoGAIO/5LX0ZEreo41CsvFCO62JcivfI6AdLneLQYTGnoqriWXK0Bi5xcD8gb3qyjZXA3ecuj"
    "A7fBcACyrFFTpvFKkzyf9Tc3u096+FhYu7sH/+/0yu2o13EEnSrID6RW3mBQT+cYpWVyufg0IXQ2ylIaH+A8vo7xVQVLLfVk"
    "QqWuyOEtvIuHwbUXx+V3Zp10HuNBLoFrtGLk1cNXe9anhgIWRaqPVRCrgHkDfzitb0KVqLSgRbWvqatKWJARKUQW5gL6RR0t"
    "x7WFxXeGiZf65Vo8kVe4uPjxjbBIKNcdh+n01ksrnRJbGPo1Pc5nuBrlOiK1dnnEExoi6r1RVc9y66oRsbdXQymkppoX1faG"
    "WeVqV7NsMA7vJBUx6sk811YJZCJ56lQqUR637S9XhTO0t9+pEDPxEIw4m3E0+lndtDxLLkMCq4N6Y1kUYHWIV0vBiS4Ihjjf"
    "zTKfbcQI6Pmgtz0pyHzVyIZzB6uNbMwjm1MG3HEP6IL2+couxIRMschsXMpH678PaXmxEQh6SUl+xLb3OZMoHmO815uNDxaR"
    "uAF6LZMGXa3g0tZn0qhFSJ7oTIF6aoAeHc11DkBh07JlntXaatHQrYuscGjthg3ksTf8+atosiha9Dk9+cCFZ9bgpmYvvUUy"
    "50GBH7HwLQZub2X0eqF0KfzJg6+oFcYt/usrxJoenL8dnJyf40WD4zzN8kUU8JCSONK33lVwkmXO0cZ3n4bJHepLQbTvD5MU"
    "AN6ClM8bk3waNYeJv/g0pRf8+p2DmeejAgh+4ctGV6RN7wv/xANS7vaF3cKBpnTtFzrXljebRQALSmieB1dJwN69aJ4lwyRP"
    "NI3sgVLi9rvbs7sDZAtbXHHZ77a3DxJ0aouS29ZdfxL6fhB/3mhns9Zt6s1gtHdcCd3vdvc7UFkOn4xF1Rz2Z3ewPvCnB78O"
    "RAVYL97SxE8/+WE2i7xFfxwFdwf4h9rv45+DP8yzPBwvWkDo8fHvfjbzRkFrGOS3QRAfeFF4FbcAL6ZZX9ohH1xB3d1iODAt"
    "1qERqB7ZpFvAWoNAu7uTBtMDzfCjv9fpSICP98feeHTANTstHAhOr93pBlPeMuwT71PRXHtvH1sTtfk1MS94lYa+mjV+HOCf"
    "Fp5RyGqjIc58Gmf97jil2eDgDcj97TTwQw9f0xMr8GQXirifVOO17TH4/2cshuwML8Zz+122yVrdz3yEI2CVPum414U17u0d"
    "cLztdwGmWYIWcMJnSWSg41o4z/iAJQJ0e8boD4pRdxR+GdhFxjJfCCvQJj1IFU5oq/Nkf9lad8c74ycFRnfYvsSfoedfFaML"
    "SZJq0SBr+t3RYAGgwJZK4Hry5Ik5tr3d8th2YWwV4OcpbOQZ8KpxfnA7gY4JK4M+0GOAkhhuK7k2VrKzux1sDeVEuY2+HI9I"
    "7Ow82d19IusDMxwbLfAIDwpUFHqh1IL/ZG+vsytbAJCVGsB4ZKoBChZWbmDU2+0VDUTmFEY9f3tf7SyKxViq39vZ3QqGsv50"
    "biIzmaCYO7NUn6M1r389C7N1tmsazALgP3pNwHD+1CNsNteVyEc0SKIUfncsG3mnpzYydbu0p+1ST5/VeD9JhCPqp285VYS1"
    "r9WkhlEyujYQsFchXQd0J0goN07SaX8+mwXpCIhulSJuSYpI3dzUd/Nkx4bnJr0tkQg+DJUYRFE4y8KsFv8n6Sexb+QGauXJ"
    "TKdgAhvEwtBRJaCknkxspcntVyFIoh+/deNFn/SjfB62pkmcUDvN8x9ewe/WGb1GmzZfBXGUNFW2cYL1lp1g3Li7ul7bcr2y"
    "+XDFASbARDAkug4g5XAYpoF33cJv0dbNVWnhtTNAsBjEKGh8hGILlAO0xmVsVZkMSZHTL7w9aXr7Bd1W38swyLKbAZvlbsZB"
    "PmQzQ7377lSt4pK9t7+/ZO8J5rJ+dXMgydp60stOrYjY8f44vAt0ehx5syzoyx8HFQTTYK62BLTPQMhSP31F0eA4ZdvFUgBD"
    "mydTy37mJgy48/pRMM4PbjC49MiLRBr0VnC3NEUvXtyC5BDwWdOEbdOGYX0yt0QZhuXV0ar6nwwA8xw/yD+ZeKfSWTafQtbi"
    "0whkLqhHZjtAPiKQ0VokavTRbufAoE0WcrOcPumgNYa/v70ER8S5O8+QlgRRMMppLJWx9/tQeXgd5pjohVHWmlJwMoWaNbW8"
    "MYz8kxyx85f/+r8cY2wa3nOTlAM6nEJSE6hzigFTn6nWP+BF+2W5j+JQSxOyBwB5xg+uXLGR8jhbSvwlc1mFu2pgCfvBXZ3X"
    "5ax3NWZyWxKtyo6qrJiBPWpU7aQ0MH878PdL52+JL6LA4IrCAw5C/fvIMvsVIrtcnCk6WS7TfN7wsDhw49efTAQlQuAHoyQl"
    "HSffMCUIabX7EyQLn8q15qghQV5fzD0YtaJh9Gk16B/IQ20rwsh5uM8bTzdpwx+hWQApHX6jdA6jNJzlptLhN6hzaIzn8QiH"
    "33BRLeXAXkXzsXCUOwfwLXNZ5t0Evw8b18GiSaYo7iepspPaLHrAreGQ/UJh7eI0C20XSL+TxO87b9+cXzjNURoAs5aHXpT1"
    "ncybBq0kDWEymgZ8Qn4NWf+Tc8L3eOtiMQucvoO6C6DUOLJNMqdpOr9t/T5svU2yHLK7jqZwRb1J/zfnb16jRS1ADohc49Os"
    "L215mtd9nFTSx1n9ugvsr7SR+ey2oQuYkwaiz+4B12LxnMClm2r8/w0cpkA+skM/Gc2nMNb2H+dBujgnspekx1HUcAR1+4CK"
    "7haB59KhBmGpG9hAeNg5CJ9iM+0oiK/yyUH4+LEAdTEM35Uw9duw0U9voLeXIcZwClIMKn51FcG8tFGLxSMLneMcoDDEhwOd"
    "YhiO2/TbtKwHaoZuA8fxIbykhM86MqAvwInfEMPAgQdRMW/o5DQK8OezxQu/4WSzE98RrYbjxq+CyOWK0ANVPb7LD0FKzYIX"
    "cd4IIts4Y9oXmeP+3d85HafZ7WgtQvVKk7DTDl+hURVnmKBI61XxohJa3bRBCGi4m/SQl1tUnBxq5aCVTXS/dJtTPRnTH1H6"
    "5i7kZYf4vdvhjSgwzXoNIFFC6Xv3tNv5NYz88V3fgT8H4gn3qI0bXqD3IdSYuI8Bgx/Dr6n6laklkJDH7yzIXyCxBsGgwdOb"
    "NJeDDYGOQNOfC+W7sZdRi/0c8KUxSTOxhqooJBWgGPa2ly3r8942IM5wz19aaE9ffGjR/QR/2mQ++Rp2PZlQwknjPMbhHB7C"
    "YH/tMLy2cqAeFs0MZCAXO7yFyQLfaRZV8nSOlGGMtn5Q8bPqcQ+2C/xZ0mN3d1/vEsqu7pLqWPvU6SC34zKU5r/mynHnMarH"
    "P9UTwREqo/sOCHVYLXAUWWrnkyAuiEGqMCwly8IGbmF70YJu8G3j/93f/Qq2/bWxd9SOHi5bVfTzPb+5guUP0mXl0OWXyh3o"
    "PQfDv/kbvy2vLdxg2A5joF2oxD8s0s0qKVaRFxJukBpVZPrBStItSfUXRW2B2IisVXo8gpPq2iDHav9BHUFvBaIi7t2rBUBD"
    "3oS+v9NgDMg6wSNHrHgVJ1G56/xbxj/9JK2C/t0M7Y78El7lGSIJN1hy4QzVSatzTjaWzmNZoITus2Xd4V2SBY1n2J0wF9J+"
    "tglDZwaGalmljpfvH9RyWHrmuwEz1Y+2bV/IDKO2IvZIOQliSKBc/TL9XhTg9p4UQKMB1HNbvw4vU4NqiXJDt0VD+qW3G9xa"
    "GtJLFA19Xotu6AdusceaWx1+6gLHBH+BBydemzPhxjOzwHM/yFqY2/vmzA8Ddi0th21XnrF30wrC+GMAmJa2braoNHDJQ2C5"
    "7GEzhPnnErNmy2X2AK98tdEWPwvz8o/oXFeyoVfm87qtK5qVwyA+SJvBwj+LWweqfM1yUC8jTIFlGbIdLPJx26lcaT94aT6s"
    "i8kfChvBIpd2j6rNDfm0rpXRtOhbGN8VJfKhyuTWd4ZLN79tZt0+ewnzbvGYuY/ZOTr0jdEkHJbwRKqXdW8BAJRp3Y6+nP4V"
    "mgx/+xTEw1jzTeEZ4pLHOfrLf/vP6D4e3qCHM3rhYXHyqSFPUmi5MPaZC+sbRwTHccphxYiKCr+37XGT4V/yYoNmxHKhaRI+"
    "M10kAJd1yR1wi95U0Wpci1IZeoZJKyPMhclwynTKDNHYWg4Pw7CzxqPsT//E0CPO8OlWPWA0UaqGIUXRTVhz6a4WgvVEYRJL"
    "ovN3ATkeAlW++uOKBbN0UTU6qU6DTN+0abx6/tHwZ1YtFzZy5ANv9FrkrdMlvl+u9TjdzOw90oLwx85d5VRtzV2nVwx9r/e6"
    "pE/xsgB52Ff7tL07UNNnBNtugNoB7NXyrp4P26TYSXjX5lheyLOUc46MbXgtA2JvsovFTOw5o8QNusQW+/HpJjT50K4o7HBt"
    "J1+ih/M8CK9am+dhfI3RNb9qXyLAK4DuLRxq8/jqq/b2NuG64a/ayQ+wHedB/PErrxGcIkmaf9VOXgb5R3w+7613HfyCnmoy"
    "Hlk2Jf5XOqm46X9hPytfUlIl8sVMkePmkhY5BZLVBRmUn/I8kd/i9FvWoKTdlQFlYm2WDVo4C5HnhV6s0l3d45hVf971uITp"
    "3Dn6CXhI5iGbEKTsh2guN923ZedBzpJVXe2WU1YbfmXzocQnJkzdRbzBPnuK7szxFUcl/hMPc7eI0sKmnJ/BY55Hb8GydrRa"
    "hlpq7fjEajFs/coF8p1z1ndFXXXm6Y0g26Cfeg9tw+Bu7jOLElNzj5pr43EVl22PvdqC+ejIZkUrzaP8Pd2hcGkp4GxtELcl"
    "qhRh8LzU71ZwF7ZNwBUsRQdYkglbOUc8E47s/Ak6ElTCYZmDIyM2QVWP/vd//0//QRcEAId1SUDsQDtaf/soK/c0SbWOJumq"
    "oRhmLNbCR2XI8tstgK54PyIzxosblO9D1zpi2zrJya1TgdvDSIif+A7TLwkoQkEdsGoSxdqWMmyUQhDSZoF5VXQWGwGlUeHn"
    "kY8Mj55OZ7PbY+8uTmyboVJbRJfRG6jZR5Wqwm9DCHMvj9+9Pnk+OL84vnjx5vW5pQE0tdfrk49tnSeGtUeFTPUjLfa1axGJ"
    "e33xwBwX2O/9Mu96T5nFV0skDsvDn4XAYclcJW9MvdWdlcm83peWt6orgIvoq/wQre3FYt4AnviBNtpbOVrTp8R42azysJn2"
    "LFzlcTPjUbhqcLSlz8pZ5ljUnimupkKsa3kcJFtV5QdXA4nT/rIyPswuMQQ0sFXMFKmdh4sKC+Uap03vwafNW67UesCB81/+"
    "AzPeqGnIl3/c5acNtVp0jsrdpUV10KQ1h0tJshDvFE4eKsvaWzWf+v1y7RYvQDfwWbeU9Zo7+NzFl+tBe7fxYY3e88ybySNO"
    "bApY4kshonBKJgUWTkTllyA98pOTEXc5sd/qsyXv0DyWr1K9TK6G89HECArGFa6lp12S22yA/jLm4yAyHFyKfvnWikZlGTSo"
    "RnbJ06OnuX9kEUyeDtOjMkFApw9jgaDqt3Ut+6gJmlIZ8UEyjZbAf27CGB4o3KQPlGvSskizTiV1BqS/TJZJHyjGpA+RYNKv"
    "ILwA0g1yHpfSogMh61idVOMZ9TRHA6ijp9alhjoTRuZeh46wfu49EppGwI7JUSW/h0GogJK0hIoQyqzTbG9bVBO6uJrGsRRG"
    "Y6xtFzEWM/mUkG2Gs/exCr+l9h7Gx8PSVAL+RciUGlym5ijgvEoYNJ4zQOLCroJsFpBzYF4VCrFhNJGicIH4g+IrfgxlaAAt"
    "Zo7iqxzjkN9a+5CXhzsRwYcc7f9jCVG1anNWsTHyCYRVR5c+8KWcwWoJlRvLaaUgRch5ZLR2WAL6o6w6J27Fe2QeIqwRcU3T"
    "Ix/PaFFmpUy9KUZ0j3OU7gzV+SkxqElOvGLYblOi7PJzcrsv30eg+7ggvgrweHz26rS3jzFMe9uTzT1fxszTz8l8+EGG87gs"
    "RUAd3uvm8A01YnDOVVrWcEju99k0kxF1cQBagBBx/8dDtpmhQyx8v7P2zl9zNvBTTGc8pkCXMNzfzwkjLFeixSitwUq0lRre"
    "6CKeGXdYtqLCjchLunLGSuGuqKKCkVQuTZc1aoJMjPkxkrQGBrd/5OqLJrvQpKHbVJ+l/2xqnacWMUSJspa8VbMlLfvQIoeq"
    "+2YRobuChTKMyAcjSkbx+IKRQ3fSzSWYbMBEi4NRwmQjRIYNleuUIGJlG+WG7HfilVJr3YoXvQ2nAYURU+GtMJaG5aF3yJEK"
    "HRlSoxRWj2JdcF77K1+gCjKHL0a3629Q//RPJ1/kXms+zv10Prqu72ny1vsid4EBHEdLrlBhQ36R28AgzpK0pheyB/kFl3Qm"
    "n66QRsRWEUw6qymloqusKCfjq3Bysv6ll4ahVnZQinAcv/rFBRN/sBfvB7LRJEqyDCPQljhCOHBWMYTcNAoZlypLKKJYaXtx"
    "rbhWBku5fW+W8gJH9ACW8h/+o85//Pkfif9opP5Hmug6KqPlpGAtRMbA9g/Wqqzc9p4fcMOnr9YFPWF0dn7+4qv18EtMGL59"
    "GKf+i2+fOKZJeVK4fgmvzd3ZnWMXVURx3d8PYyI4R4IF5u+IbdIDYjUiT0k7mccWrBzOYRwxyxcz6Ix/OGYl9BwQmwvNxpnu"
    "LnDIfQSOetts8nSTV39AF6r9Pb/cPnc+ONpjfm37a9+qKU86Z4loJw1/11APS9vf+13FrS34FcR1iehXUKvW97zhWpHvS1Gp"
    "ZxhGDjDvh/dfkVbNxx9J2/KVOvgJ7WG/Hh0Mhq13dUTwqadVR39Lh03SYMxj3edAHfBVqsEw8jAnDehhAjx+AyA0pcOS/eXf"
    "/7enm97RA3Tj9xf2q++sDqUanbiaoaEcl2d+JdbjsotdLn0ZRkhDt6m4nKZlCB/MYHOXTUozosNRGtdM2LvlkpBQ1N3x9zAo"
    "wK0SInjgxKbiZFSIRC4h3bmr5yarViIiurWjsljEqgFUDWKrWTXyZy30OXu2zl127N0MZpE3CiZJhK9YIvv5q1YL09/F4XjB"
    "Wq0jLRCYTKY4YNKLV99IaNk/xxKOUd4RKK3798q83/CmuDPCt+U492Wm8Vffvzm5+N3bU4Z4dPSUeGbYYVeHjo9MINfa4k0G"
    "G03QUTOXoecrG4QKxeRnh48iYAh/OM2kFw5//sAPbsKReKCiGcYhOiC1spEHB7rlVTviD440250Y0ZFzo083ea5Z5zGTIdce"
    "l7cvnwlXP5fqlBetXHfqhTpXjZ79q86HiZ8i9Lq1o4esFYpYuj4SB6p0e+K3ygz159w8kTsZ8KuKS6FBX5tEo9u8Q8p4bvj0"
    "WFxJPxZa68dC1HhcSywRMtYl+I1lBYRinxCtfB9eDuaI7xpAWv//LfSVSCuwscIPojGbYG8fGN1Pi9+ngqxZWekSahJCPp0d"
    "/RBMItgBwwBvR0AuivukG50d1S6fUpgCF9uAJXPbgwGCcTBwhRsURX+PooY3m+m+TVch+uWjfxN3D2pan0Coc6dlyOn7ZKfq"
    "Zdet49nM7ug0TpMpG2MZ+azIWZDNkjiD/tBtEQhmk5FldpbTIyPpH40XqATLiT5cA8QLhw4OtJOFHjFhIF3GSvaw9JYIr4zF"
    "GpaXKYyBWp6rkCNt6I5k+BQjnJNcaECtNK3IgcJv8TBI9TX3VTts2QAcjhd98TJida2bjEvQhzudTmWAQFvDuPyMGYAPEBTP"
    "1UE6jwonsWYV5E0dkE0RTiI7/OD8eHqBOmpjvQBfRGluLXOf5cK6WOt+iyWeWsH4EhZ/Ote112qLIBcfnBO86Gmhv2qaRM4l"
    "qpWU9+2y1Ul/4Rpr4/7EA9LSgzmwAEGaJhi7vrrOn+tmw5d/MErogQ3AgvVHbkGFsr9yZVmbxWKtjxAGAbk/ZmDFe2EGj0MM"
    "FKUNwoswjOZBfmFC6Gi+Jj4ti6+MoRz+P4b9EgwzsaJZjzDNAg2W4dwsxSujItwO96ggz4V+3VHXrD3nkNzKNzvgHJtnE/7o"
    "xnpcU2Us4ixmP5w+f3l61oc52Wg5fJqd/R/dDDJ2"
)


def _decode_sonde_page():
    raw = zlib.decompress(base64.b64decode(SONDE_PAGE_ZLIB_B64))
    if hashlib.sha256(raw).hexdigest() != SONDE_PAGE_SHA256:
        raise RuntimeError("sonde_page.py Payload-Pruefsumme stimmt nicht")
    return raw


def _read_port(app_dir):
    cfg = os.path.join(app_dir, "config.py")
    try:
        if os.path.isfile(cfg):
            txt = open(cfg, "r", encoding="utf-8", errors="ignore").read()
            m = re.search(r"^\s*(?:DASHBOARD_PORT|PORT)\s*=\s*(\d+)\b", txt, re.M)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return 5000


def _fmg_ids():
    try:
        pw = pwd.getpwnam("fmg")
        return pw.pw_uid, pw.pw_gid
    except Exception:
        return None, None


def _chown_mode(path, mode=0o644, uid=None, gid=None):
    try:
        os.chmod(path, mode)
    except Exception:
        pass
    if uid is not None and gid is not None and os.geteuid() == 0:
        try:
            os.chown(path, uid, gid)
        except Exception:
            pass


def _atomic_write(path, data_bytes, mode=0o644, uid=None, gid=None):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".sp-tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        _chown_mode(tmp, mode=mode, uid=uid, gid=gid)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


# =============================================================================
# Transformations (pure, strict anchor check, idempotent)
# =============================================================================

def transform_dashboard(src):
    marker = "# ===== sonde-page-v1: Eigene /sonde-Seite und APIs ====="
    if marker in src and '("/sonde", "Sonde")' in src:
        return src, 0

    out = src
    a1 = '("/drohnen", "Drohnen"), ("/karte", "Karte"), ("/pi", "System"), ("/medizin", "Medizin"),'
    r1 = '("/drohnen", "Drohnen"), ("/sonde", "Sonde"), ("/karte", "Karte"), ("/pi", "System"), ("/medizin", "Medizin"),'
    if '("/sonde", "Sonde")' not in out:
        if out.count(a1) != 1:
            raise ValueError("Fremdanker dashboard.py (_NEZ_PAGES)")
        out = out.replace(a1, r1, 1)

    a2 = '("Funk und Luftraum", ("/funk", "/drohnen", "/adsb", "/mesh", "/mesh2")),'
    r2 = '("Funk und Luftraum", ("/funk", "/sonde", "/drohnen", "/adsb", "/mesh", "/mesh2")),'
    if '("/funk", "/sonde", "/drohnen"' not in out:
        if out.count(a2) != 1:
            raise ValueError("Fremdanker dashboard.py (_NEZ_GROUPS)")
        out = out.replace(a2, r2, 1)

    a3 = '# ===== /nav-einzeiler-v3 =====\n\nif __name__ == "__main__":'
    r3 = (
        '# ===== /nav-einzeiler-v3 =====\n\n'
        '# ===== sonde-page-v1: Eigene /sonde-Seite und APIs =====\n'
        'try:\n'
        '    import sonde_page as _sp_mod\n'
        '    if "app" in globals():\n'
        '        _sp_mod.install(app)\n'
        'except Exception as _sp_e:\n'
        '    print("sondePage FEHLER:", type(_sp_e).__name__, _sp_e, flush=True)\n'
        '# ===== /sonde-page-v1 =====\n\n'
        'if __name__ == "__main__":'
    )
    if marker not in out:
        if out.count(a3) != 1:
            raise ValueError("Fremdanker dashboard.py (nav-einzeiler-v3 / __main__)")
        out = out.replace(a3, r3, 1)

    return out, (1 if out != src else 0)


_TBEAM_PARSE_EXT = r'''
    # ===== sonde-page-v1: tolerant WLAN-RSSI und BME280 auslesen (nichts raten) =====
    try:
        if isinstance(status_obj, dict):
            _wr = status_obj.get("wifi_rssi")
            if _wr is None:
                _wr = status_obj.get("rssi_wifi")
            if _wr is None:
                _tt = str(status_obj.get("TTGO") or "") + " " + str(status_obj.get("WiFi") or "")
                _mw = re.search(r"WiFi\s*RSSI\s*[:=]?\s*(-?\d+(?:\.\d+)?)", _tt, re.I)
                if _mw:
                    _wr = _mw.group(1)
            if _wr is not None:
                try:
                    out["wifi_rssi"] = round(float(str(_wr).replace(",", ".")), 1)
                except Exception:
                    pass
            _bm = status_obj.get("bme280") or status_obj.get("BME280")
            if isinstance(_bm, dict):
                for _dk, _sks in (("bme_temp", ("temp", "temperature", "temp_c")), ("bme_pres", ("pres", "pressure", "hpa", "pres_hpa")), ("bme_hum", ("hum", "humidity", "rh"))):
                    for _sk in _sks:
                        if _bm.get(_sk) is not None:
                            try:
                                out[_dk] = round(float(str(_bm.get(_sk)).replace(",", ".")), 2)
                                break
                            except Exception:
                                pass
        if isinstance(live_obj, dict):
            if out.get("wifi_rssi") is None and live_obj.get("wifi_rssi") is not None:
                try:
                    out["wifi_rssi"] = round(float(str(live_obj.get("wifi_rssi")).replace(",", ".")), 1)
                except Exception:
                    pass
            _bm2 = live_obj.get("bme280") or live_obj.get("BME280")
            if isinstance(_bm2, dict):
                for _dk, _sks in (("bme_temp", ("temp", "temperature", "temp_c")), ("bme_pres", ("pres", "pressure", "hpa", "pres_hpa")), ("bme_hum", ("hum", "humidity", "rh"))):
                    if out.get(_dk) is None:
                        for _sk in _sks:
                            if _bm2.get(_sk) is not None:
                                try:
                                    out[_dk] = round(float(str(_bm2.get(_sk)).replace(",", ".")), 2)
                                    break
                                except Exception:
                                    pass
    except Exception:
        pass
    # ===== /sonde-page-v1 =====
    return out'''


_TBEAM_COMPACT_CARD = '''def render_card_html(snap=None, now_ts=None):
    """sonde-page-v1: Schlanke 1-Zeilen-Statusleiste fuer /funk mit Direktlink zu /sonde."""
    try:
        if snap is None:
            snap = get_snapshot(trigger_poll=True, now_ts=now_ts)
        online = bool(snap.get("online"))
        data = snap.get("data") or {}
        batt = snap.get("battery") or {}
        if online:
            lat = snap.get("latency_ms")
            c_reach = '<span class="tb-chip ok">● T-Beam Online%s</span>' % (
                (" · %d ms" % lat) if lat is not None else ""
            )
        else:
            zuletzt = snap.get("last_ok_text")
            c_reach = '<span class="tb-chip bad tb-alert-r">● T-Beam Offline%s</span>' % (
                (" · %s" % _esc(zuletzt)) if zuletzt and zuletzt != "–" else ""
            )
        mode = batt.get("mode") or "unknown"
        bv = batt.get("batt_v")
        bv_s = ("%s V" % _fmt_de_comma(bv, 2)) if bv is not None else "–"
        if not online and bv is None:
            c_batt = '<span class="tb-chip muted">🔋 Keine Akkudaten</span>'
        elif mode == "low":
            c_batt = '<span class="tb-chip bad tb-alert-r">🔴 Akku %s</span>' % _esc(bv_s)
        elif mode == "battery":
            c_batt = '<span class="tb-chip warn tb-alert-y">⚠ Akku %s</span>' % _esc(bv_s)
        elif mode == "charging":
            c_batt = '<span class="tb-chip blue">⚡ Lädt · %s</span>' % _esc(bv_s)
        elif mode in ("mains", "mains_stable"):
            c_batt = '<span class="tb-chip ok">🔌 %s</span>' % _esc(bv_s)
        else:
            c_batt = '<span class="tb-chip muted">🔋 %s</span>' % _esc(bv_s)
        c_rx = ""
        if online and data.get("receiving"):
            styp = data.get("sonde_type") or "Sonde"
            freq = data.get("freq_mhz")
            fs = (" · %s MHz" % _fmt_de_comma(freq, 2)) if freq is not None else ""
            c_rx = '<span class="tb-chip ok">🎈 %s%s</span>' % (_esc(styp), _esc(fs))
        return (
            '<div class="card full" id="tbeamFunkCard" style="padding:9px 12px">'
            '<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px">'
            '<div class="tb-head" style="margin:0">' + c_reach + c_batt + c_rx + '</div>'
            '<a class="tb-link" href="/sonde" style="white-space:nowrap">🎈 Wettersonden / T-Beam → /sonde</a>'
            '</div></div>'
        )
    except Exception:
        return (
            '<div class="card full" id="tbeamFunkCard" style="padding:9px 12px">'
            '<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px">'
            '<span class="tb-chip muted">🎈 T-Beam Status</span>'
            '<a class="tb-link" href="/sonde">→ /sonde</a></div></div>'
        )
'''


def transform_tbeam(src):
    if "sonde-page-v1: Schlanke 1-Zeilen-Statusleiste" in src and "_sp_tb.record_tbeam_point" in src:
        return src, 0

    out = src
    a_init = '        "receiving": False,\n    }'
    r_init = (
        '        "receiving": False,\n'
        '        "wifi_rssi": None,\n'
        '        "bme_temp": None,\n'
        '        "bme_pres": None,\n'
        '        "bme_hum": None,\n'
        '    }'
    )
    if '"wifi_rssi": None,' not in out:
        if out.count(a_init) != 1:
            raise ValueError("Fremdanker tbeam_status.py (parse_status_live init)")
        out = out.replace(a_init, r_init, 1)

    a_ret = '    except Exception:\n        pass\n    return out\n\n\n# =============================================================================\n# SQLite WAL Historie (tbeam_batt_log)'
    r_ret = '    except Exception:\n        pass\n' + _TBEAM_PARSE_EXT + '\n\n\n# =============================================================================\n# SQLite WAL Historie (tbeam_batt_log)'
    if "sonde-page-v1: tolerant WLAN-RSSI" not in out:
        if out.count(a_ret) != 1:
            raise ValueError("Fremdanker tbeam_status.py (parse_status_live return)")
        out = out.replace(a_ret, r_ret, 1)

    a_poll = (
        '    if record_online is True:\n'
        '        record_batt_point(now, batt_v, True, prune=prune)\n'
        '        try:\n'
        '            _tba_pruefen(batt_v, now)  # tbeam-akku-pushover-v1\n'
        '        except Exception:\n'
        '            pass\n'
        '    elif record_online is False:\n'
        '        record_batt_point(now, None, False, prune=prune)'
    )
    r_poll = (
        '    if record_online is True:\n'
        '        record_batt_point(now, batt_v, True, prune=prune)\n'
        '        try:\n'
        '            import sonde_page as _sp_tb\n'
        '            _sp_tb.record_tbeam_point(\n'
        '                now, batt_v=batt_v, online=True, soc_pct=batt_v_to_soc(batt_v),\n'
        '                wifi_rssi=parsed.get("wifi_rssi"), bme_temp=parsed.get("bme_temp"),\n'
        '                bme_pres=parsed.get("bme_pres"), bme_hum=parsed.get("bme_hum"),\n'
        '                db_path=_resolve_db_path(), prune=prune,\n'
        '            )\n'
        '        except Exception:\n'
        '            pass\n'
        '        try:\n'
        '            _tba_pruefen(batt_v, now)  # tbeam-akku-pushover-v1\n'
        '        except Exception:\n'
        '            pass\n'
        '    elif record_online is False:\n'
        '        record_batt_point(now, None, False, prune=prune)\n'
        '        try:\n'
        '            import sonde_page as _sp_tb\n'
        '            _sp_tb.record_tbeam_point(now, batt_v=None, online=False, db_path=_resolve_db_path(), prune=prune)\n'
        '        except Exception:\n'
        '            pass'
    )
    if "_sp_tb.record_tbeam_point" not in out:
        if out.count(a_poll) != 1:
            raise ValueError("Fremdanker tbeam_status.py (poll_once)")
        out = out.replace(a_poll, r_poll, 1)

    if "sonde-page-v1: Schlanke 1-Zeilen-Statusleiste" not in out:
        s_idx = out.find("def render_card_html(snap=None, now_ts=None):")
        e_idx = out.find("\n\ndef _find_close(body, start):")
        if s_idx < 0 or e_idx < 0 or e_idx <= s_idx:
            raise ValueError("Fremdanker tbeam_status.py (render_card_html)")
        out = out[:s_idx] + _TBEAM_COMPACT_CARD + out[e_idx:]

    return out, (1 if out != src else 0)


def transform_wetter_mos(src):
    if "_sp_wm.ingest_sonde_packet(" in src:
        return src, 0
    anchor = "    _sonde_db_speichern(snap, db_path=db_path, now=now)\n    if profil_save:"
    repl = (
        "    _sonde_db_speichern(snap, db_path=db_path, now=now)\n"
        "    try:\n"
        "        import sonde_page as _sp_wm\n"
        "        _sp_wm.ingest_sonde_packet(pkt, snap=snap, db_path=db_path, now=now)\n"
        "    except Exception:\n"
        "        pass\n"
        "    if profil_save:"
    )
    if src.count(anchor) != 1:
        raise ValueError("Fremdanker wetter_mos.py (sonde_ingest_udp)")
    return src.replace(anchor, repl, 1), 1


def transform_wetter_page(src):
    if "sonde-page-v1: umgezogen auf /sonde" in src:
        return src, 0
    out = src
    a1_s = "/* sonde-udp-1 *//* sonde-ui-mos-1 */\nvar su=k&&k.sonden_udp;\nif(su&&su.aktive&&su.aktive.length){"
    a1_e = "h+=sec('Aktive Wettersonde',akt);}"
    i1 = out.find(a1_s)
    j1 = out.find(a1_e, i1) if i1 >= 0 else -1
    if i1 < 0 or j1 < 0:
        raise ValueError("Fremdanker wetter_page.py (Aktive Wettersonde)")
    r1 = "/* sonde-page-v1: umgezogen auf /sonde */\nvar su=k&&k.sonden_udp;"
    out = out[:i1] + r1 + out[j1 + len(a1_e):]

    a2_s = "if(su){var sv=su.verlauf_12h||[],vt='';"
    a2_e = "h+=zi('k2sd','T-Beam & Sonden-Details',sd);}"
    i2 = out.find(a2_s)
    j2 = out.find(a2_e, i2) if i2 >= 0 else -1
    if i2 < 0 or j2 < 0:
        raise ValueError("Fremdanker wetter_page.py (Sonden-Vergleich/Details)")
    r2 = (
        "h+='<div class=\"small\" style=\"margin-top:6px\">"
        "<a href=\"/sonde\" style=\"color:#93c5fd;text-decoration:none;font-weight:600\">"
        "🎈 Wettersonden, Höhenprofil und T-Beam → /sonde</a></div>';"
    )
    out = out[:i2] + r2 + out[j2 + len(a2_e):]
    return out, (1 if out != src else 0)


# =============================================================================
# Service restart, HTTP checks, rollback
# =============================================================================

def _journal_tail(service, since_ts, lines=10):
    try:
        since_str = datetime.datetime.fromtimestamp(since_ts).strftime("%Y-%m-%d %H:%M:%S")
        r = subprocess.run(
            ["journalctl", "-u", service, "--since", since_str, "-n", str(lines), "--no-pager"],
            capture_output=True, text=True, timeout=10,
        )
        return (r.stdout or "").strip()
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
        return False, "Dashboard-Boot-Timeout auf Port %d" % port, {}

    endpoints = ["/", "/sonde", "/funk", "/wetter", "/api/funk/tbeam", "/api/sonde/full", "/api/sonde/tbeam_history"]
    results = {}
    for ep in endpoints:
        try:
            code, body = _http_get(base + ep, timeout=10)
            results[ep] = code
            if code != 200:
                return False, "HTTP %d auf %s" % (code, ep), results
            if ep == "/sonde":
                if "spLiveCard" not in body or "nav-einzeiler-v1" not in body or 'href="/sonde"' not in body:
                    return False, "/sonde Inhalt oder nav-einzeiler-v3 fehlt", results
        except Exception as exc:
            return False, "HTTP-Fehler auf %s: %s" % (ep, type(exc).__name__), results
    return True, "OK", results


def _rollback(backup_dir, target_files, existed_map):
    for name, full_path in target_files.items():
        try:
            if existed_map.get(name):
                bpath = os.path.join(backup_dir, name)
                if os.path.isfile(bpath):
                    st = os.stat(bpath)
                    shutil.copy2(bpath, full_path)
                    os.chmod(full_path, st.st_mode & 0o777)
            else:
                if os.path.exists(full_path):
                    os.unlink(full_path)
        except Exception as exc:
            print("Rollback-Warnung %s: %s" % (name, exc), file=sys.stderr)
    if not SKIP_SYSTEMD:
        try:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=False)
        except Exception:
            pass


def main():
    app_dir = APP_DIR
    if not os.path.isdir(app_dir):
        print("FEHLER: Verzeichnis nicht gefunden: %s" % app_dir, file=sys.stderr)
        return 2

    target_files = {
        "dashboard.py": os.path.join(app_dir, "dashboard.py"),
        "tbeam_status.py": os.path.join(app_dir, "tbeam_status.py"),
        "wetter_mos.py": os.path.join(app_dir, "wetter_mos.py"),
        "wetter_page.py": os.path.join(app_dir, "wetter_page.py"),
        "sonde_page.py": os.path.join(app_dir, "sonde_page.py"),
    }

    for req in ("dashboard.py", "tbeam_status.py", "wetter_mos.py", "wetter_page.py"):
        if not os.path.isfile(target_files[req]):
            print("FEHLER: Datei fehlt: %s" % target_files[req], file=sys.stderr)
            return 2

    try:
        sonde_bytes = _decode_sonde_page()
        orig_texts = {
            k: open(target_files[k], "r", encoding="utf-8").read()
            for k in ("dashboard.py", "tbeam_status.py", "wetter_mos.py", "wetter_page.py")
        }
        new_dash, ch_dash = transform_dashboard(orig_texts["dashboard.py"])
        new_tb, ch_tb = transform_tbeam(orig_texts["tbeam_status.py"])
        new_wm, ch_wm = transform_wetter_mos(orig_texts["wetter_mos.py"])
        new_wp, ch_wp = transform_wetter_page(orig_texts["wetter_page.py"])
    except ValueError as exc:
        print("ABBRUCH (Fremdanker): %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:
        print("ABBRUCH (Vorpruefung): %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2

    sp_exists = os.path.isfile(target_files["sonde_page.py"])
    if sp_exists and open(target_files["sonde_page.py"], "rb").read() == sonde_bytes:
        ch_sp = 0
    else:
        ch_sp = 1

    changes = {
        "sonde_page": ch_sp,
        "dashboard": ch_dash,
        "tbeam_status": ch_tb,
        "wetter_mos": ch_wm,
        "wetter_page": ch_wp,
    }
    ch_str = ",".join("%s:%d" % (k, v) for k, v in changes.items())

    if sum(changes.values()) == 0:
        port = _read_port(app_dir)
        print("OK %s: port=%d, changes=%s (bereits aktuell)" % (PATCH_ID, port, ch_str))
        return 0

    # Syntax-Vorpruefung in Temp-Verzeichnis
    try:
        with tempfile.TemporaryDirectory(prefix="sp-chk-") as td:
            for nm, raw in (
                ("sonde_page.py", sonde_bytes),
                ("dashboard.py", new_dash.encode("utf-8")),
                ("tbeam_status.py", new_tb.encode("utf-8")),
                ("wetter_mos.py", new_wm.encode("utf-8")),
                ("wetter_page.py", new_wp.encode("utf-8")),
            ):
                p = os.path.join(td, nm)
                open(p, "wb").write(raw)
                r = subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", p], capture_output=True, text=True)
                if r.returncode != 0:
                    print("ABBRUCH (py_compile %s): %s" % (nm, r.stderr.strip()), file=sys.stderr)
                    return 1
    except Exception as exc:
        print("ABBRUCH (Compile-Check): %s" % exc, file=sys.stderr)
        return 1

    # Backup anlegen
    ts_lbl = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(BACKUP_ROOT, "%s-%s" % (PATCH_ID, ts_lbl))
    os.makedirs(backup_dir, exist_ok=True)
    existed_map = {}
    meta_stat = {}
    for name, full_path in target_files.items():
        ex = os.path.isfile(full_path)
        existed_map[name] = ex
        if ex:
            st = os.stat(full_path)
            meta_stat[name] = (st.st_mode & 0o777, st.st_uid, st.st_gid)
            shutil.copy2(full_path, os.path.join(backup_dir, name))

    fmg_uid, fmg_gid = _fmg_ids()
    since_ts = time.time()
    try:
        if ch_sp:
            m, u, g = meta_stat.get("sonde_page.py", (0o644, fmg_uid, fmg_gid))
            _atomic_write(target_files["sonde_page.py"], sonde_bytes, mode=m, uid=u, gid=g)
        if ch_dash:
            m, u, g = meta_stat["dashboard.py"]
            _atomic_write(target_files["dashboard.py"], new_dash.encode("utf-8"), mode=m, uid=u, gid=g)
        if ch_tb:
            m, u, g = meta_stat["tbeam_status.py"]
            _atomic_write(target_files["tbeam_status.py"], new_tb.encode("utf-8"), mode=m, uid=u, gid=g)
        if ch_wm:
            m, u, g = meta_stat["wetter_mos.py"]
            _atomic_write(target_files["wetter_mos.py"], new_wm.encode("utf-8"), mode=m, uid=u, gid=g)
        if ch_wp:
            m, u, g = meta_stat["wetter_page.py"]
            _atomic_write(target_files["wetter_page.py"], new_wp.encode("utf-8"), mode=m, uid=u, gid=g)

        port = _read_port(app_dir)
        if not SKIP_SYSTEMD:
            subprocess.run(["systemctl", "restart", SERVICE_NAME], timeout=30, check=True)
            ok, reason, http_res = _wait_and_verify(port, since_ts)
            if not ok:
                tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                print("ROLLBACK (%s) aus %s ..." % (reason, backup_dir), file=sys.stderr)
                if tail:
                    print(tail, file=sys.stderr)
                _rollback(backup_dir, target_files, existed_map)
                return 1
            tb = _journal_tracebacks(SERVICE_NAME, since_ts)
            if tb > 0:
                tail = _journal_tail(SERVICE_NAME, since_ts, lines=10)
                print("ROLLBACK (tb=%d im Journal) aus %s ..." % (tb, backup_dir), file=sys.stderr)
                if tail:
                    print(tail, file=sys.stderr)
                _rollback(backup_dir, target_files, existed_map)
                return 1
            http_s = "/".join("%s:%d" % (k, v) for k, v in http_res.items())
            print("OK %s: port=%d, dienst=%s:active, http=%s, tb=%d, changes=%s, backup=%s" % (
                PATCH_ID, port, SERVICE_NAME, http_s, tb, ch_str, backup_dir
            ))
        else:
            print("OK %s: port=%d, systemd=skipped, changes=%s, backup=%s" % (
                PATCH_ID, port, ch_str, backup_dir
            ))
        return 0
    except Exception as exc:
        print("ROLLBACK (%s: %s) aus %s ..." % (type(exc).__name__, exc, backup_dir), file=sys.stderr)
        _rollback(backup_dir, target_files, existed_map)
        return 1


if __name__ == "__main__":
    sys.exit(main())
