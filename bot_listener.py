#!/usr/bin/env python3
"""Telegram Q&A listener — sheet'lar bo'yicha aqlli savol-javob.

Imkoniyatlar:
  - FAQAT .env dagi TELEGRAM_CHAT_ID ga javob (boshqalar — log + jim ignore)
  - Suhbat xotirasi: oxirgi 10 savol-javob promptda ("o'shani", "davom et",
    "bunga javob bermading" ishlaydi); /yangi — kontekstni tozalash
  - Ikki rejim: oddiy savol — tez; murakkab (nega/solishtir/trend/ko'p oy) —
    chuqur tafakkur (effort=max) + tarixiy snapshotlar kontekstda
  - Savolga qarab kerakli sheet/tab'largina jonli o'qiladi (snapshot yozilmaydi)
  - KPI qoidalari va oxirgi audit natijasi doim kontekstda
  - Javob yuborish retry bilan (Mac uyqudan uyg'onganda tarmoq kech tiklanadi)

Buyruqlar: /hisobot, /audit, /yangi, /help; qolgan matn — savol.
Log: data/logs/bot-YYYY-MM-DD.log · launchd: com.abba.sheets-bot (KeepAlive)
"""
import json
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import requests

import analyze
import audit as auditmod
import design
import diff as diffmod
import fetch as fetchmod
import send as sendmod

import os as _os

DATA = Path(_os.environ.get("DATA_DIR") or (BASE / "data"))
LOGS = DATA / "logs"
STATE_FILE = DATA / "bot-state.json"
MEM_DIR = DATA / "bot-memory"
HIST_FILE = MEM_DIR / "history.jsonl"
OUTBOX = DATA / "bot-outbox.md"
LAST_AUDIT = DATA / "last-audit.md"
QA_PDF_DIR = DATA / "qa-pdf"
QA_PROMPT = BASE / "prompts" / "qa.md"
DAILY_PROMPT = BASE / "prompts" / "daily-report.md"

POLL_TIMEOUT = 50
MAX_CELL = 80
MAX_ROW = 400
MAX_TABS_PER_SHEET = 14
MAX_MONTH_TABS = 10  # bitta savolda oy-guruhdan yuklanadigan maksimal tab
MAX_DATA_CHARS = 180_000
TABS_CACHE_TTL = 600
HISTORY_PAIRS = 10
SNAP_FRESH_HOURS = 6
EFFORT_BY_MODE = {"deep": "high", "max": "max"}  # fast — default effort

TOKEN = ""
CHAT_ID = ""

# Murakkab savol belgilari — chuqur rejim (ko'proq kontekst + max effort)
DEEP_WORDS = (
    "nega", "nimaga", "sabab", "solishtir", "taqqosla", "trend", "dinamika",
    "o'zgar", "nisbatan", "o'tgan", "avvalgi", "tahlil", "analiz", "batafsil",
    "prognoz", "xulosa", "umumiy", "natija", "yaxshilan", "yomonlash", "kecha",
)
# Avvalgi suhbatga murojaat belgilari — oldingi tanlovni qayta ishlatamiz
REF_WORDS = (
    "o'sha", "davom", "bunga javob", "avvalgi", "yana", "batafsil",
    "to'liqroq", "aniqrog", "javob bermading", "tushunmadim",
)
# Tarixiy snapshotlarga murojaat belgilari
HISTQ_WORDS = ("kecha", "o'tgan", "avval", "trend", "dinamika", "nisbatan", "tarix")
# Jonli o'qish talab qiluvchi so'zlar (aks holda yangi snapshot'dan o'qiladi)
LIVE_WORDS = ("hozir", "jonli", "shu payt", "ayni", "real vaqt", "o'zgardimi", "yangilandimi")
# Maksimal effort faqat eksplitsit so'ralganda
MAX_WORDS = ("chuqur tahlil", "to'liq tahlil", "to'liq audit", "maksimal tahlil", "chuqur o'rgan")
# Infografik PDF kutiladigan so'rov belgilari — kamida deep rejim (PDF-nomzod)
PDF_WORDS = ("taqdim", "ko'rsat", "hisobot", "reyting", "ro'yxat", "jadval", "pdf", "grafik")

# Javob format ko'rsatmalari (prompts/qa.md dagi {{FORMAT}} o'rniga qo'yiladi).
# fast: doim matn (tezlik muhim); deep/max: Claude data turiga qarab o'zi tanlaydi.
TEXT_FORMAT = (
    "Telegram formati: oddiy matn, **qalin**, • ro'yxat; jadval/kod blok/# ishlatma."
)
PDF_FORMAT = """AQLLI TANLOV — javob turiga qarab ikki formatdan birini tanla:

1) Javob RAQAMLI-JADVALLI bo'lsa — solishtirish, trend/dinamika, oylik natijalar,
   reyting yoki 3+ qatorli raqamli ro'yxat, KPI holat taqdimoti — javobni FAQAT
   bitta ```json ... ``` blok qilib qaytar (quyidagi tuzilma). U brendli
   infografik PDF'ga aylantirilib yuboriladi.
2) Aks holda — bitta faktli qisqa javob ("ha/yo'q", bitta raqam), aniqlashtirish
   savoli, sof matnli tushuntirish — ODDIY MATN qaytar: oddiy matn, **qalin**,
   • ro'yxat; jadval/kod blok/# ishlatma.

JSON tuzilmasi (title, summary, source majburiy; qolgan bloklardan faqat data
turiga mosini kirit — hammasini majburan to'ldirma):
{
 "title": "3-6 so'zli sarlavha (savol mohiyati)",
 "summary": "2-3 gapli asosiy xulosa — eng muhim natija, raqami bilan",
 "kpis": [{"label": "Iyul", "value": "41,2%", "sub": "12/29 ball", "color": "yellow"}],
 "table": {"title": "...", "columns": ["Oy", "Ideal", "Fakt", "%"], "rows": [["Yanvar", "30", "24", "80,0%"]]},
 "bars": {"title": "...", "unit": "%", "items": [{"label": "Zubair", "value": 41.2, "display": "41,2%", "note": "12/29", "color": "yellow"}]},
 "trend": {"title": "...", "labels": ["18.07", "19.07"], "series": [{"name": "Zubair", "points": [45.1, 47.2]}]},
 "warnings": ["anomaliya/ogohlantirish qatorlari (faqat haqiqatan bor bo'lsa)"],
 "insights": ["1-3 muhim kuzatuv"],
 "note": "chegara izohi (masalan: ro'yxat qisqartirilgani)",
 "source": "qaysi sheet/tab'lar, manba (snapshot SANA VAQT yoki jonli holat)"
}
Qoidalar:
- color ∈ green|yellow|orange|red|accent|muted. KPI foizga status rang (≥90 green,
  80-90 yellow, 70-80 orange, <70 red); oddiy solishtirishda color yozma (o'zi tanlanadi).
- "value" va "points" — float (nuqta bilan: 41.2); ko'rsatiladigan matnlar
  ("display", jadval hujayralari, kpis.value) — sheet ko'rinishida ("41,2%").
- Limitlar: kpis ≤4 · table ≤20 qator (ko'p bo'lsa eng muhimlarini kirit, note'da ayt)
  · bars ≤10 · trend faqat vaqt-dinamika so'ralganda, series ≤4.
- trend.points'da ma'lumot yo'q kunga null yoz. summary'da to'qima raqam bo'lmasin —
  hammasi DATA'dan."""

HELP = (                                  # «{BOT}» — help_matni() botning Telegram'dagi nomini qo'yadi
    "🤖 **{BOT}**\n"
    "🗓 **Kunlik reja va hisobot:** ertalab 09–12 va kechqurun 19–21 da har soat so'rayman "
    "(javob berguningizcha). Ovozli xabar yoki matn bilan javob bering — Sheets ko'rinishidagi "
    "jadval qilaman, ✅ bosilganda (yoki 15 daqiqa jimlikdan keyin) sizning akkauntingizdan "
    "boshliqqa lichkada ketadi. Tuzatish — shunchaki yozing («3-ni o'chir», «yana: …»).\n"
    "/kunlik — holat va sozlamalar · /ertalab · /kechqurun — hozir yozish · /dam — bugun "
    "so'ramaslik · /boshliq @username Ism — qabul qiluvchi · /kalit — kalit so'zlar (ismlar, "
    "atamalar, loyihalar)\n\n"
    "📌 **Vazifa navbati:** keyinroq qilishingiz kerak bo'lgan ishlar va savollarni tashlang — "
    "eslab qolaman va ertalabki reja so'rovi bilan har birini «buni ham bugun qilasizmi?» deb "
    "so'rayman: ✅ Ha — bugungi rejaga (boshliqqa ketadigan jadvalga), ⏳ Keyinroq — keyingi "
    "kunlarda yana. Kechki hisobotda bajarilmagani navbatga qaytadi.\n"
    "/vazifa <matn> — qo'shish (yoki /vazifa yuborib, keyin ovoz/matn; matnli yoki ovozli "
    "xabarga /vazifa bilan reply ham bo'ladi) · /vazifalar — navbat\n\n"
    "📊 **Sheets Q&A:** oddiy tilda savol yozing — PM KPI va SMM sheet'larining joriy holati "
    "asosida javob beraman. Suhbatni eslab qolaman: \"nega?\", \"o'shani "
    "batafsilroq\" kabi davom savollari ishlaydi. Raqamli-jadvalli javoblar "
    "(solishtirish, trend, oylik natijalar) infografik PDF bo'lib keladi.\n\n"
    "Misollar:\n"
    "• Zubairda Livardi loyihasi bormi?\n"
    "• Islomning oktabrdan iyungacha natijalari qanday?\n"
    "• Undiruv bo'yicha kimda qancha qoldiq bor?\n"
    "• Kechaga nisbatan nima o'zgardi?\n"
    "• Nega Bekzodning bali tushdi?\n\n"
    "Buyruqlar:\n"
    "/hisobot — kunlik hisobotni hozir yaratish\n"
    "/audit — data sifat auditi\n"
    "/test_undiruv — undiruv filtri dry-run (to'liq ro'yxat, PM kesimida)\n"
    "/pm_status — PM kontaktlar/yetkazish holati · /pm_set <slot> <@u> · /pm_push test\n"
    "/ovoz — ovozli rejim (on/off) · /stt_status — model/disk holati\n"
    "/dashboard — dashboard linki + oxirgi yangilanish\n"
    "/ack — tan olingan audit muammolari (/ack <kalit> [izoh] — qo'shish)\n"
    "/dizayn — PDF dizayni: presetlar, matnli o'zgartirish; rasm yuborsangiz — "
    "referens tahlili (caption'da \"logo\" bo'lsa — logo)\n"
    "/bilim — bilim bazasi hujjatlari · /bilim <so'rov> — qidirish · "
    "/bilim_stat — statistika · /unut <id> — arxivlash · /eslab_qol <matn> — matn saqlash "
    "(PDF/DOCX/TXT/CSV/XLSX yuborsangiz — avtomatik bazaga tushadi)\n"
    "/vault_sync — Obsidian vault sinxronini hozir ishga tushirish · "
    "/vault_stat — vault sinxron holati · "
    "/kb_tozala — arxivdagi eski versiyalarni bazadan o'chirish (avval sinov, keyin «/kb_tozala ha»)\n"
    "/miya — ikkinchi miyadan kun xulosasi: reja/hisobot, 09:00, target, Claude ishlari "
    "(/miya kecha · /miya 24.11)\n"
    "/yangi — suhbat kontekstini tozalash (yangi mavzu)\n"
    "/claude — Claude faqat obuna limiti orqali ishlayotganini tekshirish\n"
    "/c <vazifa> — Mac'dagi to'liq Claude (fayllar, buyruqlar, internet; obuna limiti). Javob "
    "shu chatga keladi; davom ettirish — javobga reply. Terminal buyrug'i kabi amallar uchun "
    "ruxsat kartasi keladi — unga «ha» yoki «yo'q» deb reply qiling. Mac uxlasa — uyg'onganda "
    "bajaradi (👀 = Railway ko'rdi)\n"
    "/help — shu yordam\n\n"
    "«/y_» bilan boshlanadigan buyruqlar va 🔖 belgili kartalar — Abba yordamchi (shaxsiy "
    "Telegram agent) niki: /y_yordam"
)

def help_matni():
    """HELP + botning joriy nomi. Nom faqat Telegram'da o'zgartiriladi (setMyName yoki BotFather),
    kod va deploy shart emas — wow_kunlik.bot_nomi() uni o'qiydi (10 daqiqa kesh)."""
    try:
        import wow_kunlik

        nom = wow_kunlik.bot_nomi()
    except Exception:                       # noqa: BLE001 — yordam matni hech qachon yiqilmasin
        nom = "Bot"
    return HELP.replace("{BOT}", nom)


def _kb_tozala_matni(r):
    """/kb_tozala javobi (HTML). Faqat sonlar va origin (<code> ichida) — matn yoki raqam yo'q."""
    def kb_(b):
        return f"{(b or 0) / 1024:.0f} KB"

    manba = ", ".join(f"{k} {v}" for k, v in sorted((r.get("by_source") or {}).items())) or "—"
    if r.get("dry_run"):
        L = ["🧹 <b>Bilim bazasi: arxivni tozalash — sinov</b> (hech narsa o'chirilmadi)",
             f"• Arxivdagi eski versiyalar (vault, chat): {r['docs']} ta hujjat · "
             f"{r['chunks']} bo'lak ({sendmod.esc(manba)})",
             f"• Shundan telefon raqamli: {r['telefonli']} ta"]
    else:
        L = ["🧹 <b>Bilim bazasi tozalandi</b>",
             f"• O'chirildi: {r['docs']} ta eski versiya · {r['chunks']} bo'lak "
             f"({sendmod.esc(manba)}), shundan telefon raqamli {r['telefonli']} ta",
             f"• Baza hajmi: {kb_(r.get('bytes_oldin'))} → {kb_(r.get('bytes_keyin'))}"]
    faol = r.get("faol_telefonli") or []
    L.append(f"• Faol hujjatlarda telefon raqami: {len(faol)} ta"
             + (": " + ", ".join(sendmod.code(o) for o in faol[:5])
                + (f" va yana {len(faol) - 5}" if len(faol) > 5 else "") if faol else ""))
    if r.get("dry_run"):
        L.append("\nO'chirish: /kb_tozala ha — qaytarib bo'lmaydi, lekin asl matn vault git'ida "
                 "qoladi. Faol hujjatlar va Telegram'dan yuklanganlar tegilmaydi.")
    return "\n".join(L)


# abba-hisobotlar/yordamchi (shaxsiy Telegram agent) ham SHU botdan xabar yuboradi, lekin botning
# update'larini O'QIMAYDI (ikki o'quvchi bo'lsa — 409 / xabarlar bo'linib ketadi): egasining buyruqlarini
# o'z (userbot) sessiyasi orqali ko'radi. Uning buyruqlari «/y_…», kartalari «🔖Y12» belgili — bularga
# Sheets agenti javob bermaydi (aks holda «Bunday buyruq yo'q» yoki savolga javob ketadi).
# Qoida yordamchi bilan BIR XIL (yordamchi/bot.py): faqat matnli xabar; ovoz/rasm/hujjat va boshqa «/»
# buyruqlar — reply bo'lsa ham — Sheets agentiniki. Aks holda ikkalasi ham jim qolib, xabar yo'qoladi.
_YORDAMCHI_BELGI = re.compile(r"🔖Y\d+")


def yordamchi_xabari(msg):
    """Egasining yordamchiga yozgani: «/y_…» buyruq yoki yordamchi kartasiga matnli reply."""
    matn = (msg.get("text") or "").strip()
    if not matn:
        return False
    if matn.lower().startswith("/y_"):
        return True
    if matn.startswith("/"):
        return False
    rep = msg.get("reply_to_message") or {}
    return bool(_YORDAMCHI_BELGI.search(rep.get("text") or rep.get("caption") or ""))


# Claude ko'prigi (deploy/mac-sync/koprik): egasi «/c <vazifa>» yozadi — uni Mac'dagi xizmat egasining
# o'z Telegram sessiyasi orqali ko'radi va to'liq Claude Code'ga (obuna limiti) beradi; javob va ruxsat
# kartalari («🤖C12», «🔐R7» belgili) SHU botdan keladi. Railway ularga tegmaydi (getUpdates'ni faqat
# Railway o'qiydi — Mac o'qisa 409). Qoida Mac nusxasi bilan BIR XIL (koprik/qoida.py, parity testi):
# faqat matn; «/c» aniq so'z («/claude» — Sheets'niki); kartaga «/» siz matnli reply — ko'prikniki.
# Teg faqat reply qilingan xabar BOSHIDA (ko'prik kartalari teg bilan boshlanadi; PM xabarini uzatgan
# bot xabari ichidagi begona «🔐R12» ruxsat bo'lib ketmasin). Forward — egasining buyrug'i emas; forward
# qilingan xabarga (masalan pm_push uzatgan, izohi «🔐R5…» bilan boshlangan rasm) reply ham ko'prikka emas.
_CLAUDE_BELGI = re.compile(r"(?:🤖C|🔐R)\d+")


