#!/usr/bin/env python3
"""Спільне для FSR 4 Lite (hlx.py) та інших модулів: завантаження, sha256, античит, тека з .exe гри,
правка OptiScaler.ini, REFramework (nightly praydog). Колись жило в optiscaler.py (старий OptiScaler
AutoFPS прибрано в 0.87; модуль його відкату opti_legacy.py — у 0.92)."""
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

# маркери файлів, які клав старий OptiScaler / «один файл» AutoFPS — hlx.py визнає їх своїми
MARKER = "AUTOFPS_OPTISCALER.json"
DIRECT_MARKER = "AUTOFPS_FSR4.json"

REF_NIGHTLY_API = "https://api.github.com/repos/praydog/REFramework-nightly/releases/latest"

# Маркери античиту (імена тек і файлів, без урахування регістру; шаблони fnmatch) → назва для гравця.
# Шукаємо до глибини ANTICHEAT_DEPTH: BattlEye в ARK лежить у ShooterGame/Binaries/Win64/BattlEye.
ANTICHEAT_MARKERS = [
    ("easyanticheat*", "EasyAntiCheat"), ("start_protected_game.exe", "EasyAntiCheat"),
    ("eaanticheat*", "EA Javelin"), ("battleye", "BattlEye"), ("beservice*", "BattlEye"),
    ("beclient*.dll", "BattlEye"), ("*gameguard*", "nProtect GameGuard"), ("nprotect*", "nProtect GameGuard"),
    ("xigncode*", "XIGNCODE3"), ("xhunter*.sys", "XIGNCODE3"), ("anticheatexpert*", "ACE (AntiCheatExpert)"),
    ("ace-*.dll", "ACE (AntiCheatExpert)"), ("ace-*.sys", "ACE (AntiCheatExpert)"), ("mhyprot*", "mhyprot"),
    ("vgk.sys", "Riot Vanguard"), ("vgc.exe", "Riot Vanguard"), ("faceit*", "FACEIT"),
    ("denuvo anti-cheat*", "Denuvo Anti-Cheat"), ("denuvoanticheat*", "Denuvo Anti-Cheat"),
    ("pnkbstr*", "PunkBuster"), ("equ8*", "EQU8"), ("hackshield*", "AhnLab HackShield"),
]
ANTICHEAT_DEPTH = 4
ANTICHEAT_BUDGET = 4.0              # с на обхід (велика гра на SD-карті) — інакше «невідомо»
ANTICHEAT_TTL = 3 * 86400           # «античиту немає» з кешу — не довше (глибокі зміни без зміни верхніх тек)
# перевірку не вдалося виконати (тека недоступна / забрало забагато часу): для викликачів — як античит
# (автоматично нічого не ставимо), але не кешуємо
ANTICHEAT_UNKNOWN = "невідомо (не вдалося перевірити теку гри)"

BAD_EXE = ["crashreport", "easyanticheat", "eac", "beclient", "eosbootstrap", "benchmark",
           "uninstall", "setup", "launcher", "updater", "bootstrap", "_redist", "prereq",
           "unitycrashhandler", "vc_redist", "dxsetup"]

# Ігри, де виконуваний файл не в корені або запускається через лаунчер
EXE_FIXUPS = {
    "1091500": "bin/x64",                     # Cyberpunk 2077
    "292030": "bin/x64_dx12",                 # The Witcher 3
    "1086940": "bin",                         # Baldur's Gate 3
    "1659040": "Retail",                      # HITMAN World of Assassination
    "1361210": "binaries",                    # Warhammer 40K: Darktide
    "552500": "binaries_dx12",                # Warhammer: Vermintide 2
}


def root_dir():
    """Кеш завантажень (REFramework) — той самий шлях, що й до 0.87."""
    return os.path.join(C.HOME, ".local", "share", "autofps", "optiscaler")


def _env():
    env = dict(os.environ)
    env.pop("LD_LIBRARY_PATH", None)  # бібліотеки Decky ламають системні програми
    env.pop("LD_PRELOAD", None)
    return env


