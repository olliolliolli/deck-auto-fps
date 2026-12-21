#!/usr/bin/env python3
"""
AutoFPS autotune — автоматичне налаштування графіки гри (як оптимізація NVIDIA),
але з самонавчанням між запусками.

Запускається обгорткою ПЕРЕД стартом гри (коли гра ще не тримає свої файли):
  python3 autotune.py <appid> <аргументи %command%...>

Цикл:
  1. Визначаємо рушій (Unreal / Unity) за файлами гри.
  2. Знаходимо файл налаштувань, запам'ятовуємо оригінал.
  3. Ставимо «сходинку» якості: 0 = максимум, далі знижуємо те,
     що дає найбільше FPS за найменшу втрату картинки.
  4. Бекенд під час гри міряє p10 FPS і записує в tune.json.
  5. Наступний запуск: не тягне ціль — сходинка нижче; великий запас — вище;
     в межах норми — готово. Зміни без ефекту → припиняємо (CPU-обмеження).
"""
import glob
import json
import os
import time
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
import safe_io as S  # noqa: E402

# ------------------------------------------------------------------ ladders

UE_KEYS = ["sg.ResolutionQuality", "sg.ViewDistanceQuality", "sg.AntiAliasingQuality",
           "sg.ShadowQuality", "sg.GlobalIlluminationQuality", "sg.ReflectionQuality",
           "sg.PostProcessQuality", "sg.TextureQuality", "sg.EffectsQuality",
           "sg.FoliageQuality", "sg.ShadingQuality", "sg.LandscapeQuality", "sg.StreamingQuality"]

# Налаштування поза [ScalabilityGroups], які багато ігор UE тримають у своєму розділі
# GameUserSettings.ini (напр. [LotDKLocalSettings]). Пишемо лише ті, що є у файлі, і не вище
# найбільшого значення, яке там колись стояло (максимум самої гри).
UE_EXTRA_FOLLOW = {"MeshQuality": "ViewDistanceQuality",   # геометрія (LEGO: деталі цеглинок) — як LOD
                   "MaterialQuality": "PostProcessQuality",  # складність шейдерів — рано, але не нижче 1
                   "DistanceFieldAmbientOcclusion": "GlobalIlluminationQuality"}
UE_EXTRA_KEYS = list(UE_EXTRA_FOLLOW) + ["Anisotropy"]
UE_NOT_GRAPHICS = ("upscal", "dlss", "fsr", "xess", "tsr", "audio", "sound", "population",
                   "traffic", "crowd", "physics", "resolution", "preset", "framegen", "sharp")


# Деякі ігри UE тримають графіку у власному розділі текстом, а не числом:
# Stellar Blade — [/Script/SB.SBGameUserSettings] ShadowQuality=SB_GAMEUSERSETTINGS_VERYHIGH.
# Такі значення переводимо в рівні 0–3 (як sg.*), а записуємо назад словами самої гри.
ENUM_RE = re.compile(r"^(?P<pre>[A-Za-z0-9_]*?_)?(?P<lvl>VERYLOW|LOW|MEDIUM|HIGH|VERYHIGH|ULTRA|EPIC|CINEMATIC)$",
                     re.I)
ENUM_LEVEL = {"verylow": 0, "low": 0, "medium": 1, "high": 2, "veryhigh": 3, "ultra": 3, "epic": 3,
              "cinematic": 3}
ENUM_NOT = UE_NOT_GRAPHICS + ("reflex", "latency", "frameinterpolation", "framegeneration", "grain",
                              "fringe", "hdr", "audio", "subtitle", "hud", "aspect", "vsync")


def enum_level(name, value):
    """Рівень 0–3 для текстового значення якості або None (не якість / вимкнено / не графіка)."""
    n = name.lower()
    if any(w in n for w in ENUM_NOT):
        return None
    m = ENUM_RE.match(str(value).strip())
    return ENUM_LEVEL[m.group("lvl").lower()] if m else None


def ue_group(leaf):
    """Стандартна група sg.* для назви налаштування в сейві гри (ShadowQuality, ViewDistance → ViewDistanceQuality,
    GroundQuality → LandscapeQuality) або None. Спільне для запису сейву й стелі UnrealForce (рев'ю-3 №7)."""
    import generic_settings as G
    n = G._norm(leaf)
    if n + "quality" in G.UE_GROUPS:          # ViewDistance → ViewDistanceQuality
        n += "quality"
    if n == "groundquality":                  # DONTNOD: поверхня/ландшафт
        n = "landscapequality"
    return next((g for g in UE_KEYS if g.lower() == f"sg.{n}"), None)


def _confirmed_gone(path):
    """Файлу справді немає (тека на місці й читається, файлу в ній нема) — на відміну від недоступності (карта
    пам'яті вийнята, немає прав): тоді відкат не «повернуто», а «спробую ще» (рев'ю-3 №1, №4)."""
    try:
        os.stat(path)
        return False
    except FileNotFoundError:
        parent = os.path.dirname(str(path))
        try:
            return os.path.basename(str(path)) not in os.listdir(parent)
        except OSError:
            return False
    except OSError:
        return False


def ue_follow(name):
    """За якою стандартною групою sg.* іде нестандартне налаштування (sg.HairQuality тощо)."""
    n = name.lower()
    table = [(("antialias",), "AntiAliasingQuality"),
             (("volumetric", "fog", "cloud", "sky", "atmospher", "lumen", "gi", "illum", "lighting"),
              "GlobalIlluminationQuality"),
             (("ambientocclusion", "occlusion"), "PostProcessQuality"),
             (("reflect", "ssr"), "ReflectionQuality"),
             (("shadow",), "ShadowQuality"),
             (("motionblur", "dof", "depthoffield", "bloom", "postprocess", "lens"), "PostProcessQuality"),
             (("hair", "fx", "effect", "particle", "water", "destruct"), "EffectsQuality"),
             (("foliage", "grass", "vegetation", "tree"), "FoliageQuality"),
             (("view", "distance", "lod", "landscape", "terrain", "mesh", "object", "detail",
               "geometry", "environment"), "ViewDistanceQuality"),
             (("texture", "streaming"), "TextureQuality"),
             (("material",), "PostProcessQuality"),
             (("shading", "shader"), "ShadingQuality")]
    for words, grp in table:
        if any(w in n for w in words):
            return grp
    return "EffectsQuality"


def ue_is_quality(name, value):
    n = name.lower()
    if not n.endswith("quality") or any(w in n for w in UE_NOT_GRAPHICS):
        return False
    return bool(re.fullmatch(r"\s*[0-4]\s*", str(value)))

# Кожна наступна сходинка = попередня + ці зміни.
# Порядок: спершу дорогі для GPU й малопомітні ефекти, роздільна здатність і
# текстури — в останню чергу (16 ГБ спільної пам'яті вистачає на High).
UE_DELTAS = [
    {"ShadowQuality": 2},
    {"PostProcessQuality": 2, "EffectsQuality": 2, "AntiAliasingQuality": 1},
    {"GlobalIlluminationQuality": 2, "ReflectionQuality": 2, "FoliageQuality": 2},
    {"ShadowQuality": 1, "ViewDistanceQuality": 2, "ShadingQuality": 2},
    {"GlobalIlluminationQuality": 1, "ReflectionQuality": 1, "PostProcessQuality": 1},
    {"ResolutionQuality": 85, "EffectsQuality": 1, "FoliageQuality": 1},
    {"ShadowQuality": 0, "ResolutionQuality": 80, "PostProcessQuality": 0},  # тіні не нижче 1 — крок пост-обробки
    {"ResolutionQuality": 75, "GlobalIlluminationQuality": 0, "ReflectionQuality": 0,
     "PostProcessQuality": 0},
    {"ResolutionQuality": 67, "ViewDistanceQuality": 1, "FoliageQuality": 0,
     "EffectsQuality": 0},
    {"ResolutionQuality": 58, "ShadingQuality": 1, "TextureQuality": 2},
    {"ResolutionQuality": 50, "TextureQuality": 1},
]


# Упор у ПРОЦЕСОР: відеокарта недовантажена, тож роздільність і «красиві» ефекти не чіпаємо —
# знижуємо те, що навантажує CPU (кількість об'єктів і викликів відмальовки):
# дальність промальовки/LOD, рослинність, тіні (кожен каскад — ще один прохід усіх об'єктів),
# частинки й фізика ефектів. Порядок — від найбільшого виграшу для CPU до найменш помітного.
UE_CPU_DELTAS = [
    {"ViewDistanceQuality": 2},
    {"FoliageQuality": 2},
    {"ShadowQuality": 2},
    {"EffectsQuality": 2},
    {"ViewDistanceQuality": 1},
    {"FoliageQuality": 1},
    {"ShadowQuality": 1},
    {"EffectsQuality": 1},
    {"ViewDistanceQuality": 0},
    {"FoliageQuality": 0},
    {"ShadowQuality": 0, "EffectsQuality": 0},
]
GPU_BUSY = 90        # % завантаження GPU, вище — упор у відеокарту
GPU_IDLE = 80        # нижче, а FPS не дотягує — упор у процесор


def bottleneck(entry, last, target):
    """Оновити entry["bound"] ("gpu" / "cpu") за останнім заміром (з гістерезисом)."""
    gpu = (last or {}).get("gpu")
    if gpu is None:
        return entry.get("bound")
    short = float(last.get("p10", 0)) < target * 0.97
    prev = entry.get("bound")
    if gpu >= GPU_BUSY:
        new = "gpu"
    elif gpu < GPU_IDLE and short:
        new = "cpu"
    else:
        new = prev
    if prev and new != prev:
        # перемикання драбини стирає історію — лише якщо дві сесії поспіль кажуть те саме
        if entry.get("bound_vote") != new:
            entry["bound_vote"] = new
            new = prev
        else:
            entry.pop("bound_vote", None)
    else:
        entry.pop("bound_vote", None)
    entry["bound"] = new
    entry["gpu_load"] = round(float(gpu))
    return new


# Групи якості UE → конкретні команди рушія (за рівнями 0 низько … 3 епічно, як у стандартній
# таблиці якості UE5, лише ті, що зменшують навантаження). Гра може перекрити sg.* своїм сейвом
# (Ninja Gaiden 2 Black), але не r.* з Engine.ini [SystemSettings] — вони мають вищий пріоритет.
UE_CVARS = {
    "ShadowQuality": {
        "r.Shadow.MaxResolution": ("512", "1024", "2048", "2048"),
        "r.Shadow.MaxCSMResolution": ("512", "1024", "2048", "2048"),
        "r.Shadow.CSM.MaxCascades": ("1", "1", "4", "10"),
        "r.Shadow.DistanceScale": ("0.6", "0.7", "0.85", "1.0"),
        "r.Shadow.RadiusThreshold": ("0.06", "0.05", "0.04", "0.03"),
        "r.Shadow.Virtual.ResolutionLodBiasDirectional": ("2.0", "1.0", "0", "-0.5"),
        "r.Shadow.Virtual.ResolutionLodBiasLocal": ("2.0", "1.0", "0", "0"),
    },
    # Lumen (GI і відбиття) свідомо не чіпаємо: зміна його команд через Engine.ini
    # зупиняла рендер Ninja Gaiden 2 Black (0 FPS) — керує ним лише sg.* гри
    "ReflectionQuality": {
        "r.SSR.Quality": ("0", "1", "2", "3"),
    },
    "PostProcessQuality": {
        "r.DepthOfFieldQuality": ("0", "1", "2", "2"),
        "r.BloomQuality": ("3", "4", "5", "5"),
        "r.AmbientOcclusionLevels": ("0", "1", "2", "3"),
        "r.MotionBlurQuality": ("0", "0", "0", "0"),
        "r.LensFlareQuality": ("0", "0", "2", "2"),
    },
    "EffectsQuality": {
        # туман не важчий за твік UE5 (16 / 64): блок графіки тепер у всіх іграх Unreal і стоїть поруч із твіком
        "r.VolumetricFog.GridPixelSize": ("16", "16", "16", "8"),
        "r.VolumetricFog.GridSizeZ": ("64", "64", "64", "128"),
        "r.RefractionQuality": ("0", "0", "2", "2"),
        "r.TranslucencyVolumeBlur": ("0", "0", "1", "1"),
    },
    "FoliageQuality": {
        "foliage.DensityScale": ("0.4", "0.6", "0.8", "1.0"),
        "grass.DensityScale": ("0.4", "0.6", "0.8", "1.0"),
    },
    "ViewDistanceQuality": {
        "r.ViewDistanceScale": ("0.5", "0.7", "0.85", "1.0"),
    },
}


def ue_cvars(values):
    """sg.* сходинки → {r.*: значення} для Engine.ini [SystemSettings]. Рівень ≥ 3 (епічно/кіно) не пишемо:
    наші значення «3» (напр. 10 каскадів тіней) бувають важчі за власний Epic гри — там лишається гра (0.92)."""
    out = {}
    for grp, cvars in UE_CVARS.items():
        v = values.get(f"sg.{grp}")
        if v is None:
            continue
        try:
            lvl = max(0, min(3, int(float(v))))
        except ValueError:
            continue
        if lvl >= 3:
            continue
        if grp == "ShadowQuality":
            lvl = max(1, lvl)
        for k, vals in cvars.items():
            out[k] = vals[lvl]
    return out


FORCE_BEGIN = "; >>> AutoFPS graphics (game keeps its settings elsewhere) >>>"
FORCE_END = "; <<< AutoFPS graphics <<<"


def force_block(values, rules=None):
    """Рядки блоку примусової графіки для Engine.ini [SystemSettings] або None (нема що задавати):
    групи sg.* і їхні конкретні команди r.* (гра може перекрити sg.* своїм сейвом, але не r.* з SystemSettings).
    Роздільністю керують гра й апскейлер (NG2B: sg.ResolutionQuality=0 — DLSS/FSR) — її не задаємо.
    Правила рушія: ue5-lumen-deny (r.Lumen* через Engine.ini зупиняли рендер NG2B), кеш PSO тощо."""
    sg = {k: v for k, v in values.items() if k.startswith("sg.") and k in UE_KEYS and k != "sg.ResolutionQuality"}
    if not sg:
        return None
    cv = ue_cvars(sg)
    if rules is not None:
        sg = {k: v for k, v in sg.items() if rules.cvar_ok(k, force=True)}
        cv = {k: v for k, v in cv.items() if rules.cvar_ok(k, force=True)}
    return [FORCE_BEGIN + "\n"] + [f"{k}={v}\n" for k, v in sg.items()] + \
        [f"{k}={v}\n" for k, v in cv.items()] + [FORCE_END + "\n"]


def read_force_block(path, strict=False):
    """{ключ: значення} з нашого блоку в Engine.ini (перевірка запису) — порожньо, якщо блоку немає.
    1.0.2 (рев'ю-2 №11): читання як і запис (S.read_lines) — Engine.ini в UTF-16 теж; strict — файл не прочитався
    → виняток (для відкату: непрочитаний файл не вважаємо чистим)."""
    out, on = {}, False
    lines = []
    if os.path.isfile(path):
        try:
            lines = S.read_lines(path)[0]
        except OSError:
            if strict:
                raise
    for line in lines:
        st = line.strip()
        if st == FORCE_BEGIN:
            on = True
        elif st == FORCE_END:
            on = False
        elif on and "=" in st and not st.startswith((";", "#")):
            k, v = st.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def write_force_block(path, block):
    """Наш блок у Engine.ini (block=None — прибрати). Блоки твіку UE5 і «чистої картинки» та рядки гри не
    чіпаємо. З блоком файл «лише для читання» (NG2B видаляла/переписувала Engine.ini); без блоку — з правом
    запису. Engine.ini, який створили ми і в якому після прибирання лишився порожній [SystemSettings], —
    видаляємо. Повертає True, якщо файл змінено.
    1.0.2: маркери нашого блоку непарні (гра / хмара Steam переписала частину файлу) — C.BlockDamaged, файл не
    змінюється (без кінцевого маркера прибирання відкинуло б усі рядки гравця нижче)."""
    lines, fmt = [], None
    exists = os.path.isfile(path)
    if exists:
        lines, fmt = S.read_lines(path)
    try:
        C.check_block(lines, FORCE_BEGIN, FORCE_END, path)
    except C.BlockDamaged as e:
        print(f"увага: {e}")
        raise
    out, skip = [], False
    for ln in lines:
        st = ln.strip()
        if st == FORCE_BEGIN:
            skip = True
            continue
        if skip and st == FORCE_END:
            skip = False
            continue
        if not skip:
            out.append(ln)
    if block:
        sec = next((i for i, ln in enumerate(out) if ln.strip().lower() == "[systemsettings]"), None)
        if sec is None:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out += ["[SystemSettings]\n"] + list(block)
        else:
            out[sec + 1:sec + 1] = list(block)
    if out == lines:
        if block and exists:
            C.lock_files([path])              # 1.0.2: блок той самий — «лише читання» лишається (на старті підбору
        return False                          # перелік entry["locked"], де є й Engine.ini, розблоковано)
    if exists:
        C.unlock_files([path])                # Engine.ini тримаємо «лише для читання»
        if not any(ln.strip() == FORCE_BEGIN for ln in lines):
            backup_once(path)                 # копія файлу гри — лише без нашого блоку
    if not block and exists and not os.path.exists(path + BAK) \
            and all(not ln.strip() or ln.strip().lower() == "[systemsettings]" for ln in out):
        os.remove(path)                       # файл створили ми — після прибирання блоку в ньому нічого немає
        return True
    os.makedirs(os.path.dirname(path), exist_ok=True)   # UE читає Saved/Config/Windows/Engine.ini, навіть якщо гра його не створювала
    S.write_lines(path, out, fmt)
    if block:
        C.lock_files([path])
    return True


def force_locked_engine_ini(adapter, cfg):
    """Engine.ini, який write_force_block лишив «лише читання» (у ньому наш блок графіки), або None (1.0.2)."""
    eng = getattr(adapter, "engine", "")
    if not cfg or eng not in ("unreal", "unreal_force"):
        return None
    path = cfg if eng == "unreal_force" else os.path.join(os.path.dirname(cfg), "Engine.ini")
    try:
        if os.path.isfile(path) and not (os.stat(path).st_mode & 0o200) and read_force_block(path):
            return path
    except OSError:
        pass
    return None


def ue_ladder(lowres=None, bound=None):
    """lowres=67 — та сама сходинка якості, але роздільність рендеру зафіксовано (≈HD)."""
    cur = {k.split(".", 1)[1]: 3 for k in UE_KEYS}
    cur["ResolutionQuality"] = lowres or 100
    if bound == "cpu":
        cur["AntiAliasingQuality"] = 2
        ladder = [dict(cur)]
        for d in UE_CPU_DELTAS:
            cur.update(d)
            cur["ShadowQuality"] = max(1, cur["ShadowQuality"])
            cur["LandscapeQuality"] = cur["ViewDistanceQuality"]
            ladder.append(dict(cur))
        return [{f"sg.{k}": str(v) for k, v in step.items()} for step in ladder]
    # Згладжування на портативному екрані: «Епічно» в UE5 (TSR) дуже дороге й майже непомітне,
    # а з апскейлером (FSR / DLSS через OptiScaler) його й так замінює апскейлер. Максимум —
    # «Високо», з другої сходинки — «Середньо» (TSR нижче вже дає мерехтіння).
    cur["AntiAliasingQuality"] = 2
    ladder = [dict(cur)]
    for d in UE_DELTAS:
        cur.update({k: v for k, v in d.items() if not (lowres and k == "ResolutionQuality")})
        cur["ShadowQuality"] = max(1, cur["ShadowQuality"])   # тіні 0 — «драбинка» на персонажі
        cur["LandscapeQuality"] = cur["ViewDistanceQuality"]
        ladder.append(dict(cur))
    return [{f"sg.{k}": str(v) for k, v in step.items()} for step in ladder]


# ---- Роздільність заради графіки: для екранів 1080p+ (Legion Go S 1920×1200) можна рендерити
# у ≈HD (1280×800) і натомість тримати вищі налаштування. Вирішує замір, а не здогадка.
LOWRES_HEIGHT = 800
LOWRES_MIN_GAIN = 3      # мінімум на скільки сходинок якості має стати краще, щоб варто було


def lowres_scale(device):
    """Масштаб (%) рендеру ≈HD для цього екрана або None, якщо екран і так ≤ 1080p."""
    h = int((device or {}).get("res", [0, 0])[1])
    if h < 1080:
        return None
    return int(round(LOWRES_HEIGHT * 100.0 / h))


RES_SCALES = [100, 85, 75, 67, 58, 50]


def unity_ladder(q0, lowres=None, bound=None):
    """Чергуємо: рівень якості Unity ↓, роздільна здатність ↓.
    lowres — роздільність зафіксовано на ≈HD, знижується лише рівень якості.
    bound="cpu" — упор у процесор: роздільність не чіпаємо (GPU вільна), лише рівень якості
    (у Unity він задає дальність тіней, LOD bias, кількість частинок — процесорне навантаження)."""
    if bound == "cpu" and q0 is not None:
        return [{"quality": q, "scale": lowres or RES_SCALES[0]} for q in range(q0, -1, -1)]
    if lowres:
        if q0 is None:
            return [{"quality": None, "scale": lowres}]
        return [{"quality": q, "scale": lowres} for q in range(q0, -1, -1)]
    q = q0 if q0 is not None else None
    si = 0
    ladder = [{"quality": q, "scale": RES_SCALES[0]}]
    turn_quality = True
    while True:
        if turn_quality and q is not None and q > 0:
            q -= 1
        elif si < len(RES_SCALES) - 1:
            si += 1
        elif q is not None and q > 0:
            q -= 1
        else:
            break
        turn_quality = not turn_quality
        ladder.append({"quality": q, "scale": RES_SCALES[si]})
    return ladder


# ------------------------------------------------------------------ ini utils

def patch_ini(lines, changes, sectioned=True):
    """changes: {section: {key: value}}. Зберігає коментарі й порядок."""
    if not sectioned:
        changes = {None: changes}
    out, section, seen = [], None, set()

    def flush(sec):
        for k, v in changes.get(sec, {}).items():
            if (sec, k) not in seen:
                out.append(f"{k}={v}\n")
                seen.add((sec, k))

    for line in lines:
        s = line.strip()
        if sectioned and s.startswith("[") and s.endswith("]"):
            # нові ключі — перед порожніми рядками, що відділяють секції
            tail = []
            while out and not out[-1].strip():
                tail.insert(0, out.pop())
            flush(section)
            out.extend(tail)
            section = s[1:-1]
            out.append(line)
            continue
        if "=" in s and not s.startswith((";", "#")):
            key = s.split("=", 1)[0].strip()
            if key in changes.get(section, {}):
                out.append(f"{key}={changes[section][key]}\n")
                seen.add((section, key))
                continue
        out.append(line)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    flush(section)
    for sec, kv in changes.items():
        if sec is not None and any((sec, k) not in seen for k in kv):
            out.append(f"\n[{sec}]\n")
            flush(sec)
    return out