def claude_xabari(msg):
    """Egasining Claude ko'prigiga yozgani: «/c …» yoki 🤖C/🔐R kartasiga matnli reply (forward emas)."""
    matn = (msg.get("text") or "").strip()
    if not matn or msg.get("forward_origin"):
        return False
    if matn.split()[0].lower().split("@")[0] == "/c":
        return True
    if matn.startswith("/"):
        return False
    rep = msg.get("reply_to_message") or {}
    if rep.get("forward_origin"):
        return False
    return bool(_CLAUDE_BELGI.match((rep.get("text") or rep.get("caption") or "").lstrip()))


_TEG_HAR = re.compile("(🤖|🔐|🔖)(?!​)")


def teg_sindir(s):
    """LLM javobidagi «🤖C3», «🔐R7», «🔖Y2» ko'rinishlari ko'prik yoki yordamchi kartasi bo'lib qolmasin:
    har 🤖/🔐/🔖 dan keyin ko'rinmas U+200B (koprik/qoida.zararsiz bilan bir xil). Aks holda KB'dagi
    injection javobni teg bilan boshlatib, egasining reply'ini boshqa servisga yo'naltirardi."""
    return _TEG_HAR.sub(lambda m: m.group(1) + "​", str(s or ""))


def _claude_korildi(msg):
    """«/c» ga 👀: Railway ko'rdi va Mac'ga qoldirdi (best-effort — xato bo'lsa ham jim o'tadi).
    Mac bu belgini qo'ya olmaydi: shaxsiy chatda xabar ID'lari har akkauntda boshqacha."""
    mid, chat = msg.get("message_id"), (msg.get("chat") or {}).get("id")
    if not mid or not chat:
        return
    try:
        r = api("setMessageReaction", {"chat_id": chat, "message_id": mid,
                                       "reaction": [{"type": "emoji", "emoji": "👀"}]}, timeout=10)
        if not getattr(r, "ok", False):
            log(f"claude ko'prik: 👀 qo'yilmadi (HTTP {getattr(r, 'status_code', '?')})")
    except Exception as e:                  # noqa: BLE001 — reaksiya ixtiyoriy
        log(f"claude ko'prik: 👀 xato {type(e).__name__}")


from maxfiy import redact, safe_exc, xato_xabar  # noqa: E402  (audit P0-1: log'da token/sir yo'q)


def log(msg):
    line = f"[{datetime.now().strftime('%F %T')}] {redact(msg)}"
    print(line, flush=True)
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with open(LOGS / f"bot-{date.today().isoformat()}.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def init_env():
    global TOKEN, CHAT_ID
    analyze.load_env()
    import os

    TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not TOKEN or not CHAT_ID:
        log("XATO: .env da TELEGRAM_BOT_TOKEN yoki TELEGRAM_CHAT_ID yo'q")
        sys.exit(1)
    _ok, yaroqsiz = _owner_ids_parse(os.environ.get("TELEGRAM_OWNER_IDS", ""))
    if yaroqsiz:
        log(f"DIQQAT: TELEGRAM_OWNER_IDS dagi yaroqsiz qiymat(lar) tashlandi: {yaroqsiz} — "
            "faqat raqamli user ID (anonim admin/kanal ID'lari qabul qilinmaydi)")
    if not owner_ids():
        log("DIQQAT: TELEGRAM_CHAT_ID guruh, lekin TELEGRAM_OWNER_IDS da yaroqli user ID yo'q — "
            "hech kimning buyrug'i bajarilmaydi (audit P1-S2). .env/Railway'ga qo'shing.")


def owner_ids():
    """Bot buyruqlarini bera oladigan Telegram user ID'lari (audit P1-S2).
    TELEGRAM_OWNER_IDS (vergul bilan) bo'lsa — aynan shular. Bo'lmasa va TELEGRAM_CHAT_ID
    shaxsiy chat (musbat ID) bo'lsa — o'sha ID (shaxsiy chatda yuboruvchi = chat egasi,
    sozlash shart emas). Guruh chat (manfiy ID) + TELEGRAM_OWNER_IDS yo'q — BO'SH: guruhning
    istalgan a'zosi (keyin qo'shilganlar ham) /pm_push force (egasining shaxsiy Telegram
    akkauntidan PM'larga xabar), /pm_set, /approve, KB, maxfiy tab o'qishni ishlata olmasin."""
    ids, _yaroqsiz = _owner_ids_parse(_os.environ.get("TELEGRAM_OWNER_IDS", ""))
    chat = str(CHAT_ID).strip()
    if not ids and chat.isdigit() and chat not in PSEUDO_USERS:
        ids = {chat}
    return ids


# Telegram'ning ko'p odamga UMUMIY «foydalanuvchi»lari: anonim admin (GroupAnonymousBot),
# «kanal nomidan» yozish (Channel_Bot), bog'langan kanal avto-forwardi. Ular egalar
# ro'yxatiga hech qachon kirmaydi — aks holda istalgan anonim admin buyruq bera olardi.
PSEUDO_USERS = {"1087968824", "136817688", "777000"}


def _owner_ids_parse(raw):
    """«111, 222», «111 222», «"111;222"», ko'p qatorli — hammasi. Faqat musbat raqamli
    user ID'lar; qolgani (va pseudo-user'lar) yaroqsiz deb qaytadi (init_env log qiladi)."""
    tokens = [t for t in re.split(r"[\s,;]+", str(raw).strip().strip("\"'")) if t]
    ok = {t.strip("\"'") for t in tokens if t.strip("\"'").isdigit()} - PSEUDO_USERS
    return ok, [t for t in tokens if t.strip("\"'") not in ok]


_RUXSATSIZ_OGOH = {}                # {user_id: sana} — rad xabari kuniga bir marta
_RUXSATSIZ_MAX = 500                # xotira o'smasin (spam bilan)


def _ruxsatsiz(msg, chat):
    sender = str((msg.get("from") or {}).get("id") or "")
    anonim = bool(msg.get("sender_chat")) or sender in PSEUDO_USERS
    matn = (msg.get("text") or msg.get("caption") or "")[:60]
    log(f"IGNORE: ruxsatsiz yuboruvchi from.id={sender or '?'}"
        f"{' (anonim/kanal nomidan)' if anonim else ''} chat_id={chat} (matn: {matn!r})")
    bugun = date.today().isoformat()
    kalit = "anonim" if anonim else sender
    if kalit and _RUXSATSIZ_OGOH.get(kalit) != bugun:
        if len(_RUXSATSIZ_OGOH) >= _RUXSATSIZ_MAX:
            _RUXSATSIZ_OGOH.clear()
        _RUXSATSIZ_OGOH[kalit] = bugun
        if anonim:
            send_retry("⛔ Anonim admin yoki kanal nomidan yozilgan buyruqlar qabul qilinmaydi — "
                       "shaxsiy akkauntingizdan yozing.", attempts=1)
        else:
            send_retry(f"⛔ Ruxsat yo'q (user id {sender}). Bot egasi TELEGRAM_OWNER_IDS ga "
                       "qo'shsa, buyruqlar ishlaydi.", attempts=1)
    return "unauthorized"


def api(method, payload=None, timeout=30):
    """Telegram API. Chiqayotgan matn redakt qilinadi; tarmoq xatosi XUDDI SHU turdagi,
    lekin tokensiz xato bo'lib qaytadi (asl matnda «/bot<TOKEN>/method» bor — P0-1)."""
    payload = {k: (redact(v) if k in ("text", "caption") else v) for k, v in (payload or {}).items()}
    try:
        return requests.post(
            f"https://api.telegram.org/bot{TOKEN}/{method}", json=payload, timeout=timeout
        )
    except requests.RequestException as e:
        raise safe_exc(e) from None


def send_long(text, is_html=False):
    html = text if is_html else sendmod.md_to_html(text)
    chunks = sendmod.split_chunks(html)
    for i, c in enumerate(chunks, 1):
        sendmod.tg_send(TOKEN, CHAT_ID, c)
        if i < len(chunks):
            time.sleep(0.4)


def send_retry(md_text, attempts=4, is_html=False, outbox=True):
    """Javobni retry bilan yuboradi (uyqudan keyin tarmoq kech tiklanadi).
    is_html=True → matn allaqachon Telegram HTML (md_to_html o'tkazilmaydi).
    Umuman yuborilmasa — outbox'ga saqlaydi (outbox=False — maxfiy javob: faqat belgi,
    P1-S3). True = yetkazildi."""
    for i in range(attempts):
        try:
            send_long(md_text, is_html=is_html)
            return True
        except Exception as e:
            log(f"yuborish xatosi ({i + 1}/{attempts}): {type(e).__name__}: {str(e)[:120]}")
            if i < attempts - 1:
                time.sleep(20 * (i + 1))
    try:
        OUTBOX.write_text((md_text if outbox else MAXFIY_JAVOB) + "\n", encoding="utf-8")
        log(f"XATO: javob yuborilmadi — {OUTBOX} ga saqlandi")
    except OSError:
        pass
    return False


def typing():
    try:
        api("sendChatAction", {"chat_id": CHAT_ID, "action": "typing"})
    except requests.RequestException:
        pass


def send_status(text):
    """Progress xabari — keyin edit qilinadi. message_id qaytaradi (yoki None)."""
    try:
        r = api("sendMessage", {"chat_id": CHAT_ID, "text": text})
        if r.status_code == 200:
            return r.json().get("result", {}).get("message_id")
    except requests.RequestException:
        pass
    return None


def edit_status(mid, text, html=False):
    if not mid:
        return False
    payload = {
        "chat_id": CHAT_ID, "message_id": mid, "text": text,
        "disable_web_page_preview": True,
    }
    if html:
        payload["parse_mode"] = "HTML"
    try:
        return api("editMessageText", payload).status_code == 200
    except requests.RequestException:
        return False


def delete_status(mid):
    """Progress xabarini o'chiradi (PDF yuborilgach ortda qolmasin)."""
    if not mid:
        return
    try:
        api("deleteMessage", {"chat_id": CHAT_ID, "message_id": mid})
    except requests.RequestException:
        pass


# ---------- getUpdates offset ----------

def load_last():
    try:
        return int(json.loads(STATE_FILE.read_text(encoding="utf-8"))["last_update_id"])
    except Exception:
        return None


def save_last(uid):
    DATA.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"last_update_id": uid}), encoding="utf-8")


INFLIGHT = DATA / "bot-inflight.json"
HEARTBEAT = DATA / "bot-heartbeat.json"
HEARTBEAT_EVERY = 60      # s — har getUpdates'da emas, daqiqada bir marta yoziladi
_hb_last = [0.0]


def touch_heartbeat(force=False):
    """Listener tirikligi belgisi: oxirgi MUVAFFAQIYATLI getUpdates vaqti.

    Kunlik hisobot shu fayldan "bot listener ✓ (oxirgi getUpdates HH:MM)" qatorini
    quradi. 2026-09-09 da listener 10 soat o'lik turgani faqat tasodifan sezildi —
    bu belgi bo'lganda hisobotning o'zi aytardi.
    """
    now = time.time()
    if not force and now - _hb_last[0] < HEARTBEAT_EVERY:
        return
    _hb_last[0] = now
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        HEARTBEAT.write_text(
            json.dumps({"ts": now, "iso": datetime.now().isoformat(timespec="seconds")}),
            encoding="utf-8",
        )
    except OSError:
        pass


