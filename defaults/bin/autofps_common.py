"""Спільний код для бекенда (main.py) і скриптів запуску (autotune.py)."""
import json
import os
import re

HOME = os.environ.get("AUTOFPS_HOME") or os.path.expanduser("~")
CFG_DIR = os.path.join(HOME, ".config", "autofps")
CACHE_DIR = os.path.join(HOME, ".cache", "autofps")
LOG_DIR = os.path.join(CACHE_DIR, "logs")
CURRENT_FILE = os.path.join(CACHE_DIR, "current.json")
SETTINGS_FILE = os.path.join(CFG_DIR, "settings.json")
GAMES_FILE = os.path.join(CFG_DIR, "games.json")
TUNE_FILE = os.path.join(CFG_DIR, "tune.json")
PROFILES_DIR = os.path.join(CFG_DIR, "profiles")
GAME_SETTINGS_FILE = os.path.join(CFG_DIR, "game_settings.json")

# Налаштування, які можна задати окремо для гри (як «профіль гри» у швидкому меню SteamOS)
PER_GAME_KEYS = ("bat_mode", "ac_mode", "quality_target", "auto_tdp", "auto_gpu_clock",
                 "mango_limiter", "respect_manual_graphics", "lock_config", "clean_picture", "skip_intros",
                 "ue5_tweak")

# файли налаштувань, які можна робити «лише читання» (гра тоді не перезапише підібране);
# реєстр Wine, сейви й PlayerPrefs — ніколи (там і прогрес, і все інше)
LOCKABLE_EXT = (".ini", ".xml", ".json", ".cfg", ".txt", ".lua", ".config", ".conf")


_FACTS = {}


def game_facts(appid):
    """Факти PCGamingWiki про гру (game_facts.json): e — рушій, dx — версії DirectX, vk — Vulkan,
    up — апскейлери, fg — генерація кадрів, ac — античит, ro — вікі радить «лише для читання»."""
    if "db" not in _FACTS:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_facts.json"),
                      encoding="utf-8") as f:
                _FACTS["db"] = json.load(f)
        except (OSError, ValueError):
            _FACTS["db"] = {}
    return _FACTS["db"].get(str(appid), {}) if appid else {}


def game_preset(appid):
    """Перевірений набір налаштувань гри (game_presets.json): graphics {engine, values}, mako {поля профілю}."""
    if "presets" not in _FACTS:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_presets.json"),
                      encoding="utf-8") as f:
                _FACTS["presets"] = json.load(f)
        except (OSError, ValueError):
            _FACTS["presets"] = {}
    return _FACTS["presets"].get(str(appid), {}) if appid else {}


