"""Ko'prik qoidalari — sof funksiyalar: tarmoq, disk va Telethon yo'q (testlar shu yerni tekshiradi).

Python 3.9 (/usr/bin/python3) — faqat stdlib.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
import urllib.parse

from .sozlama import _SIR

# ------------------------------------------------------------------ Railway bilan BIR XIL qoida
# bot_listener.claude_xabari bilan harfma-harf bir xil (tests/test_koprik.py parity testi; o'rnatuvchi
# ham origin/main bilan solishtiradi). Ikkisi farqlansa: yo ikkalasi jim qoladi (xabar yo'qoladi), yo
# ikkalasi javob beradi. Teg faqat reply qilingan xabarning BOSHIDA (ko'prik kartalari teg bilan
# boshlanadi; bot boshqa joyda uchinchi shaxs matnini ko'rsatadi). Forward (egasining xabari ham, reply
# qilingan xabar ham) — ko'prikniki emas: matnni begona odam yozgan bo'lishi mumkin.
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


# ------------------------------------------------------------------ xabar turi

_C_TEG = re.compile(r"🤖C(\d+)")
_R_TEG = re.compile(r"🔐R(\d+)")


def turi(msg):
    """Ko'prik xabarining turi (claude_xabari bilan bir xil chegaralar):

    ("yangi", vazifa)      — «/c <vazifa>» (reply bo'lsa ham — «/c» doim yangi suhbat)
    ("ruxsat", k, matn)    — 🔐R<k> kartasiga reply
    ("davom", n, matn)     — 🤖C<n> kartasiga reply
    None                   — ko'prikniki emas
    """
    if not claude_xabari(msg):
        return None
    matn = (msg.get("text") or "").strip()
    bosh = matn.split()[0]
    if bosh.lower().split("@")[0] == "/c":
        return ("yangi", matn[len(bosh):].strip())
    rep = msg.get("reply_to_message") or {}
    rmatn = (rep.get("text") or rep.get("caption") or "").lstrip()
    m = _R_TEG.match(rmatn)
    if m:
        return ("ruxsat", int(m.group(1)), matn)
    m = _C_TEG.match(rmatn)
    if m:
        return ("davom", int(m.group(1)), matn)
    return None


def ruxsat_sarlavha(k, nonce):
    """Ruxsat kartasining boshi: «🔐R7·a1b2c3». Nonce egasi ko'rgan kartani soxta «🔐R7…» matndan
    (masalan Railway LLM javobi yoki uzatilgan xabar) ajratadi."""
    return f"🔐R{int(k)}·{nonce}"


def ilovami(rmatn):
    """Reply qilingan xabar — ruxsat kartasining hujjat ilovasi (karta emas)."""
    birinchi = str(rmatn or "").lstrip().split("\n", 1)[0]
    return "📎" in birinchi


# Claude yoki egasi matnidagi HAR BIR 🤖/🔐/🔖 dan keyin ko'rinmas U+200B qo'yiladi: «🔐**R5**» kabi
# markdown ham md_html'dan keyin jonli tegga aylanmasin (Railway, Abba yordamchi va ko'prik teglarni
# matndan qidiradi). Kartaning o'z sarlavhasi bunga kirmaydi — u alohida qo'shiladi.
_TEG_HAR = re.compile("(🤖|🔐|🔖)(?!​)")


def zararsiz(s):
    """«🤖C12» → «🤖​C12» (ko'rinishi bir xil, lekin hech bir servis tegi emas). Idempotent."""
    return _TEG_HAR.sub(lambda m: m.group(1) + "​", str(s or ""))


# ------------------------------------------------------------------ ruxsat javobi va to'xtatish

_APOSTROF = str.maketrans({"ʻ": "'", "ʼ": "'", "’": "'", "‘": "'", "`": "'", "´": "'"})
HA = frozenset({
    "ha", "xa", "haa", "ok", "okay", "ок", "окей", "yes", "y", "+", "✅", "👍", "👌", "mayli",
    "xo'p", "xop", "bo'pti", "bopti", "roziman", "ruxsat", "tasdiq", "tasdiqlayman", "bajar",
    "bajaring", "da", "да", "ха", "ҳа", "hа",
})
HAMMASI = frozenset({"hammasi", "hammasiga", "hammasini", "barchasi", "barchasiga", "all",
                     "хаммаси", "ҳаммаси", "ha-hammasi"})
# Tasdiq so'zi bilan birga kelsa ham ma'noni o'zgartirmaydigan so'zlar («ha, davom et», «ok, bajar»).
# «lekin», «faqat», «-siz», bayroqlar va h.k. bu yerda YO'Q — ular shart (shartli → rad + matn Claude'ga).
NEYTRAL = frozenset({"davom", "et", "eting", "qil", "qiling", "qilaver", "bajar", "bajaring",
                     "bajaraver", "ber", "bering", "yaxshi", "albatta", "bo'ladi", "boladi",
                     "to'g'ri", "togri", "mumkin", "kerak", "rahmat"})
# Faqat BIRINCHI so'z bo'lsa rad («-», «n», «no»): matn ichida ular boshqa ma'noda keladi
# («ha - hammasi», «yes, no problem») — u holda javob noaniq, karta kutishda qoladi.
YOQ = frozenset({
    "yo'q", "yoq", "yo'k", "yok", "yo'qq", "no", "n", "-", "❌", "👎", "🚫", "bekor", "rad",
    "kerakmas", "stop", "нет", "йўқ", "йук", "йўк", "йок", "йуқ",
})
# ISTALGAN joyda kelsa — hech qachon ruxsat emas («ruxsat bermayman», «ok emas»)
INKOR = frozenset({"yo'q", "yoq", "yo'k", "yok", "yo'qq", "нет", "йўқ", "йук", "йўк", "йок", "йуқ",
                   "emas", "bermayman", "bermang", "berma", "mumkinmas", "kerakmas", "not", "не",
                   "qilma", "qilmang", "to'xta", "to'xtat", "toxta", "toxtat", "❌", "👎", "🚫"})
TOXTAT = frozenset({
    "to'xtat", "toxtat", "to'xta", "toxta", "stop", "bekor", "cancel", "стоп", "тўхтат", "тухтат",
})
_SOZ = re.compile(r"[\w'+\-]+|[✅👍👌❌👎🚫]", re.U)


def ruxsat_javobi(matn):
    """Ruxsat kartasiga reply → (qaror, matn):

    ("ha", "")              — faqat tasdiq so'zlari («ha», «ok», «👍», «ha mayli»)
    ("ha-hammasi", "")      — tasdiq + «hammasi»: shu vazifadagi o'xshash so'rovlar ham
    ("yo'q", sabab)         — rad (birinchi so'z yoki istalgan joyda aniq inkor: «ruxsat bermayman»)
    ("shartli", to'liq)     — «ha, lekin --force siz»: RAD qilinadi, matn Claude'ga beriladi —
                              u shartga moslab qayta so'raydi (shartsiz bajarilib ketmasin)
    (None, "")              — tushunarsiz (karta kutishda qoladi)
    """
    asl = str(matn or "").strip()
    sozlar = _SOZ.findall(asl.translate(_APOSTROF).lower())
    if not sozlar:
        return None, ""
    if sozlar[0] in YOQ:
        m = re.match(r"^\s*\S+[\s,.;:!?]*(.*)$", asl, re.S)
        return "yo'q", (m.group(1).strip() if m else "")
    if any(s in INKOR for s in sozlar):
        return "yo'q", asl
    if any(s in YOQ for s in sozlar):
        return None, ""                     # «ha - hammasi», «yes, no problem» — aniqlashtirilsin
    tasdiq = [s for s in sozlar if s in HA or s in HAMMASI]
    if tasdiq and all(s in HA or s in HAMMASI or s in NEYTRAL for s in sozlar):
        return ("ha-hammasi" if any(s in HAMMASI for s in sozlar) else "ha"), ""
    if tasdiq:
        return "shartli", asl
    return None, ""


def toxtatmi(matn):
    """Suhbat kartasiga «to'xtat» / «stop» (faqat shu so'zning o'zi) — ishlayotgan vazifani to'xtatish."""
    t = str(matn or "").strip().translate(_APOSTROF).lower().strip(" .!")
    return t in TOXTAT


# ------------------------------------------------------------------ havolalar

_URL = re.compile(r"https?://[^\s<>\"'«»]+", re.I)


def url_host(u):
    """Havolaning hosti (kichik harfda) yoki None — agar havola aldovchi bo'lishi mumkin bo'lsa.
    Claude Code WebFetch'i WHATWG `new URL` ishlatadi: «https://evil\\@sayt/» da host — evil. Bunday
    farq bo'lmasligi uchun «\\», bo'shliq, boshqaruv/ASCII bo'lmagan belgi, userinfo («@») va «%» li
    authority bo'lsa — None (avtomatik ruxsat yo'q, karta so'raladi)."""
    s = str(u or "")
    if not s or not s.isascii() or any(c in s for c in "\\ \t\r\n") or any(ord(c) < 33 or ord(c) == 127 for c in s):
        return None
    try:
        sp = urllib.parse.urlsplit(s)
        host = sp.hostname
        _ = sp.port
    except ValueError:
        return None
    if sp.scheme.lower() not in ("http", "https") or not sp.netloc or "@" in sp.netloc or "%" in sp.netloc:
        return None
    return host.lower().rstrip(".") if host else None


def domen(u):
    return url_host(u) or ""


def url_kalit(u):
    """Solishtirish uchun: «scheme://host[:port]yo'l?so'rov», oxiridagi «/» siz. Aldovchi havola → None."""
    if url_host(u) is None:
        return None
    sp = urllib.parse.urlsplit(str(u).strip())
    netloc = sp.netloc.lower()
    return urllib.parse.urlunsplit((sp.scheme.lower(), netloc, sp.path, sp.query, "")).rstrip("/")


def urllar(matn):
    """Egasi matnidagi (xavfsiz) havolalar, oxiridagi tinish belgisiz — ularni ochish so'ralmaydi."""
    natija = []
    for u in _URL.findall(str(matn or "")):
        u = u.rstrip(".,;:!?)]}")
        if url_kalit(u) is not None:
            natija.append(u)
    return natija


# ------------------------------------------------------------------ Telegram uchun matn

TG_CHEGARA = 4096
BOLAK = 3300            # bo'lak (UTF-16 birlikda): sarlavha va izoh bilan ko'rinadigan uzunlik 4096 dan oshmaydi
_FENS = re.compile(r"^```")


def u16(s):
    """Telegram uzunlikni UTF-16 birliklarida sanaydi (emoji — 2)."""
    return len(str(s).encode("utf-16-le")) // 2


def u16_indeks(s, n):
    """s[:i] ning UTF-16 uzunligi n dan oshmaydigan eng katta i."""
    birlik = 0
    for i, ch in enumerate(s):
        birlik += 2 if ord(ch) > 0xFFFF else 1
        if birlik > n:
            return i
    return len(s)


def u16_kes(s, n, belgi="…"):
    s = str(s)
    if u16(s) <= n:
        return s
    return s[:u16_indeks(s, max(0, n - u16(belgi)))] + belgi


def korinadigan(html_matn):
    """Telegram sanaydigan uzunlik: teglarsiz, entity'lar ochilgan, UTF-16 birliklarda."""
    return u16(html.unescape(re.sub(r"<[^>]+>", "", str(html_matn or ""))))


def _kesish_joyi(s, hajm):
    chegara = u16_indeks(s, hajm)
    for ajrat in ("\n\n", "\n", " "):
        i = s.rfind(ajrat, 0, chegara)
        if i >= chegara // 2:
            return i, len(ajrat)
    return max(1, chegara), 0


def bolaklar(matn, hajm=BOLAK):
    """Uzun matn → Telegram xabarlari (hajm — UTF-16 birlikda). Avval bo'sh qator, keyin qator, keyin
    so'z chegarasida bo'linadi. ``` kod bloki bo'lak chegarasida yopilib, keyingi bo'lakda qayta ochiladi."""
    s = str(matn or "").strip("\n")
    if not s.strip():
        return []
    xom = []
    while u16(s) > hajm:
        i, uz = _kesish_joyi(s, hajm)
        xom.append(s[:i].rstrip())
        s = s[i + uz:]
        s = s.lstrip("\n")
    if s.strip():
        xom.append(s.rstrip())
    natija, ochiq = [], None
    for b in xom:
        if ochiq is not None:
            b = ochiq + "\n" + b
        holat = None
        for qator in b.split("\n"):
            if _FENS.match(qator):
                holat = None if holat is not None else qator.strip()
        if holat is not None:
            b += "\n```"
        ochiq = holat
        natija.append(b)
    return [b for b in natija if b.strip()]


def _qator_html(t):
    """Kod blokidan tashqari qism: escape + `kod`, **qalin**, # sarlavha, [matn](https://…), - ro'yxat."""
    kodlar = []

    def _kod(m):
        kodlar.append("<code>" + html.escape(m.group(1), quote=False) + "</code>")
        return f"\x00{len(kodlar) - 1}\x00"

    t = re.sub(r"`([^`\n]+)`", _kod, t.replace("\x00", ""))
    t = html.escape(t, quote=False)
    t = re.sub(r"^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$",
               lambda m: "<b>" + m.group(1).replace("**", "") + "</b>", t, flags=re.M)
    t = re.sub(r"\*\*(?=\S)([^\n]+?)(?<=\S)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)\"<>]+)\)", r'<a href="\2">\1</a>', t)
    t = re.sub(r"^([ \t]*)[-*][ \t]+", r"\1• ", t, flags=re.M)
    return re.sub("\x00(\\d+)\x00", lambda m: kodlar[int(m.group(1))], t)


_BLOK = re.compile(r"^```[^\n]*\n(.*?)^```[ \t]*$", re.M | re.S)


def md_html(s):
    """Claude markdown'ining Telegram HTML'iga xavfsiz kichik qismi. Qolgani escape qilinadi; yopilmagan
    ``` oddiy matn bo'lib qoladi. Telegram HTML'ni rad etsa — chaqiruvchi oddiy matn yuboradi."""
    s = str(s or "")
    qism, oxir = [], 0
    for m in _BLOK.finditer(s):
        qism.append(_qator_html(s[oxir:m.start()]))
        qism.append("<pre>" + html.escape(m.group(1).rstrip("\n"), quote=False) + "</pre>")
        oxir = m.end()
    qism.append(_qator_html(s[oxir:]))
    return "".join(qism)


def qisqa(s, n=90):
    """Bir qatorli qisqa ko'rinish (karta sarlavhasi uchun)."""
    t = re.sub(r"\s+", " ", str(s or "")).strip()
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def sarlavha(n, i=1, k=1):
    """Suhbat kartasining birinchi qatori: «🤖C12» yoki «🤖C12 · 2/3». Har bo'lakda bor — istalganiga
    reply qilsa bo'ladi (Railway faqat reply qilingan xabarni tekshiradi)."""
    return f"🤖C{int(n)}" + (f" · {i}/{k}" if k > 1 else "")


def rad_izohi(rad):
    """permission_denials → «🚫 Ruxsat berilmagan: Bash ×2, Read»."""
    if not rad:
        return ""
    sanoq = {}
    for nom in rad:
        nom = str(nom or "?")
        sanoq[nom] = sanoq.get(nom, 0) + 1
    qism = [f"{k} ×{v}" if v > 1 else k for k, v in sanoq.items()]
    return "🚫 Ruxsat berilmagan: " + ", ".join(qism)


# ------------------------------------------------------------------ ruxsat kartasi

# Ko'rinmaydigan, yo'nalishni o'zgartiradigan va «yashirin matn» tashiydigan belgilar kartada
# ⟦U+…⟧ bo'lib ko'rinadi: buyruq ekranda bitta, aslida boshqa bo'lmasin (TAG U+E0000–E007F,
# variation selector'lar, Hangul filler va h.k.).
_KORINMAS_DIAP = ((0xE0000, 0xE007F), (0xE0100, 0xE01EF), (0xFE00, 0xFE0E), (0x180B, 0x180F),
                  (0x17B4, 0x17B5), (0x115F, 0x1160))
# Ekranda bo'sh ko'rinadigan, lekin «bo'shliq» hisoblanmaydigan belgilar (Braille bo'sh, Hangul filler…)
_KORINMAS_BIR = {0x034F, 0x3164, 0xFFA0, 0x00AD, 0x061C, 0x180E, 0x2800, 0xFFFC}


def _korinmasmi(ch):
    o = ord(ch)
    if ch in "\n\t ":
        return False
    if o in _KORINMAS_BIR or any(a <= o <= b for a, b in _KORINMAS_DIAP):
        return True
    # Zs: oddiy bo'shliqdan boshqa barcha bo'shliqlar (NBSP, U+2000–200A, U+202F, U+3000 …)
    return unicodedata.category(ch) in ("Cf", "Co", "Cn", "Zl", "Zp", "Cc", "Zs")


def korinadigan_qil(s):
    """(matn, bormi): uzun bo'sh qator va bo'shliq qatorlari (har qanday Unicode bo'shlig'i bilan) —
    ⟦N bo'sh qator⟧ / ⟦N bo'shliq⟧ ga; keyin ko'rinmas va g'alati bo'shliq belgilari ⟦U+XXXX⟧ ga, juftsiz
    surrogatlar � ga. Xavfli dum ekrandan pastga surilmasin, buyruq ko'rinishi aldamasin."""
    s = str(s or "")
    t = re.sub(r"\n(?:[^\S\n]*\n){3,}", lambda m: f"\n⟦{m.group(0).count(chr(10)) - 1} bo'sh qator⟧\n", s)
    t = re.sub(r"[^\S\n]{40,}", lambda m: f"⟦{len(m.group(0))} bo'shliq⟧", t)
    bor = t != s
    chiq = []
    for ch in t:
        o = ord(ch)
        if 0xD800 <= o <= 0xDFFF:
            chiq.append("�")
            bor = True
        elif _korinmasmi(ch):
            chiq.append(f"⟦U+{o:04X}⟧")
            bor = True
        else:
            chiq.append(ch)
    return "".join(chiq), bor


def sir_belgila(s):
    """(matn, soni): sirga o'xshash qismlar (token, kalit, JWT, 32-hex) ⟦sir? N belgi · sha⟧ bo'ladi.
    Kartada jim «[sir]» bo'lmasin — egasi nima yashiringanini va bu ogohlantirishni ko'rsin."""
    soni = [0]

    def _b(m):
        soni[0] += 1
        x = m.group(0)
        return f"⟦sir? {len(x)} belgi · {hashlib.sha256(x.encode('utf-8', 'replace')).hexdigest()[:8]}⟧"

    return _SIR.sub(_b, str(s or "")), soni[0]


def sir_bormi(kirish):
    """Har bir satr qiymatida (rekursiv) — JSON matnida emas: «\\n» dan keyingi 32-hex ham topilsin."""
    if isinstance(kirish, str):
        return bool(_SIR.search(kirish))
    if isinstance(kirish, dict):
        return any(sir_bormi(k) or sir_bormi(v) for k, v in kirish.items())
    if isinstance(kirish, (list, tuple)):
        return any(sir_bormi(x) for x in kirish)
    return False


TAHRIR_ASBOB = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_CHEGARA = {"buyruq": 2400, "mazmun": 1200, "eski": 600, "yangi": 1200, "tahrirlar": 1200}
_STD_CHEGARA = 600
KARTA_MAX = 3800                            # karta ko'rinadigan uzunligi (UTF-16), 4096 dan zaxira bilan


def sorov_qismlari(nom, kirish):
    """(sarlavha, [(qism nomi, matn)], izoh) — kartada nima ko'rinadi. Noma'lum asbob → JSON."""
    k = kirish if isinstance(kirish, dict) else {}
    nom = str(nom or "?")
    s = lambda key: str(k.get(key) or "")   # noqa: E731
    if nom == "Bash":
        return "Terminal buyrug'i", [("buyruq", s("command"))], s("description")
    if nom == "Write":
        return "Fayl yozish", [("fayl", s("file_path")), ("mazmun", s("content"))], ""
    if nom == "Edit":
        izoh = "hamma uchrashgan joyda" if k.get("replace_all") else ""
        return "Faylni tahrirlash", [("fayl", s("file_path")), ("eski", s("old_string")),
                                     ("yangi", s("new_string"))], izoh
    if nom == "MultiEdit":
        qatorlar = []
        for i, e in enumerate(k.get("edits") or [], 1):
            e = e if isinstance(e, dict) else {}
            qatorlar.append(f"#{i} eski:\n{e.get('old_string', '')}\n#{i} yangi:\n{e.get('new_string', '')}")
        return "Faylni tahrirlash", [("fayl", s("file_path")), ("tahrirlar", "\n\n".join(qatorlar))], ""
    if nom == "NotebookEdit":
        return "Notebook tahriri", [("fayl", s("notebook_path")), ("yangi", s("new_source"))], s("edit_mode")
    if nom in ("Read", "Glob", "Grep"):
        yol = s("file_path") or s("path")
        q = [("naqsh", s("pattern"))] if k.get("pattern") else []
        return "O'qish / qidirish", q + ([("yo'l", yol)] if yol else []), ""
    if nom == "WebFetch":
        return "Internet sahifasi", [("havola", s("url"))], s("prompt")
    if nom == "WebSearch":
        return "Internetdan qidirish", [("qidiruv", s("query"))], ""
    return nom, [("kirish", json.dumps(k, ensure_ascii=False, sort_keys=True, indent=1))], ""


def _toza(s):
    """Kartadagi har qanday o'zgaruvchan matn: ko'rinmaslar ochiladi, sirlar belgilanadi, teglar sindiriladi."""
    t, bor = korinadigan_qil(s)
    t, sir = sir_belgila(t)
    return zararsiz(t), bor, sir


def ilova_matni(nom, kirish):
    """Kartaga sig'magan so'rovning TO'LIQ matni (hujjat bo'lib yuboriladi)."""
    sarl, qismlar, izoh = sorov_qismlari(nom, kirish)
    t = [f"{sarl} ({nom})", ""]
    for q, m in qismlar:
        t += [f"===== {q} ({len(m)} belgi) =====", _toza(m)[0], ""]
    if izoh:
        t += ["===== izoh =====", _toza(izoh)[0]]
    return "\n".join(t)


def ruxsat_karta(k, n, nom, kirish, daqiqa, ogohlar=(), hammasi=None, nonce=""):
    """🔐R<k> kartasi → (html, oddiy, ilova_kerakmi). Ichida 🤖C TEGI YO'Q (reply faqat ruxsatga).
    Qism kartaga sig'masa (UTF-16 bo'yicha) — kesiladi va ilova_kerakmi=True: to'liq matn hujjat bo'lib
    KARTADAN OLDIN yuboriladi (egasi ko'rmagan narsaga «ha» bermasin)."""
    sarl, qismlar, izoh = sorov_qismlari(nom, kirish)
    koef = 1.0
    for _ in range(6):
        ilova, korinmas, sirlar = False, False, 0
        hq, pq = [], []
        for q, m in qismlar:
            if not m:
                continue
            m, bor, sir = _toza(m)
            korinmas, sirlar = korinmas or bor, sirlar + sir
            chegara = max(80, int(_CHEGARA.get(q, _STD_CHEGARA) * koef))
            if u16(m) > chegara:
                ilova = True
                m = u16_kes(m, chegara)
            hq.append(f"<i>{html.escape(q, quote=False)}:</i>\n<pre>{html.escape(m, quote=False)}</pre>")
            pq.append(f"{q}:\n{m}")
        iz, bor, sir = _toza(qisqa(izoh, 300)) if izoh else ("", False, 0)
        korinmas, sirlar = korinmas or bor, sirlar + sir
        bosh = (f"{ruxsat_sarlavha(k, nonce)} · Claude ruxsat so'rayapti" + (f" (C{int(n)}-suhbat)" if n else ""))
        ogoh = [_toza(x)[0] for x in ogohlar]
        if ilova:
            ogoh.append("⚠️ Matn kartaga sig'madi — to'liq nusxasi yuqoridagi faylda. Avval o'shani ko'ring.")
        if korinmas:
            ogoh.append("⚠️ Matnda ko'rinmas belgilar yoki uzun bo'shliqlar bor (⟦…⟧ bilan ko'rsatildi).")
        if sirlar:
            ogoh.append(f"⚠️ {sirlar} ta qism sir (token/kalit) ko'rinishida — ⟦sir? …⟧ bilan yashirildi. "
                        "Bunday buyruqni tekshirmasdan tasdiqlamang.")
        oxir = ["Ruxsat berasizmi? Shu xabarga reply: «ha» yoki «yo'q, sabab». «ha, lekin …» — shart "
                "deb Claude'ga qaytadi."]
        if hammasi and not sirlar:
            oxir.append(f"«ha hammasi» — {_toza(hammasi)[0]} shu vazifa davomida qayta so'ralmaydi.")
        oxir.append(f"{int(daqiqa)} daqiqada javob bo'lmasa — rad etiladi.")
        h = [html.escape(bosh, quote=False),
             f"<b>{html.escape(sarl, quote=False)}</b> <i>({html.escape(_toza(nom or '?')[0], quote=False)})</i>"]
        h += hq
        if iz:
            h.append("<i>" + html.escape(iz, quote=False) + "</i>")
        h += [html.escape(x, quote=False) for x in ogoh + oxir]
        p = [bosh, f"{sarl} ({_toza(nom or '?')[0]})"] + pq + ([iz] if iz else []) + ogoh + oxir
        hm, pm = "\n".join(h), "\n".join(p)
        if korinadigan(hm) <= KARTA_MAX and u16(pm) <= KARTA_MAX:
            return hm, pm, ilova
        koef /= 2
    return hm, pm, True


def karta_sirlari(kirish):
    """Kartada sir sifatida yashiriladigan qismlar bormi (bunday so'rovga «ha hammasi» berilmaydi)."""
    return sir_bormi(kirish)


YORDAM = ("Claude ko'prigi: «/c <vazifa>» deb yozing — Mac'dagi Claude bajaradi va javobni shu yerga "
          "yuboradi. Davom ettirish: javob kartasiga reply. To'xtatish: kartaga «to'xtat» deb reply.")
