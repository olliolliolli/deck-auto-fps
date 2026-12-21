#!/usr/bin/env python3
"""Прибирання (0.93): залишки ігор, яких уже немає в Steam, — знайти й (за вибором гравця) видалити.

Встановлене = appmanifest_*.acf у всіх бібліотеках Steam (libraryfolders.vdf, разом із SD-картою; також
appid зі списку «apps» бібліотеки в libraryfolders.vdf) + не-Steam ярлики (shortcuts.vdf) + ігри Nexus +
інструменти Steam (Proton, Steam Linux Runtime). Бібліотека не змонтована (SD-карту вийнято) — її ігри
видаленими НЕ вважаємо.

Категорії:
  autofps_files — наші файли FSR 4 Lite / OptiScaler у теках видалених ігор (логіка hlx.forget_removed)
  shadercache   — steamapps/shadercache/<appid> видалених ігор (Steam створить заново)
  game_dir      — теки в steamapps/common, на які не посилається жоден appmanifest (моди, конфіги, журнали)
  prefix        — steamapps/compatdata/<appid> видалених ігор (можуть бути сейви без Steam Cloud)
  autofps_data  — записи AutoFPS про видалені ігри (tune.json, games.json, hlx_games, ue_tweaks, lessons,
                  intro_state, unity_tweaks, quiet_res_fix…)

Видаляє лише delete(ids) — пункти з останнього сканування, повторно перевіривши, що гру не встановили знову
і шлях — рівно <бібліотека>/steamapps/{common,shadercache,compatdata}/<ім'я> (або файли ~/.config/autofps).
Симлінки не розіменовуються; запущену гру не чіпаємо.

  cleanup.py scan   — показати, що знайдено (лише читання)
"""
import glob
import json
import os
import re
import shutil
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autofps_common as C  # noqa: E402
import shortcuts as SC  # noqa: E402

KINDS = ("autofps_files", "shadercache", "game_dir", "prefix", "autofps_data")
SAFE = {"autofps_files": True, "shadercache": True, "game_dir": False, "prefix": False, "autofps_data": True}
NOTES = {
    "autofps_files": "файли FSR 4 Lite / OptiScaler, які ставив AutoFPS",
    "shadercache": "кеш шейдерів — Steam створить заново",
    "game_dir": "можуть бути моди/налаштування",
    "prefix": "можуть бути сейви, якщо гра не синхронізує їх через Steam Cloud",
    "autofps_data": "профіль і заміри AutoFPS (розмір приблизний)",
}
SUB = {"shadercache": "shadercache", "prefix": "compatdata", "game_dir": "common"}
# інструменти Steam: їхні теки / префікси ніколи не пропонуємо (навіть якщо інструмент уже видалено)
TOOL_IDS = {"228980", "250820", "961940", "1054830", "1070560", "1113280", "1245040", "1391110", "1420170",
            "1493710", "1580130", "1628350", "1887720", "2180100", "2230260", "2348590", "2805730",
            "3658110", "4183110", "4628710"}
TOOL_RE = re.compile(r"(?i)^(proton\b|steam linux runtime|steamworks common|steamvr)")
KEEP_COMMON = {"steam controller configs", "steamworks shared"}     # теки самого Steam без appmanifest
SHORTCUT_MIN = 2 ** 31
MANIFEST_RE = re.compile(r"^appmanifest_(\d+)\.acf(?:\..*)?$")       # і appmanifest_N.acf.123.tmp
SCAN_BUDGET = 4.0          # с — розміри, що не встигли, рахуються у фоні (finish_sizes)
ITEM_BUDGET = 1.0          # с на одну теку під час сканування
BG_ITEM_BUDGET = 60.0      # с на одну теку у фоні; не встигли — розмір «щонайменше»

_LOCK = threading.Lock()
_DEL = threading.Lock()
_LAST = {"gen": 0, "t": 0.0, "items": {}, "order": [], "error": None}
_HINT = {"t": 0.0, "total": 0}


