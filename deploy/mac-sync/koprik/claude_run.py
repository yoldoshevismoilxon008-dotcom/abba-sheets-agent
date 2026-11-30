"""`claude -p` ni xavfsiz yurgizish: buyruq, toza muhit (FAQAT obuna), natijani tushunish.

Sinab ko'rilgan (2.1.332, 28.11.2026):
  * ~/.claude/settings.json da defaultMode=bypassPermissions → har chaqiruvda --permission-mode manual;
  * cwd=~ da ~/.claude/settings.local.json ning 286 ta allow qoidasi (python3 *, curl, rm …) amal
    qilardi → --setting-sources user (CLAUDE.md, hook'lar, mod'lar qoladi; o'sha qoidalar — yo'q);
  * --permission-prompt-tool argumenti: {"tool_name", "input", "tool_use_id"}; javob — bitta text blok;
  * --session-id (yangi) va --resume (davom) -p bilan ishlaydi, sessiya ID o'zgarmaydi;
  * --disallowedTools mcp__koprik__ruxsat asbobni modeldan yashiradi, ruxsat yo'li ishlayveradi.
Bayroqlar --resume da tiklanmaydi — har chaqiruvda hammasi qayta beriladi.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from pathlib import Path

PROMPT_TOOL = "mcp__koprik__ruxsat"

TIZIM = (
    "Siz egasining Mac'idagi Claude Code'siz, lekin egasi siz bilan Telegram'dagi WALL-E boti orqali "
    "(ko'pincha telefondan) gaplashmoqda. Javobingiz Telegram xabari bo'lib boradi: qisqa va aniq "
    "yozing, katta jadval va uzun kod bloklaridan qoching. "
    "Ruxsatlar: loyiha papkalarini o'qish va internetdan qidirish so'ralmaydi; fayl yozish/tahrirlash, "
    "terminal buyruqlari (faqat-o'qishdan tashqari), sahifa ochish va boshqa amallar uchun egasidan "
    "Telegram'da 🔐 karta orqali so'raladi. Har kartani egasi telefonda o'qiydi — buyruqlarni qisqa va "
    "tushunarli qiling, bir nechta ishni bitta uzun buyruqqa tiqmang. Rad etilsa yoki egasi shart "
    "qo'ysa («ha, lekin …») — shunga moslab qayta so'rang, boshqa yo'l bilan aylanib o'tmang. Egasiga "
    "savol beradigan vosita yo'q: noaniq bo'lsa eng oqilona variantni tanlang va javob oxirida qisqa "
    "savol bering. Bu yurishda CLAUDE.md dagi «miyaga yozish» qoidasi o'rniga: ~/claude-brain ga "
    "yozmang (suhbat miyaga avtomatik yig'iladi), egasi aniq so'rasa — karta orqali. macOS himoyasi "
    "sabab ~/Documents, ~/Desktop va ~/Downloads ochilmasligi mumkin. Sirlarni (.env, tokenlar, "
    "sessiya fayllari) o'qimang va javobga chiqarmang. Ko'prikni qayta o'rnatish (koprik_install.sh) "
    "shu suhbatni to'xtatadi."
)

# Asosiy himoya — ALLOWLIST (--tools): modelga faqat shu o'rnatilgan asboblar ko'rinadi. Qolganlari
# (SendMessage/ListAgents — egasining bypass sessiyalariga kartasiz xabar, Workflow, Cron, RemoteTrigger,
# Monitor, Artifact …) umuman yo'q. 2.1.332 da sinalgan: ruxsat so'rash yo'li ishlayveradi; WebFetch
# asosiy ro'yxatda chiqmaydi (web-fetch agenti orqali ishlaydi — so'rovi baribir kartaga keladi).
ASBOBLAR = ("Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit", "Bash", "WebFetch", "WebSearch",
            "TodoWrite", "Agent", "Skill", "TaskStop", "ToolSearch")

# Qo'shimcha (allowlist'ga qaramay) yashiriladiganlar: egasiga savol/rejim almashtirish Telegram'da
# ishlamaydi; ruxsat asbobining o'zini model chaqira olmasin (soxta karta yubora olmasin).
YASHIRIN = ("AskUserQuestion", "ExitPlanMode", "EnterPlanMode", PROMPT_TOOL, "CronCreate",
            "CronDelete", "RemoteTrigger", "SendMessage", "ListAgents", "Workflow", "ScheduleWakeup",
            "PushNotification", "SendUserFile", "SendUserMessage", "Monitor", "Artifact")

# Hech qachon (ruxsat so'ralmasdan ham) o'qilmaydi. Read qoidasi Grep/Glob, shu yo'lga yozish va
# Bash'dagi cat/head/tail ni ham yopadi (ixtiyoriy subprocess'ni emas — u ruxsat kartasidan o'tadi).
# Bu ro'yxat — qo'shimcha himoya: erkin o'qish baribir faqat «oqish» papkalarida (--add-dir).
SIRLAR = (
    "~/.ssh/**", "~/.aws/**", "~/.gnupg/**", "~/.config/**", "~/.kube/**", "~/.docker/**",
    "~/.netrc", "~/.npmrc", "~/.pypirc", "~/.git-credentials", "~/.claude.json", "~/.railway/**",
    "~/.codex/**", "~/.claude/.credentials.json", "~/.claude/projects/**", "~/.claude/file-history/**",
    "~/.claude/history.jsonl", "~/.claude/sessions/**", "~/.zsh_history", "~/.bash_history",
    "~/.python_history", "~/.zsh_sessions/**", "~/Library/Keychains/**",
    "~/abba-sheets-agent/credentials/**", "**/.git/config", "**/.git-credentials", "**/.netrc",
    "**/.env", "**/.env.*", "**/*.session", "**/*.session-journal", "**/credentials.json",
    "**/service_account*.json", "**/client_secret*.json", "**/token.json", "**/token.pickle",
    "**/*.pem", "**/*.key", "**/*.p12", "**/id_rsa*", "**/id_ed25519*",
)

_LIMIT_RE = re.compile(r"(?i)(hit your [^\n.]{0,40}limit|reached your [^\n.]{0,40}limit|"
                       r"out of usage|usage limit)")
_RESET_RE = re.compile(r"(?i)resets?\s+([^\n·|]{1,40})")
_AUTH_RE = re.compile(r"(?i)(not logged in|please run /login|run /login|invalid api key|"
                      r"authentication[_ ]error|oauth token (has )?expired|token has expired|"
                      r"invalid_grant|unauthori[sz]ed)")
_YOQ_SESSIYA = re.compile(r"(?i)no conversation found")
_BAND_SESSIYA = re.compile(r"(?i)session id \S+ is already in use")


def _naqsh(yol, uy):
    """Ruxsat qoidasi yo'li: uy ichida «~/…», tashqarida «//abs» (gitignore sintaksisi)."""
    s = str(yol).strip().rstrip("/")
    if s.startswith("~/") or s == "~":
        return s
    p = Path(os.path.expanduser(s))
    try:
        return "~/" + str(p.resolve().relative_to(Path(uy).resolve()))
    except ValueError:
        return "/" + str(p)          # «/abs» → «//abs»


