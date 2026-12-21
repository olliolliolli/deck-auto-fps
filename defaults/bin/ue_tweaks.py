#!/usr/bin/env python3
"""Твік Engine.ini для ігор на Unreal Engine 5 (Steam Deck / Legion Go S).

Додає в [SystemSettings] блок команд, які знижують підвисання (кеш шейдерів/PSO) і трохи
полегшують найдорожчі ефекти UE5 без помітного погіршення картинки на екрані портативки.
Блок позначено маркерами AutoFPS — його легко прибрати (вимкнути твік або «Повернути оригінал»).
Рядки, які користувач уже має в Engine.ini, не перезаписуються.

Шлях: steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser/AppData/Local/<Проєкт>/Saved/Config/
       Windows|WinGDK/Engine.ini (поруч з GameUserSettings.ini)

  ue_tweaks.py apply  <appid> [args гри…]   — додати/оновити (або прибрати, якщо твік вимкнено)
  ue_tweaks.py remove <appid>               — прибрати
"""
import glob
import mmap
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
import autotune as T  # noqa: E402
import safe_io as S  # noqa: E402

BEGIN = "; >>> AutoFPS UE5 tweak (remove this block or turn the tweak off in AutoFPS) >>>"
END = "; <<< AutoFPS UE5 tweak <<<"
STATE_FILE = os.path.join(C.CFG_DIR, "ue_tweaks.json")

# лише значення, які не дорожчі за «низькі» налаштування рушія — твік ніколи не підвищує навантаження
TWEAKS = [
    # підвисання: кеш і попередня компіляція шейдерів/PSO
    ("r.ShaderPipelineCache.Enabled", "1"),
    ("r.PSOPrecaching", "1"),
    ("r.CreateShadersOnLoad", "1"),
    # D3D12.PSO.DiskCache / DriverOptimizedDiskCache прибрано (0.86): під vkd3d-proton свій кеш, а файли
    # *.ushaderprecache від попереднього запуску збігались із падіннями EXODUS
    # рівніший час кадру
    ("r.OneFrameThreadLag", "1"),
    # дешеві ефекти, яких на 7–8" екрані майже не видно
    ("r.MotionBlurQuality", "0"),
    ("r.SceneColorFringeQuality", "0"),
    ("r.VolumetricFog.GridPixelSize", "16"),
    ("r.VolumetricFog.GridSizeZ", "64"),
    ("r.VolumetricFog.HistoryMissSupersampleCount", "2"),
    ("r.SkyAtmosphere.FastSkyLUT", "1"),
    ("r.SkyAtmosphere.AerialPerspectiveLUT.FastApplyOnOpaque", "1"),
    # UE5: Nanite і відбиття Lumen трохи грубші — найбільший виграш на APU
    ("r.Nanite.MaxPixelsPerEdge", "2"),
    ("r.Lumen.Reflections.DownsampleFactor", "2"),
    # Lumen для портативки — лише команди, які Epic у «Lumen Performance Guide» називає
    # безпечними для зниження вартості, або які пройшли перевірку на Legion Go S:
    #  * відбиття на рослинності не трасуються («significant performance win» за Epic)
    ("r.Lumen.Reflections.MaxRoughnessToTraceForFoliage", "0"),
    #  * трасуються лише гладкі поверхні (за замовчуванням 0.4)
    ("r.Lumen.Reflections.MaxRoughnessToTraceClamp", "0.3"),
    #  * рідший final gather (перевірено: Ninja Gaiden 2 Black працює)
    ("r.Lumen.ScreenProbeGather.DownsampleFactor", "32"),
    #  * без трасування окремих distance field мешів (перевірено на Legion)
    ("r.Lumen.TraceMeshSDFs", "0"),
    #  * освітлення поверхневого кешу оновлюється рідше (частка кешу за кадр)
    ("r.LumenScene.DirectLighting.UpdateFactor", "64"),
    ("r.LumenScene.Radiosity.UpdateFactor", "128"),
    #  * Lumen паралельно з рештою кадру (async compute — AMD RDNA це вміє)
    ("r.LumenScene.Lighting.AsyncCompute", "1"),
    ("r.Lumen.DiffuseIndirect.AsyncCompute", "1"),
    ("r.Lumen.Reflections.AsyncCompute", "1"),
]
# НЕ додавати (зупиняли рендер / fatal error у Ninja Gaiden 2 Black на Legion):
# r.Lumen.ScreenProbeGather.TracingOctahedronResolution, r.LumenScene.Radiosity.ProbeSpacing,
# r.LumenScene.Radiosity.HemisphereProbeResolution, r.Lumen.Reflections.Allow=0