def _write_inflight(upd, attempts=1):
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        INFLIGHT.write_text(
            json.dumps({"update": upd, "attempts": attempts}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _clear_inflight():
    try:
        INFLIGHT.unlink()
    except OSError:
        pass


def recover_inflight():
    """Restart/crash paytida uzilgan xabarni tiklaydi (bir marta).
    Ikki urinishda ham uzilsa — tashlab, foydalanuvchiga xabar beradi."""
    if not INFLIGHT.exists():
        return
    try:
        st = json.loads(INFLIGHT.read_text(encoding="utf-8"))
    except Exception:
        _clear_inflight()
        return
    _clear_inflight()
    upd, att = st.get("update"), int(st.get("attempts", 1))
    if not upd:
        return
    preview = ((upd.get("message") or {}).get("text") or "")[:80]
    if att >= 2:
        log(f"inflight tashlab yuborildi (2 marta uzilgan): {preview!r}")
        send_retry(
            f"⚠️ «{preview}» so'rovingiz qayta ishlashda ikki marta uzildi — "
            f"iltimos qaytadan yozing.", attempts=2,
        )
        return
    log(f"restart paytida uzilgan so'rov tiklanmoqda (urinish {att + 1}): {preview!r}")
    _write_inflight(upd, attempts=att + 1)
    try:
        # Watchdog bilan (polling loop'dagi kabi): restartdan keyin ham osilgan xabar
        # pollingni boshlanmasdan BLOKLAB qo'ymasin — chek tugasa tashlab ketiladi (P2)
        holat = handle_with_watchdog(upd)
        if holat != "ok":
            log(f"recover_inflight: tiklangan so'rov holati — {holat}")
    except Exception as e:
        log(f"XATO recover_inflight: {e}")
    finally:
        _clear_inflight()


def drop_backlog():
    try:
        r = api("getUpdates", {"offset": -1, "timeout": 0}).json()
        res = r.get("result", [])
        last = res[-1]["update_id"] if res else 0
    except Exception as e:
        log(f"backlog tekshirishda xato ({e}) — 0 dan boshlayman")
        last = 0
    save_last(last)
    log(f"birinchi ishga tushish: backlog o'tkazib yuborildi (last_update_id={last})")
    return last


# ---------- suhbat xotirasi ----------

def load_history(n=HISTORY_PAIRS):
    if not HIST_FILE.exists():
        return []
    recs = []
    for line in HIST_FILE.read_text(encoding="utf-8").splitlines():
        try:
            recs.append(json.loads(line))
        except ValueError:
            pass
    for i in range(len(recs) - 1, -1, -1):
        if recs[i].get("reset"):
            recs = recs[i + 1:]
            break
    return [r for r in recs if r.get("q")][-n:]


def remember(q, a, sel=None):
    try:
        MEM_DIR.mkdir(parents=True, exist_ok=True)
        rec = {"ts": datetime.now().strftime("%F %T"), "q": str(q)[:400], "a": str(a)[:1200]}
        if sel:
            rec["sel"] = sel
        with open(HIST_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        log(f"xotira yozilmadi: {e}")


def reset_history():
    MEM_DIR.mkdir(parents=True, exist_ok=True)
    with open(HIST_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps({"reset": True, "ts": datetime.now().strftime("%F %T")}) + "\n")


def history_block():
    h = load_history()
    if not h:
        return "(bo'sh — bu suhbatning birinchi savoli)"
    parts = []
    for r in h:
        parts.append(f"[{r['ts']}] SAVOL: {r['q']}\nJAVOB: {r['a']}")
    return "\n---\n".join(parts)


def prev_selection():
    for r in reversed(load_history()):
        if r.get("sel"):
            return r["sel"]
    return None


# ---------- Google Sheets ----------

_gc = None
_tabs_cache = {}


def gclient():
    global _gc
    if _gc is None:
        _gc = fetchmod.gclient()
    return _gc


_tls = threading.local()


def tgc():
    """Har thread uchun alohida gspread client (parallel fetch xavfsizligi)."""
    if getattr(_tls, "gc", None) is None:
        _tls.gc = fetchmod.gclient()
    return _tls.gc


def sheet_tabs(s):
    ent = _tabs_cache.get(s["id"])
    if ent and ent[0] > time.time():
        return ent[1], ent[2]
    sh, tabs = fetchmod.list_tabs(gclient(), s["id"])
    _tabs_cache[s["id"]] = (time.time() + TABS_CACHE_TTL, sh, tabs)
    return sh, tabs


def snapshot_days():
    if not diffmod.SNAPSHOTS.is_dir():
        return []
    return sorted(
        x.name
        for x in diffmod.SNAPSHOTS.iterdir()
        if x.is_dir()
        and len(x.name) == 10
        and any(f.name not in diffmod.SERVICE_FILES for f in x.glob("*.json"))
    )


def latest_day():
    days = snapshot_days()
    return days[-1] if days else None


# ---------- savol tasnifi va tanlash ----------

def _q_norm(text):
    return fetchmod.norm(text).replace("’", "'").replace("ʻ", "'").replace("`", "'")


def classify(q, months):
    """(mode, ref): mode ∈ fast|deep|max, ref — avvalgi suhbatga murojaatmi."""
    qn = _q_norm(q)
    ref = any(w in qn for w in REF_WORDS)
    if any(w in qn for w in MAX_WORDS):
        return "max", ref
    if (
        ref or len(months) >= 2 or len(q) > 140
        or any(w in qn for w in DEEP_WORDS) or any(w in qn for w in PDF_WORDS)
    ):
        return "deep", ref
    return "fast", ref


def needs_live(q):
    qn = _q_norm(q)
    return any(w in qn for w in LIVE_WORDS)


def snapshot_fresh(day):
    """Bugungi snapshot va 6 soatdan yangi bo'lsa — jonli fetch shart emas."""
    if day != date.today().isoformat():
        return False
    try:
        age_h = (time.time() - (diffmod.SNAPSHOTS / day).stat().st_mtime) / 3600
    except OSError:
        return False
    return age_h <= SNAP_FRESH_HOURS


PROJECT_LOOKUP_RE = re.compile(r"\b(loyiha|proekt|proyekt|obyekt)\w*")


def is_project_lookup(q):
    """Savol LOYIHA nomi bo'yicha qidiruvmi («X loyihasi bormi?», «proekt qayerda?»).

    Bunday savolda bitta sheetga qarab «topilmadi» deyish noto'g'ri: loyiha
    undiruvda (SMM proektlar) bo'lib, PM KPI tabida bo'lmasligi mumkin — aynan
    shu holat Livardi bilan yuz bergan (undiruv sentabr(2026) da bor, PM KPI
    sentabr tabida yo'q). Shuning uchun bunday savolda hamma manba qaraladi.
    """
    return bool(PROJECT_LOOKUP_RE.search(_q_norm(q)))


def sheets_for_question(cfg, q, extra_names=None):
    qn = _q_norm(q).replace("'", "")
    sel = []
    for s in cfg:
        first = _q_norm(s.get("name", "")).split()[0].replace("'", "") if s.get("name") else ""
        if first and first in qn:
            sel.append(s)
            continue
        # config'dagi aliases: savolda shu so'z bo'lsa sheet tanlanadi
        # (masalan "undiruv qancha?" → SMM proektlar)
        if any(a and _q_norm(str(a)) in qn for a in (s.get("aliases") or [])):
            sel.append(s)
    # Loyiha qidiruvi: PM nomi aytilgani sheet tanlovini TORAYTIRMASIN — loyiha
    # boshqa manbada (undiruv/SMM) bo'lishi mumkin. Hammasi qaralmaguncha
    # "topilmadi" xulosasi chiqmaydi.
    if is_project_lookup(q):
        for s in cfg:
            if s not in sel and not s.get("qa_only"):
                sel.append(s)
    if extra_names:
        for s in cfg:
            if s.get("name") in extra_names and s not in sel:
                sel.append(s)
    # Nom/alias aytilmagan umumiy savol — faqat PM KPI sheet'lar (default)
    return (
        sel
        or [s for s in cfg if s.get("pm_kpi", True) and not s.get("qa_only")]
        or list(cfg)
    )


def months_in_question(q):
    qn = _q_norm(q)
    hits = []
    for word, canon in fetchmod.MONTH_ALIASES.items():
        pat = r"\bmay" if word == "may" else re.escape(word)
        m = re.search(pat, qn)
        if m and canon not in [c for _, c in hits]:
            hits.append((m.start(), canon))
    hits.sort()
    months = [c for _, c in hits]
    if len(months) == 2:
        a, b = fetchmod.MONTHS.index(months[0]), fetchmod.MONTHS.index(months[1])
        span, i = [], a
        while True:
            span.append(fetchmod.MONTHS[i])
            if i == b:
                break
            i = (i + 1) % 12
        months = span
    return months


def tab_month_split(t):
    """(oy_kanonik, guruh_prefiksi) — "Hoji mini kpi may(Ball)" → ("may",
    "hoji mini kpi"); "Undiruv iyul" → ("iyul", "undiruv"); PM sheet'dagi sof
    "Iyul " → ("iyul", ""). Oy so'zi bo'lmasa (None, None)."""
    words = fetchmod.norm(t).split()
    for i, w in enumerate(words):
        for alias, canon in fetchmod.MONTH_ALIASES.items():
            if w == alias or w.startswith(alias + "("):
                return canon, " ".join(words[:i])
    return None, None


def tab_month(t):
    """Tab nomidagi oy so'zi (kanonik), yo'q bo'lsa None."""
    return tab_month_split(t)[0]


def project_lookup_tabs(tabs, q, today=None):
    """Loyiha qidiruvida MAJBURIY qaraladigan undiruv tab'lari: joriy + oldingi oy.

    Carryover loyiha o'tgan oy tabida qolgan bo'lishi mumkin (Livardi avgustdan
    ko'chgan), joriy oy tabida esa hali paydo bo'lmagan bo'lishi ham mumkin —
    shuning uchun ikkalasi ham qaraladi.

    Tab tanlash 💰 blok bilan AYNAN bir qoida (undiruv.rank_month_tabs + QATIY_DAN):
    joriy yil suffiksi ustun, boshqa yil arxivi hech qachon, QATIY_DAN dan keyin yilsiz
    tab ham yo'q. Aks holda 01.11 da «noyabr(2026)» hali ochilmagan kuni Q&A 2025 yilgi
    «Undiruv noyabr» arxividan javob berardi (AUDIT.md P0-1).

    Chaqiruvchida watch-tab fallback'idan KEYIN qo'shiladi: aks holda bu ro'yxat
    tabs_for_question'ni "bo'sh emas" qilib, sheet'ning asosiy tab'larini
    (Smm main, Pm proektlar After) tanlovdan chiqarib yuborardi.
    """
    if not is_project_lookup(q):
        return []
    import undiruv as undiruvmod
    today = today or date.today()
    out = []
    for k in (0, -1):                       # joriy oy, keyin oldingi oy (yil almashuvi bilan)
        t, _y = undiruvmod.month_tab(tabs, undiruvmod.oy_ofset(today, k)[0], today)
        if t and t not in out:
            out.append(t)
    return out


def _undiruv_qatiy_pairs(pairs, today=None):
    """«undiruv» oy guruhidan faqat 💰 blok qoidasi bo'yicha HAQIQIY tablar (har oyga
    bittadan, undiruv.month_tab): 01.11 da 2025 yilgi «Undiruv noyabr» arxivi joriy oy
    sifatida yuklanmasin (AUDIT.md P0-1). QATIY_DAN dan oldingi oylar arxivi qoladi."""
    import undiruv as undiruvmod
    titles = [t for _m, t in pairs]
    keep = set()
    for m in dict.fromkeys(m for m, _t in pairs):
        t, _y = undiruvmod.month_tab(titles, m, today)
        if t:
            keep.add(t)
    return [(m, t) for m, t in pairs if t in keep]


def month_tab_groups(tabs):
    """Oy-variantli tab guruhlari: {prefiks: [(oy, tab), ...]} — tab tartibida.
    Prefiksi bo'sh (sof oy nomli, PM sheet'lardagi "Iyul ") tab'lar kirmaydi."""
    groups = {}
    for t in tabs:
        m, prefix = tab_month_split(t)
        if m and prefix:
            groups.setdefault(prefix, []).append((m, t))
    return groups


def savol_oyi(month, today=None):
    """Savoldagi oy (kanonik nom) qaysi oyning 1-kuni: joriy oydan keyingi oy — o'tgan yilniki."""
    today = today or date.today()
    mno = fetchmod.MONTHS.index(month) + 1
    return date(today.year if mno <= today.month else today.year - 1, mno, 1)


def tabs_for_question(tabs, q, extra_tabs=None, today=None):
    """(tanlangan tab'lar, kontekst-ko'rsatmalar). Oy-guruhli sheet'larda
    (SMM: "Undiruv <oy>", "Hoji mini kpi <oy>") savolda guruh nomi bo'lsa
    so'ralgan oy(lar)ning BARCHA variantlari yuklanadi; PM KPI sheet'larda
    (guruh prefiksi yo'q) avvalgi xatti-harakat to'liq saqlanadi. Istisno — «undiruv»
    guruhi: har oyga 💰 blok qoidasidagi BITTA tab (undiruv.month_tab, QATIY_DAN), yilsiz
    2025 arxivi faqat savolda «arxiv»/«2025» aytilsa."""
    notes = []
    chosen = list(fetchmod.detect_watch_tabs(tabs, today))
    q_months = months_in_question(q)
    qn = _q_norm(q)
    cur_month = fetchmod.current_month_name(today)
    # «arxiv»/«2025» deb aniq so'ralsa — yilsiz Undiruv tablari ham ochiq (izoh bilan)
    arxiv_sorov = "arxiv" in qn or "2025" in qn

    # 1) Oy-guruhlar: savolda guruh prefiksining biror so'zi (≥3 harf) bo'lsa,
    # o'sha guruhdan so'ralgan oylarning hamma varianti (oddiy + (Ball)) olinadi.
    groups = month_tab_groups(tabs)
    matched_prefix = False
    for prefix, pairs in groups.items():
        if not any(len(w) >= 3 and w in qn for w in prefix.split()):
            continue
        matched_prefix = True
        undiruv_guruh = prefix == "undiruv"
        if undiruv_guruh and not arxiv_sorov:
            pairs = _undiruv_qatiy_pairs(pairs, today)
        avail = []
        for m, _t in pairs:
            if m not in avail:
                avail.append(m)
        want = [m for m in q_months if m in avail]
        missing = [m for m in q_months if m not in avail]
        if not q_months:
            # Oy aytilmagan: joriy oy, u bo'lmasa guruhning eng so'nggi oyi
            fb = cur_month if cur_month in avail else (avail[-1] if avail else None)
            if undiruv_guruh and fb != cur_month:
                # Tab tartibi emas, KALENDAR bo'yicha eng so'nggi oy (project_lookup_tabs bilan bir xil)
                import undiruv as undiruvmod
                kal = [undiruvmod.oy_ofset(today or date.today(), k)[0] for k in range(-1, -12, -1)]
                fb = next((m for m in kal if m in avail), None)
            if fb:
                want = [fb]
                if fb != cur_month:
                    kutilgan = (f" (kutilgan nom: «{fetchmod.expected_month_tab('Undiruv <oy>', today)}»;"
                                " yilsiz tablar — arxiv)") if undiruv_guruh else ""
                    notes.append(
                        f"«{prefix}» guruhida joriy oy ({cur_month}) tabi yo'q{kutilgan} — eng "
                        f"so'nggi mavjud oy ({fb}) yuklandi; javob boshida shuni ayt."
                    )
        picked = [t for m, t in pairs if m in want]
        # nomida "test" bor variantlar savolda aytilmasa olinmaydi
        if "test" not in qn:
            picked = [t for t in picked if "test" not in fetchmod.norm(t)]
        if len(picked) > MAX_MONTH_TABS:
            notes.append(
                f"«{prefix}»: so'rov {len(picked)} tab qamraydi — faqat eng so'nggi "
                f"{MAX_MONTH_TABS} tasi yuklandi; javob boshida shuni ayt."
            )
            picked = picked[-MAX_MONTH_TABS:]
        if undiruv_guruh and arxiv_sorov and picked:
            notes.append("«undiruv»: yilsiz tablar — 2025-08…2026-07 arxivi; javobda buni ayt.")
        if missing:
            avail_h = ", ".join(avail)
            if picked:
                notes.append(
                    f"«{prefix}» guruhida {', '.join(missing)} tab(lar)i MAVJUD EMAS "
                    f"(mavjud oylar: {avail_h}) — yuklanganlari bo'yicha javob berib, "
                    "yo'q oylarni aniq ayt."
                )
            else:
                notes.append(
                    f"«{prefix}» guruhida so'ralgan oy ({', '.join(missing)}) tabi MAVJUD "
                    f"EMAS. Mavjud oylar: {avail_h}. \"Ma'lumot kiritilmagan\" DEMA — "
                    "foydalanuvchiga shu mavjud oylar ro'yxatini ko'rsatib, qaysi biri "
                    "kerakligini so'ra."
                )
        chosen += picked

    # 2) Sof oy tab'lari (PM sheet'lar) va guruh aniqlanmagan savollar — avvalgidek
    for m in q_months:
        plain = [t for t in tabs if fetchmod.norm(t) == m]
        mgr = [t for t in tabs if m in fetchmod.norm(t) and "managerlar" in fetchmod.norm(t)]
        other = [t for t in tabs if m in fetchmod.norm(t) and t not in plain and t not in mgr]
        # PM KPI rasmiy tabi «<Oy> (<yil>)» (fetch.pm_month_tab, 2026-09 dan; ega qarori 2026-10-12):
        # u birinchi yuklanadi, yilsiz tab rasmiy emas — faqat «arxiv» so'ralsa (10-07 da ikki tab
        # ikki xil foiz bergan: 62,88% va 94,4%)
        yillik = fetchmod.pm_yillik_tablar(tabs, m)
        oy_1 = savol_oyi(m, today)
        if yillik:
            chosen.append(yillik[-1])
        if plain and fetchmod.pm_qatiy(oy_1) and not arxiv_sorov:
            if yillik:
                plain = []
            else:
                notes.append(
                    f"«{m.capitalize()} ({oy_1.year})» tabi yo'q — yilsiz «{plain[-1].strip()}» rasmiy "
                    "PM KPI tabi emas (2026-09 dan rasmiy tab «<Oy> (<yil>)»); javob boshida shuni ayt.")
        if plain:
            chosen.append(plain[-1])
        if mgr:
            chosen.append(mgr[-1])
        # Savol biror guruhga aniq tegishli bo'lsa, chet guruhdan tab olinmaydi
        # (aks holda "hoji ... yanvar" savoliga "Undiruv yanvar" ilinib ketadi)
        if other and not matched_prefix:
            chosen.append(other[-1])
    for t in tabs:
        for word in fetchmod.norm(t).split():
            if len(word) >= 5 and word not in fetchmod.MONTHS and word in qn:
                tm = tab_month(t)
                # Savol guruhga tegishli bo'lsa, oy-variantli tab'larni guruh
                # mexanizmi hal qilgan (limit bilan) — keyword ularni qayta
                # qo'shmasin. Aks holda: faqat savolda aytilgan oy (aytilmasa —
                # joriy oy) varianti — 12 oylik guruh birdan tushib ketmasin.
                if tm and matched_prefix:
                    break
                if tm and tm not in q_months and not (not q_months and tm == cur_month):
                    break
                chosen.append(t)
                break
    if extra_tabs:
        chosen += [t for t in extra_tabs if t in tabs]
    seen, out = set(), []
    for t in chosen:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:MAX_TABS_PER_SHEET], notes


def days_for_question(q):
    """Tarixiy solishtirish uchun mos snapshot kunlari (bugungidan oldingilar)."""
    qn = _q_norm(q)
    if not any(w in qn for w in HISTQ_WORDS):
        return []
    today = date.today().isoformat()
    past = [d for d in snapshot_days() if d < today]
    if not past:
        return []
    picks = []
    if "kecha" in qn:
        picks.append(past[-1])
    if "hafta" in qn or "o'tgan" in qn:
        target = date.today() - timedelta(days=7)
        picks.append(min(past, key=lambda d: abs((date.fromisoformat(d) - target).days)))
    if "trend" in qn or "dinamika" in qn:
        picks += past[-5:]
    if not picks:
        picks.append(past[-1])
    seen, out = set(), []
    for d in picks:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out[:5]


# ---------- data kontekst ----------

def fmt_row(row, header):
    parts = []
    for i, v in enumerate(row):
        v = str(v).strip()
        if not v:
            continue
        h = str(header[i]).strip() if i < len(header) else f"{i + 1}-ustun"
        parts.append(f"{h}={v[:MAX_CELL]}")
    return "; ".join(parts)[:MAX_ROW] or "(bo'sh)"


def format_tab(tab, d):
    vals = d.get("values", [])
    h = diffmod.detect_header(vals)
    header = [str(x) for x in (vals[h] if vals else [])]
    rows = [
        (n, row)
        for n, row in enumerate(vals[h + 1:], start=h + 2)
        if any(str(c).strip() for c in row)
    ]
    L = [f"[{tab}] {len(rows)} qator. Ustunlar: {', '.join(x for x in header if x.strip())}"]
    for n, row in rows:
        L.append(f"{n}. {fmt_row(row, header)}")
    return "\n".join(L)


def select_from_snapshot(snap, q, extra_tabs):
    """Qaytaradi: (tabs, sel_tabs, ranges, live_needed, notes) — live_needed:
    savolga mos, lekin snapshot'da yo'q (exclude_tabs) tab'lar — ular
    faqat jonli o'qiladi (maxfiy ma'lumot snapshot'ga yozilmaydi)."""
    all_ranges = snap.get("ranges", {})
    by_tab = {fetchmod.tab_of_range(r): r for r in all_ranges}
    tabs = snap.get("tabs") or list(by_tab.keys())
    wanted, notes = tabs_for_question(tabs, q, extra_tabs)
    if not wanted:
        # Savolga aniq mos tab chiqmadi — sheet'ning asosiy (watch) tab'lari default
        wanted = [
            t for t in (fetchmod.tab_of_range(r) for r in snap.get("watch_ranges", []))
            if t in by_tab
        ]
    # Loyiha qidiruvi: undiruv (joriy + oldingi oy) watch fallback'idan KEYIN
    # qo'shiladi — asosiy tab'lar tanlovdan chiqib ketmasin.
    extra_proj = [t for t in project_lookup_tabs(tabs, q) if t not in wanted]
    if extra_proj:
        wanted = wanted + extra_proj
        notes.append(
            f"Loyiha qidiruvi: undiruv tab(lar)i ham qo'shildi ({', '.join(extra_proj)}) — "
            "loyiha bir manbada bo'lib boshqasida bo'lmasligi mumkin."
        )
    excluded = set(snap.get("excluded_tabs") or [])
    sel_tabs = [t for t in wanted if t in by_tab]
    live_needed = [t for t in wanted if t in excluded]
    ranges = {by_tab[t]: all_ranges[by_tab[t]] for t in sel_tabs}
    return tabs, sel_tabs, ranges, live_needed, notes


_agg_cache = {}


def sheet_aggregates(day, snap, exclude):
    """KONTEKST DIETASI: tanlanmagan tab'lar uchun faqat agregat qatorlar
    (snapshot'dan, keshlanadi). Raw dump taqiqlanadi."""
    key = (day, snap.get("id"))
    lines = _agg_cache.get(key)
    if lines is None:
        lines = []
        for rng, data in snap.get("ranges", {}).items():
            tab = fetchmod.tab_of_range(rng)
            vals = data.get("values", [])
            st = auditmod.pm_stats(vals)   # yagona hisob: dashboard va PDF bilan bir xil
            if not st["cols"]:
                lines.append((tab, f"{tab}: {st['rows']} qator"))
                continue
            si, sf, dl = st["ideal"], st["fakt"], st["delay"]
            pct = f"{sf / si * 100:.1f}%" if si else "—"
            bosh = f" | ideal bo'sh (foizga kirmagan): {', '.join(st['ideal_bosh'])}" if st["ideal_bosh"] else ""
            lines.append(
                (tab, f"{tab}: {st['rows']} qator, {st['aktiv']} aktiv | Σideal {si:.1f} | Σfakt {sf:.1f} | "
                      f"{pct} | kechikish {dl:.0f}{bosh}")
            )
        _agg_cache[key] = lines
    return [txt for tab, txt in lines if tab not in exclude]


def build_data(q, extra_sel=None, force_live=False):
    """Savolga mos sheet/tab'lar. SNAPSHOT-FIRST: bugungi snapshot yangi bo'lsa
    undan o'qiladi; jonli fetch faqat so'ralganda/eskirganda — PARALLEL.
    Qaytaradi: (matn, sel, manba)."""
    cfg = fetchmod.load_config(include_qa_only=True)
    extra_names = (extra_sel or {}).get("sheets")
    sel_sheets = sheets_for_question(cfg, q, extra_names)
    latest = latest_day()
    snap_sheets = diffmod.load_day(latest)[0] if latest else {}
    use_snap = (not force_live) and bool(snap_sheets) and snapshot_fresh(latest)

    def fetch_live(s):
        name = s.get("name", s["id"])
        sh = tgc().open_by_key(s["id"])
        ent = _tabs_cache.get(s["id"])
        if ent and ent[0] > time.time():
            tabs = ent[2]
        else:
            tabs = [w.title for w in sh.worksheets()]
            _tabs_cache[s["id"]] = (time.time() + TABS_CACHE_TTL, sh, tabs)
        extra_tabs = (extra_sel or {}).get("tabs", {}).get(name)
        sel_tabs, notes = tabs_for_question(tabs, q, extra_tabs)
        if not sel_tabs:
            # Savolga mos tab chiqmadi — config'dagi watch tab'lar default,
            # ular ham bo'lmasa birinchi tab
            wt = s.get("watch_tabs")
            if isinstance(wt, list):
                # Kunlik fetch bilan YAGONA qoida (yilsiz arxiv emas, imlo/yil aliasi bilan)
                sel_tabs, wmiss = fetchmod.resolve_watch_tabs(wt, tabs)
                notes += [f"«{m}» tabi hali yo'q — yilsiz arxiv tabidan joriy oy deb javob berma."
                          for m in wmiss]
            sel_tabs = sel_tabs or fetchmod.detect_watch_tabs(tabs) or tabs[:1]
        # Loyiha qidiruvi — snapshot yo'lidagi bilan bir xil qoida (fallback'dan keyin)
        extra_proj = [t for t in project_lookup_tabs(tabs, q) if t not in sel_tabs]
        if extra_proj:
            sel_tabs = sel_tabs + extra_proj
            notes.append(
                f"Loyiha qidiruvi: undiruv tab(lar)i ham qo'shildi ({', '.join(extra_proj)}) — "
                "loyiha bir manbada bo'lib boshqasida bo'lmasligi mumkin."
            )
        ranges = fetchmod.fetch_ranges(sh, [fetchmod.tab_range(t) for t in sel_tabs], name)
        return tabs, sel_tabs, ranges, notes

    results = {}
    live_sheets = []
    if use_snap:
        for s in sel_sheets:
            snap = snap_sheets.get(s["id"])
            if not snap:
                # Snapshot'ga tushmaydigan sheet (qa_only) — jonli o'qiladi
                live_sheets.append(s)
                continue
            extra_tabs = (extra_sel or {}).get("tabs", {}).get(s.get("name"))
            tabs, sel_tabs, ranges, live_needed, notes = select_from_snapshot(snap, q, extra_tabs)
            tag = f"snapshot: {snap.get('fetched_at', latest)}"
            if live_needed:
                # exclude_tabs (masalan parollar tabi) — snapshot'da yo'q,
                # savolga mos kelgani uchun FAQAT kontekstga jonli o'qiladi
                name = s.get("name", s["id"])
                try:
                    sh = tgc().open_by_key(s["id"])
                    live = fetchmod.fetch_ranges(
                        sh, [fetchmod.tab_range(t) for t in live_needed], name
                    )
                    ranges.update(live)
                    sel_tabs = sel_tabs + [t for t in live_needed if t not in sel_tabs]
                    tag += " + jonli (maxfiy tab)"
                except Exception as e:
                    log(f"maxfiy tab jonli o'qilmadi '{name}': {str(e)[:120]}")
            results[s["id"]] = (sel_tabs, ranges, tag, notes)
    else:
        live_sheets = list(sel_sheets)
    if live_sheets:
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(live_sheets)))) as ex:
            futs = {ex.submit(fetch_live, s): s for s in live_sheets}
            for fut, s in futs.items():
                name = s.get("name", s["id"])
                try:
                    _tabs, sel_tabs, ranges, fnotes = fut.result()
                    results[s["id"]] = (sel_tabs, ranges, "jonli holat", fnotes)
                except Exception as e:
                    log(f"fetch xato '{name}': {type(e).__name__}: {str(e)[:120]} — snapshot fallback")
                    snap = snap_sheets.get(s["id"])
                    if snap:
                        extra_tabs = (extra_sel or {}).get("tabs", {}).get(name)
                        _tabs, sel_tabs, ranges, _live, fnotes = select_from_snapshot(snap, q, extra_tabs)
                        results[s["id"]] = (
                            sel_tabs, ranges,
                            f"oxirgi snapshot: {latest} — jonli o'qib bo'lmadi", fnotes,
                        )
                    else:
                        results[s["id"]] = None

    parts, total = [], 0
    sel = {"sheets": [], "tabs": {}}
    for s in sel_sheets:
        name = s.get("name", s["id"])
        r = results.get(s["id"])
        if r is None:
            parts.append(f"\n=== SHEET: {name} — O'QIB BO'LMADI (zaxira snapshot ham yo'q) ===")
            continue
        sel_tabs, ranges, tag, notes = r
        snap = snap_sheets.get(s["id"])
        # Metadata-avval: sheet'ning TO'LIQ tab ro'yxati doim kontekstda —
        # model qaysi tab'lar mavjudligini bilib, keraklisini so'ray oladi
        all_tabs = (snap or {}).get("tabs") or []
        if not all_tabs:
            ent = _tabs_cache.get(s["id"])
            all_tabs = ent[2] if ent else []
        excl = set((snap or {}).get("excluded_tabs") or [])
        block = [
            f"\n=== SHEET: {name} (manba: {tag}) ===\n"
            f"Raw kiritilgan tab'lar: {', '.join(sel_tabs) or '—'}"
        ]
        for note in notes:
            block.append(f"KO'RSATMA (tab tanlash): {note}")
        if all_tabs:
            names = " · ".join(
                t + (" [maxfiy — faqat so'ralganda jonli o'qiladi]" if t in excl else "")
                for t in all_tabs
            )
            block.append(f"Sheet'dagi BARCHA tab'lar ({len(all_tabs)}): {names}")
        if not sel_tabs:
            block.append(
                "(Savolga aniq mos tab topilmadi va default tab'lar ham yo'q — "
                "foydalanuvchiga yuqoridagi TO'LIQ tab ro'yxatini ko'rsatib, "
                "qaysi biri kerakligini so'ra.)"
            )
        for rng in ranges:
            block.append(format_tab(fetchmod.tab_of_range(rng), ranges[rng]))
        if snap:
            agg = sheet_aggregates(latest, snap, set(sel_tabs))
            if agg:
                block.append("BOSHQA TAB'LAR (faqat agregat):\n" + "\n".join(agg))
        text = "\n".join(block)
        if total + len(text) > MAX_DATA_CHARS:
            parts.append(f"\n=== SHEET: {name} — KONTEKST LIMITI TUFAYLI QISQARTIRILDI ===")
            break
        parts.append(text)
        total += len(text)
        sel["sheets"].append(name)
        sel["tabs"][name] = sel_tabs
        # Maxfiy tab (exclude_tabs — mijoz kirish ma'lumotlari) shu javob kontekstiga
        # tushdimi: snapshot + jonli yo'lda ham, to'liq jonli yo'lda ham (audit P1-S3)
        maxfiy = {fetchmod.norm(t) for t in (s.get("exclude_tabs") or [])}
        maxfiy |= {fetchmod.norm(t) for t in ((snap or {}).get("excluded_tabs") or [])}
        oqildi = [t for t in sel_tabs if fetchmod.norm(t) in maxfiy]
        if oqildi:
            sel.setdefault("maxfiy", []).extend(oqildi)
    return "\n".join(parts), sel, ("snapshot" if use_snap else "live")