class Refuse(Exception):
    """Пункт не можна видаляти (стан змінився або шлях поза дозволеними коренями)."""


class Partial(Exception):
    """Видалено не все (немає прав на частину файлів); freed — скільки все ж звільнено."""

    def __init__(self, msg, freed):
        super().__init__(msg)
        self.freed = freed


# ------------------------------------------------------------------ Steam: бібліотеки, встановлене

def steam_root():
    return os.path.join(C.HOME, ".local", "share", "Steam")


_TOK = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])')


def parse_text_vdf(text):
    """Текстовий VDF Steam (libraryfolders.vdf, appmanifest) → вкладені dict."""
    root = {}
    stack = [root]
    key = None
    for m in _TOK.finditer(text or ""):
        s, br = m.group(1), m.group(2)
        if br == "{":
            d = {}
            stack[-1][key if key is not None else ""] = d
            stack.append(d)
            key = None
        elif br == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            s = re.sub(r"\\(.)", r"\1", s)
            if key is None:
                key = s
            else:
                stack[-1][key] = s
                key = None
    return root


def _real(p):
    return os.path.realpath(p)


def libraries():
    """[{path, mounted, apps, dirs, dirs_ok, linked}] — усі бібліотеки (path = …/steamapps, без дублікатів).
    Без читабельного libraryfolders.vdf — RuntimeError: інакше ігри SD-карти здавалися б видаленими."""
    steam = steam_root()
    text = C.read_text(os.path.join(steam, "steamapps", "libraryfolders.vdf"))
    data = parse_text_vdf(text) if text else {}
    lf = next((v for k, v in data.items() if k.lower() == "libraryfolders" and isinstance(v, dict)), None)
    if lf is None:
        raise RuntimeError("не вдалося прочитати libraryfolders.vdf — сканування скасовано")
    libs = {}

    def add(root, apps):
        sa = os.path.join(root, "steamapps")
        mounted = os.path.isdir(sa)
        key = _real(sa) if mounted else os.path.normpath(sa)
        e = libs.setdefault(key, {"path": key, "mounted": mounted, "apps": set(), "dirs": set(),
                                  "dirs_ok": True, "manifests": set()})
        e["apps"] |= apps

    add(steam, set())
    for k, v in lf.items():
        if isinstance(v, dict) and v.get("path"):
            add(v["path"], {a for a in (v.get("apps") or {}) if a.isdigit()})
        elif isinstance(v, str) and k.isdigit():          # старий формат: "1" "/шлях"
            add(v, set())
    return list(libs.values())


def _read_manifests(lib, names, tools):
    try:
        entries = os.listdir(lib["path"])
    except OSError:
        lib["dirs_ok"] = False
        return
    for fn in entries:
        m = MANIFEST_RE.match(fn)
        if not m:
            continue
        a = m.group(1)
        lib["manifests"].add(a)
        acf = parse_text_vdf(C.read_text(os.path.join(lib["path"], fn)))
        st = next((v for k, v in acf.items() if k.lower() == "appstate" and isinstance(v, dict)), {})
        st = {k.lower(): v for k, v in st.items()}
        idir, name = str(st.get("installdir") or ""), str(st.get("name") or "")
        if idir:
            lib["dirs"].add(idir.lower())
        else:
            # порожній / недописаний (…acf.123.tmp) manifest: гру вважаємо встановленою, але її теки не
            # знаємо — теки common цієї бібліотеки не пропонуємо зовсім
            lib["dirs_ok"] = False
        if name:
            names.setdefault(a, name)
            if TOOL_RE.search(name):
                tools.add(a)


