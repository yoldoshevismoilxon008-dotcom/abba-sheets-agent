#!/bin/bash
# Claude ko'prigi (WALL-E ↔ Mac Claude Code) — Mac'ga o'rnatish / yangilash.
#
#   bash deploy/mac-sync/koprik_install.sh             # o'rnatish yoki yangilash
#   bash deploy/mac-sync/koprik_install.sh --ochir     # launchd'ni o'chirish (sessiya va holat qoladi)
#   bash deploy/mac-sync/koprik_install.sh --majburiy  # Railway tekshiruvisiz (faqat sinov uchun)
#
# TARTIB: avval main'ga push (Railway'dagi WALL-E «/c» va kartalarga tegmaydigan bo'lsin), keyin shu
# skript. Aks holda eski WALL-E ham har «/c» ga va karta reply'lariga javob beradi (dizayn
# tasdig'idagi «ha» bilan to'qnashuv ham shu yerda).
#
# Kod ~/.abba-koprik/koprik/ ga NUSXA qilinadi (worktree o'chsa ham ishlayveradi); qaysi commit —
# ~/.abba-koprik/MANBA, oldingi nusxa — ~/.abba-koprik/koprik.eski (yangi nusxa ishga tushmasa
# avtomatik qaytariladi). launchd com.abba.koprik doim ishlaydi (KeepAlive: faqat xato bilan chiqsa
# qayta ishga tushadi). Birinchi marta, o'rnatgach (egasi o'zi):
#   open ~/.abba-koprik/kirish.command   # shu skript yaratadi; Mac'ning Terminal ilovasida ochiladi
# (Claude ilovasining terminal paneli yashirin parol so'rovini qabul qilmaydi — 30.11.)
# Log: ~/.abba-koprik/koprik.log · launchd.log · ornatish.log (ko'prik ichidan yangilanganda)
set -euo pipefail
umask 077

DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$DIR/../.." && pwd)"
DEST="$HOME/.abba-koprik"
LABEL=com.abba.koprik
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY=/usr/bin/python3
DOMEN="gui/$(id -u)"
MAJBURIY=0
OCHIR=0
for a in "$@"; do
  case "$a" in
    --majburiy) MAJBURIY=1 ;;
    --ochir) OCHIR=1 ;;
    *) echo "Noma'lum argument: $a"; exit 2 ;;
  esac
done

natija_yoz() {
  # Ko'prik ichidan (fonda) o'rnatilganda natija egasiga yangi xizmatning tikla() i orqali yetadi
  if [ -n "${KOPRIK_AJRALGAN:-}" ]; then
    mkdir -p "$DEST/state" && printf '%s\n' "$1" > "$DEST/state/ornatish_natija.txt"
  fi
}

loaded() { launchctl print "$DOMEN/$LABEL" >/dev/null 2>&1; }

to_xtat() {
  # bootout asinxron: job ro'yxatdan chiqguncha kutiladi (ExitTimeOut 40 s + zaxira)
  launchctl bootout "$DOMEN/$LABEL" 2>/dev/null || true
  for _ in $(seq 1 100); do
    loaded || return 0
    sleep 0.5
  done
  launchctl bootout "$DOMEN/$LABEL" 2>/dev/null || true
  sleep 2
  if loaded; then
    echo "XATO: eski $LABEL 50 soniyada to'xtamadi — hech narsa o'zgartirilmadi."
    return 1
  fi
}

bootstrap() {
  for _ in 1 2 3 4 5; do
    launchctl bootstrap "$DOMEN" "$PLIST" 2>/dev/null && return 0
    sleep 2
  done
  launchctl bootstrap "$DOMEN" "$PLIST"
}

if [ "$OCHIR" = 1 ]; then
  to_xtat
  rm -f "$PLIST"
  echo "OK: $LABEL o'chirildi. Sessiya, holat va javoblar $DEST da qoldi."
  exit 0
fi

# Railway avval yangilangan bo'lsin: origin/main dagi bot_listener.claude_xabari = Mac nusxasi
# (KOPRIK_RAILWAY_FAYL — testlar uchun: origin/main o'rniga shu fayl solishtiriladi)
if [ "$MAJBURIY" != 1 ]; then
  if [ -z "${KOPRIK_RAILWAY_FAYL:-}" ]; then
    git -C "$REPO" fetch -q origin main 2>/dev/null || echo "⚠️ git fetch ishlamadi — mavjud origin/main bilan tekshiriladi"
  fi
  if ! "$PY" - "$REPO" "$DIR/koprik/qoida.py" "${KOPRIK_RAILWAY_FAYL:-}" <<'PYEOF'
import ast, subprocess, sys
repo, mac, fayl = sys.argv[1], sys.argv[2], sys.argv[3]
def manba(matn):
    """claude_xabari funksiyasi + _CLAUDE_BELGI regex'i (ikkalasi ham qarorga ta'sir qiladi)."""
    qism = {}
    for n in ast.parse(matn).body:
        if isinstance(n, ast.FunctionDef) and n.name == "claude_xabari":
            qism["f"] = ast.get_source_segment(matn, n)
        elif isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "_CLAUDE_BELGI" for t in n.targets):
            qism["r"] = ast.get_source_segment(matn, n)
    return (qism.get("f"), qism.get("r")) if len(qism) == 2 else None