def month_aggregate(snap):
    """Snapshot'dagi joriy oy watch tabidan (Σideal, Σfakt) hisoblaydi."""
    for rng in snap.get("watch_ranges", []):
        tab = fetchmod.tab_of_range(rng)
        if fetchmod.is_month_watch_tab(tab):             # «Oktyabr» yoki «Oktyabr (2026)»
            vals = snap.get("ranges", {}).get(rng, {}).get("values", [])
            st = auditmod.pm_stats(vals)
            return tab, st["ideal"], st["fakt"]
    return None, 0, 0


def build_history_data(q, sel_names, budget):
    """Tarixiy snapshotlar: mos kunlarning watch tab'lari + kunlik agregatlar."""
    days = days_for_question(q)
    if not days:
        return ""
    today = date.today().isoformat()
    all_past = [d for d in snapshot_days() if d < today]
    parts, total = [], 0

    agg = []
    for d in all_past[-10:]:
        for snap in diffmod.load_day(d)[0].values():
            if sel_names and snap.get("name") not in sel_names:
                continue
            tab, si, sf = month_aggregate(snap)
            if tab and si:
                agg.append(
                    f"{d} | {snap.get('name')} [{tab}] | Σideal {si:.1f} | Σfakt {sf:.1f} | {sf / si * 100:.1f}%"
                )
    if agg:
        parts.append("KUNLIK AGREGATLAR (barcha mavjud kunlar):\n" + "\n".join(agg))

    for d in days:
        for snap in diffmod.load_day(d)[0].values():
            if sel_names and snap.get("name") not in sel_names:
                continue
            block = [f"\n=== TARIXIY SNAPSHOT {d}: {snap.get('name')} ==="]
            for rng in snap.get("watch_ranges", []):
                data = snap.get("ranges", {}).get(rng)
                if data:
                    block.append(format_tab(fetchmod.tab_of_range(rng), data))
            text = "\n".join(block)
            if total + len(text) > budget:
                parts.append(f"\n(tarixiy kontekst limiti — {d} qisman)")
                return "\n".join(parts)
            parts.append(text)
            total += len(text)
    return "\n".join(parts)


def audit_block():
    if not LAST_AUDIT.exists():
        return "(hali audit o'tkazilmagan)"
    try:
        return LAST_AUDIT.read_text(encoding="utf-8")[:1500]
    except OSError:
        return "(audit o'qib bo'lmadi)"


# ---------- Q&A infografik PDF ----------

def parse_qa_answer(ans):
    """Claude javobidan QA-JSON blokini ajratadi. Topilmasa/buzuq bo'lsa None
    (javob oddiy matn sifatida yuboriladi)."""
    m = re.search(r"```json\s*(.*?)```", ans, re.S)
    raw = m.group(1).strip() if m else None
    if raw is None:
        t = ans.strip()
        if t.startswith("{") and t.endswith("}"):
            raw = t
    if not raw:
        return None
    try:
        d = json.loads(raw)
    except ValueError as e:
        log(f"QA-JSON parse bo'lmadi ({e}) — matn sifatida yuboriladi")
        return None
    if not (isinstance(d, dict) and (d.get("summary") or d.get("title"))):
        return None
    return d


def qa_json_to_text(qa):
    """QA-JSON → Telegram matni (PDF yiqilsa javob hech qachon yo'qolmasin;
    xotira uchun ham shu matn saqlanadi)."""
    L = []
    t = str(qa.get("title") or "").strip()
    if t:
        L.append(f"**{t}**")
    s = str(qa.get("summary") or "").strip()
    if s:
        L.append(s)
    for k in qa.get("kpis") or []:
        if isinstance(k, dict):
            line = f"• {k.get('label', '')}: {k.get('value', '')}"
            if k.get("sub"):
                line += f" ({k['sub']})"
            L.append(line)
    tb = qa.get("table")
    if isinstance(tb, dict) and isinstance(tb.get("rows"), list):
        if tb.get("title"):
            L.append(f"\n**{tb['title']}**")
        cols = tb.get("columns") or []
        if cols:
            L.append(" | ".join(str(c) for c in cols))
        for r in tb["rows"][:24]:
            if isinstance(r, list):
                L.append(" | ".join(str(c) for c in r))
    b = qa.get("bars")
    if isinstance(b, dict):
        if b.get("title"):
            L.append(f"\n**{b['title']}**")
        for it in (b.get("items") or [])[:12]:
            if isinstance(it, dict):
                disp = it.get("display") or it.get("value")
                note = f" ({it['note']})" if it.get("note") else ""
                L.append(f"• {it.get('label', '?')}: {disp}{note}")
    for w in qa.get("warnings") or []:
        L.append(f"⚠️ {w}")
    for i in qa.get("insights") or []:
        L.append(f"💡 {i}")
    if qa.get("note"):
        L.append(f"ℹ️ {qa['note']}")
    if qa.get("source"):
        L.append(f"Manba: {qa['source']}")
    return "\n".join(L)