def _shortcut_ids():
    """Ідентифікатори наявних не-Steam ярликів; None — не знаємо (файла немає / не читається)."""
    root = steam_root()
    files = glob.glob(os.path.join(root, "userdata", "*", "config", "shortcuts.vdf"))
    if not files:
        return None
    for p in files:
        try:
            with open(p, "rb") as f:
                SC.parse_vdf(f.read())
        except Exception:  # noqa: BLE001 — будь-яка помилка розбору = ярликів не знаємо
            return None
    return {str(a) for a in SC.shortcuts(root)}


def _nexus_paths():
    """Теки ігор Nexus (усі, навіть недовстановлені) — їх ніколи не пропонуємо."""
    try:
        import nexus as NX
        st = NX._state()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for g in st.get("games") or []:
        if isinstance(g, dict) and g.get("path"):
            out.append(_real(str(g["path"])))
    return out


def _context(running=""):
    libs = libraries()
    names, tools = {}, set()
    for lib in libs:
        if lib["mounted"]:
            _read_manifests(lib, names, tools)
    installed = set()
    for lib in libs:
        installed |= lib["manifests"] | lib["apps"]
    return {"libs": libs, "by_path": {lib["path"]: lib for lib in libs}, "installed": installed,
            "tools": tools | TOOL_IDS, "names": names, "shortcuts": _shortcut_ids(),
            "nexus": _nexus_paths(), "running": str(running or "")}


def _in_steam(appid, ctx):
    """Гра (або ярлик, інструмент) досі є — нічого її не пропонуємо."""
    a = str(appid)
    if not a.isdigit() or a == "0" or a == ctx["running"]:
        return True
    if a in ctx["installed"] or a in ctx["tools"]:
        return True
    if int(a) >= SHORTCUT_MIN:
        return ctx["shortcuts"] is None or a in ctx["shortcuts"]
    return False


def _under(path, roots):
    p = _real(path)
    return any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) or r.startswith(p.rstrip(os.sep) + os.sep)
               for r in roots if r)


def _protected_install(path, ctx):
    """Шлях запису AutoFPS — у незмонтованій бібліотеці або в теці гри Nexus: гру не вважаємо видаленою."""
    if not path:
        return False
    if _under(path, ctx["nexus"]):
        return True
    for lib in ctx["libs"]:
        if not lib["mounted"] and os.path.normpath(path).startswith(lib["path"].rstrip(os.sep) + os.sep):
            return True
    return _removable_absent(path)


def _removable_absent(path):
    """Шлях на знімному диску (/run/media/…), якого зараз немає: існує лише /run/media або /run/media/<user>."""
    media = os.path.normpath("/run/media")
    norm = os.path.normpath(path)
    if not norm.startswith(media + os.sep):
        return False
    d = norm
    while d != media and not os.path.exists(d):
        d = os.path.dirname(d)
    return len(os.path.relpath(d, media).split(os.sep)) < 2 or d == media


# ------------------------------------------------------------------ розміри

def du(path, deadline=None):
    """(байти на диску, повністю?) — os.scandir без слідування симлінкам; deadline — time.monotonic()."""
    total = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    else:
                        st = e.stat(follow_symlinks=False)
                        total += (getattr(st, "st_blocks", 0) or 0) * 512 or st.st_size
                except OSError:
                    pass
        if deadline is not None and time.monotonic() > deadline:
            return total, not stack
    return total, True


def _fsize(p):
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


# ------------------------------------------------------------------ записи AutoFPS

def _cfg(*p):
    return os.path.join(C.CFG_DIR, *p)


def _hlx_dir():
    return _cfg("hlx_games")


# інші файли AutoFPS із записами за appid: (файл у ~/.config/autofps, назва джерела)
EXTRA_STATE = (("intro_state.json", "intro"), ("unity_tweaks.json", "unity_tweaks"),
               ("quiet_res_fix.json", "quiet_res_fix"))


