"""WALL-E ↔ Mac Claude ko'prigi (koprik).

Egasi WALL-E chatiga «/c <vazifa>» yozadi. Railway'dagi WALL-E bu xabarga tegmaydi (👀 qo'yadi,
bot_listener.claude_xabari). Mac'dagi shu xizmat xabarni egasining O'Z Telegram sessiyasi (Telethon,
alohida fayl) orqali ko'radi va to'liq Claude Code'ga (`claude -p`, egasining obunasi) beradi. Javob
WALL-E nomidan (Bot API, faqat yuborish — getUpdates'ni hech qachon o'qimaydi) o'sha chatga keladi.

Kartalar teglari (Railway bilan bir xil qoida — tests/test_koprik.py parity testi):
    🤖C12 — suhbat kartasi: unga matnli reply → suhbat davom etadi (`claude -p --resume`)
    🔐R7  — ruxsat kartasi: unga «ha» / «yo'q» reply → ruxsat_server.py orqali Claude'ga qaytadi

Fayllar: ~/.abba-koprik/ (o'rnatilgan nusxa, MANBA, state/, javoblar/, koprik.log, koprik.session).
O'rnatish: bash deploy/mac-sync/koprik_install.sh · kirish: open ~/.abba-koprik/kirish.command
"""

__all__ = ["qoida", "sozlama", "holat", "botapi", "claude_run", "ishchi"]