def oqish_papkalari(sz):
    """--add-dir: shu papkalarni o'qish ruxsatsiz (mavjudlari, uy ichidagi to'liq yo'l bilan)."""
    natija = []
    for p in sz["oqish"]:
        y = Path(os.path.expanduser(str(p))).resolve()
        if y.is_dir() and str(y) not in natija:
            natija.append(str(y))
    return natija


def ruxsat_etilgan(sz):
    """Ruxsat so'ralmaydigan yagona qo'shimcha amal — internetdan qidirish. Tahrir yo'q (hammasi
    karta orqali; ko'p tahrirga «ha hammasi»), sahifa ochish ham karta orqali (egasi xabarida
    yuborgan havola bundan mustasno — buni ishchi.Koprik o'zi tasdiqlaydi)."""
    return ["WebSearch"]


def man_etilgan(sz):
    oz = _naqsh(sz.dir, sz.uy)
    oz_qism = [f"Read({oz}/state/**)", f"Edit({oz}/state/**)", f"Edit({oz}/koprik/**)",
               f"Edit({oz}/sozlama.json)", f"Edit({oz}/MANBA)",
               "Edit(~/Library/LaunchAgents/com.abba.koprik.plist)"]
    return list(YASHIRIN) + [f"Read({p})" for p in SIRLAR] + oz_qism


def buyruq(sz, *, mcp_fayl, sessiya, yangi):
    """Prompt stdin orqali beriladi (argv'da emas: `ps` da ko'rinmasin, variadic bayroqlar yutmasin)."""
    a = [str(sz["claude"]), "-p", "--output-format", "json",
         "--permission-mode", "manual", "--setting-sources", "user",
         "--strict-mcp-config", "--mcp-config", str(mcp_fayl),
         "--permission-prompt-tool", PROMPT_TOOL,
         "--append-system-prompt", TIZIM,
         "--max-turns", str(int(sz["max_turns"]))]
    if sz["byudjet_usd"]:
        a += ["--max-budget-usd", f"{float(sz['byudjet_usd']):g}"]
    if sz["model"]:
        a += ["--model", str(sz["model"])]
    if sz["effort"]:
        a += ["--effort", str(sz["effort"])]
    a += ["--session-id", str(sessiya)] if yangi else ["--resume", str(sessiya)]
    papkalar = oqish_papkalari(sz)
    if papkalar:
        a += ["--add-dir", *papkalar]
    a += ["--tools", ",".join(ASBOBLAR)]
    a += ["--allowedTools", *ruxsat_etilgan(sz)]
    a += ["--disallowedTools", *man_etilgan(sz)]
    return a