def _data_sources():
    """{appid: {"size": байт≈, "src": [...], "install": шлях|"", "name": str}} з усіх файлів AutoFPS."""
    out = {}

    def add(a, src, size, install="", name=""):
        a = str(a)
        if not a.isdigit():
            return
        e = out.setdefault(a, {"size": 0, "src": [], "install": "", "name": ""})
        if src not in e["src"]:
            e["src"].append(src)
        e["size"] += int(size)
        e["install"] = e["install"] or install
        e["name"] = e["name"] or name

    def jlen(v):
        return len(json.dumps(v, ensure_ascii=False).encode("utf-8"))

    tune = C.load_json(_cfg("tune.json"), {})
    for k, v in (tune.items() if isinstance(tune, dict) else []):
        add(str(k).split(":")[0], "tune", jlen(v))
    games = C.load_json(_cfg("games.json"), {})
    for k, v in (games.items() if isinstance(games, dict) else []):
        add(k, "games", jlen(v))
    for fn in glob.glob(os.path.join(_hlx_dir(), "*.json")):
        a = os.path.splitext(os.path.basename(fn))[0]
        g = C.load_json(fn, {})
        if not isinstance(g, dict):
            continue
        if _hlx_record_needed(a, g):
            continue
        add(a, "hlx", _fsize(fn), g.get("install") or "", g.get("name") or "")
    ue = C.load_json(_cfg("ue_tweaks.json"), {})
    for k, v in (ue.items() if isinstance(ue, dict) else []):
        if isinstance(v, dict):
            add(k, "ue_tweaks", jlen(v), v.get("install") or "")
    for fn, src in EXTRA_STATE:                 # 1.0: заставки, твік Unity, 1440×900 у грі
        d = C.load_json(_cfg(fn), {})
        for k, v in (d.items() if isinstance(d, dict) else []):
            add(k, src, jlen(v), (v.get("install") or "") if isinstance(v, dict) else "")
    ls = C.load_json(_cfg("lessons.json"), {})
    lg = ls.get("games") if isinstance(ls, dict) else None
    for k, v in (lg.items() if isinstance(lg, dict) else []):
        add(k, "lessons", jlen(v))
    for fn in glob.glob(_cfg("mode_*")) + glob.glob(_cfg("fast_*")) + glob.glob(_cfg("safeprobe_*")):
        a = os.path.basename(fn).rsplit("_", 1)[1]          # safeprobe_fail_<appid> — теж appid в кінці
        add(a, "mode", _fsize(fn))
    return out


def _hlx_record_needed(appid, g):
    """Запис FSR 4 Lite ще потрібен: наші файли досі в теці гри (спершу autofps_files / forget_removed) або
    оригінали гри лежать у бекапі. Теки гри вже немає (ярлик Nexus видалено разом із грою) — не потрібен."""
    inst = g.get("install") or ""
    if g.get("enabled") and g.get("files") and inst and os.path.isdir(inst):
        return True
    return _hlx_backup_exists(appid)


def _hlx_backup_exists(appid):
    try:
        import hlx as H
        return os.path.isdir(H._backup_dir(appid))
    except Exception:  # noqa: BLE001
        return False


