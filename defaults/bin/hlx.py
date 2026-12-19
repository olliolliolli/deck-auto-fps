#!/usr/bin/env python3
"""HLX FSR 4 Lite (HelixSR, github.com/lonewolf0622/HelixSR) — FSR 4.1.2 Lite (INT8) для RDNA2/3.

Як у HelixSR-Decky (MIT), але в AutoFPS:
  • direct — у грі є окрема amd_fidelityfx_upscaler_dx12.dll з FFX API (FSR 3.1): оригінал лишається
    поруч як *.amd.dll (HLX передає йому роботу як запасний шлях), на її місці — HLX. У грі вибрати FSR.
  • scaler — у грі DLSS / XeSS / FSR 2 / монолітна amd_fidelityfx_dx12.dll: OptiScaler зі збірки
    HelixSR (dxgi.dll + тека OptiScaler/ з HLX). У грі вибрати DLSS (або FSR).
  • Capcom (RE Engine) з FSR 3.1 — direct + REFramework (лише dinput8.dll з nightly praydog):
    без нього HLX у цих іграх падає на старті.
Файли беремо з офіційного релізу (перевірка sha256 від GitHub), або з уже перевіреного пакета
HelixSR-Decky, якщо він є на пристрої. Сторонній код з архіву не виконується.

Запуск: hlx.py ensure <appid>   — перед грою (з обгортки), друкує DLL=/METHOD=/LL=
        hlx.py suspend <appid>  — безпечний режим: прибрати файли з гри, лишити увімкненим
"""
import glob
import json
import mmap
import os
import re
import shutil
import sys
import threading
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
try:
    import fcntl  # noqa: E402
except ImportError:                      # Windows (тести) — лише замок у межах процесу
    fcntl = None
import fsr_common as F  # noqa: E402

REPO = "lonewolf0622/HelixSR"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_TTL = 6 * 3600
# перевірені релізи: sha256 архіву і самої бібліотеки HLX (з HelixSR-Decky 0.1.53)
KNOWN = {
    "3.4.1": {"sha256": "31ab3fcee0aa385712c123c6717dc579c60aeaeff40f705dbe91753f96ac46da",
              "size": 294792182,
              "dll": "8b3def5f363e3221c484ef6d196360c4695ac0ea66c02d8a88c26f51fc63fc94"},
}
DLL = "amd_fidelityfx_upscaler_dx12.dll"
AMD_COPY = "amd_fidelityfx_upscaler_dx12.amd.dll"
HLX_REL = "HLX-FSR4/" + DLL
SCALER = "helixsr-scaler/"
MAGIC = b"HLXFSR4D"
FFX_EXPORTS = (b"ffxCreateContext", b"ffxDestroyContext", b"ffxDispatch", b"ffxQuery")
# вхід для OptiScaler: DLSS / XeSS / FSR 2 / FSR 3.1 одним файлом
SCALER_INPUTS = {"nvngx_dlss.dll", "libxess.dll", "ffx_fsr2_api_x64.dll", "ffx_fsr2_api_dx12_x64.dll",
                 "amd_fidelityfx_dx12.dll", "sl.interposer.dll"}
# Capcom (RE Engine) з FSR 3.1, де HLX без REFramework падає (перевірено HelixSR) + решта RE Engine.
# 0.92: рішення — за правилом re-engine-reframework (рушій за re_chunk_000.pak); список — лише запас,
# якщо правила не завантажились
REF_GAMES = {"3764200", "2246340", "3357650", "2638890", "2054970"}
PROXY = {"1174180": "winmm.dll"}          # RDR2: dxgi.dll не вантажиться
# ігри, де «direct» дає звичайний AMD FSR 3.1, а не HLX (перевірено: Control 03.12 — «requested: AMD's original»)
PREFER_SCALER = {"3669870"}
# FSR 4 через міст Vulkan→DX12 (vkd3d-proton); LatencyFlex (за замовчуванням з Reflex-входом) на APU,
# що впирається в ліміт живлення, ще й тримає чергу GPU короткою — без нього більше FPS
VK_INI = {"Upscalers.VulkanUpscaler": "ffx_12", "fakenvapi.ForceReflex": "1"}


def scaler_has_vk(pkg):
    """Збірка OptiScaler HelixSR уміє міст Vulkan→DX12 (рядок у бінарнику)."""
    try:
        with open(os.path.join(pkg, SCALER, "OptiScaler.dll"), "rb") as f:
            data = f.read()
        return b"ffx_12" in data and b"Vulkan w/Dx12" in data
    except OSError:
        return False


SCALER_INI = {"Upscalers.Dx12Upscaler": "ffx", "FSR.UpscalerIndex": "0",   # 0 = HLX, 1 = рідний AMD
              "Menu.UseHQFont": "false", "Log.LogToFile": "true", "Log.LogLevel": "2"}
MARK = "AUTOFPS_HLX.json"
class Busy(RuntimeError):
    """Файли FSR 4 саме змінює інший процес AutoFPS (меню / обгортка гри)."""


