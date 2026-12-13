#!/usr/bin/env python3
"""Спільне для FSR 4 Lite (hlx.py) та інших модулів: завантаження, sha256, античит, тека з .exe гри,
правка OptiScaler.ini, REFramework (nightly praydog). Колись жило в optiscaler.py (старий OptiScaler
AutoFPS прибрано в 0.87; його відкат — opti_legacy.py)."""
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402

# маркери файлів, які клав старий OptiScaler / «один файл» AutoFPS — hlx.py визнає їх своїми
MARKER = "AUTOFPS_OPTISCALER.json"
DIRECT_MARKER = "AUTOFPS_FSR4.json"

REF_NIGHTLY_API = "https://api.github.com/repos/praydog/REFramework-nightly/releases/latest"

ANTICHEAT_MARKERS = ["EasyAntiCheat", "EasyAntiCheat_EOS", "BattlEye", "BEService",
                     "start_protected_game.exe", "vgk.sys", "EAAntiCheat"]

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


def has_anticheat(install):
    for m in ANTICHEAT_MARKERS:
        if glob.glob(os.path.join(install, m)) or glob.glob(os.path.join(install, "*", m)) or \
                glob.glob(os.path.join(install, "*", "*", m)):
            return m
    return None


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
    with open(path, encoding="utf-8", errors="replace") as f:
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
    with open(path, "w", encoding="utf-8") as f:
        f.write(nl.join(lines) + nl)


def _release_asset(release, name):
    for a in release.get("assets", []):
        if a.get("name", "").lower() == name.lower():
            d = str(a.get("digest") or "")
            return {"url": a["browser_download_url"], "tag": release.get("tag_name", ""),
                    "sha256": d.split(":", 1)[1] if d.startswith("sha256:") else ""}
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
    http_get(info["url"], arc, timeout=300)
    if info.get("sha256") and sha256(arc) != info["sha256"]:
        os.remove(arc)
        raise RuntimeError("контрольна сума REFramework не збігається — завантаження відкинуто")
    with zipfile.ZipFile(arc) as z:
        names = [n for n in z.namelist() if os.path.basename(n).lower() == "dinput8.dll"]
        if not names:
            raise RuntimeError("в архіві REFramework немає dinput8.dll")
        with z.open(names[0]) as src, open(dll, "wb") as out:
            shutil.copyfileobj(src, out)
    os.remove(arc)
    return dll, info["tag"]