def start_cap(appid, ext_fg):
    """Ліміт MangoHud (справжні кадри гри) на цей запуск — той, який виставить плагін. 0 — без нього.
    MangoHud перечитує файл при кожній зміні й перезапускає журнал — посеред гри це валило ігри."""
    s = settings_for(str(appid))
    saved = (load_json(GAMES_FILE, {}).get(str(appid)) or {})
    if not s.get("enabled", True):
        return 0
    if not ext_fg and not saved.get("mango_cap"):
        return 0                                   # без MAKO ліміт тримає gamescope (якщо він діє)
    dev = detect_device()
    if dev.get("tv"):
        return 0                                   # ТВ: свої рівні — плагін виставить у першу хвилину
    try:
        import power as P
        ac = P.on_ac()
    except Exception:  # noqa: BLE001
        ac = False
    mode = str(s.get("mode", ""))
    if s.get("power_profiles", True):
        m2 = str(s.get("ac_mode" if ac else "bat_mode", "same"))
        mode = mode if m2 == "same" else m2
    if s.get("stable_mode") and mode == "vrr":
        mode = "auto"
    mult = 1
    if ext_fg:
        try:
            import mako as M
            if not saved.get("mako_cap_off") and M.cap_usable(ac, str(appid)):
                return 0              # ліміт веде MAKO base_fps_cap — плагін ставить і міняє його посеред гри
            mult = max(1, M.multiplier(ac, str(appid)))
        except Exception:  # noqa: BLE001
            mult = 2
    max_hz = int(dev.get("max_hz", 120))
    if mode.isdigit():
        return max(1, min(int(mode), max_hz // mult))
    if mode == "vrr":
        return max_hz // mult
    return int(saved.get("base") or 0)


def lock_files(paths):
    """Зняти дозвіл на запис (гра не перезапише). Повертає список заблокованих."""
    out = []
    for p in paths or []:
        if not p or not p.lower().endswith(LOCKABLE_EXT) or os.path.basename(p).lower() == "user.reg":
            continue
        try:
            st = os.stat(p).st_mode
            os.chmod(p, st & ~0o222)
            out.append(p)
        except OSError:
            pass
    return out


def unlock_files(paths):
    for p in paths or []:
        try:
            st = os.stat(p).st_mode
            os.chmod(p, st | 0o200)
        except OSError:
            pass


def set_home(home):
    """Бекенд Decky знає домашню теку користувача явно — перевизначаємо шляхи."""
    global HOME, CFG_DIR, CACHE_DIR, LOG_DIR, CURRENT_FILE, SETTINGS_FILE
    global GAMES_FILE, TUNE_FILE, PROFILES_DIR, GAME_SETTINGS_FILE
    HOME = home
    CFG_DIR = os.path.join(HOME, ".config", "autofps")
    CACHE_DIR = os.path.join(HOME, ".cache", "autofps")
    LOG_DIR = os.path.join(CACHE_DIR, "logs")
    CURRENT_FILE = os.path.join(CACHE_DIR, "current.json")
    SETTINGS_FILE = os.path.join(CFG_DIR, "settings.json")
    GAMES_FILE = os.path.join(CFG_DIR, "games.json")
    TUNE_FILE = os.path.join(CFG_DIR, "tune.json")
    PROFILES_DIR = os.path.join(CFG_DIR, "profiles")
    GAME_SETTINGS_FILE = os.path.join(CFG_DIR, "game_settings.json")


def game_profile(appid):
    """Окремі налаштування гри {ключ: значення} або None (гра йде за загальними)."""
    if not appid:
        return None
    d = load_json(GAME_SETTINGS_FILE, {}).get(str(appid))
    if not isinstance(d, dict) or not d.get("enabled"):
        return None
    return {k: v for k, v in d.items() if k in PER_GAME_KEYS}


def settings_for(appid, base=None):
    """Загальні налаштування + окремі налаштування гри поверх них."""
    s = dict(load_json(SETTINGS_FILE, {}) if base is None else base)
    s.update(game_profile(appid) or {})
    return s


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    import threading
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def window_stats(vals):
    """Одна метрика FPS для всіх рішень плагіна: середнє, 5-й/10-й перцентилі, медіана."""
    v = [float(x) for x in vals if x is not None]
    if not v:
        return {"n": 0, "avg": 0.0, "p5": 0.0, "p10": 0.0, "p50": 0.0}
    return {"n": len(v), "avg": sum(v) / len(v), "p5": percentile(v, 0.05),
            "p10": percentile(v, 0.10), "p50": percentile(v, 0.5)}


def percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


DRM = "/sys/class/drm"


def external_display(drm=None):
    """Підключений зовнішній екран (HDMI / DP через USB-C): {"connector", "w", "h"} або None."""
    import glob as _g
    drm = drm or DRM
    for st in sorted(_g.glob(os.path.join(drm, "card*-*", "status"))):
        name = os.path.basename(os.path.dirname(st))
        if "eDP" in name or "Writeback" in name:
            continue
        try:
            with open(st, encoding="utf-8") as f:
                if f.read().strip() != "connected":
                    continue
            with open(os.path.join(os.path.dirname(st), "modes"), encoding="utf-8") as f:
                first = f.readline().strip()
        except OSError:
            continue
        m = re.match(r"^(\d+)x(\d+)", first)
        w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        return {"connector": name.split("-", 1)[1], "w": w, "h": h}
    return None


TV_RES = [(1280, 720), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)]


def tv_render_size(ext, max_h=1080):
    """Роздільність, у якій гра рендерить на телевізорі: не вище max_h (4K-телевізор → 1920×1080,
    gamescope сам масштабує на весь екран)."""
    if not ext or not ext.get("w"):
        return None
    w, h = int(ext["w"]), int(ext["h"])
    max_h = int(max_h or 0)
    if not max_h or h <= max_h:
        return w, h
    return int(round(w * max_h / h / 2)) * 2, max_h


def dock_resolution(handheld, tv_h):
    """Роздільність 16:9 для телевізора замість ручної 16:10 (без чорних смуг):
    найбільша стандартна 16:9 не вища за ручну й не вища за екран телевізора."""
    m = re.match(r"^(\d+)x(\d+)$", str(handheld or ""))
    h = int(m.group(2)) if m else 1080
    cands = [r for r in TV_RES if r[1] <= h and (not tv_h or r[1] <= tv_h)] or [TV_RES[0]]
    w, hh = cands[-1]
    return f"{w}x{hh}"


def panel_vrr_range():
    """Діапазон частот вбудованого екрана з EDID (дескриптор 0xFD): (min, max) Гц або None."""
    import glob as _g
    for path in _g.glob("/sys/class/drm/card*-eDP-*/edid"):
        try:
            with open(path, "rb") as f:
                d = f.read()
        except OSError:
            continue
        if len(d) < 128:
            continue
        for i in range(4):
            b = d[54 + 18 * i: 72 + 18 * i]
            if b[0:3] == b"\0\0\0" and b[3] == 0xFD:
                lo, hi = b[5], b[6]
                if b[4] & 0x01:
                    lo += 255
                if b[4] & 0x02:
                    hi += 255
                if 0 < lo < hi:
                    return lo, hi
    return None


def detect_device():
    name = read_text("/sys/class/dmi/id/product_name")
    family = read_text("/sys/class/dmi/id/product_family")
    version = read_text("/sys/class/dmi/id/product_version")
    ident = f"{name} {family} {version}"

    if name == "Jupiter":
        return {"id": "deck_lcd", "label": "Steam Deck LCD",
                "min_hz": 40, "max_hz": 60, "refresh_control": True,
                "tiers": [30, 40, 60], "res": [1280, 800],
                "quality_target": 40, "start_level": 5}
    if name == "Galileo":
        return {"id": "deck_oled", "label": "Steam Deck OLED",
                "min_hz": 45, "max_hz": 90, "refresh_control": True,
                "tiers": [30, 40, 45, 60, 90], "res": [1280, 800],
                "quality_target": 45, "start_level": 4}
    if "Legion Go S" in ident or name in ("83L3", "83N6", "83Q2", "83Q3"):
        # 120 Гц панель: 30/40/60/120 діляться рівно, тож частоту не міняємо
        return {"id": "legion_go_s", "label": "Lenovo Legion Go S",
                "min_hz": 60, "max_hz": 120, "refresh_control": False, "vrr": True,
                "quiet_profiles": True,   # ручний TDP (custom) гучний — керуємо профілями Lenovo
                # VRR: 47 і 90 теж плавні (екран підлаштовує частоту)
                "tiers": [30, 40, 47, 60, 90, 120], "res": [1920, 1200],
                "vrr_range": panel_vrr_range(),
                # ручна частота GPU: важкі ігри на «авто» тримають 1700–2300 МГц, а вище ~2300
                # SteamOS 3.9.5 обмежує процесор до 1397 МГц (ValveSoftware/SteamOS#2995)
                "gpu_manual_range": (1500, 2300),
                "quality_target": 40, "start_level": 4}   # 60 базових FPS у важких іграх недосяжні
    return {"id": "generic", "label": f"Невідомий пристрій ({name or '?'})",
            "min_hz": 60, "max_hz": 60, "refresh_control": False,
            "tiers": [30, 40, 60], "res": [1280, 800],
            "quality_target": 40, "start_level": 5}


def fg_multiplier_now(settings):
    """Множник генерації кадрів MAKO, з яким запускається гра ЗАРАЗ. Обгортка передає
    AUTOFPS_EXT_FG=1, якщо шар MAKO активний (ENABLE_MAKO=1)."""
    if os.environ.get("AUTOFPS_EXT_FG") != "1":
        return 1
    import mako
    try:
        import power
        ac = power.on_ac()
    except Exception:  # noqa: BLE001
        ac = False
    return mako.multiplier(ac, os.environ.get("SteamAppId") or os.environ.get("AUTOFPS_APPID"))


def quality_target_why(settings, device):
    """Пояснення цілі графіки для меню: звідки взялось число."""
    t = str(settings.get("quality_target", "auto"))
    if t != "auto":
        return f"Задано вручну: {t} FPS"
    cap = str(settings.get("bat_mode", "same"))
    if cap == "same":
        cap = str(settings.get("mode", "auto"))
    if cap.isdigit():
        txt = f"Ліміт {cap} FPS — це справжні кадри гри (генерація кадрів не враховується)"
        if int(cap) < 30:
            txt += " → піднято до мінімуму 30"
        return txt
    return f"Ліміт без фіксованого числа (VRR/Авто) — типова ціль пристрою {device['quality_target']}"


def quality_target(settings, device):
    """Під скільки справжніх FPS гри підбирати графіку.
    auto — з ліміту від батареї: ліміт = справжні кадри гри (генерація не враховується, не менше 30);
    для VRR/«Авто» — типове значення пристрою."""
    t = str(settings.get("quality_target", "auto"))
    if t != "auto":
        return int(t)
    cap = str(settings.get("bat_mode", "same"))
    if cap == "same":
        cap = str(settings.get("mode", "auto"))
    if cap.isdigit():
        return max(30, int(cap))          # ліміт — справжні кадри гри, генерацію не враховуємо
    base = device["quality_target"]
    # VRR саме поточного екрана (телевізор без VRR — ні); плагін зберігає це в налаштуваннях
    if settings.get("display_vrr", device.get("vrr")):
        # без генерації кадрів нижче нижньої межі VRR (48 Гц на Legion Go S) вмикається LFC —
        # ціль графіки не нижча за неї; з генерацією (MAKO ×2) 40 → 80 на екрані — у межах VRR
        if os.environ.get("AUTOFPS_EXT_FG") is not None:
            mult = fg_multiplier_now(settings)
        else:
            mult = int(settings.get("last_fg_mult", 1) or 1)
        lo = (device.get("vrr_range") or [48])[0]
        if mult < 2 and lo:
            return max(base, int(lo))
    return base


if __name__ == "__main__":
    import sys
    # обгортка: autofps_common.py start_cap <appid> <ext_fg 0|1>
    if len(sys.argv) >= 4 and sys.argv[1] == "start_cap":
        try:
            print(start_cap(sys.argv[2], sys.argv[3] == "1"))
        except Exception:  # noqa: BLE001
            print(0)