class _GameLock:
    """Замок змін файлів гри й пакета: потоки плагіна (RLock) і процеси (flock на файлі в теці HLX) —
    меню плагіна і обгортка гри (hlx.py ensure) не міняють ті самі файли одночасно.
    Як operation_lock у HelixSR-Decky; повторний вхід у тому самому потоці дозволено."""

    def __init__(self):
        self.r = threading.RLock()
        self.depth, self.fd = 0, None

    def acquire(self, wait=None):
        if not self.r.acquire(timeout=-1 if wait is None else max(0.0, wait)):
            raise Busy("файли FSR 4 зараз змінює AutoFPS")
        try:
            if self.depth == 0 and fcntl is not None:
                os.makedirs(root(), exist_ok=True)
                fd = os.open(os.path.join(root(), ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
                deadline = None if wait is None else time.monotonic() + wait
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | (0 if deadline is None else fcntl.LOCK_NB))
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            os.close(fd)
                            raise Busy("файли FSR 4 зараз змінює AutoFPS")
                        time.sleep(0.2)
                self.fd = fd
            self.depth += 1
        except BaseException:
            self.r.release()
            raise

    def release(self):
        self.depth -= 1
        if self.depth == 0 and self.fd is not None:
            fd, self.fd = self.fd, None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        self.r.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


LOCK = _GameLock()                           # install / remove / прибирання / заміна пакета — по черзі
NET = threading.RLock()                      # завантаження (300 МБ) — без міжпроцесного замка
SKIP_DIRS = {"optiscaler", "__installer", "redist", "_commonredist"}
# файли/теки, які ставлять інші моди FSR (як у HelixSR manager.py) — поверх них не ставимо
FOREIGN = ("dxgi.dll", "winmm.dll", "version.dll", "OptiScaler.ini", "fakenvapi.dll", "nvngx.dll")
TMP = ".autofps.tmp"


# ------------------------------------------------------------------ шляхи й стан

def root():
    return os.path.join(C.HOME, ".local", "share", "autofps", "hlx")


def state_file():
    return os.path.join(C.CFG_DIR, "hlx.json")


def game_file(appid):
    return os.path.join(C.CFG_DIR, "hlx_games", f"{appid}.json")


def load_game(appid):
    return C.load_json(game_file(appid), {})


def save_game(appid, g):
    C.save_json(game_file(appid), g)


def _vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def has_magic(path):
    try:
        with open(path, "rb") as f:
            f.seek(-24, os.SEEK_END)
            return f.read(8) == MAGIC
    except OSError:
        return False


def package(ver):
    return os.path.join(root(), re.sub(r"[^0-9.]", "", ver))


def installed_version():
    best = None
    for d in glob.glob(os.path.join(root(), "*")):
        ver = os.path.basename(d)
        if re.fullmatch(r"\d+\.\d+\.\d+", ver) and has_magic(os.path.join(d, HLX_REL)) and \
                os.path.isfile(os.path.join(d, SCALER, "OptiScaler.dll")):
            if best is None or _vt(ver) > _vt(best):
                best = ver
    return best


# ------------------------------------------------------------------ оновлення

def check_latest(force=False):
    """Останній реліз HelixSR (кеш 6 год). {version, url, sha256, size, checked_at, error}."""
    st = C.load_json(state_file(), {})
    lat = st.get("latest") or {}
    if not force and time.time() - lat.get("checked_at", 0) < CHECK_TTL:
        return lat
    try:
        rel = json.loads(F.http_get(API_LATEST, timeout=20))
        tag = rel.get("tag_name", "")
        ver = tag.lstrip("v")
        asset = next((a for a in rel.get("assets", []) if a.get("name") == f"HelixSR-{ver}.zip"), None)
        if not re.fullmatch(r"\d+\.\d+\.\d+", ver) or not asset or rel.get("prerelease") or rel.get("draft"):
            raise RuntimeError(f"у релізі {tag} немає HelixSR-{ver}.zip")
        d = str(asset.get("digest") or "")
        lat = {"version": ver, "url": asset["browser_download_url"], "size": int(asset.get("size") or 0),
               "sha256": d.split(":", 1)[1] if d.startswith("sha256:") else "",
               "checked_at": time.time(), "error": ""}
    except Exception as e:  # noqa: BLE001
        lat = dict(lat, checked_at=time.time(), error=str(e)[:200])
    st["latest"] = lat
    C.save_json(state_file(), st)
    return lat


def update_available():
    lat = check_latest()
    cur = installed_version()
    return bool(lat.get("version")) and (cur is None or _vt(lat["version"]) > _vt(cur))


def _helixsr_packages(ver=None):
    """Уже перевірені пакети HelixSR-Decky (тієї ж версії; None — будь-якої) — без завантаження 300 МБ."""
    sf = os.path.join(C.HOME, "homebrew", "settings", "HelixSR-Decky", "settings.json")
    out = []
    for p in (C.load_json(sf, {}).get("variant_packages_v1") or {}).values():
        if isinstance(p, dict) and (ver is None or p.get("version") == ver) and os.path.isdir(p.get("path", "")) \
                and re.fullmatch(r"\d+\.\d+\.\d+", str(p.get("version", ""))):
            out.append(p)
    return sorted(out, key=lambda p: _vt(p["version"]), reverse=True)


def _wanted(name):
    return name.startswith("HLX-FSR4/") or name.startswith(SCALER) or name in ("LICENSE", "THIRD_PARTY_NOTICES.md")


REQUIRED = (HLX_REL, SCALER + "OptiScaler.dll", SCALER + "OptiScaler.ini")


def _finish(tmp, ver, log):
    for rel in REQUIRED:                                  # неповний архів / пакет — не пакет
        p = os.path.join(tmp, rel)
        if not os.path.isfile(p) or os.path.getsize(p) == 0:
            raise RuntimeError(f"у пакеті HLX FSR 4 бракує {rel}")
    if not has_magic(os.path.join(tmp, HLX_REL)):
        raise RuntimeError("у пакеті немає готової бібліотеки HLX FSR 4")
    known = KNOWN.get(ver, {}).get("dll")
    if known and F.sha256(os.path.join(tmp, HLX_REL)) != known:
        raise RuntimeError("контрольна сума HLX FSR 4 не збігається з перевіреною")
    dest = package(ver)
    with LOCK:                                            # обгортка гри саме не копіює з пакета
        old = dest + ".old"
        shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(dest):
            os.replace(dest, old)                         # обрив між двома replace — старий пакет у .old
        try:
            os.replace(tmp, dest)
        except OSError:
            if os.path.isdir(old):
                os.replace(old, dest)
            raise
        shutil.rmtree(old, ignore_errors=True)
        for d in glob.glob(os.path.join(root(), "*")):   # старі версії більше не потрібні
            if d != dest and re.fullmatch(r"\d+\.\d+\.\d+", os.path.basename(d)):
                shutil.rmtree(d, ignore_errors=True)
    st = C.load_json(state_file(), {})
    st["installed"] = ver
    C.save_json(state_file(), st)
    log(f"HLX FSR 4 Lite {ver} готовий")
    return ver


def _import(pkg, ver, log):
    known = KNOWN.get(ver, {}).get("sha256")
    if known and pkg.get("release_sha256") and pkg["release_sha256"] != known:
        raise RuntimeError("пакет HelixSR зібрано з іншого (перевиданого) архіву")
    tmp = package(ver) + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    files = pkg.get("files") or {}
    for rel, sha in files.items():
        if not _wanted(rel):
            continue
        src = os.path.join(pkg["path"], rel)
        if not os.path.isfile(src) or F.sha256(src) != sha:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError(f"пакет HelixSR змінено: {rel}")
        dst = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    log(f"HLX FSR 4 Lite {ver}: узято перевірений пакет HelixSR-Decky")
    return _finish(tmp, ver, log)


def download(log=print):
    """Найновіший HLX FSR 4 Lite → ~/.local/share/autofps/hlx/<версія>. Повертає версію."""
    with NET:
        return _download(log)


def _download(log=print):
    lat = check_latest(force=True)
    ver = lat.get("version") or installed_version()
    if not ver:
        raise RuntimeError(lat.get("error") or "немає даних про реліз HelixSR")
    if installed_version() == ver:
        return ver
    os.makedirs(root(), exist_ok=True)
    for pkg in _helixsr_packages(ver):
        try:
            return _import(pkg, ver, log)
        except Exception as e:  # noqa: BLE001
            log(f"пакет HelixSR-Decky не підійшов: {e}")
    known = KNOWN.get(ver, {})
    want_sha = lat.get("sha256") or known.get("sha256")
    if not want_sha:
        raise RuntimeError("GitHub не дав контрольну суму релізу — не встановлюю неперевірене")
    if known.get("sha256") and lat.get("sha256") and known["sha256"] != lat["sha256"]:
        raise RuntimeError(f"архів HelixSR {ver} перевидано — контрольна сума не та, що перевірена")
    size = int(lat.get("size") or known.get("size") or 0)
    cache = os.path.join(C.HOME, ".cache", "autofps")
    os.makedirs(cache, exist_ok=True)
    arc = os.path.join(cache, f"HelixSR-{ver}.zip")
    for p in glob.glob(os.path.join(cache, "HelixSR-*.zip.part")):
        if p != arc + ".part":
            os.remove(p)                                  # недокачаний архів старої версії
    have = os.path.getsize(arc + ".part") if os.path.isfile(arc + ".part") else 0
    need = (size or 300 << 20) * 1.6 - have
    if shutil.disk_usage(cache).free < need:
        raise RuntimeError(f"мало місця: потрібно ~{need / 2**20:.0f} МБ на внутрішньому диску")
    tmp = package(ver) + ".tmp"
    try:
        log(f"завантажую HelixSR {ver} (~{(size or 300 << 20) / 2**20:.0f} МБ)")
        # обрив (Wi-Fi, сон, вивантаження плагіна) лишає .part — наступна спроба докачує
        F.download_verified(lat.get("url") or f"https://github.com/{REPO}/releases/download/v{ver}/HelixSR-{ver}.zip",
                            arc, size, want_sha, timeout=3600, log=log)
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(arc) as z:
            for rel, info in F.zip_members(z, _wanted):
                dst = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(info) as src, open(dst, "xb") as out:     # CRC перевіряє zipfile при читанні
                    shutil.copyfileobj(src, out, 1 << 20)
        return _finish(tmp, ver, log)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if os.path.exists(arc):
            os.remove(arc)                                # перевірений архів розпаковано — не потрібен


# ------------------------------------------------------------------ аналіз гри

def _ffx_api(path):
    """Окрема бібліотека FSR 3.1 з FFX API (не монолітна, не HLX)."""
    if has_magic(path):
        return False
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return all(m.find(e) >= 0 for e in FFX_EXPORTS)
    except (OSError, ValueError):
        return False


VK_MARKERS = ("amd_fidelityfx_vk.dll", "ffx_fsr2_api_vk_x64.dll")
DX12_MARKERS = ("amd_fidelityfx_dx12.dll", "amd_fidelityfx_upscaler_dx12.dll", "ffx_fsr2_api_dx12_x64.dll",
                "d3d12core.dll", "d3d12sdklayers.dll")


def vulkan_only(install, appid=""):
    """Гра на Vulkan без DX12: FSR 4 Lite (HLX) — лише для DX12. Факти PCGW, інакше файли гри."""
    f = C.game_facts(appid) if appid else {}
    if any("12" in str(x) for x in (f.get("dx") or [])):
        return False                             # PCGW: гра має DX12 — не Vulkan-only
    if f.get("vk") and f.get("dx"):
        return True
    vk = dx = False
    for _r, low in _scan(install, depth=4):
        vk = vk or any(m in low for m in VK_MARKERS) or any(n.endswith("_vulkan.dll") for n in low)
        dx = dx or any(m in low for m in DX12_MARKERS)
    return vk and not dx


def _scan(install, depth=9):
    """[(тека, {імена файлів у нижньому регістрі: справжнє ім'я})] без службових тек."""
    base = install.rstrip("/").count("/")
    for r, dirs, files in os.walk(install):
        if r.count("/") - base >= depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.lower().endswith("mod files")]
        yield r, {f.lower(): f for f in files}


