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
                 "ue5_tweak", "unity_tweak")

# Тихий режим (0.91): справжньої кривої вентилятора на Legion Go S немає (BIOS), тож тиша = менше тепла —
# стеля живлення, без турбо CPU, нижча температура APU. Вимкнути для окремої гри — games.json → "quiet": "off"
QUIET_MODES = ("off", "quiet", "max_quiet")
# Вимоглива гра в тихому режимі (на тихому живленні не тримає ціль на повній графіці): вихід гри 1440×900
# замість 1920×1200 панелі — 56 % пікселів, gamescope масштабує на панель. Перший крок «графіки нижче»:
# дає більше, ніж кілька сходинок якості, і не «мило», бо рендер не нижче QUIET_MIN_RENDER_H.
QUIET_RES = (1440, 900)
QUIET_MIN_RENDER_H = 720   # ефективна внутрішня роздільність (масштаб рендеру / FSR) — не нижче 720p
# ігри, яким інтерфейс справді поставив 1440×900 у «Роздільності гри» Steam (SetAppResolutionOverride):
# власна роздільність гравця в Steam важливіша — тоді ні res_fix, ні підбір графіки 900p не вважають
QUIET_STEAM_FILE = os.path.join(CFG_DIR, "quiet_res_steam.json")


def quiet_for(settings, game=None):
    """Тихий режим для гри: загальне налаштування, якщо гравець не вимкнув його саме для цієї гри."""
    q = str((settings or {}).get("quiet", "off"))
    if q not in QUIET_MODES:
        q = "off"
    if isinstance(game, dict) and game.get("quiet") == "off":
        return "off"
    return q


# 0.99.5: ліміт FPS окремої гри — у її записі games.json: limit_bat (від батареї), limit_ac (від зарядки).
# Ключа немає — «як для всіх ігор»: settings.json bat_mode / ac_mode (same → mode). game_settings.json не повертаємо
LIMIT_KEYS = {False: "limit_bat", True: "limit_ac"}


def limit_valid(m):
    """Допустимий ліміт FPS: auto | vrr | число 15…240 (рядком)."""
    m = str(m if m is not None else "")
    return m in ("auto", "vrr") or (m.isdigit() and 15 <= int(m) <= 240)


def limit_all(settings, ac=False):
    """Ліміт FPS для всіх ігор (загальний) від батареї / зарядки."""
    s = settings or {}
    m = str(s.get("mode", "auto"))
    if s.get("power_profiles", True):
        pm = str(s.get("ac_mode" if ac else "bat_mode", "same"))
        if pm != "same":
            m = pm
    return m


def limit_mode(settings, game=None, ac=False):
    """(ліміт, звідки) для гри: своє значення гри — «game», інакше загальне — «all».
    Без поправок «Стабільно й економно» (VRR → Авто) і телевізора — їх додає той, хто ставить ліміт."""
    own = game.get(LIMIT_KEYS[bool(ac)]) if isinstance(game, dict) else None
    if own is not None and limit_valid(own):
        return str(own), "game"
    return limit_all(settings, ac), "all"


def quiet_res_for(appid, settings=None, games=None, manual=None, external=None, applied=None):
    """«1440x900», якщо гра вимоглива в тихому режимі (games.json → quiet_res), тихий режим для неї
    увімкнено, гравець не вибрав власну роздільність (resolution.json, «рідна» — quiet_res_off), Steam
    справді запускає гру в 1440×900 (applied: None — з QUIET_STEAM_FILE, True — не перевіряти, напр. «що
    поставити» для інтерфейсу; інакше набір appid) і гра — на екрані консолі, не на ТВ."""
    settings = load_json(SETTINGS_FILE, {}) if settings is None else settings
    games = load_json(GAMES_FILE, {}) if games is None else games
    g = (games or {}).get(str(appid)) or {}
    r = g.get("quiet_res") if isinstance(g, dict) else None
    if not r or not re.match(r"^\d+x\d+$", str(r)) or quiet_for(settings, g) == "off" or g.get("quiet_res_off"):
        return None
    if manual is None:
        manual = load_json(os.path.join(CFG_DIR, "resolution.json"), {}).get(str(appid))
    if manual:
        return None                       # власна роздільність гравця важливіша
    if applied is None:
        applied = load_json(QUIET_STEAM_FILE, [])
    if applied is not True and str(appid) not in {str(x) for x in (applied or [])}:
        return None                       # у Steam своя роздільність гравця (або ще не поставили)
    if external is None:
        external = external_display()
    return None if external else str(r)


RES_TOL_FRAC = 0.015   # 0.96.1: «1440x904» — це 1440×900 (гра вирівнює розмір до кратного 8 / 16)
RES_TOL_PX = 8