def build_qa_caption(qa):
    """sendDocument caption: sarlavha + asosiy xulosa + PDF'ga ishora (≤1024)."""
    lines = [f"📊 {str(qa.get('title') or 'Savol-javob').strip()}"]
    s = str(qa.get("summary") or "").strip()
    if s:
        lines.append(s)
    w = qa.get("warnings") or []
    if w:
        lines.append(f"⚠️ {len(w)} ogohlantirish — PDF ichida")
    lines.append("📎 Batafsil jadval va grafiklar PDF ichida")
    return "\n".join(lines)[:1024]


def _prune_qa_pdfs(days=7):
    """Eski QA PDF/HTML fayllarini tozalaydi (papka o'sib ketmasin)."""
    try:
        cutoff = time.time() - days * 86400
        for p in list(QA_PDF_DIR.glob("*.pdf")) + list(QA_PDF_DIR.glob("*.html")):
            if p.stat().st_mtime < cutoff:
                p.unlink()
    except OSError:
        pass


def send_qa_pdf(qa, q, mid, filename=None, saqlama=True):
    """QA-JSON → infografik PDF → sendDocument. Muvaffaqiyatda progress xabari
    o'chiriladi. Xatoda exception — chaqiruvchi matnga fallback qiladi.
    saqlama=False — maxfiy tab javobi: PDF/HTML yuborilgach diskda qolmaydi (P1-S3)."""
    import render_pdf

    QA_PDF_DIR.mkdir(parents=True, exist_ok=True)
    _prune_qa_pdfs()
    now = datetime.now()
    qa = dict(qa)
    qa.setdefault("question", q)
    qa["asked_at"] = now.strftime("%Y-%m-%d %H:%M")
    pdf = QA_PDF_DIR / f"qa-{now.strftime('%Y%m%d-%H%M%S')}.pdf"
    try:
        render_pdf.render_qa(qa, pdf)
        sendmod.tg_send_document(
            TOKEN, CHAT_ID, str(pdf), build_qa_caption(qa),
            filename=filename or f"KPI-javob-{now.strftime('%Y-%m-%d')}.pdf",
        )
    finally:
        if not saqlama:
            for p in (pdf, pdf.with_suffix(".html")):
                p.unlink(missing_ok=True)
    delete_status(mid)


def audit_qa_data(findings, source, today, ai_lines):
    """Audit natijalari (deterministik) → QA-PDF strukturasi. Claude shart emas."""
    fresh, acked = auditmod.split_acked(findings)
    crit = [f for f in fresh if f[2] == auditmod.CRIT]
    warn = [f for f in fresh if f[2] == auditmod.WARN]
    if not findings:
        summary = "Hammasi toza — muammo topilmadi ✅"
    elif not fresh:
        summary = "Yangi muammo yo'q — barcha topilmalar avvaldan tan olingan."
    else:
        summary = f"Yangi topilmalar: {len(crit)} kritik, {len(warn)} ogohlantirish."
    qa = {
        "title": "Data audit",
        "summary": summary,
        "kpis": [
            {"label": "Kritik", "value": str(len(crit)), "color": "red" if crit else "green"},
            {"label": "Ogohlantirish", "value": str(len(warn)), "color": "yellow" if warn else "green"},
            {"label": "Tan olingan", "value": str(len(acked)), "color": "muted",
             "sub": "kritik ro'yxatdan chiqarilgan"},
        ],
        "source": source,
    }
    rows = [
        ["🔴" if lvl == auditmod.CRIT else "🟡", sheet, tab, msg]
        for sheet, tab, lvl, msg, _k in sorted(fresh, key=lambda f: 0 if f[2] == auditmod.CRIT else 1)
    ]
    if rows:
        qa["table"] = {"title": "Yangi topilmalar", "columns": ["", "Sheet", "Tab", "Muammo"],
                       "rows": rows}
    notes = []
    if len(rows) > 24:
        notes.append(f"Jadvalda 24/{len(rows)} topilma — to'lig'i: /audit matn arxivida.")
    if acked:
        groups = {}
        for (sheet, _t, _l, _m, key), _e in acked:
            groups.setdefault(key, set()).add(sheet)
        ack_txt = " · ".join(
            f"{auditmod.KEY_LABELS.get(k, k)} ({len(s)} sheet)" for k, s in groups.items()
        )
        notes.append(f"🤝 Tan olingan: {ack_txt} — ro'yxat: /ack")
    if notes:
        qa["note"] = " ".join(notes)
    if ai_lines:
        qa["insights"] = ai_lines
    return qa


# ---------- ovozli xabarlar (faqat ega) ----------

VOICE_MAX_SEC = 180


def send_voice_file(path, caption=""):
    """Telegram sendVoice (OGG/Opus)."""
    try:
        with open(path, "rb") as f:
            r = requests.post(
                f"https://api.telegram.org/bot{TOKEN}/sendVoice",
                data={"chat_id": CHAT_ID, "caption": caption[:1024]},
                files={"voice": ("javob.ogg", f, "audio/ogg")},
                timeout=120,
            )
        if r.status_code != 200:
            log(f"sendVoice {r.status_code}: {r.text[:150]}")
            return False
        return True
    except Exception as e:
        log(f"sendVoice xato: {type(e).__name__}: {redact(str(e))[:120]}")
        return False


def handle_voice(msg):
    """Egadan ovozli xabar: STT → matn → odatiy Q&A oqimi → javob xulosasi
    TTS ovoz bilan ham qaytadi. STT/TTS FAQAT egaga (PM voice — forward)."""
    import stt

    v = msg.get("voice") or msg.get("audio") or {}
    dur = int(v.get("duration") or 0)
    if dur > VOICE_MAX_SEC:
        send_retry(f"Ovozli xabar {VOICE_MAX_SEC // 60} daqiqadan oshmasin — "
                   "qisqartirib qayta yuboring.", attempts=2)
        return "voice-long"
    ok, why = stt.stt_ready()
    if not ok:
        log(f"STT tayyor emas: {why}")
        send_retry("🎤 Ovozli rejim hali sozlanmagan (model/binary yetib kelmagan) — "
                   "hozircha matn yozing.", attempts=2)
        return "voice-nostt"
    mid = send_status("🎤 Eshityapman...")
    typing()
    path = None
    try:
        path = design.download(TOKEN, v["file_id"], "voice.ogg")
        text = stt.transcribe(path, sekund=dur)
    except Exception as e:
        log(f"STT xato: {type(e).__name__}: {str(e)[:200]}")
        if not edit_status(mid, "🎤 Transkripsiya xatosi — keyinroq urinib ko'ring."):
            send_retry("🎤 Transkripsiya xatosi — keyinroq urinib ko'ring.", attempts=2)
        return "voice-err"
    finally:
        if path:
            Path(path).unlink(missing_ok=True)
    if not text:
        edit_status(mid, "🎤 Tushunolmadim — aniqroq qayta yozib ko'ring (yoki matn yozing).")
        return "voice-empty"
    delete_status(mid)
    send_retry(f"🎤 Eshitdim: «{text}»", attempts=2)
    log(f"VOICE→SAVOL: {text[:200]!r} ({dur}s)")
    ans = do_question(text)
    if ans and _OXIRGI_MAXFIY.get("q") == text:
        # Maxfiy tab javobi tashqi TTS xizmatiga (edge-tts) yuborilmaydi va audio
        # diskda qolmaydi (review P1-S3) — javob faqat matnda
        log("maxfiy tab javobi — ovozli javob o'tkazildi")
        ans = None
    if ans and stt.tts_enabled():
        ogg = DATA / "qa-pdf" / "voice-javob.ogg"
        try:
            ogg = stt.tts(ans, ogg)
            send_voice_file(ogg)
        except Exception as e:
            log(f"TTS xato (javob matnda qoldi): {type(e).__name__}: {str(e)[:150]}")
        finally:
            Path(ogg).unlink(missing_ok=True)        # ovozli javob diskda qolmasin
    return "voice"


# ---------- savol / buyruqlar ----------

MAXFIY_JAVOB = "(javob maxfiy tab ma'lumotiga asoslangan — xotira va arxivga yozilmadi)"
_OXIRGI_MAXFIY = {}                 # {"q": savol} — oxirgi javob maxfiy tabdan bo'lsa (ovoz yo'li)


def arxivla(q, ans, sel):
    """Javobni bot xotirasi (history.jsonl — keyingi promptlarga qaytadi) va chat arxiviga
    (chat/*.md → hisobot repo'si, Obsidian vault, KB) yozadi. Maxfiy tab o'qilgan javob —
    faqat belgi bilan: aks holda mijoz kirish ma'lumotlari git'ga va KB'ga tushardi,
    exclude_tabs va'dasiga zid (audit P1-S3)."""
    if sel and sel.get("maxfiy"):
        log(f"maxfiy tab ({', '.join(sel['maxfiy'])}) — javob arxivlanmadi")
        ans = MAXFIY_JAVOB
    remember(q, ans, sel)
    try:                                    # B2.2: suhbatni Obsidian chat arxiviga (best-effort)
        import chat_log

        chat_log.append_qa(q, ans)          # KB'ga tushmaydi — faqat vault_sync ingest qiladi
    except Exception as e:
        log(f"chat_log o'tkazildi: {e}")


def do_question(q):
    t0 = time.monotonic()
    typing()
    months = months_in_question(q)
    mode, ref = classify(q, months)
    # Qisqa davom-savollar ("nega?", "batafsilroq") — tarix bo'lsa referensial
    if mode == "fast" and len(q) <= 25 and load_history():
        mode, ref = "deep", True
    labels = {
        "fast": "⏳ Tekshiryapman...",
        "deep": "📖 Ma'lumot o'qilyapti... (chuqur rejim)",
        "max": "📖 Ma'lumot o'qilyapti... (maksimal tahlil)",
    }
    mid = send_status(labels[mode])

    extra_sel = prev_selection() if ref else None
    data_text, sel, src = build_data(q, extra_sel, force_live=needs_live(q))
    _OXIRGI_MAXFIY.clear()
    if sel.get("maxfiy"):
        _OXIRGI_MAXFIY["q"] = q
    t_fetch = time.monotonic()
    # --- Bilim bazasi (KB) — Q&A prompt'iga qo'shimcha kontekst.
    # KB yiqilsa Q&A ISHLASHDA DAVOM ETADI (try/except). Budjet MAX_DATA_CHARS'dan ayiriladi.
    KB_BUDGET = 12_000
    kb_ctx = ""
    try:
        import kb as kbmod

        kb_budget = min(KB_BUDGET, max(0, MAX_DATA_CHARS - len(data_text)))
        if kb_budget > 500:
            # fast rejim: re-rank VA query-expansion o'chiq (Claude'siz — latency qo'shmaydi)
            kb_ctx = kbmod.context_for(
                q, budget_chars=kb_budget,
                use_rerank=(mode != "fast"), use_expansion=(mode != "fast"),
            )
    except Exception as e:
        log(f"kb: context xato — {e}")

    hist_data = ""
    if mode != "fast":
        hist_data = build_history_data(
            q, sel["sheets"], MAX_DATA_CHARS - len(data_text) - len(kb_ctx)
        )
        edit_status(mid, f"🧠 Tahlil qilinyapti... ({'chuqur' if mode == 'deep' else 'maksimal'} rejim)")
    typing()
    kpi_rules, kpi_mode = analyze.kpi_block()
    prompt = (
        QA_PROMPT.read_text(encoding="utf-8")
        .replace("{{DATE}}", date.today().isoformat())
        .replace("{{QUESTION}}", q)
        .replace("{{HISTORY}}", history_block())
        .replace("{{AUDIT}}", audit_block())
        .replace("{{KPI_RULES}}", kpi_rules)
        .replace("{{KPI_MODE}}", kpi_mode)
        .replace("{{HISTORY_DATA}}", hist_data or "(tarixiy ma'lumot talab qilinmadi)")
        .replace("{{KNOWLEDGE}}", kb_ctx or "(bilim bazasida mos ma'lumot topilmadi)")
        .replace("{{FORMAT}}", PDF_FORMAT if mode != "fast" else TEXT_FORMAT)
        .replace("{{DATA}}", data_text)
    )
    try:
        ans = analyze.run_claude(prompt, effort=EFFORT_BY_MODE.get(mode))
    except Exception as e:
        log(f"claude xato: {e}")
        if not edit_status(mid, "⚠️ Tahlil ishlamadi, keyinroq urinib ko'ring."):
            send_retry("⚠️ Tahlil ishlamadi, keyinroq urinib ko'ring.")
        remember(q, "(tahlil xatosi — javob berilmadi)", sel)
        return
    ans = teg_sindir(ans)                   # javob ko'prik/yordamchi kartasi bo'lib qolmasin
    t_claude = time.monotonic()
    # Bilim bazasi manbasini XAVFSIZ blokka ajrat: model «Manba: <yo'l>» qatorini
    # <code> HTML + obsidian:// nusxa qatoriga (Telegram .md ni domen deb avtolink
    # qilmasin). Ichida try/except — xato bo'lsa (ans, "") qaytadi, javob yiqilmaydi.
    ans, kb_src_html = sendmod.format_kb_source_block(
        ans, _os.environ.get("OBSIDIAN_VAULT", "claude-brain"))
    # PDF yo'li: deep/max javobda QA-JSON blok bo'lsa — infografik hujjat
    pdf_sent = False
    qa = parse_qa_answer(ans) if mode != "fast" else None
    if qa:
        if qa.get("source") is None and src == "snapshot":
            qa["source"] = f"snapshot {latest_day() or ''}".strip()
        edit_status(mid, "📄 PDF tayyorlanmoqda...")
        try:
            send_qa_pdf(qa, q, mid, saqlama=not sel.get("maxfiy"))
            pdf_sent = True
            ans = qa_json_to_text(qa)  # xotira uchun matn ekvivalenti
        except Exception as e:
            log(f"QA PDF bo'lmadi ({type(e).__name__}: {str(e)[:150]}) — matn fallback")
            ans = qa_json_to_text(qa)
    if pdf_sent:
        ok = True
    else:
        # Bitta bo'lakli javob — progress xabarining o'zini javobga aylantiramiz.
        # Manba bloki (agar bor) — HTML, md_to_html'dan KEYIN qo'shiladi (avtolink yo'q).
        html = sendmod.md_to_html(ans)
        if kb_src_html:
            html += "\n\n" + kb_src_html
        chunks = sendmod.split_chunks(html)
        if mid and len(chunks) == 1 and edit_status(mid, chunks[0], html=True):
            ok = True
        else:
            if mid:
                edit_status(mid, "📄 Javob:")
            ok = send_retry(html, is_html=True, outbox=not sel.get("maxfiy"))
    arxivla(q, ans if ok else "(javob yuborilmadi — tarmoq xatosi)", sel)
    log(f"javob {'yuborildi' if ok else 'YUBORILMADI'} ({'PDF' if pdf_sent else 'matn'}, {len(ans)} belgi)")
    log(
        f"META: mode={mode} ref={int(ref)} src={src} pdf={int(pdf_sent)} "
        f"fetch_ms={int((t_fetch - t0) * 1000)} claude_ms={int((t_claude - t_fetch) * 1000)} "
        f"ctx={len(data_text)} hist={len(hist_data)} ans={len(ans)}"
    )
    return ans  # ovozli oqim (handle_voice) TTS xulosa uchun ishlatadi


def do_audit():
    typing()
    mid = send_status("⏳ Data audit boshlandi (sheet'lar jonli o'qilmoqda)...")
    typing()
    today = date.today().isoformat()
    try:
        findings, source = auditmod.run_checks(None)
    except Exception as e:
        log(f"audit xato: {e}")
        if not edit_status(mid, xato_xabar("⚠️ Audit ishlamadi", e)):
            send_retry(xato_xabar("⚠️ Audit ishlamadi", e))
        return
    det, crit = auditmod.render(findings, source, today)
    auditmod.save_last(det)
    ai_summary = None
    if findings:
        try:
            ai_summary = auditmod.claude_summary(det, today)
        except Exception as e:
            log(f"audit claude xato: {e}")
    # Infografik PDF (deterministik struktura); yiqilsa — to'liq matn fallback
    pdf_sent = False
    try:
        ai_lines = (
            [l.strip("•-# ").strip() for l in ai_summary.splitlines() if l.strip()][:4]
            if ai_summary else []
        )
        qa = audit_qa_data(findings, source, today, ai_lines)
        send_qa_pdf(qa, "/audit", mid, filename=f"Data-audit-{today}.pdf")
        pdf_sent = True
    except Exception as e:
        log(f"/audit PDF bo'lmadi ({type(e).__name__}: {str(e)[:150]}) — matn rejimi")
    if pdf_sent:
        ok = True
    else:
        if ai_summary:
            det += "\n\n💡 **Xulosa va takliflar (AI):**\n" + ai_summary
        elif findings:
            det += "\n\n(AI xulosa ishlamadi — deterministik natijalar bilan cheklandi)"
        ok = send_retry(det)
    remember("/audit", det[:600] if ok else "(audit natijasi yuborilmadi)")
    log(
        f"/audit {'yuborildi' if ok else 'YUBORILMADI'} "
        f"({'PDF' if pdf_sent else 'matn'}, {len(findings)} topilma, {len(crit)} kritik)"
    )