def _drop_data(appid, log=print):
    """Прибрати всі записи AutoFPS про гру (файли лише в ~/.config/autofps)."""
    a = str(appid)
    if not a.isdigit():
        raise Refuse("некоректний appid")
    with C.tune_lock(_cfg("tune.json")):          # 1.0.2 (рев'ю-2 №6): той самий замок, що в плагіна й обгортки
        tune = C.load_json(_cfg("tune.json"), {})
        if isinstance(tune, dict):
            keys = [k for k in tune if str(k).split(":")[0] == a]
            for k in keys:
                e = tune.pop(k)
                if isinstance(e, dict) and e.get("locked"):
                    C.unlock_files(e["locked"])    # файли налаштувань гри — знову з правом запису
            if keys:
                C.save_json(_cfg("tune.json"), tune)
    games = C.load_json(_cfg("games.json"), {})
    if isinstance(games, dict) and a in games:
        games.pop(a)
        C.save_json(_cfg("games.json"), games)
    hf = os.path.join(_hlx_dir(), f"{a}.json")
    g = C.load_json(hf, None)
    if isinstance(g, dict) and not _hlx_record_needed(a, g):
        os.remove(hf)
    ue = C.load_json(_cfg("ue_tweaks.json"), {})
    if isinstance(ue, dict) and a in ue:
        e = ue.pop(a)
        if isinstance(e, dict) and e.get("locked") and e.get("path"):
            C.unlock_files([e["path"]])
        C.save_json(_cfg("ue_tweaks.json"), ue)
    if isinstance(ue, dict) and isinstance(ue.get("_ue5"), dict):
        try:                                       # кеш «exe → UE5?»: записи видалених / старих exe — геть
            import ue_tweaks as UE
            if UE.prune_ue5_cache(ue["_ue5"]):
                C.save_json(_cfg("ue_tweaks.json"), ue)
        except Exception as e:  # noqa: BLE001
            log(f"прибирання: кеш UE5 — {e!r}")
    for fn, _src in EXTRA_STATE:
        d = C.load_json(_cfg(fn), {})
        if isinstance(d, dict) and a in d:
            e = d.pop(a)
            if fn == "unity_tweaks.json" and isinstance(e, dict):
                C.unlock_files(list((e.get("files") or {}).keys()))   # boot.config до 1.0 бував «лише читання»
            C.save_json(_cfg(fn), d)
    ls = C.load_json(_cfg("lessons.json"), {})
    if isinstance(ls, dict) and isinstance(ls.get("games"), dict) and a in ls["games"]:
        ls["games"].pop(a)                         # класові уроки (classes) лишаються — це досвід рушія
        C.save_json(_cfg("lessons.json"), ls)
    for fn in (f"mode_{a}", f"fast_{a}", f"safeprobe_{a}", f"safeprobe_fail_{a}"):
        try:
            os.remove(_cfg(fn))
        except FileNotFoundError:
            pass
    log(f"прибирання: записи AutoFPS про {a} прибрано")


# ------------------------------------------------------------------ сканування

def _item(kind, appid, name, path, size=0, pending=False, lib=""):
    a = str(appid or 0)
    key = a if kind in ("autofps_files", "autofps_data") else path
    return {"id": f"{kind}:{key}", "kind": kind, "appid": int(a) if a.isdigit() else 0,
            "name": name or (f"AppID {a}" if a != "0" else os.path.basename(path)), "path": path,
            "size": int(size), "safe": SAFE[kind], "note": NOTES[kind], "pending": bool(pending), "lib": lib}


def _subdir(lib, kind):
    """<бібліотека>/steamapps/<sub> — None, якщо її немає або це симлінк (його не розіменовуємо)."""
    d = os.path.join(lib["path"], SUB[kind])
    if os.path.islink(d) or not os.path.isdir(d):
        return None
    return d


