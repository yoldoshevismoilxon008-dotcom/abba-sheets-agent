"""WALL-E boti nomidan FAQAT yuborish (Bot API, urllib). getUpdates hech qachon chaqirilmaydi —
botning update'larini Railway o'qiydi (ikkinchi o'quvchi bo'lsa 409, xabarlar bo'linib ketadi).

Token faqat URL ichida (argv'da emas — `ps` da ko'rinmaydi); xato matnida URL yo'q, faqat Telegram
`description`. Sinxron: ishchi asyncio.to_thread orqali chaqiradi.
"""
from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
import uuid

from .sozlama import redakt

RUXSAT_ETILGAN = ("sendMessage", "sendDocument", "sendChatAction", "getMe")


class BotApi:
    def __init__(self, token, chat_id, logf=None, urinish=3, kutish=(2, 5, 10), sirlar=()):
        self._token = str(token)
        self.chat_id = int(chat_id)
        self._log = logf or (lambda s: None)
        self.urinish = urinish
        self.kutish = kutish
        # Chiquvchi har matn/fayldan yashiriladi: bot token, api_hash (aniq qiymat) + umumiy naqshlar
        self._sirlar = tuple(x for x in (self._token, *sirlar) if x)

    def _toza(self, s, umumiy=True):
        """umumiy=False — ruxsat kartasi va uning ilovasi: faqat ANIQ sirlar (token, api_hash)
        almashtiriladi. Umumiy naqshlar kartani o'zgartirib, egasidan haqiqiy buyruqni yashirardi —
        kartada ular qoida.sir_belgila bilan ogohlantirish bilan belgilanadi."""
        if umumiy:
            return redakt(s, self._sirlar)
        t = str(s)
        for x in self._sirlar:
            if x and len(x) >= 8:
                t = t.replace(x, "[sir]")
        return t

    # ---------------------------------------------------------------- past daraja
    def _sorov(self, method, data, sarlavha, timeout):
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        req = urllib.request.Request(url, data=data, headers=sarlavha, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 — faqat https
            return json.loads(r.read().decode("utf-8"))

    def chaqir(self, method, payload=None, timeout=30, fayl=None):
        """{"ok": True, "result": …} | {"ok": False, "description", "error_code"} | None (tarmoq).
        URLError (Mac endi uyg'ongan) va 429/5xx qayta uriniladi; 400/403 — darhol qaytadi."""
        if method not in RUXSAT_ETILGAN:
            raise ValueError(f"ruxsat etilmagan Bot API metodi: {method}")
        for i in range(self.urinish):
            try:
                if fayl is None:
                    data = json.dumps(payload or {}, ensure_ascii=True).encode("ascii")
                    sarl = {"Content-Type": "application/json"}
                else:
                    data, sarl = _multipart(payload or {}, fayl)
                return self._sorov(method, data, sarl, timeout)
            except urllib.error.HTTPError as e:
                try:
                    d = json.loads(e.read().decode("utf-8"))
                except Exception:                    # noqa: BLE001
                    d = {"ok": False, "error_code": e.code, "description": f"HTTP {e.code}"}
                kod = int(d.get("error_code") or e.code or 0)
                if kod == 429 or kod >= 500:
                    kut = (d.get("parameters") or {}).get("retry_after") or self.kutish[min(i, len(self.kutish) - 1)]
                    self._log(f"bot api {method}: {kod} — {min(float(kut), 60):.0f}s kutib qayta")
                    if i + 1 < self.urinish:
                        time.sleep(min(float(kut), 60))
                        continue
                self._log(f"bot api {method}: {kod} {redakt(d.get('description', ''))[:200]}")
                return {"ok": False, "error_code": kod, "description": str(d.get("description") or "")}
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as e:
                self._log(f"bot api {method}: tarmoq {type(e).__name__}")
                if i + 1 < self.urinish:
                    time.sleep(self.kutish[min(i, len(self.kutish) - 1)])
        return None

    # ---------------------------------------------------------------- yuqori daraja
    def yubor(self, matn, html=True, umumiy=True):
        """sendMessage. Natija: Telegram javobi (yoki None — tarmoq). HTML KESILMAYDI: Telegram
        chegarani teglarsiz ko'rinadigan matn bo'yicha sanaydi (ishchi uni oldindan tekshiradi);
        manbani kesish javob oxirini jimgina yo'qotardi. Oddiy matn 4000 UTF-16 birligigacha."""
        matn = self._toza(matn, umumiy)
        if not html and len(matn.encode("utf-16-le")) // 2 > 4000:
            birlik, i = 0, 0
            for i, ch in enumerate(matn):
                birlik += 2 if ord(ch) > 0xFFFF else 1
                if birlik > 3999:
                    break
            matn = matn[:i] + "…"
        p = {"chat_id": self.chat_id, "text": matn, "link_preview_options": {"is_disabled": True}}
        if html:
            p["parse_mode"] = "HTML"
        return self.chaqir("sendMessage", p)

    def hujjat(self, nom, baytlar, izoh, umumiy=True):
        """sendDocument: to'liq matn fayl bo'lib (izohda teg — reply ham ishlaydi)."""
        try:
            baytlar = self._toza(baytlar.decode("utf-8"), umumiy).encode("utf-8")
        except UnicodeDecodeError:
            pass
        return self.chaqir("sendDocument", {"chat_id": str(self.chat_id),
                                            "caption": self._toza(izoh, umumiy)[:1024]},
                           timeout=60, fayl=("document", nom, baytlar))

    def harakat(self, tur="typing"):
        return self.chaqir("sendChatAction", {"chat_id": self.chat_id, "action": tur}, timeout=10)

    def men(self):
        return self.chaqir("getMe", {}, timeout=20)


def _multipart(maydonlar, fayl):
    chegara = "koprik" + uuid.uuid4().hex
    qism = []
    for k, v in maydonlar.items():
        qism.append(f"--{chegara}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    maydon, nom, baytlar = fayl
    nom = "".join(ch for ch in str(nom) if ch.isalnum() or ch in "-_.") or "javob.txt"
    qism.append((f"--{chegara}\r\nContent-Disposition: form-data; name=\"{maydon}\"; filename=\"{nom}\"\r\n"
                 "Content-Type: text/plain; charset=utf-8\r\n\r\n").encode("utf-8") + baytlar + b"\r\n")
    qism.append(f"--{chegara}--\r\n".encode("utf-8"))
    return b"".join(qism), {"Content-Type": f"multipart/form-data; boundary={chegara}"}