def http_get(url, dest=None, timeout=60):
    """Завантаження через системний curl (у Decky-Python часто немає сертифікатів)."""
    curl = shutil.which("curl") or "/usr/bin/curl"
    cmd = [curl, "-fsSL", "--retry", "2", "-A", "AutoFPS-Decky", "--max-time", str(timeout)]
    if dest:
        cmd += ["-o", dest]
    cmd.append(url)
    r = subprocess.run(cmd, env=_env(), capture_output=True, timeout=timeout + 10)
    if r.returncode != 0:
        raise RuntimeError(f"не вдалося завантажити {url}: {r.stderr.decode(errors='ignore')[:200]}")
    return None if dest else r.stdout.decode("utf-8", errors="ignore")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ надійне завантаження
# Прийоми з dawoodtogoo2020-code/HelixSR-Decky (MIT): спершу розмір, потім SHA-256, і лише тоді
# розпакування; тимчасовий файл + os.replace. Чого в них немає, а тут є: докачка обірваного
# завантаження (HTTP Range, curl -C -) — 300 МБ не качаються з нуля після обриву Wi-Fi чи сну.

def _curl_resume(url, part, timeout):
    """Дописує part з місця обриву. Повертає (код curl, помилка)."""
    curl = shutil.which("curl") or "/usr/bin/curl"
    cmd = [curl, "-fsSL", "-A", "AutoFPS-Decky", "--max-time", str(timeout),
           "--speed-limit", "1024", "--speed-time", "60", "-C", "-", "-o", part, url]
    try:
        r = subprocess.run(cmd, env=_env(), capture_output=True, timeout=timeout + 10)
    except subprocess.TimeoutExpired:
        return 28, "тайм-аут"
    return r.returncode, r.stderr.decode(errors="ignore").strip()[:200]


def download_verified(url, dest, size, sha, timeout=3600, log=print, tries=3):
    """Завантаження з докачкою: <dest>.part лишається після обриву (наступна спроба дописує),
    розмір звіряється до хешу, SHA-256 — до перейменування в dest. Неправильний хеш — part
    видаляється (наступного разу з нуля). size=0 — розмір невідомий (лише хеш)."""
    part = dest + ".part"
    if os.path.lexists(dest):
        os.remove(dest)                       # готовий файл без перевірки (старий формат) — не довіряємо
    have = 0
    for attempt in range(1, tries + 1):
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if size and have > size:
            os.remove(part)                   # більше, ніж має бути, — зіпсований
            have = 0
        if not size or have < size:
            if have:
                log(f"докачую з {have / 2**20:.0f} МБ")
            rc, err = _curl_resume(url, part, timeout)
            have = os.path.getsize(part) if os.path.isfile(part) else 0
            if rc == 33 and os.path.isfile(part):
                os.remove(part)               # сервер не вміє докачку — наступна спроба з нуля
                have = 0
            if rc != 0 and not (size and have == size):
                log(f"завантаження обірвалось на {have / 2**20:.0f} МБ ({err or rc}), спроба {attempt}/{tries}")
                continue
        if size and have != size:
            log(f"завантажено {have} з {size} Б, спроба {attempt}/{tries}")
            continue
        if sha256(part) != sha:
            os.remove(part)
            raise RuntimeError("контрольна сума завантаження не збігається — відкинуто")
        os.replace(part, dest)
        return dest
    raise RuntimeError(f"завантаження не завершено ({have} з {size or '?'} Б) — наступна спроба докачає")


ZIP_MAX_MEMBERS = 30000
ZIP_MAX_TOTAL = 2 << 30
ZIP_MAX_RATIO = 1000


