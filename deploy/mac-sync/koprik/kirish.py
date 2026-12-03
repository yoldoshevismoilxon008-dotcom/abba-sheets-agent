"""Bir martalik Telegram kirishi (egasi o'zi, Mac'ning Terminal ilovasida): ~/.abba-koprik/koprik.session (0600).

    open ~/.abba-koprik/kirish.command                                # odatiy yo'l (o'rnatuvchi yaratadi)
    cd ~/.abba-koprik && /usr/bin/python3 -m koprik kirish            # o'sha kirish, qo'lda
    cd ~/.abba-koprik && /usr/bin/python3 -m koprik kirish --qayta    # eski sessiyani almashtirish

Claude ilovasining terminal paneli yashirin parol so'rovini qabul qilmaydi (30.11), shuning uchun
kirish.command Terminal ilovasida ochiladi. Kod Telegram ilovasidagi rasmiy «Telegram» chatiga keladi (SMS emas). Telefonda «yangi kirish — siz
misiz?» so'ralsa — «Ha». 2 bosqichli parol yozilganda ko'rinmaydi. Bu sessiya FAQAT o'qiydi; boshqa
sessiyalar (audit_session, undiruv_user) ishlatilmaydi va tegilmaydi.

Ishlab turgan xizmat sessiya faylini (SQLite) ushlab turadi — kirishdan oldin u to'xtatiladi va
oxirida qayta ishga tushiriladi.
"""
from __future__ import annotations

import getpass
import os
import re
import sqlite3
import subprocess
import time
import unicodedata

from .sozlama import KIRISH, LABEL

YORIQNOMA = """
Claude ko'prigi — Telegram'ga bir martalik kirish
==================================================
• Bu ALOHIDA sessiya: faqat WALL-E chatidagi o'zingiz yozgan xabarlarni o'qiydi, hech narsa yubormaydi.
• Kod SMS'ga emas, Telegram ilovasidagi rasmiy «Telegram» chatiga keladi.
• Telefonda «Yangi kirish — siz misiz?» chiqsa, «Ha, bu men» ni bosing («Yo'q» sessiyani o'chiradi).
• Klaviatura tilini tekshiring (rus tartibida raqam/harf boshqacha chiqishi mumkin), Caps Lock o'chiq bo'lsin.
• 2 bosqichli parol so'ralsa — bu KOD EMAS, Telegram bulut parolingiz. Yozganda ko'rinmaydi;
  adashsangiz Ctrl+U bilan tozalang. 3 marta xato — keyinroq qayta urinish kerak bo'ladi.
"""


def telefon_norm(s):
    """Telegram xalqaro ko'rinishni talab qiladi («+998…»). 9 xonali O'zbekiston raqamiga +998 qo'shiladi.

    Bo'shliq (NBSP ham), chiziqcha, qavs, nuqta va ko'rinmas belgilar (nusxa olinganda qo'shiladigan yo'nalish
    belgilari) olib tashlanadi; to'liq kenglikdagi raqam va plyus belgisi NFKC bilan oddiyga aylanadi. Faqat
    0–9 raqamlari qabul qilinadi. «+998» dan keyin aynan 9 ta raqam bo'lishi shart, boshqa davlat kodi esa 0
    bilan boshlanmaydi: noto'g'ri raqamni Telegram rad etadi, Telethon start() bu xatoni ushlamaydi va kirish
    yiqilardi. Noto'g'ri bo'lsa — None (qayta so'raladi)."""
    t = unicodedata.normalize("NFKC", str(s or ""))
    t = "".join(c for c in t if not (c.isspace() or c in "()." or unicodedata.category(c) in ("Cc", "Cf", "Pd")))
    if t.startswith("00"):
        t = "+" + t[2:]
    if re.fullmatch(r"[0-9]{9}", t):
        t = "+998" + t
    elif re.fullmatch(r"998[0-9]{9}", t):
        t = "+" + t
    if t.startswith("+998"):
        return t if re.fullmatch(r"\+998[0-9]{9}", t) else None
    return t if re.fullmatch(r"\+[1-9][0-9]{9,14}", t) else None


def _telefon():
    for _ in range(5):
        t = telefon_norm(input("Telefon raqamingiz (masalan +998 90 000 00 00 yoki 90 000 00 00): "))
        if t:
            return t
        print("  Raqam noto'g'ri. O'zbekiston raqami: +998 va 9 ta raqam (yoki faqat 9 ta raqam);\n"
              "  boshqa davlat raqami: «+» va to'liq raqam.")
    raise ValueError("telefon raqami kiritilmadi")


def _kod():
    return input("Telegram ilovasiga kelgan kod: ").strip().replace(" ", "")


def _parol():
    return getpass.getpass("2 bosqichli parol (kod emas; yozganda ko'rinmaydi): ")


