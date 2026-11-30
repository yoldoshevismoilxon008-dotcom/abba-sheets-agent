"""python3 -m koprik [ishla|kirish|holat] [--quruq] [--qayta]

    ishla (standart) — xizmat (launchd com.abba.koprik; ikkinchi nusxa qulf sabab darhol chiqadi)
    kirish [--qayta] — bir martalik Telegram kirishi (egasi, Terminal'da); --qayta eski sessiyani almashtiradi
    holat            — suhbatlar, navbat, kutayotgan ruxsatlar (faqat lokal)
    --quruq          — o'rnatishdan oldingi tekshiruv: sozlama, kalit NOMLARI, claude obunasi,
                       ruxsat serveri. Xabar yubormaydi, Telegram'ga ulanmaydi.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from . import claude_run, ishchi, sozlama
from .holat import Holat


def _server_sinovi():
    """ruxsat_server.py ni haqiqiy stdio orqali: initialize + tools/list → «ruxsat» asbobi bormi."""
    import json
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as t:
        env = {"PATH": "/usr/bin:/bin", "KOPRIK_RUXSAT": t, "KOPRIK_RUN": "C0-0", "KOPRIK_KUTISH": "5",
               "PYTHONDONTWRITEBYTECODE": "1"}
        kirish = ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}\n'
                  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
        r = subprocess.run([sys.executable, str(ishchi.SERVER)], input=kirish.encode(), capture_output=True,
                           timeout=20, env=env)
        javoblar = [json.loads(q) for q in r.stdout.decode().splitlines() if q.strip()]
        asboblar = [t["name"] for j in javoblar if j.get("id") == 2 for t in j["result"]["tools"]]
        if r.returncode != 0 or asboblar != ["ruxsat"]:
            raise RuntimeError(f"rc={r.returncode}, asboblar={asboblar}")


def quruq(sz):
    xato, ogoh = [], list(sz.ogohlar)
    xato += sz.kalit_xatolari()
    cl = str(sz["claude"])
    if not (os.path.isfile(cl) and os.access(cl, os.X_OK)):
        xato.append(f"claude topilmadi: {cl}")
    else:
        ok, usul = claude_run.auth_holati(sz, claude_run.bola_muhit())
        if not ok and usul not in ("", "none"):
            xato.append(f"claude obuna orqali emas (authMethod: {usul}) — ko'prik faqat obunada ishlaydi")
        elif not ok:
            ogoh.append("claude kirmagan yoki `claude auth status` ishlamadi (vazifalar bajarilmaydi)")
    try:                                    # xizmat va kirish ishlatadigan HAMMA modul import qilinadi
        from . import botapi, kirish, tg, xavf  # noqa: F401
        import telethon
        import telethon.sync  # noqa: F401
        from telethon import TelegramClient, events  # noqa: F401
        from telethon.tl.types import MessageMediaWebPage  # noqa: F401
        tv = telethon.__version__
    except Exception as e:                  # noqa: BLE001 — sintaksis, 3.10+ konstruksiya, yo'q modul
        xato.append(f"import yiqildi: {type(e).__name__}: {e}")
        tv = "—"
    try:
        _server_sinovi()
    except Exception as e:                  # noqa: BLE001
        xato.append(f"ruxsat_server.py sinovi o'tmadi: {type(e).__name__}: {e}")
    if not sz.sessiya_fayl.exists():
        ogoh.append("Telegram sessiyasi hali yo'q — kirish: /usr/bin/python3 -m koprik kirish")
    print(f"koprik --quruq: python {sys.version.split()[0]}, telethon {tv}, papka {sz.dir}")
    for x in ogoh:
        print(f"  ⚠️ {x}")
    for x in xato:
        print(f"  ❌ {x}")
    print("  ✅ hammasi joyida" if not xato else f"  {len(xato)} ta xato")
    return 1 if xato else 0


def holat_chop(sz):
    h = Holat(sz.holat_fayl)
    s = h.d["suhbatlar"]
    print(f"suhbatlar: {len(s)} · navbat: {len(h.navbat)} · joriy: {(h.joriy or {}).get('c')}")
    for n in sorted(s, key=int)[-8:]:
        x = s[n]
        print(f"  C{n}  {time.strftime('%d.%m %H:%M', time.localtime(x.get('boshlandi') or 0))}  "
              f"yurish={x.get('yurish')}  {str(x.get('vazifa') or '')[:60]!r}")
    for k, r in h.kutayotgan_ruxsatlar():
        print(f"  kutmoqda: R{k} ({r.get('asbob')}, C{r.get('c')})")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="koprik", description="WALL-E ↔ Mac Claude ko'prigi")
    p.add_argument("buyruq", nargs="?", default="ishla", choices=["ishla", "kirish", "holat"])
    p.add_argument("--quruq", action="store_true")
    p.add_argument("--qayta", action="store_true", help="kirish: eski sessiyadan chiqib, yangidan kirish")
    a = p.parse_args(argv)
    sz = sozlama.Sozlama()
    if a.quruq:
        return quruq(sz)
    if a.buyruq == "kirish":
        from .kirish import kirish
        return kirish(sz, qayta=a.qayta)
    if a.buyruq == "holat":
        return holat_chop(sz)
    os.umask(0o077)
    from . import tg
    return asyncio.run(tg.ishla(sz))


if __name__ == "__main__":
    sys.exit(main())
