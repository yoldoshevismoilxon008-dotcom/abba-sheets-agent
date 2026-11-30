"""Ko'prik holati: ~/.abba-koprik/state/holat.json (atomik yozish, 0600).

Faqat asyncio sikli ichidan o'zgartiriladi (bitta oqim) — qulf kerak emas.
    suv        — Telegram'dagi (egasi ko'rinishidagi) oxirgi KO'RIB CHIQILGAN xabar ID'si (so'rovchi uchun)
    korilgan   — ishlov berilgan xabar ID'lari (hodisa + so'rovchi bir xabarni ikki marta olmasin)
    suhbatlar  — {C raqami: sessiya UUID, vazifa, vaqtlar, yurishlar soni}
    ruxsatlar  — {R raqami: pochta ID, suhbat, asbob, holat (kutmoqda|ha|yo'q|yopildi)}
    navbat/joriy — bajarilishi kutilayotgan va hozir bajarilayotgan ishlar
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .sozlama import yoz_atom

VERSIYA = 1
KORILGAN_MAX = 500
SUHBAT_MAX = 300
RUXSAT_MAX = 300


def _bosh():
    return {"versiya": VERSIYA, "suv": None, "korilgan": [], "c_keyingi": 1, "r_keyingi": 1,
            "suhbatlar": {}, "ruxsatlar": {}, "navbat": [], "joriy": None, "ogoh": {}, "chiquvchi": []}


class Holat:
    def __init__(self, fayl):
        self.fayl = Path(fayl)
        self.d = _bosh()
        self.ogoh_xabar = None
        try:
            d = json.loads(self.fayl.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError("lug'at emas")
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            self._buzilgan()
            return
        bosh = _bosh()
        for k, v in bosh.items():
            x = d.get(k, v)
            if v is not None and x is not None and not isinstance(x, type(v)):
                x = v
            self.d[k] = x

    def _buzilgan(self):
        """Buzilgan fayl chetga suriladi. suv=None → eski xabarlar QAYTA bajarilmaydi. Raqamlar eski
        kartalardagi C/R raqamlari bilan to'qnashmasligi uchun vaqtdan boshlanadi."""
        try:
            os.replace(self.fayl, self.fayl.with_name(f"{self.fayl.name}.buzuq-{int(time.time())}"))
        except OSError:
            pass
        bosh = 1000 + int(time.time()) % 900000
        self.d["c_keyingi"] = self.d["r_keyingi"] = bosh
        self.ogoh_xabar = "holat fayli buzilgan edi — chetga surildi, yangidan boshlandi"

    def saqla(self):
        """ASCII JSON: juftsiz surrogat (buzuq emoji) kabi kutilmagan belgi ham saqlashni yiqitmaydi."""
        self.fayl.parent.mkdir(parents=True, exist_ok=True)
        yoz_atom(self.fayl, json.dumps(self.d, ensure_ascii=True, indent=1))

    # ---------------------------------------------------------------- xabarlar
    @property
    def suv(self):
        return self.d.get("suv")

    @suv.setter
    def suv(self, mid):
        self.d["suv"] = int(mid)

    def korildimi(self, mid):
        return int(mid) in set(self.d["korilgan"])

    def belgila(self, mid):
        k = self.d["korilgan"]
        if int(mid) not in k:
            k.append(int(mid))
        if len(k) > KORILGAN_MAX:
            del k[:len(k) - KORILGAN_MAX]

    # ---------------------------------------------------------------- suhbatlar
    def yangi_suhbat(self, vazifa, sessiya, vaqt=None):
        n = int(self.d["c_keyingi"])
        self.d["c_keyingi"] = n + 1
        self.d["suhbatlar"][str(n)] = {"sessiya": str(sessiya), "vazifa": str(vazifa)[:300],
                                       "boshlandi": vaqt or time.time(), "oxirgi": None,
                                       "yurish": 0, "boshlangan": False}
        s = self.d["suhbatlar"]
        if len(s) > SUHBAT_MAX:
            for eski in sorted(s, key=int)[:len(s) - SUHBAT_MAX]:
                s.pop(eski, None)
        return n

    def suhbat(self, n):
        return self.d["suhbatlar"].get(str(int(n)))

    # ---------------------------------------------------------------- ruxsatlar
    def yangi_ruxsat(self, rid, c, asbob, vaqt=None):
        k = int(self.d["r_keyingi"])
        self.d["r_keyingi"] = k + 1
        self.d["ruxsatlar"][str(k)] = {"id": str(rid), "c": c, "asbob": str(asbob or "?")[:80],
                                       "holat": "kutmoqda", "vaqt": vaqt or time.time()}
        r = self.d["ruxsatlar"]
        if len(r) > RUXSAT_MAX:
            for eski in sorted(r, key=int)[:len(r) - RUXSAT_MAX]:
                r.pop(eski, None)
        return k

    def ruxsat(self, k):
        return self.d["ruxsatlar"].get(str(int(k)))

    def ruxsat_idsi(self, rid):
        for k, r in self.d["ruxsatlar"].items():
            if r.get("id") == rid:
                return int(k), r
        return None, None

    def kutayotgan_ruxsatlar(self):
        return [(int(k), r) for k, r in self.d["ruxsatlar"].items() if r.get("holat") == "kutmoqda"]

    # ---------------------------------------------------------------- navbat
    @property
    def navbat(self):
        return self.d["navbat"]

    @property
    def joriy(self):
        return self.d.get("joriy")

    @joriy.setter
    def joriy(self, ish):
        self.d["joriy"] = ish

    # ---------------------------------------------------------------- bir martalik ogohlantirish
    def ogoh_kerakmi(self, kalit, kun=None):
        """Bir xil muammo haqida kuniga bir marta (launchd qayta ishga tushirsa ham spam bo'lmasin)."""
        kun = kun or time.strftime("%F")
        if self.d["ogoh"].get(kalit) == kun:
            return False
        self.d["ogoh"][kalit] = kun
        return True

    def ogoh_tozala(self, kalit):
        self.d["ogoh"].pop(kalit, None)