def _launchctl(*args):
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _xizmatni_toxtat():
    """Toza chiqish (SIGTERM → 0) — KeepAlive qayta ishga tushirmaydi; oxirida kickstart qilinadi."""
    nishon = f"gui/{os.getuid()}/{LABEL}"
    r = _launchctl("print", nishon)
    if r is None or r.returncode != 0 or "pid = " not in (r.stdout or ""):
        return False
    _launchctl("kill", "SIGTERM", nishon)
    for _ in range(80):
        r = _launchctl("print", nishon)
        if r is None or r.returncode != 0 or "pid = " not in (r.stdout or ""):
            return True
        time.sleep(0.5)
    print("⚠️ Ko'prik xizmati 40 soniyada to'xtamadi — davom etyapman.")
    return True


def kirish(sz, qayta=False):
    os.umask(0o077)
    sz.papkalar()
    k = sz.kalitlar()
    xatolar = sz.kalit_xatolari(k)
    if xatolar:
        print("❌ Sozlama to'liq emas:\n  - " + "\n  - ".join(xatolar))
        return 1
    print(YORIQNOMA)
    natija, toxtatildi, chiqildi, client = 1, False, False, None
    try:                                    # to'xtatish ham try ichida: Ctrl+C yoki xato — finally kickstart qiladi
        toxtatildi = True                   # kill yuborilishi bilan (kutish paytida Ctrl+C ham) — qayta yurgiziladi
        toxtatildi = _xizmatni_toxtat()
        if toxtatildi:
            print("ℹ️ Ko'prik xizmati vaqtincha to'xtatildi (sessiya fayli bo'shatildi).")
        from telethon.sync import TelegramClient

        client = TelegramClient(str(sz.sessiya), int(k["api_id"]), k["api_hash"],
                                device_model="abba-koprik (Mac)", system_version="macOS", app_version="koprik 1")
        if qayta and sz.sessiya_fayl.exists():
            client.connect()
            if client.is_user_authorized():
                client.log_out()            # eski sessiya Telegram'dan ham o'chadi, faylini Telethon o'chiradi
                print("ℹ️ Eski sessiyadan chiqildi.")
            else:
                client.disconnect()
                for f in (sz.sessiya_fayl, sz.sessiya_fayl.with_name(sz.sessiya_fayl.name + "-journal")):
                    try:
                        f.unlink()
                    except OSError:
                        pass
            client = TelegramClient(str(sz.sessiya), int(k["api_id"]), k["api_hash"],
                                    device_model="abba-koprik (Mac)", system_version="macOS",
                                    app_version="koprik 1")
            chiqildi = False
        client.start(phone=_telefon, code_callback=_kod, password=_parol)
        men = client.get_me()
        if int(men.id) != int(k["chat"]):
            print("❌ Bu akkaunt WALL-E egasining akkaunti emas (TELEGRAM_CHAT_ID boshqa). Sessiya o'chirildi —\n"
                  f"   egasining raqami bilan qayta kiring: {KIRISH}")
            client.log_out()
            chiqildi = True
        else:
            natija = 0
            print(f"✅ Kirildi: {getattr(men, 'first_name', '') or 'akkaunt'}.")
    except sqlite3.OperationalError:
        print("❌ Sessiya fayli band (ko'prik xizmati uni ushlab turibdi). Avval to'xtating:\n"
              f"   launchctl kill SIGTERM gui/{os.getuid()}/{LABEL}\n   so'ng qayta: {KIRISH}")
    except (KeyboardInterrupt, EOFError):
        print("\nBekor qilindi.")
    except Exception as e:                  # noqa: BLE001 — tarmoq, noto'g'ri kod/parol, FloodWait
        print(f"❌ Kirish bo'lmadi: {type(e).__name__}: {e}\n   Keyinroq qayta urinib ko'ring.")
    finally:
        if not chiqildi and client is not None:
            try:
                client.disconnect()
            except Exception:               # noqa: BLE001
                pass
        if natija == 0:
            try:
                os.chmod(sz.sessiya_fayl, 0o600)
            except OSError:
                pass
        # Xizmat har holda qayta ishga tushiriladi: biz to'xtatgan bo'lsak (SIGTERM → 0, KeepAlive
        # qayta yurgizmaydi), kirish muvaffaqiyatsiz bo'lsa ham eski sessiya bilan ishlayversin
        if toxtatildi or natija == 0:
            r = _launchctl("kickstart", "-k", f"gui/{os.getuid()}/{LABEL}")
            if r is None or r.returncode != 0:
                print("ℹ️ Xizmat hali o'rnatilmagan bo'lishi mumkin: bash deploy/mac-sync/koprik_install.sh")
            elif natija == 0:
                print("Ko'prik qayta ishga tushdi. WALL-E chatiga «/c salom» deb yozib sinab ko'ring.")
            else:
                print("ℹ️ Ko'prik oldingi sessiya bilan qayta ishga tushirildi.")
    return natija