UE5_MARKERS = [
    "Engine/Plugins/NNE",                          # Neural Network Engine — з UE 5.2
    "Engine/Binaries/ThirdParty/MsQuic",           # UE5
]


def is_ue5(install):
    """UE5 — за рядком версії рушія в *-Shipping.exe (результат кешується)."""
    exes = glob.glob(os.path.join(install, "*", "Binaries", "Win64", "*Shipping*.exe")) + \
        glob.glob(os.path.join(install, "*", "Binaries", "WinGDK", "*Shipping*.exe"))
    if not exes:
        return False
    # теки, які є лише в UE5 (рядок версії в exe буває зашифрований/змінений, як у LEGO Batman)
    for m in UE5_MARKERS:
        if glob.glob(os.path.join(install, m)):
            return True
    state = C.load_json(STATE_FILE, {})
    cache = state.setdefault("_ue5", {})
    for exe in exes:
        try:
            st = os.stat(exe)
        except OSError:
            continue
        key = f"{exe}:{st.st_size}:{int(st.st_mtime)}"
        if key in cache:
            if cache[key]:
                return True
            continue
        found = False
        try:
            with open(exe, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                found = m.find(b"++UE5+") >= 0 or m.find("++UE5+".encode("utf-16-le")) >= 0
        except (OSError, ValueError):
            pass
        prune_ue5_cache(cache, keep=exe)
        cache[key] = found
        C.save_json(STATE_FILE, state)
        if found:
            return True
    return False


def prune_ue5_cache(cache, keep=None):
    """Кеш «exe → UE5?» не росте без меж (1.0): прибрати записи старих версій exe (оновлення гри міняє розмір /
    час) і exe, яких уже немає (гру видалено). keep — exe, для якого зараз додамо свіжий запис."""
    gone = 0
    for k in list(cache):
        exe = k.rsplit(":", 2)[0]
        if exe == keep or not os.path.isfile(exe):
            cache.pop(k, None)
            gone += 1
    return gone


def engine_ini(install, compat):
    """Engine.ini поруч з GameUserSettings.ini гри (тека з'являється після першого запуску). Гра без
    GameUserSettings.ini (графіка в сейві — Romeo is a Dead Man) — Saved/Config/Windows/Engine.ini її проєкту,
    той самий файл, куди autotune пише команди графіки (обидва блоки живуть поруч)."""
    gus = T.UnrealAdapter(install, compat, {}).locate()
    if gus:
        return os.path.join(os.path.dirname(gus), "Engine.ini")
    return T.UnrealForceAdapter(install, compat, {}).locate()


def _strip_block(lines, begin=BEGIN, end=END, path=""):
    """Рядки без нашого блоку. 1.0.2: маркери непарні — C.BlockDamaged (файл не змінюємо: без кінцевого маркера
    решта Engine.ini гравця зникла б разом з блоком)."""
    try:
        C.check_block(lines, begin, end, path)
    except C.BlockDamaged as e:
        print(f"увага: {e}")
        raise
    out, skip = [], False
    for ln in lines:
        s = ln.strip()
        if s == begin:
            skip = True
            continue
        if skip and s == end:
            skip = False
            continue
        if not skip:
            out.append(ln)
    return out


def _write(path, lines, lock=False, fmt=None):
    """Атомарний запис (те саме кодування й кінці рядків). lock=True — лише для Engine.ini: файл лишається
    «лише для читання», бо деякі ігри (Ninja Gaiden 2 Black) видаляють чи переписують Engine.ini при запуску,
    і тоді твік і примусова графіка не діяли б (Wine не дає грі змінити такий файл). boot.config Unity
    ніколи не блокуємо (1.0: раніше лишався 0444 назавжди, навіть після «Повернути все»)."""
    C.unlock_files([path])
    S.write_lines(path, lines, fmt)
    if lock:
        C.lock_files([path])


def _read(path):
    """(рядки з «\\n», формат файлу) — формат зберігає BOM / CRLF / байти не-UTF-8 для запису назад."""
    return S.read_lines(path)


def _locked(path):
    try:
        return not (os.stat(path).st_mode & 0o200)
    except OSError:
        return False


def remove_from(path, begin=BEGIN, end=END, keep_lock=False):
    """keep_lock — не змінювати «лише читання» (файл блокує твік UE5 / примусова графіка)."""
    if not path or not os.path.isfile(path):
        return False
    was = _locked(path)
    lines, fmt = _read(path)
    new = _strip_block(lines, begin, end, path)
    if new == lines:
        if not keep_lock:
            C.unlock_files([path])
        return False
    _write(path, new, lock=keep_lock and was, fmt=fmt)
    return True


def apply_to(path, tweaks=None, begin=BEGIN, end=END, lock=True):
    tweaks = TWEAKS if tweaks is None else tweaks
    lines, fmt = [], None
    if os.path.isfile(path):
        lines, fmt = _read(path)
    nl = "\n"                                # CRLF файлу повертає формат при записі
    lines = _strip_block(lines, begin, end, path)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += nl
    own = {ln.split("=", 1)[0].strip().lower() for ln in lines if "=" in ln and not ln.lstrip().startswith(";")}
    add = [(k, v) for k, v in tweaks if k.lower() not in own]
    if not add:
        if os.path.isfile(path):
            _write(path, lines, lock=lock, fmt=fmt)   # наш старий блок міг бути — прибрано
        return 0
    block = [begin + nl] + [f"{k}={v}{nl}" for k, v in add] + [end + nl]
    sec = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "[systemsettings]"), None)
    if sec is None:
        if lines and lines[-1].strip():
            lines.append(nl)
        lines += ["[SystemSettings]" + nl] + block
    else:
        lines[sec + 1:sec + 1] = block
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write(path, lines, lock=lock, fmt=fmt)
    return len(add)