def read_ini_section(path, section):
    vals, cur = {}, None
    for line in C.read_text(path).splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1]
        elif cur == section and "=" in s and not s.startswith((";", "#")):
            k, v = s.split("=", 1)
            vals[k.strip()] = v.strip()
    return vals


def _drop_lines(path, pred):
    lines, fmt = S.read_lines(path)
    keep = [line for line in lines if not pred(line.strip())]
    if keep != lines:
        S.write_lines(path, keep, fmt)


_LMH = {"OFF": -1, "LOW": 0, "MEDIUM": 1, "HIGH": 2, "ULTRA": 3}


def _level_num(x):
    """Значення налаштування як число: «3», «-1» або LOW/MEDIUM/HIGH (Swarm) — інакше None."""
    s = str(x).strip()
    try:
        return int(s)
    except ValueError:
        return _LMH.get(s.upper())


def write_mismatch(wanted, current):
    """Чи не збереглась більшість записаних значень (дрібні розбіжності формату не рахуються)."""
    keys = [k for k in wanted if k in current]
    if not keys:
        return bool(wanted)
    bad = sum(1 for k in keys if changed_by_user({k: wanted[k]}, {k: current[k]}))
    return bad * 2 > len(keys)


def changed_by_user(applied, current):
    """Чи змінено значення, які ми записали минулого разу (у меню гри)."""
    for k, v in applied.items():
        if k in current:
            try:
                if abs(float(current[k]) - float(v)) > 0.01:
                    return True
            except (TypeError, ValueError):
                if str(current[k]) != str(v):
                    return True
    return False


def user_changed_key(applied, k, v):
    """Значення k у файлі — рішення гравця (не те, що ми записали минулого разу). Нашого запису ключа немає —
    теж гравець (1.0.2: лише такі зниження стають новою стелею)."""
    if not applied or k not in applied:
        return True
    return changed_by_user({k: applied[k]}, {k: v})


def user_ceiling_levels(entry, current, applied):
    """Стеля з меню гри для ceiling_from_user (RE Engine): кожне значення гравця вище за стелю — нова стеля;
    1.0.2 (рев'ю №5) — і нижче (лише змінене гравцем, не наше записане). Повертає (підвищені, знижені)."""
    raised, lowered = [], []
    for k, v in current.items():
        a, b = _level_num(v), _level_num(entry["original"].get(k, "-1"))
        if a is None or b is None or a == b:
            continue
        if a < b and not user_changed_key(applied, k, v):
            continue                             # наше ж записане значення — не рішення гравця
        keep_restore_original(entry)
        entry["original"][k] = v
        (raised if a > b else lowered).append(k)
    return raised, lowered


def user_ceiling_rules(entry, current, applied, rules):
    """Те саме для правила never-above-user (ключі never_raise): вище за стелю — нова стеля, нижче (змінене
    гравцем) — теж (1.0.2). Повертає (підвищені, знижені)."""
    raised, lowered = [], []
    for k, v in current.items():
        o = entry["original"].get(k)
        if o is None or not rules._never_raise(k):
            continue
        if _rule_higher(v, o):
            raised.append(k)
        elif _rule_higher(o, v) and user_changed_key(applied, k, v):
            lowered.append(k)
        else:
            continue
        keep_restore_original(entry)
        entry["original"][k] = v
    return raised, lowered


def keep_restore_original(entry):
    """Перед зміною стелі (entry["original"]) — зберегти незмінний оригінал для відкату (1.0.2, разово)."""
    if "restore_original" not in entry:
        src = entry.get("pre_preset") or entry.get("original") or {}
        entry["restore_original"] = json.loads(json.dumps(src))


BAK = ".autofps.bak"


class RestoreIncomplete(RuntimeError):
    """1.0.2: оригінал повернуто не в усі файли (Engine.ini, сейв налаштувань, накладки). files — невідновлені:
    їхні резервні копії не видаляємо, restore_pending лишається."""

    def __init__(self, files):
        self.files = [str(p) for p in files or []]
        super().__init__("не повернуто: " + ", ".join(os.path.basename(p) or p for p in self.files))


def restore_source(entry):
    """Що повертати («Повернути оригінал», безпечний режим): незмінний оригінал гравця (restore_original, 1.0.2) —
    окремо від стелі підбору entry["original"], яку гравець міняє в меню гри; для старих записів — як до 1.0.2."""
    return entry.get("restore_original") or entry.get("pre_preset") or entry.get("original") or {}


def backups_file():
    """Список наших резервних копій (*.autofps.bak) — щоб прибрати їх після повернення оригіналу."""
    return os.path.join(C.CFG_DIR, "backups.json")


def backup_once(path):
    """Копія файлу гри до першого нашого запису (резерв, якщо повернути значення не вдасться)."""
    bak = path + BAK
    if os.path.isfile(path) and not os.path.exists(bak):
        with open(path, "rb") as src:
            S.atomic_write(bak, src.read(), respect_ro=False)
        try:
            known = C.load_json(backups_file(), [])
            known = known if isinstance(known, list) else []
            if bak not in known:
                C.save_json(backups_file(), known + [bak])
        except Exception:  # noqa: BLE001 — список лише для прибирання
            pass


def drop_backups(paths):
    """Прибрати наші резервні копії файлів paths (оригінал уже повернуто). Повертає кількість."""
    n, gone = 0, set()
    for p in paths or []:
        bak = p if p.endswith(BAK) else p + BAK
        try:
            os.remove(bak)
            n += 1
            gone.add(bak)
        except FileNotFoundError:
            gone.add(bak)
        except OSError:
            pass
    if gone:
        try:
            known = C.load_json(backups_file(), [])
            if isinstance(known, list) and any(b in gone for b in known):
                C.save_json(backups_file(), [b for b in known if b not in gone])
        except Exception:  # noqa: BLE001
            pass
    return n


# ------------------------------------------------------------------ adapters

def user_root(compat):
    return os.path.join(compat, "pfx", "drive_c", "users", "steamuser")


class UnrealAdapter:
    engine = "unreal"
    SECTION = "ScalabilityGroups"

    def __init__(self, install, compat, device):
        self.install, self.compat, self.device = install, compat, device

    @staticmethod
    def detect(install):
        pats = ["*/Binaries/Win64/*Shipping*.exe", "*/Binaries/WinGDK/*Shipping*.exe",
                "Engine/Binaries/ThirdParty"]
        return any(glob.glob(os.path.join(install, p)) for p in pats)

    def projects(self):
        names = set()
        for exe in glob.glob(os.path.join(self.install, "*/Binaries/Win*/*Shipping*.exe")):
            names.add(os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(exe)))))
            names.add(os.path.basename(exe).split("-")[0])
        names.discard("Engine")
        return names

    def locate(self):
        root = user_root(self.compat)
        pats = ["AppData/Local/*/Saved/Config/*/GameUserSettings.ini",
                "Documents/My Games/*/Saved/Config/*/GameUserSettings.ini",
                "Documents/My Games/*/*/Saved/Config/*/GameUserSettings.ini",
                "Saved Games/*/Saved/Config/*/GameUserSettings.ini"]
        cands = []
        for p in pats:
            cands += glob.glob(os.path.join(root, p))
        cands = [c for c in cands if "/Engine/" not in c]
        if not cands:
            return None
        names = self.projects()
        named = [c for c in cands if any(f"/{n}/" in c for n in names)]
        pool = named or cands
        self.cfg = max(pool, key=os.path.getmtime)
        return self.cfg

    def _extra_where(self, cfg):
        """{ключ: розділ} для додаткових налаштувань якості, знайдених у файлі."""
        where, cur = {}, None
        for line in C.read_text(cfg).splitlines():
            st = line.strip()
            if st.startswith("[") and st.endswith("]"):
                cur = st[1:-1]
            elif cur and cur != self.SECTION and "=" in st and not st.startswith((";", "#")):
                k, v = (x.strip() for x in st.split("=", 1))
                if k not in where and (k in UE_EXTRA_KEYS or ue_is_quality(k, v)
                                       or enum_level(k, v) is not None) \
                        and not cur.startswith("/Script/Engine."):
                    where[k] = cur
        return where

    def read(self, cfg):
        vals = read_ini_section(cfg, self.SECTION)
        out = {k: vals[k] for k in UE_KEYS if k in vals}
        for k, v in vals.items():            # нестандартні групи гри (sg.HairQuality, …)
            if k.startswith("sg.") and k not in out and ue_is_quality(k[3:], v):
                out[k] = v
        self.enum_words = getattr(self, "enum_words", {})
        for k, sec in self._extra_where(cfg).items():
            v = read_ini_section(cfg, sec).get(k)
            if v is None:
                continue
            lvl = enum_level(k, v)
            if lvl is not None:
                m = ENUM_RE.match(v.strip())
                words = self.enum_words.setdefault(k, {"pre": m.group("pre") or "", "top": "VERYHIGH"})
                if lvl == 3:
                    words["top"] = m.group("lvl").upper()
                v = str(lvl)
            out[f"x.{k}"] = v
        return out

    def _enum_text(self, key, value):
        """Число 0–3 → слово гри для текстового налаштування (інакше як є)."""
        w = getattr(self, "enum_words", {}).get(key)
        if not w:
            return value
        n = max(0, min(3, int(float(value))))
        return w["pre"] + ("LOW", "MEDIUM", "HIGH", w["top"])[n]

    def ladder(self, original, lowres=None):
        steps = ue_ladder(lowres, getattr(self, "bound", None))
        # роздільність рендеру гри (власний TSR/FSR гри ставить sg.ResolutionQuality, напр. 40%) —
        # ніколи не вища за ту, що стояла в грі: 40% → 100% дало б у 6 разів більше пікселів
        try:
            rq_cap = int(float((original or {}).get("sg.ResolutionQuality", 100)))
        except ValueError:
            rq_cap = 100
        if 25 <= rq_cap < 100:
            for st in steps:
                st["sg.ResolutionQuality"] = str(min(int(st["sg.ResolutionQuality"]), rq_cap))
        handheld = (self.device or {}).get("id") in HANDHELDS
        extra_max = getattr(self, "extra_max", {}) or {}
        cur = self.read(self.cfg) if getattr(self, "cfg", None) else {}
        extras = [k for k in cur if k.startswith("x.") or (k.startswith("sg.") and k not in UE_KEYS)]
        n = len(steps)
        for i, st in enumerate(steps):
            if handheld:
                st["sg.TextureQuality"] = str(min(int(st["sg.TextureQuality"]), UE_HANDHELD_TEXTURE_MAX))
            st["sg.StreamingQuality"] = st["sg.TextureQuality"]
            try:   # стрімінг — не вищий за той, що стояв у грі
                st["sg.StreamingQuality"] = str(min(int(st["sg.StreamingQuality"]),
                                                    int(float((original or {}).get("sg.StreamingQuality", 3)))))
            except ValueError:
                pass
            for k in extras:
                name = k.split(".", 1)[1]
                cap = int(extra_max.get(k, extra_max.get(name, 3)))
                if name == "Anisotropy":
                    want = 16 if i <= n * 0.3 else 8 if i <= n * 0.65 else 4
                else:
                    want = int(st[f"sg.{UE_EXTRA_FOLLOW.get(name) or ue_follow(name)}"])
                    if "material" in name.lower():
                        want = max(1, want)        # «низькі» матеріали — пласка картинка
                st[k] = str(int(min(want, cap)))
        return steps

    def rank(self, values, ladder):
        """Наскільки знижено налаштування (без роздільності): номер сходинки."""
        return ladder.index(values) if values in ladder else 0

    def res_scale(self, values):
        try:
            return int(float(values.get("sg.ResolutionQuality", 100)))
        except ValueError:
            return 100

    FORCE_BEGIN = FORCE_BEGIN
    FORCE_END = FORCE_END

    # 0.99.11 (рішення користувача): Engine.ini [SystemSettings] має пріоритет над налаштуваннями гри, тож блок
    # примусової графіки — основний шлях для ВСІХ ігор Unreal (GameUserSettings.ini, якщо є, пишемо як і раніше)
    force_default = True

    def _force_engine_ini(self, cfg, values):
        """Задаємо sg.* + r.* в Engine.ini [SystemSettings] поруч з файлом графіки (пріоритет SystemSettingsIni
        вищий за GameSetting і сейв гри). Оригінал гри (values == original), повернення (force_ok=False) —
        блок прибираємо."""
        path = os.path.join(os.path.dirname(cfg), "Engine.ini")
        entry = getattr(self, "entry", None) or {}
        restoring = values == entry.get("original")
        on = (entry.get("force_ini") or getattr(self, "force_default", False)) and not restoring \
            and getattr(self, "force_ok", True)
        block = force_block(values, getattr(self, "rules", None)) if on else None
        if block:
            mark_active(getattr(self, "appid", "") or "", "force_ini", 1)
        write_force_block(path, block or None)

    SAV_TAG, OVERLAY_TAG = "сейв налаштувань", "накладки налаштувань"   # у restore_left — коли шлях невідомий

    def _restore_wants(self, path, tag=None):
        """Під час повторного відкату (restore_left, рев'ю-2 №3) — лише невідновлені минулого разу файли;
        уже повернуті (гравець міг відтоді змінити графіку в меню) не перезаписуємо."""
        only = getattr(self, "_restore_only", None)
        return not only or _pkey(path) in only or (tag is not None and tag in only)

    def write(self, cfg, values):
        restore = values is getattr(self, "_original", None)
        if not restore or self._restore_wants(cfg):
            backup_once(cfg)
            lines, fmt = S.read_lines(cfg)
            changes = {self.SECTION: {k: v for k, v in values.items() if not k.startswith("x.")}}
            where = self._extra_where(cfg)
            if not getattr(self, "enum_words", None):
                self.read(cfg)                     # слова гри для текстових рівнів
            for k, v in values.items():
                if k.startswith("x.") and k[2:] in where:
                    changes.setdefault(where[k[2:]], {})[k[2:]] = self._enum_text(k[2:], v)
            new = patch_ini(lines, changes)
            S.write_lines(cfg, new, fmt)
        # 1.0.2: під час повернення оригіналу (restore) збій будь-якого з додаткових файлів — не «успіх»:
        # RestoreIncomplete з переліком невідновлених файлів (їхні резервні копії лишаються, restore_pending теж)
        failed = []
        eng = os.path.join(os.path.dirname(cfg), "Engine.ini")
        if not restore or self._restore_wants(eng):
            try:
                self._force_engine_ini(cfg, values)
            except Exception as e:  # noqa: BLE001
                print(f"engine.ini force: {e!r}")
                failed.append(eng)
        self._sav_path = None
        try:
            self._sync_sav(cfg, values)
        except Exception as e:  # noqa: BLE001 — сейв лише доповнення до ini
            print(f"sav sync: {e!r}")
            failed.append(self._sav_path or self.SAV_TAG)
        failed += self._sync_overlays(cfg, values)
        if failed and values is getattr(self, "_original", None):
            raise RestoreIncomplete(failed)

    # --- «накладки»: власні ini гри з [ScalabilityGroups] поза Saved/Config, які гра читає ПІСЛЯ
    # GameUserSettings.ini і перекриває ними наші значення (Hellraiser: Revival —
    # AppData/Local/Hellraiser/LocalPerformanceConfig.ini, «overlay applied 46 keys»)
    @staticmethod
    def sg_section(path):
        """Розділ ini, де лежать групи якості (sg.*, ≥3) — [ScalabilityGroups] або будь-який інший."""
        cnt, cur = {}, ""
        for line in C.read_text(path).splitlines():
            st = line.strip()
            if st.startswith("[") and st.endswith("]"):
                cur = st[1:-1]
            elif st.lower().startswith("sg.") and "=" in st:
                cnt[cur] = cnt.get(cur, 0) + 1
        if cnt.get("ScalabilityGroups", 0) >= 3:
            return "ScalabilityGroups"
        best = max(cnt.items(), key=lambda kv: kv[1], default=(None, 0))
        return best[0] if best[1] >= 3 else None

    def overlays(self, cfg):
        if "/Saved/" not in cfg:
            return []
        root = cfg.split("/Saved/")[0]
        cands = set(glob.glob(os.path.join(root, "*.ini")) + glob.glob(os.path.join(root, "*", "*.ini")))
        cands |= set(glob.glob(os.path.join(root, "Saved", "*.ini")))
        # той самий файл для інших платформ (Windows / WindowsNoEditor / WinGDK) — гра читає «свій»
        cands |= set(glob.glob(os.path.join(root, "Saved", "Config", "*", "GameUserSettings.ini")))
        cands |= {p for p in (getattr(self, "entry", None) or {}).get("settings_sources", [])
                  if p.lower().endswith(".ini")}
        out = []
        for p in sorted(cands):
            if os.path.abspath(p) == os.path.abspath(cfg) or not os.path.isfile(p):
                continue
            if os.path.basename(p).lower() in ("engine.ini", "input.ini", "scalability.ini"):
                continue
            if self.sg_section(p) is not None:
                out.append(p)
        return out

    def _sync_overlays(self, cfg, values):
        """Накладки — кожна окремо; повертає список тих, які записати не вдалося (1.0.2: для строгого відкату)."""
        entry = getattr(self, "entry", None)
        origs = entry.setdefault("overlay_original", {}) if entry is not None else {}
        restore = values is getattr(self, "_original", None)
        if restore:
            # 1.0.2 (рев'ю-2 №2): відкат — за переліком змінених нами накладок (overlay_original), а не за повторним
            # пошуком: накладка, яка перестала визначатися (не читається, гра змінила формат), — не «повернута»
            paths = [p for p in origs if self._restore_wants(p, self.OVERLAY_TAG)]
        else:
            try:
                paths = self.overlays(cfg)
            except Exception as e:  # noqa: BLE001
                print(f"overlay sync: {e!r}")
                return [p for p in origs if os.path.isfile(p)] or [self.OVERLAY_TAG]
        failed = []
        for p in paths:
            try:
                if restore:
                    if _confirmed_gone(p):
                        continue                 # накладку видалено — повертати нікуди (рев'ю-3 №4)
                    S.read_lines(p)              # не читається / тека недоступна — виняток (не «повернуто»)
                sec = self.sg_section(p) or self.SECTION
                cur = read_ini_section(p, sec)
                orig = origs.setdefault(p, {k: v for k, v in cur.items() if k.startswith("sg.")})
                src = orig if restore else values
                want = {k: str(src[k]) for k in cur if k.startswith("sg.") and k in src}
                if not restore and "sg.ResolutionQuality" in want and "sg.ResolutionQuality" in orig:
                    try:   # роздільність — не вища за ту, що стояла в накладці
                        want["sg.ResolutionQuality"] = str(min(int(float(want["sg.ResolutionQuality"])),
                                                               int(float(orig["sg.ResolutionQuality"]))))
                    except ValueError:
                        pass
                changed = {k: v for k, v in want.items() if str(cur.get(k)) != v}
                if not changed:
                    continue
                backup_once(p)
                lines, fmt = S.read_lines(p)
                S.write_lines(p, patch_ini(lines, {sec: changed}), fmt)
                print(f"накладка {os.path.basename(p)}: {len(changed)} значень")
            except Exception as e:  # noqa: BLE001
                print(f"overlay sync {os.path.basename(p)}: {e!r}")
                failed.append(p)
        return failed

    # --- графіка в сейві (Saved/SaveGames/*.sav, GVAS): Oblivion Remastered та інші
    def settings_sav(self, cfg):
        """Сейв налаштувань гри з групами якості Unreal (≥ 3) або None."""
        import generic_settings as G
        root = cfg.split("/Saved/")[0] + "/Saved" if "/Saved/" in cfg else None
        if not root:
            return None
        best = None
        self._sav_errors = []                # кандидати, які не прочиталися (рев'ю-2 №2: відкат — не «успіх»)
        self._sav_cands = []                 # усі придатні кандидати (рев'ю-4 №1: міграція старих записів)
        extra = [p for p in (getattr(self, "entry", None) or {}).get("settings_sources", [])
                 if os.path.isfile(p)]       # знайдені плагіном під час гри (будь-яка назва)
        for p in dict.fromkeys(glob.glob(os.path.join(root, "**", "*.sav"), recursive=True) + extra):   # без дублів
            fn = os.path.basename(p)
            if p not in extra and (not G.NAME_HINT.search(fn) or os.path.getsize(p) > G.SAV_MAX):
                continue
            if not G.sav_allowed(p, getattr(self, "appid", None)):
                continue                     # «user / profile / save» — можливий сейв з прогресом (1.0)
            try:
                fmt = G.GvasFmt(p)
                st = G.GenericAdapter._settings_of(fmt)
            except Exception:  # noqa: BLE001
                self._sav_errors.append(p)
                continue
            n = sum(1 for k in st if G._norm(G.leaf_name(k)) in G.UE_GROUPS
                    or G._norm(G.leaf_name(k)) + "quality" in G.UE_GROUPS)
            if n >= 3:
                self._sav_cands.append(p)
            if n >= 3 and (best is None or n > best[0]):
                best = (n, p)
        return best[1] if best else None

    def _sav_plan(self, st, cur, values, orig, seen, restore):
        """Значення сейву для values (restore — оригінал orig). orig / seen доповнюються поточними значеннями."""
        import generic_settings as G
        out = {}
        for k, (sc, _tier, known) in st.items():
            v = G._core(cur[k])
            orig.setdefault(k, cur[k])
            if v in sc and (seen.get(k) not in sc or sc.index(v) > sc.index(seen[k])):
                seen[k] = v
            leaf = G.leaf_name(k)
            if restore and k in orig:
                out[k] = orig[k]
                continue
            grp = ue_group(leaf)
            if grp is None:
                grp = f"sg.{ue_follow(leaf)}"
            try:
                base = int(float(values.get(grp, 3)))
            except ValueError:
                continue
            idx = int(round(base / 3.0 * (len(sc) - 1)))
            pref = G.is_rt(leaf) or any(w in G._name(leaf) for w in G.PREFERENCE)
            if pref or not known:          # не вище за бачене (трасування, розмиття — ніколи)
                top = max([sc.index(x) for x in (v, seen.get(k)) if x in sc] or [0])
                idx = min(idx, top)
            out[k] = G._cased(sc[max(0, min(len(sc) - 1, idx))], cur[k])
        return out

    def _sync_sav(self, cfg, values):
        import generic_settings as G
        entry = getattr(self, "entry", None)
        rest = values is getattr(self, "_original", None)
        sav = None
        kpath = str((entry or {}).get("sav_path") or "")
        if rest:
            # 1.0.2 (рев'ю-2 №2, №3; рев'ю-3 №1): відкат — ЛИШЕ сейв, який ми змінили (точний шлях у tune.json /
            # restore_left), без повторного пошуку: інший сейв не отримає чужий оригінал. Відомий сейв недоступний —
            # виняток (лишається в restore_left); видалений (тека на місці, файлу немає) — повертати нікуди
            mine = list(dict.fromkeys(str(p) for p in [kpath] + list((entry or {}).get("restore_left") or [])
                                      if p and str(p).lower().endswith(".sav")))
            if not any(self._restore_wants(p, self.SAV_TAG) for p in mine or [""]):
                return                       # сейв минулого разу вже повернуто — не чіпаємо
            if mine:
                sav = next((p for p in mine if self._restore_wants(p, self.SAV_TAG)), mine[0])
                self._sav_path = sav
                if not os.path.isfile(sav):
                    if _confirmed_gone(sav):
                        return
                    raise OSError("сейв налаштувань недоступний — оригінал у нього не повернуто")
            elif (entry or {}).get("sav_original"):
                # старий запис без шляху сейву (до 1.0.2, рев'ю-4 №1, рев'ю-5): довести, що знайдений сейв — той
                # самий файл, неможливо, тож чужий оригінал не пишемо НІКУДИ. Відкат не блокуємо (інакше гра навічно
                # без підбору): оригінал лишається в tune.json окремо, графіку в меню гри гравець поверне сам
                entry["sav_original_legacy"] = entry.pop("sav_original")
                entry.pop("sav_max", None)
                print("сейв налаштувань: запис зі старої версії AutoFPS без шляху сейву — який файл той самий, "
                      "напевно не відомо, тож оригінал у сейв не пишу (збережено в tune.json як sav_original_legacy); "
                      "якщо графіка в меню гри нижча, ніж треба, — підніми її там")
                return
            else:
                sav = self.settings_sav(cfg)     # оригіналу сейву немає (сейв не змінювали) — як до 1.0.2
                if not sav:
                    return
        else:
            # підбір: той самий сейв, що й минулого разу (оригінал sav_original — саме його). Рев'ю-4 №2: відомий
            # тимчасово недоступний — цього разу сейв не чіпаємо (шлях і оригінал лишаються); інший — лише коли
            # відомий справді видалено, і тоді з чистим оригіналом
            if kpath and not os.path.isfile(kpath) and not _confirmed_gone(kpath):
                print(f"сейв налаштувань {os.path.basename(kpath)} зараз недоступний — цього разу не чіпаю")
                return
            if kpath and os.path.isfile(kpath):
                sav = kpath
            elif not kpath and (entry or {}).get("sav_original"):
                # старий запис без шляху (рев'ю-4 №1, рев'ю-5): чужий оригінал до знайденого сейву не прив'язуємо
                sav = self.settings_sav(cfg)
                if sav:
                    entry["sav_original_legacy"] = entry.pop("sav_original")   # не губимо, але й не застосовуємо
                    entry.pop("sav_max", None)
                    print("сейв налаштувань: оригінал зі старої версії без шляху сейву — зберіг окремо "
                          "(sav_original_legacy), для цього сейву — новий оригінал")
            else:
                sav = self.settings_sav(cfg)
            if not sav:
                return
            if entry is not None and kpath and sav != kpath:
                entry.pop("sav_original", None)
                entry.pop("sav_max", None)
        self._sav_path = sav
        fmt = G.GvasFmt(sav)
        cur = dict(fmt.items())
        st = G.GenericAdapter._settings_of(fmt)
        if entry is not None and not rest:
            entry["sav_path"] = sav          # точний шлях сейву — для відкату й захисту його резервної копії
        orig = entry.setdefault("sav_original", {}) if entry is not None else {}
        seen = entry.setdefault("sav_max", {}) if entry is not None else {}
        restore = "sg.ResolutionQuality" not in values or values is getattr(self, "_original", None)
        out = self._sav_plan(st, cur, values, orig, seen, restore)
        changed = {k: v for k, v in out.items() if str(cur.get(k)) != str(v)}
        if changed:
            backup_once(sav)
            fmt.write(changed)
            print(f"сейв налаштувань {os.path.basename(sav)}: {len(changed)} значень")

    def restore(self, cfg, original):
        self._original = original
        self.force_ok = False                # оригінал гри — блок примусової графіки в Engine.ini геть
        drop = [k for k in UE_KEYS if k not in original]
        main_too = self._restore_wants(cfg)      # повторний відкат: основний файл уже повернуто — не чіпаємо
        try:
            self.write(cfg, original)
        except RestoreIncomplete:
            if main_too:
                _drop_lines(cfg, lambda s: s.split("=", 1)[0].strip() in drop)   # основний файл — до кінця
            raise
        if main_too:
            _drop_lines(cfg, lambda s: s.split("=", 1)[0].strip() in drop)

    def comparable(self, values):
        return dict(values)

    def describe(self, values):
        lvl = ["низькі", "середні", "високі", "ультра"]

        def q(key):
            try:
                return lvl[max(0, min(3, int(float(values[f"sg.{key}"]))))]
            except (KeyError, ValueError):
                return "?"
        return (f"роздільність {values.get('sg.ResolutionQuality', '?')}%, тіні {q('ShadowQuality')}, "
                f"освітлення {q('GlobalIlluminationQuality')}, ефекти {q('PostProcessQuality')}, "
                f"шейдинг {q('ShadingQuality')}, текстури {q('TextureQuality')}")


