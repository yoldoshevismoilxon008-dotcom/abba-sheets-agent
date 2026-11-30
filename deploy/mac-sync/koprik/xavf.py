"""Ruxsat xavfi: «ha hammasi» qaysi tahrirlarga TARQALMAYDI, loyiha ildizi, launchd papkalari.

Ko'rik saboqlari (28–29.11):
  * ruxsatsiz tahrir launchd ishga tushiradigan skriptga (brain-push.sh, vault_pull.sh) yetsa — keyingi
    10 daqiqada egasi nomidan kartasiz kod bajariladi; miyaga yozilgan qator egasining bypass
    sessiyalariga SessionStart hook orqali yuklanadi;
  * APFS katta-kichik harfni (va Unicode variantlarini) farqlamaydi: «.GIT/config» = «.git/config»,
    «~/Claude-Brain» = «~/claude-brain» — nomlar faqat kanon(…) orqali solishtiriladi;
  * «.git» FAYLI (gitfile) va gitdir tuzilmasi (HEAD, config) yangi fayl sifatida yozilsa, keyingi
    `git status` hujumchi config'idagi fsmonitor'ni bajaradi.
Shuning uchun «ha hammasi» faqat: git loyihasi ichidagi, MAVJUD, kod/matn turidagi, xavfli bo'lmagan
fayllarni tahrirlashga tarqaladi. Qolgan hamma narsa — har safar alohida karta (egasi ko'rib, «ha» deydi).
"""
from __future__ import annotations

import os
import plistlib
import re
import unicodedata
from pathlib import Path


def kanon(s):
    """APFS kabi solishtirish: NFC + casefold (ſ→s, ﬁ→fi, ı→i)."""
    return unicodedata.normalize("NFC", str(s)).casefold().replace("ı", "i")


XAVFLI_NOMLAR = frozenset(kanon(x) for x in (
    "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "GEMINI.md", ".envrc", "Makefile", "GNUmakefile",
    "justfile", "Taskfile.yml", "Taskfile.yaml", "package.json", "package-lock.json", "composer.json",
    "Gemfile", "Rakefile", "Procfile", "conftest.py", "setup.py", "setup.cfg", "pyproject.toml",
    "pytest.ini", "tox.ini", "noxfile.py", ".pre-commit-config.yaml", "Dockerfile", ".gitattributes",
    ".gitmodules", ".gitconfig", ".gitignore", ".npmrc", ".yarnrc", ".yarnrc.yml", ".pnpmfile.cjs", ".pnp.cjs",
    ".pnp.loader.mjs", "lefthook.yml", "lefthook.yaml", ".lefthook.yml", "bunfig.toml",
    ".devcontainer.json", "gradle-wrapper.properties", ".mcp.json", "sitecustomize.py",
    "usercustomize.py", "repo.conf", ".tool-versions",
))
XAVFLI_QOSHIMCHA = (".sh", ".command", ".zsh", ".bash", ".fish", ".plist", ".service", ".conf", ".pth",
                    ".pyc", ".so", ".dylib")
XAVFLI_PAPKA = frozenset(kanon(x) for x in (
    ".git", ".github", ".githooks", ".husky", ".vscode", ".idea", ".devcontainer", ".cargo", ".yarn",
    ".mvn", ".cursor", ".gemini", ".zed", "node_modules", "__pycache__", "site-packages", "venv", ".venv",
))
# Oxirgi qism shunday nomlangan fayl — git ichki faylining o'zi bo'lishi mumkin (gitdir tuzilmasi)
GITDIR_NOMLAR = frozenset({"head", "config", "config.worktree", "packed-refs", "commondir", "gitdir",
                           "index", "orig_head", "fetch_head", "description"})
TIZIM_PAPKA = frozenset(kanon(x) for x in (
    "Library", ".claude", ".ssh", ".config", ".gnupg", ".aws", ".local", ".railway", ".codex",
    "Applications", ".docker", ".kube", ".npm", ".cache"))
# «ha hammasi» faqat shu turdagi fayllarga (kod va matn) tarqaladi
OK_KENGAYTMA = frozenset({
    ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".sass", ".less",
    ".html", ".htm", ".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".sql", ".go", ".rs",
    ".java", ".kt", ".swift", ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".dart",
    ".ipynb", ".svg", ".xml", ".rst", ".tex",
})
_CONFIG_JS = re.compile(r".+\.config\.(?:js|cjs|mjs|ts|cts|mts)$")
_XAVFLI_BOSH = (".eslintrc", ".babelrc", "babel.config", "docker-compose", "compose.", ".prettierrc")


def _yechim(yol):
    try:
        return Path(os.path.expanduser(str(yol))).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _kyol(p):
    return "/".join(kanon(q) for q in str(p).split("/"))


def ichida(p, papka):
    """p == papka yoki papka ichida (APFS kabi registrsiz)."""
    a, b = _kyol(p), _kyol(papka).rstrip("/")
    return a == b or a.startswith(b + "/")