def _exit_crash(d):
    """Звіт UE написано під час виходу з гри (CrashContext: IsRequestingExit=true) — це не падіння в грі."""
    for p in glob.glob(os.path.join(d, "CrashContext.runtime-xml")):
        try:
            with open(p, encoding="utf-8", errors="ignore") as f:
                text = f.read(200000)
        except OSError:
            continue
        m = re.search(r"<IsRequestingExit>\s*(\w+)\s*</IsRequestingExit>", text)
        if m and m.group(1).lower() in ("true", "1"):
            return True
    return False


EARLY_S = 300      # падіння в перші 5 хв — завжди падіння (пізніше — лише якщо звіт не з виходу з гри)


def find_crash(path, started, ended=None):
    """Новий звіт UECC у Saved/Crashes за сесію: тека або None. ended (0.92, з last_exit.json обгортки) — кінець
    сесії: тоді рахуються й падіння пізніше перших 5 хв, крім звітів, написаних на виході з гри."""
    norm = (path or "").replace("\\", "/")
    i = norm.find("/Saved/")
    if i < 0:
        return None
    crashes = os.path.join(norm[:i], "Saved", "Crashes")
    hi = float(ended) + 30 if ended else float(started) + EARLY_S
    new = []
    for d in glob.glob(os.path.join(crashes, "*")):
        try:
            t = os.path.getmtime(d)
        except OSError:
            continue
        if not os.path.isdir(d) or not (float(started) - 2 <= t <= hi):
            continue
        if t > float(started) + EARLY_S and _exit_crash(d):
            continue                         # UE під Proton часто «падає» на виході — це не через нас
        new.append((t, d))
    return min(new)[1] if new else None