def zip_members(z, wanted, max_file=256 << 20):
    """Перевірені члени архіву (rel без кореневої теки, info): без zip-slip, симлінків, дублікатів,
    zip-бомб (загальний розмір і стиснення) — як safe_extract у HelixSR-Decky."""
    infos = z.infolist()
    if len(infos) > ZIP_MAX_MEMBERS:
        raise RuntimeError("в архіві забагато файлів")
    seen, total, out = set(), 0, []
    for info in infos:
        parts = info.filename.replace("\\", "/").split("/", 1)
        if len(parts) < 2 or info.is_dir():
            continue
        rel = parts[1]
        if not wanted(rel):
            continue
        if not rel or rel.startswith("/") or ".." in rel.split("/") or ":" in rel \
                or (info.external_attr >> 16) & 0o170000 == 0o120000 or info.file_size > max_file:
            raise RuntimeError(f"небезпечний файл в архіві: {rel}")
        if rel.lower() in seen:
            raise RuntimeError(f"файл двічі в архіві: {rel}")
        seen.add(rel.lower())
        total += info.file_size
        if total > ZIP_MAX_TOTAL or (info.compress_size and info.file_size / info.compress_size > ZIP_MAX_RATIO):
            raise RuntimeError("архів розпаковується в підозріло великий обсяг — відкинуто")
        out.append((rel, info))
    return out


def detect_engine(install):
    if glob.glob(os.path.join(install, "*", "Binaries", "Win64", "*Shipping*.exe")) or \
            glob.glob(os.path.join(install, "*", "Binaries", "WinGDK", "*Shipping*.exe")) or \
            os.path.isdir(os.path.join(install, "Engine", "Binaries")):
        return "unreal"
    if glob.glob(os.path.join(install, "re_chunk_000.pak*")) or \
            glob.glob(os.path.join(install, "*", "re_chunk_000.pak*")):
        return "re_engine"
    if glob.glob(os.path.join(install, "UnityPlayer.dll")) or \
            glob.glob(os.path.join(install, "*_Data", "app.info")):
        return "unity"
    return "generic"


def _ac_match(name):
    low = name.lower()
    for pat, label in ANTICHEAT_MARKERS:
        if fnmatch.fnmatchcase(low, pat):
            return label
    return None


def _ac_signature(install):
    """Підпис теки гри для кешу: mtime кореня і тек першого рівня (оновлення гри їх змінює)."""
    sig = [int(os.stat(install).st_mtime)]
    with os.scandir(install) as it:
        for e in sorted(it, key=lambda e: e.name):
            try:
                if e.is_dir(follow_symlinks=False):
                    sig.append(f"{e.name}:{int(e.stat(follow_symlinks=False).st_mtime)}")
            except OSError:
                continue
    return sig


def _ac_cache_file():
    return os.path.join(C.HOME, ".cache", "autofps", "anticheat.json")


def scan_anticheat(install, depth=ANTICHEAT_DEPTH, budget=ANTICHEAT_BUDGET):
    """Обхід теки гри до depth: назва античиту, None (немає) або ANTICHEAT_UNKNOWN (не встигли / помилка)."""
    t_end = time.monotonic() + budget
    base = install.rstrip("/\\")
    base_n = base.count(os.sep)
    errors = []
    for r, dirs, files in os.walk(base, onerror=errors.append):
        if time.monotonic() > t_end:
            return ANTICHEAT_UNKNOWN
        level = r.count(os.sep) - base_n
        for n in dirs + files:
            label = _ac_match(n)
            if label:
                return label
        if level + 1 >= depth:
            dirs[:] = []                     # глибше не йдемо (вміст тек на depth уже переглянуто за іменами)
    if errors and not os.path.isdir(base):
        return ANTICHEAT_UNKNOWN
    if errors and any(os.path.normpath(getattr(e, "filename", "") or "") == os.path.normpath(base) for e in errors):
        return ANTICHEAT_UNKNOWN             # саму теку гри прочитати не вдалося
    return None