try:
    railway = open(fayl, encoding="utf-8").read() if fayl else subprocess.run(
        ["git", "-C", repo, "show", "origin/main:bot_listener.py"], capture_output=True, text=True,
        check=True).stdout
except (OSError, subprocess.CalledProcessError):
    sys.exit(1)
sys.exit(0 if manba(railway) and manba(railway) == manba(open(mac, encoding="utf-8").read()) else 1)
PYEOF
  then
    echo "XATO: origin/main dagi WALL-E (Railway) hali shu ko'prik qoidasi bilan emas."
    echo "      Avval main'ga push qiling va Railway deploy'ini kuting, keyin qayta o'rnating."
    echo "      (faqat sinov uchun: --majburiy)"
    natija_yoz "❌ Yangilanmadi: Railway'dagi WALL-E hali yangi qoida bilan emas (avval main'ga push)."
    exit 1
  fi
fi

mkdir -p "$DEST/state/ruxsat" "$DEST/state/run" "$DEST/javoblar" "$DEST/ish"
chmod 700 "$DEST" "$DEST/state" "$DEST/state/ruxsat" "$DEST/state/run" "$DEST/javoblar" "$DEST/ish"
rm -rf "$DEST/koprik.yangi"
cp -R "$DIR/koprik" "$DEST/koprik.yangi"
find "$DEST/koprik.yangi" -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true

# Sinov YANGI nusxada (eski ishlab turgan nusxa hali tegilmagan): xato bo'lsa — hech narsa o'zgarmaydi
SINOV="$DEST/.sinov"
rm -rf "$SINOV" && mkdir -p "$SINOV"
cp -R "$DEST/koprik.yangi" "$SINOV/koprik"
(cd "$SINOV" && PYTHONDONTWRITEBYTECODE=1 KOPRIK_DIR="$DEST" "$PY" -m koprik --quruq) || {
  rm -rf "$SINOV" "$DEST/koprik.yangi"
  natija_yoz "❌ Yangilanmadi: yangi nusxa tekshiruvdan o'tmadi (eski nusxa ishlayapti). Log: ~/.abba-koprik/ornatish.log"
  echo "XATO: quruq tekshiruv o'tmadi — o'rnatilmadi (eski nusxa o'z joyida)."; exit 1; }
rm -rf "$SINOV"

# Ko'prik ICHIDAN (Claude «/c» vazifasi) ishga tushirilsa: launchd'ga tegish xizmatni — demak shu
# skriptni yurgizayotgan claude'ni ham — to'xtatadi. Tekshiruvlar (Railway, --quruq) yuqorida OLDINGI
# planda o'tdi (xato bo'lsa Claude ko'rdi); qolgan qism claude daraxtidan ajratib (yangi sessiya,
# stdin/stdout yo'q) fonda bajariladi. Natijani yangi xizmat egasiga yuboradi (state/ornatish_natija.txt).
if [ -n "${KOPRIK_ICHIDA:-}" ] && [ -z "${KOPRIK_AJRALGAN:-}" ]; then
  KOPRIK_AJRALGAN=1 nohup "$PY" -c 'import os, sys; os.setsid(); os.execv("/bin/bash", ["/bin/bash"] + sys.argv[1:])' \
    "$0" "$@" </dev/null >>"$DEST/ornatish.log" 2>&1 &
  echo "Tekshiruvlar o'tdi. O'rnatish fonda davom etadi: ko'prik qayta ishga tushadi va bu suhbat uziladi."
  echo "Natija Telegram'ga keladi (ko'prik qayta ishga tushgach). Log: $DEST/ornatish.log"
  exit 0
fi

to_xtat || { rm -rf "$DEST/koprik.yangi"; natija_yoz "❌ Yangilanmadi: eski xizmat to'xtamadi."; exit 1; }
rm -rf "$DEST/koprik.eski"
[ -d "$DEST/koprik" ] && mv "$DEST/koprik" "$DEST/koprik.eski"
mv "$DEST/koprik.yangi" "$DEST/koprik"
[ -f "$DEST/MANBA" ] && cp "$DEST/MANBA" "$DEST/MANBA.eski"
{
  echo "commit: $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')"
  echo "branch: $(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
  if [ -n "$(git -C "$REPO" status --porcelain -- deploy/mac-sync/koprik 2>/dev/null)" ]; then
    echo "DIQQAT: commit qilinmagan o'zgarish bilan o'rnatilgan"
  fi
  echo "o'rnatildi: $(date '+%F %T')"
} > "$DEST/MANBA"