def crash_check(appid, started, log=print, ended=None):
    """Гра на Unreal упала (новий звіт у Saved/Crashes) після нашого твіку — вимкнути твік для неї.
    Wine-падіння не дають coredump, а UE завжди пише звіт UECC-* у теку Crashes."""
    state = C.load_json(STATE_FILE, {})
    e = state.get(str(appid)) or {}
    path = e.get("path") or ""
    if not e.get("applied") or not path or int(e.get("t", 0)) < float(started) - 180:
        return False
    d = find_crash(path, started, ended)
    if not d:
        return False
    try:
        remove_from(path, keep_lock=_keep_lock(appid, path=path))
    except C.BlockDamaged as ex:          # 1.0.2: файл не чіпаємо, але твік для гри однаково вимикаємо
        log(f"UE5 твік: {ex}")
    e.update(applied=False, crashed=int(time.time()), crash_dir=os.path.basename(d))
    state[str(appid)] = e
    C.save_json(STATE_FILE, state)
    log(f"UE5 твік: гра {appid} упала з ним ({os.path.basename(d)}) — для неї вимкнено")
    return True


def session_crash(appid, started, ended=None, install=None):
    """Для уроків (main._lessons_end): чи гра Unreal упала за сесію — за звітом UECC поруч з Engine.ini."""
    e = C.load_json(STATE_FILE, {}).get(str(appid)) or {}
    path = e.get("path") or ""
    install = install or e.get("install") or ""
    if not path and install:
        try:
            path = engine_ini(install, T.find_compat(str(appid))) or ""
        except Exception:  # noqa: BLE001
            path = ""
    return bool(path and find_crash(path, started, ended))


def _rules(appid, install, compat):
    try:
        import engine_rules as ER
        return ER, ER.for_game(str(appid), install, compat, adapter="unreal")
    except Exception:  # noqa: BLE001 — без правил усе як до 0.92
        return None, None


def _keep_lock(appid, rules=None, path=None):
    """Engine.ini цієї гри тримає «лише читання» примусова графіка (force_ini) — не знімати (P0-3, 0.92).
    0.99.11: блок графіки autotune тепер у всіх іграх Unreal — він сам у файлі означає «тримати»."""
    if rules is not None and rules.flag("keep_engine_ini_lock"):
        return True
    if path and T.read_force_block(path):
        return True
    tune = C.load_json(C.TUNE_FILE, {})
    return any(k.split(":")[0] == str(appid) and isinstance(e, dict) and e.get("force_ini")
               for k, e in tune.items())


def run_ue(cmd, appid, args, log=print):
    settings = C.settings_for(str(appid))
    state = C.load_json(STATE_FILE, {})
    entry = state.get(str(appid), {})
    install = T.find_install(args) or entry.get("install")
    if not install:
        return
    compat = T.find_compat(str(appid))
    path = engine_ini(install, compat) or entry.get("path")
    ER, rules = _rules(appid, install, compat)
    why_off = ""
    want = cmd == "apply" and settings.get("ue5_tweak", True) and not entry.get("restore_pending") \
        and not entry.get("crashed")
    if want and ER is not None:
        want, why_off, _watch = ER.allowed(str(appid), "ue5_tweak", rules.ctx, rules)
    if not want:
        # вимкнений твік не знімає «лише читання» з Engine.ini, який тримає примусова графіка (P0-3)
        if remove_from(path, keep_lock=_keep_lock(appid, rules, path)):
            log(f"UE5 твік: прибрано з {path}" + (" (гра падала з ним)" if entry.get("crashed") else "")
                + (f" ({why_off})" if why_off else ""))
        if str(appid) in state:
            state[str(appid)].update(applied=False, restore_pending=False)
            C.save_json(STATE_FILE, state)
        return
    if not T.UnrealAdapter.detect(install) or not is_ue5(install):
        return
    state = C.load_json(STATE_FILE, {})       # is_ue5 міг оновити кеш
    if not path:
        state[str(appid)] = {"install": install, "applied": False,
                             "note": "Engine.ini з'явиться після першого запуску — твік додам наступного разу"}
        C.save_json(STATE_FILE, state)
        log("UE5 твік: тека налаштувань гри ще не створена — наступного запуску")
        return
    prev = state.get(str(appid), {})
    if prev.get("applied") and prev.get("path") == path and not os.path.isfile(path):
        log("UE5 твік: гра видалила Engine.ini після минулого запуску — тепер файл лише для читання")
    n = apply_to(path, rules.filter_tweaks(TWEAKS) if rules is not None else TWEAKS, lock=True)
    state[str(appid)] = {"install": install, "path": path, "applied": True, "lines": n, "t": int(time.time()),
                         "locked": True}
    C.save_json(STATE_FILE, state)
    if ER is not None and n:
        ER.mark(str(appid), "ue5_tweak", 1)      # 1, не кількість рядків: інакше зміна набору — хибна підозра
    log(f"UE5 твік: {n} параметрів у {path}")


