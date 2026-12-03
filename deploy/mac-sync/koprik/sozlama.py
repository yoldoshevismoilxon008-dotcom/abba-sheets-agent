"""Ko'prik sozlamalari: yo'llar, .env o'qish (qiymatlar hech qachon log qilinmaydi), sozlama.json, log.

Kalitlar ikki fayldan, ALOHIDA lug'atga o'qiladi (birlashtirilmaydi): ~/abba-sheets-agent/.env da
TG_API_ID/TG_API_HASH bo'sh turadi — birlashtirilsa haqiqiy qiymatni yopib qo'yardi.
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  ← ~/abba-sheets-agent/.env (WALL-E boti, egasining chati)
    TG_API_ID, TG_API_HASH                ← ~/.abba-tg-audit/.env    (Telethon ilova juftligi)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

LABEL = "com.abba.koprik"
# Telegram'ga kirish yo'li (o'rnatuvchi yaratadi). Mac'ning Terminal ilovasida ochiladi: Claude ilovasining
# terminal paneli yashirin parol so'rovini qabul qilmaydi (30.11)
KIRISH = "open ~/.abba-koprik/kirish.command"

STANDART = {
    "claude": "/opt/homebrew/bin/claude",
    # Shu papkalarni Claude ruxsat so'ramasdan O'QIYDI (--add-dir); qolgan joyni o'qish — karta orqali.
    # Yozish/tahrir HAR JOYDA karta orqali (ko'rik 28.11: ruxsatsiz tahrir launchd skriptlari va miya
    # orqali kartasiz kod bajarilishiga yo'l ochardi). Ko'p tahrirli ish uchun kartaga «ha hammasi».
    # Shaxsiy papka nomlari repo'ga yozilmaydi — qo'shimchasi ~/.abba-koprik/sozlama.json da.
    "oqish": ["~/Projects", "~/abba-sheets-agent", "~/claude-brain"],
    "max_turns": 120,
    "byudjet_usd": 30,          # bitta yurishning taxminiy narxi chegarasi (obunada pul yechilmaydi —
                                # cheksiz aylanib qolishdan himoya; tugasa «davom et» reply qilinadi)
    "ish_daq": 120,             # bitta yurish (uyg'oq vaqt) chegarasi
    "ruxsat_daq": 30,           # ruxsat kartasiga javob kutish
    "eski_soat": 12,            # Mac uxlab qolganda: shundan eski «/c» bajarilmaydi (egasi so'raladi)
    "model": "",
    "effort": "",
}

_TOKEN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_SIR = re.compile(
    r"\d{5,}:[A-Za-z0-9_-]{30,}"                     # Telegram bot token
    r"|sk-ant-[A-Za-z0-9_-]{10,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,}"   # Anthropic / OpenAI
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"     # GitHub
    r"|AIza[0-9A-Za-z_-]{35}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"  # JWT (Railway, OAuth)
    r"|\b[0-9a-f]{32}\b")                            # api_hash va shunga o'xshash
_QATOR = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def redakt(s, sirlar=()):
    """Log va chiquvchi xabardagi token, kalit, api_hash ko'rinishlarini (va aniq qiymatlarni) yashiradi."""
    t = str(s)
    for x in sirlar:
        if x and len(str(x)) >= 8:
            t = t.replace(str(x), "[sir]")
    return _SIR.sub("[sir]", t)


def env_oqi(yol):
    """KEY=VALUE fayli → dict (izoh, export, qo'shtirnoq qo'llanadi). Fayl yo'q bo'lsa — {}."""
    d = {}
    try:
        matn = Path(yol).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return d
    for qator in matn.splitlines():
        if not qator.strip() or qator.lstrip().startswith("#"):
            continue
        m = _QATOR.match(qator)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        else:
            v = re.sub(r"\s+#.*$", "", v).strip()
        d[k] = v
    return d


def _turi_togri(std, v):
    if isinstance(v, bool) or isinstance(std, bool):
        return isinstance(v, bool) and isinstance(std, bool)
    if isinstance(std, (int, float)):
        return isinstance(v, (int, float)) and v > 0
    return isinstance(v, type(std))