class UnrealForceAdapter:
    """Гра на Unreal без GameUserSettings.ini: графіку тримає у власному (часто зашифрованому) сейві —
    Romeo is a Dead Man (SevGame, UE 5.6): Saved Games/…/SevSaveSetting.sav, заголовок RSV2, Steam Cloud.
    Сейв не чіпаємо; графіку задаємо лише блоком команд рушія в AppData/Local/<Проєкт>/Saved/Config/Windows/
    Engine.ini [SystemSettings] (пріоритет вищий за сейв гри; UE читає цей файл, навіть коли гра його не створює).
    Налаштування гравця невідомі — стеля «Високо» (sg 2; Epic = 3 на 780M не ставимо), на портативних — «Середньо»
    (sg 1, 1.0.1), від неї лише вниз."""
    engine = "unreal_force"
    lowres_supported = False
    force_only = True
    CEIL = 2
    CEIL_HANDHELD = 1

    @property
    def NOTE(self):
        # 1.0.2 (рев'ю №7): чесно, що налаштування з меню гри невідомі і з якого рівня стартує AutoFPS
        lvl = "«Середньо»" if (self.device or {}).get("id") in HANDHELDS else "«Високо»"
        if getattr(self, "_player", None):
            return (f"Гра тримає графіку у власному сейві: AutoFPS стартує із {lvl}, але не вище за твої "
                    "налаштування з меню гри, і задає графіку командами рушія в Engine.ini")
        return (f"Гра тримає графіку у власному сейві: налаштування гри невідомі — AutoFPS стартує із {lvl} "
                "і задає графіку командами рушія в Engine.ini")

    def __init__(self, install, compat, device):
        self.install, self.compat, self.device = install, compat, device
        self.appid = ""

    @staticmethod
    def detect(install):
        return False                    # лише запасний шлях для UnrealAdapter без файлу (pick_adapter)

    def locate(self):
        """Saved/Config/Windows/Engine.ini проєкту гри (може ще не існувати) або None: GameUserSettings.ini
        десь є (звичайний UnrealAdapter) чи гра ще жодного разу не запускалась (теки Saved немає)."""
        ue = UnrealAdapter(self.install, self.compat, self.device)
        if ue.locate():
            return None
        local = os.path.join(user_root(self.compat), "AppData", "Local")
        for name in sorted(ue.projects()):
            saved = os.path.join(local, name, "Saved")
            if os.path.isdir(saved):
                self.cfg = os.path.join(saved, "Config", "Windows", "Engine.ini")
                return self.cfg
        return None

    def allowed(self, log=print):
        """(можна, чому): уроки після падінь і правила рушія (античит — Engine.ini лише вручну)."""
        rules = rules_for(self.appid, self.install, self.compat, self, log)
        ok, why, _w = rule_allowed(self.appid, "force_ini", rules)
        return ok, why

    def ceiling(self):
        return self.ladder({})[0]

    def player_levels(self):
        """1.0.2 (рев'ю-2 №12): налаштування гравця, якщо сейв налаштувань гри читається (GVAS у Saved, як у
        UnrealAdapter): {sg.Група: рівень 0–3}. Не читається / зашифрований — {} (тоді стеля «Середньо», як і була)."""
        if getattr(self, "_player", None) is not None:
            return self._player
        self._player = {}
        cfg = getattr(self, "cfg", None)
        if not cfg:
            return self._player
        try:
            import generic_settings as G
            ue = UnrealAdapter(self.install, self.compat, self.device)
            entry = getattr(self, "entry", None) or {}
            ue.appid, ue.entry = getattr(self, "appid", ""), entry
            # пошук кандидата — суворий (≥ 3 групи, назва «налаштувань»); сейв налаштувань, уже відомий плагіну
            # (знайдений під час гри), — і з 1–2 розпізнаними групами (рев'ю-3 №7)
            sav = ue.settings_sav(cfg) or next(
                (p for p in entry.get("settings_sources") or []
                 if str(p).lower().endswith(".sav") and os.path.isfile(p)
                 and G.sav_allowed(p, getattr(self, "appid", None))), None)
            if not sav:
                return self._player
            fmt = G.GvasFmt(sav)
            cur = dict(fmt.items())
            for k, (sc, _tier, _known) in G.GenericAdapter._settings_of(fmt).items():
                grp = ue_group(G.leaf_name(k))
                v = G._core(cur[k])
                if grp is None or v not in sc or len(sc) < 2:
                    continue
                lvl = int(round(sc.index(v) * 3.0 / (len(sc) - 1)))
                self._player[grp] = min(lvl, self._player.get(grp, 3))
        except Exception as e:  # noqa: BLE001 — сейв лише уточнює стелю
            print(f"unreal_force: налаштування гравця не прочитано ({e!r})")
            self._player = {}
        return self._player

    def ladder(self, original, lowres=None):
        steps = []
        player = self.player_levels()
        # 1.0: налаштування гравця з меню невідомі, а блок їх перекриває — на портативних (780M) стеля «Середньо»,
        # щоб не підняти графіку вище за вибране в меню (Romeo 21.12: «Високо» поверх «Низько» з меню)
        ceil = self.CEIL_HANDHELD if (self.device or {}).get("id") in HANDHELDS else self.CEIL
        for st in ue_ladder(None, getattr(self, "bound", None)):
            st.pop("sg.ResolutionQuality", None)      # роздільність рендеру — гра й режим апскейлера
            st = {k: str(min(int(v), ceil)) for k, v in st.items()}
            if (self.device or {}).get("id") in HANDHELDS:
                st["sg.TextureQuality"] = str(min(int(st["sg.TextureQuality"]), UE_HANDHELD_TEXTURE_MAX))
            st["sg.StreamingQuality"] = st["sg.TextureQuality"]
            st["sg.ShadowQuality"] = str(max(1, int(st["sg.ShadowQuality"])))   # тіні 0 — «драбинка» (0.61)
            for g, lvl in player.items():          # не вище, ніж гравець вибрав у меню гри (сейв читається)
                if g in st:
                    st[g] = str(min(int(st[g]), lvl))
            if "sg.TextureQuality" in player:
                st["sg.StreamingQuality"] = st["sg.TextureQuality"]
            if not steps or steps[-1] != st:
                steps.append(st)
        return steps

    def read(self, cfg):
        return {k: v for k, v in read_force_block(cfg).items() if k.startswith("sg.")}

    def write(self, cfg, values):
        on = getattr(self, "force_ok", True)
        block = force_block(values, getattr(self, "rules", None)) if on else None
        if block:
            mark_active(self.appid or "", "force_ini", 1)
        write_force_block(cfg, block)

    def restore(self, cfg, original):
        if cfg:
            write_force_block(cfg, None)            # оригінал гри — без нашого блоку

    def comparable(self, values):
        return dict(values)

    def rank(self, values, ladder):
        return ladder.index(values) if values in ladder else 0

    def res_scale(self, values):
        return 100

    def describe(self, values):
        lvl = ["низькі", "середні", "високі", "ультра"]

        def q(key):
            try:
                return lvl[max(0, min(3, int(float(values[f"sg.{key}"]))))]
            except (KeyError, ValueError):
                return "?"
        return (f"тіні {q('ShadowQuality')}, освітлення {q('GlobalIlluminationQuality')}, "
                f"ефекти {q('PostProcessQuality')}, дальність {q('ViewDistanceQuality')}, "
                f"текстури {q('TextureQuality')}")


def unity_hash(name):
    """Суфікс _h<число>, який Unity додає до ключів PlayerPrefs у реєстрі Windows."""
    h = 5381
    for ch in name:
        h = ((h * 33) ^ ord(ch)) & 0xFFFFFFFF
    return f"{name}_h{h}"


UNITY_KEYS = {"quality": "UnityGraphicsQuality",
              "width": "Screenmanager Resolution Width",
              "height": "Screenmanager Resolution Height"}


class UnityAdapter:
    engine = "unity"

    def __init__(self, install, compat, device):
        self.install, self.compat, self.device = install, compat, device
        self.company, self.product = self._app_info()
        self.windows = bool(glob.glob(os.path.join(install, "*.exe")))

    @staticmethod
    def detect(install):
        return bool(glob.glob(os.path.join(install, "UnityPlayer.*"))
                    or glob.glob(os.path.join(install, "*_Data", "app.info")))

    def _app_info(self):
        for p in glob.glob(os.path.join(self.install, "*_Data", "app.info")):
            lines = C.read_text(p).splitlines()
            if len(lines) >= 2:
                return lines[0].strip(), lines[1].strip()
        return None, None

    def locate(self):
        if not self.company:
            return None
        if self.windows:
            reg = os.path.join(self.compat, "pfx", "user.reg")
            return reg if os.path.isfile(reg) and self._section(reg) else None
        prefs = os.path.join(C.HOME, ".config", "unity3d", self.company, self.product, "prefs")
        return prefs if os.path.isfile(prefs) else None

    # --- Windows-реєстр (user.reg у префіксі Proton)
    def _header(self):
        # у user.reg зворотні слеші подвоєні: [Software\\Company\\Product] 1712345678
        return f"[software\\\\{self.company}\\\\{self.product}]".lower()

    def _section(self, reg):
        # читаємо без strip(): індекси рядків мають збігатися з write()
        lines = S.read_text(reg)[0].split("\n")
        hdr = self._header()
        for i, line in enumerate(lines):
            if line.lower().startswith(hdr):
                j = i + 1
                while j < len(lines) and not lines[j].startswith("["):
                    j += 1
                return i, j
        return None

    def read(self, cfg):
        out = {}
        if self.windows:
            span = self._section(cfg)
            if not span:
                return out
            lines = S.read_text(cfg)[0].split("\n")
            for name, key in UNITY_KEYS.items():
                pref = f'"{unity_hash(key)}"=dword:'
                for line in lines[span[0]:span[1]]:
                    if line.startswith(pref):
                        out[name] = int(line[len(pref):].strip(), 16)
        else:
            text = C.read_text(cfg)
            for name, key in UNITY_KEYS.items():
                m = re.search(rf'<pref name="{re.escape(key)}" type="int">(-?\d+)</pref>', text)
                if m:
                    out[name] = int(m.group(1))
        return out

    lowres_min_gain = 2        # рівнів якості Unity мало (зазвичай 0–5), кожен — помітний

    def ladder(self, original, lowres=None):
        return unity_ladder(original.get("quality"), lowres, getattr(self, "bound", None))

    def rank(self, values, ladder):
        q0 = ladder[0].get("quality")
        q = values.get("quality")
        return 0 if q0 is None or q is None else q0 - q

    def res_scale(self, values):
        return int(values.get("scale", 100))

    def _concrete(self, values):
        if "scale" not in values:  # оригінальні значення при відновленні
            return {k: v for k, v in values.items() if v is not None}
        w, h = self.device["res"]
        s = values["scale"] / 100.0
        out = {"width": int(round(w * s / 2)) * 2, "height": int(round(h * s / 2)) * 2}
        if values.get("quality") is not None:
            out["quality"] = values["quality"]
        return out

    def write(self, cfg, values):
        vals = self._concrete(values)
        backup_once(cfg)
        if self.windows:
            span = self._section(cfg)
            if not span:
                return
            text, fmt = S.read_text(cfg)
            lines = text.split("\n")
            body = lines[span[0] + 1:span[1]]
            for name, v in vals.items():
                pref = f'"{unity_hash(UNITY_KEYS[name])}"=dword:'
                new = f"{pref}{v & 0xFFFFFFFF:08x}"
                for i, line in enumerate(body):
                    if line.startswith(pref):
                        body[i] = new
                        break
                else:
                    pos = len(body)
                    while pos > 0 and not body[pos - 1].strip():
                        pos -= 1
                    body.insert(pos, new)
            lines[span[0] + 1:span[1]] = body
            S.write_text(cfg, "\n".join(lines), fmt)
        else:
            text, fmt = S.read_text(cfg)
            text = text.strip()
            for name, v in vals.items():
                key = UNITY_KEYS[name]
                tag = f'<pref name="{key}" type="int">{v}</pref>'
                pat = rf'<pref name="{re.escape(key)}" type="int">-?\d+</pref>'
                if re.search(pat, text):
                    text = re.sub(pat, tag, text)
                else:
                    text = text.replace("</unity_prefs>", f"\t{tag}\n</unity_prefs>")
            S.write_text(cfg, text + "\n", fmt)

    def restore(self, cfg, original):
        self.write(cfg, original)
        drop = [UNITY_KEYS[n] for n in UNITY_KEYS if n not in original]
        if self.windows:
            prefixes = tuple(f'"{unity_hash(k)}"=' for k in drop)
            _drop_lines(cfg, lambda s: bool(prefixes) and s.startswith(prefixes))
        else:
            _drop_lines(cfg, lambda s: any(f'<pref name="{k}"' in s for k in drop))

    def comparable(self, values):
        # роздільну здатність не порівнюємо: гра може зберегти найближчий режим екрана
        q = values.get("quality")
        return {} if q is None else {"quality": q}

    def describe(self, values):
        c = self._concrete(values)
        q = values.get("quality")
        res = f"роздільність {values.get('scale', '?')}% ({c['width']}×{c['height']})"
        return res + (f", рівень якості {q}" if q is not None else "")


# Capcom RE Engine: local_config.ini у теці гри, секція [AppRender], цілі числа (0 = найнижче).
# Максимуми не задокументовані, тож стеля — те, що записала сама гра (твій конфіг або
# local_config_default.ini); вище плагін не ставить ніколи.
RE_KEYS = [  # порядок: що дає найбільше FPS за найменшу втрату картинки
    "AppRayTraceOnOff", "AppStrandHair", "AppShadowQuality", "AppVolumeLightQuality",
    "AppAmbientOcclusion", "AppSSRefrection", "AppContactShadow", "AppSSSSSetting",
    "AppParticleLighting", "AppSpecificEffectQuality", "AppSpecificLightQuality", "AppRainQuality",
    "AppMeshQuality", "AppTessellation", "AppLensFrare", "AppBloom", "AppTextureFilterQuality",
]
# Свідомо не чіпаємо (самоперевірка settings_audit.py їх не позначає):
NOT_TUNED = {
    "AppImageQuality": "роздільність рендеру — нею керує режим FSR (міст FSR 4)",
    "AppAntiAliasQuality": "згладжування замінює апскейлер FSR",
    "AppShadowCache": "кеш тіней лише економить GPU — лишаємо увімкненим",
    "AppRagdollQuality": "фізика на процесорі, не графіка",
    "AppFragileQuality": "руйнування на процесорі, не графіка",
    "AppRayTraceResolution": "трасування вимкнено зовсім",
    "QualitySetting": "пресет — плагін ставить «власні»",
    "UpscalerQuality": "режим апскейлера — не якість графіки",
    "PopulationQuality": "натовп — навантаження на процесор",
}
# ---- Портативна політика: те, чого не видно на 7–8" екрані, але що з'їдає GPU/відеопам'ять,
# вимикаємо одразу (як «оптимальні» пресети NVIDIA), а не чекаємо, поки FPS впаде.
HANDHELDS = {"deck_lcd", "deck_oled", "legion_go_s"}
# RE Engine: трасування, волосся-пасма, SSR, контактні тіні — непомітні на малому екрані
RE_HANDHELD_OFF = ["AppRayTraceOnOff", "AppStrandHair", "AppSSRefrection", "AppContactShadow"]
# Текстури — за бюджетом відеопам'яті (індекс у меню гри; RE4: 0 — Low 0.25 ГБ … 10 — High 8 ГБ).
# Спільна пам'ять портативки ділиться з системою: великі текстури не видно на екрані,
# зате вони переповнюють пам'ять — звідси підвисання. Legion Go S: ~1–2 ГБ, Steam Deck: ~0.5 ГБ.
RE_TEXTURE_KEY = "AppTextureQuality"
RE_TEXTURE_BUDGET = {"legion_go_s": 4, "deck_lcd": 2, "deck_oled": 2}
# Unreal: текстури не вище «High» (3 — Epic/Cinematic вже не помітні на портативці)
UE_HANDHELD_TEXTURE_MAX = 2

RE_FSR2_KEY = "AppUpScalingTypeFSR2"   # 1 «Якість», 2 «Баланс», 3 «Продуктивність» (з мостом — FSR 4)
RE_TO_ZERO = {"AppRayTraceOnOff", "AppStrandHair", "AppSSRefrection", "AppContactShadow"}
# RE Engine, упор у процесор: моделі (LOD, кількість об'єктів), тіні (каскади — проходи по
# об'єктах), ефекти частинок, дощ. Натовп і фізику не чіпаємо (геймплей).
RE_CPU_KEYS = ["AppMeshQuality", "AppShadowQuality", "AppSpecificEffectQuality",
               "AppParticleLighting", "AppRainQuality"]
RE_LABELS = {"AppShadowQuality": "тіні", "AppVolumeLightQuality": "об'ємне світло",
             "AppAmbientOcclusion": "AO", "AppMeshQuality": "моделі", "AppStrandHair": "волосся",
             "AppRayTraceOnOff": "трасування"}


