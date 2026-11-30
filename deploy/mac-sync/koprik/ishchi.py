"""Ko'prik ishchisi: Telegram xabari → navbat → `claude -p` → javob kartalari; ruxsat pochtasi.

Telethon'dan mustaqil — xabar lug'at bo'lib keladi (tg.py yasaydi), testlar soxta bot va soxta
yurgizuvchi bilan sinaydi:
    m = {"id": int, "text": str, "media": bool, "reply_text": str|None, "date": float, "outgoing": bool,
         "forward": bool, "reply_forward": bool}

Kafolatlar:
  * har xabar ko'pi bilan BIR marta bajariladi (ishlovdan oldin belgilanadi — qayta ishga tushsa ham
    vazifa ikki marta bajarilmaydi);
  * bir vaqtda bitta `claude` (navbat) — bitta sessiyaga ikki yurish yozmaydi, limit tejaladi;
  * Claude'ga yetmagan matn (auth, limit, uzilish) suhbatda saqlanadi va keyingi yurishda beriladi;
  * ruxsat javoblari navbatsiz, darhol (ishlayotgan Claude shu javobni kutib turibdi);
  * ruxsat faqat egasiga YETGAN kartaga, kartaning o'ziga (nonce bilan) yozilgan aniq «ha» bilan;
    karta to'liq ko'rinmasa — avval to'liq matn hujjat bo'lib boradi;
  * muhim xabar (javob, natija) yetmasa — chiquvchi navbatda qoladi va qayta yuboriladi.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import secrets
import sys
import time
import uuid
from pathlib import Path

from . import claude_run, qoida, xavf
from .sozlama import log as _log
from .sozlama import redakt, yoz_atom

MAX_BOLAK = 6           # ~20 ming belgidan uzun javob — birinchi bo'lak + to'liq matn fayl bo'lib
TIK_S = 4.5             # «yozmoqda…» belgisi (Telegram ~5 s ko'rsatadi)
YURAK_S = 15 * 60       # uzoq ishda «hali ishlayapman»
POCHTA_S = 1.0
AUTH_KESH_S = 600
CHIQUVCHI_S = 30        # yetmagan xabarlarni qayta yuborish oralig'i
CHIQUVCHI_MAX_S = 24 * 3600
KARTA_URINISH_S = 5     # yetmagan ruxsat kartasini qayta yuborish oralig'i
UZUN_C = 3900           # shundan uzun «/c» — Telegram ilovasi bo'lgan bo'lishi mumkin
AVTO_ROYXAT_MAX = 50
SERVER = Path(__file__).with_name("ruxsat_server.py")
_RID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_RUN_C = re.compile(r"^C(\d+)-\d+")
_HOLAT_NOMI = {"ha": "ruxsat berilgan", "yo'q": "rad etilgan", "shartli": "shart bilan qaytarilgan",
               "yopildi": "vaqti o'tgan"}


def _ochir(*yollar):
    for p in yollar:
        try:
            Path(p).unlink()
        except OSError:
            pass


def _mtime(p):
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


class Koprik:
    def __init__(self, sz, holat, bot, *, yurgizuvchi=None, auth=None, python=None, soat=time.time,
                 launchd=None):
        self.sz, self.holat, self.bot = sz, holat, bot
        self.yurgiz = yurgizuvchi or claude_run.yurgiz
        self._auth_f = auth or (lambda: claude_run.auth_holati(self.sz, claude_run.bola_muhit()))
        self.python = python or sys.executable or "/usr/bin/python3"
        self.soat = soat
        self._launchd = launchd             # None → birinchi kerak bo'lganda LaunchAgents'dan o'qiladi
        self._sikl = None                   # asyncio primitivlari sikl ichida yaratiladi (Python 3.9:
        self._qulf = None                   # Lock/Event yaratilgan siklga bog'lanadi)
        self._uygot = None
        self._proc = None
        self._joriy_c = None
        self._joriy_run = None
        self._toxtatildi = False
        self._bekor_c = None                # «to'xtat»: joriy ish hali yurgizilmagan bo'lsa
        self._yurildi = None                # joriy ishning claude yurishi tugagan (javob yuborilmoqda)
        self._avto = {}                     # run_id → {"ildiz": [..], "domen": set(), "soni", "royxat"}
        self._auth = None
        self._auth_vaqt = None
        self._chiquvchi_vaqt = 0.0
        self._qayta_mumkin = False
        self._karta_vaqt = {}               # R → oxirgi yuborish urinishi (monotonic)

    def _p(self):
        """Faqat ishlayotgan sikl ichidan chaqiriladi (xabar, ishchi, pochta, tikla)."""
        sikl = asyncio.get_running_loop()
        if self._sikl is not sikl:
            oldin = self._uygot is not None and self._uygot.is_set()
            self._sikl, self._qulf, self._uygot = sikl, asyncio.Lock(), asyncio.Event()
            if oldin:
                self._uygot.set()

    def log(self, s):
        _log(self.sz, s)

    def _launchd_p(self):
        if self._launchd is None:
            self._launchd = xavf.launchd_papkalar(self.sz.uy)
        return self._launchd

    # ---------------------------------------------------------------- Telegram'ga yuborish
    def _natija_r(self, r):
        """Bot API javobi → message|None; oxirgi xato turi (qayta urinsa bo'ladimi) eslab qolinadi."""
        if r and r.get("ok"):
            self._qayta_mumkin = False
            return r.get("result") or {}
        kod = int((r or {}).get("error_code") or 0)
        self._qayta_mumkin = r is None or kod == 429 or kod >= 500
        return None

    async def _yubor(self, matn_html, oddiy, umumiy=True):
        """HTML; Telegram rad etsa (400) yoki ko'rinadigan uzunlik oshsa — oddiy matn. → message|None.
        umumiy=False — ruxsat kartasi: faqat aniq sirlar almashtiriladi (kartada o'zgarish bo'lmasin)."""
        if qoida.korinadigan(matn_html) <= qoida.TG_CHEGARA:
            r = await asyncio.to_thread(self.bot.yubor, matn_html, True, umumiy)
            if r and r.get("ok"):
                return self._natija_r(r)
            if r is None:
                return self._natija_r(r)    # tarmoq — oddiy matn ham o'tmaydi
        if oddiy is None:
            return self._natija_r(None)
        return self._natija_r(await asyncio.to_thread(self.bot.yubor, oddiy, False, umumiy))

    async def _oddiy(self, matn):
        return self._natija_r(await asyncio.to_thread(self.bot.yubor, matn, False))

    async def _muhim(self, h, p=None):
        """Javob va natija xabarlari: tarmoq yoki Telegram vaqtinchalik xatosida — chiquvchi navbatga,
        keyin qayta yuboriladi (400 kabi doimiy rad qayta urinilmaydi)."""
        try:
            r = await (self._yubor(h, p) if p is not None else self._oddiy(h))
        except Exception as e:              # noqa: BLE001 — IncompleteRead va h.k.: navbatga
            self.log(f"xabar yuborishda xato: {type(e).__name__}")
            r, self._qayta_mumkin = None, True
        if r is None and self._qayta_mumkin:
            ch = self.holat.d.setdefault("chiquvchi", [])
            ch.append({"h": h, "p": p, "vaqt": self.soat(), "urinish": 0})
            del ch[:-50]
            self.holat.saqla()
            self.log("xabar yetmadi — chiquvchi navbatga qo'yildi")
        return r

    async def _chiquvchi_yubor(self):
        ch = self.holat.d.get("chiquvchi") or []
        if not ch or time.monotonic() - self._chiquvchi_vaqt < CHIQUVCHI_S:
            return
        self._chiquvchi_vaqt = time.monotonic()
        while ch:
            x = ch[0]
            if self.soat() - float(x.get("vaqt") or 0) > CHIQUVCHI_MAX_S:
                ch.pop(0)
                self.log("chiquvchi: 24 soatdan eski xabar tashlandi")
                continue
            belgi = "\n\n(kechikib yetkazildi)"
            try:
                if x.get("p") is not None:
                    r = await self._yubor(x["h"] + html.escape(belgi, quote=False), x["p"] + belgi)
                else:
                    r = await self._oddiy(x["h"] + belgi)
            except Exception:               # noqa: BLE001
                r, self._qayta_mumkin = None, True
            if r is None and self._qayta_mumkin:
                x["urinish"] = int(x.get("urinish") or 0) + 1
                break                       # tarmoq hali yo'q — keyingi safar
            ch.pop(0)
            if r is None:                   # doimiy rad (400): navbatni to'smasin — faylga, egaga qisqa xabar
                fayl = self.sz.javoblar / f"yetmagan-{int(self.soat())}-{len(ch)}.txt"
                try:
                    yoz_atom(fayl, (x.get("p") if x.get("p") is not None else x.get("h") or "") + "\n")
                except OSError:
                    fayl = "(yozilmadi)"
                await self._oddiy(f"⚠️ Bitta xabarni Telegram qabul qilmadi — matni Mac'da: {fayl}")
        self.holat.saqla()

    # ---------------------------------------------------------------- kiruvchi xabar
    async def xabar(self, m):
        """Egasining WALL-E chatidagi CHIQUVCHI xabari. → natija nomi (testlar uchun) yoki None."""
        self._p()
        async with self._qulf:
            mid = int(m["id"])
            if not m.get("outgoing") or self.holat.korildimi(mid):
                return None
            msg = {"text": "" if m.get("media") else str(m.get("text") or "")}
            if m.get("forward"):
                msg["forward_origin"] = {"type": "telethon"}
            rmatn = None
            if m.get("reply_text") is not None:
                rmatn = str(m.get("reply_text") or "")
                msg["reply_to_message"] = {"text": rmatn}
                if m.get("reply_forward"):
                    msg["reply_to_message"]["forward_origin"] = {"type": "telethon"}
            t = qoida.turi(msg)
            self.holat.belgila(mid)
            if t is None:
                self.holat.saqla()
                return None
            try:
                yosh = self.soat() - float(m.get("date") or self.soat())
                if yosh > float(self.sz["eski_soat"]) * 3600:
                    await self._oddiy(
                        f"⏰ Bu xabar {int(yosh // 3600)} soat oldin kelgan (Mac uxlab yotgan edi) — "
                        f"bajarmadim: «{qoida.qisqa(qoida.zararsiz(msg['text']), 80)}». "
                        "Hali kerak bo'lsa, matnini qayta yozib yuboring (forward emas).")
                    return "eski"
                if t[0] == "ruxsat":
                    return await self._ruxsat_javobi(t[1], t[2], rmatn or "")
                if t[0] == "yangi":
                    return await self._yangi(t[1], mid)
                return await self._davom(t[1], t[2], mid)
            finally:
                self.holat.saqla()

    async def _yangi(self, vazifa, mid):
        if not vazifa:
            await self._oddiy(qoida.YORDAM)
            return "bosh"
        n = self.holat.yangi_suhbat(vazifa, str(uuid.uuid4()), self.soat())
        s = self.holat.suhbat(n)
        s["birinchi"] = vazifa
        s["kutilgan"] = [vazifa]
        s["urllar"] = qoida.urllar(vazifa)[:50]
        izoh = ("\n⚠️ Xabar Telegram chegarasiga yaqin — ilova uni bo'lgan bo'lishi mumkin. Davomini shu "
                "kartaga reply qilib yuboring." if len(vazifa) >= UZUN_C else "")
        return await self._navbatga({"tur": "yangi", "c": n, "matn": vazifa, "msg": mid,
                                     "vaqt": self.soat(), "izoh": izoh})

    async def _davom(self, n, matn, mid):
        s = self.holat.suhbat(n)
        if not s:
            await self._oddiy(f"C{n} suhbati topilmadi (eski yoki o'chirilgan). Yangi vazifa: /c <matn>")
            return "topilmadi"
        if qoida.toxtatmi(matn):
            return await self._toxtat(n)
        u = s.setdefault("urllar", [])
        u.extend(x for x in qoida.urllar(matn) if x not in u)
        del u[:-50]
        return await self._navbatga({"tur": "davom", "c": n, "matn": matn, "msg": mid, "vaqt": self.soat()})

    async def _navbatga(self, ish):
        oldin = len(self.holat.navbat) + (1 if self.holat.joriy else 0)
        self.holat.navbat.append(ish)
        self.holat.saqla()
        if oldin:
            await self._oddiy(f"{qoida.sarlavha(ish['c'])} · ⏳ navbatda ({oldin + 1}-o'rin): "
                              f"«{qoida.qisqa(qoida.zararsiz(ish['matn']), 80)}»" + ish.get("izoh", ""))
        self._uygot.set()
        return "navbat"

    async def _toxtat(self, n):
        """Suhbatning navbatdagi ishlari olib tashlanadi; ishlayotgan yoki boshlanayotgan yurish to'xtaydi."""
        oldin = len(self.holat.navbat)
        self.holat.navbat[:] = [i for i in self.holat.navbat if int(i.get("c") or 0) != n]
        olindi = oldin - len(self.holat.navbat)
        self.holat.saqla()
        qoshimcha = f" Navbatdagi {olindi} ta ish ham olib tashlandi." if olindi else ""
        if self._joriy_c == n and self._proc is not None and self._proc.returncode is None:
            self._toxtatildi = True
            asyncio.ensure_future(claude_run.toxtat(self._proc))
            await self._oddiy(f"{qoida.sarlavha(n)} · ⏹ to'xtatyapman…{qoshimcha}")
            return "toxtat"
        j = self.holat.joriy
        if j and int(j.get("c") or 0) == n:
            chiqqan = self._joriy_c == n and self._proc is not None and self._proc.returncode is not None
            if self._yurildi == n or chiqqan:      # claude chiqib bo'lgan — natija yuborilmoqda
                await self._oddiy(f"{qoida.sarlavha(n)} · ishi allaqachon tugagan — javob yuborilmoqda."
                                  f"{qoshimcha}")
                return "toxtat-kech"
            self._bekor_c = n               # navbatdan olingan, lekin hali yurgizilmagan
            self._toxtatildi = self._joriy_c == n
            await self._oddiy(f"{qoida.sarlavha(n)} · ⏹ to'xtatildi (ish boshlanmasdan).{qoshimcha}")
            return "toxtat"
        if olindi:
            await self._oddiy(f"{qoida.sarlavha(n)} · ⏹ navbatdan olib tashlandi ({olindi} ta ish).")
            return "navbatdan"
        await self._oddiy(f"C{n} hozir ishlamayapti — to'xtatadigan narsa yo'q.")
        return "toxtat-yoq"

    # ---------------------------------------------------------------- navbat ishchisi
    async def ishchi(self):
        self._p()
        while True:
            if not self.holat.navbat:
                self._uygot.clear()
                await self._uygot.wait()
                continue
            ish = self.holat.navbat.pop(0)
            self._bekor_c = None
            self._yurildi = None
            self.holat.joriy = ish
            self.holat.saqla()
            try:
                await self._bajar(ish)
            except asyncio.CancelledError:
                raise                       # joriy holatda qoladi → keyingi ishga tushishda «uzildi»
            except Exception as e:          # noqa: BLE001
                self.log(f"XATO bajarish C{ish.get('c')}: {type(e).__name__}: {e}")
                await self._muhim(f"{qoida.sarlavha(ish['c'])} · ❌ ko'prik xatosi ({type(e).__name__}). "
                                  "Qayta urinish: shu xabarga reply.")
            self.holat.joriy = None
            self._yurildi = None
            self.holat.saqla()

    async def _obuna(self):
        """FAQAT obuna: `claude auth status` (inference emas). Muvaffaqiyat 10 daqiqa keshlanadi."""
        if self._auth_vaqt is not None and time.monotonic() - self._auth_vaqt < AUTH_KESH_S:
            return self._auth
        ok, usul = await asyncio.to_thread(self._auth_f)
        self._auth = (ok, usul)
        self._auth_vaqt = time.monotonic() if ok else None
        return ok, usul

    @staticmethod
    def _prompt(s, yangi_sessiya=False):
        """Claude'ga yetmagan matnlar (kutilgan). Yangi sessiyada asl vazifa doim boshida; suhbat ilgari
        muvaffaqiyatli tugagan bo'lsa — asl vazifa BUYRUQ emas, kontekst (qayta bajarilmasin)."""
        k = [str(x) for x in (s.get("kutilgan") or []) if str(x).strip()]
        birinchi = str(s.get("birinchi") or "")
        if yangi_sessiya and birinchi and (s.get("yurgan") or int(s.get("ok_soni") or 0) > 0):
            yangi = [x for x in k if x != birinchi] or ["davom et"]
            return ("Bu suhbatning oldingi konteksti (transkripti) yo'qolgan. Avval shu vazifa berilgan va u "
                    f"BAJARILGAN yoki QISMAN bajarilgan — uni boshidan QAYTA BAJARMANG:\n«{birinchi}»\n\n"
                    "Avval holatni tekshiring (nima allaqachon qilingan), so'ng faqat quyidagini bajaring:\n"
                    + "\n\n".join(yangi))
        if yangi_sessiya and birinchi and (not k or k[0] != birinchi):
            k = [birinchi] + k
        if not k:
            return "davom et"
        return k[0] + "".join(f"\n\n— Egasining keyingi xabari:\n{x}" for x in k[1:])

    async def _bajar(self, ish):
        n = int(ish["c"])
        sarl = qoida.sarlavha(n)
        s = self.holat.suhbat(n)
        if not s:
            await self._oddiy(f"C{n} suhbati topilmadi.")
            return
        davom = ish.get("tur") == "davom"
        if davom:
            s.setdefault("kutilgan", []).append(str(ish.get("matn") or ""))
            self.holat.saqla()

        def bekormi():
            if self._bekor_c != n:
                return False
            if davom and s.get("kutilgan"):
                s["kutilgan"].pop()         # to'xtatilgan ko'rsatma keyingi safar yuborilmasin
                self.holat.saqla()
            return True

        if bekormi():
            return
        ok, usul = await self._obuna()
        if not ok:
            sabab = (f"Claude obuna orqali emas, «{usul}» bilan kirgan — ko'prik faqat obuna limitida "
                     "ishlaydi" if usul not in ("", "none") else
                     "Mac'dagi Claude kirmagan yoki `claude auth status` ishlamadi")
            await self._muhim(f"{sarl} · 🔑 {sabab}. Mac'da Terminal: claude → /login. "
                              "Keyin shu xabarga «davom et» deb reply qiling (vazifa saqlangan).")
            return
        if bekormi():
            return
        yangi = not s.get("boshlangan")
        s["yurish"] = int(s.get("yurish") or 0) + 1
        run_id = f"C{n}-{s['yurish']}"
        await self._oddiy(f"{sarl} · ⏳ {'boshladim' if yangi else 'davom etyapman'}: "
                          f"«{qoida.qisqa(qoida.zararsiz(ish.get('matn')), 90)}»" + ish.get("izoh", ""))
        nat = await self._yurish(n, s, self._prompt(s, yangi), run_id, yangi)
        if nat["tur"] == "yoq_sessiya" and not yangi:
            self.log(f"C{n}: sessiya topilmadi — yangidan (asl vazifa kontekst sifatida)")
            s["boshlangan"] = False
            nat = await self._yurish(n, s, self._prompt(s, True), run_id, True)
            nat["izoh"] = "ℹ️ Oldingi suhbat konteksti topilmadi — Claude asl vazifani bilib, yangidan davom etdi."
        elif nat["tur"] == "band_sessiya" and yangi:
            # Sessiya bor (oldingi yurish transkriptni yozib uzilgan) — unda asl matn bor: faqat yangisi
            self.log(f"C{n}: sessiya allaqachon bor — davom ettiriladi")
            s["boshlangan"] = True
            oxirgi = [x for x in (s.get("kutilgan") or []) if str(x).strip()][-1:] or ["davom et"]
            nat = await self._yurish(n, s, oxirgi[0], run_id, False)
        self._yurildi = n
        if nat["tur"] in ("ok", "chegara", "toxtatildi", "vaqt") or (nat["tur"] == "xato" and nat.get("json")):
            s["kutilgan"] = []              # model matnni oldi (transkriptda)
        if nat["tur"] == "ok":
            s["ok_soni"] = int(s.get("ok_soni") or 0) + 1
        s["oxirgi"] = self.soat()
        self.holat.saqla()
        await self._natija(n, run_id, nat)

    def _jarayon(self, proc):
        self._proc = proc
        if self._bekor_c is not None and self._bekor_c == self._joriy_c:
            self._toxtatildi = True
            asyncio.ensure_future(claude_run.toxtat(proc))

    async def _yurish(self, n, s, prompt, run_id, yangi):
        self.sz.papkalar()
        mcp = self.sz.run_dir / f"{run_id}.mcp.json"
        yoz_atom(mcp, json.dumps(claude_run.mcp_sozlama(self.sz, run_id, self.python, SERVER)))
        cmd = claude_run.buyruq(self.sz, mcp_fayl=mcp, sessiya=s["sessiya"], yangi=yangi)
        self._joriy_c, self._joriy_run, self._toxtatildi = n, run_id, False
        self._avto.setdefault(run_id, {"ildiz": [], "domen": set(), "soni": 0, "royxat": []})
        tik = asyncio.ensure_future(self._tik(n))
        try:
            rc, out, err, vt = await self.yurgiz(cmd, prompt, claude_run.bola_muhit(), self.sz.ish,
                                                 float(self.sz["ish_daq"]) * 60, jarayon=self._jarayon)
        finally:
            tik.cancel()
            self._proc, self._joriy_c, self._joriy_run = None, None, None
            _ochir(mcp)
            self._run_tozala(run_id)
        nat = claude_run.natija(rc, out, err, vt)
        if nat.get("json") and nat.get("sessiya"):
            s["boshlangan"] = True
            s["yurgan"] = True              # model kamida bir marta ishlagan (qisman bo'lsa ham)
        if self._toxtatildi:
            if nat["tur"] == "ok":
                nat["kech_toxtat"] = True
            else:
                nat["tur"] = "toxtatildi"
        a = self._avto.pop(run_id, {})
        nat["avto"], nat["avto_royxat"] = a.get("soni", 0), a.get("royxat", [])
        self.log(f"C{n} {run_id}: {nat['tur']} rc={rc} narx={nat.get('narx')} rad={len(nat['rad'])} "
                 f"avto={nat['avto']}")
        return nat

    def _run_tozala(self, run_id):
        """Yurish tugadi: uning serveri yo'q — kutayotgan so'rovlari yopiladi, fayllari o'chadi."""
        for f in self.sz.pochta.glob(f"{run_id}-*.req.json"):
            _ochir(f, f.with_name(f.name.replace(".req.json", ".res.json")))

    async def _tik(self, n):
        boshlandi = time.monotonic()
        keyingi = boshlandi + YURAK_S
        while True:
            kutyapti = any(r.get("c") == n for _, r in self.holat.kutayotgan_ruxsatlar())
            if not kutyapti:                # ruxsat kutilayotganda «yozmoqda…» chalg'itadi
                try:
                    await asyncio.to_thread(self.bot.harakat, "typing")
                except Exception:           # noqa: BLE001
                    pass
            await asyncio.sleep(TIK_S)
            if time.monotonic() >= keyingi:
                keyingi += YURAK_S
                daq = int((time.monotonic() - boshlandi) // 60)
                await self._oddiy(f"{qoida.sarlavha(n)} · ⏳ hali ishlayapman ({daq} daq). "
                                  "To'xtatish: shu xabarga «to'xtat».")

    # ---------------------------------------------------------------- natija
    async def _natija(self, n, run_id, nat):
        t, sarl = nat["tur"], qoida.sarlavha(n)
        if t == "ok":
            await self._javob(n, run_id, nat)
            return
        if t == "limit":
            x = (f"{sarl} · ⛔ Claude obuna limiti tugagan" + (f" (tiklanadi: {nat['reset']})" if nat.get("reset") else "")
                 + ". Vazifa to'xtadi — limit tiklangach shu xabarga «davom et» deb reply qiling.")
        elif t == "auth":
            x = (f"{sarl} · 🔑 Mac'dagi Claude kirishi (claude.ai login) ishlamayapti. Mac'da Terminal: "
                 "claude → /login, keyin shu xabarga «davom et» deb reply qiling.")
        elif t == "vaqt":
            x = (f"{sarl} · ⌛ {int(float(self.sz['ish_daq']))} daqiqada tugamadi — to'xtatildi. Qilingan ish "
                 "sessiyada saqlangan; davom ettirish: shu xabarga reply.")
        elif t == "chegara":
            x = (f"{sarl} · ⚠️ {'qadamlar' if nat.get('chegara') == 'qadamlar' else 'byudjet'} chegarasiga "
                 "yetdi. Davom ettirish: shu xabarga «davom et» deb reply qiling.")
        elif t == "toxtatildi":
            x = f"{sarl} · ⏹ To'xtatildi. Davom ettirish: shu xabarga reply."
        else:
            x = (f"{sarl} · ❌ Claude xatosi: {qoida.qisqa(qoida.zararsiz(redakt(nat.get('matn') or '')), 300)}. "
                 "Qayta urinish: shu xabarga reply.")
        for qator in (nat.get("izoh"), qoida.rad_izohi(nat.get("rad")), self._avto_izohi(nat)):
            if qator:
                x += "\n" + qator
        await self._muhim(x)

    @staticmethod
    def _avto_izohi(nat):
        k = int(nat.get("avto") or 0)
        if not k:
            return ""
        royxat = [qoida.zararsiz(x) for x in (nat.get("avto_royxat") or [])]
        qatorlar = "".join(f"\n  • {x}" for x in royxat[:10])
        qolgan = f"\n  … yana {k - 10} ta (to'liq ro'yxat: koprik.log)" if k > 10 else ""
        return f"✏️ Kartasiz tasdiqlandi ({k}): «ha hammasi» yoki o'zingiz yuborgan havola bo'yicha:{qatorlar}{qolgan}"

    async def _javob(self, n, run_id, nat):
        matn = redakt((nat.get("matn") or "").strip()) or "(Claude bo'sh javob qaytardi)"
        fayl = self.sz.javoblar / f"{run_id}.md"
        try:
            yoz_atom(fayl, matn + "\n")
        except OSError:
            fayl = None
        oxir = [x for x in (nat.get("izoh"), "ℹ️ To'xtatish kelganda ish allaqachon tugagan edi."
                            if nat.get("kech_toxtat") else "", qoida.rad_izohi(nat.get("rad")),
                            self._avto_izohi(nat)) if x]
        bol = qoida.bolaklar(qoida.zararsiz(matn))
        hujjat = len(bol) > MAX_BOLAK
        if hujjat:
            bol = bol[:1]
            oxir.append("📎 Javob uzun — to'liq matn keyingi faylda.")
        oxir.append("↩️ Davom ettirish — shu xabarga reply.")
        oxir_matn = "\n".join(oxir)
        # Oxirgi bo'lak + izohlar (avto-tasdiqlar ro'yxati uzun bo'lishi mumkin) bitta xabarga sig'masa —
        # izohlar alohida (o'z 🤖C sarlavhasi bilan) yuboriladi: hech biri kesilib yo'qolmasin
        alohida = bool(bol) and qoida.u16(bol[-1]) + qoida.u16(oxir_matn) + 40 > qoida.KARTA_MAX
        k = len(bol)
        for i, b in enumerate(bol, 1):
            bosh = qoida.sarlavha(n, i, k)
            h, p = bosh + "\n\n" + qoida.md_html(b), bosh + "\n\n" + b
            if i == k and not alohida:
                h += "\n\n" + html.escape(oxir_matn, quote=False)
                p += "\n\n" + oxir_matn
            await self._muhim(h, p)
        if alohida:
            for b in qoida.bolaklar(oxir_matn):
                await self._muhim(f"{qoida.sarlavha(n)} · izoh\n\n{b}")
        if hujjat:
            try:
                r = await asyncio.to_thread(self.bot.hujjat, f"{run_id}.md", matn.encode("utf-8"),
                                            f"{qoida.sarlavha(n)} · to'liq javob")
            except Exception:               # noqa: BLE001
                r = None
            if not (r and r.get("ok")):
                await self._muhim(f"{qoida.sarlavha(n)} · faylni yuborib bo'lmadi — Mac'da: {fayl}")

    # ---------------------------------------------------------------- ruxsat pochtasi
    def _javob_yoz(self, rid, javob):
        if not _RID.match(str(rid)):
            raise ValueError("noto'g'ri so'rov ID")
        yoz_atom(self.sz.pochta / f"{rid}.res.json", json.dumps(javob, ensure_ascii=True))

    async def pochta(self):
        self._p()
        while True:
            try:
                await self.pochta_bir()
            except asyncio.CancelledError:
                raise
            except Exception as e:          # noqa: BLE001
                self.log(f"XATO pochta: {type(e).__name__}: {e}")
            await asyncio.sleep(POCHTA_S)

    def _avto_sabab(self, run, c, nom, kirish):
        """Kartasiz tasdiq sababi (faqat JORIY yurish uchun) yoki None. Sirga o'xshash qismli so'rov — doim karta."""
        if not run or run != self._joriy_run or qoida.sir_bormi(kirish):
            return None
        a = self._avto.get(run) or {}
        if nom == "WebFetch":
            url = str(kirish.get("url") or "")
            kalit = qoida.url_kalit(url)
            if kalit is None:
                return None                 # aldovchi havola («\\», «@», bo'shliq…) — doim karta
            s = self.holat.suhbat(c) if c else None
            if s and kalit in {qoida.url_kalit(u) for u in s.get("urllar") or []}:
                return "egasi yuborgan havola"
            if qoida.url_host(url) in a.get("domen", set()):
                return "«ha hammasi» — sayt"
            return None
        if nom in qoida.TAHRIR_ASBOB and a.get("ildiz"):
            yol = str(kirish.get("file_path") or kirish.get("notebook_path") or "")
            for ildiz in a["ildiz"]:
                ok, _ = xavf.avto_tahrir(yol, ildiz, self.sz.uy, self._launchd_p())
                if ok:
                    return "«ha hammasi» — loyiha"
        return None

    def _karta_ogohlari(self, nom, kirish):
        """(ogohlantirishlar, «ha hammasi» tavsifi, «ha hammasi» kaliti). Xato bo'lsa — ehtiyotkor natija."""
        try:
            ogoh, tavsif, kalit = [], None, None
            if qoida.sir_bormi(kirish):
                return ogoh, None, None     # sir ko'rinishidagi qismli so'rovga «ha hammasi» yo'q
            if nom in qoida.TAHRIR_ASBOB:
                yol = str(kirish.get("file_path") or kirish.get("notebook_path") or "")
                sabab = xavf.xavfli_yol(yol, self.sz.uy, self._launchd_p()) if yol else "yo'l ko'rsatilmagan"
                if sabab:
                    ogoh.append(f"⚠️ {sabab} — «ha hammasi» bunga tarqalmaydi.")
                else:
                    ildiz = xavf.loyiha_ildizi(yol, self.sz.uy)
                    if ildiz is not None:
                        tavsif = (f"shu git loyihasidagi ({_qisqa_yol(ildiz, self.sz.uy)}) MAVJUD kod/matn "
                                  "fayllarining keyingi tahrirlari")
                        kalit = ["ildiz", str(ildiz)]
            elif nom == "WebFetch":
                h = qoida.url_host(kirish.get("url"))
                if h is None:
                    ogoh.append("⚠️ Havola g'alati ko'rinishda (\\, @, bo'shliq yoki boshqa belgi) — "
                                "haqiqiy manzili boshqacha bo'lishi mumkin.")
                else:
                    tavsif, kalit = f"shu saytdagi ({h}) sahifalar", ["domen", h]
            return ogoh, tavsif, kalit
        except Exception as e:              # noqa: BLE001 — TCC, ENAMETOOLONG
            return [f"⚠️ Yo'lni tekshirib bo'lmadi ({type(e).__name__})."], None, None

    async def pochta_bir(self):
        p = self.sz.pochta
        if not p.is_dir():
            return
        mavjud = {f.name[:-len(".req.json")]: f for f in p.glob("*.req.json")}
        for rid in sorted(mavjud, key=lambda r: _mtime(mavjud[r])):
            if not _RID.match(rid) or (p / f"{rid}.res.json").exists():
                continue                    # javob yozilgan (yoki eski so'rov rad etilgan)
            k, r = self.holat.ruxsat_idsi(rid)
            if k is None:
                try:
                    d = json.loads(mavjud[rid].read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                run = str(d.get("run") or "")
                m = _RUN_C.match(run)
                c = int(m.group(1)) if m else None
                nom = str(d.get("tool_name") or "?")
                kir = d.get("input") if isinstance(d.get("input"), dict) else {}
                if nom == "Skill":
                    # Oddiy skill'larni Claude Code o'zi so'ramasdan ochadi; bu yerga faqat o'z
                    # allowed-tools/hook'i bor skill keladi — tasdiqlansa, yurish oxirigacha Write va
                    # Bash(…) kartasiz o'tardi (ko'rik 30.11). Shuning uchun doim rad.
                    self._javob_yoz(rid, {"behavior": "deny", "message":
                                          "Ko'prikda o'z ruxsatlari (allowed-tools) bor skill'lar o'chirilgan. "
                                          "Skill ko'rsatmalariga qo'lda amal qiling — har amal alohida karta bilan."})
                    self.log(f"skill rad etildi: {run} {qoida.qisqa(json.dumps(kir, ensure_ascii=False), 120)}")
                    continue
                sabab = self._avto_sabab(run, c, nom, kir)
                if sabab:
                    self._javob_yoz(rid, {"behavior": "allow"})
                    a = self._avto.setdefault(run, {"ildiz": [], "domen": set(), "soni": 0, "royxat": []})
                    a["soni"] = int(a.get("soni") or 0) + 1
                    a.setdefault("royxat", [])
                    obyekt = kir.get("file_path") or kir.get("notebook_path") or kir.get("url") or "?"
                    belgi = f"{nom}: {qoida.qisqa(qoida.korinadigan_qil(obyekt)[0], 120)}"
                    if len(a["royxat"]) < AVTO_ROYXAT_MAX:
                        a["royxat"].append(belgi)
                    self.log(f"avto-ruxsat {run} {belgi} ({sabab})")
                    continue
                ogoh, tavsif, kalit = self._karta_ogohlari(nom, kir)
                k = self.holat.yangi_ruxsat(rid, c, nom, self.soat())
                r = self.holat.ruxsat(k)
                r.update(sorov={"tool_name": nom, "input": kir}, run=run, yuborildi=False,
                         hammasi=kalit, hammasi_tavsif=tavsif, ogoh=ogoh, nonce=secrets.token_hex(3))
                self.holat.saqla()
            if r.get("holat") != "kutmoqda" or r.get("yuborildi"):
                continue
            if time.monotonic() - self._karta_vaqt.get(k, -1e9) < KARTA_URINISH_S:
                continue                    # yetmagan kartani har soniya qayta urinmaymiz
            self._karta_vaqt[k] = time.monotonic()
            await self._karta_yubor(k, r)
        for k, r in self.holat.kutayotgan_ruxsatlar():
            if r.get("id") not in mavjud:
                r["holat"] = "yopildi"
                r.pop("sorov", None)
                self.holat.saqla()
                if r.get("yuborildi"):
                    await self._oddiy(f"⌛ R{k}: so'rov yopildi (javob kutish vaqti tugadi yoki vazifa "
                                      "tugadi) — ruxsat berilmadi.")
                else:
                    await self._oddiy(f"⌛ R{k}: ruxsat kartasi Telegram'ga yetkazilmadi — so'rov rad etildi.")
        self._eskilarni_tozala()
        await self._chiquvchi_yubor()

    async def _karta_yubor(self, k, r):
        """Karta; kartaga sig'magan to'liq matn — avval hujjat bo'lib (egasi ko'rmagan narsaga ruxsat yo'q)."""
        so = r.get("sorov")
        if not so:                          # mazmunsiz karta hech qachon yuborilmaydi
            self._javob_yoz(r["id"], {"behavior": "deny", "message": "Ko'prik so'rovni ko'rsata olmadi — rad etildi."})
            r["holat"] = "yopildi"
            self.holat.saqla()
            return
        nom, kir = so.get("tool_name"), so.get("input") or {}
        nonce = r.get("nonce") or ""
        h, oddiy, ilova = qoida.ruxsat_karta(k, r.get("c"), nom, kir, self.sz["ruxsat_daq"],
                                             r.get("ogoh") or (), r.get("hammasi_tavsif"), nonce)
        if ilova and not r.get("ilova_yuborildi"):
            matn = qoida.ilova_matni(nom, kir)
            try:
                res = await asyncio.to_thread(self.bot.hujjat, f"R{k}-sorov.txt", matn.encode("utf-8"),
                                              f"{qoida.ruxsat_sarlavha(k, nonce)} · 📎 so'rovning to'liq matni "
                                              "(javobni pastdagi KARTAGA yozing)", False)
            except Exception:               # noqa: BLE001
                res = None
            if not (res and res.get("ok")):
                return                      # keyingi aylanishda qayta; karta yuborilmaydi
            r["ilova_yuborildi"] = True
            self.holat.saqla()
        if await self._yubor(h, oddiy, umumiy=False) is not None:
            r["yuborildi"] = True
            r.pop("sorov", None)            # kirish matni (buyruq, fayl mazmuni) holatda saqlanmasin
            self.holat.saqla()

    def _eskilarni_tozala(self):
        """Yetim fayllar. JORIY yurishning so'rovlari tegilmaydi: Mac uxlagan vaqt devor soatida bor,
        serverda (monotonic) yo'q — ularning vaqtini server o'zi yuritadi."""
        hozir = time.time()
        chegara = float(self.sz["ruxsat_daq"]) * 60 + 600
        joriy = f"{self._joriy_run}-" if self._joriy_run else None
        for f in self.sz.pochta.iterdir():
            if joriy and f.name.startswith(joriy):
                continue
            yosh = hozir - _mtime(f)
            if (f.name.endswith(".res.json") or f.name.endswith(".tmp")) and yosh > 600:
                _ochir(f)
            elif f.name.endswith(".req.json") and yosh > chegara:
                _ochir(f)

    def _hammasi_qosh(self, r):
        """«ha hammasi»: shu yurish davomida o'xshash so'rovlar kartasiz. → tavsif yoki None."""
        kalit, run = r.get("hammasi"), r.get("run")
        if not kalit or not run or run != self._joriy_run:
            return None
        a = self._avto.setdefault(run, {"ildiz": [], "domen": set(), "soni": 0, "royxat": []})
        if kalit[0] == "ildiz":
            if kalit[1] not in a["ildiz"]:
                a["ildiz"].append(kalit[1])
        elif kalit[0] == "domen":
            a["domen"].add(kalit[1])
        return r.get("hammasi_tavsif")

    async def _ruxsat_javobi(self, k, matn, rmatn=""):
        r = self.holat.ruxsat(k)
        if not r:
            await self._oddiy(f"R{k} so'rovi topilmadi.")
            return "r-topilmadi"
        if not str(rmatn).lstrip().startswith(qoida.ruxsat_sarlavha(k, r.get("nonce") or "")):
            await self._oddiy(f"Bu xabar R{k} ruxsat kartasi emas (yoki eskirgan) — javobni kartaning o'ziga yozing.")
            return "r-soxta"
        if qoida.ilovami(rmatn):
            await self._oddiy(f"Bu R{k} ning ilovasi — javobni pastdagi KARTAGA reply qilib yozing.")
            return "r-ilova"
        if r.get("holat") != "kutmoqda":
            await self._oddiy(f"R{k} allaqachon yopilgan ({_HOLAT_NOMI.get(r.get('holat'), r.get('holat'))}).")
            return "r-yopiq"
        if not r.get("yuborildi"):
            await self._oddiy(f"R{k} kartasi hali yetib bormagan — karta kelgach o'shanga javob bering.")
            return "r-yetmagan"
        qaror, sabab = qoida.ruxsat_javobi(matn)
        if qaror is None:
            await self._oddiy(f"R{k} hali kutmoqda: shu kartaga «ha» yoki «yo'q, sabab» deb reply qiling.")
            return "r-noaniq"
        if not (self.sz.pochta / f"{r['id']}.req.json").exists():
            r["holat"] = "yopildi"
            r.pop("sorov", None)
            await self._oddiy(f"R{k}: kech qoldi — so'rov allaqachon yopilgan, ruxsat berilmadi.")
            return "r-kech"
        izoh = ""
        if qaror in ("ha", "ha-hammasi"):
            javob = {"behavior": "allow"}
            if qaror == "ha-hammasi":
                t = self._hammasi_qosh(r)
                izoh = (f" Endi {qoida.zararsiz(t)} shu vazifa davomida so'ralmaydi." if t else
                        " («hammasi» bu so'rovga tegishli emas — faqat shu bittasi tasdiqlandi.)")
            holat = "ha"
        elif qaror == "shartli":
            javob = {"behavior": "deny", "message": f"Egasi shartli javob berdi: «{sabab}». Shu shartga "
                                                    "moslab qayta so'rang; shartsiz bajarmang."}
            holat = "shartli"
        else:
            javob = {"behavior": "deny", "message": "Egasi rad etdi" + (f": {sabab}" if sabab else "")
                     + ". Bu amalni boshqa yo'l bilan bajarishga urinmang."}
            holat = "yo'q"
        self._javob_yoz(r["id"], javob)
        r["holat"] = holat
        r["javob_vaqti"] = self.soat()
        r.pop("sorov", None)
        xabar = {"ha": "✅ R{k}: ruxsat berildi.", "shartli": "↩️ R{k}: shartingiz Claude'ga yuborildi — "
                 "u moslab qayta so'raydi.", "yo'q": "🚫 R{k}: rad etildi."}[holat].format(k=k)
        await self._oddiy(xabar + izoh)
        return {"ha": "r-ha", "shartli": "r-shartli", "yo'q": "r-yoq"}[holat]

    # ---------------------------------------------------------------- ishga tushish / to'xtash
    async def tikla(self):
        """Ishga tushishda: oldingi nusxadan qolgan so'rovlar rad, uzilgan ish haqida xabar, o'rnatish
        natijasi (ko'prik ichidan yangilanganda), navbat."""
        self._p()
        self.sz.papkalar()
        for f in self.sz.pochta.glob("*.req.json"):
            rid = f.name[:-len(".req.json")]
            if _RID.match(rid):
                self._javob_yoz(rid, {"behavior": "deny", "message": "Ko'prik qayta ishga tushdi — so'rov bekor."})
        for _, r in self.holat.kutayotgan_ruxsatlar():
            r["holat"] = "yopildi"
            r.pop("sorov", None)
        j = self.holat.joriy
        self.holat.joriy = None
        self.holat.saqla()
        if self.holat.ogoh_xabar:
            await self._oddiy("⚠️ Claude ko'prigi: " + self.holat.ogoh_xabar)
            self.holat.ogoh_xabar = None
        natija_fayl = self.sz.dir / "state" / "ornatish_natija.txt"
        try:
            ornatish = natija_fayl.read_text(encoding="utf-8", errors="replace").strip()
        except (OSError, ValueError):
            ornatish = ""
        _ochir(natija_fayl)                 # avval o'chiriladi: buzuq fayl har startda yiqitmasin
        if ornatish:
            await self._muhim("🔧 Claude ko'prigi: " + qoida.qisqa(ornatish, 600))
        if j and j.get("c"):
            await self._muhim(f"{qoida.sarlavha(j['c'])} · ⚠️ ish uzildi (Mac yoki xizmat qayta ishga "
                              "tushdi). Davom ettirish: shu xabarga «davom et» deb reply qiling.")
        if self.holat.navbat:
            self._uygot.set()

    async def toxta(self):
        """Xizmat to'xtayapti: ishlayotgan claude (butun guruhi) to'xtatiladi; joriy holatda qoladi."""
        if self._proc is not None and self._proc.returncode is None:
            await claude_run.toxtat(self._proc, yumshoq=5, qattiq=5)


def _qisqa_yol(p, uy):
    try:
        return "~/" + str(Path(p).resolve().relative_to(Path(uy).resolve()))
    except ValueError:
        return str(p)