def _collect(ctx):
    items = []
    names = dict(ctx["names"])
    data = _data_sources()
    for a, e in data.items():
        if e["name"]:
            names.setdefault(a, e["name"])
    by_install = {_real(e["install"]): a for a, e in data.items() if e["install"]}

    # 1. наші файли в теках видалених ігор — та сама перевірка, що й автоматичне forget_removed
    try:
        import hlx as H
        removed = H.removed_games(ctx["running"])
    except Exception:  # noqa: BLE001
        H, removed = None, []
    for appid, g, inst in removed:
        if _in_steam(appid, ctx) or not os.path.isdir(inst) or _protected_install(inst, ctx):
            continue
        files = H.own_files(g, inst)
        size = sum(_fsize(p) for p in files)
        bak = H._backup_dir(appid)
        if os.path.isdir(bak):
            size += du(bak, time.monotonic() + ITEM_BUDGET)[0]
        if files or os.path.isdir(bak):
            items.append(_item("autofps_files", appid, g.get("name") or names.get(appid), inst, size))

    for lib in ctx["libs"]:
        if not lib["mounted"]:
            continue                               # незмонтована бібліотека — нічого з неї
        # 2. кеш шейдерів і 4. префікси видалених ігор
        for kind in ("shadercache", "prefix"):
            d = _subdir(lib, kind)
            if not d:
                continue
            try:
                entries = sorted(os.listdir(d))
            except OSError:
                continue
            for n in entries:
                p = os.path.join(d, n)
                if not n.isdigit() or os.path.islink(p) or not os.path.isdir(p) or _in_steam(n, ctx):
                    continue
                items.append(_item(kind, n, names.get(n), p, pending=True, lib=lib["path"]))
        # 3. теки в common без appmanifest
        d = _subdir(lib, "game_dir")
        if d and lib["dirs_ok"]:
            try:
                entries = sorted(os.listdir(d))
            except OSError:
                entries = []
            for n in entries:
                p = os.path.join(d, n)
                if os.path.islink(p) or not os.path.isdir(p) or not _orphan_dir(n, lib):
                    continue
                if _under(p, ctx["nexus"]):
                    continue
                a = by_install.get(_real(p), "0")
                if a != "0" and _in_steam(a, ctx):
                    continue
                items.append(_item("game_dir", a, (names.get(a) if a != "0" else "") or n, p, pending=True,
                                   lib=lib["path"]))

    # 5. записи AutoFPS
    for a, e in sorted(data.items()):
        if _in_steam(a, ctx) or _protected_install(e["install"], ctx):
            continue
        items.append(_item("autofps_data", a, names.get(a), _cfg(), e["size"]))

    # тека гри й наші файли в ній: розмір файлів уже в розмірі теки
    dirs = {it["path"]: it["id"] for it in items if it["kind"] == "game_dir"}
    for it in items:
        if it["kind"] == "autofps_files" and it["path"] in dirs:
            it["within"] = dirs[it["path"]]
    return items


def _orphan_dir(name, lib):
    low = name.lower()
    if low in KEEP_COMMON or low in lib["dirs"]:
        return False
    if low.endswith(" mod files") and low[:-len(" mod files")] in lib["dirs"]:
        return False                               # теки модів HelixSR для встановленої гри
    return True


def _size_items(items, deadline):
    for it in items:
        if not it["pending"]:
            continue
        left = deadline - time.monotonic()
        if left <= 0:
            break
        size, done = du(it["path"], time.monotonic() + min(left, ITEM_BUDGET))
        it["size"] = size
        it["pending"] = not done


def _sort(items):
    return sorted(items, key=lambda it: (KINDS.index(it["kind"]), -it["size"], it["name"].lower()))


def scan(running="", budget=SCAN_BUDGET, store=True):
    """Знайти залишки (лише читання). Розміри великих тек, що не встигли за budget, — pending (у фоні)."""
    t0 = time.monotonic()
    try:
        ctx = _context(running)
        items = _collect(ctx)
        err = None
    except Exception as e:  # noqa: BLE001
        items, err = [], str(e)
    _size_items(items, t0 + budget)
    items = _sort(items)
    if not store:
        return {"items": items, "error": err, "pending": sum(1 for it in items if it["pending"]),
                "t": time.time()}
    with _LOCK:
        _LAST.update(gen=_LAST["gen"] + 1, t=time.time(), items={it["id"]: it for it in items},
                     order=[it["id"] for it in items], error=err)
    return snapshot()


def snapshot():
    with _LOCK:
        items = [dict(_LAST["items"][i]) for i in _LAST["order"] if i in _LAST["items"]]
        return {"items": items, "error": _LAST["error"], "t": _LAST["t"],
                "pending": sum(1 for it in items if it["pending"])}