def steam_busy(appid, install):
    """Steam саме оновлює/завантажує гру — файли гри зараз чіпати не можна."""
    lib = os.path.dirname(os.path.dirname(install.rstrip("/")))
    dl = os.path.join(lib, "downloading", str(appid))
    if os.path.isdir(dl) and any(os.scandir(dl)):
        return "Steam завантажує оновлення гри"
    acf = os.path.join(lib, f"appmanifest_{appid}.acf")
    m = re.search(r'"StateFlags"\s+"(\d+)"', C.read_text(acf) or "")
    if m and int(m.group(1)) != 4:
        return "гра не повністю встановлена або оновлюється в Steam"
    return ""


def prefers_scaler(appid):
    """OptiScaler замість «direct»: відомі ігри + вибір гравця в HelixSR-Decky (route_preferences)."""
    if str(appid) in PREFER_SCALER:
        return True
    sf = os.path.join(C.HOME, "homebrew", "settings", "HelixSR-Decky", "settings.json")
    prefs = dict(C.load_json(state_file(), {}).get("route_preferences") or {})
    prefs.update(C.load_json(sf, {}).get("route_preferences") or {})
    return prefs.get(f"steam:{appid}") == "optiscaler"


def needs_ref(appid, install, route="direct"):
    """REFramework (dinput8.dll) разом із HLX direct: за правилом рушія re-engine-reframework (будь-яка гра
    на RE Engine), а не за списком. Правила не завантажились — старий список REF_GAMES."""
    try:
        import engine_rules as ER
        if ER.rules_ok():
            ctx = ER.context(str(appid), install or None, route=route, scan_ue=False)   # exe UE не читаємо
            return bool(ER.for_game(str(appid), ctx=ctx).flag("hlx_ref"))
    except Exception:  # noqa: BLE001
        pass
    return str(appid) in REF_GAMES


def _lesson_ok(appid, var):
    """Уроки падінь цієї гри (engine_rules): (можна, чому). Без правил античиту — їх веде сам hlx."""
    try:
        import engine_rules as ER
        ok, why, _w = ER.allowed(str(appid), var)
        return ok, why
    except Exception:  # noqa: BLE001
        return True, ""


def assess(appid, install, name=""):
    """Що можна зробити з грою. route: direct | scaler | None (why — чому ні)."""
    appid = str(appid)
    res = {"route": None, "why": "", "dir": "", "proxy": "", "ref": False, "helixsr": False,
           "anticheat": "", "engine": "generic"}
    if not install or not os.path.isdir(install):
        res["why"] = "теку гри не знайдено (гру не встановлено?)"
        return res
    ac = F.has_anticheat(install) or C.game_facts(appid).get("ac") or ""
    res["engine"] = F.detect_engine(install)
    if vulkan_only(install, appid):
        # Vulkan: HLX FSR 4 Lite лише для DX12 — міст OptiScaler HelixSR Vulkan→DX12 (VulkanUpscaler=ffx_12)
        if C.game_facts(appid).get("dx"):
            res["why"] = ("гра має і DirectX 11, і Vulkan — FSR 4 Lite не ставлю (у DX11 міст не діє). "
                          "Якщо в меню гри є DX12 — перемкни, і FSR 4 стане звичайним шляхом")
            return res
        inputs = any((SCALER_INPUTS | {"amd_fidelityfx_vk.dll"}) & set(low) for _r, low in _scan(install, depth=4))
        if not inputs:
            res["why"] = "Vulkan-гра без FSR / DLSS / XeSS — FSR 4 нема що підмінити"
            return res
        res.update(route="scaler", vk=True, dir=F.find_target(appid, install, name), proxy="dxgi.dll")
        if ac:
            res["anticheat"] = str(ac)
            res["why"] = AC_WARN.format(ac=ac)
        return res
    direct, inputs = [], False
    for r, low in _scan(install):
        if "helixsr-install.json" in low or "helixsr.log" in low or (
                DLL in low and AMD_COPY in low and MARK.lower() not in low and has_magic(os.path.join(r, low[DLL]))):
            res["helixsr"] = True                # HelixSR (маркер, журнал або його HLX з оригіналом поруч)
        if DLL in low and "/engine/" not in (r.lower() + "/") and (
                _ffx_api(os.path.join(r, low[DLL])) or
                (AMD_COPY in low and MARK.lower() not in low and _ffx_api(os.path.join(r, low[AMD_COPY])))):
            direct.append(r)
        if SCALER_INPUTS & set(low):
            inputs = True
    exe_dir = F.find_target(appid, install, name)
    if direct and not (inputs and prefers_scaler(appid)):
        direct.sort(key=lambda d: (d != exe_dir, d.count("/")))
        res.update(route="direct", dir=direct[0], ref=needs_ref(appid, install, "direct"))
    elif inputs:
        res.update(route="scaler", dir=exe_dir, proxy=PROXY.get(appid, "dxgi.dll"))
    else:
        res["why"] = "у грі немає FSR 3.1, DLSS чи XeSS — FSR 4 нема що підмінити"
    if ac:
        res["anticheat"] = str(ac)
        if res["route"]:
            res["why"] = AC_WARN.format(ac=ac)
    return res


AC_WARN = ("у грі античит ({ac}): підміна бібліотек гри може закрити доступ до онлайну або дати бан акаунта. "
           "Лише на свій ризик; для мережевої гри краще вимкнути")


# ------------------------------------------------------------------ встановлення

def _only_logs(p):
    """Тека лише з журналами (HLX_FSR.log / OptiScaler.log лишаються після нашого ж прибирання)."""
    return all(f.lower().endswith((".log", ".txt")) for _, _, fs in os.walk(p) for f in fs)


def _backup_dir(appid):
    return os.path.join(root(), "backup", str(appid))


class _Tx:
    """Записує кожен змінений файл гри: оригінал (sha) → бекап, новий sha — для чесного відкату."""

    def __init__(self, appid, install, on_change=None):
        self.appid, self.install, self.files = str(appid), install, []
        self.on_change = on_change or (lambda files: None)

    def rel(self, path):
        return os.path.relpath(path, self.install)

    def place(self, src, dst, own=False):
        rel = self.rel(dst)
        orig = None
        if os.path.isfile(dst):
            orig = F.sha256(dst)
            b = os.path.join(_backup_dir(self.appid), rel)
            os.makedirs(os.path.dirname(b), exist_ok=True)
            _copy_new(dst, b)                    # права оригіналу (і 0555) — у бекапі
            if F.sha256(b) != orig:
                raise RuntimeError(f"бекап {rel} не збігається з оригіналом")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + TMP
        _copy_new(src, tmp)
        rec = {"rel": rel, "orig": orig, "new": None, "own": own}
        self.files.append(rec)
        self.on_change(self.files)              # намір записано ДО заміни: обрив не лишить «нічиїх» файлів
        os.replace(tmp, dst)
        rec["new"] = F.sha256(dst)
        self.on_change(self.files)

    def written(self, dst):
        """Файл, який ми щойно створили/змінили на місці (ini) — новий sha."""
        for f in self.files:
            if f["rel"] == self.rel(dst):
                f["new"] = F.sha256(dst)
        self.on_change(self.files)