def launchd_papkalar(uy, agents=None):
    """~/Library/LaunchAgents/*.plist dagi dastur va ish papkalari (uy ichidagilari)."""
    uy_r = _yechim(uy)
    d = Path(agents) if agents else Path(uy) / "Library" / "LaunchAgents"
    natija = set()
    if uy_r is None or not d.is_dir():
        return natija
    for f in sorted(d.glob("*.plist")):
        try:
            with open(f, "rb") as fh:
                p = plistlib.load(fh)
        except Exception:                   # noqa: BLE001 — buzuq plist e'tiborsiz
            continue
        if not isinstance(p, dict):
            continue
        yollar = [x for x in (p.get("ProgramArguments") or []) if isinstance(x, str)]
        yollar += [p[k] for k in ("Program", "WorkingDirectory") if isinstance(p.get(k), str)]
        for y in yollar:
            if not y.startswith(("/", "~")):
                continue
            r = _yechim(y)
            if r is None or not ichida(r, uy_r) or _kyol(r) == _kyol(uy_r):
                continue
            try:
                papka = r if r.is_dir() else r.parent
            except OSError:
                continue
            if _kyol(papka) != _kyol(uy_r):
                natija.add(papka)
    return natija


def _worktree_ichida(k):
    """…/.claude/worktrees/<nom>/… — alohida nusxa (launchd uni ishga tushirmaydi). k — kanon qismlar."""
    for i, q in enumerate(k[:-2]):
        if q == ".claude" and k[i + 1] == "worktrees":
            return i + 3                    # worktree ichidagi birinchi qism indeksi
    return None


def xavfli_yol(yol, uy, launchd=()):
    """Sabab (str) yoki None. Sabab bo'lsa — bu tahrir «ha hammasi» bilan avtomatik tasdiqlanmaydi."""
    p, uy_r = _yechim(yol), _yechim(uy)
    if p is None or uy_r is None:
        return "yo'l aniqlanmadi"
    if not ichida(p, uy_r) or _kyol(p) == _kyol(uy_r):
        return "uy papkasidan tashqarida"
    qismlar = p.parts[len(uy_r.parts):]
    k = [kanon(q) for q in qismlar]
    if len(k) == 1:
        return "uy papkasining o'zidagi fayl (shell va dastur sozlamalari)"
    if k[0] in TIZIM_PAPKA or k[0].startswith(".abba-"):
        return "tizim yoki xizmat papkasi"
    if k[0] == "claude-brain":
        return "miya — boshqa sessiyalarga avtomatik yuklanadi"
    wt = _worktree_ichida(k)
    for i, q in enumerate(k):               # oxirgi qism ham («.git» fayli — gitfile)
        if wt is not None and i < wt:
            continue                        # «.claude/worktrees/<nom>» ning o'zi — ruxsat
        if q == ".claude":
            return ".claude sozlama papkasi"
        if q == ".git":
            return ".git — git sozlamasi va hook'lar"
        if q in XAVFLI_PAPKA and i < len(k) - 1:
            return f"{qismlar[i]} papkasi"
    nom = k[-1]
    if (nom in XAVFLI_NOMLAR or (nom.startswith("requirements") and nom.endswith(".txt"))
            or _CONFIG_JS.match(nom) or nom.startswith(_XAVFLI_BOSH)):
        return f"{qismlar[-1]} — avtomatik yuklanadi yoki bajariladi"
    if nom.endswith(XAVFLI_QOSHIMCHA) or (nom.startswith(".") and nom.endswith("rc")):
        return "skript yoki sozlama fayli"
    if nom in GITDIR_NOMLAR:
        return "git ichki fayliga o'xshaydi"
    if wt is None:
        for papka in launchd:
            if ichida(p, papka):
                return "launchd avtomatik ishga tushiradigan papka"
    return None


def loyiha_ildizi(yol, uy):
    """Eng yaqin git ildizi (worktree'da «.git» — fayl). Topilmasa yoki tekshirib bo'lmasa — None
    (git'siz papkaga «ha hammasi» berilmaydi: ~/Projects kabi bir nechta loyihali papka bo'lishi mumkin)."""
    p, uy_r = _yechim(yol), _yechim(uy)
    if p is None or uy_r is None or not ichida(p, uy_r) or _kyol(p) == _kyol(uy_r):
        return None
    for q in [p] + list(p.parents):
        if _kyol(q) == _kyol(uy_r):
            return None
        try:
            if (q / ".git").exists():
                return q
        except OSError:                     # TCC, ENAMETOOLONG — tekshirib bo'lmadi
            return None
    return None


def avto_tahrir(yol, ildiz, uy, launchd=()):
    """«ha hammasi» shu tahrirga tarqaladimi → (bool, sabab). Faqat: o'sha git loyihasi ichidagi,
    MAVJUD, kod/matn turidagi, xavfsiz nomli fayl; yo'lda faqat ASCII."""
    try:
        p = _yechim(yol)
        if p is None:
            return False, "yo'l aniqlanmadi"
        if not (str(yol).isascii() and str(p).isascii()):
            return False, "yo'lda lotin bo'lmagan belgi"
        sabab = xavfli_yol(p, uy, launchd)
        if sabab:
            return False, sabab
        if not p.is_file():
            return False, "yangi fayl — faqat mavjud fayllar avtomatik"
        if kanon(p.suffix) not in OK_KENGAYTMA:
            return False, "fayl turi — faqat kod va matn fayllari avtomatik"
        r = loyiha_ildizi(p, uy)
        if r is None or _kyol(r) != _kyol(_yechim(ildiz) or ""):
            return False, "boshqa loyiha"
        return True, ""
    except OSError:
        return False, "yo'l tekshirilmadi"