# ------------------------------------------------------------------ Unity: <Гра>_Data/boot.config

UNITY_TWEAKS = [
    ("gfx-enable-gfx-jobs", "1"),          # рендер-команди готуються в кількох потоках
    ("gfx-enable-native-gfx-jobs", "1"),
    ("gfx-disable-mt-rendering", "0"),     # окремий потік рендера (деякі ігри його вимикають)
    ("wait-for-native-debugger", "0"),
]
UNITY_STATE = os.path.join(C.CFG_DIR, "unity_tweaks.json")


def unity_boot_configs(install):
    return [p for p in glob.glob(os.path.join(install, "*_Data", "boot.config"))
            if os.path.isfile(os.path.join(os.path.dirname(p), "..", "UnityPlayer.dll"))
            or glob.glob(os.path.join(os.path.dirname(p), "Managed")) or glob.glob(os.path.join(os.path.dirname(p), "il2cpp_data"))]


def unity_apply(path, saved):
    """saved — {ключ: оригінальне значення або None}; повертає кількість змінених ключів."""
    lines, fmt = _read(path)
    nl = "\n"                                # CRLF файлу повертає формат при записі
    idx = {ln.split("=", 1)[0].strip(): i for i, ln in enumerate(lines) if "=" in ln}
    changed = 0
    for k, v in UNITY_TWEAKS:
        if k in idx:
            cur = lines[idx[k]].split("=", 1)[1].strip()
            if cur == v:
                continue
            saved.setdefault(k, cur)
            lines[idx[k]] = f"{k}={v}{nl}"
        else:
            saved.setdefault(k, None)
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += nl
            lines.append(f"{k}={v}{nl}")
        changed += 1
    if changed:
        _write(path, lines, lock=False, fmt=fmt)
    elif _locked(path):
        C.unlock_files([path])               # блок від версій до 1.0 — boot.config знову з правом запису
    return changed


def unity_restore(path, saved):
    """Повернути boot.config і зняти «лише читання» (до 1.0 файл лишався заблокованим)."""
    if not os.path.isfile(path):
        return False
    if not saved:
        was = _locked(path)
        C.unlock_files([path])
        return was
    lines, fmt = _read(path)
    out = []
    for ln in lines:
        k = ln.split("=", 1)[0].strip() if "=" in ln else None
        if k in saved:
            if saved[k] is None:
                continue
            ln = f"{k}={saved[k]}\n"
        out.append(ln)
    _write(path, out, lock=False, fmt=fmt)
    return True