def _sync(path):
    """fsync файлу: на POSIX — і read-only (через «rb»; як у HelixSR-Decky)."""
    try:
        fd = os.open(path, os.O_RDONLY if os.name == "posix" else os.O_RDWR)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _copy_new(src, dst):
    """Копія з правами src. Залишок після обриву може бути read-only (0444/0555) — copy2 поверх нього
    падає з PermissionError, тож спершу прибираємо його (потрібне право лише на теку)."""
    if os.path.lexists(dst):
        os.remove(dst)
    shutil.copy2(src, dst)
    _sync(dst)


def _put_back(b, p):
    """Повернути бекап b на місце p: заміна через тимчасовий файл у теці гри (не запис поверх
    read-only файлу); з іншого диска — копія."""
    if os.stat(b).st_dev == os.stat(os.path.dirname(p)).st_dev:
        os.replace(b, p)
        return
    tmp = p + TMP
    _copy_new(b, tmp)
    os.replace(tmp, p)


def _ref_cached(tag):
    p = os.path.join(F.root_dir(), "reframework", "nightly", "unified", re.sub(r"[^\w.-]", "_", tag or ""), "dinput8.dll")
    return p if tag and os.path.isfile(p) else None


HELIX_MARKS = ("helixsr-install.json", "helixsr.log")


def _helix_dirs(install, depth=9):
    """Теки гри, де щось лишив HelixSR (маркер, журнал, тека HelixSR/)."""
    out = []
    base = install.rstrip("/").count("/")
    for r, dirs, files in os.walk(install):
        if r.count("/") - base >= depth:
            dirs[:] = []
        low = {f.lower() for f in files} | {d.lower() for d in dirs}
        if any(m in low for m in HELIX_MARKS) or "helixsr" in low:
            out.append(r)
        dirs[:] = [d for d in dirs if d.lower() not in ("helixsr",) and not d.lower().endswith("mod files")]
    return out


def _is_optiscaler(path):
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return m.find(b"OptiScaler") >= 0
    except (OSError, ValueError):
        return False


def _stash(path, install, log=print):
    """Не видаляти, а перенести в бекап AutoFPS (~/.local/share/autofps/hlx/helixsr-takeover/…)."""
    dst = os.path.join(root(), "helixsr-takeover", time.strftime("%Y%m%d-%H%M%S"),
                       os.path.basename(install.rstrip("/")), os.path.relpath(path, install))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(path, dst)


def takeover_helixsr(install, log=print):
    """Гру налаштовував HelixSR: повернути оригінальні файли гри й прибрати його файли (у бекап), щоб
    далі стояв наш HLX FSR 4 Lite. Чужі моди й наш власний OptiScaler не чіпаємо. Повертає к-сть тек."""
    n = 0
    with LOCK:
        for d in _helix_dirs(install):
            names = {f.lower(): f for f in os.listdir(d)}
            ours = any(m.lower() in names for m in (MARK, F.MARKER, F.DIRECT_MARKER))
            helix_scaler = "helixsr-install.json" in names      # лише його маркер доводить, що OptiScaler — його
            if not ours and DLL in names and AMD_COPY in names:
                dll, amd = os.path.join(d, names[DLL]), os.path.join(d, names[AMD_COPY])
                if has_magic(dll) and _ffx_api(amd):
                    os.replace(amd, dll)                         # direct HelixSR: справжній оригінал на місце
                    log(f"HelixSR -> AutoFPS: оригінальна {names[DLL]} повернута ({d})")
                elif not has_magic(dll):
                    _stash(amd, install, log)                    # гру оновили — застарілий .amd.dll у бекап
            if not ours and helix_scaler:
                for proxy in ("dxgi.dll", "winmm.dll", "version.dll"):
                    if proxy in names and _is_optiscaler(os.path.join(d, names[proxy])):
                        _stash(os.path.join(d, names[proxy]), install, log)
                for name in ("optiscaler.ini", "optiscaler"):
                    if name in names:
                        _stash(os.path.join(d, names[name]), install, log)
            for name in ("helixsr-install.json", "helixsr.log", "helixsr"):
                if name in names and os.path.lexists(os.path.join(d, names[name])):
                    _stash(os.path.join(d, names[name]), install, log)
            if not ours and "optiscaler" in names and os.path.isdir(os.path.join(d, names["optiscaler"])) \
                    and _only_logs(os.path.join(d, names["optiscaler"])):
                _stash(os.path.join(d, names["optiscaler"]), install, log)   # лише журнали HLX — залишок
            n += 1
    if n:
        log(f"HelixSR -> AutoFPS: оброблено {n} тек")
    return n


def _lsfg_in_launch_options():
    """Чи якась гра ще запускається через лаунчер Decky LSFG-VK (~/lsfg) — тоді лаунчер не видаляти."""
    for f in glob.glob(os.path.join(C.HOME, ".local", "share", "Steam", "userdata", "*", "config", "localconfig.vdf")):
        txt = C.read_text(f) or ""
        if re.search(r'"LaunchOptions"\s+"[^"]*(?:~/\.?lsfg|/lsfg)\b', txt):
            return True
    return False


