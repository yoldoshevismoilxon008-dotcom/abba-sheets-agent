"""Telethon qismi: egasining ALOHIDA sessiyasi (~/.abba-koprik/koprik.session) orqali WALL-E chatidagi
egasining CHIQUVCHI xabarlarini ko'rish. Yuborish — faqat Bot API (botapi.py), bu sessiya hech narsa
yubormaydi.

Ikki yo'l (ikkalasi ham ishchi.Koprik.xabar ga; u takrorni o'zi tashlaydi):
  * hodisa (NewMessage, outgoing) — darhol;
  * zaxira so'rovchi — har 30 s da «suv» belgisidan keyingi xabarlar (Mac uyg'ongach yoki ulanish
    uzilib qolganda yo'qolgan hodisalar ham ko'riladi).
Shaxsiy chatda xabar ID'lari har akkauntda boshqacha: bu yerdagi ID'lar faqat shu sessiya ichida
ishlatiladi (Bot API'ga hech qachon berilmaydi); kartalar matndagi teg orqali topiladi.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import signal
import sys
import time

from . import claude_run, ishchi
from .botapi import BotApi
from .holat import Holat
from .sozlama import log as _log

SOROV_S = 30
VAQTINCHA = 75            # EX_TEMPFAIL: launchd qayta ishga tushiradi; o'rnatuvchi buni «buzuq yangilanish» deb
                         # orqaga qaytarmaydi (traceback'li 1 dan farqli)
REPLY_URINISH = 3           # reply qilingan kartani o'qib bo'lmasa — shuncha so'rovchi aylanishi
TOKEN_RAD_KUT_S = 15 * 60   # bot token rad etilsa (401/404) — qayta urinishdan oldin
_QULF_FD = None             # jarayon umri davomida ochiq (bir nusxa kafolati)


def qulf_ol(sz):
    """Bitta xizmat nusxasi: ikkinchisi holat, sessiya va pochtani buzib, vazifani ikki marta bajarardi."""
    global _QULF_FD
    sz.papkalar()
    fd = os.open(sz.qulf_fayl, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    _QULF_FD = fd
    return True


async def _uzilishni_kut(client):
    """Telethon'ning ichki «disconnected» future'i bekor qilinmasin (shield) — faqat kutamiz."""
    await asyncio.shield(client.disconnected)


async def lugat(msg, xatoda_bosh=False):
    """Telethon Message → ishchi lug'ati. Bot API bilan bir xil ko'rinish: media xabarning izohi
    «text» emas (Railway ham faqat text'ni tekshiradi) — ko'prik media'ni olmaydi.
    Reply qilingan xabarni o'qishda xato (tarmoq, FloodWait) — istisno ko'tariladi: xabar ko'rilgan
    deb belgilanmaydi va so'rovchi uni keyingi aylanishda qayta o'qiydi (xatoda_bosh=True — "" deb)."""
    from telethon.tl.types import MessageMediaWebPage

    media = msg.media is not None and not isinstance(msg.media, MessageMediaWebPage)
    matn = msg.message or ""
    reply, reply_fwd = None, False
    rt = getattr(msg, "reply_to", None)
    if (rt is not None and getattr(rt, "reply_to_msg_id", None) and not media and matn.strip()
            and not matn.strip().startswith("/")):
        try:
            r = await msg.get_reply_message()
        except Exception:                   # noqa: BLE001
            if not xatoda_bosh:
                raise
            r = None
        reply = (r.message or "") if r is not None else ""      # None — o'chirilgan xabar
        reply_fwd = r is not None and getattr(r, "fwd_from", None) is not None
    sana = msg.date.timestamp() if getattr(msg, "date", None) else time.time()
    return {"id": int(msg.id), "text": matn, "media": media, "reply_text": reply, "date": sana,
            "outgoing": bool(msg.out), "forward": getattr(msg, "fwd_from", None) is not None,
            "reply_forward": reply_fwd}


async def ishla(sz):
    """Xizmat. Chiqish kodi: 0 — doimiy muammo yoki to'xtatildi (launchd qayta ishga tushirmaydi,
    egasiga kuniga bir marta yoziladi); 75 — vaqtinchalik (tarmoq, qulf band, ulanish uzildi: launchd
    30 s dan keyin qayta ishga tushiradi); 1 — kutilmagan xato (Python traceback)."""
    sz.papkalar()
    if not qulf_ol(sz):
        x = "boshqa ko'prik nusxasi ishlayapti (state/koprik.lock band) — bu nusxa chiqdi"
        _log(sz, x)
        if sys.stderr is not None and sys.stderr.isatty():
            print(x, file=sys.stderr)
        return VAQTINCHA
    holat = Holat(sz.holat_fayl)
    k = sz.kalitlar()
    xatolar = sz.kalit_xatolari(k)
    if xatolar:
        _log(sz, "TO'XTADI (sozlama): " + "; ".join(xatolar))
        return 0
    bot = BotApi(k["token"], k["chat"], logf=lambda s: _log(sz, s), sirlar=(k["api_hash"],))
    mb = await asyncio.to_thread(bot.men)       # token Telethon'dan oldin tekshiriladi
    if not (mb and mb.get("ok")):
        kod = int((mb or {}).get("error_code") or 0)
        if kod in (401, 403, 404):
            _log(sz, f"TELEGRAM_BOT_TOKEN rad etildi ({kod}) — {TOKEN_RAD_KUT_S // 60} daqiqadan keyin qayta")
            await asyncio.sleep(TOKEN_RAD_KUT_S)
        else:
            _log(sz, "bot getMe ishlamadi (tarmoq) — keyinroq qayta")
        return VAQTINCHA
    nom = (mb.get("result") or {}).get("username")
    if not nom:
        _log(sz, "bot getMe username qaytarmadi — keyinroq qayta")
        return VAQTINCHA

    async def ogoh(kalit, matn):
        _log(sz, f"OGOH {kalit}: {matn}")
        if holat.ogoh_kerakmi(kalit):
            holat.saqla()
            await asyncio.to_thread(bot.yubor, "⚠️ Claude ko'prigi: " + matn, False)

    if not sz.sessiya_fayl.exists():
        await ogoh("sessiya-yoq", "Telegram sessiyasi yo'q. Mac'da Terminal: cd ~/.abba-koprik && "
                                  "/usr/bin/python3 -m koprik kirish")
        return 0

    from telethon import TelegramClient, events

    client = TelegramClient(str(sz.sessiya), int(k["api_id"]), k["api_hash"],
                            device_model="abba-koprik (Mac)", system_version="macOS",
                            app_version="koprik 1", flood_sleep_threshold=60,
                            connection_retries=10, retry_delay=10, auto_reconnect=True)
    try:
        await client.connect()
    except Exception as e:                  # noqa: BLE001 — tarmoq yo'q (Mac endi uyg'ongan)
        _log(sz, f"ulanmadi: {type(e).__name__}")
        return VAQTINCHA
    try:
        if not await client.is_user_authorized():
            await ogoh("sessiya-yaroqsiz", "Telegram sessiyasi yaroqsiz (chiqib ketilgan). Mac'da Terminal: "
                                           "cd ~/.abba-koprik && /usr/bin/python3 -m koprik kirish")
            return 0
        men = await client.get_me()
        if int(men.id) != int(k["chat"]):
            await ogoh("boshqa-akkaunt", "sessiya WALL-E egasining akkaunti emas — ko'prik ishlamaydi. "
                                         "Qayta kirish: /usr/bin/python3 -m koprik kirish")
            return 0
        for kalit in ("sessiya-yoq", "sessiya-yaroqsiz", "boshqa-akkaunt"):
            holat.ogoh_tozala(kalit)
        ok, usul = await asyncio.to_thread(claude_run.auth_holati, sz, claude_run.bola_muhit())
        if not ok:
            await ogoh("claude-auth", f"Mac'dagi Claude obuna bilan kirmagan (authMethod: {usul or 'noma`lum'}). "
                                      "Mac'da Terminal: claude → /login. Ko'prik vazifalarni shunda bajaradi.")
        peer = await client.get_input_entity(nom)

        kop = ishchi.Koprik(sz, holat, bot)
        await kop.tikla()
        if holat.suv is None:               # birinchi ishga tushish: eski xabarlar bajarilmaydi
            oxirgi = await client.get_messages(peer, limit=1)
            holat.suv = oxirgi[0].id if oxirgi else 0
            holat.saqla()

        @client.on(events.NewMessage(chats=peer, outgoing=True))
        async def _hodisa(ev):
            try:
                await kop.xabar(await lugat(ev.message))
            except Exception as e:          # noqa: BLE001 — xabarni so'rovchi qayta oladi
                _log(sz, f"hodisa: {type(e).__name__} — xabar so'rovchiga qoldi")

        urinish = {}

        async def sorovchi():
            while True:
                try:
                    async for m in client.iter_messages(peer, min_id=int(holat.suv or 0), reverse=True,
                                                        limit=200):
                        if m.out:
                            try:
                                d = await lugat(m)
                            except Exception as e:      # noqa: BLE001
                                urinish[m.id] = urinish.get(m.id, 0) + 1
                                if urinish[m.id] < REPLY_URINISH:
                                    raise           # suv shu xabardan o'tmaydi — keyingi aylanishda qayta
                                _log(sz, f"reply {REPLY_URINISH} marta o'qilmadi ({type(e).__name__}) — o'tkazildi")
                                d = await lugat(m, xatoda_bosh=True)
                            urinish.pop(m.id, None)
                            await kop.xabar(d)
                        if m.id > int(holat.suv or 0):
                            holat.suv = m.id
                    holat.saqla()
                except asyncio.CancelledError:
                    raise
                except Exception as e:      # noqa: BLE001
                    _log(sz, f"so'rovchi: {type(e).__name__}: {e}")
                    holat.saqla()
                await asyncio.sleep(SOROV_S)

        ishlar = [asyncio.ensure_future(c) for c in (kop.ishchi(), kop.pochta(), sorovchi())]
        stop = asyncio.Event()
        sikl = asyncio.get_running_loop()
        for s in (signal.SIGTERM, signal.SIGINT):
            sikl.add_signal_handler(s, stop.set)
        toxta = asyncio.ensure_future(stop.wait())
        uzildi = asyncio.ensure_future(_uzilishni_kut(client))
        _log(sz, f"ishga tushdi (suv={holat.suv})")
        done, _ = await asyncio.wait({toxta, uzildi, *ishlar}, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t not in (toxta, uzildi) and not t.cancelled() and t.exception():
                _log(sz, f"XATO ichki vazifa: {type(t.exception()).__name__}: {t.exception()}")
        await kop.toxta()
        for t in ishlar + [toxta, uzildi]:
            t.cancel()
        holat.saqla()
        _log(sz, "to'xtadi" + (" (signal)" if stop.is_set() else " (ulanish uzildi)"))
        return 0 if stop.is_set() else VAQTINCHA
    finally:
        try:
            await client.disconnect()
        except Exception:                   # noqa: BLE001
            pass