class REEngineAdapter:
    engine = "re_engine"
    SECTION = "AppRender"

    def __init__(self, install, compat, device):
        self.install, self.compat, self.device = install, compat, device
        self.appid = ""

    @staticmethod
    def detect(install):
        return bool(glob.glob(os.path.join(install, "re_chunk_000.pak*")))

    def _inis(self, default):
        out = []
        for p in sorted(glob.glob(os.path.join(self.install, "*.ini"))):
            name = os.path.basename(p).lower()
            if ("default" in name) != default:
                continue
            if "[AppRender]" in C.read_text(p):
                out.append(p)
        return out

    def locate(self):
        cands = self._inis(default=False)
        pref = [p for p in cands if os.path.basename(p).lower() == "local_config.ini"]
        return (pref or cands or [None])[0]

    def read(self, cfg):
        vals = read_ini_section(cfg, self.SECTION)
        return {k: vals[k] for k in RE_KEYS if k in vals and vals[k].lstrip("-").isdigit()}

    def _ceiling(self, original):
        ceil = {k: int(v) for k, v in original.items()}
        for d in self._inis(default=True):
            for k, v in self.read(d).items():
                if k in ceil:
                    ceil[k] = max(ceil[k], int(v))
        dev = (self.device or {}).get("id")
        if dev in HANDHELDS:
            for k in RE_HANDHELD_OFF:
                if k in ceil:
                    ceil[k] = 0
            budget = RE_TEXTURE_BUDGET.get(dev)
            cur_tex = self._texture()
            if budget is not None and cur_tex is not None:
                ceil[RE_TEXTURE_KEY] = min(cur_tex, budget)
        return ceil

    def _texture(self):
        cfg = self.locate()
        vals = read_ini_section(cfg, self.SECTION) if cfg else {}
        v = vals.get(RE_TEXTURE_KEY, "")
        return int(v) if v.lstrip("-").isdigit() else None

    lowres_supported = False   # роздільність RE Engine не з'ясована — не чіпаємо
    ceiling_from_user = True   # вище за те, що ставив користувач (чи гра за замовч.), не йдемо

    def rank(self, values, ladder):
        return ladder.index(values) if values in ladder else 0

    def res_scale(self, values):
        return 100

    def ladder(self, original, lowres=None):
        cur = self._ceiling(original)
        if getattr(self, "bound", None) == "cpu":
            # упор у процесор: режим FSR і «відеокартні» налаштування — як у грі зараз;
            # знижуємо моделі/LOD, тіні, ефекти частинок, дощ
            cur = dict(cur)
            ladder = [dict(cur)]
            keys = [k for k in RE_CPU_KEYS if k in cur]
            for _ in range(14):
                changed = 0
                for k in keys:
                    if cur[k] > 0:
                        cur[k] -= 1
                        changed += 1
                        break                # одна зміна на сходинку
                if not changed:
                    break
                ladder.append(dict(cur))
            return [{k: str(v) for k, v in st.items()} for st in ladder]
        return [{k: str(v) for k, v in st.items()} for st in self._settings_steps(cur)]

    def _settings_steps(self, cur):
        cur = dict(cur)
        ladder = [dict(cur)]
        keys = [k for k in RE_KEYS if k in cur and k != RE_TEXTURE_KEY]
        for _ in range(14):
            changed = 0
            for k in keys:
                if cur[k] > 0:
                    cur[k] = 0 if k in RE_TO_ZERO else cur[k] - 1
                    changed += 1
                    if changed == 2:     # не більше двох змін на сходинку
                        break
            if not changed:
                break
            ladder.append(dict(cur))
        return ladder

    def write(self, cfg, values):
        backup_once(cfg)
        lines, fmt = S.read_lines(cfg)
        new = patch_ini(lines, {self.SECTION: {k: v for k, v in values.items()
                                               if k in RE_KEYS or k in (RE_FSR2_KEY, RE_TEXTURE_KEY)}})
        S.write_lines(cfg, new, fmt)

    def restore(self, cfg, original):
        self.write(cfg, original)

    def comparable(self, values):
        return dict(values)

    def describe(self, values):
        parts = []
        if RE_FSR2_KEY in values:
            parts.append("FSR 4 «" + {"1": "Якість", "2": "Баланс", "3": "Продуктивність", "4": "Ультра"}.get(
                str(values[RE_FSR2_KEY]), "?") + "»")
        parts += [f"{RE_LABELS[k]} {values[k]}" for k in RE_LABELS if k in values]
        if RE_TEXTURE_KEY in values:
            parts.append(f"текстури {values[RE_TEXTURE_KEY]}")
        return ", ".join(parts) or "налаштування RE Engine"


class OptiRatioAdapter:
    """Графіка гри недоступна (Space Marine 2: файл зашифрований), але FSR 4 Lite стоїть через
    OptiScaler (маршрут scaler): єдиний важіль — роздільність рендеру апскейлера (hlx.set_ratio,
    той самий ключ, що й «Рендер 50 %» у вкладці FSR 4). Файли гри не чіпаємо."""
    engine = "opti_ratio"
    lowres_supported = False
    ceiling_from_user = False
    no_lock = True                      # OptiScaler.ini веде hlx (sha у g["files"]) — не «лише читання»
    RATIOS = [1.5, 1.7, 2.0]            # 1.5 ≈ 67 %, 1.7 ≈ 59 %, 2.0 = 50 % (абсолютні — не «як у грі»)
    MIN_H = 520                         # нижче ≈520p FSR 4 Lite вже «миле»

    def __init__(self, install, compat, device):
        self.install, self.compat, self.device = install, compat, device
        self.appid = ""

    @staticmethod
    def detect(install):
        return False                    # лише запасний варіант (run() перевіряє сам)

    def _g(self):
        import hlx as H
        return H.load_game(str(self.appid))

    def locate(self):
        g = self._g()
        if not (g.get("enabled") and g.get("route") == "scaler" and g.get("dir")):
            return None
        return os.path.join(g["dir"], "OptiScaler.ini")    # може ще не існувати (safe → suspend)

    def read(self, cfg):
        return {"ratio": f"{float(self._g().get('ratio') or 0):.2f}"}

    def ladder(self, original, lowres=None):
        if getattr(self, "bound", None) == "cpu":
            return [dict(original)]     # роздільність не розвантажує процесор (орди Swarm)
        out_h = int(((self.device or {}).get("res") or [0, 1200])[1] or 1200)
        if (self.device or {}).get("quiet_res"):
            # тихий режим, вихід 1440×900: рендер FSR не нижче 720p (900 / 1,25), інакше «мило»
            mh = C.QUIET_MIN_RENDER_H
            return [{"ratio": f"{r:.2f}"} for r in self.RATIOS if out_h / r >= mh] or \
                [{"ratio": f"{max(1.0, out_h / mh):.2f}"}]
        return [{"ratio": f"{r:.2f}"} for r in self.RATIOS if out_h / r >= self.MIN_H] or [{"ratio": "1.50"}]

    def write(self, cfg, values):
        import hlx as H
        r = float(values["ratio"])
        if os.path.isfile(cfg):
            H.set_ratio(self.appid, r)
        else:                                # ini з'явиться при встановленні — hlx застосує g["ratio"] сам
            with H.LOCK:
                g = H.load_game(str(self.appid))
                g["ratio"] = r
                H.save_game(str(self.appid), g)

    def restore(self, cfg, original):
        self.write(cfg, {"ratio": "0.00"})   # «як у грі»: прибрати наш override

    def comparable(self, values):
        return dict(values)

    def rank(self, values, ladder):
        return ladder.index(values) if values in ladder else 0

    def res_scale(self, values):
        r = float(values.get("ratio") or 0)
        return round(100 / r) if r else 100

    def describe(self, values):
        r = float(values.get("ratio") or 0)
        return f"рендер FSR 4: {round(100 / r)} %" if r else "рендер FSR 4: як у грі"


# ------------------------------------------------------------------ Saber Swarm (Space Marine 2)

# наш ключ → (Ref у меню, шкала uid від найдешевшого, ключі в video_quality.cfg)
SWARM_KEYS = {
    "render":   ("renderResolutionPresetRef",
                 ["ULTRA_PERFORMANCE", "PERFORMANCE", "BALANCED", "QUALITY", "NATIVE"], ["RenderResolutionPreset"]),
    "shadows":  ("shadowsQualityRef", ["LOW", "MEDIUM", "HIGH"], ["ShadowsQuality"]),
    "ssr":      ("ssrQualityRef", ["OFF", "LOW", "HIGH"], ["SSRQuality"]),
    "fog":      ("fogVolumesQualityRef", ["LOW", "MEDIUM", "HIGH"], ["FogVolumesQuality"]),
    "effects":  ("effectsQualityRef", ["LOW", "MEDIUM", "HIGH"], ["EffectsQuality"]),
    "ssao":     ("ssaoQualityRef", ["OFF", "LOW", "HIGH"], ["SSAOQuality"]),
    "details":  ("detailsQualityRef", ["LOW", "MEDIUM", "HIGH", "ULTRA"], ["DetailsQuality"]),
    "textures": ("texturesQualityRef", ["LOW", "MEDIUM", "HIGH", "ULTRA"], ["TexturesQuality"]),
    "aa":       ("antialiasingMethodRef", ["TAA", "FSR2", "DLSS"], []),      # не знижується — лише набір
}
SWARM_GPU_ORDER = ["ssr", "shadows", "fog", "effects", "ssao", "details"]
SWARM_CPU_REFS = ["swarmQualityRef", "physicsQualityRef", "clothQualityRef"]    # лише до LOW (значення відоме)
SWARM_LABELS = {"render": "рендер", "shadows": "тіні", "ssr": "SSR", "fog": "туман", "effects": "ефекти",
                "ssao": "SSAO", "details": "деталі", "textures": "текстури"}
SWARM_RENDER_MIN = 1          # нижче PERFORMANCE (ULTRA_PERFORMANCE) — лише в самому кінці драбини


class SwarmAdapter:
    """Space Marine 2: меню (platform_usr_settings.cfg) + робочий файл (video_quality.cfg, SSF1)."""
    engine = "swarm"
    lowres_supported = False
    ceiling_from_user = True            # підвищив графіку в меню гри — це нова стеля підбору
    no_lock = True                      # меню гра пише, коли гравець змінює графіку — «лише читання» зламає меню

    def __init__(self, install, compat, device):
        self.install, self.compat, self.device = install, compat, device
        self.appid = ""

    @staticmethod
    def detect(install):
        return os.path.isdir(os.path.join(install, "client_pc", "root")) and \
            bool(glob.glob(os.path.join(install, "Warhammer 40000 Space Marine 2*.exe")))

    def _root(self):
        return os.path.join(user_root(self.compat), "AppData", "Local", "Saber", "Space Marine 2", "storage")

    def locate(self):
        c = glob.glob(os.path.join(self._root(), "user", "*", "MainLocal", "config", "platform_usr_settings.cfg"))
        return max(c, key=os.path.getmtime) if c else None

    def _vq_path(self):
        return os.path.join(self._root(), "platform", "config", "video_quality.cfg")

    @staticmethod
    def _load(cfg):
        import json
        with open(cfg, encoding="utf-8") as f:
            return json.load(f)

    def _vq(self):
        import json
        import ssf
        p = self._vq_path()
        try:
            with open(p, "rb") as f:
                return json.loads(ssf.decode(f.read())).get("VideoQuality", {})
        except (OSError, ValueError):
            return {}

    def read(self, cfg):
        video = (self._load(cfg).get("PlatformUserSettings") or {}).get("Video") or {}
        vq = self._vq()
        out = {}
        for k, (ref, scale, vkeys) in SWARM_KEYS.items():
            r = video.get(ref)
            uid = str(r.get("uid", "")).upper() if isinstance(r, dict) else ""
            if not uid and vkeys and isinstance(vq.get(vkeys[0]), str):
                uid = vq[vkeys[0]].upper()              # null у меню — діє значення з робочого файлу
            if uid in scale:
                out[k] = str(scale.index(uid))
            elif uid:
                out[k] = uid                            # напр. DYNAMIC_RESOLUTION — не числом
        for ref in SWARM_CPU_REFS:
            r = video.get(ref)
            if isinstance(r, dict) and r.get("uid"):
                out["cpu." + ref] = str(r["uid"]).upper()
        return out

    def _ratio_locked(self):
        """FSR 4 через OptiScaler з власною роздільністю рендеру (вкладка FSR 4 / порада) —
        пресет рендеру гри тоді нічого не змінює."""
        try:
            import hlx as H
            return bool(float(H.load_game(str(self.appid)).get("ratio") or 0))
        except Exception:  # noqa: BLE001
            return False

    def hlx_on(self):
        try:
            import hlx as H
            g = H.load_game(str(self.appid))
            return bool(g.get("enabled") and g.get("route") == "scaler")
        except Exception:  # noqa: BLE001
            return False

    def ladder(self, original, lowres=None):
        cur = {k: v for k, v in original.items()}
        if self._ratio_locked():
            cur.pop("render", None)
        if not self.hlx_on():
            cur.pop("aa", None)                 # DLSS має сенс лише через OptiScaler + FSR 4 Lite
        steps = [dict(cur)]
        if getattr(self, "bound", None) == "cpu":
            nxt = dict(cur)
            for k in list(nxt):
                if k.startswith("cpu.") and nxt[k] != "LOW":
                    nxt[k] = "LOW"
            for k in ("details", "effects"):
                if k in nxt and nxt[k].isdigit() and int(nxt[k]) > 0:
                    nxt[k] = str(int(nxt[k]) - 1)
            if nxt != cur:
                steps.append(nxt)
            return steps
        render = cur.get("render")
        if render is not None and not render.isdigit():
            cur["render"] = render = "3"                # динамічна роздільність → «Якість» як стеля
            steps = [dict(cur)]
        for _ in range(24):
            changed = 0
            for k in SWARM_GPU_ORDER:
                v = cur.get(k)
                if v is not None and v.isdigit() and int(v) > 0:
                    cur[k] = str(int(v) - 1)
                    changed += 1
                    if changed == 2:                    # не більше двох змін на сходинку
                        break
            if not changed:
                r = cur.get("render")
                if r is not None and r.isdigit() and int(r) > SWARM_RENDER_MIN:
                    cur["render"] = str(int(r) - 1)
                    changed = 1
            if not changed:
                break
            steps.append(dict(cur))
        r = cur.get("render")
        if r is not None and r.isdigit() and int(r) > 0:
            cur["render"] = "0"                         # ULTRA_PERFORMANCE — останній крок
            steps.append(dict(cur))
        return steps

    @staticmethod
    def preset_keys():
        return set(SWARM_KEYS) | {"cpu." + r for r in SWARM_CPU_REFS}

    def _uid(self, k, v):
        scale = SWARM_KEYS[k][1]
        return scale[int(v)] if str(v).isdigit() and int(v) < len(scale) else str(v).upper()

    def write(self, cfg, values):
        import json
        backup_once(cfg)
        data = self._load(cfg)
        video = data.setdefault("PlatformUserSettings", {}).setdefault("Video", {})
        for k, v in values.items():
            ref = k[4:] if k.startswith("cpu.") else SWARM_KEYS[k][0] if k in SWARM_KEYS else None
            if not ref:
                continue
            if v is None:
                video[ref] = None                       # відкат до «за замовчуванням гри»
            else:
                video[ref] = {"json_version": 1, "uid": str(v) if k.startswith("cpu.") else self._uid(k, v)}
        S.write_text(cfg, json.dumps(data, indent=3, ensure_ascii=False), S.file_format(cfg))
        # video_quality.cfg (SSF1) не пишемо: гра на старті сама перебудовує його з меню повністю
        # (разом із залежними ShadowMapResolution, TexturesResolution…); лише читаємо для null

    def restore(self, cfg, original):
        self.write(cfg, original)

    def comparable(self, values):
        return dict(values)

    def rank(self, values, ladder):
        return ladder.index(values) if values in ladder else 0

    def res_scale(self, values):
        return 100

    def describe(self, values):
        names = {0: "низ.", 1: "сер.", 2: "вис.", 3: "ультра"}
        parts = []
        if "render" in values:
            parts.append("рендер " + self._uid("render", values["render"]).replace("_", " ").lower())
        for k in ("shadows", "effects", "fog", "ssao", "ssr", "details", "textures"):
            if k in values and str(values[k]).isdigit():
                v = int(values[k])
                lab = {0: "вимк.", 1: "низ.", 2: "вис."}.get(v, str(v)) if k in ("ssao", "ssr") else names.get(v, str(v))
                parts.append(f"{SWARM_LABELS[k]} {lab}")
        return ", ".join(parts) or "налаштування Space Marine 2"


ADAPTERS = [UnrealAdapter, UnityAdapter, REEngineAdapter, SwarmAdapter]


def _encrypted_settings(compat):
    """Saber (Space Marine 2): файли графіки — SSF1 (стиснуті й зашифровані), змінити не можна."""
    pat = os.path.join(user_root(compat), "AppData", "Local", "*", "*", "storage", "platform", "config", "video*.cfg")
    for p in glob.glob(pat):
        try:
            with open(p, "rb") as f:
                if f.read(4) == b"SSF1":
                    return True
        except OSError:
            continue
    return False


# ------------------------------------------------------------------ decision

STEP_GAIN = 0.09   # одна сходинка драбини ≈ +9% FPS, поки замірів гри мало
MARGIN = 1.04      # ціль + 4% запасу: важчі сцени не мають провалювати ліміт