def cleanup_leftovers(log=print, game_running=False):
    """Плагіни HelixSR / Decky LSFG-VK видалено — прибрати їхні залишки. Без мережі: пакет HLX
    забираємо з перевіреного пакета HelixSR на диску; не вийшло — залишки HelixSR лишаються."""
    plugins = os.path.join(C.HOME, "homebrew", "plugins")
    have = {n.lower() for n in os.listdir(plugins)} if os.path.isdir(plugins) else set()
    hb = os.path.join(C.HOME, "homebrew")
    removed = []

    def rm(path):
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
                removed.append(path)
            elif os.path.lexists(path):
                os.remove(path)
                removed.append(path)
        except OSError as e:
            log(f"не прибрано {path}: {e}")

    steam = os.path.join(C.HOME, ".local", "share", "Steam")
    libs = [os.path.join(steam, "steamapps")]
    vdf = C.read_text(os.path.join(steam, "steamapps", "libraryfolders.vdf")) or ""
    libs += [os.path.join(p, "steamapps") for p in re.findall(r'"path"\s+"([^"]+)"', vdf)]
    libs = list(dict.fromkeys(os.path.realpath(p) for p in libs))   # домашня бібліотека є й у vdf
    mods = [m for lib in libs for m in glob.glob(os.path.join(lib, "common", "* Mod Files"))
            if os.path.isdir(os.path.join(m, "HelixSR-Decky"))]
    # ~/HelixSR і ~/.local/share/HelixSR самі по собі — не слід плагіна (окремий HelixSR): лише разом з ним
    helix_left = mods + [p for p in (os.path.join(hb, "settings", "HelixSR-Decky"),) if os.path.lexists(p)]
    with LOCK:
        if not any("helixsr" in n for n in have) and helix_left and not game_running:
            ok = bool(installed_version())
            for pkg in ([] if ok else _helixsr_packages()):
                try:
                    _import(pkg, pkg["version"], log)
                    ok = True
                    break
                except Exception as e:  # noqa: BLE001
                    log(f"HLX: пакет HelixSR {pkg.get('version')} не підійшов: {e}")
            if ok:
                # вибір способу (OptiScaler / direct) з HelixSR — собі, щоб не загубився
                sf = os.path.join(hb, "settings", "HelixSR-Decky", "settings.json")
                prefs = C.load_json(sf, {}).get("route_preferences") or {}
                if prefs:
                    st = C.load_json(state_file(), {})
                    st["route_preferences"] = {**(st.get("route_preferences") or {}), **prefs}
                    C.save_json(state_file(), st)
                for mod in mods:
                    game = mod[:-len(" Mod Files")]
                    try:
                        if os.path.isdir(game):
                            takeover_helixsr(game, log)
                        rm(os.path.join(mod, "HelixSR-Decky"))
                        os.rmdir(mod)                # тека порожня — прибрати й її
                    except OSError as e:
                        log(f"залишки HelixSR у {game}: {e}")
                for name in ("HelixSR-Decky", "HelixSR-Manager", "FSR4Injector"):
                    rm(os.path.join(hb, "settings", name))
                    rm(os.path.join(hb, "data", name))
                rm(os.path.join(C.HOME, "HelixSR"))
                rm(os.path.join(C.HOME, ".local", "share", "HelixSR"))
            else:
                log("HLX: перевіреного пакета немає — залишки HelixSR поки лишаю (завантаж HLX у меню)")
        lsfg_marks = [os.path.join(hb, d, "decky-lsfg-vk") for d in ("settings", "data")]
        # лише після плагіна decky-lsfg-vk: окремий lsfg-vk ставить файли в ті самі місця — його не чіпаємо
        if not any("lsfg" in n for n in have) and any(os.path.isdir(p) for p in lsfg_marks):
            rm(os.path.join(hb, "settings", "decky-lsfg-vk"))
            rm(os.path.join(hb, "data", "decky-lsfg-vk"))
            rm(os.path.join(C.HOME, ".config", "lsfg-vk"))
            pats = [".local/share/vulkan/implicit_layer.d/VkLayer_LS*", ".local/share/vulkan/implicit_layer.d/*lsfg*",
                    ".local/lib/liblsfg*"]
            if not _lsfg_in_launch_options():
                pats += [".local/bin/lsfg*", "lsfg", ".lsfg"]   # лаунчери — лише якщо жодна гра їх не кличе
            else:
                log("лаунчер ~/lsfg ще є в параметрах запуску якоїсь гри — лишаю його (прибери там)")
            for pat in pats:
                for f in glob.glob(os.path.join(C.HOME, pat)):
                    rm(f)
        for old in glob.glob(os.path.join(root(), "helixsr-takeover", "*")):
            try:
                if time.time() - os.path.getmtime(old) > 14 * 86400:
                    rm(old)                      # 2 тижні без проблем — бекап HelixSR більше не потрібен
            except OSError:
                pass
    if removed:
        log(f"прибрано залишки: {len(removed)} шт.")
    return removed


def install(appid, install_path, name="", log=print, offline=False, risk=False):
    """offline=True — перед запуском гри: без завантажень (лише те, що вже є на диску).
    risk=True — гравець свідомо погодився ставити в гру з античитом."""
    with NET:
        if not offline and not installed_version():
            download(log)                    # мережа — до замка файлів (обгортка гри не чекає)
        with LOCK:
            return _install(appid, install_path, name, log, offline, risk)


def _install(appid, install_path, name="", log=print, offline=False, risk=False):
    appid = str(appid)
    prev = load_game(appid)
    ver = installed_version()
    if not ver:
        if offline:
            raise RuntimeError("HLX FSR 4 Lite не завантажено — увімкни ще раз у меню AutoFPS")
        ver = download(log)
    busy = steam_busy(appid, install_path)
    if busy:
        raise RuntimeError(busy)
    a = assess(appid, install_path, name)
    if a["anticheat"] and a["route"] and not risk:
        raise RuntimeError(a["why"])
    if a["helixsr"] and (not a["anticheat"] or risk):
        # гру налаштовував HelixSR — повертаємо оригінали й ставимо наш FSR 4 Lite
        takeover_helixsr(install_path, log)
        a = assess(appid, install_path, name)
    if not a["route"]:
        raise RuntimeError(a["why"])
    if a["anticheat"]:
        log(f"HLX: {appid} — античит ({a['anticheat']}), ставлю на ризик гравця")
    if prev.get("files"):
        remove(appid, log, keep=True)
    pkg = package(ver)
    d = a["dir"]
    g = {"enabled": True, "route": a["route"], "version": ver, "install": install_path, "name": name,
         "dir": d, "proxy": a.get("proxy", ""), "ref": bool(a["ref"]), "ref_tag": prev.get("ref_tag", ""),
         "vk": bool(a.get("vk")),
         "files": [], "t": int(time.time()), "error": "", "pending": True,
         "ac_risk": str(a["anticheat"]) if a["anticheat"] else ""}

    def progress(files):
        g["files"] = list(files)
        save_game(appid, g)
    tx = _Tx(appid, install_path, progress)
    try:
        if a["route"] == "direct":
            cur = os.path.join(d, next(f for f in os.listdir(d) if f.lower() == DLL))
            if os.path.exists(os.path.join(d, AMD_COPY)):
                raise RuntimeError(f"у грі вже є {AMD_COPY} — інший мод FSR 4? Прибери його спершу")
            tx.place(cur, os.path.join(d, AMD_COPY))           # оригінал AMD поруч — запасний шлях HLX
            tx.place(os.path.join(pkg, HLX_REL), cur)
        else:
            proxy = os.path.join(d, a["proxy"])
            busy = [f for f in FOREIGN + (a["proxy"],) if os.path.exists(os.path.join(d, f))]
            opt, hs = os.path.join(d, "OptiScaler"), os.path.join(d, "HelixSR")
            # залишки після прибирання в HelixSR (порожня HelixSR/, журнали в OptiScaler/) — не чужий мод
            if (os.path.isdir(opt) and not _only_logs(opt)) or (os.path.isdir(hs) and not _only_logs(hs)):
                busy.append("OptiScaler/")
            if busy:
                raise RuntimeError(f"у теці гри вже є {', '.join(sorted(set(busy)))} (інший мод?) — "
                                   "FSR 4 не ставлю поверх")
            src = os.path.join(pkg, SCALER)
            tx.place(os.path.join(src, "OptiScaler.dll"), proxy, own=True)
            for f in glob.glob(os.path.join(src, "OptiScaler", "**", "*"), recursive=True):
                if os.path.isfile(f):
                    tx.place(f, os.path.join(d, os.path.relpath(f, src)), own=True)
            ini = os.path.join(d, "OptiScaler.ini")
            tx.place(os.path.join(src, "OptiScaler.ini"), ini, own=True)
            F.ini_set(ini, SCALER_INI)
            if a.get("vk"):
                if not scaler_has_vk(pkg):
                    raise RuntimeError("ця збірка OptiScaler HelixSR не вміє міст Vulkan→DX12 — FSR 4 для Vulkan-гри недоступний")
                # журнал — у справжню теку гри (Nexus запускає гру з тимчасової теки, що зникає після виходу)
                log_path = "Z:" + os.path.join(d, "OptiScaler.log").replace("/", "\\")
                F.ini_set(ini, dict(VK_INI, **{"Log.LogFileName": log_path}))
            tx.written(ini)
        if a["ref"]:
            exe_dir = F.find_target(appid, install_path, name)
            dst = os.path.join(exe_dir, "dinput8.dll")
            if os.path.exists(dst):
                log("REFramework: dinput8.dll уже є в грі — лишаю як є")
            else:
                dll = _ref_cached(g["ref_tag"])
                if not dll:
                    if offline:
                        raise RuntimeError("REFramework не знайдено в кеші — увімкни FSR 4 ще раз у меню")
                    dll, g["ref_tag"] = F.fetch_reframework("nightly", "REFramework.zip", log)
                tx.place(dll, dst, own=True)
        mark = os.path.join(d, MARK)
        with open(mark, "w") as f:
            json.dump({"appid": appid, "version": ver, "route": a["route"]}, f)
        tx.files.append({"rel": tx.rel(mark), "orig": None, "new": F.sha256(mark), "own": True})
    except Exception:
        _undo(appid, install_path, tx.files, log)
        g.update(files=[], enabled=bool(prev.get("enabled")), pending=False)
        save_game(appid, g)
        raise
    g.update(files=tx.files, pending=False)
    if prev.get("ratio") and g["route"] == "scaler":
        try:
            _apply_ratio(g, prev["ratio"])
            g["ratio"] = prev["ratio"]
        except Exception as e:  # noqa: BLE001
            log(f"HLX: рендер апскейлера не повернуто: {e}")
    save_game(appid, g)
    log(f"HLX FSR 4 Lite {ver} у {name or appid}: {a['route']}" + (" + REFramework" if a["ref"] else ""))
    return g


