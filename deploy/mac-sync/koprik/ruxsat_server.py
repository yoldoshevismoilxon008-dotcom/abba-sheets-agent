#!/usr/bin/env python3
"""Ko'prik ruxsat serveri — `claude -p --permission-prompt-tool mcp__koprik__ruxsat` (MCP, stdio).

MUSTAQIL skript (faqat stdlib, paketdan import yo'q): claude uni `python3 <yo'l>/ruxsat_server.py`
qilib ishga tushiradi. Python 3.9.

Oqim: claude ruxsat talab qiladigan har chaqiruvda `ruxsat` asbobini chaqiradi — argumentlar
{"tool_name", "input", "tool_use_id"} (2.1.332 da sinab ko'rilgan). Server so'rovni pochta papkasiga
(KOPRIK_RUXSAT) «<id>.req.json» qilib yozadi; ko'prik xizmati egasiga 🔐 karta yuboradi va javobni
«<id>.res.json» ga yozadi. Javob kelmasa (KOPRIK_KUTISH soniya), so'rov fayli yo'qolsa yoki xato
bo'lsa — RAD (fail closed). Natija: bitta text blok, ichida {"behavior": "allow"|"deny", …}.

Har so'rov alohida oqimda kutiladi (parallel asbob chaqiruvlari bir-birini to'sib qo'ymasin); kutish
davomida har 60 s da notifications/progress yuboriladi (claude'ning 30 daqiqalik bo'sh turish
chegarasi ishga tushmasin). stdout'ga faqat MCP xabarlari (ASCII JSON), log — stderr'ga.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

PROTOKOLLAR = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ASBOB = "ruxsat"
ASBOB_TAVSIFI = {
    "name": ASBOB,
    "description": "Ko'prik: claude ruxsat so'rovini egasiga Telegram orqali yuboradi (ichki asbob).",
    "inputSchema": {"type": "object", "properties": {
        "tool_name": {"type": "string"}, "input": {"type": "object"}, "tool_use_id": {"type": "string"}},
        "additionalProperties": True},
}


def _log(s):
    try:
        sys.stderr.write(f"koprik-ruxsat: {s}\n")
        sys.stderr.flush()
    except Exception:                        # noqa: BLE001
        pass


def yoz_atom(yol, obj):
    """ASCII JSON (juftsiz surrogat ham yiqitmaydi), 0600, atomik; xatoda tmp qolmaydi."""
    yol = Path(yol)
    tmp = yol.with_name(f".{yol.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    data = json.dumps(obj, ensure_ascii=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, yol)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _toza(o):
    """Ko'rinish nusxasi: juftsiz surrogatlar (buzuq emoji) � ga — daemon holatni UTF-8'da saqlay olsin.
    Tasdiqlanganda Claude'ga ASL kirish qaytariladi (bu nusxa faqat karta uchun)."""
    if isinstance(o, str):
        return o.encode("utf-8", "replace").decode("utf-8")
    if isinstance(o, dict):
        return {_toza(k): _toza(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_toza(x) for x in o]
    return o


def rad(xabar):
    return {"behavior": "deny", "message": str(xabar)[:500]}


def _ochir(*yollar):
    for p in yollar:
        try:
            Path(p).unlink()
        except OSError:
            pass


class Server:
    def __init__(self, pochta, run, kutish, chiqish=None, oraliq=0.5, progress_s=60.0):
        self.pochta = Path(pochta) if pochta else None
        self.run = str(run or "x")
        self.kutish = float(kutish)
        self.oraliq = float(oraliq)
        self.progress_s = float(progress_s)
        self._chiq = chiqish or sys.stdout.buffer
        self._yozish = threading.Lock()
        self._bekor = {}                     # JSON-RPC id → threading.Event
        self._toxta = threading.Event()      # stdin yopildi (claude ketdi)
        self._oqimlar = []

    # ---------------------------------------------------------------- JSON-RPC
    def yubor(self, obj):
        data = (json.dumps(obj, ensure_ascii=True) + "\n").encode("ascii")
        with self._yozish:
            try:
                self._chiq.write(data)
                self._chiq.flush()
            except (BrokenPipeError, ValueError, OSError):
                self._toxta.set()

    def _javob(self, mid, natija):
        self.yubor({"jsonrpc": "2.0", "id": mid, "result": natija})

    def _xato(self, mid, kod, xabar):
        self.yubor({"jsonrpc": "2.0", "id": mid, "error": {"code": kod, "message": xabar}})

    def ishla(self, kirish=None):
        kirish = kirish or sys.stdin.buffer
        for xom in kirish:
            try:
                m = json.loads(xom.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(m, dict):
                self._qabul(m)
        self._toxta.set()
        for t in self._oqimlar:              # kutayotgan so'rovlar o'z fayllarini tozalasin
            t.join(timeout=3)
        return 0

    def _qabul(self, m):
        meth, mid = m.get("method"), m.get("id")
        if meth is None:
            return                           # bizga kelgan javob (biz so'rov yubormaymiz)
        p = m.get("params") if isinstance(m.get("params"), dict) else {}
        if mid is None:                      # bildirishnoma
            if meth == "notifications/cancelled":
                ev = self._bekor.get(_kalit(p.get("requestId")))
                if ev:
                    ev.set()
            return
        if meth == "initialize":
            v = p.get("protocolVersion")
            self._javob(mid, {"protocolVersion": v if v in PROTOKOLLAR else PROTOKOLLAR[1],
                              "capabilities": {"tools": {}},
                              "serverInfo": {"name": "koprik", "version": "1"}})
        elif meth == "ping":
            self._javob(mid, {})
        elif meth == "tools/list":
            self._javob(mid, {"tools": [ASBOB_TAVSIFI]})
        elif meth == "tools/call":
            if p.get("name") != ASBOB:
                self._javob(mid, {"isError": True, "content": [{"type": "text", "text": "noma'lum asbob"}]})
                return
            ev = threading.Event()
            self._bekor[_kalit(mid)] = ev
            t = threading.Thread(target=self._chaqiruv, args=(mid, p, ev), daemon=True)
            self._oqimlar.append(t)
            t.start()
        else:
            self._xato(mid, -32601, "Method not found")

    # ---------------------------------------------------------------- ruxsat so'rovi
    def _chaqiruv(self, mid, p, bekor):
        try:
            args = p.get("arguments") if isinstance(p.get("arguments"), dict) else {}
            token = (p.get("_meta") or {}).get("progressToken") if isinstance(p.get("_meta"), dict) else None
            javob = self.sora(args, bekor, token)
            if javob is None:                # bekor qilindi yoki claude ketdi — javob yuborilmaydi
                return
            self._javob(mid, {"content": [{"type": "text", "text": json.dumps(javob, ensure_ascii=False)}]})
        except Exception as e:               # noqa: BLE001 — har qanday xato = RAD
            _log(f"xato {type(e).__name__}")
            self._javob(mid, {"content": [{"type": "text", "text": json.dumps(rad("ko'prik xatosi"))}]})
        finally:
            self._bekor.pop(_kalit(mid), None)

    def sora(self, args, bekor=None, token=None):
        """→ {"behavior": …} yoki None (bekor/EOF). Fayllar har holda tozalanadi."""
        bekor = bekor or threading.Event()
        kirish = args.get("input")
        if self.pochta is None or not self.pochta.is_dir():
            return rad("Ko'prik pochtasi sozlanmagan — ruxsat berilmadi")
        rid = f"{self.run}-{uuid.uuid4().hex[:12]}"
        req, res = self.pochta / f"{rid}.req.json", self.pochta / f"{rid}.res.json"
        try:
            yoz_atom(req, _toza({"id": rid, "run": self.run, "vaqt": time.time(),
                                 "tool_name": str(args.get("tool_name") or "?"),
                                 "input": kirish if isinstance(kirish, dict) else {},
                                 "tool_use_id": str(args.get("tool_use_id") or "")}))
        except (OSError, ValueError) as e:
            _log(f"pochtaga yozilmadi: {type(e).__name__}")
            return rad("Ko'prik pochtasiga yozilmadi — ruxsat berilmadi")
        boshlandi = time.monotonic()
        keyingi = boshlandi + self.progress_s
        devor, mono = time.time(), time.monotonic()
        qadam = 0
        try:
            while True:
                if res.exists():
                    return self._oqi_javob(res, kirish)
                if bekor.is_set() or self._toxta.is_set():
                    return None
                if not req.exists():
                    return rad("Ruxsat so'rovi yopildi (ko'prik qayta ishga tushgan bo'lishi mumkin)")
                hozir = time.monotonic()
                if hozir - boshlandi > self.kutish:
                    return rad(f"Egasi {int(self.kutish // 60)} daqiqada javob bermadi — rad etildi")
                # Mac uyg'ondi: devor soati monotonic'dan ancha oldinga ketgan — darhol progress
                uygondi = (time.time() - devor) - (hozir - mono) > 30
                devor, mono = time.time(), hozir
                if token is not None and (hozir >= keyingi or uygondi):
                    qadam += 1
                    keyingi = hozir + self.progress_s
                    self.yubor({"jsonrpc": "2.0", "method": "notifications/progress",
                                "params": {"progressToken": token, "progress": qadam,
                                           "message": "egasining javobi kutilmoqda"}})
                bekor.wait(self.oraliq)
        finally:
            _ochir(req, res)

    @staticmethod
    def _oqi_javob(res, kirish):
        try:
            d = json.loads(Path(res).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return rad("Ruxsat javobi o'qilmadi — rad etildi")
        if not isinstance(d, dict):
            return rad("Ruxsat javobi noto'g'ri — rad etildi")
        if d.get("behavior") == "allow":
            j = {"behavior": "allow"}
            if isinstance(kirish, dict):
                j["updatedInput"] = kirish   # o'zgartirilmagan (2.1.86–2.1.206 da majburiy edi)
            return j
        return rad(d.get("message") or "Egasi rad etdi")


def _kalit(mid):
    return json.dumps(mid, sort_keys=True)


def main():
    pochta = os.environ.get("KOPRIK_RUXSAT") or ""
    try:
        kutish = float(os.environ.get("KOPRIK_KUTISH") or 1800)
    except ValueError:
        kutish = 1800.0
    return Server(pochta or None, os.environ.get("KOPRIK_RUN") or "x", kutish).ishla()


if __name__ == "__main__":
    sys.exit(main())