def do_test_undiruv():
    """Undiruv filtri dry-run: joriy oy tabining TO'LIQ tahlili PM kesimida,
    qisqartirishsiz — foydalanuvchi filtr mantiqini ko'rib tasdiqlaydi."""
    import undiruv as undiruvmod

    typing()
    mid = send_status("🧪 Undiruv dry-run — jonli o'qilmoqda...")
    today = date.today()
    # Yagona yig'uvchi (09:30 push bilan AYNAN bir xil tasnif): jonli-birinchi, snapshot
    # fallback; kesh YO'Q — ega sheet'ni tuzatib qayta so'rasa, yangisi o'qiladi
    view = undiruvmod.korinish(today, today.isoformat(), prefer_live=True)
    rows, tab, source = view["rows"], view["tab"], view["source"]
    src = ("jonli holat " + datetime.now().strftime("%d.%m %H:%M")) if source == "live" \
        else (f"snapshot {today.isoformat()} — jonli o'qib bo'lmadi" if source == "snapshot"
              else "manba yo'q")
    if not rows:
        izoh = "\n".join(view.get("notes") or [])
        edit_status(mid, f"«Undiruv {fetchmod.current_month_name(today)}» tabi o'qilmadi "
                         "(jonli ham, snapshot ham)." + (f"\n{izoh}" if izoh else ""))
        return
    # Dizaynli PDF (render_pdf pipeline); yiqilsa avvalgi matn ko'rinishi
    import pm_push as pmp

    # Badge raqami 09:30 push bilan bir manbadan (build_push; hech narsa yuborilmaydi)
    _per_pm, st = pmp.build_push(today, rows, view["prev"]["rows"] or [], view["prev"]["oy"], view=view)
    pdf_ok = pmp.owner_pdf(rows, tab, today, src, data_source=source,
                           title=f"🧪 Undiruv dry-run — {tab} ({src})",
                           overdue=(st["overdue_n"], st["overdue_sum"]), view=view)
    if pdf_ok:
        delete_status(mid)
        ok = True
    else:
        delete_status(mid)
        ok = send_retry(undiruvmod.full_report(rows, tab, today, source=src, view=view))
    log(f"/test_undiruv {'yuborildi' if ok else 'YUBORILMADI'} "
        f"({'PDF' if pdf_ok else 'matn'}, {len(rows)} qator, {src})")


def do_hisobot():
    typing()
    send_retry("⏳ Hisobot tayyorlanmoqda...", attempts=2)
    typing()
    latest = latest_day()
    if latest is None:
        send_retry("Hali birorta snapshot yo'q — avval kunlik 09:00 ishga tushishini kuting.")
        return
    old_sheets = diffmod.load_day(latest)[0]
    cfg = fetchmod.load_config()
    today = date.today().isoformat()

    result = {
        "date": today,
        "prev_date": latest,
        "baseline": False,
        "fetch_errors": {},
        "missing_today": {},
        "sheets": {},
        "totals": {"sheets": 0, "added": 0, "removed": 0, "changed": 0, "header_changed": 0},
    }
    for s in cfg:
        name = s.get("name", s["id"])
        try:
            sh, tabs = sheet_tabs(s)
            # config'dagi eksplitsit watch_tabs (masalan SMM) hurmat qilinadi,
            # auto bo'lsa avvalgidek Main+joriy oy topiladi
            # Kunlik fetch bilan YAGONA qoida (fetch.resolve_watch_tabs): yilsiz arxiv
            # kuzatilmaydi, «(2026)» tabi imlo aliasi bilan topiladi, yo'q bo'lsa ⚠️
            watch_titles, wmiss = fetchmod.resolve_watch_tabs(s.get("watch_tabs", "auto"), tabs, date.today())
            ranges_keys = [fetchmod.tab_range(t) for t in watch_titles]
            live = fetchmod.fetch_ranges(sh, ranges_keys, name) if ranges_keys else {}
            kc_map = fetchmod.resolve_key_columns(tabs, s.get("key_column", 1), date.today())
        except Exception as e:
            result["fetch_errors"][s["id"]] = {
                "name": name, "error": f"{type(e).__name__}: {str(e)[:200]}"
            }
            continue
        entry = {"name": name, "watch": s.get("watch", ""), "ranges": {}}
        if wmiss:
            entry["watch_missing"] = wmiss
        old_snap = old_sheets.get(s["id"])
        if old_snap is None:
            entry["baseline"] = True
        for rng, d in live.items():
            vals = d.get("values", [])
            kc = kc_map.get(rng, 1) if isinstance(kc_map, dict) else kc_map
            old_rng = (old_snap or {}).get("ranges", {}).get(rng)
            if old_snap is None or old_rng is None:
                r = diffmod.baseline_range(vals)
                if old_snap is not None:
                    r["new_range"] = True
            else:
                r = diffmod.diff_range(old_rng.get("values", []), vals, kc)
                diffmod.mark_watch_new(r, rng, old_snap, today)
            entry["ranges"][rng] = r
            st = r["stats"]
            for k in ("added", "removed", "changed"):
                result["totals"][k] += st.get(k, 0)
            if "header_changed" in r:
                result["totals"]["header_changed"] += 1
        if old_snap is not None:
            # Jimlik — kunlik diff bilan bir qoida. Kuzatilmaydigan tablar oxirgi snapshot'dan,
            # kuzatiladiganlari jonli: other_changed to'g'ri chiqsin (AUDIT.md P0-4)
            merged = {"pm_kpi": s.get("pm_kpi", True),
                      "ranges": {**(old_snap.get("ranges") or {}), **live}}
            try:
                st = diffmod.stale_info(s["id"], merged, list(live), today)
            except Exception as e:  # noqa: BLE001 — /hisobot jimlik hisobi uchun yiqilmasin
                log(f"/hisobot: jimlik hisoblanmadi ({name}): {e}")
                st = []
            if st:
                entry["stale"] = st
        result["sheets"][s["id"]] = entry
    result["totals"]["sheets"] = len(result["sheets"])

    t = result["totals"]
    quiet = (
        t["added"] == t["removed"] == t["changed"] == 0
        and t["header_changed"] == 0
        and not result["fetch_errors"]
        and not any(s.get("baseline") for s in result["sheets"].values())
    )
    if quiet:
        msg = (
            f"📊 O'zgarish yo'q: hozirgi jonli holat {latest} snapshot'idan farq qilmayapti "
            f"({t['sheets']} sheet tekshirildi)."
        )
        for note in analyze.deterministic_notes(result):
            msg += f"\n{note}"
        send_retry(msg)
        remember("/hisobot", msg)
        log(f"/hisobot: o'zgarish yo'q ({latest} ga nisbatan) — claude chaqirilmadi")
        return

    mode = (
        f"Bu oraliq (on-demand) hisobot: oxirgi saqlangan snapshot ({latest}) va HOZIRGI "
        f"jonli holat orasidagi o'zgarishlarni tahlil qil."
    )
    context = analyze.build_context(result)
    kpi_rules, kpi_mode = analyze.kpi_block()
    prompt = (
        DAILY_PROMPT.read_text(encoding="utf-8")
        .replace("{{DATE}}", today)
        .replace("{{PREV_DATE}}", latest)
        .replace("{{MODE}}", mode)
        .replace("{{KPI_RULES}}", kpi_rules)
        .replace("{{KPI_MODE}}", kpi_mode)
        .replace("{{CONTEXT}}", context)
    )
    log(f"/hisobot: claude -p (kontekst {len(context)} belgi)")
    try:
        ans = analyze.run_claude(prompt)
    except Exception as e:
        log(f"claude xato: {e}")
        ans = analyze.fallback_report(result, str(e))
    wm = analyze.deterministic_notes(result)
    if wm:
        ans += "\n\n" + "\n".join(wm)
    # PDF ko'rinishida urinamiz; yiqilsa — matn (hisobot hech qachon yo'qolmasin)
    ok = False
    try:
        import render_pdf

        jdata = analyze.build_report_json(today, result, ans, insights=[], out_name="report-live.json")
        pdf_path = diffmod.SNAPSHOTS / today / "report-live.pdf"
        render_pdf.render(jdata, pdf_path)
        sendmod.tg_send_document(
            TOKEN, CHAT_ID, str(pdf_path),
            sendmod.build_caption(jdata, title="oraliq hisobot (jonli holat)"),
            filename=f"KPI-hisobot-{today}-live.pdf",
        )
        ok = True
        log("/hisobot PDF yuborildi")
    except Exception as e:
        log(f"/hisobot PDF bo'lmadi ({type(e).__name__}: {str(e)[:120]}) — matn rejimi")
        ok = send_retry(ans)
    remember("/hisobot", ans[:600] if ok else "(hisobot yuborilmadi)")
    log(f"/hisobot {'yuborildi' if ok else 'YUBORILMADI'} ({len(ans)} belgi)")


# Bilim bazasi (KB) hujjat turlari — NUQTASIZ (design.LOGO_EXTS kabi)
KB_EXTS = {"pdf", "docx", "txt", "md", "csv", "xlsx", "html", "rtf"}
KB_MIMES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",  # docx
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",        # xlsx
    "text/plain", "text/markdown", "text/csv", "text/html",
    "application/rtf", "text/rtf",
}
KB_MAX_FILE = 25 * 1024 * 1024


def handle_kb_document(path, name, caption):
    """Hujjatni bilim bazasiga qo'shadi. Faqat is_kb bo'lganda chaqiriladi —
    rasm/logo/referens dizayn oqimiga TEGMAYDI. KB yiqilsa xato xabari, bot ishlaydi."""
    mid = send_status("📥 Hujjat o'qilyapti va bazaga qo'shilyapti...")
    try:
        import kb as kbmod

        r = kbmod.ingest_file(path, source="telegram", origin=name, caption=caption)
    except Exception as e:
        log(f"kb ingest xato ({name}): {type(e).__name__}: {e}")
        m = f"⚠️ Hujjatni o'qib bo'lmadi: {sendmod.esc(str(e)[:160])}"
        if not edit_status(mid, m, html=True):
            send_retry(m, attempts=2, is_html=True)
        return "kb-error"
    if r["status"] == "unchanged":
        m = f"ℹ️ «{sendmod.code(r['title'])}» allaqachon bazada, o'zgarish yo'q."
    else:
        verb = {"updated": "yangilandi", "restored": "qayta tiklandi"}.get(
            r["status"], "qo'shildi")
        tags = ", ".join(r.get("tags") or []) or "—"
        lines = [f"✅ «{sendmod.code(r['title'])}» bazaga {verb} — "
                 f"{r['n_chunks']} bo'lak · teglar: {sendmod.esc(tags)}"]
        if r.get("warn"):
            lines.append(f"⚠️ {sendmod.esc(r['warn'])}")
        if r.get("summary"):
            lines += ["", sendmod.esc(r["summary"][:400])]
        m = "\n".join(lines)
    if not edit_status(mid, m, html=True):
        send_retry(m, attempts=2, is_html=True)
    return "kb-ok"


def handle_media(msg):
    """Rasm/hujjat qabul qilish (FAQAT egasidan — chaqiruvchi tekshirgan).
    Caption'da "logo" → logo-draft; boshqa rasm → dizayn referensi (vision);
    hujjat (PDF/DOCX/…) → bilim bazasi (KB)."""
    doc, photos = msg.get("document"), msg.get("photo")
    caption = (msg.get("caption") or "").strip()
    is_kb = False
    if doc:
        name = doc.get("file_name") or "fayl"
        mime = doc.get("mime_type") or ""
        size = doc.get("file_size") or 0
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        is_image = mime.startswith("image/") or ext in design.LOGO_EXTS
        is_kb = ext in KB_EXTS or mime in KB_MIMES
        if not (is_image or is_kb):
            send_retry(
                f"Bu turdagi faylni hali o'qiy olmayman ({ext or mime or '?'}). "
                "Rasm (PNG/JPG/SVG/WebP) yoki hujjat (PDF/DOCX/TXT/MD/CSV/XLSX/HTML) yuboring.",
                attempts=2,
            )
            return "media-reject"
        file_id = doc["file_id"]
    else:
        biggest = photos[-1]
        file_id = biggest["file_id"]
        size = biggest.get("file_size") or 0
        name = "photo.jpg"
    limit = KB_MAX_FILE if is_kb else design.MAX_FILE
    if size and size > limit:
        send_retry(f"Fayl juda katta — limit {limit // (1024 * 1024)}MB.", attempts=2)
        return "media-reject"
    try:
        path = design.download(TOKEN, file_id, name)
    except Exception as e:
        log(f"media yuklab olinmadi: {e}")
        send_retry("⚠️ Faylni yuklab olib bo'lmadi, qayta urinib ko'ring.", attempts=2)
        return "media-error"
    log(f"media qabul qilindi: {path.name} ({size or '?'} bayt, caption={caption!r})")

    if is_kb:
        return handle_kb_document(path, name, caption)

    if "logo" in caption.lower():
        design.set_logo_draft(path)
        send_retry("🖼 Logo qabul qilindi — preview tayyorlanmoqda...", attempts=2)
        typing()
        try:
            pv = design.make_preview(use_logo_draft=True)
            sendmod.tg_send_document(
                TOKEN, CHAT_ID, str(pv),
                "🖼 Logo qo'shildi — preview yuqorida.\n«tasdiq» / «bekor» / «batafsil»",
                filename="preview-logo.pdf",
            )
            design.save_pending({"type": "logo"})
        except Exception as e:
            log(f"logo preview xato: {e}")
            send_retry(xato_xabar("⚠️ Preview chiqmadi", e), attempts=2)
            design.discard_logo_draft()
        return "logo-draft"

    send_retry("🎨 Referens qabul qilindi — palitra va uslub tahlil qilinmoqda (1-2 daqiqa)...", attempts=2)
    typing()
    try:
        theme, issues = design.analyze_reference(path)
        design.save_draft(theme)  # to'liq tahlil draft'da qoladi (matnli tuzatishlar uchun)
        if issues:
            log(f"referens: default qolgan kalitlar: {', '.join(issues)}")
        pv = design.make_preview(theme_name="draft")
        sendmod.tg_send_document(
            TOKEN, CHAT_ID, str(pv),
            "🎨 Referens tahlil qilindi — preview yuqorida.\n«tasdiq» / «bekor» / «batafsil»",
            filename="preview-referens.pdf",
        )
        design.save_pending({"type": "theme"})
    except Exception as e:
        log(f"referens tahlili xato: {type(e).__name__}: {e}")
        send_retry(xato_xabar("⚠️ Tahlil bo'lmadi", e), attempts=2)
    return "reference"


def apply_pending(p, low):
    """«tasdiq»/«bekor»/«batafsil» — kutilayotgan dizayn o'zgarishiga munosabat."""
    if low in ("batafsil", "tafsilot", "details"):
        send_retry(design.pending_details(p), attempts=2)
        return "design-detail"  # pending saqlanadi — hali tasdiq/bekor kutilyapti
    ok_words = ("tasdiq", "ha", "ok", "tasdiqlayman")
    no_words = ("bekor", "yo'q", "yoq", "cancel")
    if low not in ok_words + no_words:
        return None
    design.clear_pending()
    t = p.get("type")
    if low in no_words:
        if t == "logo":
            design.discard_logo_draft()
        send_retry("❌ Bekor qilindi — hech narsa o'zgarmadi.", attempts=2)
        return "design-cancel"
    if t == "logo":
        design.apply_logo_draft()
        design.git_commit_brand("dizayn: yangi logo tasdiqlandi")
        send_retry("✅ Logo tasdiqlandi — ertangi 09:00 hisobotidan boshlab chiqadi.", attempts=2)
        return "design-apply"
    if t == "theme":
        import shutil as _sh

        _sh.copy(design.THEMES / "draft.yaml", design.THEMES / "custom.yaml")
        design.set_active("custom")
        design.git_commit_brand("dizayn: referens/so'rovdan custom theme tasdiqlandi")
        send_retry("✅ Yangi dizayn tasdiqlandi (theme: custom) — ertangi 09:00 dan amalda. /dizayn bilan istalgan payt almashtirish mumkin.", attempts=2)
        return "design-apply"
    if t == "switch":
        design.set_active(p.get("name", "default"))
        design.git_commit_brand(f"dizayn: theme '{p.get('name')}' ga almashtirildi")
        send_retry(f"✅ Theme almashdi: {p.get('name')} — ertangi 09:00 dan amalda.", attempts=2)
        return "design-apply"
    return "design-cancel"