RATIO_KEYS = ("UpscaleRatio.UpscaleRatioOverrideEnabled", "UpscaleRatio.UpscaleRatioOverrideValue")


def _apply_ratio(g, ratio):
    """OptiScaler (маршрут scaler): рендер у ratio разів менший за вихід (2.0 = 50 %). 0 — як вибрала гра."""
    ini = os.path.join(g.get("dir", ""), "OptiScaler.ini")
    if not os.path.isfile(ini):
        raise RuntimeError("нижчий рендер можна лише через OptiScaler (маршрут scaler)")
    F.ini_set(ini, {RATIO_KEYS[0]: "true" if ratio else "auto", RATIO_KEYS[1]: f"{ratio:.2f}" if ratio else "auto"})
    rel = os.path.relpath(ini, g["install"])
    for f in g.get("files", []):
        if f["rel"] == rel:
            f["new"] = F.sha256(ini)


# Обмежувач кадрів OptiScaler (HelixSR Scaler / OptiScaler v10): спить на початку кадру (маркер
# Reflex SIMULATION_START) — менша затримка, ніж ліміт у present (MangoHud / gamescope).
LL_KEYS = {"Framerate.FramerateLimit": None, "fakenvapi.ForceReflex": "2", "fakenvapi.LowLatencyOutput": "7"}