def finish_sizes(item_budget=BG_ITEM_BUDGET):
    """У фоні (executor): дорахувати розміри тек, що не встигли під час сканування."""
    with _LOCK:
        gen = _LAST["gen"]
        todo = [(i, _LAST["items"][i]["path"]) for i in _LAST["order"]
                if i in _LAST["items"] and _LAST["items"][i]["pending"]]
    for i, path in todo:
        size, done = du(path, time.monotonic() + item_budget)
        with _LOCK:
            if _LAST["gen"] != gen:
                return
            it = _LAST["items"].get(i)
            if it:
                it["size"] = size
                it["pending"] = False
                if not done:
                    it["approx"] = True            # «щонайменше» — тека завелика, щоб дорахувати
    with _LOCK:
        if _LAST["gen"] == gen:
            _LAST["order"] = [it["id"] for it in _sort(list(_LAST["items"].values()))]


def leftovers_total(budget=2.0, max_age=600):
    """Скільки залишків (байт, щонайменше) — для підказки в самоперевірці; нічого не видаляє."""
    now = time.time()
    with _LOCK:
        if _LAST["t"] and now - _LAST["t"] < max_age and not _LAST["error"]:
            return sum(it["size"] for it in _LAST["items"].values() if not it.get("within"))
    if _HINT["t"] and now - _HINT["t"] < max_age:
        return _HINT["total"]
    r = scan(budget=budget, store=False)
    total = sum(it["size"] for it in r["items"] if not it.get("within"))
    _HINT.update(t=now, total=total)
    return total


# ------------------------------------------------------------------ видалення

def _busy(path):
    """Шлях зараз використовує процес (тека / exe / префікс Proton) — не видаляємо."""
    if not os.path.isdir("/proc"):
        return False
    rp = _real(path).rstrip(os.sep) + os.sep
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return False
    for pid in pids:
        for link in ("cwd", "exe"):
            try:
                if (os.readlink(f"/proc/{pid}/{link}").rstrip(os.sep) + os.sep).startswith(rp):
                    return True
            except OSError:
                pass
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                env = f.read().split(b"\0")
        except OSError:
            continue
        for kv in env:
            if kv.startswith((b"STEAM_COMPAT_DATA_PATH=", b"WINEPREFIX=")):
                v = kv.split(b"=", 1)[1].decode("utf-8", "replace")
                if v and (_real(v).rstrip(os.sep) + os.sep).startswith(rp):
                    return True
    return False


def _check_dir_item(it, ctx):
    """Шлях — рівно <змонтована бібліотека>/steamapps/<sub>/<ім'я>, без симлінків; повертає шлях."""
    kind, path = it["kind"], it["path"]
    lib = ctx["by_path"].get(it.get("lib") or "")
    if not lib or not lib["mounted"]:
        raise Refuse("бібліотека недоступна (SD-карту вийнято?)")
    parent = _subdir(lib, kind)
    if not parent:
        raise Refuse("теки бібліотеки немає або вона — симлінк")
    name = os.path.basename(path)
    if os.path.dirname(path) != parent or name in ("", ".", "..") or os.sep in name or "/" in name:
        raise Refuse("шлях поза теками бібліотеки Steam")
    if _real(parent) != os.path.join(_real(lib["path"]), SUB[kind]):
        raise Refuse("тека бібліотеки веде деінде")
    if os.path.islink(path):
        raise Refuse("симлінк — не чіпаю")
    if kind in ("shadercache", "prefix"):
        if name != str(it["appid"]) or _in_steam(name, ctx):
            raise Refuse("гра знову в Steam")
    else:
        if not lib["dirs_ok"] or not _orphan_dir(name, lib):
            raise Refuse("на теку посилається встановлена гра")
        if _under(path, ctx["nexus"]):
            raise Refuse("тека гри Nexus")
    return path