def run_unity(cmd, appid, args, log=print):
    settings = C.settings_for(str(appid))         # загальні + окремі налаштування гри (0.92)
    state = C.load_json(UNITY_STATE, {})
    entry = state.get(str(appid), {})
    install = T.find_install(args) or entry.get("install")
    if not install:
        return
    want = cmd == "apply" and settings.get("unity_tweak", True) and not entry.get("restore_pending")
    if want and C.game_facts(str(appid)).get("ac"):
        want = False                       # античит: файли гри не змінюємо
    if want:
        _er, rules = _rules(appid, install, T.find_compat(str(appid)))
        if rules is not None and rules.flag("unity_tweak") in ("off", "risk_only"):
            want = False                   # правило рушія (античит за маркерами в теці гри)
    files = entry.get("files", {})
    if not want:
        for path, saved in files.items():
            if unity_restore(path, saved):
                log(f"Unity твік: прибрано з {path}")
        if entry:
            state[str(appid)] = {"install": install, "files": {}, "applied": False}
            C.save_json(UNITY_STATE, state)
        return
    cfgs = unity_boot_configs(install)
    if not cfgs:
        return
    total = 0
    for path in cfgs:
        saved = files.setdefault(path, {})
        total += unity_apply(path, saved)
    state[str(appid)] = {"install": install, "files": files, "applied": True, "t": int(time.time())}
    C.save_json(UNITY_STATE, state)
    log(f"Unity твік: boot.config готовий ({total} змін)")


# ------------------------------------------------------------------ «Чиста картинка» (Unreal 4/5)

CLEAN_BEGIN = "; >>> AutoFPS clean picture (remove this block or turn it off in AutoFPS) >>>"
CLEAN_END = "; <<< AutoFPS clean picture <<<"
CLEAN = [
    ("r.MotionBlurQuality", "0"),              # розмиття руху
    ("r.DefaultFeature.MotionBlur", "0"),
    ("r.SceneColorFringeQuality", "0"),        # хроматична аберація
    ("r.Tonemapper.GrainQuantization", "0"),   # зернистість
    ("r.FilmGrain", "0"),
    ("r.Tonemapper.Quality", "0"),             # віньєтка (і залишки зерна)
]


def run_clean(cmd, appid, args, log=print):
    """Без розмиття руху, зерна, хроматичної аберації й віньєтки — окремий блок в Engine.ini.
    Ігри з античитом не чіпаємо (зміна Engine.ini там може вважатись модифікацією)."""
    settings = C.settings_for(str(appid))
    install = T.find_install(args)
    if not install or not T.UnrealAdapter.detect(install):
        return
    compat = T.find_compat(str(appid))
    path = engine_ini(install, compat)
    if not path:
        return
    import fsr_common as F
    ac = F.has_anticheat(install) or C.game_facts(appid).get("ac")
    why = ""
    ER, rules = None, None
    want = cmd == "apply" and settings.get("clean_picture", False) and not ac
    if want:
        ER, rules = _rules(appid, install, compat)
        if ER is not None:
            want, why, _w = ER.allowed(str(appid), "clean_picture", rules.ctx, rules)
    if not want:
        if remove_from(path, CLEAN_BEGIN, CLEAN_END, keep_lock=True):
            log("чиста картинка: прибрано" + (f" (античит {ac})" if ac else f" ({why})" if why else ""))
        return
    n = apply_to(path, rules.filter_tweaks(CLEAN) if rules is not None else CLEAN,
                 CLEAN_BEGIN, CLEAN_END, lock=_locked(path))
    if ER is not None and n:
        ER.mark(str(appid), "clean_picture", 1)
    log(f"чиста картинка: {n} параметрів у {path}")


def run(cmd, appid, args, log=print):
    for fn in (run_clean, run_ue, run_unity):    # спершу чиста картинка: блок UE5 не дублює її ключі
        try:
            fn(cmd, appid, args, log)
        except Exception as e:  # noqa: BLE001
            log(f"{fn.__name__}: {e}")


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("apply", "remove"):
        print(__doc__)
        return 1
    appid = sys.argv[2]
    if not re.match(r"^\d+$", appid):
        return 0
    run(sys.argv[1], appid, sys.argv[3:])
    return 0


if __name__ == "__main__":
    sys.exit(main())