def _ini_get(path, key):
    """Значення ключа OptiScaler.ini (будь-яка секція) або None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                s = ln.strip()
                if "=" in s and not s.startswith((";", "#")) and s.split("=", 1)[0].strip() == key:
                    return s.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def ll_base(appid, ac=None):
    """Ліміт справжніх кадрів цього запуску — лише фіксований ліміт AutoFPS (від батареї / зарядки)."""
    s = C.settings_for(str(appid))
    if ac is None:
        try:
            import power as P
            ac = P.on_ac()
        except Exception:  # noqa: BLE001
            ac = False
    mode = str(s.get("ac_mode" if ac else "bat_mode", "same"))
    if mode == "same":
        mode = str(s.get("mode", ""))
    return int(mode) if mode.isdigit() and 15 <= int(mode) <= 240 else None


def _apply_ll(g, base):
    """base — записати обмежувач; None — повернути, як було до нас."""
    ini = os.path.join(g.get("dir", ""), "OptiScaler.ini")
    if not os.path.isfile(ini):
        return
    if base:
        if not g.get("ll_prev"):
            g["ll_prev"] = {k: _ini_get(ini, k.split(".", 1)[1]) or "auto" for k in LL_KEYS}
        vals = {k: (f"{float(base):.1f}" if v is None else v) for k, v in LL_KEYS.items()}
    else:
        prev = g.pop("ll_prev", None)
        if not prev:
            return
        vals = {k: ("0.0" if k == "Framerate.FramerateLimit" and v == "auto" else v) for k, v in prev.items()}
    F.ini_set(ini, vals)
    rel = os.path.relpath(ini, g["install"])
    for f in g.get("files", []):
        if f["rel"] == rel:
            f["new"] = F.sha256(ini)


def set_ll(appid, on):
    """Перемикач «Менша затримка» — застосовується при наступному запуску (ліміт саме того запуску)."""
    with LOCK:
        g = load_game(str(appid))
        if not g.get("enabled") or g.get("route") != "scaler":
            raise RuntimeError("обмежувач OptiScaler — лише для FSR 4 через OptiScaler")
        g["ll_limit"] = bool(on)
        if not on:
            _apply_ll(g, None)
            g["ll_active"] = 0
        save_game(str(appid), g)
        return g


def set_ratio(appid, ratio):
    with LOCK:
        g = load_game(str(appid))
        if not g.get("enabled") or g.get("route") != "scaler":
            raise RuntimeError("FSR 4 у цій грі не через OptiScaler — нижчий рендер недоступний")
        ratio = max(0.0, min(3.0, float(ratio)))
        _apply_ratio(g, ratio)
        g["ratio"] = ratio
        save_game(str(appid), g)
        return g


def _undo(appid, install, files, log=print):
    left = []
    for f in reversed(files):
        p = os.path.join(install, f["rel"])
        if os.path.lexists(p + TMP):
            os.remove(p + TMP)               # обрив посеред заміни — тимчасова копія лишилась
        cur = F.sha256(p) if os.path.isfile(p) else None
        if f["orig"]:
            b = os.path.join(_backup_dir(appid), f["rel"])
            if f["new"] is not None and cur not in (None, f["new"]):
                continue                     # гра оновила файл сама — лишаємо нове
            if os.path.isfile(b):
                _put_back(b, p)
            else:
                left.append(f["rel"])
        elif cur is not None and (f.get("own") or f["new"] is None or cur == f["new"]):
            os.remove(p)
    # журнали HLX/OptiScaler у наших теках (інакше тека OptiScaler/ лишається)
    own_dirs = {os.path.dirname(os.path.join(install, f["rel"])) for f in files if f.get("own")}
    for dd in own_dirs:
        try:
            names = os.listdir(dd)
        except OSError:
            continue
        for n in names:
            if n.lower().endswith(".log") and re.search(r"(?i)hlx|optiscaler", n):
                try:
                    os.remove(os.path.join(dd, n))
                except OSError:
                    pass
    # порожні теки, що лишились від OptiScaler/
    for f in files:
        d = os.path.dirname(os.path.join(install, f["rel"]))
        while d.startswith(install) and d != install:
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)
    shutil.rmtree(_backup_dir(appid), ignore_errors=True)
    if left:
        log(f"HLX: не знайшов бекап для {', '.join(left)}")
    return left


def remove(appid, log=print, keep=False):
    with LOCK:
        return _remove(appid, log, keep)


def _remove(appid, log=print, keep=False):
    appid = str(appid)
    g = load_game(appid)
    if not g:
        return g
    if g.get("files"):
        _undo(appid, g.get("install", ""), g["files"], log)
    g.update(files=[], enabled=bool(keep and g.get("enabled")), t=int(time.time()), pending=False, ll_active=0)
    g.pop("ll_prev", None)                       # OptiScaler.ini прибрано — колишні значення вже ні до чого
    save_game(appid, g)
    log(f"HLX FSR 4 Lite прибрано з {g.get('name') or appid}, оригінальні файли повернуто")
    return g


def _intact(g):
    """Файли на місці й не замінені грою (після оновлення гри Steam повертає оригінали)."""
    files = g.get("files") or []
    if not files or g.get("pending"):
        return False
    inst = g.get("install", "")
    d = os.path.relpath(g.get("dir") or inst, inst)
    main = {os.path.normpath(os.path.join(d, DLL)), os.path.normpath(os.path.join(d, "OptiScaler", DLL))}
    for f in files:
        p = os.path.join(inst, f["rel"])
        if not os.path.isfile(p):
            return False
        if os.path.normpath(f["rel"]) in main and not has_magic(p):
            return False
    return True


def find_install(appid):
    """Тека гри за appid у всіх бібліотеках Steam (гру могли перенести на іншу бібліотеку)."""
    steam = os.path.join(C.HOME, ".local", "share", "Steam")
    libs = [os.path.join(steam, "steamapps")]
    vdf = C.read_text(os.path.join(steam, "steamapps", "libraryfolders.vdf")) or ""
    libs += [os.path.join(p, "steamapps") for p in re.findall(r'"path"\s+"([^"]+)"', vdf)]
    libs = list(dict.fromkeys(os.path.realpath(p) for p in libs))   # домашня бібліотека є й у vdf
    for lib in libs:
        acf = C.read_text(os.path.join(lib, f"appmanifest_{appid}.acf")) or ""
        m = re.search(r'"installdir"\s+"([^"]+)"', acf)
        if m and os.path.isdir(os.path.join(lib, "common", m.group(1))):
            return os.path.join(lib, "common", m.group(1))
    return None


def steam_libraries():
    steam = os.path.join(C.HOME, ".local", "share", "Steam")
    libs = [os.path.join(steam, "steamapps")]
    vdf = C.read_text(os.path.join(steam, "steamapps", "libraryfolders.vdf")) or ""
    libs += [os.path.join(p, "steamapps") for p in re.findall(r'"path"\s+"([^"]+)"', vdf)]
    return list(dict.fromkeys(os.path.realpath(p) for p in libs))


# у теці видаленої гри після нашого прибирання може лишитись лише це — тоді теку прибираємо цілком
LEFTOVER_OK = re.compile(r"(?i)^(vkd3d-proton\.cache(\.write)?|.*\.(log|dxvk-cache|foz)|steam_appid\.txt)$")


def _only_leftovers(d):
    for _r, _dirs, files in os.walk(d):
        if any(not LEFTOVER_OK.match(f) for f in files):
            return False
    return True


def removed_games(running=""):
    """[(appid, запис, тека)] — ігри з увімкненим FSR 4 Lite, яких уже немає в Steam (у жодній бібліотеці
    немає appmanifest). Бібліотека гри не змонтована (SD-карту вийнято) — гру видаленою не вважаємо.
    Спільне для автоматичного forget_removed і розділу «Прибирання» (cleanup.py)."""
    out = []
    libs = steam_libraries()
    for fn in sorted(glob.glob(os.path.join(os.path.dirname(game_file("0")), "*.json"))):
        appid = os.path.splitext(os.path.basename(fn))[0]
        if not appid.isdigit() or int(appid) >= 2 ** 31 or appid == str(running):
            continue                              # ярлики Nexus / Battle.net — не бібліотека Steam
        g = load_game(appid)
        if not g.get("enabled"):
            continue
        inst = g.get("install") or ""
        lib = os.path.dirname(os.path.dirname(inst.rstrip("/"))) if inst else ""
        if not lib or not os.path.isdir(lib) or os.path.basename(lib) != "steamapps":
            continue                              # бібліотека недоступна — можливо, вийнята SD-карта
        if any(os.path.isfile(os.path.join(lb, f"appmanifest_{appid}.acf")) for lb in libs + [os.path.realpath(lib)]):
            continue
        out.append((appid, g, inst))
    return out


def _own_file(inst, f):
    """Шлях нашого файла запису, якщо він на місці й справді наш (не замінений грою / іншим модом)."""
    p = os.path.join(inst, f.get("rel", ""))
    try:
        if os.path.isfile(p) and not os.path.islink(p) and \
                (f.get("own") or f.get("new") is None or F.sha256(p) == f.get("new")):
            return p
    except OSError:
        pass
    return None


def own_files(g, inst=None):
    """Наші файли в теці гри, які прибере forget_game (для розміру в «Прибиранні»)."""
    inst = inst or g.get("install") or ""
    if not inst or not os.path.isdir(inst):
        return []
    return [p for p in (_own_file(inst, f) for f in g.get("files") or []) if p]


def forget_game(appid, g, inst, log=print):
    """Прибрати НАШІ файли видаленої гри (без повернення оригіналів — гри вже немає) і вимкнути запис;
    теку гри — лише якщо в ній не лишилось нічого, крім кешу vkd3d і журналів."""
    if not os.path.isdir(inst):
        # теки гри вже немає (Steam прибрав усе) — лише вимкнути запис; бекап не чіпаємо (раптом гру
        # перенесли в бібліотеку, якої ми не бачимо — оригінали ще знадобляться)
        with LOCK:
            g.update(enabled=False, pending=False, error="гру видалено зі Steam — FSR 4 Lite вимкнено")
            save_game(appid, g)
        log(f"HLX: {appid} видалено зі Steam (теки гри немає) — запис вимкнено")
        return
    with LOCK:
        for f in g.get("files") or []:
            p = _own_file(inst, f)
            try:
                if p:
                    os.remove(p)
            except OSError:
                pass
        for f in g.get("files") or []:
            d = os.path.dirname(os.path.join(inst, f.get("rel", "")))
            while d.startswith(inst) and d != inst:
                try:
                    os.rmdir(d)
                except OSError:
                    break
                d = os.path.dirname(d)
        shutil.rmtree(_backup_dir(appid), ignore_errors=True)
        g.update(enabled=False, files=[], pending=False, error="гру видалено зі Steam — FSR 4 Lite прибрано")
        g.pop("ll_prev", None)
        save_game(appid, g)
    if os.path.isdir(inst) and _only_leftovers(inst):
        shutil.rmtree(inst, ignore_errors=True)
        log(f"HLX: тека видаленої гри {inst} — лише кеш, прибрано")
    elif os.path.isdir(inst):
        log(f"HLX: у теці видаленої гри {inst} лишились чужі файли — теку не чіпаю")
    log(f"HLX: {appid} видалено зі Steam — FSR 4 Lite прибрано")


def forget_removed(log=print, running=""):
    """Гру видалили зі Steam (у жодній бібліотеці немає appmanifest), а наш FSR 4 Lite лишився в її теці
    (Space Marine 2: 317 МБ OptiScaler під EAC, hlx_games/2183900 «enabled»). Прибрати НАШІ файли (без
    повернення оригіналів — гри вже немає), вимкнути гру; теку — лише якщо в ній не лишилось нічого,
    крім кешу vkd3d і журналів. Бібліотека не змонтована (SD-карту вийнято) — не чіпаємо."""
    out = []
    for appid, g, inst in removed_games(running):
        forget_game(appid, g, inst, log)
        out.append(appid)
    return out


def _relocate(appid, g, log=print):
    """Збережена тека гри зникла — гру перенесли: шляхи запису на нову теку (файли — відносні)."""
    inst = g.get("install", "")
    if inst and os.path.isdir(inst):
        return g
    new = os.environ.get("AUTOFPS_INSTALL") or find_install(appid)     # гра Nexus — тека з його налаштувань
    if not new or not os.path.isdir(new):
        return g
    rel = os.path.relpath(g.get("dir") or inst, inst) if inst else "."
    g.update(install=new, dir=os.path.normpath(os.path.join(new, rel)))
    save_game(appid, g)
    log(f"HLX: гру перенесено — нова тека {new}")
    return g


def ensure(appid, log=print, wait=10.0):
    """Перед запуском: (override для Wine | None, метод). Перевстановлює після оновлення гри/HLX.
    Файли саме змінює меню AutoFPS довше за wait с — цей запуск без змін (гра запускається завжди)."""
    try:
        LOCK.acquire(wait)
    except Busy:
        log("HLX: AutoFPS саме змінює файли FSR 4 — цей запуск без перевірки")
        return None, ""
    try:
        return _ensure(appid, log)
    finally:
        LOCK.release()


def _ensure(appid, log=print):
    appid = str(appid)
    g = load_game(appid)
    if not g.get("enabled"):
        return None, ""
    g = _relocate(appid, g, log)
    inst = g.get("install", "")
    ok, why = _lesson_ok(appid, "hlx")
    if not ok:
        # урок падіння (0.92): гра падала з FSR 4 — цей запуск без нього; повернеться, коли урок знімуть
        if g.get("files"):
            remove(appid, log, keep=True)
        log(f"HLX: {appid} — FSR 4 Lite не вмикаю ({why})")
        return None, ""
    ac = (os.path.isdir(inst) and F.has_anticheat(inst)) or C.game_facts(appid).get("ac")
    if ac and g.get("ac_risk"):
        log(f"HLX: {appid} — античит ({ac}), FSR 4 Lite увімкнено на ризик гравця")
    elif ac:
        remove(appid, log)
        g = load_game(appid)
        g.update(enabled=False, ac_off_t=int(time.time()),
                 error=f"{ac}: FSR 4 Lite вимкнено. Увімкнути — вкладка FSR 4 → «на свій ризик»")
        save_game(appid, g)
        return None, ""
    cur = installed_version()
    reroute = g.get("route") == "direct" and prefers_scaler(appid)
    if not _intact(g) or (cur and cur != g.get("version")) or reroute:
        why = ("краще через OptiScaler (у цій грі «direct» дає звичайний FSR 3.1)" if reroute else
               "нова версія HLX" if _intact(g) else "файли змінено (оновлення гри?)")
        log(f"HLX: перевстановлюю — {why}")
        try:
            remove(appid, log, keep=True)
            g = install(appid, inst, g.get("name", ""), log, offline=True, risk=bool(g.get("ac_risk")))
        except Exception as e:  # noqa: BLE001
            g = load_game(appid)
            g["error"] = str(e)
            save_game(appid, g)
            log(f"HLX: не вдалося — {e}; гра запуститься без FSR 4")
            return None, ""
    stems = []
    if g.get("route") == "scaler":
        stems.append(os.path.splitext(g.get("proxy") or "dxgi.dll")[0])
    if g.get("ref"):
        stems.append("dinput8")
    if g.get("route") == "scaler" and (g.get("ll_limit") or g.get("ll_prev")):
        ll_ok, ll_why = _lesson_ok(appid, "ll")
        if g.get("ll_limit") and not ll_ok:
            log(f"HLX: обмежувач OptiScaler не вмикаю ({ll_why})")
        base = ll_base(appid) if g.get("ll_limit") and ll_ok else None
        try:
            _apply_ll(g, base)
            g["ll_active"] = base or 0
            save_game(appid, g)
            log(f"HLX: обмежувач OptiScaler — {base} FPS на початку кадру" if base else
                "HLX: обмежувач OptiScaler вимкнено (ліміт FPS не фіксований або вимкнено)")
        except Exception as e:  # noqa: BLE001
            g["ll_active"] = 0
            save_game(appid, g)
            log(f"HLX: обмежувач OptiScaler: {e!r}")
    return (",".join(stems) or None), "hlx-" + g.get("route", "")


def verdict(appid):
    """Чи HLX справді запрацював у грі: журнал HLX_FSR.log / OptiScaler.log новіший за установку."""
    g = load_game(str(appid))
    d = g.get("dir", "")
    if not g.get("enabled") or not d:
        return None
    for p in (os.path.join(d, "OptiScaler", "HLX_FSR.log"), os.path.join(d, "HLX_FSR.log"),
              os.path.join(d, "OptiScaler.log")):
        try:
            if os.path.getmtime(p) < g.get("t", 0):
                continue
            with open(p, "rb") as f:
                f.seek(max(0, os.path.getsize(p) - 400000))
                text = f.read().decode("utf-8", "ignore")
        except OSError:
            continue
        if "own runtime active" in text or "HLX FSR 4" in text:
            m = re.search(r"own runtime active: (\S+)", text)
            return {"ok": True, "detail": m.group(1) if m else "HLX FSR 4"}
        if p.endswith("HLX_FSR.log"):
            return {"ok": False, "detail": text.strip().splitlines()[-1][:160] if text.strip() else ""}
    return None


RE_OPTI_RES = re.compile(r"Render Resolution:?\s*(\d+)\s*x\s*(\d+),\s*Display Resolution:?\s*(\d+)\s*x\s*(\d+)")


def parse_opti_res(text):
    """Остання пара «Render Resolution: WxH, Display Resolution WxH» з OptiScaler.log → {render, display}
    (рядки «960x600», «1920x1200») або None."""
    last = None
    for m in RE_OPTI_RES.finditer(text or ""):
        last = m
    if not last:
        return None
    rw, rh, dw, dh = last.groups()
    return {"render": f"{int(rw)}x{int(rh)}", "display": f"{int(dw)}x{int(dh)}"}


def opti_res(appid, since=0.0, dirs=()):
    """Фактична роздільність гри з OptiScaler.log (0.95): що гра рендерить і що виводить. Лише журнал цієї
    сесії (новіший за since). Шукаємо в теці HLX гри і в додаткових теках (тека гри). Немає — None."""
    seen = []
    for d in [load_game(str(appid)).get("dir", "")] + [x for x in dirs if x]:
        if not d or d in seen:
            continue
        seen.append(d)
        for p in (os.path.join(d, "OptiScaler.log"), os.path.join(d, "OptiScaler", "OptiScaler.log")):
            try:
                if os.path.getmtime(p) < since:
                    continue
                with open(p, "rb") as f:
                    f.seek(max(0, os.path.getsize(p) - 400000))
                    text = f.read().decode("utf-8", "ignore")
            except OSError:
                continue
            r = parse_opti_res(text)
            if r:
                return dict(r, path=p)
    return None


def status(appid=None, install_path="", name=""):
    lat = C.load_json(state_file(), {}).get("latest") or {}
    cur = installed_version()
    out = {"installed": cur, "latest": lat.get("version"), "check_error": lat.get("error", ""),
           "verified": bool(lat.get("version") in KNOWN),
           "update": bool(lat.get("version")) and (cur is None or _vt(lat["version"]) > _vt(cur)),
           "game": None}
    if appid:
        g = load_game(str(appid))
        a = assess(appid, g.get("install") or install_path, name or g.get("name", ""))
        out["game"] = {"enabled": bool(g.get("enabled")), "route": g.get("route") or a["route"],
                       "ref": bool(g.get("ref") if g.get("enabled") else a["ref"]),
                       "version": g.get("version", ""), "error": g.get("error", ""),
                       "why": a["why"], "helixsr": a["helixsr"], "anticheat": a["anticheat"],
                       "engine": a["engine"], "verdict": verdict(appid),
                       "ratio": g.get("ratio", 0), "ac_risk": g.get("ac_risk", ""),
                       "ll": bool(g.get("ll_limit")), "ll_base": ll_base(appid),
                       "preset_auto": bool((C.game_preset(appid).get("hlx") or {}).get("auto")),
                       "vk": bool(g.get("vk") if g.get("enabled") else a.get("vk")),
                       "capcom": needs_ref(appid, g.get("install") or install_path, "direct"), "busy": steam_busy(appid, g.get("install") or install_path)
                       if (g.get("install") or install_path) else ""}
    return out


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "suspend":
        if load_game(sys.argv[2]).get("files"):
            remove(sys.argv[2], log=lambda m: print(m, file=sys.stderr), keep=True)
        return
    if len(sys.argv) >= 3 and sys.argv[1] == "ensure":
        # обгортка: DLL=<override> METHOD=hlx-direct|hlx-scaler LL=<ліміт обмежувача OptiScaler>
        stem, method = None, ""
        try:
            if load_game(sys.argv[2]).get("enabled"):
                stem, method = ensure(sys.argv[2], log=lambda m: print(m, file=sys.stderr))
        except Exception as e:  # noqa: BLE001
            print(f"HLX error: {e!r}", file=sys.stderr)          # гра запускається без FSR 4
        hg = load_game(sys.argv[2])
        ok = stem and hg.get("enabled") and hg.get("route") == "scaler"
        print(f"DLL={stem or ''}")
        print(f"METHOD={method if (stem or method) else ''}")
        print(f"LL={(hg.get('ll_active') or 0) if ok else 0}")


if __name__ == "__main__":
    main()