def _slope(hist):
    """Приріст FPS на сходинку за замірами (лог-лінійна регресія, множник) або None (менше двох сходинок)."""
    import math
    pts = {}
    for h in hist:
        try:
            pts.setdefault(int(h["level"]), []).append(float(h["p10"]))
        except (KeyError, TypeError, ValueError):
            continue
    if len(pts) < 2:
        return None
    xs = sorted(pts)
    ys = [math.log(max(1.0, sum(pts[x]) / len(pts[x]))) for x in xs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    return math.exp(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx) if sxx else None


def _gain(hist, step=None):
    """Приріст FPS на сходинку з замірів цієї гри, інакше step (0.96: оцінка з ігор того самого рушія —
    engine_gain), інакше типовий STEP_GAIN."""
    g = _slope(hist)
    if g is None:
        return 1 + (step if step else STEP_GAIN)
    return min(1.25, max(1.03, g))


# 0.96: передбачення для нових ігор — з досвіду інших ігор на цьому пристрої
ENGINE_GAIN_MIN = 0.04       # межі приросту на сходинку, оціненого з ігор рушія
ENGINE_GAIN_MAX = 0.20
ENGINE_MIN_GAMES = 2         # щонайменше стільки ігор з замірами на 2+ сходинках — інакше STEP_GAIN


def _median(vals):
    v = sorted(vals)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def _dev_of(key):
    return str(key).split(":", 1)[1] if ":" in str(key) else ""


def engine_gain(tune, engine, device_id, exclude=None, cond=None):
    """Приріст FPS на сходинку для рушія engine: медіана по іграх цього рушія на тому самому пристрої
    (у кожної — регресія за її замірами за її ж умовами, cond_ok; і сумісні з cond цього запуску),
    у межах ENGINE_GAIN_MIN…MAX. Менше ENGINE_MIN_GAMES ігор — None (тоді STEP_GAIN)."""
    if not engine or not isinstance(tune, dict):
        return None
    gains = []
    for k, e in tune.items():
        if k == exclude or not isinstance(e, dict) or e.get("engine") != engine or _dev_of(k) != device_id:
            continue
        hist = [h for h in e.get("history") or [] if isinstance(h, dict)
                and cond_ok(h, e.get("cond")) and cond_ok(h, cond)]
        g = _slope(hist)
        if g is not None and g > 1.0:
            gains.append(g - 1)
    if len(gains) < ENGINE_MIN_GAMES:
        return None
    return round(min(ENGINE_GAIN_MAX, max(ENGINE_GAIN_MIN, _median(gains))), 3)


def _same_class(e, scope, engine):
    """Запис tune.json — гра того самого класу (engine_rules.scope_key); старі записи без scope — за адаптером."""
    if scope and e.get("scope"):
        return e.get("scope") == scope
    return bool(engine) and e.get("engine") == engine


def class_start(tune, scope, engine, device_id, target, n, exclude=None, step=None):
    """Стартова сходинка нової гри: медіана відносної підібраної сходинки (converged) ігор того самого класу
    на цьому пристрої з поправкою на ціль (інша ціль — зсув на ln(ціль/їхня)/ln(1+приріст) сходинок).
    Не нижче за половину драбини (даних самої гри ще немає). Менше ENGINE_MIN_GAMES ігор — None."""
    import math
    if not isinstance(tune, dict) or n < 2:
        return None
    g = 1 + (step if step else STEP_GAIN)
    est = []
    for k, e in tune.items():
        if k == exclude or not isinstance(e, dict) or _dev_of(k) != device_id or not e.get("converged") \
                or e.get("ineffective") or not _same_class(e, scope, engine):
            continue
        try:
            steps, lvl, t = int(e.get("steps") or 0), int(e.get("level")), float(e.get("target") or target)
        except (TypeError, ValueError):
            continue
        if steps < 2 or t <= 0:
            continue
        est.append(lvl / (steps - 1) * (n - 1) + math.log(float(target) / t) / math.log(g))
    if len(est) < ENGINE_MIN_GAMES:
        return None
    half = (n - 1) // 2
    return max(0, min(half, int(round(_median(est)))))


def gtt_hits_file():
    return os.path.join(os.path.dirname(C.TUNE_FILE), "gtt_hits.json")


def class_mem(tune, appid, scope, engine, device_id, exclude=None):
    """Чи ігри того самого класу (scope; якщо клас нової гри невідомий — за адаптером) вже доходили до ліміту відеопам'яті:
    gtt_hits.json (0.95), позначка gtt_hit у tune.json. Повертає appid такої гри або ""."""
    hits = C.load_json(gtt_hits_file(), {}) or {}
    if not isinstance(hits, dict):
        hits = {}
    for k, e in (tune or {}).items():
        a = str(k).split(":")[0]
        if k == exclude or a == str(appid) or not isinstance(e, dict) or _dev_of(k) != device_id:
            continue
        # клас нової гри відомий — лише точний збіг scope (UE5-переповнення не дає mem_drop легкій UE4-грі)
        if (e.get("scope") != scope) if scope else not _same_class(e, scope, engine):
            continue
        if hits.get(a) or e.get("gtt_hit"):
            return a
    return ""


COND_KEYS = ("mult", "res", "quiet")   # умови, без збігу яких заміри не порівнюємо (0.95)
FLAT_MIN_PTS = 2       # «налаштування не впливають»: щонайменше стільки справжніх замірів на кожній сходинці
FLAT_GPU_MAX = 80      # …і GPU менше за це (упор не в GPU)
FLAT_DIFF = 0.04
INEFFECTIVE_RETEST = 8  # через стільки запусків «налаштування не впливають» перевіряємо заново


def cond_ok(h, cond):
    """Замір h зроблено за тих самих умов (MAKO, роздільність виходу, тихий режим)? Без умов — сумісний."""
    hc = (h or {}).get("c") if isinstance(h, dict) else None
    if not isinstance(hc, dict) or not isinstance(cond, dict):
        return True
    return all(hc.get(k) == cond.get(k) for k in COND_KEYS if k in hc and k in cond)


def flat_levels(hist, lvl):
    """Сходинка за 2+ від lvl з тим самим FPS (< 4 %) за справжніми замірами — або None.
    Беремо лише заміри не впритул у ліміт (capped is False) з GPU < FLAT_GPU_MAX, по FLAT_MIN_PTS на кожній."""
    pts = {}
    for h in hist:
        try:
            gpu = h.get("gpu")
            if h.get("capped") is not False or gpu is None or float(gpu) >= FLAT_GPU_MAX:
                continue
            pts.setdefault(int(h["level"]), []).append(float(h["p10"]))
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    here = pts.get(int(lvl), [])
    if len(here) < FLAT_MIN_PTS:
        return None
    a = sum(here[-FLAT_MIN_PTS:]) / FLAT_MIN_PTS
    for lv, vals in pts.items():
        if abs(lv - int(lvl)) < 2 or len(vals) < FLAT_MIN_PTS:
            continue
        b = sum(vals[-FLAT_MIN_PTS:]) / FLAT_MIN_PTS
        if abs(b - a) / max(b, 1.0) < FLAT_DIFF:
            return lv
    return None


def ineffective_retest(entry):
    """Запуск гри з позначкою «налаштування не впливають» (0.95): не назавжди — через INEFFECTIVE_RETEST
    запусків заміри заново (нова збірка гри знімає позначку одразу — gamecheck.py). True — зняли."""
    if not entry.get("ineffective"):
        return False
    entry["ineffective_runs"] = int(entry.get("ineffective_runs") or 0) + 1
    if entry["ineffective_runs"] < INEFFECTIVE_RETEST:
        return False
    for k in ("ineffective", "ineffective_runs", "converged", "history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "last"):
        entry.pop(k, None)
    return True


def predict_level(hist, target, n, fallback, step=None):
    """Сходинка, на якій гра (за замірами) тягне target·MARGIN; без замірів — fallback.
    step — приріст на сходинку з ігор того самого рушія (0.96), коли в самої гри замало сходинок."""

    if not hist:
        return fallback
    g = _gain(hist, step)
    best = None
    for lv in range(n):
        # прогноз від найближчого заміру
        h = min(hist, key=lambda h: abs(int(h["level"]) - lv))
        p = float(h["p10"]) * g ** (lv - int(h["level"]))
        if p >= target * MARGIN:
            best = lv
            break
    return n - 1 if best is None else best


RENDER_KEYS = ("sg.ResolutionQuality", "scale")    # масштаб рендеру, % (Unreal / Unity)
QUIET_RES_GAIN = 1.5   # 1200p → 900p (56 % пікселів): ≈ +50 % FPS у грі з упором у GPU (обережна оцінка)


def clamp_render(ladder, out_h, min_h=None, ceiling=None):
    """Тихий режим, вихід 1440×900: масштаб рендеру не нижче min_h (720p → 80 %). Однакові сусідні
    сходинки після обрізання — одна (інакше підбір «знижував» би, нічого не змінюючи).
    1.0.2: ceiling — налаштування гравця (original): підлога не вища за його масштаб (60 % лишається 60 %,
    а не 80 % — графіка ніколи не вища, ніж у гравця)."""
    min_h = min_h or C.QUIET_MIN_RENDER_H
    if not out_h or out_h <= min_h:
        return ladder
    lo = int(-(-min_h * 100 // out_h))                   # ceil(720 · 100 / 900) = 80
    floors = {}
    for k in RENDER_KEYS:
        try:
            cap = float((ceiling or {}).get(k))
        except (TypeError, ValueError):
            cap = None
        floors[k] = min(lo, int(cap)) if cap is not None and cap > 0 else lo
    out = []
    for st in ladder:
        st = dict(st)
        for k in RENDER_KEYS:
            fl = floors[k]
            try:
                if k in st and st[k] is not None and float(st[k]) < fl:
                    st[k] = str(fl) if isinstance(st[k], str) else fl
            except (TypeError, ValueError):
                pass
        if not out or out[-1] != st:
            out.append(st)
    return out


def quiet_plan(value, target, lvl, steps, hist=None, native=True, res_ok=False, can_up=False, rough=False,
               step=None):
    """Тихий режим (0.91), пріоритети: ціль рівно > найменша потужність > якість. Що робити, коли
    на поточній сходинці живлення замір (value — FPS гри) не дотягує:
      ok        — тримає;
      res900    — спершу вихід 1440×900 (вимоглива гра; рідна роздільність ще не знижувалась);
      lower_gfx — нижча сходинка графіки (автопідбір з наступного запуску);
      power_up  — навіть мінімальна графіка не потягне (за прогнозом) — живлення на одну сходинку вгору;
      advise    — вище нікуди: порада (ціль 30 + MAKO або вимкнути тихий режим для гри)."""
    if value >= target * 0.97 and not rough:
        return "ok"
    floor = max(0, int(steps or 0) - 1)
    lvl = min(int(lvl or 0), floor)
    g = _gain(list(hist or []) + [{"level": lvl, "p10": value}], step)
    at_floor = value * g ** (floor - lvl)                 # прогноз FPS на мінімальній графіці
    if native and res_ok:
        if at_floor * QUIET_RES_GAIN < target * 0.95 and can_up:
            return "power_up"                             # і 900p з мінімумом не врятують
        return "res900"
    if lvl >= floor or at_floor < target * 0.95:
        return "power_up" if can_up else "advise"
    return "lower_gfx"


SIG_STATE = ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "ineffective", "last", "start_scaled",
             "quiet_fail", "ladder_vals", "level", "failed_sus", "drift")
SIG_ARCHIVE_N = 3


def ladder_sig(ladder, device, entry):
    """Підпис драбини: міст FSR 4, вихідна роздільність, упор. Довжини (0.92) в ньому немає — злиття
    сходинок правилами чи тихим режимом не стирає замірів (номери перераховує ladder_remap)."""
    return f"{RE_FSR2_KEY in ladder[0]}:hh2:{device.get('res')}:{entry.get('bound') or 'gpu'}"


def ladder_reset(entry, sig, fsr2=False):
    """Драбина змінилась (інша роздільність, міст FSR 4, упор у процесор) — підбір заново. Позначки тихого
    режиму (quiet_fail) — теж: номери сходинок у новій драбині означають інше.
    Заміри старої драбини (0.92) — в архів за підписом: повернулась та сама роздільність (телевізор ↔
    консоль, тихий режим 1440×900 ↔ рідна) — заміри повертаються, а не міряються знову."""
    old = entry.get("ladder_sig")
    if old and re.match(r"^\d+:", str(old)) and str(old).split(":", 1)[1] == sig:
        entry["legacy_len"] = int(str(old).split(":", 1)[0])    # підпис до 0.92 (з довжиною драбини)
        entry["ladder_sig"] = sig
        return
    if old != sig and (old or fsr2):
        arch = entry.setdefault("sig_hist", {})
        okey = re.sub(r"^\d+:", "", str(old or ""))
        # 0.96.1: і замір, що ще не став історією (last): PoE2 20.12 — сесія на рідній роздільності дала замір, тихий
        # режим поставив 1440×900, і замір зник; повернеться рідна — замір повернеться з архіву
        if okey and (entry.get("history") or entry.get("last")):
            arch[okey] = {k: entry[k] for k in SIG_STATE if k in entry}
        for k in SIG_STATE:
            if k != "level":
                entry.pop(k, None)
        entry.pop("legacy_len", None)
        back = arch.pop(sig, None)
        if isinstance(back, dict):
            entry.update(back)
        while len(arch) > SIG_ARCHIVE_N:
            arch.pop(next(iter(arch)))
        if not arch:
            entry.pop("sig_hist", None)
    entry["ladder_sig"] = sig


def pack_ladder(ladder):
    """Компактно для tune.json: ключі один раз, далі значення сходинок."""
    keys = sorted({k for st in ladder for k in st})
    return {"k": keys, "v": [[None if st.get(k) is None else str(st.get(k)) for k in keys] for st in ladder]}


def unpack_ladder(p):
    if not isinstance(p, dict) or not isinstance(p.get("k"), list):
        return None
    return [{k: v for k, v in zip(p["k"], row) if v is not None} for row in p.get("v") or []]


def ladder_remap(entry, old, ladder):
    if old and old != ladder:
        entry.pop("skip_from", None)                 # 1.0.6: номери сходинок спеціального стрибка вже не ті
    return _ladder_remap(entry, old, ladder)


def _ladder_remap(entry, old, ladder):
    """Сходинки драбини змінились (правило злило однакові, тихий режим обрізав рендер): номери в замірах і
    межах — за ЗНАЧЕННЯМИ старих сходинок (найближча нова сходинка), а не стирання історії."""
    if not old or old == ladder:
        return False
    m = {}
    for i, st in enumerate(old):
        j = nearest_level(st, ladder)
        if j is not None:
            m[i] = j
    if not m:
        return False
    same = len(old) == len(ladder) and all(m.get(i) == i for i in range(len(old)))
    hist = []
    for h in entry.get("history") or []:
        try:
            j = m.get(int(h["level"]))
        except (KeyError, TypeError, ValueError):
            continue
        if j is not None:
            hist.append(dict(h, level=j))
    if "history" in entry:
        entry["history"] = hist
    def weight(a, b):
        """-1 — сходинка b легша за a, 1 — важча, 0 — та сама / не порівняти (числа по спільних ключах)."""
        lo = hi = False
        for k in set(a) & set(b):
            try:
                x, y = float(a[k]), float(b[k])
            except (TypeError, ValueError):
                continue
            lo, hi = lo or y < x, hi or y > x
        return -1 if lo and not hi else 1 if hi and not lo else 0

    sets = {}
    for k in ("failed", "ok", "rough", "quiet_fail"):
        if k in entry:
            # «не тягне» — лише на не легшу сходинку (злиття важчих з рівнем гравця не робить легшу «не тягне»),
            # «тягне» — лише на не важчу
            bad = k != "ok"
            sets[k] = {m[int(x)] for x in entry[k] if int(x) in m and int(x) < len(old)
                       and (weight(old[int(x)], ladder[m[int(x)]]) >= 0 if bad
                            else weight(old[int(x)], ladder[m[int(x)]]) <= 0)}
    if "ok" in sets:
        sets["ok"] -= sets.get("failed", set()) | sets.get("rough", set())   # злиті «тягне» і «ні» — обережно
    for k, v in sets.items():
        entry[k] = sorted(v)
    fs = entry.get("failed_sus")
    if isinstance(fs, dict):                  # 0.96: підозри «не тягне» — за тими самими новими номерами
        nf = {}
        for x, mk in fs.items():
            try:
                j = m.get(int(x))
            except (TypeError, ValueError):
                continue
            if j is not None and j in sets.get("failed", set()):
                nf[str(j)] = mk
        if nf:
            entry["failed_sus"] = nf
        else:
            entry.pop("failed_sus", None)
    for k in ("level", "applied_level", "user_level"):
        try:
            if entry.get(k) is not None and int(entry[k]) in m:
                entry[k] = m[int(entry[k])]
        except (TypeError, ValueError):
            pass
    last = entry.get("last")
    if isinstance(last, dict) and last.get("level") is not None and int(last["level"]) in m:
        entry["last"] = dict(last, level=m[int(last["level"])])
    if not same:
        entry.pop("converged", None)      # інша драбина — рішення перевіряємо на ній
    return True


def build_ladder(adapter, original, lowres, device, rules=None):
    """Єдине місце побудови драбини: адаптер → тихий режим (рендер ≥ 720p) → правила рушія
    (трасування вимкнене, налаштування не вище, ніж у гравця)."""
    ladder = adapter.ladder(original, lowres)
    if device.get("quiet_res"):
        ladder = clamp_render(ladder, int(device["res"][1]), ceiling=original)
    if rules is not None and ladder:
        try:
            ladder = rules.clamp_ladder(ladder, original) or ladder
        except Exception as e:  # noqa: BLE001 — без правил драбина як була
            print(f"правила драбини: {e!r}")
    return ladder


def rules_for(appid, install, compat, adapter, log=print):
    """Правила рушія для гри (engine_rules) або None — тоді все як до 0.92."""
    try:
        import engine_rules as ER
        return ER.for_game(appid, install, compat, adapter=getattr(adapter, "engine", "") or "")
    except Exception as e:  # noqa: BLE001
        log(f"правила рушіїв: {e!r}")
        return None


def _rule_higher(v, o):
    """Значення v вище за o (числа або слова однієї шкали); не порівняти — False."""
    try:
        import engine_rules as ER
        return ER.higher(v, o) is True
    except Exception:  # noqa: BLE001
        return False


def rule_allowed(appid, var, rules):
    try:
        import engine_rules as ER
        return ER.allowed(appid, var, rules.ctx if rules is not None else None, rules)
    except Exception:  # noqa: BLE001
        return True, "", False


def mark_active(appid, var, value=1):
    try:
        import engine_rules as ER
        ER.mark(appid, var, value)
    except Exception:  # noqa: BLE001
        pass


def first_guess(target, device, n):
    """Перший запуск без замірів: типова сходинка для цілі на цьому пристрої."""
    frac = 0.15 if target <= 30 else 0.35 if target <= 40 else 0.5 if target <= 48 else \
        0.7 if target <= 60 else 0.95
    if (device or {}).get("id") in ("deck_lcd", "deck_oled"):
        frac += 0.15
    return max(0, min(n - 1, int(round(frac * (n - 1)))))


SUS_RUNS = 10       # «не тягне» з одного заміру — підозра: через стільки запусків гри…
SUS_DAYS = 14       # …або днів знімається (сходинку можна перевірити знову)
FAILED_CONFIRM = 2  # стільки замірів на сходинці — «не тягне» підтверджено


def sus_update(entry, hist):
    """Сходинки failed (і rough) з менш ніж FAILED_CONFIRM замірів — підозри з терміном (failed_sus, позначки
    autofps_common.mark_*); з FAILED_CONFIRM+ — підтверджені (підозру знято). Старі failed без позначки (до 0.96)
    — «датовані зараз»."""
    failed = set(int(x) for x in entry.get("failed") or [])
    # 0.96.1: «нерівні кадри» (rough) — завжди підозра з терміном, навіть із кількох замірів: ривки часто від
    # пам'яті й підвантаження, а не від сходинки (R&C 20.12) — через SUS_RUNS запусків / SUS_DAYS днів перевіряємо знову
    rough = set(int(x) for x in entry.get("rough") or [])
    cnt = {}
    for h in hist or []:
        try:
            cnt[int(h["level"])] = cnt.get(int(h["level"]), 0) + 1
        except (KeyError, TypeError, ValueError):
            continue
    fs = entry.get("failed_sus") if isinstance(entry.get("failed_sus"), dict) else {}
    store = {"marks": fs}
    runs = int(entry.get("runs") or 0)
    for lv in failed:
        if cnt.get(lv, 0) >= FAILED_CONFIRM and lv not in rough:
            fs.pop(str(lv), None)
        else:
            C.mark_get(store, str(lv), sess=runs)
    for k in [k for k in fs if not k.lstrip("-").isdigit() or int(k) not in failed]:
        fs.pop(k, None)
    if fs:
        entry["failed_sus"] = fs
    else:
        entry.pop("failed_sus", None)


def sus_expire(entry, now=None):
    """Термін підозр «не тягне» минув — сходинки зняті з failed / rough (і з ok нічого не додаємо: підвищення —
    лише через новий замір). Повертає множину знятих сходинок."""
    fs = entry.get("failed_sus")
    if not isinstance(fs, dict) or not fs:
        return set()
    now = time.time() if now is None else now
    runs = int(entry.get("runs") or 0)
    gone = set()
    for k, mk in list(fs.items()):
        try:
            lv = int(k)
        except (TypeError, ValueError):
            fs.pop(k, None)
            continue
        if C.mark_due(mk, runs, now, SUS_RUNS, SUS_DAYS):
            gone.add(lv)
            fs.pop(k, None)
    if gone:
        for key in ("failed", "rough"):
            if key in entry:
                left = [x for x in entry[key] if int(x) not in gone]
                if left or key == "failed":
                    entry[key] = left
                else:
                    entry.pop(key, None)
    if not fs:
        entry.pop("failed_sus", None)
    return gone


# 1.0.4: «сходинка тримає ціль» — лише за ВИМІРЯНИМ FPS гри (кадри / час у чистих 10-с вікнах), а не за прогнозом
# запасу (оцінка за навантаженням GPU, коли гра впирається в ліміт: Romeo — прогноз 45, а справді 36,8 при цілі 40).
# Прогноз (p10 у history) — лише для вибору наступної проби й пояснень
MEAS_OK_AVG = 0.97       # середній виміряний FPS ≥ стільки від цілі…
MEAS_OK_HELD = 0.85      # …і щонайменше стільки чистих вікон тримають ≥ 95 % цілі
MEAS_FAIL_AVG = 0.95     # середній виміряний нижче цього — «не тягне»
MEAS_MIN_S = 120         # вердикт за виміряним — від стількох секунд чистої гри на сходинці…
MEAS_MAX_RECS = 5        # …набраних з останніх (до стількох) замірів тієї самої цілі (короткі сесії складаються)
EDGE_MAX = 3             # «на межі» стільки замірів поспіль — далі явне рішення: лишаємо сходинку (не знижуємо)
LIMITED_PARK = 3         # гра стільки замірів поспіль впирається у власний ліміт FPS, нижчий за ціль графіки, —
PARK_RUNS, PARK_DAYS = 10, 14   # …підбір на паузі (не «тримає ціль»): до зміни цілі / ліміту або через стільки запусків / днів


def _meas_recs(recs, target):
    """Заміри нового формату (src, 1.0.4) цієї сходинки, придатні для вердикту утримання: з виміряним FPS і тією самою
    ціллю (held рахується від цілі; старі p10 — лише для прогнозу). Від найновішого, поки не набереться MEAS_MIN_S
    секунд чистої гри (щонайбільше MEAS_MAX_RECS)."""
    out, cs = [], 0
    for h in reversed([h for h in recs or [] if isinstance(h, dict)]):
        if h.get("m") is None or h.get("lim") or not h.get("src") or h.get("tg") is None \
                or float(h["tg"]) != float(target):
            continue                                   # held — від цілі: лише заміри 1.0.4 з тією самою ціллю
        out.append(h)
        cs += max(0, int(h.get("cs") or 0))
        if cs >= MEAS_MIN_S or len(out) >= MEAS_MAX_RECS:
            break
    return list(reversed(out)), cs


def measured_verdict(recs, target):
    """Вердикт сходинки за виміряним FPS гри: ok | fail | edge (на межі) | few (замало чистої гри) | limited (гра
    впиралась у ВЛАСНИЙ ліміт FPS, нижчий за ціль графіки — це не «не тягне») | None — заміри старого формату (до
    1.0.4: як раніше, за p10). recs — заміри цієї сходинки (history)."""
    recs = [h for h in recs or [] if isinstance(h, dict)]
    if not target or not any(h.get("src") for h in recs):
        return None
    use, cs = _meas_recs(recs, target)
    if not use:
        return "limited" if any(h.get("lim") for h in recs) else "few"
    if cs < MEAS_MIN_S:
        return "limited" if recs[-1].get("lim") else "few"
    w = [max(1, int(h.get("cs") or 0)) for h in use]
    m = sum(float(h["m"]) * x for h, x in zip(use, w)) / sum(w)
    held = sum(float(h.get("held") or 0) * x for h, x in zip(use, w)) / sum(w)
    if m >= target * MEAS_OK_AVG and held >= MEAS_OK_HELD:
        return "ok"
    if m < target * MEAS_FAIL_AVG:
        return "fail"
    return "edge"


def measured_fps(recs, target=None):
    """Виміряний FPS сходинки (зважено за чистими секундами замірів, що йдуть у вердикт) або None."""
    use, _cs = _meas_recs(recs, target) if target else ([h for h in recs or [] if h.get("m") is not None][-2:], 0)
    if not use:
        return None
    w = [max(1, int(h.get("cs") or 0)) for h in use]
    return sum(float(h["m"]) * x for h, x in zip(use, w)) / sum(w)


# 1.0.6: пропуск слабкої проміжної сходинки — лише за суворих умов (Romeo: 0 → 1 знижує лише PostProcess, а дефіцит
# 20–24 %). Стрибок не дав FPS — повертаємо попередню перевірену сходинку (графіка тут не допомагає)
SKIP_DEFICIT = 0.85      # виміряний FPS ≤ стільки від цілі (дефіцит > 15 %)…
SKIP_GPU = 90            # …GPU завантажений щонайменше стільки (упор у відеокарту)…
SKIP_GTT = 0.85          # …відеопам'ять не вище (тиск пам'яті — не графіка)
SKIP_GAIN = 1.03         # стрибок «допоміг», якщо виміряний FPS зріс щонайменше в стільки разів


WEAK_KEYS = ("postprocess", "motionblur", "bloom", "lensflare", "depthoffield", "filmgrain", "chromatic", "vignette")


RENDER_WORDS = ("ratio", "scale", "resolution", "render", "fsr", "dlss", "xess", "upscal", "superres")


def render_sig(st):
    """Параметри роздільності / масштабу рендеру / апскейлера сходинки."""
    return {k: str(v) for k, v in (st or {}).items() if any(w in re.sub(r"[^a-z]", "", k.lower()) for w in RENDER_WORDS)}


def cap_render_jump(ladder, lvl, want):
    """Рев'ю-2 H9: стрибок униз через кілька сходинок (прогноз чи пропуск) не змінює роздільність / рендер / апскейлер без
    звичайного покрокового заміру — зупиняємось перед першою сходинкою, де вони інші (або це одна наступна сходинка)."""
    if not ladder or want <= lvl + 1 or want >= len(ladder):
        return want
    base = render_sig(ladder[lvl])
    for j in range(lvl + 1, want + 1):
        if render_sig(ladder[j]) != base:
            return max(lvl + 1, j - 1)
    return want


def step_weak(ladder, i):
    """Сходинка i+1 майже не легша за i: нічим не відрізняється (правила рушія вже вимкнули те, чим вони відрізнялись) або
    лише ОДНИМ явно слабким параметром на один рівень (PostProcess тощо — WEAK_KEYS). Рев'ю H4: роздільність / масштаб
    рендеру / режим апскейлера (ratio, scale, ResolutionQuality) — ніколи не «слабкі», навіть одним ключем."""
    if not ladder or i + 1 >= len(ladder):
        return False
    a, b = ladder[i], ladder[i + 1]
    diff = [k for k in set(a) | set(b) if str(a.get(k)) != str(b.get(k))]
    if not diff:
        return True
    if len(diff) > 1:
        return False
    k = diff[0]
    name = re.sub(r"[^a-z]", "", k.lower())
    if not any(w in name for w in WEAK_KEYS):
        return False
    try:
        return abs(int(float(a.get(k))) - int(float(b.get(k)))) == 1
    except (TypeError, ValueError):
        return False


def skip_ok(entry, last, lvl, n, mv, m, target):
    """Усі умови пропуску: виміряний дефіцит > 15 % (вердикт fail за ≥ MEAS_MIN_S чистої гри), упор у GPU, живлення на
    дозволеній стелі, без тиску пам'яті, перегріву, власного нижчого ліміту й одночасної зміни роздільності."""
    if mv != "fail" or m is None or m >= target * SKIP_DEFICIT or entry.get("no_skip") or lvl + 2 > n - 1:
        return False                                 # дефіцит строго > 15 %
    if not last or last.get("level") != lvl or last.get("lim") or last.get("hot") or last.get("res_chg"):
        return False
    # рев'ю: лише актуальні докази цього заміру — живлення на стелі, GTT заміряно й нижче межі, GPU завантажений зараз
    if last.get("pw_top") is not True or last.get("gtt") is None or float(last["gtt"]) >= SKIP_GTT:
        return False
    return float(last.get("gpu") or 0) >= SKIP_GPU


def decide(entry, target, n, floor=0, quiet=False, ladder=None):
    """Повертає (нова_сходинка, пояснення). Змінює entry на місці.
    quiet — тихий режим (0.91): сходинки з quiet_fail (на стелі тихого живлення не тримали ціль або
    APU довго був гарячіший за ціль) теж «не тягнуть»; без тихого режиму ці позначки не діють.

    Усі заміри гри (на будь-якій сходинці й за будь-якої цілі) — це модель «FPS від сходинки».
    Новий замір уточнює модель, і одразу стрибаємо на сходинку, що за прогнозом тягне ціль.
    Межі: failed — сходинки, що ціль не тягнули, ok — що тягнули (для поточної цілі).
    0.96: «не тягне» з одного заміру — лише підозра з терміном (failed_sus, SUS_RUNS запусків / SUS_DAYS днів);
    підтверджене — щонайменше 2 заміри на сходинці (2 сесії)."""
    lvl = max(0, min(int(entry.get("level", 0)), n - 1))
    last = entry.pop("last", None)
    floor_ = min(int(floor or 0), n - 1)
    expired = sus_expire(entry)
    qf0 = set(int(x) for x in entry.get("quiet_fail", [])) if quiet else set()
    if entry.get("converged") and not entry.get("ineffective") and lvl - 1 in expired and lvl - 1 >= floor_ \
            and lvl - 1 not in qf0:                  # тихий режим: на тихому живленні ця сходинка не тягнула
        # підібрано на lvl, бо вища сходинка «не тягнула» — але з одного заміру, і термін підозри минув:
        # перевіряємо її знову (підвищення лише через замір; не вище за налаштування гравця)
        entry.pop("converged", None)
        entry["level"] = lvl - 1
        return lvl - 1, (f"Перевіряю знову сходинку {lvl}/{n}: «не тягне» було з одного заміру, "
                         "термін підозри минув")
    if entry.get("converged") or entry.get("ineffective"):
        return lvl, entry.get("decision_note") or entry.get("note", "")
    pk = entry.get("parked") if isinstance(entry.get("parked"), dict) else None
    if pk:
        # 1.0.4: підбір на паузі (гра впиралась у власний нижчий ліміт) — до зміни цілі або нового заміру без такого
        # ліміту (його приносить last), або через PARK_RUNS запусків / PARK_DAYS днів — контрольна перевірка
        due = C.mark_due(pk, int(entry.get("runs") or 0), int(time.time()), PARK_RUNS, PARK_DAYS)
        if float(pk.get("target") or 0) == float(target) and not due and not (last and not last.get("lim")):
            if last:
                entry["last"] = last                   # замір лишається до перевірки
            return lvl, pk.get("note") or "Підбір графіки на паузі: ліміт FPS нижчий за ціль графіки"
        entry.pop("parked", None)
        entry.pop("limited_n", None)
    hist = entry.setdefault("history", [])
    if last and isinstance(last.get("c"), dict):
        entry["cond"] = last["c"]                  # умови останнього заміру — для прогнозу при старті
    cond = entry.get("cond")
    if last and last.get("level") == lvl:
        rec = {"level": lvl, "p10": round(float(last["p10"]), 1)}
        # 0.95: умови заміру (MAKO, роздільність, тихий режим…); 1.0.4: виміряне (m, held, cs) окремо від прогнозу
        for k in ("c", "gpu", "capped", "m", "held", "cs", "src", "lim", "cap", "pw_top", "gtt", "hot", "res_chg"):
            if last.get(k) is not None:
                rec[k] = last[k]
        if last.get("src") and last.get("target") is not None:
            rec["tg"] = last["target"]                 # 1.0.4: ціль, від якої рахується held
        hist.append(rec)
        del hist[:-24]
    # модель «FPS від сходинки» — лише за тих самих умов (старі заміри без умов — сумісні)
    hist_c = [h for h in hist if cond_ok(h, cond)]
    if not hist_c or all(int(h["level"]) != lvl for h in hist_c):
        return lvl, f"Сходинка {lvl + 1}/{n}: вимірюю"
    here = [float(h["p10"]) for h in hist_c if int(h["level"]) == lvl]
    p10 = sum(here[-2:]) / len(here[-2:])

    # Сходинки відрізняються на 2+, а FPS той самий — налаштування не діють. 0.95: лише за справжніми
    # замірами (не впритул у ліміт — там FPS оцінено за навантаженням GPU і заміри зливаються), щонайменше
    # по 2 на кожній зі сходинок і GPU < 80 % (інакше упор саме в GPU, і графіка діяла б)
    far = flat_levels(hist_c, lvl)
    if far is not None:
        if entry.get("bound") != "cpu" and not entry.get("cpu_tried"):
            # FPS не реагує на «відеокартні» налаштування — упор у процесор: інша драбина
            entry.update(bound="cpu", cpu_tried=True)
            return lvl, "FPS не залежить від графіки — упор у процесор: знижую дальність, рослинність, тіні"
        entry["ineffective"] = True
        entry["ineffective_runs"] = 0
        return lvl, ("Налаштування не впливають на FPS: гра впирається в процесор "
                     "або зберігає графіку деінде")
    hist = hist_c

    failed = set(entry.get("failed", []))
    ok = set(entry.get("ok", []))
    r = p10 / target
    here_recs = [h for h in hist if int(h["level"]) == lvl]
    mv = measured_verdict(here_recs, target)
    shown = measured_fps(here_recs, target) if mv in ("ok", "fail", "edge") else None
    fresh = bool(last and last.get("level") == lvl)    # у цьому рішенні є новий замір сходинки
    edges = entry.get("edge_n") if isinstance(entry.get("edge_n"), dict) else {}
    if edges.get("tg") is not None and float(edges["tg"]) != float(target):
        edges = {}                                     # ціль змінилась — перевірки «на межі» з початку
    if mv is None:                                     # заміри до 1.0.4 — як раніше, за прогнозом
        if r >= 0.97:
            ok.add(lvl)
        elif r < 0.95:
            failed.add(lvl)                            # між 0.95 і 0.97 — на межі: ще не вирок
    elif mv == "ok":
        ok.add(lvl)
        failed.discard(lvl)                            # виміряне підтвердило — стара позначка «не тягне» застаріла
    elif mv == "fail":
        failed.add(lvl)
        ok.discard(lvl)                                # прогноз обіцяв запас, а виміряне не тримає ціль
    else:
        ok.discard(lvl)                                # «тримає» — лише за виміряним; на межі / замало — ще ні
        # рев'ю-2: прогноз за навантаженням GPU — не вирок («не тягне» / «недосяжна») ні при замалій грі, ні при
        # власному ліміті нижче цілі; лише підказка для наступної проби
    if mv == "edge" and fresh:
        edges[str(lvl)] = int(edges.get(str(lvl)) or 0) + 1
    elif mv != "edge":
        edges.pop(str(lvl), None)
    if any(k != "tg" for k in edges):
        edges["tg"] = target
        entry["edge_n"] = edges
    else:
        entry.pop("edge_n", None)
    edge_final = mv == "edge" and int(edges.get(str(lvl)) or 0) >= EDGE_MAX
    if shown is not None:
        entry["measured"] = {"level": lvl, "fps": round(shown, 1), "est": round(p10, 1), "verdict": mv}
    else:
        entry.pop("measured", None)                    # не від цієї сходинки / ще не виміряно
    p10_txt = shown if shown is not None else p10    # у поясненнях — виміряне, коли є
    # плавність (0.90): середнє тягне, а кадри нерівні (1% low нижче порогу / часті ривки) — сходинка
    # теж «не тягне»; ривки через підкачку плагін у вирок не бере
    rough = set(int(x) for x in entry.get("rough", []))
    if last and last.get("level") == lvl and last.get("smooth") is False:
        rough.add(lvl)
    elif last and last.get("level") == lvl and last.get("smooth") is True:
        rough.discard(lvl)
    failed |= rough
    ok -= rough
    if rough:
        entry["rough"] = sorted(rough)
    else:
        entry.pop("rough", None)
    entry["failed"], entry["ok"] = sorted(failed), sorted(ok)
    sus_update(entry, hist)
    qf = set(int(x) for x in entry.get("quiet_fail", [])) if quiet else set()
    failed, ok = failed | qf, ok - qf     # не в entry["failed"]: без тихого режиму позначки не діють
    # 0.96.1: «нерівні» — лише коли саме плавність вирішила (середнє тягне); не тягне за FPS — про FPS і пишемо
    low = f", але кадри нерівні (1% low {float(last['low1']):.0f})"         if lvl in rough and r >= 0.95 and last and last.get("low1") is not None else ""

    sk = entry.get("skip_from") if isinstance(entry.get("skip_from"), dict) else None
    if sk and int(sk.get("to", -1)) == lvl and fresh and shown is not None:
        entry.pop("skip_from", None)
        if shown < float(sk.get("m") or 0) * SKIP_GAIN:
            # стрибок не дав FPS (або погіршив): графіка тут не допомагає — назад на попередню перевірену сходинку
            # (не вище за налаштування гравця)
            back = max(int(sk["from"]), min(int(floor or 0), n - 1))
            entry.update(level=back, converged=True, no_skip=True)
            return back, (f"Стрибок на дві сходинки не додав FPS (≈{float(sk.get('m') or 0):.0f} → ≈{shown:.0f} при цілі "
                          f"{target}) — графіка тут не допомагає, повертаю сходинку {back + 1}/{n}")
    want = predict_level(hist, target, n, lvl, entry.get("eng_gain"))
    lo = min(n - 1, max(failed) + 1) if failed else 0   # вище за якістю — вже не тягнули (не за драбину)
    lo = max(lo, min(int(floor or 0), n - 1))       # вище за налаштування гравця — ніколи
    hi = min(ok) if ok else n - 1                   # нижче за якістю — вже тягнули
    want = max(lo, min(hi, want))
    if lvl in ok and 0.97 <= r <= 1.2 and want < lvl:
        want = lvl                                  # малий запас — не ганяємось
    if want == lvl and lvl in failed:
        want = min(n - 1, lvl + 1)
    if want < lvl and lvl <= floor:
        want = lvl                                  # уже на налаштуваннях гравця — вище не йдемо
    if want < lvl and mv in ("few", "limited", "edge"):
        want = lvl                                  # 1.0.4: вище за якістю — лише з вердиктом за виміряним
    # рев'ю-3 H9: драбина цього запуску (після ladder_remap номери сходинок — уже за нею); без неї — збережена
    lad = ladder if ladder is not None else unpack_ladder(entry.get("ladder_vals"))
    if want > lvl + 1:
        if lad and len(lad) == n:
            want = cap_render_jump(lad, lvl, want)  # рев'ю-2 H9: роздільність — лише покроково
        else:
            want = lvl + 1                          # склад сходинок невідомий — без стрибка (роздільність не ризикуємо)
    if want == lvl + 1 and lvl + 1 not in ok and skip_ok(entry, last, lvl, n, mv, shown, target) \
            and step_weak(lad, lvl) and lad and len(lad) == n and cap_render_jump(lad, lvl, lvl + 2) == lvl + 2:
        want = lvl + 2                              # 1.0.6: слабку проміжну сходинку пропускаємо (з відкатом)
        entry["skip_from"] = {"from": lvl, "to": want, "m": round(float(shown), 1), "t": int(time.time())}
        entry["level"] = want
        return want, (f"≈{shown:.0f} FPS на сходинці {lvl + 1} при цілі {target}: сходинка {lvl + 2} майже не легша — "
                      f"знижую одразу до {want + 1}/{n} (не допоможе — поверну {lvl + 1})")
    indep = lvl in failed or lvl in qf or lvl in rough     # незалежний підтверджений негативний сигнал
    if mv == "limited" and not indep:
        # рев'ю-2: власний ліміт нижчий за ціль — сходинку не змінюємо в жоден бік (ні через failed, ні через прогноз);
        # кілька таких замірів поспіль — підбір на паузі (без converged: «тримає 40» за грою на 30 не підтверджуємо)
        cap = next((h.get("cap") for h in reversed(here_recs) if h.get("cap")), None)
        ln = entry.get("limited_n") if isinstance(entry.get("limited_n"), dict) else {}
        if fresh:
            ln = {"n": int(ln.get("n") or 0) + 1 if float(ln.get("target") or 0) == float(target) else 1,
                  "target": target}
        entry["limited_n"] = ln
        if int(ln.get("n") or 0) >= LIMITED_PARK:
            note = (f"Підбір графіки на паузі: ліміт FPS ({cap:.0f}) нижчий за ціль графіки {target}, гра впирається в нього"
                    if cap else f"Підбір графіки на паузі: ліміт FPS нижчий за ціль графіки {target}") + \
                " — продовжу, коли ліміт або ціль зміняться"
            # позначка з терміном (як autofps_common.mark_*): t — коли, s — на якому запуску, n — скільки разів
            entry["parked"] = {"target": target, "cap": cap, "note": note, "t": int(time.time()),
                               "s": int(entry.get("runs") or 0), "n": 1}
            return lvl, note
        return lvl, (f"Сходинка {lvl + 1}/{n}: ліміт FPS нижчий за ціль графіки {target} — графіку не змінюю, "
                     "вимірюю, коли ліміт дозволить")
    if mv != "limited":
        entry.pop("limited_n", None)
    if want == lvl and lvl not in failed and lvl not in qf and lvl not in rough:
        # 1.0.4: «Готово» — лише з вердиктом за виміряним; замало гри / власний ліміт нижчий за ціль / на межі —
        # та сама сходинка ще раз (без converged)
        if mv == "few":
            return lvl, f"Сходинка {lvl + 1}/{n}: замало чистої гри для висновку — вимірюю далі"
        if mv == "limited":
            return lvl, (f"Сходинка {lvl + 1}/{n}: ліміт FPS нижчий за ціль графіки {target} — графіку не змінюю, "
                         "вимірюю, коли ліміт дозволить")
        if mv == "edge" and not edge_final:
            return lvl, (f"Сходинка {lvl + 1}/{n}: ≈{p10_txt:.0f} FPS при цілі {target} — на межі, перевіряю ще раз")
        if edge_final:
            entry["converged"] = True
            return lvl, (f"Готово: сходинка {lvl + 1}/{n} — на межі цілі {target} (≈{p10_txt:.0f} FPS), "
                         "графіку не знижую")
    if want == lvl:
        entry["converged"] = True
        if lvl in qf:
            return lvl, (f"Тихий режим: навіть на мінімумі графіки ціль {target} не тримається тихим живленням. "
                         "Знизь ліміт FPS або вимкни тихий режим для гри")
        if lvl in rough:
            return lvl, (f"Навіть на мінімумі кадри нерівні при цілі {target}{low}. "
                         "Знизь ліміт FPS або вимкни генерацію кадрів (вкладка MAKO)")
        if lvl in failed:
            return lvl, (f"Навіть на мінімумі ≈{p10_txt:.0f} FPS — ціль {target} недосяжна. "
                         "Знизь ліміт FPS або ввімкни генерацію кадрів")
        return lvl, f"Готово: сходинка {lvl + 1}/{n}, ≈{p10_txt:.0f} FPS при цілі {target}"
    if want in ok and want == lo:
        entry["converged"] = True
        return want, f"Готово: сходинка {want + 1}/{n} — вища не тягне {target} FPS"
    verb = "підвищую якість" if want < lvl else "знижую"
    return want, f"≈{p10_txt:.0f} FPS на сходинці {lvl + 1} при цілі {target}{low}: {verb} до сходинки {want + 1}/{n}"


def _mem_limited_generic(values, drop, adapter):
    """Гра без адаптера Unreal (0.92, правило generic-mem-rt-first; R&C — generic:winreg): трасування й так
    вимкнене, далі волосся (до мінімуму) і текстури / стрімінг (не нижче «середніх») — за шкалою гри."""
    import generic_settings as G
    try:
        settings = adapter._settings_of(adapter.fmt_cls(adapter.cfg))
    except Exception:  # noqa: BLE001
        return values
    out = dict(values)
    for k, v in values.items():
        if k not in settings:
            continue
        sc = settings[k][0]
        cv = G._core(v)
        if cv not in sc:
            continue
        n = G._name(G.leaf_name(k))
        i = sc.index(cv)
        if "hair" in n or "strand" in n:
            j = max(0, i - drop)
        elif ("texture" in n and "filter" not in n) or "streaming" in n:   # фільтрація текстур пам'яті не їсть
            j = max(min(1, i), i - drop)
        elif "shadow" in n and drop >= 2:        # 0.94: другий рівень (GTT біля ліміту) — і карти тіней
            j = max(min(1, i), i - 1)
        else:
            continue
        out[k] = G._cased(sc[j], v)
    return out


def mem_limited(values, drop, adapter=None):
    """Гра вичерпувала пам'ять (підкачка): текстури й стрімінг на drop рівнів нижче, але не нижче
    «середніх» (1): «низькі» в UE — малий пул стрімінгу, текстури довантажуються пізно й розмито."""
    if not drop:
        return values
    out = dict(values)
    if str(getattr(adapter, "engine", "")).startswith("generic"):
        return _mem_limited_generic(values, drop, adapter)
    for k, v in values.items():
        name = k.split(".", 1)[-1].lower()
        if "texture" in name or name == "streamingquality":
            try:
                n = int(float(v))
                out[k] = str(max(min(1, n), n - drop))
            except (TypeError, ValueError):
                pass
    return out


def mem_render(values, k, device=None):
    """0.96: текстури нижче не зменшили пік відеопам'яті (mem_ineffective) — масштаб рендеру на k кроків нижче
    (RES_SCALES; не нижче 50 %, у тихому режимі 1440×900 — не нижче 720p). Повертає (значення, нотатка або "")."""
    out = dict(values)
    lo = RES_SCALES[-1]
    dev = device or {}
    if dev.get("quiet_res") and dev.get("res"):
        try:
            lo = max(lo, int(-(-C.QUIET_MIN_RENDER_H * 100 // int(dev["res"][1]))))
        except (TypeError, ValueError, IndexError):
            pass
    note = ""
    for key in RENDER_KEYS:
        if key not in out or out[key] is None:
            continue
        try:
            cur = float(out[key])
        except (TypeError, ValueError):
            continue
        lower = [s for s in RES_SCALES if s < cur and s >= lo]
        if not lower:
            continue
        new = lower[min(max(1, int(k)), len(lower)) - 1]
        out[key] = str(new) if isinstance(out[key], str) else new
        note = f"Відеопам'ять: текстури не допомогли — масштаб рендеру {int(cur)} → {new} %"
    return out, note


def nearest_level(values, ladder):
    """Сходинка драбини, найближча до поточних налаштувань гри (None — не порівняти)."""
    best, best_d = None, None
    for i, st in enumerate(ladder):
        common = [k for k in st if k in values]
        if not common:
            continue
        d = 0.0
        for k in common:
            try:
                diff = abs(float(st[k]) - float(values[k]))
            except (TypeError, ValueError):
                diff = 0.0 if str(st[k]) == str(values[k]) else 1.0
            d += diff / 15.0 if "Resolution" in k or k == "scale" else diff
        if best_d is None or d < best_d - 1e-9:
            best, best_d = i, d
    return best


# ------------------------------------------------------------------ main

def find_install(args):
    own = os.environ.get("AUTOFPS_INSTALL")          # гра не з бібліотеки Steam (Nexus / Game Pass)
    if own and os.path.isdir(own):
        return own
    env = os.environ.get("STEAM_COMPAT_INSTALL_PATH")
    if env and os.path.isdir(env):
        return env
    for a in args:
        m = re.search(r"(.*/steamapps/common/[^/]+)", a)
        if m and os.path.isdir(m.group(1)):
            return m.group(1)
    return None


def find_compat(appid):
    own = os.environ.get("AUTOFPS_COMPAT")
    if own:
        return own
    env = os.environ.get("STEAM_COMPAT_DATA_PATH")
    if env:
        return env
    return os.path.join(C.HOME, ".local/share/Steam/steamapps/compatdata", appid)


def _windows_game(compat, args=()):
    """Гра через Proton: префікс уже є або в команді запуску є proton / .exe (на першому запуску
    Proton створює pfx уже після старту обгортки). Гра Xbox через Nexus (AUTOFPS_COMPAT) — завжди Windows:
    на першому запуску префікса ще немає, а в команді лише скрипт Nexus (0.92)."""
    if os.environ.get("AUTOFPS_COMPAT"):
        return True
    if os.path.isdir(os.path.join(compat, "pfx")):
        return True
    return any(os.path.basename(str(a)) == "proton" or str(a).lower().endswith(".exe") for a in args or ())


def _why_not_found(appid, compat, install=None, args=()):
    """Зрозуміла причина, чому файл графіки не знайдено, і що зробити користувачу."""
    try:
        if install and UnrealAdapter.detect(install):
            f = UnrealForceAdapter(install, compat, {})
            f.appid = str(appid)
            ok, why = f.allowed(lambda *_a: None) if f.locate() else (True, "")
            if not ok:                   # Unreal без GameUserSettings.ini, а команди Engine.ini вимкнено
                return ("ue_force_off", "Гра тримає графіку у власному сейві, а задавати її командами рушія в "
                        f"Engine.ini для цієї гри вимкнено ({why}). Підбираю лише FPS")
    except Exception:  # noqa: BLE001
        pass
    if _encrypted_settings(compat):
        return ("settings_encrypted", "Гра шифрує свій файл графіки — змінити його не можна. Підбираю FPS, "
                "а з FSR 4 Lite (вкладка FSR 4) — і роздільність рендеру")
    try:
        import generic_settings as G
        k = G.known_path(compat, appid)
        if k:
            if not os.path.isfile(k[1]):
                return ("settings_not_created",
                        "Гра ще не створила файл налаштувань. Зайди в налаштування графіки гри, "
                        "зміни будь-що, вийди з гри — з наступного запуску AutoFPS підбере графіку")
            return ("settings_unreadable", "Файл налаштувань гри має невідомий формат — "
                    "натисни «Зібрати діагностику» і надішли розробнику")
    except Exception:  # noqa: BLE001
        pass
    try:
        import generic_settings as G
        if _windows_game(compat, args) and any(str(p).startswith("pfx:") for p in G.db_paths(appid)):
            if not (os.path.isdir(os.path.join(compat, "pfx")) and G._db_files(compat, install, appid)):
                return ("settings_not_created", "Гра ще не створила файл налаштувань (перший запуск) — "
                        "з наступного запуску AutoFPS підбере графіку")
            return ("settings_unreadable", "Файл налаштувань гри є, але формат невідомий — "
                    "натисни «Зібрати діагностику» і надішли розробнику")
    except Exception:  # noqa: BLE001
        pass
    if not _windows_game(compat, args):
        return ("native_unsupported", "Нативна Linux-версія гри: її файл налаштувань графіки ще не "
                "підтримується (або гра ще не зберегла налаштування). Натисни «Повідомити про "
                "проблему» — додам; поки працює підбір FPS")
    return ("unsupported", "Файл налаштувань графіки не знайдено (можливо, гра ще не зберегла "
            "налаштування). Перевіряю знову при кожному запуску; поки працює лише підбір FPS")


def pick_adapter(appid, entry, install, compat, device, log=print):
    """Адаптер файлу графіки гри (той самий вибір і при запуску, і при негайному поверненні) або None."""
    adapter = None
    ue_force_off = False
    for A in ADAPTERS:
        same = (A.engine, "unreal_force") if A.engine == "unreal" else (A.engine,)
        if entry.get("engine") in (None, "unknown", "opti_ratio") + same and A.detect(install):
            adapter = A(install, compat, device)
            adapter.appid = appid
            break
    if adapter and adapter.engine == "unreal" and not adapter.locate():
        # 0.99.11: Unreal без GameUserSettings.ini (графіка в сейві гри — Romeo is a Dead Man) — команди рушія
        # в Engine.ini; це важливіше за запасну роздільність рендеру FSR 4 (OptiRatioAdapter)
        f = UnrealForceAdapter(install, compat, device)
        f.appid = appid
        if f.locate():
            ok, why = f.allowed(log)
            if ok:
                adapter = f
                log(f"графіка: {appid} — {f.NOTE}")
            else:
                adapter, ue_force_off = None, True   # загальний пошук не потрібен (знайшов би наш же Engine.ini)
                log(f"графіка: {appid} — команди рушія в Engine.ini вимкнено ({why})")
    if adapter and adapter.engine == "unity":
        # Багато Unity-ігор мають власні налаштування (ключі PlayerPrefs ShadowQuality_h…,
        # JSON у LocalLow) і ігнорують загальний «рівень якості» — тоді керуємо ними
        try:
            import generic_settings as G
            cached = (entry.get("generic_fmt"), entry.get("config")) if entry.get("generic_fmt") else None
            g = G.GenericAdapter.find(install, compat, device, cached)
            if g and len(g._settings_of(g.fmt_cls(g.cfg))) >= 4:
                adapter = g
                adapter.appid = appid
                entry["generic_fmt"] = g.fmt_name
        except Exception as e:  # noqa: BLE001
            log(f"unity custom settings: {e!r}")
    if not adapter and not ue_force_off:
        try:
            import generic_settings as G
            cached = (entry.get("generic_fmt"), entry.get("config")) if entry.get("generic_fmt") else None
            adapter = G.GenericAdapter.find(install, compat, device, cached)
            if adapter:
                adapter.appid = appid
                entry["generic_fmt"] = adapter.fmt_name
        except Exception as e:  # noqa: BLE001
            log(f"generic settings: {e!r}")
            adapter = None
    if not adapter:
        # графіку гри змінити не можна, але FSR 4 через OptiScaler — підбираємо роздільність рендеру
        try:
            a = OptiRatioAdapter(install, compat, device)
            a.appid = appid
            import hlx as H
            if H.upscale_mode(appid)[0] != "game":
                log(f"графіка: {appid} — режим апскейлера вибрано вручну, роздільність рендеру не підбираю")
            elif a.locate():
                adapter = a
                log(f"графіка: {appid} — файл гри недоступний, підбираю роздільність рендеру FSR 4")
        except Exception as e:  # noqa: BLE001
            log(f"opti ratio: {e!r}")
    return adapter


def _game_files(adapter, cfg, entry):
    """Файли гри, які ми могли змінити: файл графіки, накладки, Engine.ini поруч, сейв налаштувань."""
    out = [cfg]
    try:
        if hasattr(adapter, "overlays"):
            out += adapter.overlays(cfg)
    except Exception:  # noqa: BLE001
        pass
    out += [p for p in (entry.get("overlay_original") or {}) if p not in out]
    if getattr(adapter, "engine", "") == "unreal":
        out.append(os.path.join(os.path.dirname(cfg), "Engine.ini"))
        try:
            sav = adapter.settings_sav(cfg)
            if sav:
                out.append(sav)
        except Exception:  # noqa: BLE001
            pass
    # 1.0.2 (рев'ю-2 №1, №2): змінений нами сейв і невідновлені файли — за збереженими шляхами, навіть якщо пошук
    # їх більше не знаходить
    for p in [entry.get("sav_path")] + list(entry.get("restore_left") or []):
        if p and str(p) not in out and os.path.isfile(str(p)):
            out.append(str(p))
    return out


def _compat_of(appid, entry):
    """Префікс гри без оточення обгортки: з шляху файлу графіки (ігри Nexus мають свій), інакше compatdata."""
    cfg = str(entry.get("config") or "")
    if "/pfx/" in cfg:
        return cfg.split("/pfx/")[0]
    return os.path.join(C.HOME, ".local/share/Steam/steamapps/compatdata", str(appid))


def restore_now(appid, entry, device=None, log=print):
    """Оригінальна графіка гри ОДРАЗУ (1.0: «Повернути все» і «Підготувати до видалення»), а не з наступного
    запуску. Гра має бути не запущена. entry (запис tune.json) оновлюється на місці.
    Повертає (True, "") або (False, причина українською) — тоді лишається restore_pending (з наступного запуску)."""
    appid = str(appid)
    if not entry.get("applied_values"):
        return True, ""
    if entry.get("engine") == "opti_ratio":
        # лише роздільність рендеру OptiScaler (файли гри не чіпали): override прибрати, якщо FSR 4 ще стоїть;
        # прибраний FSR 4 забрав OptiScaler.ini разом з ним
        try:
            import hlx as H
            g = H.load_game(appid)
            if g.get("files") and g.get("enabled") and g.get("route") == "scaler":
                H.set_ratio(appid, 0)
        except Exception as e:  # noqa: BLE001
            return False, f"не вдалося прибрати роздільність рендеру FSR 4 ({e})"
        _mark_restored(entry)
        return True, ""
    if entry.get("engine") == "unreal_force":
        # графіку задавав лише наш блок в Engine.ini (сейв гри не чіпали) — прибрати блок і «лише читання»
        cfg = str(entry.get("config") or "")
        C.unlock_files(entry.pop("locked", []))
        try:
            if cfg:
                write_force_block(cfg, None)
                C.unlock_files([cfg])
        except Exception as e:  # noqa: BLE001
            return False, f"не вдалося прибрати команди з Engine.ini ({e})"
        _mark_restored(entry)
        drop_backups([cfg] if cfg else [])
        log(f"{appid}: команди графіки в Engine.ini прибрано одразу")
        return True, ""
    install = entry.get("install") or ""
    if not install or not os.path.isdir(install):
        return False, "теки гри немає (гру видалено або карта пам'яті вийнята)"
    compat = _compat_of(appid, entry)
    device = device or C.detect_device()
    adapter = pick_adapter(appid, entry, install, compat, device, log)
    if adapter is None:
        return False, "не знайшов файл налаштувань гри"
    adapter.entry = entry
    adapter.force_ok = False                 # блок примусової графіки в Engine.ini — геть
    cfg = adapter.locate() or entry.get("config")
    if not cfg or (adapter.engine != "opti_ratio" and not os.path.isfile(cfg)):
        return False, "файлу налаштувань гри немає"
    if os.path.basename(cfg).lower() == "user.reg" and S.prefix_busy(compat):
        # Wine тримає реєстр у пам'яті й перезапише user.reg при виході — повернемо з наступного запуску
        return False, "Proton цієї гри ще працює (реєстр зайнятий)"
    C.unlock_files(entry.pop("locked", []))
    files = _game_files(adapter, cfg, entry)
    C.unlock_files([p for p in files if os.path.isfile(p)])
    try:
        failed = restore_files(adapter, cfg, entry, log)
    except Exception as e:  # noqa: BLE001
        return False, f"не вдалося записати файл налаштувань ({e})"
    C.unlock_files([p for p in files if os.path.isfile(p)])
    if failed:
        return False, _mark_partial(entry, failed, files)
    _mark_restored(entry)
    drop_backups(files)
    log(f"{appid}: оригінальні налаштування графіки повернуто одразу")
    return True, ""


def _pkey(path):
    """Шлях для порівняння (restore_left ↔ шляхи адаптера); мітки без шляху («сейв налаштувань») — як є."""
    p = str(path)
    return os.path.normcase(os.path.normpath(p)) if ("/" in p or os.sep in p) else p


def restore_files(adapter, cfg, entry, log=print):
    """Строге повернення оригіналу (1.0.2). [] — повернуто все; інакше — невідновлені файли (резервні копії
    лишаються, restore_pending теж). Основний файл не записався — копія з резервної (*.autofps.bak), а решта
    змінених нами файлів (Engine.ini з блоком, сейв, накладки з копією) — невідновлені. Без копії (чи блок
    у файлі пошкоджений) — виняток: не повернуто нічого."""
    # 1.0.2 (рев'ю-2 №3): повторна спроба — лише файли, які минулого разу не повернулися (restore_left); уже
    # повернуті не перезаписуємо (гравець міг відтоді змінити графіку в меню гри)
    only = {_pkey(p) for p in entry.get("restore_left") or []}
    adapter._restore_only = only or None
    try:
        adapter.restore(cfg, restore_source(entry))
        return []
    except RestoreIncomplete as e:
        log(f"оригінал повернуто не повністю — {e}")
        return list(e.files)
    except Exception as e:  # noqa: BLE001
        bak = cfg + BAK
        if isinstance(e, C.BlockDamaged) or os.path.basename(cfg).lower() == "user.reg" or not os.path.isfile(bak) \
                or (only and _pkey(cfg) not in only):
            raise
        S.copy_atomic(bak, cfg)              # копія файлу до першого запису AutoFPS
        log(f"оригінал повернуто з резервної копії ({e!r})")
        rest = []
        for p in _game_files(adapter, cfg, entry)[1:]:
            if os.path.basename(p).lower() == "engine.ini":
                try:
                    dirty = bool(read_force_block(p, strict=True))
                except Exception:  # noqa: BLE001
                    dirty = True
            else:
                dirty = os.path.isfile(p + BAK)
            if dirty and p not in rest:
                rest.append(p)
        return rest


def _mark_partial(entry, failed, files, drop=True):
    """Оригінал повернуто не в усі файли: restore_pending лишається (повторимо з наступного запуску), applied_values —
    теж; резервні копії прибираємо лише для повернутих файлів (drop). Повертає причину українською."""
    left = [str(p) for p in failed]
    entry.update(restore_pending=True, restore_left=left,
                 note="Оригінал повернуто не повністю — решту поверну з наступного запуску")
    if drop:
        drop_backups([p for p in files if p not in left])
    why = "не вдалося повернути " + ", ".join(os.path.basename(p) or p for p in left)
    damaged = [p for p in left if _block_damaged(p)]
    if damaged:
        # 1.0.2 (рев'ю-2 №3): зламані позначки нашого блоку самі не «полагодяться» — потрібна рука гравця
        why = (f"{', '.join(os.path.basename(p) for p in damaged)}: позначки блоку AutoFPS пошкоджено — сам файл не "
               "чіпаю. Відкрий його й видали рядки блоку AutoFPS вручну (або видали файл — гра створить новий)")
        entry["note"] = "Оригінал повернуто не повністю — " + why
    return why


def _block_damaged(path):
    """Engine.ini з непарними маркерами нашого блоку (C.BlockDamaged) — відкат сам його не виправить."""
    if os.path.basename(str(path)).lower() != "engine.ini" or not os.path.isfile(str(path)):
        return False
    try:
        lines = S.read_lines(path)[0]
        C.check_block(lines, FORCE_BEGIN, FORCE_END, path)
    except C.BlockDamaged:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _mark_restored(entry):
    entry.update(restore_pending=False, disabled=True, note="Повернуто оригінальні налаштування гри")
    for k in ("applied_values", "applied_level", "rule_lock", "locked", "restore_left"):
        entry.pop(k, None)


def _restore_when_off(appid, device=None, log=print):
    """Автопідбір графіки вимкнено, а повернення оригіналу чекає (restore_pending) — повернути (гра ще не стартувала),
    сам підбір не запускаємо."""
    device = device or C.detect_device()
    tune = C.load_json(C.TUNE_FILE, {})
    entry = tune.get(f"{appid}:{device['id']}")
    if not isinstance(entry, dict) or not entry.get("restore_pending"):
        return
    if entry.get("applied_values"):
        ok, why = restore_now(appid, entry, device, log)
    else:
        ok, why = True, ""
    if ok:
        _mark_restored(entry)
        log(f"{appid}: автопідбір вимкнено — оригінал графіки повернуто")
    else:
        log(f"{appid}: автопідбір вимкнено, оригінал не повернуто ({why}) — спробую наступного запуску")
    C.save_json(C.TUNE_FILE, tune)


def run(appid, args, device=None, log=print):
    settings = C.settings_for(appid)          # загальні + окремі налаштування цієї гри
    if appid in ("", "0"):
        return
    if not settings.get("autotune", True):
        _restore_when_off(appid, device, log)  # 1.0.2 (рев'ю-2 №3): «Повернути оригінал» — і з вимкненим підбором
        return
    device = device or C.detect_device()
    # роздільність гри, вибрана в AutoFPS (Steam «Game resolution»): графіка підбирається під неї
    res = C.load_json(os.path.join(C.CFG_DIR, "resolution.json"), {}).get(str(appid))
    if res and re.match(r"^\d+x\d+$", res):
        w, h = (int(x) for x in res.split("x"))
        device = dict(device, res=[w, h], res_override=True)
    else:
        qr = C.quiet_res_for(appid, settings)           # тихий режим: вимоглива гра — 1440×900
        if qr:
            w, h = (int(x) for x in qr.split("x"))
            device = dict(device, res=[w, h], res_override=True, quiet_res=True)
            log(f"тихий режим: вимоглива гра — вихід {w}×{h}, рендер не нижче {C.QUIET_MIN_RENDER_H}p")
    tune = C.load_json(C.TUNE_FILE, {})
    key = f"{appid}:{device['id']}"
    entry = tune.setdefault(key, {"level": device["start_level"]})

    install = find_install(args) or entry.get("install")
    if not install:
        entry["note"] = "Не знайшов теку гри — перевір, що гра запускається через Steam з параметром AutoFPS"
        entry["reason"] = "no_install"
        C.save_json(C.TUNE_FILE, tune)
        return
    entry["install"] = install
    compat = find_compat(appid)

    adapter = pick_adapter(appid, entry, install, compat, device, log)
    if entry.get("engine") == "unreal_force" and getattr(adapter, "engine", "") != "unreal_force":
        # команди рушія в Engine.ini більше не діють (гра створила GameUserSettings.ini або урок після падіння /
        # правило їх вимкнули) — наш блок і «лише читання» прибрати
        # 1.0.2: двоетапно — спершу прибрати й перевірити старий блок; не вдалося — адаптер і стан не міняємо
        # (старий шлях config лишається, force_migrate — ознака незавершеного переходу), повторимо наступного запуску
        cfg0 = str(entry.get("config") or "")
        locked0 = entry.pop("locked", [])
        C.unlock_files(locked0)
        try:
            if cfg0 and write_force_block(cfg0, None):
                log(f"{appid}: команди графіки в Engine.ini прибрано")
            if cfg0 and read_force_block(cfg0):
                raise RuntimeError("блок AutoFPS досі в Engine.ini")
        except Exception as e:  # noqa: BLE001
            log(f"engine.ini force: {e!r} — перехід на інший спосіб графіки відкладено до наступного запуску")
            entry["force_migrate"] = getattr(adapter, "engine", "") or "unknown"
            if locked0:
                entry["locked"] = locked0        # перелік лишається — вимкнення підбору / гри їх розблокує
            entry["note"] = ("Не вдалося прибрати старі команди графіки з Engine.ini — спробую наступного запуску "
                             "(підбір графіки цього запуску пропущено)")
            C.save_json(C.TUNE_FILE, tune)
            return
        entry.pop("force_migrate", None)
        entry.pop("force_ini", None)
    if not adapter:
        # «unknown» не остаточне: на кожному запуску пробуємо знову (файл міг з'явитися)
        if entry.get("engine") in ("opti_ratio", "unreal_force"):
            for k in ("applied_level", "applied_values", "converged", "summary", "original", "restore_original"):
                entry.pop(k, None)
        entry["engine"] = "unknown"
        entry["checked_at"] = int(time.time())
        reason, note = _why_not_found(appid, compat, install, args)
        entry["reason"], entry["note"] = reason, note
        log(f"графіка: {reason} — {note}")
        C.save_json(C.TUNE_FILE, tune)
        return
    old_eng = entry.get("engine")
    if old_eng != adapter.engine and (old_eng in ("opti_ratio", "unreal_force") or adapter.engine == "unreal_force"):
        # раніше підбирали лише роздільність рендеру FSR 4 — прибрати наш override і почати заново;
        # Unreal ↔ команди Engine.ini (гра без / з GameUserSettings.ini) — інша драбина й інший оригінал
        if old_eng == "opti_ratio":
            try:
                import hlx as H
                if H.load_game(str(appid)).get("ratio") and entry.get("applied_values"):
                    H.set_ratio(str(appid), 0)
            except Exception as e:  # noqa: BLE001
                log(f"opti ratio → {adapter.engine}: {e!r}")
        for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "ineffective", "last", "original", "applied_values",
                  "applied_level", "start_scaled", "summary", "ladder_sig", "bound", "bound_vote",
                  "cpu_tried", "decision_note", "user_level", "write_failures", "pre_preset",
                  "restore_original"):
            entry.pop(k, None)
    entry["engine"] = adapter.engine
    if entry.pop("reason", None):
        entry.pop("note", None)          # файл знайшовся — стара причина вже неактуальна
    adapter.entry = entry
    # правила рушія (0.92): уроки інцидентів — трасування вимкнене, не вище за гравця, Engine.ini
    rules = rules_for(appid, install, compat, adapter, log)
    adapter.rules = rules
    scope = ""
    try:
        if rules is not None and rules.ctx:
            import engine_rules as ER
            scope = ER.scope_key(rules.ctx)
    except Exception as e:  # noqa: BLE001
        log(f"клас гри: {e!r}")
    if scope:
        entry["scope"] = scope           # 0.96: клас гри — для передбачення нових ігор того самого класу
    if rules is not None:
        # is True: "off" з правила античиту — теж непорожній рядок, але означає «не можна»
        if rules.flag("force_ini") is True and adapter.engine == "unreal" and not entry.get("force_ini"):
            entry["force_ini"] = True        # гра відновлює графіку зі свого сейва — з першого запуску
            log(f"{appid}: правило {', '.join(rules.ids)} — графіка через Engine.ini")
        adapter.force_ok = rule_allowed(appid, "force_ini", rules)[0]
        if rules.ids:
            log(f"{appid}: правила рушія — {', '.join(rules.ids)}")
    if getattr(adapter, "force_only", False):
        entry["force_ini"] = True            # Engine.ini з блоком — «лише читання» (плагін на старті не знімає)
    # файли, які ми минулого разу зробили «лише читання», — знову доступні для запису
    # (наш запис, відновлення оригіналу, безпечний режим)
    C.unlock_files(entry.pop("locked", []))

    cfg = adapter.locate()
    if not cfg:
        entry["note"] = ("Файл налаштувань ще не створено — зіграйте раз і вийдіть "
                         "через меню гри, далі підбір почнеться сам")
        entry.pop("applied_level", None)
        C.save_json(C.TUNE_FILE, tune)
        return
    entry["config"] = cfg
    ours = entry.get("applied_values") or {}
    if hasattr(adapter, "_extra_where"):
        # максимум кожного додаткового налаштування, що будь-коли стояв у файлі (стеля гри). Значення, які
        # записали МИ (applied_values), — не стеля гри: інакше стеля росла б від наших же записів
        xm = entry.setdefault("extra_max", {})
        for k, v in adapter.read(cfg).items():
            if k.startswith("x.") or (k.startswith("sg.") and k not in UE_KEYS):
                if k in ours and not changed_by_user({k: ours[k]}, {k: v}):
                    continue
                try:
                    xm[k] = max(int(float(v)), int(xm.get(k, xm.get(k.split(".", 1)[1], 0))))
                except ValueError:
                    pass
        adapter.extra_max = xm
    elif hasattr(adapter, "update_max"):
        try:
            adapter.update_max(entry.setdefault("extra_max", {}), ours=ours)
        except TypeError:                    # адаптер без параметра ours
            adapter.update_max(entry.setdefault("extra_max", {}))
    first_run = "original" not in entry and not entry.get("history")
    start_note = mem_note = ""
    if "original" not in entry:
        entry["original"] = adapter.read(cfg)
        if adapter.engine == "opti_ratio":
            entry["original"] = {"ratio": "1.50"}
        elif getattr(adapter, "force_only", False):
            entry["original"] = adapter.ceiling()    # налаштування гравця невідомі — стеля (портативні: «Середньо»)
        # перший підбір гри з перевіреним набором — старт з нього (стеля), а не з налаштувань гри за
        # замовчуванням; оригінал гравця зберігаємо для «Повернути оригінальні налаштування»
        pre = (C.game_preset(appid).get("graphics") or {})
        if pre.get("engine") == adapter.engine and os.environ.get("AUTOFPS_SAFE") != "1":
            known = set(getattr(adapter, "preset_keys", lambda: set())()) | set(entry["original"])
            vals = {k: str(v) for k, v in (pre.get("values") or {}).items() if k in known}
            if not getattr(adapter, "hlx_on", lambda: True)():
                vals.pop("aa", None)            # DLSS — лише коли вже стоїть FSR 4 Lite (додасться пізніше)
            if vals:
                try:
                    before = {k: entry["original"].get(k) for k in set(entry["original"]) | set(vals)}
                    adapter.write(cfg, dict(entry["original"], **vals))
                    entry["pre_preset"] = before
                    entry["original"] = adapter.read(cfg)
                    entry["preset"] = C.game_preset(appid).get("source", "")
                    log(f"{appid}: перевірений набір графіки — {adapter.describe(entry['original'])}")
                except Exception as e:  # noqa: BLE001
                    log(f"набір графіки: {e!r}")

    pre = (C.game_preset(appid).get("graphics") or {})
    pv = pre.get("values") or {}
    if pre.get("engine") == adapter.engine and "aa" in pv and "aa" not in entry["original"] \
            and getattr(adapter, "hlx_on", lambda: False)():
        entry.setdefault("pre_preset", {})["aa"] = None
        entry["original"]["aa"] = str(pv["aa"])

    if os.environ.get("AUTOFPS_SAFE") == "1":
        # безпечний режим (гра падала на старті): наші зміни графіки теж під підозрою —
        # повертаємо оригінал гри; підбір продовжиться, коли гру знову ввімкнуть у повний режим
        if entry.get("applied_values"):
            adapter.force_ok = False
            files = _game_files(adapter, cfg, entry)
            try:
                failed = restore_files(adapter, cfg, entry, log)
            except Exception as e:  # noqa: BLE001
                failed, files = [f"{cfg} ({e!r})"], None
            if failed:
                # 1.0.2: не все повернулось — applied_values лишаються, наступний безпечний запуск спробує знову.
                # Рев'ю-3 №5: перелік невідновлених (restore_left) — повтор не перепише вже повернуті файли; але
                # restore_pending не ставимо: підбір продовжиться, коли гру знову ввімкнуть у повний режим
                why = "оригінал повернуто не повністю — спробую наступного запуску"
                if files is not None:
                    pending = entry.get("restore_pending")
                    why = _mark_partial(entry, failed, files)
                    if not pending:
                        entry.pop("restore_pending", None)
                entry["note"] = f"Безпечний режим: {why}"
                log(f"безпечний режим — оригінал повернуто не повністю: {failed}")
            else:
                entry.pop("applied_values", None)
                entry.pop("restore_left", None)
                entry["note"] = "Безпечний режим: повернуто оригінальні налаштування гри"
                log("безпечний режим — повернуто оригінальні налаштування")
        entry.pop("applied_level", None)
        C.save_json(C.TUNE_FILE, tune)
        return
    if entry.get("restore_pending"):
        adapter.force_ok = False             # повернення: блок примусової графіки в Engine.ini — геть
        files = _game_files(adapter, cfg, entry)
        try:
            failed = restore_files(adapter, cfg, entry, log)
        except Exception as e:  # noqa: BLE001
            log(f"{appid}: оригінал не повернуто ({e!r}) — спробую наступного запуску")
            C.save_json(C.TUNE_FILE, tune)
            return
        if failed:
            log(f"{appid}: {_mark_partial(entry, failed, files)} — спробую наступного запуску")
            C.save_json(C.TUNE_FILE, tune)
            return
        entry.update(restore_pending=False, disabled=True,
                     note="Повернуто оригінальні налаштування гри")
        entry.pop("applied_values", None)
        entry.pop("applied_level", None)
        entry.pop("restore_left", None)
        drop_backups(files)                  # оригінал повернуто — резервні копії вже ні до чого
        C.save_json(C.TUNE_FILE, tune)
        return
    if entry.get("disabled"):
        entry.pop("applied_level", None)
        C.save_json(C.TUNE_FILE, tune)
        return

    # Користувач змінив графіку в меню гри.
    # За замовчуванням підбір триває (плагін повертає підібрані налаштування);
    # з увімкненим «Залишати мої ручні налаштування» — більше не чіпаємо гру.
    respect = bool(settings.get("respect_manual_graphics", False))
    manual_note = ""
    user_raised = False
    applied = entry.get("applied_values")
    if applied and changed_by_user(applied, adapter.read(cfg)):
        if respect:
            entry["user_override"] = True
        elif getattr(adapter, "ceiling_from_user", False):
            # RE Engine: максимуми невідомі, стеля — те, що ставив користувач. Підвищив у меню →
            # це нова стеля; підбір починається заново від неї (а не повертає стару низьку).
            # 1.0.2: знизив у меню (напр. текстури 0 через нестачу відеопам'яті) — теж нова стеля, нижча
            raised, lowered = user_ceiling_levels(entry, adapter.read(cfg), applied)
            if raised or lowered:
                for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "ineffective", "last",
                          "start_scaled", "track", "native_result", "lowres_done"):
                    entry.pop(k, None)
                manual_note = ("Ти підвищив графіку в меню — це нова стеля, підбираю від неї. " if raised else
                               "Ти знизив графіку в меню — це нова стеля, вище не підніму. ")
                if lowered:
                    log(f"{appid}: гравець знизив у меню {', '.join(lowered[:6])} — нова стеля")
            else:
                manual_note = "Графіку змінено в меню гри — повертаю підібрану. "
        elif rules is not None and rules.never_raise:
            # never-above-user (0.92): стеля — налаштування гравця. Підвищив у меню гри → це нова стеля
            # (інакше original, знятий один раз, назавжди тримав би графіку на старому рівні)
            # 1.0.2: знизив у меню нижче за стелю — теж нова стеля (інакше наступний запуск повернув би вище)
            raised, lowered = user_ceiling_rules(entry, adapter.read(cfg), applied, rules)
            if raised or lowered:
                entry.pop("converged", None)
                manual_note = ("Ти підвищив графіку в меню — це нова стеля, підбираю від неї. " if raised else
                               "Ти знизив графіку в меню — це нова стеля, вище не підніму. ")
                if raised:
                    log(f"{appid}: гравець підвищив у меню {', '.join(raised[:6])} — нова стеля")
                if lowered:
                    log(f"{appid}: гравець знизив у меню {', '.join(lowered[:6])} — нова стеля")
                user_raised = True
            else:
                manual_note = "Графіку змінено в меню гри — повертаю підібрану. "
        else:
            manual_note = "Графіку змінено в меню гри — повертаю підібрану. "
    if not respect:
        entry.pop("user_override", None)
    if entry.get("user_override"):
        entry.pop("applied_level", None)
        entry["note"] = "Графіку змінено в меню гри — залишаю твої налаштування"
        entry["summary"] = ""
        C.save_json(C.TUNE_FILE, tune)
        log(f"{appid}: ручні налаштування користувача, не чіпаю")
        return

    if "AUTOFPS_EXT_FG" in os.environ:
        # множник саме цього запуску, а не з минулої сесії (інакше ціль була б хибна:
        # напр. 47 ÷ 2 = 30 замість 47, коли Lossless уже вимкнено)
        settings = dict(settings, last_fg_mult=C.fg_multiplier_now(settings))
        log(f"генерація кадрів при запуску: ×{settings['last_fg_mult']}")
    game = C.load_json(C.GAMES_FILE, {}).get(str(appid))
    # тихий режим з MAKO: ціль 40 лише на екрані консолі з VRR (телевізор — своя логіка)
    target = C.quality_target(settings, dict(device, tv=True) if C.external_display() else device, game)
    # 0.96: приріст FPS на сходинку з ігор того самого рушія (поки в самої гри замало сходинок із замірами)
    ref_cond = {"quiet": C.quiet_for(settings, game),
                "res": "900p" if device.get("quiet_res") else "manual" if device.get("res_override") else "native"}
    eg = engine_gain(tune, adapter.engine, device["id"], key, ref_cond)
    if eg:
        entry["eng_gain"] = eg
    else:
        entry.pop("eng_gain", None)
    allow_low = bool(settings.get("lowres_for_quality", False))   # як у DEFAULT_SETTINGS main.py
    if not allow_low and entry.get("track") == "lowres":
        for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "ineffective", "last", "track",
                  "native_result", "lowres_done"):
            entry.pop(k, None)
    if entry.get("target") != target:
        # заміри FPS від цілі не залежать — лишаємо; межі «тягне / не тягне» — для нової цілі
        for k in ("failed", "ok", "rough", "converged", "native_result", "lowres_done"):
            entry.pop(k, None)
        hist = [h for h in entry.get("history") or [] if cond_ok(h, entry.get("cond"))]
        if hist:
            entry["level"] = predict_level(hist, target, int(entry.get("steps") or 12),
                                           int(entry.get("level", 0)), entry.get("eng_gain"))
            entry["level"] = max(int(entry["level"]), int(entry.get("user_level") or 0), int(entry.get("eco_min") or 0))
        entry["target"] = target

    scale = lowres_scale(device) if getattr(adapter, "lowres_supported", True) \
        and not device.get("res_override") else None
    track = entry.get("track", "native")
    last = entry.get("last")
    if last:
        bottleneck(entry, last, target)
    adapter.bound = entry.get("bound")
    if device.get("quiet_res") and track == "lowres":
        track = entry["track"] = "native"               # 900p уже нижча роздільність — без ≈HD поверх
    lowres_arg = scale if track == "lowres" else None
    ladder = build_ladder(adapter, entry["original"], lowres_arg, device, rules)
    # Стартова сходинка задана для 12-сходинкової драбини Unreal. У коротших (RE Engine — 4–8)
    # вона означала б «усе на мінімум» — масштабуємо пропорційно (один раз, до першого заміру).
    # Драбина змінилась (напр. увімкнено міст FSR 4 — з'явились кроки роздільності): підбір заново
    ladder_reset(entry, ladder_sig(ladder, device, entry), RE_FSR2_KEY in ladder[0])
    # сходинки змінились за того самого підпису (правило злило однакові, тихий режим обрізав рендер,
    # гра додала налаштування) — заміри лишаються, номери сходинок перераховуються за значеннями
    old_ladder = unpack_ladder(entry.get("ladder_vals"))
    legacy = entry.pop("legacy_len", None)
    if old_ladder is None and legacy and int(legacy) != len(ladder):
        # перший запуск 0.92 (підпис ще з довжиною): стара драбина — та сама, лише без правил рушія
        raw = build_ladder(adapter, entry["original"], lowres_arg, device, None)
        if len(raw) == int(legacy):
            old_ladder = raw
        else:
            for k in SIG_STATE:
                if k != "level":
                    entry.pop(k, None)           # не відновити — підбір заново, як до 0.92
    if old_ladder is not None and ladder_remap(entry, old_ladder, ladder):
        log(f"{appid}: драбина змінилась ({len(old_ladder)} → {len(ladder)} сходинок) — заміри збережено")
    user_lvl = nearest_level(entry["original"], ladder)
    if user_lvl is not None:
        entry["user_level"] = user_lvl
        if user_raised:
            entry["level"] = user_lvl           # нова стеля гравця — підбір від його налаштувань з меню
    if RE_FSR2_KEY in ladder[0] and not entry.get("start_scaled") and not entry.get("history"):
        # старт: найнижчий дозволений режим FSR за повних (портативних) налаштувань
        modes_n = sum(1 for st in ladder if all(st.get(k) == ladder[0].get(k) for k in ladder[0] if k != RE_FSR2_KEY))
        entry["level"] = max(0, modes_n - 1)
        entry.pop("last", None)
        entry["start_scaled"] = True
    if not entry.get("start_scaled") and not entry.get("history"):
        # старт — від того, що стоїть у меню гри (напр. ти виставив максимум і натиснув
        # «Підібрати заново»); не вдалося порівняти — типова стартова сходинка пристрою
        # старт — з налаштувань гравця (гра без плагіна виглядала б так само); знижуємо лише,
        # якщо FPS не дотягує до цілі. Не вдалося порівняти — типова сходинка пристрою
        entry["level"] = user_lvl if user_lvl is not None else first_guess(target, device, len(ladder))
        entry.pop("last", None)
        entry.pop("start_from_user", None)
        # 0.96: ігри того самого класу на цьому пристрої вже підібрано — старт з їхньої типової сходинки
        # (з поправкою на ціль), але не вище за налаштування гравця і не нижче за половину драбини
        cs = class_start(tune, scope, adapter.engine, device["id"], target, len(ladder), key, entry.get("eng_gain"))
        if cs is not None and cs > int(entry["level"]):   # лише ЗНИЖУЄ старт (рев'ю 0.96: не вище за first_guess)
            entry["level"] = cs
            start_note = (f"Стартую зі сходинки {cs + 1}/{len(ladder)} — так підібрано іграм класу "
                          f"{scope or adapter.engine} на цій консолі")
            log(f"{appid}: {start_note}")
    entry["start_scaled"] = True
    if first_run and not int(entry.get("mem_drop") or 0) and str(adapter.engine).startswith(("unreal", "swarm", "generic")) \
            and settings.get("autotune", True):
        # 0.96: ігри цього класу вже вичерпували відеопам'ять (GTT ~8 ГБ на 780M) — нова гра класу одразу з текстурами
        # на рівень нижче (обмеження — вчимося автоматично; повернення — як і раніше, після 3 довгих сесій без простою)
        other = class_mem(tune, appid, scope, adapter.engine, device["id"], key)
        if other:
            entry["mem_drop"] = 1
            entry["mem_class"] = {"t": int(time.time()), "from": other, "scope": scope or adapter.engine}
            mem_note = (f"Стартую з текстурами на рівень нижче: ігри рушія {scope or adapter.engine} "
                        "вичерпували відеопам'ять")
            log(f"{appid}: {mem_note} (гра {other})")
    entry["runs"] = int(entry.get("runs") or 0) + 1      # 0.96: лічильник запусків — терміни підозр (failed_sus)
    if ineffective_retest(entry):
        log(f"{appid}: «налаштування не впливають» — перевіряю заново")
    quiet = C.quiet_for(settings, game) != "off"
    level, note = decide(entry, target, len(ladder), max(int(entry.get("user_level") or 0), int(entry.get("eco_min") or 0)),
                         quiet=quiet, ladder=ladder)
    if adapter.engine == "opti_ratio" and "процесор" in (note or ""):
        note = ("FPS не залежить від роздільності рендеру — гра впирається в процесор (орди). "
                "Допоможе нижча дальність і ефекти в меню гри")

    # Підбір на повній роздільності завершено → чи не краще ≈HD з вищою графікою?
    if track == "native" and entry.get("converged") and not entry.get("ineffective") \
            and allow_low and scale and not entry.get("lowres_done"):
        nat = ladder[level]
        r_nat = adapter.rank(nat, ladder)
        min_gain = getattr(adapter, "lowres_min_gain", LOWRES_MIN_GAIN)
        if r_nat >= min_gain and adapter.res_scale(nat) >= scale + 15:
            entry["native_result"] = {"level": level, "rank": r_nat,
                                      "res": adapter.res_scale(nat), "note": note}
            for k in ("history", "failed", "ok", "rough", "edge_n", "measured", "parked", "limited_n", "skip_from", "no_skip", "converged", "last"):
                entry.pop(k, None)
            track = entry["track"] = "lowres"
            ladder = build_ladder(adapter, entry["original"], scale, device, rules)
            # ті самі налаштування на ≈HD гарантовано тягнуть ціль — далі підбір піде вгору
            level = min(len(ladder) - 1, r_nat)
            note = (f"На повній роздільності вийшло лише {r_nat + 1}-ю сходинкою — пробую рендер "
                    f"{scale}% (≈{LOWRES_HEIGHT}p) з вищою графікою")
        else:
            entry["lowres_done"] = True

    # Підбір на ≈HD завершено → порівняти з повною роздільністю й вибрати краще
    elif track == "lowres" and entry.get("converged") and not entry.get("lowres_done"):
        nat = entry.get("native_result") or {}
        gain = int(nat.get("rank", 0)) - adapter.rank(ladder[level], ladder)
        entry["lowres_done"] = True
        if gain >= getattr(adapter, "lowres_min_gain", LOWRES_MIN_GAIN) and not entry.get("ineffective"):
            note = (f"Рендер {scale}% (≈{LOWRES_HEIGHT}p): графіка на {gain} сходин. краща, ніж на "
                    f"повній роздільності при тих самих {target} FPS — лишаю так")
        else:
            entry.pop("track", None)
            track = "native"
            ladder = build_ladder(adapter, entry["original"], None, device, rules)
            level = max(0, min(int(nat.get("level", level)), len(ladder) - 1))
            entry["converged"] = True
            entry.pop("ineffective", None)
            note = (f"≈{LOWRES_HEIGHT}p дає замало виграшу ({max(gain, 0)} сходин.) — лишаю повну "
                    "роздільність. " + (nat.get("note") or ""))
        entry["decision_note"] = note

    prev_lvl = entry.get("applied_level")
    if prev_lvl is not None and level < int(prev_lvl) and bool(entry.get("lowres")) == (track == "lowres"):
        # підвищення графіки — окреме втручання: гра падала після підвищення → лишаємо як було
        ok_up, why_up, _w = rule_allowed(appid, "graphics_up", rules)
        if ok_up:
            mark_active(appid, "graphics_up", 1)
        else:
            level = max(0, min(int(prev_lvl), len(ladder) - 1))
            note = f"Графіку не підвищую ({why_up}). " + note
    drop_n = int(entry.get("mem_drop", 0) or 0)
    values = mem_limited(ladder[level], drop_n, adapter)
    # 0.96: чесно про відеопам'ять — mem_drop нічого не змінив (у гри немає ключів текстур / волосся / тіней):
    # mem_noop, і ні нотатки, ні тости не кажуть «текстури нижче»
    if drop_n and values == ladder[level]:
        entry["mem_noop"] = True
        if mem_note:
            mem_note = (f"Ігри рушія {scope or adapter.engine} вичерпували відеопам'ять, але налаштувань текстур, "
                        "які AutoFPS може знизити, у цій грі немає")
    else:
        entry.pop("mem_noop", None)
    if entry.get("mem_render"):
        # текстури не зменшили пік відеопам'яті (mem_ineffective) — масштаб рендеру на крок нижче
        values, rnote = mem_render(values, int(entry["mem_render"]), device)
        if rnote:
            mem_note = (mem_note + ". " if mem_note else "") + rnote
    pre = ". ".join(x for x in (start_note, mem_note) if x)
    if pre:
        note = f"{pre}. {note}"
    adapter.write(cfg, values)
    # перевірка запису: прочитати файл назад — чи справді в ньому те, що ми записали
    try:
        bad = write_mismatch(adapter.comparable(values), adapter.read(cfg))
    except Exception as e:  # noqa: BLE001
        bad = True
        log(f"{appid}: перевірка запису не вдалася: {e!r}")
    if bad:
        entry["write_failures"] = int(entry.get("write_failures", 0)) + 1
        log(f"{appid}: записані налаштування не збереглися у файлі (раз {entry['write_failures']})")
        if entry["write_failures"] >= 2:
            files = _game_files(adapter, cfg, entry)
            try:
                failed = restore_files(adapter, cfg, entry, log)
            except Exception as e:  # noqa: BLE001
                failed = [cfg]
                log(f"{appid}: оригінал не повернуто ({e!r})")
            entry.update(disabled=True, reason="write_failed",
                         note="Не вдається записати налаштування графіки в цю гру — повернуто "
                              "оригінал, підбір графіки вимкнено (FPS підбирається як і раніше)")
            entry.pop("applied_level", None)
            if failed:
                # 1.0.2: оригінал повернуто не скрізь — повторимо з наступного запуску (restore_pending)
                _mark_partial(entry, failed, files, drop=False)
            else:
                entry.pop("applied_values", None)
            C.save_json(C.TUNE_FILE, tune)
            return
    else:
        entry.pop("write_failures", None)
    rule_lock = bool(rules is not None and rules.flag("lock"))
    entry.pop("rule_lock", None)
    if (settings.get("lock_config", False) or entry.get("force_ini") or rule_lock) \
            and not getattr(adapter, "no_lock", False):
        # «лише читання»: гра не перезапише підібране (ні з меню, ні при виході, ні з хмари);
        # для ігор, що самі відновлюють графіку зі свого сейва (force_ini / перевірене правило гри), — завжди
        files = [cfg] + (adapter.overlays(cfg) if hasattr(adapter, "overlays") else [])
        locked = C.lock_files(files)
        if locked:
            entry["locked"] = locked
            if rule_lock:
                entry["rule_lock"] = True        # плагін на старті не знімає «лише читання» (main)
            log(f"{appid}: лише читання — " + ", ".join(os.path.basename(p) for p in locked))
    # 1.0.2: Engine.ini з блоком графіки write_force_block робить «лише читання» сам (force_default — у всіх іграх
    # Unreal, навіть без force_ini) — і його в перелік: вимкнення підбору / гри знімає «лише читання» з усього
    eng = force_locked_engine_ini(adapter, cfg)
    if eng and eng not in (entry.get("locked") or []):
        entry["locked"] = list(entry.get("locked") or []) + [eng]
    if getattr(adapter, "force_only", False):
        note = f"{adapter.NOTE}. {note}"
    elif adapter.comparable(values) == adapter.comparable(entry["original"]):
        # чесно: записано те саме, що вже стояло в грі — у грі нічого не зміниться
        note = "Графіку не змінено — твої налаштування гри вже на цьому рівні. " + note
    prev = entry.get("applied_values")
    entry.pop("restore_left", None)          # нові значення — перелік минулого незавершеного відкату вже не про них
    entry.update(level=level, applied_level=level, steps=len(ladder), lowres=(track == "lowres"),
                 note=manual_note + note, decision_note=note,
                 summary=adapter.describe(values),
                 applied_values=adapter.comparable(values),
                 changed=prev != adapter.comparable(values),
                 ladder_vals=pack_ladder(ladder))
    if rules is not None and rules.ids:
        entry["rules"] = list(rules.ids)
    else:
        entry.pop("rules", None)
    C.save_json(C.TUNE_FILE, tune)
    log(f"{appid}: {adapter.engine} сходинка {level + 1}/{len(ladder)} — {note}")


def tuning_now(appid, device=None):
    """Чи цей запуск — крок підбору графіки (тоді обгортка міряє без генерації кадрів)."""
    device = device or C.detect_device()
    e = C.load_json(C.TUNE_FILE, {}).get(f"{appid}:{device['id']}") or {}
    return bool(e.get("applied_level") is not None and not e.get("converged")
                and not e.get("ineffective") and not e.get("disabled")
                and not e.get("user_override") and not e.get("parked"))   # 1.0.4: на паузі — не крок підбору


def main():
    if len(sys.argv) < 2:
        return
    try:
        with C.tune_lock(C.TUNE_FILE, timeout=5.0):   # плагін не перетре tune.json посеред підбору (0.95)
            run(sys.argv[1], sys.argv[2:])
    except C.LockTimeout as e:
        # 1.0.2: без замка не пишемо (старий знімок перетер би новіші зміни плагіна) — підбір цього запуску пропущено
        print(f"autotune: tune.json зайнятий ({e}) — підбір графіки цього запуску пропущено")
    except Exception as e:  # гру запускаємо за будь-яких умов
        print(f"autotune error: {e!r}")
    try:
        os.makedirs(C.CACHE_DIR, exist_ok=True)
        with open(os.path.join(C.CACHE_DIR, "tuning_now"), "w") as f:
            f.write("1" if tuning_now(sys.argv[1]) else "0")
    except Exception as e:  # noqa: BLE001
        print(f"tuning flag error: {e!r}")


if __name__ == "__main__":
    main()
