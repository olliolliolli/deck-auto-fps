"""
AutoFPS — Decky Loader plugin
Автоматично підбирає стабільний рівень FPS (30/40/45/60/90/120) для гри
на Steam Deck (LCD/OLED) і Lenovo Legion Go S, виставляє ліміт кадрів
і частоту екрана через gamescope, враховує генерацію кадрів MAKO
там, де нативно гра не тягне верхній рівень.

Як воно міряє FPS: гра запускається через обгортку bin/autofps,
яка вмикає MangoHud-лог (невидимий) у ~/.cache/autofps/logs.
"""

import asyncio
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

import decky

_PLUGIN_DIR = getattr(decky, "DECKY_PLUGIN_DIR", os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(_PLUGIN_DIR, "bin"), os.path.join(_PLUGIN_DIR, "defaults", "bin")):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)
import autofps_common as C  # noqa: E402
# 1.0: домашня тека — ДО імпорту решти модулів: mako / nexus рахують свої шляхи від C.HOME уже при імпорті
C.set_home(decky.DECKY_USER_HOME)
import fsr_common as F  # noqa: E402
import power as P  # noqa: E402
import hlx as H  # noqa: E402
import mako as M  # noqa: E402
import energy as EN  # noqa: E402
import advisor as ADV  # noqa: E402
import shortcuts as SC  # noqa: E402
import nexus as NX  # noqa: E402

HOME = C.HOME
CFG_DIR, CACHE_DIR, LOG_DIR = C.CFG_DIR, C.CACHE_DIR, C.LOG_DIR
CURRENT_FILE, SETTINGS_FILE, GAMES_FILE = C.CURRENT_FILE, C.SETTINGS_FILE, C.GAMES_FILE
LAST_GAME_FILE = os.path.join(os.path.dirname(C.CURRENT_FILE), "last_game.json")   # обгортка після гри
LAST_EXIT_FILE = os.path.join(os.path.dirname(C.CURRENT_FILE), "last_exit.json")   # як закінчилась сесія (0.92)
TUNE_FILE, PROFILES_DIR = C.TUNE_FILE, C.PROFILES_DIR
APPS_FILE = os.path.join(CFG_DIR, "apps.json")
# spl.json (0.95): підписи сходинок «(N Вт)» — з виміряної потужності APU (або перевіреного custom).
# Без цієї версії — старі значення з атрибутів прошивки ppt_*, які не відповідають активному профілю
SPL_VER = 2
# Обмежувач FPS усередині MangoHud (обгортка підключає цей файл; MangoHud стежить за ним через
# inotify і підхоплює зміну за ~0,1 с). Потрібен, коли ліміт gamescope не діє — напр. із шаром
# Decky LSFG-VK меню й легкі сцени йшли 120 FPS при CPU 21 Вт. MangoHud бачить лише справжні
# кадри гри, тож ліміт = базовий FPS, а генерація кадрів множить уже після нього.
MANGO_LIMIT_FILE = os.path.join(CACHE_DIR, "mangohud_limit.conf")
MAKO_CAP_FILE = os.path.join(CFG_DIR, "mako_cap.json")    # {profile, mode, orig, ours} — повернути після гри
_mango_last = [None]
_mango_lock = [0.0]     # після цього часу (с від епохи) файл посеред гри не змінюємо
MANGO_LIVE_S = 60       # перша хвилина гри (завантаження) — ще можна


def _mango_file_value():
    try:
        with open(MANGO_LIMIT_FILE, encoding="utf-8") as f:
            m = re.search(r"fps_limit\s*=\s*(\d+)", f.read())
        return int(m.group(1)) if m else None
    except OSError:
        return None


def write_mango_limit(fps, force=False):
    """fps = 0 — без обмеження. Пише лише за зміни і лише у файл, створений обгорткою.
    Кожна зміна змушує MangoHud перечитати налаштування й перезапустити журнал — посеред гри це
    валило ігри (heap corruption у потоці mangohud-log), тож після першої хвилини — лише force.
    Запис на місці, фіксованої довжини, без обрізання: одна подія inotify, файл ніколи не порожній."""
    fps = max(0, min(999, int(fps or 0)))
    if _mango_last[0] == fps or not os.path.isfile(MANGO_LIMIT_FILE):
        return False
    if not force and _mango_lock[0] and time.time() > _mango_lock[0]:
        return None                                   # посеред гри — з наступного запуску
    try:
        fd = os.open(MANGO_LIMIT_FILE, os.O_WRONLY)
        try:
            os.write(fd, f"fps_limit={fps:03d}\n".encode())
        finally:
            os.close(fd)
        _mango_last[0] = fps
        return True
    except OSError as e:
        decky.logger.warning(f"MangoHud limit: {e}")
        return False
LAUNCHER = os.path.join(HOME, ".local", "bin", "autofps-launch")
LAUNCH_OPTION = "~/.local/bin/autofps-launch %command%"


def install_launcher():
    """Стабільний лаунчер у домашній теці (не залежить від назви теки плагіна і прав).
    Якщо плагін видалять — гра все одно запуститься як звичайно.
    1.0: шлях — через shlex.quote ($ і ` у JSON-рядку bash розкрив би); обгортка з синтаксичною помилкою чи
    недописана (оновлення плагіна саме розпаковується) — гра стартує без неї; запис атомарний."""
    real = os.path.join(_PLUGIN_DIR, "bin", "autofps")
    text = launcher_text(real)
    os.makedirs(os.path.dirname(LAUNCHER), exist_ok=True)
    if _read(LAUNCHER) != text.strip():
        tmp = f"{LAUNCHER}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o755)
        os.replace(tmp, LAUNCHER)
    os.chmod(LAUNCHER, 0o755)


def launcher_text(real):
    import shlex
    return (
        "#!/bin/bash\n"
        "# AutoFPS launcher (створено плагіном AutoFPS)\n"
        f"REAL={shlex.quote(real)}\n"
        'if [ -f "$REAL" ] && bash -n "$REAL" 2>/dev/null; then exec bash "$REAL" "$@"; fi\n'
        'exec "$@"\n'
    )

_read, _load_json, _save_json = C.read_text, C.load_json, C.save_json
_JSON_CACHE = {}


def _load_json_cached(path, default):
    """1.0: JSON, що читається часто (статус меню щосекунди, tick), — заново лише якщо змінився файл (mtime, розмір, inode).
    Повертає СПІЛЬНИЙ об'єкт: лише для читання (змінювати — копію)."""
    try:
        st = os.stat(path)
    except OSError:
        _JSON_CACHE.pop(path, None)
        return default
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)   # st_ino: атомарна заміна (os.replace) тим самим розміром за той самий тік
    c = _JSON_CACHE.get(path)
    if c is not None and c[0] == sig:
        return c[1]
    data = _load_json(path, None)
    if data is None:
        return default
    _JSON_CACHE[path] = (sig, data)
    return data
percentile, detect_device, window_stats = C.percentile, C.detect_device, C.window_stats


def _tune_lock():
    """Load-modify-save tune.json — лише під цим замком (0.95: цикл подій, потоки плагіна й обгортка
    одночасно перетирали зміни одне одного — губились mem_drop і позначки GTT)."""
    return C.tune_lock(TUNE_FILE)


def _has_force_block(path):
    """У файлі (Engine.ini) блок графіки AutoFPS — autotune тримає його «лише читання» (1.0.2)."""
    try:
        import autotune as AT
        return bool(AT.read_force_block(str(path)))
    except Exception:  # noqa: BLE001
        return False


def _gtt_hits_file():
    """{appid: [час, …]} — коли гра доходила до ліміту відеопам'яті (GTT) або застрягла в ядрі на ttm.
    Поруч із tune.json (CFG_DIR)."""
    return os.path.join(os.path.dirname(TUNE_FILE), "gtt_hits.json")


def _heartbeat_file():
    return os.path.join(CACHE_DIR, "heartbeat.json")


def _own_log_file():
    return os.path.join(CACHE_DIR, "autofps.log")


# Позначку GTT пишуть цикл подій (_gtt_tick) і потік спостереження (_ttm_job) — не вдвічі
import threading  # noqa: E402
_GTT_LOCK = threading.Lock()
_GTT_HITS_LOCK = threading.Lock()
_APPS_LOCK = threading.Lock()       # apps.json: цикл подій і потік io (1.0.2, рев'ю-2 №8)


def _own_log_setup():
    """Журнали Decky стираються при оновленні плагіна — копія в ~/.cache/autofps/autofps.log (2 × 1 МБ)."""
    try:
        import logging
        from logging.handlers import RotatingFileHandler
        path = os.path.abspath(_own_log_file())
        lg = decky.logger
        if any(getattr(h, "baseFilename", None) == path for h in getattr(lg, "handlers", [])):
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        h = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
        h.setFormatter(logging.Formatter("[%(asctime)s][%(levelname)s]: %(message)s"))
        lg.addHandler(h)
        return h
    except Exception as e:  # noqa: BLE001
        decky.logger.warning(f"власний журнал: {e!r}")
        return None


def _load_spl(path):
    """spl.json → {профіль: Вт}. Старий формат (без _v) — числа з ppt_* прошивки, часто хибні: не беремо."""
    data = _load_json(path, {}) or {}
    if not isinstance(data, dict) or data.get("_v") != SPL_VER:
        return {}
    return {k: v for k, v in data.items() if not k.startswith("_") and isinstance(v, (int, float)) and v > 0}


MEM_ENGINES = ("unreal", "swarm", "generic")   # захист пам'яті (текстури ↓ після простою через підкачку)

DEFAULT_SETTINGS = {
    "enabled": True,
    "mode": "auto",            # "auto" | "vrr" (VRR, без обмеження до частоти екрана) | фіксований рівень, напр. "60"
    "auto_tdp": "battery",     # найтихіше живлення, що тримає FPS: battery (лише від батареї) | always | off
    "auto_gpu_clock": False,   # найнижча фіксована частота GPU з рівним кадром — лише за бажанням (може «душити» CPU)
    "power_profiles": True,    # окремі рівні FPS від батареї й від зарядки
    "bat_mode": "same",        # FPS від батареї: same (як «mode») | auto | vrr | 30 | 40 | …
    "ac_mode": "same",         # FPS від зарядки
    "headroom": 0.95,          # p10 FPS має бути >= рівень * headroom
    "drop_ratio": 0.88,        # якщо p10 < рівень * drop_ratio — знижуємо
    "warmup_s": 20,            # пропустити завантаження/шейдери
    "probe_s": 20,             # скільки секунд міряти без ліміту
    "start_on_button": True,   # підбір FPS починається лише після кнопки «Почати підбір» (не в меню гри)
    "fg_tool": "mako",         # генерацію кадрів робить MAKO (Lossless/LSFG прибрано в 0.66)
    "fg_mode": "external",     # генерацією керує окремий плагін (MAKO) — AutoFPS лише враховує множник
    "mango_limiter": True,     # обмежувач FPS у MangoHud, коли ліміт gamescope не діє (і з MAKO)
    "no_deck_mode": True,      # SteamDeck=0 в іграх: повні налаштування графіки, кнопки Xbox, без урізаних пресетів Deck
    "vrr_eco": False,          # від батареї у VRR: тихіший профіль, поки гра має запас FPS (×1.3 від цілі)
    "stable_mode": False,      # «Стабільний FPS і економія»: ліміт «Авто» замість VRR + найдешевше живлення, що його тримає
    "boost_ab": False,         # турбо CPU: для ігор з упором у GPU — порівняти з ним і без, лишити краще
    "lock_config": False,      # файли налаштувань графіки — «лише читання» після запису плагіном
                               # (вимкнено: тоді гра не зберігає й керування, звук, мову з того ж файлу)
    "dock_auto": True,         # телевізор (HDMI/DP): роздільність ігор 16:9 замість 16:10
    "tv_max_height": 1080,     # телевізор: гра рендерить не вище (1080 / 1440 / 2160)
    "dock_audio": True,        # телевізор: звук на HDMI/DP, при відключенні — назад
    "autotune": True,          # автопідбір графіки гри (Unreal/Unity/…)
    "ue5_tweak": True,         # твік Engine.ini для ігор на Unreal Engine 5
    "clean_picture": False,    # Unreal: без розмиття руху, зерна, хроматичної аберації й віньєтки
    "skip_intros": False,      # пропуск вступних заставок (відомі ігри + загальний спосіб Unreal)
    "unity_tweak": True,       # твік boot.config для ігор на Unity
    "quality_target": "auto",  # базовий FPS, під який підбирається графіка
    "upscale_mode": "game",    # режим апскейлера (OptiScaler) для всіх ігор: game | quality | balanced | performance | ultra
    "respect_manual_graphics": False,  # True — ручні зміни в меню гри зупиняють підбір
    "lowres_for_quality": False,       # екран 1080p+: пробувати рендер ≈HD, якщо так графіка вища
    "quiet": "max_quiet",      # тихий режим: off | quiet (стеля «Продуктивний» без турбо, APU ≤ 80 °C)
                               # | max_quiet (стеля «Збалансований» без турбо, APU ≤ 75 °C)
    "update_channel": "stable",  # оновлення AutoFPS: stable (релізи vX.Y.Z) | test (ще й збірки з main)
}

# Ключі прибраних функцій: Lossless (fg_*), профілі спільноти, LAVD, старий OptiScaler / міст FSR2→FSR4.
# При першому старті 0.87 зникають із settings.json. 1.0: idle_fps («30 FPS, коли не граєш») — функцію прибрано
REMOVED_SETTINGS = ("fg_min_base", "fg_allow_3x", "fg_flow_scale", "fg_performance_mode", "fg_low_latency",
                    "fps_counts_generated", "community_profiles", "lavd_ab", "opti_upscaler", "opti_method",
                    "opti_gpu_arch", "opti_fg", "ref_sharpness", "bridge_version", "idle_fps")


_FPS_MODES = ("auto", "vrr")
SETTING_CHOICES = {
    "mode": _FPS_MODES, "bat_mode": ("same",) + _FPS_MODES, "ac_mode": ("same",) + _FPS_MODES,
    "auto_tdp": ("battery", "always", "off"), "fg_tool": ("mako", "none"), "fg_mode": ("external",),
    "quality_target": ("auto",), "quiet": C.QUIET_MODES, "update_channel": ("stable", "test"),
    "upscale_mode": ("game", "quality", "balanced", "performance", "ultra"),
}
SETTING_DIGITS = {"mode": (15, 240), "bat_mode": (15, 240), "ac_mode": (15, 240), "quality_target": (20, 120)}
SETTING_RANGE = {"headroom": (0.5, 1.0), "drop_ratio": (0.5, 1.0), "warmup_s": (0, 600), "probe_s": (5, 600),
                 "tv_max_height": (480, 4320)}


def setting_value(key, value):
    """1.0: (допустиме?, нормалізоване значення) для налаштування за типом у DEFAULT_SETTINGS: bool — так/ні,
    числа — у межах, рядки — зі списку або число FPS у межах (рядком, як надсилає інтерфейс)."""
    default = DEFAULT_SETTINGS.get(key)
    if isinstance(default, bool):
        if isinstance(value, bool):
            return True, value
        if isinstance(value, int) and value in (0, 1):
            return True, bool(value)
        return False, value
    if isinstance(default, (int, float)):
        if isinstance(value, bool):
            return False, value
        try:
            v = float(value)
        except (TypeError, ValueError):
            return False, value
        lo, hi = SETTING_RANGE.get(key, (float("-inf"), float("inf")))
        if not lo <= v <= hi:
            return False, value
        return True, (int(v) if isinstance(default, int) and v == int(v) else v)
    if isinstance(default, str):
        if isinstance(value, bool):
            return False, value
        v = str(value).strip() if isinstance(value, (str, int)) else None
        if v is None:
            return False, value
        if v in SETTING_CHOICES.get(key, (v,) if key not in SETTING_DIGITS else ()):
            return True, v
        if key in SETTING_DIGITS and v.isdigit():
            lo, hi = SETTING_DIGITS[key]
            return (lo <= int(v) <= hi), str(int(v))
        return False, value
    return True, value


def best_refresh(device, out_fps):
    """Найвища частота екрана, кратна out_fps, у межах панелі."""
    if not device["refresh_control"] or out_fps <= 0:
        return None
    k = device["max_hz"] // out_fps
    while k >= 1:
        hz = out_fps * k
        if device["min_hz"] <= hz <= device["max_hz"]:
            return hz
        k -= 1
    return device["max_hz"]


# ------------------------------------------------------- gamescope control

def _clean_env():
    env = dict(os.environ)
    # Decky підмішує свої бібліотеки — системним бінарникам вони заважають
    env.pop("LD_LIBRARY_PATH", None)
    env.pop("LD_PRELOAD", None)
    env["DISPLAY"] = ":0"
    env.setdefault("XAUTHORITY", os.path.join(HOME, ".Xauthority"))
    return env


_X_DEADLINE = [None]     # 1.0: спільний дедлайн (time.monotonic) для xprop під час вивантаження плагіна


def _x_timeout():
    t = 1.5
    if _X_DEADLINE[0] is not None:
        t = min(t, _X_DEADLINE[0] - time.monotonic())
    return t


def get_root_atoms(*names):
    """Значення атомів gamescope з кореневого вікна: {назва: int}."""
    xprop = shutil.which("xprop") or "/usr/bin/xprop"
    out = {}
    t = _x_timeout()
    if t <= 0.05:
        return out
    try:
        r = subprocess.run([xprop, "-root", *names], env=_clean_env(), capture_output=True,
                           text=True, timeout=t)
        for line in r.stdout.splitlines():
            m = re.match(r"^(\w+)\(CARDINAL\) = (\d+)", line)
            if m:
                out[m.group(1)] = int(m.group(2))
    except Exception as e:  # noqa: BLE001
        decky.logger.warning(f"xprop read failed: {e}")
    return out


def tv_profile(base, hz, vrr):
    """Профіль пристрою на час гри на телевізорі: частота й VRR телевізора, рівні FPS —
    лише дільники частоти (без VRR інакше кадри показуються нерівно)."""
    hz = int(hz or 60)
    tiers = [t for t in (30, 40, 45, 60, 90, 120) if t <= hz and hz % t == 0] or [30]
    return dict(base, vrr=bool(vrr), max_hz=hz, min_hz=hz, refresh_control=False,
                tiers=tiers, tv=True, label=base.get("label", "") + " · телевізор")


def set_root_atom(name, value):
    xprop = shutil.which("xprop") or "/usr/bin/xprop"
    cmd = [xprop, "-root", "-f", name, "32c", "-set", name, str(int(value))]
    t = _x_timeout()
    if t <= 0.05:
        decky.logger.warning(f"xprop {name}: час на повернення вийшов")
        return False
    try:
        r = subprocess.run(cmd, env=_clean_env(), capture_output=True,
                           text=True, timeout=t)
        if r.returncode != 0:
            decky.logger.warning(f"xprop {name}={value}: {r.stderr.strip()}")
            return False
        return True
    except Exception as e:  # noqa: BLE001
        decky.logger.warning(f"xprop failed: {e}")
        return False


def apply_display(device, fps_limit, refresh, vrr=None):
    if vrr is not None and device.get("vrr"):
        set_root_atom("GAMESCOPE_VRR_ENABLED", 1 if vrr else 0)
    ok = set_root_atom("GAMESCOPE_FPS_LIMIT", fps_limit)
    if refresh:
        set_root_atom("GAMESCOPE_DYNAMIC_REFRESH", refresh)
    return ok is not False


# ------------------------------------------------------------ генерація кадрів — лише MAKO
# Генерацію кадрів робить плагін MAKO: його лаунчер mako-run стоїть у параметрах запуску перед
# autofps-launch. Lossless Scaling / Decky LSFG-VK AutoFPS більше не підтримує (0.66).

MAKO_LAUNCHERS = [("~/.local/bin/mako-run", os.path.join(HOME, ".local", "bin", "mako-run"))]


def fg_launchers():
    return {"mako": next((tok for tok, path in MAKO_LAUNCHERS if os.path.isfile(path)), "")}


def their_multiplier(ac):
    """Множник MAKO для поточної гри (профіль гри, джерело живлення; 1 — генерацію вимкнено).
    ac — уже відоме джерело живлення (Plugin.ac): sysfs у циклі подій не читаємо."""
    cur = _load_json(CURRENT_FILE, {}) or {}
    return M.multiplier(bool(ac), cur.get("appid"))


def _steam_libraries():
    steam = os.path.join(HOME, ".local", "share", "Steam")
    libs = [os.path.join(steam, "steamapps")]
    vdf = _read(os.path.join(steam, "steamapps", "libraryfolders.vdf"))
    for path in re.findall(r'"path"\s+"([^"]+)"', vdf):
        lib = os.path.join(path, "steamapps")
        if lib not in libs:
            libs.append(lib)
    return libs


def _layer_dirs():
    dirs = [os.path.join(HOME, ".local/share/vulkan/implicit_layer.d"),
            "/usr/share/vulkan/implicit_layer.d", "/usr/local/share/vulkan/implicit_layer.d",
            "/etc/vulkan/implicit_layer.d"]
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        dirs.insert(0, os.path.join(xdg, "vulkan/implicit_layer.d"))
    return dirs


# ------------------------------------------------------- MangoHud reader

class LogReader:
    # 0.95: гра зависла, а MangoHud далі пише рядок кожні 250 мс з ОДНАКОВИМИ значеннями (R&C 19.12: 213 с).
    # Плагін міряв і вирішував на цих рядках (тихий режим 1440×900, «знижую до 7/8»). Підпис рядка — ці
    # колонки (ті, що є); однакові ≥ FREEZE_S — геть із замірів, ≥ HANG_S — «гра зависла» (Plugin.hung).
    # На пристрої (CSV 12.2026): жива гра — щонайбільше 12 однакових рядків поспіль (2,75 с, завантаження
    # R&C), PoE2 — 3; зависання R&C — 28, 38 і 213 с.
    SIG_COLS = ("frametime", "cpu_load", "gpu_load", "cpu_temp", "gpu_core_clock", "ram_used")
    FREEZE_S = 4.0
    HANG_S = 15.0
    ROW_S = 0.25          # MangoHud пише рядок раз на 250 мс (якщо немає колонки elapsed)

    def __init__(self):
        self.path = None
        self.offset = 0
        self.cols = None
        self.buf = ""
        self.hw = []      # [(частота GPU МГц, частота CPU МГц, навантаження GPU %)] — забирає _tick
        self.swap_min = None  # підкачка (ГБ) за сесію: мінімум і пік — гра вичерпала пам'ять?
        self.swap_peak = 0.0
        self.swap_vals = []   # проріджені значення підкачки — медіана за сесію
        self.spikes = 0       # кадри >50 мс за сесію
        self.spikes_mem = 0   # …з них — коли гра вже сиділа в підкачці (>1 ГБ понад старт)
        self.spike_q = []     # 1.0.6: ривки з контекстом рядка (частота / навантаження GPU, підкачка) — забирає _tick
        self.recent = []      # останні ~20 кадрів — чи це гра, а не завантаження
        self.frames = []      # [(час кадру мс, підкачка?, повтор?, навантаження GPU)] — забирає _tick (плавність)
        self.last_raw = None  # сирий frametime попереднього рядка: те саме значення — нового кадру не було
        self.swap_recent = [] # підкачка за ~2 с — сплеск (ривок через пам'ять, не через «не тягне»)
        self.same = []        # повтори попереднього рядка: ще невідомо, жива гра чи завмерла — чекають
        self.same_sig = None
        self.same_s = 0.0     # скільки секунд триває ділянка однакових рядків
        self.last_el = None
        self.frozen_s = 0.0   # поточна завмерла ділянка (≥ FREEZE_S), 0 — кадри живі
        self.frozen_max = 0.0
        self.rows_n = 0           # 0.99.4: рядків журналу MangoHud за сесію і скільки з них — повтор попереднього
        self.rows_same = 0
        self.frozen_total = 0.0

    def reset(self):
        self.__init__()

    def _newest(self, since):
        try:
            files = [os.path.join(LOG_DIR, f) for f in os.listdir(LOG_DIR)
                     if f.endswith(".csv")]
        except OSError:
            return None
        files = [f for f in files if os.path.getmtime(f) >= since - 5
                 and not LAUNCHER_CSV.match(os.path.basename(f))]
        return max(files, key=os.path.getmtime) if files else None

    def read(self, since):
        """Повертає нові рядки як [(fps, gpu_load|None), ...]."""
        newest = self._newest(since)
        if not newest:
            return []
        if newest != self.path:
            self.path, self.offset, self.cols, self.buf = newest, 0, None, ""
            self.same, self.same_sig, self.same_s, self.last_el, self.frozen_s = [], None, 0.0, None, 0.0
        try:
            with open(self.path, "r", encoding="utf-8", errors="ignore") as f:
                f.seek(self.offset)
                chunk = f.read()
                self.offset = f.tell()
        except OSError:
            return []
        self.buf += chunk
        lines = self.buf.split("\n")
        self.buf = lines.pop()  # неповний рядок лишаємо на потім
        out = []
        for line in lines:
            parts = line.strip().split(",")
            if not parts or not parts[0]:
                continue
            if parts[0] == "fps":
                self.cols = {c: i for i, c in enumerate(parts)}
                continue
            if self.cols is None:
                continue
            if not self._freeze_gate(parts, out):
                continue
            self._row(parts, out)
        return out

    def _freeze_gate(self, parts, out):
        """True — рядок обробити зараз. Повтори попереднього рядка чекають у буфері: ділянка обірвалась
        раніше FREEZE_S — віддаємо їх (жива гра), довша — викидаємо (гра завмерла)."""
        sig = tuple(parts[self.cols[c]] for c in self.SIG_COLS if c in self.cols and self.cols[c] < len(parts))
        el = None
        if "elapsed" in self.cols:
            try:
                el = float(parts[self.cols["elapsed"]]) / 1e9
            except (ValueError, IndexError):
                el = None
        self.rows_n += 1
        if sig and sig == self.same_sig:
            self.rows_same += 1
            dt = el - self.last_el if el is not None and self.last_el is not None else self.ROW_S
            if not 0 <= dt <= 5:
                dt = self.ROW_S                      # обрізаний / зламаний elapsed
            self.same_s += dt
            if el is not None:
                self.last_el = el
            if self.same_s >= self.FREEZE_S:
                self.same = []                       # гра завмерла — повтори не заміри
                self.frozen_s = self.same_s
                self.frozen_max = max(self.frozen_max, self.same_s)
                return False
            self.same.append(parts)
            return False
        held, self.same = self.same, []
        for p in held:                               # коротка ділянка — жива гра (завантаження, меню)
            self._row(p, out)
        if self.frozen_s:
            self.frozen_total += self.frozen_s
            self.frozen_s = 0.0
        self.same_sig, self.same_s, self.last_el = sig, 0.0, el
        return True

    def _row(self, parts, out):
        """Один рядок журналу MangoHud → заміри (out, frames, hw) і статистика сесії."""
        try:
            fps = None
            if "frametime" in self.cols:
                ft = float(parts[self.cols["frametime"]])
                if ft > 0:
                    fps = 1000.0 / ft
            if fps is None:
                fps = float(parts[self.cols["fps"]])
            gpu = None
            if "gpu_load" in self.cols:
                gpu = float(parts[self.cols["gpu_load"]])
            if "swap_used" in self.cols:
                sw = float(parts[self.cols["swap_used"]])
                self.swap_min = sw if self.swap_min is None else min(self.swap_min, sw)
                self.swap_peak = max(self.swap_peak, sw)
                self.swap_n = getattr(self, "swap_n", 0) + 1
                if self.swap_n % 20 == 0 and len(self.swap_vals) < 5000:   # ~раз на 5 с
                    self.swap_vals.append(sw)
            self.recent = (getattr(self, "recent", []) + [fps])[-20:]
            med = sorted(self.recent)[len(self.recent) // 2]
            if 0 < fps < 20 and med >= 30:   # одиночний кадр >50 мс посеред гри — ривок
                self.spikes += 1
                if self.swap_min is not None and self.swap_peak - self.swap_min > 1.0 and \
                        "swap_used" in self.cols and float(parts[self.cols["swap_used"]]) - self.swap_min > 1.0:
                    self.spikes_mem += 1
                # 1.0.6: причину ривка визначає плагін у момент ривка (кільцевий буфер GTT / PSI / потужності)
                sw_now = float(parts[self.cols["swap_used"]]) if "swap_used" in self.cols else None
                self.spike_q = (self.spike_q + [{
                    "ft": round(1000.0 / fps, 1), "gpu": gpu,
                    "clk": float(parts[self.cols["gpu_core_clock"]]) if "gpu_core_clock" in self.cols else None,
                    "swd": round(sw_now - min(self.swap_recent), 3) if sw_now is not None and self.swap_recent else None,
                    "el": self.last_el,                     # час рядка (MangoHud elapsed), якщо є
                }])[-50:]
            if 0 < fps < 1000:
                out.append((fps, gpu))
                raw = parts[self.cols["frametime"]] if "frametime" in self.cols else None
                mem = False
                if "swap_used" in self.cols:
                    sw = float(parts[self.cols["swap_used"]])
                    self.swap_recent = (self.swap_recent + [sw])[-8:]
                    # як spikes_mem: гра сидить у підкачці (>1 ГБ понад старт) або підкачка росте зараз
                    mem = (self.swap_min is not None and sw - self.swap_min > 1.0) or \
                        sw - min(self.swap_recent) > 0.05
                self.frames.append((1000.0 / fps, mem, raw is not None and raw == self.last_raw, gpu))
                self.last_raw = raw
                clk = float(parts[self.cols["gpu_core_clock"]]) if "gpu_core_clock" in self.cols else None
                cpu = float(parts[self.cols["cpu_mhz"]]) if "cpu_mhz" in self.cols else None
                self.hw.append((clk, cpu, gpu))
        except (ValueError, IndexError, KeyError):
            return


# ---------------------------------------------------------------- plugin

# Перше встановлення (settings.json ще немає): набір, перевірений на Legion Go S у грі (12.2026).
# Наявні налаштування не чіпаємо; одноразові міграції старих версій на чистій установці не потрібні.
# Зі «Стабільним FPS» VRR стає рівним лімітом «Авто», а vrr_eco і boost_ab чекають: вони діють,
# коли стабільний режим вимкнено (тоді — VRR від зарядки, тихіший профіль у VRR, турбо A/B).
FIRST_RUN = {
    "mode": "vrr",           # загальний режим — VRR
    "bat_mode": "40",        # від батареї — рівні 40 FPS (з MAKO ×2 на екрані 80)
    "ac_mode": "vrr",        # від зарядки — VRR (зі «Стабільним FPS» — рівний ліміт «Авто»)
    "stable_mode": True,     # стабільний FPS і найтихіше живлення, що його тримає
    "vrr_eco": True,         # VRR від батареї: тихіший профіль, поки є запас FPS
    "boost_ab": True,        # турбо CPU: A/B для ігор з упором у GPU
}
FIRST_RUN_DONE = ("fg_external_migrated", "fps_fix_migrated", "ui_fps_migrated", "power_v2", "power_migrated",
                  "ui_v3", "mako_only", "vrr_migrated", "quiet_migrated", "hang_v095")


def first_run_settings(device):
    out = dict(FIRST_RUN, **{k: True for k in FIRST_RUN_DONE})
    if not (device or {}).get("vrr"):
        out.update(mode="auto", ac_mode="auto")     # екран без VRR — «Авто» замість VRR
    return out


# журнали MangoHud лаунчерів (Battle.net і його вбудований браузер): FPS вікна лаунчера — не гри
LAUNCHER_CSV = re.compile(r"(battle\.net|agent(\.exe)?_|blizzard|steamwebhelper|cefsharp|xodus)", re.I)


class Plugin:
    async def _main(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        os.makedirs(PROFILES_DIR, exist_ok=True)
        self._log_handler = _own_log_setup()
        C.lock_log = decky.logger.warning          # проблеми із замком tune.json — у журнал плагіна
        C.bad_log = decky.logger.warning           # 1.0: пошкоджені файли налаштувань (копія .bad) — теж
        self.device = detect_device()
        existed = os.path.exists(SETTINGS_FILE)
        saved = _load_json(SETTINGS_FILE, None)
        fresh = not isinstance(saved, dict) or not saved
        if fresh and existed:
            try:                                 # пошкоджений / порожній — копія для розбору
                shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE + ".bad")
            except OSError:
                pass
        first = first_run_settings(self.device) if fresh else {}
        self.settings = {**DEFAULT_SETTINGS, **first, **(saved if not fresh else {})}
        # 1.0: недопустимі значення у файлі — типові (mode "abc" інакше ламав кожен тік); бракує ключів — дописати
        # (обгортка читає settings.json без DEFAULT_SETTINGS: lowres_for_quality там інакше вважався True)
        bad = {k: self.settings[k] for k in DEFAULT_SETTINGS if not setting_value(k, self.settings[k])[0]}
        for k in bad:
            self.settings[k] = DEFAULT_SETTINGS[k]
        if bad:
            decky.logger.warning(f"налаштування: недопустимі значення замінено типовими: {bad}")
        # 1.0: до 1.0 AutoFPS оновлювався тестовими збірками (vX.Y.Z-bN); тепер типовий канал — стабільний.
        # Гравець стояв на тестових — один рядок у «Останні дії», як їх увімкнути (без тосту)
        channel_note = not fresh and "update_channel" not in saved and self._was_test_install()
        if not fresh and (bad or any(k not in saved for k in DEFAULT_SETTINGS)):
            _save_json(SETTINGS_FILE, self.settings)
        stale = C.stale_game_profiles()
        if stale:
            decky.logger.info(f"окремі налаштування ігор (game_settings.json, до 0.87) більше не діють: {stale}")
        if fresh:
            _save_json(SETTINGS_FILE, self.settings)
            decky.logger.info(("налаштування пошкоджені (копія .bad) — " if existed else "перше встановлення: ")
                              + f"перевірений набір {first}")
        self._unlock_on_start()
        # 0.87: міграції часів до 0.66 (Lossless, старі режими живлення) прибрано — їхні прапорці
        # (fg_external_migrated, power_v2, ui_v3, mako_only, vrr_migrated…) лишаються в settings.json.
        # Ключі прибраних функцій — геть із settings.json (разово, при першому старті 0.87)
        if not self.settings.get("mem_v2"):
            try:
                with _tune_lock():
                    tune = _load_json(TUNE_FILE, {})
                    back = [k for k, e in tune.items() if isinstance(e, dict) and int(e.get("mem_drop") or 0)]
                    for k in back:
                        tune[k]["mem_drop"], tune[k]["mem_ok"] = 0, 0
                    if back:
                        _save_json(TUNE_FILE, tune)
                if back:
                    decky.logger.info(f"текстури повернуто (захист пам'яті до 0.89 спрацьовував без простою): {back}")
                self.settings["mem_v2"] = True
                _save_json(SETTINGS_FILE, self.settings)
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"mem_v2: {e}")
        try:
            with _tune_lock():
                self._migrate_quiet()
        except C.LockTimeout as e:   # 1.0.2: без замка не пишемо — міграція повториться при наступному старті
            decky.logger.warning(f"міграція тихого режиму: tune.json зайнятий ({e}) — наступного старту")
        self._migrate_hang()
        self._migrate_light_revert()
        gone = [k for k in REMOVED_SETTINGS if k in self.settings]
        if gone:
            for k in gone:
                self.settings.pop(k, None)
            _save_json(SETTINGS_FILE, self.settings)
            decky.logger.info(f"прибрано застарілі налаштування: {gone}")
        try:
            os.remove(os.path.join(CACHE_DIR, "steamui_mem.log"))   # постійний журнал пам'яті Steam прибрано в 0.87
        except OSError:
            pass
        # 1.0: пошкоджений / не-словник (null) — load_json уже зробив копію .bad; записи-не-словники — геть
        self.games = {k: v for k, v in (_load_json(GAMES_FILE, {}) or {}).items() if isinstance(v, dict)}
        self.quiet_steam = {str(a) for a in (_load_json(C.QUIET_STEAM_FILE, []) or [])}
        if not self.settings.get("tdp_w_ac_clean"):
            # до 0.87 вати писались і на зарядці (це не споживання системи) — прибрати ці заміри
            for g in self.games.values():
                tw = g.get("tdp_w") if isinstance(g, dict) else None
                if isinstance(tw, dict):
                    for k in [k for k in tw if ":ac:" in str(k)]:
                        tw.pop(k, None)
            self._save_games()
            self.settings["tdp_w_ac_clean"] = True
            _save_json(SETTINGS_FILE, self.settings)
        self.reader = LogReader()
        self.ac_checked = 0.0
        self.gpu_orig = None
        self.tdp_orig = None
        self.started_t = time.time()

        def init_power():                        # steamosctl і sysfs — не в циклі подій Decky
            self.ac = P.on_ac()
            self.pw = P.PowerCtl(self.device, decky.logger.info)
            P.PowerCtl.spl = _load_spl(os.path.join(CFG_DIR, "spl.json"))
            self.gc = P.GpuClock(self.pw.tdp, decky.logger.info)
        await asyncio.get_event_loop().run_in_executor(None, init_power)
        decky.logger.info(f"частота GPU: {'%s–%s МГц' % (self.gc.min, self.gc.max) if self.gc.available else self.gc.error}")
        self.telemetry = {}
        decky.logger.info(f"живлення: {self.pw.kind or 'немає керування'} "
                          f"[{', '.join(self.pw.label(i) for i in range(len(self.pw.levels)))}] {self.pw.error}")
        self._reset_game_state()
        self.last_appid = None
        self.events = []
        if channel_note:
            self.events.append({"t": int(time.time()), "title": "AutoFPS: оновлення",
                                "body": "Тепер AutoFPS пропонує лише стабільні релізи. Тестові збірки з main — "
                                        "«Сервіс» → «Оновлення» → «Тестові збірки»"})
            decky.logger.info("канал оновлень: стабільний (до 1.0 стояли тестові збірки) — підказка в «Останні дії»")
        self.loop = asyncio.get_event_loop()
        import concurrent.futures
        self.io = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="afps-io")
        # пульс сесії і перевірка «гра застрягла в ядрі» — окремо від io: та може стояти за steamosctl / xprop,
        # коли gamescope завис разом із грою
        self.watch = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="afps-watch")
        self._cleanup_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="afps-clean")
        self.qam_t = 0.0
        self.last_crash_t = int(time.time())
        self.last_rollback_t = int(time.time())
        self._write_flags()
        decky.logger.info(f"AutoFPS started on {self.device['label']}")
        # 1.0: встановлення / оновлення — Decky перезапускає плагін двічі за ~1 с (started → Unloaded → started).
        # Усе, що змінює систему (повернення живлення після перезапуску, лаунчер, прибирання, урок обірваної сесії,
        # цикл стеження), — через START_DELAY_S і лише якщо цей екземпляр ще живий
        self.task = asyncio.get_event_loop().create_task(self._run())
        self._hotplug_start()

    START_DELAY_S = 2.0

    async def _run(self):
        await asyncio.sleep(self.START_DELAY_S)
        if getattr(self, "stopping", False):
            return
        try:
            if not await self._start_deferred():
                return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            decky.logger.exception("старт (відкладена частина)")   # стеження за грою — однаково запускаємо
        await self._loop()

    async def _start_deferred(self):
        """Друга половина старту (після START_DELAY_S). False — плагін уже вивантажують."""
        def job():
            if getattr(self, "stopping", False):
                return
            self._restore_after_restart()
            try:
                install_launcher()
            except Exception as e:  # noqa: BLE001
                decky.logger.error(f"launcher install failed: {e}")
        try:
            await self.loop.run_in_executor(None, job)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"старт: {e!r}")
        if getattr(self, "stopping", False):
            return False
        if getattr(self, "disp_orig", None) is not None and not self._detect_game():
            # плагін перезапустився вже після гри — наш ліміт ще стоїть у меню Steam: повернути
            def disp():
                cur = get_root_atoms("GAMESCOPE_FPS_LIMIT", "GAMESCOPE_VRR_ENABLED")
                self.applied_limit = cur.get("GAMESCOPE_FPS_LIMIT")
                self.applied_vrr = cur.get("GAMESCOPE_VRR_ENABLED")
                self._on_loop(self._restore_display)
            self._run_io(disp)
        # наш FSR 4 Lite у видалених зі Steam іграх — прибрати (у фоні, раз на старт). Залишки чужих
        # плагінів (HelixSR / Decky LSFG-VK) — лише кнопкою (foreign_leftovers / foreign_cleanup), 1.0
        self.loop.call_later(10, lambda: None if getattr(self, "stopping", False)
                             else self._cleanup_pool.submit(self._cleanup_leftovers))
        # сесія гри обірвалась без виходу (зависання → примусове перезавантаження): current.json лишився —
        # урок і тост (у потоці: читання файлів і рушія гри не в циклі подій)
        self.loop.run_in_executor(None, self._stale_session_safe)
        return True

    def _unlock_on_start(self):
        """Старт: «лише читання» вимкнено (загально чи для гри) — повернути запис заблокованим файлам."""
        try:   # «лише читання» вимкнено (загально чи для гри) — повернути запис заблокованим файлам
            with _tune_lock():
                tune = _load_json(TUNE_FILE, {})
                changed = False
                for k, e in tune.items():
                    if isinstance(e, dict) and e.get("locked") and not e.get("force_ini") and not e.get("rule_lock") \
                            and not C.settings_for(k.split(":")[0], dict(self.settings)).get("lock_config", False):
                        # 1.0.2: Engine.ini з блоком графіки AutoFPS (теж у переліку) лишається «лише читання» — як
                        # до 1.0.2 (NG2B видаляла / переписувала Engine.ini); знімає вимкнення підбору / гри
                        keep = [p for p in e["locked"] if os.path.basename(str(p)).lower() == "engine.ini"
                                and _has_force_block(p)]
                        free = [p for p in e["locked"] if p not in keep]
                        if not free:
                            continue
                        C.unlock_files(free)
                        if keep:
                            e["locked"] = keep
                        else:
                            e.pop("locked")
                        decky.logger.info(f"знято «лише читання»: {k}")
                        changed = True
                if changed:                      # 1.0: без змін — не перезаписуємо (обгортка могла саме писати)
                    _save_json(TUNE_FILE, tune)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"unlock: {e}")

    async def _flush_games_on_unload(self, timeout=3.0):
        """1.0.2 (рев'ю-2 №7): черга io скасована, а останній знімок games.json ще не записано (зміна роздільності,
        тихий режим…) — записати актуальний self.games (у потоці, обмежено за часом; цикл подій не чекає диска)."""
        st = self._games_sync()
        if st["rev"] <= st["done"]:
            return
        try:
            await asyncio.wait_for(asyncio.get_event_loop().run_in_executor(None, self._save_games), timeout)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"games.json при вивантаженні: {e!r}")

    async def _unload(self):
        if getattr(self, "task", None):
            self.task.cancel()
        self._hotplug_stop()
        self.stopping = True                    # фонові очікування (_wait_game_end) виходять
        pool = getattr(self, "_cleanup_pool", None)
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        watch, self.watch = getattr(self, "watch", None), None
        if watch is not None:
            watch.shutdown(wait=False, cancel_futures=True)
        io, self.io = getattr(self, "io", None), None
        if io is not None:
            # 1.0: не чекаємо черги — задача, що висить на steamosctl / xprop (gamescope завис), інакше з'їдала весь
            # час до SIGKILL, і профіль лишався «Продуктивний + турбо». Поточна задача перевіряє self.stopping
            io.shutdown(wait=False, cancel_futures=True)
        self._restore_all_sync()
        gp = self.__dict__.pop("_games_pool", None)
        if gp is not None:
            gp.shutdown(wait=False, cancel_futures=True)   # незаписаний останній знімок допише _flush_games_on_unload
        await self._flush_games_on_unload()
        try:
            ex = getattr(self.loop, "_default_executor", None)
            if ex is not None:
                ex.shutdown(wait=False, cancel_futures=True)   # не чекати фонових задач при виході
        except Exception:  # noqa: BLE001
            pass
        h, self._log_handler = getattr(self, "_log_handler", None), None
        if h is not None:
            try:
                decky.logger.removeHandler(h)
                h.close()
            except Exception:  # noqa: BLE001
                pass

    UNLOAD_BUDGET_S = 3.0   # Decky вбиває плагін через ~5 с після вивантаження

    def _restore_all_sync(self, budget=None):
        """Синхронно (черга io вже закрита) повернути живлення, частоту GPU, турбо й екран — за спільний дедлайн:
        кожен steamosctl / xprop обрізається до залишку часу. Порядок — від найважливішого (живлення гріє)."""
        budget = self.UNLOAD_BUDGET_S if budget is None else budget
        end = time.monotonic() + budget
        P.Tdp.deadline = _X_DEADLINE[0] = end

        def run():
            for name, fn in (("живлення", self._tdp_restore), ("частота GPU", self._gpu_restore),
                             ("турбо", self._boost_end), ("екран", self._restore_display)):
                if time.monotonic() >= end:
                    decky.logger.warning(f"вивантаження: не встиг повернути — {name}")
                    continue
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    decky.logger.warning(f"вивантаження ({name}): {e!r}")
        import threading
        t = threading.Thread(target=run, name="afps-unload", daemon=True)
        t.start()
        t.join(max(0.1, budget + 0.3))
        if t.is_alive():
            decky.logger.warning("вивантаження: повернення не завершилось вчасно")
        P.Tdp.deadline = _X_DEADLINE[0] = None

    async def _uninstall(self):
        # Decky кличе це й при оновленні — уже після _unload (executor закрито): лише синхронно
        for fn in (self._restore_display, self._tdp_restore, self._gpu_restore):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"uninstall restore: {e!r}")

    # ---------------- state

    def _reset_game_state(self):
        self.mango_choke_done = False   # 0.99.4: рішення «без MangoHud» — раз за сесію
        self.gtt_peak = 0.0       # пік заповнення GTT (частка ліміту) за сесію
        # 1.0.6: класи ривків (кільцевий буфер контексту) і історія GTT сесії
        self.spike_cls, self.spike_log, self.ctx_ring = {}, [], []
        self.gtt_at, self.gtt_reach, self.gtt_hi_s, self.gtt_rate_hist, self.gtt_st_t = {}, {}, 0.0, [], 0.0
        self.gtt_hit = False      # цієї сесії вже знизили текстури через GTT
        self.gtt_t = 0.0
        self.gtt_frac = 0.0       # останнє заповнення GTT (частка ліміту)
        self.hung = False         # 0.95: кадри завмерли ≥ 15 с — гра зависла, рішення AutoFPS на паузі
        self.hang_seen = False    # …хоч раз за цю сесію (сигнал уроків hang)
        self.hang_t = 0.0
        # 1.0.4: класи завмирань — стартове (перші FREEZE_START_S, кадри ожили), тимчасове (ожили під час гри),
        # серйозне (GTT біля межі / потоки гри застрягли на ttm / довго без кадрів / сесія скінчилась завмерлою)
        self.freeze_n, self.freeze_max_s = 0, 0.0
        self.freeze_severe = False
        self.freeze_kind = None   # клас останнього завмирання
        self.freeze_live0 = None  # чиста гра (_live_s) на момент, коли ожило тимчасове завмирання
        self.live_sm_s = self.live_tm_s = 0.0   # секунди чистої (не завмерлої, не завантаження) гри
        self.quiet_next = None    # тихий режим: зміна «з наступного запуску» в цій сесії вже є (res / gfx)
        # 0.96: арбітр одного просідання — одна зміна «з наступного запуску» за сесію і журнал рішень
        self.arb = None           # {"kind": gfx | res | limit, "why": …}
        self.arb_log = []
        self.tune_changed = False  # графіку цього запуску змінено (ще не перевірена наступною сесією)
        self.tdp_rescued = False  # у цій сесії живлення піднімали через просідання
        self.tdp_probe = None     # пробний спуск збереженого живлення (назва позначки) у цій сесії
        self.gpu_probe_from = None  # пробний спуск збереженої частоти GPU: з якої частоти
        self.sess_probe = False   # у цій сесії вже був пробний спуск (живлення або частота GPU)
        self.sess_tdp_key = None  # перший ключ живлення сесії (зміна посеред сесії — без проби)
        self.tdp_probe_from = None
        self.sess_est = []        # оцінка FPS кожного 10-с вікна гри (як у замірі графіки) — зсув після підбору
        self.sess_meas = []       # 1.0.4: виміряний FPS тих самих вікон (без прогнозу запасу)
        self.sess_gpu = []        # навантаження GPU тих самих вікон
        self.gtt_hist = []        # [(t, частка GPU)] за ~60 с — прогноз заповнення відеопам'яті
        self.gtt_fc_done = False
        self.mem_dropped_now = False  # 0.96: _memory_check знизив текстури в кінці цієї сесії
        self.mem_next = False     # 1.0.4: зниження текстур з наступного запуску справді записано (не «noop»)
        self.sess_lim_cap = None  # 1.0.4: власний ліміт FPS, нижчий за ціль графіки, у який впиралась гра
        self.gpu_clk_hist = []    # [(t, МГц)] частота GPU під навантаженням (≥ 85 %) за 60 с — телеметрія
        self.gpu_clk_meds, self.gpu_drop_max = [], 0.0
        self.thr_evt = None       # 1.0.4: перше спрацювання «температура» в throttle_status (сирі біти, °C, МГц, Вт)
        self.pv, self.pv_t, self.pv_trial, self.pv_note = None, 0.0, None, None   # 1.0.5: статистика / проба живлення
        self.pv_trial_wait = None
        self.boost_note = None    # 1.0.5: рішення про турбо CPU цієї сесії (журнал, картка)
        self.boost_win = []       # 1.0.5: вікна гри для A/B турбо в ручному режимі
        self.low_win, self.low_trial, self.low_t0, self.low_note = [], None, 0.0, None   # 1.0.6: нижча ціль
        self.low_up, self.low_up_decided, self.low_base_seen, self.low_last_logged = None, False, 0, False
        self.pv_checked = set()
        self.tm_log_t = 0.0
        self.ttm_t = self.hb_t = 0.0
        self._ttm_d = {}          # потік гри в стані D на ttm: tid → з якого часу
        self._gpid = None         # (comm, pid) процесу гри — кеш потоку спостереження
        self.applied_key = None
        self.mako_cap_sent = None
        self.mako_cap_key = None
        self.mako_seen_t = None
        self.mako_cap_ack = False
        self.limit_live = None
        self.limit_note = ""
        self.power_user = False
        self.appid = None
        self.pid = None
        self.game_started = 0.0
        self.phase = "idle"       # idle|warmup|probe|locked|manual
        self.phase_t = 0.0
        self.samples = []         # [(t, fps, gpu)]
        self.base = 0             # базовий (реальний) FPS
        self.mult = 1             # множник фрейм-генерації
        self.native_p10 = 0.0
        self.bad_windows = 0
        self.idle_windows = 0
        self.last_probe = 0.0
        self.up_tries = 0             # невдалі заміри «є запас» у цій сесії (пауза росте)
        self.up_sess_done = False     # проба вгору «раз на N сесій / за таймером» у цій сесії вже була
        self.probe_from = None        # проба вгору: (рівень, множник, замір), з яких пішли
        self.session_drops = 0        # скільки разів у цій сесії монітор знизив рівень
        self.tdp_change_t = 0.0       # коли востаннє змінилась сходинка живлення (вікна заміру графіки — геть)
        self.thermal_from = None      # перегрів під час «max» (підбір графіки): повернути max після охолодження
        self.qres = None              # 0.95: фактична роздільність з OptiScaler.log {display, render, verified}
        self.qres_t, self.qres_busy = 0.0, False
        self.quiet_res_verified = None  # 1440×900 справді діє: True / False / None (не перевірено, без OptiScaler)
        self.tm_capped = False        # останній замір графіки — впритул у ліміт (оцінка за навантаженням GPU)
        self.spl_w = {}               # профіль → вати APU під повним навантаженням GPU (підпис сходинки)
        self.limit_user = None        # ліміт, який гравець поставив у швидкому меню Steam
        self.limit_seen = None
        self.skip_since = 0
        self.thermal_owned = False
        self.sess_win = []
        self.sess = None          # радник: зразки споживання цієї сесії
        self.frames_ok = 0        # скільки зразків FPS ≥15 — гра справді показувала картинку
        self.adv_t = self.adv_mako_t = self.adv_pd_t = 0.0
        self.energy_last = None
        self.boost_variant = None
        self.last_apply = 0.0
        self.tuning = False       # цей запуск — крок автопідбору графіки
        self.manual_measured = False  # фіксований FPS: замір для автопідбору вже зроблено
        self.user_started = False     # натиснуто «Почати підбір» у цій сесії гри
        self.warned_no_data = False
        self.cur_info = {}
        self.sfg = 0              # множник генерації кадрів, увімкненої обгорткою в цій сесії
        self.message = "Гра не запущена через AutoFPS"
        self.manual_key = None
        self.tdp_state = "off"    # off | max | descending | settled
        self.tdp_cur = None
        self.tdp_last = 0.0
        self.tdp_floor = 0        # нижче цього вже не тримало
        self.tdp_samples = []
        self.tdp_key = None
        self.tdp_ref = None       # VRR: p10 на повному живленні
        self.hot, self.hot_since, self.hot_warned = False, 0, False
        self.game_bound = None    # упор гри за підбором графіки: cpu | gpu | None
        self.quiet_turbo = False  # тихий режим: турбо CPU дозволено (гра впирається в процесор)
        self.quiet_ceil = None    # тихий режим: стеля через температуру (до кінця гри або охолодження)
        self.qt_hot_since = self.qt_cool_since = 0.0
        self.quiet_marked = set() # тихий режим: графіку нижче вже позначено в цій сесії (fps / hot)
        self.quiet_tune_mark = None  # …а під час підбору графіки — позначка для _record_tune
        self.quiet_hot_counted = False  # позначку «гаряче» з підбору вже пораховано (tune.json → quiet_hot)
        self.quiet_plans = set()  # тихий режим: дії підбору графіки в цій сесії (1440×900 / живлення ↑)
        self.quiet_temp = False   # сходинка вгору лише на цю сесію (графіку можна нижче) — пару не пишемо
        self.quiet_gfx_can = False   # автопідбір графіки ще може знизити графіку (не мінімум)
        self.quiet_res_on = False    # цей запуск — з виходом 1440×900 (вимоглива гра)
        self.manual_res = False      # гравець вибрав роздільність гри сам (resolution.json)
        self.tune_level = None       # сходинка графіки цього запуску
        self.fg_rough_done = None # сходинка графіки, яку вже позначено «нерівна з MAKO» в цій сесії
        self.calib = None
        self.tm_raw, self.tm_windows, self.tm_t, self.tm_saved_n = [], [], 0.0, 0
        self.tm_forecast = None
        self.tm_fc_toasted = None     # 0.96.1: тост-прогноз графіки цієї сесії вже був (restart / same)
        self.tm_fc_pending = None
        self.tm_pending = None
        self.tm_over = []
        self.tm_over_m = []
        self.ue_checked = False
        self.mango_cap, self.cap_over, self.cap_t = False, 0, 0.0
        _mango_last[0] = _mango_file_value()   # обгортка щойно записала ліміт цього запуску
        _mango_lock[0] = 0.0
        self.menu_t, self.menu_mtime, self.menu_changed = 0.0, None, False
        self.gpu_state = "off"    # off | ref | descending | settled
        self.gpu_cur = None       # МГц (None — авто)
        self.gpu_ok = None        # остання частота, що тримала
        self.gpu_ref = None       # (p10, p5) на авто-частоті
        self.gpu_samples, self.gpu_t, self.gpu_key, self.gpu_bad = [], 0.0, None, 0
        self.gpu_hw = []          # [(t, частота GPU, частота CPU, навантаження GPU)]
        self.gpu_ref_clk = None   # частота, яку GPU сам тримав під навантаженням на «авто»
        self.perf_typical, self.tdp_bad = None, 0
        self.gpu_ref_w = []
        self._sm_reset()          # плавність кадрів (1% low, ривки) — 0.90
        self.sm_t = self.sm_level_t = self.sm_power_t = self.fg_adv_t = 0.0
        self.sm_drops = 0
        self.fg_advised, self.fg_advice_text = set(), ""
        # 1.0: решта стану сесії — до цього переходила з попередньої гри (tm_gpu: навантаження GPU замірів графіки
        # попередньої гри псувало вузьке місце, драбину й тихий режим наступної)
        self.tm_gpu = []
        self.mon_avgs = []
        self.cool_since = 0
        self.tdp_check_t = self.fg_watch_t = self.sm_mon_t = self.applied_t = 0.0
        self.tdp_gpu = None
        self.tdp_good = self.tdp_edge = 0
        self.mako_cap_t, self.mako_cap_tries = 0.0, 0
        self.mango_deferred = False
        self.game_update = None
        self.mako_share = EN.MakoShare()   # частка MAKO рахується з різниці замірів — не з процесів попередньої гри
        self.probe_empty = 0         # 1.0: заміри без даних FPS поспіль (MangoHud не пише журнал)
        self.resumed = False          # 1.0: плагін перезапустився посеред гри — сесію підхоплено

    def _restore_display(self):
        """Ліміт FPS / VRR — як було до гри, але лише якщо там і досі наше значення (Steam чи
        MAKO могли вже поставити своє — тоді не чіпаємо)."""
        self.applied_key = None
        write_mango_limit(0)
        orig = getattr(self, "disp_orig", None)
        lim, vrr = getattr(self, "applied_limit", None), getattr(self, "applied_vrr", None)
        self.disp_orig = self.applied_limit = self.applied_vrr = None
        if orig is None:
            return                              # у цій грі атомів не писали (напр. MAKO)
        dev = dict(self.device)

        def job():
            nonlocal orig
            orig = getattr(self, "_disp_snap", None) or orig    # знімок «як було» — з потоку io
            self._disp_snap = None
            self._forget_orig("display")
            try:
                cur = get_root_atoms("GAMESCOPE_FPS_LIMIT", "GAMESCOPE_VRR_ENABLED")
                if lim is not None and cur.get("GAMESCOPE_FPS_LIMIT") in (lim, None):
                    set_root_atom("GAMESCOPE_FPS_LIMIT", orig.get("GAMESCOPE_FPS_LIMIT") or 0)
                elif lim is not None:
                    decky.logger.info("ліміт після гри змінено ззовні — не повертаю")
                if vrr is not None and orig.get("GAMESCOPE_VRR_ENABLED") is not None and \
                        cur.get("GAMESCOPE_VRR_ENABLED") in (vrr, None):
                    set_root_atom("GAMESCOPE_VRR_ENABLED", orig["GAMESCOPE_VRR_ENABLED"])
                if dev.get("refresh_control"):
                    set_root_atom("GAMESCOPE_DYNAMIC_REFRESH", dev["max_hz"])
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"restore display: {e!r}")
        self._run_io(job)

    # ---------------- сповіщення

    def _notify(self, title, body, toast=False):
        """Запис у журнал плагіна (вкладка «Сервіс» → «Останні дії»). Спливаюче сповіщення в Steam — лише
        toast=True: падіння / зависання гри з причиною (вимога користувача 20.12: без спаму)."""
        if not hasattr(self, "events"):
            self.events = []
        self.events.append({"t": int(time.time()), "title": title, "body": body, "crash": bool(toast)})
        decky.logger.info(f"[{getattr(self, 'appid', None) or '-'}] {title}: {body.replace(chr(10), ' / ')}")
        del self.events[:-40]
        if not toast:
            return
        emit = getattr(decky, "emit", None)
        loop = getattr(self, "loop", None)
        if emit and loop:
            try:
                loop.call_soon_threadsafe(lambda: loop.create_task(emit("autofps_toast", title, body)))
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"emit failed: {e}")

    def _hlx_risk_check(self):
        """FSR 4 «на свій ризик» у грі з античитом, а гра так і не показала картинку (EAC відкинув
        бібліотеку — «Untrusted system file») — прибрати, щоб наступний запуск був звичайним."""
        try:
            appid = str(self.appid)
            g = H.load_game(appid)
            if not g.get("enabled") or not g.get("ac_risk") or not (self.cur_info or {}).get("mangohud"):
                return
            dur = time.time() - self.game_started
            if dur >= 240 or getattr(self, "frames_ok", 0) >= 40:
                return
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"hlx risk check: {e!r}")
            return
        ac = g.get("ac_risk")

        def job():
            H.remove(appid, decky.logger.info)
            g2 = H.load_game(appid)
            g2["error"] = (f"гра не показала картинку з FSR 4 ({int(dur)} с) — схоже, античит {ac} не пустив. "
                           "FSR 4 вимкнено, оригінальні файли повернуто")
            H.save_game(appid, g2)
        self._run_io(job)
        self._notify("AutoFPS: FSR 4 вимкнено", f"Гра з античитом ({ac}) не запустилась з FSR 4 — повернув оригінальні файли", toast=True)

    def _hlx_crash_cleanup(self, appid):
        try:
            H.remove(appid, decky.logger.info)
            g = H.load_game(appid)
            g["error"] = "гра впала на старті з HLX FSR 4 — вимкнено, оригінальні файли повернуто"
            H.save_game(appid, g)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"hlx crash cleanup: {e!r}")

    def _opti_selfcheck(self, now):
        """Після виходу з гри: FSR 4 Lite і гра впала на старті — прибрати HLX з гри."""
        method = str(self.cur_info.get("opti_method") or "")
        crash = _load_json(os.path.join(CACHE_DIR, "last_crash.json"), None) or {}
        crashed = (str(crash.get("appid")) == str(self.appid)
                   and int(crash.get("t", 0)) >= int(self.game_started))
        if method.startswith("hlx"):
            if crashed:
                # гра падає на старті з HLX FSR 4 — прибрати, щоб наступний запуск був чистим
                self.loop.run_in_executor(None, self._hlx_crash_cleanup, str(self.appid))
                self._notify("AutoFPS: FSR 4 Lite вимкнено",
                             "Гра закрилась одразу після старту з HLX FSR 4 — повернув оригінальні файли гри", toast=True)
            return

    def _crash_check(self):
        """Гра впала (сигнал, systemd-coredump) — сказати; з обмежувачем OptiScaler — вимкнути його."""
        if self.appid:
            appid0, started0 = str(self.appid), float(self.game_started)
            self._run_io(lambda: self._ue_crash_job(appid0, started0))   # UE пише звіт і без кадрів / CSV
        path = getattr(self.reader, "path", None) or ""
        name = os.path.basename(path)
        comm = re.sub(r"_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(_summary)?\.csv$", "", name)[:15] if path else ""
        if not comm or not self.appid:
            return
        appid, started = str(self.appid), float(self.game_started)
        self._run_io(lambda: self._crash_job(appid, started, comm))

    # ---------------- уроки падінь (engine_rules, 0.92)

    def _end_flag(self, appid, started, sig):
        """Сигнал падіння цієї сесії від перевірок після гри (потік io) — для _lessons_end (той самий потік, FIFO)."""
        fl = getattr(self, "_end_flags", None)
        if fl is None:
            fl = self._end_flags = {}
        fl.setdefault((str(appid), int(started)), set()).add(sig)
        for k in list(fl)[:-8]:
            fl.pop(k, None)

    @staticmethod
    def _last_exit_for(appid, started, session=""):
        """last_exit.json обгортки, якщо він саме від цієї сесії (інакше {})."""
        ex = _load_json(LAST_EXIT_FILE, {}) or {}
        if not isinstance(ex, dict) or str(ex.get("appid")) != str(appid):
            return {}
        if session and ex.get("session"):
            return ex if ex.get("session") == session else {}
        try:
            return ex if abs(float(ex.get("started", 0)) - float(started)) <= 10 else {}
        except (TypeError, ValueError):
            return {}

    def _lessons_record(self, appid, started, cur, ex, signals):
        """Записати сесію в уроки: що було ввімкнено цього запуску (атрибуція — по втручанню) і сигнали.
        Повертає текст тосту або "". Виконується в потоці (читання файлів і exe рушія)."""
        import engine_rules as ER
        try:
            tune = _load_json(TUNE_FILE, {}) or {}
            te = next((e for k, e in tune.items() if str(k).split(":")[0] == str(appid) and isinstance(e, dict)), {})
        except Exception:  # noqa: BLE001
            te = {}
        install = te.get("install") or H.load_game(str(appid)).get("install") or H.find_install(str(appid)) or None
        compat = os.path.join(HOME, ".local/share/Steam/steamapps/compatdata", str(appid))
        ctx = ER.context(str(appid), install, compat, adapter=str(te.get("engine") or ""),
                         mako=bool(cur.get("ext_fg")))
        active = ER.session_vars(str(cur.get("session") or ex.get("session") or ""))
        if int(ex.get("mako", cur.get("ext_fg") or 0) or 0):
            active["mako"] = 1
        method = str(ex.get("hlx") or cur.get("opti_method") or "")
        if method.startswith("hlx"):
            active["hlx"] = method
        ll = int(ex.get("ll", cur.get("ll") or 0) or 0)
        if ll:
            active["ll"] = ll
        try:
            build = str(_load_json(os.path.join(CFG_DIR, "builds.json"), {}).get(str(appid)) or "")
        except Exception:  # noqa: BLE001
            build = ""
        try:
            msg = ER.record_session(str(appid), ctx, active, signals, build)
        except C.LockTimeout as e:
            # 1.0.2: lessons.json зайнятий — без замка не пишемо, урок запишемо пізніше (тост тоді не показуємо)
            self._retry_locked(lambda: ER.record_session(str(appid), ctx, active, signals, build),
                               f"уроки {appid}: lessons.json", e)
            return ""
        decky.logger.info(f"уроки: {appid} сигнали {signals or '—'}, втручання {sorted(active)}"
                          + (f" — {msg}" if msg else ""))
        return msg

    def _lessons_end(self, switch=False):
        """Після гри: як вона закінчилась (last_exit.json обгортки + звіти UE + systemd-coredump) → уроки.
        switch — процес гри змінився (гра перезапустила себе): без кінця сесії від обгортки — без уроку (невідомо)."""
        if not self.appid:
            return
        appid, started, cur = str(self.appid), float(self.game_started), dict(self.cur_info or {})
        gtt = bool(getattr(self, "gtt_hit", False))
        # 0.95 (рев'ю): завмирання 15 с, після якого гра ожила (довге завантаження, лаунчер без кадрів), —
        # не зависання. Справжні зависання R&C тривали до кінця сесії
        rd = getattr(self, "reader", None)
        hang = bool(getattr(self, "hung", False)) or float(getattr(rd, "frozen_max", 0.0) or 0.0) >= 60

        def job():
            try:
                ex = self._last_exit_for(appid, started, str(cur.get("session") or ""))
                signals = sorted((getattr(self, "_end_flags", {}) or {}).pop((appid, int(started)), set()))
                if not ex and switch:
                    decky.logger.info(f"уроки: {appid} — процес гри змінився без кінця сесії обгортки, не записую")
                    return
                if not ex:
                    signals.append("abnormal_end")      # обгортка не дописала кінець сесії
                    # current.json цієї сесії лишився (обгортку вбили) — прибрати, інакше на старті плагіна
                    # _stale_session_check записав би ту саму сесію вдруге з хибним «перезавантаженням»
                    left = _load_json(CURRENT_FILE, None)
                    if isinstance(left, dict) and str(left.get("appid")) == appid and                             (left.get("session") or "") == (cur.get("session") or "") and not self._detect_game():
                        try:
                            os.replace(CURRENT_FILE, LAST_GAME_FILE)
                        except OSError:
                            pass
                else:
                    steam = int(ex.get("steam_sig") or 0)
                    if steam and "uecc" in signals:
                        signals.remove("uecc")           # вихід через Steam: звіт UE на закритті — не падіння
                    if int(ex.get("fast") or 0) and not steam and "abnormal_end" not in signals:
                        # 0.95: швидке закриття з кодом 0 — часто сам гравець (вийшов з меню гри): слабкий сигнал
                        signals.append("fast_exit0" if int(ex.get("rc") or 0) == 0 else "fast_exit")
                    if int(ex.get("rc") or 0) in (134, 136, 139) and not steam:
                        signals.append("rc")             # SIGABRT / SIGFPE / SIGSEGV (код 128 + сигнал)
                    try:
                        import ue_tweaks as UE
                        if not steam and "uecc" not in signals and                                 UE.session_crash(appid, started, float(ex.get("t") or 0) or None):
                            signals.append("uecc")
                    except Exception:  # noqa: BLE001
                        pass
                if hang:
                    # 0.95: кадри завмирали ≥ 15 с — гра зависла (як би сесія не закінчилась: вихід через Steam,
                    # вбивство, обгортка не дожила). Слабкий сигнал: сам по собі втручань не вимикає
                    signals.append("hang")
                if gtt:
                    # відеопам'ять (GTT) була біля ліміту: зависання / вбита гра — через пам'ять, а не через
                    # FSR 4 Lite / MAKO / твіки; текстури вже знижено (_gtt_tick). Справжні падіння лишаються.
                    signals = [s for s in signals if s not in ("abnormal_end", "fast_exit", "fast_exit0", "hang")]
                msg = self._lessons_record(appid, started, cur, ex, sorted(set(signals)))
                self._lessons_ck = None
                if msg:
                    self._notify("AutoFPS: урок з падіння",
                                 msg + ". Повернути: меню AutoFPS → «Графіка» → «Графіка ігор» → «Увімкнути для цієї гри»", toast=True)
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"уроки: {e!r}")
        self._run_io(job)

    @staticmethod
    def _boot_time():
        try:
            with open("/proc/stat") as f:
                for ln in f:
                    if ln.startswith("btime"):
                        return int(ln.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return 0

    def _stale_session_safe(self):
        try:
            return self._stale_session_check()
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"обірвана сесія: {e!r}")
            return None

    def _stale_session_check(self):
        """Старт плагіна: current.json лишився, а обгортки вже немає і last_exit.json цієї сесії не записано —
        гра закінчилась не виходом (зависання → примусове перезавантаження, як R&C 19.12 двічі). Раніше це
        губилось; тепер — слабкий сигнал уроків (abnormal_end) для втручань цієї сесії і тост."""
        cur = _load_json(CURRENT_FILE, None)
        if not isinstance(cur, dict) or not cur.get("appid"):
            return None
        if self._detect_game():
            return None                          # обгортка жива — гра йде (плагін перезапустився посеред гри)
        appid, started = str(cur.get("appid")), float(cur.get("started") or 0)
        ex = self._last_exit_for(appid, started, str(cur.get("session") or ""))
        # гонка: поки читали, обгортка нової гри могла записати свій current.json — перечитати перед перенесенням
        now_cur = _load_json(CURRENT_FILE, None)
        if not isinstance(now_cur, dict) or now_cur.get("pid") != cur.get("pid") or                 now_cur.get("started") != cur.get("started") or self._detect_game():
            return None
        try:
            os.replace(CURRENT_FILE, LAST_GAME_FILE)
        except OSError:
            pass
        if ex:
            return None                          # обгортка дожила до кінця гри — лише не прибрала current.json
        boot = self._boot_time()
        reboot = bool(boot and started and boot > started)
        when = time.strftime("%d.%m %H:%M", time.localtime(started)) if started else "?"
        name = self._game_name(appid) or 'Гра ' + appid
        hb = self._heartbeat_for(appid, started, str(cur.get("session") or ""))
        hb_gtt = bool(hb and hb.get("gtt_total") and float(hb.get("gtt_used") or 0) / float(hb["gtt_total"])
                      >= self.GTT_WARN)
        hb_frozen = bool(hb and float(hb.get("frozen_s") or 0) >= LogReader.HANG_S)
        marked = self._gtt_hit_since(appid, started)
        # журнал ядра тієї сесії: «застряг на ttm» — відеопам'ять; amdgpu timeout / reset — збій драйвера
        kern = "" if marked or hb_gtt else self._kernel_hang_cause(reboot, started)
        end = "hang" if (marked or hb_gtt or hb_frozen or kern) else "abnormal"
        self._sessions_append(self._incomplete_session(appid, started, hb, end, marked or hb_gtt or kern == "ttm"))
        if marked or hb_gtt or kern == "ttm":
            # 0.94.1: цієї сесії GTT доходив до ліміту (R&C 19.12: гра застрягла в ядрі, лише перезавантаження) —
            # причина відома, уроків проти втручань не пишемо; текстури вже знижено з наступного запуску.
            # 0.95: те саме, якщо про це знає лише пульс сесії (heartbeat.json) або журнал ядра (ttm_global_swapout)
            why = ("відеопам'ять біля ліміту" if marked else
                   "пульс сесії: відеопам'ять біля ліміту" if hb_gtt else "журнал ядра: гра застрягла на ttm")
            if not marked:
                self._gtt_mark(appid, why=why, toast=False)      # mem_drop +1 і позначка — під час гри не встигли
            decky.logger.info(f"обірвана сесія {appid}: {why} — без уроку")
            self._notify("AutoFPS: гра зависла через відеопам'ять",
                         f"{name} (запуск {when}): відеопам'ять заповнилась. "
                         "З наступного запуску текстури нижче — так має не повторитись", toast=True)
            return "gtt_full" if marked else "vram"
        signals = ["abnormal_end"] + (["hang"] if hb_frozen else [])
        msg = ""
        if cur.get("session"):                   # сесія обгортки 0.92+: відомо, що саме було ввімкнено
            try:
                msg = self._lessons_record(appid, started, cur, {}, signals)
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"уроки (обірвана сесія): {e!r}")
        if kern == "gpu":
            self._notify("AutoFPS: збій відеодрайвера",
                         f"{name} (запуск {when}): відеодрайвер (amdgpu) не відповідав або перезапускався — "
                         + ("система перезавантажилась. " if reboot else "сесія обірвалась. ")
                         + (msg + ". " if msg else "")
                         + "Якщо повторюється в цій грі — збери діагностику в «Сервіс»", toast=True)
            return "abnormal_end"
        self._notify("AutoFPS: гра не завершилась нормально",
                     f"{name} (запуск {when}): "
                     + ("система перезавантажилась посеред гри. " if reboot else "сесія обірвалась без виходу з гри. ")
                     + ("Гра зависла (кадри завмерли). " if hb_frozen else "")
                     + (msg + ". " if msg else "Якщо повториться — AutoFPS вимкне для гри останні зміни. ")
                     + "Збери діагностику в «Сервіс», якщо гра зависла", toast=True)
        return "abnormal_end"

    KERNEL_HANG_RE = "blocked for more than|ttm_global_swapout|amdgpu.*(timeout|reset)"

    @classmethod
    def _kernel_hang_log(cls, reboot, started):
        """Рядки журналу ядра про зависання тієї сесії (без root: deck у групі wheel читає журнал).
        Перезавантаження — попереднє завантаження (-b -1), інакше поточне з часу старту гри."""
        cmd = ["journalctl", "-k", "--no-pager", "-o", "cat", "-g", cls.KERNEL_HANG_RE]
        cmd += ["-b", "-1"] if reboot else ["-b", "0", "--since", f"@{int(started or 0)}"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, env=_clean_env())
        except (OSError, subprocess.SubprocessError):
            return []
        # рядок команди ядра має «amdgpu.lockup_timeout=…» — не збій
        return [ln for ln in (r.stdout or "").splitlines()
                if ln.strip() and "command line" not in ln.lower() and "lockup_timeout" not in ln]

    def _kernel_hang_cause(self, reboot, started):
        """ttm — гра застрягла на відеопам'яті; gpu — amdgpu timeout / reset; "" — нічого такого."""
        lines = self._kernel_hang_log(reboot, started)
        if any("ttm_" in ln for ln in lines):
            return "ttm"
        if any(re.search(r"amdgpu.*(timeout|reset)", ln, re.I) for ln in lines):
            return "gpu"
        return ""

    @staticmethod
    def _heartbeat_for(appid, started, session=""):
        """Останній пульс (heartbeat.json), якщо він від цієї сесії, інакше None."""
        hb = _load_json(_heartbeat_file(), None)
        if not isinstance(hb, dict) or str(hb.get("appid")) != str(appid):
            return None
        if session and hb.get("session"):
            return hb if hb.get("session") == session else None
        try:
            return hb if abs(float(hb.get("started") or 0) - float(started)) <= 10 else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _incomplete_session(appid, started, hb, end, vram):
        """Запис sessions.jsonl для сесії, що не дійшла до кінця (з останнього пульсу)."""
        hb = hb or {}
        t = float(hb.get("t") or 0)
        return {"v": 1, "appid": str(appid), "t0": int(started or 0),
                "dur": int(t - started) if t and started and t > started else None,
                "end": end, "vram": bool(vram), "gtt_peak": hb.get("gtt_peak"),
                "psi_stall_s": hb.get("psi_stall_s"), "hung": end == "hang",
                "frozen_s": hb.get("frozen_s"), "profile": hb.get("profile")}

    @staticmethod
    def _gtt_hits(appid=None):
        d = _load_json(_gtt_hits_file(), {}) or {}
        if not isinstance(d, dict):
            d = {}
        return d if appid is None else [t for t in (d.get(str(appid)) or []) if isinstance(t, (int, float))]

    @staticmethod
    def _gtt_hits_add(appid, t):
        """Позначка «гра дійшла до ліміту відеопам'яті» — одразу, атомарно і з fsync (до зависання секунди)."""
        with _GTT_HITS_LOCK:
            d = Plugin._gtt_hits()
            d[str(appid)] = (list(d.get(str(appid)) or []) + [int(t)])[-10:]
            C.save_json_durable(_gtt_hits_file(), d)

    @classmethod
    def _gtt_hit_since(cls, appid, started):
        """Позначка GTT цієї сесії (або пізніше): gtt_hits.json (0.95, незалежно від рушія) або tune.json."""
        try:
            if any(int(t) >= int(started) - 5 > 0 for t in cls._gtt_hits(appid)):
                return True
            tune = _load_json(TUNE_FILE, {}) or {}
        except Exception:  # noqa: BLE001
            return False
        for k, e in tune.items():
            if str(k).split(":")[0] == str(appid) and isinstance(e, dict):
                try:
                    if int(e.get("gtt_hit") or 0) >= int(started) - 5 > 0:
                        return True
                except (TypeError, ValueError):
                    pass
        return False

    def _ue_crash_job(self, appid, started):
        try:
            import ue_tweaks as UE
            ex = self._last_exit_for(appid, started)
            if UE.session_crash(appid, started, float(ex.get("t") or 0) or None):
                self._end_flag(appid, started, "uecc")
            if UE.crash_check(appid, started, log=decky.logger.info, ended=float(ex.get("t") or 0) or None):
                self._notify("AutoFPS: UE5 твік вимкнено для цієї гри",
                             "Гра впала з ним (звіт у Saved/Crashes). Наступний запуск — без твіку. "
                             "Увімкнути знову: «Графіка» → «Графіка ігор» → «Увімкнути для цієї гри»")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"ue crash check: {e!r}")

    def _crash_job(self, appid, started, comm):
        try:
            r = subprocess.run(["journalctl", "--no-pager", "-o", "cat", "--since", f"@{int(started)}",
                                "SYSLOG_IDENTIFIER=systemd-coredump"], capture_output=True, text=True,
                               timeout=10, env=_clean_env())
        except (OSError, subprocess.SubprocessError):
            return
        m = re.search(r"Process \d+ \((.{1,15})\) of user \d+ terminated abnormally with signal (\d+)", r.stdout or "")
        if not m or m.group(1) != comm:
            return
        sig = m.group(2)
        decky.logger.warning(f"гра {appid} ({comm}) впала: сигнал {sig}")
        self._end_flag(appid, started, "coredump")
        g = H.load_game(appid)
        if g.get("ll_limit"):
            try:
                H.set_ll(appid, False)
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"вимкнення обмежувача: {e!r}")
            self._notify("AutoFPS: гра впала — обмежувач OptiScaler вимкнено",
                         "Гра завершилась з помилкою (не зависла консоль). Обмежувач кадрів OptiScaler для неї вимкнено", toast=True)
        else:
            self._notify("AutoFPS: гра впала", f"Гра завершилась з помилкою (сигнал {sig}), консоль у порядку. "
                                               "Якщо повториться — натисни «Зібрати діагностику» в «Сервіс»", toast=True)

    def _report_crash(self):
        crash = _load_json(os.path.join(CACHE_DIR, "last_crash.json"), None)
        if not crash or int(crash.get("t", 0)) <= self.last_crash_t:
            return
        self.last_crash_t = int(crash["t"])
        nxt = {"safe": "без втручання AutoFPS (безпечний режим)"}.get(crash.get("to"), "")
        self._notify("AutoFPS: гра закрилась одразу",
                     f"Гра працювала {crash.get('dur')} с (код {crash.get('rc')}). "
                     + (f"Наступний запуск — {nxt}. " if nxt else "")
                     + "Збери діагностику й додай у GitHub Issues", toast=True)

    def _version_health(self):
        """Після гри: чи не з'явились нові проблеми після оновлення плагіна."""
        try:
            import doctor
            import versions
            ver = _load_json(os.path.join(_PLUGIN_DIR, "package.json"), {}).get("version", "?")
            msg = versions.record(ver, doctor.check(str(self.appid)))
            if msg:
                self._notify("AutoFPS: після оновлення стало гірше", msg)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"version health: {e!r}")

    def _report_rollback(self):
        rb = _load_json_cached(os.path.join(CACHE_DIR, "last_rollback.json"), None)   # щосекунди — з кешу за mtime
        if not isinstance(rb, dict) or int(rb.get("t", 0)) <= getattr(self, "last_rollback_t", 0):
            return
        self.last_rollback_t = int(rb["t"])
        n = len(rb.get("files") or [])
        self._notify("AutoFPS: зміни відкочено",
                     f"Гра закрилась через {rb.get('dur')} с — {n} змінених AutoFPS файлів повернуто "
                     "до оригіналу. Якщо гра падає знову, наступний запуск буде безпечнішим")

    def _mode_report(self, cur):
        mode = cur.get("mode", "full")
        parts = []
        if mode == "safe":
            parts.append("Безпечний режим: AutoFPS нічого не змінює (гра падала на старті)")
        elif cur.get("ext_fg"):
            parts.append(f"Генерація кадрів MAKO ×{max(1, self.sfg)}")
        if cur.get("opti_method") == "hlx-direct":
            parts.append("FSR 4 Lite замість FSR 3.1 гри: у налаштуваннях гри вибери AMD FSR")
        elif cur.get("opti_method") == "hlx-scaler":
            parts.append("FSR 4 Lite через OptiScaler: у налаштуваннях гри вибери DLSS (або FSR)")
        if cur.get("mangohud") == 0 and mode != "safe":
            parts.append("MangoHud недоступний — FPS не вимірюється")
        return parts

    def _graphics_report(self):
        """Що зроблено з графікою гри на цьому запуску (пише bin/autotune.py)."""
        if not self.settings["autotune"]:
            return "Автопідбір графіки вимкнено"
        e = self._tune_entry()
        if not e:
            return "Графіку не змінено"
        eng = {"unreal": "Unreal", "unity": "Unity", "re_engine": "RE Engine",
               "generic:fromsoft": "FromSoftware", "generic:xmltext": "XML", "generic:xmlattr": "XML",
               "generic:kvline": "конфіг", "generic:ini": "INI", "generic:json": "JSON",
               "generic:func": "video.scr", "generic:winreg": "реєстр", "opti_ratio": "рендер FSR 4",
               "swarm": "Space Marine 2", "unreal_force": "Unreal, Engine.ini"}.get(e.get("engine"), "")
        if e.get("engine") == "unknown":
            if e.get("reason") == "ue_force_off":
                return e.get("note") or "Графіку гри змінити не можна — підбираю лише FPS"
            if e.get("reason") == "settings_encrypted":
                return "Графіку гри змінити не можна (файл зашифрований) — увімкни FSR 4 Lite: тоді AutoFPS підбиратиме роздільність рендеру"
            return "Рушій гри не підтримується — графіку не змінюю, лише FPS"
        if e.get("user_override"):
            return "Графіка: твої налаштування з меню гри — не чіпаю"
        if e.get("disabled"):
            return "Графіка: оригінальні налаштування гри"
        if e.get("applied_level") is None:
            return e.get("note") or "Графіку не змінено"
        step = f"сходинка {e['applied_level'] + 1}/{e.get('steps', '?')}"
        if e.get("lowres"):
            step += ", рендер ≈HD заради графіки"
        changed = e.get("changed") and e.get("applied_values") != e.get("original")
        verb = "Змінено графіку" if changed else "Графіка без змін"
        return f"{verb} ({eng}, {step}): {e.get('summary', '')}. {e.get('note', '')}".strip()

    def _out_fps(self):
        return self.base * self.mult

    def _mango_cap_value(self):
        """Ліміт для обмежувача MangoHud (справжні кадри гри) або 0."""
        if not getattr(self, "mango_cap", False) or self.phase == "probe" or not self.base:
            return 0
        ll = int((getattr(self, "cur_info", None) or {}).get("ll") or 0)
        if ll and ll == int(self.base):
            return 0                        # ліміт тримає OptiScaler на початку кадру — другий не потрібен
        if self._vrr():
            return int(self.device["max_hz"] // max(1, self.mult))
        return int(self.base)

    def _real_cap(self):
        """Ліміт справжніх кадрів гри (без умови «gamescope не тримає»)."""
        if self.phase == "probe" or not self.base:
            return 0
        if self._vrr():
            return int(self.device["max_hz"] // max(1, self.mult))
        return int(self.base)

    def _use_mako_cap(self):
        appid = getattr(self, "appid", None)
        if not self._mako_active() or not appid:
            return False
        if ((getattr(self, "games", None) or {}).get(str(appid)) or {}).get("mako_cap_off"):
            return False
        try:
            return M.cap_usable(bool(getattr(self, "ac", False)), str(appid))
        except Exception:  # noqa: BLE001
            return False

    def _emit(self, name, *args):
        emit = getattr(decky, "emit", None)
        loop = getattr(self, "loop", None)
        if emit and loop:
            try:
                loop.call_soon_threadsafe(lambda: loop.create_task(emit(name, *args)))
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"emit {name}: {e}")

    def _mako_cap_request(self, cap):
        """Фронтенд запише base_fps_cap у профіль MAKO через API плагіна MAKO (як пресети)."""
        cap = max(0, min(240, int(cap or 0)))
        key = (cap, bool(getattr(self, "ac", False)))      # док / зарядка — інший варіант профілю MAKO
        if key == getattr(self, "mako_cap_key", None):
            return
        self.mako_cap_key, self.mako_cap_sent, self.mako_cap_t = key, cap, time.time()
        self.mako_cap_ack, self.mako_cap_tries, self.mako_seen_t = False, 1, None
        self.limit_live = None                      # перевіримо за станом рендерера
        self._mako_cap_emit()

    def _mako_cap_emit(self):
        self._emit("autofps_mako_cap", {"appid": str(self.appid), "cap": int(self.mako_cap_sent),
                                        "ac": bool(getattr(self, "ac", False))})

    def _mako_cap_fail(self, hard, why):
        self.limit_live = False
        if hard:                                     # MAKO цього не вміє / не дає — назавжди для гри
            self.games.setdefault(str(self.appid), {})["mako_cap_off"] = True
            self._save_games()
        self._emit("autofps_mako_cap_restore", _load_json(MAKO_CAP_FILE, None))   # наш cap не лишаємо
        self.limit_note = ("ліміт MAKO не спрацював — з наступного запуску ліміт через MangoHud" if hard
                           else "ліміт MAKO не підтвердився — у цій грі зараз без обмеження, спробую знову наступного запуску")
        self._notify("AutoFPS: ліміт MAKO не спрацював",
                     f"MAKO не застосував обмежувач ({why}). " +
                     ("З наступного запуску гри ліміт ставитиму через MangoHud" if hard else "Спробую знову наступного запуску"))

    def _mako_cap_check(self, now):
        cap = getattr(self, "mako_cap_sent", None)
        if cap is None or getattr(self, "limit_live", None) is not None or now - getattr(self, "mako_cap_t", now) < 3:
            return
        if not getattr(self, "mako_cap_ack", False):
            # фронтенд ще не завантажився (перезапуск Decky) — подія загубилась: повторюємо
            if getattr(self, "mako_cap_tries", 0) < 4 and now - self.mako_cap_t > 5 * self.mako_cap_tries:
                self.mako_cap_tries += 1
                self._mako_cap_emit()
            elif getattr(self, "mako_cap_tries", 0) >= 4 and now - self.mako_cap_t > 30:
                self._mako_cap_fail(False, "меню AutoFPS не відповіло")
            return
        st = M.cap_state(cap)
        if st == "live":
            self.limit_live, self.limit_note = True, ""
            decky.logger.info(f"MAKO base_fps_cap={cap} діє")
            return
        if st == "unknown":                         # рендерер MAKO ще не створив swapchain (буває до ~60 с)
            self.mako_seen_t = None
            self.limit_note = "ліміт MAKO діятиме, щойно гра покаже перші кадри"
            return
        if getattr(self, "mako_seen_t", None) is None:
            self.mako_seen_t = now
        hard = st in ("restart", "unsupported", "adaptive")
        if not hard and now - self.mako_seen_t < 25:
            return                                  # pending: MAKO ще перечитує профіль
        self._mako_cap_fail(hard, st)

    def _ue5_crashed(self, appid=None):
        """UE5 твік вимкнено для гри з меню, бо вона з ним падала."""
        try:
            import ue_tweaks as UE
            a = str(self._profile_app(appid) or "")
            st = _load_json_cached(UE.STATE_FILE, {}) if a else {}
            return bool(a and isinstance(st, dict) and (st.get(a) or {}).get("crashed"))
        except Exception:  # noqa: BLE001
            return False

    def _lessons_status(self, appid=None):
        """Для меню: що вимкнено для вибраної гри уроками падінь (0.92) — [{var, label, why, state}]."""
        try:
            import engine_rules as ER
            a = str(self._profile_app(appid) or "")
            if not a:
                return None
            # з контекстом гри — видно й уроки класу (падало в інших іграх рушія), на які посилається тост;
            # кеш на ~30 с: у циклі подій лише glob і читання json, exe рушія — тільки з кешу
            ck = getattr(self, "_lessons_ck", None)
            if ck and ck[0] == a and time.time() - ck[1] < 30:
                return ck[2]
            te = (_load_json(TUNE_FILE, {}) or {}).get(f"{a}:{(getattr(self, 'device', None) or {}).get('id')}") or {}
            install = te.get("install") or H.load_game(a).get("install") or None
            ctx = ER.context(a, install, None, adapter=str(te.get("engine") or ""), scan_ue="cache")
            res = {"appid": a, "items": ER.lessons_for(a, ctx)}
            self._lessons_ck = (a, time.time(), res)
            return res
        except Exception:  # noqa: BLE001
            return None

    async def lessons_allow(self, appid, var):
        """«Увімкнути для цієї гри»: гравець бере ризик на себе — урок падіння для гри знято (з наступного
        запуску). Впаде знову з цим — урок повернеться."""
        try:
            import engine_rules as ER
            await self._blocking(ER.user_allow, str(appid), str(var), True)
            self._lessons_ck = None
            if var == "ue5_tweak":
                await self.ue5_enable_game(appid)
            decky.logger.info(f"уроки: {appid} — гравець увімкнув «{var}» для гри")
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def ue5_enable_game(self, appid):
        """«Увімкнути для цієї гри»: зняти позначку «падала з UE5 твіком» лише для цієї гри."""
        try:
            import ue_tweaks as UE
            st = _load_json(UE.STATE_FILE, {})
            e = st.get(str(appid))
            if isinstance(e, dict) and e.pop("crashed", None):
                e.pop("crash_dir", None)
                _save_json(UE.STATE_FILE, st)
                decky.logger.info(f"UE5 твік знову дозволено для {appid}")
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    # ---------------- Прибирання (0.93): залишки видалених ігор

    async def cleanup_scan(self, running=None):
        """Сканування залишків (лише читання) у потоці; великі теки дораховуються у фоні (cleanup_state)."""
        import cleanup as CL
        run = str(self.appid or running or "")
        try:
            snap = await self._blocking(CL.scan, run)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"прибирання: сканування {e!r}")
            return {"items": [], "error": str(e)[:300], "pending": 0, "t": time.time()}
        if snap.get("pending"):
            asyncio.get_event_loop().run_in_executor(None, CL.finish_sizes)
        return snap

    async def cleanup_state(self):
        import cleanup as CL
        return CL.snapshot()                          # лише пам'ять — без диска

    async def cleanup_delete(self, ids, running=None):
        """Видалити вибрані пункти останнього сканування; під час гри — ні."""
        import cleanup as CL
        cur = await self._blocking(self._detect_game)
        game = self.appid is not None or cur is not None or bool(running)
        run = str(self.appid or (cur or {}).get("appid") or running or "")
        try:
            r = await self._blocking(CL.delete, [str(i) for i in (ids or [])], run, game, decky.logger.info)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"прибирання: видалення {e!r}")
            return {"ok": False, "freed": 0, "deleted": [], "errors": [str(e)[:300]], "data_appids": []}
        gone = [a for a in r.get("data_appids") or [] if a in self.games]
        for a in gone:
            self.games.pop(a, None)                   # games.json живе в пам'яті плагіна — інакше запис повернеться
        if r.get("data_appids"):
            self._save_games_bg()    # 1.0.2 (рев'ю-2 №6): прибирання писало games.json напряму — актуальний знімок поверх
        decky.logger.info(f"прибирання: видалено {len(r.get('deleted') or [])}, звільнено {r.get('freed', 0)} байт, "
                          f"помилки: {r.get('errors')}")
        return r

    def _mako_active(self):
        """У цій грі працює MAKO: VRR, частоту екрана й подачу кадрів веде він, не AutoFPS."""
        return bool((getattr(self, "cur_info", None) or {}).get("ext_fg"))

    def _run_io(self, fn):
        """Повільні системні виклики (xprop, steamosctl) — в окремому потоці по черзі, щоб меню
        Decky не «підвисало», якщо gamescope / steamos-manager відповідають повільно (після сну)."""
        io = getattr(self, "io", None)
        if io is None:
            return fn()

        def safe():
            try:
                fn()
            except Exception:  # noqa: BLE001
                decky.logger.exception("фонова дія AutoFPS")
        try:
            io.submit(safe)
        except RuntimeError:                    # черга вже закрита (вивантаження) — виконати тут
            safe()

    def _on_loop(self, fn):
        loop = getattr(self, "loop", None)
        if getattr(self, "io", None) is not None and loop:
            try:
                loop.call_soon_threadsafe(fn)
            except RuntimeError:                # цикл подій уже закрито (вивантаження) — відповідь не потрібна
                pass
        else:
            fn()

    def _display_failed(self):
        self.applied_key = None             # запис не вдався — повторити при наступній перевірці
        self.applied_limit = None

    def _write_display(self, limit, refresh, vrr):
        first = getattr(self, "disp_orig", None) is None
        if first:
            self.disp_orig = {}                 # «писали»; сам знімок — першою задачею в потоці io
        self.applied_limit = int(limit)
        self.applied_vrr = (1 if vrr else 0) if vrr is not None and self.device.get("vrr") else None
        dev = dict(self.device)

        def job():
            if first:
                # як було до нас — щоб після гри повернути саме це (і лише якщо ніхто не змінив)
                snap = get_root_atoms("GAMESCOPE_FPS_LIMIT", "GAMESCOPE_VRR_ENABLED") or {}
                self._disp_snap = snap
                self._remember_orig("display", snap)
            if getattr(self, "stopping", False):
                return                              # 1.0: плагін вивантажують — ліміт уже повертають
            if apply_display(dev, limit, refresh, vrr=vrr) is False:
                self._on_loop(self._display_failed)
        self._run_io(job)

    def _apply(self):
        out = self._out_fps()
        d, now = self.device, time.time()
        if getattr(self, "limit_user", None) is not None:
            self.last_apply = now
            return                          # гравець сам поставив ліміт у швидкому меню Steam
        key = (out, self.phase == "probe", self._vrr(), self._mango_cap_value(), self.sfg, self.mult,
               d.get("max_hz"), bool(d.get("vrr")), bool(d.get("tv")), self._mako_active())
        if self._mako_active():
            # MAKO веде VRR і екран; AutoFPS лише обмежує справжні кадри гри: через власний
            # обмежувач MAKO (base_fps_cap — діє одразу) або MangoHud (лише з запуску)
            if key != getattr(self, "applied_key", None):
                self.applied_key, self.applied_t = key, now
                if self._use_mako_cap():
                    self._mako_cap_request(self._real_cap())
                    # страховка MangoHud з запуску (1.0) — вищий ліміт посеред гри впирається в неї
                    start = _mango_file_value()
                    want = self._real_cap()
                    self.limit_note = (f"зараз діє {start} (з запуску гри), {want} — з наступного запуску"
                                       if start and want and want > start and self.phase != "probe" else "")
                else:
                    want = self._mango_cap_value()
                    r = write_mango_limit(want)
                    self.limit_live = r is not None
                    if r is None and self.phase != "probe":
                        now_cap = _mango_file_value()
                        self.limit_note = (f"зараз діє {now_cap or 'без обмеження'} (з запуску гри), "
                                           f"{want or 'без обмеження'} — з наступного запуску")
                        if not getattr(self, "mango_deferred", False):
                            self.mango_deferred = True
                            self._notify("AutoFPS: новий ліміт — з наступного запуску",
                                         f"Зараз діє {now_cap or 'без обмеження'}; {want or 'без обмеження'} "
                                         "застосується, коли перезапустиш гру (зміна ліміту MangoHud посеред гри з MAKO валила гру)")
                    else:
                        self.limit_note = ""
            self.last_apply = now
            return
        if key == getattr(self, "applied_key", None) and now - getattr(self, "applied_t", 0) < 300:
            want = getattr(self, "applied_limit", None)
            self.last_apply = now
            if want is None or getattr(self, "_limit_check_pending", False):
                return
            self._limit_check_pending = True

            def job():
                cur = get_root_atoms("GAMESCOPE_FPS_LIMIT").get("GAMESCOPE_FPS_LIMIT")   # xprop — у потоці io
                self._on_loop(lambda: self._limit_checked(cur, want, key))
            self._run_io(job)
            return
        self._apply_write(key, out, now)

    def _limit_checked(self, cur, want, key):
        """Відповідь xprop про поточний ліміт gamescope: стоїть наше — нічого; змінив гравець у
        швидкому меню Steam — його вибір; змінив хтось інший — повертаємо своє."""
        self._limit_check_pending = False
        now = time.time()
        if key != getattr(self, "applied_key", None) or want != getattr(self, "applied_limit", None) \
                or getattr(self, "limit_user", None) is not None:
            return                          # за цей час усе змінилось — відповідь застаріла
        if cur is None or cur == want:
            return                          # те саме вже стоїть — нічого не пишемо
        seen, self.limit_seen = getattr(self, "limit_seen", None), cur
        # події кнопок Steam ще жодного разу не приходили — запасний спосіб: те саме значення
        # двічі поспіль (Steam сам переписує ліміт рідко й одразу)
        by_key = now - getattr(self, "qam_t", 0) < 90
        fallback = not getattr(self, "keys_ok", False) and seen == cur
        late = self.phase in ("locked", "manual") and now - getattr(self, "game_started", now) > 30 \
            and not self._just_resumed(now)
        if late and not by_key and not getattr(self, "keys_ok", False) and seen != cur:
            self.last_apply = now
            return                          # перевіримо ще раз: те саме значення — це гравець
        if late and (by_key or fallback):
            # гравець щойно відкривав меню Steam — це його ліміт, не перебиваємо до кінця гри
            self.limit_user, self.last_apply = cur, now
            self.message = f"Ліміт {cur or 'вимкнено'} — твій зі швидкого меню Steam; AutoFPS його не чіпає"
            decky.logger.info(f"ліміт {cur} поставив гравець (меню Steam відкривали) — не перебиваю")
            return
        decky.logger.info(f"ліміт gamescope змінено ззовні ({cur} замість {want}) — відновлюю")
        self._apply_write(key, self._out_fps(), now)

    def _apply_write(self, key, out, now):
        self.applied_key, self.applied_t = key, now
        write_mango_limit(self._mango_cap_value())         # посеред гри MangoHud не чіпаємо (None)
        if self._vrr():
            # VRR: частота екрана йде за грою, обмежуємо лише зверху — частотою панелі
            self._write_display(int(self.device["max_hz"]), None, True)
        elif self.device.get("vrr"):
            # фіксований ліміт теж з VRR: 47/90 FPS на 120 Гц без нерівних кадрів
            self._write_display(0 if self.phase == "probe" else out, None, True)
        else:
            limit = 0 if self.phase == "probe" else out
            refresh = best_refresh(self.device, self.device["max_hz"] if self.phase == "probe" else out)
            self._write_display(limit, refresh, None)
        self.last_apply = time.time()

    def _cleanup_leftovers(self):
        try:   # кеш перевірки релізів старого OptiScaler (до 0.87) — ніхто вже не читає (0.92)
            os.remove(os.path.join(CFG_DIR, "optiscaler.json"))
            decky.logger.info("прибрано застарілий optiscaler.json")
        except OSError:
            pass
        try:
            running = self.appid or (self._detect_game() or {}).get("appid")
            gone = H.forget_removed(decky.logger.info, running=str(running or ""))
            if gone:
                self._notify("AutoFPS: прибрано залишки видалених ігор",
                             f"FSR 4 Lite прибрано з {len(gone)} видалених зі Steam ігор: {', '.join(gone)[:80]}")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"залишки видалених ігор: {e!r}")

    async def foreign_leftovers(self):
        """Залишки видалених плагінів HelixSR-Decky / Decky LSFG-VK і бекап файлів HelixSR — для кнопки
        «Прибрати залишки». Нічого не змінює: {"ok", "items": [{"id", "title", "mb", "paths", "note"}]}."""
        try:
            return {"ok": True, "items": await self._blocking(H.foreign_leftovers)}
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"foreign_leftovers: {e!r}")
            return {"ok": False, "items": [], "error": str(e)}

    async def foreign_cleanup(self, ids):
        """Прибрати вибрані гравцем залишки (id з foreign_leftovers): {"ok", "removed": [шляхи], "errors": []}."""
        def run():
            running = self.appid is not None or self._detect_game() is not None
            return H.foreign_cleanup(list(ids or []), decky.logger.info, running)
        try:
            return await self._blocking(run)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"foreign_cleanup: {e!r}")
            return {"ok": False, "removed": [], "errors": [str(e)]}

    def _write_flags(self):
        """Прапорці для обгортки запуску (bash не читає JSON): ~/.config/autofps/no_deck_mode."""
        for name in ("no_deck_mode",):
            path = os.path.join(CFG_DIR, name)
            try:
                if self.settings.get(name, True):
                    os.makedirs(CFG_DIR, exist_ok=True)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("1")
                elif os.path.exists(path):
                    os.remove(path)
            except OSError as e:
                decky.logger.warning(f"прапорці обгортки: {e}")

    def _fg_next(self, appid, mult):
        """Рішення про генерацію кадрів для НАСТУПНОГО запуску (читає обгортка)."""
        path = os.path.join(CFG_DIR, f"fg_{appid}")
        try:
            if mult >= 2:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(str(int(mult)))
            elif os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    def _start_notes(self, now):
        """Що обгортка зробила перед стартом: оновлення гри."""
        notes = []
        upd = _load_json(os.path.join(CACHE_DIR, "game_updated.json"), None)
        seen = getattr(self, "upd_seen", None)
        if seen is None:
            seen = self.upd_seen = set()
        # 0.96.1: записка — про один запуск (PoE2 20.12: наступний запуск за 3 хв знову казав «Гру оновлено»)
        if upd and str(upd.get("appid")) == str(self.appid) and int(upd.get("t", 0)) >= self.game_started - 300 \
                and (str(self.appid), int(upd.get("t", 0))) not in seen:
            seen.add((str(self.appid), int(upd.get("t", 0))))
            self.game_update = upd
            notes.append("Гру оновлено — FSR 4 і твіки перевірено/відновлено"
                         + (", графіку перевірю на цьому запуску" if upd.get("retune") else ""))
        return notes

    # ---------------- живлення: профілі батарея/зарядка, автопідбір TDP

    def _mode(self):
        """Рівень FPS з урахуванням джерела живлення (і телевізора без VRR).
        0.99.5: свій ліміт гри (games.json limit_bat / limit_ac) важливіший за загальний."""
        m, _src = C.limit_mode(self.settings, self._qgame(), bool(getattr(self, "ac", False)))
        if self.settings.get("stable_mode") and m == "vrr":
            m = "auto"                         # рівний ліміт, який гра тримає, — на ньому й економимо
        if self.device.get("tv"):
            if m == "vrr" and not self.device.get("vrr"):
                return "auto"                  # без VRR — рівний дільник частоти телевізора
            ok = self._tv_bases()
            if m.isdigit() and int(m) not in ok:
                # напр. 50 на 120 Гц — нерівно; найближчий нижчий рівний рівень
                # (з генерацією кадрів — щоб і кадри гри, і кадри на екрані ділили частоту)
                return str(max([t for t in ok if t <= int(m)] or [ok[0]]))
        return m

    def _vrr(self):
        return bool(self.device.get("vrr")) and self._mode() == "vrr"

    def _must_cap(self):
        """Телевізор без VRR + генерація кадрів: кадри гри МАЮТЬ бути рівно на ліміті (30 → 60),
        інакше генерація робить ~110 кадрів, а екран відкидає зайві нерівно — ривки.
        Тоді обмежувач MangoHud діє незалежно від налаштування."""
        return bool(self.device.get("tv") and not self.device.get("vrr")
                    and getattr(self, "sfg", 0) >= 2)

    def _tv_bases(self):
        """Телевізор без VRR: рівні FPS гри, за яких картинка рівна. З генерацією кадрів ×m —
        і m×рівень має ділити частоту (120 Гц, ×2: 30→60, 60→120; 40→80 — ривки)."""
        tiers = self.device["tiers"]
        if self.device.get("vrr"):
            return tiers
        hz = int(self.device.get("max_hz") or 60)
        m = getattr(self, "sfg", 1)
        m = m if m and m >= 2 else 1
        return [t for t in tiers if hz % (t * m) == 0] or [tiers[0]]

    def _save_display_vrr(self):
        """Чи є VRR на поточному екрані — обгортка (підбір графіки при запуску) бере ціль так само."""
        v = bool(self.device.get("vrr"))
        if self.settings.get("display_vrr") != v:
            self.settings["display_vrr"] = v
            _save_json(SETTINGS_FILE, self.settings)

    def _tv_apply(self, ext):
        """Підключено/відключено телевізор: профіль екрана для ліміту FPS."""
        base = getattr(self, "device_handheld", None) or self.device
        self.device_handheld = base
        if not ext:
            if self.device.get("tv"):
                self.device = base
                decky.logger.info("екран: профіль консолі")
            self._save_display_vrr()
            return

        def job():                               # 1.0: xprop (до 1,5 с, gamescope може не відповідати) — у потоці io
            a = get_root_atoms("GAMESCOPE_VRR_CAPABLE", "GAMESCOPE_DISPLAY_REFRESH_RATE_FEEDBACK")
            self._on_loop(lambda: self._tv_apply_atoms(base, a))
        self._run_io(job)

    def _tv_apply_atoms(self, base, a):
        if not getattr(self, "hp_ext", None):
            return                               # поки читали атоми, телевізор уже відключили
        hz = a.get("GAMESCOPE_DISPLAY_REFRESH_RATE_FEEDBACK") or 60
        vrr = bool(a.get("GAMESCOPE_VRR_CAPABLE"))
        self.device = tv_profile(base, hz, vrr)
        self._save_display_vrr()
        if self._must_cap() and getattr(self, "appid", None):
            self.mango_cap = True                # телевізор підключили посеред гри з генерацією
            self._apply()
        decky.logger.info(f"екран: телевізор {hz} Гц, VRR {'є' if vrr else 'немає'}, рівні {self.device['tiers']}")
        if not vrr:
            self._notify("AutoFPS: телевізор без VRR",
                         f"{hz} Гц без змінної частоти — FPS тримаю рівним дільником частоти "
                         f"({', '.join(map(str, self.device['tiers']))}), щоб картинка йшла плавно")

    # ---------------- тихий режим (0.91)
    # Скарга: «Легіон шумний навіть з low power». Кривої вентилятора немає (BIOS, без root), тож тиша =
    # менше тепла: нижча сходинка живлення, без турбо CPU, температура APU нижче цілі.
    # quiet — графіку підбираємо на стелі «Продуктивний» без турбо, далі найтихіша сходинка для неї.
    # max_quiet — пріоритети «ціль рівно > найменша потужність > якість»: графіка (спершу вихід 1440×900,
    # потім сходинки якості) ↓ на найтихішій сходинці; лише якщо мінімальна графіка не тримає — живлення
    # на одну сходинку ↑ (без турбо; турбо — лише упор у процесор). Пара «графіка + живлення» — у games.json.
    QUIET_CAP = {"quiet": "performance", "max_quiet": "balanced"}   # стеля (м'яка в max_quiet) — профіль без турбо
    QUIET_CAP_W = {"quiet": 0.85, "max_quiet": 0.65}  # пристрої з TDP у ватах: частка максимуму (≈23 → 15 Вт)
    QUIET_TEMP = {"quiet": 80, "max_quiet": 75}       # ціль APU, °C (захист від перегріву ≥ 90 °C — окремо)
    QUIET_HYST = 4          # охололо — лише нижче цілі на стільки °C
    QUIET_HOT_S = 60        # гарячіше за ціль стільки секунд поспіль у чистій грі — діємо
    QUIET_COOL_S = 120      # охололо стільки — підбору знову можна на сходинку вгору (температурна стеля)
    QUIET_CPU_GPU = 80      # GPU зайнятий менше, а FPS не тримається — упор у процесор (як autotune.GPU_IDLE)
    QUIET_HOT_MAX = 2       # «графіка нижче через температуру» — не більше стількох сходинок на гру (tune.json)

    def _migrate_quiet(self):
        """0.91, разово: «максимально тихо» і для наявних користувачів; графіку — заново на тихому живленні."""
        if self.settings.get("quiet_migrated"):
            return
        # 0.91: «максимально тихо» — і для наявних користувачів (вимкнути: «Режим» → «Головне»)
        self.settings["quiet"] = "max_quiet"
        eco_n, ok = 0, False
        try:
            # графіку підбирали на повній потужності (23 Вт + турбо) — заміри заново, вже на тихому живленні
            tune, n = _load_json(TUNE_FILE, {}), 0
            # пробний економ радника (графіка нижче + профіль заново) скасовуємо: тихий режим сам знайде
            # найменшу потужність, а «результат» економу порівнював би 15 Вт тихого режиму з 23 Вт до нього.
            # games.json — напряму з файла: self.games ще не завантажено
            games = _load_json(GAMES_FILE, {})
            for a, g in games.items():
                eco = g.get("eco") if isinstance(g, dict) else None
                if not isinstance(eco, dict) or eco.get("state") != "trial":
                    continue
                g.pop("eco", None)
                g.setdefault("tdp", {}).update(eco.get("from_tdp") or {})
                frm = int(eco.get("from_level") or 0)
                for k, e in tune.items():
                    if k.startswith(f"{a}:") and isinstance(e, dict):
                        e["level"] = frm
                        e.pop("eco_min", None)
                eco_n += 1
            if eco_n:
                _save_json(GAMES_FILE, games)
            for e in tune.values():
                if not isinstance(e, dict):
                    continue
                if e.get("track") == "lowres":
                    e.pop("track", None)     # ≈HD обирали на повній потужності; у тихому режимі — 1440×900
                if e.get("applied_level") is not None and not e.get("ineffective") \
                        and not e.get("disabled") and not e.get("user_override"):
                    for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "last", "unreachable",
                              "native_result", "quiet_fail"):
                        e.pop(k, None)
                    n += 1
            if tune:
                _save_json(TUNE_FILE, tune)
            ok = True
        except Exception as e:  # noqa: BLE001
            n = f"помилка {e!r}"
        if ok:
            # 1.0: прапорець — лише після успіху (до 1.0 ставився до міграції: збій — і вона не повторювалась)
            self.settings["quiet_migrated"] = True
        _save_json(SETTINGS_FILE, self.settings)
        decky.logger.info(f"тихий режим: максимально тихо (міграція 0.91), графіку заново заміряю: {n}, "
                          f"пробний економ скасовано: {eco_n}")

    def _migrate_light_revert(self):
        """0.99.3: «стабільність легких ігор» і автоматичне вимкнення генерації кадрів (0.99.0–0.99.1) скасовано —
        вони тримали живлення «Продуктивний + турбо + GPU 1500 МГц» поверх тихого режиму (гучно) і не допомогли.
        Прибрати збережені рівні й прапорці, щоб ігри знову йшли як до них. Ідемпотентно."""
        try:
            n = 0
            games = getattr(self, "games", None)
            if not isinstance(games, dict):
                games = _load_json(GAMES_FILE, {}) or {}
                if not isinstance(games, dict):
                    games = {}
            for v in games.values():
                if not isinstance(v, dict):
                    continue
                for f in ("stable", "fg_auto"):
                    if f in v:
                        v.pop(f)
                        n += 1
                m = v.get("marks")
                if isinstance(m, dict):
                    for k in [k for k in m if str(k).startswith(("stable", "fg_auto"))]:
                        m.pop(k)
                        n += 1
            if n:
                if games is getattr(self, "games", None):
                    self._save_games()            # 1.0.2: єдиний запис games.json з ревізією
                else:
                    _save_json(GAMES_FILE, games)
            for fn in glob.glob(os.path.join(CFG_DIR, "fg_off_*")):
                try:
                    os.remove(fn)
                    n += 1
                except OSError:
                    pass
            if n:
                decky.logger.info(f"скасовано «стабільність легких ігор» / авто-вимкнення генерації: прибрано {n} записів")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"міграція 0.99.3: {e!r}")

    def _migrate_hang(self):
        """0.95, разово: уроки з обірваних сесій (abnormal_end) для ігор, що впирались у ліміт відеопам'яті, —
        хибні (R&C 19.12: зависала через GTT, а урок писався проти MAKO / FSR 4). Прибрати ці падіння і
        підозри, поставлені лише ними."""
        if self.settings.get("hang_v095"):
            return
        try:
            import engine_rules as ER
            tune = _load_json(TUNE_FILE, {}) or {}
            marked = {str(k).split(":")[0] for k, e in tune.items() if isinstance(e, dict) and e.get("gtt_hit")}
            marked |= {str(a) for a, ts in self._gtt_hits().items() if ts}
            with C.json_lock(ER.lessons_file()):
                fixed = self._migrate_hang_lessons(ER, marked)
            decky.logger.info(f"уроки: обірвані сесії ігор з відеопам'яттю біля ліміту прибрано (0.95): {fixed or '—'}")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"міграція уроків 0.95: {e!r}")
            return
        self.settings["hang_v095"] = True
        _save_json(SETTINGS_FILE, self.settings)

    @staticmethod
    def _migrate_hang_lessons(ER, marked):
        d = ER._lessons()
        fixed = []
        for a, g in (d.get("games") or {}).items():
            if str(a) not in marked or not isinstance(g, dict):
                continue
            crash = g.get("crash") or []
            keep = [c for c in crash if not (isinstance(c, dict) and list(c.get("sig") or []) == ["abnormal_end"])]
            off = g.get("off") or {}
            weak = [v for v, o in off.items() if isinstance(o, dict) and o.get("state") == "suspect"
                    and (list(o.get("sig") or []) == ["abnormal_end"]
                         or str(o.get("why") or "").endswith("(abnormal_end)"))]
            if len(keep) == len(crash) and not weak:
                continue
            g["crash"] = keep
            for v in weak:
                off.pop(v, None)
            if weak:
                g["retest"] = [v for v in (g.get("retest") or []) if v not in weak]
            fixed.append(f"{a}: −{len(crash) - len(keep)} падінь" + (f", знято {weak}" if weak else ""))
        if fixed:
            C.save_json(ER.lessons_file(), d)
        return fixed

    def _quiet_reset_tune(self):
        """Тихий режим змінено (у потоці io): позначки «не тягне на тихому живленні» (quiet_fail, quiet_hot)
        стосувались іншої стелі — геть; converged — щоб графіку перевірити під нову стелю.
        1.0.2: замок tune.json зайнятий — повтор пізніше (без замка не пишемо)."""
        try:
            self._quiet_reset_tune_now()
        except C.LockTimeout as e:
            self._retry_locked(self._quiet_reset_tune_now, "тихий режим: скинути заміри", e)

    def _quiet_reset_tune_now(self):
        with _tune_lock():
            tune = _load_json(TUNE_FILE, {})
            n = 0
            for e in tune.values():
                if isinstance(e, dict) and any(k in e for k in ("quiet_fail", "quiet_hot", "converged")):
                    for k in ("quiet_fail", "quiet_hot", "converged"):
                        e.pop(k, None)
                    n += 1
            if n:
                _save_json(TUNE_FILE, tune)
        decky.logger.info(f"тихий режим змінено: графіку перевірю заново ({n} ігор)")

    def _quiet(self):
        """Тихий режим для поточної гри: off | quiet | max_quiet (вимкнено для гри — off)."""
        a = getattr(self, "appid", None)
        g = (getattr(self, "games", None) or {}).get(str(a)) if a else None
        s = getattr(self, "settings", {})
        hold = getattr(self, "quiet_hold", None)
        if hold is not None:
            s = dict(s, quiet=hold)              # 0.96.1: перемикач ще в дебаунсі — гра на попередньому режимі
        return C.quiet_for(s, g)

    def _qgame(self):
        a = getattr(self, "appid", None)
        g = (getattr(self, "games", None) or {}).get(str(a)) if a else None
        return g if isinstance(g, dict) else {}

    def _quiet_cap_index(self, q):
        """Найвища сходинка стелі без турбо (у max_quiet — м'якої)."""
        levels = list(getattr(self.pw, "levels", []) or [])
        if not levels:
            return 0
        if "watts" in levels[0]:
            lim = max(lv["watts"] for lv in levels) * self.QUIET_CAP_W[q]
            return max([i for i, lv in enumerate(levels) if lv["watts"] <= lim] or [0])
        order = {p: i for i, p in enumerate(P.PROFILE_ORDER)}
        want = order[self.QUIET_CAP[q]]
        return max([i for i, lv in enumerate(levels)
                    if not lv.get("boost") and order.get(lv.get("profile"), 99) <= want] or [0])

    def _quiet_pair_idx(self):
        """max_quiet: сходинка живлення із запам'ятованої пари «графіка + живлення» цієї гри (або None)."""
        pr = self._qgame().get("quiet_pair")
        if not isinstance(pr, dict) or pr.get("dev") != (getattr(self, "device", None) or {}).get("id"):
            return None
        try:
            return self.pw.index_of(pr.get("pw"))
        except Exception:  # noqa: BLE001
            return None

    def _quiet_set_pair(self, i, probe=False):
        """Запам'ятати пару: сходинка живлення i + сходинка графіки цього запуску (без запису на диск).
        probe=True — пара підбору графіки («Збалансований без турбо»): наступний запуск від батареї пробує
        спуститись нижче (легка гра — до «Тихий»). Будь-яка інша пара — вже перевірена, probe знято."""
        if i is None or not getattr(self, "appid", None):
            return
        g = self.games.setdefault(str(self.appid), {})
        g["quiet_pair"] = {"pw": self.pw.key(i), "lvl": getattr(self, "tune_level", None),
                           "res": "x".join(map(str, C.QUIET_RES)) if getattr(self, "quiet_res_on", False) else None,
                           "dev": self.device.get("id")}
        if probe:
            g["quiet_pair"]["probe"] = True
        if self.pw.levels[i].get("boost"):
            g["quiet_turbo"] = self.quiet_turbo = True
            g["quiet_turbo_cond"] = self._quiet_turbo_key()      # 1.0.5: дозвіл — за умовами

    def _quiet_allowed(self, ceil=True):
        """Дозволені сходинки (за зростанням). Без тихого режиму — усі. Стеля — без турбо: quiet —
        «Продуктивний», max_quiet — «Збалансований» або вище, якщо пара гри вища (мінімальна графіка там
        не тримала). Турбо — лише коли гра впирається в процесор. ceil — з температурною стелею сесії."""
        levels = list(getattr(self.pw, "levels", []) or [])
        q = self._quiet()
        if q == "off" or not levels:
            return list(range(len(levels)))
        cap = self._quiet_cap_index(q)
        if q == "max_quiet":
            pi = self._quiet_pair_idx()
            if pi is not None:
                cap = max([cap] + [i for i, lv in enumerate(levels) if i <= pi and not lv.get("boost")])
        order = {p: i for i, p in enumerate(P.PROFILE_ORDER)}
        cap_rank = order.get(levels[cap].get("profile"), 99)
        turbo = getattr(self, "quiet_turbo", False)
        out = [i for i, lv in enumerate(levels)
               if (i <= cap and not lv.get("boost"))
               or (turbo and lv.get("boost") and order.get(lv.get("profile"), 99) <= cap_rank)]
        out = out or [0]
        qc = getattr(self, "quiet_ceil", None) if ceil else None
        if qc is not None:
            out = [i for i in out if i <= qc] or out[:1]
        return out

    def _tdp_top(self):
        """Найпотужніша дозволена сходинка: повна потужність або стеля тихого режиму."""
        return max(self._quiet_allowed() or [0])

    def _tdp_up(self, i):
        return min([j for j in self._quiet_allowed() if j > i], default=None)

    def _tdp_down(self, i):
        return max([j for j in self._quiet_allowed() if j < i], default=None)

    def _tdp_clamp(self, i):
        """Сходинка в межах тихого режиму: збережене p:performance:b стелю не обходить."""
        ok = self._quiet_allowed() or [0]
        return i if i in ok else max([j for j in ok if j <= i], default=min(ok))

    def _quiet_hold_level(self):
        """Сходинка для стану «max» (підбір графіки, MAKO з базою < 40, замір без ліміту): quiet — стеля;
        max_quiet — пара гри, а без неї — стеля «Збалансований без турбо» (≈15 Вт, вимога користувача): підбір на
        8 Вт визнавав би майже кожну 3D-гру вимогливою (900p, низька графіка). Тихіше за 15 Вт гра може піти
        пізніше звичайним спуском живлення, якщо тримає ціль із запасом."""
        if self._quiet() == "max_quiet":
            pi = self._quiet_pair_idx()
            if pi is not None:
                return self._tdp_clamp(pi)
        return self._tdp_top()

    def _quiet_next_power(self, i, gpu=None):
        """max_quiet: сходинка вгору, коли мінімальна графіка не тримає ціль: наступна без турбо; з турбо —
        лише якщо гра впирається в процесор (тоді турбо дешевше за вищий профіль)."""
        if i is None:
            return None
        levels = list(getattr(self.pw, "levels", []) or [])
        cpu = self._cpu_bound(gpu) and getattr(self.pw, "boost_ok", True)
        c = [j for j, lv in enumerate(levels) if j > i and (not lv.get("boost") or cpu)]
        return min(c) if c else None

    def _quiet_capped(self):
        """Тихий режим справді щось обмежує (стеля нижча за повну потужність)."""
        return self._quiet() != "off" and self._tdp_top() < len(getattr(self.pw, "levels", []) or []) - 1

    def _cpu_bound(self, gpu=None):
        """Гра впирається в процесор: за підбором графіки (bound) або GPU зараз не завантажений."""
        b = getattr(self, "game_bound", None)
        return b == "cpu" or (gpu is not None and gpu < self.QUIET_CPU_GPU and b != "gpu")

    def _quiet_can_lower(self):
        """Чи є ще куди знижувати графіку: вихід 1440×900 або сходинка автопідбору."""
        return bool(getattr(self, "quiet_gfx_can", False)) or self._quiet_res_ok()

    def _quiet_res_ok(self):
        """Вимогливій грі ще можна вихід 1440×900: тихий режим, екран консолі вище 900p (не ТВ),
        гравець не вибрав власну роздільність (і не повернув рідну замість нашої 1440×900 — quiet_res_off),
        і 1440×900 ще не стоїть."""
        if self._quiet() == "off" or (getattr(self, "device", None) or {}).get("tv") \
                or getattr(self, "manual_res", False):
            return False
        if int(((self.device.get("res") or [0, 0])[1]) or 0) <= C.QUIET_RES[1]:
            return False
        g = self._qgame()
        return not g.get("quiet_res") and not g.get("quiet_res_off")

    def _quiet_res_active(self):
        """1440×900 цієї гри діє: запуск на екрані консолі, тихий режим для гри увімкнено, і Steam справді
        запускає її в 1440×900 (інтерфейс повідомив — quiet_res_applied; своя роздільність гравця в Steam — ні)."""
        g = self._qgame()
        return bool(self._quiet() != "off" and not self.device.get("tv") and not getattr(self, "manual_res", False)
                    and g.get("quiet_res") and not g.get("quiet_res_off")
                    and str(getattr(self, "appid", "")) in (getattr(self, "quiet_steam", None) or set()))

    QRES_FIRST_S = 20      # перевірка фактичної роздільності: через ~20 с після старту гри…
    QRES_EVERY_S = 240     # …і далі раз на 4 хв (гра могла змінити роздільність у меню)

    def _qres_tick(self, now):
        """0.95: чи 1440×900 справді діє. Steam може мати override «1440x900», а гра виводить рідну 1920×1200
        (R&C: OptiScaler.log «Render Resolution: 960x600, Display Resolution 1920x1200»). Читаємо останній такий
        рядок журналу OptiScaler цієї сесії — у потоці io."""
        if not getattr(self, "appid", None) or getattr(self, "qres_busy", False) or self.device.get("tv"):
            return
        if now - self.game_started < self.QRES_FIRST_S:
            return
        last = getattr(self, "qres_t", 0.0)
        if last and now - last < self.QRES_EVERY_S:
            return
        self.qres_t, self.qres_busy = now, True
        appid, started, key = str(self.appid), float(self.game_started), self._tune_key()

        def job():
            r = None
            try:
                inst = (_load_json(TUNE_FILE, {}).get(key) or {}).get("install") or ""
                r = H.opti_res(appid, started - 5, (inst,))
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"роздільність з OptiScaler.log: {e!r}")
            self._on_loop(lambda: self._qres_done(appid, started, r))
        self._run_io(job)

    def _qres_done(self, appid, started, r):
        """Результат перевірки: quiet_res_verified True / False / None (без OptiScaler — нічого не стверджуємо)."""
        self.qres_busy = False
        if str(getattr(self, "appid", "")) != appid or float(self.game_started) != float(started):
            return                                   # гра вже інша
        if not r:
            self.qres, self.quiet_res_verified = None, None
            return
        want = "x".join(map(str, C.QUIET_RES)) if self._quiet_res_active() else None
        # 0.96.1: «1440x904» — це 1440×900 (гра вирівнює розмір), не «Steam ще не застосував»
        # 1440x810 — 16:9 гри, вписаний у 1440×900 зі смугами: роздільність діє
        ok = None if want is None else C.res_fits(r["display"], want)
        prev = (getattr(self, "qres", None) or {}).get("verified")
        self.qres = {"display": r["display"], "render": r["render"], "verified": ok, "want": want}
        self.quiet_res_verified = ok
        if ok is None:
            return
        g = self.games.setdefault(appid, {})
        old = g.get("quiet_res_check") or {}
        g["quiet_res_check"] = {"ok": ok, "display": r["display"], "render": r["render"], "t": int(time.time())}
        if old.get("ok") != ok or old.get("display") != r["display"]:
            self._save_games()
        self.quiet_res_on = ok                       # підбір графіки й пара — за фактичною роздільністю
        if ok is False and prev is not False:
            decky.logger.warning(f"тихий режим: 1440×900 не діє — гра виводить {r['display']} "
                                 f"(рендер {r['render']}); Steam ще не застосував роздільність")
        elif ok and prev is not True:
            decky.logger.info(f"тихий режим: 1440×900 діє (рендер {r['render']})")

    def _quiet_set_res(self, on, why, toast=True):
        """Вимоглива гра: вихід 1440×900 з наступного запуску (або назад рідна). Роздільність Steam ставить
        інтерфейс (SetAppResolutionOverride, подія autofps_quiet_res), збережену в грі — res_fix.py."""
        g = self.games.setdefault(str(self.appid), {})
        r = "x".join(map(str, C.QUIET_RES))
        if on:
            if g.get("quiet_res") == r:
                return False
            g["quiet_res"] = r
        elif g.pop("quiet_res", None) is None:
            return False
        self._save_games()
        self._emit("autofps_quiet_res")
        decky.logger.info(f"тихий режим: {why} — " + (f"вихід гри {r} з наступного запуску" if on
                                                      else "рідна роздільність з наступного запуску"))
        if on and toast:                         # toast=False — тост у викликача (один, а не два)
            self._fg_advise("quiet_res", "AutoFPS: тихий режим — 1440×900",
                            f"Гра вимоглива: з наступного запуску вихід {r.replace('x', '×')} (екран масштабує) — "
                            "тихіше й без «мила». Перезапусти гру")
        return True

    def _quiet_watts(self, i=None):
        """Скільки Вт дає сходинка (для поради): справжній ліміт профілю, якщо вже відомий."""
        if i is None:
            i = self.tdp_cur if getattr(self, "tdp_cur", None) is not None else self._tdp_top()
        try:
            lv = self.pw.levels[i]
        except (AttributeError, IndexError, TypeError):
            return "тихому живленні"
        if "watts" in lv:
            return f"{lv['watts']} Вт"
        w = (getattr(P.PowerCtl, "spl", {}) or {}).get(lv.get("profile"))
        if w:
            return f"{w} Вт"
        m = re.search(r"≈(\d+) Вт", P.PROFILE_LABEL.get(lv.get("profile"), ""))
        return f"≈{m.group(1)} Вт" if m else "тихому живленні"

    def _quiet_advice_text(self, fps=None):
        return (f"Тихий режим: гра не тримає {fps or getattr(self, 'base', 0)} FPS на {self._quiet_watts()} навіть "
                "з мінімальною графікою — знизь ліміт FPS (напр. 30 + MAKO) або вимкни тихий режим для гри")

    def _quiet_cooled(self, now):
        cs = getattr(self, "qt_cool_since", 0.0)
        return bool(cs) and now - cs >= self.QUIET_COOL_S

    QUIET_LIVE_S = 120   # 0.95: зміни «з наступного запуску» від тихого режиму — лише після 2 хв чистої гри

    def _live_s(self):
        """Секунди чистої гри цієї сесії (після розігріву; без завантажень, меню й завмерлих ділянок)."""
        return max(float(getattr(self, "live_sm_s", 0.0) or 0.0), float(getattr(self, "live_tm_s", 0.0) or 0.0))

    def _quiet_next_ok(self):
        """Тихий режим може змінити щось «з наступного запуску» (1440×900, сходинка графіки): гра не зависла,
        ≥ 2 хв чистої гри і в цьому запуску такої зміни ще не було — одна зміна за запуск, щоб уроки й ефект
        відносились до конкретної зміни (R&C 19.12: за хвилину і 900p, і «знижую до 7/8» — на завмерлих кадрах)."""
        return not getattr(self, "hung", False) and self._live_s() >= self.QUIET_LIVE_S \
            and getattr(self, "quiet_next", None) is None \
            and (getattr(self, "arb", None) or {}).get("kind") != "limit"

    def _quiet_mark(self, kind, detail):
        """Тихий режим, а гра на тихому живленні не тримає ціль (kind="fps") або APU довго гарячіший за
        ціль (kind="hot"): графіка нижче з наступного запуску — спершу вихід 1440×900, далі сходинка
        автопідбору (tune.json → quiet_fail). Нижче нікуди — одноразова порада. Раз за сесію на kind."""
        done = getattr(self, "quiet_marked", None)
        if done is None:
            done = self.quiet_marked = set()
        if kind in done or not getattr(self, "appid", None):
            return
        if not self._quiet_next_ok():
            return                                   # замало чистої гри / зависла / зміна вже є — пізніше
        done.add(kind)
        if self._quiet_res_ok():
            if self._quiet_set_res(True, detail):    # 1440×900 — перший крок «графіки нижче»
                self.quiet_next = "res"
                self._arb_claim("res", f"тихий режим: {detail}")
            return
        self.quiet_next = "gfx"
        self._arb_claim("gfx", f"тихий режим: {detail}")
        if getattr(self, "tuning", False):
            # підбір графіки іде: позначку допише сам замір (_record_tune) — без гонки за tune.json
            self.quiet_tune_mark = kind
            decky.logger.info(f"тихий режим: {detail} — сходинку графіки позначу в замірі")
            return
        appid, autotune, tv = str(self.appid), bool(self.settings.get("autotune")), bool(self.device.get("tv"))

        def job():                                   # tune.json — у потоці io
            e = self._tune_entry(appid) or {}
            steps, lvl = int(e.get("steps") or 0), int(e.get("level", 0) or 0)
            # «гаряче» залежить від погоди й чохла, а не лише від гри — не більше QUIET_HOT_MAX сходинок на гру
            hot_full = kind == "hot" and int(e.get("quiet_hot") or 0) >= self.QUIET_HOT_MAX
            can = bool(autotune and steps and e.get("applied_level") is not None and not tv
                       and not e.get("ineffective") and not e.get("disabled") and not e.get("user_override")
                       and lvl < steps - 1 and not hot_full)

            def fn(x):
                x["quiet_fail"] = sorted(set(int(v) for v in x.get("quiet_fail", [])) | {lvl})
                x.pop("converged", None)
                if kind == "hot":
                    x["quiet_hot"] = int(x.get("quiet_hot") or 0) + 1
            low = bool(can and self._modify_tune(appid, fn))
            self._on_loop(lambda: self._quiet_mark_done(kind, detail, lvl, low, hot_full))
        self._run_io(job)

    def _quiet_mark_done(self, kind, detail, lvl, lowered, hot_full=False):
        if not lowered and getattr(self, "quiet_next", None) == "gfx":
            self.quiet_next = None                   # знижувати не було куди — зміни з наступного запуску немає
            self._arb_release("gfx")
        if lowered:
            decky.logger.info(f"тихий режим: {detail} — графіка на сходинку нижче з наступного запуску "
                              f"(зараз {lvl + 1})")
            self._fg_advise("quiet_lower", "AutoFPS: тихий режим — графіка нижче",
                            ("APU гріється вище цілі тихого режиму" if kind == "hot" else
                             f"На {self._quiet_watts()} гра не тримає {self.base} FPS") +
                            ". З наступного запуску графіка на сходинку нижча — перезапусти гру")
        elif kind == "fps":
            decky.logger.info(f"тихий режим: {detail} — графіку знижувати нікуди, порада")
            self._fg_advise("quiet_short", "AutoFPS: тихий режим", self._quiet_advice_text())
        elif hot_full:
            decky.logger.info(f"тихий режим: {detail} — через температуру графіку вже знижено "
                              f"{self.QUIET_HOT_MAX} рази, більше не знижую")
        else:
            decky.logger.info(f"тихий режим: {detail} — графіку знижувати нікуди")

    def _quiet_tune_tick(self, value):
        """Підбір графіки в тихому режимі (≥ 1 хв чистої гри): замір на тихому живленні не дотягує до цілі —
        вихід 1440×900 / графіка ↓ / (max_quiet, мінімальна графіка не потягне) живлення на сходинку ↑.
        True — діяли (прогноз автопідбору цього разу не потрібен)."""
        q = self._quiet()
        if q == "off" or not self.tuning or self.tm_saved_n < self.TM_FORECAST_WINDOWS or self.device.get("tv"):
            return False
        if getattr(self, "hung", False) or self._live_s() < self.QUIET_LIVE_S:
            return False                             # 0.95: ≥ 2 хв чистої (не завмерлої) гри

        import autotune as AT
        entry = self._tune_entry() or {}
        steps = int(entry.get("steps") or 0)
        if not steps:
            return False
        lvl = int(entry.get("applied_level", entry.get("level", 0)) or 0)
        target = C.quality_target(self.settings, self.device, self._qgame())
        # плавність — лише на поточній сходинці живлення (після _quiet_power_up — заново)
        since = max(getattr(self, "game_started", 0.0), getattr(self, "sm_power_t", 0.0))
        st = self._smooth(since, span=self.SM_KEEP_S)
        sm_t = self._smooth_target(target)                  # 1.0.4: плавність — відносно фактичного ліміту
        rough = C.smooth_verdict(st, sm_t, strict=self._fg_strict(target), min_secs=self.SM_TUNE_MIN_S,
                                 mako=self._mako2()) == "bad" \
            and not self._rough_excuse(st, sm_t, value)        # 0.96.1: ривки від пам'яті — не «графіка нижче»
        tg = getattr(self, "tm_gpu", [])
        gpu = percentile(tg, 0.5) if len(tg) >= 3 else None
        nxt = self._quiet_next_power(self.tdp_cur, gpu) \
            if q == "max_quiet" and self.tdp_state == "max" and not getattr(self, "hot", False) else None
        cond = self._tune_cond(entry)
        hist = [h for h in entry.get("history", []) if isinstance(h, dict) and AT.cond_ok(h, cond)]
        plan = AT.quiet_plan(value, target, lvl, steps, hist, native=not getattr(self, "quiet_res_on", False),
                             res_ok=self._quiet_res_ok(), can_up=nxt is not None, rough=rough,
                             step=entry.get("eng_gain"))
        done = getattr(self, "quiet_plans", None)
        if done is None:
            done = self.quiet_plans = set()
        key = (plan, self.tdp_cur)
        if plan in ("ok", "lower_gfx") or key in done:
            return False
        if plan == "res900" and (getattr(self, "quiet_next", None) is not None
                                 or getattr(self, "arb", None) is not None):
            return False                             # зміна з наступного запуску вже є — одна за запуск
        done.add(key)
        why = f"≈{value:.0f} FPS при цілі {target} на {self._tdp_label()}"
        if plan == "res900":
            if self._quiet_set_res(True, f"вимоглива гра ({why})"):
                self.quiet_next = "res"
                self._arb_claim("res", f"тихий режим, підбір графіки: {why}")
        elif plan == "power_up":
            self._quiet_power_up(nxt, why)
        else:
            decky.logger.info(f"тихий режим: {why} — навіть мінімальна графіка не тримає, вище нікуди")
            self._fg_advise("quiet_short", "AutoFPS: тихий режим", self._quiet_advice_text(target))
        return True

    def _quiet_power_up(self, nxt, why):
        """max_quiet: мінімальна графіка на цій сходинці не тримає ціль — живлення на сходинку вгору, пара
        оновлюється, графіку підбираємо під нову сходинку заново. 1440×900 лишається: її поставили, бо гра
        вимоглива, — прибрати її тут означало б коливання «900p → рідна → знову 900p» між запусками."""
        old = self._tdp_label()
        self._quiet_set_pair(nxt)

        def fn(x):
            for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "quiet_fail", "converged", "last", "unreachable",
                      "native_result"):
                x.pop(k, None)
        # tune.json у цьому ж підборі пише й _record_tune — у тій самій нитці, без гонки
        self._modify_tune(self.appid, fn)
        self.tm_windows, self.tm_saved_n, self.tm_pending, self.tm_gpu = [], 0, None, []
        self._tdp_set(nxt, "(тихий режим: мінімальна графіка не тримає ціль — сходинка вище)")
        self._save_games()
        decky.logger.info(f"тихий режим: {why} — {old} → {self._tdp_label()}, графіку підберу під неї")
        self._notify("AutoFPS: тихий режим",
                     f"На «{old}» навіть мінімальна графіка не тримає ціль — живлення «{self._tdp_label()}». "
                     "Графіку підберу під нього й запам'ятаю для гри")

    def _quiet_temp_tick(self, now, t):
        """Тихий режим: APU гарячіший за ціль (75 / 80 °C) ≥ 60 с поспіль у чистій грі — сходинка живлення
        нижче (і температурна стеля до охолодження), якщо FPS і плавність тримаються з запасом; інакше графіка
        нижче з наступного запуску (не просідання FPS посеред гри). Гістерезис 4 °C. Перегрів — окремо."""
        q = self._quiet()
        if q == "off" or t is None or not getattr(self, "appid", None) or getattr(self, "power_user", False):
            self.qt_hot_since = self.qt_cool_since = 0.0
            return
        lim = self.QUIET_TEMP[q]
        if t <= lim - self.QUIET_HYST:
            self.qt_hot_since = 0.0
            self.qt_cool_since = getattr(self, "qt_cool_since", 0.0) or now
            return
        if t > lim:
            self.qt_cool_since = 0.0
        clean = self.phase in ("locked", "manual") and getattr(self, "limit_user", None) is None
        ok, med, _gpu = self._perf_window(now) if clean else (False, None, None)
        if t <= lim or not ok:
            self.qt_hot_since = 0.0                  # у межах цілі, або меню / завантаження — не рахуємо
            return
        self.qt_hot_since = getattr(self, "qt_hot_since", 0.0) or now
        if now - self.qt_hot_since < self.QUIET_HOT_S:
            return
        self.qt_hot_since = now                      # наступний крок — не раніше ніж за 60 с
        why = f"APU {t} °C вище цілі {lim} °C"
        if self.tdp_state == "off" or self.tdp_cur is None or getattr(self, "tuning", False):
            self._quiet_mark("hot", why)             # живленням не керуємо / іде замір графіки
            return
        sv = self._smooth_power()
        holds = sv == "good" and getattr(self, "tdp_bad", 0) == 0 and med is not None and \
            (self._vrr() or med >= self.base * 0.97)
        nxt = self._tdp_down(self.tdp_cur)
        if holds and nxt is not None:
            self.quiet_ceil = nxt
            self._tdp_set(nxt, f"(тихий режим: {why})")
            return
        self._quiet_mark("hot", why)

    def _quiet_hold_only(self):
        """Тихий режим, а живленням AutoFPS не керує (VRR, зарядка, «Повна»): профіль гравця лишаємо, якщо
        він не вищий за стелю; вищий (чи з турбо) — ставимо стелю до кінця гри, після гри — як було."""
        if getattr(self, "_quiet_hold_pending", False):
            return
        self._quiet_hold_pending = True
        appid, gen = self.appid, getattr(self, "_tdp_gen", 0)

        def job():
            idx = self._tdp_current_index()          # steamosctl — у потоці io

            def back():
                self._quiet_hold_pending = False
                if self.appid != appid or getattr(self, "_tdp_gen", 0) != gen or self.tdp_state != "off" \
                        or getattr(self, "power_user", False) or self._quiet() == "off" \
                        or self._tdp_wanted() != "off":
                    return
                if idx is None or idx in self._quiet_allowed():
                    return                           # профіль гравця і так тихий (або невідомий) — не чіпаємо
                tgt = self._tdp_clamp(idx)
                if tgt >= idx:
                    return                           # стеля лише знижує, ніколи не піднімає гравця
                self.tdp_state = "max"               # тримаємо стелю; профіль змінить гравець — його вибір
                self._tdp_set(tgt, "(тихий режим: стеля замість профілю гравця)")
            self._on_loop(back)
        self._run_io(job)

    def _tdp_wanted(self):
        """off — не керуємо; max — найпотужніша дозволена сходинка (повна або стеля тихого режиму);
        auto — шукаємо найтихішу сходинку, що тримає FPS.
        0.90: з MAKO при базі < 40 (без VRR) замість тихішої сходинки — max: базу тримаємо ідеально рівно
        (0.91: у тихому режимі max = стеля, рівність бази — графікою або порадою)."""
        want = self._tdp_wanted_raw()
        if want == "auto" and self._fg_strict():
            return "max"
        return want

    def _tdp_wanted_raw(self):
        if not self.pw.available:
            return "off"
        a = self.settings.get("auto_tdp", "off")
        if self.settings.get("stable_mode") and not self._vrr():
            return "auto"                        # найдешевша сходинка, що тримає ліміт (батарея й зарядка)
        if a == "off":
            return "off"
        if self._vrr():
            # VRR без ліміту: тихіша сходинка — мінус кадри; лише за опцією і лише від батареї
            return "auto" if self.settings.get("vrr_eco") and not self.ac else "off"
        if a == "always":
            return "auto"
        # «лише від батареї»: на зарядці профіль не чіпаємо (вибір гравця / Steam)
        return "off" if self.ac else "auto"

    # ---------------- статистика сесії, справжні вати

    BAT_CACHE_S = 2.0

    def _battery_now(self):
        """1.0: (вати, Вт·год, розряджається?, відсотки) батареї — з кешу, який оновлює фоновий потік (sysfs батареї
        може «висіти» на EC — не в циклі подій). Без циклу подій (тести) — читає одразу."""
        c = getattr(self, "_bat_cache", None)
        now = time.monotonic()
        loop = getattr(self, "loop", None)
        if loop is None:
            pw = P.battery_power()
            c = self._bat_cache = (now, pw[0], pw[1], pw[2], P.battery_percent())
        elif (c is None or now - c[0] > self.BAT_CACHE_S) and not getattr(self, "_bat_busy", False):
            self._bat_busy = True

            def job():
                try:
                    pw = P.battery_power()
                    self._bat_cache = (time.monotonic(), pw[0], pw[1], pw[2], P.battery_percent())
                finally:
                    self._bat_busy = False
            try:
                loop.run_in_executor(None, job)
            except RuntimeError:
                self._bat_busy = False
        c = c or (0.0, None, None, False, None)
        return c[1], c[2], c[3], c[4]

    def _sess_record(self, ws):
        # на зарядці power_now батареї — не споживання системи (зарядка / недобір від блока): ват не пишемо
        w, dis = (None, False) if getattr(self, "ac", False) else self._battery_now()[::2]
        self.sess_win = (getattr(self, "sess_win", []) + [(ws["avg"], ws["p5"], w if dis else None)])[-720:]

    SPL_GPU_MIN = 90       # підпис сходинки «(N Вт)»: вати APU лише під повним навантаженням GPU
    SPL_MIN_N = 12         # …щонайменше стільки зразків (≈ 2,5 хв), далі медіана

    def _apu_watts(self):
        """Потужність APU (hwmon amdgpu power1_average) — вже прочитана _thermal_tick (≤ 5 с тому), інакше
        energy.soc_power(). Лише APU: не залежить від екрана, Wi-Fi і зарядки, на відміну від батареї."""
        t = getattr(self, "telemetry", None) or {}
        if t.get("watts") and time.time() - float(getattr(self, "thermal_t", 0) or 0) <= 10:
            return float(t["watts"])
        return EN.soc_power()

    def _tdp_apu_key(self):
        """Ключ замірів ват APU: без зарядка/батарея — APU споживає однаково, заміри з зарядки теж годяться."""
        return (self.tdp_key or "").replace(":ac:", ":bat:")

    def _tdp_watts_record(self):
        """Скільки споживає APU на цій сходинці — для вибору найдешевшої (0.95: за потужністю APU, і на
        зарядці теж). Вати всієї системи з батареї (tdp_w) лишаються раднику — вони шумні (яскравість, решта
        системи 9–12 Вт), з них сходинки не порівнюємо."""
        if self.tdp_cur is None or not self.tdp_key or time.time() - self.tdp_last < 15:
            return                              # одразу після перемикання сходинки — ще перехідне
        k = self.pw.key(self.tdp_cur)
        apu = self._apu_watts()
        if apu:
            g = self.games.setdefault(str(self.appid), {})
            lv = g.setdefault("tdp_apu", {}).setdefault(self._tdp_apu_key(), {})
            lv[k] = round(lv[k] * 0.7 + apu * 0.3, 1) if lv.get(k) else round(apu, 1)
        if not getattr(self, "ac", False):
            w, _wh, dis, _pc = self._battery_now()    # на зарядці батарея не показує споживання системи
            if dis and w is not None:
                g = self.games.setdefault(str(self.appid), {})
                lv = g.setdefault("tdp_w", {}).setdefault(self.tdp_key, {})
                lv[k] = round(lv[k] * 0.7 + w * 0.3, 1) if lv.get(k) else round(w, 1)
        gpu = getattr(self, "tdp_gpu", None)
        prof = self.pw.levels[self.tdp_cur].get("profile")
        if not prof:
            return
        spl = None
        if time.time() - getattr(self, "spl_t", 0) > 30:
            self.spl_t = time.time()
            spl = P.current_spl()               # лише профіль custom з правильним порядком spl ≤ sppt ≤ fppt
        if not spl and apu and gpu is not None and gpu >= self.SPL_GPU_MIN:
            # підпис профілю — медіана ват APU на ньому під повним навантаженням GPU (атрибути прошивки ppt_*
            # не відповідають активному профілю Lenovo)
            sw = getattr(self, "spl_w", None)
            if not isinstance(sw, dict):
                sw = self.spl_w = {}
            xs = sw.setdefault(prof, [])
            xs.append(apu)
            del xs[:-60]
            if len(xs) >= self.SPL_MIN_N:
                spl = int(round(percentile(xs, 0.5)))
        if spl and abs(int(P.PowerCtl.spl.get(prof) or 0) - spl) >= 1:
            P.PowerCtl.spl[prof] = spl
            data = dict(P.PowerCtl.spl, _v=SPL_VER)
            self._run_io(lambda: _save_json(os.path.join(CFG_DIR, "spl.json"), data))

    MEM_SWAP_GB = 3.0     # гра додала стільки підкачки…
    # захист пам'яті — і для ігор без адаптера Unreal (0.92: R&C, generic:winreg — підкачка 6,5 ГБ без реакції)
    MEM_STALL_S = 5.0     # …і система справді простоювала через пам'ять (PSI full) — тоді знижуємо текстури

    @staticmethod
    def _psi_full_s():
        """Скільки секунд з завантаження всі задачі стояли через нестачу пам'яті (/proc/pressure/memory)."""
        try:
            with open("/proc/pressure/memory") as f:
                for ln in f:
                    if ln.startswith("full"):
                        return int(ln.rsplit("total=", 1)[1]) / 1e6
        except (OSError, ValueError, IndexError):
            pass
        return None

    def _memory_check(self):
        """Після гри: якщо вона загнала систему в підкачку — з наступного запуску текстури на рівень
        нижче (найбільший споживач пам'яті на APU зі спільною пам'яттю)."""
        r = getattr(self, "reader", None)
        if not r or r.swap_min is None or not self.appid:
            return
        grew = r.swap_peak - r.swap_min
        psi0, psi1 = getattr(self, "psi0", None), self._psi_full_s()
        stall = (psi1 - psi0) if psi0 is not None and psi1 is not None else 0.0
        dur = max(1.0, time.time() - self.game_started)
        vals = sorted(getattr(r, "swap_vals", []) or [])
        med = vals[len(vals) // 2] if vals else 0.0
        # zram на Legion Go S тримає гігабайти неактивних сторінок і без шкоди для гри — сама підкачка
        # ще не нестача пам'яті. Знижуємо текстури лише коли система справді простоювала (PSI full).
        hungry = stall >= max(self.MEM_STALL_S, 0.005 * dur) and \
            (grew >= self.MEM_SWAP_GB or ((med - r.swap_min) >= self.MEM_SWAP_GB and dur >= 600))
        drop = {}
        # 0.95: гра хоч раз упиралась у ліміт відеопам'яті — текстури самі назад не повертаємо: пік GTT «у нормі»
        # міряно вже на знижених текстурах, повернення = знову зависання (цикл «повернули → зависла»)
        gtt_marked = bool(self._gtt_hits(self.appid))

        def upd(e):
            if not e.get("engine", "").startswith(MEM_ENGINES) or not self.settings.get("autotune", True):
                return
            old = int(e.get("mem_drop", 0))
            if getattr(self, "gtt_hit", False):
                return                          # уже знизили під час гри через GTT (_gtt_tick)
            if hungry:
                e["mem_ok"] = 0
                if old < 1:                     # не більше ніж на рівень (2 рівні — «мило» в Stellar Blade)
                    e["mem_drop"] = old + 1
                    drop["n"] = old + 1
            elif old and (gtt_marked or e.get("gtt_hit")):
                e["mem_ok"] = 0
            elif old and dur >= 600 and getattr(self, "gtt_peak", 0.0) < self.GTT_OK:
                e["mem_ok"] = int(e.get("mem_ok", 0)) + 1
                if e["mem_ok"] >= 3:            # 3 довгі сесії без простою — текстури назад на рівень
                    e["mem_drop"], e["mem_ok"] = old - 1, 0
                    if old - 1 <= 0:                # 0.96: пам'ять у нормі — і масштаб рендеру назад
                        for k in ("mem_render", "mem_ineffective", "mem_check"):
                            e.pop(k, None)
        self._modify_tune(self.appid, upd)
        spk, spk_mem = getattr(r, "spikes", 0), getattr(r, "spikes_mem", 0)
        try:
            te = self._tune_entry(self.appid) or {}
        except Exception:  # noqa: BLE001
            te = {}
        advisor_has_it = getattr(self, "sess", None) is not None and not int(te.get("mem_drop") or 0) \
            and str(te.get("engine") or "").startswith(MEM_ENGINES)
        ours = str(te.get("engine") or "").startswith(MEM_ENGINES) and self.settings.get("autotune", True)
        md = int(te.get("mem_drop") or 0) if ours else 0
        # 0.96.1: текстури вже знижено (mem_drop ≥ 1) — «знизь текстури» не радимо (R&C 20.12: mem_drop=2, а тост
        # радив знизити ще). На межі — чесно, що графіка не допоможе (раз на 7 днів); між — лише журнал
        quiet_toast = ours and md >= 1 and (md < self.GTT_MAX_DROP or bool(te.get("mem_noop")))
        if not hungry and not drop and spk_mem >= 5 and spk_mem >= spk * 0.3 and not advisor_has_it \
                and not quiet_toast and self._mem_toast_due(self.appid):
            if not ours:
                tail = "Текстури вже мінімальні — причина в обсязі RAM, не в налаштуваннях"
            elif md >= self.GTT_MAX_DROP:
                tail = ("Текстури вже знижено до межі. Ці ривки — від підвантаження даних з підкачки, "
                        "графіка тут не допоможе")
            else:
                tail = "Знизь у грі текстури на рівень — так вони зникнуть (якщо повториться, AutoFPS зробить це сам)"
            self._notify("AutoFPS: ривки через нестачу пам'яті", f"{spk_mem} з {spk} ривків збіглися з підкачкою. " + tail)
        elif quiet_toast and spk_mem >= 5:
            decky.logger.info(f"пам'ять: {spk_mem} з {spk} ривків збіглися з підкачкою — текстури вже знижено "
                              f"(mem_drop={md}), пораду не показую")
        decky.logger.info(f"пам'ять: підкачка +{grew:.1f} ГБ (пік {r.swap_peak:.1f}, медіана {med:.1f}), простій {stall:.1f} с, "
                          f"ривки {spk} (через пам'ять {spk_mem})"
                          f" — mem_drop={drop.get('n', '-')}")
        if drop:
            self.mem_dropped_now = True
            self.mem_next = bool(getattr(self, "mem_next", False)) or not te.get("mem_noop")
            self._notify("AutoFPS: гра вичерпала пам'ять",
                         f"Підкачка доходила до {r.swap_peak:.1f} ГБ (зазвичай {med:.1f} ГБ), {spk_mem} ривків через це — " +
                         ("з наступного запуску текстури на рівень нижче" if not te.get("mem_noop") else
                          "а налаштувань текстур, які AutoFPS може знизити, у цій грі немає. Знизь у грі роздільність "
                          "рендеру або увімкни апскейлер"))

    MEM_TOAST_GAP_S = 7 * 86400
    MEM_EFFECT_MIN = 0.05     # 0.96: знижка текстур має зменшити пік GTT щонайменше на 5 % — інакше mem_ineffective

    def _mem_effect_end(self):
        """0.96: перевірка дії mem_drop. Сесія, у якій текстури знизили (GTT ≥ 90 % чи простій через пам'ять), лишає
        mem_check (пік до знижки); наступна сесія з цією знижкою порівнює пік: не впав щонайменше на 5 % —
        mem_ineffective і наступний крок (1440×900 у тихому режимі, інакше масштаб рендеру, інакше — порада)."""
        if not getattr(self, "appid", None) or not self.settings.get("autotune", True):
            return
        peak = float(getattr(self, "gtt_peak", 0.0) or 0.0)
        if peak <= 0:
            return                                   # GTT не читається — нема з чим порівнювати
        dur = time.time() - float(self.game_started or 0)
        started = int(self.game_started or 0)
        # рев'ю: перевірка дії — лише коли знижку справді записано (mem_next), не саме спрацювання порога GTT
        dropped = bool(getattr(self, "mem_next", False))      # рев'ю-2 M14: лише записана й не «noop» знижка
        live = int(self._live_s())
        to90 = (getattr(self, "gtt_reach", None) or {}).get("0.9")
        res = {}

        def upd(e):
            if not str(e.get("engine", "")).startswith(MEM_ENGINES):
                return
            now = int(time.time())
            mc = e.get("mem_check")
            if isinstance(mc, dict) and int(mc.get("t") or 0) < started \
                    and int(e.get("mem_drop") or 0) == int(mc.get("drop") if mc.get("drop") is not None else -1) \
                    and e.get("applied_level") is not None \
                    and (dur >= 600 or peak >= float(mc.get("peak") or 0) * (1 - self.MEM_EFFECT_MIN)):
                e.pop("mem_check", None)
                p0 = float(mc.get("peak") or 0)
                if self._mem_later(mc, to90, live):
                    # 1.0.6: пік той самий, але до критичного порога (90 %) гра доходить помітно пізніше — знижка діє
                    e.pop("mem_ineffective", None)
                    res["later"] = (mc.get("to90"), to90, live)
                elif p0 and peak >= p0 * (1 - self.MEM_EFFECT_MIN):
                    e["mem_ineffective"] = {"t": now, "drop": mc.get("drop"), "peak0": round(p0, 3),
                                            "peak1": round(peak, 3), "noop": bool(e.get("mem_noop"))}
                else:
                    e.pop("mem_ineffective", None)
                    res["eff"] = (p0, peak)
            if dropped:
                e["mem_check"] = {"drop": int(e.get("mem_drop") or 0), "peak": round(peak, 3), "t": now,
                                  "to90": to90, "live": live}
            mi = e.get("mem_ineffective")
            if isinstance(mi, dict) and not mi.get("step"):
                res["pending"] = dict(mi)
                res["render_ok"] = not e.get("mem_render") and self._mem_render_ok(e)
        self._modify_tune(self.appid, upd)
        if res.get("later"):
            t0, t1, lv = res["later"]
            decky.logger.info(f"відеопам'ять: знижка текстур подіяла — до 90 % за {t0} с, тепер "
                              + (f"за {t1} с" if t1 is not None else f"не дійшла за {lv} с чистої гри"))
        if res.get("eff"):
            decky.logger.info(f"відеопам'ять: знижка текстур подіяла — пік {res['eff'][0]:.0%} → {res['eff'][1]:.0%}")
        if res.get("pending"):
            self._mem_next_step(res)

    MEM_LATER_X = 1.5       # 1.0.6: до 90 % GTT щонайменше в стільки разів пізніше…
    MEM_LATER_S = 120       # …і щонайменше на стільки секунд — знижка текстур діє, навіть за того самого піку

    @classmethod
    def _mem_later(cls, mc, to90, live):
        """Знижка подіяла за часом до критичного порога: до 90 % доходить помітно пізніше (з 3 до 8 хв — корисно, хоч пік
        і той самий) або цього разу не дійшла за помітно довшу чисту гру."""
        t0 = mc.get("to90")
        if t0 is None:
            return False                             # минулого разу 90 % не було (знижка через простій) — за піком
        t0 = float(t0)
        if to90 is not None:
            return float(to90) >= t0 * cls.MEM_LATER_X and float(to90) - t0 >= cls.MEM_LATER_S
        return float(live) >= t0 * cls.MEM_LATER_X and float(live) - t0 >= cls.MEM_LATER_S

    @staticmethod
    def _mem_state(e):
        """1.0.6: чи має сенс знижувати текстури далі: noop (у гри немає ключів текстур), floor (застосовані текстури вже на
        безпечному мінімумі — «середні»), not_applied (mem_drop є, а застосовані текстури не нижчі за налаштування гравця —
        гра перезаписує / знижка не діє) або None."""
        if e.get("mem_noop"):
            return "noop"
        av, orig = e.get("applied_values") or {}, e.get("original") or {}
        tex = [k for k in av if "texture" in k.lower() and "filter" not in k.lower()]
        try:
            vals = {k: int(float(av[k])) for k in tex}
        except (TypeError, ValueError):
            return None
        if not vals:
            return None
        if all(v <= 1 for v in vals.values()):
            return "floor"
        try:
            if int(e.get("mem_drop") or 0) and all(v >= int(float(orig.get(k, v))) for k, v in vals.items()):
                return "not_applied"
        except (TypeError, ValueError):
            return None
        return None

    def _mem_render_ok(self, e):
        """Крок «масштаб рендеру нижче» здійсненний: у поточній сходинці є масштаб рендеру і його ще можна знизити (у
        тихому режимі 1440×900 — не нижче 720p, драбина вже обрізана). Інакше — лише порада."""
        import autotune as AT
        try:
            ladder = AT.unpack_ladder(e.get("ladder_vals")) or []
            lvl = int(e.get("applied_level", e.get("level", 0)) or 0)
            if not 0 <= lvl < len(ladder):
                return False
            dev = {"quiet_res": True, "res": list(C.QUIET_RES)} if getattr(self, "quiet_res_on", False) else {}
            return AT.mem_render(ladder[lvl], 1, dev)[1] != ""
        except Exception:  # noqa: BLE001
            return False

    def _mem_next_step(self, res):
        """Текстури не допомогли (mem_ineffective): ОДИН наступний крок з наступного запуску (через арбітра) — чесний тост."""
        mi = res["pending"]
        why = f"пік відеопам'яті {float(mi.get('peak0') or 0):.0%} → {float(mi.get('peak1') or 0):.0%}"
        head = ("У цій грі немає налаштувань текстур, які AutoFPS може знизити" if mi.get("noop")
                else "Текстури нижче не зменшили відеопам'ять") + f" ({why})"
        appid = str(self.appid)
        if self._quiet() != "off" and self._quiet_res_ok():
            if getattr(self, "quiet_next", None) is not None or not self._arb_claim("res", f"відеопам'ять: {why}") \
                    or not self._quiet_set_res(True, f"відеопам'ять ({why})", toast=False):
                return                               # зміна з наступного запуску вже є — наступний крок пізніше
            self.quiet_next, step = "res", "res"
            text = head + ". З наступного запуску вихід 1440×900 — перезапусти гру"
        elif res.get("render_ok"):
            if getattr(self, "quiet_next", None) is not None or \
                    not self._arb_claim("gfx", f"відеопам'ять: {why} — масштаб рендеру нижче"):
                return
            self.quiet_next, step = "gfx", "render"
            text = head + ". З наступного запуску масштаб рендеру на крок нижче — перезапусти гру"
        else:
            step = "advice"
            text = head + ". Знизь у грі роздільність рендеру (або увімкни апскейлер FSR) — це зменшує відеопам'ять"

        def fn(e):
            m = e.get("mem_ineffective")
            if isinstance(m, dict):
                m["step"] = step
            if step == "render":
                e["mem_render"] = 1
        self._modify_tune(appid, fn)
        decky.logger.info(f"відеопам'ять: {head} — наступний крок: {step}")
        self._notify("AutoFPS: відеопам'ять", text)

    # Відеопам'ять 780M — це GTT у системній RAM (VRAM лише 512 МБ), ліміт ~8 ГБ. R&C 19.12 (тричі): за 4 хв
    # GTT 8058 з 8192 МБ → головний потік гри застряг у ядрі (ttm_global_swapout, стан D), gamescope завис,
    # kill -9 не діє — лише перезавантаження. Кінець гри не настає, тому реагуємо ПІД ЧАС гри й одразу пишемо.
    GTT_WARN = 0.90       # частка ліміту — знизити текстури з наступного запуску й попередити
    GTT_OK = 0.80         # сесія з піком нижче — «пам'ять у нормі» (можна повертати текстури)
    GTT_MAX_DROP = 2
    MEM_EXHAUSTED = {"floor": "текстури вже на безпечному мінімумі («середні»)", "max": "знижок уже максимум",
                     "not_applied": "знижка текстур у грі не застосувалась", "noop": "налаштувань текстур немає"}
    _gtt_paths = None
    _gtt_scan_t = 0.0
    GTT_RESCAN_S = 60     # 1.0: amdgpu ще не готовий на старті — порожній пошук повторюємо, а не кешуємо назавжди

    @classmethod
    def _gtt(cls):
        """(зайнято, ліміт) GTT у байтах або None (немає amdgpu)."""
        if cls._gtt_paths is None or (not cls._gtt_paths and time.monotonic() - cls._gtt_scan_t >= cls.GTT_RESCAN_S):
            import glob
            cls._gtt_scan_t = time.monotonic()
            cls._gtt_paths = sorted(glob.glob("/sys/class/drm/card*/device/mem_info_gtt_total"))
        for p in cls._gtt_paths:
            try:
                with open(p) as f:
                    total = int(f.read().strip())
                with open(p[:-len("total")] + "used") as f:
                    used = int(f.read().strip())
            except (OSError, ValueError):
                continue
            if total > 0:
                return used, total
        return None

    def _gtt_tick(self, now):
        """Раз на 2 с під час гри: GTT ≥ 90 % ліміту — знижка текстур одразу в tune.json і тост «збережись»."""
        if not self.appid or now - getattr(self, "gtt_t", 0.0) < 2:
            return
        self.gtt_t = now
        g = self._gtt()
        if not g:
            return
        used, total = g
        frac = used / total
        self.gtt_frac = frac
        self.gtt_peak = max(getattr(self, "gtt_peak", 0.0), frac)
        self._gtt_stats(now, frac)
        if frac < self.GTT_WARN:
            self._gtt_forecast(now, frac, used, total)
            return
        if not self._gtt_claim():
            return
        appid = self.appid
        # 0.95: не через чергу io — там може стояти повільний steamosctl / xprop, а до зависання секунди
        self._urgent(lambda: self._gtt_mark(appid, used, total))

    GTT_AT_S = (60, 180, 300)            # 1.0.6: GTT через стільки секунд чистої гри…
    GTT_REACH = (0.80, 0.90, 0.95)       # …час (чистої гри) до цих порогів…
    GTT_RATE_S = 120                     # …швидкість росту за останні стільки секунд (≥ 60 с даних)

    def _gtt_stats(self, now, frac):
        """1.0.6: історія відеопам'яті сесії — порівнянна між короткими й довгими сесіями (не лише пік)."""
        live = self._live_s()
        at = self.__dict__.setdefault("gtt_at", {})
        for m in self.GTT_AT_S:
            if live >= m and str(m) not in at:
                at[str(m)] = round(frac, 3)
        reach = self.__dict__.setdefault("gtt_reach", {})
        for thr in self.GTT_REACH:
            if frac >= thr and str(thr) not in reach:
                reach[str(thr)] = int(live)
        last = float(getattr(self, "gtt_st_t", 0.0) or 0.0)
        if frac >= 0.90 and last and 0 < now - last <= 10 and not getattr(self, "hung", False) \
                and self._gtt_clean(now) is not False:               # рев'ю-2 M17: без завантажень і пауз
            self.gtt_hi_s = float(getattr(self, "gtt_hi_s", 0.0) or 0.0) + (now - last)
        self.gtt_st_t = now
        self.gtt_rate_hist = [x for x in (getattr(self, "gtt_rate_hist", None) or []) if now - x[0] <= self.GTT_RATE_S] \
            + [(now, frac)]

    def _gtt_rate(self):
        """Швидкість росту GTT, % ліміту за хвилину (найменші квадрати за ≤ GTT_RATE_S, ≥ 60 с даних) або None."""
        h = getattr(self, "gtt_rate_hist", None) or []
        if len(h) < 5 or h[-1][0] - h[0][0] < 60:
            return None
        n = len(h)
        mt, mf = sum(t for t, _ in h) / n, sum(f for _, f in h) / n
        stt = sum((t - mt) ** 2 for t, _ in h)
        if not stt:
            return None
        return round(sum((t - mt) * (f - mf) for t, f in h) / stt * 6000, 2)

    def _gtt_session(self):
        """Для запису сесії: GTT через 60/180/300 с, час до 80/90/95 %, швидкість росту, час вище 90 %, ривки через пам'ять."""
        return {"at": dict(getattr(self, "gtt_at", None) or {}), "reach": dict(getattr(self, "gtt_reach", None) or {}),
                "rate_pm": self._gtt_rate(), "hi90_s": int(getattr(self, "gtt_hi_s", 0.0) or 0),
                "spikes_mem": int((getattr(self, "spike_cls", None) or {}).get("mem") or 0)}

    GTT_FC_MIN = 0.80         # прогноз заповнення GTT — лише від цієї частки…
    GTT_FC_FULL = 0.98        # …час до цієї частки…
    GTT_FC_ETA_S = 180        # …менше за це — попередження наперед
    GTT_FC_WIN_S = 60
    GTT_FC_SPAN_S = 45        # …за щонайменше стільки секунд ЧИСТОЇ гри поспіль (не завантаження рівня)

    def _gtt_clean(self, now):
        """Чиста гра для прогнозу GTT: True / False / None (замало кадрів у вікні — невідомо). Без навчання
        perf_typical (цей тік — раз на 2 с, не рішення)."""
        if self.phase not in ("locked", "manual") or getattr(self, "hung", False):
            return False
        w = [x for x in (getattr(self, "samples", None) or []) if now - x[0] <= 12.0]
        if len(w) < 10:
            return None
        return self._perf_check([x[1] for x in w], [x[2] for x in w if x[2] is not None], now, learn=False)[0]

    def _gtt_forecast(self, now, frac, used, total):
        """0.96: прогноз заповнення відеопам'яті — ЛИШЕ попередження. За нахилом за ~60 с чистої гри (≥ 45 с поспіль,
        завантаження рівня скидає вікно): уже ≥ 80 % і до 98 % лишилось < 3 хв — один тост «збережись» за сесію.
        Позначки (gtt_hits, mem_drop, уроки) — тільки при справжніх ≥ 90 % і ttm (рев'ю 0.96: стрибок 0.80 → 0.86 на
        завантаженні давав mem_drop назавжди)."""
        clean = self._gtt_clean(now)
        if clean is False:
            self.gtt_hist = []
            return
        if clean is None:
            return
        hist = [x for x in (getattr(self, "gtt_hist", None) or []) if now - x[0] <= self.GTT_FC_WIN_S]
        self.gtt_hist = hist + [(now, frac)]
        if frac < self.GTT_FC_MIN or getattr(self, "gtt_fc_done", False) \
                or self.gtt_hist[-1][0] - self.gtt_hist[0][0] < self.GTT_FC_SPAN_S:
            return
        eta = self._gtt_eta(self.gtt_hist)
        if eta is None or eta >= self.GTT_FC_ETA_S:
            return
        self.gtt_fc_done = True
        decky.logger.info(f"відеопам'ять: GTT {frac:.0%}, за швидкістю росту до межі ~{eta / 60:.0f} хв — попередження")
        self._notify("AutoFPS: відеопам'ять заповнюється — збережись",
                     f"Гра зайняла {used / 2**30:.1f} з {total / 2**30:.1f} ГБ відеопам'яті й займає далі: за ~"
                     f"{max(1, round(eta / 60))} хв може дійти до межі, а тоді гра на цій консолі зависає намертво")

    @classmethod
    def _gtt_eta(cls, hist):
        """Секунди до GTT_FC_FULL за нахилом (найменші квадрати) по вікну ~60 с; None — не росте або замало точок."""
        if len(hist) < 5 or hist[-1][0] - hist[0][0] < 20:
            return None
        n = len(hist)
        mt = sum(t for t, _ in hist) / n
        mf = sum(f for _, f in hist) / n
        stt = sum((t - mt) ** 2 for t, _ in hist)
        if not stt:
            return None
        slope = sum((t - mt) * (f - mf) for t, f in hist) / stt
        if slope <= 0:
            return None
        return max(0.0, (cls.GTT_FC_FULL - hist[-1][1]) / slope)

    def _gtt_claim(self):
        """Позначка GTT — раз за сесію (цикл подій і потік спостереження можуть дійти одночасно)."""
        with _GTT_LOCK:
            if getattr(self, "gtt_hit", False):
                return False
            self.gtt_hit = True
            return True

    def _urgent(self, fn):
        """Невідкладний запис в окремому потоці (не черга io). Без потоків плагіна (тести) — одразу."""
        if getattr(self, "io", None) is None:
            return fn()

        def safe():
            try:
                fn()
            except Exception:  # noqa: BLE001
                decky.logger.exception("невідкладний запис AutoFPS")
        threading.Thread(target=safe, name="afps-urgent", daemon=True).start()
        return None

    def _gtt_mark(self, appid, used=None, total=None, why="", toast=True):
        """Гра дійшла до ліміту відеопам'яті (або застрягла в ядрі на ttm): позначка в gtt_hits.json ЗАВЖДИ
        (будь-який рушій, вимкнений автопідбір, немає запису в tune.json — 0.95), з fsync; далі знижка текстур
        з наступного запуску (tune.json, лише рушії з MEM_ENGINES) і тост."""
        t = int(time.time())
        try:
            self._gtt_hits_add(appid, t)
        except OSError as e:
            decky.logger.warning(f"gtt_hits.json: {e!r}")
        drop, info = {}, {}
        autotune = bool((getattr(self, "settings", None) or {}).get("autotune", True))

        def upd(e):
            e["gtt_hit"] = t                         # сумісність: 0.94.x читала позначку лише з tune.json
            if not str(e.get("engine", "")).startswith(MEM_ENGINES) or not autotune:
                return
            old = int(e.get("mem_drop", 0))
            e["mem_ok"] = 0
            info["noop"] = bool(e.get("mem_noop"))
            state = self._mem_state(e)
            if old >= self.GTT_MAX_DROP or state in ("floor", "not_applied", "noop"):
                # 1.0.6: далі знижувати марно — текстури вже на безпечному мінімумі / знижка не застосовується
                info["exhausted"] = state or "max"
                e["mem_exhausted"] = {"t": t, "why": info["exhausted"], "drop": old}
                return
            if old < self.GTT_MAX_DROP:
                e["mem_drop"] = old + 1
                drop["n"] = old + 1
        self._modify_tune(appid, upd)
        if drop.get("n") and not info.get("noop"):
            self.mem_next = True                 # 1.0.4: картка «Остання гра» — лише справді заплановане
        what = why or (f"GTT {used / 2**30:.2f} з {total / 2**30:.2f} ГБ ({used / total:.0%})" if used and total
                       else "ліміт відеопам'яті")
        decky.logger.info(f"відеопам'ять: {what} — mem_drop={drop.get('n', '-')}")
        if not toast:
            return drop
        # 0.96: чесно — «текстури нижче» лише якщо знижка справді щось змінює в грі (mem_noop — ні)
        ex = info.get("exhausted")
        if ex:
            decky.logger.info(f"відеопам'ять: далі текстури не знижую — {self.MEM_EXHAUSTED.get(ex, ex)}")
        if ex in ("floor", "max"):
            nxt = ("Текстури вже знижено до безпечного мінімуму — далі знижувати марно. Знизь у грі роздільність рендеру "
                   "або увімкни апскейлер")
        elif ex == "noop":
            nxt = ("Налаштувань текстур, які AutoFPS може знизити, у цій грі немає — знизь у грі роздільність рендеру "
                   "або увімкни апскейлер")
        elif ex == "not_applied":
            nxt = ("Знижка текстур у грі не застосувалась (гра, схоже, перезаписує налаштування) — знизь текстури в меню "
                   "гри вручну")
        elif drop.get("n") and not info.get("noop"):
            nxt = "З наступного запуску текстури нижче"
        elif info.get("noop"):
            nxt = ("Налаштувань текстур, які AutoFPS може знизити, у цій грі немає — знизь у грі роздільність рендеру "
                   "або увімкни апскейлер")
        else:
            nxt = "Знизь у грі текстури, тіні або роздільність"
        if used and total:
            self._notify("AutoFPS: відеопам'ять майже вичерпана",
                         f"Гра зайняла {used / 2**30:.1f} з {total / 2**30:.1f} ГБ відеопам'яті. Збережись: коли вона "
                         "заповнюється, гра на цій консолі зависає намертво. " + nxt)
        else:
            self._notify("AutoFPS: гра застрягла на відеопам'яті",
                         "Гра чекає в ядрі на відеопам'ять (ttm) — так вона зависає намертво. Якщо за хвилину не "
                         "відвисне, утримуй кнопку живлення. " + nxt, toast=True)
        return drop

    # ---------------- 0.95: гра зависла (кадри завмерли) — причина без root і пульс сесії

    TTM_CHECK_FRAC = 0.85     # GTT від цієї частки — дивимось, чи потоки гри не застрягли в ядрі на ttm
    TTM_D_S = 5.0             # потік гри в стані D на ttm стільки секунд — висновок як від GTT ≥ 90 %
    HEARTBEAT_S = 10.0

    def _hang_tick(self, now):
        """Стан «гра зависла»: MangoHud ≥ 15 с пише ті самі значення (LogReader.frozen_s). Один запис у журнал
        на зависання; рішення (заміри графіки, тихий режим, живлення, ліміт) стоять, поки кадри не оживуть."""
        if not self.appid:
            return
        fr = float(getattr(self.reader, "frozen_s", 0.0) or 0.0)
        if fr >= LogReader.HANG_S:
            if not self.hung:
                self.hung, self.hang_seen, self.hang_t = True, True, now
                self.freeze_n = int(getattr(self, "freeze_n", 0) or 0) + 1
                self.freeze_gtt = float(getattr(self, "gtt_frac", 0.0) or 0.0)
                decky.logger.warning(f"гра зависла: MangoHud {fr:.0f} с пише ті самі значення — рішення AutoFPS "
                                     f"на паузі (GTT {getattr(self, 'gtt_frac', 0.0):.0%})")
            self._freeze_note(now, fr, ended=False)
        elif self.hung:
            self.hung = False
            kind = self._freeze_note(now, fr, ended=True)
            decky.logger.info(f"кадри ожили через {now - self.hang_t:.0f} с ({self.FREEZE_NAMES.get(kind, kind)}) — "
                              "рішення AutoFPS знову діють")
            self._hang_resume(now)
        if self.hung or float(getattr(self, "gtt_frac", 0.0) or 0.0) >= self.TTM_CHECK_FRAC:
            self._ttm_check(now)

    FREEZE_START_S = 90       # 1.0.4: завмирання в перші стільки секунд гри, після якого кадри ожили, — завантаження
    FREEZE_SEVERE_S = 60      # завмирання довше — серйозне (як «hang» в уроках: frozen_max ≥ 60)
    FREEZE_SEVERE_GTT = 0.90  # або відеопам'ять (GTT) біля межі на початку / під час завмирання
    FREEZE_CLEAN_S = 120      # після тимчасового — позитивне навчання знову після стількох секунд чистої гри
    FREEZE_NAMES = {"start": "стартове завмирання", "temp": "тимчасове завмирання", "severe": "серйозне зависання"}

    def _freeze_note(self, now, fr, ended):
        """Клас завмирання (1.0.4). Поки триває — лише стає серйозним (довго / GTT / ttm); коли ожило — стартове чи
        тимчасове. Пауза рішень під час завмирання не змінюється (self.hung)."""
        dur = max(float(fr or 0.0), now - float(getattr(self, "hang_t", now) or now) + LogReader.HANG_S)
        self.freeze_max_s = max(float(getattr(self, "freeze_max_s", 0.0) or 0.0), dur)
        gtt = max(float(getattr(self, "freeze_gtt", 0.0) or 0.0), float(getattr(self, "gtt_frac", 0.0) or 0.0))
        if dur >= self.FREEZE_SEVERE_S or gtt >= self.FREEZE_SEVERE_GTT or getattr(self, "gtt_hit", False):
            if not getattr(self, "freeze_severe", False):
                decky.logger.warning(f"зависання серйозне ({dur:.0f} с, GTT {gtt:.0%}) — позитивне навчання цієї "
                                     "сесії вимкнено")
            self.freeze_severe = True
            self.freeze_kind = "severe"
            return "severe"
        if not ended:
            return None
        start = float(getattr(self, "hang_t", now) or now) - LogReader.HANG_S - float(getattr(self, "game_started", 0.0)
                                                                                       or 0.0)
        if start <= self.FREEZE_START_S:
            self.freeze_kind = "start"
        else:
            self.freeze_kind = "temp"
            self.freeze_live0 = self._live_s()
        return self.freeze_kind

    def _hang_blocks(self):
        """1.0.4: чи завмирання цієї сесії не дає позитивного навчання (сесія «тримала ціль», зсув після підбору):
        серйозне — так; зараз завмерло — так; тимчасове — доки після нього менше FREEZE_CLEAN_S с чистої гри;
        стартове (завантаження, кадри ожили) — ні."""
        if getattr(self, "hung", False) or getattr(self, "freeze_severe", False):
            return True
        live0 = getattr(self, "freeze_live0", None)
        return live0 is not None and self._live_s() - float(live0) < self.FREEZE_CLEAN_S

    def _freeze_stats(self):
        """Для запису сесії (sessions.jsonl): скільки завмирань, найдовше, чи всі ожили, чи було серйозне."""
        hung = bool(getattr(self, "hung", False))
        return {"freeze_count": int(getattr(self, "freeze_n", 0) or 0),
                "freeze_max_s": round(float(getattr(self, "freeze_max_s", 0.0) or 0.0)),
                "freeze_recovered": not hung,
                "hang_severe": bool(getattr(self, "freeze_severe", False)) or hung}

    def _hang_resume(self, now):
        """Після зависання заміри — з нуля: таймери фаз і вікна не мають «з'їсти» мертві секунди."""
        if self.phase in ("warmup", "probe", "waiting"):
            self.phase_t = now
        self.samples, self.tdp_samples, self.gpu_samples, self.tm_raw = [], [], [], []
        self.mon_avgs, self.bad_windows = [], 0

    def _game_comm(self):
        """Ім'я процесу гри — як у назві CSV MangoHud (так само, як _crash_check)."""
        path = getattr(self.reader, "path", None) or ""
        name = os.path.basename(path)
        return re.sub(r"_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d(_summary)?\.csv$", "", name)[:15] if path else ""

    @staticmethod
    def _find_game_pid(comm, wrapper_pid=None):
        """pid гри: comm як у CSV MangoHud (у Proton — з .exe: RiftApart → RiftApart.exe); серед кількох —
        нащадок обгортки (current.json → pid)."""
        if not comm:
            return None
        names = {comm[:15], (comm + ".exe")[:15]}
        found = []
        try:
            pids = [d for d in os.listdir("/proc") if d.isdigit()]
        except OSError:
            return None
        for d in pids:
            try:
                with open(f"/proc/{d}/comm") as f:
                    if f.read().strip() in names:
                        found.append(int(d))
            except OSError:
                continue
        if not found:
            return None

        def under(pid):
            for _ in range(64):
                if pid == wrapper_pid:
                    return True
                if pid <= 1:
                    return False
                try:
                    with open(f"/proc/{pid}/stat") as f:
                        pid = int(f.read().rsplit(")", 1)[1].split()[1])
                except (OSError, ValueError, IndexError):
                    return False
            return False
        mine = [p for p in found if wrapper_pid and under(p)]
        return (mine or found)[0]

    def _game_pid(self, comm, wrapper_pid):
        cached = getattr(self, "_gpid", None)
        if cached and cached[0] == comm:
            try:
                with open(f"/proc/{cached[1]}/comm") as f:
                    if f.read().strip() in (comm[:15], (comm + ".exe")[:15]):
                        return cached[1]
            except OSError:
                pass
        pid = self._find_game_pid(comm, wrapper_pid)
        self._gpid = (comm, pid) if pid else None
        return pid

    def _watch_submit(self, fn):
        """Потік спостереження: одна задача за раз (якщо попередня застрягла — нову не ставимо в чергу)."""
        w = getattr(self, "watch", None)
        if w is None:
            return fn()
        if getattr(self, "_watch_busy", False):
            return None

        def run():
            try:
                fn()
            except Exception:  # noqa: BLE001
                decky.logger.exception("спостереження AutoFPS")
            finally:
                self._watch_busy = False
        self._watch_busy = True
        try:
            w.submit(run)
        except RuntimeError:
            self._watch_busy = False
        return None

    def _ttm_check(self, now):
        """Раз на 2 с: потоки гри в стані D з wchan на ttm (/proc, без root)."""
        if now - getattr(self, "ttm_t", 0.0) < 2 or getattr(self, "gtt_hit", False):
            return
        self.ttm_t = now
        appid, started, comm, wpid = self.appid, self.game_started, self._game_comm(), self.pid
        self._watch_submit(lambda: self._ttm_job(appid, started, comm, wpid))

    def _ttm_job(self, appid, started, comm, wpid):
        pid = self._game_pid(comm, wpid)
        if not pid:
            return
        now = time.time()
        d = self._ttm_d
        seen, hit = set(), None
        try:
            tids = os.listdir(f"/proc/{pid}/task")
        except OSError:
            return
        for tid in tids:
            try:
                with open(f"/proc/{pid}/task/{tid}/stat") as f:
                    state = f.read().rsplit(")", 1)[1].split()[0]
                if state != "D":
                    continue
                with open(f"/proc/{pid}/task/{tid}/wchan") as f:
                    wchan = f.read().strip()
            except (OSError, IndexError):
                continue
            if "ttm" not in wchan:
                continue
            seen.add(tid)
            first = d.setdefault(tid, now)
            if now - first >= self.TTM_D_S:
                hit = (tid, wchan, now - first)
        for tid in [t for t in d if t not in seen]:
            d.pop(tid, None)
        if not hit or self.appid != appid or self.game_started != started or not self._gtt_claim():
            return
        why = f"потік гри {hit[0]} {hit[2]:.0f} с у ядрі на {hit[1]} (GTT {getattr(self, 'gtt_frac', 0.0):.0%})"
        decky.logger.warning(f"гра застрягла на відеопам'яті: {why}")
        self._gtt_mark(appid, why=why)

    @staticmethod
    def _drm_gtt(pid):
        """Скільки GTT тримає процес: сума drm-total-gtt з /proc/<pid>/fdinfo/* (без повторів drm-client-id)."""
        units = {"": 1, "B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}
        total, clients = 0, set()
        try:
            fds = os.listdir(f"/proc/{pid}/fdinfo")
        except OSError:
            return None
        for fd in fds:
            try:
                with open(f"/proc/{pid}/fdinfo/{fd}") as f:
                    text = f.read()
            except OSError:
                continue
            if "drm-total-gtt" not in text:
                continue
            cid = re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
            if cid:
                if cid.group(1) in clients:
                    continue
                clients.add(cid.group(1))
            m = re.search(r"^drm-total-gtt:\s*(\d+)\s*(\w*)", text, re.M)
            if m:
                total += int(m.group(1)) * units.get(m.group(2), 1)
        return total

    @staticmethod
    def _meminfo():
        out = {}
        try:
            with open("/proc/meminfo") as f:
                for ln in f:
                    k, _, v = ln.partition(":")
                    if k in ("MemAvailable", "SwapTotal", "SwapFree"):
                        out[k] = int(v.split()[0]) * 1024
        except (OSError, ValueError, IndexError):
            pass
        return out

    def _heartbeat_tick(self, now):
        """Раз на 10 с під час гри — пульс сесії в ~/.cache/autofps/heartbeat.json (з fsync): якщо гра зависне
        намертво й буде перезавантаження, на старті плагіна відомо, що було перед тим (GTT, пам'ять, завмерлі
        кадри). Значення з циклу подій — тут, читання /proc і запис — у потоці спостереження."""
        if not self.appid or now - getattr(self, "hb_t", 0.0) < self.HEARTBEAT_S \
                or getattr(self, "watch", None) is None:
            return                                   # без потоку спостереження (до _main) пульсу немає
        self.hb_t = now
        rec = list(getattr(self.reader, "recent", None) or [])
        tel = getattr(self, "telemetry", None) or {}
        try:
            prof = self.pw.key(self.tdp_cur) if self.tdp_cur is not None and self.pw.levels else None
        except Exception:  # noqa: BLE001
            prof = None
        base = {"t": int(now), "appid": str(self.appid), "session": str((self.cur_info or {}).get("session") or ""),
                "started": int(self.game_started or 0),
                "fps": round(sorted(rec)[len(rec) // 2], 1) if rec else None,
                "frozen_s": round(float(getattr(self.reader, "frozen_s", 0.0) or 0.0), 1),
                "hung": bool(self.hung), "gtt_peak": round(float(self.gtt_peak or 0.0), 3),
                "profile": prof, "temp": tel.get("temp"), **self._gpu_clk_telemetry(now)}
        psi0, hung = getattr(self, "psi0", None), bool(self.hung)
        comm, wpid = self._game_comm(), self.pid

        def job():
            hb = dict(base)
            g = self._gtt()
            if g:
                hb["gtt_used"], hb["gtt_total"] = g
            if not hung:                             # fdinfo драйвера під час зависання може й сам застрягти
                pid = self._game_pid(comm, wpid)
                if pid:
                    hb["gtt_game"] = self._drm_gtt(pid)
            mi = self._meminfo()
            hb["ram_avail"] = mi.get("MemAvailable")
            hb["swap_used"] = mi["SwapTotal"] - mi.get("SwapFree", 0) if "SwapTotal" in mi else None
            psi = self._psi_full_s()
            hb["psi_full_total"] = psi
            hb["psi_stall_s"] = round(psi - psi0, 1) if psi is not None and psi0 is not None else None
            try:
                hb["soc_w"] = EN.soc_power()
            except Exception:  # noqa: BLE001
                hb["soc_w"] = None
            hb.update(self._plugin_usage(time.monotonic()))     # 1.0: скільки ресурсів бере сам плагін у грі
            try:
                C.save_json_durable(_heartbeat_file(), hb)
            except OSError as e:
                decky.logger.warning(f"heartbeat: {e!r}")
        self._watch_submit(job)

    def _plugin_usage(self, mono):
        """Ресурси процесу плагіна (resource.getrusage): CPU с усього, частка CPU з попереднього пульсу (%), пік RSS (МБ)."""
        try:
            import resource
            ru = resource.getrusage(resource.RUSAGE_SELF)
        except (ImportError, OSError, ValueError):
            return {}
        cpu = ru.ru_utime + ru.ru_stime
        prev, self._ru_prev = getattr(self, "_ru_prev", None), (mono, cpu)
        pct = round((cpu - prev[1]) / (mono - prev[0]) * 100, 2) if prev and mono > prev[0] else None
        out = {"plugin_cpu_s": round(cpu, 1), "plugin_cpu_pct": pct,
               "plugin_rss_peak_mb": round(ru.ru_maxrss / 1024, 1)}       # ru_maxrss на Linux — КБ
        try:
            with open("/proc/self/statm") as f:
                out["plugin_rss_mb"] = round(int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2 ** 20, 1)
        except (OSError, ValueError, IndexError, AttributeError):
            pass
        return out

    def _gpu_clk_telemetry(self, now):
        """Частота GPU під навантаженням (≥ 85 %) за останні 10 с і її падіння від максимуму за 60 с (0.96, телеметрія:
        гіпотеза рецензента — витіснення відеопам'яті перед зависанням знижує частоту; нічого на цьому не вирішуємо).
        gpu_set — наша фіксована частота (тоді падіння — від нас, а не від драйвера)."""
        hist = [x for x in (getattr(self, "gpu_clk_hist", None) or []) if now - x[0] <= 60]
        self.gpu_clk_hist = hist
        cur = [c for t, c in hist if now - t <= 10]
        if not cur:
            return {"gpu_mhz": None, "gpu_drop60": None, "gpu_set": getattr(self, "gpu_cur", None)}
        med = percentile(cur, 0.5)
        drop = max(0.0, max(c for _t, c in hist) - med)
        self.gpu_clk_meds = (getattr(self, "gpu_clk_meds", None) or [])[-719:] + [med]
        self.gpu_drop_max = max(float(getattr(self, "gpu_drop_max", 0.0) or 0.0), drop)
        return {"gpu_mhz": round(med), "gpu_drop60": round(drop), "gpu_set": getattr(self, "gpu_cur", None)}

    def _mem_toast_due(self, appid):
        """Тост «ривки через пам'ять» — не частіше разу на 7 днів на гру (advice_state.json)."""
        try:
            st = _load_json(self.ADVICE_FILE, {})
            gst = st.setdefault("games", {}).setdefault(str(appid), {}).setdefault("st", {})
            now = time.time()
            if now - float(gst.get("_mem_toast_t", 0) or 0) < self.MEM_TOAST_GAP_S:
                return False
            gst["_mem_toast_t"] = now
            _save_json(self.ADVICE_FILE, st)
            return True
        except Exception:  # noqa: BLE001
            return False

    UI_MEM_WARN_MB = 3000     # інтерфейс Steam сумарно більший — попередити
    UI_MAIN_GROW_MB = 2048    # або один процес понад 2 ГБ і росте >100 МБ/хв

    @staticmethod
    def _steamui_procs():
        """Процеси steamwebhelper: [(pid, тип, RSS МБ, підкачка МБ)], найбільші спершу (з /proc, без root)."""
        out = []
        for d in glob.glob("/proc/[0-9]*"):
            try:
                with open(os.path.join(d, "comm")) as f:
                    if f.read().strip() != "steamwebhelper":
                        continue
                rss = swap = 0
                with open(os.path.join(d, "status")) as f:
                    for ln in f:
                        if ln.startswith("RssAnon:"):
                            rss = int(ln.split()[1]) // 1024
                        elif ln.startswith("VmSwap:"):
                            swap = int(ln.split()[1]) // 1024
                with open(os.path.join(d, "cmdline"), "rb") as f:
                    m = re.search(rb"--type=([a-z-]+)", f.read())
                out.append((int(os.path.basename(d)), m.group(1).decode() if m else "main", rss, swap))
            except (OSError, ValueError, IndexError):
                continue
        return sorted(out, key=lambda x: -(x[2] + x[3]))

    UI_CHECK_S = 300          # інтерфейс Steam перевіряємо раз на 5 хв (обхід /proc — у потоці io)

    def _steamui_watch(self, now):
        """Порогове попередження про роздутий інтерфейс Steam (усі процеси, з підкачкою): раз на 5 хв,
        у потоці io. У файл — лише знімок інциденту (steamui_incident-*.txt), постійного журналу немає."""
        if now - getattr(self, "ui_mem_t", 0) < self.UI_CHECK_S or getattr(self, "_ui_pending", False):
            return
        self.ui_mem_t = now
        self._ui_pending = True

        def job():
            try:
                self._steamui_check(now)
            finally:
                self._ui_pending = False
        self._run_io(job)

    def _steamui_check(self, now):
        procs = self._steamui_procs()
        if not procs:
            return
        total = sum(r + s for _p, _t, r, s in procs)
        biggest = procs[0][2] + procs[0][3]
        prev = getattr(self, "ui_big_prev", None)
        rate = (biggest - prev[1]) / ((now - prev[0]) / 60) if prev and now - prev[0] >= 60 else 0
        if not prev or now - prev[0] >= 60:
            self.ui_big_prev = (now, biggest)
        last = getattr(self, "ui_mem_last", 0)
        if total < last * 0.5:
            self.ui_mem_warned = False        # інтерфейс перезапустився — можна попередити знову
        self.ui_mem_last = total
        bad = total >= self.UI_MEM_WARN_MB or (biggest >= self.UI_MAIN_GROW_MB and rate > 100)
        if bad and not getattr(self, "ui_mem_warned", False):
            self.ui_mem_warned = True
            decky.logger.warning(f"інтерфейс Steam: {total} МБ, найбільший {biggest} МБ (+{rate:.0f} МБ/хв)")
            self._steamui_incident(procs)
            self._notify("AutoFPS: інтерфейс Steam роздувся",
                         f"Він займає {total / 1024:.1f} ГБ пам'яті (норма — до 1 ГБ) і може підвиснути. "
                         "Перезапусти Steam: кнопка живлення → «Перезапустити Steam»")

    def _steamui_incident(self, procs):
        """Знімок для розбору: smaps_rollup найбільшого процесу і хвіст журналу Steam UI."""
        try:
            pid = procs[0][0]
            mi = {}
            try:
                with open("/proc/meminfo") as f:
                    for ln in f:
                        k, v = ln.split(":", 1)
                        mi[k] = int(v.split()[0]) // 1024
            except (OSError, ValueError):
                pass
            parts = [f"{time.strftime('%F %T')} гра={self.appid or '-'} процеси={procs[:5]} "
                     f"вільно={mi.get('MemAvailable', '?')}МБ swap_вільно={mi.get('SwapFree', '?')}МБ"]
            for name in ("smaps_rollup",):
                try:
                    with open(f"/proc/{pid}/{name}") as f:
                        parts.append(f"--- {name}\n" + f.read())
                except OSError:
                    pass
            js = os.path.join(HOME, ".local", "share", "Steam", "logs", "webhelper_js.txt")
            try:
                with open(js, "rb") as f:
                    f.seek(max(0, os.path.getsize(js) - 20000))
                    parts.append("--- webhelper_js.txt\n" + "\n".join(
                        f.read().decode("utf-8", "ignore").splitlines()[-50:]))
            except OSError:
                pass
            with open(os.path.join(CACHE_DIR, f"steamui_incident-{int(time.time())}.txt"), "w",
                      encoding="utf-8") as f:
                f.write("\n".join(parts))
            for old in sorted(glob.glob(os.path.join(CACHE_DIR, "steamui_incident-*.txt")))[:-5]:
                os.remove(old)                   # лишаємо 5 останніх
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"steamui incident: {e!r}")

    # 1.0.5: статистика кандидатів живлення (games.json → appid → pw_stats → ключ умов → сходинка). Вибір найдешевшого
    # ДОВЕДЕНОГО профілю: профілі не впорядковані строго за економністю (War in the North: «Продуктивний» без турбо
    # 13 Вт проти 32 Вт з турбо при тих самих 60 FPS), а одиничні порівняння шумні (PoE2: 31,8 проти 35,0 Вт у сесії,
    # а в старих tdp_w — навпаки) — тому лише після кількох незалежних чистих перевірок і за помітного виграшу
    PV_WIN_S = 12           # вікно статистики (як у підборі живлення)
    PV_MIN_S = 45           # перевірка кандидата — від стількох секунд чистої гри на ньому за сесію
    PV_HELD = 0.85          # …і щонайменше стільки вікон тримають ≥ 95 % ліміту
    PV_GPU_MIN = 30         # GPU менше завантажений — меню / пауза, не гра (War in the North: GPU 0–3 %)
    PV_PROVEN = 2           # доведено — стільки незалежних (з різних сесій) успішних перевірок
    PV_GAIN_W = 1.5         # перемикаємось на дешевший лише з виграшем щонайменше стільки ват APU
    PV_LOW1_TOL = 0.90      # 1% low дешевшого — не нижче стількох від поточного…
    PV_STUT_TOL = 1.0       # …і ривків щонайбільше на стільки за хвилину більше
    PV_TRIAL_EVERY, PV_TRIAL_DAYS = 2, 1    # пауза між пробами кандидата (×n після невдалих)
    PV_W_CAP_S = 1800       # вага давніх замірів — не більше за стільки секунд (новіші важать)
    PV_CTL_WIN = 8          # контроль проби: ковзне вікно з стількох останніх 12-с вікон (≥ 4 — уже рішення;
    #                         одне випадкове слабке вікно з 8 — ще тримає, два — ні)

    def _pv_cond(self):
        """Умови статистики живлення: сходинка графіки, роздільність (рідна / 1440×900 / вибрана), множник MAKO."""
        c = self._tune_cond()
        lvl = getattr(self, "tune_level", None)
        res = c.get("res")
        if res == "manual":                      # вибрана в AutoFPS роздільність — фактичні ширина й висота
            rj = (_load_json_cached(os.path.join(CFG_DIR, "resolution.json"), {}) or {}).get(str(self.appid), "")
            res = str(rj) if re.fullmatch(r"\d+x\d+", str(rj)) else res
        return f"g{lvl if lvl is not None else '-'}|r{res}|m{c.get('mult')}"

    def _quiet_turbo_key(self):
        """Умови дозволу турбо в тихому режимі (рев'ю M8): пристрій, джерело живлення, ліміт + графіка, роздільність, MAKO."""
        return f"{self._tdp_saved_key()}|{self._pv_cond()}"

    def _pv_key(self):
        """Ключ статистики: пристрій, джерело живлення, ліміт FPS (як tdp_key) + умови."""
        return f"{self.tdp_key or self._tdp_saved_key()}|{self._pv_cond()}"

    def _pv_table(self, key=None, create=False):
        g = self.games.setdefault(str(self.appid), {}) if create else (self.games.get(str(self.appid)) or {})
        pv = g.setdefault("pw_stats", {}) if create else (g.get("pw_stats") or {})
        if not isinstance(pv, dict):
            return {}
        key = key or self._pv_key()
        return pv.setdefault(key, {}) if create else (pv.get(key) or {})

    def _pv_apu(self, lv_key, table=None):
        """Вати APU сходинки: зі статистики, інакше зі старих замірів tdp_apu (сумісність до 1.0.5)."""
        st = (table if table is not None else self._pv_table()).get(lv_key) or {}
        if st.get("apu"):
            return float(st["apu"])
        old = ((self.games.get(str(self.appid)) or {}).get("tdp_apu") or {}).get(self._tdp_apu_key(), {})
        v = old.get(lv_key) if isinstance(old, dict) else None
        return float(v) if v else None

    def _pv_tick(self, now):
        """Вікно статистики кандидата (раз на PV_WIN_S): лише чиста гра — не меню / завантаження, не завмирання, не
        перегрів, не одразу після перемикання сходинки; VRR без ліміту — ні (немає «тримає ліміт»)."""
        if self.tdp_cur is None or now - getattr(self, "pv_t", 0.0) < self.PV_WIN_S or self._vrr():
            return
        self.pv_t = now
        if getattr(self, "hot", False) and getattr(self, "pv_trial", None):
            self._pv_trial_cancel("гаряче — живленням керує захист від перегріву")   # рев'ю H2
        if getattr(self, "hung", False) or getattr(self, "hot", False) or now - self.tdp_last < 15 \
                or not getattr(self, "base", 0):
            return
        ok, med, gpu = self._perf_window(now, span=self.PV_WIN_S)
        if not ok or med is None or (gpu is not None and gpu < self.PV_GPU_MIN):
            return
        key, idx = self._pv_key(), self.tdp_cur
        v = getattr(self, "pv", None)
        if v and (v["idx"] != idx or v["key"] != key):
            self._pv_close("зміна сходинки / умов")
            v = None
        if not v:
            v = self.pv = {"idx": idx, "key": key, "t0": now, "n": 0, "held": 0, "fps": 0.0,
                           "apu": 0.0, "apu_n": 0, "sys": 0.0, "sys_n": 0}
        v["n"] += 1
        v["fps"] += float(med)
        v["held"] += 1 if med >= self.base * 0.95 else 0
        apu = self._apu_watts()
        if apu:
            v["apu"] += float(apu)
            v["apu_n"] += 1
        if not getattr(self, "ac", False):
            w, _wh, dis, _pc = self._battery_now()
            if dis and w:
                v["sys"] += float(w)
                v["sys_n"] += 1
        tr = getattr(self, "pv_trial", None)
        if tr and idx == tr["cand"]:
            # рев'ю H1/H6: контроль проби — ковзне вікно останніх PV_CTL_WIN вікон (≈ 48–60 с чистої гри) протягом УСІЄЇ
            # проби: менше PV_HELD з них тримають ≥ 95 % ліміту — назад. Стабільні 37,5 при ліміті 40 — не «просідання»
            # для порятунку живлення (> 93 %), але для проби — невдача, і на початку, і після вдалого старту
            ctl = (tr.get("win") or []) + [bool(med >= self.base * 0.95)]
            tr["win"] = ctl[-self.PV_CTL_WIN:]
            if len(tr["win"]) * self.PV_WIN_S >= self.PV_MIN_S \
                    and sum(tr["win"]) / len(tr["win"]) < self.PV_HELD:
                self._pv_trial_fail("за останні 45–60 с не тримала ліміт")
                return
        wait = getattr(self, "pv_trial_wait", None)
        if wait is not None and idx == wait and v["n"] >= 2:
            # рев'ю M1: проба — лише після чистого базового заміру на збереженому профілі, який тримає ліміт
            self.pv_trial_wait = None
            if v["held"] == v["n"]:
                self._pv_trial_start(idx)
            else:
                decky.logger.info("живлення: збережений профіль зараз не тримає ліміт — пробу дешевшого не починаю")

    def _pv_close(self, why="", fail=False):
        """Кінець перебування на сходинці: ≥ PV_MIN_S чистої гри — одна незалежна перевірка за сесію (успіх — тримала
        ліміт ≥ PV_HELD вікон і кадри не «нерівні»). fail — проба не втримала (явно невдала перевірка)."""
        v, self.pv = getattr(self, "pv", None), None
        if not v or not getattr(self, "appid", None) or not self.pw.levels:
            return None
        secs = v["n"] * self.PV_WIN_S
        if secs < self.PV_MIN_S and not fail:
            return None
        lv_key = self.pw.key(v["idx"])
        done = self.__dict__.setdefault("pv_checked", set())
        if (v["key"], lv_key) in done and not fail:
            return None                              # незалежні перевірки — одна на сесію
        done.add((v["key"], lv_key))
        st = self._smooth(v["t0"])
        verdict = C.smooth_verdict(st, self.base, strict=self._fg_strict(), min_secs=self.SM_MIN_S, mako=self._mako2())
        held = v["held"] / v["n"] if v["n"] else 0.0
        heat = getattr(self, "hot", False) or getattr(self, "thermal_owned", False)
        # рев'ю H2: перегрів (живлення знижує захист) — не вирок сходинці: вати й FPS записуємо, ok / bad — ні
        bad = fail or (not heat and (held < self.PV_HELD or verdict == "bad"))
        good = not bad and not heat and verdict is not None   # рев'ю M3: доведення — лише з заміряною плавністю
        if not bad and not good:
            done.discard((v["key"], lv_key))         # плавність ще не заміряна — без вердикту (вати записуємо)
        t = self._pv_table(v["key"], create=True)
        rec = t.setdefault(lv_key, {})

        def avg(k, val, n_win, wk="s"):
            # рев'ю (низький): вага — секунди, коли саме цей показник був відомий (APU / система окремо)
            if val is None or not n_win:
                return
            w_old, w_new = min(float(rec.get(wk) or 0), self.PV_W_CAP_S), float(n_win * self.PV_WIN_S)
            rec[k] = round((float(rec[k]) * w_old + val * w_new) / (w_old + w_new), 2) \
                if rec.get(k) is not None and w_old else round(val, 2)
        avg("apu", v["apu"] / v["apu_n"] if v["apu_n"] else None, v["apu_n"], "sa")
        avg("sys", v["sys"] / v["sys_n"] if v["sys_n"] else None, v["sys_n"], "ss")
        avg("fps", v["fps"] / v["n"] if v["n"] else None, v["n"])
        avg("held", held, v["n"])
        if st and st.get("secs"):
            avg("low1", C.smooth_low(st, self._fg_strict()), v["n"])
            avg("stut", st.get("stutters_min"), v["n"])
        rec["sa"] = int(float(rec.get("sa") or 0) + v["apu_n"] * self.PV_WIN_S)
        rec["ss"] = int(float(rec.get("ss") or 0) + v["sys_n"] * self.PV_WIN_S)
        rec["s"] = int(float(rec.get("s") or 0) + secs)
        if bad or good:
            rec["ok" if good else "bad"] = int(rec.get("ok" if good else "bad") or 0) + 1
            rec["last_ok"] = good
        rec["t"] = int(time.time())
        decky.logger.info(f"живлення {self.pw.label(v['idx'])}: перевірка "
                          f"{'вдалась' if good else 'не вдалась' if bad else 'без вердикту (плавність не заміряна)'} "
                          f"({secs} с, ліміт тримався {held:.0%}, APU {rec.get('apu', '—')} Вт, плавність "
                          f"{verdict or '—'}{', ' + why if why else ''}) — успішних {rec.get('ok', 0)}")
        self._pv_trial_settle(lv_key, good)
        self._save_games_bg()
        return good

    def _pv_proven(self, rec):
        return bool(rec) and int(rec.get("ok") or 0) >= self.PV_PROVEN and bool(rec.get("last_ok")) \
            and float(rec.get("held") or 0) >= self.PV_HELD

    def _pv_smooth_ok(self, cand, ref):
        """Дешевший не гірший за плавністю: 1% low не нижче PV_LOW1_TOL від поточного, ривків не більше на PV_STUT_TOL."""
        if cand.get("low1") is not None and ref.get("low1") is not None \
                and float(cand["low1"]) < float(ref["low1"]) * self.PV_LOW1_TOL:
            return False
        return not (cand.get("stut") is not None and ref.get("stut") is not None
                    and float(cand["stut"]) > float(ref["stut"]) + self.PV_STUT_TOL)

    def _pv_best(self, idx):
        """Найдешевший ДОВЕДЕНИЙ кандидат замість сходинки idx (у межах тихого режиму): (сходинка, виграш Вт APU) або
        None. Доведений — PV_PROVEN незалежних успішних перевірок, остання теж успішна; виграш ≥ PV_GAIN_W; плавність
        не гірша. Турбо CPU, що додає вати без помітної користі, так і «вимикається»: дешевший той самий профіль без нього."""
        t = self._pv_table()
        ref_key = self.pw.key(idx)
        ref_w = self._pv_apu(ref_key, t)
        if not ref_w:
            return None
        ref = t.get(ref_key) or {}
        best = None
        for j in self._quiet_allowed():
            if j == idx:
                continue
            rec = t.get(self.pw.key(j)) or {}
            w = self._pv_apu(self.pw.key(j), t)
            if not w or not self._pv_proven(rec) or ref_w - w < self.PV_GAIN_W or not self._pv_smooth_ok(rec, ref):
                continue
            if best is None or w < best[2]:
                best = (j, ref_w - w, w)
        return (best[0], round(best[1], 1)) if best else None

    def _pv_trial_cand(self, idx):
        """Кандидат на коротку пробу: за замірами APU дешевший щонайменше на PV_GAIN_W, ще не доведений, без перегріву
        й пауза між пробами минула (×n після невдалих)."""
        t = self._pv_table()
        ref_w = self._pv_apu(self.pw.key(idx), t)
        if not ref_w:
            return None
        best = None
        for j in self._quiet_allowed():
            if j == idx:
                continue
            k = self.pw.key(j)
            rec = t.get(k) or {}
            w = self._pv_apu(k, t)
            if not w or ref_w - w < self.PV_GAIN_W or self._pv_proven(rec):
                continue
            m = rec.get("trial")
            if isinstance(m, dict) and not C.mark_due(m, self._sess_n(), time.time(), self.PV_TRIAL_EVERY,
                                                      self.PV_TRIAL_DAYS):
                continue
            if best is None or w < best[1]:
                best = (j, w)
        return best[0] if best else None

    def _pv_trial_start(self, idx):
        """Коротка проба дешевшого кандидата (одна проба за сесію, як пробний спуск): не втримає — одразу назад."""
        if not self._probe_allowed():
            return False
        c = self._pv_trial_cand(idx)
        if c is None:
            return False
        t = self._pv_table(create=True)
        rec = t.setdefault(self.pw.key(c), {})
        m = rec.get("trial") if isinstance(rec.get("trial"), dict) else {"n": 0}
        rec["trial"] = {"t": int(time.time()), "s": self._sess_n(), "n": max(1, int(m.get("n") or 1))}
        gain = (self._pv_apu(self.pw.key(idx), t) or 0) - (self._pv_apu(self.pw.key(c), t) or 0)
        # рев'ю H3: проба прив'язана до умов (ключ) і покоління керування живленням — після зміни умов недійсна
        self.pv_trial = {"cand": c, "from": idx, "key": self._pv_key(), "gen": getattr(self, "_tdp_gen", 0)}
        self.sess_probe = True
        self.tdp_state = "settled"
        decky.logger.info(f"живлення: проба {self.pw.label(c)} — за замірами на {gain:.1f} Вт APU дешевше за "
                          f"{self.pw.label(idx)}; не втримає ліміт — одразу назад")
        self._tdp_set(c, f"(проба дешевшого: −{gain:.1f} Вт APU)")
        return True

    def _pv_trial_cancel(self, why):
        """Проба недійсна (умови / керування змінились, перегрів) — без підвищення живлення і без вироку кандидату."""
        if getattr(self, "pv_trial", None):
            decky.logger.info(f"живлення: пробу дешевшого скасовано — {why}")
        self.pv_trial = None
        self.pv_trial_wait = None

    def _pv_trial_fail(self, why="не втримала ліміт"):
        """Проба дешевшого не втримала ліміт — назад одразу; наступна проба цього кандидата — рідше. Рев'ю H2/H3: при
        перегріві (або коли температурна стеля / тихий режим не дозволяють збережене) живлення не підвищуємо, а
        застарілу пробу (інші умови / керування) лише скасовуємо."""
        tr = getattr(self, "pv_trial", None)
        if not tr:
            return False
        if tr.get("key") != self._pv_key() or tr.get("gen") != getattr(self, "_tdp_gen", 0) \
                or self.tdp_cur != tr["cand"]:
            self._pv_trial_cancel("умови або сходинка вже інші")
            return False
        if getattr(self, "hot", False) or getattr(self, "thermal_owned", False):
            self._pv_trial_cancel("гаряче — живленням керує захист від перегріву")   # не вирок кандидату
            return False
        self.pv_trial = None
        k = self.pw.key(tr["cand"])
        if getattr(self, "pv", None) and self.pv.get("idx") == tr["cand"]:
            self._pv_close(f"проба: {why}", fail=True)
        else:                                        # рев'ю M4: явна невдача і без жодного вікна
            rec0 = self._pv_table(create=True).setdefault(k, {})
            rec0["bad"], rec0["last_ok"] = int(rec0.get("bad") or 0) + 1, False
        rec = self._pv_table(create=True).setdefault(k, {})
        m = rec.get("trial") if isinstance(rec.get("trial"), dict) else {}
        rec["trial"] = {"t": int(time.time()), "s": self._sess_n(), "n": min(C.MARK_MAX_MULT, int(m.get("n") or 1) + 1)}
        self.tdp_rescued = True
        self.tdp_state = "settled"
        back = self._tdp_clamp(tr["from"])           # тихий режим / температурна стеля — не обходимо
        if back <= self.tdp_cur:
            self.pv_note = f"Пробував {self.pw.label(tr['cand'])} — не втримав ліміт ({why})"
            decky.logger.info(f"живлення: {self.pv_note}; стеля тихого режиму / температури — живлення не підвищую")
            self._save_games_bg()
            return False
        self._tdp_set(back, "(проба дешевшого не втримала — повертаю)")
        self.pv_note = (f"Пробував {self.pw.label(tr['cand'])} — не втримав ліміт ({why}), "
                        f"повернув {self.pw.label(back)}")
        decky.logger.info(f"живлення: {self.pv_note}")
        self.tdp_samples = []
        return True

    def _pv_trial_settle(self, lv_key, good):
        """Проба вдалась: кандидат доведений (PV_PROVEN перевірок) і дешевший — запам'ятати його для гри; ще ні — без
        змін (наступна сесія — збережене, повторна проба після паузи)."""
        tr = getattr(self, "pv_trial", None)
        if not tr or self.pw.key(tr["cand"]) != lv_key or not good:
            return
        pick = self._pv_best(tr["from"])
        if pick and pick[0] == tr["cand"]:
            self.pv_trial = None
            self._pv_switch(tr["from"], tr["cand"], pick[1], save_only=True)

    def _pv_switch(self, frm, to, gain, save_only=False):
        """Перейти на доведено дешевший профіль (журнал і картка «Остання гра»). Рев'ю H4: вибір — окремо за повним ключем
        умов (pw_pick), базове збережене живлення (tdp) не перезаписуємо: інші умови (роздільність, графіка, MAKO) — свої
        перевірки; на кожному старті вибір перевіряється знову за статистикою саме цих умов."""
        g = self.games.setdefault(str(self.appid), {})
        g.setdefault("pw_pick", {})[self._pv_key()] = self.pw.key(to)
        lf, lt = self.pw.levels[frm], self.pw.levels[to]
        if lf.get("boost") and not lt.get("boost") and lf.get("profile") == lt.get("profile"):
            self.pv_note = f"Турбо CPU вимкнено: без нього ліміт тримається, а APU споживає на {gain:.1f} Вт менше"
        else:
            self.pv_note = (f"Живлення: {self.pw.label(to)} замість {self.pw.label(frm)} — ліміт тримається, "
                            f"APU на {gain:.1f} Вт менше")
        decky.logger.info(f"живлення: {self.pv_note} (доведено {self.PV_PROVEN}+ перевірками)")
        if not save_only:
            self.tdp_state = "settled"
            self._tdp_set(to, f"(доведено дешевше: −{gain:.1f} Вт APU)")
        self._save_games()

    def _pv_end(self):
        """Кінець гри: закрити перебування на сходинці (одна перевірка за сесію)."""
        self._pv_close("кінець гри")
        self.pv_trial = None
        self.pv_trial_wait = None

    def _not_cheaper(self, nxt):
        """Нижча сходинка за замірами потужності APU не економить ≥0,5 Вт — тоді лишаємо запас FPS.
        0.95: за APU (hwmon amdgpu), а не за батареєю — та шумна (яскравість, решта системи) і мовчить на зарядці."""
        ws = ((self.games.get(str(self.appid)) or {}).get("tdp_apu") or {}).get(self._tdp_apu_key(), {})
        wc = ws.get(self.pw.key(self.tdp_cur)) if self.tdp_cur is not None else None
        wn = ws.get(self.pw.key(nxt)) if nxt >= 0 else None
        return bool(wc and wn and wn >= wc - 0.5)

    def _boost_maybe(self):
        """1.0.5 (рев'ю H5): A/B турбо — раз за сесію і лише коли відомі фактичні умови (ліміт FPS, множник), а не на
        старті гри з base=0: інакше ключ умов не збігався з оцінкою наприкінці, і A/B ніколи не навчався."""
        if getattr(self, "boost_tried", True) or not getattr(self, "base", 0):
            return
        self.boost_tried = True
        self._boost_begin(getattr(self, "boost_mode", "full"))

    def _boost_begin(self, mode="full"):
        """Турбо CPU A/B: лише у грі з упором у GPU (за підбором графіки), коли живленням не керуємо.
        Сесії по черзі з турбо і без; далі — краще для цієї гри (FPS вищий або той самий і холодніше)."""
        self.boost_variant = None
        if not self.settings.get("boost_ab") or mode == "safe" or not self.pw.available or \
                not getattr(self.pw, "boost_ok", False) or getattr(self, "power_user", False):
            return
        if self._quiet() != "off":
            return                               # тихий режим: турбо лише для упору в процесор (підбір живлення)
        e = self._tune_entry() or {}
        if e.get("bound") != "gpu" or self._tdp_wanted() != "off":
            return                               # живленням (і турбо) уже керує підбір сходинок
        ab = self.games.setdefault(str(self.appid), {}).setdefault("boost", {"on": [], "off": []})
        pick = ab.get("pick")
        if pick and ab.get("pick_cond") not in (None, self._boost_cond()):
            # 1.0.5: вибір турбо прив'язаний до умов (роздільність, графіка, MAKO, ліміт) — умови інші: не підтверджено,
            # порівнюємо знову (старі оцінки інших умов _boost_decide не змішує)
            decky.logger.info(f"турбо CPU: вибір «{pick}» був для інших умов ({ab.get('pick_cond')}) — перевіряю знову")
            ab.pop("pick", None)
            pick = None
        cur_c = self._boost_cond()
        n_on = sum(1 for x in ab["on"] if x.get("cond") == cur_c)
        n_off = sum(1 for x in ab["off"] if x.get("cond") == cur_c)
        # рев'ю H8: без даних першим — «з турбо» (як було без A/B), а не вимкнене турбо
        want = pick or ("on" if n_on <= n_off else "off")
        self.boost_variant = want
        self.boost_cond0 = cur_c                 # умови цієї оцінки — зафіксовано на початку
        self.boost_target = getattr(self, "base", None)
        self.boost_win = []
        tdp = self.pw.tdp

        def job():
            out = (tdp._run("get-cpu-boost-state") or "").split()
            cur = out[-1] if out else None
            target = "disabled" if want == "off" else "enabled"
            if cur and cur != target and not getattr(self, "stopping", False):
                self._remember_orig("boost", cur)
                if tdp._run("set-cpu-boost-state", target) is not None:
                    self._boost_io = (target, cur)
                    decky.logger.info(f"турбо CPU: {cur} → {target} (порівняння для гри з упором у GPU)")
                else:
                    self._forget_orig("boost")
        self._run_io(job)

    def _boost_restore_job(self):
        """У потоці io: турбо як було до A/B; запис забуваємо лише після успіху."""
        st, self._boost_io = getattr(self, "_boost_io", None), None
        if not st:
            return
        want, orig = st
        out = (self.pw.tdp._run("get-cpu-boost-state") or "").split()
        cur = out[-1] if out else None
        if cur is None:
            return
        if cur != want or self.pw.tdp._run("set-cpu-boost-state", orig) is not None:
            self._forget_orig("boost")

    def _boost_end(self):
        var = getattr(self, "boost_variant", None)
        if not var:
            return
        self.boost_variant = None
        self._run_io(self._boost_restore_job)
        win = getattr(self, "sess_win", None) or getattr(self, "boost_win", None) or []
        if len(win) < 30:
            decky.logger.info(f"турбо CPU: замало вікон гри ({len(win)}) — оцінку не записую")
            return
        if getattr(self, "boost_cond0", None) and self.boost_cond0 != self._boost_cond():
            decky.logger.info(f"турбо CPU: умови змінились посеред сесії ({self.boost_cond0} → {self._boost_cond()}) — "
                              "оцінку не записую")
            return
        temp = (getattr(self, "telemetry", {}) or {}).get("temp")
        score = {"avg": round(sum(a for a, _p, _w in win) / len(win), 1),
                 "p5": round(sum(p for _a, p, _w in win) / len(win), 1), "temp": temp,
                 "cond": getattr(self, "boost_cond0", None) or self._boost_cond(),
                 "target": getattr(self, "boost_target", None) or getattr(self, "base", None)}
        apu = (getattr(self, "sess", None) and self.sess.perf_summary().get("soc_w")) or None
        if apu:
            score["apu"] = round(float(apu), 2)      # 1.0.5: вати APU сесії — користь турбо на додатковий ват
        ab = self.games.setdefault(str(self.appid), {}).setdefault("boost", {"on": [], "off": []})
        ab[var] = (ab.get(var, []) + [score])[-8:]
        if not ab.get("pick"):
            pick = self._boost_decide(ab, score["cond"])
            if pick:
                ab["pick"], ab["pick_cond"] = pick, score["cond"]
                why = self._boost_why(ab, score["cond"]) if pick == "off" else ""
                self.boost_note = ("Турбо CPU вимкнено для цієї гри" + (f": {why}" if why else ": без нього не гірше")
                                   if pick == "off" else "Турбо CPU цій грі допомагає — лишаю увімкненим")
                self._notify("AutoFPS: турбо CPU",
                             "Без турбо ця гра йде не гірше — вимикаю його для неї (холодніше, тихіше)"
                             if pick == "off" else "Турбо CPU цій грі допомагає — лишаю увімкненим")
        self._save_games()

    BOOST_FPS_PER_W = 0.5   # 1.0.5: турбо корисне, якщо дає щонайменше стільки FPS на кожен додатковий ват APU…
    BOOST_P5_GAIN = 1.05    # …або просідання (p5) кращі щонайменше на 5 %
    BOOST_HOLD = 0.97       # варіант «тримає ціль»: середній FPS сесії ≥ стільки від ліміту

    def _boost_cond(self):
        """Умови оцінки турбо CPU: джерело живлення, ліміт FPS на екрані, множник MAKO, сходинка графіки, роздільність."""
        return (f"{(getattr(self, 'device', None) or {}).get('id', '')}:{'ac' if self.ac else 'bat'}:{self._out_fps()}:"
                f"{max(1, self.mult)}|{self._pv_cond()}")

    @staticmethod
    def _boost_split(ab, cond=None):
        on, off = ab.get("on", []), ab.get("off", [])
        if cond is None:
            conds = {x.get("cond") for x in on} & {x.get("cond") for x in off}
            cond = max(conds, key=lambda c: min(sum(1 for x in on if x.get("cond") == c),
                                                sum(1 for x in off if x.get("cond") == c)), default=None)
        return [x for x in on if x.get("cond") == cond], [x for x in off if x.get("cond") == cond]

    @staticmethod
    def _boost_m(xs, k):
        v = [x[k] for x in xs if x.get(k) is not None]
        return sum(v) / len(v) if v else None

    @classmethod
    def _boost_decide(cls, ab, cond=None):
        """Турбо CPU за порівнянням сесій з ним і без (≥ 2 кожних, ті самі умови). Без турбо не гірше за середнім FPS
        (≥ 98 %) і просіданнями — вимикаємо (менше Вт і °C). 1.0.5: і коли турбо додає вати APU (≥ 1,5 Вт), а на кожен
        додатковий ват дає менше BOOST_FPS_PER_W FPS і просідання не кращі на 5 % — без помітної користі (GPU-bound:
        турбо забирає спільний бюджет APU у відеокарти)."""
        on, off = cls._boost_split(ab, cond)
        if len(on) < 2 or len(off) < 2:
            return None
        m = cls._boost_m
        # рев'ю H7: спершу — чи варіант тримає ціль (ліміт FPS сесії): той, що не тримає, не виграє в того, що тримає,
        # хоч би скільки ват заощаджував
        tg = m(on + off, "target")
        if tg:
            h_on, h_off = m(on, "avg") >= tg * cls.BOOST_HOLD, m(off, "avg") >= tg * cls.BOOST_HOLD
            if h_on != h_off:
                return "on" if h_on else "off"
        if m(off, "avg") >= m(on, "avg") * 0.98 and m(off, "p5") >= m(on, "p5") * 0.95:
            return "off"
        if not tg or not h_on:
            # старі оцінки без цілі — ефективність без перевірки утримання ні; рев'ю-3 H7: обидва НЕ тримають ціль —
            # ефективність на ват не порівнюємо (вимкнене турбо, що дає помітно менше FPS, — це втрата FPS, не економія)
            return "on"
        w_on, w_off = m(on, "apu"), m(off, "apu")
        if w_on is not None and w_off is not None and w_on - w_off >= 1.5:
            gain = (m(on, "avg") - m(off, "avg")) / (w_on - w_off)
            if gain < cls.BOOST_FPS_PER_W and m(on, "p5") < m(off, "p5") * cls.BOOST_P5_GAIN:
                return "off"
        return "on"

    @classmethod
    def _boost_why(cls, ab, cond):
        """Чому турбо вимкнено — для журналу й картки: скільки ват воно додавало і що давало."""
        on, off = cls._boost_split(ab, cond)
        m = cls._boost_m
        w_on, w_off = m(on, "apu"), m(off, "apu")
        if w_on is None or w_off is None or w_on - w_off < 0.5:
            return ""
        return f"+{w_on - w_off:.1f} Вт APU, а FPS {m(on, 'avg') or 0:.0f} проти {m(off, 'avg') or 0:.0f} без нього"

    def _tdp_label(self):
        return self.pw.label(self.tdp_cur)

    RESTORE_FILE = os.path.join(CFG_DIR, "restore_on_start.json")

    _ORIG_LOCK = __import__("threading").Lock()

    def _remember_orig(self, kind, snap):
        """Оригінал живлення / частоти GPU — і на диск: якщо плагін перезапуститься посеред
        гри, при старті він поверне систему як було, а не лишить «тихий» профіль чи 1900 МГц."""
        with self._ORIG_LOCK:
            d = _load_json(self.RESTORE_FILE, {})
            d.setdefault(kind, snap)
            _save_json(self.RESTORE_FILE, d)

    def _forget_orig(self, kind):
        with self._ORIG_LOCK:
            d = _load_json(self.RESTORE_FILE, {})
            if d.pop(kind, None) is not None:
                _save_json(self.RESTORE_FILE, d)

    def _restore_after_restart(self):
        d = _load_json(self.RESTORE_FILE, {})
        disp = d.pop("display", None)
        if disp is not None:
            # ліміт/VRR «як було до гри» — повернемо після гри (а не наш ліміт як «оригінал»)
            self.disp_orig = disp
        if not d:
            return
        try:
            if d.get("power") and self.pw.available:
                self.pw.restore(d["power"])
            if d.get("gpu") and self.gc.available:
                self.gc.restore(d["gpu"])
            if d.get("boost") and self.pw.available:
                self.pw.tdp._run("set-cpu-boost-state", d["boost"])   # плагін упав посеред A/B турбо
            if d.get("sched") and self.pw.tdp.cli:
                # плагін упав посеред гри з LAVD (експеримент до 0.87) — повертаємо як було
                self.pw.tdp._run("set-cpu-scheduler", d["sched"])
            decky.logger.info(f"після перезапуску плагіна повернуто: {d}")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"відновлення після перезапуску: {e}")
        _save_json(self.RESTORE_FILE, {"display": disp} if disp is not None else {})

    # Живлення (steamosctl) — лише в потоці self.io, по черзі (FIFO): «як було» знімається першою
    # задачею сесії і живе в потоці io (self._tdp_snap); цикл подій бачить лише свої наміри
    # (tdp_cur / tdp_state). Повільний steamos-manager після сну не «підвішує» меню Decky.

    def _tdp_set(self, i, why=""):
        i = max(0, min(len(self.pw.levels) - 1, int(i)))
        first = self.tdp_orig is None
        if not first and i == self.tdp_cur:
            self.tdp_last = time.time()
            return
        if first:
            self.tdp_orig = {}                      # «керуємо»; сам знімок — у потоці io
            self._tdp_gen = getattr(self, "_tdp_gen", 0) + 1
        gen, pw = getattr(self, "_tdp_gen", 0), self.pw
        if i != self.tdp_cur and getattr(self, "pv", None):
            self._pv_close("перемикання сходинки")   # 1.0.5 (рев'ю M2): плавність і вати — саме цієї сходинки
        if i != self.tdp_cur:
            self._sm_mark("power")              # плавність на новій сходинці — з цієї миті
            self.tdp_change_t = time.time()     # і вікна заміру графіки — теж (0.95)
        self.tdp_cur, self.tdp_last = i, time.time()

        def give_up(why_log, power_user=False):
            (decky.logger.info if power_user else decky.logger.warning)(why_log)

            def back():
                if getattr(self, "_tdp_gen", 0) != gen:
                    return                          # уже інша сесія керування
                self.tdp_state, self.tdp_orig, self.tdp_cur = "off", None, None
                if power_user:
                    self.power_user = True
            self._on_loop(back)

        def job():
            if first:
                self._tdp_snap = None
                snap = pw.snapshot() or {}
                if pw.kind == "profiles" and not snap.get("profile"):
                    snap = pw.snapshot() or {}
                if pw.kind == "profiles" and not snap.get("profile"):
                    give_up("живлення: поточний профіль не прочитано — не керую (щоб повернути як було)")
                    return
                if snap.get("profile") == "custom":
                    # гравець виставив власний TDP у швидкому меню Steam — не перебиваємо
                    give_up("профіль custom (TDP гравця) — живленням не керую", power_user=True)
                    return
                o = _load_json(self.RESTORE_FILE, {}).get("boost")
                if o and isinstance(snap, dict) and "boost" in snap:
                    snap["boost"] = o                # A/B турбо вже змінив його — «як було» = до A/B
                self._tdp_snap = snap
                self._remember_orig("power", snap)   # на диск ДО зміни (страховка після падіння)
            elif getattr(self, "_tdp_snap", None) is None:
                return                              # знімка немає (не прочитано) — без відкату не міняємо
            if getattr(self, "stopping", False) or getattr(self, "_tdp_gen", 0) != gen:
                return                              # 1.0: плагін вивантажують / уже інша сесія керування
            if pw.apply(i):
                decky.logger.info(f"живлення → {pw.label(i)} {why}")
        self._run_io(job)

    def _tdp_restore(self):
        orig = getattr(self, "tdp_orig", None)
        if orig is not None and self.pw.available:
            lv = self.pw.levels[self.tdp_cur] if self.tdp_cur is not None and \
                0 <= self.tdp_cur < len(self.pw.levels) else {}
            ours, pw = lv.get("profile"), self.pw

            def job():
                snap = getattr(self, "_tdp_snap", None) or orig or None
                self._tdp_snap = None
                if not snap:
                    return                          # знімка не було — нічого й не міняли
                try:
                    cur = pw.current_profile() if ours else None
                except Exception:  # noqa: BLE001
                    cur = None
                if ours and cur not in (None, ours):
                    # профіль уже змінив Steam (профіль гри / глобальний) чи гравець — не перебиваємо
                    decky.logger.info(f"живлення змінено ззовні ({cur}) — не повертаю {snap}")
                else:
                    pw.restore(snap)
                    decky.logger.info(f"живлення повернуто: {snap}")
                self._forget_orig("power")
            self._run_io(job)
        elif orig is not None:
            self._tdp_drop()
        self.tdp_orig = None

    def _tdp_drop(self):
        """Живлення змінив гравець — наш знімок «як було» більше не повертаємо."""
        self.tdp_orig = None

        def job():
            self._tdp_snap = None
            self._forget_orig("power")
        self._run_io(job)

    def _tdp_current_index(self):
        """Сходинка, що стоїть зараз (профіль Lenovo + турбо) — коли живленням керував не AutoFPS."""
        try:
            snap = self.pw.snapshot() or {}
        except Exception:  # noqa: BLE001
            return None
        if "watts" in snap:
            return self.pw.index_of(snap["watts"]) if snap.get("watts") else None
        prof, b = snap.get("profile"), snap.get("boost")
        same = [i for i, lv in enumerate(self.pw.levels) if lv.get("profile") == prof]
        if len(same) == 1:
            # профіль без турбо-двійника (low-power — лише без турбо): турбо не порівнюємо — знімок
            # {"low-power", boost "enabled"} інакше не збігся б ні з чим, і стеля «піднімала» б гравця
            return same[0]
        for i in same:
            lv = self.pw.levels[i]
            if lv.get("boost") is None or b is None \
                    or lv["boost"] == (str(b).lower() in ("enabled", "true", "1")):
                return i
        return None

    def _tdp_saved_key(self):
        out = "vrr" if self._vrr() else self._out_fps()
        tv = f":tv{self.device.get('max_hz')}" if self.device.get("tv") else ""
        return f"{self.device['id']}{tv}:{'ac' if self.ac else 'bat'}:{out}"

    def _level_key(self, quiet=True):
        """Ключ збереженого рівня FPS: на телевізорі — окремий (інша частота, без VRR); у тихому режимі — теж
        окремий (0.95): на тихому живленні гра тримає менше, і цей рівень не має діяти без тихого режиму.
        quiet=False — спільний ключ (до 0.95 рівень тихого режиму писався саме туди)."""
        k = str(self.appid)
        if self.device.get("tv"):
            return f"{k}@tv{self.device.get('max_hz')}"
        q = self._quiet() if quiet else "off"
        return f"{k}@{q}" if q != "off" else k

    def _saved_level(self):
        """Збережений рівень FPS: з ключа тихого режиму, а якщо там рівня ще немає — зі спільного (до 0.95)."""
        key = self._level_key()
        g = self.games.get(key) or {}
        if g.get("base") is None:
            old = self.games.get(self._level_key(quiet=False)) or {}
            if old.get("base") is not None:
                return old
        return g

    def _tdp_begin(self):
        """Рівень FPS зафіксовано — починаємо (або відновлюємо) підбір живлення."""
        if getattr(self, "power_user", False):
            self.tdp_state = "off"           # гравець сам вибрав профіль у цій грі
            return
        want = self._tdp_wanted()
        if want != "off" and getattr(self, "boost_variant", None):
            self.boost_variant = None            # живлення (і турбо) тепер веде підбір — A/B турбо без оцінки
            self._run_io(self._boost_restore_job)
        self.thermal_from = None                 # живлення вирішуємо заново — повертати «max» після перегріву не треба
        if want != "off":
            self.thermal_owned = False           # далі керує підбір живлення, не захист від перегріву
        elif getattr(self, "thermal_owned", False) and getattr(self, "hot", False):
            return                               # ще гаряче — лишаємо знижене живлення
        self.tdp_samples = []
        self.tdp_floor = -1
        self.tdp_ref = None
        self.tdp_good = self.tdp_edge = 0
        self._pv_trial_cancel("керування живленням починається знову (ліміт, джерело живлення чи режим)")   # рев'ю H3
        # профіль custom (TDP гравця) перевіряє перша задача _tdp_set у потоці io (знімок)
        q = self._quiet()
        qc = self._qgame().get("quiet_turbo_cond")
        # минулого разу без турбо ціль не трималась (упор у процесор); 1.0.5: лише за тих самих умов (пристрій, джерело
        # живлення, ліміт, графіка, роздільність, MAKO) — інакше не підтверджено, і турбо знову лише через підйом
        # живлення при упорі в CPU. Рев'ю M7: щоразу заново (умови могли змінитись посеред сесії)
        self.quiet_turbo = bool(q != "off" and self._qgame().get("quiet_turbo")
                                and getattr(self, "game_bound", None) != "gpu" and qc in (None, self._quiet_turbo_key()))
        if want == "off" and q != "off" and self.tuning and not self._vrr():
            # тихий режим: графіку міряємо на рівні тихого режиму і на зарядці — інакше підбір на профілі
            # гравця (8 Вт low-power чи 23 Вт + турбо) дав би графіку не для тихого живлення
            want = "max"
        if want == "off":
            if self.tdp_state != "off":
                self._tdp_restore()
                self.tdp_cur = None
            self.tdp_state = "off"
            if q != "off":
                self._quiet_hold_only()      # профіль гравця — але не вище стелі тихого режиму
            return
        if want == "auto" and self.tuning:
            want = "max"          # графіка міряється на одній сходинці (повна / тихого режиму), тихіше — після
        if want == "max":
            hold = self._quiet_hold_level()
            self.tdp_state = "max"
            if q == "max_quiet" and self.tuning and self._quiet_pair_idx() is None:
                # пара: графіку підбираємо на «Збалансований без турбо»; probe — потім пробний спуск нижче
                self._quiet_set_pair(hold, probe=True)
                self._save_games()
            full = ("найтихіша сходинка пари" if q == "max_quiet" else "стеля тихого режиму") \
                if q != "off" and (q == "max_quiet" or self._quiet_capped()) else "повна потужність"
            self._tdp_set(hold, f"(підбір графіки — {full})" if self.tuning
                          else f"(MAKO, база < 40 — {full}" + (", рівність бази — графікою)" if q != "off"
                                                              else " для рівних кадрів)") if self._fg_strict()
                          else f"(зарядка — {full})")
            return
        self.tdp_key = self._tdp_saved_key()
        if getattr(self, "sess_tdp_key", None) is None:
            self.sess_tdp_key = self.tdp_key     # 0.96: перший ключ сесії — проба лише з ним
        if q == "max_quiet" and self._quiet_pair_idx() is not None:
            # пара «графіка + живлення» — одразу з неї, без підбору на максимумі. Пара підбору графіки
            # (probe) ще не перевіряла тихіші сходинки — пробний спуск від неї (легка гра — до «Тихий»)
            idx = self._tdp_clamp(self._quiet_pair_idx())
            probe = bool((self._qgame().get("quiet_pair") or {}).get("probe"))
            if not probe and want == "auto" and self._tdp_probe_start(idx):
                return                       # 0.96: пара перевірена, але давно — пробний спуск на сходинку
            down = probe and want == "auto" and self._tdp_down(idx) is not None
            self.tdp_state = "descending" if down else "settled"
            self._tdp_set(idx, "(тихий режим: пара для цієї гри" +
                          (", пробую тихіше)" if self.tdp_state == "descending" else ")"))
            return
        saved = self._qgame().get("tdp", {}).get(self.tdp_key)
        idx = self.pw.index_of(saved) if saved is not None else None
        top = self._tdp_top()
        if idx is not None:
            self.tdp_state = "settled"
            lim = self._tdp_clamp(idx)       # збережене з турбо / вище стелі — не обходить тихий режим
            if lim == idx and want == "auto":
                pick = self._pv_best(lim)    # 1.0.5: доведено дешевший профіль (2+ незалежні перевірки)
                if pick:
                    self._pv_switch(lim, pick[0], pick[1])
                    return
                if self._pv_trial_cand(lim) is not None and self._probe_allowed():
                    self.pv_trial_wait = lim         # рев'ю M1: проба — після чистого базового заміру на збереженому
                    self._tdp_set(lim, "(збережене для цієї гри)")
                    return
            if lim == idx and self._tdp_probe_start(lim):
                return
            self._tdp_set(lim, "(збережене для цієї гри)" if lim == idx else
                          f"(збережене {self.pw.label(idx)} — обмежено тихим режимом)")
        else:
            self.tdp_state = "descending"
            self._tdp_set(top, "(старт підбору)")

    def _probe_allowed(self):
        """Пробний спуск (живлення АБО частота GPU) — щонайбільше один за сесію і лише на початку: не після зниження
        рівня, підйому живлення, перегріву, і не з ключем, що змінився посеред сесії (рівень FPS / зарядка — _lock →
        _tdp_begin з новим _tdp_saved_key)."""
        first = getattr(self, "sess_tdp_key", None)
        return not (getattr(self, "sess_probe", False) or int(getattr(self, "session_drops", 0) or 0)
                    or getattr(self, "tdp_rescued", False) or getattr(self, "hot", False)
                    or (first is not None and first != self.tdp_key))

    def _probe_active(self):
        return bool((getattr(self, "tdp_probe", None) and self.tdp_state == "descending")
                    or getattr(self, "gpu_probe_from", None) is not None
                    or getattr(self, "pv_trial", None))     # 1.0.5: проба дешевшого — теж проба (арбітр)

    def _tdp_probe_start(self, idx):
        """0.96: збережене живлення лише росло (спуску назад не було). Раз на PROBE_EVERY довгих сесій, що тримали ціль
        із запасом, — пробний спуск на ОДНУ сходинку: не втримає — назад (і наступна проба рідше)."""
        name = f"tdp:{self.tdp_key}"
        d1 = self._tdp_down(idx)
        if d1 is None or not self._probe_allowed() or not self._probe_due(name):
            return False
        m = (self._pv_table().get(self.pw.key(d1)) or {}).get("trial")
        if isinstance(m, dict) and not C.mark_due(m, self._sess_n(), time.time(), self.PV_TRIAL_EVERY, self.PV_TRIAL_DAYS):
            return False                         # 1.0.5 (рев'ю M5): пауза проби цієї сходинки діє і для пробного спуску
        d2 = self._tdp_down(d1)
        self.tdp_state = "descending"
        self.tdp_floor = d2 if d2 is not None else -1      # не нижче за одну сходинку
        self.tdp_probe, self.tdp_probe_from = name, idx
        self.sess_probe = True               # одна проба за сесію (живлення або частота GPU) — ефект відноситься до неї
        self._probe_reset(name)
        decky.logger.info(f"живлення: {self.PROBE_EVERY}+ довгих сесій із запасом — пробний спуск з {self.pw.label(idx)}")
        self._tdp_set(idx, "(збережене — пробую на сходинку тихіше)")
        return True

    def _tdp_save(self):
        if not self.appid or self.tdp_cur is None:
            return
        if getattr(self, "tuning", False):
            return                          # 0.95: іде підбір графіки — сходинка тимчасова, не властивість гри
        g = self.games.setdefault(str(self.appid), {})
        key = self.tdp_key or self._tdp_saved_key()
        eco = g.get("eco") or {}
        if eco.get("state") == "trial" and eco.get("t", 0) > self.game_started and self._bat_key(key):
            return                          # економ увімкнено під час цієї гри — підбір з наступного запуску
        g.setdefault("tdp", {})[key] = self.pw.key(self.tdp_cur)
        if self._quiet() == "max_quiet" and not getattr(self, "quiet_temp", False):
            self._quiet_set_pair(self.tdp_cur)          # пара «графіка + живлення» для наступного запуску
        self._save_games()

    def _tdp_rescue(self):
        """FPS просів, а живлення знижено нами — спершу додаємо потужність, а не знижуємо FPS.
        Тихий режим: max_quiet — графіка нижче з наступного запуску, зараз сходинка вгору лише в межах
        м'якої стелі (не запам'ятовуємо); на мінімальній графіці — сходинка вгору й нова пара."""
        if getattr(self, "pv_trial", None) and self.tdp_cur is not None:
            return self._pv_trial_fail()             # 1.0.5: проба дешевшого — назад на збережене
        if getattr(self, "tdp_probe", None) and self.tdp_state == "descending" and self.tdp_cur is not None:
            # 0.96: пробний спуск не втримав — живлення назад одразу, незалежно від навантаження GPU (інакше монітор
            # знизив би рівень FPS, а арбітр — графіку). Гаряче — пробу скасовано (живлення веде захист від перегріву)
            name, back = self.tdp_probe, getattr(self, "tdp_probe_from", None)
            self.tdp_probe = None
            self._probe_result(name, False)
            if getattr(self, "hot", False):
                self.tdp_state = "settled"
                decky.logger.info("живлення: пробний спуск скасовано — гаряче")
                return False
            if back is None or back <= self.tdp_cur:
                back = self._tdp_up(self.tdp_cur)
            self.tdp_rescued = True
            self.tdp_state = "settled"
            if back is not None and back != self.tdp_cur:
                self._tdp_set(back, "(пробний спуск не втримав — повертаю)")
            decky.logger.info(f"живлення: пробний спуск не вдався — назад на {self._tdp_label()}")
            self._tdp_save()
            self.tdp_samples = []
            return True
        if self.tdp_state not in ("descending", "settled") or self.tdp_cur is None \
                or getattr(self, "hot", False):
            return False                             # (на найпотужнішій сходинці — сходинки вгору немає)
        now = time.time()
        _ok0, _m0, g0 = self._perf_window(now)
        if g0 is not None and g0 < 70:
            return False                             # GPU майже вільний — живлення не допоможе (підкачка)
        q = self._quiet()
        temp = False
        if getattr(self, "quiet_ceil", None) is not None and self._tdp_up(self.tdp_cur) is None \
                and self._quiet_cooled(now):
            # APU охолов після температурної стелі — знову можна на сходинку вгору
            self.quiet_ceil = min([j for j in self._quiet_allowed(ceil=False) if j > self.quiet_ceil],
                                  default=None)
            self.qt_cool_since = now                 # наступне підняття — після нового охолодження
        pi = self._quiet_pair_idx() if q == "max_quiet" else None
        if pi is not None and self.tdp_state == "descending" and self.tdp_cur < pi:
            # пробний спуск від пари не вдався: сходинка назад угору (не вище пари) і запам'ятати її.
            # Графіку НЕ знижуємо — на парі ціль трималась, тихіше просто не вийшло
            nxt = self._tdp_up(self.tdp_cur)
            hold = self._quiet_hold_level()
            nxt = hold if nxt is None or nxt > hold else nxt
            if nxt <= self.tdp_cur:
                return False
        elif q == "max_quiet":
            what = f"на {self._tdp_label()} не тримає {self.base} FPS"
            if self._quiet_can_lower():
                # найменша потужність важливіша за якість: графіку нижче з наступного запуску, а зараз
                # (ціль рівно — найважливіше) сходинка вгору лише в межах м'якої стелі, без запам'ятовування
                self._quiet_mark("fps", what)
                nxt = self._tdp_up(self.tdp_cur)
                if nxt is None or nxt > self._quiet_cap_index(q) or self.pw.levels[nxt].get("boost"):
                    return False
                temp = True
            else:
                nxt = self._quiet_next_power(self.tdp_cur, g0)   # мінімальна графіка: живлення ↑ на одну
                qc = getattr(self, "quiet_ceil", None)
                if nxt is not None and qc is not None and nxt > qc:
                    nxt = None                       # гаряче: температурна стеля важливіша
                if nxt is None:
                    self._quiet_mark("fps", what)
                    return False
        else:
            nxt = self._tdp_up(self.tdp_cur)
            if nxt is None and q == "quiet" and not getattr(self, "quiet_turbo", False) \
                    and self._cpu_bound(g0) and getattr(self.pw, "boost_ok", True):
                # тихий режим: турбо CPU — лише коли гра впирається в процесор і без нього ціль не тримається
                self.quiet_turbo = True
                qg = self.games.setdefault(str(self.appid), {})
                qg["quiet_turbo"], qg["quiet_turbo_cond"] = True, self._quiet_turbo_key()
                decky.logger.info("тихий режим: гра впирається в процесор — дозволяю турбо CPU (для цих умов)")
                nxt = self._tdp_up(self.tdp_cur)
            if nxt is None:
                if q != "off":
                    self._quiet_mark("fps", f"на стелі ({self._tdp_label()}) не тримає {self.base} FPS")
                return False                         # живлення не піднімаємо — графіка / рівень FPS
        self.tdp_floor = max(self.tdp_floor, self.tdp_cur)
        try:
            _ok, med, _g = self._perf_window(time.time())
            if med and med >= 15 and self.tdp_key:
                g = self.games.setdefault(str(self.appid), {})
                g.setdefault("tdp_fps", {}).setdefault(self.tdp_key, {})[self.pw.key(self.tdp_cur)] = round(med, 1)
        except Exception:  # noqa: BLE001
            pass
        self._tdp_set(nxt, "(тихий режим: лише в цій сесії, графіка нижче з наступного запуску)" if temp
                      else "(не тримало FPS)")
        self.tdp_rescued = True
        if temp:
            self.quiet_temp = True
            if self.tdp_state == "descending":
                self.tdp_state = "settled"
            self.tdp_samples = []
            return True
        if self.tdp_state == "descending":
            self.tdp_state = "settled"
            self._notify(f"AutoFPS: {self._tdp_label()}",
                         f"Найтихіше живлення, що тримає {self._fps_goal_text()}. Запам'ятав для цієї гри")
        self._tdp_save()
        self.tdp_samples = []
        return True

    def _fps_goal_text(self):
        """Що саме тримає гра: кадри гри, а не кадри на екрані (з MAKO ×2 на екрані вдвічі більше)."""
        if self._vrr() and self.tdp_ref:
            return f"VRR ~{self.tdp_ref:.0f} FPS"
        return f"{self.base} FPS гри" + (f" ({self._out_fps()} на екрані з ×{self.mult})" if self.mult > 1 else "")

    def _tdp_threshold(self):
        """Нижче цього p10 вважаємо, що живлення замало."""
        if self._vrr():
            q = C.quality_target(self.settings, self.device, self._qgame())
            if self.settings.get("vrr_eco"):
                return q * 1.3                             # економія: доки є запас ×1.3 від цілі
            if not self.tdp_ref:
                return None
            return max(self.tdp_ref * 0.97, q * 0.97)     # VRR: тихіше — лише без втрати FPS
        return self.base * 0.93

    def _thermal_tick(self, now):
        """Перегрів (APU ≥ 87 °C пів хвилини) — тихіша сходинка навіть ціною FPS."""
        if now - getattr(self, "thermal_t", 0) < 5:
            return
        self.thermal_t = now
        self.telemetry = P.telemetry()
        t = self.telemetry.get("temp")
        if t is None:
            return
        self._quiet_temp_tick(now, t)
        if t >= 90:
            self.hot_since = getattr(self, "hot_since", 0) or now
            self.cool_since = 0
        elif not self.hot:
            self.hot_since = 0                       # пік не тримався — «гаряче» не накопичуємо
        elif t < 80:
            self.cool_since = getattr(self, "cool_since", 0) or now
            if self.hot and now - self.cool_since >= 120:
                self.hot, self.hot_since = False, 0          # охололо — знову можна вгору
        else:
            self.cool_since = 0
        if not self.hot and self.hot_since and now - self.hot_since >= 30:
            self.hot = True
        if self.hot and t >= 90 and self.hot_since and now - self.hot_since >= 30 and \
                self.tdp_state == "off" and self.pw.available and not getattr(self, "power_user", False) \
                and getattr(self, "appid", None):
            # живленням не керуємо (VRR / зарядка), але гаряче — беремо крок униз, після гри повернемо
            self.hot_since = now                 # наступна спроба — не раніше ніж за 30 с
            if not getattr(self, "_thermal_pending", False):
                self._thermal_pending = True
                appid = self.appid

                def job():
                    idx = self._tdp_current_index()          # pw.snapshot (steamosctl) — у потоці io

                    def back():
                        self._thermal_pending = False
                        if idx and self.tdp_state == "off" and self.appid == appid \
                                and not getattr(self, "power_user", False):
                            down = self._tdp_down(idx)
                            self._tdp_set(idx - 1 if down is None else down, f"(перегрів {t} °C)")
                            self.tdp_state, self.thermal_owned = "settled", True
                            self._hot_notify(t)
                    self._on_loop(back)
                self._run_io(job)
        elif self.hot and t >= 90 and self.hot_since and now - self.hot_since >= 30 and \
                self.tdp_state in ("descending", "settled", "max") and self.tdp_cur:
            # "max" (0.90: MAKO, база < 40 — повна потужність і від батареї) теж поступається перегріву
            if self.tdp_state == "max" and getattr(self, "thermal_from", None) is None:
                self.thermal_from = ("max", self.tdp_cur)    # 0.95: після охолодження — назад на max
            down = self._tdp_down(self.tdp_cur)
            self._tdp_set(self.tdp_cur - 1 if down is None else down, f"(перегрів {t} °C)")
            self.tdp_state = "settled"           # без _tdp_save: перегрів — не властивість гри
            self.hot_since = now
            self._hot_notify(t)
        if not self.hot and getattr(self, "thermal_from", None) is not None:
            # 0.95: охололо — «max» (підбір графіки, MAKO з базою < 40, замір) повертаємо: інакше графіку
            # оцінювало б на зниженому живленні до кінця сесії
            _st, idx = self.thermal_from
            self.thermal_from = None
            if self.tdp_state == "settled" and self.tdp_cur is not None and not getattr(self, "power_user", False):
                self._tdp_set(self._tdp_clamp(idx), "(охололо — повертаю)")
                self.tdp_state = "max"
        if not self.hot and getattr(self, "thermal_owned", False):
            # охололо: повертаємо, як було до перегріву, і знову не керуємо
            self.thermal_owned = False
            self._tdp_restore()
            self.tdp_cur, self.tdp_state = None, "off"

    def _power_user_took(self, cur_prof, gen):
        """Профіль змінив гравець (швидке меню Steam) — його вибір, не перебиваємо до кінця гри."""
        if getattr(self, "_tdp_gen", 0) != gen or self.tdp_state == "off":
            return
        self.tdp_state = "off"
        self.power_user = True
        self._tdp_drop()
        if self.gpu_cur is not None:
            self._gpu_set(None, "(профіль живлення змінено вручну)")
        self.gpu_state = "off"
        decky.logger.info(f"профіль змінено вручну ({cur_prof}) — не керую живленням до кінця гри")

    def _hot_notify(self, t):
        if not getattr(self, "hot_warned", False):
            self.hot_warned = True
            self._notify(f"AutoFPS: гаряче — {t} °C",
                         f"Знизив живлення до «{self._tdp_label()}». Охолоне — поверну як було")

    def _tdp_tick(self, now):
        self._thermal_tick(now)
        if self.tdp_state == "off" or self.phase not in ("locked", "manual"):
            return
        self._pv_tick(now)                       # 1.0.5: статистика кандидатів живлення
        if now - getattr(self, "tdp_check_t", 0) > 30 and self.tdp_cur is not None:
            # Steam (або гравець у швидкому меню) міг змінити профіль — повертаємо наш рівень
            self.tdp_check_t = now
            lv = self.pw.levels[self.tdp_cur]
            if "profile" in lv:
                want, gen, pw, idx = lv["profile"], getattr(self, "_tdp_gen", 0), self.pw, self.tdp_cur
                after_sleep = now - getattr(self, "resume_t", 0) < self.RESUME_GUARD_S

                def job():
                    cur_prof = pw.current_profile()           # steamosctl — лише в потоці io
                    if cur_prof in (None, want):
                        return
                    if after_sleep:
                        # одразу після сну профіль міняє система (steamos-manager / Steam), не гравець
                        if getattr(self, "_tdp_gen", 0) == gen and pw.apply(idx):
                            decky.logger.info(f"після сну профіль {cur_prof} замість {want} — повернув наш")
                        return
                    self._on_loop(lambda: self._power_user_took(cur_prof, gen))
                self._run_io(job)
                if self.tdp_state == "off":
                    return                              # (без потоку io перевірка вже відпрацювала)
        if self.tdp_state == "max":
            return
        self.tdp_samples = [x for x in self.tdp_samples if now - x[0] <= 12]
        if now - self.tdp_last < 12 or len(self.tdp_samples) < 10 or now - self.tdp_samples[0][0] < 10:
            return
        p10 = percentile([x[1] for x in self.tdp_samples], 0.10)
        self.tdp_samples = []
        ok, _med, _gpu = self._perf_window(now)
        if not ok:
            return                              # меню, завантаження, перші секунди — не рішення
        self.tdp_gpu = _gpu                    # навантаження GPU цього вікна — для підпису сходинки (Вт)
        self._tdp_watts_record()
        if self._vrr() and self.tdp_ref is None:
            self.tdp_ref = p10                 # VRR: скільки гра дає на повному живленні
            return
        if self.gpu_state in ("ref", "descending"):
            return                             # зараз підбирається частота GPU
        thr = self._tdp_threshold()
        sv = self._smooth_power()               # 0.90: плавність на цій сходинці (1% low, ривки)
        rough = sv == "bad" and not (thr and p10 < thr)
        if rough:
            since = max(getattr(self, "sm_level_t", 0.0), getattr(self, "sm_power_t", 0.0))
            decky.logger.info(f"живлення {self._tdp_label()}: p10 {p10:.0f} тримає, але кадри нерівні "
                              f"({C.smooth_text(self._smooth(since))})")
        if (thr and p10 < thr) or sv == "bad":
            self.tdp_good = self.tdp_edge = 0
            self.tdp_bad = getattr(self, "tdp_bad", 0) + 1
            sharp = not self._vrr() and _med is not None and _med < self.base * 0.9
            if self.tdp_bad >= 2 or sharp:      # явне просідання — одразу, інакше два вікна
                self.tdp_bad = 0
                if getattr(self, "pv_trial", None):
                    self._tdp_rescue()               # 1.0.5: проба дешевшого — назад одразу (не частота GPU)
                    return
                if not self._gpu_rescue("кадри нерівні" if rough else "FPS просів"):
                    self._tdp_rescue()
            return
        self.tdp_bad = 0
        self.tdp_good = getattr(self, "tdp_good", 0) + 1
        if self.tdp_state == "descending" and self.tdp_good < 3:
            return                              # тихіше — лише після 3 рівних вікон поспіль
        if getattr(self, "hot", False):
            return
        if self.tdp_state == "descending" and sv is None and now - getattr(self, "sm_power_t", 0.0) < 90:
            return                              # плавність на цій сходинці ще не заміряна — чекаємо (≤ 90 с)
        # «на межі»: генерація кадрів MAKO підсилює кожне просідання гри (p10 29 при 30 → рвані кадри)
        # або плавність не з запасом (0.90). Тихіше не йдемо; лишаємось тут лише після 2 вікон поспіль
        # і без запису в пам'ять гри — одна важка сцена не фіксує рівень назавжди, наступна сесія спробує знову
        fg_edge = getattr(self, "sfg", 0) >= 2 and not self._vrr() and p10 < self.base - 0.5
        if self.tdp_state == "descending" and (fg_edge or sv == "mid"):
            self.tdp_edge = getattr(self, "tdp_edge", 0) + 1
            if self.tdp_edge < 2:
                return
            self.tdp_edge = 0
            decky.logger.info(f"живлення {self._tdp_label()}: " +
                              ("p10 нижче ліміту з MAKO" if fg_edge else "плавність на межі") +
                              " — тихіше не йду (лише в цій сесії)")
            self.tdp_state = "settled"
            return
        self.tdp_edge = 0
        if self.tdp_state == "descending":
            self.tdp_good = 0
            nxt = self._tdp_down(self.tdp_cur)
            if nxt is not None and self._not_cheaper(nxt):
                # нижча сходинка насправді не економніша (заміряно з батареї) — лишаємо запас FPS
                self.tdp_state = "settled"
                self._tdp_save()
                return
            if nxt is None or nxt <= self.tdp_floor:
                self.tdp_state = "settled"
                self._tdp_save()
                if getattr(self, "tdp_probe", None):
                    self._probe_result(self.tdp_probe, True)
                    self.tdp_probe = None
                    self._notify(f"AutoFPS: {self._tdp_label()}",
                                 f"Пробний спуск вдався: гра тримає {self._fps_goal_text()} і на тихішому живленні. "
                                 "Запам'ятав для цієї гри")
                    return
                self._notify(f"AutoFPS: {self._tdp_label()}",
                             f"Гра тримає {self._fps_goal_text()} навіть на найтихішому живленні")
                return
            self._tdp_set(nxt, f"(тримає {p10:.0f} FPS)")

    def _power_retry(self, now):
        """steamos-manager після завантаження системи може відповісти не одразу — тоді плагін
        лишався без керування живленням до перезапуску. Пробуємо ще раз (перші 10 хв) — у потоці io."""
        if (self.pw.available and self.gc.available) or now - self.started_t > 600 \
                or now - getattr(self, "pw_retry_t", 0) < 30 or getattr(self, "_pw_retry_pending", False):
            return
        self.pw_retry_t = now
        self._pw_retry_pending = True
        need_gc, need_pw, device = not self.gc.available, not self.pw.available, dict(self.device)

        def job():
            gc = P.GpuClock(self.pw.tdp, decky.logger.info) if need_gc else None
            pw = P.PowerCtl(device, decky.logger.info) if need_pw else None
            self._on_loop(lambda: self._power_retry_done(gc, pw))
        self._run_io(job)

    def _power_retry_done(self, gc, pw):
        self._pw_retry_pending = False
        if gc is not None and gc.available and not self.gc.available:
            self.gc = gc
            decky.logger.info(f"частота GPU (повторна спроба): {gc.min}–{gc.max} МГц")
        if pw is None or not pw.available or self.pw.available:
            return
        self.pw = pw
        decky.logger.info(f"живлення (повторна спроба): {pw.kind} "
                          f"[{', '.join(pw.label(i) for i in range(len(pw.levels)))}]")
        if self.appid is not None and self.phase in ("locked", "manual"):
            self._tdp_begin()

    def _power_tick(self, now):
        self._power_retry(now)
        if now - self.ac_checked < 5 or getattr(self, "_ac_pending", False):
            return
        self.ac_checked = now
        self._ac_pending = True

        def job():
            try:
                ac = P.on_ac()                      # sysfs (може «висіти» на EC) — у потоці io
            except Exception:  # noqa: BLE001
                ac = None
            self._on_loop(lambda: self._ac_result(ac))
        self._run_io(job)

    def _ac_result(self, ac):
        self._ac_pending = False
        if ac is None or ac == self.ac:
            self._ac_seen = None
            return
        if getattr(self, "_ac_seen", None) != ac:
            # перше читання нового стану: роз'єм USB-C при під'єднанні / після сну «тремтить» —
            # підтверджуємо ще одним читанням за ~2 с, а не перемикаємо живлення й не шлемо тост
            self._ac_seen = ac
            self.ac_checked = time.time() - 3
            return
        self._ac_seen = None
        self.ac = ac
        if self.appid is None:
            return
        src = "зарядки" if ac else "батареї"
        self._notify(f"AutoFPS: живлення від {src}",
                     f"Профіль {'зарядки' if ac else 'батареї'}: FPS {self._mode() if self._mode() != 'auto' else 'авто'}"
                     + (", TDP підбирається" if self._tdp_wanted() == "auto" else
                        ", повна потужність" if self._tdp_wanted() == "max" else ""))
        if self.phase in ("locked", "manual"):
            self._tdp_begin()   # ручний рівень FPS перезастосується в _tick сам

    # ---------------- частота GPU: найнижча фіксована, з якою FPS і кадри рівні
    #
    # Після підбору живлення: замір на авто-частоті (еталон рівності кадрів), потім фіксуємо
    # частоту від максимуму вниз по 200 МГц, поки гра тримає ліміт і p5 FPS не гірший за еталон.
    # Перша, що не тримає, — повертаємо останню робочу й запам'ятовуємо (гра + ліміт + живлення).

    GPU_STEP = 100
    GPU_WIN_S = 12
    # Legion Go S (SteamOS 3.9.5): ручна частота GPU вище ~2300 МГц «душить» процесор до
    # 1397 МГц (ValveSoftware/SteamOS#2995; на цьому Legion: 2500 МГц → CPU 1397, FPS 38 → 21).
    # Важкі ігри на «авто» самі тримають 1700–2300 МГц (LEGO Batman: ~1930) — у цих межах і шукаємо.
    GPU_CPU_STARVED = 1450    # МГц процесора: нижче при ручній частоті — крок невдалий

    def _gpu_range(self):
        lo, hi = self.gc.min, self.gc.max
        dr = self.device.get("gpu_manual_range")
        if dr:
            lo, hi = max(lo, dr[0]), min(hi, dr[1])
        return lo, hi

    def _gpu_hw(self, now):
        """(частота GPU під навантаженням, частота CPU, навантаження GPU) — медіани вікна."""
        w = [x for x in self.gpu_hw if now - x[0] <= self.GPU_WIN_S]
        self.gpu_hw = w
        loaded = [x[1] for x in w if x[1] and x[3] is not None and x[3] >= 85]
        cpus = [x[2] for x in w if x[2]]
        loads = [x[3] for x in w if x[3] is not None]
        med = lambda v: percentile(v, 0.5) if v else None  # noqa: E731
        return med(loaded), med(cpus), med(loads)

    def _gpu_wanted(self):
        return (self.gc.available and self.settings.get("auto_gpu_clock", True)
                and self.phase in ("locked", "manual") and not self.tuning
                and not self._fg_strict()           # MAKO, база < 40: повна частота — рівна база
                and self.calib is None and self.tdp_state != "descending"
                and not getattr(self, "power_user", False))

    def _gpu_key(self):
        lvl = self.pw.key(self.tdp_cur) if (self.pw.available and self.tdp_cur is not None) else "-"
        return f"{self._tdp_saved_key()}|{lvl}"

    def _gpu_set(self, mhz, why=""):
        """Частота GPU (steamosctl) — у потоці io; «як було» знімає перша задача (self._gpu_snap)."""
        first = self.gpu_orig is None
        if first:
            self.gpu_orig = {}
        gc, prev = self.gc, self.gpu_cur

        def job():
            if first:
                snap = gc.snapshot()
                self._gpu_snap = snap
                self._remember_orig("gpu", snap)
            elif getattr(self, "_gpu_snap", None) is None:
                return
            if getattr(self, "stopping", False):
                return                              # 1.0: плагін вивантажують — частоту вже повертають
            if mhz is None:
                gc.set_auto()
                decky.logger.info(f"GPU → авто {why}")
            elif mhz != prev and gc.set_clock(mhz):
                decky.logger.info(f"GPU → {mhz} МГц {why}")
        self._run_io(job)
        if mhz != prev:
            self._sm_mark("power")
        self.gpu_cur = mhz
        self.gpu_samples, self.gpu_t, self.gpu_bad = [], time.time(), 0

    def _gpu_restore(self):
        orig = self.gpu_orig
        if orig is not None and self.gc.available:
            ours, gc = getattr(self, "gpu_cur", None), self.gc

            def job():
                snap = getattr(self, "_gpu_snap", None) or orig or None
                self._gpu_snap = None
                if snap:
                    try:
                        mine = ours is None or (gc.level() == "manual" and gc.clock() == ours)
                    except Exception:  # noqa: BLE001
                        mine = True
                    if mine:
                        gc.restore(snap)
                        decky.logger.info(f"частоту GPU повернуто: {snap}")
                    else:
                        decky.logger.info("частоту GPU змінено ззовні — не повертаю")
                self._forget_orig("gpu")
            self._run_io(job)
        elif orig is not None:
            self._run_io(lambda: self._forget_orig("gpu"))
        self.gpu_orig = None
        self.gpu_cur = None
        self.gpu_state = "off"

    def _gpu_save(self):
        if not self.appid or not self.gpu_key:
            return
        g = self.games.setdefault(str(self.appid), {})
        g.setdefault("gpu", {})[self.gpu_key] = self.gpu_cur or "auto"
        self._save_games()

    def _gpu_fail_retest(self, g, saved):
        """0.96: «лише авто» для частоти GPU (gpu_fail ≥ 2, gpu_starved або збережене «auto») — не назавжди: через
        GPU_RETEST_SESS сесій або GPU_RETEST_DAYS днів (після кожного нового підтвердження — рідше, до ×3) позначки
        знімаються, і частоту підбираємо знову. Стара позначка без часу — «датована зараз». True — знято."""
        flagged = bool(g.get("gpu_starved")) or int(g.get("gpu_fail") or 0) >= 2 or saved == "auto"
        if not flagged or not getattr(self, "appid", None):
            return False
        gg = self.games.setdefault(str(self.appid), {})
        fresh = not isinstance((gg.get("marks") or {}).get("gpu_fail"), dict)
        m = C.mark_get(gg, "gpu_fail", sess=self._sess_n())
        if fresh:
            self._save_games()
            return False
        if not C.mark_due(m, self._sess_n(), time.time(), self.GPU_RETEST_SESS, self.GPU_RETEST_DAYS):
            return False
        gg.pop("gpu_starved", None)
        gg.pop("gpu_fail", None)
        gd = gg.get("gpu")
        if isinstance(gd, dict):
            for k in [k for k, v in gd.items() if v == "auto"]:
                gd.pop(k, None)
        m["retest_t"] = int(time.time())
        self._save_games()
        decky.logger.info(f"частота GPU: «лише авто» з {time.strftime('%d.%m', time.localtime(m.get('t') or 0))} — "
                          "перевіряю фіксовану частоту знову")
        return True

    def _gpu_threshold(self):
        ref = self.gpu_ref[0] if self.gpu_ref else None
        if self._vrr():
            if not ref:
                return None
            # VRR: не гірше ніж на «авто» (−5% — шум між сценами)
            return ref * 0.95
        thr = self.base * 0.93
        if ref:
            # гра не дотягує до ліміту (впирається в GPU) — не гірше, ніж на «авто»
            thr = min(thr, ref * 0.95)
        return thr

    def _gpu_rescue(self, why):
        """Просідання при зниженій частоті — спершу +100 МГц (живлення не чіпаємо)."""
        if self.gpu_state != "settled" or self.gpu_cur is None:
            return False
        _lo, hi = self._gpu_range()
        if self.gpu_cur >= hi:
            self._gpu_set(None, f"({why} навіть на {hi} МГц)")
            C.mark_hit(self.games.setdefault(str(self.appid), {}), "gpu_fail", sess=self._sess_n())
        else:
            self._gpu_set(min(hi, self.gpu_cur + self.GPU_STEP), f"({why})")
        self._gpu_save()
        self.tdp_samples = []
        self.tdp_rescued = True              # 0.96: сесія не «із запасом»
        return True

    def _gpu_tick(self, now):
        if not self._gpu_wanted():
            if self.gpu_state != "off" or self.gpu_cur is not None:
                if self.gpu_cur is not None:
                    self._gpu_set(None, "(підбір частоти призупинено)")
                self.gpu_state = "off"
            self.gpu_probe_from = None
            return
        lo, hi = self._gpu_range()
        key = self._gpu_key()
        if self.gpu_state == "off" or key != self.gpu_key:
            self.gpu_key = key
            self.gpu_probe_from = None          # 0.96: проба — лише для свого ключа
            g = self.games.get(str(self.appid)) or {}
            saved = g.get("gpu", {}).get(key)
            if saved and saved != "auto" and not lo <= int(saved) <= hi:
                saved = None                # старе збереження поза безпечним діапазоном
            if self._gpu_fail_retest(g, saved):
                saved = None                # 0.96: «лише авто» давно — перевіряємо частоту заново
            elif not saved and (g.get("gpu_fail", 0) >= 2 or g.get("gpu_starved")):
                # у цій грі фіксована частота вже не тримала (або душила CPU) — не мучимо гру
                # новими спробами на кожній іншій сходинці графіки/живлення (0.96: до повторної перевірки)
                saved = "auto"
            if saved and saved != "auto" and int(saved) - self.GPU_STEP >= lo and not self._vrr() \
                    and self._probe_allowed() and self._probe_due(f"gpu:{key}"):
                # 0.96: збережена частота лише росла — пробний спуск на крок (не втримає — назад на збережену)
                self._probe_reset(f"gpu:{key}")
                self.gpu_state, self.gpu_ref, self.gpu_ref_clk = "descending", None, None
                self.gpu_ok = self.gpu_probe_from = int(saved)
                self.sess_probe = True
                decky.logger.info(f"частота GPU: {self.PROBE_EVERY}+ довгих сесій із запасом — пробний спуск з {saved} МГц")
                self._gpu_set(int(saved), "(збережене — пробую на крок нижче)")
                return
            if saved:
                self.gpu_state = "settled"
                self._gpu_set(None if saved == "auto" else int(saved), "(збережене для цієї гри)")
            else:
                self.gpu_state, self.gpu_ref, self.gpu_ok, self.gpu_ref_clk = "ref", None, None, None
                self.gpu_ref_w = []
                self._gpu_set(None, "(еталон на авто-частоті)")
            return
        self.gpu_samples = [x for x in self.gpu_samples if now - x[0] <= self.GPU_WIN_S]
        if now - self.gpu_t < self.GPU_WIN_S or len(self.gpu_samples) < 20:
            return
        fps = [x[1] for x in self.gpu_samples]
        clk, cpu, load = self._gpu_hw(now)
        self.gpu_samples, self.gpu_t = [], now
        ok, _med, _g = self._perf_window(now, self.GPU_WIN_S)
        if not ok:
            return                              # меню, завантаження, перші секунди — пропускаємо
        if self.gpu_cur is not None and cpu and cpu <= self.GPU_CPU_STARVED and load is not None and 30 <= load < 85:
            # фіксована частота GPU «задушила» процесор (FPS падає, GPU простоює) — назад на авто.
            # 0.90: лише в чистій грі (після _perf_window) — меню, заставка чи пробудження після сну
            # більше не вимикають ручну частоту для гри назавжди
            gg = self.games.setdefault(str(self.appid), {})
            gg["gpu_starved"] = True
            C.mark_hit(gg, "gpu_fail", sess=self._sess_n())   # 0.96: з терміном — перевірка знову через N сесій
            self._gpu_set(None, f"(CPU {cpu:.0f} МГц — процесор задушено)")
            self.gpu_state, self.gpu_probe_from = "settled", None
            self._gpu_save()
            return
        p10, p5 = percentile(fps, 0.10), percentile(fps, 0.05)
        if self.gpu_state == "ref":
            if load is None or load < 80 or not clk:
                return                          # еталон — лише справжня гра з навантаженим GPU
            self.gpu_ref_w.append((p10, p5, clk))
            if len(self.gpu_ref_w) < 3:
                return                          # еталон — медіана трьох вікон (~36 с), не одна сцена
            p10 = percentile([w[0] for w in self.gpu_ref_w], 0.5)
            p5 = percentile([w[1] for w in self.gpu_ref_w], 0.5)
            clk = percentile([w[2] for w in self.gpu_ref_w], 0.5)
            self.gpu_ref = (p10, p5)
            self.gpu_ref_clk = clk
            # старт — та частота, яку GPU сам тримав під навантаженням (та сама продуктивність,
            # але без «стрибків» частоти й без задушеного процесора), не вище безпечної межі
            start = hi if not clk else max(lo, min(hi, int(clk // 50 * 50)))
            self.gpu_state = "descending"
            self._gpu_set(start, f"(старт: на авто GPU тримав {clk:.0f} МГц, p10 {p10:.0f})" if clk
                          else f"(старт підбору, p10 {p10:.0f})")
            return
        thr = self._gpu_threshold()
        ref_p5 = self.gpu_ref[1] if self.gpu_ref else p5
        holds = (thr is None or p10 >= thr) and p5 >= min(ref_p5, thr or ref_p5) * 0.95
        starved = bool(cpu and cpu <= self.GPU_CPU_STARVED and (load is None or load < 85))
        if starved:
            holds = False
        sv = self._smooth_power()               # 0.90: нижча частота — лише з рівними кадрами
        if sv == "bad":
            holds = False
        detail = f"p10 {p10:.0f}, p5 {p5:.0f}" + (f", CPU {cpu:.0f} МГц" if cpu else "") + \
            (", кадри нерівні" if sv == "bad" else "")
        if self.gpu_state == "descending" and holds and sv != "good" and self.gpu_cur is not None:
            if sv is None and now - getattr(self, "sm_power_t", 0.0) < 90:
                return                          # плавність на цій частоті ще не заміряна — чекаємо
            if sv == "mid":
                self.gpu_ok = self.gpu_cur      # тримає, але плавність на межі — нижче не йдемо
                self.gpu_state = "settled"
                if self.gpu_probe_from is not None:   # проба завершилась тут — пізніше «вдалась» не кажемо
                    self._probe_result(f"gpu:{self.gpu_key}", self.gpu_cur < self.gpu_probe_from)
                    self.gpu_probe_from = None
                self._gpu_save()
                decky.logger.info(f"GPU {self.gpu_cur} МГц: плавність на межі — нижче не йду")
                return
        if self.gpu_state == "descending":
            if not holds and self.gpu_bad < 1:
                # одне погане вікно — може бути важча сцена; перевіряємо ще раз на тій самій частоті
                self.gpu_bad += 1
                return
            pf = getattr(self, "gpu_probe_from", None)
            if holds and pf is not None and self.gpu_cur is not None and self.gpu_cur < pf:
                self.gpu_bad, self.gpu_ok, self.gpu_state, self.gpu_probe_from = 0, self.gpu_cur, "settled", None
                self._gpu_save()
                self._probe_result(f"gpu:{self.gpu_key}", True)
                decky.logger.info(f"частота GPU: пробний спуск вдався — {self.gpu_cur} МГц ({detail})")
                return
            if not holds and pf is not None and self.gpu_bad >= 1:
                self.gpu_state, self.gpu_probe_from = "settled", None
                self.gpu_ok = pf
                self._gpu_set(pf, f"(пробний спуск не втримав: {detail})")
                self._gpu_save()
                self._probe_result(f"gpu:{self.gpu_key}", False)
                return
            if holds:
                self.gpu_bad = 0
                self.gpu_ok = self.gpu_cur
                nxt = self.gpu_cur - self.GPU_STEP
                if nxt < lo:
                    self.gpu_state = "settled"
                    self._gpu_save()
                    self._notify(f"AutoFPS: GPU {self.gpu_cur} МГц",
                                 f"Навіть на {self.gpu_cur} МГц гра тримає {self._fps_goal_text()} рівно")
                    return
                self._gpu_set(nxt, f"(тримає: {detail})")
                return
            self.gpu_state = "settled"
            if self.gpu_ok:
                C.mark_clear(self.games.setdefault(str(self.appid), {}), "gpu_fail")   # фіксована частота тримає
                self._gpu_set(self.gpu_ok, f"(на {self.gpu_cur} не тримало: {detail})")
                ref = f" (на авто тримав ~{self.gpu_ref_clk:.0f})" if self.gpu_ref_clk else ""
                msg = (f"Найнижча частота GPU, з якою кадри рівні: {self.gpu_ok} МГц{ref}. "
                       "Менше споживання й рівніший кадр. Запам'ятав для цієї гри")
            else:
                self._gpu_set(None, f"(фіксована частота не тримає — лишаю авто: {detail})")
                gg = self.games.setdefault(str(self.appid), {})
                gg["gpu_fail"] = gg.get("gpu_fail", 0) + 1
                if starved:
                    gg["gpu_starved"] = True
                C.mark_hit(gg, "gpu_fail", sess=self._sess_n())     # 0.96: «лише авто» з терміном
                msg = ("Процесор задихався при фіксованій частоті — лишаю авто" if starved
                       else "Гра потребує повної частоти — лишаю авто")
            self._gpu_save()
            self._notify(f"AutoFPS: GPU {self.gpu_cur or 'авто'}" + (" МГц" if self.gpu_cur else ""), msg)
            return
        # settled: два вікна поспіль не тримає — додаємо частоту
        self.gpu_bad = self.gpu_bad + 1 if not holds else 0
        if self.gpu_bad >= 2:
            self._gpu_rescue("процесор задихається" if starved else "кадри нерівні")

    # ---------------- графіку змінено в меню гри посеред сесії

    def _menu_values(self, e):
        """Поточні значення у файлі налаштувань гри (лише ті, що плагін записував)."""
        import autotune as AT
        cfg = e.get("config")
        if not cfg or not os.path.isfile(cfg):
            return None
        eng = str(e.get("engine", ""))
        if eng == "unreal":
            return AT.read_ini_section(cfg, "ScalabilityGroups")
        if eng.startswith("generic:") and e.get("generic_fmt"):
            import generic_settings as G
            return dict(G.FORMATS[e["generic_fmt"]](cfg).items())
        return None

    SETTINGS_NAMES = (b"ShadowQuality", b"TextureQuality", b"EffectsQuality", b"FoliageQuality",
                      b"PostProcessQuality", b"ViewDistance", b"AntiAliasingQuality",
                      b"ReflectionQuality", b"ShadingQuality", b"GlobalIlluminationQuality")

    # ---------------- перевірка Unreal: чи гра справді взяла нашу графіку
    UE_SECTION_RE = re.compile(r"Section \[(\w+Quality)@(\d+)\]")
    WIN_PATH_RE = re.compile(r"([A-Za-z]):[/\\]([^\s\"'\[\]]+?\.(?:ini|sav|json|cfg|xml|txt|dat))", re.I)

    def _win_to_unix(self, drive, rest, cfg):
        rest = rest.replace("\\", "/")
        if drive.lower() == "z":
            return "/" + rest
        if "/drive_c/" in cfg and drive.lower() == "c":
            return cfg.split("/drive_c/")[0] + "/drive_c/" + rest
        return None

    def _ue_verify_safe(self, e, appid=None, started=None):
        try:
            self._ue_verify(e, appid, started)
        except Exception as ex:  # noqa: BLE001
            decky.logger.warning(f"перевірка Unreal: {ex}")

    def _wait_game_end(self, appid, limit=8 * 3600):
        """Фоновий потік: чекати, поки гра закриється (обхід тек посеред гри дає ривки на SD)."""
        t0, sess = time.time(), getattr(self, "game_started", 0)
        while str(getattr(self, "appid", None)) == str(appid) and \
                getattr(self, "game_started", 0) == sess and time.time() - t0 < limit and \
                not getattr(self, "stopping", False):
            time.sleep(2)
        return not getattr(self, "stopping", False)

    def _overwrite_bg(self, e, appid):
        """Гра перезаписала графіку при старті: де вона її тримає (повільний обхід тек — у потоці,
        і лише після виходу з гри)."""
        if not self._wait_game_end(appid):
            return
        try:
            found = self._find_settings_sources(e)
        except Exception as ex:  # noqa: BLE001
            decky.logger.warning(f"пошук джерел графіки: {ex}")
            found = []
        # джерела не знайдено (графіка в двійковому сейві, як у Ninja Gaiden 2 Black) —
        # Unreal: з наступного запуску пишемо sg.*/r.* у Engine.ini [SystemSettings]
        force = not found and str(e.get("engine", "")).startswith("unreal")
        self._tune_update(appid, lambda x: x.update(settings_sources=found,
                                                    **({"force_ini": True} if force else {})))
        if found:
            body = ("Гра відновила графіку з іншого місця. Знайшов, де вона її тримає: "
                    + ", ".join(os.path.basename(f) for f in found[:3])
                    + ". З наступного запуску записуватиму й туди")
        elif force:
            body = ("Гра тримає графіку у власному сейві. З наступного запуску задаю її через "
                    "Engine.ini — так гра не зможе її перекрити")
        else:
            body = ("Гра відновила графіку з іншого місця, і я його не знайшов. "
                    "Збери діагностику й додай у GitHub Issues")
        self._notify("AutoFPS: гра перезаписала графіку при запуску",
                     body + ". Замір графіки в цій сесії зупинено")

    def _stop_tuning_measure(self, appid):
        if str(self.appid) == str(appid) and self.tuning:
            self.tuning = False
            self.tm_raw, self.tm_windows, self.tm_pending = [], [], None
            decky.logger.info("гра застосувала іншу графіку — замір графіки в цій сесії зупинено")

    def _tune_update(self, appid, fn):
        """Зміна tune.json з фонового потоку — виконується в циклі подій (без гонок із _tick)."""
        loop = getattr(self, "loop", None)
        if loop:
            loop.call_soon_threadsafe(self._modify_tune, appid, fn)
        else:
            self._modify_tune(appid, fn)

    def _ue_verify(self, e, appid=None, started=None):
        """Через ~45 с після старту гри: з журналу Unreal (Saved/Logs) — які групи якості гра
        застосувала НАСПРАВДІ. Якщо не ті, що ми записали, — гра бере графіку ще звідкись
        (Hellraiser: LocalPerformanceConfig.ini поверх GameUserSettings). Шукаємо, звідки
        (шляхи файлів у журналі + пошук за назвами налаштувань), і з наступного запуску пишемо й туди."""
        cfg = e.get("config") or ""
        applied = e.get("applied_values") or {}
        if "/Saved/" not in cfg or not applied:
            return
        logs = [p for p in glob.glob(os.path.join(cfg.split("/Saved/")[0], "Saved", "Logs", "*.log"))
                if os.path.getmtime(p) >= (started if started is not None else self.game_started) - 5
                and "backup" not in os.path.basename(p).lower()]
        if not logs:
            return
        log_path = max(logs, key=os.path.getmtime)
        try:
            with open(log_path, "rb") as f:
                text = f.read(6 * 1024 * 1024).decode("utf-8", "ignore")
        except OSError:
            return
        eff, mentioned = {}, []
        for line in text.splitlines():
            m = self.UE_SECTION_RE.search(line)
            if m:
                eff[f"sg.{m.group(1)}"] = m.group(2)
            if re.search(r"(?i)overlay|settings|config|load|read|appl", line):
                for d, rest in self.WIN_PATH_RE.findall(line):
                    up = self._win_to_unix(d, rest, cfg)
                    if up and os.path.isfile(up) and up != cfg and "/Engine/" not in up \
                            and "/Content/" not in up and up not in mentioned:
                        mentioned.append(up)
        diff = {}
        for k, v in applied.items():
            if not k.startswith("sg.") or k == "sg.ResolutionQuality" or k not in eff:
                continue
            try:
                if int(float(v)) != int(eff[k]):
                    diff[k] = (v, eff[k])
            except ValueError:
                pass
        appid = appid or self.appid
        self._tune_update(appid, lambda x: x.update(ue_verified=len(diff) < 2, ue_effective=eff))
        if len(diff) < 2:
            decky.logger.info(f"перевірка Unreal: гра застосувала нашу графіку ({len(eff)} груп)")
            return
        decky.logger.warning(f"перевірка Unreal: гра застосувала інше {diff}; у журналі файли {mentioned}")
        loop = getattr(self, "loop", None)
        if loop:
            # FPS чужих налаштувань не можна записувати як замір нашої сходинки
            loop.call_soon_threadsafe(self._stop_tuning_measure, appid)
        if not self._wait_game_end(appid):
            return
        found = [p for p in mentioned if not p.lower().endswith((".log", ".txt"))]
        for p in self._find_settings_sources(e):
            if p not in found:
                found.append(p)
        old = e.get("settings_sources") or []
        new = [p for p in found if p not in old]
        self._tune_update(appid, lambda x: x.update(settings_sources=old + new))
        names = ", ".join(os.path.basename(p) for p in (new or found)[:3])
        if new:
            self._notify("AutoFPS: гра бере графіку ще з одного файлу",
                         f"Гра перекрила підібрану графіку (напр. {self._ue_diff_text(diff)}) значеннями з: "
                         f"{names}. З наступного запуску записуватиму й туди — перезапусти гру")
        elif not found:
            self._notify("AutoFPS: гра перекриває графіку",
                         f"Гра застосувала не ту графіку ({self._ue_diff_text(diff)}), а звідки — не знайшов. "
                         "Збери діагностику й додай у GitHub Issues")

    def _ue_diff_text(self, diff):
        names = {"ShadowQuality": "тіні", "PostProcessQuality": "постобробка", "EffectsQuality": "ефекти",
                 "TextureQuality": "текстури", "GlobalIlluminationQuality": "освітлення",
                 "ReflectionQuality": "відблиски", "FoliageQuality": "рослинність",
                 "ShadingQuality": "шейдинг", "ViewDistanceQuality": "дальність"}
        return ", ".join(f"{names.get(k[3:], k[3:])} {a}→{b}" for k, (a, b) in list(diff.items())[:3])

    def _find_settings_sources(self, e):
        """Файли гри (текст, бінарні, UTF-16), у яких записані ≥3 налаштування якості —
        кандидати на справжнє сховище графіки (крім файлу, який ми вже змінюємо)."""
        cfg = e.get("config") or ""
        roots = []
        if "/Saved/" in cfg:
            roots.append(cfg.split("/Saved/")[0])   # тека проєкту: Saved і «накладки» поруч (LocalPerformanceConfig.ini)
        user = cfg.split("/drive_c/users/steamuser/")[0] + "/drive_c/users/steamuser" if "/steamuser/" in cfg else None
        if user:
            roots += [os.path.join(user, d) for d in ("AppData/Local", "AppData/Roaming",
                                                      "AppData/LocalLow", "Documents", "Saved Games")]
        if e.get("install"):
            roots.append(e["install"])
        names16 = tuple(n.decode().encode("utf-16-le") for n in self.SETTINGS_NAMES)
        found, seen, t0 = [], set(), time.time()
        for root in roots:
            for cur, dirs, files in os.walk(root):
                if time.time() - t0 > 8:
                    break
                dirs[:] = [d for d in dirs if not re.search(r"(?i)cache|shader|logs?$|crash|temp|nvidia|"
                                                              r"microsoft|webcache|d3dscache|binaries|content|paks", d)]
                for fn in files:
                    p = os.path.join(cur, fn)
                    if p in seen or p == cfg or fn.endswith((".autofps.bak", ".log", ".pak", ".utoc", ".ucas")):
                        continue
                    seen.add(p)
                    try:
                        if os.path.getsize(p) > 2 * 1024 * 1024:
                            continue
                        with open(p, "rb") as f:
                            data = f.read()
                    except OSError:
                        continue
                    hits = sum(1 for n in self.SETTINGS_NAMES if n in data) + \
                        sum(1 for n in names16 if n in data)
                    if hits >= 3:
                        found.append(p)
        decky.logger.info(f"пошук сховища налаштувань: {found}")
        return found

    def _menu_tick(self, now):
        """Гравець змінив графіку в меню, поки гра запущена: гра вже застосувала її, а плагін
        змінює налаштування лише перед стартом. Кажемо про це й зупиняємо замір — інакше FPS
        «чужих» налаштувань записався б як результат сходинки плагіна."""
        if self.menu_changed or now - self.menu_t < 10 or not self.settings["autotune"]:
            return
        self.menu_t = now
        e = self._tune_entry()
        if not e or not e.get("applied_values") or e.get("disabled") or e.get("user_override"):
            return
        try:
            mt = os.path.getmtime(e["config"])
        except (OSError, KeyError):
            return
        if self.menu_mtime is None:
            self.menu_mtime = mt
            return
        if mt == self.menu_mtime:
            return
        self.menu_mtime = mt
        try:
            cur = self._menu_values(e)
            applied = {k: v for k, v in e["applied_values"].items() if not k.startswith("x.")}
            if cur is None:
                return
            diff = [k for k, v in applied.items() if k in cur and str(cur[k]).strip() != str(v).strip()]
            # гра сама іноді поправляє одне значення (LEGO Batman: пост-обробка 2 → 3) —
            # ручна зміна в меню — це щонайменше два налаштування
            if len(diff) < 2:
                return
        except Exception as ex:  # noqa: BLE001
            decky.logger.warning(f"перевірка меню гри: {ex}")
            return
        self.menu_changed = True
        was_tuning, self.tuning = self.tuning, False
        self.tm_raw, self.tm_windows, self.tm_gpu = [], [], []
        lvl = int(e.get("applied_level", e.get("level", 0))) + 1
        if now - self.game_started < 75:
            # так швидко в меню не дійти — гра сама перезаписала файл з іншого джерела
            decky.logger.warning(f"гра перезаписала налаштування при старті: {diff}")
            appid = self.appid
            self.loop.run_in_executor(None, self._overwrite_bg, e, appid)
            return
        if self.settings.get("respect_manual_graphics"):
            body = ("Залишу твої налаштування й далі графіку не чіпатиму "
                    "(увімкнено «Залишати мої ручні налаштування»)")
        else:
            body = (f"Гра вже застосувала їх, а поки вона запущена, AutoFPS їх не змінює. "
                    f"Після перезапуску поверну підібрану сходинку {lvl}/{e.get('steps', '?')}. "
                    "Хочеш грати на своїх — увімкни «Залишати мої ручні налаштування» на вкладці «Графіка»")
        if was_tuning:
            body += ". Замір графіки в цій сесії зупинено"
        self._notify("AutoFPS: графіку змінено в меню гри", body)

    # ---------------- фоновий замір для підбору графіки
    #
    # Раніше крок підбору міряв 20 с без ліміту й лише після кнопки або 3 хв гри — у коротких
    # сесіях заміру не було зовсім і підбір стояв. Тепер: усю сесію збираємо 10-секундні вікна,
    # оцінюємо «скільки гра тягне» і кожні 30 с зберігаємо в tune.json (вихід з гри нічого не губить).

    MON_WINDOWS = 6         # моніторинг: середній FPS за хвилину вирішує, чи знижувати
    TM_SKIP_S = 45          # логотипи; завантаження й меню далі відсіюються фільтром вікон
    TM_MIN_WINDOWS = 4      # ≥ 40 с чистої гри до першого запису
    TM_EXIT_WINDOWS = 3     # вихід з гри раніше — зберігаємо, якщо є хоч 30 с чистої гри
    TM_FORECAST_WINDOWS = 6 # ≥ 60 с — лише тоді радимо перезапуск

    def _tm_cap(self):
        """Скільки справжніх FPS зараз дозволяє ліміт (None — без ліміту)."""
        if self.phase == "probe":
            return None
        if self.phase in ("manual", "locked"):
            if self._vrr():
                return self.device["max_hz"] / max(1, self.mult)
            return float(self.base) if self.base else None
        return None

    def _smooth_target(self, target):
        """1.0.4 (рев'ю-3): з чим порівнювати 1% low для вердикту плавності графіки. Власний ліміт нижчий за ціль
        графіки (напр. MAKO ×2 з базою 30 при цілі 40) — з фактичним лімітом: рівний кадр 33,3 мс на ліміті 30 не
        «нерівний відносно 40». Ривки рахуються як і раніше; «тримає ціль» за цим не підтверджується."""
        cap = self._tm_cap()
        if cap and target and cap < target * self.MEAS_LIMIT_FRAC:
            return cap
        return target

    TM_POWER_SETTLE_S = 12  # після зміни сходинки живлення вікна заміру графіки відкидаємо (перехідне)

    def _tm_paused(self, now):
        """Вікно заміру графіки не в рішення (0.95): перегрів (живлення знижено захистом), APU тротлить через
        температуру (throttle_status з gpu_metrics, як у радника — «hot»), або щойно змінилась сходинка
        живлення — графіку інакше оцінило б на чужому живленні."""
        if getattr(self, "hot", False) or getattr(self, "thermal_from", None) is not None:
            return True
        if now - float(getattr(self, "tdp_change_t", 0.0) or 0.0) < self.TM_POWER_SETTLE_S:
            return True
        e = getattr(self, "energy_last", None) or {}
        return e.get("throttle") == "hot" and now - float(e.get("t", 0) or 0) <= 15

    def _tm_tick(self, now):
        """Вікна по 10 с. Беремо лише «чисту гру»: GPU завантажений (≥ 80%) або гра впирається
        в ліміт; без сильних ривків. Завантаження, заставки, меню й компіляція шейдерів
        (FPS падає до одиниць на десятки секунд) — відкидаються, а з решти береться медіана."""
        if not self.tuning or self.calib is not None or self._just_resumed(now):
            self.tm_raw = []
            return
        if now - self.game_started < self.TM_SKIP_S:
            self.tm_raw = []
            return
        if now - self.tm_t < 10:
            return
        self.tm_t = now
        raw, self.tm_raw = self.tm_raw, []
        if len(raw) < 20:
            return
        if self._tm_paused(now):
            return                                   # перегрів / щойно змінилась сходинка живлення
        fps = [x[1] for x in raw]
        gpus = [x[2] for x in raw if x[2] is not None]
        gpu = sum(gpus) / len(gpus) if gpus else None
        p10, med = percentile(fps, 0.10), percentile(fps, 0.5)
        cap = self._tm_cap()
        capped = bool(cap and med >= cap * 0.95)
        if not capped and gpu is not None and gpu < 80:
            return                                   # меню / завантаження / процесор
        if capped and (gpu is None or gpu < 45):
            return                                   # меню / пауза на ліміті — не мірило запасу
        if cap and med > cap * 1.15:
            # вище ліміту: меню без обмеження FPS — або ліміт узагалі не діє (шар Lossless).
            # Якщо так уже 2 хв гри з завантаженим GPU — це гра, і вона тягне більше за ліміт
            if gpu is not None and gpu >= 80:
                self.tm_over.append(min(p10, cap * 1.6))
                self.tm_over_m = (getattr(self, "tm_over_m", []) + [C.hmean(fps)])[-60:]   # 1.0.4: виміряне вікон
                if len(self.tm_over) >= 12 and len(self.tm_windows) < self.TM_MIN_WINDOWS \
                        and self.tm_saved_n == 0:
                    value = percentile(self.tm_over, 0.25)
                    self.tm_capped = False           # вище ліміту — справжній FPS, не оцінка
                    om = list(getattr(self, "tm_over_m", []))
                    self._record_tune(value, meas={"fps": om, "cs": 10 * len(om), "src": "over"})
                    self.tm_saved_n, self.tm_saved_src = len(self.tm_over), "over"
                    decky.logger.info(f"замір вище ліміту (ліміт не діє?): {value:.1f} FPS")
                    self._tm_forecast(value)
            return
        if p10 < med * 0.5:
            return                                   # ривки: шейдери, підвантаження
        mean = C.hmean(fps)                     # середній FPS вікна: гармонійне = кадри / час (0.92; не завищене)
        if capped:
            # тримає ліміт: запас оцінюємо за навантаженням GPU (99% — запасу немає)
            est = mean * (min(1.4, 97.0 / max(gpu, 60.0)) if gpu is not None else 1.0)
        else:
            est = mean
        # 1.0.4: (медіана, прогноз запасу, впритул у ліміт, ВИМІРЯНИЙ FPS вікна — кадри / час, ліміт вікна)
        self.tm_windows.append((round(med, 1), round(est, 1), capped, round(mean, 1), round(cap, 1) if cap else None))
        self.live_tm_s = getattr(self, "live_tm_s", 0.0) + 10.0     # чиста гра (0.95)
        if gpu is not None and not capped:
            # завантаження GPU, коли гра НЕ впирається в ліміт: показує, у що упор (GPU чи CPU)
            self.tm_gpu = (getattr(self, "tm_gpu", []) + [gpu])[-60:]
        del self.tm_windows[:-60]
        # провали відносно звичного рівня цієї сесії (перехід між рівнями, заставка) — геть
        # орієнтир — верхня чверть вікон: довгі провали (завантаження рівня, 3–10 FPS
        # десятки секунд) не стають «нормою», навіть якщо на початку їх половина
        typical = percentile([w[0] for w in self.tm_windows], 0.75)
        good_w = [w for w in self.tm_windows if 0.6 * typical <= w[0] <= 1.6 * typical]
        self.tm_good = good_w                    # 1.0.4: для виміряного FPS (_tm_measured)
        good = [w[1] for w in good_w]
        n = len(good)
        # 0.95: замір «впритул у ліміт» — це оцінка за навантаженням GPU, а не справжній FPS (для «налаштування
        # не впливають» такі не годяться — autotune.decide)
        self.tm_capped = bool(good_w) and sum(1 for w in good_w if len(w) > 2 and w[2]) * 2 >= len(good_w)
        if n >= self.TM_EXIT_WINDOWS:
            self.tm_pending = (percentile(good, 0.5), n)
        if n < self.TM_MIN_WINDOWS or (n - self.tm_saved_n < 3 and self.tm_saved_n):
            return
        value = percentile(good, 0.5)
        self._record_tune(value)
        self.tm_saved_n, self.tm_saved_src = n, "win"
        if not self._quiet_tune_tick(value):
            self._tm_forecast(value)

    MEAS_HELD_FRAC = 0.95   # 1.0.4: вікно «тримає ціль», якщо його виміряний FPS ≥ стільки від цілі

    MEAS_LIMIT_FRAC = 0.97  # 1.0.4: ліміт нижчий за стільки від цілі графіки, а гра в нього впирається — «обмежено»

    def _meas_from(self, means, target, cs=None):
        """{"m", "m_med", "held", "cs"} з виміряних FPS 10-с вікон (вікна однакові за часом: кадри / час = середнє)."""
        means = [float(x) for x in means or [] if x]
        if not means or not target:
            return None
        return {"m": round(sum(means) / len(means), 1), "m_med": round(percentile(means, 0.5), 1),
                "held": round(sum(1 for x in means if x >= target * self.MEAS_HELD_FRAC) / len(means), 2),
                "cs": int(cs if cs is not None else 10 * len(means))}

    def _tm_measured(self, target):
        """1.0.4: виміряний FPS гри за чистими 10-с вікнами цієї сесії (без прогнозу за навантаженням GPU):
        {"m": кадри / час, "m_med": медіана вікон, "held": частка вікон ≥ 95 % цілі, "cs": чисті секунди} або None.
        Вікна, де гра впиралась у ВЛАСНИЙ ліміт FPS, нижчий за ціль графіки (Авто зі збереженою нижчою базою, MAKO ×2
        з базою 30 при цілі 40, ручна ціль вища за ліміт), — не доказ «не тягне»: окремо (lim, lim_s, cap)."""
        live = {id(w) for w in getattr(self, "tm_windows", None) or []}     # вікна скинуто (нова сходинка) — не наші
        good = [w for w in getattr(self, "tm_good", None) or [] if id(w) in live and len(w) > 3 and w[3]]
        if not good or not target:
            return None
        lim = [w for w in good if len(w) > 4 and w[4] and w[2] and float(w[4]) < target * self.MEAS_LIMIT_FRAC]
        free = [w for w in good if w not in lim]
        out = self._meas_from([w[3] for w in free], target) or {"cs": 0}
        if lim:
            out.update(lim_s=10 * len(lim), cap=round(percentile([float(w[4]) for w in lim], 0.5), 1))
            if not free:
                out["lim"] = True
        return out

    def _tm_forecast(self, value):
        """Що зміниться при наступному запуску — кажемо одразу, щоб можна було перезапустити гру."""
        import copy
        import autotune as AT
        if getattr(self, "quiet_next", None) == "res":
            return          # 0.95: з наступного запуску 1440×900 — інша драбина, прогноз для рідної вже не про неї
        entry = _load_json(TUNE_FILE, {}).get(self._tune_key())
        if not entry or not entry.get("steps"):
            return
        e = copy.deepcopy(entry)
        cur = int(e.get("level", 0))
        target = C.quality_target(self.settings, self.device, self._qgame())
        try:
            new, note = AT.decide(e, target, int(e["steps"]), max(int(e.get("user_level") or 0), int(e.get("eco_min") or 0)),
                                  quiet=self._quiet() != "off")
        except Exception as ex:  # noqa: BLE001
            decky.logger.warning(f"прогноз графіки: {ex}")
            return
        if self.tm_saved_n < self.TM_FORECAST_WINDOWS:
            return                                   # ще замало чистої гри для поради
        if entry.get("unreachable") == target:
            return                                   # уже сказали для цієї цілі — не повторюємо
        steps = int(e["steps"])
        mf = e.get("measured") or {}
        legacy = not (entry.get("last") or {}).get("src")     # замір старого формату — як раніше, за прогнозом
        if mf.get("level") == cur and mf.get("fps") is not None:
            value = float(mf["fps"])         # 1.0.4: у висновку й тості — виміряний FPS сходинки, а не прогноз запасу
        # рев'ю-2: «недосяжна» — лише за виміряним вердиктом (замало гри / власний ліміт нижче цілі — не підстава)
        by_meas = (mf.get("level") == cur and mf.get("verdict") == "fail") or legacy
        if "недосяжна" in (note or "") or (value < target * 0.95 and cur >= steps - 1 and by_meas):
            self._modify_tune(self.appid, lambda x: x.update(unreachable=target))
            if self._quiet_capped():
                self._notify("AutoFPS: тихий режим", self._quiet_advice_text(target))
                return
            self._notify("AutoFPS: ціль недосяжна",
                         f"≈{value:.0f} FPS при цілі {target}, а графіку далі знижувати нікуди. "
                         "Допоможе генерація кадрів (MAKO) або «Більше FPS: рендер 50 %» на вкладці FSR 4")
            return
        key = (new, bool(e.get("converged")))
        if key == getattr(self, "tm_forecast", None):
            return
        if key != getattr(self, "tm_fc_pending", None):
            self.tm_fc_pending = key         # прогноз має повторитись у наступному вікні — без «пилки»
            return
        if new != cur and self._fc_defer_for_res(value, target):
            return                           # тихий режим ще може вибрати 1440×900 — спершу його рішення
        self.tm_forecast = key
        # 0.96.1: тост-прогноз — щонайбільше один за сесію (R&C 20.12: «2/8», потім «4/8»; «8/8», потім «7/8»).
        # Уточнення — лише в журнал; остаточну сходинку autotune вибере на старті за всіма замірами сесії
        if getattr(self, "tm_fc_toasted", None) == "restart" or (new == cur and getattr(self, "tm_fc_toasted", None)):
            decky.logger.info(f"прогноз графіки уточнено: {note}" if new != cur
                              else f"прогноз графіки: сходинка {cur + 1}/{steps} без змін (≈{value:.0f} FPS)")
            return
        if new != cur:
            self.tm_fc_toasted = "restart"
            self._arb_fc_claim(note)
            self._notify("AutoFPS: графіку підібрано — перезапусти гру",
                         f"{self._fc_text(note, new, steps)}. Гра бере налаштування лише при старті: вийди й запусти знову")
        elif e.get("converged"):
            self.tm_fc_toasted = "same"
            self._notify("AutoFPS: графіка підібрана", note)
        else:
            self.tm_fc_toasted = "same"
            self._notify("AutoFPS: графіку заміряно",
                         f"На цих налаштуваннях ≈{value:.0f} FPS (ціль {target}). Уточнюю, поки граєш")

    @staticmethod
    def _fc_text(note, new, steps):
        """Текст прогнозу без обіцянки точної сходинки: заміри тривають до кінця сесії, і на старті autotune може
        вибрати сусідню (R&C 20.12: тост «8/8», а збереглась 7/8)."""
        s = re.sub(r"знижую до сходинки (\d+)/(\d+)", r"з наступного запуску графіка нижча (за цим заміром — сходинка \1/\2)",
                   str(note or ""))
        s = re.sub(r"підвищую до сходинки (\d+)/(\d+)",
                   r"з наступного запуску графіка вища (за цим заміром — сходинка \1/\2)", s)
        if s == str(note or ""):
            s = f"{s}. З наступного запуску — сходинка ≈{new + 1}/{steps}" if s else \
                f"З наступного запуску — сходинка ≈{new + 1}/{steps}"
        return s + ". Точну сходинку виберу на старті за всіма замірами цієї гри"

    def _fc_defer_for_res(self, value, target):
        """0.96.1 (PoE2 20.12): тихий режим ще може поставити 1440×900 (вимоглива гра, рідна роздільність) — прогноз
        «графіка нижче» не оголошуємо, доки тихий режим не вирішив (≥ 2 хв чистої гри). Інакше тост обіцяв «знижую до
        3/3», а за 30 с 1440×900 змінювала драбину — і на старті заміри рідної роздільності не діяли («вимірюю»)."""
        if self._quiet() == "off" or (getattr(self, "device", None) or {}).get("tv") or not self._quiet_res_ok():
            return False
        if getattr(self, "quiet_next", None) is not None or getattr(self, "arb", None) is not None:
            return False
        return self._live_s() < self.QUIET_LIVE_S

    def _arb_fc_claim(self, note):
        """Прогноз «графіка нижче з наступного запуску» оголошено — це і є зміна з наступного запуску цієї сесії:
        1440×900 / ще одна позначка тихого режиму в цій сесії вже ні (інакше драбина зміниться і рішення пропаде)."""
        if getattr(self, "arb", None) and (self.arb or {}).get("kind") != "gfx":
            return
        if self._arb_claim("gfx", f"підбір графіки: {note}") and getattr(self, "quiet_next", None) is None:
            self.quiet_next = "gfx"

    # ---------------- decision logic

    def _choose(self, p10):
        """Повертає (base, mult) для виміряного p10 нативного FPS."""
        tiers = self.device["tiers"]
        h = float(self.settings["headroom"])
        native = max([t for t in tiers if p10 >= t * h], default=tiers[0])
        if self.cur_info.get("opti_fg"):  # кадри генерує OptiScaler
            return native, 1
        # генерацію робить MAKO: множник його, підбираємо лише базу
        m = self.sfg
        if m < 2:
            return native, 1
        vrr_ok = self.device.get("vrr") and not self.device.get("tv")
        fit = [t for t in tiers if t <= native and (t * m in tiers or (vrr_ok and t * m <= self.device["max_hz"]))]
        if not fit and self.device.get("tv") and not self.device.get("vrr"):
            # генерацію вимкнути не можемо (її вмикає MAKO) — найнижчий рівний рівень
            fit = [min([t for t in tiers if t * m in tiers] or [tiers[0]])]
        return (max(fit), m) if fit else (native, 1)

    # ---------------- автопідбір графіки (дані пише bin/autotune.py)

    def _tune_key(self, appid=None):
        return f"{appid or self.appid}:{self.device['id']}"

    def _tune_entry(self, appid=None):
        # 1.0: tune.json — з кешу за mtime (статус меню, tick); запис гри — копією (викликачі можуть змінювати)
        tune = _load_json_cached(TUNE_FILE, {})
        e = tune.get(self._tune_key(appid)) if isinstance(tune, dict) else None
        return json.loads(json.dumps(e)) if isinstance(e, (dict, list)) else e

    def _tuning_active(self, entry):
        return bool(entry and self.settings["autotune"]
                    and entry.get("applied_level") is not None
                    and not entry.get("converged") and not entry.get("ineffective")
                    and not entry.get("disabled") and not entry.get("parked"))   # 1.0.4: власний ліміт нижче цілі

    def _record_tune(self, p10, lower_only=False, meas=None):
        """Записує p10 для поточної сходинки — autotune.py вирішить наступний крок. Гра зависла (кадри
        завмерли) — не пишемо: це не замір (0.95). tune.json — під замком (0.95)."""
        if getattr(self, "hung", False):
            return None
        try:
            with _tune_lock():
                return self._record_tune_locked(p10, lower_only, meas)
        except C.LockTimeout as e:
            # 1.0.2: без замка не пишемо; вікна заміру лишаються в пам'яті — запишуться з наступним заміром
            decky.logger.warning(f"замір графіки не записано — tune.json зайнятий ({e}); спробую з наступним")
            return None

    def _record_tune_locked(self, p10, lower_only=False, meas=None):
        if not self.tuning or self.device.get("tv"):
            return
        tune = _load_json(TUNE_FILE, {})
        entry = tune.get(self._tune_key())
        if not entry or entry.get("applied_level") is None:
            return
        target = C.quality_target(self.settings, self.device, self._qgame())
        last = entry.get("last")
        if lower_only and last and last.get("level") == entry["applied_level"]:
            p10 = (p10 + last["p10"]) / 2  # тривала важка ділянка — зсуваємо оцінку, а не беремо мінімум
        elif lower_only:
            return
        entry["last"] = {"level": entry["applied_level"], "p10": round(p10, 1),
                         "target": target, "t": int(time.time())}
        # 1.0.4: виміряне окремо від прогнозу (p10 — прогноз запасу): вердикт «тримає ціль» — лише за виміряним.
        # src — формат заміру 1.0.4: без виміряного (коротка проба, замало вікон) — «замало», а не запис старого формату
        if meas is not None:                     # проба без ліміту / вище ліміту — свої вікна й тривалість
            src = meas.get("src", "m1")
            meas = self._meas_from(meas.get("fps"), target, meas.get("cs")) or {"cs": 0}
        else:
            src, meas = "m1", self._tm_measured(target) or {"cs": 0}
        entry["last"].update(meas, est=round(p10, 1), src=src)
        # 1.0.6: умови для пропуску слабкої сходинки (autotune.skip_ok): живлення на дозволеній стелі, відеопам'ять зараз,
        # перегрів, зміна роздільності з наступного запуску
        try:
            pw = getattr(self, "pw", None)
            top = bool(pw is not None and pw.available and self.tdp_cur is not None
                       and int(self.tdp_cur) >= int(self._tdp_top())) if getattr(self, "tdp_state", "off") != "off" \
                else None
        except Exception:  # noqa: BLE001
            top = None
        ring = [x["gtt"] for x in (getattr(self, "ctx_ring", None) or []) if time.time() - x["t"] <= self.CTX_S]
        gtt_known = bool(ring and max(ring) > 0) or float(getattr(self, "gtt_peak", 0.0) or 0.0) > 0
        entry["last"].update(pw_top=top, gtt=round(max(ring + [float(getattr(self, "gtt_frac", 0.0) or 0.0)]), 3)
                             if gtt_known else None,              # рев'ю-2 M11: GTT не читається — невідомо
                             hot=bool(getattr(self, "hot", False) or getattr(self, "thermal_owned", False)),
                             res_chg=getattr(self, "quiet_next", None) == "res")
        if meas.get("m") is not None or meas.get("lim"):
            self._tm_verdict_log(p10, meas, target)
        if not lower_only:
            # 0.90: сходинка проходить, лише якщо й кадри рівні — 1% low і ривки за всю чисту гру сесії
            # (графіка за сесію не змінюється; ривки через підкачку не враховуються)
            st = self._smooth(getattr(self, "game_started", 0.0), span=self.SM_KEEP_S)
            sm_t = self._smooth_target(target)              # 1.0.4: плавність — відносно фактичного ліміту
            v = C.smooth_verdict(st, sm_t, strict=self._fg_strict(target), min_secs=self.SM_TUNE_MIN_S,
                                 mako=self._mako2())
            if v is not None:
                excuse = self._rough_excuse(st, sm_t, p10) if v == "bad" else None
                entry["last"].update(low1=round(C.smooth_low(st, self._fg_strict(target)), 1),
                                     stut=round(st["stutters_min"], 1),
                                     smooth=v != "bad" or bool(excuse))
                if excuse:
                    entry["last"]["rough_excused"] = excuse
                if v == "bad" and (getattr(self, "tm_forecast", None) is None
                                   or time.time() - getattr(self, "tm_log_t", 0.0) >= 120):
                    # 0.95: після «графіку підібрано» — у журнал не частіше ніж раз на 2 хв
                    self.tm_log_t = time.time()
                    held = st.get("avg", 0) >= target * 0.97
                    if excuse:
                        decky.logger.info(f"замір графіки: кадри нерівні через {excuse} — графіку не знижую "
                                          f"({C.smooth_text(st)}, оцінка {p10:.0f}) при цілі {target}")
                    else:
                        decky.logger.info("замір графіки: " + ("середнє тримає, але кадри нерівні" if held
                                                               else "середнє нижче цілі") +
                                          f" ({C.smooth_text(st)}) при цілі {target}")
        mark = getattr(self, "quiet_tune_mark", None)
        if mark == "hot" and int(entry.get("quiet_hot") or 0) >= self.QUIET_HOT_MAX:
            mark = None                              # через температуру вже знижено QUIET_HOT_MAX разів
        if mark:
            # тихий режим: на стелі не тримало ціль / APU гарячіший за ціль — ця сходинка «не тягне»
            entry["quiet_fail"] = sorted(set(int(x) for x in entry.get("quiet_fail", []))
                                         | {int(entry["applied_level"])})
            if mark == "hot" and not getattr(self, "quiet_hot_counted", False):
                self.quiet_hot_counted = True        # замір пишеться щохвилини — рахуємо раз за сесію
                entry["quiet_hot"] = int(entry.get("quiet_hot") or 0) + 1
        g = getattr(self, "tm_gpu", [])
        if len(g) >= 3:
            entry["last"]["gpu"] = round(percentile(g, 0.5), 1)
        entry["last"].update(self._tune_meta(entry))     # 0.95: умови заміру і «впритул у ліміт»
        _save_json(TUNE_FILE, tune)

    def _tm_verdict_log(self, est, meas, target):
        """1.0.4: у журнал — коли прогноз і виміряне кажуть різне (раз на зміну, без повторів щозаміру)."""
        import autotune as AT
        by_est = "тримає" if est >= target * 0.97 else "не тримає" if est < target * 0.95 else "на межі"
        v = AT.measured_verdict([dict(meas, src="m1", tg=target)], target)
        by_m = {"ok": "тримає", "fail": "не тримає", "edge": "на межі", "few": "замало гри",
                "limited": f"обмежено власним лімітом {meas.get('cap')}"}.get(v, "—")
        key = (by_est, by_m)
        if by_est == by_m or key == getattr(self, "tm_vlog", None):
            return
        self.tm_vlog = key
        got = (f"виміряно {meas['m']:.1f} FPS, {meas['held']:.0%} вікон ≥ 95 % цілі, {meas['cs']} с чистої гри"
               if meas.get("m") is not None else f"{meas.get('lim_s', 0)} с гри впритул у ліміт {meas.get('cap')}")
        decky.logger.info(f"замір графіки: прогноз ≈{est:.0f} FPS ({by_est}), {got} ({by_m}) при цілі {target} — "
                          "рішення за виміряним")

    ROUGH_HELD = 0.97        # 0.96.1: середнє тримає ціль…
    ROUGH_EST = 1.15         # …і оцінка запасу (замір сходинки) щонайменше стільки від цілі
    ROUGH_GTT = 0.85         # відеопам'ять (GTT) заповнена щонайменше на стільки — ривки від підвантаження
    ROUGH_MAKO_LOW = 0.70    # MAKO при базі ≥ 40: 1% low щонайменше стільки від цілі — генерація згладжує

    # 1.0.6: причина кожного ривка — у момент ривка, за кільцевим буфером останніх CTX_S секунд (GTT, PSI, упор у
    # потужність, частота GPU). Доказів замало — «невідомо» (Romeo: лише 6 з 20 ривків пояснює пам'ять)
    CTX_S = 60
    SPIKE_CLASSES = ("mem", "clock", "power", "load", "unknown")
    SPIKE_NAMES = {"mem": "пам'ять", "clock": "спад частоти GPU", "power": "упор у ліміт потужності",
                   "load": "підвантаження ресурсів", "unknown": "невідомо"}

    def _spike_tick(self, now):
        """Раз на тік: зразок контексту в кільцевий буфер і класифікація нових ривків з журналу MangoHud."""
        ring = [x for x in (getattr(self, "ctx_ring", None) or []) if now - x["t"] <= self.CTX_S]
        if not ring or now - ring[-1]["t"] >= 1.0:
            e = getattr(self, "energy_last", None) or {}
            if now - float(getattr(self, "psi_t", 0.0) or 0.0) >= 2.0 or not ring:
                self.psi_t, self.psi_v = now, self._psi_full_s()      # рев'ю: справжнє читання — не копія попереднього
            psi = getattr(self, "psi_v", None)
            ring.append({"t": now, "gtt": float(getattr(self, "gtt_frac", 0.0) or 0.0), "psi": psi,
                         "pwr": e.get("throttle") == "power" and now - float(e.get("t", 0) or 0) <= 10})
        self.ctx_ring = ring
        q = list(getattr(getattr(self, "reader", None), "spike_q", None) or [])
        if not q:
            return
        self.reader.spike_q = []
        cls = self.__dict__.setdefault("spike_cls", {})
        log = getattr(self, "spike_log", None) or []
        el_last = getattr(self.reader, "last_el", None)
        for sp in q:
            # рев'ю-2 M3: час саме цього рядка (пакет MangoHud читається разом) — за elapsed, не пізніше «зараз»
            t = now - min(10.0, max(0.0, float(el_last) - float(sp["el"]))) \
                if sp.get("el") is not None and el_last is not None else now
            c = self._spike_cause(sp, t)
            cls[c] = int(cls.get(c) or 0) + 1
            log.append((t, c))
        self.spike_log = log[-300:]

    def _spike_cause(self, sp, now):
        """Клас ривка: mem (підкачка росте / GTT ≥ 85 % і росте / простій через пам'ять PSI) → clock (частота GPU у ривку
        < 85 % медіани за 30 с) → power (упор у ліміт потужності при завантаженому GPU) → load (GPU простоює — потоки
        гри чекають ресурсів / шейдерів) → unknown."""
        ring = getattr(self, "ctx_ring", None) or []
        cur = ring[-1] if ring else {}
        g10 = [x["gtt"] for x in ring if now - x["t"] <= 10]
        p5 = [x["psi"] for x in ring if now - x["t"] <= 5 and x.get("psi") is not None]
        if (sp.get("swd") is not None and sp["swd"] > 0.05) \
                or (g10 and cur.get("gtt", 0) >= self.ROUGH_GTT and cur["gtt"] - min(g10) >= 0.01) \
                or (len(p5) >= 2 and p5[-1] - p5[0] >= 0.05):
            return "mem"
        clks = [c for t, c, _cpu, load in (getattr(self, "gpu_hw", None) or [])
                if now - t <= 30 and c and load is not None and load >= 50]
        if sp.get("clk") and len(clks) >= 5 and sp["clk"] < percentile(clks, 0.5) * 0.85:
            return "clock"
        if any(x.get("pwr") for x in ring if now - x["t"] <= 10) and (sp.get("gpu") is None or sp["gpu"] >= 85):
            return "power"
        if sp.get("gpu") is not None and sp["gpu"] < 50:
            return "load"
        return "unknown"

    def _spike_summary(self):
        """Для сесії й картки: {клас: кількість} і домінантна причина (≥ 5 ривків, ≥ половина — один клас, не «невідомо»)."""
        cls = {k: int(v) for k, v in (getattr(self, "spike_cls", None) or {}).items() if v}
        n = sum(cls.values())
        dom = max(cls, key=cls.get) if cls else None
        if not (n >= 5 and dom and dom != "unknown" and cls[dom] * 2 > n):      # нічия — без «переважно»
            dom = None
        return cls, dom, n

    def _rough_excuse(self, st, target, est=None):
        """0.96.1: «кадри нерівні» (1% low) не знижують сходинку графіки, якщо причина не в графіці (R&C 20.12: середнє
        39 при цілі 40, оцінка 49, 1% low 31 — а ривки від підкачки й GTT 91 %; графіку звели до мінімуму, ривки
        лишились). Повертає причину (для журналу) або None — тоді вирок «нерівні» діє, як у 0.90 (Stellar Blade:
        30 + MAKO, середнє 29 — там справді треба нижче)."""
        if not st or not target:
            return None
        avg = float(st.get("avg") or 0.0)
        held = avg >= target * self.ROUGH_HELD
        if held and est is not None and float(est) >= target * self.ROUGH_EST:
            return "підвантаження (середнє тримає, запас є)"
        # 1.0.6: лише недавнє — класи ривків за SM_KEEP_S і GTT за кільцевим буфером (CTX_S); старий пік сесії (а
        # з ним і давні ривки) пізніших ривків уже не пояснює
        now = time.time()
        recent = [c for t, c in (getattr(self, "spike_log", None) or []) if now - t <= self.CTX_S]   # рев'ю: недавні
        spk, spk_mem = len(recent), sum(1 for c in recent if c == "mem")
        try:                                         # рев'ю-2 M2: і довгі кадри «через пам'ять» — лише за CTX_S
            st60 = self._smooth(now - self.CTX_S, span=self.CTX_S, now=now) or {}
        except Exception:  # noqa: BLE001
            st60 = {}
        ev, ev_mem = int(st60.get("events") or 0), int(st60.get("events_mem") or 0)
        ring = [x["gtt"] for x in (getattr(self, "ctx_ring", None) or []) if now - x["t"] <= self.CTX_S]
        gtt = max(ring + [float(getattr(self, "gtt_frac", 0.0) or 0.0)])
        if (spk >= 5 and spk_mem * 2 > spk) or (ev_mem >= 3 and ev_mem > ev) or gtt >= self.ROUGH_GTT:
            return "пам'ять / підвантаження" + (f" (GTT {gtt:.0%})" if gtt >= self.ROUGH_GTT else "")
        if held and getattr(self, "sfg", 0) >= 2 and not self._fg_strict(target) \
                and float(st.get("low1") or 0.0) >= target * self.ROUGH_MAKO_LOW:
            return "підвантаження (MAKO згладжує, 1% low у межах)"
        return None

    def _tune_cond(self, entry=None):
        """Умови заміру графіки (0.95): у моделі «FPS від сходинки» порівнюємо лише заміри за тих самих умов."""
        if getattr(self, "quiet_res_on", False):
            res = "900p"
        elif getattr(self, "manual_res", False):
            res = "manual"
        else:
            res = "native"
        pw = getattr(self, "pw", None)
        cur = getattr(self, "tdp_cur", None)
        try:
            tdp = pw.key(cur) if pw is not None and cur is not None else None
        except Exception:  # noqa: BLE001
            tdp = None
        return {"mult": max(1, int(getattr(self, "sfg", 0) or 0)), "res": res, "quiet": self._quiet(),
                "tdp": tdp, "mem": int((entry or {}).get("mem_drop", 0) or 0), "ac": bool(getattr(self, "ac", False))}

    def _tune_meta(self, entry=None):
        return {"c": self._tune_cond(entry), "capped": bool(getattr(self, "tm_capped", False))}

    def _tune_queue(self):
        """Відкладені зміни записів tune.json: {ключ гри: [fn, …]} у порядку команд (1.0.2, рев'ю-2 №4)."""
        st = self.__dict__.get("_tune_q_st")
        if st is None:
            st = self.__dict__.setdefault("_tune_q_st", {"lock": threading.Lock(), "q": {}})
        return st

    def _modify_tune(self, appid, fn):
        """Зміна запису гри в tune.json під замком. 1.0.2 (рев'ю №3): замок не отримано — без нього НЕ пишемо
        (старий знімок перетер би новіші зміни обгортки): повтор пізніше в потоці io; повертає True — зміну
        прийнято (запишеться, коли замок звільниться), False — запису гри немає або повтор не заплановано.
        Рев'ю-2 №4: поки для гри чекає відкладена зміна, новіші стають у ту саму чергу — виконуються ПІСЛЯ неї,
        у порядку натискань (відкладене «Повернути оригінал» не скасує пізніше «Підібрати заново»)."""
        return self._modify_tune_key(self._tune_key(appid), fn)

    def _modify_tune_sync(self, appid, fn, tries=3, pause=1.0):
        """Зміна запису гри, від якої залежать інші дії (економ радника, рев'ю-4 №3): True — ЛИШЕ коли справді
        записано. Без черги відкладених змін: замок зайнятий — кілька спроб тут же (у потоці io), далі False;
        для гри вже чекають відкладені зміни — False одразу (не випереджаємо їх). Викликати не з циклу подій."""
        key = self._tune_key(appid)
        st = self._tune_queue()
        with st["lock"]:
            if key in st["q"]:
                return False
        for i in range(max(1, tries)):
            try:
                with _tune_lock():
                    tune = _load_json(TUNE_FILE, {})
                    entry = tune.get(key)
                    if not entry:
                        return False
                    fn(entry)
                    _save_json(TUNE_FILE, tune)
                    return True
            except C.LockTimeout as e:
                if i + 1 >= tries:
                    decky.logger.warning(f"tune.json ({key}): замок зайнятий ({e}) — зміну не записано")
                    return False
                time.sleep(pause)
            except OSError as e:
                decky.logger.warning(f"tune.json ({key}): не записано ({e!r})")
                return False
        return False

    def _modify_tune_key(self, key, fn):
        """_modify_tune за повним ключем запису (appid:пристрій) — і для «Повернути все» (рев'ю-3 №3: та сама черга)."""
        st = self._tune_queue()

        def job(fns):
            with _tune_lock():
                tune = _load_json(TUNE_FILE, {})
                entry = tune.get(key)
                if not entry:
                    return False
                for f in fns:
                    f(entry)
                _save_json(TUNE_FILE, tune)
                return True

        def flush():
            while True:
                with st["lock"]:
                    fns = list(st["q"].get(key) or [])
                if fns:
                    job(fns)                     # LockTimeout — черга лишається, повтор пізніше
                with st["lock"]:
                    q = st["q"].get(key) or []
                    del q[:len(fns)]
                    if not q:
                        st["q"].pop(key, None)
                        return

        def give_up():
            with st["lock"]:
                lost = st["q"].pop(key, None) or []
            if lost:                             # рев'ю-3 №2: черга не «зависає» — наступна команда піде одразу
                decky.logger.warning(f"tune.json ({key}): {len(lost)} відкладених змін так і не записано — облишено")
        with st["lock"]:
            if key in st["q"]:
                st["q"][key].append(fn)
                return True
        try:
            return job([fn])
        except C.LockTimeout as e:
            with st["lock"]:
                if key in st["q"]:
                    st["q"][key].append(fn)
                    return True
                st["q"][key] = [fn]
            if not self._retry_locked(flush, f"tune.json ({key})", e, on_fail=give_up):
                give_up()
                return False
            return True

    def _retry_locked(self, fn, what, err=None, tries=5, delay=5.0, on_fail=None):
        """1.0.2: замок файлу (tune.json / lessons.json) не отримано — зміну не пишемо без нього, а повторюємо через
        delay с у потоці io (до tries разів). Без циклу подій (тести, вивантаження) — лише журнал. on_fail — повтори
        вичерпано (зміну так і не записано)."""
        loop = getattr(self, "loop", None)
        why = "замок зайнятий" if err is None or isinstance(err, C.LockTimeout) else "помилка запису"
        if tries <= 0 or loop is None or getattr(self, "io", None) is None or getattr(self, "stopping", False):
            decky.logger.warning(f"{what}: {why} ({err}) — зміну не записано")
            if tries <= 0 and on_fail is not None:
                on_fail()
            return False
        decky.logger.info(f"{what}: {why} ({err}) — повторю через {delay:.0f} с")

        def attempt():
            try:
                fn()
            except Exception as e:  # noqa: BLE001 — рев'ю-3 №2: будь-яка помилка (диск заповнено) — обмежений повтор
                if not self._retry_locked(fn, what, e, tries - 1, delay, on_fail) and tries - 1 > 0 \
                        and on_fail is not None:
                    on_fail()                    # повтор не заплановано (вивантаження) — черга не має «зависнути»

        def later():
            try:
                loop.call_later(delay, lambda: self._run_io(attempt))
            except RuntimeError:                 # цикл подій закрито (вивантаження)
                if on_fail is not None:
                    on_fail()
        try:
            loop.call_soon_threadsafe(later)
        except RuntimeError:
            return False
        return True

    # ---- games.json: єдиний запис з ревізією (1.0.2, рев'ю №8)

    def _games_sync(self):
        st = self.__dict__.get("_games_sync_st")
        if st is None:
            st = self.__dict__.setdefault("_games_sync_st", {"rev": 0, "done": 0, "rev_lock": threading.Lock(),
                                                             "io_lock": threading.Lock()})
        return st

    def _games_snapshot(self):
        st = self._games_sync()
        with st["rev_lock"]:
            st["rev"] += 1
            return st["rev"], json.loads(json.dumps(self.games))

    def _write_games(self, rev, snap):
        """Записати знімок ревізії rev; новіший уже на диску — старий знімок пропускаємо (не перетирає)."""
        st = self._games_sync()
        with st["io_lock"]:
            if rev <= st["done"]:
                decky.logger.info(f"games.json: знімок {rev} застарілий (на диску вже {st['done']}) — пропущено")
                return False
            _save_json(GAMES_FILE, snap)
            st["done"] = rev
            return True

    def _games_bg(self, fn):
        """Фоновий запис games.json — у власному потоці (1.0.2, рев'ю-3 №8): не в черзі io, де може висіти steamosctl /
        xprop. Без плагінового циклу (тести, вивантаження) — через _run_io, як і раніше."""
        if getattr(self, "io", None) is None:
            return self._run_io(fn)
        pool = self.__dict__.get("_games_pool")
        if pool is None:
            import concurrent.futures
            pool = self.__dict__.setdefault("_games_pool", concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="afps-games"))

        def safe():
            try:
                fn()
            except Exception:  # noqa: BLE001
                decky.logger.exception("запис games.json")
        try:
            pool.submit(safe)
        except RuntimeError:                    # потік уже закрито (вивантаження) — тут
            safe()

    def _save_games(self):
        """Єдиний запис games.json: знімок self.games з номером ревізії. 1.0.2 (рев'ю-3 №8): з циклу подій — завжди
        у фоновому потоці (цикл подій не чекає ні замка, ні диска з fsync); ревізія не дасть старішому знімку перетерти
        новіший, а незаписане дописується при вивантаженні. З інших потоків — одразу."""
        rev, snap = self._games_snapshot()
        if getattr(self, "io", None) is not None and threading.current_thread() is threading.main_thread():
            self._games_bg(lambda: self._write_games(rev, snap))
            return True
        return self._write_games(rev, snap)

    def _save_games_bg(self):
        """Те саме, але сам запис — завжди у фоні (callable не чекає диска); застарілим він не перетре новіший."""
        rev, snap = self._games_snapshot()
        self._games_bg(lambda: self._write_games(rev, snap))

    def _write_games_direct(self, data):
        """Запис games.json не з self.games (підготовка до видалення — дані з файла): під тим самим замком запису,
        щоб не перемежовувався з чергою; наступна ревізія з self.games усе одно новіша."""
        with self._games_sync()["io_lock"]:
            _save_json(GAMES_FILE, data)

    def _remember(self, base=None, mult=None):
        """Зберігає рішення для гри. mult — множник для НАСТУПНОГО запуску."""
        if not self.appid:
            return
        base = self.base if base is None else base
        mult = self.mult if mult is None else mult
        key = self._level_key()
        old = self.games.get(key)
        # 1.0: усі інші поля запису лишаються — лічильник сесій (sess_n), позначки з терміном (marks), порівняння
        # турбо (boost), обмежувачі… До 1.0 запис перебудовувався за списком полів, і кожен збережений рівень
        # стирав пам'ять навчання (пробні спуски живлення й частоти GPU не наставали ніколи)
        self.games[key] = {
            **(old if isinstance(old, dict) else {}),
            "base": base, "mult": mult,
            "native_p10": round(self.native_p10, 1),
            "device": self.device["id"], "updated": int(time.time()),
        }
        self._save_games()
        self._fg_next(self.appid, 1)            # генерацію вмикає MAKO, не обгортка

    def _start_probe(self, now, upgrade=False):
        self.phase, self.phase_t, self.samples = "probe", now, []
        # 0.95: проба вгору пам'ятає, з якого рівня пішла, — гірший результат не зберігаємо
        self.probe_from = (self.base, self.mult, self.native_p10) if upgrade else None
        if self.pw.available and (self.tdp_state != "off" or self._tdp_wanted() != "off") \
                and not (upgrade and getattr(self, "hot", False)):
            # проба вгору — на найвищій ДОЗВОЛЕНІЙ сходинці (стеля тихого режиму й температурна стеля
            # враховані), а не на вже зниженому спуском живленні: інакше «запасу» не видно ніколи
            self._tdp_set(self._tdp_top() if upgrade else self._quiet_hold_level(), "(замір без обмежень" +
                          (", тихий режим)" if self._quiet() != "off" else ")"))
            if self.tdp_orig is not None:
                self.tdp_state, self.tdp_key = "max", None
        self.last_probe = now
        self.message = "Вимірюю, скільки гра тягне без обмеження…"
        self._apply()

    def _lock(self, base, mult, now, why, detail="", save=True):
        self.mon_avgs = []          # новий рівень — середнє рахуємо заново
        self._sm_mark("level")      # і плавність теж
        old_out = self._out_fps() if self.phase == "locked" else 0
        self.base, self.mult = base, mult
        self.phase, self.phase_t, self.samples = "locked", now, []
        self.bad_windows = self.idle_windows = 0
        fg = f" + FG ×{mult} → {base * mult}" if mult > 1 else ""
        self.message = f"{why}: {base} FPS{fg}"
        self._apply()
        if self.tdp_key != self._tdp_saved_key() or self.tdp_state == "off":
            self._tdp_begin()
        self._boost_maybe()
        if save:
            self._remember()
        if base * mult != old_out:
            body = f"Ліміт {base} FPS"
            body += (f", генерація кадрів ×{mult} → {base * mult} FPS на екрані"
                     if mult > 1 else ", без генерації кадрів")
            if detail:
                body = f"{detail}. {body}"
            self._notify(f"AutoFPS: {base * mult} FPS", body)

    def _step_down(self, now, p10, why=None):
        """Середнє за хвилину гри нижче цілі (або кадри стабільно нерівні — why): на ОДИН рівень нижче.
        У пам'ять гри — лише якщо таке саме зниження було і в попередній сесії (одна важка сцена не
        псує гру назавжди)."""
        tiers = self.device["tiers"]
        lower = [t for t in tiers if t < self.base]
        if self.device.get("tv") and not self.device.get("vrr"):
            lower = [t for t in self._tv_bases() if t < self.base] or lower
        if not lower:
            self.message = "Гра не тримає навіть 30 FPS — знизьте графіку в грі"
            return
        if self.session_drops >= 1 and p10 >= self.base * 0.75:
            self.message = f"Середнє {p10:.0f} FPS — трохи нижче {self.base}, рівень не міняю"
            return
        why = why or f"Гра не тримала {self.base} FPS (у середньому {p10:.0f})"
        new = lower[-1]
        key = self._level_key()
        g = self.games.get(key) or {}
        sess = int(self.game_started)
        # 0.95: підтвердження — лише дві сесії ПОСПІЛЬ. drop_seq — лічильник сесій, що щось кажуть про рівень
        # (зниження або ≥ 10 хв чистої гри, _level_session_end); позначка пам'ятає номер своєї сесії. Між
        # ними була чиста сесія — номер не збігається (та й позначку чиста сесія вже зняла). Стара позначка
        # без номера (до 0.95 вона не знімалась ніколи) — не підтвердження
        seq = int(g.get("drop_seq") or 0)
        pend = g.get("drop_pending") or {}
        hold = self._arb_hold_reason()
        save = False
        if hold:
            # 0.96 (арбітр): графіку ще підбирають / щойно змінено / зміна з наступного запуску вже є — ліміт
            # нижче лише на цю сесію, позначку зниження не ставимо (ланцюжок «двічі поспіль» переривається)
            self._arb_note(f"ліміт {new} FPS лише на цю сесію — {hold}")
        elif bool(pend) and pend.get("seq") is not None and pend.get("session") != sess \
                and int(pend["seq"]) == seq and new <= int(pend.get("base", new)):
            alt = self._arb_drop_confirmed(p10, why, pend.get("p10"))
            if alt == "keep":
                # зміну відкладено — позначка лишається до наступної сесії (drop_seq у кінці сесії теж +1)
                g["drop_pending"] = dict(pend, seq=seq + 1, session=sess)
            elif alt:
                g.pop("drop_pending", None)
            elif self._arb_claim("limit", f"зниження до {new} FPS вдруге поспіль"):
                g.pop("drop_pending", None)
                save = True
                decky.logger.info(f"рівень {new} FPS: зниження вдруге поспіль — запам'ятав для гри")
        else:
            g["drop_pending"] = {"base": new, "session": sess, "seq": seq + 1, "t": int(time.time()),
                                 "p10": round(p10, 1)}
            self._arb_note(f"ліміт {new} FPS на цю сесію; запам'ятаю, якщо повториться в наступній")
        self.games[key] = g
        if not save:
            self._save_games()
        self.session_drops += 1
        self._lock(new, self.mult if self.sfg >= 2 else 1, now, "Знизив рівень", why, save=save)

    # ---------------- 0.96: арбітр одного просідання
    # Одна важка хвилина могла водночас дати нижчий ліміт FPS, 1440×900 / quiet_fail, нижчу сходинку графіки й дію
    # _quiet_tune_tick — наступний запуск отримував подвійне зниження. Порядок: спершу живлення (як і було), далі
    # нижчий ліміт лише на цю сесію, і щонайбільше ОДНА зміна «з наступного запуску» — графіка, 1440×900 або ліміт.
    ARB_LABEL = {"gfx": "графіка нижче", "res": "вихід 1440×900", "limit": "нижчий ліміт FPS"}

    def _arb_note(self, text):
        """Рядок у журнал рішень сесії (у кінці — одним рядком у журнал плагіна й у sessions.jsonl → decision)."""
        log = getattr(self, "arb_log", None)
        if log is None:
            log = self.arb_log = []
        if not log or log[-1] != text:
            log.append(text)
            del log[:-12]
        decky.logger.info(f"арбітр: {text}")

    def _arb_claim(self, kind, why):
        """Зайняти єдину зміну «з наступного запуску» цієї сесії. False — уже зайнята іншою."""
        cur = getattr(self, "arb", None)
        if cur and cur.get("kind") != kind:
            self._arb_note(f"{self.ARB_LABEL.get(kind, kind)} — ні: з наступного запуску вже "
                           f"{self.ARB_LABEL.get(cur['kind'], cur['kind'])} ({cur.get('why', '')})")
            return False
        if not cur:
            self.arb = {"kind": kind, "why": why}
            self._arb_note(f"з наступного запуску — {self.ARB_LABEL.get(kind, kind)}: {why}")
        return True

    def _arb_release(self, kind):
        cur = getattr(self, "arb", None)
        if cur and cur.get("kind") == kind:
            self.arb = None

    def _gfx_unverified(self):
        """Графіку цього запуску ще підбирають або щойно змінено — наступна сесія її ще не перевірила."""
        return bool(getattr(self, "tuning", False) or getattr(self, "tune_changed", False))

    def _arb_hold_reason(self):
        """Чому нижчий ліміт — лише на цю сесію (None — можна вести позначку «двічі поспіль»)."""
        if self._probe_active():
            return "іде пробний спуск живлення / частоти GPU"
        if getattr(self, "tuning", False):
            return "графіку ще підбирають"
        if getattr(self, "tune_changed", False):
            return "графіку щойно змінено, спершу її перевірить наступна сесія"
        cur = getattr(self, "arb", None)
        if cur and cur.get("kind") != "limit":
            return f"з наступного запуску вже {self.ARB_LABEL.get(cur['kind'], cur['kind'])}"
        return None

    def _arb_drop_confirmed(self, p10, why, prev=None):
        """Зниження вдруге поспіль: що змінити з наступного запуску замість (або замість ні) ліміту.
        max_quiet — ціль фіксована: 1440×900 / графіка нижче; інші режими — графіка, якщо її ще є куди знижувати,
        інакше ліміт. Повертає True — вибрано іншу зміну, "keep" — відкладено, False — ліміт."""
        q = self._quiet()
        if q == "max_quiet" and self._quiet_can_lower():
            self._quiet_mark("fps", f"двічі поспіль не тримала {self.base} FPS")
            if getattr(self, "quiet_next", None) is not None:
                return True
            self._arb_note("тихий режим: 1440×900 / графіку нижче поки не можна (замало чистої гри) — ліміт не "
                           "зберігаю, перевірю в наступній сесії")
            return "keep"
        if q != "max_quiet" and getattr(self, "quiet_gfx_can", False) and self.settings.get("autotune") \
                and not self.device.get("tv"):
            if getattr(self, "quiet_next", None) is not None or \
                    not self._arb_claim("gfx", f"двічі поспіль не тримала {self.base} FPS — графіка, а не ліміт"):
                return "keep"
            self.quiet_next = "gfx"                  # одна зміна за запуск і для тихого режиму
            self._gfx_reopen(p10, why, prev)
            return True
        return False

    def _gfx_reopen(self, p10, why, prev=None):
        """Підібрану графіку відкрити знову з поточної сходинки: просідання обох сесій (prev — хвилина минулої, з
        drop_pending) — заміри цієї сходинки (history + last), як у підборі; старі заміри цієї й кращих сходинок
        застаріли (гра стала важчою), тож геть — інакше середнє з ними знову дало б «тягне»."""
        appid, cond, target = str(self.appid), self._tune_cond(), C.quality_target(self.settings, self.device,
                                                                                    self._qgame())

        def fn(e):
            if e.get("applied_level") is None:
                return
            lvl = int(e["applied_level"])
            now = int(time.time())
            hist = [h for h in e.get("history") or [] if isinstance(h, dict) and int(h.get("level", -1)) > lvl]
            hist.append({"level": lvl, "p10": round(float(prev if prev else p10), 1), "c": cond, "capped": False})
            e["history"] = hist
            e.pop("converged", None)
            e.pop("unreachable", None)
            e["ok"] = [x for x in e.get("ok") or [] if int(x) > lvl]
            e["last"] = {"level": lvl, "p10": round(p10, 1), "target": target, "t": now, "c": cond, "capped": False}
            e["reopen"] = {"t": now, "why": "drop", "p10": round(p10, 1)}
        self._run_io(lambda: self._modify_tune(appid, fn))
        decky.logger.info(f"графіка: {why} — підбір відкрито знову, сходинку нижче з наступного запуску")
        self._notify("AutoFPS: графіка нижче з наступного запуску",
                     f"Гра двічі поспіль не тримала {self.base} FPS — з наступного запуску графіка на сходинку нижча "
                     "замість нижчого ліміту FPS. Перезапусти гру")

    def _arb_save_probe(self, base):
        """Замір без ліміту в сесії підбору графіки дав нижчий рівень, ніж збережений: лише на цю сесію (графіку ще
        підбирають — інакше наступний запуск отримав би і нижчу графіку, і нижчий ліміт)."""
        if not self._gfx_unverified():
            return True
        sv = self._saved_level()
        try:
            sb = int(sv.get("base")) if sv.get("device") == self.device["id"] and sv.get("base") else None
        except (TypeError, ValueError):
            sb = None
        if sb is not None and base < sb:
            self._arb_note(f"ліміт {base} FPS лише на цю сесію (збережено {sb}) — графіку ще підбирають")
            return False
        return True

    def _arb_session_end(self):
        """Кінець гри: рішення арбітра — одним рядком у журнал плагіна (у sessions.jsonl — поле decision)."""
        log = getattr(self, "arb_log", None) or []
        if log and getattr(self, "appid", None):
            decky.logger.info(f"арбітр сесії {self.appid}: " + "; ".join(log))

    def _arb_text(self):
        log = getattr(self, "arb_log", None) or []
        return "; ".join(log)[:600] if log else None

    DROP_CLEAN_S = 600      # чиста сесія: ≥ 10 хв гри на рівні без зниження — позначку зниження знімаємо
    UP_SESS_MIN_S = 300     # сесія з ≥ 5 хв гри рахується для проби вгору «раз на UP_EVERY_SESS сесій»
    UP_EVERY_SESS = 3
    UP_TIMER_S = 900        # у сесії: 15 хв на рівні без зниження, а минулий замір мав запас — проба вгору

    def _level_session_end(self):
        """Кінець гри (0.95): лічильники для позначки зниження й проби вгору (у пам'ять рівня гри)."""
        if not getattr(self, "appid", None) or not getattr(self, "device", None):
            return
        played = 10 * len(getattr(self, "sess_win", None) or [])     # 10-секундні вікна гри на рівні
        drops = int(getattr(self, "session_drops", 0) or 0)
        key = self._level_key()
        changed = False
        if drops or played >= self.DROP_CLEAN_S:
            g = self.games.setdefault(key, {})
            g["drop_seq"] = int(g.get("drop_seq") or 0) + 1
            if not drops and g.pop("drop_pending", None) is not None:
                decky.logger.info(f"рівень FPS: {played // 60} хв гри без зниження — позначку зниження знято")
            changed = True
        if played >= self.UP_SESS_MIN_S:
            g = self.games.setdefault(key, {})
            g["up_n"] = int(g.get("up_n") or 0) + 1
            changed = True
        if changed:
            self._save_games()

    # ---------------- 0.96: позначки з терміном — повторні перевірки (autofps_common.mark_*)
    PROBE_LONG_S = 600      # довга сесія: ≥ 10 хв гри на рівні
    PROBE_EVERY = 5         # пробний спуск збереженого живлення / частоти GPU — раз на стільки довгих сесій із запасом
    PROBE_GPU_MAX = 90      # «із запасом»: медіана навантаження GPU сесії нижче (і ціль трималась)
    GPU_RETEST_SESS = 10    # «лише авто» для частоти GPU (gpu_fail / gpu_starved) — перевірка знову через 10 сесій…
    GPU_RETEST_DAYS = 14    # …або 14 днів
    DRIFT_LO = 0.92         # зсув після підбору: хвилинне середнє нижче цілі × це дві сесії поспіль — підбір знову
    DRIFT_HI = 1.25         # …вище цілі × це дві сесії поспіль — проба сходинки вище
    DRIFT_MIN_MIN = 5       # щонайменше стільки хвилин чистої гри в сесії
    SAFE_PROBE_DAYS = 7     # безпечний режим (гра тричі закривалась на старті) — проба звичайного через 7 днів
    SAFE_PROBE_EVERY_S = 3600

    def _sess_n(self):
        g = (getattr(self, "games", None) or {}).get(str(getattr(self, "appid", "") or "")) or {}
        return int(g.get("sess_n") or 0)

    def _sess_held(self):
        """Сесія тримала ціль із запасом: без зниження рівня, без підйому живлення, без зависання; середнє ≥ 97 %
        рівня і GPU не впритул (медіана < PROBE_GPU_MAX)."""
        if int(getattr(self, "session_drops", 0) or 0) or getattr(self, "tdp_rescued", False) \
                or self._hang_blocks() or not getattr(self, "base", 0):
            return False
        avgs = [w[0] for w in getattr(self, "sess_win", None) or []]
        if not avgs or (not self._vrr() and sum(avgs) / len(avgs) < self.base * 0.97):
            return False
        gpus = getattr(self, "sess_gpu", None) or []
        return not gpus or percentile(gpus, 0.5) < self.PROBE_GPU_MAX

    def _probe_marks(self):
        """Позначки збережених «живлення / частота GPU», що діяли в цій сесії (для лічильника сесій із запасом)."""
        out = []
        if self.tdp_state == "settled" and self.tdp_key and self.tdp_cur is not None \
                and not getattr(self, "quiet_temp", False) and not getattr(self, "thermal_owned", False):
            out.append(f"tdp:{self.tdp_key}")
        if self.gpu_state == "settled" and self.gpu_cur is not None and self.gpu_key:
            out.append(f"gpu:{self.gpu_key}")
        return out

    def _probe_due(self, name):
        """Час пробного спуску: PROBE_EVERY довгих сесій із запасом (після невдалих проб — рідше, до ×3)
        і остання сесія теж тримала із запасом."""
        g = (getattr(self, "games", None) or {}).get(str(self.appid)) or {}
        m = C.mark_get(g, name, create=False)
        if not m:
            return False
        k = max(1, min(C.MARK_MAX_MULT, int(m.get("n") or 1)))
        return bool(m.get("last_ok")) and int(m.get("ok") or 0) >= self.PROBE_EVERY * k

    def _probe_reset(self, name):
        g = self.games.setdefault(str(self.appid), {})
        m = C.mark_get(g, name, sess=self._sess_n())
        m.update(ok=0, last_ok=False, probe_t=int(time.time()))
        self._save_games()

    def _probe_result(self, name, ok):
        """Пробний спуск: вдався — позначка з нуля (n=1); ні — n+1 (наступна проба рідше)."""
        if not name or not getattr(self, "appid", None):
            return
        g = self.games.setdefault(str(self.appid), {})
        m = C.mark_get(g, name, sess=self._sess_n())
        m["n"] = 1 if ok else min(C.MARK_MAX_MULT, int(m.get("n") or 1) + 1)
        m["t"] = int(time.time())
        self._save_games()

    def _learn_session_end(self):
        """Кінець гри (0.96): лічильник сесій гри (терміни позначок), «тримала із запасом» для збережених живлення й
        частоти GPU, зсув після підбору графіки."""
        if not getattr(self, "appid", None) or not getattr(self, "device", None):
            return
        played = 10 * len(getattr(self, "sess_win", None) or [])
        g = self.games.setdefault(str(self.appid), {})
        changed = False
        if played >= self.UP_SESS_MIN_S:
            g["sess_n"] = int(g.get("sess_n") or 0) + 1
            changed = True
        if played >= self.PROBE_LONG_S:
            held = self._sess_held()
            for name in self._probe_marks():
                m = C.mark_get(g, name, sess=int(g.get("sess_n") or 0))
                m["ok"] = int(m.get("ok") or 0) + 1 if held else 0
                m["last_ok"] = held
                changed = True
        if changed:
            self._save_games()
        self._parked_session_end()
        self._drift_session_end()

    def _sess_minute_value(self, key="sess_est"):
        """Хвилинне середнє сесії: медіана середніх по хвилинах (6 вікон по 10 с чистої гри); None — замало гри.
        key: sess_est — з прогнозом запасу (проба вгору), sess_meas — виміряне (1.0.4: «не тримає ціль»)."""
        est = [x for x in getattr(self, key, None) or [] if x is not None]   # None — вікно впритул у власний ліміт
        mins = [sum(est[i:i + 6]) / 6 for i in range(0, len(est) - 5, 6)]
        if len(mins) < self.DRIFT_MIN_MIN:
            return None
        return percentile(mins, 0.5)

    def _drift_session_end(self):
        """Зсув після підбору (0.96): графіку підібрано (converged), а гра дві сесії поспіль тримає хвилинне середнє
        < 0.92 × цілі — підбір відкривається знову з поточної сходинки; ≥ 1.25 × цілі — проба сходинки вище (не вище
        за налаштування гравця). Лише чиста гра: без завмерлих кадрів, не під час підбору, не на телевізорі."""
        if getattr(self, "tuning", False) or self._hang_blocks() or self.device.get("tv") \
                or not self.settings.get("autotune") or not getattr(self, "appid", None):
            return
        # повз арбітра — ні: у сесії вже є зміна «з наступного запуску» (arb / тихий режим), ліміт знижували посеред
        # сесії (вікна впирались у тимчасово нижчий ліміт) або відеопам'ять дійшла до межі — сесію не рахуємо
        if getattr(self, "arb", None) or getattr(self, "quiet_next", None) is not None \
                or int(getattr(self, "session_drops", 0) or 0) or getattr(self, "gtt_hit", False):
            return
        val = self._sess_minute_value()
        if val is None:
            return
        appid, cond = str(self.appid), self._tune_cond()
        target = C.quality_target(self.settings, self.device, self._qgame())
        # 1.0.4: «гра стала важчою» (нижче цілі) — за виміряним FPS, не за прогнозом запасу; проба вгору — за прогнозом.
        # Вікна впритул у ВЛАСНИЙ ліміт, нижчий за ціль графіки (None у sess_meas), — не доказ: більшість таких — без «нижче»
        meas = list(getattr(self, "sess_meas", None) or [])
        if not meas:
            val_lo = val                             # без виміряних вікон (старі сесії) — як до 1.0.4
        elif sum(1 for x in meas if x is None) * 2 >= len(meas):
            val_lo = None
            decky.logger.info(f"графіка {appid}: сесія переважно впритул у ліміт FPS, нижчий за ціль {target} — "
                              "«гра стала важчою» не оцінюю")
        else:
            val_lo = self._sess_minute_value("sess_meas")
        # max_quiet: запас FPS — спершу на тихіше живлення; графіку вгору лише з найнижчої сходинки живлення
        up_ok = self._quiet() != "max_quiet" or (getattr(self, "tdp_cur", None) is not None
                                                 and self._tdp_down(self.tdp_cur) is None)
        res = {}

        def fn(e):
            if not e.get("converged") or e.get("ineffective") or e.get("disabled") or e.get("user_override") \
                    or e.get("applied_level") is None:
                e.pop("drift", None)
                return
            lvl, steps = int(e["applied_level"]), int(e.get("steps") or 0)
            floor = max(int(e.get("user_level") or 0), int(e.get("eco_min") or 0))
            now = int(time.time())
            d = e.get("drift") if isinstance(e.get("drift"), dict) else {}
            # проба вгору після невдалої — не частіше ніж раз на 10 запусків / 14 днів (з кожною новою — рідше):
            # інакше «запас → проба → не тягне → назад → запас» крутилось би кожні три сесії
            dm = e.get("drift_marks") if isinstance(e.get("drift_marks"), dict) else {}
            mk = C.mark_get(dm, "hi", create=False)
            hi_ok = mk is None or C.mark_due(mk, int(e.get("runs") or 0), now, 10, 14)
            if val_lo is not None and val_lo < target * self.DRIFT_LO and lvl < steps - 1 \
                    and e.get("unreachable") != target:
                pts = (list(d.get("pts") or []) if d.get("lo") else [])[-1:] + [round(val_lo, 1)]
                d = {"lo": int(d.get("lo") or 0) + 1, "pts": pts, "t": now}
            elif val >= target * self.DRIFT_HI and lvl > floor and hi_ok and up_ok:
                pts = (list(d.get("pts") or []) if d.get("hi") else [])[-1:] + [round(val, 1)]
                d = {"hi": int(d.get("hi") or 0) + 1, "pts": pts, "t": now}
            else:
                e.pop("drift", None)
                return
            if int(d.get("lo") or 0) >= 2:
                # заміри на цій і кращих сходинках застаріли (гра стала важчою: інший рівень / оновлення)
                hist = [h for h in e.get("history") or [] if isinstance(h, dict) and int(h.get("level", -1)) > lvl]
                hist.append({"level": lvl, "p10": d["pts"][0], "c": cond, "capped": False})
                e["history"] = hist
                e["last"] = {"level": lvl, "p10": d["pts"][-1], "target": target, "t": now, "c": cond,
                             "capped": False}
                e["ok"] = [x for x in e.get("ok") or [] if int(x) > lvl]
                for k in ("converged", "drift", "unreachable"):
                    e.pop(k, None)
                e["drift_reopen"] = {"t": now, "kind": "lo", "pts": d["pts"]}
                res["kind"], res["pts"], res["lvl"], res["steps"] = "lo", d["pts"], lvl, steps
            elif int(d.get("hi") or 0) >= 2:
                up = lvl - 1
                hist = [h for h in e.get("history") or [] if isinstance(h, dict) and int(h.get("level", -1)) >= lvl]
                hist.append({"level": lvl, "p10": d["pts"][-1], "c": cond, "capped": True})
                e["history"] = hist
                for k in ("failed", "rough"):
                    if k in e:
                        e[k] = [x for x in e[k] if int(x) != up]
                if isinstance(e.get("failed_sus"), dict):
                    e["failed_sus"].pop(str(up), None)
                for k in ("converged", "drift", "last"):
                    e.pop(k, None)
                e["level"] = up
                e["drift_reopen"] = {"t": now, "kind": "hi", "from": lvl}
                C.mark_hit(dm, "hi", now, int(e.get("runs") or 0))
                e["drift_marks"] = dm
                res["kind"], res["pts"], res["lvl"], res["steps"] = "hi", d["pts"], lvl, steps
            else:
                e["drift"] = d
                res["kind"], res["pts"] = "wait", d["pts"]

        def job():
            self._modify_tune(appid, fn)
            self._on_loop(lambda: self._drift_done(appid, target, res))
        self._run_io(job)

    def _drift_done(self, appid, target, res):
        kind = res.get("kind")
        if not kind:
            return
        pts = ", ".join(f"{p:.0f}" for p in res.get("pts") or [])
        if kind == "wait":
            decky.logger.info(f"графіка {appid}: хвилинне середнє {pts} FPS при цілі {target} — ще одна така сесія, "
                              "і підбір відкриється знову")
            return
        steps = res.get("steps") or 0
        if kind == "lo":
            decky.logger.info(f"графіка {appid}: дві сесії поспіль {pts} FPS при цілі {target} — підбір знову "
                              f"з поточної сходинки {res['lvl'] + 1}/{steps}")
            self._notify("AutoFPS: графіку підберу знову",
                         f"Дві сесії поспіль ≈{pts} FPS при цілі {target} — гра стала важчою. З наступного запуску "
                         "графіку підберу знову (з поточної сходинки), а не знижуватиму ліміт FPS")
        else:
            decky.logger.info(f"графіка {appid}: дві сесії поспіль {pts} FPS при цілі {target} — проба сходинки "
                              f"{res['lvl']}/{steps}")
            self._notify("AutoFPS: є запас FPS",
                         f"Дві сесії поспіль ≈{pts} FPS при цілі {target}. З наступного запуску спробую графіку на "
                         "сходинку вищу (не вище твоїх налаштувань) — якщо не потягне, поверну")

    def _safe_probe_tick(self, now):
        """Безпечний режим (обгортка: гра тричі закривалась на старті → mode_<appid> = safe) знімався лише вручну. Через
        SAFE_PROBE_DAYS — проба звичайного режиму (файл safeprobe_<appid>: одне швидке закриття — і назад у безпечний).
        Між іграми, раз на годину, файли — у потоці io."""
        if now - float(getattr(self, "safe_probe_t", 0.0) or 0.0) < self.SAFE_PROBE_EVERY_S:
            return
        self.safe_probe_t = now

        def job():
            if os.path.isfile(CURRENT_FILE):
                return                               # гра запускається / йде — обгортка вже прочитала режим
            pending = [p for p in glob.glob(os.path.join(CFG_DIR, "safeprobe_*"))
                       if not os.path.basename(p).startswith("safeprobe_fail_")
                       and now - os.path.getmtime(p) < self.SAFE_PROBE_PENDING_S]
            if pending:
                return                               # проба по одній грі за раз
            due = []
            for fn in glob.glob(os.path.join(CFG_DIR, "mode_*")):
                appid = os.path.basename(fn).split("_", 1)[1]
                try:
                    if _read(fn).strip() != "safe":
                        continue
                    fails = re.sub(r"\D", "", _read(os.path.join(CFG_DIR, f"safeprobe_fail_{appid}")) or "")
                    days = self.SAFE_PROBE_DAYS * 2 ** min(3, int(fails or 0))    # невдалі проби — рідше
                    age = now - os.path.getmtime(fn)
                    if age >= days * 86400:
                        due.append((age, appid, fn, days))
                except (OSError, AttributeError, ValueError):
                    continue
            if not due:
                return
            _age, appid, fn, days = max(due)          # найдавніша — одна за раз, один тост
            try:
                with open(os.path.join(CFG_DIR, f"safeprobe_{appid}"), "w") as f:
                    f.write(str(int(now)))
                with open(fn, "w") as f:
                    f.write("full\n")
            except OSError:
                return
            self._on_loop(lambda: self._safe_probe_done(appid, days))
        self._run_io(job)

    SAFE_PROBE_PENDING_S = 14 * 86400   # незавершена проба (гру не запускали) блокує наступну не довше

    def _safe_probe_done(self, appid, days=None):
        days = days or self.SAFE_PROBE_DAYS
        decky.logger.info(f"безпечний режим {appid}: {days}+ днів — наступний запуск звичайний (проба)")
        self._notify("AutoFPS: пробую звичайний режим",
                     f"{self._game_name(appid)}: безпечний режим стоїть понад {days} днів. Наступний запуск — "
                     "звичайний; якщо гра знову закриється на старті, безпечний режим повернеться сам")

    def _up_next(self):
        """Наступний рівень FPS гри вище поточного, на який можна пробувати (None — нікуди).
        max_quiet — ціль фіксована (40 × 2 MAKO), вгору не пробуємо; quiet — не вище вибраної цілі."""
        q = self._quiet()
        if q == "max_quiet":
            return None
        tiers = list(self.device["tiers"])
        if self.device.get("tv") and not self.device.get("vrr"):
            tiers = self._tv_bases()
        m = self.mult if getattr(self, "sfg", 0) >= 2 else 1
        up = [t for t in tiers if t > self.base and t * m <= self.device["tiers"][-1]]
        if q != "off":
            cap = C.quality_target(self.settings, self.device, self._qgame())
            up = [t for t in up if t <= cap]
        return min(up) if up else None

    def _up_due(self, now, rough=False):
        """Чи час пробувати рівень вище — і чому (None — ні)."""
        tries = int(getattr(self, "up_tries", 0) or 0)
        if now - self.phase_t < 180 or getattr(self, "tuning", False) or getattr(self, "hot", False) or rough \
                or tries >= 3 or now - float(getattr(self, "last_probe", 0) or 0) <= 180 * (2 ** tries):
            return None
        nxt = self._up_next()
        if nxt is None:
            return None
        if self.sfg < 2 and self.idle_windows >= 6:
            return "GPU вільний (< 55 %)"
        if getattr(self, "up_sess_done", False) or not getattr(self, "appid", None):
            return None                          # раз на сесію (крім явного запасу GPU)
        g = (getattr(self, "games", None) or {}).get(self._level_key()) or {}
        if int(g.get("up_n") or 0) >= self.UP_EVERY_SESS:
            return f"раз на {self.UP_EVERY_SESS} сесії"
        room = float(getattr(self, "native_p10", 0) or 0) >= nxt * float(self.settings.get("headroom", 1.0)) * 0.95
        if room and now - self.phase_t >= self.UP_TIMER_S:
            return f"{self.UP_TIMER_S // 60} хв без зниження, минулий замір мав запас"
        return None

    def _probe_up_keep(self, base, mult, now):
        """Проба вгору: результат не вищий за рівень, з якого пішли, — лишаємо той рівень і НЕ зберігаємо
        (замір міг попасти на важку сцену). Тихий режим — не вище вибраної цілі.
        Повертає рівень, який можна застосувати (обрізаний стелею), або None — лишили старий."""
        fb, fm, fp = self.probe_from
        self.probe_from = None
        if self._quiet() != "off":
            cap = C.quality_target(self.settings, self.device, self._qgame())
            if base > max(fb, cap):
                base = max([t for t in self.device["tiers"] if t <= max(fb, cap)] or [fb])
        if base > fb:
            return base
        decky.logger.info(f"проба вгору: {self.native_p10:.0f} FPS — вище {fb} не тягне, рівень без змін")
        got, self.native_p10 = self.native_p10, fp       # у пам'ять гри — замір, на якому рівень обрано
        self._lock(fb, fm, now, "Рівень без змін", f"Замір {got:.0f} FPS", save=False)
        return None

    def _apply_decision(self, base, mult, now, why, detail, p10):
        """Сесія БЕЗ генерації кадрів: зараз — лише нативний рівень,
        а генерація (якщо потрібна) — з наступного запуску."""
        if mult >= 2:
            h = float(self.settings["headroom"])
            native = max([t for t in self.device["tiers"] if p10 >= t * h] or [base])
            self._lock(max(native, base), 1, now, why, detail, save=False)
            self._remember(base=base, mult=mult)
            if self.sfg == 0 and self.cur_info.get("mode", "full") == "full":
                self._notify("AutoFPS: генерація кадрів — з наступного запуску",
                             f"Гра тримає {base} FPS, з генерацією ×{mult} буде {base * mult} FPS. "
                             "Перезапусти гру, щоб увімкнути")
        else:
            self._lock(base, 1, now, why, detail, save=self._arb_save_probe(base))

    # ---------------- main loop

    async def _loop(self):
        while True:
            # сон: різниця BOOTTIME − monotonic росте на тривалість сну (без root і DBus)
            try:
                slept = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
            except (AttributeError, OSError):
                slept = 0.0
            gap, self._slept = slept - getattr(self, "_slept", slept), slept
            if gap > 2.0:
                self._on_resume(gap)
            if time.monotonic() < getattr(self, "resume_hold", 0):
                # система ще прокидається (steamos-manager, Xwayland, PipeWire, SD) — нічого не
                # викликаємо, щоб не «підвісити» меню Decky
                await asyncio.sleep(1.0)
                continue
            if getattr(self, "resume_reapply", False):
                self.resume_reapply = False
                self._run_io(self._reapply_after_resume)      # та сама черга, що й решта steamosctl
            t0 = time.monotonic()
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                decky.logger.error(f"tick error: {e}")
            dt = time.monotonic() - t0
            if dt > 0.5:   # tick іде в циклі подій Decky — довгий tick «підвішує» меню
                self.slow_ticks = getattr(self, "slow_ticks", 0) + 1
                decky.logger.warning(f"повільний tick: {dt:.2f} с")
            await asyncio.sleep(max(0.2, 1.0 - dt))

    SETTLE_S = 45          # перші секунди після старту — логотипи/меню/завантаження, не міряємо
    RESUME_HOLD_S = 8      # після пробудження — пауза плагіна, поки система прокидається
    RESUME_QUIET_S = 20    # і ще стільки FPS не беремо до рішень (ривки після сну)
    RESUME_GUARD_S = 60    # профіль, змінений у цей час після сну, — система, а не вибір гравця
    REAPPLY_DELAYS = (4.0, 8.0)   # повтори, якщо steamos-manager після сну ще не прийняв налаштування
    SUSPEND_QUIET_S = 60   # після «Steam готує до сну» FPS не беремо (якщо сон скасовано — не довше)

    def _on_resume(self, gap, source="BOOTTIME"):
        """Пробудження після сну: лише прапорці й очищення буферів (без викликів процесів).
        Два джерела (BOOTTIME у _loop і подія Steam) — той самий сон обробляємо один раз."""
        self.suspend_t = None
        if time.time() - getattr(self, "resume_t", 0) < 30:
            return
        decky.logger.info(f"пробудження після сну ({gap:.0f} с, {source})")
        self.resume_hold = time.monotonic() + self.RESUME_HOLD_S
        self.resume_reapply = True
        self.resume_t = time.time()
        for k in ("samples", "tdp_samples", "gpu_samples", "gpu_hw", "tm_raw"):
            if isinstance(getattr(self, k, None), list):
                setattr(self, k, [])
        self.tdp_bad = 0
        self.bad_windows = 0
        self.mon_avgs = []
        self.applied_key = None                  # ліміт перезаписати (система могла скинути)
        if getattr(self, "phase", None) in ("warmup", "probe"):
            self.phase, self.phase_t = "warmup", time.time()   # замір FPS — з нуля, після сну
        elif getattr(self, "phase", None) == "waiting":
            self.phase_t += gap                  # час сну — не «3 хв без кнопки»
        # після сну ТВ/док могли відключити без події DRM — перевірити екран ще раз
        try:
            asyncio.get_event_loop().call_later(self.RESUME_HOLD_S + 6, self._hotplug_check)
        except RuntimeError:
            pass

    def _reapply_after_resume(self, attempt=1):
        """Через кілька секунд після пробудження — повернути наші налаштування, якщо система
        їх скинула (SteamOS відомо скидала ліміти живлення після сну). Виконується в потоці.
        Після запису читаємо назад; steamos-manager ще не готовий — ще дві спроби (4 і 8 с)."""
        if self.appid is None:
            return
        tdp, gpu, pw, gc = self.tdp_cur, self.gpu_cur, self.pw, self.gc
        ok = True
        if pw.available and tdp is not None and self.tdp_state != "off":
            if pw.matches(tdp) is not True:
                pw.apply(tdp)
                ok = pw.matches(tdp) is True
        if gc.available and gpu is not None and (gc.level() != "manual" or gc.clock() != gpu):
            gc.set_clock(gpu)
            ok = ok and gc.level() == "manual" and gc.clock() == gpu
        if ok:
            decky.logger.info("після сну: налаштування живлення перевірено"
                              + (f" (спроба {attempt})" if attempt > 1 else ""))
            return
        if attempt > len(self.REAPPLY_DELAYS):
            decky.logger.warning("після сну: steamos-manager не прийняв налаштування живлення — "
                                 "лишаю як є, наступна зміна сходинки запише знову")
            return
        delay, gen = self.REAPPLY_DELAYS[attempt - 1], getattr(self, "_tdp_gen", 0)

        def again():
            if getattr(self, "_tdp_gen", 0) == gen:          # та сама сесія керування
                self._run_io(lambda: self._reapply_after_resume(attempt + 1))
        self._on_loop(lambda: self._later(delay, again))

    def _later(self, delay, fn):
        loop = getattr(self, "loop", None)
        if loop is not None:
            try:
                loop.call_later(delay, fn)
            except RuntimeError:                 # цикл подій уже закрито (вивантаження)
                pass

    async def on_suspend(self):
        """Steam готує систему до сну (подія з інтерфейсу): останні секунди перед сном FPS
        падає — це не заміри і не причина міняти живлення чи графіку."""
        self.suspend_t = time.time()
        for k in ("samples", "tdp_samples", "gpu_samples", "gpu_hw", "tm_raw"):
            if isinstance(getattr(self, k, None), list):
                setattr(self, k, [])
        decky.logger.info("Steam готує систему до сну")
        return True

    async def on_resume(self):
        """Steam повідомив про пробудження — запасний шлях, якщо BOOTTIME у _loop не помітив сну.
        Без попереднього on_suspend нічого не робимо (подію Steam шле й без сну)."""
        st = getattr(self, "suspend_t", None)
        if not st:
            return False
        self._on_resume(max(0.0, time.time() - st), "Steam")
        return True

    def _just_resumed(self, now=None):
        now = now or time.time()
        st = getattr(self, "suspend_t", None)
        if st and 0 <= now - st < self.SUSPEND_QUIET_S:
            return True                          # система засинає — FPS не показовий
        return now - getattr(self, "resume_t", 0) < self.RESUME_QUIET_S

    def _perf_window(self, now, span=12.0):
        """Чи останні span с — «чиста гра», придатна для рішень про живлення / частоту GPU.
        Повертає (придатне, медіана FPS, середнє навантаження GPU). Не придатні: перші
        секунди після старту, меню без обмеження FPS (вище ліміту), завантаження (GPU не
        завантажений і FPS у рази нижчий за звичний)."""
        w = [x for x in self.samples if now - x[0] <= span]
        return self._perf_check([x[1] for x in w], [x[2] for x in w if x[2] is not None], now)

    def _perf_check(self, fps, gpus, now, learn=True):
        """Тіло _perf_window для готового набору FPS / навантажень GPU (і для вікон плавності)."""
        if self._just_resumed(now):
            return False, 0.0, None
        if now - self.game_started < self.SETTLE_S or len(fps) < 10:
            return False, None, None
        med = percentile(fps, 0.5)
        gpu = sum(gpus) / len(gpus) if gpus else None
        cap = self._tm_cap()
        if cap and med > cap * 1.15:
            return False, med, gpu                       # меню без ліміту / ліміт не діє
        if med < 15 or percentile(fps, 0.10) < med * 0.5:
            return False, med, gpu                       # екран завантаження / сильні ривки
        typical = getattr(self, "perf_typical", None)
        if gpu is not None and gpu < 70 and typical and med < typical * 0.6:
            return False, med, gpu                       # завантаження / заставка
        if learn and gpu is not None and gpu >= 80:
            self.perf_typical = med if not typical else 0.8 * typical + 0.2 * med
        return True, med, gpu

    def _fg_watch(self, now):
        """Множник Decky LSFG-VK змінили посеред гри (×2 → ×1 у їхньому меню): інакше ліміт,
        ціль підбору графіки і заміри рахувалися б за старим множником (ціль 30 замість 50,
        «замір вище ліміту»)."""
        if not self.cur_info.get("ext_fg") or now - getattr(self, "fg_watch_t", 0) < 3:
            return
        self.fg_watch_t = now
        m = their_multiplier(self.ac)
        old = max(1, self.sfg)
        if max(1, m) == old:
            return
        self.sfg = m
        self.mult = m if m >= 2 else 1
        self.settings["last_fg_mult"] = max(1, m)
        _save_json(SETTINGS_FILE, self.settings)
        # заміри зі старим множником — у смітник; замір графіки починається наново
        self.samples, self.tm_raw, self.tm_windows, self.tm_over = [], [], [], []
        self.tm_over_m = []
        self.tm_pending, self.cap_over = None, 0
        self._sm_reset()
        self.manual_key = None
        target = C.quality_target(self.settings, self.device, self._qgame())
        self._modify_tune(self.appid, lambda x: x.update(target=target))
        decky.logger.info(f"генерація кадрів змінена посеред гри: ×{old} → ×{max(1, m)}, ціль графіки {target}")
        self._notify("AutoFPS: генерацію кадрів змінено",
                     (f"Тепер ×{m}" if m >= 2 else "Вимкнено") +
                     f" — ліміт і ціль підбору графіки перераховано: {target} FPS гри. Замір почато наново")
        if self.phase in ("locked", "manual", "waiting"):
            self._apply()

    def _cap_check(self, now):
        """Ліміт gamescope не діє (гра йде помітно вище ліміту 3 вікна по 10 с поспіль) —
        вмикаємо обмежувач MangoHud. Меню без ліміту — теж марно спалена батарея."""
        if self.mango_cap or not self.settings.get("mango_limiter", True) or now - self.cap_t < 10:
            return
        self.cap_t = now
        cap = self._tm_cap()
        w = [x[1] for x in self.samples if now - x[0] <= 10]
        if not cap or len(w) < 20 or now - self.last_apply < 3:
            return
        if percentile(w, 0.5) > cap * 1.15:
            self.cap_over += 1
        else:
            self.cap_over = 0
        if self.cap_over >= 3 and os.path.isfile(MANGO_LIMIT_FILE):
            self.mango_cap = True
            self.games.setdefault(str(self.appid), {})["mango_cap"] = True     # обгортка поставить ліміт на старт
            self._save_games()
            if _mango_lock[0] and time.time() > _mango_lock[0]:
                self._notify("AutoFPS: обмежувач — з наступного запуску",
                             "Ліміт gamescope у цій грі не діє. Обмежувач MangoHud увімкнеться з наступного запуску "
                             "(зміна MangoHud посеред гри валила ігри)")
            decky.logger.info(f"ліміт gamescope не діє ({percentile(w, 0.5):.0f} FPS при ліміті "
                              f"{cap:.0f}) — вмикаю обмежувач MangoHud")
            self._apply()

    def _trim(self, now):
        """Буфери замірів — не довше хвилини (сесія може тривати годинами)."""
        keep = 60.0
        self.samples = [x for x in self.samples if now - x[0] <= keep]
        self.tdp_samples = [x for x in self.tdp_samples if now - x[0] <= keep]
        self.gpu_samples = [x for x in self.gpu_samples if now - x[0] <= keep]
        self.gpu_hw = [x for x in self.gpu_hw if now - x[0] <= keep]
        self.tm_raw = [x for x in self.tm_raw if now - x[0] <= keep]

    def _detect_game(self):
        cur = _load_json(CURRENT_FILE, None)
        if not cur:
            return None
        try:
            pid = int(cur.get("pid") or 0)
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read()
        except (OSError, TypeError, ValueError):
            return None
        # лише наша обгортка: після перезавантаження цей pid може дістатися іншому процесу
        return cur if pid > 0 and b"autofps" in cmd else None

    SLOW_STEP_S = 0.3      # крок tick довший — у журнал: цикл подій Decky не має «висіти»

    def _timed(self, name, fn, *args):
        t0 = time.monotonic()
        try:
            return fn(*args)
        finally:
            dt = time.monotonic() - t0
            if dt > self.SLOW_STEP_S:
                decky.logger.warning(f"повільно: {name} {dt:.2f} с")

    MANGO_CHOKE_ROWS = 480        # 2 хв журналу (по 250 мс)
    MANGO_CHOKE_SHARE = 0.6       # частка рядків-повторів: жива гра ~5–15 %, War in the North — 87 % (оновлення раз на 2 с)

    @staticmethod
    def _no_mango_file(appid):
        return os.path.join(CFG_DIR, f"no_mangohud_{appid}")

    def _mango_choke_tick(self, now):
        """0.99.4: прихований MangoHud захлинається в грі (журнал оновлюється раз на ~2 с: War in the North, 32-біт
        DX9→DXVK — з ним гра йде ривками, без AutoFPS рівно) → з наступного запуску гра без MangoHud."""
        r = getattr(self, "reader", None)
        a = getattr(self, "appid", None)
        if not r or not a or getattr(self, "mango_choke_done", False):
            return
        n, same = int(getattr(r, "rows_n", 0) or 0), int(getattr(r, "rows_same", 0) or 0)
        if n < self.MANGO_CHOKE_ROWS or same < n * self.MANGO_CHOKE_SHARE:
            return
        self.mango_choke_done = True
        fn = self._no_mango_file(a)
        if os.path.exists(fn):
            return
        try:
            with open(fn, "w") as f:
                f.write(f"{int(now)} {same}/{n}" + chr(10))
        except OSError as e:
            decky.logger.warning(f"MangoHud: прапорець {e!r}")
            return
        decky.logger.info(f"MangoHud гальмує гру {a}: {same} з {n} рядків журналу — повтори (оновлення раз на "
                          f"~{n and 0.25 * n / max(1, n - same):.1f} с) — з наступного запуску без MangoHud")
        self._notify("AutoFPS: гра піде без MangoHud",
                     "Лічильник кадрів MangoHud, яким AutoFPS міряє FPS, гальмує цю гру. З наступного запуску AutoFPS "
                     "запускатиме її без нього — гра йтиме рівніше, але FPS і графіку для неї AutoFPS не підбиратиме")

    def _tm_exit_due(self):
        """При виході з гри записати замір графіки: ще не записаний (коротка сесія) або 1.0.4 — після останнього запису
        з'явились чисті вікна (запис — кожні 3 вікна: 120 с гри лишались би 100 с у tune.json). Замір «вище ліміту»
        (tm_over) рахує інші вікна — для нього лише перший випадок."""
        pend = getattr(self, "tm_pending", None)
        if not getattr(self, "tuning", False) or not pend:
            return False
        saved = int(getattr(self, "tm_saved_n", 0) or 0)
        return saved == 0 or (getattr(self, "tm_saved_src", "win") == "win" and int(pend[1]) > saved)

    def _session_end(self, now, switch=False):
        """1.0: єдиний кінець сесії гри — і після виходу з гри, і коли процес гри змінився (switch).
        Кожен крок окремо: помилка одного не зупиняє решту; стан сесії скидається завжди."""
        def step(name, fn, *a):
            try:
                fn(*a)
            except Exception:  # noqa: BLE001
                decky.logger.exception(f"кінець гри: {name}")

        def save_short():
            if self._tm_exit_due():
                # коротка сесія: замір ще не записаний — зберігаємо, що встигли; 1.0.4: і вікна після останнього запису
                self._record_tune(self.tm_pending[0])
                decky.logger.info(f"замір графіки при виході: {self.tm_pending[0]:.1f} FPS "
                                  f"({self.tm_pending[1]} вікон)")

        def mako_back():
            if os.path.isfile(MAKO_CAP_FILE):
                self._emit("autofps_mako_cap_restore", _load_json(MAKO_CAP_FILE, None))
        try:
            if not switch:
                step("перевірка версії", lambda: self.loop.run_in_executor(None, self._version_health))
            for name, fn, args in (("OptiScaler", self._opti_selfcheck, (now,)),
                                   ("звіт падіння", self._report_crash, ()),
                                   ("замір графіки", save_short, ()),
                                   ("рівень FPS", self._level_session_end, ()),
                                   ("навчання", self._learn_session_end, ()),
                                   ("статистика живлення", self._pv_end, ()),
                                   ("нижча ціль", self._low_session_end, ()),
                                   ("пам'ять", self._memory_check, ()),
                                   ("дія знижки текстур", self._mem_effect_end, ()),
                                   ("арбітр", self._arb_session_end, ()),
                                   ("падіння", self._crash_check, ()),
                                   ("уроки", self._lessons_end, (switch,)),
                                   ("boost", self._boost_end, ()),         # 1.0.5: до радника (вати сесії, картка)
                                   ("радник", self._advisor_end, ()),
                                   ("ризик HLX", self._hlx_risk_check, ()),
                                   ("екран", self._restore_display, ()),
                                   ("живлення", self._tdp_restore, ()),
                                   ("частота GPU", self._gpu_restore, ()),
                                   ("ліміт MAKO", mako_back, ())):
                step(name, fn, *args)
        finally:
            self._reset_game_state()
            self.reader.reset()

    def _tick(self):
        now = time.time()
        T = self._timed
        cur = T("гра запущена?", self._detect_game)

        T("пам'ять Steam", self._steamui_watch, now)
        if not cur:
            self._report_rollback()         # журнал пише звіт уже після виходу з гри
            if self.appid is not None:
                self._session_end(now)
            T("живлення", self._power_tick, now)
            T("безпечний режим", self._safe_probe_tick, now)
            return
        T("живлення", self._power_tick, now)
        try:
            T("ліміт MAKO", self._mako_cap_check, now)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"mako cap check: {e!r}")
        try:
            T("радник", self._advisor_tick, now)
        except Exception:  # noqa: BLE001
            decky.logger.exception("радник: зразок")
        try:
            T("відеопам'ять", self._gtt_tick, now)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"gtt: {e!r}")
        try:
            T("зависання", self._hang_tick, now)
            T("MangoHud", self._mango_choke_tick, now)
            T("пульс сесії", self._heartbeat_tick, now)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"зависання / пульс: {e!r}")

        if str(cur.get("appid")) != str(self.appid) or cur.get("pid") != self.pid:
            if self.appid is not None:
                # гра перезапустила себе / лаунчер змінив процес — повний кінець попередньої сесії (1.0: до цього
                # лише повертали систему, а уроки, знижка текстур, лічильники рівня й навчання губились)
                self._session_end(now, switch=True)
            self._reset_game_state()
            self.reader.reset()
            self.appid = str(cur.get("appid"))
            self.pid = cur.get("pid")
            self.game_started = float(cur.get("started", now))
            # 1.0: плагін оновили / перезапустили посеред гри — сесію підхоплюємо (час старту з current.json), без
            # повторних тостів «підключено» й попереджень обгортки
            self.resumed = bool(now - float(getattr(self, "started_t", 0) or 0) < self.RESUME_SESSION_S
                                and now - self.game_started > self.RESUME_SESSION_S)
            self.phase, self.phase_t = "warmup", now
            self.last_appid = self.appid
            self.cur_info = cur
            self.sfg = their_multiplier(self.ac) if cur.get("ext_fg") else 0     # множник MAKO
            decky.logger.info(f"game start: {json.dumps(cur)}")
            self.psi0 = self._psi_full_s()
            _mango_lock[0] = self.game_started + MANGO_LIVE_S
            self.mango_deferred = False
            warn = _load_json(os.path.join(CACHE_DIR, "launcher_warn.json"), None) or {}
            try:
                warn_now = str(warn.get("appid")) == self.appid and int(warn.get("t", 0)) >= int(self.game_started) - 5
            except (TypeError, ValueError):
                warn_now = False
            warn_now = warn_now and not self.resumed      # попередження вже показав попередній екземпляр
            try:
                hg = H.load_game(self.appid)
                if not self.resumed and not hg.get("enabled") and int(hg.get("ac_off_t", 0)) >= int(self.game_started) - 120:
                    self._notify("AutoFPS: FSR 4 Lite вимкнено", f"{hg.get('name') or self.appid}: {hg.get('error')}")
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"hlx ac notice: {e!r}")
            if warn_now and warn.get("launcher") == "poe2_vulkan":
                self._notify("AutoFPS: MAKO вимкнено в PoE2",
                             "На Vulkan гра закривається з MAKO. Для генерації кадрів: Options → Graphics → "
                             "Renderer → DirectX 12, потім перезапусти гру")
            elif warn_now and warn.get("launcher") == "mako_lesson":
                self._notify("AutoFPS: MAKO вимкнено для цієї гри",
                             "Гра закривалась з генерацією кадрів MAKO — цей запуск без неї. Повернути: меню AutoFPS → "
                             "«Графіка» → «Графіка ігор» → «Увімкнути для цієї гри»")
            elif warn_now and warn.get("launcher") == "nexus":
                self._notify("AutoFPS: Nexus уже був відкритий",
                             "Гра стартувала через відкритий Nexus — MAKO, ліміт FPS і заміри до неї не дійдуть. "
                             "Закрий Nexus повністю й запускай гру з бібліотеки Steam")
            elif warn_now:
                self._notify("AutoFPS: Battle.net уже працював",
                             "Battle.net запущено раніше без MAKO — генерація кадрів не потрапить у гру. "
                             "Закрий Battle.net повністю (меню Battle.net → Вихід) і запусти ярлик знову")
            self.boost_mode, self.boost_tried = cur.get("mode", "full"), False   # 1.0.5: A/B турбо — після ліміту
            if self.sfg >= 2:
                self.mult = self.sfg
            if cur.get("ext_fg") and (self.settings.get("mango_limiter", True) or self._must_cap()):
                self.mango_cap = True     # з MAKO ліміт справжніх кадрів — через MangoHud
            elif (self.games.get(self.appid) or {}).get("mango_cap") and self.settings.get("mango_limiter", True):
                self.mango_cap = True     # gamescope у цій грі ліміт не тримав — MangoHud з самого старту
            if self.settings.get("last_fg_mult") != max(1, self.sfg):
                self.settings["last_fg_mult"] = max(1, self.sfg)   # для цілі підбору графіки
                _save_json(SETTINGS_FILE, self.settings)
            self._run_io(lambda a=self.appid, t=int(now): self._mark_app(a, seen=t))   # файл — у потоці io
            te = self._tune_entry()
            self.tuning = self._tuning_active(te)
            self.game_bound = (te or {}).get("bound")       # тихий режим: турбо лише для упору в процесор
            self.tune_level = (te or {}).get("applied_level")
            self.tune_changed = bool(te and te.get("changed") and te.get("applied_level") is not None
                                     and te.get("applied_values") != te.get("original"))
            self.quiet_gfx_can = bool(te and self.settings.get("autotune") and te.get("steps")
                                      and te.get("applied_level") is not None and not self.device.get("tv")
                                      and not te.get("ineffective") and not te.get("disabled")
                                      and not te.get("user_override")
                                      and int(te.get("applied_level") or 0) < int(te.get("steps")) - 1)
            self.manual_res = bool(_load_json(os.path.join(CFG_DIR, "resolution.json"), {}).get(str(self.appid)))
            self.quiet_res_on = self._quiet_res_active()
            self.message = "Розігрів (завантаження, шейдери)…"
            if self.settings["enabled"]:
                saved = self._saved_level()
                if self._mode() == "vrr" and self.device.get("vrr"):
                    nxt = f"VRR до {self.device['max_hz']} FPS — без жорсткого ліміту"
                elif self._mode() != "auto":
                    nxt = f"фіксовано {self._mode()} FPS"
                elif saved.get("device") == self.device["id"] and not self.tuning:
                    nxt = "застосую рівень з минулого разу після розігріву (~20 с)"
                else:
                    nxt = "заміряю FPS після розігріву (~20–40 с)"
                if self.settings.get("start_on_button", True) and self._mode() == "auto" \
                        and not self.settings.get("stable_mode") and not self._saved_usable():
                    nxt = "коли почнеш грати (не в меню), відкрий AutoFPS і натисни «▶ Почати підбір»"
                if self.tuning:
                    nxt += ". Графіка міряється фоном, поки граєш (досить ~1 хв гри)"
                extra = self._mode_report(cur) + self._start_notes(now)
                body = "\n".join([self._graphics_report(), *extra, f"Далі: {nxt}"])
                if self.resumed:
                    decky.logger.info(f"плагін перезапущено посеред гри — сесію {self.appid} підхоплено "
                                      f"(гра йде {int(now - self.game_started)} с)")
                else:
                    self._notify("AutoFPS підключено", body)

        T("роздільність гри", self._qres_tick, now)     # 0.95: чи 1440×900 справді діє (OptiScaler.log)
        if not self.settings["enabled"]:
            if self.phase != "disabled":
                # прибрати наш ліміт FPS і FG; 1.0: і живлення, частоту GPU, турбо — як було до гри (інакше лишались
                # наші, а захист від перегріву у вимкненому стані не працює)
                self._restore_display()
                self._boost_end()
                self._tdp_restore()
                self._gpu_restore()
                self.tdp_state, self.tdp_cur, self.tdp_key = "off", None, None
                self.gpu_state, self.gpu_cur = "off", None
                self.thermal_owned, self.thermal_from = False, None
                self.phase = "disabled"
            # керування FPS вимкнено, але підбір графіки — окрема функція: міряємо далі
            # (без ліміту — це навіть чесніший замір)
            for fps, gpu in self.reader.read(self.game_started):
                self.frames_ok += fps >= 15
                if self.tuning:
                    self.tm_raw.append((now, fps, gpu))
            self.reader.hw, self.reader.frames, self.reader.spike_q = [], [], []
            self._tm_tick(now)
            self.message = "Керування FPS вимкнено" + (" · графіка підбирається" if self.tuning else "")
            return
        if self.phase == "disabled":
            self.phase, self.phase_t = "warmup", now

        # Підбір за кнопкою: поки гравець у меню/заставці, нічого не міряємо й не обмежуємо
        # Кнопка потрібна лише там, де міряємо FPS гри: «Авто» або крок підбору графіки.
        # Фіксований ліміт / VRR без підбору графіки — ліміт і живлення одразу, без кнопки.
        no_measure = self._mode() != "auto"
        gate = self.settings.get("start_on_button", True) and not self.user_started and not no_measure
        if gate and (self._saved_usable() or (self.settings.get("stable_mode") and not self.tuning
                                              and self._saved_level().get("device") == self.device["id"])):
            # 1.0: рівень відомий — одразу, без заміру (і без «Стабільного FPS»); кнопка — лише для повторного заміру.
            # До 1.0 гра без кнопки стояла в очікуванні вічно: ні рівня, ні живлення, ні захисту від перегріву
            gate = False
        if gate:
            T("перегрів", self._thermal_tick, now)
            for fps, gpu in self.reader.read(self.game_started):
                self.frames_ok += fps >= 15
                pass                      # вичитуємо лог, щоб не накопичувати кадри меню
            self.reader.hw, self.reader.frames, self.reader.spike_q = [], [], []
            self.samples = []
            if self.phase != "waiting":
                self.phase, self.phase_t = "waiting", now
            # фіксований ліміт діє й у меню, поки чекаємо на замір графіки
            fixed = self._mode()
            if fixed.isdigit() and now - self.last_apply > 5:
                m = self.sfg if self.sfg >= 2 else 1
                # ліміт — справжні кадри гри; генерація лише множить їх зверху (не вище частоти екрана)
                self.base, self.mult = max(1, min(int(fixed), int(self.device["max_hz"]) // m)), m
                self._apply()
            elif self._must_cap() and now - self.last_apply > 5:
                # телевізор без VRR + генерація: і до заміру — рівний ліміт (30 → 60), інакше ривки;
                # якщо гру вже міряли — її рівний рівень з минулого разу
                ok = self._tv_bases()
                prev = int(self._saved_level().get("base") or 0)
                self.base = max([t for t in ok if t <= prev] or [ok[0]])
                self.mult = self.sfg
                self.mango_cap = True
                self._apply()
            # підбір графіки без кнопки стояв би вічно — через 3 хв гри починаємо самі
            if (self.tuning or self.settings.get("stable_mode")) and now - self.phase_t > 180:
                self.user_started = True
                self.phase, self.phase_t = "warmup", now - max(0.0, float(self.settings["warmup_s"]) - 5.0)
                self._notify("AutoFPS: почав підбір графіки сам",
                             "Кнопку «▶ Почати підбір» не натиснуто 3 хв — міряю FPS для підбору графіки")
                return
            self.message = ("Чекаю: коли почнеш грати, натисни «▶ Почати підбір» у меню AutoFPS"
                            + (" (почну сам через 3 хв)" if self.tuning or self.settings.get("stable_mode") else ""))
            return

        for fps, gpu in T("журнал MangoHud", self.reader.read, self.game_started):
            self.frames_ok += fps >= 15
            self.samples.append((now, fps, gpu))
            self.tdp_samples.append((now, fps))
            self.gpu_samples.append((now, fps))
            if self.tuning:
                self.tm_raw.append((now, fps, gpu))
        for clk, cpu, load in self.reader.hw:
            self.gpu_hw.append((now, clk, cpu, load))
            if clk and load is not None and load >= 85:
                self.gpu_clk_hist.append((now, clk))     # 0.96: телеметрія частоти GPU під навантаженням
        if len(self.gpu_clk_hist) > 600:                 # без пульсу сесії (до _main) — не росте безмежно
            self.gpu_clk_hist = [x for x in self.gpu_clk_hist if now - x[0] <= 60]
        self.reader.hw = []
        self.sm_frames = getattr(self, "sm_frames", []) + [(now, *f) for f in getattr(self.reader, "frames", [])]
        self.reader.frames = []
        T("причини ривків", self._spike_tick, now)          # 1.0.6: кільцевий буфер і класи ривків
        if getattr(self, "hung", False):
            # 0.95: гра зависла — ні замірів, ні рішень (живлення, ліміт, графіка, тихий режим), поки кадри не оживуть.
            # Захист від перегріву — лишається (завмирання може бути хибним, а живлення — на max після проби)
            T("перегрів", self._thermal_tick, now)
            self.message = "Гра не відповідає (кадри завмерли) — AutoFPS чекає"
            return
        self._trim(now)
        T("множник MAKO", self._fg_watch, now)
        T("обмежувач", self._cap_check, now)
        T("плавність", self._smooth_tick, now)
        T("підбір живлення", self._tdp_tick, now)
        T("частота GPU", self._gpu_tick, now)
        try:
            T("генерація кадрів", self._fg_advice_tick, now)
        except Exception:  # noqa: BLE001
            decky.logger.exception("порада про генерацію кадрів")
        T("меню гри", self._menu_tick, now)
        if self.appid and not getattr(self, "ue_checked", True) and now - self.game_started > 45:
            self.ue_checked = True
            try:
                e = self._tune_entry()
                if e and e.get("engine") == "unreal" and self.settings.get("autotune"):
                    self.loop.run_in_executor(None, self._ue_verify_safe, e, self.appid, self.game_started)
            except Exception as ex:  # noqa: BLE001
                decky.logger.warning(f"перевірка Unreal: {ex}")
        T("замір графіки", self._tm_tick, now)

        # фіксований рівень вибрано вручну
        mode = self._mode()
        if mode == "vrr" and not self.device.get("vrr"):
            mode = "auto"
        if mode != "auto":
            vrr = mode == "vrr"
            base = self.device["max_hz"] if vrr else self._low_base(int(mode))   # 1.0.6: дозволена нижча ціль
            if self.phase != "manual" or getattr(self, "manual_key", None) != (mode, self.sfg, base):
                self.manual_key = (mode, self.sfg, base)
                self._sm_mark("level")
                self.base, self.mult = base, (self.sfg if self.sfg >= 2 else 1)
                # рівень — справжні кадри гри (генерацію ігноруємо); на екрані = рівень × множник
                self.base = max(1, min(base, int(self.device["max_hz"]) // self.mult))
                if vrr:
                    self.phase, self.message = "manual", f"VRR: до {base} FPS, частота екрана йде за грою"
                elif self.mult > 1:
                    self.phase, self.message = "manual", f"Вручну: {self.base} FPS гри (з генерацією ×{self.mult} на екрані {self.base * self.mult})"
                elif base != int(mode):
                    self.phase, self.message = "manual", f"Нижча ціль: {base} FPS (ліміт гри {mode} не тримається)"
                else:
                    self.phase, self.message = "manual", f"Вручну: {base} FPS"
                self._apply()
                self._tdp_begin()
                self._boost_maybe()
                if vrr:
                    self._notify(f"AutoFPS: VRR до {base} FPS",
                                 "Без жорсткого ліміту: екран підлаштовується під FPS гри, картинка плавна")
                elif base != int(mode):
                    decky.logger.info(f"нижча ціль: діє {base} FPS замість {mode}")
                elif getattr(self, "limit_live", None) is not False or not getattr(self, "limit_note", ""):
                    self._notify(f"AutoFPS: {base} FPS", "Фіксований рівень, вибраний вручну" +
                                 (" — через обмежувач MAKO" if self._use_mako_cap() else ""))
            elif now - self.last_apply > 15:
                self._apply()
            self._manual_meas(now)                   # 1.0.4: виміряний FPS сесії (телеметрія, картка) — і вручну
            if not vrr:
                self._low_tick(now, int(mode))       # 1.0.6: адаптивна нижча ціль (лише з дозволу гравця)
            return

        if self.phase == "manual":
            self.phase, self.phase_t = "warmup", now

        if self.phase == "warmup":
            self.samples = []
            if now - self.phase_t >= float(self.settings["warmup_s"]):
                saved = self._saved_level() or None
                if saved and saved.get("device") != self.device["id"]:
                    saved = None
                if saved and self.device.get("tv") and not self.device.get("vrr"):
                    # ТВ без VRR: лише рівні, що ділять частоту (47 на 120 Гц — ривки)
                    ok = self._tv_bases()
                    saved = dict(saved, base=max([t for t in ok if t <= int(saved["base"])] or [ok[0]]))
                if self.sfg >= 2:
                    # обгортка ввімкнула генерацію за рішенням минулого запуску
                    if saved:
                        self.native_p10 = saved.get("native_p10", 0)
                        self._lock(int(saved["base"]), self.sfg, now, "Збережений рівень",
                                   f"Генерація кадрів ×{self.sfg} увімкнена при запуску")
                    else:
                        self._start_probe(now)
                elif self.tuning:
                    self._start_probe(now)  # графіку змінено — міряємо заново
                elif saved and int(saved.get("mult", 1)) == 1:
                    self.native_p10 = saved.get("native_p10", 0)
                    self._lock(int(saved["base"]), 1, now,
                               "Збережений рівень", "Рівень з минулого разу")
                else:
                    self._start_probe(now)
            return

        if self.phase == "probe":
            if now - self.phase_t >= float(self.settings["probe_s"]):
                fps = [s[1] for s in self.samples]
                if len(fps) < 10:
                    self.probe_empty = getattr(self, "probe_empty", 0) + 1
                    if not self.cur_info.get("mangohud", 1) or self.probe_empty >= self.PROBE_EMPTY_MAX:
                        # 1.0: без журналу MangoHud (OpenGL, mangohud=0) замір повторювався б без кінця — ліміт 0,
                        # живлення на максимумі всю сесію. Рівень з минулого разу або типовий рівень пристрою
                        self._lock_without_data(now)
                        return
                    self.message = ("Немає даних FPS. Перевірте параметр запуску "
                                    "та що MangoHud встановлений")
                    if not self.warned_no_data and self.cur_info.get("mangohud", 1):
                        self.warned_no_data = True
                        self._notify("AutoFPS: немає даних FPS",
                                     "MangoHud не пише лог — FPS не підбирається. "
                                     "Надішли ~/.cache/autofps/wrapper.log")
                    self.phase_t = now
                    return
                self.native_p10 = window_stats(fps)["p10"]
                detail = f"Гра тримає щонайменше {self.native_p10:.0f} FPS"
                base, mult = self._choose(self.native_p10)
                if getattr(self, "probe_from", None):
                    # проба вгору: гірший (або той самий) результат не зберігаємо — лишаємо поточний рівень
                    up = self._probe_up_keep(base if self.sfg < 2 or mult >= 2 else 0, mult, now)
                    if up is None:
                        return
                    base = up
                if self.sfg >= 2:
                    # генерація вже йде: множник можна змінити на льоту (2↔3), але не вимкнути
                    if mult < 2:
                        mult = self.sfg
                        base = max([t for t in self.device["tiers"]
                                    if t * mult in self.device["tiers"]] or [base])
                        self._lock(base, mult, now, "Підібрано", detail, save=False)
                        self._remember(base=base, mult=1)  # наступного разу — без генерації
                    else:
                        self._lock(base, mult, now, "Підібрано", detail)
                else:
                    self.tm_capped = False               # замір без ліміту — справжній FPS
                    # 1.0.4: коротка проба — з власними виміряними й тривалістю (замало для «тримає» — без converged)
                    self._record_tune(self.native_p10, meas={"fps": [float(x) for x in fps],
                                                             "cs": int(max(0.0, now - float(self.phase_t or now))),
                                                             "src": "probe"})
                    self._apply_decision(base, mult, now, "Підібрано", detail, self.native_p10)
            return

        if self.phase == "locked":
            T("стеження за FPS", self._monitor_locked, now)

    PROBE_EMPTY_MAX = 2     # стільки замірів поспіль без даних FPS — далі рівень без заміру
    RESUME_SESSION_S = 60   # плагін стартував < 60 с тому, а гра йде > 60 с — сесію підхоплено (оновлення посеред гри)

    def _saved_usable(self):
        """Збережений рівень цього пристрою застосовується після розігріву без заміру (як у гілці warmup)."""
        if self.tuning:
            return False
        sv = self._saved_level() or {}
        if sv.get("device") != self.device.get("id") or sv.get("base") is None:
            return False
        return self.sfg >= 2 or int(sv.get("mult", 1) or 1) == 1

    def _lock_without_data(self, now):
        """Заміряти FPS не вийде (немає журналу MangoHud): збережений рівень цього пристрою, а без нього — типовий
        рівень пристрою (ціль графіки, напр. 40). Не зберігаємо — це не замір."""
        saved = self._saved_level() or {}
        tiers = list(self.device.get("tiers") or [30, 40, 60])
        if self.device.get("tv") and not self.device.get("vrr"):
            tiers = self._tv_bases() or tiers
        if saved.get("device") == self.device["id"] and saved.get("base"):
            want, why = int(saved["base"]), "рівень з минулого разу"
        else:
            want, why = int(self.device.get("quality_target") or 40), "типовий рівень пристрою"
        base = max([t for t in tiers if t <= want] or [min(tiers)])
        mult = self.sfg if self.sfg >= 2 else 1
        if not self.warned_no_data:
            self.warned_no_data = True
            self._notify("AutoFPS: немає даних FPS",
                         f"MangoHud не пише журнал — FPS не заміряти. Ставлю {base} FPS ({why}). "
                         "Якщо це не так, надішли ~/.cache/autofps/wrapper.log")
        decky.logger.info(f"немає даних FPS ({self.probe_empty} замірів, mangohud="
                          f"{self.cur_info.get('mangohud', '?')}) — {base} FPS: {why}")
        self.probe_from = None
        self._lock(base, mult, now, "Без заміру", f"Немає даних FPS — {why}", save=False)

    def _gameplay_window(self, vals, gpu, now):
        """Чи 10-секундне вікно — справжня гра (а не завантаження / катсцена / меню)."""
        ws = window_stats(vals)
        med = ws["p50"]
        typical = getattr(self, "perf_typical", None)
        idle_gpu = gpu is not None and gpu < 40
        skip = med < 10                                    # екран завантаження
        if idle_gpu and (ws["p10"] < med * 0.5 or (typical and med < typical * 0.6)):
            skip = True                                    # завантаження / заставка (GPU простоює)
        spread = max(vals) - min(vals)
        for lock in (30, 60):
            # катсцени часто мають власний жорсткий ліміт 30/60 — рівно, при ненавантаженому GPU
            if lock < self.base * 0.95 and abs(med - lock) <= 1.5 and spread <= 4 and \
                    (gpu is None or gpu < 60):
                skip = True
        if skip:
            # довго «не гра» поспіль — значить, це і є гра (напр. упор у процесор)
            self.skip_since = getattr(self, "skip_since", 0) or now
            return now - self.skip_since >= 180
        self.skip_since = 0
        if gpu is not None and gpu >= 80:
            self.perf_typical = med if not typical else 0.8 * typical + 0.2 * med
        return True

    def _sess_meas_add(self, avg, cap):
        """1.0.4: виміряний FPS 10-с вікна сесії (без прогнозу); None — вікно впритул у власний ліміт, нижчий за ціль
        графіки (не «не тягне»)."""
        tg = None
        if cap and avg >= cap * 0.95:
            try:
                tg = C.quality_target(self.settings, self.device, self._qgame())
            except Exception:  # noqa: BLE001
                tg = None
        limited = bool(cap and tg and avg >= cap * 0.95 and cap < tg * self.MEAS_LIMIT_FRAC)
        self.sess_meas = (getattr(self, "sess_meas", []) + [None if limited else round(avg, 1)])[-720:]
        if limited:
            self.sess_lim_cap = round(cap, 1)

    def _manual_meas(self, now):
        """Ручний ліміт: рішень немає, але виміряний FPS сесії (телеметрія, картка «Остання гра») — ті самі 10-с вікна
        чистої гри, що й у «Авто»."""
        if now - getattr(self, "mm_t", 0.0) < 10 or self._just_resumed(now):
            return
        window = [x for x in getattr(self, "samples", None) or [] if now - x[0] <= 10]
        if len(window) < 10 or now - window[0][0] < 9:
            return
        self.mm_t = now
        vals = [x[1] for x in window]
        gpus = [x[2] for x in window if x[2] is not None]
        if not self._gameplay_window(vals, sum(gpus) / len(gpus) if gpus else None, now):
            return
        ws = window_stats(vals)
        self._sess_meas_add(ws["avg"], self._tm_cap())
        if not (getattr(self, "hot", False) or self._probe_active()):    # 1.0.6: адаптивна нижча ціль
            self.low_win = (getattr(self, "low_win", None) or [])[-359:] + [
                (now, ws["avg"], sum(gpus) / len(gpus) if gpus else None)]
        if getattr(self, "boost_variant", None):
            # рев'ю H8: оцінка A/B турбо в ручному режимі — ті самі 10-с вікна гри (sess_win тут не ведеться: він про
            # рівень FPS «Авто»)
            self.boost_win = (getattr(self, "boost_win", None) or [])[-719:] + [(ws["avg"], ws["p5"], None)]

    # 1.0.6: адаптивна нижча ціль — ОПЦІЙНО для гри з фіксованим лімітом («40, дозволити до 35»). Дозвіл і результат —
    # окремо для джерела живлення й самого ліміту (games.json low → "bat:40" → {floor, base, up}). Гра після доступних
    # корекцій (графіка підібрана / на мінімумі, живлення на стелі) стійко не тримає ліміт — наступна дозволена сходинка;
    # запам'ятовуємо лише коли там кадри справді рівні («good»); назад угору — контрольна проба ліміту гравця раз на кілька
    # сесій. Під час підбору графіки — завжди ліміт гравця (заміри щодо нормальної цілі, без «упору у власний ліміт»)
    LOW_STEPS = (36, 35, 32, 30)
    LOW_WIN = 12            # вікна по 10 с: 2 хв чистої гри для рішення
    LOW_STAB_S = 20         # після зміни ліміту вікна — лише через стільки секунд (перехідне)
    LOW_MISS = 0.5          # менше стількох вікон ≥ 95 % ліміту — «стійко не тримає»
    LOW_HELD = 0.85         # на нижчій цілі: ≥ стількох вікон ≥ 95 % — тримає
    LOW_TRIAL_MAX_S = 300   # будь-яка проба (нижча сходинка / ліміт гравця) — щонайбільше стільки, далі рішення або назад
    LOW_UP_EVERY, LOW_UP_DAYS = 3, 2   # контрольна проба ліміту гравця — раз на стільки сесій цього ліміту / днів (×n)

    def _low_key(self, fixed, ac=None):
        ac = bool(getattr(self, "ac", False)) if ac is None else bool(ac)
        return f"{'ac' if ac else 'bat'}:{int(fixed)}"

    def _low_cfg(self, fixed, appid=None, ac=None, create=False):
        """Дозвіл і результат нижчої цілі для цього ліміту й джерела живлення (або None / новий словник)."""
        a = str(appid or getattr(self, "appid", "") or "")
        g = (self.games.setdefault(a, {}) if create else (getattr(self, "games", None) or {}).get(a)) or {}
        low = g.setdefault("low", {}) if create else g.get("low")
        if not isinstance(low, dict):
            return None
        k = self._low_key(fixed, ac)
        return low.setdefault(k, {}) if create else (low.get(k) if isinstance(low.get(k), dict) else None)

    def _low_opts(self, target, appid=None):
        """Дозволені нижчі сходинки ліміту для цілі target: нижче цілі; з MAKO — вихід у межах VRR екрана (нижня й
        верхня межі); телевізор без VRR — лише рівні дільники частоти."""
        try:
            target = int(target)
        except (TypeError, ValueError):
            return []
        dev = getattr(self, "device", None) or {}
        m = max(1, int(getattr(self, "sfg", 0) or 0)) if not appid or str(appid) == str(self.appid or "") else 1
        lo, hi = (list(dev.get("vrr_range") or [48, int(dev.get("max_hz") or 120)]) + [None])[:2]
        hz = min(int(dev.get("max_hz") or 120), int(hi or dev.get("max_hz") or 120))
        out = [x for x in self.LOW_STEPS if x < target and x * m <= hz and (m < 2 or x * m >= lo)]
        if dev.get("tv") and not dev.get("vrr"):
            try:
                out = [x for x in out if x in self._tv_bases()]
            except Exception:  # noqa: BLE001
                out = []
        return out

    def _low_ok(self, fixed, x):
        cfg = self._low_cfg(fixed)
        try:
            return bool(cfg and cfg.get("floor") and int(cfg["floor"]) <= int(x) < int(fixed)
                        and int(x) in self._low_opts(fixed))
        except (TypeError, ValueError):
            return False

    def _low_base(self, fixed):
        """Ліміт, що діє: під час підбору графіки — ліміт гравця; проба нижчої сходинки (лише якщо дозвіл чинний для цього
        ліміту й джерела живлення); контрольна проба ліміту гравця; збережена нижча; інакше ліміт гравця."""
        fixed = int(fixed)
        if getattr(self, "tuning", False):
            return fixed                             # рев'ю H5: підбір графіки — щодо нормальної цілі
        if (self._tune_entry() or {}).get("parked"):
            # рев'ю-2 H8: підбір на паузі через «упор у власний ліміт» — ліміт гравця, щоб вікна могли зняти паузу
            return fixed
        tr = getattr(self, "low_trial", None)
        if tr and (tr.get("key") != self._low_key(fixed) or not self._low_ok(fixed, tr["to"])):
            self.low_trial = None                    # рев'ю H1/H2: дозвіл відкликано / інший ліміт — проба недійсна
            tr = None
        if tr:
            return int(tr["to"])
        cfg = self._low_cfg(fixed)
        lb = (cfg or {}).get("base")
        if not lb or not self._low_ok(fixed, lb):
            return fixed
        up = getattr(self, "low_up", None)
        if up is None and not getattr(self, "low_up_decided", False) and not self._probe_active():
            self.low_up_decided = True
            m = cfg.get("up") if isinstance(cfg.get("up"), dict) else None
            if m and C.mark_due(m, int(cfg.get("runs") or 0), time.time(), self.LOW_UP_EVERY, self.LOW_UP_DAYS):
                # рев'ю-2 H7: факт початку — одразу (наперед «невдача»: n+1); перерваний вихід із гри не повторить пробу
                # на кожному запуску, а вдала — прибере нижчу ціль. Тривалість — LOW_TRIAL_MAX_S
                cfg["up"] = {"t": int(time.time()), "s": int(cfg.get("runs") or 0),
                             "n": min(C.MARK_MAX_MULT, int(m.get("n") or 1) + 1)}
                self.low_up = up = {"key": self._low_key(fixed), "fixed": fixed, "t0": time.time()}
                self._save_games_bg()
                decky.logger.info(f"нижча ціль: контрольна проба ліміту гравця {fixed} (зараз {lb})")
        if up and up.get("key") == self._low_key(fixed):
            return fixed                             # рев'ю H3: контрольна проба ліміту гравця
        return int(lb)

    def _low_exhausted(self):
        """Доступні корекції вичерпано: графіка підібрана / на мінімумі / не впливає (або автопідбір вимкнено) і живлення на
        фактичній дозволеній стелі (або ним не керуємо); не під час проб живлення / частоти GPU, перегріву, завмирання."""
        if getattr(self, "hung", False) or getattr(self, "hot", False) or getattr(self, "tuning", False) \
                or self._probe_active() or getattr(self, "pv_trial_wait", None) is not None:
            return False
        te = self._tune_entry() or {}
        if self.settings.get("autotune", True) and te.get("applied_level") is not None:
            steps = int(te.get("steps") or 0)
            if not (te.get("converged") or te.get("ineffective") or te.get("parked")
                    or int(te.get("applied_level") or 0) >= steps - 1):
                return False
        if getattr(self, "tdp_state", "off") != "off":
            try:
                if self.tdp_cur is None or int(self.tdp_cur) < int(self._tdp_top()):
                    return False
            except Exception:  # noqa: BLE001
                return False
        return True

    def _low_windows(self):
        """Вікна саме поточної бази після стабілізації (рев'ю: не змішувати бази, перегрів, проби)."""
        t0 = float(getattr(self, "low_t0", 0.0) or 0.0) + self.LOW_STAB_S
        return [x for x in (getattr(self, "low_win", None) or []) if x[0] >= t0]

    def _low_set_t0(self, now, why=""):
        self.low_t0 = now
        if why:
            decky.logger.info(f"нижча ціль: {why}")

    def _low_tick(self, now, fixed):
        """Раз на 10-с вікно ручного режиму: рішення про нижчу сходинку ліміту (лише з дозволу гравця)."""
        if getattr(self, "tuning", False):
            return
        cfg = self._low_cfg(fixed)
        if not cfg or not cfg.get("floor"):
            return
        base = int(self.base or fixed)
        if base != int(getattr(self, "low_base_seen", 0) or 0):
            self.low_base_seen = base                # база змінилась — вікна з нуля
            self._low_set_t0(now)
            return
        # рев'ю-2 H6: загальний тайм-аут будь-якої проби — ДО перевірок вікон / утримання / наступної сходинки
        tr = getattr(self, "low_trial", None)
        if tr and now - float(tr["t0"]) > self.LOW_TRIAL_MAX_S:
            self.low_trial = None
            cfg["fail_t"] = int(now)                 # пауза: цієї сесії нових проб нижчої сходинки немає
            self.low_note = f"Пробував ліміт {tr['to']} — за {self.LOW_TRIAL_MAX_S // 60} хв не підтвердилось, повертаю"
            decky.logger.info(f"нижча ціль: {self.low_note}")
            self._save_games_bg()
            return
        up0 = getattr(self, "low_up", None)
        if up0 and now - float(up0.get("t0") or now) > self.LOW_TRIAL_MAX_S:
            self.low_up = None                       # позначку «невдача» вже записано на старті проби
            self.low_note = f"Контрольна проба: {fixed} FPS за {self.LOW_TRIAL_MAX_S // 60} хв не підтвердились — лишаю " \
                            f"{cfg.get('base')}"
            decky.logger.info(f"нижча ціль: {self.low_note}")
            return
        win = self._low_windows()
        if len(win) < self.LOW_WIN or now - float(getattr(self, "low_chk_t", 0.0) or 0.0) < 10:
            return
        self.low_chk_t = now
        last = win[-self.LOW_WIN:]
        held = sum(1 for _t, a, _g in last if a >= base * 0.95) / len(last)
        avg = sum(a for _t, a, _g in last) / len(last)
        st = self._smooth(max(float(getattr(self, "low_t0", 0.0) or 0.0) + self.LOW_STAB_S, now - 600))
        v = C.smooth_verdict(st, base, strict=self._fg_strict(base), min_secs=self.SM_MIN_S, mako=self._mako2())
        up = getattr(self, "low_up", None)
        if up and base == int(fixed):
            if held >= self.LOW_HELD and avg >= base * 0.97 and v == "good":
                cfg.pop("base", None)
                cfg.pop("up", None)
                self.low_up = None
                self.low_note = f"Контрольна проба: {fixed} FPS знову тримається рівно — повертаю ліміт {fixed}"
                decky.logger.info(f"нижча ціль: {self.low_note}")
                self._save_games_bg()
            elif held < self.LOW_MISS or v == "bad":
                self.low_up = None                   # позначку «невдача» вже записано на старті проби
                self.low_note = f"Контрольна проба: {fixed} FPS досі не тримається — лишаю {cfg.get('base')}"
                decky.logger.info(f"нижча ціль: {self.low_note}")
                self._save_games_bg()
            return
        tr = getattr(self, "low_trial", None)
        if tr:
            # рев'ю: зберігаємо лише «good» (не «mid»); стабільно нерівні кадри / задовго без підтвердження — назад
            if held >= self.LOW_HELD and avg >= base * 0.97 and v == "good":
                self.low_trial = None
                self.low_up_decided = True           # контрольна проба — не в цій самій сесії
                cfg["base"] = base
                cfg["up"] = {"t": int(time.time()), "s": int(cfg.get("runs") or 0), "n": 1}
                self.low_note = (f"Ліміт {base} замість {fixed}: {fixed} гра не тримала навіть після підбору графіки й "
                                 f"живлення, а {base} тримає рівно")
                decky.logger.info(f"нижча ціль: {self.low_note} — запам'ятав")
                self._save_games_bg()
                return
            if v == "bad":
                self.low_trial = None
                cfg["fail_t"] = int(now)
                self.low_note = f"Пробував ліміт {base} — кадри нерівні, повертаю {tr.get('from', fixed)}"
                decky.logger.info(f"нижча ціль: {self.low_note}")
                self._save_games_bg()
                return
            if held >= self.LOW_MISS:
                return                               # ще не вирішено — до тайм-ауту (вище)
        if held >= self.LOW_MISS or avg >= base * 0.95 or not self._low_exhausted():
            return
        if cfg.get("fail_t") and now - float(cfg["fail_t"]) < 86400 and not tr:
            return                                   # невдала проба — наступна не раніше ніж за добу
        nxt = max([x for x in self._low_opts(fixed) if x < base and self._low_ok(fixed, x)] or [0])
        if not nxt:
            if not getattr(self, "low_last_logged", False):
                self.low_last_logged = True
                decky.logger.info(f"нижча ціль: {base} не тримається, а нижче дозволеної межі {cfg['floor']} не йду")
            return
        self.low_trial = {"key": self._low_key(fixed), "to": nxt, "from": base, "t0": now}
        decky.logger.info(f"нижча ціль: {base} FPS стійко не тримається ({held:.0%} вікон, середнє {avg:.1f}) після "
                          f"підбору графіки й живлення — пробую {nxt} (дозволено до {cfg['floor']})")
        self.low_note = f"Пробую ліміт {nxt}: {base} гра стійко не тримала"

    def _low_session_end(self):
        """Кінець гри: проби — лише в межах сесії; рев'ю-2 H7: лічильник сесій цього ліміту (ручний режим не веде
        sess_win, тож загальний sess_n тут не годиться) — для частоти контрольної проби."""
        try:
            mode = self._mode() if getattr(self, "appid", None) else "auto"
            cfg = self._low_cfg(int(mode)) if str(mode).isdigit() else None
            if cfg and cfg.get("base") and len(getattr(self, "low_win", None) or []) >= self.LOW_WIN:
                cfg["runs"] = int(cfg.get("runs") or 0) + 1
                self._save_games_bg()
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"нижча ціль: {e!r}")
        self.low_trial, self.low_up, self.low_up_decided = None, None, False

    async def set_game_low_floor(self, appid, floor=None, ac=None):
        """1.0.6: «дозволити нижче до N» для гри зі СВОЇМ фіксованим лімітом — для поточного (або вказаного) джерела живлення
        й саме цього ліміту; None — вимкнено. Рев'ю H1: несумісна активна проба одразу скасовується."""
        a = str(appid or "")
        if not a or a == "0":
            return False
        ac = bool(getattr(self, "ac", False)) if ac is None else bool(ac)
        g = self.games.get(a) if isinstance(self.games.get(a), dict) else None
        mode, src = C.limit_mode(self.settings, g, ac)
        if src != "game" or not str(mode).isdigit():
            return False                             # лише свій фіксований ліміт гри
        fixed = int(mode)
        if floor in (None, "", 0, "0"):
            cfg = self._low_cfg(fixed, a, ac)
            if cfg is not None:
                self.games[a]["low"].pop(self._low_key(fixed, ac), None)
        else:
            try:
                f = int(floor)
            except (TypeError, ValueError):
                return False
            if f not in self.LOW_STEPS or f >= fixed:
                return False
            cfg = self._low_cfg(fixed, a, ac, create=True)
            cfg["floor"] = f
            if cfg.get("base") and int(cfg["base"]) < f:
                cfg.pop("base", None)
        if a == str(self.appid or "") and ac == bool(getattr(self, "ac", False)):
            tr = getattr(self, "low_trial", None)
            if tr and not self._low_ok(fixed, tr["to"]):
                self.low_trial = None
                self.low_note = None
            self._low_set_t0(time.time())
        self._save_games_bg()
        cfg = self._low_cfg(fixed, a, ac)
        decky.logger.info(f"нижча ціль гри {a} ({'зарядка' if ac else 'батарея'}, {fixed}): "
                          f"{('до ' + str(cfg['floor'])) if cfg and cfg.get('floor') else 'вимкнено'}")
        return True

    def _parked_session_end(self):
        """1.0.4: підбір графіки на паузі (гра впиралась у власний нижчий ліміт), а цієї сесії ліміт уже не заважав
        (більшість ≥ 6 чистих вікон — не впритул у ліміт нижче цілі) — підбір знову активний з наступного запуску."""
        if not getattr(self, "appid", None) or not (getattr(self, "settings", None) or {}).get("autotune", True):
            return
        meas = list(getattr(self, "sess_meas", None) or [])
        free = sum(1 for x in meas if x is not None)
        if free < 6 or free * 2 < len(meas):
            return
        te = self._tune_entry() or {}
        if not te.get("parked"):
            return
        appid = str(self.appid)

        def fn(e):
            if e.pop("parked", None) is not None:
                e.pop("limited_n", None)
                e["note"] = "Ліміт FPS більше не нижчий за ціль графіки — підбір графіки продовжиться з наступного запуску"

        def job():
            if self._modify_tune(appid, fn):
                decky.logger.info(f"графіка {appid}: ліміт FPS більше не заважає — підбір знову з наступного запуску")
        self._run_io(job)

    def _monitor_locked(self, now):
        """Стан «locked»: стежимо за FPS і знижуємо рівень, якщо СЕРЕДНЄ за хвилину нижче цілі."""
        # Steam може перезаписати ліміт — підтверджуємо раз на 15 с
        if now - self.last_apply > 15:
            self._apply()
        if getattr(self, "limit_user", None) is not None:
            self.samples = []
            return
        if self._just_resumed(now):
            self.samples = []                    # ривки після сну — не привід знижувати рівень
            return
        window = [s for s in self.samples if now - s[0] <= 10]
        if now - self.phase_t < 10 or len(window) < 10:
            return
        self.samples = window
        if now - window[0][0] < 9:
            return
        vals = [s[1] for s in window]
        ws = window_stats(vals)
        avg = ws["avg"]
        gpus = [s[2] for s in window if s[2] is not None]
        gpu_avg = sum(gpus) / len(gpus) if gpus else None
        if not self._gameplay_window(vals, gpu_avg, now):
            # завантаження, катсцена із власним лімітом гри, меню — не привід знижувати рівень
            self.samples = [s for s in self.samples if now - s[0] <= 1]
            return
        self._sess_record(ws)
        # 0.96: оцінка FPS вікна, як у замірі графіки (впритул у ліміт — за навантаженням GPU) — для «зсуву після
        # підбору» (_drift_session_end) і «тримала ціль із запасом» (пробний спуск живлення / частоти GPU)
        cap = self._tm_cap()
        est = avg * min(1.4, 97.0 / max(gpu_avg, 60.0)) if cap and avg >= cap * 0.95 and gpu_avg is not None else avg
        self.sess_est = (getattr(self, "sess_est", []) + [round(est, 1)])[-720:]
        self._sess_meas_add(avg, cap)
        if gpu_avg is not None:
            self.sess_gpu = (getattr(self, "sess_gpu", []) + [round(gpu_avg, 1)])[-720:]

        # Рішення — за СЕРЕДНІМ FPS за останню хвилину (6 вікон по 10 с), а не за найгіршою
        # секундою: у грі чергуються легкі й важкі сцени, коротка важка сцена — не привід
        # знижувати графіку чи ліміт
        self.mon_avgs = (getattr(self, "mon_avgs", []) + [avg])[-self.MON_WINDOWS:]
        minute = sum(self.mon_avgs) / len(self.mon_avgs)
        full = len(self.mon_avgs) >= self.MON_WINDOWS
        if full and minute < self.base * float(self.settings["drop_ratio"]):
            self.bad_windows += 1
        else:
            self.bad_windows = 0
        if self.bad_windows >= 1 and self.gpu_state in ("ref", "descending"):
            self.bad_windows = 0      # просідання від підбору частоти GPU — він сам поверне
            return
        if self.bad_windows >= 1 and (self._gpu_rescue("FPS просів") or self._tdp_rescue()):
            self.bad_windows = 0      # спершу повертаємо потужність, FPS не чіпаємо
            self.mon_avgs = []
            return
        if self.bad_windows >= 1:
            if self.sfg < 2:
                self._record_tune(minute, lower_only=True)
                if getattr(self, "tuning", False):
                    self._arb_note(f"хвилина {minute:.0f} FPS при {self.base}: замір сходинки графіки зсунуто нижче "
                                   "(графіка — з наступного запуску за підбором)")
            self.mon_avgs = []
            self._step_down(now, minute)
            return
        # 0.90: середнє тримає, а кадри стабільно нерівні (1% low / ривки) кілька вікон поспіль
        if self._smooth_monitor(now, minute):
            self.samples = [s for s in self.samples if now - s[0] <= 1]
            return
        rough = getattr(self, "sm_bad", 0) > 0

        # Пробуємо вищий рівень (не частіше ніж раз на 3 хв, пауза росте). 0.95: не лише при GPU < 55 % —
        # спуск живлення якраз тримає GPU завантаженим, а з MAKO так не бувало ніколи; ще раз на
        # UP_EVERY_SESS сесій і за таймером, якщо минулий замір мав запас (_up_due)
        if gpu_avg is not None and gpu_avg < 55 and \
                self.base * self.mult < self.device["tiers"][-1]:
            self.idle_windows += 1
        else:
            self.idle_windows = 0
        why_up = self._up_due(now, rough)
        if why_up:
            self.up_tries = int(getattr(self, "up_tries", 0) or 0) + 1
            self.up_sess_done = True
            g = self.games.setdefault(self._level_key(), {})
            if g.get("up_n"):
                g["up_n"] = 0
                self._save_games()
            decky.logger.info(f"проба вищого рівня ({why_up}), зараз {self.base} FPS")
            self._start_probe(now, upgrade=True)
        self.samples = [s for s in self.samples if now - s[0] <= 1]

    # ---------------- плавність кадрів (0.90): 1% low і ривки, а не лише середній FPS
    # Скарга Stellar Blade (30 FPS + MAKO ×2): середнє 29 при цілі 30 вважалось «тримає», живлення
    # знижувалось, а генерація підсилювала кожне просідання гри. Тепер рішення зважають і на плавність.
    SM_WIN_S = 10          # вікно: «чиста гра» чи ні (меню, завантаження, пауза — геть)
    SM_KEEP_S = 600        # чисті кадри — до 10 хв (замір сходинки графіки — за всю сесію)
    SM_SPAN_S = 120        # плавність для рішень — за останні 2 хв чистої гри
    SM_MIN_S = 30          # менше чистої гри на цьому рівні — за плавністю не вирішуємо
    SM_EVAL_S = 30         # моніторинг і поради: оцінка раз на 30 с…
    SM_EVAL_SPAN = 60      # …за останню хвилину (1-ше і 3-тє вікна поспіль не перетинаються: одна важка
    SM_EVAL_MIN = 40       #   сцена не дає трьох «нерівно» поспіль); у хвилині — щонайменше 40 с чистої гри
    SM_BAD_WINDOWS = 3     # стільки вікон поспіль «нерівно» — діємо («на межі» лічильник не скидає)
    SM_TUNE_MIN_S = 60     # вирок плавності сходинці графіки — лише за ≥ 1 хв чистої гри
    FG_ADVICE_MIN_S = 90   # порада про генерацію кадрів — після ≥ 1,5 хв чистої гри на цьому рівні
    FG_ADVICE_DAYS = 3     # та сама порада для гри — не частіше
    FG_TRY40_GPU = 60      # при 30 + MAKO GPU завантажений не більше — схоже, потягне 40 (з запасом на MAKO)

    def _sm_mark(self, kind="level"):
        """Ліміт (level) або живлення / частота GPU (power) змінились — плавність міряємо з цієї миті."""
        now = time.time()
        if kind == "level":
            self.sm_level_t = now
            self.sm_bad = self.fg_bad = 0
        self.sm_power_t = now

    def _sm_reset(self):
        self.sm_frames, self.sm_clean, self.sm_gpu = [], [], []
        self.sm_bad = self.fg_bad = 0

    def _smooth_tick(self, now):
        """Раз на 10 с: кадри вікна — у «чисту гру», якщо це гра (той самий фільтр, що й для рішень про
        живлення: не меню без ліміту, не завантаження, не перші секунди, не після сну), інакше геть.
        Фаза probe (без ліміту), очікування кнопки, пауза, ліміт гравця зі швидкого меню — не рахуються."""
        if now - getattr(self, "sm_t", 0.0) < self.SM_WIN_S:
            return
        self.sm_t = now
        fr, self.sm_frames = getattr(self, "sm_frames", []), []
        clean = [x for x in getattr(self, "sm_clean", []) if now - x[0] <= self.SM_KEEP_S]
        self.sm_gpu = [x for x in getattr(self, "sm_gpu", []) if now - x[0] <= self.SM_KEEP_S]
        if self.phase in ("locked", "manual") and len(fr) >= 20 and getattr(self, "limit_user", None) is None:
            fps = [1000.0 / x[1] for x in fr]
            gpus = [x[4] for x in fr if x[4] is not None]
            ok, med, gpu = self._perf_check(fps, gpus, now, learn=False)
            if ok:
                clean.extend(fr)
                self.sm_gpu.append((now, gpu, med))
                self.live_sm_s = getattr(self, "live_sm_s", 0.0) + self.SM_WIN_S   # чиста гра (0.95)
        self.sm_clean = clean

    def _smooth(self, since=0.0, span=None, now=None):
        """Метрики плавності чистої гри з моменту since (не довше span с)."""
        now = time.time() if now is None else now
        span = span or self.SM_SPAN_S
        fr = [x[1:4] for x in getattr(self, "sm_clean", []) if x[0] >= since and now - x[0] <= span]
        return C.smooth_stats(fr, getattr(self, "base", 0), mako=self._mako2())

    def _mako2(self):
        """0.96.1: генерація кадрів ×2+ у цій сесії — м'якший поріг посекундного 1% low і ривок лише від 60 мс."""
        return int(getattr(self, "sfg", 0) or 0) >= 2

    def _fg_strict(self, base=None):
        """MAKO генерує кадри, а база нижча за 40 (без VRR): базу тримаємо ідеально рівно — повне
        живлення замість тихішого, суворіший поріг 1% low (кожен довгий кадр генерація розтягує)."""
        b = int(base if base is not None else (getattr(self, "base", 0) or 0))
        return getattr(self, "sfg", 0) >= 2 and 0 < b < C.FG_MIN_BASE and not self._vrr()

    def _smooth_power(self):
        """Плавність на поточних ліміті, живленні й частоті GPU: None | good | mid | bad.
        У VRR (без ліміту) 1% low з лімітом не порівнюємо — частота екрана йде за грою, лише ривки."""
        since = max(getattr(self, "sm_level_t", 0.0), getattr(self, "sm_power_t", 0.0))
        st = self._smooth(since)
        if self._vrr():
            return C.smooth_verdict(st, self.base, use_low=False, min_secs=self.SM_MIN_S)
        return C.smooth_verdict(st, self.base, strict=self._fg_strict(), min_secs=self.SM_MIN_S, mako=self._mako2())

    def _smooth_monitor(self, now, minute):
        """Моніторинг «Авто»: середнє тримає, а кадри нерівні кілька вікон поспіль — спершу повертаємо
        потужність, потім рівень нижче (раз за сесію). True — діяли."""
        if now - getattr(self, "sm_mon_t", 0.0) < self.SM_EVAL_S:
            return False
        self.sm_mon_t = now
        st = self._smooth(max(getattr(self, "sm_level_t", 0.0), now - self.SM_EVAL_SPAN), now=now)
        v = C.smooth_verdict(st, self.base, strict=self._fg_strict(), min_secs=self.SM_EVAL_MIN, mako=self._mako2())
        if v == "bad":
            self.sm_bad = getattr(self, "sm_bad", 0) + 1
        elif v == "good":
            self.sm_bad = 0
        if getattr(self, "sm_bad", 0) < self.SM_BAD_WINDOWS or self.gpu_state in ("ref", "descending"):
            return False
        self.sm_bad = 0
        why = f"кадри нерівні ({C.smooth_text(st)})"
        decky.logger.info(f"плавність: {why} при ліміті {self.base}")
        if self._gpu_rescue(why) or self._tdp_rescue():
            return True
        if getattr(self, "sm_drops", 0) >= 1 or getattr(self, "session_drops", 0) >= 1:
            self.message = f"Кадри нерівні при {self.base} FPS ({C.smooth_text(st)}) — рівень уже знижував"
            return False
        self.sm_drops = getattr(self, "sm_drops", 0) + 1
        self.mon_avgs = []
        self._step_down(now, minute, why=f"Гра не тримала {self.base} FPS рівно ({C.smooth_text(st)})")
        return True

    # ---------------- генерація кадрів MAKO: має сенс від стабільних 40 FPS гри

    def _fg_advise(self, kind, title, body):
        """Порада про генерацію кадрів: раз за сесію і не частіше ніж раз на FG_ADVICE_DAYS для гри."""
        done = getattr(self, "fg_advised", None)
        if done is None:
            done = self.fg_advised = set()
        if kind in done:
            return False
        done.add(kind)
        g = self.games.setdefault(str(self.appid), {})
        adv = g.get("fg_advice") if isinstance(g.get("fg_advice"), dict) else {}
        if time.time() - float(adv.get(kind, 0) or 0) < self.FG_ADVICE_DAYS * 86400:
            return False
        adv[kind] = int(time.time())
        g["fg_advice"] = adv
        self._save_games()
        self.fg_advice_text = body
        self._notify(title, body)
        return True

    def _fg_rough(self, st):
        """Навіть ліміт з генерацією кадрів не рівний на повному живленні: графіку на сходинку нижче
        з наступного запуску (автопідбір), а якщо нікуди — порада вимкнути генерацію."""
        if self.tuning:
            return                                  # підбір графіки іде: вирок плавності запише сам замір
        self.fg_bad = 0                             # наступний вирок — після нових SM_BAD_WINDOWS вікон
        if getattr(self, "fg_rough_done", None) is not None:
            return                                  # уже позначено / порадили в цій сесії (графіка до перезапуску та сама)
        e = self._tune_entry() or {}
        steps = int(e.get("steps") or 0)
        lvl = int(e.get("level", 0) or 0)
        self.fg_rough_done = lvl
        can = bool(self.settings.get("autotune") and steps and e.get("applied_level") is not None
                   and not self.device.get("tv") and not e.get("ineffective") and not e.get("disabled")
                   and not e.get("user_override") and lvl < steps - 1)
        txt = C.smooth_text(st)
        if self._quiet_res_ok():
            # тихий режим: вимоглива гра — спершу вихід 1440×900, а не сходинки якості
            if not self._quiet_next_ok():
                self.fg_rough_done = None            # 0.95: < 2 хв чистої гри / зміна вже є — пізніше
                return
            # 1.0: через арбітра — одна зміна «з наступного запуску» за сесію (інакше 1440×900 + ще одна)
            if not self._arb_claim("res", f"{self.base} FPS з MAKO нерівні ({txt})"):
                return
            self.quiet_next = "res"
            if not self._quiet_set_res(True, f"{self.base} FPS з MAKO нерівні ({txt})"):
                self.quiet_next = None
                self._arb_release("res")
            return
        if can and (getattr(self, "quiet_next", None) is not None
                    or not self._arb_claim("gfx", f"сходинка {lvl + 1} нерівна з MAKO ({txt})")):
            can = False                              # 1.0: зміна з наступного запуску вже є — лише порада нижче
        if can:
            target = C.quality_target(self.settings, self.device, self._qgame())

            def fn(x):
                x["rough"] = sorted(set(int(v) for v in x.get("rough", [])) | {lvl})
                x.pop("converged", None)
                x["last"] = {"level": lvl, "p10": round(st["avg"], 1), "target": target, "t": int(time.time()),
                             "smooth": False, "low1": round(C.smooth_low(st, self._fg_strict()), 1),
                             "stut": round(st["stutters_min"], 1)}
            if not self._modify_tune(self.appid, fn):
                self._arb_release("gfx")
            else:
                self.quiet_next = "gfx"
                decky.logger.info(f"плавність: сходинка {lvl + 1} нерівна з MAKO ({txt}) — підбір графіки знову")
                self._fg_advise("rough_tune", "AutoFPS: кадри нерівні — знижу графіку",
                                f"{self.base} FPS гри з генерацією ×{self.sfg} ідуть нерівно ({txt}). З наступного "
                                "запуску графіка на сходинку нижча — перезапусти гру. Або вимкни генерацію у вкладці MAKO")
                return
        up = self._quiet() == "max_quiet" and self.tdp_state == "max" and not getattr(self, "hot", False)
        nxt = self._quiet_next_power(self.tdp_cur) if up else None
        if nxt is not None:
            # max_quiet: мінімальна графіка не тримає базу рівно — живлення на сходинку вгору, нова пара
            self._quiet_set_pair(nxt)
            self._tdp_set(nxt, f"(тихий режим: мінімальна графіка не тримає {self.base} FPS рівно — сходинка вище)")
            self._save_games()
            return
        if self._quiet_capped() or self._quiet() == "max_quiet":
            decky.logger.info(f"плавність: {self.base} FPS з MAKO нерівні на стелі тихого режиму ({txt}) — порада")
            self._fg_advise("quiet_short", "AutoFPS: тихий режим", self._quiet_advice_text())
            return
        self._fg_advise("rough_off", "AutoFPS: генерація кадрів не допомагає",
                        f"{self.base} FPS гри нерівні навіть на повному живленні ({txt}). Генерація ×{self.sfg} "
                        "підсилює кожне просідання — вимкни її у вкладці MAKO або знизь ліміт FPS")

    def _fg_advice_tick(self, now):
        """Генерація кадрів MAKO ×2 має сенс, коли база стабільна ≥ 40 FPS (1% low ≥ 36). Множник і саму
        генерацію змінює лише гравець (вкладка MAKO; вимкнення потребує перезапуску гри), ліміт FPS, вибраний
        вручну, — теж лише гравець: AutoFPS не перемикає їх мовчки, а радить."""
        if getattr(self, "sfg", 0) < 2 or self.phase not in ("manual", "locked") or not self.appid:
            return
        if now - getattr(self, "fg_adv_t", 0.0) < self.SM_EVAL_S:
            return
        self.fg_adv_t = now
        since = getattr(self, "sm_level_t", 0.0)
        total = self._smooth(since, span=180, now=now)   # уся чиста гра на цьому рівні (до 3 хв)
        if total["secs"] < self.FG_ADVICE_MIN_S:
            return
        st = self._smooth(max(since, now - self.SM_EVAL_SPAN), now=now)   # вирок — за останню хвилину
        if st["secs"] < self.SM_EVAL_MIN:
            return
        m, base = int(self.sfg), int(self.base or 0)
        if self._vrr():
            # VRR: база — скільки гра дає насправді; нижче 40 генерація більше шкодить, ніж допомагає
            low = st["avg"] < C.FG_MIN_BASE * 0.97 or st["low1"] < C.FG_MIN_LOW * 0.97
            good = st["avg"] >= C.FG_MIN_BASE * 1.03 and st["low1"] >= C.FG_MIN_LOW
            self.fg_bad = getattr(self, "fg_bad", 0) + 1 if low else (0 if good else getattr(self, "fg_bad", 0))
            if self.fg_bad >= self.SM_BAD_WINDOWS:
                self._fg_advise("vrr_low", "AutoFPS: генерації кадрів замало FPS гри",
                                f"Гра дає ~{st['avg']:.0f} FPS (1% low {st['low1']:.0f}), а генерації ×{m} потрібно "
                                f"від {C.FG_MIN_BASE} рівних. Знизь графіку або вимкни генерацію у вкладці MAKO")
            return
        strict = self._fg_strict()
        v = C.smooth_verdict(st, base, strict=strict, min_secs=self.SM_EVAL_MIN, mako=self._mako2())
        if v == "bad":
            self.fg_bad = getattr(self, "fg_bad", 0) + 1
        elif v == "good":
            self.fg_bad = 0
        top = self.tdp_state in ("off", "max") or self.tdp_cur is None or self.tdp_cur >= self._tdp_top()
        if v == "bad" and self.fg_bad >= self.SM_BAD_WINDOWS and top and self.gpu_cur is None:
            self._fg_rough(st)                     # (3) навіть ліміт не рівний на повній потужності
            return
        if not strict:
            return
        tvfix = self.device.get("tv") and not self.device.get("vrr")
        if not self._mode().isdigit():
            if tvfix:
                return                              # ТВ без VRR: 40 × 2 не ділить частоту — 30 → 60 і є рівний вибір
            # «Авто» з MAKO: база нижче 40 — генерація радше шкодить (затримка, артефакти, ривки)
            self._fg_advise("auto_low", f"AutoFPS: {base} FPS гри — замало для генерації",
                            f"Гра тримає {base} FPS, а генерації ×{m} потрібно від {C.FG_MIN_BASE} рівних. "
                            "Плавніше може бути без неї: вимкни генерацію у вкладці MAKO")
            return
        # (2) ліміт вибрано вручну й тримається рівно, GPU має запас — порада спробувати 40
        hz = int(self.device.get("max_hz") or 60)
        fits = (bool(self.device.get("vrr")) and not tvfix and C.FG_MIN_BASE * m <= hz) or \
            bool(tvfix and hz % (C.FG_MIN_BASE * m) == 0)
        gpus = [x[1] for x in getattr(self, "sm_gpu", []) if x[0] >= since and x[1] is not None]
        gpu = percentile(gpus, 0.5) if len(gpus) >= 6 else None
        tv = C.smooth_verdict(total, base, strict=True, min_secs=self.FG_ADVICE_MIN_S)
        if v == "good" and tv == "good" and fits and gpu is not None and gpu <= self.FG_TRY40_GPU and \
                total["avg"] >= base * 0.97:
            self._fg_advise("try40", f"AutoFPS: спробуй {C.FG_MIN_BASE} + MAKO",
                            f"Гра тримає {base} FPS рівно, GPU зайнятий лише на ~{gpu:.0f} % — схоже, потягне "
                            f"{C.FG_MIN_BASE}. Ліміт {C.FG_MIN_BASE} з генерацією ×{m} ({C.FG_MIN_BASE * m} на екрані) — "
                            f"плавніше й менша затримка. Змінити: ліміт {C.FG_MIN_BASE} в AutoFPS")

    # ---------------- API for frontend

    async def get_status(self, appid=None):
        try:
            return await self._get_status(appid)
        except Exception as e:  # noqa: BLE001
            decky.logger.exception("get_status")
            return {"error": str(e)[:200]}

    def _limit_status(self, prof_app):
        """0.99.5: ліміт FPS вибраної гри для меню — що діє, своє значення гри чи «як для всіх ігор»."""
        g = self.games.get(str(prof_app)) if prof_app else None
        g = g if isinstance(g, dict) else None
        ac = bool(getattr(self, "ac", False))
        out = {}
        for k, a in (("bat", False), ("ac", True)):
            m, src = C.limit_mode(self.settings, g, a)
            out[k] = m
            out[f"{k}_src"] = src
            out[f"all_{k}"] = C.limit_all(self.settings, a)
        out["now"], out["src"] = out["ac" if ac else "bat"], out["ac_src" if ac else "bat_src"]
        # 1.0.6: адаптивна нижча ціль (лише для фіксованого ліміту гри)
        cfg = self._low_cfg(out["now"], prof_app) if out["src"] == "game" and str(out["now"]).isdigit() else None
        out["low_floor"] = (cfg or {}).get("floor")
        out["low_base"] = (cfg or {}).get("base")
        out["low_opts"] = self._low_opts(out["now"], prof_app) if out["src"] == "game" and str(out["now"]).isdigit() \
            else []
        return out

    async def _get_status(self, appid=None):
        """Стан для меню. appid — гра, вибрана в меню: tune, ліміт, тихий режим гри, уроки, прогноз — для неї.
        Живі поля (phase, base, fps_now, power, energy, smooth, limit_*) — запущеної гри (appid / running_appid);
        selected_running — чи вибрана гра і є запущена."""
        last = [s[1] for s in self.samples[-20:]]
        prof_app = self._profile_app(appid)
        sel_run = bool(self.appid) and str(self.appid) == str(prof_app or "")
        eff = dict(self.settings)
        pg = self.games.get(str(prof_app)) if prof_app else None
        pg = pg if isinstance(pg, dict) else None
        return {
            "device": self.device,
            "settings": eff,
            "appid": self.appid,
            "running_appid": str(self.appid) if self.appid else None,
            "selected_appid": prof_app,
            "selected_running": sel_run,
            "limit": self._limit_status(prof_app),
            "phase": self.phase,
            "base": self.base,
            "mult": self.mult,
            "out": self._out_fps(),
            "mango_cap": self._mango_cap_value() if self.appid else 0,
            "fps_now": round(sum(last) / len(last), 1) if last else None,
            "native_p10": round(self.native_p10, 1),
            "message": self.message,
            "limit_live": getattr(self, "limit_live", None),
            "limit_note": getattr(self, "limit_note", "") or "",
            "limit_via": ("mako" if self._use_mako_cap() else "mango" if self._mako_active() else "gamescope") if self.appid else None,
            "ue5_crashed": self._ue5_crashed(appid),
            "lessons": self._lessons_status(appid),
            "ue5_crashed_appid": self._profile_app(appid) if self._ue5_crashed(appid) else None,
            "tune": self._tune_status(prof_app),
            "events": list(reversed(getattr(self, "events", []))),
            "launch_option": LAUNCH_OPTION,
            "uninstall_prepared": C.uninstall_prepared(),   # 1.0: банер «підготовлено до видалення» в меню
            "lsfg_launcher": fg_launchers()["mako"],
            "fg_launchers": fg_launchers(),
            "power": {"ac": self.ac, "battery": self._battery_now()[3],
                      "tdp_available": self.pw.available, "kind": self.pw.kind,
                      "level": self.pw.label(self.tdp_cur) if self.tdp_cur is not None else None,
                      "levels": len(self.pw.levels), "level_i": self.tdp_cur,
                      "tdp_state": self.tdp_state, "tdp_error": self.pw.error,
                      "telemetry": self.telemetry, "hot": bool(getattr(self, "hot", False)),
                      "mode": self._mode(),
                      "gpu": {"available": self.gc.available, "state": self.gpu_state,
                              "clock": self.gpu_cur, "min": self.gc.min, "max": self.gc.max,
                              "error": self.gc.error}},
            "battery": self._battery_info(),
            "forecast": self._forecast(prof_app) if prof_app and prof_app != str(self.appid or "") else None,
            "energy": self._energy_now(),
            "render": self._render_size(prof_app),
            "game_update": getattr(self, "game_update", None),
            "graphics_target": C.quality_target(eff, self.device, pg),
            "graphics_target_why": C.quality_target_why(eff, self.device, pg),
            "smooth": self._smooth_status(),
            "last_game": self._last_game_card(prof_app),
            "fg_advice": getattr(self, "fg_advice_text", "") or "",
            # тихий режим: загальний і для вибраної гри; що діє зараз (active, стеля, 1440×900) — лише коли
            # вибрана гра і є запущена (0.99.5: інакше меню показувало стан запущеної гри під вибраною)
            "quiet": {"mode": C.quiet_for(eff), "appid": prof_app,
                      "game_off": bool(pg and pg.get("quiet") == "off"),
                      "active": self._quiet() if sel_run else None,
                      "temp_target": self.QUIET_TEMP.get(self._quiet()) if sel_run else None,
                      "ceil": self.pw.label(self._tdp_top()) if sel_run and self._quiet_capped() else None,
                      "res": "×".join(map(str, C.QUIET_RES)) if sel_run and getattr(self, "quiet_res_on", False)
                      else None,
                      "res_note": self._qres_note() if sel_run else None},
        }

    def _smooth_status(self):
        """Плавність для меню: середнє, 1% low, ривки за останні 2 хв чистої гри на цьому рівні."""
        if not getattr(self, "appid", None) or self.phase not in ("locked", "manual"):
            return None
        st = self._smooth(getattr(self, "sm_level_t", 0.0))
        if st["secs"] < self.SM_MIN_S:
            return None
        v = C.smooth_verdict(st, self.base, strict=self._fg_strict(), min_secs=self.SM_MIN_S,
                             use_low=not self._vrr(), mako=self._mako2())
        return {"avg": round(st["avg"], 1), "low1": round(st["low1"], 1),
                "stutters_min": round(st["stutters_min"], 1), "verdict": v, "secs": int(st["secs"])}

    def _battery_info(self):
        """Вати системи (згладжено ~1 хв) і скільки ще протримається батарея при такому споживанні."""
        w, wh, raw_dis, _pc = self._battery_now()
        if w is None:
            return None
        ac = bool(getattr(self, "ac", False))
        dis = raw_dis and not ac                 # Long_Life: на зарядці батарея звітує Discharging
        now = time.time()
        ema, t = getattr(self, "bat_ema", None), getattr(self, "bat_ema_t", 0)
        if not dis or ema is None or now - t > 120:
            ema = w
        else:
            k = min(1.0, (now - t) / 60.0)
            ema = ema + (w - ema) * k
        self.bat_ema, self.bat_ema_t = ema, now
        est = int(wh / ema * 60) if dis and ema and ema > 1.0 else None
        out = {"watts": round(ema, 1), "wh": round(wh, 1), "discharging": dis, "minutes": est}
        if ac and not raw_dis and w >= 0.5:
            out["charge_w"] = round(w, 1)          # скільки зараз іде в батарею
        return out

    def _render_frac(self, appid=None):
        """0.96.1: фактична частка рендеру від виходу (OptiScaler.log цієї сесії, інакше остання перевірка в
        games.json → quiet_res_check). R&C: 720x456 з 1440x904 → 0.5 (власний апскейлер гри вже на 50 %). None — невідомо."""
        a = str(appid or getattr(self, "appid", "") or "")
        q = getattr(self, "qres", None) or {}
        if not (q.get("render") and str(getattr(self, "appid", "") or "") == a):
            q = ((getattr(self, "games", None) or {}).get(a) or {}).get("quiet_res_check") or {}
        if not isinstance(q, dict):
            return None
        f = C.render_frac(q.get("render"), q.get("display"))
        return round(f, 3) if f else None

    def _qres_note(self):
        """Для меню: 1440×900 очікувалась, а гра (за OptiScaler.log) виводить рідну — не стверджуємо «діє»."""
        q = getattr(self, "qres", None) or {}
        if not getattr(self, "appid", None) or q.get("verified") is not False:
            return None
        return (f"Steam ще не застосував {q.get('want', '1440x900').replace('x', '×')}: гра виводить "
                f"{q['display'].replace('x', '×')} — перезапусти гру")

    def _render_size(self, appid=None):
        """Роздільність, у якій гра рендерить (вибрана в AutoFPS / ТВ), для картки профілю.
        0.95: якщо OptiScaler цієї сесії сказав, у чому гра справді рендерить, — це значення."""
        q = getattr(self, "qres", None) or {}
        if q.get("render") and getattr(self, "appid", None) and str(appid or self.appid) == str(self.appid):
            rh, dh = q["render"].split("x")[1], q["display"].split("x")[1]
            return f"{dh}p" if rh == dh else f"рендер {rh}p з {dh}p"
        if self.device.get("tv"):
            return f"{int(self.settings.get('tv_max_height', 1080))}p"
        a = str(appid or self.appid or "")
        res = (_load_json_cached(os.path.join(CFG_DIR, "resolution.json"), {}) or {}).get(a, "") if a else ""
        if "x" in str(res):
            return f"{str(res).split('x')[1]}p"
        h = (self.device.get("res") or [0, 0])[1]
        return f"{h}p" if h else ""

    def _last_app(self):
        """Поточна гра, або остання запущена (і після перезапуску плагіна)."""
        a = self.appid or getattr(self, "last_appid", None)
        if not a:
            a = (_load_json(CURRENT_FILE, None) or _load_json(LAST_GAME_FILE, None) or {}).get("appid")
        return str(a) if a else None

    def _tune_status(self, appid=None):
        """Підбір графіки гри appid (вибраної в меню), без неї — останньої."""
        appid = str(appid) if appid else self._last_app()
        if not appid:
            return None
        e = self._tune_entry(appid)
        if not e:
            return None
        state = ("off" if e.get("disabled") else "user" if e.get("user_override")
                 else "done" if e.get("converged")
                 else "cpu" if e.get("ineffective") else "tuning"
                 if e.get("applied_level") is not None else "wait")
        return {"appid": appid, "engine": e.get("engine"), "state": state,
                "level": e.get("level"), "steps": e.get("steps"),
                "note": e.get("note", ""), "summary": e.get("summary", ""),
                "target": e.get("target"), "bound": e.get("bound"), "gpu_load": e.get("gpu_load")}

    async def _in_io(self, fn):
        """0.96.1: файлова робота callable — у потоці io, не в циклі подій (без io — одразу, як у тестах)."""
        io = getattr(self, "io", None)
        if io is None:
            return fn()
        return await asyncio.get_event_loop().run_in_executor(io, fn)

    async def retune(self, appid=None):
        """Почати підбір графіки цієї гри з нуля (з наступного запуску). Повертає повідомлення.
        appid — гра, вибрана в меню (0.96.1); без нього — остання гра, як раніше."""
        appid = str(appid or self._last_app() or "")
        if not appid or appid == "0":
            return {"ok": False, "message": "Спершу запусти гру з AutoFPS"}
        start_level = self.device["start_level"]

        def fn(e):
            for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "ineffective", "last",
                      "user_override", "applied_values", "start_scaled", "track",
                      "native_result", "lowres_done", "from_community",
                      "disabled", "restore_pending", "restore_left", "quiet_fail", "quiet_hot"):
                e.pop(k, None)
            if e.get("pre_preset"):
                e["original"] = {k: v for k, v in e.pop("pre_preset").items() if v is not None}
            e["level"] = start_level
            e["cmd_gen"] = int(e.get("cmd_gen") or 0) + 1   # новіша команда: відкладене «Повернути все» її не скасує
            e["start_from_user"] = True   # старт — від того, що зараз стоїть у меню гри
            e["note"] = "Підбір почнеться з наступного запуску гри — від твоїх налаштувань у меню"
        if not await self._in_io(lambda: self._modify_tune(appid, fn)):
            return {"ok": False, "message": "Цю гру ще не запускали з AutoFPS — підбір почнеться при першому запуску"}
        running = str(self.appid) == appid
        if running:
            # графіка цієї сесії вже не та, з якої почнеться підбір — заміри не записуємо
            self.tuning = False
            self.tm_raw, self.tm_windows, self.tm_over, self.tm_pending = [], [], [], None
            self.tm_over_m = []
        return {"ok": True, "message": ("Перезапусти гру: графіка змінюється лише при старті. " if running else "") +
                "Далі просто грай: FPS міряється фоном, графіка змінюється з кожним запуском, поки не досягне цілі"}

    async def restore_original(self, appid=None):
        """Повернути оригінальні налаштування гри (при наступному запуску). appid — гра, вибрана в меню (0.96.1);
        без нього — остання гра, як раніше."""
        appid = str(appid or self._last_app() or "")
        if not appid or appid == "0":
            return False

        def fn(e):
            e["restore_pending"] = True
            e["note"] = "Оригінал буде повернуто при наступному запуску"

        def job():
            for name in ("ue_tweaks.json", "unity_tweaks.json"):   # твіки рушіїв (Engine.ini UE5, boot.config Unity)
                uet = os.path.join(CFG_DIR, name)
                d = _load_json(uet, {})
                if appid in d:
                    d[appid]["restore_pending"] = True
                    _save_json(uet, d)
            return self._modify_tune(appid, fn)
        return await self._in_io(job)

    PROC = "/proc"

    def _busy_checker(self, running=""):
        """busy(appid, тека гри="", префікс="") → чи запущена гра. Не лише за current.json: гра, запущена без
        обгортки (прапорець uninstall_prepared — обгортка лише exec, або параметри запуску прибрано вручну), теж
        запущена — за процесами (SteamAppId в оточенні, префікс Proton, exe / аргумент з теки гри)."""
        import safe_io as S
        snap = S.processes(self.PROC)
        empty = not (snap["appids"] or snap["prefixes"] or snap["paths"])
        games = {}
        if not empty:
            try:
                games = self._installed_games(shortcuts=False)
            except Exception:  # noqa: BLE001
                games = {}
        memo = {}

        def busy(appid, install="", compat=""):
            a = str(appid)
            if running and a == str(running):
                return True
            if empty:
                return False
            key = (a, install, compat)
            if key not in memo:
                inst = install or (games.get(a) or {}).get("install") or ""
                comps = [c for c in (compat,) if c]
                if inst:
                    comps.append(os.path.join(os.path.dirname(os.path.dirname(inst.rstrip("/"))), "compatdata", a))
                comps.append(os.path.join(HOME, ".local", "share", "Steam", "steamapps", "compatdata", a))
                memo[key] = S.game_busy(snap, a, inst) or any(S.game_busy(snap, compat=c) for c in comps)
            return memo[key]
        return busy

    def _revert_core(self, running, full=False, busy=None):
        """Спільне для «Повернути все» і «Підготувати до видалення» (1.0): прибрати з ігор і системи все, що туди
        поклав AutoFPS, — ОДРАЗУ, а не з наступного запуску (після видалення плагіна наступного запуску вже не буде).
        running — appid запущеної гри (її не чіпаємо); busy(appid, тека, префікс) — ще й ігри, запущені без
        обгортки (за процесами). full — підготовка до видалення: що не вдалося одразу, — у «left» (а не «з
        наступного запуску»). Повертає {"done": [...], "left": [...], "pending": [...], "hlx_tried": [appid]}."""
        import autotune as AT
        import intro as IN
        import ue_tweaks as UE
        log = decky.logger.info
        done, left, pending, tried = [], [], [], []
        is_busy = busy or self._busy_checker(running)
        try:
            names = {a: g.get("name", "") for a, g in self._installed_games().items()}
        except Exception:  # noqa: BLE001
            names = {}

        def nm(a):
            return names.get(str(a)) or H.load_game(str(a)).get("name") or f"гра {a}"

        def safe(what, fn):
            try:
                r = fn()
                if r is not False:
                    done.append(what)
                return r
            except Exception as e:  # noqa: BLE001
                left.append(f"{what}: {e}")
                decky.logger.warning(f"повернути все — {what}: {e!r}")
                return None

        # 1. FSR 4 Lite / OptiScaler (HLX): оригінальні файли гри назад (dxgi.dll Proton вантажить і без override)
        for fn in sorted(glob.glob(os.path.join(os.path.dirname(H.game_file("0")), "*.json"))):
            appid = os.path.splitext(os.path.basename(fn))[0]
            g = _load_json(fn, {})
            if not (g.get("files") or g.get("enabled")):
                continue
            tried.append(appid)                   # remove_all цю гру вже не повторює (без подвійних рядків)
            name = g.get("name") or nm(appid)
            if is_busy(appid, g.get("install") or ""):
                pending.append(f"FSR 4: {name} — гра запущена")
                continue
            self._preset_hlx_off(appid)
            try:
                g2 = H.remove(appid, log) or {}   # без файлів — лише вимкнути (не ставити при запуску)
            except Exception as e:  # noqa: BLE001
                if g.get("files"):
                    left.append(f"FSR 4 {name}: {e}")
                decky.logger.warning(f"повернути все — FSR 4 {appid}: {e!r}")
                continue
            if g2.get("left"):
                left.append(f"FSR 4 {name}: не вдалося повернути {', '.join(g2['left'])[:160]} "
                            "(бекап AutoFPS збережено)")
            elif g.get("files"):
                done.append(f"FSR 4 прибрано: {name}")

        # 2. графіка ігор — оригінал одразу (незапущені ігри); «лише читання» знято
        dev = dict(getattr(self, "device", None) or {}) or None
        try:
            with _tune_lock():
                snap = {k: json.loads(json.dumps(e)) for k, e in _load_json(TUNE_FILE, {}).items()
                        if isinstance(e, dict)}
        except C.LockTimeout as ex:
            # 1.0.2: без замка tune.json не читаємо й не пишемо (обгортка саме підбирає графіку запущеній грі)
            snap = {}
            (left if full else pending).append("графіка ігор: дані підбору зараз зайняті (запускається гра) — "
                                               "натисни ще раз за хвилину")
            decky.logger.warning(f"повернути все — tune.json: {ex}")
        updated = {}
        base = json.loads(json.dumps(snap))      # 1.0.2 (рев'ю-2 №5): з чим порівнювати — пишемо лише змінені поля
        for k, e in snap.items():
            appid = k.split(":")[0]
            ch = False
            running_now = is_busy(appid, str(e.get("install") or ""), AT._compat_of(appid, e))
            if e.get("locked"):
                C.unlock_files(e.pop("locked"))
                e.pop("rule_lock", None)
                done.append(f"запис дозволено: {nm(appid)}")
                ch = True
            if e.get("applied_values"):
                ch = True
                if running_now:
                    e["restore_pending"] = True
                    e["note"] = "Оригінал буде повернуто при наступному запуску"
                    pending.append(f"графіка: {nm(appid)} — гра запущена")
                else:
                    try:
                        ok, why = AT.restore_now(appid, e, dev, log)
                    except Exception as ex:  # noqa: BLE001
                        ok, why = False, str(ex)
                        decky.logger.warning(f"повернути графіку {appid}: {ex!r}")
                    if ok:
                        done.append(f"графіка повернута: {nm(appid)}")
                    else:
                        e["restore_pending"] = True
                        e["note"] = "Оригінал буде повернуто при наступному запуску"
                        bak = str(e.get("config") or "") + AT.BAK
                        tail = f" (копія оригіналу: {bak})" if full and os.path.isfile(bak) else ""
                        (left if full else pending).append(f"графіка {nm(appid)}: {why}{tail}")
            # блок примусової графіки в Engine.ini (force_ini) — і коли файл графіки не знайшовся
            cfg = str(e.get("config") or "")
            if not running_now and cfg.lower().endswith(".ini") and "/Saved/" in cfg:
                eng = os.path.join(os.path.dirname(cfg), "Engine.ini")
                if os.path.isfile(eng):
                    try:
                        if UE.remove_from(eng, AT.UnrealAdapter.FORCE_BEGIN, AT.UnrealAdapter.FORCE_END):
                            done.append(f"примусову графіку прибрано: {nm(appid)}")
                    except Exception as ex:  # noqa: BLE001
                        left.append(f"Engine.ini {nm(appid)}: {ex}")
            if ch:
                updated[k] = e
        if updated:
            # лише поля, які змінив відкат (поставлені й прибрані), — поверх АКТУАЛЬНОГО запису: новіші mem_drop,
            # історія замірів, блокування від обгортки чи плагіна (у т. ч. між знімком і відкладеним повтором) лишаються
            diff = {k: ({f: v for f, v in e.items() if f not in base.get(k, {}) or base[k][f] != v},
                        [f for f in base.get(k, {}) if f not in e]) for k, e in updated.items()}

            # рев'ю-3 №3: запис — через чергу команд гри (_modify_tune_key): замок зайнятий — відкладається в ту саму
            # чергу, що й «Підібрати заново»; а новіша команда (cmd_gen змінився після знімка) — не скасовується
            for k, (sets, pops) in diff.items():
                def apply(cur, k=k, sets=sets, pops=pops, gen=base.get(k, {}).get("cmd_gen")):
                    if cur.get("cmd_gen") != gen:
                        decky.logger.info(f"повернути все: {k} — відтоді була новіша команда, її не скасовую")
                        return
                    cur.update(sets)
                    for f in pops:
                        cur.pop(f, None)
                self._modify_tune_key(k, apply)      # запису гри вже немає — не відроджуємо

        # 3. твіки Unreal (UE5 + «чиста картинка») — блоки з Engine.ini, «лише читання» знято
        st = _load_json(UE.STATE_FILE, {})
        for appid, e in st.items():
            if not isinstance(e, dict) or appid.startswith("_"):
                continue
            path = e.get("path")
            if path and os.path.isfile(path):
                if is_busy(appid, str(e.get("install") or ""), path.split("/pfx/")[0] if "/pfx/" in path else ""):
                    pending.append(f"твік Unreal: {nm(appid)} — гра запущена")
                    continue

                def ue(p=path):
                    a = UE.remove_from(p)
                    b = UE.remove_from(p, UE.CLEAN_BEGIN, UE.CLEAN_END)
                    was = UE._locked(p)
                    C.unlock_files([p])
                    return None if (a or b or was) else False
                safe(f"твік Unreal прибрано: {nm(appid)}", ue)
            e.update(applied=False, locked=False, restore_pending=True)
        if st:
            _save_json(UE.STATE_FILE, st)

        # 4. твік Unity (boot.config): значення назад і без «лише читання» (до 1.0 файл лишався 0444)
        ust = _load_json(UE.UNITY_STATE, {})
        for appid, e in ust.items():
            if not isinstance(e, dict):
                continue
            if is_busy(appid, str(e.get("install") or "")):
                pending.append(f"твік Unity: {nm(appid)} — гра запущена")
                continue
            for path, saved in (e.get("files") or {}).items():
                safe(f"твік Unity прибрано: {nm(appid)}", lambda p=path, sv=saved: None if UE.unity_restore(p, sv)
                     else False)
            inst = e.get("install") or ""
            for path in (UE.unity_boot_configs(inst) if inst and os.path.isdir(inst) else []):
                if UE._locked(path):
                    C.unlock_files([path])
                    done.append(f"запис дозволено: boot.config {nm(appid)}")
            e.update(files={}, applied=False, restore_pending=True)
        if ust:
            _save_json(UE.UNITY_STATE, ust)

        # 5. пропуск заставок — файли відео / рядки ini назад
        for appid, e in list((_load_json(IN.STATE_FILE, {}) or {}).items()):
            if is_busy(appid, str((e if isinstance(e, dict) else {}).get("install") or "")):
                pending.append(f"заставки: {nm(appid)} — гра запущена")
                continue
            safe(f"заставки повернуто: {nm(appid)}", lambda a=appid: IN.remove(a, log))

        # 6. тихий режим: 1440×900 у налаштуваннях самої гри — назад на рідну (поки games.json ще має quiet_res);
        #    «Роздільність гри» Steam поверне інтерфейс (подія / res_appids)
        import res_fix as RFX
        games = _load_json(GAMES_FILE, {})
        quiet_apps = [a for a, g in games.items() if isinstance(g, dict) and g.get("quiet_res")]
        marks = [a for a in (_load_json(RFX.QUIET_MARK, {}) or {}) if a not in quiet_apps]
        for a in quiet_apps + marks:
            if is_busy(a):
                pending.append(f"1440×900: {nm(a)} — гра запущена, повернеться після неї")
            else:
                safe(f"1440×900 у грі повернуто: {nm(a)}",
                     lambda a=a: None if RFX.run(a, [], log=log, restore=True, final=True) else False)
        if quiet_apps:
            for a in quiet_apps:
                games[a].pop("quiet_res", None)
            self._write_games_direct(games)

            def drop(apps=tuple(quiet_apps)):        # self.games — у циклі подій
                for a in apps:
                    (self.games.get(a) or {}).pop("quiet_res", None)
                self._save_games_bg()                # 1.0.2: новіша ревізія — старий знімок з черги її не перетре
            self._on_loop(drop)
            self._emit("autofps_quiet_res")
            done.append(f"тихий режим: 1440×900 прибрано ({len(quiet_apps)})")

        # 7. звук: підсилення динаміків і «динаміки не засинають» (файли PipeWire / WirePlumber поза нашою текою)
        try:
            import audio as AU
            d, lf = AU.revert_all()
            done += d
            left += lf
        except Exception as e:  # noqa: BLE001
            left.append(f"звук: {e}")

        # 8. резервні копії *.autofps.bak — ігор, графіку яких повернуто (решта лишаються як запасний оригінал)
        try:
            n = self._drop_backups()
            if n:
                done.append(f"резервні копії прибрано ({n})")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"резервні копії: {e!r}")
        return {"done": done, "left": left, "pending": pending, "hlx_tried": tried}

    def _drop_backups(self):
        """*.autofps.bak поруч із файлами ігор, графіка яких уже не наша (немає applied_values)."""
        import autotune as AT
        tune = _load_json(TUNE_FILE, {})
        live = [e for e in tune.values() if isinstance(e, dict) and e.get("applied_values")]
        # 1.0.2 (рев'ю-2 №1): і файли, які відкат не повернув (restore_left), і змінений нами сейв (sav_path) —
        # їхні копії лишаються; гра з незавершеним відкатом — жодної копії з її тек (належність не підтверджено)
        mine = [str(p) for e in live
                for p in [e.get("config"), e.get("sav_path")] + list(e.get("overlay_original") or {})
                + list(e.get("restore_left") or []) if p and ("/" in str(p) or os.sep in str(p))]
        ours = set(mine)
        busy_dirs = {os.path.dirname(p) for p in mine}
        roots = set()
        for e in live:
            cfg = str(e.get("config") or "")
            if cfg and (e.get("restore_pending") or e.get("restore_left")):
                roots.add(cfg.split("/Saved/")[0] if "/Saved/" in cfg else os.path.dirname(cfg))

        def keep(p):
            return os.path.dirname(p) in busy_dirs or any(p.startswith(r.rstrip("/") + "/") for r in roots)
        cands = set()
        for e in tune.values():
            if not isinstance(e, dict) or e.get("applied_values") or not e.get("config"):
                continue
            for p in [e["config"]] + list(e.get("overlay_original") or {}):
                d = os.path.dirname(str(p))
                if d and d not in busy_dirs:
                    cands.update(b for b in glob.glob(os.path.join(glob.escape(d), "*" + AT.BAK)) if not keep(b))
        for b in _load_json(AT.backups_file(), []) or []:
            if isinstance(b, str) and b.endswith(AT.BAK) and b[:-len(AT.BAK)] not in ours and not keep(b):
                cands.add(b)
        return AT.drop_backups(sorted(cands))

    def _revert_all_sync(self):
        """«Повернути всі ігри як було»: прибрати з ігор усе, що AutoFPS у них поклав (FSR 4 Lite, твіки Engine.ini /
        boot.config, пропуск заставок, «лише читання», підсилення динаміків), а графіку незапущених ігор повернути
        ОДРАЗУ (запущеної — після неї). ~/.config/autofps не видаляємо."""
        running = str(self.appid or (self._detect_game() or {}).get("appid") or "")
        r = self._revert_core(running)
        done, errors, skipped = r["done"], r["left"], r["pending"]
        if os.path.isfile(MAKO_CAP_FILE):
            if running:
                skipped.append("ліміт MAKO — гра запущена, повернеться після неї")
            else:
                self._emit("autofps_mako_cap_restore", _load_json(MAKO_CAP_FILE, None))
                done.append("ліміт MAKO повернуто")
        decky.logger.info(f"повернути все: {len(done)} змін, пропущено {skipped}, помилки {errors}")
        return {"ok": not errors, "done": len(done), "done_list": done, "skipped": skipped, "errors": errors[:5]}

    async def revert_all(self):
        try:
            return await self._blocking(self._revert_all_sync)
        except Exception as e:  # noqa: BLE001
            decky.logger.exception("повернути все")
            return {"ok": False, "done": 0, "skipped": [], "errors": [str(e)]}

    # ---------------- підготовка до видалення (1.0)

    DATA_DIR = os.path.join(HOME, ".local", "share", "autofps")

    def _launch_appids(self):
        """Ігри, у параметрах запуску яких може бути autofps-launch / mako-run від AutoFPS: усі ігри з наших
        записів + ярлики й ігри Steam, де в параметрах запуску справді є autofps (localconfig.vdf / shortcuts.vdf).
        Самі параметри читає й прибирає інтерфейс через SteamClient."""
        import intro as IN
        import ue_tweaks as UE
        ids = set()
        for k in _load_json(TUNE_FILE, {}) or {}:
            ids.add(str(k).split(":")[0])
        for k in _load_json(GAMES_FILE, {}) or {}:
            ids.add(str(k).split("@")[0])
        for fn in glob.glob(os.path.join(os.path.dirname(H.game_file("0")), "*.json")):
            ids.add(os.path.splitext(os.path.basename(fn))[0])
        for path in (IN.STATE_FILE, UE.STATE_FILE, UE.UNITY_STATE, os.path.join(CFG_DIR, "game_settings.json")):
            ids.update(str(k) for k in (_load_json(path, {}) or {}))
        try:
            for a, s in SC.shortcuts().items():
                if re.search(r"autofps|mako-run", s.get("opts", ""), re.I):
                    ids.add(str(a))
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"ярлики: {e!r}")
        try:
            import cleanup as CL
            for p in glob.glob(os.path.join(HOME, ".local", "share", "Steam", "userdata", "*", "config",
                                            "localconfig.vdf")):
                d = CL.parse_text_vdf(_read(p))
                st = (((d.get("UserLocalConfigStore") or {}).get("Software") or {}).get("Valve") or {}).get("Steam") \
                    or (((d.get("UserLocalConfigStore") or {}).get("Software") or {}).get("valve") or {}).get("steam") \
                    or {}
                apps = st.get("apps") or st.get("Apps") or {}
                for a, v in (apps.items() if isinstance(apps, dict) else []):
                    if isinstance(v, dict) and re.search(r"autofps", str(v.get("LaunchOptions", "")), re.I):
                        ids.add(str(a))
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"параметри запуску Steam: {e!r}")
        return sorted((a for a in ids if a.isdigit() and a != "0"), key=int)

    def _res_appids(self):
        """(res_appids, res_user): ігри, де «Роздільність гри» Steam поставив AutoFPS (тихий режим 1440×900 /
        телевізор) — інтерфейс поверне «Default»; res_user — {appid: роздільність}, яку гравець сам вибрав у меню
        AutoFPS (на ТВ ми її підміняли — повернути саме її, а не «Default»)."""
        quiet = {str(a) for a in (_load_json(C.QUIET_STEAM_FILE, []) or [])}
        touched = {str(a) for a in (_load_json(os.path.join(CFG_DIR, "dock_touched.json"), []) or [])}
        res = _load_json(os.path.join(CFG_DIR, "resolution.json"), {}) or {}
        user = {a: res[a] for a in touched if a in res}
        ids = (quiet | touched) - set(user)
        return sorted((a for a in ids if a.isdigit()), key=int), user

    def _data_mb(self):
        import cleanup as CL
        try:
            return round(CL.du(self.DATA_DIR, time.monotonic() + 10)[0] / 2 ** 20, 1)
        except Exception:  # noqa: BLE001
            return 0.0

    def _mako_cap_back(self, done, left):
        """Ліміт MAKO base_fps_cap у профілях, де його ставили ми: через інтерфейс (API плагіна MAKO), а якщо
        плагіна MAKO вже немає — напряму в conf.toml. Повертає записи для інтерфейсу або None."""
        data = _load_json(MAKO_CAP_FILE, None)
        recs = (data or {}).get("recs") or {}
        if not recs:
            return None
        if M.plugin_version():
            self._emit("autofps_mako_cap_restore", data)   # інтерфейс поверне через MAKO і викличе mako_cap_cleared
            done.append("ліміт MAKO: повернення надіслано в MAKO")
            return data
        try:
            back, skip = M.restore_caps(recs)
            if back:
                done.append(f"ліміт MAKO повернуто в conf.toml: {', '.join(back)}")
            if skip:
                done.append(f"ліміт MAKO вже змінено вручну — не чіпаю: {', '.join(skip)}")
            os.remove(MAKO_CAP_FILE)
        except Exception as e:  # noqa: BLE001
            left.append(f"ліміт MAKO: {e}")
        return None

    def _prepare_uninstall_sync(self):
        running = str(self.appid or (self._detect_game() or {}).get("appid") or "")
        if running:
            return {"ok": False, "done": [], "left": ["Зараз запущена гра — закрий її й натисни ще раз: "
                                                      "файли запущеної гри змінювати не можна"],
                    "launch_appids": [], "res_appids": [], "res_user": {}, "data_mb": self._data_mb(),
                    "running": True}
        busy = self._busy_checker("")
        r = self._revert_core("", full=True, busy=busy)
        done, left = r["done"], r["left"] + r["pending"]
        try:   # FSR 4 Lite і в іграх без запису AutoFPS (за позначкою в теці гри) — A1 remove_all
            ra = H.remove_all(decky.logger.info, running="", scan_orphans=True, busy=busy,
                              skip=r.get("hlx_tried") or ()) or {}
            done += [x for x in ra.get("done") or [] if x not in done]
            left += [x for x in ra.get("left") or [] if x not in left]
        except Exception as e:  # noqa: BLE001
            left.append(f"FSR 4 (пошук залишків): {e}")
        # обгортка більше нічого не застосовує (лише запускає гру), доки гравець не зробить будь-яку дію в меню
        C.mark_uninstall_prepared(True)
        mako = self._mako_cap_back(done, left)
        try:   # живлення / частота GPU / турбо CPU, які лишились після обриву (restore_on_start.json)
            d = _load_json(self.RESTORE_FILE, {})
            if any(d.get(k) for k in ("power", "gpu", "boost", "sched")):
                self._restore_after_restart()
                done.append("живлення й частоту GPU повернуто")
        except Exception as e:  # noqa: BLE001
            left.append(f"живлення: {e}")
        launch = self._launch_appids()
        res, user = self._res_appids()
        out = {"ok": not left, "done": done, "left": left, "launch_appids": launch, "res_appids": res,
               "res_user": user, "data_mb": self._data_mb(), "takeover_mb": self._takeover_mb(), "mako_cap": mako,
               "mako_run": M.mako_run_present()}
        decky.logger.info(f"підготовка до видалення: {len(done)} повернуто, не вдалося {left}, "
                          f"параметри запуску {len(launch)}, роздільність {len(res)}")
        return out

    async def prepare_uninstall(self):
        """«Підготувати до видалення» (1.0). Повертає {"ok", "done": [..], "left": [..], "launch_appids": [..],
        "res_appids": [..], "res_user": {appid: res}, "data_mb", "mako_cap": записи|None, "mako_run": bool}.
        Під час гри — {"ok": False, "running": True, "left": [пояснення]}."""
        for fn in (self._restore_display, self._tdp_restore, self._gpu_restore):   # цикл подій: свої знімки
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"підготовка до видалення: {e!r}")
        try:
            return await self._blocking(self._prepare_uninstall_sync)
        except Exception as e:  # noqa: BLE001
            decky.logger.exception("підготовка до видалення")
            return {"ok": False, "done": [], "left": [str(e)], "launch_appids": [], "res_appids": [],
                    "res_user": {}, "data_mb": 0.0}

    @staticmethod
    def _has_files(path):
        """У теці є хоч один файл (на будь-якій глибині)."""
        return any(files for _r, _d, files in os.walk(path))

    def _hlx_originals_busy(self):
        """Ігри, оригінальні файли яких досі лежать у кеші (hlx/backup/<appid>): FSR 4 ще стоїть (files), оригінал
        повернути не вдалося (left — бекап лишено навмисно) або тека бекапу не порожня — і бекапи без запису.
        Видалити кеш тоді — стерти ЄДИНІ копії файлів гри (гру Nexus / Game Pass Steam не відновить)."""
        busy, seen = [], set()
        for fn in sorted(glob.glob(os.path.join(os.path.dirname(H.game_file("0")), "*.json"))):
            appid = os.path.splitext(os.path.basename(fn))[0]
            seen.add(appid)
            g = _load_json(fn, {})
            if g.get("files") or g.get("left") or self._has_files(H._backup_dir(appid)):
                busy.append(g.get("name") or f"гра {appid}")
        for bdir in sorted(glob.glob(os.path.join(H.root(), "backup", "*"))):
            appid = os.path.basename(bdir)
            if appid not in seen and os.path.isdir(bdir) and self._has_files(bdir):
                busy.append(f"гра {appid} (оригінали без запису)")
        return busy

    def _takeover_dir(self):
        """Колишні файли HelixSR гравця, які AutoFPS переніс із тек ігор (takeover_helixsr) — не наш кеш."""
        return os.path.join(self.DATA_DIR, "hlx", "helixsr-takeover")

    def _takeover_mb(self):
        import cleanup as CL
        d = self._takeover_dir()
        if not os.path.isdir(d):
            return 0.0
        try:
            mb = round(CL.du(d, time.monotonic() + 10)[0] / 2 ** 20, 1)
        except Exception:  # noqa: BLE001
            mb = 0.0
        return max(mb, 0.1) if self._has_files(d) else 0.0      # дрібні файли — не «0 МБ» (кнопка в меню)

    def _delete_plugin_data_sync(self, with_takeover=False):
        if str(self.appid or (self._detect_game() or {}).get("appid") or ""):
            return {"ok": False, "freed_mb": 0.0, "error": "Зараз запущена гра — закрий її й натисни ще раз"}
        # оригінали файлів ігор, замінених FSR 4 Lite, лежать у цій теці (hlx/backup) — спершу повернути їх
        busy = self._hlx_originals_busy()
        if busy:
            return {"ok": False, "freed_mb": 0.0,
                    "error": "Кеш не видаляю: у ньому єдині копії оригінальних файлів гри (FSR 4 Lite) — "
                             + ", ".join(busy[:5]) + ". Спершу «Підготувати до видалення»; якщо файли не "
                             "повернулись — встав карту пам'яті з грою або поверни їх вручну з "
                             "~/.local/share/autofps/hlx/backup/<appid> у теку гри"}
        before = self._data_mb()
        keep = "" if with_takeover else self._takeover_dir()
        kept = self._takeover_mb() if keep else 0.0
        errs = []

        def onerr(fn, p, exc):
            errs.append(f"{os.path.basename(p)}: {exc[1] if isinstance(exc, tuple) else exc}")

        def rm(path):
            if os.path.isdir(path) and not os.path.islink(path):
                if sys.version_info >= (3, 12):
                    shutil.rmtree(path, onexc=onerr)
                else:
                    shutil.rmtree(path, onerror=onerr)
            else:
                try:
                    os.remove(path)
                except OSError as e:
                    errs.append(f"{os.path.basename(path)}: {e}")

        if os.path.isdir(self.DATA_DIR):
            if keep and os.path.isdir(keep):
                # колишні файли HelixSR гравця лишаємо (окреме підтвердження в інтерфейсі), решту — геть
                hlx_dir = os.path.dirname(keep)
                for name in os.listdir(self.DATA_DIR):
                    p = os.path.join(self.DATA_DIR, name)
                    if os.path.normpath(p) != os.path.normpath(hlx_dir):
                        rm(p)
                for name in os.listdir(hlx_dir):
                    p = os.path.join(hlx_dir, name)
                    if os.path.normpath(p) != os.path.normpath(keep):
                        rm(p)
            else:
                rm(self.DATA_DIR)
        left = self._data_mb() if os.path.isdir(self.DATA_DIR) else 0.0
        decky.logger.info(f"кеш AutoFPS видалено: {before - left:.1f} МБ" + (f", помилки {errs[:3]}" if errs else "")
                          + (f", колишні файли HelixSR лишено ({kept} МБ)" if kept else ""))
        return {"ok": not errs, "freed_mb": round(max(0.0, before - left), 1), "error": errs[0] if errs else "",
                "kept_takeover_mb": kept}

    async def delete_plugin_data(self, with_takeover=False):
        """Видалити ~/.local/share/autofps (кеш HLX тощо) — після підтвердження в інтерфейсі. Колишні файли HelixSR
        гравця (hlx/helixsr-takeover) — лише з with_takeover=True (окреме підтвердження).
        Повертає {"ok", "freed_mb", "error", "kept_takeover_mb"}."""
        try:
            return await self._blocking(self._delete_plugin_data_sync, bool(with_takeover))
        except Exception as e:  # noqa: BLE001
            decky.logger.exception("видалення кешу")
            return {"ok": False, "freed_mb": 0.0, "error": str(e)}

    async def mako_run_present(self):
        """Чи є ~/.local/bin/mako-run (1.0). Немає (MAKO видалено), а в параметрах запуску гри «mako-run …» від
        AutoFPS — гра не запуститься: інтерфейс прибирає mako-run з параметрів таких ігор."""
        return M.mako_run_present()

    async def qam_seen(self, key=None):
        """Фронтенд: гравець натиснув кнопку Steam / «…» (меню Steam) — наступна зміна ліміту FPS
        протягом ~1,5 хв вважається його вибором."""
        self.qam_t = time.time()
        if not getattr(self, "keys_ok", False):
            decky.logger.info(f"кнопки Steam: подія працює (eKey={key})")
        self.keys_ok = True                   # події кнопок працюють — запасний спосіб не потрібен
        return True

    async def mako_cap_saved(self, rec):
        """Перед записом cap: оригінал гравця для цього профілю й режиму (orig лишається від першого разу)."""
        self.mako_cap_ack = True
        try:
            recs = (_load_json(MAKO_CAP_FILE, None) or {}).get("recs") or {}
            rec = dict(rec or {})
            k = f"{rec.get('profile')}|{rec.get('mode')}"
            if k in recs and "orig" in recs[k]:
                rec["orig"] = recs[k]["orig"]
            recs[k] = rec
            _save_json(MAKO_CAP_FILE, {"recs": recs})
            return True
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"mako_cap_saved: {e!r}")
            return False

    async def mako_cap_result(self, ok, err=""):
        self.mako_cap_ack = True
        if not ok:
            decky.logger.warning(f"MAKO cap не записано: {err}")
            if self.appid:
                e = str(err)
                # назавжди — лише відомі причини; тимчасовий збій API (MAKO ще стартує) — на цю сесію
                hard = e == "adaptive" or "обнулив" in e or "Unknown configuration field" in e
                self._mako_cap_fail(hard, e or "помилка API MAKO")
        return True

    async def mako_cap_pending(self):
        """Що повернути в профіль MAKO, якщо гра не запущена (плагін перезапустився посеред гри)."""
        if self.appid or self._detect_game():
            return None
        return _load_json(MAKO_CAP_FILE, None)

    async def mako_cap_resend(self):
        """Фронтенд щойно завантажився — якщо запит посеред гри ще не прийнято, надіслати знову."""
        if self.appid and getattr(self, "mako_cap_sent", None) is not None and not getattr(self, "mako_cap_ack", False):
            self._mako_cap_emit()
        return True

    async def mako_cap_cleared(self):
        try:
            os.remove(MAKO_CAP_FILE)
        except OSError:
            pass
        return True

    async def set_setting(self, key, value):
        if key not in DEFAULT_SETTINGS:
            return False
        ok, value = setting_value(key, value)
        if not ok:
            # 1.0: невалідне значення (напр. mode "abc") давало ValueError у int(mode) на кожному тіку
            decky.logger.warning(f"налаштування {key}: недопустиме значення {value!r} — не змінюю")
            return False
        self._uninstall_undo()
        if key == "quiet" and getattr(self, "quiet_hold", None) is None and getattr(self, "loop", None) is not None:
            self.quiet_hold = str(self.settings.get("quiet", "off"))   # 0.96.1: до кінця дебаунсу гра — на старому
        self.settings[key] = value
        _save_json(SETTINGS_FILE, self.settings)
        self._after_setting(key, value)
        return True

    async def uninstall_reenable(self):
        """1.0: кнопка «Увімкнути знову» на банері «AutoFPS підготовлено до видалення» — зняти прапорець."""
        await self._in_io(self._uninstall_undo)
        return {"ok": not C.uninstall_prepared()}

    def _uninstall_undo(self):
        """1.0: після «Підготувати до видалення» гравець передумав — будь-яка дія в меню (налаштування, підбір,
        роздільність, тихий режим гри) знімає прапорець, і обгортка знову працює як звичайно."""
        if C.uninstall_prepared() and C.mark_uninstall_prepared(False):
            decky.logger.info("прапорець «підготовлено до видалення» знято — AutoFPS знову діє з наступного запуску гри")

    # ---------------- окремі налаштування гри (як «профіль гри» у швидкому меню SteamOS)

    def _game_name(self, appid):
        cache = getattr(self, "_names", {})
        if str(appid) not in cache and time.time() - getattr(self, "_names_t", 0) > 30:
            self._names_t = time.time()
            try:
                cache = {a: g["name"] for a, g in self._installed_games().items()}
            except Exception:  # noqa: BLE001
                cache = {}
            self._names = cache
        return cache.get(str(appid), "")

    def _profile_app(self, appid=None):
        """Чиї налаштування показує меню: гра, вибрана в меню (0.99.5 — навіть коли запущена інша),
        інакше запущена, інакше остання."""
        a = (str(appid) if appid and str(appid) != "0" else None) or self.appid or self._last_app()
        return str(a) if a and str(a) != "0" else None

    def _after_setting(self, key, value):
        # ue5_tweak — загальний; позначку «гра падала з твіком» знімає лише ue5_enable_game для своєї гри
        if key == "no_deck_mode":
            self._write_flags()
        if key == "stable_mode":
            self.limit_user = None
            self.applied_key = None
            if getattr(self, "phase", None) == "waiting":
                self.phase, self.phase_t = "warmup", time.time()
        if key == "quiet":
            # 0.96.1: дебаунс — гравець перемикав тихий режим 8 разів за хвилину (PoE2 20.12): кожен клік скидав
            # підбір графіки й міняв живлення посеред гри. Застосовуємо через QUIET_DEBOUNCE_S після останньої зміни
            self._quiet_changed(reset_tune=True)
        if key in ("auto_tdp", "vrr_eco", "stable_mode") and getattr(self, "phase", None) in ("locked", "manual"):
            self._tdp_begin()                    # одразу, а не з наступного запуску
        if key in ("mode", "bat_mode", "ac_mode", "enabled"):
            self.limit_user = None           # повзунок AutoFPS — ліміт знову веде AutoFPS
        """Що змінити одразу після зміни налаштування (загального чи окремого для гри)."""
        if (key == "lock_config" and not value) or (key == "autotune" and not value):
            self._unlock_game_files()
        if key == "mango_limiter" and self.appid:
            if not value:
                self.mango_cap = self._must_cap()
            elif self.cur_info.get("ext_fg"):
                self.mango_cap = True
            write_mango_limit(self._mango_cap_value())

    async def set_game_quiet(self, appid, on):
        """Тихий режим для окремої гри: on=False — вимкнено лише для неї (games.json → quiet: off)."""
        a = str(appid or "")
        if not a or a == "0":
            return False
        self._uninstall_undo()
        g = self.games.setdefault(a, {})
        if on:
            g.pop("quiet", None)
        else:
            g["quiet"] = "off"
        self._save_games_bg()                                  # запис — у потоці io, не в циклі подій
        decky.logger.info(f"тихий режим для {a}: {'як загальний' if on else 'вимкнено'}")
        self._quiet_changed(reset_tune=False, game=a)          # 0.96.1: дебаунс, як і загальний перемикач
        return True

    async def set_game_limit(self, appid, ac, mode=None):
        """0.99.5: ліміт FPS окремої гри (games.json limit_bat / limit_ac). mode None / "" / "same" — «як для всіх
        ігор» (ключ прибирається); інакше auto | vrr | 15…240. ac — від зарядки (True) чи від батареї."""
        a = str(appid or "")
        if not a or a == "0":
            return False
        own = None if mode in (None, "", "same") else str(mode)
        if own is not None and not C.limit_valid(own):
            decky.logger.warning(f"ліміт гри {a}: недопустиме значення {mode!r} — не змінюю")
            return False
        self._uninstall_undo()
        key = C.LIMIT_KEYS[bool(ac)]
        low = (self.games.get(a) or {}).get("low") if isinstance(self.games.get(a), dict) else None
        if isinstance(low, dict):                # 1.0.6 (рев'ю H2): нижча ціль — лише для того ліміту, для якого дозволена
            pre = "ac:" if ac else "bat:"
            for k in [k for k in low if k.startswith(pre) and k != f"{pre}{own}"]:
                low.pop(k, None)
        if own is None:
            g = self.games.get(a)
            if isinstance(g, dict):
                g.pop(key, None)
                if not g:
                    self.games.pop(a, None)
        else:
            self.games.setdefault(a, {})[key] = own
        self._save_games_bg()                                  # запис — у потоці io, не в циклі подій
        decky.logger.info(f"ліміт FPS гри {a} ({'зарядка' if ac else 'батарея'}): {own or 'як для всіх ігор'}")
        if self.appid and str(self.appid) == a and bool(ac) == bool(getattr(self, "ac", False)):
            self.limit_user = None                             # як зміна загального ліміту: веде AutoFPS
        return True

    async def mako_cap_clone(self, src, dst):
        """0.99.5: гравець зробив окремий профіль MAKO для гри (копія src) посеред гри — у копію перейшов і ліміт
        справжніх кадрів, який AutoFPS тимчасово поставив у src. Записуємо копії той самий оригінал, щоб після гри
        повернулось значення гравця, а не наш ліміт."""
        try:
            data = _load_json(MAKO_CAP_FILE, None) or {}
            recs = data.get("recs") or {}
            add = {}
            for r in recs.values():
                if isinstance(r, dict) and r.get("profile") == src and src != dst:
                    k = f"{dst}|{r.get('mode')}"
                    if k not in recs:
                        add[k] = dict(r, profile=dst)
            if add:
                recs.update(add)
                _save_json(MAKO_CAP_FILE, {"recs": recs})
            return True
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"mako_cap_clone: {e!r}")
            return False

    QUIET_DEBOUNCE_S = 5.0

    def _quiet_changed(self, reset_tune=False, game=None):
        """Тихий режим змінено: застосувати до поточної гри (живлення, 1440×900 у Steam, «графіку перевірю заново») через
        QUIET_DEBOUNCE_S після ОСТАННЬОЇ зміни, а не на кожен клік. Без циклу подій (тести, вивантаження) — одразу."""
        self.quiet_deb_n = int(getattr(self, "quiet_deb_n", 0) or 0) + 1
        self.quiet_deb_reset = bool(getattr(self, "quiet_deb_reset", False) or reset_tune)
        games = getattr(self, "quiet_deb_games", None) or set()
        if game is not None:
            games.add(str(game))
        else:
            games.add("*")
        self.quiet_deb_games = games
        tok = self.quiet_deb_n
        loop = getattr(self, "loop", None)
        if loop is None:
            self._quiet_apply(tok)
            return
        try:
            loop.call_later(self.QUIET_DEBOUNCE_S, lambda: self._quiet_apply(tok))
        except RuntimeError:                         # цикл подій уже закрито
            self._quiet_apply(tok)

    def _quiet_apply(self, tok):
        if tok != getattr(self, "quiet_deb_n", 0):
            return                                   # була новіша зміна — застосує її таймер
        reset, self.quiet_deb_reset = bool(getattr(self, "quiet_deb_reset", False)), False
        games, self.quiet_deb_games = getattr(self, "quiet_deb_games", None) or set(), set()
        hold, self.quiet_hold = getattr(self, "quiet_hold", None), None
        if hold is not None and games == {"*"} and str((getattr(self, "settings", None) or {}).get("quiet", "off")) == hold:
            decky.logger.info("тихий режим: перемкнули й повернули як було — нічого не змінюю")
            return
        self._emit("autofps_quiet_res")              # роздільність 1440×900 — додати / повернути
        if reset:
            self._run_io(self._quiet_reset_tune)     # «не тягне на тихому живленні» — для іншого режиму не діє
        cur = str(getattr(self, "appid", "") or "")
        if cur and ("*" in games or cur in games):
            self.quiet_ceil, self.quiet_turbo = None, False
            if getattr(self, "phase", None) in ("locked", "manual"):
                self._tdp_begin()                    # одразу (після дебаунсу), а не з наступного запуску

    async def set_game_resolution(self, appid, res):
        """Вибрана в AutoFPS роздільність гри (Steam ставить її сам; тут — для підбору графіки)."""
        a = str(appid)

        def reset_tune():
            with _tune_lock():
                tune = _load_json(TUNE_FILE, {})
                for k in list(tune):
                    if k.startswith(f"{a}:"):
                        for f in ("history", "failed", "ok", "converged", "ineffective", "last", "start_scaled",
                                  "ladder_sig", "quiet_fail"):
                            tune[k].pop(f, None)
                _save_json(TUNE_FILE, tune)

        def job():                                   # 1.0.2 (рев'ю №9): файли — у потоці io, не в циклі подій
            self._uninstall_undo()
            path = os.path.join(CFG_DIR, "resolution.json")
            data = _load_json(path, {})
            if res and res not in ("Default", "Native"):
                data[a] = res
            else:
                data.pop(a, None)
            _save_json(path, data)
            # нова роздільність — графіку й рівень FPS підбираємо заново
            try:
                reset_tune()
            except C.LockTimeout as e:
                self._retry_locked(reset_tune, f"роздільність {a}: tune.json", e)
        await self._in_io(job)
        old = dict(self.games.get(a) or {})
        # рівень FPS (і тихого режиму, 0.95) і все, що залежить від навантаження (живлення, частота GPU, 1440×900), —
        # заново; лічильник сесій, позначки інших перевірок, турбо, обмежувачі, вимкнений тихий режим — лишаються
        self._forget_level(a, self.RES_FIELDS)
        if old.get("quiet_res_off") or (old.get("quiet_res") and not (res and res not in ("Default", "Native"))):
            # гравець повернув рідну замість 1440×900 тихого режиму — більше не пропонуємо її цій грі
            self.games.setdefault(a, {})["quiet_res_off"] = True
        self._save_games_bg()
        self._emit("autofps_quiet_res")
        return True

    # ---------------- телевізор: подія ядра про (від)підключення екрана, без опитування

    def _hotplug_start(self):
        """Підписка на uevent ядра (netlink). Ядро саме повідомляє про HDMI/DP — плагін спить,
        доки екран не підключать чи відключать."""
        import socket
        try:
            sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15)  # NETLINK_KOBJECT_UEVENT
            sock.bind((0, 1))
            sock.setblocking(False)
            loop = asyncio.get_event_loop()
            loop.add_reader(sock.fileno(), self._hotplug_read)
            self.hp_sock, self.hp_ext = sock, C.external_display()
            if self.hp_ext:
                self._dock_audio(True)       # плагін стартував, коли телевізор уже підключено
                self._tv_apply(self.hp_ext)
            decky.logger.info(f"телевізор: стежу за підключенням екрана (зараз: {self.hp_ext or 'немає'})")
        except Exception as e:  # noqa: BLE001
            self.hp_sock = None
            decky.logger.warning(f"телевізор: підписка на події екрана не вдалася: {e!r}")

    def _dock_audio(self, tv):
        """Звук на телевізор при підключенні, назад на консоль — при відключенні."""
        if not self.settings.get("dock_audio", True):
            return
        try:
            import dock_audio as DA
            name = DA.to_tv() if tv else DA.to_handheld()
            decky.logger.info(f"звук: {'телевізор' if tv else 'консоль'} -> {name}")
            if tv and name:
                self._notify("AutoFPS: звук на телевізорі", "Звук перемкнено на телевізор")
            elif tv:
                decky.logger.warning("звук: у телевізора немає звукового виходу HDMI/DP — лишаю як є")
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"звук: перемкнути не вдалося: {e!r}")

    def _hotplug_stop(self):
        sock = getattr(self, "hp_sock", None)
        if sock:
            try:
                asyncio.get_event_loop().remove_reader(sock.fileno())
                sock.close()
            except Exception:  # noqa: BLE001
                pass
            self.hp_sock = None

    def _hotplug_read(self):
        drm = False
        while True:
            try:
                msg = self.hp_sock.recv(16384)
            except (BlockingIOError, OSError):
                break
            if b"SUBSYSTEM=drm" in msg:
                drm = True
        if drm and not getattr(self, "hp_pending", False):
            # кілька подій поспіль (EDID, режими) — перевіряємо стан один раз, коли все вляжеться
            self.hp_pending = True
            asyncio.get_event_loop().call_later(1.5, self._hotplug_check)

    def _hotplug_check(self):
        self.hp_pending = False
        ext = C.external_display()
        if not ext and getattr(self, "hp_ext", None) and \
                time.monotonic() < getattr(self, "resume_hold", 0) + 5:
            # після сну док/ТВ з'являється не одразу — не повертаємо звук і екран на консоль передчасно
            self.hp_pending = True
            asyncio.get_event_loop().call_later(5.0, self._hotplug_check)
            return
        if ext == getattr(self, "hp_ext", None):
            decky.logger.info("телевізор: подія екрана, стан без змін")
            return
        self.hp_ext = ext
        decky.logger.info(f"телевізор: {'підключено ' + str(ext) if ext else 'відключено'}")
        self._tv_apply(ext)
        asyncio.get_event_loop().run_in_executor(None, self._dock_audio, bool(ext))
        emit = getattr(decky, "emit", None)
        loop = getattr(self, "loop", None) or asyncio.get_event_loop()
        if emit:
            loop.create_task(emit("autofps_display"))

    async def display_state(self):
        """Для інтерфейсу: телевізор і роздільність Steam для ігор.
        На телевізорі — усі встановлені ігри рендерять не вище tv_max_height (за замовчуванням
        1080p; 4K-телевізор масштабує сам), ручні 16:10 → 16:9. Після відключення повертаються
        лише ті ігри, які змінив AutoFPS (ручна роздільність або «Default»). 1.0: у потоці (усі appmanifest)."""
        return await self._blocking(self._display_state_sync)

    def _display_state_sync(self):
        ext = C.external_display()
        res = _load_json(os.path.join(CFG_DIR, "resolution.json"), {})
        on = bool(self.settings.get("dock_auto", True))
        touched_file = os.path.join(CFG_DIR, "dock_touched.json")
        touched = set(_load_json(touched_file, []))
        games, handheld = {}, {}
        if ext and on:
            size = C.tv_render_size(ext, self.settings.get("tv_max_height", 1080))
            for a in set(self._installed_games(shortcuts=False)) | set(res):
                games[a] = C.dock_resolution(res[a], size[1]) if a in res else f"{size[0]}x{size[1]}"
            touched |= set(games)
            _save_json(touched_file, sorted(touched))
        else:
            quiet = self._quiet_res_map(res, external=False)
            handheld = {a: res.get(a) or quiet.get(a) or "Default" for a in touched | set(res) | set(quiet)}
        render = list(C.tv_render_size(ext, self.settings.get("tv_max_height", 1080))) if ext and on else None
        return {"external": ext, "enabled": on, "games": games, "handheld": handheld, "render": render}

    def _quiet_res_map(self, res=None, external=None):
        """{appid: "1440x900"} — вимогливі ігри тихого режиму (без власної роздільності гравця)."""
        res = _load_json(os.path.join(CFG_DIR, "resolution.json"), {}) if res is None else res
        out = {}
        for a in list(self.games):
            r = C.quiet_res_for(a, self.settings, self.games, manual=res.get(a) or "", external=external,
                                applied=True)
            if r:
                out[a] = r
        return out

    async def quiet_res_state(self):
        """Для інтерфейсу: яким іграм Steam має запускати 1440×900 (SetAppResolutionOverride). На ТВ — нічого:
        там роздільність веде логіка телевізора."""
        def job():
            ext = bool(C.external_display())
            return {"want": {} if ext else self._quiet_res_map(external=False), "tv": ext,
                    "res": "x".join(map(str, C.QUIET_RES))}
        try:
            return await self._blocking(job)
        except Exception as e:  # noqa: BLE001
            decky.logger.warning(f"quiet_res_state: {e!r}")
            return {"want": {}, "tv": True, "res": "x".join(map(str, C.QUIET_RES))}

    async def quiet_res_applied(self, apps):
        """Інтерфейс: ігри, яким «Роздільність гри» Steam справді стоїть 1440×900 від тихого режиму. Без цього
        res_fix і підбір графіки вважали б 900p активним, навіть коли гравець поставив у Steam свою."""
        new = {str(a) for a in (apps or []) if str(a).isdigit()}
        if new == (getattr(self, "quiet_steam", None) or set()):
            return True
        self.quiet_steam = new
        data = sorted(new)
        self._run_io(lambda: _save_json(C.QUIET_STEAM_FILE, data))   # запис — у потоці io
        decky.logger.info(f"тихий режим: 1440×900 у Steam — {data or 'жодна гра'}")
        return True

    async def display_restored(self):
        """Інтерфейс повернув роздільності після відключення телевізора."""
        try:
            os.remove(os.path.join(CFG_DIR, "dock_touched.json"))
        except OSError:
            pass
        return True

    async def start_tuning(self):
        """Кнопка «Почати підбір»: гравець уже в грі — короткий розігрів і замір."""
        if not self.appid:
            return False
        self._uninstall_undo()
        self.user_started = True
        now = time.time()
        self.samples = []
        # розігрів 5 с замість звичайних 20: шейдери меню вже скомпільовано
        self.phase = "warmup"
        self.phase_t = now - max(0.0, float(self.settings["warmup_s"]) - 5.0)
        self.message = "Розігрів 5 с, далі замір FPS…"
        self._notify("AutoFPS: підбір почався", "Грай як звичайно — за ~30 с AutoFPS підбере рівень FPS")
        return True

    async def reprobe(self):
        if self.appid:
            self._uninstall_undo()
            self._forget_level(self.appid, self.LEVEL_FIELDS)   # лише рівень FPS; пам'ять навчання лишається
            self._save_games_bg()                # 1.0.2 (рев'ю-2 №9): запис — у потоці io, не в циклі подій
            self._start_probe(time.time())
        return True

    # Поля запису games.json про рівень FPS (повторний замір їх прибирає) …
    LEVEL_FIELDS = ("base", "mult", "native_p10", "device", "updated", "drop_pending", "drop_seq", "up_n")
    # … і ще те, що залежить від навантаження гри (нова роздільність — заново)
    RES_FIELDS = LEVEL_FIELDS + ("tdp", "tdp_w", "tdp_fps", "tdp_apu", "eco", "gpu", "gpu_fail", "gpu_starved",
                                 "quiet_pair", "quiet_res", "quiet_res_check", "fg_advice")

    def _forget_level(self, appid, fields):
        """Прибрати поля fields із записів гри (спільний, тихого режиму, телевізора); порожні записи — геть.
        З RES_FIELDS — ще й позначки збережених живлення / частоти GPU (вони про ті самі значення)."""
        a = str(appid)
        for k in [k for k in list(self.games) if k == a or k.startswith(f"{a}@")]:
            g = self.games.get(k)
            if not isinstance(g, dict):
                self.games.pop(k, None)
                continue
            for f in fields:
                g.pop(f, None)
            if "tdp" in fields and isinstance(g.get("marks"), dict):
                for m in [m for m in g["marks"] if m.startswith(("tdp:", "gpu:", "gpu_fail", "gpu_starved"))]:
                    g["marks"].pop(m, None)
                if not g["marks"]:
                    g.pop("marks", None)
            if not g:
                self.games.pop(k, None)

    def _mark_app(self, appid, enabled=None, seen=None):
        """apps.json: «прочитав → змінив → записав» під одним замком (1.0.2, рев'ю-2 №8: «seen» з циклу подій і
        «enabled» з потоку io більше не перетирають одне одного)."""
        if not appid or str(appid) == "0":
            return
        with _APPS_LOCK:
            apps = _load_json(APPS_FILE, {})
            e = apps.setdefault(str(appid), {})
            if enabled is not None:
                e["enabled"] = bool(enabled)
            if seen is not None:
                e["seen"] = seen
            _save_json(APPS_FILE, apps)

    def _unlock_game_files(self, appid=None, tweaks=False):
        """Повернути дозвіл на запис файлам налаштувань (однієї гри або всіх). 1.0.2: у потоці io (не в циклі
        подій); замок tune.json зайнятий — повтор пізніше. tweaks — гру вимкнено: ще й Engine.ini твіку UE5."""
        def job():
            try:
                self._unlock_game_files_now(appid, tweaks)
            except C.LockTimeout as e:
                self._retry_locked(lambda: self._unlock_game_files_now(appid, tweaks), "зняти «лише читання»", e)
        self._run_io(job)

    def _unlock_game_files_now(self, appid=None, tweaks=False):
        with _tune_lock():
            tune = _load_json(TUNE_FILE, {})
            changed = False
            for k, e in tune.items():
                if isinstance(e, dict) and e.get("locked") and (appid is None or k.split(":")[0] == str(appid)):
                    C.unlock_files(e.pop("locked"))    # 1.0.2: і Engine.ini з блоком графіки (він теж у переліку)
                    changed = True
            if changed:
                _save_json(TUNE_FILE, tune)
        if tweaks and appid is not None:
            # 1.0.2: Engine.ini, який «лише читання» тримав твік UE5 (ue_tweaks.json), — без AutoFPS гра сама його пише
            import ue_tweaks as UE
            st = _load_json(UE.STATE_FILE, {}) or {}
            e = st.get(str(appid))
            if isinstance(e, dict) and e.get("path") and e.get("locked"):
                C.unlock_files([e["path"]])
                e["locked"] = False
                _save_json(UE.STATE_FILE, st)

    async def set_game_enabled(self, appid, enabled):
        """Фронтенд повідомляє, що змінив параметри запуску гри."""
        def job():                                   # 1.0.2 (рев'ю №9): файли — у потоці io, не в циклі подій
            if enabled:
                self._uninstall_undo()               # 1.0: явне увімкнення AutoFPS у грі — плагін знову діє
            self._mark_app(appid, enabled=enabled)
            if not enabled:
                self._unlock_game_files(appid, tweaks=True)   # без AutoFPS гра знову сама зберігає налаштування
            if enabled:  # нове увімкнення — знову повний режим
                for fn in (f"mode_{appid}", f"fast_{appid}", f"safeprobe_{appid}", f"safeprobe_fail_{appid}"):
                    try:
                        os.remove(os.path.join(CFG_DIR, fn))
                    except OSError:
                        pass
        await self._in_io(job)
        if enabled:
            self._preset_hlx(str(appid))
        return True

    def _preset_hlx(self, appid):
        """Перевірений набір гри з FSR 4 Lite (Space Marine 2): ставимо разом з AutoFPS — один раз;
        вимкнув гравець — більше сам не вмикаємо. Завантаження HLX (~300 МБ) — у фоні."""
        if not (C.game_preset(appid).get("hlx") or {}).get("auto"):
            return
        done = _load_json(self.PRESETS_DONE, {})
        # будь-яка історія HLX у цій грі (увімкнено, вимкнено, прибрано після падіння) — не втручаємось
        if f"{appid}:hlx" in done or H.load_game(appid) or getattr(self, "_hlx_bg", None) == appid:
            return
        self._hlx_bg = appid

        def job():
            a, inst, name = self._game_info(appid)
            try:
                if not inst:
                    return
                ac = H.assess(a, inst, name).get("anticheat")
                if ac:
                    # ризик бану — лише свідомо, вручну у вкладці FSR 4 (з попередженням AC_WARN)
                    d2 = _load_json(self.PRESETS_DONE, {})
                    d2[f"{a}:hlx"] = {"ok": False, "note": f"античит {ac} — лише вручну", "t": int(time.time())}
                    _save_json(self.PRESETS_DONE, d2)
                    self._notify("AutoFPS: FSR 4 Lite — лише вручну",
                                 f"{name or a}: у грі античит ({ac}). Увімкнути на свій ризик — вкладка FSR 4")
                    return
                if not H.installed_version():
                    H.download(decky.logger.info)          # ~300 МБ — поза замком
                with H.LOCK:
                    d2 = _load_json(self.PRESETS_DONE, {})
                    if f"{a}:hlx" in d2 or H.load_game(a) or str(self.appid) == a:
                        return                             # передумав / гра вже йде — наступного разу
                    H.install(a, inst, name, decky.logger.info, risk=False, offline=True)
                    d2[f"{a}:hlx"] = {"ok": True, "t": int(time.time())}
                    _save_json(self.PRESETS_DONE, d2)
                self._notify("AutoFPS: FSR 4 Lite увімкнено",
                             f"{name or a}: перевірений набір — FSR 4 Lite через OptiScaler, у грі апскейлер DLSS "
                             "(AutoFPS поставить його сам). Вимкнути — вкладка FSR 4")
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"набір FSR 4 {a}: {e!r}")
                self._notify("AutoFPS: FSR 4 Lite не встановився",
                             f"{name or a}: {str(e)[:160]}. Можна ввімкнути вручну у вкладці FSR 4")
            finally:
                self._hlx_bg = None
        loop = getattr(self, "loop", None)
        if loop:
            loop.run_in_executor(None, job)
        else:
            job()

    def _installed_games(self, shortcuts=True):
        """{appid: {"name", "install"}} з appmanifest усіх бібліотек Steam (+ не-Steam ярлики)."""
        skip = re.compile(r"proton|steam linux runtime|steamworks common|steamvr", re.I)
        games = {}
        for lib in _steam_libraries():
            try:
                names = os.listdir(lib)
            except OSError:
                continue
            for fn in names:
                if not (fn.startswith("appmanifest_") and fn.endswith(".acf")):
                    continue
                acf = _read(os.path.join(lib, fn))
                appid = re.search(r'"appid"\s+"(\d+)"', acf)
                name = re.search(r'"name"\s+"([^"]+)"', acf)
                idir = re.search(r'"installdir"\s+"([^"]+)"', acf)
                if appid and name and not skip.search(name.group(1)):
                    games[appid.group(1)] = {
                        "name": name.group(1),
                        "install": os.path.join(lib, "common", idir.group(1)) if idir else ""}
        if shortcuts:
            try:
                for a, s in SC.shortcuts().items():
                    games.setdefault(str(a), {"name": s["name"], "install": "", "shortcut": True,
                                              "launcher": s["launcher"]})
            except Exception as e:  # noqa: BLE001
                decky.logger.warning(f"ярлики не-Steam: {e!r}")
        return games

    async def list_games(self):
        """Встановлені ігри Steam (для кнопки «Увімкнути AutoFPS у грі»). 1.0: у потоці — читає всі appmanifest і ярлики."""
        def job():
            apps = _load_json(APPS_FILE, {})
            out = []
            for a, g in self._installed_games().items():
                info = apps.get(a, {})
                out.append({"appid": int(a), "name": g["name"],
                            "enabled": bool(info.get("enabled")),
                            "seen": int(info.get("seen", 0)),
                            "shortcut": bool(g.get("shortcut")), "launcher": g.get("launcher", "")})
            return sorted(out, key=lambda g: g["name"].lower())
        return await self._blocking(job)

    async def _blocking(self, fn, *args):
        return await asyncio.get_event_loop().run_in_executor(None, fn, *args)

    # ---------------- HLX FSR 4 Lite (HelixSR)

    def _game_info(self, appid):
        a = str(appid)
        info = self._installed_games().get(a) or {}
        g = H.load_game(a)
        inst = g.get("install") if os.path.isdir(g.get("install") or "") else info.get("install", "")
        if not inst and SC.is_shortcut(a):
            ng = self._nexus_game(a)
            if ng is not None:
                inst = ng.get("install", "")
        return a, inst, info.get("name") or g.get("name", "")

    def _nexus_game(self, a):
        """Гра Xbox / Game Pass (Nexus) для ярлика: запис Nexus, {} — ще не готова (докачується), None — не Nexus."""
        sc = SC.get(a) or {}
        if not sc.get("nexus_id"):
            return None
        m = re.search(r'"?(/[^"]*xodus-nexus/shortcuts/launch-game)', sc.get("opts", ""))
        return NX.game(sc["nexus_id"], m.group(1) if m else None) or {}

    async def hlx_status(self, appid=None):
        def run():
            H.check_latest()                     # кеш 6 год; мережа — лише коли застарів
            if appid:
                a, inst, name = self._game_info(appid)
                st = H.status(a, inst, name)
                if st["game"] is not None:
                    if getattr(self, "_hlx_bg", None) == a and not st["game"].get("enabled"):
                        st["game"]["busy"] = "FSR 4 Lite ставиться у фоні (перевірений набір)"
                    ng = self._nexus_game(a) if SC.is_shortcut(a) else None
                    if ng is not None and not st["game"].get("enabled"):
                        if not ng:
                            st["game"].update(route=None, busy="Nexus ще встановлює або оновлює гру")
                        elif ng.get("anticheat"):
                            st["game"].update(route=None, anticheat="Nexus", why="у грі античит (за даними Nexus) — FSR 4 Lite не ставимо")
                    elif SC.is_shortcut(a) and not st["game"].get("enabled") and not inst:
                        bn = (SC.get(a) or {}).get("launcher") == "battlenet"
                        nx = (SC.get(a) or {}).get("launcher") == "nexus"
                        st["game"].update(route=None, why=(
                            "Ігри Battle.net: FSR 4 Lite недоступний — WoW має лише FSR 1 (немає чого підмінити), "
                            "а Blizzard забороняє сторонні DLL (Warden, бан). Генерація кадрів MAKO працює"
                            if bn else "Xbox / Game Pass (Nexus): файли гри зашифровані — FSR 4 Lite поки не ставимо. "
                            "MAKO FG, ліміт, живлення й графіка працюють" if nx
                            else "Не-Steam ярлик: FSR 4 Lite тут поки не підтримується. MAKO FG працює"))
                return st
            return H.status()
        try:
            return await self._blocking(run)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"hlx_status: {e!r}")
            return {"installed": None, "latest": None, "update": False, "check_error": str(e), "game": None}

    async def hlx_enable(self, appid, risk=False):
        def run():
            a, inst, name = self._game_info(appid)
            if not inst:
                raise RuntimeError("гру не знайдено серед встановлених")
            if str(self.appid) == a:
                raise RuntimeError("гра зараз запущена — закрий її й увімкни ще раз")
            ng = self._nexus_game(a) if SC.is_shortcut(a) else None
            if ng is not None and not ng:
                raise RuntimeError("Nexus ще встановлює або оновлює гру — спробуй, коли закінчить")
            if ng and ng.get("anticheat"):
                raise RuntimeError("у грі античит (за даними Nexus) — FSR 4 Lite не ставимо")
            return H.install(a, inst, name, decky.logger.info, risk=bool(risk))
        try:
            g = await self._blocking(run)
            return {"ok": True, "route": g["route"], "ref": g["ref"], "version": g["version"]}
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"hlx_enable {appid} ({self._game_name(appid)}): {e!r}")
            return {"ok": False, "error": str(e)}

    def _preset_hlx_off(self, appid):
        """Гравець сам вимкнув FSR 4 у грі з набором — більше не вмикаємо автоматично."""
        if (C.game_preset(str(appid)).get("hlx") or {}).get("auto"):
            done = _load_json(self.PRESETS_DONE, {})
            done[f"{appid}:hlx"] = {"ok": False, "note": "вимкнено гравцем", "t": int(time.time())}
            _save_json(self.PRESETS_DONE, done)

    async def hlx_disable(self, appid):
        if str(self.appid) == str(appid):
            return {"ok": False, "error": "гра зараз запущена — закрий її й вимкни ще раз"}
        self._preset_hlx_off(appid)
        try:
            await self._blocking(H.remove, str(appid), decky.logger.info)
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def hlx_set_ll(self, appid, on):
        if str(self.appid) == str(appid):
            return {"ok": False, "error": "гра зараз запущена — закрий її й зміни ще раз"}
        try:
            g = await self._blocking(H.set_ll, str(appid), bool(on))
            return {"ok": True, "ll": bool(g.get("ll_limit")), "base": H.ll_base(str(appid))}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def hlx_set_ratio(self, appid, ratio):
        if str(self.appid) == str(appid):
            return {"ok": False, "error": "гра зараз запущена — закрий її й зміни ще раз"}
        try:
            g = await self._blocking(H.set_ratio, str(appid), float(ratio or 0))

            def fn(e):
                if e.get("engine") == "opti_ratio":
                    e.update(disabled=True, note="Рендер FSR 4 вибрано вручну — підбір роздільності вимкнено "
                                                 "(«Підібрати заново» поверне)")
                    e.pop("applied_level", None)
            await self._in_io(lambda: self._modify_tune(str(appid), fn))   # 1.0.2: файл — у потоці io
            return {"ok": True, "ratio": g.get("ratio", 0)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def hlx_set_mode(self, appid, mode=None):
        """Режим апскейлера окремої гри (None — як для всіх ігор). Діє з наступного запуску: OptiScaler читає
        налаштування на старті гри — під час гри лише запам'ятовуємо (ensure застосує при наступному запуску)."""
        running = str(self.appid) == str(appid)
        try:
            g = await self._blocking(H.set_mode, str(appid), mode or None, not running)
            if H.upscale_mode(str(appid), g)[0] != "game":
                def fn(e):
                    if e.get("engine") == "opti_ratio":
                        e.update(disabled=True, note="Режим апскейлера вибрано вручну — підбір роздільності вимкнено")
                        e.pop("applied_level", None)
                await self._in_io(lambda: self._modify_tune(str(appid), fn))   # 1.0.2: файл — у потоці io
            return {"ok": True, "ratio_mode": g.get("ratio_mode") or "", "ratio": g.get("ratio", 0), "next_launch": running}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def hlx_update(self):
        try:
            # кнопка «Оновити»: найновіший реліз HelixSR, навіть не перевірений AutoFPS (у меню — позначка)
            ver = await self._blocking(lambda: H.download(decky.logger.info, allow_unverified=True))
            return {"ok": True, "version": ver}
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"hlx_update: {e!r}")
            return {"ok": False, "error": str(e)}

    # ---------------- звук

    async def audio_state(self, appid=None):
        import audio as AU
        a = str(appid or self.appid or "")
        return {"latency": AU.effective(a) if a else 0, "known": a in AU.KNOWN,
                "choices": AU.CHOICES, "speakers_awake": AU.speakers_awake(),
                "boost": AU.boost_db(), "boost_choices": AU.BOOST_CHOICES}

    async def set_speaker_boost(self, db):
        import audio as AU
        try:
            r = await self._blocking(AU.set_speaker_boost, int(db))
            return {"ok": True, "boost": r}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e), "boost": AU.boost_db()}

    async def set_audio_latency(self, appid, ms):
        import audio as AU
        try:
            return {"ok": True, "latency": AU.set_latency(str(appid), int(ms))}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    def _audio_back_to_tv(self):
        """Після перезапуску звуку — вихід знову на телевізор, якщо він підключений."""
        if self.settings.get("dock_audio", True) and getattr(self, "hp_ext", None):
            self.loop.call_later(3.0, lambda: self.loop.run_in_executor(None, self._dock_audio, True))

    async def set_speakers_awake(self, on):
        import audio as AU
        if self.appid:
            return {"ok": False, "error": "закрий гру — звук на мить перезапуститься"}
        try:
            r = await self._blocking(AU.set_speakers_awake, bool(on))
            self._audio_back_to_tv()
            return {"ok": True, "on": r}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def restart_audio(self, force=False):
        import audio as AU
        if self.appid and not force:
            return {"ok": False, "error": "у запущеній грі звук зникне до її перезапуску — закрий гру"}
        try:
            await self._blocking(AU.restart_audio)
            self._audio_back_to_tv()
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    # ---------------- Радник: на що йде енергія і що реально заощадить (advisor.py, energy.py)

    ADVICE_FILE = os.path.join(CFG_DIR, "advice_state.json")
    SESSIONS_FILE = None      # None — CFG_DIR/sessions.jsonl

    def _sessions_path(self):
        return self.SESSIONS_FILE or os.path.join(CFG_DIR, "sessions.jsonl")

    def _sessions_append(self, rec):
        """Рядок у sessions.jsonl (останні 300): повна сесія радника або обірвана (0.95, "end")."""
        path = self._sessions_path()
        # 1.0: під замком (кінець гри в циклі подій і обірвана сесія в потоці), без недописаних рядків (NUL після
        # примусового перезавантаження), запис — через тимчасовий файл (обрізаний посередині файл губив усю історію)
        with self._SESSIONS_LOCK:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                lines = []
                if os.path.isfile(path):
                    with open(path, encoding="utf-8", errors="replace") as f:
                        lines = [ln for ln in f.read().replace("\0", "").splitlines() if ln.strip().startswith("{")]
                    lines = lines[-299:]
                lines.append(json.dumps(rec, ensure_ascii=False))
                tmp = f"{path}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            except OSError as e:
                decky.logger.warning(f"радник: sessions.jsonl: {e}")

    _SESSIONS_LOCK = __import__("threading").Lock()

    def _session_health(self):
        """0.95: у кожен запис сесії — пік відеопам'яті, простій через пам'ять (PSI full) і чи гра зависала."""
        psi0, psi1 = getattr(self, "psi0", None), self._psi_full_s()
        meds = getattr(self, "gpu_clk_meds", None) or []
        return {"gtt_peak": round(float(getattr(self, "gtt_peak", 0.0) or 0.0), 3),
                "psi_stall_s": round(psi1 - psi0, 1) if psi0 is not None and psi1 is not None else None,
                "hung": bool(getattr(self, "hang_seen", False)),
                **self._freeze_stats(),                       # 1.0.4: класи завмирань
                # 0.96: телеметрія (лише збір, рішень на ній немає): частота GPU під навантаженням і її найбільше
                # падіння за 60 с — можливий ранній сигнал витіснення відеопам'яті перед зависанням
                "gpu_mhz": round(percentile(meds, 0.5)) if meds else None,
                "gpu_drop60_max": round(float(getattr(self, "gpu_drop_max", 0.0) or 0.0)) if meds else None,
                "decision": self._arb_text()}

    HOT_CONFIRM_C = 85    # 1.0.4: «перегрів» підтверджено, якщо APU щонайменше стільки °C

    def _thermal_classify(self, s, now):
        """1.0.4: throttle_status каже «температура» (hot), а APU не гарячий — це лише прапорець («hot_flag»: можливо,
        невірно розібрані біти або короткий пік), не перегрів: заміри графіки через нього не стоять. Перший такий
        випадок сесії — з сирими бітами, температурою, частотою GPU і ватами (thr_evt) для діагностики."""
        t = (getattr(self, "telemetry", None) or {}).get("temp")
        s["temp"] = t
        if s.get("throttle") != "hot":
            return
        if t is None or t < self.HOT_CONFIRM_C:
            s["throttle"] = "hot_flag"
        if getattr(self, "thr_evt", None) is None:
            clk = [c for tc, c in (getattr(self, "gpu_clk_hist", None) or []) if now - tc <= 10]
            raw = s.get("thr_raw")
            self.thr_evt = {"kind": s["throttle"], "raw": f"0x{int(raw):x}" if raw is not None else None,
                            "temp": t, "gpu_mhz": round(percentile(clk, 0.5)) if clk else None,
                            "soc_w": round(s["soc"], 1) if s.get("soc") is not None else None,
                            "t": int(now - float(getattr(self, "game_started", now) or now))}
            why = "" if s["throttle"] == "hot" else (" — температура APU невідома, не вважаю перегрівом" if t is None
                                                      else f" — APU нижче {self.HOT_CONFIRM_C} °C, не вважаю перегрівом")
            decky.logger.info(f"тротлінг «температура»: {self.thr_evt}{why}")

    def _session_extra(self, appid, sess):
        """1.0.4: телеметрія сесії — версія плагіна, агрегати продуктивності (і від мережі), класи завмирань у
        _session_health, тротлінг, фактична роздільність і рендер, чи живлення було на стелі."""
        target = C.quality_target(self.settings, self.device, self._qgame()) if getattr(self, "device", None) else None
        try:
            sm = self._smooth(getattr(self, "game_started", 0.0), span=self.SM_KEEP_S)
        except Exception:  # noqa: BLE001
            sm = None
        q = getattr(self, "qres", None) or {}
        res = q.get("display") or ""
        if not res:
            rj = (_load_json_cached(os.path.join(CFG_DIR, "resolution.json"), {}) or {}).get(str(appid), "")
            dev = (self.device or {}).get("res") or []
            res = str(rj) if "x" in str(rj) else ("x".join(str(x) for x in dev[:2]) if len(dev) >= 2 else "")
            if getattr(self, "quiet_res_on", False):
                res = "x".join(map(str, C.QUIET_RES))
        render = q.get("render") or None
        if not re.fullmatch(r"\d+x\d+", str(res or "")):
            res = ""                                     # зіпсований рядок — без роздільності, але підсумок сесії живий
        if render and not re.fullmatch(r"\d+x\d+", str(render)):
            render = None
        frac = self._render_frac(appid)
        if not render and frac and res:
            w, h = (int(x) for x in res.split("x")[:2])
            render = f"{round(w * frac)}x{round(h * frac)}"
        return {"plugin_version": self._plugin_meta()[0], "target": target,
                **sess.perf_summary(target, sm, getattr(self, "sess_meas", None)), "res": res or None, "render": render,
                "lim_cap": getattr(self, "sess_lim_cap", None), "thr_evt": getattr(self, "thr_evt", None),
                "power_note": getattr(self, "pv_note", None) or getattr(self, "boost_note", None),   # 1.0.5
                **dict(zip(("spikes_by", "spike_cause"), self._spike_summary()[:2])),              # 1.0.6
                "gtt": self._gtt_session(), "low_note": getattr(self, "low_note", None)}

    def _last_game_sum(self, rec, row=None):
        """1.0.4: короткий підсумок гри для картки «Остання гра» (advice_state.json → games → appid → sum):
        FPS гри / ціль, вати, відеопам'ять, роздільність / рендер і 1–2 рядки пояснення."""
        target, fps = rec.get("target"), rec.get("fps_avg")
        g = self._gtt()
        why = []
        clean, lim = int(rec.get("clean_s") or 0), int(rec.get("limited_s") or 0)
        if clean and lim * 2 >= clean and rec.get("lim_cap"):
            # 1.0.4 (рев'ю №2): гра впиралась у ліміт FPS, нижчий за ціль графіки, — не «не тримає ціль»
            why.append(f"Ліміт FPS ({rec['lim_cap']:.0f}) нижчий за ціль графіки {target} — гра впиралась у ліміт")
        elif fps is not None and target:
            top_s, top_fps = int(rec.get("top_s") or 0), rec.get("top_fps")
            if fps < target * 0.95:
                # «навіть на максимальному живленні» — лише якщо ≥ 2 хв гри справді на найпотужнішій сходинці й там теж
                # нижче цілі (рев'ю №8: живлення наприкінці сесії ще не означає, що на ньому мірили)
                on_top = top_s >= self.LAST_TOP_MIN_S and top_fps is not None and top_fps < target * 0.95
                why.append(f"Гра не тримає ціль {target} навіть на максимальному живленні" if on_top
                           else f"Гра не тримала ціль {target} FPS")
            elif rec.get("held_pct") is not None:
                why.append(f"Ціль {target} FPS трималась {rec['held_pct']}% часу")
        if rec.get("hang_severe"):
            why.append("Гра серйозно зависала — ці заміри не вважаю успішними")
        # наступний запуск — лише підтверджена запланована зміна (рев'ю №9): єдина зміна арбітра сесії «з наступного
        # запуску» або справді записане зниження текстур (не «noop»); журнал рішень сесії сюди не переносимо
        arb = getattr(self, "arb", None) or {}
        nxt = self.ARB_LABEL.get(arb.get("kind")) if arb.get("kind") else None
        if not nxt and getattr(self, "mem_next", False):
            nxt = "текстури нижче (відеопам'ять)"
        if nxt:
            why.append(f"Наступний запуск — {nxt}")
        power = getattr(self, "pv_note", None) or getattr(self, "boost_note", None)   # 1.0.5: живлення / турбо
        if power:
            decky.logger.info(f"остання гра {self.appid}: {power}")
        cls, dom, n = self._spike_summary()           # 1.0.6: домінантна причина ривків — один рядок
        spikes = f"Ривки ({n}): переважно {self.SPIKE_NAMES[dom]} — {cls[dom]} з {n}" if dom else None
        if spikes:
            decky.logger.info(f"остання гра {self.appid}: {spikes} ({cls})")
        low = getattr(self, "low_note", None)          # 1.0.6: адаптивна нижча ціль
        return {"t": int(time.time()), "dur": rec.get("dur"), "fps": fps, "target": target, "power": power,
                "spikes": spikes, "low": low,
                "low1": rec.get("fps_low1"), "held_pct": rec.get("held_pct"),
                "soc_w": rec.get("soc_w"), "sys_w": (row or {}).get("sys"),
                "gtt_peak": rec.get("gtt_peak"), "gtt_total_gb": round(g[1] / 2 ** 30, 1) if g else None,
                "res": rec.get("res"), "render": rec.get("render"), "why": why[:2]}

    LAST_TOP_MIN_S = 120    # 1.0.4: «на максимальному живленні» — від стількох секунд гри на найпотужнішій сходинці

    def _last_game_card(self, appid):
        """1.0.4: дані картки «Остання гра» вибраної гри (без тостів) або None."""
        if not appid:
            return None
        st = _load_json_cached(self.ADVICE_FILE, {}) or {}
        sm = (((st.get("games") or {}).get(str(appid)) or {}).get("sum")) if isinstance(st, dict) else None
        return sm if isinstance(sm, dict) else None

    def _advisor_tick(self, now):
        """Раз на 5 с чистої гри — зразок споживання (sysfs, <1 мс); частка MAKO — раз на 30 с у фоні."""
        if not self.appid or now - getattr(self, "adv_t", 0) < ADV.SAMPLE_S or \
                self.phase not in ("locked", "manual"):
            return
        self.adv_t = now
        if self.tdp_cur is not None and now - self.tdp_last < 15:
            return                                   # щойно перемкнули профіль — ще перехідне
        ok, med, gpu = self._perf_window(now)
        if not ok:
            return
        if getattr(self, "sess", None) is None or self.sess.appid != str(self.appid):
            self.sess = ADV.SessAgg(self.appid, self.game_started)
        w, _wh, raw_dis, _pc = self._battery_now()
        dis = raw_dis and not self.ac            # Long_Life: на зарядці — не споживання системи
        s = EN.snapshot(w, dis)
        prof = self.pw.key(self.tdp_cur) if self.tdp_cur is not None and self.pw.levels else "?"
        s.update(prof=prof, ac=bool(self.ac), dis=dis, fps=med, gpu=gpu,
                 charge_w=(w if self.ac and not raw_dis else None))
        self._thermal_classify(s, now)             # 1.0.4: «гаряче» — лише з підтвердженою температурою
        try:                                       # 1.0.4: найпотужніша сходинка пристрою (не стеля тихого режиму)
            s["top"] = bool(self.pw.available and self.tdp_cur is not None and len(self.pw.levels)
                            and int(self.tdp_cur) >= len(self.pw.levels) - 1)
        except Exception:  # noqa: BLE001
            s["top"] = False
        self.sess.add(s, now)
        self.energy_last = dict(s, t=now, mako=(self.energy_last or {}).get("mako"))
        if self.ac and now - getattr(self, "adv_pd_t", 0) > 60:
            self.adv_pd_t = now
            self.pd_w = EN.pd_contract()
        if self._mako_active() and now - getattr(self, "adv_mako_t", 0) >= 30:
            self.adv_mako_t = now
            sess, pid = self.sess, self.pid
            if not hasattr(self, "mako_share"):
                self.mako_share = EN.MakoShare()

            def job():
                share = self.mako_share.sample(int(pid or 0))      # pid обгортки: гра й MAKO — нащадки
                if share is not None:
                    sess.add_mako(share)
                    if self.energy_last is not None:
                        self.energy_last["mako"] = round(share, 3)
            self._run_io(job)

    def _forecast(self, appid):
        """Скільки протримається батарея в цій грі — за минулими сесіями від батареї (Вт системи)."""
        try:
            path = self._sessions_path()
            mt = os.path.getmtime(path) if os.path.isfile(path) else 0
            cache = getattr(self, "_fc_cache", None)
            if not cache or cache[0] != mt:
                per = {}
                with open(path, encoding="utf-8") as f:
                    for ln in f:
                        try:
                            r = json.loads(ln)
                        except ValueError:
                            continue
                        if r.get("bat_s", 0) < 600:
                            continue
                        _k, row = ADV.main_prof(r)
                        if row and row.get("sys"):
                            per.setdefault(str(r.get("appid")), []).append(float(row["sys"]))
                cache = self._fc_cache = (mt, per)
            ws = cache[1].get(str(appid), [])[-5:]
            if not ws:
                tw = [v for d in ((self.games.get(str(appid)) or {}).get("tdp_w") or {}).values()
                      for v in (d or {}).values() if v]
                ws = tw[-5:]
            if not ws:
                return None
            w = sorted(ws)[len(ws) // 2]
            _pw, wh, _dis, _pc = self._battery_now()
            full = EN.battery_full_wh()
            return {"w": round(w, 1), "min_now": int(wh / w * 60) if wh else None,
                    "min_full": int(full / w * 60) if full else None, "n": len(ws)}
        except Exception:  # noqa: BLE001
            return None

    def _energy_now(self):
        e = getattr(self, "energy_last", None)
        if not e or not self.appid or time.time() - e.get("t", 0) > 30:
            return None
        return {k: (round(v, 1) if isinstance(v, float) else v) for k, v in e.items()
                if k in ("sys", "soc", "gfx", "cpu", "misc", "rest", "br", "throttle", "mako", "prof")}

    def _advisor_end(self):
        sess, self.sess = getattr(self, "sess", None), None
        if not sess or not self.appid:
            return
        try:
            self._advisor_finish(sess)
        except Exception:  # noqa: BLE001
            decky.logger.exception("радник: підсумок сесії")

    def _adv_ctx(self, appid, tune, model):
        g = self.games.get(appid) or {}
        tkey = self.tdp_key or self._tdp_saved_key()
        tkey = tkey.replace(":ac:", ":bat:")
        levels = [self.pw.key(i) for i in range(len(self.pw.levels))] if self.pw.available else []
        s = self.settings
        vrr = self._vrr()
        managed = bool(s.get("stable_mode")) or (s.get("auto_tdp", "battery") != "off"
                                                 and (not vrr or s.get("vrr_eco")))
        return {"levels": levels if managed else [], "tdp_w": (g.get("tdp_w") or {}).get(tkey),
                "tdp_fps": (g.get("tdp_fps") or {}).get(tkey), "spl": dict(P.PowerCtl.spl),
                "wh_full": EN.battery_full_wh(), "tune": tune, "model": model,
                "pd_w": getattr(self, "pd_w", None), "eco": g.get("eco")}

    def _advisor_finish(self, sess):
        appid = str(self.appid)
        tune = self._tune_entry(appid) or {}
        r = getattr(self, "reader", None)
        mem = {}
        if r is not None and getattr(r, "swap_min", None) is not None:
            vals = sorted(getattr(r, "swap_vals", []) or [])
            mem = {"swap_min": round(r.swap_min, 2),
                   "swap_med": round(vals[len(vals) // 2], 2) if vals else round(r.swap_min, 2),
                   "spikes": getattr(r, "spikes", 0), "spikes_mem": getattr(r, "spikes_mem", 0)}
        hg = H.load_game(appid) or {}
        try:
            mk = M.profile(self.ac, appid) if self._mako_active() else {}
        except Exception:  # noqa: BLE001
            mk = {}
        info = {"base": self.base, "mult": self.mult, "mode": self._mode(), "tv": bool(self.device.get("tv")),
                "tune": {k: tune.get(k) for k in ("level", "steps", "bound", "user_level", "mem_drop",
                                                  "engine", "converged")},
                "hlx": {"route": hg.get("route") if hg.get("enabled") else None, "ratio": hg.get("ratio"),
                        "render_frac": self._render_frac(appid)},
                "mako": {"mult": self.sfg, "perf": bool(mk.get("performance_mode"))} if mk else {},
                "mem": mem, **self._session_health(), **self._session_extra(appid, sess)}
        rec = sess.finalize(info)
        self._sessions_append(rec)
        st = _load_json(self.ADVICE_FILE, {})
        st["model"] = ADV.learn_backlight(st.get("model"), rec.get("bl_pairs"))
        gs = st.setdefault("games", {}).setdefault(appid, {})
        ctx = self._adv_ctx(appid, tune, st["model"])
        items = ADV.advise(rec, ctx)
        key, row = ADV.main_prof(rec)
        if row:
            gs["last"] = dict(row, prof=key, mako=rec.get("mako_share"), thr=rec.get("thr"),
                              t=int(time.time()), dur=rec.get("dur"))
        gs["sum"] = self._last_game_sum(rec, row)   # 1.0.4: картка «Остання гра» на вкладці «Гра»
        eco = (self.games.get(appid) or {}).get("eco") or {}
        if eco.get("state") == "trial":
            res = ADV.eco_result(rec, eco, ctx["wh_full"])
            if res and res["worth"]:
                eco.update(state="kept", result=res)
                self._save_games()
                gs.setdefault("st", {})["_toast_t"] = time.time()
                self._notify("AutoFPS: економ працює",
                             f"−{res['dw']:.1f} Вт ({res['w']:.0f} Вт), +{res['dm']} хв від батареї. "
                             "Не подобається картинка — AutoFPS → Гра → «Як було»")
            elif res:
                gs.setdefault("st", {})["_toast_t"] = time.time()
                self._eco_revert_bg(appid, res)     # рев'ю-4 №4: запис tune.json — у потоці io, не в циклі подій
        eco = (self.games.get(appid) or {}).get("eco") or {}
        if eco.get("state") == "kept" and eco.get("result"):
            r_ = eco["result"]
            items.insert(0, {"id": "eco_kept", "title": f"Економ: −{r_['dw']:.1f} Вт, +{r_['dm']} хв",
                             "body": f"Графіка на {eco.get('to_level', 0) - eco.get('from_level', 0)} сход. нижче, "
                                     "тихіший профіль живлення. Не подобається картинка — поверни",
                             "sig": f"eco:{eco.get('t')}", "gain_w": r_["dw"], "gain_min": r_["dm"],
                             "action": {"kind": "eco_revert", "label": "Як було"}, "toast": False, "prio": 1000})
        gs["items"], gs["t"] = items, int(time.time())
        gst = gs.setdefault("st", {})
        it = ADV.pick_toast(ADV.visible(items, gst), gst)
        if it:
            now = time.time()
            gst["_toast_t"] = now
            gst.setdefault(it["id"], {}).update(toast_sig=it["sig"], toast_t=now)
            self._notify(f"AutoFPS: {it['title']}", it["body"] + "\n(AutoFPS → Гра → Порада)")
        _save_json(self.ADVICE_FILE, st)
        decky.logger.info(f"радник: {appid} — {len(items)} порад, "
                          + ", ".join(f"{i['id']}" for i in items))

    @staticmethod
    def _eco_plan(e, act):
        """(сходинка зараз, сходинка економу) для запису підбору e."""
        if not e:
            raise RuntimeError("гру ще не підбирали — спершу зіграй з AutoFPS")
        old = int(e.get("level") or 0)
        new = min(int(e.get("steps") or 12) - 1, old + int(act.get("steps") or 1))
        if new <= old:
            raise RuntimeError("графіку нижче знижувати нікуди")
        return old, new

    def _eco_trial(self, appid, act, e=None, tune_ok=None):
        """tune_ok — advice_apply уже записав сходинку в потоці io (результат); None — записати тут.
        1.0.2 (рев'ю-3 №6): графіку не записано — живлення й економ не чіпаємо (без хибного «успіху»)."""
        e = e if e is not None else self._tune_entry(appid)
        old, new = self._eco_plan(e, act)
        if tune_ok is None:   # рев'ю-4 №3: лише фактичний запис (не «прийнято в чергу»)
            tune_ok = self._modify_tune_sync(appid, lambda x: x.update(level=new, eco_min=new))   # ціль не перебиває
        if not tune_ok:
            raise RuntimeError("графіку гри не вдалося записати — спробуй пізніше")
        g = self.games.setdefault(appid, {})
        saved = g.setdefault("tdp", {})
        from_tdp = {k: v for k, v in saved.items() if self._bat_key(k)}
        for k in from_tdp:
            saved.pop(k, None)             # інакше підбір живлення одразу поставить старий профіль
        if C.quiet_for(getattr(self, "settings", {}), g) == "max_quiet":
            g.pop("quiet_pair", None)      # max_quiet стартує з пари — без цього економ не змінив би живлення
        g["eco"] = {"state": "trial", "from_level": old, "to_level": new, "from_tdp": from_tdp,
                    "base_w": act.get("base_w"), "base_soc": act.get("base_soc"), "base": act.get("base"),
                    "t": int(time.time())}
        self._save_games_bg()
        decky.logger.info(f"радник: економ для {appid}: сходинка {old + 1} → {new + 1}, профіль — підбір заново")
        return f"Графіка {old + 1} → {new + 1} сходинка з наступного запуску; живлення підбереться тихіше"

    @staticmethod
    def _bat_key(k):
        """Ключ збереженого живлення консолі від батареї (не ТВ і не зарядка)."""
        parts = str(k).split(":")
        return len(parts) >= 3 and parts[-2] == "bat" and not any(p.startswith("tv") for p in parts)

    @staticmethod
    def _eco_back(frm):
        return lambda x: (x.update(level=frm), x.pop("eco_min", None))

    def _eco_revert(self, appid, tune_ok=None):
        """tune_ok — як у _eco_trial. Рев'ю-3 №6: графіку не повернуто — економ (з колишньою сходинкою й живленням)
        лишається, щоб повторити."""
        g = self.games.get(appid) or {}
        eco = g.get("eco")
        if not eco:
            return "Економ не був увімкнений"
        frm = int(eco.get("from_level") or 0)
        if tune_ok is None:
            tune_ok = self._modify_tune_sync(appid, self._eco_back(frm))
        if not tune_ok:
            raise RuntimeError("графіку гри не вдалося повернути — спробуй пізніше")
        g.pop("eco", None)
        g.setdefault("tdp", {}).update(eco.get("from_tdp") or {})
        self._save_games_bg()
        return f"Повернуто: сходинка графіки {frm + 1} і колишнє живлення — з наступного запуску"

    def _eco_revert_bg(self, appid, res):
        """Автоматичне повернення пробного економу після сесії (рев'ю-4 №4, №5): tune.json — у потоці io; живлення,
        економ і повідомлення «повернув» — лише після фактичного запису (у циклі подій). Не вдалося — економ
        лишається (кнопка «Як було»), лише запис у журнал."""
        eco = (self.games.get(appid) or {}).get("eco")
        if not eco:
            return
        back, t, w = self._eco_back(int(eco.get("from_level") or 0)), eco.get("t"), res.get("w", 0)

        def done(ok):
            cur = (self.games.get(appid) or {}).get("eco")
            if not ok:
                decky.logger.warning(f"радник: економ {appid} не повернуто — графіку не вдалося записати")
                self._notify("AutoFPS: економ не дав ефекту",
                             f"Споживання майже те саме ({w:.0f} Вт), але графіку повернути не вдалося — "
                             "AutoFPS → Гра → «Як було»")
                return
            if not cur or cur.get("t") != t:
                return                           # економ відтоді змінили — не чіпаємо
            self._eco_revert(appid, tune_ok=True)
            self._notify("AutoFPS: економ не дав ефекту",
                         f"Споживання майже те саме ({w:.0f} Вт) — повернув графіку і живлення як було")

        def job():
            ok = self._modify_tune_sync(appid, back)
            self._on_loop(lambda: done(ok))
        self._run_io(job)

    async def advice(self, appid=None):
        appid = str(appid or self._last_app() or "")
        st = _load_json(self.ADVICE_FILE, {})
        gs = (st.get("games") or {}).get(appid) or {}
        items = ADV.visible(gs.get("items") or [], gs.get("st") or {})
        if any(i.get("id") == "textures" for i in items):
            # порада з минулої сесії, а текстури вже знижено (кнопкою, захистом пам'яті чи GTT) — неактуальна
            try:
                te = self._tune_entry(appid) or {}
            except Exception:  # noqa: BLE001
                te = {}
            if int(te.get("mem_drop") or 0):
                items = [i for i in items if i.get("id") != "textures"]
        return {"appid": appid, "items": items,
                "last": gs.get("last"), "t": gs.get("t"),
                "eco": ((self.games.get(appid) or {}).get("eco") or {}).get("state")}

    async def advice_apply(self, appid, id_):
        appid = str(appid)
        st = await self._in_io(lambda: _load_json(self.ADVICE_FILE, {}))   # 1.0.2 (рев'ю-2 №9): файли — у потоці io
        gs = (st.get("games") or {}).get(appid) or {}
        it = next((i for i in gs.get("items") or [] if i.get("id") == id_), None)
        if not it or not it.get("action"):
            return {"ok": False, "message": "Порада вже неактуальна"}
        kind = it["action"].get("kind")
        try:
            if kind == "eco_trial":
                te = await self._in_io(lambda: self._tune_entry(appid)) or {}
                _old, new = self._eco_plan(te, it["action"])
                ok = await self._in_io(lambda: self._modify_tune_sync(appid, lambda x: x.update(level=new,
                                                                                                eco_min=new)))
                msg = self._eco_trial(appid, it["action"], te, tune_ok=ok)
            elif kind == "eco_revert":
                eco = (self.games.get(appid) or {}).get("eco")
                ok = None
                if eco:
                    back = self._eco_back(int(eco.get("from_level") or 0))
                    ok = await self._in_io(lambda: self._modify_tune_sync(appid, back))
                msg = self._eco_revert(appid, tune_ok=ok)
            elif kind == "mem_drop":
                if not await self._in_io(lambda: self._modify_tune(
                        appid, lambda e: e.update(mem_drop=max(1, int(e.get("mem_drop") or 0))))):
                    raise RuntimeError("гру ще не підбирали")
                msg = "Текстури на рівень нижче — з наступного запуску"
            elif kind == "render50":
                await self._blocking(H.set_ratio, appid, 2.0)
                msg = "Рендер 50 % (FSR 4) — з наступного запуску гри"
            else:
                return {"ok": False, "message": "Невідома дія"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "message": f"Не вдалося: {e}"}
        gs["items"] = [i for i in gs.get("items") or [] if i.get("id") != id_]
        gs.setdefault("st", {})[id_] = {"sig": it["sig"], "applied": int(time.time()),
                                        "until": time.time() + 30 * 86400}
        await self._in_io(lambda: _save_json(self.ADVICE_FILE, st))
        decky.logger.info(f"радник: {appid} застосовано {id_} — {msg}")
        return {"ok": True, "message": msg}

    async def advice_dismiss(self, appid, id_, days=None):
        """«Не зараз» (days) або «Не показувати» (None — доки порада та сама)."""
        appid = str(appid)
        st = _load_json(self.ADVICE_FILE, {})
        gs = st.setdefault("games", {}).setdefault(appid, {})
        it = next((i for i in gs.get("items") or [] if i.get("id") == id_), None)
        rec = {"sig": (it or {}).get("sig")}
        if days:
            rec["until"] = time.time() + float(days) * 86400
        else:
            rec["never"] = True
        gs.setdefault("st", {})[id_] = rec
        _save_json(self.ADVICE_FILE, st)
        return True

    # ---------------- «Перевірити оновлення» (AutoFPS, MAKO, FSR 4 Lite) — на вимогу

    # 1.0: стабільні релізи — теги vX.Y.Z (не pre-release, workflow release.yml); тестові збірки з main —
    # pre-release vX.Y.Z-bN (build.yml). За замовчуванням оновлювач бачить лише стабільні: /releases/latest
    # (найновіший не-pre-release; у списку з сотнею тестових збірок стабільний випадав би за сторінку).
    AFPS_RELEASES = "https://api.github.com/repos/olliolliolli/deck-auto-fps/releases?per_page=100"
    AFPS_LATEST = "https://api.github.com/repos/olliolliolli/deck-auto-fps/releases/latest"
    UPDATE_CHANNELS = ("stable", "test")

    def _was_test_install(self):
        """Чи стояла тестова збірка: поточний пакет зібраний CI з номером (-bN) або раніше працювали версії до 1.0
        (їх роздавали лише тестовими збірками vX.Y.Z-bN)."""
        try:
            if self._plugin_meta()[1] is not None:
                return True
            import versions
            order = (_load_json(versions.FILE, {}) or {}).get("order") or []
            return any(self._ver_tuple(str(v)) < (1, 0, 0) for v in order if self._ver_tuple(str(v)))
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _plugin_meta():
        meta = _load_json(os.path.join(_PLUGIN_DIR, "package.json"), {})
        try:
            build = int(meta["build"]) if meta.get("build") is not None else None   # CI пише номер збірки
        except (TypeError, ValueError):
            build = None
        return str(meta.get("version", "?")), build

    def _update_channel(self):
        ch = str((getattr(self, "settings", None) or {}).get("update_channel") or "stable")
        return ch if ch in self.UPDATE_CHANNELS else "stable"

    @classmethod
    def _rel_key(cls, ver, build):
        """Порядок версій: стабільна vX.Y.Z новіша за будь-яку тестову vX.Y.Z-bN тієї ж версії
        (тестові збірки йдуть до тегу; після тегу CI вимагає підняти версію). Без номера збірки
        (стабільний реліз або зібрано вручну) — як стабільна."""
        return (cls._ver_tuple(ver), 1, 0) if build is None else (cls._ver_tuple(ver), 0, int(build))

    @classmethod
    def _rel_newer(cls, ver, build, cur, cur_b):
        """Реліз (ver, build) — оновлення для встановленого (cur, cur_b)? Стабільний X.Y.Z НЕ новіший за встановлену
        тестову X.Y.Z-bN: тестові збірки версії X.Y.Z — це шлях до тегу vX.Y.Z (після тегу CI вимагає підняти
        версію), тож після оновлення через v1.0.0-bN той самий код удруге як v1.0.0 не пропонуємо."""
        if build is None and cur_b is not None and cls._ver_tuple(ver) == cls._ver_tuple(cur):
            return False
        return cls._rel_key(ver, build) > cls._rel_key(cur, cur_b)

    def _autofps_latest(self, channel=None):
        """Найновіший реліз AutoFPS з AutoFPS.zip і sha256 для каналу: stable — лише стабільні
        (vX.Y.Z, не pre-release); test — ще й тестові збірки з main (vX.Y.Z-bN)."""
        cur, cur_b = self._plugin_meta()
        channel = channel if channel in self.UPDATE_CHANNELS else self._update_channel()
        out = {"current": cur, "current_build": cur_b, "latest": None, "latest_build": None,
               "url": "", "sha256": "", "update": False, "error": "", "channel": channel,
               "prerelease": False}
        try:
            try:
                rels = json.loads(F.http_get(self.AFPS_RELEASES if channel == "test" else self.AFPS_LATEST,
                                             timeout=20))
            except RuntimeError as e:
                if channel == "test" or "404" not in str(e):
                    raise
                rels = []                         # /releases/latest: 404 — стабільних релізів ще немає
            if isinstance(rels, dict) and rels.get("tag_name") is not None:
                rels = [rels]                     # /releases/latest — один реліз
            elif isinstance(rels, dict) and str(rels.get("message", "")).lower() == "not found":
                rels = []                         # стабільних релізів ще немає
            if not isinstance(rels, list):
                raise ValueError("GitHub повернув не список релізів")
            best = None
            for rel in rels:
                if not isinstance(rel, dict) or rel.get("draft"):
                    continue
                tag = str(rel.get("tag_name") or "")
                pre = bool(rel.get("prerelease"))
                ms = re.fullmatch(r"v(\d+\.\d+\.\d+)", tag)
                mt = re.fullmatch(r"v(\d+\.\d+\.\d+)-b(\d+)", tag)
                if ms and not pre:
                    ver, build = ms.group(1), None
                elif mt and channel == "test":
                    ver, build = mt.group(1), int(mt.group(2))
                else:
                    continue                      # «latest», чернетки, тестові на стабільному каналі
                asset = next((a for a in rel.get("assets") or []
                              if isinstance(a, dict) and a.get("name") == "AutoFPS.zip"), None)
                if not asset or not asset.get("browser_download_url"):
                    continue
                key = self._rel_key(ver, build)
                if best is None or key > best[0]:
                    best = (key, ver, build, asset, pre)
            if best:
                _key, ver, build, asset, pre = best
                d = str(asset.get("digest") or "")
                out.update(latest=ver, latest_build=build, url=asset["browser_download_url"], prerelease=pre,
                           sha256=d.split(":", 1)[1] if d.startswith("sha256:") else "")
                out["update"] = self._rel_newer(ver, build, cur, cur_b)
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)[:200]
        return out

    async def plugin_version(self):
        """Версія для «Сервіс» (без мережі): версія, номер збірки CI, канал оновлень."""
        try:
            ver, build = await self._blocking(self._plugin_meta)
        except Exception:  # noqa: BLE001
            ver, build = "?", None
        return {"version": ver, "build": build, "channel": self._update_channel()}

    @staticmethod
    def _ver_tuple(v):
        return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])

    @classmethod
    def _newer(cls, latest, latest_b, cur, cur_b):
        """Пара (версія, збірка) з тегу vX.Y.Z-bN новіша за встановлену? Без номера збірки (зібрано
        вручну) — лише за версією: інакше та сама версія з CI здавалась би оновленням."""
        lv, cv = cls._ver_tuple(latest), cls._ver_tuple(cur)
        if cur_b is None or latest_b is None:
            return lv > cv
        return (lv, int(latest_b)) > (cv, int(cur_b))

    async def check_updates(self):
        """Кнопка «Перевірити оновлення»: усе одразу, свіжо (без кешу)."""
        def run():
            a = self._autofps_latest()
            M.check_latest(True)
            H.check_latest(True)
            return {"autofps": a, "mako": M.status(), "hlx": H.status()}
        try:
            return await self._blocking(run)
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}

    # ---------------- MAKO (лише версії й оновлення; налаштування — через API самого MAKO)

    PRESETS_DONE = os.path.join(CFG_DIR, "presets_done.json")

    async def game_preset(self, appid):
        """Набір MAKO для гри, що йде зараз з MAKO, — фронтенд створить профіль через API MAKO
        (профіль гри MAKO вміє створити лише поки гра запущена). Лише раз на гру."""
        a = str(appid)
        p = C.game_preset(a)
        if not p.get("mako") or str(self.appid) != a or not self._mako_active():
            return None
        done = _load_json(self.PRESETS_DONE, {})
        mako = {m: dict(v) for m, v in p["mako"].items()}
        if not self.device.get("vrr") or self.device.get("tv"):
            for v in mako.values():
                v.pop("gamescope_vrr_mode", None)
        return {"name": p.get("name") or self._game_name(a), "mako": mako, "done": bool(done.get(a))}

    async def game_preset_done(self, appid, ok, note=""):
        done = _load_json(self.PRESETS_DONE, {})
        done[str(appid)] = {"ok": bool(ok), "note": str(note)[:200], "t": int(time.time())}
        _save_json(self.PRESETS_DONE, done)
        decky.logger.info(f"набір MAKO {appid}: {'застосовано' if ok else 'пропущено'} — {note}")
        return True

    # ---------------- Xbox / Game Pass (Nexus Launcher)

    async def nexus_status(self, check=False):
        def run():
            st = NX.status()
            if check:
                try:
                    st["latest"] = NX.latest()
                except Exception as e:  # noqa: BLE001
                    st["latest_error"] = str(e)[:200]
            return st
        try:
            return await self._blocking(run)
        except Exception as e:  # noqa: BLE001
            return {"installed": False, "error": str(e)}

    async def nexus_install(self):
        try:
            r = await self._blocking(NX.install, decky.logger.info)
            return {"ok": True, **r}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def nexus_set_root(self, drive_id):
        try:
            root = await self._blocking(NX.set_install_root, str(drive_id))
            return {"ok": True, "root": root}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def nexus_remove(self):
        try:
            await self._blocking(NX.remove, decky.logger.info)
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    async def mako_profile_check(self, appid):
        try:
            return M.own_profile(str(appid))
        except Exception as e:  # noqa: BLE001
            return {"own": False, "fg": None, "error": str(e)}

    async def mako_status(self, force=False):
        try:
            await self._blocking(M.check_latest, bool(force))
            return M.status()
        except Exception as e:  # noqa: BLE001
            return {"installed": False, "check_error": str(e)}

    # ---------------- діагностика

    def _diagnostics_text(self):
        out = []
        try:
            out.append("\n===== живлення =====")
            out.append(json.dumps({"kind": self.pw.kind, "levels": [self.pw.label(i) for i in range(len(self.pw.levels))],
                                   "error": self.pw.error, "cli": self.pw.tdp.cli, "state": self.tdp_state,
                                   "level": self.tdp_cur, "ac": self.ac, "telemetry": P.telemetry(),
                                   "gpu": {"available": self.gc.available, "range": [self.gc.min, self.gc.max],
                                           "error": self.gc.error, "state": self.gpu_state,
                                           "clock": self.gpu_cur, "ref": self.gpu_ref,
                                           "now": self.gc.snapshot() if self.gc.available else None},
                                   "props": (self.pw.tdp._run("get-all-properties") or "")[:1500]},
                                  ensure_ascii=False, indent=2))
        except Exception as e:  # noqa: BLE001
            out.append(f"живлення: {e}")

        def sec(title):
            out.append(f"\n===== {title} =====")

        def add(text):
            out.append(text if isinstance(text, str) else json.dumps(text, indent=2, ensure_ascii=False))

        def tail(path, n):
            try:
                with open(path, encoding="utf-8", errors="ignore") as f:
                    return "".join(f.readlines()[-n:])
            except OSError as e:
                return f"(немає: {e.__class__.__name__})"

        def run(cmd):
            try:
                r = subprocess.run(cmd, env=_clean_env(), capture_output=True, text=True, timeout=3)
                return (r.stdout + r.stderr).strip() or f"(код {r.returncode}, без виводу)"
            except Exception as e:  # noqa: BLE001
                return f"(помилка: {e})"

        meta = _load_json(os.path.join(_PLUGIN_DIR, "package.json"), {})
        add(f"AutoFPS diagnostics · версія {meta.get('version', '?')} · "
            f"{time.strftime('%Y-%m-%d %H:%M:%S')}")

        sec("Пристрій")
        dmi = {k: _read(f"/sys/class/dmi/id/{k}") for k in
               ("sys_vendor", "product_name", "product_family", "product_version", "board_name")}
        add(dmi)
        add({k: v for k, v in self.device.items()})
        osr = _read("/etc/os-release")
        add("\n".join(l for l in osr.splitlines()
                      if l.split("=")[0] in ("PRETTY_NAME", "VERSION_ID", "BUILD_ID", "VARIANT_ID")))
        add(f"kernel: {_read('/proc/sys/kernel/osrelease')}")
        add(f"python: {sys.version.split()[0]}  uid: {os.getuid()}")

        sec("Інструменти")
        for tool in ("xprop", "mangohud", "gamescope", "python3"):
            add(f"{tool}: {shutil.which(tool) or 'НЕ ЗНАЙДЕНО'}")

        sec("Gamescope (читання атомів)")
        xprop = shutil.which("xprop") or "/usr/bin/xprop"
        add(run([xprop, "-root", "GAMESCOPE_FPS_LIMIT", "GAMESCOPE_DYNAMIC_REFRESH",
                 "GAMESCOPE_FOCUSED_APP"]))

        sec("Фрейм-генерація (MAKO)")
        add(M.status())
        add("множник MAKO для поточної гри: " + str(their_multiplier(self.ac)))
        add("Vulkan implicit layers:")
        for d in _layer_dirs():
            try:
                add(f"  {d}: {sorted(os.listdir(d))}")
            except OSError:
                pass
        add("--- conf.toml MAKO (перші 40 рядків) ---")
        add("\n".join(_read(M.CONF).splitlines()[:40]) or "(немає)")

        sec("Налаштування AutoFPS")
        add(self.settings)

        sec("Поточний стан")
        add({"appid": self.appid, "last_appid": getattr(self, "last_appid", None),
             "phase": self.phase, "base": self.base, "mult": self.mult,
             "native_p10": round(self.native_p10, 1), "message": self.message,
             "samples_in_memory": len(self.samples)})
        add("Журнал:")
        for e in getattr(self, "events", []):
            add(f"  {time.strftime('%H:%M:%S', time.localtime(e['t']))} {e['title']} — {e['body']}")
        add("current.json: " + (_read(CURRENT_FILE) or "(немає)"))

        sec("Графіка: самоперевірка (остання гра)")
        try:
            import settings_audit as SA
            aid = str(getattr(self, "last_appid", None) or self.appid or "")
            te = self._tune_entry(aid) if aid else None
            if te and te.get("install"):
                compat = os.path.join(os.path.dirname(os.path.dirname(te["install"])), "compatdata", aid)
                if not os.path.isdir(compat):
                    compat = os.path.join(HOME, ".local/share/Steam/steamapps/compatdata", aid)
                r = SA.audit(aid, te["install"], compat, dict(self.device))
                add({k: r.get(k) for k in ("engine", "config", "sav", "note", "max_at_7", "unmanaged")})
                for k, v in (r.get("steps") or {}).items():
                    add(f"  {k}: {' / '.join(v)}  (сходинки 1/4/7/10)")
            else:
                add("немає даних підбору для останньої гри")
        except Exception as e:  # noqa: BLE001
            add(f"самоперевірка: {e!r}")

        sec("Ігри")
        add({"apps.json": _load_json(APPS_FILE, {}), "games.json": self.games})
        tune = _load_json(TUNE_FILE, {})
        for e in tune.values():
            e.pop("original", None)  # великий і не потрібен
            e.pop("pre_preset", None)
        add({"tune.json": tune})

        sec("Параметри запуску Steam з AutoFPS (localconfig.vdf)")
        found = False
        for vdf in glob.glob(os.path.join(HOME, ".local/share/Steam/userdata/*/config/localconfig.vdf")):
            last_id = None
            for line in _read(vdf).splitlines():
                m = re.match(r'\s*"(\d+)"\s*$', line)
                if m:
                    last_id = m.group(1)
                m = re.match(r'\s*"LaunchOptions"\s+"(.*)"\s*$', line)
                if m and ("autofps" in m.group(1).lower() or "lsfg" in m.group(1).lower()
                          or "mako" in m.group(1).lower()):
                    add(f"  {last_id}: {m.group(1)}")
                    found = True
        if not found:
            add("  (не знайдено; Steam може записати зміни у файл пізніше)")

        sec("FSR 4 Lite (HLX)")
        for fn in sorted(glob.glob(os.path.join(os.path.dirname(H.game_file("0")), "*.json"))):
            g = _load_json(fn, {})
            add(f"  {os.path.basename(fn)}: enabled={g.get('enabled')} route={g.get('route')} ver={g.get('version')} "
                f"files={len(g.get('files') or [])} dir={g.get('dir')} error={g.get('error', '')}")

        sec("Уроки падінь (lessons.json) і остання сесія")
        add("  " + json.dumps(_load_json(os.path.join(CFG_DIR, "lessons.json"), {}), ensure_ascii=False)[:3000])
        add("  last_exit: " + json.dumps(_load_json(LAST_EXIT_FILE, {}), ensure_ascii=False)[:400])

        sec("Зависання й відеопам'ять (0.95)")
        add("heartbeat.json: " + (_read(_heartbeat_file()) or "(немає)"))
        add("gtt_hits.json: " + (_read(_gtt_hits_file()) or "(немає)"))
        add(f"зараз: hung={getattr(self, 'hung', False)} frozen_s={getattr(self.reader, 'frozen_s', 0)} "
            f"gtt={getattr(self, 'gtt_frac', 0.0):.0%} пік={getattr(self, 'gtt_peak', 0.0):.0%}")
        add("журнал ядра попереднього завантаження (зависання / ttm / amdgpu):")
        try:
            add("\n".join(self._kernel_hang_log(True, 0)[-40:]) or "  (нічого)")
        except Exception as e:  # noqa: BLE001
            add(f"  ({e!r})")

        sec("autofps.log (останні 200 рядків)")
        add(tail(_own_log_file(), 200))

        sec("Режими запуску й падіння")
        for fn in sorted(glob.glob(os.path.join(CFG_DIR, "fg_*"))):
            if os.path.basename(fn) != "fg_mode":
                add(f"  {os.path.basename(fn)}: ×{_read(fn)} (рішення на наступний запуск)")
        for fn in sorted(glob.glob(os.path.join(CFG_DIR, "mode_*"))):
            add(f"  {os.path.basename(fn)}: {_read(fn)}")
        add("last_crash.json: " + (_read(os.path.join(CACHE_DIR, "last_crash.json")) or "(немає)"))
        add(f"повільних tick-ів (>0.5 с): {getattr(self, 'slow_ticks', 0)}")
        add(f"launcher: {LAUNCHER} → " + ("є" if os.path.isfile(LAUNCHER) else "НЕМАЄ")
            + f", plugin dir: {_PLUGIN_DIR}")

        sec("wrapper.log (останні 80 рядків)")
        add(tail(os.path.join(CACHE_DIR, "wrapper.log"), 80))

        sec("Лог MangoHud (останній)")
        try:
            logs = sorted((os.path.join(LOG_DIR, f) for f in os.listdir(LOG_DIR)
                           if f.endswith(".csv")), key=os.path.getmtime)
        except OSError:
            logs = []
        if logs:
            last = logs[-1]
            add(f"{os.path.basename(last)} · {os.path.getsize(last)} байт · "
                f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(last)))}"
                f" · всього логів: {len(logs)}")
            lines = _read(last).splitlines()
            add("\n".join(lines[:6] + ["…"] + lines[-15:]))
        else:
            add("(логів немає — MangoHud нічого не записав)")

        sec("Лог Decky для AutoFPS (останні 120 рядків)")
        dlogs = sorted(glob.glob(os.path.join(HOME, "homebrew/logs/AutoFPS/*.log")),
                       key=os.path.getmtime)
        add(tail(dlogs[-1], 120) if dlogs else "(немає)")

        text = "\n".join(out)
        # приватність: домашню теку й номер акаунта Steam прибираємо
        text = text.replace(HOME, "~")
        text = re.sub(r"userdata/\d+", "userdata/<id>", text)
        return text

    async def collect_diagnostics(self):
        path = os.path.join(HOME, "autofps-diagnostics.txt")

        def run():
            text = self._diagnostics_text()          # xprop, steamosctl, журнали — не в циклі подій
            with open(path, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            return text
        try:
            text = await self._blocking(run)
            return {"ok": True, "path": "~/autofps-diagnostics.txt",
                    "size": len(text.encode("utf-8"))}
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"diagnostics failed: {e}")
            return {"ok": False, "error": str(e)}

    async def health(self, appid=None):
        """Самоперевірка (doctor.py): список пунктів з рівнем і можливим виправленням."""
        try:
            import doctor
            a = appid or self._last_app()
            return await self._blocking(doctor.check, str(a) if a else None)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"health failed: {e!r}")
            return [{"id": "health", "level": "error", "title": "Самоперевірка не вдалася",
                     "detail": str(e)[:300], "fix": None}]

    async def health_fix(self, fix_id):
        if fix_id == "enable_fps":         # налаштування живуть у пам'яті плагіна — міняємо тут
            await self.set_setting("enabled", True)
            return {"ok": True, "message": "Керування FPS увімкнено"}
        try:
            import doctor
            ok, msg = await self._blocking(doctor.fix, fix_id, install_launcher)
            decky.logger.info(f"health_fix {fix_id}: {ok} {msg}")
            return {"ok": ok, "message": msg}
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"health_fix failed: {e!r}")
            return {"ok": False, "message": str(e)[:300]}