class Sozlama:
    """Barcha yo'llar bitta joyda (testlar vaqtinchalik papka beradi)."""

    def __init__(self, dir=None, uy=None, agent_env=None, tg_env=None):
        self.uy = Path(uy or os.path.expanduser("~"))
        self.dir = Path(dir or os.environ.get("KOPRIK_DIR") or (self.uy / ".abba-koprik"))
        self.agent_env = Path(agent_env or (self.uy / "abba-sheets-agent" / ".env"))
        self.tg_env = Path(tg_env or (self.uy / ".abba-tg-audit" / ".env"))
        self.holat_fayl = self.dir / "state" / "holat.json"
        self.qulf_fayl = self.dir / "state" / "koprik.lock"
        self.pochta = self.dir / "state" / "ruxsat"
        self.run_dir = self.dir / "state" / "run"
        self.javoblar = self.dir / "javoblar"
        self.ish = self.dir / "ish"                    # claude'ning cwd'i (bo'sh; o'qish — --add-dir)
        self.log_fayl = self.dir / "koprik.log"
        self.sessiya = self.dir / "koprik"             # Telethon «.session» ni o'zi qo'shadi
        self.sozlama_fayl = self.dir / "sozlama.json"
        self.q = dict(STANDART)
        self.ogohlar = []
        self._yukla()

    def _yukla(self):
        try:
            d = json.loads(self.sozlama_fayl.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self.ogohlar.append(f"sozlama.json o'qilmadi ({type(e).__name__}) — standart qiymatlar")
            return
        if not isinstance(d, dict):
            self.ogohlar.append("sozlama.json lug'at emas — standart qiymatlar")
            return
        for k, v in d.items():
            if k not in STANDART:
                self.ogohlar.append(f"sozlama.json: noma'lum kalit {k!r} — e'tiborsiz")
                continue
            if not _turi_togri(STANDART[k], v):
                self.ogohlar.append(f"sozlama.json: {k!r} turi noto'g'ri — standart qiymat")
                continue
            if k == "oqish" and not all(isinstance(x, str) and x.strip() for x in v):
                self.ogohlar.append("sozlama.json: 'oqish' — faqat yo'llar ro'yxati")
                continue
            self.q[k] = v

    # ---- qiymatlar
    def __getitem__(self, k):
        return self.q[k]

    @property
    def sessiya_fayl(self):
        return self.sessiya.with_name(self.sessiya.name + ".session")

    def kalitlar(self):
        """Qiymatlar faqat xotirada; log va xabarga hech qachon chiqmaydi."""
        a, t = env_oqi(self.agent_env), env_oqi(self.tg_env)
        return {"token": a.get("TELEGRAM_BOT_TOKEN", ""), "chat": a.get("TELEGRAM_CHAT_ID", ""),
                "api_id": t.get("TG_API_ID", ""), "api_hash": t.get("TG_API_HASH", "")}

    def kalit_xatolari(self, k=None):
        """Faqat NOMLAR va sabab — qiymatsiz."""
        k = k or self.kalitlar()
        x = []
        if not _TOKEN.match(k["token"] or ""):
            x.append(f"TELEGRAM_BOT_TOKEN ({self.agent_env}) yo'q yoki noto'g'ri ko'rinishda")
        if not re.fullmatch(r"[1-9]\d{4,14}", k["chat"] or ""):
            x.append(f"TELEGRAM_CHAT_ID ({self.agent_env}) egasining shaxsiy chati (musbat son) emas")
        if not re.fullmatch(r"\d{3,12}", k["api_id"] or ""):
            x.append(f"TG_API_ID ({self.tg_env}) yo'q")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", k["api_hash"] or ""):
            x.append(f"TG_API_HASH ({self.tg_env}) yo'q yoki noto'g'ri ko'rinishda")
        return x

    def papkalar(self):
        for p in (self.dir, self.dir / "state", self.pochta, self.run_dir, self.javoblar, self.ish):
            p.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass


def yoz_atom(yol, matn, rejim=0o600):
    """Atomik yozish (tmp + fsync + replace), 0600."""
    yol = Path(yol)
    tmp = yol.with_name(f".{yol.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, rejim)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(matn)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, yol)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


_LOG_MAX = 2 * 1024 * 1024


def log(sz, xabar):
    """~/.abba-koprik/koprik.log (2 MB dan oshsa .1 ga suriladi). Vazifa matni yozilmaydi."""
    qator = f"[{time.strftime('%F %T')}] {redakt(xabar)}"
    if sys.stdout is not None and sys.stdout.isatty():     # launchd'da launchd.log'ga takrorlanmasin
        print(qator, flush=True)
    try:
        if sz.log_fayl.exists() and sz.log_fayl.stat().st_size > _LOG_MAX:
            os.replace(sz.log_fayl, sz.log_fayl.with_name(sz.log_fayl.name + ".1"))
        fd = os.open(sz.log_fayl, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(qator + "\n")
    except OSError:
        pass