SERVER_TIMEOUT_MS = 100_000_000     # ~28 soat: claude'ning 30 daqiqalik bo'sh turish chegarasi ham shu
                                    # bo'ladi (idle = max(30 daq, timeout)) — Mac uxlab qolsa ham ruxsat
                                    # chaqiruvi uzilmaydi; ruxsatni kutish chegarasini server o'zi yuritadi


def mcp_sozlama(sz, run_id, python, server):
    """Har yurish uchun alohida MCP config (sir yo'q): faqat ko'prikning ruxsat serveri."""
    return {"mcpServers": {"koprik": {
        "command": str(python),
        "args": [str(server)],
        "timeout": SERVER_TIMEOUT_MS,
        "env": {"KOPRIK_RUXSAT": str(sz.pochta), "KOPRIK_RUN": str(run_id),
                "KOPRIK_KUTISH": str(int(float(sz["ruxsat_daq"]) * 60)),
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"},
    }}}


# Muhit faqat ro'yxatdan quriladi (aksincha emas): ANTHROPIC_*, CLAUDE_CODE_* (sessiya, proxy, bulut
# provayder), TELEGRAM_* (Telegram plagini botni so'rab 409 qilardi) — hech biri o'tmaydi.
OTKAZILADI = ("HOME", "USER", "LOGNAME", "TMPDIR", "SSH_AUTH_SOCK", "__CF_USER_TEXT_ENCODING")
OBUNA_ENV = "CLAUDE_CODE_OAUTH_TOKEN"       # yagona ruxsat etilgan auth o'zgaruvchisi (obuna tokeni)


def bola_muhit(base=None):
    base = os.environ if base is None else base
    env = {k: base[k] for k in OTKAZILADI if base.get(k)}
    env.setdefault("HOME", os.path.expanduser("~"))
    uy = env["HOME"]
    env["PATH"] = f"{uy}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    env["LANG"] = base.get("LANG") or "en_US.UTF-8"
    env["SHELL"] = "/bin/zsh"
    env["CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"] = "0"   # ruxsat kutish (uyqu) uzilmasin
    env["KOPRIK_ICHIDA"] = "1"                        # o'rnatuvchi o'zini ajratib yurgizadi
    env["CLAUDE_CODE_HARBOR_KITE"] = "0"              # sessiyalararo xabar (SendMessage) — qo'shimcha o'chirish
    if base.get(OBUNA_ENV):
        env[OBUNA_ENV] = base[OBUNA_ENV]
    return env


# ---------------------------------------------------------------- yurgizish

async def _oqi(oqim, joy):
    while True:
        bolak = await oqim.read(65536)
        if not bolak:
            return
        joy.append(bolak)


async def toxtat(proc, yumshoq=20, qattiq=10):
    """SIGINT (Claude turn'ni toza yopadi) → SIGTERM → SIGKILL, butun jarayon guruhiga."""
    for sig, kut in ((signal.SIGINT, yumshoq), (signal.SIGTERM, qattiq), (signal.SIGKILL, 5)):
        if proc.returncode is not None:
            return
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            await asyncio.wait_for(proc.wait(), kut)
            return
        except asyncio.TimeoutError:
            continue


async def yurgiz(cmd, prompt, env, cwd, vaqt_s, jarayon=None):
    """(rc, stdout, stderr, vaqt_tugadi). jarayon(proc) — chaqiruvchiga proc (to'xtatish uchun).
    O'z jarayon guruhida: vaqt tugasa Claude'ning bolalari (Bash, MCP server) ham to'xtaydi.
    Vaqt — time.monotonic: Mac uxlagan vaqt hisoblanmaydi."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env, cwd=str(cwd), start_new_session=True)
    if jarayon:
        jarayon(proc)
    uygoq = None
    try:                                     # ish davomida Mac o'zi uxlab qolmasin (qopqoq yopilsa — uxlaydi)
        uygoq = await asyncio.create_subprocess_exec(
            "/usr/bin/caffeinate", "-i", "-w", str(proc.pid),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        pass
    out, err = [], []
    t_out = asyncio.ensure_future(_oqi(proc.stdout, out))
    t_err = asyncio.ensure_future(_oqi(proc.stderr, err))
    vaqt_tugadi = False
    try:
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        try:
            proc.stdin.close()
        except Exception:                    # noqa: BLE001
            pass
    try:
        await asyncio.wait_for(proc.wait(), vaqt_s)
    except asyncio.TimeoutError:
        vaqt_tugadi = True
        await toxtat(proc)
    except asyncio.CancelledError:
        await toxtat(proc, yumshoq=5, qattiq=5)
        raise
    finally:
        # Fon jarayoni stdout'ni ochiq ushlab qolsa ham osilib qolmaymiz: 15 s, keyin borini olamiz
        done, pending = await asyncio.wait({t_out, t_err}, timeout=15)
        for t in pending:
            t.cancel()
        if uygoq is not None and uygoq.returncode is None:
            try:
                uygoq.kill()
            except ProcessLookupError:
                pass
    return (proc.returncode, b"".join(out).decode("utf-8", "replace"),
            b"".join(err).decode("utf-8", "replace"), vaqt_tugadi)


# ---------------------------------------------------------------- natija

def _json_natija(stdout):
    s = (stdout or "").strip()
    if not s:
        return None
    try:
        d = json.loads(s)
        return d if isinstance(d, dict) else None
    except ValueError:
        pass
    for qator in reversed(s.splitlines()):
        qator = qator.strip()
        if qator.startswith("{"):
            try:
                d = json.loads(qator)
                if isinstance(d, dict) and d.get("type") == "result":
                    return d
            except ValueError:
                continue
    return None


def limit_izohi(matn):
    s = str(matn or "")
    if not _LIMIT_RE.search(s):
        return None
    m = _RESET_RE.search(s)
    return m.group(1).strip() if m else ""


def natija(rc, stdout, stderr, vaqt_tugadi=False):
    """→ {"tur": ok|limit|auth|vaqt|chegara|yoq_sessiya|xato, "matn", "sessiya", "rad", "narx", "reset"}"""
    d = _json_natija(stdout)
    n = {"tur": "xato", "matn": "", "sessiya": None, "rad": [], "narx": None, "reset": None,
         "json": d is not None}
    if d is not None:
        n["matn"] = str(d.get("result") or "")
        n["sessiya"] = d.get("session_id")
        n["narx"] = d.get("total_cost_usd")
        n["rad"] = [str((x or {}).get("tool_name") or "?") for x in (d.get("permission_denials") or [])
                    if isinstance(x, dict)]
        sub = str(d.get("subtype") or "")
        xatolar = " ".join(str(e) for e in (d.get("errors") or []))
        if not d.get("is_error") and sub == "success" and not vaqt_tugadi:
            n["tur"] = "ok"
            return n
        hammasi = " ".join((n["matn"], xatolar, stderr or ""))
        r = limit_izohi(hammasi)
        if r is not None:
            n.update(tur="limit", reset=r)
        elif sub in ("error_max_turns", "error_max_budget_usd"):
            n["tur"] = "chegara"
            n["chegara"] = "qadamlar" if sub == "error_max_turns" else "byudjet"
        elif vaqt_tugadi:
            n["tur"] = "vaqt"
        elif _YOQ_SESSIYA.search(hammasi):
            n["tur"] = "yoq_sessiya"
        elif _BAND_SESSIYA.search(hammasi):
            n["tur"] = "band_sessiya"
        elif _AUTH_RE.search(hammasi):
            n["tur"] = "auth"
        else:
            n["matn"] = n["matn"] or xatolar or (stderr or "")[-400:]
        return n
    hammasi = (stdout or "") + "\n" + (stderr or "")
    r = limit_izohi(hammasi)
    if r is not None:
        n.update(tur="limit", reset=r)
    elif vaqt_tugadi:
        n["tur"] = "vaqt"
    elif _YOQ_SESSIYA.search(hammasi):
        n["tur"] = "yoq_sessiya"
    elif _BAND_SESSIYA.search(hammasi):
        n["tur"] = "band_sessiya"
    elif _AUTH_RE.search(hammasi):
        n["tur"] = "auth"
    else:
        n["matn"] = hammasi.strip()[-400:] or f"claude chiqish kodi {rc}"
    return n


def auth_holati(sz, env, timeout=20):
    """`claude auth status` → (yaxshimi, authMethod). Inference emas, limit sarflamaydi. Email va
    org qaytarilmaydi."""
    import subprocess
    try:
        r = subprocess.run([str(sz["claude"]), "auth", "status"], capture_output=True, text=True,
                           timeout=timeout, env=env, cwd=str(sz.uy))
        d = json.loads((r.stdout or "").strip() or "{}")
    except Exception:                       # noqa: BLE001 — yo'q binar, JSON emas, timeout
        return False, ""
    if not isinstance(d, dict):
        return False, ""
    usul = str(d.get("authMethod") or "")
    return bool(d.get("loggedIn")) and usul in ("claude.ai", "oauth_token"), usul