# Kirish oynasi: egasi Telegram'ga shu orqali kiradi (open ~/.abba-koprik/kirish.command → Terminal ilovasi).
# Har o'rnatishda qayta yoziladi (qo'lda o'zgartirish saqlanmaydi).
cat > "$DEST/kirish.command.yangi" <<'KIRISH'
#!/bin/zsh
# Claude ko'prigi — Telegram'ga kirish. Ochish: open ~/.abba-koprik/kirish.command (Terminal ilovasida).
# Bu faylni deploy/mac-sync/koprik_install.sh yaratadi — qo'lda o'zgartirish keyingi o'rnatishda yo'qoladi.
cd "$HOME/.abba-koprik" || exit 1
echo "ESLATMA: 2 bosqichli parolni yozganda ekranda HECH NARSA ko'rinmaydi — bu normal."
echo "         Klaviatura inglizcha (ABC) bo'lsin, parolni yozing va Enter bosing."
# Dastur xabarlari (natija/xato) faylga ham yoziladi. Terilgan raqam va kod (terminal aks-sadosi) hamda
# yashirin parol (getpass to'g'ridan /dev/tty bilan ishlaydi) bu faylga TUSHMAYDI.
# Oyna kirish o'rtasida yopilsa (SIGHUP) jarayon o'lmasin: so'rov EOF oladi → «Bekor qilindi» → kirish
# to'xtatgan xizmatni qayta yurgizadi (aks holda ko'prik qayta yoqilguncha jim o'chiq qolardi).
trap '' HUP
PYTHONUNBUFFERED=1 /usr/bin/python3 -m koprik kirish "$@" 2>&1 | tee -i "$HOME/.abba-koprik/state/kirish_oxirgi.log"
echo
read -k 1 "?Oynani yopish uchun istalgan tugmani bosing… "
echo
KIRISH
chmod 700 "$DEST/kirish.command.yangi"
mv -f "$DEST/kirish.command.yangi" "$DEST/kirish.command"

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <!-- Claude ko'prigi: WALL-E chatidagi «/c …» → Mac'dagi Claude Code (obuna) → javob WALL-E'dan -->
    <key>ProgramArguments</key>
    <array>
        <string>$PY</string>
        <string>-m</string>
        <string>koprik</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$DEST</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONDONTWRITEBYTECODE</key>
        <string>1</string>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
        <key>LANG</key>
        <string>en_US.UTF-8</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key>
        <false/>
    </dict>
    <key>ThrottleInterval</key>
    <integer>30</integer>
    <key>ExitTimeOut</key>
    <integer>40</integer>
    <key>StandardOutPath</key>
    <string>$DEST/launchd.log</string>
    <key>StandardErrorPath</key>
    <string>$DEST/launchd.log</string>
</dict>
</plist>
PLIST
plutil -lint "$PLIST" >/dev/null

qaytar() {
  echo "XATO: yangi nusxa ishga tushmadi — oldingi nusxa qaytarilmoqda."
  to_xtat || true
  if [ -d "$DEST/koprik.eski" ]; then
    rm -rf "$DEST/koprik.buzuq" && mv "$DEST/koprik" "$DEST/koprik.buzuq" && mv "$DEST/koprik.eski" "$DEST/koprik"
    [ -f "$DEST/MANBA.eski" ] && mv "$DEST/MANBA.eski" "$DEST/MANBA"
    natija_yoz "❌ Yangi nusxa ishga tushmadi — oldingi nusxa qaytarildi. Log: ~/.abba-koprik/launchd.log"
    bootstrap && echo "Oldingi nusxa qaytarildi. Buzuq nusxa: $DEST/koprik.buzuq · log: $DEST/launchd.log"
  else
    bootstrap || true                 # birinchi o'rnatish: job yuklangan qolsin (keyin o'zi tiklanishi mumkin)
  fi
  exit 1
}

# Natija BOOTSTRAP'DAN OLDIN yoziladi: yangi xizmat uni ishga tushishda (tikla) o'qiydi; yangi nusxa
# yiqilsa, qaytar() uni xato matni bilan qayta yozadi (eski xizmat o'shani yuboradi).
natija_yoz "✅ Ko'prik yangilandi: $(head -1 "$DEST/MANBA")"
bootstrap || qaytar
# Sog'lik: 15 s ichida jarayon kutilmagan xato (Python traceback → 1 va h.k.) bilan yiqilmasin.
# 0 — kutilgan holat (masalan sessiya hali yo'q), 75 — vaqtinchalik (tarmoq yo'q) — qaytarilmaydi.
sleep "${KOPRIK_SOGLIK_S:-15}"
holat="$(launchctl print "$DOMEN/$LABEL" 2>/dev/null || true)"
kod="$(echo "$holat" | sed -n 's/.*last exit code = \([0-9][0-9]*\).*/\1/p' | head -1)"
if echo "$holat" | grep -q "state = running"; then
  :
elif [ -n "$kod" ] && [ "$kod" != 0 ] && [ "$kod" != 75 ]; then
  qaytar
fi
echo "OK: $LABEL o'rnatildi ($(head -1 "$DEST/MANBA"))."
if [ ! -f "$DEST/koprik.session" ]; then
  echo "Keyingi qadam (bir marta, o'zingiz): open ~/.abba-koprik/kirish.command — Terminal oynasida Telegram'ga kirish"
fi
echo "Log: $DEST/koprik.log · holat: cd ~/.abba-koprik && /usr/bin/python3 -m koprik holat"