def do_dizayn(arg):
    presets = design.theme_list()
    if not arg:
        send_retry(
            f"🎨 Joriy theme: **{design.active_name()}**\n"
            f"Presetlar: {', '.join(presets) or '—'}\n\n"
            "• /dizayn <nom> — almashtirish (preview + tasdiq)\n"
            "• /dizayn <so'rov> — matnli o'zgartirish (\"sarlavhani to'q ko'k qil\")\n"
            "• Rasm yuboring — referens tahlili; caption'da \"logo\" bo'lsa — logo",
            attempts=2,
        )
        return "dizayn-list"
    name = arg.strip().lower()
    if name in presets:
        send_retry(f"⏳ «{name}» preview tayyorlanmoqda...", attempts=2)
        typing()
        try:
            pv = design.make_preview(theme_name=name)
            sendmod.tg_send_document(
                TOKEN, CHAT_ID, str(pv),
                f"🎨 «{name}» — preview yuqorida.\n«tasdiq» / «bekor» / «batafsil»",
                filename=f"preview-{name}.pdf",
            )
            design.save_pending({"type": "switch", "name": name})
        except Exception as e:
            log(f"preview xato: {e}")
            send_retry(xato_xabar("⚠️ Preview chiqmadi", e), attempts=2)
        return "dizayn-switch"
    # matnli dizayn so'rovi
    send_retry("🎨 So'rov theme'ga tarjima qilinmoqda...", attempts=2)
    typing()
    try:
        theme, issues = design.instruction_to_draft(arg)
        design.save_draft(theme)
        if issues:
            log(f"dizayn so'rovi: default qolgan kalitlar: {', '.join(issues)}")
        pv = design.make_preview(theme_name="draft")
        sendmod.tg_send_document(
            TOKEN, CHAT_ID, str(pv),
            "🎨 O'zgartirish tayyor — preview yuqorida.\n«tasdiq» / «bekor» / «batafsil»",
            filename="preview-draft.pdf",
        )
        design.save_pending({"type": "theme"})
    except Exception as e:
        log(f"dizayn so'rovi xato: {e}")
        send_retry(xato_xabar("⚠️ Bo'lmadi", e), attempts=2)
    return "dizayn-edit"


HANDLE_TIMEOUT = 900   # bitta xabarni qayta ishlashga chek (s). claude -p 600s +
                       # fetch + PDF render'dan katta, lekin cheksiz emas.


def handle_with_watchdog(upd, timeout=None):
    """handle_update'ni ALOHIDA thread'da yurgizadi va chek bilan kutadi.

    Nega kerak: handle_update polling loop ichida chaqiriladi — u qaytmasa
    getUpdates boshqa chaqirilmaydi, bot jim bo'ladi, jarayon esa scheduler
    tufayli TIRIK ko'rinadi. 2026-09-09 da aynan shu bo'ldi: 08:59 dan 19:00
    gacha ~10 soat bot javob bermadi, hisobotlar esa kelaverdi.

    Chek tugasa: loop DAVOM etadi, osilgan xabar tashlab yuboriladi, egaga aniq
    sabab yoziladi. Osilgan thread daemon — jarayon chiqishida o'ladi (Python'da
    thread'ni majburan to'xtatib bo'lmaydi).

    Qaytadi: "ok" | "error" | "timeout" (test uchun).
    """
    timeout = HANDLE_TIMEOUT if timeout is None else timeout
    uid = (upd or {}).get("update_id", "?")
    box = {}

    def _run():
        try:
            handle_update(upd)
            box["status"] = "ok"
        except Exception as e:                       # noqa: BLE001
            box["status"] = "error"
            box["err"] = f"{type(e).__name__}: {e}"
            box["tb"] = traceback.format_exc()

    th = threading.Thread(target=_run, name=f"handle-{uid}", daemon=True)
    t0 = time.monotonic()
    th.start()
    th.join(timeout)

    if th.is_alive():
        log(f"WATCHDOG: xabar {uid} {timeout}s ichida tugamadi — tashlab ketildi "
            f"(thread fonda qoldi)")
        try:
            send_retry(
                f"⚠️ Xabar {uid} qayta ishlanmadi: timeout {timeout}s.\n"
                "Savolni qaytadan yuboring (soddaroq qilib) — bot ishlashda davom etyapti.",
                attempts=2,
            )
        except Exception:
            pass
        return "timeout"

    if box.get("status") == "error":
        log(f"XATO handle_update: {box.get('err')}\n{(box.get('tb') or '')[:800]}")
        try:
            send_retry("⚠️ Xatolik yuz berdi — keyinroq urinib ko'ring.", attempts=2)
        except Exception:
            pass
        return "error"

    log(f"xabar {uid} qayta ishlandi ({time.monotonic() - t0:.1f}s)")
    return "ok"


def handle_callback(cq):
    """Inline tugma bosilishi: kunlik reja/hisobot («wow:…») va vazifa navbati («vz:…»).
    XAVFSIZLIK: faqat egasining chatidagi xabar tugmasi va egasining o'zi — aks holda jim (log)."""
    chat = ((cq.get("message") or {}).get("chat") or {}).get("id")
    sender = str((cq.get("from") or {}).get("id") or "")
    if str(chat) != str(CHAT_ID) or sender not in owner_ids():
        log(f"IGNORE: callback from.id={sender or '?'} chat_id={chat}")
        try:
            api("answerCallbackQuery", {"callback_query_id": cq.get("id")})
        except Exception:
            pass
        return "cb-ignored"
    try:
        if str(cq.get("data") or "").startswith("vz:"):
            import vazifa

            r = vazifa.callback(cq)
        else:
            import wow_kunlik

            r = wow_kunlik.callback(cq)
    except Exception as e:
        log(f"XATO tugma ({str(cq.get('data'))[:12]!r}): {type(e).__name__}: {str(e)[:200]}")
        r = None
    if r is None:
        try:
            api("answerCallbackQuery", {"callback_query_id": cq.get("id")})
        except Exception:
            pass
        return "cb-unknown"
    log(f"TUGMA: {str(cq.get('data'))[:40]!r} → {r}")
    return r


def _wow_kunlik(msg):
    """Kunlik reja/hisobot: so'rov yuborilib javob kutilayotgan bo'lsa yoki qoralama
    ochiq bo'lsa — matn/ovoz jadvalga ketadi. Savol deb topilsa — odatiy Q&A. None — bizniki
    emas (oqim davom etadi). Xato bo'lsa ham None: xabar yo'qolmasin, Q&A javob bersin."""
    try:
        import wow_kunlik

        slot = wow_kunlik.ushlaydimi(msg)
        if not slot:
            return None
        natija, matn = wow_kunlik.xabarni_ishlash(msg, slot)
    except Exception as e:
        log(f"XATO wow_kunlik: {type(e).__name__}: {str(e)[:200]}")
        return None
    if natija == "savol" and matn:
        do_question(matn)
        return "wow-savol"
    return f"wow-{natija}"


def _vazifa_kutish(msg):
    """«/vazifa» dan keyingi xabar (matn/ovoz) — vazifa navbatiga. Kunlik reja ushlashidan
    OLDIN: aks holda ertalab/kechqurun oynasida ish rejaga tushib ketardi. None — bizniki emas.
    Xabar olingandan keyingi xato — egaga aytiladi, xabar boshqa oqimga sirpanib ketmaydi."""
    try:
        import vazifa

        if not vazifa.ushlaydimi(msg):
            return None
    except Exception as e:
        log(f"XATO vazifa navbati (tekshiruv): {type(e).__name__}: {str(e)[:200]}")
        return None
    try:
        return vazifa.xabarni_ishlash(msg)
    except Exception as e:
        log(f"XATO vazifa navbati: {type(e).__name__}: {str(e)[:200]}")
        send_retry(f"⚠️ Navbatga yozib bo'lmadi ({type(e).__name__}) — qayta yuboring yoki "
                   "/vazifa matn bilan yozing.", attempts=2)
        return "vazifa-xato"