def _delete_one(it, ctx, log):
    kind = it["kind"]
    a = str(it.get("appid") or 0)
    if a != "0" and _in_steam(a, ctx):
        raise Refuse("гра встановлена або запущена")
    if kind == "autofps_data":
        _drop_data(a, log)
        return int(it["size"])
    if kind == "autofps_files":
        import hlx as H
        hit = next(((g, inst) for aid, g, inst in H.removed_games(ctx["running"]) if aid == a), None)
        if not hit:
            raise Refuse("гру знову встановлено або файли вже прибрано")
        g, inst = hit
        common = {os.path.join(_real(lib["path"]), "common") for lib in ctx["libs"] if lib["mounted"]}
        if _real(os.path.dirname(inst)) not in common or os.path.islink(inst) or _protected_install(inst, ctx):
            raise Refuse("тека гри поза бібліотеками Steam")
        if _busy(inst):
            raise Refuse("гра зараз запущена")
        H.forget_game(a, g, inst, log)
        return int(it["size"])
    path = _check_dir_item(it, ctx)
    if not os.path.isdir(path):
        return 0                                   # уже немає
    if _busy(path):
        raise Refuse("тека зараз використовується (гра запущена?)")
    size = int(it["size"])
    if it.get("pending") or it.get("approx"):
        size = du(path, time.monotonic() + 5)[0]
    errs = []
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=lambda fn, p, exc: errs.append(f"{os.path.basename(p)}: {exc}"))
    else:
        shutil.rmtree(path, onerror=lambda fn, p, exc: errs.append(f"{os.path.basename(p)}: {exc[1]}"))
    if os.path.lexists(path):
        left = du(path, time.monotonic() + 5)[0]
        raise Partial(f"видалено не все ({errs[0] if errs else 'помилка'})", max(0, size - left))
    log(f"прибирання: видалено {path}")
    return size


def delete(ids, running="", game_running=False, log=print):
    """Видалити вибрані пункти останнього сканування. {"ok", "freed", "deleted", "errors", "data_appids"}."""
    res = {"ok": False, "freed": 0, "deleted": [], "errors": [], "data_appids": []}
    if game_running:
        res["errors"].append("Під час гри видалення недоступне — закрий гру")
        return res
    with _DEL:
        with _LOCK:
            last = {k: dict(v) for k, v in _LAST["items"].items()}
        try:
            ctx = _context(running)
        except Exception as e:  # noqa: BLE001
            res["errors"].append(str(e))
            return res
        want = [i for i in dict.fromkeys(str(x) for x in ids or [])]
        known = [last[i] for i in want if i in last]
        for i in want:
            if i not in last:
                res["errors"].append(f"{i}: немає в останньому скануванні — проскануй ще раз")
        for it in sorted(known, key=lambda x: KINDS.index(x["kind"])):
            try:
                res["freed"] += _delete_one(it, ctx, log)
                res["deleted"].append(it["id"])
                if it["kind"] == "autofps_data":
                    res["data_appids"].append(str(it["appid"]))
            except Refuse as e:
                res["errors"].append(f"{it['name']}: {e}")
            except Partial as e:
                res["freed"] += e.freed
                res["errors"].append(f"{it['name']}: {e}")
            except OSError as e:
                res["errors"].append(f"{it['name']}: {e.strerror or e}")
        with _LOCK:
            for i in res["deleted"]:
                _LAST["items"].pop(i, None)
            _LAST["order"] = [i for i in _LAST["order"] if i in _LAST["items"]]
        _HINT["t"] = 0.0
    res["ok"] = not res["errors"]
    return res


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "scan":
        r = scan(budget=float(sys.argv[2]) if len(sys.argv) > 2 else 30.0)
        if r["error"]:
            print("ПОМИЛКА:", r["error"])
        tot = {}
        for it in r["items"]:
            tot[it["kind"]] = tot.get(it["kind"], 0) + (0 if it.get("within") else it["size"])
            print(f"{it['kind']:13} {it['size'] / 2**20:9.1f} МБ{'+' if it['pending'] else ' '} "
                  f"{'safe' if it['safe'] else 'RISK'} {it['name'][:40]:40} {it['path']}")
        for k in KINDS:
            print(f"{k:13} разом {tot.get(k, 0) / 2**20:.1f} МБ")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