def _res_wh(r):
    """«1440x904» / [1440, 904] / (1440, 904) → (1440, 904) або None."""
    if isinstance(r, (list, tuple)) and len(r) >= 2:
        try:
            return int(r[0]), int(r[1])
        except (TypeError, ValueError):
            return None
    m = re.match(r"^\s*(\d+)\s*[x×]\s*(\d+)\s*$", str(r or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def res_close(a, b, frac=RES_TOL_FRAC, px=RES_TOL_PX):
    """Дві роздільності — та сама з точністю до округлення: по кожній осі різниця ≤ px пікселів або ≤ frac.
    OptiScaler.log для R&C у 1440×900 пише «Display Resolution 1440x904» (вирівнювання) — це не «не діє»."""
    wa, wb = _res_wh(a), _res_wh(b)
    if not wa or not wb:
        return False
    for x, y in zip(wa, wb):
        if abs(x - y) > max(px, frac * max(x, y)):
            return False
    return True


def res_fits(display, want, frac=RES_TOL_FRAC, px=RES_TOL_PX):
    """Вихід гри — та сама роздільність або вписаний у неї зі смугами (гра тримає своє співвідношення сторін):
    1440x810 у 1440×900 (16:9 у 16:10) — 1440×900 ДІЄ. По одній осі збіг, по іншій — не більше."""
    if res_close(display, want, frac, px):
        return True
    d, w = _res_wh(display), _res_wh(want)
    if not d or not w:
        return False
    for i in (0, 1):
        j = 1 - i
        if abs(d[i] - w[i]) <= max(px, frac * w[i]) and d[j] <= w[j] + px:
            return True
    return False


def render_frac(render, display):
    """Частка рендеру від виходу (за висотою): 720x456 з 1440x904 → 0.504. Невідомо — None."""
    r, d = _res_wh(render), _res_wh(display)
    if not r or not d or not d[1]:
        return None
    return r[1] / float(d[1])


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
    games = load_json(GAMES_FILE, {}) or {}
    saved = (games.get(str(appid)) or {})
    if not s.get("enabled", True):
        return 0
    if not s.get("mango_limiter", True):
        # 1.0.2: обмежувач MangoHud вимкнено — як у плагіні (main: mango_cap). Обов'язковий виняток плагіна
        # (_must_cap: телевізор без VRR з генерацією кадрів) на старті не діє: на ТВ стартовий ліміт і так 0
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
    mode, _src = limit_mode(s, saved, ac)            # 0.99.5: своє значення гри важливіше за загальне
    if s.get("stable_mode") and mode == "vrr":
        mode = "auto"
    mult = 1
    if ext_fg:
        try:
            import mako as M
            # 1.0: і коли ліміт веде MAKO base_fps_cap, MangoHud на старті тримає той самий ліміт — страховка:
            # MAKO з adaptive_auto_base_fps_cap перекривав наш cap посеред гри (R&C 21.12: 70 FPS при ліміті 60).
            # Посеред гри MangoHud не чіпаємо (валило ігри); зниження ліміту діє через MAKO, підвищення — з запуску
            mult = max(1, M.multiplier(ac, str(appid)))
        except Exception:  # noqa: BLE001
            mult = 2
    max_hz = int(dev.get("max_hz", 120))
    if mode.isdigit():
        return max(1, min(int(mode), max_hz // mult))
    if mode == "vrr":
        return max_hz // mult
    # 0.95: у тихому режимі рівень пишеться під окремим ключем (<appid>@quiet / @max_quiet)
    q = quiet_for(s, saved)
    lvl = (games.get(f"{appid}@{q}") or {}) if q != "off" else {}
    try:
        base = int(lvl.get("base") or saved.get("base") or 0)
    except (TypeError, ValueError):
        base = 0
    # 1.0.2: збережений рівень міг бути з меншим множником (60 при ×2) — з ×3 на 120 Гц база не вища за 40
    return min(base, max_hz // mult) if base > 0 else 0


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


class BlockDamaged(ValueError):
    """1.0.2: блок AutoFPS у файлі гри (Engine.ini) пошкоджений — маркери BEGIN / END непарні. Файл не змінюємо:
    без кінцевого маркера «прибрати блок» відкинуло б усі рядки гравця нижче за ним."""


def check_block(lines, begin, end, path=""):
    """Маркери блоку парні й у правильному порядку (BEGIN … END, без вкладених і зайвих) — інакше BlockDamaged.
    Блоку немає зовсім — теж гаразд."""
    opened = None
    for i, ln in enumerate(lines or []):
        st = ln.strip()
        if st == begin:
            if opened is not None:
                why = f"другий початок блоку (рядок {i + 1}) без кінця попереднього (рядок {opened + 1})"
                break
            opened = i
        elif st == end:
            if opened is None:
                why = f"кінець блоку без початку (рядок {i + 1})"
                break
            opened = None
    else:
        if opened is None:
            return True
        why = f"немає кінця блоку, що почався в рядку {opened + 1}"
    raise BlockDamaged(f"{os.path.basename(path) or 'файл'}: блок AutoFPS пошкоджений — {why}; файл не змінюю")


def unlock_files(paths):
    for p in paths or []:
        try:
            st = os.stat(p).st_mode
            os.chmod(p, st | 0o200)
        except OSError:
            pass


def uninstall_flag():
    """1.0: прапорець «плагін підготовлено до видалення» — обгортка тоді лише запускає гру, нічого не змінюючи."""
    return os.path.join(CFG_DIR, "uninstall_prepared")


def mark_uninstall_prepared(on):
    """on=True — поставити прапорець (prepare_uninstall), False — зняти (гравець передумав: будь-яка зміна в меню)."""
    path = uninstall_flag()
    if on:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        import time as _t
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{int(_t.time())}\n")
        return True
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def uninstall_prepared():
    return os.path.isfile(uninstall_flag())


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
    """Окремі налаштування гри — більше не діють (1.0). Редактора game_settings.json немає з 0.87: застарілий файл
    читала лише обгортка, і ліміт / твіки гри розходились із тим, що показує меню. Файл не видаляємо (дані гравця),
    але й не застосовуємо; гра йде за загальними налаштуваннями (і тим, що задано для гри в меню: тихий режим тощо)."""
    return None


def stale_game_profiles():
    """Ігри з увімкненими застарілими окремими налаштуваннями (для одного рядка в журналі плагіна)."""
    d = load_json(GAME_SETTINGS_FILE, {})
    return sorted(a for a, v in d.items() if isinstance(v, dict) and v.get("enabled"))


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


def bad_log(msg):
    """Журнал пошкоджених файлів; плагін підміняє на decky.logger.warning."""
    try:
        import sys
        sys.stderr.write(msg + "\n")
    except Exception:  # noqa: BLE001
        pass


_BAD_SEEN = {}        # шлях → (mtime, розмір) пошкодженого файлу, який уже скопійовано в .bad


def quarantine(path, why=""):
    """1.0: пошкоджений файл (не JSON / не той тип) — копія <файл>.bad і рядок у журнал, один раз на версію файлу.
    До 1.0 такий файл мовчки ставав {} і наступний запис затирав дані гравця без сліду."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    sig = (st.st_mtime_ns, st.st_size)
    if _BAD_SEEN.get(path) == sig:
        return False
    _BAD_SEEN[path] = sig
    copied = False
    if st.st_size > 0:
        try:
            import shutil
            shutil.copyfile(path, path + ".bad")
            copied = True
        except OSError:
            pass
    bad_log(f"{os.path.basename(path)}: файл пошкоджений ({why or 'не JSON'})"
            + (f" — копія {path}.bad" if copied else ""))
    return copied


def load_json(path, default):
    """JSON із файлу. Немає файлу — default. Пошкоджений або не того типу, що default (dict / list), — копія .bad
    (quarantine) і default: дані гравця лишаються в копії, навіть якщо далі файл перезапишуть."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError:
        return default
    except ValueError as e:
        quarantine(path, f"не JSON: {str(e)[:60]}")
        return default
    if isinstance(default, (dict, list)) and not isinstance(data, type(default)):
        quarantine(path, f"очікувався {'обʼєкт' if isinstance(default, dict) else 'список'}, а там "
                         f"{type(data).__name__}")
        return default
    return data


# 1.0: пам'ять навчання — запис з fsync (переживе примусове перезавантаження після зависання гри)
DURABLE_FILES = ("tune.json", "games.json", "lessons.json")


def save_json(path, data):
    if os.path.basename(path) in DURABLE_FILES:
        return save_json_durable(path, data, indent=2)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    import threading
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def save_json_durable(path, data, indent=None):
    """Як save_json, але з fsync файлу й теки (0.95): запис переживе примусове перезавантаження одразу
    після нього — гра на відеопам'яті зависає намертво за секунди, кінця гри може не бути."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    import threading
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass                                   # тека без fsync (Windows у тестах) — файл уже на диску


# tune.json пишуть цикл подій плагіна (_record_tune), його потоки (_gtt_tick, _quiet_mark) і обгортка
# (autotune.py — окремий процес). Кожен робить «прочитав → змінив → записав»: без замка одна зміна
# перетирала іншу (губились mem_drop і позначки GTT). RLock — для потоків плагіна (вкладені виклики
# дозволено), flock на окремому файлі — між процесами. flock чекаємо обмежено: цикл подій не має
# «висіти» (0,3 с), потоки — до 3 с; не дочекались — пишемо без нього (як до 0.95), а не стоїмо.
import contextlib  # noqa: E402
import threading as _threading  # noqa: E402

_TUNE_RLOCK = _threading.RLock()
_tune_local = _threading.local()       # глибина вкладення в цьому потоці (flock — лише на зовнішньому рівні)


class LockTimeout(TimeoutError):
    """1.0.2: замок файлу (tune.json, lessons.json) не отримано вчасно. Операцію «прочитав → змінив → записав»
    тоді НЕ виконуємо (інакше старий знімок перетер би новіші зміни іншого процесу): обгортка пропускає підбір
    цього запуску, плагін повторює пізніше."""


def _flock(lock_path, timeout):
    """fd під flock; None — замка між процесами немає взагалі (без fcntl: Windows-тести) — тоді лише RLock.
    Не дочекались (файл тримає інший процес) або файл замка не відкрити — LockTimeout."""
    try:
        import fcntl
    except ImportError:
        return None                            # Windows (тести) — лише RLock
    try:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as e:
        # 1.0.2 (рев'ю-2 №6): flock є, а файл замка не відкрити на запис (створив інший користувач) — flock працює
        # і з дескриптором лише для читання; не відкрити зовсім — LockTimeout (без замка між процесами не пишемо)
        try:
            fd = os.open(lock_path, os.O_RDONLY)
        except OSError:
            raise LockTimeout(f"{os.path.basename(lock_path)}: файл замка не відкрити ({e})") from e
    import time as _t
    end = _t.monotonic() + max(0.0, timeout)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if _t.monotonic() >= end:
                os.close(fd)
                raise LockTimeout(f"{os.path.basename(lock_path)}: інший процес тримає замок довше {timeout:.1f} с")
            _t.sleep(0.02)


import importlib.util as _ilu  # noqa: E402
_HAVE_FCNTL = _ilu.find_spec("fcntl") is not None   # на Windows (тести) flock немає


def lock_log(msg):
    """Журнал проблем із замком tune.json; плагін підміняє на decky.logger.warning."""
    try:
        import sys
        sys.stderr.write(msg + "\n")
    except Exception:  # noqa: BLE001
        pass


@contextlib.contextmanager
def tune_lock(path=None, timeout=None):
    """Замок на load-modify-save tune.json (і для потоків, і між процесами). Спершу flock (обмежене
    очікування), потім RLock: RLock ніколи не тримають, поки чекають flock, — інший потік (і цикл подій)
    чекає на нього лише коротку секцію «прочитав → змінив → записав»."""
    with _file_lock(path or TUNE_FILE, _TUNE_RLOCK, _tune_local, timeout):
        yield


_JSON_LOCKS = {}                       # шлях → (RLock, threading.local) для json_lock
_JSON_LOCKS_GUARD = _threading.Lock()


def json_lock(path, timeout=None):
    """1.0: такий самий замок, як tune_lock, для іншого файлу (lessons.json: цикл подій, потоки плагіна, обгортка)."""
    with _JSON_LOCKS_GUARD:
        pair = _JSON_LOCKS.get(path)
        if pair is None:
            pair = _JSON_LOCKS[path] = (_threading.RLock(), _threading.local())
    return _file_lock(path, pair[0], pair[1], timeout)


RLOCK_WAIT_MAIN = 0.5       # очікування RLock у циклі подій (головний потік), с (1.0.2, рев'ю-2 №9: було 5)
RLOCK_WAIT_THREAD = 30.0    # у фонових потоках, с


def _release_flock(fd):
    if fd is None:
        return
    try:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
    except (ImportError, OSError):
        pass
    try:
        os.close(fd)
    except OSError:
        pass


@contextlib.contextmanager
def _file_lock(path, rlock, local, timeout=None):
    """1.0.2: замок не отримано (ні flock між процесами, ні RLock між потоками) — LockTimeout ДО тіла блоку:
    код усередині `with` (load → modify → save) без замка не виконується. Уже взятий flock звільняється."""
    main = _threading.current_thread() is _threading.main_thread()
    if timeout is None:
        timeout = 0.3 if main else 3.0
    name = os.path.basename(path)
    depth = getattr(local, "depth", 0)
    fd = None
    if depth == 0:
        try:
            fd = _flock(path + ".lock", timeout)
        except LockTimeout:
            lock_log(f"{name}: не дочекався замка між процесами — цю зміну не записую")
            raise
    # без безмежного очікування: потік, що застряг у ядрі (D) посеред запису, не має повісити цикл подій
    if not rlock.acquire(timeout=RLOCK_WAIT_MAIN if main else RLOCK_WAIT_THREAD):
        _release_flock(fd)
        lock_log(f"{name}: замок зайнятий надто довго — цю зміну не записую")
        raise LockTimeout(f"{name}: замок між потоками зайнятий надто довго")
    local.depth = depth + 1
    try:
        yield
    finally:
        local.depth = depth
        rlock.release()
        _release_flock(fd)


def hmean(vals, floor_frac=0.5):
    """Середній FPS як кадри ÷ час (гармонійне середнє вибірок FPS): звичайне mean(1000/кадр) завищене —
    повільні кадри тривають довше, а важать у ньому як швидкі (аудит 0.92: +1,5 %).
    Кадри повільніші за 2× медіанний (FPS < floor_frac · медіана) — завантаження / підвантаження, не гра:
    один кадр 0,05 FPS обвалив би гармонійне до нуля (R&C 01:01: медіана 39,9, гармонійне 0,2)."""
    v = [float(x) for x in vals if x is not None and float(x) > 0]
    if not v:
        return 0.0
    if floor_frac:
        lo = percentile(v, 0.5) * floor_frac
        v = [x for x in v if x >= lo] or v
    return len(v) / sum(1.0 / x for x in v)


def window_stats(vals):
    """Одна метрика FPS для всіх рішень плагіна: середнє (гармонійне), 5-й/10-й перцентилі, медіана."""
    v = [float(x) for x in vals if x is not None]
    if not v:
        return {"n": 0, "avg": 0.0, "p5": 0.0, "p10": 0.0, "p50": 0.0}
    return {"n": len(v), "avg": hmean(v), "p5": percentile(v, 0.05),
            "p10": percentile(v, 0.10), "p50": percentile(v, 0.5)}


def percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


# ---------------------------------------------------------------- плавність кадрів
# MangoHud (log_interval=250) пише в CSV кожні 250 мс час ОСТАННЬОГО кадру гри (frametime, мс;
# fps = 1000/frametime) — це вибірка окремих кадрів (~4 на секунду), а не середнє за інтервал.
# Шар MangoHud стоїть перед MAKO — у CSV лише справжні кадри гри (з MAKO ×2 при ліміті 30 — 33,3 мс).
# Тому: перцентилі часу кадру за 1–3 хв — чесна оцінка розподілу кадрів (1% low), а короткий ривок
# потрапляє у вибірку з імовірністю ≈ (час кадру)/(250 мс): кількість ривків оцінюємо з поправкою,
# а рішення ухвалюємо лише за кількох помічених подій (одна випадкова вибірка — не вирок).
SMOOTH_INTERVAL_MS = 250.0    # log_interval обгортки
SMOOTH_LOW_RATIO = 0.85       # 1% low (посекундний) ≥ 85 % ліміту (30 → 25,5 FPS; 40 → 34; 60 → 51)
SMOOTH_LOW_RATIO_FG = 0.90    # з MAKO при базі < 40 без VRR: кожен довгий кадр гри генерація розтягує на кілька —
                              # тут 1% low з ОДИНОЧНИХ кадрів, як у 0.90 (Stellar Blade 30 + MAKO)
SMOOTH_LOW_RATIO_MAKO = 0.75  # 0.96.1: MAKO ×2 при базі ≥ 40 / VRR — згенеровані кадри ховають тремтіння бази
SMOOTH_GOOD_MARGIN = 0.05     # «добре» — на 5 % вище порогу (гістерезис: між ними — «на межі»)
STUTTER_MAX_MIN = 6.0         # ривків за хвилину (оцінка) — більше вже помітно як «рвано»
STUTTER_MIN_EVENTS = 3        # …і щонайменше 3 помічені події у вибірці — інакше це шум вибірки
HITCH_RATIO = 2.0             # ривок: кадр довший за 2× медіану вікна…
HITCH_ADD_MS = 8.0            # …і за кадр цілі + 8 мс (без цього 10 мс при 200 FPS меню — «ривок»)
HITCH_MIN_MS = 50.0           # 0.96.1: …і щонайменше 50 мс — видима затримка (кадр 33 мс при цілі 40 — не ривок)
HITCH_MIN_MS_MAKO = 60.0      # з генерацією ×2 — 60 мс
SMOOTH_WIN_N = 4              # 0.96.1: 1% low — з посекундних середніх (4 вибірки по 250 мс), а не з одиночних кадрів
SMOOTH_CHUNK_N = 120          # 0.96.1: «нерівно» — лише стабільно: щонайменше 2 відрізки по 30 с поспіль
FG_MIN_BASE = 40              # генерація ×2 має сенс від стабільних 40 FPS гри…
FG_MIN_LOW = 36               # …з 1% low ≥ 36 (кадр ≤ 28 мс — менше артефактів і затримки)


def _low1(fts, win=SMOOTH_WIN_N):
    """(1% low посекундний, 1% low з одиночних кадрів). Посекундний — 99-й перцентиль ковзного середнього часу кадру за
    win вибірок (≈ 1 с): кілька повільних одиночних кадрів (підвантаження, тремтіння обмежувача MAKO 20 / 30 мс по черзі
    при середньому 25) не роблять «1% low 22» з ідеально плавної картинки (R&C / PoE2 20.12)."""
    if not fts:
        return 0.0, 0.0
    raw = 1000.0 / percentile(fts, 0.99)
    if len(fts) < win * 2:
        return raw, raw
    s = sum(fts[:win])
    roll = [s / win]
    for i in range(win, len(fts)):
        s += fts[i] - fts[i - win]
        roll.append(s / win)
    return 1000.0 / percentile(roll, 0.99), raw


def smooth_stats(frames, base_fps=0, interval_ms=SMOOTH_INTERVAL_MS, mako=False):
    """Метрики плавності за вибіркою кадрів: frames — [час кадру мс] або [(мс, mem, rep)], де
    mem — кадр під час сплеску підкачки (ривок через пам'ять, не через «не тягне»), rep — значення
    повторилось у наступному рядку (гра не показала жодного кадру ≥ 250 мс — зависання).
    mako — генерація кадрів ×2 (поріг ривка 60 мс замість 50).

    Повертає: n, secs (скільки секунд гри охоплює вибірка), avg (середній FPS = 1000/середній кадр),
    low1 (1% low з посекундних середніх, без ривків через підкачку), low1_raw (1% low з одиночних кадрів, як до
    0.96.1), med_ft, p95_ft, std_ft, events (помічені ривки), events_mem (з них через підкачку — не враховуються),
    stutters_min (оцінка ривків за хвилину: короткі × 250 мс / медіана кадру, зависання — як є), chunks
    (ті самі метрики по відрізках SMOOTH_CHUNK_N вибірок — для вироку «стабільно нерівно»)."""
    rows = []
    for f in frames or []:
        if isinstance(f, (tuple, list)):
            ft, mem, rep = float(f[0]), bool(f[1]) if len(f) > 1 else False, bool(f[2]) if len(f) > 2 else False
        else:
            ft, mem, rep = float(f), False, False
        if 0 < ft < 5000:
            rows.append((ft, mem, rep))
    out = {"n": len(rows), "secs": len(rows) * interval_ms / 1000.0, "avg": 0.0, "low1": 0.0, "low1_raw": 0.0,
           "med_ft": 0.0, "p95_ft": 0.0, "std_ft": 0.0, "events": 0, "events_mem": 0, "stutters_min": 0.0,
           "chunks": []}
    if not rows:
        return out
    fts = [r[0] for r in rows]
    med = percentile(fts, 0.5)
    base_ft = 1000.0 / base_fps if base_fps and base_fps > 0 else med
    thr = max(HITCH_RATIO * med, base_ft + HITCH_ADD_MS, HITCH_MIN_MS_MAKO if mako else HITCH_MIN_MS)
    excl = set()
    evs = []                                 # (індекс початку, "short" | "long" | "mem")
    i = 0
    while i < len(rows):
        if not (rows[i][0] > thr or rows[i][2]):
            i += 1
            continue
        j = i
        while j + 1 < len(rows) and (rows[j + 1][0] > thr or rows[j + 1][2]):
            j += 1
        ev = rows[i:j + 1]
        if any(r[1] for r in ev):
            evs.append((i, "mem"))           # підкачка: не «не тягне» — ні в ривки, ні в 1% low
            excl.update(k for k in range(i, j + 1) if rows[k][0] > thr)
        elif any(r[2] or r[0] >= interval_ms for r in ev):
            evs.append((i, "long"))          # зависання ≥ 250 мс видно завжди
        else:
            evs.append((i, "short"))
        i = j + 1

    def part(lo, hi):
        kept = [rows[k][0] for k in range(lo, hi) if k not in excl] or [rows[k][0] for k in range(lo, hi)]
        # посекундний 1% low — без кадрів-ривків (їх рахують ривки): один кадр 300 мс у ковзному середньому дав би
        # «1% low 10» на хвилині рівної гри
        even = [rows[k][0] for k in range(lo, hi) if k not in excl and rows[k][0] <= thr and not rows[k][2]] or kept
        low, raw = _low1(even)
        raw = 1000.0 / percentile(kept, 0.99)
        short = sum(1 for k, t in evs if lo <= k < hi and t == "short")
        long_ = sum(1 for k, t in evs if lo <= k < hi and t == "long")
        secs = (hi - lo) * interval_ms / 1000.0
        # короткий ривок помічаємо з імовірністю ≈ медіана кадру / інтервал (його час видно до наступного)
        est = short * max(1.0, interval_ms / max(med, 1.0)) + long_
        return {"low1": low, "low1_raw": raw, "events": short + long_,
                "stutters_min": est * 60.0 / secs if secs else 0.0, "secs": secs}

    whole = part(0, len(rows))
    kept = [rows[k][0] for k in range(len(rows)) if k not in excl] or fts
    mean = sum(fts) / len(fts)
    out.update(
        avg=1000.0 / mean if mean > 0 else 0.0,
        low1=whole["low1"], low1_raw=whole["low1_raw"],
        med_ft=med, p95_ft=percentile(kept, 0.95),
        std_ft=(sum((x - mean) ** 2 for x in fts) / len(fts)) ** 0.5,
        events=whole["events"], events_mem=sum(1 for _k, t in evs if t == "mem"),
        stutters_min=whole["stutters_min"])
    n = SMOOTH_CHUNK_N
    if len(rows) >= 2 * n:
        out["chunks"] = [part(k, min(k + n, len(rows))) for k in range(0, len(rows) - n + 1, n)]
    return out


def _smooth_bad(st, target, ratio, use_low, low_key):
    low = st.get(low_key) if st.get(low_key) is not None else st.get("low1", 0.0)
    stut, ev = st.get("stutters_min", 0.0), st.get("events", 0)
    low_bad = use_low and float(low or 0.0) < target * ratio
    return low_bad, stut > STUTTER_MAX_MIN and ev >= STUTTER_MIN_EVENTS, low


def smooth_verdict(st, target, strict=False, min_secs=30.0, use_low=True, mako=False):
    """Плавність відносно цілі (FPS гри): None — замало чистої гри, "bad" — 1% low нижче порогу або
    часті ривки (0.96.1: стабільно — щонайменше 2 відрізки по 30 с поспіль), "good" — з запасом, "mid" — на межі
    (рішення не змінюємо: гістерезис; «нерівні» про нього не пишемо).
    strict — MAKO при базі < 40 без VRR: 1% low з одиночних кадрів, поріг 90 % (як у 0.90);
    mako — генерація ×2 при базі ≥ 40 / VRR: посекундний 1% low, поріг 75 %; інакше посекундний, 85 %.
    use_low=False — лише ривки (VRR: без ліміту 1% low з ціллю не порівнюємо)."""
    if not st or (use_low and not target) or st.get("secs", 0) < min_secs:
        return None
    if strict:
        ratio, key = SMOOTH_LOW_RATIO_FG, "low1_raw"
    else:
        ratio, key = (SMOOTH_LOW_RATIO_MAKO if mako else SMOOTH_LOW_RATIO), "low1"
    low_bad, stut_bad, low = _smooth_bad(st, target, ratio, use_low, key)
    if low_bad and not stut_bad:
        ch = st.get("chunks") or []
        if len(ch) >= 2:
            run = best = 0
            for c in ch:
                run = run + 1 if _smooth_bad(c, target, ratio, use_low, key)[0] else 0
                best = max(best, run)
            if best < 2:
                return "mid"                 # 1% low просів лише на одній ділянці (підвантаження, сцена) — не вирок
    if low_bad or stut_bad:                  # ривки: стабільність — щонайменше STUTTER_MIN_EVENTS помічених подій
        return "bad"
    stut, ev = st.get("stutters_min", 0.0), st.get("events", 0)
    low_good = not use_low or float(low or 0.0) >= target * min(0.99, ratio + SMOOTH_GOOD_MARGIN)
    if low_good and (stut <= STUTTER_MAX_MIN / 2 or ev < STUTTER_MIN_EVENTS - 1):
        return "good"
    return "mid"


def smooth_low(st, strict=False):
    """1% low, за яким вирішує smooth_verdict: strict — з одиночних кадрів, інакше посекундний (0.96.1)."""
    if not st:
        return 0.0
    if strict and st.get("low1_raw") is not None:
        return float(st["low1_raw"])
    return float(st.get("low1") or 0.0)


def smooth_text(st):
    """Коротко для журналу / сповіщень: «1% low 27, ривків ~4/хв»."""
    if not st or not st.get("n"):
        return "немає даних плавності"
    return f"середнє {st['avg']:.0f}, 1% low {st['low1']:.0f}, ривків ~{st['stutters_min']:.0f}/хв"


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


def _edid_refresh(d):
    """Частота основного режиму з EDID (перший детальний опис таймінгу): піксельна частота / (рядок × кадр)."""
    if len(d) < 72:
        return None
    b = d[54:72]
    clock = (b[0] | b[1] << 8) * 10000
    if not clock:
        return None
    ha, hb = b[2] | (b[4] & 0xF0) << 4, b[3] | (b[4] & 0x0F) << 8
    va, vb = b[5] | (b[7] & 0xF0) << 4, b[6] | (b[7] & 0x0F) << 8
    total = (ha + hb) * (va + vb)
    if not total:
        return None
    hz = int(round(clock / total))
    return hz if 30 <= hz <= 500 else None


def panel_mode(drm=None):
    """1.0: вбудований екран (eDP): (ширина, висота, Гц) першого (рідного) режиму, Гц з EDID; None — немає eDP.
    Невідомий пристрій до 1.0 отримував 1280×800 — ROG Ally / Legion Go (16:9, 16:10 2560×1600) рендерили б не те."""
    import glob as _g
    drm = drm or DRM
    for d in sorted(_g.glob(os.path.join(drm, "card*-eDP-*"))):
        try:
            with open(os.path.join(d, "modes"), encoding="utf-8") as f:
                first = f.readline().strip()
        except OSError:
            continue
        m = re.match(r"^(\d+)x(\d+)", first)
        if not m:
            continue
        hz = None
        try:
            with open(os.path.join(d, "edid"), "rb") as f:
                hz = _edid_refresh(f.read())
        except OSError:
            pass
        return int(m.group(1)), int(m.group(2)), hz
    return None


def _generic_device(name, drm=None):
    mode = panel_mode(drm)
    w, h = (mode[0], mode[1]) if mode else (1280, 800)
    hz = (mode[2] if mode else None) or 60
    # як до 1.0: 30 / 40 / 60; вищі рівні — лише ті, що ділять частоту панелі (без VRR інакше нерівно)
    tiers = sorted({t for t in (30, 40, 60) if t <= hz} | {t for t in (45, 90, 120) if t <= hz and hz % t == 0})
    return {"id": "generic", "label": f"Невідомий пристрій ({name or '?'})",
            "min_hz": hz, "max_hz": hz, "refresh_control": False,
            "tiers": tiers, "res": [w, h],
            "quality_target": 40, "start_level": 5}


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
    return _generic_device(name)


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


def _bat_cap(settings, game=None):
    """Ліміт від батареї для цілі графіки: своє значення гри (limit_bat), інакше bat_mode → mode."""
    own = game.get(LIMIT_KEYS[False]) if isinstance(game, dict) else None
    if own is not None and limit_valid(own):
        return str(own)
    cap = str(settings.get("bat_mode", "same"))
    return str(settings.get("mode", "auto")) if cap == "same" else cap


def quality_target_why(settings, device, game=None):
    """Пояснення цілі графіки для меню: звідки взялось число. game — запис games.json (свій ліміт гри)."""
    t = str(settings.get("quality_target", "auto"))
    if t != "auto":
        return f"Задано вручну: {t} FPS"
    cap = _bat_cap(settings, game)
    if cap.isdigit():
        txt = f"Ліміт {cap} FPS — це справжні кадри гри (генерація кадрів не враховується)"
        if int(cap) < 30:
            txt += " → піднято до мінімуму 30"
        return txt
    return f"Ліміт без фіксованого числа (VRR/Авто) — типова ціль пристрою {device['quality_target']}"


def quality_target(settings, device, game=None):
    """Під скільки справжніх FPS гри підбирати графіку.
    auto — з ліміту від батареї: ліміт = справжні кадри гри (генерація не враховується, не менше 30);
    для VRR/«Авто» — типове значення пристрою. game — запис games.json (тихий режим вимкнено для гри,
    свій ліміт гри limit_bat — 0.99.5)."""
    t = str(settings.get("quality_target", "auto"))
    if t != "auto":
        return int(t)
    cap = _bat_cap(settings, game)
    if cap.isdigit():
        return max(30, int(cap))          # ліміт — справжні кадри гри, генерацію не враховуємо
    base = device["quality_target"]
    vrr = settings.get("display_vrr", device.get("vrr"))
    if quiet_for(settings, game) != "off" and vrr and not device.get("tv") \
            and int(settings.get("last_fg_mult", 1) or 1) >= 2:
        return FG_MIN_BASE                # тихий режим, «Авто»/VRR з MAKO: база 40 (×2 = 80 на екрані)
    # VRR саме поточного екрана (телевізор без VRR — ні); плагін зберігає це в налаштуваннях
    if vrr:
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


# ------------------------------------------------------------------ 0.96: позначки з терміном
# Єдиний механізм для обмежень, які плагін вивчає сам (частота GPU «лише авто», «не тягне» зі сходинки,
# підозри уроків…): у кожної — час останнього підтвердження (t), кількість підтверджень (n) і номер сесії
# (s), коли її поставили. Повторна перевірка — раз на every сесій або days днів; кожне нове підтвердження
# подовжує інтервал (до ×3), щоб справжнє обмеження не перевірялось без кінця. Старі позначки без часу
# (до 0.96) — «датовані зараз» при першому читанні: термін рахується з моменту оновлення плагіна.
MARK_MAX_MULT = 3


def mark_get(store, name, now=None, sess=0, create=True):
    """Позначка name у store["marks"] (dict) або None. create — створити (датована now), якщо її ще немає."""
    if not isinstance(store, dict):
        return None
    marks = store.get("marks")
    if not isinstance(marks, dict):
        if not create:
            return None
        marks = store["marks"] = {}
    m = marks.get(name)
    if not isinstance(m, dict):
        if not create:
            return None
        import time as _t
        m = marks[name] = {"t": int(now if now is not None else _t.time()), "n": 1, "s": int(sess or 0)}
    return m


def mark_hit(store, name, now=None, sess=0):
    """Нове підтвердження обмеження: n+1, час і сесія — зараз. Повертає позначку."""
    import time as _t
    now = int(now if now is not None else _t.time())
    fresh = not isinstance((store.get("marks") or {}).get(name) if isinstance(store, dict) else None, dict)
    m = mark_get(store, name, now, sess)
    if not fresh:
        m["n"] = int(m.get("n") or 1) + 1
        m["t"], m["s"] = now, int(sess or 0)
    return m


def mark_due(m, sess, now, every, days):
    """Час повторної перевірки: минуло every·k сесій або days·k днів (k — підтвердження, до MARK_MAX_MULT)."""
    if not isinstance(m, dict):
        return False
    k = max(1, min(MARK_MAX_MULT, int(m.get("n") or 1)))
    try:
        if every and int(sess or 0) - int(m.get("s") or 0) >= every * k:
            return True
        return bool(days) and float(now) - float(m.get("t") or now) >= days * k * 86400
    except (TypeError, ValueError):
        return False


def mark_clear(store, name):
    marks = store.get("marks") if isinstance(store, dict) else None
    if isinstance(marks, dict):
        marks.pop(name, None)
        if not marks:
            store.pop("marks", None)


if __name__ == "__main__":
    import sys
    # обгортка: autofps_common.py start_cap <appid> <ext_fg 0|1>
    if len(sys.argv) >= 4 and sys.argv[1] == "start_cap":
        try:
            print(start_cap(sys.argv[2], sys.argv[3] == "1"))
        except Exception:  # noqa: BLE001
            print(0)