def handle_update(upd):
    if upd.get("callback_query"):
        return handle_callback(upd["callback_query"])
    msg = upd.get("message") or {}
    chat = (msg.get("chat") or {}).get("id")
    if chat is None:
        kinds = ", ".join(k for k in upd if k != "update_id") or "nomalum"
        log(f"skip: message emas ({kinds})")
        return "skip"
    # XAVFSIZLIK: faqat egasining chat'i to'liq funksiyaga ega. Begona chat —
    # faqat PM undiruv-push oqimi (onboarding /start pm_<slot>, ulangan PM'dan
    # forward); qolgani JAVOBSIZ, faqat log.
    if str(chat) != str(CHAT_ID):
        try:
            import pm_push

            r = pm_push.handle_incoming(chat, msg)
            if r:
                log(f"PM oqimi: {r} (chat_id={chat})")
                return r
        except Exception as e:
            log(f"XATO pm_push.handle_incoming: {type(e).__name__}: {str(e)[:150]}")
        text_preview = (msg.get("text") or msg.get("caption") or "")[:60]
        log(f"IGNORE: begona chat_id={chat} (matn: {text_preview!r})")
        return "ignored"
    # XAVFSIZLIK (audit P1-S2): egasining chat'ida ham YUBORUVCHI tekshiriladi — guruh
    # rejimida har bir a'zo buyruq bera olmasin (owner_ids()).
    if msg.get("sender_chat") or str((msg.get("from") or {}).get("id") or "") not in owner_ids():
        return _ruxsatsiz(msg, chat)
    if yordamchi_xabari(msg):
        log("yordamchi xabari — o'tkazildi (javobni yordamchi beradi)")
        return "yordamchi"
    if claude_xabari(msg):                  # matn log'ga yozilmaydi — u Mac'dagi Claude'niki
        log("claude ko'prik xabari — o'tkazildi (javobni Mac'dagi Claude beradi)")
        matn = (msg.get("text") or "").strip()
        if matn.startswith("/"):            # yangi vazifa: 👀 + «/vazifa» kutishi yopiladi
            _claude_korildi(msg)
            try:
                import vazifa

                vazifa.boshqa_buyruq(matn)
            except Exception as e:          # noqa: BLE001
                log(f"XATO vazifa kutishi: {type(e).__name__}: {str(e)[:120]}")
        return "claude-koprik"
    r = _vazifa_kutish(msg)
    if r:
        log(f"vazifa navbati: {r}")
        return r
    r = _wow_kunlik(msg)
    if r:
        log(f"WOW kunlik: {r}")
        return r
    if msg.get("voice") or msg.get("audio"):
        return handle_voice(msg)
    if msg.get("document") or msg.get("photo"):
        return handle_media(msg)
    text = (msg.get("text") or "").strip()
    if not text:
        send_retry("Faqat matn, rasm yoki ovozli xabar qabul qilaman.", attempts=2)
        return "non-text"
    # Kutilayotgan dizayn tasdig'i bo'lsa — «tasdiq»/«bekor» so'zlarini ushlaymiz
    p = design.load_pending()
    if p:
        r = apply_pending(p, text.lower().strip())
        if r:
            log(f"SAVOL ({chat}): {text[:60]!r} → {r}")
            return r
        design.save_pending(p)  # boshqa matn — pending qolsin
    log(f"SAVOL ({chat}): {text[:200]!r}")
    low = text.lower()
    if text.startswith("/"):                # B2.2: buyruqni chat arxiviga bir qator (best-effort)
        try:
            import chat_log

            chat_log.append_cmd(text.split()[0])
        except Exception:
            pass
        try:                                # «/vazifa» kutishi boshqa buyruqdan keyingi javobni olmasin
            import vazifa

            vazifa.boshqa_buyruq(text)
        except Exception as e:
            log(f"XATO vazifa kutishi: {type(e).__name__}: {str(e)[:120]}")
    if low.startswith("/help") or low.startswith("/start"):
        send_retry(help_matni(), attempts=2)
        return "help"
    if low.startswith("/yangi"):
        reset_history()
        send_retry("🧹 Suhbat konteksti tozalandi — yangi mavzudan boshlaymiz.", attempts=2)
        return "reset"
    if (low.split() or [""])[0].split("@")[0] == "/miya":   # ikkinchi miya: kun xulosasi (vault ko'zgusidan)
        try:
            import miya_buyruq

            send_retry(miya_buyruq.javob(text), attempts=2, is_html=True)
        except Exception as e:
            log(f"XATO /miya: {type(e).__name__}: {str(e)[:200]}")
            send_retry(f"⚠️ /miya xatosi: {type(e).__name__}", attempts=2)
        return "miya"
    if (low.split() or [""])[0].split("@")[0] == "/claude":   # faqat obuna — holat (nomlar, qiymatsiz)
        try:
            send_retry(analyze.obuna_matni(), attempts=2, is_html=True)
        except Exception as e:
            log(f"XATO /claude: {type(e).__name__}: {str(e)[:200]}")
            send_retry(f"⚠️ /claude xatosi: {type(e).__name__}", attempts=2)
        return "claude-holat"
    if text.startswith("/"):                # vazifa navbati: /vazifa /vazifalar (aniq so'z bo'yicha)
        try:
            import vazifa

            r = vazifa.buyruq(text, msg)
        except Exception as e:
            log(f"XATO vazifa.buyruq: {type(e).__name__}: {str(e)[:200]}")
            send_retry(f"⚠️ Vazifa buyrug'i xatosi: {type(e).__name__}", attempts=2)
            return "vazifa-xato"
        if r:
            return r
    if text.startswith("/"):                # kunlik reja: /kunlik /ertalab /kechqurun /dam /boshliq /kalit
        try:
            import wow_kunlik

            r = wow_kunlik.buyruq(text, msg)
        except Exception as e:
            log(f"XATO wow_kunlik.buyruq: {type(e).__name__}: {str(e)[:200]}")
            send_retry(f"⚠️ Kunlik buyruq xatosi: {type(e).__name__}", attempts=2)
            return "wow-xato"
        if r:
            return r
    if low.startswith("/hisobot"):
        do_hisobot()
        return "hisobot"
    if low.startswith("/audit"):
        do_audit()
        return "audit"
    if low.startswith("/test_undiruv"):
        do_test_undiruv()
        return "test-undiruv"
    if low.startswith("/approve_") or low.startswith("/reject_"):
        import pm_push

        cmd, slot = low.lstrip("/").split("_", 1)
        slot, *arg = slot.split() or [""]
        slot = slot.split("@")[0]
        cid = arg[0] if arg else None     # /approve_<slot> <chat_id> — bir nechta so'rov bo'lsa
        send_retry(pm_push.approve(slot, cid) if cmd == "approve" else pm_push.reject(slot, cid),
                   attempts=2)
        return f"pm-{cmd}"
    if low.startswith("/stt_status"):
        import stt

        send_retry(stt.status_text(), attempts=2)
        return "stt-status"
    if low.startswith("/ovoz"):
        import stt

        arg = low.split(None, 1)[1].strip() if len(low.split()) > 1 else ""
        if arg in ("on", "off"):
            stt.set_tts(arg == "on")
            send_retry(f"🔊 Javob ovozi: {'yoqildi ✅' if arg == 'on' else 'o‘chirildi'} "
                       "(ovozli savollar baribir qabul qilinadi).", attempts=2)
        else:
            ok, why = stt.stt_ready()
            send_retry(
                f"🎤 STT: {'tayyor ✅' if ok else 'sozlanmagan — ' + why}\n"
                f"🔊 Javob ovozi (TTS): {'on' if stt.tts_enabled() else 'off'}\n"
                "Boshqarish: /ovoz on · /ovoz off", attempts=2,
            )
        return "ovoz"
    if low.startswith("/pm_status"):
        import pm_push

        send_retry(pm_push.status_text(), attempts=2)
        return "pm-status"
    if low.startswith("/pm_set"):
        import pm_push

        parts = text.split()
        if len(parts) < 3:
            send_retry("Format: /pm_set <slot> <@username|+998...>\n"
                       "Slotlar: " + ", ".join(pm_push.slots_from_config()), attempts=2)
        else:
            send_retry(pm_push.set_contact(parts[1].lower(), parts[2]), attempts=2)
        return "pm-set"
    if low.startswith("/pm_push"):
        # qo'lda ishga tushirish: /pm_push dry | force | test (Saved Messages)
        import pm_push

        arg = low.split(None, 1)[1] if len(low.split()) > 1 else ""
        if "test" in arg:
            mid = send_status("🧪 Sinov: xabarlar Saved Messages'ingizga yuborilmoqda...")
            try:
                res = pm_push.test_to_saved()
            except Exception as e:
                res = f"Sinov ishlamadi: {type(e).__name__}: {str(e)[:150]}"
            delete_status(mid)
            send_retry(res, attempts=2)
            return "pm-push-test"
        status, summary = pm_push.run_daily(force="force" in arg or "dry" in arg,
                                            dry_run="dry" in arg)
        # "sent" holatida egaga PDF (yoki matn fallback) run_daily ichida ketdi
        if status == "skip":
            send_retry("Bugun allaqachon yuborilgan — qayta: /pm_push force", attempts=2)
        elif status == "no-tab":
            send_retry(summary, attempts=2)
        return "pm-push"
    if low.startswith("/ack"):
        arg = text[4:].strip()
        if not arg:
            entries = auditmod.load_acked()
            L = ["🤝 **Tan olingan muammolar:**"]
            if entries:
                for e in entries:
                    sc = f" [{e['sheet']}]" if e.get("sheet") else ""
                    nt = f" — {e['note']}" if e.get("note") else ""
                    L.append(f"• {e['key']}{sc} ({e.get('date', '?')}){nt}")
            else:
                L.append("(hozircha bo'sh)")
            L.append("\nQo'shish: /ack <kalit> [izoh]")
            L.append("Kalitlar: " + ", ".join(auditmod.KEY_LABELS))
            send_retry("\n".join(L), attempts=2)
            return "ack-list"
        p = arg.split(None, 1)
        key, note = p[0].strip().lower(), (p[1].strip() if len(p) > 1 else "")
        if key not in auditmod.KEY_LABELS:
            send_retry(
                f"Noma'lum kalit: {key}\nKalitlar: " + ", ".join(auditmod.KEY_LABELS),
                attempts=2,
            )
            return "ack-bad"
        if auditmod.add_ack(key, note):
            log(f"/ack qo'shildi: {key} ({note!r})")
            send_retry(
                f"✅ Tan olindi: {auditmod.KEY_LABELS[key]} ({key}). Endi hisobotlarda "
                f"qisqa qatorda ko'rinadi, kritik sifatida takrorlanmaydi.",
                attempts=2,
            )
        else:
            send_retry(f"«{key}» allaqachon tan olingan.", attempts=2)
        return "ack-add"
    if low.startswith("/dizayn"):
        arg = text[len("/dizayn"):].strip()
        # Dizayn-tizim temasi: /dizayn tema material | /dizayn tema prime
        if arg.lower().startswith("tema"):
            import render_pdf

            parts = arg.split()
            mode = parts[1].lower() if len(parts) > 1 else ""
            if render_pdf.set_design_mode(mode):
                nm = render_pdf.DESIGN_TOKENS[mode]["name"]
                send_retry(
                    f"🎨 Dizayn-tizim: **{nm}** tanlandi — keyingi BARCHA PDF'lar "
                    "(kunlik, undiruv, Q&A) shu temada chiqadi.", attempts=2,
                )
            else:
                cur = render_pdf.design_mode()
                send_retry(
                    f"Joriy tema: {render_pdf.DESIGN_TOKENS[cur]['name']}.\n"
                    "Variantlar: /dizayn tema material · /dizayn tema prime", attempts=2,
                )
            return "design-mode"
        return do_dizayn(arg)
    if low.startswith("/dashboard"):
        import dashboard_writer as dw

        url = dw.dashboard_url()
        if url:
            send_retry(f"📊 Dashboard: {url}\nOxirgi yangilanish: {dw.last_updated()}", attempts=2)
        else:
            send_retry("Dashboard hali ulanmagan — dashboard_id config.local.yaml yoki "
                       "CONFIG_LOCAL_B64 da bo'lishi kerak.", attempts=2)
        return "dashboard"
    if low.startswith("/bilim_stat"):
        try:
            import kb as kbmod

            s = kbmod.stats()
        except Exception as e:
            send_retry(f"⚠️ Bilim bazasi statistikasi olinmadi: {sendmod.esc(str(e)[:160])}",
                       attempts=2, is_html=True)
            return "kb-stat-err"
        by = ", ".join(f"{sendmod.esc(k)}: {v}" for k, v in (s["by_source"] or {}).items()) or "—"
        li = s.get("last_ingest")
        li_txt = (f"{sendmod.code(li['origin'])} ({sendmod.esc(li['status'])}, "
                  f"{sendmod.esc(li['ts'])})" if li else "—")
        send_retry(
            "📚 <b>Bilim bazasi</b>\n"
            f"• Hujjatlar: {s['docs']} ta (arxivda {s['docs_archived']})\n"
            f"• Bo'laklar: {s['chunks']} ta\n"
            f"• Hajm: {s['bytes_db'] / (1024 * 1024):.1f} MB\n"
            f"• Manba kesimi: {by}\n"
            f"• Oxirgi ingest: {li_txt}",
            attempts=2, is_html=True,
        )
        return "kb-stat"
    if low.startswith("/bilim"):
        arg = text[len("/bilim"):].strip()
        try:
            import kb as kbmod

            if arg:
                res = kbmod.search(arg, k=5, use_rerank=True)
                if not res:
                    send_retry(f"«{sendmod.esc(arg)}» bo'yicha bazada mos ma'lumot topilmadi.",
                               attempts=2, is_html=True)
                    return "kb-search-empty"
                L = [f"🔎 <b>«{sendmod.esc(arg)}»</b> — {len(res)} natija:"]
                for r in res:
                    snip = " ".join((r["text"] or "").split())[:180]
                    head = f" › {sendmod.esc(r['heading'])}" if r.get("heading") else ""
                    L.append(f"\n{sendmod.code(r['title'])}{head}\n{sendmod.esc(snip)}…")
                send_retry("\n".join(L), attempts=2, is_html=True)
                return "kb-search"
            docs = kbmod.list_docs(limit=20)
            if not docs:
                send_retry("📚 Bilim bazasi bo'sh. Hujjat yuboring yoki /eslab_qol <matn>.", attempts=2)
                return "kb-empty"
            L = ["📚 <b>Oxirgi hujjatlar:</b>"]
            for d in docs:
                tg = ", ".join(d["tags"][:4]) if d["tags"] else "—"
                L.append(f"• #{d['id']} · {sendmod.code(d['title'])} · "
                         f"[{sendmod.esc(tg)}] · {d['created_at'][:10]}")
            # is_html blok — literal < > ESCAPE shart (Telegram «/buyruq <param>» yordam
            # matnini noma'lum teg deb rad etadi → butun xabar ketmaydi). Qoida:
            # bilim/Telegram-HTML-avtolink.md
            L.append("\nQidirish: /bilim &lt;so'rov&gt; · O'chirish: /unut &lt;id&gt; · "
                     "Statistika: /bilim_stat")
            send_retry("\n".join(L), attempts=2, is_html=True)
            return "kb-list"
        except Exception as e:
            log(f"/bilim xato: {e}")
            send_retry(f"⚠️ Bilim bazasi bilan ishlashda xato: {sendmod.esc(str(e)[:160])}",
                       attempts=2, is_html=True)
            return "kb-err"
    if low.startswith("/unut"):
        arg = text[len("/unut"):].strip()
        if not arg:
            send_retry("Foydalanish: /unut <id | nom>. Ro'yxat: /bilim", attempts=2)
            return "kb-unut-usage"
        try:
            import kb as kbmod

            res = kbmod.archive(arg)
        except Exception as e:
            send_retry(f"⚠️ O'chirishda xato: {sendmod.esc(str(e)[:160])}", attempts=2, is_html=True)
            return "kb-unut-err"
        st = res.get("status")
        if st == "ok":
            send_retry(
                f"🗑 «{sendmod.code(res['title'])}» (#{res['id']}) arxivlandi — bazadan "
                "yashirildi (qaytarish mumkin).", attempts=2, is_html=True,
            )
        elif st == "ambiguous":
            lines = ["Bir nechta hujjat mos keldi — aniq ID bilan qayta yuboring "
                     "(masalan /unut 7):"]
            for c in res["candidates"]:
                lines.append(f"• #{c['id']} · {sendmod.code(c['title'])}")
            send_retry("\n".join(lines), attempts=2, is_html=True)
        else:
            send_retry(f"«{sendmod.esc(arg)}» topilmadi. Ro'yxat: /bilim", attempts=2, is_html=True)
        return "kb-unut"
    if low.startswith("/eslab_qol"):
        arg = text[len("/eslab_qol"):].strip()
        if len(arg) < 10:
            send_retry(
                "Foydalanish: /eslab_qol <matn> — botga eslab qolish uchun matn "
                "(kamida 10 belgi). Fayl uchun to'g'ridan-to'g'ri hujjat yuboring.",
                attempts=2,
            )
            return "kb-remember-usage"
        mid = send_status("💾 Bazaga saqlanyapti...")
        try:
            import kb as kbmod

            title0 = arg.split("\n", 1)[0][:60]
            r = kbmod.ingest_text(arg, source="telegram", origin=f"eslatma: {title0}",
                                  content_key=True)
        except Exception as e:
            log(f"/eslab_qol xato: {e}")
            m = f"⚠️ Saqlanmadi: {sendmod.esc(str(e)[:160])}"
            if not edit_status(mid, m, html=True):
                send_retry(m, attempts=2, is_html=True)
            return "kb-remember-err"
        if r["status"] == "unchanged":
            m = "ℹ️ Bu allaqachon bazada bor edi."
        elif r["status"] == "restored":
            m = f"✅ Qayta tikladim — «{sendmod.code(r['title'])}» (avval unutilgan edi)."
        else:
            tags = ", ".join(r.get("tags") or []) or "—"
            m = (f"✅ Eslab qoldim — «{sendmod.code(r['title'])}» "
                 f"({r['n_chunks']} bo'lak · teglar: {sendmod.esc(tags)})")
            if r.get("warn"):
                m += f"\n⚠️ {sendmod.esc(r['warn'])}"
        if not edit_status(mid, m, html=True):
            send_retry(m, attempts=2, is_html=True)
        return "kb-remember"
    if low.startswith("/kb_tozala"):
        ijro = text[len("/kb_tozala"):].strip().lower() == "ha"
        try:
            import vault_sync

            r = vault_sync.purge_archived(dry_run=not ijro)
        except Exception as e:
            log(f"/kb_tozala xato: {e}")
            send_retry(f"⚠️ Bilim bazasini tozalashda xato: {sendmod.esc(str(e)[:160])}",
                       attempts=2, is_html=True)
            return "kb-tozala-err"
        if r.get("status") == "busy":
            send_retry("⏳ Vault sinxroni hozir ishlayapti — 1–2 daqiqadan keyin qayta yuboring.",
                       attempts=2)
            return "kb-tozala-busy"
        send_retry(_kb_tozala_matni(r), attempts=2, is_html=True)
        return "kb-tozala"
    if low.startswith("/vault_stat"):
        try:
            import vault_sync

            s = vault_sync.stat()
        except Exception as e:
            send_retry(f"⚠️ Vault statistikasi olinmadi: {sendmod.esc(str(e)[:160])}",
                       attempts=2, is_html=True)
            return "vault-stat-err"
        c = s.get("counts") or {}
        skips = ", ".join(sendmod.code(d) for d in (s.get("skipped_dirs") or [])) or "—"
        lines = [
            "🧠 <b>Vault sinxron holati</b>",
            f"• Hujjatlar (vault): {s.get('vault_docs')} ta",
            f"• Bo'laklar: {s.get('chunks')} ta",
            f"• Oxirgi muvaffaqiyatli sinxron: {sendmod.esc(s.get('last_success_ts') or '—')}",
            f"• O'tkazib yuborilgan (.kbignore): {skips}",
        ]
        if c:
            lines.append(
                f"• Oxirgi yugurish: +{c.get('ingested', 0)} yangi · "
                f"{c.get('unchanged', 0)} o'zgarmagan · {c.get('archived', 0)} arxiv · "
                f"{c.get('errors', 0)} xato"
            )
        if s.get("last_error"):
            lines.append(f"⚠️ Oxirgi xato: {sendmod.code(str(s['last_error'])[:160])}")
        try:                                    # B2.2: chat push holati (jim yiqilishni ko'rsatadi)
            import push_chat

            cs = push_chat.stat()
            lines.append(
                "• Chat push (oxirgi muvaffaqiyat): "
                f"{sendmod.esc(cs.get('last_success_ts') or '—')}"
                + (f" · {cs['fail_streak']} ketma-ket xato" if cs.get("fail_streak") else "")
            )
            if cs.get("last_error"):
                lines.append(f"⚠️ Chat push xatosi: {sendmod.code(str(cs['last_error'])[:160])}")
        except Exception:
            pass
        send_retry("\n".join(lines), attempts=2, is_html=True)
        return "vault-stat"
    if low.startswith("/vault_sync"):
        mid = send_status("🔄 Vault sinxron boshlandi...")

        def _vault_job(mid=mid):
            try:
                import vault_sync

                res = vault_sync.run()
            except Exception as e:
                res = {"status": "error", "error": str(e)[:200]}
            status = res.get("status")
            if status == "ok":
                c = res.get("counts") or {}
                m = (f"✅ Vault sinxron tugadi: +{c.get('ingested', 0)} yangi · "
                     f"{c.get('unchanged', 0)} o'zgarmagan · {c.get('archived', 0)} arxiv"
                     + (f" · {c.get('errors', 0)} xato" if c.get("errors") else ""))
            elif status == "busy":
                m = "⏳ Vault sinxron allaqachon ketyapti — biroz kuting."
            elif status == "unconfigured":
                m = ("⚠️ .kbignore hali sozlanmagan (__UNCONFIGURED__ qatori turibdi) — "
                     "sinxron o'chiq. Maxfiy papkalarni qo'shib, o'sha qatorni o'chiring.")
            elif status == "no_kbignore":
                m = "⚠️ Repo ildizida .kbignore yo'q — sinxron o'tkazildi (himoya)."
            elif status == "disabled":
                m = "ℹ️ Vault sinxron o'chiq (VAULT_REPO / GH_TOKEN_VAULT env berilmagan)."
            else:
                m = f"⚠️ Vault sinxron xatosi: {sendmod.code(str(res.get('error', ''))[:200])}"
            if not edit_status(mid, m, html=True):
                send_retry(m, attempts=2, is_html=True)

        threading.Thread(target=_vault_job, daemon=True).start()
        return "vault-sync"
    if text.startswith("/"):
        send_retry("Bunday buyruq yo'q. " + help_matni(), attempts=2)
        return "unknown-cmd"
    do_question(text)
    return "answered"


def main():
    init_env()
    log(f"listener boshlandi (chat_id={CHAT_ID}, poll={POLL_TIMEOUT}s)")
    recover_inflight()
    last = load_last()
    if last is None:
        last = drop_backlog()
    while True:
        try:
            r = api(
                "getUpdates",
                # callback_query — kunlik jadval tugmalari (✅/❌/⏭/🏖). Ro'yxat aniq
                # berilmasa Telegram oldingi sozlamani ishlatadi — tugmalar jim yo'qolmasin.
                {"offset": last + 1, "timeout": POLL_TIMEOUT,
                 "allowed_updates": ["message", "callback_query"]},
                timeout=POLL_TIMEOUT + 15,
            )
            if r.status_code == 409:
                log("409 conflict: boshqa getUpdates iste'molchisi bor — 15s")
                time.sleep(15)
                continue
            if r.status_code != 200:
                log(f"getUpdates HTTP {r.status_code}: {r.text[:200]} — 10s kutaman")
                time.sleep(10)
                continue
            touch_heartbeat()          # listener tirik — kunlik hisobot shuni o'qiydi
            for upd in r.json().get("result", []):
                # Avval offset saqlanadi — xabar hech qachon ikki marta ishlanmaydi.
                # Inflight fayli esa restart/kill'da uzilgan xabarni tiklash uchun.
                last = upd["update_id"]
                save_last(last)
                _write_inflight(upd)
                try:
                    handle_with_watchdog(upd)
                finally:
                    # Osilgan xabar ham tozalanadi: aks holda recover_inflight
                    # uni restart'da qayta ishlaydi va yana o'sha yerda osiladi.
                    _clear_inflight()
        except requests.RequestException as e:
            log(f"tarmoq xatosi: {type(e).__name__}: {str(e)[:150]} — 10s kutaman")
            time.sleep(10)


if __name__ == "__main__":
    main()