def has_anticheat(install):
    """Античит у теці гри: назва (рядок), None — немає, ANTICHEAT_UNKNOWN — перевірити не вдалося
    (рядок, тож для викликачів це «є античит»: автоматично нічого не ставимо). Без урахування регістру,
    до глибини ANTICHEAT_DEPTH, з обмеженням часу; результат кешується за mtime тек гри."""
    if not install:
        return None
    try:
        key = os.path.realpath(install)
        sig = _ac_signature(key)
    except OSError:
        # теки гри немає — немає й античиту (викликачі самі перевіряють, чи гра встановлена);
        # є, але не читається — невідомо
        return ANTICHEAT_UNKNOWN if os.path.lexists(install) else None
    cache = C.load_json(_ac_cache_file(), {})
    hit = cache.get(key) if isinstance(cache, dict) else None
    if isinstance(hit, dict) and hit.get("sig") == sig and hit.get("v") == 2 and \
            (hit.get("ac") or time.time() - hit.get("t", 0) < ANTICHEAT_TTL):
        return hit.get("ac") or None
    res = scan_anticheat(key)
    if res != ANTICHEAT_UNKNOWN:
        try:
            cache = cache if isinstance(cache, dict) else {}
            cache[key] = {"sig": sig, "ac": res or "", "t": int(time.time()), "v": 2}
            if len(cache) > 300:             # старі записи (видалені ігри) — геть
                for k in sorted(cache, key=lambda k: cache[k].get("t", 0) if isinstance(cache[k], dict) else 0)[:-300]:
                    cache.pop(k, None)
            C.save_json(_ac_cache_file(), cache)
        except (OSError, TypeError, ValueError):
            pass
    return res


def _exe_score(exe, install, game_name):
    norm = exe.replace("\\", "/").lower()
    name = os.path.basename(norm)
    score = 0
    if norm.endswith("-win64-shipping.exe"):
        score += 300
    if "shipping.exe" in name:
        score += 220
    if "/binaries/win64/" in norm:
        score += 200
    if "/win64/" in norm:
        score += 80
    if os.path.dirname(exe) == install:
        score += 20
    g = re.sub(r"[^a-z0-9]", "", (game_name or "").lower())
    n = re.sub(r"[^a-z0-9]", "", os.path.splitext(name)[0])
    r = re.sub(r"[^a-z0-9]", "", os.path.basename(install).lower())
    if g and g in n:
        score += 120
    if r and r in n:
        score += 90
    if any(b in norm for b in BAD_EXE):
        score -= 200
    score -= norm.count("/")
    return score


def find_target(appid, install, game_name="", args=None):
    """Тека з основним .exe гри (куди кладеться проксі-бібліотека)."""
    if appid in EXE_FIXUPS and os.path.isdir(os.path.join(install, EXE_FIXUPS[appid])):
        return os.path.join(install, EXE_FIXUPS[appid])
    # гра з EAC: exe в корені — лише запускач (start_protected_game), справжній — у Settings.json EAC
    for d in ("EasyAntiCheat", "EasyAntiCheat_EOS"):
        eac = C.load_json(os.path.join(install, d, "Settings.json"), {}) or {}
        exe = str(eac.get("executable") or "").replace("\\", "/").lstrip("/")
        if exe and ".." not in exe.split("/") and os.path.isfile(os.path.join(install, exe)):
            return os.path.dirname(os.path.join(install, exe))
    engine = detect_engine(install)
    if engine == "unreal":
        ships = [p for p in glob.glob(os.path.join(install, "*", "Binaries", "Win*", "*Shipping*.exe"))
                 if "/Engine/" not in p]
        if ships:
            return os.path.dirname(sorted(ships)[0])
    # реальний .exe з команди запуску (якщо відомий і не лаунчер)
    for a in args or []:
        if a.lower().endswith(".exe") and a.startswith(install) and os.path.isfile(a) \
                and not any(b in a.lower() for b in BAD_EXE):
            return os.path.dirname(a)
    exes = []
    for depth in ("*.exe", "*/*.exe", "*/*/*.exe", "*/*/*/*.exe", "*/*/*/*/*.exe"):
        exes += glob.glob(os.path.join(install, depth))
    if not exes:
        return install
    best = max(exes, key=lambda e: _exe_score(e, install, game_name))
    return os.path.dirname(best)


def ini_set(path, overrides):
    """Оновлює OptiScaler.ini: {"Секція.Ключ": "значення"} або {"Ключ": …}."""
    with open(path, encoding="utf-8", errors="replace", newline="") as f:   # newline="": CRLF зберігаємо
        content = f.read()
    nl = "\r\n" if "\r\n" in content else "\n"
    lines = content.splitlines()
    sec_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")

    def upsert(section, key, value):
        # спершу шукаємо ключ будь-де: назви секцій між версіями OptiScaler змінюються
        kre = re.compile(rf"^\s*{re.escape(key)}\s*=")
        for i, line in enumerate(lines):
            if kre.match(line):
                lines[i] = f"{key}={value}"
                return
        if section is None:
            lines.append(f"{key}={value}")
            return
        for i, line in enumerate(lines):
            m = sec_re.match(line)
            if m and m.group(1) == section:
                lines.insert(i + 1, f"{key}={value}")
                return
        lines.extend(["", f"[{section}]", f"{key}={value}"])

    for k, v in overrides.items():
        section, key = k.split(".", 1) if "." in k else (None, k)
        upsert(section, key, v)
    import safe_io                             # 1.0: атомарно — обрив посеред запису не лишить обрізаний ini
    safe_io.atomic_write(path, (nl.join(lines) + nl).encode("utf-8"), respect_ro=False)


def _release_asset(release, name):
    for a in release.get("assets", []):
        if a.get("name", "").lower() == name.lower():
            d = str(a.get("digest") or "")
            return {"url": a["browser_download_url"], "tag": release.get("tag_name", ""),
                    "sha256": d.split(":", 1)[1] if d.startswith("sha256:") else "",
                    "size": int(a.get("size") or 0)}
    return None


def fetch_reframework(kind, asset, log=print):
    """REFramework nightly (praydog, уніфікована збірка) для Capcom з FSR 4 Lite.
    Повертає (шлях до dinput8.dll, тег). kind/asset — як раніше (лише «nightly»)."""
    import zipfile
    if kind != "nightly":
        raise RuntimeError("підтримується лише REFramework nightly")
    info = _release_asset(json.loads(http_get(REF_NIGHTLY_API, timeout=30)), "REFramework.zip")
    if not info:
        raise RuntimeError("не знайдено REFramework.zip у nightly")
    cache = os.path.join(root_dir(), "reframework", "nightly", "unified", re.sub(r"[^\w.-]", "_", info["tag"]))
    dll = os.path.join(cache, "dinput8.dll")
    if os.path.isfile(dll):
        return dll, info["tag"]
    os.makedirs(cache, exist_ok=True)
    arc = os.path.join(cache, "REFramework.zip")
    log(f"завантажую REFramework {info['tag']}")
    if not info.get("sha256"):
        # без контрольної суми від GitHub не знаємо, що саме завантажили — у гру таке не кладемо
        raise RuntimeError("GitHub не дав контрольну суму REFramework — не встановлюю неперевірене")
    download_verified(info["url"], arc, int(info.get("size") or 0), info["sha256"], timeout=300, log=log)
    tmp = dll + ".tmp"
    try:
        with zipfile.ZipFile(arc) as z:
            names = [n for n in z.namelist() if os.path.basename(n).lower() == "dinput8.dll"]
            if not names:
                raise RuntimeError("в архіві REFramework немає dinput8.dll")
            if z.getinfo(names[0]).file_size > 256 << 20:
                raise RuntimeError("dinput8.dll в архіві REFramework підозріло великий")
            with z.open(names[0]) as src, open(tmp, "wb") as out:   # CRC перевіряє zipfile
                shutil.copyfileobj(src, out)
        os.replace(tmp, dll)               # кеш бачить dll лише цілим
    finally:
        for p in (tmp, arc):
            if os.path.exists(p):
                os.remove(p)
    return dll, info["tag"]
